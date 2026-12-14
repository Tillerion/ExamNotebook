"""Read-only spreadsheet sheet discovery and windowed cell reading routes."""

from __future__ import annotations

import codecs
import csv
import datetime
import math
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import python_calamine as pc
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from .common import WorkspaceError, get_workspace
from .db import WorkspaceStore

router = APIRouter(tags=["sheets"])

CSV_SHEET_NAME = "数据"
SUPPORTED_WORKBOOK_EXTENSIONS = frozenset({".xlsx", ".xls", ".ods"})
SUPPORTED_DELIMITED_EXTENSIONS = frozenset({".csv", ".tsv"})

MAX_WORKBOOK_INPUT_BYTES = 64 * 1024 * 1024
MAX_WORKBOOK_EXPANDED_BYTES = 128 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_WORKBOOK_SHEETS = 200

MAX_SHEET_ROWS = 250_000
MAX_SHEET_COLUMNS = 2_000
MAX_SHEET_CELLS = 5_000_000
MAX_TO_PYTHON_DIRECT_ROWS = 2_000

MAX_CSV_PROBE_BYTES = 64 * 1024
MAX_CSV_SCAN_BYTES = 32 * 1024 * 1024
MAX_CSV_SCAN_ROWS = 200_000
MAX_CSV_LINE_CHARS = 1_048_576

MAX_ROWS_PER_PAGE = 200
MAX_COLUMNS_PER_PAGE = 50
_ZIP_VERIFY_CHUNK_BYTES = 64 * 1024
_CELL_REF_RE = re.compile(r"^([A-Za-z]+)([0-9]+)$")
_DTD_MARKER_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

CellValue = str | int | float | bool | None


class SheetInfo(BaseModel):
    """Metadata for a single visible worksheet."""

    model_config = ConfigDict(extra="forbid")

    name: str


class SheetsResponse(BaseModel):
    """Ordered list of visible worksheets for a spreadsheet source."""

    model_config = ConfigDict(extra="forbid")

    sheets: list[SheetInfo]


class CellsResponse(BaseModel):
    """Windowed grid of saved spreadsheet cell values."""

    model_config = ConfigDict(extra="forbid")

    rows: list[list[CellValue]]
    has_more_rows: bool
    has_more_columns: bool


def _detect_format(path: Path, filename: str | None) -> str:
    label = filename if filename is not None else path.name
    ext = Path(label).suffix.lower()
    if ext == ".csv":
        return "csv"
    if ext == ".tsv":
        return "tsv"
    if ext in SUPPORTED_WORKBOOK_EXTENSIONS:
        return ext.lstrip(".")
    raise WorkspaceError(
        415,
        "unsupported_media_type",
        "当前仅支持 XLS、XLSX、ODS、CSV 和 TSV 电子表格。",
    )


def _normalize_cell(value: Any) -> CellValue:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return None if value == "" else value
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return str(value)
    return str(value)


def _normalize_csv_cell(value: str) -> CellValue:
    return None if value == "" else value


def _slice_calamine_row(
    src_row: Sequence[Any],
    start_col: int,
    column: int,
    c_end: int,
) -> list[CellValue]:
    out: list[CellValue] = []
    src_len = len(src_row)
    for c_idx in range(column, c_end):
        if c_idx < start_col:
            out.append(None)
        else:
            rel = c_idx - start_col
            out.append(_normalize_cell(src_row[rel]) if rel < src_len else None)
    return out


