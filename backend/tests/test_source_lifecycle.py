"""Comprehensive regressions for automatic background source indexing and safe deletion."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.tests.test_knowledge_extract import _make_multipage_pdf
from backend.tests.test_knowledge_index import _create_phase1_v1_database
from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    WorkspaceStore,
    register_workspace_errors,
    utc_now,
)
from backend.workspace.conversations import router as conversations_router
from backend.workspace.knowledge import index_store
from backend.workspace.knowledge.answer import validate_answer
from backend.workspace.knowledge.contracts import (
    ExtractedSegment,
    PdfLocator,
    TextLocator,
)
from backend.workspace.knowledge.index_queue import IndexQueueService, attach_index_service
from backend.workspace.knowledge.index_routes import router as index_router
from backend.workspace.knowledge.index_store import (
    MAX_CONCURRENT_INDEX_JOBS,
    active_index_source_ids,
    available_index_slots,
    load_current_chunks,
)
from backend.workspace.knowledge.provider import generate_answer
from backend.workspace.knowledge.retrieval import DEFAULT_MIN_SCORE, retrieve
from backend.workspace.knowledge.turn_routes import router as turn_router
from backend.workspace.knowledge.turns import TurnService
from backend.workspace.office_preview import preview_cache_path
from backend.workspace.sources import (
    require_source,
    run_pending_source_cleanups,
    source_path,
)
from backend.workspace.sources import router as sources_router

WORKSPACE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _build_wired_app(
    manager: WorkspaceManager,
    *,
    auto_start_queue: bool = True,
    poll_interval: float = 0.05,
) -> FastAPI:
    """Build a test app mounting production routers plus IndexQueueService lifespan."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.workspace = manager
        app.state.workspace_error = None
        queue_service = attach_index_service(
            app, manager, poll_interval=poll_interval
        )
        turn_service = TurnService(
            manager,
            load_current_chunks=load_current_chunks,
            retrieve=retrieve,
            generate_answer=generate_answer,
            validate_answer=validate_answer,
            provider_name="offline",
            min_score=DEFAULT_MIN_SCORE,
        )
        app.state.turn_service = turn_service
        if auto_start_queue:
            await queue_service.start()
        try:
            yield
        finally:
            await queue_service.aclose()
            await turn_service.aclose()

    app = FastAPI(lifespan=lifespan)
    register_workspace_errors(app)
    app.include_router(conversations_router, prefix="/api/v1")
    app.include_router(turn_router, prefix="/api/v1")
    app.include_router(sources_router, prefix="/api/v1")
    app.include_router(index_router, prefix="/api/v1")
    return app


def _seed_courses(manager: WorkspaceManager) -> dict[str, str]:
    now = utc_now()
    nb_a = str(uuid.uuid4())
    nb_b = str(uuid.uuid4())
    nb_archived = str(uuid.uuid4())
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            conn.executemany(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (nb_a, "Python 数据分析", "Active A", 0, now, now),
                    (nb_b, "经济学基础", "Active B", 0, now, now),
                    (nb_archived, "已归档课程", "Archived", 1, now, now),
                ],
            )
    return {"a": nb_a, "b": nb_b, "archived": nb_archived}


def _make_blank_scan_pdf() -> bytes:
    """Minimal valid 1-page PDF with no extractable text layer."""
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Length 0 >>\nstream\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def _make_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (12, 12), (30, 80, 120)).save(buf, format="PNG")
    return buf.getvalue()


def _upload(client: TestClient, notebook_id: str, filename: str, payload: bytes) -> dict:
    res = client.post(
        f"/api/v1/notebooks/{notebook_id}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": (filename, payload, "application/octet-stream")},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _wait_for_statuses(
    client: TestClient,
    notebook_id: str,
    expected: dict[str, str],
    *,
    timeout: float = 10.0,
) -> dict[str, dict]:
    deadline = time.monotonic() + timeout
    last_by_id: dict[str, dict] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/notebooks/{notebook_id}/sources")
        assert res.status_code == 200
        last_by_id = {item["id"]: item for item in res.json()}
        if all(
            sid in last_by_id and last_by_id[sid]["index_status"] == status
            for sid, status in expected.items()
        ):
            return last_by_id
        time.sleep(0.03)
    actual = {sid: last_by_id.get(sid, {}).get("index_status") for sid in expected}
    raise AssertionError(f"Timed out waiting for {expected}, got {actual}")


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    blocks = [b for b in raw_text.replace("\r\n", "\n").split("\n\n") if b.strip()]
    for block in blocks:
        event_name = ""
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_name = line.partition(":")[2].strip()
            elif line.startswith("data:"):
                data_lines.append(line.partition(":")[2].strip())
        if event_name and data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def test_auto_index_upload_without_manual_trigger_and_scan_classification(tmp_path: Path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)
    app = _build_wired_app(mgr)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        pdf_doc = _upload(
            client,
            nbs["a"],
            "数据清洗.pdf",
            _make_multipage_pdf(
                [
                    "fillna fills missing cells using column median.",
                    "dropna removes rows with excessive missing values.",
                ]
            ),
        )
        md_doc = _upload(
            client,
            nbs["a"],
            "表格处理.md",
            "# 表格处理\n\ngroupby 按列分组统计。\n".encode("utf-8"),
        )
        txt_doc = _upload(
            client,
            nbs["a"],
            "笔记.txt",
            "第一行\n第二行：自动索引文本。\n".encode("utf-8"),
        )
        scan_pdf = _upload(
            client, nbs["a"], "纯扫描讲义.pdf", _make_blank_scan_pdf()
        )
        png_doc = _upload(client, nbs["a"], "图表.png", _make_png())

        # Indexable uploads (including standalone images in V2-1) immediately report 'indexing'.
        assert pdf_doc["index_status"] == "indexing"
        assert md_doc["index_status"] == "indexing"
        assert txt_doc["index_status"] == "indexing"
        assert scan_pdf["index_status"] == "indexing"
        assert png_doc["index_status"] == "indexing"

        # Without ANY manual POST .../index call, all indexable files settle cleanly.
        settled = _wait_for_statuses(
            client,
            nbs["a"],
            {
                pdf_doc["id"]: "ready",
                md_doc["id"]: "ready",
                txt_doc["id"]: "ready",
                scan_pdf["id"]: "no_text",
                png_doc["id"]: "ready",
            },
        )
        assert settled[scan_pdf["id"]]["index_status"] == "no_text"

        # Chunks are immediately retrievable via load_current_chunks without manual indexing.
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                chunks = load_current_chunks(
                    conn, nbs["a"], [pdf_doc["id"], md_doc["id"], txt_doc["id"]]
                )
                assert any(
                    c.source_id == pdf_doc["id"]
                    and c.locator == PdfLocator(kind="pdf", page=2)
                    for c in chunks
                )
                assert any(
                    c.source_id == md_doc["id"] and "groupby" in c.text for c in chunks
                )
                assert any(
                    c.source_id == txt_doc["id"] and "自动索引文本" in c.text
                    for c in chunks
                )
                assert (
                    conn.execute("SELECT COUNT(*) FROM source_index_jobs").fetchone()[0]
                    == 0
                )


