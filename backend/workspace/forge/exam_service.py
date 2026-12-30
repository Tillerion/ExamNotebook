"""Formal Exam Paper generation & multi-turn refinement service (AI-only, strictly grounded)."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
import sqlite3
from typing import Any
import uuid

from ..common import WorkspaceError
from ..db import WorkspaceStore, utc_now
from .blueprint_service import (
    PropositionBlueprint,
    generate_exam_blueprint,
    render_blueprint_prompt_block,
)
from .exam_blocks import _ANSWER, _EXPLANATION, _OPTION, _QUESTION, ExamBlock, choice_key, numbered_exam_blocks, split_exam_answer
from .grounding import (
    ConfirmedSources,
    CONDENSED_TYPESETTING_RULES,
    CREATIVITY_LEVEL_DESCRIPTIONS,
    DIFFICULTY_DESCRIPTIONS,
    EXAM_CRAFT_RUBRIC,
    CourseEvidenceBundle,
    collect_course_evidence,
    resolve_target_grounding_budget,
)
from . import llm_bridge
from .selection import collect_selection, finish_selection, selected_generation, selection_coverage
from .quiz_budget import quiz_request
from .outline_router import OutlineRun
from .llm_bridge import (
    call_forge_llm_with_runtime,
    resolve_critic_provider_runtime,
    resolve_forge_provider_runtime,
)
from .models import (
    ExamAnswerMode,
    ExamPaperCreateRequest,
    ExamPaperRefineRequest,
    ExamSectionSpec,
    ExamSmartWhitespace,
    ExamStyle,
    ForgeAssetResponse,
)
from .typst_compiler import (
    PdfExportMode,
    PdfFallbackStage,
    compile_exam_paper_pdf_with_meta,
    strip_inline_citation_noise,
)
from .verifier_service import VerificationOutcome, split_exam_body_and_answers, verify_and_repair_exam_paper

QUESTION_TYPE_LABELS: dict[str, str] = {
    "single_choice": "单项选择题",
    "multiple_choice": "多项选择题",
    "fill_blank": "填空题",
    "calculation": "计算题",
    "short_answer": "简答题",
    "custom": "综合拓展题",
}

DEFAULT_EXAM_SECTIONS: list[ExamSectionSpec] = [
    ExamSectionSpec(type="single_choice", label="单项选择题", count=5, points_each=4),
    ExamSectionSpec(type="multiple_choice", label="多项选择题", count=3, points_each=6),
    ExamSectionSpec(type="fill_blank", label="填空题", count=4, points_each=4),
    ExamSectionSpec(type="calculation", label="计算与分析题", count=2, points_each=13),
    ExamSectionSpec(type="short_answer", label="简答题", count=2, points_each=10),
]


def _section_label(spec: ExamSectionSpec) -> str:
    custom = spec.label.strip()
    if custom:
        return custom
    return QUESTION_TYPE_LABELS.get(spec.type, "综合题")


def _format_points(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{val:.1f}"


def _resolve_sections(req: ExamPaperCreateRequest) -> list[ExamSectionSpec]:
    if req.structure_mode == "custom" and req.sections:
        return req.sections
    if req.sections:
        return req.sections
    return list(DEFAULT_EXAM_SECTIONS)


def _compute_total_score(sections: list[ExamSectionSpec]) -> float:
    return round(sum(s.count * s.points_each for s in sections), 1)


_ANSWER_SECTION_HEAD_RE = re.compile(
    r"^\s*#{1,3}\s*(?:参考答案|标准答案|答案与解析|评分标准)", re.IGNORECASE
)
_SECTION_HEAD_RE = re.compile(
    r"^\s*##\s*(?:第?[一二三四五六七八九十\d]+[、.\s]+)?(.+?)\s*$"
)
_NUMBERED_Q_LINE_RE = re.compile(r"^\s*\d+[.、．]\s*\S")


def _infer_section_type(label: str) -> str:
    if "多选" in label or "多项选择" in label or "不定项" in label:
        return "multiple_choice"
    if "单选" in label or "选择" in label:
        return "single_choice"
    if "填空" in label:
        return "fill_blank"
    if "计算" in label or "证明" in label or "推导" in label:
        return "calculation"
    if "简答" in label or "名词解释" in label or "概念辨析" in label:
        return "short_answer"
    return "custom"


def _parse_generated_exam_sections(markdown: str) -> list[ExamSectionSpec]:
    """Extract actual generated exam sections (label, count, points_each) from Markdown so
    persisted asset `config.sections` & `total_score` match the real syllabus-driven paper.

    Uses a CommonMark-compliant single-pass fenced-code-block tracker (` ``` ` / `~~~` of any
    length >= 3) so headings, answer-key markers, or numbered lines inside code/output fences
    NEVER fabricate phantom sections, truncate subsequent sections, or inflate question counts.
    """
    if not markdown or not markdown.strip():
        return []

    raw_sections: list[tuple[str, list[str]]] = []
    cur_head: str | None = None
    cur_non_fence_lines: list[str] = []
    open_char: str | None = None
    open_len = 0

    for ln in markdown.splitlines():
        if open_char is None:
            m_open = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$", ln)
            if m_open:
                marker = m_open.group(1)
                info = m_open.group(2)
                if not (marker[0] == "`" and "`" in info):
                    open_char = marker[0]
                    open_len = len(marker)
                    continue
        else:
            if re.match(rf"^[ \t]{{0,3}}{re.escape(open_char)}{{{open_len},}}[ \t]*$", ln):
                open_char = None
                open_len = 0
            continue

        # Outside all fenced code blocks: stop at trailing answer-key section
        if _ANSWER_SECTION_HEAD_RE.match(ln):
            break

        m = _SECTION_HEAD_RE.match(ln)
        if m:
            head_txt = m.group(1).strip()
            if "注意事项" in head_txt or "答题说明" in head_txt:
                continue
            if cur_head is not None:
                raw_sections.append((cur_head, cur_non_fence_lines))
            cur_head = head_txt
            cur_non_fence_lines = []
        elif cur_head is not None:
            cur_non_fence_lines.append(ln)

    if cur_head is not None:
        raw_sections.append((cur_head, cur_non_fence_lines))

    parsed: list[ExamSectionSpec] = []
    for head_txt, sec_lines in raw_sections:
        # Clean label before parenthetical score/count note
        label = re.split(r"[（(]", head_txt, maxsplit=1)[0].strip()[:60]
        if not label:
            continue

        non_fence_q_lines = [ln for ln in sec_lines if _NUMBERED_Q_LINE_RE.match(ln)]
        q_count = len(non_fence_q_lines)
        head_cnt_m = re.search(r"(?:共\s*)?(\d+)\s*(?:小?题|道)", head_txt)
        each_m = re.search(r"每(?:小?题|道)\s*(\d+(?:\.\d+)?)\s*分", head_txt)
        total_m = re.search(r"(?:共|计|合计|满分)\s*(\d+(?:\.\d+)?)\s*分", head_txt)
        single_score_m = re.search(r"[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[）)]", head_txt)

        # When the heading explicitly declares a question count (e.g. "共 1 小题，共 20 分")
        # and body scanning found extra sub-numbered items inside stems, trust the heading count.
        if head_cnt_m:
            head_cnt = int(head_cnt_m.group(1))
            if q_count <= 0 or (head_cnt > 0 and q_count > head_cnt):
                q_count = head_cnt
        if q_count <= 0:
            continue
        q_count = max(1, min(50, q_count))

        points_each = 4.0
        if each_m:
            points_each = float(each_m.group(1))
        elif total_m:
            points_each = round(float(total_m.group(1)) / q_count, 2)
        elif single_score_m:
            points_each = round(float(single_score_m.group(1)) / q_count, 2)
        else:
            # Sum explicit question-level `(N 分)` annotations in this section (outside code fences)
            q_scores = [
                float(sm.group(1))
                for ln in non_fence_q_lines
                for sm in [re.search(r"[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[）)]", ln)]
                if sm
            ]
            if q_scores:
                points_each = round(sum(q_scores) / q_count, 2)

        points_each = max(0.5, min(100.0, round(points_each, 2)))
        parsed.append(
            ExamSectionSpec(
                type=_infer_section_type(label),  # type: ignore[arg-type]
                label=label,
                count=q_count,
                points_each=points_each,
            )
        )
    return parsed


def _sanitize_exam_markdown(raw_md: str, fallback_title: str) -> str:
    """Ensure exam paper markdown uses pure Markdown headings (no raw HTML dropped by SafeMarkdown)."""
    text = (raw_md or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text).strip()

    def _html_heading_to_md(match: re.Match[str]) -> str:
        level = int(match.group(1))
        inner = re.sub(r"<br\s*/?>", " · ", match.group(2), flags=re.IGNORECASE)
        inner = re.sub(r"<[^>]+>", "", inner).strip()
        inner = re.sub(r"\s+", " ", inner)
        return f"\n{'#' * level} {inner}\n" if inner else ""

    text = re.sub(
        r"<h([1-4])\b[^>]*>(.*?)</h\1>",
        _html_heading_to_md,
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(r"</?(?:center|div|p|font|span)\b[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = strip_inline_citation_noise(text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    non_empty_head = [ln.strip() for ln in text.splitlines() if ln.strip()][:3]
    has_h1 = any(ln.startswith("# ") for ln in non_empty_head)
    if not has_h1 and fallback_title.strip():
        text = f"# {fallback_title.strip()}\n\n{text}"
    return text


def _check_exam_content(
    text: str,
    answer_mode: ExamAnswerMode,
    custom: list[ExamSectionSpec] | None = None,
    *,
    allow_section_restart: bool = False,
    approved_plan: PropositionBlueprint | None = None,
) -> None:
    def invalid(message: str) -> None:
        raise WorkspaceError(502, "forge_invalid_model_output", f"{message}，未保存此次生成结果。")

    def check_choice(number: int, section: str, stem: str, answer: str) -> None:
        # Only check explicit letter keys against a recognizable vertical choice list.
        if not re.search(r"选择|单选|多选|不定项", section):
            return
        labels = [choice_key(mark["label"]) for mark in _OPTION.finditer(stem)]
        answer = choice_key(answer)
        if len(labels) < 4 or not re.fullmatch(r"(?:[A-Z]|[A-F](?:[、,， /\t]*[A-F])+)[。.]?", answer):
            return
        picked = re.findall("[A-Z]", answer)
        if len(set(labels)) != len(labels) or not set(picked).issubset(labels):
            invalid(f"第 {number} 题选项重复或答案超出选项范围")
        if re.search(r"单项选择|单选", section) and len(picked) != 1:
            invalid(f"第 {number} 题单选答案应只含一个选项")

    choice_stems: dict[int, tuple[str, str]] = {}
    key_values: dict[int, str] = {}
    questions: Counter[int] = Counter()
    keys: Counter[int] = Counter()
    sections: dict[int, tuple[str, set[int]]] = {}
    for block in numbered_exam_blocks(text):
        raw = text[block.start:block.end]
        match = _QUESTION.match(raw.splitlines()[0])
        assert match is not None
        body = (match[3] + raw[match.end():]).strip()
        if block.is_key:
            keys[block.number] += 1
            key_values[block.number] = split_exam_answer(body)[0]
            if not key_values[block.number]:
                invalid(f"第 {block.number} 题参考答案为空")
            continue
        _, numbers = sections.setdefault(block.section_index, (block.section, set()))
        if block.number < 1 or block.number in numbers or (questions[block.number] and not allow_section_restart):
            invalid(f"试卷题号 {block.number} 重复或无效")
        numbers.add(block.number)
        questions[block.number] += 1
        inline = _ANSWER.search(body) or _EXPLANATION.search(body)
        stem = body[:inline.start()] if inline else body
        if not stem.strip():
            invalid(f"第 {block.number} 题缺少题干")
        if answer_mode == "teacher_annotated":
            answer = split_exam_answer(body[inline.start():])[0] if inline else ""
            if not answer:
                invalid(f"教师版第 {block.number} 题缺少题后答案")
            check_choice(block.number, block.section, stem, answer)
        elif inline:
            invalid(f"空白卷第 {block.number} 题含题后答案或解析")
        else:
            choice_stems[block.number] = (block.section, stem)
    if not questions:
        invalid("模型未返回可识别的试题")
    if answer_mode == "blank_plus_key" and questions != keys:
        invalid("参考答案与试卷题号不一致")
    if answer_mode == "blank_plus_key":
        for number, (section, stem) in choice_stems.items():
            if questions[number] == 1:
                check_choice(number, section, stem, key_values[number])
    for heading, numbers in sections.values():
        count = re.search(r"(?:共|合计)\s*(\d+)\s*(?:小?题|道)", heading)
        if count and int(count[1]) != len(numbers):
            invalid("试卷大题标注的题量与实际题数不一致")
    if approved_plan and approved_plan.items and len(approved_plan.items) != questions.total():
        invalid("试卷题数与已确认的命题蓝图不一致")
    if custom:
        if [len(nums) for _, nums in sections.values()] != [spec.count for spec in custom]:
            invalid("试卷各大题数量与自定义要求不一致")
        for (heading, _), spec in zip(sections.values(), custom):
            each = re.search(r"每(?:小?题|道)\s*(\d+(?:\.\d+)?)\s*分", heading)
            total = re.search(r"(?:共|合计|满分)\s*(\d+(?:\.\d+)?)\s*分", heading)
            if ((each and abs(float(each[1]) - spec.points_each) > .001)
                    or (total and abs(float(total[1]) - spec.count * spec.points_each) > .001)):
                invalid(f"大题“{_section_label(spec)}”的分值与确认结构不一致")
            if _section_label(spec) not in heading and (
                spec.type == "custom" or _infer_section_type(heading) != spec.type
            ):
                invalid(f"试卷题型与自定义要求“{_section_label(spec)}”不一致")


def _build_exam_system_prompt(
    exam_style: ExamStyle,
    answer_mode: ExamAnswerMode,
    difficulty: str,
    creativity_level: int = 2,
    free_generation: bool = False,
) -> str:
    style_desc = (
        "【全真模拟卷版式（高校期末/正式标准纸质卷纯黑白印刷规范）】\n"
        "- 顶部使用纯 Markdown 一级标题 `# 试卷标题`（严禁使用 `<h1>`/`<br>`/`<center>` 等原始 HTML 标签，也不要写「绝密★启用前」），紧跟一行简洁的考试科目/时长/满分元信息（如 `课程名称 · 考试时长 120 分钟 · 全卷 100 分`，按本课实际学科与总分填写），并附简洁的 3 条作答注意事项。\n"
        "- 大题严格采用用户资料或要求指定的真实题型抬头（例如 `## 一、选择题（每小题 2 分，共 20 分）`、`## 二、判断题（每小题 2 分，共 10 分）`、`## 三、核心应用/分析题（共 30 分）`、`## 四、综合设计题（共 40 分）` 等，绝不套用其他学科模板）。\n"
        "- 大题标题已写清每题统一分值时，**小题题干不再重复写 `(2 分)`，也不要在题干末尾添加 `答：____`**；分值不同的大题可在题号后标分值如 `15. (12 分)`；选择题选项直接以 `A. ...`、`B. ...`、`C. ...`、`D. ...` 分行书写（严禁加 `- ` 或 `* ` 列表圆点）。"
        if exam_style == "standard"
        else "【模拟训练卷版式（思源宋体 + 双层藏青蓝出版教辅质感）】\n"
        "- 顶部使用纯 Markdown 一级标题 `# 试卷标题`（严禁任何原始 HTML 标签），紧跟**一行**干净简练的元信息（如 `全卷 100 分 ｜ 建议时长 120 分钟 ｜ 难度：标准常规`，按实际总分填写），不要堆砌多行杂乱说明；随后严格按本课真实大题结构分区（如 `## 一、...（共 XX 分）`），不要用 `*...*` 包裹说明文字。\n"
        "- 大题标题已写清每题统一分值时，**小题题干不要重复写 `(4 分)`，也不要在题干末尾添加 `答：____`**；选择题选项直接按 `A. ...` / `B. ...` / `C. ...` / `D. ...` 分行书写（不要加 `- ` 圆点），层次清爽利落。"
    )
    answer_desc = (
        "【教师解析版】每道题干下方紧跟规范的 `答案：核心答案` 与 `解析：分步详细解析`（严禁附带 `（依据：…）` 出处文字）；计算/解答题按 `(1)` `(2)` 逐问分步换行书写，关键推导公式使用独立 `$$...$$` 居中对齐，步骤清晰。"
        if answer_mode == "teacher_annotated"
        else "【空白卷 + 文末参考答案】试卷主体严格保持空白答题区（不含任何答案剧透），全部参考答案与分步解析统一附在试卷末尾的 `---` 与 `## 参考答案与解析` 之后；每题先写 `答案：...`，再换行写 `解析：...`；解答题按 `(1)` `(2)` 分步清晰换行并标注每步得分点（如 `……（3 分）`）。"
    )
    diff_desc = DIFFICULTY_DESCRIPTIONS.get(difficulty, DIFFICULTY_DESCRIPTIONS["default"])
    creativity_desc = CREATIVITY_LEVEL_DESCRIPTIONS.get(
        int(creativity_level), CREATIVITY_LEVEL_DESCRIPTIONS[2]
    )
    grounding_rule = (
        "自由命题模式（最高优先级）：用户已显式开启不限课程资料的自由命题模式。请严格以用户指定的试卷标题与补充要求为最高命题依据，按该学科权威教材和标准考试大纲直接命制完整试卷；即使下方附带了其他学科的课程资料也仅作可选参考或忽略，严禁以「资料不匹配/非本课内容」为由拒答、解释或输出「可选方案如下」！"
        if free_generation
        else (
            "核心铁律：所有题目必须严格立足于下面提供的课程已索引资料或课程会话内容，严禁虚空编造课程外知识点！"
            if int(creativity_level) <= 3
            else "命题锚点：以本课已索引资料和会话进度为主干，按下方思维发散档位要求适度拓展迁移，同时保持学科严谨性。"
        )
    )
    svg_stroke = "#111111" if exam_style == "standard" else "#163c67"
    return (
        "你是 ExamNotebook Forge 的资深高校命题与教研专家。\n"
        f"{grounding_rule}\n\n"
        f"{CONDENSED_TYPESETTING_RULES}\n\n"
        f"{EXAM_CRAFT_RUBRIC}\n\n"
        f"【难度要求】{diff_desc}\n"
        f"【思维发散度】{creativity_desc}\n"
        f"{style_desc}\n"
        f"{answer_desc}\n"
        "使用二级标题标出大题，主问题按全卷唯一的 1.、2. 等题号依次排列，子问用 (1)、(2)。"
        "如有文末答案，每道答案另起一行，以对应的原题号和句点开头，例如 1. 答案：A。\n"
        "【独立作答自检】遮住答案与原资料，逐题试答。题干或卷内公共材料须写出解题必需的已知条件。"
        "不能依赖卷外信息或解析补齐前提。开放题允许多种合理答案，须明确任务与评分依据。条件不够时改写题目或明确要求判断信息是否充分。单选答案只能对应一个实际列出的选项。\n"
        "【答案事实与边界自检】凡涉及代码运行输出、库函数边界行为、公式推导或定量计算的题目，出题与写解析时必须按该语言/学科的真实规范严格推演输入输出与异常条件，绝不凭直觉编造与实际执行结果矛盾的结论。\n"
        "【纯文本常规字重规范】题目题干、选项、子问标号（如 `1.`、`(1) (4 分)`）与解析正文一律使用常规字重纯文本 + 标准 LaTeX，**严禁在正文或标号上使用 `**加粗**` 或 `*斜体*` 星号**（所有标题、题号、`[答案]`/`[解析]` 与选项层级均由排版引擎自动渲染）。\n"
        "【按需矢量插图规范】\n"
        f"1. 仅当题目确实需要几何图形、E-R 图、树/图结构、函数/供求曲线、统计直方图或电路/受力图时，在对应题干下方直接内嵌规范自包含的 ` ```svg ` 矢量图（纯文字、SQL/代码、关系模式表格或公式推导题无需强行画图）。\n"
        f"2. SVG 必须使用显式图形属性（例如 `fill=\"none\" stroke=\"{svg_stroke}\" stroke-width=\"1.4\"`、虚线 `stroke-dasharray=\"4,3\"`、实心点 `<circle r=\"2.2\" fill=\"{svg_stroke}\"/>`、文字清晰不重叠），**不要依赖 `<style>` 标签或 `class` 属性**；必须声明合法 `viewBox`（推荐 `viewBox=\"0 0 360 220\"`），严禁 script 或外部图片链接。\n"
        "请直接输出完整的 Markdown 试卷正文（不要包裹在多余的 ```markdown 代码围栏中）。"
    )


