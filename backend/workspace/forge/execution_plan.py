"""Unified Forge execution planning, model capability registry, and prompt skeleton.

Single source of truth for token budgets, thinking-vs-content sharing semantics,
context-window fit checks, and retry-safe hard limits across all 9 Forge tools
and all model providers/channels. Adapters translate an ExecutionPlan rather
than inventing ad-hoc token bumps.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any, Literal, Mapping

from ..common import WorkspaceError
from ..providers.registry import ProviderRuntimeConfig, infer_model_vendor, requires_reasoning

TaskProfile = Literal[
    "short_structured",
    "batched_list",
    "medium_content",
    "long_document",
    "code_artifact",
]

OutputLimitField = Literal["max_tokens", "max_completion_tokens", "maxOutputTokens"]
VolumeControlMode = Literal["token_cap", "chunk_prompt_timeout"]

_HIGH_REASONING_EFFORTS = frozenset({"high", "xhigh", "max", "ultra", "persistent"})
_OFF_REASONING_EFFORTS = frozenset({"off", "none", "disabled"})
_AUTO_REASONING_EFFORTS = frozenset({"", "auto", "default"})

# Default content+serialization token estimates (V), step ceilings, and timeouts per profile.
_PROFILE_DEFAULTS: dict[TaskProfile, dict[str, Any]] = {
    "short_structured": {
        "content_tokens": 2200,
        "min_unit_tokens": 512,
        "step_max_tokens": 12288,
        "timeout_base": 240.0,
        "timeout_high": 360.0,
        "thinking_reserve": {"low": 1024, "medium": 3072, "on": 3072, "high": 6144, "xhigh": 8192},
    },
    "batched_list": {
        "content_tokens": 4200,
        "min_unit_tokens": 768,
        "step_max_tokens": 20480,
        "timeout_base": 420.0,
        "timeout_high": 600.0,
        "thinking_reserve": {"low": 1536, "medium": 4096, "on": 4096, "high": 8192, "xhigh": 12288},
    },
    "medium_content": {
        "content_tokens": 5000,
        "min_unit_tokens": 1024,
        "step_max_tokens": 24576,
        "timeout_base": 420.0,
        "timeout_high": 600.0,
        "thinking_reserve": {"low": 2048, "medium": 5120, "on": 5120, "high": 10240, "xhigh": 14336},
    },
    "long_document": {
        "content_tokens": 11000,
        "min_unit_tokens": 1536,
        "step_max_tokens": 40960,
        "timeout_base": 900.0,
        "timeout_high": 1200.0,
        "thinking_reserve": {"low": 3072, "medium": 8192, "on": 8192, "high": 14336, "xhigh": 20480},
    },
    "code_artifact": {
        "content_tokens": 28672,
        "min_unit_tokens": 2048,
        "step_max_tokens": 65536,
        "timeout_base": 900.0,
        "timeout_high": 1200.0,
        "thinking_reserve": {"low": 4096, "medium": 16384, "on": 32768, "high": 24576, "xhigh": 32768},
    },
}

_SCHEMA_NAME_PROFILE_HINTS: dict[str, TaskProfile] = {
    "forge_book_outline": "short_structured",
    "forge_book_chapter_goal_suggest": "short_structured",
    "forge_book_chapter_compile": "long_document",
    "forge_book_block_rewrite": "medium_content",
    "forge_book_widget": "code_artifact",
    "forge_book_companion": "medium_content",
    "forge_ppt_outline": "short_structured",
    "forge_ppt_batch_plan": "short_structured",
    "forge_presentation_deck": "long_document",
    "forge_presentation_convert": "long_document",
    "forge_presentation_refine": "medium_content",
    "forge_presentation_visual_svg": "code_artifact",
    "forge_exam_blueprint": "short_structured",
    "forge_quiz_blueprint": "short_structured",
    "forge_l2_sandbox_scripts": "short_structured",
    "forge_l3_blind_solve": "medium_content",
    "forge_l3_review": "short_structured",
    "forge_l3_quiz_review": "short_structured",
    "forge_l3_exam_repair": "medium_content",
    "forge_l3_quiz_repair": "medium_content",
    "forge_exam_paper": "long_document",
    "forge_exam_refine": "long_document",
    "forge_report": "long_document",
    "forge_report_refine": "medium_content",
    "forge_mindmap": "medium_content",
    "forge_mindmap_refine": "medium_content",
    "forge_interactive_quiz": "batched_list",
    "forge_flashcards_batch": "batched_list",
    "forge_audio_script": "batched_list",
    "forge_interactive_html": "code_artifact",
    "forge_interactive_html_refine": "code_artifact",
    "forge_interactive_html_repair": "medium_content",
}

_STRICT_SCHEMA_PRESETS = frozenset({"openai", "openrouter", "xai", "fireworks", "together"})
_LOCAL_INFERENCE_PRESETS = frozenset({"ollama", "lmstudio", "vllm"})
_KNOWN_PRESETS = frozenset(
    {
        "codex_siwc",
        "openai",
        "anthropic",
        "claude_coding",
        "gemini",
        "deepseek",
        "qwen",
        "qwen_coding",
        "siliconflow",
        "zhipu",
        "zhipu_coding",
        "volcengine",
        "volcengine_coding",
        "openrouter",
        "xai",
        "fireworks",
        "together",
        "moonshot",
        "kimi_coding",
        "minimax",
        "minimax_coding",
        "ollama",
        "lmstudio",
        "vllm",
        "local_cli",
        "claude_cli",
        "codex_cli",
        "gemini_cli",
        "agy_cli",
        "qwen_cli",
        "kimi_cli",
    }
)


@dataclass(frozen=True, slots=True)
class ModelCapabilitySpec:
    """Normalized capability profile for a provider/channel + model route."""

    provider_kind: str  # "hub" | "codex_siwc"
    protocol: str  # "openai_compat" | "anthropic" | "gemini" | "local_cli" | "codex_siwc"
    preset_id: str
    vendor: str
    model_id: str
    context_window: int
    max_output_tokens: int | None  # None when channel cannot enforce max_output_tokens
    thinking_shares_output_budget: bool
    supports_separate_thinking_budget: bool
    output_limit_field: OutputLimitField | None
    supports_strict_json_schema: bool
    supports_json_object: bool
    can_enforce_max_output_tokens: bool
    volume_control_mode: VolumeControlMode
    default_thinking_enabled: bool
    always_thinking: bool
    is_unknown_route: bool = False
    recommended_batch_scale: float = 1.0


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    """Single computed execution budget & protocol contract for one Forge LLM step."""

    task_profile: TaskProfile
    capability: ModelCapabilitySpec
    reasoning_effort: str | None
    thinking_active: bool
    estimated_input_tokens: int
    estimated_content_tokens: int
    thinking_reserve_tokens: int
    tail_margin_tokens: int
    context_window: int
    context_safety_margin: int
    remaining_context_tokens: int
    max_output_tokens: int | None
    planned_target_tokens: int
    thinking_budget_tokens: int | None
    output_limit_field: OutputLimitField | None
    can_enforce_max_output_tokens: bool
    volume_control_mode: VolumeControlMode
    supports_strict_json_schema: bool
    compact_schema_contract: bool
    timeout_seconds: float
    enforce_hard_limit: bool = True
    user_max_tokens: int | None = None
    step_max_tokens: int | None = None
    fits_single_unit: bool = True
    recommended_batch_scale: float = 1.0
    ceiling_source: str = "desired"

    def to_generation_params(
        self, base_params: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        out: dict[str, Any] = dict(base_params or {})
        if self.can_enforce_max_output_tokens and self.max_output_tokens is not None:
            out["max_tokens"] = int(self.max_output_tokens)
        else:
            out.pop("max_tokens", None)
        return out


def estimate_text_tokens(text: str) -> int:
    """Conservative, CJK-aware token estimator for pre-flight context budgeting."""
    if not text:
        return 0
    cjk_count = 0
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0x3000 <= code <= 0x303F:
            cjk_count += 1
    non_cjk = len(text) - cjk_count
    # Chinese tokens average ~0.7–1.2 chars/token; conservative 1.25 prevents under-estimating input.
    # ASCII/code averages ~3.2 chars/token (~0.32 tokens/char).
    return max(1, int(math.ceil(cjk_count * 1.25 + non_cjk * 0.34)))


def profile_output_ceiling(profile: TaskProfile) -> int:
    return int(_PROFILE_DEFAULTS[profile]["step_max_tokens"])


def infer_task_profile_from_schema(schema_name: str | None) -> TaskProfile:
    key = (schema_name or "").strip().lower()
    if key in _SCHEMA_NAME_PROFILE_HINTS:
        return _SCHEMA_NAME_PROFILE_HINTS[key]
    if key.startswith("forge_presentation_deck"):
        return "long_document"
    if "outline" in key or "blueprint" in key or "review" in key:
        return "short_structured"
    if "quiz" in key or "flashcard" in key or "audio" in key:
        return "batched_list"
    if "html" in key or "widget" in key or "svg" in key:
        return "code_artifact"
    if "rewrite" in key or "mindmap" in key or "repair" in key:
        return "medium_content"
    return "long_document"


def _is_openai_reasoning_or_gpt5_family(model_l: str) -> bool:
    return any(tok in model_l for tok in ("o1", "o3", "o4", "gpt-5", "gpt-6"))


def _infer_always_thinking(vendor: str, model_l: str, preset_id: str) -> bool:
    if any(tok in model_l for tok in ("deepseek-reasoner", "deepseek-r1", "qwq-", "qvq-")):
        return True
    if preset_id in ("zhipu", "zhipu_coding") and "flashx" in model_l:
        return True
    if vendor == "google" and (
        ("gemini-2.5" in model_l and "pro" in model_l)
        or "gemini-3.1-pro" in model_l
        or "gemini-3-pro" in model_l
    ):
        return True
    return requires_reasoning(model_l)


def resolve_model_capability(
    *,
    provider_kind: str = "hub",
    cfg: ProviderRuntimeConfig | None = None,
    model_id: str = "",
    preset_id: str = "",
    protocol: str = "",
    reasoning_effort: str | None = None,
) -> ModelCapabilitySpec:
    """Resolve explicit capability limits & semantics for any provider/model route."""
    clean_model = (model_id or "").strip()
    model_l = clean_model.lower()
    eff_preset = (preset_id or (getattr(cfg, "preset_id", "") if cfg is not None else "") or "").strip().lower()
    eff_protocol = (protocol or (getattr(cfg, "protocol", "") if cfg is not None else "") or "").strip().lower()
    if provider_kind == "codex_siwc" or eff_preset == "codex_siwc" or eff_protocol == "codex_siwc":
        return ModelCapabilitySpec(
            provider_kind="codex_siwc",
            protocol="codex_siwc",
            preset_id="codex_siwc",
            vendor="openai",
            model_id=clean_model or "codex-default",
            context_window=200_000,
            max_output_tokens=None,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field=None,
            supports_strict_json_schema=True,
            supports_json_object=False,
            can_enforce_max_output_tokens=False,
            volume_control_mode="chunk_prompt_timeout",
            default_thinking_enabled=True,
            always_thinking=False,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    model_entry = cfg.find_model(clean_model) if (cfg is not None and hasattr(cfg, "find_model")) else None
    entry_ctx = getattr(model_entry, "context_window", None) if model_entry is not None else None
    entry_supports_reasoning = bool(getattr(model_entry, "supports_reasoning", False)) if model_entry is not None else False
    entry_default_effort = (getattr(model_entry, "default_reasoning_effort", None) or "").strip().lower()

    vendor = (
        (getattr(model_entry, "vendor", "") if model_entry is not None else "")
        or infer_model_vendor(clean_model, eff_preset)
        or "unknown"
    ).strip().lower()

    # Local CLI channels cannot enforce max_output_tokens over wire
    if eff_protocol == "local_cli" or eff_preset.endswith("_cli"):
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol="local_cli",
            preset_id=eff_preset or "local_cli",
            vendor=vendor,
            model_id=clean_model,
            context_window=int(entry_ctx or 128_000),
            max_output_tokens=None,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field=None,
            supports_strict_json_schema=False,
            supports_json_object=False,
            can_enforce_max_output_tokens=False,
            volume_control_mode="chunk_prompt_timeout",
            default_thinking_enabled=False,
            always_thinking=False,
            is_unknown_route=False,
            recommended_batch_scale=0.8,
        )

    eff_norm = (reasoning_effort or "").strip().lower()
    always_think = _infer_always_thinking(vendor, model_l, eff_preset)

    # Direct Anthropic protocol
    if eff_protocol == "anthropic" or eff_preset in ("anthropic", "claude_coding"):
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol="anthropic",
            preset_id=eff_preset or "anthropic",
            vendor="anthropic",
            model_id=clean_model,
            context_window=int(entry_ctx or 200_000),
            max_output_tokens=64_000,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=True,
            output_limit_field="max_tokens",
            supports_strict_json_schema=False,
            supports_json_object=False,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=bool(entry_default_effort and entry_default_effort not in _OFF_REASONING_EFFORTS),
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # Direct Gemini protocol
    if eff_protocol == "gemini" or eff_preset == "gemini":
        is_g25_or_g3 = "gemini-2.5" in model_l or "gemini-3" in model_l
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol="gemini",
            preset_id=eff_preset or "gemini",
            vendor="google",
            model_id=clean_model,
            context_window=int(entry_ctx or 1_000_000),
            max_output_tokens=65_536 if is_g25_or_g3 else 8_192,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=("gemini-2.5" in model_l),
            output_limit_field="maxOutputTokens",
            supports_strict_json_schema=False,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=is_g25_or_g3,
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # DeepSeek direct
    if eff_preset == "deepseek" or (vendor == "deepseek" and eff_preset not in ("openrouter", "siliconflow", "ollama", "lmstudio", "vllm")):
        is_legacy_chat = "deepseek-chat" in model_l and eff_norm in _OFF_REASONING_EFFORTS
        thinking_off_explicit = eff_norm in _OFF_REASONING_EFFORTS and not always_think
        max_out = 8_192 if (is_legacy_chat or ("deepseek-chat" in model_l and thinking_off_explicit)) else 65_536
        default_think = (
            True
            if (always_think or "flash" in model_l or entry_default_effort == "on")
            else entry_supports_reasoning
        )
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id=eff_preset or "deepseek",
            vendor="deepseek",
            model_id=clean_model,
            context_window=int(entry_ctx or 128_000),
            max_output_tokens=max_out,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field="max_tokens",
            supports_strict_json_schema=False,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=default_think,
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # Qwen / SiliconFlow
    if eff_preset in ("qwen", "qwen_coding", "siliconflow"):
        max_out = 32_768 if ("qwen3" in model_l or "qwq" in model_l or "deepseek" in model_l) else 16_384
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id=eff_preset,
            vendor=vendor if vendor != "unknown" else "qwen",
            model_id=clean_model,
            context_window=int(entry_ctx or 128_000),
            max_output_tokens=max_out,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=True,
            output_limit_field="max_tokens",
            supports_strict_json_schema=False,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=bool(always_think or entry_default_effort in ("on", "medium", "high")),
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # Zhipu GLM
    if eff_preset in ("zhipu", "zhipu_coding"):
        max_out = 32_768 if any(tok in model_l for tok in ("glm-4.5", "glm-4.6", "glm-4.7", "glm-5", "flashx", "z1")) else 16_384
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id=eff_preset,
            vendor="zhipu",
            model_id=clean_model,
            context_window=int(entry_ctx or 128_000),
            max_output_tokens=max_out,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field="max_tokens",
            supports_strict_json_schema=False,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=bool(always_think or entry_default_effort == "on"),
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # Volcengine (Doubao / Seed)
    if eff_preset in ("volcengine", "volcengine_coding"):
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id=eff_preset,
            vendor="volcengine",
            model_id=clean_model,
            context_window=int(entry_ctx or 128_000),
            max_output_tokens=32_768,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field="max_tokens",
            supports_strict_json_schema=False,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=bool(entry_default_effort == "on"),
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # Direct OpenAI / xAI
    if eff_preset in ("openai", "xai"):
        is_modern_reasoning = _is_openai_reasoning_or_gpt5_family(model_l) or "grok-3" in model_l or "grok-4" in model_l
        limit_field: OutputLimitField = "max_completion_tokens" if (eff_preset == "openai" and _is_openai_reasoning_or_gpt5_family(model_l)) else "max_tokens"
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id=eff_preset,
            vendor="openai" if eff_preset == "openai" else "xai",
            model_id=clean_model,
            context_window=int(entry_ctx or (200_000 if is_modern_reasoning else 128_000)),
            max_output_tokens=65_536 if is_modern_reasoning else 16_384,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field=limit_field,
            supports_strict_json_schema=True,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=bool(always_think or _is_openai_reasoning_or_gpt5_family(model_l)),
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # OpenRouter aggregator (derives output limit & field from underlying vendor/model)
    if eff_preset == "openrouter":
        if vendor == "google":
            max_out, ctx = 65_536, 1_000_000
        elif vendor == "anthropic":
            max_out, ctx = 64_000, 200_000
        elif vendor == "openai":
            max_out = 65_536 if _is_openai_reasoning_or_gpt5_family(model_l) else 16_384
            ctx = 200_000 if _is_openai_reasoning_or_gpt5_family(model_l) else 128_000
        elif vendor == "deepseek":
            max_out, ctx = 65_536, 128_000
        elif vendor in ("qwen", "zhipu"):
            max_out, ctx = 32_768, 128_000
        else:
            max_out, ctx = 16_384, 128_000
        limit_field = "max_completion_tokens" if _is_openai_reasoning_or_gpt5_family(model_l) else "max_tokens"
        supports_strict = vendor in ("openai", "xai", "google")
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id="openrouter",
            vendor=vendor,
            model_id=clean_model,
            context_window=int(entry_ctx or ctx),
            max_output_tokens=max_out,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field=limit_field,
            supports_strict_json_schema=supports_strict,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=bool(always_think or entry_default_effort not in ("", "off", "none")),
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=1.0,
        )

    # Local inference servers (Ollama / LM Studio / vLLM)
    if eff_preset in _LOCAL_INFERENCE_PRESETS:
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id=eff_preset,
            vendor=vendor,
            model_id=clean_model,
            context_window=int(entry_ctx or 32_768),
            max_output_tokens=8_192,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field="max_tokens",
            supports_strict_json_schema=False,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=always_think,
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=0.6,
        )

    # Known third-party OpenAI-compat presets (fireworks, together, moonshot, minimax)
    if eff_preset in _KNOWN_PRESETS:
        return ModelCapabilitySpec(
            provider_kind="hub",
            protocol=eff_protocol or "openai_compat",
            preset_id=eff_preset,
            vendor=vendor,
            model_id=clean_model,
            context_window=int(entry_ctx or 128_000),
            max_output_tokens=16_384,
            thinking_shares_output_budget=True,
            supports_separate_thinking_budget=False,
            output_limit_field="max_tokens",
            supports_strict_json_schema=eff_preset in _STRICT_SCHEMA_PRESETS,
            supports_json_object=True,
            can_enforce_max_output_tokens=True,
            volume_control_mode="token_cap",
            default_thinking_enabled=always_think,
            always_thinking=always_think,
            is_unknown_route=False,
            recommended_batch_scale=0.85,
        )

    # Unknown / custom route: conservative shared-budget + small-batch starting point
    return ModelCapabilitySpec(
        provider_kind=provider_kind,
        protocol=eff_protocol or "openai_compat",
        preset_id=eff_preset or "custom",
        vendor=vendor,
        model_id=clean_model,
        context_window=int(entry_ctx or 64_000),
        max_output_tokens=16_384,
        thinking_shares_output_budget=True,
        supports_separate_thinking_budget=False,
        output_limit_field="max_tokens",
        supports_strict_json_schema=False,
        supports_json_object=True,
        can_enforce_max_output_tokens=True,
        volume_control_mode="token_cap",
        default_thinking_enabled=always_think,
        always_thinking=always_think,
        is_unknown_route=True,
        recommended_batch_scale=0.6,
    )


def _resolve_thinking_active(
    cap: ModelCapabilitySpec, reasoning_effort: str | None
) -> tuple[bool, str]:
    eff = (reasoning_effort or "").strip().lower()
    if cap.always_thinking:
        tier = eff if eff in ("low", "medium", "high", "xhigh") else "medium"
        return True, tier
    if eff in _OFF_REASONING_EFFORTS:
        return False, "off"
    if eff in _AUTO_REASONING_EFFORTS:
        if cap.default_thinking_enabled:
            return True, "medium"
        return False, "off"
    if eff in ("max", "ultra", "persistent"):
        return True, "xhigh"
    if eff in ("low", "medium", "high", "xhigh", "on"):
        return True, eff
    return cap.default_thinking_enabled, ("medium" if cap.default_thinking_enabled else "off")


def build_execution_plan(
    *,
    task_profile: TaskProfile,
    provider_kind: str = "hub",
    cfg: ProviderRuntimeConfig | None = None,
    model_id: str = "",
    preset_id: str = "",
    protocol: str = "",
    reasoning_effort: str | None = None,
    system_instructions: str = "",
    user_prompt: str = "",
    estimated_input_tokens: int | None = None,
    estimated_content_tokens: int | None = None,
    step_max_tokens: int | None = None,
    user_max_tokens: int | None = None,
    timeout_seconds: float | None = None,
    compact_schema_contract: bool = False,
    enforce_fit: bool = True,
    capability_override: ModelCapabilitySpec | None = None,
) -> ExecutionPlan:
    """Compute a single ExecutionPlan for a Forge LLM step.

    Hard output limit = min(user_limit, step_limit, model_output_limit, remaining_context).
    Never silently shrinks content or turns off thinking when a single unit cannot fit;
    instead raises WorkspaceError(422, "forge_context_budget_exceeded", ...) when enforce_fit=True.
    """
    cap = capability_override or resolve_model_capability(
        provider_kind=provider_kind,
        cfg=cfg,
        model_id=model_id,
        preset_id=preset_id,
        protocol=protocol,
        reasoning_effort=reasoning_effort,
    )
    prof = _PROFILE_DEFAULTS[task_profile]

    # 1. Input token estimation
    in_tokens = (
        int(estimated_input_tokens)
        if estimated_input_tokens is not None
        else estimate_text_tokens(system_instructions) + estimate_text_tokens(user_prompt) + 128
    )
    in_tokens = max(0, in_tokens)

    # 2. Content + serialization estimate V and minimum physical unit floor
    content_v = max(256, int(estimated_content_tokens or prof["content_tokens"]))
    min_unit_v = min(content_v, int(prof["min_unit_tokens"]))

    # 3. Thinking reserve R
    thinking_active, eff_tier = _resolve_thinking_active(cap, reasoning_effort)
    reserve_map: dict[str, int] = prof["thinking_reserve"]
    thinking_r = int(reserve_map.get(eff_tier, reserve_map["medium"])) if thinking_active else 0

    # 4. Tail margin M
    tail_m = max(512, int(round(content_v * 0.15)))

    # 5. Context safety margin & remaining context window
    ctx_safety = max(512, min(2048, int(round(cap.context_window * 0.02))))
    remaining_ctx = cap.context_window - in_tokens - ctx_safety

    # 6. Desired budget (shared vs confirmed independent)
    if cap.thinking_shares_output_budget:
        desired = content_v + thinking_r + tail_m
        min_required_total = min_unit_v + (min(thinking_r, 4096) if thinking_active else 0)
    else:
        desired = content_v + tail_m
        min_required_total = min_unit_v + (min(thinking_r, 4096) if thinking_active else 0)

    effective_step_max = int(step_max_tokens) if step_max_tokens is not None else int(prof["step_max_tokens"])
    effective_user_max = int(user_max_tokens) if user_max_tokens is not None else None

    # 7. Hard ceiling = min(user_limit, step_limit, model_output_limit, remaining_context)
    candidates: list[tuple[str, int]] = [("step_limit", effective_step_max), ("remaining_context", remaining_ctx)]
    if effective_user_max is not None:
        candidates.append(("user_limit", effective_user_max))
    if cap.max_output_tokens is not None:
        candidates.append(("model_output_limit", int(cap.max_output_tokens)))

    ceiling_source, hard_ceiling = min(candidates, key=lambda kv: kv[1])

    # 8. Fit validation — NEVER silently cut content or drop thinking when a single unit cannot fit!
    fits_single_unit = remaining_ctx >= min_required_total and hard_ceiling >= min_unit_v
    if cap.thinking_shares_output_budget and thinking_active:
        min_shared_floor = min_unit_v + min(thinking_r, 1024)
        if remaining_ctx < min_shared_floor:
            fits_single_unit = False
        if effective_user_max is not None and effective_user_max < min_shared_floor:
            fits_single_unit = False
    elif effective_user_max is not None and effective_user_max < min_unit_v:
        fits_single_unit = False

    if not fits_single_unit and enforce_fit:
        if remaining_ctx < min_required_total:
            raise WorkspaceError(
                422,
                "forge_context_budget_exceeded",
                f"当前输入上下文（约 {in_tokens:,} tokens）占用过多，剩余上下文空间（{max(0, remaining_ctx):,} tokens）"
                f"不足以完整容纳本步正文与思考预算（需至少 {min_required_total:,} tokens）。"
                "请先拆分章节/页数批次或精简无关参考资料后重试。",
            )
        raise WorkspaceError(
            422,
            "forge_context_budget_exceeded",
            f"当前输出上限（{max(0, hard_ceiling):,} tokens，受限于 {ceiling_source}）不足以容纳本步所需正文"
            f"（最低需 {min_unit_v:,} tokens）。请提高输出上限或拆小单批体量，系统不会静默削减正文或降级思考。",
        )

    planned_target = max(256, min(desired, max(256, hard_ceiling)))
    if desired <= hard_ceiling:
        ceiling_source = "desired"

    # Separate thinking budget for channels that support an explicit thinking_budget param
    thinking_budget: int | None = None
    if thinking_active and cap.supports_separate_thinking_budget and thinking_r > 0:
        if cap.thinking_shares_output_budget:
            # Ensure thinking_budget never starves planned_target (leave room for content_v)
            max_safe_think = max(1024, planned_target - max(1024, min(content_v, planned_target // 2)))
            thinking_budget = min(thinking_r, max_safe_think)
        else:
            thinking_budget = thinking_r

    # Timeout resolution
    is_high = (reasoning_effort or "").strip().lower() in _HIGH_REASONING_EFFORTS
    default_timeout = float(prof["timeout_high"] if is_high else prof["timeout_base"])
    eff_timeout = float(timeout_seconds) if timeout_seconds is not None else default_timeout

    return ExecutionPlan(
        task_profile=task_profile,
        capability=cap,
        reasoning_effort=(reasoning_effort or "").strip() or None,
        thinking_active=thinking_active,
        estimated_input_tokens=in_tokens,
        estimated_content_tokens=content_v,
        thinking_reserve_tokens=thinking_r,
        tail_margin_tokens=tail_m,
        context_window=cap.context_window,
        context_safety_margin=ctx_safety,
        remaining_context_tokens=remaining_ctx,
        max_output_tokens=planned_target if cap.can_enforce_max_output_tokens else None,
        planned_target_tokens=planned_target,
        thinking_budget_tokens=thinking_budget,
        output_limit_field=cap.output_limit_field,
        can_enforce_max_output_tokens=cap.can_enforce_max_output_tokens,
        volume_control_mode=cap.volume_control_mode,
        supports_strict_json_schema=cap.supports_strict_json_schema,
        compact_schema_contract=compact_schema_contract and not cap.supports_strict_json_schema,
        timeout_seconds=eff_timeout,
        enforce_hard_limit=True,
        user_max_tokens=effective_user_max,
        step_max_tokens=effective_step_max,
        fits_single_unit=fits_single_unit,
        recommended_batch_scale=cap.recommended_batch_scale,
        ceiling_source=ceiling_source,
    )


def resolve_unplanned_hub_token_budget(
    *,
    preset_id: str,
    protocol: str,
    model: str,
    req_max_tokens: int | None,
    thinking_shared_budget: bool,
    qwen_thinking_active: bool = False,
    qwen_thinking_budget: int | None = None,
    anthropic_adaptive: bool = False,
    anthropic_thinking_budget: int | None = None,
    gemini_thinking_active: bool = False,
) -> int | None:
    """Centralized fallback budget resolver for non-Forge/legacy direct hub calls without an ExecutionPlan."""
    pid = (preset_id or "").strip().lower()
    if protocol == "anthropic":
        base = int(req_max_tokens or 8192)
        if anthropic_adaptive:
            return max(base, 32768)
        if anthropic_thinking_budget:
            return max(base, int(anthropic_thinking_budget) + 16384)
        return base
    if protocol == "gemini":
        if req_max_tokens is None:
            return None
        base = int(req_max_tokens)
        if gemini_thinking_active and base < 65536:
            return 65536
        return base
    # openai_compat
    if req_max_tokens is None:
        if thinking_shared_budget and pid == "deepseek":
            return 65536
        return None
    base = int(req_max_tokens)
    if thinking_shared_budget and base < 65536:
        return 65536
    if qwen_thinking_active:
        t_budget = int(qwen_thinking_budget or 8192)
        return max(base, t_budget + 16384)
    return base


def assemble_forge_prompt(
    *,
    goal: str,
    grounding: str = "",
    depth: str = "",
    output_contract: str = "",
    done_criteria: str = "",
    style: str = "",
    extras: tuple[str, ...] = (),
) -> str:
    """Unified concise prompt skeleton across Forge tools: Goal + Sources + Depth + Contract + Done."""
    sections: list[str] = []
    if goal.strip():
        sections.append(f"【目标】\n{goal.strip()}")
    if grounding.strip():
        sections.append(f"【来源与忠实度】\n{grounding.strip()}")
    if style.strip():
        sections.append(style.strip())
    if depth.strip():
        sections.append(f"【深度与篇幅】\n{depth.strip()}")
    if output_contract.strip():
        sections.append(f"【输出契约】\n{output_contract.strip()}")
    if done_criteria.strip():
        sections.append(f"【完成条件】\n{done_criteria.strip()}")
    for extra in extras:
        if extra and extra.strip():
            sections.append(extra.strip())
    return "\n\n".join(sections)


def strip_unlimited_wording(text: str) -> str:
    """Guard helper to verify no legacy unlimited-wording regressions remain in prompts."""
    return re.sub(r"彻底不设硬?性?字数上限|不限定字数上限|不设硬性字数上限", "按目标篇幅合理展开", text)
