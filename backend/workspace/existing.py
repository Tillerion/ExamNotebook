"""Inspect a closed, local workspace without initializing it or importing its config."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Iterator

from filelock import FileLock, Timeout

from . import db
from .common import WorkspaceError
from .providers.crypto import can_decrypt_locally


def instance_lock(path: Path) -> FileLock:
    # A temp directory may differ between the desktop and the service.
    # Use one stable location beside the real directory, including empty targets.
    path = path.resolve()
    name = hashlib.sha256(os.fsencode(os.path.normcase(str(path)))).hexdigest()
    lock = FileLock(path.parent / f".examnotebook-{name}.lock",
                    timeout=0, thread_local=False)
    try:
        lock.acquire()
    except Timeout:
        raise WorkspaceError(409, "workspace_busy", "目录正由另一实例使用，请退出旧应用和服务后重试。") from None
    except OSError:
        raise WorkspaceError(503, "lock_failed", "无法检查目录占用，请确认工作区的父目录可写。") from None
    return lock


@contextmanager
def reserved_database(path: Path) -> Iterator[sqlite3.Connection]:
    # mode=rw never creates a missing file. A separate reader performs the backup
    # while this connection excludes writers (including non-cooperating SQLite clients).
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0,
                                     isolation_level=None)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise WorkspaceError(409, "workspace_busy", "数据库正在使用，请关闭其他应用后重试。") from None
        raise WorkspaceError(422, "invalid_workspace", "无法校验工作区数据库，请检查完整性与读写权限。") from None


@lru_cache(maxsize=8)
def expected_columns(version: int):
    # Derive historical column sets from our own DDL, never from the selected file.
    with closing(sqlite3.connect(":memory:")) as conn:
        for number, _, statements in db.MIGRATIONS:
            if number <= version:
                for sql in statements:
                    conn.execute(sql)
        return {name: {r[1] for r in conn.execute(f"PRAGMA table_info({name})")}
                for name, in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def _invalid() -> WorkspaceError:
    return WorkspaceError(422, "invalid_workspace", "请选择完整的 ExamNotebook 工作区，需包含原件目录和有效数据库。")


@contextmanager
def _startup_reader(path: Path) -> Iterator[sqlite3.Connection]:
    # Even mode=ro can create or rewrite -shm. Rebuild the WAL index only on
    # a private copy, then recheck the real database under its writer lock.
    wal = Path(f"{path}-wal")
    if wal.exists():
        def stamp(file: Path) -> tuple[int, int, int, int]:
            info = file.stat()
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

        with tempfile.TemporaryDirectory(prefix="examnotebook-startup-") as directory:
            snapshot = Path(directory) / path.name
            before = stamp(path), stamp(wal)
            shutil.copyfile(path, snapshot)
            shutil.copyfile(wal, Path(directory) / wal.name)
            if before != (stamp(path), stamp(wal)):
                raise WorkspaceError(409, "workspace_busy", "数据库正在变化，请关闭其他应用后重试。")
            with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True, timeout=0)) as conn:
                yield conn
        return

    query = "?mode=ro" if Path(f"{path}-journal").exists() else "?mode=ro&immutable=1"
    with closing(sqlite3.connect(path.as_uri() + query, uri=True, timeout=0)) as conn:
        yield conn


def is_new_workspace(store: db.WorkspaceStore, *, configured: bool) -> bool:
    """Reject invalid roots before initialization. Only a blank, unregistered root is new."""
    path = store.db_path
    try:
        if not path.is_file():
            blank = not store.root.exists() or (
                store.root.is_dir() and next(store.root.iterdir(), None) is None
            )
            if not configured and blank:
                return True
            raise WorkspaceError(
                503, "workspace_missing",
                "工作区目录或数据库文件缺失。请保留现有文件，检查存储位置或从完整备份恢复。",
            )
        if not path.stat().st_size or path.resolve() != path:
            raise WorkspaceError(422, "invalid_workspace", "工作区数据库为空或路径异常，请从完整备份恢复。")
        with _startup_reader(path) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            validate_schema(conn, allow_upgrade=True, full=False)
    except (OSError, sqlite3.Error) as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise WorkspaceError(409, "workspace_busy", "数据库正在使用，请关闭其他应用后重试。") from None
        raise WorkspaceError(422, "invalid_workspace", "无法校验工作区，请检查目录权限或从完整备份恢复。") from None
    # Keep the fail-fast writer check, but only after recognizing the database.
    with reserved_database(path) as conn:
        validate_schema(conn, allow_upgrade=True, full=False)
    return False


def validate_schema(conn: sqlite3.Connection, *, allow_upgrade: bool, full: bool = True) -> int:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    latest = db.MIGRATIONS[-1][0]
    if version > latest:
        raise WorkspaceError(409, "newer_workspace", "数据库版本较新，请使用新版应用打开。")
    if version < 1:
        raise _invalid()
    history = conn.execute("SELECT version,name FROM schema_migrations ORDER BY version").fetchall()
    if history != [(v, name) for v, name, _ in db.MIGRATIONS if v <= version]:
        raise _invalid()
    tables = {name for name, in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    for table, columns in expected_columns(version).items():
        if table not in tables or not columns.issubset({r[1] for r in conn.execute(f"PRAGMA table_info({table})")}):
            raise _invalid()
    if full and (conn.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                 or conn.execute("PRAGMA foreign_key_check").fetchone()):
        raise _invalid()
    if version < latest and not allow_upgrade:
        raise WorkspaceError(409, "upgrade_copy", "旧版数据库请用「复制为独立副本」，只升级副本并保留原库。")
    return version


def identity(path: Path) -> str:
    info = path.stat()
    return f"{info.st_dev}:{info.st_ino}"


def validate_originals(conn: sqlite3.Connection, store: db.WorkspaceStore, version: int) -> str:
    """Verify every registered original and ready audio recording, fingerprinting the ordered manifest."""
    from .forge.audio_service import validate_audio_recordings
    from .sources import _note_source_hash, source_path

    digest = hashlib.sha256()
    note_column = "note_id" if version >= 6 else "NULL"
    for source_id, key, size, sha, note_id in conn.execute(
        f"SELECT id,storage_key,size,sha256,{note_column} FROM sources ORDER BY id"
    ):
        original = source_path(store, {"storage_key": key})
        if original != store.originals / key or not original.is_file() or original.stat().st_size != size:
            raise WorkspaceError(422, "missing_original", "来源原件缺失或大小不符，请核对并同步外部修改或恢复完整的工作区。")
        raw_hash, actual_size = db._sha256_file(original)
        if actual_size != size or (_note_source_hash(note_id, raw_hash) if note_id else raw_hash) != sha:
            raise WorkspaceError(422, "damaged_original", "来源原件内容不符，请核对并同步外部修改或恢复完整的工作区。")
        digest.update(json.dumps([source_id, key, size, sha, note_id]).encode())
    verified_audio, audio_issues = validate_audio_recordings(conn, store.root, version)
    if audio_issues:
        first = audio_issues[0]
        code = "missing_audio_recording" if first["code"] == "missing" else "damaged_audio_recording"
        names = "、".join(item["title"] or item["id"] for item in audio_issues[:3])
        more = f"等 {len(audio_issues)} 条" if len(audio_issues) > 3 else ""
        raise WorkspaceError(
            422,
            code,
            f"音频概览文件缺失或已截短损坏（{names}{more}：{first['detail']}），请先恢复或重新合成后再迁移/打开。",
        )
    for audio_id, storage_key, actual_size, actual_sha in verified_audio:
        digest.update(json.dumps(["audio", audio_id, storage_key, actual_size, actual_sha]).encode())
    return digest.hexdigest()


def _inspect(conn: sqlite3.Connection, store: db.WorkspaceStore, version: int):
    courses = conn.execute("SELECT id,title,updated_at FROM notebooks ORDER BY id").fetchall()
    providers = conn.execute("SELECT api_key_encrypted FROM provider_configs ORDER BY id").fetchall() if version >= 9 else []
    readable = locked = 0
    for encrypted, in providers:
        if encrypted:
            if can_decrypt_locally(encrypted):
                readable += 1
            else:
                locked += 1
    digest = hashlib.sha256(json.dumps([courses, providers]).encode())
    manifest = validate_originals(conn, store, version)
    digest.update(manifest.encode())
    return dict(version=version, courses=len(courses), providers=len(providers),
                keys_readable=readable, keys_locked=locked), digest.hexdigest(), manifest


@contextmanager
def inspect_workspace(manager, source: str, target: str | None):
    root = db._parse_target_path(source)
    manager._validate_workspace_root(root)
    current = manager._store.root
    if db._overlaps(root, current) or root == root.parent:
        raise WorkspaceError(422, "overlapping_path", "已有工作区不能与当前目录相同或互相包含。")
    store = db.WorkspaceStore(root)
    if not store.db_path.is_file() or not store.originals.is_dir() or not store.db_path.stat().st_size:
        raise _invalid()
    for folder in (*db.DATA_FOLDERS, "staging", "previews"):
        if (root / folder).exists() and not (root / folder).is_dir():
            raise _invalid()
    for name in (*db.DATA_FOLDERS, "staging", "previews", "workspace.sqlite3", "workspace.sqlite3-wal",
                 "workspace.sqlite3-shm", "workspace.sqlite3-journal"):
        entry = root / name
        if entry.is_symlink() or entry.resolve() != entry:
            raise _invalid()
    if any((parent / "workspace.sqlite3").exists() for parent in root.parents):
        raise WorkspaceError(422, "overlapping_path", "请选择工作区根目录，不能使用嵌套工作区。")
    if store.db_path.stat().st_nlink > 1:
        raise _invalid()
    db._check_directory_access(root)
    destination = root
    if target is not None:
        destination, anchor = manager._validate_target(target)
        if db._overlaps(root, destination):
            raise WorkspaceError(422, "overlapping_path", "副本与来源不能相同或互相包含。")
        manager._check_free_space(anchor, store=store)
    lock = instance_lock(root)
    try:
        with reserved_database(store.db_path) as conn:
            version = validate_schema(conn, allow_upgrade=target is not None)
            summary, digest, manifest = _inspect(conn, store, version)
            summary.update(current_path=str(current), source=str(root), path=str(destination))
            proof = [identity(store.db_path), digest, summary]
            summary["confirmation"] = hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()
            yield store, destination, summary, lock, manifest
    finally:
        if manager._root_lock is not lock:
            lock.release()