def _build_exam_user_prompt(
    bundle: CourseEvidenceBundle,
    req: ExamPaperCreateRequest,
    sections: list[ExamSectionSpec],
    title: str,
) -> str:
    total_score = _compute_total_score(sections)
    lines: list[str] = [
        f"课程名称：{bundle.notebook_title}",
        f"试卷标题：{title}",
        f"建议时长：{req.duration_minutes} 分钟",
    ]
    if req.structure_mode == "mimic_past_exam":
        if bundle.has_past_exam_hint:
            lines.append(
                "【最高优先级 · 严格复刻所选资料中的题型与分值分布】\n"
                "已从用户勾选的资料中提取到明确的期末/考试题型、分值分布或往年真题结构！"
                "你**必须 100% 严格按照下方资料规定的大题序号、大题名称、各题型题量、每题分值与卷面总分**命制全新原创题目"
                "（例如资料要求考判断、名词解释、简答辨析、代码/案例排错、推导计算或综合应用，就必须按这些大题与分值出题，"
                "**严禁擅自改回默认的单选/多选/填空/计算/简答模板**！）："
            )
            if bundle.past_exam_fully_in_chunks:
                lines.append("【提示：已完整收录本课原卷/考纲全文（见下方资料摘录），请严格参照其题型、分值与口吻命题，无需重复摘抄。】")
            else:
                lines.append(f"【考试题型与分值/真题依据（必须严格遵守）】\n{bundle.past_exam_excerpt}")
        else:
            lines.append(f"默认参考总分：{_format_points(total_score)} 分（若下方课程资料或用户说明另有总分与题型规定，必须以资料为准！）")
            lines.append(
                "【试卷结构】请先检查下方课程资料与用户补充说明是否包含题型、题量或分值分布要求——"
                "若有则**严格按资料中的题型与分值命制**；仅当资料完全未提及试卷结构时，再参考以下默认结构："
            )
            for idx, sec in enumerate(sections, 1):
                lines.append(
                    f"  {idx}. {_section_label(sec)}：{sec.count} 题，每题 {_format_points(sec.points_each)} 分，共 {_format_points(sec.count * sec.points_each)} 分"
                )
    else:
        lines.append(f"计划总分：{_format_points(total_score)} 分")
        lines.append("【试卷结构】按以下题型、分值和全卷连续题号命题。换大题不得从 1 重新编号，答案沿用对应主问题号。")
        first = 1
        for idx, sec in enumerate(sections, 1):
            last = first + sec.count - 1
            numbers = str(first) if first == last else f"{first}–{last}"
            lines.append(
                f"  第 {idx} 大题 {_section_label(sec)}（{sec.type}）：主问题号 {numbers}，"
                f"{sec.count} 题，每题 {_format_points(sec.points_each)} 分，共 {_format_points(sec.count * sec.points_each)} 分"
            )
            first = last + 1

    if bundle.scope_mode == "strict_scope":
        lines.append("【严格限域】只可使用命题范围内的正文作为考查依据。原卷与解析仅供题型、分值和表述参考，禁止引用其范围外知识点。")
    if req.extra_prompt.strip():
        lines.append(f"\n【用户补充说明（请优先满足）】\n{req.extra_prompt.strip()}")

    lines.append("\n" + bundle.render_prompt_context(max_chars=bundle.budget_chars or 10000))
    return "\n".join(lines)


