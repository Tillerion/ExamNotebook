"""Lightweight httpx adapters for OpenAI-Compatible, Anthropic, and Google Gemini protocols."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import httpx

from ..common import WorkspaceError
from ..web_citations import WebCitation
from .web_search import snapshots
from ..knowledge.contracts import ProviderVisualAttachment
from .public_network import PublicAsyncTransport, model_dispatch_check, public_egress_enabled, service_options
from .registry import (
    DIRECT_SEARCH_MODELS,
    requires_reasoning,
    PRESET_BY_ID,
    InputModality,
    OutputModality,
    ProviderModelEntry,
    ProviderRuntimeConfig,
    enrich_model_entry,
    infer_model_vendor,
    is_text_chat_capable,
    is_aggregator_provider,
    select_default_enabled_aggregator_models,
)

DEFAULT_HUB_TRANSPORT: httpx.AsyncBaseTransport | None = None
DEFAULT_MAX_HTTP_ATTEMPTS = 6
_RECIPIENT_CHECK: ContextVar[Callable[[ProviderRuntimeConfig, str], None] | None] = ContextVar(
    "hub_recipient_check", default=None
)


@dataclass
class HttpAttemptBudget:
    """Tracks real outbound HTTP attempts and enforces a hard cap across retry layers."""

    max_attempts: int = DEFAULT_MAX_HTTP_ATTEMPTS
    http_attempts: int = 0
    compat_retries: int = 0
    transient_retries: int = 0
    parent: HttpAttemptBudget | None = None

    def can_attempt(self) -> bool:
        if self.max_attempts > 0 and self.http_attempts >= self.max_attempts:
            return False
        if self.parent is not None and not self.parent.can_attempt():
            return False
        return True

    def record_http(self, *, is_compat_retry: bool = False) -> None:
        if not self.can_attempt():
            raise WorkspaceError(
                503,
                "provider_retry_budget_exhausted",
                f"单次请求已达上游 HTTP 尝试上限（{self.max_attempts} 次），已中止重试以避免重复请求，请检查模型配置后重试。",
            )
        curr: HttpAttemptBudget | None = self
        while curr is not None:
            curr.http_attempts += 1
            if is_compat_retry:
                curr.compat_retries += 1
            curr = curr.parent


_HTTP_ATTEMPT_BUDGET: ContextVar[HttpAttemptBudget | None] = ContextVar(
    "hub_http_attempt_budget", default=None
)


def current_http_attempt_budget() -> HttpAttemptBudget | None:
    return _HTTP_ATTEMPT_BUDGET.get()


@contextmanager
def bind_http_attempt_budget(
    max_attempts: int = DEFAULT_MAX_HTTP_ATTEMPTS,
    *,
    parent: HttpAttemptBudget | None = None,
):
    """Bind a per-operation HTTP attempt budget (chaining automatically to an enclosing tracker)."""
    resolved_parent = parent if parent is not None else _HTTP_ATTEMPT_BUDGET.get()
    budget = HttpAttemptBudget(max_attempts=max_attempts, parent=resolved_parent)
    token = _HTTP_ATTEMPT_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _HTTP_ATTEMPT_BUDGET.reset(token)


@contextmanager
def bind_recipient_check(check: Callable[[ProviderRuntimeConfig, str], None]):
    """Validate the captured config again at dispatch, including protocol-level retries."""
    token = _RECIPIENT_CHECK.set(check)
    try:
        yield
    finally:
        _RECIPIENT_CHECK.reset(token)


def _before_send(cfg: ProviderRuntimeConfig, model: str) -> None:
    check = _RECIPIENT_CHECK.get()
    if check:
        check(cfg, model)


DEFAULT_REQUEST_TIMEOUT_SECONDS = 45.0
DEFAULT_OVERALL_TIMEOUT_SECONDS = 120.0
MAX_SSE_BYTES = 32_000_000
MAX_OUTPUT_TEXT_BYTES = 512_000

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_ANTHROPIC_VERSION = "2023-06-01"


@dataclass(frozen=True, slots=True)
class HubCompletionResult:
    """Normalized completion result returned by any Provider Hub protocol adapter."""

    provider_id: str
    provider_name: str
    model: str
    output_text: str
    elapsed_ms: int
    input_tokens: int | None
    output_tokens: int | None
    reasoning_effort: str | None = None
    finish_reason: str | None = None
    truncated: bool = False
    web_citations: tuple[WebCitation, ...] = ()
    http_attempts: int = 1


class _ModelReferences:
    """Read only structured, public display fields. Never fetch model-suggested URLs."""

    def __init__(self, cfg: ProviderRuntimeConfig, model: str, optional_search: bool):
        entry = cfg.find_model(model)
        self.enabled = optional_search or (entry and entry.web_search_mode == "native")
        self.preset_id = cfg.preset_id
        self.cited: dict[str, dict] = {}
        self.results: dict[str, dict] = {}

    @property
    def rows(self) -> list[dict]:
        # Final annotations identify the URLs actually cited. Earlier tool results
        # can fill display fields, but must not displace those citations.
        if not self.cited:
            return list(self.results.values())
        rows = []
        for url, ref in self.cited.items():
            source = self.results.get(url, {})
            title = ref["title"]
            rows.append({
                "url": url,
                "title": title if title and title != url else source.get("title") or title,
                "snippet": ref["snippet"] or source.get("snippet"),
            })
        return rows

    def _add(self, group: Any, *, results: bool = False) -> None:
        if not isinstance(group, list):
            return
        target = self.results if results else self.cited
        for ref in group[:64]:
            if len(target) >= 64:
                break
            if isinstance(ref, str):
                ref = {"url": ref}
            if not isinstance(ref, dict):
                continue
            item = ref.get("url_citation") or ref.get("web") or ref
            if not isinstance(item, dict):
                continue
            url = item.get("url") or item.get("uri") or item.get("link")
            if not isinstance(url, str) or not url or len(url) > 2048:
                continue
            title = item.get("title") or item.get("site_name") or item.get("media")
            snippet = item.get("cited_text") or item.get("snippet")
            if results and not snippet:
                snippet = item.get("content")
            row = target.setdefault(url, {"url": url, "title": None, "snippet": None})
            if isinstance(title, str) and (not row["title"] or row["title"] == url):
                row["title"] = title
            if isinstance(snippet, str) and not row["snippet"]:
                row["snippet"] = snippet

    def _tool_result(self, call: Any) -> None:
        if not isinstance(call, dict) or call.get("type") not in (None, "deepseek_web_search"):
            return
        if call.get("error") or call.get("status") == "failed":
            raise _search_rejected(self.preset_id)
        self._add(call.get("sources"), results=True)

    def collect(self, block: Any) -> None:
        if not self.enabled or not isinstance(block, dict):
            return
        self._add(block.get("citations"))
        self._add(block.get("annotations"))
        self._add([block.get("citation"), block.get("url_citation")])
        metadata = block.get("groundingMetadata")
        if isinstance(metadata, dict):
            self._add(metadata.get("groundingChunks"))
        info = block.get("search_info")
        if isinstance(info, dict):
            self._add(info.get("search_results"), results=True)
        self._add(block.get("web_search"), results=True)
        self._add(block.get("search_results"), results=True)
        steps = block.get("server_tool_calls")
        if isinstance(steps, list):
            for step in steps[:32]:
                calls = step.get("calls") if isinstance(step, dict) else None
                if isinstance(calls, list):
                    for call in calls[:32]:
                        self._tool_result(call)

    def collect_chat(self, frame: dict) -> None:
        if not self.enabled:
            return
        self.collect(frame)
        choices = frame.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            choice = choices[0]
            self.collect(choice.get("message"))
            self.collect(choice.get("delta"))
            event = choice.get("server_tool_event")
            if isinstance(event, dict) and event.get("type") == "call_completed":
                self._tool_result(event.get("call"))


def _extract_json_payload(raw_text: str) -> str:
    """Strip optional markdown fences or leading/trailing prose around a JSON object."""
    cleaned = raw_text.strip()
    if not cleaned:
        return cleaned
    fence_match = _JSON_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _parse_data_url(data_url: str) -> tuple[str, str]:
    """Parse ``data:image/...;base64,<b64>`` into (mime, base64_data)."""
    header, _, b64 = data_url.partition(",")
    mime = "image/png"
    if header.startswith("data:") and ";" in header:
        mime = header[5:].split(";", 1)[0].strip() or "image/png"
    return mime, b64


def _is_personal_local_ollama(cfg: ProviderRuntimeConfig) -> bool:
    from ...cloud import policy
    return policy.is_personal_ollama(cfg.preset_id, cfg.protocol, cfg.base_url, persisted=True)


def _build_client(
    *,
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None = None,
    allow_local_ollama: bool = False,
) -> httpx.AsyncClient:
    resolved_transport = transport if transport is not None else DEFAULT_HUB_TRANSPORT
    timeout = httpx.Timeout(
        connect=min(15.0, timeout_seconds),
        read=timeout_seconds,
        write=min(30.0, timeout_seconds),
        pool=min(15.0, timeout_seconds),
    )
    kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": False}
    if resolved_transport is not None:
        kwargs["transport"] = resolved_transport
    elif allow_local_ollama:
        from ...cloud import policy
        if policy.CLOUD and policy.PERSONAL:
            kwargs["transport"] = httpx.AsyncHTTPTransport()
            kwargs["trust_env"] = False
        elif public_egress_enabled():
            kwargs.update(service_options(PublicAsyncTransport))
    elif public_egress_enabled():
        kwargs.update(service_options(PublicAsyncTransport))
    check = model_dispatch_check.get()
    if check is not None:
        async def trace(event, _info):
            if event.endswith(".send_request_headers.started"):
                check()

        async def attach(request):
            check()
            request.extensions["trace"] = trace

        kwargs["event_hooks"] = {"request": [attach]}
    return httpx.AsyncClient(**kwargs)


def _map_http_error(status: int, provider_name: str) -> WorkspaceError:
    if status in (401, 403):
        return WorkspaceError(
            401,
            "provider_authorization_required",
            f"模型厂商「{provider_name}」鉴权失败（HTTP {status}），请检查 API Key 或权限。",
        )
    if status == 402:
        return WorkspaceError(
            402,
            "provider_rate_limited",
            f"模型厂商「{provider_name}」账户余额或额度不足（HTTP 402），请充值或切换其他模型。",
        )
    if status == 429:
        return WorkspaceError(
            429,
            "provider_rate_limited",
            f"模型厂商「{provider_name}」触发限流或额度不足（HTTP 429），请稍后重试。",
        )
    if status == 404:
        return WorkspaceError(
            422,
            "model_selection_invalid",
            f"模型厂商「{provider_name}」未找到对应接口或模型（HTTP 404）。",
        )
    if status in (400, 422):
        return WorkspaceError(
            422,
            "model_selection_invalid",
            f"模型厂商「{provider_name}」拒绝了本次请求参数（HTTP {status}），请检查参数并重新选择模型。",
        )
    if status == 504:
        return WorkspaceError(504, "turn_timeout", f"模型厂商「{provider_name}」响应超时。")
    return WorkspaceError(
        503,
        "provider_unavailable",
        f"模型厂商「{provider_name}」服务暂不可用（HTTP {status}）。",
    )


_STRICT_SCHEMA_UNSUPPORTED_KEYS: frozenset[str] = frozenset(
    {
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "default",
        "examples",
        "propertyNames",
        "patternProperties",
    }
)


def strictify_json_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize any JSON Schema for OpenAI Responses / Chat Completions strict mode."""
    cloned = json.loads(json.dumps(dict(schema)))

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        for unsupported in _STRICT_SCHEMA_UNSUPPORTED_KEYS:
            node.pop(unsupported, None)
        if "oneOf" in node:
            one_of = node.pop("oneOf")
            if isinstance(one_of, list) and "anyOf" not in node:
                node["anyOf"] = one_of
        if node.get("type") == "object" or "properties" in node:
            node["additionalProperties"] = False
            props = node.get("properties")
            if isinstance(props, dict):
                node["required"] = list(props.keys())
                for prop_schema in props.values():
                    _walk(prop_schema)
        if "items" in node:
            _walk(node["items"])
        for union_key in ("anyOf", "allOf"):
            branches = node.get(union_key)
            if isinstance(branches, list):
                for br in branches:
                    _walk(br)
        for defs_key in ("$defs", "definitions"):
            defs = node.get(defs_key)
            if isinstance(defs, dict):
                for def_schema in defs.values():
                    _walk(def_schema)

    _walk(cloned)
    return cloned


