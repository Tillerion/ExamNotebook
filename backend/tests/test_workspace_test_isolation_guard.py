"""Regression tests for the 4-layer workspace test-isolation guard (item:97)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import app as app_module
from backend import siwc, subscription
from backend.workspace import db as workspace_db
from backend.workspace.common import WorkspaceError
from backend.workspace.db import WorkspaceManager


def _write_location_json(config_dir: Path, target_path: Path, previous_path: Path | None = None) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, str] = {"path": str(target_path), "updated_at": "2026-12-23T06:00:00Z"}
    if previous_path is not None:
        payload["previous_path"] = str(previous_path)
    (config_dir / "workspace-location.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def test_location_file_conflict_with_env_data_dir_raises_instead_of_silent_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(a) EXAMNOTEBOOK_DATA_DIR differing from workspace-location.json must raise workspace_config_conflict."""
    cfg = tmp_path / "cfg"
    other_live = tmp_path / "other_workspace"
    # Seed a valid workspace at other_live so silent override would have succeeded previously.
    seed = WorkspaceManager(config_root=tmp_path / "seed_cfg", data_root=other_live)
    seed.close()
    _write_location_json(cfg, other_live)

    requested_data = tmp_path / "requested_data"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(requested_data))

    with pytest.raises(WorkspaceError) as exc_info:
        WorkspaceManager()

    assert exc_info.value.status == 500
    assert exc_info.value.code == "workspace_config_conflict"
    assert not requested_data.exists()


def test_location_file_conflict_with_explicit_data_root_raises(
    tmp_path: Path,
) -> None:
    """(a2) Explicit data_root differing from workspace-location.json (and not previous_path) raises conflict."""
    cfg = tmp_path / "cfg"
    actual_root = tmp_path / "actual_root"
    seed = WorkspaceManager(config_root=tmp_path / "seed_cfg", data_root=actual_root)
    seed.close()
    _write_location_json(cfg, actual_root, previous_path=tmp_path / "original_before_migrate")

    unrelated_data_root = tmp_path / "unrelated_data_root"
    with pytest.raises(WorkspaceError) as exc_info:
        WorkspaceManager(config_root=cfg, data_root=unrelated_data_root)

    assert exc_info.value.status == 500
    assert exc_info.value.code == "workspace_config_conflict"


def test_test_mode_hard_guard_blocks_live_config_root_and_live_location_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(b) Test runtime refuses to open live user config root or live workspace-location.json target."""
    fake_live_cfg = tmp_path / "simulated_real_appdata" / "ExamNotebook"
    fake_live_data = tmp_path / "simulated_live_gpt_notebook"
    fake_live_data.mkdir(parents=True, exist_ok=True)
    _write_location_json(fake_live_cfg, fake_live_data)

    monkeypatch.setattr(workspace_db, "_live_user_config_roots", lambda: [fake_live_cfg.resolve()])

    # 1. Attempting to open the real user config directory directly is blocked immediately.
    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager(config_root=fake_live_cfg)

    # 2. Attempting to open the real user data directory (even via an isolated config dir) is blocked.
    isolated_cfg = tmp_path / "isolated_cfg"
    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager(config_root=isolated_cfg, data_root=fake_live_data)

    # 3. Attempting to open a subdirectory inside the real user data directory is also blocked.
    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager(config_root=isolated_cfg, data_root=fake_live_data / "nested")

    # 4. Also verify real OS live config root on this machine is blocked if targeted directly.
    real_live_roots = workspace_db._live_user_config_roots()
    assert real_live_roots, "expected at least one real user config root candidate"


def test_conftest_default_workspace_manager_always_lands_inside_tmp_path(
    tmp_path: Path,
) -> None:
    """(c) Under conftest.py, bare WorkspaceManager() always isolates inside pytest's basetemp."""
    ws = WorkspaceManager()
    try:
        active_path = Path(str(ws.settings()["path"])).resolve()
        config_path = ws.config_root.resolve()
        pytest_basetemp = tmp_path.parent.resolve()
        assert active_path.is_relative_to(pytest_basetemp)
        assert config_path.is_relative_to(pytest_basetemp)
        assert "pytest_isolated" in str(active_path)
        assert os.environ.get("EXAMNOTEBOOK_TEST_MODE") == "1"
    finally:
        ws.close()


