"""Local Coding CLI inventory and the supported restricted Claude adapter."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..common import WorkspaceError
from ..knowledge.contracts import ProviderVisualAttachment
from .public_network import public_egress_enabled
from .registry import ProviderModelEntry, ProviderRuntimeConfig

DEFAULT_CLI_TIMEOUT_SECONDS = 120.0
MAX_CLI_OUTPUT_BYTES = 2 * 1024 * 1024

# Optional test hook replacing real subprocess execution with an async mock callable:
# (cfg, model, instructions, user_prompt, history_messages, json_schema, on_text_delta) -> dict
DEFAULT_LOCAL_CLI_RUNNER: Callable[..., Awaitable[dict[str, Any]]] | None = None

# Optional test hook replacing binary path detection: (binary_name) -> str | None
DEFAULT_CLI_WHICH: Callable[[str], str | None] | None = None

@dataclass(frozen=True, slots=True)
class LocalCliSpec:
    preset_id: str
    name: str
    binary_names: tuple[str, ...]
    description: str
    primary: bool
    default_models: tuple[ProviderModelEntry, ...]


def _cm(
    mid: str,
    label: str,
    *,
    reasoning: bool = False,
    ctx: int | None = 200_000,
) -> ProviderModelEntry:
    slots: list[Any] = ["chat"]
    if reasoning:
        slots.append("reasoning")
    return ProviderModelEntry(
        id=mid,
        display_name=label,
        supports_vision=False,
        supports_reasoning=reasoning,
        supports_structured_outputs=True,
        context_window=ctx,
        slots=slots,
    )


LOCAL_CLI_SPECS: tuple[LocalCliSpec, ...] = (
    LocalCliSpec(
        preset_id="agy_cli",
        name="Google Antigravity (本机额度)",
        binary_names=("agy",),
        description="本机 Coding CLI",
        primary=True,
        default_models=(
            _cm("gemini-4-neon-high", "Gemini 4 Neon (High)", reasoning=True, ctx=1_000_000),
            _cm("gemini-4-neon-medium", "Gemini 4 Neon (Medium)", reasoning=True, ctx=1_000_000),
            _cm("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)", reasoning=True, ctx=1_000_000),
            _cm("gemini-3.8-flash-high", "Gemini 3.8 Flash (High)", reasoning=True, ctx=1_000_000),
            _cm("claude-opus-5-5-high", "Claude Opus 5.5 (High)", reasoning=True, ctx=200_000),
            _cm("claude-sonnet-5-5-high", "Claude Sonnet 5.5 (High)", reasoning=True, ctx=200_000),
        ),
    ),
    LocalCliSpec(
        preset_id="claude_cli",
        name="Claude Code (本机订阅)",
        binary_names=("claude",),
        description="本机 Coding CLI",
        primary=True,
        default_models=(
            _cm("sonnet", "Claude Sonnet (默认最新)", reasoning=True, ctx=200_000),
            _cm("opus", "Claude Opus (旗舰推理)", reasoning=True, ctx=200_000),
            _cm("haiku", "Claude Haiku (快速轻量)", reasoning=False, ctx=200_000),
        ),
    ),
    LocalCliSpec(
        preset_id="gemini_cli",
        name="Google Gemini CLI (Code Assist)",
        binary_names=("gemini",),
        description="本机 Coding CLI",
        primary=False,
        default_models=(
            _cm("gemini-2.5-pro", "Gemini 2.5 Pro", reasoning=True, ctx=1_000_000),
            _cm("gemini-2.5-flash", "Gemini 2.5 Flash", reasoning=True, ctx=1_000_000),
        ),
    ),
    LocalCliSpec(
        preset_id="codex_cli",
        name="OpenAI Codex CLI (本机命令行)",
        binary_names=("codex",),
        description="本机 Coding CLI",
        primary=False,
        default_models=(
            _cm("gpt-5-codex", "GPT-5 Codex", reasoning=True, ctx=200_000),
            _cm("o4-mini", "o4-mini", reasoning=True, ctx=200_000),
        ),
    ),
    LocalCliSpec(
        preset_id="qwen_cli",
        name="Qwen Code CLI (本机)",
        binary_names=("qwen", "qwen-code"),
        description="本机 Coding CLI",
        primary=False,
        default_models=(
            _cm("qwen3-coder-plus", "Qwen3 Coder Plus", reasoning=True, ctx=262_144),
        ),
    ),
    LocalCliSpec(
        preset_id="kimi_cli",
        name="Kimi CLI (本机)",
        binary_names=("kimi",),
        description="本机 Coding CLI",
        primary=False,
        default_models=(
            _cm("kimi-k2", "Kimi K2", reasoning=True, ctx=128_000),
        ),
    ),
    LocalCliSpec(
        preset_id="opencode_cli",
        name="OpenCode CLI (本机)",
        binary_names=("opencode",),
        description="本机 Coding CLI",
        primary=False,
        default_models=(
            _cm("default", "OpenCode 默认模型", reasoning=True, ctx=128_000),
        ),
    ),
)

LOCAL_CLI_BY_PRESET: dict[str, LocalCliSpec] = {spec.preset_id: spec for spec in LOCAL_CLI_SPECS}


class LocalCliStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset_id: str
    name: str
    binary: str
    detected: bool
    binary_path: str = ""
    description: str
    primary: bool = False
    configured_provider_id: str | None = None
    configured_enabled: bool = False
    launchable: bool = False
    status_message: str = "待验证"
    model_source: str = "preset"


def local_cli_launch_path(preset_id: str) -> Path | None:
    """Keep PATH detection informational. Only a locally configured native binary can execute."""
    if (
        public_egress_enabled()
        or preset_id != "claude_cli"
        or not os.environ.get("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", "").strip()
    ):
        return None
    raw = os.environ.get("EXAMNOTEBOOK_CLAUDE_CLI_PATH", "").strip()
    path = Path(raw)
    if not path.is_absolute() or not path.is_file():
        return None
    if sys.platform == "win32" and (path.suffix.lower() != ".exe" or raw.startswith("\\\\")):
        return None
    if not os.access(path, os.X_OK):
        return None
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if sys.platform == "win32" and resolved.suffix.lower() != ".exe":
        return None
    return resolved


def _require_launch_path(preset_id: str) -> Path:
    path = local_cli_launch_path(preset_id)
    if path is None:
        raise WorkspaceError(503, "provider_unavailable", "此本机 CLI 执行配置待验证。请使用已接入的模型通道。")
    return path


def detect_local_clis(
    configured_by_preset: Mapping[str, tuple[str, bool]] | None = None,
) -> list[LocalCliStatus]:
    configured = configured_by_preset or {}
    out: list[LocalCliStatus] = []
    which = DEFAULT_CLI_WHICH or shutil.which
    for spec in LOCAL_CLI_SPECS:
        binary = spec.binary_names[0]
        detected = ""
        for candidate in spec.binary_names:
            if found := which(candidate):
                binary, detected = candidate, found
                break
        approved = local_cli_launch_path(spec.preset_id)
        provider_id, enabled = configured.get(spec.preset_id, (None, False))
        if approved:
            status_message = "独立 OAuth 已配置，模型来自预设，登录状态以首次请求为准。"
        elif spec.preset_id == "claude_cli":
            status_message = "需配置受信二进制与独立 OAuth，详见 README。"
        else:
            status_message = "执行配置待验证，当前可查看安装状态。"
        out.append(LocalCliStatus(
            preset_id=spec.preset_id,
            name=spec.name,
            binary=binary,
            detected=bool(detected or approved),
            binary_path=str(approved or detected),
            description=spec.description,
            primary=spec.primary,
            configured_provider_id=provider_id,
            configured_enabled=bool(approved and enabled),
            launchable=approved is not None,
            status_message=status_message,
        ))
    return out


async def fetch_local_cli_models(
    preset_id: str, *, force_refresh: bool = False, timeout_seconds: float = 15.0
) -> list[ProviderModelEntry]:
    _require_launch_path(preset_id)
    return list(LOCAL_CLI_BY_PRESET[preset_id].default_models)


def _isolated_env(workdir: str) -> dict[str, str]:
    allowed = {"systemroot", "windir", "comspec", "path", "pathext", "lang", "lc_all"}
    env = {key: value for key, value in os.environ.items() if key.lower() in allowed}
    env.update({
        "HOME": workdir,
        "USERPROFILE": workdir,
        "TMPDIR": workdir,
        "TEMP": workdir,
        "TMP": workdir,
        "APPDATA": workdir,
        "LOCALAPPDATA": workdir,
        "CLAUDE_CONFIG_DIR": workdir,
        "CLAUDE_CODE_OAUTH_TOKEN": os.environ["EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN"],
    })
    return env


async def _reap_process(proc: asyncio.subprocess.Process) -> None:
    if sys.platform == "win32" and proc.returncode is None:
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        try:
            kill = await asyncio.create_subprocess_exec(
                str(Path(system_root) / "System32" / "taskkill.exe"),
                "/PID", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                await asyncio.wait_for(kill.wait(), 3)
            except TimeoutError:
                kill.kill()
                await kill.wait()
        except OSError:
            pass
    elif sys.platform != "win32":
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            proc.kill()
    # Resume draining paused readers so Windows can release the pipes and working directory.
    async def discard(stream: asyncio.StreamReader | None) -> None:
        while stream is not None and await stream.read(32768):
            pass

    with suppress(TimeoutError):
        await asyncio.wait_for(asyncio.gather(discard(proc.stdout), discard(proc.stderr), proc.wait()), 5)


async def run_local_cli_completion(
    cfg: ProviderRuntimeConfig,
    *,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]] = (),
    json_schema: Mapping[str, Any] | None = None,
    visual_attachments: Sequence[ProviderVisualAttachment] = (),
    timeout_seconds: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    on_text_delta: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the explicitly configured, text-only Claude CLI profile."""
    path = _require_launch_path(cfg.preset_id)
    if visual_attachments:
        raise WorkspaceError(422, "visual_review_unavailable", "本机 CLI 当前仅支持文本。")
    if DEFAULT_LOCAL_CLI_RUNNER is not None:
        return await DEFAULT_LOCAL_CLI_RUNNER(
            cfg=cfg, model=model, instructions=instructions, user_prompt=user_prompt,
            history_messages=history_messages, json_schema=json_schema,
            visual_attachments=visual_attachments, timeout_seconds=timeout_seconds,
            on_text_delta=on_text_delta,
        )
    if model and model not in {entry.id for entry in LOCAL_CLI_BY_PRESET[cfg.preset_id].default_models}:
        raise WorkspaceError(422, "model_unavailable", "请选择本机 CLI 预设列表中的模型。")

    args = [
        str(path), "--bare", "--restricted", "--tools", "", "--disable-slash-commands",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--no-session-persistence", "--verbose", "--output-format", "stream-json",
        "--include-partial-messages", "--max-turns", "1",
    ]
    if model:
        args.extend(["--model", model])
    schema = json.dumps(json_schema, ensure_ascii=False, separators=(",", ":")) if json_schema else ""
    # Keep all unbounded payloads off argv. Use structured output where its schema fits.
    if schema and len(schema.encode("utf-8")) <= 4096:
        args.extend(["--json-schema", schema])
    elif schema:
        instructions += "\n只输出符合以下完整定义的 JSON 对象：\n" + schema
    args.append("--print")
    sections = ["【系统指令】", instructions]
    if history_messages:
        sections.append("【近期对话历史】")
        sections.extend(
            ("用户：" if item.get("role") == "user" else "助手：") + str(item.get("content") or "")
            for item in history_messages
        )
    sections.extend(["【当前任务】", user_prompt])
    prompt = "\n\n".join(sections).encode("utf-8")

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="examnb-cli-") as workdir:
        flags = (
            {"creationflags": subprocess.CREATE_NO_WINDOW}
            if sys.platform == "win32" else {"start_new_session": True}
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *args, cwd=workdir, env=_isolated_env(workdir), limit=MAX_CLI_OUTPUT_BYTES,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, **flags,
            )
        except OSError:
            raise WorkspaceError(503, "provider_unavailable", "无法启动已配置的本机 Claude CLI。") from None
        assert proc.stdin and proc.stdout and proc.stderr

        async def send() -> None:
            try:
                proc.stdin.write(prompt)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                proc.stdin.close()

        async def read_stderr() -> str:
            chunks: list[bytes] = []
            size = 0
            while chunk := await proc.stderr.read(32768):
                size += len(chunk)
                if size > MAX_CLI_OUTPUT_BYTES:
                    raise WorkspaceError(502, "invalid_provider_answer", "本机 CLI 错误输出超出上限。")
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8", errors="replace").lower()

        async def read_stdout() -> dict[str, Any]:
            result: dict[str, Any] = {}
            size = 0
            try:
                while line := await proc.stdout.readline():
                    size += len(line)
                    if size > MAX_CLI_OUTPUT_BYTES:
                        raise ValueError("output budget exceeded")
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        continue
                    if event.get("type") == "result":
                        result = event
                    if event.get("type") == "stream_event" and on_text_delta is not None:
                        nested = event.get("event")
                        delta = nested.get("delta") if isinstance(nested, dict) else None
                        if isinstance(delta, dict) and delta.get("type") == "text_delta":
                            if isinstance(text := delta.get("text"), str):
                                on_text_delta(text)
            except (ValueError, UnicodeError):
                raise WorkspaceError(502, "invalid_provider_answer", "本机 CLI 的流格式无效或输出超出上限。") from None
            return result

        tasks = [asyncio.create_task(action()) for action in (send, read_stdout, read_stderr, proc.wait)]
        try:
            _, result, stderr, returncode = await asyncio.wait_for(asyncio.gather(*tasks), timeout_seconds)
        except BaseException as exc:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await _reap_process(proc)
            if isinstance(exc, TimeoutError):
                raise WorkspaceError(504, "turn_timeout", "本机 Claude CLI 响应超时。") from None
            raise

        if returncode or result.get("is_error") or result.get("subtype") not in ("success", None):
            if "auth" in stderr or "login" in stderr:
                raise WorkspaceError(401, "provider_authorization_required", "请检查本机 Claude CLI 的独立 OAuth 凭据。")
            raise WorkspaceError(503, "provider_unavailable", "本机 Claude CLI 未完成请求。")
        output = result.get("structured_output")
        if isinstance(output, dict):
            text = json.dumps(output, ensure_ascii=False)
        else:
            text = result.get("result")
        if not isinstance(text, str) or not text.strip():
            raise WorkspaceError(502, "invalid_provider_answer", "本机 Claude CLI 未返回有效回答。")
        usage = result.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return {
            "output_text": text,
            "model": model,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }
