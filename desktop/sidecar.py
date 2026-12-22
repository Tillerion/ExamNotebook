"""Private WinExe child. No shutdown route or desktop imports in the web app."""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import socket
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]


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


def maintain_subscription(stop: threading.Event) -> None:
    """Only the native child owns the timer. No input from web requests."""
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" or "EXAM_DESKTOP_GATEWAY" in os.environ:
        return
    from backend import subscription

    attempted = None
    cached_sig: tuple[int, int, int] | None = None
    # Non-secret scheduling metadata only: (has_gen, can_refresh, identity, expires_at, earliest_refresh_at)
    cached_meta: tuple[bool, bool, object, float | None, float | None] | None = None
    while not stop.is_set():
        profile_path = subscription.DIRECTORY / "registration.dpapi"
        try:
            st = profile_path.stat()
            sig: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            sig = None

        if sig is None:
            cached_sig = None
            cached_meta = None
            attempted = None
            stop.wait(1)
            continue

        now = time.time()
        needs_decrypt = sig != cached_sig
        if not needs_decrypt and cached_meta is not None:
            has_gen, can_refresh, identity, expires_at, earliest_refresh_at = cached_meta
            if (
                has_gen
                and can_refresh
                and identity != attempted
                and (expires_at is None or expires_at <= now + 30)
                and (earliest_refresh_at is None or earliest_refresh_at <= now)
            ):
                needs_decrypt = True

        if needs_decrypt:
            account = subscription.grant()
            cached_sig = sig
            if account:
                has_gen = bool(account.get("login_generation"))
                can_refresh = bool(subscription._has_refresh_grant(account))
                raw_exp = account.get("expires_at")
                expires_at = float(raw_exp) if isinstance(raw_exp, (int, float)) else None
                raw_earliest = account.get("earliest_refresh_at")
                earliest = float(raw_earliest) if isinstance(raw_earliest, (int, float)) else None
                identity = (subscription.login_key(account), raw_exp)
                cached_meta = (has_gen, can_refresh, identity, expires_at, earliest)
                if (
                    has_gen
                    and not subscription.has_valid_grant(account)
                    and identity != attempted
                    and can_refresh
                    and not stop.is_set()
                    and (earliest is None or earliest <= time.time())
                ):
                    attempted = identity
                    try:
                        subscription.renew_local_grant(account)
                    except subscription.Unavailable:
                        pass  # Leave the read-only consumer pointing to native re-login.
            else:
                cached_meta = (False, False, None, None, None)
            account = None
        stop.wait(1)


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
