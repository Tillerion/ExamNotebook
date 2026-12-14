"""Regression and >200 MB stress tests for MinerU formats, 1 GiB limit, and large-file slicing."""

from __future__ import annotations

import io
import json
import os
import struct
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ByteStringObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from backend.workspace.common import WorkspaceError, register_workspace_errors
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge import index_store
from backend.workspace.knowledge.contracts import ExtractionResult, ParsedLocator, PdfLocator
from backend.workspace.knowledge.parsers import mineru as mineru_mod
from backend.workspace.knowledge.parsers import mineru_pdf
from backend.workspace.knowledge.parsers.base import ParserRetrievalSettings
from backend.workspace.knowledge.parsers.mineru import MinerUDocumentParser
from backend.workspace.knowledge.parsers.mineru_pdf import MineruPdfCheckpoint, MineruPdfPartError
from backend.workspace.providers.crypto import encrypt_secret
from backend.workspace.source_formats import APPROVED_FORMATS, validate_source_file
from backend.workspace.sources import router as sources_router
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.knowledge.index_routes import router as index_router
from backend.workspace.knowledge.parsers.routes import router as parser_router
from backend.workspace.office_preview import router as office_preview_router

WRITE = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _build_app(mgr: WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = mgr
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(sources_router, prefix="/api/v1")
    app.include_router(index_router, prefix="/api/v1")
    app.include_router(parser_router, prefix="/api/v1")
    app.include_router(office_preview_router, prefix="/api/v1")
    return app


from backend.tests.test_workspace_sources import _make_ole2


def _make_minimal_pptx_bytes(slide_text: str = "宏观经济学第1讲") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>'
            "</p:presentation>",
        )
        zf.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{slide_text}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
            "</p:sld>",
        )
    return buf.getvalue()


def _make_sample_epub() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            "</container>",
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>高等数学精讲</dc:title><dc:creator>张老师</dc:creator>"
            "</metadata>"
            "<manifest>"
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
            "</manifest>"
            "<spine><itemref idref=\"ch1\"/><itemref idref=\"ch2\"/></spine>"
            "</package>",
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            "<body><nav epub:type=\"toc\"><ol>"
            '<li><a href="ch1.xhtml">第一章 极限与连续</a></li>'
            '<li><a href="ch2.xhtml">第二章 导数与微分</a></li>'
            "</ol></nav></body></html>",
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            "<h1>第一章 极限与连续</h1>"
            "<p>洛必达法则用于求解 0/0 型未定式极限。</p>"
            "</body></html>",
        )
        zf.writestr(
            "OEBPS/ch2.xhtml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            "<h1>第二章 导数与微分</h1>"
            "<p>拉格朗日中值定理连接了函数增量与导数。</p>"
            "</body></html>",
        )
    return buf.getvalue()


def _make_image_bytes(fmt: str) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (32, 32), color=(40, 120, 220))
    img.save(buf, format=fmt)
    return buf.getvalue()


def _write_real_oversized_pdf(dest: Path, *, page_count: int = 24, payload_bytes_per_page: int = 9_500_000) -> int:
    """Create a genuine >200 MB multi-page PDF on disk without high RAM usage."""
    # Use incompressible deterministic bytes per page so PDFium/pypdf keep the real byte weight.
    noise_block = os.urandom(payload_bytes_per_page)
    writer = PdfWriter()
    for page_no in range(1, page_count + 1):
        page = writer.add_blank_page(595, 842)
        stream = DecodedStreamObject()
        # Attach payload as an indirect custom data stream referenced by the page Resources/Properties.
        # Vary first 4 bytes per page so objects aren't deduplicated.
        stream.set_data(struct.pack(">I", page_no) + noise_block[4:])
        stream_ref = writer._add_object(stream)
        page[NameObject("/ProbePage")] = NumberObject(page_no)
        page[NameObject("/ExamBlob")] = stream_ref
    with dest.open("wb") as out:
        writer.write(out)
    return dest.stat().st_size