def test_legacy_unindexed_not_implicitly_queued_and_manual_index_works(tmp_path: Path):
    cfg = tmp_path / "cfg"
    data = tmp_path / "legacy_data"
    legacy = _create_phase1_v1_database(data)

    mgr = WorkspaceManager(config_root=cfg, data_root=data)
    app = _build_wired_app(mgr)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Wait briefly and verify legacy Phase 1 PDF stays not_indexed (NOT auto-queued).
        time.sleep(0.15)
        listed = {
            item["id"]: item
            for item in client.get(f"/api/v1/notebooks/{legacy['nb_id']}/sources").json()
        }
        assert listed[legacy["pdf_id"]]["index_status"] == "not_indexed"
        assert listed[legacy["png_id"]]["index_status"] == "not_indexed"

        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                assert (
                    conn.execute("SELECT COUNT(*) FROM source_index_jobs").fetchone()[0]
                    == 0
                )

        # Explicit manual index still indexes legacy source cleanly.
        manual = client.post(
            f"/api/v1/notebooks/{legacy['nb_id']}/sources/{legacy['pdf_id']}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert manual.status_code == 200
        assert manual.json()["index_status"] == "ready"


def test_cold_restore_preserves_pdf_original_index_citations_and_course_ownership(tmp_path: Path):
    import shutil

    manager = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "live")
    nbs = _seed_courses(manager)
    course = nbs["a"]
    base = f"/api/v1/notebooks/{course}"
    raw = _make_multipage_pdf(["Introduction and notation", "Orchid equilibrium quantity is 735 units."])

    def cite(client, conversation, source):
        result = client.post(
            f"{base}/conversations/{conversation}/turns", headers=WORKSPACE_HEADERS,
            json={"run_id": str(uuid.uuid4()), "mode": "sources_only", "selected_source_ids": [source],
                  "question": "What is the Orchid equilibrium quantity?"},
        )
        assert result.status_code == 200
        completed, = [data for event, data in _parse_sse_events(result.text) if event == "completed"]
        citation = completed["messages"][1]["content_json"]["citations"][0]
        assert citation["source_id"] == source and "735" in citation["excerpt"]
        assert citation["locator"] == {"kind": "pdf", "page": 2}
        return citation

    with TestClient(_build_wired_app(manager), base_url="http://127.0.0.1") as client:
        source = _upload(client, course, "orchid.pdf", raw)["id"]
        _wait_for_statuses(client, course, {source: "ready"})
        conversation = client.post(
            f"{base}/conversations", headers=WORKSPACE_HEADERS, json={"title": "恢复前引用"},
        ).json()["id"]
        saved = cite(client, conversation, source)

    # With writers stopped, exercise the same backup primitives as storage migration.
    backup = tmp_path / "snapshot"
    backup.mkdir()
    with manager.lease() as store:
        manager._backup_and_verify_sqlite(store.db_path, backup / store.db_path.name)
        manager._copy_originals(store.originals, backup / "originals")
    restore = tmp_path / "restored"
    shutil.copytree(backup, restore)
    recovered = WorkspaceManager(config_root=tmp_path / "new-cfg", data_root=restore)
    with recovered.lease() as store, store.transaction() as conn:
        assert store.root == restore.resolve()
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        chunks = load_current_chunks(conn, course, [source])
        assert any("735" in chunk.text and chunk.locator == PdfLocator(page=2) for chunk in chunks)
        assert not list(store.previews.iterdir())

    # No index worker: successful retrieval must come from the restored snapshot.
    with TestClient(_build_wired_app(recovered, auto_start_queue=False), base_url="http://127.0.0.1") as client:
        downloaded = client.get(f"{base}/sources/{source}/file")
        assert downloaded.status_code == 200
        assert hashlib.sha256(downloaded.content).digest() == hashlib.sha256(raw).digest()
        assert client.get(f"/api/v1/notebooks/{nbs['b']}/sources/{source}/file").status_code == 404
        messages = client.get(f"{base}/conversations/{conversation}/messages").json()
        assert messages[1]["content_json"]["citations"][0] == saved
        assert cite(client, conversation, source)["excerpt"] == saved["excerpt"]


