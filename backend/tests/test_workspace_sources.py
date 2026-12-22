"""Focused tests for P1-04 workspace source ingest, validation, and original download."""

from __future__ import annotations

import hashlib
import io
import struct
import threading
import uuid
import zipfile
from collections import namedtuple
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    register_workspace_errors,
    utc_now,
)
from backend.workspace.sources import require_source, source_path
from backend.workspace.sources import router as sources_router

DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])

WORKSPACE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}

EXPECTED_SOURCE_KEYS = {
    "id",
    "notebook_id",
    "filename",
    "mime",
    "size",
    "sha256",
    "created_at",
    "version",
    "index_status",
    "kind",
    "folder_id",
    "note_id",
}


def _build_test_app(manager: WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(sources_router, prefix="/api/v1")
    return app


def _seed_notebooks(manager: WorkspaceManager) -> dict[str, str]:
    now = utc_now()
    nb1 = str(uuid.uuid4())
    nb2 = str(uuid.uuid4())
    nb_archived = str(uuid.uuid4())
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            conn.executemany(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (nb1, "Microeconomics", "Course A", 0, now, now),
                    (nb2, "Linear Algebra", "Course B", 0, now, now),
                    (nb_archived, "Archived Course", "Inactive", 1, now, now),
                ],
            )
    return {"nb1": nb1, "nb2": nb2, "archived": nb_archived}


def _make_pdf(text: str = "ExamNotebook Synthetic PDF") -> bytes:
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>\nendobj\n",
    ]
    stream_body = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET\n".encode("latin-1")
    objects.append(
        f"4 0 obj\n<< /Length {len(stream_body)} >>\nstream\n".encode("ascii")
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


def _make_image(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (12, 12), (40, 120, 200)).save(buf, format=fmt)
    return buf.getvalue()


def _make_zip(entries: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data, compress_type in entries:
            zf.writestr(name, data, compress_type=compress_type)
    return buf.getvalue()


def _make_ooxml(
    main_part: str, main_content_type: str, part_xml: str, *, macro: bool = False
) -> bytes:
    entries: list[tuple[str, bytes, int]] = [
        (
            "[Content_Types].xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                f'<Override PartName="/{main_part}" ContentType="{main_content_type}"/>'
                "</Types>"
            ).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        ),
        (
            "_rels/.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                f'Target="{main_part}"/>'
                "</Relationships>"
            ).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        ),
        (main_part, part_xml.encode("utf-8"), zipfile.ZIP_DEFLATED),
    ]
    if macro:
        prefix = main_part.split("/", 1)[0]
        entries.append((f"{prefix}/vbaProject.bin", b"FAKEVBA", zipfile.ZIP_DEFLATED))
    return _make_zip(entries)


def _make_docx(*, macro: bool = False) -> bytes:
    ct = (
        "application/vnd.ms-word.document.macroEnabled.main+xml"
        if macro
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    )
    return _make_ooxml(
        "word/document.xml",
        ct,
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Synthetic DOCX</w:t></w:r></w:p></w:body>"
        "</w:document>",
        macro=macro,
    )


def _make_pptx(*, slideshow: bool = False, macro: bool = False) -> bytes:
    if macro:
        ct = "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml"
    elif slideshow:
        ct = "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml"
    else:
        ct = "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
    return _make_ooxml(
        "ppt/presentation.xml",
        ct,
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:sldSz cx="9144000" cy="6858000"/>'
        "</p:presentation>",
        macro=macro,
    )


def _make_xlsx(*, rows: int = 2, macro: bool = False) -> bytes:
    ct = (
        "application/vnd.ms-excel.sheet.macroEnabled.main+xml"
        if macro
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
    )
    row_xml = "".join(
        f'<row r="{idx}"><c r="A{idx}" t="inlineStr"><is><t>Row {idx}</t></is></c></row>'
        for idx in range(1, rows + 1)
    )
    entries: list[tuple[str, bytes, int]] = [
        (
            "[Content_Types].xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                f'<Override PartName="/xl/workbook.xml" ContentType="{ct}"/>'
                '<Override PartName="/xl/worksheets/sheet1.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                "</Types>"
            ).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        ),
        (
            "_rels/.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                'Target="xl/workbook.xml"/>'
                "</Relationships>"
            ).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        ),
        (
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>'
                "</workbook>"
            ).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        ),
        (
            "xl/_rels/workbook.xml.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                'Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        ),
        (
            "xl/worksheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{row_xml}</sheetData>"
                "</worksheet>"
            ).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        ),
    ]
    if macro:
        entries.append(("xl/vbaProject.bin", b"FAKEVBA", zipfile.ZIP_DEFLATED))
    return _make_zip(entries)


