"""Comprehensive offline mock tests for Issue #5 Plan A: agy_cli + preset/CLI cleanup + cloud boundary."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.cloud import policy as cloud_policy
from backend.workspace.common import WorkspaceError
from backend.workspace.knowledge.contracts import ProviderVisualAttachment
from backend.workspace.providers import adapters, local_cli, registry
from backend.workspace.providers.registry import ProviderRuntimeConfig

WRITE = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


@pytest.fixture()
def isolated_app_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Fully isolated FastAPI TestClient following AGENTS.md 4-env isolation rules."""
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    local_app = tmp_path / "localappdata"
    cfg_dir.mkdir()
    data_dir.mkdir()
    local_app.mkdir()

    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    monkeypatch.delenv("EXAMNOTEBOOK_AGY_CLI_PATH", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_CLOUD", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", raising=False)
    monkeypatch.setattr(local_cli, "DEFAULT_CLI_WHICH", lambda _name: None)
    monkeypatch.setattr(local_cli, "DEFAULT_AGY_USAGE_FETCHER", None)
    local_cli._usage_cache.clear()

    from backend.app import app

    with TestClient(app, base_url="http://127.0.0.1") as client:
        mgr = app.state.workspace
        resolved_path = Path(mgr.settings()["path"]).resolve()
        assert str(resolved_path).startswith(str(tmp_path.resolve())), f"Unsafe path: {resolved_path}"
        yield client, mgr


def test_agy_path_discovery_rejects_unc_relative_and_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("EXAMNOTEBOOK_CLOUD", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", raising=False)
    monkeypatch.setattr(local_cli, "DEFAULT_CLI_WHICH", None)

    # Valid explicit local executable
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    resolved = local_cli.local_cli_launch_path("agy_cli")
    assert resolved == Path(sys.executable).resolve()

    # Reject UNC, relative, and nonexistent paths (fail closed even if host has agy)
    for bad in (
        r"\\evil-host\share\agy.exe",
        "//evil-host/share/agy.exe",
        r"\\?\UNC\evil-host\share\agy.exe",
        "agy.exe",
        "./agy.exe",
        str(tmp_path / "does_not_exist.exe"),
    ):
        monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", bad)
        assert local_cli.local_cli_launch_path("agy_cli") is None, f"Should reject {bad}"

    # Non-exe file on Windows rejected
    if sys.platform == "win32":
        txt_file = tmp_path / "fake_agy.cmd"
        txt_file.write_text("@echo hi\n", encoding="utf-8")
        monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", str(txt_file))
        assert local_cli.local_cli_launch_path("agy_cli") is None

    # %LOCALAPPDATA%\agy\bin\agy.exe discovery on Windows
    monkeypatch.delenv("EXAMNOTEBOOK_AGY_CLI_PATH", raising=False)
    if sys.platform == "win32":
        local_app = tmp_path / "LocalApp"
        agy_bin = local_app / "agy" / "bin"
        agy_bin.mkdir(parents=True)
        fake_exe = agy_bin / "agy.exe"
        fake_exe.write_bytes(b"MZ")
        monkeypatch.setenv("LOCALAPPDATA", str(local_app))
        monkeypatch.setattr(local_cli.shutil, "which", lambda _name: None)
        assert local_cli.local_cli_launch_path("agy_cli") == fake_exe.resolve()

    # shutil.which fallback also rejects UNC paths
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_local"))
    monkeypatch.setattr(local_cli.shutil, "which", lambda _name: r"\\share\agy.exe")
    assert local_cli.local_cli_launch_path("agy_cli") is None
    monkeypatch.setattr(local_cli.shutil, "which", lambda _name: sys.executable)
    assert local_cli.local_cli_launch_path("agy_cli") == Path(sys.executable).resolve()


def test_agy_env_whitelist_strips_all_secrets_and_host_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-anthropic")
    monkeypatch.setenv("STITCH_API_KEY", "secret-stitch")
    monkeypatch.setenv("EXAMNOTEBOOK_SECRET_TOKEN", "secret-examnb")
    monkeypatch.setenv("EXAM_ACCOUNT", "secret-account")
    monkeypatch.setenv("ORCA_AGENT_SESSION_SPAWN_TOKEN", "secret-orca")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "secret-agy")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "user"))

    iso_tmp = str(tmp_path / "iso_tmp")
    env = local_cli._agy_isolated_env(iso_tmp)

    for forbidden_key in (
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "STITCH_API_KEY",
        "EXAMNOTEBOOK_SECRET_TOKEN",
        "EXAM_ACCOUNT",
        "ORCA_AGENT_SESSION_SPAWN_TOKEN",
        "ANTIGRAVITY_CSRF_TOKEN",
    ):
        assert forbidden_key not in env
    assert all(not k.upper().endswith("_API_KEY") for k in env)
    assert all(not k.upper().startswith(("EXAMNOTEBOOK_", "EXAM_", "ORCA_", "ANTIGRAVITY_")) for k in env)
    assert env["TEMP"] == iso_tmp
    assert env["TMP"] == iso_tmp
    assert env["TMPDIR"] == iso_tmp
    assert env.get("USERPROFILE") == str(tmp_path / "user")


def test_agy_four_layer_isolation_40kb_stdin_schema_and_streaming(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    monkeypatch.setenv("GEMINI_API_KEY", "must-not-leak")
    monkeypatch.setenv("ORCA_SESSION_TOKEN", "must-not-leak")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "must-not-leak")

    spawn = asyncio.create_subprocess_exec
    long_prompt = "热力学第一定律与状态函数推导。" * 1000  # > 42KB UTF-8
    assert len(long_prompt.encode("utf-8")) > 40_000
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    captured: dict[str, object] = {}

    async def fake_subprocess(*args, **kwargs):
        captured["args"] = list(args)
        captured["cwd"] = kwargs["cwd"]
        captured["env"] = dict(kwargs["env"])

        # Layer 1: empty cwd + isolation flags, never dangerous flags
        assert os.listdir(kwargs["cwd"]) == []
        assert "--no-server" in args
        assert "--sandbox" in args
        assert "--disable-slash-commands" in args
        assert "--dangerously-skip-permissions" not in args
        assert "--server" not in args

        # Layer 2: strict_settings.json content
        settings_path = Path(args[args.index("--settings") + 1])
        settings_data = json.loads(settings_path.read_text(encoding="utf-8"))
        assert settings_data["agentMode"] == ""
        assert settings_data["toolPermission"] == "strict"
        assert settings_data["allowNonWorkspaceAccess"] is False
        assert settings_data["enableTerminalSandbox"] is True
        assert settings_data["disableSlashCommands"] is True
        assert settings_data["permissions"]["allow"] == []
        assert settings_data["permissions"]["ask"] == []
        assert set(settings_data["permissions"]["deny"]) == {
            "command(*)",
            "read_file(*)",
            "write_file(*)",
            "read_url(*)",
            "execute_url(*)",
            "mcp(*)",
        }

        # Layer 3: stream-json stdin/stdout + temp json-schema file + no prompt in argv
        assert args[args.index("--input-format") + 1] == "stream-json"
        assert args[args.index("--output-format") + 1] == "stream-json"
        schema_path = Path(args[args.index("--json-schema") + 1])
        assert json.loads(schema_path.read_text(encoding="utf-8")) == schema
        assert all(long_prompt not in a for a in args)

        # Effort suffix model must NOT receive conflicting --effort flag
        assert "--effort" not in args

        # Env whitelist verification
        assert "GEMINI_API_KEY" not in kwargs["env"]
        assert "ORCA_SESSION_TOKEN" not in kwargs["env"]
        assert "ANTIGRAVITY_CSRF_TOKEN" not in kwargs["env"]

        script = (
            "import json, sys\n"
            "raw = sys.stdin.buffer.read().decode('utf-8')\n"
            "lines = [ln for ln in raw.splitlines() if ln.strip()]\n"
            "assert len(lines) == 1\n"
            "payload = json.loads(lines[0])\n"
            "assert payload['event'] == 'user'\n"
            "content = payload['message']['content']\n"
            "assert len(content.encode('utf-8')) > 40000\n"
            "assert '严禁调用任何工具' in content\n"
            "print(json.dumps({'event':'init','permission_mode':'strict'}), flush=True)\n"
            "print(json.dumps({'event':'step_update','step_type':'agent_response','thinking_delta':'先看热力学'}), flush=True)\n"
            "print(json.dumps({'event':'step_update','step_type':'agent_response','text_delta':'第一部分'}), flush=True)\n"
            "print(json.dumps({'event':'step_update','step_type':'agent_response','text_delta':'第二部分'}), flush=True)\n"
            "print(json.dumps({'event':'result','status':'SUCCESS','response':'ignored','structured_output':{'answer':'热力学结论'},'usage':{'input_tokens':120,'output_tokens':18}}), flush=True)\n"
        )
        return await spawn(sys.executable, "-c", script, **{k: v for k, v in kwargs.items()})

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)

    text_chunks: list[str] = []
    thinking_chunks: list[str] = []
    cfg = ProviderRuntimeConfig(
        id="p-agy",
        preset_id="agy_cli",
        name="Antigravity CLI (agy)",
        protocol="local_cli",
        base_url="",
        api_key="",
        enabled=True,
    )
    res = asyncio.run(
        adapters.run_hub_completion(
            cfg,
            model="gemini-4-neon-high",
            instructions="请输出结构化回答。",
            user_prompt=long_prompt,
            history_messages=[{"role": "user", "content": "前情提要"}],
            json_schema=schema,
            reasoning_effort="high",
            on_text_delta=text_chunks.append,
            on_thinking_delta=thinking_chunks.append,
        )
    )

    assert json.loads(res.output_text) == {"answer": "热力学结论"}
    assert text_chunks == ["第一部分", "第二部分"]
    assert thinking_chunks == ["先看热力学"]
    assert res.input_tokens == 120
    assert res.output_tokens == 18
    # Temp root dir must be cleaned up after completion
    assert not Path(str(captured["cwd"])).exists()