def test_durable_restart_and_migration_recovery_for_unfinished_jobs(tmp_path: Path):
    cfg = tmp_path / "cfg"
    root1 = tmp_path / "root1"
    root2 = tmp_path / "root2"

    mgr1 = WorkspaceManager(config_root=cfg, data_root=root1)
    nbs = _seed_courses(mgr1)

    # Mount wired service WITHOUT starting worker loop -> uploads commit durable queued jobs only.
    app_stopped = _build_wired_app(mgr1, auto_start_queue=False)
    with TestClient(app_stopped, base_url="http://127.0.0.1") as client:
        s_queued = _upload(
            client, nbs["a"], "queued.txt", b"committed before crash while queued\n"
        )
        s_running = _upload(
            client, nbs["a"], "interrupted.md", b"# Interrupted\n\nrecovered on restart\n"
        )
        assert s_queued["index_status"] == "indexing"
        assert s_running["index_status"] == "indexing"

    # Simulate one job having been 'running' when the prior process died.
    with mgr1.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE source_index_jobs SET state = 'running' WHERE source_id = ?",
                (s_running["id"],),
            )
            assert (
                conn.execute("SELECT COUNT(*) FROM source_index_jobs").fetchone()[0] == 2
            )

    # Also test migration preserving queued/interrupted durable jobs into root2.
    mgr1.migrate(root2)

    # Restart completely fresh WorkspaceManager & wired app from config -> picks up both jobs!
    mgr2 = WorkspaceManager(config_root=cfg, data_root=root1)
    assert mgr2.settings()["path"] == str(root2.resolve())
    app_restarted = _build_wired_app(mgr2, auto_start_queue=True)
    with TestClient(app_restarted, base_url="http://127.0.0.1") as client:
        _wait_for_statuses(
            client,
            nbs["a"],
            {s_queued["id"]: "ready", s_running["id"]: "ready"},
        )
        with mgr2.lease() as store:
            with store.transaction(write=False) as conn:
                chunks = load_current_chunks(
                    conn, nbs["a"], [s_queued["id"], s_running["id"]]
                )
                assert any("committed before crash" in c.text for c in chunks)
                assert any("recovered on restart" in c.text for c in chunks)
                assert (
                    conn.execute("SELECT COUNT(*) FROM source_index_jobs").fetchone()[0]
                    == 0
                )
                assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_auto_index_failure_explicit_retry_and_ready_preservation(
    monkeypatch, tmp_path: Path
):
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    mgr = WorkspaceManager(config_root=cfg, data_root=data)
    nbs = _seed_courses(mgr)

    calls = 0

    def fail_parse(_kind: str, _path: Path):
        nonlocal calls
        calls += 1
        raise WorkspaceError(422, "index_parse_failed", "simulated corrupt document")

    monkeypatch.setattr(index_store, "extract_source", fail_parse)

    with TestClient(_build_wired_app(mgr), base_url="http://127.0.0.1") as client:
        doc = _upload(client, nbs["a"], "broken.txt", b"needs retry\n")
        _wait_for_statuses(client, nbs["a"], {doc["id"]: "failed"})
        assert calls == 1

    # Restarting does NOT loop-retry a genuinely failed source.
    mgr_restarted = WorkspaceManager(config_root=cfg, data_root=data)
    with TestClient(
        _build_wired_app(mgr_restarted), base_url="http://127.0.0.1"
    ) as client:
        time.sleep(0.12)
        assert calls == 1
        listed = client.get(f"/api/v1/notebooks/{nbs['a']}/sources").json()
        assert listed[0]["index_status"] == "failed"

        # Explicit retry succeeds -> ready.
        monkeypatch.setattr(
            index_store,
            "extract_source",
            lambda _kind, _path: [
                ExtractedSegment(
                    locator=TextLocator(kind="text", line_start=1, line_end=1),
                    raw_text="recovered content",
                    text="recovered content",
                )
            ],
        )
        retried = client.post(
            f"/api/v1/notebooks/{nbs['a']}/sources/{doc['id']}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert retried.status_code == 200
        assert retried.json()["index_status"] == "ready"

        # Subsequent failure on known-ready source preserves ready status AND chunks!
        monkeypatch.setattr(index_store, "extract_source", fail_parse)
        failed_rebuild = client.post(
            f"/api/v1/notebooks/{nbs['a']}/sources/{doc['id']}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert failed_rebuild.status_code == 422
        after = client.get(f"/api/v1/notebooks/{nbs['a']}/sources").json()
        assert after[0]["index_status"] == "ready"
        with mgr_restarted.lease() as store:
            with store.transaction(write=False) as conn:
                chunks = load_current_chunks(conn, nbs["a"], [doc["id"]])
                assert [c.text for c in chunks] == ["recovered content"]


def test_bounded_concurrency_and_no_duplicate_work_on_dedup_or_manual_race(
    monkeypatch, tmp_path: Path
):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)

    lock = threading.Lock()
    active_count = 0
    max_observed = 0
    extract_counts: dict[str, int] = {}
    two_active = threading.Event()
    release_all = threading.Event()

    def tracked_extract(_kind: str, path: Path):
        nonlocal active_count, max_observed
        key = path.name
        with lock:
            active_count += 1
            max_observed = max(max_observed, active_count)
            extract_counts[key] = extract_counts.get(key, 0) + 1
            if active_count >= 2:
                two_active.set()
        assert release_all.wait(timeout=5)
        with lock:
            active_count -= 1
        return [
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=1, line_end=1),
                raw_text=f"ok {key}",
                text=f"ok {key}",
            )
        ]

    monkeypatch.setattr(index_store, "extract_source", tracked_extract)

    with TestClient(_build_wired_app(mgr), base_url="http://127.0.0.1") as client:
        s1 = _upload(client, nbs["a"], "d1.txt", b"unique payload 1\n")
        s2 = _upload(client, nbs["a"], "d2.txt", b"unique payload 2\n")
        s3 = _upload(client, nbs["a"], "d3.txt", b"unique payload 3\n")
        s4 = _upload(client, nbs["a"], "d4.txt", b"unique payload 4\n")

        # Duplicate upload is rejected with 409 and creates no extra job.
        dup = client.post(
            f"/api/v1/notebooks/{nbs['a']}/sources",
            headers=WORKSPACE_HEADERS,
            files={"file": ("d1_copy.txt", b"unique payload 1\n", "text/plain")},
        )
        assert dup.status_code == 409
        assert dup.json()["detail"]["code"] == "duplicate_source"

        assert two_active.wait(timeout=5)
        time.sleep(0.08)
        assert max_observed == 2

        # Competing manual index while slots are full returns 409 index_busy without duplicating work.
        busy_active = client.post(
            f"/api/v1/notebooks/{nbs['a']}/sources/{s1['id']}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert busy_active.status_code == 409
        assert busy_active.json()["detail"]["code"] == "index_busy"

        busy_queued = client.post(
            f"/api/v1/notebooks/{nbs['a']}/sources/{s3['id']}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert busy_queued.status_code == 409
        assert busy_queued.json()["detail"]["code"] == "index_busy"

        release_all.set()
        _wait_for_statuses(
            client,
            nbs["a"],
            {
                s1["id"]: "ready",
                s2["id"]: "ready",
                s3["id"]: "ready",
                s4["id"]: "ready",
            },
        )

    assert max_observed == 2
    assert len(extract_counts) == 4
    assert all(count == 1 for count in extract_counts.values())


def test_delete_source_guards_scope_files_missing_copy_rollback_and_reimport(
    monkeypatch, tmp_path: Path
):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)
    # External synthetic file outside workspace must never be touched by deletion.
    external_user_file = tmp_path / "user_downloads" / "lecture.txt"
    external_user_file.parent.mkdir(parents=True)
    external_payload = b"External synthetic lecture content for reimport test.\n"
    external_user_file.write_bytes(external_payload)

    with TestClient(_build_wired_app(mgr), base_url="http://127.0.0.1") as client:
        s_target = _upload(client, nbs["a"], "lecture.txt", external_payload)
        s_sibling = _upload(client, nbs["a"], "sibling.txt", b"Sibling source must survive.\n")
        s_other_course = _upload(client, nbs["b"], "other.txt", external_payload)

        _wait_for_statuses(
            client,
            nbs["a"],
            {s_target["id"]: "ready", s_sibling["id"]: "ready"},
        )
        _wait_for_statuses(client, nbs["b"], {s_other_course["id"]: "ready"})

        # Seed derived preview files for both target and sibling to verify scoped cleanup.
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                target_row = require_source(conn, nbs["a"], s_target["id"])
                sibling_row = require_source(conn, nbs["a"], s_sibling["id"])
                target_orig = source_path(store, target_row)
                sibling_orig = source_path(store, sibling_row)
                target_preview = preview_cache_path(store, target_row)
                sibling_preview = preview_cache_path(store, sibling_row)

            target_preview.parent.mkdir(parents=True, exist_ok=True)
            target_preview.write_bytes(b"%PDF-1.4\n%%EOF\n")
            sibling_preview.parent.mkdir(parents=True, exist_ok=True)
            sibling_preview.write_bytes(b"%PDF-1.4\n%%EOF\n")

        # 1) Write guard enforcement (missing headers / wrong origin -> 403).
        assert (
            client.delete(
                f"/api/v1/notebooks/{nbs['a']}/sources/{s_target['id']}"
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/v1/notebooks/{nbs['a']}/sources/{s_target['id']}",
                headers={
                    "Origin": "http://localhost",
                    "X-ExamNotebook-Action": "workspace",
                },
            ).status_code
            == 403
        )

        # 2) Wrong course and archived course deletion rejected with 404.
        assert (
            client.delete(
                f"/api/v1/notebooks/{nbs['b']}/sources/{s_target['id']}",
                headers=WORKSPACE_HEADERS,
            ).status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/v1/notebooks/{nbs['archived']}/sources/{s_target['id']}",
                headers=WORKSPACE_HEADERS,
            ).status_code
            == 404
        )

        # 3) Commit failure + simulated filesystem failure leaves original & DB completely intact!
        from backend.workspace import sources as sources_mod

        orig_transaction = WorkspaceStore.transaction
        unlink_attempted = False

        @contextmanager
        def failing_commit_transaction(self, *, write: bool = False):
            with orig_transaction(self, write=write) as conn:
                yield conn
                if write:
                    raise sqlite3.OperationalError("simulated commit failure")

        def fail_unlink(_target: Path) -> bool:
            nonlocal unlink_attempted
            unlink_attempted = True
            raise OSError("simulated filesystem error")

        monkeypatch.setattr(WorkspaceStore, "transaction", failing_commit_transaction)
        monkeypatch.setattr(sources_mod, "_remove_file_with_retry", fail_unlink)
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            client.delete(
                f"/api/v1/notebooks/{nbs['a']}/sources/{s_target['id']}",
                headers=WORKSPACE_HEADERS,
            )
        monkeypatch.undo()

        # Original bytes, previews, DB row, and chunks were NEVER touched before commit!
        assert not unlink_attempted
        assert target_orig.is_file()
        assert target_orig.read_bytes() == external_payload
        assert target_preview.is_file()
        dl_still_ok = client.get(
            f"/api/v1/notebooks/{nbs['a']}/sources/{s_target['id']}/file"
        )
        assert dl_still_ok.status_code == 200
        assert dl_still_ok.content == external_payload
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                assert len(load_current_chunks(conn, nbs["a"], [s_target["id"]])) == 1
                assert (
                    conn.execute("SELECT COUNT(*) FROM source_cleanup_jobs").fetchone()[0]
                    == 0
                )

        # 4) Run a real Q&A turn citing s_target BEFORE deleting it so we verify historical preservation.
        conv_res = client.post(
            f"/api/v1/notebooks/{nbs['a']}/conversations",
            headers=WORKSPACE_HEADERS,
            json={"title": "历史引用保留"},
        )
        assert conv_res.status_code == 201
        conv_id = conv_res.json()["id"]

        turn_res = client.post(
            f"/api/v1/notebooks/{nbs['a']}/conversations/{conv_id}/turns",
            headers=WORKSPACE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "What does lecture say about reimport?",
                "mode": "sources_only",
                "selected_source_ids": [s_target["id"]],
            },
        )
        assert turn_res.status_code == 200
        events = _parse_sse_events(turn_res.text)
        completed = [data for ev, data in events if ev == "completed"]
        assert len(completed) == 1
        assistant_content = completed[0]["messages"][1]["content_json"]
        assert assistant_content["citations"][0]["source_id"] == s_target["id"]
        saved_excerpt = assistant_content["citations"][0]["excerpt"]

        # 5) Delete target source -> 204.
        del_res = client.delete(
            f"/api/v1/notebooks/{nbs['a']}/sources/{s_target['id']}",
            headers=WORKSPACE_HEADERS,
        )
        assert del_res.status_code == 204
        assert del_res.content == b""

        # Managed original & preview removed; sibling, other course, and external file untouched!
        assert not target_orig.exists()
        assert not target_preview.exists()
        assert sibling_orig.is_file()
        assert sibling_preview.is_file()
        assert external_user_file.read_bytes() == external_payload

        # Deleted source disappears from listing, file download, and retrieval; FK cascades clean.
        listed_a = [
            item["id"]
            for item in client.get(f"/api/v1/notebooks/{nbs['a']}/sources").json()
        ]
        assert listed_a == [s_sibling["id"]]
        assert (
            client.get(
                f"/api/v1/notebooks/{nbs['a']}/sources/{s_target['id']}/file"
            ).status_code
            == 404
        )
        with mgr.lease() as store:
            assert list(store.staging.iterdir()) == []
            with store.transaction(write=False) as conn:
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM source_chunks WHERE source_id = ?",
                        (s_target["id"],),
                    ).fetchone()[0]
                    == 0
                )
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM source_index_jobs WHERE source_id = ?",
                        (s_target["id"],),
                    ).fetchone()[0]
                    == 0
                )
                assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
                with pytest.raises(WorkspaceError) as missing_err:
                    load_current_chunks(conn, nbs["a"], [s_target["id"]])
                assert missing_err.value.status == 404

        # Historical messages & citation snapshot remain intact and readable!
        msgs_res = client.get(
            f"/api/v1/notebooks/{nbs['a']}/conversations/{conv_id}/messages"
        )
        assert msgs_res.status_code == 200
        msgs = msgs_res.json()
        assert len(msgs) == 2
        assert msgs[1]["content_json"]["citations"][0]["source_id"] == s_target["id"]
        assert msgs[1]["content_json"]["citations"][0]["excerpt"] == saved_excerpt

        # 6) Reimporting the EXACT same file succeeds with a NEW source_id and auto-indexes cleanly!
        reimported = _upload(client, nbs["a"], "lecture.txt", external_payload)
        assert reimported["id"] != s_target["id"]
        assert reimported["sha256"] == s_target["sha256"]
        assert reimported["index_status"] == "indexing"
        _wait_for_statuses(client, nbs["a"], {reimported["id"]: "ready"})

        # 7) Deleting a source whose managed file is already missing on disk succeeds with 204!
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                re_row = require_source(conn, nbs["a"], reimported["id"])
                re_orig = source_path(store, re_row)
            re_orig.unlink()
        missing_del = client.delete(
            f"/api/v1/notebooks/{nbs['a']}/sources/{reimported['id']}",
            headers=WORKSPACE_HEADERS,
        )
        assert missing_del.status_code == 204