def _validate_zip_workbook(path: Path, fmt: str) -> None:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "工作簿归档条目过多，超出安全读取上限。",
                )
            declared_total = sum(max(0, info.file_size) for info in infos)
            if declared_total > MAX_WORKBOOK_EXPANDED_BYTES:
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "工作簿解压后体积过大，超出安全读取上限。",
                )

            names_lower = {info.filename.lower(): info for info in infos}
            if fmt == "xlsx":
                if "xl/vbaproject.bin" in names_lower:
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        "暂不支持读取含宏的工作簿（XLSM/VBA）。",
                    )
                if "word/document.xml" in names_lower or "ppt/presentation.xml" in names_lower:
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        "文件内部结构与电子表格不匹配。",
                    )
                if "[content_types].xml" not in names_lower or "xl/workbook.xml" not in names_lower:
                    raise WorkspaceError(
                        422,
                        "invalid_workbook",
                        "XLSX 工作簿结构不完整或已损坏。",
                    )
            elif fmt == "ods":
                if "content.xml" not in names_lower:
                    raise WorkspaceError(
                        422,
                        "invalid_workbook",
                        "ODS 工作簿结构不完整或已损坏。",
                    )
                if "mimetype" in names_lower:
                    raw_mime = zf.read(names_lower["mimetype"]).strip()
                    if raw_mime != b"application/vnd.oasis.opendocument.spreadsheet":
                        raise WorkspaceError(
                            415,
                            "unsupported_media_type",
                            "文件类型不是 ODS 电子表格。",
                        )

            actual_total = 0
            for info in infos:
                if info.flag_bits & 0x1:
                    raise WorkspaceError(
                        422,
                        "invalid_workbook",
                        "暂不支持读取加密的工作簿。",
                    )
                check_dtd = info.filename.lower().endswith((".xml", ".rels"))
                tail = b""
                with zf.open(info, "r") as entry:
                    while chunk := entry.read(_ZIP_VERIFY_CHUNK_BYTES):
                        actual_total += len(chunk)
                        if actual_total > MAX_WORKBOOK_EXPANDED_BYTES:
                            raise WorkspaceError(
                                413,
                                "payload_too_large",
                                "工作簿解压后体积过大，超出安全读取上限。",
                            )
                        if check_dtd:
                            window = tail + chunk
                            if _DTD_MARKER_RE.search(window):
                                raise WorkspaceError(
                                    422,
                                    "invalid_workbook",
                                    "工作簿包含不允许的 XML 实体或文档类型声明。",
                                )
                            tail = chunk[-16:]
    except WorkspaceError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError) as exc:
        raise WorkspaceError(
            422,
            "invalid_workbook",
            "工作簿文件格式损坏或无法解析。",
        ) from exc


def _col_letters_to_index(letters: str) -> int:
    col = 0
    for ch in letters.upper():
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return col - 1


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _resolve_xlsx_sheet_member(zf: zipfile.ZipFile, real_idx: int) -> str | None:
    names = {name.lower(): name for name in zf.namelist()}
    wb_name = names.get("xl/workbook.xml")
    if wb_name is None:
        return None
    try:
        wb_root = ET.fromstring(zf.read(wb_name))
    except ET.ParseError:
        return None

    sheet_rids: list[str] = []
    for elem in wb_root.iter():
        if _local_tag(elem.tag) == "sheet":
            rid = None
            for attr_k, attr_v in elem.attrib.items():
                if attr_k.endswith("}id") or attr_k == "id":
                    rid = attr_v
                    break
            sheet_rids.append(rid or "")
    if real_idx < 0 or real_idx >= len(sheet_rids):
        return None
    target_rid = sheet_rids[real_idx]

    rels_name = names.get("xl/_rels/workbook.xml.rels")
    if rels_name and target_rid:
        try:
            rels_root = ET.fromstring(zf.read(rels_name))
            for rel in rels_root.iter():
                if _local_tag(rel.tag) == "Relationship" and rel.attrib.get("Id") == target_rid:
                    target = rel.attrib.get("Target", "").lstrip("/")
                    if not target.lower().startswith("xl/"):
                        target = f"xl/{target}"
                    return names.get(target.lower())
        except ET.ParseError:
            pass
    return names.get(f"xl/worksheets/sheet{real_idx + 1}.xml")


