"""REST API routes for V2-7a Local Obsidian Vault integration."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any, Literal
import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..common import (
    WorkspaceError,
    get_workspace_manager,
    require_notebook,
    utc_now,
    verify_workspace_action,
)
from ..db import WorkspaceManager
from ..directory_picker import pick_directory_async
from .mount_service import (
    current_live_mount_revisions,
    detach_obsidian_live_sources,
    prepare_live_mount_scan,
    resolve_effective_sync_subdir,
    scan_and_sync_live_mount,
)
from .sync_service import (
    DEFAULT_SYNC_MODULES,
    SYNC_MODULE_LABELS,
    ensure_sync_target_available,
    execute_course_obsidian_sync,
    normalize_sync_modules,
    preview_course_obsidian_sync,
)
from .vault_fs import (
    build_obsidian_open_uri,
    iter_vault_markdown_paths,
    list_vault_structure,
    normalize_rel_path,
    validate_vault_root,
)

router = APIRouter(tags=["obsidian"])


class ObsidianVaultCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=120)
    root_path: str = Field(..., min_length=1, max_length=1000)
    default_sync_subdir: str = Field(default="ExamNotebook", max_length=180)


class ObsidianVaultPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    default_sync_subdir: str | None = Field(default=None, max_length=180)
    enabled: bool | None = None


class ObsidianCourseBindingUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vault_id: str = Field(..., min_length=1)
    mount_mode: Literal["folder", "tag", "moc"] = "folder"
    mount_value: str = Field(default="", max_length=500)
    mount_enabled: bool = False
    sync_target_subdir: str = Field(default="", max_length=260)
    auto_sync: bool = False
    copy_originals: bool = False
    mistake_granularity: Literal["per_item", "by_topic"] = "per_item"
    sync_modules: dict[str, bool] = Field(default_factory=lambda: dict(DEFAULT_SYNC_MODULES))
    scan_now: bool = False
    # Omitted for older clients. Explicit null expects an unbound course.
    base_updated_at: str | None = None


class ObsidianSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vault_id: str | None = Field(default=None, min_length=1)
    base_updated_at: str | None = None
    sync_target_subdir: str | None = Field(default=None, max_length=260)
    copy_originals: bool | None = None
    mistake_granularity: Literal["per_item", "by_topic"] | None = None
    sync_modules: dict[str, bool] | None = None


def _serialize_vault(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    root = Path(str(row["root_path"]))
    exists = root.is_dir()
    is_obsidian_vault = exists and (root / ".obsidian").is_dir()
    note_count = len(iter_vault_markdown_paths(root, max_files=2000)) if exists else 0
    bound_courses = int(
        conn.execute(
            "SELECT COUNT(*) FROM obsidian_course_bindings WHERE vault_id = ?",
            (str(row["id"]),),
        ).fetchone()[0]
    )
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "root_path": str(row["root_path"]),
        "default_sync_subdir": str(row["default_sync_subdir"]),
        "enabled": bool(int(row["enabled"])),
        "exists": exists,
        "is_obsidian_vault": is_obsidian_vault,
        "note_count": note_count,
        "bound_courses_count": bound_courses,
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _serialize_course_binding(
    conn: sqlite3.Connection,
    notebook_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT b.*, v.name AS vault_name, v.root_path AS vault_root_path, "
        "v.default_sync_subdir AS vault_default_sync_subdir, v.enabled AS vault_enabled "
        "FROM obsidian_course_bindings b "
        "JOIN obsidian_vaults v ON v.id = b.vault_id "
        "WHERE b.notebook_id = ?",
        (notebook_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        raw_modules = json.loads(str(row["sync_modules_json"] or "{}"))
    except ValueError:
        raw_modules = {}
    mounted_rows = []
    if row["mount_enabled"] and row["vault_enabled"]:
        mounted_rows = conn.execute(
            "SELECT source_id, rel_path, updated_at FROM obsidian_live_links "
            "WHERE notebook_id = ? AND vault_id = ? ORDER BY rel_path ASC",
            (notebook_id, str(row["vault_id"])),
        ).fetchall()
    vault_name = str(row["vault_name"])
    effective_subdir = resolve_effective_sync_subdir(
        str(row["vault_default_sync_subdir"]),
        str(row["sync_target_subdir"]),
        notebook_id,
    )
    return {
        "notebook_id": notebook_id,
        "vault_id": str(row["vault_id"]),
        "vault_name": vault_name,
        "vault_root_path": str(row["vault_root_path"]),
        "vault_enabled": bool(int(row["vault_enabled"])),
        "mount_mode": str(row["mount_mode"]),
        "mount_value": str(row["mount_value"]),
        "mount_enabled": bool(int(row["mount_enabled"])),
        "sync_target_subdir": str(row["sync_target_subdir"]),
        "effective_sync_subdir": effective_subdir,
        "auto_sync": bool(int(row["auto_sync"])),
        "copy_originals": bool(int(row["copy_originals"])),
        "mistake_granularity": str(row["mistake_granularity"]),
        "sync_modules": normalize_sync_modules(raw_modules),
        "mounted_count": len(mounted_rows),
        "mounted_notes": [
            {
                "source_id": str(mr["source_id"]),
                "rel_path": str(mr["rel_path"]),
                "obsidian_uri": build_obsidian_open_uri(vault_name, str(mr["rel_path"])),
                "updated_at": str(mr["updated_at"]),
            }
            for mr in mounted_rows
        ],
        "last_mount_scan_at": row["last_mount_scan_at"],
        "last_sync_at": row["last_sync_at"],
        "updated_at": str(row["updated_at"]),
    }


@router.get("/obsidian/vaults")
def list_obsidian_vaults(
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM obsidian_vaults ORDER BY created_at ASC, name ASC"
            ).fetchall()
            vaults = [_serialize_vault(conn, r) for r in rows]
    return {
        "vaults": vaults,
        "default_sync_modules": dict(DEFAULT_SYNC_MODULES),
        "sync_module_labels": dict(SYNC_MODULE_LABELS),
    }


@router.post(
    "/obsidian/vaults/pick-directory",
    dependencies=[Depends(verify_workspace_action)],
)
async def pick_obsidian_vault_directory(request: Request) -> dict[str, str | None]:
    selected = await pick_directory_async(is_disconnected=request.is_disconnected)
    return {"path": selected}


@router.post(
    "/obsidian/vaults",
    dependencies=[Depends(verify_workspace_action)],
)
def create_obsidian_vault(
    payload: ObsidianVaultCreateRequest,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    resolved = validate_vault_root(payload.root_path)
    root_str = str(resolved)
    name = payload.name.strip() or resolved.name or "Obsidian Vault"
    default_subdir = (
        normalize_rel_path(payload.default_sync_subdir or "ExamNotebook", allow_empty=True)
        or "ExamNotebook"
    )
    now = utc_now()
    vault_id = str(uuid.uuid4())
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            existing = conn.execute(
                "SELECT id FROM obsidian_vaults WHERE root_path = ?",
                (root_str,),
            ).fetchone()
            if existing is not None:
                raise WorkspaceError(409, "vault_already_bound", "该 Obsidian 笔记库目录已经绑定过了。")
            conn.execute(
                "INSERT INTO obsidian_vaults "
                "(id, name, root_path, default_sync_subdir, enabled, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (vault_id, name, root_str, default_subdir, now, now),
            )
            row = conn.execute("SELECT * FROM obsidian_vaults WHERE id = ?", (vault_id,)).fetchone()
            return _serialize_vault(conn, row)


@router.patch(
    "/obsidian/vaults/{vault_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def patch_obsidian_vault(
    vault_id: UUID,
    payload: ObsidianVaultPatchRequest,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    vid = str(vault_id)
    now = utc_now()
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            row = conn.execute("SELECT * FROM obsidian_vaults WHERE id = ?", (vid,)).fetchone()
            if row is None:
                raise WorkspaceError(404, "vault_not_found", "未找到该 Obsidian 笔记库配置。")
            next_name = payload.name.strip() if payload.name is not None and payload.name.strip() else str(row["name"])
            next_subdir = (
                normalize_rel_path(payload.default_sync_subdir, allow_empty=True) or "ExamNotebook"
                if payload.default_sync_subdir is not None
                else str(row["default_sync_subdir"])
            )
            next_enabled = int(payload.enabled) if payload.enabled is not None else int(row["enabled"])
            conn.execute(
                "UPDATE obsidian_vaults SET name = ?, default_sync_subdir = ?, enabled = ?, updated_at = ? "
                "WHERE id = ?",
                (next_name, next_subdir, next_enabled, now, vid),
            )
            updated = conn.execute("SELECT * FROM obsidian_vaults WHERE id = ?", (vid,)).fetchone()
            return _serialize_vault(conn, updated)


@router.delete(
    "/obsidian/vaults/{vault_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def delete_obsidian_vault(
    vault_id: UUID,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    """Unbind a Vault from ExamNotebook (NEVER deletes any files in the user's Vault!)."""
    vid = str(vault_id)
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            row = conn.execute("SELECT id FROM obsidian_vaults WHERE id = ?", (vid,)).fetchone()
            if row is None:
                raise WorkspaceError(404, "vault_not_found", "未找到该 Obsidian 笔记库配置。")
            removed_mirrors = detach_obsidian_live_sources(conn, vault_id=vid)
            conn.execute("DELETE FROM obsidian_vaults WHERE id = ?", (vid,))
    return {"deleted": True, "removed_live_sources": removed_mirrors}


@router.get("/obsidian/vaults/{vault_id}/structure")
def get_obsidian_vault_structure(
    vault_id: UUID,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    vid = str(vault_id)
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            row = conn.execute("SELECT * FROM obsidian_vaults WHERE id = ?", (vid,)).fetchone()
            if row is None:
                raise WorkspaceError(404, "vault_not_found", "未找到该 Obsidian 笔记库配置。")
            root = validate_vault_root(str(row["root_path"]))
    structure = list_vault_structure(root)
    return {"vault_id": vid, "vault_name": str(row["name"]), **structure}


@router.get("/notebooks/{notebook_id}/obsidian/binding")
def get_course_obsidian_binding(
    notebook_id: UUID,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    nb_id = str(notebook_id)
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            require_notebook(conn, nb_id)
            binding = _serialize_course_binding(conn, nb_id)
    return {
        "binding": binding,
        "default_sync_modules": dict(DEFAULT_SYNC_MODULES),
        "sync_module_labels": dict(SYNC_MODULE_LABELS),
    }


@router.put(
    "/notebooks/{notebook_id}/obsidian/binding",
    dependencies=[Depends(verify_workspace_action)],
)
def upsert_course_obsidian_binding(
    notebook_id: UUID,
    payload: ObsidianCourseBindingUpsertRequest,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    nb_id = str(notebook_id)
    custom_subdir = normalize_rel_path(payload.sync_target_subdir or "", allow_empty=True)
    mount_val = (
        normalize_rel_path(payload.mount_value or "", allow_empty=True)
        if payload.mount_mode in {"folder", "moc"}
        else (payload.mount_value or "").strip()
    )
    modules_norm = normalize_sync_modules(payload.sync_modules)
    now = utc_now()

    prepared_scan = None
    previous_scope = None
    with manager.lease() as store:
        if payload.scan_now and payload.mount_enabled:
            with store.transaction(write=False) as conn:
                previous_scope = conn.execute(
                    "SELECT b.updated_at, v.root_path, v.default_sync_subdir "
                    "FROM obsidian_course_bindings b JOIN obsidian_vaults v ON v.id = b.vault_id "
                    "WHERE b.notebook_id = ? AND b.vault_id = ? AND b.mount_enabled = 1 "
                    "AND (b.mount_mode != ? OR b.mount_value != ? OR b.sync_target_subdir != ?) "
                    "AND EXISTS (SELECT 1 FROM obsidian_live_links l "
                    "WHERE l.notebook_id = b.notebook_id AND l.vault_id = b.vault_id)",
                    (nb_id, payload.vault_id, payload.mount_mode, mount_val, custom_subdir),
                ).fetchone()
                if previous_scope is not None:
                    previous_revisions = current_live_mount_revisions(conn, nb_id, payload.vault_id)
        if previous_scope is not None:
            # Changing the filter requires a complete snapshot before replacing the previous scope.
            candidate_root = validate_vault_root(str(previous_scope["root_path"]))
            exclude = resolve_effective_sync_subdir(str(previous_scope["default_sync_subdir"]), custom_subdir, nb_id)
            prepared_scan = prepare_live_mount_scan(
                candidate_root, payload.mount_mode, mount_val, exclude,
                source_revisions=previous_revisions,
            )
            if not prepared_scan.complete:
                raise WorkspaceError(
                    409, "obsidian_scan_incomplete",
                    f"新筛选范围未能完整扫描，已保留原挂载范围。{prepared_scan.warnings[0]}",
                )

        with store.transaction(write=True) as conn:
            require_notebook(conn, nb_id)
            vault_row = conn.execute(
                "SELECT id, root_path, default_sync_subdir, enabled FROM obsidian_vaults WHERE id = ?",
                (payload.vault_id,),
            ).fetchone()
            if vault_row is None:
                raise WorkspaceError(404, "vault_not_found", "所选 Obsidian 笔记库不存在。")
            check_binding = "base_updated_at" in payload.model_fields_set
            if check_binding:
                current = conn.execute(
                    "SELECT updated_at FROM obsidian_course_bindings WHERE notebook_id = ?", (nb_id,),
                ).fetchone()
                if (current["updated_at"] if current else None) != payload.base_updated_at:
                    raise WorkspaceError(409, "obsidian_binding_changed", "课程绑定已变更，请关闭并重新打开同步窗口。")
            if (payload.mount_enabled or check_binding) and not int(vault_row["enabled"]):
                raise WorkspaceError(409, "obsidian_vault_disabled", "所选 Obsidian 笔记库当前已停用。")
            vault_root = validate_vault_root(str(vault_row["root_path"]))
            effective_target = resolve_effective_sync_subdir(str(vault_row["default_sync_subdir"]), custom_subdir, nb_id)
            if prepared_scan is not None and previous_scope is not None:
                current = conn.execute(
                    "SELECT updated_at FROM obsidian_course_bindings WHERE notebook_id = ?", (nb_id,),
                ).fetchone()
                if (
                    current is None or current["updated_at"] != previous_scope["updated_at"]
                    or vault_row["root_path"] != previous_scope["root_path"]
                    or vault_row["default_sync_subdir"] != previous_scope["default_sync_subdir"]
                ):
                    raise WorkspaceError(409, "obsidian_binding_changed", "Obsidian 课程绑定已改变，请重新扫描。")
                if current_live_mount_revisions(conn, nb_id, payload.vault_id) != prepared_scan.source_revisions:
                    raise WorkspaceError(409, "obsidian_scan_outdated", "挂载资料已在另一操作中发生变化，请重新扫描。")
            ensure_sync_target_available(conn, nb_id, vault_root, effective_target)

            conn.execute(
                "INSERT INTO obsidian_course_bindings "
                "(notebook_id, vault_id, mount_mode, mount_value, mount_enabled, "
                "sync_target_subdir, auto_sync, copy_originals, mistake_granularity, "
                "sync_modules_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(notebook_id) DO UPDATE SET "
                "vault_id = excluded.vault_id, "
                "mount_mode = excluded.mount_mode, "
                "mount_value = excluded.mount_value, "
                "mount_enabled = excluded.mount_enabled, "
                "sync_target_subdir = excluded.sync_target_subdir, "
                "auto_sync = excluded.auto_sync, "
                "copy_originals = excluded.copy_originals, "
                "mistake_granularity = excluded.mistake_granularity, "
                "sync_modules_json = excluded.sync_modules_json, "
                "updated_at = excluded.updated_at",
                (
                    nb_id,
                    payload.vault_id,
                    payload.mount_mode,
                    mount_val,
                    int(payload.mount_enabled),
                    custom_subdir,
                    int(payload.auto_sync),
                    int(payload.copy_originals),
                    payload.mistake_granularity,
                    json.dumps(modules_norm, ensure_ascii=False),
                    now,
                    now,
                ),
            )

            retired_mirrors = detach_obsidian_live_sources(
                conn, notebook_id=nb_id, keep_vault_id=payload.vault_id if payload.mount_enabled else None,
            )

    scan_result = None
    if payload.scan_now:
        scan_result = scan_and_sync_live_mount(manager, nb_id, prepared_scan=prepared_scan)
        scan_result["removed"] += retired_mirrors

    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            binding = _serialize_course_binding(conn, nb_id)

    return {"binding": binding, "scan": scan_result}


@router.delete(
    "/notebooks/{notebook_id}/obsidian/binding",
    dependencies=[Depends(verify_workspace_action)],
)
def delete_course_obsidian_binding(
    notebook_id: UUID,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    nb_id = str(notebook_id)
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            require_notebook(conn, nb_id)
            removed = detach_obsidian_live_sources(conn, notebook_id=nb_id)
            conn.execute("DELETE FROM obsidian_course_bindings WHERE notebook_id = ?", (nb_id,))
    return {"unbound": True, "removed_live_sources": removed}


@router.post(
    "/notebooks/{notebook_id}/obsidian/mount/scan",
    dependencies=[Depends(verify_workspace_action)],
)
def scan_course_obsidian_mount(
    notebook_id: UUID,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    nb_id = str(notebook_id)
    scan_result = scan_and_sync_live_mount(manager, nb_id)
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            require_notebook(conn, nb_id)
            binding = _serialize_course_binding(conn, nb_id)
    return {"scan": scan_result, "binding": binding}


@router.post(
    "/notebooks/{notebook_id}/obsidian/sync/preview",
    dependencies=[Depends(verify_workspace_action)],
)
def preview_obsidian_sync_route(
    notebook_id: UUID,
    payload: ObsidianSyncRequest | None = None,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    overrides = payload.model_dump(exclude_none=True) if payload is not None else None
    return preview_course_obsidian_sync(manager, str(notebook_id), overrides=overrides)


@router.post(
    "/notebooks/{notebook_id}/obsidian/sync/run",
    dependencies=[Depends(verify_workspace_action)],
)
def run_obsidian_sync_route(
    notebook_id: UUID,
    payload: ObsidianSyncRequest | None = None,
    manager: WorkspaceManager = Depends(get_workspace_manager),
) -> dict[str, Any]:
    nb_id = str(notebook_id)
    overrides = payload.model_dump(exclude_none=True) if payload is not None else None
    result = execute_course_obsidian_sync(manager, nb_id, overrides=overrides)
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            require_notebook(conn, nb_id)
            binding = _serialize_course_binding(conn, nb_id)
    return {"sync": result, "binding": binding}
