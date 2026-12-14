"""Unified learning component scheduler: combines user intent, personalization profile,
and explicit per-turn triggers to decide which rich v3 blocks are enabled and prioritized."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..preferences import ComponentScheduleMode, EffectiveLearningProfile
from .learning import LearningAidRequest, normalize_learning_aid_request

_VISUAL_INTENT_RE = re.compile(
    r"(曲线|图解|画图|示意图|坐标|图像|阶段|均衡|供给|需求|成本|边际|平均|弹性|停产点|"
    r"无差异|预算线|等产量|流程|传导|机制|步骤|推导|结构|框架|关系图|分布|趋势|对比图|"
    r"curve|graph|diagram|chart|plot|flow|equilibrium|stage)",
    re.IGNORECASE,
)

_INTERACTIVE_INTENT_RE = re.compile(
    r"(滑块|动态|模拟|交互|税额|从量税|无谓损失|参数|变动|变化时|移动|平移|灵敏度|"
    r"如果.{0,12}(提高|降低|增加|减少|改变|上升|下降)|当.{0,10}(变化|增大|减小|等于)|"
    r"抛体|简谐|切线|导数变化|simulate|slider|interactive|tax|deadweight|shift)",
    re.IGNORECASE,
)

_TABLE_INTENT_RE = re.compile(
    r"(对比|区别|异同|比较|表格|一览|总结表|列出|分类|数据表|compare|comparison|table|matrix)",
    re.IGNORECASE,
)

_FLASHCARDS_INTENT_RE = re.compile(
    r"(闪卡|抽认卡|记忆卡|背诵|速记|考前背|核心概念|梳理概念|概念清单|术语汇总|flashcard|memorize)",
    re.IGNORECASE,
)

_QUIZ_INTENT_RE = re.compile(
    r"(出题|小测|测验|练习|自测|考考我|刷题|模拟题|真题演练|检验掌握|quiz|test me|practice)",
    re.IGNORECASE,
)

_GLOSSARY_INTENT_RE = re.compile(
    r"(是什么|概念|定义|含义|解释|术语|辨析|理解|原理|机制|what is|define|concept|meaning)",
    re.IGNORECASE,
)

_SIMPLE_LOOKUP_RE = re.compile(
    r"^(请问)?(.{1,12})(是什么|啥意思|怎么读|英文|缩写|全称)[？?]?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ScheduledComponentPlan:
    """Resolved v3 component permissions and assertive prompt hints for one turn."""

    allowed_block_kinds: frozenset[str]
    prioritized_kinds: tuple[str, ...]
    required_kinds: tuple[str, ...]
    prompt_directives: tuple[str, ...]


def _map_visual_pref_to_mode(pref: str) -> ComponentScheduleMode:
    if pref == "proactive":
        return "proactive"
    if pref == "text_first":
        return "manual"
    return "auto"


def schedule_rich_components(
    *,
    question: str,
    learning_profile: EffectiveLearningProfile | None,
    learning_aids: LearningAidRequest | None,
    has_image_citations: bool,
    mode: str = "sources_only",
) -> ScheduledComponentPlan:
    """Resolve allowed v3 block kinds and scheduling priority hints for a single turn.

    Backward compatible with explicit ``learning_aids`` callers while unifying profile-driven
    scheduling so diagrams, interactive labs, tables, glossaries, flashcards, and multi-quizzes
    trigger proactively whenever pedagogically valuable.
    """
    profile = learning_profile or EffectiveLearningProfile()
    normalized = normalize_learning_aid_request(learning_aids)
    requested_aids = frozenset(normalized.requested) if normalized is not None else frozenset()
    auto_aids = frozenset(normalized.auto) if normalized is not None else frozenset()

    # Check if caller explicitly disabled all aids via a non-None empty LearningAidRequest
    explicit_all_disabled = learning_aids is not None and normalized is None

    visual_mode = _map_visual_pref_to_mode(profile.visual_preference)
    interactive_mode = profile.interactive_preference
    flashcards_mode = profile.flashcards_preference
    quiz_mode = profile.quiz_preference

    # If legacy frontend sent chart/quiz in auto/requested, honor that while upgrading to unified modes
    visual_enabled = (
        not explicit_all_disabled
        and (
            "chart" in requested_aids
            or "chart" in auto_aids
            or (not auto_aids and visual_mode in ("auto", "proactive"))
        )
    )
    interactive_enabled = (
        not explicit_all_disabled
        and (
            "interactive" in requested_aids
            or "interactive" in auto_aids
            or "supply_demand" in requested_aids
            or "supply_demand" in auto_aids
            or (
                interactive_mode in ("auto", "proactive")
                and (not auto_aids or "chart" in auto_aids or "chart" in requested_aids)
            )
        )
    )
    flashcards_enabled = (
        not explicit_all_disabled
        and (
            "flashcards" in requested_aids
            or "flashcards" in auto_aids
            or (
                flashcards_mode in ("auto", "proactive")
                and not auto_aids
            )
        )
    )
    quiz_enabled = (
        not explicit_all_disabled
        and (
            "quiz" in requested_aids
            or "quiz" in auto_aids
            or (not auto_aids and quiz_mode in ("auto", "proactive"))
        )
    )

    allowed: set[str] = set()
    if visual_enabled:
        allowed.update({"diagram", "chart", "metric_cards", "data_table"})
    if interactive_enabled:
        allowed.update({"interactive_lab", "data_table", "glossary"})
    if "supply_demand" in requested_aids or "supply_demand" in auto_aids:
        allowed.add("supply_demand")
    if flashcards_enabled:
        allowed.update({"flashcards", "glossary"})
    if quiz_enabled:
        allowed.update({"quiz_set", "quiz"})
    if not explicit_all_disabled and visual_mode in ("auto", "proactive"):
        allowed.add("glossary")
        allowed.add("data_table")
    if has_image_citations and mode != "free":
        allowed.add("source_image")

    q = (question or "").strip()
    is_trivial_lookup = bool(_SIMPLE_LOOKUP_RE.match(q)) and len(q) <= 18
    wants_visual = bool(_VISUAL_INTENT_RE.search(q))
    wants_interactive = bool(_INTERACTIVE_INTENT_RE.search(q))
    wants_table = bool(_TABLE_INTENT_RE.search(q))
    wants_flashcards = bool(_FLASHCARDS_INTENT_RE.search(q))
    wants_quiz = bool(_QUIZ_INTENT_RE.search(q))
    wants_glossary = bool(_GLOSSARY_INTENT_RE.search(q))

    required: list[str] = []
    prioritized: list[str] = []
    directives: list[str] = []

    # 1. Explicit one-shot user requests from the composer menu
    if "chart" in requested_aids and "diagram" in allowed:
        required.append("diagram")
        directives.append(
            "USER EXPLICITLY REQUESTED A VISUAL: include at least one clean 'diagram' (coordinate or flowchart) or 'chart' block inline with the explanation."
        )
    if "interactive" in requested_aids and "interactive_lab" in allowed:
        required.append("interactive_lab")
        directives.append(
            "USER EXPLICITLY REQUESTED AN INTERACTIVE SIMULATION: include a well-parameterized 'interactive_lab' block with sliders/controls, safe math curve expressions, and live derived_metrics."
        )
    if "flashcards" in requested_aids and "flashcards" in allowed:
        required.append("flashcards")
        directives.append(
            "USER EXPLICITLY REQUESTED FLASHCARDS: include a 'flashcards' block with 3 to 6 high-yield front/back study cards."
        )
    if "quiz" in requested_aids and "quiz_set" in allowed:
        required.append("quiz_set")
        directives.append(
            "USER EXPLICITLY REQUESTED A PRACTICE QUIZ: include a 'quiz_set' block with 2 to 4 graded questions (single_choice, true_false, or numeric with tolerance) and explanations."
        )

    # 2. Smart proactive scheduling (solves passive diagram/component invocation!)
    if not is_trivial_lookup:
        if "interactive_lab" in allowed and (
            wants_interactive or (interactive_mode == "proactive" and wants_visual)
        ):
            prioritized.append("interactive_lab")
            directives.append(
                "INTERACTIVE PRIORITY: This question involves parameter shifts, quantitative relationships, or comparative statics. Actively include an 'interactive_lab' block so the student can drag sliders and observe live curve/equilibrium/metric updates."
            )
        elif "diagram" in allowed and (
            visual_mode == "proactive" or wants_visual
        ):
            prioritized.append("diagram")
            directives.append(
                "VISUAL PRIORITY: Actively include a clean textbook-style 'diagram' block (coordinate curve with short_label on every curve, or flowchart) to make the mechanism/structure immediately visible — do NOT omit visuals just to save space when a diagram clarifies the concept."
            )

        if "data_table" in allowed and wants_table:
            prioritized.append("data_table")
            directives.append(
                "TABLE PRIORITY: Include a structured 'data_table' block for clear side-by-side comparison or sortable numerical summary."
            )

        if "glossary" in allowed and (wants_glossary or len(q) >= 16) and interactive_mode != "off":
            prioritized.append("glossary")

        if "flashcards" in allowed and (
            wants_flashcards or flashcards_mode == "proactive"
        ):
            prioritized.append("flashcards")
            directives.append(
                "FLASHCARDS PRIORITY: Append a concise 'flashcards' block (3-5 cards) summarizing the core definitions, distinctions, or memory hooks for quick active recall."
            )

        if "quiz_set" in allowed and (
            wants_quiz
            or quiz_mode == "proactive"
            or profile.closing_followup == "one_question"
        ):
            prioritized.append("quiz_set")
            directives.append(
                "QUIZ PRIORITY: Append a compact 'quiz_set' block (1-3 questions, mixing single_choice / true_false / numeric where fitting) so the student can immediately test mastery and see instant feedback."
            )

    return ScheduledComponentPlan(
        allowed_block_kinds=frozenset(allowed),
        prioritized_kinds=tuple(dict.fromkeys(prioritized)),
        required_kinds=tuple(dict.fromkeys(required)),
        prompt_directives=tuple(directives),
    )
