"""Cold personal backups with an active and a retained default workspace."""
import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from backend.cloud import personal
from backend.cloud.backup import manifest
from backend.tests.test_workspace_storage import _seed_sample_data
from backend.workspace import WorkspaceManager
from backend.workspace.existing import instance_lock

pytestmark = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 51, 3), reason="use cloud-compatible Python"
)
DB = "workspace.sqlite3"


def cli(*args, error=None):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "backend.cloud.personal", *map(str, args)],
        env=dict(os.environ, EXAMNOTEBOOK_CLOUD="1", EXAM_CLOUD_PROFILE="personal"),
        capture_output=True, text=True, encoding="utf8", timeout=45,
    )
    if error:
        assert result.returncode and error in result.stderr, result
    else:
        assert not result.returncode, result.stderr
    return result.stdout + result.stderr


def mark(manager, root, marker, *, seed=True):
    assert Path(manager.settings()["path"]) == root
    with manager.lease() as store:
        if seed:
            _seed_sample_data(store)
        with store.transaction(write=True) as conn:
            key, = conn.execute("SELECT storage_key FROM sources").fetchone()
            payload = marker.encode()
            (store.originals / key).write_bytes(payload)
            conn.execute("UPDATE notebooks SET title=? WHERE archived=0", (marker,))
            conn.execute("UPDATE sources SET size=?, sha256=?",
                         (len(payload), hashlib.sha256(payload).hexdigest()))
    return Path("originals") / key


def setup_pair(tmp_path, monkeypatch, mode):
    config = tmp_path / "config"
    old = config / "workspace"
    active = old if mode == "stay" else tmp_path / "outside"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(old))
    monkeypatch.setenv("EXAM_CLOUD_ROOT", str(tmp_path / "gateway"))
    monkeypatch.setattr(personal, "ROOT", tmp_path / "gateway")
    monkeypatch.delenv("EXAMNOTEBOOK_SECRET_KEY", raising=False)
    manager = WorkspaceManager(config)
    try:
        assert Path(manager.settings()["path"]) == old
        (config / "master.key").write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
        (config / "extra").mkdir()
        (config / "extra/preferences").write_bytes(b"settings")
        prior = None
        if mode != "stay":
            prior = mark(manager, old, "old-only")
        if mode == "move":
            manager.migrate(active, expected_current_path=old)
            current = mark(manager, active, "active-only", seed=False)
        elif mode == "open":
            other = WorkspaceManager(tmp_path / "other-config", active)
            try:
                current = mark(other, active, "active-only")
            finally:
                other.close()
            proof = manager.existing(str(active), None)
            manager.existing(str(active), None, proof["confirmation"])
            manager.close()
            manager = WorkspaceManager(config)
            assert Path(manager.settings()["path"]) == active
        else:
            current = mark(manager, old, "active-only")
    finally:
        manager.close()
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(active))
    return config, active, current, prior


def check_store(root, key, marker):
    with closing(sqlite3.connect((root / DB).as_uri() + "?immutable=1", uri=True)) as conn:
        assert conn.execute("SELECT title FROM notebooks WHERE archived=0").fetchall() == [(marker,)]
    assert (root / key).read_bytes() == marker.encode()


@pytest.mark.parametrize("mode", ["stay", "move", "open"])
def test_cli_scope_and_restart(tmp_path, monkeypatch, mode):
    config, active, current, prior = setup_pair(tmp_path, monkeypatch, mode)
    backup, restored = tmp_path / "backup", tmp_path / "restored"
    saved = cli("save", backup)
    verified = cli("verify", backup)
    result = cli("restore", backup, "--into", restored)
    for folder in (backup, restored):
        assert not (folder / "config/workspace").exists()
        check_store(folder / "workspace", current, "active-only")
        assert (folder / "config/master.key").read_bytes() == (config / "master.key").read_bytes()
        assert (folder / "config/extra/preferences").read_bytes() == b"settings"
        assert json.loads((folder / "manifest.json").read_bytes()) == manifest(folder)
    if prior:
        assert "excluded" in saved
        check_store(config / "workspace", prior, "old-only")
    check_store(active, current, "active-only")
    location = json.loads((restored / "config/workspace-location.json").read_bytes())
    assert location == {"path": str(restored / "workspace")}
    for output in (saved, verified, result):
        assert "archive=verified" in output and "active-originals=verified" in output
    cold_start(restored)


def cold_start(restored):
    # A fresh personal worker must see the restored root without any live data.
    env = dict(os.environ, EXAMNOTEBOOK_CLOUD="1", EXAM_CLOUD_PROFILE="personal",
               EXAMNOTEBOOK_CONFIG_DIR=str(restored / "config"),
               EXAMNOTEBOOK_DATA_DIR=str(restored / "workspace"))
    subprocess.run([sys.executable, "-B", "-c", """
import os
from backend.workspace import WorkspaceManager
m = WorkspaceManager(serving=True)
try:
    assert m.settings()["path"] == os.environ["EXAMNOTEBOOK_DATA_DIR"]
    with m.lease() as store, store.transaction() as conn:
        assert [r[0] for r in conn.execute("SELECT title FROM notebooks WHERE archived=0")] == ["active-only"]
finally:
    m.close()
"""], env=env, check=True, timeout=45)


