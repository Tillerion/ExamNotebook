"""Course source ingest, validation, listing, original download, and path helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext, suppress
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

import python_multipart
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator
from python_multipart.exceptions import FormParserError, MultipartParseError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .common import (
    WorkspaceError,
    get_workspace,
    require_notebook,
    utc_now,
    verify_workspace_action,
)
from .db import COPY_CHUNK_BYTES, WorkspaceManager, WorkspaceStore
from .knowledge.contracts import (
    ASSET_ID_RE,
    DIRECT_READ_MAX_CHARS,
    INDEX_VERSION,
    IndexStatus,
    indexable_source_sql,
    is_indexable_source,
)
from .knowledge.ooxml import read_verified_ooxml_asset
from .source_formats import (
    APPROVED_FORMATS,
    FormatSpec,
    SourceKind,
    validate_source_file,
    validate_windows_filename,
)

router = APIRouter(tags=["sources"])

UPLOAD_HEADROOM_BYTES = 64 * 1024
MULTIPART_ENVELOPE_ALLOWANCE_BYTES = 64 * 1024
MAX_MULTIPART_HEADER_COUNT = 16
MAX_MULTIPART_HEADER_SIZE = 8192
DELETE_BUSY_RETRIES = 5
DELETE_BUSY_RETRY_DELAY_SECONDS = 0.05

PDF_CANVAS_PREVIEW_HEADER = "X-ExamNotebook-Preview"
PDF_CANVAS_PREVIEW_VALUE = "canvas"
PDF_CANVAS_PREVIEW_MIME = "application/vnd.examnotebook.canvas-stream"

_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_INDEXABLE_SOURCE_SQL = indexable_source_sql("s")
_ASSET_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


def initial_index_status(
    kind: str, *, filename: str | None = None, mime: str | None = None
) -> IndexStatus:
    """Return initial index status for a newly ingested source."""
    return (
        "not_indexed"
        if is_indexable_source(kind, filename=filename, mime=mime)
        else "unsupported"
    )


MAX_FOLDER_NAME_LENGTH = 80
_FOLDER_FORBIDDEN_CHARS = set('<>:"/\\|?*')
_WINDOWS_RESERVED_NOTE_STEMS = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _validate_folder_name(value: str) -> str:
    if "\x00" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("文件夹名称包含非法控制字符。")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("文件夹名称不能为空。")
    if len(cleaned) > MAX_FOLDER_NAME_LENGTH:
        raise ValueError(f"文件夹名称长度不能超过 {MAX_FOLDER_NAME_LENGTH} 个字符。")
    if any(ch in _FOLDER_FORBIDDEN_CHARS for ch in cleaned):
        raise ValueError("文件夹名称不能包含路径分隔符或特殊字符。")
    if cleaned in {".", ".."}:
        raise ValueError("文件夹名称无效。")
    return cleaned


class SourceFolderResponse(BaseModel):
    """Serialized course source folder."""

    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    name: str
    system_kind: Literal["notes", "supplementary"] | None = None
    sort_order: int = 0
    created_at: str
    updated_at: str


class SourceFolderCreate(BaseModel):
    """Payload for creating a source folder in a notebook."""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: StrictStr

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return _validate_folder_name(value)


class SourceFolderUpdate(BaseModel):
    """Payload for renaming a source folder."""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: StrictStr

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return _validate_folder_name(value)


class MoveSourcesPayload(BaseModel):
    """Payload for moving one or more sources into a folder (or back to root when null)."""

    model_config = ConfigDict(extra="forbid")

    source_ids: list[UUID] = Field(min_length=1, max_length=200)
    folder_id: UUID | None = None


class MoveSourcesResponse(BaseModel):
    """Result summary for moving sources."""

    model_config = ConfigDict(extra="forbid")

    moved_count: int
    folder_id: str | None = None


class PdfIndexProgress(BaseModel):
    processed_pages: int
    total_pages: int


class SourceResponse(BaseModel):
    """Frozen source metadata representation returned by list, upload, and index endpoints."""

    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    filename: str
    mime: str
    size: int
    sha256: str
    created_at: str
    version: int
    index_status: IndexStatus
    kind: SourceKind
    folder_id: str | None = None
    note_id: str | None = None
    forge_provenance: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    obsidian_link: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    index_pdf_progress: PdfIndexProgress | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )


class IndexedSourceResponse(SourceResponse):
    """Course source listing with the result of the current index generation."""

    index_parser: str | None = Field(default=None, exclude_if=lambda value: value is None)
    index_fallback: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    index_image_method: str | None = Field(default=None, exclude_if=lambda value: value is None)


class SourcePropertiesResponse(BaseModel):
    """Windows-style properties & indexing telemetry for a single course source."""

    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    notebook_title: str
    filename: str
    extension: str
    kind: SourceKind
    mime: str
    size: int
    sha256: str
    version: int
    folder_id: str | None = None
    folder_name: str | None = None
    note_id: str | None = None
    created_at: str
    modified_at: str | None = None
    indexed_at: str | None = None
    storage_relative_path: str
    file_exists: bool
    index_status: IndexStatus
    index_version: int | None = None
    index_parser: str | None = None
    index_fallback: bool = False
    index_fallback_reason: str | None = None
    index_image_method: str | None = None
    index_pdf_progress: PdfIndexProgress | None = None
    chunk_count: int = 0
    total_chars: int = 0
    direct_read_eligible: bool = False
    direct_read_max_chars: int = DIRECT_READ_MAX_CHARS
    coverage_label: str | None = None
    embedding_count: int = 0
    embedding_model: str | None = None
    embedding_dim: int | None = None
    outline_node_count: int = 0
    toc_source: str | None = None
    evidence_asset_count: int = 0


def row_to_source_folder_response(
    row: sqlite3.Row | Mapping[str, Any],
) -> SourceFolderResponse:
    return SourceFolderResponse(
        id=row["id"],
        notebook_id=row["notebook_id"],
        name=row["name"],
        system_kind=row["system_kind"],
        sort_order=int(row["sort_order"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def row_to_source_response(row: sqlite3.Row | Mapping[str, Any]) -> SourceResponse:
    """Serialize a sources table row into the SourceResponse wire model."""
    keys = row.keys()
    return SourceResponse(
        id=row["id"],
        notebook_id=row["notebook_id"],
        filename=row["filename"],
        mime=row["mime"],
        size=row["size"],
        sha256=row["sha256"],
        created_at=row["created_at"],
        version=row["version"],
        index_status=row["index_status"],
        kind=row["kind"],
        folder_id=row["folder_id"] if "folder_id" in keys else None,
        note_id=row["note_id"] if "note_id" in keys else None,
        forge_provenance=json.loads(row["forge_provenance_json"] or "null") if "forge_provenance_json" in keys else None,
    )


# Queries using this predicate must alias sources as s. Regular course sources remain visible.
OBSIDIAN_SOURCE_VISIBLE_SQL = """
    NOT EXISTS (
        SELECT 1 FROM obsidian_live_links AS ol
        WHERE ol.source_id = s.id AND NOT EXISTS (
            SELECT 1 FROM obsidian_course_bindings AS ob
            JOIN obsidian_vaults AS ov ON ov.id = ob.vault_id
            WHERE ob.notebook_id = s.notebook_id AND ob.notebook_id = ol.notebook_id
              AND ob.vault_id = ol.vault_id AND ob.mount_enabled = 1 AND ov.enabled = 1
        )
    )
