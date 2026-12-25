import hashlib
import json
import sqlite3
import threading
import uuid
from collections import namedtuple
from os import stat_result
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    WorkspaceStore,
    get_workspace,
    register_workspace_errors,
    require_notebook,
    utc_now,
    verify_workspace_action,
)
from backend.workspace.settings import router as settings_router
from backend.workspace import db as workspace_db


DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])


def test_forge_study_migrations_preserve_v17_wrong_counts_and_notes(tmp_path, monkeypatch):
    store = WorkspaceStore(tmp_path / "legacy")
    with monkeypatch.context() as legacy:
        legacy.setattr(workspace_db, "MIGRATIONS", workspace_db.MIGRATIONS[:17])
        store.initialize()
    ids = _seed_sample_data(store)
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO forge_mistakes (id, notebook_id, question_fingerprint, question_type, stem, "
            "wrong_count, exam_origin_json, user_note, tags_json, created_at, updated_at) "
            "VALUES (?, ?, 'legacy-exam', 'fill_blank', '旧试卷题', 3, '{}', '我的提醒', '[\"旧标签\"]', ?, ?)",
            (str(uuid.uuid4()), ids["nb_active"], utc_now(), utc_now()),
        )
    store.initialize()
    with store.transaction() as conn:
        row = conn.execute("SELECT * FROM forge_mistakes").fetchone()
        assert row["wrong_count"] - row["wrong_count_offset"] == 2
        assert row["user_note"] == "我的提醒" and json.loads(row["tags_json"]) == ["旧标签"]
        assert conn.execute("SELECT tag FROM forge_mistake_tag_history").fetchone()["tag"] == "旧标签"
        assert row["saved_as_good"] == 0 and row["folder_id"] is None
        assert conn.execute("PRAGMA user_version").fetchone()[0] == workspace_db.MIGRATIONS[-1][0]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_migration_size_check_can_race_with_wal_checkpoint(tmp_path, monkeypatch):
    manager = WorkspaceManager(config_root=tmp_path / "config", data_root=tmp_path / "original")
    with manager.lease() as store:
        wal = Path(f"{store.db_path}-wal")
        actual_stat = Path.stat
        wal_accesses = 0

        def stat(path, *args, **kwargs):
            nonlocal wal_accesses
            if path == wal:
                wal_accesses += 1
                if wal_accesses == 1:
                    return stat_result((0,) * 10)
                raise FileNotFoundError(path)
            return actual_stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)
        assert manager._required_migration_bytes(store) >= store.db_path.stat().st_size
        assert wal_accesses == 1


def _seed_sample_data(store: WorkspaceStore) -> dict[str, str]:
    now = utc_now()
    nb_active = str(uuid.uuid4())
    nb_archived = str(uuid.uuid4())
    src_id = str(uuid.uuid4())
    note_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    msg1_id = str(uuid.uuid4())
    msg2_id = str(uuid.uuid4())

    payload = b"synthetic course note bytes for migration check\n"
    sha = hashlib.sha256(payload).hexdigest()
    storage_key = f"{nb_active}/{src_id}.txt"
    original_file = store.originals / storage_key
    original_file.parent.mkdir(parents=True, exist_ok=True)
    original_file.write_bytes(payload)

    # Rebuildable artifacts that should not be migrated.
    (store.previews / "stale.pdf").write_bytes(b"%PDF-1.4\n")
    (store.staging / "upload.part").write_bytes(b"partial")

    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (nb_active, "Macroeconomics", "Synthetic active course", 0, now, now),
        )
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (nb_archived, "Archived Course", "Hidden from nested lookup", 1, now, now),
        )
        conn.execute(
            "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
            "created_at, version, index_status, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                src_id,
                nb_active,
                "notes.txt",
                storage_key,
                "text/plain",
                len(payload),
                sha,
                now,
                1,
                "not_indexed",
                "text",
            ),
        )
        conn.execute(
            "INSERT INTO notes (id, notebook_id, title, markdown, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (note_id, nb_active, "Lecture 1", "# Equilibrium\n$P^* = 20$", now, now),
        )
        conn.execute(
            "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (conv_id, nb_active, "Study Session", now, now),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (msg1_id, conv_id, 1, "user", json.dumps({"text": "Explain equilibrium"}), now, "complete"),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (msg2_id, conv_id, 2, "assistant", json.dumps({"text": "Qd = Qs"}), now, "complete"),
        )

    return {
        "nb_active": nb_active,
        "nb_archived": nb_archived,
        "src_id": src_id,
        "storage_key": storage_key,
        "sha256": sha,
        "note_id": note_id,
        "conv_id": conv_id,
    }


