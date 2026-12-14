"""Bounded synchronous document extraction with terminable PDF, OOXML, and local OCR paths."""

from __future__ import annotations

import codecs
import json
import logging
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any

if __package__:
    from ..common import WorkspaceError
    from .contracts import (
        INDEXABLE_KINDS,
        ExtractedSegment,
        ExtractionResult,
        PdfLocator,
        TextLocator,
        is_indexable_source,
    )
    from .ocr import MAX_OCR_IMAGE_EDGE, ocr_image_files
    from .ooxml import MAX_OOXML_BYTES, extract_ooxml_source
else:  # Direct subprocess execution (`python extract.py --pdf-worker`)
    INDEXABLE_KINDS = frozenset({"pdf", "markdown", "text"})
    MAX_OCR_IMAGE_EDGE = 2200
    MAX_OOXML_BYTES = 32 * 1024 * 1024

    class WorkspaceError(Exception):  # type: ignore[no-redef]
        def __init__(self, status: int, code: str, message: str) -> None:
            super().__init__(message)
            self.status = status
            self.code = code
            self.message = message


MAX_PDF_BYTES = 128 * 1024 * 1024
MAX_PDF_PAGES = 1000
MAX_PDF_OCR_PAGES = 40
PDF_OCR_DPI = 150.0
PDF_OCR_MAX_PIXELS = 5_000_000
MAX_MARKDOWN_BYTES = 2 * 1024 * 1024
MAX_TEXT_BYTES = 16 * 1024 * 1024
MAX_EXTRACTED_CHARS = 2_000_000
DEFAULT_PARSE_TIMEOUT_SECONDS = 45.0
DEFAULT_OCR_PARSE_TIMEOUT_SECONDS = 60.0

PDF_STREAM_DECODE_LIMIT_BYTES = 32 * 1024 * 1024
PDF_MAX_XREF_ENTRIES = 200_000
PDF_ROOT_RECOVERY_LIMIT = 10_000

MAX_SOURCE_BYTES: dict[str, int] = {
    "pdf": MAX_PDF_BYTES,
    "markdown": MAX_MARKDOWN_BYTES,
    "text": MAX_TEXT_BYTES,
    "document": 128 * 1024 * 1024,
    "presentation": 128 * 1024 * 1024,
    "image": 24 * 1024 * 1024,
    "spreadsheet": 64 * 1024 * 1024,
}

_PHYSICAL_LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")
_HORIZONTAL_SPACE_RE = re.compile(r"[ \t\u00a0]+")
_MULTILINE_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SINGLELINE_CTRL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")


def clean_text(raw: str, *, multiline: bool) -> str:
    """Remove control characters and redundant whitespace while preserving CJK, math, and inline syntax."""
    if not raw:
        return ""
    if not multiline:
        stripped = _SINGLELINE_CTRL_RE.sub("", raw)
        return _HORIZONTAL_SPACE_RE.sub(" ", stripped).strip()

    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _MULTILINE_CTRL_RE.sub("", normalized)
    cleaned_lines: list[str] = []
    previous_blank = False
    for line in normalized.split("\n"):
        compact = _HORIZONTAL_SPACE_RE.sub(" ", line).strip()
        if not compact:
            if cleaned_lines and not previous_blank:
                cleaned_lines.append("")
                previous_blank = True
            continue
        cleaned_lines.append(compact)
        previous_blank = False
    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()
    return "\n".join(cleaned_lines)


def _stat_source_file(path: Path, max_bytes: int) -> int:
    try:
        st = path.stat()
    except OSError as exc:
        raise WorkspaceError(422, "index_parse_failed", "无法读取资料原件文件。") from exc
    if not path.is_file():
        raise WorkspaceError(422, "index_parse_failed", "资料原件不是有效的文件。")
    if st.st_size > max_bytes:
        raise WorkspaceError(
            413,
            "index_budget_exceeded",
            f"资料文件大小超出索引上限（最多 {max_bytes} 字节）。",
        )
    return st.st_size