def _row_to_asset(row: sqlite3.Row) -> ForgeAssetResponse:
    return ForgeAssetResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        kind=row["kind"],
        title=str(row["title"]),
        difficulty=row["difficulty"],
        generation_mode=row["generation_mode"],
        config=json.loads(row["config_json"] or "{}"),
        content_markdown=str(row["content_markdown"] or ""),
        meta=json.loads(row["meta_json"] or "{}"),
        source_ids=json.loads(row["source_ids_json"] or "[]"),
        conversation_ids=json.loads(row["conversation_ids_json"] or "[]"),
        parent_asset_id=row["parent_asset_id"],
        revision=int(row["revision"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _extract_stem_summaries(markdown: str, *, limit: int = 18) -> list[str]:
    """Extract short question stem lines from a generated exam paper for cross-paper deduplication."""
    stems: list[str] = []
    for raw in (markdown or "").splitlines():
        st = raw.strip()
        if re.match(r"^(?:\*\*)?\d+\s*[.、．]\s*", st):
            clean = re.sub(r"\s+", " ", st)[:72]
            stems.append(clean)
            if len(stems) >= limit:
                break
    return stems


def _confirmed_sections(req, blueprint, sections):
    if req.structure_mode == "custom":
        return sections
    if not req.blueprint or not blueprint or not blueprint.sections:
        return []
    # An approved plan may split generation only within the same limits as
    # manually selected sections. Never fan out unreviewed model output.
    if len(blueprint.sections) > 30 or any(s.count > 50 for s in blueprint.sections):
        raise WorkspaceError(422, "invalid_input", "命题蓝图题量超限。")
    if any(not s.points_each for s in blueprint.sections):
        return []
    try:
        return [ExamSectionSpec(type=s.question_type, label=s.label, count=s.count, points_each=s.points_each)
                for s in blueprint.sections]
    except ValueError:
        raise WorkspaceError(422, "invalid_input", "请检查蓝图中的题型、名称与分值。") from None


async def _generate_sections(target, budget, system, prompt, title, answer_mode, confirmed, stage):
    # Without a fixed structure, preserve the original single request that
    # infers sections from the reference paper.
    parts, keys = [], []
    first = 1
    for index, spec in enumerate(confirmed or [None], 1):
        section_prompt = prompt
        expected = 14000
        if spec:
            last = first + spec.count - 1
            expected = min(32000, 900 + spec.count * 430 + round(spec.count * spec.points_each * 30))
            if len(confirmed) > 1:
                stage("generating", f"命制第 {index}/{len(confirmed)} 大题 · {_section_label(spec)}",
                      42 + int(28 * (index - 1) / len(confirmed)), target.display_label)
                section_prompt += (
                    f"\n\n【分节输出】本次只生成第 {index} 大题：{_section_label(spec)}，"
                    f"题号 {first} 至 {last}，每题 {spec.points_each:g} 分。只输出本节二级标题、题目和对应答案，"
                    "按全卷题号连续编号，不重复总标题或其他大题。"
                )
        with quiz_request(budget):
            plan = llm_bridge.plan_forge_execution(
                target, task_profile="long_document", system_instructions=system,
                user_prompt=section_prompt, estimated_content_tokens=expected, timeout_seconds=1200.0,
            )
            with llm_bridge.bind_forge_execution_plan(plan):
                result = await call_forge_llm_with_runtime(
                    target, system_instructions=system, user_prompt=section_prompt,
                    timeout_seconds=plan.timeout_seconds, generation_params=plan.to_generation_params(),
                )
        if result.truncated:
            raise WorkspaceError(502, "forge_invalid_model_output", "试卷内容被截断，未保存此次生成结果。")
        part = _sanitize_exam_markdown(result.text, title)
        if len(confirmed) <= 1:
            return part, result
        _check_exam_content(part, answer_mode, [spec])
        if [q.number for q in numbered_exam_blocks(part) if not q.is_key] != list(range(first, last + 1)):
            raise WorkspaceError(502, "forge_invalid_model_output", "大题未按全卷题号连续编号。")
        body, key = split_exam_body_and_answers(part)
        parts.append(re.sub(r"^# [^\n]*\n", "", body).strip())
        if key:
            keys.append(key.partition("\n")[2].strip())
        first = last + 1
    if keys:
        parts.append("## 参考答案\n\n" + "\n\n".join(keys))
    return _sanitize_exam_markdown("\n\n".join(parts), title), result


class ExamBlueprint(PropositionBlueprint):
    exam_snapshot: str


def _collect_exam(conn, notebook_id, req, confirmed_sources=None):
    return collect_selection(
        conn, notebook_id, req, resolve_forge_provider_runtime, collect_course_evidence,
        confirmed_sources=confirmed_sources,
        follow_source=req.structure_mode == "mimic_past_exam" and req.creativity_level == 1,
        hint=" ".join(p for p in (req.title.strip(), req.extra_prompt.strip()) if p),
    )


def _exam_critic(conn, target, req):
    if req.quality_mode != "deep":
        return None
    return resolve_critic_provider_runtime(
        conn, primary_target=target, critic_provider_kind=req.critic_provider_kind,
        critic_provider_id=req.critic_provider_id, critic_recipient_revision=req.selected_critic_revision,
        critic_model=req.critic_model, critic_reasoning_effort=req.critic_reasoning_effort,
    )


async def preview_exam_blueprint(store, notebook_id, req) -> ExamBlueprint:
    if req.outline_confirmation:
        raise WorkspaceError(409, "quiz_confirmation_changed", "请先生成蓝图，再确认选材。")
    local = req.model_copy(update={"grounding_strategy": "local_scope", "outline_selector": None})
    with store.transaction(write=False) as conn:
        target, budget, bundle, _ = _collect_exam(conn, notebook_id, local)
        guard = OutlineRun(store, notebook_id, local, None)
        critic = _exam_critic(conn, target, local)
        if req.outline_selector:
            guard.bind_selector(conn, req.outline_selector, critic)
        guard.freeze(conn, target, critic)
        stamp = guard.exam_stamp()
    style_label = "全真模拟卷" if req.exam_style == "standard" else "模拟训练卷"
    title = req.title.strip() or f"{bundle.notebook_title} · {style_label}"
    with guard.bind(), quiz_request(budget):
        draft = await generate_exam_blueprint(bundle, local, _resolve_sections(req), title, target)
    with store.transaction(write=False) as conn:
        guard.check(conn)
    return ExamBlueprint(**draft.model_dump(), exam_snapshot=stamp)


@selected_generation
async def create_exam_paper(store, notebook_id, req, **kwargs):
    return await _create_exam_paper(store, notebook_id, req, **kwargs)


async def _create_exam_paper(
    store: WorkspaceStore,
    notebook_id: str,
    req: ExamPaperCreateRequest,
    *,
    routing: OutlineRun | None = None,
    shared=None,
    on_stage: Any = None,
    confirmed_sources: ConfirmedSources | None = None,
    avoid_stems: list[str] | None = None,
    batch_index: int = 1,
    batch_total: int = 1,
    batch_provenance: tuple[str, str] | None = None,
) -> ForgeAssetResponse:
    if batch_provenance is not None:
        with store.transaction(write=False) as conn:
            existing = conn.execute(
                """
                SELECT * FROM forge_assets
                WHERE notebook_id = ? AND kind = 'exam_paper'
                  AND json_extract(meta_json, '$.batch_id') = ?
                  AND json_extract(meta_json, '$.batch_item_id') = ?
                ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (notebook_id, batch_provenance[0], batch_provenance[1]),
            ).fetchone()
            if existing is not None:
                return _row_to_asset(existing)
    batch_prefix = f"第 {batch_index}/{batch_total} 套 · " if batch_total > 1 else ""

    def _stage(stage: str, label: str, pct: int, model_label: str | None = "") -> None:
        if on_stage:
            on_stage(stage, f"{batch_prefix}{label}", pct, model_label or "")

    _stage("collecting", "正在收集课程已索引资料…", 14, "")
    with store.transaction(write=False) as conn:
        if shared:
            runtime_target, budget, bundle, critic_target = shared[0]
            if routing:
                routing.check(conn)
        else:
            runtime_target, budget, bundle, inputs = _collect_exam(conn, notebook_id, req, confirmed_sources)
            critic_target = _exam_critic(conn, runtime_target, req)
            if routing:
                routing.prepare(conn, runtime_target, critic_target)
        from ..skills import resolve_skills_prompt

        exam_skills = resolve_skills_prompt(conn, notebook_id, scope="exam")
        weakness_prompt = ""
        if req.focus_weak_points:
            from ..learning_profile import build_forge_weakness_focus_prompt

            weakness_prompt = build_forge_weakness_focus_prompt(conn, notebook_id)

    if not shared:
        bundle = await finish_selection(store, notebook_id, routing, bundle, inputs, collect_course_evidence)
        if shared is not None:
            shared.append((runtime_target, budget, bundle, critic_target))
    sections = _resolve_sections(req)
    total_score = _compute_total_score(sections)
    style_label = "全真模拟卷" if req.exam_style == "standard" else "模拟训练卷"
    base_title = req.title.strip() or f"{bundle.notebook_title} · {style_label}"
    title = f"{base_title}（第 {batch_index} 套）" if batch_total > 1 else base_title

    blueprint: PropositionBlueprint | None = None
    if req.quality_mode != "fast":
        if req.blueprint:
            try:
                blueprint = PropositionBlueprint.model_validate(req.blueprint)
            except Exception:
                blueprint = None
        if blueprint is None:
            with quiz_request(budget):
                blueprint = await generate_exam_blueprint(
                    bundle, req, sections, title, runtime_target, on_stage=_stage
                )

    sys_prompt = _build_exam_system_prompt(
        req.exam_style,
        req.answer_mode,
        bundle.effective_difficulty,
        creativity_level=req.creativity_level,
        free_generation=req.allow_free_generation,
    )
    if exam_skills.prompt_block:
        sys_prompt = f"{sys_prompt}\n\n{exam_skills.prompt_block}"
    if weakness_prompt:
        sys_prompt = f"{sys_prompt}\n\n{weakness_prompt}"
    user_prompt = _build_exam_user_prompt(bundle, req, sections, title)
    if blueprint is not None:
        user_prompt = f"{render_blueprint_prompt_block(blueprint)}\n\n{user_prompt}"
    if avoid_stems:
        dedup_block = "\n".join(f"- {s}" for s in avoid_stems[:45])
        user_prompt += (
            f"\n\n【跨套平行卷防重题要求（当前为第 {batch_index}/{batch_total} 套）】\n"
            "以下为前几套已命制的题干摘要，本套必须更换考查切入点、案例与数值，严禁与前几套重题：\n"
            f"{dedup_block}"
        )

    _stage("generating", f"正在由 {runtime_target.display_label} 命制试卷…", 42, runtime_target.display_label)

    confirmed = _confirmed_sections(req, blueprint, sections)
    final_markdown, llm_res = await _generate_sections(
        runtime_target, budget, sys_prompt, user_prompt, title, req.answer_mode, confirmed, _stage,
    )
    verification_outcome: VerificationOutcome | None = None
    if req.quality_mode != "fast":
        with quiz_request(budget):
            verified_md, verification_outcome = await verify_and_repair_exam_paper(
                final_markdown,
                quality_mode=req.quality_mode,
                answer_mode=req.answer_mode,
                blueprint=blueprint,
                gen_target=runtime_target,
                critic_target=critic_target,
                on_stage=_stage,
            )
        final_markdown = _sanitize_exam_markdown(verified_md, title)
        if verification_outcome is not None:
            verification_outcome.require_no_conflicts()

    _check_exam_content(
        final_markdown, req.answer_mode, confirmed or None,
        approved_plan=blueprint if req.blueprint else None,
    )
    _stage("saving", "正在保存试卷…", 92, f"{llm_res.provider_name} · {llm_res.model}")

    # Sync persisted sections & total_score with the ACTUAL generated exam Markdown when syllabus/past-exam
    # drove a custom structure so metadata, reopen, export, and refine stay 100% consistent.
    parsed_sections = _parse_generated_exam_sections(final_markdown)
    if parsed_sections and req.structure_mode == "mimic_past_exam":
        sections = parsed_sections
        total_score = _compute_total_score(sections)

    asset_id = str(uuid.uuid4())
    now = utc_now()
    config_payload: dict[str, Any] = {
        "exam_style": req.exam_style,
        "answer_mode": req.answer_mode,
        "smart_whitespace": req.smart_whitespace,
        "structure_mode": req.structure_mode,
        "creativity_level": req.creativity_level,
        "quality_mode": req.quality_mode,
        "paper_count": batch_total,
        "evidence_coverage": selection_coverage(bundle, routing, budget),
        "batch_index": batch_index,
        "sections": [s.model_dump() for s in sections],
        "duration_minutes": req.duration_minutes,
        "total_score": total_score,
        "extra_prompt": req.extra_prompt,
        "allow_free_generation": req.allow_free_generation,
        "provider_kind": req.provider_kind,
        "provider_id": req.provider_id,
        "model": llm_res.model,
        "reasoning_effort": req.reasoning_effort,
    }
    meta_payload: dict[str, Any] = {
        "provider": llm_res.provider_name,
        "model": llm_res.model,
        "reasoning_effort": req.reasoning_effort,
        "creativity_level": req.creativity_level,
        "quality_mode": req.quality_mode,
        "source_filenames": bundle.source_filenames,
        "has_past_exam_hint": bundle.has_past_exam_hint,
        "total_score": total_score,
        "refine_history": [],
    }
    if verification_outcome is not None:
        meta_payload["verification_summary"] = verification_outcome.to_summary_dict()
    if blueprint is not None:
        meta_payload["blueprint_items_count"] = len(blueprint.items)
    if batch_provenance is not None:
        meta_payload["batch_id"] = batch_provenance[0]
        meta_payload["batch_item_id"] = batch_provenance[1]

    with store.transaction(write=True) as conn:
        if routing:
            routing.check(conn)
        llm_bridge.require_commit_login(llm_res)
        if batch_provenance is not None:
            existing_row = conn.execute(
                """
                SELECT * FROM forge_assets
                WHERE notebook_id = ? AND kind = 'exam_paper'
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
            ) VALUES (?, ?, 'exam_paper', ?, ?, 'llm', ?, ?, ?, ?, ?, NULL, 1, ?, ?)
            """,
            (
                asset_id,
                notebook_id,
                title,
                bundle.effective_difficulty,
                json.dumps(config_payload, ensure_ascii=False),
                final_markdown,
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


@selected_generation
async def create_exam_papers_batch(
    store: WorkspaceStore,
    notebook_id: str,
    req: ExamPaperCreateRequest,
    *,
    on_stage: Any = None,
    routing: OutlineRun | None = None,
    saved_ids: tuple[str, ...] = (),
    on_paper_saved: Callable[[str], None] | None = None,
) -> list[ForgeAssetResponse]:
    """Generate 1..10 parallel exam papers sequentially with cross-paper deduplication and per-paper persistence."""
    total = max(1, min(10, int(req.paper_count or 1)))
    created: list[ForgeAssetResponse] = []
    avoid_stems: list[str] = []
    if saved_ids:
        with store.transaction(write=False) as conn:
            for asset_id in saved_ids:
                prior = get_exam_paper_asset(conn, notebook_id, asset_id)
                created.append(prior)
                avoid_stems.extend(_extract_stem_summaries(prior.content_markdown))
    shared = []
    for idx in range(len(created) + 1, total + 1):
        asset = await _create_exam_paper(
            store,
            notebook_id,
            req,
            on_stage=on_stage,
            routing=routing, shared=shared,
            avoid_stems=avoid_stems if avoid_stems else None,
            batch_index=idx,
            batch_total=total,
        )
        created.append(asset)
        if on_paper_saved:
            on_paper_saved(asset.id)
        avoid_stems.extend(_extract_stem_summaries(asset.content_markdown))
    return created


async def refine_exam_paper(
    store: WorkspaceStore,
    notebook_id: str,
    asset_id: str,
    req: ExamPaperRefineRequest,
    *,
    on_stage: Any = None,
) -> ForgeAssetResponse:
    if on_stage:
        on_stage("collecting", "正在读取原卷和课程资料…", 15)
    with store.transaction(write=False) as conn:
        row = conn.execute(
            "SELECT * FROM forge_assets WHERE id = ? AND notebook_id = ? AND kind = 'exam_paper'",
            (asset_id, notebook_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的模拟试卷。")
        current = _row_to_asset(row)
        if req.base_revision is not None and current.revision != req.base_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "试卷已有更新，请打开最新版再提交。")
        next_style: ExamStyle = req.exam_style or current.config.get("exam_style", "training")
        next_answer: ExamAnswerMode = (
            req.answer_mode or current.config.get("answer_mode", "blank_plus_key")
        )
        next_diff = req.difficulty or current.difficulty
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
        refine_budget = resolve_target_grounding_budget(runtime_target, 36, 8000)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=current.source_ids,
            conversation_ids=current.conversation_ids,
            requested_difficulty=next_diff,
            allow_empty_evidence=current.config.get("allow_free_generation") is True,
            budget=refine_budget,
        )
        if target_err is not None:
            raise target_err
        assert runtime_target is not None

    sys_prompt = _build_exam_system_prompt(
        next_style, next_answer, bundle.effective_difficulty,
        creativity_level=current.config.get("creativity_level") or 2,
        free_generation=current.config.get("allow_free_generation") is True,
    )
    old_blocks = numbered_exam_blocks(current.content_markdown)
    answer_mode_changed = next_answer != current.config.get("answer_mode", "blank_plus_key")
    scoped = _single_refine_target(req.instruction, old_blocks) if not answer_mode_changed else []
    original_content = current.content_markdown
    if scoped:
        original_content = "\n\n".join(
            ("## 参考答案与解析\n\n" if block.is_key else "") +
            current.content_markdown[block.start:block.end].strip()
            for block in scoped
        )
        sys_prompt += "\n本次只修订指定题。输出该题及其对应答案解析，保留原题号和答案位置，禁止输出其他题。"
    else:
        sys_prompt += "\n未明确要求改动的题和答案须完整保留。不得省略后半卷或以摘要代替答案。"
    user_prompt = (
        f"请根据用户的微调指令修改下方已有内容。\n\n"
        f"【用户微调指令】\n{req.instruction.strip()}\n\n"
        f"【当前试卷内容（第 {current.revision} 版）】\n{original_content}\n\n"
        f"{bundle.render_prompt_context(max_chars=refine_budget.max_chars)}"
    )

    if on_stage:
        on_stage("generating", "正在等待模型修订试卷…", 48, runtime_target.display_label)
    exam_refine_plan = llm_bridge.plan_forge_execution(
        runtime_target,
        task_profile="medium_content" if scoped else "long_document",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=5000 if scoped else 14000,
        timeout_seconds=600.0 if scoped else 1200.0,
    )
    with llm_bridge.bind_forge_execution_plan(exam_refine_plan):
        llm_res = await call_forge_llm_with_runtime(
            runtime_target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            timeout_seconds=exam_refine_plan.timeout_seconds,
            generation_params=exam_refine_plan.to_generation_params(),
        )
    if on_stage:
        on_stage("saving", "正在校验题目和答案并保存新版…", 88)
    if llm_res.truncated:
        raise WorkspaceError(502, "forge_invalid_model_output", "试卷微调内容被截断，原卷已保留。")
    revised = _sanitize_exam_markdown(llm_res.text, current.title)
    revised = _validate_exam_refinement(current.content_markdown, revised, old_blocks, scoped, next_answer)
    previous_numbers = [block.number for block in old_blocks if not block.is_key]
    _check_exam_content(revised, next_answer, allow_section_restart=len(set(previous_numbers)) != len(previous_numbers))

    now = utc_now()
    next_rev = current.revision + 1
    next_config = {
        **current.config,
        "exam_style": next_style,
        "answer_mode": next_answer,
        "model": llm_res.model,
    }
    history = list(current.meta.get("refine_history") or [])
    history.append({"revision": next_rev, "instruction": req.instruction.strip(), "at": now})
    next_meta = {
        **current.meta,
        "provider": llm_res.provider_name,
        "model": llm_res.model,
        "refine_history": history[-20:],
    }
    # Refinement checks structure, not the previous revision’s reasoning.
    next_meta.pop("verification_summary", None)

    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        conn.execute(
            """
            UPDATE forge_assets
            SET difficulty = ?, generation_mode = 'llm', config_json = ?,
                content_markdown = ?, meta_json = ?, revision = ?, updated_at = ?
            WHERE id = ? AND notebook_id = ? AND revision = ?
            """,
            (
                bundle.effective_difficulty,
                json.dumps(next_config, ensure_ascii=False),
                revised,
                json.dumps(next_meta, ensure_ascii=False),
                next_rev,
                now,
                asset_id,
                notebook_id,
                current.revision,
            ),
        )
        if not conn.execute("SELECT changes()").fetchone()[0]:
            if not conn.execute(
                "SELECT 1 FROM forge_assets WHERE id = ? AND notebook_id = ?",
                (asset_id, notebook_id),
            ).fetchone():
                raise WorkspaceError(404, "forge_target_deleted", "目标试卷已被删除，微调已中止。")
            raise WorkspaceError(409, "forge_revision_conflict", "试卷在微调期间已有更新，已保留当前版本。")
        updated = conn.execute("SELECT * FROM forge_assets WHERE id = ?", (asset_id,)).fetchone()
    assert updated is not None
    return _row_to_asset(updated)


def _single_refine_target(instruction: str, blocks: list[ExamBlock]) -> list[ExamBlock]:
    numbers = re.findall(r"第\s*(\d+)\s*(?:道\s*)?题|题号\s*(\d+)", instruction)
    if len(numbers) != 1 or re.search(r"全卷|整体|全部|其余|整份|统一|所有|删除|移除|新增|加题|换序|重排", instruction):
        return []
    number = int(numbers[0][0] or numbers[0][1])
    candidates = [block for block in blocks if block.number == number]
    if sum(not b.is_key for b in candidates) != 1 or sum(b.is_key for b in candidates) > 1:
        return []
    return candidates


def _validate_exam_refinement(
    original: str, revised: str, old_blocks: list[ExamBlock], scoped: list[ExamBlock], answer_mode: ExamAnswerMode,
) -> str:
    new_blocks = numbered_exam_blocks(revised)
    if scoped:
        lookup = {(b.number, b.is_key): b for b in new_blocks}
        if len(new_blocks) == len(scoped) and all((b.number, b.is_key) in lookup for b in scoped):
            result = original
            for old in reversed(scoped):
                new = lookup[(old.number, old.is_key)]
                patch = revised[new.start:new.end].rstrip()
                trailing = original[old.start:old.end]
                result = result[:old.start] + patch + trailing[len(trailing.rstrip()):] + result[old.end:]
            revised = result
            new_blocks = numbered_exam_blocks(revised)
        else:
            raise WorkspaceError(502, "forge_invalid_model_output", "模型未完整返回指定试题和答案，原卷已保留。")

    def inventory(blocks: list[ExamBlock], key: bool) -> Counter[int]:
        return Counter(b.number for b in blocks if b.is_key == key)

    old_questions = inventory(old_blocks, False)
    new_questions = inventory(new_blocks, False)
    if not new_questions or old_questions - new_questions:
        raise WorkspaceError(502, "forge_invalid_model_output", "微调结果缺少原卷题目，原卷已保留。")
    old_keys = inventory(old_blocks, True)
    if answer_mode == "blank_plus_key" and old_keys - inventory(new_blocks, True):
        raise WorkspaceError(502, "forge_invalid_model_output", "微调结果缺少参考答案，原卷已保留。")
    if answer_mode == "teacher_annotated" and old_keys:
        inline_keys = Counter(
            b.number for b in new_blocks if not b.is_key and re.search(
                r"(?m)^[ \t>]*(?:(?:\*\*)?(?:答案|参考答案)(?:\*\*)?[ \t]*[：:]|【(?:答案|参考答案|教师解析)】)",
                revised[b.start:b.end],
            )
        )
        if old_keys - inline_keys:
            raise WorkspaceError(502, "forge_invalid_model_output", "教师版微调结果缺少题后答案，原卷已保留。")
    return revised


def list_forge_assets(
    conn: sqlite3.Connection,
    notebook_id: str,
    kind: str | None = None,
    asset_id: str | None = None,
) -> list[ForgeAssetResponse]:
    if kind and asset_id is not None:
        rows = conn.execute(
            "SELECT * FROM forge_assets WHERE notebook_id = ? AND kind = ? AND id = ?",
            (notebook_id, kind, asset_id),
        ).fetchall()
    elif kind:
        rows = conn.execute(
            """
            SELECT * FROM forge_assets
            WHERE notebook_id = ? AND kind = ?
            ORDER BY updated_at DESC, id ASC
            """,
            (notebook_id, kind),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM forge_assets
            WHERE notebook_id = ?
            ORDER BY updated_at DESC, id ASC
            """,
            (notebook_id,),
        ).fetchall()
    return [_row_to_asset(r) for r in rows]


def get_forge_asset(
    conn: sqlite3.Connection,
    notebook_id: str,
    asset_id: str,
) -> ForgeAssetResponse:
    row = conn.execute(
        "SELECT * FROM forge_assets WHERE id = ? AND notebook_id = ?",
        (asset_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的 Forge 内容。")
    return _row_to_asset(row)


def delete_forge_asset(
    conn: sqlite3.Connection,
    notebook_id: str,
    asset_id: str,
) -> None:
    cur = conn.execute(
        "DELETE FROM forge_assets WHERE id = ? AND notebook_id = ?",
        (asset_id, notebook_id),
    )
    if cur.rowcount == 0:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的 Forge 内容。")


def get_exam_paper_asset(
    conn: sqlite3.Connection,
    notebook_id: str,
    asset_id: str,
) -> ForgeAssetResponse:
    row = conn.execute(
        "SELECT * FROM forge_assets WHERE id = ? AND notebook_id = ? AND kind = 'exam_paper'",
        (asset_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的模拟试卷。")
    return _row_to_asset(row)


def compile_exam_paper_asset_pdf(
    asset: ForgeAssetResponse,
    *,
    mode: PdfExportMode = "auto",
    smart_whitespace: ExamSmartWhitespace | None = None,
) -> tuple[bytes, str, PdfFallbackStage]:
    """Compile a loaded exam paper asset outside any SQLite transaction with LRU caching."""
    exam_style = str(asset.config.get("exam_style") or "training")
    answer_mode = str(asset.config.get("answer_mode") or "blank_plus_key")
    saved_whitespace = asset.config.get("smart_whitespace")
    if smart_whitespace is None:
        smart_whitespace = saved_whitespace if saved_whitespace in ("off", "standard", "roomy") else "standard"
    pdf_bytes, fallback_stage = compile_exam_paper_pdf_with_meta(
        asset.title,
        asset.content_markdown,
        exam_style=exam_style,
        answer_mode=answer_mode,
        mode=mode,
        smart_whitespace=smart_whitespace,
        cache_key=(asset.id, asset.revision, asset.updated_at, asset.title, mode, smart_whitespace),
    )
    suffix = "_空白卷" if mode == "student" else ("_解析版" if mode == "teacher" else "")
    safe_base = re.sub(r'[\\/:*?"<>|\r\n]+', "_", asset.title).strip() or "模拟试卷"
    return pdf_bytes, f"{safe_base}{suffix}.pdf", fallback_stage


def render_exam_paper_pdf(
    conn: sqlite3.Connection,
    notebook_id: str,
    asset_id: str,
    *,
    mode: PdfExportMode = "auto",
) -> tuple[bytes, str]:
    """Compile a saved exam paper into a publication-grade A4 PDF via Typst."""
    asset = get_exam_paper_asset(conn, notebook_id, asset_id)
    pdf_bytes, filename, _ = compile_exam_paper_asset_pdf(asset, mode=mode)
    return pdf_bytes, filename
