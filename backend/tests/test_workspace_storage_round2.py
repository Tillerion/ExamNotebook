import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from collections import namedtuple
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    register_workspace_errors,
    require_notebook,
)
from backend.workspace import directory_picker
from backend.workspace.settings import router as settings_router
from backend.tests.test_workspace_storage import _seed_sample_data

DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])

VALID_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _build_app(manager: WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(settings_router, prefix="/api/v1")
    return app


def test_round2_request_guards_and_strict_payloads(monkeypatch, tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    async def fake_picker(**_kwargs):
        return None

    monkeypatch.setattr("backend.workspace.settings.pick_directory_async", fake_picker)

    # pick-directory enforces Origin + X-ExamNotebook-Action guards
    assert client.post("/api/v1/settings/storage/pick-directory").status_code == 403
    assert (
        client.post(
            "/api/v1/settings/storage/pick-directory",
            headers={"Origin": "http://localhost", "X-ExamNotebook-Action": "workspace"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/settings/storage/pick-directory",
            headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "generate"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/settings/storage/pick-directory",
            headers={"Origin": "https://evil.example", "X-ExamNotebook-Action": "workspace"},
        ).status_code
        == 403
    )

    # pick-directory rejects arbitrary parameters, accepts empty body or {}
    bad_pick = client.post(
        "/api/v1/settings/storage/pick-directory",
        headers=VALID_HEADERS,
        json={"command": "calc.exe"},
    )
    assert bad_pick.status_code == 422
    assert bad_pick.json()["detail"]["code"] == "invalid_input"

    ok_empty = client.post("/api/v1/settings/storage/pick-directory", headers=VALID_HEADERS)
    assert ok_empty.status_code == 200
    assert ok_empty.json() == {"path": None}

    ok_obj = client.post(
        "/api/v1/settings/storage/pick-directory", headers=VALID_HEADERS, json={}
    )
    assert ok_obj.status_code == 200
    assert ok_obj.json() == {"path": None}

    # preview enforces same Origin + X-ExamNotebook-Action guards & strict schema
    target = str(tmp_path / "target")
    assert (
        client.post("/api/v1/settings/storage/preview", json={"path": target}).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/settings/storage/preview",
            json={"path": target},
            headers={"Origin": "http://localhost", "X-ExamNotebook-Action": "workspace"},
        ).status_code
        == 403
    )
    bad_preview = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": target, "use_subdirectory": "yes"},
    )
    assert bad_preview.status_code == 422
    assert bad_preview.json()["detail"]["code"] == "invalid_input"

    extra_field = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": target, "extra": True},
    )
    assert extra_field.status_code == 422
    assert extra_field.json()["detail"]["code"] == "invalid_input"


