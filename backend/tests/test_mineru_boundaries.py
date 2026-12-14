import io
import socket
import subprocess
import sys
import zipfile

import httpx
import pytest
from pypdf import PdfReader, PdfWriter

from backend.workspace.common import WorkspaceError
from backend.workspace.knowledge.contracts import ExtractionResult
from backend.workspace.knowledge.parsers import image_parser, mineru, mineru_pdf
from backend.workspace.providers import public_network


def test_mineru_unpaginated_excerpts_do_not_invent_an_original_page():
    locator = mineru._segments_from_markdown("无页码的解析正文")[0].locator
    assert locator.kind == "parsed"
    assert locator.page is None


def test_zip_text_budget_is_checked_before_member_read(monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("full.md", "Text." * 100)
    monkeypatch.setattr(mineru, "MAX_MINERU_TEXT_BYTES", 100, raising=False)
    with pytest.raises(WorkspaceError, match="超出"):
        mineru._extract_segments_from_mineru_zip(archive.getvalue())


def test_large_pdf_splits_to_actual_byte_budget_and_cleans_temp_parts(monkeypatch, tmp_path):
    original = tmp_path / "large-bytes.pdf"
    writer = PdfWriter()
    for _ in range(20):
        writer.add_blank_page(400, 300)
    writer.write(original)
    budget = original.stat().st_size // 2
    monkeypatch.setattr(mineru_pdf, "TARGET_PART_BYTES", budget)
    uploaded = []

    def parse_file(path, name):
        assert path.stat().st_size <= budget
        with path.open("rb") as stream:
            uploaded.append((path, name, len(PdfReader(stream).pages)))
        return ExtractionResult(segments=[])

    result = mineru_pdf.parse_cloud_pdf(
        original, original.name, endpoint="https://mineru.net/api/v4",
        parse_file=parse_file, checkpoint=None,
    )
    assert result.segmented_pdf_pages == 20
    next_page = 1
    for path, name, size in uploaded:
        assert name == f"pages-{next_page}-{next_page + size - 1}.pdf"
        assert not path.exists()
        next_page += size
    assert next_page == 21 and len(uploaded) > 1


def test_mineru_signed_targets_are_limited_to_configured_storage_hosts():
    base = "https://mineru.net/api/v4"
    assert mineru._signed_storage_url("https://cdn-mineru.openxlab.org.cn/out.zip", base)
    with pytest.raises(WorkspaceError, match="存储域名"):
        mineru._signed_storage_url("https://unapproved.example/out.zip", base)


def test_public_transport_rejects_nonpublic_resolution_and_preserves_tls_name(monkeypatch):
    def records(*addresses):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 443)) for address in addresses]

    request = httpx.Request("GET", "https://cdn-mineru.openxlab.org.cn/result.zip?signature=fake")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: records("8.8.8.8", "127.0.0.1"))
    with pytest.raises(WorkspaceError, match="公网地址"):
        public_network._public_ip(request.url)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: records("8.8.8.8"))
    pinned = public_network._pin_request(request, public_network._public_ip(request.url))
    assert pinned.url.host == "8.8.8.8"
    assert pinned.url.query == request.url.query
    assert pinned.headers["host"] == pinned.extensions["sni_hostname"] == "cdn-mineru.openxlab.org.cn"


def test_tesseract_adapter_is_opt_in_and_scoped(monkeypatch, tmp_path):
    image = tmp_path / "fixture.png"
    monkeypatch.delenv("EXAMNOTEBOOK_TESSERACT_PATH", raising=False)
    assert image_parser._transcribe_with_tesseract(image) is None
    monkeypatch.setenv("EXAMNOTEBOOK_TESSERACT_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_TESSERACT_LANG", "eng")

    def fake_run(args, **kwargs):
        assert args[1:] == [str(image), "stdout", "-l", "eng"]
        assert kwargs["timeout"] <= 20
        return subprocess.CompletedProcess(args, 0, stdout=b"\n synthetic OCR text \n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert image_parser._transcribe_with_tesseract(image) == "synthetic OCR text"
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    assert image_parser._transcribe_with_tesseract(image) is None