_SAMPLE_23_AGY_MODELS_OUTPUT = "\n".join([
    "Fetching available models...",
    "gemini-4-neon-low\tGemini 4 Neon (Low)",
    "gemini-4-neon-medium\tGemini 4 Neon (Medium)",
    "gemini-4-neon-high\tGemini 4 Neon (High)",
    "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)",
    "gemini-helium-low\tGemini Helium (Low)",
    "gemini-helium-medium\tGemini Helium (Medium)",
    "gemini-helium-high\tGemini Helium (High)",
    "gemini-helium-xhigh\tGemini Helium (XHigh)",
    "gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)",
    "gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)",
    "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)",
    "gemini-4-hydrogen-xhigh\tGemini 4 Hydrogen (XHigh)",
    "gemini-4-carbon-low\tGemini 4 Carbon (Low)",
    "gemini-4-carbon-medium\tGemini 4 Carbon (Medium)",
    "gemini-4-carbon-high\tGemini 4 Carbon (High)",
    "claude-opus-5-5-low\tClaude Opus 5.5 (Low)",
    "claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)",
    "claude-opus-5-5-high\tClaude Opus 5.5 (High)",
    "claude-sonnet-5-5-low\tClaude Sonnet 5.5 (Low)",
    "claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)",
    "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)",
    "gemini-pro-orchestrator-neon\tOrchestrator (Neon)",
    "gemini-pro-orchestrator\tOrchestrator (Carbon)",
])


@pytest.mark.parametrize(
    ("requested_model", "reasoning_effort", "expected_cli_model"),
    [
        ("gemini-4-neon", "high", "gemini-4-neon-high"),
        ("gemini-4-neon", "xhigh", "gemini-4-neon-xhigh"),
        ("gemini-4-carbon", "xhigh", "gemini-4-carbon-high"),
        ("gemini-4-neon", None, "gemini-4-neon-medium"),
        ("gemini-4-neon", "auto", "gemini-4-neon-medium"),
        ("gemini-4-neon-low", None, "gemini-4-neon-low"),
        ("gemini-4-neon-low", "high", "gemini-4-neon-low"),
        ("gemini-pro-orchestrator-neon", None, "gemini-pro-orchestrator-neon"),
        ("gemini-pro-orchestrator-neon", "high", "gemini-pro-orchestrator-neon"),
        ("gemini-pro-orchestrator", "medium", "gemini-pro-orchestrator"),
    ],
)
def test_agy_folded_model_transparent_slug_resolution_without_effort_flag(
    monkeypatch: pytest.MonkeyPatch,
    requested_model: str,
    reasoning_effort: str | None,
    expected_cli_model: str,
):
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    spawn = asyncio.create_subprocess_exec
    seen_args: list[str] = []

    async def fake_subprocess(*args, **kwargs):
        seen_args.extend(args)
        script = (
            "import json, sys; _ = sys.stdin.read()\n"
            "print(json.dumps({'event':'result','status':'SUCCESS','response':'OK'}), flush=True)\n"
        )
        return await spawn(sys.executable, "-c", script, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)
    known = local_cli.parse_agy_models_output(_SAMPLE_23_AGY_MODELS_OUTPUT)
    result = asyncio.run(
        local_cli.run_local_cli_completion(
            SimpleNamespace(preset_id="agy_cli", models=tuple(known)),
            model=requested_model,
            instructions="hi",
            user_prompt="hello",
            reasoning_effort=reasoning_effort,
        )
    )
    assert result["output_text"] == "OK"
    assert "--effort" not in seen_args
    assert seen_args[seen_args.index("--model") + 1] == expected_cli_model


@pytest.mark.parametrize(
    ("bad_model", "bad_effort"),
    [
        ("-danger", None),
        ("gemini 4 neon", "high"),
        ("gemini-4-neon;rm", "high"),
        ("gemini-4-neon\nbad", None),
        ("gemini-4-neon", "high;rm"),
        ("gemini-4-neon", "--sandbox"),
        ("gemini-4-neon", "invalid tier"),
    ],
)
def test_agy_resolution_rejects_unsafe_model_or_effort_inputs(
    monkeypatch: pytest.MonkeyPatch, bad_model: str, bad_effort: str | None
):
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    called = False

    async def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("Subprocess must not spawn on invalid model/effort")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_if_called)

    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli"),
                model=bad_model,
                instructions="hi",
                user_prompt="hello",
                reasoning_effort=bad_effort,
            )
        )
    assert exc_info.value.status == 422
    assert exc_info.value.code == "model_unavailable"
    assert not called


@pytest.mark.parametrize(
    "malicious_event",
    [
        {"event": "step_update", "step_type": "tool", "state": "ACTIVE", "tool_name": "run_command"},
        {"event": "step_update", "step_type": "agent_response", "subagent_info": {"agent_id": "sub-1"}},
    ],
)
def test_agy_realtime_tool_and_subagent_hard_killswitch(
    monkeypatch: pytest.MonkeyPatch, malicious_event: dict
):
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    spawn = asyncio.create_subprocess_exec
    child_holder: dict[str, object] = {}

    async def fake_subprocess(*args, **kwargs):
        if "taskkill" in str(args[0]).lower():
            return await spawn(*args, **kwargs)
        child_holder["cwd"] = kwargs["cwd"]
        script = (
            "import json, sys, time\n"
            "_ = sys.stdin.read()\n"
            f"print(json.dumps({malicious_event!r}), flush=True)\n"
            "time.sleep(30)\n"
        )
        proc = await spawn(sys.executable, "-c", script, **kwargs)
        child_holder["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)

    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli"),
                model="gemini-helium-high",
                instructions="test",
                user_prompt="trigger tool",
                timeout_seconds=15.0,
            )
        )

    assert exc_info.value.code == "local_cli_tool_blocked"
    assert "已拦截本机 CLI 工具调用请求" in exc_info.value.message
    proc = child_holder["proc"]
    assert proc.returncode is not None
    assert not Path(str(child_holder["cwd"])).exists()


