"""V2-6a Forge Interactive HTML generation, Playwright verification, auto-repair, versioning, and offline export."""

from __future__ import annotations

from functools import lru_cache
import json
import logging
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Literal
from uuid import uuid4

from ..common import WorkspaceError, require_notebook, utc_now
from ..db import WorkspaceStore
from ..preferences import resolve_notebook_code_language
from ..skills import resolve_skills_prompt
from .grounding import collect_course_evidence, resolve_target_grounding_budget
from .html_bundler import (
    bundle_interactive_html,
    extract_html_document,
    sanitize_source_html,
)
from .html_verifier import HtmlVerificationReport, verify_bundled_html_async
from . import llm_bridge
from .llm_bridge import (
    call_forge_llm_with_runtime,
    is_high_reasoning_effort,
    resolve_forge_provider_runtime,
)
from .models import (
    InteractiveHtmlArtifactResponse,
    InteractiveHtmlCreateRequest,
    InteractiveHtmlDepth,
    InteractiveHtmlPageType,
    InteractiveHtmlRefineRequest,
    InteractiveHtmlVersionResponse,
)

_LOGGER = logging.getLogger(__name__)
SKILL_DIR = Path(__file__).resolve().parent / "skills" / "interactive_html"
MAX_AUTO_REPAIR_ROUNDS = 2

VISUAL_STYLE_DESCRIPTIONS: dict[str, str] = {
    "lab": "清朗实验台（清爽白卡片 + 浅蓝灰画布 + 靛蓝/翠绿/琥珀/玫红多色语义分工，data-style=\"lab\"）",
    "editorial": "暖纸编辑风（暖米白纸感 + 衬线标题 + 深青/陶红/赭黄克制学术质感，data-style=\"editorial\"）",
    "studio": "深色极客台（深邃午夜蓝底 + 发光靛蓝/翡翠绿/琥珀高对比实验室，data-style=\"studio\"）",
}

_PATCH_BLOCK_RE = re.compile(
    r"<<<<<<<\s*SEARCH\s*\n([\s\S]*?)\n=======\s*\n([\s\S]*?)\n>>>>>>>\s*REPLACE",
    re.MULTILINE,
)

PAGE_TYPE_LABELS: dict[InteractiveHtmlPageType, str] = {
    "auto": "智能匹配",
    "explainer": "交互讲义",
    "simulator": "模拟实验",
    "data_report": "数据报告",
    "interactive_quiz": "交互习题",
}

DEPTH_LABELS: dict[InteractiveHtmlDepth, str] = {
    "concise": "简明概览",
    "detailed": "详细讲解",
    "deep": "深入探索",
}

FEATURE_INSTRUCTIONS: dict[str, str] = {
    "math": "包含清晰严格的数学公式（使用 <!-- forge:katex --> 与 $...$/$$...$$）",
    "interactive_charts": "包含可交互数据/函数可视化图表（使用 <!-- forge:echarts --> 或高质量 SVG/Canvas）",
    "sliders": "包含实时参数调节滑块（<input type='range'>）与预设场景切换按钮",
    "animation": "包含可控制教学动画（播放/暂停/单步/调速/重置 + 分步文字说明）",
    "quiz": "包含可作答、实时自动判分与逐题错因解析的随堂自检测验",
}


@lru_cache(maxsize=16)
def _load_interactive_html_skill_prompt(
    page_type: InteractiveHtmlPageType = "auto",
    visual_style: str = "lab",
) -> str:
    """Load slim core SKILL.md + ONLY the matching single page-type recipe (~1,200 chars total)."""
    parts: list[str] = []
    core = SKILL_DIR / "SKILL.md"
    if core.exists():
        parts.append(core.read_text(encoding="utf-8").strip())
    recipe_path = SKILL_DIR / "recipes" / f"{page_type}.md"
    if not recipe_path.exists():
        recipe_path = SKILL_DIR / "recipes" / "auto.md"
    if recipe_path.exists():
        parts.append(recipe_path.read_text(encoding="utf-8").strip())
    style_desc = VISUAL_STYLE_DESCRIPTIONS.get(visual_style, VISUAL_STYLE_DESCRIPTIONS["lab"])
    parts.append(f"## 视觉风格\n- 本次采用：{style_desc}，请在 `<html lang=\"zh-CN\" data-style=\"{visual_style}\">` 上标注。")
    return "\n\n".join(parts)