def _extract_text_file(
    path: Path,
    *,
    max_bytes: int,
    max_chars: int,
) -> list[ExtractedSegment]:
    _stat_source_file(path, max_bytes)
    try:
        with path.open("rb") as handle:
            raw_bytes = handle.read(max_bytes + 1)
    except OSError as exc:
        raise WorkspaceError(422, "index_parse_failed", "无法读取文本资料原件。") from exc

    if len(raw_bytes) > max_bytes:
        raise WorkspaceError(
            413,
            "index_budget_exceeded",
            f"资料文件大小超出索引上限（最多 {max_bytes} 字节）。",
        )
    if b"\x00" in raw_bytes:
        raise WorkspaceError(422, "index_parse_failed", "文本资料包含非法空字节，无法建立索引。")

    try:
        decoded = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkspaceError(
            422, "index_parse_failed", "文本资料必须使用有效的 UTF-8 编码（可带 UTF-8 BOM）。"
        ) from exc

    if decoded.startswith("\ufeff"):
        decoded = decoded[1:]

    if len(decoded) > max_chars:
        raise WorkspaceError(
            413,
            "index_budget_exceeded",
            f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
        )

    segments: list[ExtractedSegment] = []
    total_chars = 0
    for line_no, raw_line in enumerate(_PHYSICAL_LINE_SPLIT_RE.split(decoded), start=1):
        cleaned = clean_text(raw_line, multiline=False)
        if not cleaned:
            continue
        total_chars += len(cleaned)
        if total_chars > max_chars:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
            )
        segments.append(
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=line_no, line_end=line_no),
                raw_text=raw_line,
                text=cleaned,
            )
        )
    return segments


def _spawn_pdf_worker() -> subprocess.Popen[str]:
    script_path = str(Path(__file__).resolve())
    command = [sys.executable, script_path, "--pdf-worker"]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    )
    return subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=creationflags,
    )


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.communicate(timeout=2.0)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _parse_pdf_worker_output(
    stdout: str, returncode: int, *, max_chars: int = MAX_EXTRACTED_CHARS
) -> tuple[list[ExtractedSegment], list[tuple[int, Path]], int, int]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise WorkspaceError(
            422,
            "index_parse_failed",
            f"PDF 解析工作进程未返回结果（退出码 {returncode}）。",
        )
    try:
        payload = json.loads(lines[-1])
    except ValueError as exc:
        raise WorkspaceError(
            422, "index_parse_failed", "PDF 解析工作进程返回数据损坏。"
        ) from exc

    if not isinstance(payload, dict):
        raise WorkspaceError(
            422, "index_parse_failed", "PDF 解析工作进程返回格式无效。"
        )

    status = payload.get("status")
    if status == "error":
        http_status = payload.get("http_status")
        code = payload.get("code")
        message = payload.get("message")
        resolved_status = http_status if http_status in (413, 415, 422, 504) else 422
        resolved_code = (
            code if isinstance(code, str) and code else "index_parse_failed"
        )
        resolved_message = (
            message if isinstance(message, str) and message else "PDF 文本提取失败。"
        )
        raise WorkspaceError(resolved_status, resolved_code, resolved_message)

    if status != "ok" or not isinstance(payload.get("pages"), list):
        raise WorkspaceError(
            422, "index_parse_failed", "PDF 解析工作进程返回了未预期的状态。"
        )

    segments: list[ExtractedSegment] = []
    total_raw_chars = 0
    total_cleaned_chars = 0
    for item in payload["pages"]:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("page"), int)
            or item["page"] < 1
            or not isinstance(item.get("raw_text"), str)
            or not isinstance(item.get("text"), str)
        ):
            raise WorkspaceError(
                422, "index_parse_failed", "PDF 解析结果包含无效的页码或文本项。"
            )
        total_raw_chars += len(item["raw_text"])
        if total_raw_chars > max_chars:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
            )
        if not item["text"]:
            continue
        total_cleaned_chars += len(item["text"])
        if total_cleaned_chars > max_chars:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
            )
        segments.append(
            ExtractedSegment(
                locator=PdfLocator(kind="pdf", page=item["page"]),
                raw_text=item["raw_text"],
                text=item["text"],
            )
        )

    ocr_candidates: list[tuple[int, Path]] = []
    raw_candidates = payload.get("ocr_candidates")
    if isinstance(raw_candidates, list):
        for entry in raw_candidates:
            if (
                isinstance(entry, dict)
                and isinstance(entry.get("page"), int)
                and entry["page"] >= 1
                and isinstance(entry.get("path"), str)
                and entry["path"]
            ):
                ocr_candidates.append((entry["page"], Path(entry["path"])))

    return segments, ocr_candidates, total_raw_chars, total_cleaned_chars


