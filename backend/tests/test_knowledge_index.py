"""Focused tests for P2-03 schema migration 2, versioned indexing, concurrency, and chunk loading."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    register_workspace_errors,
    utc_now,
)
from backend.workspace.db import MIGRATIONS
from backend.workspace.knowledge import index_store
from backend.workspace.knowledge.contracts import (
    INDEX_VERSION,
    ExtractedSegment,
    PdfLocator,
    TextLocator,
)
from backend.workspace.knowledge.index_routes import router as index_router
from backend.workspace.knowledge.index_store import load_current_chunks, rebuild_index
from backend.workspace.sources import router as sources_router
from backend.tests.test_knowledge_extract import _make_multipage_pdf

WORKSPACE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _build_app(manager: WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(sources_router, prefix="/api/v1")
    app.include_router(index_router, prefix="/api/v1")
    return app


def _seed_two_courses(manager: WorkspaceManager) -> dict[str, str]:
    now = utc_now()
    nb_py = str(uuid.uuid4())
    nb_econ = str(uuid.uuid4())
    nb_arch = str(uuid.uuid4())
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            conn.executemany(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (nb_py, "Python 数据分析", "Course 1", 0, now, now),
                    (nb_econ, "经济学基础", "Course 2", 0, now, now),
                    (nb_arch, "归档课程", "Archived", 1, now, now),
                ],
            )
    return {"py": nb_py, "econ": nb_econ, "archived": nb_arch}


def _upload(client: TestClient, notebook_id: str, filename: str, payload: bytes) -> dict:
    res = client.post(
        f"/api/v1/notebooks/{notebook_id}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": (filename, payload, "application/octet-stream")},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _create_phase1_v1_database(root: Path) -> dict[str, str]:
    """Create an authentic Phase 1 (schema version 1) workspace DB before migration 2 runs."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "originals").mkdir(exist_ok=True)
    (root / "previews").mkdir(exist_ok=True)
    (root / "staging").mkdir(exist_ok=True)
    db_path = root / "workspace.sqlite3"

    now = utc_now()
    nb_id = str(uuid.uuid4())
    pdf_id = str(uuid.uuid4())
    png_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    msg_u = str(uuid.uuid4())
    msg_a = str(uuid.uuid4())

    pdf_bytes = _make_multipage_pdf(["Legacy Phase 1 PDF page 1"])
    png_bytes = b"\x89PNG\r\n\x1a\nfake"
    pdf_key = f"{nb_id}/{pdf_id}.pdf"
    png_key = f"{nb_id}/{png_id}.png"
    (root / "originals" / nb_id).mkdir(parents=True, exist_ok=True)
    (root / "originals" / pdf_key).write_bytes(pdf_bytes)
    (root / "originals" / png_key).write_bytes(png_bytes)

    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "CREATE TABLE schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        v1_version, v1_name, v1_stmts = MIGRATIONS[0]
        assert v1_version == 1
        for sql in v1_stmts:
            conn.execute(sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (v1_version, v1_name, now),
        )
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (nb_id, "Phase 1 Course", "Legacy", now, now),
        )
        conn.execute(
            "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
            "created_at, version, index_status, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'not_indexed', 'pdf')",
            (
                pdf_id,
                nb_id,
                "legacy.pdf",
                pdf_key,
                "application/pdf",
                len(pdf_bytes),
                hashlib.sha256(pdf_bytes).hexdigest(),
                now,
            ),
        )
        conn.execute(
            "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
            "created_at, version, index_status, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'not_indexed', 'image')",
            (
                png_id,
                nb_id,
                "diagram.png",
                png_key,
                "image/png",
                len(png_bytes),
                hashlib.sha256(png_bytes).hexdigest(),
                now,
            ),
        )
        conn.execute(
            "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (conv_id, nb_id, "Legacy Thread", now, now),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, 1, 'user', ?, ?, 'complete')",
            (msg_u, conv_id, json.dumps({"text": "Old question"}), now),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, 2, 'assistant', ?, ?, 'complete')",
            (msg_a, conv_id, json.dumps({"text": "Old answer"}), now),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "nb_id": nb_id,
        "pdf_id": pdf_id,
        "png_id": png_id,
        "conv_id": conv_id,
        "msg_u": msg_u,
        "msg_a": msg_a,
    }


