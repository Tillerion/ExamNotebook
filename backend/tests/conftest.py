"""Global pytest isolation guard: keep every backend test strictly inside pytest temp dirs."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend import siwc, subscription
from backend.workspace.forge import llm_bridge

# Capture the host's installed Playwright browser path before tests redirect LOCALAPPDATA.
_HOST_LOCAL_APP_DATA = os.environ.get("LOCALAPPDATA", "").strip()
_DEFAULT_PLAYWRIGHT_BROWSERS = (
    str(Path(_HOST_LOCAL_APP_DATA) / "ms-playwright")
    if os.name == "nt" and _HOST_LOCAL_APP_DATA
    else ""
)


@pytest.fixture(autouse=True)
def _isolate_examnotebook_test_environment(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Allocate outside the test function's own `tmp_path` so tests asserting
    # `not list(tmp_path.iterdir())` stay clean while still isolating every path.
    sandbox = tmp_path_factory.mktemp("pytest_isolated")
    config_dir = sandbox / "config"
    data_dir = sandbox / "data"
    local_app_data = sandbox / "localappdata"
    model_dir = sandbox / "models"
    phase0_dir = local_app_data / "ExamNotebook" / "phase0"
    for directory in (config_dir, data_dir, local_app_data, model_dir, phase0_dir):
        directory.mkdir(parents=True, exist_ok=True)

    if _DEFAULT_PLAYWRIGHT_BROWSERS and not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _DEFAULT_PLAYWRIGHT_BROWSERS)

    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setenv("EXAMNOTEBOOK_MODEL_DIR", str(model_dir))
    monkeypatch.delenv("EXAMNOTEBOOK_ALLOW_LIVE_WORKSPACE", raising=False)

    # Sync module-level legacy attributes to the isolated phase0 directory while
    # updating their baseline markers so env-only overrides inside a test still
    # resolve dynamically and direct monkeypatch.setattr overrides still win.
    result_file = phase0_dir / "last-live.json"
    profile_file = phase0_dir / "registration.dpapi"
    monkeypatch.setattr(subscription, "DIRECTORY", phase0_dir)
    monkeypatch.setattr(subscription, "_INITIAL_DIRECTORY", phase0_dir)
    monkeypatch.setattr(subscription, "RESULT", result_file)
    monkeypatch.setattr(subscription, "_INITIAL_RESULT", result_file)
    monkeypatch.setattr(siwc, "APP", phase0_dir)
    monkeypatch.setattr(siwc, "_INITIAL_APP", phase0_dir)
    monkeypatch.setattr(siwc, "PROFILE", profile_file)
    monkeypatch.setattr(siwc, "_INITIAL_PROFILE", profile_file)

    # Sanity check: llm_bridge catalog snapshots follow EXAMNOTEBOOK_CONFIG_DIR.
    assert llm_bridge._default_config_root().resolve() == config_dir.resolve()
