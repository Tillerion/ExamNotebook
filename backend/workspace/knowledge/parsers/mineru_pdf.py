"""Bounded PDF slicing and durable progress for MinerU cloud indexing.

Uses C++ pypdfium2 for fast, low-memory page inspection and slicing when available,
falling back cleanly to pypdf. Supports smart byte-budget initial slice estimation,
oversized single-page raster compression, chapter-boundary alignment, and durable
SQLite checkpoints so 200 MB–1 GB textbooks and >200-page documents resume cleanly.
"""

from __future__ import annotations

import hashlib
import io
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable

from pydantic import TypeAdapter
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from ...common import WorkspaceError
from ...db import WorkspaceStore
from ..contracts import ExtractedSegment, ExtractionResult, ParsedLocator, PdfLocator

MAX_WHOLE_PAGES = 200
TARGET_PART_PAGES = 150
TARGET_PART_BYTES = 60_000_000
MAX_BOOK_PAGES = 4_000
MAX_PARTS = 128
MAX_BOOK_TEXT_BYTES = 96 * 1024 * 1024
DEFAULT_PART_RETRIES = 2
ADAPTIVE_MIN_SPAN_PAGES = 15
_SINGLE_PAGE_COMPRESS_MIN_BUDGET = 128 * 1024
_SEGMENTS = TypeAdapter(list[ExtractedSegment])


class MineruPdfPartError(WorkspaceError):
    """A segmented job must keep its checkpoint and be retried as a segmented job."""


@dataclass(frozen=True, slots=True)
class MineruPdfCheckpoint:
    store: WorkspaceStore
    notebook_id: str
    source_id: str
    source_version: int

    def start(self, plan: str, total: int) -> None:
        with self.store.transaction(write=True) as conn:
            conn.execute(
                "DELETE FROM source_mineru_pdf_parts WHERE source_id = ? AND notebook_id = ? "
                "AND (source_version <> ? OR plan <> ?)",
                (self.source_id, self.notebook_id, self.source_version, plan),
            )
            self._put(conn, plan, total, 0, 0, None)

    def get(self, plan: str, first: int) -> tuple[int, bytes] | None:
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT last_page, segments_json FROM source_mineru_pdf_parts "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ? AND plan = ? "
                "AND first_page = ? AND segments_json IS NOT NULL",
                (self.source_id, self.notebook_id, self.source_version, plan, first),
            ).fetchone()
        return (row["last_page"], row["segments_json"]) if row else None

    def save(self, plan: str, total: int, first: int, last: int, data: bytes) -> None:
        with self.store.transaction(write=True) as conn:
            self._put(conn, plan, total, first, last, data)

    def _put(
        self,
        conn: sqlite3.Connection,
        plan: str,
        total: int,
        first: int,
        last: int,
        data: bytes | None,
    ) -> None:
        result = conn.execute(
            "INSERT OR REPLACE INTO source_mineru_pdf_parts "
            "(source_id, notebook_id, source_version, plan, total_pages, first_page, last_page, segments_json) "
            "SELECT id, notebook_id, version, ?, ?, ?, ?, ? FROM sources "
            "WHERE id = ? AND notebook_id = ? AND version = ? AND kind IN ('pdf', 'document', 'presentation')",
            (plan, total, first, last, data, self.source_id, self.notebook_id, self.source_version),
        )
        if result.rowcount != 1:
            raise WorkspaceError(409, "source_changed", "资料在分段索引期间已变更，请刷新后重试。")


class _PdfSliceSession:
    """Low-memory PDF inspection and slicing session backed by C++ pypdfium2 with pypdf fallback."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.file_size = path.stat().st_size
        self._pdfium_mod = None
        self._pdfium_doc = None
        self._pypdf_stream = None
        self._pypdf_reader: PdfReader | None = None
        self.total_pages = 0

    def __enter__(self) -> _PdfSliceSession:
        try:
            import pypdfium2 as pdfium

            self._pdfium_mod = pdfium
            doc = pdfium.PdfDocument(str(self.path))
            self._pdfium_doc = doc
            self.total_pages = len(doc)
            return self
        except Exception as exc:
            msg = str(exc).lower()
            if "password" in msg or "encrypt" in msg:
                raise WorkspaceError(422, "index_parse_failed", "暂不支持加密 PDF 的 MinerU 解析。") from None
            self._close_pdfium()

        stream = self.path.open("rb")
        try:
            reader = PdfReader(stream)
            if reader.is_encrypted:
                raise WorkspaceError(422, "index_parse_failed", "暂不支持加密 PDF 的 MinerU 解析。")
            self._pypdf_stream = stream
            self._pypdf_reader = reader
            self.total_pages = len(reader.pages)
            return self
        except WorkspaceError:
            stream.close()
            raise
        except Exception:
            stream.close()
            raise

    def _close_pdfium(self) -> None:
        if self._pdfium_doc is not None:
            try:
                self._pdfium_doc.close()
            except Exception:
                pass
            self._pdfium_doc = None

    def __exit__(self, *_exc: object) -> None:
        self._close_pdfium()
        if self._pypdf_stream is not None:
            try:
                self._pypdf_stream.close()
            except Exception:
                pass
            self._pypdf_stream = None
            self._pypdf_reader = None

    def chapter_starts(self) -> set[int]:
        if self._pdfium_doc is not None:
            try:
                starts: set[int] = set()
                for item in self._pdfium_doc.get_toc():
                    if getattr(item, "level", 0) != 0:
                        continue
                    idx = getattr(item, "page_index", None)
                    if idx is None and hasattr(item, "get_dest"):
                        dest = item.get_dest()
                        if dest is not None and hasattr(dest, "get_index"):
                            idx = dest.get_index()
                    if isinstance(idx, int) and 0 < idx < self.total_pages:
                        starts.add(idx + 1)
                return starts
            except Exception:
                return set()
        if self._pypdf_reader is not None:
            return _chapter_starts(self._pypdf_reader, self.total_pages)
        return set()

    def write_part(self, first: int, last: int, out_path: Path) -> None:
        if self._pdfium_doc is not None and self._pdfium_mod is not None:
            try:
                out_doc = self._pdfium_mod.PdfDocument.new()
                try:
                    out_doc.import_pages(self._pdfium_doc, pages=list(range(first - 1, last)))
                    out_doc.save(str(out_path))
                finally:
                    out_doc.close()
                return
            except Exception:
                # Fall back to pypdf if a quirky PDF fails PDFium import_pages.
                pass

        reader = self._ensure_pypdf_reader()
        _write_pdf_part(reader, first, last, out_path)

    def compress_single_page(self, page_no: int, out_path: Path, target_bytes: int) -> bool:
        """Render an oversized single PDF page to a bounded JPEG-backed single-page PDF."""
        if target_bytes < _SINGLE_PAGE_COMPRESS_MIN_BUDGET:
            return False
        if self._pdfium_doc is None:
            return False
        try:
            from PIL import Image

            page = self._pdfium_doc[page_no - 1]
            try:
                pts_w, pts_h = page.get_size()
                if pts_w <= 0 or pts_h <= 0:
                    return False
                for dpi, quality in ((150.0, 82), (120.0, 72), (96.0, 62), (72.0, 50)):
                    scale = min(dpi / 72.0, 2600.0 / max(pts_w, pts_h))
                    scale = max(scale, 0.25)
                    bitmap = page.render(scale=scale)
                    try:
                        img = bitmap.to_pil()
                    finally:
                        bitmap.close()
                    if img.mode != "RGB":
                        img = img.convert("RGB")
                    buf = io.BytesIO()
                    img.save(buf, format="PDF", resolution=dpi, quality=quality)
                    raw = buf.getvalue()
                    if len(raw) <= target_bytes:
                        out_path.write_bytes(raw)
                        return True
            finally:
                page.close()
        except Exception:
            return False
        return False

    def _ensure_pypdf_reader(self) -> PdfReader:
        if self._pypdf_reader is None:
            self._pypdf_stream = self.path.open("rb")
            self._pypdf_reader = PdfReader(self._pypdf_stream)
            if self._pypdf_reader.is_encrypted:
                raise WorkspaceError(422, "index_parse_failed", "暂不支持加密 PDF 的 MinerU 解析。")
        return self._pypdf_reader


def _chapter_starts(reader: PdfReader, total: int) -> set[int]:
    try:
        return {
            page + 1 for entry in reader.outline if not isinstance(entry, list)
            if (page := reader.get_destination_page_number(entry)) is not None and 0 < page < total
        }
    except (PdfReadError, ValueError, KeyError, TypeError, IndexError, RecursionError):
        # A broken optional outline must not prevent indexing the document pages.
        return set()


def _write_pdf_part(reader: PdfReader, first: int, last: int, path: Path) -> None:
    writer = PdfWriter()
    for page in range(first - 1, last):
        # Article links and annotations can pull in objects from other pages.
        writer.add_page(reader.pages[page], excluded_keys=("/B", "/Annots"))
    with path.open("wb") as out:
        writer.write(out)


def _remap_segments(result: ExtractionResult, first: int, last: int) -> list[ExtractedSegment]:
    segments: list[ExtractedSegment] = []
    for segment in result.segments:
        if isinstance(segment.locator, PdfLocator):
            original_page = first + segment.locator.page - 1
            if not first <= original_page <= last:
                raise WorkspaceError(502, "index_parse_failed", "MinerU 返回了超出分段范围的页码。")
            segment = replace(segment, locator=PdfLocator(kind="pdf", page=original_page))
        elif isinstance(segment.locator, ParsedLocator) and segment.locator.page is not None:
            original_page = first + segment.locator.page - 1
            if not first <= original_page <= last:
                raise WorkspaceError(502, "index_parse_failed", "MinerU 返回了超出分段范围的页码。")
            segment = replace(segment, locator=ParsedLocator(kind="parsed", page=original_page))
        segments.append(segment)
    return segments


def _estimate_initial_span(total: int, file_size: int) -> int:
    """Estimate a safe initial page span to minimize redundant large temp-file rewrites."""
    if file_size <= TARGET_PART_BYTES or total <= 1:
        return TARGET_PART_PAGES
    avg_bytes_per_page = file_size / float(total)
    if avg_bytes_per_page <= 0:
        return TARGET_PART_PAGES
    est = int((TARGET_PART_BYTES * 0.85) / avg_bytes_per_page)
    return max(1, min(TARGET_PART_PAGES, est))


def _is_retryable_part_error(exc: WorkspaceError) -> bool:
    return exc.status in (429, 502, 503, 504) or exc.code in (
        "index_timeout",
        "parser_unavailable",
        "index_parse_failed",
    )


def _parse_parts(
    session: _PdfSliceSession,
    *,
    endpoint: str,
    parse_file: Callable[[Path, str], ExtractionResult],
    checkpoint: MineruPdfCheckpoint | None,
    part_retries: int = 0,
    adaptive_halve: bool = False,
    retry_delay_seconds: float = 2.0,
) -> ExtractionResult:
    import time as _time

    total = session.total_pages
    chapters = session.chapter_starts()
    initial_span = _estimate_initial_span(total, session.file_size)
    plan = hashlib.sha256(
        f"v3|{endpoint}|{TARGET_PART_PAGES}|{TARGET_PART_BYTES}|{initial_span}".encode()
    ).hexdigest()
    if checkpoint:
        checkpoint.start(plan, total)
    segments: list[ExtractedSegment] = []
    first, count, text_size = 1, 0, 0
    with TemporaryDirectory(prefix="examnotebook-mineru-parts-") as temp:
        part = Path(temp) / "part.pdf"
        while first <= total:
            count += 1
            if count > MAX_PARTS:
                raise MineruPdfPartError(413, "index_budget_exceeded", f"PDF 超过 {MAX_PARTS} 段的索引上限。")
            saved = checkpoint.get(plan, first) if checkpoint else None
            if saved:
                last, data = saved
                current = _SEGMENTS.validate_json(data)
            else:
                last = min(total, first + initial_span - 1)
                if last < total and initial_span >= 30:
                    last = max(
                        (page - 1 for page in chapters if max(first, last - 30) <= page - 1 <= last),
                        default=last,
                    )
                try:
                    while True:
                        while True:
                            session.write_part(first, last, part)
                            if part.stat().st_size <= TARGET_PART_BYTES:
                                break
                            if first == last:
                                if session.compress_single_page(first, part, TARGET_PART_BYTES):
                                    break
                                raise WorkspaceError(413, "index_budget_exceeded", "单页超过上传体积预算，请先压缩原件。")
                            last = (first + last) // 2

                        last_exc: WorkspaceError | None = None
                        current = None
                        for attempt in range(max(0, part_retries) + 1):
                            try:
                                current = _remap_segments(
                                    parse_file(part, f"pages-{first}-{last}.pdf"), first, last
                                )
                                break
                            except WorkspaceError as exc:
                                last_exc = exc
                                if attempt < part_retries and _is_retryable_part_error(exc):
                                    if retry_delay_seconds > 0:
                                        _time.sleep(retry_delay_seconds * (attempt + 1))
                                    continue
                                break
                        if current is not None:
                            break
                        assert last_exc is not None
                        if (
                            adaptive_halve
                            and _is_retryable_part_error(last_exc)
                            and (last - first + 1) >= ADAPTIVE_MIN_SPAN_PAGES * 2
                        ):
                            last = (first + last) // 2
                            continue
                        raise last_exc
                    data = _SEGMENTS.dump_json(current)
                except WorkspaceError as exc:
                    raise MineruPdfPartError(
                        exc.status, exc.code, f"PDF 第 {first}–{last} 页处理失败。{exc.message}"
                    ) from None
            text_size += len(data)
            if text_size > MAX_BOOK_TEXT_BYTES:
                raise MineruPdfPartError(413, "index_budget_exceeded", "PDF 分段解析结果超出整本书的索引预算。")
            if checkpoint and not saved:
                checkpoint.save(plan, total, first, last, data)
            segments.extend(current)
            first = last + 1
    return ExtractionResult(segments=segments, segmented_pdf_pages=total)


def parse_cloud_pdf(
    path: Path,
    filename: str,
    *,
    endpoint: str,
    parse_file: Callable[[Path, str], ExtractionResult],
    checkpoint: MineruPdfCheckpoint | None,
    part_retries: int = 0,
    adaptive_halve: bool = False,
    retry_delay_seconds: float = 2.0,
) -> ExtractionResult:
    try:
        with _PdfSliceSession(path) as session:
            total = session.total_pages
            if total < 1:
                raise WorkspaceError(422, "index_parse_failed", "PDF 文档不包含有效页面。")
            if total > MAX_BOOK_PAGES:
                raise MineruPdfPartError(413, "index_budget_exceeded", f"PDF 超过 {MAX_BOOK_PAGES} 页的索引上限。")
            if total > MAX_WHOLE_PAGES or session.file_size > TARGET_PART_BYTES:
                return _parse_parts(
                    session,
                    endpoint=endpoint,
                    parse_file=parse_file,
                    checkpoint=checkpoint,
                    part_retries=part_retries,
                    adaptive_halve=adaptive_halve,
                    retry_delay_seconds=retry_delay_seconds,
                )
    except WorkspaceError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, IndexError, RecursionError, OSError):
        raise WorkspaceError(422, "index_parse_failed", "无法读取 PDF 页数或生成待解析的 PDF 分段。") from None
    return parse_file(path, filename)
