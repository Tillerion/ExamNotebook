"""Focused tests for P2-02 document extraction and bounded chunking."""

from __future__ import annotations

import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from backend.workspace.common import WorkspaceError
from backend.workspace.knowledge import chunk as chunk_mod
from backend.workspace.knowledge import extract as extract_mod
from backend.workspace.knowledge.chunk import chunk_segments
from backend.workspace.knowledge.contracts import (
    MAX_CHUNK_CHARS,
    ExtractedSegment,
    PdfLocator,
    TextLocator,
)
from backend.workspace.knowledge.extract import extract_source


def _pdf_escape(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return escaped.encode("latin-1")


def _make_multipage_pdf(pages: list[str | None]) -> bytes:
    """Build a minimal valid multi-page PDF with real text streams or blank pages."""
    page_count = len(pages)
    # Object 1: Catalog, Object 2: Pages, Object 3: Font
    # For each page i: Page obj = 4 + 2*i, Content obj = 5 + 2*i
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(page_count))
    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {page_count} >>\nendobj\n".encode(
            "ascii"
        ),
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    for idx, page_text in enumerate(pages):
        page_obj_num = 4 + 2 * idx
        content_obj_num = 5 + 2 * idx
        if page_text is None:
            # Simulates an image-only / scanned page with a graphic rectangle and no text ops.
            stream_body = b"q 100 0 0 100 72 600 cm 0 0 1 1 re f Q\n"
        else:
            lines = page_text.split("\n")
            ops = [b"BT /F1 12 Tf 72 720 Td"]
            for line_idx, line in enumerate(lines):
                if line_idx > 0:
                    ops.append(b"0 -16 Td")
                ops.append(b"(" + _pdf_escape(line) + b") Tj")
            ops.append(b"ET\n")
            stream_body = b" ".join(ops)
        objects.append(
            (
                f"{page_obj_num} 0 obj\n"
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj_num} 0 R >>\n"
                f"endobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{content_obj_num} 0 obj\n<< /Length {len(stream_body)} >>\nstream\n".encode(
                "ascii"
            )
            + stream_body
            + b"endstream\nendobj\n"
        )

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