def _extract_pdf_file(
    path: Path,
    *,
    max_bytes: int,
    max_pages: int,
    max_chars: int,
    timeout_seconds: float,
    decode_limit_bytes: int | None = None,
    max_ocr_pages: int | None = None,
) -> list[ExtractedSegment]:
    _stat_source_file(path, max_bytes)
    effective_decode_limit = (
        PDF_STREAM_DECODE_LIMIT_BYTES
        if decode_limit_bytes is None
        else decode_limit_bytes
    )
    effective_max_ocr_pages = (
        MAX_PDF_OCR_PAGES if max_ocr_pages is None else max_ocr_pages
    )
    deadline = time.monotonic() + timeout_seconds

    with tempfile.TemporaryDirectory(prefix="sn-pdf-ocr-") as raster_dir:
        request_payload = json.dumps(
            {
                "path": str(path),
                "max_bytes": max_bytes,
                "max_pages": max_pages,
                "max_chars": max_chars,
                "decode_limit_bytes": effective_decode_limit,
                "raster_dir": raster_dir,
                "max_ocr_pages": effective_max_ocr_pages,
                "ocr_dpi": PDF_OCR_DPI,
                "ocr_max_edge": MAX_OCR_IMAGE_EDGE,
                "ocr_max_pixels": PDF_OCR_MAX_PIXELS,
            },
            ensure_ascii=True,
        )
        proc: subprocess.Popen[str] | None = None
        try:
            try:
                proc = _spawn_pdf_worker()
            except OSError as exc:
                raise WorkspaceError(
                    422, "index_parse_failed", "无法启动本地 PDF 解析工作进程。"
                ) from exc

            try:
                stdout, _stderr = proc.communicate(
                    input=request_payload, timeout=timeout_seconds
                )
            except subprocess.TimeoutExpired as exc:
                _terminate_process(proc)
                raise WorkspaceError(
                    504, "index_timeout", "PDF 解析超过时间上限，已终止解析进程，请重试。"
                ) from exc

            segments, ocr_candidates, total_raw_chars, total_cleaned_chars = (
                _parse_pdf_worker_output(stdout, proc.returncode, max_chars=max_chars)
            )
        finally:
            if proc is not None and proc.poll() is None:
                _terminate_process(proc)

        if ocr_candidates:
            remaining = deadline - time.monotonic()
            if remaining <= 0.1:
                raise WorkspaceError(
                    504, "index_timeout", "PDF 扫描页 OCR 超出时间上限，请重试。"
                )
            ocr_batch = ocr_image_files(
                [candidate_path for _page, candidate_path in ocr_candidates],
                timeout_seconds=max(remaining, 1.0),
            )
            if ocr_batch.available:
                for page_no, candidate_path in ocr_candidates:
                    res = ocr_batch.results.get(str(candidate_path.resolve()))
                    if res is None or not res.ok or not res.text:
                        continue
                    ocr_formatted = clean_text(
                        f"[扫描页OCR]\n{res.text}\n（OCR识别，精确数值与版式请核对原页）",
                        multiline=True,
                    )
                    if not ocr_formatted:
                        continue
                    total_raw_chars += len(res.raw_text or res.text)
                    total_cleaned_chars += len(ocr_formatted)
                    if total_raw_chars > max_chars or total_cleaned_chars > max_chars:
                        raise WorkspaceError(
                            413,
                            "index_budget_exceeded",
                            f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
                        )
                    segments.append(
                        ExtractedSegment(
                            locator=PdfLocator(kind="pdf", page=page_no),
                            raw_text=res.raw_text or res.text,
                            text=ocr_formatted,
                        )
                    )
                segments.sort(
                    key=lambda seg: seg.locator.page
                    if isinstance(seg.locator, PdfLocator)
                    else 0
                )

    return segments


_RTF_TOKEN = re.compile(
    r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}]+)"
)


def _decode_rtf_text(raw: str) -> str:
    """Decode text runs together so multibyte hex escapes and UTF-16 pairs survive."""
    output: list[str] = []
    pending = bytearray()
    encoding = "cp1252"
    fallback_length = 1
    skip = 0
    groups: list[tuple[str, int]] = []

    def flush() -> None:
        if pending:
            output.append(pending.decode(encoding, errors="replace"))
            pending.clear()

    for token in _RTF_TOKEN.finditer(raw):
        word, number, hex_byte, symbol, brace, text = token.groups()
        if text:
            text = text.replace("\n", "").replace("\r", "")
            pending.extend(text[skip:].encode("latin-1"))
            skip = max(0, skip - len(text))
        elif brace:
            flush()
            skip = 0
            if brace == "{":
                groups.append((encoding, fallback_length))
            elif groups:
                encoding, fallback_length = groups.pop()
        elif skip:
            skip -= 1
        elif hex_byte:
            pending.append(int(hex_byte, 16))
        elif symbol in ("{", "}", "\\"):
            pending.append(ord(symbol))
        elif word == "ansicpg" and number and re.fullmatch(r"\d{1,5}", number):
            flush()
            try:
                encoding = codecs.lookup("cp" + number).name
            except LookupError:
                encoding = "cp1252"
        elif word == "uc" and number and re.fullmatch(r"\d{1,5}", number):
            fallback_length = int(number)
        elif word == "u" and number and re.fullmatch(r"-?\d{1,5}", number):
            flush()
            output.append(chr(int(number) & 0xFFFF))
            skip = fallback_length
        elif word in ("par", "line", "tab", "page") or symbol == "~":
            flush()
            output.append(" " if symbol == "~" else "\t" if word == "tab" else "\n")
    flush()
    # RTF \u values are UTF-16 code units, not necessarily full Unicode scalars.
    return "".join(output).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _extract_rtf_plain_text(path: Path, *, max_bytes: int, max_chars: int) -> ExtractionResult:
    """Lightweight stdlib RTF text extractor for offline/builtin indexing."""
    _stat_source_file(path, max_bytes)
    raw = path.read_bytes().decode("latin-1", errors="ignore")
    # Remove RTF destination groups like fonttbl, colortbl, stylesheet, pict, object.
    cleaned = re.sub(
        r"\{\\\*?(?:fonttbl|colortbl|stylesheet|info|pict|object|header|footer)[^{}]*(?:\{[^{}]*\}[^{}]*)*\}",
        " ",
        raw,
    )
    text = clean_text(_decode_rtf_text(cleaned), multiline=True)
    if not text:
        return ExtractionResult(segments=[], assets=[])
    if len(text) > max_chars:
        raise WorkspaceError(413, "index_budget_exceeded", f"资料提取字符数超出上限（最多 {max_chars} 个字符）。")
    from .contracts import ParsedLocator

    return ExtractionResult(
        segments=[
            ExtractedSegment(
                locator=ParsedLocator(kind="parsed", parser_id="builtin", page=None),
                raw_text=text,
                text=text,
            )
        ],
        assets=[],
    )


