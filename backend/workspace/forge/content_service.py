"""Curated Reports, Interactive Mind Maps & Bookmarks service (AI-only, strictly grounded)."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
from typing import Any
import uuid

from ..common import WorkspaceError
from ..db import WorkspaceStore, utc_now
from .exam_service import _row_to_asset
from .grounding import (
    ConfirmedSources,
    CONDENSED_TYPESETTING_RULES,
    DIFFICULTY_DESCRIPTIONS,
    collect_course_evidence,
    resolve_target_grounding_budget,
)
from . import llm_bridge
from .llm_bridge import call_forge_llm_with_runtime, resolve_forge_provider_runtime
from .models import (
    BookmarkCreateRequest,
    BookmarkResponse,
    ForgeAssetResponse,
    MindMapCreateRequest,
    MindMapRefineRequest,
    ReportCreateRequest,
    ReportPreset,
    ReportRefineRequest,
)

REPORT_PRESET_SPECS: dict[ReportPreset, tuple[str, str]] = {
    "core_keypoints": (
        "核心考点精讲报告",
        "系统梳理本课核心知识点脉络、定义边界、高频考查方式与关键记忆点，逻辑清晰、分节呈现。",
    ),
    "formula_cheatsheet": (
        "公式与定理速查手册",
        "提炼所有核心公式、定理、符号含义、适用前提与典型推导变式，全部使用标准 LaTeX 与标准分数排版。",
    ),
    "pitfalls_guide": (
        "易错点与避坑指南",
        "聚焦概念混淆点、边界条件遗漏、计算符号失误与审题陷阱，给出「常见错误 → 正确思路 → 判别技巧」。",
    ),
    "topic_comparison": (
        "专题对比梳理表",
        "用标准 Markdown 对比表格横向比较本课中易混淆的概念、方法、定理或算法（原理、条件、优缺点、适用场景）。",
    ),
    "custom": (
        "定制研习报告",
        "严格围绕用户补充提示词的要求与课程资料，输出结构化专题深度总结。",
    ),
}


_INFLIGHT_REPORTS_LOCK = threading.Lock()
_INFLIGHT_REPORTS: dict[tuple[str, str, str], asyncio.Future[ForgeAssetResponse]] = {}


def normalize_client_request_id(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    if len(cleaned) > 128 or any(ord(ch) < 32 for ch in cleaned):
        raise WorkspaceError(422, "invalid_input", "幂等请求键 client_request_id 格式无效。")
    return cleaned


def find_report_by_client_request_id(
    conn: sqlite3.Connection,
    notebook_id: str,
    client_request_id: str,
) -> ForgeAssetResponse | None:
    row = conn.execute(
        """
        SELECT * FROM forge_assets
        WHERE notebook_id = ? AND kind = 'report'
          AND json_extract(meta_json, '$.client_request_id') = ?
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (notebook_id, client_request_id),
    ).fetchone()
    return _row_to_asset(row) if row is not None else None


