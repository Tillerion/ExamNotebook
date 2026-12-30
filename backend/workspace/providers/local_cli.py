"""Local Coding CLI inventory and isolated text-only adapters (agy_cli & claude_cli)."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..common import WorkspaceError
from ..knowledge.contracts import ProviderVisualAttachment
from .public_network import check_model_dispatch, public_egress_enabled
from .registry import ProviderModelEntry, ProviderRuntimeConfig, infer_model_vendor

DEFAULT_CLI_TIMEOUT_SECONDS = 120.0
MAX_CLI_OUTPUT_BYTES = 2 * 1024 * 1024
_USAGE_CACHE_TTL_SECONDS = 60.0
_USAGE_REFRESH_COOLDOWN_SECONDS = 4.0
AGY_MAX_CONCURRENT_PROCESSES = 2
AGY_CONCURRENCY_WAIT_TIMEOUT_SECONDS = 15.0


class _SlotWaiter:
    __slots__ = ("loop", "fut", "granted", "abandoned")

    def __init__(self, loop: asyncio.AbstractEventLoop, fut: asyncio.Future[None]) -> None:
        self.loop = loop
        self.fut = fut
        self.granted = False
        self.abandoned = False


class _UsageInFlight:
    __slots__ = ("cache_key", "event", "summary", "error")

    def __init__(self, cache_key: str) -> None:
        self.cache_key = cache_key
        self.event = threading.Event()
        self.summary: LocalCliUsageSummary | None = None
        self.error: BaseException | None = None


_agy_slot_lock = threading.Lock()
_agy_in_flight = 0
_agy_waiters: deque[_SlotWaiter] = deque()

_usage_lock = threading.Lock()
_usage_in_flight: _UsageInFlight | None = None

# Optional test hook replacing real subprocess execution with an async mock callable.
DEFAULT_LOCAL_CLI_RUNNER: Callable[..., Awaitable[dict[str, Any]]] | None = None

# Optional test hook replacing binary path detection: (binary_name) -> str | None
DEFAULT_CLI_WHICH: Callable[[str], str | None] | None = None

# Optional test hook replacing read-only agy usage lookup: (binary_path) -> LocalCliUsageSummary | None
DEFAULT_AGY_USAGE_FETCHER: Callable[[Path], LocalCliUsageSummary | None] | None = None

_SAFE_MODEL_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$")
_AGY_EFFORT_ORDER: tuple[str, ...] = ("none", "low", "medium", "high", "xhigh", "max")
_AGY_EFFORT_RANK: dict[str, int] = {effort: idx for idx, effort in enumerate(_AGY_EFFORT_ORDER)}
_AGY_EFFORT_SUFFIX_RE = re.compile(r"-(?:none|low|medium|high|xhigh|max)$", re.IGNORECASE)
_AGY_EFFORT_SPLIT_RE = re.compile(r"^(?P<base>.+)-(?P<effort>none|low|medium|high|xhigh|max)$", re.IGNORECASE)
_AGY_LABEL_EFFORT_SUFFIX_RE = re.compile(
    r"\s*[\(（]\s*(?:none|low|medium|high|xhigh|max)\s*[\)）]\s*$",
    re.IGNORECASE,
)
_AGY_ALLOWED_EFFORT_INPUTS: frozenset[str] = frozenset({
    "auto",
    "default",
    "off",
    "on",
    "minimal",
    *_AGY_EFFORT_ORDER,
})

_AGY_OS_ENV_ALLOWLIST: frozenset[str] = frozenset({
    "systemroot",
    "windir",
    "comspec",
    "path",
    "pathext",
    "userprofile",
    "localappdata",
    "appdata",
    "homedrive",
    "homepath",
    "home",
    "lang",
    "lc_all",
})

_AGY_STRICT_SETTINGS: dict[str, Any] = {
    "agentMode": "",
    "toolPermission": "strict",
    "allowNonWorkspaceAccess": False,
    "enableTerminalSandbox": True,
    "disableSlashCommands": True,
    "permissions": {
        "allow": [],
        "ask": [],
        "deny": [
            "command(*)",
            "read_file(*)",
            "write_file(*)",
            "read_url(*)",
            "execute_url(*)",
            "mcp(*)",
        ],
    },
}

_AGY_NO_TOOL_GUARDRAIL = (
    "【安全约束】当前为 ExamNotebook 单机纯文本问答与结构化输出通道。"
    "严禁调用任何工具、终端命令、文件读写、浏览器、联网搜索或子代理，"
    "请仅基于以下提供的上下文直接输出纯文本或符合要求的 JSON。"
)

_AUTH_ERROR_KEYWORDS = (
    "auth",
    "login",
    "unauthenticated",
    "unauthorized",
    "not logged in",
    "sign in",
    "credential",
    "agy login",
)

_usage_cache: dict[str, tuple[float, LocalCliUsageSummary | None]] = {}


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
    preset_id: str = "",
    reasoning: bool = False,
    efforts: Sequence[str] | None = None,
    default_effort: str | None = None,
    ctx: int | None = 200_000,
) -> ProviderModelEntry:
    effort_list = [str(e).strip().lower() for e in (efforts or ()) if str(e).strip()]
    has_reasoning = reasoning or any(e != "none" for e in effort_list)
    slots: list[Any] = ["chat"]
    if has_reasoning:
        slots.append("reasoning")
    return ProviderModelEntry(
        id=mid,
        display_name=label,
        vendor=infer_model_vendor(mid, preset_id),
        input_modalities=["text"],
        output_modalities=["text"],
        supports_vision=False,
        supports_reasoning=has_reasoning,
        supports_tools=False,
        reasoning_efforts=effort_list,
        default_reasoning_effort=default_effort if default_effort in effort_list else None,
        supports_structured_outputs=True,
        context_window=ctx,
        slots=slots,
    )


LOCAL_CLI_SPECS: tuple[LocalCliSpec, ...] = (
    LocalCliSpec(
        preset_id="agy_cli",
        name="Antigravity CLI (agy)",
        binary_names=("agy",),
        description=(
            "仅限电脑单机纯文本对话与 Forge 编排，已强制隔离目录并拦截本地工具调用；"
            "看图或手机个人联网请使用 Google Gemini API 等 API 服务商。"
        ),
        primary=True,
        default_models=(
            _cm(
                "gemini-4-neon",
                "Gemini 4 Neon",
                preset_id="agy_cli",
                reasoning=True,
                efforts=("low", "medium", "high", "xhigh"),
                default_effort="medium",
                ctx=1_000_000,
            ),
            _cm(
                "gemini-helium",
                "Gemini Helium",
                preset_id="agy_cli",
                reasoning=True,
                efforts=("low", "medium", "high", "xhigh"),
                default_effort="medium",
                ctx=1_000_000,
            ),
            _cm(
                "gemini-4-hydrogen",
                "Gemini 4 Hydrogen",
                preset_id="agy_cli",
                reasoning=True,
                efforts=("low", "medium", "high", "xhigh"),
                default_effort="medium",
                ctx=1_000_000,
            ),
            _cm(
                "gemini-4-carbon",
                "Gemini 4 Carbon",
                preset_id="agy_cli",
                reasoning=True,
                efforts=("low", "medium", "high"),
                default_effort="medium",
                ctx=1_000_000,
            ),
            _cm(
                "claude-opus-5-5",
                "Claude Opus 5.5",
                preset_id="agy_cli",
                reasoning=True,
                efforts=("low", "medium", "high"),
                default_effort="medium",
                ctx=200_000,
            ),
            _cm(
                "claude-sonnet-5-5",
                "Claude Sonnet 5.5",
                preset_id="agy_cli",
                reasoning=True,
                efforts=("low", "medium", "high"),
                default_effort="medium",
                ctx=200_000,
            ),
            _cm(
                "gemini-pro-orchestrator-neon",
                "Orchestrator (Neon)",
                preset_id="agy_cli",
                reasoning=False,
                efforts=(),
                default_effort=None,
                ctx=1_000_000,
            ),
            _cm(
                "gemini-pro-orchestrator",
                "Orchestrator (Carbon)",
                preset_id="agy_cli",
                reasoning=False,
                efforts=(),
                default_effort=None,
                ctx=1_000_000,
            ),
        ),
    ),
    LocalCliSpec(
        preset_id="claude_cli",
        name="Claude Code (本机订阅)",
        binary_names=("claude",),
        description=(
            "仅限电脑单机纯文本对话，需配置受信二进制与独立 OAuth（--tools \"\" 无工具隔离模式）。"
        ),
        primary=True,
        default_models=(
            _cm("sonnet", "Claude Sonnet (默认最新)", preset_id="claude_cli", reasoning=True, ctx=200_000),
            _cm("opus", "Claude Opus (旗舰推理)", preset_id="claude_cli", reasoning=True, ctx=200_000),
            _cm("haiku", "Claude Haiku (快速轻量)", preset_id="claude_cli", reasoning=False, ctx=200_000),
        ),
    ),
)

LOCAL_CLI_BY_PRESET: dict[str, LocalCliSpec] = {spec.preset_id: spec for spec in LOCAL_CLI_SPECS}


class LocalCliUsageBucket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group: str
    window: str
    remaining_percent: int
    reset_time: str | None = None


class LocalCliUsageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary_text: str = ""
    buckets: list[LocalCliUsageBucket] = Field(default_factory=list)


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
    usage_summary: LocalCliUsageSummary | None = None


def _is_unc_path(raw: str) -> bool:
    return raw.strip().replace("/", "\\").startswith("\\\\")


def is_agy_personal_sharing_allowed() -> bool:
    """True ONLY when running in personal cloud mode AND host owner explicitly enabled agy_cli sharing."""
    from ...cloud import policy

    return policy.is_personal_agy_cli_allowed()


def _preset_cloud_blocked(preset_id: str) -> bool:
    from ...cloud import policy

    if policy.CLOUD:
        return not (preset_id == "agy_cli" and is_agy_personal_sharing_allowed())
    return bool(public_egress_enabled())


def _cloud_blocked() -> bool:
    from ...cloud import policy

    return bool(policy.CLOUD or public_egress_enabled())


def _wake_slot_waiter(waiter: _SlotWaiter) -> None:
    if not waiter.fut.done():
        waiter.fut.set_result(None)


def _release_agy_slot() -> None:
    """Release one process-wide agy slot, handing off directly to the next live waiter across any thread/loop."""
    global _agy_in_flight
    with _agy_slot_lock:
        cap = max(1, int(AGY_MAX_CONCURRENT_PROCESSES))
        if _agy_in_flight > cap:
            _agy_in_flight -= 1
            return
        while _agy_waiters:
            waiter = _agy_waiters.popleft()
            if waiter.abandoned or waiter.fut.done() or waiter.loop.is_closed():
                continue
            try:
                waiter.loop.call_soon_threadsafe(_wake_slot_waiter, waiter)
            except RuntimeError:
                continue
            waiter.granted = True
            return
        _agy_in_flight = max(0, _agy_in_flight - 1)


@asynccontextmanager
async def _acquire_agy_slot(wait_timeout: float | None = None):
    """Bound concurrent agy subprocesses process-wide across all threads and event loops."""
    global _agy_in_flight
    loop = asyncio.get_running_loop()
    cap = max(1, int(AGY_MAX_CONCURRENT_PROCESSES))
    timeout = (
        AGY_CONCURRENCY_WAIT_TIMEOUT_SECONDS
        if wait_timeout is None
        else max(0.0, float(wait_timeout))
    )
    waiter: _SlotWaiter | None = None
    with _agy_slot_lock:
        if _agy_in_flight < cap:
            _agy_in_flight += 1
        else:
            waiter = _SlotWaiter(loop, loop.create_future())
            _agy_waiters.append(waiter)

    if waiter is not None:
        try:
            await asyncio.wait_for(waiter.fut, timeout=timeout)
        except BaseException as exc:
            need_release = False
            with _agy_slot_lock:
                if waiter.granted:
                    need_release = True
                    waiter.granted = False
                else:
                    waiter.abandoned = True
                    with suppress(ValueError):
                        _agy_waiters.remove(waiter)
            if need_release:
                _release_agy_slot()
            if isinstance(exc, TimeoutError):
                raise WorkspaceError(
                    429,
                    "local_cli_busy",
                    "本机 Antigravity CLI 当前繁忙，请稍候再试。",
                ) from None
            raise

    try:
        yield
    finally:
        _release_agy_slot()


def _validate_local_executable(raw: str) -> Path | None:
    """Validate that raw points to an existing, non-UNC, local executable file."""
    cleaned = (raw or "").strip()
    if not cleaned or _is_unc_path(cleaned):
        return None
    path = Path(cleaned)
    if not path.is_absolute() or not path.is_file():
        return None
    if sys.platform == "win32" and path.suffix.lower() != ".exe":
        return None
    if not os.access(path, os.X_OK):
        return None
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if _is_unc_path(str(resolved)):
        return None
    if sys.platform == "win32" and resolved.suffix.lower() != ".exe":
        return None
    return resolved


def local_cli_launch_path(preset_id: str) -> Path | None:
    """Resolve an approved local native CLI binary. Disabled in cloud/public-egress modes unless personal agy_cli opt-in."""
    if _preset_cloud_blocked(preset_id):
        return None

    if preset_id == "agy_cli":
        explicit = os.environ.get("EXAMNOTEBOOK_AGY_CLI_PATH", "").strip()
        if explicit:
            # Fail closed when an explicit override is invalid (e.g. UNC or relative path).
            return _validate_local_executable(explicit)
        if DEFAULT_CLI_WHICH is not None:
            found = DEFAULT_CLI_WHICH("agy")
            return _validate_local_executable(found) if found else None
        if sys.platform == "win32":
            local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
            if local_app_data and not _is_unc_path(local_app_data):
                candidate = Path(local_app_data) / "agy" / "bin" / "agy.exe"
                validated = _validate_local_executable(str(candidate))
                if validated is not None:
                    return validated
        found = shutil.which("agy")
        return _validate_local_executable(found) if found else None

    if preset_id == "claude_cli":
        if not os.environ.get("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", "").strip():
            return None
        raw = os.environ.get("EXAMNOTEBOOK_CLAUDE_CLI_PATH", "").strip()
        return _validate_local_executable(raw) if raw else None

    return None


def _require_launch_path(preset_id: str) -> Path:
    from ...cloud import policy

    if policy.CLOUD:
        if preset_id == "agy_cli" and is_agy_personal_sharing_allowed():
            policy.enabled()
        else:
            policy.forbidden()
    path = local_cli_launch_path(preset_id)
    if path is None:
        if preset_id == "agy_cli" and (not public_egress_enabled() or is_agy_personal_sharing_allowed()):
            raise WorkspaceError(
                503,
                "provider_unavailable",
                "未检测到可用的本机 Antigravity CLI (agy)，请先安装 agy 并运行 agy login 登录后重试。",
            )
        raise WorkspaceError(503, "provider_unavailable", "此本机 CLI 执行配置待验证。请使用已接入的模型通道。")
    return path


def _agy_isolated_env(temp_dir: str) -> dict[str, str]:
    """Build minimal OS env whitelist for agy_cli: keep login paths, strip all keys & host vars."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key.lower() in _AGY_OS_ENV_ALLOWLIST
    }
    env["TEMP"] = temp_dir
    env["TMP"] = temp_dir
    env["TMPDIR"] = temp_dir
    return env


def _isolated_env(workdir: str) -> dict[str, str]:
    """Strict isolated env for claude_cli using explicit OAuth token."""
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


def _shorten_usage_group(name: str) -> str:
    lower = name.strip().lower()
    if "gemini" in lower:
        return "Gemini"
    if "claude" in lower or "gpt" in lower:
        return "Claude/GPT"
    return name.strip()[:24] or "Quota"


def parse_agy_usage_output(raw_text: str) -> LocalCliUsageSummary | None:
    """Parse sanitized remaining quota percentages and reset times from `agy usage --json`."""
    if not raw_text or not raw_text.strip():
        return None
    try:
        payload = json.loads(raw_text)
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        return None
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return None

    buckets: list[LocalCliUsageBucket] = []
    group_parts: list[str] = []
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        grp_label = _shorten_usage_group(str(grp.get("name") or ""))
        raw_buckets = grp.get("buckets")
        if not isinstance(raw_buckets, list):
            continue
        per_group_texts: list[str] = []
        for item in raw_buckets:
            if not isinstance(item, dict):
                continue
            frac = item.get("remaining_fraction")
            if not isinstance(frac, (int, float)):
                continue
            pct = max(0, min(100, round(float(frac) * 100)))
            window = str(item.get("window") or item.get("id") or "").strip()[:24]
            if not window:
                continue
            reset_raw = item.get("reset_time")
            reset_time = str(reset_raw).strip()[:40] if isinstance(reset_raw, str) and reset_raw.strip() else None
            buckets.append(
                LocalCliUsageBucket(
                    group=grp_label,
                    window=window,
                    remaining_percent=pct,
                    reset_time=reset_time,
                )
            )
            if window == "5h":
                per_group_texts.append(f"5h 剩 {pct}%")
            elif window == "weekly":
                per_group_texts.append(f"周剩 {pct}%")
            else:
                per_group_texts.append(f"{window} 剩 {pct}%")
        if per_group_texts:
            # Prefer showing 5h before weekly for quick scanning.
            per_group_texts.sort(key=lambda s: 0 if s.startswith("5h") else 1)
            group_parts.append(f"{grp_label} {' · '.join(per_group_texts)}")

    if not buckets:
        return None
    return LocalCliUsageSummary(
        summary_text="｜".join(group_parts),
        buckets=buckets,
    )