def _precheck_xlsx_sheet_bounds(path: Path, real_idx: int) -> None:
    """Bound sparse worksheet cell span before calamine allocates a dense grid."""
    with zipfile.ZipFile(path, "r") as zf:
        member = _resolve_xlsx_sheet_member(zf, real_idx)
        if member is None:
            return
        min_row: int | None = None
        max_row = -1
        min_col: int | None = None
        max_col = -1
        current_row = 0
        next_col = 0
        try:
            with zf.open(member, "r") as stream:
                for event, elem in ET.iterparse(stream, events=("start", "end")):
                    tag = _local_tag(elem.tag)
                    if event == "start" and tag == "row":
                        r_attr = elem.attrib.get("r")
                        if r_attr and r_attr.isdigit():
                            current_row = int(r_attr) - 1
                        else:
                            current_row += 1
                        next_col = 0
                    elif event == "end" and tag == "c":
                        ref = elem.attrib.get("r")
                        if ref:
                            match = _CELL_REF_RE.match(ref)
                            if match:
                                col_idx = _col_letters_to_index(match.group(1))
                                row_idx = int(match.group(2)) - 1
                            else:
                                row_idx = current_row
                                col_idx = next_col
                        else:
                            row_idx = current_row
                            col_idx = next_col
                        next_col = col_idx + 1
                        has_payload = any(
                            _local_tag(child.tag) in ("v", "is", "f") for child in elem
                        )
                        if has_payload:
                            min_row = row_idx if min_row is None else min(min_row, row_idx)
                            max_row = max(max_row, row_idx)
                            min_col = col_idx if min_col is None else min(min_col, col_idx)
                            max_col = max(max_col, col_idx)
                        elem.clear()
                    elif event == "end" and tag in ("row", "sheetData", "worksheet"):
                        elem.clear()
        except ET.ParseError as exc:
            raise WorkspaceError(
                422,
                "invalid_workbook",
                "工作表 XML 格式损坏或无法解析。",
            ) from exc

    if min_row is None or min_col is None:
        return
    span_rows = max_row - min_row + 1
    span_cols = max_col - min_col + 1
    if (
        span_cols > MAX_SHEET_COLUMNS
        or span_rows > MAX_SHEET_ROWS
        or (span_rows * span_cols) > MAX_SHEET_CELLS
    ):
        raise WorkspaceError(
            413,
            "payload_too_large",
            "工作表行列范围过大，超出安全读取预算。",
        )


def _precheck_ods_sheet_bounds(path: Path, real_idx: int) -> None:
    """Bound ODS repeated-row/column expansion before calamine allocates a dense grid."""
    with zipfile.ZipFile(path, "r") as zf:
        names = {name.lower(): name for name in zf.namelist()}
        content_name = names.get("content.xml")
        if content_name is None:
            return
        table_idx = -1
        row_count = 0
        max_cols = 0
        cur_row_repeat = 1
        cur_row_cols = 0
        cur_row_has_data = False
        try:
            with zf.open(content_name, "r") as stream:
                for event, elem in ET.iterparse(stream, events=("start", "end")):
                    tag = _local_tag(elem.tag)
                    if event == "start" and tag == "table":
                        table_idx += 1
                        if table_idx == real_idx:
                            row_count = 0
                            max_cols = 0
                    elif table_idx == real_idx:
                        if event == "start" and tag == "table-row":
                            rep = elem.attrib.get(
                                "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}number-rows-repeated",
                                "1",
                            )
                            cur_row_repeat = int(rep) if rep.isdigit() else 1
                            cur_row_cols = 0
                            cur_row_has_data = False
                        elif event == "end" and tag == "table-cell":
                            rep = elem.attrib.get(
                                "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}number-columns-repeated",
                                "1",
                            )
                            col_rep = int(rep) if rep.isdigit() else 1
                            has_val = bool(
                                elem.attrib.get(
                                    "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}value-type"
                                )
                                or len(elem) > 0
                            )
                            if has_val:
                                cur_row_has_data = True
                                cur_row_cols += col_rep
                                max_cols = max(max_cols, cur_row_cols)
                                if cur_row_cols > MAX_SHEET_COLUMNS:
                                    raise WorkspaceError(
                                        413,
                                        "payload_too_large",
                                        "工作表列数超出安全读取预算。",
                                    )
                            else:
                                cur_row_cols += col_rep
                            elem.clear()
                        elif event == "end" and tag == "table-row":
                            if cur_row_has_data:
                                row_count += cur_row_repeat
                                if (
                                    row_count > MAX_SHEET_ROWS
                                    or max_cols > MAX_SHEET_COLUMNS
                                    or (row_count * max_cols) > MAX_SHEET_CELLS
                                ):
                                    raise WorkspaceError(
                                        413,
                                        "payload_too_large",
                                        "工作表行列范围过大，超出安全读取预算。",
                                    )
                            elem.clear()
                        elif event == "end" and tag == "table":
                            elem.clear()
                            break
                    elif event == "end":
                        elem.clear()
        except WorkspaceError:
            raise
        except ET.ParseError as exc:
            raise WorkspaceError(
                422,
                "invalid_workbook",
                "ODS 工作簿格式损坏或无法解析。",
            ) from exc