def test_picker_cli_rejects_unexpected_arguments():
    script_path = Path(directory_picker.__file__).resolve()
    clean_env = os.environ.copy()
    clean_env.pop("PYTHONUTF8", None)
    clean_env.pop("PYTHONIOENCODING", None)
    proc = subprocess.run(
        [sys.executable, str(script_path), "--arbitrary"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_env,
        timeout=10,
    )
    assert proc.returncode == 2
    assert proc.stdout is not None
    assert proc.stdout.isascii()
    payload = json.loads(proc.stdout.strip())
    assert payload["status"] == "error"
    assert payload["code"] == "invalid_input"
    assert "文件夹选择器" in payload["message"]


def test_picker_cancel_selection_unavailable_timeout_and_concurrency(monkeypatch, tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")
    initial_settings = mgr.settings()

    # 1) Selection returns normalized path without modifying settings
    chosen = tmp_path / "picked_folder"
    chosen.mkdir()

    def spawn_selected():
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                f"import json; print(json.dumps({{'status': 'ok', 'path': {str(chosen)!r}}}))",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    monkeypatch.setattr(directory_picker, "_check_picker_supported", lambda: None)
    monkeypatch.setattr(directory_picker, "_spawn_picker_process", spawn_selected)
    res = client.post("/api/v1/settings/storage/pick-directory", headers=VALID_HEADERS)
    assert res.status_code == 200
    assert res.json() == {"path": str(chosen)}
    assert mgr.settings() == initial_settings

    # 2) Cancel returns null without changing path or config
    def spawn_cancel():
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import json; print(json.dumps({'status': 'ok', 'path': None}))",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    monkeypatch.setattr(directory_picker, "_spawn_picker_process", spawn_cancel)
    res_cancel = client.post("/api/v1/settings/storage/pick-directory", headers=VALID_HEADERS)
    assert res_cancel.status_code == 200
    assert res_cancel.json() == {"path": None}
    assert mgr.settings() == initial_settings
    assert not mgr.location_file.exists()

    # 3) Hung dialog times out cleanly, kills child, releases lock
    spawned_procs: list[subprocess.Popen[str]] = []

    def spawn_hang():
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        spawned_procs.append(proc)
        return proc

    monkeypatch.setattr(directory_picker, "_spawn_picker_process", spawn_hang)
    monkeypatch.setattr(directory_picker, "PICKER_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(directory_picker, "PICKER_POLL_INTERVAL_SECONDS", 0.02)
    res_timeout = client.post("/api/v1/settings/storage/pick-directory", headers=VALID_HEADERS)
    assert res_timeout.status_code == 504
    assert res_timeout.json()["detail"]["code"] == "directory_picker_timeout"
    assert len(spawned_procs) == 1
    assert spawned_procs[0].poll() is not None

    # 4) Concurrency rejects second picker with 409 without holding workspace migration lock
    release_first = threading.Event()
    entered_first = threading.Event()

    def spawn_slow():
        entered_first.set()
        return subprocess.Popen(
            [sys.executable, "-c", "import json, time; time.sleep(0.5); print(json.dumps({'status': 'ok', 'path': None}))"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    monkeypatch.setattr(directory_picker, "_spawn_picker_process", spawn_slow)
    monkeypatch.setattr(directory_picker, "PICKER_TIMEOUT_SECONDS", 5.0)

    first_result: list[str | None] = []
    first_error: list[Exception] = []

    def run_first():
        try:
            first_result.append(asyncio.run(directory_picker.pick_directory_async()))
        except Exception as exc:  # pragma: no cover
            first_error.append(exc)
        finally:
            release_first.set()

    worker = threading.Thread(target=run_first)
    worker.start()
    assert entered_first.wait(timeout=3)
    time.sleep(0.05)

    # Workspace lease remains completely free while picker dialog is open!
    with mgr.lease() as store:
        assert store.root == (tmp_path / "data").resolve()

    # Competing picker call fails fast with 409 directory_picker_busy
    busy_res = client.post("/api/v1/settings/storage/pick-directory", headers=VALID_HEADERS)
    assert busy_res.status_code == 409
    assert busy_res.json()["detail"]["code"] == "directory_picker_busy"

    worker.join(timeout=5)
    assert not first_error
    assert first_result == [None]

    # 5) Unavailable platform/Tk returns structured 503
    monkeypatch.setattr(directory_picker.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.undo()
    monkeypatch.setattr(directory_picker.importlib.util, "find_spec", lambda _name: None)
    unavail = client.post("/api/v1/settings/storage/pick-directory", headers=VALID_HEADERS)
    assert unavail.status_code == 503
    assert unavail.json()["detail"]["code"] == "directory_picker_unavailable"


def test_preview_rules_and_no_side_effects(monkeypatch, tmp_path):
    cfg = tmp_path / "cfg"
    current = tmp_path / "current_root"
    mgr = WorkspaceManager(config_root=cfg, data_root=current)
    with mgr.lease() as store:
        _seed_sample_data(store)

    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    # 1) Direct non-existent target -> use directly, creates NOTHING
    new_target = tmp_path / "brand_new" / "nested_target"
    res_new = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(new_target)},
    )
    assert res_new.status_code == 200
    assert res_new.json() == {
        "path": str(new_target.resolve()),
        "use_subdirectory": False,
        "current_path": str(current.resolve()),
        "requested_path": str(new_target.resolve()),
        "reason": "direct_new",
    }
    assert not (tmp_path / "brand_new").exists()

    # 2) Direct empty existing directory -> use directly, leaves empty
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    res_empty = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(empty_dir)},
    )
    assert res_empty.status_code == 200
    assert res_empty.json()["path"] == str(empty_dir.resolve())
    assert res_empty.json()["use_subdirectory"] is False
    assert res_empty.json()["reason"] == "direct_empty"
    assert list(empty_dir.iterdir()) == []

    # 3) Explicit use_subdirectory=True on empty or non-existent dir -> appends ExamNotebook, creates NOTHING
    res_explicit_empty = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(empty_dir), "use_subdirectory": True},
    )
    assert res_explicit_empty.status_code == 200
    assert res_explicit_empty.json()["path"] == str((empty_dir / "ExamNotebook").resolve())
    assert res_explicit_empty.json()["use_subdirectory"] is True
    assert res_explicit_empty.json()["reason"] == "explicit_subdirectory"
    assert list(empty_dir.iterdir()) == []

    res_explicit_new = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(new_target), "use_subdirectory": True},
    )
    assert res_explicit_new.status_code == 200
    assert res_explicit_new.json()["path"] == str((new_target / "ExamNotebook").resolve())
    assert res_explicit_new.json()["use_subdirectory"] is True
    assert not (tmp_path / "brand_new").exists()

    # 4) Non-empty parent directory -> suggests ExamNotebook subdirectory, creates NOTHING
    parent_dir = tmp_path / "non_empty_parent"
    parent_dir.mkdir()
    sibling_file = parent_dir / "existing-doc.txt"
    sibling_file.write_text("keep me", encoding="utf-8")
    res_parent = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(parent_dir)},
    )
    assert res_parent.status_code == 200
    assert res_parent.json()["path"] == str((parent_dir / "ExamNotebook").resolve())
    assert res_parent.json()["use_subdirectory"] is True
    assert res_parent.json()["reason"] == "parent_non_empty"
    assert not (parent_dir / "ExamNotebook").exists()
    assert sibling_file.read_text(encoding="utf-8") == "keep me"

    # Explicit use_subdirectory=False on non-empty dir -> rejected 409
    res_direct_non_empty = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(parent_dir), "use_subdirectory": False},
    )
    assert res_direct_non_empty.status_code == 409
    assert res_direct_non_empty.json()["detail"]["code"] == "target_not_empty"

    # 5) Occupied ExamNotebook subdirectory under non-empty parent -> rejected 409, untouched
    occupied_sub = parent_dir / "ExamNotebook"
    occupied_sub.mkdir()
    keep_sub = occupied_sub / "old-file.txt"
    keep_sub.write_text("do not overwrite", encoding="utf-8")
    res_occ_sub = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(parent_dir)},
    )
    assert res_occ_sub.status_code == 409
    assert res_occ_sub.json()["detail"]["code"] == "target_not_empty"
    assert "ExamNotebook" in res_occ_sub.json()["detail"]["message"]
    assert keep_sub.read_text(encoding="utf-8") == "do not overwrite"

    # 6) Existing/old workspace directory must not be overwritten or nested (auto and explicit true)
    old_ws = tmp_path / "previous_workspace"
    old_ws.mkdir()
    (old_ws / "workspace.sqlite3").write_bytes(b"sqlite-placeholder")
    res_old_ws = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(old_ws)},
    )
    assert res_old_ws.status_code == 409
    assert res_old_ws.json()["detail"]["code"] == "target_not_empty"

    res_old_ws_explicit = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(old_ws), "use_subdirectory": True},
    )
    assert res_old_ws_explicit.status_code == 409
    assert res_old_ws_explicit.json()["detail"]["code"] == "target_not_empty"
    assert not (old_ws / "ExamNotebook").exists()

    # 7) Isolation evaluated strictly against final workspace data root:
    #    tmp_path contains both cfg and current, so tmp_path itself would overlap,
    #    but tmp_path/ExamNotebook is a valid non-overlapping sibling!
    res_shared_parent = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(tmp_path)},
    )
    assert res_shared_parent.status_code == 200
    assert res_shared_parent.json()["path"] == str((tmp_path / "ExamNotebook").resolve())
    assert res_shared_parent.json()["use_subdirectory"] is True
    assert not (tmp_path / "ExamNotebook").exists()

    # 8) Overlapping / forbidden final targets rejected
    repo_root = Path(__file__).resolve().parents[2]
    for invalid_payload, expected_status, expected_code in (
        ({"path": str(current)}, 409, "same_path"),
        ({"path": str(current), "use_subdirectory": True}, 422, "overlapping_path"),
        ({"path": str(current / "originals")}, 422, "overlapping_path"),
        ({"path": str(cfg)}, 422, "invalid_path"),
        ({"path": str(repo_root)}, 422, "invalid_path"),
        ({"path": str(repo_root / "backend")}, 422, "invalid_path"),
        ({"path": r"\\server\share\StudyData"}, 422, "invalid_path"),
        ({"path": "//server/share/StudyData"}, 422, "invalid_path"),
        ({"path": "relative/path"}, 422, "invalid_path"),
    ):
        res_bad = client.post(
            "/api/v1/settings/storage/preview",
            headers=VALID_HEADERS,
            json=invalid_payload,
        )
        assert res_bad.status_code == expected_status, f"failed for {invalid_payload}: {res_bad.text}"
        assert res_bad.json()["detail"]["code"] == expected_code

    # 9) Drive root handling: explicit false rejected; auto suggests <drive>/ExamNotebook
    drive_root = Path(tmp_path.anchor)
    res_drive_false = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(drive_root), "use_subdirectory": False},
    )
    assert res_drive_false.status_code == 422
    assert res_drive_false.json()["detail"]["code"] == "invalid_path"

    if not (drive_root / "ExamNotebook").exists():
        res_drive_auto = client.post(
            "/api/v1/settings/storage/preview",
            headers=VALID_HEADERS,
            json={"path": str(drive_root)},
        )
        assert res_drive_auto.status_code == 200
        assert res_drive_auto.json()["path"] == str((drive_root / "ExamNotebook").resolve())
        assert res_drive_auto.json()["use_subdirectory"] is True
        assert res_drive_auto.json()["reason"] == "drive_root"
        assert not (drive_root / "ExamNotebook").exists()

    # 10) Low space rejected without side effects
    monkeypatch.setattr(
        "backend.workspace.db.shutil.disk_usage",
        lambda _path: DiskUsage(total=10_000_000, used=9_999_990, free=10),
    )
    low_target = tmp_path / "low_space_dir"
    res_low = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(low_target)},
    )
    assert res_low.status_code == 409
    assert res_low.json()["detail"]["code"] == "insufficient_space"
    assert not low_target.exists()

    # 11) Read-only volume / permission precheck fails with 403 without writing anything
    monkeypatch.undo()
    monkeypatch.setattr("backend.workspace.db._is_readonly_windows_volume", lambda _anchor: True)
    ro_target = tmp_path / "ro_target"
    res_ro = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(ro_target)},
    )
    assert res_ro.status_code == 403
    assert res_ro.json()["detail"]["code"] == "permission_denied"
    assert not ro_target.exists()