def fetch_agy_usage(
    path: Path,
    *,
    timeout_seconds: float = 4.0,
) -> LocalCliUsageSummary | None:
    """Best-effort read-only `agy usage --json` query; raises 403 in disallowed cloud modes."""
    from ...cloud import policy

    if policy.CLOUD:
        if not is_agy_personal_sharing_allowed():
            policy.forbidden()
        policy.enabled()
    elif public_egress_enabled():
        return None
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        with tempfile.TemporaryDirectory(prefix="examnb-agy-usage-") as root_dir:
            empty_cwd = Path(root_dir) / "cwd"
            tmp_dir = Path(root_dir) / "tmp"
            empty_cwd.mkdir()
            tmp_dir.mkdir()
            proc = subprocess.run(
                [str(path), "usage", "--json"],
                cwd=str(empty_cwd),
                env=_agy_isolated_env(str(tmp_dir)),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                creationflags=flags,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_agy_usage_output(proc.stdout)


def _get_cached_agy_usage(path: Path, *, force_refresh: bool = False) -> LocalCliUsageSummary | None:
    global _usage_in_flight
    from ...cloud import policy

    if policy.CLOUD:
        if not is_agy_personal_sharing_allowed():
            policy.forbidden()
        policy.enabled()

    fetcher = DEFAULT_AGY_USAGE_FETCHER
    # Avoid spawning the real host agy binary during isolated automated test suites.
    if (
        fetcher is None
        and os.environ.get("EXAMNOTEBOOK_TEST_MODE") == "1"
        and not os.environ.get("EXAMNOTEBOOK_AGY_CLI_PATH", "").strip()
    ):
        return None

    cache_key = f"hook:{id(fetcher)}:{path}" if fetcher is not None else str(path)
    while True:
        waiter: _UsageInFlight | None = None
        leader: _UsageInFlight | None = None
        with _usage_lock:
            now = time.monotonic()
            cached = _usage_cache.get(cache_key)
            if cached is not None:
                age = now - cached[0]
                ttl = _USAGE_REFRESH_COOLDOWN_SECONDS if force_refresh else _USAGE_CACHE_TTL_SECONDS
                if age < ttl:
                    return cached[1]
            if _usage_in_flight is not None:
                waiter = _usage_in_flight
            else:
                leader = _UsageInFlight(cache_key)
                _usage_in_flight = leader

        if waiter is not None:
            waiter.event.wait()
            if waiter.cache_key == cache_key:
                if waiter.error is not None:
                    if isinstance(waiter.error, WorkspaceError):
                        raise waiter.error
                    return None
                return waiter.summary
            continue

        assert leader is not None
        try:
            summary = fetcher(path) if fetcher is not None else fetch_agy_usage(path)
        except BaseException as exc:
            with _usage_lock:
                leader.error = exc
                _usage_in_flight = None
                leader.event.set()
            if isinstance(exc, WorkspaceError):
                raise
            return None
        else:
            finished_at = time.monotonic()
            with _usage_lock:
                _usage_cache[cache_key] = (finished_at, summary)
                leader.summary = summary
                _usage_in_flight = None
                leader.event.set()
            return summary


def detect_local_clis(
    configured_by_preset: Mapping[str, tuple[str, bool]] | None = None,
) -> list[LocalCliStatus]:
    """Return only genuinely usable local CLI entries (desensitized agy_cli only in personal opt-in mode)."""
    from ...cloud import policy

    configured = configured_by_preset or {}
    if policy.CLOUD:
        if not is_agy_personal_sharing_allowed():
            return []
        agy_spec = LOCAL_CLI_BY_PRESET["agy_cli"]
        agy_pid, agy_enabled = configured.get("agy_cli", (None, False))
        agy_path = local_cli_launch_path("agy_cli")
        if not agy_enabled or agy_path is None:
            return []
        agy_usage = _get_cached_agy_usage(agy_path)
        return [
            LocalCliStatus(
                preset_id=agy_spec.preset_id,
                name=agy_spec.name,
                binary=agy_spec.binary_names[0],
                detected=True,
                binary_path="",
                description=(
                    "已由电脑主人开启个人联网共享：支持纯文本对话、Forge 编排与只读余额查询"
                    "（已保留四重防工具沙箱与宿主机并发保护）。"
                ),
                primary=agy_spec.primary,
                configured_provider_id=agy_pid,
                configured_enabled=True,
                launchable=True,
                status_message="已开启个人联网只读共享",
                model_source="live",
                usage_summary=agy_usage,
            )
        ]

    if public_egress_enabled():
        return []
    out: list[LocalCliStatus] = []

    # 1. Always expose Antigravity CLI (agy) in local desktop mode.
    agy_spec = LOCAL_CLI_BY_PRESET["agy_cli"]
    agy_path = local_cli_launch_path("agy_cli")
    agy_pid, agy_enabled = configured.get("agy_cli", (None, False))
    agy_usage = _get_cached_agy_usage(agy_path) if agy_path is not None else None
    if agy_path is not None:
        agy_status = "已检测到本机 agy，可一键接入并同步模型目录（首次使用请先运行 agy login 登录）。"
    else:
        agy_status = "未检测到本机 agy，请先安装 Antigravity CLI 并运行 agy login 登录后接入。"
    out.append(LocalCliStatus(
        preset_id=agy_spec.preset_id,
        name=agy_spec.name,
        binary=agy_spec.binary_names[0],
        detected=agy_path is not None,
        binary_path=str(agy_path) if agy_path is not None else "",
        description=agy_spec.description,
        primary=agy_spec.primary,
        configured_provider_id=agy_pid,
        configured_enabled=bool(agy_path is not None and agy_enabled),
        launchable=agy_path is not None,
        status_message=agy_status,
        model_source="live" if agy_path is not None else "preset",
        usage_summary=agy_usage,
    ))

    # 2. Only expose Claude Code when explicitly unlocked via env vars or already enabled in DB.
    claude_spec = LOCAL_CLI_BY_PRESET["claude_cli"]
    claude_path = local_cli_launch_path("claude_cli")
    claude_pid, claude_enabled = configured.get("claude_cli", (None, False))
    if claude_path is not None or claude_enabled:
        if claude_path is not None:
            claude_status = "独立 OAuth 已配置，模型来自预设，登录状态以首次请求为准。"
        else:
            claude_status = "需配置受信二进制与独立 OAuth，详见 README。"
        out.append(LocalCliStatus(
            preset_id=claude_spec.preset_id,
            name=claude_spec.name,
            binary=claude_spec.binary_names[0],
            detected=claude_path is not None,
            binary_path=str(claude_path) if claude_path is not None else "",
            description=claude_spec.description,
            primary=claude_spec.primary,
            configured_provider_id=claude_pid,
            configured_enabled=bool(claude_path is not None and claude_enabled),
            launchable=claude_path is not None,
            status_message=claude_status,
            model_source="preset",
        ))

    return out


def _pick_agy_default_effort(
    efforts: Sequence[str], preferred: str | None = None
) -> str | None:
    if not efforts:
        return None
    if preferred and preferred in efforts:
        return preferred
    for candidate in ("medium", "high", "low"):
        if candidate in efforts:
            return candidate
    return efforts[0]


def _clean_agy_display_name(display_name: str, raw_id: str, base_id: str) -> str:
    cleaned = _AGY_LABEL_EFFORT_SUFFIX_RE.sub("", (display_name or "").strip()).strip()
    if not cleaned or cleaned.lower() == raw_id.lower():
        return base_id
    return cleaned


def fold_agy_cli_models(entries: Sequence[ProviderModelEntry]) -> list[ProviderModelEntry]:
    """Fold effort-suffixed `agy` model entries into clean base models (idempotent for already-folded lists)."""
    if not entries:
        return []

    has_suffixed_entries = any(_AGY_EFFORT_SPLIT_RE.match(e.id.strip()) for e in entries if e.id)

    order: list[str] = []
    buckets: dict[str, dict[str, Any]] = {}

    for entry in entries:
        raw_id = (entry.id or "").strip()
        if not raw_id or not _SAFE_MODEL_SLUG_RE.fullmatch(raw_id):
            continue
        match = _AGY_EFFORT_SPLIT_RE.match(raw_id)
        if match:
            base_id = match.group("base")
            if not _SAFE_MODEL_SLUG_RE.fullmatch(base_id):
                continue
            effort = match.group("effort").lower()
            discovered_efforts = [effort]
            display_name = _clean_agy_display_name(entry.display_name, raw_id, base_id)
            preferred_default = None
        else:
            base_id = raw_id
            # If the batch came from legacy/raw 23-line suffixed output, standalone models without
            # effort suffix (e.g. orchestrators) must stay effort-free even if old enrichment wrote efforts.
            if has_suffixed_entries:
                discovered_efforts = []
                preferred_default = None
            else:
                discovered_efforts = [
                    str(e).strip().lower()
                    for e in (entry.reasoning_efforts or ())
                    if str(e).strip().lower() in _AGY_EFFORT_RANK
                ]
                preferred_default = (
                    entry.default_reasoning_effort.strip().lower()
                    if isinstance(entry.default_reasoning_effort, str) and entry.default_reasoning_effort.strip()
                    else None
                )
            display_name = (entry.display_name or "").strip() or base_id

        bucket = buckets.get(base_id)
        if bucket is None:
            order.append(base_id)
            lower_base = base_id.lower()
            default_ctx = 200_000 if "claude" in lower_base else (1_000_000 if "gemini" in lower_base else 200_000)
            bucket = {
                "display_name": display_name,
                "efforts": set(discovered_efforts),
                "preferred_default": preferred_default,
                "enabled": bool(entry.enabled),
                "ctx": entry.context_window or default_ctx,
            }
            buckets[base_id] = bucket
        else:
            bucket["efforts"].update(discovered_efforts)
            bucket["enabled"] = bucket["enabled"] or bool(entry.enabled)
            if not bucket["preferred_default"] and preferred_default:
                bucket["preferred_default"] = preferred_default
            if bucket["display_name"] == base_id and display_name != base_id:
                bucket["display_name"] = display_name

    folded: list[ProviderModelEntry] = []
    for base_id in order:
        bucket = buckets[base_id]
        ordered_efforts = [e for e in _AGY_EFFORT_ORDER if e in bucket["efforts"]]
        default_effort = _pick_agy_default_effort(ordered_efforts, bucket["preferred_default"])
        has_reasoning = any(e != "none" for e in ordered_efforts)
        slots: list[Any] = ["chat", "reasoning"] if has_reasoning else ["chat"]
        folded.append(
            ProviderModelEntry(
                id=base_id,
                display_name=bucket["display_name"],
                enabled=bucket["enabled"],
                vendor=infer_model_vendor(base_id, "agy_cli"),
                input_modalities=["text"],
                output_modalities=["text"],
                supports_vision=False,
                supports_reasoning=has_reasoning,
                supports_tools=False,
                reasoning_efforts=ordered_efforts,
                default_reasoning_effort=default_effort,
                supports_structured_outputs=True,
                context_window=bucket["ctx"],
                slots=slots,
            )
        )
    return folded


def parse_agy_models_output(raw_text: str) -> list[ProviderModelEntry]:
    """Parse tab-separated `agy models` output and fold effort-suffixed variants into base models."""
    entries: list[ProviderModelEntry] = []
    seen: set[str] = set()
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching"):
            continue
        if "\t" in line:
            slug, label = line.split("\t", 1)
        else:
            parts = re.split(r"\s{2,}", line, maxsplit=1)
            if len(parts) != 2:
                continue
            slug, label = parts
        mid = slug.strip()
        display = label.strip() or mid
        if not _SAFE_MODEL_SLUG_RE.fullmatch(mid) or mid in seen:
            continue
        seen.add(mid)
        lower = mid.lower()
        ctx = 200_000 if "claude" in lower else (1_000_000 if "gemini" in lower else 200_000)
        entries.append(_cm(mid, display, preset_id="agy_cli", reasoning=False, ctx=ctx))
    return fold_agy_cli_models(entries)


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

    async def discard(stream: asyncio.StreamReader | None) -> None:
        while stream is not None and await stream.read(32768):
            pass

    with suppress(TimeoutError):
        await asyncio.wait_for(asyncio.gather(discard(proc.stdout), discard(proc.stderr), proc.wait()), 5)


def _looks_like_auth_error(text: str) -> bool:
    lower = (text or "").lower()
    return any(tok in lower for tok in _AUTH_ERROR_KEYWORDS)


async def detect_agy_models(
    *,
    timeout_seconds: float = 12.0,
) -> list[ProviderModelEntry]:
    """Read-only `agy models` discovery using minimal OS env whitelist and empty cwd."""
    path = _require_launch_path("agy_cli")
    flags = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if sys.platform == "win32" else {"start_new_session": True}
    )
    async with _acquire_agy_slot():
        with tempfile.TemporaryDirectory(prefix="examnb-agy-models-") as root_dir:
            empty_cwd = Path(root_dir) / "cwd"
            tmp_dir = Path(root_dir) / "tmp"
            empty_cwd.mkdir()
            tmp_dir.mkdir()
            try:
                proc = await asyncio.create_subprocess_exec(
                    str(path), "models",
                    cwd=str(empty_cwd),
                    env=_agy_isolated_env(str(tmp_dir)),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **flags,
                )
            except OSError:
                raise WorkspaceError(503, "provider_unavailable", "无法启动本机 Antigravity CLI (agy)。") from None

            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=min(timeout_seconds, 15.0),
                )
            except BaseException:
                await _reap_process(proc)
                if isinstance(sys.exc_info()[1], TimeoutError):
                    return list(LOCAL_CLI_BY_PRESET["agy_cli"].default_models)
                raise

    stdout_text = stdout_bytes.decode("utf-8", errors="replace")
    stderr_text = stderr_bytes.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        if _looks_like_auth_error(f"{stderr_text}\n{stdout_text}"):
            raise WorkspaceError(
                401,
                "provider_authorization_required",
                "请先在本机终端运行 `agy login` 完成 Google Antigravity 登录后再重试。",
            )
        return list(LOCAL_CLI_BY_PRESET["agy_cli"].default_models)

    parsed = parse_agy_models_output(stdout_text)
    if parsed:
        return parsed
    return list(LOCAL_CLI_BY_PRESET["agy_cli"].default_models)


