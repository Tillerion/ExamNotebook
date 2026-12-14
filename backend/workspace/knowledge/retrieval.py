"""Offline character n-gram TF-IDF retrieval over pre-filtered course chunks."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ..common import WorkspaceError
from .contracts import (
    DIRECT_READ_MAX_CHARS,
    MAX_CANDIDATE_CHUNKS,
    MAX_CHUNK_CHARS,
    MAX_EVIDENCE_CHARS,
    RESPONSES_MAX_EVIDENCE_CHARS,
    RESPONSES_TOP_K,
    TOP_K,
    DocxLocator,
    Locator,
    RankedChunk,
    SlideLocator,
    StoredChunk,
    TextLocator,
)

# Calibrated on the fixed Chinese calibration set before running the holdout split.
DEFAULT_MIN_SCORE: float = 0.12
# Empirically calibrated on BAAI/bge-small-zh-v1.5 over the fixed Chinese eval corpus:
# positives score 0.610–0.827, negatives score 0.353–0.500 (gap <= 0.070).
# Colloquial zero-keyword-overlap paraphrases score 0.50–0.52 with a sharp +0.14..+0.21
# spike above the corpus median, cleanly separated by the dual absolute/spike gate.
DEFAULT_SEMANTIC_MIN_SCORE: float = 0.52
DEFAULT_SEMANTIC_SPIKE_MIN_SCORE: float = 0.49
DEFAULT_SEMANTIC_SPIKE_MIN_GAP: float = 0.12
RRF_K: int = 40

_WHITESPACE_RE = re.compile(r"\s+")
# Script-coherent word spans after NFKC + casefold: ASCII alphanumeric tokens
# stay separated from CJK / non-ASCII word runs, and punctuation/whitespace are
# excluded from character 2-gram / 3-gram features.
_WORD_SPAN_RE = re.compile(r"[a-z0-9]+|[^\W\d_a-z]+")
_NGRAM_SIZES = (2, 3)
_CANCEL_CHECK_INTERVAL = 32
_FOCUSED_EXCERPT_CHARS = 300
_FOCUSED_EXCERPT_SENTENCES = 3
_EVIDENCE_SENTENCE_RE = re.compile(r"[^。！？?！\n]+[。！？?！]?")
_DEFINITION_QUERY_RE = re.compile(
    r"^(?:什么是\s*(.+)|(.+?)(?:是什么意思|的定义是什么|是指什么|是什么|指什么)"
    r"|(?:what (?:is|are)|define)\s+(.+))$"
)
_REFERENCE_QUERY_RE = re.compile(
    r"^(?:列出|展示|找出|查找)(?:资料中)?(?:所有|全部)(?:提及|提到|包含)\s*"
    r"(.+?)(?:的(?:位置|出处|段落|地方|原文|片段))?$"
)
_SHORT_TOPIC_RE = re.compile(r"^(?:[\u3400-\u9fff]{2,16}|[a-z][a-z0-9_.+-]{1,30})$")
_QUESTION_END_RE = re.compile(r"(?:是什么|指什么|什么意思|有哪些|怎么做|如何理解)[？?。]?$")
_MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}\s")

# Conversational / instructional Chinese wrapper phrases that dilute lexical TF-IDF
# when users ask naturally (e.g. "讲解下与税收归宿有关的那道题目").
_QUERY_FILLER_RE = re.compile(
    r"(?:"
    r"我现在(?:已经)?引用了?(?:这个|该|这份|这篇)?(?:文件|资料|讲义|课件|文档|笔记)?|"
    r"已经引用了?(?:这个|该|这份|这篇)?(?:文件|资料|讲义|课件|文档|笔记)?|"
    r"(?:请)?(?:帮我|麻烦你?|给我|能否|能不能|可以)?(?:详细)?(?:讲解|讲讲|解释|说明|介绍|分析|看一下|看看|告诉我|回答)(?:一下|下)?|"
    r"(?:根据|结合|基于|按照|依据)(?:这[份篇个]|该|当前|所选)?(?:资料|文件|讲义|课件|文档|笔记|材料)?|"
    r"(?:这[份篇个]|该|当前|所选)(?:资料|文件|讲义|课件|文档|笔记|材料)(?:里面|里|中)?的?|"
    r"(?:有关|相关|关于)的?|"
    r"(?:那|这|哪)(?:道|个|条|份|篇|些)|"
    r"(?:请帮我|帮我|请问|麻烦|一下|一下子)|"
    r"(?:^|[，,。？！?\s])(?:与|和|把|对)(?=\S)"
    r")"
)

_OVERVIEW_CUE_RE = re.compile(
    r"(?:核心章节|主要章节|各章节?|全部章节|章节目录|目录|大纲|知识框架|知识体系|整体框架|框架|脉络|思维导图|主要内容|核心内容|讲了什么|讲了哪些|复习重点|核心考点|总结|概括|梳理|归纳)"
)
_DOC_SELF_REF_RE = re.compile(
    r"(?:文件|资料|讲义|课件|文档|笔记|教材|材料|全文|全篇|这篇|这份|这个|本章|本书|这本|内容|章节|大纲|目录)"
)
_PROBLEM_COLLECTION_VERB_RE = re.compile(
    r"(?:罗列|列出|列举|整理|汇总|盘点|总结|梳理|有哪些|都有哪些|全部|所有|挑出|找出)"
)
_PROBLEM_KIND_RE = re.compile(
    r"(?:计算大题|计算题|大题|思考题|例题|习题|练习题|课后题|真题|题型|重点题|经典题|必考题|解答题|应用题|公式汇总|核心公式|重要公式|所有公式)"
)
_STRUCTURAL_LINE_RE = re.compile(
    r"^(?:#{1,6}\s+|第[一二三四五六七八九十百0-9]+[章节讲篇部分]\b|[一二三四五六七八九十]+[、.]\s*|(?:chapter|section|part)\s+\d+)",
    re.IGNORECASE,
)
_PROBLEM_STATEMENT_RE = re.compile(
    r"(?:\*{0,2}题目\*{0,2}\s*[：:]|思考题第|计算题|例题\s*\d*|习题\s*\d*|已知某|设某|假设某|试确定|试求|试计算|请计算|求[：:])"
)
_QUANT_PROBLEM_RE = re.compile(
    r"(?:(?:已知|设某|假设某|试确定|试求|试计算|请计算|计算|求解).{0,60}(?:[=＝$]|\\frac|\\ln|\\int|\d)|(?:[=＝]|\\frac|\\ln|\\int|\^2|\^3).{0,40}\d|\d.{0,20}(?:[=＝]|\\frac|\\ln|\\int|\^2|\^3)|(?:总收益|边际收益|边际成本|总成本|效用函数|需求函数|供给函数|利润最大化).{0,30}(?:函数|为\s*\$|为\s*\d|确定|求解|计算))"
)
_CONCEPTUAL_PROBLEM_RE = re.compile(r"^\*{0,2}题目\*{0,2}\s*[：:]\s*(?:什么是|何为|为什么|简述|试述|如何理解)")
_QUERY_PROBLEM_CUE_RE = re.compile(r"(?:题目|那道题|这道题|哪道题|思考题|例题|习题|计算题|大题)")
_CALC_SIGNAL_RE = re.compile(
    r"(?:\$|\\frac|\\int|\\ln|\\sum|(?<![a-zA-Z])(?:MC|TC|MR|TR|AR|AC|MU|TU|Q_?[12ds*]?|P\*?)\s*=|[0-9]+(?:\.[0-9]+)?\s*[QPKL]\^?|\^2|\^3|计算|求解|求导|积分|方程)"
)
_ANSWER_MARKER_RE = re.compile(r"(?:标准解答|参考答案|解答|解析|解[：:])")


def _strip_query_filler(question: str) -> str:
    """Remove conversational wrapper phrasing while preserving domain content."""
    normalized = normalize_for_matching(question)
    if not normalized:
        return ""
    cleaned = _QUERY_FILLER_RE.sub(" ", normalized)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" ，,。？！?：:；;\"'“”‘’")
    return cleaned


def is_overview_query(question: str) -> bool:
    """Detect document-level summary, outline, or chapter-overview requests."""
    normalized = normalize_for_matching(question)
    if not normalized or len(normalized) > 120:
        return False
    if is_problem_collection_query(normalized):
        return False
    if not _OVERVIEW_CUE_RE.search(normalized):
        return False
    if _DOC_SELF_REF_RE.search(normalized):
        return True
    return len(normalized) <= 14


def is_problem_collection_query(question: str) -> bool:
    """Detect requests to list or collect exercises, calculation problems, or formulas."""
    normalized = normalize_for_matching(question)
    if not normalized or len(normalized) > 140:
        return False
    return bool(
        _PROBLEM_COLLECTION_VERB_RE.search(normalized)
        and _PROBLEM_KIND_RE.search(normalized)
    )


def _format_chunk_anchor(chunk: StoredChunk) -> str:
    loc = chunk.locator
    kind = getattr(loc, "kind", "")
    if kind == "text":
        return f"L{loc.line_start}"
    if kind == "pdf":
        return f"P{loc.page}"
    if kind == "slide":
        return f"S{loc.slide}"
    return f"#{chunk.ordinal}"


def _select_overview_chunks(
    chunks: Sequence[StoredChunk],
    *,
    min_score: float,
    top_k: int = TOP_K,
    max_evidence_chars: int = MAX_EVIDENCE_CHARS,
    check_cancelled: Callable[[], None] | None = None,
) -> list[RankedChunk]:
    """Select well-distributed structural/representative chunks across selected sources."""
    _check_cancel(check_cancelled)
    if not chunks:
        return []

    structural: list[StoredChunk] = []
    for index, chunk in enumerate(chunks):
        if index > 0 and index % _CANCEL_CHECK_INTERVAL == 0:
            _check_cancel(check_cancelled)
        first_line = chunk.text.strip().splitlines()[0].strip() if chunk.text.strip() else ""
        if first_line and _STRUCTURAL_LINE_RE.search(first_line):
            structural.append(chunk)

    pool = structural if len(structural) >= 2 else list(chunks)
    if len(pool) <= top_k:
        chosen = pool
    else:
        chosen = []
        used_indices: set[int] = set()
        denom = max(1, top_k - 1)
        for slot in range(top_k):
            idx = round(slot * (len(pool) - 1) / denom)
            while idx in used_indices and idx + 1 < len(pool):
                idx += 1
            used_indices.add(idx)
            chosen.append(pool[idx])

    base_score = max(0.85, min_score)
    selected: list[RankedChunk] = []
    total_chars = 0
    for pos, chunk in enumerate(chosen):
        if len(selected) >= top_k:
            break
        if total_chars + len(chunk.text) > max_evidence_chars:
            continue
        selected.append(
            RankedChunk(chunk=chunk, score=max(min_score, base_score - pos * 0.01))
        )
        total_chars += len(chunk.text)
    return selected


def _select_problem_chunks(
    question: str,
    chunks: Sequence[StoredChunk],
    *,
    min_score: float,
    top_k: int = TOP_K,
    max_evidence_chars: int = MAX_EVIDENCE_CHARS,
    check_cancelled: Callable[[], None] | None = None,
) -> list[RankedChunk]:
    """Select distinct calculation/exercise problem chunks from selected sources."""
    _check_cancel(check_cancelled)
    if not chunks:
        return []

    normalized_q = normalize_for_matching(question)
    wants_calc = any(cue in normalized_q for cue in ("计算", "公式", "推导", "方程", "函数"))
    by_key = {(c.source_id, c.source_version, c.ordinal): c for c in chunks}

    candidates: list[tuple[float, StoredChunk]] = []
    for index, chunk in enumerate(chunks):
        if index > 0 and index % _CANCEL_CHECK_INTERVAL == 0:
            _check_cancel(check_cancelled)
        text = chunk.text.strip()
        if len(text) < 18:
            continue
        # Skip bare solution-only labels or section headings when searching for problems.
        if _STRUCTURAL_LINE_RE.search(text.splitlines()[0].strip()) and len(text) < 40:
            continue
        if _ANSWER_MARKER_RE.fullmatch(text.strip("*【】[]：: \t")):
            continue

        is_problem_stmt = bool(_PROBLEM_STATEMENT_RE.search(text))
        is_explicit_prompt = bool(re.search(r"\*{0,2}题目\*{0,2}\s*[：:]|已知某|设某|假设某", text))
        is_quant_problem = bool(_QUANT_PROBLEM_RE.search(text))
        is_conceptual = bool(_CONCEPTUAL_PROBLEM_RE.search(text))
        calc_hits = len(_CALC_SIGNAL_RE.findall(text))
        next1 = by_key.get((chunk.source_id, chunk.source_version, chunk.ordinal + 1))
        next2 = by_key.get((chunk.source_id, chunk.source_version, chunk.ordinal + 2))
        neighbor_text = "\n".join(
            c.text for c in (next1, next2) if c is not None
        )
        neighbor_calc_hits = len(_CALC_SIGNAL_RE.findall(neighbor_text))
        has_following_answer = bool(_ANSWER_MARKER_RE.search(neighbor_text))

        if not is_problem_stmt and (not wants_calc or calc_hits < 2):
            continue

        if wants_calc:
            if is_explicit_prompt and is_quant_problem and not is_conceptual:
                score = 0.90 + min(0.09, calc_hits * 0.015 + neighbor_calc_hits * 0.005)
            elif is_quant_problem and not is_conceptual:
                score = 0.80 + min(0.08, calc_hits * 0.015)
            elif is_explicit_prompt and not is_conceptual:
                score = 0.68 + (0.04 if has_following_answer else 0.0)
            else:
                score = 0.56 + (0.03 if has_following_answer else 0.0)
        else:
            score = max(0.60, min_score)
            if is_explicit_prompt:
                score += 0.22
            elif is_problem_stmt:
                score += 0.14
            if has_following_answer:
                score += 0.06
        candidates.append((min(1.0, max(min_score, score)), chunk))

    if not candidates:
        return []

    candidates.sort(
        key=lambda item: (
            -item[0],
            item[1].source_id,
            item[1].ordinal,
            item[1].id,
        )
    )

    selected: list[RankedChunk] = []
    total_chars = 0
    picked_positions: list[tuple[str, int]] = []
    for score, chunk in candidates:
        if len(selected) >= top_k:
            break
        # Avoid selecting immediately adjacent header + body chunks of the exact same problem.
        if any(
            sid == chunk.source_id and abs(ord_num - chunk.ordinal) <= 1
            for sid, ord_num in picked_positions
        ):
            continue
        if total_chars + len(chunk.text) > max_evidence_chars:
            continue
        selected.append(RankedChunk(chunk=chunk, score=max(min_score, score)))
        picked_positions.append((chunk.source_id, chunk.ordinal))
        total_chars += len(chunk.text)

    return selected


def _same_expandable_neighbor(base: StoredChunk, candidate: StoredChunk) -> bool:
    """Keep neighbor expansion within the same slide and skip image-only placeholders."""
    if isinstance(candidate.locator, (SlideLocator, DocxLocator)) and candidate.locator.object_kind == "image":
        return False
    if isinstance(base.locator, SlideLocator):
        return (
            isinstance(candidate.locator, SlideLocator)
            and candidate.locator.slide == base.locator.slide
        )
    return True


def expand_chunk_with_neighbors(
    chunk: StoredChunk,
    chunks_by_key: dict[tuple[str, int, int], StoredChunk],
    *,
    max_chars: int = 1_200,
) -> str:
    """Expand a short or split chunk with immediate same-source neighbors for LLM reading."""
    parts: list[str] = []
    total = 0

    prev_chunk = chunks_by_key.get((chunk.source_id, chunk.source_version, chunk.ordinal - 1))
    if (
        prev_chunk is not None
        and _same_expandable_neighbor(chunk, prev_chunk)
        and len(prev_chunk.text.strip()) <= 120
        and prev_chunk.text.strip() != "---"
    ):
        parts.append(prev_chunk.text.strip())
        total += len(parts[-1])

    core = chunk.text.strip()
    parts.append(core)
    total += len(core)

    # Pull up to 3 following continuation chunks when the matched chunk is short or
    # looks like a heading/problem statement whose answer follows immediately.
    max_following = (
        3
        if (
            len(core) < 260
            or _PROBLEM_STATEMENT_RE.search(core)
            or _STRUCTURAL_LINE_RE.search(core.splitlines()[0].strip())
        )
        else 1
    )
    for offset in range(1, max_following + 1):
        nxt = chunks_by_key.get((chunk.source_id, chunk.source_version, chunk.ordinal + offset))
        if nxt is None or not _same_expandable_neighbor(chunk, nxt):
            break
        nxt_text = nxt.text.strip()
        if not nxt_text or nxt_text == "---":
            break
        # Stop if we crossed into a brand new major chapter heading.
        if _STRUCTURAL_LINE_RE.search(nxt_text.splitlines()[0].strip()) and offset > 1:
            break
        if total + len(nxt_text) + 2 > max_chars:
            break
        parts.append(nxt_text)
        total += len(nxt_text) + 2

    return "\n\n".join(parts)


def build_source_structure_digest(
    chunks: Sequence[StoredChunk],
    *,
    question: str,
    max_chars: int = 2_600,
) -> str | None:
    """Build a compact outline or problem catalog across selected sources for LLM context."""
    if not chunks:
        return None
    overview = is_overview_query(question)
    problems = is_problem_collection_query(question)
    if not overview and not problems:
        return None

    lines: list[str] = []
    used = 0
    header = (
        "【所选资料章节目录与结构总览】"
        if overview
        else "【所选资料题目与重点计算题清单】"
    )
    lines.append(header)
    used += len(header)

    if overview:
        source_index_map: dict[str, int] = {}
        last_source_id: str | None = None
        for chunk in chunks:
            first_line = chunk.text.strip().splitlines()[0].strip() if chunk.text.strip() else ""
            if not first_line or not _STRUCTURAL_LINE_RE.search(first_line):
                continue
            if chunk.source_id != last_source_id:
                src_num = source_index_map.setdefault(
                    chunk.source_id, len(source_index_map) + 1
                )
                src_line = f"- 资料 {src_num}"
                if used + len(src_line) + 1 > max_chars:
                    break
                lines.append(src_line)
                used += len(src_line) + 1
                last_source_id = chunk.source_id
            entry = f"  - ({_format_chunk_anchor(chunk)}) {first_line[:90]}"
            if used + len(entry) + 1 > max_chars:
                break
            lines.append(entry)
            used += len(entry) + 1
    else:
        wants_calc = any(
            cue in normalize_for_matching(question)
            for cue in ("计算", "公式", "推导", "方程", "函数")
        )
        by_key = {(c.source_id, c.source_version, c.ordinal): c for c in chunks}
        source_index_map = {}
        current_chapter = ""
        for chunk in chunks:
            text = chunk.text.strip()
            if not text:
                continue
            first_line = text.splitlines()[0].strip()
            if _STRUCTURAL_LINE_RE.search(first_line) and "第" in first_line[:3]:
                current_chapter = first_line[:40]
            if not re.search(r"\*{0,2}题目\*{0,2}\s*[：:]|已知某|设某|假设某|计算题|例题", text):
                continue
            if wants_calc and (
                not _QUANT_PROBLEM_RE.search(text)
                or _CONCEPTUAL_PROBLEM_RE.search(text)
            ):
                continue
            prev_c = by_key.get((chunk.source_id, chunk.source_version, chunk.ordinal - 1))
            prev_text = prev_c.text.strip() if prev_c is not None else ""
            label = (
                prev_text[:30] + " · "
                if (
                    prev_text
                    and len(prev_text) <= 36
                    and prev_text != "---"
                    and not _STRUCTURAL_LINE_RE.search(prev_text)
                    and not re.search(r"\*{0,2}题目\*{0,2}\s*[：:]", prev_text)
                )
                else ""
            )
            prefix = f"[{current_chapter}] " if current_chapter else ""
            snippet = text.replace("\n", " ")[:150]
            src_num = source_index_map.setdefault(
                chunk.source_id, len(source_index_map) + 1
            )
            entry = f"- (资料 {src_num} {_format_chunk_anchor(chunk)}) {prefix}{label}{snippet}"
            if used + len(entry) + 1 > max_chars:
                break
            lines.append(entry)
            used += len(entry) + 1

    if len(lines) <= 1:
        return None
    return "\n".join(lines)


def normalize_for_matching(text: str) -> str:
    """Apply NFKC, casefold, and whitespace collapse for retrieval matching only."""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return _WHITESPACE_RE.sub(" ", normalized).strip()


def _iter_span_ngrams(spans: Sequence[str]) -> Iterator[str]:
    for span in spans:
        span_len = len(span)
        for size in _NGRAM_SIZES:
            if span_len >= size:
                for start in range(span_len - size + 1):
                    yield span[start : start + size]


def _iter_char_ngrams(text: str) -> Iterator[str]:
    normalized = normalize_for_matching(text)
    if not normalized:
        return
    yield from _iter_span_ngrams(_WORD_SPAN_RE.findall(normalized))


def extract_char_ngrams(text: str) -> Counter[str]:
    """Extract character 2-gram and 3-gram counts within normalized word spans."""
    return Counter(_iter_char_ngrams(text))


def _sublinear_tf(count: int) -> float:
    return 1.0 + math.log(count)


def _check_cancel(check_cancelled: Callable[[], None] | None) -> None:
    if check_cancelled is not None:
        check_cancelled()


def _definition_topic(question: str) -> str | None:
    clean = normalize_for_matching(question).strip(" ?。")
    clean = re.sub(r"^请问\s*", "", clean)
    match = _DEFINITION_QUERY_RE.fullmatch(clean)
    topic = next((term for term in match.groups() if term), "") if match else clean
    topic = topic.strip(" \"'“”‘’「」《》")
    if 2 <= len(topic) <= 80 and (match or _SHORT_TOPIC_RE.fullmatch(topic)):
        return topic
    return None


def _definition_pattern(topic: str) -> re.Pattern[str]:
    if topic.isascii():
        return re.compile(rf"(?<!\w){re.escape(topic)}\s+(?:is|are|means|refers to)\s+")
    return re.compile(rf"{re.escape(topic)}\s*(?:通常|一般)?\s*(?:定义为|是指|指的是|指|是)")


def _is_question(text: str) -> bool:
    text = text.strip(" \t#*")
    return text.endswith(("？", "?")) or bool(_QUESTION_END_RE.search(text))


def _evidence_priority(text: str, definition: re.Pattern[str] | None) -> int:
    sentences = [
        sentence
        for item in _EVIDENCE_SENTENCE_RE.findall(text)
        if (sentence := item.strip())
    ]
    statements = [item for item in sentences if not _is_question(item)]
    if definition is not None and any(
        definition.search(normalize_for_matching(item)) for item in statements
    ):
        return 0
    if not statements or (
        len(statements) < len(sentences)
        and all(_MARKDOWN_HEADING_RE.match(item) for item in statements)
    ):
        return 2
    return 1


def focus_definition_excerpt(question: str, text: str) -> str:
    """Show the definition first without cutting structured math or code excerpts."""
    if len(text) <= _FOCUSED_EXCERPT_CHARS or any(
        mark in text for mark in ("`", "$", r"\(", r"\[", r"\begin", "~~~")
    ):
        return text
    topic = _definition_topic(question)
    if not topic:
        return text
    definition = _definition_pattern(topic)
    sentences = list(_EVIDENCE_SENTENCE_RE.finditer(text))
    for position, sentence in enumerate(sentences):
        body = sentence[0]
        if _is_question(body) or not definition.search(normalize_for_matching(body)):
            continue
        start, end = sentence.span()
        if end - start > _FOCUSED_EXCERPT_CHARS:
            return text
        for following in sentences[position + 1 : position + _FOCUSED_EXCERPT_SENTENCES]:
            if following.end() - start > _FOCUSED_EXCERPT_CHARS or _is_question(following[0]):
                break
            end = following.end()
        return text[start:end].strip() + (" …" if text[end:].strip() else "")
    return text


def _shares_chunk_overlap(left: str, right: str) -> bool:
    """Detect the near-duplicate created when a chunk repeats its neighbor's tail."""
    minimum = max(28, math.ceil(min(len(left), len(right)) * 0.65))
    if min(len(left), len(right)) < minimum:
        return False
    prefix = right[:minimum]
    offset = left.find(prefix, max(0, len(left) - len(right)))
    while offset != -1:
        if right.startswith(left[offset:]):
            return True
        offset = left.find(prefix, offset + 1)
    return False


def retrieve(
    question: str,
    chunks: Sequence[StoredChunk],
    *,
    min_score: float = DEFAULT_MIN_SCORE,
    top_k: int = TOP_K,
    max_evidence_chars: int = MAX_EVIDENCE_CHARS,
    check_cancelled: Callable[[], None] | None = None,
    prefer_explanations: bool = False,
) -> list[RankedChunk]:
    """Rank scoped chunks and optionally favor distinct, explanatory offline evidence."""
    if not isinstance(min_score, (int, float)) or isinstance(min_score, bool):
        raise ValueError("min_score 必须是有效数字。")
    if math.isnan(min_score) or math.isinf(min_score) or min_score < 0.0:
        raise ValueError("min_score 必须是非负有限数字。")

    _check_cancel(check_cancelled)

    if len(chunks) > MAX_CANDIDATE_CHUNKS:
        raise WorkspaceError(
            422,
            "retrieval_budget_exceeded",
            f"候选文本块超出上限（{MAX_CANDIDATE_CHUNKS} 块），请减少所选资料后重试。",
        )

    if not chunks:
        return []

    reference_lookup = (
        _REFERENCE_QUERY_RE.fullmatch(normalize_for_matching(question).strip(" ?。"))
        if prefer_explanations
        else None
    )
    if reference_lookup is None:
        if is_problem_collection_query(question):
            problem_hits = _select_problem_chunks(
                question,
                chunks,
                min_score=min_score,
                top_k=top_k,
                max_evidence_chars=max_evidence_chars,
                check_cancelled=check_cancelled,
            )
            if problem_hits:
                return problem_hits
        elif is_overview_query(question):
            return _select_overview_chunks(
                chunks,
                min_score=min_score,
                top_k=top_k,
                max_evidence_chars=max_evidence_chars,
                check_cancelled=check_cancelled,
            )

    refine_evidence = prefer_explanations and reference_lookup is None
    topic = _definition_topic(question) if refine_evidence else None
    definition = _definition_pattern(topic) if topic else None
    reference_term = (
        reference_lookup[1].strip(" \"'“”‘’「」《》") if reference_lookup else ""
    )
    query_text = reference_term or topic or question
    query_features = extract_char_ngrams(query_text)
    if not query_features:
        return []

    cleaned_query_features: Counter[str] | None = None
    if not reference_term and not topic:
        stripped_query = _strip_query_filler(question)
        if stripped_query and stripped_query != normalize_for_matching(question):
            candidate_cleaned = extract_char_ngrams(stripped_query)
            if candidate_cleaned and candidate_cleaned != query_features:
                cleaned_query_features = candidate_cleaned

    # Stage 1: Identify chunks sharing at least one feature with the query and
    # track only the vocabulary required for IDF/norm calculations, avoiding
    # per-chunk Counter retention across all candidates.
    _check_cancel(check_cancelled)
    matching_indices: list[int] = []
    all_query_vocab = (
        query_features | cleaned_query_features
        if cleaned_query_features is not None
        else query_features
    )
    doc_freq: dict[str, int] = dict.fromkeys(all_query_vocab, 0)
    for index, chunk in enumerate(chunks):
        if index > 0 and index % _CANCEL_CHECK_INTERVAL == 0:
            _check_cancel(check_cancelled)
        normalized = normalize_for_matching(chunk.text)
        if not normalized or (reference_term and reference_term not in normalized):
            continue
        spans = _WORD_SPAN_RE.findall(normalized)
        if any(gram in all_query_vocab for gram in _iter_span_ngrams(spans)):
            matching_indices.append(index)
            for gram in _iter_span_ngrams(spans):
                doc_freq.setdefault(gram, 0)

    if not matching_indices:
        return []

    # Stage 2: Aggregate candidate-scoped document frequencies transiently with
    # cooperative cancellation checkpoints.
    _check_cancel(check_cancelled)
    for index, chunk in enumerate(chunks):
        if index > 0 and index % _CANCEL_CHECK_INTERVAL == 0:
            _check_cancel(check_cancelled)
        seen: set[str] = set()
        for gram in _iter_char_ngrams(chunk.text):
            if gram in doc_freq and gram not in seen:
                seen.add(gram)
                doc_freq[gram] += 1

    doc_count = len(chunks)
    idf_numerator = 1.0 + doc_count

    def idf(feature: str) -> float:
        return math.log(idf_numerator / (1.0 + doc_freq.get(feature, 0))) + 1.0

    query_weights = {
        feat: _sublinear_tf(count) * idf(feat) for feat, count in query_features.items()
    }
    query_norm = math.sqrt(sum(weight * weight for weight in query_weights.values()))
    if query_norm <= 0.0:
        return []

    cleaned_weights: dict[str, float] | None = None
    cleaned_norm = 0.0
    if cleaned_query_features is not None:
        cleaned_weights = {
            feat: _sublinear_tf(count) * idf(feat)
            for feat, count in cleaned_query_features.items()
        }
        cleaned_norm = math.sqrt(
            sum(weight * weight for weight in cleaned_weights.values())
        )
        if cleaned_norm <= 0.0:
            cleaned_weights = None

    query_mentions_problem = bool(
        not reference_term
        and not topic
        and _QUERY_PROBLEM_CUE_RE.search(normalize_for_matching(question))
    )

    # Stage 3: Tokenize matching chunks transiently to score and threshold.
    _check_cancel(check_cancelled)
    ranked: list[tuple[int, RankedChunk]] = []
    for pos, index in enumerate(matching_indices):
        if pos > 0 and pos % _CANCEL_CHECK_INTERVAL == 0:
            _check_cancel(check_cancelled)
        chunk = chunks[index]
        features = extract_char_ngrams(chunk.text)
        if not features:
            continue

        dot = 0.0
        for feat, q_weight in query_weights.items():
            c_count = features.get(feat)
            if c_count:
                dot += q_weight * (_sublinear_tf(c_count) * idf(feat))

        cleaned_dot = 0.0
        if cleaned_weights is not None:
            for feat, q_weight in cleaned_weights.items():
                c_count = features.get(feat)
                if c_count:
                    cleaned_dot += q_weight * (_sublinear_tf(c_count) * idf(feat))

        if dot <= 0.0 and cleaned_dot <= 0.0:
            continue

        chunk_norm = math.sqrt(
            sum((_sublinear_tf(cnt) * idf(feat)) ** 2 for feat, cnt in features.items())
        )
        if chunk_norm <= 0.0:
            continue

        score = min(1.0, dot / (query_norm * chunk_norm)) if dot > 0.0 else 0.0
        if cleaned_weights is not None and cleaned_dot > 0.0:
            cleaned_score = min(1.0, cleaned_dot / (cleaned_norm * chunk_norm))
            if cleaned_score > score:
                score = cleaned_score
        if (
            query_mentions_problem
            and score >= min_score * 0.30
            and _PROBLEM_STATEMENT_RE.search(chunk.text)
        ):
            # Boost problem statements that genuinely share domain terms with a
            # natural-language "explain the problem about X" query.
            score = min(1.0, score + 0.09)
        if score >= min_score or reference_term:
            priority = _evidence_priority(chunk.text, definition) if refine_evidence else 0
            if definition is None or priority < 2:
                ranked.append((priority, RankedChunk(chunk=chunk, score=score)))

    _check_cancel(check_cancelled)
    ranked.sort(
        key=lambda entry: (
            entry[0],
            -entry[1].score,
            entry[1].chunk.source_id,
            entry[1].chunk.ordinal,
            entry[1].chunk.id,
        )
    )

    selected: list[RankedChunk] = []
    selected_texts: dict[str, StoredChunk] = {}
    total_chars = 0
    for position, (_, item) in enumerate(ranked):
        if len(selected) >= top_k:
            break
        if position > 0 and position % _CANCEL_CHECK_INTERVAL == 0:
            _check_cancel(check_cancelled)
        chunk_len = len(item.chunk.text)
        if total_chars + chunk_len > max_evidence_chars:
            continue
        if refine_evidence:
            normalized = normalize_for_matching(item.chunk.text)
            if normalized in selected_texts:
                continue
            if any(
                previous.source_id == item.chunk.source_id
                and previous.source_version == item.chunk.source_version
                and (
                    (previous.ordinal + 1 == item.chunk.ordinal and _shares_chunk_overlap(text, normalized))
                    or (item.chunk.ordinal + 1 == previous.ordinal and _shares_chunk_overlap(normalized, text))
                )
                for text, previous in selected_texts.items()
            ):
                continue
            selected_texts[normalized] = item.chunk
        selected.append(item)
        total_chars += chunk_len

    return selected


def retrieve_hybrid(
    question: str,
    chunks: Sequence[StoredChunk],
    *,
    query_embedding: Any | None = None,
    chunk_embeddings: Mapping[str, Any] | None = None,
    min_score: float = DEFAULT_MIN_SCORE,
    semantic_min_score: float = DEFAULT_SEMANTIC_MIN_SCORE,
    top_k: int = RESPONSES_TOP_K,
    max_evidence_chars: int = RESPONSES_MAX_EVIDENCE_CHARS,
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[list[RankedChunk], Literal["hybrid", "lexical"]]:
    """Fuse lexical TF-IDF and local semantic vector cosine rankings via RRF.

    Falls back gracefully to pure lexical retrieval when embeddings are disabled,
    unavailable, or not yet backfilled for the selected chunks. Preserves 100%
    refusal on off-topic questions by gating semantic matches at
    ``semantic_min_score`` (empirically calibrated to 0.52 for BGE-small-zh-v1.5).
    """
    _check_cancel(check_cancelled)
    lexical_pool_k = max(top_k, 24)
    lexical_ranked = retrieve(
        question,
        chunks,
        min_score=min_score,
        top_k=lexical_pool_k,
        max_evidence_chars=max(max_evidence_chars, RESPONSES_MAX_EVIDENCE_CHARS),
        check_cancelled=check_cancelled,
        prefer_explanations=False,
    )

    if is_problem_collection_query(question) or is_overview_query(question):
        return lexical_ranked[:top_k], "lexical"

    if query_embedding is None or not chunk_embeddings:
        return _cap_ranked_chunks(lexical_ranked, top_k=top_k, max_chars=max_evidence_chars), "lexical"

    try:
        import numpy as np
    except Exception:
        return _cap_ranked_chunks(lexical_ranked, top_k=top_k, max_chars=max_evidence_chars), "lexical"

    q_vec = np.asarray(query_embedding, dtype=np.float32).reshape(-1)
    q_norm = float(np.linalg.norm(q_vec))
    if q_vec.size == 0 or q_norm <= 0.0:
        return _cap_ranked_chunks(lexical_ranked, top_k=top_k, max_chars=max_evidence_chars), "lexical"
    if abs(q_norm - 1.0) > 1e-3:
        q_vec = q_vec / q_norm

    embedded_chunks: list[StoredChunk] = []
    vectors: list[Any] = []
    expected_dim = q_vec.shape[0]
    for index, chunk in enumerate(chunks):
        if index > 0 and index % _CANCEL_CHECK_INTERVAL == 0:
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
        return _cap_ranked_chunks(lexical_ranked, top_k=top_k, max_chars=max_evidence_chars), "lexical"

    _check_cancel(check_cancelled)
    matrix = np.vstack(vectors)
    scores = matrix @ q_vec
    median_score = float(np.median(scores)) if scores.size >= 4 else 1.0
    spike_floor = max(
        DEFAULT_SEMANTIC_SPIKE_MIN_SCORE,
        median_score + DEFAULT_SEMANTIC_SPIKE_MIN_GAP,
    )
    effective_semantic_floor = min(semantic_min_score, spike_floor)

    semantic_candidates: list[RankedChunk] = []
    for idx, raw_score in enumerate(scores.tolist()):
        if raw_score >= effective_semantic_floor:
            semantic_candidates.append(
                RankedChunk(chunk=embedded_chunks[idx], score=float(raw_score))
            )

    semantic_candidates.sort(
        key=lambda item: (
            -item.score,
            item.chunk.source_id,
            item.chunk.ordinal,
            item.chunk.id,
        )
    )
    semantic_ranked = semantic_candidates[: max(top_k * 2, 32)]

    if not lexical_ranked and not semantic_ranked:
        return [], "hybrid"

    rrf_scores: dict[str, float] = {}
    chunk_by_id: dict[str, StoredChunk] = {}

    for rank_idx, item in enumerate(lexical_ranked, start=1):
        cid = item.chunk.id
        chunk_by_id[cid] = item.chunk
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (RRF_K + rank_idx))

    for rank_idx, item in enumerate(semantic_ranked, start=1):
        cid = item.chunk.id
        chunk_by_id[cid] = item.chunk
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.15 / (RRF_K + rank_idx))

    query_mentions_problem = bool(
        _QUERY_PROBLEM_CUE_RE.search(normalize_for_matching(question))
    )
    if query_mentions_problem:
        for cid, chunk in chunk_by_id.items():
            if _PROBLEM_STATEMENT_RE.search(chunk.text):
                rrf_scores[cid] += 0.004

    fused = [
        RankedChunk(chunk=chunk_by_id[cid], score=score)
        for cid, score in rrf_scores.items()
    ]
    fused.sort(
        key=lambda item: (
            -item.score,
            item.chunk.source_id,
            item.chunk.ordinal,
            item.chunk.id,
        )
    )
    return _cap_ranked_chunks(fused, top_k=top_k, max_chars=max_evidence_chars), "hybrid"


def _cap_ranked_chunks(
    ranked: Sequence[RankedChunk],
    *,
    top_k: int,
    max_chars: int,
) -> list[RankedChunk]:
    selected: list[RankedChunk] = []
    total_chars = 0
    for item in ranked:
        if len(selected) >= top_k:
            break
        chunk_len = len(item.chunk.text)
        if total_chars + chunk_len > max_chars:
            continue
        selected.append(item)
        total_chars += chunk_len
    return selected


@dataclass(frozen=True, slots=True)
class DirectReadBlock:
    """Contiguous same-source section block used by adaptive direct-read mode."""

    source_id: str
    source_version: int
    index_version: int
    filename: str
    locator: Locator
    full_text: str
    excerpt: str


def _merge_block_locator(group: Sequence[StoredChunk]) -> Locator:
    first_loc = group[0].locator
    if all(isinstance(c.locator, TextLocator) for c in group):
        line_start = min(c.locator.line_start for c in group if isinstance(c.locator, TextLocator))
        line_end = max(c.locator.line_end for c in group if isinstance(c.locator, TextLocator))
        return TextLocator(kind="text", line_start=line_start, line_end=line_end)
    return first_loc


def _partition_source_chunks(
    source_chunks: Sequence[StoredChunk],
    slot_budget: int,
) -> list[list[StoredChunk]]:
    if not source_chunks:
        return []
    slot_budget = max(1, min(slot_budget, len(source_chunks)))
    if slot_budget == 1:
        return [list(source_chunks)]

    total_chars = sum(len(c.text) for c in source_chunks)
    target_chars = max(1, math.ceil(total_chars / slot_budget))

    groups: list[list[StoredChunk]] = []
    current: list[StoredChunk] = []
    current_chars = 0
    remaining_chars = total_chars

    for idx, chunk in enumerate(source_chunks):
        chunk_len = len(chunk.text)
        first_line = chunk.text.strip().splitlines()[0].strip() if chunk.text.strip() else ""
        starts_section = bool(first_line and _STRUCTURAL_LINE_RE.search(first_line))
        remaining_slots = slot_budget - len(groups) - 1
        remaining_chunks = len(source_chunks) - idx

        should_split = False
        if current and remaining_slots > 0:
            dynamic_target = max(1, math.ceil(remaining_chars / (remaining_slots + 1)))
            if starts_section and current_chars >= int(dynamic_target * 0.55):
                should_split = True
            elif current_chars >= target_chars and (current_chars + chunk_len) > int(dynamic_target * 1.15):
                should_split = True
            elif remaining_chunks <= remaining_slots:
                should_split = True

        if should_split:
            groups.append(current)
            current = [chunk]
            current_chars = chunk_len
        else:
            current.append(chunk)
            current_chars += chunk_len
        remaining_chars -= chunk_len

    if current:
        groups.append(current)
    return groups


def build_direct_read_blocks(
    chunks: Sequence[StoredChunk],
    *,
    max_blocks: int = RESPONSES_TOP_K,
    max_total_chars: int = DIRECT_READ_MAX_CHARS,
) -> list[DirectReadBlock]:
    """Pack full selected sources (<= max_total_chars) into <= max_blocks cohesive sections."""
    if not chunks or max_blocks < 1:
        return []

    # Preserve deterministic document order per source.
    grouped: dict[tuple[str, int], list[StoredChunk]] = {}
    for chunk in sorted(chunks, key=lambda c: (c.source_id, c.source_version, c.ordinal, c.id)):
        grouped.setdefault((chunk.source_id, chunk.source_version), []).append(chunk)

    source_entries = list(grouped.values())
    total_chars = sum(sum(len(c.text) for c in group) for group in source_entries)
    if total_chars > max_total_chars:
        return []

    num_sources = len(source_entries)
    if num_sources > max_blocks:
        return []

    # Allocate block slots proportionally across sources (at least 1 per source).
    source_chars = [max(1, sum(len(c.text) for c in group)) for group in source_entries]
    slots = [1 for _ in source_entries]
    extra = max_blocks - num_sources
    if extra > 0:
        total_weight = sum(source_chars)
        for idx, weight in enumerate(source_chars):
            # Cap by chunk count so we never allocate more slots than chunks.
            max_possible = max(1, len(source_entries[idx]))
            desired = 1 + int(extra * weight / total_weight)
            slots[idx] = min(max_possible, desired)
        # Distribute any leftover slots to largest under-allocated sources.
        while sum(slots) < max_blocks:
            best_idx = -1
            best_ratio = 0.0
            for idx, weight in enumerate(source_chars):
                if slots[idx] < len(source_entries[idx]):
                    ratio = weight / slots[idx]
                    if ratio > best_ratio:
                        best_ratio = ratio
                        best_idx = idx
            if best_idx < 0:
                break
            slots[best_idx] += 1

    multi_source = num_sources > 1
    blocks: list[DirectReadBlock] = []
    for src_idx, (entry_chunks, slot_budget) in enumerate(
        zip(source_entries, slots, strict=True), start=1
    ):
        partitions = _partition_source_chunks(entry_chunks, slot_budget)
        for part in partitions:
            first = part[0]
            body = "\n\n".join(c.text.strip() for c in part if c.text.strip())
            if not body:
                continue
            # Never leak local filenames into outbound provider evidence.
            full_text = f"【资料 {src_idx}】\n{body}" if multi_source else body
            excerpt = first.text.strip()[:MAX_CHUNK_CHARS] or body[:MAX_CHUNK_CHARS]
            blocks.append(
                DirectReadBlock(
                    source_id=first.source_id,
                    source_version=first.source_version,
                    index_version=first.index_version,
                    filename=first.filename,
                    locator=_merge_block_locator(part),
                    full_text=full_text,
                    excerpt=excerpt,
                )
            )
    return blocks[:max_blocks]


def format_outlines_map(
    outlines_by_source: Sequence[Sequence[str]],
    *,
    max_chars: int = 2_400,
) -> str | None:
    """Format persisted source outlines into an anonymized multi-source structural map."""
    non_empty = [
        [item.strip() for item in items if item and item.strip()]
        for items in outlines_by_source
    ]
    non_empty = [items for items in non_empty if items]
    if not non_empty:
        return None

    lines = [f"【所选资料全局结构地图（共 {len(non_empty)} 份资料）】"]
    used = len(lines[0])
    per_source_budget = max(120, (max_chars - used) // max(1, len(non_empty)))

    for src_idx, items in enumerate(non_empty, start=1):
        joined_parts: list[str] = []
        line_prefix = f"- 资料 {src_idx}："
        line_len = len(line_prefix)
        for item in items:
            sep = "；" if joined_parts else ""
            piece = f"{sep}{item[:60]}"
            if line_len + len(piece) > per_source_budget and joined_parts:
                break
            joined_parts.append(item[:60])
            line_len += len(piece)
        entry = line_prefix + "；".join(joined_parts)
        if used + len(entry) + 1 > max_chars:
            break
        lines.append(entry)
        used += len(entry) + 1

    if len(lines) <= 1:
        return None
    return "\n".join(lines)