def apply_search_replace_patches(original_html: str, llm_output: str) -> tuple[str, int]:
    """Apply minimal <<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE patches in <1ms."""
    matches = list(_PATCH_BLOCK_RE.finditer(llm_output or ""))
    if not matches:
        return original_html, 0
    updated = original_html
    applied = 0
    for m in matches:
        search_txt = m.group(1)
        replace_txt = m.group(2)
        if not search_txt:
            continue
        if search_txt in updated:
            updated = updated.replace(search_txt, replace_txt, 1)
            applied += 1
        else:
            # Tolerant whitespace-stripped line match fallback
            stripped_search = search_txt.strip()
            if stripped_search and stripped_search in updated:
                updated = updated.replace(stripped_search, replace_txt.strip(), 1)
                applied += 1
    return updated, applied


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    try:
        parsed = json.loads(raw or "")
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


def _infer_title_from_html(html: str, fallback: str) -> str:
    m = re.search(r"<title\b[^>]*>([\s\S]*?)</title\s*>", html, flags=re.IGNORECASE)
    if m:
        candidate = re.sub(r"\s+", " ", m.group(1)).strip()
        if 2 <= len(candidate) <= 80 and candidate not in ("Document", "交互式学习网页"):
            return candidate
    m_h1 = re.search(r"<h1\b[^>]*>([\s\S]*?)</h1\s*>", html, flags=re.IGNORECASE)
    if m_h1:
        candidate = re.sub(r"<[^>]+>", "", m_h1.group(1))
        candidate = re.sub(r"\s+", " ", candidate).strip()
        if 2 <= len(candidate) <= 80:
            return candidate
    return fallback[:80]


def _row_to_version(row: sqlite3.Row, *, include_html: bool = True) -> InteractiveHtmlVersionResponse:
    return InteractiveHtmlVersionResponse(
        id=str(row["id"]),
        artifact_id=str(row["artifact_id"]),
        revision=int(row["revision"]),
        instruction=str(row["instruction"] or ""),
        html_content=str(row["html_content"] or "") if include_html else "",
        provider=str(row["provider"] or ""),
        model=str(row["model"] or ""),
        verification=_safe_json_loads(row["verification_json"], {}),
        created_at=str(row["created_at"]),
    )


