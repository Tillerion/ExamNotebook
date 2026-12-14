"""V2-4 five-layer multi-source retrieval and lightweight second-hop planner engine."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Sequence

from .contracts import (
    CitationSnapshot,
    DIRECT_READ_MAX_CHARS,
    Locator,
    MAX_CHUNK_CHARS,
    MAX_EVIDENCE_CHARS,
    PdfLocator,
    ProviderEvidence,
    RankedChunk,
    RESPONSES_MAX_EVIDENCE_CHARS,
    RESPONSES_TOP_K,
    RetrievalMode,
    SlideLocator,
    SpreadsheetLocator,
    StoredChunk,
    TextLocator,
    TOP_K,
    V4_MAX_EVIDENCE_ITEMS,
)
from .retrieval import (
    DEFAULT_MIN_SCORE,
    DEFAULT_SEMANTIC_MIN_SCORE,
    DEFAULT_SEMANTIC_SPIKE_MIN_GAP,
    DEFAULT_SEMANTIC_SPIKE_MIN_SCORE,
    RRF_K,
    extract_char_ngrams,
    is_overview_query,
    normalize_for_matching,
    retrieve,
    _partition_source_chunks,
)
from .retrievers.pageindex import (
    PageIndexNode,
    _score_nodes_deterministic,
    build_outline_tree_nodes,
)


SMALL_SOURCE_THRESHOLD_CHARS = 3_000
_WHOLE_COURSE_DIRECT_CUE_RE = re.compile(
    r"(?:考纲|大纲|重点|考点|范围|不考|复习|梳理|总结|概括|概览|总览|目录|全部|所有|整门课|"
    r"题型|分值|配分|跨章|期末|结合所有|讲了什么|学什么)"
)
SMALL_DIRECT_READ_MAX_CHARS = 12_000
SMALL_DIRECT_READ_MAX_SOURCES = 3
MAX_MANIFEST_PROMPT_CHARS = 4_200
MAX_SECOND_HOP_QUERIES = 4

_DOC_REVIEW_OR_SYNTH_CUE_RE = re.compile(
    r"(?:考纲|大纲|重点|考点|范围|复习|梳理|总结|概括|概览|目录|章节|讲了什么|学什么|"
    r"教材|课本|课件|ppt|幻灯片|讲义|对比|对照|比较|分别|对应|哪些|所有|全部|结合|这份|这些|资料|文件)"
)
_CHAPTER_CN_RE = re.compile(r"第\s*([一二三四五六七八九十两0-9]{1,3})\s*[章讲节回课篇]")
_CHAPTER_EN_RE = re.compile(r"\b(?:ch(?:apter)?|lec(?:ture)?|chap|part|unit)[\s._-]*0*([0-9]{1,2})\b", re.IGNORECASE)
_SECTION_NUM_RE = re.compile(r"(?<![0-9.])([1-9][0-9]?(?:\.[0-9]{1,2}){1,3})(?![0-9.])")
_SECTION_RANGE_RE = re.compile(
    r"(?<![0-9.])([1-9][0-9]?(?:\.[0-9]{1,2}){0,2})\.([0-9]{1,2})\s*[-–—~～至到]\s*(?:\1\.)?([0-9]{1,2})(?![0-9.])"
)
_PPT_NAME_NUM_RE = re.compile(r"(?:^|[^0-9])0*([0-9]{1,2})(?:[^0-9]|$)")
_TECH_TOKEN_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_+-]{1,18}\b|[0-9]+NF\b|B\+树", re.IGNORECASE)
_CJK_PHRASE_SPLIT_RE = re.compile(r"[\n\r,，。；;：:、/|·（）()【】\[\]《》“”\"'!?？！\t]+")

_CN_DIGIT_MAP: dict[str, int] = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

_GENERIC_HOP2_STOPWORDS = frozenset(
    {
        "重点",
        "考点",
        "考纲",
        "大纲",
        "要求",
        "掌握",
        "熟悉",
        "了解",
        "理解",
        "结合",
        "教材",
        "课件",
        "资料",
        "文件",
        "内容",
        "模块",
        "部分",
        "主要",
        "核心",
        "本次",
        "期末",
        "复习",
        "整理",
        "梳理",
        "例题",
        "题目",
        "区别",
        "关系",
        "概念",
        "方法",
        "原理",
        "什么",
        "哪些",
        "如何",
        "怎么",
        "为什么",
        "以及",
        "或者",
        "对应",
    }
)


@dataclass(frozen=True, slots=True)
class EvidenceBudget:
    tier: str
    max_items: int
    max_chars: int
    small_source_threshold_chars: int
    pin_budget_chars: int
    max_source_share: float


@dataclass(frozen=True, slots=True)
class SourceManifestItem:
    source_id: str
    filename: str
    kind: str
    byte_size: int
    chunk_count: int
    total_chars: int
    page_or_slide_count: int
    outline_node_count: int
    toc_source: str
    is_small_source: bool
    is_user_pinned: bool
    outline_preview: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RetrievalV2Result:
    ranked: list[RankedChunk]
    evidence: list[ProviderEvidence]
    citations_by_id: dict[str, CitationSnapshot]
    retrieval_mode: RetrievalMode
    retrieval_trace: dict[str, Any]
    source_manifest_text: str
    manifest_items: list[SourceManifestItem]
    second_hop_queries: list[str] = field(default_factory=list)


def _check_cancel(check_cancelled: Callable[[], None] | None) -> None:
    if check_cancelled is not None:
        check_cancelled()


def resolve_evidence_budget(
    context_tier: str | None = "balanced",
    *,
    is_live: bool = True,
    source_count: int = 1,
) -> EvidenceBudget:
    """Resolve evidence count & character budget dynamically from ContextTier."""
    tier = (context_tier or "balanced").strip().lower()
    if tier == "extreme":
        max_items, max_chars, small_thr, pin_budget = (
            V4_MAX_EVIDENCE_ITEMS,
            72_000,
            4_000,
            16_000,
        )
    elif tier == "aggressive":
        max_items, max_chars, small_thr, pin_budget = 28, 42_000, 3_500, 12_000
    else:
        tier = "balanced"
        max_items, max_chars, small_thr, pin_budget = RESPONSES_TOP_K, RESPONSES_MAX_EVIDENCE_CHARS, 3_000, 8_000

    if not is_live:
        max_items = min(max_items, TOP_K)
        max_chars = min(max_chars, MAX_EVIDENCE_CHARS)
        small_thr = min(small_thr, 1_500)
        pin_budget = min(pin_budget, 2_200)

    if source_count >= 3:
        share = 0.50
    elif source_count == 2:
        share = 0.65
    else:
        share = 1.0

    return EvidenceBudget(
        tier=tier,
        max_items=max_items,
        max_chars=max_chars,
        small_source_threshold_chars=small_thr,
        pin_budget_chars=pin_budget,
        max_source_share=share,
    )


def format_locator_label(locator: Locator) -> str:
    """Format a compact Chinese human-readable locator label."""
    if isinstance(locator, PdfLocator):
        return f"第{locator.page}页"
    if isinstance(locator, SlideLocator):
        return f"第{locator.slide}页PPT"
    if isinstance(locator, TextLocator):
        if locator.line_start == locator.line_end:
            return f"第{locator.line_start}行"
        return f"第{locator.line_start}-{locator.line_end}行"
    if isinstance(locator, SpreadsheetLocator):
        return f"表:{locator.sheet} R{locator.row_start}-{locator.row_end}"
    return "片段"


def format_v4_evidence_text(
    filename: str,
    locator: Locator,
    text: str,
    *,
    pinned: bool = False,
    section_hint: str = "",
    anchor_excerpt: str | None = None,
    anchor_offset: int = 0,
) -> str:
    """Attach explicit real filename and locator headers for V4 multi-source answers."""
    loc_label = format_locator_label(locator)
    if anchor_excerpt and anchor_excerpt != text:
        loc_label = f"合并片段，定位于{loc_label}"
        # Keep the full original order, even when several pages contain identical rows.
        if text.startswith(anchor_excerpt, anchor_offset):
            after = anchor_offset + len(anchor_excerpt)
            text = (text[:anchor_offset] + "【定位摘录】\n" + anchor_excerpt
                    + "\n【定位摘录结束】" + text[after:])
    tags: list[str] = [filename, loc_label]
    if section_hint:
        tags.append(section_hint[:40])
    if pinned:
        tags.append("直读保底")
    header = f"[来源：{' · '.join(tags)}]"
    return f"{header}\n{text}"


def _parse_cn_or_arabic_int(raw: str) -> int | None:
    s = raw.strip()
    if not s:
        return None
    if s.isdigit():
        val = int(s)
        return val if 0 < val <= 99 else None
    if s == "十":
        return 10
    if s.startswith("十"):
        tail = _CN_DIGIT_MAP.get(s[1:])
        return 10 + tail if tail is not None else None
    if s.endswith("十"):
        head = _CN_DIGIT_MAP.get(s[:-1])
        return head * 10 if head is not None else None
    if "十" in s:
        left, right = s.split("十", 1)
        h = _CN_DIGIT_MAP.get(left)
        t = _CN_DIGIT_MAP.get(right)
        if h is not None and t is not None:
            return h * 10 + t
    if len(s) == 1:
        return _CN_DIGIT_MAP.get(s)
    return None


def _extract_chapter_numbers(text: str) -> set[int]:
    nums: set[int] = set()
    for match in _CHAPTER_CN_RE.finditer(text):
        num = _parse_cn_or_arabic_int(match.group(1))
        if num is not None:
            nums.add(num)
    for match in _CHAPTER_EN_RE.finditer(text):
        val = int(match.group(1))
        if 0 < val <= 99:
            nums.add(val)
    return nums


def _extract_section_numbers(text: str, *, limit: int = 24) -> list[str]:
    """Extract ordered, deduplicated dotted section numbers (e.g. 1.5, 6.2.7, 5.5-5.7)."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _add(sec: str) -> None:
        if sec not in seen and len(found) < limit:
            seen.add(sec)
            found.append(sec)

    # First expand explicit dotted ranges like 5.5-5.7 or 6.2.7~6.2.8.
    for match in _SECTION_RANGE_RE.finditer(text):
        prefix = match.group(1)
        start_num = int(match.group(2))
        end_num = int(match.group(3))
        if 0 <= start_num <= end_num and (end_num - start_num) <= 10:
            for val in range(start_num, end_num + 1):
                _add(f"{prefix}.{val}")

    for match in _SECTION_NUM_RE.finditer(text):
        sec = match.group(1)
        parts = [int(p) for p in sec.split(".")]
        # Avoid common decimal numbers like 0.5 or year-like numbers > 30 as chapter prefix.
        if parts[0] <= 0 or parts[0] > 30:
            continue
        _add(sec)
    return found


def _node_matches_section_num(node_title: str, sec_num: str) -> bool:
    """Return True if a heading/bookmark title explicitly carries dotted section ``sec_num``."""
    if not node_title or not sec_num:
        return False
    pattern = rf"(?<![0-9.]){re.escape(sec_num)}(?![0-9.])"
    return bool(re.search(pattern, node_title))


def _extract_prioritized_section_numbers(
    question: str,
    pinned_texts: Sequence[str],
    hop1_chunks: Sequence[StoredChunk],
    *,
    limit: int = 18,
) -> list[str]:
    """Extract dotted section numbers, prioritizing lines matching user query cues (e.g. '不考')."""
    ordered: list[str] = []
    seen: set[str] = set()

    def _push(secs: Sequence[str]) -> None:
        for sec in secs:
            if sec not in seen and len(ordered) < limit:
                seen.add(sec)
                ordered.append(sec)

    # 1. Section numbers explicitly typed by the user in the question.
    _push(_extract_section_numbers(question, limit=limit))

    # 2. Lines from pinned short sources (e.g. exam syllabus / scope note), weighted by query overlap.
    q_norm = normalize_for_matching(question).lower()
    q_grams = {g for g in extract_char_ngrams(q_norm).keys() if g not in _GENERIC_QUERY_TERMS and len(g) >= 2}
    scored_lines: list[tuple[int, int, list[str]]] = []
    line_idx = 0
    for src_rank, text in enumerate(pinned_texts):
        for line in text.splitlines():
            line_idx += 1
            secs = _extract_section_numbers(line, limit=limit)
            if not secs:
                continue
            line_norm = normalize_for_matching(line).lower()
            overlap = sum(1 for g in q_grams if g in line_norm)
            # Boost cue words like 不考 / 删除 / 略 / 重点 / 范围 when shared with question.
            for cue in ("不考", "不作要求", "略讲", "删除", "重点", "范围", "考点", "大纲"):
                if cue in q_norm and cue in line_norm:
                    overlap += 6
            scored_lines.append((overlap, -src_rank, secs))

    if scored_lines:
        scored_lines.sort(key=lambda item: (-item[0], -item[1]))
        top_overlap = scored_lines[0][0]
        # Only pull dotted section lists from pinned short docs when the question actually
        # overlaps with that pinned line (e.g. "不考", "范围", "题型", "大纲") — never hijack
        # unrelated concept/file queries just because a syllabus happens to be auto-pinned.
        if top_overlap >= 2:
            for ov, _, secs in scored_lines:
                if ov >= 2:
                    _push(secs)
        elif re.search(r"(?:不考|考纲|大纲|范围|题型|哪些章节|章节)", q_norm):
            for _, _, secs in scored_lines:
                _push(secs)

    # 3. Fallback: section numbers referenced in top Hop-1 chunks only if question explicitly asks about chapters/sections.
    if len(ordered) < limit and re.search(r"(?:不考|考纲|大纲|范围|哪些章节|第[一二三四五六七八九十0-9]+章|小节)", q_norm):
        for ch in hop1_chunks[:6]:
            _push(_extract_section_numbers(ch.text, limit=limit))
            if len(ordered) >= limit:
                break

    return ordered


def _infer_page_or_slide_count(chunks: Sequence[StoredChunk]) -> int:
    max_num = 0
    for chunk in chunks:
        loc = chunk.locator
        if isinstance(loc, PdfLocator):
            max_num = max(max_num, loc.page)
        elif isinstance(loc, SlideLocator):
            max_num = max(max_num, loc.slide)
    return max_num if max_num > 0 else len(chunks)


def _format_char_count_label(total_chars: int) -> str:
    if total_chars >= 10_000:
        return f"{total_chars / 10_000:.1f}万字"
    if total_chars >= 1_000:
        return f"{total_chars / 1_000:.1f}千字"
    return f"{total_chars}字"


def _infer_source_kind(filename: str, meta: Mapping[str, Any] | None, chunks: Sequence[StoredChunk]) -> str:
    if meta and isinstance(meta.get("kind"), str) and str(meta["kind"]).strip():
        return str(meta["kind"]).strip()
    low = filename.lower()
    if low.endswith(".pdf"):
        return "pdf"
    if low.endswith((".ppt", ".pptx")):
        return "slides"
    if low.endswith((".xlsx", ".xls", ".csv")):
        return "spreadsheet"
    if low.endswith(".md"):
        return "markdown"
    if chunks and isinstance(chunks[0].locator, PdfLocator):
        return "pdf"
    if chunks and isinstance(chunks[0].locator, SlideLocator):
        return "slides"
    return "text"


def build_selected_sources_manifest(
    chunks: Sequence[StoredChunk],
    raw_outlines: Mapping[str, tuple[int, list[dict[str, Any]]]] | None = None,
    *,
    source_meta_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    selected_source_ids: Sequence[str] | None = None,
    pinned_source_ids: Sequence[str] = (),
    small_source_threshold_chars: int = SMALL_SOURCE_THRESHOLD_CHARS,
) -> tuple[list[SourceManifestItem], str]:
    """Build Layer-1 SourceManifest items and compact Chinese overview block."""
    grouped: dict[str, list[StoredChunk]] = {}
    for chunk in chunks:
        grouped.setdefault(chunk.source_id, []).append(chunk)

    ordered_ids: list[str] = []
    seen_ids: set[str] = set()
    if selected_source_ids is not None:
        for sid in selected_source_ids:
            if sid in grouped and sid not in seen_ids:
                ordered_ids.append(sid)
                seen_ids.add(sid)
    else:
        ordered_ids = sorted(grouped, key=lambda sid: (grouped[sid][0].filename.lower(), sid))

    pinned_set = set(pinned_source_ids)
    items: list[SourceManifestItem] = []
    lines: list[str] = []

    for idx, sid in enumerate(ordered_ids, start=1):
        src_chunks = sorted(grouped[sid], key=lambda c: (c.ordinal, c.id))
        filename = src_chunks[0].filename
        meta = (source_meta_by_id or {}).get(sid)
        kind = _infer_source_kind(filename, meta, src_chunks)
        total_chars = sum(len(c.text) for c in src_chunks)
        byte_size = int(meta.get("byte_size")) if meta and isinstance(meta.get("byte_size"), int) else total_chars
        page_count = _infer_page_or_slide_count(src_chunks)
        raw_entry = (raw_outlines or {}).get(sid)
        raw_nodes = raw_entry[1] if raw_entry is not None else []
        node_count = len(raw_nodes)
        toc_source = (
            str(meta.get("toc_source"))
            if meta and isinstance(meta.get("toc_source"), str) and str(meta["toc_source"]).strip()
            else ("outline" if node_count > 0 else "none")
        )
        is_small = (
            total_chars <= small_source_threshold_chars
            if kind in {"markdown", "text", "spreadsheet"}
            else total_chars <= min(small_source_threshold_chars, 1_500)
        )
        is_pinned = sid in pinned_set
        preview_titles = tuple(
            str(node.get("title") or "").strip()
            for node in raw_nodes
            if isinstance(node, Mapping)
            and int(node.get("level") or 1) <= 2
            and str(node.get("title") or "").strip()
        )[:4]
        if not preview_titles and raw_nodes:
            preview_titles = tuple(
                str(node.get("title") or "").strip()
                for node in raw_nodes[:3]
                if isinstance(node, Mapping) and str(node.get("title") or "").strip()
            )

        items.append(
            SourceManifestItem(
                source_id=sid,
                filename=filename,
                kind=kind,
                byte_size=byte_size,
                chunk_count=len(src_chunks),
                total_chars=total_chars,
                page_or_slide_count=page_count,
                outline_node_count=node_count,
                toc_source=toc_source,
                is_small_source=is_small,
                is_user_pinned=is_pinned,
                outline_preview=preview_titles,
            )
        )

        unit_label = (
            f"{page_count}页"
            if kind == "pdf"
            else (f"{page_count}页PPT" if kind == "slides" else f"{len(src_chunks)}段")
        )
        flags: list[str] = [kind, _format_char_count_label(total_chars), unit_label]
        if node_count > 1:
            flags.append(f"目录{node_count}节点")
        if is_pinned:
            flags.append("用户置顶")
        elif is_small:
            flags.append("短文件保底直读候选")

        line = f"{idx}. 《{filename}》（{' · '.join(flags)}）"
        if preview_titles:
            line += " — 目录示例：" + " / ".join(t[:24] for t in preview_titles)
        lines.append(line)

    if not items:
        return [], ""

    header = f"【本轮已选资料档案袋（共 {len(items)} 份资料，文件名均真实可见）】"
    body = "\n".join(lines)
    manifest_text = f"{header}\n{body}"
    if len(manifest_text) > MAX_MANIFEST_PROMPT_CHARS:
        manifest_text = manifest_text[: MAX_MANIFEST_PROMPT_CHARS - 16].rstrip() + "\n...(其余资料略)"
    return items, manifest_text


def score_filenames_and_metadata(
    question: str,
    manifest_items: Sequence[SourceManifestItem],
) -> dict[str, float]:
    """Compute Layer-2 filename, extension/format, and chapter-number matching boost per source."""
    q_norm = normalize_for_matching(question).lower()
    if not q_norm:
        return {}
    q_ngrams = set(extract_char_ngrams(q_norm).keys())
    q_chapters = _extract_chapter_numbers(question)
    wants_ppt = bool(re.search(r"(?:ppt|幻灯片|课件|讲义|演示文稿)", q_norm))
    wants_outline = bool(re.search(r"(?:考纲|大纲|考点|范围|笔记)", q_norm))
    wants_book = bool(re.search(r"(?:教材|课本|教科书|书籍|pdf)", q_norm))

    scores: dict[str, float] = {}
    for item in manifest_items:
        score = 0.0
        stem = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", item.filename).lower()
        stem_norm = normalize_for_matching(stem).lower()
        if item.filename.lower() in question.lower() or (len(stem_norm) >= 4 and stem_norm in q_norm):
            score += 0.95
        stem_ngrams = set(extract_char_ngrams(stem_norm).keys())
        overlap = q_ngrams & stem_ngrams
        if overlap:
            ratio = len(overlap) / max(2, min(len(stem_ngrams), 10))
            score += min(0.65, 0.25 + ratio * 0.45)

        if q_chapters:
            f_chapters = _extract_chapter_numbers(item.filename)
            if not f_chapters:
                f_chapters = {
                    int(m.group(1))
                    for m in _PPT_NAME_NUM_RE.finditer(stem)
                    if 0 < int(m.group(1)) <= 99
                }
            if q_chapters & f_chapters:
                score += 0.55

        if wants_ppt and item.kind == "slides":
            score += 0.28
        if wants_outline and (item.kind in {"markdown", "text"} or "考纲" in stem or "大纲" in stem):
            score += 0.30
        if wants_book and item.kind == "pdf":
            score += 0.22

        for preview in item.outline_preview:
            p_norm = normalize_for_matching(preview).lower()
            p_ngrams = set(extract_char_ngrams(p_norm).keys())
            if q_ngrams & p_ngrams:
                score += 0.14
                break
            if q_chapters and (_extract_chapter_numbers(preview) & q_chapters):
                score += 0.25
                break

        if score > 0.0:
            scores[item.source_id] = min(1.0, round(score, 4))
    return scores


@dataclass(frozen=True, slots=True)
class _EvidenceCandidate:
    source_id: str
    source_version: int
    index_version: int
    filename: str
    locator: Locator
    text: str
    ordinal: int
    chunk_id: str
    score: float
    pinned: bool = False
    pin_kind: str = ""  # "user" | "small" | ""
    section_hint: str = ""
    from_second_hop: bool = False
    exact_section_match: bool = False
    anchor_excerpt: str | None = None
    anchor_offset: int = 0
    matched_chunks: tuple[tuple[StoredChunk, int], ...] = ()


def _split_citation_targets(
    selected: Sequence[_EvidenceCandidate], *, max_items: int,
) -> list[_EvidenceCandidate]:
    """Use only spare slots, after source selection, so no other source loses its evidence."""
    spare = max_items - len(selected)
    # Allocate one extra target per matching block per round. Otherwise repeated
    # headings in the first file consume the slots needed by later files.
    extra = [0] * len(selected)
    pending = [i for i, block in enumerate(selected) if len(block.matched_chunks) > 1]
    while spare > 0 and pending:
        for i in pending[:spare]:
            extra[i] += 1
            spare -= 1
        pending = [i for i in pending if extra[i] + 1 < len(selected[i].matched_chunks)]

    expanded: list[_EvidenceCandidate] = []
    for block, slots in zip(selected, extra, strict=True):
        if not slots:
            expanded.append(block)
            continue
        # Each extra target has an exact, unique offset in this block. Split before
        # each later match and keep intervening text in its original reading order.
        targets = sorted(block.matched_chunks[:slots + 1], key=lambda item: item[1])
        start = 0
        for i, (chunk, offset) in enumerate(targets):
            end = targets[i + 1][1] if i + 1 < len(targets) else len(block.text)
            expanded.append(replace(
                block, text=block.text[start:end].strip(), locator=chunk.locator,
                ordinal=chunk.ordinal, chunk_id=chunk.id, anchor_excerpt=chunk.text.strip(),
                anchor_offset=offset - start, matched_chunks=(),
            ))
            start = end
    return expanded


def _consolidate_source_chunks(
    src_chunks: Sequence[StoredChunk],
    *,
    max_blocks: int,
    base_score: float,
    pin_kind: str,
    question: str = "",
    page_limit: int = 8,
) -> list[_EvidenceCandidate]:
    """Merge small or user-pinned source chunks into compact cohesive blocks while preserving
    accurate per-page PDF/slide citation locators (never collapsing Page 2+ content onto Page 1 TOC).
    """
    ordered = sorted(src_chunks, key=lambda c: (c.ordinal, c.id))
    if not ordered:
        return []

    # Group page-based sources (PDF / Slides) by page first so each page retains its exact locator!
    page_groups: dict[int, list[StoredChunk]] = {}
    all_paged = all(isinstance(c.locator, (PdfLocator, SlideLocator)) for c in ordered)
    if all_paged:
        for c in ordered:
            pnum = c.locator.page if isinstance(c.locator, PdfLocator) else c.locator.slide  # type: ignore[union-attr]
            page_groups.setdefault(int(pnum), []).append(c)

    if all_paged and 1 < len(page_groups) <= max(max_blocks, page_limit):
        groups = [page_groups[p] for p in sorted(page_groups)]
    else:
        total_chars = sum(len(c.text) for c in ordered)
        target_blocks = 1 if total_chars <= 2_400 else max(1, min(max_blocks, math.ceil(total_chars / 2_400)))
        groups = _partition_source_chunks(ordered, target_blocks)

    q_grams = set(extract_char_ngrams(question).keys()) if question.strip() else set()
    # Compare against the best passage in the source, including later blocks.
    # A repeated heading in an early block should not exhaust all citation slots.
    overlap_by_id = {
        ch.id: len(q_grams.intersection(extract_char_ngrams(ch.text.strip()[:MAX_CHUNK_CHARS])))
        for ch in ordered if q_grams and not isinstance(ch.locator, TextLocator)
    }
    best_overlap = max(overlap_by_id.values(), default=0)
    candidates: list[_EvidenceCandidate] = []
    for pos, group in enumerate(groups):
        text = "\n\n".join(c.text.strip() for c in group if c.text.strip())
        if not text:
            continue
        matches: list[tuple[int, StoredChunk, int]] = []
        anchor_offset = 0
        if all(isinstance(c.locator, TextLocator) for c in group):
            loc: Locator = TextLocator(
                kind="text",
                line_start=min(c.locator.line_start for c in group if isinstance(c.locator, TextLocator)),
                line_end=max(c.locator.line_end for c in group if isinstance(c.locator, TextLocator)),
            )
            anchor_chunk = group[0]
        else:
            # Retain the best anchor and other matches for splitting after quota selection.
            anchor_chunk = group[0]
            if q_grams and len(group) > 1:
                offset = 0
                for cand_chunk in group:
                    piece = cand_chunk.text.strip()
                    if not piece:
                        continue
                    overlap = overlap_by_id.get(cand_chunk.id, 0)
                    if overlap:
                        matches.append((overlap, cand_chunk, offset))
                    offset += len(piece) + 2
                matches.sort(key=lambda match: -match[0])
                if matches:
                    _, anchor_chunk, anchor_offset = matches[0]
                    matches = [m for m in matches if m[0] * 3 >= best_overlap]
            loc = anchor_chunk.locator
        candidates.append(
            _EvidenceCandidate(
                source_id=anchor_chunk.source_id,
                source_version=anchor_chunk.source_version,
                index_version=anchor_chunk.index_version,
                filename=anchor_chunk.filename,
                locator=loc,
                # The model needs the whole block, but the visible excerpt must match the jump target.
                anchor_excerpt=None if isinstance(loc, TextLocator) else anchor_chunk.text.strip(),
                anchor_offset=anchor_offset,
                matched_chunks=tuple((ch, offset) for _, ch, offset in matches) if len(matches) > 1 else (),
                text=text,
                ordinal=anchor_chunk.ordinal,
                chunk_id=anchor_chunk.id,
                score=base_score - pos * 0.01,
                pinned=True,
                pin_kind=pin_kind,
            )
        )
    return candidates


def _score_semantic_candidates(
    chunks: Sequence[StoredChunk],
    *,
    query_embedding: Any | None,
    chunk_embeddings: Mapping[str, Any] | None,
    semantic_min_score: float = DEFAULT_SEMANTIC_MIN_SCORE,
    pool_limit: int = 48,
    check_cancelled: Callable[[], None] | None = None,
) -> list[RankedChunk]:
    _check_cancel(check_cancelled)
    if query_embedding is None or not chunk_embeddings or not chunks:
        return []
    try:
        import numpy as np
    except Exception:
        return []

    q_vec = np.asarray(query_embedding, dtype=np.float32).reshape(-1)
    q_norm = float(np.linalg.norm(q_vec))
    if q_vec.size == 0 or q_norm <= 0.0:
        return []
    if abs(q_norm - 1.0) > 1e-3:
        q_vec = q_vec / q_norm

    embedded_chunks: list[StoredChunk] = []
    vectors: list[Any] = []
    expected_dim = q_vec.shape[0]
    for idx, chunk in enumerate(chunks):
        if idx > 0 and idx % 256 == 0:
            _check_cancel(check_cancelled)
        vec = chunk_embeddings.get(chunk.id)
        if vec is None:
            continue
        arr = np.asarray(vec, dtype=np.float32).reshape(-1)
        if arr.shape[0] != expected_dim:
            continue
        embedded_chunks.append(chunk)
        vectors.append(arr)

    if not vectors:
        return []

    matrix = np.vstack(vectors)
    scores = matrix @ q_vec
    median_score = float(np.median(scores)) if scores.size >= 4 else 1.0
    spike_floor = max(
        DEFAULT_SEMANTIC_SPIKE_MIN_SCORE,
        median_score + DEFAULT_SEMANTIC_SPIKE_MIN_GAP,
    )
    floor = min(semantic_min_score, spike_floor)

    hits = [
        RankedChunk(chunk=embedded_chunks[i], score=float(s))
        for i, s in enumerate(scores.tolist())
        if s >= floor
    ]
    hits.sort(key=lambda item: (-item.score, item.chunk.source_id, item.chunk.ordinal, item.chunk.id))
    return hits[:pool_limit]


_GENERIC_QUERY_TERMS = frozenset(
    {
        "方法",
        "原理",
        "计算",
        "问题",
        "概念",
        "理论",
        "分析",
        "介绍",
        "特点",
        "应用",
        "系统",
        "过程",
        "步骤",
        "什么",
        "怎么",
        "如何",
        "为什么",
        "推导",
        "证明",
        "解释",
        "阐述",
        "论述",
        "说明",
        "描述",
        "讨论",
        "总结",
        "归纳",
        "比较",
        "对比",
        "区分",
        "区别",
        "定义",
        "含义",
        "作用",
        "意义",
        "一下",
        "请问",
        "详细",
        "具体",
        "内容",
        "相关",
    }
)


def _count_distinct_matched_terms(
    q_tokens: set[str],
    q_tech: set[str],
    haystack_lower: str,
) -> tuple[int, bool]:
    distinct_non_generic = 0
    for term in q_tokens:
        if term in _GENERIC_QUERY_TERMS or len(term) < 2:
            continue
        if term in haystack_lower:
            distinct_non_generic += 1
    tech_hit = any(tok in haystack_lower for tok in q_tech)
    return distinct_non_generic, tech_hit


def _score_pageindex_pool(
    question: str,
    nodes: Sequence[PageIndexNode],
    chunks_by_source: Mapping[str, list[StoredChunk]],
    *,
    max_nodes: int = 12,
    chunks_per_node: int = 3,
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[list[tuple[StoredChunk, float, str]], list[PageIndexNode]]:
    """Run deterministic PageIndex tree scoring WITHOUT dropping other retrieval paths."""
    _check_cancel(check_cancelled)
    if not nodes:
        return [], []

    q_chapters = _extract_chapter_numbers(question)
    q_sections = _extract_section_numbers(question)
    q_norm_terms = set(extract_char_ngrams(normalize_for_matching(question)).keys())
    non_generic_terms = {t for t in q_norm_terms if t not in _GENERIC_QUERY_TERMS and len(t) >= 2}
    q_tech_terms = {m.group(0).lower() for m in _TECH_TOKEN_RE.finditer(question)}

    base_scored = _score_nodes_deterministic(question, nodes, chunks_by_source)
    boosted_by_gid: dict[str, tuple[float, PageIndexNode]] = {}
    for score, node in base_scored:
        chapter_matched = bool(q_chapters and (_extract_chapter_numbers(node.title) & q_chapters))
        section_matched = any(_node_matches_section_num(node.title, sec) for sec in q_sections)
        if not chapter_matched and not section_matched and len(non_generic_terms) >= 4:
            src_chunks = chunks_by_source.get(node.source_id) or []
            sample_body = " ".join(
                ch.text[:300]
                for ch in src_chunks
                if node.chunk_start <= ch.ordinal <= min(node.chunk_end, node.chunk_start + 3)
            )
            hay = normalize_for_matching(f"{node.title}\n{node.summary}\n{sample_body}").lower()
            distinct_hits, tech_hit = _count_distinct_matched_terms(non_generic_terms, q_tech_terms, hay)
            if not tech_hit and (distinct_hits == 0 or (distinct_hits < 2 and score < 2.8)):
                continue
        boosted_by_gid[node.global_id] = (score, node)

    if q_chapters:
        for node in nodes:
            if _extract_chapter_numbers(node.title) & q_chapters:
                prev = boosted_by_gid.get(node.global_id, (0.0, node))[0]
                boosted_by_gid[node.global_id] = (prev + 4.5, node)

    if q_sections:
        for node in nodes:
            if any(_node_matches_section_num(node.title, sec) for sec in q_sections):
                prev = boosted_by_gid.get(node.global_id, (0.0, node))[0]
                boosted_by_gid[node.global_id] = (prev + 9.0, node)

    scored_nodes = sorted(
        boosted_by_gid.values(),
        key=lambda entry: (-entry[0], -entry[1].level, entry[1].source_id, entry[1].chunk_start),
    )
    if not scored_nodes:
        return [], []

    # Balance selected outline nodes across sources before letting one PDF monopolize all slots.
    selected_nodes: list[PageIndexNode] = []
    seen_spans: set[tuple[str, int, int]] = set()
    by_source_count: dict[str, int] = {}
    unique_sources = len({node.source_id for _, node in scored_nodes})
    per_source_node_cap = max(3, math.ceil(max_nodes / max(1, min(unique_sources, 4))) + 1)

    for _, node in scored_nodes:
        if len(selected_nodes) >= max_nodes:
            break
        span_key = (node.source_id, node.chunk_start, node.chunk_end)
        if span_key in seen_spans:
            continue
        if unique_sources >= 2 and by_source_count.get(node.source_id, 0) >= per_source_node_cap:
            continue
        seen_spans.add(span_key)
        selected_nodes.append(node)
        by_source_count[node.source_id] = by_source_count.get(node.source_id, 0) + 1

    if len(selected_nodes) < max_nodes:
        for _, node in scored_nodes:
            if len(selected_nodes) >= max_nodes:
                break
            span_key = (node.source_id, node.chunk_start, node.chunk_end)
            if span_key in seen_spans:
                continue
            seen_spans.add(span_key)
            selected_nodes.append(node)

    q_tokens = {tok.lower() for tok in extract_char_ngrams(normalize_for_matching(question))}
    ranked_chunks: list[tuple[StoredChunk, float, str]] = []
    for node_pos, node in enumerate(selected_nodes):
        src_chunks = chunks_by_source.get(node.source_id) or []
        span_chunks = [c for c in src_chunks if node.chunk_start <= c.ordinal <= node.chunk_end]
        if not span_chunks:
            continue
        inner_scored: list[tuple[float, StoredChunk]] = []
        for offset, ch in enumerate(span_chunks):
            c_grams = extract_char_ngrams(normalize_for_matching(ch.text))
            hit = sum(1 for gram in q_grams_iter(q_tokens) if gram in c_grams) if q_tokens else 0
            # Keep both term-matching chunks inside the section and the section opener.
            inner_score = hit * 1.2 + (0.6 if offset == 0 else 0.0) - offset * 0.01
            inner_scored.append((inner_score, ch))
        inner_scored.sort(key=lambda item: (-item[0], item[1].ordinal))
        node_base = max(0.2, 1.0 - node_pos * 0.05)
        for rank_i, (inner_sc, ch) in enumerate(inner_scored[:chunks_per_node]):
            ranked_chunks.append((ch, node_base + min(0.5, inner_sc * 0.1) - rank_i * 0.02, node.title))

    ranked_chunks.sort(key=lambda item: (-item[1], item[0].source_id, item[0].ordinal))
    return ranked_chunks, selected_nodes


def q_grams_iter(tokens: set[str]) -> set[str]:
    return tokens


def extract_second_hop_queries(
    question: str,
    pinned_texts: Sequence[str],
    hop1_chunks: Sequence[StoredChunk],
    *,
    max_queries: int = MAX_SECOND_HOP_QUERIES,
) -> list[str]:
    """Extract salient missing entities/subtopics from Hop-1 / pinned short sources for Hop-2."""
    q_norm = normalize_for_matching(question).lower()
    raw_texts = [t for t in pinned_texts if t.strip()] + [c.text for c in hop1_chunks[:6]]
    if not raw_texts:
        return []

    term_scores: Counter[str] = Counter()
    chapter_cues: list[str] = []

    for src_idx, text in enumerate(raw_texts):
        source_weight = 3 if src_idx < len(pinned_texts) else 1
        for m in _CHAPTER_CN_RE.finditer(text):
            ch_label = m.group(0).strip()
            if ch_label not in q_norm and ch_label not in chapter_cues:
                chapter_cues.append(ch_label)
        for m in _TECH_TOKEN_RE.finditer(text):
            tok = m.group(0).strip()
            low = tok.lower()
            if len(tok) < 2 or low in {"pdf", "ppt", "pptx", "md", "txt", "http", "https"}:
                continue
            if low in q_norm:
                continue
            term_scores[tok] += 4 * source_weight

        for clause in _CJK_PHRASE_SPLIT_RE.split(text):
            cleaned = clause.strip()
            cleaned = re.sub(r"^(?:第[一二三四五六七八九十两0-9]+[章讲节回课篇]|[0-9]+(?:\.[0-9]+)*)\s*", "", cleaned).strip()
            if not (2 <= len(cleaned) <= 14):
                continue
            if cleaned in _GENERIC_HOP2_STOPWORDS or cleaned.lower() in q_norm:
                continue
            # Prefer Chinese conceptual noun clauses over verbose prose sentences.
            cjk_count = sum(1 for ch in cleaned if "\u4e00" <= ch <= "\u9fff")
            if cjk_count >= 2:
                term_scores[cleaned] += 2 * source_weight

    queries: list[str] = []
    # Combine top extracted topics into focused Hop-2 retrieval queries + per-topic queries.
    top_terms = [term for term, _ in term_scores.most_common(10)]
    if top_terms:
        combined = " ".join(top_terms[:5])
        queries.append(combined)
    for term in top_terms[: max_queries - 1]:
        if term not in queries:
            queries.append(term)
    for ch_cue in chapter_cues[:2]:
        if ch_cue not in queries and len(queries) < max_queries:
            queries.append(ch_cue)
    return queries[:max_queries]


def plan_second_hop_retrieval(
    question: str,
    chunks: Sequence[StoredChunk],
    *,
    pinned_texts: Sequence[str],
    hop1_chunks: Sequence[StoredChunk],
    hop1_source_ids: set[str],
    all_source_ids: set[str],
    outline_nodes: Sequence[PageIndexNode],
    chunks_by_source: Mapping[str, list[StoredChunk]],
    filename_scores: Mapping[str, float],
    min_score: float = DEFAULT_MIN_SCORE,
    max_queries: int = MAX_SECOND_HOP_QUERIES,
    extra_hop2_queries: Sequence[str] = (),
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[list[tuple[StoredChunk, float, str, bool]], list[str], list[str]]:
    """Decide whether automatic lightweight Hop-2 should fire, and run Hop-2 across unread sources.

    Returns ``(hop2_ranked, hop2_queries, matched_outline_lines)`` where each hit tuple is
    ``(chunk, score, section_title, is_exact_section_match)``.
    """
    _check_cancel(check_cancelled)
    if len(all_source_ids) < 2:
        return [], [], []

    has_unread_sources = bool(all_source_ids - hop1_source_ids)
    has_review_or_synth_cue = bool(_DOC_REVIEW_OR_SYNTH_CUE_RE.search(question))
    on_topic_hop1 = bool(hop1_chunks or filename_scores)

    # Guard against dragging off-topic textbook chapters on unrelated negative questions.
    should_trigger = bool(
        extra_hop2_queries
        or (pinned_texts and (has_review_or_synth_cue or on_topic_hop1))
        or (has_unread_sources and on_topic_hop1 and (has_review_or_synth_cue or len(hop1_chunks) >= 2))
    )
    if not should_trigger:
        return [], [], []

    # 1. Exact dotted section-number cross-referencing (e.g. syllabus lists 1.5, 2.5, 6.2.7, 7.3.4).
    section_targets = _extract_prioritized_section_numbers(
        question, pinned_texts, hop1_chunks, limit=16
    )

    hop2_queries = list(dict.fromkeys([q.strip() for q in extra_hop2_queries if q.strip()]))
    if not hop2_queries:
        hop2_queries = extract_second_hop_queries(
            question,
            pinned_texts,
            hop1_chunks,
            max_queries=max_queries,
        )
    if section_targets:
        sec_summary_q = " ".join(section_targets[:10])
        if sec_summary_q not in hop2_queries:
            hop2_queries = [sec_summary_q, *hop2_queries][: max_queries + 1]

    if not hop2_queries and not section_targets:
        return [], [], []

    agg_scores: dict[str, tuple[StoredChunk, float, str, bool]] = {}
    matched_outline_lines: list[str] = []
    unread_ids = all_source_ids - hop1_source_ids

    # Resolve exact dotted section numbers against hierarchical outline nodes AND raw chunks first.
    if section_targets:
        matched_section_titles: list[str] = []
        matched_section_chapters: set[int] = set()
        seen_outline_keys: set[tuple[str, str]] = set()

        for sec_idx, sec_num in enumerate(section_targets):
            _check_cancel(check_cancelled)
            try:
                matched_section_chapters.add(int(sec_num.split(".")[0]))
            except ValueError:
                pass
            sec_nodes = [
                n for n in outline_nodes if _node_matches_section_num(n.title, sec_num)
            ]
            # Prefer deeper/exact leaf nodes (e.g. 6.2.7) and unread sources.
            sec_nodes.sort(key=lambda n: (-n.level, 0 if n.source_id in unread_ids else 1, n.chunk_start))
            matched_any_node = False
            for node in sec_nodes[:2]:
                src_chunks = chunks_by_source.get(node.source_id) or []
                span_chunks = [
                    c for c in src_chunks if node.chunk_start <= c.ordinal <= node.chunk_end
                ]
                if not span_chunks:
                    continue
                matched_any_node = True
                key = (node.source_id, node.title)
                if key not in seen_outline_keys:
                    seen_outline_keys.add(key)
                    loc_tag = f" [{node.locator_hint}]" if node.locator_hint else ""
                    matched_outline_lines.append(f"- {node.filename}：{node.title}{loc_tag}")
                    # Strip leading section number to also look up the concept name in PPTs!
                    clean_title = re.sub(r"^[0-9]+(?:\.[0-9]+)*\s*", "", node.title).strip()
                    if len(clean_title) >= 2 and clean_title not in matched_section_titles:
                        matched_section_titles.append(clean_title)
                # Always take the section opener chunk with high exact-section score.
                opener = span_chunks[0]
                base_sc = 3.2 - sec_idx * 0.04 + (0.35 if opener.source_id in unread_ids else 0.0)
                prev = agg_scores.get(opener.id)
                if prev is None or base_sc > prev[1]:
                    agg_scores[opener.id] = (opener, base_sc, node.title, True)

            # Fallback for sources without outlines: direct regex hit on chunk text.
            if not matched_any_node:
                sec_pat = re.compile(rf"(?<![0-9.]){re.escape(sec_num)}(?![0-9.])")
                for ch in chunks:
                    if ch.source_id in all_source_ids and sec_pat.search(ch.text):
                        # Skip chunks that only repeat the syllabus list itself (already pinned).
                        if any(ch.text.strip() in pt for pt in pinned_texts if pt):
                            continue
                        sc = 2.6 - sec_idx * 0.04 + (0.25 if ch.source_id in unread_ids else 0.0)
                        prev = agg_scores.get(ch.id)
                        if prev is None or sc > prev[1]:
                            agg_scores[ch.id] = (ch, sc, f"节 {sec_num}", True)
                        break

        # If matched textbook bookmarks revealed real section names (e.g. "断言", "触发器", "多值依赖"),
        # inject them into hop2_queries so corresponding PPT slides are ALSO retrieved!
        if matched_section_titles:
            title_query = " ".join(matched_section_titles[:8])
            if title_query not in hop2_queries:
                hop2_queries.append(title_query)

    for hq in hop2_queries:
        _check_cancel(check_cancelled)
        lex_hits = retrieve(
            hq,
            chunks,
            min_score=max(0.06, min_score * 0.7),
            top_k=18,
            max_evidence_chars=48_000,
            check_cancelled=check_cancelled,
            prefer_explanations=False,
        )
        for item in lex_hits:
            cid = item.chunk.id
            bonus = 0.25 if item.chunk.source_id in unread_ids else 0.0
            sc = item.score + bonus
            prev = agg_scores.get(cid)
            if prev is None or sc > prev[1]:
                agg_scores[cid] = (item.chunk, sc, prev[2] if prev else "", prev[3] if prev else False)

        if outline_nodes:
            pi_hits, _ = _score_pageindex_pool(
                hq,
                outline_nodes,
                chunks_by_source,
                max_nodes=8,
                chunks_per_node=2,
                check_cancelled=check_cancelled,
            )
            for ch, sc, title in pi_hits:
                bonus = 0.22 if ch.source_id in unread_ids else 0.0
                prev = agg_scores.get(ch.id)
                total = sc + bonus
                if prev is None or total > prev[1]:
                    agg_scores[ch.id] = (ch, total, title, prev[3] if prev else False)

    hop2_ranked = sorted(
        agg_scores.values(),
        key=lambda item: (-int(item[3]), -item[1], item[0].source_id, item[0].ordinal),
    )
    return hop2_ranked, hop2_queries, matched_outline_lines


def retrieve_multi_source_v2(
    question: str,
    chunks: Sequence[StoredChunk],
    *,
    raw_outlines: Mapping[str, tuple[int, list[dict[str, Any]]]] | None = None,
    source_meta_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    selected_source_ids: Sequence[str] | None = None,
    pin_source_ids: Sequence[str] = (),
    query_embedding: Any | None = None,
    chunk_embeddings: Mapping[str, Any] | None = None,
    context_tier: str | None = "balanced",
    is_live: bool = True,
    retrieval_strategy: str = "auto",
    min_score: float = DEFAULT_MIN_SCORE,
    semantic_min_score: float = DEFAULT_SEMANTIC_MIN_SCORE,
    include_source_headers: bool = True,
    extra_hop2_queries: Sequence[str] = (),
    check_cancelled: Callable[[], None] | None = None,
) -> RetrievalV2Result:
    """Execute the 5-layer V2-4 retrieval pipeline across multi-format course sources."""
    _check_cancel(check_cancelled)
    if selected_source_ids is not None:
        allowed = set(selected_source_ids)
        chunks = [chunk for chunk in chunks if chunk.source_id in allowed]
        if raw_outlines:
            raw_outlines = {sid: outline for sid, outline in raw_outlines.items() if sid in allowed}
    sorted_chunks = sorted(chunks, key=lambda c: (c.source_id, c.source_version, c.ordinal, c.id))
    chunks_by_source: dict[str, list[StoredChunk]] = {}
    for ch in sorted_chunks:
        chunks_by_source.setdefault(ch.source_id, []).append(ch)

    all_source_ids = set(chunks_by_source.keys())
    budget = resolve_evidence_budget(
        context_tier,
        is_live=is_live,
        source_count=len(all_source_ids),
    )

    manifest_items, manifest_text = build_selected_sources_manifest(
        sorted_chunks,
        raw_outlines,
        source_meta_by_id=source_meta_by_id,
        selected_source_ids=selected_source_ids,
        pinned_source_ids=pin_source_ids,
        small_source_threshold_chars=budget.small_source_threshold_chars,
    )
    manifest_by_id = {item.source_id: item for item in manifest_items}
    filename_scores = score_filenames_and_metadata(question, manifest_items)

    if not sorted_chunks:
        return RetrievalV2Result(
            ranked=[],
            evidence=[],
            citations_by_id={},
            retrieval_mode="lexical",
            retrieval_trace={
                "strategy": "v2_five_layer",
                "context_tier": budget.tier,
                "selected_source_count": 0,
                "pinned_source_ids": [],
                "read_sources": [],
                "unread_sources": [],
                "second_hop_triggered": False,
                "second_hop_queries": [],
                "notes": ["未选定可用已索引资料。"],
            },
            source_manifest_text="",
            manifest_items=[],
        )

    notebook_id = sorted_chunks[0].notebook_id
    total_scope_chars = sum(item.total_chars for item in manifest_items)
    user_pinned_set = set(pin_source_ids) & all_source_ids
    outline_nodes = (
        build_outline_tree_nodes(raw_outlines, chunks_by_source)
        if raw_outlines
        else []
    )

    # Layer 2: Guarantee user-pinned sources + small sources (<= threshold) direct blocks.
    pinned_candidates: list[_EvidenceCandidate] = []
    fully_pinned_sids: set[str] = set()
    pinned_source_ids_actual: list[str] = []
    pinned_texts_for_hop2: list[str] = []
    used_pin_chars = 0
    boosted_large_user_pins: set[str] = set()

    pin_order = sorted(
        manifest_items,
        key=lambda item: (
            0 if item.is_user_pinned else (1 if item.is_small_source else 2),
            -filename_scores.get(item.source_id, 0.0),
            item.total_chars,
            item.source_id,
        ),
    )
    for item in pin_order:
        if not item.is_user_pinned and not item.is_small_source:
            continue
        src_chunks = chunks_by_source[item.source_id]
        if item.is_user_pinned:
            # Medium user-pinned sources can take direct read up to 65% of tier budget; giant ones use boosted retrieval.
            user_pin_limit = min(max(budget.pin_budget_chars, 12_000), int(budget.max_chars * 0.65))
            if item.total_chars > user_pin_limit:
                boosted_large_user_pins.add(item.source_id)
                pinned_source_ids_actual.append(item.source_id)
                continue
        blocks = _consolidate_source_chunks(
            src_chunks, max_blocks=5 if item.is_user_pinned else 2,
            base_score=2.0 if item.is_user_pinned else 1.4,
            pin_kind="user" if item.is_user_pinned else "small", question=question,
        )
        # Only skip a source during fusion if ALL its blocks will fit. Short PDFs can
        # exhaust the item quota long before the character budget. Reserve room for
        # other selected sources, including long documents with a matching passage.
        remaining_sources = len(manifest_items) - len(fully_pinned_sids) - 1
        reserve = min(budget.max_items // 2, remaining_sources)
        char_limit = int(budget.max_chars * 0.85) if item.is_user_pinned else budget.pin_budget_chars
        block_chars = sum(len(block.text) for block in blocks)
        if (
            not blocks
            or used_pin_chars + block_chars > char_limit
            or len(pinned_candidates) + len(blocks) > budget.max_items - reserve
        ):
            if item.is_user_pinned:
                boosted_large_user_pins.add(item.source_id)
                pinned_source_ids_actual.append(item.source_id)
            continue
        pinned_candidates.extend(blocks)
        fully_pinned_sids.add(item.source_id)
        used_pin_chars += block_chars
        pinned_source_ids_actual.append(item.source_id)
        pinned_texts_for_hop2.append("\n".join(c.text for c in src_chunks))

    # Whole-course tiny corpus fast-path (live providers only):
    # - Always direct-read truly small workspaces (<=12k chars or <=3 files) or overview/syllabus/scope queries.
    # - For focused single-concept queries on medium multi-file courses (>12k chars & >=4 files),
    #   prefer Layer 3 focused multi-path retrieval (+ SmallSourcePinning) to avoid 35-45k prefill bloat.
    retrieval_mode: RetrievalMode = "lexical"
    notes: list[str] = []
    wants_whole_course_direct = (
        total_scope_chars <= SMALL_DIRECT_READ_MAX_CHARS
        or len(manifest_items) <= SMALL_DIRECT_READ_MAX_SOURCES
        or is_overview_query(question)
        or bool(_WHOLE_COURSE_DIRECT_CUE_RE.search(question))
    )
    if (
        is_live
        and total_scope_chars <= min(DIRECT_READ_MAX_CHARS, budget.max_chars)
        and wants_whole_course_direct
        and retrieval_strategy == "auto"
        and not boosted_large_user_pins
    ):
        slots_per_source = max(1, budget.max_items // max(1, len(manifest_items)))

        def direct_blocks(page_limit: int) -> list[_EvidenceCandidate]:
            blocks = []
            for item in manifest_items:
                pin_kind = "user" if item.is_user_pinned else ("small" if item.is_small_source else "")
                blocks.extend(_consolidate_source_chunks(
                    chunks_by_source[item.source_id],
                    max_blocks=min(slots_per_source, 4), page_limit=page_limit,
                    base_score=1.5 if pin_kind else 1.0,
                    pin_kind=pin_kind, question=question,
                ))
            return blocks

        all_blocks = direct_blocks(8)
        if len(all_blocks) > budget.max_items and len(manifest_items) <= budget.max_items:
            # Compact only on overflow. Keep all text and spare slots for matching page anchors.
            all_blocks = direct_blocks(slots_per_source)
        if len(all_blocks) <= budget.max_items and sum(len(b.text) for b in all_blocks) <= budget.max_chars:
            # The compact direct-read plan supersedes the earlier pin estimates.
            pinned_source_ids_actual = [item.source_id for item in manifest_items
                                        if item.is_user_pinned or item.is_small_source]
            evidence, citations_by_id, ranked_out, read_sources, unread_sources = _materialize_results(
                _split_citation_targets(all_blocks, max_items=budget.max_items),
                manifest_items,
                notebook_id=notebook_id,
                pinned_source_ids_actual=pinned_source_ids_actual,
                include_source_headers=include_source_headers,
            )
            notes.append(f"全选资料共 {total_scope_chars} 字，在 {budget.tier} 档预算内全部直读。")
            return RetrievalV2Result(
                ranked=ranked_out,
                evidence=evidence,
                citations_by_id=citations_by_id,
                retrieval_mode="direct_read",
                retrieval_trace={
                    "strategy": "v2_direct_read",
                    "context_tier": budget.tier,
                    "selected_source_count": len(manifest_items),
                    "pinned_source_ids": list(dict.fromkeys(pinned_source_ids_actual)),
                    "read_sources": read_sources,
                    "unread_sources": unread_sources,
                    "second_hop_triggered": False,
                    "second_hop_queries": [],
                    "notes": notes,
                },
                source_manifest_text=manifest_text,
                manifest_items=manifest_items,
            )

    # Layer 3: Multi-Path Retrieval (NO PageIndex short-circuit dropping lexical / BGE!)
    pool_k = max(budget.max_items * 2, 40)
    raw_lexical_hits = retrieve(
        question,
        sorted_chunks,
        min_score=min_score,
        top_k=pool_k,
        max_evidence_chars=max(budget.max_chars * 2, 48_000),
        check_cancelled=check_cancelled,
        prefer_explanations=False,
    )
    # Guard against single-generic-verb false positives on off-topic negative queries
    # (e.g. "请推导量子力学薛定谔方程" matching a DB textbook only on "推导").
    q_all_ngrams = set(extract_char_ngrams(normalize_for_matching(question)).keys())
    q_non_generic = {t for t in q_all_ngrams if t not in _GENERIC_QUERY_TERMS and len(t) >= 2}
    q_tech = {m.group(0).lower() for m in _TECH_TOKEN_RE.finditer(question)}
    q_secs_direct = _extract_section_numbers(question)
    if (
        raw_lexical_hits
        and len(q_non_generic) >= 4
        and not is_overview_query(question)
        and not _DOC_REVIEW_OR_SYNTH_CUE_RE.search(question)
        and not q_secs_direct
    ):
        lexical_hits = []
        for item in raw_lexical_hits:
            hay = normalize_for_matching(f"{item.chunk.filename}\n{item.chunk.text}").lower()
            distinct_hits, tech_hit = _count_distinct_matched_terms(q_non_generic, q_tech, hay)
            if tech_hit or distinct_hits >= 1:
                lexical_hits.append(item)
    else:
        lexical_hits = list(raw_lexical_hits)

    if is_overview_query(question):
        lex_sids = {item.chunk.source_id for item in lexical_hits}
        for sid, src_chunks in chunks_by_source.items():
            if sid not in lex_sids and src_chunks:
                lexical_hits.append(RankedChunk(chunk=src_chunks[0], score=0.45))

    semantic_hits = _score_semantic_candidates(
        sorted_chunks,
        query_embedding=query_embedding,
        chunk_embeddings=chunk_embeddings,
        semantic_min_score=semantic_min_score,
        pool_limit=pool_k,
        check_cancelled=check_cancelled,
    )
    if semantic_hits:
        retrieval_mode = "hybrid"

    pageindex_hits: list[tuple[StoredChunk, float, str]] = []
    if outline_nodes and retrieval_strategy != "bm25":
        pageindex_hits, selected_pi_nodes = _score_pageindex_pool(
            question,
            outline_nodes,
            chunks_by_source,
            max_nodes=14 if budget.tier != "balanced" else 10,
            chunks_per_node=3,
            check_cancelled=check_cancelled,
        )
        if selected_pi_nodes and retrieval_mode == "lexical" and not semantic_hits:
            retrieval_mode = "hybrid"

    # Filename/Chapter metadata pool: if question names a file or chapter (e.g. "第7章PPT"), ensure chunks from it enter.
    filename_hits: list[StoredChunk] = []
    if filename_scores:
        lex_by_cid = {item.chunk.id: item.score for item in lexical_hits}
        sem_by_cid = {item.chunk.id: item.score for item in semantic_hits}
        for sid, f_score in sorted(filename_scores.items(), key=lambda kv: -kv[1]):
            if f_score < 0.25:
                continue
            src_chunks = chunks_by_source[sid]
            scored_src = sorted(
                src_chunks,
                key=lambda ch: (
                    -(lex_by_cid.get(ch.id, 0.0) + sem_by_cid.get(ch.id, 0.0)),
                    ch.ordinal,
                ),
            )
            filename_hits.extend(scored_src[:6])

    # Layer 4: Automatic lightweight 2-hop planning (across unread sources & syllabus->textbook->PPT).
    hop1_chunks_only: list[StoredChunk] = []
    hop1_chunk_seen: set[str] = set()
    for ch in [item.chunk for item in lexical_hits[:10]] + [item.chunk for item in semantic_hits[:10]] + [c for c, _, _ in pageindex_hits[:8]]:
        if ch.id not in hop1_chunk_seen:
            hop1_chunk_seen.add(ch.id)
            hop1_chunks_only.append(ch)
    hop1_source_ids = {c.source_id for c in hop1_chunks_only} | {c.source_id for c in filename_hits}

    hop2_hits: list[tuple[StoredChunk, float, str, bool]] = []
    hop2_queries: list[str] = []
    matched_outline_lines: list[str] = []
    if retrieval_strategy != "pageindex":
        hop2_hits, hop2_queries, matched_outline_lines = plan_second_hop_retrieval(
            question,
            sorted_chunks,
            pinned_texts=pinned_texts_for_hop2,
            hop1_chunks=hop1_chunks_only,
            hop1_source_ids=hop1_source_ids,
            all_source_ids=all_source_ids,
            outline_nodes=outline_nodes,
            chunks_by_source=chunks_by_source,
            filename_scores=filename_scores,
            min_score=min_score,
            extra_hop2_queries=extra_hop2_queries,
            check_cancelled=check_cancelled,
        )

    if matched_outline_lines and manifest_text:
        digest_block = "\n【跨文件目录精确命中节点（供核对具体节标题与页码）】\n" + "\n".join(
            matched_outline_lines[:20]
        )
        if len(manifest_text) + len(digest_block) <= MAX_MANIFEST_PROMPT_CHARS + 1_600:
            manifest_text = manifest_text + digest_block

    # Multi-path RRF fusion
    rrf_scores: dict[str, float] = {}
    chunk_by_id: dict[str, StoredChunk] = {}
    section_hint_by_cid: dict[str, str] = {}
    from_hop2_cids: set[str] = set()
    exact_section_cids: set[str] = set()

    for rank_idx, item in enumerate(lexical_hits, start=1):
        cid = item.chunk.id
        chunk_by_id[cid] = item.chunk
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (RRF_K + rank_idx))

    for rank_idx, item in enumerate(semantic_hits, start=1):
        cid = item.chunk.id
        chunk_by_id[cid] = item.chunk
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.15 / (RRF_K + rank_idx))

    for rank_idx, (ch, _, title) in enumerate(pageindex_hits, start=1):
        cid = ch.id
        chunk_by_id[cid] = ch
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.05 / (RRF_K + rank_idx))
        if title and cid not in section_hint_by_cid:
            section_hint_by_cid[cid] = title

    for rank_idx, ch in enumerate(filename_hits, start=1):
        cid = ch.id
        chunk_by_id[cid] = ch
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.35 / (RRF_K + rank_idx))

    for rank_idx, (ch, _, title, is_exact_sec) in enumerate(hop2_hits, start=1):
        cid = ch.id
        chunk_by_id[cid] = ch
        from_hop2_cids.add(cid)
        if is_exact_sec:
            exact_section_cids.add(cid)
        weight = 2.6 if is_exact_sec else 1.25
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (weight / (RRF_K + rank_idx))
        if title and (is_exact_sec or cid not in section_hint_by_cid):
            section_hint_by_cid[cid] = title

    # If user pinned a large source (> 65% budget), ensure its matching or overview chunks are strongly weighted.
    for sid in boosted_large_user_pins:
        src_chunks = chunks_by_source[sid]
        local_lex = retrieve(
            question,
            src_chunks,
            min_score=max(0.03, min_score * 0.4),
            top_k=12,
            max_evidence_chars=budget.max_chars,
            check_cancelled=check_cancelled,
            prefer_explanations=False,
        )
        if not local_lex:
            step = max(1, len(src_chunks) // 8)
            local_lex = [RankedChunk(chunk=c, score=0.5) for c in src_chunks[::step][:8]]
        for rank_idx, item in enumerate(local_lex, start=1):
            cid = item.chunk.id
            chunk_by_id[cid] = item.chunk
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (2.5 / (RRF_K + rank_idx))

    # Build fused candidates (skipping sources already fully covered by consolidated pinned blocks unless large user-pinned).
    fused_candidates: list[_EvidenceCandidate] = []
    for cid, sc in rrf_scores.items():
        ch = chunk_by_id[cid]
        if ch.source_id in fully_pinned_sids:
            continue
        f_boost = filename_scores.get(ch.source_id, 0.0) * 0.015
        pin_boost = 0.02 if ch.source_id in boosted_large_user_pins else 0.0
        fused_candidates.append(
            _EvidenceCandidate(
                source_id=ch.source_id,
                source_version=ch.source_version,
                index_version=ch.index_version,
                filename=ch.filename,
                locator=ch.locator,
                text=ch.text,
                ordinal=ch.ordinal,
                chunk_id=ch.id,
                score=sc + f_boost + pin_boost,
                pinned=ch.source_id in boosted_large_user_pins,
                pin_kind="user" if ch.source_id in boosted_large_user_pins else "",
                section_hint=section_hint_by_cid.get(cid, ""),
                from_second_hop=cid in from_hop2_cids,
                exact_section_match=cid in exact_section_cids,
            )
        )
    fused_candidates.sort(
        key=lambda item: (-int(item.exact_section_match), -item.score, item.source_id, item.ordinal, item.chunk_id)
    )

    selected_candidates = _select_with_quota_balance(
        pinned_candidates=pinned_candidates,
        fused_candidates=fused_candidates,
        budget=budget,
        user_pinned_set=user_pinned_set,
        is_overview=is_overview_query(question) or bool(_DOC_REVIEW_OR_SYNTH_CUE_RE.search(question)),
    )

    if hop2_queries:
        notes.append(f"已执行自动二跳检索（{len(hop2_queries)} 组扩展查询）并融合多源证据。")
    if len(manifest_items) >= 3 and len({c.source_id for c in selected_candidates}) >= 2:
        notes.append(f"多源配额均衡已启用（{budget.tier} 档，上限 {budget.max_items} 条 / {budget.max_chars} 字）。")

    evidence, citations_by_id, ranked_out, read_sources, unread_sources = _materialize_results(
        _split_citation_targets(selected_candidates, max_items=budget.max_items),
        manifest_items,
        notebook_id=notebook_id,
        pinned_source_ids_actual=pinned_source_ids_actual,
        include_source_headers=include_source_headers,
    )

    trace = {
        "strategy": "v2_two_hop" if hop2_queries else "v2_five_layer",
        "context_tier": budget.tier,
        "selected_source_count": len(manifest_items),
        "pinned_source_ids": list(dict.fromkeys(pinned_source_ids_actual)),
        "read_sources": read_sources,
        "unread_sources": unread_sources,
        "second_hop_triggered": bool(hop2_queries),
        "second_hop_queries": hop2_queries,
        "notes": notes,
    }
    return RetrievalV2Result(
        ranked=ranked_out,
        evidence=evidence,
        citations_by_id=citations_by_id,
        retrieval_mode=retrieval_mode,
        retrieval_trace=trace,
        source_manifest_text=manifest_text,
        manifest_items=manifest_items,
        second_hop_queries=hop2_queries,
    )


def _select_with_quota_balance(
    *,
    pinned_candidates: Sequence[_EvidenceCandidate],
    fused_candidates: Sequence[_EvidenceCandidate],
    budget: EvidenceBudget,
    user_pinned_set: set[str],
    is_overview: bool,
) -> list[_EvidenceCandidate]:
    selected: list[_EvidenceCandidate] = []
    seen_ids: set[str] = set()
    used_chars = 0
    per_source_items: dict[str, int] = {}
    per_source_chars: dict[str, int] = {}
    chapter_bucket_counts: dict[tuple[str, int], int] = {}

    def _can_add(cand: _EvidenceCandidate, *, enforce_source_cap: bool, enforce_chapter_cap: bool) -> bool:
        if len(selected) >= budget.max_items:
            return False
        if cand.chunk_id in seen_ids:
            return False
        cand_len = len(cand.text)
        if used_chars + cand_len > budget.max_chars:
            return False
        if enforce_source_cap and cand.source_id not in user_pinned_set and not cand.exact_section_match:
            max_items_src = max(3, math.ceil(budget.max_items * budget.max_source_share))
            max_chars_src = int(budget.max_chars * budget.max_source_share)
            if per_source_items.get(cand.source_id, 0) >= max_items_src:
                return False
            if per_source_chars.get(cand.source_id, 0) + cand_len > max_chars_src and per_source_items.get(cand.source_id, 0) >= 1:
                return False
        if enforce_chapter_cap and len(cand.text) > 100 and not cand.exact_section_match:
            bucket = (cand.source_id, cand.ordinal // 5)
            cap = 3 if is_overview else 4
            if chapter_bucket_counts.get(bucket, 0) >= cap:
                return False
        return True

    def _add(cand: _EvidenceCandidate) -> None:
        nonlocal used_chars
        selected.append(cand)
        seen_ids.add(cand.chunk_id)
        used_chars += len(cand.text)
        per_source_items[cand.source_id] = per_source_items.get(cand.source_id, 0) + 1
        per_source_chars[cand.source_id] = per_source_chars.get(cand.source_id, 0) + len(cand.text)
        bucket = (cand.source_id, cand.ordinal // 5)
        chapter_bucket_counts[bucket] = chapter_bucket_counts.get(bucket, 0) + 1

    # 1. Guaranteed pinned blocks (user pins & short sources).
    for cand in pinned_candidates:
        if len(selected) >= budget.max_items:
            break
        if cand.chunk_id in seen_ids:
            continue
        if used_chars + len(cand.text) <= budget.max_chars:
            _add(cand)

    # 1b. Guaranteed exact dotted-section matches (e.g. 1.5, 6.2.7, 7.3.4 resolved from syllabus/query)
    # before generic diversity round so none of the explicitly referenced sections get squeezed out.
    for cand in fused_candidates:
        if not cand.exact_section_match:
            continue
        if len(selected) >= budget.max_items:
            break
        if _can_add(cand, enforce_source_cap=False, enforce_chapter_cap=False):
            _add(cand)

    distinct_fused_sources = len({c.source_id for c in fused_candidates})
    enforce_caps = distinct_fused_sources >= 2 and not user_pinned_set

    # 2. Source diversity round: ensure each matching distinct source (e.g. PPTs + textbook) gets represented!
    if distinct_fused_sources >= 2:
        by_src: dict[str, list[_EvidenceCandidate]] = {}
        for cand in fused_candidates:
            by_src.setdefault(cand.source_id, []).append(cand)
        best_src_order = sorted(
            by_src.keys(),
            key=lambda sid: (-by_src[sid][0].score, sid),
        )
        round_picks = 2 if distinct_fused_sources <= 4 else 1
        for pick_i in range(round_picks):
            for sid in best_src_order:
                cands = by_src[sid]
                if pick_i < len(cands) and _can_add(cands[pick_i], enforce_source_cap=enforce_caps, enforce_chapter_cap=True):
                    _add(cands[pick_i])

    # 3. Main RRF fill respecting source & chapter quota caps.
    for cand in fused_candidates:
        if len(selected) >= budget.max_items:
            break
        if _can_add(cand, enforce_source_cap=enforce_caps, enforce_chapter_cap=True):
            _add(cand)

    # 4. Surplus fill if budget remains (e.g. single big PDF with many relevant sections).
    if len(selected) < budget.max_items and used_chars < int(budget.max_chars * 0.85):
        for cand in fused_candidates:
            if len(selected) >= budget.max_items:
                break
            if _can_add(cand, enforce_source_cap=False, enforce_chapter_cap=False):
                _add(cand)

    return selected


def _materialize_results(
    selected: Sequence[_EvidenceCandidate],
    manifest_items: Sequence[SourceManifestItem],
    *,
    notebook_id: str,
    pinned_source_ids_actual: Sequence[str],
    include_source_headers: bool,
) -> tuple[
    list[ProviderEvidence],
    dict[str, CitationSnapshot],
    list[RankedChunk],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    evidence: list[ProviderEvidence] = []
    citations_by_id: dict[str, CitationSnapshot] = {}
    ranked_out: list[RankedChunk] = []

    hits_by_src: dict[str, int] = {}
    sections_by_src: dict[str, list[str]] = {}

    for idx, cand in enumerate(selected, start=1):
        cid = f"S{idx}"
        snap = CitationSnapshot(
            citation_id=cid,
            source_id=cand.source_id,
            source_version=cand.source_version,
            index_version=cand.index_version,
            filename=cand.filename,
            locator=cand.locator,
            excerpt=(cand.anchor_excerpt or cand.text)[:MAX_CHUNK_CHARS],
            origin="course",
        )
        citations_by_id[cid] = snap
        ev_text = (
            format_v4_evidence_text(
                cand.filename,
                cand.locator,
                cand.text,
                pinned=cand.pinned,
                section_hint=cand.section_hint,
                anchor_excerpt=cand.anchor_excerpt,
                anchor_offset=cand.anchor_offset,
            )
            if include_source_headers
            else cand.text
        )
        evidence.append(ProviderEvidence(citation_id=cid, text=ev_text))
        ranked_out.append(
            RankedChunk(
                chunk=StoredChunk(
                    id=cand.chunk_id,
                    notebook_id=notebook_id,
                    source_id=cand.source_id,
                    source_version=cand.source_version,
                    index_version=cand.index_version,
                    filename=cand.filename,
                    ordinal=cand.ordinal,
                    locator=cand.locator,
                    text=cand.text,
                ),
                score=round(float(cand.score), 6),
            )
        )
        hits_by_src[cand.source_id] = hits_by_src.get(cand.source_id, 0) + 1
        label = cand.section_hint or format_locator_label(cand.locator)
        sec_list = sections_by_src.setdefault(cand.source_id, [])
        if label not in sec_list:
            sec_list.append(label)

    pinned_set = set(pinned_source_ids_actual)
    read_sources: list[dict[str, Any]] = []
    unread_sources: list[dict[str, Any]] = []
    for item in manifest_items:
        count = hits_by_src.get(item.source_id, 0)
        if count > 0:
            read_sources.append(
                {
                    "source_id": item.source_id,
                    "filename": item.filename,
                    "sections": sections_by_src.get(item.source_id, [])[:4],
                    "hit_count": count,
                    "pinned": item.source_id in pinned_set,
                }
            )
        else:
            unread_sources.append(
                {
                    "source_id": item.source_id,
                    "filename": item.filename,
                    "reason": "未命中高相关片段（可点击置顶重答）",
                }
            )
    return evidence, citations_by_id, ranked_out, read_sources, unread_sources