def test_competing_deletion_during_queued_running_and_failed_indexing(
    monkeypatch, tmp_path: Path
):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)

    entered_running = threading.Event()
    release_running = threading.Event()
    extracted_paths: list[str] = []

    def controlled_extract(_kind: str, path: Path):
        extracted_paths.append(path.name)
        if path.name.endswith(".txt"):
            entered_running.set()
            assert release_running.wait(timeout=5)
        return [
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=1, line_end=1),
                raw_text="extracted",
                text="extracted",
            )
        ]

    monkeypatch.setattr(index_store, "extract_source", controlled_extract)

    # First test queued deletion (queue paused -> delete -> start queue -> never extracted).
    with TestClient(
        _build_wired_app(mgr, auto_start_queue=False), base_url="http://127.0.0.1"
    ) as client:
        s_queued = _upload(client, nbs["a"], "queued_del.md", b"# Queued delete\n")
        assert (
            client.delete(
                f"/api/v1/notebooks/{nbs['a']}/sources/{s_queued['id']}",
                headers=WORKSPACE_HEADERS,
            ).status_code
            == 204
        )
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                assert (
                    conn.execute("SELECT COUNT(*) FROM source_index_jobs").fetchone()[0]
                    == 0
                )

    # Next test deletion while actively running in background extraction.
    with TestClient(
        _build_wired_app(mgr, auto_start_queue=True), base_url="http://127.0.0.1"
    ) as client:
        s_run = _upload(client, nbs["a"], "running_del.txt", b"running delete test\n")
        assert entered_running.wait(timeout=5)

        del_running = client.delete(
            f"/api/v1/notebooks/{nbs['a']}/sources/{s_run['id']}",
            headers=WORKSPACE_HEADERS,
        )
        assert del_running.status_code == 204

        # Unblock background extraction -> publish MUST see source gone and write nothing!
        release_running.set()
        time.sleep(0.15)

        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM sources WHERE id = ?", (s_run["id"],)
                    ).fetchone()[0]
                    == 0
                )
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM source_chunks WHERE source_id = ?",
                        (s_run["id"],),
                    ).fetchone()[0]
                    == 0
                )
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM source_index_jobs WHERE source_id = ?",
                        (s_run["id"],),
                    ).fetchone()[0]
                    == 0
                )
                assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # Finally test deleting a genuinely failed source.
    def always_fail(_kind: str, _path: Path):
        raise WorkspaceError(422, "index_parse_failed", "bad file")

    monkeypatch.setattr(index_store, "extract_source", always_fail)
    with TestClient(
        _build_wired_app(mgr, auto_start_queue=True), base_url="http://127.0.0.1"
    ) as client:
        s_failed = _upload(client, nbs["a"], "failed_del.txt", b"will fail\n")
        _wait_for_statuses(client, nbs["a"], {s_failed["id"]: "failed"})
        assert (
            client.delete(
                f"/api/v1/notebooks/{nbs['a']}/sources/{s_failed['id']}",
                headers=WORKSPACE_HEADERS,
            ).status_code
            == 204
        )
        assert client.get(f"/api/v1/notebooks/{nbs['a']}/sources").json() == []


