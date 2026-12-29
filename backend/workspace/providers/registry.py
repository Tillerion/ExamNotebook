"""Provider Hub presets, SQLite persistence, and capability slot registry."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator

from ..common import WorkspaceError, utc_now
from .crypto import decrypt_secret, encrypt_secret, mask_secret

ProviderProtocol = Literal["openai_compat", "anthropic", "gemini", "codex_siwc", "local_cli"]
InputModality = Literal["text", "image", "audio", "video", "pdf"]
OutputModality = Literal["text", "image", "audio", "video", "unknown"]
WebSearchMode = Literal["none", "optional", "native"]
CapabilitySlot = Literal[
    "chat",
    "chat_backup",
    "memory",
    "reasoning",
    "critic",
    "vision",
    "embedding",
    "tts",
    "stt",
    "image_gen",
    "web_search",
]

CAPABILITY_SLOTS: tuple[CapabilitySlot, ...] = (
    "chat",
    "chat_backup",
    "memory",
    "reasoning",
    "critic",
    "vision",
    "embedding",
    "tts",
    "stt",
    "image_gen",
    "web_search",
)

SLOT_METADATA: dict[CapabilitySlot, dict[str, str]] = {
    "chat": {"label": "默认主模型", "emoji": "💬", "description": "日常课程问答、流式富回复与默认出题使用的主力模型"},
    "chat_backup": {"label": "备用容灾模型", "emoji": "🛡️", "description": "主模型遇限流、超时、服务异常或鉴权失败时自动无缝切换并提示"},
    "memory": {"label": "学情整理小模型", "emoji": "🧾", "description": "可选：用于后台轻量提炼对话盲区、学情简报与概念图谱，留空则跟随主模型"},
    "vision": {"label": "看图辅助模型", "emoji": "👁️", "description": "仅当主模型不支持看图时，自动用于识图转写后再交由主模型解答"},
    "reasoning": {"label": "长难任务模型", "emoji": "🧠", "description": "可选：用于模拟试卷、深度解析等重任务，留空则跟随主模型"},
    "critic": {"label": "独立审题模型", "emoji": "🔎", "description": "可选：用于深度命题模式的无答案盲解核对，留空则默认复用当前命题模型"},
    "embedding": {"label": "云端向量模型", "emoji": "🧭", "description": "可选：默认使用本机离线免费 BGE 向量，无需额外配置"},
    "tts": {"label": "语音合成", "emoji": "🔊", "description": "可选：用于音频概览/双人播客配音（支持 OpenRouter/MiniMax/OpenAI/硅基流动），留空默认使用免费 Edge 神经语音"},
    "stt": {"label": "语音转写", "emoji": "🎙️", "description": "语音提问输入（后续版本启用）"},
    "image_gen": {"label": "文生图", "emoji": "🎨", "description": "教学配图生成（后续版本启用）"},
    "web_search": {"label": "联网搜索", "emoji": "🌐", "description": "按轮授权，独立检索公开网页"},
}


class ProviderModelEntry(BaseModel):
    """Metadata for a single model offered by a provider."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=120)
    display_name: str = Field(min_length=1, max_length=160)
    enabled: bool = True
    vendor: str = ""
    input_modalities: list[InputModality] = Field(default_factory=lambda: ["text"])
    output_modalities: list[OutputModality] = Field(default_factory=lambda: ["text"])
    catalog_api: Literal["models", "images", "audio"] | None = None
    supports_vision: bool = False
    supports_reasoning: bool = False
    supports_tools: bool = False
    supports_web_search: bool = False
    web_search_mode: WebSearchMode = "none"
    is_free: bool = False
    reasoning_efforts: list[str] = Field(default_factory=list)
    default_reasoning_effort: str | None = None
    supports_structured_outputs: bool = True
    context_window: int | None = None
    slots: list[CapabilitySlot] = Field(default_factory=lambda: ["chat"])


_VENDOR_PREFIX_MAP: dict[str, str] = {
    "anthropic": "anthropic",
    "claude": "anthropic",
    "google": "google",
    "gemini": "google",
    "gemma": "google",
    "openai": "openai",
    "deepseek": "deepseek",
    "deepseek-ai": "deepseek",
    "qwen": "qwen",
    "alibaba": "qwen",
    "dashscope": "qwen",
    "z-ai": "zhipu",
    "zhipu": "zhipu",
    "thudm": "zhipu",
    "moonshotai": "moonshot",
    "moonshot": "moonshot",
    "kimi": "moonshot",
    "minimax": "minimax",
    "x-ai": "xai",
    "xai": "xai",
    "mistralai": "mistral",
    "mistral": "mistral",
    "meta-llama": "meta",
    "meta": "meta",
    "perplexity": "perplexity",
    "bytedance": "volcengine",
    "volcengine": "volcengine",
    "01-ai": "yi",
    "baichuan": "baichuan",
    "baai": "embedding",
}

_PRESET_TO_VENDOR: dict[str, str] = {
    "openai": "openai",
    "codex_siwc": "openai",
    "codex_cli": "openai",
    "anthropic": "anthropic",
    "claude_coding": "anthropic",
    "claude_cli": "anthropic",
    "gemini": "google",
    "gemini_cli": "google",
    "antigravity_coding": "antigravity",
    "agy_cli": "antigravity",
    "deepseek": "deepseek",
    "qwen": "qwen",
    "qwen_coding": "qwen",
    "qwen_cli": "qwen",
    "zhipu": "zhipu",
    "zhipu_coding": "zhipu",
    "moonshot": "moonshot",
    "kimi_coding": "moonshot",
    "kimi_cli": "moonshot",
    "minimax": "minimax",
    "minimax_coding": "minimax",
    "volcengine": "volcengine",
    "volcengine_coding": "volcengine",
    "xai": "xai",
    "grok_coding": "xai",
    "mistral": "mistral",
    "perplexity": "perplexity",
    "baichuan": "baichuan",
    "yi": "yi",
    "groq": "groq",
    "ollama": "ollama",
    "lmstudio": "lmstudio",
    "vllm": "vllm",
}

_IMAGE_ONLY_MODEL_RE = re.compile(
    r"(?:nano[-_\s]?banana|dall-?e|flux|imagen|stable-diffusion|sdxl|midjourney|recraft|seedream|kolors|cogview|wanx|"
    r"gpt-image|gemini-[0-9.a-z-]*image|image-preview|image-generation)",
    flags=re.IGNORECASE,
)
_AUDIO_ONLY_MODEL_RE = re.compile(
    r"(?:lyria|whisper|tts-|gpt-4o-.*tts|audio-preview|speech|cosyvoice|fish-speech|musicgen|suno|eleven)",
    flags=re.IGNORECASE,
)
_EMBEDDING_MODEL_RE = re.compile(
    r"(?:embed|bge-|gte-|e5-|rerank|jina-embeddings|text-embedding)",
    flags=re.IGNORECASE,
)
_MAINSTREAM_AGGREGATOR_VENDORS: frozenset[str] = frozenset(
    {"anthropic", "google", "openai", "deepseek", "qwen"}
)


def infer_model_vendor(model_id: str, provider_preset_id: str = "") -> str:
    """Infer the true model family/vendor slug (e.g. deepseek/google/anthropic/openai/qwen)."""
    raw = (model_id or "").strip().lower()
    if "/" in raw:
        prefix = raw.split("/", 1)[0].strip()
        if prefix in _VENDOR_PREFIX_MAP:
            return _VENDOR_PREFIX_MAP[prefix]
    if any(k in raw for k in ("claude", "sonnet", "opus", "haiku")):
        return "anthropic"
    if any(k in raw for k in ("gemini", "gemma", "lyria", "imagen", "nano-banana", "nano banana")):
        return "google"
    if any(k in raw for k in ("deepseek",)):
        return "deepseek"
    if any(k in raw for k in ("qwen", "qwq", "qvq")):
        return "qwen"
    if re.search(r"(?:^|[/\-_])(gpt-|o1|o3|o4|chatgpt|dall-e|whisper|tts-|text-embedding)", raw):
        return "openai"
    if any(k in raw for k in ("glm-", "chatglm", "cogview")):
        return "zhipu"
    if any(k in raw for k in ("kimi", "moonshot")):
        return "moonshot"
    if "minimax" in raw:
        return "minimax"
    if "grok" in raw:
        return "xai"
    if any(k in raw for k in ("mistral", "mixtral", "pixtral", "codestral", "ministral")):
        return "mistral"
    if "llama" in raw:
        return "meta"
    if any(k in raw for k in ("doubao", "seed-")):
        return "volcengine"
    if "sonar" in raw or "perplexity" in raw:
        return "perplexity"
    return _PRESET_TO_VENDOR.get((provider_preset_id or "").strip().lower(), "")


def is_text_chat_capable(entry: ProviderModelEntry) -> bool:
    """Return True iff the model is enabled and suitable for text chat / Forge generation."""
    if not entry.enabled:
        return False
    lower = f"{entry.id} {entry.display_name}".lower()
    if _EMBEDDING_MODEL_RE.search(lower):
        return False
    if _AUDIO_ONLY_MODEL_RE.search(lower):
        return False
    if _IMAGE_ONLY_MODEL_RE.search(lower):
        return False
    return has_text_chat_capability(entry)


def has_text_chat_capability(entry: ProviderModelEntry) -> bool:
    """Check declared agent/Coding Plan capabilities without API model-name heuristics."""
    if not entry.enabled:
        return False
    outputs = set(entry.output_modalities or ["text"])
    if "text" not in outputs:
        return False
    slots = set(entry.slots or [])
    if slots and not (slots & {"chat", "reasoning"}):
        return False
    return True


