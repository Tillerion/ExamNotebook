"""Course Q&A turn orchestration, cooperative cancellation, SSE framing, and persistence."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import inspect
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from ..web_citations import WebCitation
from ..common import WorkspaceError, require_notebook, utc_now
from ..conversations import (
    HistoryMessageResponse,
    MessageContent,
    load_message_versions_map,
    parse_message_content,
    row_to_message,
    validate_answer_content_v2_invariants,
    validate_answer_content_v3_invariants,
    validate_answer_content_v4_invariants,
)
from ..db import WorkspaceManager, WorkspaceStore
from ..forge.models import StudyQuestionSelection, TutorQuestionSelection
from ..preferences import (
    ContextBudgetSpec,
    EffectiveLearningProfile,
    get_context_budget_spec,
    resolve_effective_learning_profile,
)
from .context import (
    compute_scope_signature,
    load_latest_compaction,
    maybe_auto_compact_context,
    summarize_answer_for_context,
)
from .chat_attachments import (
    ChatAttachmentMeta,
    SubscriptionRecipient,
    bind_chat_attachments_to_message,
    list_message_attachments_map,
    load_chat_attachments_for_turn,
    resolve_vision_helper_runtime,
    transcribe_images_with_vision_relay,
)
from .contracts import (
    AttachmentModelRecipient,
    DIRECT_READ_MAX_CHARS,
    INDEX_VERSION,
    INDEXABLE_KINDS,
    MAX_CANDIDATE_CHUNKS,
    MAX_CHUNK_CHARS,
    MAX_CONTEXT_ASSISTANT_CHARS,
    MAX_CONTEXT_QUESTION_CHARS,
    MAX_CONTEXT_TOTAL_CHARS,
    MAX_CONTEXT_TURNS,
    MAX_EVIDENCE_CHARS,
    MAX_QUESTION_CHARS,
    RESPONSES_MAX_EVIDENCE_CHARS,
    RESPONSES_TOP_K,
    TOP_K,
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
    ConversationContextTurn,
    DocxLocator,
    ImageLocator,
    KnowledgeProviderCapability,
    LearningAidKind,
    LearningAidRequest,
    PdfLocator,
    ProviderEvidence,
    ProviderName,
    ProviderVisualAttachment,
    RankedChunk,
    RegenerateStyle,
    RegenerateTurnInput,
    ResponseFormat,
    RetrievalMode,
    RetrievalStrategy,
    SlideLocator,
    StoredChunk,
    TurnInput,
    TurnIntent,
    TurnMode,
    is_indexable_source,
    is_live_provider,
)
from .embeddings import (
    DEFAULT_EMBEDDING_MODEL,
    embed_query,
    embed_query_with_spec,
    load_chunk_embeddings,
    resolve_active_embedding_spec,
)
from .index_store import load_source_outlines
from .parsers.base import load_parser_retrieval_settings
from .retrieval_v2 import RetrievalV2Result, retrieve_multi_source_v2
from .retrievers.pageindex import retrieve_pageindex
from .learning import normalize_learning_aid_request, validate_learning_blocks
from .memory import (
    collect_deliberate_weak_memory_guidance,
    format_course_memories_prompt,
    record_turn_memory_sync,
    retrieve_course_memories,
)
from .provider import (
    InvalidProviderAnswerError,
    ProviderUnavailableError,
    is_responses_available,
    resolve_codex_chat_timeouts,
)
from .retrieval import (
    build_direct_read_blocks,
    build_source_structure_digest,
    expand_chunk_with_neighbors,
    format_outlines_map,
    is_overview_query,
    is_problem_collection_query,
    retrieve as default_retrieve,
    retrieve_hybrid,
)
from .rich_reply import (
    MarkdownRichBlock,
    allowed_v3_block_kinds_for_request,
    validate_blocks_v3_invariants,
)
from .vision import (
    VisualReviewCancelledError,
    get_visual_review_unavailable_reason,
    is_visual_review_available,
    no_eligible_image_message,
    prepare_visual_attachments_sync,
    resolve_verified_asset_records,
    select_visual_candidate_chunks,
)

DEFAULT_MAX_CONCURRENT_RUNS = 2
DEFAULT_TURN_TIMEOUT_SECONDS = 90.0


def resolve_turn_timeout_seconds(
    base_timeout: float,
    *,
    reasoning_effort: str | None = None,
    provider: str | None = None,
) -> float:
    """Protect deep-reasoning live chat turns without slowing down nimble/test timeouts."""
    if base_timeout < DEFAULT_TURN_TIMEOUT_SECONDS:
        return base_timeout
    if provider is not None and not is_live_provider(provider):
        return base_timeout
    _, effort_overall = resolve_codex_chat_timeouts(reasoning_effort)
    return max(base_timeout, effort_overall)
DEFAULT_TERMINAL_TTL_SECONDS = 300.0
DEFAULT_MAX_TERMINAL_ENTRIES = 128
DEFAULT_MIN_SCORE = 0.12
DISCONNECT_POLL_INTERVAL_SECONDS = 0.05
SSE_HEARTBEAT_SECONDS = 10
MAX_FOLLOWUP_RETRIEVAL_QUESTIONS = 2
MAX_FOLLOWUP_PRIOR_QUESTION_CHARS = 300

INSUFFICIENT_EVIDENCE_MARKDOWN = "当前所选资料中没有找到足够依据。"

_ZH_FOLLOWUP_DEIXIS = (
    "它",
    "它们",
    "这个",
    "这些",
    "这种",
    "这类",
    "这样",
    "这么",
    "这里",
    "那个",
    "那些",
    "那种",
    "那类",
    "那样",
    "那么",
    "那里",
    "前者",
    "后者",
    "两者",
    "二者",
    "上述",
    "上面",
    "刚才",
    "刚刚",
    "前面",
    "之前",
    "上一步",
    "上一个",
    "上一轮",
    "其中",
)
_ZH_FOLLOWUP_PREFIX_RE = re.compile(
    r"^(那|那么|那如果|那要是|还有|另外|继续|接着|再|进一步|换句话说|也就是说|同样|反之|相反)"
)
_ZH_SHORT_FOLLOWUP_RE = re.compile(
    r"(详细|展开|具体|举例|举个例|示例|例子|怎么用|为什么|为何|区别|差异|对比|比较|总结|通俗|步骤|注意事项|适用条件|适用场景)"
)
_EN_FOLLOWUP_RE = re.compile(
    r"\b(it|its|they|them|their|this|that|these|those|former|latter|above|previous|earlier"
    r"|elaborate|expand|clarify|follow[- ]?up|for example|give an example|what about|how about)\b",
    re.IGNORECASE,
)

RETRYABLE_ERROR_CODES = frozenset(
    {
        "turn_timeout",
        "provider_unavailable",
        "provider_rate_limited",
        "provider_stream_interrupted",
        "web_search_failed",
        "vision_relay_failed",
        "vision_relay_truncated",
        "workspace_changed",
        "migration_in_progress",
    }
)

LoadCurrentChunksFn = Callable[
    [sqlite3.Connection, str, Sequence[str]], list[StoredChunk]
]
RetrieveFn = Callable[..., list[RankedChunk]]
GenerateAnswerFn = Callable[..., Awaitable[AnswerDraft | AnswerDraftV3]]
ValidateAnswerFn = Callable[..., AnswerContent]

RunKey = tuple[str, str, str]  # (notebook_id, conversation_id, run_id)


class TurnCancelledError(Exception):
    """Raised cooperatively inside worker threads when a turn is cancelled or timed out."""


class CancelTurnResponse(BaseModel):
    """Response returned by ``POST .../turns/{run_id}/cancel``."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    state: Literal["cancelled", "completed"]


@dataclass(frozen=True, slots=True)
class PreparedReplay:
    """Pre-flight result for an idempotent replay of a completed or recent terminal turn."""

    event: Literal["completed", "error", "cancelled"]
    data: dict[str, Any]


@dataclass(slots=True)
class _TerminalRecord:
    request_hash: str
    event: Literal["error", "cancelled"]
    data: dict[str, Any]
    state: Literal["failed", "cancelled"]
    recorded_at: float


@dataclass(slots=True)
class _ActiveRun:
    key: RunKey
    notebook_id: str
    conversation_id: str
    run_id: str
    question: str
    mode: TurnMode
    provider: ProviderName
    sorted_source_ids: list[str]
    request_hash: str
    initial_root: Path
    expected_source_versions: dict[str, int]
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None]
    done_event: asyncio.Event
    exam_selection: TutorQuestionSelection | None = None
    exam_context: str = ""
    exam_images: list[ProviderVisualAttachment] = field(default_factory=list)
    attachment_ids: tuple[str, ...] = ()
    chat_images: list[ProviderVisualAttachment] = field(default_factory=list)
    chat_doc_context: str = ""
    chat_attachment_metas: list[ChatAttachmentMeta] = field(default_factory=list)
    generation_params: dict[str, Any] | None = None
    web_target: str | None = None
    web_citations: list[WebCitation] = field(default_factory=list)
    optional_search: bool = False
    native_search: bool = False
    search_task: asyncio.Task[list[WebCitation]] | None = None
    backup_unavailable: bool = False
    backup_runtime: Any = None
    backup_model: str | None = None
    vision_helper: tuple[Any, str] | None = None
    used_subscription: bool = False
    expected_subscription_login: Any = None
    failover_notice: str | None = None
    vision_relay_notice: str | None = None
    cancel_flag: threading.Event = field(default_factory=threading.Event)
    phase: Literal["running", "cancelling", "committing"] = "running"
    abort_reason: Literal["cancelled", "timeout"] | None = None
    final_state: Literal["completed", "cancelled", "failed"] | None = None
    provider_task: asyncio.Task[AnswerDraft | AnswerDraftV3 | AnswerDraftV4] | None = None
    exec_task: asyncio.Task[None] | None = None
    prefetched_chunks: list[StoredChunk] | None = None
    prefetched_budget_error: WorkspaceError | None = None
    recent_context: list[ConversationContextTurn] = field(default_factory=list)
    learning_aids: LearningAidRequest | None = None
    allowed_learning_kinds: frozenset[LearningAidKind] = field(
        default_factory=frozenset
    )
    visual_review: bool = False
    candidate_image_chunks: list[StoredChunk] = field(default_factory=list)
    retrieved_scope_chunks: list[StoredChunk] = field(default_factory=list)
    chunk_embeddings: dict[str, Any] = field(default_factory=dict)
    embedding_spec: tuple[str, Any | None, str | None] = (DEFAULT_EMBEDDING_MODEL, None, None)
    source_outlines: list[list[str]] = field(default_factory=list)
    raw_source_outlines: dict[str, tuple[int, list[dict[str, Any]]]] = field(default_factory=dict)
    retrieval_strategy: RetrievalStrategy | None = None
    retrieval_mode: RetrievalMode | None = None
    pin_source_ids: list[str] = field(default_factory=list)
    source_meta_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    retrieval_trace: dict[str, Any] | None = None
    source_manifest_text: str | None = None
    v2_retrieval_result: RetrievalV2Result | None = None
    learning_profile: EffectiveLearningProfile | None = None
    course_memories_text: str | None = None
    provider_id: str | None = None
    hub_runtime: Any = None
    selected_model: str | None = None
    reasoning_effort: str | None = None
    response_format: ResponseFormat | None = None
    turn_intent: TurnIntent | None = None
    visual_style: Literal["text_first", "auto", "proactive"] | None = None
    active_skill_ids: list[str] = field(default_factory=list)
    active_skills_meta: list[dict[str, Any]] = field(default_factory=list)
    resolved_metadata: dict[str, Any] = field(default_factory=dict)
    timing_marks: dict[str, float] = field(default_factory=dict)
    regenerate_style: RegenerateStyle | None = None
    target_assistant_message_id: str | None = None
    target_user_message_id: str | None = None
    context_before_position: int | None = None


@dataclass(frozen=True, slots=True)
class PreparedRun:
    """Pre-flight result for a newly registered active turn."""

    run: _ActiveRun