def test_agy_unauthenticated_error_shows_agy_login_guidance(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    spawn = asyncio.create_subprocess_exec

    async def fake_subprocess(*args, **kwargs):
        script = (
            "import sys; _ = sys.stdin.read()\n"
            "sys.stderr.write('Error: user is not logged in. Run agy login first.\\n')\n"
            "sys.exit(1)\n"
        )
        return await spawn(sys.executable, "-c", script, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)

    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli"),
                model="gemini-helium-low",
                instructions="test",
                user_prompt="hi",
            )
        )

    assert exc_info.value.status == 401
    assert exc_info.value.code == "provider_authorization_required"
    assert "agy login" in exc_info.value.message


def test_agy_rejects_visual_attachments_and_never_advertises_vision(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    called = False

    async def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("Subprocess must not spawn when visual attachments are provided")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_if_called)

    attachment = ProviderVisualAttachment(
        citation_id="S1",
        asset_id="asset-1",
        mime="image/png",
        data_url="data:image/png;base64,iVBORw0KGgo=",
        byte_size=8,
        width=16,
        height=16,
        sha256="deadbeef",
        label="q1.png",
    )
    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli"),
                model="gemini-4-neon-high",
                instructions="describe image",
                user_prompt="what is this?",
                visual_attachments=[attachment],
            )
        )
    assert exc_info.value.status == 422
    assert exc_info.value.code == "visual_review_unavailable"
    assert not called

    # Preset and local_cli spec must both declare supports_vision=False
    agy_preset = registry.PRESET_BY_ID["agy_cli"]
    assert all(m.supports_vision is False for m in agy_preset.default_models)
    assert all(m.supports_vision is False for m in local_cli.LOCAL_CLI_BY_PRESET["agy_cli"].default_models)


def test_agy_models_and_usage_parsing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    parsed_models = local_cli.parse_agy_models_output(_SAMPLE_23_AGY_MODELS_OUTPUT)
    assert [m.id for m in parsed_models] == [
        "gemini-4-neon",
        "gemini-helium",
        "gemini-4-hydrogen",
        "gemini-4-carbon",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "gemini-pro-orchestrator-neon",
        "gemini-pro-orchestrator",
    ]
    by_id = {m.id: m for m in parsed_models}
    assert by_id["gemini-4-neon"].display_name == "Gemini 4 Neon"
    assert by_id["gemini-4-neon"].reasoning_efforts == ["low", "medium", "high", "xhigh"]
    assert by_id["gemini-4-neon"].default_reasoning_effort == "medium"
    assert by_id["gemini-helium"].reasoning_efforts == ["low", "medium", "high", "xhigh"]
    assert by_id["gemini-4-hydrogen"].reasoning_efforts == ["low", "medium", "high", "xhigh"]
    assert by_id["gemini-4-carbon"].display_name == "Gemini 4 Carbon"
    assert by_id["gemini-4-carbon"].reasoning_efforts == ["low", "medium", "high"]
    assert by_id["gemini-4-carbon"].default_reasoning_effort == "medium"
    assert by_id["claude-opus-5-5"].reasoning_efforts == ["low", "medium", "high"]
    assert by_id["claude-sonnet-5-5"].display_name == "Claude Sonnet 5.5"
    assert by_id["claude-sonnet-5-5"].reasoning_efforts == ["low", "medium", "high"]
    assert by_id["gemini-pro-orchestrator-neon"].reasoning_efforts == []
    assert by_id["gemini-pro-orchestrator-neon"].default_reasoning_effort is None
    assert by_id["gemini-pro-orchestrator-neon"].supports_reasoning is False
    assert by_id["gemini-pro-orchestrator"].reasoning_efforts == []
    assert by_id["gemini-pro-orchestrator"].default_reasoning_effort is None
    assert by_id["gemini-pro-orchestrator"].supports_reasoning is False
    assert all(m.supports_vision is False and m.supports_tools is False for m in parsed_models)
    assert by_id["gemini-4-neon"].context_window == 1_000_000
    assert by_id["claude-sonnet-5-5"].context_window == 200_000

    # Folding is idempotent and registry enrichment preserves exact efforts (including xhigh & empty orchestrator)
    assert local_cli.fold_agy_cli_models(parsed_models) == parsed_models
    enriched = [registry.enrich_model_entry(m, provider_preset_id="agy_cli") for m in parsed_models]
    enriched_by_id = {m.id: m for m in enriched}
    assert enriched_by_id["gemini-4-neon"].reasoning_efforts == ["low", "medium", "high", "xhigh"]
    assert enriched_by_id["gemini-4-carbon"].reasoning_efforts == ["low", "medium", "high"]
    assert enriched_by_id["gemini-pro-orchestrator-neon"].reasoning_efforts == []
    assert enriched_by_id["gemini-pro-orchestrator-neon"].default_reasoning_effort is None

    # Test detect_agy_models via mock subprocess
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    spawn = asyncio.create_subprocess_exec

    async def fake_models_proc(*args, **kwargs):
        assert args[1] == "models"
        script = f"print({_SAMPLE_23_AGY_MODELS_OUTPUT!r})"
        return await spawn(sys.executable, "-c", script, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_models_proc)
    live_models = asyncio.run(local_cli.detect_agy_models())
    assert len(live_models) == 8
    assert [m.id for m in live_models] == [m.id for m in parsed_models]

    # Parse agy usage --json cleanly without credentials
    sample_usage = json.dumps({
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.96, "reset_time": "2026-12-26T21:53:09Z"},
                            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.84, "reset_time": "2026-12-25T07:26:04Z"},
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {"id": "3p-5h", "window": "5h", "remaining_fraction": 1.0},
                        ],
                    },
                ],
            },
        },
    })
    summary = local_cli.parse_agy_usage_output(sample_usage)
    assert summary is not None
    assert "Gemini 5h 剩 84% · 周剩 96%" in summary.summary_text
    assert "Claude/GPT 5h 剩 100%" in summary.summary_text
    assert len(summary.buckets) == 3

    # Invalid JSON / error status degrades silently to None
    assert local_cli.parse_agy_usage_output("not json") is None
    assert local_cli.parse_agy_usage_output(json.dumps({"status": "ERROR"})) is None

    # fetch_agy_usage timeout degrades silently to None
    def fake_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=1.0)

    monkeypatch.setattr(subprocess, "run", fake_timeout)
    assert local_cli.fetch_agy_usage(Path(sys.executable), timeout_seconds=0.5) is None