# Conservative product restrictions for routes that should not offer off.
def requires_reasoning(model: str) -> bool:
    slug = model.lower().rsplit("/", 1)[-1].split(":")[0]
    return bool(re.match(
        r"(?:o[34]|deepseek-(?:r1|reasoner)|gemini-(?:2\.5|3(?:\.[01])?)-pro|gemini-3\.5-flash-lite)(?:-|$)",
        slug,
    ))


def infer_reasoning_efforts(
    entry: ProviderModelEntry,
    provider_preset_id: str = "",
) -> tuple[list[str], str | None]:
    """Return truthful selectable reasoning efforts matching each provider/model protocol."""
    pid = (provider_preset_id or "").strip().lower()
    lower = f"{entry.id} {entry.display_name}".lower()

    if not entry.supports_reasoning:
        return [], None

    if pid == "openrouter":
        slug = entry.id.lower().rsplit("/", 1)[-1].split(":")[0]
        efforts = [] if requires_reasoning(entry.id) else ["off"]
        if re.match(r"(?:gpt-5(?:-mini|-nano)?|gemini-3(?:\.0)?-flash)(?:-|$)", slug):
            efforts.append("minimal")
        efforts += ["low", "medium", "high"]
        if re.match(r"gpt-5\.[2-5](?:-|$)", slug):
            efforts.append("xhigh")
        return efforts, entry.default_reasoning_effort if entry.default_reasoning_effort in efforts else ("low" if requires_reasoning(entry.id) else "medium")

    if pid in ("zhipu", "zhipu_coding") and "flashx" in entry.id.lower():
        return ["low", "high", "xhigh"], "high"

    # Always-on fixed reasoning models on direct non-aggregator endpoints do not support effort tiers
    # Enforce protocol truth BEFORE legacy saved entry.reasoning_efforts so stale catalogs self-heal
    if pid not in ("openrouter", "siliconflow", "qwen", "qwen_coding") and any(
        tok in lower for tok in ("deepseek-reasoner", "deepseek-r1", "qwq-", "qvq-")
    ):
        return [], None

    # Direct toggle-only providers (DeepSeek / Zhipu / Volcengine): expose truthful off/on toggle only
    if pid in ("deepseek", "zhipu", "zhipu_coding", "volcengine", "volcengine_coding"):
        default_eff = entry.default_reasoning_effort if entry.default_reasoning_effort in ("off", "on") else "on"
        return ["off", "on"], default_eff

    # Antigravity CLI folded base models carry exact per-model discovered effort tiers;
    # legacy suffixed slugs and standalone models (e.g. Orchestrators) expose no slider.
    if pid == "agy_cli":
        if re.search(r"-(?:none|low|medium|high|xhigh|max)$", entry.id, re.IGNORECASE):
            return [], None
        valid_order = ("none", "low", "medium", "high", "xhigh", "max")
        present = {str(e).strip().lower() for e in (entry.reasoning_efforts or []) if str(e).strip()}
        ordered = [e for e in valid_order if e in present]
        if not ordered:
            return [], None
        default_eff = (
            entry.default_reasoning_effort
            if entry.default_reasoning_effort in ordered
            else (
                "medium"
                if "medium" in ordered
                else ("high" if "high" in ordered else ("low" if "low" in ordered else ordered[0]))
            )
        )
        return ordered, default_eff

    # Direct Gemini: match Google's exact per-model thinkingLevel / thinkingBudget rules
    if pid == "gemini":
        is_g3 = "gemini-3" in lower
        is_g30_flash = bool(re.search(r"gemini-3(?:\.0|-0)?-flash", lower))
        is_g30_pro = bool(re.search(r"gemini-3(?:\.0|-0)?-pro", lower))
        if is_g30_flash:
            effs = ["minimal", "low", "medium", "high"]
            default_eff = entry.default_reasoning_effort if entry.default_reasoning_effort in effs else "medium"
            return effs, default_eff
        if is_g30_pro:
            # gemini-3-pro / gemini-3-pro-preview officially supports low / high only (no medium)
            effs = ["low", "high"]
            default_eff = entry.default_reasoning_effort if entry.default_reasoning_effort in effs else "high"
            return effs, default_eff
        if is_g3 or ("gemini-2.5" in lower and "pro" in lower):
            # gemini-3.1-pro, gemini-3.8-flash, gemini-2.5-pro: low / medium / high (no minimal/off)
            effs = ["low", "medium", "high"]
            default_eff = entry.default_reasoning_effort if entry.default_reasoning_effort in effs else "medium"
            return effs, default_eff
        effs = ["off", "low", "medium", "high"]
        default_eff = entry.default_reasoning_effort if entry.default_reasoning_effort in effs else "medium"
        return effs, default_eff

    # Direct OpenAI / xAI: expose explicit effort levels without a no-op "off"
    if pid in ("openai", "xai", "codex_siwc"):
        supports_xhigh = bool(re.search(r"gpt-5\.[2-5]", lower))
        allowed = ["low", "medium", "high", "xhigh"] if supports_xhigh else ["low", "medium", "high"]
        if entry.reasoning_efforts:
            filtered = [str(e).strip() for e in entry.reasoning_efforts if str(e).strip() in allowed]
            if filtered:
                default_eff = (
                    entry.default_reasoning_effort
                    if entry.default_reasoning_effort in filtered
                    else ("medium" if "medium" in filtered else filtered[0])
                )
                return filtered, default_eff
        default_eff = entry.default_reasoning_effort if entry.default_reasoning_effort in allowed else "medium"
        return allowed, default_eff

    # SiliconFlow / Qwen / generic aggregators without explicit native effort tiers:
    # Expose mapped budgets separately from native effort levels.
    if pid in ("siliconflow", "qwen", "qwen_coding"):
        effs = ["off", "medium", "high"]
        default_eff = entry.default_reasoning_effort if entry.default_reasoning_effort in effs else "medium"
        return effs, default_eff

    if entry.reasoning_efforts:
        effs = [str(e).strip() for e in entry.reasoning_efforts if str(e).strip()]
        default_eff = (
            entry.default_reasoning_effort
            if entry.default_reasoning_effort in effs
            else ("medium" if "medium" in effs else ("on" if "on" in effs else (effs[0] if effs else None)))
        )
        return effs, default_eff

    # Anthropic native effort tiers
    if pid in ("anthropic", "claude_coding"):
        return ["off", "low", "medium", "high"], "medium"

    # Other compatible endpoints.
    return ["off", "medium", "high"], "medium"


# Match the direct Chat Completions API, never the inferred vendor: an
# aggregator or Coding Plan may list the same model behind a different API.
DIRECT_SEARCH_MODELS = {
    "deepseek": re.compile(r"deepseek-flash"),
    "qwen": re.compile(r"qwen(?:3\.[5-8]|4)?-(?:plus|max|flash)(?:-latest|-\d{4}-\d{2}-\d{2})?"),
    "zhipu": re.compile(r"glm-(?:4(?:\.[567])?|5(?:\.\d+)?)(?:-(?:plus|air|airx|flash|flashx))?"),
    "volcengine": re.compile(
        r"doubao-seed-(?:2-1-(?:(?:lite|pro)-260915|(?:turbo|pro)-260628)|"
        r"2-0-(?:(?:lite|mini)-260428|pro-260215)|character-(?:260628|251128)|evolving)"
    ),
}


def infer_web_search_mode(
    entry: ProviderModelEntry,
    vendor: str = "",
) -> WebSearchMode:
    """Distinguish always-on native web search models from API models that require explicit search params."""
    lower = f"{entry.id} {entry.display_name}".lower()
    if (
        vendor == "perplexity"
        or "sonar" in lower
        or entry.id.lower().endswith(":online")
        or "-search-preview" in lower
    ):
        return "native"
    if entry.web_search_mode in ("native", "optional"):
        return entry.web_search_mode
    if entry.supports_web_search:
        return "optional"
    return "none"


def enrich_model_entry(
    entry: ProviderModelEntry,
    *,
    provider_preset_id: str = "",
) -> ProviderModelEntry:
    """Normalize vendor, input/output modalities, reasoning efforts, and web search semantics."""
    lower = f"{entry.id} {entry.display_name}".lower()
    vendor = entry.vendor or infer_model_vendor(entry.id, provider_preset_id)

    in_mods: list[InputModality] = list(entry.input_modalities or ["text"])
    if "text" not in in_mods:
        in_mods.insert(0, "text")
    if entry.supports_vision and "image" not in in_mods:
        in_mods.append("image")

    out_mods: list[OutputModality] = list(entry.output_modalities or ["text"])
    slots: list[CapabilitySlot] = list(entry.slots or [])
    preset = PRESET_BY_ID.get(provider_preset_id) if provider_preset_id else None
    use_api_name_hints = preset is None or preset.category not in ("local_cli", "coding_plan")

    if use_api_name_hints and _EMBEDDING_MODEL_RE.search(lower):
        out_mods = ["text"]
        slots = ["embedding"]
    elif use_api_name_hints and _IMAGE_ONLY_MODEL_RE.search(lower):
        if "image" not in out_mods:
            out_mods = ["image"]
        slots = ["image_gen"]
    elif use_api_name_hints and _AUDIO_ONLY_MODEL_RE.search(lower):
        if "whisper" in lower or "stt" in lower or "transcrib" in lower:
            if "audio" not in in_mods:
                in_mods.append("audio")
            out_mods = ["text"]
            slots = ["stt"]
        else:
            out_mods = ["audio"]
            slots = ["tts"]
    else:
        if "image" in out_mods and "text" not in out_mods:
            slots = ["image_gen"]
        elif "audio" in out_mods and "text" not in out_mods:
            slots = ["tts"]
        elif "text" in out_mods:
            if not slots:
                slots = ["chat"]
            if ("image" in in_mods or entry.supports_vision) and "vision" not in slots and "embedding" not in slots:
                slots.append("vision")
            if entry.supports_reasoning and "reasoning" not in slots and "embedding" not in slots:
                slots.append("reasoning")
        else:
            slots = []

    supports_vision = entry.supports_vision or ("image" in in_mods)
    supports_reasoning = entry.supports_reasoning
    if use_api_name_hints and not supports_reasoning and not entry.reasoning_efforts and "text" in out_mods:
        if any(
            tok in lower
            for tok in (
                "qwen3",
                "qwen-3",
                "qwq",
                "qvq",
                "deepseek-r1",
                "deepseek-v3.1",
                "deepseek-v3.2",
                "deepseek-v4",
                "deepseek-reasoner",
                "glm-4.5",
                "glm-4.6",
                "glm-4.7",
                "glm-5",
                "kimi-k2",
                "minimax-m1",
                "thinking",
                "o1-",
                "o3",
                "o4-",
                "gpt-5",
                "gpt-6",
                "gemini-2.5",
                "gemini-3",
                "claude-3.7",
                "claude-4",
                "claude-sonnet-4",
                "claude-opus-4",
            )
        ):
            supports_reasoning = True
            if "reasoning" not in slots and "embedding" not in slots:
                slots.append("reasoning")
    entry_for_effort = (
        entry.model_copy(update={"supports_reasoning": supports_reasoning})
        if supports_reasoning != entry.supports_reasoning
        else entry
    )
    is_free = entry.is_free or entry.id.lower().endswith(":free") or "(free)" in entry.display_name.lower()
    effs, def_eff = infer_reasoning_efforts(entry_for_effort, provider_preset_id)
    ws_mode = infer_web_search_mode(entry, vendor)
    direct = DIRECT_SEARCH_MODELS.get(provider_preset_id)
    if direct:
        if "text" not in out_mods or not {"chat", "reasoning"}.intersection(slots) or (
            "chat" not in slots and {"embedding", "stt", "tts"}.intersection(slots)
        ):
            ws_mode = "none"
        # A saved false/none can represent a manual opt-out. Infer a default
        # only for old records and catalog entries without either field.
        elif direct.fullmatch(entry.id.lower()) and not (
            {"web_search_mode", "supports_web_search"} & entry.model_fields_set
        ):
            ws_mode = "optional"

    return entry.model_copy(
        update={
            "vendor": vendor,
            "input_modalities": in_mods,
            "output_modalities": out_mods,
            "supports_vision": supports_vision,
            "supports_reasoning": supports_reasoning,
            "reasoning_efforts": effs,
            "default_reasoning_effort": def_eff,
            "web_search_mode": ws_mode,
            "supports_web_search": ws_mode != "none",
            "is_free": is_free,
            "slots": slots,
        }
    )


def is_aggregator_provider(preset_id: str, base_url: str = "", discovered_count: int = 0) -> bool:
    """Identify multi-vendor aggregator hubs (OpenRouter, SiliconFlow, 302.AI, etc.)."""
    pid = (preset_id or "").strip().lower()
    preset = PRESET_BY_ID.get(pid)
    if preset is not None and preset.category == "aggregator":
        return True
    if pid in {"openrouter", "siliconflow", "together", "fireworks", "groq"}:
        return True
    url_l = (base_url or "").lower()
    if any(host in url_l for host in ("openrouter.ai", "siliconflow.", "302.ai", "aihubmix", "dmxapi")):
        return True
    return discovered_count >= 45


def _model_family_key(vendor: str, model_id: str) -> str:
    """Group model variants into concise product families so only the latest per family is auto-enabled."""
    slug = model_id.lower().split("/", 1)[-1]
    slug = re.sub(r":(?:free|beta|extended|thinking|nitro|exacto)$", "", slug)
    if vendor == "anthropic":
        if "opus" in slug:
            return "anthropic:opus"
        if "sonnet" in slug:
            return "anthropic:sonnet"
        if "haiku" in slug:
            return "anthropic:haiku"
        return "anthropic:other"
    if vendor == "google":
        if "gemma" in slug:
            return "google:gemma"
        if "flash-lite" in slug or "flash_lite" in slug:
            return "google:gemini-flash-lite"
        if "flash" in slug:
            return "google:gemini-flash"
        if "pro" in slug:
            return "google:gemini-pro"
        return "google:other"
    if vendor == "openai":
        if re.search(r"(?:^|-)o[1345](?:-mini|-pro|$)", slug):
            return "openai:o-mini" if "mini" in slug else "openai:o-pro"
        if "codex" in slug:
            return "openai:codex"
        if "nano" in slug:
            return "openai:gpt-nano"
        if "mini" in slug:
            return "openai:gpt-mini"
        if "gpt" in slug:
            return "openai:gpt-flagship"
        return "openai:other"
    if vendor == "deepseek":
        if "r1" in slug or "reasoner" in slug:
            return "deepseek:reasoner"
        if "flash" in slug:
            return "deepseek:flash"
        if "pro" in slug:
            return "deepseek:pro"
        if "v4" in slug or "v3" in slug or "chat" in slug:
            return "deepseek:chat"
        return "deepseek:other"
    if vendor == "qwen":
        if "coder" in slug:
            return "qwen:coder"
        if "vl" in slug:
            return "qwen:vl"
        if "qwq" in slug or "thinking" in slug:
            return "qwen:reasoning"
        if "max" in slug:
            return "qwen:max"
        if "plus" in slug:
            return "qwen:plus"
        return "qwen:flagship"
    return f"{vendor}:other"


def _version_rank(model: ProviderModelEntry) -> tuple[int, tuple[int, ...], int, int]:
    """Higher tuple wins as the latest stable version within a model family."""
    slug = model.id.lower().split("/", 1)[-1]
    # Penalize noisy/specialized suffixes when choosing the canonical latest version
    is_clean = 1
    if any(
        tok in slug
        for tok in (":free", ":beta", ":nitro", ":extended", "-exp", "custom-tools", "safeguard", "guard", "instruct-fp8")
    ):
        is_clean = 0
    is_non_preview = 0 if ("preview" in slug or "alpha" in slug or "beta" in slug) else 1
    # Extract semantic version numbers (ignore tiny param counts like 70b/4b by stripping \d+b first)
    no_params = re.sub(r"\b\d+(?:\.\d+)?[bm]\b", "", slug)
    nums = [int(n) for n in re.findall(r"\d+", no_params)]
    # Separate date-like tokens (e.g., 20250514 / 0324) from major.minor versions
    ver_nums = tuple(n for n in nums if n < 100)[:4]
    date_score = max((n for n in nums if n >= 100), default=0)
    return (is_clean, ver_nums, is_non_preview, date_score)


def select_default_enabled_aggregator_models(models: list[ProviderModelEntry]) -> set[str]:
    """Pick the latest version of each core model family across anthropic/google/openai/deepseek/qwen."""
    best_by_family: dict[str, tuple[tuple[int, tuple[int, ...], int, int], str]] = {}
    for m in models:
        if m.vendor not in _MAINSTREAM_AGGREGATOR_VENDORS:
            continue
        # Only auto-enable text-capable chat/reasoning models (never pure image/audio/embedding)
        probe = m.model_copy(update={"enabled": True})
        if not is_text_chat_capable(probe):
            continue
        fam = _model_family_key(m.vendor, m.id)
        if fam.endswith(":other"):
            continue
        rank = _version_rank(m)
        prev = best_by_family.get(fam)
        if prev is None or rank > prev[0]:
            best_by_family[fam] = (rank, m.id)
    return {mid for _, mid in best_by_family.values()}