def _extract_legacy_office_via_pdf(
    path: Path,
    *,
    ext: str,
    timeout_seconds: float,
    max_bytes: int,
    max_pages: int,
    max_chars: int,
) -> ExtractionResult:
    """Convert legacy Office (.doc/.ppt/.pps/.odt/.odp) to a temporary PDF and extract text."""
    from ..office_preview import convert_office_file_to_temp_pdf
    from .contracts import ParsedLocator

    with tempfile.TemporaryDirectory(prefix="examnotebook-office-extract-") as tmp_dir:
        pdf_path = Path(tmp_dir) / "converted.pdf"
        try:
            convert_office_file_to_temp_pdf(
                path,
                ext=ext,
                output_pdf=pdf_path,
                max_input_bytes=max_bytes,
                timeout_seconds=max(timeout_seconds, 60.0),
            )
        except WorkspaceError as exc:
            raise WorkspaceError(
                exc.status if exc.status in (413, 415, 504) else 422,
                "index_parse_failed",
                f"旧版 Office 文档（{ext}）内置解析需要本机 Office/LibreOffice 转换，或在设置中启用 MinerU 云端解析器。（{exc.message}）",
            ) from None
        pdf_segments = _extract_pdf_file(
            pdf_path,
            max_bytes=max(max_bytes * 2, MAX_PDF_BYTES),
            max_pages=max_pages,
            max_chars=max_chars,
            timeout_seconds=timeout_seconds,
        )
        remapped = [
            ExtractedSegment(
                locator=ParsedLocator(
                    kind="parsed", parser_id="builtin",
                    page=seg.locator.page if isinstance(seg.locator, PdfLocator) else None,
                ),
                raw_text=seg.raw_text,
                text=seg.text,
            )
            for seg in pdf_segments
        ]
        return ExtractionResult(segments=remapped, assets=[])


def extract_source_bundle(
    kind: str,
    path: Path | str,
    *,
    filename: str | None = None,
    mime: str | None = None,
    timeout_seconds: float | None = None,
    max_bytes: int | None = None,
    max_pages: int | None = None,
    max_chars: int | None = None,
) -> ExtractionResult:
    """Synchronously extract cleaned text segments and verified embedded assets."""
    resolved_path = Path(path)
    effective_name = filename or resolved_path.name
    ext = Path(effective_name).suffix.lower() or resolved_path.suffix.lower()
    if not is_indexable_source(kind, filename=effective_name, mime=mime):
        raise WorkspaceError(
            415,
            "index_unsupported",
            "当前资料格式暂不支持建立索引。",
        )

    byte_limit = MAX_SOURCE_BYTES[kind] if max_bytes is None else max_bytes
    char_limit = MAX_EXTRACTED_CHARS if max_chars is None else max_chars
    if byte_limit < 1 or char_limit < 1:
        raise WorkspaceError(422, "invalid_input", "解析预算上限必须为正整数。")

    if kind == "spreadsheet":
        from .parsers.spreadsheet import extract_spreadsheet_source

        return extract_spreadsheet_source(resolved_path, filename=effective_name)

    if kind == "image":
        from .parsers.image_parser import extract_standalone_image_source

        return extract_standalone_image_source(resolved_path, filename=effective_name)

    if kind == "pdf":
        page_limit = MAX_PDF_PAGES if max_pages is None else max_pages
        timeout = (
            DEFAULT_PARSE_TIMEOUT_SECONDS
            if timeout_seconds is None
            else timeout_seconds
        )
        if page_limit < 1 or timeout <= 0:
            raise WorkspaceError(422, "invalid_input", "PDF 解析预算参数无效。")
        segments = _extract_pdf_file(
            resolved_path,
            max_bytes=byte_limit,
            max_pages=page_limit,
            max_chars=char_limit,
            timeout_seconds=timeout,
        )
        return ExtractionResult(segments=segments, assets=[])

    if kind in ("document", "presentation"):
        if ext == ".epub":
            from .parsers.epub_parser import extract_epub_source

            return extract_epub_source(
                resolved_path,
                filename=effective_name,
                max_chars=max(char_limit, 4_000_000),
            )
        timeout = (
            DEFAULT_OCR_PARSE_TIMEOUT_SECONDS
            if timeout_seconds is None
            else timeout_seconds
        )
        if timeout <= 0:
            raise WorkspaceError(422, "invalid_input", "Office 解析预算参数无效。")
        head = b""
        try:
            with resolved_path.open("rb") as handle:
                head = handle.read(8)
        except OSError:
            pass
        if ext in {".docx", ".pptx", ".ppsx"} or (
            ext in {".doc", ".ppt", ".pps"} and head.startswith(b"PK\x03\x04")
        ):
            ooxml_name = effective_name
            if ext == ".doc":
                ooxml_name = f"{Path(effective_name).stem}.docx"
            elif ext in {".ppt", ".pps", ".ppsx"}:
                ooxml_name = f"{Path(effective_name).stem}.pptx"
            return extract_ooxml_source(
                kind,
                resolved_path,
                filename=ooxml_name,
                max_bytes=max(byte_limit, MAX_OOXML_BYTES),
                max_chars=char_limit,
                timeout_seconds=timeout,
            )
        if ext == ".rtf" or (ext == ".doc" and head.startswith(b"{\\rtf")):
            return _extract_rtf_plain_text(
                resolved_path, max_bytes=byte_limit, max_chars=char_limit
            )
        page_limit = MAX_PDF_PAGES if max_pages is None else max_pages
        return _extract_legacy_office_via_pdf(
            resolved_path,
            ext=ext or (".ppt" if kind == "presentation" else ".doc"),
            timeout_seconds=timeout,
            max_bytes=byte_limit,
            max_pages=page_limit,
            max_chars=char_limit,
        )

    if kind == "text" and ext in {".html", ".htm"}:
        from .parsers.epub_parser import extract_html_source

        return extract_html_source(
            resolved_path,
            filename=effective_name,
            max_bytes=max(byte_limit, 32 * 1024 * 1024),
            max_chars=char_limit,
        )

    segments = _extract_text_file(
        resolved_path,
        max_bytes=byte_limit,
        max_chars=char_limit,
    )
    return ExtractionResult(segments=segments, assets=[])


