"""Unified AI-only LLM bridge & selectable model catalog for Forge (zero offline fallback)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import logging
from pathlib import Path
import random
import sqlite3
import tempfile
import time
from typing import Any, Callable, Iterator

from ... import subscription
from ..common import WorkspaceError
from ..db import WorkspaceStore, _default_config_root
from ..knowledge.contracts import ModelCatalogResponse
from ..knowledge.provider import (
    get_model_catalog_response,
    is_responses_available,
    is_workspace_responses_enabled,
)
from ..providers.adapters import (
    DEFAULT_MAX_HTTP_ATTEMPTS,
    _extract_json_payload,
    bind_http_attempt_budget,
    bind_recipient_check,
    run_hub_completion,
    strictify_json_schema,
)
from ..providers.registry import (
    PRESET_BY_ID,
    ProviderConfigResponse,
    ProviderModelEntry,
    ProviderRuntimeConfig,
    get_codex_slot_model,
    get_provider_runtime,
    has_slot_binding,
    has_text_chat_capability,
    infer_model_vendor,
    is_text_chat_capable,
    list_providers,
    resolve_slot_runtime,
)
from .execution_plan import (
    ExecutionPlan,
    ModelCapabilitySpec,
    TaskProfile,
    build_execution_plan,
    infer_task_profile_from_schema,
    resolve_model_capability,
)
from .models import ForgeCodexStatus, ForgeModelOption, ForgeModelsResponse, ForgeProviderKind

_LOGGER = logging.getLogger(__name__)
_CODEX_CATALOG_FETCH_TIMEOUT_SECONDS = 12.0
_CODEX_CATALOG_SNAPSHOT_MAX_BYTES = 256 * 1024
_CODEX_CATALOG_SNAPSHOT_TTL_SECONDS = 7 * 24 * 60 * 60

DEFAULT_TRANSIENT_MAX_RETRIES = 2
TRANSIENT_RETRY_BASE_DELAYS: tuple[float, ...] = (2.0, 5.0)
TRANSIENT_RETRY_JITTER_RATIO = 0.2
TRANSIENT_RETRY_MIN_REMAINING_SECONDS = 60.0
TRANSIENT_RETRY_MAX_ELAPSED_RATIO = 0.75

_ACTIVE_STAGE_CALLBACK: ContextVar[Callable[[str, str, int, str], None] | None] = ContextVar(
    "forge_active_stage_callback", default=None
)
_ACTIVE_EXECUTION_PLAN: ContextVar[ExecutionPlan | None] = ContextVar(
    "forge_active_execution_plan", default=None
)
_ACTIVE_MAX_TRANSIENT_RETRIES: ContextVar[int | None] = ContextVar(
    "forge_active_max_transient_retries", default=None
)


@contextmanager
def bind_forge_retry_limit(max_retries: int | None) -> Iterator[None]:
    """Bind a per-task transient retry ceiling without altering mockable signatures."""
    token = _ACTIVE_MAX_TRANSIENT_RETRIES.set(max_retries)
    try:
        yield
    finally:
        _ACTIVE_MAX_TRANSIENT_RETRIES.reset(token)


@contextmanager
def bind_forge_execution_plan(plan: ExecutionPlan | None) -> Iterator[None]:
    """Bind a precomputed ExecutionPlan to the current async task without altering mockable signatures."""
    token = _ACTIVE_EXECUTION_PLAN.set(plan)
    try:
        yield
    finally:
        _ACTIVE_EXECUTION_PLAN.reset(token)


@contextmanager
def bind_forge_stream_progress(
    on_stage: Callable[[str, str, int, str], None] | None,
) -> Iterator[None]:
    """Bind a Forge job stage callback to the current async task for real-time streaming telemetry."""
    token = _ACTIVE_STAGE_CALLBACK.set(on_stage)
    try:
        yield
    finally:
        _ACTIVE_STAGE_CALLBACK.reset(token)


def _codex_catalog_snapshot_path(account=None) -> Path | None:
    # A stable scope survives token rotation without storing the account ID or tokens.
    if account is None:
        account = subscription.grant() or {}
    subject, client = account.get("sub"), account.get("client_id")
    if not isinstance(subject, str) or not subject or not isinstance(client, str) or not client:
        return None
    scope = hashlib.sha256(json.dumps(subscription.login_key(account)).encode("utf-8")).hexdigest()
    return _default_config_root() / f"forge-codex-catalog-{scope}.json"


def _read_codex_catalog_snapshot(path: Path | None) -> ModelCatalogResponse | None:
    if path is None:
        return None
    try:
        if time.time() - path.stat().st_mtime > _CODEX_CATALOG_SNAPSHOT_TTL_SECONDS:
            return None
        with path.open("rb") as handle:
            raw = handle.read(_CODEX_CATALOG_SNAPSHOT_MAX_BYTES + 1)
        if len(raw) <= _CODEX_CATALOG_SNAPSHOT_MAX_BYTES:
            catalog = ModelCatalogResponse.model_validate_json(raw)
            if catalog.status == "ready" and catalog.available and catalog.models:
                return catalog
    except (OSError, ValueError):
        pass
    return None


def _write_codex_catalog_snapshot(path: Path, catalog: ModelCatalogResponse) -> None:
    raw = catalog.model_dump_json(include={
        "available": True,
        "status": True,
        "default_model": True,
        "fetched_at": True,
        "models": {"__all__": {"slug", "display_name", "reasoning_efforts",
                             "default_reasoning_effort", "supports_vision"}},
    }).encode("utf-8")
    if len(raw) > _CODEX_CATALOG_SNAPSHOT_MAX_BYTES:
        return
    temp: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(raw)
        if path == _codex_catalog_snapshot_path():
            temp.replace(path)
    except OSError:
        # An unwritable local cache must not hide a successful directory response.
        pass
    finally:
        if temp is not None:
            with suppress(OSError):
                temp.unlink(missing_ok=True)


async def _get_forge_codex_catalog(
    *, force_refresh: bool,
) -> tuple[ModelCatalogResponse | None, ForgeCodexStatus, str | None]:
    generation = subscription.model_catalog_generation()
    snapshot_path = _codex_catalog_snapshot_path()
    try:
        catalog = await asyncio.wait_for(
            get_model_catalog_response(force_refresh=force_refresh),
            timeout=_CODEX_CATALOG_FETCH_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        notice = "Codex 模型目录请求超时，请稍后刷新。"
    except Exception:
        notice = "暂时无法读取 Codex 模型目录，请稍后刷新。"
    else:
        if ((not force_refresh and generation != subscription.model_catalog_generation())
                or snapshot_path != _codex_catalog_snapshot_path()):
            return None, "unauthorized", subscription.STALE_MESSAGE
        if catalog.status == "ready" and catalog.available and catalog.models:
            if snapshot_path is not None and snapshot_path == _codex_catalog_snapshot_path():
                _write_codex_catalog_snapshot(snapshot_path, catalog)
            return catalog, "ready", None
        if catalog.status == "disabled":
            return None, "disabled", "Codex 订阅通道未启用。"
        if catalog.status == "unauthorized":
            if snapshot_path is not None:
                with suppress(OSError):
                    snapshot_path.unlink(missing_ok=True)
            return None, "unauthorized", catalog.message or subscription.SIGN_IN_MESSAGE
        notice = catalog.message or "Codex 模型目录暂不可用，请稍后刷新。"

    # A cached model list never grants access or bypasses runtime catalog validation.
    if snapshot_path is not None and snapshot_path == _codex_catalog_snapshot_path():
        snapshot = _read_codex_catalog_snapshot(snapshot_path)
        if snapshot is not None:
            return snapshot, "stale", "Codex 模型目录暂时无法刷新，当前显示上次成功的本地快照。"
    return None, "error", notice


_HIGH_REASONING_EFFORTS = frozenset({"high", "xhigh", "max", "ultra", "persistent"})


def is_high_reasoning_effort(reasoning_effort: str | None) -> bool:
    """Return True when the selected reasoning effort is a heavy/deep tier."""
    return (reasoning_effort or "").strip().lower() in _HIGH_REASONING_EFFORTS


def _build_stage_stream_callbacks(
    display_label: str,
) -> tuple[
    Callable[[str], None] | None,
    Callable[[str], None] | None,
    Callable[[str], None] | None,
]:
    """Build throttled stage-progress callbacks for both Codex SIWC and Provider Hub."""
    stage_cb = _ACTIVE_STAGE_CALLBACK.get()
    if stage_cb is None:
        return None, None, None

    started_at = time.monotonic()
    state: dict[str, Any] = {
        "text_chars": 0,
        "thinking_chars": 0,
        "last_emit": 0.0,
        "last_phase": "",
    }

    def _emit_live(phase: str) -> None:
        now_m = time.monotonic()
        phase_changed = phase != state["last_phase"]
        if not phase_changed and (now_m - float(state["last_emit"]) < 0.65):
            return
        state["last_emit"] = now_m
        state["last_phase"] = phase
        elapsed = max(1, int(now_m - started_at))
        if phase == "thinking":
            pct = min(56, 26 + int(state["thinking_chars"] / 180))
            label = f"深度思考中（已思考 {state['thinking_chars']:,} 字 / 已耗时 {elapsed}s）"
        elif phase == "activity":
            pct = min(36, 24 + int(elapsed / 12))
            label = f"深度思考中（已耗时 {elapsed}s）"
        else:
            pct = min(84, 38 + int(state["text_chars"] / 380))
            label = f"正在生成（已输出 {state['text_chars']:,} 字）"
        try:
            stage_cb("generating", label, pct, display_label)
        except (subscription.AuthorizationRequired, subscription.Unavailable, asyncio.CancelledError):
            raise
        except Exception:
            _LOGGER.debug("Forge stage progress callback ignored error", exc_info=True)

    def _on_think(piece: str) -> None:
        if not piece:
            return
        state["thinking_chars"] += len(piece)
        _emit_live("thinking")

    def _on_text(piece: str) -> None:
        if not piece:
            return
        state["text_chars"] += len(piece)
        _emit_live("text")

    def _on_activity(event_type: str) -> None:
        if state["text_chars"] > 0:
            return
        if event_type in (
            "response.created",
            "response.in_progress",
            "response.output_item.added",
            "response.reasoning_summary_part.added",
            "response.content_part.added",
        ):
            if state["thinking_chars"] > 0:
                _emit_live("thinking")
            else:
                _emit_live("activity")

    return _on_text, _on_think, _on_activity


@dataclass(frozen=True, slots=True)
class ForgeLLMResult:
    text: str
    generation_mode: str  # always "llm"
    provider_name: str
    model: str
    truncated: bool = False
    finish_reason: str | None = None
    execution_plan: ExecutionPlan | None = None
    attempts_used: int = 1
    http_attempts: int = 1
    subscription_login: Any = None


def verify_subscription_commit_login(expected_login: Any) -> None:
    """Re-verify Codex SIWC login generation inside write transactions before committing Forge outputs."""
    if expected_login is None:
        return
    try:
        subscription.verify_commit_login(expected_login)
    except subscription.AuthorizationRequired as exc:
        raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc


def require_commit_login(result: ForgeLLMResult | None) -> None:
    """Re-verify subscription login generation when a Forge LLM result came from Codex SIWC."""
    if result is None:
        return
    verify_subscription_commit_login(getattr(result, "subscription_login", None))


def _is_agent_or_plan(protocol: str, preset_id: str) -> bool:
    preset = PRESET_BY_ID.get(preset_id)
    return protocol == "local_cli" or (preset is not None and preset.category in ("local_cli", "coding_plan"))


def _select_chat_model(cfg: ProviderRuntimeConfig, requested: str = "") -> str:
    """Keep runtime selection consistent with the models visible in the Forge picker."""
    eligible = has_text_chat_capability if _is_agent_or_plan(cfg.protocol, cfg.preset_id) else is_text_chat_capable
    return next((m.id for m in cfg.models if m.id and (not requested or m.id == requested) and eligible(m)), "")


@dataclass(frozen=True, slots=True)
class ForgeRuntimeTarget:
    kind: ForgeProviderKind  # "hub" | "codex_siwc"
    cfg: Any = None
    model_id: str = ""
    reasoning_effort: str | None = None
    display_label: str = ""


# Keep only opaque revisions in job history, never the runtime's decrypted credentials.
ForgeRecipients = tuple[tuple[str, str], ...]
_JOB_RECIPIENTS: ContextVar[ForgeRecipients] = ContextVar("forge_job_recipients", default=())


def forge_recipient(target: ForgeRuntimeTarget) -> tuple[str, str]:
    return (target.cfg.recipient_revision if target.kind == "hub" else "codex_siwc", target.model_id)


@contextmanager
def bind_forge_recipients(store: WorkspaceStore, recipients: ForgeRecipients) -> Iterator[None]:
    if not recipients:
        yield
        return

    def check(cfg: ProviderRuntimeConfig, model: str) -> None:
        changed = WorkspaceError(422, "model_selection_invalid", "原模型配置已变更或不可用，请重新选择模型。")
        try:
            with store.transaction(write=False) as conn:
                current = get_provider_runtime(conn, cfg.id, require_enabled=True)
        except WorkspaceError as exc:
            raise changed from exc
        entry = current.find_model(model)
        if current.models and (entry is None or not entry.enabled):
            raise changed
        if current.recipient_revision != cfg.recipient_revision or (cfg.recipient_revision, model) not in recipients:
            raise changed

    token = _JOB_RECIPIENTS.set(recipients)
    try:
        with bind_recipient_check(check):
            yield
    finally:
        _JOB_RECIPIENTS.reset(token)


def _check_job_recipient(target: ForgeRuntimeTarget) -> None:
    recipients = _JOB_RECIPIENTS.get()
    if recipients and forge_recipient(target) not in recipients:
        raise WorkspaceError(422, "model_selection_invalid", "原模型配置已变更，请重新选择模型。")


def _read_db_model_snapshot(
    conn: sqlite3.Connection,
) -> tuple[tuple[str, str | None, str] | None, tuple[str, str | None, str] | None, list[Any]]:
    """Read preferred slot, optional critic slot, and enabled providers from SQLite without holding locks across network I/O."""
    preferred_pair: tuple[str, str | None, str] | None = None
    for slot_name in ("reasoning", "chat"):
        codex_model = get_codex_slot_model(conn, slot_name)
        if codex_model is not None and is_responses_available():
            preferred_pair = ("codex_siwc", None, codex_model)
            break
        try:
            resolved = resolve_slot_runtime(conn, slot_name)
        except WorkspaceError:
            resolved = None
        if resolved is not None:
            cfg, model_id, _ = resolved
            if cfg.enabled and cfg.protocol != "codex_siwc" and _select_chat_model(cfg, model_id):
                preferred_pair = ("hub", cfg.id, model_id)
                break
            if cfg.enabled and cfg.protocol == "codex_siwc" and is_responses_available():
                preferred_pair = ("codex_siwc", None, model_id or "")
                break

    critic_pair: tuple[str, str | None, str] | None = None
    codex_critic = get_codex_slot_model(conn, "critic")
    if codex_critic is not None and is_responses_available():
        critic_pair = ("codex_siwc", None, codex_critic)
    else:
        try:
            resolved_critic = resolve_slot_runtime(conn, "critic")
        except WorkspaceError:
            resolved_critic = None
        if resolved_critic is not None:
            cfg, model_id, _ = resolved_critic
            if cfg.enabled and cfg.protocol != "codex_siwc" and _select_chat_model(cfg, model_id):
                critic_pair = ("hub", cfg.id, model_id)
            elif cfg.enabled and cfg.protocol == "codex_siwc" and is_responses_available():
                critic_pair = ("codex_siwc", None, model_id or "")

    providers = list_providers(conn)
    return preferred_pair, critic_pair, providers


def outline_routing_unsupported_reason(
    provider: ProviderConfigResponse | ProviderRuntimeConfig | None,
    model: ProviderModelEntry | None,
) -> str | None:
    """Share channel eligibility without putting runtime secrets in the model catalog."""
    from ...cloud import policy

    if policy.CLOUD:
        return "云端工作区暂不支持目录选材。"
    if (provider is None or provider.preset_id != "deepseek" or provider.protocol != "openai_compat"
            or provider.base_url.rstrip("/") != "https://api.deepseek.com/v1"
            or not model or model.id != "deepseek-flash" or model.web_search_mode == "native"
            or not is_text_chat_capable(model)):
        return "仅支持固定直连的 DeepSeek Flash 作为独立选材模型。"
    if not model.enabled or not provider.enabled or not provider.recipient_revision:
        return "选材模型已停用或版本未知。"
    authorized = provider.has_api_key if isinstance(provider, ProviderConfigResponse) else bool(provider.api_key)
    if not authorized:
        return "选材通道未授权。"
    return None


async def _assemble_forge_models_response(
    preferred_pair: tuple[str, str | None, str] | None,
    providers: list[Any],
    *,
    critic_pair: tuple[str, str | None, str] | None = None,
    force_refresh: bool = False,
) -> ForgeModelsResponse:
    options: list[ForgeModelOption] = []
    default_key: str | None = None

    codex_status: ForgeCodexStatus
    codex_notice: str | None
    from ...cloud import policy
    if policy.CLOUD and not policy.local_codex():
        catalog, codex_status, codex_notice = None, "disabled", "远程工作区请使用 API 模型，不能调用本机订阅。"
    elif is_responses_available():
        catalog, codex_status, codex_notice = await _get_forge_codex_catalog(force_refresh=force_refresh)
    elif is_workspace_responses_enabled():
        catalog, codex_status, codex_notice = None, "unauthorized", subscription.sign_in_reason()
    else:
        catalog, codex_status, codex_notice = None, "disabled", "Codex 订阅通道未启用。"

    if catalog is not None:
        for item in catalog.models:
            slug = item.slug.strip()
            if not slug:
                continue
            key = f"codex_siwc::{slug}"
            efforts = item.reasoning_efforts
            is_def = (
                slug == catalog.default_model if preferred_pair is None
                else preferred_pair[0] == "codex_siwc" and slug == (preferred_pair[2] or catalog.default_model)
            )
            if is_def and default_key is None:
                default_key = key
            options.append(
                ForgeModelOption(
                    key=key,
                    provider_kind="codex_siwc",
                    outline_routing_unsupported_reason=outline_routing_unsupported_reason(None, None),
                    provider_id=None,
                    preset_id="codex_siwc",
                    provider_name="Codex 官方订阅",
                    provider_category="agent_or_plan",
                    vendor="openai",
                    model_id=slug,
                    display_name=item.display_name,
                    input_modalities=["text", "image"] if item.supports_vision else ["text"],
                    output_modalities=["text"],
                    supports_vision=item.supports_vision,
                    supports_reasoning=bool(efforts),
                    reasoning_efforts=efforts,
                    default_reasoning_effort=item.default_reasoning_effort or (efforts[0] if efforts else None),
                    is_default=is_def,
                ),
            )

    # 3. Enabled Provider Hub text-capable chat/reasoning models (strictly excludes disabled, image-gen, audio-only & embedding models)
    for prov in providers:
        if not prov.enabled or prov.protocol == "codex_siwc":
            continue
        is_agent_or_plan = _is_agent_or_plan(prov.protocol, prov.preset_id)
        prov_cat = "agent_or_plan" if is_agent_or_plan else "api"
        model_is_selectable = has_text_chat_capability if is_agent_or_plan else is_text_chat_capable
        for m in prov.models:
            if not m.id or not model_is_selectable(m):
                continue
            key = f"hub:{prov.id}:{m.id}"
            is_def = bool(
                preferred_pair
                and preferred_pair[0] == "hub"
                and preferred_pair[1] == prov.id
                and preferred_pair[2] == m.id
            )
            if is_def and default_key is None:
                default_key = key
            efforts = [str(e) for e in (getattr(m, "reasoning_efforts", None) or []) if str(e).strip()]
            def_effort = getattr(m, "default_reasoning_effort", None) or (efforts[0] if efforts else None)
            reason = outline_routing_unsupported_reason(prov, m)
            options.append(
                ForgeModelOption(
                    key=key,
                    provider_kind="hub",
                    supports_outline_routing=reason is None,
                    outline_routing_unsupported_reason=reason,
                    provider_id=prov.id,
                    recipient_revision=prov.recipient_revision,
                    preset_id=prov.preset_id,
                    provider_name=prov.name,
                    provider_category=prov_cat,  # type: ignore[arg-type]
                    vendor=m.vendor or infer_model_vendor(m.id, prov.preset_id),
                    model_id=m.id,
                    display_name=getattr(m, "display_name", None) or m.id,
                    input_modalities=list(m.input_modalities or ["text"]),
                    output_modalities=list(m.output_modalities or ["text"]),
                    supports_vision=bool(m.supports_vision),
                    supports_reasoning=bool(m.supports_reasoning),
                    supports_tools=bool(m.supports_tools),
                    supports_web_search=bool(m.supports_web_search),
                    web_search_mode=getattr(m, "web_search_mode", "none") or "none",
                    is_free=bool(m.is_free),
                    reasoning_efforts=efforts,
                    default_reasoning_effort=def_effort,
                    is_default=is_def,
                )
            )

    if options and default_key is None:
        default_key = options[0].key
        options[0] = options[0].model_copy(update={"is_default": True})

    notice = (
        None
        if options
        else (
            "尚未检测到可用的 AI 模型。请先在「设置 → 模型与厂商」中启用厂商并配置 API Key，或完成官方 Codex 订阅授权。"
        )
    )
    if policy.CLOUD and not options:
        notice = codex_notice
    critic_slot_key: str | None = None
    critic_slot_label: str | None = None
    if critic_pair is not None:
        if critic_pair[0] == "codex_siwc":
            target_slug = critic_pair[2] or (catalog.default_model if catalog is not None else "")
            matched = next(
                (o for o in options if o.provider_kind == "codex_siwc" and o.model_id == target_slug),
                None,
            )
            if matched is not None:
                critic_slot_key = matched.key
                critic_slot_label = f"{matched.provider_name} · {matched.display_name}"
        elif critic_pair[0] == "hub":
            matched = next(
                (
                    o
                    for o in options
                    if o.provider_kind == "hub"
                    and o.provider_id == critic_pair[1]
                    and o.model_id == critic_pair[2]
                ),
                None,
            )
            if matched is not None:
                critic_slot_key = matched.key
                critic_slot_label = f"{matched.provider_name} · {matched.display_name}"

    return ForgeModelsResponse(
        available=bool(options),
        default_key=default_key,
        critic_slot_key=critic_slot_key,
        critic_slot_label=critic_slot_label,
        models=options,
        notice=notice,
        codex_status=codex_status,
        codex_notice=codex_notice,
    )


async def list_selectable_forge_models_from_store(
    store: WorkspaceStore, *, force_refresh: bool = False,
) -> ForgeModelsResponse:
    """List usable AI models without holding a SQLite transaction across remote HTTP calls."""
    with store.transaction(write=False) as conn:
        preferred_pair, critic_pair, providers = _read_db_model_snapshot(conn)
    return await _assemble_forge_models_response(
        preferred_pair, providers, critic_pair=critic_pair, force_refresh=force_refresh
    )


async def list_selectable_forge_models(conn: sqlite3.Connection) -> ForgeModelsResponse:
    """List every real, currently usable AI model across Codex SIWC and Provider Hub."""
    preferred_pair, critic_pair, providers = _read_db_model_snapshot(conn)
    return await _assemble_forge_models_response(preferred_pair, providers, critic_pair=critic_pair)


def resolve_forge_provider_runtime(
    conn: sqlite3.Connection,
    *,
    provider_kind: ForgeProviderKind | None = None,
    provider_id: str | None = None,
    recipient_revision: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    prefer_fast: bool = False,
    strict_slots: bool = False,
) -> ForgeRuntimeTarget:
    """Resolve the explicit or default real AI model runtime.

    Raises HTTP 503 (forge_model_required) when no real AI model is available —
    never falls back to offline template synthesis!
    """
    clean_model = (model or "").strip()
    clean_effort = (reasoning_effort or "").strip() or None

    from ...cloud import policy
    if policy.CLOUD:
        policy.enabled()
        if provider_kind == "codex_siwc":
            policy.require_inference()

    # 1. Explicit user selection
    if provider_kind == "codex_siwc":
        if not is_responses_available():
            raise WorkspaceError(
                503,
                "forge_model_required",
                "官方 Codex 订阅通道当前未启用或未授权，请先完成授权或切换到其他已配置厂商模型。",
            )
        return ForgeRuntimeTarget(
            kind="codex_siwc",
            cfg=None,
            model_id=clean_model,
            reasoning_effort=clean_effort,
            display_label=f"Codex · {clean_model or '默认模型'}",
        )

    if provider_kind == "hub" or provider_id:
        if not provider_id:
            raise WorkspaceError(422, "model_selection_invalid", "请选择具体的模型厂商。")
        try:
            cfg = get_provider_runtime(conn, provider_id)
        except WorkspaceError as exc:
            if exc.code not in {"provider_not_found", "provider_unavailable"}:
                raise
            raise WorkspaceError(
                503,
                "forge_model_required",
                "所选模型厂商不存在或已被禁用，请重新选择模型或在「设置 → 模型与厂商」中检查。",
            ) from exc
        # None denotes an internal/default lookup. An explicit Hub selection
        # must carry the revision seen in the picker, including on direct routes.
        if recipient_revision is not None and (not recipient_revision or recipient_revision != cfg.recipient_revision):
            raise WorkspaceError(422, "model_selection_invalid", "无法确认原模型接收方，未发送。请刷新列表并重新选择模型。")
        if cfg.protocol == "codex_siwc":
            if not is_responses_available():
                raise WorkspaceError(
                    503,
                    "forge_model_required",
                    "官方 Codex 订阅通道当前未授权，请先登录授权或改选其他模型。",
                )
            return ForgeRuntimeTarget(
                kind="codex_siwc",
                cfg=cfg,
                model_id=clean_model,
                reasoning_effort=clean_effort,
                display_label=f"Codex · {clean_model or '默认模型'}",
            )
        resolved_model = _select_chat_model(cfg, clean_model)
        if not resolved_model:
            raise WorkspaceError(422, "model_selection_invalid", f"厂商「{cfg.name}」的所选模型不可用，请重新选择模型。")
        return ForgeRuntimeTarget(
            kind="hub",
            cfg=cfg,
            model_id=resolved_model,
            reasoning_effort=clean_effort,
            display_label=f"{cfg.name} · {resolved_model}",
        )

    # 2. Automatic resolution from configured capability slots (chat-first for fast tasks, else reasoning-first)
    slot_order = ("chat", "reasoning") if prefer_fast else ("reasoning", "chat")
    for slot_name in slot_order:
        codex_model = get_codex_slot_model(conn, slot_name)
        if policy.CLOUD and codex_model is not None:
            policy.require_inference()
            if not is_responses_available():
                raise WorkspaceError(403, "cloud_forbidden", subscription.sign_in_reason())
        if codex_model is not None and is_responses_available():
            use_model = clean_model or codex_model
            return ForgeRuntimeTarget(
                kind="codex_siwc",
                model_id=use_model,
                reasoning_effort=clean_effort,
                display_label=f"Codex · {use_model or '默认模型'}",
            )
        try:
            resolved = resolve_slot_runtime(conn, slot_name)
        except WorkspaceError:
            resolved = None
        if resolved is not None:
            cfg, slot_model, _ = resolved
            if not cfg.enabled:
                continue
            if cfg.protocol == "codex_siwc":
                if is_responses_available():
                    use_model = clean_model or slot_model or ""
                    return ForgeRuntimeTarget(
                        kind="codex_siwc",
                        cfg=cfg,
                        model_id=use_model,
                        reasoning_effort=clean_effort,
                        display_label=f"Codex · {use_model or '默认模型'}",
                    )
                if strict_slots:
                    raise WorkspaceError(422, "model_selection_invalid", "订阅已不可用，请重新选择模型。")
                continue
            use_model = _select_chat_model(cfg, clean_model or slot_model)
            if use_model:
                return ForgeRuntimeTarget(
                    kind="hub",
                    cfg=cfg,
                    model_id=use_model,
                    reasoning_effort=clean_effort,
                    display_label=f"{cfg.name} · {use_model}",
                )

        if strict_slots and has_slot_binding(conn, slot_name):
            raise WorkspaceError(422, "model_selection_invalid", "默认模型已不可用，请重新选择模型或更新默认槽位。")

    # 3. Official Codex SIWC when authorized
    if not policy.CLOUD and is_responses_available():
        return ForgeRuntimeTarget(
            kind="codex_siwc",
            cfg=None,
            model_id=clean_model,
            reasoning_effort=clean_effort,
            display_label=f"Codex · {clean_model or '默认模型'}",
        )

    if policy.CLOUD:
        raise WorkspaceError(422, "forge_model_required", "请先为远程工作区指定 API 模型。")

    # 4. First enabled non-codex_siwc Provider Hub model
    for prov in list_providers(conn):
        if prov.enabled and prov.protocol != "codex_siwc" and prov.models:
            cfg = get_provider_runtime(conn, prov.id)
            if cfg is not None:
                use_model = _select_chat_model(cfg, clean_model)
                if not use_model:
                    continue
                return ForgeRuntimeTarget(
                    kind="hub",
                    cfg=cfg,
                    model_id=use_model,
                    reasoning_effort=clean_effort,
                    display_label=f"{cfg.name} · {use_model}",
                )

    raise WorkspaceError(
        503,
        "forge_model_required",
        "尚未配置可用的 AI 模型。Forge 已移除离线拼接模式，请先在「设置 → 模型与厂商」中启用模型或完成官方 Codex 授权。",
    )


def resolve_critic_provider_runtime(
    conn: sqlite3.Connection,
    *,
    primary_target: ForgeRuntimeTarget,
    critic_provider_kind: ForgeProviderKind | None = None,
    critic_provider_id: str | None = None,
    critic_recipient_revision: str | None = None,
    critic_model: str | None = None,
    critic_reasoning_effort: str | None = None,
) -> ForgeRuntimeTarget:
    """Resolve the independent blind-critic model runtime for V2-6c deep proposition mode.

    Resolution order:
    1. Explicit per-run critic selection (critic_provider_kind / critic_provider_id / critic_model)
    2. Configured Settings capability slot ``critic`` (独立审题模型)
    3. Fallback to ``primary_target`` (fresh answer-stripped context on the same model)
    """
    clean_model = (critic_model or "").strip()
    clean_effort = (critic_reasoning_effort or "").strip() or None

    if critic_provider_kind or critic_provider_id or clean_model:
        eff_kind = critic_provider_kind or (primary_target.kind if not critic_provider_id else "hub")
        eff_pid = critic_provider_id or (
            getattr(primary_target.cfg, "id", None) if eff_kind == "hub" else None
        )
        return resolve_forge_provider_runtime(
            conn,
            provider_kind=eff_kind,
            provider_id=eff_pid,
            recipient_revision=critic_recipient_revision,
            model=clean_model or None,
            reasoning_effort=clean_effort,
        )

    codex_critic = get_codex_slot_model(conn, "critic")
    if codex_critic is not None and is_responses_available():
        return ForgeRuntimeTarget(
            kind="codex_siwc",
            cfg=None,
            model_id=codex_critic,
            reasoning_effort=clean_effort,
            display_label=f"Codex · {codex_critic or '默认模型'}",
        )
    try:
        resolved = resolve_slot_runtime(conn, "critic")
    except WorkspaceError:
        resolved = None
    if resolved is not None:
        cfg, slot_model, _ = resolved
        if cfg.enabled:
            if cfg.protocol == "codex_siwc" and is_responses_available():
                return ForgeRuntimeTarget(
                    kind="codex_siwc",
                    cfg=cfg,
                    model_id=slot_model or "",
                    reasoning_effort=clean_effort,
                    display_label=f"Codex · {slot_model or '默认模型'}",
                )
            if cfg.protocol != "codex_siwc" and _select_chat_model(cfg, slot_model):
                return ForgeRuntimeTarget(
                    kind="hub",
                    cfg=cfg,
                    model_id=slot_model,
                    reasoning_effort=clean_effort,
                    display_label=f"{cfg.name} · {slot_model}",
                )

    return primary_target


def is_fatal_auth_error(exc: BaseException) -> bool:
    """Return True when the error represents confirmed 401/expired authorization."""
    if isinstance(exc, subscription.AuthorizationRequired):
        return True
    if isinstance(exc, WorkspaceError):
        return exc.status == 401 or exc.code == "provider_authorization_required"
    return False


def is_fatal_access_or_model_error(exc: BaseException) -> bool:
    """Return True when the error is a non-recoverable 403/model-restriction failure."""
    if isinstance(exc, WorkspaceError):
        return exc.status in (403, 422) or exc.code in (
            "provider_forbidden",
            "cloud_forbidden",
            "model_selection_invalid",
            "forge_model_required",
        )
    return False


def is_fatal_batch_error(exc: BaseException) -> bool:
    """Return True when a batch loop must immediately stop instead of continuing."""
    return is_fatal_auth_error(exc) or is_fatal_access_or_model_error(exc)


def _strictify_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Ensure OpenAI Responses / Provider Hub strict JSON schema compatibility."""
    return strictify_json_schema(schema)