def _validate_workbook_file(path: Path, fmt: str) -> None:
    if not path.is_file():
        raise WorkspaceError(404, "not_found", "电子表格原件文件不存在。")
    try:
        file_size = path.stat().st_size
    except OSError as exc:
        raise WorkspaceError(404, "not_found", "无法读取电子表格原件。") from exc

    if file_size == 0:
        raise WorkspaceError(422, "invalid_workbook", "电子表格文件为空或已损坏。")
    if file_size > MAX_WORKBOOK_INPUT_BYTES:
        raise WorkspaceError(
            413,
            "payload_too_large",
            "电子表格文件体积过大，超出读取上限。",
        )

    if fmt in ("xlsx", "ods"):
        _validate_zip_workbook(path, fmt)
    elif fmt == "xls":
        try:
            with path.open("rb") as handle:
                head = handle.read(8)
        except OSError as exc:
            raise WorkspaceError(404, "not_found", "无法读取电子表格原件。") from exc
        if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                "文件扩展名为 XLS，但内容为 ZIP 归档而非传统 XLS。",
            )


def _visible_workbook_sheets(wb: pc.CalamineWorkbook) -> list[tuple[int, str]]:
    metadata = wb.sheets_metadata
    if len(metadata) > MAX_WORKBOOK_SHEETS:
        raise WorkspaceError(
            413,
            "payload_too_large",
            "工作簿包含的工作表数量超出读取上限。",
        )
    return [
        (idx, meta.name)
        for idx, meta in enumerate(metadata)
        if meta.visible == pc.SheetVisibleEnum.Visible
        and meta.typ == pc.SheetTypeEnum.WorkSheet
    ]


def _probe_utf8_text(path: Path) -> None:
    if not path.is_file():
        raise WorkspaceError(404, "not_found", "电子表格原件文件不存在。")
    try:
        with path.open("rb") as handle:
            chunk = handle.read(MAX_CSV_PROBE_BYTES)
    except OSError as exc:
        raise WorkspaceError(404, "not_found", "无法读取电子表格原件。") from exc

    if b"\x00" in chunk:
        raise WorkspaceError(
            422,
            "invalid_spreadsheet",
            "CSV/TSV 文件包含无效的二进制控制字符。",
        )
    if chunk.startswith(codecs.BOM_UTF8):
        chunk = chunk[len(codecs.BOM_UTF8) :]
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    try:
        decoder.decode(chunk, final=len(chunk) < MAX_CSV_PROBE_BYTES)
    except UnicodeDecodeError as exc:
        raise WorkspaceError(
            422,
            "invalid_spreadsheet",
            "CSV/TSV 文件不是有效的 UTF-8 文本。",
        ) from exc


def _bounded_csv_lines(path: Path) -> Iterator[str]:
    bytes_read = 0
    with path.open("r", encoding="utf-8-sig", errors="strict", newline="") as handle:
        while True:
            line = handle.readline(MAX_CSV_LINE_CHARS + 1)
            if not line:
                break
            if "\x00" in line:
                raise WorkspaceError(
                    422,
                    "invalid_spreadsheet",
                    "CSV/TSV 文件包含无效的二进制控制字符。",
                )
            if len(line) > MAX_CSV_LINE_CHARS:
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "CSV/TSV 单行长度超出读取上限。",
                )
            bytes_read += len(line.encode("utf-8"))
            if bytes_read > MAX_CSV_SCAN_BYTES:
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "CSV/TSV 读取范围超出扫描预算。",
                )
            yield line


