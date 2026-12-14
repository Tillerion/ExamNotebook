import hashlib
import io
import socket
import struct
import sys
import types
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    register_workspace_errors,
    require_notebook,
    utc_now,
)
from backend.workspace.sheets import router as sheets_router


def _build_xlsx(
    sheets: list[tuple[str, str, str]],
    *,
    extra_files: dict[str, bytes | str] | None = None,
) -> bytes:
    """Build a minimal synthetic XLSX archive.

    Each sheet entry is ``(name, state, worksheet_xml)`` where ``state`` is
    ``"visible"``, ``"hidden"``, or ``"veryHidden"``.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        overrides = [
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        sheet_elems = []
        wb_rels = [
            '<Relationship Id="rIdStyles" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            'Target="styles.xml"/>'
        ]
        for idx, (name, state, sheet_xml) in enumerate(sheets, start=1):
            part = f"/xl/worksheets/sheet{idx}.xml"
            overrides.append(
                f'<Override PartName="{part}" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            state_attr = f' state="{state}"' if state != "visible" else ""
            sheet_elems.append(
                f'<sheet name="{name}" sheetId="{idx}"{state_attr} r:id="rId{idx}"/>'
            )
            wb_rels.append(
                f'<Relationship Id="rId{idx}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{idx}.xml"/>'
            )
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", sheet_xml)

        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            + "".join(overrides)
            + "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(sheet_elems)}</sheets>"
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(wb_rels)
            + "</Relationships>",
        )
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="0"/>'
            '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
            '<borders count="1"><border/></borders>'
            '<cellXfs count="2">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
            '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
            "</cellXfs>"
            "</styleSheet>",
        )
        if extra_files:
            for rel_path, content in extra_files.items():
                zf.writestr(rel_path, content)
    return buf.getvalue()


def _build_ods(sheets: list[tuple[str, bool, list[list[tuple[str, str]]]]]) -> bytes:
    """Build a minimal synthetic ODS archive.

    Each sheet is ``(name, visible, rows)``, where each cell is ``(kind, value)``
    with ``kind`` in ``("string", "float", "boolean", "empty")``.
    """
    table_xml_parts = []
    for name, visible, rows in sheets:
        style_attr = ' table:style-name="ta_vis"' if visible else ' table:style-name="ta_hidden"'
        row_xml = []
        for row in rows:
            cell_xml = []
            for kind, val in row:
                if kind == "string":
                    cell_xml.append(
                        f'<table:table-cell office:value-type="string"><text:p>{val}</text:p></table:table-cell>'
                    )
                elif kind == "float":
                    cell_xml.append(
                        f'<table:table-cell office:value-type="float" office:value="{val}"><text:p>{val}</text:p></table:table-cell>'
                    )
                elif kind == "boolean":
                    cell_xml.append(
                        f'<table:table-cell office:value-type="boolean" office:boolean-value="{val}"><text:p>{val.upper()}</text:p></table:table-cell>'
                    )
                else:
                    cell_xml.append("<table:table-cell/>")
            row_xml.append(f"<table:table-row>{''.join(cell_xml)}</table:table-row>")
        table_xml_parts.append(
            f'<table:table table:name="{name}"{style_attr}>{"".join(row_xml)}</table:table>'
        )

    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
        'office:version="1.2">'
        "<office:automatic-styles>"
        '<style:style style:name="ta_vis" style:family="table">'
        '<style:table-properties table:display="true"/>'
        "</style:style>"
        '<style:style style:name="ta_hidden" style:family="table">'
        '<style:table-properties table:display="false"/>'
        "</style:style>"
        "</office:automatic-styles>"
        "<office:body><office:spreadsheet>"
        + "".join(table_xml_parts)
        + "</office:spreadsheet></office:body>"
        "</office:document-content>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "mimetype",
            b"application/vnd.oasis.opendocument.spreadsheet",
            compress_type=zipfile.ZIP_STORED,
        )
        zf.writestr(
            "META-INF/manifest.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2">'
            '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
            '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
            "</manifest:manifest>",
        )
        zf.writestr("content.xml", content_xml)
    return buf.getvalue()


def _build_biff8_xls(sheets: list[tuple[str, bool, list[tuple[int, int, str | float]]]]) -> bytes:
    """Build a minimal valid OLE2 + BIFF8 .xls workbook."""

    def rec(rtype: int, payload: bytes) -> bytes:
        return struct.pack("<HH", rtype, len(payload)) + payload

    def short_str(text: str) -> bytes:
        raw = text.encode("ascii")
        return struct.pack("<BB", len(raw), 0) + raw

    def str16(text: str) -> bytes:
        raw = text.encode("ascii")
        return struct.pack("<HB", len(raw), 0) + raw

    bof_globals = rec(0x0809, struct.pack("<HHHHHH", 0x0600, 0x0005, 0, 0, 0, 0))
    bof_sheet = rec(0x0809, struct.pack("<HHHHHH", 0x0600, 0x0010, 0, 0, 0, 0))
    eof_rec = rec(0x000A, b"")

    sheet_streams: list[bytes] = []
    bs_placeholders: list[bytes] = []
    for name, visible, cells in sheets:
        chunks = [bof_sheet]
        for r, c, val in cells:
            if isinstance(val, str):
                chunks.append(rec(0x0204, struct.pack("<HHH", r, c, 0) + str16(val)))
            else:
                chunks.append(rec(0x0203, struct.pack("<HHHd", r, c, 0, float(val))))
        chunks.append(eof_rec)
        sheet_streams.append(b"".join(chunks))
        vis_flags = 0x0000 if visible else 0x0001
        bs_placeholders.append(rec(0x0085, struct.pack("<IH", 0, vis_flags) + short_str(name)))

    offset = len(bof_globals) + sum(len(b) for b in bs_placeholders) + len(eof_rec)
    bound_sheets = []
    for (name, visible, _cells), stream_bytes in zip(sheets, sheet_streams):
        vis_flags = 0x0000 if visible else 0x0001
        bound_sheets.append(rec(0x0085, struct.pack("<IH", offset, vis_flags) + short_str(name)))
        offset += len(stream_bytes)

    workbook_stream = bof_globals + b"".join(bound_sheets) + eof_rec + b"".join(sheet_streams)
    if len(workbook_stream) < 4096:
        workbook_stream += b"\x00" * (4096 - len(workbook_stream))
    rem = len(workbook_stream) % 512
    if rem:
        workbook_stream += b"\x00" * (512 - rem)

    n_stream_secs = len(workbook_stream) // 512
    fat = [-1] * 128
    fat[0] = -2
    fat[1] = -3
    for i in range(n_stream_secs):
        sec_idx = 2 + i
        fat[sec_idx] = (sec_idx + 1) if (i + 1 < n_stream_secs) else -2
    fat_sec = struct.pack("<128i", *fat)

    def dir_entry(name: str, etype: int, start_sec: int, size: int) -> bytes:
        if name:
            name_u16 = (name + "\x00").encode("utf-16-le")
            name_len = len(name_u16)
        else:
            name_u16 = b""
            name_len = 0
        child = 1 if etype == 5 else 0xFFFFFFFF
        return struct.pack(
            "<64sHBBIII16sIQQIII",
            name_u16.ljust(64, b"\x00"),
            name_len,
            etype,
            1,
            0xFFFFFFFF,
            0xFFFFFFFF,
            child,
            b"\x00" * 16,
            0,
            0,
            0,
            start_sec,
            size,
            0,
        )

    dir_sec = (
        dir_entry("Root Entry", 5, 0xFFFFFFFE, 0)
        + dir_entry("Workbook", 2, 2, len(workbook_stream))
        + dir_entry("", 0, 0, 0)
        + dir_entry("", 0, 0, 0)
    )
    difat = [1] + [-1] * 108
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII",
        b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1",
        b"\x00" * 16,
        0x003E,
        0x0003,
        0xFFFE,
        9,
        6,
        b"\x00" * 6,
        0,
        1,
        0,
        0,
        4096,
        0xFFFFFFFE,
        0,
        0xFFFFFFFE,
        0,
    ) + struct.pack("<109i", *difat)
    return header + dir_sec + fat_sec + workbook_stream


def _install_stub_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a test stub for ``backend.workspace.sources`` using real DB & store checks."""
    stub = types.ModuleType("backend.workspace.sources")

    def require_source(connection, notebook_id: str, source_id: str):
        require_notebook(connection, notebook_id)
        row = connection.execute(
            "SELECT id, notebook_id, filename, storage_key, mime, size, sha256, "
            "created_at, version, index_status, kind "
            "FROM sources WHERE id = ? AND notebook_id = ?",
            (str(source_id), str(notebook_id)),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "not_found", "资料不存在。")
        return row

    def source_path(store, row) -> Path:
        return (store.originals / row["storage_key"]).resolve()

    stub.require_source = require_source
    stub.source_path = source_path
    monkeypatch.setitem(sys.modules, "backend.workspace.sources", stub)
    import backend.workspace as ws_pkg

    monkeypatch.setattr(ws_pkg, "sources", stub, raising=False)


