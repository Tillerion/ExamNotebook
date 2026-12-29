"""D08 regression tests: missing, empty, truncated, or corrupted audio overview recordings."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.cloud import personal
from backend.cloud.backup import manifest
from backend.tests.test_v2_6d_multimedia import _audio_request, _make_valid_mp3_bytes
from backend.tests.test_workspace_storage import _seed_sample_data
from backend.workspace import WorkspaceError, WorkspaceManager, utc_now
from backend.workspace.forge import audio_service
from backend.workspace.providers import tts_adapter

WRITE_HEADERS = {"origin": "http://127.0.0.1", "x-examnotebook-action": "workspace"}


def _setup_workspace_with_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = tmp_path / "config"
    data = tmp_path / "workspace"
    gateway = tmp_path / "gateway"
    config.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data))
    monkeypatch.setenv("EXAM_CLOUD_ROOT", str(gateway))
    monkeypatch.setattr(personal, "ROOT", gateway)
    monkeypatch.delenv("EXAMNOTEBOOK_SECRET_KEY", raising=False)
    (config / "master.key").write_bytes(base64.urlsafe_b64encode(os.urandom(32)))

    mp3_bytes = _make_valid_mp3_bytes(4)

    async def fake_synth(conn, **kwargs):
        return mp3_bytes

    monkeypatch.setattr(tts_adapter, "synthesize_speech_bytes", fake_synth)

    mgr = WorkspaceManager(config, data)
    with mgr.lease() as store:
        ids = _seed_sample_data(store)
        nb_id = ids["nb_active"]
        good = asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request(2)))
        target = asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request(2)))
        assert good.status == "ready" and target.status == "ready"
        assert target.meta["bytes"] > 0 and len(target.meta["sha256"]) == 64
        target_path = store.root / f"forge_audio/{nb_id}/{target.id}.mp3"
        good_path = store.root / f"forge_audio/{nb_id}/{good.id}.mp3"
        assert target_path.is_file() and good_path.is_file()
    mgr.close()
    return config, data, nb_id, ids["src_id"], good.id, target.id, target_path, mp3_bytes


def _open_client(config: Path, data: Path):
    mgr = WorkspaceManager(config, data)
    old_ws = getattr(app.state, "workspace", None)
    app.state.workspace = mgr
    client = TestClient(app, base_url="http://127.0.0.1", headers=WRITE_HEADERS)
    return mgr, client, old_ws


def test_intact_audio_recording_passes_backup_restore_and_migration(tmp_path, monkeypatch):
    config, data, nb_id, src_id, good_id, target_id, target_path, _ = _setup_workspace_with_audio(
        tmp_path, monkeypatch
    )
    expected_bytes = target_path.read_bytes()

    backup = tmp_path / "backup"
    restored = tmp_path / "restored"
    personal.snapshot(backup)
    personal.verify(backup)
    personal.restore(backup, restored)

    mgr, client, old_ws = _open_client(restored / "config", restored / "workspace")
    try:
        resp = client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ready"
        assert body["audio_url"].endswith(f"/{target_id}/stream")
        stream = client.get(body["audio_url"])
        assert stream.status_code == 200 and stream.content == expected_bytes

        # Migration also succeeds when all recordings are intact.
        migrated = tmp_path / "migrated"
        mgr.migrate(migrated, expected_current_path=restored / "workspace")
        with mgr.lease() as store, store.transaction() as conn:
            assert conn.execute("SELECT id FROM sources WHERE id = ?", (src_id,)).fetchone()
            item = audio_service.get_audio_overview(conn, nb_id, good_id, store_root=store.root)
            assert item.status == "ready" and item.audio_url
    finally:
        app.state.workspace = old_ws
        mgr.close()


@pytest.mark.parametrize(
    ("fault", "expected_code", "expected_stream_status", "expected_migrate_code"),
    [
        ("missing", "missing", 404, "missing_audio_recording"),
        ("zero", "truncated", 422, "damaged_audio_recording"),
        ("truncated", "truncated", 422, "damaged_audio_recording"),
        ("tampered", "hash_mismatch", 422, "damaged_audio_recording"),
    ],
)
def test_damaged_audio_blocks_backup_and_migration_and_never_reports_ready(
    tmp_path,
    monkeypatch,
    fault,
    expected_code,
    expected_stream_status,
    expected_migrate_code,
):
    config, data, nb_id, src_id, good_id, target_id, target_path, _ = _setup_workspace_with_audio(
        tmp_path, monkeypatch
    )
    original_bytes = target_path.read_bytes()

    if fault == "missing":
        target_path.unlink()
    elif fault == "zero":
        target_path.write_bytes(b"")
    elif fault == "truncated":
        target_path.write_bytes(original_bytes[:3])
    elif fault == "tampered":
        flipped = bytearray(original_bytes)
        flipped[-1] ^= 0xFF
        target_path.write_bytes(bytes(flipped))

    # 1. Cold personal backup must refuse and must not emit manifest.json.
    bad_backup = tmp_path / f"bad-backup-{fault}"
    with pytest.raises(ValueError, match=f"active audio recording mismatch.*{target_id}.*{expected_code}"):
        personal.snapshot(bad_backup)
    assert not (bad_backup / "manifest.json").exists()

    # 2. Historical archive with self-consistent manifest but damaged recording must fail verify.
    legacy_backup = tmp_path / f"legacy-{fault}"
    shutil.copytree(config, legacy_backup / "config")
    shutil.copytree(data, legacy_backup / "workspace")
    for sidecar in ("-wal", "-shm", "-journal"):
        (legacy_backup / "workspace" / f"workspace.sqlite3{sidecar}").unlink(missing_ok=True)
    (legacy_backup / "manifest.json").write_text(json.dumps(manifest(legacy_backup)), "utf8")
    with pytest.raises(ValueError, match=f"active audio recording mismatch.*{target_id}.*{expected_code}"):
        personal.verify(legacy_backup)

    # 3. Migration and existing-workspace inspection must also reject.
    other_mgr = WorkspaceManager(tmp_path / f"other-cfg-{fault}", tmp_path / f"other-data-{fault}")
    try:
        with pytest.raises(WorkspaceError) as existing_exc:
            other_mgr.existing(str(data), None)
        assert existing_exc.value.status == 422
        assert existing_exc.value.code == expected_migrate_code
    finally:
        other_mgr.close()

    mgr, client, old_ws = _open_client(config, data)
    try:
        with pytest.raises(WorkspaceError) as exc_info:
            mgr.migrate(tmp_path / f"migrated-{fault}", expected_current_path=data)
        assert exc_info.value.status == 422
        assert exc_info.value.code == expected_migrate_code

        # 4. API read after opening/recovery must honestly report failed, never ready,
        # while preserving transcript turns, sibling intact recordings, and other course data.
        item_resp = client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}")
        assert item_resp.status_code == 200
        item = item_resp.json()
        assert item["status"] == "failed"
        assert item["audio_url"] == ""
        assert item["meta"]["audio_integrity_error"] == expected_code
        assert item["meta"]["audio_integrity_message"]
        assert len(item["turns"]) == 2

        list_resp = client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews")
        assert list_resp.status_code == 200
        by_id = {entry["id"]: entry for entry in list_resp.json()}
        assert by_id[target_id]["status"] == "failed"
        assert by_id[good_id]["status"] == "ready"
        assert by_id[good_id]["audio_url"].endswith(f"/{good_id}/stream")

        # Streaming damaged recording fails cleanly; sibling recording and course source remain intact.
        bad_stream = client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}/stream")
        assert bad_stream.status_code == expected_stream_status
        good_stream = client.get(by_id[good_id]["audio_url"])
        assert good_stream.status_code == 200 and len(good_stream.content) == len(original_bytes)
        src_resp = client.get(f"/api/v1/notebooks/{nb_id}/sources")
        assert src_resp.status_code == 200
        assert any(s["id"] == src_id for s in src_resp.json())
    finally:
        app.state.workspace = old_ws
        mgr.close()


def test_post_backup_tampering_of_audio_triggers_manifest_mismatch(tmp_path, monkeypatch):
    _, _, nb_id, _, _, target_id, _, _ = _setup_workspace_with_audio(tmp_path, monkeypatch)
    backup = tmp_path / "backup"
    personal.snapshot(backup)
    personal.verify(backup)

    # Truncating an audio file inside an already-saved archive triggers manifest mismatch.
    archived_mp3 = backup / "workspace" / "forge_audio" / nb_id / f"{target_id}.mp3"
    archived_mp3.write_bytes(b"123")
    with pytest.raises(ValueError, match="personal backup manifest mismatch"):
        personal.verify(backup)


def test_legacy_audio_without_bytes_or_sha_still_detects_missing_and_zero_byte(tmp_path, monkeypatch):
    config, data, nb_id, _, _, target_id, target_path, _ = _setup_workspace_with_audio(
        tmp_path, monkeypatch
    )
    # Strip bytes and sha256 from meta_json to simulate a pre-D08 legacy record.
    conn = sqlite3.connect(data / "workspace.sqlite3")
    try:
        conn.execute("UPDATE forge_audio_overviews SET meta_json = '{}' WHERE id = ?", (target_id,))
        conn.commit()
    finally:
        conn.close()

    # Non-empty legacy file passes backup and reports ready.
    personal.snapshot(tmp_path / "legacy-ok")
    personal.verify(tmp_path / "legacy-ok")

    # Zero-byte legacy file must still fail backup and report failed via API.
    target_path.write_bytes(b"")
    with pytest.raises(ValueError, match=f"active audio recording mismatch.*{target_id}.*truncated"):
        personal.snapshot(tmp_path / "legacy-zero")

    mgr, client, old_ws = _open_client(config, data)
    try:
        resp = client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}")
        assert resp.status_code == 200
        assert resp.json()["status"] == "failed"
        assert resp.json()["audio_url"] == ""
    finally:
        app.state.workspace = old_ws
        mgr.close()
