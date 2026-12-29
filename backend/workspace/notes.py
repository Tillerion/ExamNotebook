"""Notebook-scoped Markdown notes CRUD routes."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import sqlite3
import uuid
import zipfile
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from markdown_it import MarkdownIt
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    field_validator,
    model_validator,
)

from .common import (
    WorkspaceError,
    get_workspace,
    require_notebook,
    utc_now,
    verify_workspace_action,
)
from .db import WorkspaceStore
from .knowledge.chat_attachments import image_blob_intact
from .sources import source_file_transaction, sync_note_to_source

MAX_TITLE_LENGTH = 120
MAX_MARKDOWN_BYTES = 512 * 1024
MAX_CAPTURED_ASSET_BYTES = 8 * 1024 * 1024
_NOTE_ASSET_URL = re.compile(
    r"/api/v1/notebooks/([0-9a-f-]{36})/note-assets/([0-9a-f-]{36})/content", re.I,
)

router = APIRouter(tags=["notes"])


def _validate_title(value: str) -> str:
    if "\x00" in value:
        raise ValueError("笔记标题包含非法空字符。")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("笔记标题不能为空。")
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise ValueError(f"笔记标题长度不能超过 {MAX_TITLE_LENGTH} 个字符。")
    return cleaned


def _validate_markdown(value: str) -> str:
    if len(value.encode("utf-8")) > MAX_MARKDOWN_BYTES:
        raise ValueError("笔记正文 UTF-8 字节大小不能超过 512 KiB。")
    return value


class NoteResponse(BaseModel):
    """Serialized Markdown note resource."""

    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    title: str
    markdown: str
    created_at: str
    updated_at: str


class AttachmentRewrite(BaseModel):
    source: str = Field(serialization_alias="from")
    to: str


class NoteUpdateResponse(NoteResponse):
    attachment_rewrites: list[AttachmentRewrite] | None = None


SaveRequestId = Annotated[StrictStr, Field(
    pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
)]


class NoteCreate(BaseModel):
    """Payload for creating a note inside an active notebook."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: StrictStr
    markdown: StrictStr = ""
    request_id: SaveRequestId | None = None

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return _validate_title(value)

    @field_validator("markdown")
    @classmethod
    def check_markdown(cls, value: str) -> str:
        return _validate_markdown(value)


class NoteUpdate(BaseModel):
    """Partial update payload for editing a note's title or Markdown body."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: StrictStr | None = None
    markdown: StrictStr | None = None
    append_markdown: StrictStr | None = None
    request_id: SaveRequestId | None = None
    expected_updated_at: StrictStr | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_title(value)

    @field_validator("markdown", "append_markdown")
    @classmethod
    def check_markdown(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_markdown(value)

    @model_validator(mode="after")
    def check_non_empty_and_non_null(self) -> NoteUpdate:
        if not self.model_fields_set.intersection({"title", "markdown", "append_markdown"}):
            raise ValueError("至少需要提供一个要更新的字段。")
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不能为 null。")
        if self.request_id and self.append_markdown is None:
            if self.markdown is None or self.title is not None or not self.expected_updated_at:
                raise ValueError("带请求号的正文覆盖需要原笔记版本，且不能同时改标题。")
        if self.markdown is not None and self.append_markdown is not None:
            raise ValueError("覆盖和追加正文需要分别提交。")
        return self


def _row_to_note(row: sqlite3.Row) -> NoteResponse:
    return NoteResponse(
        id=row["id"],
        notebook_id=row["notebook_id"],
        title=row["title"],
        markdown=row["markdown"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.get("/notebooks/{notebook_id}/notes", response_model=list[NoteResponse])
def list_notes(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[NoteResponse]:
    nb_id = str(notebook_id)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        rows = conn.execute(
            "SELECT id, notebook_id, title, markdown, created_at, updated_at "
            "FROM notes WHERE notebook_id = ? ORDER BY updated_at DESC, id ASC",
            (nb_id,),
        ).fetchall()
    return [_row_to_note(row) for row in rows]


def _image_links(markdown: str, nb_id: str) -> dict[int, str]:
    """Only an actual local Markdown image (including reference style) needs a new owner."""
    if "/note-assets/" not in markdown.lower():
        return {}
    # Markdown tokens have no character offsets. Tag each URL in a parse-only copy
    # so examples, code fences and plain text containing the same URL stay verbatim.
    locations: dict[str, re.Match[str]] = {}

    def mark(match: re.Match[str]) -> str:
        marker = f"{match[0]}?position={match.start()}"
        locations[marker] = match
        return marker

    tagged = _NOTE_ASSET_URL.sub(mark, markdown)
    links: dict[int, str] = {}
    for block in MarkdownIt("commonmark", {"html": False}).parse(tagged):
        for token in block.children or ():
            if token.type != "image":
                continue
            match = locations.get(str(token.attrGet("src")))
            if not match:
                continue
            if match[1].lower() != nb_id:
                raise WorkspaceError(409, "note_attachment_missing", "图片不属于本课程，未保存笔记。请核对草稿中的图片。")
            links[match.start()] = match[2].lower()
    return links


def _own_images(
    conn: sqlite3.Connection, nb_id: str, note_id: str, markdown: str, links: dict[int, str],
    now: str | None = None,
) -> tuple[str, int]:
    """Validate each image once. Replays (no timestamp) must already own every image."""
    copies: dict[str, str] = {}
    for old_id in dict.fromkeys(links.values()):
        asset = conn.execute(
            "SELECT a.* FROM note_assets a JOIN notes n ON n.id=a.note_id AND n.notebook_id=a.notebook_id "
            "WHERE a.id=? AND a.notebook_id=?", (old_id, nb_id),
        ).fetchone()
        if asset is None or not image_blob_intact(asset) or (now is None and asset["note_id"] != note_id):
            raise WorkspaceError(
                409, "note_attachment_missing", "部分图片已不可用，未保存笔记。请恢复图片或移除失效的图片链接后重试。",
            )
        if asset["note_id"] == note_id:
            continue
        new_id = copies[old_id] = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO note_assets "
            "(id, notebook_id, note_id, filename, mime, byte_size, width, height, sha256, content_blob, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id, nb_id, note_id, asset["filename"], asset["mime"], asset["byte_size"],
             asset["width"], asset["height"], asset["sha256"], asset["content_blob"], now),
        )
    if not copies:
        return markdown, 0

    def replace(match: re.Match[str]) -> str:
        new_id = copies.get(links.get(match.start(), ""))
        return f"/api/v1/notebooks/{nb_id}/note-assets/{new_id}/content" if new_id else match[0]

    return _NOTE_ASSET_URL.sub(replace, markdown), len(copies)


@router.post(
    "/notebooks/{notebook_id}/notes",
    response_model=NoteResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
def create_note(
    notebook_id: UUID,
    payload: NoteCreate,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> NoteResponse:
    nb_id = str(notebook_id)
    # A lost create response can be retried without duplicating the note or its source.
    note_id = str(uuid.uuid5(notebook_id, payload.request_id) if payload.request_id else uuid.uuid4())
    links = _image_links(payload.markdown, nb_id)
    # The client retries the original URLs, even after the source note has been deleted.
    key = _save_key(nb_id, "create_with_images", payload) if links else None
    index_service = getattr(request.app.state, "index_service", None)
    with source_file_transaction(store) as write_session:
        conn, _ = write_session
        now = utc_now()
        require_notebook(conn, nb_id)
        if replay := _replay_save(conn, key):
            if replay.note.updated_at != replay.note.created_at:
                raise WorkspaceError(409, "note_create_conflict", "已创建的笔记有新改动，请先查看最新内容。")
            return replay.note
        if payload.request_id:
            previous = conn.execute(
                "SELECT id, notebook_id, title, markdown, created_at, updated_at "
                "FROM notes WHERE id = ? AND notebook_id = ?", (note_id, nb_id),
            ).fetchone()
            if previous is not None:
                if previous["title"] != payload.title or previous["markdown"] != payload.markdown:
                    raise WorkspaceError(409, "note_create_conflict", "已创建的笔记有新改动，请先查看最新内容。")
                return _row_to_note(previous)
        conn.execute(
            "INSERT INTO notes (id, notebook_id, title, markdown, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (note_id, nb_id, payload.title, payload.markdown, now, now),
        )
        markdown, copied = _own_images(conn, nb_id, note_id, payload.markdown, links, now)
        if copied:
            conn.execute("UPDATE notes SET markdown=? WHERE id=?", (markdown, note_id))
        row = conn.execute(
            "SELECT id, notebook_id, title, markdown, created_at, updated_at "
            "FROM notes WHERE id = ? AND notebook_id = ?",
            (note_id, nb_id),
        ).fetchone()
        sync_note_to_source(
            store, notebook_id=nb_id, note_id=note_id, index_service=index_service, write_session=write_session,
        )
        _record_save(conn, key, note_id, copied)
    if index_service is not None and hasattr(index_service, "notify"):
        index_service.notify()
    return _row_to_note(row)


@router.get("/notebooks/{notebook_id}/notes/{note_id}", response_model=NoteResponse)
def get_note(
    notebook_id: UUID,
    note_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> NoteResponse:
    nb_id = str(notebook_id)
    target_id = str(note_id)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        row = conn.execute(
            "SELECT id, notebook_id, title, markdown, created_at, updated_at "
            "FROM notes WHERE id = ? AND notebook_id = ?",
            (target_id, nb_id),
        ).fetchone()
    if row is None:
        raise WorkspaceError(404, "not_found", "笔记不存在。")
    return _row_to_note(row)


@router.patch(
    "/notebooks/{notebook_id}/notes/{note_id}",
    response_model=NoteUpdateResponse,
    response_model_exclude_none=True,
    dependencies=[Depends(verify_workspace_action)],
)
def update_note(
    notebook_id: UUID,
    note_id: UUID,
    payload: NoteUpdate,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> NoteUpdateResponse:
    saved = _update_note(notebook_id, note_id, payload, request, store)
    result = NoteUpdateResponse(**saved.model_dump())
    if payload.markdown is not None and payload.markdown != saved.markdown:
        # Only fixed-width image IDs change. Rebuild the same response on
        # version-checked retries without looking up a possibly deleted donor.
        links = _image_links(payload.markdown, saved.notebook_id)
        rewrites: dict[str, str] = {}

        def verified_link(match: re.Match[str]) -> str:
            actual = saved.markdown[match.start():match.end()]
            if match.start() not in links or actual == match[0]:
                return match[0]
            target = _NOTE_ASSET_URL.fullmatch(actual)
            if not target or target[1] != saved.notebook_id:
                return match[0]
            return rewrites.setdefault(match[0], actual)

        if _NOTE_ASSET_URL.sub(verified_link, payload.markdown) != saved.markdown:
            raise WorkspaceError(409, "note_request_conflict", "笔记内容与保存请求不符，请核对。")
        result.attachment_rewrites = [AttachmentRewrite(source=k, to=v) for k, v in rewrites.items()]
    return result


def _update_note(
    notebook_id: UUID, note_id: UUID, payload: NoteUpdate, request: Request, store: WorkspaceStore,
) -> NoteResponse:
    nb_id = str(notebook_id)
    target_id = str(note_id)
    index_service = getattr(request.app.state, "index_service", None)
    replace_body = payload.request_id is not None and payload.markdown is not None
    key = None if replace_body else _save_key(nb_id, "append:" + target_id, payload)
    with source_file_transaction(store) as write_session:
        conn, _ = write_session
        now = utc_now()
        require_notebook(conn, nb_id)
        if replay := _replay_save(conn, key):
            return replay.note
        existing = conn.execute(
            "SELECT markdown, updated_at FROM notes WHERE id = ? AND notebook_id = ?",
            (target_id, nb_id),
        ).fetchone()
        if existing is None:
            raise WorkspaceError(404, "not_found", "笔记不存在。")

        if replace_body:
            # Include the committed version in the receipt. A later edit must
            # never be returned as the new base of an older offline draft.
            operation = f"replace:{target_id}:"
            current_key = _save_key(nb_id, operation + existing["updated_at"], payload)
            if replay := _replay_save(conn, current_key, check_revision=True):
                return replay.note
            key = _save_key(nb_id, operation + now, payload)

        if payload.expected_updated_at is not None and payload.expected_updated_at != existing["updated_at"]:
            raise WorkspaceError(
                409, "note_conflict",
                "笔记已有更新，本次未覆盖原文。请将当前草稿另存为新笔记后再核对。",
            )

        assignments: list[str] = []
        params: list[object] = []
        if "title" in payload.model_fields_set:
            assignments.append("title = ?")
            params.append(payload.title)
        markdown = payload.markdown
        copied = 0
        if payload.append_markdown is not None:
            saved_markdown = str(existing["markdown"])
            separator = "\n\n---\n\n" if saved_markdown.strip() else ""
            try:
                markdown = _validate_markdown(saved_markdown + separator + payload.append_markdown)
            except ValueError as error:
                raise WorkspaceError(422, "note_too_large", str(error)) from error
        if markdown is not None:
            markdown, copied = _own_images(conn, nb_id, target_id, markdown, _image_links(markdown, nb_id), now)
            assignments.append("markdown = ?")
            params.append(markdown)
        assignments.append("updated_at = ?")
        params.append(now)
        params.extend((target_id, nb_id))

        conn.execute(
            f"UPDATE notes SET {', '.join(assignments)} WHERE id = ? AND notebook_id = ?",
            params,
        )
        updated = conn.execute(
            "SELECT id, notebook_id, title, markdown, created_at, updated_at "
            "FROM notes WHERE id = ? AND notebook_id = ?",
            (target_id, nb_id),
        ).fetchone()
        sync_note_to_source(
            store, notebook_id=nb_id, note_id=target_id, index_service=index_service, write_session=write_session,
        )
        _record_save(conn, key, target_id, copied)
    if index_service is not None and hasattr(index_service, "notify"):
        index_service.notify()
    return _row_to_note(updated)


SHORT_DOC_EMBED_MAX_CHARS = 1500
LONG_DOC_SNIPPET_CHARS = 300

_EXT_TO_FENCE_LANG: dict[str, str] = {
    ".py": "python",
    ".sql": "sql",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".json": "json",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".csv": "csv",
    ".tsv": "tsv",
    ".sh": "bash",
    ".ps1": "powershell",
    ".yaml": "yaml",
    ".yml": "yaml",
}


def _safe_md_alt(filename: str) -> str:
    return re.sub(r"[\[\]\r\n()]+", " ", filename or "图片").strip() or "图片"


def _format_citation_locator_label(locator: Any) -> str:
    if not isinstance(locator, dict):
        return ""
    kind = str(locator.get("kind") or "")
    if kind == "pdf" and locator.get("page"):
        return f"P{locator['page']}"
    if kind == "sheet" and locator.get("sheet"):
        return str(locator["sheet"])
    if kind == "markdown" and locator.get("start_line"):
        return f"L{locator['start_line']}"
    return ""


class SaveChatTurnToNoteCitation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_id: str | None = None
    filename: str = ""
    locator: dict[str, Any] | None = None


class SaveChatTurnToNoteRequest(BaseModel):
    """Save a chat Q+A turn into a new or existing note with independent images & smart file handling."""

    model_config = ConfigDict(extra="forbid")

    request_id: SaveRequestId | None = None
    mode: Literal["create", "append"] = "create"
    title: StrictStr | None = None
    target_note_id: UUID | None = None
    web_message_id: UUID | None = None
    answer_markdown: StrictStr
    user_question: StrictStr | None = None
    include_question: StrictBool = True
    include_images: StrictBool = True
    archive_long_docs: StrictBool = False
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=12)
    citations: list[SaveChatTurnToNoteCitation] = Field(default_factory=list, max_length=30)

    @field_validator("title")
    @classmethod
    def check_opt_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_title(value)

    @field_validator("answer_markdown")
    @classmethod
    def check_answer_markdown(cls, value: str) -> str:
        return _validate_markdown(value)


class SaveChatTurnToNoteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: NoteResponse
    copied_images: int = 0
    archived_sources: int = 0


def _check_note_attachments(ids: list[str], rows: list[sqlite3.Row], include_images: bool) -> None:
    if len(rows) != len(set(ids)) or (
        include_images and any(row["kind"] == "image" and not image_blob_intact(row) for row in rows)
    ):
        raise WorkspaceError(
            409, "note_attachment_missing",
            "部分附件已不可用，未写入笔记。请刷新对话并核对附件后再保存。",
        )


def _web_references(conn: sqlite3.Connection, notebook_id: str, message_id: UUID | None) -> str:
    if not message_id:
        return ""
    from .conversations import parse_message_content

    row = conn.execute(
        "SELECT m.content_json FROM messages m JOIN conversations c ON c.id=m.conversation_id "
        "WHERE m.id=? AND c.notebook_id=? AND m.role='assistant' AND m.status='complete'",
        (str(message_id), notebook_id),
    ).fetchone()
    if not row:
        raise WorkspaceError(404, "not_found", "本课程不存在该网页引用消息。")
    answer = parse_message_content(row[0], role="assistant")
    refs = getattr(answer, "web_citations", [])
    if not refs:
        return ""
    return "**网页参考（外部来源）**\n\n" + "\n".join(
        f"- [{ref.citation_id} · {ref.domain}](<{ref.url}>)" for ref in refs
    )


def _save_key(
    nb_id: str, operation: str, payload: NoteCreate | NoteUpdate | SaveChatTurnToNoteRequest | SaveChatTurnsToNoteRequest,
) -> tuple[str, str, str] | None:
    if not payload.request_id:
        return None
    data = payload.model_dump(mode="json")
    # Preserve receipt hashes issued before web references existed.
    for item in data.get("turns", [data]):
        if item.get("web_message_id") is None:
            item.pop("web_message_id", None)
    serialized = json.dumps([operation, data], sort_keys=True, ensure_ascii=False)
    return nb_id, payload.request_id, hashlib.sha256(serialized.encode()).hexdigest()


def _replay_save(
    conn: sqlite3.Connection, key: tuple[str, str, str] | None, *, check_revision: bool = False,
) -> SaveChatTurnToNoteResponse | None:
    if key is None:
        return None
    row = conn.execute(
        "SELECT r.payload_hash, r.copied_images, r.archived_sources, "
        "n.id, n.notebook_id, n.title, n.markdown, n.created_at, n.updated_at "
        "FROM note_save_receipts r LEFT JOIN notes n ON n.id=r.note_id AND n.notebook_id=r.notebook_id "
        "WHERE r.notebook_id=? AND r.request_id=?", key[:2],
    ).fetchone()
    if row is None:
        return None
    if row["payload_hash"] != key[2]:
        if check_revision:
            raise WorkspaceError(409, "note_request_conflict", "笔记版本或请求内容已变化，本次未覆盖，请核对。")
        raise WorkspaceError(409, "note_request_conflict", "此保存请求已用于其他内容，请核对笔记。")
    if row["id"] is None:
        raise WorkspaceError(410, "saved_note_deleted", "先前保存的笔记已删除，未重新写入。")
    _own_images(conn, key[0], row["id"], row["markdown"], _image_links(row["markdown"], key[0]))
    return SaveChatTurnToNoteResponse(
        note=_row_to_note(row), copied_images=row["copied_images"], archived_sources=row["archived_sources"],
    )


def _record_save(conn: sqlite3.Connection, key: tuple[str, str, str] | None, note_id: str,
                 copied_images: int = 0, archived_sources: int = 0) -> None:
    if key is not None:
        conn.execute(
            "INSERT INTO note_save_receipts "
            "(notebook_id, request_id, payload_hash, note_id, copied_images, archived_sources) "
            "VALUES (?, ?, ?, ?, ?, ?)", (*key, note_id, copied_images, archived_sources),
        )


@router.post(
    "/notebooks/{notebook_id}/notes/from-chat-turn",
    response_model=SaveChatTurnToNoteResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
async def save_chat_turn_to_note(
    notebook_id: UUID,
    payload: SaveChatTurnToNoteRequest,
    request: Request,
    response: Response,
    store: WorkspaceStore = Depends(get_workspace),
) -> SaveChatTurnToNoteResponse:
    from .knowledge.chat_attachments import LIVE_SOURCE_COLUMN, save_chat_attachment_to_sources

    nb_id = str(notebook_id)
    key = _save_key(nb_id, "save_chat_turn_to_note", payload)
    if payload.mode == "append" and payload.target_note_id is None:
        raise WorkspaceError(422, "invalid_input", "追加模式必须指定目标笔记。")

    att_id_strs = [str(aid) for aid in payload.attachment_ids]
    att_rows: list[dict[str, Any]] = []
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        if replay := _replay_save(conn, key):
            return replay
        if payload.mode == "append":
            exists = conn.execute(
                "SELECT id FROM notes WHERE id = ? AND notebook_id = ?",
                (str(payload.target_note_id), nb_id),
            ).fetchone()
            if exists is None:
                raise WorkspaceError(404, "not_found", "目标笔记不存在。")
        web_refs = _web_references(conn, nb_id, payload.web_message_id)
        if att_id_strs:
            placeholders = ",".join("?" for _ in att_id_strs)
            rows = conn.execute(
                f"SELECT id, kind, filename, mime, byte_size, width, height, "
                f"extracted_text, content_blob, sha256, {LIVE_SOURCE_COLUMN} "
                f"FROM chat_attachments WHERE notebook_id = ? AND id IN ({placeholders}) "
                f"ORDER BY created_at ASC",
                (nb_id, *att_id_strs),
            ).fetchall()
            _check_note_attachments(att_id_strs, rows, payload.include_images)
            att_rows = [dict(r) for r in rows]

    # Archive long temporary documents first (outside the note write transaction) if requested.
    archived_map: dict[str, str] = {}
    archived_sources = 0
    for row in att_rows:
        if str(row["kind"]) != "document":
            continue
        text = str(row["extracted_text"] or "")
        is_long = len(text) > SHORT_DOC_EMBED_MAX_CHARS or not text.strip()
        if row["saved_source_id"]:
            archived_map[str(row["id"])] = str(row["saved_source_id"])
        elif is_long and payload.archive_long_docs:
            res = await save_chat_attachment_to_sources(
                store,
                request=request,
                response=response,
                notebook_id=nb_id,
                attachment_id=str(row["id"]),
            )
            archived_map[str(row["id"])] = str(res["source_id"])
            if not res.get("already_saved"):
                archived_sources += 1

    note_id = str(payload.target_note_id) if payload.mode == "append" else str(uuid.uuid4())
    now = utc_now()

    image_inserts: list[tuple[Any, ...]] = []
    image_md_lines: list[str] = []
    doc_md_blocks: list[str] = []

    for row in att_rows:
        kind = str(row["kind"])
        fname = str(row["filename"] or "附件")
        if kind == "image" and payload.include_images and row.get("content_blob"):
            blob = bytes(row["content_blob"])
            asset_id = str(uuid.uuid4())
            mime = str(row["mime"] or "image/png")
            sha = hashlib.sha256(blob).hexdigest()
            image_inserts.append(
                (
                    asset_id,
                    nb_id,
                    note_id,
                    fname,
                    mime,
                    len(blob),
                    row.get("width"),
                    row.get("height"),
                    sha,
                    blob,
                    now,
                )
            )
            image_md_lines.append(
                f"![{_safe_md_alt(fname)}](/api/v1/notebooks/{nb_id}/note-assets/{asset_id}/content)"
            )
        elif kind == "document":
            text = str(row["extracted_text"] or "").strip()
            att_id = str(row["id"])
            if text and len(text) <= SHORT_DOC_EMBED_MAX_CHARS:
                ext = Path(fname).suffix.lower()
                lang = _EXT_TO_FENCE_LANG.get(ext, "")
                if lang:
                    doc_md_blocks.append(f"**附件：{fname}**\n\n```{lang}\n{text}\n```")
                else:
                    quoted = "\n".join(f"> {line}" for line in text.splitlines())
                    doc_md_blocks.append(f"**附件：{fname}**\n\n{quoted}")
            else:
                char_label = f"约 {len(text)} 字" if text else "原文件"
                linked_source_id = archived_map.get(att_id)
                header = (
                    f"> 📎 附件资料：[{_safe_md_alt(fname)}](sn-source://{linked_source_id})（已归档至补充资料，{char_label}）"
                    if linked_source_id
                    else f"> 📎 临时附件：{fname}（{char_label}）"
                )
                if text:
                    snippet = re.sub(r"\s+", " ", text)[:LONG_DOC_SNIPPET_CHARS].strip()
                    suffix = "…" if len(text) > LONG_DOC_SNIPPET_CHARS else ""
                    doc_md_blocks.append(f"{header}\n>\n> 摘要：{snippet}{suffix}")
                else:
                    doc_md_blocks.append(header)

    sections: list[str] = []
    q_clean = (payload.user_question or "").strip()
    if payload.include_question and q_clean:
        if "\n" not in q_clean and len(q_clean) <= 90:
            sections.append(f"## 问：{q_clean}")
        else:
            sections.append(f"## 问：\n\n{q_clean}")

    if image_md_lines:
        sections.append("\n\n".join(image_md_lines))
    if doc_md_blocks:
        sections.append("\n\n".join(doc_md_blocks))

    ans_clean = payload.answer_markdown.strip()
    if payload.include_question and q_clean:
        sections.append(f"### 解答与笔记\n\n{ans_clean}")
    else:
        sections.append(ans_clean)

    # Append deduplicated clickable course source references if present
    seen_sources: set[str] = set()
    ref_links: list[str] = []
    for cit in payload.citations:
        sid = (cit.source_id or "").strip()
        fname = (cit.filename or "").strip()
        if not fname:
            continue
        loc = _format_citation_locator_label(cit.locator)
        dedupe_key = f"{sid or fname}::{loc}"
        if dedupe_key in seen_sources:
            continue
        seen_sources.add(dedupe_key)
        label = f"{_safe_md_alt(fname)} · {loc}" if loc else _safe_md_alt(fname)
        if sid:
            ref_links.append(f"[{label}](sn-source://{sid})")
        else:
            ref_links.append(label)
    if ref_links:
        sections.append("**参考课程资料**：" + " · ".join(ref_links))

    sections.append(web_refs)
    composed_markdown = "\n\n".join(part for part in sections if part.strip())
    try:
        _validate_markdown(composed_markdown)
    except ValueError as err:
        raise WorkspaceError(422, "note_too_large", str(err)) from err

    index_service = getattr(request.app.state, "index_service", None)
    with source_file_transaction(store) as write_session:
        conn, _ = write_session
        require_notebook(conn, nb_id)
        # A concurrent save may have committed during attachment preparation.
        if replay := _replay_save(conn, key):
            return replay
        if payload.mode == "create":
            clean_title = payload.title or (q_clean[:36] if q_clean else "课程问答笔记")
            clean_title = _validate_title(clean_title)
            conn.execute(
                "INSERT INTO notes (id, notebook_id, title, markdown, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (note_id, nb_id, clean_title, composed_markdown, now, now),
            )
        else:
            existing = conn.execute(
                "SELECT markdown FROM notes WHERE id = ? AND notebook_id = ?",
                (note_id, nb_id),
            ).fetchone()
            if existing is None:
                raise WorkspaceError(404, "not_found", "目标笔记不存在。")
            saved_md = str(existing["markdown"])
            sep = "\n\n---\n\n" if saved_md.strip() else ""
            try:
                final_md = _validate_markdown(saved_md + sep + composed_markdown)
            except ValueError as err:
                raise WorkspaceError(422, "note_too_large", str(err)) from err
            conn.execute(
                "UPDATE notes SET markdown = ?, updated_at = ? WHERE id = ? AND notebook_id = ?",
                (final_md, now, note_id, nb_id),
            )

        for ins in image_inserts:
            conn.execute(
                "INSERT INTO note_assets "
                "(id, notebook_id, note_id, filename, mime, byte_size, width, height, sha256, content_blob, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ins,
            )

        row = conn.execute(
            "SELECT id, notebook_id, title, markdown, created_at, updated_at "
            "FROM notes WHERE id = ? AND notebook_id = ?",
            (note_id, nb_id),
        ).fetchone()
        sync_note_to_source(
            store,
            notebook_id=nb_id,
            note_id=note_id,
            index_service=index_service,
            write_session=write_session,
        )
        _record_save(conn, key, note_id, len(image_inserts), archived_sources)

    if index_service is not None and hasattr(index_service, "notify"):
        index_service.notify()

    return SaveChatTurnToNoteResponse(
        note=_row_to_note(row),
        copied_images=len(image_inserts),
        archived_sources=archived_sources,
    )


@router.get("/notebooks/{notebook_id}/note-assets/{asset_id}/content")
def get_note_asset_content(
    notebook_id: UUID,
    asset_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    nb_id = str(notebook_id)
    aid = str(asset_id)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        row = conn.execute(
            "SELECT content_blob, mime FROM note_assets WHERE id = ? AND notebook_id = ?",
            (aid, nb_id),
        ).fetchone()
    if row is None or not row["content_blob"]:
        raise WorkspaceError(404, "not_found", "笔记图片不存在。")
    mime = str(row["mime"] or "image/png")
    if not mime.startswith("image/"):
        mime = "image/png"
    return Response(
        content=bytes(row["content_blob"]),
        media_type=mime,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _safe_export_segment(value: str, fallback: str, max_len: int = 48) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", (value or "").strip()).strip(" .")
    cleaned = re.sub(r"\s+", "-", cleaned)[:max_len].rstrip(" .-_")
    if not cleaned or re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", cleaned):
        return fallback
    return cleaned


def _yaml_quote(value: str) -> str:
    escaped = (value or "").replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    return f'"{escaped}"'


def _ext_from_mime_or_name(mime: str, filename: str, default_ext: str = ".png") -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".html"}:
        return ".jpg" if ext == ".jpeg" else ext
    m = (mime or "").lower()
    if "jpeg" in m or "jpg" in m:
        return ".jpg"
    if "webp" in m:
        return ".webp"
    if "svg" in m:
        return ".svg"
    if "html" in m:
        return ".html"
    if "png" in m:
        return ".png"
    return default_ext


def _decode_base64_asset(data_b64: str, max_bytes: int = MAX_CAPTURED_ASSET_BYTES) -> bytes:
    raw = (data_b64 or "").strip()
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        decoded = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise WorkspaceError(422, "invalid_input", "附件 Base64 数据格式无效。") from exc
    from ..cloud.policy import check_file
    check_file(len(decoded))
    if not decoded or len(decoded) > max_bytes:
        raise WorkspaceError(413, "payload_too_large", "单个导出媒体附件超过大小限制（8 MiB）。")
    return decoded


class ClientCapturedImage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    placeholder: StrictStr = Field(min_length=1, max_length=120)
    filename: StrictStr = Field(min_length=1, max_length=120)
    mime: Literal["image/png", "image/jpeg", "image/webp"] = "image/png"
    data_base64: StrictStr = Field(min_length=1)


class SaveChatTurnEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    web_message_id: UUID | None = None
    answer_markdown: StrictStr
    user_question: StrictStr | None = None
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=12)
    citations: list[SaveChatTurnToNoteCitation] = Field(default_factory=list, max_length=30)
    client_images: list[ClientCapturedImage] = Field(default_factory=list, max_length=12)


class SaveChatTurnsToNoteRequest(BaseModel):
    """Save one or multiple chat Q+A turns into a new or existing note."""

    model_config = ConfigDict(extra="forbid")

    request_id: SaveRequestId | None = None
    mode: Literal["create", "append"] = "create"
    title: StrictStr | None = None
    target_note_id: UUID | None = None
    include_question: StrictBool = True
    include_images: StrictBool = True
    archive_long_docs: StrictBool = False
    include_toc: StrictBool = True
    turns: list[SaveChatTurnEntry] = Field(min_length=1, max_length=100)

    @field_validator("title")
    @classmethod
    def check_opt_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_title(value)


@router.post(
    "/notebooks/{notebook_id}/notes/from-chat-turns",
    response_model=SaveChatTurnToNoteResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
async def save_chat_turns_to_note(
    notebook_id: UUID,
    payload: SaveChatTurnsToNoteRequest,
    request: Request,
    response: Response,
    store: WorkspaceStore = Depends(get_workspace),
) -> SaveChatTurnToNoteResponse:
    from .knowledge.chat_attachments import LIVE_SOURCE_COLUMN, save_chat_attachment_to_sources

    nb_id = str(notebook_id)
    key = _save_key(nb_id, "save_chat_turns_to_note", payload)
    if payload.mode == "append" and payload.target_note_id is None:
        raise WorkspaceError(422, "invalid_input", "追加模式必须指定目标笔记。")

    all_att_ids: list[str] = []
    seen_att_ids: set[str] = set()
    for turn in payload.turns:
        for aid in turn.attachment_ids:
            s = str(aid)
            if s not in seen_att_ids:
                seen_att_ids.add(s)
                all_att_ids.append(s)

    att_by_id: dict[str, dict[str, Any]] = {}
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        if replay := _replay_save(conn, key):
            return replay
        if payload.mode == "append":
            exists = conn.execute(
                "SELECT id FROM notes WHERE id = ? AND notebook_id = ?",
                (str(payload.target_note_id), nb_id),
            ).fetchone()
            if exists is None:
                raise WorkspaceError(404, "not_found", "目标笔记不存在。")
        web_refs = [_web_references(conn, nb_id, t.web_message_id) for t in payload.turns]
        if all_att_ids:
            placeholders = ",".join("?" for _ in all_att_ids)
            rows = conn.execute(
                f"SELECT id, kind, filename, mime, byte_size, width, height, "
                f"extracted_text, content_blob, sha256, {LIVE_SOURCE_COLUMN} "
                f"FROM chat_attachments WHERE notebook_id = ? AND id IN ({placeholders}) "
                f"ORDER BY created_at ASC",
                (nb_id, *all_att_ids),
            ).fetchall()
            _check_note_attachments(all_att_ids, rows, payload.include_images)
            for r in rows:
                att_by_id[str(r["id"])] = dict(r)

    archived_map: dict[str, str] = {}
    archived_sources = 0
    for att_id in all_att_ids:
        row = att_by_id.get(att_id)
        if not row or str(row["kind"]) != "document":
            continue
        text = str(row["extracted_text"] or "")
        is_long = len(text) > SHORT_DOC_EMBED_MAX_CHARS or not text.strip()
        if row.get("saved_source_id"):
            archived_map[att_id] = str(row["saved_source_id"])
        elif is_long and payload.archive_long_docs:
            res = await save_chat_attachment_to_sources(
                store,
                request=request,
                response=response,
                notebook_id=nb_id,
                attachment_id=att_id,
            )
            archived_map[att_id] = str(res["source_id"])
            if not res.get("already_saved"):
                archived_sources += 1

    note_id = str(payload.target_note_id) if payload.mode == "append" else str(uuid.uuid4())
    now = utc_now()
    multi = len(payload.turns) > 1

    image_inserts: list[tuple[Any, ...]] = []
    turn_blocks: list[str] = []
    toc_lines: list[str] = []
    seen_sources: set[str] = set()
    ref_links: list[str] = []

    for idx, turn in enumerate(payload.turns, start=1):
        sections: list[str] = []
        q_clean = (turn.user_question or "").strip()
        q_short = re.sub(r"\s+", " ", q_clean)[:56].strip()
        if multi:
            toc_label = q_short if q_short else f"对话第 {idx} 轮"
            toc_lines.append(f"- 第 {idx} 轮：{toc_label}")

        if payload.include_question and q_clean:
            if multi:
                if "\n" not in q_clean and len(q_clean) <= 80:
                    sections.append(f"## 第 {idx} 轮 · 问：{q_clean}")
                else:
                    sections.append(f"## 第 {idx} 轮 · 提问\n\n{q_clean}")
            else:
                if "\n" not in q_clean and len(q_clean) <= 90:
                    sections.append(f"## 问：{q_clean}")
                else:
                    sections.append(f"## 问：\n\n{q_clean}")
        elif multi:
            sections.append(f"## 第 {idx} 轮")

        image_md_lines: list[str] = []
        doc_md_blocks: list[str] = []
        for aid_u in turn.attachment_ids:
            row = att_by_id.get(str(aid_u))
            if not row:
                continue
            kind = str(row["kind"])
            fname = str(row["filename"] or "附件")
            if kind == "image" and payload.include_images and row.get("content_blob"):
                blob = bytes(row["content_blob"])
                asset_id = str(uuid.uuid4())
                mime = str(row["mime"] or "image/png")
                sha = hashlib.sha256(blob).hexdigest()
                image_inserts.append(
                    (
                        asset_id,
                        nb_id,
                        note_id,
                        fname,
                        mime,
                        len(blob),
                        row.get("width"),
                        row.get("height"),
                        sha,
                        blob,
                        now,
                    )
                )
                image_md_lines.append(
                    f"![{_safe_md_alt(fname)}](/api/v1/notebooks/{nb_id}/note-assets/{asset_id}/content)"
                )
            elif kind == "document":
                text = str(row["extracted_text"] or "").strip()
                att_id = str(row["id"])
                if text and len(text) <= SHORT_DOC_EMBED_MAX_CHARS:
                    ext = Path(fname).suffix.lower()
                    lang = _EXT_TO_FENCE_LANG.get(ext, "")
                    if lang:
                        doc_md_blocks.append(f"**附件：{fname}**\n\n```{lang}\n{text}\n```")
                    else:
                        quoted = "\n".join(f"> {line}" for line in text.splitlines())
                        doc_md_blocks.append(f"**附件：{fname}**\n\n{quoted}")
                else:
                    char_label = f"约 {len(text)} 字" if text else "原文件"
                    linked_source_id = archived_map.get(att_id)
                    header = (
                        f"> 📎 附件资料：[{_safe_md_alt(fname)}](sn-source://{linked_source_id})（已归档至补充资料，{char_label}）"
                        if linked_source_id
                        else f"> 📎 临时附件：{fname}（{char_label}）"
                    )
                    if text:
                        snippet = re.sub(r"\s+", " ", text)[:LONG_DOC_SNIPPET_CHARS].strip()
                        suffix = "…" if len(text) > LONG_DOC_SNIPPET_CHARS else ""
                        doc_md_blocks.append(f"{header}\n>\n> 摘要：{snippet}{suffix}")
                    else:
                        doc_md_blocks.append(header)

        if image_md_lines:
            sections.append("\n\n".join(image_md_lines))
        if doc_md_blocks:
            sections.append("\n\n".join(doc_md_blocks))

        ans_clean = turn.answer_markdown.strip()
        if payload.include_images and turn.client_images:
            for cimg in turn.client_images:
                blob = _decode_base64_asset(cimg.data_base64)
                asset_id = str(uuid.uuid4())
                sha = hashlib.sha256(blob).hexdigest()
                image_inserts.append(
                    (
                        asset_id,
                        nb_id,
                        note_id,
                        cimg.filename,
                        cimg.mime,
                        len(blob),
                        None,
                        None,
                        sha,
                        blob,
                        now,
                    )
                )
                asset_url = f"/api/v1/notebooks/{nb_id}/note-assets/{asset_id}/content"
                if cimg.placeholder in ans_clean:
                    ans_clean = ans_clean.replace(cimg.placeholder, asset_url)
                else:
                    ans_clean += f"\n\n![{_safe_md_alt(cimg.filename)}]({asset_url})"

        if payload.include_question and q_clean:
            sections.append(f"### 解答与笔记\n\n{ans_clean}")
        else:
            sections.append(ans_clean)

        sections.append(web_refs[idx - 1])
        turn_blocks.append("\n\n".join(part for part in sections if part.strip()))

        for cit in turn.citations:
            sid = (cit.source_id or "").strip()
            fname = (cit.filename or "").strip()
            if not fname:
                continue
            loc = _format_citation_locator_label(cit.locator)
            dedupe_key = f"{sid or fname}::{loc}"
            if dedupe_key in seen_sources:
                continue
            seen_sources.add(dedupe_key)
            label = f"{_safe_md_alt(fname)} · {loc}" if loc else _safe_md_alt(fname)
            if sid:
                ref_links.append(f"[{label}](sn-source://{sid})")
            else:
                ref_links.append(label)

    composed_parts: list[str] = []
    if multi and payload.include_toc and toc_lines:
        composed_parts.append("## 问答目录\n\n" + "\n".join(toc_lines))
    composed_parts.append("\n\n---\n\n".join(turn_blocks))
    if ref_links:
        composed_parts.append("**参考课程资料**：" + " · ".join(ref_links))

    composed_markdown = "\n\n".join(p for p in composed_parts if p.strip())
    try:
        _validate_markdown(composed_markdown)
    except ValueError as err:
        raise WorkspaceError(422, "note_too_large", str(err)) from err

    first_q = (payload.turns[0].user_question or "").strip()
    default_title = (
        f"{first_q[:28]} 等 {len(payload.turns)} 轮笔记"
        if multi and first_q
        else (first_q[:36] if first_q else f"课程问答笔记（{len(payload.turns)} 轮）")
    )

    index_service = getattr(request.app.state, "index_service", None)
    with source_file_transaction(store) as write_session:
        conn, _ = write_session
        require_notebook(conn, nb_id)
        # A concurrent save may have committed during attachment preparation.
        if replay := _replay_save(conn, key):
            return replay
        if payload.mode == "create":
            clean_title = _validate_title(payload.title or default_title)
            conn.execute(
                "INSERT INTO notes (id, notebook_id, title, markdown, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (note_id, nb_id, clean_title, composed_markdown, now, now),
            )
        else:
            existing = conn.execute(
                "SELECT markdown FROM notes WHERE id = ? AND notebook_id = ?",
                (note_id, nb_id),
            ).fetchone()
            if existing is None:
                raise WorkspaceError(404, "not_found", "目标笔记不存在。")
            saved_md = str(existing["markdown"])
            sep = "\n\n---\n\n" if saved_md.strip() else ""
            try:
                final_md = _validate_markdown(saved_md + sep + composed_markdown)
            except ValueError as err:
                raise WorkspaceError(422, "note_too_large", str(err)) from err
            conn.execute(
                "UPDATE notes SET markdown = ?, updated_at = ? WHERE id = ? AND notebook_id = ?",
                (final_md, now, note_id, nb_id),
            )

        for ins in image_inserts:
            conn.execute(
                "INSERT INTO note_assets "
                "(id, notebook_id, note_id, filename, mime, byte_size, width, height, sha256, content_blob, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ins,
            )

        row = conn.execute(
            "SELECT id, notebook_id, title, markdown, created_at, updated_at "
            "FROM notes WHERE id = ? AND notebook_id = ?",
            (note_id, nb_id),
        ).fetchone()
        sync_note_to_source(
            store,
            notebook_id=nb_id,
            note_id=note_id,
            index_service=index_service,
            write_session=write_session,
        )
        _record_save(conn, key, note_id, len(image_inserts), archived_sources)

    if index_service is not None and hasattr(index_service, "notify"):
        index_service.notify()

    return SaveChatTurnToNoteResponse(
        note=_row_to_note(row),
        copied_images=len(image_inserts),
        archived_sources=archived_sources,
    )


class ExportCapturedAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: StrictStr = Field(min_length=1, max_length=120)
    kind: Literal["image", "svg", "widget_html"]
    filename_hint: StrictStr = Field(min_length=1, max_length=120)
    mime: StrictStr = Field(min_length=1, max_length=80)
    data_base64: StrictStr = Field(min_length=1)
    alt: StrictStr = ""


class ExportConversationTurnEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_question: StrictStr | None = None
    answer_markdown: StrictStr
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=12)
    citations: list[SaveChatTurnToNoteCitation] = Field(default_factory=list, max_length=30)
    captured_assets: list[ExportCapturedAsset] = Field(default_factory=list, max_length=24)


class ExportConversationMarkdownRequest(BaseModel):
    """Export selected turns or a full conversation to Markdown or an Obsidian-ready ZIP bundle."""

    model_config = ConfigDict(extra="forbid")

    flavor: Literal["obsidian", "standard"] = "obsidian"
    attachment_folder: StrictStr = "附件"
    include_question: StrictBool = True
    include_images: StrictBool = True
    include_toc: StrictBool = True
    include_widget_html: StrictBool = True
    title: StrictStr | None = None
    turns: list[ExportConversationTurnEntry] = Field(min_length=1, max_length=200)


@router.post(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/export-markdown",
    dependencies=[Depends(verify_workspace_action)],
)
def export_conversation_markdown(
    notebook_id: UUID,
    conversation_id: UUID,
    payload: ExportConversationMarkdownRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Build a clean single .md or .zip bundle (with custom attachment folder & Obsidian shortest-path embeds)."""
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    att_folder = _safe_export_segment(payload.attachment_folder, "附件", max_len=40)

    all_att_ids: list[str] = []
    seen_att_ids: set[str] = set()
    for turn in payload.turns:
        for aid in turn.attachment_ids:
            s = str(aid)
            if s not in seen_att_ids:
                seen_att_ids.add(s)
                all_att_ids.append(s)

    att_by_id: dict[str, dict[str, Any]] = {}
    with store.transaction(write=False) as conn:
        nb_row = require_notebook(conn, nb_id)
        conv_row = conn.execute(
            "SELECT id, title, created_at FROM conversations WHERE id = ? AND notebook_id = ?",
            (conv_id, nb_id),
        ).fetchone()
        if conv_row is None:
            raise WorkspaceError(404, "not_found", "对话不存在。")
        if all_att_ids:
            placeholders = ",".join("?" for _ in all_att_ids)
            rows = conn.execute(
                f"SELECT id, kind, filename, mime, extracted_text, content_blob "
                f"FROM chat_attachments WHERE notebook_id = ? AND id IN ({placeholders}) "
                f"ORDER BY created_at ASC",
                (nb_id, *all_att_ids),
            ).fetchall()
            for r in rows:
                att_by_id[str(r["id"])] = dict(r)

    course_title = str(nb_row["title"] or "未命名课程")
    doc_title = (payload.title or str(conv_row["title"] or "课程对话导出")).strip() or "课程对话导出"
    safe_doc_stem = _safe_export_segment(doc_title, "课程对话导出", max_len=50)
    asset_prefix = _safe_export_segment(doc_title, "chat", max_len=24)
    is_obsidian = payload.flavor == "obsidian"

    exported_files: dict[str, bytes] = {}
    asset_counter = 0

    def register_asset(label_hint: str, ext: str, blob: bytes) -> str:
        nonlocal asset_counter
        asset_counter += 1
        short_hash = hashlib.sha256(blob).hexdigest()[:8]
        safe_label = _safe_export_segment(label_hint, f"asset{asset_counter}", max_len=24)
        unique_name = f"{asset_prefix}-{safe_label}-{short_hash}{ext}"
        exported_files[unique_name] = blob
        return unique_name

    def embed_image_md(unique_name: str, alt: str) -> str:
        if is_obsidian:
            return f"![[{unique_name}]]"
        return f"![{_safe_md_alt(alt)}]({quote(att_folder)}/{quote(unique_name)})"

    def link_widget_html_md(unique_name: str, alt: str) -> str:
        label = alt.strip() or "离线交互实验"
        if is_obsidian:
            return f"> 🧪 **交互实验室附件**：[[{unique_name}|打开离线交互页 · {label}]]"
        return f"> 🧪 **交互实验室附件**：[打开离线交互页 · {label}]({quote(att_folder)}/{quote(unique_name)})"

    turn_blocks: list[str] = []
    toc_lines: list[str] = []
    seen_sources: set[str] = set()
    source_names: list[str] = []
    multi = len(payload.turns) > 1

    for idx, turn in enumerate(payload.turns, start=1):
        parts: list[str] = []
        q_clean = (turn.user_question or "").strip()
        q_short = re.sub(r"\s+", " ", q_clean)[:56].strip()
        if multi:
            toc_lines.append(f"- 第 {idx} 轮：{q_short or f'问答 {idx}'}")

        if payload.include_question and q_clean:
            if multi:
                if "\n" not in q_clean and len(q_clean) <= 80:
                    parts.append(f"## 第 {idx} 轮 · 问：{q_clean}")
                else:
                    parts.append(f"## 第 {idx} 轮 · 提问\n\n{q_clean}")
            else:
                if "\n" not in q_clean and len(q_clean) <= 90:
                    parts.append(f"## 问：{q_clean}")
                else:
                    parts.append(f"## 问：\n\n{q_clean}")
        elif multi:
            parts.append(f"## 第 {idx} 轮")

        img_lines: list[str] = []
        doc_blocks: list[str] = []
        for aid_u in turn.attachment_ids:
            row = att_by_id.get(str(aid_u))
            if not row:
                continue
            kind = str(row["kind"])
            fname = str(row["filename"] or "附件")
            if kind == "image" and payload.include_images and row.get("content_blob"):
                blob = bytes(row["content_blob"])
                ext = _ext_from_mime_or_name(str(row.get("mime") or ""), fname, ".png")
                uname = register_asset(Path(fname).stem or f"图{idx}", ext, blob)
                img_lines.append(embed_image_md(uname, fname))
            elif kind == "document":
                text = str(row.get("extracted_text") or "").strip()
                if text and len(text) <= SHORT_DOC_EMBED_MAX_CHARS:
                    ext = Path(fname).suffix.lower()
                    lang = _EXT_TO_FENCE_LANG.get(ext, "")
                    if lang:
                        doc_blocks.append(f"**附件：{fname}**\n\n```{lang}\n{text}\n```")
                    else:
                        quoted = "\n".join(f"> {line}" for line in text.splitlines())
                        doc_blocks.append(f"**附件：{fname}**\n\n{quoted}")
                else:
                    char_label = f"约 {len(text)} 字" if text else "原文件"
                    snippet = re.sub(r"\s+", " ", text)[:LONG_DOC_SNIPPET_CHARS].strip() if text else ""
                    suffix = "…" if len(text) > LONG_DOC_SNIPPET_CHARS else ""
                    if is_obsidian:
                        block = f"> [!note]- 附件资料：{fname}（{char_label}）"
                        if snippet:
                            block += f"\n> {snippet}{suffix}"
                        doc_blocks.append(block)
                    else:
                        block = f"> 📎 附件资料：{fname}（{char_label}）"
                        if snippet:
                            block += f"\n>\n> 摘要：{snippet}{suffix}"
                        doc_blocks.append(block)

        if img_lines:
            parts.append("\n\n".join(img_lines))
        if doc_blocks:
            parts.append("\n\n".join(doc_blocks))

        ans_md = turn.answer_markdown.strip()
        for cap in turn.captured_assets:
            placeholder = f"{{{{EXPORT_ASSET:{cap.token}}}}}"
            if cap.kind == "widget_html":
                if not payload.include_widget_html:
                    ans_md = ans_md.replace(placeholder, "")
                    continue
                blob = _decode_base64_asset(cap.data_base64)
                uname = register_asset(Path(cap.filename_hint).stem or "交互实验", ".html", blob)
                replacement = link_widget_html_md(uname, cap.alt or cap.filename_hint)
                if placeholder in ans_md:
                    ans_md = ans_md.replace(placeholder, replacement)
                else:
                    ans_md += f"\n\n{replacement}"
            else:
                if not payload.include_images:
                    ans_md = ans_md.replace(placeholder, "")
                    continue
                blob = _decode_base64_asset(cap.data_base64)
                default_ext = ".svg" if cap.kind == "svg" else ".png"
                ext = _ext_from_mime_or_name(cap.mime, cap.filename_hint, default_ext)
                uname = register_asset(Path(cap.filename_hint).stem or "图表", ext, blob)
                replacement = embed_image_md(uname, cap.alt or cap.filename_hint)
                if placeholder in ans_md:
                    ans_md = ans_md.replace(placeholder, replacement)
                else:
                    ans_md += f"\n\n{replacement}"

        ans_md = re.sub(r"\n{3,}", "\n\n", ans_md).strip()
        if payload.include_question and q_clean:
            parts.append(f"### 解答与要点\n\n{ans_md}")
        else:
            parts.append(ans_md)

        turn_blocks.append("\n\n".join(p for p in parts if p.strip()))

        for cit in turn.citations:
            fname = (cit.filename or "").strip()
            if not fname:
                continue
            key = fname.lower()
            if key in seen_sources:
                continue
            seen_sources.add(key)
            source_names.append(fname)

    today = utc_now()[:10]
    md_sections: list[str] = []
    if is_obsidian:
        fm_lines = [
            "---",
            f"title: {_yaml_quote(doc_title)}",
            f"course: {_yaml_quote(course_title)}",
            "type: conversation-export",
            f"created: {_yaml_quote(today)}",
            f"turns: {len(payload.turns)}",
            "examnotebook_managed: true",
            f"conversation_id: {_yaml_quote(conv_id)}",
            "tags:",
            "  - ExamNotebook",
            "  - 课程对话",
        ]
        if source_names:
            fm_lines.append("sources:")
            for sname in source_names:
                stem = Path(sname).stem if sname.lower().endswith(".md") else sname
                fm_lines.append(f"  - {_yaml_quote(f'[[{stem}]]')}")
        fm_lines.append("---")
        md_sections.append("\n".join(fm_lines))
        md_sections.append(f"# {doc_title}")
    else:
        md_sections.append(f"# {doc_title}")
        md_sections.append(f"> 课程：{course_title} · 导出日期：{today} · 共 {len(payload.turns)} 轮问答")

    if multi and payload.include_toc and toc_lines:
        md_sections.append("## 问答目录\n\n" + "\n".join(toc_lines))

    md_sections.append("\n\n---\n\n".join(turn_blocks))

    if source_names:
        if is_obsidian:
            refs = " · ".join(
                f"[[{Path(s).stem if s.lower().endswith('.md') else s}]]" for s in source_names
            )
        else:
            refs = " · ".join(source_names)
        md_sections.append(f"## 参考课程资料\n\n{refs}")

    if is_obsidian:
        md_sections.append(
            "<!-- examnotebook:user-notes-start -->\n"
            "## 个人补充批注\n\n"
            "<!-- examnotebook:user-notes-end -->"
        )

    final_markdown = "\n\n".join(s for s in md_sections if s.strip()) + "\n"
    md_bytes = final_markdown.encode("utf-8")

    if not exported_files:
        filename = f"{safe_doc_stem}.md"
        encoded_fn = quote(filename)
        return Response(
            content=md_bytes,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_fn}",
                "X-ExamNotebook-Export-Kind": "markdown",
                "X-ExamNotebook-Export-Filename": encoded_fn,
                "X-Content-Type-Options": "nosniff",
            },
        )

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{safe_doc_stem}.md", md_bytes)
        for uname, blob in exported_files.items():
            zf.writestr(f"{att_folder}/{uname}", blob)
    zip_filename = f"{safe_doc_stem}.zip"
    encoded_zip = quote(zip_filename)
    return Response(
        content=zip_buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_zip}",
            "X-ExamNotebook-Export-Kind": "zip",
            "X-ExamNotebook-Export-Filename": encoded_zip,
            "X-ExamNotebook-Attachment-Count": str(len(exported_files)),
            "X-Content-Type-Options": "nosniff",
        },
    )
