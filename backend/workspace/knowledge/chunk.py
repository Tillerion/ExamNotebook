"""Boundary-aware bounded chunking for PDF physical pages and physical text lines."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from ..common import WorkspaceError
from .contracts import (
    MAX_CHUNK_CHARS,
    ChunkDraft,
    DocxLocator,
    ExtractedSegment,
    ImageLocator,
    Locator,
    ParsedLocator,
    PdfLocator,
    SlideLocator,
    SpreadsheetLocator,
    TextLocator,
)

MAX_CHUNK_OVERLAP = 120
MAX_CHUNKS_PER_SOURCE = 1_200
MAX_OUTLINE_ITEMS = 2_000
SEMANTIC_MERGE_MIN_DOC_CHARS = 1_200

_ATX_HEADING_RE = re.compile(r"^#{1,6}\s+")
_HR_LINE_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")
_MAJOR_SECTION_RE = re.compile(
    r"^(?:#{1,6}\s+|\d+\.\d+(?:\.\d+)?\s+|第\s*[一二三四五六七八九十百0-9]+\s*(?:章节|部分|[章节讲篇])|[一二三四五六七八九十]+[、.]\s*|(?:chapter|section|part)\s+\d+)",
    re.IGNORECASE,
)
_EXERCISE_HEADER_RE = re.compile(
    r"^(?:思考题第|计算题|例题\s*\d*|习题\s*\d*|\*{0,2}题目\*{0,2}\s*[：:])"
)
_PROBLEM_OR_ANSWER_STUB_RE = re.compile(
    r"^(?:思考题第|计算题|例题\s*\d*|习题\s*\d*|\*{0,2}题目\*{0,2}\s*[：:]|\*{0,2}【?(?:标准解答|参考答案|解答|解析)】?\*{0,2})"
)


def _split_long_text(text: str, max_chars: int, overlap_chars: int) -> list[str]:
    """Split a long string into <=max_chars slices with <=overlap_chars overlap and full coverage."""
    if len(text) <= max_chars:
        stripped = text.strip()
        return [stripped] if stripped else []

    pieces: list[str] = []
    length = len(text)
    step = max_chars - overlap_chars
    start = 0
    while start < length:
        end = min(start + max_chars, length)
        window = text[start:end].strip()
        if window:
            pieces.append(window)
        if end >= length:
            break
        next_start = end - overlap_chars if overlap_chars > 0 else end
        if next_start <= start:
            next_start = start + step
        start = next_start
    return pieces


def _tail_line_overlap(
    lines: list[tuple[int, str]],
    max_overlap_chars: int,
    available_for_overlap: int,
) -> list[tuple[int, str]]:
    """Select trailing lines whose joined length fits both overlap and remaining chunk budget."""
    budget = min(max_overlap_chars, available_for_overlap)
    if budget <= 0 or not lines:
        return []
    selected: list[tuple[int, str]] = []
    used = 0
    for item in reversed(lines):
        item_len = len(item[1])
        addition = item_len if not selected else (item_len + 1)
        if used + addition > budget:
            break
        selected.append(item)
        used += addition
    selected.reverse()
    return selected


def _chunk_pdf_text(
    text: str,
    max_chars: int,
    overlap_chars: int,
) -> list[str]:
    """Split a single PDF page's text preferring paragraph and line boundaries."""
    stripped = text.strip()
    if not stripped:
        return []
    if len(stripped) <= max_chars:
        return [stripped]

    paragraphs = [p.strip() for p in stripped.split("\n\n") if p.strip()]
    out: list[str] = []
    para_buf: list[str] = []
    para_len = 0

    def flush_paras() -> None:
        nonlocal para_len
        if para_buf:
            out.append("\n\n".join(para_buf))
            para_buf.clear()
            para_len = 0

    for para in paragraphs:
        if len(para) <= max_chars:
            addition = len(para) if not para_buf else (len(para) + 2)
            if para_len + addition <= max_chars:
                para_buf.append(para)
                para_len += addition
            else:
                flush_paras()
                para_buf.append(para)
                para_len = len(para)
            continue

        flush_paras()
        # Paragraph exceeds max_chars: try splitting along line boundaries first.
        lines = [line.strip() for line in para.split("\n") if line.strip()]
        if len(lines) > 1:
            line_buf: list[str] = []
            line_len = 0
            for line in lines:
                if len(line) > max_chars:
                    if line_buf:
                        out.append("\n".join(line_buf))
                        line_buf.clear()
                        line_len = 0
                    out.extend(_split_long_text(line, max_chars, overlap_chars))
                    continue
                addition = len(line) if not line_buf else (len(line) + 1)
                if line_len + addition <= max_chars:
                    line_buf.append(line)
                    line_len += addition
                else:
                    flushed = line_buf[:]
                    out.append("\n".join(flushed))
                    # Carry trailing line overlap if it fits with the incoming line.
                    avail = max_chars - len(line) - 1
                    overlap_items = _tail_line_overlap(
                        [(i, txt) for i, txt in enumerate(flushed)],
                        overlap_chars,
                        avail,
                    )
                    line_buf = [txt for _, txt in overlap_items] + [line]
                    line_len = sum(len(x) for x in line_buf) + max(0, len(line_buf) - 1)
            if line_buf:
                out.append("\n".join(line_buf))
        else:
            out.extend(_split_long_text(para, max_chars, overlap_chars))

    flush_paras()
    return out


