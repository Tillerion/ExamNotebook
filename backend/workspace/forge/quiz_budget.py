"""Opt-in Forge generation budgets. No discovery, downloads or user-supplied capability claims."""
from __future__ import annotations

from collections import defaultdict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
import re
from pathlib import Path
import time
from typing import Any

from ..common import WorkspaceError
from ..providers.registry import PRESET_BY_ID
from .execution_plan import estimate_text_tokens


@dataclass(frozen=True)
class VerifiedCounter:
    tokenizer: Any
    input_limit: int
    framing: int
    expires: float
    recipient_revision: str
    model_id: str
    protocol: str = "openai_compat"

    def count(self, text: str) -> int:
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)


def verified_counter(target, window: int) -> VerifiedCounter | None:
    """An operator-provisioned, expiring attestation, not a model list hint.

    Only text-only Hub Chat Completions is supported. The attested framing
    allowance must cover the endpoint's template beyond the serialized body.
    """
    root = os.getenv("EXAMNOTEBOOK_QUIZ_PROFILE_DIR")
    cfg = getattr(target, "cfg", None)
    if (not root or not Path(root).is_absolute() or getattr(target, "kind", None) != "hub"
            or getattr(cfg, "protocol", "") != "openai_compat"):
        return None
    try:
        from tokenizers import Tokenizer
        profile = json.loads((Path(root) / "profile.json").read_bytes())
        entry = cfg.find_model(target.model_id)
        if (not cfg.recipient_revision or profile["recipient_revision"] != cfg.recipient_revision
                or profile["model"] != target.model_id or not entry or not entry.enabled
                or not window == profile["context_window"] == entry.context_window
                or not math.isfinite(profile["verified_until"]) or profile["verified_until"] <= time.time()
                or any(type(profile[k]) is not int or profile[k] <= 0 for k in
                       ("model_input", "gateway_input", "framing_tokens", "context_window"))):
            return None
        data = (Path(root) / "tokenizer.json").read_bytes()
        if hashlib.sha256(data).hexdigest() != profile["tokenizer_sha256"]:
            return None
        tokenizer = Tokenizer.from_buffer(data)
        tokenizer.no_padding()
        tokenizer.no_truncation()
        counter = VerifiedCounter(tokenizer, min(profile["model_input"], profile["gateway_input"]),
                                  profile["framing_tokens"], profile["verified_until"],
                                  cfg.recipient_revision, target.model_id)
        # A broken graph may collapse every input to a single unknown token.
        # These probes are sanity checks, not a substitute for operator verification.
        if any(counter.count(probe * 32) <= counter.count(probe) for probe in
               ("检查测验目的与依据。", "Test X=42; (a+b) / 17.")):
            return None
        return counter
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None
    except Exception:
        # Invalid local tokenizer graphs can raise native binding exceptions.
        return None


@dataclass(frozen=True)
class EstimatedCounter:
    input_limit: int
    recipient_revision: str
    model_id: str
    protocol: str
    framing: int = 4096
    expires: float = math.inf

    def count(self, text: str) -> int:
        return self.estimate(text)

    @staticmethod
    def estimate(text: str) -> int:
        # Local estimate only. Penalize symbol-heavy formulae and code, and
        # account for non-ASCII scripts omitted by the generic Forge heuristic.
        ascii_words = len(re.sub(r"[^a-zA-Z0-9 ]", "", text))
        ascii_size = len(text.encode("ascii", errors="ignore"))
        non_ascii = len(text) - ascii_size
        cost = ascii_words * .4 + (ascii_size - ascii_words) + non_ascii * 1.25
        return math.ceil(math.ceil(cost) * 1.25)


def _preset_counter(target, window):
    cfg = getattr(target, "cfg", None)
    if not cfg or getattr(target, "kind", None) != "hub" or not getattr(cfg, "enabled", False):
        return None
    preset = PRESET_BY_ID.get(getattr(cfg, "preset_id", None))
    if not preset or getattr(cfg, "protocol", None) != preset.protocol:
        return None
    known = next((m for m in preset.default_models if m.id == target.model_id and m.enabled), None)
    if not known or not callable(getattr(cfg, "find_model", None)):
        return None
    entry = cfg.find_model(target.model_id)
    if not entry or not entry.enabled:
        return None
    limit = min(window, known.context_window or 0, entry.context_window or 0)
    if limit < 1_000_000:
        return None
    return EstimatedCounter(limit, cfg.recipient_revision, target.model_id, cfg.protocol)