def extract_source(
    kind: str,
    path: Path | str,
    *,
    filename: str | None = None,
    mime: str | None = None,
    timeout_seconds: float | None = None,
    max_bytes: int | None = None,
    max_pages: int | None = None,
    max_chars: int | None = None,
) -> list[ExtractedSegment]:
    """Synchronously extract cleaned text segments with physical page, line, slide, or DOCX locators."""
    return extract_source_bundle(
        kind,
        path,
        filename=filename,
        mime=mime,
        timeout_seconds=timeout_seconds,
        max_bytes=max_bytes,
        max_pages=max_pages,
        max_chars=max_chars,
    ).segments


def _emit_worker_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=True), flush=True)


def _apply_pypdf_decode_limits(limit_bytes: int) -> None:
    import pypdf

    config = pypdf.get_configuration().with_overwrites(
        maximum_declared_stream_length=limit_bytes,
        array_based_stream_maximum_output_length=limit_bytes,
        jbig2_maximum_output_length=limit_bytes,
        lzw_maximum_output_length=limit_bytes,
        run_length_maximum_output_length=limit_bytes,
        zlib_maximum_output_length=limit_bytes,
        brotli_maximum_output_length=limit_bytes,
        image_maximum_buffer_size=limit_bytes,
        stream_decoding_work_maximum_length=min(300_000_000, limit_bytes * 4),
        disable_legacy_handling=True,
    )
    pypdf.overwrite_configuration(config)


def _is_uniform_pil_image(pil_img) -> bool:
    rgb = pil_img.convert("RGB") if pil_img.mode not in ("RGB", "L") else pil_img
    extrema = rgb.getextrema()
    if isinstance(extrema, tuple) and extrema and isinstance(extrema[0], tuple):
        return all(lo == hi for lo, hi in extrema)
    if isinstance(extrema, tuple) and len(extrema) == 2:
        return extrema[0] == extrema[1]
    return False