def plan_forge_execution(
    target: ForgeRuntimeTarget,
    *,
    task_profile: TaskProfile,
    system_instructions: str = "",
    user_prompt: str = "",
    estimated_content_tokens: int | None = None,
    step_max_tokens: int | None = None,
    user_max_tokens: int | None = None,
    timeout_seconds: float | None = None,
    compact_schema_contract: bool = False,
    enforce_fit: bool = True,
) -> ExecutionPlan:
    """Compute a unified ExecutionPlan for any ForgeRuntimeTarget."""
    from .quiz_budget import verified_input
    return build_execution_plan(
        task_profile=task_profile,
        estimated_input_tokens=verified_input(system_instructions, user_prompt),
        provider_kind=target.kind,
        cfg=target.cfg,
        model_id=target.model_id,
        reasoning_effort=target.reasoning_effort,
        system_instructions=system_instructions,
        user_prompt=user_prompt,
        estimated_content_tokens=estimated_content_tokens,
        step_max_tokens=step_max_tokens,
        user_max_tokens=user_max_tokens,
        timeout_seconds=timeout_seconds,
        compact_schema_contract=compact_schema_contract,
        enforce_fit=enforce_fit,
    )


def target_supports_strict_json_schema(target: ForgeRuntimeTarget) -> bool:
    """Return True when the target route natively enforces strict JSON Schema."""
    cap: ModelCapabilitySpec = resolve_model_capability(
        provider_kind=target.kind,
        cfg=target.cfg,
        model_id=target.model_id,
        reasoning_effort=target.reasoning_effort,
    )
    return cap.supports_strict_json_schema


