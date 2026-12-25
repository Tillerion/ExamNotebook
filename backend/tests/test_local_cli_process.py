import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from backend.workspace.common import WorkspaceError
from backend.workspace.providers import local_cli


def test_detected_cli_cannot_execute_without_an_approved_profile(monkeypatch):
    monkeypatch.setattr(local_cli, "DEFAULT_CLI_WHICH", lambda _name: None)
    monkeypatch.delenv("EXAMNOTEBOOK_AGY_CLI_PATH", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", raising=False)
    status = {item.preset_id: item for item in local_cli.detect_local_clis()}
    assert set(status.keys()) == {"agy_cli"}
    assert not status["agy_cli"].launchable
    with pytest.raises(WorkspaceError, match="待验证"):
        asyncio.run(local_cli.fetch_local_cli_models("gemini_cli"))


def test_claude_uses_stdin_and_drops_unrelated_credentials(monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", "test-claude-only")
    monkeypatch.setenv("GEMINI_API_KEY", "unrelated-test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unrelated-test-key")
    spawn = asyncio.create_subprocess_exec
    question = "中文上下文" * 9000
    answer = {"blocks": [{"kind": "markdown", "markdown": "合成回答"}]}
    frames = [
        {"type": "result", "subtype": "success", "structured_output": answer, "usage": {"input_tokens": 4}}
    ]

    async def fake_executable(*args, **kwargs):
        assert "--bare" in args and "--restricted" in args
        assert args[args.index("--tools") + 1] == ""
        assert all(question not in arg for arg in args)
        assert kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "test-claude-only"
        assert "GEMINI_API_KEY" not in kwargs["env"]
        assert "ANTHROPIC_API_KEY" not in kwargs["env"]
        code = (
            "import sys; assert len(sys.stdin.buffer.read()) > 100000; "
            + "print(" + repr("\n".join(json.dumps(frame) for frame in frames)) + ")"
        )
        return await spawn(sys.executable, "-c", code, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_executable)
    result = asyncio.run(local_cli.run_local_cli_completion(
        SimpleNamespace(preset_id="claude_cli"),
        model="sonnet", instructions="Return JSON.", user_prompt=question,
    ))
    assert json.loads(result["output_text"]) == answer
    assert result["input_tokens"] == 4


def test_timeout_reaps_process_writing_to_both_pipes(monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", "isolated-test")
    spawn = asyncio.create_subprocess_exec
    child = None

    async def fake_executable(*args, **kwargs):
        nonlocal child
        if "--print" not in args:
            return await spawn(*args, **kwargs)
        code = (
            "import sys,time; sys.stderr.write('z'*100000); sys.stderr.flush(); "
            "print('{\"type\":\"init\"}',flush=True); time.sleep(30)"
        )
        child = await spawn(sys.executable, "-c", code, **kwargs)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_executable)
    with pytest.raises(WorkspaceError, match="超时"):
        asyncio.run(local_cli.run_local_cli_completion(
            SimpleNamespace(preset_id="claude_cli"), model="sonnet",
            instructions="test", user_prompt="test", timeout_seconds=0.6,
        ))
    assert child is not None and child.returncode is not None