def test_migration_8_preserves_legacy_messages_and_cascades_course_learning_data(
    tmp_path, monkeypatch,
):
    from backend.workspace import db

    store = db.WorkspaceStore(tmp_path / "version-seven")
    with monkeypatch.context() as old_version:
        old_version.setattr(db, "MIGRATIONS", db.MIGRATIONS[:7])
        store.initialize()
    with store.transaction(write=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        conn.execute(
            "INSERT INTO notebooks (id,title,created_at,updated_at) VALUES ('old','Existing','t','t')"
        )
        conn.execute(
            "INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) "
            "VALUES ('old-chat','old','Existing chat','t','t')"
        )
        conn.execute(
            "INSERT INTO messages (id,conversation_id,position,role,content_json,created_at,status) "
            "VALUES ('old-msg','old-chat',1,'assistant',?,'t','complete')",
            (json.dumps({"text": "old answer"}),),
        )
    store.initialize()
    store.initialize()
    with store.transaction(write=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.MIGRATIONS[-1][0]
        raw = conn.execute("SELECT content_json FROM messages WHERE id='old-msg'").fetchone()[0]
        assert json.loads(raw) == {"text": "old answer"}
        conn.execute("INSERT INTO notebook_learning_overrides VALUES ('old','{}','t')")
        conn.execute(
            "INSERT INTO course_learning_memories "
            "(id,notebook_id,question,topic_summary,key_takeaway,created_at,updated_at) "
            "VALUES ('old-memory','old','q','topic','takeaway','t','t')"
        )
        conn.execute("DELETE FROM notebooks WHERE id='old'")
        assert not conn.execute("SELECT * FROM notebook_learning_overrides").fetchall()
        assert not conn.execute("SELECT * FROM course_learning_memories").fetchall()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_migration_9_backfills_previously_unsupported_images_and_sheets(tmp_path, monkeypatch):
    from backend.workspace import db

    store = db.WorkspaceStore(tmp_path / "version-eight")
    with monkeypatch.context() as old_version:
        old_version.setattr(db, "MIGRATIONS", db.MIGRATIONS[:8])
        store.initialize()
    with store.transaction(write=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        conn.execute(
            "INSERT INTO notebooks (id,title,created_at,updated_at) VALUES ('old','Existing','t','t')"
        )
        for filename, kind in (
            ("scan.png", "image"), ("data.xlsx", "spreadsheet"), ("legacy.doc", "document")
        ):
            conn.execute(
                "INSERT INTO sources (id,notebook_id,filename,storage_key,mime,size,sha256,"
                "created_at,index_status,kind) VALUES (?,'old',?,?,'application/octet-stream',1,?,"
                "'t','unsupported',?)",
                (filename, filename, filename, filename, kind),
            )
    store.initialize()
    store.initialize()
    with store.transaction(write=False) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.MIGRATIONS[-1][0]
        assert dict(conn.execute("SELECT filename,index_status FROM sources").fetchall()) == {
            "scan.png": "not_indexed", "data.xlsx": "not_indexed", "legacy.doc": "not_indexed",
        }
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def _build_test_app(manager: WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(settings_router, prefix="/api/v1")

    @app.get("/api/v1/notebooks/{notebook_id}/probe")
    def read_probe(notebook_id: str, store: WorkspaceStore = Depends(get_workspace)):
        with store.transaction(write=False) as conn:
            row = require_notebook(conn, notebook_id)
            return {"id": row["id"], "title": row["title"]}

    @app.post("/api/v1/notebooks/{notebook_id}/probe", dependencies=[Depends(verify_workspace_action)])
    def write_probe(notebook_id: str, store: WorkspaceStore = Depends(get_workspace)):
        with store.transaction(write=True) as conn:
            row = require_notebook(conn, notebook_id)
            return {"ok": True, "id": row["id"]}

    @app.get("/api/v1/messages/verified")
    def legacy_phase0_error():
        raise HTTPException(status_code=404, detail="尚无经过校验的订阅回复")

    return app


def test_initialize_twice_and_numbered_migrations(tmp_path):
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    mgr1 = WorkspaceManager(config_root=cfg, data_root=data)

    with mgr1.lease() as store:
        ids = _seed_sample_data(store)
        store.initialize()

    # Re-create manager pointing at same paths; schema initialization must be idempotent.
    mgr2 = WorkspaceManager(config_root=cfg, data_root=data)
    with mgr2.lease() as store2:
        with store2.transaction(write=False) as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            assert {
                "notebooks",
                "source_folders",
                "sources",
                "source_chunks",
                "source_evidence_assets",
                "source_index_jobs",
                "source_cleanup_jobs",
                "notes",
                "conversations",
                "conversation_compactions",
                "messages",
                "answer_turns",
                "schema_migrations",
            }.issubset(tables)
            versions = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
            latest_ver = workspace_db.MIGRATIONS[-1][0]
            assert [row["version"] for row in versions] == list(range(1, latest_ver + 1))
            assert conn.execute("PRAGMA user_version").fetchone()[0] == latest_ver
            nb = conn.execute(
                "SELECT title FROM notebooks WHERE id = ?", (ids["nb_active"],)
            ).fetchone()
            assert nb["title"] == "Macroeconomics"


def test_foreign_keys_constraints_and_rollback(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError):
                conn.execute(
                    "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                    "VALUES (?, ?, ?, 0, ?, ?)",
                    (str(uuid.uuid4()), "ReadOnly", "", utc_now(), utc_now()),
                )

        nb_id = str(uuid.uuid4())
        with pytest.raises(RuntimeError):
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                    "VALUES (?, ?, ?, 0, ?, ?)",
                    (nb_id, "Rolled Back", "", utc_now(), utc_now()),
                )
                raise RuntimeError("abort write transaction")

        with store.transaction(write=False) as conn:
            assert (
                conn.execute("SELECT 1 FROM notebooks WHERE id = ?", (nb_id,)).fetchone()
                is None
            )

        with pytest.raises(sqlite3.IntegrityError):
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO notes (id, notebook_id, title, markdown, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (str(uuid.uuid4()), str(uuid.uuid4()), "Orphan", "text", utc_now(), utc_now()),
                )


def test_default_and_env_overrides_outside_repo(monkeypatch, tmp_path):
    local_app_data = tmp_path / "localappdata"
    phase0_dir = local_app_data / "ExamNotebook" / "phase0"
    phase0_dir.mkdir(parents=True)
    phase0_snapshot = phase0_dir / "last-live.json"
    phase0_snapshot.write_text('{"provider":"siwc_responses"}', encoding="utf-8")

    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.delenv("EXAMNOTEBOOK_CONFIG_DIR", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_DATA_DIR", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_MAX_UPLOAD_MIB", raising=False)

    mgr_default = WorkspaceManager()
    repo_root = Path(__file__).resolve().parents[2]
    default_workspace = (local_app_data / "ExamNotebook" / "workspace").resolve()
    assert not default_workspace.is_relative_to(repo_root)
    assert mgr_default.settings() == {
        "path": str(default_workspace),
        "default_path": str(default_workspace),
        "max_upload_bytes": 1024 * 1024 * 1024,
    }
    assert phase0_snapshot.read_text(encoding="utf-8") == '{"provider":"siwc_responses"}'

    cfg_override = tmp_path / "custom_cfg"
    data_override = tmp_path / "custom_data"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_override))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_override))
    monkeypatch.setenv("EXAMNOTEBOOK_MAX_UPLOAD_MIB", "0")

    mgr_override = WorkspaceManager()
    assert mgr_override.settings() == {
        "path": str(data_override.resolve()),
        "default_path": str((cfg_override / "workspace").resolve()),
        "max_upload_bytes": None,
    }