async def fetch_local_cli_models(
    preset_id: str, *, force_refresh: bool = False, timeout_seconds: float = 15.0
) -> list[ProviderModelEntry]:
    _require_launch_path(preset_id)
    if preset_id == "agy_cli":
        return await detect_agy_models(timeout_seconds=timeout_seconds)
    return list(LOCAL_CLI_BY_PRESET[preset_id].default_models)


def _resolve_agy_cli_model_slug(
    requested_model: str,
    reasoning_effort: str | None = None,
    known_models: Sequence[ProviderModelEntry] | None = None,
) -> str:
    """Resolve a folded base model + reasoning effort (or legacy suffixed slug) to the exact `agy --model` slug."""
    raw_model = (requested_model or "").strip()
    if raw_model and not _SAFE_MODEL_SLUG_RE.fullmatch(raw_model):
        raise WorkspaceError(422, "model_unavailable", "本机 Antigravity CLI 模型标识格式无效。")

    raw_effort = (reasoning_effort or "").strip().lower()
    if raw_effort and raw_effort not in _AGY_ALLOWED_EFFORT_INPUTS:
        raise WorkspaceError(422, "model_unavailable", "本机 Antigravity CLI 推理强度档位无效。")

    if not raw_model:
        return ""

    # Legacy sessions / slot bindings that already include an explicit effort suffix pass through untouched.
    if _AGY_EFFORT_SPLIT_RE.match(raw_model):
        resolved = raw_model
    else:
        folded_known = fold_agy_cli_models(known_models) if known_models else []
        matched = next((m for m in folded_known if m.id == raw_model), None)
        if matched is None:
            matched = next(
                (m for m in LOCAL_CLI_BY_PRESET["agy_cli"].default_models if m.id == raw_model),
                None,
            )

        mapped_effort: str | None
        if raw_effort in ("", "auto", "default"):
            mapped_effort = None
        elif raw_effort == "off":
            mapped_effort = "none"
        elif raw_effort == "on":
            mapped_effort = "high"
        elif raw_effort == "minimal":
            mapped_effort = "low"
        else:
            mapped_effort = raw_effort

        if matched is not None:
            supported = [e for e in _AGY_EFFORT_ORDER if e in (matched.reasoning_efforts or ())]
            if not supported:
                # Standalone non-effort models (e.g. gemini-pro-orchestrator-neon) pass through as-is.
                resolved = raw_model
            else:
                if mapped_effort is None:
                    effective = _pick_agy_default_effort(supported, matched.default_reasoning_effort)
                elif mapped_effort in supported:
                    effective = mapped_effort
                else:
                    target_rank = _AGY_EFFORT_RANK[mapped_effort]
                    lower_or_equal = [e for e in supported if _AGY_EFFORT_RANK[e] <= target_rank]
                    effective = lower_or_equal[-1] if lower_or_equal else supported[0]
                resolved = f"{raw_model}-{effective}" if effective else raw_model
        else:
            resolved = f"{raw_model}-{mapped_effort}" if mapped_effort else raw_model

    if not _SAFE_MODEL_SLUG_RE.fullmatch(resolved):
        raise WorkspaceError(422, "model_unavailable", "本机 Antigravity CLI 模型标识格式无效。")
    return resolved