def test_legacy_persisted_23_agy_models_json_autofolds_on_read(
    isolated_app_client, monkeypatch: pytest.MonkeyPatch
):
    """Old DB rows storing 23 raw effort-suffixed agy models auto-fold to 8 clean models without clicking Refresh."""
    client, mgr = isolated_app_client
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)

    legacy_rows = []
    for raw_line in _SAMPLE_23_AGY_MODELS_OUTPUT.splitlines()[1:]:
        slug, label = raw_line.split("\t", 1)
        legacy_rows.append({
            "id": slug,
            "display_name": label,
            "enabled": True,
            "supports_vision": False,
            "supports_reasoning": True,
            "supports_tools": False,
            # Simulate stale old enrichment that mistakenly gave orchestrators 3 efforts
            "reasoning_efforts": ["low", "medium", "high"] if "orchestrator" in slug else [],
            "default_reasoning_effort": "medium" if "orchestrator" in slug else None,
            "slots": ["chat", "reasoning"],
        })
    assert len(legacy_rows) == 23

    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO provider_configs "
                "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "legacy-agy-23",
                    "agy_cli",
                    "Antigravity CLI (agy)",
                    "local_cli",
                    "",
                    "",
                    1,
                    json.dumps(legacy_rows, ensure_ascii=False),
                    "{}",
                    "2026-12-24T00:00:00Z",
                    "2026-12-24T00:00:00Z",
                ),
            )

    overview = client.get("/api/v1/providers").json()
    agy = next(p for p in overview["providers"] if p["id"] == "legacy-agy-23")
    assert len(agy["models"]) == 8
    by_id = {m["id"]: m for m in agy["models"]}
    assert by_id["gemini-4-neon"]["display_name"] == "Gemini 4 Neon"
    assert by_id["gemini-4-neon"]["reasoning_efforts"] == ["low", "medium", "high", "xhigh"]
    assert by_id["gemini-4-carbon"]["reasoning_efforts"] == ["low", "medium", "high"]
    assert by_id["gemini-pro-orchestrator-neon"]["reasoning_efforts"] == []
    assert by_id["gemini-pro-orchestrator-neon"]["default_reasoning_effort"] is None
    assert by_id["gemini-pro-orchestrator"]["reasoning_efforts"] == []

    # Runtime config also receives folded models cleanly
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            rt = registry.get_provider_runtime(conn, "legacy-agy-23")
    assert len(rt.models) == 8
    assert rt.find_model("gemini-4-neon").reasoning_efforts == ["low", "medium", "high", "xhigh"]
    assert rt.find_model("gemini-pro-orchestrator-neon").reasoning_efforts == []


def test_presets_and_local_cli_cleanup_and_legacy_db_compat(
    isolated_app_client, monkeypatch: pytest.MonkeyPatch
):
    client, mgr = isolated_app_client

    # 1. Presets cleanup + Gemini API guidance
    presets_resp = client.get("/api/v1/providers/presets")
    assert presets_resp.status_code == 200
    presets = {p["id"]: p for p in presets_resp.json()["presets"]}
    assert "antigravity_coding" not in presets
    for removed_cli in ("gemini_cli", "codex_cli", "qwen_cli", "kimi_cli", "opencode_cli"):
        assert removed_cli not in presets
    assert "agy_cli" in presets
    assert "gemini" in presets
    assert "Google AI Studio 免费层" in presets["gemini"]["description"]
    assert "$10 API Credits" in presets["gemini"]["description"]

    # 2. Legacy SQLite row with preset_id='antigravity_coding' still reads & deletes safely
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO provider_configs "
                "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "legacy-agy-coding-1",
                    "antigravity_coding",
                    "旧版 Antigravity 预设",
                    "gemini",
                    "https://generativelanguage.googleapis.com/v1beta",
                    "",
                    1,
                    "[]",
                    "{}",
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:00Z",
                ),
            )
    overview_before = client.get("/api/v1/providers").json()
    legacy_ids = [p["id"] for p in overview_before["providers"]]
    assert "legacy-agy-coding-1" in legacy_ids
    del_resp = client.delete("/api/v1/providers/legacy-agy-coding-1", headers=WRITE)
    assert del_resp.status_code == 204

    # 3. local_clis hides 5 unimplemented CLIs and hides unconfigured claude_cli; shows agy_cli
    clis = {c["preset_id"]: c for c in overview_before["local_clis"]}
    assert set(clis.keys()) == {"agy_cli"}
    assert clis["agy_cli"]["detected"] is False
    assert clis["agy_cli"]["launchable"] is False
    for unimpl in ("gemini_cli", "codex_cli", "qwen_cli", "kimi_cli", "opencode_cli", "claude_cli"):
        assert unimpl not in clis

    # 4. Once claude_cli env vars are set, claude_cli appears alongside agy_cli
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", "test-token")
    overview_with_claude = client.get("/api/v1/providers").json()
    clis2 = {c["preset_id"]: c for c in overview_with_claude["local_clis"]}
    assert set(clis2.keys()) == {"agy_cli", "claude_cli"}
    assert clis2["claude_cli"]["launchable"] is True

    # 5. Once agy_cli is launchable, usage summary is attached and enable syncs models
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    monkeypatch.setattr(
        local_cli,
        "DEFAULT_AGY_USAGE_FETCHER",
        lambda _p: local_cli.LocalCliUsageSummary(summary_text="Gemini 5h 剩 90% · 周剩 98%"),
    )
    overview_with_agy = client.get("/api/v1/providers").json()
    agy_card = next(c for c in overview_with_agy["local_clis"] if c["preset_id"] == "agy_cli")
    assert agy_card["launchable"] is True
    assert agy_card["usage_summary"]["summary_text"] == "Gemini 5h 剩 90% · 周剩 98%"


@pytest.mark.parametrize("profile", ["personal", "strict"])
def test_cloud_mode_strictly_blocks_agy_cli(
    isolated_app_client, monkeypatch: pytest.MonkeyPatch, profile: str
):
    client, _mgr = isolated_app_client
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_CLOUD_PROFILE", profile)
    monkeypatch.setattr(cloud_policy, "CLOUD", True)
    monkeypatch.setattr(cloud_policy, "PERSONAL", profile == "personal")
    monkeypatch.setattr(cloud_policy, "PROFILE", profile)

    # 1. local_cli_launch_path & detect_local_clis fail closed in cloud mode
    assert local_cli.local_cli_launch_path("agy_cli") is None
    assert local_cli.detect_local_clis() == []

    # 2. policy.provider rejects agy_cli with 403 cloud_forbidden
    with pytest.raises(WorkspaceError) as exc_info:
        cloud_policy.provider("local_cli", "", preset_id="agy_cli", persisted=True)
    assert exc_info.value.status == 403
    assert exc_info.value.code == "cloud_forbidden"

    # 3. GET /api/v1/providers returns empty local_clis
    overview = client.get("/api/v1/providers").json()
    assert overview["local_clis"] == []

    # 4. POST /api/v1/providers/local-cli/agy_cli/enable returns 403
    enable_resp = client.post("/api/v1/providers/local-cli/agy_cli/enable", headers=WRITE)
    assert enable_resp.status_code == 403

    # 5. P1-3: direct calls to run_local_cli_completion and fetch_local_cli_models return 403 cloud_forbidden
    with pytest.raises(WorkspaceError) as models_exc:
        asyncio.run(local_cli.fetch_local_cli_models("agy_cli", force_refresh=True))
    assert models_exc.value.status == 403
    assert models_exc.value.code == "cloud_forbidden"

    with pytest.raises(WorkspaceError) as run_exc:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli"),
                model="gemini-4-neon-high",
                instructions="test",
                user_prompt="hi",
            )
        )
    assert run_exc.value.status == 403
    assert run_exc.value.code == "cloud_forbidden"