def _input_limit(cfg, default):
    # Runtime metadata can tighten a built-in ceiling, never establish one.
    extra = getattr(cfg, "extra", {}) or {}
    limits = [extra.get(key) for key in ("gateway_input", "model_input", "max_input_tokens")]
    return min([default] + [v for v in limits if type(v) is int and v > 0])


def with_quiz_budget(base, target, tier, *, ceiling=20480):
    if tier is None:
        return base
    if tier not in ("standard", "extended"):
        raise ValueError("unknown quiz budget tier")
    window = base.context_window or 0
    counter = verified_counter(target, window) or _preset_counter(target, window)
    if isinstance(counter, EstimatedCounter):
        # The catalog bounds the complete window even if the configured model
        # advertises a larger value. A gateway input limit is a separate cap.
        window = counter.input_limit
        base = replace(base, context_window=window)
    if counter:
        counter = replace(counter, input_limit=_input_limit(target.cfg, counter.input_limit))
    if not counter or window < 1_000_000:
        return replace(base, counter=counter, budget_tier=tier,
                       budget_note=f"未确认百万窗口，标准与扩展均限 {base.max_chars:,} 字。")
    # The task profile ceiling already includes shared thinking. Reserve
    # system/schema, skills, blueprint, history and question list once, then
    # recheck their actual serialized values at the transport boundary.
    allowance = min(counter.input_limit, window - ceiling) - 2048 - counter.framing - 16384
    if allowance < 512:
        raise WorkspaceError(422, "forge_context_budget_exceeded", "网关输入上限不足，请减少请求或更换模型。")
    cap = min(400000 if tier == "extended" else 200000, allowance)
    method = "保守估算，含冗余，非实测" if isinstance(counter, EstimatedCounter) else "已匹配本地分词器计数"
    # max_chars is only a memory guard for the candidate pool, never a token count.
    return replace(base, max_chars=8_000_000, max_chunks=24000, token_limit=cap, counter=counter,
                   budget_tier=tier, budget_note=f"原文上限 {cap:,} tokens（{method}）。")


def fit_chunks(bundle, budget, trace):
    """Round-robin complete chunks to preserve source coverage under token limits."""
    if not budget.token_limit:
        return bundle
    if not bundle.chunks:
        if bundle.conversation_excerpts and budget.counter.count(bundle.render_prompt_context()) > budget.token_limit:
            raise WorkspaceError(422, "forge_context_budget_exceeded", "选定对话超出生成输入预算。")
        return bundle
    queues = defaultdict(deque)
    for i, chunk in enumerate(bundle.chunks):
        queues[chunk.source_id].append((i, chunk))
    chosen = set()
    count = budget.counter.count
    # Include citation wrappers, outline and conversations. No hidden 600-chunk cap.
    empty = replace(bundle, chunks=[], free_generation=True)
    cost = count(empty.render_prompt_context()) if bundle.outline_digest or bundle.conversation_excerpts else 0
    prerequisite_cost = 0
    while queues:
        for sid, queue in list(queues.items()):
            i, c = queue.popleft()
            size = count(f"[S{len(chosen)+1}] {c.filename} ({c.locator_label}):\n{c.text}\n\n")
            prerequisite = c.prerequisite
            if prerequisite and prerequisite_cost + size > budget.token_limit // 5:
                del queues[sid]
                continue
            if cost + size + 32 <= budget.token_limit:
                if prerequisite:
                    prerequisite_cost += size
                chosen.add(i)
                cost += size
            else:
                queue.clear()
            if not queue:
                del queues[sid]
    indices = sorted(chosen)
    while indices:
        chunks = [bundle.chunks[i] for i in indices]
        result = replace(bundle, chunks=chunks)
        actual = count(result.render_prompt_context())
        if actual <= budget.token_limit:
            break
        del indices[-max(1, math.ceil(len(indices)*(actual-budget.token_limit)/actual)):]
    else:
        raise WorkspaceError(422, "forge_context_budget_exceeded", "资料及出处超过输入限制，请减少资料。")
    if trace is not None:
        trace.selected[:] = [trace.selected[i] for i in indices]
    chars, nums, names = defaultdict(int), defaultdict(int), {}
    for c in chunks:
        chars[c.source_id] += len(c.text)
        nums[c.source_id] += 1
        names[c.source_id] = c.filename
    coverage = []
    for item in bundle.per_source_coverage:
        sid = item["source_id"]
        coverage.append(dict(item, included_chars=chars[sid], included_chunks=nums[sid],
                             coverage_ratio=round(chars[sid]/max(1,item["total_chars"]),4),
                             truncated=not item.get("scope_excluded") and chars[sid] < item["total_chars"]))
    return replace(result, source_ids=list(names), source_filenames=list(names.values()),
                   included_chars=sum(chars.values()), included_chunks=len(chunks),
                   per_source_coverage=coverage, truncated=any(i["truncated"] for i in coverage),
                   past_exam_fully_in_chunks=bundle.past_exam_fully_in_chunks and len(chunks)==len(bundle.chunks))