def _row_to_artifact(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    include_versions: bool = True,
    include_preview: bool = True,
    revision: int | None = None,
    theme: Literal["light", "dark"] = "light",
) -> InteractiveHtmlArtifactResponse:
    art_id = str(row["id"])
    ver_rows = conn.execute(
        "SELECT id, artifact_id, revision, instruction, html_content, provider, model, verification_json, created_at "
        "FROM forge_html_versions "
        "WHERE artifact_id = ? "
        "ORDER BY revision DESC",
        (art_id,),
    ).fetchall()

    selected_html = str(row["current_html"] or "")
    selected_rev = int(row["current_revision"] or 1)
    selected_verif = _safe_json_loads(row["verification_json"], {})

    if revision is not None:
        matched = next((vr for vr in ver_rows if int(vr["revision"]) == revision), None)
        if matched is None:
            raise WorkspaceError(404, "html_version_not_found", f"未找到该交互式网页的 v{revision} 版本。")
        selected_html = str(matched["html_content"] or "")
        selected_rev = int(matched["revision"])
        selected_verif = _safe_json_loads(matched["verification_json"], {})

    preview_html = ""
    libs_inlined: list[str] = []
    sec_warnings: list[str] = []
    cfg_parsed = _safe_json_loads(row["config_json"], {})
    visual_style = str(cfg_parsed.get("visual_style") or "lab")
    if include_preview and selected_html:
        default_code_lang = resolve_notebook_code_language(conn, str(row["notebook_id"]))
        bundled = bundle_interactive_html(
            selected_html,
            mode="preview",
            initial_theme=theme,
            visual_style=visual_style,
            default_code_lang=default_code_lang,
        )
        preview_html = bundled.bundled_html
        libs_inlined = bundled.libs_inlined
        sec_warnings = bundled.security_warnings

    versions = (
        [_row_to_version(vr, include_html=False) for vr in ver_rows]
        if include_versions
        else []
    )
    return InteractiveHtmlArtifactResponse(
        id=art_id,
        notebook_id=str(row["notebook_id"]),
        title=str(row["title"]),
        page_type=str(row["page_type"]),  # type: ignore[arg-type]
        depth=str(row["depth"]),  # type: ignore[arg-type]
        prompt=str(row["prompt"] or ""),
        source_ids=_safe_json_loads(row["source_ids_json"], []),
        conversation_ids=_safe_json_loads(row["conversation_ids_json"], []),
        config=_safe_json_loads(row["config_json"], {}),
        current_revision=selected_rev,
        current_html=selected_html,
        preview_html=preview_html,
        libs_inlined=libs_inlined,
        security_warnings=sec_warnings,
        meta=_safe_json_loads(row["meta_json"], {}),
        verification=selected_verif,
        versions=versions,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def list_interactive_html_artifacts(
    conn: sqlite3.Connection,
    notebook_id: str,
) -> list[InteractiveHtmlArtifactResponse]:
    require_notebook(conn, notebook_id)
    rows = conn.execute(
        "SELECT * FROM forge_html_artifacts "
        "WHERE notebook_id = ? "
        "ORDER BY updated_at DESC, id DESC",
        (notebook_id,),
    ).fetchall()
    return [
        _row_to_artifact(conn, row, include_versions=False, include_preview=False)
        for row in rows
    ]


def get_interactive_html_artifact(
    conn: sqlite3.Connection,
    notebook_id: str,
    artifact_id: str,
    *,
    revision: int | None = None,
    theme: Literal["light", "dark"] = "light",
    include_preview: bool = True,
) -> InteractiveHtmlArtifactResponse:
    require_notebook(conn, notebook_id)
    row = conn.execute(
        "SELECT * FROM forge_html_artifacts WHERE id = ? AND notebook_id = ?",
        (artifact_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "html_artifact_not_found", "未找到对应的交互式网页成果。")
    return _row_to_artifact(
        conn,
        row,
        include_versions=True,
        include_preview=include_preview,
        revision=revision,
        theme=theme,
    )


def delete_interactive_html_artifact(
    conn: sqlite3.Connection,
    notebook_id: str,
    artifact_id: str,
) -> None:
    require_notebook(conn, notebook_id)
    cur = conn.execute(
        "DELETE FROM forge_html_artifacts WHERE id = ? AND notebook_id = ?",
        (artifact_id, notebook_id),
    )
    if cur.rowcount == 0:
        raise WorkspaceError(404, "html_artifact_not_found", "未找到对应的交互式网页成果。")


def export_interactive_html_bundle(
    conn: sqlite3.Connection,
    notebook_id: str,
    artifact_id: str,
    *,
    revision: int | None = None,
    mode: Literal["preview", "export"] = "export",
    theme: Literal["light", "dark"] = "light",
) -> tuple[str, str]:
    art = get_interactive_html_artifact(
        conn, notebook_id, artifact_id, revision=revision, include_preview=False
    )
    visual_style = str(art.config.get("visual_style") or "lab")
    default_code_lang = resolve_notebook_code_language(conn, notebook_id)
    bundled = bundle_interactive_html(
        art.current_html,
        mode=mode,
        initial_theme=theme,
        visual_style=visual_style,
        default_code_lang=default_code_lang,
    )
    return art.title, bundled.bundled_html


async def _verify_and_auto_repair_html(
    *,
    source_html: str,
    target: Any,
    system_instructions: str,
    context_hint: str,
    auto_verify: bool,
    visual_style: str = "lab",
    on_stage: Callable[[str, str, int, str], None] | None = None,
) -> tuple[str, HtmlVerificationReport]:
    clean_html, _ = sanitize_source_html(extract_html_document(source_html))
    from ...cloud import policy
    if policy.CLOUD and not policy.PERSONAL:
        return clean_html, await verify_bundled_html_async(clean_html)
    if not auto_verify:
        return clean_html, HtmlVerificationReport(
            status="skipped",
            passed=True,
            checked_at=utc_now(),
            summary="已按配置关闭自动 Playwright 浏览器体检。",
        )

    bundled = bundle_interactive_html(
        clean_html, mode="preview", initial_theme="light", visual_style=visual_style
    )
    clean_html = bundled.source_html
    if on_stage:
        on_stage("generating", "正在无头浏览器体检脚本、公式与交互…", 86, target.display_label)
    report = await verify_bundled_html_async(bundled.bundled_html)

    repair_rounds = 0
    while report.status == "failed" and repair_rounds < MAX_AUTO_REPAIR_ROUNDS:
        repair_rounds += 1
        if on_stage:
            on_stage(
                "generating",
                f"检测到 {len(report.issues)} 项阻断问题，正在极速局部补丁修复…",
                90,
                target.display_label,
            )
        issue_lines = "\n".join(f"- {iss}" for iss in report.issues)
        repair_prompt = (
            "刚才生成的交互式网页在无头 Chromium 体检中出现以下阻断故障：\n"
            f"{issue_lines}\n\n"
            "请以**极速局部补丁**形式精确修复（不要重写整份 HTML！），仅输出 1–3 段如下格式的替换块：\n"
            "<<<<<<< SEARCH\n"
            "原 HTML 中需要修改的连续几行代码（逐字精确匹配）\n"
            "=======\n"
            "修复后的对应代码\n"
            ">>>>>>> REPLACE\n\n"
            f"## 主题：{context_hint[:240]}\n"
            f"## 当前源码\n```html\n{clean_html[:120_000]}\n```"
        )
        repair_sys = "你是前端排错专家，请只输出最小精确的 SEARCH/REPLACE 局部补丁修复脚本或渲染故障，切勿重复输出未改动的整页代码。"
        repair_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="medium_content",
            system_instructions=repair_sys,
            user_prompt=repair_prompt,
            estimated_content_tokens=4500,
            step_max_tokens=24576,
            timeout_seconds=300.0,
        )
        with llm_bridge.bind_forge_execution_plan(repair_plan):
            res = await call_forge_llm_with_runtime(
                target,
                system_instructions=repair_sys,
                user_prompt=repair_prompt,
                timeout_seconds=repair_plan.timeout_seconds,
                generation_params=repair_plan.to_generation_params(),
            )
        patched_html, patch_count = apply_search_replace_patches(clean_html, res.text)
        if patch_count > 0:
            clean_html, _ = sanitize_source_html(patched_html)
            bundled = bundle_interactive_html(
                clean_html, mode="preview", initial_theme="light", visual_style=visual_style
            )
            clean_html = bundled.source_html
            report = await verify_bundled_html_async(bundled.bundled_html)
        else:
            # Graceful fallback if model ignored patch format and returned a full HTML doc
            if "<!doctype html" in (res.text or "").lower() or "<html" in (res.text or "").lower():
                candidate = extract_html_document(res.text)
                if candidate and len(candidate) >= 120:
                    clean_html, _ = sanitize_source_html(candidate)
                    bundled = bundle_interactive_html(
                        clean_html, mode="preview", initial_theme="light", visual_style=visual_style
                    )
                    clean_html = bundled.source_html
                    report = await verify_bundled_html_async(bundled.bundled_html)
                else:
                    break
            else:
                break

    report.repair_rounds = repair_rounds
    return clean_html, report


def _build_generation_system_prompt(
    discipline_skill_prompt: str,
    *,
    page_type: InteractiveHtmlPageType = "auto",
    visual_style: str = "lab",
) -> str:
    base = _load_interactive_html_skill_prompt(page_type, visual_style)
    if discipline_skill_prompt.strip():
        # Keep discipline injection crisp so it guides terminology without bloating generation
        trimmed = discipline_skill_prompt.strip()[:800]
        return f"{base}\n\n## 学科术语与约定参考\n{trimmed}"
    return base


async def create_interactive_html_artifact(
    store: WorkspaceStore,
    notebook_id: str,
    req: InteractiveHtmlCreateRequest,
    *,
    on_stage: Callable[[str, str, int, str], None] | None = None,
) -> InteractiveHtmlArtifactResponse:
    if on_stage:
        on_stage("collecting", "正在读取课程资料与学科技能规范…", 12, "")

    visual_style = str(req.visual_style or "lab")
    user_topic_hint = " ".join(
        p for p in ((req.title or "").strip(), req.prompt.strip()) if p
    )
    with store.transaction(write=False) as conn:
        nb = require_notebook(conn, notebook_id)
        nb_title = str(nb["title"])
        # Only legacy callers omitting both selectors use the course-wide default.
        default_scope = not req.allow_free_generation and not (
            {"source_ids", "conversation_ids"} & req.model_fields_set
        )
        target_err: WorkspaceError | None = None
        try:
            target = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.selected_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
                prefer_fast=True,
            )
        except WorkspaceError as exc:
            target = None
            target_err = exc
        html_budget = resolve_target_grounding_budget(target, 10, 5_000)
        evidence = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=None if default_scope else req.source_ids,
            conversation_ids=None if default_scope else req.conversation_ids,
            allow_empty_evidence=req.allow_free_generation,
            budget=html_budget,
            query_hint=user_topic_hint or None,
            coverage_hint=req.prompt.strip(),
        )
        if target_err is not None:
            raise target_err
        assert target is not None
        skill_prompt = resolve_skills_prompt(conn, notebook_id, scope="html").prompt_block

    system_instructions = _build_generation_system_prompt(
        skill_prompt, page_type=req.page_type, visual_style=visual_style
    )
    feature_lines = [
        f"- {FEATURE_INSTRUCTIONS[f]}" for f in req.features if f in FEATURE_INSTRUCTIONS
    ]
    features_block = (
        "\n".join(feature_lines)
        if feature_lines
        else "- 请自主搭配最直观的可视化交互与随堂快检。"
    )
    user_topic = req.prompt.strip() or (req.title or "").strip() or f"围绕《{nb_title}》核心知识点制作交互式学习网页"
    evidence_block = evidence.render_prompt_context(max_chars=html_budget.max_chars).strip()

    user_prompt = (
        f"课程：《{nb_title}》｜形态：{PAGE_TYPE_LABELS[req.page_type]}｜深度：{DEPTH_LABELS[req.depth]}\n"
        f"任务要求：{user_topic}\n"
        f"期望特性：\n{features_block}\n\n"
        f"## 精选课程资料参考（保持符号与定义一致，不必逐字搬运）\n{evidence_block}\n\n"
        f"直接输出完整单个 HTML5 文档（<!DOCTYPE html> 开头，</html> 结尾）。"
    )

    if on_stage:
        on_stage("generating", "正在编写交互式网页…", 28, target.display_label)

    html_timeout = 1200.0 if is_high_reasoning_effort(target.reasoning_effort) else 900.0
    html_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="code_artifact",
        system_instructions=system_instructions,
        user_prompt=user_prompt,
        estimated_content_tokens=28000,
        timeout_seconds=html_timeout,
    )
    with llm_bridge.bind_forge_execution_plan(html_plan):
        llm_res = await call_forge_llm_with_runtime(
            target,
            system_instructions=system_instructions,
            user_prompt=user_prompt,
            timeout_seconds=html_plan.timeout_seconds,
            generation_params=html_plan.to_generation_params(),
        )
    raw_html = extract_html_document(llm_res.text)
    if not raw_html or len(raw_html) < 120:
        raise WorkspaceError(502, "html_generation_empty", "模型未返回有效的 HTML 网页源码，请重试或更换模型。")

    clean_html, verif_report = await _verify_and_auto_repair_html(
        source_html=raw_html,
        target=target,
        system_instructions=system_instructions,
        context_hint=user_topic,
        auto_verify=req.auto_verify,
        visual_style=visual_style,
        on_stage=on_stage,
    )
    bundled = bundle_interactive_html(
        clean_html, mode="preview", initial_theme="light", visual_style=visual_style
    )

    if on_stage:
        on_stage("saving", "正在保存交互式网页与版本快照…", 94, target.display_label)

    fallback_title = (req.title or "").strip() or (
        req.prompt.strip().splitlines()[0][:40] if req.prompt.strip() else f"{nb_title} · 交互式网页"
    )
    final_title = (req.title or "").strip() or _infer_title_from_html(clean_html, fallback_title)
    now_iso = utc_now()
    art_id = str(uuid4())
    ver_id = str(uuid4())
    cfg_dict = {
        "page_type": req.page_type,
        "depth": req.depth,
        "visual_style": visual_style,
        "features": list(req.features),
        "allow_free_generation": req.allow_free_generation,
        "auto_verify": req.auto_verify,
        "provider_kind": target.kind,
        "provider_id": target.cfg.id if target.cfg else None,
        "model": llm_res.model or target.model_id,
        "reasoning_effort": target.reasoning_effort,
    }
    meta_dict = {
        "provider": llm_res.provider_name or target.display_label,
        "model": llm_res.model or target.model_id,
        "libs_inlined": bundled.libs_inlined,
        "security_warnings": bundled.security_warnings,
        "source_count": len(evidence.source_ids),
    }
    verif_dict = verif_report.model_dump()

    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        require_notebook(conn, notebook_id)
        conn.execute(
            "INSERT INTO forge_html_artifacts "
            "  (id, notebook_id, title, page_type, depth, prompt, source_ids_json, conversation_ids_json, "
            "   config_json, current_revision, current_html, meta_json, verification_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
            (
                art_id,
                notebook_id,
                final_title,
                req.page_type,
                req.depth,
                req.prompt.strip(),
                json.dumps(evidence.source_ids, ensure_ascii=False),
                json.dumps(evidence.conversation_ids, ensure_ascii=False),
                json.dumps(cfg_dict, ensure_ascii=False),
                clean_html,
                json.dumps(meta_dict, ensure_ascii=False),
                json.dumps(verif_dict, ensure_ascii=False),
                now_iso,
                now_iso,
            ),
        )
        conn.execute(
            "INSERT INTO forge_html_versions "
            "  (id, artifact_id, notebook_id, revision, instruction, html_content, provider, model, verification_json, created_at) "
            "VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?)",
            (
                ver_id,
                art_id,
                notebook_id,
                req.prompt.strip() or "初始生成",
                clean_html,
                meta_dict["provider"],
                meta_dict["model"],
                json.dumps(verif_dict, ensure_ascii=False),
                now_iso,
            ),
        )
        return get_interactive_html_artifact(conn, notebook_id, art_id)