def _build_schema_reinforced_instructions(
    instructions: str,
    json_schema: Mapping[str, Any] | None,
    *,
    compact_contract_present: bool = False,
) -> str:
    if json_schema is None:
        return instructions
    if compact_contract_present:
        return (
            f"{instructions}\n\n"
            "【严格输出要求】\n"
            "你必须只输出一个合法的 JSON 对象，不要包含 Markdown 代码块围栏（如 ```json）或任何 JSON 之外的解释性前后缀，并严格遵守上述紧凑结构契约。"
        )
    schema_text = json.dumps(json_schema, ensure_ascii=False, separators=(",", ":"))
    if len(schema_text) > 12_000:
        schema_text = schema_text[:12_000]
    return (
        f"{instructions}\n\n"
        "【严格输出要求】\n"
        "你必须只输出一个合法的 JSON 对象，不要包含 Markdown 代码块围栏（如 ```json）或任何 JSON 之外的解释性前后缀，严格符合以下 JSON Schema：\n"
        f"{schema_text}"
    )


def _build_openai_messages(
    *,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]] = (),
    visual_attachments: Sequence[ProviderVisualAttachment] = (),
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": instructions}]
    for item in history_messages:
        role = item.get("role", "user")
        content = item.get("content", "")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})

    if visual_attachments:
        parts: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for att in visual_attachments:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": att.data_url, "detail": "auto"},
                }
            )
        messages.append({"role": "user", "content": parts})
    else:
        messages.append({"role": "user", "content": user_prompt})
    return messages


def _supports_openai_strict_json_schema(cfg: ProviderRuntimeConfig) -> bool:
    return cfg.preset_id in ("openai", "openrouter", "xai", "fireworks", "together")