def test_sqlite_v1_to_v2_upgrade_constraints_and_legacy_preservation(tmp_path: Path):
    cfg = tmp_path / "cfg"
    data = tmp_path / "legacy_data"
    legacy = _create_phase1_v1_database(data)

    # Opening WorkspaceManager upgrades schema 1 -> 2 in place.
    mgr = WorkspaceManager(config_root=cfg, data_root=data)
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            versions = [
                r["version"]
                for r in conn.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()
            ]
            from backend.workspace.db import MIGRATIONS
            latest_ver = MIGRATIONS[-1][0]
            assert versions == list(range(1, latest_ver + 1))
            assert conn.execute("PRAGMA user_version").fetchone()[0] == latest_ver

            # Legacy PDF stays not_indexed; legacy image is backfilled to not_indexed by migration 9.
            statuses = {
                r["id"]: r["index_status"]
                for r in conn.execute("SELECT id, index_status FROM sources").fetchall()
            }
            assert statuses[legacy["pdf_id"]] == "not_indexed"
            assert statuses[legacy["png_id"]] == "not_indexed"

            # Legacy messages are preserved untouched without rewriting content_json.
            msgs = conn.execute(
                "SELECT id, content_json FROM messages ORDER BY position ASC"
            ).fetchall()
            assert [(m["id"], json.loads(m["content_json"])) for m in msgs] == [
                (legacy["msg_u"], {"text": "Old question"}),
                (legacy["msg_a"], {"text": "Old answer"}),
            ]

            # Exact table column names match the Phase 2 contract.
            chunk_cols = [
                r["name"] for r in conn.execute("PRAGMA table_info(source_chunks)").fetchall()
            ]
            assert chunk_cols == [
                "id",
                "notebook_id",
                "source_id",
                "source_version",
                "index_version",
                "ordinal",
                "locator_json",
                "text",
            ]
            turn_cols = [
                r["name"] for r in conn.execute("PRAGMA table_info(answer_turns)").fetchall()
            ]
            assert turn_cols == [
                "conversation_id",
                "run_id",
                "request_hash",
                "user_message_id",
                "assistant_message_id",
                "request_meta_json",
            ]

        # Enforce composite FK on source_chunks (cannot associate chunk with wrong notebook_id).
        other_nb = str(uuid.uuid4())
        other_conv = str(uuid.uuid4())
        other_msg = str(uuid.uuid4())
        with store.transaction(write=True) as conn:
            now = utc_now()
            conn.execute(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, 'Other', '', 0, ?, ?)",
                (other_nb, now, now),
            )
            conn.execute(
                "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
                "VALUES (?, ?, 'Other Conv', ?, ?)",
                (other_conv, other_nb, now, now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                "VALUES (?, ?, 1, 'user', '{\"text\":\"x\"}', ?, 'complete')",
                (other_msg, other_conv, now),
            )

        with pytest.raises(sqlite3.IntegrityError):
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO source_chunks "
                    "(id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                    "VALUES (?, ?, ?, 1, 1, 1, '{\"kind\":\"pdf\",\"page\":1}', 'bad fk')",
                    (str(uuid.uuid4()), other_nb, legacy["pdf_id"]),
                )

        # Enforce answer_turns foreign keys to messages in the SAME conversation.
        with pytest.raises(sqlite3.IntegrityError):
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO answer_turns "
                    "(conversation_id, run_id, request_hash, user_message_id, assistant_message_id) "
                    "VALUES (?, ?, 'hash', ?, ?)",
                    (legacy["conv_id"], str(uuid.uuid4()), legacy["msg_u"], other_msg),
                )

        # Valid answer_turns insert referencing same conversation's messages succeeds.
        run_id = str(uuid.uuid4())
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO answer_turns "
                "(conversation_id, run_id, request_hash, user_message_id, assistant_message_id) "
                "VALUES (?, ?, 'hash-ok', ?, ?)",
                (legacy["conv_id"], run_id, legacy["msg_u"], legacy["msg_a"]),
            )
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(("body", "expected"), [
    (br"\ansicpg936 \'d6\'d0\'ce\'c4 73592", "中文 73592"),
    (br"\ansicpg1252 caf\'e9", "café"),
    (br"\uc1\u20013?\u25991? \u-10179?\u-8704?", "中文 😀"),
    (br"\ansicpg936\uc2\u20013\'d6\'d0\u25991\'ce\'c4", "中文"),
    (br"\uc0\u20013{\uc1\u25991?}\u23383X", "中文字X"),
    (br"Formula \{x\} and C:\\docs", r"Formula {x} and C:\docs"),
])
def test_builtin_rtf_non_ascii_reaches_the_index(tmp_path: Path, body: bytes, expected: str):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nb = _seed_two_courses(mgr)["py"]
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")
    original = br"{\rtf1\ansi " + body + b"}"
    src = _upload(client, nb, "sample.rtf", original)["id"]
    url = f"/api/v1/notebooks/{nb}/sources/{src}"
    result = client.post(url + "/index", headers=WORKSPACE_HEADERS)
    assert result.status_code == 200, result.text
    with mgr.lease() as store, store.transaction(write=False) as conn:
        assert [c.text for c in load_current_chunks(conn, nb, [src])] == [expected]
    assert client.get(url + "/file?download=1").content == original