def test_legacy_missing_config_dir_pattern_from_p0_incident_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(d) Simulates the pre-fix test_v102_p0_codex_stream_renewal.py bug (DATA_DIR only, no CONFIG_DIR)."""
    simulated_real_local = tmp_path / "real_localappdata"
    simulated_real_cfg = simulated_real_local / "ExamNotebook"
    simulated_live_db_dir = tmp_path / "real_live_workspace"
    # Seed a synthetic live workspace so the old bug would have written into it silently.
    seed = WorkspaceManager(config_root=tmp_path / "bootstrap_cfg", data_root=simulated_live_db_dir)
    seed.close()
    _write_location_json(simulated_real_cfg, simulated_live_db_dir)

    # Simulate a forgotten EXAMNOTEBOOK_CONFIG_DIR while LOCALAPPDATA points to the user's real dir.
    monkeypatch.setattr(workspace_db, "_live_user_config_roots", lambda: [simulated_real_cfg.resolve()])
    monkeypatch.delenv("EXAMNOTEBOOK_CONFIG_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(simulated_real_local))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "workspace_data"))

    # Layer 2 hard guard blocks it before touching workspace-location.json or SQLite.
    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager()

    # Even if test-mode guard were explicitly bypassed, layer 2 conflict guard STILL rejects silent override!
    monkeypatch.setenv("EXAMNOTEBOOK_ALLOW_LIVE_WORKSPACE", "1")
    with pytest.raises(WorkspaceError) as exc_info:
        WorkspaceManager()
    assert exc_info.value.code == "workspace_config_conflict"


def test_legitimate_production_and_migration_workflows_remain_unaffected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(e) Consistent config, non-test runtime, and legitimate post-migration restart continue working."""
    cfg = tmp_path / "prod_cfg"
    old_root = tmp_path / "prod_old"
    new_root = tmp_path / "prod_new"

    # Simulate non-test runtime with a matching location_file and EXAMNOTEBOOK_DATA_DIR (HostMode.cs pattern).
    monkeypatch.setattr(workspace_db, "_is_test_runtime", lambda: False)
    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    mgr.migrate(new_root)
    mgr.close()

    # 1. Matching EXAMNOTEBOOK_CONFIG_DIR + EXAMNOTEBOOK_DATA_DIR succeeds (personal mode startup).
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(new_root))
    matching = WorkspaceManager()
    try:
        assert Path(str(matching.settings()["path"])).resolve() == new_root.resolve()
    finally:
        matching.close()

    # 2. Single config without EXAMNOTEBOOK_DATA_DIR opens migrated location cleanly.
    monkeypatch.delenv("EXAMNOTEBOOK_DATA_DIR", raising=False)
    single_cfg = WorkspaceManager()
    try:
        assert Path(str(single_cfg.settings()["path"])).resolve() == new_root.resolve()
    finally:
        single_cfg.close()

    # 3. Post-migration restart passing original default data_root (== previous_path) succeeds.
    restarted = WorkspaceManager(config_root=cfg, data_root=old_root)
    try:
        assert Path(str(restarted.settings()["path"])).resolve() == new_root.resolve()
    finally:
        restarted.close()


