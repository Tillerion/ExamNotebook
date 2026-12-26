"""Structured spreadsheet extraction (.xlsx, .xls, .ods, .csv, .tsv) with accurate row/col locators."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import python_calamine as pc

from ...common import WorkspaceError, sanitize_error_text
from ...sheets import (
    CSV_SHEET_NAME,
    MAX_SHEET_CELLS,
    MAX_SHEET_COLUMNS,
    MAX_SHEET_ROWS,
    MAX_WORKBOOK_INPUT_BYTES,
    SUPPORTED_WORKBOOK_EXTENSIONS,
    _detect_format,
    _normalize_cell,
    _normalize_csv_cell,
    _validate_zip_workbook,
)
from ..contracts import ExtractedSegment, ExtractionResult, SpreadsheetLocator

MAX_INDEX_SHEETS = 30
MAX_INDEX_ROWS_PER_SHEET = 2_000
MAX_INDEX_COLS = 40
MAX_INDEX_CHARS = 350_000
ROWS_PER_BLOCK = 12


def _fmt_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    text = str(val).replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return text[:120]


def _is_nonempty_row(row: list[Any]) -> bool:
    return any(cell is not None and str(cell).strip() != "" for cell in row)


def _format_rows_block(
    sheet_name: str,
    headers: list[str],
    rows_with_numbers: list[tuple[int, list[str]]],
) -> str:
    if not rows_with_numbers:
        return ""
    col_count = max(len(headers), *(len(r) for _, r in rows_with_numbers))
    norm_headers = [
        headers[i] if i < len(headers) and headers[i] else f"列{i + 1}"
        for i in range(col_count)
    ]

    if col_count <= 8:
        lines = [
            f"工作表：{sheet_name}（第 {rows_with_numbers[0][0]}–{rows_with_numbers[-1][0]} 行）",
            "| 行号 | " + " | ".join(norm_headers) + " |",
            "| --- | " + " | ".join("---" for _ in norm_headers) + " |",
        ]
        for row_num, cells in rows_with_numbers:
            padded = [cells[i] if i < len(cells) else "" for i in range(col_count)]
            lines.append(f"| {row_num} | " + " | ".join(padded) + " |")
        return "\n".join(lines)

    # Wide tables: compact key=value per row for readable retrieval chunks.
    lines = [
        f"工作表：{sheet_name}（第 {rows_with_numbers[0][0]}–{rows_with_numbers[-1][0]} 行）"
    ]
    for row_num, cells in rows_with_numbers:
        pairs = [
            f"{norm_headers[i]}={cells[i]}"
            for i in range(min(col_count, len(cells)))
            if cells[i]
        ]
        if pairs:
            lines.append(f"第{row_num}行：" + "；".join(pairs))
    return "\n".join(lines)


def _emit_sheet_segments(
    sheet_name: str,
    sheet_index: int,
    raw_rows: list[list[Any]],
    *,
    total_chars_budget: int,
) -> tuple[list[ExtractedSegment], int]:
    segments: list[ExtractedSegment] = []
    used_chars = 0
    nonempty: list[tuple[int, list[str]]] = []
    max_col = 1
    for r_idx, raw in enumerate(raw_rows[:MAX_INDEX_ROWS_PER_SHEET], start=1):
        sliced = raw[:MAX_INDEX_COLS]
        if not _is_nonempty_row(sliced):
            continue
        formatted = [_fmt_cell(v) for v in sliced]
        while formatted and formatted[-1] == "":
            formatted.pop()
        if not formatted:
            continue
        max_col = max(max_col, len(formatted))
        nonempty.append((r_idx, formatted))

    if not nonempty:
        return [], 0

    header_row_num, headers = nonempty[0]
    data_rows = nonempty[1:] if len(nonempty) > 1 else nonempty
    if len(nonempty) == 1:
        headers = [f"列{i + 1}" for i in range(len(nonempty[0][1]))]

    # Emit compact sheet overview segment (great for outline & overview queries).
    header_summary = "、".join(h for h in headers[:12] if h)
    overview_text = (
        f"## 工作表：{sheet_name}\n"
        f"共 {len(nonempty)} 个有效数据行 × {max_col} 列；"
        f"表头（第 {header_row_num} 行）：{header_summary or '未命名列'}"
    )
    segments.append(
        ExtractedSegment(
            locator=SpreadsheetLocator(
                kind="spreadsheet",
                sheet=sheet_name,
                sheet_index=sheet_index,
                row_start=nonempty[0][0],
                row_end=nonempty[-1][0],
                col_start=1,
                col_end=max_col,
            ),
            raw_text=overview_text,
            text=overview_text,
        )
    )
    used_chars += len(overview_text)

    for start in range(0, len(data_rows), ROWS_PER_BLOCK):
        batch = data_rows[start : start + ROWS_PER_BLOCK]
        block_text = _format_rows_block(sheet_name, headers, batch)
        if not block_text:
            continue
        if used_chars + len(block_text) > total_chars_budget:
            break
        segments.append(
            ExtractedSegment(
                locator=SpreadsheetLocator(
                    kind="spreadsheet",
                    sheet=sheet_name,
                    sheet_index=sheet_index,
                    row_start=batch[0][0],
                    row_end=batch[-1][0],
                    col_start=1,
                    col_end=max_col,
                ),
                raw_text=block_text,
                text=block_text,
            )
        )
        used_chars += len(block_text)

    return segments, used_chars


def extract_spreadsheet_source(
    file_path: Path,
    *,
    filename: str | None = None,
) -> ExtractionResult:
    """Safely extract structured worksheet blocks from Excel, ODS, CSV, or TSV."""
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        raise WorkspaceError(422, "index_parse_failed", "无法读取电子表格原件。") from exc
    if size > MAX_WORKBOOK_INPUT_BYTES:
        raise WorkspaceError(413, "index_budget_exceeded", "电子表格体积超出安全索引上限。")

    fmt = _detect_format(file_path, filename)
    segments: list[ExtractedSegment] = []
    remaining_chars = MAX_INDEX_CHARS

    if fmt in ("csv", "tsv"):
        delimiter = "\t" if fmt == "tsv" else ","
        raw_rows: list[list[Any]] = []
        try:
            with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle, delimiter=delimiter)
                for idx, row in enumerate(reader):
                    if idx >= MAX_INDEX_ROWS_PER_SHEET:
                        break
                    raw_rows.append([_normalize_csv_cell(c) for c in row[:MAX_INDEX_COLS]])
        except (UnicodeDecodeError, csv.Error, OSError) as exc:
            raise WorkspaceError(
                422,
                "index_parse_failed",
                f"解析分隔符表格失败：{sanitize_error_text(str(exc), max_len=240, collapse_whitespace=True)}",
            ) from exc
        sheet_segs, _ = _emit_sheet_segments(
            CSV_SHEET_NAME, 0, raw_rows, total_chars_budget=remaining_chars
        )
        return ExtractionResult(segments=sheet_segs, assets=[])

    if f".{fmt}" not in SUPPORTED_WORKBOOK_EXTENSIONS:
        raise WorkspaceError(415, "index_unsupported", "不支持索引该电子表格格式。")

    if fmt in ("xlsx", "ods"):
        _validate_zip_workbook(file_path, fmt)

    try:
        with pc.CalamineWorkbook.from_path(str(file_path)) as workbook:
            sheet_names = list(workbook.sheet_names)[:MAX_INDEX_SHEETS]
            for s_idx, sheet_name in enumerate(sheet_names):
                if remaining_chars < 200:
                    break
                sheet = workbook.get_sheet_by_name(sheet_name)
                if sheet.start is None:
                    continue
                start_row, start_col = sheet.start
                if start_row >= MAX_INDEX_ROWS_PER_SHEET or start_col >= MAX_INDEX_COLS:
                    continue
                if (
                    sheet.width > MAX_SHEET_COLUMNS
                    or sheet.height > MAX_SHEET_ROWS
                    or sheet.width * sheet.height > MAX_SHEET_CELLS
                ):
                    raise WorkspaceError(413, "index_budget_exceeded", "工作表行列范围过大。")
                raw_rows = sheet.to_python(
                    skip_empty_area=True, nrows=MAX_INDEX_ROWS_PER_SHEET - start_row
                )
                norm_rows = [[] for _ in range(start_row)]
                norm_rows.extend(
                    [None] * start_col + [
                        _normalize_cell(value) for value in row[:MAX_INDEX_COLS - start_col]
                    ]
                    for row in raw_rows
                )
                sheet_segs, used = _emit_sheet_segments(
                    sheet_name, s_idx, norm_rows, total_chars_budget=remaining_chars
                )
                segments.extend(sheet_segs)
                remaining_chars -= used
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(
            422,
            "index_parse_failed",
            f"解析工作簿失败：{sanitize_error_text(str(exc), max_len=240, collapse_whitespace=True)}",
        ) from exc

    return ExtractionResult(segments=segments, assets=[])