def _make_flate_bomb_pdf(uncompressed_size: int) -> bytes:
    """Build a valid PDF with a highly compressible Flate stream exceeding decode limit."""
    raw = b"BT /F1 12 Tf (" + (b"A" * uncompressed_size) + b") Tj ET\n"
    compressed = zlib.compress(raw, level=9)
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [4 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        f"5 0 obj\n<< /Filter /FlateDecode /Length {len(compressed)} >>\nstream\n".encode(
            "ascii"
        )
        + compressed
        + b"\nendstream\nendobj\n",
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


def test_extract_pdf_physical_pages_and_no_cross_page_chunks(tmp_path: Path):
    pdf_path = tmp_path / "course_slides.pdf"
    pdf_path.write_bytes(
        _make_multipage_pdf(
            [
                "Page one: fillna handles missing values.",
                None,  # Physical page 2 has no text layer.
                "Page three: drop_duplicates removes duplicate rows.",
                "Page four: MinMaxScaler scales features into [0, 1].",
            ]
        )
    )

    segments = extract_source("pdf", pdf_path)
    assert [seg.locator for seg in segments] == [
        PdfLocator(kind="pdf", page=1),
        PdfLocator(kind="pdf", page=3),
        PdfLocator(kind="pdf", page=4),
    ]
    assert "fillna" in segments[0].text
    assert "drop_duplicates" in segments[1].text
    assert "MinMaxScaler" in segments[2].text

    drafts = chunk_segments(segments)
    assert [d.ordinal for d in drafts] == [1, 2, 3]
    assert [d.locator for d in drafts] == [
        PdfLocator(kind="pdf", page=1),
        PdfLocator(kind="pdf", page=3),
        PdfLocator(kind="pdf", page=4),
    ]
    # PDF chunks must never merge text across physical pages even when short.
    assert "drop_duplicates" not in drafts[0].text
    assert "fillna" not in drafts[1].text


def test_extract_text_line_endings_bom_cleaning_and_exact_locators(tmp_path: Path):
    # Mix UTF-8 BOM, CRLF, CR, LF, blank lines, control chars, Chinese, and LaTeX symbols.
    raw_bytes = (
        b"\xef\xbb\xbf"
        + "# 表格处理\r\n".encode("utf-8")  # line 1 (CRLF)
        + b"\r"  # line 2 (CR blank)
        + "groupby \x07  用于按列分组。\n".encode("utf-8")  # line 3 (LF)
        + "Formula: $P^* = \\frac{a - c}{b + d}$ ≤ 100\r\n".encode("utf-8")  # line 4 (CRLF)
        + b"   \t  \n"  # line 5 (whitespace-only -> skipped, preserves line 6)
        + "merge 按列合并表格\r".encode("utf-8")  # line 6 (CR)
        + "suffixes 处理重复列名".encode("utf-8")  # line 7 (EOF)
    )
    md_path = tmp_path / "table_ops.md"
    md_path.write_bytes(raw_bytes)

    segments = extract_source("markdown", md_path)
    assert [(s.locator.line_start, s.locator.line_end) for s in segments] == [
        (1, 1),
        (3, 3),
        (4, 4),
        (6, 6),
        (7, 7),
    ]
    assert segments[0].text == "# 表格处理"
    assert "\x07" not in segments[1].text
    assert segments[1].text == "groupby 用于按列分组。"
    assert "$P^* = \\frac{a - c}{b + d}$" in segments[2].text
    assert "≤ 100" in segments[2].text

    drafts = chunk_segments(segments)
    assert [(d.ordinal, d.locator.line_start, d.locator.line_end) for d in drafts] == [
        (1, 1, 1),
        (2, 3, 4),
        (3, 6, 7),
    ]
    assert "groupby" in drafts[1].text and "$P^*" in drafts[1].text
    assert "merge" in drafts[2].text and "suffixes" in drafts[2].text


def test_chunk_long_single_line_and_long_pdf_page_respect_limits_and_overlap():
    # Single 1,750-char physical line on line 5 must split into <=800 char chunks,
    # preserve <=120 char overlap, keep locator=(5,5), and cover the full line.
    long_line = "".join(f"字{i:04d}" for i in range(350))  # 1,750 Unicode chars
    assert len(long_line) == 1750
    seg = ExtractedSegment(
        locator=TextLocator(kind="text", line_start=5, line_end=5),
        raw_text=long_line,
        text=long_line,
    )
    drafts = chunk_segments([seg])
    assert len(drafts) == 3
    assert [d.ordinal for d in drafts] == [1, 2, 3]
    for draft in drafts:
        assert draft.locator == TextLocator(kind="text", line_start=5, line_end=5)
        assert 1 <= len(draft.text) <= MAX_CHUNK_CHARS

    # Verify exact overlap <= 120 and complete coverage from start to end.
    assert drafts[0].text.startswith("字0000")
    assert drafts[-1].text.endswith("字0349")
    overlap_01 = drafts[0].text[-120:]
    assert drafts[1].text.startswith(overlap_01)

    # Long contiguous multi-line paragraph (>800 chars, no blank lines) splits on line boundaries.
    multi_lines = [
        ExtractedSegment(
            locator=TextLocator(kind="text", line_start=i, line_end=i),
            raw_text=f"Line {i:02d}: " + ("数据" * 20),
            text=f"Line {i:02d}: " + ("数据" * 20),
        )
        for i in range(1, 31)
    ]
    multi_drafts = chunk_segments(multi_lines)
    assert len(multi_drafts) >= 2
    assert all(1 <= len(d.text) <= MAX_CHUNK_CHARS for d in multi_drafts)
    assert multi_drafts[0].locator.line_start == 1
    assert multi_drafts[-1].locator.line_end == 30
    assert all(
        multi_drafts[i].locator.line_start <= multi_drafts[i - 1].locator.line_end + 1
        for i in range(1, len(multi_drafts))
    )

    # Long single PDF page (>800 chars) splits on page 2 only, never leaking to another page.
    pdf_p1 = ExtractedSegment(
        locator=PdfLocator(kind="pdf", page=1),
        raw_text="Page 1 intro.",
        text="Page 1 intro.",
    )
    pdf_p2_text = ("A" * 500) + "\n\n" + ("B" * 500) + "\n\n" + ("C" * 950)
    pdf_p2 = ExtractedSegment(
        locator=PdfLocator(kind="pdf", page=2),
        raw_text=pdf_p2_text,
        text=pdf_p2_text,
    )
    pdf_drafts = chunk_segments([pdf_p1, pdf_p2])
    assert pdf_drafts[0].locator == PdfLocator(kind="pdf", page=1)
    assert all(d.locator == PdfLocator(kind="pdf", page=2) for d in pdf_drafts[1:])
    assert all(1 <= len(d.text) <= MAX_CHUNK_CHARS for d in pdf_drafts)
    assert [d.ordinal for d in pdf_drafts] == list(range(1, len(pdf_drafts) + 1))


def test_scanned_pdf_and_blank_text_return_empty_segments(tmp_path: Path):
    scanned_pdf = tmp_path / "scanned.pdf"
    scanned_pdf.write_bytes(_make_multipage_pdf([None, None]))
    assert extract_source("pdf", scanned_pdf) == []

    blank_txt = tmp_path / "blank.txt"
    blank_txt.write_bytes(b"\xef\xbb\xbf   \r\n\t\r\n")
    assert extract_source("text", blank_txt) == []


def test_corrupt_pdf_bad_utf8_and_unsupported_kind_fail_with_structured_errors(tmp_path: Path):
    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"%PDF-1.4\nnot-valid-xref-at-all\n%%EOF\n")
    with pytest.raises(WorkspaceError) as pdf_err:
        extract_source("pdf", corrupt_pdf)
    assert pdf_err.value.status == 422
    assert pdf_err.value.code == "index_parse_failed"

    bad_utf8 = tmp_path / "bad.txt"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(WorkspaceError) as utf8_err:
        extract_source("text", bad_utf8)
    assert utf8_err.value.status == 422
    assert utf8_err.value.code == "index_parse_failed"

    nul_txt = tmp_path / "nul.txt"
    nul_txt.write_bytes(b"hello\x00world")
    with pytest.raises(WorkspaceError) as nul_err:
        extract_source("text", nul_txt)
    assert nul_err.value.status == 422
    assert nul_err.value.code == "index_parse_failed"

    with pytest.raises(WorkspaceError) as unsup_err:
        extract_source("document", tmp_path / "unsupported.bin")
    assert unsup_err.value.status == 415
    assert unsup_err.value.code == "index_unsupported"


