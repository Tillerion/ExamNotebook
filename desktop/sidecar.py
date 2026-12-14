"""Private WinExe child. No shutdown route or desktop imports in the web app."""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import socket
import sys
import threading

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
              and all(b in b"0123456789ABCDEF" for b in nonce) and app.state.workspace is not None)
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


def main() -> int:
    init = sys.stdin.buffer.readline(256).decode("ascii").strip().split()
    if len(init) != 2:
        return 2
    job, key = init
    join_job(job)
    secret = bytes.fromhex(key)
    configure_runtime()
    import uvicorn
    from backend.app import app
    from backend.workspace.office_preview import _shutdown_warm_com_workers

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            desktop_app(app, secret, port), host="127.0.0.1", port=port, lifespan="on",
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