def test_include_requires_closed_intact_inactive_library(tmp_path, monkeypatch):
    config, active, current, prior = setup_pair(tmp_path, monkeypatch, "open")
    old = config / "workspace"
    backup, restored = tmp_path / "backup", tmp_path / "both"
    with instance_lock(old):
        cli("save", backup, "--include-inactive", error="WorkspaceError")
        assert not backup.exists()
    for output in (
        cli("save", backup, "--include-inactive"),
        cli("verify", backup),
        cli("restore", backup, "--into", restored, "--include-inactive"),
    ):
        assert "inactive-originals=verified" in output
    for folder in (backup, restored):
        assert json.loads((folder / "manifest.json").read_bytes()) == manifest(folder)
        check_store(folder / "workspace", current, "active-only")
        check_store(folder / "config/workspace", prior, "old-only")
    cold_start(restored)
    (old / prior).write_bytes(b"OLD-only")
    cli("save", tmp_path / "damaged", "--include-inactive", error="inactive original mismatch")
    assert not (tmp_path / "damaged/manifest.json").exists()
    assert "excluded" in cli("save", tmp_path / "active")
    assert (old / prior).read_bytes() == b"OLD-only"
    (active / current).write_bytes(b"ACTIVE-only")
    cli("save", tmp_path / "bad-active", error="active original mismatch")
    assert not (tmp_path / "bad-active/manifest.json").exists()
    assert (active / current).read_bytes() == b"ACTIVE-only"


def test_historical_dual_archive_distinguishes_catalog_from_manifest(tmp_path, monkeypatch):
    config, _, current, prior = setup_pair(tmp_path, monkeypatch, "move")
    backup, restored = tmp_path / "legacy", tmp_path / "rescued"
    personal.snapshot(backup)
    # The old CLI copied config/workspace verbatim, even when already damaged.
    old = backup / "config/workspace"
    shutil.copytree(config / "workspace", old)
    (old / prior).write_bytes(b"OLD-only")
    (backup / "manifest.json").write_text(json.dumps(manifest(backup)), "utf8")
    cli("verify", backup, error="inactive original mismatch")
    output = cli("verify", backup, "--active-only")
    assert "archive=verified" in output and "inactive-originals=not-checked" in output
    cli("restore", backup, "--into", restored, "--include-inactive", error="inactive original mismatch")
    assert not restored.exists()
    assert "excluded" in cli("restore", backup, "--into", restored)
    assert not (restored / "config/workspace").exists()
    check_store(restored / "workspace", current, "active-only")
    check_store(config / "workspace", prior, "old-only")
    cold_start(restored)
    (old / prior).write_bytes(b"tampered")
    cli("verify", backup, "--active-only", error="manifest mismatch")
    cli("restore", backup, "--into", tmp_path / "refused", error="manifest mismatch")
    assert not (tmp_path / "refused").exists()


def test_cancel_and_copy_failure_keep_originals_and_location(tmp_path, monkeypatch):
    config, active, current, prior = setup_pair(tmp_path, monkeypatch, "open")
    old = config / "workspace"
    location = (config / "workspace-location.json").read_bytes()
    backup, restored = tmp_path / "backup", tmp_path / "restored"
    manager = WorkspaceManager(config)
    try:
        assert Path(manager.settings()["path"]) == active
        proof = manager.existing(str(old), None)
        manager.existing(str(old), None, proof["confirmation"])
        with pytest.raises(ValueError, match="pending switch"):
            personal.snapshot(backup)
        assert not backup.exists()
        manager.cancel_switch(str(old))
    finally:
        manager.close()
    personal.snapshot(backup, include_inactive=True)
    for target in (active, old, backup, config, tmp_path / "gateway"):
        with pytest.raises(ValueError):
            personal.restore(backup, target / "blocked")
        assert not (target / "blocked").exists()
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "keep").write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        personal.restore(backup, existing)
    assert (existing / "keep").read_bytes() == b"keep"

    copy = shutil.copyfile

    def interrupt(src, dest):
        if src.name == current.name:
            dest.write_bytes(b"partial")
            raise OSError("disk full")
        return copy(src, dest)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfile", interrupt)
        with pytest.raises(OSError, match="disk full"):
            personal.snapshot(tmp_path / "partial")
        with pytest.raises(OSError, match="disk full"):
            personal.restore(backup, restored, include_inactive=True)
    for folder in (tmp_path / "partial", restored):
        assert not (folder / "manifest.json").exists()
    pointer = restored / "config/workspace-location.json"
    if pointer.exists():
        assert json.loads(pointer.read_bytes()) == {"path": str(restored / "workspace")}
    else:
        assert not (restored / "config/workspace").exists()
    personal.restore(backup, tmp_path / "retry")
    assert (config / "workspace-location.json").read_bytes() == location
    check_store(active, current, "active-only")
    check_store(old, prior, "old-only")


def test_config_scope_and_unresolved_legacy_wal(tmp_path, monkeypatch):
    config, _, _, _ = setup_pair(tmp_path, monkeypatch, "move")
    backup = tmp_path / "backup"
    (config / "extra/.examnotebook-user.lock").write_bytes(b"preserve")
    personal.snapshot(backup, include_inactive=True)
    assert (backup / "config/extra/.examnotebook-user.lock").read_bytes() == b"preserve"
    (backup / "config/workspace/workspace.sqlite3-wal").write_bytes(b"unresolved")
    (backup / "manifest.json").write_text(json.dumps(manifest(backup)), "utf8")
    with pytest.raises(ValueError, match="inactive.*sidecar"):
        personal.verify(backup)
    personal.verify(backup, active_only=True)
    (config / "extra" / DB).write_bytes(b"unknown workspace")
    with pytest.raises(ValueError, match="nested workspace"):
        personal.snapshot(tmp_path / "unexpected")
    assert not (tmp_path / "unexpected/config/extra").exists()