def _make_odf(mime: str, body_xml: str) -> bytes:
    return _make_zip(
        [
            ("mimetype", mime.encode("ascii"), zipfile.ZIP_STORED),
            (
                "META-INF/manifest.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
                    f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{mime}"/>'
                    '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                    "</manifest:manifest>"
                ).encode("utf-8"),
                zipfile.ZIP_DEFLATED,
            ),
            (
                "content.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
                    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                    f"<office:body>{body_xml}</office:body>"
                    "</office:document-content>"
                ).encode("utf-8"),
                zipfile.ZIP_DEFLATED,
            ),
        ]
    )


def _make_ole2(streams: list[tuple[str, bytes]]) -> bytes:
    padded_streams: list[tuple[str, bytes]] = []
    for name, data in streams:
        padded = data.ljust(max(4096, ((len(data) + 511) // 512) * 512), b"\x00")
        padded_streams.append((name, padded))

    assert 1 <= len(padded_streams) <= 3
    fat = [0xFFFFFFFF] * 128
    fat[0] = 0xFFFFFFFD  # FAT sector
    fat[1] = 0xFFFFFFFE  # Directory sector

    next_sector = 2
    stream_starts: list[int] = []
    data_sectors = bytearray()
    for _name, padded in padded_streams:
        n_sec = len(padded) // 512
        stream_starts.append(next_sector)
        for i in range(n_sec):
            sec = next_sector + i
            fat[sec] = (sec + 1) if (i + 1 < n_sec) else 0xFFFFFFFE
        next_sector += n_sec
        data_sectors.extend(padded)

    def dir_entry(
        name: str,
        obj_type: int,
        start_sec: int,
        size: int,
        right: int = -1,
        child: int = -1,
    ) -> bytes:
        raw_name = (name + "\x00").encode("utf-16-le") if name else b""
        buf = bytearray(128)
        buf[: len(raw_name)] = raw_name
        struct.pack_into(
            "<HBBIII",
            buf,
            64,
            len(raw_name),
            obj_type,
            1,
            0xFFFFFFFF,
            right & 0xFFFFFFFF,
            child & 0xFFFFFFFF,
        )
        struct.pack_into("<III", buf, 116, start_sec & 0xFFFFFFFF, size, 0)
        return bytes(buf)

    dir_buf = bytearray(512)
    dir_buf[0:128] = dir_entry("Root Entry", 5, 0xFFFFFFFE, 0, child=1)
    for idx, (name, padded) in enumerate(padded_streams):
        entry_idx = idx + 1
        right = (entry_idx + 1) if (entry_idx + 1 <= len(padded_streams)) else -1
        dir_buf[entry_idx * 128 : (entry_idx + 1) * 128] = dir_entry(
            name, 2, stream_starts[idx], len(padded), right=right
        )

    header = bytearray(512)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHHH", header, 24, 0x003E, 0x0003, 0xFFFE, 9, 6, 0)
    struct.pack_into(
        "<IIIIIIIII", header, 40, 0, 1, 1, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0
    )
    struct.pack_into("<I", header, 76, 0)
    for i in range(1, 109):
        struct.pack_into("<I", header, 76 + i * 4, 0xFFFFFFFF)

    return (
        bytes(header)
        + struct.pack("<128I", *fat)
        + bytes(dir_buf)
        + bytes(data_sectors)
    )


def _make_doc(*, encrypted: bool = False) -> bytes:
    fib = bytearray(68)
    struct.pack_into("<HH", fib, 0, 0xA5EC, 0x00C1)
    if encrypted:
        struct.pack_into("<H", fib, 10, 0x0100)
    return _make_ole2([("WordDocument", bytes(fib)), ("1Table", b"\x00" * 64)])


def _make_ppt(*, encrypted: bool = False) -> bytes:
    doc_rec = struct.pack("<HHI", 0x000F, 0x03E8, 0)
    cur_user_payload = struct.pack("<IIII", 20, 0xE391C05F, 0, 4) + b"User"
    cur_user = (
        struct.pack("<HHI", 0x0000, 0x0FF6, len(cur_user_payload)) + cur_user_payload
    )
    streams = [("PowerPoint Document", doc_rec), ("Current User", cur_user)]
    if encrypted:
        streams.append(("EncryptedSummary", b"enc"))
    return _make_ole2(streams)


def _make_xls() -> bytes:
    def rec(rtype: int, payload: bytes = b"") -> bytes:
        return struct.pack("<HH", rtype, len(payload)) + payload

    bof_globals = rec(
        0x0809, struct.pack("<HHHHII", 0x0600, 0x0005, 0x0DBB, 0x07CC, 0, 0x0600)
    )
    codepage = rec(0x0042, struct.pack("<H", 1200))
    sheet_name = b"Sheet1"
    bs_stub = struct.pack("<IHBB", 0, 0, len(sheet_name), 0) + sheet_name
    eof = rec(0x000A)
    prefix = bof_globals + codepage
    sheet_offset = len(prefix) + 4 + len(bs_stub) + len(eof)
    boundsheet = rec(
        0x0085, struct.pack("<IHBB", sheet_offset, 0, len(sheet_name), 0) + sheet_name
    )
    bof_sheet = rec(
        0x0809, struct.pack("<HHHHII", 0x0600, 0x0010, 0x0DBB, 0x07CC, 0, 0x0600)
    )
    cell = rec(0x0203, struct.pack("<HHHd", 0, 0, 0, 42.0))
    return _make_ole2(
        [("Workbook", prefix + boundsheet + eof + bof_sheet + cell + eof)]
    )


@pytest.mark.parametrize(
    "filename,payload,expected_kind,expected_mime,expect_inline",
    [
        ("lecture.pdf", _make_pdf(), "pdf", "application/pdf", True),
        (
            "notes.md",
            "# Title\n\nBody\n".encode("utf-8"),
            "markdown",
            "text/markdown",
            True,
        ),
        (
            "notes.markdown",
            "# 课程阅读\n\n行内公式 $x^2$。\n".encode("utf-8-sig"),
            "markdown",
            "text/markdown",
            True,
        ),
        ("bom-notes.txt", b"\xef\xbb\xbfhello utf8\n", "text", "text/plain", True),
        ("diagram.png", _make_image("PNG"), "image", "image/png", True),
        ("photo.jpg", _make_image("JPEG"), "image", "image/jpeg", True),
        ("photo.jpeg", _make_image("JPEG"), "image", "image/jpeg", True),
        ("banner.webp", _make_image("WEBP"), "image", "image/webp", True),
        ("legacy.doc", _make_doc(), "document", "application/msword", False),
        (
            "essay.docx",
            _make_docx(),
            "document",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            False,
        ),
        (
            "essay.odt",
            _make_odf(
                "application/vnd.oasis.opendocument.text",
                "<office:text><text:p>ODT</text:p></office:text>",
            ),
            "document",
            "application/vnd.oasis.opendocument.text",
            False,
        ),
        (
            "memo.rtf",
            b"{\\rtf1\\ansi\\deff0 {\\fonttbl{\\f0 Arial;}} Hello RTF!}",
            "document",
            "application/rtf",
            False,
        ),
        (
            "slides.ppt",
            _make_ppt(),
            "presentation",
            "application/vnd.ms-powerpoint",
            False,
        ),
        (
            "show.pps",
            _make_ppt(),
            "presentation",
            "application/vnd.ms-powerpoint",
            False,
        ),
        (
            "slides.pptx",
            _make_pptx(),
            "presentation",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            False,
        ),
        (
            "show.ppsx",
            _make_pptx(slideshow=True),
            "presentation",
            "application/vnd.openxmlformats-officedocument.presentationml.slideshow",
            False,
        ),
        (
            "deck.odp",
            _make_odf(
                "application/vnd.oasis.opendocument.presentation",
                "<office:presentation/>",
            ),
            "presentation",
            "application/vnd.oasis.opendocument.presentation",
            False,
        ),
        ("sheet.xls", _make_xls(), "spreadsheet", "application/vnd.ms-excel", False),
        (
            "sheet.xlsx",
            _make_xlsx(),
            "spreadsheet",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            False,
        ),
        (
            "sheet.ods",
            _make_odf(
                "application/vnd.oasis.opendocument.spreadsheet",
                '<office:spreadsheet><table:table table:name="Sheet1">'
                '<table:table-row><table:table-cell office:value-type="string"><text:p>1</text:p></table:table-cell></table:table-row>'
                "</table:table></office:spreadsheet>",
            ),
            "spreadsheet",
            "application/vnd.oasis.opendocument.spreadsheet",
            False,
        ),
        ("data.csv", b"\xef\xbb\xbfa,b\n1,2\n", "spreadsheet", "text/csv", False),
        (
            "data.tsv",
            "col1\tcol2\n甲\t乙\n".encode("utf-8"),
            "spreadsheet",
            "text/tab-separated-values",
            False,
        ),
    ],
)
def test_ingest_and_download_stock_types(
    tmp_path, filename, payload, expected_kind, expected_mime, expect_inline
):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    res = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": (filename, payload, "application/octet-stream")},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert set(body.keys()) == EXPECTED_SOURCE_KEYS
    assert body["notebook_id"] == nbs["nb1"]
    assert body["filename"] == filename
    assert body["mime"] == expected_mime
    assert body["size"] == len(payload)
    assert body["sha256"] == hashlib.sha256(payload).hexdigest()
    assert body["created_at"].endswith("Z")
    assert body["version"] == 1
    assert body["index_status"] == "not_indexed"
    assert body["kind"] == expected_kind

    listed = client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources")
    assert listed.status_code == 200
    assert listed.json() == [body]

    dl = client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources/{body['id']}/file")
    assert dl.status_code == 200
    assert dl.content == payload
    assert dl.headers["content-type"].split(";")[0] == expected_mime
    disposition = dl.headers["content-disposition"]
    assert disposition.startswith("inline;" if expect_inline else "attachment;")

    forced = client.get(
        f"/api/v1/notebooks/{nbs['nb1']}/sources/{body['id']}/file?download=1"
    )
    assert forced.status_code == 200
    assert forced.content == payload
    assert forced.headers["content-disposition"].startswith("attachment;")


def test_upload_rejects_unclosed_quoted_table_field(tmp_path):
    manager = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    notebook = _seed_notebooks(manager)["nb1"]
    client = TestClient(_build_test_app(manager), base_url="http://127.0.0.1")
    response = client.post(
        f"/api/v1/notebooks/{notebook}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("broken.csv", b'a,b\n1,"unclosed\n2,ok\n', "text/csv")},
    )
    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_media_type"
    assert client.get(f"/api/v1/notebooks/{notebook}/sources").json() == []


def test_upload_accepts_valid_quoted_field_crossing_csv_sample_limit(tmp_path, monkeypatch):
    from backend.workspace import source_formats

    monkeypatch.setattr(source_formats, "MAX_CSV_INSPECT_ROWS", 2)
    manager = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    notebook = _seed_notebooks(manager)["nb1"]
    client = TestClient(_build_test_app(manager), base_url="http://127.0.0.1")
    response = client.post(
        f"/api/v1/notebooks/{notebook}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("valid.csv", b'a,b\n1,"first line\nsecond line"\n', "text/csv")},
    )
    assert response.status_code == 201, response.text


def test_spaced_and_chinese_filenames_and_stable_ordering(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    assert client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources").json() == []

    spaced_name = "Lecture 01 Market Equilibrium.txt"
    chinese_name = "微观经济学 笔记 第一讲.pdf"
    r1 = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": (spaced_name, b"Supply and demand notes", "text/plain")},
    )
    r2 = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={
            "file": (
                chinese_name,
                _make_pdf("Chinese filename test"),
                "application/pdf",
            )
        },
    )
    assert r1.status_code == 201
    assert r2.status_code == 201

    dl = client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources/{r2.json()['id']}/file")
    assert dl.status_code == 200
    cd = dl.headers["content-disposition"]
    assert "filename*=UTF-8''" in cd
    assert "%E5%BE%AE%E8%A7%82" in cd

    # Force identical created_at to verify secondary ASC id sort stability.
    same_ts = "2026-11-24T12:00:00.000000Z"
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET created_at = ?", (same_ts,))

    listed = client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources").json()
    expected_ids = sorted([r1.json()["id"], r2.json()["id"]])
    assert [item["id"] for item in listed] == expected_ids


def test_duplicate_same_notebook_rejected_vs_other_notebook_allowed(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    payload = b"identical course reading material\n"
    first = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("reading.txt", payload, "text/plain")},
    )
    assert first.status_code == 201

    dup_same = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("renamed_copy.txt", payload, "text/plain")},
    )
    assert dup_same.status_code == 409
    assert dup_same.json()["detail"]["code"] == "duplicate_source"

    other_nb = client.post(
        f"/api/v1/notebooks/{nbs['nb2']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("reading.txt", payload, "text/plain")},
    )
    assert other_nb.status_code == 201
    assert other_nb.json()["id"] != first.json()["id"]

    with mgr.lease() as store:
        assert list(store.staging.iterdir()) == []