class ProviderPreset(BaseModel):
    """Built-in provider template shown in the Provider Hub catalog."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    protocol: ProviderProtocol
    default_base_url: str
    requires_api_key: bool = True
    supported_slots: list[CapabilitySlot]
    default_models: list[ProviderModelEntry]
    category: Literal["local_cli", "coding_plan", "global", "china", "aggregator", "local", "custom"] = "global"
    description: str = ""


def _m(
    mid: str,
    name: str | None = None,
    *,
    vision: bool = False,
    reasoning: bool = False,
    tools: bool = True,
    web_search: bool = False,
    efforts: list[str] | None = None,
    default_effort: str | None = None,
    ctx: int | None = 128_000,
    slots: list[CapabilitySlot] | None = None,
    input_modalities: list[InputModality] | None = None,
    output_modalities: list[OutputModality] | None = None,
) -> ProviderModelEntry:
    resolved_slots: list[CapabilitySlot] = list(slots) if slots else ["chat"]
    if vision and "vision" not in resolved_slots:
        resolved_slots.append("vision")
    if reasoning and "reasoning" not in resolved_slots:
        resolved_slots.append("reasoning")
    in_mods: list[InputModality] = list(input_modalities) if input_modalities else ["text"]
    if vision and "image" not in in_mods:
        in_mods.append("image")
    out_mods: list[OutputModality] = list(output_modalities) if output_modalities else ["text"]
    is_embed = resolved_slots == ["embedding"]
    return enrich_model_entry(
        ProviderModelEntry(
            id=mid,
            display_name=name or mid,
            enabled=True,
            vendor=infer_model_vendor(mid),
            input_modalities=in_mods,
            output_modalities=out_mods,
            supports_vision=vision,
            supports_reasoning=reasoning,
            supports_tools=False if is_embed else tools,
            supports_web_search=web_search,
            reasoning_efforts=list(efforts or []),
            default_reasoning_effort=default_effort,
            supports_structured_outputs=not is_embed,
            context_window=ctx,
            slots=resolved_slots,
        )
    )


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    # --- Auto-detected Official Local Coding CLIs ---
    ProviderPreset(
        id="agy_cli",
        name="Antigravity CLI (agy)",
        protocol="local_cli",
        default_base_url="",
        requires_api_key=False,
        supported_slots=["chat", "reasoning"],
        category="local_cli",
        description=(
            "仅限电脑单机纯文本对话与 Forge 编排，已强制隔离目录并拦截本地工具调用；"
            "看图或手机个人联网请使用 Google Gemini API 等 API 服务商。"
        ),
        default_models=[
            _m(
                "gemini-4-neon",
                "Gemini 4 Neon",
                vision=False,
                reasoning=True,
                tools=False,
                efforts=["low", "medium", "high", "xhigh"],
                default_effort="medium",
                ctx=1_000_000,
            ),
            _m(
                "gemini-helium",
                "Gemini Helium",
                vision=False,
                reasoning=True,
                tools=False,
                efforts=["low", "medium", "high", "xhigh"],
                default_effort="medium",
                ctx=1_000_000,
            ),
            _m(
                "gemini-4-hydrogen",
                "Gemini 4 Hydrogen",
                vision=False,
                reasoning=True,
                tools=False,
                efforts=["low", "medium", "high", "xhigh"],
                default_effort="medium",
                ctx=1_000_000,
            ),
            _m(
                "gemini-4-carbon",
                "Gemini 4 Carbon",
                vision=False,
                reasoning=True,
                tools=False,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=1_000_000,
            ),
            _m(
                "claude-opus-5-5",
                "Claude Opus 5.5",
                vision=False,
                reasoning=True,
                tools=False,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=200_000,
            ),
            _m(
                "claude-sonnet-5-5",
                "Claude Sonnet 5.5",
                vision=False,
                reasoning=True,
                tools=False,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=200_000,
            ),
            _m(
                "gemini-pro-orchestrator-neon",
                "Orchestrator (Neon)",
                vision=False,
                reasoning=False,
                tools=False,
                efforts=[],
                default_effort=None,
                ctx=1_000_000,
            ),
            _m(
                "gemini-pro-orchestrator",
                "Orchestrator (Carbon)",
                vision=False,
                reasoning=False,
                tools=False,
                efforts=[],
                default_effort=None,
                ctx=1_000_000,
            ),
        ],
    ),
    ProviderPreset(
        id="claude_cli",
        name="Claude Code (本机订阅)",
        protocol="local_cli",
        default_base_url="",
        requires_api_key=False,
        supported_slots=["chat", "reasoning"],
        category="local_cli",
        description="复用本机官方 claude CLI 登录态（--tools \"\" 无工具沙箱安全模式）",
        default_models=[
            _m("sonnet", "Claude Sonnet (默认最新)", vision=False, reasoning=True, tools=False, ctx=200_000),
            _m("opus", "Claude Opus (旗舰推理)", vision=False, reasoning=True, tools=False, ctx=200_000),
            _m("haiku", "Claude Haiku (快速轻量)", vision=False, tools=False, ctx=200_000),
        ],
    ),
    # --- Official Coding Plans & Subscription Gateways ---
    ProviderPreset(
        id="claude_coding",
        name="Claude Coding Plan",
        protocol="anthropic",
        default_base_url="https://api.anthropic.com/v1",
        requires_api_key=False,
        supported_slots=["chat", "reasoning", "vision"],
        category="coding_plan",
        description="支持 Anthropic 官方 Key 或本机 Claude Code / Max 订阅网关（可切换协议）",
        default_models=[
            _m(
                "claude-opus-4-20250514",
                "Claude Opus 4",
                vision=True,
                reasoning=True,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=200_000,
            ),
            _m(
                "claude-sonnet-4-20250514",
                "Claude Sonnet 4",
                vision=True,
                reasoning=True,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=200_000,
            ),
            _m("claude-3-7-sonnet-20250219", "Claude 3.7 Sonnet", vision=True, reasoning=True, ctx=200_000),
        ],
    ),
    ProviderPreset(
        id="grok_coding",
        name="xAI Grok Coding Plan",
        protocol="openai_compat",
        default_base_url="https://api.x.ai/v1",
        requires_api_key=False,
        supported_slots=["chat", "reasoning", "vision"],
        category="coding_plan",
        description="支持 xAI Grok Coding / API Key 或本机订阅网关（Grok Code / Grok 3）",
        default_models=[
            _m("grok-code-fast-1", "Grok Code Fast 1", reasoning=True, ctx=256_000),
            _m("grok-3", "Grok 3", ctx=131_072),
            _m("grok-3-mini", "Grok 3 Mini", reasoning=True, ctx=131_072),
            _m("grok-2-vision-1212", "Grok 2 Vision", vision=True, ctx=32_768),
        ],
    ),
    ProviderPreset(
        id="zhipu_coding",
        name="智谱 GLM Coding Plan",
        protocol="openai_compat",
        default_base_url="https://open.bigmodel.cn/api/coding/paas/v4",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision"],
        category="coding_plan",
        description="智谱官方包月 Coding Plan 专用端点（填入 Coding API Key）",
        default_models=[
            _m("glm-4.7", "GLM-4.7", reasoning=True, ctx=128_000),
            _m("glm-4.6", "GLM-4.6", ctx=128_000),
            _m("glm-4.5-air", "GLM-4.5 Air", ctx=128_000),
        ],
    ),
    ProviderPreset(
        id="qwen_coding",
        name="阿里云百炼 Coding Plan",
        protocol="openai_compat",
        default_base_url="https://coding.dashscope.aliyuncs.com/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning"],
        category="coding_plan",
        description="阿里云百炼官方 Coding Plan 专用端点（Qwen3 Coder / Max）",
        default_models=[
            _m("qwen3-coder-plus", "Qwen3 Coder Plus", ctx=262_144),
            _m("qwen3-max", "Qwen3 Max", reasoning=True, ctx=131_072),
            _m("qwq-plus", "QwQ Plus", reasoning=True, ctx=131_072),
        ],
    ),
    ProviderPreset(
        id="volcengine_coding",
        name="火山方舟 Coding Plan",
        protocol="openai_compat",
        default_base_url="https://ark.cn-beijing.volces.com/api/coding/v3",
        requires_api_key=True,
        supported_slots=["chat", "reasoning"],
        category="coding_plan",
        description="字节跳动火山方舟官方 Coding Plan 专用端点",
        default_models=[
            _m("doubao-seed-code", "Doubao Seed Code", reasoning=True, ctx=256_000),
            _m("deepseek-v3", "DeepSeek V3 (方舟 Coding)", ctx=128_000),
        ],
    ),
    ProviderPreset(
        id="kimi_coding",
        name="Kimi For Coding",
        protocol="openai_compat",
        default_base_url="https://api.kimi.com/coding/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning"],
        category="coding_plan",
        description="月之暗面 Kimi For Coding 官方专属端点",
        default_models=[
            _m("kimi-for-coding", "Kimi For Coding", reasoning=True, ctx=256_000),
            _m("kimi-k2-0711-preview", "Kimi K2", ctx=128_000),
        ],
    ),
    ProviderPreset(
        id="minimax_coding",
        name="MiniMax Coding Plan",
        protocol="anthropic",
        default_base_url="https://api.minimaxi.com/anthropic",
        requires_api_key=True,
        supported_slots=["chat", "reasoning"],
        category="coding_plan",
        description="MiniMax 官方 Coding Plan（Anthropic 兼容端点）",
        default_models=[
            _m("MiniMax-M2.5", "MiniMax M2.5", reasoning=True, ctx=200_000),
            _m("MiniMax-M1", "MiniMax M1", reasoning=True, ctx=200_000),
        ],
    ),
    # --- Mainstream Cloud & Local API Providers ---
    ProviderPreset(
        id="openai",
        name="OpenAI",
        protocol="openai_compat",
        default_base_url="https://api.openai.com/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts", "stt", "image_gen"],
        category="global",
        description="官方 OpenAI API（GPT / o 系列 / 向量 / 语音）",
        default_models=[
            _m("gpt-4.1", "GPT-4.1", vision=True, ctx=1_000_000),
            _m("gpt-4.1-mini", "GPT-4.1 Mini", vision=True, ctx=1_000_000),
            _m("gpt-4o", "GPT-4o", vision=True, ctx=128_000),
            _m(
                "o4-mini",
                "o4-mini",
                vision=True,
                reasoning=True,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=200_000,
            ),
            _m("text-embedding-3-small", "text-embedding-3-small", ctx=8_192, slots=["embedding"]),
            _m("text-embedding-3-large", "text-embedding-3-large", ctx=8_192, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="gemini",
        name="Google Gemini",
        protocol="gemini",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "web_search"],
        category="global",
        description=(
            "支持 Google AI Studio 免费层及 Google AI Pro 每月赠送的 $10 API Credits；"
            "支持流式对话、视觉看图、联网搜索、Forge 全工具及个人联网跨端同步。"
        ),
        default_models=[
            _m(
                "gemini-2.5-pro",
                "Gemini 2.5 Pro",
                vision=True,
                reasoning=True,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=1_000_000,
            ),
            _m(
                "gemini-2.5-flash",
                "Gemini 2.5 Flash",
                vision=True,
                reasoning=True,
                efforts=["none", "low", "medium", "high"],
                default_effort="low",
                ctx=1_000_000,
            ),
            _m("gemini-2.0-flash", "Gemini 2.0 Flash", vision=True, ctx=1_000_000),
            _m("text-embedding-004", "Gemini Text Embedding 004", ctx=2_048, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="anthropic",
        name="Anthropic Claude",
        protocol="anthropic",
        default_base_url="https://api.anthropic.com/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision"],
        category="global",
        description="Claude Messages API（强文档理解与结构化表达）",
        default_models=[
            _m(
                "claude-sonnet-4-20250514",
                "Claude Sonnet 4",
                vision=True,
                reasoning=True,
                efforts=["low", "medium", "high"],
                default_effort="medium",
                ctx=200_000,
            ),
            _m("claude-3-7-sonnet-20250219", "Claude 3.7 Sonnet", vision=True, reasoning=True, ctx=200_000),
            _m("claude-3-5-haiku-20241022", "Claude 3.5 Haiku", vision=True, ctx=200_000),
        ],
    ),
    ProviderPreset(
        id="deepseek",
        name="DeepSeek 深度求索",
        protocol="openai_compat",
        default_base_url="https://api.deepseek.com/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "web_search"],
        category="china",
        description="高性价比中文讲解与数理推理模型",
        default_models=[
            _m("deepseek-chat", "DeepSeek V3 (Chat)", ctx=64_000),
            _m("deepseek-reasoner", "DeepSeek R1 (Reasoner)", reasoning=True, ctx=64_000),
            _m("deepseek-flash", "DeepSeek Flash", reasoning=True, ctx=1_000_000, web_search=True),
        ],
    ),
    ProviderPreset(
        id="qwen",
        name="通义千问 Qwen (DashScope)",
        protocol="openai_compat",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts", "web_search"],
        category="china",
        description="阿里云百炼平台 OpenAI 兼容接口",
        default_models=[
            _m("qwen-plus", "Qwen Plus", ctx=131_072, web_search=True),
            _m("qwen-max", "Qwen Max", ctx=32_768, web_search=True),
            _m("qwq-plus", "QwQ Plus (推理)", reasoning=True, ctx=131_072),
            _m("qwen-vl-max", "Qwen VL Max", vision=True, ctx=32_768),
            _m("text-embedding-v3", "Qwen Text Embedding v3", ctx=8_192, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="siliconflow",
        name="硅基流动 SiliconFlow",
        protocol="openai_compat",
        default_base_url="https://api.siliconflow.cn/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "image_gen", "tts"],
        category="china",
        description="一站式开源大模型与 BGE-M3 免费/低价向量 API",
        default_models=[
            _m("deepseek-ai/DeepSeek-V3", "DeepSeek-V3", ctx=64_000),
            _m("deepseek-ai/DeepSeek-R1", "DeepSeek-R1", reasoning=True, ctx=64_000),
            _m("Qwen/Qwen2.5-VL-72B-Instruct", "Qwen2.5-VL-72B", vision=True, ctx=32_768),
            _m("BAAI/bge-m3", "BAAI/bge-m3 (多语向量)", ctx=8_192, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="openrouter",
        name="OpenRouter",
        protocol="openai_compat",
        default_base_url="https://openrouter.ai/api/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts"],
        category="aggregator",
        description="单 Key 聚合全球 200+ 主流模型",
        default_models=[
            _m("google/gemini-2.5-flash", "Gemini 2.5 Flash (OR)", vision=True, ctx=1_000_000),
            _m("anthropic/claude-sonnet-4", "Claude Sonnet 4 (OR)", vision=True, ctx=200_000),
            _m("openai/gpt-4.1-mini", "GPT-4.1 Mini (OR)", vision=True, ctx=1_000_000),
            _m("deepseek/deepseek-chat-v3-0324", "DeepSeek V3 (OR)", ctx=128_000),
        ],
    ),
    ProviderPreset(
        id="moonshot",
        name="Moonshot / Kimi",
        protocol="openai_compat",
        default_base_url="https://api.moonshot.cn/v1",
        requires_api_key=True,
        supported_slots=["chat", "vision"],
        category="china",
        description="Kimi 长文本与视觉理解 API",
        default_models=[
            _m("moonshot-v1-128k", "Moonshot v1 128K", ctx=128_000),
            _m("moonshot-v1-32k-vision-preview", "Moonshot Vision", vision=True, ctx=32_000),
        ],
    ),
    ProviderPreset(
        id="zhipu",
        name="智谱 GLM",
        protocol="openai_compat",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts", "web_search"],
        category="china",
        description="GLM-4 系列与 Embedding-3 接口",
        default_models=[
            _m("glm-4-plus", "GLM-4 Plus", ctx=128_000, web_search=True),
            _m("glm-4v-plus", "GLM-4V Plus", vision=True, ctx=8_192),
            _m("embedding-3", "GLM Embedding-3", ctx=8_192, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="volcengine",
        name="火山方舟 / 豆包",
        protocol="openai_compat",
        default_base_url="https://ark.cn-beijing.volces.com/api/v3",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts", "web_search"],
        category="china",
        description="填写模型或推理接入点 ID。联网须先在方舟控制台开通豆包搜索 Custom 版。",
        default_models=[
            _m("doubao-1-5-pro-32k-250115", "豆包 1.5 Pro 32K", ctx=32_000),
            _m("doubao-1-5-vision-pro-32k-250115", "豆包 1.5 Vision Pro", vision=True, ctx=32_000),
            _m("doubao-seed-2-1-lite-260915", "豆包 Seed 2.1 Lite", vision=True, reasoning=True,
               ctx=262_144, web_search=True),
        ],
    ),
    ProviderPreset(
        id="minimax",
        name="MiniMax",
        protocol="openai_compat",
        default_base_url="https://api.minimaxi.com/v1",
        requires_api_key=True,
        supported_slots=["chat", "tts"],
        category="china",
        description="MiniMax 文本与 Speech 2.8 HD 语音（国内 api.minimaxi.com/v1，国际 api.minimax.io/v1）",
        default_models=[
            _m("MiniMax-Text-01", "MiniMax-Text-01", ctx=1_000_000),
            _m("speech-2.8-hd", "MiniMax Speech 2.8 HD", ctx=None, slots=["tts"], output_modalities=["audio"]),
            _m("speech-2.8-turbo", "MiniMax Speech 2.8 Turbo", ctx=None, slots=["tts"], output_modalities=["audio"]),
        ],
    ),
    ProviderPreset(
        id="baichuan",
        name="百川智能",
        protocol="openai_compat",
        default_base_url="https://api.baichuan-ai.com/v1",
        requires_api_key=True,
        supported_slots=["chat", "embedding"],
        category="china",
        description="百川大模型 OpenAI 兼容接口",
        default_models=[_m("Baichuan4", "Baichuan 4", ctx=32_000)],
    ),
    ProviderPreset(
        id="yi",
        name="零一万物 Yi",
        protocol="openai_compat",
        default_base_url="https://api.lingyiwanwu.com/v1",
        requires_api_key=True,
        supported_slots=["chat", "vision"],
        category="china",
        description="Yi 系列文本与视觉模型",
        default_models=[
            _m("yi-lightning", "Yi Lightning", ctx=16_000),
            _m("yi-vision-v2", "Yi Vision v2", vision=True, ctx=16_000),
        ],
    ),
    ProviderPreset(
        id="groq",
        name="Groq",
        protocol="openai_compat",
        default_base_url="https://api.groq.com/openai/v1",
        requires_api_key=True,
        supported_slots=["chat", "stt"],
        category="global",
        description="极速 LPU 推理与 Whisper STT",
        default_models=[
            _m("llama-3.3-70b-versatile", "Llama 3.3 70B", ctx=128_000),
            _m("whisper-large-v3-turbo", "Whisper Large v3 Turbo", ctx=None, slots=["stt"]),
        ],
    ),
    ProviderPreset(
        id="mistral",
        name="Mistral AI",
        protocol="openai_compat",
        default_base_url="https://api.mistral.ai/v1",
        requires_api_key=True,
        supported_slots=["chat", "vision", "embedding"],
        category="global",
        description="Mistral / Pixtral 视觉与 Embed 接口",
        default_models=[
            _m("mistral-large-latest", "Mistral Large", ctx=128_000),
            _m("pixtral-large-latest", "Pixtral Large", vision=True, ctx=128_000),
            _m("mistral-embed", "Mistral Embed", ctx=8_192, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="xai",
        name="xAI Grok",
        protocol="openai_compat",
        default_base_url="https://api.x.ai/v1",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision"],
        category="global",
        description="Grok 系列 OpenAI 兼容接口",
        default_models=[
            _m("grok-3", "Grok 3", ctx=131_072),
            _m("grok-3-mini", "Grok 3 Mini", reasoning=True, ctx=131_072),
        ],
    ),
    ProviderPreset(
        id="together",
        name="Together AI",
        protocol="openai_compat",
        default_base_url="https://api.together.xyz/v1",
        requires_api_key=True,
        supported_slots=["chat", "vision", "embedding"],
        category="aggregator",
        description="高性能开源模型云托管",
        default_models=[
            _m("meta-llama/Llama-3.3-70B-Instruct-Turbo", "Llama 3.3 70B Turbo", ctx=128_000),
            _m("BAAI/bge-large-en-v1.5", "BGE Large EN", ctx=512, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="fireworks",
        name="Fireworks AI",
        protocol="openai_compat",
        default_base_url="https://api.fireworks.ai/inference/v1",
        requires_api_key=True,
        supported_slots=["chat", "vision", "embedding"],
        category="aggregator",
        description="低延迟函数与结构化输出托管",
        default_models=[_m("accounts/fireworks/models/deepseek-v3", "DeepSeek V3 (FW)", ctx=128_000)],
    ),
    ProviderPreset(
        id="perplexity",
        name="Perplexity",
        protocol="openai_compat",
        default_base_url="https://api.perplexity.ai",
        requires_api_key=True,
        supported_slots=["chat", "web_search"],
        category="global",
        description="自带联网搜索引用的 Sonar 模型",
        default_models=[
            _m("sonar", "Sonar", ctx=128_000, slots=["chat", "web_search"]),
            _m("sonar-pro", "Sonar Pro", ctx=200_000, slots=["chat", "web_search"]),
        ],
    ),
    ProviderPreset(
        id="ollama",
        name="Ollama (本机)",
        protocol="openai_compat",
        default_base_url="http://127.0.0.1:11434/v1",
        requires_api_key=False,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts"],
        category="local",
        description="零费用本机开源大模型运行环境",
        default_models=[
            _m("qwen2.5:7b", "Qwen 2.5 7B", ctx=32_768),
            _m("deepseek-r1:8b", "DeepSeek R1 8B", reasoning=True, ctx=32_768),
            _m("nomic-embed-text", "Nomic Embed Text", ctx=8_192, slots=["embedding"]),
        ],
    ),
    ProviderPreset(
        id="lmstudio",
        name="LM Studio (本机)",
        protocol="openai_compat",
        default_base_url="http://127.0.0.1:1234/v1",
        requires_api_key=False,
        supported_slots=["chat", "vision", "embedding"],
        category="local",
        description="LM Studio 本地 OpenAI 兼容服务器",
        default_models=[_m("local-model", "LM Studio 当前加载模型", ctx=32_768)],
    ),
    ProviderPreset(
        id="vllm",
        name="vLLM / 自托管推理",
        protocol="openai_compat",
        default_base_url="http://127.0.0.1:8000/v1",
        requires_api_key=False,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts"],
        category="local",
        description="实验室/自建 GPU 服务器 OpenAI 兼容端点",
        default_models=[_m("default", "自托管模型", ctx=65_536)],
    ),
    ProviderPreset(
        id="custom_openai",
        name="自定义 OpenAI 兼容",
        protocol="openai_compat",
        default_base_url="",
        requires_api_key=True,
        supported_slots=["chat", "reasoning", "vision", "embedding", "tts", "stt", "image_gen"],
        category="custom",
        description="任意兼容 OpenAI Chat/Embeddings 协议的中转站或私有网关",
        default_models=[],
    ),
)

PRESET_BY_ID: dict[str, ProviderPreset] = {preset.id: preset for preset in PROVIDER_PRESETS}


def validate_base_url(
    raw: str, *, allow_empty: bool = False, signed_url: bool = False
) -> str:
    cleaned = raw.strip()
    if not signed_url:
        cleaned = cleaned.rstrip("/")
    if not cleaned:
        if allow_empty:
            return ""
        raise WorkspaceError(422, "invalid_input", "API Base URL 不能为空。")
    try:
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError
        parsed = urlsplit(cleaned)
        host = (parsed.hostname or "").rstrip(".").lower()
        if (
            parsed.scheme not in (("https",) if signed_url else ("http", "https"))
            or not host
            or parsed.port == 0
            or parsed.username is not None
            or "#" in cleaned
            or ("?" in cleaned and not signed_url)
            or "%" in host
            or "\\" in cleaned
        ):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            address = getattr(address, "ipv4_mapped", None) or address
            if (
                address.is_link_local or address.is_unspecified or address.is_multicast
                or (signed_url and not address.is_global)
            ):
                raise ValueError
        elif (
            ":" in host
            or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", host)
            or host in {"metadata", "metadata.google.internal"}
            or (signed_url and (host == "localhost" or host.endswith(".localhost")))
        ):
            raise ValueError
        host.encode("idna")
    except ValueError:
        raise WorkspaceError(422, "invalid_input", "API URL 格式无效或使用了受限的地址。") from None
    return cleaned


class ProviderConfigResponse(BaseModel):
    """Public wire representation of a configured provider (API key is always masked)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    preset_id: str
    name: str
    protocol: ProviderProtocol
    base_url: str
    has_api_key: bool
    api_key_masked: str
    recipient_revision: str
    enabled: bool
    models: list[ProviderModelEntry]
    extra: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str


class ProviderCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preset_id: StrictStr = Field(min_length=1, max_length=64)
    name: StrictStr = Field(min_length=1, max_length=80)
    protocol: ProviderProtocol | None = None
    base_url: StrictStr | None = Field(default=None, max_length=512)
    api_key: StrictStr = Field(default="", max_length=4096)
    enabled: StrictBool = True
    models: list[ProviderModelEntry] | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or "\x00" in cleaned:
            raise ValueError("厂商显示名称不能为空。")
        return cleaned


class ProviderUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: StrictStr | None = Field(default=None, min_length=1, max_length=80)
    protocol: ProviderProtocol | None = None
    base_url: StrictStr | None = Field(default=None, max_length=512)
    api_key: StrictStr | None = Field(default=None, max_length=4096)
    clear_api_key: StrictBool = False
    enabled: StrictBool | None = None
    models: list[ProviderModelEntry] | None = None
    extra: dict[str, Any] | None = None


class SlotBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot: CapabilitySlot
    provider_kind: Literal["codex_siwc"] | None = None
    provider_id: str | None = None
    provider_name: str | None = None
    model_id: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    updated_at: str | None = None


class SlotUpdateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot: CapabilitySlot
    provider_kind: Literal["codex_siwc"] | None = None
    provider_id: StrictStr | None = None
    model_id: StrictStr = Field(default="", max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderRuntimeConfig:
    """Internal runtime configuration containing decrypted credentials (never serialized to HTTP)."""

    id: str
    preset_id: str
    name: str
    protocol: ProviderProtocol
    base_url: str
    api_key: str
    enabled: bool
    models: tuple[ProviderModelEntry, ...] = field(default_factory=tuple)
    extra: dict[str, Any] = field(default_factory=dict)
    recipient_revision: str = ""

    def find_model(self, model_id: str) -> ProviderModelEntry | None:
        for item in self.models:
            if item.id == model_id:
                return item
        return None


def _parse_models_json(raw: str | None, preset_id: str) -> list[ProviderModelEntry]:
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                parsed = [ProviderModelEntry.model_validate(item) for item in data]
                if preset_id == "agy_cli":
                    from .local_cli import fold_agy_cli_models

                    parsed = fold_agy_cli_models(parsed)
                return [
                    enrich_model_entry(entry, provider_preset_id=preset_id)
                    for entry in parsed
                ]
        except Exception:
            pass
    preset = PRESET_BY_ID.get(preset_id)
    return [enrich_model_entry(m, provider_preset_id=preset_id) for m in (preset.default_models if preset else [])]


def _parse_extra_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _safe_masked_key(encrypted: str) -> tuple[bool, str]:
    if not encrypted:
        return False, ""
    try:
        plain = decrypt_secret(encrypted)
        from ...cloud.policy import CLOUD
        return bool(plain), "••••" if CLOUD else mask_secret(plain)
    except WorkspaceError:
        return True, "••••（需重新保存）"


def _recipient_revision(row: sqlite3.Row) -> str:
    fields = ("id", "preset_id", "protocol", "base_url", "models_json", "api_key_encrypted", "extra_json")
    return hashlib.sha256(json.dumps([row[k] for k in fields]).encode()).hexdigest()


def _row_to_response(row: sqlite3.Row) -> ProviderConfigResponse:
    from ...cloud.policy import CLOUD
    has_key, masked = _safe_masked_key(str(row["api_key_encrypted"] or ""))
    preset_id = str(row["preset_id"])
    enabled = bool(row["enabled"])
    models = _parse_models_json(row["models_json"], preset_id)
    if row["protocol"] == "local_cli":
        from .local_cli import LOCAL_CLI_BY_PRESET, local_cli_launch_path

        enabled = enabled and local_cli_launch_path(preset_id) is not None
        spec = LOCAL_CLI_BY_PRESET.get(preset_id)
        if enabled and spec:
            if not models:
                models = [enrich_model_entry(m, provider_preset_id=preset_id) for m in spec.default_models]
        else:
            models = []
    return ProviderConfigResponse(
        id=str(row["id"]),
        recipient_revision=_recipient_revision(row),
        preset_id=preset_id,
        name=str(row["name"]),
        protocol=row["protocol"],
        base_url="" if (CLOUD and row["protocol"] == "local_cli") else str(row["base_url"] or ""),
        has_api_key=has_key,
        api_key_masked=masked,
        enabled=enabled,
        models=models,
        extra={} if CLOUD else _parse_extra_json(row["extra_json"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_runtime(row: sqlite3.Row) -> ProviderRuntimeConfig:
    from ...cloud import policy
    policy.provider(
        row["protocol"],
        row["base_url"],
        preset_id=row["preset_id"],
        persisted=True,
    )
    encrypted = str(row["api_key_encrypted"] or "")
    plain_key = decrypt_secret(encrypted) if encrypted else ""
    preset_id = str(row["preset_id"])
    enabled = bool(row["enabled"])
    models = _parse_models_json(row["models_json"], preset_id)
    if row["protocol"] == "local_cli":
        from .local_cli import LOCAL_CLI_BY_PRESET, local_cli_launch_path

        enabled = enabled and local_cli_launch_path(preset_id) is not None
        if policy.CLOUD and not enabled:
            policy.forbidden()
        spec = LOCAL_CLI_BY_PRESET.get(preset_id)
        if enabled and spec:
            if not models:
                models = [enrich_model_entry(m, provider_preset_id=preset_id) for m in spec.default_models]
        else:
            models = []
    return ProviderRuntimeConfig(
        id=str(row["id"]),
        recipient_revision=_recipient_revision(row),
        preset_id=preset_id,
        name=str(row["name"]),
        protocol=row["protocol"],
        base_url=validate_base_url(
            str(row["base_url"] or ""),
            allow_empty=row["protocol"] in ("codex_siwc", "local_cli"),
        ),
        api_key=plain_key,
        enabled=enabled,
        models=tuple(models),
        extra=_parse_extra_json(row["extra_json"]),
    )


def list_providers(conn: sqlite3.Connection) -> list[ProviderConfigResponse]:
    try:
        rows = conn.execute(
            "SELECT id, preset_id, name, protocol, base_url, api_key_encrypted, "
            "enabled, models_json, extra_json, created_at, updated_at "
            "FROM provider_configs ORDER BY enabled DESC, created_at ASC, id ASC"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    from ...cloud import policy
    out: list[ProviderConfigResponse] = []
    for row in rows:
        if policy.CLOUD:
            if row["protocol"] in ("openai_compat", "anthropic", "gemini"):
                out.append(_row_to_response(row))
            elif policy.is_personal_agy_cli(row["preset_id"], row["protocol"], persisted=True):
                resp = _row_to_response(row)
                if resp.enabled:
                    out.append(resp)
        else:
            out.append(_row_to_response(row))
    return out


def has_enabled_chat_provider(conn: sqlite3.Connection) -> bool:
    from ...cloud import policy
    if policy.CLOUD:
        return any(
            p.enabled and (
                p.has_api_key
                or policy.is_personal_ollama(p.preset_id, p.protocol, p.base_url, persisted=True)
                or policy.is_personal_agy_cli(p.preset_id, p.protocol, persisted=True)
            )
            for p in list_providers(conn)
        )
    from .local_cli import local_cli_launch_path

    try:
        rows = conn.execute(
            "SELECT protocol, preset_id FROM provider_configs WHERE enabled = 1"
        ).fetchall()
    except sqlite3.OperationalError:
        return False
    for row in rows:
        if row["protocol"] != "local_cli":
            return True
        if local_cli_launch_path(str(row["preset_id"])) is not None:
            return True
    return False


def get_provider_runtime(
    conn: sqlite3.Connection, provider_id: str, *, require_enabled: bool = True
) -> ProviderRuntimeConfig:
    row = conn.execute(
        "SELECT id, preset_id, name, protocol, base_url, api_key_encrypted, "
        "enabled, models_json, extra_json "
        "FROM provider_configs WHERE id = ?",
        (provider_id,),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "provider_not_found", "未找到指定的模型厂商配置。")
    cfg = _row_to_runtime(row)
    if require_enabled and not cfg.enabled:
        raise WorkspaceError(503, "provider_unavailable", f"模型厂商「{cfg.name}」当前已禁用。")
    return cfg


def create_provider(
    conn: sqlite3.Connection, payload: ProviderCreatePayload
) -> ProviderConfigResponse:
    preset = PRESET_BY_ID.get(payload.preset_id)
    protocol: ProviderProtocol = (
        payload.protocol
        if payload.protocol is not None
        else (preset.protocol if preset is not None else "openai_compat")
    )
    from ...cloud import policy
    if policy.CLOUD and (protocol in ("codex_siwc", "local_cli") or payload.extra):
        policy.forbidden()
    raw_base_url = (
        payload.base_url
        if payload.base_url is not None
        else (preset.default_base_url if preset is not None else "")
    )
    base_url = validate_base_url(
        raw_base_url, allow_empty=(protocol in ("codex_siwc", "local_cli"))
    )
    models = (
        payload.models
        if payload.models is not None
        else (list(preset.default_models) if preset is not None else [])
    )
    policy.provider(protocol, base_url)
    if payload.preset_id == "agy_cli":
        from .local_cli import fold_agy_cli_models

        models = fold_agy_cli_models(models)
    if payload.preset_id in DIRECT_SEARCH_MODELS:
        models = [enrich_model_entry(m, provider_preset_id=payload.preset_id) for m in models]
    encrypted_key = encrypt_secret(payload.api_key) if payload.api_key.strip() else ""
    now = utc_now()
    provider_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO provider_configs "
        "(id, preset_id, name, protocol, base_url, api_key_encrypted, enabled, "
        "models_json, extra_json, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            provider_id,
            payload.preset_id,
            payload.name.strip(),
            protocol,
            base_url,
            encrypted_key,
            1 if payload.enabled else 0,
            json.dumps([m.model_dump(mode="json") for m in models], ensure_ascii=False),
            json.dumps(payload.extra or {}, ensure_ascii=False),
            now,
            now,
        ),
    )
    row = conn.execute(
        "SELECT id, preset_id, name, protocol, base_url, api_key_encrypted, "
        "enabled, models_json, extra_json, created_at, updated_at "
        "FROM provider_configs WHERE id = ?",
        (provider_id,),
    ).fetchone()
    assert row is not None
    created = _row_to_response(row)
    # The provider INSERT and this decision share the same SQLite write lock.
    # Inspect the actual slot (including hidden subscription bindings), never
    # the filtered client overview. A saved but explicitly empty slot is free.
    if (created.enabled and protocol not in ("local_cli", "codex_siwc")
            and (created.has_api_key or not preset or not preset.requires_api_key)
            and not conn.execute("SELECT 1 FROM provider_configs WHERE id <> ? LIMIT 1", (provider_id,)).fetchone()):
        model = next((m for m in created.models if m.id.strip() and is_text_chat_capable(m)), None)
        if model:
            conn.execute(
                "INSERT INTO capability_slots (slot, provider_id, model_id, config_json, updated_at) "
                "VALUES ('chat', ?, ?, '{}', ?) "
                "ON CONFLICT(slot) DO UPDATE SET provider_id=excluded.provider_id, "
                "model_id=excluded.model_id, updated_at=excluded.updated_at "
                "WHERE capability_slots.provider_id IS NULL AND capability_slots.model_id='' "
                "AND capability_slots.config_json='{}'",
                (provider_id, model.id, now),
            )
    return created


def update_provider(
    conn: sqlite3.Connection, provider_id: str, payload: ProviderUpdatePayload
) -> ProviderConfigResponse:
    existing = conn.execute(
        "SELECT id, preset_id, name, protocol, base_url, api_key_encrypted, "
        "enabled, models_json, extra_json, created_at, updated_at "
        "FROM provider_configs WHERE id = ?",
        (provider_id,),
    ).fetchone()
    if existing is None:
        raise WorkspaceError(404, "provider_not_found", "未找到指定的模型厂商配置。")

    next_name = payload.name.strip() if payload.name is not None else str(existing["name"])
    next_protocol = payload.protocol if payload.protocol is not None else existing["protocol"]
    from ...cloud import policy
    if policy.CLOUD and (existing["protocol"] in ("local_cli", "codex_siwc") or next_protocol in ("codex_siwc", "local_cli") or payload.extra):
        policy.forbidden()
    if next_protocol == "codex_siwc" and existing["protocol"] != "codex_siwc":
        raise WorkspaceError(422, "invalid_input", "无法将外部厂商协议修改为本机 Codex 订阅。")
    next_base_url = (
        validate_base_url(
            payload.base_url, allow_empty=(next_protocol in ("codex_siwc", "local_cli"))
        )
        if payload.base_url is not None
        else str(existing["base_url"])
    )
    policy.provider(next_protocol, next_base_url)
    new_key = (payload.api_key or "").strip()
    if payload.clear_api_key:
        next_encrypted = ""
    elif new_key:
        next_encrypted = encrypt_secret(new_key)
    elif policy.CLOUD and next_base_url != existing["base_url"]:
        policy.forbidden()
    else:
        next_encrypted = str(existing["api_key_encrypted"] or "")

    next_enabled = (
        (1 if payload.enabled else 0)
        if payload.enabled is not None
        else int(existing["enabled"])
    )
    next_models_json = str(existing["models_json"])
    if payload.models is not None:
        models = payload.models
        if existing["preset_id"] == "agy_cli":
            from .local_cli import fold_agy_cli_models

            models = fold_agy_cli_models(models)
        if existing["preset_id"] in DIRECT_SEARCH_MODELS:
            models = [enrich_model_entry(m, provider_preset_id=existing["preset_id"]) for m in models]
        next_models_json = json.dumps([m.model_dump(mode="json") for m in models], ensure_ascii=False)
    next_extra_json = (
        json.dumps(payload.extra, ensure_ascii=False)
        if payload.extra is not None
        else str(existing["extra_json"])
    )
    now = utc_now()
    conn.execute(
        "UPDATE provider_configs "
        "SET name = ?, protocol = ?, base_url = ?, api_key_encrypted = ?, enabled = ?, "
        "    models_json = ?, extra_json = ?, updated_at = ? "
        "WHERE id = ?",
        (
            next_name,
            next_protocol,
            next_base_url,
            next_encrypted,
            next_enabled,
            next_models_json,
            next_extra_json,
            now,
            provider_id,
        ),
    )
    row = conn.execute(
        "SELECT id, preset_id, name, protocol, base_url, api_key_encrypted, "
        "enabled, models_json, extra_json, created_at, updated_at "
        "FROM provider_configs WHERE id = ?",
        (provider_id,),
    ).fetchone()
    assert row is not None
    return _row_to_response(row)


def delete_provider(conn: sqlite3.Connection, provider_id: str) -> None:
    from ...cloud import policy
    if policy.CLOUD and conn.execute(
        "SELECT 1 FROM provider_configs WHERE id=? AND protocol IN ('codex_siwc','local_cli')", (provider_id,)
    ).fetchone():
        policy.forbidden()
    # Preserve a provider-only memory selection as unavailable after ON DELETE SET NULL.
    # Only clearing the slot explicitly may make it follow chat again.
    conn.execute(
        "UPDATE capability_slots SET config_json = ?, updated_at = ? "
        "WHERE slot = 'memory' AND provider_id = ? AND model_id = ''",
        (json.dumps({"unavailable": True}), utc_now(), provider_id),
    )
    cur = conn.execute("DELETE FROM provider_configs WHERE id = ?", (provider_id,))
    if cur.rowcount == 0:
        raise WorkspaceError(404, "provider_not_found", "未找到指定的模型厂商配置。")


def list_capability_slots(conn: sqlite3.Connection) -> list[SlotBinding]:
    from ...cloud.policy import CLOUD
    from .local_cli import local_cli_launch_path
    rows_by_slot: dict[str, sqlite3.Row] = {}
    try:
        rows = conn.execute(
            "SELECT s.slot, s.provider_id, p.preset_id, p.protocol, p.enabled AS provider_enabled, "
            "       p.name AS provider_name, s.model_id, s.config_json, s.updated_at "
            "FROM capability_slots AS s "
            "LEFT JOIN provider_configs AS p ON p.id = s.provider_id"
        ).fetchall()
        rows_by_slot = {str(r["slot"]): r for r in rows}
    except sqlite3.OperationalError:
        rows_by_slot = {}

    out: list[SlotBinding] = []
    for slot in CAPABILITY_SLOTS:
        row = rows_by_slot.get(slot)
        if row is None:
            out.append(SlotBinding(slot=slot))
        else:
            config = _parse_extra_json(row["config_json"])
            if slot == "web_search":
                from .web_search import load_search

                try:
                    search = load_search(conn)
                    config = search.public() if search else {}
                except WorkspaceError:
                    config = {"invalid": True}
            codex = not row["provider_id"] and config.get("provider_kind") == "codex_siwc"
            from ...cloud import policy as cloud_policy
            agy_slot_ok = bool(
                row["provider_id"]
                and cloud_policy.is_personal_agy_cli(row["preset_id"], row["protocol"], persisted=True)
                and bool(row["provider_enabled"])
                and local_cli_launch_path("agy_cli") is not None
            )
            if CLOUD and (
                (codex and not cloud_policy.local_codex())
                or row["protocol"] == "codex_siwc"
                or (row["protocol"] == "local_cli" and not agy_slot_ok)
            ):
                out.append(SlotBinding(slot=slot, config={"unavailable": True} if slot == "memory" else {}))
                continue
            if CLOUD and slot != "web_search":
                config = {"unavailable": True} if slot == "memory" and config.get("unavailable") is True else {}
            out.append(
                SlotBinding(
                    slot=slot,
                    provider_kind="codex_siwc" if codex else None,
                    provider_id=str(row["provider_id"]) if row["provider_id"] else None,
                    provider_name="Codex 官方订阅" if codex else row["provider_name"],
                    model_id=str(row["model_id"] or ""),
                    config=config,
                    updated_at=str(row["updated_at"]) if row["updated_at"] else None,
                )
            )
    return out


def save_capability_slots(
    conn: sqlite3.Connection, items: list[SlotUpdateItem]
) -> list[SlotBinding]:
    now = utc_now()
    for item in items:
        from ...cloud import policy
        if policy.CLOUD and item.slot == "web_search":
            policy.forbidden()
        if policy.CLOUD and item.provider_kind:
            if not (policy.local_codex() and item.provider_kind == "codex_siwc"):
                policy.forbidden()
            from ..knowledge.provider import is_responses_available
            if not is_responses_available():
                policy.forbidden()
        if item.slot == "web_search":
            raise WorkspaceError(422, "invalid_input", "请通过独立的联网搜索设置管理此槽位。")
        pid = item.provider_id.strip() if isinstance(item.provider_id, str) and item.provider_id.strip() else None
        config = {} if policy.CLOUD else dict(item.config)
        config.pop("provider_kind", None)
        if item.provider_kind == "codex_siwc":
            if pid is not None or item.slot not in ("chat", "chat_backup", "memory", "reasoning", "critic", "vision"):
                raise WorkspaceError(422, "invalid_input", "Codex 订阅仅支持对话、备用对话、学情整理、推理、独立审题和视觉槽位。")
            config["provider_kind"] = "codex_siwc"
        if pid is not None:
            exists = conn.execute(
                "SELECT preset_id, protocol, enabled FROM provider_configs WHERE id = ?", (pid,)
            ).fetchone()
            if exists is None:
                raise WorkspaceError(
                    404, "provider_not_found", f"槽位 {item.slot} 绑定的模型厂商不存在。"
                )
            if policy.CLOUD:
                if exists["protocol"] == "codex_siwc":
                    policy.forbidden()
                if exists["protocol"] == "local_cli":
                    from .local_cli import local_cli_launch_path

                    if not (
                        policy.is_personal_agy_cli(
                            exists["preset_id"], exists["protocol"], persisted=True
                        )
                        and int(exists["enabled"])
                        and local_cli_launch_path("agy_cli") is not None
                    ):
                        policy.forbidden()
            if policy.CLOUD and policy.PERSONAL and not int(exists["enabled"]):
                policy.forbidden()
            if exists["protocol"] == "local_cli" and item.slot not in ("chat", "chat_backup", "memory", "reasoning", "critic"):
                raise WorkspaceError(422, "invalid_input", "本机 CLI 只支持文本对话与推理。")
        conn.execute(
            "INSERT INTO capability_slots (slot, provider_id, model_id, config_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(slot) DO UPDATE SET "
            "  provider_id = excluded.provider_id, "
            "  model_id = excluded.model_id, "
            "  config_json = excluded.config_json, "
            "  updated_at = excluded.updated_at",
            (
                item.slot,
                pid,
                item.model_id.strip(),
                json.dumps(config, ensure_ascii=False),
                now,
            ),
        )
    return list_capability_slots(conn)


def get_codex_slot_model(conn: sqlite3.Connection, slot: CapabilitySlot) -> str | None:
    """Read a SIWC binding; an empty string explicitly requests its catalog default."""
    try:
        row = conn.execute(
            "SELECT model_id, config_json FROM capability_slots WHERE slot = ? AND provider_id IS NULL",
            (slot,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is not None and _parse_extra_json(row["config_json"]).get("provider_kind") == "codex_siwc":
        return str(row["model_id"] or "").strip()
    return None


def has_slot_binding(conn: sqlite3.Connection, slot: CapabilitySlot) -> bool:
    """An unavailable or orphaned binding is not permission to try another provider."""
    row = conn.execute(
        "SELECT provider_id, model_id, config_json FROM capability_slots WHERE slot = ?", (slot,)
    ).fetchone()
    return bool(row and (row["provider_id"] or row["model_id"]
                         or _parse_extra_json(row["config_json"]).get("provider_kind")))


def resolve_slot_runtime(
    conn: sqlite3.Connection, slot: CapabilitySlot
) -> tuple[ProviderRuntimeConfig, str, dict[str, Any]] | None:
    """Resolve an active capability slot to (ProviderRuntimeConfig, model_id, config) or None."""
    try:
        row = conn.execute(
            "SELECT s.provider_id, s.model_id, s.config_json "
            "FROM capability_slots AS s "
            "WHERE s.slot = ?",
            (slot,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None or not row["provider_id"]:
        return None
    try:
        runtime = get_provider_runtime(conn, str(row["provider_id"]), require_enabled=True)
    except WorkspaceError:
        return None
    if runtime.protocol == "local_cli" and slot not in ("chat", "chat_backup", "memory", "reasoning", "critic"):
        return None
    model_id = str(row["model_id"] or "").strip()
    if model_id:
        entry = runtime.find_model(model_id)
        # Explicit TTS slot binding is a supported opt-in even when the model is
        # unchecked in the general chat catalog (e.g. OpenRouter audio models).
        if entry is not None and not entry.enabled and slot != "tts":
            return None
        if runtime.models and entry is None and slot in (
            "chat", "chat_backup", "reasoning", "vision", "memory", "critic",
        ):
            return None
    elif runtime.models:
        enabled_models = [m for m in runtime.models if m.enabled]
        if not enabled_models:
            return None
        target_slot = "chat" if slot in ("chat_backup", "memory", "critic") else slot
        matching = [m for m in enabled_models if target_slot in m.slots]
        model_id = matching[0].id if matching else enabled_models[0].id
    if not model_id:
        return None
    return runtime, model_id, _parse_extra_json(row["config_json"])
