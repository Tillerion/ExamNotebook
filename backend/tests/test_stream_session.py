"""Real TCP gateway and worker, synthetic browser session and offline model."""
import asyncio
import secrets
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest

from backend.cloud.config import sign
from backend.tests.test_cloud import API, MODEL, NB, PRO, ok
from backend.tests.test_personal import personal  # noqa: F401

COOKIE = "__Secure-exam_refresh"


def start(c, question, ttl=300):
    original = c.env
    c.env = lambda: dict(original(), FIXTURE_HEARTBEAT="1", EXAM_CLOUD_LOG=str(c.base / "session.log"))
    c.start()
    a = c.clients["alice"]
    headers = {"origin": c.urls["gateway"], "sec-fetch-site": "same-origin", "x-exam-session": "browser"}
    login = a.post(API + "/auth/login", headers=headers, json={"username": "alice", "password": c.pw["alice"]})
    a.headers["authorization"] = "Bearer " + ok(login)["access_token"]
    headers["cookie"] = COOKIE + "=" + login.cookies[COOKIE]
    nb = NB + "/" + ok(a.get(NB))[0]["id"]
    chat = nb + "/conversations/" + ok(a.post(nb + "/conversations", json={"title": "stream"}))["id"]
    provider = ok(a.get(PRO))["providers"][0]
    body = dict(question=question, provider="hub", mode="free", model=MODEL,
                provider_id=provider["id"], response_format="v4",
                recipients=dict(primary=provider["recipient_revision"], backup=None, vision=None),
                selected_source_ids=[], run_id=str(uuid.uuid4()))
    with closing(sqlite3.connect(c.root / "auth/auth.sqlite3")) as db:
        sid, = db.execute("SELECT sid FROM sessions WHERE sid LIKE 'web-%'").fetchone()
    secret = (c.root / "auth/access.key").read_bytes()
    token = sign(secret, "api", ttl, sub="alice", sid=sid)
    a.headers["authorization"] = "Bearer " + token
    return a, headers, chat, body


def test_expiring_access(personal):
    c = personal
    a, headers, chat, body = start(c, "quiet-stream-fixture", ttl=2)
    before = time.monotonic()
    with a.stream("POST", chat + "/turns", json=body) as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        assert next(lines).startswith("event:")
        fresh = ok(a.post(API + "/auth/refresh", headers=headers, json={"expected": "alice"}))
        frames = list(lines)
    elapsed = time.monotonic() - before
    assert elapsed >= 4 and frames.count("event: completed") == 1
    assert frames.count(": keep-alive") >= 2
    assert all("keep-alive" not in line for line in frames if line.startswith("data:"))
    assert a.post(chat + "/turns", json=body).status_code == 401
    assert a.get(NB, headers={"authorization": "Bearer " + fresh["access_token"]}).status_code == 200
    assert c.events("alice").count("chat") == 1
    print("JWT=2s duration=%.3fs completed=1 expired=401 refreshed=200 upstream=1" % elapsed,
          "heartbeats", frames.count(": keep-alive"))


@pytest.mark.parametrize("change", ["logout", "busy-logout", "session-expiry", "key", "policy", "disable", "revoke"])
def test_cutoff(personal, change):
    c = personal
    a, headers, chat, body = start(c, "busy-stream-fixture" if change == "busy-logout" else "quiet-stream-fixture")
    with a.stream("POST", chat + "/turns", json=body) as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        for line in lines:
            if "first-piece" in line:
                break
        else:
            pytest.fail("missing first delta")
        started = time.monotonic()
        if change.endswith("logout"):
            assert a.post(API + "/auth/logout", headers=headers).status_code == 204
        elif change == "key":
            (c.root / "auth/access.key").write_bytes(secrets.token_bytes(32))
        else:
            with closing(sqlite3.connect(c.root / "auth/auth.sqlite3")) as db:
                db.execute({
                    "policy": "UPDATE accounts SET allow_web_search=0",
                    "session-expiry": "UPDATE sessions SET expires=0",
                    "disable": "UPDATE accounts SET enabled=0",
                    "revoke": "DELETE FROM sessions",
                }[change])
                db.commit()
        late = []
        with pytest.raises(httpx.RemoteProtocolError):
            for line in lines:
                if line:
                    late.append(line)
        elapsed = time.monotonic() - started
        print(change, "cutoff=%.3fs late=%d" % (elapsed, len(late)))
        assert elapsed <= 1 and not late
        assert "gateway stream session __call__/dispatch/proxy/" in (c.base / "session.log").read_text()


def test_disconnect_while_waiting(monkeypatch):
    from backend.workspace.knowledge import turns

    monkeypatch.setattr(turns, "SSE_HEARTBEAT_SECONDS", 0.005)

    async def exercise():
        cancelled = []
        service = SimpleNamespace(_disconnect_poll_interval=0.005,
                                  request_disconnect_cancel=lambda *ids: cancelled.append(ids))
        run = SimpleNamespace(queue=asyncio.Queue(), notebook_id="n", conversation_id="c", run_id="r")
        before = asyncio.all_tasks()
        stream = turns.TurnService.stream_run(service, run)
        assert await anext(stream) == ": keep-alive\n\n"
        await stream.aclose()
        assert asyncio.all_tasks() == before
        assert cancelled == [("n", "c", "r")]

    asyncio.run(exercise())


def test_safe_diagnostics(tmp_path, monkeypatch):
    from backend.cloud.gateway import log_interruption
    from backend.cloud.__main__ import lifecycle

    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.delenv("EXAM_CLOUD_LOG", raising=False)
    exc = httpx.ReadError("https://private.invalid Authorization: Bearer sentinel 对话 C:/private password")
    log_interruption(exc)
    out = tmp_path / "safe.log"
    monkeypatch.setenv("EXAM_CLOUD_LOG", str(out))
    log_interruption(exc)
    assert out.read_text().split()[1:] == ["gateway", "stream", "transport"]
    monkeypatch.setenv("EXAM_CLOUD_LOG", str(tmp_path / "absent" / "fail.log"))
    log_interruption(exc)
    lifecycle("gateway", "starting")