def test_cross_course_and_archived_and_public_helpers(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    up = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("note.md", b"# Course 1\n", "text/markdown")},
    )
    assert up.status_code == 201
    src_id = up.json()["id"]

    # Cross-course file download is rejected with 404.
    cross = client.get(f"/api/v1/notebooks/{nbs['nb2']}/sources/{src_id}/file")
    assert cross.status_code == 404
    assert cross.json()["detail"]["code"] == "not_found"

    # Archived notebook list/upload/download rejected with 404.
    assert client.get(f"/api/v1/notebooks/{nbs['archived']}/sources").status_code == 404
    assert (
        client.post(
            f"/api/v1/notebooks/{nbs['archived']}/sources",
            headers=WORKSPACE_HEADERS,
            files={"file": ("note.txt", b"hello", "text/plain")},
        ).status_code
        == 404
    )

    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            row = require_source(conn, nbs["nb1"], src_id)
            resolved = source_path(store, row)
            assert resolved.is_file()
            assert resolved.is_relative_to(store.originals)

            with pytest.raises(WorkspaceError) as exc_cross:
                require_source(conn, nbs["nb2"], src_id)
            assert exc_cross.value.status == 404

            with pytest.raises(WorkspaceError) as exc_bad_key:
                source_path(store, {"storage_key": "../../outside.txt"})
            assert exc_bad_key.value.status >= 400


