"""Anti-hallucination evidence grounding and prompt rules for Forge modules."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from heapq import nlargest
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
from typing import Any

from ..common import WorkspaceError
from ..knowledge.contracts import INDEX_VERSION
from ..preferences import ForgeDifficulty, resolve_effective_learning_profile
from ..sources import OBSIDIAN_SOURCE_VISIBLE_SQL
from .execution_plan import profile_output_ceiling, resolve_model_capability
from .local_scope import route_scope
from .quiz_budget import EstimatedCounter, VerifiedCounter, fit_chunks, with_quiz_budget

_LOGGER = logging.getLogger(__name__)

DIFFICULTY_DESCRIPTIONS: dict[ForgeDifficulty, str] = {
    "default": "默认难度（严格贴合所选来源资料与往年真题本身的平均难度与题型风格）",
    "L1": "L1 · 基础巩固（侧重核心概念定义、直接套用公式与基础辨析，降低计算复杂度）",
    "L2": "L2 · 标准常规（对齐常规期末/作业水准，涵盖核心考点与典型例题变式）",
    "L3": "L3 · 进阶提升（加入多知识点串联、易错干扰项与需要两步以上推导的综合题）",
    "L4": "L4 · 拔高拓展（高区分度压轴水准，考察深层原理迁移、边界条件与复杂证明/计算）",
    "L5": "L5 · 极难挑战（竞赛/考研难题级别，强调极端情形、反例构造与高阶综合推导）",
}

CREATIVITY_LEVEL_DESCRIPTIONS: dict[int, str] = {
    1: (
        "1 档 · 严格原卷（极度保守）：优先从所选往年真题或习题原件中直接遴选原题或仅做等价数值/符号微调，"
        "题型、措辞与知识点边界 100% 忠实于原件，严禁引入原件未出现的题型或拓展概念。"
    ),
    2: (
        "2 档 · 紧扣考点（默认推荐）：严格锁定所选课程资料明确覆盖的知识点、定理与原卷题型结构，"
        "在此边界内命制全新原创变式题与高质量干扰项，不超纲也不照搬原题干。"
    ),
    3: (
        "3 档 · 丰富情景（适度发散）：核心知识点严格遵守本课资料范围，但允许构思全新的实际应用案例、"
        "生活/工程/经济情景与多角度设问，适当做跨章节综合串联。"
    ),
    4: (
        "4 档 · 拓展迁移（较高发散）：以本课资料为知识主干，允许新增灵活题型（如对比辨析、反例构造、开放式推导）"
        "并适度延伸至相邻进阶考点或经典关联定理，拉开区分度。"
    ),
    5: (
        "5 档 · 完全开放（深度拓展）：围绕本课主题充分发散命题，允许融合学科经典难题、前沿/综合应用案例与高阶跨模块迁移，"
        "在保证学科严谨性的前提下充分考验深度理解与创新解题能力。"
    ),
}

CONDENSED_TYPESETTING_RULES = (
    "【通用出版级排版规范（按实际内容触发，不强加无关学科元素）】\n"
    "1. 按需规范表达：涉及数学公式/上下标/分数时，一律用标准 LaTeX（行内 `$...$`、独立公式 `$$...$$`、分数 `\\frac{分子}{分母}`）；涉及程序代码/SQL/命令时，用带语言标识的标准围栏代码块并保持规范缩进；涉及多维对照数据时，用列齐简洁的标准 GFM Markdown 表格；纯论述/概念分析保持清爽条目层次。\n"
    "2. 结构层次分明：标题、信息栏、大题/章节标题、题号与分值、题干、选项、留白答题区与参考答案/解析各有清晰层次；长解答与评分细则按条目分行，绝不把大段内容挤成一团。\n"
    "3. 纯净阅读体验：请像正式高校教材或纸质考卷一样纯粹自然地呈现题干、解析与讲解，**严禁**在正文或解析末尾反复附加「依据：xxx.pdf 第N页」「出自《xxx》」等冗长来源标注，避免干扰专注阅读。"
)

EXAM_CRAFT_RUBRIC = (
    "【真题命题范式（反冗长、高质量出题铁律）】\n"
    "1. 题干干练自然：直接切入学科概念、代码片段、计算条件或案例情境，**严禁**使用“根据课程资料，关于下列核心论述表述准确的是……”等生硬套话；小题题干尽量控制在 1–2 句内。\n"
    "2. 选项平行精炼：选择题 4 个选项（A/B/C/D）长度接近、语法结构平行；每个干扰项必须来自真实学科易错点（如边界条件弄反、漏掉前提、混淆相近概念或语法陷阱），**严禁**出现“与上述原理相反”“脱离课程前提”等一眼假凑数项。\n"
    "3. 一题一核：每道客观题聚焦一个明确考点；主观大题（计算/编程/分析/设计/论述等）给出清晰已知条件与规范评分要点。\n"
    "4. 闪卡极简精准：问答卡正面必须是 1 句精准直白的提问（尽量 ≤ 28 字），背面先给核心结论再用 1–2 点补充边界条件或示例；挖空卡仅挖去最关键的术语、语法或公式表达式（`{{c1::...}}`），不要把整段话全挖空。"
)


_TRAILING_TITLE_COUNT_RE_MAP: dict[str, re.Pattern[str]] = {
    "题": re.compile(r"[（(][ \t]*(?:共[ \t]*)?\d{1,4}[ \t]*(?:道)?题[ \t]*[）)]$"),
    "页": re.compile(r"[（(][ \t]*(?:共[ \t]*)?\d{1,4}[ \t]*(?:张|页)[ \t]*[）)]$"),
}


def reconcile_generated_title_count(title: str, unit: str = "题") -> str:
    """Strip stale trailing count suffixes like '（20题）' or '(15页)' from LLM-generated titles.

    Intended ONLY for model-generated titles; user-supplied titles must be preserved verbatim.
    """
    cleaned = (title or "").strip()[:512].strip()
    if not cleaned:
        return ""
    pattern = _TRAILING_TITLE_COUNT_RE_MAP.get(unit)
    if pattern is None:
        pattern = re.compile(rf"[（(][ \t]*(?:共[ \t]*)?\d{{1,4}}[ \t]*{re.escape(unit)}[ \t]*[）)]$")
    while True:
        next_val = pattern.sub("", cleaned).strip()
        if next_val == cleaned:
            break
        cleaned = next_val
    return cleaned[:120]


@dataclass(frozen=True, slots=True)
class GroundingBudget:
    max_chunks: int
    max_chars: int
    context_window: int | None
    tier: str
    token_limit: int | None = None
    counter: VerifiedCounter | EstimatedCounter | None = None
    budget_tier: str | None = None
    budget_note: str = ""


def resolve_grounding_budget(
    base_max_chunks: int,
    base_max_chars: int,
    *,
    context_window: int | None = None,
    max_output_tokens: int = 0,
    follow_source: bool = False,
) -> GroundingBudget:
    """Compute dynamic grounding chunk & char budgets from the target model's context window.

    Preserves base floors on standard/large context models, while enforcing a hard input safety cap
    last so small-context (8K/16K/32K) or high-output-reserve models never overflow context window.
    """
    floor_chunks = max(1, int(base_max_chunks))
    floor_chars = max(500, int(base_max_chars))
    if context_window is None or int(context_window) <= 0:
        return GroundingBudget(
            max_chunks=floor_chunks,
            max_chars=floor_chars,
            context_window=None,
            tier="default",
        )
    ctx = int(context_window)
    if ctx <= 48_000:
        tier = "32k"
        tier_chunks, tier_chars = (32, 16_000) if follow_source else (28, 14_000)
    elif ctx <= 96_000:
        tier = "64k"
        tier_chunks, tier_chars = (64, 32_000) if follow_source else (56, 28_000)
    elif ctx <= 160_000:
        tier = "128k"
        tier_chunks, tier_chars = (128, 64_000) if follow_source else (108, 54_000)
    elif ctx <= 400_000:
        tier = "200k"
        tier_chunks, tier_chars = (156, 92_000) if follow_source else (144, 86_000)
    else:
        tier = "1m"
        tier_chunks, tier_chars = (220, 120_000) if follow_source else (196, 108_000)

    if follow_source:
        ratio = 1.0
    elif floor_chars > 7500 and ctx > 96_000:
        ratio = min(1.12, floor_chars / 7500.0)
    else:
        ratio = min(1.0, max(0.45, floor_chars / 7500.0))
    target_chunks = int(round(tier_chunks * ratio))
    target_chars = int(round(tier_chars * ratio))

    final_chars = max(floor_chars, target_chars)
    final_chunks = max(floor_chunks, target_chunks)

    # Apply hard safety ceiling LAST so small context windows (8K/16K/32K) or large output reserves
    # never overflow remaining_context in build_execution_plan.
    if max_output_tokens > 0 or ctx <= 24_000:
        if max_output_tokens > 0:
            effective_out_reserve = min(int(max_output_tokens), max(1536, int(ctx * 0.55)))
        else:
            effective_out_reserve = min(4096, int(ctx * 0.45))
        ctx_safety = min(2048, max(512, int(ctx * 0.08)))
        avail_input_tokens = max(1600, ctx - effective_out_reserve - ctx_safety)
        char_per_token = 0.65 if ctx <= 16_384 else 0.72
        safe_char_cap = max(1200, int(avail_input_tokens * char_per_token))
        final_chars = min(final_chars, safe_char_cap)
        if final_chars < floor_chars:
            final_chunks = max(4, min(final_chunks, final_chars // 350 + 2))

    return GroundingBudget(
        max_chunks=final_chunks,
        max_chars=final_chars,
        context_window=ctx,
        tier=tier,
    )


def resolve_target_grounding_budget(
    target: Any | None,
    base_max_chunks: int,
    base_max_chars: int,
    *,
    follow_source: bool = False,
    budget_tier: str | None = None,
    tool_kind: str = "quiz",
) -> GroundingBudget:
    """Resolve GroundingBudget directly from a ForgeRuntimeTarget (or None)."""
    if target is None:
        return with_quiz_budget(resolve_grounding_budget(
            base_max_chunks,
            base_max_chars,
            context_window=None,
            follow_source=follow_source,
        ), target, budget_tier)
    cap = resolve_model_capability(
        provider_kind=str(getattr(target, "kind", "hub") or "hub"),
        cfg=getattr(target, "cfg", None),
        model_id=str(getattr(target, "model_id", "") or ""),
        reasoning_effort=getattr(target, "reasoning_effort", None),
    )
    # Mind map creation explicitly overrides the medium-content step ceiling.
    ceiling = 16384 if tool_kind == "mindmap" else profile_output_ceiling(
        "code_artifact" if tool_kind == "interactive_html" else
        "long_document" if tool_kind in ("report", "exam_paper", "presentation") else "batched_list"
    )
    output_reserve = min(int(cap.max_output_tokens or 16_384), ceiling)
    return with_quiz_budget(resolve_grounding_budget(
        base_max_chunks,
        base_max_chars,
        context_window=cap.context_window,
        max_output_tokens=output_reserve,
        follow_source=follow_source,
    ), target, budget_tier, ceiling=ceiling)


FORGE_TOOL_GROUNDING_DEFAULTS: dict[str, tuple[int, int]] = {
    "quiz": (16, 7500),
    "exam_paper": (24, 10000),
    "flashcards": (16, 7500),
    "report": (18, 8500),
    "mindmap": (16, 7500),
    "interactive_html": (10, 5000),
    "presentation": (20, 9500),
    "study_book": (26, 11000),
    "audio_overview": (16, 7500),
}


@dataclass(frozen=True, slots=True)
class GroundedChunk:
    source_id: str
    filename: str
    locator_label: str
    text: str
    prerequisite: bool = False
    source_version: int = 0
    chunk_id: str = ""


@dataclass(frozen=True, slots=True)
class GroundedConversationExcerpt:
    conversation_id: str
    title: str
    role: str
    content: str


@dataclass(frozen=True, slots=True)
class CourseEvidenceBundle:
    notebook_id: str
    notebook_title: str
    effective_difficulty: ForgeDifficulty
    flashcard_daily_new_limit: int
    source_ids: list[str]
    source_filenames: list[str]
    conversation_ids: list[str]
    chunks: list[GroundedChunk] | tuple[GroundedChunk, ...]
    conversation_excerpts: list[GroundedConversationExcerpt]
    has_past_exam_hint: bool
    past_exam_excerpt: str
    outline_digest: str = ""
    total_available_chars: int = 0
    included_chars: int = 0
    total_available_chunks: int = 0
    included_chunks: int = 0
    truncated: bool = False
    budget_chars: int = 0
    budget_chunks: int = 0
    model_context_window: int | None = None
    per_source_coverage: list[dict[str, Any]] = field(default_factory=list)
    past_exam_fully_in_chunks: bool = False
    pairing_note: str = ""
    chapter_gaps: list[str] = field(default_factory=list)
    free_generation: bool = False
    scope_mode: str = "balanced"
    scope_note: str = ""
    parse_warnings: list[str] = field(default_factory=list)
    prerequisite_ids: frozenset[str] = frozenset()
    digest_limit: int = 1800

    def coverage_summary(self) -> dict[str, Any]:
        total_avail = int(self.total_available_chars)
        inc_chars = int(self.included_chars)
        scoped = self.scope_mode != "balanced"
        active = [item for item in self.per_source_coverage if not item.get("scope_excluded")]
        denominator = sum(i["total_chars"] for i in active) if scoped else total_avail
        ratio = round(min(1.0, inc_chars / denominator), 4) if denominator else (0.0 if scoped else 1.0)
        return {
            "scope_mode": self.scope_mode,
            "scope_source_count": len(active) if scoped else None,
            "scope_available_chars": denominator if scoped else None,
            "scope_note": self.scope_note,
            "parse_warnings": self.parse_warnings,
            "chapter_gaps": self.chapter_gaps,
            "source_count": len(self.per_source_coverage) or len(self.source_ids),
            "total_available_chars": total_avail,
            "included_chars": inc_chars,
            "total_available_chunks": int(self.total_available_chunks),
            "included_chunks": int(self.included_chunks or len(self.chunks)),
            "budget_chars": int(self.budget_chars),
            "budget_chunks": int(self.budget_chunks),
            "model_context_window": self.model_context_window,
            "coverage_ratio": ratio,
            "truncated": bool(self.truncated),
            "pairing_active": bool(self.pairing_note),
            "per_source_coverage": list(self.per_source_coverage),
        }

    def render_prompt_context(self, *, max_chars: int | None = None) -> str:
        effective_max = (
            int(max_chars)
            if max_chars is not None
            else (int(self.budget_chars) if self.budget_chars > 0 else 16000)
        )
        parts: list[str] = []
        used = 0

        # Dynamically reserve space for conversation excerpts (up to 22%) ONLY when present;
        # when conversation_excerpts is empty, 100% of remaining budget is reclaimed for source chunks!
        conv_header = "【课程对话与学习进度摘录】"
        conv_entries: list[str] = []
        if self.conversation_excerpts:
            for idx, msg in enumerate(self.conversation_excerpts, 1):
                role_label = "用户提问" if msg.role == "user" else "导师讲解"
                conv_entries.append(f"[C{idx}] 会话「{msg.title}」({role_label}): {msg.content.strip()}\n")
        conv_actual = (len(conv_header) + 1 + sum(len(e) + 1 for e in conv_entries)) if conv_entries else 0
        conv_reserve = min(int(effective_max * 0.22), conv_actual) if conv_actual > 0 else 0
        pairing_reserve = (len(self.pairing_note) + 2) if self.pairing_note else 0
        chunks_gate = max(0, effective_max - conv_reserve - pairing_reserve)

        if self.outline_digest:
            cap = min(self.digest_limit, int(effective_max * 0.14))
            block = f"【课程资料章节骨架（供把握全书结构）】\n{self.outline_digest[:cap].strip()}\n"
            parts.append(block)
            used += len(block) + 1
        if self.chunks:
            chunk_header = "【课程已索引资料摘录】"
            parts.append(chunk_header)
            used += len(chunk_header) + 1
            for idx, chunk in enumerate(self.chunks, 1):
                entry = f"[S{idx}] {chunk.filename} ({chunk.locator_label}):\n{chunk.text.strip()}\n"
                if used + len(entry) > chunks_gate:
                    remaining = chunks_gate - used
                    prefix = f"[S{idx}] {chunk.filename} ({chunk.locator_label}):\n"
                    if remaining - len(prefix) >= 200:
                        trimmed = chunk.text.strip()[: max(0, remaining - len(prefix) - 4)].rstrip()
                        if trimmed:
                            parts.append(f"{prefix}{trimmed}…\n")
                            used += len(prefix) + len(trimmed) + 3
                    break
                parts.append(entry)
                used += len(entry) + 1
        if self.pairing_note:
            parts.append(self.pairing_note)
            used += len(self.pairing_note) + 1
        if conv_entries:
            parts.append(conv_header)
            used += len(conv_header) + 1
            for entry in conv_entries:
                if used + len(entry) > effective_max:
                    break
                parts.append(entry)
                used += len(entry) + 1
        if not parts:
            if self.chapter_gaps:
                return "【资料缺口】本章未检索到匹配的原文。只列明缺少的依据，不得提供推测性答案或编造出处。"
            if not self.free_generation:
                raise WorkspaceError(400, "forge_grounding_required", "缺少可用证据，请重新选择课程资料。")
            return (
                "【自由命题模式】用户已主动开启不限课程资料的自由生成模式，"
                "请严格围绕课程名称、标题与用户补充要求，按该学科权威教材与考试标准高质量命制内容。"
            )
        return "\n".join(parts).strip()

    def extract_key_sentences(self, limit: int = 24) -> list[tuple[str, str]]:
        """Extract clean (sentence, citation_label) pairs directly from real course evidence."""
        results: list[tuple[str, str]] = []
        seen: set[str] = set()

        def _push(raw_text: str, citation: str) -> None:
            for line in raw_text.splitlines():
                stripped_line = line.strip()
                if not stripped_line or re.match(r"^#{1,6}\s+", stripped_line):
                    continue
                cleaned = re.sub(r"\s+", " ", stripped_line)
                for piece in re.split(r"(?<=[。！？.!?])\s+", cleaned):
                    seg = re.sub(r"^#+\s*", "", piece).strip(" -*•\t")
                    if len(seg) < 12 or len(seg) > 260:
                        continue
                    norm = seg.lower()
                    if norm in seen:
                        continue
                    seen.add(norm)
                    results.append((seg, citation))
                    if len(results) >= limit:
                        return

        for chunk in self.chunks:
            _push(chunk.text, f"{chunk.filename} {chunk.locator_label}".strip())
            if len(results) >= limit:
                return results
        for msg in self.conversation_excerpts:
            _push(msg.content, f"会话「{msg.title}」")
            if len(results) >= limit:
                return results
        return results


def _extract_message_text(content_json: str | None) -> str:
    if not content_json:
        return ""
    try:
        parsed = json.loads(content_json)
    except (ValueError, TypeError):
        return str(content_json).strip()
    if isinstance(parsed, str):
        return parsed.strip()
    if isinstance(parsed, dict):
        for key in ("markdown", "text", "answer", "content"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        blocks = parsed.get("blocks")
        if isinstance(blocks, list):
            parts: list[str] = []
            for blk in blocks:
                if isinstance(blk, dict):
                    txt = blk.get("markdown") or blk.get("text") or blk.get("title")
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt.strip())
            if parts:
                return "\n".join(parts)
    return ""


def _format_locator(locator_json: str | None) -> str:
    if not locator_json:
        return "正文"
    try:
        data: Any = json.loads(locator_json)
    except (ValueError, TypeError):
        return "正文"
    if not isinstance(data, dict):
        return "正文"
    kind = str(data.get("kind") or "")
    if kind == "pdf" and data.get("page"):
        return f"第 {data['page']} 页"
    if kind == "parsed" and data.get("page"):
        return f"第 {data['page']} 页"
    if kind == "slide" and data.get("slide"):
        return f"第 {data['slide']} 页幻灯片"
    if kind == "text" and data.get("line_start"):
        return f"第 {data['line_start']}-{data.get('line_end', data['line_start'])} 行"
    if kind == "spreadsheet" and data.get("sheet"):
        return f"工作表 {data['sheet']}"
    return "正文"


def _ensure_notebook(conn: sqlite3.Connection, notebook_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, title, description, archived FROM notebooks WHERE id = ?",
        (notebook_id,),
    ).fetchone()
    if row is None or int(row["archived"]) != 0:
        raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")
    return row


def resolve_forge_difficulty(
    conn: sqlite3.Connection,
    notebook_id: str,
    requested: ForgeDifficulty | None,
) -> tuple[ForgeDifficulty, int]:
    profile = resolve_effective_learning_profile(conn, notebook_id)
    effective: ForgeDifficulty = (
        requested if requested is not None else profile.forge_default_difficulty
    )
    return effective, profile.flashcard_daily_new_limit


_QUERY_STOPWORDS = frozenset({
    "结合", "本课", "课程", "资料", "内容", "一个", "做一个", "制作", "生成", "交互", "交互式",
    "网页", "页面", "模拟器", "实验", "讲义", "报告", "思维导图", "测验", "试卷", "闪卡",
    "支持", "演示", "展示", "显示", "提供", "包括", "包含", "以及", "通过", "使用", "可以",
    "用户", "手动", "自动", "动态", "实时", "可视化", "画布", "按钮", "控制", "底部", "顶部",
    "说明", "对比", "总结", "分析", "讲解", "随堂", "自检", "快检", "题目", "解析", "原理",
    "相关", "核心", "重点", "知识", "知识点", "考点", "概念", "方法", "问题", "要求", "设计",
    "如何", "为什么", "什么", "哪些", "进行", "实现", "功能", "效果", "适合", "用于", "关于",
})

_TOC_NOISE_RE = re.compile(r"(\.{4,}|…{2,}|^\s*目\s*录\b|ISBN\s*[\d\-]+|图书在版编目)", re.IGNORECASE)
_ASCII_TECH_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_+#.\-/]{0,24}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_CHAPTER_NUM_RE = re.compile(r"(?:第\s*(\d{1,2})\s*[章节讲回单元]|chapter\s*(\d{1,2})|\b(\d{1,2}\.\d{1,2})\b)", re.IGNORECASE)


def _extract_query_terms(query_hint: str) -> tuple[list[str], list[str], list[str]]:
    """Return (ascii_terms, cjk_terms, chapter_hints) for fast local chunk relevance scoring."""
    raw = (query_hint or "").strip()
    if not raw:
        return [], [], []
    ascii_terms: list[str] = []
    seen_a: set[str] = set()
    for m in _ASCII_TECH_RE.finditer(raw):
        tok = m.group(0).strip("._-/").lower()
        if len(tok) < 2 and "+" not in tok:
            continue
        if tok.isdigit() and len(tok) <= 2:
            continue
        if tok not in seen_a:
            seen_a.add(tok)
            ascii_terms.append(tok)

    chapter_hints: list[str] = []
    for m in _CHAPTER_NUM_RE.finditer(raw):
        num = m.group(1) or m.group(2) or m.group(3)
        if num:
            chapter_hints.append(num)

    cjk_terms: list[str] = []
    seen_c: set[str] = set()
    for m in _CJK_RUN_RE.finditer(raw):
        run = m.group(0)
        if run in _QUERY_STOPWORDS:
            continue
        # Extract 2-grams and 3-grams from CJK spans so phrases like "范围查询" / "双向链表" / "函数依赖" match robustly
        if len(run) <= 4:
            if run not in seen_c:
                seen_c.add(run)
                cjk_terms.append(run)
        for n in (2, 3):
            for i in range(0, len(run) - n + 1):
                gram = run[i : i + n]
                if gram in _QUERY_STOPWORDS or gram in seen_c:
                    continue
                seen_c.add(gram)
                cjk_terms.append(gram)
                if len(cjk_terms) >= 60:
                    break
            if len(cjk_terms) >= 60:
                break
    return ascii_terms[:30], cjk_terms[:60], chapter_hints[:8]


def _ascii_boundary_pattern(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])")


def _is_toc_or_frontmatter(text: str) -> bool:
    cleaned = _PAGE_HEADING.sub("", (text or "").strip(), count=1)
    return bool(_CONTENTS_PAGE.search(cleaned))


def _score_chunk_relevance(
    text: str,
    locator_label: str,
    ascii_terms: list[str],
    cjk_terms: list[str],
    chapter_hints: list[str],
) -> float:
    low = text.lower()
    head = low[:160]
    score = 0.0
    distinct_hits = 0

    for tok in ascii_terms:
        if tok not in low:
            continue
        pat = _ascii_boundary_pattern(tok) if tok.isascii() else None
        hits = len(pat.findall(low)) if pat is not None else low.count(tok)
        if hits > 0:
            distinct_hits += 1
            in_head = bool(pat.search(head)) if pat is not None else (tok in head)
            score += 4.5 + (2.5 if in_head else 0.0) + min(2.0, hits * 0.4)

    for gram in cjk_terms:
        if gram in text:
            distinct_hits += 1
            w = 2.6 if len(gram) >= 3 else 1.5
            score += w + (1.4 if gram in text[:140] else 0.0) + min(1.5, text.count(gram) * 0.25)

    for ch in chapter_hints:
        # A page or line number containing 9 is not a reference to chapter 9.
        if (f"第{ch}章" in text or f"第 {ch} 章" in text or f"第{ch}节" in text
                or any(ch in match.groups() for match in _CHAPTER_NUM_RE.finditer(locator_label))):
            score += 5.0

    if distinct_hits >= 3:
        score += distinct_hits * 1.2

    # Strongly demote table-of-contents & copyright frontmatter so actual body chapters win
    if _is_toc_or_frontmatter(text):
        score *= 0.2
    if len(text) < 80:
        score *= 0.6
    return score


_BARE_NUMERIC_OUTLINE_RE = re.compile(
    r"^(?:p\.?\s*)?\d{1,5}(?:\s*[-–—]\s*\d{1,5})?$|^[ivxlcdm]+$|^第?\s*\d{1,4}\s*页$",
    re.IGNORECASE,
)


def _load_usable_source_outlines(
    conn: sqlite3.Connection,
    notebook_id: str,
    source_ids: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Load structured outline nodes for selected sources, filtering useless bare-numeric bookmarks."""
    if not source_ids:
        return {}
    ph = ",".join("?" for _ in source_ids)
    try:
        rows = conn.execute(
            f"""
            SELECT o.source_id, o.outline_json
            FROM source_outlines AS o
            JOIN sources AS s ON s.id = o.source_id AND s.version = o.source_version
            WHERE o.notebook_id = ? AND o.index_version = ? AND o.source_id IN ({ph})
            """,
            (notebook_id, INDEX_VERSION, *source_ids),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc).lower():
            _LOGGER.warning("source_outlines schema mismatch in grounding: %s", exc)
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        sid = str(row["source_id"])
        raw = row["outline_json"]
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        nodes = parsed if isinstance(parsed, list) else []
        usable: list[dict[str, Any]] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            title = re.sub(r"\s+", " ", str(node.get("title") or "")).strip()
            if not title or _BARE_NUMERIC_OUTLINE_RE.match(title) or node.get("is_fallback_root"):
                continue
            usable.append(node)
        if usable:
            out[sid] = usable
    return out