def _create_notebook(store, title: str, *, archived: int = 0) -> str:
    nb_id = str(uuid.uuid4())
    now = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (nb_id, title, "", archived, now, now),
        )
    return nb_id


def _insert_source(
    store,
    notebook_id: str,
    filename: str,
    payload: bytes,
    *,
    mime: str = "application/octet-stream",
    kind: str = "spreadsheet",
    keep_disk_extension: bool = False,
) -> str:
    src_id = str(uuid.uuid4())
    suffix = Path(filename).suffix if keep_disk_extension else ""
    storage_key = f"{notebook_id}/{src_id}{suffix}"
    target = store.originals / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    now = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
            "created_at, version, index_status, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                src_id,
                notebook_id,
                filename,
                storage_key,
                mime,
                len(payload),
                sha,
                now,
                1,
                "not_indexed",
                kind,
            ),
        )
    return src_id


def _make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[WorkspaceManager, TestClient]:
    _install_stub_sources(monkeypatch)
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    manager = WorkspaceManager(config_root=cfg, data_root=data)
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(sheets_router, prefix="/api/v1")
    client = TestClient(app, base_url="http://127.0.0.1")
    return manager, client


def test_multisheet_xlsx_visibility_saved_values_and_window(tmp_path, monkeypatch):
    manager, client = _make_client(tmp_path, monkeypatch)
    xlsx_bytes = _build_xlsx(
        [
            (
                "课程概览",
                "visible",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<dimension ref="A1:XFD1048576"/>'
                "<sheetData>"
                '<row r="2">'
                '<c r="B2" t="inlineStr"><is><t>项目</t></is></c>'
                '<c r="C2"><v>0</v></c>'
                '<c r="D2" t="b"><v>0</v></c>'
                '<c r="E2"><f>10+32</f><v>42</v></c>'
                '<c r="F2"><f>1+1</f></c>'
                '<c r="G2"><v>99</v></c>'
                "</row>"
                '<row r="3">'
                '<c r="B3" s="1"><v>45678</v></c>'
                '<c r="C3" t="str"><f>CONCAT("A","B")</f><v>AB</v></c>'
                '<c r="D3" t="b"><v>1</v></c>'
                "</row>"
                "</sheetData>"
                "</worksheet>",
            ),
            (
                "隐藏草稿",
                "hidden",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>secret</t></is></c></row></sheetData>'
                "</worksheet>",
            ),
            (
                "极深隐藏",
                "veryHidden",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>topsecret</t></is></c></row></sheetData>'
                "</worksheet>",
            ),
            (
                "成绩汇总",
                "visible",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>总分</t></is></c><c r="B1"><v>95.5</v></c></row></sheetData>'
                "</worksheet>",
            ),
        ]
    )

    with manager.lease() as store:
        nb_id = _create_notebook(store, "计量经济学")
        src_id = _insert_source(
            store,
            nb_id,
            "grades.xlsx",
            xlsx_bytes,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    sheets_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/sheets")
    assert sheets_resp.status_code == 200
    assert sheets_resp.json() == {
        "sheets": [{"name": "课程概览"}, {"name": "成绩汇总"}]
    }

    # Window starting at row 0, col 0 with 2 rows, 4 cols: row 0 is empty padding before B2.
    win1 = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{src_id}/cells?sheet=0&row=0&column=0&rows=2&columns=4"
    )
    assert win1.status_code == 200
    assert win1.json() == {
        "rows": [
            [None, None, None, None],
            [None, "项目", 0.0, False],
        ],
        "has_more_rows": True,
        "has_more_columns": True,
    }

    # Window at row 1, col 1 with 2 rows, 6 cols: includes cached formula (42.0), uncached formula (None), date ISO.
    win2 = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{src_id}/cells?sheet=0&row=1&column=1&rows=2&columns=6"
    )
    assert win2.status_code == 200
    assert win2.json() == {
        "rows": [
            ["项目", 0.0, False, 42.0, None, 99.0],
            ["2025-01-21", "AB", True, None, None, None],
        ],
        "has_more_rows": False,
        "has_more_columns": False,
    }

    # Visible sheet index 1 maps to "成绩汇总", skipping hidden/veryHidden sheets.
    sheet1 = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/cells?sheet=1")
    assert sheet1.status_code == 200
    assert sheet1.json() == {
        "rows": [["总分", 95.5]],
        "has_more_rows": False,
        "has_more_columns": False,
    }

    # Sheet index 2 does not exist among visible sheets.
    missing_sheet = client.get(f"/api/v1/notebooks/{nb_id}/sources/{src_id}/cells?sheet=2")
    assert missing_sheet.status_code == 404
    assert missing_sheet.json()["detail"]["code"] == "not_found"

    # Out-of-range row/column window returns empty rows and false flags.
    oob = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{src_id}/cells?sheet=0&row=999&column=0"
    )
    assert oob.status_code == 200
    assert oob.json() == {"rows": [], "has_more_rows": False, "has_more_columns": False}