def test_delete_rejects_during_active_storage_migration(monkeypatch, tmp_path: Path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "old")
    nbs = _seed_courses(mgr)
    client = TestClient(
        _build_wired_app(mgr, auto_start_queue=False), base_url="http://127.0.0.1"
    )
    with client:
        src = _upload(client, nbs["a"], "migrate_guard.txt", b"migration test\n")

        entered_copy = threading.Event()
        allow_finish = threading.Event()
        original_copy = mgr._copy_originals

        def paused_copy(src_originals: Path, dst_originals: Path):
            entered_copy.set()
            assert allow_finish.wait(timeout=5)
            return original_copy(src_originals, dst_originals)

        monkeypatch.setattr(mgr, "_copy_originals", paused_copy)
        worker = threading.Thread(target=lambda: mgr.migrate(tmp_path / "new"))
        worker.start()
        assert entered_copy.wait(timeout=5)
        try:
            del_during_migrate = client.delete(
                f"/api/v1/notebooks/{nbs['a']}/sources/{src['id']}",
                headers=WORKSPACE_HEADERS,
            )
            assert del_during_migrate.status_code == 409
            assert del_during_migrate.json()["detail"]["code"] == "migration_in_progress"
        finally:
            allow_finish.set()
            worker.join(timeout=5)


