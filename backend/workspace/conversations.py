"""Notebook-scoped conversations and ordered message history routes/service."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError, field_validator, model_serializer

from .common import (
    WorkspaceError,
    get_workspace,
    require_notebook,
    utc_now,
    verify_workspace_action,
)
from .db import WorkspaceStore
from .knowledge.chat_attachments import ChatAttachmentMeta, list_message_attachments_map
from .knowledge.contracts import (
    AnswerContent,
    AnswerContentV2,
    AnswerContentV3,
    AnswerContentV4,
    MessageVersionStyle,
)
from .knowledge.learning import LEARNING_AID_KINDS, validate_learning_blocks
from .knowledge.rich_reply import validate_blocks_v3_invariants

DEFAULT_CONVERSATION_TITLE = "新会话"
MAX_TITLE_LENGTH = 120
MAX_UI_STATE_BYTES = 65_536
VALID_MESSAGE_ROLES = ("user", "assistant")

_CONVERSATION_SELECT_SQL = """
SELECT c.id, c.notebook_id, c.title, c.created_at, c.updated_at,
       c.default_model, c.default_reasoning_effort,
       c.is_primary, c.pinned, c.parent_conversation_id, c.branched_from_message_id,
       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count,
       (SELECT m2.content_json FROM messages m2
        WHERE m2.conversation_id = c.id
        ORDER BY m2.position DESC LIMIT 1) AS last_content_json
FROM conversations c
"""

router = APIRouter(tags=["conversations"])


def _validate_title(value: str) -> str:
    if "\x00" in value:
        raise ValueError("会话标题包含非法空字符。")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("会话标题不能为空。")
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise ValueError(f"会话标题长度不能超过 {MAX_TITLE_LENGTH} 个字符。")
    return cleaned


def _parse_uuid_str(value: str, field_name: str) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise WorkspaceError(422, "invalid_input", f"{field_name} 必须为有效的 UUID。") from exc


class ConversationResponse(BaseModel):
    """Serialized conversation summary."""

    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    title: str
    created_at: str
    updated_at: str
    default_model: str | None = None
    default_reasoning_effort: str | None = None
    is_primary: bool = False
    pinned: bool = False
    parent_conversation_id: str | None = None
    branched_from_message_id: str | None = None
    message_count: int = 0
    last_message_preview: str | None = None


class ConversationCreate(BaseModel):
    """Payload for creating a conversation inside an active notebook."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: StrictStr = DEFAULT_CONVERSATION_TITLE

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return _validate_title(value)