async def create_report(
    store: WorkspaceStore,
    notebook_id: str,
    req: ReportCreateRequest,
    *,
    on_stage: Any = None,
    confirmed_sources: ConfirmedSources | None = None,
    batch_provenance: tuple[str, str] | None = None,
) -> ForgeAssetResponse:
    req_key = normalize_client_request_id(req.client_request_id)
    if req_key is None and batch_provenance is not None:
        req_key = f"fbatch:{batch_provenance[0]}:{batch_provenance[1]}"
    inflight_key: tuple[str, str, str] | None = None
    own_future: asyncio.Future[ForgeAssetResponse] | None = None

    if req_key is not None or batch_provenance is not None:
        with store.transaction(write=False) as conn:
            existing = find_report_by_client_request_id(conn, notebook_id, req_key) if req_key is not None else None
            if existing is None and batch_provenance is not None:
                row = conn.execute(
                    """
                    SELECT * FROM forge_assets
                    WHERE notebook_id = ? AND kind = 'report'
                      AND json_extract(meta_json, '$.batch_id') = ?
                      AND json_extract(meta_json, '$.batch_item_id') = ?
                    ORDER BY created_at DESC, id DESC LIMIT 1
                    """,
                    (notebook_id, batch_provenance[0], batch_provenance[1]),
                ).fetchone()
                existing = _row_to_asset(row) if row is not None else None
        if existing is not None:
            return existing

        inflight_key = (str(store.db_path), notebook_id, req_key or f"fbatch:{batch_provenance[0]}:{batch_provenance[1]}")
        loop = asyncio.get_running_loop()
        shared_future: asyncio.Future[ForgeAssetResponse] | None = None
        with _INFLIGHT_REPORTS_LOCK:
            existing_fut = _INFLIGHT_REPORTS.get(inflight_key)
            if existing_fut is not None and not existing_fut.done():
                shared_future = existing_fut
            else:
                own_future = loop.create_future()
                _INFLIGHT_REPORTS[inflight_key] = own_future
        if shared_future is not None:
            return await asyncio.shield(shared_future)

    try:
        result = await _create_report_impl(
            store,
            notebook_id,
            req,
            req_key=req_key,
            batch_provenance=batch_provenance,
            on_stage=on_stage,
            confirmed_sources=confirmed_sources,
        )
    except BaseException as exc:
        if own_future is not None and not own_future.done():
            own_future.set_exception(exc)
            # Mark exception retrieved if no waiter attaches to avoid asyncio warning
            own_future.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        raise
    else:
        if own_future is not None and not own_future.done():
            own_future.set_result(result)
        return result
    finally:
        if inflight_key is not None and own_future is not None:
            with _INFLIGHT_REPORTS_LOCK:
                if _INFLIGHT_REPORTS.get(inflight_key) is own_future:
                    _INFLIGHT_REPORTS.pop(inflight_key, None)