def test_delete_cleanup_failure_retry_reimport_while_pending_and_restart_recovery(
    monkeypatch, tmp_path: Path
):
    from backend.workspace import sources as sources_mod

    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    mgr = WorkspaceManager(config_root=cfg, data_root=data)
    nbs = _seed_courses(mgr)

    outside_file = tmp_path / "user_docs" / "keep_me.txt"
    outside_file.parent.mkdir(parents=True)
    payload = b"Durable cleanup and independent reimport test payload.\n"
    outside_file.write_bytes(payload)

    with TestClient(
        _build_wired_app(mgr, auto_start_queue=False), base_url="http://127.0.0.1"
    ) as client:
        old_src = _upload(client, nbs["a"], "durable.txt", payload)
        sibling = _upload(client, nbs["a"], "sibling.txt", b"Sibling bytes must stay.\n")

        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                old_row = require_source(conn, nbs["a"], old_src["id"])
                sib_row = require_source(conn, nbs["a"], sibling["id"])
                old_orig = source_path(store, old_row)
                sib_orig = source_path(store, sib_row)
                old_preview = preview_cache_path(store, old_row)
                sib_preview = preview_cache_path(store, sib_row)

            old_preview.parent.mkdir(parents=True, exist_ok=True)
            old_preview.write_bytes(b"%PDF-1.4\n%%EOF\n")
            sib_preview.parent.mkdir(parents=True, exist_ok=True)
            sib_preview.write_bytes(b"%PDF-1.4\n%%EOF\n")

        # 1) Simulate filesystem cleanup failure (e.g., transient lock) during DELETE.
        monkeypatch.setattr(
            sources_mod, "_remove_file_with_retry", lambda _p, **_kw: False
        )
        del_res = client.delete(
            f"/api/v1/notebooks/{nbs['a']}/sources/{old_src['id']}",
            headers=WORKSPACE_HEADERS,
        )
        # Logical deletion succeeded -> 204; old bytes preserved (not destroyed in staging) & job persisted!
        assert del_res.status_code == 204
        assert old_orig.is_file()
        assert old_orig.read_bytes() == payload
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM sources WHERE id = ?", (old_src["id"],)
                    ).fetchone()[0]
                    == 0
                )
                pending = conn.execute(
                    "SELECT source_id, storage_key FROM source_cleanup_jobs"
                ).fetchall()
                assert [(r["source_id"], r["storage_key"]) for r in pending] == [
                    (old_src["id"], old_row["storage_key"])
                ]

        # 2) While cleanup is STILL pending, independently reimport the EXACT same file!
        monkeypatch.undo()
        reimported = _upload(client, nbs["a"], "durable.txt", payload)
        assert reimported["id"] != old_src["id"]
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                new_row = require_source(conn, nbs["a"], reimported["id"])
                new_orig = source_path(store, new_row)
                new_preview = preview_cache_path(store, new_row)
            assert new_orig != old_orig
            assert new_orig.is_file()
            new_preview.parent.mkdir(parents=True, exist_ok=True)
            new_preview.write_bytes(b"%PDF-1.4\n%%EOF\n")

        # 3) Inject an unsafe outside path and live-referenced path into source_cleanup_jobs:
        #    cleanup MUST refuse to touch outside files or live data.
        with mgr.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO source_cleanup_jobs (source_id, notebook_id, storage_key, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (str(uuid.uuid4()), nbs["a"], "../../user_docs/keep_me.txt", utc_now()),
                )

        # 4) Retry pending cleanup -> removes ONLY old deleted paths; new reimport, sibling & outside survive!
        cleaned = run_pending_source_cleanups(mgr)
        assert cleaned == 1
        assert not old_orig.exists()
        assert not old_preview.exists()
        assert new_orig.is_file()
        assert new_orig.read_bytes() == payload
        assert new_preview.is_file()
        assert sib_orig.is_file()
        assert sib_preview.is_file()
        assert outside_file.read_bytes() == payload

        # Clean up synthetic bad row before testing restart recovery.
        with mgr.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute("DELETE FROM source_cleanup_jobs")

        # 5) Simulate crash right after logical DELETE commit (skip post-commit cleanup entirely).
        monkeypatch.setattr(
            sources_mod, "cleanup_deleted_source_artifacts", lambda *_a, **_kw: False
        )
        crash_del = client.delete(
            f"/api/v1/notebooks/{nbs['a']}/sources/{reimported['id']}",
            headers=WORKSPACE_HEADERS,
        )
        assert crash_del.status_code == 204
        assert new_orig.is_file()
        assert new_preview.is_file()
        monkeypatch.undo()

    # 6) Restart fresh WorkspaceManager + wired app -> startup recovery cleans pending deleted files!
    mgr_restarted = WorkspaceManager(config_root=cfg, data_root=data)
    with TestClient(
        _build_wired_app(mgr_restarted, auto_start_queue=True),
        base_url="http://127.0.0.1",
    ):
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and (new_orig.exists() or new_preview.exists()):
            time.sleep(0.02)
        assert not new_orig.exists()
        assert not new_preview.exists()
        assert sib_orig.is_file()
        assert sib_preview.is_file()
        assert outside_file.read_bytes() == payload
        with mgr_restarted.lease() as store:
            with store.transaction(write=False) as conn:
                assert (
                    conn.execute("SELECT COUNT(*) FROM source_cleanup_jobs").fetchone()[0]
                    == 0
                )