def _read_delimited_cells(
    path: Path,
    delimiter: str,
    *,
    sheet: int,
    row: int,
    column: int,
    rows: int,
    columns: int,
) -> CellsResponse:
    if sheet != 0:
        raise WorkspaceError(404, "not_found", "工作表不存在或不可见。")
    if not path.is_file():
        raise WorkspaceError(404, "not_found", "电子表格原件文件不存在。")
    if row >= MAX_CSV_SCAN_ROWS:
        raise WorkspaceError(
            413,
            "payload_too_large",
            "CSV/TSV 请求起始行超出扫描预算。",
        )

    window_raw: list[list[str]] = []
    max_cols_in_window = 0
    has_more_rows = False
    target_end = row + rows

    try:
        reader = csv.reader(_bounded_csv_lines(path), delimiter=delimiter, strict=True)
        for r_idx, raw_row in enumerate(reader):
            if r_idx > MAX_CSV_SCAN_ROWS:
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "CSV/TSV 扫描行数超出读取预算。",
                )
            if len(raw_row) > MAX_SHEET_COLUMNS:
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "CSV/TSV 列数超出读取预算。",
                )
            if r_idx < row:
                continue
            if r_idx < target_end:
                window_raw.append(raw_row)
                if len(raw_row) > max_cols_in_window:
                    max_cols_in_window = len(raw_row)
            else:
                has_more_rows = True
                break
    except WorkspaceError:
        raise
    except (UnicodeDecodeError, csv.Error) as exc:
        raise WorkspaceError(
            422,
            "invalid_spreadsheet",
            "CSV/TSV 文件格式无效或不是合法的 UTF-8 文本。",
        ) from exc
    except OSError as exc:
        raise WorkspaceError(404, "not_found", "无法读取电子表格原件。") from exc

    if not window_raw or (column > 0 and column >= max_cols_in_window):
        return CellsResponse(rows=[], has_more_rows=False, has_more_columns=False)

    if max_cols_in_window == 0:
        return CellsResponse(
            rows=[[] for _ in window_raw],
            has_more_rows=has_more_rows,
            has_more_columns=False,
        )

    c_end = min(max_cols_in_window, column + columns)
    has_more_columns = max_cols_in_window > c_end
    normalized_rows = [
        [
            _normalize_csv_cell(raw_row[c_idx]) if c_idx < len(raw_row) else None
            for c_idx in range(column, c_end)
        ]
        for raw_row in window_raw
    ]
    return CellsResponse(
        rows=normalized_rows,
        has_more_rows=has_more_rows,
        has_more_columns=has_more_columns,
    )


def _read_workbook_cells(
    path: Path,
    fmt: str,
    *,
    sheet: int,
    row: int,
    column: int,
    rows: int,
    columns: int,
) -> CellsResponse:
    _validate_workbook_file(path, fmt)
    try:
        with pc.CalamineWorkbook.from_path(path) as wb:
            visible = _visible_workbook_sheets(wb)
            if sheet < 0 or sheet >= len(visible):
                raise WorkspaceError(404, "not_found", "工作表不存在或不可见。")
            real_idx, _name = visible[sheet]
            if fmt == "xlsx":
                _precheck_xlsx_sheet_bounds(path, real_idx)
            elif fmt == "ods":
                _precheck_ods_sheet_bounds(path, real_idx)
            ws = wb.get_sheet_by_index(real_idx)
            if ws.start is None or ws.end is None:
                return CellsResponse(rows=[], has_more_rows=False, has_more_columns=False)

            start_row, start_col = ws.start
            end_row, end_col = ws.end
            ws_height = ws.height
            ws_width = ws.width
            if (
                ws_width > MAX_SHEET_COLUMNS
                or ws_height > MAX_SHEET_ROWS
                or (ws_height * ws_width) > MAX_SHEET_CELLS
            ):
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "工作表行列范围过大，超出安全读取预算。",
                )

            total_rows = end_row + 1
            total_cols = end_col + 1
            if row >= total_rows or column >= total_cols:
                return CellsResponse(rows=[], has_more_rows=False, has_more_columns=False)

            r_end = min(total_rows, row + rows)
            c_end = min(total_cols, column + columns)
            win_cols = c_end - column
            has_more_rows = total_rows > r_end
            has_more_columns = total_cols > c_end

            if r_end <= start_row or c_end <= start_col:
                return CellsResponse(
                    rows=[[None] * win_cols for _ in range(r_end - row)],
                    has_more_rows=has_more_rows,
                    has_more_columns=has_more_columns,
                )

            rows_after_start = r_end - start_row
            if rows_after_start <= MAX_TO_PYTHON_DIRECT_ROWS:
                raw_rows = ws.to_python(skip_empty_area=True, nrows=rows_after_start)
                grid: list[list[CellValue]] = []
                for r_idx in range(row, r_end):
                    if r_idx < start_row:
                        grid.append([None] * win_cols)
                    else:
                        src_idx = r_idx - start_row
                        src_row = raw_rows[src_idx] if src_idx < len(raw_rows) else ()
                        grid.append(_slice_calamine_row(src_row, start_col, column, c_end))
                return CellsResponse(
                    rows=grid,
                    has_more_rows=has_more_rows,
                    has_more_columns=has_more_columns,
                )

            if r_end * ws_width > MAX_SHEET_CELLS:
                raise WorkspaceError(
                    413,
                    "payload_too_large",
                    "工作表扫描单元格数量超出读取预算。",
                )
            grid = []
            for r_idx, src_row in enumerate(ws.iter_rows()):
                if r_idx >= r_end:
                    break
                if r_idx >= row:
                    grid.append(_slice_calamine_row(src_row, start_col, column, c_end))
            while len(grid) < (r_end - row):
                grid.append([None] * win_cols)
            return CellsResponse(
                rows=grid,
                has_more_rows=has_more_rows,
                has_more_columns=has_more_columns,
            )
    except WorkspaceError:
        raise
    except pc.PasswordError as exc:
        raise WorkspaceError(
            422,
            "invalid_workbook",
            "暂不支持读取受密码保护的工作簿。",
        ) from exc
    except (pc.CalamineError, OSError) as exc:
        raise WorkspaceError(
            422,
            "invalid_workbook",
            "工作簿文件格式损坏或无法解析。",
        ) from exc