def test_parse_budgets_size_pages_chars_chunks_and_pdf_decode_limit(monkeypatch, tmp_path: Path):
    # 1) File byte budget exceeded (Markdown 2 MiB, TXT 8 MiB, PDF 32 MiB — tested with override).
    over_md = tmp_path / "big.md"
    over_md.write_text("x" * 200, encoding="utf-8")
    with pytest.raises(WorkspaceError) as size_err:
        extract_source("markdown", over_md, max_bytes=100)
    assert size_err.value.status == 413
    assert size_err.value.code == "index_budget_exceeded"

    # 2) PDF page count budget exceeded.
    five_page_pdf = tmp_path / "five_pages.pdf"
    five_page_pdf.write_bytes(_make_multipage_pdf(["p1", "p2", "p3", "p4", "p5"]))
    with pytest.raises(WorkspaceError) as page_err:
        extract_source("pdf", five_page_pdf, max_pages=3)
    assert page_err.value.status == 413
    assert page_err.value.code == "index_budget_exceeded"

    # 3) Extracted character budget exceeded (both text and PDF).
    char_txt = tmp_path / "many_chars.txt"
    char_txt.write_text("a" * 300, encoding="utf-8")
    with pytest.raises(WorkspaceError) as char_err:
        extract_source("text", char_txt, max_chars=250)
    assert char_err.value.status == 413
    assert char_err.value.code == "index_budget_exceeded"

    with pytest.raises(WorkspaceError) as pdf_char_err:
        extract_source("pdf", five_page_pdf, max_chars=5)
    assert pdf_char_err.value.status == 413
    assert pdf_char_err.value.code == "index_budget_exceeded"

    # 4) Chunk count budget exceeded (>1,200 chunks).
    many_segments = [
        ExtractedSegment(
            locator=TextLocator(kind="text", line_start=i * 2 - 1, line_end=i * 2 - 1),
            raw_text=f"Paragraph {i}",
            text=f"Paragraph {i}",
        )
        for i in range(1, 15)
    ]
    with pytest.raises(WorkspaceError) as chunk_err:
        chunk_segments(many_segments, max_chunks=10)
    assert chunk_err.value.status == 413
    assert chunk_err.value.code == "index_budget_exceeded"

    # 5) PDF stream decode limit enforced inside worker subprocess via pypdf Configuration.
    bomb_pdf = tmp_path / "bomb.pdf"
    bomb_pdf.write_bytes(_make_flate_bomb_pdf(200_000))
    monkeypatch.setattr(extract_mod, "PDF_STREAM_DECODE_LIMIT_BYTES", 64_000)
    with pytest.raises(WorkspaceError) as bomb_err:
        extract_source("pdf", bomb_pdf)
    assert bomb_err.value.status == 413
    assert bomb_err.value.code == "index_budget_exceeded"
    assert "解压" in bomb_err.value.message

    # 6) Worker CLI rejects unexpected arguments.
    proc = subprocess.run(
        [sys.executable, str(Path(extract_mod.__file__).resolve()), "--unexpected"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    assert proc.returncode == 2


def test_pdf_subprocess_timeout_terminates_child_and_returns_504(monkeypatch, tmp_path: Path):
    pdf_path = tmp_path / "slow.pdf"
    pdf_path.write_bytes(_make_multipage_pdf(["hello"]))

    spawned: list[subprocess.Popen[str]] = []

    def spawn_hanging_worker() -> subprocess.Popen[str]:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        spawned.append(proc)
        return proc

    monkeypatch.setattr(extract_mod, "_spawn_pdf_worker", spawn_hanging_worker)
    with pytest.raises(WorkspaceError) as timeout_err:
        extract_source("pdf", pdf_path, timeout_seconds=0.25)
    assert timeout_err.value.status == 504
    assert timeout_err.value.code == "index_timeout"
    assert len(spawned) == 1
    assert spawned[0].poll() is not None


def test_raw_character_budget_bounds_whitespace_padded_text_and_pdf(tmp_path: Path):
    # 1) TXT containing "before" + whitespace + "after" exceeding max_chars must be rejected
    #    before line splitting, even though cleaned text is only 12 characters.
    padded_text = "before" + (" " * 500) + "after"
    padded_txt = tmp_path / "padded.txt"
    padded_txt.write_text(padded_text, encoding="utf-8")
    with pytest.raises(WorkspaceError) as txt_err:
        extract_source("text", padded_txt, max_chars=250)
    assert txt_err.value.status == 413
    assert txt_err.value.code == "index_budget_exceeded"

    # BOM + LF/CR semantics stay intact at the exact raw character boundary.
    bom_at_limit = tmp_path / "bom_exact.txt"
    bom_at_limit.write_bytes(b"\xef\xbb\xbf" + b"ab\r\ncd\ref\ng")  # 11 decoded chars
    segs = extract_source("text", bom_at_limit, max_chars=11)
    assert [(s.locator.line_start, s.text) for s in segs] == [
        (1, "ab"),
        (2, "cd"),
        (3, "ef"),
        (4, "g"),
    ]
    with pytest.raises(WorkspaceError) as bom_over:
        extract_source("text", bom_at_limit, max_chars=10)
    assert bom_over.value.status == 413
    assert bom_over.value.code == "index_budget_exceeded"

    # 2) Genuine Type1 PDF containing "before" + whitespace + "after" exceeding max_chars
    #    must be rejected before cleaning and before emitting subprocess JSON.
    padded_pdf = tmp_path / "padded.pdf"
    padded_pdf.write_bytes(_make_multipage_pdf([padded_text]))
    with pytest.raises(WorkspaceError) as pdf_err:
        extract_source("pdf", padded_pdf, max_chars=250)
    assert pdf_err.value.status == 413
    assert pdf_err.value.code == "index_budget_exceeded"

    # 3) PDF pages whose raw output is all whitespace still count toward cumulative raw budget.
    ws_pages_pdf = tmp_path / "ws_pages.pdf"
    ws_pages_pdf.write_bytes(_make_multipage_pdf([" " * 120, " " * 120, " " * 120]))
    with pytest.raises(WorkspaceError) as ws_pdf_err:
        extract_source("pdf", ws_pages_pdf, max_chars=300)
    assert ws_pdf_err.value.status == 413
    assert ws_pdf_err.value.code == "index_budget_exceeded"

    # 4) Bounded blank/whitespace pages and bounded blank TXT still produce honest empty [] (no_text).
    bounded_blank_pdf = tmp_path / "bounded_blank.pdf"
    bounded_blank_pdf.write_bytes(_make_multipage_pdf([None, "   ", None]))
    assert extract_source("pdf", bounded_blank_pdf, max_chars=100) == []

    bounded_blank_txt = tmp_path / "bounded_blank.txt"
    bounded_blank_txt.write_bytes(b"\xef\xbb\xbf   \r\n\t\r")
    assert extract_source("text", bounded_blank_txt, max_chars=100) == []
