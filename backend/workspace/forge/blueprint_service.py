"""V2-6c Two-stage proposition blueprint planning for Forge Exam Papers & Interactive Quizzes."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from . import llm_bridge
from .grounding import CourseEvidenceBundle
from .llm_bridge import ForgeRuntimeTarget, try_parse_json_object
from .models import ExamPaperCreateRequest, ExamSectionSpec, QualityMode, QuizCreateRequest, QuizQuestionType

_LOGGER = logging.getLogger(__name__)

VerifyKind = Literal["none", "math", "python", "sql"]
BlueprintDifficultyTag = Literal["基础", "中等", "压轴"]

_QUIZ_TYPE_LABELS: dict[QuizQuestionType, str] = {
    "single_choice": "单选题",
    "multiple_choice": "多选题",
    "true_false": "判断题",
    "fill_blank": "填空题",
    "short_answer": "简答题",
}


class BlueprintSection(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    question_type: str = Field(default="custom", max_length=40)
    count: int = Field(default=1, ge=1, le=100)
    points_each: float = Field(default=0.0, ge=0.0, le=100.0)


class BlueprintItem(BaseModel):
    number: int = Field(ge=1, le=500)
    section_label: str = Field(default="", max_length=80)
    question_type: str = Field(default="custom", max_length=40)
    points: float = Field(default=0.0, ge=0.0, le=100.0)
    knowledge_point: str = Field(min_length=1, max_length=120)
    difficulty_tag: BlueprintDifficultyTag = "中等"
    verify_kind: VerifyKind = "none"
    design_note: str = Field(default="", max_length=240)


class PropositionBlueprint(BaseModel):
    target_kind: Literal["exam_paper", "quiz"] = "exam_paper"
    title: str = Field(default="", max_length=140)
    total_score: float = Field(default=100.0, ge=0.0, le=500.0)
    sections: list[BlueprintSection] = Field(default_factory=list)
    items: list[BlueprintItem] = Field(default_factory=list)
    discipline_hint: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=400)


def _detect_default_verify_kind(text: str) -> VerifyKind:
    low = (text or "").lower()
    if re.search(r"\b(?:python|pandas|numpy|dataframe|iloc|loc|matplotlib|列表切片|推导式|算法|程序|代码)\b", low):
        return "python"
    if re.search(r"\b(?:sql|select|join|group by|数据库|关系代数|范式)\b", low):
        return "sql"
    if re.search(r"(?:微积分|概率|数理统计|线性代数|高等数学|微分|积分|矩阵|极限|方程|计算|推导|方差|期望|梯度)", text or ""):
        return "math"
    return "none"


def build_fallback_exam_blueprint(
    title: str,
    sections: list[ExamSectionSpec],
    bundle: CourseEvidenceBundle,
) -> PropositionBlueprint:
    """Deterministic fallback blueprint when LLM JSON blueprint fails or is skipped."""
    bp_sections: list[BlueprintSection] = []
    bp_items: list[BlueprintItem] = []
    default_vk = _detect_default_verify_kind(f"{bundle.notebook_title} {title}")
    q_num = 1
    total = 0.0
    for sec in sections:
        label = sec.label.strip() or sec.type
        bp_sections.append(
            BlueprintSection(
                label=label,
                question_type=sec.type,
                count=sec.count,
                points_each=sec.points_each,
            )
        )
        total += sec.count * sec.points_each
        for idx in range(sec.count):
            diff_tag: BlueprintDifficultyTag = (
                "基础" if idx == 0 else ("压轴" if idx == sec.count - 1 and sec.count >= 3 else "中等")
            )
            bp_items.append(
                BlueprintItem(
                    number=q_num,
                    section_label=label,
                    question_type=sec.type,
                    points=sec.points_each,
                    knowledge_point=f"《{bundle.notebook_title}》核心考点 {q_num}",
                    difficulty_tag=diff_tag,
                    verify_kind=default_vk if sec.type in ("calculation", "fill_blank", "single_choice", "custom") else "none",
                    design_note="",
                )
            )
            q_num += 1
    return PropositionBlueprint(
        target_kind="exam_paper",
        title=title,
        total_score=round(total, 2),
        sections=bp_sections,
        items=bp_items,
        discipline_hint=bundle.notebook_title[:60],
        notes="按预设结构自动生成的命题蓝图",
    )


def build_fallback_quiz_blueprint(
    title: str,
    counts: dict[QuizQuestionType, int],
    bundle: CourseEvidenceBundle,
    *,
    count_mode: str = "fixed",
    max_total_count: int = 60,
) -> PropositionBlueprint:
    bp_sections: list[BlueprintSection] = []
    bp_items: list[BlueprintItem] = []
    default_vk = _detect_default_verify_kind(f"{bundle.notebook_title} {title}")
    q_num = 1
    for qtype in ("single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer"):
        cnt = int(counts.get(qtype, 0) or 0)  # type: ignore[arg-type]
        if cnt <= 0:
            continue
        label = _QUIZ_TYPE_LABELS[qtype]  # type: ignore[index]
        bp_sections.append(
            BlueprintSection(label=label, question_type=qtype, count=cnt, points_each=1.0)
        )
        for idx in range(cnt):
            diff_tag: BlueprintDifficultyTag = (
                "基础" if idx == 0 else ("压轴" if idx == cnt - 1 and cnt >= 3 else "中等")
            )
            bp_items.append(
                BlueprintItem(
                    number=q_num,
                    section_label=label,
                    question_type=qtype,
                    points=1.0,
                    knowledge_point=f"《{bundle.notebook_title}》核心知识点 {q_num}",
                    difficulty_tag=diff_tag,
                    verify_kind=default_vk,
                    design_note="",
                )
            )
            q_num += 1
    notes = (
        f"自动题量模式（按参考资料动态提取，上限 {max_total_count} 题；正文阶段将按原卷/考点密度自动展开）"
        if count_mode == "auto" and not bp_items
        else "按题型配比生成的测验蓝图"
    )
    return PropositionBlueprint(
        target_kind="quiz",
        title=title,
        total_score=float(len(bp_items)),
        sections=bp_sections,
        items=bp_items,
        discipline_hint=bundle.notebook_title[:60],
        notes=notes,
    )


def _normalize_blueprint_from_dict(
    raw: dict[str, Any],
    *,
    target_kind: Literal["exam_paper", "quiz"],
    fallback: PropositionBlueprint,
) -> PropositionBlueprint:
    raw_items = raw.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return fallback
    items: list[BlueprintItem] = []
    for idx, entry in enumerate(raw_items[:200], 1):
        if not isinstance(entry, dict):
            continue
        kp = str(entry.get("knowledge_point") or "").strip()[:120]
        if not kp:
            continue
        diff_raw = str(entry.get("difficulty_tag") or "中等").strip()
        diff_tag: BlueprintDifficultyTag = (
            diff_raw if diff_raw in ("基础", "中等", "压轴") else "中等"  # type: ignore[assignment]
        )
        vk_raw = str(entry.get("verify_kind") or "none").strip().lower()
        vk: VerifyKind = (
            vk_raw if vk_raw in ("none", "math", "python", "sql") else "none"  # type: ignore[assignment]
        )
        try:
            pts = max(0.0, min(100.0, float(entry.get("points") or 0.0)))
        except (TypeError, ValueError):
            pts = 0.0
        try:
            num = max(1, int(entry.get("number") or idx))
        except (TypeError, ValueError):
            num = idx
        items.append(
            BlueprintItem(
                number=num,
                section_label=str(entry.get("section_label") or "").strip()[:80],
                question_type=str(entry.get("question_type") or "custom").strip()[:40],
                points=pts,
                knowledge_point=kp,
                difficulty_tag=diff_tag,
                verify_kind=vk,
                design_note=str(entry.get("design_note") or "").strip()[:240],
            )
        )
    if not items:
        return fallback

    raw_secs = raw.get("sections")
    sections: list[BlueprintSection] = []
    if isinstance(raw_secs, list):
        for s in raw_secs[:20]:
            if not isinstance(s, dict):
                continue
            lbl = str(s.get("label") or "").strip()[:80]
            if not lbl:
                continue
            try:
                cnt = max(1, min(100, int(s.get("count") or 1)))
            except (TypeError, ValueError):
                cnt = 1
            try:
                pe = max(0.0, min(100.0, float(s.get("points_each") or 0.0)))
            except (TypeError, ValueError):
                pe = 0.0
            sections.append(
                BlueprintSection(
                    label=lbl,
                    question_type=str(s.get("question_type") or "custom").strip()[:40],
                    count=cnt,
                    points_each=pe,
                )
            )
    if not sections:
        sections = fallback.sections

    try:
        total_score = float(raw.get("total_score") or 0.0)
    except (TypeError, ValueError):
        total_score = 0.0
    if total_score <= 0:
        total_score = round(sum(s.count * s.points_each for s in sections), 2) or fallback.total_score

    return PropositionBlueprint(
        target_kind=target_kind,
        title=str(raw.get("title") or fallback.title).strip()[:140] or fallback.title,
        total_score=round(total_score, 2),
        sections=sections,
        items=items,
        discipline_hint=str(raw.get("discipline_hint") or fallback.discipline_hint).strip()[:80],
        notes=str(raw.get("notes") or "").strip()[:400],
    )


async def generate_exam_blueprint(
    bundle: CourseEvidenceBundle,
    req: ExamPaperCreateRequest,
    sections: list[ExamSectionSpec],
    title: str,
    target: ForgeRuntimeTarget,
    *,
    on_stage: Callable[[str, str, int, str | None], None] | None = None,
) -> PropositionBlueprint:
    """Stage 1: Plan a structured exam proposition blueprint before generating full questions."""
    fallback = build_fallback_exam_blueprint(title, sections, bundle)
    if on_stage:
        on_stage("blueprint", "正在规划命题蓝图与考点分布…", 18, target.display_label)

    has_syllabus = req.structure_mode == "mimic_past_exam" and bool(bundle.has_past_exam_hint)
    sec_lines = "\n".join(
        f"- {s.label or s.type}（{s.type}）：{s.count} 题，每题 {s.points_each:g} 分"
        for s in sections
    )
    sys_prompt = (
        "你是资深高校课程命题组长。请先为本套试卷规划严谨、无重复的「命题蓝图」，严格输出单个合法 JSON 对象（不要 markdown 围栏外废话）。\n"
        "JSON 字段规范：\n"
        '{"title":"试卷标题","total_score":100,"discipline_hint":"学科特征","notes":"命题策略简述",'
        '"sections":[{"label":"大题名称","question_type":"single_choice|multiple_choice|fill_blank|calculation|short_answer|custom","count":5,"points_each":4}],'
        '"items":[{"number":1,"section_label":"大题名称","question_type":"single_choice","points":4,'
        '"knowledge_point":"具体考点","difficulty_tag":"基础|中等|压轴","verify_kind":"none|math|python|sql","design_note":"题干考查切入点与防重设计"}]}\n'
        "规则：\n"
        "1. 若资料含考纲/真题题型与分值表，sections 必须 100% 严格复刻考纲题型、题量与分值；否则严格遵循给定大题结构。\n"
        "2. 每道题的 knowledge_point 与 design_note 必须彼此区分，覆盖不同章节与核心考点，不重复考同一概念。\n"
        "3. verify_kind 实事求是标注：涉及数值/公式计算推导标 math；涉及 Python/NumPy/Pandas 代码运行输出或排错标 python；涉及 SQL 查询/建表标 sql；纯文字概念论述标 none。"
    )
    user_parts = [
        f"课程：《{bundle.notebook_title}》",
        f"试卷标题：{title}",
        f"难度档位：{bundle.effective_difficulty}｜思维发散度：{req.creativity_level}/5",
        f"是否检测到考纲/题型说明：{'是（最高优先级按考纲结构规划）' if has_syllabus else '否'}",
        f"参考大题结构：\n{sec_lines}",
    ]
    if req.structure_mode == "custom":
        sys_prompt += "\n自定义结构优先于参考卷，请严格遵循指定的题型、题数与每题分值。"
    if req.extra_prompt.strip():
        user_parts.append(f"用户补充要求：{req.extra_prompt.strip()}")
    user_parts.append(bundle.render_prompt_context(max_chars=bundle.budget_chars or 6500))

    try:
        bp_user = "\n\n".join(user_parts)
        bp_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="short_structured",
            system_instructions=sys_prompt,
            user_prompt=bp_user,
            estimated_content_tokens=2600,
            step_max_tokens=12288,
            timeout_seconds=240.0,
        )
        with llm_bridge.bind_forge_execution_plan(bp_plan):
            res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=bp_user,
                schema_name="forge_exam_blueprint",
                timeout_seconds=bp_plan.timeout_seconds,
                generation_params=bp_plan.to_generation_params(),
            )
        parsed = try_parse_json_object(res.text)
        if parsed:
            return _normalize_blueprint_from_dict(parsed, target_kind="exam_paper", fallback=fallback)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if llm_bridge.is_fatal_batch_error(exc):
            raise
        _LOGGER.warning("Exam blueprint LLM planning fallback to skeleton: %s", exc)
    return fallback


async def generate_quiz_blueprint(
    bundle: CourseEvidenceBundle,
    req: QuizCreateRequest,
    title: str,
    target: ForgeRuntimeTarget,
    *,
    on_stage: Callable[[str, str, int, str | None], None] | None = None,
) -> PropositionBlueprint:
    """Stage 1: Plan a structured quiz proposition blueprint."""
    is_auto_count = getattr(req, "count_mode", "fixed") == "auto"
    fallback = build_fallback_quiz_blueprint(
        title,
        req.counts,
        bundle,
        count_mode="auto" if is_auto_count else "fixed",
        max_total_count=int(getattr(req, "max_total_count", 60) or 60),
    )
    if on_stage:
        on_stage("blueprint", "正在规划测验考点蓝图…", 18, target.display_label)

    count_desc = (
        f"自动题量（跟随参考资料提取/智能决定题量，最多 {int(getattr(req, 'max_total_count', 60) or 60)} 题）"
        if is_auto_count
        else "、".join(f"{_QUIZ_TYPE_LABELS[k]} {v} 题" for k, v in req.counts.items() if v > 0)
    )
    sys_prompt = (
        "你是高校课程测验命题组长。请规划无重复、有梯度的测验蓝图，严格输出单个合法 JSON 对象：\n"
        '{"title":"测验标题","total_score":10,"discipline_hint":"学科特征","notes":"简述",'
        '"sections":[{"label":"单选题","question_type":"single_choice","count":5,"points_each":1}],'
        '"items":[{"number":1,"section_label":"单选题","question_type":"single_choice","points":1,'
        '"knowledge_point":"具体考点","difficulty_tag":"基础|中等|压轴","verify_kind":"none|math|python|sql","design_note":"考查切入点"}]}\n'
        "要求：严格匹配各类题型题量（自动题量模式则按资料原卷/密度规划）；各题考点分散不重复；verify_kind 按实际计算/代码/SQL/概念如实标注。"
    )
    user_parts = [
        f"课程：《{bundle.notebook_title}》",
        f"测验标题：{title}",
        f"题型与题量：{count_desc}",
        f"难度：{bundle.effective_difficulty}｜思维发散度：{req.creativity_level}/5",
    ]
    if req.extra_prompt.strip():
        user_parts.append(f"用户补充要求：{req.extra_prompt.strip()}")
    user_parts.append(bundle.render_prompt_context(max_chars=bundle.budget_chars or 5500))

    try:
        qbp_user = "\n\n".join(user_parts)
        qbp_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="short_structured",
            system_instructions=sys_prompt,
            user_prompt=qbp_user,
            estimated_content_tokens=2200,
            step_max_tokens=12288,
            timeout_seconds=240.0,
        )
        with llm_bridge.bind_forge_execution_plan(qbp_plan):
            res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=qbp_user,
                schema_name="forge_quiz_blueprint",
                timeout_seconds=qbp_plan.timeout_seconds,
                generation_params=qbp_plan.to_generation_params(),
            )
        parsed = try_parse_json_object(res.text)
        if parsed:
            return _normalize_blueprint_from_dict(parsed, target_kind="quiz", fallback=fallback)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if llm_bridge.is_fatal_batch_error(exc):
            raise
        _LOGGER.warning("Quiz blueprint LLM planning fallback to skeleton: %s", exc)
    return fallback


def render_blueprint_prompt_block(bp: PropositionBlueprint) -> str:
    """Format a confirmed/generated blueprint into a concise mandatory prompt block for Stage 2."""
    if not bp.sections and not bp.items:
        return ""
    lines = [
        "【已确认命题蓝图（请严格按以下大题结构、题号、考点、难度与分值逐题命制，不得漏题或擅自更改题数）】",
        f"计划总分：{bp.total_score:g} 分",
    ]
    if bp.sections:
        lines.append("大题结构：")
        for idx, sec in enumerate(bp.sections, 1):
            pts_part = f"，每题 {sec.points_each:g} 分，共 {sec.count * sec.points_each:g} 分" if sec.points_each > 0 else ""
            lines.append(f"  {idx}. {sec.label}（{sec.question_type}）：{sec.count} 题{pts_part}")
    if bp.items:
        lines.append("逐题规划：")
        for it in bp.items[:120]:
            pts_str = f"/{it.points:g}分" if it.points > 0 else ""
            note_str = f"｜设计要点：{it.design_note}" if it.design_note else ""
            lines.append(
                f"  - 第 {it.number} 题 [{it.section_label or it.question_type}{pts_str}｜{it.difficulty_tag}] 考点：{it.knowledge_point}{note_str}"
            )
    if bp.notes.strip():
        lines.append(f"蓝图说明：{bp.notes.strip()}")
    return "\n".join(lines)
