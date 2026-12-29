"""D09 regression tests: locked audio deletion visibility, retryability, and orphan non-propagation."""

from __future__ import annotations

import asyncio
import base64
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.cloud import personal
from backend.tests.test_v2_6d_multimedia import _audio_request, _make_valid_mp3_bytes
from backend.tests.test_workspace_storage import _seed_sample_data
from backend.workspace import WorkspaceManager, sources
from backend.workspace.forge import audio_service
from backend.workspace.providers import tts_adapter

WRITE_HEADERS = {"origin": "http://127.0.0.1", "x-examnotebook-action": "workspace"}


def _setup_audio_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
        keep = asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request(2)))
        target = asyncio.run(audio_service.create_audio_overview(store, nb_id, _audio_request(2)))
        keep_path = store.root / f"forge_audio/{nb_id}/{keep.id}.mp3"
        target_path = store.root / f"forge_audio/{nb_id}/{target.id}.mp3"
    return config, data, mgr, nb_id, keep.id, keep_path, target.id, target_path


def test_locked_audio_delete_fails_visibly_preserves_consistency_and_retries_cleanly(
    tmp_path, monkeypatch
):
    """Simulate a real Windows file handle lock (or PermissionError on POSIX) during delete."""
    config, data, mgr, nb_id, keep_id, keep_path, target_id, target_path = _setup_audio_env(
        tmp_path, monkeypatch
    )
    old_ws = getattr(app.state, "workspace", None)
    app.state.workspace = mgr
    client = TestClient(app, base_url="http://127.0.0.1", headers=WRITE_HEADERS)
    try:
        # Hold a real open handle on Windows; also patch unlink on non-Windows so test is portable.
        handle = target_path.open("rb")
        try:
            with monkeypatch.context() as patch:
                if sys.platform != "win32":
                    orig_unlink = Path.unlink

                    def deny_locked(self: Path, *args, **kwargs):
                        if self.resolve(strict=False) == target_path.resolve(strict=False):
                            raise PermissionError("file in use")
                        return orig_unlink(self, *args, **kwargs)

                    patch.setattr(Path, "unlink", deny_locked)

                busy_resp = client.delete(
                    f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}"
                )
            assert busy_resp.status_code == 409, busy_resp.text
            detail = busy_resp.json()["detail"]
            assert detail["code"] == "audio_file_busy"
            assert "占用" in detail["message"]

            # DB row and disk file remain consistent (no orphan created).
            still_present = client.get(
                f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}"
            )
            assert still_present.status_code == 200
            assert still_present.json()["status"] == "ready"
            assert target_path.is_file()
        finally:
            handle.close()

        # Once handle is released, retry delete succeeds cleanly and removes both disk file and DB row.
        retry_resp = client.delete(
            f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}"
        )
        assert retry_resp.status_code == 200 and retry_resp.json() == {"deleted": True}
        assert not target_path.exists()
        assert (
            client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}").status_code
            == 404
        )
        # Sibling recording remains untouched.
        assert keep_path.is_file()
        keep_resp = client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{keep_id}")
        assert keep_resp.status_code == 200 and keep_resp.json()["status"] == "ready"
    finally:
        app.state.workspace = old_ws
        mgr.close()


def test_generic_os_error_on_audio_delete_preserves_db_row(tmp_path, monkeypatch):
    _, _, mgr, nb_id, _, _, target_id, target_path = _setup_audio_env(tmp_path, monkeypatch)
    old_ws = getattr(app.state, "workspace", None)
    app.state.workspace = mgr
    client = TestClient(app, base_url="http://127.0.0.1", headers=WRITE_HEADERS)
    try:
        orig_unlink = Path.unlink

        def fail_io(self: Path, *args, **kwargs):
            if self.resolve(strict=False) == target_path.resolve(strict=False):
                raise OSError("simulated I/O error")
            return orig_unlink(self, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", fail_io)
            resp = client.delete(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}")
        assert resp.status_code == 500
        assert resp.json()["detail"]["code"] == "audio_delete_failed"
        assert target_path.is_file()
        assert (
            client.get(f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{target_id}").status_code
            == 200
        )
    finally:
        app.state.workspace = old_ws
        mgr.close()


def test_unreferenced_orphan_audio_never_propagates_to_migration_or_cold_backup_and_cleans_up(
    tmp_path, monkeypatch, capsys
):
    """Pre-existing unreferenced orphan audio must not propagate via migrate or personal backup."""
    config, data, mgr, nb_id, keep_id, keep_path, target_id, target_path = _setup_audio_env(
        tmp_path, monkeypatch
    )
    # Delete target cleanly first, then drop a simulated historical orphan MP3 in forge_audio.
    with mgr.lease() as store:
        audio_service.delete_audio_overview(store, nb_id, target_id)
        orphan_rel = Path(f"forge_audio/{nb_id}/legacy-orphan-audio.mp3")
        orphan_path = store.root / orphan_rel
        orphan_path.parent.mkdir(parents=True, exist_ok=True)
        orphan_path.write_bytes(b"ORPHAN-MP3-RESIDUE" * 200)
        assert orphan_path.is_file()

    # 1. Migration must keep registered recordings and exclude unreferenced orphan audio.
    migrated = tmp_path / "migrated"
    try:
        mgr.migrate(migrated, expected_current_path=data)
        assert (migrated / f"forge_audio/{nb_id}/{keep_id}.mp3").is_file()
        assert not (migrated / orphan_rel).exists()

        # Re-plant an orphan in migrated workspace to verify cold personal backup also skips & reports it.
        migrated_orphan = migrated / orphan_rel
        migrated_orphan.write_bytes(b"ORPHAN-IN-MIGRATED" * 200)
    finally:
        mgr.close()

    # 2. Cold personal backup must exclude orphan audio and explicitly report skipped count.
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(migrated))
    backup = tmp_path / "backup"
    restored = tmp_path / "restored"
    capsys.readouterr()
    personal.snapshot(backup)
    captured = capsys.readouterr().out
    assert "skipped 1 unreferenced audio file(s)" in captured
    assert (backup / "workspace" / f"forge_audio/{nb_id}/{keep_id}.mp3").is_file()
    assert not (backup / "workspace" / orphan_rel).exists()
    personal.verify(backup)
    personal.restore(backup, restored)
    assert (restored / "workspace" / f"forge_audio/{nb_id}/{keep_id}.mp3").is_file()
    assert not (restored / "workspace" / orphan_rel).exists()

    # 3. Startup/pending cleanup safely skips locked orphan, then removes it once unlocked without touching live audio.
    reopened = WorkspaceManager(config, migrated)
    try:
        handle = migrated_orphan.open("rb")
        try:
            with monkeypatch.context() as patch:
                if sys.platform != "win32":
                    orig_unlink = Path.unlink

                    def deny_orphan(self: Path, *args, **kwargs):
                        if self.resolve(strict=False) == migrated_orphan.resolve(strict=False):
                            raise PermissionError("busy")
                        return orig_unlink(self, *args, **kwargs)

                    patch.setattr(Path, "unlink", deny_orphan)
                cleaned_while_busy = sources.run_pending_source_cleanups(reopened)
            assert cleaned_while_busy == 0
            assert migrated_orphan.is_file()
        finally:
            handle.close()

        cleaned_after_release = sources.run_pending_source_cleanups(reopened)
        assert cleaned_after_release >= 1
        assert not migrated_orphan.exists()
        assert (migrated / f"forge_audio/{nb_id}/{keep_id}.mp3").is_file()
    finally:
        reopened.close()


def test_orphan_cleanup_skips_in_flight_recording_commit(tmp_path, monkeypatch):
    """Concurrent orphan cleanup must not delete an uncommitted in-flight recording."""
    _, _, mgr, nb_id, _, _, _, _ = _setup_audio_env(tmp_path, monkeypatch)
    try:
        with mgr.lease() as store:
            in_flight = store.root / f"forge_audio/{nb_id}/in-flight.mp3"
            in_flight.parent.mkdir(parents=True, exist_ok=True)
            with audio_service._new_recording(in_flight, b"\xff\xfb\x90\x00" + b"X" * 64):
                cleaned, busy = audio_service.cleanup_unreferenced_audio_files(store)
                assert cleaned == 0 and busy == []
                assert in_flight.is_file()
            # After exiting without DB insert, cleanup removes the unreferenced file.
            cleaned_after, _ = audio_service.cleanup_unreferenced_audio_files(store)
            assert cleaned_after == 1 and not in_flight.exists()
    finally:
        mgr.close()