def _compute_optional_semantic_scores(
    conn: sqlite3.Connection,
    notebook_id: str,
    source_ids: list[str],
    query_hint: str | None,
    *, cache_only: bool = False,
) -> dict[str, float]:
    """Compute local BGE cosine similarity scores when embeddings already exist in DB (fast, zero-network)."""
    q = (query_hint or "").strip()
    if not q or not source_ids:
        return {}
    try:
        import numpy as np
        from ..knowledge.embeddings import (
            DEFAULT_EMBEDDING_MODEL,
            embed_query,
            embeddings_disabled,
            load_chunk_embeddings,
        )

        if embeddings_disabled():
            return {}
        chunk_vecs = load_chunk_embeddings(
            conn,
            notebook_id=notebook_id,
            source_ids=source_ids,
            model_name=DEFAULT_EMBEDDING_MODEL,
        )
        if not chunk_vecs:
            return {}
        q_vec = (embed_query(q, model_name=DEFAULT_EMBEDDING_MODEL, cache_only=True)
                 if cache_only else embed_query(q, model_name=DEFAULT_EMBEDDING_MODEL))
        if q_vec is None:
            return {}
        scores: dict[str, float] = {}
        for cid, c_vec in chunk_vecs.items():
            if c_vec.shape == q_vec.shape:
                sim = float(np.dot(q_vec, c_vec))
                if sim > 0.05:
                    scores[cid] = sim
        return scores
    except Exception:
        return {}


