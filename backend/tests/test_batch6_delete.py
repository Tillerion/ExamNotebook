"""Offline source deletion and gateway regression tests."""
import asyncio
import os
import socket
import sqlite3
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.tests.test_source_lifecycle import _build_wired_app, _seed_courses
from backend.workspace import sources
from backend.workspace.common import register_workspace_errors
from backend.workspace.db import WorkspaceManager


@pytest.mark.parametrize("method,framing", [
    ("GET", None), ("HEAD", None), ("DELETE", None),
    ("DELETE", "content-length"), ("DELETE", "transfer-encoding"),
])
def test_gateway_framing(method, framing, monkeypatch, tmp_path):
    from backend.cloud import gateway

    monkeypatch.setattr(gateway, "key", lambda path: b"test")
    monkeypatch.setattr(gateway, "link", lambda user: tmp_path)
    monkeypatch.setattr(gateway, "sign", lambda *a, **kw: "fake")
    headers = [] if not framing else [(framing.encode(), b"4" if framing == "content-length" else b"chunked")]
    sent = []
    payload = b"test" if framing else b""
    messages = [{"type": "http.request", "body": payload}]

    async def receive():
        if messages:
            return messages.pop()
        await asyncio.Event().wait()

    async def send(msg):
        sent.append(msg)

    async def intercept(request):
        assert (request.headers.get("transfer-encoding") == "chunked") == (framing == "transfer-encoding")
        assert await request.aread() == payload
        return httpx.Response(204, stream=httpx.ByteStream(b""))

    async def run():
        req = Request(dict(type="http", path="/api/v1/test", method=method, headers=headers,
                           query_string=b""), receive)
        async with httpx.AsyncClient(transport=httpx.MockTransport(intercept)) as client:
            gw = SimpleNamespace(client=client, backends={"demo": "http://127.0.0.1:1"})
            await gateway.Gateway.proxy(gw, req, send, {"name": "demo"}, "fake")
        assert sent[0]["status"] == 204

    asyncio.run(run())


def test_sqlite_busy_only(tmp_path):
    app = FastAPI()
    register_workspace_errors(app)
    db = tmp_path / "locked.db"

    @app.get("/locked")
    def locked():
        with sqlite3.connect(db, timeout=0) as second:
            second.execute("BEGIN IMMEDIATE")

    @app.get("/other")
    def other():
        raise sqlite3.OperationalError("no such table: locked")

    with sqlite3.connect(db) as first, TestClient(app, raise_server_exceptions=False) as client:
        first.execute("BEGIN IMMEDIATE")
        response = client.get("/locked")
        assert response.status_code == 503 and response.json()["detail"]["code"] == "workspace_busy"
        assert client.get("/other").status_code == 500


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive handle")
def test_locked_copy_responds_before_cleanup_and_queue_retries(tmp_path, monkeypatch):
    import _winapi
    manager = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nb = _seed_courses(manager)["a"]
    app = _build_wired_app(manager)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    cleanup = sources.cleanup_deleted_source_artifacts

    def probe(*args, **kwargs):
        if kwargs.get("max_attempts") == 1:
            return cleanup(*args, **kwargs)
        entered.set()
        release.wait(1.5)
        try:
            return cleanup(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(sources, "cleanup_deleted_source_artifacts", probe)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", loop="asyncio"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.01)
            headers = {"Origin": origin, "X-ExamNotebook-Action": "workspace"}
            url = origin + "/api/v1/notebooks/" + nb + "/sources"
            with httpx.Client(trust_env=False, headers=headers) as client, manager.lease() as store:
                item = client.post(url, files={"file": ("clay.txt", b"synthetic clay")}).json()
                with store.transaction() as conn:
                    path = sources.source_path(store, sources.require_source(conn, nb, item["id"]))
                handle = _winapi.CreateFile(str(path), 0x80000000, 0, 0, 3, 128, 0)
                try:
                    start = time.monotonic()
                    result = client.delete(url + "/" + item["id"])
                    elapsed = time.monotonic() - start
                    print("204 elapsed ms", round(elapsed*1000, 1))
                    assert result.status_code == 204 and entered.wait(1) and not finished.is_set()
                    release.set()
                    assert finished.wait(3) and path.exists()
                    with store.transaction() as conn:
                        assert conn.execute("SELECT 1 FROM source_cleanup_jobs").fetchone()
                finally:
                    release.set()
                    _winapi.CloseHandle(handle)
                app.state.index_service.notify()
                for _ in range(150):
                    with store.transaction() as conn:
                        if not conn.execute("SELECT 1 FROM source_cleanup_jobs").fetchone():
                            break
                    time.sleep(.03)
                assert not path.exists()
        finally:
            server.should_exit = True
            thread.join(5)


def test_keepalive_roles():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for file in ("desktop/personal_host.py", "backend/cloud/__main__.py"):
        tree = ast.parse((root / file).read_text(encoding="utf8"))
        value, = [node.value for node in ast.walk(tree)
                  if isinstance(node, ast.keyword) and node.arg == "timeout_keep_alive"]
        for role, tls, seconds in (("worker", {}, 5), ("gateway", {}, 5), ("gateway", {"ssl_certfile": "fake"}, 25)):
            assert eval(compile(ast.Expression(value), file, "eval"),
                        {"args": SimpleNamespace(role=role), "role": role, "tls": tls}) == seconds
    tree = ast.parse((root / "backend/cloud/gateway.py").read_text(encoding="utf8"))
    limits, = [node.value for node in ast.walk(tree)
               if isinstance(node, ast.keyword) and node.arg == "limits"]
    assert {kw.arg: ast.literal_eval(kw.value) for kw in limits.keywords} == {
        "max_connections": 100, "max_keepalive_connections": 20, "keepalive_expiry": 3,
    }


def test_cleanup_reentry_drift_and_background_failure(tmp_path, monkeypatch):
    from contextlib import nullcontext

    home, other = tmp_path / "first", tmp_path / "second"
    store = SimpleNamespace(root=home)
    manager = SimpleNamespace(lease=lambda: nullcontext(store))
    attempts = []
    notified = []
    queue = SimpleNamespace(notify=lambda: notified.append(True))

    def fail_once(active, **kwargs):
        attempts.append(active.root)
        assert not sources.cleanup_deleted_source_artifacts(active, **kwargs)
        raise OSError("synthetic failure")

    monkeypatch.setattr(sources, "_cleanup_claimed", fail_once)
    for expected in (other, home, home):
        sources._after_delete(manager, expected, queue, "src", "course", "managed")
    assert attempts == [home, home] and len(notified) == 3


def test_dismiss_checks_store_off_loop_and_cancels_on_loop(monkeypatch):
    from contextlib import contextmanager
    from backend.workspace.forge import router as forge

    owner = threading.get_ident()
    events = []

    @contextmanager
    def txn(*, write):
        assert not write and threading.get_ident() != owner
        yield "connection"

    def dismiss(course, job):
        assert threading.get_ident() == owner
        events.append((course, job))
        return True

    monkeypatch.setattr(forge, "_ensure_notebook_exists", lambda conn, course: events.append((conn, course)))
    result = asyncio.run(forge.api_dismiss_forge_job(
        "course", "job", SimpleNamespace(transaction=txn), SimpleNamespace(dismiss_job=dismiss),
    ))
    assert result == {"dismissed": True}
    assert events == [("connection", "course"), ("course", "job")]