def test_real_over_200mb_pdf_validates_slices_checkpoints_and_resumes(tmp_path):
    """ITEM #3 STRESS TEST: genuine >210 MB multi-page PDF validates fast, slices <=180 MB,
    survives mid-book failure via SQLite checkpoint, and resumes without re-uploading part 1.
    """
    pdf_path = tmp_path / "massive_textbook.pdf"
    size_bytes = _write_real_oversized_pdf(pdf_path, page_count=24, payload_bytes_per_page=9_500_000)
    assert size_bytes > 210 * 1024 * 1024, f"Expected >210 MiB fixture, got {size_bytes}"

    try:
        # 1. Fast C++ PDFium validation must complete quickly under 1 GiB upload contract.
        t0 = time.monotonic()
        validate_source_file(pdf_path, APPROVED_FORMATS[".pdf"])
        validate_elapsed = time.monotonic() - t0
        assert validate_elapsed < 10.0, f"Large PDF validation too slow: {validate_elapsed:.2f}s"

        # 2. Seed an isolated workspace & source row pointing to this >210 MB PDF for checkpointing.
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        assert mgr.settings()["max_upload_bytes"] == 1024 * 1024 * 1024
        with mgr.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                    "VALUES ('nb1', 'Big Book', '', 0, '2026-12-05T00:00:00Z', '2026-12-05T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
                    "created_at, version, index_status, kind) "
                    "VALUES ('src1', 'nb1', 'massive_textbook.pdf', 'nb1/src1.pdf', 'application/pdf', ?, 'aa', "
                    "'2026-12-05T00:00:00Z', 1, 'not_indexed', 'pdf')",
                    (size_bytes,),
                )
            checkpoint = MineruPdfCheckpoint(store, "nb1", "src1", 1)

            part_calls: list[tuple[str, int, int]] = []
            fail_part_index = 2

            def fake_parse_file(part_path: Path, part_name: str) -> ExtractionResult:
                part_size = part_path.stat().st_size
                assert part_size <= mineru_pdf.TARGET_PART_BYTES, (
                    f"Sliced part {part_name} exceeded 180MB budget: {part_size}"
                )
                import pypdfium2 as pdfium

                doc = pdfium.PdfDocument(str(part_path))
                try:
                    n_pages = len(doc)
                finally:
                    doc.close()
                part_calls.append((part_name, part_size, n_pages))
                if len(part_calls) == fail_part_index:
                    raise WorkspaceError(503, "parser_unavailable", "Simulated network drop on part 2")
                # Emit segments for first and last page of this part.
                return ExtractionResult(
                    segments=[
                        mineru_pdf.ExtractedSegment(
                            locator=PdfLocator(kind="pdf", page=1),
                            raw_text=f"Part {part_name} start",
                            text=f"Part {part_name} start",
                        ),
                        mineru_pdf.ExtractedSegment(
                            locator=PdfLocator(kind="pdf", page=n_pages),
                            raw_text=f"Part {part_name} end",
                            text=f"Part {part_name} end",
                        ),
                    ]
                )

            # First attempt fails on part 2 -> must save part 1 checkpoint and raise MineruPdfPartError.
            with pytest.raises(MineruPdfPartError, match="Simulated network drop"):
                mineru_pdf.parse_cloud_pdf(
                    pdf_path,
                    "massive_textbook.pdf",
                    endpoint="https://mineru.net/api/v4",
                    parse_file=fake_parse_file,
                    checkpoint=checkpoint,
                )

            first_attempt_parts = [c[0] for c in part_calls]
            assert len(first_attempt_parts) == 2
            with store.transaction() as conn:
                saved_rows = conn.execute(
                    "SELECT first_page, last_page, total_pages FROM source_mineru_pdf_parts "
                    "WHERE source_id = 'src1' AND segments_json IS NOT NULL"
                ).fetchall()
                assert len(saved_rows) == 1
                assert saved_rows[0]["first_page"] == 1
                assert saved_rows[0]["total_pages"] == 24
                part1_last = saved_rows[0]["last_page"]
                assert 1 <= part1_last < 24

            # Second attempt resumes from checkpoint -> part 1 must NOT be re-uploaded!
            fail_part_index = -1
            part_calls.clear()
            resumed = mineru_pdf.parse_cloud_pdf(
                pdf_path,
                "massive_textbook.pdf",
                endpoint="https://mineru.net/api/v4",
                parse_file=fake_parse_file,
                checkpoint=checkpoint,
            )
            assert resumed.segmented_pdf_pages == 24
            assert len(part_calls) >= 1
            # First uploaded part on resume must start strictly at part1_last + 1.
            assert part_calls[0][0].startswith(f"pages-{part1_last + 1}-")
            pages_covered = [seg.locator.page for seg in resumed.segments if isinstance(seg.locator, PdfLocator)]
            assert pages_covered[0] == 1
            assert pages_covered[-1] == 24
            assert pages_covered == sorted(pages_covered)
    finally:
        pdf_path.unlink(missing_ok=True)


