"""One selection per top-level generation. Never cache authorization or evidence across tasks."""
from functools import wraps

from ..common import WorkspaceError
from .grounding import FORGE_TOOL_GROUNDING_DEFAULTS, resolve_target_grounding_budget
from .outline_router import OutlineRun, SNAPSHOT_TOOLS


def selected_generation(generate=None, *, preview=False):
    """Keep the recipient and snapshot guard active through every model dispatch."""
    if generate is None:
        return lambda func: selected_generation(func, preview=preview)

    @wraps(generate)
    async def run(store, notebook_id, req, **kwargs):
        if req.grounding_strategy != "llm_outline" or getattr(req, "mode", None) == "mistake_retry":
            if req.outline_confirmation or req.outline_selector:
                raise WorkspaceError(409, "quiz_confirmation_changed", "选材策略已变更，请重新确认。")
            if req.tool_kind not in SNAPSHOT_TOOLS:
                return await generate(store, notebook_id, req, **kwargs)
            # Keep the source snapshot through all stages of a local task too.
            if not preview and getattr(req, "confirmed_turns", None):
                return await generate(store, notebook_id, req, **kwargs)
        elif getattr(req, "confirmed_turns", None) or preview:
            raise WorkspaceError(409, "quiz_confirmation_changed", "草稿预览和已确认文稿不能再次选材。")

        routing = OutlineRun(store, notebook_id, req, kwargs.get("batch_provenance"))
        with routing.bind():
            try:
                return await generate(store, notebook_id, req, routing=routing, **kwargs)
            except WorkspaceError as exc:
                if exc.code == "quiz_scope_gap":
                    exc.quiz_routing = dict(routing.info)
                raise
    return run


def collect_selection(conn, notebook_id, req, resolve, collect, *, follow_source=False,
                      confirmed_sources=None, hint="", scope_hint=None, defaults=None, prefer_fast=False):
    # Preserve source validation precedence even if the default model is unavailable.
    error = None
    try:
        target = resolve(conn, provider_kind=req.provider_kind, provider_id=req.provider_id,
                         recipient_revision=req.selected_revision, model=req.model,
                         reasoning_effort=req.reasoning_effort, **({"prefer_fast": True} if prefer_fast else {}))
    except WorkspaceError as exc:
        target, error = None, exc
    budget = resolve_target_grounding_budget(
        target, *(defaults or FORGE_TOOL_GROUNDING_DEFAULTS[req.tool_kind]),
        budget_tier=req.budget_tier, follow_source=follow_source, tool_kind=req.tool_kind,
    )
    prompt = req.extra_prompt.strip()
    inputs = dict(
        source_ids=[] if req.allow_free_generation and req.source_ids is None else req.source_ids,
        conversation_ids=req.conversation_ids, requested_difficulty=getattr(req, "difficulty", None),
        allow_empty_evidence=req.allow_free_generation, budget=budget,
        confirmed_sources=confirmed_sources, follow_source=follow_source,
        query_hint=hint or prompt or None, coverage_hint=prompt,
        scope_hint=prompt if scope_hint is None else scope_hint,
        grounding_strategy=req.grounding_strategy, required_source_ids=req.required_source_ids,
    )
    if req.tool_kind == "interactive_html" and req.implicit_source_scope:
        inputs.update(source_ids=None, conversation_ids=None)
    if req.tool_kind == "exam_paper":
        inputs["exam_selection"] = True
    bundle = collect(conn, notebook_id, **inputs)
    if error:
        raise error
    if req.grounding_strategy != "llm_outline" and bundle.chapter_gaps:
        raise WorkspaceError(422, "quiz_scope_gap", " ".join(bundle.chapter_gaps))
    return target, budget, bundle, inputs


async def finish_selection(store, notebook_id, routing, bundle, inputs, collect):
    # Do not hold a DB transaction over the optional single network attempt.
    if routing:
        selected = await routing.resolve(inputs["budget"])
        with store.transaction(write=False) as conn:
            routing.check(conn)
            if selected:
                selected.warnings.extend(bundle.parse_warnings)
                bundle = collect(conn, notebook_id, routed_scope=selected, **inputs)
    if bundle.chapter_gaps:
        raise WorkspaceError(422, "quiz_scope_gap", " ".join(bundle.chapter_gaps))
    return bundle


def selection_coverage(bundle, routing, budget):
    return {**bundle.coverage_summary(), **(routing.info if routing else {}),
            "budget_note": budget.budget_note, "budget_tier": budget.budget_tier,
            "budget_tokens": budget.token_limit}
