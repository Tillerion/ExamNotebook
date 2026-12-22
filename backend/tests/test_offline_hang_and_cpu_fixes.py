"""Regression tests for item:89 offline download hang, Office preview 403/503,
gateway file stream across 300s JWT expiry, index_queue offline backoff,
Windows ProactorEventLoop self-pipe EOF spin guard, and DPAPI stat caching.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import secrets
import socket
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from unittest import mock

import httpx
import psutil
import pytest

from backend.cloud.config import sign
from backend.tests.test_cloud import API, NB, ok
from backend.tests.test_personal import Personal, personal  # noqa: F401
from backend.tests.test_workspace_office_preview import (
    _make_minimal_docx_bytes,
    _write_python_converter_wrapper,
)


# ---------------------------------------------------------------------------
# P0-2: Office preview in personal mode vs strict mode
# ---------------------------------------------------------------------------


def test_office_preview_strict_still_forbids_local_soffice(monkeypatch):
    from backend.cloud import policy
    from backend.workspace import office_preview
    from backend.workspace.common import WorkspaceError

    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", False)
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", "C:/nonexistent/soffice.exe")

    with pytest.raises(WorkspaceError) as exc_info:
        office_preview.discover_soffice()
    assert exc_info.value.status == 403
    assert exc_info.value.code == "cloud_forbidden"
    assert office_preview._candidate_preview_engines(ext=".docx") == ["libreoffice"]


def test_office_preview_personal_returns_503_not_403_when_converter_missing(
    personal, monkeypatch
):
    c = personal
    orig_env = c.env
    # Point EXAMNOTEBOOK_SOFFICE to a missing executable so conversion is unavailable.
    missing_soffice = str(c.base / "missing-soffice.exe")
    monkeypatch.setattr(
        c,
        "env",
        lambda: dict(
            orig_env(),
            EXAMNOTEBOOK_SOFFICE=missing_soffice,
            EXAMNOTEBOOK_OFFICE_PREVIEW_ENGINE="libreoffice",
        ),
    )
    c.start()
    c.login("alice")
    a = c.clients["alice"]
    nb = NB + "/" + ok(a.get(NB))[0]["id"]
    uploaded = ok(
        a.post(
            nb + "/sources",
            files={"file": ("lecture.docx", _make_minimal_docx_bytes("Hello Personal"))},
        )
    )
    src_id = uploaded["id"]

    # Uncached Office preview in personal mode MUST NOT return 403 (which used to wipe offline cache).
    preview = a.get(
        f"{nb}/sources/{src_id}/preview",
        headers={"X-ExamNotebook-Preview": "canvas"},
    )
    assert preview.status_code == 503, (preview.status_code, preview.text)
    assert preview.json()["detail"]["code"] == "converter_unavailable"

    # Original PDF download remains completely unaffected.
    pdf = next(row for row in ok(a.get(nb + "/sources")) if row["kind"] == "pdf")
    file_resp = a.get(
        f"{nb}/sources/{pdf['id']}/file",
        headers={"X-ExamNotebook-Preview": "canvas"},
    )
    assert file_resp.status_code == 200
    assert file_resp.content.startswith(b"%PDF-")


def test_office_preview_personal_converts_with_local_converter(personal, monkeypatch):
    c = personal
    wrapper = _write_python_converter_wrapper(
        c.base,
        """