def test_queue_idle_no_write_tx_and_event_loop_responsive_under_competing_writer(
    monkeypatch, tmp_path: Path
):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)

    # 1) Verify idle polling opens ZERO BEGIN IMMEDIATE write transactions.
    write_tx_calls = 0
    orig_tx = WorkspaceStore.transaction

    @contextmanager
    def counting_tx(self, *, write: bool = False):
        nonlocal write_tx_calls
        if write:
            write_tx_calls += 1
        with orig_tx(self, write=write) as conn:
            yield conn

    async def run_scenario():
        nonlocal write_tx_calls
        queue_service = IndexQueueService(mgr, poll_interval=0.05)
        await queue_service.start()
        try:
            monkeypatch.setattr(WorkspaceStore, "transaction", counting_tx)
            write_tx_calls = 0
            await asyncio.sleep(0.22)
            assert write_tx_calls == 0
        finally:
            monkeypatch.undo()
            await queue_service.aclose()

        # 2) Build async FastAPI app with wired IndexQueueService and test event-loop
        #    responsiveness while a separate SQLite connection holds BEGIN IMMEDIATE!
        app = FastAPI()
        app.state.workspace = mgr
        register_workspace_errors(app)
        app.include_router(sources_router, prefix="/api/v1")
        app.include_router(index_router, prefix="/api/v1")

        @app.get("/api/v1/health")
        async def health():
            return {"ok": True}

        queue_service2 = attach_index_service(app, mgr, poll_interval=0.05)
        await queue_service2.start()

        # Seed a queued source first, then pause extraction briefly only after lock check.
        src_id = str(uuid.uuid4())
        now = utc_now()
        payload = b"Queue responsiveness under competing SQLite writer.\n"
        with mgr.lease() as store:
            storage_key = f"{nbs['a']}/{src_id}.txt"
            target = store.originals / storage_key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            db_path = store.db_path

        # Separate SQLite writer grabs BEGIN IMMEDIATE and holds the write lock for 0.45s.
        ext_conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
        ext_conn.execute("PRAGMA foreign_keys = ON")
        ext_conn.execute("BEGIN IMMEDIATE")
        try:
            # Insert a queued job using the external writer BEFORE committing, or commit
            # a queued job first and immediately re-acquire BEGIN IMMEDIATE!
            ext_conn.execute(
                "INSERT INTO sources "
                "(id, notebook_id, filename, storage_key, mime, size, sha256, "
                "created_at, version, index_status, kind) "
                "VALUES (?, ?, 'locked.txt', ?, 'text/plain', ?, ?, ?, 1, 'not_indexed', 'text')",
                (src_id, nbs["a"], storage_key, len(payload), hashlib.sha256(payload).hexdigest(), now),
            )
            ext_conn.execute(
                "INSERT INTO source_index_jobs "
                "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                "VALUES (?, ?, 1, 'queued', ?, ?)",
                (src_id, nbs["a"], now, now),
            )
            ext_conn.commit()

            # Now hold BEGIN IMMEDIATE on the separate writer while waking IndexQueueService!
            ext_conn.execute("BEGIN IMMEDIATE")
            queue_service2.notify()
            await asyncio.sleep(0.05)

            # While _claim_next_job is blocked on SQLite's write lock in a worker thread,
            # the asyncio event loop MUST stay responsive to HTTP health & read requests!
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1"
            ) as async_client:
                t0 = time.monotonic()
                for _ in range(5):
                    h_res = await async_client.get("/api/v1/health")
                    assert h_res.status_code == 200
                    s_res = await async_client.get(f"/api/v1/notebooks/{nbs['a']}/sources")
                    assert s_res.status_code == 200
                elapsed = time.monotonic() - t0
                assert elapsed < 0.35, f"Event loop stalled under SQLite lock ({elapsed:.2f}s)"
        finally:
            if ext_conn.in_transaction:
                ext_conn.rollback()
            ext_conn.close()

        # Once the competing writer releases the lock, the queued job finishes cleanly!
        assert await queue_service2.wait_idle(timeout=5.0)
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                status = conn.execute(
                    "SELECT index_status FROM sources WHERE id = ?", (src_id,)
                ).fetchone()["index_status"]
                assert status == "ready"
        await queue_service2.aclose()
        assert available_index_slots() == MAX_CONCURRENT_INDEX_JOBS
        assert active_index_source_ids() == frozenset()

    asyncio.run(run_scenario())


