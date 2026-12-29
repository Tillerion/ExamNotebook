"""FastAPI routes for Provider Hub management, connectivity checks, and capability slots."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ... import subscription, siwc
from ..common import WorkspaceError, get_workspace, verify_workspace_action
from ..db import WorkspaceStore
from ..knowledge.provider import is_responses_available
from .adapters import fetch_provider_models, run_hub_completion, test_provider_connection
from .local_cli import (
    LOCAL_CLI_BY_PRESET,
    LocalCliStatus,
    LocalCliUsageSummary,
    _get_cached_agy_usage,
    detect_local_clis,
    fetch_local_cli_models,
    is_agy_personal_sharing_allowed,
    local_cli_launch_path,
)
from .web_search import SearchUpdate, changed, configure, load_search, search
from .registry import (
    PROVIDER_PRESETS,
    SLOT_METADATA,
    ProviderConfigResponse,
    ProviderCreatePayload,
    ProviderModelEntry,
    ProviderPreset,
    ProviderRuntimeConfig,
    ProviderUpdatePayload,
    SlotBinding,
    SlotUpdateItem,
    create_provider,
    delete_provider,
    get_provider_runtime,
    list_capability_slots,
    list_providers,
    save_capability_slots,
    select_default_enabled_aggregator_models,
    update_provider,
)

router = APIRouter(tags=["providers"])


@router.post("/providers/codex/{action}", dependencies=[Depends(verify_workspace_action)])
def codex_login(action: str, confirm: bool = Body(False, embed=True, strict=True)):
    if action == "logout" and not confirm:
        raise WorkspaceError(400, "confirmation_required", "请确认退出本机订阅。")
    commands = {"start": siwc.login.start, "status": siwc.login.status,
                "cancel": siwc.login.cancel, "logout": siwc.login.logout}
    if action not in commands:
        raise WorkspaceError(404, "not_found", "未知的授权操作。")
    return JSONResponse(commands[action](), headers={"Cache-Control": "no-store"})


class CodexStatusSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    authorized: bool
    available: bool


class ProviderListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[ProviderConfigResponse]
    codex_siwc: CodexStatusSummary
    local_clis: list[LocalCliStatus] = []
    allow_personal_agy_cli: bool = False
    slots: list[SlotBinding]
    slot_metadata: dict[str, dict[str, str]]


class PersonalAgySharingPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool


class PersonalAgySharingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_personal_agy_cli: bool


class LocalCliUsageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset_id: str = "agy_cli"
    available: bool
    usage_summary: LocalCliUsageSummary | None = None


class ProviderPresetsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    presets: list[ProviderPreset]


class ProviderTestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    latency_ms: int
    model_count: int
    message: str
    models: list[ProviderModelEntry]


class ProviderModelsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str
    models: list[ProviderModelEntry]


class SlotsUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slots: list[SlotUpdateItem]


class SlotsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slots: list[SlotBinding]
    slot_metadata: dict[str, dict[str, str]]


@router.put("/providers/web-search/config", dependencies=[Depends(verify_workspace_action)])
def set_search_config(payload: SearchUpdate, store: WorkspaceStore = Depends(get_workspace)):
    with store.transaction(write=True) as conn:
        return configure(conn, payload)


@router.delete("/providers/web-search/config", dependencies=[Depends(verify_workspace_action)])
def clear_search_config(revision: str, store: WorkspaceStore = Depends(get_workspace)):
    with store.transaction(write=True) as conn:
        try:
            current = load_search(conn)
        except WorkspaceError:
            if revision != "invalid":
                raise
        else:
            if not current or current.revision != revision:
                raise changed()
        conn.execute("DELETE FROM capability_slots WHERE slot='web_search'")
    return {"ok": True}


@router.post("/providers/web-search/test", dependencies=[Depends(verify_workspace_action)])
async def probe_search(revision: str, store: WorkspaceStore = Depends(get_workspace)):
    with store.transaction(write=False) as conn:
        current = load_search(conn)
        if not current or current.revision != revision:
            raise changed()
    await search(current, "ExamNotebook", probe=True)
    return {"ok": True}


@router.get("/providers/presets", response_model=ProviderPresetsResponse)
def get_provider_presets() -> ProviderPresetsResponse:
    """Return built-in catalog of 20+ mainstream model provider templates."""
    return ProviderPresetsResponse(presets=list(PROVIDER_PRESETS))


@router.get("/providers", response_model=ProviderListResponse)
async def get_providers(store: WorkspaceStore = Depends(get_workspace)) -> ProviderListResponse:
    """List configured providers (keys masked), capability slots, and local Codex SIWC status."""
    with store.transaction(write=False) as conn:
        providers = list_providers(conn)
        slots = list_capability_slots(conn)
        try:
            raw_cli_rows = conn.execute(
                "SELECT id, preset_id, enabled FROM provider_configs WHERE protocol = 'local_cli'"
            ).fetchall()
        except Exception:
            raw_cli_rows = []

    from ..knowledge.provider import is_workspace_responses_enabled

    from ...cloud import policy
    codex_enabled = is_workspace_responses_enabled()
    codex_auth = subscription.has_usable_grant(subscription.grant())
    configured_cli_map: dict[str, tuple[str, bool]] = {}
    for row in raw_cli_rows:
        preset_key = str(row["preset_id"])
        row_enabled = bool(row["enabled"])
        prev = configured_cli_map.get(preset_key)
        if prev is None or (row_enabled and not prev[1]):
            configured_cli_map[preset_key] = (str(row["id"]), row_enabled)
    allow_personal_agy_cli = (
        policy.is_personal_agy_cli_allowed()
        if policy.CLOUD
        else policy.get_allow_personal_agy_cli()
    )
    if policy.CLOUD and not policy.is_personal_agy_cli_allowed():
        local_clis: list[LocalCliStatus] = []
    else:
        local_clis = await asyncio.to_thread(detect_local_clis, configured_cli_map)
    return ProviderListResponse(
        providers=providers,
        codex_siwc=CodexStatusSummary(
            enabled=codex_enabled,
            authorized=codex_auth,
            available=is_responses_available(),
        ),
        local_clis=local_clis,
        allow_personal_agy_cli=allow_personal_agy_cli,
        slots=slots,
        slot_metadata=SLOT_METADATA,
    )


@router.put(
    "/providers/local-cli/agy_cli/personal-sharing",
    response_model=PersonalAgySharingResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def set_agy_personal_sharing(
    payload: PersonalAgySharingPayload = Body(...),
) -> PersonalAgySharingResponse:
    """Host-only desktop switch to explicitly opt in/out of sharing agy_cli in personal cloud."""
    from ...cloud import policy
    if policy.CLOUD:
        policy.forbidden()
    saved = policy.set_allow_personal_agy_cli(payload.enabled)
    return PersonalAgySharingResponse(allow_personal_agy_cli=saved)


@router.get(
    "/providers/local-cli/agy_cli/usage",
    response_model=LocalCliUsageResponse,
)
async def get_agy_cli_usage(
    refresh: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> LocalCliUsageResponse:
    """Read-only sanitized quota lookup for Antigravity CLI (agy_cli)."""
    from ...cloud import policy
    if policy.CLOUD:
        if not is_agy_personal_sharing_allowed():
            policy.forbidden()
        policy.enabled()
        with store.transaction(write=False) as conn:
            row = conn.execute(
                "SELECT 1 FROM provider_configs WHERE protocol = 'local_cli' AND preset_id = 'agy_cli' AND enabled = 1 LIMIT 1"
            ).fetchone()
        if row is None:
            policy.forbidden()
    path = local_cli_launch_path("agy_cli")
    if path is None:
        if policy.CLOUD:
            policy.forbidden()
        return LocalCliUsageResponse(preset_id="agy_cli", available=False, usage_summary=None)
    summary = await asyncio.to_thread(_get_cached_agy_usage, path, force_refresh=refresh)
    return LocalCliUsageResponse(
        preset_id="agy_cli",
        available=True,
        usage_summary=summary,
    )


@router.post(
    "/providers/local-cli/{preset_id}/enable",
    response_model=ProviderConfigResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def enable_local_cli_provider(
    preset_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> ProviderConfigResponse:
    """One-click detect, sync real models, and enable an official local Coding CLI provider."""
    from ...cloud import policy
    if policy.CLOUD:
        policy.forbidden()
    spec = LOCAL_CLI_BY_PRESET.get(preset_id)
    if spec is None:
        raise WorkspaceError(422, "invalid_input", "未知或暂不支持的本机 CLI。")
    models = await fetch_local_cli_models(preset_id, force_refresh=True)
    with store.transaction(write=True) as conn:
        existing = [
            p for p in list_providers(conn) if p.protocol == "local_cli" and p.preset_id == preset_id
        ]
        if existing:
            return update_provider(
                conn,
                existing[0].id,
                ProviderUpdatePayload(enabled=True, models=models),
            )
        return create_provider(
            conn,
            ProviderCreatePayload(
                preset_id=preset_id,
                name=spec.name,
                protocol="local_cli",
                base_url="",
                api_key="",
                enabled=True,
                models=models,
            ),
        )


@router.post(
    "/providers",
    response_model=ProviderConfigResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
def add_provider(
    payload: ProviderCreatePayload = Body(...),
    store: WorkspaceStore = Depends(get_workspace),
) -> ProviderConfigResponse:
    """Create a new encrypted provider configuration."""
    with store.transaction(write=True) as conn:
        return create_provider(conn, payload)


@router.patch(
    "/providers/{provider_id}",
    response_model=ProviderConfigResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def patch_provider(
    provider_id: str,
    payload: ProviderUpdatePayload = Body(...),
    store: WorkspaceStore = Depends(get_workspace),
) -> ProviderConfigResponse:
    """Update a provider configuration without overwriting existing credentials unless provided."""
    with store.transaction(write=True) as conn:
        return update_provider(conn, provider_id, payload)


@router.delete(
    "/providers/{provider_id}",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def remove_provider(
    provider_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> None:
    """Delete a provider configuration (bound slots are cleanly set to null)."""
    with store.transaction(write=True) as conn:
        delete_provider(conn, provider_id)


def _save_model_catalog(
    store: WorkspaceStore, runtime: ProviderRuntimeConfig, models: list[ProviderModelEntry],
) -> None:
    with store.transaction(write=True) as conn:
        current = get_provider_runtime(conn, runtime.id, require_enabled=False)
        if current != runtime:
            raise WorkspaceError(409, "provider_catalog_changed", "平台配置已更新，请重新同步模型目录。")
        conn.execute(
            "UPDATE provider_configs SET models_json = ? WHERE id = ?",
            (json.dumps([model.model_dump(mode="json") for model in models], ensure_ascii=False), runtime.id),
        )


@router.post(
    "/providers/{provider_id}/test",
    response_model=ProviderTestResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def test_provider(
    provider_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> ProviderTestResponse:
    """Test connectivity and persist the discovered catalog on success."""
    with store.transaction(write=False) as conn:
        runtime = get_provider_runtime(conn, provider_id, require_enabled=False)
    from ...cloud import policy
    if policy.CLOUD and (policy.PERSONAL or runtime.protocol == "local_cli") and not runtime.enabled:
        policy.forbidden()
    result = await test_provider_connection(runtime)
    models = result["models"]
    message = str(result["message"])
    if result["ok"] and models:
        _save_model_catalog(store, runtime, models)
        message = f"连接成功（{result['latency_ms']} ms），已同步 {len(models)} 个模型。"
    return ProviderTestResponse(
        ok=bool(result["ok"]),
        latency_ms=int(result["latency_ms"]),
        model_count=int(result["model_count"]),
        message=message,
        models=models[:40],
    )


@router.get("/providers/{provider_id}/models", response_model=ProviderModelsResponse)
async def get_provider_models(
    provider_id: str,
    refresh: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> ProviderModelsResponse:
    """Return saved or freshly fetched model list for a configured provider."""
    from ...cloud import policy
    policy.catalog_read(refresh)
    with store.transaction(write=False) as conn:
        runtime = get_provider_runtime(conn, provider_id, require_enabled=False)
    if policy.CLOUD:
        if runtime.protocol == "codex_siwc":
            policy.forbidden()
        if runtime.protocol == "local_cli":
            if not (
                policy.is_personal_agy_cli(runtime.preset_id, runtime.protocol, persisted=True)
                and runtime.enabled
            ):
                policy.forbidden()
    if policy.CLOUD and not refresh:
        return ProviderModelsResponse(provider_id=provider_id, models=list(runtime.models))
    if policy.CLOUD and policy.PERSONAL and not runtime.enabled:
        policy.forbidden()
    if not refresh and runtime.models:
        return ProviderModelsResponse(provider_id=provider_id, models=list(runtime.models))
    fetched = await fetch_provider_models(runtime)
    if fetched:
        _save_model_catalog(store, runtime, fetched)
        return ProviderModelsResponse(provider_id=provider_id, models=fetched)
    return ProviderModelsResponse(provider_id=provider_id, models=list(runtime.models))


@router.post(
    "/providers/{provider_id}/models/auto-select",
    response_model=ProviderModelsResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def auto_select_mainstream_models(
    provider_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> ProviderModelsResponse:
    """Auto-enable latest versions of Anthropic/Google/OpenAI/DeepSeek/Qwen models on an aggregator."""
    with store.transaction(write=True) as conn:
        runtime = get_provider_runtime(conn, provider_id, require_enabled=False)
        models = list(runtime.models)
        picked = select_default_enabled_aggregator_models(models)
        updated = [m.model_copy(update={"enabled": m.id in picked}) for m in models]
        updated.sort(key=lambda m: (0 if m.enabled else 1, m.vendor or "zzz", m.display_name.lower()))
        conn.execute(
            "UPDATE provider_configs SET models_json = ? WHERE id = ?",
            (
                json.dumps([m.model_dump(mode="json") for m in updated], ensure_ascii=False),
                provider_id,
            ),
        )
    return ProviderModelsResponse(provider_id=provider_id, models=updated)


@router.get("/providers/slots", response_model=SlotsResponse)
def get_slots(store: WorkspaceStore = Depends(get_workspace)) -> SlotsResponse:
    """Return current capability slot bindings."""
    with store.transaction(write=False) as conn:
        return SlotsResponse(
            slots=list_capability_slots(conn),
            slot_metadata=SLOT_METADATA,
        )


class PlaygroundStreamPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str = Field(min_length=1, max_length=120)
    model: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=12000)
    system_prompt: str | None = Field(default=None, max_length=12000)


_DEFAULT_V4_PLAYGROUND_SYSTEM = """你是 ExamNotebook v4 教学助手。请直接输出自然混排文本（`json_schema=None`）：
1. 普通解释优先用简洁清晰的 Markdown 与 LaTeX 公式（行内 `$...$`，块级 `$$...$$`；金额如 `$100` 请直接写 `$100`）。
2. 当结构化对比、分步脚手架、边界梳理、参数联动图表、随堂测验或结构图确实提升理解时，在需要处穿插 ` ```spec ` 围栏，每行输出一条合法的 RFC 6902 JSONL Patch（`{"op":"add","path":"/root","value":...}`、`{"op":"add","path":"/elements","value":{...}}`、`{"op":"add","path":"/state","value":{...}}`）。
   可用 Level 2 组件：Stack, Grid, Tabs, TabPanel, Accordion, Callout, Timeline, Separator, Chart, DataTable, MetricRow, CoordinatePlot, MermaidDiagram, Slider, NumberInput, Select, Toggle, Button, Formula, Quiz, Flashcards, StepScaffold, BoundaryCard, ClarifyCard。
3. 当需要自定义算法动画、几何变换或 3D 曲面交互演示时，穿插 ` ```widget ` 围栏，按 `<!-- meta {"title":"...","height":340,"libs":["katex"|"echarts"|"three"]} -->` → `<style>...</style>` → HTML → `<script>...</script>` 顺序输出（严禁外网 CDN，可使用 `window.THREE` / `window.echarts` / `window.katex` / `window.StudySandbox`）。"""


@router.post(
    "/playground/stream",
    dependencies=[Depends(verify_workspace_action)],
)
async def stream_playground_v4(
    payload: PlaygroundStreamPayload = Body(...),
    store: WorkspaceStore = Depends(get_workspace),
) -> StreamingResponse:
    """Direct v4 natural-mixed SSE stream for /playground/genui live model verification."""
    with store.transaction(write=False) as conn:
        runtime = get_provider_runtime(conn, payload.provider_id, require_enabled=True)
    model_entry = runtime.find_model(payload.model)
    if runtime.models and (model_entry is None or not model_entry.enabled):
        raise WorkspaceError(
            422,
            "model_selection_invalid",
            f"模型「{runtime.name} · {payload.model}」已停用或不存在，请重新选择模型。",
        )

    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
    started = time.perf_counter()
    first_text_ms: int | None = None

    def _on_delta(chunk: str) -> None:
        nonlocal first_text_ms
        if not chunk:
            return
        if first_text_ms is None:
            first_text_ms = round((time.perf_counter() - started) * 1000)
        queue.put_nowait(("delta", {"text": chunk}))

    async def _producer() -> None:
        try:
            result = await run_hub_completion(
                runtime,
                model=payload.model,
                instructions=(payload.system_prompt or _DEFAULT_V4_PLAYGROUND_SYSTEM).strip(),
                user_prompt=payload.prompt,
                json_schema=None,
                timeout_seconds=180.0,
                on_text_delta=_on_delta,
            )
            queue.put_nowait(
                (
                    "completed",
                    {
                        "provider_id": result.provider_id,
                        "provider_name": result.provider_name,
                        "model": result.model,
                        "elapsed_ms": result.elapsed_ms,
                        "first_text_ms": first_text_ms,
                        "input_tokens": result.input_tokens,
                        "output_tokens": result.output_tokens,
                        "output_text": result.output_text,
                    },
                )
            )
        except WorkspaceError as exc:
            queue.put_nowait(("error", {"code": exc.code, "message": exc.message}))
        except Exception:
            queue.put_nowait(("error", {"code": "provider_unavailable", "message": "真模生成过程中发生异常。"}))
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(_producer())

    async def _sse():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                ev_name, ev_data = item
                yield f"event: {ev_name}\ndata: {json.dumps(ev_data, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(_sse(), media_type="text/event-stream")


@router.put(
    "/providers/slots",
    response_model=SlotsResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def put_slots(
    payload: SlotsUpdatePayload = Body(...),
    store: WorkspaceStore = Depends(get_workspace),
) -> SlotsResponse:
    """Update one or more capability slot bindings."""
    with store.transaction(write=True) as conn:
        updated = save_capability_slots(conn, payload.slots)
    return SlotsResponse(slots=updated, slot_metadata=SLOT_METADATA)