def test_require_notebook_active_missing_and_archived(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    with mgr.lease() as store:
        ids = _seed_sample_data(store)
        with store.transaction(write=False) as conn:
            active_row = require_notebook(conn, ids["nb_active"])
            assert active_row["id"] == ids["nb_active"]
            with pytest.raises(WorkspaceError) as missing_exc:
                require_notebook(conn, str(uuid.uuid4()))
            assert missing_exc.value.status == 404
            with pytest.raises(WorkspaceError) as archived_exc:
                require_notebook(conn, ids["nb_archived"])
            assert archived_exc.value.status == 404


def test_request_guard_and_structured_errors(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    with mgr.lease() as store:
        ids = _seed_sample_data(store)

    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    # Legacy Phase 0 error shape remains untouched.
    legacy = client.get("/api/v1/messages/verified")
    assert legacy.status_code == 404
    assert legacy.json() == {"detail": "尚无经过校验的订阅回复"}

    # Archived notebook nested lookup returns structured 404.
    archived_resp = client.get(f"/api/v1/notebooks/{ids['nb_archived']}/probe")
    assert archived_resp.status_code == 404
    assert archived_resp.json()["detail"]["code"] == "not_found"

    # Guard rejects missing/mismatched Origin or missing X-ExamNotebook-Action.
    target = str(tmp_path / "migrated")
    assert client.put("/api/v1/settings/storage", json={"path": target}).status_code == 403
    assert (
        client.put(
            "/api/v1/settings/storage",
            json={"path": target},
            headers={
                "Origin": "http://localhost",
                "X-ExamNotebook-Action": "workspace",
            },
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/v1/settings/storage",
            json={"path": target},
            headers={
                "Origin": "http://127.0.0.1",
                "X-ExamNotebook-Action": "generate",
            },
        ).status_code
        == 403
    )

    # Extra/empty payload mapped to structured 422.
    bad_payload = client.put(
        "/api/v1/settings/storage",
        json={"path": "   ", "extra": 1},
        headers={
            "Origin": "http://127.0.0.1",
            "X-ExamNotebook-Action": "workspace",
        },
    )
    assert bad_payload.status_code == 422
    assert bad_payload.json()["detail"]["code"] == "invalid_input"


def test_migrate_rejects_invalid_repo_overlapping_occupied_and_low_space(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    current = tmp_path / "current_root"
    mgr = WorkspaceManager(config_root=cfg, data_root=current)
    with mgr.lease() as store:
        _seed_sample_data(store)

    repo_root = Path(__file__).resolve().parents[2]
    existing_file = tmp_path / "not_a_dir.txt"
    existing_file.write_text("file", encoding="utf-8")
    occupied_dir = tmp_path / "occupied"
    occupied_dir.mkdir()
    (occupied_dir / "keep.txt").write_text("occupied", encoding="utf-8")

    # Relative path
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(Path("relative/workspace"))
    assert exc.value.status == 422

    # File instead of directory
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(existing_file)
    assert exc.value.status == 422

    # Inside resolved repo path (even with .. traversal)
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(repo_root / "backend" / ".." / "data_inside_repo")
    assert exc.value.status == 422

    # Overlapping parent or child of current root
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(current / "nested")
    assert exc.value.status == 422
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(tmp_path)
    assert exc.value.status == 422

    # Same path
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(current)
    assert exc.value.status == 409

    # Occupied target
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(occupied_dir)
    assert exc.value.status == 409

    # Low usable free space
    low_space_target = tmp_path / "low_space_target"
    monkeypatch.setattr(
        "backend.workspace.db.shutil.disk_usage",
        lambda _path: DiskUsage(total=10_000_000, used=9_999_990, free=10),
    )
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(low_space_target)
    assert exc.value.status == 409
    assert not low_space_target.exists()
    assert mgr.settings()["path"] == str(current.resolve())


def test_real_migration_db_and_originals_and_restart(tmp_path):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old_root"
    new_root = tmp_path / "new_root"
    phase0_marker = cfg / "phase0" / "last-live.json"
    phase0_marker.parent.mkdir(parents=True)
    phase0_marker.write_text('{"keep":true}', encoding="utf-8")

    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    with mgr.lease() as store:
        ids = _seed_sample_data(store)
        expected_bytes = (store.originals / ids["storage_key"]).read_bytes()

    client = TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")
    headers = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}
    res = client.put("/api/v1/settings/storage", json={"path": str(new_root)}, headers=headers)
    assert res.status_code == 200
    assert res.json() == {
        "path": str(new_root.resolve()),
        "default_path": str(old_root.resolve()),
        "previous_path": str(old_root.resolve()),
        "max_upload_bytes": mgr.settings()["max_upload_bytes"],
    }
    assert client.get("/api/v1/settings/storage").json() == res.json()

    # Old root and Phase 0 data are preserved.
    assert (old_root / "originals" / ids["storage_key"]).read_bytes() == expected_bytes
    assert phase0_marker.read_text(encoding="utf-8") == '{"keep":true}'

    # New root has verified SQLite data and originals, while previews/staging are fresh empty dirs.
    restarted = WorkspaceManager(config_root=cfg, data_root=old_root)
    assert restarted.settings()["path"] == str(new_root.resolve())
    with restarted.lease() as new_store:
        assert (new_store.originals / ids["storage_key"]).read_bytes() == expected_bytes
        assert list(new_store.previews.iterdir()) == []
        assert list(new_store.staging.iterdir()) == []
        with new_store.transaction(write=False) as conn:
            nb = require_notebook(conn, ids["nb_active"])
            assert nb["title"] == "Macroeconomics"
            msgs = conn.execute(
                "SELECT position, role, content_json FROM messages "
                "WHERE conversation_id = ? ORDER BY position ASC",
                (ids["conv_id"],),
            ).fetchall()
            assert [(m["position"], m["role"]) for m in msgs] == [(1, "user"), (2, "assistant")]


def test_migration_exclusive_lease_blocks_and_returns_409(monkeypatch, tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "old")
    with mgr.lease() as store:
        _seed_sample_data(store)

    entered_copy = threading.Event()
    allow_finish = threading.Event()
    original_copy = mgr._copy_originals

    def paused_copy(src_originals: Path, dst_originals: Path):
        entered_copy.set()
        assert allow_finish.wait(timeout=5)
        return original_copy(src_originals, dst_originals)

    monkeypatch.setattr(mgr, "_copy_originals", paused_copy)

    errors: list[Exception] = []

    def run_migrate():
        try:
            mgr.migrate(tmp_path / "new")
        except Exception as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    worker = threading.Thread(target=run_migrate)
    worker.start()
    assert entered_copy.wait(timeout=5)

    try:
        with pytest.raises(WorkspaceError) as exc:
            with mgr.lease():
                pass
        assert exc.value.status == 409
    finally:
        allow_finish.set()
        worker.join(timeout=5)

    assert not errors
    assert mgr.settings()["path"] == str((tmp_path / "new").resolve())

    # Holding a lease also rejects a competing migrate() with 409.
    with mgr.lease():
        with pytest.raises(WorkspaceError) as exc:
            mgr.migrate(tmp_path / "newer")
        assert exc.value.status == 409


def test_migration_failure_cleans_artifacts_and_preserves_old_root(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old"
    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    with mgr.lease() as store:
        ids = _seed_sample_data(store)
        expected_bytes = (store.originals / ids["storage_key"]).read_bytes()

    def failing_copy(_src_originals: Path, _dst_originals: Path):
        raise OSError("simulated disk write error")

    monkeypatch.setattr(mgr, "_copy_originals", failing_copy)

    # 1) Non-existent target is removed cleanly on failure.
    missing_target = tmp_path / "missing_parent" / "new_target"
    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(missing_target)
    assert exc.value.status == 500
    assert not (tmp_path / "missing_parent").exists()

    # 2) Pre-existing empty target stays empty and is NOT deleted itself.
    preexisting = tmp_path / "existing_empty"
    preexisting.mkdir()
    with pytest.raises(WorkspaceError):
        mgr.migrate(preexisting)
    assert preexisting.is_dir()
    assert list(preexisting.iterdir()) == []

    # Location config was never written and old root remains fully usable.
    assert not mgr.location_file.exists()
    assert mgr.settings()["path"] == str(old_root.resolve())
    with mgr.lease() as store:
        assert (store.originals / ids["storage_key"]).read_bytes() == expected_bytes
        with store.transaction(write=False) as conn:
            assert require_notebook(conn, ids["nb_active"])["title"] == "Macroeconomics"


def test_migration_foreign_file_not_overwritten_or_removed(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old"
    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    with mgr.lease() as store:
        ids = _seed_sample_data(store)

    target = tmp_path / "existing_target"
    target.mkdir()
    foreign_file = target / "originals" / ids["storage_key"]
    original_copy = mgr._copy_originals

    def inject_foreign_during_staging(src_originals: Path, dst_originals: Path):
        result = original_copy(src_originals, dst_originals)
        foreign_file.parent.mkdir(parents=True, exist_ok=True)
        foreign_file.write_bytes(b"foreign-user-data-must-survive")
        return result

    monkeypatch.setattr(mgr, "_copy_originals", inject_foreign_during_staging)

    with pytest.raises(WorkspaceError) as exc:
        mgr.migrate(target)
    assert exc.value.status == 409
    assert foreign_file.read_bytes() == b"foreign-user-data-must-survive"
    assert not mgr.location_file.exists()
    assert mgr.settings()["path"] == str(old_root.resolve())


def test_persisted_location_missing_db_does_not_initialize_empty_workspace(tmp_path):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old"
    new_root = tmp_path / "migrated"
    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    with mgr.lease() as store:
        _seed_sample_data(store)
    mgr.migrate(new_root)

    db_file = new_root / "workspace.sqlite3"
    assert db_file.is_file()
    db_file.unlink()

    with pytest.raises(WorkspaceError) as exc:
        WorkspaceManager(config_root=cfg)
    assert exc.value.status == 503
    assert not db_file.exists()


def test_startup_explicit_root_rejects_config_and_phase0_overlap(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    for invalid_root in (
        cfg,
        tmp_path,
        cfg / "other",
        cfg / "phase0",
        cfg / "phase0" / "nested",
    ):
        with pytest.raises(WorkspaceError) as exc:
            WorkspaceManager(config_root=cfg, data_root=invalid_root)
        assert exc.value.status == 422

    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    for env_invalid in (cfg, cfg / "phase0", cfg / "other"):
        monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(env_invalid))
        with pytest.raises(WorkspaceError) as exc:
            WorkspaceManager()
        assert exc.value.status == 422


def test_migration_to_existing_empty_directory(tmp_path):
    manager = WorkspaceManager(config_root=tmp_path / "cfg")
    with manager.lease() as store:
        ids = _seed_sample_data(store)
        expected = (store.originals / ids["storage_key"]).read_bytes()

    target = tmp_path / "selected-empty-folder"
    target.mkdir()
    migrated = manager.migrate(target)
    assert migrated.root == target.resolve()
    assert (migrated.originals / ids["storage_key"]).read_bytes() == expected


def test_migration_publication_failure_leaves_foreign_file(monkeypatch, tmp_path):
    manager = WorkspaceManager(config_root=tmp_path / "cfg")
    target = tmp_path / "new-folder"
    foreign = target / "foreign.txt"

    def fail_location_write(_target):
        foreign.write_bytes(b"created by another process")
        raise OSError("simulated failure writing the location")

    monkeypatch.setattr(manager, "_write_location_atomically", fail_location_write)
    with pytest.raises(WorkspaceError):
        manager.migrate(target)
    assert foreign.read_bytes() == b"created by another process"
    assert list(target.iterdir()) == [foreign]
    assert not manager.location_file.exists()


def test_v35_upgrade_and_note_receipt_replay_across_reopen(tmp_path, monkeypatch):
    from backend.workspace.notes import router as notes_router

    with monkeypatch.context() as legacy:
        legacy.setattr(workspace_db, "MIGRATIONS", tuple(m for m in workspace_db.MIGRATIONS if m[0] <= 35))
        manager = WorkspaceManager(config_root=tmp_path / "config", data_root=tmp_path / "data")
        with manager.lease() as store:
            ids = _seed_sample_data(store)
            with store.transaction() as conn:
                assert conn.execute("PRAGMA user_version").fetchone()[0] == 35
                old = conn.execute("SELECT markdown FROM notes WHERE id=?", (ids["note_id"],)).fetchone()[0]
    path = f"/api/v1/notebooks/{ids['nb_active']}/notes/{ids['note_id']}"
    body = {"request_id": str(uuid.uuid4()), "append_markdown": "只追加一次"}
    headers = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}
    for _ in range(2):
        app = FastAPI()
        app.state.workspace = WorkspaceManager(config_root=tmp_path / "config", data_root=tmp_path / "data")
        app.include_router(notes_router, prefix="/api/v1")
        register_workspace_errors(app)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            response = client.patch(path, json=body, headers=headers)
            assert response.status_code == 200
            assert client.get(path).json()["markdown"] == old + "\n\n---\n\n只追加一次"
            with app.state.workspace.lease() as store, store.transaction() as conn:
                assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
                assert conn.execute("SELECT count(*) FROM note_save_receipts").fetchone()[0] == 1


def test_welcome_persists_per_workspace_without_credentials_or_download(tmp_path, monkeypatch):
    from backend.workspace.knowledge import embeddings
    from backend.workspace.providers import registry

    def unexpected(*args, **kwargs):
        pytest.fail("welcome must not load secrets or weights")

    monkeypatch.setattr(registry, "decrypt_secret", unexpected)
    monkeypatch.setattr(embeddings, "_get_model", unexpected)
    config, data = tmp_path / "config", tmp_path / "data"
    mgr = WorkspaceManager(config_root=config, data_root=data)
    api = "/api/v1/settings/welcome"
    headers = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}
    with TestClient(_build_test_app(mgr), base_url="http://127.0.0.1") as client:
        info = client.get(api).json()
        assert info["image"] == "local_ocr" and info["pdf"] == info["office"] == "builtin"
        assert info["retrieval"] == "auto" and info["embedding"] == "local_onnx"
        assert info["status"] == "new" and info["writable"] and info["channels"] == 0
        assert client.put(api, json={"status": "skipped"}).status_code == 403
        assert client.put(api, headers=headers, json={"status": "skipped"}).is_success
    restarted = WorkspaceManager(config_root=config, data_root=data)
    with TestClient(_build_test_app(restarted), base_url="http://127.0.0.1") as client:
        assert client.get(api).json()["status"] == "skipped"
        assert client.put(api, headers=headers, json={"status": "completed"}).is_success
        assert client.get(api).json()["status"] == "completed"
    other = WorkspaceManager(config_root=tmp_path / "config2", data_root=tmp_path / "other")
    assert TestClient(_build_test_app(other)).get(api).json()["status"] == "new"


def test_forge_tool_order_survives_restart_and_preserves_empty_selection(tmp_path):
    config, data = tmp_path / "config", tmp_path / "data"
    url = "/api/v1/settings/forge-tools"
    headers = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}

    def open_client():
        mgr = WorkspaceManager(config_root=config, data_root=data)
        return TestClient(_build_test_app(mgr), base_url="http://127.0.0.1")

    with open_client() as client:
        assert client.get(url).json() is None
        assert client.put(url, json={"tools": []}).status_code == 403
        assert client.put(url, headers=headers, json={"tools": ["bad id"]}).status_code == 422
        resp = client.put(url, headers=headers, json={"tools": ["quiz", "future-tool", "quiz"]})
        assert resp.json() == {"tools": ["quiz", "future-tool"]}
    with open_client() as client:
        assert client.get(url).json() == {"tools": ["quiz", "future-tool"]}
        assert client.put(url, headers=headers, json={"tools": []}).is_success
    with open_client() as client:
        assert client.get(url).json() == {"tools": []}


def test_desktop_preferences_isolated_validated_and_ordered(tmp_path):
    api = "/api/v1/settings/desktop-preferences"
    headers = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}

    def client(folder):
        manager = WorkspaceManager(config_root=tmp_path / folder / "cfg", data_root=tmp_path / folder / "db")
        return TestClient(_build_test_app(manager), base_url=headers["Origin"])

    with client("a") as first:
        result = first.get(api)
        assert result.status_code == 200
        initial = result.json()
        assert initial["preferences"] is None and initial["revision"] == 0
        prefs = dict(themeMode="system", accentColor="custom", customAccentHex="#316abc",
                     readingWidth="wide", shortcuts={"chat": "Alt+P"}, readingSize=17.6, readingSpacing=1.71, readingPaper="warm",
                     readingZhFont="wenyuan-rounded", readingLatinFont="outfit", uiZhFont="wenyuan-rounded", uiLatinFont="outfit",
                     instantGrade=False, uiScale=1.17, courseArt=False, forgeNewTab=False,
                     leftWidth=270, rightWidth=320, leftCollapsed=False, rightCollapsed=True)
        payload = dict(scope=initial["scope"], revision=2, preferences=prefs)
        assert first.put(api, json=payload).status_code == 403
        for patch in ({"token": "invalid"}, {"forgeTools": []}, {"customAccentHex": "bad"},
                      {"uiScale": 2.01}, {"readingSize": 9.9}, {"readingSize": 36.1},
                      {"readingSpacing": 1.09}, {"readingSpacing": 3.01},
                      {"readingSpacing": 1.711}, {"readingSize": 17.61}, {"shortcuts": {"chat": "Alt+1"}},
                      {"shortcuts": {"chat": "Ctrl+W"}},
                      {"instantGrade": 0}, {"readingPaper": "pink"}, {"themeMode": "auto"},
                      {"readingZhFont": "wenyuan-serif; background:url(https://evil.test)"},
                      {"readingZhFont": 'system-simsun"} body{color:red}'},
                      {"readingLatinFont": "comic-sans"},
                      {"uiZhFont": "system-simsun"},
                      {"uiLatinFont": "serif-classic"}):
            invalid = dict(payload, preferences={**prefs, **patch})
            assert first.put(api, headers=headers, json=invalid).status_code == 422
        for raw_invalid in (
            '{"scope":"' + initial["scope"] + '","revision":1,"preferences":' + json.dumps({**prefs, "readingSize": 17.5}).replace("17.5", "NaN") + '}',
            '{"scope":"' + initial["scope"] + '","revision":1,"preferences":' + json.dumps({**prefs, "readingSpacing": 1.8}).replace("1.8", "Infinity") + '}',
        ):
            assert first.put(api, headers={**headers, "Content-Type": "application/json"}, content=raw_invalid).status_code == 422
        assert first.get(api).json() == initial
        assert first.put(api, headers=headers, json=payload).status_code == 409
        start = dict(payload, revision=1, preferences=dict(prefs, themeMode="dark", readingSize=10.0, readingSpacing=1.1))
        assert first.put(api, headers=headers, json=start).json() == start
        expanded_max = dict(payload, revision=2, preferences=dict(prefs, readingSize=36.0, readingSpacing=3.0))
        assert first.put(api, headers=headers, json=expanded_max).json() == expanded_max
        payload = dict(payload, revision=3)
        assert first.put(api, headers=headers, json=payload).json() == payload
        # Lost receipt and redundant writes return the actual confirmed version.
        for revision in (3, 4):
            assert first.put(api, headers=headers, json=dict(payload, revision=revision)).json() == payload
        for revision in (1, 2, 5):
            stale = dict(payload, revision=revision, preferences=dict(prefs, themeMode="light"))
            assert first.put(api, headers=headers, json=stale).status_code == 409
    with client("a") as again:
        assert again.get(api).json() == payload
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [
                pool.submit(again.put, api, headers=headers,
                            json=dict(payload, revision=4, preferences=dict(prefs, themeMode=mode)))
                for mode in ("dark", "light")
            ]
            results = [task.result() for task in attempts]
        assert sorted(r.status_code for r in results) == [200, 409]
        assert again.get(api).json() == next(r.json() for r in results if r.is_success)
    with client("b") as other:
        assert other.put(api, headers=headers, json=payload).status_code == 409
        assert other.get(api).json()["preferences"] is None