class ConversationUpdate(BaseModel):
    """Payload for updating conversation title, pinned status, or default model/reasoning preferences."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: StrictStr | None = None
    pinned: StrictBool | None = None
    default_model: StrictStr | None = None
    default_reasoning_effort: StrictStr | None = None

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_title(value)

    @field_validator("default_model")
    @classmethod
    def check_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("模型名称包含非法空字符。")
        cleaned = value.strip()
        if len(cleaned) > 120:
            raise ValueError("模型名称长度不能超过 120 个字符。")
        return cleaned or None

    @field_validator("default_reasoning_effort")
    @classmethod
    def check_effort(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("推理档位包含非法空字符。")
        cleaned = value.strip().lower()
        if len(cleaned) > 32:
            raise ValueError("推理档位长度不能超过 32 个字符。")
        return cleaned or None


class MessageContent(BaseModel):
    """Structured message body stored in ``messages.content_json``."""

    model_config = ConfigDict(extra="forbid")

    text: str
    exam_context: str | None = Field(default=None, exclude_if=lambda value: value is None)
    exam_image_count: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)


class ConversationBranchCreate(BaseModel):
    """Payload for branching a conversation up to and including ``message_id``."""

    model_config = ConfigDict(extra="forbid", strict=True)

    message_id: StrictStr
    title: StrictStr | None = None

    @field_validator("title")
    @classmethod
    def check_branch_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_title(value)


class MessageUiStatePatch(BaseModel):
    """Payload for persisting interactive v4 widget UI state on a message."""

    model_config = ConfigDict(extra="forbid")

    ui_state: dict[str, Any]


class MessageActiveVersionPatch(BaseModel):
    """Payload for switching the active version snapshot of an assistant message."""

    model_config = ConfigDict(extra="forbid", strict=True)

    version_index: int = Field(ge=0)


class MessageVersionResponse(BaseModel):
    """Serialized snapshot of a single generated version of an assistant message."""

    model_config = ConfigDict(extra="forbid")

    version_index: int
    style: MessageVersionStyle = "original"
    content_json: MessageContent | AnswerContent
    ui_state_json: dict[str, Any] | None = None
    created_at: str


class HistoryMessageResponse(BaseModel):
    """Serialized ordered conversation message."""

    model_config = ConfigDict(extra="forbid")

    id: str
    conversation_id: str
    position: int
    role: Literal["user", "assistant"]
    content_json: MessageContent | AnswerContent
    ui_state_json: dict[str, Any] | None = None
    attachments: list[ChatAttachmentMeta] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    active_version_index: int = 0
    versions: list[MessageVersionResponse] = Field(default_factory=list)
    created_at: str
    status: Literal["complete"]

    @model_serializer(mode="wrap")
    def _serialize_compact(self, handler):
        data = handler(self)
        if not self.versions or len(self.versions) < 2:
            data.pop("versions", None)
            data.pop("active_version_index", None)
        return data


def _extract_last_preview(raw_json: str | None) -> str | None:
    if not raw_json:
        return None
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    text = parsed.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip().replace("\n", " ")[:96]
    raw_text = parsed.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        return raw_text.strip().replace("\n", " ")[:96]
    for container_key, item_key in (("parts", "markdown"), ("blocks", "markdown")):
        items = parsed.get(container_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and isinstance(item.get(item_key), str):
                    candidate = item[item_key].strip()
                    if candidate:
                        return candidate.replace("\n", " ")[:96]
    return None


def _row_to_conversation(row: sqlite3.Row) -> ConversationResponse:
    keys = row.keys()
    return ConversationResponse(
        id=row["id"],
        notebook_id=row["notebook_id"],
        title=row["title"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        default_model=row["default_model"] if "default_model" in keys else None,
        default_reasoning_effort=(
            row["default_reasoning_effort"] if "default_reasoning_effort" in keys else None
        ),
        is_primary=bool(row["is_primary"]) if "is_primary" in keys else False,
        pinned=bool(row["pinned"]) if "pinned" in keys else False,
        parent_conversation_id=(
            row["parent_conversation_id"] if "parent_conversation_id" in keys else None
        ),
        branched_from_message_id=(
            row["branched_from_message_id"] if "branched_from_message_id" in keys else None
        ),
        message_count=int(row["message_count"] or 0) if "message_count" in keys else 0,
        last_message_preview=(
            _extract_last_preview(row["last_content_json"])
            if "last_content_json" in keys
            else None
        ),
    )


def resolve_primary_conversation_id(
    conn: sqlite3.Connection, notebook_id: str
) -> str | None:
    """Return explicit primary conversation ID, falling back to pinned/most-recently-updated."""
    row = conn.execute(
        "SELECT id FROM conversations WHERE notebook_id = ? "
        "ORDER BY is_primary DESC, pinned DESC, updated_at DESC, id ASC LIMIT 1",
        (notebook_id,),
    ).fetchone()
    return str(row["id"]) if row is not None else None


def validate_answer_content_v2_invariants(
    content: AnswerContentV2,
    *,
    error_status: int = 500,
    error_code: str = "corrupt_message",
) -> AnswerContentV2:
    """Verify structural origin ordering and citation invariants on ``AnswerContentV2``."""
    seen_citations: set[str] = set()
    for citation in content.citations:
        if citation.citation_id in seen_citations:
            raise WorkspaceError(
                error_status, error_code, "回答引用列表包含重复的引用标识。"
            )
        seen_citations.add(citation.citation_id)

    if content.mode == "sources_only":
        is_insufficient = (
            len(content.parts) == 1 and content.parts[0].origin == "insufficient"
        )
        if is_insufficient and content.learning_blocks:
            raise WorkspaceError(
                error_status,
                error_code,
                "证据不足回答不能包含学习辅助组件。",
            )
        if not is_insufficient and not all(
            part.origin == "course" for part in content.parts
        ):
            raise WorkspaceError(
                error_status,
                error_code,
                "仅限资料模式的回答段落出处不合法。",
            )
    elif content.mode == "mixed":
        saw_non_course = False
        non_course_origins: set[str] = set()
        for part in content.parts:
            if part.origin == "course":
                if saw_non_course:
                    raise WorkspaceError(
                        error_status,
                        error_code,
                        "智能混合模式中课程资料段必须排在补充段之前。",
                    )
            elif part.origin in ("demo", "general"):
                saw_non_course = True
                non_course_origins.add(part.origin)
            else:
                raise WorkspaceError(
                    error_status,
                    error_code,
                    "智能混合模式包含不支持的段落出处。",
                )
        if len(non_course_origins) > 1:
            raise WorkspaceError(
                error_status,
                error_code,
                "智能混合模式不能同时混用演示段和常识段。",
            )
    elif content.mode == "free":
        origins = {part.origin for part in content.parts}
        if not origins.issubset({"demo", "general"}) or len(origins) > 1:
            raise WorkspaceError(
                error_status,
                error_code,
                "自由问答模式只能包含演示或常识段落。",
            )

    referenced_ids: set[str] = set()
    for part in content.parts:
        if part.origin == "course":
            if not part.citation_ids:
                raise WorkspaceError(
                    error_status, error_code, "课程资料回答段必须至少包含一条引用。"
                )
            if len(part.citation_ids) != len(set(part.citation_ids)):
                raise WorkspaceError(
                    error_status, error_code, "回答段落内存在重复引用标识。"
                )
            for citation_id in part.citation_ids:
                if citation_id not in seen_citations:
                    raise WorkspaceError(
                        error_status, error_code, "回答段落引用了未知的引用标识。"
                    )
                referenced_ids.add(citation_id)
        else:
            if part.citation_ids:
                raise WorkspaceError(
                    error_status, error_code, "非课程资料段落不能包含资料引用。"
                )

    _, block_referenced_ids = validate_learning_blocks(
        content.learning_blocks,
        mode=content.mode,
        allowed_citation_ids=seen_citations,
        allowed_kinds=frozenset(LEARNING_AID_KINDS),
        allow_empty_when_disallowed=True,
        error_status=error_status,
        error_code=error_code,
    )
    referenced_ids.update(block_referenced_ids)

    if seen_citations != referenced_ids:
        raise WorkspaceError(
            error_status, error_code, "回答引用快照与段落实际引用不一致。"
        )
    return content


def validate_answer_content_v3_invariants(
    content: AnswerContentV3,
    *,
    error_status: int = 500,
    error_code: str = "corrupt_message",
) -> AnswerContentV3:
    """Verify structural, provenance, and citation invariants on ``AnswerContentV3``."""
    citations_by_id: dict[str, Any] = {}
    for citation in content.citations:
        if citation.citation_id in citations_by_id:
            raise WorkspaceError(
                error_status, error_code, "回答引用列表包含重复的引用标识。"
            )
        citations_by_id[citation.citation_id] = citation

    used_ids = validate_blocks_v3_invariants(
        content.blocks,
        mode=content.mode,
        provider=content.provider,
        citations_by_id=citations_by_id,
        allowed_rich_kinds=None,
        error_status=error_status,
        error_code=error_code,
    )
    if set(citations_by_id.keys()) != used_ids:
        raise WorkspaceError(
            error_status, error_code, "回答引用快照与内容块实际引用不一致。"
        )
    return content


def validate_answer_content_v4_invariants(
    content: AnswerContentV4,
    *,
    error_status: int = 500,
    error_code: str = "corrupt_message",
) -> AnswerContentV4:
    """Verify structural and citation invariants on persisted ``AnswerContentV4``."""
    if not content.raw_text.strip() or "\x00" in content.raw_text:
        raise WorkspaceError(error_status, error_code, "回答正文不能为空或包含空字符。")
    seen_citations: set[str] = set()
    for citation in content.citations:
        if citation.citation_id in seen_citations:
            raise WorkspaceError(error_status, error_code, "回答引用列表包含重复的引用标识。")
        seen_citations.add(citation.citation_id)
    if content.mode == "free" and seen_citations:
        raise WorkspaceError(error_status, error_code, "自由问答模式不能包含资料引用。")
    return content


def parse_message_content(
    raw_json: str, *, role: str
) -> MessageContent | AnswerContent:
    """Decode and validate Phase 1 ``{text}``, Phase 2 ``v2``, Batch B ``v3``, or V2-4 ``v4`` JSON."""
    try:
        parsed = json.loads(raw_json)
    except (TypeError, ValueError) as exc:
        raise WorkspaceError(500, "corrupt_message", "会话消息内容格式损坏。") from exc
    if not isinstance(parsed, dict):
        raise WorkspaceError(500, "corrupt_message", "会话消息内容格式损坏。")

    if "schema_version" in parsed:
        if role != "assistant":
            raise WorkspaceError(
                500, "corrupt_message", "用户消息不支持版本化回答格式。"
            )
        refs = parsed.get("web_citations", [])
        if not isinstance(refs, list) or len(refs) > 8 or any(
            not isinstance(ref, dict) or ref.get("citation_id") != f"W{i}"
            for i, ref in enumerate(refs, 1)
        ) or (parsed.get("mode") == "sources_only" and (refs or parsed.get("web_search"))):
            raise WorkspaceError(500, "corrupt_message", "会话网页引用格式损坏。")
        version = parsed.get("schema_version")
        if version == 2:
            try:
                content_v2 = AnswerContentV2.model_validate(parsed)
            except ValidationError as exc:
                raise WorkspaceError(
                    500, "corrupt_message", "会话回答消息内容格式损坏。"
                ) from exc
            return validate_answer_content_v2_invariants(
                content_v2, error_status=500, error_code="corrupt_message"
            )
        if version == 3:
            try:
                content_v3 = AnswerContentV3.model_validate(parsed)
            except ValidationError as exc:
                raise WorkspaceError(
                    500, "corrupt_message", "会话富回复消息内容格式损坏。"
                ) from exc
            return validate_answer_content_v3_invariants(
                content_v3, error_status=500, error_code="corrupt_message"
            )
        if version == 4:
            try:
                content_v4 = AnswerContentV4.model_validate(parsed)
            except ValidationError as exc:
                raise WorkspaceError(
                    500, "corrupt_message", "会话流式混合回复内容格式损坏。"
                ) from exc
            return validate_answer_content_v4_invariants(
                content_v4, error_status=500, error_code="corrupt_message"
            )
        raise WorkspaceError(
            500, "corrupt_message", "不支持的会话消息格式版本。"
        )

    if not isinstance(parsed.get("text"), str):
        raise WorkspaceError(500, "corrupt_message", "会话消息内容缺少有效的 text 字段。")
    try:
        return MessageContent.model_validate(parsed)
    except ValidationError as exc:
        raise WorkspaceError(500, "corrupt_message", "会话消息内容格式损坏。") from exc


def _parse_ui_state_json(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None


def load_message_versions_map(
    conn: sqlite3.Connection,
    conversation_id: str,
    message_ids: list[str],
) -> dict[str, list[MessageVersionResponse]]:
    """Load persisted multi-version snapshots for assistant messages (omits single-version messages)."""
    if not message_ids:
        return {}
    placeholders = ",".join("?" for _ in message_ids)
    try:
        rows = conn.execute(
            f"SELECT message_id, version_index, style, content_json, ui_state_json, created_at "
            f"FROM message_versions "
            f"WHERE conversation_id = ? AND message_id IN ({placeholders}) "
            f"ORDER BY message_id ASC, version_index ASC",
            (conversation_id, *message_ids),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return {}
        raise

    grouped: dict[str, list[MessageVersionResponse]] = {}
    for row in rows:
        mid = str(row["message_id"])
        content = parse_message_content(row["content_json"], role="assistant")
        ui_state = _parse_ui_state_json(row["ui_state_json"])
        grouped.setdefault(mid, []).append(
            MessageVersionResponse(
                version_index=int(row["version_index"]),
                style=row["style"],
                content_json=content,
                ui_state_json=ui_state,
                created_at=str(row["created_at"]),
            )
        )
    return {mid: items for mid, items in grouped.items() if len(items) >= 2}


def row_to_message(
    row: sqlite3.Row,
    *,
    attachments: list[ChatAttachmentMeta] | None = None,
    versions: list[MessageVersionResponse] | None = None,
) -> HistoryMessageResponse:
    """Validate and serialize a ``messages`` SQLite row into ``HistoryMessageResponse``."""
    role = row["role"]
    if role not in VALID_MESSAGE_ROLES or row["status"] != "complete":
        raise WorkspaceError(500, "corrupt_message", "会话消息状态或角色无效。")
    content = parse_message_content(row["content_json"], role=role)
    keys = row.keys()
    ui_state = _parse_ui_state_json(row["ui_state_json"]) if "ui_state_json" in keys else None
    raw_active_idx = int(row["active_version_index"] or 0) if "active_version_index" in keys else 0
    valid_versions = list(versions) if versions and len(versions) >= 2 else []
    if valid_versions:
        if not (0 <= raw_active_idx < len(valid_versions)):
            raw_active_idx = len(valid_versions) - 1
    else:
        raw_active_idx = 0
    return HistoryMessageResponse(
        id=row["id"],
        conversation_id=row["conversation_id"],
        position=row["position"],
        role=role,
        content_json=content,
        ui_state_json=ui_state,
        attachments=list(attachments or []),
        active_version_index=raw_active_idx,
        versions=valid_versions,
        created_at=row["created_at"],
        status="complete",
    )


def _row_to_message(row: sqlite3.Row) -> HistoryMessageResponse:
    return row_to_message(row)


def append_message(
    store: WorkspaceStore,
    notebook_id: str,
    conversation_id: str,
    role: str,
    text: str,
) -> dict[str, Any]:
    """Append an ordered message to a conversation and bump its updated_at timestamp."""
    nb_id = _parse_uuid_str(notebook_id, "notebook_id")
    conv_id = _parse_uuid_str(conversation_id, "conversation_id")
    if not isinstance(role, str) or role not in VALID_MESSAGE_ROLES:
        raise WorkspaceError(422, "invalid_input", "消息角色必须为 user 或 assistant。")
    if not isinstance(text, str) or not text.strip():
        raise WorkspaceError(422, "invalid_input", "消息内容不能为空。")

    msg_id = str(uuid.uuid4())
    content_obj = {"text": text}
    content_json = json.dumps(content_obj, ensure_ascii=False)

    with store.transaction(write=True) as conn:
        now = utc_now()
        require_notebook(conn, nb_id)
        conv_row = conn.execute(
            "SELECT id FROM conversations WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
        if conv_row is None:
            raise WorkspaceError(404, "not_found", "会话不存在。")

        max_pos_row = conn.execute(
            "SELECT COALESCE(MAX(position), 0) AS max_pos "
            "FROM messages WHERE conversation_id = ?",
            (conv_id,),
        ).fetchone()
        next_position = int(max_pos_row["max_pos"]) + 1

        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'complete')",
            (msg_id, conv_id, next_position, role, content_json, now),
        )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ? AND notebook_id = ?",
            (now, conv_id, nb_id),
        )

    return {
        "id": msg_id,
        "conversation_id": conv_id,
        "position": next_position,
        "role": role,
        "content_json": content_obj,
        "created_at": now,
        "status": "complete",
    }


@router.get(
    "/notebooks/{notebook_id}/conversations",
    response_model=list[ConversationResponse],
)
def list_conversations(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[ConversationResponse]:
    nb_id = str(notebook_id)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        rows = conn.execute(
            f"{_CONVERSATION_SELECT_SQL} "
            "WHERE c.notebook_id = ? "
            "ORDER BY c.is_primary DESC, c.pinned DESC, c.updated_at DESC, c.id ASC",
            (nb_id,),
        ).fetchall()
    return [_row_to_conversation(row) for row in rows]


@router.post(
    "/notebooks/{notebook_id}/conversations",
    response_model=ConversationResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
def create_conversation(
    notebook_id: UUID,
    payload: ConversationCreate = Body(default_factory=ConversationCreate),
    store: WorkspaceStore = Depends(get_workspace),
) -> ConversationResponse:
    nb_id = str(notebook_id)
    conv_id = str(uuid.uuid4())
    with store.transaction(write=True) as conn:
        now = utc_now()
        require_notebook(conn, nb_id)
        conn.execute(
            "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (conv_id, nb_id, payload.title, now, now),
        )
        row = conn.execute(
            f"{_CONVERSATION_SELECT_SQL} WHERE c.id = ? AND c.notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
    return _row_to_conversation(row)


@router.patch(
    "/notebooks/{notebook_id}/conversations/{conversation_id}",
    response_model=ConversationResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def update_conversation(
    notebook_id: UUID,
    conversation_id: UUID,
    payload: ConversationUpdate,
    store: WorkspaceStore = Depends(get_workspace),
) -> ConversationResponse:
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    fields = payload.model_fields_set
    if not fields:
        raise WorkspaceError(422, "empty_patch", "未提供可更新的会话设置。")

    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        existing = conn.execute(
            "SELECT id, title, pinned, default_model, default_reasoning_effort, updated_at "
            "FROM conversations WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
        if existing is None:
            raise WorkspaceError(404, "not_found", "会话不存在。")

        next_title = payload.title if "title" in fields and payload.title is not None else existing["title"]
        next_pinned = int(bool(payload.pinned)) if "pinned" in fields and payload.pinned is not None else int(existing["pinned"])
        next_model = payload.default_model if "default_model" in fields else existing["default_model"]
        next_effort = (
            payload.default_reasoning_effort
            if "default_reasoning_effort" in fields
            else existing["default_reasoning_effort"]
        )
        only_pin_toggle = fields == {"pinned"}
        next_updated = existing["updated_at"] if only_pin_toggle else utc_now()
        conn.execute(
            "UPDATE conversations "
            "SET title = ?, pinned = ?, default_model = ?, default_reasoning_effort = ?, updated_at = ? "
            "WHERE id = ? AND notebook_id = ?",
            (next_title, next_pinned, next_model, next_effort, next_updated, conv_id, nb_id),
        )
        row = conn.execute(
            f"{_CONVERSATION_SELECT_SQL} WHERE c.id = ? AND c.notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
    return _row_to_conversation(row)


@router.post(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/set-primary",
    response_model=ConversationResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def set_primary_conversation_route(
    notebook_id: UUID,
    conversation_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> ConversationResponse:
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        existing = conn.execute(
            "SELECT id FROM conversations WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
        if existing is None:
            raise WorkspaceError(404, "not_found", "会话不存在。")
        conn.execute(
            "UPDATE conversations SET is_primary = 0 WHERE notebook_id = ? AND is_primary != 0",
            (nb_id,),
        )
        conn.execute(
            "UPDATE conversations SET is_primary = 1 WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        )
        row = conn.execute(
            f"{_CONVERSATION_SELECT_SQL} WHERE c.id = ? AND c.notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
    return _row_to_conversation(row)


@router.delete(
    "/notebooks/{notebook_id}/conversations/{conversation_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def delete_conversation_route(
    notebook_id: UUID,
    conversation_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, str]:
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        cursor = conn.execute(
            "DELETE FROM conversations WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        )
        if cursor.rowcount == 0:
            raise WorkspaceError(404, "not_found", "会话不存在。")
    return {"deleted": conv_id}


@router.post(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/branch",
    response_model=ConversationResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
def branch_conversation_route(
    notebook_id: UUID,
    conversation_id: UUID,
    payload: ConversationBranchCreate,
    store: WorkspaceStore = Depends(get_workspace),
) -> ConversationResponse:
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    target_msg_id = _parse_uuid_str(payload.message_id, "message_id")
    branch_id = str(uuid.uuid4())

    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        parent = conn.execute(
            "SELECT id, title FROM conversations WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
        if parent is None:
            raise WorkspaceError(404, "not_found", "会话不存在。")

        anchor = conn.execute(
            "SELECT id, position FROM messages WHERE id = ? AND conversation_id = ?",
            (target_msg_id, conv_id),
        ).fetchone()
        if anchor is None:
            raise WorkspaceError(404, "not_found", "分支目标消息不存在于当前会话。")

        source_msgs = conn.execute(
            "SELECT id, position, role, content_json, ui_state_json, created_at, status "
            "FROM messages WHERE conversation_id = ? AND position <= ? ORDER BY position ASC",
            (conv_id, int(anchor["position"])),
        ).fetchall()

        now = utc_now()
        default_branch_title = f"分支 · {parent['title']}"[:MAX_TITLE_LENGTH]
        branch_title = payload.title or default_branch_title

        conn.execute(
            "INSERT INTO conversations "
            "(id, notebook_id, title, is_primary, pinned, parent_conversation_id, branched_from_message_id, created_at, updated_at) "
            "VALUES (?, ?, ?, 0, 0, ?, ?, ?, ?)",
            (branch_id, nb_id, branch_title, conv_id, target_msg_id, now, now),
        )

        msg_id_map: dict[str, str] = {}
        for msg in source_msgs:
            new_msg_id = str(uuid.uuid4())
            msg_id_map[str(msg["id"])] = new_msg_id
            conn.execute(
                "INSERT INTO messages "
                "(id, conversation_id, position, role, content_json, ui_state_json, created_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_msg_id,
                    branch_id,
                    int(msg["position"]),
                    msg["role"],
                    msg["content_json"],
                    msg["ui_state_json"],
                    msg["created_at"],
                    msg["status"],
                ),
            )

        if msg_id_map:
            # The history loader needs the original request proof as well as
            # both messages. Never reuse a run ID or import a later checkpoint.
            turns = conn.execute(
                "SELECT t.request_hash, t.user_message_id, t.assistant_message_id, a.content_json "
                "FROM answer_turns t JOIN messages a ON a.id = t.assistant_message_id "
                "AND a.conversation_id = t.conversation_id "
                "WHERE t.conversation_id = ? AND a.position <= ? AND a.status = 'complete'",
                (conv_id, int(anchor["position"])),
            )
            for turn in turns:
                user_id = msg_id_map.get(turn["user_message_id"])
                assistant_id = msg_id_map.get(turn["assistant_message_id"])
                if not user_id or not assistant_id:
                    continue
                try:
                    content = json.loads(turn["content_json"])
                except (TypeError, ValueError):
                    continue
                if not isinstance(content, dict) or not content.get("context_scope_hash"):
                    continue
                conn.execute(
                    "INSERT INTO answer_turns "
                    "(conversation_id, run_id, request_hash, user_message_id, assistant_message_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (branch_id, str(uuid.uuid4()), turn["request_hash"], user_id, assistant_id),
                )

            placeholders = ",".join("?" for _ in msg_id_map)
            img_rows = conn.execute(
                f"SELECT message_id, position, mime, content FROM conversation_question_images "
                f"WHERE message_id IN ({placeholders}) ORDER BY message_id, position ASC",
                tuple(msg_id_map.keys()),
            ).fetchall()
            for img in img_rows:
                cloned_msg_id = msg_id_map.get(str(img["message_id"]))
                if cloned_msg_id:
                    conn.execute(
                        "INSERT INTO conversation_question_images (message_id, position, mime, content) "
                        "VALUES (?, ?, ?, ?)",
                        (cloned_msg_id, int(img["position"]), img["mime"], img["content"]),
                    )
            try:
                att_rows = conn.execute(
                    f"SELECT message_id, kind, filename, mime, byte_size, width, height, sha256, "
                    f"content_blob, extracted_text, saved_source_id, created_at "
                    f"FROM chat_attachments WHERE notebook_id = ? AND message_id IN ({placeholders}) "
                    f"ORDER BY created_at ASC",
                    (nb_id, *msg_id_map.keys()),
                ).fetchall()
                for att in att_rows:
                    cloned_msg_id = msg_id_map.get(str(att["message_id"]))
                    if cloned_msg_id:
                        conn.execute(
                            """
                            INSERT INTO chat_attachments (
                                id, notebook_id, conversation_id, message_id, kind, filename, mime,
                                byte_size, width, height, sha256, content_blob, extracted_text,
                                saved_source_id, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                str(uuid.uuid4()),
                                nb_id,
                                branch_id,
                                cloned_msg_id,
                                att["kind"],
                                att["filename"],
                                att["mime"],
                                att["byte_size"],
                                att["width"],
                                att["height"],
                                att["sha256"],
                                att["content_blob"],
                                att["extracted_text"],
                                att["saved_source_id"],
                                att["created_at"],
                            ),
                        )
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    import logging
                    logging.getLogger(__name__).warning("Branch attachment clone skipped (legacy schema): %s", exc)
                else:
                    raise

        row = conn.execute(
            f"{_CONVERSATION_SELECT_SQL} WHERE c.id = ? AND c.notebook_id = ?",
            (branch_id, nb_id),
        ).fetchone()
    return _row_to_conversation(row)