def test_over_400_page_pdf_slices_with_exact_page_remapping(tmp_path):
    """ITEM #3 PAGE-COUNT TEST: 460-page PDF slices cleanly across >3 parts with exact remapping."""
    pdf_path = tmp_path / "460_pages.pdf"
    writer = PdfWriter()
    for _ in range(460):
        writer.add_blank_page(400, 300)
    writer.add_outline_item(title="Part 2", page_number=145)
    writer.add_outline_item(title="Part 3", page_number=290)
    with pdf_path.open("wb") as out:
        writer.write(out)

    uploaded_names: list[str] = []

    def fake_parse_file(part_path: Path, part_name: str) -> ExtractionResult:
        uploaded_names.append(part_name)
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(part_path))
        n_pages = len(doc)
        doc.close()
        return ExtractionResult(
            segments=[
                mineru_pdf.ExtractedSegment(
                    locator=PdfLocator(kind="pdf", page=1),
                    raw_text=f"{part_name}:first",
                    text=f"{part_name}:first",
                ),
                mineru_pdf.ExtractedSegment(
                    locator=PdfLocator(kind="pdf", page=n_pages),
                    raw_text=f"{part_name}:last",
                    text=f"{part_name}:last",
                ),
            ]
        )

    res = mineru_pdf.parse_cloud_pdf(
        pdf_path,
        "460_pages.pdf",
        endpoint="https://mineru.net/api/v4",
        parse_file=fake_parse_file,
        checkpoint=None,
    )
    assert res.segmented_pdf_pages == 460
    assert uploaded_names == [
        "pages-1-145.pdf",
        "pages-146-290.pdf",
        "pages-291-440.pdf",
        "pages-441-460.pdf",
    ]
    pages = [seg.locator.page for seg in res.segments if isinstance(seg.locator, PdfLocator)]
    assert pages == [1, 145, 146, 290, 291, 440, 441, 460]


def test_oversized_office_file_auto_converts_to_pdf_and_slices_in_mineru(tmp_path, monkeypatch):
    """ITEM #3 OFFICE FALLBACK: >180 MB PPTX (or non-native PPSX) auto-converts to PDF and slices."""
    from backend.workspace import office_preview

    fake_pptx = tmp_path / "huge_slides.ppsx"
    fake_pptx.write_bytes(_make_minimal_pptx_bytes("超大课件"))

    # Mock conversion to produce a 210-page PDF so parse_cloud_pdf must slice it into 2 parts.
    def fake_convert(original_path, *, ext, output_pdf, **kwargs):
        writer = PdfWriter()
        for _ in range(210):
            writer.add_blank_page(400, 300)
        with output_pdf.open("wb") as out:
            writer.write(out)
        return output_pdf

    monkeypatch.setattr(office_preview, "convert_office_file_to_temp_pdf", fake_convert)

    uploaded_parts: list[str] = []

    def fake_cloud_call(self, file_path, *, kind, filename, settings):
        uploaded_parts.append(filename)
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(file_path))
        n_pages = len(doc)
        doc.close()
        return ExtractionResult(
            segments=[
                mineru_pdf.ExtractedSegment(
                    locator=ParsedLocator(kind="parsed", page=1),
                    raw_text=f"{filename}:first",
                    text=f"{filename}:first",
                ),
                mineru_pdf.ExtractedSegment(
                    locator=ParsedLocator(kind="parsed", page=n_pages),
                    raw_text=f"{filename}:last",
                    text=f"{filename}:last",
                ),
            ]
        )

    monkeypatch.setattr(MinerUDocumentParser, "_parse_via_cloud_api", fake_cloud_call)

    parser = MinerUDocumentParser()
    cfg = ParserRetrievalSettings(
        office_parser="mineru",
        mineru_mode="cloud_api",
        mineru_api_token_encrypted=encrypt_secret("synthetic-token"),
    )
    result = parser.parse("presentation", fake_pptx, filename="huge_slides.ppsx", settings=cfg)
    assert result.segmented_pdf_pages == 210
    assert uploaded_parts == ["pages-1-150.pdf", "pages-151-210.pdf"]
    pages = [seg.locator.page for seg in result.segments if isinstance(seg.locator, ParsedLocator)]
    assert pages == [1, 150, 151, 210]