def test_real_non_empty_parent_migration_preserves_siblings_and_restarts(tmp_path):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old_root"
    parent_dir = tmp_path / "user_existing_folder"
    parent_dir.mkdir()
    sibling_file = parent_dir / "keep-sibling.txt"
    sibling_nested = parent_dir / "photos" / "vacation.txt"
    sibling_nested.parent.mkdir()
    sibling_file.write_bytes(b"pre-existing sibling content\n")
    sibling_nested.write_bytes(b"nested sibling content\n")

    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    with mgr.lease() as store:
        ids = _seed_sample_data(store)
        expected_bytes = (store.originals / ids["storage_key"]).read_bytes()
        expected_sha = hashlib.sha256(expected_bytes).hexdigest()

    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    # Step 1: preview resolves non-empty parent to parent/ExamNotebook without side effects
    preview_res = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(parent_dir)},
    )
    assert preview_res.status_code == 200
    preview = preview_res.json()
    expected_final = (parent_dir / "ExamNotebook").resolve()
    assert preview["path"] == str(expected_final)
    assert preview["use_subdirectory"] is True
    assert preview["reason"] == "parent_non_empty"
    assert not expected_final.exists()

    # Step 2: PUT exact resolved target executes atomic migration
    migrate_res = client.put(
        "/api/v1/settings/storage",
        headers=VALID_HEADERS,
        json={"path": preview["path"]},
    )
    assert migrate_res.status_code == 200
    assert migrate_res.json()["path"] == str(expected_final)

    # Sibling files in parent directory are 100% untouched
    assert sibling_file.read_bytes() == b"pre-existing sibling content\n"
    assert sibling_nested.read_bytes() == b"nested sibling content\n"

    # Old workspace root is preserved
    assert (old_root / "originals" / ids["storage_key"]).read_bytes() == expected_bytes

    # Restart WorkspaceManager from config and verify SQLite & SHA-256 integrity
    restarted = WorkspaceManager(config_root=cfg, data_root=old_root)
    assert restarted.settings()["path"] == str(expected_final)
    with restarted.lease() as new_store:
        migrated_bytes = (new_store.originals / ids["storage_key"]).read_bytes()
        assert migrated_bytes == expected_bytes
        assert hashlib.sha256(migrated_bytes).hexdigest() == expected_sha
        with new_store.transaction(write=False) as conn:
            assert require_notebook(conn, ids["nb_active"])["title"] == "Macroeconomics"
            src_row = conn.execute(
                "SELECT sha256, size FROM sources WHERE id = ?", (ids["src_id"],)
            ).fetchone()
            assert src_row["sha256"] == expected_sha
            assert src_row["size"] == len(expected_bytes)


