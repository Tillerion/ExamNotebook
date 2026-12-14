"""Course-local folders for the question book and generated artifacts."""

from __future__ import annotations

import json
import sqlite3
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from ..common import WorkspaceError
from .models import ForgeArtifactKind

FolderScope = Literal["mistakes", "artifacts"]


class FolderName(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class ForgeFolder(BaseModel):
    id: str
    name: str
    count: int


class ForgeFolders(BaseModel):
    folders: list[ForgeFolder]
    unfiled: int = 0


class MoveMistakesRequest(BaseModel):
    folder_id: str | None
    mistake_ids: list[str] = Field(min_length=1, max_length=1000)


class ArtifactFolderUpdate(BaseModel):
    add: list[str] = Field(default_factory=list, max_length=100)
    remove: list[str] = Field(default_factory=list, max_length=100)


def require_folder(conn: sqlite3.Connection, notebook_id: str, scope: FolderScope, folder_id: str) -> None:
    exists = conn.execute(
        "SELECT 1 FROM forge_folders WHERE notebook_id = ? AND scope = ? AND id = ?",
        (notebook_id, scope, folder_id),
    ).fetchone()
    if exists is None:
        raise WorkspaceError(404, "forge_folder_not_found", "此文件夹不存在或不属于当前课程。")


def list_folders(conn: sqlite3.Connection, notebook_id: str, scope: FolderScope) -> ForgeFolders:
    if scope == "mistakes":
        rows = conn.execute(
            "SELECT f.id, f.name, COUNT(m.id) AS count FROM forge_folders f "
            "LEFT JOIN forge_mistakes m ON m.folder_id = f.id AND m.notebook_id = f.notebook_id AND m.is_removed = 0 "
            "WHERE f.notebook_id = ? AND f.scope = 'mistakes' GROUP BY f.id ORDER BY f.name, f.id",
            (notebook_id,),
        ).fetchall()
        unfiled = conn.execute(
            "SELECT COUNT(*) FROM forge_mistakes WHERE notebook_id = ? AND is_removed = 0 AND folder_id IS NULL",
            (notebook_id,),
        ).fetchone()[0]
    else:
        rows = conn.execute(
            "SELECT f.id, f.name, COUNT(m.artifact_id) AS count FROM forge_folders f "
            "LEFT JOIN forge_folder_members m ON m.folder_id = f.id "
            "WHERE f.notebook_id = ? AND f.scope = 'artifacts' GROUP BY f.id ORDER BY f.name, f.id",
            (notebook_id,),
        ).fetchall()
        unfiled = 0
    return ForgeFolders(folders=[ForgeFolder(**dict(row)) for row in rows], unfiled=unfiled)


def write_folder(
    conn: sqlite3.Connection, notebook_id: str, scope: FolderScope, raw_name: str, *, folder_id: str | None = None,
) -> ForgeFolder:
    name = raw_name.strip()
    if not name or any(ord(character) < 32 for character in name) or (scope == "mistakes" and name == "未分类"):
        raise WorkspaceError(422, "invalid_forge_folder_name", "请输入可用的单行文件夹名称。")
    if folder_id is not None:
        require_folder(conn, notebook_id, scope, folder_id)
    try:
        if folder_id is None:
            folder_id = str(uuid4())
            conn.execute(
                "INSERT INTO forge_folders (id, notebook_id, scope, name) VALUES (?, ?, ?, ?)",
                (folder_id, notebook_id, scope, name),
            )
        else:
            conn.execute("UPDATE forge_folders SET name = ? WHERE id = ?", (name, folder_id))
    except sqlite3.IntegrityError as err:
        raise WorkspaceError(409, "forge_folder_exists", "已经有同名文件夹。") from err
    return next(folder for folder in list_folders(conn, notebook_id, scope).folders if folder.id == folder_id)


def delete_folder(conn: sqlite3.Connection, notebook_id: str, scope: FolderScope, folder_id: str) -> None:
    require_folder(conn, notebook_id, scope, folder_id)
    conn.execute("DELETE FROM forge_folders WHERE id = ?", (folder_id,))


def move_mistakes(conn: sqlite3.Connection, notebook_id: str, request: MoveMistakesRequest) -> int:
    if request.folder_id is not None:
        require_folder(conn, notebook_id, "mistakes", request.folder_id)
    ids = list(dict.fromkeys(request.mistake_ids))
    values = json.dumps(ids)
    count = conn.execute(
        "UPDATE forge_mistakes SET folder_id = ? WHERE notebook_id = ? AND is_removed = 0 "
        "AND id IN (SELECT value FROM json_each(?))",
        (request.folder_id, notebook_id, values),
    ).rowcount
    if count != len(ids):
        raise WorkspaceError(404, "mistake_not_found", "部分题目已移出或不属于当前课程，请刷新后重试。")
    return count


def artifact_folders(conn: sqlite3.Connection, notebook_id: str, kind: ForgeArtifactKind, artifact_id: str) -> list[str]:
    return [row[0] for row in conn.execute(
        "SELECT m.folder_id FROM forge_folder_members m JOIN forge_folders f ON f.id = m.folder_id "
        "WHERE f.notebook_id = ? AND f.scope = 'artifacts' AND m.artifact_kind = ? AND m.artifact_id = ?",
        (notebook_id, kind, artifact_id),
    )]


def update_artifact_folders(
    conn: sqlite3.Connection, notebook_id: str, kind: ForgeArtifactKind, artifact_id: str, payload: ArtifactFolderUpdate,
) -> list[str]:
    if kind == "flashcards":
        exists = artifact_id == "flashcard-deck" and conn.execute(
            "SELECT 1 FROM forge_flashcards WHERE notebook_id = ? LIMIT 1", (notebook_id,),
        ).fetchone()
    elif kind == "quiz":
        exists = conn.execute(
            "SELECT 1 FROM forge_quiz_sessions WHERE notebook_id = ? AND id = ?", (notebook_id, artifact_id),
        ).fetchone()
    elif kind == "interactive_html":
        exists = conn.execute(
            "SELECT 1 FROM forge_html_artifacts WHERE notebook_id = ? AND id = ?", (notebook_id, artifact_id),
        ).fetchone()
    elif kind == "presentation":
        exists = conn.execute(
            "SELECT 1 FROM forge_presentations WHERE notebook_id = ? AND id = ?", (notebook_id, artifact_id),
        ).fetchone()
    elif kind == "audio_overview":
        exists = conn.execute(
            "SELECT 1 FROM forge_audio_overviews WHERE notebook_id = ? AND id = ?", (notebook_id, artifact_id),
        ).fetchone()
    elif kind == "study_book":
        exists = conn.execute(
            "SELECT 1 FROM forge_books WHERE notebook_id = ? AND id = ?", (notebook_id, artifact_id),
        ).fetchone()
    else:
        exists = conn.execute(
            "SELECT 1 FROM forge_assets WHERE notebook_id = ? AND id = ? AND kind = ?", (notebook_id, artifact_id, kind),
        ).fetchone()
    if not exists:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到这份课程成果。")
    for folder_id in set(payload.add) | set(payload.remove):
        require_folder(conn, notebook_id, "artifacts", folder_id)
    conn.executemany(
        "DELETE FROM forge_folder_members WHERE folder_id = ? AND artifact_kind = ? AND artifact_id = ?",
        ((folder_id, kind, artifact_id) for folder_id in set(payload.remove)),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO forge_folder_members (folder_id, artifact_kind, artifact_id) VALUES (?, ?, ?)",
        ((folder_id, kind, artifact_id) for folder_id in set(payload.add)),
    )
    return artifact_folders(conn, notebook_id, kind, artifact_id)