async def refine_interactive_html_artifact(
    store: WorkspaceStore,
    notebook_id: str,
    artifact_id: str,
    req: InteractiveHtmlRefineRequest,
    *,
    on_stage: Callable[[str, str, int, str], None] | None = None,
) -> InteractiveHtmlArtifactResponse:
    if on_stage:
        on_stage("collecting", "正在读取当前网页版本与课程依据…", 15, "")

    with store.transaction(write=False) as conn:
        art = get_interactive_html_artifact(
            conn, notebook_id, artifact_id, include_preview=False
        )
        if req.base_revision is not None and art.current_revision != req.base_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "网页已有更新，请刷新后再提交修改。")
        cfg = art.config
        visual_style = str(cfg.get("visual_style") or "lab")
        target = resolve_forge_provider_runtime(
            conn,
            provider_kind=req.provider_kind or cfg.get("provider_kind"),
            provider_id=req.provider_id or cfg.get("provider_id"),
            recipient_revision=req.selected_revision,
            model=req.model or cfg.get("model"),
            reasoning_effort=req.reasoning_effort or cfg.get("reasoning_effort"),
            prefer_fast=True,
        )
        skill_prompt = resolve_skills_prompt(conn, notebook_id, scope="html").prompt_block
        ref_budget = resolve_target_grounding_budget(target, 8, 3_000)
        evidence = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=art.source_ids,
            conversation_ids=art.conversation_ids,
            allow_empty_evidence=cfg.get("allow_free_generation") is True,
            budget=ref_budget,
            query_hint=f"{art.title} {req.instruction.strip()}",
            coverage_hint=req.instruction.strip(),
        )

    system_instructions = _build_generation_system_prompt(
        skill_prompt, page_type=art.page_type, visual_style=visual_style
    )
    user_prompt = (
        f"请基于当前第 v{art.current_revision} 版交互式网页「{art.title}」，按用户指令完成迭代修改。\n"
        f"- **局部修改强烈推荐极速补丁格式**（仅输出 1–5 段 `<<<<<<< SEARCH\\n原代码\\n=======\\n新代码\\n>>>>>>> REPLACE` 替换块，耗时仅数秒）；\n"
        f"- 若指令涉及全页大幅重构，可直接输出完整 HTML5 文档（`<!DOCTYPE html>` 开头，`</html>` 结尾）。\n\n"
        f"## 用户修改指令\n{req.instruction.strip()}\n\n"
        f"## 精选课程参考（如涉及）\n{evidence.render_prompt_context(max_chars=ref_budget.max_chars)}\n\n"
        f"## 当前版本 HTML 源码\n```html\n{art.current_html[:55_000]}\n```"
    )

    if on_stage:
        on_stage("generating", "正在极速迭代修改网页…", 35, target.display_label)

    refine_timeout = 1200.0 if is_high_reasoning_effort(target.reasoning_effort) else 900.0
    refine_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="code_artifact",
        system_instructions=system_instructions,
        user_prompt=user_prompt,
        estimated_content_tokens=24000,
        timeout_seconds=refine_timeout,
    )
    with llm_bridge.bind_forge_execution_plan(refine_plan):
        llm_res = await call_forge_llm_with_runtime(
            target,
            system_instructions=system_instructions,
            user_prompt=user_prompt,
            timeout_seconds=refine_plan.timeout_seconds,
            generation_params=refine_plan.to_generation_params(),
        )
    patched_html, patch_count = apply_search_replace_patches(art.current_html, llm_res.text)
    if patch_count > 0:
        raw_html = patched_html
    else:
        raw_html = extract_html_document(llm_res.text)
    if not raw_html or len(raw_html) < 120:
        raise WorkspaceError(502, "html_generation_empty", "模型未返回有效的修改后 HTML 源码。")

    clean_html, verif_report = await _verify_and_auto_repair_html(
        source_html=raw_html,
        target=target,
        system_instructions=system_instructions,
        context_hint=f"{art.title} · {req.instruction.strip()}",
        auto_verify=req.auto_verify if "auto_verify" in req.model_fields_set else cfg.get("auto_verify") is not False,
        visual_style=visual_style,
        on_stage=on_stage,
    )
    bundled = bundle_interactive_html(
        clean_html, mode="preview", initial_theme="light", visual_style=visual_style
    )

    if on_stage:
        on_stage("saving", "正在保存新版本快照…", 94, target.display_label)

    now_iso = utc_now()
    verif_dict = verif_report.model_dump()
    provider_name = llm_res.provider_name or target.display_label
    model_name = llm_res.model or target.model_id

    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        row = conn.execute(
            "SELECT current_revision, meta_json FROM forge_html_artifacts WHERE id = ? AND notebook_id = ?",
            (artifact_id, notebook_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "html_artifact_not_found", "未找到对应的交互式网页成果。")
        if row["current_revision"] != art.current_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "网页在微调期间已有更新，已保留当前版本。")
        max_rev_row = conn.execute(
            "SELECT COALESCE(MAX(revision), 0) FROM forge_html_versions WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        next_rev = max(int(row["current_revision"] or 0), int(max_rev_row[0] or 0)) + 1
        meta = _safe_json_loads(row["meta_json"], {})
        meta["provider"] = provider_name
        meta["model"] = model_name
        meta["libs_inlined"] = bundled.libs_inlined
        meta["security_warnings"] = bundled.security_warnings

        conn.execute(
            "INSERT INTO forge_html_versions "
            "  (id, artifact_id, notebook_id, revision, instruction, html_content, provider, model, verification_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(uuid4()),
                artifact_id,
                notebook_id,
                next_rev,
                req.instruction.strip(),
                clean_html,
                provider_name,
                model_name,
                json.dumps(verif_dict, ensure_ascii=False),
                now_iso,
            ),
        )
        conn.execute(
            "UPDATE forge_html_artifacts "
            "SET current_revision = ?, current_html = ?, meta_json = ?, verification_json = ?, updated_at = ? "
            "WHERE id = ? AND notebook_id = ?",
            (
                next_rev,
                clean_html,
                json.dumps(meta, ensure_ascii=False),
                json.dumps(verif_dict, ensure_ascii=False),
                now_iso,
                artifact_id,
                notebook_id,
            ),
        )
        return get_interactive_html_artifact(conn, notebook_id, artifact_id)