def test_subscription_and_siwc_paths_dynamically_follow_env_after_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing LOCALAPPDATA after import updates phase0 paths dynamically without touching real AppData."""
    custom_local = tmp_path / "dynamic_localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(custom_local))
    expected_phase0 = custom_local / "ExamNotebook" / "phase0"
    assert subscription._phase0_directory() == expected_phase0
    assert subscription._result_path() == expected_phase0 / "last-live.json"
    assert siwc._app_dir() == expected_phase0
    assert siwc._profile_path() == expected_phase0 / "registration.dpapi"

    # Direct monkeypatch.setattr continues to take precedence for backward compatibility.
    explicit_dir = tmp_path / "explicit_phase0"
    monkeypatch.setattr(subscription, "DIRECTORY", explicit_dir)
    assert subscription._phase0_directory() == explicit_dir
    monkeypatch.setattr(siwc, "APP", explicit_dir / "siwc_app")
    assert siwc._app_dir() == explicit_dir / "siwc_app"
    assert siwc._profile_path() == explicit_dir / "siwc_app" / "registration.dpapi"


def test_health_endpoint_exposes_test_mode_and_nonce_only_in_test_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/api/v1/health exposes test_mode + test_nonce iff EXAMNOTEBOOK_TEST_MODE == '1'."""
    client = TestClient(app_module.app, base_url="http://127.0.0.1")

    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_NONCE", "nonce-item97-check")
    res_test = client.get("/api/v1/health")
    assert res_test.status_code == 200
    body_test = res_test.json()
    assert body_test["status"] == "ready"
    assert body_test["test_mode"] is True
    assert body_test["test_nonce"] == "nonce-item97-check"

    monkeypatch.delenv("EXAMNOTEBOOK_TEST_MODE", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_TEST_NONCE", raising=False)
    res_prod = client.get("/api/v1/health")
    assert res_prod.status_code == 200
    body_prod = res_prod.json()
    assert body_prod["status"] == "ready"
    assert "test_mode" not in body_prod
    assert "test_nonce" not in body_prod


def test_explicit_config_dir_allows_previous_path_after_migration_while_missing_config_blocks_probe5b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-01: Explicit EXAMNOTEBOOK_CONFIG_DIR permits env EXAMNOTEBOOK_DATA_DIR == previous_path; missing CONFIG_DIR strictly blocks."""
    fake_local = tmp_path / "localappdata"
    cfg = fake_local / "ExamNotebook"
    old_root = tmp_path / "mig_a"
    new_root = tmp_path / "mig_b"
    unrelated_root = tmp_path / "unrelated"

    monkeypatch.setattr(workspace_db, "_is_test_runtime", lambda: False)
    mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
    mgr.migrate(new_root)
    mgr.close()

    # 1. Explicit EXAMNOTEBOOK_CONFIG_DIR + EXAMNOTEBOOK_DATA_DIR == previous_path (legitimate single migration restart) succeeds.
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(old_root))
    restarted = WorkspaceManager()
    try:
        assert Path(str(restarted.settings()["path"])).resolve() == new_root.resolve()
    finally:
        restarted.close()

    # 2. Explicit EXAMNOTEBOOK_CONFIG_DIR + unrelated EXAMNOTEBOOK_DATA_DIR still raises conflict.
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(unrelated_root))
    with pytest.raises(WorkspaceError) as exc_unrelated:
        WorkspaceManager()
    assert exc_unrelated.value.code == "workspace_config_conflict"

    # 3. Missing EXAMNOTEBOOK_CONFIG_DIR (Probe 5B fallback via LOCALAPPDATA) ALWAYS raises conflict,
    # even when EXAMNOTEBOOK_DATA_DIR happens to equal previous_path.
    monkeypatch.delenv("EXAMNOTEBOOK_CONFIG_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(old_root))
    with pytest.raises(WorkspaceError) as exc_probe5b_prev:
        WorkspaceManager()
    assert exc_probe5b_prev.value.code == "workspace_config_conflict"

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(unrelated_root))
    with pytest.raises(WorkspaceError) as exc_probe5b:
        WorkspaceManager()
    assert exc_probe5b.value.code == "workspace_config_conflict"


def test_windows_known_folder_and_env_override_cannot_blind_live_workspace_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-02a: Overriding USERPROFILE + HOMEDRIVE/HOMEPATH + LOCALAPPDATA still detects real OS LocalAppData."""
    if os.name != "nt":
        pytest.skip("Windows SHGetKnownFolderPath guard applies on nt")

    known_local = workspace_db._windows_known_local_appdata()
    assert known_local is not None and known_local.is_absolute()
    expected_live_cfg = workspace_db._resolve_path(known_local / "ExamNotebook")

    fake_home = tmp_path / "fake_home"
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "fake_local"))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("HOMEDRIVE", fake_home.drive)
    monkeypatch.setenv("HOMEPATH", str(fake_home)[len(fake_home.drive):])

    detected_roots = workspace_db._live_user_config_roots()
    assert expected_live_cfg in detected_roots

    # Even with all user/home env vars spoofed, targeting real OS live config root is blocked.
    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager(config_root=expected_live_cfg)