def test_builtin_rtf_provenance_and_previously_mislabeled_chunks(tmp_path: Path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nb = _seed_two_courses(mgr)["py"]
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")
    src = _upload(client, nb, "body.rtf", br"{\rtf1\ansi Course evidence code 73592.}")["id"]
    response = client.post(f"/api/v1/notebooks/{nb}/sources/{src}/index", headers=WORKSPACE_HEADERS)
    assert response.status_code == 200, response.text
    with mgr.lease() as store, store.transaction(write=True) as conn:
        stored = json.loads(conn.execute(
            "SELECT locator_json FROM source_chunks WHERE source_id = ?", (src,)
        ).fetchone()[0])
        assert stored["kind"] == "parsed" and stored["parser_id"] == "builtin"
        stored["parser_id"] = "mineru"
        conn.execute("UPDATE source_chunks SET locator_json = ? WHERE source_id = ?", (json.dumps(stored), src))
        assert load_current_chunks(conn, nb, [src])[0].locator.parser_id == "builtin"
        assert json.loads(conn.execute(
            "SELECT locator_json FROM source_chunks WHERE source_id = ?", (src,)
        ).fetchone()[0]) == stored
        conn.execute("UPDATE source_parse_meta SET parser_id = 'mineru' WHERE source_id = ?", (src,))
        assert load_current_chunks(conn, nb, [src])[0].locator.parser_id == "mineru"
        conn.execute("UPDATE source_parse_meta SET parser_id = 'builtin', source_version = source_version + 1 "
                     "WHERE source_id = ?", (src,))
        assert load_current_chunks(conn, nb, [src])[0].locator.parser_id == "mineru"


def test_index_route_guards_two_courses_and_load_current_chunks_isolation(tmp_path: Path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_two_courses(mgr)
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    c1 = _upload(
        client,
        nbs["py"],
        "数据清洗.pdf",
        _make_multipage_pdf(["fillna fills missing values", "dropna removes missing rows"]),
    )
    c2 = _upload(
        client,
        nbs["py"],
        "表格处理.md",
        "# 表格处理\n\ngroupby 用于按列分组汇总。\n".encode("utf-8"),
    )
    e1 = _upload(
        client,
        nbs["econ"],
        "市场均衡.pdf",
        _make_multipage_pdf(
            ["Demand curve slopes downward.", "Equilibrium price satisfies Qd = Qs."]
        ),
    )
    # Image upload is now indexable (not_indexed); legacy .doc stays unsupported.
    from PIL import Image
    import io

    img_buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(img_buf, format="PNG")
    img = _upload(client, nbs["py"], "chart.png", img_buf.getvalue())
    assert c1["index_status"] == "not_indexed"
    assert c2["index_status"] == "not_indexed"
    assert img["index_status"] == "not_indexed"

    # Seed an unsupported binary document row to verify 415 index_unsupported guard remains active.
    legacy_doc_id = str(uuid.uuid4())
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO sources "
                "(id, notebook_id, filename, storage_key, mime, size, sha256, created_at, version, index_status, kind) "
                "VALUES (?, ?, 'legacy.bin', ?, 'application/octet-stream', 8, 'deadbeef00', ?, 1, 'unsupported', 'document')",
                (legacy_doc_id, nbs["py"], f"{nbs['py']}/{legacy_doc_id}.bin", utc_now()),
            )
            doc_path = store.originals / f"{nbs['py']}/{legacy_doc_id}.bin"
            doc_path.parent.mkdir(parents=True, exist_ok=True)
            doc_path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")

    # Guard enforcement (missing Origin/Action -> 403) and unexpected body -> 422.
    assert client.post(f"/api/v1/notebooks/{nbs['py']}/sources/{c1['id']}/index").status_code == 403
    bad_body = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{c1['id']}/index",
        headers=WORKSPACE_HEADERS,
        json={"force": True},
    )
    assert bad_body.status_code == 422
    assert bad_body.json()["detail"]["code"] == "invalid_input"

    # Unsupported format returns 415 index_unsupported.
    unsup = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{legacy_doc_id}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert unsup.status_code == 415
    assert unsup.json()["detail"]["code"] == "index_unsupported"

    # Cross-course indexing returns 404.
    cross = client.post(
        f"/api/v1/notebooks/{nbs['econ']}/sources/{c1['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert cross.status_code == 404

    # Index C1, C2, and E1 via HTTP route.
    for nb_id, src in ((nbs["py"], c1), (nbs["py"], c2), (nbs["econ"], e1)):
        res = client.post(
            f"/api/v1/notebooks/{nb_id}/sources/{src['id']}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert res.status_code == 200, res.text
        assert res.json()["index_status"] == "ready"

    # Verify load_current_chunks enforces course isolation, filenames, empty list, and strict errors.
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            assert load_current_chunks(conn, nbs["py"], []) == []

            py_chunks = load_current_chunks(conn, nbs["py"], [c2["id"], c1["id"]])
            assert len(py_chunks) >= 3
            assert {c.notebook_id for c in py_chunks} == {nbs["py"]}
            assert {c.filename for c in py_chunks} == {"数据清洗.pdf", "表格处理.md"}
            assert any(
                c.filename == "数据清洗.pdf" and c.locator == PdfLocator(kind="pdf", page=2)
                for c in py_chunks
            )
            assert any(
                c.filename == "表格处理.md"
                and c.locator == TextLocator(kind="text", line_start=3, line_end=3)
                for c in py_chunks
            )

            # Cross-course ID in selection must raise 404 not_found (no partial evidence).
            with pytest.raises(WorkspaceError) as cross_err:
                load_current_chunks(conn, nbs["py"], [c1["id"], e1["id"]])
            assert cross_err.value.status == 404
            assert cross_err.value.code == "not_found"

            # Archived notebook must raise 404 not_found.
            with pytest.raises(WorkspaceError) as arch_err:
                load_current_chunks(conn, nbs["archived"], [])
            assert arch_err.value.status == 404

            # Duplicate selected IDs rejected with 422.
            with pytest.raises(WorkspaceError) as dup_err:
                load_current_chunks(conn, nbs["py"], [c1["id"], c1["id"]])
            assert dup_err.value.status == 422


def test_version_filtering_stale_ready_flag_and_failure_preservation(monkeypatch, tmp_path: Path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_two_courses(mgr)
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    doc = _upload(client, nbs["py"], "notes.txt", b"line one\nline two\n")

    # 1) Initial indexing failure marks source as 'failed'.
    def fail_parse(*_args, **_kwargs):
        raise WorkspaceError(422, "index_parse_failed", "simulated parse failure")

    monkeypatch.setattr(index_store, "extract_source", fail_parse)
    fail_res = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{doc['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert fail_res.status_code == 422
    assert fail_res.json()["detail"]["code"] == "index_parse_failed"
    listed = client.get(f"/api/v1/notebooks/{nbs['py']}/sources").json()
    assert listed[0]["index_status"] == "failed"

    # Non-ready source raises 409 source_not_ready in load_current_chunks.
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            with pytest.raises(WorkspaceError) as not_ready:
                load_current_chunks(conn, nbs["py"], [doc["id"]])
            assert not_ready.value.status == 409
            assert not_ready.value.code == "source_not_ready"

    # 2) Successful rebuild publishes chunks and sets status='ready'.
    monkeypatch.setattr(
        index_store,
        "extract_source",
        lambda _kind, _path: [
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=1, line_end=1),
                raw_text="stable v1 text",
                text="stable v1 text",
            )
        ],
    )
    ok_res = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{doc['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["index_status"] == "ready"

    # 3) Subsequent failure on SAME version preserves prior ready status AND chunks!
    monkeypatch.setattr(index_store, "extract_source", fail_parse)
    fail_again = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{doc['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert fail_again.status_code == 422
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            row = conn.execute(
                "SELECT index_status FROM sources WHERE id = ?", (doc["id"],)
            ).fetchone()
            assert row["index_status"] == "ready"
            chunks = load_current_chunks(conn, nbs["py"], [doc["id"]])
            assert len(chunks) == 1
            assert chunks[0].text == "stable v1 text"

    # 4) Algorithm index_version mismatch raises 409 source_not_ready even when status='ready'.
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE source_chunks SET index_version = ? WHERE source_id = ?",
                (INDEX_VERSION + 1, doc["id"]),
            )
        with store.transaction(write=False) as conn:
            with pytest.raises(WorkspaceError) as alg_err:
                load_current_chunks(conn, nbs["py"], [doc["id"]])
            assert alg_err.value.status == 409
            assert alg_err.value.code == "source_not_ready"

    # 5) Successful rebuild atomically replaces stale algorithm chunks with current INDEX_VERSION.
    monkeypatch.setattr(
        index_store,
        "extract_source",
        lambda _kind, _path: [
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=1, line_end=1),
                raw_text="rebuilt current text",
                text="rebuilt current text",
            )
        ],
    )
    rebuilt_res = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{doc['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert rebuilt_res.status_code == 200
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT index_version, text FROM source_chunks WHERE source_id = ?",
                (doc["id"],),
            ).fetchall()
            assert [(r["index_version"], r["text"]) for r in rows] == [
                (INDEX_VERSION, "rebuilt current text")
            ]

    # 6) Bumping source.version without reindexing makes stale 'ready' flag raise 409 source_not_ready!
    monkeypatch.setattr(index_store, "extract_source", fail_parse)
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET version = 2 WHERE id = ?", (doc["id"],))
        with store.transaction(write=False) as conn:
            with pytest.raises(WorkspaceError) as stale_err:
                load_current_chunks(conn, nbs["py"], [doc["id"]])
            assert stale_err.value.status == 409
            assert stale_err.value.code == "source_not_ready"

    # 5) Failed index on NEW version=2 does NOT preserve stale ready flag -> marks 'failed'.
    fail_v2 = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{doc['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert fail_v2.status_code == 422
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            assert (
                conn.execute(
                    "SELECT index_status FROM sources WHERE id = ?", (doc["id"],)
                ).fetchone()["index_status"]
                == "failed"
            )

    # 6) Empty extraction transitions cleanly to no_text and clears prior chunks.
    monkeypatch.setattr(index_store, "extract_source", lambda _kind, _path: [])
    no_text_res = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{doc['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert no_text_res.status_code == 200
    assert no_text_res.json()["index_status"] == "no_text"
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM source_chunks WHERE source_id = ?", (doc["id"],)
            ).fetchone()[0]
            assert cnt == 0


def test_concurrency_per_source_and_global_two_slot_limit(monkeypatch, tmp_path: Path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_two_courses(mgr)
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    s1 = _upload(client, nbs["py"], "a.txt", b"doc a")
    s2 = _upload(client, nbs["py"], "b.txt", b"doc b")
    s3 = _upload(client, nbs["py"], "c.txt", b"doc c")

    entered = threading.Event()
    entered_count = 0
    entered_lock = threading.Lock()
    release = threading.Event()

    def slow_extract(_kind: str, _path: Path):
        nonlocal entered_count
        with entered_lock:
            entered_count += 1
            if entered_count >= 2:
                entered.set()
        assert release.wait(timeout=5)
        return [
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=1, line_end=1),
                raw_text="ok",
                text="ok",
            )
        ]

    monkeypatch.setattr(index_store, "extract_source", slow_extract)

    results: list[tuple[str, object]] = []

    def run_bg(src_id: str):
        try:
            res = asyncio.run(rebuild_index(mgr, nbs["py"], src_id))
            results.append((src_id, res.index_status))
        except Exception as exc:  # pragma: no cover
            results.append((src_id, exc))

    t1 = threading.Thread(target=run_bg, args=(s1["id"],))
    t2 = threading.Thread(target=run_bg, args=(s2["id"],))
    t1.start()
    t2.start()
    assert entered.wait(timeout=5)

    # Same-source duplicate index -> 409 index_busy
    dup_resp = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{s1['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert dup_resp.status_code == 409
    assert dup_resp.json()["detail"]["code"] == "index_busy"

    # Third distinct source when 2 slots are occupied -> 409 index_busy
    third_resp = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{s3['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert third_resp.status_code == 409
    assert third_resp.json()["detail"]["code"] == "index_busy"

    release.set()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert sorted(results) == sorted([(s1["id"], "ready"), (s2["id"], "ready")])

    # Once slots are released, third source indexes cleanly.
    ok_third = client.post(
        f"/api/v1/notebooks/{nbs['py']}/sources/{s3['id']}/index",
        headers=WORKSPACE_HEADERS,
    )
    assert ok_third.status_code == 200
    assert ok_third.json()["index_status"] == "ready"


def test_retrieval_budgets_16_sources_and_6000_chunks(tmp_path: Path):
    from backend.workspace.knowledge.contracts import (
        MAX_CANDIDATE_CHUNKS,
        MAX_SELECTED_SOURCES,
    )

    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_two_courses(mgr)
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    source_ids: list[str] = []
    for i in range(MAX_SELECTED_SOURCES + 1):
        src = _upload(client, nbs["py"], f"s{i}.txt", f"unique content {i}".encode("utf-8"))
        source_ids.append(src["id"])

    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            with pytest.raises(WorkspaceError) as too_many_sources:
                load_current_chunks(conn, nbs["py"], source_ids)
            assert too_many_sources.value.code == "retrieval_budget_exceeded"

        # Seed 6 ready sources exceeding MAX_CANDIDATE_CHUNKS total directly to test chunk budget.
        per_source = (MAX_CANDIDATE_CHUNKS // 5) + 1
        six_ids = source_ids[:6]
        with store.transaction(write=True) as conn:
            for sid in six_ids:
                conn.execute(
                    "UPDATE sources SET index_status = 'ready' WHERE id = ?", (sid,)
                )
                conn.executemany(
                    "INSERT INTO source_chunks "
                    "(id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                    "VALUES (?, ?, ?, 1, ?, ?, ?, ?)",
                    [
                        (
                            str(uuid.uuid4()),
                            nbs["py"],
                            sid,
                            INDEX_VERSION,
                            ordinal,
                            '{"kind":"text","line_start":1,"line_end":1}',
                            f"chunk {ordinal}",
                        )
                        for ordinal in range(1, per_source + 1)
                    ],
                )
        with store.transaction(write=False) as conn:
            with pytest.raises(WorkspaceError) as too_many_chunks:
                load_current_chunks(conn, nbs["py"], six_ids)
            assert too_many_chunks.value.code == "retrieval_budget_exceeded"

            # Selecting 4 of them (<= MAX_CANDIDATE_CHUNKS) succeeds cleanly.
            ok_chunks = load_current_chunks(conn, nbs["py"], six_ids[:4])
            assert len(ok_chunks) == per_source * 4


def test_storage_migration_preserves_chunks_verifies_fk_and_blocks_stale_publish(
    monkeypatch, tmp_path: Path
):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old_root"
    new_root = tmp_path / "new_root"
    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    nbs = _seed_two_courses(mgr)
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    s1 = _upload(client, nbs["py"], "guide.md", b"# Guide\n\nMigration test line.\n")
    s2 = _upload(client, nbs["py"], "inflight.txt", b"In-flight extraction line.\n")

    # Index s1 and seed a conversation + answer_turns row before migration.
    assert (
        client.post(
            f"/api/v1/notebooks/{nbs['py']}/sources/{s1['id']}/index",
            headers=WORKSPACE_HEADERS,
        ).status_code
        == 200
    )
    conv_id = str(uuid.uuid4())
    msg_u = str(uuid.uuid4())
    msg_a = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    now = utc_now()
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
                "VALUES (?, ?, 'Thread', ?, ?)",
                (conv_id, nbs["py"], now, now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                "VALUES (?, ?, 1, 'user', '{\"text\":\"Q\"}', ?, 'complete')",
                (msg_u, conv_id, now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                "VALUES (?, ?, 2, 'assistant', '{\"text\":\"A\"}', ?, 'complete')",
                (msg_a, conv_id, now),
            )
            conn.execute(
                "INSERT INTO answer_turns "
                "(conversation_id, run_id, request_hash, user_message_id, assistant_message_id) "
                "VALUES (?, ?, 'req-hash', ?, ?)",
                (conv_id, run_id, msg_u, msg_a),
            )

    # Start indexing s2, pause outside the workspace lease, migrate workspace to new_root,
    # then resume extraction -> publish MUST be rejected with 409 workspace_changed
    # and MUST NOT write to either old_root or new_root!
    entered_extract = threading.Event()
    resume_extract = threading.Event()

    def paused_extract(_kind: str, _path: Path):
        entered_extract.set()
        assert resume_extract.wait(timeout=5)
        return [
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=1, line_end=1),
                raw_text="In-flight extraction line.",
                text="In-flight extraction line.",
            )
        ]

    monkeypatch.setattr(index_store, "extract_source", paused_extract)
    bg_errors: list[Exception] = []

    def run_s2():
        try:
            asyncio.run(rebuild_index(mgr, nbs["py"], s2["id"]))
        except Exception as exc:
            bg_errors.append(exc)

    worker = threading.Thread(target=run_s2)
    worker.start()
    assert entered_extract.wait(timeout=5)

    # Workspace lease is free during extraction, so migrate() succeeds immediately!
    mgr.migrate(new_root)
    resume_extract.set()
    worker.join(timeout=5)

    assert len(bg_errors) == 1
    assert isinstance(bg_errors[0], WorkspaceError)
    assert bg_errors[0].status == 409
    assert bg_errors[0].code == "workspace_changed"

    # Restart WorkspaceManager from config and verify s1 chunks & answer_turns migrated cleanly,
    # while s2 stayed not_indexed in both new_root and old_root.
    restarted = WorkspaceManager(config_root=cfg, data_root=old_root)
    assert restarted.settings()["path"] == str(new_root.resolve())
    with restarted.lease() as new_store:
        with new_store.transaction(write=False) as conn:
            chunks = load_current_chunks(conn, nbs["py"], [s1["id"]])
            assert len(chunks) == 2
            assert any("Migration test line." in c.text for c in chunks)
            s2_status = conn.execute(
                "SELECT index_status FROM sources WHERE id = ?", (s2["id"],)
            ).fetchone()["index_status"]
            assert s2_status == "not_indexed"
            turn_count = conn.execute("SELECT COUNT(*) FROM answer_turns").fetchone()[0]
            assert turn_count == 1
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # Verify migration verification catches foreign key violations in source DB.
    bad_db = tmp_path / "broken_fk.sqlite3"
    dst_db = tmp_path / "broken_fk_dst.sqlite3"
    restarted_store_db = new_root / "workspace.sqlite3"
    bad_db.write_bytes(restarted_store_db.read_bytes())
    raw_conn = sqlite3.connect(bad_db)
    try:
        raw_conn.execute("PRAGMA foreign_keys = OFF")
        raw_conn.execute(
            "INSERT INTO answer_turns "
            "(conversation_id, run_id, request_hash, user_message_id, assistant_message_id) "
            "VALUES (?, ?, 'bad', ?, ?)",
            (conv_id, str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())),
        )
        raw_conn.commit()
    finally:
        raw_conn.close()
    with pytest.raises(WorkspaceError) as fk_err:
        restarted._backup_and_verify_sqlite(bad_db, dst_db)
    assert fk_err.value.status == 500
    assert fk_err.value.code == "migration_failed"