def test_post_guard_enforced_before_multipart_parse(monkeypatch, tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("multipart parser should not run before POST guard!")

    monkeypatch.setattr(
        "backend.workspace.sources._parse_single_file_upload", fail_if_called
    )

    # Missing guard headers with invalid/arbitrary body still yields 403 without parsing multipart.
    resp = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        content=b"not even multipart",
        headers={"Content-Type": "multipart/form-data; boundary=abc"},
    )
    assert resp.status_code == 403

    # Mismatched origin also blocked before multipart parse.
    resp2 = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        content=b"not even multipart",
        headers={
            "Origin": "http://localhost",
            "X-ExamNotebook-Action": "workspace",
            "Content-Type": "multipart/form-data; boundary=abc",
        },
    )
    assert resp2.status_code == 403


@pytest.mark.parametrize(
    "bad_name",
    [
        "CON.txt",
        "nul.pdf",
        "COM1.md",
        "LPT9.csv",
        "../escape.txt",
        "sub/file.txt",
        "C:\\temp\\file.txt",
        "bad:stream.txt",
        "bad*char.txt",
        "trailing_space.txt ",
        "trailing_dot.txt.",
        ".txt",
    ],
)
def test_invalid_windows_filenames_rejected(tmp_path, bad_name):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    res = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": (bad_name, b"safe text content", "text/plain")},
    )
    assert res.status_code == 422, f"{bad_name}: {res.text}"
    assert res.json()["detail"]["code"] == "invalid_input"
    assert client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources").json() == []