def _rasterize_no_text_pages_bounded(
    pdf_path: Path,
    no_text_pages: list[int],
    *,
    raster_dir: Path,
    max_ocr_pages: int,
    dpi: float,
    max_edge: int,
    max_pixels: int,
) -> list[dict[str, Any]]:
    """Safely render actual no-text PDF pages via pypdfium2 under strict scale/pixel/page caps."""
    if not no_text_pages:
        return []
    import pypdfium2 as pdfium

    candidates: list[dict[str, Any]] = []
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        total_pages = len(doc)
        for page_no in no_text_pages:
            idx = page_no - 1
            if idx < 0 or idx >= total_pages:
                continue
            page = doc[idx]
            try:
                pts_w, pts_h = page.get_size()
                if pts_w <= 0 or pts_h <= 0:
                    continue
                scale = dpi / 72.0
                max_pts = max(pts_w, pts_h)
                if max_pts * scale > max_edge:
                    scale = max_edge / max_pts
                est_pixels = (pts_w * scale) * (pts_h * scale)
                if est_pixels > max_pixels and est_pixels > 0:
                    scale *= math.sqrt(max_pixels / est_pixels)
                scale = max(scale, 0.25)

                bitmap = page.render(scale=scale)
                try:
                    pil_img = bitmap.to_pil()
                finally:
                    bitmap.close()

                if pil_img.mode != "RGB":
                    pil_img = pil_img.convert("RGB")
                if _is_uniform_pil_image(pil_img):
                    continue

                if len(candidates) >= max_ocr_pages:
                    raise WorkspaceError(
                        413,
                        "index_budget_exceeded",
                        f"需要 OCR 识别的 PDF 扫描页数超出上限（最多 {max_ocr_pages} 页）。",
                    )

                out_path = raster_dir / f"page_{page_no:04d}.png"
                pil_img.save(out_path, format="PNG")
                candidates.append({"page": page_no, "path": str(out_path)})
            finally:
                page.close()
    finally:
        doc.close()
    return candidates