def test_put_rechecks_after_preview_race_condition(tmp_path):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old_root"
    parent_dir = tmp_path / "race_parent"
    parent_dir.mkdir()
    (parent_dir / "keep.txt").write_text("sibling", encoding="utf-8")

    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    with mgr.lease() as store:
        _seed_sample_data(store)

    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")
    preview = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(parent_dir)},
    )
    assert preview.status_code == 200
    final_path = Path(preview.json()["path"])

    # Another process creates and populates the target between preview and confirm
    final_path.mkdir()
    foreign = final_path / "created-during-race.txt"
    foreign.write_text("must survive", encoding="utf-8")

    put_res = client.put(
        "/api/v1/settings/storage",
        headers=VALID_HEADERS,
        json={"path": str(final_path)},
    )
    assert put_res.status_code == 409
    assert put_res.json()["detail"]["code"] == "target_not_empty"
    assert foreign.read_text(encoding="utf-8") == "must survive"
    assert mgr.settings()["path"] == str(old_root.resolve())


def test_two_window_stale_confirmation_rejected_without_creating_final(tmp_path):
    cfg = tmp_path / "cfg"
    old_root = tmp_path / "old_root"
    intermediate = tmp_path / "intermediate_root"
    final_target = tmp_path / "final_root"

    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    with mgr.lease() as store:
        ids = _seed_sample_data(store)
        expected_bytes = (store.originals / ids["storage_key"]).read_bytes()

    client = TestClient(_build_app(mgr), base_url="http://127.0.0.1")

    # Window A previews final_target while active root is old_root.
    preview_res = client.post(
        "/api/v1/settings/storage/preview",
        headers=VALID_HEADERS,
        json={"path": str(final_target)},
    )
    assert preview_res.status_code == 200
    preview = preview_res.json()
    assert preview["current_path"] == str(old_root.resolve())
    assert preview["path"] == str(final_target.resolve())

    # Window B migrates the workspace to intermediate before Window A confirms.
    win_b = client.put(
        "/api/v1/settings/storage",
        headers=VALID_HEADERS,
        json={"path": str(intermediate)},
    )
    assert win_b.status_code == 200
    assert win_b.json()["path"] == str(intermediate.resolve())

    # Window A submits its stale confirmation with expected_current_path == old_root.
    stale_put = client.put(
        "/api/v1/settings/storage",
        headers=VALID_HEADERS,
        json={
            "path": preview["path"],
            "expected_current_path": preview["current_path"],
        },
    )
    assert stale_put.status_code == 409
    assert stale_put.json()["detail"]["code"] == "storage_root_changed"
    assert "刷新" in stale_put.json()["detail"]["message"]

    # Workspace remains on intermediate and final_target was never created.
    assert mgr.settings()["path"] == str(intermediate.resolve())
    assert not final_target.exists()
    with mgr.lease() as active_store:
        assert (active_store.originals / ids["storage_key"]).read_bytes() == expected_bytes

    # Empty expected_current_path is rejected with 422.
    bad_expected = client.put(
        "/api/v1/settings/storage",
        headers=VALID_HEADERS,
        json={"path": str(final_target), "expected_current_path": "   "},
    )
    assert bad_expected.status_code == 422
    assert bad_expected.json()["detail"]["code"] == "invalid_input"

    # Fresh confirmation matching intermediate succeeds cleanly.
    fresh_put = client.put(
        "/api/v1/settings/storage",
        headers=VALID_HEADERS,
        json={
            "path": str(final_target),
            "expected_current_path": str(intermediate),
        },
    )
    assert fresh_put.status_code == 200
    assert fresh_put.json()["path"] == str(final_target.resolve())
    assert (final_target / "originals" / ids["storage_key"]).read_bytes() == expected_bytes