def _prioritize_clause_matches(scored: list[tuple[float, int, Any]], hint: str) -> None:
    """Keep complementary chapter requirements ahead of repeated hits in one source."""
    parts = [part.strip().lower() for part in re.split(r"[，,。；;、！？!?\n]+", hint) if part.strip()]
    if len(parts) < 2:
        return
    # Use only the existing bounded term set and the text that can actually
    # reach the prompt. Repeated occurrences do not count as extra coverage.
    ascii_terms, cjk_terms, _ = _extract_query_terms(hint)
    terms = set(ascii_terms + cjk_terms)
    clauses = {frozenset(t for t in terms if _chapter_contains(part, t)) for part in parts}
    clauses.discard(frozenset())
    if len(clauses) < 2:
        return
    best: dict[frozenset[str], tuple[int, int]] = {}
    for _, idx, row in scored:
        text = str(row["text"] or "").strip()[:1800].lower()
        hits = {t for t in terms if _chapter_contains(text, t)}
        for clause in clauses:
            count = len(hits & clause)
            if count and (clause not in best or count > best[clause][0]):
                best[clause] = (count, idx)
    # Stable order breaks ties using the original hybrid ranking.
    protected = {idx for _, idx in best.values()}
    protected.add(scored[0][1])
    scored.sort(key=lambda item: item[1] not in protected)