def list_sheets(path: Path, *, filename: str | None = None) -> SheetsResponse:
    """List visible sheets for a local spreadsheet file in workbook order."""
    fmt = _detect_format(path, filename)
    if fmt in ("csv", "tsv"):
        _probe_utf8_text(path)
        return SheetsResponse(sheets=[SheetInfo(name=CSV_SHEET_NAME)])

    _validate_workbook_file(path, fmt)
    try:
        with pc.CalamineWorkbook.from_path(path) as wb:
            visible = _visible_workbook_sheets(wb)
    except WorkspaceError:
        raise
    except pc.PasswordError as exc:
        raise WorkspaceError(
            422,
            "invalid_workbook",
            "暂不支持读取受密码保护的工作簿。",
        ) from exc
    except (pc.CalamineError, OSError) as exc:
        raise WorkspaceError(
            422,
            "invalid_workbook",
            "工作簿文件格式损坏或无法解析。",
        ) from exc
    return SheetsResponse(sheets=[SheetInfo(name=name) for _idx, name in visible])


def read_sheet_cells(
    path: Path,
    *,
    filename: str | None = None,
    sheet: int = 0,
    row: int = 0,
    column: int = 0,
    rows: int = 100,
    columns: int = 20,
) -> CellsResponse:
    """Read a bounded 0-based rectangular cell window from a local spreadsheet file."""
    fmt = _detect_format(path, filename)
    if fmt == "csv":
        return _read_delimited_cells(
            path, ",", sheet=sheet, row=row, column=column, rows=rows, columns=columns
        )
    if fmt == "tsv":
        return _read_delimited_cells(
            path, "\t", sheet=sheet, row=row, column=column, rows=rows, columns=columns
        )
    return _read_workbook_cells(
        path, fmt, sheet=sheet, row=row, column=column, rows=rows, columns=columns
    )


def _resolve_source(
    store: WorkspaceStore, notebook_id: UUID, source_id: UUID
) -> tuple[Path, str]:
    # Imported inside endpoint scope while parallel sources module develops.
    from . import sources

    with store.transaction(write=False) as conn:
        row = sources.require_source(conn, str(notebook_id), str(source_id))
        kind = row["kind"]
        filename = row["filename"]
    if kind != "spreadsheet":
        raise WorkspaceError(
            415,
            "unsupported_media_type",
            "该资料不是电子表格，不支持工作表读取。",
        )
    path = sources.source_path(store, row)
    return path, filename


@router.get(
    "/notebooks/{notebook_id}/sources/{source_id}/sheets",
    response_model=SheetsResponse,
)
def get_source_sheets(
    notebook_id: UUID,
    source_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> SheetsResponse:
    path, filename = _resolve_source(store, notebook_id, source_id)
    return list_sheets(path, filename=filename)


@router.get(
    "/notebooks/{notebook_id}/sources/{source_id}/cells",
    response_model=CellsResponse,
)
def get_source_cells(
    notebook_id: UUID,
    source_id: UUID,
    sheet: int = Query(default=0, ge=0),
    row: int = Query(default=0, ge=0),
    column: int = Query(default=0, ge=0),
    rows: int = Query(default=100, ge=1, le=MAX_ROWS_PER_PAGE),
    columns: int = Query(default=20, ge=1, le=MAX_COLUMNS_PER_PAGE),
    store: WorkspaceStore = Depends(get_workspace),
) -> CellsResponse:
    path, filename = _resolve_source(store, notebook_id, source_id)
    return read_sheet_cells(
        path,
        filename=filename,
        sheet=sheet,
        row=row,
        column=column,
        rows=rows,
        columns=columns,
    )