import sys
from pathlib import Path
from PIL import Image
img = Image.new("RGB", (300, 300), "white")
out_dir = Path(sys.argv[sys.argv.index("--outdir") + 1])
img.save(out_dir / (Path(sys.argv[-1]).stem + ".pdf"), "PDF")
""",
    )
    orig_env = c.env
    monkeypatch.setattr(
        c,
        "env",
        lambda: dict(
            orig_env(),
            EXAMNOTEBOOK_SOFFICE=str(wrapper),
            EXAMNOTEBOOK_OFFICE_PREVIEW_ENGINE="libreoffice",
        ),
    )
    c.start()
    c.login("alice")
    a = c.clients["alice"]
    nb = NB + "/" + ok(a.get(NB))[0]["id"]
    uploaded = ok(
        a.post(
            nb + "/sources",
            files={"file": ("slides.docx", _make_minimal_docx_bytes("Personal OK"))},
        )
    )
    src_id = uploaded["id"]
    preview = a.get(
        f"{nb}/sources/{src_id}/preview",
        headers={"X-ExamNotebook-Preview": "canvas"},
    )
    assert preview.status_code == 200, (preview.status_code, preview.text)
    assert "canvas-stream" in preview.headers.get("content-type", "")
    assert preview.content.startswith(b"%PDF-")


# ---------------------------------------------------------------------------
# P0-3: Gateway active file download across 300s JWT exp + <1s cutoff
# ---------------------------------------------------------------------------


def _prepare_stream_download_cluster(c: Personal, *, size_mib: int = 12, ttl: int = 300):
    orig_env = c.env
    c.env = lambda: dict(orig_env(), EXAM_CLOUD_LOG=str(c.base / "download-stream.log"))
    # Pad seeded biology.pdf on disk so worker streams it via StreamingResponse (>2 MiB).
    with closing(sqlite3.connect(c.data / "workspace.sqlite3")) as db:
        nb_id, src_id, storage_key = db.execute(
            "SELECT notebook_id, id, storage_key FROM sources WHERE filename='biology.pdf'"
        ).fetchone()
    pdf_path = c.data / "originals" / storage_key
    raw = pdf_path.read_bytes()
    pad = b"\n%" + (b"A" * (size_mib * 1024 * 1024)) + b"\n%%EOF\n"
    pdf_path.write_bytes(raw + pad)
    expected_size = pdf_path.stat().st_size

    c.start()
    a = c.clients["alice"]
    cookie_name = "__Secure-exam_refresh"
    headers = {
        "origin": c.urls["gateway"],
        "sec-fetch-site": "same-origin",
        "x-exam-session": "browser",
    }
    login = a.post(
        API + "/auth/login",
        headers=headers,
        json={"username": "alice", "password": c.pw["alice"]},
    )
    headers["cookie"] = cookie_name + "=" + login.cookies[cookie_name]
    with closing(sqlite3.connect(c.root / "auth/auth.sqlite3")) as db:
        (sid,) = db.execute("SELECT sid FROM sessions WHERE sid LIKE 'web-%'").fetchone()
    secret = (c.root / "auth/access.key").read_bytes()
    token = sign(secret, "api", ttl, sub="alice", sid=sid)
    a.headers["authorization"] = "Bearer " + token
    file_url = f"{NB}/{nb_id}/sources/{src_id}/file"
    return a, headers, file_url, expected_size


def test_gateway_file_download_survives_short_jwt_expiry_and_rejects_expired_entry(personal):
    c = personal
    a, headers, file_url, expected_size = _prepare_stream_download_cluster(c, size_mib=10, ttl=2)
    req_headers = {"X-ExamNotebook-Preview": "canvas"}

    # Entry with already-expired JWT must strictly return 401.
    with closing(sqlite3.connect(c.root / "auth/auth.sqlite3")) as db:
        (sid,) = db.execute("SELECT sid FROM sessions WHERE sid LIKE 'web-%'").fetchone()
    expired_tok = sign((c.root / "auth/access.key").read_bytes(), "api", -5, sub="alice", sid=sid)
    assert (
        a.get(
            file_url,
            headers={**req_headers, "authorization": "Bearer " + expired_tok},
        ).status_code
        == 401
    )

    # Start active download with valid 2s JWT, throttle reading past 3.2s (across exp boundary!).
    received = 0
    started = time.monotonic()
    with a.stream("GET", file_url, headers=req_headers) as response:
        assert response.status_code == 200
        assert int(response.headers["content-length"]) == expected_size
        it = response.iter_bytes(chunk_size=65536)
        first = next(it)
        received += len(first)
        assert first.startswith(b"%PDF-")
        # Wait past the 2-second JWT exp boundary while the stream is active.
        time.sleep(2.6)
        for chunk in it:
            received += len(chunk)
    elapsed = time.monotonic() - started
    assert elapsed >= 2.5
    assert received == expected_size

    # A NEW request using the now-expired JWT must be rejected with 401 at entry.
    assert a.get(file_url, headers=req_headers).status_code == 401


@pytest.mark.parametrize(
    "change", ["logout", "revoke", "password", "service_key", "access_key"]
)
def test_gateway_file_download_cuts_off_within_1s_on_real_revocation(personal, change):
    c = personal
    a, headers, file_url, expected_size = _prepare_stream_download_cluster(c, size_mib=20, ttl=60)
    req_headers = {"X-ExamNotebook-Preview": "canvas"}

    with a.stream("GET", file_url, headers=req_headers) as response:
        assert response.status_code == 200
        it = response.iter_bytes(chunk_size=32768)
        first = next(it)
        assert first.startswith(b"%PDF-")
        total = len(first)

        started = time.monotonic()
        if change == "logout":
            assert a.post(API + "/auth/logout", headers=headers).status_code == 204
        elif change == "password":
            assert (
                a.post(
                    API + "/auth/password",
                    headers=headers,
                    json={
                        "current_password": c.pw["alice"],
                        "new_password": "new-secure-password-123456",
                    },
                ).status_code
                == 204
            )
        elif change == "revoke":
            with closing(sqlite3.connect(c.root / "auth/auth.sqlite3")) as db:
                db.execute("DELETE FROM sessions")
                db.commit()
        elif change == "service_key":
            (c.root / "links/alice/service.key").write_bytes(secrets.token_bytes(32))
        elif change == "access_key":
            (c.root / "auth/access.key").write_bytes(secrets.token_bytes(32))

        # Wait briefly (>0.25s revoked poll interval) then drain: stream must be cut off <1s, incomplete!
        time.sleep(0.35)
        cut_off = False
        try:
            for chunk in it:
                total += len(chunk)
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.StreamError):
            cut_off = True
        elapsed = time.monotonic() - started
        assert cut_off or total < expected_size
        assert elapsed <= 1.0, f"{change} cutoff took {elapsed:.3f}s"


# ---------------------------------------------------------------------------
# P1-A: index_queue + embeddings backoff when HF_HUB_OFFLINE=1 & no model
# ---------------------------------------------------------------------------


def test_index_queue_backs_off_when_offline_model_missing_and_recovers(
    tmp_path, monkeypatch
):
    from backend.workspace.db import WorkspaceManager
    from backend.workspace.knowledge import embeddings, index_queue

    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    monkeypatch.setenv("EXAMNOTEBOOK_MODEL_DIR", str(model_dir))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.delenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", raising=False)
    embeddings.clear_embedding_model_cache()

    manager = WorkspaceManager(serving=True)
    scan_calls = 0
    orig_find = index_queue.find_sources_missing_embeddings

    def counting_find(*args, **kwargs):
        nonlocal scan_calls
        scan_calls += 1
        return orig_find(*args, **kwargs)

    monkeypatch.setattr(index_queue, "find_sources_missing_embeddings", counting_find)

    async def exercise():
        svc = index_queue.IndexQueueService(manager, poll_interval=0.05)
        await svc.start()
        try:
            # Sleep 0.5s (would be ~10 full SQLite scans before fix!).
            await asyncio.sleep(0.5)
            assert scan_calls == 0, f"expected 0 SQLite scans when offline model missing, got {scan_calls}"
            assert svc._backfill_unavailable is True
            assert svc._backfill_backoff >= 30.0
            assert embeddings.is_local_embedding_unavailable() is True

            # Simulating user installing weights into model_dir clears the circuit breaker immediately.
            (model_dir / "model.onnx").write_bytes(b"weights")
            assert embeddings.is_local_embedding_unavailable() is False
        finally:
            await svc.aclose()

    try:
        asyncio.run(exercise())
    finally:
        manager.close()
        embeddings.clear_embedding_model_cache()


# ---------------------------------------------------------------------------
# P1-B: SafeProactorEventLoop prevents 100% CPU / 174k OtherOps/s self-pipe spin
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ProactorEventLoop guard")
def test_safe_proactor_event_loop_prevents_self_pipe_eof_spin():
    from backend.cloud.event_loop import SafeProactorEventLoop, safe_loop_factory

    loop = safe_loop_factory()
    assert isinstance(loop, SafeProactorEventLoop)

    async def exercise():
        running = asyncio.get_running_loop()
        proc = psutil.Process()
        # Trigger the exact condition that caused 98% CPU / ~174k OtherOps/s on CPython ProactorEventLoop:
        running._csock.shutdown(socket.SHUT_WR)
        proc.cpu_percent(None)
        io0 = proc.io_counters()
        await asyncio.sleep(0.6)
        io1 = proc.io_counters()
        cpu = proc.cpu_percent(None)
        other_delta = io1.other_count - io0.other_count
        assert other_delta < 2000, f"self-pipe spun with {other_delta} OtherOps in 0.6s"
        assert cpu < 35.0, f"unexpected CPU usage {cpu:.1f}%"

        # Verify call_soon_threadsafe STILL works after self-pipe rebuild!
        woke = asyncio.Event()
        t = threading.Thread(target=lambda: running.call_soon_threadsafe(woke.set))
        t.start()
        await asyncio.wait_for(woke.wait(), timeout=2.0)
        t.join(timeout=2.0)

    try:
        loop.run_until_complete(exercise())
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# P1-C: maintain_subscription DPAPI stat cache avoids 1/sec CryptUnprotectData
# ---------------------------------------------------------------------------


def test_maintain_subscription_skips_dpapi_when_file_unchanged_and_reacts_to_change(
    tmp_path, monkeypatch
):
    pytest.importorskip("win32crypt")
    from backend import siwc, subscription
    from desktop.sidecar import maintain_subscription

    monkeypatch.delenv("EXAMNOTEBOOK_CLOUD", raising=False)
    monkeypatch.delenv("EXAM_DESKTOP_GATEWAY", raising=False)
    monkeypatch.setattr(siwc, "APP", tmp_path)
    monkeypatch.setattr(siwc, "PROFILE", tmp_path / "registration.dpapi")
    monkeypatch.setattr(subscription, "DIRECTORY", tmp_path)
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "0")

    def write_record(sub: str, expires_at: float):
        record = {
            "sub": sub,
            "client_id": "fixture-client",
            "login_generation": uuid.uuid4().hex,
            "scope": siwc.SCOPE,
            "access_token": "tok-" + sub,
            "refresh_token": "ref-" + sub,
            "expires_at": expires_at,
        }
        with siwc.registration_lock():
            siwc.protected_write(record)

    write_record("alice", time.time() + 3600)

    decrypt_calls = 0
    orig_unprotect = siwc.win32crypt.CryptUnprotectData

    def counting_unprotect(*args, **kwargs):
        nonlocal decrypt_calls
        decrypt_calls += 1
        return orig_unprotect(*args, **kwargs)

    monkeypatch.setattr(siwc.win32crypt, "CryptUnprotectData", counting_unprotect)

    renewals: list[str] = []
    monkeypatch.setattr(
        subscription,
        "renew_local_grant",
        lambda acc: renewals.append(str(acc.get("sub"))),
    )

    stop = threading.Event()
    worker = threading.Thread(target=maintain_subscription, args=(stop,), daemon=True)
    worker.start()
    try:
        # Wait >2.5s (3+ loop ticks): should decrypt ONLY ONCE for an unchanged valid file!
        time.sleep(2.6)
        assert decrypt_calls == 1, f"expected 1 DPAPI decrypt while unchanged, got {decrypt_calls}"
        assert renewals == []

        # Deleting the file (logout) must clear cache without calling DPAPI.
        siwc.PROFILE.unlink()
        time.sleep(1.3)
        assert decrypt_calls == 1

        # Writing a new expired registration must be detected immediately and trigger renewal!
        write_record("bob", 1.0)
        deadline = time.monotonic() + 3.0
        while not renewals and time.monotonic() < deadline:
            time.sleep(0.1)
        assert renewals == ["bob"]
        assert decrypt_calls == 2
    finally:
        stop.set()
        worker.join(timeout=3.0)