_AGY_TOOL_EVENT_TOKENS: frozenset[str] = frozenset({
    "tool",
    "tool_call",
    "tool_use",
    "tool_result",
    "step_type_tool",
})


def _has_agy_tool_or_subagent(payload: Any, *, _depth: int = 0) -> bool:
    """Bounded recursive scan for any tool execution or subagent activity (case-insensitive)."""
    if _depth > 4:
        return False
    if isinstance(payload, Mapping):
        if payload.get("subagent_info") is not None:
            return True
        for key in ("step_type", "event", "type"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip().lower() in _AGY_TOOL_EVENT_TOKENS:
                return True
        for val in payload.values():
            if isinstance(val, (Mapping, list, tuple)) and _has_agy_tool_or_subagent(val, _depth=_depth + 1):
                return True
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            if isinstance(item, (Mapping, list, tuple)) and _has_agy_tool_or_subagent(item, _depth=_depth + 1):
                return True
    return False


def _is_agy_result_event(event: Mapping[str, Any]) -> bool:
    ev_kind = event.get("event") or event.get("type")
    if ev_kind == "result":
        return True
    return "status" in event and any(k in event for k in ("response", "structured_output", "error"))


async def _run_agy_cli_completion(
    path: Path,
    *,
    guard: Callable[[str, Any], None] | None = None,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]] = (),
    json_schema: Mapping[str, Any] | None = None,
    reasoning_effort: str | None = None,
    known_models: Sequence[ProviderModelEntry] | None = None,
    timeout_seconds: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    on_text_delta: Callable[[str], None] | None = None,
    on_thinking_delta: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run Antigravity CLI (agy) with four-layer isolation and real-time tool kill-switch."""
    resolved_model = _resolve_agy_cli_model_slug(
        model,
        reasoning_effort=reasoning_effort,
        known_models=known_models,
    )

    sections = ["【系统指令】", f"{_AGY_NO_TOOL_GUARDRAIL}\n\n{instructions}".strip()]
    if history_messages:
        sections.append("【近期对话历史】")
        sections.extend(
            ("用户：" if item.get("role") == "user" else "助手：") + str(item.get("content") or "")
            for item in history_messages
        )
    sections.extend(["【当前任务】", user_prompt])
    full_prompt = "\n\n".join(sections)
    ndjson_payload = (
        json.dumps({"event": "user", "message": {"content": full_prompt}}, ensure_ascii=False) + "\n"
    ).encode("utf-8")

    started = time.monotonic()
    if guard:
        guard(ndjson_payload.decode("utf-8"), json_schema)
    with tempfile.TemporaryDirectory(prefix="examnb-agy-") as root_dir:
        empty_cwd = Path(root_dir) / "cwd"
        tmp_dir = Path(root_dir) / "tmp"
        cfg_dir = Path(root_dir) / "cfg"
        empty_cwd.mkdir()
        tmp_dir.mkdir()
        cfg_dir.mkdir()

        settings_path = cfg_dir / "strict_settings.json"
        settings_path.write_text(
            json.dumps(_AGY_STRICT_SETTINGS, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        schema_path: Path | None = None
        if json_schema:
            schema_path = cfg_dir / "schema.json"
            schema_path.write_text(
                json.dumps(json_schema, ensure_ascii=False),
                encoding="utf-8",
            )

        args = [
            str(path),
            "--no-server",
            "--sandbox",
            "--disable-slash-commands",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--settings", str(settings_path),
            "--print-timeout", f"{max(5, int(timeout_seconds))}s",
        ]
        if resolved_model:
            args.extend(["--model", resolved_model])
        if schema_path is not None:
            args.extend(["--json-schema", str(schema_path)])

        flags = (
            {"creationflags": subprocess.CREATE_NO_WINDOW}
            if sys.platform == "win32" else {"start_new_session": True}
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(empty_cwd),
                env=_agy_isolated_env(str(tmp_dir)),
                limit=MAX_CLI_OUTPUT_BYTES,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **flags,
            )
        except OSError:
            raise WorkspaceError(503, "provider_unavailable", "无法启动本机 Antigravity CLI (agy)。") from None
        assert proc.stdin and proc.stdout and proc.stderr

        async def send() -> None:
            try:
                check_model_dispatch()
                proc.stdin.write(ndjson_payload)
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
            return b"".join(chunks).decode("utf-8", errors="replace")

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
                    # Layer 4: real-time hard kill-switch on any tool or subagent event.
                    # Kill non-blockingly here and let the outer exception handler cancel
                    # read_stderr before calling _reap_process (avoids concurrent stderr read race).
                    if _has_agy_tool_or_subagent(event):
                        with suppress(ProcessLookupError):
                            proc.kill()
                        raise WorkspaceError(
                            403,
                            "local_cli_tool_blocked",
                            "已拦截本机 CLI 工具调用请求，未执行任何本地操作，请重试或改用 API 模型。",
                        )
                    if _is_agy_result_event(event):
                        result = event
                    if on_thinking_delta is not None:
                        thinking = (
                            event.get("thinking_delta")
                            or event.get("thought_delta")
                            or event.get("reasoning_delta")
                        )
                        if isinstance(thinking, str) and thinking:
                            on_thinking_delta(thinking)
                    if on_text_delta is not None:
                        delta = event.get("text_delta")
                        if isinstance(delta, str) and delta:
                            on_text_delta(delta)
            except WorkspaceError:
                raise
            except (ValueError, UnicodeError):
                raise WorkspaceError(502, "invalid_provider_answer", "本机 CLI 的流格式无效或输出超出上限。") from None
            return result

        tasks = [asyncio.create_task(action()) for action in (send, read_stdout, read_stderr, proc.wait)]
        try:
            _, result, stderr_text, returncode = await asyncio.wait_for(asyncio.gather(*tasks), timeout_seconds)
        except BaseException as exc:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await _reap_process(proc)
            if isinstance(exc, TimeoutError):
                raise WorkspaceError(504, "turn_timeout", "本机 Antigravity CLI 响应超时。") from None
            raise

        status = str(result.get("status") or "").upper()
        if returncode != 0 or status != "SUCCESS":
            diag = "\n".join(
                part
                for part in (
                    stderr_text,
                    str(result.get("error") or ""),
                    str(result.get("message") or ""),
                    str(result.get("response") or ""),
                )
                if part
            )
            if _looks_like_auth_error(diag):
                raise WorkspaceError(
                    401,
                    "provider_authorization_required",
                    "请先在本机终端运行 `agy login` 完成 Google Antigravity 登录后再重试。",
                )
            raise WorkspaceError(
                503,
                "provider_unavailable",
                "本机 Antigravity CLI 未完成请求，请稍后重试或改用 API 模型。",
            )

        structured = result.get("structured_output")
        if json_schema and structured is not None:
            text = structured if isinstance(structured, str) else json.dumps(structured, ensure_ascii=False)
        else:
            raw_resp = result.get("response")
            if isinstance(raw_resp, str) and raw_resp.strip():
                text = raw_resp
            elif structured is not None:
                text = structured if isinstance(structured, str) else json.dumps(structured, ensure_ascii=False)
            else:
                text = ""

        if not isinstance(text, str) or not text.strip():
            raise WorkspaceError(502, "invalid_provider_answer", "本机 Antigravity CLI 未返回有效回答。")

        usage = result.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return {
            "output_text": text,
            "model": resolved_model or model,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }


async def _run_claude_cli_completion(
    path: Path,
    *,
    guard: Callable[[str, Any], None] | None = None,
    preset_id: str,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]] = (),
    json_schema: Mapping[str, Any] | None = None,
    timeout_seconds: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    on_text_delta: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the explicitly configured, text-only Claude CLI profile."""
    if model and model not in {entry.id for entry in LOCAL_CLI_BY_PRESET[preset_id].default_models}:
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
    if guard:
        guard(prompt.decode("utf-8"), schema if "--json-schema" in args else None)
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
                check_model_dispatch()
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


