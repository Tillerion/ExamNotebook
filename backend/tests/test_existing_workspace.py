"""Only synthetic workspaces. No external model or desktop profile required."""
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from backend.tests.test_workspace_storage import _seed_sample_data
from backend.tests.test_workspace_storage_round2 import VALID_HEADERS, _build_app
from backend.workspace import db
from backend.workspace.providers.crypto import encrypt_secret

BASE = "/api/v1/settings/storage"


@pytest.fixture()
def pair(tmp_path, monkeypatch):
    config, active, old = tmp_path / "cfg", tmp_path / "active", tmp_path / "old"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config))
    monkeypatch.delenv("EXAMNOTEBOOK_SECRET_KEY", raising=False)
    mgr = db.WorkspaceManager(config, active)
    store = db.WorkspaceStore(old)
    store.initialize()
    _seed_sample_data(store)
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1", headers=VALID_HEADERS)
    return mgr, store, client


def request(store, target=None):
    return {"source": str(store.root), "action": "copy" if target else "open",
            "target": str(target) if target else None}


def preview(client, body):
    result = client.post(BASE + "/existing/preview", json=body)
    assert result.status_code == 200, result.text
    return {**body, "confirmation": result.json()["confirmation"]}


def confirm(client, body):
    return client.post(BASE + "/existing", json=body)


def test_open_waits_for_restart_cancel_and_switch_back(pair, tmp_path):
    mgr, store, client = pair
    active = tmp_path / "active"
    check = preview(client, request(store))
    assert not mgr.location_file.exists()
    assert confirm(client, check).json()["pending_path"] == str(store.root)
    assert mgr.settings()["path"] == str(active)
    assert confirm(client, check).status_code == 409
    assert client.put(BASE, json={"path": str(tmp_path / "race")}).status_code == 409
    assert client.post(BASE + "/existing/cancel", json={"path": str(store.root)}).status_code == 200
    assert not mgr.location_file.exists()
    assert confirm(client, preview(client, request(store))).status_code == 200
    restarted = db.WorkspaceManager(mgr.config_root, active)
    assert restarted.settings()["path"] == str(store.root)
    assert restarted.settings()["previous_path"] == str(active)
    other = TestClient(_build_app(restarted), base_url="http://127.0.0.1", headers=VALID_HEADERS)
    with restarted.lease() as old:
        with old.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
    assert confirm(other, preview(other, request(db.WorkspaceStore(active)))).status_code == 200
    back = db.WorkspaceManager(mgr.config_root, active)
    with back.lease() as original, original.transaction() as conn:
        assert original.root == active and not conn.execute("SELECT * FROM notebooks").fetchall()


@pytest.mark.parametrize("same_key", [True, False])
def test_copy_independent_files_and_models_without_sessions(pair, tmp_path, same_key, monkeypatch):
    mgr, old, client = pair
    if not same_key:
        monkeypatch.setenv("EXAMNOTEBOOK_SECRET_KEY", "other-test-environment")
    encrypted = encrypt_secret("synthetic-test-only")
    monkeypatch.delenv("EXAMNOTEBOOK_SECRET_KEY", raising=False)
    key = mgr.config_root / "master.key"
    if not same_key:
        encrypt_secret("unrelated-active-config")
    before = key.read_bytes()
    with old.transaction(write=True) as conn:
        conn.execute("""INSERT INTO provider_configs(id,preset_id,name,protocol,api_key_encrypted,created_at,updated_at)
                        VALUES('fixture','fixture','private-name','openai_compat',?,'now','now')""", (encrypted,))
    for folder in ("course-files", "forge_audio", "sessions"):
        (old.root / folder).mkdir()
        (old.root / folder / "example").write_bytes(b"example")
    target = tmp_path / "copy"
    body = request(old, target)
    response = client.post(BASE + "/existing/preview", json=body)
    assert response.json()["keys_readable"] == int(same_key)
    assert response.json()["keys_locked"] == int(not same_key)
    for value in (encrypted, "private-name", "synthetic-test-only"):
        assert value not in response.text
    assert not target.exists()
    assert confirm(client, preview(client, body)).status_code == 200
    assert (key.read_bytes() if key.exists() else None) == before
    assert not (target / "sessions").exists()
    assert not (target / "previews/stale.pdf").exists()
    for folder in ("course-files", "forge_audio"):
        assert (target / folder / "example").read_bytes() == b"example"
    copy = db.WorkspaceManager(mgr.config_root, tmp_path / "active")
    with copy.lease() as store, store.transaction(write=True) as conn:
        assert store.root == target
        assert conn.execute("SELECT api_key_encrypted FROM provider_configs").fetchone()[0] == encrypted
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert next(store.originals.rglob("*.txt")).read_bytes() == next(old.originals.rglob("*.txt")).read_bytes()
        conn.execute("UPDATE notebooks SET title='changed'")
    with old.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM notebooks WHERE title='changed'").fetchone()[0] == 0