@pytest.mark.parametrize(
    "filename,payload",
    [
        ("empty.txt", b""),
        ("script.exe", b"MZ\x90\x00"),
        ("legacy.wps", _make_doc()),
        ("legacy.et", _make_xls()),
        ("legacy.dps", _make_ppt()),
        ("macro.docm", _make_docx(macro=True)),
        ("macro.xlsm", _make_xlsx(macro=True)),
        ("macro.pptm", _make_pptx(macro=True)),
        ("fake.pdf", _make_image("PNG")),
        ("header_only.pdf", b"%PDF-1.4\nbroken"),
        ("truncated.pdf", _make_pdf()[:-25]),
        ("png_as.jpg", _make_image("PNG")),
        ("truncated.jpg", _make_image("JPEG")[: len(_make_image("JPEG")) // 2]),
        ("bad_utf8.txt", b"\xff\xfeH\x00i\x00"),
        ("nul_byte.txt", b"hello\x00world"),
        ("plain_zip.docx", _make_zip([("hello.txt", b"hi", zipfile.ZIP_DEFLATED)])),
        ("xlsx_as.docx", _make_xlsx()),
        ("macro_in.docx", _make_docx(macro=True)),
        ("xls_as.doc", _make_xls()),
        ("unclosed.rtf", b"{\\rtf1\\ansi {broken"),
        ("truncated.webp", _make_image("WEBP")[:20]),
        ("nul_byte.csv", b"a,b\n1,\x00\n"),
        ("bad_utf8.csv", b"\xff\xfea,b\n"),
        ("no_extension", b"plain bytes"),
    ],
)
def test_malformed_disguised_and_unverified_formats_rejected(
    tmp_path, filename, payload
):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    res = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": (filename, payload, "application/octet-stream")},
    )
    assert res.status_code in (415, 422), f"{filename}: {res.status_code} {res.text}"
    assert client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources").json() == []
    with mgr.lease() as store:
        assert list(store.staging.iterdir()) == []
        assert list(store.originals.rglob("*")) == []


def test_size_cap_disable_and_headroom_checks(monkeypatch, tmp_path):
    # Default 1024 MiB (1 GiB) and 0 disables cap.
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg_default"))
    monkeypatch.delenv("EXAMNOTEBOOK_MAX_UPLOAD_MIB", raising=False)
    mgr_default = WorkspaceManager()
    assert mgr_default.settings()["max_upload_bytes"] == 1024 * 1024 * 1024

    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg_unlimited"))
    monkeypatch.setenv("EXAMNOTEBOOK_MAX_UPLOAD_MIB", "0")
    mgr_unlimited = WorkspaceManager()
    assert mgr_unlimited.settings()["max_upload_bytes"] is None
    nbs_unlimited = _seed_notebooks(mgr_unlimited)
    unlimited_client = TestClient(
        _build_test_app(mgr_unlimited), base_url="http://127.0.0.1"
    )
    assert (
        unlimited_client.post(
            f"/api/v1/notebooks/{nbs_unlimited['nb1']}/sources",
            headers=WORKSPACE_HEADERS,
            files={"file": ("unlimited.txt", b"cap disabled upload", "text/plain")},
        ).status_code
        == 201
    )

    # Tight byte cap enforced on real uploaded file bytes (including chunked body without Content-Length).
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    with mgr.lease() as store:
        store.max_upload_bytes = 32
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    ok = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("small.txt", b"a" * 32, "text/plain")},
    )
    assert ok.status_code == 201

    too_big = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("over.txt", b"b" * 33, "text/plain")},
    )
    assert too_big.status_code == 413
    assert too_big.json()["detail"]["code"] == "payload_too_large"

    def chunked_over_limit():
        yield b"--chunkbound\r\n"
        yield b'Content-Disposition: form-data; name="file"; filename="stream.txt"\r\n'
        yield b"Content-Type: text/plain\r\n\r\n"
        yield b"x" * 20
        yield b"y" * 20
        yield b"\r\n--chunkbound--\r\n"

    chunked_resp = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers={
            **WORKSPACE_HEADERS,
            "Content-Type": "multipart/form-data; boundary=chunkbound",
        },
        content=chunked_over_limit(),
    )
    assert chunked_resp.status_code == 413
    assert chunked_resp.json()["detail"]["code"] == "payload_too_large"
    with mgr.lease() as store:
        assert list(store.staging.iterdir()) == []

    # Low disk headroom rejected with 409 and cleans staging.
    with mgr.lease() as store:
        store.max_upload_bytes = 1024 * 1024
    monkeypatch.setattr(
        "backend.workspace.db.shutil.disk_usage",
        lambda _p: DiskUsage(total=1_000_000, used=999_900, free=100),
    )
    low_space = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("nospace.txt", b"hello", "text/plain")},
    )
    assert low_space.status_code == 409
    assert low_space.json()["detail"]["code"] == "insufficient_space"
    with mgr.lease() as store:
        assert list(store.staging.iterdir()) == []


def test_pdf_byte_range_and_download_despite_large_workbook(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    pdf_bytes = _make_pdf("Range test content")
    up_pdf = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("range.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_pdf.status_code == 201
    pdf_id = up_pdf.json()["id"]
    file_url = f"/api/v1/notebooks/{nbs['nb1']}/sources/{pdf_id}/file"

    full = client.get(file_url)
    assert full.status_code == 200
    assert full.headers["accept-ranges"] == "bytes"
    assert full.content == pdf_bytes

    r_head = client.get(file_url, headers={"Range": "bytes=0-15"})
    assert r_head.status_code == 206
    assert r_head.headers["content-range"] == f"bytes 0-15/{len(pdf_bytes)}"
    assert r_head.headers["content-length"] == "16"
    assert r_head.content == pdf_bytes[:16]

    r_open = client.get(file_url, headers={"Range": "bytes=100-"})
    assert r_open.status_code == 206
    assert (
        r_open.headers["content-range"]
        == f"bytes 100-{len(pdf_bytes) - 1}/{len(pdf_bytes)}"
    )
    assert r_open.content == pdf_bytes[100:]

    r_suffix = client.get(file_url, headers={"Range": "bytes=-12"})
    assert r_suffix.status_code == 206
    assert (
        r_suffix.headers["content-range"]
        == f"bytes {len(pdf_bytes) - 12}-{len(pdf_bytes) - 1}/{len(pdf_bytes)}"
    )
    assert r_suffix.content == pdf_bytes[-12:]

    r_bad = client.get(file_url, headers={"Range": f"bytes={len(pdf_bytes) + 10}-"})
    assert r_bad.status_code == 416
    assert r_bad.headers["content-range"] == f"bytes */{len(pdf_bytes)}"

    # Large workbook (e.g. exceeding typical sheet viewing row count) still downloads original bytes cleanly.
    big_xlsx = _make_xlsx(rows=600)
    up_xlsx = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={
            "file": (
                "large.xlsx",
                big_xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert up_xlsx.status_code == 201
    dl_xlsx = client.get(
        f"/api/v1/notebooks/{nbs['nb1']}/sources/{up_xlsx.json()['id']}/file"
    )
    assert dl_xlsx.status_code == 200
    assert dl_xlsx.content == big_xlsx


def test_concurrent_duplicate_race_and_failure_cleanup(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    app = _build_test_app(mgr)

    payload = b"concurrent duplicate payload " * 64
    barrier = threading.Barrier(2)
    statuses: list[int] = []

    def upload_once():
        with TestClient(app, base_url="http://127.0.0.1") as client:
            barrier.wait(timeout=5)
            res = client.post(
                f"/api/v1/notebooks/{nbs['nb1']}/sources",
                headers=WORKSPACE_HEADERS,
                files={"file": ("race.txt", payload, "text/plain")},
            )
            statuses.append(res.status_code)

    t1 = threading.Thread(target=upload_once)
    t2 = threading.Thread(target=upload_once)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert sorted(statuses) == [201, 409]
    with mgr.lease() as store:
        assert list(store.staging.iterdir()) == []
        files = [p for p in store.originals.rglob("*") if p.is_file()]
        assert len(files) == 1
        assert files[0].read_bytes() == payload
        with store.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT id FROM sources WHERE notebook_id = ?", (nbs["nb1"],)
            ).fetchall()
            assert len(rows) == 1


def test_publish_failure_cleanup_multipart_and_non_pdf_range(monkeypatch, tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    # Malformed multipart / extra fields / invalid UUID in path -> 422 JSON error.
    assert client.get("/api/v1/notebooks/not-a-uuid/sources").status_code == 422
    multi = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files=[
            ("file", ("a.txt", b"one", "text/plain")),
            ("extra", ("b.txt", b"two", "text/plain")),
        ],
    )
    assert multi.status_code == 422
    assert (
        client.post(
            f"/api/v1/notebooks/{nbs['nb1']}/sources",
            headers=WORKSPACE_HEADERS,
            data={"file": "not-a-file-field"},
        ).status_code
        == 422
    )

    # Simulate publish/replace failure during commit: staging, originals, and DB must all remain clean.
    def fail_replace(_self, _target):
        raise OSError("simulated disk error on replace")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError):
        client.post(
            f"/api/v1/notebooks/{nbs['nb1']}/sources",
            headers=WORKSPACE_HEADERS,
            files={"file": ("fail.txt", b"must roll back", "text/plain")},
        )
    monkeypatch.undo()

    with mgr.lease() as store:
        assert list(store.staging.iterdir()) == []
        assert [p for p in store.originals.rglob("*") if p.is_file()] == []
        assert client.get(f"/api/v1/notebooks/{nbs['nb1']}/sources").json() == []

    # Non-PDF source ignores Range and serves full 200 content with Accept-Ranges: none.
    txt = b"plain text bytes without partial range"
    up_txt = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("plain.txt", txt, "text/plain")},
    )
    assert up_txt.status_code == 201
    dl_txt = client.get(
        f"/api/v1/notebooks/{nbs['nb1']}/sources/{up_txt.json()['id']}/file",
        headers={"Range": "bytes=0-4"},
    )
    assert dl_txt.status_code == 200
    assert dl_txt.headers["accept-ranges"] == "none"
    assert dl_txt.content == txt


def test_pdf_canvas_preview_negotiation_vary_head_and_explicit_download(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    nbs = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    pdf_bytes = _make_pdf("Canvas preview transport negotiation test")
    up_pdf = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("textbook.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_pdf.status_code == 201
    pdf_id = up_pdf.json()["id"]
    file_url = f"/api/v1/notebooks/{nbs['nb1']}/sources/{pdf_id}/file"

    # Default inline PDF preserves application/pdf + inline disposition and advertises Vary
    default_resp = client.get(file_url)
    assert default_resp.status_code == 200
    assert default_resp.headers["content-type"] == "application/pdf"
    assert default_resp.headers["content-disposition"].startswith("inline;")
    assert default_resp.headers["vary"] == "X-ExamNotebook-Preview"
    assert default_resp.content == pdf_bytes

    # Canvas preview header negotiates distinct MIME without Content-Disposition and preserves Range & HEAD
    canvas_headers = {"X-ExamNotebook-Preview": "canvas"}
    canvas_full = client.get(file_url, headers=canvas_headers)
    assert canvas_full.status_code == 200
    assert canvas_full.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
    assert "pdf" not in canvas_full.headers["content-type"].lower()
    assert "content-disposition" not in canvas_full.headers
    assert canvas_full.headers["vary"] == "X-ExamNotebook-Preview"
    assert canvas_full.headers["cache-control"] == "no-store"
    assert canvas_full.headers["x-content-type-options"] == "nosniff"
    assert canvas_full.headers["accept-ranges"] == "bytes"
    assert canvas_full.content == pdf_bytes

    canvas_range = client.get(
        file_url, headers={**canvas_headers, "Range": "bytes=0-31"}
    )
    assert canvas_range.status_code == 206
    assert canvas_range.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
    assert "content-disposition" not in canvas_range.headers
    assert canvas_range.headers["vary"] == "X-ExamNotebook-Preview"
    assert canvas_range.headers["content-range"] == f"bytes 0-31/{len(pdf_bytes)}"
    assert canvas_range.content == pdf_bytes[:32]

    canvas_head = client.head(file_url, headers=canvas_headers)
    assert canvas_head.status_code == 200
    assert canvas_head.headers["content-type"] == "application/vnd.examnotebook.canvas-stream"
    assert canvas_head.headers["content-length"] == str(len(pdf_bytes))
    assert canvas_head.content == b""

    canvas_bad_range = client.get(
        file_url, headers={**canvas_headers, "Range": f"bytes={len(pdf_bytes) + 5}-"}
    )
    assert canvas_bad_range.status_code == 416
    assert canvas_bad_range.headers["vary"] == "X-ExamNotebook-Preview"
    assert canvas_bad_range.headers["content-range"] == f"bytes */{len(pdf_bytes)}"

    # Explicit download ALWAYS keeps application/pdf + attachment even if canvas header is sent
    explicit_dl = client.get(f"{file_url}?download=1", headers=canvas_headers)
    assert explicit_dl.status_code == 200
    assert explicit_dl.headers["content-type"] == "application/pdf"
    assert explicit_dl.headers["content-disposition"].startswith("attachment;")
    assert explicit_dl.content == pdf_bytes

    # Cross-course and archived HEAD/GET stay 404
    assert (
        client.head(
            f"/api/v1/notebooks/{nbs['nb2']}/sources/{pdf_id}/file",
            headers=canvas_headers,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/notebooks/{nbs['archived']}/sources/{pdf_id}/file",
            headers=canvas_headers,
        ).status_code
        == 404
    )

    # Non-PDF sources never negotiate canvas preview MIME
    up_txt = client.post(
        f"/api/v1/notebooks/{nbs['nb1']}/sources",
        headers=WORKSPACE_HEADERS,
        files={"file": ("notes.txt", b"plain text", "text/plain")},
    )
    assert up_txt.status_code == 201
    txt_resp = client.get(
        f"/api/v1/notebooks/{nbs['nb1']}/sources/{up_txt.json()['id']}/file",
        headers=canvas_headers,
    )
    assert txt_resp.status_code == 200
    assert txt_resp.headers["content-type"].startswith("text/plain")
    assert "content-disposition" in txt_resp.headers


def test_workspace_rename_keeps_bytes_version_and_course_boundary(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    ids = _seed_notebooks(mgr)
    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1", headers=WORKSPACE_HEADERS)
    root = f"/api/v1/notebooks/{ids['nb1']}/sources"
    original = client.post(root, files={"file": ("tree.md", b"# Tree", "text/markdown")}).json()
    url = root + "/" + original["id"]
    payload = {"expected_name": "tree.md", "filename": "树.md"}
    assert client.patch(url.replace(ids["nb1"], ids["nb2"]), json=payload).status_code == 404
    for name, status in [("../tree.md", 422), ("bad.exe", 415), ("bad.pdf", 422)]:
        assert client.patch(url, json={**payload, "filename": name}).status_code == status
    updated = client.patch(url, json=payload)
    assert updated.status_code == 200, updated.text
    assert updated.json()["filename"] == "树.md"
    for key in ["version", "sha256", "id"]:
        assert updated.json()[key] == original[key]
    assert client.get(url + "/file").content == b"# Tree"
    assert client.patch(url, json=payload).status_code == 409
