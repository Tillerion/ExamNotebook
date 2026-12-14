"""Conversation context window usage accounting and /compact summarization."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from ..common import WorkspaceError, require_notebook, utc_now
from ..preferences import (
    ContextTier,
    EffectiveLearningProfile,
    get_context_budget_spec,
    resolve_effective_learning_profile,
)
from .contracts import (
    MAX_CONTEXT_ASSISTANT_CHARS,
    MAX_CONTEXT_QUESTION_CHARS,
    MAX_CONTEXT_TOTAL_CHARS,
    MAX_CONTEXT_TURNS,
    AnswerContent,
    AnswerContentV2,
    AnswerContentV3,
    AnswerContentV4,
    ProviderName,
    TurnMode,
)
from .rich_reply import MarkdownRichBlock

MAX_COMPACTION_SUMMARY_CHARS = 3_200
MAX_CUSTOM_INSTRUCTION_CHARS = 200
_CJK_CHAR_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_WHITESPACE_RE = re.compile(r"\s+")


class CompactionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    conversation_id: str
    up_to_position: int = Field(ge=1)
    summary_text: str
    compacted_turn_count: int = Field(ge=1)
    source_chars: int = Field(ge=0)
    summary_chars: int = Field(ge=0)
    scope_hash: str = ""
    created_at: str


class LastTurnUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = None
    output_tokens: int | None = None
    model: str | None = None
    reasoning_effort: str | None = None


class ContextUsageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    total_turns: int = Field(ge=0)
    active_turns: int = Field(ge=0)
    compacted_turns: int = Field(ge=0)
    context_chars: int = Field(ge=0)
    context_budget_chars: int = Field(ge=1)
    estimated_tokens: int = Field(ge=0)
    estimated_budget_tokens: int = Field(ge=1)
    usage_ratio: float = Field(ge=0.0, le=1.0)
    model_context_window: int | None = None
    has_compaction: bool
    latest_compaction: CompactionRecord | None = None
    last_usage: LastTurnUsage | None = None
    can_compact: bool
    context_tier: ContextTier = "balanced"
    auto_compact_enabled: bool = True
    auto_compact_threshold: float = 0.85
    max_turns: int = MAX_CONTEXT_TURNS


class CompactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    keep_recent_turns: int = Field(default=1, ge=0, le=4)
    custom_instruction: StrictStr | None = Field(
        default=None, max_length=MAX_CUSTOM_INSTRUCTION_CHARS
    )


class CompactResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    compaction: CompactionRecord
    context: ContextUsageResponse


def estimate_tokens(text: str) -> int:
    """Estimate token count transparently for mixed Chinese/English text."""
    if not text:
        return 0
    cjk_count = len(_CJK_CHAR_RE.findall(text))
    other_count = max(0, len(text) - cjk_count)
    return max(1, math.ceil(cjk_count * 1.1 + other_count / 4.0))


def compute_scope_signature(
    *,
    mode: TurnMode,
    provider: ProviderName,
    sorted_source_ids: Sequence[str],
    source_versions: Mapping[str, int] | None = None,
    visual_review: bool = False,
    recipient: str | None = None,
) -> str:
    payload = json.dumps(
        {
            **({"recipient": recipient} if recipient else {}),
            "mode": mode,
            "provider": provider,
            "selected_source_ids": list(sorted_source_ids),
            "source_versions": sorted((source_versions or {}).items()),
            "visual_review": bool(visual_review),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def extract_assistant_plain_summary(content_raw: str) -> tuple[str, list[str], LastTurnUsage | None]:
    """Extract bounded summary text, cited filenames, and optional usage metadata from stored JSON."""
    try:
        parsed = json.loads(content_raw)
    except (TypeError, ValueError):
        return "", [], None
    return _plain_summary(parsed)


def _plain_summary(parsed: Any) -> tuple[str, list[str], LastTurnUsage | None]:
    if not isinstance(parsed, Mapping):
        return "", [], None

    usage: LastTurnUsage | None = None
    usage_raw = parsed.get("usage")
    model_raw = parsed.get("model")
    effort_raw = parsed.get("reasoning_effort")
    if isinstance(usage_raw, Mapping) or isinstance(model_raw, str):
        in_tok = usage_raw.get("input_tokens") if isinstance(usage_raw, Mapping) else None
        out_tok = usage_raw.get("output_tokens") if isinstance(usage_raw, Mapping) else None
        usage = LastTurnUsage(
            input_tokens=in_tok if isinstance(in_tok, int) and not isinstance(in_tok, bool) else None,
            output_tokens=out_tok if isinstance(out_tok, int) and not isinstance(out_tok, bool) else None,
            model=model_raw if isinstance(model_raw, str) and model_raw.strip() else None,
            reasoning_effort=effort_raw if isinstance(effort_raw, str) and effort_raw.strip() else None,
        )

    filenames: list[str] = []
    raw_cits = parsed.get("citations")
    if isinstance(raw_cits, list):
        for c in raw_cits:
            if isinstance(c, Mapping):
                fn = c.get("filename")
                if isinstance(fn, str) and fn.strip() and fn.strip() not in filenames:
                    filenames.append(fn.strip())

    version = parsed.get("schema_version")
    segments: list[str] = []
    if version == 4:
        raw_parts = parsed.get("parts")
        if isinstance(raw_parts, list) and raw_parts:
            for part in raw_parts:
                if not isinstance(part, Mapping):
                    continue
                kind = part.get("kind")
                if kind == "markdown" and isinstance(part.get("content"), str):
                    segments.append(part["content"].strip())
                elif kind == "spec":
                    spec_obj = part.get("spec")
                    if isinstance(spec_obj, Mapping):
                        root_id = spec_obj.get("root")
                        elements = spec_obj.get("elements")
                        root_el = elements.get(root_id) if isinstance(elements, Mapping) else None
                        title = ""
                        if isinstance(root_el, Mapping):
                            props = root_el.get("props")
                            if isinstance(props, Mapping) and isinstance(props.get("title"), str):
                                title = props["title"].strip()
                        segments.append(f"[交互组件{f'：{title}' if title else ''}]")
                elif kind == "widget":
                    meta = part.get("meta")
                    title = meta.get("title").strip() if isinstance(meta, Mapping) and isinstance(meta.get("title"), str) else ""
                    segments.append(f"[交互实验{f'：{title}' if title else ''}]")
        elif isinstance(parsed.get("raw_text"), str):
            segments.append(parsed["raw_text"].strip())
    elif version == 3 and isinstance(parsed.get("blocks"), list):
        for block in parsed["blocks"]:
            if not isinstance(block, Mapping):
                continue
            kind = block.get("kind")
            if kind == "markdown" and isinstance(block.get("markdown"), str):
                segments.append(block["markdown"].strip())
            elif kind in (
                "chart",
                "diagram",
                "metric_cards",
                "quiz",
                "quiz_set",
                "flashcards",
                "data_table",
                "interactive_lab",
                "glossary",
                "source_image",
            ):
                title = block.get("title")
                if isinstance(title, str) and title.strip():
                    segments.append(f"[{kind}:{title.strip()}]")
    elif version == 2 and isinstance(parsed.get("parts"), list):
        for part in parsed["parts"]:
            if isinstance(part, Mapping) and isinstance(part.get("markdown"), str):
                segments.append(part["markdown"].strip())
    elif isinstance(parsed.get("text"), str):
        segments.append(parsed["text"].strip())

    if parsed.get("web_search") or parsed.get("web_citations"):
        segments.insert(0, "【含外部联网信息，非课程原件】")
    return "\n".join(s for s in segments if s), filenames, usage


def summarize_answer_for_context(
    content: AnswerContent,
    *,
    max_chars: int = MAX_CONTEXT_ASSISTANT_CHARS,
) -> str:
    """Build bounded plain-text summary of a v2, v3, or v4 answer for follow-up context."""
    prefix = "【含外部联网信息，非课程原件】" if content.web_search or content.web_citations else ""
    if isinstance(content, AnswerContentV4):
        parts: list[str] = []
        if content.parts:
            for part in content.parts:
                if part.kind == "markdown" and isinstance(part.content, str) and part.content.strip():
                    parts.append(part.content.strip())
                elif part.kind == "spec":
                    title = ""
                    if isinstance(part.spec, Mapping):
                        elements = part.spec.get("elements")
                        root_id = part.spec.get("root")
                        if isinstance(elements, Mapping) and isinstance(root_id, str):
                            root_el = elements.get(root_id)
                            if isinstance(root_el, Mapping):
                                props = root_el.get("props")
                                if isinstance(props, Mapping) and isinstance(props.get("title"), str):
                                    title = props["title"].strip()
                    parts.append(f"[交互组件{f'：{title}' if title else ''}]")
                elif part.kind == "widget":
                    title = ""
                    if isinstance(part.meta, Mapping) and isinstance(part.meta.get("title"), str):
                        title = part.meta["title"].strip()
                    parts.append(f"[交互实验{f'：{title}' if title else ''}]")
        return (prefix + ("\n\n".join(parts) if parts else content.raw_text))[:max_chars]
    if isinstance(content, AnswerContentV3):
        parts: list[str] = []
        for block in content.blocks:
            if isinstance(block, MarkdownRichBlock):
                text = block.markdown.strip()
                if text:
                    parts.append(text)
            else:
                title = getattr(block, "title", "")
                if isinstance(title, str) and title.strip():
                    parts.append(f"[{block.kind}：{title.strip()}]")
        return (prefix + "\n\n".join(parts))[:max_chars]
    segments = [part.markdown.strip() for part in content.parts if part.markdown.strip()]
    return (prefix + "\n\n".join(segments))[:max_chars]


def _row_to_compaction(row: sqlite3.Row) -> CompactionRecord:
    return CompactionRecord(
        id=str(row["id"]),
        conversation_id=str(row["conversation_id"]),
        up_to_position=int(row["up_to_position"]),
        summary_text=str(row["summary_text"]),
        compacted_turn_count=int(row["compacted_turn_count"]),
        source_chars=int(row["source_chars"]),
        summary_chars=int(row["summary_chars"]),
        scope_hash=str(row["scope_hash"] or ""),
        created_at=str(row["created_at"]),
    )


def load_latest_compaction(
    connection: sqlite3.Connection, conversation_id: str
) -> CompactionRecord | None:
    row = connection.execute(
        "SELECT id, conversation_id, up_to_position, summary_text, "
        "       compacted_turn_count, source_chars, summary_chars, scope_hash, created_at "
        "FROM conversation_compactions "
        "WHERE conversation_id = ? "
        "ORDER BY up_to_position DESC, created_at DESC LIMIT 1",
        (conversation_id,),
    ).fetchone()
    if row is None:
        return None
    return _row_to_compaction(row)


def _pair_conversation_turns(
    connection: sqlite3.Connection, conversation_id: str
) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id, position, role, content_json "
        "FROM messages "
        "WHERE conversation_id = ? AND status = 'complete' "
        "ORDER BY position ASC",
        (conversation_id,),
    ).fetchall()
    turns: list[dict[str, Any]] = []
    idx = 0
    while idx < len(rows):
        row = rows[idx]
        if row["role"] == "user" and idx + 1 < len(rows) and rows[idx + 1]["role"] == "assistant":
            u_raw = row["content_json"]
            a_raw = rows[idx + 1]["content_json"]
            try:
                u_obj = json.loads(u_raw)
                q_text = str(u_obj.get("text", "")).strip() if isinstance(u_obj, Mapping) else ""
            except (TypeError, ValueError):
                q_text = ""
            try:
                answer = json.loads(a_raw)
            except (TypeError, ValueError):
                answer = None
            a_text, filenames, usage = _plain_summary(answer)
            marker = None
            shared_marker = None
            if (
                isinstance(answer, dict) and answer.get("schema_version") in (2, 3, 4)
                and not answer.get("truncated")
            ):
                marker = answer.get("context_scope_hash")
                if marker:
                    shared_marker = answer.get("shared_context_hash")
            turns.append(
                {
                    "shared_scope": shared_marker if isinstance(shared_marker, str) and re.fullmatch("[0-9a-f]{64}", shared_marker) else "",
                    "scope": marker if isinstance(marker, str) and re.fullmatch("[0-9a-f]{64}", marker) else "",
                    "user_position": int(row["position"]),
                    "assistant_position": int(rows[idx + 1]["position"]),
                    "question": q_text,
                    "answer": a_text,
                    "filenames": filenames,
                    "usage": usage,
                }
            )
            idx += 2
        else:
            idx += 1
    return turns


def compute_context_usage(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    conversation_id: str,
    model_context_window: int | None = None,
) -> ContextUsageResponse:
    """Compute honest active context chars, estimated tokens, and compaction status."""
    require_notebook(connection, notebook_id)
    conv_row = connection.execute(
        "SELECT id FROM conversations WHERE id = ? AND notebook_id = ?",
        (conversation_id, notebook_id),
    ).fetchone()
    if conv_row is None:
        raise WorkspaceError(404, "not_found", "会话不存在。")

    profile = resolve_effective_learning_profile(connection, notebook_id)
    budget = get_context_budget_spec(profile.context_tier)

    turns = _pair_conversation_turns(connection, conversation_id)
    latest = load_latest_compaction(connection, conversation_id)
    cutoff = latest.up_to_position if latest is not None else 0

    compacted_turns = [t for t in turns if t["assistant_position"] <= cutoff]
    active_all = [t for t in turns if t["assistant_position"] > cutoff]
    active_window = active_all[-budget.max_turns :]

    context_chars = len(latest.summary_text) if latest is not None else 0
    estimated_tokens = estimate_tokens(latest.summary_text) if latest is not None else 0

    for turn in active_window:
        q = turn["question"][: budget.max_question_chars]
        a = turn["answer"][: budget.max_assistant_chars]
        turn_chars = len(q) + len(a)
        if context_chars + turn_chars > budget.max_total_chars:
            remaining = max(0, budget.max_total_chars - context_chars)
            context_chars += remaining
            estimated_tokens += estimate_tokens((q + a)[:remaining])
            break
        context_chars += turn_chars
        estimated_tokens += estimate_tokens(q) + estimate_tokens(a)

    last_usage: LastTurnUsage | None = None
    for turn in reversed(turns):
        if turn["usage"] is not None:
            last_usage = turn["usage"]
            break

    budget_chars = budget.max_total_chars
    estimated_budget_tokens = math.ceil(budget_chars * 0.75)
    usage_ratio = min(1.0, round(context_chars / float(budget_chars), 4))

    return ContextUsageResponse(
        conversation_id=conversation_id,
        total_turns=len(turns),
        active_turns=len(active_all),
        compacted_turns=len(compacted_turns),
        context_chars=context_chars,
        context_budget_chars=budget_chars,
        estimated_tokens=estimated_tokens,
        estimated_budget_tokens=estimated_budget_tokens,
        usage_ratio=usage_ratio,
        model_context_window=model_context_window,
        has_compaction=latest is not None,
        latest_compaction=latest,
        last_usage=last_usage,
        can_compact=len(active_all) >= 1,
        context_tier=budget.tier,
        auto_compact_enabled=profile.auto_compact_enabled,
        auto_compact_threshold=profile.auto_compact_threshold,
        max_turns=budget.max_turns,
    )


def _clean_snippet(text: str, max_len: int) -> str:
    # Strip markdown code fences wrappers from offline literal excerpts cleanly
    cleaned = re.sub(r"```[a-zA-Z0-9_-]*\n?", "", text)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(1, max_len - 1)].rstrip() + "…"


def build_deterministic_compaction_summary(
    prior_summary: str | None,
    turns_to_compact: Sequence[Mapping[str, Any]],
    *,
    custom_instruction: str | None = None,
    max_summary_chars: int = MAX_COMPACTION_SUMMARY_CHARS,
) -> str:
    """Produce a bounded, deterministic Chinese summary of compacted turns without external calls."""
    raw_source_chars = (len(prior_summary) if prior_summary else 0) + sum(
        len(str(t.get("question", ""))) + len(str(t.get("answer", "")))
        for t in turns_to_compact
    )
    target_max = min(
        max_summary_chars,
        max(140, int(raw_source_chars * 0.55)) if raw_source_chars > 240 else max_summary_chars,
    )

    lines: list[str] = []
    if custom_instruction and custom_instruction.strip():
        lines.append(f"【压缩重点】{custom_instruction.strip()[:80]}")
    if prior_summary and prior_summary.strip():
        lines.append(f"【较早摘要】{_clean_snippet(prior_summary, min(260, target_max // 3))}")

    used_header = sum(len(line) + 1 for line in lines)
    body_budget = max(90, target_max - used_header - 40)
    per_turn_budget = max(48, body_budget // max(1, len(turns_to_compact)))
    per_turn_q = max(24, min(64, per_turn_budget // 3))
    per_turn_a = max(36, min(140, per_turn_budget - per_turn_q - 10))

    all_sources: list[str] = []
    for idx, turn in enumerate(turns_to_compact, start=1):
        q = _clean_snippet(str(turn.get("question", "")), per_turn_q)
        a = _clean_snippet(str(turn.get("answer", "")), per_turn_a)
        for fn in turn.get("filenames", ()):
            if isinstance(fn, str) and fn and fn not in all_sources:
                all_sources.append(fn)
        if q and a:
            lines.append(f"{idx}. 问：{q}｜要点：{a}")
        elif q:
            lines.append(f"{idx}. 问：{q}")

    if all_sources:
        lines.append("【涉及资料】" + "、".join(all_sources[:8]))

    summary = "\n".join(lines).strip()
    if not summary:
        summary = "已完成历史对话上下文压缩。"
    if len(summary) > target_max:
        summary = summary[: target_max - 1].rstrip() + "…"
    return summary


def compact_conversation_context(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    conversation_id: str,
    keep_recent_turns: int = 1,
    custom_instruction: str | None = None,
    scope_hash: str = "",
    accepted_scopes: tuple[str, ...] = (),
    scoped_positions: set[int] | None = None,
) -> CompactResponse:
    """Persist a deterministic compaction checkpoint and return refreshed context metrics."""
    require_notebook(connection, notebook_id)
    conv_row = connection.execute(
        "SELECT id FROM conversations WHERE id = ? AND notebook_id = ?",
        (conversation_id, notebook_id),
    ).fetchone()
    if conv_row is None:
        raise WorkspaceError(404, "not_found", "会话不存在。")

    turns = _pair_conversation_turns(connection, conversation_id)
    if not turns:
        raise WorkspaceError(409, "nothing_to_compact", "当前会话暂无可压缩的历史轮次。")

    latest = load_latest_compaction(connection, conversation_id)
    cutoff = latest.up_to_position if latest is not None else 0
    uncompacted = [t for t in turns if t["assistant_position"] > cutoff]
    if not uncompacted:
        raise WorkspaceError(409, "nothing_to_compact", "当前历史轮次已全部压缩，无需重复压缩。")

    effective_keep = keep_recent_turns if len(uncompacted) > keep_recent_turns else 0
    to_compact = (
        uncompacted[: len(uncompacted) - effective_keep]
        if effective_keep > 0
        else uncompacted
    )
    if not to_compact:
        to_compact = uncompacted

    source_chars = (len(latest.summary_text) if latest is not None else 0) + sum(
        len(t["question"]) + len(t["answer"]) for t in to_compact
    )
    profile = resolve_effective_learning_profile(connection, notebook_id)
    budget = get_context_budget_spec(profile.context_tier)
    # Manual compression has no current request. Only export a contiguous
    # suffix with the same server-stamped scope as the last completed turn.
    # Unmarked historical summaries remain local, as before.
    if scoped_positions is None and not scope_hash and uncompacted[-1]["scope"]:
        def turn_scope(turn):
            if profile.share_across_providers and turn["shared_scope"]:
                return turn["shared_scope"]
            return turn["scope"]

        scope_hash = turn_scope(uncompacted[-1])
        scoped_positions = set()
        expected = uncompacted[-1]["assistant_position"]
        for turn in reversed(uncompacted):
            if (
                turn_scope(turn) != scope_hash
                or turn["assistant_position"] != expected
                or turn["user_position"] != expected - 1
            ):
                break
            scoped_positions.add(expected)
            expected -= 2
    summary_turns = (
        [turn for turn in to_compact if turn["assistant_position"] in scoped_positions]
        if scoped_positions is not None
        else to_compact
    )
    # Do not bridge an intervening turn from a different scope, even when
    # the earlier checkpoint happened to use the same recipient.
    contiguous = scoped_positions is None or (
        len(scoped_positions) == len(uncompacted)
        and uncompacted[0]["user_position"] == cutoff + 1
    )
    prior_summary = (
        latest.summary_text
        if latest is not None and contiguous
        and (scoped_positions is None or latest.scope_hash in (accepted_scopes or (scope_hash,)))
        else None
    )
    if scoped_positions is not None and not summary_turns and prior_summary is None:
        scope_hash = ""
    summary_text = build_deterministic_compaction_summary(
        prior_summary,
        summary_turns,
        custom_instruction=custom_instruction,
        max_summary_chars=budget.max_compaction_summary_chars,
    )
    up_to_position = int(to_compact[-1]["assistant_position"])
    total_compacted_turns = (latest.compacted_turn_count if latest is not None else 0) + len(
        to_compact
    )
    now = utc_now()
    compaction_id = str(uuid.uuid4())

    connection.execute(
        "INSERT INTO conversation_compactions "
        "(id, conversation_id, up_to_position, summary_text, compacted_turn_count, "
        " source_chars, summary_chars, scope_hash, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            compaction_id,
            conversation_id,
            up_to_position,
            summary_text,
            total_compacted_turns,
            source_chars,
            len(summary_text),
            scope_hash,
            now,
        ),
    )

    record = CompactionRecord(
        id=compaction_id,
        conversation_id=conversation_id,
        up_to_position=up_to_position,
        summary_text=summary_text,
        compacted_turn_count=total_compacted_turns,
        source_chars=source_chars,
        summary_chars=len(summary_text),
        scope_hash=scope_hash,
        created_at=now,
    )
    usage = compute_context_usage(
        connection,
        notebook_id=notebook_id,
        conversation_id=conversation_id,
    )
    return CompactResponse(compaction=record, context=usage)


def maybe_auto_compact_context(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    conversation_id: str,
    profile: EffectiveLearningProfile | None = None,
    scope_hash: str = "",
    accepted_scopes: tuple[str, ...] = (),
    get_scoped_positions: Callable[[], set[int]] | None = None,
) -> CompactResponse | None:
    """Automatically compact older turns locally when usage exceeds the configured threshold."""
    eff = profile or resolve_effective_learning_profile(connection, notebook_id)
    if not eff.auto_compact_enabled:
        return None
    usage = compute_context_usage(
        connection,
        notebook_id=notebook_id,
        conversation_id=conversation_id,
    )
    budget = get_context_budget_spec(eff.context_tier)
    needs_compact = (
        usage.active_turns >= 3
        and (
            usage.context_chars >= budget.max_total_chars * eff.auto_compact_threshold
            or usage.active_turns >= budget.max_turns
        )
    )
    if not needs_compact:
        return None
    return compact_conversation_context(
        connection,
        notebook_id=notebook_id,
        conversation_id=conversation_id,
        keep_recent_turns=2,
        scope_hash=scope_hash,
        accepted_scopes=accepted_scopes,
        scoped_positions=get_scoped_positions() if get_scoped_positions is not None else None,
    )
