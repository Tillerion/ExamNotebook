"""Tests for Phase 1 local LibreOffice preview conversion, validation, caching, and HTTP Range serving."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    WorkspaceStore,
    register_workspace_errors,
    utc_now,
)
from backend.workspace import sources


def _make_minimal_docx_bytes(text: str = "ExamNotebook DOCX 讲义", *, external_image_url: str | None = None, with_vba: bool = False) -> bytes:
    buf = io.BytesIO()
    content_type = (
        "application/vnd.ms-word.document.macroEnabled.main+xml"
        if with_vba
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    )
    doc_rels_xml = ""
    img_xml = ""
    if external_image_url is not None:
        doc_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="{external_image_url}" TargetMode="External"/>'
            "</Relationships>"
        )
        img_xml = (
            '<w:p><w:r><w:drawing><wp:inline>'
            '<wp:extent cx="914400" cy="914400"/><wp:docPr id="1" name="ExtImg"/>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="ExtImg"/><pic:cNvPicPr/></pic:nvPicPr>'
            '<pic:blipFill><a:blip r:link="rId2"/></pic:blipFill>'
            '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="914400"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
        )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{content_type}"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        if doc_rels_xml:
            zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p>{img_xml}</w:body>"
            "</w:document>",
        )
        if with_vba:
            zf.writestr("word/vbaProject.bin", b"dummy-vba-macro")
    return buf.getvalue()


def _make_minimal_pptx_bytes(title: str = "ExamNotebook PPTX Slide 1", *, with_vba: bool = False) -> bytes:
    buf = io.BytesIO()
    content_type = (
        "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml"
        if with_vba
        else "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/ppt/presentation.xml" ContentType="{content_type}"/>'
            '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>'
            '<p:sldSz cx="9144000" cy="6858000" type="screen4x3"/>'
            '<p:notesSz cx="6858000" cy="9144000"/>'
            "</p:presentation>",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree>"
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            "<p:grpSpPr/>"
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            '<p:spPr><a:xfrm><a:off x="457200" y="457200"/><a:ext cx="8229600" cy="1143000"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f"<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{title}</a:t></a:r></a:p></p:txBody>"
            "</p:sp></p:spTree></p:cSld></p:sld>",
        )
        if with_vba:
            zf.writestr("ppt/vbaProject.bin", b"dummy-vba-macro")
    return buf.getvalue()


def _make_minimal_odf_bytes(media_type: str, body_xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", media_type, compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "content.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
            'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
            'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
            'office:version="1.2">'
            f"<office:body>{body_xml}</office:body></office:document-content>",
        )
        zf.writestr(
            "META-INF/manifest.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
            f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{media_type}"/>'
            '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
            "</manifest:manifest>",
        )
    return buf.getvalue()


def _make_minimal_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
    return buf.getvalue()


def _make_minimal_pdf_bytes(marker: bytes = b"synthetic-pdf") -> bytes:
    body = (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
        b"% " + marker + b"\n"
        b"xref\n0 3\n0000000000 65535 f \n"
        b"trailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n0\n%%EOF\n"
    )
    return body


def _insert_notebook(store: WorkspaceStore, *, title: str = "经济学", archived: int = 0) -> str:
    nb_id = str(uuid.uuid4())
    now = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (nb_id, title, "synthetic", archived, now, now),
        )
    return nb_id


def _insert_source(
    store: WorkspaceStore,
    notebook_id: str,
    *,
    filename: str,
    kind: str,
    payload: bytes,
    mime: str = "application/octet-stream",
    version: int = 1,
    storage_key: str | None = None,
) -> tuple[str, Path]:
    src_id = str(uuid.uuid4())
    sha = hashlib.sha256(payload).hexdigest()
    key = storage_key or f"{notebook_id}/{src_id}{Path(filename).suffix.lower()}"
    target = store.originals / key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
            "created_at, version, index_status, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                src_id,
                notebook_id,
                filename,
                key,
                mime,
                len(payload),
                sha,
                utc_now(),
                version,
                "not_indexed",
                kind,
            ),
        )
    return src_id, target


def _write_python_converter_wrapper(tmp_path: Path, script_body: str, *, name: str = "fake_soffice") -> Path:
    script = tmp_path / f"{name}.py"
    script.write_text(script_body, encoding="utf-8")
    if os.name == "nt":
        wrapper = tmp_path / f"{name}.cmd"
        wrapper.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        return wrapper
    wrapper = tmp_path / f"{name}.sh"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


@pytest.fixture
def preview_env(tmp_path):
    from backend.workspace.office_preview import router as office_router

    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    manager = WorkspaceManager(config_root=cfg, data_root=data)

    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(sources.router, prefix="/api/v1")
    app.include_router(office_router, prefix="/api/v1")

    client = TestClient(app, base_url="http://127.0.0.1")
    return manager, client


def test_worker_profiles_are_reused_locally_but_distinct_between_processes(tmp_path, monkeypatch):
    from backend.workspace import office_preview as preview

    # Two app instances can share the same temp parent even with different workspace roots.
    monkeypatch.setattr(preview, "_short_profile_base", lambda: tmp_path)
    with preview._acquire_persistent_lo_profile(None, 1) as first:
        assert all(path.is_dir() for path in first)
    with preview._acquire_persistent_lo_profile(None, 1) as second:
        assert first == second
        worker = """