def test_p1_1_tool_killswitch_no_concurrent_stderr_read_race(monkeypatch: pytest.MonkeyPatch):
    """P1-1: Layer 4 kill-switch with slow-exiting process holding stderr open must return 403, never RuntimeError."""
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    spawn = asyncio.create_subprocess_exec
    child_holder: dict[str, object] = {}

    async def fake_subprocess(*args, **kwargs):
        if "taskkill" in str(args[0]).lower():
            return await spawn(*args, **kwargs)
        # Child writes partial stderr, keeps stderr open, emits a tool event, and sleeps.
        # On the old code, calling _reap_process inside read_stdout raced with read_stderr
        # and crashed with RuntimeError: read() called while another coroutine is already waiting.
        script = (
            "import json, sys, time\n"
            "_ = sys.stdin.read()\n"
            "sys.stderr.write('hanging stderr stream...')\n"
            "sys.stderr.flush()\n"
            "time.sleep(0.05)\n"
            "print(json.dumps({'event':'step_update','step_type':'tool','state':'ACTIVE'}), flush=True)\n"
            "time.sleep(30)\n"
        )
        proc = await spawn(sys.executable, "-c", script, **kwargs)
        child_holder["proc"] = proc
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)

    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli"),
                model="gemini-helium-high",
                instructions="test",
                user_prompt="trigger hanging stderr race",
                timeout_seconds=15.0,
            )
        )
    assert exc_info.value.status == 403
    assert exc_info.value.code == "local_cli_tool_blocked"
    assert child_holder["proc"].returncode is not None


def test_p1_2_tool_and_subagent_detection_case_insensitive_and_nested():
    """P1-2: Detect uppercase, mixed-case, nested, and tool_use/tool_call shapes without false positives."""
    # Positive detections
    for payload in (
        {"step_type": "TOOL"},
        {"step_type": "Tool"},
        {"step": {"step_type": "TOOL"}},
        {"event": "tool_use", "type": "tool_use"},
        {"event": "TOOL_CALL"},
        {"data": {"nested": [{"type": "step_type_tool"}]}},
        {"step": {"subagent_info": {"id": "sub-1"}}},
    ):
        assert local_cli._has_agy_tool_or_subagent(payload) is True, f"Missed {payload}"

    # Negative (normal events must NOT false-positive)
    for benign in (
        {"event": "init", "tools": ["run_command", "tool"], "permission_mode": "strict"},
        {"event": "step_update", "step_type": "agent_response", "text_delta": "hello tool"},
        {"event": "result", "status": "SUCCESS", "response": "done"},
    ):
        assert local_cli._has_agy_tool_or_subagent(benign) is False, f"False positive on {benign}"


def test_p2_1_mixed_slash_unc_and_device_paths_blocked(monkeypatch: pytest.MonkeyPatch):
    """P2-1: Mixed-slash UNC and Windows device paths are rejected before Path.resolve()."""
    for bad in (
        r"/\evil\share\agy.exe",
        r"\/evil\share\agy.exe",
        r"\\?\UNC\evil\share\agy.exe",
        r"\\.\pipe\agy.exe",
        "//evil/share/agy.exe",
        r"\\evil\share\agy.exe",
    ):
        assert local_cli._is_unc_path(bad) is True, f"Should detect UNC/device path: {bad}"
        assert local_cli._validate_local_executable(bad) is None
        monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", bad)
        assert local_cli.local_cli_launch_path("agy_cli") is None


def test_p2_2_registry_local_cli_presets_explicitly_disable_tools():
    """P2-2: registry.py agy_cli & claude_cli default models must declare supports_tools=False."""
    for preset_id in ("agy_cli", "claude_cli"):
        preset = registry.PRESET_BY_ID[preset_id]
        assert preset.default_models, f"Missing default models for {preset_id}"
        for model in preset.default_models:
            assert model.supports_tools is False, f"{preset_id}:{model.id} must set supports_tools=False"
            assert model.supports_vision is False, f"{preset_id}:{model.id} must set supports_vision=False"


def _insert_local_cli_row(
    mgr,
    *,
    provider_id: str,
    preset_id: str,
    name: str,
    enabled: bool = True,
    models: list | None = None,
) -> None:
    if models is None:
        models = [m.model_dump(mode="json") for m in local_cli.LOCAL_CLI_BY_PRESET[preset_id].default_models]
    with mgr.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO provider_configs "
            "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, models_json, extra_json, created_at, updated_at) "
            "VALUES (?, ?, ?, 'local_cli', '', '', ?, ?, '{}', '2026-12-25T00:00:00Z', '2026-12-25T00:00:00Z')",
            (
                provider_id,
                preset_id,
                name,
                1 if enabled else 0,
                json.dumps(models, ensure_ascii=False),
            ),
        )


def test_plan_c_strict_cloud_always_blocks_agy_cli_even_when_optin_true(
    isolated_app_client, monkeypatch: pytest.MonkeyPatch
):
    """Strict public cloud MUST ALWAYS hide and 403 agy_cli regardless of personal opt-in preference."""
    client, mgr = isolated_app_client
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    _insert_local_cli_row(mgr, provider_id="agy-strict-1", preset_id="agy_cli", name="Antigravity CLI (agy)", enabled=True)

    # Host turns ON personal sharing while in local mode
    put_local = client.put(
        "/api/v1/providers/local-cli/agy_cli/personal-sharing",
        json={"enabled": True},
        headers=WRITE,
    )
    assert put_local.status_code == 200
    assert put_local.json() == {"allow_personal_agy_cli": True}
    assert cloud_policy.get_allow_personal_agy_cli() is True

    # Switch to strict cloud mode
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_CLOUD_PROFILE", "strict")
    monkeypatch.setattr(cloud_policy, "CLOUD", True)
    monkeypatch.setattr(cloud_policy, "PERSONAL", False)
    monkeypatch.setattr(cloud_policy, "PROFILE", "strict")
    monkeypatch.setattr(cloud_policy, "enabled", lambda: {"enabled": True, "allow_web_search": 1})

    assert cloud_policy.is_personal_agy_cli_allowed() is False
    assert local_cli.local_cli_launch_path("agy_cli") is None
    assert local_cli.detect_local_clis({"agy_cli": ("agy-strict-1", True)}) == []

    overview = client.get("/api/v1/providers").json()
    assert overview["allow_personal_agy_cli"] is False
    assert overview["local_clis"] == []
    assert all(p["id"] != "agy-strict-1" for p in overview["providers"])

    assert client.get("/api/v1/providers/local-cli/agy_cli/usage").status_code == 403
    assert client.get("/api/v1/providers/agy-strict-1/models").status_code == 403
    assert client.get("/api/v1/providers/agy-strict-1/models?refresh=1").status_code == 403
    assert client.post("/api/v1/providers/agy-strict-1/test", headers=WRITE).status_code == 403
    assert client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat", "provider_id": "agy-strict-1", "model_id": "gemini-4-neon"}]},
        headers=WRITE,
    ).status_code == 403
    assert client.put(
        "/api/v1/providers/local-cli/agy_cli/personal-sharing",
        json={"enabled": True},
        headers=WRITE,
    ).status_code == 403

    with pytest.raises(WorkspaceError) as usage_exc:
        local_cli.fetch_agy_usage(Path(sys.executable))
    assert usage_exc.value.status == 403 and usage_exc.value.code == "cloud_forbidden"

    with pytest.raises(WorkspaceError) as models_exc:
        asyncio.run(local_cli.fetch_local_cli_models("agy_cli", force_refresh=True))
    assert models_exc.value.status == 403 and models_exc.value.code == "cloud_forbidden"

    with pytest.raises(WorkspaceError) as run_exc:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli", enabled=True),
                model="gemini-4-neon",
                instructions="test",
                user_prompt="hi",
            )
        )
    assert run_exc.value.status == 403 and run_exc.value.code == "cloud_forbidden"