async def run_local_cli_completion(
    cfg: ProviderRuntimeConfig,
    *,
    execution_plan: Any = None,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]] = (),
    json_schema: Mapping[str, Any] | None = None,
    reasoning_effort: str | None = None,
    visual_attachments: Sequence[ProviderVisualAttachment] = (),
    timeout_seconds: float = DEFAULT_CLI_TIMEOUT_SECONDS,
    on_text_delta: Callable[[str], None] | None = None,
    on_thinking_delta: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run an approved, isolated, text-only local CLI adapter (agy_cli or claude_cli)."""
    from ..forge.quiz_budget import check_wire

    def guard(payload, schema):
        check_wire({"stdin": payload, "schema": schema}, execution_plan, cfg, model)

    from ...cloud import policy

    if policy.CLOUD and not getattr(cfg, "enabled", True):
        policy.forbidden()
    path = _require_launch_path(cfg.preset_id)
    if visual_attachments:
        raise WorkspaceError(
            422,
            "visual_review_unavailable",
            "本机 CLI 当前仅支持纯文本，请切换至支持看图的 API 视觉模型（如 Google Gemini API）。",
        )
    if DEFAULT_LOCAL_CLI_RUNNER is not None:
        guard(json.dumps([instructions, history_messages, user_prompt], ensure_ascii=False), json_schema)
        runner_kwargs: dict[str, Any] = {
            "cfg": cfg,
            "model": model,
            "instructions": instructions,
            "user_prompt": user_prompt,
            "history_messages": history_messages,
            "json_schema": json_schema,
            "visual_attachments": visual_attachments,
            "timeout_seconds": timeout_seconds,
            "on_text_delta": on_text_delta,
        }
        sig = inspect.signature(DEFAULT_LOCAL_CLI_RUNNER)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if has_varkw or "reasoning_effort" in sig.parameters:
            runner_kwargs["reasoning_effort"] = reasoning_effort
        if has_varkw or "on_thinking_delta" in sig.parameters:
            runner_kwargs["on_thinking_delta"] = on_thinking_delta
        if cfg.preset_id == "agy_cli":
            async with _acquire_agy_slot():
                check_model_dispatch()
                return await DEFAULT_LOCAL_CLI_RUNNER(**runner_kwargs)
        return await DEFAULT_LOCAL_CLI_RUNNER(**runner_kwargs)

    if cfg.preset_id == "agy_cli":
        async with _acquire_agy_slot():
            check_model_dispatch()
            return await _run_agy_cli_completion(
                path, guard=guard,
                model=model,
                instructions=instructions,
                user_prompt=user_prompt,
                history_messages=history_messages,
                json_schema=json_schema,
                reasoning_effort=reasoning_effort,
                known_models=getattr(cfg, "models", None),
                timeout_seconds=timeout_seconds,
                on_text_delta=on_text_delta,
                on_thinking_delta=on_thinking_delta,
            )
    if cfg.preset_id == "claude_cli":
        return await _run_claude_cli_completion(
            path, guard=guard,
            preset_id=cfg.preset_id,
            model=model,
            instructions=instructions,
            user_prompt=user_prompt,
            history_messages=history_messages,
            json_schema=json_schema,
            timeout_seconds=timeout_seconds,
            on_text_delta=on_text_delta,
        )
    raise WorkspaceError(503, "provider_unavailable", "此本机 CLI 执行配置待验证。请使用已接入的模型通道。")