"""


def require_source(
    connection: sqlite3.Connection, notebook_id: str | UUID, source_id: str | UUID
) -> sqlite3.Row:
    """Return an active notebook's owned source row or raise 404."""
    nb_id = str(notebook_id)
    src_id = str(source_id)
    require_notebook(connection, nb_id)
    row = connection.execute(
        "SELECT id, notebook_id, filename, storage_key, mime, size, sha256, "
        "created_at, version, index_status, kind, folder_id, note_id, forge_provenance_json "
        f"FROM sources AS s WHERE s.id = ? AND s.notebook_id = ? AND {OBSIDIAN_SOURCE_VISIBLE_SQL}",
        (src_id, nb_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "not_found", "资料不存在或不属于当前课程。")
    return row


def require_source_folder(
    connection: sqlite3.Connection, notebook_id: str | UUID, folder_id: str | UUID
) -> sqlite3.Row:
    """Return an active notebook's owned source folder row or raise 404."""
    nb_id = str(notebook_id)
    fld_id = str(folder_id)
    require_notebook(connection, nb_id)
    row = connection.execute(
        "SELECT id, notebook_id, name, system_kind, sort_order, created_at, updated_at "
        "FROM source_folders WHERE id = ? AND notebook_id = ?",
        (fld_id, nb_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "not_found", "文件夹不存在或不属于当前课程。")
    return row


def ensure_system_folder(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    system_kind: Literal["notes", "supplementary"],
    default_name: str,
    sort_order: int = -10,
) -> str:
    """Idempotently ensure a notebook-scoped special system folder exists and return its id."""
    existing = conn.execute(
        "SELECT id FROM source_folders WHERE notebook_id = ? AND system_kind = ?",
        (notebook_id, system_kind),
    ).fetchone()
    if existing is not None:
        return str(existing["id"])

    by_name = conn.execute(
        "SELECT id, system_kind FROM source_folders WHERE notebook_id = ? AND name = ?",
        (notebook_id, default_name),
    ).fetchone()
    now = utc_now()
    if by_name is not None and by_name["system_kind"] is None:
        conn.execute(
            "UPDATE source_folders SET system_kind = ?, sort_order = ?, updated_at = ? "
            "WHERE id = ? AND notebook_id = ?",
            (system_kind, sort_order, now, by_name["id"], notebook_id),
        )
        return str(by_name["id"])

    name = default_name
    if by_name is not None:
        suffix = 2
        while (
            conn.execute(
                "SELECT 1 FROM source_folders WHERE notebook_id = ? AND name = ?",
                (notebook_id, f"{default_name} ({suffix})"),
            ).fetchone()
            is not None
        ):
            suffix += 1
        name = f"{default_name} ({suffix})"

    folder_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO source_folders "
        "(id, notebook_id, name, system_kind, sort_order, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (folder_id, notebook_id, name, system_kind, sort_order, now, now),
    )
    return folder_id


def build_note_source_filename(title: str) -> str:
    """Convert a note title into a valid Windows-safe Markdown filename."""
    cleaned = "".join(
        "_" if (ord(ch) < 32 or ord(ch) == 127 or ch in _FOLDER_FORBIDDEN_CHARS) else ch
        for ch in (title or "").strip()
    ).strip(" .")
    if cleaned.lower().endswith(".md"):
        cleaned = cleaned[:-3].strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "未命名笔记"
    if cleaned.upper() in _WINDOWS_RESERVED_NOTE_STEMS:
        cleaned = f"{cleaned}_笔记"
    if len(cleaned) > 120:
        cleaned = cleaned[:120].rstrip(" .") or "未命名笔记"
    return f"{cleaned}.md"


def _candidate_marker(store: WorkspaceStore, path: Path) -> Path:
    return store.staging / f"source-{path.stem.rsplit('-', 1)[-1]}.pending"


def recover_source_candidates(store: WorkspaceStore) -> int:
    """On startup, separate unfinished app writes from originals without discarding their bytes."""
    if store.staging.resolve() != store.staging or store.originals.resolve() != store.originals:
        return 0
    recovered = 0
    for marker in chain(store.staging.glob("source-*.pending"), store.staging.glob("upload-*.pending")):
        kind, _, token = marker.stem.partition("-")
        if not re.fullmatch("[0-9a-f]{32}", token):
            continue
        # Wait out any writer, including one in a second running application process.
        with store.transaction(write=True) as conn:
            try:
                if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 256:
                    continue
                nb, src, ext, digest = marker.read_text(encoding="ascii").splitlines()
                if not re.fullmatch("[0-9a-f]{64}", digest):
                    continue
                if kind == "upload":
                    if ext not in APPROVED_FORMATS or UUID(src).hex != token:
                        continue
                    key = f"{UUID(nb)}/{UUID(src)}{ext}"
                elif kind == "source" and ext in (".md", ".txt"):
                    key = f"{UUID(nb)}/{UUID(src)}-{token}{ext}"
                else:
                    continue
                if conn.execute("SELECT 1 FROM sources WHERE storage_key = ?", (key,)).fetchone():
                    marker.unlink()
                    continue
                path = _validate_managed_original_path(store, key)
                if path != store.originals / key:
                    continue
                if not path.exists():
                    marker.unlink()
                    continue
                dest = store.staging / f"recovered-source-{token}{ext}"
                if not path.is_file() or dest.exists() or dest.is_symlink():
                    continue
                with path.open("rb") as handle:
                    if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                        continue
                path.rename(dest)
                recovered += 1
                marker.unlink()
            except (OSError, ValueError, WorkspaceError):
                # Incomplete markers and busy files are retained for a later restart.
                continue
    return recovered


@contextmanager
def source_file_transaction(store: WorkspaceStore) -> Iterator[tuple[sqlite3.Connection, list[Path]]]:
    """Keep unpublished file copies tied to the outcome of the SQLite write."""
    new_files: list[Path] = []
    committed = False
    try:
        with store.transaction(write=True) as conn:
            yield conn, new_files
        committed = True
    except (OSError, sqlite3.Error) as exc:
        raise WorkspaceError(503, "source_save_failed", "暂时无法保存资料或笔记，请稍后重试。") from exc
    finally:
        for path in new_files:
            with suppress(OSError):
                if not committed:
                    path.unlink(missing_ok=True)
                _candidate_marker(store, path).unlink(missing_ok=True)


def _write_managed_source_copy(
    store: WorkspaceStore,
    new_files: list[Path],
    *,
    notebook_id: str,
    source_id: str,
    suffix: str,
    raw: bytes,
) -> tuple[str, Path]:
    """Write bytes to a fresh path that cannot replace the current copy."""
    from ..cloud import policy
    policy.check_file(len(raw))
    key = f"{notebook_id}/{source_id}-{uuid.uuid4().hex}{suffix}"
    path = _validate_managed_original_path(store, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        # The journal contains identifiers and a checksum only. Never infer ownership from old filenames.
        marker = _candidate_marker(store, path)
        try:
            journal = marker.open("x", encoding="ascii")
        except OSError:
            handle.close()
            path.unlink(missing_ok=True)
            raise
        new_files.append(path)
        with journal:
            journal.write(f"{notebook_id}\n{source_id}\n{suffix}\n{hashlib.sha256(raw).hexdigest()}\n")
            journal.flush()
            os.fsync(journal.fileno())
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    return key, path


def _note_source_hash(note_id: str, content_hash: str) -> str:
    # Distinct notes and imported files may legitimately have identical bytes.
    return hashlib.sha256(f"note:{note_id}:{content_hash}".encode("utf-8")).hexdigest()


def sync_note_to_source(
    store: WorkspaceStore,
    *,
    notebook_id: str,
    note_id: str,
    index_service: Any = None,
    write_session: tuple[sqlite3.Connection, list[Path]] | None = None,
) -> str:
    """Synchronize a saved note into a managed .md source inside the special '笔记' folder and queue indexing."""
    should_notify = False
    transaction = source_file_transaction(store) if write_session is None else nullcontext(write_session)
    with transaction as (conn, new_files):
        require_notebook(conn, notebook_id)
        note = conn.execute(
            "SELECT title, markdown FROM notes WHERE id = ? AND notebook_id = ?", (note_id, notebook_id),
        ).fetchone()
        if note is None:
            raise WorkspaceError(404, "not_found", "笔记不存在。")
        title, markdown = str(note["title"]), str(note["markdown"])
        filename = build_note_source_filename(title)
        body_text = markdown if markdown.strip() else f"# {title.strip() or '笔记'}\n"
        raw_bytes = body_text.encode("utf-8")
        size = len(raw_bytes)
        content_hash = hashlib.sha256(raw_bytes).hexdigest()
        note_sha256 = _note_source_hash(note_id, content_hash)
        notes_folder_id = ensure_system_folder(
            conn,
            notebook_id,
            system_kind="notes",
            default_name="笔记",
            sort_order=-10,
        )
        now = utc_now()
        existing = conn.execute(
            "SELECT id, storage_key, filename, sha256, version, folder_id "
            "FROM sources WHERE note_id = ? AND notebook_id = ?",
            (note_id, notebook_id),
        ).fetchone()

        if existing is None:
            source_id = str(uuid.uuid4())
            storage_key, _ = _write_managed_source_copy(
                store, new_files, notebook_id=notebook_id, source_id=source_id, suffix=".md", raw=raw_bytes,
            )

            conn.execute(
                "INSERT INTO sources "
                "(id, notebook_id, filename, storage_key, mime, size, sha256, "
                "created_at, version, index_status, kind, folder_id, note_id) "
                "VALUES (?, ?, ?, ?, 'text/markdown', ?, ?, ?, 1, 'not_indexed', 'markdown', ?, ?)",
                (
                    source_id,
                    notebook_id,
                    filename,
                    storage_key,
                    size,
                    note_sha256,
                    now,
                    notes_folder_id,
                    note_id,
                ),
            )
            if index_service is not None:
                conn.execute(
                    "INSERT INTO source_index_jobs "
                    "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                    "VALUES (?, ?, 1, 'queued', ?, ?) "
                    "ON CONFLICT(source_id) DO NOTHING",
                    (source_id, notebook_id, now, now),
                )
                should_notify = True
        else:
            source_id = str(existing["id"])
            storage_key = str(existing["storage_key"])
            target_path = _validate_managed_original_path(store, storage_key)
            changed = (
                str(existing["sha256"]) != note_sha256
                or str(existing["filename"]) != filename
                or not target_path.is_file()
            )
            next_folder_id = existing["folder_id"] or notes_folder_id
            if changed:
                new_key, _ = _write_managed_source_copy(
                    store, new_files, notebook_id=notebook_id, source_id=source_id, suffix=".md", raw=raw_bytes,
                )
                conn.execute("INSERT INTO superseded_source_files (storage_key) VALUES (?)", (storage_key,))
                next_version = int(existing["version"]) + 1
                conn.execute(
                    "UPDATE sources "
                    "SET filename = ?, storage_key = ?, size = ?, sha256 = ?, version = ?, "
                    "    index_status = 'not_indexed', folder_id = ? "
                    "WHERE id = ? AND notebook_id = ?",
                    (
                        filename,
                        new_key,
                        size,
                        note_sha256,
                        next_version,
                        next_folder_id,
                        source_id,
                        notebook_id,
                    ),
                )
                if index_service is not None:
                    conn.execute(
                        "INSERT INTO source_index_jobs "
                        "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                        "VALUES (?, ?, ?, 'queued', ?, ?) "
                        "ON CONFLICT(source_id) DO UPDATE SET "
                        "source_version = excluded.source_version, "
                        "state = 'queued', "
                        "updated_at = excluded.updated_at",
                        (source_id, notebook_id, next_version, now, now),
                    )
                    should_notify = True
            elif existing["folder_id"] is None:
                conn.execute(
                    "UPDATE sources SET folder_id = ? WHERE id = ? AND notebook_id = ?",
                    (next_folder_id, source_id, notebook_id),
                )

    if should_notify and write_session is None and index_service is not None and hasattr(index_service, "notify"):
        index_service.notify()
    return source_id


def sync_unsynced_notes_for_notebook(
    store: WorkspaceStore,
    notebook_id: str,
    index_service: Any = None,
) -> int:
    """Backfill any legacy notes in this notebook that do not yet have a mirrored source row."""
    with store.transaction(write=False) as conn:
        require_notebook(conn, notebook_id)
        missing = conn.execute(
            "SELECT n.id "
            "FROM notes AS n "
            "WHERE n.notebook_id = ? "
            "  AND NOT EXISTS (SELECT 1 FROM sources AS s WHERE s.note_id = n.id) "
            "ORDER BY n.created_at ASC, n.id ASC",
            (notebook_id,),
        ).fetchall()
    if not missing:
        return 0
    for row in missing:
        sync_note_to_source(
            store,
            notebook_id=notebook_id,
            note_id=str(row["id"]),
            index_service=index_service,
        )
    return len(missing)


def _resolve_storage_path(store: WorkspaceStore, storage_key: str) -> Path:
    if not isinstance(storage_key, str) or not storage_key or "\x00" in storage_key:
        raise WorkspaceError(500, "invalid_storage_key", "资料存储键无效。")
    rel = Path(storage_key)
    if rel.is_absolute() or rel.drive or rel.root or ".." in rel.parts:
        raise WorkspaceError(500, "invalid_storage_key", "资料存储键包含非法路径片段。")
    originals_root = store.originals.resolve(strict=False)
    resolved = (originals_root / rel).resolve(strict=False)
    # Re-resolve originals_root after resolved so concurrent Windows directory creation
    # cannot cause a short-8.3 vs long-path prefix mismatch (e.g. USERNA~1 vs username).
    if not resolved.is_relative_to(originals_root):
        originals_root = store.originals.resolve(strict=False)
        resolved = (originals_root / rel).resolve(strict=False)
    if resolved == originals_root or not resolved.is_relative_to(originals_root):
        raise WorkspaceError(500, "invalid_storage_key", "资料存储路径越界。")
    return resolved


def source_path(store: WorkspaceStore, row: sqlite3.Row | Mapping[str, Any]) -> Path:
    """Resolve and validate the original file path under ``store.originals``."""
    return _resolve_storage_path(store, row["storage_key"])


def _validate_managed_original_path(store: WorkspaceStore, storage_key: str) -> Path:
    """Validate an app-managed original path under ``store.originals`` without following symlinks."""
    resolved = _resolve_storage_path(store, storage_key)
    cur = store.originals
    for part in Path(storage_key).parts:
        cur = cur / part
        if cur.is_symlink():
            raise WorkspaceError(
                500, "invalid_storage_key", "资料存储路径不能包含符号链接。"
            )
    if resolved.is_dir():
        raise WorkspaceError(
            500, "invalid_storage_key", "资料存储路径不是有效的文件。"
        )
    return resolved


def _resolve_preview_source_dir(
    store: WorkspaceStore, notebook_id: str, source_id: str
) -> Path:
    """Resolve and validate the app-managed preview directory for one source."""
    nb_id = str(UUID(str(notebook_id)))
    src_id = str(UUID(str(source_id)))
    previews_root = store.previews.resolve(strict=False)
    nb_dir = store.previews / nb_id
    raw_dir = nb_dir / src_id
    if nb_dir.is_symlink() or raw_dir.is_symlink():
        raise WorkspaceError(500, "invalid_storage_key", "资料预览缓存路径无效。")
    resolved = raw_dir.resolve(strict=False)
    expected_parent = (previews_root / nb_id).resolve(strict=False)
    if not resolved.is_relative_to(previews_root):
        previews_root = store.previews.resolve(strict=False)
        expected_parent = (previews_root / nb_id).resolve(strict=False)
        resolved = raw_dir.resolve(strict=False)
    if (
        resolved == previews_root
        or resolved.parent != expected_parent
        or not resolved.is_relative_to(previews_root)
    ):
        raise WorkspaceError(500, "invalid_storage_key", "资料预览缓存路径越界。")
    return resolved


def _remove_file_with_retry(
    target: Path, *, max_attempts: int = DELETE_BUSY_RETRIES
) -> bool:
    """Idempotently remove one managed file; return False if temporarily locked or failed."""
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            target.unlink(missing_ok=True)
            return True
        except PermissionError:
            if attempt + 1 < attempts:
                time.sleep(DELETE_BUSY_RETRY_DELAY_SECONDS)
                continue
            return False
        except OSError:
            return False
    return False


def _remove_dir_tree_with_retry(
    target: Path, *, max_attempts: int = DELETE_BUSY_RETRIES
) -> bool:
    """Idempotently remove one managed preview directory; return False if cleanup failed."""
    if not target.exists():
        return True
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            shutil.rmtree(target)
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            if attempt + 1 < attempts:
                time.sleep(DELETE_BUSY_RETRY_DELAY_SECONDS)
                continue
            return False
        except OSError:
            return False
    return False


_cleanup_lock = threading.Lock()
_cleaning: set[tuple[Path, str]] = set()


def cleanup_deleted_source_artifacts(
    store: WorkspaceStore, *, source_id: str, notebook_id: str, storage_key: str,
    max_attempts: int = DELETE_BUSY_RETRIES,
) -> bool:
    # The periodic dispatcher and the post-response task may see the same job.
    key = (store.root, source_id)
    with _cleanup_lock:
        if key in _cleaning:
            return False
        _cleaning.add(key)
    try:
        return _cleanup_claimed(store, source_id=source_id, notebook_id=notebook_id,
                                storage_key=storage_key, max_attempts=max_attempts)
    finally:
        with _cleanup_lock:
            _cleaning.discard(key)


def _cleanup_claimed(
    store: WorkspaceStore,
    *,
    source_id: str,
    notebook_id: str,
    storage_key: str,
    max_attempts: int = DELETE_BUSY_RETRIES,
) -> bool:
    """Idempotently remove validated managed files for a logically deleted source.

    Returns True when the cleanup job is complete (including already-missing files)
    and its ``source_cleanup_jobs`` record has been cleared, or False if files could
    not yet be removed and the durable job remains pending for retry.
    """
    try:
        orig_path = _validate_managed_original_path(store, storage_key)
        preview_dir = _resolve_preview_source_dir(store, notebook_id, source_id)
    except (WorkspaceError, ValueError):
        return False

    # Never touch files if any live source row references this source_id or storage_key.
    with store.transaction(write=False) as conn:
        pending = conn.execute(
            "SELECT 1 FROM source_cleanup_jobs WHERE source_id=? AND notebook_id=? AND storage_key=?",
            (source_id, notebook_id, storage_key),
        ).fetchone()
        if not pending:
            return False
        live_ref = conn.execute(
            "SELECT 1 FROM sources WHERE id = ? OR storage_key = ? LIMIT 1",
            (source_id, storage_key),
        ).fetchone()
        if live_ref is not None:
            return False

    orig_removed = _remove_file_with_retry(orig_path, max_attempts=max_attempts)
    preview_removed = _remove_dir_tree_with_retry(
        preview_dir, max_attempts=max_attempts
    )
    if not (orig_removed and preview_removed):
        return False
    if orig_path.exists() or preview_dir.exists():
        return False

    originals_root = store.originals.resolve(strict=False)
    if orig_path.parent != originals_root:
        with suppress(OSError):
            orig_path.parent.rmdir()
    previews_root = store.previews.resolve(strict=False)
    if preview_dir.parent != previews_root:
        with suppress(OSError):
            preview_dir.parent.rmdir()

    with store.transaction(write=True) as conn:
        conn.execute(
            "DELETE FROM source_cleanup_jobs WHERE source_id = ? AND storage_key = ?",
            (source_id, storage_key),
        )
    return True


def has_pending_source_cleanups(conn: sqlite3.Connection) -> bool:
    """Check whether deleted sources or superseded managed copies need cleanup."""
    return conn.execute(
        "SELECT 1 FROM source_cleanup_jobs UNION ALL SELECT 1 FROM superseded_source_files LIMIT 1"
    ).fetchone() is not None


def run_pending_source_cleanups_for_store(store: WorkspaceStore) -> int:
    """Retry all pending durable source cleanups for ``store``; return completed count."""
    with store.transaction(write=False) as conn:
        rows = conn.execute(
            "SELECT source_id, notebook_id, storage_key "
            "FROM source_cleanup_jobs "
            "ORDER BY created_at ASC, source_id ASC"
        ).fetchall()
    cleaned = 0
    for row in rows:
        if cleanup_deleted_source_artifacts(
            store,
            source_id=str(row["source_id"]),
            notebook_id=str(row["notebook_id"]),
            storage_key=str(row["storage_key"]),
            max_attempts=1,
        ):
            cleaned += 1
    with store.transaction(write=False) as conn:
        superseded = conn.execute("SELECT storage_key FROM superseded_source_files").fetchall()
    for row in superseded:
        storage_key = str(row["storage_key"])
        try:
            path = _validate_managed_original_path(store, storage_key)
        except WorkspaceError:
            continue
        with store.transaction(write=True) as conn:
            # Recheck under the write lock before touching a path that is no longer current.
            if conn.execute("SELECT 1 FROM sources WHERE storage_key = ?", (storage_key,)).fetchone():
                continue
            if _remove_file_with_retry(path, max_attempts=1):
                conn.execute("DELETE FROM superseded_source_files WHERE storage_key = ?", (storage_key,))
                cleaned += 1
    from .forge.audio_service import cleanup_unreferenced_audio_files

    audio_cleaned, _ = cleanup_unreferenced_audio_files(store)
    cleaned += audio_cleaned
    return cleaned


def run_pending_source_cleanups(manager: WorkspaceManager) -> int:
    """Acquire a shared workspace lease and retry all pending durable source cleanups."""
    with manager.lease() as store:
        return run_pending_source_cleanups_for_store(store)


def _extract_multipart_boundary(content_type: str | None) -> bytes:
    if not content_type:
        raise WorkspaceError(
            422, "invalid_input", "上传请求必须使用 multipart/form-data 格式。"
        )
    media_type, _, params = content_type.partition(";")
    if media_type.strip().lower() != "multipart/form-data":
        raise WorkspaceError(
            422, "invalid_input", "上传请求必须使用 multipart/form-data 格式。"
        )
    match = _BOUNDARY_RE.search(params)
    if match is None:
        raise WorkspaceError(
            422, "invalid_input", "multipart 请求缺少有效的 boundary。"
        )
    boundary = (match.group(1) or match.group(2) or "").strip()
    if not boundary:
        raise WorkspaceError(
            422, "invalid_input", "multipart 请求缺少有效的 boundary。"
        )
    return boundary.encode("latin-1")


def _parse_content_disposition(raw_header: bytes) -> tuple[str, dict[str, str]]:
    try:
        text = raw_header.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorkspaceError(
            422, "invalid_input", "上传文件头中的文件名不是有效的 UTF-8 编码。"
        ) from exc

    segments: list[str] = []
    current: list[str] = []
    in_quotes = False
    escaped = False
    for ch in text:
        if escaped:
            current.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_quotes:
            current.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
            current.append(ch)
            continue
        if ch == ";" and not in_quotes:
            segments.append("".join(current).strip())
            current.clear()
            continue
        current.append(ch)
    if in_quotes:
        raise WorkspaceError(
            422, "invalid_input", "Content-Disposition 请求头引号未闭合。"
        )
    segments.append("".join(current).strip())

    if not segments or not segments[0]:
        raise WorkspaceError(
            422, "invalid_input", "缺少有效的 Content-Disposition 头。"
        )
    disp_type = segments[0].lower()
    params: dict[str, str] = {}
    for seg in segments[1:]:
        if not seg:
            continue
        key, sep, val = seg.partition("=")
        if not sep:
            continue
        key_clean = key.strip().lower()
        if "*" in key_clean:
            continue
        val_clean = val.strip()
        if len(val_clean) >= 2 and val_clean[0] == '"' and val_clean[-1] == '"':
            unquoted: list[str] = []
            esc = False
            for ch in val_clean[1:-1]:
                if esc:
                    unquoted.append(ch)
                    esc = False
                elif ch == "\\":
                    esc = True
                else:
                    unquoted.append(ch)
            val_clean = "".join(unquoted)
        params[key_clean] = val_clean
    return disp_type, params


async def _parse_single_file_upload(
    request: Request,
    store: WorkspaceStore,
    initial_free_bytes: int,
) -> tuple[Path, str, FormatSpec, int, str]:
    boundary = _extract_multipart_boundary(request.headers.get("content-type"))

    raw_length = request.headers.get("content-length")
    if raw_length is not None:
        try:
            content_length = int(raw_length)
        except ValueError as exc:
            raise WorkspaceError(
                422, "invalid_input", "无效的 Content-Length 请求头。"
            ) from exc
        if content_length < 0:
            raise WorkspaceError(422, "invalid_input", "Content-Length 不能为负数。")
        if (
            store.max_upload_bytes is not None
            and content_length
            > store.max_upload_bytes + MULTIPART_ENVELOPE_ALLOWANCE_BYTES
        ):
            raise WorkspaceError(
                413,
                "payload_too_large",
                f"文件大小超出允许上限（{store.max_upload_bytes} 字节）。",
            )
        if content_length > UPLOAD_HEADROOM_BYTES and (
            content_length - MULTIPART_ENVELOPE_ALLOWANCE_BYTES + UPLOAD_HEADROOM_BYTES
            > initial_free_bytes
        ):
            raise WorkspaceError(
                409, "insufficient_space", "工作区磁盘剩余空间不足，无法导入该文件。"
            )

    store.staging.mkdir(parents=True, exist_ok=True)

    staged_path: Path | None = None
    staged_handle = None
    part_count = 0
    saw_file_part = False
    part_closed = False
    validated_name: str | None = None
    format_spec: FormatSpec | None = None
    total_file_bytes = 0
    sha256_hasher = hashlib.sha256()

    header_name = bytearray()
    header_value = bytearray()
    current_headers: dict[bytes, bytes] = {}
    pending_chunks: list[bytes] = []

    def on_part_begin() -> None:
        nonlocal part_count
        part_count += 1
        if part_count > 1:
            raise WorkspaceError(
                422, "invalid_input", "每次仅支持上传单个文件，且不接受额外表单字段。"
            )
        header_name.clear()
        header_value.clear()
        current_headers.clear()

    def on_header_field(data: bytes, start: int, end: int) -> None:
        header_name.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        header_value.extend(data[start:end])

    def on_header_end() -> None:
        key = bytes(header_name).lower()
        current_headers[key] = bytes(header_value)
        header_name.clear()
        header_value.clear()

    def on_headers_finished() -> None:
        nonlocal saw_file_part, validated_name, format_spec, staged_path, staged_handle
        raw_disp = current_headers.get(b"content-disposition")
        if not raw_disp:
            raise WorkspaceError(
                422, "invalid_input", "上传部件缺少 Content-Disposition。"
            )
        disp_type, params = _parse_content_disposition(raw_disp)
        if disp_type != "form-data" or params.get("name") != "file":
            raise WorkspaceError(
                422, "invalid_input", "请使用名为 file 的表单字段上传单个文件。"
            )
        if "filename" not in params:
            raise WorkspaceError(422, "invalid_input", "file 字段必须为上传文件。")

        raw_filename = params["filename"]
        validated_name, format_spec = validate_windows_filename(raw_filename)
        saw_file_part = True

        tmp = tempfile.NamedTemporaryFile(
            dir=store.staging, prefix="upload-", suffix=".part", delete=False
        )
        staged_path = Path(tmp.name)
        staged_handle = tmp

    def on_part_data(data: bytes, start: int, end: int) -> None:
        nonlocal total_file_bytes
        if not saw_file_part or staged_handle is None:
            raise WorkspaceError(422, "invalid_input", "非预期的表单数据内容。")
        chunk = data[start:end]
        if not chunk:
            return
        total_file_bytes += len(chunk)
        from ..cloud.policy import check_file
        check_file(total_file_bytes)
        if (
            store.max_upload_bytes is not None
            and total_file_bytes > store.max_upload_bytes
        ):
            raise WorkspaceError(
                413,
                "payload_too_large",
                f"文件大小超出允许上限（{store.max_upload_bytes} 字节）。",
            )
        if total_file_bytes + UPLOAD_HEADROOM_BYTES > initial_free_bytes:
            raise WorkspaceError(
                409, "insufficient_space", "工作区磁盘剩余空间不足，无法导入该文件。"
            )
        pending_chunks.append(chunk)

    def on_part_end() -> None:
        nonlocal part_closed
        part_closed = True

    def on_end() -> None:
        pass

    callbacks = {
        "on_part_begin": on_part_begin,
        "on_header_field": on_header_field,
        "on_header_value": on_header_value,
        "on_header_end": on_header_end,
        "on_headers_finished": on_headers_finished,
        "on_part_data": on_part_data,
        "on_part_end": on_part_end,
        "on_end": on_end,
    }

    def _flush_pending() -> None:
        if pending_chunks:
            assert staged_handle is not None
            for piece in pending_chunks:
                sha256_hasher.update(piece)
                staged_handle.write(piece)
            pending_chunks.clear()

    try:
        parser = python_multipart.MultipartParser(
            boundary,
            callbacks,
            max_header_count=MAX_MULTIPART_HEADER_COUNT,
            max_header_size=MAX_MULTIPART_HEADER_SIZE,
        )
        async for body_chunk in request.stream():
            if not body_chunk:
                continue
            parser.write(body_chunk)
            _flush_pending()
        parser.finalize()
        _flush_pending()
        if (
            not saw_file_part
            or not part_closed
            or validated_name is None
            or format_spec is None
        ):
            raise WorkspaceError(422, "invalid_input", "未收到完整的文件上传表单。")
        assert staged_handle is not None and staged_path is not None
        staged_handle.flush()
        os.fsync(staged_handle.fileno())
        staged_handle.close()
        staged_handle = None
        return (
            staged_path,
            validated_name,
            format_spec,
            total_file_bytes,
            sha256_hasher.hexdigest(),
        )
    except (FormParserError, MultipartParseError) as exc:
        raise WorkspaceError(422, "invalid_input", "上传的表单数据格式无效。") from exc
    except Exception:
        if staged_handle is not None:
            with suppress(OSError):
                staged_handle.close()
        if staged_path is not None:
            with suppress(OSError):
                staged_path.unlink(missing_ok=True)
        raise


def _response_content_type(mime: str) -> str:
    if mime in {"text/plain", "text/markdown", "text/csv", "text/tab-separated-values"}:
        return f"{mime}; charset=utf-8"
    return mime


def _build_content_disposition(
    filename: str, kind: str, *, download: bool, mime: str = ""
) -> str:
    disposition = (
        "attachment"
        if (download or kind not in {"pdf", "image", "text", "markdown"} or mime == "text/html")
        else "inline"
    )
    ext = Path(filename).suffix
    safe_ascii_chars: list[str] = []
    for ch in filename:
        code = ord(ch)
        if 32 <= code <= 126 and ch not in {'"', "\\", ";", "/"}:
            safe_ascii_chars.append(ch)
        else:
            safe_ascii_chars.append("_")
    ascii_fallback = "".join(safe_ascii_chars).strip()
    if not ascii_fallback or set(ascii_fallback.replace(ext, "")) <= {"_", " "}:
        ascii_fallback = f"source{ext}"
    encoded = quote(filename, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


def _parse_single_byte_range(
    range_header: str | None, file_size: int
) -> tuple[int, int] | Literal["unsatisfiable"] | None:
    if not range_header:
        return None
    raw = range_header.strip()
    if not raw.lower().startswith("bytes="):
        return None
    spec = raw[6:].strip()
    if not spec or "," in spec:
        return None
    start_str, sep, end_str = spec.partition("-")
    if not sep:
        return None
    start_str = start_str.strip()
    end_str = end_str.strip()
    if not start_str and not end_str:
        return None

    if not start_str:
        if not end_str.isdigit():
            return None
        suffix_len = int(end_str)
        if suffix_len <= 0 or file_size <= 0:
            return "unsatisfiable"
        start = max(0, file_size - suffix_len)
        return start, file_size - 1

    if not start_str.isdigit():
        return None
    start = int(start_str)
    if start >= file_size:
        return "unsatisfiable"

    if not end_str:
        return start, file_size - 1
    if not end_str.isdigit():
        return None
    end = int(end_str)
    if end < start:
        return "unsatisfiable"
    return start, min(end, file_size - 1)


def _stream_open_file(handle, length: int) -> Iterator[bytes]:
    remaining = length
    try:
        while remaining > 0:
            chunk = handle.read(min(COPY_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        with suppress(OSError):
            handle.close()


@router.get(
    "/notebooks/{notebook_id}/source-folders",
    response_model=list[SourceFolderResponse],
)
def list_source_folders(
    notebook_id: UUID,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[SourceFolderResponse]:
    """List source folders owned by an active notebook."""
    nb_id = str(notebook_id)
    index_service = getattr(request.app.state, "index_service", None)
    sync_unsynced_notes_for_notebook(store, nb_id, index_service=index_service)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        rows = conn.execute(
            "SELECT id, notebook_id, name, system_kind, sort_order, created_at, updated_at "
            "FROM source_folders WHERE notebook_id = ? "
            "ORDER BY sort_order ASC, created_at ASC, id ASC",
            (nb_id,),
        ).fetchall()
    return [row_to_source_folder_response(row) for row in rows]


@router.post(
    "/notebooks/{notebook_id}/source-folders",
    status_code=201,
    response_model=SourceFolderResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def create_source_folder(
    notebook_id: UUID,
    payload: SourceFolderCreate,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceFolderResponse:
    """Create a user-defined source folder inside an active notebook."""
    nb_id = str(notebook_id)
    folder_id = str(uuid.uuid4())
    now = utc_now()
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        dup = conn.execute(
            "SELECT 1 FROM source_folders WHERE notebook_id = ? AND name = ?",
            (nb_id, payload.name),
        ).fetchone()
        if dup is not None:
            raise WorkspaceError(409, "duplicate_folder", "当前课程已存在同名文件夹。")
        max_order_row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) AS max_order "
            "FROM source_folders WHERE notebook_id = ?",
            (nb_id,),
        ).fetchone()
        next_order = max(0, int(max_order_row["max_order"])) + 1
        try:
            conn.execute(
                "INSERT INTO source_folders "
                "(id, notebook_id, name, system_kind, sort_order, created_at, updated_at) "
                "VALUES (?, ?, ?, NULL, ?, ?, ?)",
                (folder_id, nb_id, payload.name, next_order, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise WorkspaceError(
                409, "duplicate_folder", "当前课程已存在同名文件夹。"
            ) from exc
        row = require_source_folder(conn, nb_id, folder_id)
    return row_to_source_folder_response(row)


@router.patch(
    "/notebooks/{notebook_id}/source-folders/{folder_id}",
    response_model=SourceFolderResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def update_source_folder(
    notebook_id: UUID,
    folder_id: UUID,
    payload: SourceFolderUpdate,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceFolderResponse:
    """Rename an existing source folder."""
    nb_id = str(notebook_id)
    fld_id = str(folder_id)
    now = utc_now()
    with store.transaction(write=True) as conn:
        existing = require_source_folder(conn, nb_id, fld_id)
        if existing["system_kind"] in ("notes", "supplementary"):
            label = "笔记" if existing["system_kind"] == "notes" else "补充资料"
            raise WorkspaceError(
                409, "system_folder_protected", f"「{label}」为系统特殊文件夹，暂不支持重命名。"
            )
        dup = conn.execute(
            "SELECT 1 FROM source_folders WHERE notebook_id = ? AND name = ? AND id != ?",
            (nb_id, payload.name, fld_id),
        ).fetchone()
        if dup is not None:
            raise WorkspaceError(409, "duplicate_folder", "当前课程已存在同名文件夹。")
        try:
            conn.execute(
                "UPDATE source_folders SET name = ?, updated_at = ? "
                "WHERE id = ? AND notebook_id = ?",
                (payload.name, now, fld_id, nb_id),
            )
        except sqlite3.IntegrityError as exc:
            raise WorkspaceError(
                409, "duplicate_folder", "当前课程已存在同名文件夹。"
            ) from exc
        row = require_source_folder(conn, nb_id, fld_id)
    return row_to_source_folder_response(row)


@router.delete(
    "/notebooks/{notebook_id}/source-folders/{folder_id}",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def delete_source_folder(
    notebook_id: UUID,
    folder_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Delete a custom folder; files inside safely return to root (folder_id = NULL)."""
    nb_id = str(notebook_id)
    fld_id = str(folder_id)
    with store.transaction(write=True) as conn:
        existing = require_source_folder(conn, nb_id, fld_id)
        if existing["system_kind"] in ("notes", "supplementary"):
            label = "笔记" if existing["system_kind"] == "notes" else "补充资料"
            raise WorkspaceError(
                409, "system_folder_protected", f"「{label}」为系统特殊文件夹，不可删除。"
            )
        conn.execute(
            "UPDATE sources SET folder_id = NULL WHERE notebook_id = ? AND folder_id = ?",
            (nb_id, fld_id),
        )
        conn.execute(
            "DELETE FROM source_folders WHERE id = ? AND notebook_id = ?",
            (fld_id, nb_id),
        )
    return Response(status_code=204)


@router.post(
    "/notebooks/{notebook_id}/sources/move",
    response_model=MoveSourcesResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def move_sources(
    notebook_id: UUID,
    payload: MoveSourcesPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> MoveSourcesResponse:
    """Move one or more course sources into a target folder (or root when folder_id is null)."""
    nb_id = str(notebook_id)
    target_folder_id = str(payload.folder_id) if payload.folder_id is not None else None
    unique_ids = list(dict.fromkeys(str(sid) for sid in payload.source_ids))

    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        if target_folder_id is not None:
            require_source_folder(conn, nb_id, target_folder_id)
        placeholders = ",".join("?" for _ in unique_ids)
        owned = conn.execute(
            f"SELECT id FROM sources WHERE notebook_id = ? AND id IN ({placeholders})",
            [nb_id, *unique_ids],
        ).fetchall()
        if len(owned) != len(unique_ids):
            raise WorkspaceError(404, "not_found", "部分所选资料不存在或不属于当前课程。")
        conn.execute(
            f"UPDATE sources SET folder_id = ? WHERE notebook_id = ? AND id IN ({placeholders})",
            [target_folder_id, nb_id, *unique_ids],
        )
    return MoveSourcesResponse(moved_count=len(unique_ids), folder_id=target_folder_id)


@router.get("/notebooks/{notebook_id}/sources", response_model=list[IndexedSourceResponse])
def list_sources(
    notebook_id: UUID,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[IndexedSourceResponse]:
    """List sources owned by an active notebook in stable newest-first order."""
    nb_id = str(notebook_id)
    index_service = getattr(request.app.state, "index_service", None)
    sync_unsynced_notes_for_notebook(store, nb_id, index_service=index_service)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        rows = conn.execute(
            "WITH pdf_progress AS ("
            "  SELECT source_id, source_version, MAX(last_page) AS processed_pages, MAX(total_pages) AS total_pages "
            "  FROM source_mineru_pdf_parts WHERE notebook_id = ? GROUP BY source_id, source_version"
            ") "
            f"SELECT s.id, s.notebook_id, s.filename, s.storage_key, s.mime, s.size, s.sha256, "
            f"       s.created_at, s.version, "
            f"       CASE "
            f"           WHEN j.source_id IS NOT NULL "
            f"            AND {_INDEXABLE_SOURCE_SQL} "
            f"           THEN 'indexing' "
            f"           ELSE s.index_status "
            f"       END AS index_status, "
            f"       s.kind, s.folder_id, s.note_id, s.forge_provenance_json, p.parser_id AS index_parser, "
            f"       CASE WHEN json_valid(p.detail_json) THEN json_extract(p.detail_json, '$.fallback') END "
            f"         AS index_fallback, "
            f"       CASE WHEN json_valid(p.detail_json) THEN json_extract(p.detail_json, '$.image_method') END "
            f"         AS index_image_method, "
            f"       CASE WHEN json_valid(p.detail_json) THEN json_extract(p.detail_json, '$.segmented_pdf_pages') END "
            f"         AS indexed_pdf_pages, "
            f"       pdf_progress.processed_pages, pdf_progress.total_pages "
            f"FROM sources AS s "
            f"LEFT JOIN source_index_jobs AS j "
            f"  ON j.source_id = s.id "
            f" AND j.notebook_id = s.notebook_id "
            f" AND j.source_version = s.version "
            f"LEFT JOIN source_parse_meta AS p ON p.source_id = s.id "
            f" AND p.notebook_id = s.notebook_id AND p.source_version = s.version "
            f"LEFT JOIN pdf_progress ON pdf_progress.source_id = s.id AND pdf_progress.source_version = s.version "
            f"WHERE s.notebook_id = ? AND {OBSIDIAN_SOURCE_VISIBLE_SQL} "
            f"ORDER BY s.created_at DESC, s.id ASC",
            (nb_id, nb_id),
        ).fetchall()
        obsidian_links_map: dict[str, dict[str, Any]] = {}
        try:
            obs_rows = conn.execute(
                "SELECT l.source_id, l.vault_id, l.rel_path, v.name AS vault_name "
                "FROM obsidian_live_links l "
                "JOIN obsidian_vaults v ON v.id = l.vault_id "
                "WHERE l.notebook_id = ?",
                (nb_id,),
            ).fetchall()
            from ..cloud.policy import CLOUD
            if obs_rows and not CLOUD:
                from .obsidian.vault_fs import build_obsidian_open_uri

                for orow in obs_rows:
                    vname = str(orow["vault_name"])
                    rpath = str(orow["rel_path"])
                    obsidian_links_map[str(orow["source_id"])] = {
                        "vault_id": str(orow["vault_id"]),
                        "vault_name": vname,
                        "rel_path": rpath,
                        "obsidian_uri": build_obsidian_open_uri(vname, rpath),
                    }
        except sqlite3.OperationalError:
            obsidian_links_map = {}
    items = []
    office_rows: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        storage_key = data.pop("storage_key", None)
        if data["kind"] in ("document", "presentation") and storage_key:
            office_rows.append(
                {
                    "id": data["id"],
                    "notebook_id": data["notebook_id"],
                    "filename": data["filename"],
                    "kind": data["kind"],
                    "version": data["version"],
                    "sha256": data["sha256"],
                    "storage_key": storage_key,
                }
            )
        data["forge_provenance"] = json.loads(data.pop("forge_provenance_json") or "null")
        if data["id"] in obsidian_links_map:
            data["obsidian_link"] = obsidian_links_map[data["id"]]
        indexed = data.pop("indexed_pdf_pages")
        processed = data.pop("processed_pages")
        total = data.pop("total_pages")
        if total is not None:
            data["index_pdf_progress"] = PdfIndexProgress(processed_pages=processed, total_pages=total)
        elif indexed is not None:
            data["index_pdf_progress"] = PdfIndexProgress(processed_pages=indexed, total_pages=indexed)
        items.append(IndexedSourceResponse(**data))
    if office_rows:
        from .office_preview import schedule_notebook_office_prerender

        schedule_notebook_office_prerender(store, office_rows)
    return items


@router.post(
    "/notebooks/{notebook_id}/sources",
    status_code=201,
    response_model=SourceResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def upload_source(
    notebook_id: UUID,
    request: Request,
    response: Response,
    folder_id: UUID | None = Query(default=None),
    folder_kind: Literal["supplementary"] | None = Query(default=None),
    dedupe_reuse: bool = Query(default=False),
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceResponse:
    """Stream, validate, deduplicate, and atomically ingest a single course source."""
    nb_id = str(notebook_id)
    target_folder_id = str(folder_id) if folder_id is not None else None
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        if target_folder_id is not None:
            require_source_folder(conn, nb_id, target_folder_id)

    try:
        initial_free = store.usable_free_bytes()
    except OSError as exc:
        raise WorkspaceError(
            500, "storage_unavailable", "无法检查工作区磁盘空间。"
        ) from exc
    if initial_free < UPLOAD_HEADROOM_BYTES:
        raise WorkspaceError(
            409, "insufficient_space", "工作区磁盘剩余空间不足，无法导入文件。"
        )

    staged_path, filename, spec, size, sha256 = await _parse_single_file_upload(
        request, store, initial_free
    )
    return await _ingest_staged_source(
        store, request, response, nb_id, staged_path, filename, spec, size, sha256,
        target_folder_id=target_folder_id, folder_kind=folder_kind, dedupe_reuse=dedupe_reuse,
    )


async def ingest_forge_snapshot(
    store: WorkspaceStore,
    request: Request,
    response: Response,
    notebook_id: str,
    title: str,
    markdown: str,
    provenance: dict[str, Any],
) -> SourceResponse:
    """Publish an immutable Markdown rendition through the normal source pipeline."""
    marker = hashlib.sha256(json.dumps(provenance, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    data = f"{markdown.rstrip()}\n\n<!-- Forge snapshot {marker} -->\n".encode("utf-8")
    if store.max_upload_bytes is not None and len(data) > store.max_upload_bytes:
        raise WorkspaceError(413, "payload_too_large", "Forge 来源快照超过工作区文件大小限制。")
    store.staging.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=store.staging, suffix=".upload", delete=False) as handle:
        staged = Path(handle.name)
        try:
            handle.write(data)
        except OSError:
            handle.close()
            staged.unlink(missing_ok=True)
            raise
    return await _ingest_staged_source(
        store, request, response, notebook_id, staged, build_note_source_filename(f"Forge 生成 · {title}"),
        APPROVED_FORMATS[".md"], len(data), hashlib.sha256(data).hexdigest(),
        dedupe_reuse=True, provenance=provenance,
    )


async def _ingest_staged_source(
    store: WorkspaceStore,
    request: Request,
    response: Response,
    nb_id: str,
    staged_path: Path,
    filename: str,
    spec: FormatSpec,
    size: int,
    sha256: str,
    *,
    target_folder_id: str | None = None,
    folder_kind: str | None = None,
    dedupe_reuse: bool = False,
    provenance: dict[str, Any] | None = None,
) -> SourceResponse:
    published_path: Path | None = None
    upload_marker: Path | None = None
    created_parent_dir: Path | None = None
    committed = False
    index_service = getattr(request.app.state, "index_service", None)
    should_auto_index = index_service is not None and is_indexable_source(
        spec.kind, filename=filename, mime=spec.mime
    )

    try:
        await run_in_threadpool(validate_source_file, staged_path, spec)

        try:
            current_free = store.usable_free_bytes()
        except OSError as exc:
            raise WorkspaceError(
                500, "storage_unavailable", "无法检查工作区磁盘空间。"
            ) from exc
        if current_free < UPLOAD_HEADROOM_BYTES:
            raise WorkspaceError(
                409, "insufficient_space", "工作区磁盘剩余空间不足，无法完成导入。"
            )

        source_id = str(uuid.uuid4())
        created_at = utc_now()
        storage_key = f"{nb_id}/{source_id}{spec.extension}"
        target_path = _resolve_storage_path(store, storage_key)
        index_status = initial_index_status(
            spec.kind, filename=filename, mime=spec.mime
        )

        reused_response: SourceResponse | None = None
        notify_reused = False
        with store.transaction(write=True) as conn:
            require_notebook(conn, nb_id)
            if target_folder_id is None and folder_kind == "supplementary":
                target_folder_id = ensure_system_folder(
                    conn,
                    nb_id,
                    system_kind="supplementary",
                    default_name="补充资料",
                    sort_order=-5,
                )
            elif target_folder_id is not None:
                require_source_folder(conn, nb_id, target_folder_id)

            duplicate = conn.execute(
                "SELECT id, notebook_id, filename, storage_key, mime, size, sha256, "
                "created_at, version, index_status, kind, folder_id, note_id, forge_provenance_json "
                "FROM sources WHERE notebook_id = ? AND sha256 = ?",
                (nb_id, sha256),
            ).fetchone()
            if duplicate is not None:
                if not dedupe_reuse:
                    raise WorkspaceError(
                        409, "duplicate_source", "当前课程已存在相同内容的资料。"
                    )
                existing_status = str(duplicate["index_status"])
                if (
                    should_auto_index
                    and existing_status in ("not_indexed", "failed")
                ):
                    conn.execute(
                        "INSERT INTO source_index_jobs "
                        "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                        "VALUES (?, ?, ?, 'queued', ?, ?) "
                        "ON CONFLICT(source_id) DO NOTHING",
                        (
                            duplicate["id"],
                            nb_id,
                            int(duplicate["version"]),
                            created_at,
                            created_at,
                        ),
                    )
                    notify_reused = True
                reused_response = row_to_source_response(duplicate)
                if provenance and reused_response.forge_provenance is None:
                    conn.execute(
                        "UPDATE sources SET forge_provenance_json = ? WHERE id = ? AND notebook_id = ?",
                        (json.dumps(provenance, ensure_ascii=False), duplicate["id"], nb_id),
                    )
                    reused_response = reused_response.model_copy(update={"forge_provenance": provenance})
                if notify_reused:
                    reused_response = reused_response.model_copy(
                        update={"index_status": "indexing"}
                    )
            else:
                try:
                    conn.execute(
                        "INSERT INTO sources "
                        "(id, notebook_id, filename, storage_key, mime, size, sha256, "
                        "created_at, version, index_status, kind, folder_id, forge_provenance_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            source_id,
                            nb_id,
                            filename,
                            storage_key,
                            spec.mime,
                            size,
                            sha256,
                            created_at,
                            1,
                            index_status,
                            spec.kind,
                            target_folder_id,
                            json.dumps(provenance, ensure_ascii=False) if provenance else None,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise WorkspaceError(
                        409, "duplicate_source", "当前课程已存在相同内容的资料。"
                    ) from exc

                if should_auto_index:
                    conn.execute(
                        "INSERT INTO source_index_jobs "
                        "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                        "VALUES (?, ?, 1, 'queued', ?, ?) "
                        "ON CONFLICT(source_id) DO NOTHING",
                        (source_id, nb_id, created_at, created_at),
                    )

                if not target_path.parent.exists():
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    created_parent_dir = target_path.parent
                # The rename and SQLite commit cannot be atomic together. Record the
                # verified upload while holding the same writer lock as recovery.
                if target_path.exists() or target_path.is_symlink():
                    raise WorkspaceError(409, "source_path_conflict", "原件位置已占用，请重新导入。")
                marker = store.staging / f"upload-{UUID(source_id).hex}.pending"
                with marker.open("x", encoding="ascii") as journal:
                    upload_marker = marker
                    journal.write(f"{nb_id}\n{source_id}\n{spec.extension}\n{sha256}\n")
                    journal.flush()
                    os.fsync(journal.fileno())
                staged_path.replace(target_path)
                published_path = target_path

        if reused_response is not None:
            if notify_reused and index_service is not None:
                index_service.notify()
            response.status_code = 200
            return reused_response

        committed = True
        if should_auto_index:
            index_service.notify()

        if (
            published_path is not None
            and spec.kind in ("document", "presentation")
            and spec.extension != ".epub"
        ):
            from .office_preview import schedule_office_preview_prerender

            schedule_office_preview_prerender(
                store,
                {
                    "id": source_id,
                    "notebook_id": nb_id,
                    "filename": filename,
                    "kind": spec.kind,
                    "version": 1,
                    "sha256": sha256,
                },
                published_path,
            )

        return SourceResponse(
            id=source_id,
            notebook_id=nb_id,
            filename=filename,
            mime=spec.mime,
            size=size,
            sha256=sha256,
            created_at=created_at,
            version=1,
            index_status="indexing" if should_auto_index else index_status,
            kind=spec.kind,
            folder_id=target_folder_id,
            note_id=None,
            forge_provenance=provenance,
        )
    finally:
        # Keep the marker for recovery when removing a rolled-back copy fails.
        with suppress(OSError):
            if not committed and published_path is not None:
                published_path.unlink(missing_ok=True)
            if upload_marker is not None:
                upload_marker.unlink(missing_ok=True)
        if not committed and created_parent_dir is not None:
            with suppress(OSError):
                created_parent_dir.rmdir()
        with suppress(OSError):
            staged_path.unlink(missing_ok=True)


@router.delete(
    "/notebooks/{notebook_id}/sources/{source_id}",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def delete_source(
    background_tasks: BackgroundTasks,
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Commit durable logical deletion first, then idempotently clean up managed files."""
    nb_id = str(notebook_id)
    src_id = str(source_id)

    with store.transaction(write=True) as conn:
        row = require_source(conn, nb_id, src_id)
        storage_key = str(row["storage_key"])
        linked_note_id = row["note_id"]
        _validate_managed_original_path(store, storage_key)
        _resolve_preview_source_dir(store, nb_id, src_id)

        cursor = conn.execute(
            "DELETE FROM sources WHERE id = ? AND notebook_id = ?",
            (src_id, nb_id),
        )
        if cursor.rowcount != 1:
            raise WorkspaceError(404, "not_found", "资料不存在或不属于当前课程。")

        if linked_note_id:
            conn.execute(
                "DELETE FROM notes WHERE id = ? AND notebook_id = ?",
                (str(linked_note_id), nb_id),
            )

        conn.execute(
            "INSERT INTO source_cleanup_jobs (source_id, notebook_id, storage_key, created_at) "
            "VALUES (?, ?, ?, ?)",
            (src_id, nb_id, storage_key, utc_now()),
        )

    # Pass no connection or request lease across the response boundary.
    background_tasks.add_task(
        _after_delete, request.app.state.workspace, store.root,
        getattr(request.app.state, "index_service", None), src_id, nb_id, storage_key,
    )
    return Response(status_code=204)


def _after_delete(manager: WorkspaceManager, root: Path, index_service, src_id, nb_id, storage_key):
    # A failed cleanup (including migration in progress) leaves the durable
    # job for IndexQueueService. Never follow a switched workspace.
    with suppress(Exception):
        with manager.lease() as current:
            if current.root == root:
                cleanup_deleted_source_artifacts(
                    current, source_id=src_id, notebook_id=nb_id, storage_key=storage_key,
                )
    if index_service is not None:
        with suppress(Exception):
            index_service.notify()


def canvas_unchanged(request: Request, path: Path, headers: dict[str, str]) -> bool:
    scope = request.headers.get("x-exam-reader")
    if not scope or request.method != "GET":
        return False
    stat = path.stat()
    version = f"{scope}:{request.url.path}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}"
    headers["ETag"] = 'W/"' + hashlib.sha256(version.encode()).hexdigest() + '"'
    return request.headers.get("if-none-match") == headers["ETag"]


def is_canvas_preview_request(request: Request) -> bool:
    """Return True only when the in-app PDF canvas reader explicitly negotiates canvas stream mode."""
    return (
        request.headers.get(PDF_CANVAS_PREVIEW_HEADER, "").strip().lower()
        == PDF_CANVAS_PREVIEW_VALUE
    )


def _serve_source_file(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    *,
    download: bool,
    store: WorkspaceStore,
) -> Response:
    """Serve verified original source bytes, supporting HTTP Range and canvas preview negotiation for PDFs."""
    with store.transaction(write=False) as conn:
        row = require_source(conn, notebook_id, source_id)
        file_path = source_path(store, row)

    if not file_path.is_file():
        raise WorkspaceError(404, "not_found", "资料原件文件不存在或已丢失。")

    try:
        file_size = file_path.stat().st_size
    except OSError as exc:
        raise WorkspaceError(
            500, "storage_unavailable", "无法读取资料原件文件。"
        ) from exc

    kind = row["kind"]
    negotiates_pdf_preview = kind == "pdf" and not download
    canvas_preview = negotiates_pdf_preview and is_canvas_preview_request(request)

    headers: dict[str, str] = {
        "Accept-Ranges": "bytes" if kind == "pdf" else "none",
        "X-Content-Type-Options": "nosniff",
    }
    if negotiates_pdf_preview:
        headers["Vary"] = PDF_CANVAS_PREVIEW_HEADER

    if canvas_preview:
        media_type = PDF_CANVAS_PREVIEW_MIME
        headers["Cache-Control"] = "no-store"
        if canvas_unchanged(request, file_path, headers):
            return Response(status_code=304, headers=headers)
    else:
        media_type = _response_content_type(row["mime"])
        headers["Content-Disposition"] = _build_content_disposition(
            row["filename"], kind, download=download, mime=str(row["mime"])
        )

    range_spec = None
    if kind == "pdf":
        range_spec = _parse_single_byte_range(request.headers.get("range"), file_size)
        if range_spec == "unsatisfiable":
            err_headers = {
                "Content-Range": f"bytes */{file_size}",
                "Accept-Ranges": "bytes",
                "X-Content-Type-Options": "nosniff",
            }
            if negotiates_pdf_preview:
                err_headers["Vary"] = PDF_CANVAS_PREVIEW_HEADER
            if canvas_preview:
                err_headers["Cache-Control"] = "no-store"
            return Response(status_code=416, headers=err_headers)

    if range_spec is not None:
        start, end = range_spec
        length = end - start + 1
        status_code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    else:
        start = 0
        length = file_size
        status_code = 200

    headers["Content-Length"] = str(length)
    if request.method == "HEAD":
        return Response(
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )

    if length <= 2 * 1024 * 1024:
        try:
            with file_path.open("rb") as handle:
                if start > 0:
                    handle.seek(start)
                payload = handle.read(length)
        except OSError as exc:
            raise WorkspaceError(
                500, "storage_unavailable", "无法打开资料原件文件。"
            ) from exc
        return Response(
            content=payload,
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )

    handle = None
    try:
        handle = file_path.open("rb")
        if start > 0:
            handle.seek(start)
    except OSError as exc:
        if handle is not None:
            handle.close()
        raise WorkspaceError(
            500, "storage_unavailable", "无法打开资料原件文件。"
        ) from exc

    return StreamingResponse(
        _stream_open_file(handle, length),
        status_code=status_code,
        media_type=media_type,
        headers=headers,
        background=BackgroundTask(handle.close),
    )


@router.get("/notebooks/{notebook_id}/sources/{source_id}/file")
def get_source_file(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    download: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Serve the verified original source bytes, supporting HTTP Range for PDFs."""
    return _serve_source_file(
        notebook_id, source_id, request, download=download, store=store
    )


@router.head(
    "/notebooks/{notebook_id}/sources/{source_id}/file",
    include_in_schema=False,
)
def head_source_file(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    download: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Serve verified source file headers without body for HEAD requests."""
    return _serve_source_file(
        notebook_id, source_id, request, download=download, store=store
    )


@router.api_route(
    "/notebooks/{notebook_id}/sources/{source_id}/assets/{asset_id}",
    methods=["GET", "HEAD"],
)
def get_source_evidence_asset(
    notebook_id: UUID,
    source_id: UUID,
    asset_id: str,
    request: Request,
    version: int | None = Query(default=None, ge=1),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Serve a verified, notebook-scoped, version-checked embedded raster evidence image."""
    if not ASSET_ID_RE.fullmatch(asset_id):
        raise WorkspaceError(404, "not_found", "证据图像资源不存在。")

    nb_id = str(notebook_id)
    src_id = str(source_id)
    with store.transaction(write=False) as conn:
        source_row = require_source(conn, nb_id, src_id)
        current_version = int(source_row["version"])
        if version is not None and current_version != version:
            raise WorkspaceError(
                409,
                "version_mismatch",
                f"当前资料版本（v{current_version}）与引用版本（v{version}）不一致。",
            )
        asset_row = conn.execute(
            "SELECT part_path, mime, sha256 "
            "FROM source_evidence_assets "
            "WHERE notebook_id = ? AND source_id = ? "
            "  AND source_version = ? AND index_version = ? AND asset_id = ?",
            (nb_id, src_id, current_version, INDEX_VERSION, asset_id),
        ).fetchone()
        if asset_row is None:
            raise WorkspaceError(404, "not_found", "未找到对应的证据图像资源。")
        file_path = source_path(store, source_row)

    if not file_path.is_file():
        raise WorkspaceError(404, "not_found", "资料原件文件不存在或已丢失。")

    asset_bytes, verified_mime = read_verified_ooxml_asset(
        file_path,
        part_path=str(asset_row["part_path"]),
        expected_sha256=str(asset_row["sha256"]),
        expected_mime=str(asset_row["mime"]),
    )
    ext = _ASSET_EXT_BY_MIME[verified_mime]
    headers = {
        "Content-Disposition": f'inline; filename="{asset_id}{ext}"',
        "Content-Length": str(len(asset_bytes)),
        "X-Content-Type-Options": "nosniff",
    }
    if request.method == "HEAD":
        return Response(status_code=200, media_type=verified_mime, headers=headers)
    return Response(content=asset_bytes, media_type=verified_mime, headers=headers)


class RenameWorkspaceSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_name: StrictStr
    filename: StrictStr


@router.patch(
    "/notebooks/{notebook_id}/sources/{source_id}",
    response_model=SourceResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def rename_workspace_source(
    notebook_id: UUID, source_id: UUID, payload: RenameWorkspaceSource,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceResponse:
    """Rename display metadata only. Keep the content version and all citations valid."""
    filename, _ = validate_windows_filename(payload.filename)
    nb_id, src_id = str(notebook_id), str(source_id)
    with store.transaction(write=True) as conn:
        row = require_source(conn, nb_id, src_id)
        if row["note_id"] or row["forge_provenance_json"] or conn.execute(
            "SELECT 1 FROM obsidian_live_links WHERE notebook_id=? AND source_id=?", (nb_id, src_id)
        ).fetchone():
            raise WorkspaceError(409, "linked_source", "请在原始笔记或关联应用中改名。")
        if row["filename"] != payload.expected_name:
            raise WorkspaceError(409, "stale_name", "资料名已变化，请刷新后重试。")
        if Path(filename).suffix.lower() != Path(row["filename"]).suffix.lower():
            raise WorkspaceError(422, "invalid_input", "请保留原扩展名。")
        if conn.execute(
            "SELECT 1 FROM sources WHERE notebook_id=? AND id<>? AND folder_id IS ? AND filename=? COLLATE NOCASE",
            (nb_id, src_id, row["folder_id"], filename),
        ).fetchone():
            raise WorkspaceError(409, "duplicate_name", "当前目录已有同名资料。")
        conn.execute("UPDATE sources SET filename=? WHERE notebook_id=? AND id=?", (filename, nb_id, src_id))
        return row_to_source_response(require_source(conn, nb_id, src_id))


class SourceContentUpdateRequest(BaseModel):
    """Update editable text/markdown source copy inside workspace (does not touch user's local file)."""

    model_config = ConfigDict(extra="forbid")

    content: StrictStr
    expected_version: int | None = Field(default=None, strict=True, ge=1)


@router.put(
    "/notebooks/{notebook_id}/sources/{source_id}/content",
    response_model=SourceResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def update_source_content(
    notebook_id: UUID,
    source_id: UUID,
    payload: SourceContentUpdateRequest,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceResponse:
    """Edit workspace copy of a Markdown or plain-text source and trigger re-indexing."""
    if "\x00" in payload.content:
        raise WorkspaceError(422, "invalid_content", "文本内容不能包含空字符。")
    raw_bytes = payload.content.encode("utf-8")
    if len(raw_bytes) > 4 * 1024 * 1024:
        raise WorkspaceError(413, "payload_too_large", "编辑后的文本体积超过 4 MiB 上限。")

    nb_id = str(notebook_id)
    src_id = str(source_id)
    index_service = getattr(request.app.state, "index_service", None)
    new_sha = hashlib.sha256(raw_bytes).hexdigest()
    new_size = len(raw_bytes)
    now = utc_now()
    should_notify = False

    with source_file_transaction(store) as (conn, new_files):
        row = require_source(conn, nb_id, src_id)
        try:
            is_obsidian = conn.execute(
                "SELECT 1 FROM obsidian_live_links WHERE source_id = ? AND notebook_id = ? LIMIT 1",
                (src_id, nb_id),
            ).fetchone()
        except sqlite3.OperationalError:
            is_obsidian = None
        if is_obsidian is not None:
            raise WorkspaceError(
                409,
                "obsidian_source_readonly",
                "此来源挂载自本地 Obsidian 笔记库（只读活来源），请在 Obsidian 中编辑原稿后刷新同步。",
            )
        if row["forge_provenance_json"] is not None:
            raise WorkspaceError(409, "forge_source_immutable", "Forge 来源是固定版本的快照。请从成果发布新版本。")
        if str(row["kind"]) not in ("markdown", "text"):
            raise WorkspaceError(
                415,
                "not_editable_kind",
                "仅支持直接编辑 Markdown 或纯文本（.md / .txt）类型的已上传资料。",
            )
        if row["note_id"]:
            new_sha = _note_source_hash(str(row["note_id"]), new_sha)
        if payload.expected_version is not None and payload.expected_version != int(row["version"]):
            raise WorkspaceError(
                409, "source_conflict",
                "资料已有更新，未覆盖新版。请先复制当前草稿，再刷新页面核对新版。",
            )
        old_key = str(row["storage_key"])
        _validate_managed_original_path(store, old_key)
        if conn.execute(
            "SELECT 1 FROM sources WHERE notebook_id = ? AND sha256 = ? AND id != ?",
            (nb_id, new_sha, src_id),
        ).fetchone():
            raise WorkspaceError(409, "duplicate_source", "当前课程已存在相同内容的资料。")

        # Publish a fresh managed file. The current copy remains readable until the DB commits.
        suffix = ".md" if row["kind"] == "markdown" else ".txt"
        new_key, _ = _write_managed_source_copy(
            store, new_files, notebook_id=nb_id, source_id=src_id, suffix=suffix, raw=raw_bytes,
        )

        next_version = int(row["version"]) + 1
        conn.execute(
            "UPDATE sources "
            "SET storage_key = ?, size = ?, sha256 = ?, version = ?, index_status = 'not_indexed' "
            "WHERE id = ? AND notebook_id = ?",
            (new_key, new_size, new_sha, next_version, src_id, nb_id),
        )
        conn.execute("INSERT INTO superseded_source_files (storage_key) VALUES (?)", (old_key,))
        # Keep mirrored course note in sync if this source originated from a note
        if row["note_id"]:
            conn.execute(
                "UPDATE notes SET markdown = ?, updated_at = ? WHERE id = ? AND notebook_id = ?",
                (payload.content, now, str(row["note_id"]), nb_id),
            )
        if index_service is not None:
            conn.execute(
                "INSERT INTO source_index_jobs "
                "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                "VALUES (?, ?, ?, 'queued', ?, ?) "
                "ON CONFLICT(source_id) DO UPDATE SET "
                "source_version = excluded.source_version, "
                "state = 'queued', "
                "updated_at = excluded.updated_at",
                (src_id, nb_id, next_version, now, now),
            )
            should_notify = True

        updated = require_source(conn, nb_id, src_id)

    if should_notify and index_service is not None and hasattr(index_service, "notify"):
        index_service.notify()

    return row_to_source_response(updated)


def _count_outline_nodes(outline_payload: Any) -> int:
    if isinstance(outline_payload, list):
        total = 0
        for item in outline_payload:
            total += 1
            if isinstance(item, dict) and isinstance(item.get("children"), list):
                total += _count_outline_nodes(item["children"])
        return total
    if isinstance(outline_payload, dict):
        nodes = outline_payload.get("nodes") or outline_payload.get("items") or outline_payload.get("children")
        if isinstance(nodes, list):
            return _count_outline_nodes(nodes)
    return 0


def _summarize_chunk_coverage(locator_rows: list[str]) -> str | None:
    if not locator_rows:
        return None
    pdf_pages: set[int] = set()
    parsed_pages: set[int] = set()
    slides: set[int] = set()
    sheets: set[str] = set()
    max_line = 0
    docx_blocks: set[int] = set()
    image_count = 0

    for raw in locator_rows:
        try:
            loc = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(loc, dict):
            continue
        kind = loc.get("kind")
        if kind == "pdf" and isinstance(loc.get("page"), int):
            pdf_pages.add(loc["page"])
        elif kind == "parsed" and isinstance(loc.get("page"), int):
            parsed_pages.add(loc["page"])
        elif kind == "text" and isinstance(loc.get("line_end"), int):
            max_line = max(max_line, loc["line_end"])
        elif kind == "slide" and isinstance(loc.get("slide"), int):
            slides.add(loc["slide"])
        elif kind == "spreadsheet" and isinstance(loc.get("sheet"), str) and loc["sheet"]:
            sheets.add(loc["sheet"])
        elif kind == "docx" and isinstance(loc.get("block_index"), int):
            docx_blocks.add(loc["block_index"])
        elif kind == "image":
            image_count += 1

    if pdf_pages:
        return f"覆盖 {len(pdf_pages)} 页（第 {min(pdf_pages)}–{max(pdf_pages)} 页）"
    if parsed_pages:
        return f"解析 {len(parsed_pages)} 页（第 {min(parsed_pages)}–{max(parsed_pages)} 页）"
    if slides:
        return f"覆盖 {len(slides)} 页幻灯片"
    if sheets:
        return f"覆盖 {len(sheets)} 个工作表"
    if max_line > 0:
        return f"覆盖约 {max_line} 行文本"
    if docx_blocks:
        return f"覆盖 {len(docx_blocks)} 个文档块"
    if image_count > 0:
        return "单张图片内容"
    return None


@router.get(
    "/notebooks/{notebook_id}/sources/{source_id}/properties",
    response_model=SourcePropertiesResponse,
)
def get_source_properties(
    notebook_id: UUID,
    source_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourcePropertiesResponse:
    """Return Windows-style file metadata plus indexing/retrieval diagnostics for one source."""
    nb_id = str(notebook_id)
    src_id = str(source_id)

    with store.transaction(write=False) as conn:
        nb_row = require_notebook(conn, nb_id)
        row = require_source(conn, nb_id, src_id)
        source_version = int(row["version"])
        kind = str(row["kind"])
        filename = str(row["filename"])
        mime = str(row["mime"])
        storage_key = str(row["storage_key"])

        folder_name: str | None = None
        if row["folder_id"]:
            f_row = conn.execute(
                "SELECT name FROM source_folders WHERE id = ? AND notebook_id = ?",
                (str(row["folder_id"]), nb_id),
            ).fetchone()
            if f_row is not None:
                folder_name = str(f_row["name"])

        note_updated_at: str | None = None
        if row["note_id"]:
            n_row = conn.execute(
                "SELECT updated_at FROM notes WHERE id = ? AND notebook_id = ?",
                (str(row["note_id"]), nb_id),
            ).fetchone()
            if n_row is not None:
                note_updated_at = str(n_row["updated_at"])

        # Effective index status (accounts for active queue/running jobs)
        eff_status = str(row["index_status"])
        if is_indexable_source(kind, filename=filename, mime=mime):
            job_row = conn.execute(
                "SELECT 1 FROM source_index_jobs "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (src_id, nb_id, source_version),
            ).fetchone()
            if job_row is not None:
                eff_status = "indexing"

        # Parse meta (engine, fallback, image method, indexed_at)
        index_parser: str | None = None
        index_fallback = False
        index_fallback_reason: str | None = None
        index_image_method: str | None = None
        indexed_at: str | None = None
        indexed_pdf_pages: int | None = None
        with suppress(sqlite3.OperationalError):
            meta_row = conn.execute(
                "SELECT parser_id, detail_json, updated_at FROM source_parse_meta "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (src_id, nb_id, source_version),
            ).fetchone()
            if meta_row is not None:
                index_parser = str(meta_row["parser_id"]) if meta_row["parser_id"] else None
                indexed_at = str(meta_row["updated_at"]) if meta_row["updated_at"] else None
                try:
                    detail = json.loads(meta_row["detail_json"] or "{}")
                except (TypeError, ValueError):
                    detail = {}
                if isinstance(detail, dict):
                    index_fallback = bool(detail.get("fallback"))
                    raw_reason = (
                        detail.get("fallback_reason")
                        or detail.get("error")
                        or detail.get("reason")
                        or detail.get("fallback_detail")
                    )
                    if isinstance(raw_reason, str) and raw_reason.strip():
                        index_fallback_reason = raw_reason.strip()[:240]
                    raw_img_method = detail.get("image_method")
                    if isinstance(raw_img_method, str) and raw_img_method.strip():
                        index_image_method = raw_img_method.strip()
                    seg_pages = detail.get("segmented_pdf_pages")
                    if isinstance(seg_pages, int) and seg_pages > 0:
                        indexed_pdf_pages = seg_pages

        # Segmented PDF progress
        index_pdf_progress: PdfIndexProgress | None = None
        with suppress(sqlite3.OperationalError):
            prog_row = conn.execute(
                "SELECT MAX(last_page) AS processed_pages, MAX(total_pages) AS total_pages "
                "FROM source_mineru_pdf_parts "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (src_id, nb_id, source_version),
            ).fetchone()
            if prog_row is not None and prog_row["total_pages"] is not None:
                index_pdf_progress = PdfIndexProgress(
                    processed_pages=int(prog_row["processed_pages"] or 0),
                    total_pages=int(prog_row["total_pages"]),
                )
            elif indexed_pdf_pages is not None:
                index_pdf_progress = PdfIndexProgress(
                    processed_pages=indexed_pdf_pages,
                    total_pages=indexed_pdf_pages,
                )
        if (
            eff_status == "failed"
            and index_pdf_progress is not None
            and 0 < index_pdf_progress.processed_pages < index_pdf_progress.total_pages
        ):
            resume_note = (
                f"已完成 {index_pdf_progress.processed_pages}/{index_pdf_progress.total_pages} 页，"
                f"点击重试将从第 {index_pdf_progress.processed_pages + 1} 页继续。"
            )
            index_fallback_reason = (
                f"{index_fallback_reason}（{resume_note}）"
                if index_fallback_reason
                else resume_note
            )

        # Chunks aggregate & coverage
        chunk_count = 0
        total_chars = 0
        index_version_val: int | None = None
        locator_rows: list[str] = []
        chunk_agg = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(LENGTH(text)), 0) AS chars, MAX(index_version) AS iv "
            "FROM source_chunks "
            "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
            (src_id, nb_id, source_version),
        ).fetchone()
        if chunk_agg is not None:
            chunk_count = int(chunk_agg["cnt"] or 0)
            total_chars = int(chunk_agg["chars"] or 0)
            if chunk_agg["iv"] is not None:
                index_version_val = int(chunk_agg["iv"])
        if chunk_count > 0:
            loc_cur = conn.execute(
                "SELECT locator_json FROM source_chunks "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (src_id, nb_id, source_version),
            ).fetchall()
            locator_rows = [str(r["locator_json"]) for r in loc_cur]
        coverage_label = _summarize_chunk_coverage(locator_rows)

        # Embeddings aggregate
        embedding_count = 0
        embedding_model: str | None = None
        embedding_dim: int | None = None
        with suppress(sqlite3.OperationalError):
            emb_row = conn.execute(
                "SELECT COUNT(*) AS cnt, MAX(model_name) AS model_name, MAX(dim) AS dim "
                "FROM source_chunk_embeddings "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (src_id, nb_id, source_version),
            ).fetchone()
            if emb_row is not None and int(emb_row["cnt"] or 0) > 0:
                embedding_count = int(emb_row["cnt"])
                embedding_model = str(emb_row["model_name"]) if emb_row["model_name"] else None
                embedding_dim = int(emb_row["dim"]) if emb_row["dim"] is not None else None

        # Outline / PageIndex
        outline_node_count = 0
        toc_source: str | None = None
        with suppress(sqlite3.OperationalError):
            out_row = conn.execute(
                "SELECT outline_json, toc_source, node_count FROM source_outlines "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (src_id, nb_id, source_version),
            ).fetchone()
            if out_row is not None:
                raw_cnt = int(out_row["node_count"] or 0) if "node_count" in out_row.keys() else 0
                if raw_cnt > 0:
                    outline_node_count = raw_cnt
                elif out_row["outline_json"]:
                    with suppress(TypeError, ValueError):
                        outline_node_count = _count_outline_nodes(json.loads(out_row["outline_json"]))
                if "toc_source" in out_row.keys() and out_row["toc_source"]:
                    toc_source = str(out_row["toc_source"])

        # Multimodal evidence assets
        evidence_asset_count = 0
        with suppress(sqlite3.OperationalError):
            ev_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM source_evidence_assets "
                "WHERE source_id = ? AND notebook_id = ? AND source_version = ?",
                (src_id, nb_id, source_version),
            ).fetchone()
            if ev_row is not None:
                evidence_asset_count = int(ev_row["cnt"] or 0)

        file_path = source_path(store, row)

    file_exists = False
    file_mtime_iso: str | None = None
    with suppress(OSError):
        if file_path.is_file():
            file_exists = True
            st = file_path.stat()
            file_mtime_iso = (
                datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )

    modified_candidates = [
        ts for ts in (file_mtime_iso, note_updated_at, str(row["created_at"])) if ts
    ]
    modified_at = max(modified_candidates) if modified_candidates else str(row["created_at"])

    ext = Path(filename).suffix.lower()

    return SourcePropertiesResponse(
        id=src_id,
        notebook_id=nb_id,
        notebook_title=str(nb_row["title"]),
        filename=filename,
        extension=ext,
        kind=kind,  # type: ignore[arg-type]
        mime=mime,
        size=int(row["size"]),
        sha256=str(row["sha256"]),
        version=source_version,
        folder_id=str(row["folder_id"]) if row["folder_id"] else None,
        folder_name=folder_name,
        note_id=str(row["note_id"]) if row["note_id"] else None,
        created_at=str(row["created_at"]),
        modified_at=modified_at,
        indexed_at=indexed_at,
        storage_relative_path=storage_key,
        file_exists=file_exists,
        index_status=eff_status,  # type: ignore[arg-type]
        index_version=index_version_val if index_version_val is not None else (INDEX_VERSION if eff_status == "ready" else None),
        index_parser=index_parser,
        index_fallback=index_fallback,
        index_fallback_reason=index_fallback_reason,
        index_image_method=index_image_method,
        index_pdf_progress=index_pdf_progress,
        chunk_count=chunk_count,
        total_chars=total_chars,
        direct_read_eligible=bool(chunk_count > 0 and total_chars <= DIRECT_READ_MAX_CHARS),
        direct_read_max_chars=DIRECT_READ_MAX_CHARS,
        coverage_label=coverage_label,
        embedding_count=embedding_count,
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        outline_node_count=outline_node_count,
        toc_source=toc_source,
        evidence_asset_count=evidence_asset_count,
    )


class EpubChapterPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int
    chapter_id: str
    title: str
    markdown: str
    char_count: int


class EpubBookResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    source_version: int
    filename: str
    title: str
    author: str | None = None
    chapter_count: int
    chapters: list[EpubChapterPayload]


@router.get(
    "/notebooks/{notebook_id}/sources/{source_id}/epub-chapters",
    response_model=EpubBookResponse,
)
async def get_source_epub_chapters(
    notebook_id: UUID,
    source_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> EpubBookResponse:
    """Return structured Markdown chapters for an uploaded EPUB course source."""
    nb_id = str(notebook_id)
    src_id = str(source_id)
    with store.transaction(write=False) as conn:
        row = require_source(conn, nb_id, src_id)
        filename = str(row["filename"])
        source_version = int(row["version"])
        file_path = source_path(store, row)

    if Path(filename).suffix.lower() != ".epub":
        raise WorkspaceError(415, "unsupported_media_type", "仅 EPUB 电子书支持按章节阅读接口。")
    if not file_path.is_file():
        raise WorkspaceError(404, "not_found", "资料原件文件不存在。")

    from .knowledge.parsers.epub_parser import read_epub_book

    book = await run_in_threadpool(read_epub_book, file_path)
    return EpubBookResponse(
        source_id=src_id,
        source_version=source_version,
        filename=filename,
        title=book.title,
        author=book.author,
        chapter_count=len(book.chapters),
        chapters=[
            EpubChapterPayload(
                index=ch.index,
                chapter_id=ch.chapter_id,
                title=ch.title,
                markdown=ch.markdown,
                char_count=ch.char_count,
            )
            for ch in book.chapters
        ],
    )


MAX_ANNOTATIONS_PER_PAGE = 500
MAX_ANNOTATION_PAGE_JSON_BYTES = 512 * 1024


class SourcePageAnnotationsPayload(BaseModel):
    """Non-destructive ink/highlight/rect/sticky-note items for one preview page."""

    model_config = ConfigDict(extra="forbid")

    items: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_ANNOTATIONS_PER_PAGE)


class SourceAnnotationsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str
    source_version: int
    pages: dict[str, list[dict[str, Any]]]


@router.get(
    "/notebooks/{notebook_id}/sources/{source_id}/annotations",
    response_model=SourceAnnotationsResponse,
)
def get_source_annotations(
    notebook_id: UUID,
    source_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceAnnotationsResponse:
    """Return all non-destructive page annotations for the current version of a source."""
    nb_id = str(notebook_id)
    src_id = str(source_id)
    with store.transaction(write=False) as conn:
        row = require_source(conn, nb_id, src_id)
        source_version = int(row["version"])
        ann_rows = conn.execute(
            "SELECT page_number, annotations_json FROM source_page_annotations "
            "WHERE notebook_id = ? AND source_id = ? AND source_version = ? "
            "ORDER BY page_number ASC",
            (nb_id, src_id, source_version),
        ).fetchall()

    pages: dict[str, list[dict[str, Any]]] = {}
    for ann in ann_rows:
        try:
            parsed = json.loads(str(ann["annotations_json"]))
            if isinstance(parsed, list) and parsed:
                pages[str(int(ann["page_number"]))] = parsed
        except (ValueError, TypeError):
            continue
    return SourceAnnotationsResponse(
        source_id=src_id,
        source_version=source_version,
        pages=pages,
    )


@router.put(
    "/notebooks/{notebook_id}/sources/{source_id}/annotations/{page_number}",
    response_model=SourceAnnotationsResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def put_source_page_annotations(
    notebook_id: UUID,
    source_id: UUID,
    page_number: int,
    payload: SourcePageAnnotationsPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceAnnotationsResponse:
    """Save non-destructive ink/highlight/note annotations for one page without touching original files."""
    if page_number < 1 or page_number > 10_000:
        raise WorkspaceError(422, "invalid_input", "批注页码必须为 1–10000 之间的正整数。")
    serialized = json.dumps(payload.items, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > MAX_ANNOTATION_PAGE_JSON_BYTES:
        raise WorkspaceError(413, "payload_too_large", "单页批注数据超出大小上限（512 KiB）。")

    nb_id = str(notebook_id)
    src_id = str(source_id)
    now = utc_now()
    with store.transaction(write=True) as conn:
        row = require_source(conn, nb_id, src_id)
        source_version = int(row["version"])
        if not payload.items:
            conn.execute(
                "DELETE FROM source_page_annotations "
                "WHERE notebook_id = ? AND source_id = ? AND source_version = ? AND page_number = ?",
                (nb_id, src_id, source_version, page_number),
            )
        else:
            conn.execute(
                "INSERT INTO source_page_annotations "
                "(id, notebook_id, source_id, source_version, page_number, annotations_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source_id, source_version, page_number) DO UPDATE SET "
                "  annotations_json = excluded.annotations_json, "
                "  updated_at = excluded.updated_at",
                (str(uuid.uuid4()), nb_id, src_id, source_version, page_number, serialized, now),
            )
        ann_rows = conn.execute(
            "SELECT page_number, annotations_json FROM source_page_annotations "
            "WHERE notebook_id = ? AND source_id = ? AND source_version = ? "
            "ORDER BY page_number ASC",
            (nb_id, src_id, source_version),
        ).fetchall()

    pages: dict[str, list[dict[str, Any]]] = {}
    for ann in ann_rows:
        try:
            parsed = json.loads(str(ann["annotations_json"]))
            if isinstance(parsed, list) and parsed:
                pages[str(int(ann["page_number"]))] = parsed
        except (ValueError, TypeError):
            continue
    return SourceAnnotationsResponse(
        source_id=src_id,
        source_version=source_version,
        pages=pages,
    )


@router.delete(
    "/notebooks/{notebook_id}/sources/{source_id}/annotations",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def delete_source_annotations(
    notebook_id: UUID,
    source_id: UUID,
    page_number: int | None = Query(default=None, ge=1, le=10_000),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Clear annotations for one page or all pages of a course source."""
    nb_id = str(notebook_id)
    src_id = str(source_id)
    with store.transaction(write=True) as conn:
        row = require_source(conn, nb_id, src_id)
        source_version = int(row["version"])
        if page_number is not None:
            conn.execute(
                "DELETE FROM source_page_annotations "
                "WHERE notebook_id = ? AND source_id = ? AND source_version = ? AND page_number = ?",
                (nb_id, src_id, source_version, page_number),
            )
        else:
            conn.execute(
                "DELETE FROM source_page_annotations "
                "WHERE notebook_id = ? AND source_id = ? AND source_version = ?",
                (nb_id, src_id, source_version),
            )
    return Response(status_code=204)