def format_sse_frame(event: str, data: Mapping[str, Any]) -> str:
    """Serialize a single SSE frame with JSON ``data``."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


def compute_request_hash(
    question: str,
    mode: TurnMode,
    sorted_source_ids: Sequence[str],
    *,
    provider: ProviderName = "offline",
    provider_id: str | None = None,
    learning_aids: LearningAidRequest | None = None,
    visual_review: bool = False,
    model: str | None = None,
    reasoning_effort: str | None = None,
    response_format: ResponseFormat | None = None,
    turn_intent: TurnIntent | None = None,
    retrieval_strategy: RetrievalStrategy | None = None,
    exam_selection: TutorQuestionSelection | None = None,
    pin_source_ids: Sequence[str] = (),
    attachment_ids: Sequence[str] = (),
    generation_params: Mapping[str, Any] | None = None,
    web_target: str | None = None,
    visual_style: str | None = None,
    active_skill_ids: Sequence[str] = (),
) -> str:
    """Keep the source-scope digest first and bind turn options for exact replay.

    Offline and non-visual turns without optional overrides keep the legacy SHA-256
    digest. Visual-review consent is included inside the source-scope digest
    before appending any intent digest so ordinary turns never inherit past visual
    turn content, while non-visual follow-ups after model/effort/learning-aid turns
    still match their text scope digest.
    """
    normalized_aids = normalize_learning_aid_request(learning_aids)
    payload: dict[str, Any] = {
        "question": question,
        "mode": mode,
        "selected_source_ids": list(sorted_source_ids),
    }
    if provider != "offline":
        payload["provider"] = provider
    if visual_review:
        payload["visual_review"] = True
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    scope_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    normalized_turn_intent = (
        turn_intent if turn_intent is not None and turn_intent != "auto" else None
    )
    has_extra_intent = (
        normalized_aids is not None
        or model is not None
        or reasoning_effort is not None
        or response_format is not None
        or normalized_turn_intent is not None
        or provider_id is not None
        or retrieval_strategy is not None
        or exam_selection is not None
        or bool(pin_source_ids)
        or bool(attachment_ids)
        or bool(generation_params)
        or web_target is not None
        or visual_style is not None
        or bool(active_skill_ids)
    )
    if not has_extra_intent:
        return scope_digest
    if (
        normalized_aids is not None
        and model is None
        and reasoning_effort is None
        and response_format is None
        and normalized_turn_intent is None
        and provider_id is None
        and retrieval_strategy is None
        and exam_selection is None
        and not pin_source_ids
        and not attachment_ids
        and not generation_params
        and web_target is None
        and visual_style is None
        and not active_skill_ids
    ):
        aid_payload = normalized_aids.model_dump_json().encode("utf-8")
        aid_digest = hashlib.sha256(aid_payload).hexdigest()
        return f"{scope_digest}:{aid_digest}"
    intent_obj: dict[str, Any] = {}
    if visual_style is not None:
        intent_obj["visual_style"] = visual_style
    if active_skill_ids:
        intent_obj["active_skill_ids"] = list(active_skill_ids)
    if web_target:
        intent_obj["web_search_target"] = web_target
    if normalized_aids is not None:
        intent_obj["learning_aids"] = normalized_aids.model_dump(mode="json")
    if provider_id is not None:
        intent_obj["provider_id"] = provider_id
    if model is not None:
        intent_obj["model"] = model
    if reasoning_effort is not None:
        intent_obj["reasoning_effort"] = reasoning_effort
    if response_format is not None:
        intent_obj["response_format"] = response_format
    if normalized_turn_intent is not None:
        intent_obj["turn_intent"] = normalized_turn_intent
    if retrieval_strategy is not None:
        intent_obj["retrieval_strategy"] = retrieval_strategy
    if exam_selection is not None:
        intent_obj["exam_selection"] = exam_selection.model_dump(mode="json")
    if pin_source_ids:
        intent_obj["pin_source_ids"] = list(pin_source_ids)
    if attachment_ids:
        intent_obj["attachment_ids"] = list(attachment_ids)
    if generation_params:
        intent_obj["generation_params"] = dict(generation_params)
    intent_bytes = json.dumps(
        intent_obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    intent_digest = hashlib.sha256(intent_bytes).hexdigest()
    return f"{scope_digest}:{intent_digest}"


def is_followup_question(question: str) -> bool:
    """Heuristically detect follow-up phrasing that refers back to prior turns."""
    cleaned = question.strip()
    if not cleaned:
        return False
    if any(cue in cleaned for cue in _ZH_FOLLOWUP_DEIXIS):
        return True
    if _ZH_FOLLOWUP_PREFIX_RE.search(cleaned):
        return True
    if len(cleaned) <= 18 and _ZH_SHORT_FOLLOWUP_RE.search(cleaned):
        return True
    if _EN_FOLLOWUP_RE.search(cleaned):
        return True
    return False


def _summarize_assistant_for_context(
    content: AnswerContent,
    *,
    max_chars: int = MAX_CONTEXT_ASSISTANT_CHARS,
) -> str:
    return summarize_answer_for_context(content, max_chars=max_chars)


def _context_recipient(run: _ActiveRun) -> str | None:
    if run.provider != "hub" or run.hub_runtime is None:
        return None
    runtime = run.hub_runtime
    return hashlib.sha256(json.dumps([runtime.id, runtime.protocol, runtime.base_url]).encode()).hexdigest()


def _course_scope_hash(run: _ActiveRun) -> str | None:
    """Stable across online chat platforms. Never share with a local CLI."""
    if run.provider == "hub":
        if run.hub_runtime is None or run.hub_runtime.protocol == "local_cli":
            return None
    elif run.provider != "responses":
        return None
    return compute_scope_signature(
        mode=run.mode, provider="hub", sorted_source_ids=run.sorted_source_ids,
        source_versions=run.expected_source_versions, recipient="course-shared-v1",
    )


def _compatible_scopes(
    conn: sqlite3.Connection, run: _ActiveRun, profile: EffectiveLearningProfile,
) -> tuple[str, ...]:
    """First stamp is used for new summaries. Accept old verified stamps without rewriting history."""
    params = dict(mode=run.mode, sorted_source_ids=run.sorted_source_ids,
                  source_versions=run.expected_source_versions, visual_review=run.visual_review)
    own = compute_scope_signature(**params, provider=run.provider, recipient=_context_recipient(run))
    shared = _course_scope_hash(run) if profile.share_across_providers and not run.visual_review else None
    if not shared:
        return (own,)
    stamps = {own, compute_scope_signature(**params, provider="responses")}
    for row in conn.execute(
        "SELECT id, protocol, base_url FROM provider_configs WHERE protocol <> 'local_cli'"
    ):
        recipient = hashlib.sha256(json.dumps([row["id"], row["protocol"], row["base_url"]]).encode()).hexdigest()
        stamps.add(compute_scope_signature(**params, provider="hub", recipient=recipient))
    return (shared, *sorted(stamps))


def _load_scoped_context_from_conn(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    conversation_id: str,
    mode: TurnMode,
    provider: ProviderName,
    sorted_source_ids: Sequence[str],
    expected_source_versions: Mapping[str, int],
    visual_review: bool = False,
    budget: ContextBudgetSpec | None = None,
    scoped_positions: set[int] | None = None,
    recipient: str | None = None,
    accepted_scopes: tuple[str, ...] = (),
    before_position: int | None = None,
) -> list[ConversationContextTurn]:
    """Load bounded recent committed turns proven to match the exact current turn scope.

    Walks backwards contiguously from the latest message in the conversation, respecting
    any persisted ``/compact`` checkpoint. An incompatible scope, mode change,
    source-set change (checked via durable ``answer_turns.request_hash``), or
    stale cited source/index version stops context reuse immediately.
    """
    max_turns = budget.max_turns if budget is not None else MAX_CONTEXT_TURNS
    max_q_chars = budget.max_question_chars if budget is not None else MAX_CONTEXT_QUESTION_CHARS
    max_a_chars = budget.max_assistant_chars if budget is not None else MAX_CONTEXT_ASSISTANT_CHARS
    max_total_chars = budget.max_total_chars if budget is not None else MAX_CONTEXT_TOTAL_CHARS
    sql_limit = -1 if scoped_positions is not None else max(16, max_turns + 4)

    if before_position is not None:
        max_pos_row = connection.execute(
            "SELECT MAX(position) AS max_pos FROM messages WHERE conversation_id = ? AND position < ?",
            (conversation_id, before_position),
        ).fetchone()
    else:
        max_pos_row = connection.execute(
            "SELECT MAX(position) AS max_pos FROM messages WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
    if max_pos_row is None or max_pos_row["max_pos"] is None:
        return []
    expected_end_pos = int(max_pos_row["max_pos"])

    compaction = load_latest_compaction(connection, conversation_id)
    compaction_cutoff = (
        compaction.up_to_position
        if compaction is not None and (before_position is None or compaction.up_to_position < before_position)
        else 0
    )

    if before_position is not None:
        rows = connection.execute(
            "SELECT "
            "  t.request_hash, "
            "  um.position AS user_position, "
            "  um.content_json AS user_content_json, "
            "  am.position AS assistant_position, "
            "  am.content_json AS assistant_content_json "
            "FROM answer_turns AS t "
            "JOIN conversations AS c ON c.id = t.conversation_id "
            "JOIN messages AS um "
            "  ON um.id = t.user_message_id AND um.conversation_id = t.conversation_id "
            "JOIN messages AS am "
            "  ON am.id = t.assistant_message_id AND am.conversation_id = t.conversation_id "
            "WHERE c.notebook_id = ? AND t.conversation_id = ? "
            "  AND um.role = 'user' AND um.status = 'complete' "
            "  AND am.role = 'assistant' AND am.status = 'complete' "
            "  AND am.position > ? AND am.position < ? "
            "ORDER BY am.position DESC "
            "LIMIT ?",
            (notebook_id, conversation_id, compaction_cutoff, before_position, sql_limit),
        ).fetchall()
    else:
        rows = connection.execute(
            "SELECT "
            "  t.request_hash, "
            "  um.position AS user_position, "
            "  um.content_json AS user_content_json, "
            "  am.position AS assistant_position, "
            "  am.content_json AS assistant_content_json "
            "FROM answer_turns AS t "
            "JOIN conversations AS c ON c.id = t.conversation_id "
            "JOIN messages AS um "
            "  ON um.id = t.user_message_id AND um.conversation_id = t.conversation_id "
            "JOIN messages AS am "
            "  ON am.id = t.assistant_message_id AND am.conversation_id = t.conversation_id "
            "WHERE c.notebook_id = ? AND t.conversation_id = ? "
            "  AND um.role = 'user' AND um.status = 'complete' "
            "  AND am.role = 'assistant' AND am.status = 'complete' "
            "  AND am.position > ? "
            "ORDER BY am.position DESC "
            "LIMIT ?",
            (notebook_id, conversation_id, compaction_cutoff, sql_limit),
        ).fetchall()

    signature = compute_scope_signature(
        mode=mode, provider=provider, sorted_source_ids=sorted_source_ids,
        source_versions=expected_source_versions, visual_review=visual_review, recipient=recipient,
    )
    accepted = set(accepted_scopes or (signature,))
    collected_reversed: list[ConversationContextTurn] = []
    used_chars = 0
    scope_broken = False

    for row in rows:
        if len(collected_reversed) >= max_turns:
            break
        am_pos = int(row["assistant_position"])
        um_pos = int(row["user_position"])
        if am_pos != expected_end_pos or um_pos != am_pos - 1:
            scope_broken = True
            break

        try:
            user_content = parse_message_content(row["user_content_json"], role="user")
            assistant_content = parse_message_content(
                row["assistant_content_json"], role="assistant"
            )
        except WorkspaceError:
            scope_broken = True
            break

        if not isinstance(user_content, MessageContent) or not isinstance(
            assistant_content, (AnswerContentV2, AnswerContentV3, AnswerContentV4)
        ):
            scope_broken = True
            break
        # The replay digest only identifies "hub", not the configured recipient.
        # Legacy Hub messages with no server stamp stay visible locally.
        same_channel = assistant_content.provider == provider
        stamped = assistant_content.context_scope_hash
        if (not same_channel or provider == "hub" or isinstance(assistant_content, AnswerContentV4)) and (
            not stamped
            or (stamped not in accepted and assistant_content.shared_context_hash not in accepted)
            or (isinstance(assistant_content, AnswerContentV4) and assistant_content.truncated)
        ):
            scope_broken = True
            break
        if assistant_content.mode != mode or (not same_channel and not is_live_provider(assistant_content.provider)):
            scope_broken = True
            break

        prior_question = user_content.text.strip()
        if not prior_question:
            scope_broken = True
            break

        expected_hash = compute_request_hash(
            prior_question,
            mode,
            sorted_source_ids,
            provider=assistant_content.provider,
            visual_review=visual_review,
        )
        # Learning-aid and model/effort intent affect replay, while the first digest proves text scope.
        scope_digest, _, _ = str(row["request_hash"]).partition(":")
        if not hmac.compare_digest(scope_digest, expected_hash):
            scope_broken = True
            break

        stale_citation = False
        for cit in assistant_content.citations:
            if (
                cit.source_id not in expected_source_versions
                or cit.source_version != expected_source_versions[cit.source_id]
                or cit.index_version != INDEX_VERSION
            ):
                stale_citation = True
                break
        if stale_citation:
            scope_broken = True
            break

        bounded_q = (prior_question + ("\n\n" + user_content.exam_context if user_content.exam_context else ""))[:max_q_chars]
        bounded_a = _summarize_assistant_for_context(
            assistant_content, max_chars=max_a_chars
        )
        if not bounded_a:
            scope_broken = True
            break

        if scoped_positions is not None:
            scoped_positions.add(am_pos)
            expected_end_pos = um_pos - 1
            continue

        turn_chars = len(bounded_q) + len(bounded_a)
        if used_chars + turn_chars > max_total_chars:
            remaining = max_total_chars - used_chars
            if remaining < 64 or len(bounded_q) >= remaining:
                break
            bounded_a = bounded_a[: remaining - len(bounded_q)]
            turn_chars = len(bounded_q) + len(bounded_a)

        collected_reversed.append(
            ConversationContextTurn(question=bounded_q, assistant_text=bounded_a)
        )
        used_chars += turn_chars
        expected_end_pos = um_pos - 1

    collected_reversed.reverse()

    if (
        compaction is not None
        and not scope_broken
        and scoped_positions is None
        and compaction.scope_hash in accepted
        and expected_end_pos == compaction_cutoff
        and not visual_review
        and mode != "sources_only"
        and compaction.summary_text.strip()
    ):
        comp_q = "【此前对话上下文压缩摘要】"
        remaining = max_total_chars - used_chars
        if remaining >= 120:
            max_comp_chars = (
                budget.max_compaction_summary_chars
                if budget is not None
                else max_a_chars
            )
            comp_a = compaction.summary_text.strip()[
                : min(max_comp_chars, remaining - len(comp_q))
            ]
            if comp_a:
                collected_reversed.insert(
                    0,
                    ConversationContextTurn(question=comp_q, assistant_text=comp_a, is_compaction=True),
                )

    return collected_reversed


def _require_conversation(
    connection: sqlite3.Connection, notebook_id: str, conversation_id: str
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT id FROM conversations WHERE id = ? AND notebook_id = ?",
        (conversation_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "not_found", "会话不存在。")
    return row


def _validate_selected_sources(
    connection: sqlite3.Connection,
    notebook_id: str,
    sorted_source_ids: Sequence[str],
) -> dict[str, int]:
    from ..sources import OBSIDIAN_SOURCE_VISIBLE_SQL

    if not sorted_source_ids:
        return {}
    placeholders = ",".join("?" for _ in sorted_source_ids)
    rows = connection.execute(
        f"SELECT id, filename, version, index_status, kind, mime "
        f"FROM sources AS s WHERE s.notebook_id = ? AND s.id IN ({placeholders}) "
        f"AND {OBSIDIAN_SOURCE_VISIBLE_SQL}",
        (notebook_id, *sorted_source_ids),
    ).fetchall()
    if len(rows) != len(sorted_source_ids):
        raise WorkspaceError(404, "not_found", "所选资料不存在或不属于当前课程。")
    versions: dict[str, int] = {}
    for row in rows:
        if (
            not is_indexable_source(
                str(row["kind"]),
                filename=str(row["filename"]),
                mime=str(row["mime"]),
            )
            or row["index_status"] != "ready"
        ):
            raise WorkspaceError(
                409,
                "source_not_ready",
                f"资料「{row['filename']}」尚未建立可用索引，无法用于问答。",
            )
        versions[str(row["id"])] = int(row["version"])
    return versions


def _lookup_committed_turn(
    connection: sqlite3.Connection,
    conversation_id: str,
    run_id: str,
    request_hash: str | None = None,
) -> PreparedReplay | None:
    turn_row = connection.execute(
        "SELECT conversation_id, run_id, request_hash, user_message_id, assistant_message_id "
        "FROM answer_turns WHERE conversation_id = ? AND run_id = ?",
        (conversation_id, run_id),
    ).fetchone()
    if turn_row is None:
        return None
    if request_hash is not None and turn_row["request_hash"] != request_hash:
        raise WorkspaceError(
            409,
            "run_conflict",
            "相同的运行 ID 不能用于不同的提问内容或来源范围。",
        )

    user_id = str(turn_row["user_message_id"])
    assistant_id = str(turn_row["assistant_message_id"])
    msg_rows = connection.execute(
        "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
        "active_version_index, created_at, status "
        "FROM messages WHERE conversation_id = ? AND id IN (?, ?) ORDER BY position ASC",
        (conversation_id, user_id, assistant_id),
    ).fetchall()
    if len(msg_rows) != 2:
        raise WorkspaceError(500, "corrupt_message", "已提交问答关联的消息记录缺失。")
    versions_map = load_message_versions_map(connection, conversation_id, [assistant_id])
    messages = [
        row_to_message(row, versions=versions_map.get(str(row["id"])))
        for row in msg_rows
    ]
    if messages[0].id != user_id or messages[1].id != assistant_id:
        by_id = {msg.id: msg for msg in messages}
        ordered = [by_id.get(user_id), by_id.get(assistant_id)]
        if ordered[0] is None or ordered[1] is None:
            raise WorkspaceError(500, "corrupt_message", "已提交问答关联的消息记录缺失。")
        messages = [ordered[0], ordered[1]]
    if messages[0].role != "user" or messages[1].role != "assistant":
        raise WorkspaceError(500, "corrupt_message", "已提交问答关联的消息角色异常。")

    return PreparedReplay(
        event="completed",
        data={
            "run_id": run_id,
            "messages": [msg.model_dump(mode="json") for msg in messages],
        },
    )


def _lookup_committed_regenerate(
    connection: sqlite3.Connection,
    notebook_id: str,
    conversation_id: str,
    run_id: str,
    *,
    expected_assistant_id: str | None = None,
    expected_user_id: str | None = None,
) -> PreparedReplay | None:
    try:
        ver_row = connection.execute(
            "SELECT message_id FROM message_versions WHERE conversation_id = ? AND run_id = ?",
            (conversation_id, run_id),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    if ver_row is None:
        return None
    assistant_id = str(ver_row["message_id"])
    if expected_assistant_id is not None and assistant_id != expected_assistant_id:
        raise WorkspaceError(
            409,
            "run_conflict",
            "相同的运行 ID 不能用于不同的重新生成目标。",
        )
    user_id = expected_user_id
    if user_id is None:
        turn_row = connection.execute(
            "SELECT user_message_id FROM answer_turns "
            "WHERE conversation_id = ? AND assistant_message_id = ? LIMIT 1",
            (conversation_id, assistant_id),
        ).fetchone()
        if turn_row is not None:
            user_id = str(turn_row["user_message_id"])
        else:
            am_row = connection.execute(
                "SELECT position FROM messages WHERE id = ? AND conversation_id = ?",
                (assistant_id, conversation_id),
            ).fetchone()
            if am_row is not None:
                um_row = connection.execute(
                    "SELECT id FROM messages WHERE conversation_id = ? AND role = 'user' "
                    "AND position < ? ORDER BY position DESC LIMIT 1",
                    (conversation_id, int(am_row["position"])),
                ).fetchone()
                if um_row is not None:
                    user_id = str(um_row["id"])
    if not user_id:
        raise WorkspaceError(500, "corrupt_message", "重新生成关联的原提问消息缺失。")
    msg_rows = connection.execute(
        "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
        "active_version_index, created_at, status "
        "FROM messages WHERE conversation_id = ? AND id IN (?, ?) ORDER BY position ASC",
        (conversation_id, user_id, assistant_id),
    ).fetchall()
    if len(msg_rows) != 2:
        raise WorkspaceError(500, "corrupt_message", "重新生成关联的消息记录缺失。")
    att_map = list_message_attachments_map(connection, notebook_id, [user_id])
    versions_map = load_message_versions_map(connection, conversation_id, [assistant_id])
    by_id = {
        str(row["id"]): row_to_message(
            row,
            attachments=att_map.get(str(row["id"])),
            versions=versions_map.get(str(row["id"])),
        )
        for row in msg_rows
    }
    ordered_user = by_id.get(user_id)
    ordered_assistant = by_id.get(assistant_id)
    if ordered_user is None or ordered_assistant is None:
        raise WorkspaceError(500, "corrupt_message", "重新生成关联的消息记录缺失。")
    return PreparedReplay(
        event="completed",
        data={
            "run_id": run_id,
            "messages": [
                ordered_user.model_dump(mode="json"),
                ordered_assistant.model_dump(mode="json"),
            ],
        },
    )


def _error_from_exception(
    exc: BaseException, *, default_code: str, default_message: str
) -> tuple[str, str, bool]:
    if isinstance(exc, WorkspaceError):
        return exc.code, exc.message, exc.code in RETRYABLE_ERROR_CODES
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "turn_timeout", "本轮检索或生成已超时，请重试。", True
    if isinstance(exc, (ValidationError, ValueError, TypeError)):
        return "invalid_provider_answer", "模型返回内容不符合应用协议，未保存结果。", False
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        retryable = getattr(exc, "retryable", None)
        if not isinstance(retryable, bool):
            retryable = code in RETRYABLE_ERROR_CODES
        message = str(exc) or default_message
        return code, message, retryable
    if isinstance(exc, (OSError, ConnectionError)):
        return "provider_unavailable", "模型服务暂不可用，请重试。", True
    return default_code, default_message, default_code in RETRYABLE_ERROR_CODES


def _model_search_mode(runtime: Any, model: str | None) -> str:
    if not runtime or isinstance(runtime, SubscriptionRecipient):
        return "none"
    entry = runtime.find_model(model or (runtime.models[0].id if runtime.models else ""))
    return entry.web_search_mode if entry else "none"


def _chat_auxiliary(conn: sqlite3.Connection, slot: Literal["vision", "chat_backup"]) -> tuple[Any, str] | None:
    """Snapshot the chosen recipient, without treating a subscription as an empty Hub slot."""
    from ...cloud import policy
    from ..providers.registry import get_codex_slot_model, resolve_slot_runtime

    codex = get_codex_slot_model(conn, slot)
    if codex is not None:
        if not codex or (policy.CLOUD and not policy.local_codex()) or not is_responses_available():
            return None
        return SubscriptionRecipient(), codex
    if slot == "vision":
        helper = resolve_vision_helper_runtime(conn)
        return helper if helper and _model_search_mode(*helper) != "native" else None
    resolved = resolve_slot_runtime(conn, slot)
    if not resolved:
        return None
    runtime, model, _ = resolved
    entry = runtime.find_model(model)
    if not entry or not entry.enabled or entry.web_search_mode == "native":
        return None
    if policy.CLOUD and runtime.protocol in ("local_cli", "codex_siwc") and not policy.is_personal_agy_cli(
        runtime.preset_id, runtime.protocol, persisted=True
    ):
        return None
    return runtime, model


def _describe_recipient(target: tuple[Any, str] | None) -> AttachmentModelRecipient | None:
    if target is None:
        return None
    runtime, model = target
    return AttachmentModelRecipient(
        provider_name=runtime.name, model=model,
        revision="responses" if isinstance(runtime, SubscriptionRecipient) else runtime.recipient_revision,
    )


def _check_displayed_recipients(
    payload: TurnInput | RegenerateTurnInput, primary: Any, model: str | None,
    backup: tuple[Any, str] | None, helper: tuple[Any, str] | None, attachments: bool,
    *, require_recipients: bool,
) -> None:
    shown = payload.recipients
    allow_backup = not payload.web_search and _model_search_mode(primary, model) != "native"
    if shown is None:
        # A Hub ID can be repointed. Only a controlled search carries a separate
        # binding to the provider revision and model, checked by _resolve_search_target
        # before acceptance. Never infer that binding from transport headers.
        unbound_hub = primary is not None and not (payload.web_search and payload.web_search_target)
        if unbound_hub or require_recipients or (allow_backup and backup) or (attachments and helper):
            raise WorkspaceError(409, "model_selection_invalid", "无法确认模型接收方，未发送。请刷新页面并重新选择模型。")
        return
    if (
        shown.primary != (primary.recipient_revision if primary else "responses")
        or not payload.model or model != payload.model
        or (allow_backup and shown.backup != _describe_recipient(backup))
        or (attachments and shown.vision != _describe_recipient(helper))
    ):
        raise WorkspaceError(422, "model_selection_invalid", "模型接收方已变更，未发送。请刷新页面并重新选择模型。")


def _hub_chat_target(conn: sqlite3.Connection, provider_id: str | None, model: str | None, *, web_search: bool):
    from ...cloud import policy
    from ..providers.registry import get_provider_runtime, has_slot_binding, list_providers, resolve_slot_runtime

    slot = resolve_slot_runtime(conn, "chat") if not provider_id or not model else None
    if provider_id:
        try:
            runtime = get_provider_runtime(conn, provider_id, require_enabled=True)
        except WorkspaceError as exc:
            if exc.code not in ("provider_not_found", "provider_unavailable"):
                raise
            raise WorkspaceError(422, "model_selection_invalid", "原平台已停用或删除，请重新选择模型。") from exc
        if not model and slot and slot[0].id == provider_id:
            model = slot[1]
    elif slot:
        runtime = slot[0]
        model = model or slot[1]
    elif has_slot_binding(conn, "chat") or (policy.PERSONAL and policy.CLOUD):
        raise WorkspaceError(422, "model_selection_invalid", "无法确认对话槽位，请重新选择平台和模型。")
    else:
        enabled = [p for p in list_providers(conn) if p.enabled]
        if not enabled:
            raise ProviderUnavailableError("尚未配置可用的模型厂商，请先在「设置 → 模型与厂商」中添加并启用。")
        runtime = get_provider_runtime(conn, enabled[0].id, require_enabled=True)
    model = model or next((m.id for m in runtime.models if m.enabled), None)
    entry = runtime.find_model(model) if model else None
    if not entry or not entry.enabled:
        if web_search:
            from ..providers.web_search import changed
            raise changed()
        raise WorkspaceError(422, "model_selection_invalid", "原对话模型不可用，请重新选择平台和模型。")
    return runtime, model


def _check_chat_recipient(manager: WorkspaceManager, runtime: Any, model: str | None) -> None:
    """Recheck the accepted target, never resolve a changed slot while queued."""
    if isinstance(runtime, SubscriptionRecipient):
        if not is_responses_available():
            raise WorkspaceError(422, "model_selection_invalid", "订阅模型不可用，请重新选择。")
        return
    from ..providers.registry import get_provider_runtime

    try:
        with manager.lease() as store, store.transaction(write=False) as conn:
            current = get_provider_runtime(conn, runtime.id, require_enabled=True)
    except WorkspaceError as exc:
        raise WorkspaceError(422, "model_selection_invalid", "原模型已停用或删除，请重新选择。") from exc
    entry = current.find_model(model) if model else None
    if not entry or not entry.enabled or current.recipient_revision != runtime.recipient_revision:
        raise WorkspaceError(422, "model_selection_invalid", "原模型配置已变更或不可用，请重新选择。")


def _resolve_search_target(conn: sqlite3.Connection, target: str | None, runtime: Any, model: str | None):
    """Validate the chosen destination without consulting an unselected service."""
    from ..providers.registry import is_text_chat_capable
    from ..providers.web_search import changed, load_search

    recipient = runtime.recipient_revision if runtime else "responses"
    suffix = f":{recipient}:{model or ''}"
    entry = runtime.find_model(model or "") if runtime else None
    if runtime and (not entry or not is_text_chat_capable(entry)):
        raise changed()
    from ...cloud import policy
    policy.search()
    if policy.CLOUD and runtime and policy.model_mode(runtime, model or "") == "native":
        if target != "native" + suffix:
            raise changed()
        return None
    if target == "optional" + suffix:
        # Keep the remote consent contract when a separate service is configured.
        if policy.CLOUD and load_search(conn):
            raise changed()
        if not entry or entry.web_search_mode != "optional" or runtime.protocol not in (
            "openai_compat", "anthropic", "gemini",
        ):
            raise WorkspaceError(422, "invalid_input", "当前模型不支持可选联网，请重新选择联网方式。")
        return None
    config = load_search(conn)
    if not config or target != config.revision + suffix:
        raise changed()
    if entry and entry.web_search_mode == "native":
        raise WorkspaceError(422, "invalid_input", "原生联网模型无法关闭联网，请勿同时使用外部搜索。")
    return config


class TurnService:
    """Orchestrates validated course Q&A turns, SSE streams, cancellation, and persistence.

    Intended FastAPI lifespan wiring (in ``backend/app.py``):
        Construct once during lifespan startup after ``app.state.workspace`` is set
        (passing ``app.state.workspace``, or ``None`` if startup failed so routes
        surface ``app.state.workspace_error`` cleanly), attach to
        ``app.state.turn_service``, and await ``await app.state.turn_service.aclose()``
        in lifespan teardown:

        ```python
        app.state.turn_service = TurnService(
            app.state.workspace,
            load_current_chunks=load_current_chunks,
            retrieve=retrieve,
            generate_answer=generate_answer,
            validate_answer=validate_answer,
            provider_name="offline",
        )
        try:
            yield
        finally:
            await app.state.turn_service.aclose()
        ```
    """

    def __init__(
        self,
        workspace_manager: WorkspaceManager | None = None,
        *,
        load_current_chunks: LoadCurrentChunksFn,
        retrieve: RetrieveFn,
        generate_answer: GenerateAnswerFn,
        validate_answer: ValidateAnswerFn,
        provider_name: ProviderName = "offline",
        responses_available_fn: Callable[[], bool] | None = None,
        visual_review_available_fn: Callable[[], bool] | None = None,
        min_score: float | None = None,
        max_concurrent_runs: int = DEFAULT_MAX_CONCURRENT_RUNS,
        turn_timeout_seconds: float = DEFAULT_TURN_TIMEOUT_SECONDS,
        terminal_ttl_seconds: float = DEFAULT_TERMINAL_TTL_SECONDS,
        max_terminal_entries: int = DEFAULT_MAX_TERMINAL_ENTRIES,
        disconnect_poll_interval: float = DISCONNECT_POLL_INTERVAL_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if provider_name not in ("offline", "responses", "hub"):
            raise ValueError(f"Unsupported provider_name: {provider_name}")
        if max_concurrent_runs < 1:
            raise ValueError("max_concurrent_runs must be >= 1")
        if turn_timeout_seconds <= 0:
            raise ValueError("turn_timeout_seconds must be > 0")
        if terminal_ttl_seconds < 0:
            raise ValueError("terminal_ttl_seconds must be >= 0")
        if max_terminal_entries < 0:
            raise ValueError("max_terminal_entries must be >= 0")

        self.workspace_manager = workspace_manager
        self._load_current_chunks = load_current_chunks
        self._retrieve = retrieve
        self._generate_answer = generate_answer
        self._validate_answer = validate_answer
        self._provider_name: ProviderName = provider_name
        self._responses_available_fn: Callable[[], bool] = (
            responses_available_fn
            if responses_available_fn is not None
            else is_responses_available
        )
        self._visual_review_available_fn: Callable[[], bool] = (
            visual_review_available_fn
            if visual_review_available_fn is not None
            else is_visual_review_available
        )
        self._min_score = min_score
        self._max_concurrent_runs = max_concurrent_runs
        self._turn_timeout_seconds = turn_timeout_seconds
        self._terminal_ttl_seconds = terminal_ttl_seconds
        self._max_terminal_entries = max_terminal_entries
        self._disconnect_poll_interval = disconnect_poll_interval
        self._monotonic = monotonic

        (
            self._retrieve_requires_min_score,
            self._retrieve_accepts_evidence_preference,
        ) = self._detect_retrieval_options(retrieve)
        self._retrieve_is_async = inspect.iscoroutinefunction(retrieve)
        self._is_default_retrieve = retrieve is default_retrieve

        self._lock = threading.Lock()
        self._active_runs: dict[RunKey, _ActiveRun] = {}
        self._terminal_runs: OrderedDict[RunKey, _TerminalRecord] = OrderedDict()
        self._commit_seq = 0
        self._closed = False

    def get_provider_capability(self) -> KnowledgeProviderCapability:
        """Return default provider and local availability of Responses, Hub, and visual review."""
        hub_available = False
        hub_vision_available = False
        attachment_vision_helper = None
        attachment_chat_backup = None
        if self.workspace_manager is not None:
            try:
                from ..providers.registry import has_enabled_chat_provider, resolve_slot_runtime

                with self.workspace_manager.lease() as store:
                    with store.transaction(write=False) as conn:
                        hub_available = has_enabled_chat_provider(conn)
                        hub_vision_available = resolve_slot_runtime(conn, "vision") is not None
                        try:
                            attachment_vision_helper = _describe_recipient(_chat_auxiliary(conn, "vision"))
                            attachment_chat_backup = _describe_recipient(_chat_auxiliary(conn, "chat_backup"))
                        except WorkspaceError:
                            # Recipient lookup can fail independently of general chat availability.
                            pass
            except Exception:
                hub_available = False
                hub_vision_available = False
        responses_vision = bool(self._visual_review_available_fn())
        return KnowledgeProviderCapability(
            default_provider="offline",
            responses_available=bool(self._responses_available_fn()),
            visual_review_available=responses_vision or hub_vision_available,
            responses_visual_review_available=responses_vision,
            hub_available=hub_available,
            hub_vision_available=hub_vision_available,
            attachment_vision_helper=attachment_vision_helper,
            attachment_chat_backup=attachment_chat_backup,
        )

    @staticmethod
    def _detect_retrieval_options(retrieve: RetrieveFn) -> tuple[bool, bool]:
        try:
            parameters = inspect.signature(retrieve).parameters
        except (TypeError, ValueError):
            return True, False
        min_score = parameters.get("min_score")
        return (
            min_score is not None and min_score.default is inspect.Parameter.empty,
            "prefer_explanations" in parameters,
        )

    def _evict_expired_terminal_locked(self) -> None:
        now = self._monotonic()
        expired_keys = [
            key
            for key, record in self._terminal_runs.items()
            if (now - record.recorded_at) >= self._terminal_ttl_seconds
        ]
        for key in expired_keys:
            self._terminal_runs.pop(key, None)

    def _record_terminal_locked(self, key: RunKey, record: _TerminalRecord) -> None:
        self._evict_expired_terminal_locked()
        self._terminal_runs.pop(key, None)
        if self._max_terminal_entries == 0:
            return
        while len(self._terminal_runs) >= self._max_terminal_entries:
            self._terminal_runs.popitem(last=False)
        self._terminal_runs[key] = record

    async def prepare_turn(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        conversation_id: str,
        payload: TurnInput,
        *, require_recipients: bool = False,
    ) -> PreparedReplay | PreparedRun:
        """Validate turn pre-flight checks, handle idempotent replays, and start active runs."""
        t_prepare_start = time.perf_counter()
        question = payload.question
        mode = payload.mode
        provider: ProviderName = (
            payload.provider
            if "provider" in payload.model_fields_set
            else self._provider_name
        )
        provider_id: str | None = (
            payload.provider_id.strip()
            if isinstance(payload.provider_id, str) and payload.provider_id.strip()
            else None
        )
        from ...cloud import policy
        if policy.CLOUD and provider == "responses":
            policy.require_inference()
        if policy.CLOUD and payload.exam_selection and not policy.PERSONAL:
            policy.forbidden()
        if payload.web_search:
            policy.search()
        visual_review = bool(payload.visual_review)
        selected_model = payload.model
        reasoning_effort = payload.reasoning_effort
        retrieval_strategy = payload.retrieval_strategy
        response_format: ResponseFormat | None = (
            payload.response_format if is_live_provider(provider) else None
        )
        turn_intent: TurnIntent | None = (
            payload.turn_intent if is_live_provider(provider) else None
        )
        raw_source_ids = [str(uid) for uid in payload.selected_source_ids]
        pin_source_ids = sorted({str(uid) for uid in payload.pin_source_ids})
        attachment_ids = tuple(str(uid) for uid in payload.attachment_ids)
        explicit_gen_params = (
            payload.generation_params.resolve_effective()
            if payload.generation_params is not None
            else None
        )
        if payload.web_search and (mode == "sources_only" or not is_live_provider(provider)):
            raise WorkspaceError(422, "invalid_input", "仅限资料和离线模式不能开启联网搜索。")
        if payload.web_search and (
            not payload.web_search_target or not selected_model or (provider == "hub" and not provider_id)
        ):
            raise WorkspaceError(422, "invalid_input", "请重新选择联网接收方和模型后发送。")
        if payload.exam_selection and (mode == "sources_only" or not is_live_provider(provider)):
            raise WorkspaceError(422, "forge_exam_turn_mode", "发送试题请使用支持课程对话的在线模型与混合或自由问答模式。")

        if mode == "free" and raw_source_ids:
            raise WorkspaceError(
                422, "invalid_input", "自由问答模式不能选择课程资料。"
            )
        if mode == "sources_only" and not raw_source_ids and not attachment_ids:
            raise WorkspaceError(
                422, "sources_required", "仅限资料模式至少需要选择一份可检索资料。"
            )

        sorted_source_ids = sorted(raw_source_ids)
        if pin_source_ids and not set(pin_source_ids).issubset(set(sorted_source_ids)):
            raise WorkspaceError(
                422,
                "invalid_input",
                "置顶资料必须包含在当前选中的资料范围内。",
            )
        normalized_aids = normalize_learning_aid_request(payload.learning_aids)
        allowed_learning_kinds: frozenset[LearningAidKind] = (
            normalized_aids.allowed_kinds()
            if normalized_aids is not None
            else frozenset()
        )
        run_id = str(payload.run_id)
        request_hash = compute_request_hash(
            question,
            mode,
            sorted_source_ids,
            provider=provider,
            provider_id=provider_id,
            learning_aids=normalized_aids,
            visual_review=visual_review,
            model=selected_model,
            reasoning_effort=reasoning_effort,
            response_format=response_format,
            turn_intent=turn_intent,
            retrieval_strategy=retrieval_strategy,
            exam_selection=payload.exam_selection,
            pin_source_ids=pin_source_ids,
            attachment_ids=attachment_ids,
            generation_params=explicit_gen_params,
            web_target=payload.web_search_target if payload.web_search else None,
            visual_style=payload.visual_style,
            active_skill_ids=payload.active_skill_ids,
        )
        key: RunKey = (notebook_id, conversation_id, run_id)

        with self._lock:
            if self._closed:
                raise WorkspaceError(
                    503, "service_unavailable", "问答服务正在关闭，无法发起新请求。"
                )
            self._evict_expired_terminal_locked()
            seq0 = self._commit_seq

        # 1. Validate notebook/conversation ownership and check committed history first.
        with manager.lease() as store:
            initial_root = store.root
            with store.transaction(write=False) as conn:
                require_notebook(conn, notebook_id)
                _require_conversation(conn, notebook_id, conversation_id)
                committed = _lookup_committed_turn(
                    conn, conversation_id, run_id, request_hash
                )
        if committed is not None:
            return committed

        # 2. Check in-memory active and short-lived terminal state for this run_id.
        with self._lock:
            if self._closed:
                raise WorkspaceError(
                    503, "service_unavailable", "问答服务正在关闭，无法发起新请求。"
                )
            self._evict_expired_terminal_locked()
            replay_or_none = self._check_existing_run_locked(key, request_hash)
            if replay_or_none is not None:
                return replay_or_none
            need_recheck = self._commit_seq != seq0

        if need_recheck:
            with manager.lease() as store:
                initial_root = store.root
                with store.transaction(write=False) as conn:
                    require_notebook(conn, notebook_id)
                    _require_conversation(conn, notebook_id, conversation_id)
                    committed = _lookup_committed_turn(
                        conn, conversation_id, run_id, request_hash
                    )
            if committed is not None:
                return committed

        # 2.5 Enforce live provider and visual-review availability AFTER replay checks
        #     so committed turns remain replayable even after disabling live/visual paths.
        hub_runtime = None
        backup_runtime = None
        backup_model: str | None = None
        vision_helper: tuple[Any, str] | None = None
        chat_images: list[ProviderVisualAttachment] = []
        chat_doc_context = ""
        chat_attachment_metas: list[ChatAttachmentMeta] = []
        if provider == "responses" and not self._responses_available_fn():
            raise ProviderUnavailableError(
                "订阅未登录或已过期，请在电脑端的桌面应用中重新登录 Codex。" if policy.local_codex() else
                "真实订阅回答通道当前未启用或未授权，请先启用并完成本机授权。"
            )
        backup_unavailable = False
        expected_subscription_login: Any = None
        if is_live_provider(provider):
            from ... import subscription as _sub
            from ..providers.registry import get_codex_slot_model, has_slot_binding

            try:
                expected_subscription_login = _sub.current_request_login()
            except _sub.AuthorizationRequired as exc:
                if provider == "responses":
                    raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
                expected_subscription_login = None

            with manager.lease() as store, store.transaction(write=False) as conn:
                if provider == "responses":
                    provider_id = None
                    selected_model = selected_model or get_codex_slot_model(conn, "chat") or None
                else:
                    hub_runtime, selected_model = _hub_chat_target(
                        conn, provider_id, selected_model, web_search=payload.web_search
                    )
                    provider_id = hub_runtime.id
                backup = _chat_auxiliary(conn, "chat_backup")
                if backup:
                    backup_runtime, backup_model = backup
                else:
                    backup_unavailable = has_slot_binding(conn, "chat_backup")
                if attachment_ids:
                    vision_helper = _chat_auxiliary(conn, "vision")
                _check_displayed_recipients(
                    payload, hub_runtime, selected_model, backup, vision_helper, bool(attachment_ids),
                    require_recipients=require_recipients,
                )

        capability = _model_search_mode(hub_runtime, selected_model)
        if policy.CLOUD and hub_runtime:
            chosen = selected_model or (hub_runtime.models[0].id if hub_runtime.models else "")
            capability = policy.model_mode(hub_runtime, chosen)
        if policy.CLOUD and capability == "native" and not payload.web_search:
            policy.forbidden()
        if capability == "native" and mode == "sources_only":
            raise WorkspaceError(422, "invalid_input", "原生联网模型无法关闭联网，请切换模型后使用仅限资料。")
        if payload.web_search or capability == "native" or _model_search_mode(backup_runtime, backup_model) == "native":
            backup_runtime = None
            backup_model = None
            backup_unavailable = False
        optional_search = False
        if payload.web_search:
            with manager.lease() as store, store.transaction(write=False) as conn:
                _resolve_search_target(conn, payload.web_search_target, hub_runtime, selected_model)
            optional_search = bool(payload.web_search_target and payload.web_search_target.startswith("optional:"))
        if attachment_ids:
            with manager.lease() as store:
                with store.transaction(write=False) as conn:
                    chat_images, chat_docs, chat_attachment_metas = load_chat_attachments_for_turn(
                        conn, notebook_id, attachment_ids
                    )
            if chat_docs:
                chat_doc_context = "\n\n".join(
                    f"【本轮临时附带文档：{fname}】\n{txt}" for fname, txt in chat_docs
                )
        if visual_review:
            if not is_live_provider(provider):
                raise WorkspaceError(
                    422,
                    "visual_review_unavailable",
                    "视觉复核仅支持在在线模型通道中使用。",
                )
            if mode == "free":
                raise WorkspaceError(
                    422,
                    "visual_review_unavailable",
                    "自由问答模式不使用课程资料，无法启用视觉复核。",
                )
            if not sorted_source_ids:
                raise WorkspaceError(
                    422,
                    "visual_review_unavailable",
                    "请先选择包含图表的已索引资料后再启用视觉复核。",
                )
            if provider == "hub" and not self._hub_accepts_images(hub_runtime, selected_model):
                raise WorkspaceError(
                    422,
                    "visual_review_unavailable",
                    "当前模型无法读取课件原图，请切换到支持图片的模型或关闭原图复核。",
                )
            if provider == "responses" and not self._visual_review_available_fn():
                reason = (
                    get_visual_review_unavailable_reason()
                    or "视觉复核当前不可用，请确认已启用视觉复核、完成本机授权并配置支持图像输入的模型。"
                )
                raise WorkspaceError(503, "visual_review_unavailable", reason)

        # 3. Validate current source ownership and readiness before checking concurrency slots.
        if sorted_source_ids:
            try:
                from ..obsidian.mount_service import refresh_mounted_obsidian_files_fast

                refresh_mounted_obsidian_files_fast(manager, notebook_id)
            except Exception as obs_exc:
                logging.getLogger(__name__).warning("Obsidian fast mtime refresh skipped: %s", obs_exc)
            with manager.lease() as store:
                initial_root = store.root
                with store.transaction(write=False) as conn:
                    require_notebook(conn, notebook_id)
                    _require_conversation(conn, notebook_id, conversation_id)
                    committed = _lookup_committed_turn(
                        conn, conversation_id, run_id, request_hash
                    )
                    if committed is not None:
                        return committed
                    (
                        expected_source_versions,
                        prefetched_chunks,
                        prefetched_budget_error,
                    ) = self._preflight_source_readiness(
                        conn, notebook_id, sorted_source_ids
                    )
        else:
            expected_source_versions = {}
            prefetched_chunks = []
            prefetched_budget_error = None

        # 4. Atomically re-check same-ID races, enforce concurrency limits, and launch run.
        while True:
            with self._lock:
                if self._closed:
                    raise WorkspaceError(
                        503,
                        "service_unavailable",
                        "问答服务正在关闭，无法发起新请求。",
                    )
                self._evict_expired_terminal_locked()
                replay_or_none = self._check_existing_run_locked(key, request_hash)
                if replay_or_none is not None:
                    return replay_or_none
                if self._commit_seq != seq0:
                    seq_changed = True
                else:
                    seq_changed = False
                    for active_key in self._active_runs:
                        if (
                            active_key[0] == notebook_id
                            and active_key[1] == conversation_id
                        ):
                            raise WorkspaceError(
                                409,
                                "turn_busy",
                                "当前会话已有正在进行的问答，请等待完成或先停止。",
                            )
                    if len(self._active_runs) >= self._max_concurrent_runs:
                        raise WorkspaceError(
                            409,
                            "turn_busy",
                            "当前服务并发问答数已达上限，请稍后重试。",
                        )

                    run = _ActiveRun(
                        key=key,
                        notebook_id=notebook_id,
                        conversation_id=conversation_id,
                        run_id=run_id,
                        question=question,
                        mode=mode,
                        provider=provider,
                        sorted_source_ids=sorted_source_ids,
                        request_hash=request_hash,
                        initial_root=initial_root,
                        expected_source_versions=expected_source_versions,
                        queue=asyncio.Queue(),
                        done_event=asyncio.Event(),
                        exam_selection=payload.exam_selection,
                        attachment_ids=attachment_ids,
                        chat_images=chat_images,
                        chat_doc_context=chat_doc_context,
                        chat_attachment_metas=chat_attachment_metas,
                        generation_params=explicit_gen_params,
                        web_target=payload.web_search_target if payload.web_search else None,
                        optional_search=optional_search,
                        native_search=capability == "native",
                        backup_unavailable=backup_unavailable,
                        backup_runtime=backup_runtime,
                        backup_model=backup_model,
                        vision_helper=vision_helper,
                        used_subscription=(provider == "responses"),
                        expected_subscription_login=expected_subscription_login,
                        prefetched_chunks=prefetched_chunks,
                        prefetched_budget_error=prefetched_budget_error,
                        learning_aids=normalized_aids,
                        allowed_learning_kinds=allowed_learning_kinds,
                        visual_review=visual_review,
                        provider_id=provider_id,
                        hub_runtime=hub_runtime,
                        retrieval_strategy=retrieval_strategy,
                        selected_model=selected_model,
                        reasoning_effort=reasoning_effort,
                        response_format=response_format,
                        turn_intent=turn_intent,
                        visual_style=payload.visual_style if is_live_provider(provider) else None,
                        active_skill_ids=list(payload.active_skill_ids or []),
                        pin_source_ids=pin_source_ids,
                        timing_marks={
                            "t_prepare_start": t_prepare_start,
                            "t_prepare_done": time.perf_counter(),
                        },
                    )
                    self._active_runs[key] = run
                    run.exec_task = asyncio.create_task(
                        self._execute_run(run, manager),
                        name=f"turn-{run_id}",
                    )
                    return PreparedRun(run=run)

            if seq_changed:
                with self._lock:
                    seq0 = self._commit_seq
                with manager.lease() as store:
                    initial_root = store.root
                    with store.transaction(write=False) as conn:
                        require_notebook(conn, notebook_id)
                        _require_conversation(conn, notebook_id, conversation_id)
                        committed = _lookup_committed_turn(
                            conn, conversation_id, run_id, request_hash
                        )
                        if committed is None and sorted_source_ids:
                            (
                                expected_source_versions,
                                prefetched_chunks,
                                prefetched_budget_error,
                            ) = self._preflight_source_readiness(
                                conn, notebook_id, sorted_source_ids
                            )
                if committed is not None:
                    return committed

    async def prepare_regenerate_turn(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        conversation_id: str,
        assistant_message_id: str,
        payload: RegenerateTurnInput,
        *, require_recipients: bool = False,
    ) -> PreparedReplay | PreparedRun:
        """Prepare an in-place regeneration of an existing assistant message with a style preset."""
        t_prepare_start = time.perf_counter()
        run_id = str(payload.run_id)
        style: RegenerateStyle = payload.style
        fields = payload.model_fields_set

        with self._lock:
            if self._closed:
                raise WorkspaceError(
                    503, "service_unavailable", "问答服务正在关闭，无法发起新请求。"
                )
            self._evict_expired_terminal_locked()
            seq0 = self._commit_seq

        # 1. Inspect target assistant message, paired user message, attachments & saved turn metadata.
        with manager.lease() as store:
            initial_root = store.root
            with store.transaction(write=False) as conn:
                require_notebook(conn, notebook_id)
                _require_conversation(conn, notebook_id, conversation_id)

                am_row = conn.execute(
                    "SELECT id, position, role, content_json, status "
                    "FROM messages WHERE id = ? AND conversation_id = ?",
                    (assistant_message_id, conversation_id),
                ).fetchone()
                if am_row is None or am_row["role"] != "assistant" or am_row["status"] != "complete":
                    raise WorkspaceError(404, "not_found", "未找到可重新生成的助手回答。")

                turn_row = conn.execute(
                    "SELECT user_message_id, request_meta_json FROM answer_turns "
                    "WHERE conversation_id = ? AND assistant_message_id = ? LIMIT 1",
                    (conversation_id, assistant_message_id),
                ).fetchone()

                user_message_id: str | None = (
                    str(turn_row["user_message_id"]) if turn_row is not None else None
                )
                saved_meta: dict[str, Any] = {}
                if turn_row is not None and turn_row["request_meta_json"]:
                    with suppress(TypeError, ValueError):
                        loaded_meta = json.loads(turn_row["request_meta_json"])
                        if isinstance(loaded_meta, dict):
                            saved_meta = loaded_meta

                if user_message_id is None:
                    um_fallback = conn.execute(
                        "SELECT id FROM messages WHERE conversation_id = ? AND role = 'user' "
                        "AND status = 'complete' AND position < ? ORDER BY position DESC LIMIT 1",
                        (conversation_id, int(am_row["position"])),
                    ).fetchone()
                    if um_fallback is not None:
                        user_message_id = str(um_fallback["id"])

                if user_message_id is None:
                    raise WorkspaceError(
                        422, "invalid_input", "无法找到该回答对应的原提问，无法重新生成。"
                    )

                committed = _lookup_committed_regenerate(
                    conn,
                    notebook_id,
                    conversation_id,
                    run_id,
                    expected_assistant_id=assistant_message_id,
                    expected_user_id=user_message_id,
                )
                if committed is not None:
                    return committed

                um_row = conn.execute(
                    "SELECT id, position, role, content_json, status "
                    "FROM messages WHERE id = ? AND conversation_id = ?",
                    (user_message_id, conversation_id),
                ).fetchone()
                if um_row is None or um_row["role"] != "user":
                    raise WorkspaceError(
                        422, "invalid_input", "无法找到该回答对应的原提问，无法重新生成。"
                    )

                user_content = parse_message_content(um_row["content_json"], role="user")
                if not isinstance(user_content, MessageContent) or not user_content.text.strip():
                    raise WorkspaceError(422, "invalid_input", "原提问内容为空，无法重新生成。")
                question = user_content.text.strip()
                exam_context = user_content.exam_context or ""
                user_position = int(um_row["position"])

                assistant_content = parse_message_content(am_row["content_json"], role="assistant")
                orig_mode: TurnMode = (
                    assistant_content.mode
                    if isinstance(assistant_content, (AnswerContentV2, AnswerContentV3, AnswerContentV4))
                    else "mixed"
                )
                orig_provider: ProviderName = (
                    assistant_content.provider
                    if isinstance(assistant_content, (AnswerContentV2, AnswerContentV3, AnswerContentV4))
                    else self._provider_name
                )
                orig_model: str | None = (
                    assistant_content.model
                    if isinstance(assistant_content, (AnswerContentV2, AnswerContentV3, AnswerContentV4))
                    else None
                )
                orig_effort: str | None = (
                    assistant_content.reasoning_effort
                    if isinstance(assistant_content, (AnswerContentV2, AnswerContentV3, AnswerContentV4))
                    else None
                )
                orig_format: ResponseFormat | None = (
                    "v4"
                    if isinstance(assistant_content, AnswerContentV4)
                    else ("v3" if isinstance(assistant_content, AnswerContentV3) else None)
                )
                orig_citations = (
                    list(assistant_content.citations)
                    if isinstance(assistant_content, (AnswerContentV2, AnswerContentV3, AnswerContentV4))
                    else []
                )

                # Load bound question images (if exam question screenshots were sent)
                exam_images: list[ProviderVisualAttachment] = []
                q_img_rows = conn.execute(
                    "SELECT position, mime, content FROM conversation_question_images "
                    "WHERE message_id = ? ORDER BY position ASC",
                    (user_message_id,),
                ).fetchall()
                if q_img_rows:
                    import base64

                    for q_img in q_img_rows:
                        mime = str(q_img["mime"])
                        raw_bytes = bytes(q_img["content"])
                        if mime not in ("image/png", "image/jpeg", "image/webp") or not raw_bytes:
                            continue
                        b64 = base64.b64encode(raw_bytes).decode("ascii")
                        exam_images.append(
                            ProviderVisualAttachment(
                                citation_id=f"Q{int(q_img['position'])}",
                                asset_id=f"qimg_{user_message_id[:10]}_{int(q_img['position'])}",
                                mime=mime,  # type: ignore[arg-type]
                                data_url=f"data:{mime};base64,{b64}",
                                byte_size=len(raw_bytes),
                                width=1,
                                height=1,
                                sha256=hashlib.sha256(raw_bytes).hexdigest(),
                                label=f"原题截图 {int(q_img['position'])}",
                                purpose="exam_question",
                            )
                        )

                # Load bound chat attachments from the original user message
                bound_att_rows = conn.execute(
                    "SELECT id FROM chat_attachments "
                    "WHERE notebook_id = ? AND message_id = ? ORDER BY created_at ASC",
                    (notebook_id, user_message_id),
                ).fetchall()
                attachment_ids = tuple(str(r["id"]) for r in bound_att_rows)
                chat_images: list[ProviderVisualAttachment] = []
                chat_doc_context = ""
                chat_attachment_metas: list[ChatAttachmentMeta] = []
                if attachment_ids:
                    chat_images, chat_docs, chat_attachment_metas = load_chat_attachments_for_turn(
                        conn, notebook_id, attachment_ids
                    )
                    if chat_docs:
                        chat_doc_context = "\n\n".join(
                            f"【本轮临时附带文档：{fname}】\n{txt}" for fname, txt in chat_docs
                        )

                # Resolve effective mode, provider, sources & options
                mode: TurnMode = (
                    payload.mode
                    if "mode" in fields and payload.mode is not None
                    else (
                        saved_meta.get("mode")
                        if saved_meta.get("mode") in ("sources_only", "mixed", "free")
                        else orig_mode
                    )
                )
                provider: ProviderName = (
                    payload.provider
                    if "provider" in fields and payload.provider is not None
                    else (
                        saved_meta.get("provider")
                        if saved_meta.get("provider") in ("offline", "responses", "hub")
                        else orig_provider
                    )
                )
                provider_id: str | None = (
                    payload.provider_id.strip()
                    if "provider_id" in fields and isinstance(payload.provider_id, str) and payload.provider_id.strip()
                    else (
                        str(saved_meta["provider_id"]).strip()
                        if isinstance(saved_meta.get("provider_id"), str) and str(saved_meta["provider_id"]).strip()
                        else None
                    )
                )
                selected_model: str | None = (
                    payload.model
                    if "model" in fields and payload.model is not None
                    else (
                        str(saved_meta["model"])
                        if isinstance(saved_meta.get("model"), str) and saved_meta.get("model")
                        else orig_model
                    )
                )
                reasoning_effort: str | None = (
                    payload.reasoning_effort
                    if "reasoning_effort" in fields and payload.reasoning_effort is not None
                    else (
                        str(saved_meta["reasoning_effort"])
                        if isinstance(saved_meta.get("reasoning_effort"), str) and saved_meta.get("reasoning_effort")
                        else orig_effort
                    )
                )
                response_format: ResponseFormat | None = (
                    (
                        payload.response_format
                        if "response_format" in fields and payload.response_format is not None
                        else (
                            saved_meta.get("response_format")
                            if saved_meta.get("response_format") in ("v2", "v3", "v4")
                            else (orig_format or "v4")
                        )
                    )
                    if is_live_provider(provider)
                    else None
                )
                visual_review = bool(
                    payload.visual_review
                    if "visual_review" in fields and payload.visual_review is not None
                    else saved_meta.get("visual_review", False)
                )
                retrieval_strategy: RetrievalStrategy | None = (
                    payload.retrieval_strategy
                    if "retrieval_strategy" in fields and payload.retrieval_strategy is not None
                    else saved_meta.get("retrieval_strategy")
                )
                turn_intent: TurnIntent | None = (
                    (
                        payload.turn_intent
                        if "turn_intent" in fields and payload.turn_intent is not None
                        else saved_meta.get("turn_intent")
                    )
                    if is_live_provider(provider)
                    else None
                )
                visual_style = (
                    (
                        payload.visual_style
                        if "visual_style" in fields and payload.visual_style is not None
                        else saved_meta.get("visual_style")
                    )
                    if is_live_provider(provider)
                    else None
                )
                active_skill_ids = list(
                    payload.active_skill_ids
                    if "active_skill_ids" in fields and payload.active_skill_ids is not None
                    else (saved_meta.get("active_skill_ids") or [])
                )
                normalized_aids = normalize_learning_aid_request(payload.learning_aids)
                allowed_learning_kinds: frozenset[LearningAidKind] = (
                    normalized_aids.allowed_kinds()
                    if normalized_aids is not None
                    else frozenset()
                )
                explicit_gen_params = (
                    payload.generation_params.resolve_effective()
                    if payload.generation_params is not None
                    else None
                )

                # Resolve source IDs: prefer original turn's selected_source_ids, then cited sources, then payload fallback
                candidate_source_ids: list[str] = []
                if mode != "free":
                    meta_sids = saved_meta.get("selected_source_ids")
                    if isinstance(meta_sids, list) and meta_sids:
                        candidate_source_ids = [str(sid) for sid in meta_sids if isinstance(sid, str)]
                    elif orig_citations:
                        candidate_source_ids = sorted({c.source_id for c in orig_citations})
                    elif payload.selected_source_ids:
                        candidate_source_ids = [str(uid) for uid in payload.selected_source_ids]

                    # Filter to sources that still exist and are ready in this notebook
                    if candidate_source_ids:
                        from ..sources import OBSIDIAN_SOURCE_VISIBLE_SQL

                        ph = ",".join("?" for _ in candidate_source_ids)
                        ready_rows = conn.execute(
                            f"SELECT id, filename, kind, mime, index_status FROM sources AS s "
                            f"WHERE s.notebook_id = ? AND s.id IN ({ph}) AND {OBSIDIAN_SOURCE_VISIBLE_SQL}",
                            (notebook_id, *candidate_source_ids),
                        ).fetchall()
                        ready_ids = {
                            str(r["id"])
                            for r in ready_rows
                            if r["index_status"] == "ready"
                            and is_indexable_source(
                                str(r["kind"]), filename=str(r["filename"]), mime=str(r["mime"])
                            )
                        }
                        candidate_source_ids = sorted(sid for sid in set(candidate_source_ids) if sid in ready_ids)
                sorted_source_ids = sorted(set(candidate_source_ids))
                pin_source_ids = sorted(
                    sid
                    for sid in (saved_meta.get("pin_source_ids") or [])
                    if isinstance(sid, str) and sid in sorted_source_ids
                )

        # Enforce cloud policy & mode invariants identically to prepare_turn
        from ...cloud import policy
        if policy.CLOUD and provider == "responses":
            policy.require_inference()
        if payload.web_search:
            policy.search()
        if payload.web_search and (mode == "sources_only" or not is_live_provider(provider)):
            raise WorkspaceError(422, "invalid_input", "仅限资料和离线模式不能开启联网搜索。")
        if payload.web_search and (
            not payload.web_search_target or not selected_model or (provider == "hub" and not provider_id)
        ):
            raise WorkspaceError(422, "invalid_input", "请重新选择联网接收方和模型后发送。")
        if mode == "sources_only" and not sorted_source_ids and not attachment_ids:
            raise WorkspaceError(
                422, "sources_required", "仅限资料模式至少需要选择一份可检索资料。"
            )

        base_hash = compute_request_hash(
            question,
            mode,
            sorted_source_ids,
            provider=provider,
            provider_id=provider_id,
            learning_aids=normalized_aids,
            visual_review=visual_review,
            model=selected_model,
            reasoning_effort=reasoning_effort,
            response_format=response_format,
            turn_intent=turn_intent,
            retrieval_strategy=retrieval_strategy,
            pin_source_ids=pin_source_ids,
            attachment_ids=attachment_ids,
            generation_params=explicit_gen_params,
            web_target=payload.web_search_target if payload.web_search else None,
            visual_style=visual_style,
            active_skill_ids=active_skill_ids,
        )
        regen_suffix = hashlib.sha256(
            f"regen:{assistant_message_id}:{style}".encode("utf-8")
        ).hexdigest()[:16]
        request_hash = f"{base_hash}:regen:{regen_suffix}"
        key: RunKey = (notebook_id, conversation_id, run_id)

        with self._lock:
            if self._closed:
                raise WorkspaceError(
                    503, "service_unavailable", "问答服务正在关闭，无法发起新请求。"
                )
            self._evict_expired_terminal_locked()
            replay_or_none = self._check_existing_run_locked(key, request_hash)
            if replay_or_none is not None:
                return replay_or_none
            need_recheck = self._commit_seq != seq0

        if need_recheck:
            with manager.lease() as store:
                initial_root = store.root
                with store.transaction(write=False) as conn:
                    committed = _lookup_committed_regenerate(
                        conn,
                        notebook_id,
                        conversation_id,
                        run_id,
                        expected_assistant_id=assistant_message_id,
                        expected_user_id=user_message_id,
                    )
            if committed is not None:
                return committed

        hub_runtime = None
        backup_runtime = None
        backup_model: str | None = None
        vision_helper: tuple[Any, str] | None = None
        if provider == "responses" and not self._responses_available_fn():
            raise ProviderUnavailableError(
                "订阅未登录或已过期，请在电脑端的桌面应用中重新登录 Codex。" if policy.local_codex() else
                "真实订阅回答通道当前未启用或未授权，请先启用并完成本机授权。"
            )
        backup_unavailable = False
        expected_subscription_login: Any = None
        if is_live_provider(provider):
            from ... import subscription as _sub
            from ..providers.registry import get_codex_slot_model, has_slot_binding

            try:
                expected_subscription_login = _sub.current_request_login()
            except _sub.AuthorizationRequired as exc:
                if provider == "responses":
                    raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
                expected_subscription_login = None

            with manager.lease() as store, store.transaction(write=False) as conn:
                if provider == "responses":
                    provider_id = None
                    selected_model = selected_model or get_codex_slot_model(conn, "chat") or None
                else:
                    hub_runtime, selected_model = _hub_chat_target(
                        conn, provider_id, selected_model, web_search=payload.web_search
                    )
                    provider_id = hub_runtime.id
                backup = _chat_auxiliary(conn, "chat_backup")
                if backup:
                    backup_runtime, backup_model = backup
                else:
                    backup_unavailable = has_slot_binding(conn, "chat_backup")
                if attachment_ids:
                    vision_helper = _chat_auxiliary(conn, "vision")
                _check_displayed_recipients(
                    payload, hub_runtime, selected_model, backup, vision_helper, bool(attachment_ids),
                    require_recipients=require_recipients,
                )

        capability = _model_search_mode(hub_runtime, selected_model)
        if policy.CLOUD and hub_runtime:
            chosen = selected_model or (hub_runtime.models[0].id if hub_runtime.models else "")
            capability = policy.model_mode(hub_runtime, chosen)
        if policy.CLOUD and capability == "native" and not payload.web_search:
            policy.forbidden()
        if capability == "native" and mode == "sources_only":
            raise WorkspaceError(422, "invalid_input", "原生联网模型无法关闭联网，请切换模型后使用仅限资料。")
        if payload.web_search or capability == "native" or _model_search_mode(backup_runtime, backup_model) == "native":
            backup_runtime = None
            backup_model = None
            backup_unavailable = False
        optional_search = False
        if payload.web_search:
            with manager.lease() as store, store.transaction(write=False) as conn:
                _resolve_search_target(conn, payload.web_search_target, hub_runtime, selected_model)
            optional_search = bool(payload.web_search_target and payload.web_search_target.startswith("optional:"))

        if visual_review and (not is_live_provider(provider) or mode == "free" or not sorted_source_ids):
            visual_review = False

        if sorted_source_ids:
            with manager.lease() as store:
                initial_root = store.root
                with store.transaction(write=False) as conn:
                    (
                        expected_source_versions,
                        prefetched_chunks,
                        prefetched_budget_error,
                    ) = self._preflight_source_readiness(
                        conn, notebook_id, sorted_source_ids
                    )
        else:
            expected_source_versions = {}
            prefetched_chunks = []
            prefetched_budget_error = None

        with self._lock:
            if self._closed:
                raise WorkspaceError(
                    503, "service_unavailable", "问答服务正在关闭，无法发起新请求。"
                )
            self._evict_expired_terminal_locked()
            replay_or_none = self._check_existing_run_locked(key, request_hash)
            if replay_or_none is not None:
                return replay_or_none
            for active_key in self._active_runs:
                if active_key[0] == notebook_id and active_key[1] == conversation_id:
                    raise WorkspaceError(
                        409,
                        "turn_busy",
                        "当前会话已有正在进行的问答，请等待完成或先停止。",
                    )
            if len(self._active_runs) >= self._max_concurrent_runs:
                raise WorkspaceError(
                    409,
                    "turn_busy",
                    "当前服务并发问答数已达上限，请稍后重试。",
                )
            run = _ActiveRun(
                key=key,
                notebook_id=notebook_id,
                conversation_id=conversation_id,
                run_id=run_id,
                question=question,
                mode=mode,
                provider=provider,
                sorted_source_ids=sorted_source_ids,
                request_hash=request_hash,
                initial_root=initial_root,
                expected_source_versions=expected_source_versions,
                queue=asyncio.Queue(),
                done_event=asyncio.Event(),
                exam_context=exam_context,
                exam_images=exam_images,
                attachment_ids=attachment_ids,
                chat_images=chat_images,
                chat_doc_context=chat_doc_context,
                chat_attachment_metas=chat_attachment_metas,
                generation_params=explicit_gen_params,
                web_target=payload.web_search_target if payload.web_search else None,
                optional_search=optional_search,
                native_search=capability == "native",
                backup_unavailable=backup_unavailable,
                backup_runtime=backup_runtime,
                backup_model=backup_model,
                vision_helper=vision_helper,
                used_subscription=(provider == "responses"),
                expected_subscription_login=expected_subscription_login,
                prefetched_chunks=prefetched_chunks,
                prefetched_budget_error=prefetched_budget_error,
                learning_aids=normalized_aids,
                allowed_learning_kinds=allowed_learning_kinds,
                visual_review=visual_review,
                provider_id=provider_id,
                hub_runtime=hub_runtime,
                retrieval_strategy=retrieval_strategy,
                selected_model=selected_model,
                reasoning_effort=reasoning_effort,
                response_format=response_format,
                turn_intent=turn_intent,
                visual_style=visual_style,
                active_skill_ids=active_skill_ids,
                pin_source_ids=pin_source_ids,
                regenerate_style=style,
                target_assistant_message_id=assistant_message_id,
                target_user_message_id=user_message_id,
                context_before_position=user_position,
                timing_marks={
                    "t_prepare_start": t_prepare_start,
                    "t_prepare_done": time.perf_counter(),
                },
            )
            self._active_runs[key] = run
            run.exec_task = asyncio.create_task(
                self._execute_run(run, manager),
                name=f"regen-{run_id}",
            )
            return PreparedRun(run=run)

    def _preflight_source_readiness(
        self,
        connection: sqlite3.Connection,
        notebook_id: str,
        sorted_source_ids: Sequence[str],
    ) -> tuple[dict[str, int], list[StoredChunk] | None, WorkspaceError | None]:
        versions = _validate_selected_sources(
            connection, notebook_id, sorted_source_ids
        )
        try:
            chunks = self._load_current_chunks(
                connection, notebook_id, list(sorted_source_ids)
            )
        except WorkspaceError as exc:
            if exc.code == "retrieval_budget_exceeded":
                return versions, None, exc
            raise
        if len(chunks) <= MAX_CANDIDATE_CHUNKS:
            for chunk in chunks:
                if (
                    chunk.notebook_id != notebook_id
                    or chunk.source_id not in versions
                    or chunk.source_version != versions[chunk.source_id]
                    or chunk.index_version != INDEX_VERSION
                ):
                    raise WorkspaceError(
                        409,
                        "source_not_ready",
                        "所选资料索引与当前版本不一致，请重试。",
                    )
        return versions, chunks, None

    def _check_existing_run_locked(
        self, key: RunKey, request_hash: str
    ) -> PreparedReplay | None:
        active = self._active_runs.get(key)
        if active is not None:
            if active.request_hash != request_hash:
                raise WorkspaceError(
                    409,
                    "run_conflict",
                    "相同的运行 ID 不能用于不同的提问内容或来源范围。",
                )
            raise WorkspaceError(
                409,
                "turn_busy",
                "该问答仍在处理中，请稍候。",
            )
        term = self._terminal_runs.get(key)
        if term is not None:
            if term.request_hash != request_hash:
                raise WorkspaceError(
                    409,
                    "run_conflict",
                    "相同的运行 ID 不能用于不同的提问内容或来源范围。",
                )
            return PreparedReplay(event=term.event, data=dict(term.data))
        return None

    def _request_cancel_locked(
        self, run: _ActiveRun, reason: Literal["cancelled", "timeout"]
    ) -> bool:
        if run.search_task is not None:
            run.search_task.cancel()
        if run.phase == "committing":
            return False
        if run.phase == "running":
            run.phase = "cancelling"
            run.abort_reason = reason
            run.cancel_flag.set()
            if run.provider_task is not None and not run.provider_task.done():
                run.provider_task.cancel()
            return True
        # Already cancelling: preserve explicit cancel if already set, otherwise update if needed.
        if run.abort_reason is None:
            run.abort_reason = reason
        run.cancel_flag.set()
        if run.provider_task is not None and not run.provider_task.done():
            run.provider_task.cancel()
        return True

    def request_disconnect_cancel(
        self, notebook_id: str, conversation_id: str, run_id: str
    ) -> None:
        """Cancel an active uncommitted run synchronously when its SSE stream disconnects."""
        key: RunKey = (notebook_id, conversation_id, run_id)
        with self._lock:
            run = self._active_runs.get(key)
            if run is None:
                return
            self._request_cancel_locked(run, "cancelled")

    async def wait_for_run_settlement(
        self, notebook_id: str, conversation_id: str, run_id: str
    ) -> None:
        """Wait until an active run has closed its provider and finished state cleanup."""
        key: RunKey = (notebook_id, conversation_id, run_id)
        with self._lock:
            run = self._active_runs.get(key)
        if run is not None:
            await run.done_event.wait()

    async def cancel_turn(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        conversation_id: str,
        run_id: str,
    ) -> CancelTurnResponse:
        """Cancel an uncommitted turn, reject committing runs, or return terminal state."""
        with self._lock:
            seq0 = self._commit_seq

        with manager.lease() as store:
            with store.transaction(write=False) as conn:
                require_notebook(conn, notebook_id)
                _require_conversation(conn, notebook_id, conversation_id)

        key: RunKey = (notebook_id, conversation_id, run_id)
        run_to_wait: _ActiveRun | None = None
        terminal_state: Literal["cancelled", "completed"] | None = None

        with self._lock:
            self._evict_expired_terminal_locked()
            run = self._active_runs.get(key)
            if run is not None:
                if run.phase == "committing":
                    raise WorkspaceError(
                        409,
                        "turn_committing",
                        "当前回答正在保存，无法取消。",
                    )
                self._request_cancel_locked(run, "cancelled")
                run_to_wait = run
            else:
                term = self._terminal_runs.get(key)
                if term is not None:
                    if term.state == "cancelled":
                        terminal_state = "cancelled"
                    else:
                        raise WorkspaceError(
                            404,
                            "turn_not_found",
                            "未找到可取消的问答运行记录。",
                        )

        if run_to_wait is not None:
            await run_to_wait.done_event.wait()
            if run_to_wait.final_state == "completed":
                return CancelTurnResponse(run_id=run_id, state="completed")
            if run_to_wait.final_state == "cancelled":
                return CancelTurnResponse(run_id=run_id, state="cancelled")
            raise WorkspaceError(
                404, "turn_not_found", "未找到可取消的问答运行记录。"
            )

        if terminal_state is not None:
            return CancelTurnResponse(run_id=run_id, state=terminal_state)

        # Not active and not in recent failed/cancelled retention: check durable commits.
        with manager.lease() as store:
            with store.transaction(write=False) as conn:
                committed = _lookup_committed_turn(conn, conversation_id, run_id)
                if committed is None:
                    committed = _lookup_committed_regenerate(conn, notebook_id, conversation_id, run_id)
        if committed is not None:
            return CancelTurnResponse(run_id=run_id, state="completed")

        # Handle rare boundary where run moved from _active_runs during lookup.
        with self._lock:
            commit_changed = self._commit_seq != seq0
            self._evict_expired_terminal_locked()
            term = self._terminal_runs.get(key)
            if term is not None and term.state == "cancelled":
                return CancelTurnResponse(run_id=run_id, state="cancelled")
        if commit_changed:
            with manager.lease() as store:
                with store.transaction(write=False) as conn:
                    if (
                        _lookup_committed_turn(conn, conversation_id, run_id) is not None
                        or _lookup_committed_regenerate(conn, notebook_id, conversation_id, run_id) is not None
                    ):
                        return CancelTurnResponse(run_id=run_id, state="completed")

        raise WorkspaceError(
            404, "turn_not_found", "未找到可取消的问答运行记录。"
        )

    def has_active_turn(self, notebook_id: str, conversation_id: str) -> bool:
        return any(key[:2] == (notebook_id, conversation_id) for key in self._active_runs)

    async def stream_run(
        self,
        run: _ActiveRun,
        *,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[str]:
        """Yield SSE frames for an active run and cancel on premature client disconnect."""
        stream_finished = False
        try:
            while True:
                if not run.queue.empty():
                    item = run.queue.get_nowait()
                else:
                    get_task = asyncio.create_task(run.queue.get())
                    heartbeat = time.monotonic() + SSE_HEARTBEAT_SECONDS
                    try:
                        while not get_task.done():
                            await asyncio.wait(
                                {get_task}, timeout=self._disconnect_poll_interval
                            )
                            if (
                                not get_task.done()
                                and is_disconnected is not None
                                and await is_disconnected()
                            ):
                                return
                            if not get_task.done() and time.monotonic() >= heartbeat:
                                # Transport only: retain the single pending queue read.
                                yield ": keep-alive\n\n"
                                heartbeat = time.monotonic() + SSE_HEARTBEAT_SECONDS
                        item = get_task.result()
                    finally:
                        if not get_task.done():
                            get_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await get_task

                if item is None:
                    stream_finished = True
                    break
                event_name, payload = item
                if (
                    event_name == "delta"
                    and "t_sse_first_delta_write" not in run.timing_marks
                ):
                    run.timing_marks["t_sse_first_delta_write"] = time.perf_counter()
                yield format_sse_frame(event_name, payload)
        finally:
            if not stream_finished:
                self.request_disconnect_cancel(
                    run.notebook_id, run.conversation_id, run.run_id
                )

    async def aclose(self) -> None:
        """Stop remaining uncommitted runs on shutdown while letting committing runs settle."""
        with self._lock:
            self._closed = True
            cancellable: list[tuple[_ActiveRun, asyncio.Task[None]]] = []
            committing_tasks: list[asyncio.Task[None]] = []
            for run in self._active_runs.values():
                if run.phase == "committing":
                    if run.exec_task is not None:
                        committing_tasks.append(run.exec_task)
                else:
                    self._request_cancel_locked(run, "cancelled")
                    if run.exec_task is not None:
                        cancellable.append((run, run.exec_task))

        if cancellable:
            cancellable_tasks = [task for _, task in cancellable]
            _done, pending = await asyncio.wait(cancellable_tasks, timeout=5.0)
            if pending:
                to_cancel: list[asyncio.Task[None]] = []
                to_wait: list[asyncio.Task[None]] = []
                for run, task in cancellable:
                    if task in pending:
                        with self._lock:
                            is_committing = run.phase == "committing"
                        if is_committing:
                            to_wait.append(task)
                        else:
                            task.cancel()
                            to_cancel.append(task)
                if to_cancel:
                    await asyncio.gather(*to_cancel, return_exceptions=True)
                if to_wait:
                    await asyncio.gather(*to_wait, return_exceptions=True)

        if committing_tasks:
            await asyncio.gather(*committing_tasks, return_exceptions=True)

    async def _execute_run(self, run: _ActiveRun, manager: WorkspaceManager) -> None:
        from ..providers.adapters import bind_recipient_check

        def check_recipient(cfg: Any, model: str) -> None:
            _check_chat_recipient(manager, cfg, model)

        effective_turn_timeout = resolve_turn_timeout_seconds(
            self._turn_timeout_seconds,
            reasoning_effort=run.reasoning_effort,
            provider=run.provider,
        )
        deadline = self._monotonic() + effective_turn_timeout
        try:
            evidence: list[ProviderEvidence] = []
            citations_by_id: dict[str, CitationSnapshot] = {}
            visual_attachments: list[ProviderVisualAttachment] = []
            exam_images: list[ProviderVisualAttachment] = list(run.exam_images)
            if run.hub_runtime is not None:
                _check_chat_recipient(manager, run.hub_runtime, run.selected_model)
            direct_chat_images = self._supports_direct_image_attach(run) if run.chat_images else False
            if run.chat_images and run.provider == "responses" and run.selected_model:
                # A failed catalog lookup must never redirect a photo to a different helper.
                from .provider import get_model_catalog_response

                catalog = await get_model_catalog_response()
                entry = next((m for m in catalog.models if m.slug == run.selected_model), None)
                if not catalog.available or entry is None:
                    raise WorkspaceError(422, "model_selection_invalid", "无法确认订阅主模型，未发送图片，请重新选择。")
                if entry.supports_vision and not direct_chat_images:
                    raise WorkspaceError(422, "vision_model_required", "当前未启用订阅图片输入，未发送图片，请重新选择。")
                direct_chat_images = entry.supports_vision
                if self._abort_if_stopped(run):
                    return
            if run.exam_selection is not None:
                if run.exam_selection.screenshots and not self._supports_direct_image_attach(run):
                    raise WorkspaceError(422, "forge_exam_vision_required", "当前模型不支持图片输入。请换用视觉模型，或取消题目截图。")
                run.exam_context, exam_images = await asyncio.to_thread(self._prepare_exam_bundle, run, manager)
                run.exam_images = exam_images
                if self._abort_if_stopped(run):
                    return

            if run.web_target:
                await self._emit_status(run, "retrieving")
                if self._abort_if_stopped(run):
                    return
                config = self._check_web_target(run, manager)
                if config:
                    from ..providers.web_search import search

                    run.search_task = asyncio.create_task(search(config, run.question))
                    try:
                        run.web_citations = await asyncio.wait_for(
                            run.search_task, timeout=max(0, deadline - self._monotonic())
                        )
                    finally:
                        run.search_task = None
                    if self._abort_if_stopped(run):
                        return

            if is_live_provider(run.provider):
                run.timing_marks["t_history_start"] = time.perf_counter()
                run.recent_context = await asyncio.to_thread(
                    self._load_scoped_context, run, manager
                )
                run.timing_marks["t_history_done"] = time.perf_counter()
                if self._abort_if_stopped(run):
                    return
            else:
                def _load_offline_profile() -> EffectiveLearningProfile | None:
                    with manager.lease() as store:
                        with store.transaction(write=False) as conn:
                            return resolve_effective_learning_profile(conn, run.notebook_id)

                with suppress(WorkspaceError, sqlite3.Error):
                    run.learning_profile = await asyncio.to_thread(_load_offline_profile)

            if run.visual_style is not None:
                if run.learning_profile is not None:
                    run.learning_profile = run.learning_profile.model_copy(
                        update={"ui_preference": run.visual_style}
                    )
                else:
                    run.learning_profile = EffectiveLearningProfile(
                        ui_preference=run.visual_style
                    )

            # Resolve Level-2 discipline & Level-3 extra/global SKILL.md rules (section-sliced, hard-capped)
            def _load_turn_skills():
                from ..skills import resolve_skills_prompt

                with manager.lease() as store:
                    with store.transaction(write=False) as conn:
                        return resolve_skills_prompt(
                            conn,
                            run.notebook_id,
                            scope="chat",
                            turn_extra_skill_ids=run.active_skill_ids,
                        )

            with suppress(WorkspaceError, sqlite3.Error):
                skills_bundle = await asyncio.to_thread(_load_turn_skills)
                if skills_bundle and skills_bundle.prompt_block:
                    base_prof = run.learning_profile or EffectiveLearningProfile()
                    run.learning_profile = base_prof.model_copy(
                        update={"skills_prompt": skills_bundle.prompt_block}
                    )
                    run.active_skills_meta = [
                        {
                            "id": item.id,
                            "name": item.name,
                            "category": item.category,
                            "role": item.role,
                            "chars": item.chars,
                        }
                        for item in skills_bundle.active_skills
                    ]
                    if run.retrieval_trace is None:
                        run.retrieval_trace = {"active_skills": run.active_skills_meta}
                    else:
                        run.retrieval_trace = {
                            **run.retrieval_trace,
                            "active_skills": run.active_skills_meta,
                        }
            if run.generation_params is None and run.learning_profile is not None:
                profile_gen = run.learning_profile.generation_params.resolve_effective()
                if profile_gen:
                    run.generation_params = profile_gen

            # Dual-path temporary chat image handling:
            # 1) Native multimodal active model -> pass images directly (zero indexing delay).
            # 2) Text-only active model -> auto-relay via configured Vision Helper model.
            turn_chat_images: list[ProviderVisualAttachment] = []
            if run.chat_images:
                if not is_live_provider(run.provider):
                    raise WorkspaceError(
                        422,
                        "vision_model_required",
                        "当前处于离线模式，无法识图。请切换为支持视觉的在线模型后再发送图片。",
                    )
                if direct_chat_images:
                    turn_chat_images = list(run.chat_images)
                elif run.vision_helper is not None:
                    await self._emit_status(run, "retrieving")
                    vision_rt, vision_mod = run.vision_helper
                    if isinstance(vision_rt, SubscriptionRecipient):
                        from ... import subscription as _sub

                        run.used_subscription = True
                        if run.expected_subscription_login is None:
                            try:
                                run.expected_subscription_login = _sub.current_request_login()
                            except _sub.AuthorizationRequired as exc:
                                raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
                    _check_chat_recipient(manager, vision_rt, vision_mod)
                    with bind_recipient_check(check_recipient):
                        transcribed, relay_notice = await transcribe_images_with_vision_relay(
                            run.chat_images,
                            vision_runtime=vision_rt,
                            vision_model=vision_mod,
                            user_question=run.question,
                            timeout_seconds=min(60.0, max(20.0, deadline - self._monotonic())),
                        )
                    run.vision_relay_notice = relay_notice
                    relay_block = f"【视觉模型识图转写（共 {len(run.chat_images)} 张上传图片）】\n{transcribed}"
                    run.chat_doc_context = (
                        f"{run.chat_doc_context}\n\n{relay_block}".strip()
                        if run.chat_doc_context
                        else relay_block
                    )
                    if self._abort_if_stopped(run):
                        return
                else:
                    raise WorkspaceError(
                        422,
                        "vision_model_required",
                        "当前模型不支持图片，请切换支持看图的模型。",
                    )

            if run.mode != "free" and run.sorted_source_ids:
                await self._emit_status(run, "retrieving")
                if self._abort_if_stopped(run):
                    return

                run.timing_marks["t_retrieval_start"] = time.perf_counter()
                ranked = await self._run_retrieval_stage(run, manager, deadline)
                run.timing_marks["t_retrieval_done"] = time.perf_counter()
                if ranked is None:
                    return
                if run.visual_review:
                    visual_chunks = select_visual_candidate_chunks(
                        run.question, ranked, run.candidate_image_chunks
                    )
                    run.candidate_image_chunks = []
                    if not visual_chunks:
                        has_scanned_pdf = any(
                            isinstance(item.chunk.locator, PdfLocator)
                            and item.chunk.text.startswith("[扫描页OCR]")
                            for item in ranked
                        )
                        raise WorkspaceError(
                            422,
                            "visual_review_no_image",
                            no_eligible_image_message(
                                has_scanned_pdf_match=has_scanned_pdf
                            ),
                        )
                    (
                        evidence,
                        citations_by_id,
                        visual_targets,
                    ) = self._build_visual_evidence_and_citations(
                        run, ranked, visual_chunks
                    )
                    prepared_visuals = await self._prepare_visual_attachments(
                        run, manager, visual_targets, deadline
                    )
                    if prepared_visuals is None:
                        return
                    visual_attachments = prepared_visuals
                else:
                    evidence, citations_by_id = self._build_evidence_and_citations(
                        run, ranked
                    )
                    # Standalone image direct multimodal attachment: when selected sources include
                    # standalone image(s) and the active model supports vision, attach the verified
                    # raster image(s) so pasting a screenshot in chat answers directly from the image.
                    if is_live_provider(run.provider) and citations_by_id:
                        standalone_img_targets = [
                            (cid, snap)
                            for cid, snap in citations_by_id.items()
                            if isinstance(snap.locator, ImageLocator)
                        ]
                        if standalone_img_targets and self._supports_direct_image_attach(run):
                            direct_visuals = await asyncio.to_thread(
                                self._prepare_standalone_image_attachments_sync,
                                run,
                                manager,
                                standalone_img_targets[:2],
                            )
                            if direct_visuals:
                                visual_attachments = direct_visuals

            if self._abort_if_stopped(run):
                return

            if run.mode == "sources_only" and not evidence and not turn_chat_images and not run.chat_doc_context:
                if run.response_format == "v4":
                    draft_empty: AnswerDraft | AnswerDraftV3 | AnswerDraftV4 = AnswerDraftV4(
                        raw_text=INSUFFICIENT_EVIDENCE_MARKDOWN,
                        is_insufficient=True,
                    )
                elif run.response_format == "v3":
                    draft_empty = AnswerDraftV3(
                        blocks=[
                            MarkdownRichBlock(
                                kind="markdown",
                                origin="insufficient",
                                basis=None,
                                markdown=INSUFFICIENT_EVIDENCE_MARKDOWN,
                                citation_ids=[],
                            )
                        ]
                    )
                else:
                    draft_empty = AnswerDraft(
                        parts=[
                            AnswerPart(
                                origin="insufficient",
                                markdown=INSUFFICIENT_EVIDENCE_MARKDOWN,
                                citation_ids=[],
                            )
                        ]
                    )
                validated = self._validate_answer_strict(
                    draft_empty,
                    run.mode,
                    run.provider,
                    {},
                    allowed_learning_kinds=frozenset(),
                    allowed_rich_kinds=frozenset(),
                    model=run.selected_model,
                    reasoning_effort=run.reasoning_effort,
                    retrieval_trace=(
                        run.retrieval_trace if run.response_format == "v4" else None
                    ),
                )
            else:
                await self._emit_status(run, "answering")
                if self._abort_if_stopped(run):
                    return

                image_citation_ids = [
                    cid
                    for cid, snap in citations_by_id.items()
                    if isinstance(snap.locator, (SlideLocator, DocxLocator))
                    and snap.locator.object_kind == "image"
                    and bool(snap.locator.asset_id)
                ]
                run.timing_marks["t_provider_start"] = time.perf_counter()
                if run.web_target:
                    self._check_web_target(run, manager)
                with bind_recipient_check(check_recipient):
                    draft = await self._run_provider_stage(
                        run,
                        evidence,
                        deadline,
                        visual_attachments=[*exam_images, *turn_chat_images, *visual_attachments],
                        image_citation_ids=image_citation_ids,
                    )
                if draft is None:
                    return
                allowed_rich = (
                    frozenset()
                    if run.response_format == "v4"
                    else allowed_v3_block_kinds_for_request(
                        run.learning_aids,
                        has_image_citations=bool(image_citation_ids),
                        learning_profile=run.learning_profile,
                        question=run.question,
                        mode=run.mode,
                    )
                )
                resolved_model = run.resolved_metadata.get("model") or run.selected_model
                resolved_effort = (
                    run.resolved_metadata.get("reasoning_effort")
                    if "reasoning_effort" in run.resolved_metadata
                    else run.reasoning_effort
                )
                raw_usage = run.resolved_metadata.get("usage")
                resolved_usage = (
                    AnswerUsage.model_validate(raw_usage)
                    if isinstance(raw_usage, Mapping)
                    else None
                )
                timing_breakdown = (
                    self._build_timing_breakdown(run)
                    if run.response_format == "v4"
                    else None
                )
                validated = self._validate_answer_strict(
                    draft,
                    run.mode,
                    run.provider,
                    citations_by_id,
                    allowed_learning_kinds=run.allowed_learning_kinds,
                    allowed_rich_kinds=allowed_rich,
                    include_followup=bool(
                        run.learning_profile and run.learning_profile.followup_suggestion_enabled
                    ),
                    turn_intent=run.turn_intent,
                    pedagogy_meta=getattr(draft, "pedagogy_meta", None),
                    model=resolved_model if isinstance(resolved_model, str) else None,
                    reasoning_effort=(
                        resolved_effort if isinstance(resolved_effort, str) else None
                    ),
                    usage=resolved_usage,
                    retrieval_mode=(
                        run.retrieval_mode
                        if is_live_provider(run.provider) and evidence
                        else None
                    ),
                    retrieval_trace=(
                        run.retrieval_trace if run.response_format == "v4" else None
                    ),
                    timing=timing_breakdown,
                )
                if isinstance(validated, AnswerContentV4) and (
                    run.failover_notice or run.vision_relay_notice
                ):
                    validated = validated.model_copy(
                        update={
                            "failover_notice": run.failover_notice,
                            "vision_relay_notice": run.vision_relay_notice,
                        }
                    )

            if run.web_target or run.native_search:
                references = run.web_citations or list(run.resolved_metadata.get("web_citations", ()))
                validated = validated.model_copy(update={"web_citations": references, "web_search": True})

            if run.used_subscription:
                from ... import subscription as _sub

                try:
                    _sub.verify_commit_login(run.expected_subscription_login)
                except _sub.AuthorizationRequired as exc:
                    raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc

            # Atomically claim commit permission; cannot cancel once in "committing".
            with self._lock:
                if run.phase != "running" or run.cancel_flag.is_set():
                    reason = run.abort_reason or "cancelled"
                else:
                    run.phase = "committing"
                    reason = None
            if reason is not None:
                self._finalize_abort(run, reason)
                return

            await self._emit_status(run, "saving")
            commit_future = asyncio.ensure_future(
                asyncio.to_thread(self._commit_turn, run, manager, validated)
            )
            while not commit_future.done():
                try:
                    await asyncio.shield(commit_future)
                except asyncio.CancelledError:
                    # A run already holding commit authority must settle with its actual outcome.
                    pass
            messages = commit_future.result()
            self._finalize_completed(run, messages)

            # Record course learning memory asynchronously without blocking the user reply.
            if (
                is_live_provider(run.provider)
                and not run.visual_review and not validated.web_search
                and run.learning_profile is not None
                and run.learning_profile.memory_enabled
                and len(messages) == 2
            ):
                is_insufficient = (
                    (
                        isinstance(validated, AnswerContentV2)
                        and len(validated.parts) == 1
                        and validated.parts[0].origin == "insufficient"
                    )
                    or (
                        isinstance(validated, AnswerContentV3)
                        and len(validated.blocks) == 1
                        and isinstance(validated.blocks[0], MarkdownRichBlock)
                        and validated.blocks[0].origin == "insufficient"
                    )
                    or (
                        isinstance(validated, AnswerContentV4)
                        and validated.mode == "sources_only"
                        and validated.raw_text.strip().startswith(INSUFFICIENT_EVIDENCE_MARKDOWN)
                    )
                )
                if not is_insufficient:
                    answer_summary = summarize_answer_for_context(validated, max_chars=4_000)
                    cited_files = [c.filename for c in validated.citations]
                    asyncio.create_task(
                        asyncio.to_thread(
                            record_turn_memory_sync,
                            manager,
                            initial_root=run.initial_root,
                            notebook_id=run.notebook_id,
                            conversation_id=run.conversation_id,
                            assistant_message_id=messages[1].id,
                            question=run.question,
                            answer_text=answer_summary,
                            cited_filenames=cited_files,
                        ),
                        name=f"turn-memory-{run.run_id[:8]}",
                    )
                    with suppress(Exception):
                        from ..learning_profile import (
                            record_chat_question_gaps_sync,
                            schedule_background_memory_extraction,
                        )

                        asyncio.create_task(
                            asyncio.to_thread(
                                record_chat_question_gaps_sync,
                                manager,
                                initial_root=run.initial_root,
                                notebook_id=run.notebook_id,
                                conversation_id=run.conversation_id,
                                assistant_message_id=messages[1].id,
                                question=run.question,
                                answer_text=answer_summary,
                            ),
                            name=f"chat-gap-tag-{run.run_id[:8]}",
                        )
                        # Regenerating an old answer does not opt its question into a new batch.
                        if run.target_assistant_message_id is None:
                            schedule_background_memory_extraction(
                                manager, notebook_id=run.notebook_id, initial_root=run.initial_root,
                                assistant_id=messages[1].id,
                            )
        except asyncio.CancelledError:
            self._finalize_abort(run, run.abort_reason or "cancelled")
        except TurnCancelledError:
            self._finalize_abort(run, run.abort_reason or "cancelled")
        except Exception as exc:
            # If cancellation or timeout already triggered, honor abort state instead of error.
            with self._lock:
                abort_reason = run.abort_reason
                is_cancelling = run.phase == "cancelling" or run.cancel_flag.is_set()
            if is_cancelling:
                self._finalize_abort(run, abort_reason or "cancelled")
                return
            code, message, retryable = _error_from_exception(
                exc,
                default_code="turn_failed",
                default_message="回答生成或保存失败，请重试。",
            )
            self._finalize_error(run, code=code, message=message, retryable=retryable)

    async def _emit_status(
        self, run: _ActiveRun, stage: Literal["retrieving", "answering", "saving"]
    ) -> None:
        await run.queue.put(("status", {"run_id": run.run_id, "stage": stage}))

    @staticmethod
    def _build_timing_breakdown(run: _ActiveRun) -> AnswerTimingBreakdown:
        marks = run.timing_marks
        upstream_perf = run.resolved_metadata.get("timing_perf")
        upstream_perf_map = upstream_perf if isinstance(upstream_perf, Mapping) else {}

        def _delta_ms(start_key: str, end_key: str, *, use_perf_end: bool = False) -> int | None:
            t0 = marks.get(start_key)
            t1 = upstream_perf_map.get(end_key) if use_perf_end else marks.get(end_key)
            if isinstance(t0, (int, float)) and isinstance(t1, (int, float)):
                return max(0, round((t1 - t0) * 1000))
            return None

        t_req = upstream_perf_map.get("t_upstream_request_sent")
        t_conn = upstream_perf_map.get("t_upstream_connect")
        t_first_up = upstream_perf_map.get("t_upstream_first_text")
        t_emit = marks.get("t_backend_first_delta_emit")
        t_sse = marks.get("t_sse_first_delta_write")

        upstream_ttfb_ms = (
            max(0, round(((t_conn if isinstance(t_conn, (int, float)) else t_first_up) - t_req) * 1000))
            if isinstance(t_req, (int, float)) and isinstance(t_conn if isinstance(t_conn, (int, float)) else t_first_up, (int, float))
            else None
        )
        t_target_sse = t_sse if isinstance(t_sse, (int, float)) else t_emit
        overhead_ms = (
            max(0, round((t_target_sse - t_first_up) * 1000))
            if isinstance(t_first_up, (int, float)) and isinstance(t_target_sse, (int, float))
            else None
        )
        t_prep_start = marks.get("t_prepare_start")
        return AnswerTimingBreakdown(
            prepare_ms=_delta_ms("t_prepare_start", "t_prepare_done"),
            history_ms=_delta_ms("t_history_start", "t_history_done"),
            retrieval_ms=_delta_ms("t_retrieval_start", "t_retrieval_done") if "t_retrieval_start" in marks else 0,
            upstream_ttfb_ms=upstream_ttfb_ms,
            upstream_first_text_ms=(
                max(0, round((t_first_up - marks["t_provider_start"]) * 1000))
                if isinstance(t_first_up, (int, float)) and "t_provider_start" in marks
                else None
            ),
            backend_first_delta_ms=_delta_ms("t_provider_start", "t_backend_first_delta_emit"),
            sse_first_delta_ms=(
                max(0, round((t_target_sse - t_prep_start) * 1000))
                if isinstance(t_prep_start, (int, float)) and isinstance(t_target_sse, (int, float))
                else None
            ),
            upstream_to_sse_overhead_ms=overhead_ms,
        )

    def _emit_delta(self, run: _ActiveRun, text: str) -> None:
        if not text:
            return
        with self._lock:
            if run.phase != "running" or run.cancel_flag.is_set() or run.final_state is not None:
                return
            if "t_backend_first_delta_emit" not in run.timing_marks:
                run.timing_marks["t_backend_first_delta_emit"] = time.perf_counter()
            run.queue.put_nowait(("delta", {"run_id": run.run_id, "text": text}))

    def _emit_thinking(self, run: _ActiveRun, text: str) -> None:
        if not text:
            return
        with self._lock:
            if run.phase != "running" or run.cancel_flag.is_set() or run.final_state is not None:
                return
            emitted = int(run.timing_marks.get("thinking_chars_emitted", 0))
            if emitted >= 24_000:
                return
            piece = text[: max(0, 24_000 - emitted)]
            if not piece:
                return
            run.timing_marks["thinking_chars_emitted"] = emitted + len(piece)
            if "t_backend_first_thinking_emit" not in run.timing_marks:
                run.timing_marks["t_backend_first_thinking_emit"] = time.perf_counter()
            run.queue.put_nowait(("thinking", {"run_id": run.run_id, "text": piece}))

    def _abort_if_stopped(self, run: _ActiveRun) -> bool:
        with self._lock:
            if run.phase == "running" and not run.cancel_flag.is_set():
                return False
            reason = run.abort_reason or "cancelled"
        self._finalize_abort(run, reason)
        return True

    def _finalize_abort(
        self, run: _ActiveRun, reason: Literal["cancelled", "timeout"]
    ) -> None:
        if reason == "timeout":
            self._finalize_error(
                run,
                code="turn_timeout",
                message="本轮检索或生成已超时，请重试。",
                retryable=True,
            )
            return
        payload = {"run_id": run.run_id}
        with self._lock:
            if run.final_state is not None:
                return
            self._active_runs.pop(run.key, None)
            self._record_terminal_locked(
                run.key,
                _TerminalRecord(
                    request_hash=run.request_hash,
                    event="cancelled",
                    data=dict(payload),
                    state="cancelled",
                    recorded_at=self._monotonic(),
                ),
            )
            run.final_state = "cancelled"
            run.queue.put_nowait(("cancelled", payload))
            run.queue.put_nowait(None)
            run.done_event.set()

    def _finalize_error(
        self, run: _ActiveRun, *, code: str, message: str, retryable: bool
    ) -> None:
        payload = {
            "run_id": run.run_id,
            "code": code,
            "message": message,
            "retryable": retryable,
        }
        with self._lock:
            if run.final_state is not None:
                return
            self._active_runs.pop(run.key, None)
            self._record_terminal_locked(
                run.key,
                _TerminalRecord(
                    request_hash=run.request_hash,
                    event="error",
                    data=dict(payload),
                    state="failed",
                    recorded_at=self._monotonic(),
                ),
            )
            run.final_state = "failed"
            run.queue.put_nowait(("error", payload))
            run.queue.put_nowait(None)
            run.done_event.set()

    def _finalize_completed(
        self, run: _ActiveRun, messages: list[HistoryMessageResponse]
    ) -> None:
        payload = {
            "run_id": run.run_id,
            "messages": [msg.model_dump(mode="json") for msg in messages],
        }
        with self._lock:
            if run.final_state is not None:
                return
            self._commit_seq += 1
            self._active_runs.pop(run.key, None)
            run.final_state = "completed"
            run.queue.put_nowait(("completed", payload))
            run.queue.put_nowait(None)
            run.done_event.set()

    def _load_scoped_context(
        self, run: _ActiveRun, manager: WorkspaceManager
    ) -> list[ConversationContextTurn]:
        """Short shared read lease to collect proven-scope recent turns, profile, and optional auto-compact."""
        with manager.lease() as store:
            if store.root != run.initial_root:
                raise WorkspaceError(
                    409,
                    "workspace_changed",
                    "工作区存储目录已迁移，请在新工作区重新发起问答。",
                )
            with store.transaction(write=False) as conn:
                require_notebook(conn, run.notebook_id)
                _require_conversation(conn, run.notebook_id, run.conversation_id)
                profile = resolve_effective_learning_profile(conn, run.notebook_id)
                run.learning_profile = profile
                accepted_scopes = _compatible_scopes(conn, run, profile)
                budget = get_context_budget_spec(profile.context_tier)
                if run.sorted_source_ids:
                    current_versions = _validate_selected_sources(
                        conn, run.notebook_id, run.sorted_source_ids
                    )
                    if current_versions != run.expected_source_versions:
                        raise WorkspaceError(
                            409,
                            "source_not_ready",
                            "所选资料版本已变化，请重新发起问答。",
                        )

            scope = {
                "notebook_id": run.notebook_id,
                "conversation_id": run.conversation_id,
                "mode": run.mode,
                "provider": run.provider,
                "sorted_source_ids": run.sorted_source_ids,
                "expected_source_versions": run.expected_source_versions,
                "visual_review": run.visual_review,
                "budget": budget,
                "recipient": _context_recipient(run),
                "accepted_scopes": accepted_scopes,
                "before_position": run.context_before_position,
            }

            if profile.auto_compact_enabled and not run.visual_review and run.context_before_position is None:
                with suppress(WorkspaceError, sqlite3.Error):
                    with store.transaction(write=True) as wconn:
                        def get_scoped_positions() -> set[int]:
                            positions: set[int] = set()
                            _load_scoped_context_from_conn(wconn, **scope, scoped_positions=positions)
                            return positions

                        maybe_auto_compact_context(
                            wconn,
                            notebook_id=run.notebook_id,
                            conversation_id=run.conversation_id,
                            profile=profile,
                            scope_hash=accepted_scopes[0],
                            accepted_scopes=accepted_scopes,
                            get_scoped_positions=get_scoped_positions,
                        )

            v25_memory_block = ""
            with store.transaction(write=False) as conn:
                recent = _load_scoped_context_from_conn(conn, **scope)
                # Aggregated weak points have no platform of origin. Only use them in shared mode.
                allow_course_profile = (
                    profile.memory_enabled and profile.share_across_providers
                    and not run.visual_review and _course_scope_hash(run) is not None
                )
                if allow_course_profile:
                    with suppress(WorkspaceError, sqlite3.Error):
                        from ..learning_profile import build_course_memory_prompt_context

                        v25_memory_block, _ = build_course_memory_prompt_context(
                            conn,
                            run.notebook_id,
                            query=run.question,
                            deliberate_guidance=bool(profile.deliberate_memory_guidance),
                        )
                has_memories = (
                    profile.memory_enabled
                    and not run.visual_review
                    and conn.execute(
                        "SELECT 1 FROM course_learning_memories WHERE notebook_id = ? LIMIT 1",
                        (run.notebook_id,),
                    ).fetchone()
                    is not None
                )
            if v25_memory_block:
                run.course_memories_text = v25_memory_block
            elif allow_course_profile and profile.deliberate_memory_guidance:
                with store.transaction(write=False) as conn:
                    guidance = collect_deliberate_weak_memory_guidance(
                        conn,
                        notebook_id=run.notebook_id,
                        question=run.question,
                    )
                if guidance:
                    run.course_memories_text = guidance

        if has_memories:
            # Compute local ONNX query embedding OUTSIDE manager.lease() so cold model load never holds DB lease
            q_vec = embed_query(run.question)
            with manager.lease() as store:
                if store.root != run.initial_root:
                    raise WorkspaceError(409, "workspace_changed", "工作区存储目录已迁移，请重新发起问答。")
                with store.transaction(write=False) as conn:
                    mem_hits = retrieve_course_memories(
                        conn,
                        notebook_id=run.notebook_id,
                        question=run.question,
                        query_embedding=q_vec,
                        accepted_scopes=accepted_scopes,
                        exclude_conversation_id=run.conversation_id,
                        exclude_recent_questions=[t.question for t in recent],
                        top_k=3,
                    )
                    mem_text = format_course_memories_prompt(mem_hits)
            if mem_text:
                run.course_memories_text = (
                    f"{mem_text}\n\n{run.course_memories_text}"
                    if run.course_memories_text
                    else mem_text
                )
        return recent

    @staticmethod
    def _merge_ranked_results(
        *groups: Sequence[RankedChunk],
        top_k: int = TOP_K,
        max_chars: int = MAX_EVIDENCE_CHARS,
    ) -> list[RankedChunk]:
        merged: list[RankedChunk] = []
        seen_ids: set[str] = set()
        total_chars = 0
        for group in groups:
            for item in group:
                if len(merged) >= top_k:
                    return merged
                cid = item.chunk.id
                if cid in seen_ids:
                    continue
                chunk_len = len(item.chunk.text)
                if total_chars + chunk_len > max_chars:
                    continue
                seen_ids.add(cid)
                merged.append(item)
                total_chars += chunk_len
        return merged

    @staticmethod
    def _build_followup_prior_questions(
        recent_context: Sequence[ConversationContextTurn],
    ) -> list[str]:
        if not recent_context:
            return []
        selected = list(recent_context)[-MAX_FOLLOWUP_RETRIEVAL_QUESTIONS:]
        return [
            turn.question.strip()[:MAX_FOLLOWUP_PRIOR_QUESTION_CHARS]
            for turn in selected
            if turn.question.strip()
        ]

    def _run_one_sync_query(
        self,
        run: _ActiveRun,
        query: str,
        chunks: list[StoredChunk],
        retrieve_kwargs: Mapping[str, Any],
    ) -> list[RankedChunk]:
        if is_live_provider(run.provider) and self._is_default_retrieve:
            effective_min_score = float(
                retrieve_kwargs.get(
                    "min_score",
                    self._min_score if self._min_score is not None else DEFAULT_MIN_SCORE,
                )
            )
            check_cancelled = retrieve_kwargs.get("check_cancelled")
            emb_key, hub_rt, cloud_model = run.embedding_spec
            q_vec = None
            if (
                run.chunk_embeddings
                and not is_problem_collection_query(query)
                and not is_overview_query(query)
            ):
                q_vec = embed_query_with_spec(
                    query,
                    model_storage_key=emb_key,
                    hub_runtime=hub_rt,
                    cloud_model_id=cloud_model,
                )
            semantic_floor = (
                0.32 if emb_key.startswith("hub:") else 0.52
            )
            ranked, mode = retrieve_hybrid(
                query,
                chunks,
                query_embedding=q_vec,
                chunk_embeddings=run.chunk_embeddings,
                min_score=effective_min_score,
                semantic_min_score=semantic_floor,
                top_k=RESPONSES_TOP_K,
                max_evidence_chars=RESPONSES_MAX_EVIDENCE_CHARS,
                check_cancelled=check_cancelled,
            )
            if run.retrieval_mode is None or mode == "hybrid":
                run.retrieval_mode = mode
            return ranked
        return self._retrieve(query, chunks, **retrieve_kwargs)

    def _run_sync_retrieval_with_followup(
        self,
        run: _ActiveRun,
        chunks: list[StoredChunk],
        retrieve_kwargs: Mapping[str, Any],
    ) -> list[RankedChunk]:
        if (
            self._is_default_retrieve
            and run.response_format == "v4"
            and not run.visual_review
        ):
            check_cancelled = retrieve_kwargs.get("check_cancelled")
            emb_key, hub_rt, cloud_model = run.embedding_spec
            q_vec = (
                embed_query_with_spec(
                    run.question,
                    model_storage_key=emb_key,
                    hub_runtime=hub_rt,
                    cloud_model_id=cloud_model,
                )
                if run.chunk_embeddings
                and not is_problem_collection_query(run.question)
                and not is_overview_query(run.question)
                else None
            )
            semantic_floor = 0.32 if emb_key.startswith("hub:") else 0.52
            prior_questions = (
                self._build_followup_prior_questions(run.recent_context)
                if (
                    is_live_provider(run.provider)
                    and run.recent_context
                    and is_followup_question(run.question)
                )
                else []
            )
            context_tier = (
                run.learning_profile.context_tier
                if run.learning_profile is not None
                else "balanced"
            )
            min_score = (
                self._min_score
                if self._min_score is not None
                else DEFAULT_MIN_SCORE
            )
            v2_result = retrieve_multi_source_v2(
                run.question,
                chunks,
                raw_outlines=run.raw_source_outlines,
                source_meta_by_id=run.source_meta_by_id,
                selected_source_ids=run.sorted_source_ids,
                pin_source_ids=run.pin_source_ids,
                query_embedding=q_vec,
                chunk_embeddings=run.chunk_embeddings,
                context_tier=context_tier,
                is_live=is_live_provider(run.provider),
                retrieval_strategy=run.retrieval_strategy or "auto",
                min_score=min_score,
                semantic_min_score=semantic_floor,
                include_source_headers=True,
                extra_hop2_queries=prior_questions,
                check_cancelled=check_cancelled,
            )
            ranked_chunks = list(v2_result.ranked)
            wikilink_expanded: list[dict[str, str]] = []
            if self.workspace_manager is not None and ranked_chunks:
                try:
                    from ..obsidian.mount_service import expand_obsidian_wikilink_neighbors

                    ranked_chunks, wikilink_expanded = expand_obsidian_wikilink_neighbors(
                        self.workspace_manager,
                        run.notebook_id,
                        ranked_chunks,
                        chunks,
                        max_neighbors=2,
                    )
                except Exception as exc:
                    logging.getLogger(__name__).warning("Obsidian wikilink neighbor expansion skipped: %s", exc)
            run.v2_retrieval_result = v2_result
            run.retrieval_mode = v2_result.retrieval_mode
            trace = dict(v2_result.retrieval_trace) if v2_result.retrieval_trace is not None else None
            if trace is not None and run.active_skills_meta:
                trace["active_skills"] = run.active_skills_meta
            if trace is not None and wikilink_expanded:
                trace["obsidian_wikilink_expanded"] = wikilink_expanded
            run.retrieval_trace = trace
            run.source_manifest_text = v2_result.source_manifest_text or None
            return ranked_chunks

        primary = self._run_one_sync_query(run, run.question, chunks, retrieve_kwargs)
        if (
            not is_live_provider(run.provider)
            or not run.recent_context
            or not is_followup_question(run.question)
        ):
            return primary
        prior_questions = self._build_followup_prior_questions(run.recent_context)
        if not prior_questions:
            return primary
        augmented_query = f"{run.question}\n" + "\n".join(prior_questions)
        augmented_query = augmented_query[:MAX_QUESTION_CHARS]
        augmented = self._run_one_sync_query(run, augmented_query, chunks, retrieve_kwargs)
        fallback: list[RankedChunk] = []
        if not primary and not augmented:
            prior_only = "\n".join(prior_questions)[:MAX_QUESTION_CHARS]
            fallback = self._run_one_sync_query(run, prior_only, chunks, retrieve_kwargs)
        return self._merge_ranked_results(
            primary,
            augmented,
            fallback,
            top_k=RESPONSES_TOP_K if is_live_provider(run.provider) else TOP_K,
            max_chars=(
                RESPONSES_MAX_EVIDENCE_CHARS
                if is_live_provider(run.provider)
                else MAX_EVIDENCE_CHARS
            ),
        )

    async def _run_async_retrieval_with_followup(
        self,
        run: _ActiveRun,
        chunks: list[StoredChunk],
        retrieve_kwargs: Mapping[str, Any],
    ) -> list[RankedChunk]:
        primary = await self._retrieve(run.question, chunks, **retrieve_kwargs)
        if (
            not is_live_provider(run.provider)
            or not run.recent_context
            or not is_followup_question(run.question)
        ):
            return primary
        prior_questions = self._build_followup_prior_questions(run.recent_context)
        if not prior_questions:
            return primary
        augmented_query = f"{run.question}\n" + "\n".join(prior_questions)
        augmented_query = augmented_query[:MAX_QUESTION_CHARS]
        augmented = await self._retrieve(augmented_query, chunks, **retrieve_kwargs)
        fallback: list[RankedChunk] = []
        if not primary and not augmented:
            prior_only = "\n".join(prior_questions)[:MAX_QUESTION_CHARS]
            fallback = await self._retrieve(prior_only, chunks, **retrieve_kwargs)
        return self._merge_ranked_results(
            primary,
            augmented,
            fallback,
            top_k=RESPONSES_TOP_K if is_live_provider(run.provider) else TOP_K,
            max_chars=(
                RESPONSES_MAX_EVIDENCE_CHARS
                if is_live_provider(run.provider)
                else MAX_EVIDENCE_CHARS
            ),
        )

    async def _run_retrieval_stage(
        self,
        run: _ActiveRun,
        manager: WorkspaceManager,
        deadline: float,
    ) -> list[RankedChunk] | None:
        if run.prefetched_budget_error is not None:
            raise run.prefetched_budget_error

        # Short shared read lease to verify current root/scope (and load chunks only if needed);
        # always released before ranking!
        with manager.lease() as store:
            if store.root != run.initial_root:
                raise WorkspaceError(
                    409,
                    "workspace_changed",
                    "工作区存储目录已迁移，请在新工作区重新发起问答。",
                )
            with store.transaction(write=False) as conn:
                require_notebook(conn, run.notebook_id)
                _require_conversation(conn, run.notebook_id, run.conversation_id)
                current_versions = _validate_selected_sources(
                    conn, run.notebook_id, run.sorted_source_ids
                )
                if current_versions != run.expected_source_versions:
                    raise WorkspaceError(
                        409,
                        "source_not_ready",
                        "所选资料版本已变化，请重新发起问答。",
                    )
                if run.prefetched_chunks is not None:
                    chunks = run.prefetched_chunks
                    run.prefetched_chunks = None
                else:
                    chunks = self._load_current_chunks(
                        conn, run.notebook_id, list(run.sorted_source_ids)
                    )
                if (
                    (is_live_provider(run.provider) or run.response_format == "v4")
                    and self._is_default_retrieve
                    and chunks
                ):
                    if is_live_provider(run.provider):
                        emb_spec = resolve_active_embedding_spec(conn)
                        run.embedding_spec = emb_spec
                        run.chunk_embeddings = load_chunk_embeddings(
                            conn,
                            notebook_id=run.notebook_id,
                            source_ids=run.sorted_source_ids,
                            model_name=emb_spec[0],
                        )
                        if not run.chunk_embeddings and emb_spec[0] != DEFAULT_EMBEDDING_MODEL:
                            # Fall back to local BGE vectors if cloud vectors are not yet backfilled.
                            run.chunk_embeddings = load_chunk_embeddings(
                                conn,
                                notebook_id=run.notebook_id,
                                source_ids=run.sorted_source_ids,
                                model_name=DEFAULT_EMBEDDING_MODEL,
                            )
                            if run.chunk_embeddings:
                                run.embedding_spec = (DEFAULT_EMBEDDING_MODEL, None, None)
                    raw_outlines = load_source_outlines(
                        conn, run.notebook_id, run.sorted_source_ids
                    )
                    run.raw_source_outlines = raw_outlines
                    run.source_outlines = [
                        [
                            str(item.get("title", "")).strip()
                            for item in outline_items
                            if str(item.get("title", "")).strip()
                        ]
                        for _, (_, outline_items) in raw_outlines.items()
                    ]
                    if run.sorted_source_ids:
                        placeholders = ",".join("?" for _ in run.sorted_source_ids)
                        meta_rows = conn.execute(
                            f"SELECT id, filename, kind, size FROM sources "
                            f"WHERE notebook_id = ? AND id IN ({placeholders})",
                            (run.notebook_id, *run.sorted_source_ids),
                        ).fetchall()
                        toc_rows = conn.execute(
                            f"SELECT source_id, toc_source FROM source_outlines "
                            f"WHERE notebook_id = ? AND source_id IN ({placeholders})",
                            (run.notebook_id, *run.sorted_source_ids),
                        ).fetchall()
                        toc_map = {
                            str(row["source_id"]): str(row["toc_source"] or "")
                            for row in toc_rows
                        }
                        run.source_meta_by_id = {
                            str(row["id"]): {
                                "filename": str(row["filename"]),
                                "kind": str(row["kind"]),
                                "byte_size": int(row["size"] or 0),
                                "toc_source": toc_map.get(str(row["id"]), ""),
                            }
                            for row in meta_rows
                        }
                    if run.retrieval_strategy is None:
                        run.retrieval_strategy = load_parser_retrieval_settings(conn).retrieval_strategy

        if len(chunks) > MAX_CANDIDATE_CHUNKS:
            raise WorkspaceError(
                413,
                "retrieval_budget_exceeded",
                f"所选资料候选片段超过 {MAX_CANDIDATE_CHUNKS} 条上限，请减少所选资料后重新提问。",
            )
        for chunk in chunks:
            if (
                chunk.notebook_id != run.notebook_id
                or chunk.source_id not in run.expected_source_versions
                or chunk.source_version != run.expected_source_versions[chunk.source_id]
                or chunk.index_version != INDEX_VERSION
            ):
                raise WorkspaceError(
                    409,
                    "source_not_ready",
                    "所选资料索引与当前版本不一致，请重试。",
                )

        if is_live_provider(run.provider):
            run.retrieved_scope_chunks = list(chunks)

        if run.visual_review:
            run.candidate_image_chunks = [
                chunk
                for chunk in chunks
                if isinstance(chunk.locator, (SlideLocator, DocxLocator))
                and chunk.locator.object_kind == "image"
                and chunk.locator.asset_id
            ]

        if self._abort_if_stopped(run):
            return None

        def check_cancelled() -> None:
            if run.cancel_flag.is_set():
                raise TurnCancelledError("检索已取消。")

        retrieve_kwargs: dict[str, Any] = {"check_cancelled": check_cancelled}
        if run.provider == "offline" and self._retrieve_accepts_evidence_preference:
            retrieve_kwargs["prefer_explanations"] = True
        if self._min_score is not None:
            retrieve_kwargs["min_score"] = self._min_score
        elif self._retrieve_requires_min_score:
            retrieve_kwargs["min_score"] = DEFAULT_MIN_SCORE

        remaining = deadline - self._monotonic()
        if remaining <= 0:
            with self._lock:
                self._request_cancel_locked(run, "timeout")
            self._finalize_abort(run, "timeout")
            return None

        if self._retrieve_is_async:
            coro = self._run_async_retrieval_with_followup(
                run, chunks, retrieve_kwargs
            )
            retrieve_task: asyncio.Task[list[RankedChunk]] = asyncio.create_task(coro)
            done, _ = await asyncio.wait({retrieve_task}, timeout=remaining)
            if retrieve_task not in done:
                with self._lock:
                    self._request_cancel_locked(run, "timeout")
                retrieve_task.cancel()
                with suppress(BaseException):
                    await retrieve_task
                self._finalize_abort(run, run.abort_reason or "timeout")
                return None
            ranked = retrieve_task.result()
        else:
            thread_future = asyncio.ensure_future(
                asyncio.to_thread(
                    self._run_sync_retrieval_with_followup,
                    run,
                    chunks,
                    retrieve_kwargs,
                )
            )
            done, _ = await asyncio.wait({thread_future}, timeout=remaining)
            if thread_future not in done:
                with self._lock:
                    self._request_cancel_locked(run, "timeout")
                # Give cooperative worker thread a brief window to notice check_cancelled.
                await asyncio.wait({thread_future}, timeout=0.05)
                if thread_future.done():
                    with suppress(BaseException):
                        thread_future.result()
                self._finalize_abort(run, run.abort_reason or "timeout")
                return None
            ranked = thread_future.result()

        run.chunk_embeddings = {}
        if self._abort_if_stopped(run):
            return None
        return ranked

    def _build_evidence_and_citations(
        self, run: _ActiveRun, ranked: Sequence[RankedChunk]
    ) -> tuple[list[ProviderEvidence], dict[str, CitationSnapshot]]:
        evidence: list[ProviderEvidence] = []
        citations_by_id: dict[str, CitationSnapshot] = {}
        scope_chunks = run.retrieved_scope_chunks
        run.retrieved_scope_chunks = []
        source_outlines = run.source_outlines
        run.source_outlines = []
        raw_outlines = run.raw_source_outlines
        run.raw_source_outlines = {}

        for item in ranked:
            chunk = item.chunk
            if (
                chunk.notebook_id != run.notebook_id
                or chunk.source_id not in run.expected_source_versions
                or chunk.source_version != run.expected_source_versions[chunk.source_id]
                or chunk.index_version != INDEX_VERSION
            ):
                raise WorkspaceError(
                    409,
                    "source_not_ready",
                    "检索结果包含与当前版本不匹配的片段，已取消本次回答。",
                )

        if run.v2_retrieval_result is not None:
            v2_result = run.v2_retrieval_result
            run.v2_retrieval_result = None
            return list(v2_result.evidence), dict(v2_result.citations_by_id)

        # PageIndex outline-tree reading: explicitly requested OR auto-triggered for large structured docs.
        effective_strategy = run.retrieval_strategy or "auto"
        total_scope_chars = sum(len(c.text) for c in scope_chunks) if scope_chunks else 0
        total_outline_nodes = sum(len(items) for _, items in raw_outlines.values())
        wants_pageindex = (
            is_live_provider(run.provider)
            and self._is_default_retrieve
            and bool(scope_chunks)
            and bool(raw_outlines)
            and total_outline_nodes >= 2
            and (
                effective_strategy == "pageindex"
                or (
                    effective_strategy == "auto"
                    and total_scope_chars > DIRECT_READ_MAX_CHARS
                    and total_outline_nodes >= 3
                )
            )
        )
        if wants_pageindex:
            pi_result = retrieve_pageindex(
                run.question,
                scope_chunks,
                raw_outlines,
                max_blocks=RESPONSES_TOP_K,
                max_total_chars=RESPONSES_MAX_EVIDENCE_CHARS,
            )
            if pi_result is not None and pi_result.blocks:
                for idx, blk in enumerate(pi_result.blocks, start=1):
                    citation_id = f"S{idx}"
                    citations_by_id[citation_id] = CitationSnapshot(
                        citation_id=citation_id,
                        source_id=blk.source_id,
                        source_version=blk.source_version,
                        index_version=blk.index_version,
                        filename=blk.filename,
                        locator=blk.locator,
                        excerpt=blk.excerpt[:MAX_CHUNK_CHARS],
                        origin="course",
                    )
                    evidence.append(
                        ProviderEvidence(citation_id=citation_id, text=blk.full_text)
                    )
                run.retrieval_mode = "pageindex"
                return evidence, citations_by_id

        # Adaptive Tier 1 (Direct-Read): for medium/small matched sources (1.2k..45k chars)
        # under live channels, pass 100% of matched source text in <=20 cohesive section blocks
        # so the LLM reads the entire note directly with accurate line/page jumpback citations.
        if (
            is_live_provider(run.provider)
            and self._is_default_retrieve
            and effective_strategy != "hybrid"
            and ranked
            and scope_chunks
        ):
            is_global_query = is_overview_query(run.question) or is_problem_collection_query(
                run.question
            )
            matched_source_ids = (
                set(run.expected_source_versions.keys())
                if is_global_query
                else {item.chunk.source_id for item in ranked}
            )
            direct_candidates = [
                c for c in scope_chunks if c.source_id in matched_source_ids
            ]
            has_embedded_image_chunks = any(
                isinstance(c.locator, (SlideLocator, DocxLocator))
                and c.locator.object_kind == "image"
                for c in direct_candidates
            )
            direct_total_chars = sum(len(c.text) for c in direct_candidates)
            if (
                len(direct_candidates) > 1
                and direct_total_chars <= DIRECT_READ_MAX_CHARS
                and (direct_total_chars >= 1_200 or is_global_query)
                and (is_global_query or not has_embedded_image_chunks)
            ):
                blocks = build_direct_read_blocks(
                    direct_candidates,
                    max_blocks=RESPONSES_TOP_K,
                    max_total_chars=DIRECT_READ_MAX_CHARS,
                )
                if blocks:
                    for idx, blk in enumerate(blocks, start=1):
                        if (
                            blk.source_id not in run.expected_source_versions
                            or blk.source_version != run.expected_source_versions[blk.source_id]
                            or blk.index_version != INDEX_VERSION
                        ):
                            raise WorkspaceError(
                                409,
                                "source_not_ready",
                                "检索结果包含与当前版本不匹配的片段，已取消本次回答。",
                            )
                        citation_id = f"S{idx}"
                        citations_by_id[citation_id] = CitationSnapshot(
                            citation_id=citation_id,
                            source_id=blk.source_id,
                            source_version=blk.source_version,
                            index_version=blk.index_version,
                            filename=blk.filename,
                            locator=blk.locator,
                            excerpt=blk.excerpt[:MAX_CHUNK_CHARS],
                            origin="course",
                        )
                        evidence.append(
                            ProviderEvidence(citation_id=citation_id, text=blk.full_text)
                        )
                    run.retrieval_mode = "direct_read"
                    return evidence, citations_by_id

        # Adaptive Tier 2 (Large Corpus / Offline / Tiny Fixture):
        # Pack top ranked hits (up to 20 / 22k chars for live channels; 5 / 4k chars for offline).
        max_items = RESPONSES_TOP_K if is_live_provider(run.provider) else TOP_K
        max_chars = (
            RESPONSES_MAX_EVIDENCE_CHARS
            if is_live_provider(run.provider)
            else MAX_EVIDENCE_CHARS
        )
        chunks_by_key = (
            {
                (c.source_id, c.source_version, c.ordinal): c
                for c in scope_chunks
            }
            if is_live_provider(run.provider) and scope_chunks
            else None
        )

        # Ensure standalone image sources selected by the user are always surfaced even if
        # their text placeholder did not lexically overlap with the question (e.g. "解这道题").
        if is_live_provider(run.provider) and scope_chunks:
            ranked_source_ids = {item.chunk.source_id for item in ranked}
            img_extras = [
                RankedChunk(chunk=c, score=0.5)
                for c in scope_chunks
                if isinstance(c.locator, ImageLocator) and c.source_id not in ranked_source_ids
            ]
            if img_extras:
                ranked = list(ranked) + img_extras

        total_chars = 0
        for idx, item in enumerate(ranked[:max_items], start=1):
            chunk = item.chunk
            if total_chars + len(chunk.text) > max_chars:
                break
            citation_id = f"S{idx}"
            snapshot = CitationSnapshot(
                citation_id=citation_id,
                source_id=chunk.source_id,
                source_version=chunk.source_version,
                index_version=chunk.index_version,
                filename=chunk.filename,
                locator=chunk.locator,
                excerpt=chunk.text[:MAX_CHUNK_CHARS],
                origin="course",
            )
            citations_by_id[citation_id] = snapshot
            ev_text = (
                expand_chunk_with_neighbors(
                    chunk,
                    chunks_by_key,
                    max_chars=1_200 if len(ranked) <= 10 else 950,
                )
                if chunks_by_key is not None and len(chunk.text) < 550
                else chunk.text
            )
            evidence.append(ProviderEvidence(citation_id=citation_id, text=ev_text))
            total_chars += len(chunk.text)

        if is_live_provider(run.provider) and evidence and scope_chunks:
            digest = build_source_structure_digest(scope_chunks, question=run.question)
            if digest is None and len(source_outlines) >= 2:
                total_scope_chars = sum(len(c.text) for c in scope_chunks)
                if total_scope_chars > DIRECT_READ_MAX_CHARS:
                    digest = format_outlines_map(source_outlines)
            if digest:
                first = evidence[0]
                evidence[0] = ProviderEvidence(
                    citation_id=first.citation_id,
                    text=f"{digest}\n\n{first.text}",
                )

        return evidence, citations_by_id

    def _build_visual_evidence_and_citations(
        self,
        run: _ActiveRun,
        ranked: Sequence[RankedChunk],
        visual_chunks: Sequence[StoredChunk],
    ) -> tuple[
        list[ProviderEvidence],
        dict[str, CitationSnapshot],
        list[tuple[str, StoredChunk]],
    ]:
        visual_by_id = {chunk.id: chunk for chunk in visual_chunks}
        for chunk in visual_chunks:
            if (
                chunk.notebook_id != run.notebook_id
                or chunk.source_id not in run.expected_source_versions
                or chunk.source_version != run.expected_source_versions[chunk.source_id]
                or chunk.index_version != INDEX_VERSION
            ):
                raise WorkspaceError(
                    409,
                    "source_not_ready",
                    "所选图像片段与当前版本不匹配，已取消本次回答。",
                )

        # Reserve exact slots and character budget for every verified visual chunk first.
        reserved_chars = sum(len(chunk.text) for chunk in visual_chunks)
        ordered_chunks: list[StoredChunk] = []
        included_ids: set[str] = set()
        used_non_visual_chars = 0
        non_visual_budget_slots = max(0, TOP_K - len(visual_chunks))
        non_visual_budget_chars = max(0, MAX_EVIDENCE_CHARS - reserved_chars)
        non_visual_count = 0

        for item in ranked:
            chunk = item.chunk
            if chunk.id in included_ids:
                continue
            if chunk.id in visual_by_id:
                ordered_chunks.append(chunk)
                included_ids.add(chunk.id)
                continue
            if non_visual_count >= non_visual_budget_slots:
                continue
            if used_non_visual_chars + len(chunk.text) > non_visual_budget_chars:
                continue
            ordered_chunks.append(chunk)
            included_ids.add(chunk.id)
            non_visual_count += 1
            used_non_visual_chars += len(chunk.text)

        for vchunk in visual_chunks:
            if vchunk.id not in included_ids and len(ordered_chunks) < TOP_K:
                ordered_chunks.append(vchunk)
                included_ids.add(vchunk.id)

        evidence: list[ProviderEvidence] = []
        citations_by_id: dict[str, CitationSnapshot] = {}
        visual_targets: list[tuple[str, StoredChunk]] = []
        total_chars = 0
        for idx, chunk in enumerate(ordered_chunks[:TOP_K], start=1):
            if (
                chunk.notebook_id != run.notebook_id
                or chunk.source_id not in run.expected_source_versions
                or chunk.source_version != run.expected_source_versions[chunk.source_id]
                or chunk.index_version != INDEX_VERSION
            ):
                raise WorkspaceError(
                    409,
                    "source_not_ready",
                    "检索结果包含与当前版本不匹配的片段，已取消本次回答。",
                )
            if total_chars + len(chunk.text) > MAX_EVIDENCE_CHARS:
                if chunk.id not in visual_by_id:
                    continue
                break
            citation_id = f"S{idx}"
            snapshot = CitationSnapshot(
                citation_id=citation_id,
                source_id=chunk.source_id,
                source_version=chunk.source_version,
                index_version=chunk.index_version,
                filename=chunk.filename,
                locator=chunk.locator,
                excerpt=chunk.text,
                origin="course",
            )
            citations_by_id[citation_id] = snapshot
            evidence.append(ProviderEvidence(citation_id=citation_id, text=chunk.text))
            if chunk.id in visual_by_id:
                visual_targets.append((citation_id, chunk))
            total_chars += len(chunk.text)

        return evidence, citations_by_id, visual_targets

    async def _prepare_visual_attachments(
        self,
        run: _ActiveRun,
        manager: WorkspaceManager,
        visual_targets: Sequence[tuple[str, StoredChunk]],
        deadline: float,
    ) -> list[ProviderVisualAttachment] | None:
        if self._abort_if_stopped(run):
            return None
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            with self._lock:
                self._request_cancel_locked(run, "timeout")
            self._finalize_abort(run, "timeout")
            return None

        def _load_and_prepare() -> list[ProviderVisualAttachment]:
            if run.cancel_flag.is_set():
                raise TurnCancelledError("视觉复核已取消。")
            records = resolve_verified_asset_records(
                manager,
                initial_root=run.initial_root,
                notebook_id=run.notebook_id,
                expected_source_versions=run.expected_source_versions,
                visual_targets=visual_targets,
            )
            try:
                return prepare_visual_attachments_sync(
                    records, cancel_flag=run.cancel_flag
                )
            except VisualReviewCancelledError as exc:
                raise TurnCancelledError(str(exc)) from exc

        prep_future = asyncio.ensure_future(asyncio.to_thread(_load_and_prepare))
        done, _ = await asyncio.wait({prep_future}, timeout=remaining)
        if prep_future not in done:
            with self._lock:
                self._request_cancel_locked(run, "timeout")
            await asyncio.wait({prep_future}, timeout=0.05)
            if prep_future.done():
                with suppress(BaseException):
                    prep_future.result()
            self._finalize_abort(run, run.abort_reason or "timeout")
            return None

        attachments = prep_future.result()
        if self._abort_if_stopped(run):
            return None
        return attachments

    @staticmethod
    def _prepare_exam_bundle(run: _ActiveRun, manager: WorkspaceManager) -> tuple[str, list[ProviderVisualAttachment]]:
        from ..forge.exam_selection import prepare_exam_bundle, render_exam_question_images
        from ..forge.study_tutor import prepare_study_bundle, render_study_question_images

        selection = run.exam_selection
        assert selection is not None
        with manager.lease() as store:
            if store.root != run.initial_root:
                raise WorkspaceError(409, "workspace_changed", "工作区已迁移，请重新选择试题。")
            if isinstance(selection, StudyQuestionSelection):
                markdown, original = prepare_study_bundle(store, run.notebook_id, selection)
            else:
                asset, questions, markdown = prepare_exam_bundle(store, run.notebook_id, selection)
        if isinstance(selection, StudyQuestionSelection):
            return markdown, render_study_question_images(original) if selection.screenshots else []
        images = render_exam_question_images(asset, questions, selection) if selection.screenshots else []
        return markdown, images

    @staticmethod
    def _hub_accepts_images(runtime: Any, selected_model: str | None) -> bool:
        if runtime is None:
            return False
        model_id = selected_model or (runtime.models[0].id if runtime.models else "")
        entry = runtime.find_model(model_id) if model_id else None
        return bool(entry and (entry.supports_vision or "image" in (entry.input_modalities or [])))

    def _supports_direct_image_attach(self, run: _ActiveRun) -> bool:
        if run.provider == "responses":
            return bool(self._visual_review_available_fn())
        return run.provider == "hub" and self._hub_accepts_images(run.hub_runtime, run.selected_model)

    @staticmethod
    def _prepare_standalone_image_attachments_sync(
        run: _ActiveRun,
        manager: WorkspaceManager,
        targets: Sequence[tuple[str, CitationSnapshot]],
    ) -> list[ProviderVisualAttachment]:
        from PIL import Image

        from ..sources import require_source, source_path
        from .parsers.image_parser import _encode_bounded_image_data_url

        out: list[ProviderVisualAttachment] = []
        with manager.lease() as store:
            if store.root != run.initial_root:
                return []
            with store.transaction(write=False) as conn:
                for cid, snap in targets:
                    try:
                        row = require_source(conn, run.notebook_id, snap.source_id)
                        if str(row["kind"]) != "image":
                            continue
                        img_path = source_path(store, row)
                        with Image.open(img_path) as img:
                            img.load()
                            mime, data_url, bsize, w, h = _encode_bounded_image_data_url(img)
                        out.append(
                            ProviderVisualAttachment(
                                citation_id=cid,
                                asset_id=f"img_{snap.source_id[:12]}",
                                mime=mime,  # type: ignore[arg-type]
                                data_url=data_url,
                                byte_size=bsize,
                                width=w,
                                height=h,
                                sha256=str(row["sha256"]),
                                label=str(row["filename"]),
                            )
                        )
                    except Exception:
                        continue
        return out

    @staticmethod
    def _check_web_target(run: _ActiveRun, manager: WorkspaceManager):
        from ..providers.registry import get_provider_runtime
        from ..providers.web_search import changed

        with manager.lease() as store, store.transaction(write=False) as conn:
            if store.root != run.initial_root:
                raise changed()
            runtime = get_provider_runtime(conn, run.hub_runtime.id) if run.hub_runtime else None
            return _resolve_search_target(conn, run.web_target, runtime, run.selected_model)

    def _invoke_generate_answer(
        self,
        run: _ActiveRun,
        evidence: list[ProviderEvidence],
        timeout_seconds: float,
        *,
        visual_attachments: Sequence[ProviderVisualAttachment] = (),
        image_citation_ids: Sequence[str] = (),
    ) -> Awaitable[AnswerDraft | AnswerDraftV3]:
        fn = self._generate_answer
        question_parts = [run.question]
        if run.exam_context:
            question_parts.append(f"【用户选中的试题材料】\n{run.exam_context}")
        if run.chat_doc_context:
            question_parts.append(run.chat_doc_context)
        question = "\n\n".join(question_parts)
        kwargs: dict[str, Any] = {}
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return fn(question, run.mode, evidence)
        params = sig.parameters
        has_varkw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        if run.web_citations and (has_varkw or "web_citations" in params):
            kwargs["web_citations"] = run.web_citations
        if run.optional_search and (has_varkw or "optional_search" in params):
            kwargs["optional_search"] = True
        if has_varkw or "provider" in params:
            kwargs["provider"] = run.provider
        if run.hub_runtime is not None and (has_varkw or "hub_runtime" in params):
            kwargs["hub_runtime"] = run.hub_runtime
        if has_varkw or "recent_context" in params:
            kwargs["recent_context"] = list(run.recent_context)
        if has_varkw or "learning_aids" in params:
            kwargs["learning_aids"] = run.learning_aids
        if has_varkw or "timeout_seconds" in params:
            kwargs["timeout_seconds"] = timeout_seconds
        if visual_attachments and (has_varkw or "visual_attachments" in params):
            kwargs["visual_attachments"] = list(visual_attachments)
        if run.selected_model is not None and (has_varkw or "selected_model" in params):
            kwargs["selected_model"] = run.selected_model
        if run.reasoning_effort is not None and (
            has_varkw or "reasoning_effort" in params
        ):
            kwargs["reasoning_effort"] = run.reasoning_effort
        if run.response_format is not None and (
            has_varkw or "response_format" in params
        ):
            kwargs["response_format"] = run.response_format
        if run.turn_intent is not None and (
            has_varkw or "turn_intent" in params
        ):
            kwargs["turn_intent"] = run.turn_intent
        if run.chat_doc_context and (has_varkw or "has_chat_context" in params):
            kwargs["has_chat_context"] = True
        if run.source_manifest_text and (
            has_varkw or "source_manifest_text" in params
        ):
            kwargs["source_manifest_text"] = run.source_manifest_text
        if image_citation_ids and (has_varkw or "image_citation_ids" in params):
            kwargs["image_citation_ids"] = list(image_citation_ids)
        if has_varkw or "metadata_out" in params:
            kwargs["metadata_out"] = run.resolved_metadata
        if is_live_provider(run.provider) and (has_varkw or "on_text_delta" in params):
            kwargs["on_text_delta"] = lambda text: self._emit_delta(run, text)
        if is_live_provider(run.provider) and (has_varkw or "on_thinking_delta" in params):
            kwargs["on_thinking_delta"] = lambda text: self._emit_thinking(run, text)
        if run.learning_profile is not None and (
            has_varkw or "learning_profile" in params
        ):
            kwargs["learning_profile"] = run.learning_profile
        if run.generation_params and (has_varkw or "generation_params" in params):
            kwargs["generation_params"] = dict(run.generation_params)
        if run.regenerate_style is not None and (has_varkw or "regenerate_style" in params):
            kwargs["regenerate_style"] = run.regenerate_style
        if (
            run.course_memories_text
            and not run.visual_review
            and (run.mode != "sources_only" or bool(evidence))
            and (has_varkw or "course_memories_text" in params)
        ):
            kwargs["course_memories_text"] = run.course_memories_text
        return fn(question, run.mode, evidence, **kwargs)

    @staticmethod
    def _failover_reason_label(exc: Exception) -> str | None:
        if isinstance(exc, WorkspaceError):
            if exc.code == "provider_rate_limited" or exc.status == 429:
                return "限流或额度不足"
            if exc.code == "turn_timeout" or exc.status in (408, 504):
                return "请求超时"
            if exc.code == "provider_authorization_required" or exc.status in (401, 403):
                return "鉴权失败，请检查主模型 Key"
            if exc.code in ("provider_unavailable", "invalid_provider_answer") or exc.status in (500, 502, 503):
                return "服务暂时不可用"
        if isinstance(exc, (ProviderUnavailableError, InvalidProviderAnswerError)):
            return "服务暂时不可用"
        return None

    @staticmethod
    def _normalize_endpoint_url(raw_url: str) -> str:
        from urllib.parse import urlsplit

        text = (raw_url or "").strip()
        if not text:
            return ""
        parsed = urlsplit(text)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        if not scheme or not host:
            return text.rstrip("/").lower()
        try:
            port = parsed.port
        except ValueError:
            port = None
        if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
            port = None
        host_part = f"[{host}]" if ":" in host else host
        netloc = f"{host_part}:{port}" if port is not None else host_part
        path = (parsed.path or "").rstrip("/")
        query = f"?{parsed.query}" if parsed.query else ""
        return f"{scheme}://{netloc}{path}{query}"

    @classmethod
    def _normalized_target_key(
        cls,
        provider: str,
        runtime: Any,
        model: str | None,
        *,
        provider_id: str | None = None,
        resolved_model: str | None = None,
    ) -> tuple[str, ...]:
        clean_model = (model or "").strip() or (resolved_model or "").strip()
        if provider == "responses" or isinstance(runtime, SubscriptionRecipient):
            return ("codex_siwc", clean_model)
        if runtime is not None:
            proto = str(getattr(runtime, "protocol", "") or "").strip().lower()
            pid = str(getattr(runtime, "id", None) or provider_id or "").strip()
            norm_url = cls._normalize_endpoint_url(str(getattr(runtime, "base_url", "") or ""))
            raw_key = str(getattr(runtime, "api_key", "") or "").strip()
            key_digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
            eff_model = clean_model or next(
                (m.id for m in (getattr(runtime, "models", ()) or ()) if getattr(m, "enabled", True)),
                "",
            )
            if norm_url:
                return ("hub", proto, norm_url, key_digest, eff_model)
            return ("hub", proto, pid, key_digest, eff_model)
        return (provider, str(provider_id or "").strip(), clean_model)

    async def _run_provider_stage(
        self,
        run: _ActiveRun,
        evidence: list[ProviderEvidence],
        deadline: float,
        *,
        visual_attachments: Sequence[ProviderVisualAttachment] = (),
        image_citation_ids: Sequence[str] = (),
    ) -> AnswerDraft | AnswerDraftV3 | None:
        from ..providers.adapters import DEFAULT_MAX_HTTP_ATTEMPTS, bind_http_attempt_budget

        with bind_http_attempt_budget(max_attempts=DEFAULT_MAX_HTTP_ATTEMPTS) as http_budget:
            try:
                return await self._run_provider_stage_bounded(
                    run,
                    evidence,
                    deadline,
                    http_budget=http_budget,
                    visual_attachments=visual_attachments,
                    image_citation_ids=image_citation_ids,
                )
            finally:
                if http_budget.http_attempts > 0:
                    run.resolved_metadata["http_attempts"] = http_budget.http_attempts

    async def _run_provider_stage_bounded(
        self,
        run: _ActiveRun,
        evidence: list[ProviderEvidence],
        deadline: float,
        *,
        http_budget: Any,
        visual_attachments: Sequence[ProviderVisualAttachment] = (),
        image_citation_ids: Sequence[str] = (),
    ) -> AnswerDraft | AnswerDraftV3 | None:
        async def _attempt_once(
            remaining_sec: float,
            active_visuals: Sequence[ProviderVisualAttachment],
        ) -> tuple[AnswerDraft | AnswerDraftV3 | None, Exception | None]:
            # Retrieval or image transcription may have outlived a provider change.
            if run.hub_runtime is not None:
                _check_chat_recipient(self.workspace_manager, run.hub_runtime, run.selected_model)
            with self._lock:
                if run.phase != "running" or run.cancel_flag.is_set():
                    reason = run.abort_reason or "cancelled"
                    provider_task = None
                else:
                    reason = None
                    # Only the provider task may use the confirmed native model.
                    # Do not propagate this permission to retrieval/vision side jobs.
                    from ...cloud import policy
                    context = None
                    if policy.CLOUD and run.native_search and run.web_target:
                        context = contextvars.copy_context()
                        context.run(policy.NATIVE.set, (run.hub_runtime.id, run.selected_model))
                    provider_task = asyncio.create_task(
                        self._invoke_generate_answer(
                            run,
                            evidence,
                            remaining_sec,
                            visual_attachments=active_visuals,
                            image_citation_ids=image_citation_ids,
                        ),
                        context=context,
                    )
                    run.provider_task = provider_task
            if reason is not None or provider_task is None:
                self._finalize_abort(run, reason or "cancelled")
                return None, None
            try:
                done, _ = await asyncio.wait({provider_task}, timeout=remaining_sec)
                if provider_task not in done:
                    provider_task.cancel()
                    with suppress(BaseException):
                        await provider_task
                    return None, WorkspaceError(504, "turn_timeout", "本轮生成超时。")
                try:
                    return provider_task.result(), None
                except asyncio.CancelledError:
                    with self._lock:
                        abort_reason = run.abort_reason or "cancelled"
                    self._finalize_abort(run, abort_reason)
                    return None, None
                except Exception as exc:
                    return None, exc
            finally:
                with self._lock:
                    if run.provider_task is provider_task:
                        run.provider_task = None

        remaining = deadline - self._monotonic()
        if remaining <= 0:
            with self._lock:
                self._request_cancel_locked(run, "timeout")
            self._finalize_abort(run, "timeout")
            return None

        draft, primary_err = await _attempt_once(remaining, visual_attachments)
        if primary_err is not None:
            reason_label = self._failover_reason_label(primary_err)
            can_failover = (
                reason_label is not None
                and (run.provider == "hub" or (
                    run.provider == "responses" and bool(run.selected_model) and isinstance(primary_err, WorkspaceError)
                    and primary_err.code in ("provider_rate_limited", "turn_timeout")
                ))
                and "t_backend_first_delta_emit" not in run.timing_marks
                and not run.cancel_flag.is_set()
            )
            if can_failover and run.backup_unavailable:
                raise WorkspaceError(422, "model_selection_invalid", "主模型请求失败，备用模型不可用，请重新选择。")
            primary_key = self._normalized_target_key(
                run.provider,
                run.hub_runtime,
                run.selected_model,
                provider_id=run.provider_id,
                resolved_model=(
                    str(run.resolved_metadata.get("model") or "")
                    if isinstance(run.resolved_metadata, Mapping)
                    else None
                ),
            )
            backup_provider = "responses" if isinstance(run.backup_runtime, SubscriptionRecipient) else "hub"
            backup_key = (
                self._normalized_target_key(
                    backup_provider,
                    run.backup_runtime,
                    run.backup_model,
                    provider_id=getattr(run.backup_runtime, "id", None),
                )
                if run.backup_runtime is not None and run.backup_model
                else None
            )
            if (
                can_failover
                and run.backup_runtime is not None
                and run.backup_model
                and backup_key != primary_key
                and http_budget.can_attempt()
            ):
                backup_rt = run.backup_runtime
                backup_mod = run.backup_model
                _check_chat_recipient(self.workspace_manager, backup_rt, backup_mod)
                if backup_rt.id != run.provider_id and not (
                    run.learning_profile and run.learning_profile.share_across_providers
                    and _course_scope_hash(run) and backup_rt.protocol != "local_cli"
                ):
                    run.recent_context = []
                    run.course_memories_text = None
                if isinstance(backup_rt, SubscriptionRecipient):
                    from ... import subscription as _sub

                    run.provider = "responses"
                    run.hub_runtime = None
                    run.used_subscription = True
                    if run.expected_subscription_login is None:
                        try:
                            run.expected_subscription_login = _sub.current_request_login()
                        except _sub.AuthorizationRequired as exc:
                            raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
                else:
                    run.provider = "hub"
                    run.hub_runtime = backup_rt
                run.provider_id = backup_rt.id
                run.selected_model = backup_mod
                run.resolved_metadata.clear()
                run.failover_notice = (
                    f"主模型暂时不可用（{reason_label}），已自动切换至备用模型：{backup_rt.name} · {backup_mod}"
                )
                next_visuals = list(visual_attachments)
                if next_visuals and isinstance(backup_rt, SubscriptionRecipient) and not self._supports_direct_image_attach(run):
                    raise WorkspaceError(422, "vision_model_required", "订阅备用模型不能确认图片能力，请重新选择看图模型。")
                if next_visuals and not self._supports_direct_image_attach(run):
                    if run.vision_helper is None:
                        raise WorkspaceError(
                            422, "vision_model_required",
                            "主模型请求失败，备用模型无法读取图片。请切换支持视觉的模型后重试。",
                        )
                    v_rt, v_mod = run.vision_helper
                    if isinstance(v_rt, SubscriptionRecipient):
                        from ... import subscription as _sub

                        run.used_subscription = True
                        if run.expected_subscription_login is None:
                            try:
                                run.expected_subscription_login = _sub.current_request_login()
                            except _sub.AuthorizationRequired as exc:
                                raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
                    _check_chat_recipient(self.workspace_manager, v_rt, v_mod)
                    try:
                        transcribed, r_notice = await transcribe_images_with_vision_relay(
                            next_visuals,
                            vision_runtime=v_rt,
                            vision_model=v_mod,
                            user_question=run.question,
                            timeout_seconds=35.0,
                        )
                    except WorkspaceError as exc:
                        if exc.code in ("vision_relay_truncated", "provider_authorization_required"):
                            raise
                        raise WorkspaceError(
                            503, "vision_relay_failed",
                            "备用模型需要的图片转写未完成，本次回答未保存，请重试。",
                        ) from None
                    except Exception:
                        raise WorkspaceError(
                            503, "vision_relay_failed",
                            "备用模型需要的图片转写未完成，本次回答未保存，请重试。",
                        ) from None
                    run.vision_relay_notice = r_notice
                    relay_block = f"【视觉模型识图转写】\n{transcribed}"
                    run.chat_doc_context = (
                        f"{run.chat_doc_context}\n\n{relay_block}".strip()
                        if run.chat_doc_context
                        else relay_block
                    )
                    next_visuals = []
                await self._emit_status(run, "answering")
                backup_remaining = max(25.0, deadline - self._monotonic())
                draft, backup_err = await _attempt_once(backup_remaining, next_visuals)
                if backup_err is not None:
                    raise backup_err
            else:
                if isinstance(primary_err, WorkspaceError) and primary_err.code == "turn_timeout":
                    with self._lock:
                        self._request_cancel_locked(run, "timeout")
                    self._finalize_abort(run, "timeout")
                    return None
                raise primary_err

        if draft is None or self._abort_if_stopped(run):
            return None
        if http_budget.http_attempts > 0:
            run.resolved_metadata["http_attempts"] = http_budget.http_attempts
        return draft

    def _validate_answer_strict(
        self,
        draft: AnswerDraft | AnswerDraftV3 | AnswerDraftV4,
        mode: TurnMode,
        provider: ProviderName,
        citations_by_id: Mapping[str, CitationSnapshot],
        *,
        allowed_learning_kinds: frozenset[LearningAidKind] = frozenset(),
        allowed_rich_kinds: frozenset[str] = frozenset(),
        include_followup: bool | None = None,
        turn_intent: TurnIntent | None = None,
        pedagogy_meta: Mapping[str, Any] | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        usage: AnswerUsage | None = None,
        retrieval_mode: RetrievalMode | None = None,
        retrieval_trace: Mapping[str, Any] | None = None,
        timing: AnswerTimingBreakdown | None = None,
    ) -> AnswerContent:
        fn = self._validate_answer
        validate_kwargs: dict[str, Any] = {}
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            has_varkw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if has_varkw or "allowed_learning_kinds" in params:
                validate_kwargs["allowed_learning_kinds"] = allowed_learning_kinds
            if has_varkw or "allowed_rich_kinds" in params:
                validate_kwargs["allowed_rich_kinds"] = allowed_rich_kinds
            if include_followup is not None and (has_varkw or "include_followup" in params):
                validate_kwargs["include_followup"] = include_followup
            if turn_intent is not None and (has_varkw or "turn_intent" in params):
                validate_kwargs["turn_intent"] = turn_intent
            if pedagogy_meta is not None and (has_varkw or "pedagogy_meta" in params):
                validate_kwargs["pedagogy_meta"] = pedagogy_meta
            if model is not None and (has_varkw or "model" in params):
                validate_kwargs["model"] = model
            if reasoning_effort is not None and (
                has_varkw or "reasoning_effort" in params
            ):
                validate_kwargs["reasoning_effort"] = reasoning_effort
            if usage is not None and (has_varkw or "usage" in params):
                validate_kwargs["usage"] = usage
            if retrieval_mode is not None and (has_varkw or "retrieval_mode" in params):
                validate_kwargs["retrieval_mode"] = retrieval_mode
            if retrieval_trace is not None and (has_varkw or "retrieval_trace" in params):
                validate_kwargs["retrieval_trace"] = retrieval_trace
            if timing is not None and (has_varkw or "timing" in params):
                validate_kwargs["timing"] = timing
        except (TypeError, ValueError):
            pass

        validated = fn(draft, mode, provider, citations_by_id, **validate_kwargs)
        if not isinstance(validated, (AnswerContentV2, AnswerContentV3, AnswerContentV4)):
            if isinstance(validated, Mapping) and validated.get("schema_version") == 4:
                validated = AnswerContentV4.model_validate(validated)
            elif isinstance(validated, Mapping) and validated.get("schema_version") == 3:
                validated = AnswerContentV3.model_validate(validated)
            else:
                validated = AnswerContentV2.model_validate(validated)
        if validated.mode != mode or validated.provider != provider:
            raise WorkspaceError(
                502,
                "invalid_provider_answer",
                "回答校验结果的模式或来源标识与当前请求不一致。",
            )
        if isinstance(validated, AnswerContentV4):
            validate_answer_content_v4_invariants(
                validated,
                error_status=502,
                error_code="invalid_provider_answer",
            )
        elif isinstance(validated, AnswerContentV3):
            validate_answer_content_v3_invariants(
                validated,
                error_status=502,
                error_code="invalid_provider_answer",
            )
            validate_blocks_v3_invariants(
                validated.blocks,
                mode=mode,
                provider=provider,
                citations_by_id=citations_by_id,
                allowed_rich_kinds=allowed_rich_kinds,
                error_status=502,
                error_code="invalid_provider_answer",
            )
        else:
            validate_answer_content_v2_invariants(
                validated,
                error_status=502,
                error_code="invalid_provider_answer",
            )
            validate_learning_blocks(
                validated.learning_blocks,
                mode=mode,
                allowed_citation_ids=set(citations_by_id.keys()),
                allowed_kinds=allowed_learning_kinds,
                allow_empty_when_disallowed=True,
                error_status=502,
                error_code="invalid_provider_answer",
            )
        for citation in validated.citations:
            expected = citations_by_id.get(citation.citation_id)
            if expected is None or citation != expected:
                raise WorkspaceError(
                    502,
                    "invalid_provider_answer",
                    "回答包含未经授权或被篡改的引用快照。",
                )
        return validated

    def _commit_turn(
        self,
        run: _ActiveRun,
        manager: WorkspaceManager,
        validated: AnswerContent,
    ) -> list[HistoryMessageResponse]:
        # Reacquire a fresh shared lease + write transaction; refuse old workspace roots!
        with manager.lease() as store:
            if store.root != run.initial_root:
                raise WorkspaceError(
                    409,
                    "workspace_changed",
                    "工作区存储目录已迁移，未向旧目录写入。请在新工作区重新提问。",
                )
            user_msg_id = str(uuid.uuid4())
            assistant_msg_id = str(uuid.uuid4())
            user_content_json = MessageContent(
                text=run.question, exam_context=run.exam_context or None, exam_image_count=len(run.exam_images),
            ).model_dump_json()
            stored_answer = validated.model_dump(mode="json")
            if (
                (isinstance(validated, AnswerContentV4) or is_live_provider(run.provider))
                and not (isinstance(validated, AnswerContentV4) and validated.truncated)
                and not run.visual_review and not run.attachment_ids and not run.exam_selection
                and (run.provider != "hub" or run.hub_runtime is not None)
            ):
                stored_answer["context_scope_hash"] = compute_scope_signature(
                    mode=run.mode, provider=run.provider, sorted_source_ids=run.sorted_source_ids,
                    source_versions=run.expected_source_versions, recipient=_context_recipient(run),
                )
                shared = _course_scope_hash(run)
                if shared:
                    stored_answer["shared_context_hash"] = shared
            assistant_content_json = json.dumps(stored_answer, ensure_ascii=False)

            with store.transaction(write=True) as conn:
                if run.used_subscription:
                    from ... import subscription as _sub

                    try:
                        _sub.verify_commit_login(run.expected_subscription_login)
                    except _sub.AuthorizationRequired as exc:
                        raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
                require_notebook(conn, run.notebook_id)
                _require_conversation(conn, run.notebook_id, run.conversation_id)
                if run.sorted_source_ids:
                    current_versions = _validate_selected_sources(
                        conn, run.notebook_id, run.sorted_source_ids
                    )
                    if current_versions != run.expected_source_versions:
                        raise WorkspaceError(
                            409,
                            "source_not_ready",
                            "所选资料索引或版本在生成期间已变更，未保存本次回答，请重试。",
                        )

                if run.target_assistant_message_id is not None:
                    existing_regen = _lookup_committed_regenerate(
                        conn,
                        run.notebook_id,
                        run.conversation_id,
                        run.run_id,
                        expected_assistant_id=run.target_assistant_message_id,
                        expected_user_id=run.target_user_message_id,
                    )
                    if existing_regen is not None:
                        return [
                            HistoryMessageResponse.model_validate(item)
                            for item in existing_regen.data["messages"]
                        ]
                    target_am_id = run.target_assistant_message_id
                    target_um_id = run.target_user_message_id
                    assert target_um_id is not None
                    cur_am = conn.execute(
                        "SELECT id, content_json, ui_state_json, created_at FROM messages "
                        "WHERE id = ? AND conversation_id = ? AND role = 'assistant'",
                        (target_am_id, run.conversation_id),
                    ).fetchone()
                    if cur_am is None:
                        raise WorkspaceError(404, "not_found", "目标回答消息不存在。")

                    ver_stat = conn.execute(
                        "SELECT COUNT(*) AS cnt, COALESCE(MAX(version_index), -1) AS max_idx "
                        "FROM message_versions WHERE message_id = ? AND conversation_id = ?",
                        (target_am_id, run.conversation_id),
                    ).fetchone()
                    now = utc_now()
                    if int(ver_stat["cnt"]) == 0:
                        conn.execute(
                            "INSERT INTO message_versions "
                            "(id, message_id, conversation_id, version_index, style, run_id, content_json, ui_state_json, created_at) "
                            "VALUES (?, ?, ?, 0, 'original', NULL, ?, ?, ?)",
                            (
                                str(uuid.uuid4()),
                                target_am_id,
                                run.conversation_id,
                                cur_am["content_json"],
                                cur_am["ui_state_json"],
                                cur_am["created_at"],
                            ),
                        )
                        next_version_index = 1
                    else:
                        next_version_index = int(ver_stat["max_idx"]) + 1

                    conn.execute(
                        "INSERT INTO message_versions "
                        "(id, message_id, conversation_id, version_index, style, run_id, content_json, ui_state_json, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                        (
                            str(uuid.uuid4()),
                            target_am_id,
                            run.conversation_id,
                            next_version_index,
                            run.regenerate_style or "retry",
                            run.run_id,
                            assistant_content_json,
                            now,
                        ),
                    )
                    conn.execute(
                        "UPDATE messages "
                        "SET content_json = ?, ui_state_json = NULL, active_version_index = ? "
                        "WHERE id = ? AND conversation_id = ?",
                        (assistant_content_json, next_version_index, target_am_id, run.conversation_id),
                    )
                    # Keep answer_turns.request_hash scope prefix aligned when provider/mode changes
                    updated_scope_hash = compute_request_hash(
                        run.question,
                        run.mode,
                        run.sorted_source_ids,
                        provider=run.provider,
                        visual_review=run.visual_review,
                    )
                    existing_at = conn.execute(
                        "SELECT request_hash FROM answer_turns "
                        "WHERE conversation_id = ? AND assistant_message_id = ? LIMIT 1",
                        (run.conversation_id, target_am_id),
                    ).fetchone()
                    if existing_at is not None:
                        old_prefix, sep, old_rest = str(existing_at["request_hash"]).partition(":")
                        if old_prefix != updated_scope_hash:
                            new_req_hash = (
                                f"{updated_scope_hash}{sep}{old_rest}" if sep else updated_scope_hash
                            )
                            conn.execute(
                                "UPDATE answer_turns SET request_hash = ? "
                                "WHERE conversation_id = ? AND assistant_message_id = ?",
                                (new_req_hash, run.conversation_id, target_am_id),
                            )
                    conn.execute(
                        "UPDATE conversations SET updated_at = ? WHERE id = ? AND notebook_id = ?",
                        (now, run.conversation_id, run.notebook_id),
                    )
                    rows = conn.execute(
                        "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
                        "active_version_index, created_at, status "
                        "FROM messages WHERE conversation_id = ? AND id IN (?, ?) ORDER BY position ASC",
                        (run.conversation_id, target_um_id, target_am_id),
                    ).fetchall()
                    att_map = list_message_attachments_map(conn, run.notebook_id, [target_um_id])
                    versions_map = load_message_versions_map(conn, run.conversation_id, [target_am_id])
                    return [
                        row_to_message(
                            row,
                            attachments=att_map.get(str(row["id"])),
                            versions=versions_map.get(str(row["id"])),
                        )
                        for row in rows
                    ]

                existing_turn = conn.execute(
                    "SELECT 1 FROM answer_turns WHERE conversation_id = ? AND run_id = ?",
                    (run.conversation_id, run.run_id),
                ).fetchone()
                if existing_turn is not None:
                    replay = _lookup_committed_turn(
                        conn, run.conversation_id, run.run_id, run.request_hash
                    )
                    assert replay is not None
                    return [
                        HistoryMessageResponse.model_validate(item)
                        for item in replay.data["messages"]
                    ]

                max_pos_row = conn.execute(
                    "SELECT COALESCE(MAX(position), 0) AS max_pos "
                    "FROM messages WHERE conversation_id = ?",
                    (run.conversation_id,),
                ).fetchone()
                base_pos = int(max_pos_row["max_pos"])
                user_pos = base_pos + 1
                assistant_pos = base_pos + 2
                now = utc_now()

                conn.execute(
                    "INSERT INTO messages "
                    "(id, conversation_id, position, role, content_json, created_at, status) "
                    "VALUES (?, ?, ?, 'user', ?, ?, 'complete')",
                    (
                        user_msg_id,
                        run.conversation_id,
                        user_pos,
                        user_content_json,
                        now,
                    ),
                )
                if run.exam_images:
                    import base64

                    conn.executemany(
                        "INSERT INTO conversation_question_images(message_id, position, mime, content) VALUES (?, ?, ?, ?)",
                        [(user_msg_id, index, image.mime, base64.b64decode(image.data_url.split(",", 1)[1], validate=True))
                         for index, image in enumerate(run.exam_images, start=1)],
                    )
                if run.attachment_ids:
                    bind_chat_attachments_to_message(
                        conn,
                        notebook_id=run.notebook_id,
                        conversation_id=run.conversation_id,
                        message_id=user_msg_id,
                        attachment_ids=run.attachment_ids,
                    )
                conn.execute(
                    "INSERT INTO messages "
                    "(id, conversation_id, position, role, content_json, created_at, status) "
                    "VALUES (?, ?, ?, 'assistant', ?, ?, 'complete')",
                    (
                        assistant_msg_id,
                        run.conversation_id,
                        assistant_pos,
                        assistant_content_json,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ? AND notebook_id = ?",
                    (now, run.conversation_id, run.notebook_id),
                )
                request_meta_json = json.dumps(
                    {
                        "mode": run.mode,
                        "selected_source_ids": list(run.sorted_source_ids),
                        "pin_source_ids": list(run.pin_source_ids),
                        "provider": run.provider,
                        "provider_id": run.provider_id,
                        "model": run.selected_model,
                        "reasoning_effort": run.reasoning_effort,
                        "response_format": run.response_format,
                        "retrieval_strategy": run.retrieval_strategy,
                        "turn_intent": run.turn_intent,
                        "visual_review": run.visual_review,
                        "visual_style": run.visual_style,
                        "active_skill_ids": list(run.active_skill_ids),
                    },
                    ensure_ascii=False,
                )
                conn.execute(
                    "INSERT INTO answer_turns "
                    "(conversation_id, run_id, request_hash, user_message_id, assistant_message_id, request_meta_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        run.conversation_id,
                        run.run_id,
                        run.request_hash,
                        user_msg_id,
                        assistant_msg_id,
                        request_meta_json,
                    ),
                )

                rows = conn.execute(
                    "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
                    "active_version_index, created_at, status "
                    "FROM messages WHERE conversation_id = ? AND id IN (?, ?) ORDER BY position ASC",
                    (run.conversation_id, user_msg_id, assistant_msg_id),
                ).fetchall()
                return [
                    row_to_message(
                        row,
                        attachments=(
                            run.chat_attachment_metas if str(row["id"]) == user_msg_id else None
                        ),
                    )
                    for row in rows
                ]