def _run_pdf_worker_cli() -> int:
    """Isolated local subprocess entry point for bounded PDF text extraction & page rasterization."""
    if sys.argv[1:] != ["--pdf-worker"]:
        _emit_worker_json(
            {
                "status": "error",
                "http_status": 422,
                "code": "index_parse_failed",
                "message": "PDF 解析工作进程仅支持受控固定参数调用。",
            }
        )
        return 2

    try:
        raw_req = sys.stdin.read()
        req = json.loads(raw_req)
        pdf_path = Path(req["path"])
        max_bytes = int(req["max_bytes"])
        max_pages = int(req["max_pages"])
        max_chars = int(req["max_chars"])
        decode_limit = int(req.get("decode_limit_bytes", PDF_STREAM_DECODE_LIMIT_BYTES))
        raw_raster_dir = req.get("raster_dir")
        raster_dir = Path(raw_raster_dir) if isinstance(raw_raster_dir, str) and raw_raster_dir else None
        max_ocr_pages = int(req.get("max_ocr_pages", MAX_PDF_OCR_PAGES))
        ocr_dpi = float(req.get("ocr_dpi", PDF_OCR_DPI))
        ocr_max_edge = int(req.get("ocr_max_edge", MAX_OCR_IMAGE_EDGE))
        ocr_max_pixels = int(req.get("ocr_max_pixels", PDF_OCR_MAX_PIXELS))
    except Exception:
        _emit_worker_json(
            {
                "status": "error",
                "http_status": 422,
                "code": "index_parse_failed",
                "message": "PDF 解析工作进程输入参数无效。",
            }
        )
        return 1

    import pypdf
    from pypdf.errors import PdfReadError, PdfStreamError

    limit_error_cls = getattr(pypdf.errors, "LimitReachedError", None)
    _apply_pypdf_decode_limits(decode_limit)

    pypdf_logger = logging.getLogger("pypdf")
    prev_level = pypdf_logger.level
    pypdf_logger.setLevel(logging.ERROR)

    try:
        size = _stat_source_file(pdf_path, max_bytes)
        pages_out: list[dict[str, Any]] = []
        no_text_pages: list[int] = []
        with pdf_path.open("rb") as handle:
            head = handle.read(1024)
            if b"%PDF-" not in head:
                raise WorkspaceError(
                    422, "index_parse_failed", "文件内容不是有效的 PDF 文档。"
                )
            tail_len = min(size, 2048)
            handle.seek(size - tail_len)
            if b"%%EOF" not in handle.read(tail_len):
                raise WorkspaceError(
                    422, "index_parse_failed", "PDF 文件不完整或缺少结束标记 %%EOF。"
                )
            handle.seek(0)
            reader = pypdf.PdfReader(
                handle,
                strict=False,
                root_object_recovery_limit=PDF_ROOT_RECOVERY_LIMIT,
                xref_stream_maximum_entries=PDF_MAX_XREF_ENTRIES,
            )
            if reader.is_encrypted:
                try:
                    decrypted = reader.decrypt("")
                except Exception as exc:
                    raise WorkspaceError(
                        422, "index_parse_failed", "暂不支持对受密码保护的 PDF 建立索引。"
                    ) from exc
                if not decrypted:
                    raise WorkspaceError(
                        422, "index_parse_failed", "暂不支持对受密码保护的 PDF 建立索引。"
                    )
            if "/Root" not in reader.trailer:
                raise WorkspaceError(
                    422, "index_parse_failed", "PDF 文档缺少根对象目录。"
                )
            page_count = len(reader.pages)
            if page_count < 1:
                raise WorkspaceError(
                    422, "index_parse_failed", "PDF 文档不包含有效页面。"
                )
            if page_count > max_pages:
                raise WorkspaceError(
                    413,
                    "index_budget_exceeded",
                    f"PDF 页数（{page_count} 页）超出索引上限（最多 {max_pages} 页）。",
                )

            total_raw_chars = 0
            total_cleaned_chars = 0
            for page_no, page in enumerate(reader.pages, start=1):
                raw_text = page.extract_text() or ""
                total_raw_chars += len(raw_text)
                if total_raw_chars > max_chars:
                    raise WorkspaceError(
                        413,
                        "index_budget_exceeded",
                        f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
                    )
                cleaned = clean_text(raw_text, multiline=True)
                if not cleaned:
                    no_text_pages.append(page_no)
                    continue
                total_cleaned_chars += len(cleaned)
                if total_cleaned_chars > max_chars:
                    raise WorkspaceError(
                        413,
                        "index_budget_exceeded",
                        f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
                    )
                pages_out.append(
                    {
                        "page": page_no,
                        "raw_text": raw_text,
                        "text": cleaned,
                    }
                )

        ocr_candidates: list[dict[str, Any]] = []
        if no_text_pages and raster_dir is not None and raster_dir.is_dir():
            ocr_candidates = _rasterize_no_text_pages_bounded(
                pdf_path,
                no_text_pages,
                raster_dir=raster_dir,
                max_ocr_pages=max_ocr_pages,
                dpi=ocr_dpi,
                max_edge=ocr_max_edge,
                max_pixels=ocr_max_pixels,
            )

        _emit_worker_json(
            {"status": "ok", "pages": pages_out, "ocr_candidates": ocr_candidates}
        )
        return 0
    except WorkspaceError as exc:
        _emit_worker_json(
            {
                "status": "error",
                "http_status": exc.status,
                "code": exc.code,
                "message": exc.message,
            }
        )
        return 1
    except Exception as exc:
        if limit_error_cls is not None and isinstance(exc, limit_error_cls):
            _emit_worker_json(
                {
                    "status": "error",
                    "http_status": 413,
                    "code": "index_budget_exceeded",
                    "message": "PDF 内容流解压大小超出安全解析上限。",
                }
            )
            return 1
        if isinstance(
            exc,
            (
                PdfReadError,
                PdfStreamError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                RecursionError,
                OSError,
                zlib.error,
                struct.error,
            ),
        ):
            _emit_worker_json(
                {
                    "status": "error",
                    "http_status": 422,
                    "code": "index_parse_failed",
                    "message": "PDF 文件结构损坏或无法提取文本。",
                }
            )
            return 1
        _emit_worker_json(
            {
                "status": "error",
                "http_status": 422,
                "code": "index_parse_failed",
                "message": "PDF 解析过程中发生未预期错误。",
            }
        )
        return 1
    finally:
        pypdf_logger.setLevel(prev_level)


if __name__ == "__main__":
    raise SystemExit(_run_pdf_worker_cli())