_RETRY_FORBIDDEN_WORKSPACE_CODES = frozenset(
    {
        "provider_authorization_required",
        "provider_forbidden",
        "cloud_forbidden",
        "model_selection_invalid",
        "forge_model_required",
        "provider_rate_limited",
        "provider_content_filtered",
        "provider_retry_budget_exhausted",
        "forge_output_truncated",
        "invalid_input",
    }
)
_PERMANENT_UNAVAILABLE_MARKERS = (
    "已禁用",
    "未配置",
    "不存在",
    "不受支持",
    "API Key",
    "请先",
)


def _is_retryable_codex_error(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (
            asyncio.CancelledError,
            subscription.AuthorizationRequired,
            subscription.OutputTruncated,
            subscription.ProtocolViolation,
        ),
    ):
        return False
    if isinstance(exc, subscription.Unavailable):
        if exc.status in (401, 402, 403, 422, 429):
            return False
        msg = str(exc)
        if subscription.STALE_MESSAGE in msg or msg == subscription.PROXY_MESSAGE:
            return False
        return bool(getattr(exc, "retryable", False))
    return False


def _is_retryable_hub_error(exc: BaseException) -> bool:
    if isinstance(exc, asyncio.CancelledError):
        return False
    if not isinstance(exc, WorkspaceError):
        return False
    if exc.status in (401, 402, 403, 422, 429):
        return False
    if exc.code in _RETRY_FORBIDDEN_WORKSPACE_CODES:
        return False
    msg = exc.message or ""
    if subscription.STALE_MESSAGE in msg:
        return False
    if exc.code == "provider_stream_interrupted":
        return True
    if exc.code == "turn_timeout" and exc.status == 504:
        return True
    if exc.code == "provider_unavailable" and exc.status in (502, 503):
        if any(marker in msg for marker in _PERMANENT_UNAVAILABLE_MARKERS):
            return False
        if "HTTP " in msg and not ("HTTP 502" in msg or "HTTP 503" in msg):
            return False
        return True
    return False


