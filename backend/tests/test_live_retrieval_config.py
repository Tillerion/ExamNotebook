"""All provider settings in this suite are temporary and synthetic."""
import pytest

from backend.workspace.db import WorkspaceManager
from backend.workspace.providers.registry import ProviderCreatePayload, create_provider
from scripts import verify_v2_4_live_retrieval as probe


@pytest.fixture
def configure(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    manager = WorkspaceManager()

    def add(models, preset="deepseek"):
        with manager.lease() as store, store.transaction(write=True) as conn:
            create_provider(conn, ProviderCreatePayload(
                preset_id=preset, name="synthetic", api_key="test-only",
                models=[dict(id=name, display_name=name, enabled=enabled) for name, enabled in models],
            ))

    return add


@pytest.mark.parametrize("models", [
    [("unrelated", True)],
    [("deepseek-v4-pro", True)],
    [("deepseek-flash", False)],
    [],
])
def test_no_implicit_paid_fallback(configure, models):
    configure(models)
    assert not probe._load_daily_credentials_readonly()


def test_only_enabled_flash_by_default(configure):
    configure([("glm-5", True)], "zhipu_coding")
    configure([("unrelated", True), ("deepseek-flash", True)])
    selected = probe._load_daily_credentials_readonly()
    assert list(selected) == ["deepseek"]
    assert selected["deepseek"].model_id == "deepseek-flash"
    assert "test-only" not in repr(selected)


def test_explicit_models_are_all_or_nothing(configure):
    configure([("model-a", True)], "zhipu_coding")
    configure([("model-b", False)])
    assert not probe._load_daily_credentials_readonly({"zhipu_coding": "model-a", "deepseek": "model-b"})
    only = probe._load_daily_credentials_readonly({"zhipu_coding": "model-a"})
    assert list(only) == ["zhipu_coding"]
    assert only["zhipu_coding"].model["id"] == "model-a"


def test_ambiguous_profile_aborts(configure):
    configure([("deepseek-flash", True)])
    configure([("deepseek-flash", True)])
    assert not probe._load_daily_credentials_readonly()


def test_probe_does_not_initialize_missing_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    assert not probe._load_daily_credentials_readonly()
    assert not list(tmp_path.iterdir())