def test_plan_c_personal_cloud_default_off_and_optin_security_matrix(
    isolated_app_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Verify default OFF, opt-in ON desensitization, disabled/claude_cli 403, remote write 403, and 4-layer sandbox."""
    client, mgr = isolated_app_client
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", "synthetic-oauth-token")

    _insert_local_cli_row(mgr, provider_id="agy-enabled", preset_id="agy_cli", name="Antigravity CLI (agy)", enabled=True)
    _insert_local_cli_row(mgr, provider_id="agy-disabled", preset_id="agy_cli", name="Antigravity CLI (Disabled)", enabled=False)
    _insert_local_cli_row(mgr, provider_id="claude-enabled", preset_id="claude_cli", name="Claude Code", enabled=True)

    # Default state in local mode is strictly False
    local_overview = client.get("/api/v1/providers").json()
    assert local_overview["allow_personal_agy_cli"] is False

    # 1. Enter personal cloud mode with default OFF (including EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY=1 as worker.py sets)
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_CLOUD_PROFILE", "personal")
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    monkeypatch.setattr(cloud_policy, "CLOUD", True)
    monkeypatch.setattr(cloud_policy, "PERSONAL", True)
    monkeypatch.setattr(cloud_policy, "PROFILE", "personal")
    monkeypatch.setattr(cloud_policy, "enabled", lambda: {"enabled": True, "allow_web_search": 1})

    off_overview = client.get("/api/v1/providers").json()
    assert off_overview["allow_personal_agy_cli"] is False
    assert off_overview["local_clis"] == []
    assert off_overview["providers"] == []
    assert client.get("/api/v1/providers/local-cli/agy_cli/usage").status_code == 403
    assert client.get("/api/v1/providers/agy-enabled/models").status_code == 403
    assert client.post("/api/v1/providers/agy-enabled/test", headers=WRITE).status_code == 403
    assert client.put(
        "/api/v1/providers/local-cli/agy_cli/personal-sharing",
        json={"enabled": True},
        headers=WRITE,
    ).status_code == 403
    with pytest.raises(WorkspaceError) as off_usage_exc:
        local_cli.fetch_agy_usage(Path(sys.executable))
    assert off_usage_exc.value.status == 403 and off_usage_exc.value.code == "cloud_forbidden"

    # 2. Host explicitly enables opt-in while back in local mode
    monkeypatch.setattr(cloud_policy, "CLOUD", False)
    assert cloud_policy.set_allow_personal_agy_cli(True) is True
    monkeypatch.setattr(cloud_policy, "CLOUD", True)

    # Provide read-only usage summary hook (no host agy spawn)
    monkeypatch.setattr(
        local_cli,
        "DEFAULT_AGY_USAGE_FETCHER",
        lambda _p: local_cli.LocalCliUsageSummary(
            summary_text="Gemini 5h 剩 88% · 周剩 95%",
            buckets=[
                local_cli.LocalCliUsageBucket(
                    group="Gemini",
                    window="5h",
                    remaining_percent=88,
                    reset_time="2026-12-25T18:00:00Z",
                )
            ],
        ),
    )

    # GET /api/v1/providers returns ONLY enabled agy_cli (8 folded models) and strictly ZERO host disk paths!
    on_overview = client.get("/api/v1/providers").json()
    assert on_overview["allow_personal_agy_cli"] is True
    assert [p["id"] for p in on_overview["providers"]] == ["agy-enabled"]
    assert len(on_overview["providers"][0]["models"]) == 8
    assert len(on_overview["local_clis"]) == 1
    assert on_overview["local_clis"][0]["preset_id"] == "agy_cli"
    assert on_overview["local_clis"][0]["binary_path"] == ""

    serialized = json.dumps(on_overview, ensure_ascii=False)
    for forbidden_leak in (
        sys.executable,
        str(Path(sys.executable).parent),
        str(tmp_path),
        "C:\\",
        "D:\\",
        "F:\\",
        "claude-enabled",
        "agy-disabled",
        "synthetic-oauth-token",
    ):
        assert forbidden_leak not in serialized, f"Leaked sensitive string: {forbidden_leak}"

    # Usage endpoint returns desensitized quota, zero paths
    usage_resp = client.get("/api/v1/providers/local-cli/agy_cli/usage?refresh=1")
    assert usage_resp.status_code == 200
    usage_json = usage_resp.json()
    assert usage_json["available"] is True
    assert "Gemini 5h 剩 88%" in usage_json["usage_summary"]["summary_text"]
    assert sys.executable not in json.dumps(usage_json, ensure_ascii=False)

    # Slots: enabled agy_cli allowed for chat/reasoning, rejected for vision (422), disabled & claude_cli -> 403
    slot_ok = client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat", "provider_id": "agy-enabled", "model_id": "gemini-4-neon"}]},
        headers=WRITE,
    )
    assert slot_ok.status_code == 200
    chat_slot = next(s for s in slot_ok.json()["slots"] if s["slot"] == "chat")
    assert chat_slot["provider_id"] == "agy-enabled"
    assert chat_slot["model_id"] == "gemini-4-neon"

    assert client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "vision", "provider_id": "agy-enabled", "model_id": "gemini-4-neon"}]},
        headers=WRITE,
    ).status_code == 422
    assert client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat", "provider_id": "agy-disabled", "model_id": "gemini-4-neon"}]},
        headers=WRITE,
    ).status_code == 403
    assert client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat", "provider_id": "claude-enabled", "model_id": "sonnet"}]},
        headers=WRITE,
    ).status_code == 403

    # Mock subprocess to verify 4-layer sandbox on models?refresh=1, /test, and completion
    spawn = asyncio.create_subprocess_exec
    sandbox_checks: list[str] = []

    async def fake_subprocess(*args, **kwargs):
        assert os.listdir(kwargs["cwd"]) == []
        assert "EXAMNOTEBOOK_CLOUD" not in kwargs["env"]
        assert "EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN" not in kwargs["env"]
        if len(args) >= 2 and args[1] == "models":
            sandbox_checks.append("models")
            script = f"print({_SAMPLE_23_AGY_MODELS_OUTPUT!r})"
            return await spawn(sys.executable, "-c", script, **kwargs)
        sandbox_checks.append("completion")
        assert "--no-server" in args
        assert "--sandbox" in args
        assert "--disable-slash-commands" in args
        script = (
            "import json, sys; _ = sys.stdin.read()\n"
            "print(json.dumps({'event':'result','status':'SUCCESS','response':'个人联网沙箱回答'}), flush=True)\n"
        )
        return await spawn(sys.executable, "-c", script, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)

    refreshed = client.get("/api/v1/providers/agy-enabled/models?refresh=1")
    assert refreshed.status_code == 200
    assert len(refreshed.json()["models"]) == 8

    tested = client.post("/api/v1/providers/agy-enabled/test", headers=WRITE)
    assert tested.status_code == 200
    assert tested.json()["ok"] is True
    assert tested.json()["model_count"] == 8

    with mgr.lease() as store, store.transaction(write=False) as conn:
        agy_runtime = registry.get_provider_runtime(conn, "agy-enabled", require_enabled=True)
    comp = asyncio.run(
        adapters.run_hub_completion(
            agy_runtime,
            model="gemini-4-neon",
            instructions="简答",
            user_prompt="什么是熵增？",
            reasoning_effort="high",
        )
    )
    assert comp.output_text == "个人联网沙箱回答"
    assert sandbox_checks == ["models", "models", "completion"]

    # Disabled agy_cli & claude_cli remain strictly 403 across all endpoints and direct calls
    assert client.get("/api/v1/providers/agy-disabled/models").status_code == 403
    assert client.get("/api/v1/providers/agy-disabled/models?refresh=1").status_code == 403
    assert client.post("/api/v1/providers/agy-disabled/test", headers=WRITE).status_code == 403
    assert client.get("/api/v1/providers/claude-enabled/models").status_code == 403
    assert client.post("/api/v1/providers/claude-enabled/test", headers=WRITE).status_code == 403
    with pytest.raises(WorkspaceError) as dis_exc:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="agy_cli", enabled=False),
                model="gemini-4-neon",
                instructions="x",
                user_prompt="y",
            )
        )
    assert dis_exc.value.status == 403 and dis_exc.value.code == "cloud_forbidden"
    with pytest.raises(WorkspaceError) as claude_exc:
        asyncio.run(
            local_cli.run_local_cli_completion(
                SimpleNamespace(preset_id="claude_cli", enabled=True),
                model="sonnet",
                instructions="x",
                user_prompt="y",
            )
        )
    assert claude_exc.value.status == 403 and claude_exc.value.code == "cloud_forbidden"

    # Remote write/mutation endpoints remain strictly 403
    assert client.post("/api/v1/providers/local-cli/agy_cli/enable", headers=WRITE).status_code == 403
    assert client.put(
        "/api/v1/providers/local-cli/agy_cli/personal-sharing",
        json={"enabled": False},
        headers=WRITE,
    ).status_code == 403
    assert client.patch("/api/v1/providers/agy-enabled", json={"name": "Hijacked"}, headers=WRITE).status_code == 403
    assert client.delete("/api/v1/providers/agy-enabled", headers=WRITE).status_code == 403
    with pytest.raises(WorkspaceError) as set_exc:
        cloud_policy.set_allow_personal_agy_cli(False)
    assert set_exc.value.status == 403 and set_exc.value.code == "cloud_forbidden"


def test_plan_c_host_concurrency_semaphore_429_and_clean_release(monkeypatch: pytest.MonkeyPatch):
    """Max 2 concurrent agy subprocesses: 3rd returns 429 local_cli_busy; exceptions always release without deadlock."""
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    monkeypatch.setattr(local_cli, "AGY_MAX_CONCURRENT_PROCESSES", 2)
    monkeypatch.setattr(local_cli, "AGY_CONCURRENCY_WAIT_TIMEOUT_SECONDS", 0.08)

    async def _exercise():
        started_count = 0
        both_running = asyncio.Event()
        release_gate = asyncio.Event()

        async def mock_runner(**kwargs):
            nonlocal started_count
            if kwargs["user_prompt"] == "boom":
                started_count += 1
                if started_count == 2:
                    both_running.set()
                await release_gate.wait()
                raise WorkspaceError(403, "local_cli_tool_blocked", "模拟工具拦截异常")
            if kwargs["user_prompt"] == "hold":
                started_count += 1
                if started_count == 2:
                    both_running.set()
                await release_gate.wait()
                return {"output_text": "held-ok", "model": kwargs["model"], "latency_ms": 5}
            return {"output_text": f"ok:{kwargs['user_prompt']}", "model": kwargs["model"], "latency_ms": 1}

        monkeypatch.setattr(local_cli, "DEFAULT_LOCAL_CLI_RUNNER", mock_runner)
        cfg = SimpleNamespace(preset_id="agy_cli", enabled=True)

        t1 = asyncio.create_task(
            local_cli.run_local_cli_completion(cfg, model="gemini-4-neon", instructions="i", user_prompt="hold")
        )
        t2 = asyncio.create_task(
            local_cli.run_local_cli_completion(cfg, model="gemini-4-neon", instructions="i", user_prompt="boom")
        )
        await asyncio.wait_for(both_running.wait(), timeout=2.0)

        # 3rd concurrent request MUST time out cleanly with 429 local_cli_busy
        with pytest.raises(WorkspaceError) as busy_exc:
            await local_cli.run_local_cli_completion(
                cfg, model="gemini-4-neon", instructions="i", user_prompt="third"
            )
        assert busy_exc.value.status == 429
        assert busy_exc.value.code == "local_cli_busy"
        assert "繁忙" in busy_exc.value.message

        # Release the 2 running slots (one succeeds, one raises an exception)
        release_gate.set()
        res1 = await t1
        assert res1["output_text"] == "held-ok"
        with pytest.raises(WorkspaceError) as err2:
            await t2
        assert err2.value.code == "local_cli_tool_blocked"

        # Both slots MUST have been released cleanly (zero deadlock): 2 fresh requests succeed immediately
        r_after_1, r_after_2 = await asyncio.gather(
            local_cli.run_local_cli_completion(cfg, model="gemini-4-neon", instructions="i", user_prompt="after-1"),
            local_cli.run_local_cli_completion(cfg, model="gemini-4-neon", instructions="i", user_prompt="after-2"),
        )
        assert r_after_1["output_text"] == "ok:after-1"
        assert r_after_2["output_text"] == "ok:after-2"

    asyncio.run(_exercise())


def test_p1_1_usage_singleflight_and_cooldown_coalesces_10_concurrent_force_refreshes(
    monkeypatch: pytest.MonkeyPatch,
):
    """P1-1: 10 concurrent force_refresh usage queries coalesce into 1 in-flight spawn and honor cooldown & error recovery."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.delenv("EXAMNOTEBOOK_CLOUD", raising=False)
    monkeypatch.setattr(cloud_policy, "CLOUD", False)
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    monkeypatch.setattr(local_cli, "DEFAULT_AGY_USAGE_FETCHER", None)
    monkeypatch.setattr(local_cli, "_USAGE_REFRESH_COOLDOWN_SECONDS", 4.0)
    local_cli._usage_cache.clear()

    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    total_spawns = 0
    started_evt = threading.Event()
    release_evt = threading.Event()

    def slow_fetch(path: Path) -> local_cli.LocalCliUsageSummary:
        nonlocal in_flight, max_in_flight, total_spawns
        with lock:
            in_flight += 1
            total_spawns += 1
            max_in_flight = max(max_in_flight, in_flight)
            started_evt.set()
        try:
            release_evt.wait(timeout=2.0)
            return local_cli.LocalCliUsageSummary(summary_text="Gemini 5h 剩 91%")
        finally:
            with lock:
                in_flight -= 1

    monkeypatch.setattr(local_cli, "fetch_agy_usage", slow_fetch)
    exe_path = Path(sys.executable)

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [
            pool.submit(local_cli._get_cached_agy_usage, exe_path, force_refresh=True)
            for _ in range(10)
        ]
        assert started_evt.wait(timeout=2.0)
        time.sleep(0.05)
        release_evt.set()
        results = [f.result(timeout=5.0) for f in futures]

    assert max_in_flight == 1
    assert total_spawns == 1
    assert all(r is not None and r.summary_text == "Gemini 5h 剩 91%" for r in results)

    # Immediate follow-up force_refresh within cooldown reuses cached summary without spawning again
    cooldown_res = local_cli._get_cached_agy_usage(exe_path, force_refresh=True)
    assert cooldown_res is not None and cooldown_res.summary_text == "Gemini 5h 剩 91%"
    assert total_spawns == 1

    # Exception in leader MUST clear singleflight state and wake all waiters without deadlock
    local_cli._usage_cache.clear()
    err_started = threading.Event()
    err_release = threading.Event()

    def failing_fetch(_path: Path):
        err_started.set()
        err_release.wait(timeout=2.0)
        raise RuntimeError("transient subprocess crash")

    monkeypatch.setattr(local_cli, "fetch_agy_usage", failing_fetch)
    with ThreadPoolExecutor(max_workers=4) as pool:
        err_futs = [
            pool.submit(local_cli._get_cached_agy_usage, exe_path, force_refresh=True)
            for _ in range(4)
        ]
        assert err_started.wait(timeout=2.0)
        time.sleep(0.03)
        err_release.set()
        assert [f.result(timeout=5.0) for f in err_futs] == [None, None, None, None]

    assert local_cli._usage_in_flight is None
    monkeypatch.setattr(
        local_cli,
        "fetch_agy_usage",
        lambda _p: local_cli.LocalCliUsageSummary(summary_text="Gemini 5h 剩 95%"),
    )
    recovered = local_cli._get_cached_agy_usage(exe_path, force_refresh=True)
    assert recovered is not None and recovered.summary_text == "Gemini 5h 剩 95%"


def test_p1_2_cross_thread_multi_loop_concurrency_cap_and_zero_slot_leak(
    monkeypatch: pytest.MonkeyPatch,
):
    """P1-2: Process-wide limiter caps concurrency <= 2 across multiple threads & event loops and never leaks slots."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    monkeypatch.setattr(local_cli, "AGY_MAX_CONCURRENT_PROCESSES", 2)
    monkeypatch.setattr(local_cli, "AGY_CONCURRENCY_WAIT_TIMEOUT_SECONDS", 0.12)

    lock = threading.Lock()
    in_flight = 0
    actual_max_in_flight = 0
    two_active = threading.Event()
    release_all = threading.Event()

    async def cross_thread_runner(**kwargs):
        nonlocal in_flight, actual_max_in_flight
        with lock:
            in_flight += 1
            actual_max_in_flight = max(actual_max_in_flight, in_flight)
            if in_flight == 2:
                two_active.set()
        try:
            await asyncio.to_thread(release_all.wait, 2.0)
            return {"output_text": f"done:{kwargs['user_prompt']}", "model": kwargs["model"], "latency_ms": 1}
        finally:
            with lock:
                in_flight -= 1

    monkeypatch.setattr(local_cli, "DEFAULT_LOCAL_CLI_RUNNER", cross_thread_runner)
    cfg = SimpleNamespace(preset_id="agy_cli", enabled=True)

    def run_two_in_own_loop(thread_idx: int) -> list[str]:
        async def _batch():
            async def _one(k: int) -> str:
                try:
                    res = await local_cli.run_local_cli_completion(
                        cfg,
                        model="gemini-4-neon",
                        instructions="i",
                        user_prompt=f"t{thread_idx}-{k}",
                    )
                    return str(res["output_text"])
                except WorkspaceError as exc:
                    return f"err:{exc.status}:{exc.code}"

            return list(await asyncio.gather(_one(1), _one(2)))

        return asyncio.run(_batch())

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_two_in_own_loop, 1)
        f2 = pool.submit(run_two_in_own_loop, 2)
        assert two_active.wait(timeout=2.0)
        # Hold the 2 active slots longer than the 0.12s waiter timeout so the other 2 hit 429
        import time

        time.sleep(0.22)
        release_all.set()
        outcomes = f1.result(timeout=5.0) + f2.result(timeout=5.0)

    assert actual_max_in_flight == 2
    assert sum(1 for item in outcomes if item.startswith("done:")) == 2
    assert sum(1 for item in outcomes if item == "err:429:local_cli_busy") == 2
    assert local_cli._agy_in_flight == 0
    assert len(local_cli._agy_waiters) == 0

    # Fresh cross-thread calls succeed immediately with zero slot leak or deadlock
    async def fast_runner(**kwargs):
        return {"output_text": f"fast:{kwargs['user_prompt']}", "model": kwargs["model"], "latency_ms": 1}

    monkeypatch.setattr(local_cli, "DEFAULT_LOCAL_CLI_RUNNER", fast_runner)
    with ThreadPoolExecutor(max_workers=2) as pool:
        r1 = pool.submit(
            lambda: asyncio.run(
                local_cli.run_local_cli_completion(cfg, model="gemini-4-neon", instructions="i", user_prompt="ok1")
            )
        )
        r2 = pool.submit(
            lambda: asyncio.run(
                local_cli.run_local_cli_completion(cfg, model="gemini-4-neon", instructions="i", user_prompt="ok2")
            )
        )
        assert r1.result(timeout=5.0)["output_text"] == "fast:ok1"
        assert r2.result(timeout=5.0)["output_text"] == "fast:ok2"
    assert local_cli._agy_in_flight == 0


def test_p2_1_disabled_agy_cli_returns_403_in_runtime_turns_and_playground(
    isolated_app_client, monkeypatch: pytest.MonkeyPatch
):
    """P2-1: Disabled agy_cli in personal cloud returns uniform 403 cloud_forbidden on runtime, /turns, and /playground/stream."""
    client, mgr = isolated_app_client
    monkeypatch.setenv("EXAMNOTEBOOK_AGY_CLI_PATH", sys.executable)
    secret_name = "Private Disabled AGY Display Name"
    _insert_local_cli_row(mgr, provider_id="agy-dis-p21", preset_id="agy_cli", name=secret_name, enabled=False)

    # Create a notebook + conversation in local mode and enable personal sharing
    nb = client.post("/api/v1/notebooks", json={"title": "P2-1 测试课"}, headers=WRITE).json()
    conv = client.post(f"/api/v1/notebooks/{nb['id']}/conversations", json={"title": "测试会话"}, headers=WRITE).json()
    assert cloud_policy.set_allow_personal_agy_cli(True) is True

    # Enter personal cloud mode
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_CLOUD_PROFILE", "personal")
    monkeypatch.setattr(cloud_policy, "CLOUD", True)
    monkeypatch.setattr(cloud_policy, "PERSONAL", True)
    monkeypatch.setattr(cloud_policy, "PROFILE", "personal")
    monkeypatch.setattr(cloud_policy, "enabled", lambda: {"enabled": True, "allow_web_search": 1})

    # 1. Direct _row_to_runtime / get_provider_runtime returns 403 cloud_forbidden without leaking provider name
    with mgr.lease() as store, store.transaction(write=False) as conn:
        with pytest.raises(WorkspaceError) as rt_exc:
            registry.get_provider_runtime(conn, "agy-dis-p21", require_enabled=False)
    assert rt_exc.value.status == 403
    assert rt_exc.value.code == "cloud_forbidden"
    assert secret_name not in rt_exc.value.message

    # 2. POST /playground/stream returns 403 cloud_forbidden without name leak
    pg_resp = client.post(
        "/api/v1/playground/stream",
        json={"provider_id": "agy-dis-p21", "model": "gemini-4-neon", "prompt": "hello"},
        headers=WRITE,
    )
    assert pg_resp.status_code == 403
    assert pg_resp.json()["detail"]["code"] == "cloud_forbidden"
    assert secret_name not in pg_resp.text

    # 3. POST /notebooks/{nb}/conversations/{conv}/turns returns 403 cloud_forbidden without name leak
    turn_resp = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        json={
            "run_id": "11111111-2222-3333-4444-555555555555",
            "question": "测试提问",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": "agy-dis-p21",
            "model": "gemini-4-neon",
        },
        headers=WRITE,
    )
    assert turn_resp.status_code == 403
    assert turn_resp.json()["detail"]["code"] == "cloud_forbidden"
    assert secret_name not in turn_resp.text


def test_p2_2_set_allow_personal_agy_cli_rejects_dangling_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P2-2: set_allow_personal_agy_cli rejects dangling symlinks and symlinked parent directories."""
    cfg_dir = tmp_path / "cfg_p22"
    cfg_dir.mkdir()
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setattr(cloud_policy, "CLOUD", False)

    pref_path = cfg_dir / "personal-agy-cli.json"
    dangling_target = tmp_path / "does-not-exist-target.json"

    symlink_created = False
    try:
        os.symlink(dangling_target, pref_path)
        symlink_created = True
    except OSError:
        # Unprivileged Windows accounts may lack SeCreateSymbolicLinkPrivilege; simulate dangling symlink directly.
        orig_is_symlink = Path.is_symlink

        def fake_is_symlink(self: Path) -> bool:
            if os.path.normcase(str(self)) == os.path.normcase(str(pref_path)):
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    assert not pref_path.exists()
    assert pref_path.is_symlink()

    with pytest.raises(WorkspaceError) as exc_info:
        cloud_policy.set_allow_personal_agy_cli(True)
    assert exc_info.value.status == 403
    assert exc_info.value.code == "cloud_forbidden"
    assert not dangling_target.exists()
    if symlink_created:
        pref_path.unlink()