def test_full_mineru_formats_ppt_variants_epub_html_and_images(tmp_path):
    """ITEM #1 FORMATS: real OLE2 .ppt (with/without Current User), renamed OOXML .ppt,
    .epub upload+index+chapter-API, .html anti-XSS+index, and .bmp/.gif/.jp2 images.
    """
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")
    nb_id = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "Formats Course"}).json()["id"]

    # 1. OLE2 .ppt WITHOUT Current User stream (common WPS/legacy export) must now be accepted!
    doc_rec = struct.pack("<HHI", 0x000F, 0x03E8, 0)
    ppt_no_cur = _make_ole2([("PowerPoint Document", doc_rec)])
    r_ppt1 = client.post(
        f"/api/v1/notebooks/{nb_id}/sources",
        headers=WRITE,
        files={"file": ("legacy_wps.ppt", ppt_no_cur, "application/vnd.ms-powerpoint")},
    )
    assert r_ppt1.status_code == 201, r_ppt1.text
    assert r_ppt1.json()["index_status"] == "not_indexed"

    # 2. Renamed OOXML .pptx with .ppt extension must be accepted AND directly indexable offline!
    renamed_ppt = _make_minimal_pptx_bytes("货币政策与IS-LM模型")
    r_ppt2 = client.post(
        f"/api/v1/notebooks/{nb_id}/sources",
        headers=WRITE,
        files={"file": ("renamed_lecture.ppt", renamed_ppt, "application/vnd.ms-powerpoint")},
    )
    assert r_ppt2.status_code == 201, r_ppt2.text
    ppt2_id = r_ppt2.json()["id"]
    idx_ppt2 = client.post(f"/api/v1/notebooks/{nb_id}/sources/{ppt2_id}/index", headers=WRITE)
    assert idx_ppt2.status_code == 200, idx_ppt2.text
    assert idx_ppt2.json()["index_status"] == "ready"

    # 3. Encrypted .ppt must still be rejected with 422.
    enc_ppt = _make_ole2([("PowerPoint Document", doc_rec), ("EncryptedSummary", b"secret")])
    r_enc = client.post(
        f"/api/v1/notebooks/{nb_id}/sources",
        headers=WRITE,
        files={"file": ("locked.ppt", enc_ppt, "application/vnd.ms-powerpoint")},
    )
    assert r_enc.status_code == 422

    # 4. EPUB upload + offline chapter indexing + /epub-chapters reader endpoint.
    epub_bytes = _make_sample_epub()
    r_epub = client.post(
        f"/api/v1/notebooks/{nb_id}/sources",
        headers=WRITE,
        files={"file": ("calculus.epub", epub_bytes, "application/epub+zip")},
    )
    assert r_epub.status_code == 201, r_epub.text
    epub_id = r_epub.json()["id"]
    assert r_epub.json()["kind"] == "document"
    assert r_epub.json()["index_status"] == "not_indexed"

    idx_epub = client.post(f"/api/v1/notebooks/{nb_id}/sources/{epub_id}/index", headers=WRITE)
    assert idx_epub.status_code == 200, idx_epub.text
    assert idx_epub.json()["index_status"] == "ready"

    ch_res = client.get(f"/api/v1/notebooks/{nb_id}/sources/{epub_id}/epub-chapters")
    assert ch_res.status_code == 200, ch_res.text
    book = ch_res.json()
    assert book["title"] == "高等数学精讲"
    assert book["author"] == "张老师"
    assert book["chapter_count"] == 2
    assert book["chapters"][0]["title"] == "第一章 极限与连续"
    assert "洛必达法则" in book["chapters"][0]["markdown"]
    assert book["chapters"][1]["title"] == "第二章 导数与微分"
    assert "拉格朗日中值定理" in book["chapters"][1]["markdown"]

    # 5. HTML upload (anti-XSS attachment header) + indexing.
    html_bytes = "<html><head><title>讲义</title></head><body><h1>微观经济学</h1><script>alert(1)</script><p>需求弹性公式</p></body></html>".encode("utf-8")
    r_html = client.post(
        f"/api/v1/notebooks/{nb_id}/sources",
        headers=WRITE,
        files={"file": ("page.html", html_bytes, "text/html")},
    )
    assert r_html.status_code == 201, r_html.text
    html_id = r_html.json()["id"]
    file_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{html_id}/file")
    assert file_resp.status_code == 200
    assert file_resp.headers["content-disposition"].startswith("attachment;")
    idx_html = client.post(f"/api/v1/notebooks/{nb_id}/sources/{html_id}/index", headers=WRITE)
    assert idx_html.status_code == 200, idx_html.text
    assert idx_html.json()["index_status"] == "ready"
    with mgr.lease() as store, store.transaction() as conn:
        chunks = index_store.load_current_chunks(conn, nb_id, [html_id])
        joined = "\n".join(c.text for c in chunks)
        assert "需求弹性公式" in joined
        assert "alert(1)" not in joined

    # 6. BMP, GIF, JP2 image uploads.
    for fname, pil_fmt, expected_mime in (
        ("scan.bmp", "BMP", "image/bmp"),
        ("anim.gif", "GIF", "image/gif"),
        ("plate.jp2", "JPEG2000", "image/jp2"),
    ):
        img_bytes = _make_image_bytes(pil_fmt)
        r_img = client.post(
            f"/api/v1/notebooks/{nb_id}/sources",
            headers=WRITE,
            files={"file": (fname, img_bytes, expected_mime)},
        )
        assert r_img.status_code == 201, f"{fname}: {r_img.text}"
        assert r_img.json()["kind"] == "image"
        assert r_img.json()["mime"] == expected_mime