def test_csv_and_tsv_incremental_windows_and_bounds(tmp_path, monkeypatch):
    manager, client = _make_client(tmp_path, monkeypatch)
    csv_bytes = (
        "\ufeffid,name,score,note\n"
        '00123,"Alice, B.",98,"line1\nline2"\n'
        "00456,,0,\n"
        "00789,Carol,85,ok\n"
    ).encode("utf-8")
    tsv_bytes = "term\tweight\ncpi\t0.4\nppi\t0.6\n".encode("utf-8")

    with manager.lease() as store:
        nb_id = _create_notebook(store, "统计学")
        csv_id = _insert_source(store, nb_id, "scores.csv", csv_bytes, mime="text/csv")
        tsv_id = _insert_source(store, nb_id, "weights.tsv", tsv_bytes, mime="text/tab-separated-values")

    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{csv_id}/sheets").json() == {
        "sheets": [{"name": "数据"}]
    }
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{tsv_id}/sheets").json() == {
        "sheets": [{"name": "数据"}]
    }

    csv_win = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{csv_id}/cells?sheet=0&row=1&column=0&rows=2&columns=3"
    )
    assert csv_win.status_code == 200
    assert csv_win.json() == {
        "rows": [
            ["00123", "Alice, B.", "98"],
            ["00456", None, "0"],
        ],
        "has_more_rows": True,
        "has_more_columns": True,
    }

    csv_tail = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{csv_id}/cells?sheet=0&row=3&column=1&rows=5&columns=5"
    )
    assert csv_tail.status_code == 200
    assert csv_tail.json() == {
        "rows": [["Carol", "85", "ok"]],
        "has_more_rows": False,
        "has_more_columns": False,
    }

    tsv_win = client.get(f"/api/v1/notebooks/{nb_id}/sources/{tsv_id}/cells")
    assert tsv_win.status_code == 200
    assert tsv_win.json() == {
        "rows": [["term", "weight"], ["cpi", "0.4"], ["ppi", "0.6"]],
        "has_more_rows": False,
        "has_more_columns": False,
    }

    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{csv_id}/cells?sheet=1").status_code == 404

    # Invalid bounds return structured 422.
    for query in (
        "sheet=-1",
        "row=-1",
        "column=-1",
        "rows=0",
        "rows=201",
        "columns=0",
        "columns=51",
    ):
        resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{csv_id}/cells?{query}")
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "invalid_input"


def test_existing_csv_with_unclosed_quote_does_not_display_shifted_rows(tmp_path, monkeypatch):
    manager, client = _make_client(tmp_path, monkeypatch)
    with manager.lease() as store:
        notebook = _create_notebook(store, "旧表格")
        source = _insert_source(
            store, notebook, "broken.csv", b'a,b\n1,"unclosed\n2,ok\n', mime="text/csv"
        )
    response = client.get(f"/api/v1/notebooks/{notebook}/sources/{source}/cells")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_spreadsheet"


def test_csv_scan_budget_counts_utf8_bytes(tmp_path, monkeypatch):
    import backend.workspace.sheets as sheets

    manager, client = _make_client(tmp_path, monkeypatch)
    monkeypatch.setattr(sheets, "MAX_CSV_SCAN_BYTES", 12)
    with manager.lease() as store:
        notebook = _create_notebook(store, "中文表格")
        source = _insert_source(
            store, notebook, "cn.csv", "姓名,备注\n甲,学习\n".encode("utf-8"), mime="text/csv"
        )
    response = client.get(f"/api/v1/notebooks/{notebook}/sources/{source}/cells")
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "payload_too_large"


def test_legacy_xls_and_ods_fixtures(tmp_path, monkeypatch):
    manager, client = _make_client(tmp_path, monkeypatch)
    xls_bytes = _build_biff8_xls(
        [
            ("XlsHidden", False, [(0, 0, "hidden")]),
            ("XlsVisible", True, [(0, 0, "Course"), (0, 1, 42.5)]),
        ]
    )
    ods_bytes = _build_ods(
        [
            ("OdsHidden", False, [[("string", "secret")]]),
            ("OdsVisible", True, [[("string", "Item"), ("float", "12.5"), ("boolean", "true")]]),
        ]
    )

    with manager.lease() as store:
        nb_id = _create_notebook(store, "微观经济学")
        xls_id = _insert_source(store, nb_id, "legacy.xls", xls_bytes, mime="application/vnd.ms-excel")
        ods_id = _insert_source(
            store,
            nb_id,
            "calc.ods",
            ods_bytes,
            mime="application/vnd.oasis.opendocument.spreadsheet",
        )

    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{xls_id}/sheets").json() == {
        "sheets": [{"name": "XlsVisible"}]
    }
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{xls_id}/cells").json() == {
        "rows": [["Course", 42.5]],
        "has_more_rows": False,
        "has_more_columns": False,
    }

    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{ods_id}/sheets").json() == {
        "sheets": [{"name": "OdsVisible"}]
    }
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{ods_id}/cells").json() == {
        "rows": [["Item", 12.5, True]],
        "has_more_rows": False,
        "has_more_columns": False,
    }


def test_course_isolation_archived_notebook_and_lease_held(tmp_path, monkeypatch):
    manager, client = _make_client(tmp_path, monkeypatch)
    csv_bytes = b"a,b\n1,2\n"

    with manager.lease() as store:
        nb_a = _create_notebook(store, "Course A")
        nb_b = _create_notebook(store, "Course B")
        nb_archived = _create_notebook(store, "Archived Course", archived=1)
        src_a = _insert_source(store, nb_a, "a.csv", csv_bytes)
        src_c = _insert_source(store, nb_archived, "c.csv", csv_bytes)

    # Cross-course lookup rejected with 404.
    for path in (
        f"/api/v1/notebooks/{nb_b}/sources/{src_a}/sheets",
        f"/api/v1/notebooks/{nb_b}/sources/{src_a}/cells",
        f"/api/v1/notebooks/{nb_archived}/sources/{src_c}/sheets",
        f"/api/v1/notebooks/{nb_archived}/sources/{src_c}/cells",
    ):
        resp = client.get(path)
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "not_found"

    # Route maintains workspace lease throughout the read: migrating mid-read raises 409.
    import backend.workspace.sheets as sheets_mod

    orig_read = sheets_mod.read_sheet_cells
    lease_conflict_status: list[int] = []

    def probe_lease_during_read(*args, **kwargs):
        with pytest.raises(WorkspaceError) as exc:
            manager.migrate(tmp_path / "blocked_target")
        lease_conflict_status.append(exc.value.status)
        return orig_read(*args, **kwargs)

    monkeypatch.setattr(sheets_mod, "read_sheet_cells", probe_lease_during_read)
    resp = client.get(f"/api/v1/notebooks/{nb_a}/sources/{src_a}/cells")
    assert resp.status_code == 200
    assert lease_conflict_status == [409]