def _select_source_chunks(
    all_rows: list[Any],
    *,
    limit: int,
    query_hint: str | None,
    outline_nodes: list[dict[str, Any]] | None = None,
    semantic_scores: dict[str, float] | None = None,
    prioritize: bool = False,
    coverage_hint: str = "",
) -> list[Any]:
    """Select topic-relevant chunks via lexical + BGE hybrid + outline boost when query_hint is given,
    else stratify evenly across real chapter buckets from source_outlines (falling back to non-TOC stride)."""
    if not all_rows or limit <= 0:
        return []
    if len(all_rows) <= limit and not prioritize:
        return all_rows

    ascii_terms, cjk_terms, chapter_hints = _extract_query_terms(query_hint or "")
    sem = semantic_scores or {}

    # Compute optional outline-matching chunk ordinal ranges when query_hint hits a chapter/section title
    matched_outline_ranges: list[tuple[int, int]] = []
    if outline_nodes and (ascii_terms or cjk_terms or chapter_hints):
        for node in outline_nodes:
            ntitle = str(node.get("title") or "")
            ntitle_low = ntitle.lower()
            hit = any(_chapter_contains(ntitle_low, tok) for tok in ascii_terms) or any(g in ntitle for g in cjk_terms)
            if not hit and chapter_hints:
                hit = any(f"第{ch}章" in ntitle or f"第 {ch} 章" in ntitle or f"{ch}." in ntitle for ch in chapter_hints)
            if hit:
                cs = int(node.get("chunk_start") or node.get("ordinal") or 0)
                ce = int(node.get("chunk_end") or cs)
                if cs > 0:
                    matched_outline_ranges.append((cs, max(cs, ce)))

    if ascii_terms or cjk_terms or chapter_hints or sem:
        scored_body: list[tuple[float, int, Any]] = []
        scored_toc: list[tuple[float, int, Any]] = []
        for idx, row in enumerate(all_rows):
            txt = str(row["text"] or "").strip()
            if not txt:
                continue
            loc = _format_locator(row["locator_json"])
            sc = _score_chunk_relevance(txt, loc, ascii_terms, cjk_terms, chapter_hints)
            cid = str(row["id"]) if "id" in row.keys() else ""
            if cid and cid in sem:
                sc += sem[cid] * 14.0
            ord_n = int(row["ordinal"] or 0)
            if matched_outline_ranges and any(cs <= ord_n <= ce for cs, ce in matched_outline_ranges):
                sc += 3.5
            if sc > 0:
                if _is_toc_or_frontmatter(txt):
                    scored_toc.append((sc, idx, row))
                else:
                    scored_body.append((sc, idx, row))
        scored = scored_body if scored_body else scored_toc
        if scored:
            scored.sort(key=lambda item: (-item[0], item[1]))
            if prioritize and sem and not chapter_hints:
                # Repeated wording can swamp cosine differences. Keep the first
                # two hybrid hits, then interleave the semantic leaders within
                # the same source quota. Each row retains its better position.
                similarities = {
                    idx: sem[str(row["id"])] for _, idx, row in scored
                    if "id" in row.keys() and str(row["id"]) in sem
                }
                leaders = sorted(similarities, key=similarities.get, reverse=True)
                if leaders:
                    median = similarities[leaders[len(leaders) // 2]]
                    positions = {
                        idx: 2 * rank + 3 for rank, idx in enumerate(leaders[:limit // 4])
                        if similarities[idx] > median
                    }
                    hybrid = {idx: 2 * rank for rank, (_, idx, _) in enumerate(scored)}
                    scored.sort(key=lambda item: min(hybrid[item[1]], positions.get(item[1], 2 * len(hybrid))))
            if prioritize and coverage_hint:
                _prioritize_clause_matches(scored, coverage_hint)
            picked = scored[:limit]
            if prioritize:
                return [row for _, _, row in picked]
            picked.sort(key=lambda item: item[1])
            return [row for _, _, row in picked]

    if len(all_rows) <= limit:
        return all_rows
    # No query_hint (or zero hits): prefer chapter-bucket stratified sampling over real outline chapters
    body_rows = [r for r in all_rows if not _is_toc_or_frontmatter(str(r["text"] or ""))]
    pool = body_rows if body_rows else all_rows
    if len(pool) <= limit:
        return pool

    if outline_nodes:
        top_nodes = [n for n in outline_nodes if int(n.get("level") or 2) == 1]
        bucket_nodes = top_nodes if len(top_nodes) >= 3 else outline_nodes[:24]
        if len(bucket_nodes) >= 3:
            buckets: list[list[Any]] = []
            for b_idx, node in enumerate(bucket_nodes):
                cs = int(node.get("chunk_start") or node.get("ordinal") or 0)
                ce = int(node.get("chunk_end") or cs)
                if b_idx + 1 < len(bucket_nodes):
                    next_cs = int(bucket_nodes[b_idx + 1].get("chunk_start") or bucket_nodes[b_idx + 1].get("ordinal") or 0)
                    if next_cs > cs:
                        ce = max(ce, next_cs - 1)
                else:
                    ce = max(ce, int(pool[-1]["ordinal"] or ce))
                b_rows = [r for r in pool if cs <= int(r["ordinal"] or 0) <= ce]
                if b_rows:
                    buckets.append(b_rows)
            if len(buckets) >= 3:
                picked_rows: list[Any] = []
                seen_ords: set[int] = set()
                # Round-robin across every chapter bucket, picking substantial body chunks from each chapter
                round_idx = 0
                while len(picked_rows) < limit:
                    progressed = False
                    for b_rows in buckets:
                        if round_idx == 0:
                            # Prefer a substantial body chunk near the first third of the chapter
                            cand_pos = min(len(b_rows) - 1, len(b_rows) // 3)
                        else:
                            cand_pos = min(len(b_rows) - 1, (round_idx * len(b_rows)) // max(2, limit // len(buckets) + 1))
                        cand = b_rows[cand_pos]
                        ord_val = int(cand["ordinal"] or 0)
                        if ord_val not in seen_ords:
                            seen_ords.add(ord_val)
                            picked_rows.append(cand)
                            progressed = True
                            if len(picked_rows) >= limit:
                                break
                    if not progressed:
                        break
                    round_idx += 1
                if len(picked_rows) >= min(limit, len(buckets)):
                    picked_rows.sort(key=lambda r: int(r["ordinal"] or 0))
                    return picked_rows

    # Fallback: evenly spread across non-TOC body chunks
    step = (len(pool) - 1) / float(max(1, limit - 1))
    picked_indices: list[int] = []
    seen_idx: set[int] = set()
    for i in range(limit):
        idx = min(len(pool) - 1, int(round(i * step)))
        if idx not in seen_idx:
            seen_idx.add(idx)
            picked_indices.append(idx)
    return [pool[i] for i in picked_indices]


_PAST_EXAM_FILENAME_KEYWORDS = (
    "真题", "试卷", "考卷", "期末", "期中", "考纲", "大纲", "题型", "分值",
    "重点", "复习", "范围", "模拟", "样卷", "exam", "test", "paper", "quiz",
    "syllabus", "outline", "blueprint",
)
_EXAM_SCORE_SIGNAL_RE = re.compile(
    r"(?:每[小]?题\s*\d+\s*分|共\s*\d+\s*分|总分\s*[:：]?\s*\d+|满分\s*[:：]?\s*\d+|\d+\s*[题道]\s*[×xX*]\s*\d+\s*分|\(\s*\d+\s*分\s*\)|（\s*\d+\s*分\s*）)",
)
_EXAM_STRUCTURE_SIGNAL_RE = re.compile(
    r"(?:题型|分值分布|试卷结构|考试大纲|考试范围|考查题型|一、\s*[^\n]{1,18}(?:题|解释|分析|设计|编写|应用|计算|论述))",
)
_EXAM_QTYPE_SIGNAL_RE = re.compile(
    r"(?:单选题|单项选择题|多选题|多项选择题|选择题|判断题|填空题|名词解释|简答题|计算题|分析题|应用题|综合题|编程题|设计题|论述题|证明题|案例分析|SQL|E-?R\s*图|关系代数)",
    re.IGNORECASE,
)


def indexed_exam_references(conn, notebook_id: str) -> list[str]:
    """Local, metadata-only response. Match the same first 12 chunks as exam generation."""
    candidates = conn.execute(
        f"""SELECT s.id, s.filename, s.version FROM sources s
            WHERE s.notebook_id = ? AND s.index_status = 'ready'
            AND NOT COALESCE(length(s.forge_provenance_json), 0)
            AND {OBSIDIAN_SOURCE_VISIBLE_SQL}""",
        (notebook_id,),
    )
    matches = []
    for source in candidates:
        key = (notebook_id, source["id"], source["version"])
        rows = conn.execute(
            """SELECT text FROM source_chunks WHERE notebook_id=? AND source_id=? AND source_version=?
               AND index_version = ?
               ORDER BY ordinal LIMIT 12""",
            (*key, INDEX_VERSION),
        )
        sample = "\n".join(str(row["text"] or "").strip() for row in rows)
        if _detect_exam_blueprint_source(source["filename"], sample, False):
            matches.append(str(source["id"]))
    return matches


def _detect_exam_blueprint_source(filename: str, full_text: str, is_forge_generated: bool) -> bool:
    """Detect whether a user source specifies exam structure/scoring or is a past exam (filename OR content)."""
    if is_forge_generated:
        return False
    low_name = (filename or "").lower()
    if any(kw in low_name for kw in _PAST_EXAM_FILENAME_KEYWORDS):
        # Filename strongly indicates syllabus / exam / review outline; confirm it has real text
        if len(full_text.strip()) >= 20:
            return True
    # Content-based detection: catches arbitrary filenames like `数据库说明.md` or `notes.md`
    # that explicitly specify final exam question types and point distribution!
    sample = full_text[:8000]
    score_hits = len(_EXAM_SCORE_SIGNAL_RE.findall(sample))
    struct_hits = len(_EXAM_STRUCTURE_SIGNAL_RE.findall(sample))
    qtype_hits = len(set(m.group(0).lower() for m in _EXAM_QTYPE_SIGNAL_RE.finditer(sample)))
    if score_hits >= 2 and qtype_hits >= 2:
        return True
    if struct_hits >= 1 and (score_hits >= 1 or qtype_hits >= 3):
        return True
    return False


def _read_plain_text_source_fallback(conn: sqlite3.Connection, storage_key: str) -> str:
    """Safely read UTF-8 text/markdown source directly from originals/ when chunks are not yet indexed."""
    if not storage_key or "\x00" in storage_key:
        return ""
    rel = Path(storage_key)
    if rel.is_absolute() or rel.drive or rel.root or ".." in rel.parts:
        return ""
    try:
        db_rows = conn.execute("PRAGMA database_list").fetchall()
        main_file = ""
        for r in db_rows:
            if str(r[1]) == "main" and r[2]:
                main_file = str(r[2])
                break
        if not main_file:
            return ""
        originals_root = (Path(main_file).parent / "originals").resolve(strict=False)
        target = (originals_root / rel).resolve(strict=False)
        if target == originals_root or not target.is_relative_to(originals_root) or not target.is_file():
            return ""
        raw = target.read_bytes()[:24_000]
        return raw.decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


_ANSWER_KEY_FILENAME_KEYWORDS = (
    "答案", "解析", "参考答案", "解答", "评分标准", "详答", "详解", "题解",
    "answer", "solution", "solutions", "key", "marking", "rubric",
)
_ANSWER_KEY_CONTENT_SIGNAL_RE = re.compile(
    r"(?:参考答案|标准答案|答案解析|详细解析|评分标准|【[ \t]*答案[ \t]*】|【[ \t]*解析[ \t]*】|答案[ \t]*[:：]|解析[ \t]*[:：]|解答[ \t]*[:：])"
)
_TEXTBOOK_EXAMPLE_SIGNAL_RE = re.compile(r"^[ \t]*例[ \t]*\d+(?:\.\d+)?\b", re.MULTILINE)
_QUESTION_ANCHOR_LINE_RE = re.compile(
    r"^[ \t]*(?:(?:【[ \t]*)?第[ \t]*(\d{1,3})[ \t]*[题小题][ \t]*】?|(\d{1,3})[ \t]*[.、．)）](?!\d)|[Qq][ \t]*(\d{1,3})[ \t]*[.、．:：)）\t ])",
    re.MULTILINE,
)
_QUESTION_ANCHOR_INLINE_RE = re.compile(r"第[ \t]*(\d{1,3})[ \t]*[题小题]")
_SECTION_HEADING_RE = re.compile(
    r"^[ \t]*([一二三四五六七八九十百]+[、.．][ \t]*[^\n]{1,24})",
    re.MULTILINE,
)
_SECTION_KEYWORD_RE = re.compile(
    r"(?:单项选择题|单选题|多项选择题|多选题|选择题|判断题|填空题|名词解释|简答题|计算题|分析题|应用题|综合题|编程题|设计题|论述题|证明题|案例分析)"
)
_MAX_GROUNDING_ID_LIST = 200


def _detect_answer_key_source(
    filename: str,
    sample_text: str,
    outline_nodes: list[dict[str, Any]] | None = None,
) -> bool:
    """Detect whether a source is primarily an answer key / solution manual."""
    low_name = (filename or "").lower()
    if any(kw in low_name for kw in _ANSWER_KEY_FILENAME_KEYWORDS):
        return True
    if outline_nodes:
        joined_outline = " ".join(str(n.get("title") or "") for n in outline_nodes[:24]).lower()
        if any(kw in joined_outline for kw in _ANSWER_KEY_FILENAME_KEYWORDS):
            return True
    sample = (sample_text or "")[:6000]
    hits = len(_ANSWER_KEY_CONTENT_SIGNAL_RE.findall(sample))
    example_hits = len(_TEXTBOOK_EXAMPLE_SIGNAL_RE.findall(sample))
    return hits >= 3 and hits > example_hits


def exam_reference_ids(entries, outlines):
    """Keep real paper templates and their keys out of the topic candidate set.
    Broad discovery hints such as '复习' alone do not establish a template.
    """
    papers, keys = set(), set()
    for entry in entries:
        sid, name = entry["id"], entry["filename"]
        sample = "\n".join(str(row["text"] or "").strip() for row in entry["all_rows"][:12])
        if _detect_answer_key_source(name, sample, outlines.get(sid)):
            keys.add(sid)
        elif (not entry.get("generated") and
              (re.search(r"试卷|考卷|真题|样卷|考纲|题型|分值|exam[ _-]?paper", name, re.I)
               or _detect_exam_blueprint_source("", sample, False)
               or (_detect_exam_blueprint_source(name, sample, False)
                   and (_QUESTION_ANCHOR_LINE_RE.search(sample) or _EXAM_SCORE_SIGNAL_RE.search(sample))))):
            papers.add(sid)
    return papers | keys if papers else set()


def _extract_question_anchors(text: str) -> tuple[set[int], set[str]]:
    """Extract numeric question anchors (1..200) and major section tags from text."""
    q_nums: set[int] = set()
    raw = text or ""
    for m in _QUESTION_ANCHOR_LINE_RE.finditer(raw):
        val_str = m.group(1) or m.group(2) or m.group(3)
        if val_str:
            num = int(val_str)
            if 1 <= num <= 200:
                q_nums.add(num)
    for m in _QUESTION_ANCHOR_INLINE_RE.finditer(raw):
        num = int(m.group(1))
        if 1 <= num <= 200:
            q_nums.add(num)
    sections: set[str] = set()
    for m in _SECTION_HEADING_RE.finditer(raw):
        heading = re.sub(r"\s+", "", m.group(1))
        if heading:
            sections.add(heading)
    for m in _SECTION_KEYWORD_RE.finditer(raw):
        sections.add(m.group(0))
    return q_nums, sections


def _select_paired_answer_chunks(
    all_rows: list[Any],
    *,
    exam_q_nums: set[int],
    exam_sections: set[str],
    max_chunks: int,
    max_chars: int = 0,
    filename: str = "",
    chunk_char_cap: int = 1800,
) -> list[Any] | None:
    """Select contiguous answer-key chunks aligned with the question numbers/sections of a paired exam."""
    if not all_rows or max_chunks <= 0 or (not exam_q_nums and not exam_sections):
        return None
    min_q = min(exam_q_nums) if exam_q_nums else None
    max_q = max(exam_q_nums) if exam_q_nums else None

    direct_hits: list[tuple[int, int, float, int]] = []  # (priority_tier, sort_q, -score, idx)
    section_only_hits: list[tuple[float, int]] = []
    for idx, row in enumerate(all_rows):
        txt = str(row["text"] or "").strip()
        if not txt:
            continue
        c_nums, c_secs = _extract_question_anchors(txt)
        matched_qs = c_nums & exam_q_nums
        matched_secs = c_secs & exam_sections
        in_range = (
            min_q is not None
            and max_q is not None
            and any(min_q <= n <= max_q for n in c_nums)
        )
        if matched_qs:
            score = len(matched_qs) * 6.0 + len(matched_secs) * 2.5
            direct_hits.append((0, min(matched_qs), -score, idx))
        elif in_range:
            score = 2.0 + len(matched_secs) * 2.0
            direct_hits.append((1, min(c_nums), -score, idx))
        elif matched_secs:
            section_only_hits.append((len(matched_secs) * 2.5, idx))

    if not direct_hits and not section_only_hits:
        return None

    direct_hits.sort()
    section_only_hits.sort(key=lambda item: (-item[0], item[1]))

    def _chunk_cost(row_idx: int) -> int:
        row = all_rows[row_idx]
        txt = str(row["text"] or "").strip()[:chunk_char_cap]
        loc = _format_locator(row["locator_json"])
        return len(txt) + len(filename) + len(loc) + 20

    picked: set[int] = set()
    used_chars = 0

    def _try_add(row_idx: int) -> bool:
        nonlocal used_chars
        if row_idx < 0 or row_idx >= len(all_rows) or row_idx in picked:
            return False
        if len(picked) >= max_chunks:
            return False
        cost = _chunk_cost(row_idx)
        if max_chars > 0 and picked and used_chars + cost > max_chars:
            return False
        picked.add(row_idx)
        used_chars += cost
        return True

    # Phase 1: Add direct question-number hit chunks plus immediate +-1 neighbors (防跨页断裂)
    for _, _, _, idx in direct_hits:
        if len(picked) >= max_chunks:
            break
        added = _try_add(idx)
        if added or idx in picked:
            _try_add(idx - 1)
            _try_add(idx + 1)

    # Phase 2: If room remains, add section-matching chunks + immediate neighbors
    for _, idx in section_only_hits:
        if len(picked) >= max_chunks:
            break
        added = _try_add(idx)
        if added:
            _try_add(idx + 1)

    # Phase 3: Expand contiguously outward around matched spans if budget still permits
    if picked and len(picked) < max_chunks:
        frontier = sorted(picked)
        for radius in (2, 3):
            progressed = False
            for idx in frontier:
                if len(picked) >= max_chunks:
                    break
                if _try_add(idx + radius):
                    progressed = True
                if _try_add(idx - radius):
                    progressed = True
            if not progressed:
                break

    if not picked:
        return None
    return [all_rows[i] for i in sorted(picked)]


# Internal only. One confirmed retry item maps source IDs to (filename, version).
ConfirmedSources = dict[str, tuple[str, int]]


def ready_forge_sources(
    conn: sqlite3.Connection,
    notebook_id: str,
    source_ids: list[str] | None,
    *,
    limit: int = -1,
    error_status: int = 400,
    confirmed_sources: ConfirmedSources | None = None,
) -> list[sqlite3.Row]:
    """Only omission selects defaults. Explicit selections must be usable in full."""
    if source_ids is not None and not source_ids:
        return []
    ids = source_ids or []
    selection = "AND s.id IN (" + ",".join("?" for _ in ids) + ")" if ids else ""
    rows = conn.execute(
        f"""
        SELECT s.id, s.filename, s.version, s.forge_provenance_json, s.kind, s.size
        FROM sources s
        WHERE s.notebook_id = ? AND s.index_status = 'ready' AND {OBSIDIAN_SOURCE_VISIBLE_SQL}
          {selection}
          AND EXISTS (
              SELECT 1 FROM source_chunks c
              WHERE c.notebook_id = s.notebook_id AND c.source_id = s.id
                AND c.source_version = s.version AND c.index_version = ?
                AND length(trim(c.text, char(9, 10, 13, 32, 12288))) > 0
          )
        ORDER BY s.created_at DESC
        LIMIT ?
        """,
        (notebook_id, *ids, INDEX_VERSION, limit),
    ).fetchall()
    # Compare the exact rows used to read chunks, in the same SQLite snapshot.
    # No lock or transaction is held while waiting for the model.
    if confirmed_sources is not None and {
        s["id"]: (s["filename"], s["version"]) for s in rows
    } != confirmed_sources:
        raise WorkspaceError(
            409, "batch_retry_sources_changed",
            "确认后的资料已变更或不可用，本项未发送。请检查资料后重新预览并确认重试。",
        )
    if ids and len(rows) != len(ids):
        available = {row["id"] for row in rows}
        missing = [str(i) for i, sid in enumerate(ids, 1) if sid not in available]
        positions = "、".join(missing[:8]) + (" 等" if len(missing) > 8 else "")
        raise WorkspaceError(
            error_status, "forge_sources_unavailable",
            f"所选资料可用 {len(rows)}/{len(ids)} 份。第 {positions} 项已移除、未就绪或索引无效。"
            "请等待或重建索引，也可以重新选择可用资料后再提交。",
        )
    return rows


_EXAMPLE_START = re.compile(r"^(?:例题?|习题|题目|问题|定理|命题|引理|Example)\s*[\d一二三四五六七八九十.：:]", re.I)
_CONTINUATION = re.compile(r"^(?:续|条件|已知|解[：:答析法]|证明|推导|代入|由此|因此|所以|故|则|得出|结论|答[：:]|从而|\$|=|\\\[)")
# Ellipses alone are also used for page-to-page handoffs in proofs.
_CONTENTS_PAGE = re.compile(r"^(?:目\s*录\b|contents\b)|ISBN\s*[\d-]+|图书在版编目|(?:\.{4,}|…{2,})\s*\d+\s*$", re.I | re.M)
_PAGE_LINK = re.compile(
    r"^(?:[（(]?(?:接上|承上|续上|上接|紧接上|接前)(?:一)?页|[（(]续[）)]|"
    r"(?:附?表|图)\s*[\d一二三四五六七八九十.－-]*\s*[（(]续(?:表)?[）)]|续表|步骤\s*[（(]?\d)"
)
_PAGE_HEADING = re.compile(r"^(?:\[[^\]\n]{1,60}\]\s*\n)?\s*#{0,6}\s*")
_CONCLUSION = re.compile(r"^(?:因此|所以|故|结论|答[：:]|得出|从而)")
_GENERAL_EXAMPLE_ANCHOR_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:例题?|习题|计算题|思考题|题目|问题|定理|命题|引理|Example|第[ \t]*\d{1,3}[ \t]*[题小题]|\d{1,3}[ \t]*[.、．)）](?!\d))",
    re.I,
)
_GENERAL_SECTION_BOUNDARY_RE = re.compile(
    r"^(?:#{1,3}\s+|第[一二三四五六七八九十百0-9]+[章节讲篇部分]\b|(?:chapter|section|part)\s+\d+\b)",
    re.I,
)


def _expand_worked_example_continuations(
    all_rows: list[Any],
    selected_rows: list[Any],
    *,
    filename: str,
    outline_nodes: list[dict[str, Any]] | None,
    available_chars: int,
    available_chunks: int,
    chunk_char_cap: int = 1800,
) -> list[Any]:
    """Pull at most 1 immediate contiguous continuation chunk when a selected chunk starts an example/question."""
    if not selected_rows or not all_rows or available_chunks <= 0 or available_chars <= 0:
        return selected_rows
    pos_by_id = {r["id"]: idx for idx, r in enumerate(all_rows)}
    selected_ids = {r["id"] for r in selected_rows}
    section_starts = {
        int(n.get("chunk_start") or n.get("ordinal") or 0)
        for n in (outline_nodes or [])
        if int(n.get("chunk_start") or n.get("ordinal") or 0) > 0
    }
    extras: list[Any] = []
    rem_chars = available_chars
    rem_chunks = available_chunks
    for row in selected_rows:
        if rem_chunks <= 0 or rem_chars <= 0:
            break
        idx = pos_by_id.get(row["id"])
        if idx is None or idx + 1 >= len(all_rows):
            continue
        nxt = all_rows[idx + 1]
        if nxt["id"] in selected_ids:
            continue
        if int(nxt["ordinal"] or 0) != int(row["ordinal"] or 0) + 1:
            continue
        row_text = _PAGE_HEADING.sub("", str(row["text"] or "").strip(), count=1)
        if not _GENERAL_EXAMPLE_ANCHOR_RE.search(row_text):
            continue
        nxt_raw = str(nxt["text"] or "").strip()
        if not nxt_raw:
            continue
        nxt_ord = int(nxt["ordinal"] or 0)
        if nxt_ord in section_starts:
            continue
        if _GENERAL_SECTION_BOUNDARY_RE.match(nxt_raw):
            continue
        nxt_head = _PAGE_HEADING.sub("", nxt_raw, count=1)
        if _CONTENTS_PAGE.search(nxt_head):
            continue
        if not (_PAGE_LINK.match(nxt_head) or _CONTINUATION.match(nxt_head)):
            continue
        loc = _format_locator(nxt["locator_json"])
        cost = len(f"[S999] {filename} ({loc}):\n") + len(nxt_raw[:chunk_char_cap]) + 2
        if cost > rem_chars:
            continue
        selected_ids.add(nxt["id"])
        extras.append(nxt)
        rem_chars -= cost
        rem_chunks -= 1
    if not extras:
        return selected_rows
    return sorted([*selected_rows, *extras], key=lambda r: int(r["ordinal"] or 0))


_DIRECTORY_LINE = re.compile(r"^(?:目\s*录\s*|contents\s+)?(.{1,100}?)\s*(?:\.{4,}|…{2,})\s*(\d{1,5})\s*$", re.I)


def _chapter_contains(text: str, term: str) -> bool:
    if term not in text:
        return False
    if not term.isascii():
        return True
    return bool(re.search(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])", text))


def _directory_section(rows, headings, topic, outline, semantic):
    """None means no directory hit. An empty list means no trustworthy destination."""
    entries = set()
    body = []
    for row, heading in zip(rows, headings):
        if not _CONTENTS_PAGE.search(heading):
            body.append((row, heading))
        elif "…" in heading or "...." in heading:
            for line in heading.splitlines():
                hit = _DIRECTORY_LINE.fullmatch(line.strip())
                if hit:
                    entries.add((hit[1].strip().casefold(), int(hit[2])))
    title = topic.strip().casefold()
    targets = {page for name, page in entries if name == title}
    if not targets:
        return None
    if len(targets) != 1:
        return []

    # Prefer actual chunk ranges over printed page numbers.
    ranges = set()
    for node in outline:
        if str(node.get("title") or "").strip().casefold() == title:
            start = int(node.get("chunk_start") or node.get("ordinal") or 0)
            if start:
                ranges.add((start, int(node.get("chunk_end") or start)))
    if len(ranges) > 1:
        return []
    if ranges:
        start, end = ranges.pop()
        section = [r for r, _ in body if start <= r["ordinal"] <= end]
        if section:
            return section

    pages = {}
    starts = {}
    for row, heading in body:
        try:
            loc = json.loads(row["locator_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(loc, dict) or loc.get("kind") not in ("pdf", "parsed"):
            continue
        page = loc.get("page")
        if type(page) is not int or page < 1:
            continue
        pages.setdefault(page, []).append(row)
        label = re.split(r"[。；：:\n]", heading, maxsplit=1)[0].strip().casefold()
        starts.setdefault(label, set()).add(page)

    # Infer an offset only from distinct, unambiguous matching headings.
    anchors = {(printed, next(iter(starts[name]))) for name, printed in entries
               if name != title and len(starts.get(name, ())) == 1}
    offsets = {actual - printed for printed, actual in anchors}
    printed = targets.pop()
    if anchors:
        if len(offsets) != 1 or len(anchors) < 2:
            return []
        return pages.get(printed + offsets.pop(), [])

    # An uncalibrated printed number alone is unsafe. Require agreement with
    # the unique best body passage from the existing query, without re-embedding.
    target = pages.get(printed, [])
    best = nlargest(2, (r for r, _ in body if r["id"] in semantic), key=lambda r: semantic[r["id"]])
    if not best or best[0] not in target:
        return []
    if len(best) == 2 and semantic[best[0]["id"]] == semantic[best[1]["id"]]:
        return []
    return target



def _chapter_rows(
    rows: list[Any], ranked: list[Any], topic: str, query: str, limit: int, available: int,
    filename: str, gaps: list[str], *, concepts: list[str], outline: list[dict[str, Any]], required: bool = False,
    semantic: dict[str, float] | None = None, instruction: str = "",
) -> list[Any]:
    """Prefer precise headings and keep a worked example together in reading order."""
    ascii_terms, cjk_terms, _ = _extract_query_terms(query)
    terms = set(ascii_terms + cjk_terms)
    texts = [str(r["text"]).strip() for r in rows]
    positions = {r["id"]: i for i, r in enumerate(rows)}

    headings = [_PAGE_HEADING.sub("", text, count=1) for text in texts]
    # Rank normalized headings, but send the original text untouched.
    phrases = {topic.lower(), *(c.lower() for c in concepts if len(c.strip()) >= 3)}
    common = set()
    if len(phrases) > 1 and len(rows) >= 4:
        lowered = [text.lower() for text in texts]
        counts = {p: sum(p in text for text in lowered) for p in phrases}
        if any(0 < n < len(rows) / 2 for n in counts.values()):
            common = {p for p, n in counts.items() if n >= len(rows) / 2}
    specific = phrases - common
    if common:
        # A slide may use the shared course keyword and a distinctive goal
        # (e.g. a subtopic) instead of repeating a full concept verbatim.
        specific.update(t for t in terms if not any(t in p for p in common)
                        and 0 < sum(t in text for text in lowered) < len(rows) / 2)
    ranges = []
    for node in outline:
        if any(_chapter_contains(str(node.get("title") or "").lower(), phrase) for phrase in phrases):
            first = int(node.get("chunk_start") or node.get("ordinal") or 0)
            if first:
                ranges.append((first, int(node.get("chunk_end") or first)))

    # Only terms actually supplied by the chapter can supply an alias.
    subject = query.removesuffix(instruction).strip()
    abbreviations = {m.group().lower() for m in re.finditer(
        r"(?<![A-Za-z0-9_])[A-Z]{2,12}(?![A-Za-z0-9_])", subject
    )}
    standalone = re.compile(r"(?<!\w)" + re.escape(topic.lower()) + r"(?!\w)") if abbreviations else None

    # A shared acronym is not evidence of a shared meaning. Prefer the
    # expansion or chapter concepts that occur alongside it.
    context = specific - abbreviations
    section_starts = {int(n.get("chunk_start") or n.get("ordinal") or 0) for n in outline}
    section_terms = set()
    if abbreviations and ranges:
        for node in outline:
            label = str(node.get("title") or "").lower()
            if any(_chapter_contains(label, token) for token in abbreviations):
                section_terms.update(t for t in ascii_terms if _chapter_contains(label, t))

    def strength(row):
        text = texts[positions[row["id"]]].lower()
        # A term starting the heading is more specific than the same substring
        # embedded in another name. Keep hybrid order for equal-strength hits.
        title = re.sub(r"^[#\s\d.、]+", "", text)
        heading = title.partition("\n")[0]
        if section_terms and any(lo <= row["ordinal"] <= hi for lo, hi in ranges):
            # Keep other named parts of the same lesson alongside its acronym.
            if any(_chapter_contains(heading, t) for t in context) or any(
                _chapter_contains(heading, t) and (heading.startswith(t) or any(g in heading for g in cjk_terms))
                for t in section_terms
            ):
                return 6
        if standalone and standalone.search(title):
            return 6
        if any(_chapter_contains(text, token) for token in abbreviations):
            if any(_chapter_contains(text, phrase) for phrase in context):
                return 6
            return 5 if any(title.startswith(t) and _chapter_contains(title, t) for t in abbreviations) else 4
        if any(_chapter_contains(text, p) for p in specific):
            return 4
        if any(lo <= row["ordinal"] <= hi for lo, hi in ranges) or any(_chapter_contains(text, p) for p in common):
            return 3
        if any(title.startswith(t) and _chapter_contains(title, t) for t in terms):
            return 2
        return 1 if any(_chapter_contains(text, t) for t in terms) else 0

    ranked = [r for r in (rows if required else ranked)
              if not _CONTENTS_PAGE.search(headings[positions[r["id"]]])]
    scores = {r["id"]: strength(r) for r in ranked}
    if not required and max(scores.values(), default=0) < 4:
        section = _directory_section(rows, headings, topic, outline, semantic or {})
        if section == []:
            # Ambiguous navigation must neither erase supported body hits nor
            # admit the arbitrary top three semantic neighbours.
            def supported(row):
                text = texts[positions[row["id"]]].lower()
                hits = [t for t in terms if _chapter_contains(text, t)]
                return any(t in ascii_terms or len(t) >= 3 for t in hits) or len(hits) >= 2

            section = [r for r in ranked if supported(r)]
        if section is not None:
            ranked = section
            scores = {r["id"]: 4 for r in section}
    ordered = sorted(ranked, key=lambda r: scores[r["id"]], reverse=True)
    if not ordered:
        return []
    peak = scores[ordered[0]["id"]]
    if required:
        candidates = ordered
    elif peak >= 2:
        candidates = [r for r in ordered if scores[r["id"]] == peak]
    else:
        candidates = ordered[:3]

    def continues(index: int) -> bool:
        if index and rows[index]["ordinal"] != rows[index - 1]["ordinal"] + 1:
            return False
        if rows[index]["ordinal"] in section_starts or _CONTENTS_PAGE.search(headings[index]):
            return False
        if _PAGE_LINK.match(headings[index]) or _CONTINUATION.match(headings[index]):
            return True
        # Pair adjacent numbered questions with their own answer, even if
        # the solution never repeats the abbreviation from the question.
        line = headings[index].partition("\n")[0]
        # Do not expand weak fallback neighbours into unrelated exam pairs.
        if (index and max(scores.get(rows[j]["id"], 0) for j in (index - 1, index)) >= 4
                and re.search(r"答案|解析|详析|解答|评分细则", line)):
            previous = headings[index - 1].partition("\n")[0]
            number = _QUESTION_ANCHOR_INLINE_RE.search(line)
            question = _QUESTION_ANCHOR_INLINE_RE.search(previous)
            return bool(number and question and number[1] == question[1]
                        and line[:number.start()].strip() == previous[:question.start()].strip())
        return False

    chosen = set()
    seen = set()
    for row in candidates:
        i = positions[row["id"]]
        if i in chosen or texts[i] in seen:
            continue
        start = end = i
        while start > max(0, i - 5) and continues(start):
            if _CONCLUSION.match(headings[start - 1]) or _CONTENTS_PAGE.search(headings[start - 1]):
                break
            start -= 1
        if i + 1 < len(rows) and continues(i + 1):
            while end + 1 < min(len(rows), start + 7) and not _CONCLUSION.match(headings[end]):
                if not continues(end + 1) or _EXAMPLE_START.match(headings[end + 1]):
                    break
                end += 1
        group = [j for j in range(start, end + 1) if j not in chosen and texts[j] not in seen]
        cost = sum(len(texts[j]) + len(filename) + len(_format_locator(rows[j]["locator_json"])) + 20
                   for j in group)
        if len(chosen) + len(group) > limit or cost > available:
            gaps.append(f"《{filename}》{_format_locator(row['locator_json'])} 超出本章预算，未完整纳入。")
            continue
        chosen.update(group)
        seen.update(texts[j] for j in group)
        available -= cost
    return [rows[j] for j in sorted(chosen)]


def _chapter_files(
    entries: list[dict[str, Any]], topic: str, query: str, outlines: dict[str, list[dict[str, Any]]],
    semantic: dict[str, float], required: bool, instruction: str, concepts: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Compare the best passage per file, so sheer document length buys no quota."""
    ascii_terms, cjk_terms, _ = _extract_query_terms(query)
    terms = set(ascii_terms + cjk_terms)

    def score(text):
        value = text.lower()
        hits = [t for t in terms if _chapter_contains(value, t)]
        if _chapter_contains(value, topic.lower()):
            return 8 + sum(map(len, hits))
        # One overlapping CJK bigram is weak evidence for a longer subject.
        if len(hits) == 1 and len(hits[0]) == 2 and hits[0] in cjk_terms and hits[0] not in concepts:
            return 0
        return sum(map(len, hits))

    words, grams, _ = _extract_query_terms(instruction)
    anchors = tuple(t for t in words + grams if t not in topic.lower())
    for entry in entries:
        entry["mentioned"] = entry["filename"] in instruction or any(
            r["text"].lstrip().lower().startswith(anchors) for r in entry["all_rows"]
        )
        rows = entry["all_rows"]
        headings = [n.get("title") or "" for n in outlines.get(entry["id"], [])]
        entry["match"] = max(score(entry["filename"]), max(map(score, headings), default=0),
                             max(score(r["text"]) for r in rows))
        entry["similarity"] = max((semantic.get(r["id"], 0) for r in rows), default=0)
    ranked = sorted(entries, key=lambda e: (e["match"], e["similarity"]), reverse=True)
    if required:
        # Consume small required files first so unused space flows to long textbooks.
        return sorted(ranked, key=lambda e: e["total_chars"])
    if not ranked:
        return []
    # Generic numbered headings carry no topic. Otherwise a zero-match query
    # must not inject a document simply because it ranked first.
    if not ranked[0]["match"] and re.fullmatch(r"第[一二三四五六七八九十百0-9]+章", topic):
        return ranked[:1]
    threshold = max(1, ranked[0]["match"] * 0.3)
    selected = [e for e in ranked if e["mentioned"] or e["match"] >= threshold]
    # A paraphrase can win the vector search yet miss the lexical file cutoff.
    # Only rescue a clear local BGE leader, never a list of nearest neighbours.
    leaders = nlargest(2, semantic, key=semantic.__getitem__)
    if not leaders or semantic[leaders[0]] < 0.60:
        return selected
    best = leaders[0]
    if len(leaders) == 2 and semantic[best] == semantic[leaders[1]]:
        return selected
    for entry in ranked:
        if entry["similarity"] != semantic[best] or entry in selected:
            continue
        rows = entry["all_rows"]
        leader = next(r for r in rows if r["id"] == best)
        if _CONTENTS_PAGE.search(_PAGE_HEADING.sub("", leader["text"].strip(), count=1)):
            break
        # With no lexical file at all, require independent topic support in
        # the same source's runner-up. A weak overlap alone remains a gap.
        supported = not selected and len(leaders) == 2 and semantic[leaders[1]] >= 0.55 and any(
            r["id"] == leaders[1] and any(g in r["text"] and g in topic for g in cjk_terms)
            for r in rows
        )
        if score(leader["text"]) or supported:
            selected.append(dict(entry, semantic_leader=best))
        break
    return selected


def collect_course_evidence(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    source_ids: list[str] | None = None,
    confirmed_sources: ConfirmedSources | None = None,
    chapter_topic: str = "",
    chapter_concepts: list[str] | None = None,
    required_sources: bool = False,
    conversation_ids: list[str] | None = None,
    requested_difficulty: ForgeDifficulty | None = None,
    allow_empty_evidence: bool = False,
    max_chunks: int = 36,
    max_messages: int = 24,
    query_hint: str | None = None,
    coverage_hint: str = "",
    max_chars: int | None = None,
    context_window: int | None = None,
    follow_source: bool = False,
    max_output_tokens: int = 0,
    budget: GroundingBudget | None = None,
    cached_embeddings_only: bool = False,
    preview_trace: Any = None,
    grounding_strategy: str | None = None,
    routed_scope: Any = None,
    scope_hint: str | None = None,
    exam_selection: bool = False,
    required_source_ids: list[str] | None = None,
) -> CourseEvidenceBundle:
    """Load strictly course-scoped indexed source chunks and/or conversation messages.

    Supports precomputed or dynamic context-window budgeting, lossless short-doc retention,
    small-exam + large-answer PDF question-anchor pairing, and transparent coverage metadata.
    Raises 400 (forge_grounding_required) when a course has neither indexed source
    chunks nor conversation messages, preventing empty-air hallucination.
    """
    nb = _ensure_notebook(conn, notebook_id)
    effective_diff, daily_limit = resolve_forge_difficulty(
        conn, notebook_id, requested_difficulty
    )

    if budget is not None:
        effective_max_chunks = max(1, int(budget.max_chunks))
        effective_max_chars = max(500, int(budget.max_chars))
        enforce_char_budget = True
        resolved_ctx_window: int | None = budget.context_window
    elif context_window is not None and int(context_window) > 0:
        resolved_budget = resolve_grounding_budget(
            max_chunks,
            max_chars if max_chars is not None else 16000,
            context_window=int(context_window),
            max_output_tokens=max_output_tokens,
            follow_source=follow_source,
        )
        effective_max_chunks = resolved_budget.max_chunks
        effective_max_chars = resolved_budget.max_chars
        enforce_char_budget = True
        resolved_ctx_window = resolved_budget.context_window
    else:
        effective_max_chunks = max(1, int(max_chunks))
        effective_max_chars = int(max_chars) if max_chars is not None else 0
        enforce_char_budget = max_chars is not None
        resolved_ctx_window = None

    source_ids_explicit = source_ids is not None
    conv_ids_explicit = conversation_ids is not None
    clean_source_ids = list(
        dict.fromkeys(s.strip() for s in (source_ids or []) if s and s.strip())
    )
    clean_conv_ids = list(
        dict.fromkeys(c.strip() for c in (conversation_ids or []) if c and c.strip())
    )
    if confirmed_sources is not None and (
        not source_ids_explicit or clean_conv_ids or set(clean_source_ids) != confirmed_sources.keys()
    ):
        raise WorkspaceError(409, "batch_retry_scope_changed", "资料范围已变更，本项未发送。请重新预览并确认重试。")
    if max(len(clean_source_ids), len(clean_conv_ids)) > _MAX_GROUNDING_ID_LIST:
        raise WorkspaceError(422, "invalid_input", f"资料或对话最多各选 {_MAX_GROUNDING_ID_LIST} 项，请缩小范围。")

    # Load conversation messages first so we know the exact conversation reserve (0 when empty!).
    conv_excerpts: list[GroundedConversationExcerpt] = []
    used_conv_ids: list[str] = []
    seen_convs: set[str] = set()

    if conv_ids_explicit:
        if clean_conv_ids:
            placeholders = ",".join("?" for _ in clean_conv_ids)
            msg_rows = conn.execute(
                f"""
                SELECT m.conversation_id, c.title, m.role, m.content_json
                FROM messages m
                JOIN conversations c ON c.id = m.conversation_id
                WHERE c.notebook_id = ? AND m.conversation_id IN ({placeholders})
                  AND m.role IN ('user', 'assistant')
                ORDER BY m.created_at DESC
                LIMIT ?
                """,
                (notebook_id, *clean_conv_ids, max_messages),
            ).fetchall()
        else:
            msg_rows = []
    elif not source_ids_explicit:
        msg_rows = conn.execute(
            """
            SELECT m.conversation_id, c.title, m.role, m.content_json
            FROM messages m
            JOIN conversations c ON c.id = m.conversation_id
            WHERE c.notebook_id = ? AND m.role IN ('user', 'assistant')
            ORDER BY m.created_at DESC
            LIMIT ?
            """,
            (notebook_id, max_messages),
        ).fetchall()
    else:
        msg_rows = []

    for mrow in reversed(msg_rows):
        content = _extract_message_text(mrow["content_json"])
        if not content:
            continue
        cid = str(mrow["conversation_id"])
        if cid not in seen_convs:
            seen_convs.add(cid)
            used_conv_ids.append(cid)
        conv_excerpts.append(
            GroundedConversationExcerpt(
                conversation_id=cid,
                title=str(mrow["title"] or "未命名会话"),
                role=str(mrow["role"]),
                content=content[:800],
            )
        )

    if clean_conv_ids and len(seen_convs) != len(clean_conv_ids):
        raise WorkspaceError(
            400, "forge_sources_unavailable",
            f"已读取所选对话 {len(seen_convs)}/{len(clean_conv_ids)} 个，请重新选择有内容的本课对话或缩小范围。",
        )

    # Selecting only conversations must not implicitly include the course files.
    src_rows = ready_forge_sources(
        conn, notebook_id,
        clean_source_ids if source_ids_explicit or conv_ids_explicit else None,
        limit=-1 if source_ids_explicit else 20,
        confirmed_sources=confirmed_sources,
    )

    chunks: list[GroundedChunk] = []
    used_source_ids: list[str] = []
    used_source_names: list[str] = []
    seen_sources: set[str] = set()
    source_entries: list[dict[str, Any]] = []
    for srow in src_rows:
        sid = str(srow["id"])
        fname = str(srow["filename"])
        ver = int(srow["version"])
        kind = str(srow["kind"] or "")
        size_bytes = int(srow["size"] or 0)
        all_chunk_rows: list[Any] = list(conn.execute(
            """
            SELECT id, ordinal, text, locator_json, source_version
            FROM source_chunks
            WHERE notebook_id = ? AND source_id = ? AND source_version = ?
              AND index_version = ?
            ORDER BY ordinal ASC
            """,
            (notebook_id, sid, ver, INDEX_VERSION),
        ).fetchall())
        total_chars = sum(len(str(r["text"] or "").strip()) for r in all_chunk_rows)
        if not total_chars:
            if source_ids_explicit:
                raise WorkspaceError(400, "forge_sources_unavailable", "所选资料缺少正文，请重建索引或重新选择。")
            continue
        full_preview = "\n".join(str(r["text"] or "").strip() for r in all_chunk_rows[:12])
        # Relaxed short-doc protection: protect 3,000-8,000 char PDF/text exams (up to 16 chunks)
        # so overlapping PDF chunking never drops a short exam paper into lossy sampling.
        is_short_doc = (
            (kind in ("markdown", "text") and size_bytes <= 32_000 and total_chars <= 8_000)
            or (total_chars <= 8_000 and len(all_chunk_rows) <= 16)
        )
        is_exam_file = _detect_exam_blueprint_source(
            fname, full_preview, bool(srow["forge_provenance_json"])
        )
        source_entries.append({
            "id": sid,
            "filename": fname,
            "all_rows": all_chunk_rows,
            "is_short_doc": is_short_doc,
            "is_exam_file": is_exam_file,
            "generated": bool(srow["forge_provenance_json"]),
            "is_answer_key": False,
            "full_preview": full_preview,
            "total_chars": total_chars,
        })

    source_versions = {str(row["id"]): int(row["version"]) for row in src_rows}
    originals = source_entries.copy()
    required_ids = set(required_source_ids or [])
    if required_ids - set(clean_source_ids):
        raise WorkspaceError(422, "invalid_scope", "必读资料必须包含在勾选范围内。")
    large_ids = [str(e["id"]) for e in source_entries if grounding_strategy or chapter_topic or not e["is_short_doc"]]
    outlines_by_source = _load_usable_source_outlines(conn, notebook_id, large_ids)
    reference_ids = exam_reference_ids(source_entries, outlines_by_source) if exam_selection else set()
    reference_outlines = {sid: outlines_by_source.get(sid) for sid in reference_ids}
    references = [e for e in source_entries if e["id"] in reference_ids]
    scope = routed_scope
    if scope is None and grounding_strategy in ("local_scope", "llm_outline"):
        instruction = scope_hint if scope_hint is not None else coverage_hint or query_hint or ""
        scope = route_scope([e for e in source_entries if e["id"] not in reference_ids],
                            outlines_by_source, instruction)
    if scope and scope.mode != "strict_scope" and allow_empty_evidence and not source_entries and not clean_conv_ids:
        # An explicitly source-free batch can use chapter names as generation prompts.
        scope = None
    if scope:
        # Never inject unfiltered history or the original document outline into a limited generation.
        source_entries = list(scope.entries) + references
        if not scope.entries and references and not scope.gaps:
            scope.gaps.append("仅有结构参考，未找到限定范围的命题依据。")
        outlines_by_source = {}
        conv_excerpts, used_conv_ids = [], []
        if clean_conv_ids:
            scope.gaps.append("选定对话无法按章节限域，请取消对话或更改范围。")
        if required_sources:
            required_ids.update(e["id"] for e in originals)
    semantic_scores = {} if scope else _compute_optional_semantic_scores(
        conn, notebook_id, large_ids, query_hint, cache_only=cached_embeddings_only,
    )

    for entry in source_entries:
        sid = str(entry["id"])
        entry["is_answer_key"] = _detect_answer_key_source(
            str(entry["filename"]),
            str(entry["full_preview"]),
            reference_outlines.get(sid) or outlines_by_source.get(sid),
        )

    # Priority order: short exam sheet first, then other short docs, then large exam / answer docs,
    # then other large docs (shorter large docs first under char budgeting so leftover quota flows cleanly).
    source_entries.sort(
        key=lambda e: (
            0 if (e["is_short_doc"] and e["is_exam_file"] and not e["is_answer_key"]) else
            1 if e["is_short_doc"] else
            2 if e["is_exam_file"] else
            3,
            int(e["total_chars"]) if (enforce_char_budget and not chapter_topic and not e["is_short_doc"] and not e["is_exam_file"]) else 0,
        )
    )

    if scope and references:
        # Preserve the order of routed evidence. Keep short originals intact
        # and reserve space for the matching contiguous answer fragments.
        source_entries = [e for e in references if not e["is_answer_key"]] + list(scope.entries) + [
            e for e in references if e["is_answer_key"]]
    elif routed_scope:
        source_entries = list(routed_scope.entries)
    elif scope:
        source_entries.sort(key=lambda e: e["prerequisite"])
    no_topic_match = bool(scope and not source_entries)
    if chapter_topic:
        source_entries = _chapter_files(source_entries, chapter_topic, query_hint or "",
                                        outlines_by_source, semantic_scores or {}, required_sources, coverage_hint,
                                        tuple(chapter_concepts or []))
        no_topic_match = bool(src_rows) and not source_entries
        for entry in source_entries:
            entry["is_short_doc"] = False  # rank short slides too, using one shared budget

    outline_digest_lines: list[str] = []
    for entry in source_entries:
        if "semantic_leader" in entry:
            continue
        sid = str(entry["id"])
        onodes = outlines_by_source.get(sid)
        if not onodes:
            continue
        top = [str(n.get("title") or "").strip() for n in onodes if int(n.get("level") or 2) == 1]
        picked_titles = top[:24] if len(top) >= 3 else [str(n.get("title") or "").strip() for n in onodes[:18]]
        picked_titles = [t for t in picked_titles if t]
        if picked_titles:
            outline_digest_lines.append(f"- {entry['filename']}：{' / '.join(picked_titles)}")
    digest_limit = 1800
    if grounding_strategy:
        digest_limit = min(18000, int(effective_max_chars * .14), (budget.token_limit // 10
                           if budget and budget.token_limit else effective_max_chars))
        # Local matching uses complete outlines. Fairly abbreviate only the transmitted copy.
        width = max(0, digest_limit // max(1, len(outline_digest_lines)) - 1)
        outline_digest_lines = [line[:width] for line in outline_digest_lines]
    outline_digest = "\n".join(outline_digest_lines)

    # Compute exact remaining character budget for chunks (reclaiming 100% of unused conversation quota)
    if enforce_char_budget:
        conv_actual_len = 0
        if conv_excerpts:
            conv_actual_len = 24 + sum(len(m.title) + len(m.content) + 28 for m in conv_excerpts)
        conv_reserve = min(int(effective_max_chars * 0.22), conv_actual_len) if conv_actual_len > 0 else 0
        outline_overhead = (
            min(len(outline_digest) if grounding_strategy else 1800, digest_limit, int(effective_max_chars * 0.14)) + 32 if outline_digest else 0
        )
        # Keep small buffer for section headers & optional pairing notice
        chunk_char_budget_total = max(500, effective_max_chars - conv_reserve - outline_overhead - 200)
    else:
        chunk_char_budget_total = 0

    # Detect paired short question sheet(s) + large answer-key PDF(s)
    paired_exam_q_nums: set[int] = set()
    paired_exam_sections: set[str] = set()
    if len(source_entries) >= 2:
        has_large_answer_key = any(not e["is_short_doc"] and e["is_answer_key"] for e in source_entries)
        if has_large_answer_key:
            for e in source_entries:
                if e["is_short_doc"] and not e["is_answer_key"]:
                    full_short_text = "\n".join(str(r["text"] or "").strip() for r in e["all_rows"])
                    q_nums, sec_tags = _extract_question_anchors(full_short_text)
                    if e["is_exam_file"] or len(q_nums) >= 2 or len(sec_tags) >= 1:
                        paired_exam_q_nums.update(q_nums)
                        paired_exam_sections.update(sec_tags)

    # Under explicit character budgeting (non-chapter mode), decouple short-chunk corpora
    # (e.g. slide-per-chunk PPTX) from nominal chunk counts while strictly enforcing char budget.
    chunk_guard = (
        (effective_max_chunks if budget and budget.token_limit else min(600, max(effective_max_chunks, effective_max_chars // 150)))
        if (enforce_char_budget and not chapter_topic)
        else effective_max_chunks
    )

    large_entries = [e for e in source_entries if not e["is_short_doc"]]
    large_count = len(large_entries)
    short_chunk_total = sum(len(e["all_rows"]) for e in source_entries if e["is_short_doc"])
    remaining_for_large = max(1, chunk_guard - short_chunk_total) if large_count else 0

    has_past_exam = False
    past_exam_parts_by_src: dict[str, list[str]] = {}
    past_exam_chars_by_src: dict[str, int] = {}
    exam_source_ids: set[str] = set()
    included_chars_by_src: dict[str, int] = {str(e["id"]): 0 for e in source_entries}
    included_chunks_by_src: dict[str, int] = {str(e["id"]): 0 for e in source_entries}
    used_render_chars = 0
    pairing_note = ""

    chapter_gaps = list(scope.gaps) if scope else []
    # The optional passage comes last and uses only leftover chapter space.
    remaining_large_sources = sum("semantic_leader" not in e for e in large_entries)
    for entry in source_entries:
        sid = str(entry["id"])
        fname = str(entry["filename"])
        all_chunk_rows = entry["all_rows"]
        is_short_doc = bool(entry["is_short_doc"])
        is_exam_file = bool(entry["is_exam_file"])
        is_answer_key = bool(entry["is_answer_key"])
        source_char_limit = chunk_char_budget_total

        # Answer-key PDFs (even if filename contains '期末'/'真题') must NOT pollute exam_source_ids
        # or past_exam_excerpt, avoiding false truncation and duplicate injection of a full short exam.
        is_non_answer_exam = is_exam_file and not is_answer_key
        if is_non_answer_exam:
            has_past_exam = True
            exam_source_ids.add(sid)

        if is_short_doc:
            # Preserve short docs first without lossy sampling, while still honoring real total budget below
            chunk_rows = list(all_chunk_rows)
            chunk_char_cap = 8000
        else:
            rem_chunks_now = max(0, chunk_guard - len(chunks))
            if rem_chunks_now <= 0:
                chunk_rows = []
            else:
                rem_chars_now = (
                    max(0, chunk_char_budget_total - used_render_chars)
                    if enforce_char_budget
                    else 0
                )
                per_this_char_budget = (
                    max(0, rem_chars_now // max(1, remaining_large_sources))
                    if enforce_char_budget
                    else 0
                )
                if scope and enforce_char_budget and scope.prerequisite_ids:
                    if entry.get("prerequisite"):
                        per_this_char_budget = min(per_this_char_budget,
                            int(.20 * chunk_char_budget_total) // len(scope.prerequisite_ids))
                    else:
                        per_this_char_budget = max(0, (int(.80 * chunk_char_budget_total) - used_render_chars)
                                                   // max(1, remaining_large_sources-len(scope.prerequisite_ids)))
                if scope and enforce_char_budget and not per_this_char_budget:
                    remaining_large_sources = max(0, remaining_large_sources - 1)
                    continue
                if enforce_char_budget and not chapter_topic and per_this_char_budget > 0:
                    avg_chunk_text = sum(
                        min(1800, len(str(r["text"] or "").strip())) for r in all_chunk_rows
                    ) / max(1, len(all_chunk_rows))
                    avg_chunk_render = max(120.0, avg_chunk_text + len(fname) + 28.0)
                    char_driven_per_src = max(1, int(math.ceil(per_this_char_budget / avg_chunk_render)))
                    max_for_this_src = max(1, rem_chunks_now - max(0, remaining_large_sources - 1))
                    per_this_large = min(max_for_this_src, char_driven_per_src)
                    source_char_limit = min(chunk_char_budget_total, used_render_chars + per_this_char_budget)
                else:
                    max_for_this_src = rem_chunks_now
                    per_this_large = max(1, rem_chunks_now // max(1, remaining_large_sources))
                # Check if the ENTIRE large document fits cleanly inside remaining chunk & char budget
                full_entry_render_cost = sum(
                    len(str(r["text"] or "").strip()[:1800]) + len(fname) + 24
                    for r in all_chunk_rows
                )
                fits_all = len(all_chunk_rows) <= per_this_large and (
                    not enforce_char_budget or full_entry_render_cost <= per_this_char_budget
                )
                paired_rows = None
                if not fits_all and is_answer_key and (paired_exam_q_nums or paired_exam_sections):
                    paired_rows = _select_paired_answer_chunks(
                        all_chunk_rows,
                        exam_q_nums=paired_exam_q_nums,
                        exam_sections=paired_exam_sections,
                        max_chunks=per_this_large,
                        max_chars=per_this_char_budget,
                        filename=fname,
                        chunk_char_cap=1800,
                    )
                    if paired_rows is not None:
                        pairing_note = (
                            "【原卷与答案解析对齐提示】答案/解析资料超出当前模型单次输入预算，"
                            "系统已按原卷题号与大题锚点优先提取对应连续解析片段（每段均标注来源文件名与页码）。"
                            "请严格按原卷题号逐题对齐答案与解析，切勿错位。"
                        )
                if fits_all and not chapter_topic:
                    chunk_rows = list(all_chunk_rows)
                elif paired_rows is not None and not chapter_topic:
                    # A structural key is never a topic span. Honor its
                    # question anchors before either range sampler.
                    chunk_rows = paired_rows
                elif routed_scope:
                    chunk_rows = all_chunk_rows[:per_this_large]
                elif scope:
                    # The range boundary has already been applied. Lexical re-ranking
                    # here would drop continuation pages without the chapter label.
                    chunk_rows = _select_source_chunks(all_chunk_rows, limit=per_this_large, query_hint=None)
                elif follow_source and len(source_entries) <= 3 and not query_hint:
                    # Follow-source mode: preserve sequential order from the beginning rather than scattered stride
                    chunk_rows = list(all_chunk_rows[:per_this_large])
                else:
                    prioritize = enforce_char_budget and bool(query_hint)
                    if "semantic_leader" in entry:
                        chunk_rows = [r for r in all_chunk_rows if r["id"] == entry["semantic_leader"]]
                    else:
                        select_limit = (
                            len(all_chunk_rows)
                            if chapter_topic
                            else (
                                min(len(all_chunk_rows), max_for_this_src, max(per_this_large + 4, int(math.ceil(per_this_large * 1.25))))
                                if prioritize
                                else per_this_large
                            )
                        )
                        chunk_rows = _select_source_chunks(
                            all_chunk_rows,
                            limit=select_limit,
                            query_hint=query_hint,
                            outline_nodes=outlines_by_source.get(sid),
                            semantic_scores=semantic_scores,
                            prioritize=prioritize,
                            coverage_hint=coverage_hint,
                        )
                    if chapter_topic:
                        if preview_trace is not None:
                            preview_trace.ranked(sid, fname, all_chunk_rows, chunk_rows,
                                                 per_this_large, per_this_char_budget, chunk_char_budget_total)
                        chunk_rows = _chapter_rows(all_chunk_rows, chunk_rows, chapter_topic, query_hint or "",
                                                   per_this_large, per_this_char_budget, fname, chapter_gaps,
                                                   concepts=chapter_concepts or [], outline=outlines_by_source.get(sid, []),
                                                   required=required_sources, semantic=semantic_scores,
                                                   instruction=coverage_hint)
                    elif prioritize:
                        # Reserve later sources' shares. Fit complete hits by relevance
                        # before restoring reading order and assigning citation numbers.
                        source_char_limit = min(chunk_char_budget_total, used_render_chars + per_this_char_budget)
                        available = per_this_char_budget
                        retained = []
                        for row in chunk_rows:
                            loc = _format_locator(row["locator_json"])
                            size = len(str(row["text"] or "").strip()[:1800])
                            cost = len(f"[S{len(chunks) + len(retained) + 1}] {fname} ({loc}):\n") + size + 2
                            if cost <= available:
                                retained.append(row)
                                available -= cost
                            elif not retained:
                                # The existing clipping path can still use the best hit.
                                retained.append(row)
                                break
                        chunk_rows = _expand_worked_example_continuations(
                            all_chunk_rows,
                            sorted(retained, key=lambda row: int(row["ordinal"])),
                            filename=fname,
                            outline_nodes=outlines_by_source.get(sid),
                            available_chars=max(0, available),
                            available_chunks=max(0, max_for_this_src - len(retained)),
                        )
                    elif not chapter_topic and chunk_rows:
                        sel_cost = sum(
                            len(f"[S{len(chunks) + i + 1}] {fname} ({_format_locator(r['locator_json'])}):\n")
                            + len(str(r["text"] or "").strip()[:1800])
                            + 2
                            for i, r in enumerate(chunk_rows)
                        )
                        avail_chars_cont = (
                            max(0, per_this_char_budget - sel_cost) if enforce_char_budget else 999_999
                        )
                        chunk_rows = _expand_worked_example_continuations(
                            all_chunk_rows,
                            chunk_rows,
                            filename=fname,
                            outline_nodes=outlines_by_source.get(sid),
                            available_chars=avail_chars_cont,
                            available_chunks=max(0, max_for_this_src - len(chunk_rows)),
                        )
            remaining_large_sources = max(0, remaining_large_sources - 1)
            # A routed node is a continuous span. Never drop the tail of every
            # interior chunk before applying the overall evidence budget.
            chunk_char_cap = effective_max_chars if chapter_topic or (routed_scope and sid not in reference_ids) else 1800

        if not chunk_rows:
            continue

        for crow in chunk_rows:
            if enforce_char_budget and len(chunks) >= chunk_guard:
                break
            raw_text = str(crow["text"] or "").strip()
            if not raw_text:
                continue
            clipped = raw_text[:chunk_char_cap]
            loc = _format_locator(crow["locator_json"])
            if sid in reference_ids:
                loc += " · 仅供结构参考，不扩大考查范围"
            entry_render_len = len(f"[S{len(chunks) + 1}] {fname} ({loc}):\n{clipped}\n") + 1

            # Honest budget accounting for ALL documents (including multiple short documents):
            # never report 100% coverage when render_prompt_context would truncate them.
            if enforce_char_budget:
                if used_render_chars + entry_render_len > source_char_limit:
                    if source_char_limit - used_render_chars >= 260 and (
                        included_chunks_by_src[sid] == 0 or is_short_doc
                    ):
                        prefix_len = len(f"[S{len(chunks) + 1}] {fname} ({loc}):\n") + 4
                        allow_len = max(0, source_char_limit - used_render_chars - prefix_len)
                        clipped = clipped[:allow_len].rstrip()
                        if not clipped:
                            break
                        entry_render_len = prefix_len + len(clipped)
                    else:
                        break

            if sid not in seen_sources:
                seen_sources.add(sid)
                used_source_ids.append(sid)
                used_source_names.append(fname)

            chunks.append(GroundedChunk(source_id=sid, filename=fname, locator_label=loc, text=clipped,
                                        source_version=source_versions[sid], chunk_id=crow["id"],
                                        prerequisite=entry.get("prerequisite", False)))
            if preview_trace is not None:
                preview_trace.selected.append(crow["id"])
            used_render_chars += entry_render_len
            included_chars_by_src[sid] += len(clipped)
            included_chunks_by_src[sid] += 1

            if is_non_answer_exam and past_exam_chars_by_src.get(sid, 0) < 4500:
                piece = f"[{fname} {loc}]\n{clipped}"
                past_exam_parts_by_src.setdefault(sid, []).append(piece)
                past_exam_chars_by_src[sid] = past_exam_chars_by_src.get(sid, 0) + len(piece)

            if len(chunks) >= chunk_guard and (enforce_char_budget or not is_short_doc):
                break

    missing = [e["filename"] for e in source_entries if e["id"] not in seen_sources]
    if chapter_topic and not required_sources and not chunks and not chapter_gaps:
        no_topic_match = bool(src_rows)
    if chapter_topic and not required_sources and not no_topic_match:
        chapter_gaps.extend(f"《{name}》未能放入本次请求。" for name in missing)
    if chapter_topic and required_sources and missing:
        raise WorkspaceError(400, "book_required_source_missing",
                             "本次空间不足，未能读入指定资料：" + "、".join(missing) + "。请减少指定资料或切换更大窗口。")
    if no_topic_match and not scope:
        chapter_gaps.append("所选资料没有匹配本章的原文。请调整章节要求或指定资料。")
    if not chunks and chapter_gaps and not no_topic_match:
        raise WorkspaceError(400, "book_evidence_too_large", chapter_gaps[0])
    if not no_topic_match and not chunks and not conv_excerpts and (not allow_empty_evidence or clean_source_ids or clean_conv_ids):
        raise WorkspaceError(
            400,
            "forge_grounding_required",
            "Forge 默认依托课程资料生成：请先导入并索引至少 1 份资料，或勾选「自由命题（不限课程资料）」后直接生成。",
        )

    scope_totals = {}
    if scope:
        # Membership is determined before selection and token fitting. A target
        # that lost every chunk to the budget must still trigger a warning.
        for entry in [*scope.entries, *references]:
            chars, count = scope_totals.get(entry["id"], (0, 0))
            scope_totals[entry["id"]] = (chars + entry["total_chars"], count + len(entry["all_rows"]))
        source_entries = originals
    total_available_chars = sum(int(e["total_chars"]) for e in source_entries)
    total_available_chunks = sum(len(e["all_rows"]) for e in source_entries)
    per_source_coverage: list[dict[str, Any]] = []
    for e in source_entries:
        sid = str(e["id"])
        src_total_chars = int(e["total_chars"])
        src_total_chunks = len(e["all_rows"])
        excluded = bool(scope and sid not in scope_totals)
        if scope and not excluded:
            src_total_chars, src_total_chunks = scope_totals[sid]
        src_inc_chars = min(src_total_chars, int(included_chars_by_src.get(sid, 0)))
        src_inc_chunks = int(included_chunks_by_src.get(sid, 0))
        ratio = round(src_inc_chars / src_total_chars, 4) if src_total_chars > 0 else 1.0
        src_truncated = not excluded and (src_inc_chunks < src_total_chunks or src_inc_chars < src_total_chars)
        per_source_coverage.append({
            "scope_excluded": excluded,
            "source_id": sid,
            "title": str(e["filename"]),
            "total_chars": src_total_chars,
            "included_chars": src_inc_chars,
            "total_chunks": src_total_chunks,
            "included_chunks": src_inc_chunks,
            "coverage_ratio": ratio,
            "truncated": src_truncated,
        })

    included_chars = sum(int(item["included_chars"]) for item in per_source_coverage)
    included_chunks = len(chunks)
    truncated = any(bool(item["truncated"]) for item in per_source_coverage)
    cov_by_sid = {str(item["source_id"]): item for item in per_source_coverage}
    past_exam_fully_in_chunks = bool(
        has_past_exam
        and exam_source_ids
        and all(
            not bool(cov_by_sid[sid]["truncated"])
            for sid in exam_source_ids
            if sid in cov_by_sid
        )
    )
    # When dynamic char budget is active, omit non-answer exam sources that are already 100% included
    # in bundle.chunks from past_exam_excerpt so small exams are never double-billed in prompts.
    final_past_exam_parts: list[str] = []
    acc_pe_chars = 0
    for sid, parts_list in past_exam_parts_by_src.items():
        if enforce_char_budget and sid in cov_by_sid and not bool(cov_by_sid[sid]["truncated"]):
            continue
        for piece in parts_list:
            if acc_pe_chars >= 4500:
                break
            final_past_exam_parts.append(piece)
            acc_pe_chars += len(piece)
    reported_budget_chars = effective_max_chars if effective_max_chars > 0 else max(16000, included_chars)

    bundle = CourseEvidenceBundle(
        scope_mode=scope.mode if scope else "balanced",
        parse_warnings=scope.warnings if scope else [],
        prerequisite_ids=frozenset(scope.prerequisite_ids) if scope else frozenset(),
        digest_limit=digest_limit,
        chapter_gaps=chapter_gaps,
        notebook_id=notebook_id,
        notebook_title=str(nb["title"]),
        effective_difficulty=effective_diff,
        flashcard_daily_new_limit=daily_limit,
        source_ids=used_source_ids,
        source_filenames=used_source_names,
        conversation_ids=used_conv_ids,
        chunks=chunks,
        conversation_excerpts=conv_excerpts,
        has_past_exam_hint=has_past_exam,
        past_exam_excerpt="\n\n".join(final_past_exam_parts),
        outline_digest=outline_digest,
        total_available_chars=total_available_chars,
        included_chars=included_chars,
        total_available_chunks=total_available_chunks,
        included_chunks=included_chunks,
        truncated=truncated,
        budget_chars=reported_budget_chars,
        budget_chunks=effective_max_chunks,
        model_context_window=resolved_ctx_window,
        per_source_coverage=per_source_coverage,
        past_exam_fully_in_chunks=past_exam_fully_in_chunks,
        pairing_note=pairing_note,
        free_generation=allow_empty_evidence and not scope,
    )
    if budget:
        bundle = fit_chunks(bundle, budget, preview_trace)
    if scope and bundle.chunks:
        target = [c for c in bundle.chunks if not c.prerequisite and c.source_id not in reference_ids]
        if not target:
            bundle.chapter_gaps.append("目标正文无法装入当前预算，请精简范围。")
        elif scope.mode == "focus_with_prereq":
            used = sum(budget.counter.count(c.text) if budget and budget.token_limit else len(c.text) for c in target)
            cap = budget.token_limit if budget and budget.token_limit else effective_max_chars
            if used < .7 * cap:
                bundle = replace(bundle, scope_note="目标正文未占满七成预算，仅使用匹配内容与相关先修。")
    if references:
        for item in bundle.per_source_coverage:
            if item["source_id"] in reference_ids and not item["included_chunks"]:
                bundle.chapter_gaps.append("参考卷或配对答案无法装入当前预算。")
        if any(e["is_short_doc"] and e["is_exam_file"] and not e["is_answer_key"] and
               sum(len(c.text) for c in bundle.chunks if c.source_id == e["id"]) < e["total_chars"]
               for e in references):
            bundle.chapter_gaps.append("短参考卷无法完整装入当前预算，请减少资料。")
    if required_ids - set(bundle.source_ids):
        bundle.chapter_gaps.append("必读资料与目标范围冲突或超出预算，请调整要求。")
    if grounding_strategy:
        # Immutable, ordered selection shared by every batch. Keep distinct
        # scoped fragments even when they originate in the same chunk.
        bundle = replace(bundle, chunks=tuple(dict.fromkeys(bundle.chunks)))
    return bundle