def test_desktop_preferences_legacy_row_backfills_font_defaults(tmp_path):
    api = "/api/v1/settings/desktop-preferences"
    headers = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}
    manager = WorkspaceManager(config_root=tmp_path / "legacy" / "cfg", data_root=tmp_path / "legacy" / "db")

    legacy_prefs = dict(
        themeMode="light",
        accentColor="green",
        customAccentHex="#2643e6",
        readingWidth="standard",
        readingPaper="white",
        shortcuts={},
        readingSize=17.5,
        readingSpacing=1.8,
        instantGrade=True,
        uiScale=1.0,
        leftWidth=271,
        rightWidth=317,
        leftCollapsed=False,
        rightCollapsed=False,
        courseArt=True,
        forgeNewTab=True,
    )
    with manager.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO workspace_settings(key, value_json, updated_at) VALUES(?, ?, '2026-01-01T00:00:00Z')",
            ("desktop_preferences_v1", json.dumps({"revision": 1, "preferences": legacy_prefs})),
        )

    with TestClient(_build_test_app(manager), base_url=headers["Origin"]) as client:
        loaded = client.get(api).json()
        assert loaded["revision"] == 1
        assert loaded["preferences"]["readingZhFont"] == "wenyuan-serif"
        assert loaded["preferences"]["readingLatinFont"] == "serif-classic"
        assert loaded["preferences"]["uiZhFont"] == "wenyuan-sans"
        assert loaded["preferences"]["uiLatinFont"] == "google-sans"

        # Save custom font choices
        updated = dict(
            loaded["preferences"],
            readingZhFont="harmonyos-sans",
            readingLatinFont="mono-tabular",
            uiZhFont="wenyuan-rounded",
            uiLatinFont="outfit",
        )
        res = client.put(
            api,
            headers=headers,
            json={"scope": loaded["scope"], "revision": 2, "preferences": updated},
        )
        assert res.status_code == 200
        assert res.json()["preferences"]["readingZhFont"] == "harmonyos-sans"

        # A legacy client PUT omitting font fields must preserve existing font choices
        legacy_update = dict(legacy_prefs, themeMode="dark")
        res2 = client.put(
            api,
            headers=headers,
            json={"scope": loaded["scope"], "revision": 3, "preferences": legacy_update},
        )
        assert res2.status_code == 200
        assert res2.json()["preferences"]["themeMode"] == "dark"
        assert res2.json()["preferences"]["readingZhFont"] == "harmonyos-sans"
        assert res2.json()["preferences"]["readingLatinFont"] == "mono-tabular"
        assert res2.json()["preferences"]["uiZhFont"] == "wenyuan-rounded"
        assert res2.json()["preferences"]["uiLatinFont"] == "outfit"