def _sanitize_generation_params(
    generation_params: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Normalize optional generation parameters (temperature, top_p, top_k, max_tokens)."""
    if not isinstance(generation_params, Mapping):
        return {}
    out: dict[str, Any] = {}
    temp = generation_params.get("temperature")
    if isinstance(temp, (int, float)) and not isinstance(temp, bool):
        out["temperature"] = max(0.0, min(2.0, round(float(temp), 3)))
    top_p = generation_params.get("top_p")
    if isinstance(top_p, (int, float)) and not isinstance(top_p, bool) and top_p > 0:
        out["top_p"] = max(0.01, min(1.0, round(float(top_p), 3)))
    top_k = generation_params.get("top_k")
    if isinstance(top_k, (int, float)) and not isinstance(top_k, bool) and top_k >= 1:
        out["top_k"] = max(1, min(200, int(top_k)))
    max_tok = generation_params.get("max_tokens")
    if isinstance(max_tok, (int, float)) and not isinstance(max_tok, bool) and max_tok >= 256:
        out["max_tokens"] = max(256, min(131072, int(max_tok)))
    return out


def _provider_stream_interrupted() -> WorkspaceError:
    return WorkspaceError(
        502,
        "provider_stream_interrupted",
        "模型回复在完成前中断，本次回答未保存，请重试。",
    )


def _provider_stream_corrupt(provider_name: str) -> WorkspaceError:
    return WorkspaceError(
        502,
        "provider_stream_interrupted",
        f"模型厂商「{provider_name}」流式返回包含无法解析的损坏数据帧，为避免保存残缺内容已中止本次生成，请重试。",
    )


def _provider_content_filtered(provider_name: str, reason: str) -> WorkspaceError:
    return WorkspaceError(
        502,
        "provider_content_filtered",
        f"模型厂商「{provider_name}」因内容安全策略中止了输出（{reason}），未将残缺内容保存为完成结果，请调整提问或更换模型。",
    )


def _provider_abnormal_stop(provider_name: str, reason: str) -> WorkspaceError:
    return WorkspaceError(
        502,
        "provider_stream_interrupted",
        f"模型厂商「{provider_name}」以异常状态提前结束输出（{reason}），未将残缺内容保存为完成结果，请重试或更换模型。",
    )


def _raise_provider_inband_error(
    cfg: ProviderRuntimeConfig,
    err_obj: Any,
    *,
    optional_search: bool = False,
) -> None:
    if optional_search and _SEARCH_ERROR.search(str(err_obj)):
        raise _search_rejected(cfg.preset_id)
    if not isinstance(err_obj, dict):
        err_obj = {}
    raw_code = err_obj.get("code")
    raw_type = str(err_obj.get("type") or "").strip().lower()
    if raw_code in ("invalid_api_key", "authentication_error", "unauthorized") or raw_type == "authentication_error":
        raise _map_http_error(401, cfg.name)
    if raw_type == "rate_limit_error":
        raise _map_http_error(429, cfg.name)
    if raw_type == "overloaded_error":
        raise _map_http_error(503, cfg.name)
    if isinstance(raw_code, int) and 400 <= raw_code < 600:
        raise _map_http_error(raw_code, cfg.name)
    if isinstance(raw_code, str) and raw_code.isdigit() and 400 <= int(raw_code) < 600:
        raise _map_http_error(int(raw_code), cfg.name)
    raise WorkspaceError(
        502,
        "provider_unavailable",
        f"模型厂商「{cfg.name}」在流式输出过程中返回了异常错误，已中止本次生成，请重试或更换模型。",
    )


_OPENAI_FILTER_REASONS = frozenset({"content_filter", "safety", "sensitive"})
_OPENAI_ABNORMAL_STOP_REASONS = frozenset({"tool_calls", "function_call", "error", "failed", "cancelled", "recitation"})
_ANTHROPIC_FILTER_REASONS = frozenset({"refusal", "content_filter", "safety"})
_ANTHROPIC_ABNORMAL_STOP_REASONS = frozenset({"tool_use", "pause_turn", "error", "model_context_window_exceeded"})
_GEMINI_FILTER_REASONS = frozenset(
    {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY", "RECITATION"}
)
_GEMINI_ABNORMAL_STOP_REASONS = frozenset(
    {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "LANGUAGE", "OTHER"}
)


def _check_abnormal_finish_reason(provider_name: str, protocol: str, reason: str | None) -> None:
    if not reason:
        return
    clean = reason.strip()
    if not clean:
        return
    if protocol == "openai_compat":
        low = clean.lower()
        if low in _OPENAI_FILTER_REASONS:
            raise _provider_content_filtered(provider_name, clean)
        if low in _OPENAI_ABNORMAL_STOP_REASONS:
            raise _provider_abnormal_stop(provider_name, clean)
    elif protocol == "anthropic":
        low = clean.lower()
        if low in _ANTHROPIC_FILTER_REASONS:
            raise _provider_content_filtered(provider_name, clean)
        if low in _ANTHROPIC_ABNORMAL_STOP_REASONS:
            raise _provider_abnormal_stop(provider_name, clean)
    elif protocol == "gemini":
        up = clean.upper()
        if up in _GEMINI_FILTER_REASONS:
            raise _provider_content_filtered(provider_name, clean)
        if up in _GEMINI_ABNORMAL_STOP_REASONS:
            raise _provider_abnormal_stop(provider_name, clean)


def _chat_search_params(preset_id: str) -> dict[str, Any]:
    if preset_id == "qwen":
        return {"enable_search": True, "search_options": {"enable_source": True, "search_strategy": "turbo"}}
    if preset_id == "zhipu":
        return {"tools": [{"type": "web_search", "web_search": {"enable": True, "search_result": True}}]}
    if preset_id == "deepseek":
        return {"tools": [{"type": "deepseek_web_search", "name": "deepseek_web_search"}]}
    if preset_id == "volcengine":
        return {"web_search_options": {}}
    return {"web_search_options": {"search_context_size": "medium"}}


def _search_rejected(preset_id: str) -> WorkspaceError:
    service = "豆包搜索 Custom 版" if preset_id == "volcengine" else "搜索服务"
    return WorkspaceError(
        502, "web_search_failed",
        f"厂商未能执行本轮联网请求。请确认模型支持联网，并在控制台检查是否已开通{service}，或关闭联网后重试。",
    )


_SEARCH_ERROR = re.compile(
    r"web[\s_-]*search|enable_search|search_options|search_strategy|enable_source|search_result|"
    r"联网|搜索|组件.*未开通|未开通.*组件|\btools?\b|unsupported[\s_-]*tool|"
    r"component[\s_-]*not[\s_-]*(?:activated|enabled|subscribed)", re.I,
)


async def _error_hint(response: httpx.Response) -> str:
    # Inspect a bounded prefix locally. Never put provider messages into an error or log.
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data.extend(chunk[:8192 - len(data)])
        if len(data) >= 8192:
            break
    try:
        return json.dumps(json.loads(data), ensure_ascii=False)
    except ValueError:
        return data.decode("utf-8", errors="replace")


async def _run_openai_compat(
    cfg: ProviderRuntimeConfig,
    *,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]],
    json_schema: Mapping[str, Any] | None,
    schema_name: str,
    reasoning_effort: str | None,
    visual_attachments: Sequence[ProviderVisualAttachment],
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None,
    on_text_delta: Callable[[str], None] | None,
    on_thinking_delta: Callable[[str], None] | None = None,
    generation_params: Mapping[str, Any] | None = None,
    enforce_token_cap: bool = False,
    optional_search: bool = False,
    execution_plan: Any = None,
) -> HubCompletionResult:
    from ..forge.execution_plan import resolve_unplanned_hub_token_budget

    started = time.monotonic()
    references = _ModelReferences(cfg, model, optional_search)
    url = f"{cfg.base_url.rstrip('/')}/chat/completions"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    if cfg.preset_id == "openrouter":
        headers["X-Title"] = "ExamNotebook"

    use_strict = json_schema is not None and (
        bool(execution_plan.supports_strict_json_schema)
        if execution_plan is not None
        else _supports_openai_strict_json_schema(cfg)
    )
    compact_contract = bool(getattr(execution_plan, "compact_schema_contract", False))
    effective_instructions = (
        instructions
        if use_strict
        else _build_schema_reinforced_instructions(
            instructions,
            json_schema,
            compact_contract_present=compact_contract,
        )
    )
    messages = _build_openai_messages(
        instructions=effective_instructions,
        user_prompt=user_prompt,
        history_messages=history_messages,
        visual_attachments=visual_attachments,
    )

    def _apply_reasoning_params(body: dict[str, Any], include_reasoning: bool) -> str | None:
        if not include_reasoning or not reasoning_effort:
            return None
        eff = reasoning_effort.strip().lower()
        if eff in ("", "auto", "default"):
            return None
        pid = (cfg.preset_id or "").strip().lower()
        model_l = (model or "").lower()
        if pid == "openrouter":
            # Saved turns and non-chat callers can still request the old off option.
            if eff in ("off", "none") and requires_reasoning(model_l):
                eff = "low"
            if eff in ("off", "none"):
                body["reasoning"] = {"enabled": False}
                return "off"
            if eff == "on":
                body["reasoning"] = {"enabled": True}
                return "on"
            if eff in ("minimal", "low", "medium", "high", "xhigh"):
                mapped = eff
                body["reasoning"] = {"effort": mapped}
                return mapped
        elif pid in ("openai", "xai"):
            if eff in ("low", "medium", "high", "xhigh"):
                body["reasoning_effort"] = eff
                return eff
        elif pid in ("qwen", "qwen_coding", "siliconflow"):
            if eff in ("off", "none"):
                body["enable_thinking"] = False
                return "off"
            if eff == "on":
                body["enable_thinking"] = True
                return "on"
            if eff in ("low", "medium", "high", "xhigh"):
                budget_map = {"low": 2048, "medium": 6144, "high": 12288, "xhigh": 16384}
                body["enable_thinking"] = True
                body["thinking_budget"] = budget_map[eff]
                return eff
        elif pid in ("zhipu", "zhipu_coding"):
            is_always_thinking_zhipu = "flashx" in model_l
            if is_always_thinking_zhipu:
                if eff in ("off", "none", "low"):
                    body["reasoning_effort"] = "low"
                    return "low"
                if eff in ("on", "medium", "high"):
                    body["reasoning_effort"] = "high"
                    return "high"
                if eff == "xhigh":
                    body["reasoning_effort"] = "max"
                    return "xhigh"
                return None
            if eff in ("off", "none"):
                body["thinking"] = {"type": "disabled"}
                return "off"
            if eff in ("on", "low", "medium", "high", "xhigh"):
                body["thinking"] = {"type": "enabled"}
                return "on"
        elif pid in ("deepseek", "volcengine", "volcengine_coding"):
            if any(tok in model_l for tok in ("deepseek-reasoner", "deepseek-r1")):
                return None
            if eff in ("off", "none"):
                body["thinking"] = {"type": "disabled"}
                return "off"
            if eff in ("on", "low", "medium", "high", "xhigh"):
                body["thinking"] = {"type": "enabled"}
                # Direct DeepSeek/Volcengine only supports binary on/off thinking toggle
                return "on"
        else:
            # Generic / custom OpenAI-compat / local endpoints: try standard reasoning_effort safely
            # (automatic HTTP 400 downgrade will strip it if unsupported by the upstream server)
            if eff in ("low", "medium", "high", "xhigh"):
                body["reasoning_effort"] = eff
                return eff
            if eff in ("off", "none"):
                body["enable_thinking"] = False
                return "off"
        return None

    clean_gen = _sanitize_generation_params(generation_params)
    plan_hard_cap: int | None = None
    if execution_plan is not None and getattr(execution_plan, "can_enforce_max_output_tokens", True):
        raw_plan_cap = getattr(execution_plan, "max_output_tokens", None)
        if isinstance(raw_plan_cap, int) and raw_plan_cap >= 256:
            plan_hard_cap = raw_plan_cap
    token_cap = plan_hard_cap if plan_hard_cap is not None else (
        clean_gen.get("max_tokens") if enforce_token_cap else None
    )

    def _apply_sampling_params(body: dict[str, Any], include_sampling: bool) -> bool:
        pid = (cfg.preset_id or "").strip().lower()
        model_l = (model or "").lower()
        forbids_temp = pid in ("openai", "openrouter") and any(
            tok in model_l for tok in ("o1", "o3", "o4", "gpt-5", "gpt-6")
        )
        limit_field = (
            getattr(execution_plan, "output_limit_field", None)
            if execution_plan is not None
            else None
        ) or ("max_completion_tokens" if forbids_temp else "max_tokens")
        if limit_field == "maxOutputTokens":
            limit_field = "max_tokens"
        # Planned & chat hard limits are not optional sampling controls; preserve them on every retry.
        if token_cap is not None:
            body[limit_field] = token_cap
            plan_think_budget = getattr(execution_plan, "thinking_budget_tokens", None) if execution_plan is not None else None
            if body.get("enable_thinking") is True and isinstance(plan_think_budget, int) and plan_think_budget > 0:
                body["thinking_budget"] = min(plan_think_budget, max(1024, token_cap - 1024))
            elif body.get("thinking_budget", 0) >= token_cap:
                body["thinking_budget"] = token_cap // 2
        if not include_sampling:
            return False
        if execution_plan is not None:
            # Adapter only translates ExecutionPlan: apply optional sampling knobs without altering budget.
            applied = False
            if not forbids_temp:
                if "temperature" in clean_gen:
                    body["temperature"] = clean_gen["temperature"]
                    applied = True
                if "top_p" in clean_gen:
                    body["top_p"] = clean_gen["top_p"]
                    applied = True
            if "top_k" in clean_gen and pid in (
                "openrouter",
                "qwen",
                "qwen_coding",
                "siliconflow",
                "ollama",
                "lmstudio",
                "vllm",
                "custom",
            ):
                body["top_k"] = clean_gen["top_k"]
                applied = True
            return applied
        thinking_shared_budget = (
            (isinstance(body.get("thinking"), dict) and body["thinking"].get("type") == "enabled")
            or (
                pid == "openrouter"
                and isinstance(body.get("reasoning"), dict)
                and body["reasoning"].get("enabled") is not False
            )
            or any(tok in model_l for tok in ("deepseek-reasoner", "deepseek-r1"))
        )
        qwen_thinking_active = body.get("enable_thinking") is True
        applied = False
        if clean_gen:
            if not forbids_temp:
                if "temperature" in clean_gen:
                    body["temperature"] = clean_gen["temperature"]
                    applied = True
                if "top_p" in clean_gen:
                    body["top_p"] = clean_gen["top_p"]
                    applied = True
            if "top_k" in clean_gen and pid in (
                "openrouter",
                "qwen",
                "qwen_coding",
                "siliconflow",
                "ollama",
                "lmstudio",
                "vllm",
                "custom",
            ):
                body["top_k"] = clean_gen["top_k"]
                applied = True
        if token_cap is not None:
            return applied
        fallback_max = resolve_unplanned_hub_token_budget(
            preset_id=pid,
            protocol="openai_compat",
            model=model,
            req_max_tokens=clean_gen.get("max_tokens") if clean_gen else None,
            thinking_shared_budget=thinking_shared_budget,
            qwen_thinking_active=qwen_thinking_active,
            qwen_thinking_budget=body.get("thinking_budget"),
        )
        if fallback_max is not None:
            body[limit_field] = fallback_max
            applied = True
        return applied

    def _build_body(
        strict_mode: bool,
        use_json_object: bool,
        include_reasoning: bool = True,
        include_sampling: bool = True,
    ) -> tuple[dict[str, Any], str | None, bool]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        if optional_search:
            body.update(_chat_search_params(cfg.preset_id))
        if cfg.preset_id in ("openai", "openrouter", "deepseek", "qwen", "siliconflow"):
            body["stream_options"] = {"include_usage": True}
        if json_schema is not None:
            if strict_mode:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_name,
                        "strict": True,
                        "schema": strictify_json_schema(json_schema),
                    },
                }
            elif use_json_object:
                body["response_format"] = {"type": "json_object"}
        sent_effort = _apply_reasoning_params(body, include_reasoning)
        sent_sampling = _apply_sampling_params(body, include_sampling)
        return body, sent_effort, sent_sampling

    thinking_chars_seen = 0
    last_finish_reason: str | None = None

    def _raise_inband_error(err_obj: Any) -> None:
        _raise_provider_inband_error(cfg, err_obj, optional_search=optional_search)

    def _check_frame(frame: dict, *, error_event: bool = False) -> None:
        if error_event or frame.get("error") is not None or frame.get("type") == "error":
            _raise_inband_error(frame.get("error") or frame)
        choices = frame.get("choices")
        if choices and isinstance(choices[0], dict):
            choice = choices[0]
            for block in (choice, choice.get("delta"), choice.get("message")):
                if isinstance(block, dict) and block.get("error") is not None:
                    _raise_inband_error(block["error"])
            if choice.get("finish_reason") == "error":
                _raise_inband_error({})
        references.collect_chat(frame)

    budget = current_http_attempt_budget() or HttpAttemptBudget(max_attempts=DEFAULT_MAX_HTTP_ATTEMPTS)
    local_http_attempts = 0

    async def _send(body: dict[str, Any], *, is_compat_retry: bool = False) -> tuple[int, str, int | None, int | None]:
        nonlocal thinking_chars_seen, last_finish_reason, omit_stream_options, local_http_attempts
        thinking_chars_seen = 0
        last_finish_reason = None
        chunks: list[str] = []
        total_bytes = 0
        input_tokens: int | None = None
        output_tokens: int | None = None
        async with _build_client(
            timeout_seconds=timeout_seconds,
            transport=transport,
            allow_local_ollama=_is_personal_local_ollama(cfg),
        ) as client:
            _before_send(cfg, model)
            from ..forge.quiz_budget import check_wire
            check_wire(body, execution_plan, cfg, model)
            budget.record_http(is_compat_retry=is_compat_retry)
            local_http_attempts += 1
            async with client.stream("POST", url, headers=headers, json=body) as resp:
                if resp.status_code != 200:
                    if resp.status_code in (400, 403, 422) and (
                        optional_search or (resp.status_code == 400 and "stream_options" in body)
                    ):
                        hint = await _error_hint(resp)
                        if optional_search and _SEARCH_ERROR.search(hint):
                            raise _search_rejected(cfg.preset_id)
                        if resp.status_code == 400 and "stream_options" in body and "stream_options" in hint.lower():
                            omit_stream_options = True
                    return resp.status_code, "", None, None
                ctype = (resp.headers.get("content-type") or "").lower()
                if "text/event-stream" not in ctype:
                    raw_body = await resp.aread()
                    parsed = json.loads(raw_body.decode("utf-8"))
                    _check_frame(parsed)
                    choices = parsed.get("choices") or []
                    if choices and isinstance(choices[0], dict):
                        fr = choices[0].get("finish_reason")
                        if isinstance(fr, str) and fr:
                            last_finish_reason = fr
                    msg = (choices[0].get("message") or choices[0].get("delta") or {}) if choices else {}
                    r_text = msg.get("reasoning_content") or msg.get("reasoning") or ""
                    if isinstance(r_text, str) and r_text:
                        thinking_chars_seen += len(r_text)
                        if on_thinking_delta is not None:
                            on_thinking_delta(r_text)
                    text = msg.get("content") or ""
                    usage = parsed.get("usage") or {}
                    in_tok = usage.get("prompt_tokens")
                    out_tok = usage.get("completion_tokens")
                    if text and on_text_delta is not None:
                        on_text_delta(text)
                    return 200, text, in_tok, out_tok

                error_event = False
                async for line in resp.aiter_lines():
                    total_bytes += len(line.encode("utf-8", errors="ignore"))
                    if total_bytes > MAX_SSE_BYTES:
                        raise WorkspaceError(502, "invalid_provider_answer", "模型流式响应体积超出上限。")
                    stripped = line.strip()
                    if not stripped:
                        error_event = False
                        continue
                    if stripped.startswith("event:"):
                        error_event = stripped[6:].strip() == "error"
                        continue
                    if not stripped.startswith("data:"):
                        continue
                    data_str = stripped[5:].strip()
                    if not data_str:
                        continue
                    if data_str == "[DONE]":
                        if error_event:
                            _raise_inband_error({})
                        break
                    try:
                        event_obj = json.loads(data_str)
                    except ValueError:
                        if error_event:
                            _raise_inband_error(data_str)
                        raise _provider_stream_corrupt(cfg.name) from None
                    if not isinstance(event_obj, dict):
                        if error_event:
                            _raise_inband_error(event_obj)
                        raise _provider_stream_corrupt(cfg.name)
                    _check_frame(event_obj, error_event=error_event)
                    usage = event_obj.get("usage")
                    if isinstance(usage, dict):
                        if isinstance(usage.get("prompt_tokens"), int):
                            input_tokens = usage["prompt_tokens"]
                        if isinstance(usage.get("completion_tokens"), int):
                            output_tokens = usage["completion_tokens"]
                    choices = event_obj.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    if isinstance(choices[0], dict):
                        fr = choices[0].get("finish_reason")
                        if isinstance(fr, str) and fr:
                            last_finish_reason = fr
                    delta = choices[0].get("delta") or choices[0].get("message")
                    if not isinstance(delta, dict):
                        continue
                    r_piece = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(r_piece, str) and r_piece:
                        thinking_chars_seen += len(r_piece)
                        if on_thinking_delta is not None:
                            on_thinking_delta(r_piece)
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        chunks.append(piece)
                        if on_text_delta is not None:
                            on_text_delta(piece)
                else:
                    if last_finish_reason is None:
                        raise _provider_stream_interrupted()
                return 200, "".join(chunks), input_tokens, output_tokens

    omit_stream_options = False

    async def _execute_once(
        body: dict[str, Any], *, is_compat_retry: bool = False
    ) -> tuple[int, str, int | None, int | None]:
        if omit_stream_options:
            body.pop("stream_options", None)
        result = await _send(body, is_compat_retry=is_compat_retry)
        if omit_stream_options and "stream_options" in body and budget.can_attempt():
            body.pop("stream_options")
            return await _send(body, is_compat_retry=True)
        return result

    effective_reasoning_effort: str | None = None
    try:
        req_body, sent_effort, sent_sampling = _build_body(
            use_strict, json_schema is not None and not use_strict, True, True
        )
        effective_reasoning_effort = sent_effort
        status, raw_text, in_tok, out_tok = await _execute_once(req_body)
        # First downgrade strict json_schema -> json_object while preserving user reasoning & sampling
        if status == 400 and json_schema is not None and use_strict and budget.can_attempt():
            messages[0]["content"] = _build_schema_reinforced_instructions(
                instructions, json_schema, compact_contract_present=compact_contract
            )
            req_body, sent_effort, sent_sampling = _build_body(False, True, True, True)
            effective_reasoning_effort = sent_effort
            status, raw_text, in_tok, out_tok = await _execute_once(req_body, is_compat_retry=True)
        # Graceful downgrade if endpoint rejects custom sampling params (e.g., top_k or temp in thinking mode)
        if status == 400 and sent_sampling and budget.can_attempt():
            req_body, sent_effort, _ = _build_body(
                False if (json_schema is not None and use_strict) else use_strict,
                json_schema is not None,
                True,
                False,
            )
            effective_reasoning_effort = sent_effort
            status, raw_text, in_tok, out_tok = await _execute_once(req_body, is_compat_retry=True)
        # Graceful downgrade if endpoint rejects custom reasoning effort params
        if status == 400 and sent_effort is not None and budget.can_attempt():
            if (cfg.preset_id or "").strip().lower() in ("zhipu", "zhipu_coding") and sent_effort == "off":
                effective_reasoning_effort = "low"
                req_body, _, _ = _build_body(
                    False if (json_schema is not None and use_strict) else use_strict,
                    json_schema is not None,
                    False,
                    False,
                )
                req_body["reasoning_effort"] = "low"
                status, raw_text, in_tok, out_tok = await _execute_once(req_body, is_compat_retry=True)
            if status == 400 and budget.can_attempt():
                effective_reasoning_effort = None
                req_body, _, _ = _build_body(
                    False if (json_schema is not None and use_strict) else use_strict,
                    json_schema is not None,
                    False,
                    False,
                )
                status, raw_text, in_tok, out_tok = await _execute_once(req_body, is_compat_retry=True)
        # Final downgrade: drop response_format entirely when schema is rejected
        if status == 400 and json_schema is not None and budget.can_attempt():
            messages[0]["content"] = _build_schema_reinforced_instructions(
                instructions, json_schema, compact_contract_present=compact_contract
            )
            effective_reasoning_effort = None
            req_body, _, _ = _build_body(False, False, False, False)
            status, raw_text, in_tok, out_tok = await _execute_once(req_body, is_compat_retry=True)
    except WorkspaceError as err:
        setattr(err, "http_attempts", local_http_attempts)
        raise
    except httpx.TimeoutException:
        err = WorkspaceError(504, "turn_timeout", f"模型厂商「{cfg.name}」请求超时，请重试。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        err = WorkspaceError(502, "invalid_provider_answer", "模型厂商返回了无效响应。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None
    except (httpx.HTTPError, httpx.InvalidURL):
        err = WorkspaceError(503, "provider_unavailable", f"无法连接到模型厂商「{cfg.name}」。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None

    if status != 200:
        err = _map_http_error(status, cfg.name)
        setattr(err, "http_attempts", local_http_attempts)
        raise err

    _check_abnormal_finish_reason(cfg.name, "openai_compat", last_finish_reason)
    final_text = _extract_json_payload(raw_text) if json_schema is not None else raw_text.strip()
    is_truncated = last_finish_reason == "length"
    if not final_text:
        if thinking_chars_seen > 0:
            raise WorkspaceError(
                502,
                "invalid_provider_answer",
                f"模型厂商「{cfg.name}」在深度思考阶段耗尽了输出额度，未返回正文内容；请调低思考档位或重试。",
            )
        if is_truncated:
            raise WorkspaceError(
                502,
                "invalid_provider_answer",
                f"模型厂商「{cfg.name}」生成阶段达到输出长度上限，未返回正文内容；请精简要求或提高最大输出上限后重试。",
            )
        raise WorkspaceError(502, "invalid_provider_answer", f"模型厂商「{cfg.name}」未返回有效内容。")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    return HubCompletionResult(
        provider_id=cfg.id,
        provider_name=cfg.name,
        model=model,
        output_text=final_text,
        web_citations=tuple(snapshots(references.rows, cfg.api_key)),
        elapsed_ms=elapsed_ms,
        input_tokens=in_tok,
        output_tokens=out_tok,
        reasoning_effort=effective_reasoning_effort,
        finish_reason=last_finish_reason,
        truncated=is_truncated,
        http_attempts=max(1, local_http_attempts),
    )


async def _run_anthropic(
    cfg: ProviderRuntimeConfig,
    *,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]],
    json_schema: Mapping[str, Any] | None,
    reasoning_effort: str | None,
    visual_attachments: Sequence[ProviderVisualAttachment],
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None,
    on_text_delta: Callable[[str], None] | None,
    on_thinking_delta: Callable[[str], None] | None = None,
    generation_params: Mapping[str, Any] | None = None,
    enforce_token_cap: bool = False,
    optional_search: bool = False,
    execution_plan: Any = None,
) -> HubCompletionResult:
    from ..forge.execution_plan import resolve_unplanned_hub_token_budget

    started = time.monotonic()
    references = _ModelReferences(cfg, model, optional_search)
    url = f"{cfg.base_url.rstrip('/')}/messages"
    headers = {
        "Content-Type": "application/json",
        "x-api-key": cfg.api_key,
        "anthropic-version": _ANTHROPIC_VERSION,
    }
    compact_contract = bool(getattr(execution_plan, "compact_schema_contract", False))
    system_text = _build_schema_reinforced_instructions(
        instructions, json_schema, compact_contract_present=compact_contract
    )
    messages: list[dict[str, Any]] = []
    for item in history_messages:
        role = item.get("role", "user")
        content = item.get("content", "")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})

    if visual_attachments:
        blocks: list[dict[str, Any]] = []
        for att in visual_attachments:
            mime, b64 = _parse_data_url(att.data_url)
            blocks.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": mime, "data": b64},
                }
            )
        blocks.append({"type": "text", "text": user_prompt})
        messages.append({"role": "user", "content": blocks})
    else:
        messages.append({"role": "user", "content": user_prompt})

    clean_gen = _sanitize_generation_params(generation_params)
    plan_hard_cap: int | None = None
    if execution_plan is not None and getattr(execution_plan, "can_enforce_max_output_tokens", True):
        raw_plan_cap = getattr(execution_plan, "max_output_tokens", None)
        if isinstance(raw_plan_cap, int) and raw_plan_cap >= 256:
            plan_hard_cap = raw_plan_cap
    token_cap = plan_hard_cap if plan_hard_cap is not None else (
        clean_gen.get("max_tokens") if enforce_token_cap else None
    )

    def _build_anthropic_body(
        include_thinking: bool, include_sampling: bool = True
    ) -> tuple[dict[str, Any], str | None, bool]:
        b: dict[str, Any] = {
            "model": model,
            "max_tokens": int(token_cap if token_cap is not None else (clean_gen.get("max_tokens") or 8192)),
            "system": system_text,
            "messages": messages,
            "stream": True,
        }
        if optional_search:
            b["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}]
        eff_l = (reasoning_effort or "").strip().lower()
        sent_effort: str | None = None
        thinking_active = False
        if include_thinking and eff_l in ("low", "medium", "high", "xhigh"):
            model_l = (model or "").lower()
            is_adaptive_claude = any(
                ver in model_l for ver in ("4-6", "4.6", "4-7", "4.7", "4.8", "4-8", "4-9", "4.9", "claude-5", "opus-5", "sonnet-5")
            )
            if is_adaptive_claude:
                mapped_eff = "max" if eff_l == "xhigh" else eff_l
                b["thinking"] = {"type": "adaptive"}
                b["output_config"] = {"effort": mapped_eff}
                if token_cap is None:
                    b["max_tokens"] = int(
                        resolve_unplanned_hub_token_budget(
                            preset_id=cfg.preset_id,
                            protocol="anthropic",
                            model=model,
                            req_max_tokens=b["max_tokens"],
                            thinking_shared_budget=True,
                            anthropic_adaptive=True,
                        )
                        or b["max_tokens"]
                    )
                sent_effort = eff_l
                thinking_active = True
            else:
                plan_tb = getattr(execution_plan, "thinking_budget_tokens", None) if execution_plan is not None else None
                anth_budget = (
                    int(plan_tb)
                    if isinstance(plan_tb, int) and plan_tb >= 1024
                    else {"low": 2048, "medium": 6144, "high": 12288, "xhigh": 16384}[eff_l]
                )
                if token_cap is None:
                    b["max_tokens"] = int(
                        resolve_unplanned_hub_token_budget(
                            preset_id=cfg.preset_id,
                            protocol="anthropic",
                            model=model,
                            req_max_tokens=b["max_tokens"],
                            thinking_shared_budget=True,
                            anthropic_thinking_budget=anth_budget,
                        )
                        or b["max_tokens"]
                    )
                else:
                    anth_budget = min(anth_budget, token_cap - 1)
                    if anth_budget < 1024:
                        raise WorkspaceError(422, "invalid_input", "当前输出上限不足以开启深度思考，请提高上限或关闭思考。")
                b["thinking"] = {"type": "enabled", "budget_tokens": anth_budget}
                sent_effort = eff_l
                thinking_active = True
        sent_sampling = False
        # Anthropic forbids custom temperature/top_p/top_k when extended thinking is enabled
        if include_sampling and clean_gen and not thinking_active:
            if "temperature" in clean_gen:
                b["temperature"] = min(1.0, clean_gen["temperature"])
                sent_sampling = True
            if "top_p" in clean_gen and "temperature" not in b:
                b["top_p"] = clean_gen["top_p"]
                sent_sampling = True
            if "top_k" in clean_gen:
                b["top_k"] = clean_gen["top_k"]
                sent_sampling = True
        return b, sent_effort, sent_sampling

    thinking_chars_seen = 0
    anth_stop_reason: str | None = None
    budget = current_http_attempt_budget() or HttpAttemptBudget(max_attempts=DEFAULT_MAX_HTTP_ATTEMPTS)
    local_http_attempts = 0

    async def _execute_anthropic_once(
        req_body: dict[str, Any], *, is_compat_retry: bool = False
    ) -> tuple[int, str, int | None, int | None]:
        nonlocal thinking_chars_seen, anth_stop_reason, local_http_attempts
        thinking_chars_seen = 0
        anth_stop_reason = None
        loc_chunks: list[str] = []
        in_tok: int | None = None
        out_tok: int | None = None
        total_b = 0
        async with _build_client(timeout_seconds=timeout_seconds, transport=transport) as client:
            _before_send(cfg, model)
            from ..forge.quiz_budget import check_wire
            check_wire(req_body, execution_plan, cfg, model)
            budget.record_http(is_compat_retry=is_compat_retry)
            local_http_attempts += 1
            async with client.stream("POST", url, headers=headers, json=req_body) as resp:
                if resp.status_code != 200:
                    return resp.status_code, "", None, None
                ctype = (resp.headers.get("content-type") or "").lower()
                if "text/event-stream" not in ctype:
                    parsed = json.loads((await resp.aread()).decode("utf-8"))
                    if not isinstance(parsed, dict):
                        raise _provider_stream_corrupt(cfg.name)
                    if parsed.get("type") == "error" or parsed.get("error") is not None:
                        _raise_provider_inband_error(cfg, parsed.get("error") or parsed, optional_search=optional_search)
                    sr = parsed.get("stop_reason")
                    if isinstance(sr, str) and sr:
                        anth_stop_reason = sr
                    for blk in parsed.get("content") or []:
                        references.collect(blk)
                        if isinstance(blk, dict) and blk.get("type") == "thinking":
                            t_txt = blk.get("thinking") or ""
                            if t_txt:
                                thinking_chars_seen += len(t_txt)
                                if on_thinking_delta is not None:
                                    on_thinking_delta(t_txt)
                        elif isinstance(blk, dict) and blk.get("type") == "text":
                            txt = blk.get("text") or ""
                            loc_chunks.append(txt)
                            if txt and on_text_delta is not None:
                                on_text_delta(txt)
                    usage = parsed.get("usage") or {}
                    in_tok = usage.get("input_tokens")
                    out_tok = usage.get("output_tokens")
                else:
                    error_event = False
                    async for line in resp.aiter_lines():
                        total_b += len(line.encode("utf-8", errors="ignore"))
                        if total_b > MAX_SSE_BYTES:
                            raise WorkspaceError(502, "invalid_provider_answer", "模型流式响应体积超出上限。")
                        stripped = line.strip()
                        if not stripped:
                            error_event = False
                            continue
                        if stripped.startswith("event:"):
                            error_event = stripped[6:].strip() == "error"
                            continue
                        if not stripped.startswith("data:"):
                            continue
                        data_str = stripped[5:].strip()
                        if not data_str:
                            continue
                        if data_str == "[DONE]":
                            if error_event:
                                _raise_provider_inband_error(cfg, {}, optional_search=optional_search)
                            continue
                        try:
                            event_obj = json.loads(data_str)
                        except ValueError:
                            if error_event:
                                _raise_provider_inband_error(cfg, data_str, optional_search=optional_search)
                            raise _provider_stream_corrupt(cfg.name) from None
                        if not isinstance(event_obj, dict):
                            if error_event:
                                _raise_provider_inband_error(cfg, event_obj, optional_search=optional_search)
                            raise _provider_stream_corrupt(cfg.name)
                        etype = event_obj.get("type")
                        if error_event or etype == "error" or event_obj.get("error") is not None:
                            _raise_provider_inband_error(
                                cfg, event_obj.get("error") or event_obj, optional_search=optional_search
                            )
                        references.collect(event_obj.get("delta") or {})
                        references.collect(event_obj.get("content_block") or {})
                        if etype == "message_stop":
                            break
                        if etype == "message_start":
                            usage = (event_obj.get("message") or {}).get("usage") or {}
                            if isinstance(usage.get("input_tokens"), int):
                                in_tok = usage["input_tokens"]
                        elif etype == "message_delta":
                            delta_obj = event_obj.get("delta") or {}
                            sr = delta_obj.get("stop_reason")
                            if isinstance(sr, str) and sr:
                                anth_stop_reason = sr
                            usage = event_obj.get("usage") or {}
                            if isinstance(usage.get("output_tokens"), int):
                                out_tok = usage["output_tokens"]
                        elif etype == "content_block_delta":
                            delta = event_obj.get("delta") or {}
                            if delta.get("type") == "thinking_delta":
                                t_piece = delta.get("thinking") or ""
                                if t_piece:
                                    thinking_chars_seen += len(t_piece)
                                    if on_thinking_delta is not None:
                                        on_thinking_delta(t_piece)
                            elif delta.get("type") == "text_delta":
                                piece = delta.get("text") or ""
                                if piece:
                                    loc_chunks.append(piece)
                                    if on_text_delta is not None:
                                        on_text_delta(piece)
                    else:
                        if anth_stop_reason is None:
                            raise _provider_stream_interrupted()
        return 200, "".join(loc_chunks), in_tok, out_tok

    effective_effort: str | None = None
    try:
        req_body, sent_effort, sent_sampling = _build_anthropic_body(True, True)
        effective_effort = sent_effort
        status, raw_text, input_tokens, output_tokens = await _execute_anthropic_once(req_body)
        if status == 400 and sent_sampling and budget.can_attempt():
            req_body, sent_effort, _ = _build_anthropic_body(True, False)
            effective_effort = sent_effort
            status, raw_text, input_tokens, output_tokens = await _execute_anthropic_once(
                req_body, is_compat_retry=True
            )
        if status == 400 and sent_effort is not None and budget.can_attempt():
            effective_effort = None
            req_body, _, _ = _build_anthropic_body(False, False)
            status, raw_text, input_tokens, output_tokens = await _execute_anthropic_once(
                req_body, is_compat_retry=True
            )
    except WorkspaceError as err:
        setattr(err, "http_attempts", local_http_attempts)
        raise
    except httpx.TimeoutException:
        err = WorkspaceError(504, "turn_timeout", f"模型厂商「{cfg.name}」请求超时，请重试。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        err = WorkspaceError(502, "invalid_provider_answer", "模型厂商返回了无效响应。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None
    except (httpx.HTTPError, httpx.InvalidURL):
        err = WorkspaceError(503, "provider_unavailable", f"无法连接到模型厂商「{cfg.name}」。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None

    if status != 200:
        err = _map_http_error(status, cfg.name)
        setattr(err, "http_attempts", local_http_attempts)
        raise err

    _check_abnormal_finish_reason(cfg.name, "anthropic", anth_stop_reason)
    final_text = _extract_json_payload(raw_text) if json_schema is not None else raw_text.strip()
    anth_truncated = anth_stop_reason == "max_tokens"
    if not final_text:
        if thinking_chars_seen > 0:
            raise WorkspaceError(
                502,
                "invalid_provider_answer",
                f"模型厂商「{cfg.name}」在深度思考阶段耗尽了输出额度，未返回正文内容；请调低思考档位或重试。",
            )
        if anth_truncated:
            raise WorkspaceError(
                502,
                "invalid_provider_answer",
                f"模型厂商「{cfg.name}」生成阶段达到输出长度上限，未返回正文内容；请精简要求或重试。",
            )
        raise WorkspaceError(502, "invalid_provider_answer", f"模型厂商「{cfg.name}」未返回有效内容。")
    return HubCompletionResult(
        provider_id=cfg.id,
        provider_name=cfg.name,
        model=model,
        output_text=final_text,
        web_citations=tuple(snapshots(references.rows, cfg.api_key)),
        elapsed_ms=int((time.monotonic() - started) * 1000),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reasoning_effort=effective_effort,
        finish_reason=anth_stop_reason,
        truncated=anth_truncated,
        http_attempts=max(1, local_http_attempts),
    )


async def _run_gemini(
    cfg: ProviderRuntimeConfig,
    *,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]],
    json_schema: Mapping[str, Any] | None,
    reasoning_effort: str | None,
    visual_attachments: Sequence[ProviderVisualAttachment],
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None,
    on_text_delta: Callable[[str], None] | None,
    on_thinking_delta: Callable[[str], None] | None = None,
    generation_params: Mapping[str, Any] | None = None,
    enforce_token_cap: bool = False,
    optional_search: bool = False,
    execution_plan: Any = None,
) -> HubCompletionResult:
    from ..forge.execution_plan import resolve_unplanned_hub_token_budget

    started = time.monotonic()
    references = _ModelReferences(cfg, model, optional_search)
    model_path = model if model.startswith("models/") else f"models/{model}"
    url = f"{cfg.base_url.rstrip('/')}/{model_path}:streamGenerateContent?alt=sse"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": cfg.api_key,
    }
    compact_contract = bool(getattr(execution_plan, "compact_schema_contract", False))
    system_text = _build_schema_reinforced_instructions(
        instructions, json_schema, compact_contract_present=compact_contract
    )
    contents: list[dict[str, Any]] = []
    for item in history_messages:
        role = "model" if item.get("role") == "assistant" else "user"
        content = item.get("content", "")
        if content:
            contents.append({"role": role, "parts": [{"text": content}]})

    user_parts: list[dict[str, Any]] = []
    for att in visual_attachments:
        mime, b64 = _parse_data_url(att.data_url)
        user_parts.append({"inlineData": {"mimeType": mime, "data": b64}})
    user_parts.append({"text": user_prompt})
    contents.append({"role": "user", "parts": user_parts})

    clean_gen = _sanitize_generation_params(generation_params)
    plan_hard_cap: int | None = None
    if execution_plan is not None and getattr(execution_plan, "can_enforce_max_output_tokens", True):
        raw_plan_cap = getattr(execution_plan, "max_output_tokens", None)
        if isinstance(raw_plan_cap, int) and raw_plan_cap >= 256:
            plan_hard_cap = raw_plan_cap
    token_cap = plan_hard_cap if plan_hard_cap is not None else (
        clean_gen.get("max_tokens") if enforce_token_cap else None
    )

    def _build_gemini_body(
        include_thinking: bool, include_sampling: bool = True
    ) -> tuple[dict[str, Any], str | None, bool]:
        gen_config: dict[str, Any] = {}
        if json_schema is not None:
            gen_config["responseMimeType"] = "application/json"
        sent_sampling = False
        if include_sampling and clean_gen:
            if "temperature" in clean_gen:
                gen_config["temperature"] = clean_gen["temperature"]
                sent_sampling = True
            if "top_p" in clean_gen:
                gen_config["topP"] = clean_gen["top_p"]
                sent_sampling = True
            if "top_k" in clean_gen:
                gen_config["topK"] = clean_gen["top_k"]
                sent_sampling = True
            if token_cap is None and "max_tokens" in clean_gen:
                gen_config["maxOutputTokens"] = clean_gen["max_tokens"]
                sent_sampling = True
        eff_g = (reasoning_effort or "").strip().lower()
        sent_effort: str | None = None
        if include_thinking and eff_g:
            model_l = (model or "").lower()
            is_gemini_3 = "gemini-3" in model_l
            is_g30_flash = bool(re.search(r"gemini-3(?:\.0|-0)?-flash", model_l))
            is_g30_pro = bool(re.search(r"gemini-3(?:\.0|-0)?-pro", model_l))
            is_pro = "pro" in model_l
            if is_gemini_3:
                if is_g30_flash:
                    if eff_g in ("minimal", "off", "none"):
                        gen_config["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
                        sent_effort = "minimal"
                    elif eff_g in ("low", "medium", "high", "xhigh"):
                        norm = "high" if eff_g == "xhigh" else eff_g
                        gen_config["thinkingConfig"] = {"thinkingLevel": norm.upper()}
                        sent_effort = norm
                elif is_g30_pro:
                    # gemini-3-pro / gemini-3-pro-preview officially accepts LOW or HIGH only
                    if eff_g == "low":
                        gen_config["thinkingConfig"] = {"thinkingLevel": "LOW"}
                        sent_effort = "low"
                    elif eff_g in ("medium", "high", "xhigh"):
                        gen_config["thinkingConfig"] = {"thinkingLevel": "HIGH"}
                        sent_effort = "high"
                else:
                    # gemini-3.1-pro, gemini-3.8-flash, etc.: LOW / MEDIUM / HIGH only (no MINIMAL)
                    if eff_g in ("low", "medium", "high", "xhigh"):
                        norm = "high" if eff_g == "xhigh" else eff_g
                        gen_config["thinkingConfig"] = {"thinkingLevel": norm.upper()}
                        sent_effort = norm
            else:
                if eff_g in ("off", "none") and not ("gemini-2.5" in model_l and is_pro):
                    gen_config["thinkingConfig"] = {"thinkingBudget": 0}
                    sent_effort = "off"
                elif eff_g in ("low", "medium", "high", "xhigh"):
                    budget_map = {"low": 1024, "medium": 4096, "high": 8192, "xhigh": 16384}
                    gen_config["thinkingConfig"] = {"thinkingBudget": budget_map[eff_g]}
                    sent_effort = eff_g
        if token_cap is not None:
            gen_config["maxOutputTokens"] = token_cap
            thinking = gen_config.get("thinkingConfig", {})
            plan_tb = getattr(execution_plan, "thinking_budget_tokens", None) if execution_plan is not None else None
            if isinstance(plan_tb, int) and plan_tb > 0 and "thinkingBudget" in thinking:
                thinking["thinkingBudget"] = min(plan_tb, max(512, token_cap - 512))
            elif thinking.get("thinkingBudget", 0) >= token_cap:
                thinking["thinkingBudget"] = token_cap // 2
        elif sent_effort not in (None, "off") and "maxOutputTokens" in gen_config:
            fb = resolve_unplanned_hub_token_budget(
                preset_id=cfg.preset_id,
                protocol="gemini",
                model=model,
                req_max_tokens=int(gen_config["maxOutputTokens"]),
                thinking_shared_budget=True,
                gemini_thinking_active=True,
            )
            if fb is not None:
                gen_config["maxOutputTokens"] = fb
        b: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_text}]},
            "contents": contents,
        }
        if optional_search:
            b["tools"] = [{"google_search": {}}]
        if gen_config:
            b["generationConfig"] = gen_config
        return b, sent_effort, sent_sampling

    thinking_chars_seen = 0
    gem_finish_reason: str | None = None
    budget = current_http_attempt_budget() or HttpAttemptBudget(max_attempts=DEFAULT_MAX_HTTP_ATTEMPTS)
    local_http_attempts = 0

    async def _execute_gemini_once(
        req_body: dict[str, Any], *, is_compat_retry: bool = False
    ) -> tuple[int, str, int | None, int | None]:
        nonlocal thinking_chars_seen, gem_finish_reason, local_http_attempts
        thinking_chars_seen = 0
        gem_finish_reason = None
        loc_chunks: list[str] = []
        in_tok: int | None = None
        out_tok: int | None = None
        total_b = 0
        async with _build_client(timeout_seconds=timeout_seconds, transport=transport) as client:
            _before_send(cfg, model)
            from ..forge.quiz_budget import check_wire
            check_wire(req_body, execution_plan, cfg, model)
            budget.record_http(is_compat_retry=is_compat_retry)
            local_http_attempts += 1
            async with client.stream("POST", url, headers=headers, json=req_body) as resp:
                if resp.status_code != 200:
                    return resp.status_code, "", None, None
                ctype = (resp.headers.get("content-type") or "").lower()
                if "text/event-stream" not in ctype:
                    parsed = json.loads((await resp.aread()).decode("utf-8"))
                    items = parsed if isinstance(parsed, list) else [parsed]
                    for entry in items:
                        if not isinstance(entry, dict):
                            raise _provider_stream_corrupt(cfg.name)
                        if entry.get("error") is not None:
                            _raise_provider_inband_error(cfg, entry["error"], optional_search=optional_search)
                        pfb = entry.get("promptFeedback")
                        if isinstance(pfb, dict) and pfb.get("blockReason"):
                            raise _provider_content_filtered(cfg.name, str(pfb["blockReason"]))
                        cands = entry.get("candidates") or []
                        if cands:
                            references.collect(cands[0])
                            gfr = cands[0].get("finishReason")
                            if isinstance(gfr, str) and gfr:
                                gem_finish_reason = gfr
                            parts = (cands[0].get("content") or {}).get("parts") or []
                            for part in parts:
                                txt = part.get("text")
                                if isinstance(txt, str) and txt:
                                    if part.get("thought"):
                                        thinking_chars_seen += len(txt)
                                        if on_thinking_delta is not None:
                                            on_thinking_delta(txt)
                                    else:
                                        loc_chunks.append(txt)
                                        if on_text_delta is not None:
                                            on_text_delta(txt)
                        usage = entry.get("usageMetadata") or {}
                        if isinstance(usage.get("promptTokenCount"), int):
                            in_tok = usage["promptTokenCount"]
                        if isinstance(usage.get("candidatesTokenCount"), int):
                            out_tok = usage["candidatesTokenCount"]
                else:
                    error_event = False
                    async for line in resp.aiter_lines():
                        total_b += len(line.encode("utf-8", errors="ignore"))
                        if total_b > MAX_SSE_BYTES:
                            raise WorkspaceError(502, "invalid_provider_answer", "模型流式响应体积超出上限。")
                        stripped = line.strip()
                        if not stripped:
                            error_event = False
                            continue
                        if stripped.startswith("event:"):
                            error_event = stripped[6:].strip() == "error"
                            continue
                        if not stripped.startswith("data:"):
                            continue
                        data_str = stripped[5:].strip()
                        if not data_str:
                            continue
                        if data_str == "[DONE]":
                            if error_event:
                                _raise_provider_inband_error(cfg, {}, optional_search=optional_search)
                            if loc_chunks:
                                break
                            continue
                        try:
                            event_obj = json.loads(data_str)
                        except ValueError:
                            if error_event:
                                _raise_provider_inband_error(cfg, data_str, optional_search=optional_search)
                            raise _provider_stream_corrupt(cfg.name) from None
                        if not isinstance(event_obj, dict):
                            if error_event:
                                _raise_provider_inband_error(cfg, event_obj, optional_search=optional_search)
                            raise _provider_stream_corrupt(cfg.name)
                        if error_event or event_obj.get("error") is not None:
                            _raise_provider_inband_error(
                                cfg, event_obj.get("error") or event_obj, optional_search=optional_search
                            )
                        pfb = event_obj.get("promptFeedback")
                        if isinstance(pfb, dict) and pfb.get("blockReason"):
                            raise _provider_content_filtered(cfg.name, str(pfb["blockReason"]))
                        usage = event_obj.get("usageMetadata") or {}
                        if isinstance(usage.get("promptTokenCount"), int):
                            in_tok = usage["promptTokenCount"]
                        if isinstance(usage.get("candidatesTokenCount"), int):
                            out_tok = usage["candidatesTokenCount"]
                        cands = event_obj.get("candidates") or []
                        if not cands:
                            continue
                        references.collect(cands[0])
                        gfr = cands[0].get("finishReason")
                        if isinstance(gfr, str) and gfr.strip() and gfr != "FINISH_REASON_UNSPECIFIED":
                            gem_finish_reason = gfr
                        parts = (cands[0].get("content") or {}).get("parts") or []
                        for part in parts:
                            txt = part.get("text")
                            if isinstance(txt, str) and txt:
                                if part.get("thought"):
                                    thinking_chars_seen += len(txt)
                                    if on_thinking_delta is not None:
                                        on_thinking_delta(txt)
                                else:
                                    loc_chunks.append(txt)
                                    if on_text_delta is not None:
                                        on_text_delta(txt)
                    else:
                        if gem_finish_reason is None:
                            raise _provider_stream_interrupted()
        return 200, "".join(loc_chunks), in_tok, out_tok

    effective_effort: str | None = None
    try:
        req_body, sent_effort, sent_sampling = _build_gemini_body(True, True)
        effective_effort = sent_effort
        status, raw_text, input_tokens, output_tokens = await _execute_gemini_once(req_body)
        if status == 400 and sent_sampling and budget.can_attempt():
            req_body, sent_effort, _ = _build_gemini_body(True, False)
            effective_effort = sent_effort
            status, raw_text, input_tokens, output_tokens = await _execute_gemini_once(
                req_body, is_compat_retry=True
            )
        if status == 400 and sent_effort is not None and budget.can_attempt():
            effective_effort = None
            req_body, _, _ = _build_gemini_body(False, False)
            status, raw_text, input_tokens, output_tokens = await _execute_gemini_once(
                req_body, is_compat_retry=True
            )
    except WorkspaceError as err:
        setattr(err, "http_attempts", local_http_attempts)
        raise
    except httpx.TimeoutException:
        err = WorkspaceError(504, "turn_timeout", f"模型厂商「{cfg.name}」请求超时，请重试。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        err = WorkspaceError(502, "invalid_provider_answer", "模型厂商返回了无效响应。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None
    except (httpx.HTTPError, httpx.InvalidURL):
        err = WorkspaceError(503, "provider_unavailable", f"无法连接到模型厂商「{cfg.name}」。")
        setattr(err, "http_attempts", local_http_attempts)
        raise err from None

    if status != 200:
        err = _map_http_error(status, cfg.name)
        setattr(err, "http_attempts", local_http_attempts)
        raise err

    _check_abnormal_finish_reason(cfg.name, "gemini", gem_finish_reason)
    final_text = _extract_json_payload(raw_text) if json_schema is not None else raw_text.strip()
    gem_truncated = gem_finish_reason == "MAX_TOKENS"
    if not final_text:
        if thinking_chars_seen > 0:
            raise WorkspaceError(
                502,
                "invalid_provider_answer",
                f"模型厂商「{cfg.name}」在深度思考阶段耗尽了输出额度，未返回正文内容；请调低思考档位或重试。",
            )
        if gem_truncated:
            raise WorkspaceError(
                502,
                "invalid_provider_answer",
                f"模型厂商「{cfg.name}」生成阶段达到输出长度上限，未返回正文内容；请精简要求或重试。",
            )
        raise WorkspaceError(502, "invalid_provider_answer", f"模型厂商「{cfg.name}」未返回有效内容。")
    return HubCompletionResult(
        provider_id=cfg.id,
        provider_name=cfg.name,
        model=model,
        output_text=final_text,
        web_citations=tuple(snapshots(references.rows, cfg.api_key)),
        elapsed_ms=int((time.monotonic() - started) * 1000),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reasoning_effort=effective_effort,
        finish_reason=gem_finish_reason,
        truncated=gem_truncated,
        http_attempts=max(1, local_http_attempts),
    )


async def run_hub_completion(
    cfg: ProviderRuntimeConfig,
    *,
    model: str,
    instructions: str,
    user_prompt: str,
    history_messages: Sequence[Mapping[str, str]] = (),
    json_schema: Mapping[str, Any] | None = None,
    schema_name: str = "examnotebook_answer",
    reasoning_effort: str | None = None,
    visual_attachments: Sequence[ProviderVisualAttachment] = (),
    timeout_seconds: float = DEFAULT_OVERALL_TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
    on_text_delta: Callable[[str], None] | None = None,
    on_thinking_delta: Callable[[str], None] | None = None,
    timing_out: dict[str, float] | None = None,
    generation_params: Mapping[str, Any] | None = None,
    enforce_token_cap: bool = False,
    optional_search: bool = False,
    execution_plan: Any = None,
) -> HubCompletionResult:
    """Execute a streaming or structured completion against any Provider Hub protocol."""
    from ...cloud import policy
    policy.check_model(cfg, model, optional_search)
    if (reasoning_effort or "").strip().lower() in ("", "auto", "default"):
        reasoning_effort = None
    if not cfg.enabled:
        err = WorkspaceError(503, "provider_unavailable", f"模型厂商「{cfg.name}」当前已禁用。")
        setattr(err, "http_attempts", 0)
        raise err
    model_entry = cfg.find_model(model)
    if model_entry is not None and not model_entry.enabled:
        err = WorkspaceError(
            422,
            "model_selection_invalid",
            f"模型「{cfg.name} · {model}」已停用，请先重新启用或切换其他模型。",
        )
        setattr(err, "http_attempts", 0)
        raise err
    preset = PRESET_BY_ID.get(cfg.preset_id)
    requires_key = preset.requires_api_key if preset is not None else True
    if requires_key and not cfg.api_key:
        err = WorkspaceError(
            401,
            "provider_authorization_required",
            f"模型厂商「{cfg.name}」尚未配置 API Key，请先在「设置 → 模型与厂商」中填写。",
        )
        setattr(err, "http_attempts", 0)
        raise err

    effective_delta_cb = on_text_delta
    effective_thinking_cb = on_thinking_delta
    if timing_out is not None:
        timing_out["t_upstream_request_sent"] = time.perf_counter()

        def _timed_delta(piece: str) -> None:
            if piece and "t_upstream_first_text" not in timing_out:
                timing_out["t_upstream_first_text"] = time.perf_counter()
            if on_text_delta is not None:
                on_text_delta(piece)

        def _timed_thinking(piece: str) -> None:
            if piece and "t_upstream_first_thinking" not in timing_out:
                timing_out["t_upstream_first_thinking"] = time.perf_counter()
            if on_thinking_delta is not None:
                on_thinking_delta(piece)

        effective_delta_cb = _timed_delta
        effective_thinking_cb = _timed_thinking if on_thinking_delta is not None else None

    if cfg.protocol == "openai_compat":
        return await _run_openai_compat(
            cfg,
            model=model,
            instructions=instructions,
            user_prompt=user_prompt,
            history_messages=history_messages,
            json_schema=json_schema,
            schema_name=schema_name,
            reasoning_effort=reasoning_effort,
            visual_attachments=visual_attachments,
            timeout_seconds=timeout_seconds,
            transport=transport,
            on_text_delta=effective_delta_cb,
            on_thinking_delta=effective_thinking_cb,
            generation_params=generation_params,
            enforce_token_cap=enforce_token_cap,
            optional_search=optional_search,
            execution_plan=execution_plan,
        )
    if cfg.protocol == "anthropic":
        return await _run_anthropic(
            cfg,
            model=model,
            instructions=instructions,
            user_prompt=user_prompt,
            history_messages=history_messages,
            json_schema=json_schema,
            reasoning_effort=reasoning_effort,
            visual_attachments=visual_attachments,
            timeout_seconds=timeout_seconds,
            transport=transport,
            on_text_delta=effective_delta_cb,
            on_thinking_delta=effective_thinking_cb,
            generation_params=generation_params,
            enforce_token_cap=enforce_token_cap,
            optional_search=optional_search,
            execution_plan=execution_plan,
        )
    if cfg.protocol == "gemini":
        return await _run_gemini(
            cfg,
            model=model,
            instructions=instructions,
            user_prompt=user_prompt,
            history_messages=history_messages,
            json_schema=json_schema,
            reasoning_effort=reasoning_effort,
            visual_attachments=visual_attachments,
            timeout_seconds=timeout_seconds,
            transport=transport,
            on_text_delta=effective_delta_cb,
            on_thinking_delta=effective_thinking_cb,
            generation_params=generation_params,
            enforce_token_cap=enforce_token_cap,
            optional_search=optional_search,
            execution_plan=execution_plan,
        )
    if cfg.protocol == "local_cli":
        from .local_cli import run_local_cli_completion

        _before_send(cfg, model)
        cli_res = await run_local_cli_completion(
            cfg,
            execution_plan=execution_plan,
            model=model,
            instructions=instructions,
            user_prompt=user_prompt,
            history_messages=history_messages,
            json_schema=json_schema,
            reasoning_effort=reasoning_effort,
            visual_attachments=visual_attachments,
            timeout_seconds=timeout_seconds,
            on_text_delta=effective_delta_cb,
            on_thinking_delta=effective_thinking_cb,
        )
        return HubCompletionResult(
            provider_id=cfg.id,
            provider_name=cfg.name,
            model=str(cli_res.get("model") or model),
            output_text=str(cli_res["output_text"]),
            elapsed_ms=int(cli_res.get("latency_ms") or cli_res.get("elapsed_ms") or 0),
            input_tokens=cli_res.get("input_tokens"),
            output_tokens=cli_res.get("output_tokens"),
            reasoning_effort=reasoning_effort,
        )
    raise WorkspaceError(422, "invalid_input", f"不支持的厂商协议：{cfg.protocol}。")


async def run_hub_embeddings(
    cfg: ProviderRuntimeConfig,
    *,
    model: str,
    texts: Sequence[str],
    timeout_seconds: float = 30.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[list[float]]:
    """Compute vector embeddings via OpenAI-Compatible or Gemini embedding endpoints."""
    from ...cloud import policy
    policy.check_model(cfg, model)
    if not texts:
        return []
    if not cfg.enabled:
        raise WorkspaceError(503, "provider_unavailable", f"向量厂商「{cfg.name}」已禁用。")
    model_entry = cfg.find_model(model)
    if model_entry is not None and not model_entry.enabled:
        raise WorkspaceError(
            422,
            "model_selection_invalid",
            f"向量模型「{cfg.name} · {model}」已停用，请先重新启用或切换其他模型。",
        )
    cleaned = [t[:2_000] for t in texts]

    try:
        async with _build_client(
            timeout_seconds=timeout_seconds,
            transport=transport,
            allow_local_ollama=_is_personal_local_ollama(cfg),
        ) as client:
            if cfg.protocol == "openai_compat":
                url = f"{cfg.base_url.rstrip('/')}/embeddings"
                headers = {"Content-Type": "application/json"}
                if cfg.api_key:
                    headers["Authorization"] = f"Bearer {cfg.api_key}"
                resp = await client.post(
                    url,
                    headers=headers,
                    json={"model": model, "input": cleaned},
                )
                if resp.status_code != 200:
                    raise _map_http_error(resp.status_code, cfg.name)
                payload = resp.json()
                data = payload.get("data") or []
                data_sorted = sorted(data, key=lambda item: int(item.get("index", 0)))
                return [list(item["embedding"]) for item in data_sorted]

            if cfg.protocol == "gemini":
                model_path = model if model.startswith("models/") else f"models/{model}"
                url = f"{cfg.base_url.rstrip('/')}/{model_path}:batchEmbedContents"
                headers = {
                    "Content-Type": "application/json",
                    "x-goog-api-key": cfg.api_key,
                }
                reqs = [
                    {"model": model_path, "content": {"parts": [{"text": text}]}}
                    for text in cleaned
                ]
                resp = await client.post(url, headers=headers, json={"requests": reqs})
                if resp.status_code != 200:
                    raise _map_http_error(resp.status_code, cfg.name)
                payload = resp.json()
                embeddings = payload.get("embeddings") or []
                return [list(item["values"]) for item in embeddings]

            raise WorkspaceError(422, "invalid_input", f"协议 {cfg.protocol} 暂不支持 Embedding 接口。")
    except WorkspaceError:
        raise
    except httpx.TimeoutException:
        raise WorkspaceError(504, "turn_timeout", f"向量厂商「{cfg.name}」请求超时。") from None
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        raise WorkspaceError(502, "invalid_provider_answer", "模型厂商返回了无效响应。") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise WorkspaceError(503, "provider_unavailable", "向量接口连接失败。") from None


def _parse_openrouter_or_openai_model_item(
    item: dict[str, Any],
    *,
    preset_id: str,
) -> ProviderModelEntry | None:
    mid = item.get("id")
    if not isinstance(mid, str) or not mid.strip():
        return None
    mid = mid.strip()
    if len(mid) > 120:
        return None
    display_name = (str(item.get("name") or item.get("display_name") or mid).strip() or mid)[:160]

    in_mods: list[InputModality] = ["text"]
    out_mods: list[OutputModality] = ["text"]

    arch = item.get("architecture")
    if isinstance(arch, dict):
        raw_in = arch.get("input_modalities")
        if isinstance(raw_in, list) and raw_in:
            parsed_in: list[InputModality] = []
            for mod in raw_in:
                m_str = str(mod or "").strip().lower()
                if m_str == "file":
                    m_str = "pdf"
                if m_str in ("text", "image", "audio", "video", "pdf") and m_str not in parsed_in:
                    parsed_in.append(m_str)  # type: ignore[arg-type]
            if parsed_in:
                in_mods = parsed_in
        raw_out = arch.get("output_modalities")
        if isinstance(raw_out, list) and raw_out:
            parsed_out: list[OutputModality] = []
            for mod in raw_out:
                m_str = str(mod or "").strip().lower()
                if m_str in ("text", "image", "audio", "video") and m_str not in parsed_out:
                    parsed_out.append(m_str)  # type: ignore[arg-type]
            out_mods = parsed_out or ["unknown"]
        else:
            modality_str = str(arch.get("modality") or "").lower()
            if "->" in modality_str:
                lhs, rhs = modality_str.split("->", 1)
                parsed_in = [
                    m for m in ("text", "image", "audio", "video") if m in lhs
                ]  # type: ignore[misc]
                parsed_out = [
                    m for m in ("text", "image", "audio", "video") if m in rhs
                ]  # type: ignore[misc]
                if parsed_in:
                    in_mods = parsed_in  # type: ignore[assignment]
                if parsed_out:
                    out_mods = parsed_out  # type: ignore[assignment]

    supported_params = {
        str(p).strip().lower()
        for p in (item.get("supported_parameters") or [])
        if isinstance(p, str)
    }
    lower = f"{mid} {display_name}".lower()

    supports_vision = "image" in in_mods or any(
        tok in lower for tok in ("vl", "vision", "4o", "4.1", "gemini-2", "gemini-3", "claude-3", "claude-4", "claude-sonnet-4", "claude-opus-4", "pixtral", "gpt-5")
    )
    if supports_vision and "image" not in in_mods:
        in_mods.append("image")

    supports_reasoning = bool(
        supported_params & {"reasoning", "include_reasoning", "reasoning_effort", "enable_thinking", "thinking_budget"}
    ) or any(
        tok in lower
        for tok in (
            "reasoner",
            "r1",
            "qwq",
            "qvq",
            "qwen3",
            "qwen-3",
            "o1",
            "o3",
            "o4",
            "gpt-5",
            "gpt-6",
            "thinking",
            "deepseek-v3.1",
            "deepseek-v3.2",
            "deepseek-v3-",
            "deepseek-v4",
            "v4-pro",
            "v4.1",
            "glm-4.5",
            "glm-4.6",
            "glm-4.7",
            "glm-5",
            "kimi-k2",
            "minimax-m1",
            "hunyuan-t1",
            "gemini-2.5",
            "gemini-3",
            "claude-3.7",
            "claude-4",
            "claude-sonnet-4",
            "claude-opus-4",
        )
    )
    supports_tools = bool(supported_params & {"tools", "tool_choice"})
    search_fields: dict[str, bool] = {}
    if preset_id not in DIRECT_SEARCH_MODELS:
        search_fields["supports_web_search"] = bool(supported_params & {"web_search_options"}) or (
            "sonar" in lower or "search" in lower or ":online" in lower
        )
    supports_structured = (
        True
        if not supported_params
        else bool(supported_params & {"structured_outputs", "response_format"})
    )

    ctx_raw = item.get("context_length") or item.get("context_window")
    context_window = int(ctx_raw) if isinstance(ctx_raw, (int, float)) and ctx_raw > 0 else None

    pricing = item.get("pricing")
    is_free = mid.lower().endswith(":free") or "(free)" in display_name.lower()
    if isinstance(pricing, dict):
        p_in = str(pricing.get("prompt") or "").strip()
        p_out = str(pricing.get("completion") or "").strip()
        if p_in in ("0", "0.0") and p_out in ("0", "0.0"):
            is_free = True

    return enrich_model_entry(
        ProviderModelEntry(
            id=mid,
            display_name=display_name,
            enabled=True,
            vendor=infer_model_vendor(mid, preset_id),
            input_modalities=in_mods,
            output_modalities=out_mods,
            catalog_api="models",
            supports_vision=supports_vision,
            supports_reasoning=supports_reasoning,
            supports_tools=supports_tools,
            **search_fields,
            is_free=is_free,
            supports_structured_outputs=supports_structured,
            context_window=context_window,
            slots=[],
        ),
        provider_preset_id=preset_id,
    )


async def _catalog_page(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    params: dict[str, str],
    list_field: str,
    provider: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    response = await client.get(url, headers=headers, params=params)
    if response.status_code != 200:
        original = _map_http_error(response.status_code, provider)
        raise WorkspaceError(original.status, original.code, f"同步「{provider}」模型目录失败（HTTP {response.status_code}）。")
    body = response.json()
    rows = body.get(list_field)
    if not isinstance(rows, list):
        raise ValueError("Missing model catalog")
    return body, [row for row in rows if isinstance(row, dict)]


async def fetch_provider_models(
    cfg: ProviderRuntimeConfig,
    *,
    timeout_seconds: float = 15.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[ProviderModelEntry]:
    """Fetch available models from a provider's list-models endpoint with full modality & vendor metadata."""
    from ...cloud import policy
    ollama_ok = _is_personal_local_ollama(cfg)
    agy_ok = policy.is_personal_agy_cli(cfg.preset_id, cfg.protocol, persisted=True)
    policy.provider(cfg.protocol, cfg.base_url, preset_id=cfg.preset_id, persisted=True)
    if policy.CLOUD and (policy.PERSONAL or cfg.protocol == "local_cli") and not cfg.enabled:
        policy.forbidden()
    if policy.CLOUD and not cfg.api_key and not ollama_ok and not agy_ok:
        policy.forbidden()
    if cfg.protocol == "local_cli":
        from .local_cli import fetch_local_cli_models

        return await fetch_local_cli_models(
            cfg.preset_id, force_refresh=True, timeout_seconds=timeout_seconds
        )
    preset = PRESET_BY_ID.get(cfg.preset_id)
    existing_by_id = {m.id: m for m in cfg.models}
    preset_by_id = {m.id: m for m in (preset.default_models if preset else ())}

    discovered: list[ProviderModelEntry] = []
    try:
        async with _build_client(
            timeout_seconds=timeout_seconds,
            transport=transport,
            allow_local_ollama=ollama_ok,
        ) as client:
            base_url = cfg.base_url.rstrip("/")
            url = f"{base_url}/models"
            if cfg.protocol == "openai_compat":
                official_openrouter = httpx.URL(base_url).host in {"openrouter.ai", "eu.openrouter.ai"}
                headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
                params = {"output_modalities": "all"} if official_openrouter else {}
                _, rows = await _catalog_page(client, url, headers, params, "data", cfg.name)
                by_id = {}
                for item in rows:
                    entry = _parse_openrouter_or_openai_model_item(item, preset_id=cfg.preset_id)
                    if entry is not None:
                        by_id[entry.id] = entry
                if official_openrouter:
                    _, images = await _catalog_page(client, f"{base_url}/images/models", headers, {}, "data", cfg.name)
                    for item in images:
                        entry = _parse_openrouter_or_openai_model_item(item, preset_id=cfg.preset_id)
                        if entry is not None:
                            base = by_id.get(entry.id, entry)
                            by_id[entry.id] = base.model_copy(update={"catalog_api": "images"})
                    # Also discover live OpenRouter TTS speech models (opt-in: disabled by default unless user checks them)
                    try:
                        _, speech_rows = await _catalog_page(
                            client, f"{base_url}/audio/speech/models", headers, {}, "data", cfg.name
                        )
                    except Exception:
                        speech_rows = []
                    for item in speech_rows:
                        mid = str(item.get("id") or "").strip()
                        if not mid:
                            continue
                        if mid in by_id:
                            prev_e = by_id[mid]
                            out_mods = list(dict.fromkeys([*(prev_e.output_modalities or []), "audio"]))
                            slots_list = list(dict.fromkeys([*(prev_e.slots or []), "tts"]))
                            by_id[mid] = prev_e.model_copy(
                                update={"output_modalities": out_mods, "slots": slots_list, "catalog_api": "audio"}
                            )
                        else:
                            by_id[mid] = enrich_model_entry(
                                ProviderModelEntry(
                                    id=mid,
                                    display_name=str(item.get("name") or mid),
                                    enabled=False,
                                    vendor=infer_model_vendor(mid),
                                    input_modalities=["text"],
                                    output_modalities=["audio"],
                                    catalog_api="audio",
                                    slots=["tts"],
                                )
                            )
                discovered = list(by_id.values())
            elif cfg.protocol in ("gemini", "anthropic"):
                gemini = cfg.protocol == "gemini"
                headers = (
                    {"x-goog-api-key": cfg.api_key} if gemini
                    else {"x-api-key": cfg.api_key, "anthropic-version": _ANTHROPIC_VERSION}
                )
                list_field, cursor_param = ("models", "pageToken") if gemini else ("data", "after_id")
                cursors: set[str] = set()
                params: dict[str, str] = {}
                for _ in range(100):
                    body, rows = await _catalog_page(client, url, headers, params, list_field, cfg.name)
                    for item in rows:
                        if gemini:
                            name = item.get("name")
                            if not isinstance(name, str):
                                continue
                            mid = name.removeprefix("models/").strip()
                            display_name = item.get("displayName")
                            context = item.get("inputTokenLimit")
                            architecture = None
                            methods = item.get("supportedGenerationMethods")
                            if isinstance(methods, list) and "generateContent" not in methods:
                                output = "image" if "imagen" in mid else "unknown"
                                architecture = {"output_modalities": [output]}
                        else:
                            mid = str(item.get("id") or "").strip()
                            display_name = item.get("display_name")
                            context = item.get("max_input_tokens") or 200_000
                            architecture = {"input_modalities": ["text", "image", "pdf"], "output_modalities": ["text"]}
                        if gemini and architecture is None:
                            architecture = {"input_modalities": ["text", "image", "audio", "video"], "output_modalities": ["text"]}
                        entry = _parse_openrouter_or_openai_model_item(
                            {"id": mid, "display_name": display_name, "context_length": context,
                             "architecture": architecture, "supported_parameters": ["tools"]},
                            preset_id=cfg.preset_id,
                        )
                        if entry is not None:
                            discovered.append(entry)
                    cursor = body.get("nextPageToken") if gemini else (
                        body.get("last_id", "") if body.get("has_more") is True else None
                    )
                    if cursor is None or (gemini and cursor == ""):
                        break
                    if not isinstance(cursor, str) or not cursor or cursor in cursors:
                        raise WorkspaceError(502, "invalid_provider_answer", f"同步「{cfg.name}」模型目录失败，分页游标无效。")
                    cursors.add(cursor)
                    params = {cursor_param: cursor}
                else:
                    raise WorkspaceError(502, "invalid_provider_answer", f"同步「{cfg.name}」模型目录失败，超过分页上限。")
    except WorkspaceError:
        raise
    except httpx.TimeoutException:
        raise WorkspaceError(504, "turn_timeout", f"拉取「{cfg.name}」模型列表超时。") from None
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        raise WorkspaceError(502, "invalid_provider_answer", "模型厂商返回了无效响应。") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise WorkspaceError(503, "provider_unavailable", f"连接「{cfg.name}」失败。") from None

    deduped: list[ProviderModelEntry] = []
    seen: set[str] = set()
    for entry in discovered:
        if entry.id in seen or (cfg.api_key and cfg.api_key in entry.id):
            continue
        seen.add(entry.id)
        if entry.id in preset_by_id:
            p_entry = preset_by_id[entry.id]
            entry = entry.model_copy(
                update={
                    "reasoning_efforts": p_entry.reasoning_efforts or entry.reasoning_efforts,
                    "default_reasoning_effort": p_entry.default_reasoning_effort or entry.default_reasoning_effort,
                }
            )
        deduped.append(entry)

    if not deduped:
        raise WorkspaceError(502, "invalid_provider_answer", f"同步「{cfg.name}」模型目录失败，厂商未返回可用条目。")

    is_agg = is_aggregator_provider(cfg.preset_id, cfg.base_url, len(deduped))
    auto_enabled_ids = select_default_enabled_aggregator_models(deduped) if is_agg else set()
    preset_only = existing_by_id and all(
        entry_id in preset_by_id and entry.catalog_api is None for entry_id, entry in existing_by_id.items()
    )
    user_already_curated = bool(existing_by_id and not preset_only)
    final = []
    for entry in deduped:
        previous = existing_by_id.get(entry.id)
        if previous is not None:
            enabled = previous.enabled
            if cfg.preset_id in DIRECT_SEARCH_MODELS and is_text_chat_capable(entry):
                entry = entry.model_copy(update={
                    "web_search_mode": previous.web_search_mode,
                    "supports_web_search": previous.supports_web_search,
                })
        elif is_agg:
            enabled = not user_already_curated and entry.id in auto_enabled_ids
        else:
            enabled = is_text_chat_capable(entry)
        final.append(entry.model_copy(update={"enabled": enabled}))

    # Older configurations have no discovery metadata. Retain explicit entries and
    # enabled models so a refresh cannot break existing bindings.
    final.extend(entry for entry in cfg.models if entry.id not in seen and (entry.catalog_api is None or entry.enabled))
    if is_agg:
        final.sort(key=lambda entry: (not entry.enabled, entry.vendor or "zzz", entry.display_name.lower()))
    return final


async def test_provider_connection(
    cfg: ProviderRuntimeConfig,
    *,
    timeout_seconds: float = 12.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Run a lightweight connectivity check against a configured provider."""
    started = time.monotonic()
    try:
        models = await fetch_provider_models(
            cfg, timeout_seconds=timeout_seconds, transport=transport
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": True,
            "latency_ms": latency_ms,
            "model_count": len(models),
            "message": f"连接成功（{latency_ms} ms，发现 {len(models)} 个模型）。",
            "models": models,
        }
    except WorkspaceError as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "model_count": 0,
            "message": exc.message,
            "models": [],
        }