import json, sys
from pathlib import Path
from backend.workspace import office_preview as preview
preview._short_profile_base = lambda: Path(sys.argv[1])
with preview._acquire_persistent_lo_profile(None, 1) as pair:
    print(json.dumps([str(path.resolve()) for path in pair]))
"""
        result = subprocess.run(
            [sys.executable, "-c", worker, str(tmp_path)],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True, text=True, timeout=30, check=True,
        )
        other = [Path(path) for path in json.loads(result.stdout)]
        assert all(tmp_path.resolve() in path.resolve().parents for path in (*second, *other))
        assert {path.resolve() for path in second}.isdisjoint(other)


def test_real_libreoffice_docx_pptx_range_and_cache_isolation(preview_env, tmp_path, monkeypatch):
    from backend.workspace.office_preview import discover_soffice, preview_cache_path

    try:
        soffice = discover_soffice()
    except WorkspaceError:
        pytest.skip("LibreOffice is not installed on this host")
    assert soffice.is_file()

    manager, client = preview_env
    with manager.lease() as store:
        nb_a = _insert_notebook(store, title="微观经济学")
        nb_b = _insert_notebook(store, title="宏观经济学")
        nb_archived = _insert_notebook(store, title="已归档课程", archived=1)

        docx_bytes = _make_minimal_docx_bytes("均衡价格 DOCX 测试内容")
        pptx_bytes = _make_minimal_pptx_bytes("供需曲线 PPTX 幻灯片")
        docx_id, _ = _insert_source(
            store,
            nb_a,
            filename="微观经济学 讲义 (1).docx",
            kind="document",
            payload=docx_bytes,
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        pptx_id, _ = _insert_source(
            store,
            nb_a,
            filename="课程演示.pptx",
            kind="presentation",
            payload=pptx_bytes,
            mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )
        arch_id, _ = _insert_source(
            store,
            nb_archived,
            filename="旧讲义.docx",
            kind="document",
            payload=docx_bytes,
        )

        with store.transaction(write=False) as conn:
            docx_row = sources.require_source(conn, nb_a, docx_id)
            expected_cache = preview_cache_path(store, docx_row)

    # First DOCX preview request uses real Windows LibreOffice and builds scoped cache.
    resp = client.get(f"/api/v1/notebooks/{nb_a}/sources/{docx_id}/preview.pdf")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.headers.get("accept-ranges") == "bytes"
    pdf_bytes = resp.content
    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-1024:]
    assert "DOCX" in PdfReader(io.BytesIO(pdf_bytes)).pages[0].extract_text()
    assert expected_cache.is_file()
    assert expected_cache.read_bytes() == pdf_bytes
    assert str(nb_a) in str(expected_cache)
    assert str(docx_id) in str(expected_cache)
    assert "v1" in expected_cache.name

    # Range requests (prefix, suffix, open-ended, out-of-range 416)
    r_head = client.get(
        f"/api/v1/notebooks/{nb_a}/sources/{docx_id}/preview.pdf",
        headers={"Range": "bytes=0-15"},
    )
    assert r_head.status_code == 206
    assert r_head.content == pdf_bytes[:16]
    assert r_head.headers["content-range"] == f"bytes 0-15/{len(pdf_bytes)}"

    r_tail = client.get(
        f"/api/v1/notebooks/{nb_a}/sources/{docx_id}/preview.pdf",
        headers={"Range": "bytes=-16"},
    )
    assert r_tail.status_code == 206
    assert r_tail.content == pdf_bytes[-16:]
    assert r_tail.headers["content-range"] == f"bytes {len(pdf_bytes)-16}-{len(pdf_bytes)-1}/{len(pdf_bytes)}"

    r_bad = client.get(
        f"/api/v1/notebooks/{nb_a}/sources/{docx_id}/preview.pdf",
        headers={"Range": f"bytes={len(pdf_bytes) + 100}-"},
    )
    assert r_bad.status_code == 416
    assert r_bad.headers["content-range"] == f"bytes */{len(pdf_bytes)}"

    # Cross-notebook & archived notebook lookup MUST fail 404 BEFORE accessing cache.
    assert client.get(f"/api/v1/notebooks/{nb_b}/sources/{docx_id}/preview.pdf").status_code == 404
    assert client.get(f"/api/v1/notebooks/{nb_archived}/sources/{arch_id}/preview.pdf").status_code == 404
    assert client.get("/api/v1/notebooks/not-a-uuid/sources/not-a-uuid/preview.pdf").status_code == 422

    # Cache hit still serves valid PDF even if EXAMNOTEBOOK_SOFFICE is later unavailable.
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(tmp_path / "missing" / "soffice.com"))
    cached_resp = client.get(f"/api/v1/notebooks/{nb_a}/sources/{docx_id}/preview.pdf")
    assert cached_resp.status_code == 200
    assert cached_resp.content == pdf_bytes

    # Real PPTX conversion (restore discovery first).
    monkeypatch.delenv("EXAMNOTEBOOK_SOFFICE", raising=False)
    pptx_resp = client.get(f"/api/v1/notebooks/{nb_a}/sources/{pptx_id}/preview.pdf")
    assert pptx_resp.status_code == 200
    assert pptx_resp.content.startswith(b"%PDF-")
    assert b"%%EOF" in pptx_resp.content[-1024:]
    assert "PPTX" in PdfReader(io.BytesIO(pptx_resp.content)).pages[0].extract_text()


def test_real_libreoffice_all_approved_formats_and_external_ref_blocking(tmp_path):
    from backend.workspace.office_preview import discover_soffice, ensure_office_preview

    try:
        soffice = discover_soffice()
    except WorkspaceError:
        pytest.skip("LibreOffice is not installed on this host")

    # 1. Verify external HTTP image references in DOCX do NOT trigger outbound requests.
    seen_paths: list[str] = []

    class _TrapHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen_paths.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"blocked")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _TrapHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        with mgr.lease() as store:
            nb_id = _insert_notebook(store)
            ext_docx = _make_minimal_docx_bytes(
                "External ref test",
                external_image_url=f"http://127.0.0.1:{port}/should-not-fetch.png",
            )
            ext_id, ext_path = _insert_source(
                store, nb_id, filename="ext.docx", kind="document", payload=ext_docx
            )
            with store.transaction(write=False) as conn:
                row = conn.execute("SELECT * FROM sources WHERE id = ?", (ext_id,)).fetchone()
            pdf = ensure_office_preview(store, row, ext_path, soffice_path=soffice)
            assert pdf.is_file() and pdf.read_bytes().startswith(b"%PDF-")
            assert seen_paths == []
    finally:
        server.shutdown()
        server.server_close()

    # 2. Generate authentic DOC, PPT, PPS from synthetic DOCX/PPTX and test ODT, ODP, RTF, PPSX, DOC, PPT, PPS.
    gen_dir = tmp_path / "generated"
    gen_dir.mkdir()
    src_docx = gen_dir / "base.docx"
    src_pptx = gen_dir / "base.pptx"
    src_pps_src = gen_dir / "base_pps.pptx"
    src_docx.write_bytes(_make_minimal_docx_bytes("Legacy DOC Source"))
    src_pptx.write_bytes(_make_minimal_pptx_bytes("Legacy PPT Source"))
    src_pps_src.write_bytes(_make_minimal_pptx_bytes("Legacy PPS Source"))
    with tempfile.TemporaryDirectory(prefix="snlo_gen_", ignore_cleanup_errors=True) as gen_prof_str:
        gen_prof = Path(gen_prof_str)
        for src, target_ext in [(src_docx, "doc"), (src_pptx, "ppt"), (src_pps_src, "pps")]:
            subprocess.run(
                [
                    str(soffice),
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--norestore",
                    "--nolockcheck",
                    "--invisible",
                    f"-env:UserInstallation={gen_prof.resolve().as_uri()}",
                    "--convert-to",
                    target_ext,
                    "--outdir",
                    str(gen_dir),
                    str(src),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )

    samples = [
        (
            "sample.odt",
            "document",
            _make_minimal_odf_bytes(
                "application/vnd.oasis.opendocument.text",
                "<office:text><text:p>ODT ok</text:p></office:text>",
            ),
            "ODT ok",
        ),
        (
            "sample.rtf",
            "document",
            rb"{\rtf1\ansi ExamNotebook RTF Preview\par}",
            "ExamNotebook RTF Preview",
        ),
        (
            "sample.odp",
            "presentation",
            _make_minimal_odf_bytes(
                "application/vnd.oasis.opendocument.presentation",
                '<office:presentation><draw:page draw:name="Sample">'
                '<draw:frame svg:x="2cm" svg:y="2cm" svg:width="18cm" svg:height="4cm">'
                "<draw:text-box><text:p>ODP ok</text:p></draw:text-box>"
                "</draw:frame></draw:page></office:presentation>",
            ),
            "ODP ok",
        ),
        ("sample.ppsx", "presentation", _make_minimal_pptx_bytes("PPSX ok"), "PPSX ok"),
        ("sample.doc", "document", (gen_dir / "base.doc").read_bytes(), "Legacy DOC Source"),
        ("sample.ppt", "presentation", (gen_dir / "base.ppt").read_bytes(), "Legacy PPT Source"),
        ("sample.pps", "presentation", (gen_dir / "base_pps.pps").read_bytes(), "Legacy PPS Source"),
    ]
    with mgr.lease() as store:
        for fname, kind, data, marker in samples:
            sid, spath = _insert_source(store, nb_id, filename=fname, kind=kind, payload=data)
            with store.transaction(write=False) as conn:
                row = conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone()
            out_pdf = ensure_office_preview(store, row, spath, soffice_path=soffice)
            raw = out_pdf.read_bytes()
            assert raw.startswith(b"%PDF-"), f"{fname} did not yield valid PDF header"
            assert b"%%EOF" in raw[-1024:], f"{fname} missing %%EOF"
            text = " ".join(PdfReader(io.BytesIO(raw)).pages[0].extract_text().split())
            assert marker in text, f"{fname} preview lost its visible content"


def test_converter_unavailable_preserves_original_readable(preview_env, tmp_path, monkeypatch):
    manager, client = preview_env
    missing_soffice = tmp_path / "missing_dir" / "soffice.com"
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(missing_soffice))

    docx_bytes = _make_minimal_docx_bytes("Original must remain readable")
    with manager.lease() as store:
        nb_id = _insert_notebook(store)
        src_id, orig_path = _insert_source(
            store, nb_id, filename="lecture.docx", kind="document", payload=docx_bytes
        )

    resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/preview.pdf")
    assert resp.status_code == 503
    body = resp.json()
    assert body["detail"]["code"] == "converter_unavailable"
    assert "LibreOffice" in body["detail"]["message"]

    # Original file remains intact and readable through original endpoint.
    orig_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/file")
    assert orig_resp.status_code == 200
    assert orig_resp.content == docx_bytes
    assert orig_path.read_bytes() == docx_bytes


def test_converter_timeout_and_invalid_output_errors_and_cache_healing(preview_env, tmp_path, monkeypatch):
    from backend.workspace.office_preview import preview_cache_path

    manager, client = preview_env
    docx_bytes = _make_minimal_docx_bytes("Timeout & validation")
    with manager.lease() as store:
        nb_id = _insert_notebook(store)
        src_id, _ = _insert_source(
            store, nb_id, filename="notes.docx", kind="document", payload=docx_bytes
        )
        with store.transaction(write=False) as conn:
            row = sources.require_source(conn, nb_id, src_id)
            cache_file = preview_cache_path(store, row)

    # 1. Timeout produces 504 preview_timeout and leaves no corrupt cache.
    slow_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import time\ntime.sleep(5)\n",
        name="slow_soffice",
    )
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(slow_wrapper))
    monkeypatch.setenv("EXAMNOTEBOOK_OFFICE_TIMEOUT_SECONDS", "0.2")

    timeout_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/preview.pdf")
    assert timeout_resp.status_code == 504
    assert timeout_resp.json()["detail"]["code"] == "preview_timeout"
    assert not cache_file.exists()

    # 2. Exit 0 without PDF or truncated PDF -> 422 conversion_failed, no cache stored.
    monkeypatch.setenv("EXAMNOTEBOOK_OFFICE_TIMEOUT_SECONDS", "5")
    bad_pdf_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "outdir = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "src = pathlib.Path(args[-1])\n"
        "(outdir / f'{src.stem}.pdf').write_bytes(b'%PDF-1.4\\n')\n",
        name="truncated_pdf_soffice",
    )
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(bad_pdf_wrapper))
    bad_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/preview.pdf")
    assert bad_resp.status_code == 422
    assert bad_resp.json()["detail"]["code"] == "conversion_failed"
    assert not cache_file.exists()

    # 3. Pre-existing invalid cache file on disk is NOT served; it gets healed by a valid conversion.
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_bytes(b"%PDF-1.4\n")
    valid_pdf = _make_minimal_pdf_bytes(b"healed-pdf")
    ok_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "outdir = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "src = pathlib.Path(args[-1])\n"
        f"(outdir / f'{{src.stem}}.pdf').write_bytes({valid_pdf!r})\n",
        name="ok_soffice",
    )
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(ok_wrapper))
    healed = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/preview.pdf")
    assert healed.status_code == 200
    assert healed.content == valid_pdf
    assert cache_file.read_bytes() == valid_pdf


def test_format_validation_spoofed_files_macro_files_and_bounds(preview_env, tmp_path, monkeypatch):
    manager, client = preview_env

    # Converter should NEVER even be invoked for invalid formats or size violations.
    trap_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import sys; sys.exit(99)\n",
        name="trap_soffice",
    )
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(trap_wrapper))

    with manager.lease() as store:
        invalid_cases = [
            # Unsupported kinds / unapproved extensions -> 415 unsupported_format
            ("raw.pdf", "pdf", _make_minimal_pdf_bytes(b"pdf1"), "unsupported_format"),
            ("sheet.xlsx", "spreadsheet", _make_minimal_xlsx_bytes(), "unsupported_format"),
            ("macros.docm", "document", _make_minimal_docx_bytes("Macro Doc", with_vba=True), "unsupported_format"),
            ("macros.pptm", "presentation", _make_minimal_pptx_bytes("Macro Slide", with_vba=True), "unsupported_format"),
            ("legacy.wps", "document", b"dummy wps", "unsupported_format"),
            ("kind_mismatch.pptx", "document", _make_minimal_pptx_bytes("Kind mismatch"), "unsupported_format"),
            # Spoofed / invalid internal structure -> 415 invalid_format
            ("empty.docx", "document", b"", "invalid_format"),
            ("fake.docx", "document", b"plain text pretending to be docx", "invalid_format"),
            ("fake.rtf", "document", b"<html>not rtf</html>", "invalid_format"),
            ("fake.doc", "document", b"plain text pretending to be doc", "invalid_format"),
            ("xlsx_as_docx.docx", "document", _make_minimal_xlsx_bytes() + b" ", "invalid_format"),
            ("vba_disguised.docx", "document", _make_minimal_docx_bytes("Disguised VBA Doc", with_vba=True), "invalid_format"),
            ("vba_disguised.pptx", "presentation", _make_minimal_pptx_bytes("Disguised VBA Slide", with_vba=True), "invalid_format"),
            (
                "odt_as_odp.odp",
                "presentation",
                _make_minimal_odf_bytes("application/vnd.oasis.opendocument.text", "<office:text/>"),
                "invalid_format",
            ),
            (
                "fake_ole.doc",
                "document",
                b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600 + "Workbook".encode("utf-16-le"),
                "invalid_format",
            ),
        ]
        for fname, kind, payload, expected_code in invalid_cases:
            nb_case = _insert_notebook(store, title=f"case-{fname}")
            sid, _ = _insert_source(store, nb_case, filename=fname, kind=kind, payload=payload)
            resp = client.get(f"/api/v1/notebooks/{nb_case}/sources/{sid}/preview.pdf")
            assert resp.status_code == 415, f"{fname} expected 415 got {resp.status_code}: {resp.text}"
            assert resp.json()["detail"]["code"] == expected_code

        nb_id = _insert_notebook(store)
        # Oversized input bound -> 413
        big_id, _ = _insert_source(
            store, nb_id, filename="big.docx", kind="document", payload=_make_minimal_docx_bytes("big")
        )
    monkeypatch.setenv("EXAMNOTEBOOK_OFFICE_MAX_INPUT_BYTES", "128")
    big_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{big_id}/preview.pdf")
    assert big_resp.status_code == 413
    assert big_resp.json()["detail"]["code"] == "preview_input_too_large"


def test_output_bound_isolated_profile_flags_streaming_and_busy_queue(
    preview_env, tmp_path, monkeypatch
):
    from backend.workspace import office_preview

    manager, client = preview_env
    valid_pdf = _make_minimal_pdf_bytes(b"x" * 200)
    record_file = tmp_path / "invocation.txt"

    inspecting_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import json, os, pathlib, sys\n"
        "from urllib.parse import urlparse\n"
        "from urllib.request import url2pathname\n"
        "args = sys.argv[1:]\n"
        "user_inst = next(a for a in args if a.startswith('-env:UserInstallation='))\n"
        "prof_path = pathlib.Path(url2pathname(urlparse(user_inst.split('=', 1)[1]).path))\n"
        "xcu = (prof_path / 'user' / 'registrymodifications.xcu').read_text(encoding='utf-8')\n"
        f"pathlib.Path({str(record_file)!r}).write_text(json.dumps({{'args': args, 'xcu': xcu, 'home': os.environ.get('HOME'), 'appdata': os.environ.get('APPDATA')}}), encoding='utf-8')\n"
        "outdir = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "src = pathlib.Path(args[-1])\n"
        f"(outdir / f'{{src.stem}}.pdf').write_bytes({valid_pdf!r})\n",
        name="inspecting_soffice",
    )

    with manager.lease() as store:
        nb_id = _insert_notebook(store)
        sid_ok, _ = _insert_source(
            store, nb_id, filename="inspect.docx", kind="document", payload=_make_minimal_docx_bytes("inspect")
        )
        sid_big_out, _ = _insert_source(
            store, nb_id, filename="bigout.docx", kind="document", payload=_make_minimal_docx_bytes("bigout")
        )
        sid_busy_a, _ = _insert_source(
            store, nb_id, filename="busy_a.docx", kind="document", payload=_make_minimal_docx_bytes("busy a")
        )
        sid_busy_b, _ = _insert_source(
            store, nb_id, filename="busy_b.docx", kind="document", payload=_make_minimal_docx_bytes("busy b")
        )

    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(inspecting_wrapper))

    # 1. Output size bound -> 413 preview_output_too_large
    monkeypatch.setenv("EXAMNOTEBOOK_OFFICE_MAX_OUTPUT_BYTES", "100")
    out_too_big = client.get(f"/api/v1/notebooks/{nb_id}/sources/{sid_big_out}/preview.pdf")
    assert out_too_big.status_code == 413
    assert out_too_big.json()["detail"]["code"] == "preview_output_too_large"
    monkeypatch.delenv("EXAMNOTEBOOK_OFFICE_MAX_OUTPUT_BYTES", raising=False)

    # 2. Verify isolated profile flags, hardened xcu settings, HEAD, and StreamingResponse path
    monkeypatch.setattr(office_preview, "INLINE_RESPONSE_LIMIT_BYTES", 64)
    resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{sid_ok}/preview.pdf")
    assert resp.status_code == 200
    assert resp.content == valid_pdf

    head_resp = client.head(f"/api/v1/notebooks/{nb_id}/sources/{sid_ok}/preview.pdf")
    assert head_resp.status_code == 200
    assert head_resp.headers["content-length"] == str(len(valid_pdf))
    assert head_resp.content == b""

    recorded = json.loads(record_file.read_text(encoding="utf-8"))
    for flag in ("--headless", "--nologo", "--nodefault", "--norestore", "--nolockcheck", "--invisible"):
        assert flag in recorded["args"]
    for setting in (
        "DisableMacrosExecution",
        "MacroSecurityLevel",
        "DisableActiveContent",
        "BlockUntrustedRefererLinks",
        "/org.openoffice.Office.Writer/Content/Update",
        "AutoCheckEnabled",
    ):
        assert setting in recorded["xcu"]
    assert "snlo-" in recorded["home"]

    # 3. Bounded concurrency limit rejects saturated queue with 503 preview_busy
    slow_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import pathlib, sys, time\n"
        "time.sleep(0.45)\n"
        "args = sys.argv[1:]\n"
        "outdir = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "src = pathlib.Path(args[-1])\n"
        f"(outdir / f'{{src.stem}}.pdf').write_bytes({valid_pdf!r})\n",
        name="busy_soffice",
    )
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(slow_wrapper))
    monkeypatch.setenv("EXAMNOTEBOOK_OFFICE_MAX_JOBS", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_OFFICE_QUEUE_WAIT_SECONDS", "0.05")

    statuses: list[int] = []

    def hit(source_id: str):
        r = client.get(f"/api/v1/notebooks/{nb_id}/sources/{source_id}/preview.pdf")
        statuses.append(r.status_code)

    t1 = threading.Thread(target=hit, args=(sid_busy_a,))
    t2 = threading.Thread(target=hit, args=(sid_busy_b,))
    t1.start()
    time.sleep(0.05)
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert sorted(statuses) == [200, 503]


def test_discovery_missing_original_and_migration_lease_conflict(
    preview_env, tmp_path, monkeypatch
):
    from backend.workspace import office_preview

    manager, client = preview_env
    with manager.lease() as store:
        nb_id = _insert_notebook(store)
        sid, orig_path = _insert_source(
            store, nb_id, filename="lease.docx", kind="document", payload=_make_minimal_docx_bytes("lease")
        )

    # 1. Explicit directory discovery vs missing installation
    bin_dir = tmp_path / "fake_lo" / "program"
    bin_dir.mkdir(parents=True)
    fake_com = bin_dir / "soffice.com"
    fake_com.write_text("", encoding="utf-8")
    assert office_preview.discover_soffice(explicit=tmp_path / "fake_lo") == fake_com.resolve()

    monkeypatch.delenv("EXAMNOTEBOOK_SOFFICE", raising=False)
    monkeypatch.setattr(office_preview, "_iter_discovered_candidates", lambda: iter(()))
    with pytest.raises(WorkspaceError) as missing_exc:
        office_preview.discover_soffice()
    assert missing_exc.value.status == 503
    assert missing_exc.value.code == "converter_unavailable"

    # 2. Missing original file on disk -> 404
    orig_path.unlink()
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{sid}/preview.pdf").status_code == 404

    # 3. Active workspace migration blocks route via lease -> 409
    entered = threading.Event()
    release = threading.Event()
    original_copy = manager._copy_originals

    def paused_copy(src_originals: Path, dst_originals: Path):
        entered.set()
        assert release.wait(timeout=5)
        return original_copy(src_originals, dst_originals)

    monkeypatch.setattr(manager, "_copy_originals", paused_copy)
    migrator = threading.Thread(target=manager.migrate, args=(tmp_path / "migrated_target",))
    migrator.start()
    assert entered.wait(timeout=5)
    try:
        busy_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{sid}/preview.pdf")
        assert busy_resp.status_code == 409
        assert busy_resp.json()["detail"]["code"] == "migration_in_progress"
    finally:
        release.set()
        migrator.join(timeout=5)


def test_version_cache_scoping_and_concurrent_deduplication(tmp_path):
    from backend.workspace.office_preview import ensure_office_preview

    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    count_file = tmp_path / "calls.txt"
    valid_pdf = _make_minimal_pdf_bytes(b"concurrent-ok")

    counter_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import pathlib, sys, time\n"
        f"with open({str(count_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write('1\\n')\n"
        "time.sleep(0.15)\n"
        "args = sys.argv[1:]\n"
        "outdir = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "src = pathlib.Path(args[-1])\n"
        f"(outdir / f'{{src.stem}}.pdf').write_bytes({valid_pdf!r})\n",
        name="counting_soffice",
    )

    with mgr.lease() as store:
        nb_id = _insert_notebook(store)
        sid, spath = _insert_source(
            store, nb_id, filename="concurrent.docx", kind="document", payload=_make_minimal_docx_bytes("v1"), version=1
        )
        with store.transaction(write=False) as conn:
            row_v1 = dict(conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone())

        results: list[Path] = []
        errors: list[Exception] = []

        def worker():
            try:
                results.append(ensure_office_preview(store, row_v1, spath, soffice_path=counter_wrapper))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert not errors
        assert len(results) == 3
        assert len(set(results)) == 1
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 1

        # Version bump (v1 -> v2) writes to a separate versioned cache file and triggers conversion again.
        row_v2 = dict(row_v1)
        row_v2["version"] = 2
        pdf_v2 = ensure_office_preview(store, row_v2, spath, soffice_path=counter_wrapper)
        assert pdf_v2 != results[0]
        assert "v2" in pdf_v2.name
        assert len(count_file.read_text(encoding="utf-8").splitlines()) == 2


def test_office_preview_extensionless_alias_and_canvas_negotiation(
    preview_env, tmp_path, monkeypatch
):
    manager, client = preview_env
    valid_pdf = _make_minimal_pdf_bytes(b"office-canvas-preview-bytes" * 8)
    ok_wrapper = _write_python_converter_wrapper(
        tmp_path,
        "import pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "outdir = pathlib.Path(args[args.index('--outdir') + 1])\n"
        "src = pathlib.Path(args[-1])\n"
        f"(outdir / f'{{src.stem}}.pdf').write_bytes({valid_pdf!r})\n",
        name="canvas_office_soffice",
    )
    monkeypatch.setenv("EXAMNOTEBOOK_SOFFICE", str(ok_wrapper))

    with manager.lease() as store:
        nb_a = _insert_notebook(store, title="nb-a")
        nb_b = _insert_notebook(store, title="nb-b")
        sid, _ = _insert_source(
            store,
            nb_a,
            filename="讲义.docx",
            kind="document",
            payload=_make_minimal_docx_bytes("Canvas Office Preview"),
        )

    # Default /preview.pdf remains application/pdf + inline disposition + Vary
    pdf_resp = client.get(f"/api/v1/notebooks/{nb_a}/sources/{sid}/preview.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.headers["content-disposition"].startswith("inline;")
    assert pdf_resp.headers["vary"] == "X-ExamNotebook-Preview"
    assert pdf_resp.headers["x-content-type-options"] == "nosniff"
    assert pdf_resp.content == valid_pdf

    # Extensionless /preview with canvas header serves distinct MIME, omits Content-Disposition, preserves Range & HEAD
    canvas_headers = {"X-ExamNotebook-Preview": "canvas"}
    stream_url = f"/api/v1/notebooks/{nb_a}/sources/{sid}/preview"
    scoped = {**canvas_headers, "X-Exam-Reader": "fixture"}
    tagged = client.get(stream_url, headers=scoped)
    scoped["If-None-Match"] = tagged.headers["etag"]
    assert client.get(stream_url, headers=scoped).status_code == 304
    assert client.get(stream_url, headers={**scoped, "X-Exam-Reader": "other"}).status_code == 200
    canvas_resp = client.get(stream_url, headers=canvas_headers)
    assert canvas_resp.status_code == 200
    assert canvas_resp.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
    assert "pdf" not in canvas_resp.headers["content-type"].lower()
    assert "content-disposition" not in canvas_resp.headers
    assert canvas_resp.headers["vary"] == "X-ExamNotebook-Preview"
    assert canvas_resp.headers["cache-control"] == "no-store"
    assert canvas_resp.headers["x-content-type-options"] == "nosniff"
    assert canvas_resp.headers["accept-ranges"] == "bytes"
    assert canvas_resp.content == valid_pdf

    range_resp = client.get(
        stream_url, headers={**canvas_headers, "Range": "bytes=0-31"}
    )
    assert range_resp.status_code == 206
    assert range_resp.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
    assert "content-disposition" not in range_resp.headers
    assert range_resp.headers["content-range"] == f"bytes 0-31/{len(valid_pdf)}"
    assert range_resp.content == valid_pdf[:32]

    head_resp = client.head(stream_url, headers=canvas_headers)
    assert head_resp.status_code == 200
    assert head_resp.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
    assert head_resp.headers["content-length"] == str(len(valid_pdf))
    assert head_resp.content == b""

    bad_range = client.get(
        stream_url, headers={**canvas_headers, "Range": f"bytes={len(valid_pdf) + 10}-"}
    )
    assert bad_range.status_code == 416
    assert bad_range.headers["vary"] == "X-ExamNotebook-Preview"
    assert bad_range.headers["content-range"] == f"bytes */{len(valid_pdf)}"

    # Cross-course isolation enforced identically on extensionless /preview alias
    assert (
        client.get(
            f"/api/v1/notebooks/{nb_b}/sources/{sid}/preview", headers=canvas_headers
        ).status_code
        == 404
    )
    assert (
        client.head(
            f"/api/v1/notebooks/{nb_b}/sources/{sid}/preview", headers=canvas_headers
        ).status_code
        == 404
    )
