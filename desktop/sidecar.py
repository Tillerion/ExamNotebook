"""Private WinExe child. No shutdown route or desktop imports in the web app."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import hmac
import os
from pathlib import Path
import socket
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
_MAINTAIN_POLL_INTERVAL_SECONDS = 1.0
_RENEW_BACKOFF_SECONDS: tuple[float, ...] = (5.0, 15.0, 30.0, 60.0)
_RENEW_MAX_TRANSIENT_RETRIES = 6


def join_job(name: str) -> None:
    # A Windows venv launcher may already have spawned the real interpreter
    # before the launcher was assigned. Join explicitly before importing the app.
    import ctypes as c
    from ctypes import wintypes as w

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.OpenJobObjectW.argtypes = [w.DWORD, w.BOOL, w.LPCWSTR]
    kernel.OpenJobObjectW.restype = w.HANDLE
    kernel.IsProcessInJob.argtypes = [w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    job = kernel.OpenJobObjectW(1 | 4, False, name)  # ASSIGN_PROCESS | QUERY
    if not job:
        raise c.WinError(c.get_last_error())
    try:
        inside = w.BOOL()
        current = w.HANDLE(-1)
        if not kernel.IsProcessInJob(current, job, c.byref(inside)):
            raise c.WinError(c.get_last_error())
        if not inside.value and not kernel.AssignProcessToJobObject(job, current):
            raise c.WinError(c.get_last_error())
    finally:
        kernel.CloseHandle(job)


def desktop_app(app, secret: bytes, port: int):
    """Prove possession of a pipe-only secret without sending it over HTTP."""
    async def serve(scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/_desktop/identity":
            return await app(scope, receive, send)
        nonce = dict(scope["headers"]).get(b"x-exam-challenge", b"")
        ok = (scope["method"] == "GET" and len(nonce) == 64
              and all(b in b"0123456789ABCDEF" for b in nonce) and (getattr(app.state, "frontend_only", False) or app.state.workspace is not None))
        proof = hmac.new(secret, str(port).encode() + b":" + nonce, hashlib.sha256).hexdigest() if ok else ""
        await send({"type": "http.response.start", "status": 200 if ok else 503,
                    "headers": [(b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": proof.encode()})
    return serve


def configure_runtime() -> None:
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    os.environ.setdefault("EXAMNOTEBOOK_WORKSPACE_VISUAL_REVIEW", "1")
    os.environ.setdefault("EXAMNOTEBOOK_WORKSPACE_VISION_MODEL", "gpt-6-luna")
    nodes = ROOT / "runtime" / "node"
    if nodes.is_dir():
        os.environ["PATH"] = str(nodes) + os.pathsep + os.environ.get("PATH", "")
    browser = next((path for relative in ("Microsoft/Edge/Application/msedge.exe",
                                         "Google/Chrome/Application/chrome.exe")
                    for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
                    if os.environ.get(name) and (path := Path(os.environ[name]) / relative).is_file()), None)
    os.environ["EXAMNOTEBOOK_DESKTOP_BROWSER"] = str(browser or "")
    preload = Path(__file__).with_name("system-browser.cjs").resolve().as_posix()
    os.environ["NODE_OPTIONS"] = f'--require="{preload}"'


def desktop_consent() -> int:
    """Private desktop child, no workspace, gateway, or HTTP control routes."""
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" or "EXAM_DESKTOP_GATEWAY" in os.environ:
        return 2
    from backend.siwc import login

    try:
        state = login.start()
        if state["status"] != "pending":
            return 1
        # The inherited pipe terminates at the native shell. Never forward
        # this URL, callback parameters or the registration to the page.
        print(state["authorize_url"], flush=True)
        while state["status"] == "pending":
            time.sleep(0.25)
            state = login.status()
        return 0 if state["status"] == "succeeded" and state["authorized"] else 1
    finally:
        login.cancel()


def _profile_stat_sig(profile_path: Path) -> tuple[int, int, int] | None:
    try:
        st = profile_path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _extract_maintain_meta(
    subscription_mod,
    account: Mapping[str, object] | None,
) -> tuple[bool, bool, object, float | None, float | None, float | None]:
    if not account:
        return (False, False, None, None, None, None)
    has_gen = bool(account.get("login_generation"))
    can_refresh = bool(subscription_mod._has_refresh_grant(account))
    raw_exp = account.get("expires_at")
    expires_at = (
        float(raw_exp)
        if isinstance(raw_exp, (int, float)) and not isinstance(raw_exp, bool)
        else None
    )
    renew_at = (
        expires_at - float(subscription_mod.proactive_renew_window(account))
        if expires_at is not None
        else None
    )
    raw_earliest = account.get("earliest_refresh_at")
    earliest = (
        float(raw_earliest)
        if isinstance(raw_earliest, (int, float)) and not isinstance(raw_earliest, bool)
        else None
    )
    identity = (subscription_mod.login_key(account), raw_exp)
    return (has_gen, can_refresh, identity, expires_at, renew_at, earliest)


def maintain_subscription(stop: threading.Event) -> None:
    """Only the native child owns the timer. No input from web requests."""
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" or "EXAM_DESKTOP_GATEWAY" in os.environ:
        return
    from backend import subscription

    terminal_identity: object = None
    completed_unchanged_identity: object = None
    retry_identity: object = None
    retry_count = 0
    next_retry_at = 0.0
    cooldown_login_key: object = None
    cooldown_until = 0.0
    cached_sig: tuple[int, int, int] | None = None
    # Non-secret scheduling metadata only: (has_gen, can_refresh, identity, expires_at, renew_at, earliest_refresh_at)
    cached_meta: tuple[bool, bool, object, float | None, float | None, float | None] | None = None

    while not stop.is_set():
        profile_path = subscription._phase0_directory() / "registration.dpapi"
        sig = _profile_stat_sig(profile_path)
        if sig is None:
            cached_sig = None
            cached_meta = None
            terminal_identity = None
            completed_unchanged_identity = None
            retry_identity = None
            retry_count = 0
            next_retry_at = 0.0
            cooldown_login_key = None
            cooldown_until = 0.0
            stop.wait(_MAINTAIN_POLL_INTERVAL_SECONDS)
            continue

        now = time.time()
        mono = time.monotonic()
        account = None

        if sig != cached_sig:
            completed_unchanged_identity = None
            account = subscription.grant()
            cached_sig = sig
            cached_meta = _extract_maintain_meta(subscription, account)
            _has_gen, _can_refresh, new_identity, _exp, _renew_at, _earliest = cached_meta
            new_login = new_identity[0] if isinstance(new_identity, tuple) and new_identity else None
            if new_login != cooldown_login_key:
                cooldown_login_key = None
                cooldown_until = 0.0
            if new_identity != retry_identity or (
                account is not None and not subscription.needs_proactive_renewal(account, now=now)
            ):
                retry_identity = None
                retry_count = 0
                next_retry_at = 0.0
            if new_identity != terminal_identity:
                terminal_identity = None

        if cached_meta is not None:
            has_gen, can_refresh, identity, expires_at, renew_at, earliest_refresh_at = cached_meta
            login_part = identity[0] if isinstance(identity, tuple) and identity else None
            in_window = renew_at is None or now >= renew_at
            earliest_ok = earliest_refresh_at is None or earliest_refresh_at <= now
            retries_exhausted = (
                retry_identity == identity and retry_count > _RENEW_MAX_TRANSIENT_RETRIES
            )
            waiting_backoff = (
                retry_identity == identity
                and retry_count > 0
                and mono < next_retry_at
            )
            waiting_cooldown = (
                cooldown_login_key is not None
                and login_part == cooldown_login_key
                and mono < cooldown_until
            )
            should_attempt = (
                has_gen
                and can_refresh
                and in_window
                and earliest_ok
                and identity != terminal_identity
                and identity != completed_unchanged_identity
                and not retries_exhausted
                and not waiting_backoff
                and not waiting_cooldown
                and not stop.is_set()
            )
            if should_attempt:
                # Re-verify file stat right before renewal so an already-updated
                # registration is inspected rather than blindly rotated.
                pre_sig = _profile_stat_sig(profile_path)
                if pre_sig != cached_sig:
                    cached_sig = None
                    account = None
                    continue
                if account is None:
                    account = subscription.grant()
                    cached_meta = _extract_maintain_meta(subscription, account)
                    has_gen, can_refresh, identity, expires_at, renew_at, earliest_refresh_at = cached_meta
                if (
                    account
                    and has_gen
                    and can_refresh
                    and identity != terminal_identity
                    and subscription.needs_proactive_renewal(account, now=time.time())
                    and not stop.is_set()
                    and (earliest_refresh_at is None or earliest_refresh_at <= time.time())
                ):
                    try:
                        updated = subscription.renew_local_grant(account)
                    except subscription.AuthorizationRequired:
                        terminal_identity = identity
                        retry_identity = None
                        retry_count = 0
                        next_retry_at = 0.0
                        cooldown_login_key = None
                        cooldown_until = 0.0
                        if _profile_stat_sig(profile_path) != sig:
                            cached_sig = None
                    except subscription.Unavailable:
                        post_sig = _profile_stat_sig(profile_path)
                        if post_sig != sig:
                            # Disk state changed while renewal outcome was uncertain;
                            # re-inspect on next tick instead of blindly retrying.
                            cached_sig = None
                            retry_identity = None
                            retry_count = 0
                            next_retry_at = 0.0
                        else:
                            if retry_identity != identity:
                                retry_identity = identity
                                retry_count = 1
                            else:
                                retry_count += 1
                            if retry_count <= _RENEW_MAX_TRANSIENT_RETRIES and _RENEW_BACKOFF_SECONDS:
                                delay = _RENEW_BACKOFF_SECONDS[
                                    min(retry_count - 1, len(_RENEW_BACKOFF_SECONDS) - 1)
                                ]
                                next_retry_at = time.monotonic() + float(delay)
                    else:
                        retry_identity = None
                        retry_count = 0
                        next_retry_at = 0.0
                        terminal_identity = None
                        if isinstance(updated, Mapping) and subscription.needs_proactive_renewal(updated):
                            raw_life = updated.get("expires_in")
                            life = (
                                float(raw_life)
                                if isinstance(raw_life, (int, float))
                                and not isinstance(raw_life, bool)
                                and float(raw_life) > 0.0
                                else 30.0
                            )
                            cooldown_login_key = subscription.login_key(updated)
                            cooldown_until = time.monotonic() + max(15.0, min(60.0, life * 0.5))
                        else:
                            cooldown_login_key = None
                            cooldown_until = 0.0
                        post_sig = _profile_stat_sig(profile_path)
                        if post_sig is not None and post_sig != sig:
                            cached_sig = post_sig
                            if isinstance(updated, Mapping):
                                cached_meta = _extract_maintain_meta(subscription, updated)
                            else:
                                cached_sig = None
                        elif isinstance(updated, Mapping) and not subscription.needs_proactive_renewal(updated):
                            cached_meta = _extract_maintain_meta(subscription, updated)
                        else:
                            completed_unchanged_identity = identity
        account = None
        wait_seconds = _MAINTAIN_POLL_INTERVAL_SECONDS
        if (
            retry_identity is not None
            and 0 < retry_count <= _RENEW_MAX_TRANSIENT_RETRIES
        ):
            remaining = next_retry_at - time.monotonic()
            if 0 < remaining < wait_seconds:
                wait_seconds = remaining
        stop.wait(wait_seconds)


def main() -> int:
    init = sys.stdin.buffer.readline(256).decode("ascii").strip().split()
    if len(init) != 2:
        return 2
    job, key = init
    join_job(job)
    secret = bytes.fromhex(key)
    configure_runtime()
    if sys.argv[1:] == ["consent"]:
        return desktop_consent()
    if sys.argv[1:] == ["maintain-subscription"]:
        stop = threading.Event()

        def watch_desktop():
            try:
                os.read(sys.stdin.fileno(), 1)
            finally:
                stop.set()

        threading.Thread(target=watch_desktop, daemon=True).start()
        maintain_subscription(stop)
        return 0
    if len(sys.argv) > 1:
        sys.path.insert(0, str(ROOT / "desktop"))
        import personal_host
        if sys.argv[1:] == ["reset-password"]:
            return personal_host.reset_password()
        if sys.argv[1] in ("prepare", "reconfigure"):
            return personal_host.prepare(reconfigure=sys.argv[1] == "reconfigure")
        return personal_host.serve(*sys.argv[1:])
    import uvicorn
    if "EXAM_DESKTOP_GATEWAY" in os.environ:
        from backend.cloud.desktop import frontend
        app = frontend(os.environ["EXAM_DESKTOP_GATEWAY"])
    else:
        from backend.app import app
    from backend.workspace.office_preview import _shutdown_warm_com_workers

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", int(os.getenv("EXAM_DESKTOP_PORT", "0"))))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            desktop_app(app, secret, port), host="127.0.0.1", port=port, lifespan="on",
            loop="backend.cloud.event_loop:safe_loop_factory",
            log_level="error", access_log=False, timeout_graceful_shutdown=4,
        ))

        def watch_owner():
            try:
                os.read(sys.stdin.fileno(), 1)
            finally:
                server.should_exit = True

        threading.Thread(target=watch_owner, daemon=True).start()
        print(f"EXAM/1 {port} {os.getpid()}", flush=True)
        try:
            server.run(sockets=[sock])
        finally:
            _shutdown_warm_com_workers()
        return 0 if server.started else 3


if __name__ == "__main__":
    raise SystemExit(main())