_ROUTE_GUARD = ContextVar("quiz_route_guard", default=None)
_ACTIVE = ContextVar("quiz_budget", default=None)


@contextmanager
def quiz_request(budget, *, route_guard=None):
    guard = _ROUTE_GUARD.set(route_guard)
    token = _ACTIVE.set(budget)
    try:
        yield
    finally:
        _ACTIVE.reset(token)
        _ROUTE_GUARD.reset(guard)


def verified_input(system: str, prompt: str) -> int | None:
    budget = _ACTIVE.get()
    if not budget or not budget.counter:
        return None
    counter = budget.counter
    return counter.count(system) + counter.count(prompt) + counter.framing


def subscription_wire_options(plan, selected_model):
    """Check the final Responses schema and resolved model, only for opted-in generators."""
    if _ACTIVE.get() is None:
        return {}

    def check(payload):
        from ..providers.public_network import check_model_dispatch
        check_model_dispatch()
        if selected_model and payload["model"] != selected_model:
            raise WorkspaceError(422, "model_selection_invalid", "订阅模型已变更，请重新选择。")
        check_wire(payload, plan)

    return {"before_send": check}


def check_wire(body, plan, cfg=None, model=None):
    """Run for every serialized attempt, including adapter compatibility retries."""
    budget = _ACTIVE.get()
    if budget is None:
        return
    if plan is None:
        raise WorkspaceError(422, "forge_context_budget_exceeded", "无法核对生成请求预算，已停止发送。")
    counter = budget.counter
    if counter and cfg is not None and (
        cfg.recipient_revision != counter.recipient_revision or model != counter.model_id
        or cfg.protocol != counter.protocol
    ):
        raise WorkspaceError(422, "forge_context_budget_exceeded", "接收方或模型已变更，请重新核对预算。")
    serialized = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if guard := _ROUTE_GUARD.get():
        guard(serialized)
    used = counter.count(serialized) + counter.framing if counter else estimate_text_tokens(serialized)
    output = max(plan.planned_target_tokens, int(body.get("max_tokens") or 0),
                 int(body.get("max_output_tokens") or 0),
                 int(body.get("max_completion_tokens") or 0),
                 int(body.get("generationConfig", {}).get("maxOutputTokens") or 0))
    if not plan.capability.thinking_shares_output_budget:
        output += plan.thinking_reserve_tokens
    window = min(plan.context_window, budget.context_window or plan.context_window)
    limit = window - plan.context_safety_margin - output
    limit = min(limit, _input_limit(cfg, plan.context_window) - plan.context_safety_margin)
    if counter:
        limit = min(limit, counter.input_limit - plan.context_safety_margin)
    # The supported workflows are text-only. Never budget an unpriced
    # multimodal payload as if an image URL were ordinary text.
    multimedia = any(not isinstance(m.get("content"), str) for m in body.get("messages", []))
    multimedia |= any("inlineData" in part or "fileData" in part
                      for item in body.get("contents", []) for part in item.get("parts", []))
    multimedia |= any(part.get("type") != "input_text" for item in body.get("input", [])
                      for part in item.get("content", []) if isinstance(part, dict))
    if (counter and counter.expires <= time.time()) or multimedia:
        raise WorkspaceError(422, "forge_context_budget_exceeded", "分词核验已过期或包含未核验的多媒体输入。")
    if used > limit:
        error = WorkspaceError(422, "forge_context_budget_exceeded", "完整生成请求超过输入上限，请精简要求或减少资料。")
        error.http_attempts = 0
        raise error
