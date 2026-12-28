"""Only synthetic workspaces. No external model or desktop profile required."""
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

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
        _seed_sample_data(legacy)
    assert client.post(BASE + "/existing/preview", json=request(legacy)).status_code == 409
    target = tmp_path / "upgraded"
    assert confirm(client, preview(client, request(legacy, target))).status_code == 200
    for store, version in ((legacy, db.MIGRATIONS[-2][0]), (db.WorkspaceStore(target), db.MIGRATIONS[-1][0])):
        with store.transaction() as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == version
            assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 1


@pytest.mark.parametrize("phase", ["staged", "published"])
def test_copy_rejects_missing_registration_and_file(pair, tmp_path, monkeypatch, phase):
    manager, source, client = pair
    active = Path(manager.settings()["path"])
    assert active.is_relative_to(tmp_path)
    ids = _seed_sample_data(source)
    target = tmp_path / "copy"
    check = preview(client, request(source, target))
    publish = manager._publish_staged_workspace

    def omit_source(stage, destination, *args):
        if phase == "published":
            publish(stage, destination, *args)
        store = db.WorkspaceStore(stage if phase == "staged" else destination)
        with store.transaction(write=True) as conn:
            assert conn.execute("DELETE FROM sources WHERE id=?", (ids["src_id"],)).rowcount == 1
        (store.originals / ids["storage_key"]).unlink()
        if phase == "staged":
            publish(stage, destination, *args)

    monkeypatch.setattr(manager, "_publish_staged_workspace", omit_source)
    response = confirm(client, check)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "damaged_original"
    assert not target.exists() and not manager._pending_file.exists() and not manager.location_file.exists()
    assert manager.settings()["path"] == str(active)
    assert db.WorkspaceManager(manager.config_root, active).settings()["path"] == str(active)
    with source.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
    assert (source.originals / ids["storage_key"]).is_file()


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


@pytest.mark.parametrize("route", ["default", "env", "configured"])
@pytest.mark.parametrize("damage,code", [
    ("missing", "workspace_missing"), ("empty", "invalid_workspace"),
    ("foreign", "invalid_workspace"), ("binary", "invalid_workspace"),
    ("column", "invalid_workspace"), ("future", "newer_workspace"),
])
def test_startup_rejects_before_initialization(tmp_path, monkeypatch, route, damage, code):
    config = tmp_path / "config"
    root = config / "workspace" if route == "default" else tmp_path / "data"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(root))
    config.mkdir()
    if route == "configured":
        (config / "workspace-location.json").write_text(json.dumps({"path": str(root)}), "utf-8")
    store = db.WorkspaceStore(root)
    store.originals.mkdir(parents=True)
    (store.originals / "saved.txt").write_bytes(b"keep")
    if damage == "empty":
        store.db_path.touch()
    elif damage == "binary":
        store.db_path.write_bytes(b"invalid")
    elif damage == "foreign":
        with closing(sqlite3.connect(store.db_path)) as conn:
            conn.execute("CREATE TABLE unrelated(data)")
    elif damage in ("future", "column"):
        store.initialize()
        with store.transaction(write=True) as conn:
            if damage == "future":
                conn.execute(f"PRAGMA user_version={db.MIGRATIONS[-1][0] + 1}")
            else:
                conn.execute("ALTER TABLE notebooks RENAME COLUMN title TO wrong_title")

    def snapshot():
        return {p: p.read_bytes() if p.is_file() else None for p in root.rglob("*")}

    before = snapshot()
    monkeypatch.setattr(db.WorkspaceStore, "initialize", lambda self, **kw: pytest.fail("unexpected initialization"))
    for _ in range(2):
        with pytest.raises(db.WorkspaceError) as error:
            db.WorkspaceManager(config if route == "default" else None, serving=True)
        assert error.value.code == code
        assert snapshot() == before
        assert (config / "workspace-location.json").exists() == (route == "configured")


@pytest.mark.parametrize("with_shm", [False, True])
@pytest.mark.parametrize("kind", ["future", "foreign", "healthy"])
def test_startup_cold_wal(tmp_path, with_shm, kind):
    config = tmp_path / "config"
    root = config / "workspace"
    root.mkdir(parents=True)
    source = db.WorkspaceStore(tmp_path / "source")
    source.root.mkdir()
    if kind != "foreign":
        source.initialize()
        _seed_sample_data(source)
        shutil.copytree(source.originals, root / "originals")
    with closing(sqlite3.connect(source.db_path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        if kind == "future":
            writer.execute(f"PRAGMA user_version={db.MIGRATIONS[-1][0] + 1}")
        elif kind == "foreign":
            writer.execute("CREATE TABLE unrelated(data)")
        else:
            writer.execute("UPDATE notebooks SET title='committed in WAL'")
        writer.commit()
        suffixes = ("", "-wal", "-shm") if with_shm else ("", "-wal")
        for suffix in suffixes:
            shutil.copyfile(f"{source.db_path}{suffix}", root / f"workspace.sqlite3{suffix}")

    def snapshot():
        return {p: p.read_bytes() if p.is_file() else None for p in root.rglob("*")}

    before = snapshot()
    for _ in range(2):
        if kind == "healthy":
            manager = db.WorkspaceManager(config)
            assert manager.settings()["path"] == str(root)
            with manager.lease() as store, store.transaction() as conn:
                assert conn.execute("SELECT count(*) FROM notebooks WHERE title='committed in WAL'").fetchone()[0] == 2
        else:
            with pytest.raises(db.WorkspaceError) as error:
                db.WorkspaceManager(config)
            assert error.value.code == ("newer_workspace" if kind == "future" else "invalid_workspace")
            assert snapshot() == before


def test_startup_rejects_changing_wal_snapshot(tmp_path, monkeypatch):
    config = tmp_path / "config"
    manager = db.WorkspaceManager(config)
    assert manager.settings()["path"] == str(config / "workspace")
    with manager.lease() as store, closing(sqlite3.connect(store.db_path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("PRAGMA user_version=999")
        copy = shutil.copyfile

        def copy_then_commit(src, dst):
            result = copy(src, dst)
            if src == store.db_path:
                writer.execute("PRAGMA user_version=1000")
            return result

        monkeypatch.setattr(shutil, "copyfile", copy_then_commit)
        with pytest.raises(db.WorkspaceError) as error:
            db.WorkspaceManager(config)
        assert error.value.code == "workspace_busy"


def test_startup_checks_writer_and_committed_wal_before_initialization(tmp_path, monkeypatch):
    config = tmp_path / "config"
    manager = db.WorkspaceManager(config)
    assert manager.settings()["path"] == str(config / "workspace")
    monkeypatch.setattr(db.WorkspaceStore, "initialize", lambda self, **kw: pytest.fail("unexpected initialization"))
    with manager.lease() as store, closing(sqlite3.connect(store.db_path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(db.WorkspaceError) as busy:
            db.WorkspaceManager(config)
        assert busy.value.code == "workspace_busy"
        writer.execute(f"PRAGMA user_version={db.MIGRATIONS[-1][0] + 1}")
        writer.commit()
        db_before = store.db_path.read_bytes()
        wal = Path(f"{store.db_path}-wal")
        wal_before = wal.read_bytes()
        with pytest.raises(db.WorkspaceError) as newer:
            db.WorkspaceManager(config)
        assert newer.value.code == "newer_workspace"
        assert wal.read_bytes() == wal_before and store.db_path.read_bytes() == db_before


@pytest.mark.parametrize("phase", ["source", "published"])
@pytest.mark.parametrize("change", ["missing", "longer", "same", "note"])
def test_migrate_rejects_changed_originals(tmp_path, monkeypatch, phase, change):
    from backend.workspace.sources import sync_note_to_source

    config = tmp_path / "config"
    manager = db.WorkspaceManager(config)
    assert Path(manager.settings()["path"]).is_relative_to(tmp_path)
    store = manager.migrate(tmp_path / "current")
    ids = _seed_sample_data(store)
    key = ids["storage_key"]
    if change == "note":
        sync_note_to_source(store, notebook_id=ids["nb_active"], note_id=ids["note_id"])
        with store.transaction() as conn:
            key = conn.execute("SELECT storage_key FROM sources WHERE note_id=?", (ids["note_id"],)).fetchone()[0]

    def damage(path):
        if change == "missing":
            path.unlink()
        else:
            data = path.read_bytes()
            path.write_bytes(data + b"!" if change == "longer" else b"!" + data[1:])

    target = tmp_path / "destination"
    original = store.originals / key
    if phase == "source":
        damage(original)
        monkeypatch.setattr(manager, "_copy_originals", lambda *_: pytest.fail("copied invalid source"))
    else:
        publish = manager._publish_staged_workspace

        def publish_changed(*args):
            publish(*args)
            damage(target / "originals" / key)

        monkeypatch.setattr(manager, "_publish_staged_workspace", publish_changed)
    before = original.read_bytes() if original.exists() else None
    location = manager.location_file.read_bytes()
    with pytest.raises(db.WorkspaceError) as error:
        manager.migrate(target)
    assert error.value.code in ("missing_original", "damaged_original")
    assert not target.exists()
    assert manager.location_file.read_bytes() == location
    assert (original.read_bytes() if original.exists() else None) == before
    assert manager.settings()["path"] == str(store.root)
    assert db.WorkspaceManager(config).settings()["path"] == str(store.root)


@pytest.mark.parametrize("omission", ["enumeration", "database"])
def test_migrate_requires_complete_published_manifest(pair, tmp_path, monkeypatch, omission):
    manager, _, client = pair
    assert Path(manager.settings()["path"]).is_relative_to(tmp_path)
    with manager.lease() as store:
        ids = _seed_sample_data(store)
    target = tmp_path / "destination"
    if omission == "enumeration":
        monkeypatch.setattr(manager, "_copy_originals", lambda *_: [])
    else:
        publish = manager._publish_staged_workspace

        def omit_row(*args):
            publish(*args)
            with db.WorkspaceStore(target).transaction(write=True) as conn:
                conn.execute("DELETE FROM sources WHERE id=?", (ids["src_id"],))

        monkeypatch.setattr(manager, "_publish_staged_workspace", omit_row)
    response = client.put(BASE, json={"path": str(target)})
    assert response.status_code == 422
    assert not target.exists() and not manager.location_file.exists()
    assert manager.settings()["path"] == str(store.root)
    assert (store.originals / ids["storage_key"]).is_file()


def test_first_start_upgrade_and_repeated_migration_with_note(tmp_path, monkeypatch):
    from backend.workspace.sources import sync_note_to_source

    config = tmp_path / "config"
    (config / "workspace").mkdir(parents=True)
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:-1])
        manager = db.WorkspaceManager(config)
        assert manager.new_workspace and manager.settings()["path"] == str(config / "workspace")
        with manager.lease() as store:
            ids = _seed_sample_data(store)
            sync_note_to_source(store, notebook_id=ids["nb_active"], note_id=ids["note_id"])
            originals = {p.relative_to(store.root): p.read_bytes() for p in store.originals.rglob("*") if p.is_file()}
            assert len(originals) == 2
    manager = db.WorkspaceManager(config)
    assert not manager.new_workspace
    for path in (tmp_path / "second", tmp_path / "third"):
        old = Path(manager.settings()["path"])
        manager.migrate(path)
        manager = db.WorkspaceManager(config)
        assert manager.settings()["path"] == str(path)
        for rel, data in originals.items():
            assert (old / rel).read_bytes() == (path / rel).read_bytes() == data
        with manager.lease() as store, store.transaction() as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == db.MIGRATIONS[-1][0]
            assert conn.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