async def _create_report_impl(
    store: WorkspaceStore,
    notebook_id: str,
    req: ReportCreateRequest,
    *,
    req_key: str | None,
    batch_provenance: tuple[str, str] | None = None,
    on_stage: Any = None,
    confirmed_sources: ConfirmedSources | None = None,
) -> ForgeAssetResponse:
    if on_stage:
        on_stage("collecting", "正在读取课程资料…", 18, "")
    with store.transaction(write=False) as conn:
        effective_source_ids = (
            [] if (req.allow_free_generation and req.source_ids is None) else req.source_ids
        )
        report_query = " ".join(p for p in (req.title.strip(), req.extra_prompt.strip()) if p)
        target_err: WorkspaceError | None = None
        try:
            runtime_target = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.selected_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
            )
        except WorkspaceError as exc:
            runtime_target = None
            target_err = exc
        report_budget = resolve_target_grounding_budget(runtime_target, 18, 8500)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=effective_source_ids,
            conversation_ids=req.conversation_ids,
            requested_difficulty=req.difficulty,
            allow_empty_evidence=req.allow_free_generation,
            budget=report_budget,
            confirmed_sources=confirmed_sources,
            query_hint=report_query or None,
            coverage_hint=req.extra_prompt.strip(),
        )
        if target_err is not None:
            raise target_err
        assert runtime_target is not None
        from ..skills import resolve_skills_prompt

        report_skills = resolve_skills_prompt(conn, notebook_id, scope="report")

    preset_label, preset_goal = REPORT_PRESET_SPECS[req.preset]
    title = req.title.strip() or f"{bundle.notebook_title} · {preset_label}"
    diff_desc = DIFFICULTY_DESCRIPTIONS.get(
        bundle.effective_difficulty, DIFFICULTY_DESCRIPTIONS["default"]
    )
    report_grounding = (
        "自由撰写模式（最高优先级）：用户已开启不限课程资料的自由生成模式，请直接围绕报告标题与用户补充说明撰写权威、凝练的研习报告；严禁以资料不匹配为由拒答。"
        if req.allow_free_generation
        else "严禁虚空编造！所有知识点、公式与对比必须严格出自下方课程资料或对话记录。"
    )
    sys_prompt = (
        "你是 ExamNotebook Forge 的学术研习报告撰写专家。\n"
        f"{report_grounding}\n\n"
        f"{CONDENSED_TYPESETTING_RULES}\n\n"
        f"【深度档位】{diff_desc}\n"
        f"【报告目标】{preset_goal}\n"
        "【可视化图表增强规范】当报告涉及流程机制、知识架构、数据趋势或概念对比且图示能显著提升理解时，可适度嵌入 1–2 个高信息密度的可视化围栏块：\n"
        "- 流程/架构/依赖图用 ` ```mermaid `（节点文案用双引号包裹如 `A[\"核心概念\"]`，避免特殊字符冲突）；\n"
        "- 数值对比/曲线趋势用 ` ```chart `（JSON 格式如 `{\"type\":\"bar\",\"title\":\"...\",\"labels\":[...],\"series\":[{\"name\":\"...\",\"values\":[...]}]}`）；\n"
        "- 几何/机制简图用自包含 ` ```svg `（显式 `viewBox` 与 `stroke`/`fill`，不依赖 `<style>`）。\n"
        "若报告为纯公式速查或无需图示，不要强行凑图。\n"
        "请直接输出结构清晰、凝练无废话的 Markdown 正文（不要包裹在多余的代码围栏中）。"
    )
    if report_skills.prompt_block:
        sys_prompt = f"{sys_prompt}\n\n{report_skills.prompt_block}"
    user_prompt = (
        f"课程名称：{bundle.notebook_title}\n"
        f"报告标题：{title}\n"
        + (f"用户补充说明：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
        + "\n"
        + bundle.render_prompt_context(max_chars=report_budget.max_chars)
    )

    if on_stage:
        on_stage("generating", f"正在由 {runtime_target.display_label} 撰写报告…", 48, runtime_target.display_label)

    report_plan = llm_bridge.plan_forge_execution(
        runtime_target,
        task_profile="long_document",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=9000,
        timeout_seconds=600.0,
    )
    with llm_bridge.bind_forge_execution_plan(report_plan):
        llm_res = await call_forge_llm_with_runtime(
            runtime_target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            timeout_seconds=report_plan.timeout_seconds,
            generation_params=report_plan.to_generation_params(),
        )

    if on_stage:
        on_stage("saving", "正在保存研习报告…", 88, f"{llm_res.provider_name} · {llm_res.model}")

    asset_id = str(uuid.uuid4())
    now = utc_now()
    meta_payload: dict[str, Any] = {
        "provider": llm_res.provider_name,
        "model": llm_res.model,
        "source_filenames": bundle.source_filenames,
        "refine_history": [],
    }
    if req_key is not None:
        meta_payload["client_request_id"] = req_key
    if batch_provenance is not None:
        meta_payload["batch_id"] = batch_provenance[0]
        meta_payload["batch_item_id"] = batch_provenance[1]
    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        if req_key is not None:
            existing = find_report_by_client_request_id(conn, notebook_id, req_key)
            if existing is not None:
                return existing
        if batch_provenance is not None:
            existing_row = conn.execute(
                """
                SELECT * FROM forge_assets
                WHERE notebook_id = ? AND kind = 'report'
                  AND json_extract(meta_json, '$.batch_id') = ?
                  AND json_extract(meta_json, '$.batch_item_id') = ?
                ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (notebook_id, batch_provenance[0], batch_provenance[1]),
            ).fetchone()
            if existing_row is not None:
                return _row_to_asset(existing_row)
        conn.execute(
            """
            INSERT INTO forge_assets (
                id, notebook_id, kind, title, difficulty, generation_mode,
                config_json, content_markdown, meta_json,
                source_ids_json, conversation_ids_json, parent_asset_id,
                revision, created_at, updated_at
            ) VALUES (?, ?, 'report', ?, ?, 'llm', ?, ?, ?, ?, ?, NULL, 1, ?, ?)
            """,
            (
                asset_id,
                notebook_id,
                title,
                bundle.effective_difficulty,
                json.dumps(
                    {
                        "preset": req.preset,
                        "extra_prompt": req.extra_prompt,
                        "allow_free_generation": req.allow_free_generation,
                        "provider_kind": req.provider_kind,
                        "provider_id": req.provider_id,
                        "model": llm_res.model,
                        "reasoning_effort": req.reasoning_effort,
                    },
                    ensure_ascii=False,
                ),
                llm_res.text,
                json.dumps(meta_payload, ensure_ascii=False),
                json.dumps(bundle.source_ids, ensure_ascii=False),
                json.dumps(bundle.conversation_ids, ensure_ascii=False),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM forge_assets WHERE id = ?", (asset_id,)).fetchone()
    assert row is not None
    return _row_to_asset(row)


async def refine_report(
    store: WorkspaceStore,
    notebook_id: str,
    asset_id: str,
    req: ReportRefineRequest,
) -> ForgeAssetResponse:
    with store.transaction(write=False) as conn:
        row = conn.execute(
            "SELECT * FROM forge_assets WHERE id = ? AND notebook_id = ? AND kind = 'report'",
            (asset_id, notebook_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的精选报告。")
        current = _row_to_asset(row)
        if req.base_revision is not None and current.revision != req.base_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "报告已有更新，请打开最新版再提交。")
        target_err: WorkspaceError | None = None
        try:
            runtime_target = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind or current.config.get("provider_kind"),
                provider_id=req.provider_id or current.config.get("provider_id"),
                recipient_revision=req.selected_revision,
                model=req.model or current.config.get("model"),
                reasoning_effort=req.reasoning_effort or current.config.get("reasoning_effort"),
            )
        except WorkspaceError as exc:
            runtime_target = None
            target_err = exc
        ref_budget = resolve_target_grounding_budget(runtime_target, 36, 7000)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=current.source_ids,
            conversation_ids=current.conversation_ids,
            requested_difficulty=req.difficulty or current.difficulty,
            allow_empty_evidence=current.config.get("allow_free_generation") is True,
            budget=ref_budget,
        )
        if target_err is not None:
            raise target_err
        assert runtime_target is not None

    sys_prompt = (
        "请根据用户的微调要求修订下方研习报告，保留未要求修改的部分，返回完整报告，严禁编造课程资料之外的内容。\n"
        f"{CONDENSED_TYPESETTING_RULES}"
    )
    user_prompt = (
        f"【用户微调指令】\n{req.instruction.strip()}\n\n"
        f"【原报告】\n{current.content_markdown}\n\n"
        f"{bundle.render_prompt_context(max_chars=ref_budget.max_chars)}"
    )
    refine_plan = llm_bridge.plan_forge_execution(
        runtime_target,
        task_profile="medium_content",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=max(4500, min(11000, len(current.content_markdown) // 2 + 1200)),
        timeout_seconds=600.0,
    )
    with llm_bridge.bind_forge_execution_plan(refine_plan):
        llm_res = await call_forge_llm_with_runtime(
            runtime_target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            timeout_seconds=refine_plan.timeout_seconds,
            generation_params=refine_plan.to_generation_params(),
        )
    now = utc_now()
    next_rev = current.revision + 1
    history = list(current.meta.get("refine_history") or [])
    history.append({"revision": next_rev, "instruction": req.instruction.strip(), "at": now})
    next_meta = {
        **current.meta,
        "provider": llm_res.provider_name,
        "model": llm_res.model,
        "refine_history": history[-20:],
    }

    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        result = conn.execute(
            """
            UPDATE forge_assets
            SET difficulty = ?, generation_mode = 'llm', content_markdown = ?,
                meta_json = ?, revision = ?, updated_at = ?
            WHERE id = ? AND notebook_id = ? AND revision = ?
            """,
            (
                bundle.effective_difficulty,
                llm_res.text,
                json.dumps(next_meta, ensure_ascii=False),
                next_rev,
                now,
                asset_id,
                notebook_id,
                current.revision,
            ),
        )
        if result.rowcount != 1:
            if not conn.execute(
                "SELECT 1 FROM forge_assets WHERE id = ? AND notebook_id = ?",
                (asset_id, notebook_id),
            ).fetchone():
                raise WorkspaceError(404, "forge_target_deleted", "目标报告已被删除，微调已中止。")
            raise WorkspaceError(409, "forge_revision_conflict", "报告在微调期间已有更新，已保留当前版本。")
        updated = conn.execute("SELECT * FROM forge_assets WHERE id = ?", (asset_id,)).fetchone()
    assert updated is not None
    return _row_to_asset(updated)


MINDMAP_LAYOUT_PROMPTS: dict[str, tuple[str, str]] = {
    "mindMap": (
        "双向思维导图（全景发散）",
        "以核心主题为中心向四周发散为 4–6 个并列核心模块（`##`），每个模块展开 2–4 个关键知识点（`###`）与精准公式/要点（`-`），适合整体知识体系记忆。",
    ),
    "logicalStructure": (
        "逻辑结构图（因果推演）",
        "严格遵循「前因/假设/定义 → 核心推导/机制 → 结论/应用」的单向逻辑递进关系组织各级分支，确保父节点到子节点具有明确的因果或推导联系。",
    ),
    "organizationStructure": (
        "组织结构图（顶层分类）",
        "严格按「总概念 → 一级大类 → 二级子类 → 具体特征/代表案例」自顶向下的层级包含与分类体系组织，同级分支互斥且完备。",
    ),
    "catalogOrganization": (
        "树形目录图（大纲纲要）",
        "按教材章节或知识大纲的阶梯目录方式清晰展开，每一级都像精炼的复习提纲条目，便于按顺序逐章背诵查漏补缺。",
    ),
    "timeline": (
        "时间轴（演进与流程）",
        "严格按「时间发展阶段、理论演进脉络或解题/算法先后步骤」从先到后顺序排列一级节点（`## 阶段1 / 步骤1`），子节点补充该阶段的关键事件、条件或输出。",
    ),
    "fishbone": (
        "鱼骨图（因果/问题拆解）",
        "中心主题（鱼头）明确为一个核心问题、现象或目标结论；一级分支（大鱼刺 `##`）拆解为 4–6 个独立主因维度（如前提条件、内部机制、外部变量、常见误区等），子节点（小鱼刺）列出具体诱因与对策。",
    ),
}


def _validate_mindmap(markdown: str) -> int:
    """Count nodes in the heading/list formats accepted by the map viewer."""
    lines = [line.rstrip() for line in markdown.strip().splitlines() if line.strip()]
    if (len(lines) < 2 or not re.match(r"^#\s+\S", lines[0])
            or any(re.match(r"^#\s", line) for line in lines[1:])
            or not any(re.match(r"^(?:#{2,6}|\s*(?:[-*+]|\d+[.)]))\s+\S", line) for line in lines[1:])
            or any(re.fullmatch(r"#{1,6}|[-*+]", line.strip()) or line.lstrip().startswith("```") for line in lines)):
        raise WorkspaceError(502, "forge_invalid_model_output", "导图需要一个中心标题和有效分支，请重试。")
    return len(lines)


async def create_mindmap(
    store: WorkspaceStore,
    notebook_id: str,
    req: MindMapCreateRequest,
    *,
    on_stage: Any = None,
) -> ForgeAssetResponse:
    if on_stage:
        on_stage("collecting", "正在读取课程资料…", 18, "")
    with store.transaction(write=False) as conn:
        effective_source_ids = (
            [] if (req.allow_free_generation and req.source_ids is None) else req.source_ids
        )
        mm_query = " ".join(p for p in (req.title.strip(), req.extra_prompt.strip()) if p)
        target_err: WorkspaceError | None = None
        try:
            runtime_target = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.selected_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
            )
        except WorkspaceError as exc:
            runtime_target = None
            target_err = exc
        mm_budget = resolve_target_grounding_budget(runtime_target, 16, 7500)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=effective_source_ids,
            conversation_ids=req.conversation_ids,
            requested_difficulty=req.difficulty,
            allow_empty_evidence=req.allow_free_generation,
            budget=mm_budget,
            query_hint=mm_query or None,
            coverage_hint=req.extra_prompt.strip(),
        )
        if target_err is not None:
            raise target_err
        assert runtime_target is not None
        from ..skills import resolve_skills_prompt

        report_skills = resolve_skills_prompt(conn, notebook_id, scope="report")

    layout_key = req.layout or "mindMap"
    style_key = req.style_mode or "card"
    layout_name, layout_rule = MINDMAP_LAYOUT_PROMPTS.get(
        layout_key, MINDMAP_LAYOUT_PROMPTS["mindMap"]
    )
    title = req.title.strip() or f"{bundle.notebook_title} · {layout_name.split('（')[0]}"
    mm_grounding = (
        "自由梳理模式（最高优先级）：用户已开启不限课程资料的自由生成模式，请直接围绕中心主题与补充说明构建完整导图，严禁以资料不匹配为由拒答。"
        if req.allow_free_generation
        else "严格立足于下方课程资料与对话，严禁虚空编造！"
    )
    sys_prompt = (
        "你是 ExamNotebook Forge 的知识结构化思维导图专家。\n"
        f"【指定导图结构：{layout_name}】\n"
        f"{layout_rule}\n"
        "按语义逐层归组，每组优先安排 3–4 个分支，使用短标签。内容较多时增加子层级，不得为凑数或缩短标签而遗漏知识点、条件或公式。\n"
        "格式要求：请输出标准的 Markdown 标题树（`#` 唯一中心主题、`##` 一级主干、`###` 二级细分、`-` 三级要点/公式），"
        "每个节点文字精炼干练（不超过 26 字），公式使用标准行内 `$...$`（分数用 `\\frac{a}{b}`），层次清晰（3–4 层），"
        f"严禁在节点中附加「来源：xxx」等冗余标注；{mm_grounding}\n"
        "直接输出 Markdown 标题树，不要额外解释或代码块围栏。"
    )
    user_prompt = (
        f"课程名称：{bundle.notebook_title}\n"
        f"中心主题：{title}\n"
        f"导图结构：{layout_name}\n"
        f"深度档位：{DIFFICULTY_DESCRIPTIONS[bundle.effective_difficulty]}\n"
        + (f"用户补充说明：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
        + "\n"
        + bundle.render_prompt_context(max_chars=mm_budget.max_chars)
    )

    if on_stage:
        on_stage("generating", f"正在由 {runtime_target.display_label} 梳理{layout_name.split('（')[0]}…", 48, runtime_target.display_label)

    # MindMap is sized by node/subtree count (compact Markdown heading tree)
    mm_plan = llm_bridge.plan_forge_execution(
        runtime_target,
        task_profile="medium_content",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=3200,
        step_max_tokens=16384,
        timeout_seconds=600.0,
    )
    with llm_bridge.bind_forge_execution_plan(mm_plan):
        llm_res = await call_forge_llm_with_runtime(
            runtime_target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            timeout_seconds=mm_plan.timeout_seconds,
            generation_params=mm_plan.to_generation_params(),
        )
    node_count = _validate_mindmap(llm_res.text)

    if on_stage:
        on_stage("saving", "正在保存思维导图…", 88, f"{llm_res.provider_name} · {llm_res.model}")

    asset_id = str(uuid.uuid4())
    now = utc_now()
    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        conn.execute(
            """
            INSERT INTO forge_assets (
                id, notebook_id, kind, title, difficulty, generation_mode,
                config_json, content_markdown, meta_json,
                source_ids_json, conversation_ids_json, parent_asset_id,
                revision, created_at, updated_at
            ) VALUES (?, ?, 'mindmap', ?, ?, 'llm', ?, ?, ?, ?, ?, NULL, 1, ?, ?)
            """,
            (
                asset_id,
                notebook_id,
                title,
                bundle.effective_difficulty,
                json.dumps(
                    {
                        "layout": layout_key,
                        "style_mode": style_key,
                        "extra_prompt": req.extra_prompt,
                        "allow_free_generation": req.allow_free_generation,
                        "provider_kind": req.provider_kind,
                        "provider_id": req.provider_id,
                        "model": llm_res.model,
                        "reasoning_effort": req.reasoning_effort,
                    },
                    ensure_ascii=False,
                ),
                llm_res.text.strip(),
                json.dumps(
                    {
                        "provider": llm_res.provider_name,
                        "model": llm_res.model,
                        "layout": layout_key,
                        "style_mode": style_key,
                        "node_count": node_count,
                        "source_filenames": bundle.source_filenames,
                        "refine_history": [],
                    },
                    ensure_ascii=False,
                ),
                json.dumps(bundle.source_ids, ensure_ascii=False),
                json.dumps(bundle.conversation_ids, ensure_ascii=False),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM forge_assets WHERE id = ?", (asset_id,)).fetchone()
    assert row is not None
    return _row_to_asset(row)


async def refine_mindmap(
    store: WorkspaceStore,
    notebook_id: str,
    asset_id: str,
    req: MindMapRefineRequest,
    *,
    on_stage: Any = None,
) -> ForgeAssetResponse:
    if on_stage:
        on_stage("collecting", "正在读取原导图和课程资料…", 15)
    with store.transaction(write=False) as conn:
        row = conn.execute(
            "SELECT * FROM forge_assets WHERE id = ? AND notebook_id = ? AND kind = 'mindmap'",
            (asset_id, notebook_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的思维导图。")
        current = _row_to_asset(row)
        if req.base_revision is not None and current.revision != req.base_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "导图已有更新，请打开最新版再提交。")
        target_err: WorkspaceError | None = None
        try:
            runtime_target = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind or current.config.get("provider_kind"),
                provider_id=req.provider_id or current.config.get("provider_id"),
                recipient_revision=req.selected_revision,
                model=req.model or current.config.get("model"),
                reasoning_effort=req.reasoning_effort or current.config.get("reasoning_effort"),
            )
        except WorkspaceError as exc:
            runtime_target = None
            target_err = exc
        mm_ref_budget = resolve_target_grounding_budget(runtime_target, 36, 6000)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=current.source_ids,
            conversation_ids=current.conversation_ids,
            requested_difficulty=current.difficulty,
            allow_empty_evidence=current.config.get("allow_free_generation") is True,
            budget=mm_ref_budget,
        )
        if target_err is not None:
            raise target_err
        assert runtime_target is not None

    if on_stage:
        on_stage("generating", "正在等待模型修订导图…", 48, runtime_target.display_label)
    mm_refine_sys = (
        "请按用户要求调整下方 Markmap Markdown 思维导图（仅输出 `#/##/###/####` 标题树，严格基于课程资料）。"
    )
    mm_refine_user = (
        f"微调指令：{req.instruction.strip()}\n\n原导图：\n{current.content_markdown}\n\n"
        f"{bundle.render_prompt_context(max_chars=mm_ref_budget.max_chars)}"
    )
    mm_refine_plan = llm_bridge.plan_forge_execution(
        runtime_target,
        task_profile="medium_content",
        system_instructions=mm_refine_sys,
        user_prompt=mm_refine_user,
        estimated_content_tokens=max(2400, min(6000, len(current.content_markdown) // 2 + 800)),
        step_max_tokens=16384,
        timeout_seconds=600.0,
    )
    with llm_bridge.bind_forge_execution_plan(mm_refine_plan):
        llm_res = await call_forge_llm_with_runtime(
            runtime_target,
            system_instructions=mm_refine_sys,
            user_prompt=mm_refine_user,
            timeout_seconds=mm_refine_plan.timeout_seconds,
            generation_params=mm_refine_plan.to_generation_params(),
        )
    meta = {
        **current.meta,
        "node_count": _validate_mindmap(llm_res.text),
        "model": llm_res.model,
        "provider": llm_res.provider_name,
    }

    if on_stage:
        on_stage("saving", "正在保存导图新版…", 88)
    now = utc_now()
    next_rev = current.revision + 1
    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        conn.execute(
            """
            UPDATE forge_assets
            SET generation_mode = 'llm', content_markdown = ?, meta_json = ?, revision = ?, updated_at = ?
            WHERE id = ? AND notebook_id = ? AND revision = ?
            """,
            (llm_res.text.strip(), json.dumps(meta, ensure_ascii=False), next_rev, now, asset_id, notebook_id, current.revision),
        )
        if not conn.execute("SELECT changes()").fetchone()[0]:
            if not conn.execute(
                "SELECT 1 FROM forge_assets WHERE id = ? AND notebook_id = ?",
                (asset_id, notebook_id),
            ).fetchone():
                raise WorkspaceError(404, "forge_target_deleted", "目标导图已被删除，微调已中止。")
            raise WorkspaceError(409, "forge_revision_conflict", "导图在微调期间已有更新，已保留当前版本。")
        updated = conn.execute("SELECT * FROM forge_assets WHERE id = ?", (asset_id,)).fetchone()
    assert updated is not None
    return _row_to_asset(updated)


def _row_to_bookmark(row: sqlite3.Row) -> BookmarkResponse:
    return BookmarkResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        title=str(row["title"]),
        excerpt=str(row["excerpt"]),
        source_id=row["source_id"],
        source_title=str(row["source_title"] or ""),
        page_number=row["page_number"],
        conversation_id=row["conversation_id"],
        message_id=row["message_id"],
        note=str(row["note"] or ""),
        tags=json.loads(row["tags_json"] or "[]"),
        created_at=str(row["created_at"]),
    )


def list_bookmarks(conn: sqlite3.Connection, notebook_id: str) -> list[BookmarkResponse]:
    rows = conn.execute(
        "SELECT * FROM forge_bookmarks WHERE notebook_id = ? ORDER BY created_at DESC",
        (notebook_id,),
    ).fetchall()
    return [_row_to_bookmark(r) for r in rows]


def create_bookmark(
    conn: sqlite3.Connection,
    notebook_id: str,
    req: BookmarkCreateRequest,
) -> BookmarkResponse:
    if req.source_id:
        src_ok = conn.execute(
            "SELECT 1 FROM sources WHERE id = ? AND notebook_id = ?",
            (req.source_id, notebook_id),
        ).fetchone()
        if src_ok is None:
            raise WorkspaceError(404, "source_not_found", "所选来源不属于当前课程。")
    if req.conversation_id:
        conv_ok = conn.execute(
            "SELECT 1 FROM conversations WHERE id = ? AND notebook_id = ?",
            (req.conversation_id, notebook_id),
        ).fetchone()
        if conv_ok is None:
            raise WorkspaceError(404, "conversation_not_found", "所选会话不属于当前课程。")
    bid = str(uuid.uuid4())
    now = utc_now()
    clean_tags = [str(t).strip()[:30] for t in req.tags if str(t).strip()][:10]
    conn.execute(
        """
        INSERT INTO forge_bookmarks (
            id, notebook_id, title, excerpt, source_id, source_title,
            page_number, conversation_id, message_id, note, tags_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            bid,
            notebook_id,
            req.title.strip(),
            req.excerpt.strip(),
            req.source_id,
            req.source_title.strip(),
            req.page_number,
            req.conversation_id,
            req.message_id,
            req.note.strip(),
            json.dumps(clean_tags, ensure_ascii=False),
            now,
        ),
    )
    row = conn.execute("SELECT * FROM forge_bookmarks WHERE id = ?", (bid,)).fetchone()
    assert row is not None
    return _row_to_bookmark(row)


def delete_bookmark(conn: sqlite3.Connection, notebook_id: str, bookmark_id: str) -> None:
    cur = conn.execute(
        "DELETE FROM forge_bookmarks WHERE id = ? AND notebook_id = ?",
        (bookmark_id, notebook_id),
    )
    if cur.rowcount == 0:
        raise WorkspaceError(404, "bookmark_not_found", "未找到对应的收藏记录。")