def _chunk_text_paragraph(
    lines: list[tuple[int, str]],
    max_chars: int,
    overlap_chars: int,
) -> list[tuple[TextLocator, str]]:
    """Chunk a contiguous sequence of physical lines, preserving exact line_start..line_end."""
    out: list[tuple[TextLocator, str]] = []
    buf: list[tuple[int, str]] = []
    buf_len = 0

    def flush_buf() -> list[tuple[int, str]]:
        nonlocal buf_len
        if not buf:
            return []
        flushed = buf[:]
        locator = TextLocator(
            kind="text",
            line_start=flushed[0][0],
            line_end=flushed[-1][0],
        )
        out.append((locator, "\n".join(text for _, text in flushed)))
        buf.clear()
        buf_len = 0
        return flushed

    for line_no, line_text in lines:
        if len(line_text) > max_chars:
            flush_buf()
            for piece in _split_long_text(line_text, max_chars, overlap_chars):
                out.append(
                    (TextLocator(kind="text", line_start=line_no, line_end=line_no), piece)
                )
            continue

        addition = len(line_text) if not buf else (len(line_text) + 1)
        if buf_len + addition <= max_chars:
            buf.append((line_no, line_text))
            buf_len += addition
            continue

        flushed = flush_buf()
        avail = max_chars - len(line_text) - 1
        overlap_lines = _tail_line_overlap(flushed, overlap_chars, avail)
        # Ensure strict forward progress: never overlap all lines if doing so stalls.
        if len(overlap_lines) == len(flushed) and flushed:
            overlap_lines = overlap_lines[1:]
        buf.extend(overlap_lines)
        buf.append((line_no, line_text))
        buf_len = sum(len(t) for _, t in buf) + max(0, len(buf) - 1)

    flush_buf()
    return out


def chunk_segments(
    segments: Sequence[ExtractedSegment],
    *,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
    max_overlap_chars: int = MAX_CHUNK_OVERLAP,
    max_chunks: int = MAX_CHUNKS_PER_SOURCE,
) -> list[ChunkDraft]:
    """Convert extracted segments into ordered <=800-char ChunkDrafts with accurate locators."""
    if max_chunk_chars < 1:
        raise WorkspaceError(422, "invalid_input", "单块字符上限必须为正整数。")
    if not 0 <= max_overlap_chars < max_chunk_chars:
        raise WorkspaceError(422, "invalid_input", "块重叠字符数设置无效。")
    if max_chunks < 1:
        raise WorkspaceError(422, "invalid_input", "分块总数上限必须为正整数。")

    drafts: list[ChunkDraft] = []

    def emit(locator: Locator, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        if len(drafts) >= max_chunks:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"资料分块数量超出上限（最多 {max_chunks} 块）。",
            )
        drafts.append(
            ChunkDraft(
                ordinal=len(drafts) + 1,
                locator=locator,
                text=cleaned,
            )
        )

    pending_lines: list[tuple[int, str]] = []

    def flush_pending_text() -> None:
        if not pending_lines:
            return
        # Group into contiguous physical paragraphs (breaking on blank lines or new Markdown headings).
        paragraphs: list[list[tuple[int, str]]] = []
        current: list[tuple[int, str]] = []
        for line_no, line_text in pending_lines:
            if not current:
                current.append((line_no, line_text))
                continue
            prev_line_no = current[-1][0]
            starts_heading = bool(_ATX_HEADING_RE.match(line_text))
            if line_no != prev_line_no + 1 or starts_heading:
                paragraphs.append(current)
                current = [(line_no, line_text)]
            else:
                current.append((line_no, line_text))
        if current:
            paragraphs.append(current)

        # Drop standalone horizontal-rule paragraphs ('---', '***', '___').
        paragraphs = [
            para
            for para in paragraphs
            if not (len(para) == 1 and _HR_LINE_RE.fullmatch(para[0][1].strip()))
        ]
        if not paragraphs:
            pending_lines.clear()
            return

        total_doc_chars = sum(
            sum(len(text) for _, text in para) for para in paragraphs
        )
        should_semantic_merge = total_doc_chars >= SEMANTIC_MERGE_MIN_DOC_CHARS

        # Merge short consecutive paragraphs within the same section (keeping
        # problem headers, problem statements, and their standard answers cohesive
        # without crossing major chapter/section headings or ATX headers).
        merged_blocks: list[list[tuple[int, str]]] = []
        for para in paragraphs:
            first_line = para[0][1].strip()
            para_chars = sum(len(t) for _, t in para) + max(0, len(para) - 1)
            if not merged_blocks:
                merged_blocks.append(list(para))
                continue

            prev_block = merged_blocks[-1]
            prev_first = prev_block[0][1].strip()
            prev_last = prev_block[-1][1].strip()
            prev_chars = sum(len(t) for _, t in prev_block) + max(0, len(prev_block) - 1)
            combined_chars = prev_chars + 2 + para_chars

            starts_atx = bool(_ATX_HEADING_RE.match(first_line))
            starts_major = is_section_heading(first_line)
            starts_new_exercise = bool(_EXERCISE_HEADER_RE.match(first_line))
            prev_is_atx = bool(_ATX_HEADING_RE.match(prev_first))
            prev_is_stub = bool(_PROBLEM_OR_ANSWER_STUB_RE.match(prev_first)) and prev_chars <= 220
            prev_ends_answer_label = bool(
                re.fullmatch(r"\*{0,2}【?(?:标准解答|参考答案|解答|解析)】?\*{0,2}", prev_last)
            )
            prev_is_exercise_num = bool(
                re.match(r"^(?:思考题第|计算题|例题\s*\d*|习题\s*\d*)", prev_first)
            ) and prev_chars <= 60

            allow_merge = False
            if combined_chars <= max_chunk_chars and not starts_atx and not prev_is_atx:
                if prev_is_exercise_num or prev_ends_answer_label:
                    allow_merge = not starts_major
                elif prev_is_stub and not starts_major and not starts_new_exercise:
                    allow_merge = True
                elif (
                    should_semantic_merge
                    and not starts_major
                    and not starts_new_exercise
                ):
                    allow_merge = True

            if allow_merge:
                prev_block.extend(para)
            else:
                merged_blocks.append(list(para))

        for block in merged_blocks:
            for locator, chunk_text in _chunk_text_paragraph(
                block, max_chunk_chars, max_overlap_chars
            ):
                emit(locator, chunk_text)
        pending_lines.clear()

    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue

        locator = segment.locator
        if isinstance(
            locator, (PdfLocator, SlideLocator, DocxLocator, ImageLocator, SpreadsheetLocator, ParsedLocator)
        ):
            flush_pending_text()
            # PDF pages, PPTX slide objects, DOCX blocks, images, and spreadsheets never merge across locators.
            for piece in _chunk_pdf_text(text, max_chunk_chars, max_overlap_chars):
                emit(locator, piece)
            continue

        # TextLocator handling
        if locator.line_start == locator.line_end:
            pending_lines.append((locator.line_start, text))
            continue

        # Multi-line TextLocator passed directly by a caller.
        split_lines = text.split("\n")
        expected_span = locator.line_end - locator.line_start + 1
        if len(split_lines) == expected_span:
            for offset, raw_part in enumerate(split_lines):
                part = raw_part.strip()
                if part:
                    pending_lines.append((locator.line_start + offset, part))
            continue

        # Fallback when text lines do not align 1:1 with locator span: preserve declared span.
        flush_pending_text()
        for piece in _chunk_pdf_text(text, max_chunk_chars, max_overlap_chars):
            emit(locator, piece)

    flush_pending_text()
    return drafts


def is_section_heading(line: str) -> bool:
    if not _MAJOR_SECTION_RE.match(line):
        return False
    if re.match(r"^\d+\.", line):
        tail = line.split(maxsplit=1)[-1]
        return len(line) <= 64 and not re.search(
            r"[。！？；，=]|^(?:\d|[+\-×÷%]|(?:kg|cm|mm|km|米|元|秒|倍|万元)(?:\s|$))", tail, re.I
        )
    return not re.match(r"^第\s*[\d一二三四五六七八九十百]+\s*[章节讲](?:中|的|所|里|将|是|介绍)", line)


def _infer_heading_level(raw_line: str) -> int:
    stripped = raw_line.strip()
    if stripped.startswith("第"):
        stripped = re.sub(r"\s+", "", stripped)
    atx = re.match(r"^(#{1,6})\s+", stripped)
    if atx:
        return min(4, len(atx.group(1)))
    if re.match(r"^(?:第[一二三四五六七八九十百0-9]+[章篇部分]|chapter\s+\d+|part\s+\d+)", stripped, re.IGNORECASE):
        return 1
    if re.match(r"^(?:第[一二三四五六七八九十百0-9]+[节讲]|section\s+\d+|[一二三四五六七八九十]+[、.]|\d+\.\d+\s+)", stripped, re.IGNORECASE):
        return 2
    if re.match(r"^\d+\.\d+\.\d+\s+", stripped):
        return 3
    return 2


def _populate_outline_spans_and_summaries(
    raw_items: list[dict[str, object]],
    drafts: Sequence[ChunkDraft],
) -> list[dict[str, object]]:
    if not raw_items or not drafts:
        return raw_items
    last_ordinal = drafts[-1].ordinal
    by_ordinal = {d.ordinal: d for d in drafts}
    total = len(raw_items)
    for idx, item in enumerate(raw_items):
        start_ord = int(item["chunk_start"])  # type: ignore[arg-type]
        cur_level = int(item.get("level") or 1)  # type: ignore[arg-type]
        end_ord = last_ordinal
        for next_idx in range(idx + 1, total):
            next_level = int(raw_items[next_idx].get("level") or 1)  # type: ignore[arg-type]
            if next_level <= cur_level:
                next_start = int(raw_items[next_idx]["chunk_start"])  # type: ignore[arg-type]
                end_ord = max(start_ord, next_start - 1)
                break
        item["chunk_end"] = max(start_ord, end_ord)
        if "page_start" in item and isinstance(item["page_start"], int):
            end_draft = by_ordinal.get(int(item["chunk_end"]))  # type: ignore[arg-type]
            end_page = getattr(end_draft.locator, "page", None) if end_draft is not None else None
            if isinstance(end_page, int) and end_page >= int(item["page_start"]):  # type: ignore[arg-type]
                item["page_end"] = end_page

        span_chunks = [
            by_ordinal[o]
            for o in range(start_ord, int(item["chunk_end"]) + 1)  # type: ignore[arg-type]
            if o in by_ordinal
        ]
        item["char_count"] = sum(len(c.text) for c in span_chunks)
        first_body = ""
        title_str = str(item.get("title") or "")
        for sc in span_chunks[:3]:
            for body_line in sc.text.splitlines():
                stripped = body_line.strip()
                if stripped and stripped != title_str and not stripped.startswith("#"):
                    first_body = stripped
                    break
            if first_body:
                break
        item["summary"] = first_body[:140]
    return raw_items


def _resolve_pdf_bookmark_page_index(item: object, doc: object) -> int | None:
    try:
        dest = item.get_dest()  # type: ignore[attr-defined]
        if dest is not None and hasattr(dest, "get_index"):
            idx = dest.get_index()
            if isinstance(idx, int) and idx >= 0:
                return idx
    except Exception:
        pass
    try:
        import pypdfium2.raw as pdfium_c

        action = pdfium_c.FPDFBookmark_GetAction(item)  # type: ignore[arg-type]
        if action:
            act_dest = pdfium_c.FPDFAction_GetDest(doc, action)  # type: ignore[arg-type]
            if act_dest:
                idx = pdfium_c.FPDFDest_GetDestPageIndex(doc, act_dest)
                if isinstance(idx, int) and idx >= 0:
                    return idx
    except Exception:
        pass
    return None


_NUMERIC_BOOKMARK_RE = re.compile(
    r"^(?:p\.?\s*)?\d{1,5}(?:\s*[-–—]\s*\d{1,5})?$|^[ivxlcdm]+$|^第?\s*\d{1,4}\s*页$",
    re.IGNORECASE,
)
_TOC_MARKER_RE = re.compile(r"(?:目\s*录|contents|table\s+of\s+contents)", re.IGNORECASE)
_TOC_TOP_CHAPTER_RE = re.compile(
    r"^(第\s*[0-9一二三四五六七八九十百]+\s*[章节讲篇单元]\s*[^\n]{0,80}|chapter\s+\d+\b[^\n]{0,80}|附录\s*[A-Z0-9一二三]?\s*[^\n]{0,60})",
    re.IGNORECASE,
)
_TOC_SUBSECTION_RE = re.compile(
    r"^(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?\s+[^\n]{2,80})",
)
_TOC_TRAILING_PAGE_RE = re.compile(r"[\s.·…•—\-]{1,}\s*(\d{1,4})\s*$")


def _is_bare_numeric_bookmark(title: str) -> bool:
    t = re.sub(r"\s+", " ", (title or "")).strip()
    if not t:
        return True
    return bool(_NUMERIC_BOOKMARK_RE.match(t))


def extract_toc_page_outline(
    drafts: Sequence[ChunkDraft],
    *,
    max_items: int = MAX_OUTLINE_ITEMS,
) -> list[dict[str, object]]:
    """Recover structured chapter/section outline from printed TOC pages in early PDF chunks."""
    if not drafts:
        return []

    page_entries: list[tuple[int, ChunkDraft]] = []
    seen_pages: set[int] = set()
    for draft in drafts:
        page_val = getattr(draft.locator, "page", None)
        if isinstance(page_val, int) and page_val >= 1 and page_val not in seen_pages:
            seen_pages.add(page_val)
            page_entries.append((page_val, draft))
    page_entries.sort(key=lambda pair: pair[0])

    def _draft_for_page(page_no: int) -> ChunkDraft:
        for p, d in page_entries:
            if p >= page_no:
                return d
        return page_entries[-1][1] if page_entries else drafts[-1]

    early_drafts = list(drafts[: min(len(drafts), 36)])
    toc_entries: list[tuple[int, str, int | None]] = []  # (level, title, printed_page)
    seen_keys: set[str] = set()
    toc_pages_seen = False
    max_toc_draft_page = 0

    for d in early_drafts:
        text = d.text or ""
        p_val = getattr(d.locator, "page", None)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
        has_marker = any(_TOC_MARKER_RE.fullmatch(line) for line in lines[:4])
        numbered = [line for line in lines if len(line) <= 120 and _TOC_TRAILING_PAGE_RE.search(line)
                    and (_TOC_TOP_CHAPTER_RE.match(line) or _TOC_SUBSECTION_RE.match(line))]
        dotted = sum(bool(re.search(r"(?:[.·•]{3,}|…{2,})\s*\d{1,4}$", line)) for line in numbered)
        dense = len(numbered) * 2 >= len(lines) and sum(map(len, numbered)) * 2 >= len(text.strip()) - 12
        is_toc_chunk = has_marker or (dense and (
            dotted >= (1 if toc_pages_seen else 3) or len(numbered) >= (2 if toc_pages_seen else 4)
        ))
        if not is_toc_chunk:
            if toc_pages_seen and toc_entries:
                break
            continue
        toc_pages_seen = True
        if isinstance(p_val, int):
            max_toc_draft_page = max(max_toc_draft_page, p_val)

        for ln in lines:
            if not has_marker and ln not in numbered:
                continue
            if len(ln) > 120 or _TOC_MARKER_RE.fullmatch(ln):
                continue
            m_page = _TOC_TRAILING_PAGE_RE.search(ln)
            printed_page = int(m_page.group(1)) if m_page else None
            body = ln[: m_page.start()].strip(" .·…•—-") if m_page else ln
            if not body or len(body) < 3 or _is_bare_numeric_bookmark(body):
                continue
            level: int | None = None
            if _TOC_TOP_CHAPTER_RE.match(body):
                level = 1
            elif _TOC_SUBSECTION_RE.match(body):
                level = 3 if re.match(r"^\d+\.\d+\.\d+", body) else 2
            if level is None:
                continue
            norm_key = re.sub(r"\s+", "", body).lower()
            if norm_key in seen_keys:
                continue
            seen_keys.add(norm_key)
            toc_entries.append((level, body[:120], printed_page))
            if len(toc_entries) >= max_items:
                break
        if len(toc_entries) >= max_items:
            break

    top_count = sum(1 for lvl, _, _ in toc_entries if lvl == 1)
    if len(toc_entries) < 3 or (top_count == 0 and len(toc_entries) < 5):
        return []

    # Estimate printed-page -> physical-PDF-page offset from the first chapter heading appearing after TOC
    page_offset = max_toc_draft_page
    first_chap = next(((t, pp) for lvl, t, pp in toc_entries if lvl == 1 and pp is not None), None)
    if first_chap is not None:
        chap_prefix = re.sub(r"\s+", "", first_chap[0])[:10].lower()
        for d in drafts:
            p_val = getattr(d.locator, "page", None)
            if isinstance(p_val, int) and p_val <= max_toc_draft_page:
                continue
            flat_head = re.sub(r"\s+", "", (d.text or "")[:360]).lower()
            if chap_prefix and chap_prefix in flat_head and isinstance(p_val, int):
                page_offset = max(0, p_val - first_chap[1])
                break

    max_phys_page = page_entries[-1][0] if page_entries else len(drafts)
    raw_items: list[dict[str, object]] = []
    for idx, (level, title, printed_page) in enumerate(toc_entries):
        if printed_page is not None and page_entries:
            est_page = max(1, min(max_phys_page, printed_page + page_offset))
            target_draft = _draft_for_page(est_page)
        else:
            approx_idx = min(len(drafts) - 1, int(round(idx * len(drafts) / max(1, len(toc_entries)))))
            target_draft = drafts[approx_idx]
            est_page = getattr(target_draft.locator, "page", None) or 1
        raw_items.append(
            {
                "node_id": f"N{len(raw_items) + 1}",
                "level": level,
                "title": title,
                "ordinal": target_draft.ordinal,
                "chunk_start": target_draft.ordinal,
                "chunk_end": target_draft.ordinal,
                "page_start": int(est_page),
                "locator": target_draft.locator.model_dump(mode="json"),
            }
        )

    _populate_outline_spans_and_summaries(raw_items, drafts)
    return raw_items


def extract_pdf_native_outline(
    pdf_path: Path,
    drafts: Sequence[ChunkDraft],
    *,
    filename: str = "",
    max_items: int = MAX_OUTLINE_ITEMS,
) -> tuple[list[dict[str, object]], str]:
    """Extract hierarchical native PDF bookmark TOC via pypdfium2, recovering from TOC pages when bookmarks are numeric/missing."""
    if not drafts:
        return [], "heuristic"

    # Build ordered page -> first chunk lookup for physical 1-based page resolution
    page_entries: list[tuple[int, ChunkDraft]] = []
    seen_pages: set[int] = set()
    for draft in drafts:
        page_val = getattr(draft.locator, "page", None)
        if isinstance(page_val, int) and page_val >= 1 and page_val not in seen_pages:
            seen_pages.add(page_val)
            page_entries.append((page_val, draft))
    page_entries.sort(key=lambda pair: pair[0])

    def _draft_for_page(page_no: int) -> ChunkDraft:
        for p, d in page_entries:
            if p >= page_no:
                return d
        return page_entries[-1][1] if page_entries else drafts[-1]

    raw_items: list[dict[str, object]] = []
    if page_entries and pdf_path.is_file():
        doc = None
        try:
            import pypdfium2 as pdfium

            doc = pdfium.PdfDocument(str(pdf_path))
            for item in doc.get_toc(max_depth=6):
                if len(raw_items) >= max_items:
                    break
                try:
                    raw_title = item.get_title()
                except Exception:
                    continue
                clean_title = re.sub(r"\s+", " ", raw_title or "").strip()
                if not clean_title:
                    continue
                page_idx = _resolve_pdf_bookmark_page_index(item, doc)
                if page_idx is None:
                    continue
                page_no = page_idx + 1
                target_draft = _draft_for_page(page_no)
                level = max(1, min(6, int(getattr(item, "level", 0)) + 1))
                raw_items.append(
                    {
                        "node_id": f"N{len(raw_items) + 1}",
                        "level": level,
                        "title": clean_title[:120],
                        "ordinal": target_draft.ordinal,
                        "chunk_start": target_draft.ordinal,
                        "chunk_end": target_draft.ordinal,
                        "page_start": page_no,
                        "locator": target_draft.locator.model_dump(mode="json"),
                    }
                )
        except Exception:
            raw_items = []
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass

    # Detect useless numeric-only PDF bookmarks (e.g. "1", "2", ..., "245" in scanned/printed textbooks)
    numeric_only_count = sum(
        1 for item in raw_items if _is_bare_numeric_bookmark(str(item.get("title") or ""))
    )
    bookmarks_are_usable = bool(raw_items) and (numeric_only_count / len(raw_items) <= 0.6)

    if bookmarks_are_usable:
        _populate_outline_spans_and_summaries(raw_items, drafts)
        return raw_items, "pdf_bookmark"

    toc_page_items = extract_toc_page_outline(drafts, max_items=max_items)
    if toc_page_items:
        return toc_page_items, "toc_page"

    fallback = extract_source_outline(
        drafts, filename=filename, source_kind="pdf", max_items=max_items
    )
    toc_src = "fallback_root" if fallback and fallback[0].get("is_fallback_root") else "heuristic"
    return fallback, toc_src


def extract_source_outline(
    drafts: Sequence[ChunkDraft],
    *,
    filename: str = "",
    source_kind: str = "",
    max_items: int = MAX_OUTLINE_ITEMS,
) -> list[dict[str, object]]:
    """Extract a hierarchical PageIndex-ready outline tree with chunk ranges and summaries.

    Preserves legacy ``title``, ``ordinal``, ``locator`` keys for backward compatibility
    while enriching each node with ``node_id``, ``level``, ``chunk_start``, ``chunk_end``,
    ``char_count``, and ``summary``. Supports unlimited deep outlines up to ``max_items``
    and generates a root fallback node for short untitled text/markdown sources.
    """
    if not drafts:
        return []
    raw_items: list[dict[str, object]] = []
    seen_titles: set[tuple[str, int]] = set()
    seen_slides: set[int] = set()
    has_parent = False
    for draft in drafts:
        if len(raw_items) >= max_items:
            break
        matched_in_draft = False
        for raw_line in draft.text.splitlines():
            line = raw_line.strip()
            if not line or len(line) > 120:
                continue
            if is_section_heading(line):
                clean_title = re.sub(r"^#{1,6}\s+", "", line).strip()
                key = (clean_title, draft.ordinal)
                if clean_title and key not in seen_titles:
                    seen_titles.add(key)
                    matched_in_draft = True
                    level = _infer_heading_level(line)
                    if re.match(r"^第\s*[\d一二三四五六七八九十百]+\s*讲", clean_title):
                        level = 2 if has_parent else 1
                    elif level == 1:
                        has_parent = True
                    node: dict[str, object] = {
                        "node_id": f"N{len(raw_items) + 1}",
                        "level": level,
                        "title": clean_title[:120],
                        "ordinal": draft.ordinal,
                        "chunk_start": draft.ordinal,
                        "chunk_end": draft.ordinal,
                        "locator": draft.locator.model_dump(mode="json"),
                    }
                    page_val = getattr(draft.locator, "page", None)
                    if isinstance(page_val, int):
                        node["page_start"] = page_val
                    raw_items.append(node)
                    if len(raw_items) >= max_items:
                        break
        # Ensure PPTX slides without '#' prefixes still expose slide-level outline titles
        if not matched_in_draft and isinstance(draft.locator, SlideLocator):
            slide_no = draft.locator.slide
            if slide_no not in seen_slides:
                seen_slides.add(slide_no)
                first_line = next(
                    (ln.strip() for ln in draft.text.splitlines() if ln.strip()),
                    "",
                )
                first_line = re.sub(r"^\[(?:第\d+页|幻灯片\s*\d+)\]\s*", "", first_line).strip()
                slide_title = (
                    f"第 {slide_no} 页：{first_line[:72]}"
                    if first_line
                    else f"第 {slide_no} 页"
                )
                raw_items.append(
                    {
                        "node_id": f"N{len(raw_items) + 1}",
                        "level": 3,
                        "title": slide_title[:120],
                        "ordinal": draft.ordinal,
                        "chunk_start": draft.ordinal,
                        "chunk_end": draft.ordinal,
                        "locator": draft.locator.model_dump(mode="json"),
                    }
                )

    if not raw_items:
        # Short untitled .md / .txt or headingless source root fallback
        stem = Path(filename).stem.strip() if filename else ""
        first_line = next(
            (ln.strip() for ln in drafts[0].text.splitlines() if ln.strip()),
            "",
        )
        root_title = stem[:80] if stem else (first_line[:60] or "文档内容")
        raw_items.append(
            {
                "node_id": "N1",
                "level": 1,
                "title": root_title,
                "ordinal": drafts[0].ordinal,
                "chunk_start": drafts[0].ordinal,
                "chunk_end": drafts[-1].ordinal,
                "is_fallback_root": True,
                "locator": drafts[0].locator.model_dump(mode="json"),
            }
        )

        # Never turn a missing physical page into a citation to the following page.
        pages: dict[int, ChunkDraft] = {}
        for draft in drafts:
            page = getattr(draft.locator, "page", None)
            if isinstance(page, int) and draft.text.strip():
                pages.setdefault(page, draft)
        if pages:
            raw_items[0]["missing_pages"] = [n for n in range(1, min(max(pages), 10000) + 1) if n not in pages]
            for page, draft in pages.items():
                if len(raw_items) >= max_items:
                    break
                raw_items.append({
                    "node_id": f"N{len(raw_items)+1}", "level": 3, "is_page_hint": True,
                    "title": draft.text.strip().splitlines()[0][:64], "page_start": page,
                    "ordinal": draft.ordinal, "chunk_start": draft.ordinal, "chunk_end": draft.ordinal,
                    "locator": draft.locator.model_dump(mode="json"),
                })

    return _populate_outline_spans_and_summaries(raw_items, drafts)