def test_bad_path_schema_busy_stale_and_races(pair, tmp_path):
    mgr, old, client = pair
    target = tmp_path / "copy"
    body = request(old, target)
    url = BASE + "/existing/preview"
    assert TestClient(_build_app(mgr)).post(url, json=body).status_code == 403
    assert confirm(client, body).status_code == 422
    for invalid in ("relative", str(target), str(tmp_path / "active"), str(db.REPO_ROOT)):
        assert client.post(url, json={**body, "source": invalid}).status_code in (409, 422)
    assert not target.exists()
    for nested in (old.root / "child", tmp_path, tmp_path / "active" / "nested", old.root):
        assert client.post(url, json=request(old, nested)).status_code in (409, 422)
    check = preview(client, body)
    with old.transaction(write=True) as conn:
        assert confirm(client, check).status_code == 409
        conn.execute("UPDATE notebooks SET title='edited'")
    assert confirm(client, check).status_code == 409
    check = preview(client, body)
    target.mkdir()
    (target / "keep").write_text("keep")
    assert confirm(client, check).status_code == 409
    assert (target / "keep").read_text() == "keep"
    with old.transaction(write=True) as conn:
        conn.execute("PRAGMA user_version=999")
    assert client.post(url, json=request(old)).status_code == 409
    assert not mgr.location_file.exists()


@pytest.mark.parametrize("damage", ["missing", "blank", "random", "sqlite", "table", "original", "record"])
def test_never_initialize_or_repair_invalid_source(pair, damage):
    mgr, old, client = pair
    if damage in ("missing", "blank", "random", "sqlite"):
        old.db_path.unlink()
        if damage == "blank":
            old.db_path.touch()
        if damage == "random":
            old.db_path.write_bytes(b"not an ExamNotebook workspace")
        if damage == "sqlite":
            with closing(sqlite3.connect(old.db_path)) as conn:
                conn.execute("CREATE TABLE foreign_data(id)")
    elif damage == "original":
        next(old.originals.rglob("*.txt")).unlink()
    else:
        with old.transaction(write=True) as conn:
            conn.execute("DELETE FROM schema_migrations WHERE version=3" if damage == "record" else "DROP TABLE note_save_receipts")
    before = old.db_path.read_bytes() if old.db_path.exists() else None
    assert client.post(BASE + "/existing/preview", json=request(old)).status_code == 422
    assert (old.db_path.read_bytes() if old.db_path.exists() else None) == before
    assert not mgr.location_file.exists()