@router.patch(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/messages/{message_id}/ui-state",
    response_model=HistoryMessageResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def patch_message_ui_state_route(
    notebook_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    payload: MessageUiStatePatch,
    store: WorkspaceStore = Depends(get_workspace),
) -> HistoryMessageResponse:
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    msg_id = str(message_id)
    serialized = json.dumps(payload.ui_state, ensure_ascii=False)
    if len(serialized.encode("utf-8")) > MAX_UI_STATE_BYTES:
        raise WorkspaceError(422, "ui_state_too_large", "交互状态数据超过大小限制。")

    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        existing = conn.execute(
            """SELECT m.id, m.ui_state_json, m.active_version_index
               FROM messages m
               JOIN conversations c ON c.id = m.conversation_id
               WHERE m.id = ? AND m.conversation_id = ? AND c.notebook_id = ?""",
            (msg_id, conv_id, nb_id),
        ).fetchone()
        if existing is None:
            raise WorkspaceError(404, "not_found", "消息不存在于当前课程会话。")

        current_state = _parse_ui_state_json(existing["ui_state_json"]) or {}
        merged_state = {**current_state, **payload.ui_state}
        merged_serialized = json.dumps(merged_state, ensure_ascii=False)
        if len(merged_serialized.encode("utf-8")) > MAX_UI_STATE_BYTES:
            raise WorkspaceError(422, "ui_state_too_large", "合并后的交互状态超过大小限制。")

        conn.execute(
            "UPDATE messages SET ui_state_json = ? WHERE id = ? AND conversation_id = ?",
            (merged_serialized, msg_id, conv_id),
        )
        active_ver_idx = int(existing["active_version_index"] or 0)
        conn.execute(
            "UPDATE message_versions SET ui_state_json = ? "
            "WHERE message_id = ? AND conversation_id = ? AND version_index = ?",
            (merged_serialized, msg_id, conv_id, active_ver_idx),
        )
        updated = conn.execute(
            "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
            "active_version_index, created_at, status "
            "FROM messages WHERE id = ? AND conversation_id = ?",
            (msg_id, conv_id),
        ).fetchone()
        versions_map = load_message_versions_map(conn, conv_id, [msg_id])
    return row_to_message(updated, versions=versions_map.get(msg_id))


@router.patch(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/messages/{message_id}/active-version",
    response_model=HistoryMessageResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def patch_message_active_version_route(
    notebook_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    payload: MessageActiveVersionPatch,
    store: WorkspaceStore = Depends(get_workspace),
) -> HistoryMessageResponse:
    """Switch active version snapshot for a regenerated assistant message and sync display/context content."""
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    msg_id = str(message_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        existing = conn.execute(
            """SELECT m.id, m.role
               FROM messages m
               JOIN conversations c ON c.id = m.conversation_id
               WHERE m.id = ? AND m.conversation_id = ? AND c.notebook_id = ?""",
            (msg_id, conv_id, nb_id),
        ).fetchone()
        if existing is None:
            raise WorkspaceError(404, "not_found", "消息不存在于当前课程会话。")
        if existing["role"] != "assistant":
            raise WorkspaceError(422, "invalid_input", "仅助手回答支持切换版本快照。")

        target_ver = conn.execute(
            "SELECT version_index, content_json, ui_state_json "
            "FROM message_versions "
            "WHERE message_id = ? AND conversation_id = ? AND version_index = ?",
            (msg_id, conv_id, payload.version_index),
        ).fetchone()
        if target_ver is None:
            raise WorkspaceError(404, "version_not_found", "目标回答版本不存在。")

        conn.execute(
            "UPDATE messages "
            "SET content_json = ?, ui_state_json = ?, active_version_index = ? "
            "WHERE id = ? AND conversation_id = ?",
            (
                target_ver["content_json"],
                target_ver["ui_state_json"],
                int(target_ver["version_index"]),
                msg_id,
                conv_id,
            ),
        )
        updated = conn.execute(
            "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
            "active_version_index, created_at, status "
            "FROM messages WHERE id = ? AND conversation_id = ?",
            (msg_id, conv_id),
        ).fetchone()
        versions_map = load_message_versions_map(conn, conv_id, [msg_id])
    return row_to_message(updated, versions=versions_map.get(msg_id))


class CleanupEmptyConversationsPayload(BaseModel):
    """Legacy browser payload retained for rolling upgrades."""

    model_config = ConfigDict(extra="forbid")

    exclude_ids: list[StrictStr] = []
    notebook_id: UUID | None = None
    candidates: dict[UUID, StrictStr] = Field(default_factory=dict, max_length=100)


class CleanupEmptyConversationsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deleted_count: int
    deleted_ids: list[str] = Field(default_factory=list)


@router.post(
    "/conversations/cleanup-empty",
    response_model=CleanupEmptyConversationsResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def cleanup_empty_conversations_route(
    request: Request,
    store: Annotated[WorkspaceStore, Depends(get_workspace)],
    payload: CleanupEmptyConversationsPayload | None = Body(default=None),
) -> CleanupEmptyConversationsResponse:
    # An old unload beacon contains no proof that a particular row was empty.
    deleted: list[str] = []
    if payload and payload.notebook_id and payload.candidates:
        nb = str(payload.notebook_id)
        service = getattr(request.app.state, "turn_service", None)
        with store.transaction(write=True) as conn:
            require_notebook(conn, nb)
            for candidate, stamp in payload.candidates.items():
                cid = str(candidate)
                if cid in payload.exclude_ids or (service and service.has_active_turn(nb, cid)):
                    continue
                result = conn.execute(
                    """DELETE FROM conversations
                       WHERE notebook_id=? AND id=? AND updated_at=? AND pinned=0 AND is_primary=0
                       AND parent_conversation_id IS NULL
                       AND NOT EXISTS (SELECT 1 FROM conversations WHERE parent_conversation_id=?)
                       AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=?)
                       AND NOT EXISTS (SELECT 1 FROM chat_attachments WHERE conversation_id=?)""",
                    (nb, cid, stamp, cid, cid, cid),
                )
                if result.rowcount:
                    deleted.append(cid)
    return CleanupEmptyConversationsResponse(deleted_count=len(deleted), deleted_ids=deleted)


@router.get("/notebooks/{notebook_id}/conversations/{conversation_id}/messages/{message_id}/question-images/{position}")
def get_conversation_question_image(
    notebook_id: UUID, conversation_id: UUID, message_id: UUID, position: int,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    with store.transaction(write=False) as conn:
        require_notebook(conn, str(notebook_id))
        row = conn.execute(
            """SELECT i.mime, i.content FROM conversation_question_images i
                JOIN messages m ON m.id = i.message_id
                JOIN conversations c ON c.id = m.conversation_id
                WHERE c.notebook_id = ? AND c.id = ? AND m.id = ? AND i.position = ?""",
            (str(notebook_id), str(conversation_id), str(message_id), position),
        ).fetchone()
    if row is None or row["mime"] not in {"image/png", "image/jpeg"}:
        raise WorkspaceError(404, "question_image_not_found", "未找到题目截图。")
    return Response(row["content"], media_type=row["mime"],
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
    response_model=list[HistoryMessageResponse],
)
def list_conversation_messages(
    notebook_id: UUID,
    conversation_id: UUID,
    limit: int | None = Query(default=None, ge=1, le=500),
    before_position: int | None = Query(default=None, ge=1),
    store: WorkspaceStore = Depends(get_workspace),
) -> list[HistoryMessageResponse]:
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        conv_row = conn.execute(
            "SELECT id FROM conversations WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
        if conv_row is None:
            raise WorkspaceError(404, "not_found", "会话不存在。")
        if limit is None and before_position is None:
            rows = conn.execute(
                "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
                "active_version_index, created_at, status "
                "FROM messages WHERE conversation_id = ? ORDER BY position ASC",
                (conv_id,),
            ).fetchall()
        elif limit is None:
            rows = conn.execute(
                "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
                "active_version_index, created_at, status "
                "FROM messages WHERE conversation_id = ? AND position < ? ORDER BY position ASC",
                (conv_id, before_position),
            ).fetchall()
        else:
            if before_position is not None:
                desc_rows = conn.execute(
                    "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
                    "active_version_index, created_at, status "
                    "FROM messages WHERE conversation_id = ? AND position < ? "
                    "ORDER BY position DESC LIMIT ?",
                    (conv_id, before_position, limit),
                ).fetchall()
            else:
                desc_rows = conn.execute(
                    "SELECT id, conversation_id, position, role, content_json, ui_state_json, "
                    "active_version_index, created_at, status "
                    "FROM messages WHERE conversation_id = ? ORDER BY position DESC LIMIT ?",
                    (conv_id, limit),
                ).fetchall()
            rows = list(reversed(desc_rows))
        msg_ids = [str(r["id"]) for r in rows]
        att_map = list_message_attachments_map(conn, nb_id, msg_ids)
        versions_map = load_message_versions_map(conn, conv_id, msg_ids)
    return [
        row_to_message(
            row,
            attachments=att_map.get(str(row["id"])),
            versions=versions_map.get(str(row["id"])),
        )
        for row in rows
    ]