def restore_interactive_html_version(
    conn: sqlite3.Connection,
    notebook_id: str,
    artifact_id: str,
    revision: int,
) -> InteractiveHtmlArtifactResponse:
    require_notebook(conn, notebook_id)
    row = conn.execute(
        "SELECT id, current_revision, meta_json FROM forge_html_artifacts WHERE id = ? AND notebook_id = ?",
        (artifact_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "html_artifact_not_found", "未找到对应的交互式网页成果。")
    ver = conn.execute(
        "SELECT revision, html_content, provider, model, verification_json "
        "FROM forge_html_versions WHERE artifact_id = ? AND notebook_id = ? AND revision = ?",
        (artifact_id, notebook_id, revision),
    ).fetchone()
    if ver is None:
        raise WorkspaceError(404, "html_version_not_found", f"未找到 v{revision} 历史版本。")

    now_iso = utc_now()
    max_rev_row = conn.execute(
        "SELECT COALESCE(MAX(revision), 0) FROM forge_html_versions WHERE artifact_id = ?",
        (artifact_id,),
    ).fetchone()
    next_rev = max(int(row["current_revision"] or 0), int(max_rev_row[0] or 0)) + 1
    restored_html = str(ver["html_content"])
    bundled = bundle_interactive_html(restored_html, mode="preview", initial_theme="light")
    meta = _safe_json_loads(row["meta_json"], {})
    meta["libs_inlined"] = bundled.libs_inlined
    meta["security_warnings"] = bundled.security_warnings

    conn.execute(
        "INSERT INTO forge_html_versions "
        "  (id, artifact_id, notebook_id, revision, instruction, html_content, provider, model, verification_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid4()),
            artifact_id,
            notebook_id,
            next_rev,
            f"恢复自 v{revision}",
            restored_html,
            str(ver["provider"] or ""),
            str(ver["model"] or ""),
            str(ver["verification_json"] or "{}"),
            now_iso,
        ),
    )
    conn.execute(
        "UPDATE forge_html_artifacts "
        "SET current_revision = ?, current_html = ?, meta_json = ?, verification_json = ?, updated_at = ? "
        "WHERE id = ? AND notebook_id = ?",
        (
            next_rev,
            restored_html,
            json.dumps(meta, ensure_ascii=False),
            str(ver["verification_json"] or "{}"),
            now_iso,
            artifact_id,
            notebook_id,
        ),
    )
    return get_interactive_html_artifact(conn, notebook_id, artifact_id)


async def reverify_interactive_html_artifact(
    store: WorkspaceStore,
    notebook_id: str,
    artifact_id: str,
) -> InteractiveHtmlArtifactResponse:
    with store.transaction(write=False) as conn:
        art = get_interactive_html_artifact(conn, notebook_id, artifact_id, include_preview=False)
    visual_style = str(art.config.get("visual_style") or "lab")
    bundled = bundle_interactive_html(
        art.current_html, mode="preview", initial_theme="light", visual_style=visual_style
    )
    report = await verify_bundled_html_async(bundled.bundled_html)
    verif_json = json.dumps(report.model_dump(), ensure_ascii=False)
    now_iso = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE forge_html_artifacts SET verification_json = ?, updated_at = ? WHERE id = ? AND notebook_id = ?",
            (verif_json, now_iso, artifact_id, notebook_id),
        )
        conn.execute(
            "UPDATE forge_html_versions SET verification_json = ? WHERE artifact_id = ? AND revision = ?",
            (verif_json, artifact_id, art.current_revision),
        )
        return get_interactive_html_artifact(conn, notebook_id, artifact_id)