def test_queue_no_slot_leak_on_sqlite_commit_fault_and_shutdown_cancellation(
    monkeypatch, tmp_path: Path
):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)

    def _seed_queued_source(name: str, body: bytes) -> str:
        sid = str(uuid.uuid4())
        now = utc_now()
        with mgr.lease() as store:
            key = f"{nbs['a']}/{sid}.txt"
            path = store.originals / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO sources "
                    "(id, notebook_id, filename, storage_key, mime, size, sha256, "
                    "created_at, version, index_status, kind) "
                    "VALUES (?, ?, ?, ?, 'text/plain', ?, ?, ?, 1, 'not_indexed', 'text')",
                    (sid, nbs["a"], name, key, len(body), hashlib.sha256(body).hexdigest(), now),
                )
                conn.execute(
                    "INSERT INTO source_index_jobs "
                    "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                    "VALUES (?, ?, 1, 'queued', ?, ?)",
                    (sid, nbs["a"], now, now),
                )
        return sid

    s1 = _seed_queued_source("fault1.txt", b"slot leak fault test 1\n")
    s2 = _seed_queued_source("fault2.txt", b"slot leak fault test 2\n")

    # 1) Inject SQLite commit failure during _claim_next_job -> ZERO leaked slots!
    orig_tx = WorkspaceStore.transaction
    fault_armed = {"fail_once": True}

    @contextmanager
    def fault_on_claim_commit(self, *, write: bool = False):
        with orig_tx(self, write=write) as conn:
            yield conn
            if write and fault_armed["fail_once"]:
                fault_armed["fail_once"] = False
                raise sqlite3.OperationalError("injected commit error after UPDATE")

    async def run_fault_and_cancel():
        service = IndexQueueService(mgr, poll_interval=0.05)
        monkeypatch.setattr(WorkspaceStore, "transaction", fault_on_claim_commit)
        claimed_during_fault = service._claim_next_job()
        monkeypatch.undo()

        assert claimed_during_fault is None
        assert available_index_slots() == MAX_CONCURRENT_INDEX_JOBS
        assert active_index_source_ids() == frozenset()

        # 2) Now start service with extraction blocked, then shut down via aclose() ->
        #    active slots MUST be released cleanly and unfinished jobs stay durable for restart!
        entered = threading.Event()
        release = threading.Event()

        def blocking_extract(_kind: str, _path: Path):
            entered.set()
            release.wait(timeout=2.0)
            return [
                ExtractedSegment(
                    locator=TextLocator(kind="text", line_start=1, line_end=1),
                    raw_text="after restart",
                    text="after restart",
                )
            ]

        monkeypatch.setattr(index_store, "extract_source", blocking_extract)
        await service.start()
        assert await asyncio.to_thread(entered.wait, 5.0)
        assert available_index_slots() < MAX_CONCURRENT_INDEX_JOBS

        await service.aclose()
        release.set()
        assert available_index_slots() == MAX_CONCURRENT_INDEX_JOBS
        assert active_index_source_ids() == frozenset()

        # Restart a fresh service -> picks up both unfinished jobs cleanly and drains all slots!
        monkeypatch.undo()
        restarted = IndexQueueService(mgr, poll_interval=0.05)
        await restarted.start()
        try:
            assert await restarted.wait_idle(timeout=5.0)
        finally:
            await restarted.aclose()

        assert available_index_slots() == MAX_CONCURRENT_INDEX_JOBS
        assert active_index_source_ids() == frozenset()
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                statuses = {
                    r["id"]: r["index_status"]
                    for r in conn.execute(
                        "SELECT id, index_status FROM sources WHERE id IN (?, ?)",
                        (s1, s2),
                    ).fetchall()
                }
                assert statuses == {s1: "ready", s2: "ready"}

    asyncio.run(run_fault_and_cancel())