def _has_retry_budget(elapsed_s: float, total_budget_s: float) -> tuple[bool, float]:
    """Return (allowed, remaining_s) guarding both minimum remaining time and elapsed ratio."""
    remaining_s = total_budget_s - elapsed_s
    if total_budget_s <= 0 or remaining_s <= 0:
        return False, 0.0
    if total_budget_s >= 240.0:
        min_remaining = TRANSIENT_RETRY_MIN_REMAINING_SECONDS
    else:
        min_remaining = min(TRANSIENT_RETRY_MIN_REMAINING_SECONDS, total_budget_s * 0.25)
    if remaining_s < min_remaining:
        return False, remaining_s
    if (elapsed_s / total_budget_s) >= TRANSIENT_RETRY_MAX_ELAPSED_RATIO:
        return False, remaining_s
    return True, remaining_s


def _compute_retry_delay(retry_index: int) -> float:
    delays = TRANSIENT_RETRY_BASE_DELAYS
    if not delays:
        return 0.0
    base = max(0.0, float(delays[min(retry_index, len(delays) - 1)]))
    if base <= 0.0:
        return 0.0
    jitter_ratio = max(0.0, float(TRANSIENT_RETRY_JITTER_RATIO))
    jitter = random.uniform(-jitter_ratio, jitter_ratio) * base if jitter_ratio > 0 else 0.0
    return max(0.0, base + jitter)


