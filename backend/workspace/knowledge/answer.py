"""Answer draft validation and citation snapshot assembly for Phase 2 turns."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any

from pydantic import ValidationError

from ..common import WorkspaceError
from .contracts import (
    MAX_CHUNK_CHARS,
    RESPONSES_TOP_K,
    TOP_K,
    V4_MAX_EVIDENCE_ITEMS,
    AnswerContent,
    AnswerContentV2,
    AnswerContentV3,
    AnswerContentV4,
    AnswerDraft,
    AnswerDraftV3,
    AnswerDraftV4,
    AnswerPart,
    AnswerTimingBreakdown,
    AnswerUsage,
    CitationSnapshot,
    LearningAidKind,
    ProviderEvidence,
    ProviderName,
    RankedChunk,
    RetrievalMode,
    TurnIntent,
    TurnMode,
)
from .learning import validate_learning_blocks
from .rich_reply import (
    MarkdownRichBlock,
    parse_answer_draft_v3,
    validate_blocks_v3_invariants,
)
from .v4_protocol import validate_and_finalize_v4_answer

INSUFFICIENT_EVIDENCE_MESSAGE = "当前所选资料中没有找到足够依据。"

_VALID_MODES = frozenset({"sources_only", "mixed", "free"})
_VALID_PROVIDERS = frozenset({"offline", "responses", "hub"})


class InvalidProviderAnswerError(WorkspaceError):
    """Raised when provider output violates mode, origin, schema, or citation rules."""

    def __init__(self, message: str) -> None:
        super().__init__(502, "invalid_provider_answer", message)


def build_evidence_and_citations(
    ranked: Sequence[RankedChunk],
    *,
    max_items: int = TOP_K,
) -> tuple[list[ProviderEvidence], dict[str, CitationSnapshot]]:
    """Assign S1..SN IDs to ranked chunks and isolate provider-visible evidence."""
    if len(ranked) > max_items:
        raise ValueError(f"候选证据数量不能超过 {max_items} 条。")

    evidence: list[ProviderEvidence] = []
    citations_by_id: dict[str, CitationSnapshot] = {}
    for index, item in enumerate(ranked, start=1):
        citation_id = f"S{index}"
        chunk = item.chunk
        evidence.append(ProviderEvidence(citation_id=citation_id, text=chunk.text))
        citations_by_id[citation_id] = CitationSnapshot(
            citation_id=citation_id,
            source_id=chunk.source_id,
            source_version=chunk.source_version,
            index_version=chunk.index_version,
            filename=chunk.filename,
            locator=chunk.locator,
            excerpt=chunk.text[:MAX_CHUNK_CHARS],
            origin="course",
        )
    return evidence, citations_by_id


def build_insufficient_answer(
    *,
    mode: TurnMode = "sources_only",
    provider: ProviderName = "offline",
) -> AnswerContentV2:
    """Create the server-standard insufficient-evidence reply without calling a provider."""
    if mode != "sources_only":
        raise InvalidProviderAnswerError("仅限资料模式才支持输出证据不足标准回复。")
    if provider not in _VALID_PROVIDERS:
        raise InvalidProviderAnswerError(f"无效的回答通道标识：{provider!r}。")
    return AnswerContentV2(
        schema_version=2,
        mode="sources_only",
        provider=provider,
        parts=[
            AnswerPart(
                origin="insufficient",
                markdown=INSUFFICIENT_EVIDENCE_MESSAGE,
                citation_ids=[],
            )
        ],
        citations=[],
    )


def parse_answer_draft(
    raw: AnswerDraft | Mapping[str, Any] | str | bytes,
) -> AnswerDraft:
    """Strictly validate a provider draft from an object, mapping, or JSON payload."""
    try:
        if type(raw) is AnswerDraft:
            return AnswerDraft.model_validate(raw.model_dump())
        if isinstance(raw, (str, bytes)):
            return AnswerDraft.model_validate_json(raw)
        if isinstance(raw, Mapping):
            return AnswerDraft.model_validate(raw)
    except ValidationError as exc:
        raise InvalidProviderAnswerError("模型返回不符合回答草稿协议。") from exc
    raise InvalidProviderAnswerError("模型返回类型不受支持，无法解析为回答草稿。")


def _validate_citations_map(
    citations_by_id: Mapping[str, CitationSnapshot],
    *,
    max_citations: int = RESPONSES_TOP_K,
) -> dict[str, CitationSnapshot]:
    if not isinstance(citations_by_id, Mapping):
        raise InvalidProviderAnswerError("候选引用映射格式无效。")
    if len(citations_by_id) > max_citations:
        raise InvalidProviderAnswerError(f"候选引用数量超过上限（{max_citations}）。")

    validated: dict[str, CitationSnapshot] = {}
    for key, value in citations_by_id.items():
        if not isinstance(key, str) or not key.strip():
            raise InvalidProviderAnswerError("候选引用标识必须是非空字符串。")
        if not isinstance(value, CitationSnapshot):
            raise InvalidProviderAnswerError("候选引用项必须是有效的引用快照。")
        if value.citation_id != key:
            raise InvalidProviderAnswerError("候选引用映射键与快照 citation_id 不一致。")
        try:
            validated[key] = CitationSnapshot.model_validate(value.model_dump())
        except ValidationError as exc:
            raise InvalidProviderAnswerError("候选引用快照未通过格式校验。") from exc
    return validated


def build_insufficient_answer_v3(
    *,
    mode: TurnMode = "sources_only",
    provider: ProviderName = "offline",
    model: str | None = None,
    reasoning_effort: str | None = None,
    usage: AnswerUsage | None = None,
) -> AnswerContentV3:
    if mode != "sources_only":
        raise InvalidProviderAnswerError("仅限资料模式才支持输出证据不足标准回复。")
    if provider not in _VALID_PROVIDERS:
        raise InvalidProviderAnswerError(f"无效的回答通道标识：{provider!r}。")
    return AnswerContentV3(
        schema_version=3,
        mode="sources_only",
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        usage=usage,
        blocks=[
            MarkdownRichBlock(
                kind="markdown",
                origin="insufficient",
                basis=None,
                markdown=INSUFFICIENT_EVIDENCE_MESSAGE,
                citation_ids=[],
            )
        ],
        citations=[],
    )


def validate_answer_v3(
    draft: AnswerDraftV3 | Mapping[str, Any] | str | bytes,
    mode: TurnMode,
    provider: ProviderName,
    citations_by_id: Mapping[str, CitationSnapshot],
    *,
    allowed_rich_kinds: AbstractSet[str] | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    usage: AnswerUsage | None = None,
    retrieval_mode: RetrievalMode | None = None,
) -> AnswerContentV3:
    """Validate an ordered v3 draft against mode, provenance, rich-block, and citation rules."""
    if mode not in _VALID_MODES:
        raise InvalidProviderAnswerError(f"不支持的问答模式：{mode!r}。")
    if provider not in _VALID_PROVIDERS:
        raise InvalidProviderAnswerError(f"不支持的回答通道：{provider!r}。")

    try:
        parsed = parse_answer_draft_v3(draft)
    except WorkspaceError as exc:
        raise InvalidProviderAnswerError(exc.message) from exc
    max_citations = RESPONSES_TOP_K if provider in ("responses", "hub") else TOP_K
    allowed_citations = _validate_citations_map(
        citations_by_id, max_citations=max_citations
    )

    if (
        mode == "sources_only"
        and len(parsed.blocks) == 1
        and isinstance(parsed.blocks[0], MarkdownRichBlock)
        and parsed.blocks[0].origin == "insufficient"
    ):
        if parsed.blocks[0].citation_ids:
            raise InvalidProviderAnswerError("证据不足段不能携带任何引用。")
        return build_insufficient_answer_v3(
            mode="sources_only",
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            usage=usage,
        )

    try:
        used_citation_ids = validate_blocks_v3_invariants(
            parsed.blocks,
            mode=mode,
            provider=provider,
            citations_by_id=allowed_citations,
            allowed_rich_kinds=allowed_rich_kinds,
            error_status=502,
            error_code="invalid_provider_answer",
        )
    except WorkspaceError as exc:
        raise InvalidProviderAnswerError(exc.message) from exc

    used_snapshots = [
        snapshot
        for cid, snapshot in allowed_citations.items()
        if cid in used_citation_ids
    ]
    return AnswerContentV3(
        schema_version=3,
        mode=mode,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        usage=usage,
        retrieval_mode=retrieval_mode,
        blocks=parsed.blocks,
        citations=used_snapshots,
        suggested_followup=parsed.suggested_followup,
    )


def validate_answer_v4(
    draft: AnswerDraftV4 | Mapping[str, Any],
    mode: TurnMode,
    provider: ProviderName,
    citations_by_id: Mapping[str, CitationSnapshot],
    *,
    include_followup: bool | None = None,
    turn_intent: TurnIntent | None = None,
    pedagogy_meta: Mapping[str, Any] | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    usage: AnswerUsage | None = None,
    retrieval_mode: RetrievalMode | None = None,
    retrieval_trace: Mapping[str, Any] | None = None,
    timing: AnswerTimingBreakdown | Mapping[str, Any] | None = None,
) -> AnswerContentV4:
    """Validate an Answer v4 draft against mode, provider, and citation snapshot rules."""
    if mode not in _VALID_MODES:
        raise InvalidProviderAnswerError(f"不支持的问答模式：{mode!r}。")
    if provider not in _VALID_PROVIDERS:
        raise InvalidProviderAnswerError(f"不支持的回答通道：{provider!r}。")

    parsed = draft if isinstance(draft, AnswerDraftV4) else AnswerDraftV4.model_validate(draft)
    max_citations = V4_MAX_EVIDENCE_ITEMS if provider in ("responses", "hub") else TOP_K
    allowed_citations = _validate_citations_map(citations_by_id, max_citations=max_citations)
    resolved_timing = (
        timing
        if timing is None or isinstance(timing, AnswerTimingBreakdown)
        else AnswerTimingBreakdown.model_validate(timing)
    )
    resolved_followup = (
        include_followup
        if include_followup is not None
        else parsed.suggested_followup is not None
    )
    return validate_and_finalize_v4_answer(
        parsed.raw_text,
        mode=mode,
        provider=provider,
        citations_by_id=allowed_citations,
        include_followup=resolved_followup,
        suggested_followup=parsed.suggested_followup,
        turn_intent=turn_intent or parsed.turn_intent,
        pedagogy_meta=pedagogy_meta or parsed.pedagogy_meta,
        model=model,
        reasoning_effort=reasoning_effort,
        usage=usage,
        retrieval_mode=retrieval_mode,
        retrieval_trace=retrieval_trace,
        timing=resolved_timing,
        truncated=bool(parsed.truncated),
        finish_reason=parsed.finish_reason,
    )


def validate_answer(
    draft: AnswerDraft | AnswerDraftV3 | AnswerDraftV4 | Mapping[str, Any] | str | bytes,
    mode: TurnMode,
    provider: ProviderName,
    citations_by_id: Mapping[str, CitationSnapshot],
    *,
    allowed_learning_kinds: AbstractSet[LearningAidKind] | None = None,
    allowed_rich_kinds: AbstractSet[str] | None = None,
    include_followup: bool | None = None,
    turn_intent: TurnIntent | None = None,
    pedagogy_meta: Mapping[str, Any] | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    usage: AnswerUsage | None = None,
    retrieval_mode: RetrievalMode | None = None,
    retrieval_trace: Mapping[str, Any] | None = None,
    timing: AnswerTimingBreakdown | Mapping[str, Any] | None = None,
) -> AnswerContent:
    """Validate draft (v2, ordered v3, or natural mixed v4) against mode, provider, and citation rules."""
    if isinstance(draft, AnswerDraftV4) or (
        isinstance(draft, Mapping) and "raw_text" in draft and "parts" not in draft and "blocks" not in draft
    ):
        return validate_answer_v4(
            draft,
            mode,
            provider,
            citations_by_id,
            include_followup=include_followup,
            turn_intent=turn_intent,
            pedagogy_meta=pedagogy_meta,
            model=model,
            reasoning_effort=reasoning_effort,
            usage=usage,
            retrieval_mode=retrieval_mode,
            retrieval_trace=retrieval_trace,
            timing=timing,
        )
    if isinstance(draft, AnswerDraftV3) or (
        isinstance(draft, Mapping) and "blocks" in draft and "parts" not in draft
    ):
        return validate_answer_v3(
            draft,
            mode,
            provider,
            citations_by_id,
            allowed_rich_kinds=allowed_rich_kinds,
            model=model,
            reasoning_effort=reasoning_effort,
            usage=usage,
            retrieval_mode=retrieval_mode,
        )

    if mode not in _VALID_MODES:
        raise InvalidProviderAnswerError(f"不支持的问答模式：{mode!r}。")
    if provider not in _VALID_PROVIDERS:
        raise InvalidProviderAnswerError(f"不支持的回答通道：{provider!r}。")

    parsed = parse_answer_draft(draft)
    max_citations = RESPONSES_TOP_K if provider in ("responses", "hub") else TOP_K
    allowed_citations = _validate_citations_map(
        citations_by_id, max_citations=max_citations
    )
    effective_allowed_kinds: frozenset[LearningAidKind] = (
        frozenset(allowed_learning_kinds)
        if allowed_learning_kinds is not None
        else frozenset()
    )
    non_course_origin = "demo" if provider == "offline" else "general"

    validated_parts: list[AnswerPart] = []
    used_citation_ids: set[str] = set()
    seen_non_course = False

    if mode == "sources_only":
        if len(parsed.parts) == 1 and parsed.parts[0].origin == "insufficient":
            part = parsed.parts[0]
            if not part.markdown.strip() or "\x00" in part.markdown:
                raise InvalidProviderAnswerError("回答正文不能为空或包含空字符。")
            if part.citation_ids:
                raise InvalidProviderAnswerError("证据不足段不能携带任何引用。")
            if parsed.learning_blocks:
                raise InvalidProviderAnswerError("证据不足回复不能附加学习辅助组件。")
            if not effective_allowed_kinds and parsed.learning_blocks is not None:
                raise InvalidProviderAnswerError("当前回合未启用任何学习辅助组件。")
            return build_insufficient_answer(mode="sources_only", provider=provider)

    for part in parsed.parts:
        if not part.markdown.strip() or "\x00" in part.markdown:
            raise InvalidProviderAnswerError("回答正文不能为空或包含空字符。")

        if mode == "sources_only":
            if part.origin != "course":
                raise InvalidProviderAnswerError(
                    "仅限资料模式只允许输出课程依据段或单独的证据不足段。"
                )
        elif mode == "mixed":
            if part.origin not in ("course", non_course_origin):
                raise InvalidProviderAnswerError(
                    f"当前通道在智能混合模式下不允许输出 {part.origin!r} 出处。"
                )
            if part.origin == "course":
                if seen_non_course:
                    raise InvalidProviderAnswerError(
                        "智能混合模式中课程依据段必须排在模型补充或演示说明之前。"
                    )
            else:
                seen_non_course = True
        elif mode == "free":
            if part.origin != non_course_origin:
                raise InvalidProviderAnswerError(
                    f"当前通道在自由问答模式下只允许输出 {non_course_origin!r} 出处。"
                )

        if part.origin == "course":
            if not part.citation_ids:
                raise InvalidProviderAnswerError("课程依据段必须至少引用一条本轮候选证据。")
            if len(part.citation_ids) != len(set(part.citation_ids)):
                raise InvalidProviderAnswerError("同一回答段内不能重复引用相同证据编号。")
            for cid in part.citation_ids:
                if cid not in allowed_citations:
                    raise InvalidProviderAnswerError(f"引用编号 {cid!r} 不在本次检索候选范围内。")
                used_citation_ids.add(cid)
        else:
            if part.citation_ids:
                raise InvalidProviderAnswerError(f"{part.origin} 出处段必须保持空引用列表。")

        validated_parts.append(part)

    try:
        validated_learning_blocks, block_citation_ids = validate_learning_blocks(
            parsed.learning_blocks,
            mode=mode,
            allowed_citation_ids=set(allowed_citations.keys()),
            allowed_kinds=effective_allowed_kinds,
            allow_empty_when_disallowed=False,
            error_status=502,
            error_code="invalid_provider_answer",
        )
    except WorkspaceError as exc:
        raise InvalidProviderAnswerError(exc.message) from exc
    used_citation_ids.update(block_citation_ids)

    used_snapshots = [
        snapshot
        for cid, snapshot in allowed_citations.items()
        if cid in used_citation_ids
    ]

    return AnswerContentV2(
        schema_version=2,
        mode=mode,
        provider=provider,
        parts=validated_parts,
        citations=used_snapshots,
        learning_blocks=validated_learning_blocks,
        model=model,
        reasoning_effort=reasoning_effort,
        usage=usage,
        retrieval_mode=retrieval_mode,
        suggested_followup=parsed.suggested_followup,
    )
