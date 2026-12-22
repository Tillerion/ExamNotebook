"""Obsidian live-source mounting, incremental re-indexing, and 1-hop [[wikilink]] neighbor expansion."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
from pathlib import Path, PurePosixPath
import sqlite3
from typing import Any, Literal, Sequence
import uuid

from ..common import WorkspaceError, require_notebook, utc_now
from ..db import WorkspaceManager
from ..knowledge.chunk import chunk_segments, extract_source_outline
from ..knowledge.contracts import RankedChunk, StoredChunk
from ..knowledge.extract import extract_source
from ..knowledge.index_store import _publish_index_result
from ..sources import _write_managed_source_copy, source_file_transaction
from .vault_fs import (
    MAX_MOUNT_NOTES,
    VaultFileInfo,
    normalize_rel_path,
    read_vault_markdown_tolerant,
    parse_obsidian_markdown,
    scan_vault_for_mount,
    validate_vault_root,
)

logger = logging.getLogger(__name__)

OBSIDIAN_LIVE_FOLDER_NAME = "Obsidian 活来源"


def resolve_effective_sync_subdir(
    vault_default_subdir: str,
    binding_custom_subdir: str,
    notebook_id: str,
) -> str:
    """Resolve a Vault-relative sync directory independent of course title."""
    custom = normalize_rel_path(binding_custom_subdir or "", allow_empty=True)
    if custom:
        return custom
    base = normalize_rel_path(vault_default_subdir or "ExamNotebook", allow_empty=True) or "ExamNotebook"
    return f"{base}/课程-{notebook_id}"


def _ensure_obsidian_folder(conn: sqlite3.Connection, notebook_id: str) -> str:
    row = conn.execute(
        "SELECT id FROM source_folders WHERE notebook_id = ? AND name = ? LIMIT 1",
        (notebook_id, OBSIDIAN_LIVE_FOLDER_NAME),
    ).fetchone()
    if row is not None:
        return str(row["id"])
    folder_id = str(uuid.uuid4())
    now = utc_now()
    conn.execute(
        "INSERT INTO source_folders (id, notebook_id, name, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (folder_id, notebook_id, OBSIDIAN_LIVE_FOLDER_NAME, now, now),
    )
    return folder_id


def _build_display_filenames(files: Sequence[VaultFileInfo]) -> dict[str, str]:
    """Build clean source filenames, disambiguating duplicate basenames with parent folder."""
    counts: dict[str, int] = {}
    for f in files:
        base = PurePosixPath(f.rel_path).name
        counts[base.lower()] = counts.get(base.lower(), 0) + 1
    result: dict[str, str] = {}
    for f in files:
        pp = PurePosixPath(f.rel_path)
        base = pp.name
        if counts.get(base.lower(), 0) > 1 and len(pp.parts) > 1:
            parent = pp.parts[-2]
            result[f.rel_path] = f"{parent} · {base}"
        else:
            result[f.rel_path] = base
    return result


def _index_markdown_mirror_sync(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    source_id: str,
    source_version: int,
    source_sha256: str,
    storage_key: str,
    mirror_path: Path,
) -> None:
    segments = extract_source("markdown", mirror_path)
    drafts = chunk_segments(segments)
    outline = extract_source_outline(drafts, filename=mirror_path.name, source_kind="markdown")
    _publish_index_result(
        manager,
        initial_root=initial_root,
        notebook_id=notebook_id,
        source_id=source_id,
        source_version=source_version,
        source_sha256=source_sha256,
        source_kind="markdown",
        source_storage_key=storage_key,
        drafts=drafts,
        assets=(),
        outline=outline,
        toc_source="heuristic",
        embedded=None,
        parser_id="obsidian_live",
        parse_detail={"origin": "obsidian_vault"},
    )


def _queue_live_source_removal(conn: sqlite3.Connection, notebook_id: str, row: sqlite3.Row) -> None:
    source_id = str(row["source_id"])
    conn.execute("DELETE FROM sources WHERE id = ? AND notebook_id = ?", (source_id, notebook_id))
    conn.execute(
        "INSERT INTO source_cleanup_jobs (source_id, notebook_id, storage_key, created_at) VALUES (?, ?, ?, ?)",
        (source_id, notebook_id, str(row["storage_key"]), utc_now()),
    )


def detach_obsidian_live_sources(
    conn: sqlite3.Connection,
    *,
    notebook_id: str | None = None,
    vault_id: str | None = None,
    keep_vault_id: str | None = None,
) -> int:
    """Retire application-managed sources in a binding write without touching Vault originals."""
    if notebook_id is None and vault_id is None:
        raise ValueError("Detaching live sources requires a course or Vault")
    rows = conn.execute(
        "SELECT l.notebook_id, l.source_id, s.storage_key FROM obsidian_live_links l "
        "JOIN sources s ON s.id = l.source_id AND s.notebook_id = l.notebook_id "
        "WHERE (? IS NULL OR l.notebook_id = ?) AND (? IS NULL OR l.vault_id = ?) "
        "AND (? IS NULL OR l.vault_id != ?)",
        (notebook_id, notebook_id, vault_id, vault_id, keep_vault_id, keep_vault_id),
    ).fetchall()
    for row in rows:
        _queue_live_source_removal(conn, str(row["notebook_id"]), row)
    return len(rows)


LiveMountRevisions = tuple[tuple[str, int, int], ...]


def _mount_revisions(rows: Sequence[sqlite3.Row]) -> LiveMountRevisions:
    return tuple(sorted(
        (str(row["source_id"]), int(row["version"]), int(row["file_mtime_ns"])) for row in rows
    ))


def current_live_mount_revisions(
    conn: sqlite3.Connection, notebook_id: str, vault_id: str,
) -> LiveMountRevisions:
    rows = conn.execute(
        "SELECT l.source_id, l.file_mtime_ns, s.version FROM obsidian_live_links l "
        "JOIN sources s ON s.id = l.source_id AND s.notebook_id = l.notebook_id "
        "WHERE l.notebook_id = ? AND l.vault_id = ?",
        (notebook_id, vault_id),
    ).fetchall()
    return _mount_revisions(rows)


@dataclass(frozen=True, slots=True)
class LiveMountScan:
    root: Path
    mode: str
    value: str
    excluded_subdir: str
    files: list[VaultFileInfo]
    warnings: list[str]
    complete: bool
    source_revisions: LiveMountRevisions


def prepare_live_mount_scan(
    vault_root: Path,
    mode: Literal["folder", "tag", "moc"],
    value: str,
    excluded_subdir: str,
    *,
    source_revisions: LiveMountRevisions,
) -> LiveMountScan:
    files, warnings, complete = scan_vault_for_mount(
        vault_root, mode, value, exclude_sync_subdir=excluded_subdir, max_notes=MAX_MOUNT_NOTES,
    )
    return LiveMountScan(vault_root, mode, value, excluded_subdir, files, warnings, complete, source_revisions)


def scan_and_sync_live_mount(
    manager: WorkspaceManager,
    notebook_id: str,
    *,
    prepared_scan: LiveMountScan | None = None,
) -> dict[str, Any]:
    """Scan bound Vault for this course and incrementally create/update/remove live sources."""
    with manager.lease() as store:
        initial_root = store.root
        with store.transaction(write=False) as conn:
            require_notebook(conn, notebook_id)
            binding = conn.execute(
                "SELECT b.*, v.name AS vault_name, v.root_path AS vault_root_path, "
                "v.default_sync_subdir AS vault_default_sync_subdir, v.enabled AS vault_enabled "
                "FROM obsidian_course_bindings b "
                "JOIN obsidian_vaults v ON v.id = b.vault_id "
                "WHERE b.notebook_id = ?",
                (notebook_id,),
            ).fetchone()
            if binding is None:
                raise WorkspaceError(404, "obsidian_not_bound", "当前课程尚未绑定 Obsidian 笔记库。")
            if not int(binding["vault_enabled"]):
                raise WorkspaceError(409, "obsidian_vault_disabled", "绑定的 Obsidian 笔记库当前已停用。")

            vault_id = str(binding["vault_id"])
            vault_root = validate_vault_root(str(binding["vault_root_path"]))
            mount_enabled = bool(int(binding["mount_enabled"]))
            mount_mode = str(binding["mount_mode"])
            mount_value = str(binding["mount_value"] or "")
            initial_revisions = (
                prepared_scan.source_revisions if prepared_scan is not None
                else current_live_mount_revisions(conn, notebook_id, vault_id)
            )
            exclude_subdir = resolve_effective_sync_subdir(
                str(binding["vault_default_sync_subdir"]),
                str(binding["sync_target_subdir"]),
                notebook_id,
            )

    if not mount_enabled:
        now = utc_now()
        with manager.lease() as store:
            if store.root != initial_root:
                raise WorkspaceError(409, "workspace_changed", "工作区目录已变更，请重试。")
            with store.transaction(write=True) as conn:
                still_disabled = conn.execute(
                    "SELECT 1 FROM obsidian_course_bindings WHERE notebook_id = ? AND mount_enabled = 0",
                    (notebook_id,),
                ).fetchone()
                if still_disabled is None:
                    raise WorkspaceError(409, "obsidian_binding_changed", "Obsidian 课程绑定已改变，请重新扫描。")
                removed = detach_obsidian_live_sources(conn, notebook_id=notebook_id)
                conn.execute(
                    "UPDATE obsidian_course_bindings SET last_mount_scan_at = ?, updated_at = ? "
                    "WHERE notebook_id = ?",
                    (now, now, notebook_id),
                )
        return {
            "mount_enabled": False,
            "matched_count": 0,
            "scan_complete": True,
            "added": 0,
            "updated": 0,
            "unchanged": 0,
            "removed": removed,
            "warnings": [],
            "scanned_at": now,
        }

    if prepared_scan is not None and (
        prepared_scan.root, prepared_scan.mode, prepared_scan.value, prepared_scan.excluded_subdir
    ) != (vault_root, mount_mode, mount_value, exclude_subdir):
        raise WorkspaceError(409, "obsidian_binding_changed", "Obsidian 课程绑定已改变，请重新扫描。")
    scan = prepared_scan or prepare_live_mount_scan(
        vault_root, mount_mode, mount_value, exclude_subdir,  # type: ignore[arg-type]
        source_revisions=initial_revisions,
    )
    matched_files, warnings, scan_complete = scan.files, list(scan.warnings), scan.complete
    display_names = _build_display_filenames(matched_files)

    matched_rels = {f.rel_path for f in matched_files}

    added_count = 0
    updated_count = 0
    unchanged_count = 0
    to_index: list[tuple[str, int, str, str, Path]] = []

    now = utc_now()
    with manager.lease() as store:
        if store.root != initial_root:
            raise WorkspaceError(409, "workspace_changed", "工作区目录已变更，请重试。")
        with source_file_transaction(store) as (conn, new_files):
            binding_matches = conn.execute(
                "SELECT 1 FROM obsidian_course_bindings b JOIN obsidian_vaults v ON v.id = b.vault_id "
                "WHERE b.notebook_id = ? AND b.vault_id = ? AND b.mount_enabled = 1 AND v.enabled = 1 "
                "AND b.mount_mode = ? AND b.mount_value = ? AND b.sync_target_subdir = ? "
                "AND v.root_path = ? AND v.default_sync_subdir = ?",
                (notebook_id, vault_id, mount_mode, mount_value, binding["sync_target_subdir"],
                 binding["vault_root_path"], binding["vault_default_sync_subdir"]),
            ).fetchone()
            if binding_matches is None:
                raise WorkspaceError(409, "obsidian_binding_changed", "Obsidian 课程绑定已改变，请重新扫描。")
            existing_links = conn.execute(
                "SELECT l.id, l.source_id, l.rel_path, l.file_mtime_ns, l.content_sha256, "
                "s.version, s.storage_key, s.index_status "
                "FROM obsidian_live_links l "
                "JOIN sources s ON s.id = l.source_id "
                "WHERE l.notebook_id = ? AND l.vault_id = ?",
                (notebook_id, vault_id),
            ).fetchall()
            if _mount_revisions(existing_links) != scan.source_revisions:
                raise WorkspaceError(
                    409, "obsidian_scan_outdated",
                    "挂载资料已在另一操作中发生变化，请重新扫描。",
                )
            existing_by_rel = {str(row["rel_path"]): row for row in existing_links}
            removed_count = detach_obsidian_live_sources(conn, notebook_id=notebook_id, keep_vault_id=vault_id)
            for rel_path, existing in existing_by_rel.items():
                if scan_complete and rel_path not in matched_rels:
                    _queue_live_source_removal(conn, notebook_id, existing)
                    removed_count += 1

            remaining_capacity = max(0, MAX_MOUNT_NOTES - len(existing_by_rel))
            folder_id = _ensure_obsidian_folder(conn, notebook_id) if matched_files else None
            for vf in matched_files:
                ex = existing_by_rel.get(vf.rel_path)
                if not scan_complete and ex is None and added_count >= remaining_capacity:
                    continue
                encoded_bytes = vf.text.encode("utf-8", errors="replace")
                mirror_sha = hashlib.sha256(encoded_bytes).hexdigest()
                filename = display_names[vf.rel_path]
                fm_json = json.dumps(vf.parsed.frontmatter, ensure_ascii=False)
                tags_json = json.dumps(vf.parsed.tags, ensure_ascii=False)
                links_json = json.dumps(vf.parsed.wikilinks, ensure_ascii=False)
                embeds_json = json.dumps(vf.parsed.embeds, ensure_ascii=False)

                if ex is None:
                    source_id = str(uuid.uuid4())
                    storage_key, target_path = _write_managed_source_copy(
                        store, new_files, notebook_id=notebook_id, source_id=source_id,
                        suffix=".md", raw=encoded_bytes,
                    )

                    conn.execute(
                        "INSERT INTO sources "
                        "(id, notebook_id, filename, storage_key, mime, size, sha256, "
                        "created_at, version, index_status, kind, folder_id) "
                        "VALUES (?, ?, ?, ?, 'text/markdown', ?, ?, ?, 1, 'not_indexed', 'markdown', ?)",
                        (
                            source_id,
                            notebook_id,
                            filename,
                            storage_key,
                            len(encoded_bytes),
                            mirror_sha,
                            now,
                            folder_id,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO obsidian_live_links "
                        "(id, notebook_id, vault_id, source_id, rel_path, file_mtime_ns, "
                        "content_sha256, frontmatter_json, tags_json, wikilinks_json, embeds_json, "
                        "created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(uuid.uuid4()),
                            notebook_id,
                            vault_id,
                            source_id,
                            vf.rel_path,
                            vf.mtime_ns,
                            vf.sha256,
                            fm_json,
                            tags_json,
                            links_json,
                            embeds_json,
                            now,
                            now,
                        ),
                    )
                    to_index.append((source_id, 1, mirror_sha, storage_key, target_path))
                    added_count += 1
                else:
                    source_id = str(ex["source_id"])
                    storage_key = str(ex["storage_key"])
                    prev_sha = str(ex["content_sha256"])
                    prev_mtime = int(ex["file_mtime_ns"])
                    prev_status = str(ex["index_status"])

                    if prev_sha == vf.sha256 and prev_status == "ready":
                        if prev_mtime != vf.mtime_ns:
                            conn.execute(
                                "UPDATE obsidian_live_links SET file_mtime_ns = ?, updated_at = ? "
                                "WHERE id = ?",
                                (vf.mtime_ns, now, str(ex["id"])),
                            )
                        unchanged_count += 1
                        continue

                    next_version = int(ex["version"]) + 1
                    new_key, target_path = _write_managed_source_copy(
                        store, new_files, notebook_id=notebook_id, source_id=source_id,
                        suffix=".md", raw=encoded_bytes,
                    )
                    conn.execute(
                        "UPDATE sources SET filename = ?, storage_key = ?, size = ?, sha256 = ?, version = ?, "
                        "index_status = 'not_indexed', folder_id = ? "
                        "WHERE id = ? AND notebook_id = ?",
                        (filename, new_key, len(encoded_bytes), mirror_sha, next_version, folder_id, source_id, notebook_id),
                    )
                    conn.execute("INSERT INTO superseded_source_files (storage_key) VALUES (?)", (storage_key,))
                    conn.execute(
                        "UPDATE obsidian_live_links SET file_mtime_ns = ?, content_sha256 = ?, "
                        "frontmatter_json = ?, tags_json = ?, wikilinks_json = ?, embeds_json = ?, "
                        "updated_at = ? WHERE id = ?",
                        (vf.mtime_ns, vf.sha256, fm_json, tags_json, links_json, embeds_json, now, str(ex["id"])),
                    )
                    to_index.append((source_id, next_version, mirror_sha, new_key, target_path))
                    updated_count += 1

            conn.execute(
                "UPDATE obsidian_course_bindings SET last_mount_scan_at = ?, updated_at = ? "
                "WHERE notebook_id = ?",
                (now, now, notebook_id),
            )

    for source_id, version, mirror_sha, storage_key, target_path in to_index:
        try:
            _index_markdown_mirror_sync(
                manager,
                initial_root=initial_root,
                notebook_id=notebook_id,
                source_id=source_id,
                source_version=version,
                source_sha256=mirror_sha,
                storage_key=storage_key,
                mirror_path=target_path,
            )
        except Exception as exc:
            logger.warning("Failed to index Obsidian live source %s: %s", source_id, exc)
            warnings.append(f"部分笔记索引失败（{source_id[:8]}）：{exc}")

    return {
        "mount_enabled": True,
        "matched_count": len(matched_files),
        "scan_complete": scan_complete,
        "added": added_count,
        "updated": updated_count,
        "unchanged": unchanged_count,
        "removed": removed_count,
        "warnings": warnings,
        "scanned_at": now,
    }


def refresh_mounted_obsidian_files_fast(manager: WorkspaceManager, notebook_id: str) -> int:
    """Fast mtime check on already-mounted Obsidian files for a course before chat retrieval.

    Only re-reads and re-indexes files whose mtime_ns actually changed on disk (<2ms when unchanged).
    """
    from ...cloud import policy

    if policy.CLOUD:
        return 0
    with manager.lease() as store:
        initial_root = store.root
        with store.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT l.id, l.source_id, l.rel_path, l.file_mtime_ns, l.content_sha256, "
                "s.version, s.storage_key, v.root_path AS vault_root_path, v.enabled AS vault_enabled "
                "FROM obsidian_live_links l "
                "JOIN sources s ON s.id = l.source_id "
                "JOIN obsidian_vaults v ON v.id = l.vault_id "
                "JOIN obsidian_course_bindings b ON b.notebook_id = l.notebook_id AND b.vault_id = l.vault_id "
                "WHERE l.notebook_id = ? AND b.mount_enabled = 1",
                (notebook_id,),
            ).fetchall()
    if not rows:
        return 0

    changed: list[tuple[dict[str, Any], Path, int, str, str]] = []
    for row in rows:
        if not int(row["vault_enabled"]):
            continue
        vault_root = Path(str(row["vault_root_path"]))
        if not vault_root.is_dir():
            continue
        abs_path = (vault_root / Path(*PurePosixPath(str(row["rel_path"])).parts)).resolve(strict=False)
        if not abs_path.is_file() or not abs_path.is_relative_to(vault_root.resolve(strict=False)):
            continue
        try:
            st = abs_path.stat()
        except OSError:
            continue
        if st.st_mtime_ns == int(row["file_mtime_ns"]):
            continue
        try:
            text, sha, _ = read_vault_markdown_tolerant(abs_path)
        except OSError:
            continue
        if sha == str(row["content_sha256"]):
            continue
        changed.append((dict(row), abs_path, st.st_mtime_ns, text, sha))

    if not changed:
        return 0

    now = utc_now()
    to_index: list[tuple[str, int, str, str, Path]] = []
    with manager.lease() as store:
        if store.root != initial_root:
            return 0
        with source_file_transaction(store) as (conn, new_files):
            for item, _abs_path, mtime_ns, text, sha in changed:
                source_id = str(item["source_id"])
                storage_key = str(item["storage_key"])
                current = conn.execute(
                    "SELECT 1 FROM obsidian_live_links l JOIN sources s ON s.id = l.source_id "
                    "JOIN obsidian_vaults v ON v.id = l.vault_id "
                    "WHERE l.id = ? AND l.source_id = ? AND l.notebook_id = ? "
                    "AND s.version = ? AND s.storage_key = ? AND v.enabled = 1 AND v.root_path = ?",
                    (str(item["id"]), source_id, notebook_id, item["version"], storage_key, item["vault_root_path"]),
                ).fetchone()
                if current is None:
                    continue
                next_version = int(item["version"]) + 1
                encoded_bytes = text.encode("utf-8", errors="replace")
                mirror_sha = hashlib.sha256(encoded_bytes).hexdigest()
                new_key, target_path = _write_managed_source_copy(
                    store, new_files, notebook_id=notebook_id, source_id=source_id,
                    suffix=".md", raw=encoded_bytes,
                )
                parsed = parse_obsidian_markdown(text)
                conn.execute(
                    "UPDATE sources SET storage_key = ?, size = ?, sha256 = ?, version = ?, "
                    "index_status = 'not_indexed' WHERE id = ? AND notebook_id = ?",
                    (new_key, len(encoded_bytes), mirror_sha, next_version, source_id, notebook_id),
                )
                conn.execute("INSERT INTO superseded_source_files (storage_key) VALUES (?)", (storage_key,))
                conn.execute(
                    "UPDATE obsidian_live_links SET file_mtime_ns = ?, content_sha256 = ?, "
                    "frontmatter_json = ?, tags_json = ?, wikilinks_json = ?, embeds_json = ?, "
                    "updated_at = ? WHERE id = ?",
                    (
                        mtime_ns,
                        sha,
                        json.dumps(parsed.frontmatter, ensure_ascii=False),
                        json.dumps(parsed.tags, ensure_ascii=False),
                        json.dumps(parsed.wikilinks, ensure_ascii=False),
                        json.dumps(parsed.embeds, ensure_ascii=False),
                        now,
                        str(item["id"]),
                    ),
                )
                to_index.append((source_id, next_version, mirror_sha, new_key, target_path))

    for source_id, version, mirror_sha, storage_key, target_path in to_index:
        try:
            _index_markdown_mirror_sync(
                manager,
                initial_root=initial_root,
                notebook_id=notebook_id,
                source_id=source_id,
                source_version=version,
                source_sha256=mirror_sha,
                storage_key=storage_key,
                mirror_path=target_path,
            )
        except Exception as exc:
            logger.warning("Fast refresh re-index failed for %s: %s", source_id, exc)
    return len(to_index)


def expand_obsidian_wikilink_neighbors(
    manager: WorkspaceManager,
    notebook_id: str,
    ranked: list[RankedChunk],
    all_chunks: Sequence[StoredChunk],
    *,
    max_neighbors: int = 2,
) -> tuple[list[RankedChunk], list[dict[str, str]]]:
    """Expand 1-hop [[wikilink]] forward/backlink neighbors among course-mounted Obsidian sources."""
    from ...cloud import policy

    if policy.CLOUD or not ranked or max_neighbors <= 0:
        return ranked, []

    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT l.source_id, l.rel_path, l.wikilinks_json "
                "FROM obsidian_live_links AS l "
                "JOIN obsidian_course_bindings AS b ON b.notebook_id = l.notebook_id AND b.vault_id = l.vault_id "
                "JOIN obsidian_vaults AS v ON v.id = l.vault_id "
                "WHERE l.notebook_id = ? AND b.mount_enabled = 1 AND v.enabled = 1",
                (notebook_id,),
            ).fetchall()
    if not rows:
        return ranked, []

    source_to_rel: dict[str, str] = {}
    rel_to_source: dict[str, str] = {}
    stem_to_sources: dict[str, list[str]] = {}
    forward_links: dict[str, list[str]] = {}
    for row in rows:
        sid = str(row["source_id"])
        rel = str(row["rel_path"])
        source_to_rel[sid] = rel
        rel_to_source[rel.lower()] = sid
        stem = PurePosixPath(rel).stem.lower()
        stem_to_sources.setdefault(stem, []).append(sid)
        try:
            links = json.loads(str(row["wikilinks_json"] or "[]"))
        except ValueError:
            links = []
        forward_links[sid] = [str(item) for item in links if isinstance(item, str) and item.strip()]

    def _resolve_target_source(link_target: str) -> str | None:
        clean = link_target.replace("\\", "/").strip("/")
        if not clean:
            return None
        cand_rel = (f"{clean}.md" if not clean.lower().endswith(".md") else clean).lower()
        if cand_rel in rel_to_source:
            return rel_to_source[cand_rel]
        stem = PurePosixPath(clean).stem.lower()
        cands = stem_to_sources.get(stem, [])
        return cands[0] if cands else None

    # Build bidirectional 1-hop adjacency strictly within mounted sources of this course
    neighbors_map: dict[str, list[tuple[str, str]]] = {}
    for src_id, targets in forward_links.items():
        for tgt in targets:
            tgt_sid = _resolve_target_source(tgt)
            if tgt_sid and tgt_sid != src_id:
                neighbors_map.setdefault(src_id, []).append((tgt_sid, "outlink"))
                neighbors_map.setdefault(tgt_sid, []).append((src_id, "backlink"))

    already_hit_sources = {rc.chunk.source_id for rc in ranked}
    chunks_by_source: dict[str, list[StoredChunk]] = {}
    for ch in all_chunks:
        chunks_by_source.setdefault(ch.source_id, []).append(ch)

    expanded_chunks: list[RankedChunk] = []
    expanded_meta: list[dict[str, str]] = []
    seen_neighbor_sources: set[str] = set()
    base_score = min((rc.score for rc in ranked), default=0.5) * 0.85

    for rc in ranked:
        hit_sid = rc.chunk.source_id
        if hit_sid not in source_to_rel:
            continue
        for nbr_sid, relation in neighbors_map.get(hit_sid, ()):
            if nbr_sid in already_hit_sources or nbr_sid in seen_neighbor_sources:
                continue
            nbr_chunks = chunks_by_source.get(nbr_sid)
            if not nbr_chunks:
                continue
            seen_neighbor_sources.add(nbr_sid)
            best_chunk = sorted(nbr_chunks, key=lambda c: c.ordinal)[0]
            expanded_chunks.append(
                RankedChunk(
                    chunk=best_chunk,
                    score=max(0.15, round(base_score - 0.01 * len(expanded_chunks), 4)),
                )
            )
            expanded_meta.append(
                {
                    "from_source_id": hit_sid,
                    "from_rel_path": source_to_rel[hit_sid],
                    "to_source_id": nbr_sid,
                    "to_rel_path": source_to_rel.get(nbr_sid, ""),
                    "relation": relation,
                }
            )
            if len(expanded_chunks) >= max_neighbors:
                break
        if len(expanded_chunks) >= max_neighbors:
            break

    if not expanded_chunks:
        return ranked, []
    return [*ranked, *expanded_chunks], expanded_meta