def test_non_destructive_annotations_persistence_isolation_and_office_route_a_endpoints(tmp_path, monkeypatch):
    """ITEM #4: Non-destructive annotations persist in SQLite without altering original bytes,
    enforce course isolation, and Route A office-preview settings + sync-local work cleanly.
    """
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    nb1 = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "Course A"}).json()["id"]
    nb2 = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "Course B"}).json()["id"]

    # Upload a PDF and verify original bytes never change when annotating.
    writer = PdfWriter()
    writer.add_blank_page(595, 842)
    writer.add_blank_page(595, 842)
    pdf_buf = io.BytesIO()
    writer.write(pdf_buf)
    pdf_bytes = pdf_buf.getvalue()

    r_up = client.post(
        f"/api/v1/notebooks/{nb1}/sources",
        headers=WRITE,
        files={"file": ("notes.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_up.status_code == 201
    src = r_up.json()
    src_id = src["id"]
    orig_sha = src["sha256"]

    # Initially empty
    r_get0 = client.get(f"/api/v1/notebooks/{nb1}/sources/{src_id}/annotations")
    assert r_get0.status_code == 200
    assert r_get0.json()["pages"] == {}

    # Save pen stroke + highlighter + sticky note on page 1
    items_p1 = [
        {"id": "s1", "type": "highlighter", "color": "#facc15", "width": 18, "opacity": 0.36, "points": [[0.1, 0.2], [0.5, 0.2]]},
        {"id": "n1", "type": "note", "color": "#dc2626", "x": 0.4, "y": 0.5, "text": "期中必考定理"},
    ]
    r_put = client.put(
        f"/api/v1/notebooks/{nb1}/sources/{src_id}/annotations/1",
        headers=WRITE,
        json={"items": items_p1},
    )
    assert r_put.status_code == 200, r_put.text
    assert r_put.json()["pages"]["1"] == items_p1

    # Course isolation: Course B gets 404
    assert client.get(f"/api/v1/notebooks/{nb2}/sources/{src_id}/annotations").status_code == 404
    assert client.put(
        f"/api/v1/notebooks/{nb2}/sources/{src_id}/annotations/1",
        headers=WRITE,
        json={"items": []},
    ).status_code == 404

    # Original file bytes and sha256 remain 100% untouched!
    assert client.get(f"/api/v1/notebooks/{nb1}/sources/{src_id}/file").content == pdf_bytes
    props = client.get(f"/api/v1/notebooks/{nb1}/sources/{src_id}/properties").json()
    assert props["sha256"] == orig_sha
    assert props["version"] == 1

    # Clear page 1 and confirm empty
    r_del = client.delete(f"/api/v1/notebooks/{nb1}/sources/{src_id}/annotations?page_number=1", headers=WRITE)
    assert r_del.status_code == 204
    assert client.get(f"/api/v1/notebooks/{nb1}/sources/{src_id}/annotations").json()["pages"] == {}

    # Office preview engine settings round-trip
    r_cfg = client.get("/api/v1/settings/office-preview")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["engine"] == "auto"
    r_set = client.put("/api/v1/settings/office-preview", headers=WRITE, json={"engine": "libreoffice"})
    assert r_set.status_code == 200
    assert r_set.json()["engine"] == "libreoffice"
    assert client.get("/api/v1/settings/office-preview").json()["engine"] == "libreoffice"

    # open-local is strictly blocked in public egress mode
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    r_open = client.post(f"/api/v1/notebooks/{nb1}/sources/{src_id}/open-local", headers=WRITE)
    assert r_open.status_code == 403
    monkeypatch.delenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", raising=False)

    # sync-local detects modified workspace copy and bumps version
    r_ppt = client.post(
        f"/api/v1/notebooks/{nb1}/sources",
        headers=WRITE,
        files={"file": ("slides.pptx", _make_minimal_pptx_bytes("v1"), "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert r_ppt.status_code == 201
    ppt_id = r_ppt.json()["id"]
    with mgr.lease() as store, store.transaction() as conn:
        row = conn.execute("SELECT storage_key FROM sources WHERE id = ?", (ppt_id,)).fetchone()
        (store.originals / row["storage_key"]).write_bytes(_make_minimal_pptx_bytes("v2 edited locally"))

    r_sync = client.post(f"/api/v1/notebooks/{nb1}/sources/{ppt_id}/sync-local", headers=WRITE)
    assert r_sync.status_code == 200, r_sync.text
    sync_body = r_sync.json()
    assert sync_body["changed"] is True
    assert sync_body["version"] == 2


def test_mineru_part_retry_and_adaptive_halving_recovers_from_timeout(tmp_path):
    """Per-part retry + adaptive halving shrinks failing heavy slices and finishes cleanly."""
    pdf_path = tmp_path / "heavy_timeout.pdf"
    writer = PdfWriter()
    for _ in range(210):
        writer.add_blank_page(400, 300)
    with pdf_path.open("wb") as out:
        writer.write(out)

    attempts: list[tuple[str, int]] = []

    def flaky_parse_file(part_path: Path, part_name: str) -> ExtractionResult:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(part_path))
        n_pages = len(doc)
        doc.close()
        attempts.append((part_name, n_pages))
        # Any slice wider than 45 pages simulates a cloud OCR timeout.
        if n_pages > 45:
            raise WorkspaceError(504, "index_timeout", "MinerU 云端解析超时。")
        return ExtractionResult(
            segments=[
                mineru_pdf.ExtractedSegment(
                    locator=PdfLocator(kind="pdf", page=1),
                    raw_text=f"{part_name}:start",
                    text=f"{part_name}:start",
                ),
                mineru_pdf.ExtractedSegment(
                    locator=PdfLocator(kind="pdf", page=n_pages),
                    raw_text=f"{part_name}:end",
                    text=f"{part_name}:end",
                ),
            ]
        )

    result = mineru_pdf.parse_cloud_pdf(
        pdf_path,
        "heavy_timeout.pdf",
        endpoint="https://mineru.net/api/v4",
        parse_file=flaky_parse_file,
        checkpoint=None,
        part_retries=1,
        adaptive_halve=True,
        retry_delay_seconds=0.0,
    )
    assert result.segmented_pdf_pages == 210
    pages = [seg.locator.page for seg in result.segments if isinstance(seg.locator, PdfLocator)]
    assert pages[0] == 1
    assert pages[-1] == 210
    assert pages == sorted(pages)
    # Confirm adaptive halving actually ran after 150 -> 75 -> 38 pages.
    assert any(n > 45 for _, n in attempts)
    assert any(n <= 45 for _, n in attempts)


def test_legacy_libreoffice_preview_cache_auto_upgrades_to_native_office(tmp_path, monkeypatch):
    """Cached PDFs missing .engine sidecar (legacy LibreOffice) auto-upgrade when MS Office is preferred."""
    from backend.workspace import office_preview

    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    monkeypatch.delenv("EXAMNOTEBOOK_SOFFICE", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_LIBREOFFICE_PATH", raising=False)
    monkeypatch.setattr(office_preview, "detect_office_preview_engines", lambda: {
        "ms_office": True, "wps": False, "libreoffice": True, "available_engines": ["ms_office", "libreoffice"],
    })
    monkeypatch.setattr(office_preview.os, "name", "nt")

    upgraded_calls: list[str] = []

    def fake_native_com(engine, kind, staged_input, output_pdf, *, timeout_seconds):
        upgraded_calls.append(engine)
        w = PdfWriter()
        w.add_blank_page(595, 842)
        with output_pdf.open("wb") as out:
            w.write(out)

    monkeypatch.setattr(office_preview, "_run_native_office_com_convert", fake_native_com)

    import uuid as _uuid

    nb_id = str(_uuid.uuid4())
    src_id = str(_uuid.uuid4())
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, 'DB', '', 0, '2026-12-06T00:00:00Z', '2026-12-06T00:00:00Z')",
                (nb_id,),
            )
            pptx_bytes = _make_minimal_pptx_bytes("关系模式规范化")
            sha = "a" * 64
            orig = store.originals / nb_id / f"{src_id}.pptx"
            orig.parent.mkdir(parents=True, exist_ok=True)
            orig.write_bytes(pptx_bytes)
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
                "created_at, version, index_status, kind) "
                "VALUES (?, ?, 'ch6.pptx', ?, "
                "'application/vnd.openxmlformats-officedocument.presentationml.presentation', ?, ?, "
                "'2026-12-06T00:00:00Z', 1, 'ready', 'presentation')",
                (src_id, nb_id, f"{nb_id}/{src_id}.pptx", len(pptx_bytes), sha),
            )
            row = conn.execute("SELECT * FROM sources WHERE id = ?", (src_id,)).fetchone()

        # Seed a legacy pre-update PDF cache with NO .engine sidecar.
        cache_path = office_preview.preview_cache_path(store, row)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_w = PdfWriter()
        legacy_w.add_blank_page(300, 300)
        with cache_path.open("wb") as out:
            legacy_w.write(out)
        assert not office_preview._engine_sidecar_path(cache_path).exists()

        # ensure_office_preview must auto-upgrade it via ms_office and write .engine = ms_office.
        out_path = office_preview.ensure_office_preview(store, row, orig)
        assert out_path == cache_path
        assert upgraded_calls == ["ms_office"]
        assert office_preview._read_cached_engine(cache_path) == "ms_office"

        # Second call hits upgraded ms_office cache immediately without re-running COM!
        office_preview.ensure_office_preview(store, row, orig)
        assert upgraded_calls == ["ms_office"]