def test_unsupported_corrupt_extreme_and_no_remote_fetch(tmp_path, monkeypatch):
    manager, client = _make_client(tmp_path, monkeypatch)

    corrupt_xlsx = b"not a real xlsx archive"
    bad_utf8_csv = b"col1,col2\n\xff\xfe,bad\n"
    macro_xlsx = _build_xlsx(
        [("Macro", "visible", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')],
        extra_files={"xl/vbaProject.bin": b"fake-vba"},
    )
    disguised_macro_xlsx = _build_xlsx(
        [("Macro", "visible", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')],
        extra_files={"xl/vbaProject.bin": b"fake-vba-disguised"},
    )
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document/>")
    disguised_docx = docx_buf.getvalue()
    deep_rows_xml = "".join(
        f'<row r="{r}"><c r="A{r}"><v>{r}</v></c></row>' for r in (1, 2051, 2052)
    )
    deep_xlsx = _build_xlsx(
        [
            (
                "Deep",
                "visible",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{deep_rows_xml}</sheetData>"
                "</worksheet>",
            )
        ]
    )
    sparse_bomb_xlsx = _build_xlsx(
        [
            (
                "Sparse",
                "visible",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1"><v>1</v></c></row>'
                '<row r="1048576"><c r="XFD1048576"><v>2</v></c></row>'
                "</sheetData>"
                "</worksheet>",
            )
        ]
    )
    zip_bomb_xlsx = _build_xlsx(
        [("Normal", "visible", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')],
        extra_files={"xl/padding.xml": b"A" * (2 * 1024 * 1024)},
    )
    external_link_xlsx = _build_xlsx(
        [
            (
                "Safe",
                "visible",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row r="1"><c r="A1"><f>[1]Sheet1!A1</f><v>100</v></c></row></sheetData>'
                "</worksheet>",
            )
        ],
        extra_files={
            "xl/externalLinks/externalLink1.xml": '<?xml version="1.0"?><externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>',
            "xl/externalLinks/_rels/externalLink1.xml.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLinkPath" Target="http://127.0.0.1:9/remote.xlsx" TargetMode="External"/></Relationships>',
        },
    )

    with manager.lease() as store:
        nb_id = _create_notebook(store, "边界检查")
        pdf_id = _insert_source(store, nb_id, "slides.pdf", b"%PDF-1.4\n", mime="application/pdf", kind="pdf")
        xlsm_id = _insert_source(store, nb_id, "macro.xlsm", macro_xlsx, mime="application/vnd.ms-excel.sheet.macroEnabled.12")
        disguised_macro_id = _insert_source(store, nb_id, "macro_as.xlsx", disguised_macro_xlsx)
        disguised_docx_id = _insert_source(store, nb_id, "doc_as.xlsx", disguised_docx)
        deep_id = _insert_source(store, nb_id, "deep.xlsx", deep_xlsx)
        corrupt_id = _insert_source(store, nb_id, "broken.xlsx", corrupt_xlsx)
        bad_csv_id = _insert_source(store, nb_id, "bad.csv", bad_utf8_csv, mime="text/csv")
        long_csv_id = _insert_source(store, nb_id, "longline.csv", b"a," + b"x" * 2048 + b"\n", mime="text/csv")
        sparse_id = _insert_source(store, nb_id, "sparse_extreme.xlsx", sparse_bomb_xlsx)
        bomb_id = _insert_source(store, nb_id, "zip_bomb.xlsx", zip_bomb_xlsx)
        ext_id = _insert_source(store, nb_id, "external.xlsx", external_link_xlsx)

    # Invalid UUID path parameter -> 422
    assert client.get(f"/api/v1/notebooks/not-a-uuid/sources/{deep_id}/sheets").status_code == 422

    # Non-spreadsheet kind or macro-enabled / disguised formats -> 415
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{pdf_id}/sheets").status_code == 415
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{xlsm_id}/sheets").status_code == 415
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{disguised_macro_id}/sheets").status_code == 415
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{disguised_docx_id}/sheets").status_code == 415

    # Deep row pagination (> MAX_TO_PYTHON_DIRECT_ROWS) uses streaming iter_rows cleanly
    deep_resp = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{deep_id}/cells?sheet=0&row=2050&column=0&rows=5&columns=2"
    )
    assert deep_resp.status_code == 200
    assert deep_resp.json() == {
        "rows": [[2051.0], [2052.0]],
        "has_more_rows": False,
        "has_more_columns": False,
    }

    # Corrupted workbook / invalid UTF-8 CSV -> 422
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{corrupt_id}/sheets").status_code == 422
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{bad_csv_id}/cells").status_code == 422

    # Extreme sparse grid -> 413 without OOM
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{sparse_id}/cells").status_code == 413

    # Expand budget and CSV line budget block extreme inputs cleanly with 413
    import backend.workspace.sheets as sheets_mod

    monkeypatch.setattr(sheets_mod, "MAX_CSV_LINE_CHARS", 512)
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{long_csv_id}/cells").status_code == 413

    monkeypatch.setattr(sheets_mod, "MAX_WORKBOOK_EXPANDED_BYTES", 512 * 1024)
    assert client.get(f"/api/v1/notebooks/{nb_id}/sources/{bomb_id}/sheets").status_code == 413

    # External workbook links never trigger remote network connections or fetch external values
    ext_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources/{ext_id}/cells")
    assert ext_resp.status_code == 200
    assert ext_resp.json()["rows"] == [[100.0]]

    def fail_connect(*args, **kwargs):
        raise AssertionError("remote network connection attempted")

    monkeypatch.setattr(socket.socket, "connect", fail_connect)
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            row = sys.modules["backend.workspace.sources"].require_source(conn, nb_id, ext_id)
        ext_path = sys.modules["backend.workspace.sources"].source_path(store, row)
    direct = sheets_mod.read_sheet_cells(ext_path, filename="external.xlsx")
    assert direct.rows == [[100.0]]