def test_failed_publish_and_missing_on_restart(pair, tmp_path, monkeypatch):
    mgr, old, client = pair
    target = tmp_path / "copy"
    check = preview(client, request(old, target))
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("not for display")
        patch.setattr(mgr, "_schedule_switch", fail)
        res = confirm(client, check)
        assert res.status_code == 500 and "not for display" not in res.text
    assert not target.exists() and not mgr.location_file.exists()
    assert confirm(client, preview(client, request(old))).status_code == 200
    old.db_path.unlink()
    restarted = db.WorkspaceManager(mgr.config_root, tmp_path / "active")
    assert restarted.settings()["path"] == str(tmp_path / "active")
    assert restarted.settings()["switch_error"]
    assert not mgr.location_file.exists() and not old.db_path.exists()


def test_legacy_copy_upgrades_only_copy(pair, tmp_path, monkeypatch):
    mgr, _, client = pair
    legacy = db.WorkspaceStore(tmp_path / "legacy")
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:-1])
        legacy.initialize()
    assert client.post(BASE + "/existing/preview", json=request(legacy)).status_code == 409
    target = tmp_path / "upgraded"
    assert confirm(client, preview(client, request(legacy, target))).status_code == 200
    for store, version in ((legacy, 36), (db.WorkspaceStore(target), 37)):
        with store.transaction() as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == version

def test_running_instances_block_inspection_and_concurrent_start(pair, tmp_path):
    mgr, old, client = pair
    other = db.WorkspaceManager(tmp_path / "cfg2", old.root, serving=True)
    try:
        with pytest.raises(db.WorkspaceError, match="另一实例"):
            db.WorkspaceManager(tmp_path / "cfg3", old.root, serving=True)
        assert client.post(BASE + "/existing/preview", json=request(old)).status_code == 409
    finally:
        other.close()
    assert confirm(client, preview(client, request(old))).status_code == 200
    restarted = db.WorkspaceManager(mgr.config_root, tmp_path / "active", serving=True)
    try:
        with pytest.raises(db.WorkspaceError, match="另一实例"):
            db.WorkspaceManager(tmp_path / "cfg2", old.root, serving=True)
    finally:
        restarted.close()


def test_wal_backup_and_explicit_busy_rejection(pair, tmp_path):
    mgr, old, client = pair
    target = tmp_path / "wal-copy"
    with closing(sqlite3.connect(old.db_path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE notebooks SET title='only in WAL'")
        writer.commit()
        check = preview(client, request(old, target))
        with mgr.lease():
            assert confirm(client, check).status_code == 409
        assert not target.exists()
        assert confirm(client, check).status_code == 200
    with db.WorkspaceStore(target).transaction() as conn:
        assert conn.execute("SELECT count(*) FROM notebooks WHERE title='only in WAL'").fetchone()[0] == 2

def test_no_key_created_and_config_commit_failure_rolls_back(pair, tmp_path, monkeypatch):
    mgr, old, client = pair
    with old.transaction(write=True) as conn:
        conn.execute("""INSERT INTO provider_configs(id,preset_id,name,protocol,api_key_encrypted,created_at,updated_at)
                        VALUES('fixture','fixture','test','openai_compat','enc:v1:broken','now','now')""")
    with mgr.lease() as active:
        mgr._write_location_atomically(active.root)
    original = mgr.location_file.read_bytes()
    assert confirm(client, preview(client, request(old))).status_code == 200
    def fail(*args):
        raise OSError("local diagnostic")
    monkeypatch.setattr(db.WorkspaceManager, "_write_location_atomically", fail)
    restarted = db.WorkspaceManager(mgr.config_root, tmp_path / "active")
    assert restarted.settings()["switch_error"]
    assert mgr.location_file.read_bytes() == original
    assert not (mgr.config_root / "master.key").exists()
    assert not mgr._pending_file.exists()


def test_blank_configured_db_is_not_reinitialized(pair, tmp_path):
    mgr, _, _ = pair
    store = mgr.migrate(tmp_path / "moved")
    store.db_path.write_bytes(b"")
    with pytest.raises(db.WorkspaceError, match="数据库为空"):
        db.WorkspaceManager(mgr.config_root)
    assert store.db_path.stat().st_size == 0
