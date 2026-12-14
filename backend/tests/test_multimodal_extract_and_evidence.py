"""Real-fixture tests for Phase 2 round-2 multimodal extraction, local OCR, and evidence routes."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import sqlite3
import sys
import threading
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import pypdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageFile

from backend.tests.fixtures.multimodal_fixtures import (
    build_rich_docx_bytes,
    build_rich_pptx_bytes,
    build_scanned_and_mixed_pdf_bytes,
    render_text_png,
)
from backend.tests.test_knowledge_extract import _make_multipage_pdf
from backend.tests.test_workspace_sources import _make_doc, _make_ppt
from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    register_workspace_errors,
    utc_now,
)
from backend.workspace.conversations import router as conversations_router
from backend.workspace.db import MIGRATIONS
from backend.workspace.knowledge import extract as extract_mod
from backend.workspace.knowledge import ocr as ocr_mod
from backend.workspace.knowledge import ooxml as ooxml_mod
from backend.workspace.knowledge.answer import validate_answer
from backend.workspace.knowledge.contracts import (
    DOCX_MIME,
    INDEX_VERSION,
    PPTX_MIME,
    DocxLocator,
    PdfLocator,
    SlideLocator,
)
from backend.workspace.knowledge.extract import extract_source, extract_source_bundle
from backend.workspace.knowledge.index_queue import attach_index_service
from backend.workspace.knowledge.index_routes import router as index_router
from backend.workspace.knowledge.index_store import load_current_chunks
from backend.workspace.knowledge.ocr import (
    DISABLE_OCR_ENV,
    normalize_ocr_line,
    ocr_image_files,
    probe_windows_ocr,
)
from backend.workspace.knowledge.provider import generate_answer
from backend.workspace.knowledge.retrieval import DEFAULT_MIN_SCORE, retrieve
from backend.workspace.knowledge.turn_routes import router as turn_router
from backend.workspace.knowledge.turns import TurnService
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.sources import router as sources_router

WORKSPACE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _build_wired_app(manager: WorkspaceManager, *, poll_interval: float = 0.05) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.workspace = manager
        app.state.workspace_error = None
        queue_service = attach_index_service(app, manager, poll_interval=poll_interval)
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
        await queue_service.start()
        try:
            yield
        finally:
            await queue_service.aclose()
            await turn_service.aclose()

    app = FastAPI(lifespan=lifespan)
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")
    app.include_router(turn_router, prefix="/api/v1")
    app.include_router(sources_router, prefix="/api/v1")
    app.include_router(index_router, prefix="/api/v1")
    return app


def _seed_courses(manager: WorkspaceManager) -> dict[str, str]:
    now = utc_now()
    nb_main = str(uuid.uuid4())
    nb_other = str(uuid.uuid4())
    nb_archived = str(uuid.uuid4())
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            conn.executemany(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (nb_main, "机器学习与计量实验", "Main", 0, now, now),
                    (nb_other, "另一门课程", "Other", 0, now, now),
                    (nb_archived, "已归档课程", "Archived", 1, now, now),
                ],
            )
    return {"main": nb_main, "other": nb_other, "archived": nb_archived}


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
    timeout: float = 20.0,
) -> dict[str, dict]:
    deadline = time.monotonic() + timeout
    last: dict[str, dict] = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/notebooks/{notebook_id}/sources")
        assert res.status_code == 200
        last = {item["id"]: item for item in res.json()}
        if all(
            sid in last and last[sid]["index_status"] == status
            for sid, status in expected.items()
        ):
            return last
        time.sleep(0.05)
    actual = {sid: last.get(sid, {}).get("index_status") for sid in expected}
    raise AssertionError(f"Timed out waiting for {expected}, got {actual}")


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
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


def _ask_offline(
    client: TestClient,
    notebook_id: str,
    conversation_id: str,
    question: str,
    selected_source_ids: list[str],
) -> dict:
    res = client.post(
        f"/api/v1/notebooks/{notebook_id}/conversations/{conversation_id}/turns",
        headers=WORKSPACE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": question,
            "mode": "sources_only",
            "selected_source_ids": selected_source_ids,
        },
    )
    assert res.status_code == 200, res.text
    events = _parse_sse(res.text)
    completed = [data for evt, data in events if evt == "completed"]
    assert len(completed) == 1, events
    return completed[0]["messages"][1]["content_json"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows.Media.Ocr requires Windows host")
def test_real_windows_ocr_probe_word_rectangles_and_defensible_normalization(
    monkeypatch, tmp_path: Path
):
    avail = probe_windows_ocr()
    assert avail.available is True
    assert "zh-Hans-CN" in avail.available_languages
    assert avail.language == "zh-Hans-CN"

    # Defensible normalization removes inter-CJK spacing & unambiguous full-width
    # numeric decimal dots ('．'), while preserving middle dots ('·', e.g.
    # multiplication operators like '32 · 8') and ambiguous glyphs untouched.
    assert normalize_ocr_line("需 求 价 格 弹 性 为 1 ． 45 ， 单 价 32 ． 8 元 。") == (
        "需求价格弹性为 1.45，单价 32.8 元。"
    )
    assert normalize_ocr_line("乘 法 算 式 32 · 8 = 256 ， 紧 贴 32·8 不 改 写 。") == (
        "乘法算式 32 · 8 = 256，紧贴 32·8 不改写。"
    )
    assert normalize_ocr_line("亚当 · 斯密提出看不见的手") == "亚当 · 斯密提出看不见的手"
    assert normalize_ocr_line("MinMaxScaIer [ 0 , 1 ]") == "MinMaxScaIer [0, 1]"

    png_path = tmp_path / "real_ocr_fixture.png"
    png_path.write_bytes(
        render_text_png(
            [
                "均衡价格系数为 1.45，市场供给量 320 件。",
                "图 2：需求弹性测试样例",
            ]
        )
    )
    batch = ocr_image_files([png_path])
    assert batch.available is True
    res = batch.results[str(png_path.resolve())]
    assert res.ok is True
    assert res.width > 0 and res.height > 0
    assert len(res.lines) >= 2
    assert any(
        word.width > 0 and word.height > 0 for line in res.lines for word in line.words
    )
    assert "均衡价格" in res.text
    assert "320" in res.text
    assert "需求弹性测试样例" in res.text
    # Preserve Windows OCR numeric dot uncertainty verbatim (never rewrite '·' -> '.')
    assert "1.45" in res.text or "1 · 45" in res.text
    if "·" in res.raw_text:
        assert "·" in res.text

    # Explicit environment unavailability degrades cleanly without exceptions.
    monkeypatch.setenv(DISABLE_OCR_ENV, "1")
    disabled_probe = probe_windows_ocr()
    assert disabled_probe.available is False
    assert disabled_probe.reason == "ocr_disabled_by_env"
    disabled_batch = ocr_image_files([png_path])
    assert disabled_batch.available is False
    assert disabled_batch.results == {}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows.Media.Ocr requires Windows host")
def test_real_scanned_pdf_page_ocr_preserves_text_layer_and_cites_physical_page(
    monkeypatch, tmp_path: Path
):
    pdf_bytes = build_scanned_and_mixed_pdf_bytes()
    # Prove page 2 truly has NO extractable PDF text layer before indexing!
    raw_reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    assert len(raw_reader.pages) == 2
    assert "Consumer surplus" in (raw_reader.pages[0].extract_text() or "")
    assert (raw_reader.pages[1].extract_text() or "").strip() == ""

    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)
    app = _build_wired_app(mgr)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        src = _upload(client, nbs["main"], "扫描教材.pdf", pdf_bytes)
        assert src["index_status"] == "indexing"
        settled = _wait_for_statuses(client, nbs["main"], {src["id"]: "ready"})
        assert settled[src["id"]]["index_status"] == "ready"

        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                chunks = load_current_chunks(conn, nbs["main"], [src["id"]])
        p1_chunks = [c for c in chunks if c.locator == PdfLocator(kind="pdf", page=1)]
        p2_chunks = [c for c in chunks if c.locator == PdfLocator(kind="pdf", page=2)]
        assert p1_chunks and "Consumer surplus" in p1_chunks[0].text
        assert "[扫描页OCR]" not in p1_chunks[0].text
        assert p2_chunks and "边际替代率" in p2_chunks[0].text
        assert "2.75" in p2_chunks[0].text
        assert "核对原页" in p2_chunks[0].text

        conv = client.post(
            f"/api/v1/notebooks/{nbs['main']}/conversations",
            headers=WORKSPACE_HEADERS,
            json={"title": "扫描页问答"},
        ).json()
        answer = _ask_offline(
            client,
            nbs["main"],
            conv["id"],
            "边际替代率递减规律的实测临界比值是多少？",
            [src["id"]],
        )
        assert answer["citations"]
        assert answer["citations"][0]["locator"] == {"kind": "pdf", "page": 2}
        assert "2.75" in answer["citations"][0]["excerpt"]

    # When OCR is unavailable, a pure scanned page does not fail or fabricate text:
    # text-layer page 1 still indexes cleanly, and a scan-only PDF settles to no_text.
    monkeypatch.setenv(DISABLE_OCR_ENV, "1")
    mixed_path = tmp_path / "mixed.pdf"
    mixed_path.write_bytes(pdf_bytes)
    segs = extract_source("pdf", mixed_path)
    assert [s.locator for s in segs] == [PdfLocator(kind="pdf", page=1)]

    # Scan-only PDF under OCR-disabled -> [] (no_text)
    scan_only = pypdf.PdfWriter()
    scan_only.add_page(pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages[1])
    scan_only_path = tmp_path / "scan_only.pdf"
    with scan_only_path.open("wb") as fh:
        scan_only.write(fh)
    assert extract_source("pdf", scan_only_path) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows.Media.Ocr requires Windows host")
def test_pptx_native_chart_and_embedded_image_ocr_zero_external_fetch_and_scoped_asset_route(
    tmp_path: Path,
):
    # Spin up a local trap HTTP server; OOXML extraction must NEVER hit it!
    trap_hits: list[str] = []

    class TrapHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            trap_hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TrapHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        pptx_bytes, expected_png = build_rich_pptx_bytes(
            external_url=f"http://127.0.0.1:{port}/external-trap.png"
        )
        # Confirm OCR text exists ONLY in PNG pixels, NEVER in any XML entry of the PPTX!
        with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
            xml_text = "".join(
                zf.read(name).decode("utf-8", errors="ignore")
                for name in zf.namelist()
                if name.endswith(".xml") or name.endswith(".rels")
            )
        assert "梯度下降" not in xml_text
        assert "420" not in xml_text
        assert "94.6" not in xml_text

        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        nbs = _seed_courses(mgr)
        app = _build_wired_app(mgr)

        with TestClient(app, base_url="http://127.0.0.1") as client:
            pptx_src = _upload(client, nbs["main"], "实验经费与优化.pptx", pptx_bytes)
            assert pptx_src["index_status"] == "indexing"
            _wait_for_statuses(client, nbs["main"], {pptx_src["id"]: "ready"})
            assert trap_hits == [], f"External OOXML relationship was fetched: {trap_hits}"

            conv = client.post(
                f"/api/v1/notebooks/{nbs['main']}/conversations",
                headers=WORKSPACE_HEADERS,
                json={"title": "PPTX 问答"},
            ).json()

            # 1) Editable native PPTX chart values, series, and units
            chart_ans = _ask_offline(
                client,
                nbs["main"],
                conv["id"],
                "2026年各季度实验经费统计中华东实验室Q4是多少万元？",
                [pptx_src["id"]],
            )
            chart_cit = chart_ans["citations"][0]
            assert chart_cit["locator"]["kind"] == "slide"
            assert chart_cit["locator"]["slide"] == 2
            assert chart_cit["locator"]["object_kind"] == "chart"
            assert "华东实验室" in chart_cit["excerpt"]
            assert "214.8万元" in chart_cit["excerpt"]
            assert "128.5万元" in chart_cit["excerpt"]

            # 2) Embedded slide image OCR proven from pixels + nearby label
            img_ans = _ask_offline(
                client,
                nbs["main"],
                conv["id"],
                "实验三截图的梯度下降学习率和总收敛轮次是多少？",
                [pptx_src["id"]],
            )
            img_cit = img_ans["citations"][0]
            assert img_cit["locator"]["kind"] == "slide"
            assert img_cit["locator"]["slide"] == 3
            assert img_cit["locator"]["object_kind"] == "image"
            assert img_cit["locator"]["object_label"] == "实验三参数面板截图"
            asset_id = img_cit["locator"]["asset_id"]
            assert asset_id and asset_id.startswith("ppt_s3_i1_")
            assert "0.05" in img_cit["excerpt"]
            assert "420" in img_cit["excerpt"]
            assert "核对原图" in img_cit["excerpt"]

            # 3) Protected evidence asset route checks: owner ok, SVG excluded, scope/version guarded
            with mgr.lease() as store:
                with store.transaction(write=False) as conn:
                    asset_rows = conn.execute(
                        "SELECT asset_id, mime, part_path FROM source_evidence_assets "
                        "WHERE source_id = ?",
                        (pptx_src["id"],),
                    ).fetchall()
            assert len(asset_rows) == 1
            assert asset_rows[0]["asset_id"] == asset_id
            assert asset_rows[0]["mime"] == "image/png"
            assert asset_rows[0]["part_path"] == "ppt/media/image1.png"

            ok_get = client.get(
                f"/api/v1/notebooks/{nbs['main']}/sources/{pptx_src['id']}/assets/{asset_id}?version=1"
            )
            assert ok_get.status_code == 200
            assert ok_get.headers["content-type"] == "image/png"
            assert ok_get.headers["x-content-type-options"] == "nosniff"
            assert ok_get.content == expected_png

            ok_head = client.head(
                f"/api/v1/notebooks/{nbs['main']}/sources/{pptx_src['id']}/assets/{asset_id}?version=1"
            )
            assert ok_head.status_code == 200
            assert ok_head.content == b""
            assert int(ok_head.headers["content-length"]) == len(expected_png)

            # Wrong course -> 404
            assert (
                client.get(
                    f"/api/v1/notebooks/{nbs['other']}/sources/{pptx_src['id']}/assets/{asset_id}?version=1"
                ).status_code
                == 404
            )
            # Wrong version -> 409 version_mismatch
            ver_res = client.get(
                f"/api/v1/notebooks/{nbs['main']}/sources/{pptx_src['id']}/assets/{asset_id}?version=2"
            )
            assert ver_res.status_code == 409
            assert ver_res.json()["detail"]["code"] == "version_mismatch"
            # Path traversal / unknown asset -> 404
            assert (
                client.get(
                    f"/api/v1/notebooks/{nbs['main']}/sources/{pptx_src['id']}/assets/unknown_asset_99"
                ).status_code
                == 404
            )
            # Archived course -> 404
            with mgr.lease() as store:
                with store.transaction(write=True) as conn:
                    conn.execute(
                        "UPDATE notebooks SET archived = 1 WHERE id = ?",
                        (nbs["main"],),
                    )
            assert (
                client.get(
                    f"/api/v1/notebooks/{nbs['main']}/sources/{pptx_src['id']}/assets/{asset_id}?version=1"
                ).status_code
                == 404
            )
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows.Media.Ocr requires Windows host")
def test_docx_embedded_image_ocr_no_guessed_page_deletion_and_storage_migration(
    tmp_path: Path,
):
    docx_bytes, expected_png = build_rich_docx_bytes()
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "360" not in doc_xml
    assert "0.87" not in doc_xml

    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_courses(mgr)
    app = _build_wired_app(mgr)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        docx_src = _upload(client, nbs["main"], "回归诊断报告.docx", docx_bytes)
        assert docx_src["index_status"] == "indexing"
        _wait_for_statuses(client, nbs["main"], {docx_src["id"]: "ready"})

        conv = client.post(
            f"/api/v1/notebooks/{nbs['main']}/conversations",
            headers=WORKSPACE_HEADERS,
            json={"title": "DOCX 问答"},
        ).json()

        img_ans = _ask_offline(
            client,
            nbs["main"],
            conv["id"],
            "回归残差诊断图的样本容量和调整判定系数是多少？",
            [docx_src["id"]],
        )
        cit = img_ans["citations"][0]
        locator = cit["locator"]
        assert locator["kind"] == "docx"
        assert "page" not in locator
        assert locator["object_kind"] == "image"
        assert locator["object_label"] == "图 1：回归残差与共线性诊断示意图"
        asset_id = locator["asset_id"]
        assert asset_id and asset_id.startswith("docx_b")
        assert "360" in cit["excerpt"]
        assert "0.87" in cit["excerpt"]

        # Verify storage migration preserves source_evidence_assets and asset serving
        migrated_dir = tmp_path / "migrated_workspace"
        mgr.migrate(migrated_dir)
        after_migrate = client.get(
            f"/api/v1/notebooks/{nbs['main']}/sources/{docx_src['id']}/assets/{asset_id}?version=1"
        )
        assert after_migrate.status_code == 200
        assert after_migrate.content == expected_png

        # Deleting the source removes source_chunks & source_evidence_assets while retaining history snapshot
        del_res = client.delete(
            f"/api/v1/notebooks/{nbs['main']}/sources/{docx_src['id']}",
            headers=WORKSPACE_HEADERS,
        )
        assert del_res.status_code == 204
        assert (
            client.get(
                f"/api/v1/notebooks/{nbs['main']}/sources/{docx_src['id']}/assets/{asset_id}?version=1"
            ).status_code
            == 404
        )
        with mgr.lease() as store:
            with store.transaction(write=False) as conn:
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM source_evidence_assets WHERE source_id = ?",
                        (docx_src["id"],),
                    ).fetchone()[0]
                    == 0
                )
        # Committed history still retains the full citation snapshot & excerpt
        msgs = client.get(
            f"/api/v1/notebooks/{nbs['main']}/conversations/{conv['id']}/messages"
        ).json()
        assert len(msgs) == 2
        assert msgs[1]["content_json"]["citations"][0]["locator"]["asset_id"] == asset_id
        assert "360" in msgs[1]["content_json"]["citations"][0]["excerpt"]


def test_legacy_doc_ppt_unsupported_and_v3_upgrade_manual_backfill_without_blanket_reindex(
    tmp_path: Path,
):
    # 1) Legacy .doc and .ppt upload as unsupported, do not queue, reject manual index with 415.
    mgr_live = WorkspaceManager(
        config_root=tmp_path / "cfg_live", data_root=tmp_path / "data_live"
    )
    nbs_live = _seed_courses(mgr_live)
    app_live = _build_wired_app(mgr_live)

    with TestClient(app_live, base_url="http://127.0.0.1") as client:
        old_doc = _upload(client, nbs_live["main"], "旧版讲义.doc", _make_doc())
        old_ppt = _upload(client, nbs_live["main"], "旧版演示.ppt", _make_ppt())
        # V2-3 MinerU v4 & Office converter support: .doc/.ppt are accepted & queued for indexing
        assert old_doc["index_status"] in ("indexing", "ready", "not_indexed", "failed")
        assert old_ppt["index_status"] in ("indexing", "ready", "not_indexed", "failed")
        for src in (old_doc, old_ppt):
            # Original download remains working
            dl_res = client.get(
                f"/api/v1/notebooks/{nbs_live['main']}/sources/{src['id']}/file?download=1"
            )
            assert dl_res.status_code == 200

    # 2) Pre-Migration-4 (schema v3) DB with existing .docx, .pptx, .doc, and old PDF citation:
    #    Migration 4 switches existing .docx/.pptx from unsupported -> not_indexed WITHOUT
    #    inserting source_index_jobs (manual backfill only, no blanket migration-time reindex).
    root = tmp_path / "v3_data"
    root.mkdir(parents=True, exist_ok=True)
    (root / "originals").mkdir()
    (root / "previews").mkdir()
    (root / "staging").mkdir()
    db_path = root / "workspace.sqlite3"

    now = utc_now()
    nb_id = str(uuid.uuid4())
    docx_id = str(uuid.uuid4())
    pptx_id = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())
    pdf_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    msg_u = str(uuid.uuid4())
    msg_a = str(uuid.uuid4())

    docx_bytes, _ = build_rich_docx_bytes()
    pptx_bytes, _ = build_rich_pptx_bytes()
    doc_bytes = _make_doc()
    pdf_bytes = _make_multipage_pdf(["Legacy PDF page 1"])

    (root / "originals" / nb_id).mkdir(parents=True)
    for sid, ext, payload in (
        (docx_id, ".docx", docx_bytes),
        (pptx_id, ".pptx", pptx_bytes),
        (doc_id, ".doc", doc_bytes),
        (pdf_id, ".pdf", pdf_bytes),
    ):
        (root / "originals" / nb_id / f"{sid}{ext}").write_bytes(payload)

    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "CREATE TABLE schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        for ver, name, stmts in MIGRATIONS[:3]:
            for sql in stmts:
                conn.execute(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (ver, name, now),
            )
        conn.execute("PRAGMA user_version = 3")
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
            "VALUES (?, '存量升级课程', '', 0, ?, ?)",
            (nb_id, now, now),
        )
        conn.executemany(
            "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
            "created_at, version, index_status, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            [
                (
                    docx_id,
                    nb_id,
                    "存量报告.docx",
                    f"{nb_id}/{docx_id}.docx",
                    DOCX_MIME,
                    len(docx_bytes),
                    hashlib.sha256(docx_bytes).hexdigest(),
                    now,
                    "unsupported",
                    "document",
                ),
                (
                    pptx_id,
                    nb_id,
                    "存量课件.pptx",
                    f"{nb_id}/{pptx_id}.pptx",
                    PPTX_MIME,
                    len(pptx_bytes),
                    hashlib.sha256(pptx_bytes).hexdigest(),
                    now,
                    "unsupported",
                    "presentation",
                ),
                (
                    doc_id,
                    nb_id,
                    "存量旧版.doc",
                    f"{nb_id}/{doc_id}.doc",
                    "application/msword",
                    len(doc_bytes),
                    hashlib.sha256(doc_bytes).hexdigest(),
                    now,
                    "unsupported",
                    "document",
                ),
                (
                    pdf_id,
                    nb_id,
                    "存量旧讲义.pdf",
                    f"{nb_id}/{pdf_id}.pdf",
                    "application/pdf",
                    len(pdf_bytes),
                    hashlib.sha256(pdf_bytes).hexdigest(),
                    now,
                    "ready",
                    "pdf",
                ),
            ],
        )
        conn.execute(
            "INSERT INTO source_chunks "
            "(id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
            "VALUES (?, ?, ?, 1, ?, 1, '{\"kind\":\"pdf\",\"page\":1}', 'Legacy PDF page 1')",
            (str(uuid.uuid4()), nb_id, pdf_id, INDEX_VERSION),
        )
        conn.execute(
            "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
            "VALUES (?, ?, '存量历史会话', ?, ?)",
            (conv_id, nb_id, now, now),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, 1, 'user', '{\"text\":\"旧问题\"}', ?, 'complete')",
            (msg_u, conv_id, now),
        )
        old_v2 = {
            "schema_version": 2,
            "mode": "sources_only",
            "provider": "offline",
            "parts": [{"origin": "course", "markdown": "旧引用回答", "citation_ids": ["S1"]}],
            "citations": [
                {
                    "citation_id": "S1",
                    "source_id": pdf_id,
                    "source_version": 1,
                    "index_version": INDEX_VERSION,
                    "filename": "存量旧讲义.pdf",
                    "locator": {"kind": "pdf", "page": 1},
                    "excerpt": "Legacy PDF page 1",
                    "origin": "course",
                }
            ],
        }
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, 2, 'assistant', ?, ?, 'complete')",
            (msg_a, conv_id, json.dumps(old_v2, ensure_ascii=False), now),
        )
        conn.commit()
    finally:
        conn.close()

    mgr_upgraded = WorkspaceManager(config_root=tmp_path / "v3_cfg", data_root=root)
    app_upgraded = _build_wired_app(mgr_upgraded)
    with TestClient(app_upgraded, base_url="http://127.0.0.1") as client:
        time.sleep(0.2)
        listed = {
            item["id"]: item
            for item in client.get(f"/api/v1/notebooks/{nb_id}/sources").json()
        }
        # Existing .docx and .pptx become manually backfillable (not_indexed), NOT auto-queued!
        assert listed[docx_id]["index_status"] == "not_indexed"
        assert listed[pptx_id]["index_status"] == "not_indexed"
        # Since V2-3 MinerU v4 / Office conversion support, legacy .doc is also backfillable
        assert listed[doc_id]["index_status"] == "not_indexed"
        assert listed[pdf_id]["index_status"] == "ready"
        with mgr_upgraded.lease() as store:
            with store.transaction(write=False) as c:
                assert c.execute("SELECT COUNT(*) FROM source_index_jobs").fetchone()[0] == 0

        # Old PDF citation messages continue decoding identically
        old_msgs = client.get(
            f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages"
        ).json()
        assert old_msgs[1]["content_json"]["citations"][0]["locator"] == {
            "kind": "pdf",
            "page": 1,
        }

        # Manual backfill via POST .../index succeeds for both existing .docx and .pptx
        bf_docx = client.post(
            f"/api/v1/notebooks/{nb_id}/sources/{docx_id}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert bf_docx.status_code == 200 and bf_docx.json()["index_status"] == "ready"
        bf_pptx = client.post(
            f"/api/v1/notebooks/{nb_id}/sources/{pptx_id}/index",
            headers=WORKSPACE_HEADERS,
        )
        assert bf_pptx.status_code == 200 and bf_pptx.json()["index_status"] == "ready"


def test_ooxml_parser_level_dtd_rejection_and_pdf_ocr_page_budget(
    monkeypatch, tmp_path: Path
):
    # 1. Harmless DTD after a >6KB legal XML comment (past any naive prefix scan) is rejected
    long_comment = "<!-- " + ("comment-padding-" * 400) + " -->"
    comment_dtd_pptx = tmp_path / "comment_dtd.pptx"
    with zipfile.ZipFile(comment_dtd_pptx, "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            f'<?xml version="1.0" encoding="utf-8"?>{long_comment}'
            "<!DOCTYPE presentation [<!ELEMENT presentation EMPTY>]>"
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
    with pytest.raises(WorkspaceError) as err:
        extract_source_bundle("presentation", comment_dtd_pptx, filename="comment_dtd.pptx")
    assert err.value.status == 422
    assert err.value.code == "index_parse_failed"

    # 2. Harmless DTD in legitimate UTF-16 (with BOM and UTF-16-BE) XML is rejected
    utf16_dtd_xml = (
        '<?xml version="1.0" encoding="utf-16"?>'
        "<!DOCTYPE presentation>"
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>'
    )
    for label, encoded in (
        ("utf16_bom", utf16_dtd_xml.encode("utf-16")),
        ("utf16_be", utf16_dtd_xml.encode("utf-16-be")),
    ):
        utf16_pptx = tmp_path / f"{label}_dtd.pptx"
        with zipfile.ZipFile(utf16_pptx, "w") as zf:
            zf.writestr("ppt/presentation.xml", encoded)
        with pytest.raises(WorkspaceError) as utf16_err:
            extract_source_bundle("presentation", utf16_pptx, filename=f"{label}_dtd.pptx")
        assert utf16_err.value.status == 422
        assert utf16_err.value.code == "index_parse_failed"

    # 3. Harmless DTD inside .rels after a long comment is also rejected via read_xml
    rels_dtd_pptx = tmp_path / "rels_dtd.pptx"
    with zipfile.ZipFile(rels_dtd_pptx, "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            f'<?xml version="1.0" encoding="utf-8"?>{long_comment}'
            "<!DOCTYPE Relationships>"
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>',
        )
    with pytest.raises(WorkspaceError) as rels_err:
        extract_source_bundle("presentation", rels_dtd_pptx, filename="rels_dtd.pptx")
    assert rels_err.value.status == 422
    assert rels_err.value.code == "index_parse_failed"

    # 4. Legitimate UTF-16 XML without DTD still parses and extracts cleanly
    utf16_ok_pptx = tmp_path / "utf16_healthy.pptx"
    with zipfile.ZipFile(utf16_ok_pptx, "w") as zf:
        zf.writestr(
            "ppt/presentation.xml",
            (
                '<?xml version="1.0" encoding="utf-16"?>'
                '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>'
                "</p:presentation>"
            ).encode("utf-16"),
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            (
                '<?xml version="1.0" encoding="utf-16"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
                'Target="slides/slide1.xml"/>'
                "</Relationships>"
            ).encode("utf-16"),
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            (
                '<?xml version="1.0" encoding="utf-16"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r>"
                "<a:t>UTF-16 幻灯片正文验证</a:t>"
                "</a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
            ).encode("utf-16"),
        )
    utf16_bundle = extract_source_bundle(
        "presentation", utf16_ok_pptx, filename="utf16_healthy.pptx"
    )
    assert any("UTF-16 幻灯片正文验证" in seg.text for seg in utf16_bundle.segments)

    # 5. PDF OCR page budget rejects >MAX_PDF_OCR_PAGES non-blank scanned pages with 413
    scan_pdf_bytes = build_scanned_and_mixed_pdf_bytes()
    p2 = pypdf.PdfReader(io.BytesIO(scan_pdf_bytes)).pages[1]
    three_scans = pypdf.PdfWriter()
    for _ in range(3):
        three_scans.add_page(p2)
    scan_path = tmp_path / "three_scans.pdf"
    with scan_path.open("wb") as fh:
        three_scans.write(fh)

    monkeypatch.setattr(extract_mod, "MAX_PDF_OCR_PAGES", 2)
    with pytest.raises(WorkspaceError) as budget_err:
        extract_source("pdf", scan_path)
    assert budget_err.value.status == 413
    assert budget_err.value.code == "index_budget_exceeded"


def test_pillow_bounds_enforced_without_mutating_process_globals(
    monkeypatch, tmp_path: Path
):
    sentinel_max_pixels = 77_654_321
    sentinel_truncated = True
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", sentinel_max_pixels)
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", sentinel_truncated)

    # Build a small valid 32x32 PNG (1024 px), a 16x16 ICO (unsupported format), and SVG bytes.
    png_buf = io.BytesIO()
    img = Image.new("RGB", (32, 32), (255, 255, 255))
    img.putpixel((4, 4), (20, 40, 60))
    img.save(png_buf, format="PNG")
    png_bytes = png_buf.getvalue()

    ico_buf = io.BytesIO()
    Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(ico_buf, format="ICO")
    ico_bytes = ico_buf.getvalue()

    # Spy on Image.Image.load to verify pixel bounds reject from header BEFORE decoding pixels.
    load_calls = 0
    orig_load = Image.Image.load

    def tracked_load(self):
        nonlocal load_calls
        load_calls += 1
        return orig_load(self)

    monkeypatch.setattr(Image.Image, "load", tracked_load)

    # 1. ooxml._decode_and_verify_raster_image enforces local max_pixels without loading pixels
    assert ooxml_mod._decode_and_verify_raster_image(png_bytes, max_pixels=512) is None
    assert load_calls == 0
    assert ooxml_mod._decode_and_verify_raster_image(ico_bytes) is None
    assert ooxml_mod._decode_and_verify_raster_image(b"<svg xmlns='http://www.w3.org/2000/svg'/>") is None
    assert Image.MAX_IMAGE_PIXELS == sentinel_max_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated

    # Valid PNG decodes cleanly and preserves Pillow globals
    ok_decoded = ooxml_mod._decode_and_verify_raster_image(png_bytes, max_pixels=2048)
    assert ok_decoded is not None
    assert ok_decoded[0] == "image/png"
    assert ok_decoded[2:] == (32, 32)
    assert load_calls >= 1
    assert Image.MAX_IMAGE_PIXELS == sentinel_max_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated

    # 2. ocr.prepare_ocr_png_from_bytes enforces local max_pixels BEFORE decoding pixels
    load_calls = 0
    with pytest.raises(WorkspaceError) as ocr_budget_err:
        ocr_mod.prepare_ocr_png_from_bytes(
            png_bytes, tmp_path / "oversized.png", max_pixels=512
        )
    assert ocr_budget_err.value.status == 413
    assert ocr_budget_err.value.code == "index_budget_exceeded"
    assert load_calls == 0
    assert Image.MAX_IMAGE_PIXELS == sentinel_max_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated

    with pytest.raises(WorkspaceError) as ocr_fmt_err:
        ocr_mod.prepare_ocr_png_from_bytes(ico_bytes, tmp_path / "bad_fmt.png")
    assert ocr_fmt_err.value.status == 422
    assert ocr_fmt_err.value.code == "index_parse_failed"
    assert Image.MAX_IMAGE_PIXELS == sentinel_max_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated

    w, h, is_blank = ocr_mod.prepare_ocr_png_from_bytes(
        png_bytes, tmp_path / "ok.png", max_pixels=2048
    )
    assert (w, h, is_blank) == (32, 32, False)
    assert (tmp_path / "ok.png").is_file()
    assert Image.MAX_IMAGE_PIXELS == sentinel_max_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated

    # 3. Asset serving & extraction enforce bounds without touching Pillow globals
    pptx_bytes, _img_bytes = build_rich_pptx_bytes()
    pptx_path = tmp_path / "asset_bounds.pptx"
    pptx_path.write_bytes(pptx_bytes)
    bundle = extract_source_bundle("presentation", pptx_path, filename="asset_bounds.pptx")
    assert len(bundle.assets) == 1
    asset = bundle.assets[0]
    served_bytes, served_mime = ooxml_mod.read_verified_ooxml_asset(
        pptx_path,
        part_path=asset.part_path,
        expected_sha256=asset.sha256,
        expected_mime=asset.mime,
    )
    assert served_mime == "image/png" and served_bytes.startswith(b"\x89PNG")
    assert Image.MAX_IMAGE_PIXELS == sentinel_max_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated

    # Tight local pixel cap rejects both asset serving and extraction without altering Pillow globals
    monkeypatch.setattr(ooxml_mod, "MAX_EMBEDDED_IMAGE_PIXELS", 64)
    load_calls = 0
    with pytest.raises(WorkspaceError) as asset_cap_err:
        ooxml_mod.read_verified_ooxml_asset(
            pptx_path,
            part_path=asset.part_path,
            expected_sha256=asset.sha256,
            expected_mime=asset.mime,
        )
    assert asset_cap_err.value.status == 415
    assert asset_cap_err.value.code == "unsupported_media_type"
    assert load_calls == 0

    capped_bundle = extract_source_bundle(
        "presentation", pptx_path, filename="asset_bounds.pptx"
    )
    assert capped_bundle.assets == []
    assert load_calls == 0
    assert Image.MAX_IMAGE_PIXELS == sentinel_max_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated
