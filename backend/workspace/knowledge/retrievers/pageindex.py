"""PageIndex hierarchical outline-tree retriever for on-demand chapter reading."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..contracts import (
    MAX_CHUNK_CHARS,
    RESPONSES_MAX_EVIDENCE_CHARS,
    RESPONSES_TOP_K,
    StoredChunk,
)
from ..retrieval import (
    DirectReadBlock,
    _merge_block_locator,
    _strip_query_filler,
    normalize_for_matching,
)

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", re.IGNORECASE)
MAX_SELECTED_NODES = 5
MAX_TREE_PROMPT_CHARS = 4_500


@dataclass(frozen=True, slots=True)
class PageIndexNode:
    """Single hierarchical chapter/section node in a source's PageIndex tree."""

    source_id: str
    source_version: int
    filename: str
    node_id: str
    global_id: str
    level: int
    title: str
    chunk_start: int
    chunk_end: int
    char_count: int
    summary: str
    locator_hint: str


@dataclass(frozen=True, slots=True)
class PageIndexResult:
    """Output of PageIndex retrieval: full contiguous section blocks + matched node titles."""

    blocks: list[DirectReadBlock]
    selected_nodes: list[PageIndexNode]


def _locator_hint_from_dict(loc: Mapping[str, Any] | None) -> str:
    if not isinstance(loc, Mapping):
        return ""
    kind = loc.get("kind")
    if kind == "pdf" and isinstance(loc.get("page"), int):
        return f"P{loc['page']}"
    if kind == "text" and isinstance(loc.get("line_start"), int):
        return f"L{loc['line_start']}"
    if kind == "slide" and isinstance(loc.get("slide"), int):
        return f"Slide {loc['slide']}"
    if kind == "spreadsheet" and isinstance(loc.get("sheet"), str):
        return f"表:{loc['sheet']}"
    return ""


def build_outline_tree_nodes(
    outlines_by_source: Mapping[str, tuple[int, list[dict[str, Any]]]],
    chunks_by_source: Mapping[str, list[StoredChunk]],
) -> list[PageIndexNode]:
    """Build normalized PageIndex tree nodes across selected sources (compatible with legacy flat outlines)."""
    nodes: list[PageIndexNode] = []
    source_ids = sorted(chunks_by_source.keys())
    for src_idx, sid in enumerate(source_ids, start=1):
        src_chunks = chunks_by_source.get(sid) or []
        if not src_chunks:
            continue
        src_chunks_sorted = sorted(src_chunks, key=lambda c: c.ordinal)
        last_ord = src_chunks_sorted[-1].ordinal
        src_ver = src_chunks_sorted[0].source_version
        filename = src_chunks_sorted[0].filename
        by_ord = {c.ordinal: c for c in src_chunks_sorted}

        raw_entry = outlines_by_source.get(sid)
        raw_items = raw_entry[1] if raw_entry is not None else []
        if not raw_items:
            continue

        for idx, item in enumerate(raw_items):
            if not isinstance(item, Mapping):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            start_ord = int(item.get("chunk_start") or item.get("ordinal") or 1)
            if "chunk_end" in item and isinstance(item["chunk_end"], int):
                end_ord = max(start_ord, int(item["chunk_end"]))
            elif idx + 1 < len(raw_items):
                next_ord = int(raw_items[idx + 1].get("chunk_start") or raw_items[idx + 1].get("ordinal") or start_ord)
                end_ord = max(start_ord, next_ord - 1)
            else:
                end_ord = max(start_ord, last_ord)

            span_chunks = [by_ord[o] for o in range(start_ord, end_ord + 1) if o in by_ord]
            char_count = (
                int(item["char_count"])
                if isinstance(item.get("char_count"), int)
                else sum(len(c.text) for c in span_chunks)
            )
            summary = str(item.get("summary") or "").strip()
            if not summary and span_chunks:
                summary = span_chunks[0].text[:120].replace("\n", " ")
            node_id = str(item.get("node_id") or f"N{idx + 1}")
            global_id = f"D{src_idx}.{node_id}"
            level = int(item.get("level") or 1)
            nodes.append(
                PageIndexNode(
                    source_id=sid,
                    source_version=src_ver,
                    filename=filename,
                    node_id=node_id,
                    global_id=global_id,
                    level=max(1, min(4, level)),
                    title=title,
                    chunk_start=start_ord,
                    chunk_end=end_ord,
                    char_count=char_count,
                    summary=summary,
                    locator_hint=_locator_hint_from_dict(item.get("locator")),
                )
            )
    return nodes


def format_pageindex_tree_for_prompt(
    nodes: Sequence[PageIndexNode], *, max_chars: int = MAX_TREE_PROMPT_CHARS
) -> str:
    """Format hierarchical directory tree for LLM node-routing, preserving L1/L2 backbone cleanly."""
    header = "【资料目录树（PageIndex）】"
    formatted: list[str] = []
    for node in nodes:
        indent = "  " * (node.level - 1)
        loc = f" [{node.locator_hint}]" if node.locator_hint else ""
        summary_part = f" — {node.summary[:70]}" if node.summary else ""
        formatted.append(
            f"{indent}- ({node.global_id}) {node.title}{loc} ({node.char_count}字){summary_part}"
        )

    total_chars = len(header) + sum(len(line) + 1 for line in formatted)
    if total_chars <= max_chars:
        return "\n".join([header, *formatted])

    # Reserve budget for L1/L2 backbone across the ENTIRE document so deep chapters are never cut off
    backbone_indices = {
        idx for idx, node in enumerate(nodes) if node.level <= 2
    }
    used = len(header)
    kept_indices: set[int] = set()
    for idx in range(len(nodes)):
        if idx in backbone_indices:
            cost = len(formatted[idx]) + 1
            if used + cost <= max_chars:
                kept_indices.add(idx)
                used += cost
    # Fill remaining budget with L3+ leaf entries in original order
    for idx in range(len(nodes)):
        if idx in kept_indices:
            continue
        cost = len(formatted[idx]) + 1
        if used + cost <= max_chars:
            kept_indices.add(idx)
            used += cost

    lines = [header, *(formatted[idx] for idx in range(len(nodes)) if idx in kept_indices)]
    return "\n".join(lines)


def _score_nodes_deterministic(
    question: str,
    nodes: Sequence[PageIndexNode],
    chunks_by_source: Mapping[str, list[StoredChunk]],
) -> list[tuple[float, PageIndexNode]]:
    """Score PageIndex nodes deterministically using title, summary, and section body cues."""
    cleaned_q = _strip_query_filler(question) or normalize_for_matching(question)
    q_norm = normalize_for_matching(cleaned_q)
    tokens = [tok.lower() for tok in _TOKEN_RE.findall(q_norm)]
    # Add 2-char CJK bigrams for fine Chinese matching without external tokenizers.
    bigrams: set[str] = set()
    for tok in tokens:
        if len(tok) >= 2 and all("\u4e00" <= ch <= "\u9fff" for ch in tok):
            for i in range(len(tok) - 1):
                bigrams.add(tok[i : i + 2])
    query_terms = set(tokens) | bigrams
    if not query_terms:
        return []

    scored: list[tuple[float, PageIndexNode]] = []
    for node in nodes:
        title_norm = normalize_for_matching(node.title).lower()
        summary_norm = normalize_for_matching(node.summary).lower()
        score = 0.0
        for term in query_terms:
            if term in title_norm:
                score += 3.0 if len(term) >= 3 else 1.8
            elif term in summary_norm:
                score += 1.2 if len(term) >= 3 else 0.7

        # Lightweight peek at section chunks so body-only technical terms still locate the right chapter.
        src_chunks = chunks_by_source.get(node.source_id) or []
        body_hits = 0
        for ch in src_chunks:
            if node.chunk_start <= ch.ordinal <= node.chunk_end:
                low = ch.text.lower()
                for term in tokens:
                    if term in low:
                        body_hits += 1
        if body_hits:
            score += min(4.0, body_hits * 0.45)

        if score > 0.0:
            scored.append((score, node))

    scored.sort(key=lambda item: (-item[0], item[1].source_id, item[1].chunk_start))
    return scored


async def select_pageindex_nodes_with_llm(
    question: str,
    nodes: Sequence[PageIndexNode],
    *,
    hub_runtime: Any,
    model_id: str,
    max_nodes: int = MAX_SELECTED_NODES,
) -> list[str]:
    """Optional fast LLM tree-routing pass over the compact directory tree."""
    from ...providers.adapters import run_hub_completion

    tree_text = format_pageindex_tree_for_prompt(nodes)
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["node_ids"],
        "properties": {
            "node_ids": {
                "type": "array",
                "items": {"type": "string"},
            }
        },
    }
    try:
        res = await run_hub_completion(
            hub_runtime,
            model=model_id,
            instructions=(
                "你是资料目录树路由器。请根据用户问题，从目录树中选出最可能包含答案的 "
                f'1 到 {max_nodes} 个章节节点 ID（如 D1.N2），只输出 JSON：{{"node_ids": [...]}}。'
                '如果目录中完全没有任何相关章节，输出 {"node_ids": []}。'
            ),
            user_prompt=f"{tree_text}\n\n【用户问题】\n{question.strip()}",
            json_schema=schema,
            schema_name="pageindex_route",
            timeout_seconds=18.0,
        )
        parsed = json.loads(res.output_text)
        raw_ids = parsed.get("node_ids") if isinstance(parsed, dict) else []
        valid_ids = {n.global_id for n in nodes}
        return [
            str(nid)
            for nid in raw_ids
            if isinstance(nid, str) and nid in valid_ids
        ][:max_nodes]
    except Exception:
        return []


def retrieve_pageindex(
    question: str,
    chunks: Sequence[StoredChunk],
    outlines_by_source: Mapping[str, tuple[int, list[dict[str, Any]]]],
    *,
    preferred_node_ids: Sequence[str] = (),
    max_nodes: int = MAX_SELECTED_NODES,
    max_blocks: int = RESPONSES_TOP_K,
    max_total_chars: int = RESPONSES_MAX_EVIDENCE_CHARS,
) -> PageIndexResult | None:
    """Assemble full contiguous chapter blocks from selected PageIndex tree nodes."""
    if not chunks or not outlines_by_source:
        return None

    chunks_by_source: dict[str, list[StoredChunk]] = {}
    for ch in chunks:
        chunks_by_source.setdefault(ch.source_id, []).append(ch)
    for sid in chunks_by_source:
        chunks_by_source[sid].sort(key=lambda c: c.ordinal)

    nodes = build_outline_tree_nodes(outlines_by_source, chunks_by_source)
    if len(nodes) < 2:
        return None

    node_by_gid = {n.global_id: n for n in nodes}
    chosen_nodes: list[PageIndexNode] = []
    seen_gids: set[str] = set()

    for gid in preferred_node_ids:
        node = node_by_gid.get(gid)
        if node is not None and gid not in seen_gids:
            chosen_nodes.append(node)
            seen_gids.add(gid)
            if len(chosen_nodes) >= max_nodes:
                break

    if not chosen_nodes:
        scored = _score_nodes_deterministic(question, nodes, chunks_by_source)
        for _, node in scored[:max_nodes]:
            if node.global_id not in seen_gids:
                chosen_nodes.append(node)
                seen_gids.add(node.global_id)

    if not chosen_nodes:
        return None

    blocks: list[DirectReadBlock] = []
    used_chars = 0
    seen_ordinals: set[tuple[str, int]] = set()
    for node in chosen_nodes:
        if len(blocks) >= max_blocks or used_chars >= max_total_chars:
            break
        src_chunks = chunks_by_source.get(node.source_id) or []
        section_chunks = [
            c
            for c in src_chunks
            if node.chunk_start <= c.ordinal <= node.chunk_end
            and (c.source_id, c.ordinal) not in seen_ordinals
        ]
        if not section_chunks:
            continue

        # Slice section into cohesive <= 4000-char citation blocks preserving exact locators.
        cur_group: list[StoredChunk] = []
        cur_chars = 0
        for ch in section_chunks:
            if used_chars + len(ch.text) > max_total_chars:
                break
            if cur_group and (cur_chars + len(ch.text) > 3_600):
                body = "\n\n".join(c.text.strip() for c in cur_group if c.text.strip())
                first = cur_group[0]
                blocks.append(
                    DirectReadBlock(
                        source_id=first.source_id,
                        source_version=first.source_version,
                        index_version=first.index_version,
                        filename=first.filename,
                        locator=_merge_block_locator(cur_group),
                        full_text=f"【目录章节：{node.title}】\n{body}",
                        excerpt=first.text.strip()[:MAX_CHUNK_CHARS],
                    )
                )
                if len(blocks) >= max_blocks:
                    cur_group = []
                    break
                cur_group = []
                cur_chars = 0
            cur_group.append(ch)
            seen_ordinals.add((ch.source_id, ch.ordinal))
            cur_chars += len(ch.text)
            used_chars += len(ch.text)

        if cur_group and len(blocks) < max_blocks:
            body = "\n\n".join(c.text.strip() for c in cur_group if c.text.strip())
            first = cur_group[0]
            blocks.append(
                DirectReadBlock(
                    source_id=first.source_id,
                    source_version=first.source_version,
                    index_version=first.index_version,
                    filename=first.filename,
                    locator=_merge_block_locator(cur_group),
                    full_text=f"【目录章节：{node.title}】\n{body}",
                    excerpt=first.text.strip()[:MAX_CHUNK_CHARS],
                )
            )

    if not blocks:
        return None
    return PageIndexResult(blocks=blocks, selected_nodes=chosen_nodes)