def _emit_retry_stage(
    display_label: str,
    *,
    retry_attempt: int,
    total_retries: int,
) -> None:
    stage_cb = _ACTIVE_STAGE_CALLBACK.get()
    if stage_cb is None:
        return
    try:
        stage_cb(
            "generating",
            f"连接波动，正在自动重试（第 {retry_attempt}/{total_retries} 次）…",
            30,
            display_label,
        )
    except (subscription.AuthorizationRequired, subscription.Unavailable, asyncio.CancelledError):
        raise
    except Exception:
        _LOGGER.debug("Forge retry stage callback ignored error", exc_info=True)


def _attach_retry_attempts(
    err: WorkspaceError, retries_used: int, *, http_attempts: int | None = None
) -> WorkspaceError:
    if retries_used > 0:
        setattr(err, "retry_attempts", retries_used)
    if http_attempts is not None:
        setattr(err, "http_attempts", http_attempts)
    return err


_PRESEND_NON_HTTP_CODES = frozenset(
    {
        "provider_retry_budget_exhausted",
        "model_selection_invalid",
        "provider_authorization_required",
        "provider_forbidden",
        "cloud_forbidden",
        "invalid_input",
        "forge_model_required",
    }
)


async def call_forge_llm_with_runtime(
    target: ForgeRuntimeTarget,
    *,
    system_instructions: str,
    user_prompt: str,
    json_schema: dict[str, Any] | None = None,
    schema_name: str = "forge_output",
    timeout_seconds: float = 900.0,
    generation_params: dict[str, Any] | None = None,
    task_profile: TaskProfile | None = None,
    execution_plan: ExecutionPlan | None = None,
    compact_schema_contract: bool = False,
    max_transient_retries: int | None = None,
) -> ForgeLLMResult:
    """Execute real AI generation via Codex SIWC or Provider Hub (never falls back to offline)."""
    from ...cloud import policy
    if policy.CLOUD:
        policy.enabled()
        if target.kind == "codex_siwc":
            policy.require_inference()

    active_plan = execution_plan or _ACTIVE_EXECUTION_PLAN.get()
    if active_plan is None:
        resolved_profile = task_profile or infer_task_profile_from_schema(schema_name)
        req_max = None
        if isinstance(generation_params, dict):
            raw_m = generation_params.get("max_tokens")
            if isinstance(raw_m, (int, float)) and not isinstance(raw_m, bool) and raw_m >= 256:
                req_max = int(raw_m)
        active_plan = plan_forge_execution(
            target,
            task_profile=resolved_profile,
            system_instructions=system_instructions,
            user_prompt=user_prompt,
            estimated_content_tokens=req_max if (req_max and resolved_profile != "code_artifact") else None,
            step_max_tokens=max(req_max, 12288) if req_max else None,
            timeout_seconds=timeout_seconds,
            compact_schema_contract=compact_schema_contract,
        )

    effective_timeout = float(active_plan.timeout_seconds or timeout_seconds)
    effective_gen_params = active_plan.to_generation_params(generation_params)

    if max_transient_retries is not None:
        resolved_max_retries = max(0, int(max_transient_retries))
    else:
        ctx_limit = _ACTIVE_MAX_TRANSIENT_RETRIES.get()
        resolved_max_retries = max(
            0,
            int(DEFAULT_TRANSIENT_MAX_RETRIES if ctx_limit is None else ctx_limit),
        )

    started_at = time.monotonic()

    with bind_http_attempt_budget(max_attempts=DEFAULT_MAX_HTTP_ATTEMPTS) as http_budget:
        if target.kind == "codex_siwc":
            try:
                expected_sub_login = subscription.current_request_login()
            except subscription.AuthorizationRequired as exc:
                raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
            wire_schema = (
                _strictify_schema(json_schema) if json_schema is not None else None
            )
            effective_schema_name = schema_name if wire_schema is not None else None
            for attempt_idx in range(resolved_max_retries + 1):
                _check_job_recipient(target)
                elapsed_s = max(0.0, time.monotonic() - started_at)
                attempt_timeout = max(1.0, effective_timeout - elapsed_s)
                # Allow deep reasoning models up to 5 min silent thinking per chunk and up to 20 min total
                effective_request_timeout = min(300.0, max(90.0, attempt_timeout))
                on_text_delta, on_thinking_delta, on_activity = _build_stage_stream_callbacks(
                    target.display_label
                )
                http_budget.record_http()
                try:
                    from .quiz_budget import subscription_wire_options
                    res = await subscription.run_structured_response(
                        **subscription_wire_options(active_plan, target.model_id),
                        input_items=[{"role": "user", "content": [{"type": "input_text", "text": user_prompt}]}],
                        instructions=system_instructions,
                        schema_name=effective_schema_name,
                        json_schema=wire_schema,
                        selected_model=target.model_id or None,
                        reasoning_effort=target.reasoning_effort,
                        overall_timeout=attempt_timeout,
                        request_timeout=effective_request_timeout,
                        max_sse_bytes=32_000_000,
                        max_output_bytes=512_000,
                        on_text_delta=on_text_delta,
                        on_reasoning_delta=on_thinking_delta,
                        on_activity=on_activity,
                    )
                except subscription.AuthorizationRequired as exc:
                    raise _attach_retry_attempts(
                        WorkspaceError(401, "provider_authorization_required", str(exc)),
                        attempt_idx,
                        http_attempts=http_budget.http_attempts,
                    ) from exc
                except subscription.OutputTruncated as exc:
                    raise _attach_retry_attempts(
                        WorkspaceError(502, "forge_output_truncated", str(exc)),
                        attempt_idx,
                        http_attempts=http_budget.http_attempts,
                    ) from exc
                except subscription.ProtocolViolation as exc:
                    raise _attach_retry_attempts(
                        WorkspaceError(502, "provider_unavailable", str(exc)),
                        attempt_idx,
                        http_attempts=http_budget.http_attempts,
                    ) from exc
                except subscription.Unavailable as exc:
                    if (
                        _is_retryable_codex_error(exc)
                        and attempt_idx < resolved_max_retries
                        and http_budget.can_attempt()
                    ):
                        now_elapsed = max(0.0, time.monotonic() - started_at)
                        allowed, remaining_s = _has_retry_budget(now_elapsed, effective_timeout)
                        delay = _compute_retry_delay(attempt_idx)
                        if allowed and remaining_s > delay:
                            http_budget.transient_retries += 1
                            _emit_retry_stage(
                                target.display_label,
                                retry_attempt=attempt_idx + 1,
                                total_retries=resolved_max_retries,
                            )
                            if delay > 0:
                                await asyncio.sleep(delay)
                            continue
                    if exc.status == 401:
                        raise _attach_retry_attempts(
                            WorkspaceError(401, "provider_authorization_required", str(exc)),
                            attempt_idx,
                            http_attempts=http_budget.http_attempts,
                        ) from exc
                    if exc.status == 403:
                        raise _attach_retry_attempts(
                            WorkspaceError(403, "provider_forbidden", str(exc)),
                            attempt_idx,
                            http_attempts=http_budget.http_attempts,
                        ) from exc
                    if exc.status == 422:
                        raise _attach_retry_attempts(
                            WorkspaceError(422, "model_selection_invalid", str(exc)),
                            attempt_idx,
                            http_attempts=http_budget.http_attempts,
                        ) from exc
                    status = exc.status if exc.status in (429, 502, 503, 504) else 503
                    raise _attach_retry_attempts(
                        WorkspaceError(status, "provider_unavailable", str(exc)),
                        attempt_idx,
                        http_attempts=http_budget.http_attempts,
                    ) from exc
                except WorkspaceError:
                    # A local dispatch guard has already classified this failure.
                    raise
                except Exception as exc:
                    raise _attach_retry_attempts(
                        WorkspaceError(
                            503,
                            "forge_generation_failed",
                            "订阅推理暂不可用，请在电脑端检查授权。" if policy.CLOUD else f"Codex 模型生成失败：{exc}",
                        ),
                        attempt_idx,
                        http_attempts=http_budget.http_attempts,
                    ) from exc

                raw_text = (res.output_text or "").strip()
                if not raw_text:
                    raise _attach_retry_attempts(
                        WorkspaceError(502, "forge_empty_output", "AI 模型返回了空内容，请重试或切换模型。"),
                        attempt_idx,
                        http_attempts=http_budget.http_attempts,
                    )
                verify_subscription_commit_login(expected_sub_login)
                return ForgeLLMResult(
                    text=raw_text,
                    generation_mode="llm",
                    provider_name="Codex 官方订阅",
                    model=res.model,
                    execution_plan=active_plan,
                    attempts_used=attempt_idx + 1,
                    http_attempts=http_budget.http_attempts,
                    subscription_login=expected_sub_login,
                )

        cfg, model_id = target.cfg, target.model_id
        hub_schema = (
            _strictify_schema(json_schema)
            if (json_schema is not None and active_plan.supports_strict_json_schema)
            else json_schema
        )

        for attempt_idx in range(resolved_max_retries + 1):
            _check_job_recipient(target)
            if not http_budget.can_attempt():
                break
            elapsed_s = max(0.0, time.monotonic() - started_at)
            attempt_timeout = max(1.0, effective_timeout - elapsed_s)
            on_text_delta, on_thinking_delta, _on_activity = _build_stage_stream_callbacks(
                target.display_label
            )
            before_http = http_budget.http_attempts
            try:
                res = await run_hub_completion(
                    cfg,
                    model=model_id,
                    instructions=system_instructions,
                    user_prompt=user_prompt,
                    json_schema=hub_schema,
                    schema_name=schema_name,
                    reasoning_effort=target.reasoning_effort,
                    timeout_seconds=attempt_timeout,
                    on_text_delta=on_text_delta,
                    on_thinking_delta=on_thinking_delta,
                    generation_params=effective_gen_params,
                    enforce_token_cap=active_plan.enforce_hard_limit,
                    execution_plan=active_plan,
                )
                if http_budget.http_attempts == before_http:
                    http_budget.record_http()
            except WorkspaceError as exc:
                exc_http = getattr(exc, "http_attempts", None)
                is_presend_failure = exc_http == 0 or exc.code in _PRESEND_NON_HTTP_CODES
                if http_budget.http_attempts == before_http and not is_presend_failure:
                    if http_budget.can_attempt():
                        http_budget.record_http()
                if (
                    _is_retryable_hub_error(exc)
                    and attempt_idx < resolved_max_retries
                    and http_budget.can_attempt()
                ):
                    now_elapsed = max(0.0, time.monotonic() - started_at)
                    allowed, remaining_s = _has_retry_budget(now_elapsed, effective_timeout)
                    delay = _compute_retry_delay(attempt_idx)
                    if allowed and remaining_s > delay:
                        http_budget.transient_retries += 1
                        _emit_retry_stage(
                            target.display_label,
                            retry_attempt=attempt_idx + 1,
                            total_retries=resolved_max_retries,
                        )
                        if delay > 0:
                            await asyncio.sleep(delay)
                        continue
                _LOGGER.info(
                    "Forge LLM failed: model=%s outer_attempts=%d http_attempts=%d compat_retries=%d code=%s",
                    model_id,
                    attempt_idx + 1,
                    http_budget.http_attempts,
                    http_budget.compat_retries,
                    exc.code,
                )
                raise _attach_retry_attempts(exc, attempt_idx, http_attempts=http_budget.http_attempts)

            output_text = (res.output_text or "").strip()
            if not output_text:
                raise _attach_retry_attempts(
                    WorkspaceError(502, "forge_empty_output", f"模型「{res.model}」返回了空内容，请重试。"),
                    attempt_idx,
                    http_attempts=http_budget.http_attempts,
                )
            if res.truncated:
                raise _attach_retry_attempts(
                    WorkspaceError(
                        502,
                        "forge_output_truncated",
                        f"模型「{res.model}」输出达到长度上限被截断，生成内容不完整；请适当精简题量或范围、提高最大输出上限或调低思考档位后重试。",
                    ),
                    attempt_idx,
                    http_attempts=http_budget.http_attempts,
                )
            return ForgeLLMResult(
                text=output_text,
                generation_mode="llm",
                provider_name=res.provider_name,
                model=res.model,
                truncated=res.truncated,
                finish_reason=res.finish_reason,
                execution_plan=active_plan,
                attempts_used=attempt_idx + 1,
                http_attempts=http_budget.http_attempts,
            )

    raise WorkspaceError(503, "provider_unavailable", "模型调用失败，请重试。")


def try_parse_json_object(raw: str) -> dict[str, Any] | None:
    cleaned = _extract_json_payload(raw)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