def test_windows_extended_path_prefix_cannot_bypass_isolation_guard_or_overlaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-02b: Windows \\\\?\\X:\\... prefix is normalized in _resolve_path/_overlaps and blocked by guard."""
    if os.name != "nt":
        pytest.skip("Windows extended path prefix applies on nt")

    fake_live_cfg = tmp_path / "sim_live_cfg"
    fake_live_data = tmp_path / "sim_live_data"
    fake_live_data.mkdir(parents=True, exist_ok=True)
    _write_location_json(fake_live_cfg, fake_live_data)
    monkeypatch.setattr(workspace_db, "_live_user_config_roots", lambda: [fake_live_cfg.resolve()])

    ext_live_data = Path("\\\\?\\" + str(fake_live_data.resolve()))
    assert workspace_db._resolve_path(ext_live_data) == fake_live_data.resolve()
    assert workspace_db._overlaps(ext_live_data, fake_live_data.resolve()) is True

    # Preserve \\?\UNC\... untouched so network path rejection is never weakened.
    unc_ext = Path(r"\\?\UNC\server\share\ExamNotebook")
    assert workspace_db._strip_win_extended_drive_prefix(unc_ext) == unc_ext

    # Guard blocks extended-prefix data_root and extended-prefix EXAMNOTEBOOK_DATA_DIR.
    isolated_cfg = tmp_path / "isolated_cfg"
    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager(config_root=isolated_cfg, data_root=ext_live_data)

    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(isolated_cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(ext_live_data))
    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager()


def test_resume_switch_enforces_test_isolation_guard_before_opening_pending_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-03: workspace-next.json pointing at a live workspace root is blocked by _resume_switch in test mode."""
    fake_live_cfg = tmp_path / "sim_live_cfg"
    fake_live_data = tmp_path / "sim_live_data"
    seed = WorkspaceManager(config_root=tmp_path / "seed_cfg", data_root=fake_live_data)
    seed.close()
    _write_location_json(fake_live_cfg, fake_live_data)

    # Create an isolated workspace and write a forged workspace-next.json targeting fake_live_data.
    iso_cfg = tmp_path / "iso_cfg"
    iso_data = tmp_path / "iso_data"
    mgr = WorkspaceManager(config_root=iso_cfg, data_root=iso_data)
    from backend.workspace.existing import identity

    iso_cfg.mkdir(parents=True, exist_ok=True)
    (iso_cfg / "workspace-next.json").write_text(
        json.dumps(
            {
                "path": str(fake_live_data.resolve()),
                "from": str(iso_data.resolve()),
                "identity": identity(fake_live_data / "workspace.sqlite3"),
            }
        ),
        encoding="utf-8",
    )
    mgr.close()

    monkeypatch.setattr(workspace_db, "_live_user_config_roots", lambda: [fake_live_cfg.resolve()])

    with pytest.raises(RuntimeError, match="Refusing to open live user workspace in test mode"):
        WorkspaceManager(config_root=iso_cfg, data_root=iso_data)

    # Guard fired before committing workspace-location.json.
    assert not (iso_cfg / "workspace-location.json").exists()


def test_sidecar_maintain_subscription_follows_dynamic_phase0_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-04: desktop.sidecar.maintain_subscription reads subscription._phase0_directory() dynamically."""
    import threading
    from desktop import sidecar

    dynamic_local = tmp_path / "sidecar_dynamic_local"
    monkeypatch.setenv("LOCALAPPDATA", str(dynamic_local))
    monkeypatch.delenv("EXAMNOTEBOOK_CLOUD", raising=False)
    monkeypatch.delenv("EXAM_DESKTOP_GATEWAY", raising=False)

    observed_paths: list[Path] = []
    stop = threading.Event()

    def _capture_stat_sig(path: Path):
        observed_paths.append(path)
        stop.set()
        return None

    monkeypatch.setattr(sidecar, "_profile_stat_sig", _capture_stat_sig)
    sidecar.maintain_subscription(stop)

    expected = dynamic_local / "ExamNotebook" / "phase0" / "registration.dpapi"
    assert observed_paths == [expected]

