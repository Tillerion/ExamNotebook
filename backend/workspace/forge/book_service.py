"""V2-6b Interactive Study Book (交互式精讲教材) planning, on-demand compilation, block rewrite & reader-state service."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import json
import logging
import re
import sqlite3
import threading
from typing import Any, Callable, Iterator, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ..common import WorkspaceError, require_notebook
from ..db import WorkspaceStore, utc_now
from ..preferences import (
    build_tutor_and_personalization_instructions,
    resolve_effective_learning_profile,
)
from .execution_plan import assemble_forge_prompt, estimate_text_tokens, profile_output_ceiling
from .quiz_budget import EstimatedCounter, _input_limit, quiz_request, with_quiz_budget
from .flashcard_service import create_flashcard
from .grounding import (
    CONDENSED_TYPESETTING_RULES,
    GroundedChunk,
    collect_course_evidence,
    ready_forge_sources,
    resolve_target_grounding_budget,
)
from .html_bundler import sanitize_source_html
from . import llm_bridge
from .llm_bridge import (
    ForgeRuntimeTarget,
    resolve_forge_provider_runtime,
    try_parse_json_object,
)
from .models import FlashcardCreateRequest, ForgeModelSelectionMixin
from .report_pdf import HandoutStyle, compile_report_pdf

_LOGGER = logging.getLogger(__name__)

BookDepthPreset = Literal["exam_sprint", "standard", "deep"]
BookWidgetMode = Literal["off", "placeholder", "auto"]
BookWritingStyle = Literal[
    "follow_personalization",
    "beginner_vivid",
    "evolution_story",
    "socratic_dialogue",
    "patient_mentor",
    "rigorous_academic",
    "engineering_case",
    "exam_master",
    "dense_handout",
]
BookStatus = Literal["outline_draft", "active", "compiling", "paused_error", "completed"]
ChapterStatus = Literal["pending", "skipped", "compiling", "ready", "failed"]
ChapterPriority = Literal["normal", "focus"]
BookBlockType = Literal[
    "intro",
    "concept",
    "worked_example",
    "checkpoint_quiz",
    "flashcards",
    "looseleaf_ref",
]
BlockRewritePreset = Literal["simplify", "condense", "deepen", "restyle", "custom"]

BOOK_WRITING_STYLE_META: dict[BookWritingStyle, dict[str, str]] = {
    "follow_personalization": {
        "label": "跟随设置",
        "short": "跟随设置",
        "group": "intuitive",
        "hint": "同步学习个性化里的讲解风格、推导深度与背景设定",
        "prompt": "",
    },
    "beginner_vivid": {
        "label": "费曼通俗",
        "short": "费曼通俗",
        "group": "intuitive",
        "hint": "先生活类比再引术语，零基础也能摸得着",
        "prompt": (
            "【写作风格 · 费曼通俗（零基础直觉优先）】默认读者第一次接触本章主题，严禁一上来抛冰冷定义或跳跃公式。"
            "每个核心概念都必须先用贴近日常生活的形象比喻或具象画面建立直觉，把“它到底在干嘛”说成大白话，再自然落回规范术语与公式，读感亲切通透。"
        ),
    },
    "evolution_story": {
        "label": "演进故事",
        "short": "演进故事",
        "group": "intuitive",
        "hint": "按「遇到痛点→前人探索→设计诞生」的时间线娓娓道来",
        "prompt": (
            "【写作风格 · 演进故事（问题驱动叙事）】不要直接把现成结论摆在桌面，而是像科普经典与技术演进史那样写："
            "按「最初遇到了什么棘手痛点 → 最直观的朴素办法为何失灵 → 前人如何一步步逼出今天这套精妙机制」的因果时间线推进，让读者彻底记住设计动机与来龙去脉。"
        ),
    },
    "socratic_dialogue": {
        "label": "苏格拉底",
        "short": "苏格拉底",
        "group": "intuitive",
        "hint": "师徒问答推进，替你问出最容易卡壳的关键追问",
        "prompt": (
            "【写作风格 · 苏格拉底（双人思辨体）】正文以自然流畅的「**问** / **答**」或「**读者追问** / **讲师拆解**」交替推进（穿插必要图表与公式小结）。"
            "由发问方专门替读者提出那些看似基础、实则最容易卡壳或踩坑的关键疑问，回答方借机一针见血拆穿直觉误区并提炼规律，消除长段落阅读疲劳。"
        ),
    },
    "patient_mentor": {
        "label": "循循善诱",
        "short": "循循善诱",
        "group": "mastery",
        "hint": "先抛悬念顺着因果层层推导，彻底打通底层脉络",
        "prompt": (
            "【写作风格 · 循循善诱（名师启发精讲）】像一对一顶级公开课名师授课：每小节先抛引发思考的悬念问题（为什么要这样做？改个前提会怎样？），"
            "顺着严密但温和的逻辑链条层层铺垫、自然推导，辅以清晰反例与小结，让读者知其然更知其所以然，真正融会贯通。"
        ),
    },
    "rigorous_academic": {
        "label": "严谨学术",
        "short": "严谨学术",
        "group": "mastery",
        "hint": "经典大学教材笔法，定义严密、前提与边界清晰",
        "prompt": (
            "【写作风格 · 严谨学术（经典专著精读）】采用经典大学精装教材与学术专著的沉稳笔法：定义精确、符号体系规范、"
            "定理与命题的适用前提、边界约束与推论显式交代，论证环环相扣、零口水话，注重概念之间的形式化联系与理论边界。"
        ),
    },
    "engineering_case": {
        "label": "案例实战",
        "short": "案例实战",
        "group": "mastery",
        "hint": "紧扣真实工程、代码故障或现实案例拆解落地应用",
        "prompt": (
            "【写作风格 · 案例实战（工程/现实场景驱动）】弱化空泛纸面推演，每讲完一个核心原理立刻切入具体的真实工程场景、"
            "代码/系统故障排障、数据实例或现实商业/行业案例，用第一视角拆解「线上怎么用、参数怎么选、违背它会导致什么真实事故」。"
        ),
    },
    "exam_master": {
        "label": "做题大师",
        "short": "做题大师",
        "group": "exam",
        "hint": "开门见山给结论、拿分公式、速判口诀与考场坑点",
        "prompt": (
            "【写作风格 · 做题大师（考场拿分导向）】省去冗长背景寒暄，每小节开头直接亮出核心结论、判定条件、拿分公式与速判口诀。"
            "重点围绕「这道知识点常怎么出题、干扰项爱在哪挖坑、不同题型如何 30 秒速判」组织对比表与典型变式拆解。"
        ),
    },
    "dense_handout": {
        "label": "极简讲义",
        "short": "极简讲义",
        "group": "exam",
        "hint": "高密度提炼核心定义、性质对比与易混辨析，一眼抓全貌",
        "prompt": (
            "【写作风格 · 极简讲义（学霸高密度提纲流）】砍掉一切叙事铺垫与过渡闲话，用极高信息密度组织每小节："
            "精炼给出「核心定义 → 关键性质/公式 → 横向对比表 → 易混点辨析」，结构工整紧凑，让读者考前扫一眼即可迅速抓牢整章骨架。"
        ),
    },
}

BOOK_DEPTH_META: dict[BookDepthPreset, dict[str, Any]] = {
    "exam_sprint": {
        "label": "考前速通版",
        "hint": "约 1,500–2,500 字，提纲挈领直击高频考点与易错辨析，默认关闭互动微件",
        "block_range": "4–7 块",
        "section_range": "2–4 个紧凑正文小节",
        "word_range": "约 1,500–2,500 字",
        "default_widget_mode": "off",
        "estimated_content_tokens": 4500,
        "minutes": 6,
        "prompt": "考前速通版（约 1,500–2,500 字，2–4 个 concept 小节）：省去冗余铺垫，直击高频考点、拿分公式与易错辨析；例题精炼融入对应小节；配 1 块导语（intro）、1 块章末轻测（checkpoint_quiz）与 1 块记忆卡（flashcards）。",
    },
    "standard": {
        "label": "标准精讲版",
        "hint": "约 3,000–5,500 字，概念、图文与典型例题均衡，互动微件按需一键补全",
        "block_range": "6–9 块",
        "section_range": "3–6 个连续正文小节",
        "word_range": "约 3,000–5,500 字",
        "default_widget_mode": "placeholder",
        "estimated_content_tokens": 9000,
        "minutes": 12,
        "prompt": "标准精讲版（推荐，约 3,000–5,500 字，3–6 个 concept 小节）：脉络流畅、图文与典型例题均衡；每小节讲清原理、关键步骤与易错点；配 1 块导语（intro）、1 块章末轻测（checkpoint_quiz）与 1 块记忆卡（flashcards）。",
    },
    "deep": {
        "label": "深度研读版",
        "hint": "按推导分节充分展开（约 5,000–8,500 字），含公式推导、边界辨析与独立互动微件",
        "block_range": "7–11 块",
        "section_range": "4–8 个专题正文小节",
        "word_range": "按推导分节展开（约 5,000–8,500 字）",
        "default_widget_mode": "auto",
        "estimated_content_tokens": 14000,
        "minutes": 18,
        "prompt": "深度研读版（按推导分节充分展开，约 5,000–8,500 字，4–8 个 concept 小节）：系统深入呈现公式推导、定理前提、边界特例、反例辨析与综合例题；配 1 块导语（intro）、1 块章末轻测（checkpoint_quiz）与 1 块记忆卡（flashcards）。",
    },
}

MAX_CONSECUTIVE_COMPILE_FAILURES = 2
BOOK_RESTART_INTERRUPTED_MESSAGE = "服务重启中断，可点击续编/重试剩余章节"
CHAPTER_RESTART_INTERRUPTED_MESSAGE = "服务重启中断，可点击重试本章"

_ACTIVE_COMPILE_LOCK = threading.Lock()
_ACTIVE_COMPILE_BOOKS: dict[str, int] = {}
_ACTIVE_COMPILE_CHAPTERS: dict[str, int] = {}


@contextmanager
def _track_active_book_compile(book_id: str, chapter_id: str | None = None) -> Iterator[None]:
    with _ACTIVE_COMPILE_LOCK:
        _ACTIVE_COMPILE_BOOKS[book_id] = _ACTIVE_COMPILE_BOOKS.get(book_id, 0) + 1
        if chapter_id:
            _ACTIVE_COMPILE_CHAPTERS[chapter_id] = _ACTIVE_COMPILE_CHAPTERS.get(chapter_id, 0) + 1
    try:
        yield
    finally:
        with _ACTIVE_COMPILE_LOCK:
            bc = _ACTIVE_COMPILE_BOOKS.get(book_id, 0) - 1
            if bc <= 0:
                _ACTIVE_COMPILE_BOOKS.pop(book_id, None)
            else:
                _ACTIVE_COMPILE_BOOKS[book_id] = bc
            if chapter_id:
                cc = _ACTIVE_COMPILE_CHAPTERS.get(chapter_id, 0) - 1
                if cc <= 0:
                    _ACTIVE_COMPILE_CHAPTERS.pop(chapter_id, None)
                else:
                    _ACTIVE_COMPILE_CHAPTERS[chapter_id] = cc


def recover_interrupted_study_books(
    store: WorkspaceStore,
    *,
    active_book_ids: Collection[str] = (),
    active_chapter_ids: Collection[str] = (),
) -> int:
    """Recover orphaned compiling chapters/books after process restart and enforce completion invariants."""
    with _ACTIVE_COMPILE_LOCK:
        live_books = set(active_book_ids) | set(_ACTIVE_COMPILE_BOOKS.keys())
        live_chapters = set(active_chapter_ids) | set(_ACTIVE_COMPILE_CHAPTERS.keys())

    with store.transaction(write=False) as conn:
        book_rows = conn.execute(
            """
            SELECT id FROM forge_books
            WHERE status = 'compiling'
               OR (
                   status = 'completed'
                   AND (
                       EXISTS (
                           SELECT 1 FROM forge_book_chapters c
                           WHERE c.book_id = forge_books.id AND c.status NOT IN ('ready', 'skipped')
                       )
                       OR NOT EXISTS (
                           SELECT 1 FROM forge_book_chapters c
                           WHERE c.book_id = forge_books.id AND c.status = 'ready'
                       )
                   )
               )
               OR (
                   status = 'paused_error'
                   AND EXISTS (
                       SELECT 1 FROM forge_book_chapters c
                       WHERE c.book_id = forge_books.id AND c.status = 'ready'
                   )
                   AND NOT EXISTS (
                       SELECT 1 FROM forge_book_chapters c
                       WHERE c.book_id = forge_books.id AND c.status NOT IN ('ready', 'skipped')
                   )
               )
            """
        ).fetchall()
        ch_book_rows = conn.execute(
            "SELECT DISTINCT book_id FROM forge_book_chapters WHERE status = 'compiling'"
        ).fetchall()

    candidate_ids = (
        {str(r["id"]) for r in book_rows} | {str(r["book_id"]) for r in ch_book_rows}
    ) - live_books
    if not candidate_ids:
        return 0

    now = utc_now()
    recovered = 0
    with store.transaction(write=True) as conn:
        for book_id in sorted(candidate_ids):
            with _ACTIVE_COMPILE_LOCK:
                if book_id in _ACTIVE_COMPILE_BOOKS or book_id in active_book_ids:
                    continue
                live_ch_now = set(active_chapter_ids) | set(_ACTIVE_COMPILE_CHAPTERS.keys())
            book_row = conn.execute(
                "SELECT id, status, meta_json FROM forge_books WHERE id = ?",
                (book_id,),
            ).fetchone()
            if book_row is None:
                continue
            orig_book_status = str(book_row["status"] or "active")
            if orig_book_status == "outline_draft":
                continue

            ch_rows = conn.execute(
                "SELECT id, status FROM forge_book_chapters WHERE book_id = ?",
                (book_id,),
            ).fetchall()
            interrupted_chapters = 0
            effective_statuses: list[str] = []
            for cr in ch_rows:
                cid = str(cr["id"])
                cst = str(cr["status"] or "pending")
                if cst == "compiling" and cid not in live_ch_now:
                    has_blocks = (
                        conn.execute(
                            "SELECT 1 FROM forge_book_blocks WHERE chapter_id = ? AND block_type != 'looseleaf_ref' LIMIT 1",
                            (cid,),
                        ).fetchone()
                        is not None
                    )
                    if has_blocks:
                        conn.execute(
                            "UPDATE forge_book_chapters SET status = 'ready', error_message = '', updated_at = ? WHERE id = ? AND status = 'compiling'",
                            (now, cid),
                        )
                        effective_statuses.append("ready")
                    else:
                        conn.execute(
                            "UPDATE forge_book_chapters SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ? AND status = 'compiling'",
                            (CHAPTER_RESTART_INTERRUPTED_MESSAGE, now, cid),
                        )
                        effective_statuses.append("failed")
                    interrupted_chapters += 1
                else:
                    effective_statuses.append(cst)

            active_statuses = [s for s in effective_statuses if s != "skipped"]
            all_ready = bool(active_statuses) and all(s == "ready" for s in active_statuses)
            any_compiling = any(s == "compiling" for s in effective_statuses)

            meta = json.loads(book_row["meta_json"] or "{}")
            changed_book = interrupted_chapters > 0
            if any_compiling:
                next_status: BookStatus = "compiling"
            elif all_ready:
                if orig_book_status in ("compiling", "paused_error"):
                    meta["consecutive_failures"] = 0
                    meta.pop("pause_reason", None)
                    next_status = "completed"
                    changed_book = True
                else:
                    next_status = orig_book_status  # type: ignore[assignment]
            elif interrupted_chapters > 0 or orig_book_status == "compiling":
                meta["pause_reason"] = BOOK_RESTART_INTERRUPTED_MESSAGE
                next_status = "paused_error"
                changed_book = True
            elif orig_book_status == "completed":
                # Missing/uncompiled active chapters MUST NEVER report the book as completed.
                next_status = "active"
                changed_book = True
            else:
                next_status = orig_book_status  # type: ignore[assignment]

            if changed_book:
                conn.execute(
                    "UPDATE forge_books SET status = ?, meta_json = ?, updated_at = ? WHERE id = ?",
                    (next_status, json.dumps(meta, ensure_ascii=False), now, book_id),
                )
                recovered += 1
    return recovered
MAX_CHAPTER_BLOCKS = 36


def _resolve_book_widget_mode(
    depth_preset: BookDepthPreset,
    requested_mode: Any,
    *,
    allow_interactive: bool,
) -> BookWidgetMode:
    if not allow_interactive:
        return "off"
    raw = str(requested_mode or "").strip().lower()
    if raw in ("off", "placeholder", "auto"):
        return raw  # type: ignore[return-value]
    meta = BOOK_DEPTH_META.get(depth_preset, BOOK_DEPTH_META["standard"])
    return meta.get("default_widget_mode", "placeholder")  # type: ignore[return-value]


def _normalize_writing_style(raw: Any) -> BookWritingStyle:
    val = str(raw or "").strip().lower()
    if val in BOOK_WRITING_STYLE_META:
        return val  # type: ignore[return-value]
    return "follow_personalization"


def _build_writing_style_directives(
    conn: sqlite3.Connection,
    notebook_id: str,
    writing_style: BookWritingStyle,
    *,
    custom_style_note: str = "",
) -> tuple[str, bool, bool]:
    """Resolve writing style prompt + (allow_visuals, allow_interactive_widgets) respecting user personalization."""
    profile = resolve_effective_learning_profile(conn, notebook_id)
    allow_visuals = profile.visual_preference != "text_first"
    allow_interactive = (
        profile.visual_preference != "text_first"
        and getattr(profile, "interactive_preference", "auto") != "off"
    )
    clean_custom_note = str(custom_style_note or "").strip()[:160]

    if writing_style == "follow_personalization":
        raw_lines = build_tutor_and_personalization_instructions(profile)
        if not raw_lines and not clean_custom_note:
            return "", allow_visuals, allow_interactive
        # Drop chat-persona opener & closing-followup rules that do not fit a multi-chapter book
        kept = [
            ln
            for ln in raw_lines
            if not ln.startswith("Core persona:")
            and not ln.startswith("End cleanly once the question")
            and not ln.startswith("At the very end, optionally add 1 short self-check")
        ]
        directive = (
            "【写作风格 · 跟随个性化设置】请将以下学习者个人偏好自然融入整章教材的行文语气、结构组织与详略节奏中：\n"
            + "\n".join(f"- {ln}" for ln in kept)
        )
        if clean_custom_note:
            directive += f"\n- 读者自定义风格补充：{clean_custom_note}"
        return directive, allow_visuals, allow_interactive

    meta = BOOK_WRITING_STYLE_META[writing_style]
    extra_constraints: list[str] = []
    if clean_custom_note:
        extra_constraints.append(f"读者自定义风格补充（高优先级融入）：{clean_custom_note}")
    if profile.global_background_notes.strip():
        extra_constraints.append(f"读者背景补充：{profile.global_background_notes.strip()}")
    if profile.course_instruction.strip():
        extra_constraints.append(f"本课专属要求：{profile.course_instruction.strip()}")
    if not allow_visuals:
        extra_constraints.append("学习者偏好纯文本优先：除非极有必要，否则少插额外图表，专注清晰文字讲解。")
    if not allow_interactive:
        extra_constraints.append("学习者已关闭交互微件偏好：本章不要输出 ```widget 或 ```spec 交互代码块。")

    directive = meta["prompt"]
    if extra_constraints:
        directive = directive + "\n" + "\n".join(f"- {c}" for c in extra_constraints)
    return directive, allow_visuals, allow_interactive


# ---------- Pydantic Schemas ----------


class BookOutlineCreateRequest(ForgeModelSelectionMixin):
    title: str = Field(default="", max_length=120)
    depth_preset: BookDepthPreset = "standard"
    writing_style: BookWritingStyle = "follow_personalization"
    custom_style_note: str = Field(default="", max_length=160)
    widget_mode: BookWidgetMode | None = None
    chapter_count_hint: int | None = Field(default=None, ge=2, le=20)
    source_ids: list[str] | None = Field(default=None, max_length=200)
    source_versions: dict[str, int] | None = None
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False
    focus_weak_points: bool = False


class BookConfigUpdateRequest(BaseModel):
    writing_style: BookWritingStyle | None = None
    custom_style_note: str | None = Field(default=None, max_length=160)
    depth_preset: BookDepthPreset | None = None
    widget_mode: BookWidgetMode | None = None


class BookChapterStyleSwitchRequest(BaseModel):
    writing_style: BookWritingStyle


class BookChapterOutlinePatchItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = Field(default=None, max_length=80)
    title: str = Field(min_length=1, max_length=120)
    goal: str = Field(default="", max_length=400)
    priority_flag: ChapterPriority = "normal"
    skipped: bool = False
    estimated_minutes: int = Field(default=10, ge=3, le=60)
    key_concepts: list[str] = Field(default_factory=list)


class BookOutlineUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    subtitle: str | None = Field(default=None, max_length=240)
    depth_preset: BookDepthPreset | None = None
    writing_style: BookWritingStyle | None = None
    custom_style_note: str | None = Field(default=None, max_length=160)
    source_ids: list[str] | None = Field(default=None, max_length=200)
    source_versions: dict[str, int] | None = None
    chapters: list[BookChapterOutlinePatchItem] = Field(min_length=1, max_length=20)


class BookChapterGoalSuggestInput(BaseModel):
    index: int = Field(ge=1, le=30)
    title: str = Field(min_length=1, max_length=120)
    hint: str = Field(default="", max_length=400)


class BookChapterGoalSuggestRequest(ForgeModelSelectionMixin):
    book_title: str = Field(default="", max_length=120)
    outline_titles: list[str] = Field(default_factory=list, max_length=20)
    chapters: list[BookChapterGoalSuggestInput] = Field(min_length=1, max_length=20)


class BookChapterGoalSuggestItem(BaseModel):
    index: int
    title: str
    goal: str
    key_concepts: list[str] = Field(default_factory=list)
    estimated_minutes: int = 10


class BookChapterGoalSuggestResponse(BaseModel):
    items: list[BookChapterGoalSuggestItem] = Field(default_factory=list)
    model: str = ""
    provider_name: str = ""


class BookConfirmRequest(ForgeModelSelectionMixin):
    compile_first_chapter: bool = True
    chapter_ids: list[str] | None = Field(default=None, max_length=60)


class BookChapterCompileRequest(ForgeModelSelectionMixin):
    source_ids: list[str] | None = Field(default=None, min_length=1, max_length=200)
    book_id: str | None = Field(default=None, max_length=80)
    chapter_id: str | None = Field(default=None, max_length=80)
    force: bool = False
    extra_instruction: str = Field(default="", max_length=1000)
    writing_style: BookWritingStyle | None = None
    custom_style_note: str | None = Field(default=None, max_length=160)
    widget_mode: BookWidgetMode | None = None
    save_as_book_default: bool = False


class BookWidgetGenerateRequest(ForgeModelSelectionMixin):
    extra_instruction: str = Field(default="", max_length=1000)


class BookCompileAllRequest(ForgeModelSelectionMixin):
    book_id: str | None = Field(default=None, max_length=80)
    chapter_ids: list[str] | None = Field(default=None, max_length=60)
    confirm_outline: bool = False
    force_compiled: bool = False
    retry_failed: bool = True
    writing_style: BookWritingStyle | None = None


class BookBlockRewriteRequest(ForgeModelSelectionMixin):
    preset: BlockRewritePreset = "simplify"
    instruction: str = Field(default="", max_length=1000)
    writing_style: BookWritingStyle | None = None
    custom_style_note: str | None = Field(default=None, max_length=160)


class BookCompanionTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=4000)


class BookCompanionAskRequest(ForgeModelSelectionMixin):
    selected_text: str = Field(min_length=1, max_length=2000)
    question: str = Field(default="", max_length=1500)
    section_title: str = Field(default="", max_length=160)
    section_markdown: str = Field(default="", max_length=4500)
    round_history: list[BookCompanionTurn] = Field(default_factory=list, max_length=8)


class BookCompanionAskResponse(BaseModel):
    answer_markdown: str
    companion_conversation_id: str
    companion_conversation_title: str
    user_message_id: str
    assistant_message_id: str
    model: str
    provider_name: str


class BookBlockManualUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    content: dict[str, Any]
    base_revision: int | None = Field(default=None, ge=1, strict=True)
    base_title: str | None = None
    base_markdown: str | None = None


class BookLooseleafAddRequest(BaseModel):
    asset_kind: Literal[
        "exam_paper",
        "report",
        "mindmap",
        "interactive_html",
        "presentation",
        "audio_overview",
        "quiz",
    ]
    asset_id: str = Field(min_length=1, max_length=120)
    asset_title: str = Field(min_length=1, max_length=160)
    note: str = Field(default="", max_length=400)
    after_block_id: str | None = Field(default=None, max_length=80)


class BookReaderStatePatchRequest(BaseModel):
    last_chapter_id: str | None = Field(default=None, max_length=80)
    completed_chapters: list[str] | None = Field(default=None, max_length=200)
    chapter_doubts: dict[str, str | None] | None = None
    quiz_answers: dict[str, Any] | None = None
    block_notes: dict[str, list[dict[str, Any]]] | None = None


class BookSaveMistakeRequest(BaseModel):
    question_id: str = Field(min_length=1, max_length=80)
    user_answer: str = Field(default="", max_length=500)
    is_correct: bool | None = None
    save_as: Literal["mistake", "good"] | None = None


class BookSaveFlashcardRequest(BaseModel):
    card_id: str = Field(min_length=1, max_length=80)


class BookBlockResponse(BaseModel):
    id: str
    chapter_id: str
    book_id: str
    block_index: int
    block_type: BookBlockType
    title: str
    content: dict[str, Any]
    source_refs: list[str] = Field(default_factory=list)
    revision: int = 1
    created_at: str
    updated_at: str


class BookChapterResponse(BaseModel):
    id: str
    book_id: str
    chapter_index: int
    title: str
    goal: str
    status: ChapterStatus
    priority_flag: ChapterPriority
    estimated_minutes: int
    key_concepts: list[str] = Field(default_factory=list)
    error_message: str = ""
    compiled_model: str = ""
    revision: int = 1
    blocks: list[BookBlockResponse] = Field(default_factory=list)
    created_at: str
    updated_at: str


class BookReaderStateResponse(BaseModel):
    last_chapter_id: str | None = None
    completed_chapters: list[str] = Field(default_factory=list)
    chapter_doubts: dict[str, str] = Field(default_factory=dict)
    quiz_answers: dict[str, Any] = Field(default_factory=dict)
    block_notes: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    saved_mistakes: list[str] = Field(default_factory=list)
    saved_flashcards: list[str] = Field(default_factory=list)
    updated_at: str = ""


class BookSummaryResponse(BaseModel):
    id: str
    notebook_id: str
    title: str
    subtitle: str
    depth_preset: BookDepthPreset
    status: BookStatus
    total_chapters: int
    ready_chapters: int
    skipped_chapters: int
    failed_chapters: int
    revision: int
    meta: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str


class BookDetailResponse(BaseModel):
    id: str
    notebook_id: str
    title: str
    subtitle: str
    depth_preset: BookDepthPreset
    status: BookStatus
    config: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)
    source_ids: list[str] = Field(default_factory=list)
    conversation_ids: list[str] = Field(default_factory=list)
    revision: int
    chapters: list[BookChapterResponse] = Field(default_factory=list)
    reader_state: BookReaderStateResponse
    created_at: str
    updated_at: str


# ---------- LLM JSON Schemas ----------


_OUTLINE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "chapters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "goal": {"type": "string"},
                    "priority_flag": {"type": "string", "enum": ["normal", "focus"]},
                    "estimated_minutes": {"type": "integer"},
                    "key_concepts": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "goal", "priority_flag", "estimated_minutes", "key_concepts"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "subtitle", "chapters"],
    "additionalProperties": False,
}

_CHAPTER_GOAL_SUGGEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "goal": {"type": "string"},
                    "key_concepts": {"type": "array", "items": {"type": "string"}},
                    "estimated_minutes": {"type": "integer"},
                },
                "required": ["index", "goal", "key_concepts", "estimated_minutes"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}

_WIDGET_PLACEHOLDER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "widget_id": {"type": "string"},
        "title": {"type": "string"},
        "goal": {"type": "string"},
    },
    "required": ["widget_id", "title", "goal"],
    "additionalProperties": False,
}

_INTRO_BLOCK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "block_type": {"type": "string", "enum": ["intro"]},
        "title": {"type": "string"},
        "summary_markdown": {"type": "string"},
        "learning_goals": {"type": "array", "items": {"type": "string"}},
        "prerequisite_hint": {"type": "string"},
        "source_refs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["block_type", "title", "summary_markdown", "learning_goals", "prerequisite_hint", "source_refs"],
    "additionalProperties": False,
}

_CONCEPT_BLOCK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "block_type": {"type": "string", "enum": ["concept"]},
        "title": {"type": "string"},
        "markdown": {"type": "string"},
        "key_takeaway": {"type": "string"},
        "source_refs": {"type": "array", "items": {"type": "string"}},
        "widget_placeholders": {"type": "array", "items": _WIDGET_PLACEHOLDER_SCHEMA},
    },
    "required": ["block_type", "title", "markdown", "key_takeaway", "source_refs", "widget_placeholders"],
    "additionalProperties": False,
}

_WORKED_EXAMPLE_BLOCK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "block_type": {"type": "string", "enum": ["worked_example"]},
        "title": {"type": "string"},
        "problem_markdown": {"type": "string"},
        "hint": {"type": "string"},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "body_markdown": {"type": "string"},
                },
                "required": ["title", "body_markdown"],
                "additionalProperties": False,
            },
        },
        "final_answer_markdown": {"type": "string"},
        "source_refs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["block_type", "title", "problem_markdown", "hint", "steps", "final_answer_markdown", "source_refs"],
    "additionalProperties": False,
}

_CHECKPOINT_QUIZ_BLOCK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "block_type": {"type": "string", "enum": ["checkpoint_quiz"]},
        "title": {"type": "string"},
        "intro": {"type": "string"},
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question_type": {
                        "type": "string",
                        "enum": ["single_choice", "true_false", "short_answer"],
                    },
                    "stem": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "answer": {"type": "string"},
                    "explanation": {"type": "string"},
                    "knowledge_point": {"type": "string"},
                },
                "required": ["question_type", "stem", "options", "answer", "explanation", "knowledge_point"],
                "additionalProperties": False,
            },
        },
        "source_refs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["block_type", "title", "intro", "questions", "source_refs"],
    "additionalProperties": False,
}

_FLASHCARDS_BLOCK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "block_type": {"type": "string", "enum": ["flashcards"]},
        "title": {"type": "string"},
        "intro": {"type": "string"},
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "card_type": {"type": "string", "enum": ["qa", "cloze"]},
                    "front": {"type": "string"},
                    "back": {"type": "string"},
                    "hint": {"type": "string"},
                },
                "required": ["card_type", "front", "back", "hint"],
                "additionalProperties": False,
            },
        },
        "source_refs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["block_type", "title", "intro", "cards", "source_refs"],
    "additionalProperties": False,
}

_COMPACT_BLOCK_SCHEMA_BY_TYPE: dict[str, dict[str, Any]] = {
    "intro": _INTRO_BLOCK_SCHEMA,
    "concept": _CONCEPT_BLOCK_SCHEMA,
    "worked_example": _WORKED_EXAMPLE_BLOCK_SCHEMA,
    "checkpoint_quiz": _CHECKPOINT_QUIZ_BLOCK_SCHEMA,
    "flashcards": _FLASHCARDS_BLOCK_SCHEMA,
}

# Compact discriminated-by-block_type schema (replaces legacy 17-field flat wall).
_CHAPTER_BLOCKS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "blocks": {
            "type": "array",
            "items": {
                "anyOf": [
                    _INTRO_BLOCK_SCHEMA,
                    _CONCEPT_BLOCK_SCHEMA,
                    _CHECKPOINT_QUIZ_BLOCK_SCHEMA,
                    _FLASHCARDS_BLOCK_SCHEMA,
                ],
            },
        },
    },
    "required": ["blocks"],
    "additionalProperties": False,
}


def _strip_block_type_for_rewrite(schema: dict[str, Any]) -> dict[str, Any]:
    props = {k: v for k, v in schema["properties"].items() if k != "block_type"}
    return {
        "type": "object",
        "properties": props,
        "required": list(props.keys()),
        "additionalProperties": False,
    }


_REWRITE_SCHEMA_BY_TYPE: dict[str, dict[str, Any]] = {
    btype: _strip_block_type_for_rewrite(sch)
    for btype, sch in _COMPACT_BLOCK_SCHEMA_BY_TYPE.items()
}

# Default strict schema for single-block rewrite (concept is the primary rewrite target;
# runtime selects _REWRITE_SCHEMA_BY_TYPE[block.block_type] for exact minimal fields).
_SINGLE_BLOCK_REWRITE_SCHEMA: dict[str, Any] = _REWRITE_SCHEMA_BY_TYPE["concept"]

_BOOK_COMPACT_JSON_CONTRACT = (
    '输出单个 JSON 对象 `{"blocks":[...]}`，每块仅填自身类型字段（禁止输出无关空字段）：\n'
    '- `intro`: `{"block_type":"intro","title":"...","summary_markdown":"...","learning_goals":["要点1","要点2","要点3"],"prerequisite_hint":"","source_refs":["..."]}`\n'
    '- `concept`: `{"block_type":"concept","title":"1.1 ...","markdown":"纯净Markdown正文","key_takeaway":"","source_refs":["..."],"widget_placeholders":[]}`\n'
    '  （若本章允许微件占位，可在最难 0–1 处填 `widget_placeholders:[{"widget_id":"w-1","title":"标题","goal":"互动目标"}]`，严禁在 markdown 内手写 HTML/JS `widget` 代码块！）\n'
    '- `checkpoint_quiz`: `{"block_type":"checkpoint_quiz","title":"随堂快检","intro":"...","questions":[{"question_type":"single_choice","stem":"...","options":["A. ...","B. ..."],"answer":"A","explanation":"...","knowledge_point":"..."}],"source_refs":["..."]}`\n'
    '- `flashcards`: `{"block_type":"flashcards","title":"重点记忆卡","intro":"...","cards":[{"card_type":"qa","front":"...","back":"...","hint":""}],"source_refs":["..."]}`'
)


def _compact_rewrite_contract_for_type(block_type: str) -> str:
    examples = {
        "intro": '{"title":"...","summary_markdown":"...","learning_goals":["要点1","要点2","要点3"],"prerequisite_hint":"","source_refs":["..."]}',
        "concept": '{"title":"...","markdown":"纯净Markdown正文","key_takeaway":"","source_refs":["..."],"widget_placeholders":[]}',
        "worked_example": '{"title":"...","problem_markdown":"...","hint":"","steps":[{"title":"第1步","body_markdown":"..."}],"final_answer_markdown":"...","source_refs":["..."]}',
        "checkpoint_quiz": '{"title":"...","intro":"...","questions":[{"question_type":"single_choice","stem":"...","options":["A. ..."],"answer":"A","explanation":"...","knowledge_point":"..."}],"source_refs":["..."]}',
        "flashcards": '{"title":"...","intro":"...","cards":[{"card_type":"qa","front":"...","back":"...","hint":""}],"source_refs":["..."]}',
    }
    ex = examples.get(block_type, examples["concept"])
    return f"只输出单个 JSON 对象，仅包含 `{block_type}` 块所需字段，格式示例：\n{ex}"


# ---------- Normalization Helpers ----------


def _normalize_widget_placeholders(
    raw_items: Any, *, allow_widgets: bool = True
) -> list[dict[str, Any]]:
    if not allow_widgets or not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items[:2], 1):
        if not isinstance(item, dict):
            continue
        wtitle = str(item.get("title") or "").strip()[:100]
        wgoal = str(item.get("goal") or "").strip()[:320]
        if not wtitle and not wgoal:
            continue
        raw_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(item.get("widget_id") or "").strip())[:32]
        wid = raw_id or f"w-{idx}"
        while wid in seen_ids:
            wid = f"{wid}-{idx}"
        seen_ids.add(wid)
        status = str(item.get("status") or "placeholder").strip().lower()
        if status not in ("placeholder", "ready", "failed"):
            status = "placeholder"
        raw_html = str(item.get("html") or "").strip()
        if raw_html:
            clean_html, _ = sanitize_source_html(raw_html)
            raw_html = clean_html[:40_000]
            if status == "placeholder":
                status = "ready"
        elif status == "ready":
            status = "placeholder"
        out.append(
            {
                "widget_id": wid,
                "title": wtitle or f"互动演示 {idx}",
                "goal": wgoal or wtitle,
                "status": status,
                "html": raw_html,
                "revision": max(1, int(item.get("revision") or 1)),
                "model": str(item.get("model") or "").strip()[:120],
                "error": str(item.get("error") or "").strip()[:240],
            }
        )
    return out


def _normalize_raw_block(
    raw: dict[str, Any],
    *,
    fallback_type: BookBlockType | None = None,
    allow_widget_placeholders: bool = True,
) -> tuple[BookBlockType, str, dict[str, Any], list[str]] | None:
    if isinstance(raw.get("content"), dict):
        raw = {**raw["content"], **raw}
    btype = str(raw.get("block_type") or fallback_type or "").strip().lower()
    if btype not in ("intro", "concept", "worked_example", "checkpoint_quiz", "flashcards"):
        if fallback_type in ("intro", "concept", "worked_example", "checkpoint_quiz", "flashcards"):
            btype = fallback_type
        else:
            return None
    title = str(raw.get("title") or "").strip()[:120]
    refs = [str(r).strip()[:160] for r in (raw.get("source_refs") or []) if str(r).strip()][:6]

    if btype == "intro":
        goals = [str(g).strip()[:200] for g in (raw.get("learning_goals") or []) if str(g).strip()][:6]
        summary = str(raw.get("summary_markdown") or raw.get("markdown") or "").strip()[:3000]
        if not summary and not goals:
            return None
        content = {
            "summary_markdown": summary,
            "learning_goals": goals,
            "prerequisite_hint": str(raw.get("prerequisite_hint") or "").strip()[:400],
        }
        return "intro", title or "本章导学与学习目标", content, refs

    if btype == "concept":
        md = str(raw.get("markdown") or raw.get("summary_markdown") or "").strip()[:40000]
        if not md:
            return None
        vkind = str(raw.get("visual_kind") or "none").strip().lower()
        vcode = str(raw.get("visual_code") or "").strip()[:12000]
        if vkind not in ("mermaid", "chart") or not vcode:
            vkind = "none"
            vcode = ""
        widgets = _normalize_widget_placeholders(
            raw.get("widget_placeholders") or raw.get("widgets"),
            allow_widgets=allow_widget_placeholders,
        )
        content: dict[str, Any] = {
            "markdown": md,
            "key_takeaway": str(raw.get("key_takeaway") or "").strip()[:320],
            "visual_kind": vkind,
            "visual_code": vcode,
        }
        if widgets:
            content["widgets"] = widgets
        return "concept", title or "核心概念精讲", content, refs

    if btype == "worked_example":
        prob = str(raw.get("problem_markdown") or raw.get("markdown") or "").strip()[:4000]
        steps: list[dict[str, str]] = []
        for idx, st in enumerate(raw.get("steps") or [], 1):
            if not isinstance(st, dict):
                continue
            body = str(st.get("body_markdown") or st.get("detail") or "").strip()[:3000]
            if not body:
                continue
            steps.append({
                "title": str(st.get("title") or f"第 {idx} 步").strip()[:100],
                "body_markdown": body,
            })
        if not prob and not steps:
            return None
        content = {
            "problem_markdown": prob,
            "hint": str(raw.get("hint") or "").strip()[:400],
            "steps": steps[:8],
            "final_answer_markdown": str(raw.get("final_answer_markdown") or "").strip()[:2500],
        }
        return "worked_example", title or "典型例题分步推导", content, refs

    if btype == "checkpoint_quiz":
        questions: list[dict[str, Any]] = []
        for qi, q in enumerate(raw.get("questions") or [], 1):
            if not isinstance(q, dict):
                continue
            stem = str(q.get("stem") or "").strip()[:2000]
            ans = str(q["answer"] if q.get("answer") is not None else "").strip()[:600]
            if not stem or not ans:
                continue
            qt = str(q.get("question_type") or "single_choice").strip().lower()
            if qt not in ("single_choice", "true_false", "short_answer"):
                qt = "single_choice"
            opts = [str(o).strip()[:300] for o in (q.get("options") or []) if str(o).strip()][:6]
            if qt == "true_false" and not opts:
                opts = ["正确", "错误"]
            if qt == "single_choice" and len(opts) < 2:
                continue
            questions.append({
                "id": str(q.get("id") or f"q-{qi}-{uuid.uuid4().hex[:6]}"),
                "question_type": qt,
                "stem": stem,
                "options": opts,
                "answer": ans,
                "explanation": str(q.get("explanation") or "").strip()[:2000],
                "knowledge_point": str(q.get("knowledge_point") or title or "").strip()[:40],
            })
        if not questions:
            return None
        content = {
            "intro": str(raw.get("intro") or "检验本章核心理解，做错的题可按需手动收入错题本。").strip()[:300],
            "questions": questions[:8],
        }
        return "checkpoint_quiz", title or "随堂快检", content, refs

    if btype == "flashcards":
        cards: list[dict[str, str]] = []
        for ci, c in enumerate(raw.get("cards") or [], 1):
            if not isinstance(c, dict):
                continue
            front = str(c.get("front") or "").strip()[:1000]
            back = str(c.get("back") or "").strip()[:1600]
            if not front or not back:
                continue
            ct = "cloze" if str(c.get("card_type") or "qa").strip().lower() == "cloze" else "qa"
            cards.append({
                "id": str(c.get("id") or f"fc-{ci}-{uuid.uuid4().hex[:6]}"),
                "card_type": ct,
                "front": front,
                "back": back,
                "hint": str(c.get("hint") or "").strip()[:120],
            })
        if not cards:
            return None
        content = {
            "intro": str(raw.get("intro") or "点击卡片翻面自测，觉得有价值的卡片可一键加入本课 FSRS 闪卡盒。").strip()[:300],
            "cards": cards[:20],
        }
        return "flashcards", title or "重点记忆卡", content, refs

    return None


def validate_and_normalize_book_blocks(
    parsed: Any,
    *,
    model_name: str = "",
    allow_widget_placeholders: bool = True,
    truncated: bool = False,
) -> list[tuple[BookBlockType, str, dict[str, Any], list[str]]]:
    """Shared strict local validator for both strict-schema and non-strict StudyBook chapter outputs.

    Prevents silent truncation (>MAX_CHAPTER_BLOCKS), residual single-block successes,
    missing concept prose, invalid block order, or malformed blocks slipping through.
    """
    if truncated:
        raise WorkspaceError(502, "forge_output_truncated", f"模型「{model_name}」章节输出被截断，未保存不完整内容。")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("blocks"), list):
        raise WorkspaceError(502, "forge_invalid_model_output", f"模型「{model_name}」未返回有效的章节 blocks 结构。")
    raw_blocks = parsed["blocks"]
    if not raw_blocks:
        raise WorkspaceError(502, "forge_invalid_model_output", f"模型「{model_name}」未返回任何章节学习块。")
    if len(raw_blocks) > MAX_CHAPTER_BLOCKS:
        raise WorkspaceError(
            502,
            "forge_invalid_model_output",
            f"模型返回了 {len(raw_blocks)} 个块，超出单章合理上限（{MAX_CHAPTER_BLOCKS}），已拒绝静默截断，请重试或拆章。",
        )

    normalized: list[tuple[BookBlockType, str, dict[str, Any], list[str]]] = []
    invalid_indices: list[int] = []
    for idx, raw in enumerate(raw_blocks, 1):
        if not isinstance(raw, dict):
            invalid_indices.append(idx)
            continue
        item = _normalize_raw_block(raw, allow_widget_placeholders=allow_widget_placeholders)
        if item is None:
            invalid_indices.append(idx)
            continue
        normalized.append(item)

    if invalid_indices:
        raise WorkspaceError(
            502,
            "forge_invalid_model_output",
            f"模型返回的第 {invalid_indices[0]} 块内容残缺或缺少必填字段，已中止保存（共 {len(invalid_indices)} 块无效），请重试。",
        )

    types = [b[0] for b in normalized]
    concept_count = sum(1 for t in types if t == "concept")
    if concept_count < 1:
        raise WorkspaceError(
            502,
            "forge_invalid_model_output",
            f"模型「{model_name}」缺少核心正文小节（concept），仅返回残缺块，请重试。",
        )
    if len(normalized) < 2:
        raise WorkspaceError(
            502,
            "forge_invalid_model_output",
            f"模型「{model_name}」仅返回 {len(normalized)} 个残余学习块，章节结构不完整，请重试。",
        )
    # Enforce clean section ordering: intro (if present) must come first, never after concept
    seen_concept = False
    intro_count = 0
    for t in types:
        if t == "intro":
            intro_count += 1
            if seen_concept or intro_count > 1:
                raise WorkspaceError(
                    502,
                    "forge_invalid_model_output",
                    "章节学习块顺序异常（导语块重复或出现在正文之后），请重试。",
                )
        elif t == "concept":
            seen_concept = True
    return normalized


def _recompute_book_status(conn: sqlite3.Connection, book_id: str, *, paused_error: bool = False) -> BookStatus:
    book_row = conn.execute("SELECT status FROM forge_books WHERE id = ?", (book_id,)).fetchone()
    if book_row is None:
        return "active"
    if str(book_row["status"]) == "outline_draft":
        return "outline_draft"
    rows = conn.execute(
        "SELECT status FROM forge_book_chapters WHERE book_id = ?", (book_id,)
    ).fetchall()
    statuses = [str(r["status"]) for r in rows]
    active_statuses = [s for s in statuses if s != "skipped"]
    if paused_error:
        next_status: BookStatus = "paused_error"
    elif active_statuses and all(s == "ready" for s in active_statuses):
        next_status = "completed"
    elif any(s == "compiling" for s in statuses):
        next_status = "compiling"
    else:
        next_status = "active"
    conn.execute(
        "UPDATE forge_books SET status = ?, updated_at = ? WHERE id = ?",
        (next_status, utc_now(), book_id),
    )
    return next_status


def _ensure_reader_state_row(conn: sqlite3.Connection, book_id: str, notebook_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM forge_book_reader_state WHERE book_id = ? AND notebook_id = ?",
        (book_id, notebook_id),
    ).fetchone()
    if row is not None:
        return row
    now = utc_now()
    conn.execute(
        """
        INSERT OR IGNORE INTO forge_book_reader_state (
            book_id, notebook_id, last_chapter_id, completed_chapters_json,
            quiz_answers_json, block_notes_json, saved_mistakes_json, saved_flashcards_json, updated_at
        ) VALUES (?, ?, NULL, '[]', '{}', '{}', '[]', '[]', ?)
        """,
        (book_id, notebook_id, now),
    )
    row = conn.execute(
        "SELECT * FROM forge_book_reader_state WHERE book_id = ? AND notebook_id = ?",
        (book_id, notebook_id),
    ).fetchone()
    assert row is not None
    return row


_CHAPTER_DOUBTS_KEY = "__chapter_doubts__"


def _row_to_reader_state(row: sqlite3.Row | None) -> BookReaderStateResponse:
    if row is None:
        return BookReaderStateResponse()
    raw_quiz = json.loads(row["quiz_answers_json"] or "{}")
    if not isinstance(raw_quiz, dict):
        raw_quiz = {}
    raw_doubts = raw_quiz.get(_CHAPTER_DOUBTS_KEY)
    chapter_doubts: dict[str, str] = {}
    if isinstance(raw_doubts, dict):
        for k, v in raw_doubts.items():
            if k:
                chapter_doubts[str(k)] = str(v or "")[:240]
    clean_quiz = {k: v for k, v in raw_quiz.items() if k != _CHAPTER_DOUBTS_KEY}
    return BookReaderStateResponse(
        last_chapter_id=row["last_chapter_id"],
        completed_chapters=json.loads(row["completed_chapters_json"] or "[]"),
        chapter_doubts=chapter_doubts,
        quiz_answers=clean_quiz,
        block_notes=json.loads(row["block_notes_json"] or "{}"),
        saved_mistakes=json.loads(row["saved_mistakes_json"] or "[]"),
        saved_flashcards=json.loads(row["saved_flashcards_json"] or "[]"),
        updated_at=str(row["updated_at"] or ""),
    )


def _serialize_chapter_blocks_snapshot(conn: sqlite3.Connection, chapter_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, block_index, block_type, title, content_json, source_refs_json,
               revision, created_at, updated_at
        FROM forge_book_blocks
        WHERE chapter_id = ? AND block_type != 'looseleaf_ref'
        ORDER BY block_index ASC, id ASC
        """,
        (chapter_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "id": str(r["id"]),
                "block_index": int(r["block_index"]),
                "block_type": str(r["block_type"]),
                "title": str(r["title"] or ""),
                "content": json.loads(r["content_json"] or "{}"),
                "source_refs": json.loads(r["source_refs_json"] or "[]"),
                "revision": int(r["revision"] or 1),
                "created_at": str(r["created_at"] or ""),
                "updated_at": str(r["updated_at"] or ""),
            }
        )
    return out


def _upsert_chapter_style_snapshot(
    bmeta: dict[str, Any],
    chapter_id: str,
    style_key: BookWritingStyle,
    blocks: list[dict[str, Any]],
    *,
    compiled_model: str,
    updated_at: str,
) -> None:
    if not blocks:
        return
    all_variants = dict(bmeta.get("chapter_style_variants") or {})
    ch_variants = dict(all_variants.get(chapter_id) or {})
    ch_variants[style_key] = {
        "style": style_key,
        "compiled_model": compiled_model,
        "updated_at": updated_at,
        "blocks": blocks,
    }
    all_variants[chapter_id] = ch_variants
    bmeta["chapter_style_variants"] = all_variants


def _sync_active_chapter_snapshot_if_needed(
    conn: sqlite3.Connection,
    book_id: str,
    chapter_id: str,
    *,
    now: str,
) -> None:
    """Keep active style snapshot synced after per-block rewrite or manual edit."""
    brow = conn.execute(
        "SELECT config_json, meta_json FROM forge_books WHERE id = ?", (book_id,)
    ).fetchone()
    if brow is None:
        return
    bmeta = json.loads(brow["meta_json"] or "{}")
    all_variants = bmeta.get("chapter_style_variants")
    if not isinstance(all_variants, dict) or chapter_id not in all_variants:
        return
    bcfg = json.loads(brow["config_json"] or "{}")
    ch_styles = bmeta.get("chapter_styles") or {}
    active_style = _normalize_writing_style(ch_styles.get(chapter_id) or bcfg.get("writing_style"))
    crow = conn.execute(
        "SELECT compiled_model FROM forge_book_chapters WHERE id = ?", (chapter_id,)
    ).fetchone()
    compiled_model = str(crow["compiled_model"] or "") if crow else ""
    snap = _serialize_chapter_blocks_snapshot(conn, chapter_id)
    if snap:
        _upsert_chapter_style_snapshot(
            bmeta,
            chapter_id,
            active_style,
            snap,
            compiled_model=compiled_model,
            updated_at=now,
        )
        conn.execute(
            "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(bmeta, ensure_ascii=False), now, book_id),
        )


def _sanitize_book_meta_for_response(
    raw_meta: dict[str, Any],
    *,
    chapter_rows: list[sqlite3.Row] | None = None,
    default_style: BookWritingStyle = "follow_personalization",
) -> dict[str, Any]:
    """Strip heavy block snapshots from meta while exposing lightweight chapter_available_styles."""
    clean_meta = {k: v for k, v in raw_meta.items() if k not in ("chapter_style_variants", "chapter_evidence")}
    if chapter_rows is None:
        return clean_meta
    raw_variants = raw_meta.get("chapter_style_variants")
    if not isinstance(raw_variants, dict):
        raw_variants = {}
    ch_styles = raw_meta.get("chapter_styles")
    if not isinstance(ch_styles, dict):
        ch_styles = {}

    available_map: dict[str, list[dict[str, str]]] = {}
    for cr in chapter_rows:
        cid = str(cr["id"])
        status = str(cr["status"] or "pending")
        ch_v = raw_variants.get(cid)
        items_by_style: dict[str, dict[str, str]] = {}
        if isinstance(ch_v, dict):
            for sk, sv in ch_v.items():
                if not isinstance(sv, dict) or not sv.get("blocks"):
                    continue
                norm_s = _normalize_writing_style(sk)
                items_by_style[norm_s] = {
                    "style": norm_s,
                    "compiled_model": str(sv.get("compiled_model") or ""),
                    "updated_at": str(sv.get("updated_at") or ""),
                }
        if status == "ready":
            active_s = _normalize_writing_style(ch_styles.get(cid) or default_style)
            evidence = raw_meta.get("chapter_evidence", {}).get(cid, {}).get(active_s)
            if evidence:
                clean_meta.setdefault("chapter_evidence", {})[cid] = evidence
            if active_s not in items_by_style:
                items_by_style[active_s] = {
                    "style": active_s,
                    "compiled_model": str(cr["compiled_model"] or ""),
                    "updated_at": str(cr["updated_at"] or ""),
                }
        if items_by_style:
            available_map[cid] = list(items_by_style.values())
    clean_meta["chapter_available_styles"] = available_map
    return clean_meta


def list_books(conn: sqlite3.Connection, notebook_id: str) -> list[BookSummaryResponse]:
    require_notebook(conn, notebook_id)
    rows = conn.execute(
        """
        SELECT * FROM forge_books
        WHERE notebook_id = ?
        ORDER BY updated_at DESC, id DESC
        """,
        (notebook_id,),
    ).fetchall()
    out: list[BookSummaryResponse] = []
    for r in rows:
        bid = str(r["id"])
        ch_rows = conn.execute(
            "SELECT status FROM forge_book_chapters WHERE book_id = ?", (bid,)
        ).fetchall()
        statuses = [str(c["status"]) for c in ch_rows]
        out.append(
            BookSummaryResponse(
                id=bid,
                notebook_id=notebook_id,
                title=str(r["title"]),
                subtitle=str(r["subtitle"] or ""),
                depth_preset=str(r["depth_preset"] or "standard"),  # type: ignore[arg-type]
                status=str(r["status"] or "outline_draft"),  # type: ignore[arg-type]
                total_chapters=len(statuses),
                ready_chapters=sum(1 for s in statuses if s == "ready"),
                skipped_chapters=sum(1 for s in statuses if s == "skipped"),
                failed_chapters=sum(1 for s in statuses if s == "failed"),
                revision=int(r["revision"] or 1),
                meta=_sanitize_book_meta_for_response(json.loads(r["meta_json"] or "{}")),
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
        )
    return out


def get_book_detail(conn: sqlite3.Connection, notebook_id: str, book_id: str) -> BookDetailResponse:
    row = conn.execute(
        "SELECT * FROM forge_books WHERE id = ? AND notebook_id = ?",
        (book_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的交互式精讲教材。")

    ch_rows = conn.execute(
        """
        SELECT * FROM forge_book_chapters
        WHERE book_id = ? AND notebook_id = ?
        ORDER BY chapter_index ASC, id ASC
        """,
        (book_id, notebook_id),
    ).fetchall()
    blk_rows = conn.execute(
        """
        SELECT * FROM forge_book_blocks
        WHERE book_id = ? AND notebook_id = ?
        ORDER BY block_index ASC, id ASC
        """,
        (book_id, notebook_id),
    ).fetchall()
    blocks_by_ch: dict[str, list[BookBlockResponse]] = {}
    for br in blk_rows:
        cid = str(br["chapter_id"])
        blocks_by_ch.setdefault(cid, []).append(
            BookBlockResponse(
                id=str(br["id"]),
                chapter_id=cid,
                book_id=book_id,
                block_index=int(br["block_index"]),
                block_type=str(br["block_type"]),  # type: ignore[arg-type]
                title=str(br["title"] or ""),
                content=json.loads(br["content_json"] or "{}"),
                source_refs=json.loads(br["source_refs_json"] or "[]"),
                revision=int(br["revision"] or 1),
                created_at=str(br["created_at"]),
                updated_at=str(br["updated_at"]),
            )
        )

    chapters: list[BookChapterResponse] = []
    for cr in ch_rows:
        cid = str(cr["id"])
        chapters.append(
            BookChapterResponse(
                id=cid,
                book_id=book_id,
                chapter_index=int(cr["chapter_index"]),
                title=str(cr["title"]),
                goal=str(cr["goal"] or ""),
                status=str(cr["status"] or "pending"),  # type: ignore[arg-type]
                priority_flag=str(cr["priority_flag"] or "normal"),  # type: ignore[arg-type]
                estimated_minutes=int(cr["estimated_minutes"] or 10),
                key_concepts=json.loads(cr["key_concepts_json"] or "[]"),
                error_message=str(cr["error_message"] or ""),
                compiled_model=str(cr["compiled_model"] or ""),
                revision=int(cr["revision"] or 1),
                blocks=blocks_by_ch.get(cid, []),
                created_at=str(cr["created_at"]),
                updated_at=str(cr["updated_at"]),
            )
        )

    rs_row = conn.execute(
        "SELECT * FROM forge_book_reader_state WHERE book_id = ? AND notebook_id = ?",
        (book_id, notebook_id),
    ).fetchone()
    reader_state = _reconcile_book_reader_state(conn, notebook_id, chapters, _row_to_reader_state(rs_row))
    cfg = json.loads(row["config_json"] or "{}")
    raw_meta = json.loads(row["meta_json"] or "{}")
    default_style = _normalize_writing_style(cfg.get("writing_style"))

    return BookDetailResponse(
        id=book_id,
        notebook_id=notebook_id,
        title=str(row["title"]),
        subtitle=str(row["subtitle"] or ""),
        depth_preset=str(row["depth_preset"] or "standard"),  # type: ignore[arg-type]
        status=str(row["status"] or "outline_draft"),  # type: ignore[arg-type]
        config=cfg,
        meta=_sanitize_book_meta_for_response(
            raw_meta, chapter_rows=ch_rows, default_style=default_style
        ),
        source_ids=json.loads(row["source_ids_json"] or "[]"),
        conversation_ids=json.loads(row["conversation_ids_json"] or "[]"),
        revision=int(row["revision"] or 1),
        chapters=chapters,
        reader_state=reader_state,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def delete_book(conn: sqlite3.Connection, notebook_id: str, book_id: str) -> None:
    changed = conn.execute(
        "DELETE FROM forge_books WHERE id = ? AND notebook_id = ?",
        (book_id, notebook_id),
    ).rowcount
    if not changed:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的交互式精讲教材。")


# ---------- Step 1: Outline Generation & User Gate ----------


def _has_explicit_model_selection(req: ForgeModelSelectionMixin | None) -> bool:
    if req is None:
        return False
    return bool(
        (req.provider_kind or "").strip()
        or (req.provider_id or "").strip()
        or (req.model or "").strip()
    )


def _runtime_to_model_config(
    target: ForgeRuntimeTarget,
    *,
    actual_model: str | None = None,
) -> dict[str, Any]:
    """Build a complete, lossless 4-tuple model config so future chapters inherit exact model + reasoning effort."""
    resolved_kind = "codex_siwc" if target.kind == "codex_siwc" else "hub"
    resolved_provider_id = target.cfg.id if target.cfg is not None else None
    # A gateway can report an upstream alias that is not selectable in this workspace.
    resolved_model = (target.model_id or actual_model or "").strip() or None
    resolved_effort = (target.reasoning_effort or "").strip() or None
    return {
        "provider_kind": resolved_kind,
        "provider_id": resolved_provider_id,
        "model": resolved_model,
        "reasoning_effort": resolved_effort,
    }


def resolve_book_runtime_target(
    conn: sqlite3.Connection,
    book_config: dict[str, Any],
    req: ForgeModelSelectionMixin | None = None,
    *,
    prefer_fast: bool = False,
) -> ForgeRuntimeTarget:
    """Resolve runtime for a book operation without mixing new model with stale provider/effort."""
    if _has_explicit_model_selection(req):
        assert req is not None
        if not req.provider_kind and not req.provider_id:
            raise WorkspaceError(422, "model_selection_invalid", "请重新选择教材模型及其厂商。")
        return resolve_forge_provider_runtime(
            conn,
            provider_kind=req.provider_kind,
            provider_id=req.provider_id,
            recipient_revision=req.selected_revision,
            model=req.model,
            reasoning_effort=req.reasoning_effort,
            prefer_fast=False,
        )
    book_kind = book_config.get("provider_kind") or None
    book_pid = book_config.get("provider_id") or None
    book_model = book_config.get("model") or None
    book_effort = (
        (req.reasoning_effort if req and req.reasoning_effort else None)
        or book_config.get("reasoning_effort")
        or None
    )
    if book_kind or book_pid or book_model:
        if not book_kind and not book_pid:
            raise WorkspaceError(422, "model_selection_invalid", "教材未记录模型厂商，请重新选择模型。")
        return resolve_forge_provider_runtime(
            conn,
            provider_kind=book_kind,
            provider_id=book_pid,
            model=book_model,
            reasoning_effort=book_effort,
            prefer_fast=False,
        )
    return resolve_forge_provider_runtime(
        conn,
        reasoning_effort=book_effort,
        prefer_fast=prefer_fast and not bool(book_effort),
    )


def _format_target_label(target: ForgeRuntimeTarget) -> str:
    label = target.display_label or target.model_id or "默认 AI 模型"
    if target.reasoning_effort and f"({target.reasoning_effort})" not in label:
        return f"{label} ({target.reasoning_effort})"
    return label


def _book_sources(
    conn: sqlite3.Connection, book: BookDetailResponse, override: list[str] | None = None,
) -> list[str]:
    scope = book.source_ids if override is None else list(dict.fromkeys(override))
    if not set(scope).issubset(book.source_ids):
        raise WorkspaceError(400, "forge_sources_unavailable", "本章只能从本书已选资料中取材。")
    versions = book.meta.get("source_versions")
    for row in ready_forge_sources(conn, book.notebook_id, scope):
        # Legacy books have no snapshot. Do not infer approval of a replacement.
        if not versions or row["id"] not in versions:
            raise WorkspaceError(409, "book_source_changed", "旧书未记录资料版本，请在关联资料中核对并确认后再编写。")
        if versions[row["id"]] != row["version"]:
            raise WorkspaceError(409, "book_source_changed",
                                 f"《{row['filename']}》已换版，请在更新关联资料中确认版本后再编写。")
    return scope


async def create_book_outline(
    store: WorkspaceStore,
    notebook_id: str,
    req: BookOutlineCreateRequest,
    *,
    on_stage: Any = None,
) -> BookDetailResponse:
    if on_stage:
        on_stage("collecting", "正在通读所选课程资料并规划交互教材章节目录…", 18, "")

    with store.transaction(write=False) as conn:
        require_notebook(conn, notebook_id)
        effective_source_ids = (
            [] if (req.allow_free_generation and req.source_ids is None) else req.source_ids
        )
        query_hint = " ".join(p for p in (req.title.strip(), req.extra_prompt.strip()) if p)
        explicit_sel = _has_explicit_model_selection(req) or bool(req.reasoning_effort)
        target_err: WorkspaceError | None = None
        try:
            target: ForgeRuntimeTarget | None = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.selected_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
                prefer_fast=not explicit_sel,
            )
        except WorkspaceError as exc:
            target = None
            target_err = exc
        outline_budget = resolve_target_grounding_budget(target, 26, 11000)
        outline_wire = with_quiz_budget(
            outline_budget, target, "standard", ceiling=profile_output_ceiling("long_document"),
        ) if target else None
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=effective_source_ids,
            conversation_ids=req.conversation_ids,
            allow_empty_evidence=req.allow_free_generation,
            budget=outline_budget,
            query_hint=query_hint or None,
        )
        # Freeze the entire selection in the same read snapshot as the preview.
        if effective_source_ids is None:
            scope = [item["source_id"] for item in bundle.per_source_coverage]
        else:
            scope = list(dict.fromkeys(x.strip() for x in effective_source_ids if x.strip()))
        selected = {r["id"]: r for r in ready_forge_sources(conn, notebook_id, scope)}
        if req.source_versions is not None and req.source_versions != {
            sid: row["version"] for sid, row in selected.items()
        }:
            raise WorkspaceError(409, "book_source_changed", "建书前资料版本已改变，请重新选择并确认。")
        if target_err is not None:
            raise target_err
        assert target is not None
        weakness_prompt = ""
        if req.focus_weak_points:
            from ..learning_profile import build_forge_weakness_focus_prompt

            weakness_prompt = build_forge_weakness_focus_prompt(conn, notebook_id)
        writing_style = _normalize_writing_style(req.writing_style)
        style_meta = BOOK_WRITING_STYLE_META[writing_style]

    depth_meta = BOOK_DEPTH_META[req.depth_preset]
    chapter_rule = (
        f"请规划正好 {req.chapter_count_hint} 章（逻辑由浅入深、前后衔接；若用户补充说明中明确提到考试总章数多于当前已有资料，请一并为缺失资料的后续章节预留占位章并写出清晰学习目标，方便用户日后补传资料后再编排）。"
        if req.chapter_count_hint
        else "请依据本次资料的实际知识体量与用户补充要求自主规划 3–20 章（若原件为完整大教材可自然对应其章节结构；若用户明确提到考试范围包含尚未上传资料的后续章节，请一并预留占位章并写好学习目标；绝不无故凑水章也不强行压缩遗漏核心章节）。"
    )
    grounding_rule = (
        "自由创作模式：按用户给定主题规划清晰系统的精讲教材章节目录。"
        if req.allow_free_generation
        else "优先严格依据下方课程资料规划目录；若用户在「补充要求」中明确指定了尚未上传资料的考试章节（例如共考 9 章当前仅上传前 7 章），请忠实保留这些待补资料的预留章节并写出贴合课程体系的「本章学习目标」与核心概念，其余部分不得随意编造无关章节。"
    )
    sys_prompt = (
        "你是大学课程首席教材策划与教学设计专家，擅长将零散的课件、教材与笔记整理为循序渐进的交互式精讲教材目录。\n\n"
        f"{grounding_rule}\n"
        f"【教材档位】{depth_meta['label']}：{depth_meta['prompt']}\n"
        f"【目标写作风格】{style_meta['label']}（{style_meta['hint']}）\n"
        + (f"【自定义风格补充】{req.custom_style_note.strip()[:160]}\n" if req.custom_style_note.strip() else "")
        + f"【章节数量】{chapter_rule}\n"
        "请严格输出 JSON Schema（包含书名 `title`、一句话副标题 `subtitle` 和 `chapters` 列表；其中高频重点或薄弱章 `priority_flag` 设为 `focus`，常规章设为 `normal`）。"
    )
    if weakness_prompt:
        sys_prompt = f"{sys_prompt}\n\n{weakness_prompt}"

    user_title = req.title.strip() or f"{bundle.notebook_title} · 交互精讲教材"
    user_prompt = (
        f"课程名称：{bundle.notebook_title}\n"
        f"建议书名：{user_title}\n"
        f"教材档位：{depth_meta['label']}\n"
        + (f"用户补充要求：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
        + "\n"
        + bundle.render_prompt_context(max_chars=outline_budget.max_chars)
    )

    if on_stage:
        on_stage("generating", f"正在由 {target.display_label} 规划章节目录…", 52, _format_target_label(target))

    outline_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="short_structured",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=3000,
        step_max_tokens=12288,
        timeout_seconds=180.0,
    )
    with quiz_request(outline_wire), llm_bridge.bind_forge_execution_plan(outline_plan):
        llm_res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            json_schema=_OUTLINE_JSON_SCHEMA,
            schema_name="forge_book_outline",
            timeout_seconds=outline_plan.timeout_seconds,
            generation_params=outline_plan.to_generation_params(),
        )
    parsed = try_parse_json_object(llm_res.text) or {}
    raw_chapters = parsed.get("chapters") if isinstance(parsed.get("chapters"), list) else []
    clean_chapters: list[dict[str, Any]] = []
    for raw in raw_chapters[:20]:
        if not isinstance(raw, dict):
            continue
        ctitle = str(raw.get("title") or "").strip()[:120]
        if not ctitle:
            continue
        pflag = "focus" if str(raw.get("priority_flag") or "").strip().lower() == "focus" else "normal"
        mins = max(4, min(45, int(raw.get("estimated_minutes") or depth_meta["minutes"])))
        kcs = [str(k).strip()[:60] for k in (raw.get("key_concepts") or []) if str(k).strip()][:8]
        clean_chapters.append({
            "title": ctitle,
            "goal": str(raw.get("goal") or "").strip()[:360],
            "priority_flag": pflag,
            "estimated_minutes": mins,
            "key_concepts": kcs,
        })
    if not clean_chapters:
        raise WorkspaceError(502, "forge_invalid_model_output", f"模型「{llm_res.model}」未返回有效的教材章节目录，请重试。")

    book_title = req.title.strip() or str(parsed.get("title") or "").strip()[:120] or user_title
    book_subtitle = str(parsed.get("subtitle") or f"{bundle.notebook_title} · {depth_meta['label']}").strip()[:220]
    book_id = str(uuid.uuid4())
    now = utc_now()

    config_payload = {
        "depth_preset": req.depth_preset,
        "writing_style": writing_style,
        "custom_style_note": req.custom_style_note.strip()[:160],
        "widget_mode": req.widget_mode or depth_meta["default_widget_mode"],
        "extra_prompt": req.extra_prompt,
        "allow_free_generation": req.allow_free_generation,
        "focus_weak_points": req.focus_weak_points,
        **_runtime_to_model_config(target, actual_model=llm_res.model),
    }
    meta_payload = {
        "provider": llm_res.provider_name,
        "model": llm_res.model,
        "source_filenames": [selected[sid]["filename"] for sid in scope],
        "source_versions": {sid: selected[sid]["version"] for sid in scope},
        "outline_source_ids": bundle.source_ids,
        "material_pool": 400000 if outline_wire and outline_wire.token_limit else 200000,
        "consecutive_failures": 0,
        "editorial_version": 2,
    }

    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status,
                config_json, meta_json, source_ids_json, conversation_ids_json,
                revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'outline_draft', ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                book_id,
                notebook_id,
                book_title,
                book_subtitle,
                req.depth_preset,
                json.dumps(config_payload, ensure_ascii=False),
                json.dumps(meta_payload, ensure_ascii=False),
                json.dumps(scope, ensure_ascii=False),
                json.dumps(bundle.conversation_ids, ensure_ascii=False),
                now,
                now,
            ),
        )
        for idx, ch in enumerate(clean_chapters, 1):
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status,
                    priority_flag, estimated_minutes, key_concepts_json,
                    error_message, compiled_model, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, '', '', 1, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    book_id,
                    notebook_id,
                    idx,
                    ch["title"],
                    ch["goal"],
                    ch["priority_flag"],
                    ch["estimated_minutes"],
                    json.dumps(ch["key_concepts"], ensure_ascii=False),
                    now,
                    now,
                ),
            )
        _ensure_reader_state_row(conn, book_id, notebook_id)
        return get_book_detail(conn, notebook_id, book_id)


def update_book_outline(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    req: BookOutlineUpdateRequest,
) -> BookDetailResponse:
    current = get_book_detail(conn, notebook_id, book_id)
    now = utc_now()
    existing_by_id = {c.id: c for c in current.chapters}
    kept_ids: set[str] = set()

    next_title = req.title.strip() if (req.title and req.title.strip()) else current.title
    next_subtitle = req.subtitle.strip() if req.subtitle is not None else current.subtitle
    next_depth = req.depth_preset or current.depth_preset
    cfg = dict(current.config)
    cfg["depth_preset"] = next_depth
    if req.writing_style is not None:
        cfg["writing_style"] = _normalize_writing_style(req.writing_style)
    if req.custom_style_note is not None:
        cfg["custom_style_note"] = req.custom_style_note.strip()[:160]

    next_source_ids_json: str | None = None
    next_source_filenames: list[str] | None = None
    if req.source_ids is not None:
        clean_sids = list(dict.fromkeys(str(s).strip() for s in req.source_ids if str(s).strip()))[:200]
        if clean_sids:
            srows = ready_forge_sources(conn, notebook_id, clean_sids)
            previous = current.meta.get("source_versions", {})
            for row in srows:
                sid = row["id"]
                expected = (req.source_versions.get(sid) if req.source_versions is not None else
                            previous.get(sid) if sid in current.source_ids else row["version"])
                if expected != row["version"]:
                    raise WorkspaceError(409, "book_source_changed", "资料版本已改变，请刷新并重新确认。")
            found_map = {str(r["id"]): str(r["filename"]) for r in srows}
            next_source_ids_json = json.dumps(clean_sids, ensure_ascii=False)
            next_source_filenames = [found_map[sid] for sid in clean_sids]
        elif not current.conversation_ids and cfg.get("allow_free_generation") is not True:
            raise WorkspaceError(400, "forge_grounding_required", "请为教材选择至少 1 份已索引资料。")
        else:
            next_source_ids_json = "[]"
            next_source_filenames = []

    if next_source_ids_json is not None:
        brow_meta = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
        bmeta_src = json.loads((brow_meta["meta_json"] if brow_meta else None) or "{}")
        bmeta_src["source_versions"] = {r["id"]: r["version"] for r in srows} if clean_sids else {}
        bmeta_src["source_filenames"] = next_source_filenames or []
        conn.execute(
            """
            UPDATE forge_books
            SET title = ?, subtitle = ?, depth_preset = ?, config_json = ?,
                source_ids_json = ?, meta_json = ?, revision = revision + 1, updated_at = ?
            WHERE id = ? AND notebook_id = ?
            """,
            (
                next_title,
                next_subtitle,
                next_depth,
                json.dumps(cfg, ensure_ascii=False),
                next_source_ids_json,
                json.dumps(bmeta_src, ensure_ascii=False),
                now,
                book_id,
                notebook_id,
            ),
        )
    else:
        conn.execute(
            """
            UPDATE forge_books
            SET title = ?, subtitle = ?, depth_preset = ?, config_json = ?, revision = revision + 1, updated_at = ?
            WHERE id = ? AND notebook_id = ?
            """,
            (next_title, next_subtitle, next_depth, json.dumps(cfg, ensure_ascii=False), now, book_id, notebook_id),
        )

    for idx, item in enumerate(req.chapters, 1):
        if item.id and item.id in existing_by_id:
            old = existing_by_id[item.id]
            kept_ids.add(old.id)
            next_status: ChapterStatus = (
                "skipped"
                if item.skipped
                else ("pending" if old.status == "skipped" else old.status)
            )
            conn.execute(
                """
                UPDATE forge_book_chapters
                SET chapter_index = ?, title = ?, goal = ?, status = ?, priority_flag = ?,
                    estimated_minutes = ?, key_concepts_json = ?, updated_at = ?
                WHERE id = ? AND book_id = ? AND notebook_id = ?
                """,
                (
                    idx,
                    item.title.strip()[:120],
                    item.goal.strip()[:400],
                    next_status,
                    item.priority_flag,
                    item.estimated_minutes,
                    json.dumps([k.strip()[:60] for k in item.key_concepts if k.strip()][:8], ensure_ascii=False),
                    now,
                    old.id,
                    book_id,
                    notebook_id,
                ),
            )
        else:
            new_cid = str(uuid.uuid4())
            kept_ids.add(new_cid)
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status,
                    priority_flag, estimated_minutes, key_concepts_json,
                    error_message, compiled_model, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', 1, ?, ?)
                """,
                (
                    new_cid,
                    book_id,
                    notebook_id,
                    idx,
                    item.title.strip()[:120],
                    item.goal.strip()[:400],
                    "skipped" if item.skipped else "pending",
                    item.priority_flag,
                    item.estimated_minutes,
                    json.dumps([k.strip()[:60] for k in item.key_concepts if k.strip()][:8], ensure_ascii=False),
                    now,
                    now,
                ),
            )

    removed_ids = [old_id for old_id in existing_by_id if old_id not in kept_ids]
    for old_id in removed_ids:
        conn.execute(
            "DELETE FROM forge_book_chapters WHERE id = ? AND book_id = ? AND notebook_id = ?",
            (old_id, book_id, notebook_id),
        )
    if removed_ids:
        brow = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
        if brow is not None:
            bmeta = json.loads(brow["meta_json"] or "{}")
            ch_styles = dict(bmeta.get("chapter_styles") or {})
            ch_variants = dict(bmeta.get("chapter_style_variants") or {})
            for rid in removed_ids:
                bmeta.get("material_usage", {}).pop(rid, None)
                ch_styles.pop(rid, None)
                ch_variants.pop(rid, None)
            bmeta["chapter_styles"] = ch_styles
            bmeta["chapter_style_variants"] = ch_variants
            conn.execute(
                "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(bmeta, ensure_ascii=False), now, book_id),
            )

    if current.status != "outline_draft":
        _recompute_book_status(conn, book_id)
    return get_book_detail(conn, notebook_id, book_id)


async def suggest_book_chapter_goals(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    req: BookChapterGoalSuggestRequest,
) -> BookChapterGoalSuggestResponse:
    """AI-fill learning goals, key concepts, and estimated study minutes for newly added or placeholder chapters."""
    with store.transaction(write=False) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        target = resolve_book_runtime_target(conn, book.config, req, prefer_fast=True)
        query_hint = " ".join(f"{c.title} {c.hint}".strip() for c in req.chapters)
        goal_budget = resolve_target_grounding_budget(target, 12, 6000)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=_book_sources(conn, book),
            conversation_ids=book.conversation_ids,
            allow_empty_evidence=book.config.get("allow_free_generation") is True,
            budget=goal_budget,
            query_hint=query_hint or book.title,
        )

    depth_meta = BOOK_DEPTH_META.get(book.depth_preset, BOOK_DEPTH_META["standard"])
    effective_book_title = req.book_title.strip() or book.title
    toc_titles = req.outline_titles or [c.title for c in book.chapters]
    toc_preview = "\n".join(f"  第 {i} 章：{t}" for i, t in enumerate(toc_titles, 1))
    requested_lines = "\n".join(
        f"- 第 {c.index} 章《{c.title.strip()}》" + (f"（用户提示：{c.hint.strip()}）" if c.hint.strip() else "")
        for c in req.chapters
    )
    sys_prompt = (
        "你是大学课程教材策划专家。用户正在交互式精讲教材目录中补充或预留新的章节（部分章节可能尚未上传对应课件）。\n"
        "请结合教材整体脉络、既有目录与课程资料，为下面指定的每一章补写：\n"
        "1. `goal`：1–2 句具体清晰的「本章核心学习目标」（点明核心原理、关键方法与常考边界，避免泛泛空话，不超过 120 字）；\n"
        "2. `key_concepts`：3–6 个精准的核心概念/术语词条；\n"
        "3. `estimated_minutes`：结合教材档位给出的建议阅读分钟数（4–45 的整数）。\n"
        "请严格按照 JSON Schema 输出 `items` 数组，每一项的 `index` 与输入章节序号一一对应。"
    )
    user_prompt = (
        f"教材名称：{effective_book_title}\n"
        f"教材档位：{depth_meta['label']}\n"
        f"当前全书目录上下文：\n{toc_preview}\n\n"
        f"需要补全学习目标与核心概念的章节：\n{requested_lines}\n\n"
        + bundle.render_prompt_context(max_chars=goal_budget.max_chars)
    )
    goal_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="short_structured",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=2000,
        step_max_tokens=10240,
        timeout_seconds=120.0,
    )
    with llm_bridge.bind_forge_execution_plan(goal_plan):
        llm_res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            json_schema=_CHAPTER_GOAL_SUGGEST_SCHEMA,
            schema_name="forge_book_chapter_goal_suggest",
            timeout_seconds=goal_plan.timeout_seconds,
            generation_params=goal_plan.to_generation_params(),
        )
    parsed = try_parse_json_object(llm_res.text) or {}
    raw_items = parsed.get("items") if isinstance(parsed.get("items"), list) else []
    by_idx: dict[int, dict[str, Any]] = {}
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        try:
            r_idx = int(raw.get("index") or 0)
        except (TypeError, ValueError):
            continue
        if r_idx > 0:
            by_idx[r_idx] = raw

    items: list[BookChapterGoalSuggestItem] = []
    for req_ch in req.chapters:
        matched = by_idx.get(req_ch.index)
        goal = str((matched or {}).get("goal") or "").strip()[:360]
        if not goal:
            goal = f"系统掌握《{req_ch.title.strip()}》的核心概念、关键机制与典型应用场景。"
        kcs = [
            str(k).strip()[:60]
            for k in ((matched or {}).get("key_concepts") or [])
            if str(k).strip()
        ][:8]
        try:
            mins = max(4, min(45, int((matched or {}).get("estimated_minutes") or depth_meta["minutes"])))
        except (TypeError, ValueError):
            mins = int(depth_meta["minutes"])
        items.append(
            BookChapterGoalSuggestItem(
                index=req_ch.index,
                title=req_ch.title.strip()[:120],
                goal=goal,
                key_concepts=kcs,
                estimated_minutes=mins,
            )
        )
    return BookChapterGoalSuggestResponse(
        items=items,
        model=llm_res.model,
        provider_name=llm_res.provider_name,
    )


def update_book_config(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    req: BookConfigUpdateRequest,
) -> BookDetailResponse:
    """Update book default writing style, custom style note, or depth preset (for future chapters & companion Q&A)."""
    current = get_book_detail(conn, notebook_id, book_id)
    cfg = dict(current.config)
    next_depth = current.depth_preset
    if req.writing_style is not None:
        cfg["writing_style"] = _normalize_writing_style(req.writing_style)
    if req.custom_style_note is not None:
        cfg["custom_style_note"] = req.custom_style_note.strip()[:160]
    if req.depth_preset is not None:
        next_depth = req.depth_preset
        cfg["depth_preset"] = next_depth
    if req.widget_mode is not None:
        cfg["widget_mode"] = req.widget_mode
    now = utc_now()
    conn.execute(
        """
        UPDATE forge_books
        SET depth_preset = ?, config_json = ?, updated_at = ?
        WHERE id = ? AND notebook_id = ?
        """,
        (next_depth, json.dumps(cfg, ensure_ascii=False), now, book_id, notebook_id),
    )
    return get_book_detail(conn, notebook_id, book_id)


def switch_book_chapter_style(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    req: BookChapterStyleSwitchRequest,
) -> BookDetailResponse:
    """Instant zero-LLM switch to an already-generated style snapshot of this chapter, preserving current edits."""
    brow = conn.execute(
        "SELECT config_json, meta_json FROM forge_books WHERE id = ? AND notebook_id = ?",
        (book_id, notebook_id),
    ).fetchone()
    if brow is None:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的交互式精讲教材。")
    crow = conn.execute(
        "SELECT id, status, compiled_model FROM forge_book_chapters WHERE id = ? AND book_id = ? AND notebook_id = ?",
        (chapter_id, book_id, notebook_id),
    ).fetchone()
    if crow is None:
        raise WorkspaceError(404, "forge_chapter_not_found", "未找到对应的教材章节。")
    if str(crow["status"] or "") != "ready":
        raise WorkspaceError(409, "forge_chapter_not_ready", "本章尚未编译完成，请先按所选风格编排本章。")

    target_style = _normalize_writing_style(req.writing_style)
    bcfg = json.loads(brow["config_json"] or "{}")
    bmeta = json.loads(brow["meta_json"] or "{}")
    ch_styles = dict(bmeta.get("chapter_styles") or {})
    current_style = _normalize_writing_style(ch_styles.get(chapter_id) or bcfg.get("writing_style"))
    if target_style == current_style:
        return get_book_detail(conn, notebook_id, book_id)

    all_variants = dict(bmeta.get("chapter_style_variants") or {})
    ch_variants = dict(all_variants.get(chapter_id) or {})
    target_variant = ch_variants.get(target_style)
    if not isinstance(target_variant, dict) or not target_variant.get("blocks"):
        style_label = BOOK_WRITING_STYLE_META[target_style]["label"]
        raise WorkspaceError(
            404,
            "forge_style_variant_not_found",
            f"本章尚未生成「{style_label}」版本，请先调用 AI 生成。",
        )

    now = utc_now()
    # Snapshot current active blocks (with any user edits/rewrites) before switching away!
    current_blocks = _serialize_chapter_blocks_snapshot(conn, chapter_id)
    if current_blocks:
        _upsert_chapter_style_snapshot(
            bmeta,
            chapter_id,
            current_style,
            current_blocks,
            compiled_model=str(crow["compiled_model"] or ""),
            updated_at=now,
        )

    existing_looseleaf = conn.execute(
        """
        SELECT id FROM forge_book_blocks
        WHERE chapter_id = ? AND block_type = 'looseleaf_ref'
        ORDER BY block_index ASC
        """,
        (chapter_id,),
    ).fetchall()
    conn.execute(
        "DELETE FROM forge_book_blocks WHERE chapter_id = ? AND block_type != 'looseleaf_ref'",
        (chapter_id,),
    )

    next_idx = 1
    for blk in target_variant["blocks"]:
        if not isinstance(blk, dict):
            continue
        b_id = str(blk.get("id") or uuid.uuid4())
        conn.execute(
            """
            INSERT INTO forge_book_blocks (
                id, chapter_id, book_id, notebook_id, block_index, block_type,
                title, content_json, source_refs_json, revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                b_id,
                chapter_id,
                book_id,
                notebook_id,
                next_idx,
                str(blk.get("block_type") or "concept"),
                str(blk.get("title") or ""),
                json.dumps(blk.get("content") or {}, ensure_ascii=False),
                json.dumps(blk.get("source_refs") or [], ensure_ascii=False),
                int(blk.get("revision") or 1),
                str(blk.get("created_at") or now),
                str(blk.get("updated_at") or now),
            ),
        )
        next_idx += 1

    for lr in existing_looseleaf:
        conn.execute(
            "UPDATE forge_book_blocks SET block_index = ?, updated_at = ? WHERE id = ?",
            (next_idx, now, str(lr["id"])),
        )
        next_idx += 1

    ch_styles[chapter_id] = target_style
    bmeta["chapter_styles"] = ch_styles
    restored_model = str(target_variant.get("compiled_model") or crow["compiled_model"] or "")
    conn.execute(
        "UPDATE forge_book_chapters SET compiled_model = ?, updated_at = ? WHERE id = ?",
        (restored_model, now, chapter_id),
    )
    conn.execute(
        "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(bmeta, ensure_ascii=False), now, book_id),
    )
    return get_book_detail(conn, notebook_id, book_id)


# ---------- Step 2 & 3: On-Demand Chapter Compilation & Circuit Breaker ----------


def _block_versions(chapter: BookChapterResponse) -> dict[str, int]:
    # Loose leaves survive recompilation and do not belong to a style snapshot.
    return {b.id: b.revision for b in chapter.blocks if b.block_type != "looseleaf_ref"}


def manuscript_conflict() -> WorkspaceError:
    return WorkspaceError(
        409, "forge_manuscript_changed",
        "章节内容已更新，已保留最新修改，本次未覆盖正文。如需重新生成，请查看最新内容后再发起重编。",
    )


_BOOK_TARGET_DELETED_CODES: frozenset[str] = frozenset({
    "forge_asset_not_found",
    "forge_chapter_not_found",
    "forge_block_not_found",
    "forge_widget_not_found",
    "forge_target_deleted",
    "notebook_not_found",
})


@contextmanager
def _chapter_publish_transaction(
    store: WorkspaceStore, chapter: BookChapterResponse, style: BookWritingStyle, *, roster: set[str],
) -> Iterator[tuple[sqlite3.Connection, dict, dict, dict, list[dict[str, Any]]]]:
    """Compare and replace under the same write lock, without holding it during generation."""
    with store.transaction(write=True) as conn:
        row = conn.execute(
            "SELECT config_json, meta_json FROM forge_books WHERE id = ?", (chapter.book_id,)
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "forge_target_deleted", "目标精讲教材已被删除，编排结果未写回。")
        ch_exists = conn.execute(
            "SELECT 1 FROM forge_book_chapters WHERE id = ? AND book_id = ?",
            (chapter.id, chapter.book_id),
        ).fetchone()
        if ch_exists is None:
            raise WorkspaceError(404, "forge_chapter_not_found", "目标教材章节已被删除，编排结果未写回。")
        config = json.loads(row["config_json"] or "{}")
        meta = json.loads(row["meta_json"] or "{}")
        styles = dict(meta.get("chapter_styles") or {})
        active = _normalize_writing_style(styles.get(chapter.id) or config.get("writing_style"))
        blocks = _serialize_chapter_blocks_snapshot(conn, chapter.id)
        # A different style keeps the latest active blocks in their own switchable snapshot.
        current_ids = {r[0] for r in conn.execute(
            "SELECT id FROM forge_book_chapters WHERE book_id = ?", (chapter.book_id,)
        )}
        if current_ids == roster and (
            active != style or {b["id"]: b["revision"] for b in blocks} == _block_versions(chapter)
        ):
            yield conn, config, meta, styles, blocks
            return
        conn.execute(
            "UPDATE forge_book_chapters SET status = ?, updated_at = ? WHERE id = ? AND status = 'compiling'",
            ("ready" if blocks else "pending", utc_now(), chapter.id),
        )
        _recompute_book_status(conn, chapter.book_id)
    # Raising inside the transaction would roll back the restored reading state.
    raise manuscript_conflict()


def _verified_book_refs(
    refs: list[str], chunks: list[GroundedChunk], versions: dict[str, int],
) -> list[str]:
    """Resolve only an actual excerpt number or an unambiguous exact filename."""
    verified = []
    for ref in refs:
        key = re.fullmatch(r"(?:S([1-9]\d*)|\[S([1-9]\d*)\])", ref, re.I)
        if key:
            index = int(key[1] or key[2]) - 1
            if index >= len(chunks):
                continue
            chunk = chunks[index]
            label = f"{chunk.filename} v{versions[chunk.source_id]} · {chunk.locator_label}"
        else:
            ids = {chunk.source_id for chunk in chunks if chunk.filename == ref}
            if len(ids) != 1:
                continue
            label = f"{ref} v{versions[next(iter(ids))]}"
        verified.append(label)
    return verified


async def compile_book_chapter(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    req: BookChapterCompileRequest | None = None,
    *,
    on_stage: Any = None,
    expected_versions: dict[str, int] | None = None,
    on_chapter_manuscript_saved: Callable[[str], None] | None = None,
) -> BookDetailResponse:
    recover_interrupted_study_books(store)
    with _track_active_book_compile(book_id, chapter_id):
        return await _chapter_operation(
            store,
            notebook_id,
            book_id,
            chapter_id,
            req,
            preview=False,
            on_stage=on_stage,
            expected_versions=expected_versions,
            on_chapter_manuscript_saved=on_chapter_manuscript_saved,
        )


def _chapter_allowance(total: int, count: int, million: bool, previous=()) -> int:
    # Stable slots including skipped chapters. Subsets, retries and parallel
    # workers cannot borrow another chapter's share of the manuscript.
    # On outline expansion protect the largest saved version of each chapter
    # before sharing the remainder. Writes within these slots cannot shrink
    # a concurrent chapter's allocation, regardless of completion order.
    remaining, slots = total, max(1, count)
    for used in sorted(previous, reverse=True):
        if used <= remaining // slots:
            break
        remaining -= used
        slots -= 1
        if not slots:
            return 0
    return min(remaining // slots, 100000 if million else 50000,
               (400000 if million else 200000) // max(1, count))


def chapter_material_budget(book, target):
    base = resolve_target_grounding_budget(target, 20, 12000)
    wire = with_quiz_budget(base, target, "extended", ceiling=profile_output_ceiling("long_document"))
    million = wire.token_limit is not None
    # Older books lack the outline model attestation. Keep a conservative pool.
    total = 400000 if book.meta.get("material_pool") == 400000 else 200000
    count = len(book.chapters)
    usage = book.meta.get("material_usage", {})
    previous = [usage.get(ch.id, 0) for ch in book.chapters]
    limit = _chapter_allowance(total, count, million, previous)
    limit = min(limit, wire.token_limit or limit, _input_limit(getattr(target, "cfg", None), limit))
    if limit < 1024:
        raise WorkspaceError(422, "book_budget_exceeded", "本章资料额度不足，请缩小目录或更换模型。")
    # Include citation labels (1.25 x 1.25 with rounding). Keep chapter selection
    # atomic instead of pruning individual chunks after grouping examples.
    budget = replace(base, max_chars=min(base.max_chars, (limit - 4) * 16 // 25))
    return budget, replace(wire, token_limit=limit), dict(
        book_tokens=total, chapter_tokens=limit, chapter_count=count,
        million_window=million, method="conservative_estimate",
    )


async def _chapter_operation(
    store: WorkspaceStore, notebook_id: str, book_id: str, chapter_id: str,
    req: BookChapterCompileRequest | None, *, preview: bool,
    preview_trace: Any = None,
    on_stage: Any = None, expected_versions: dict[str, int] | None = None,
    on_chapter_manuscript_saved: Callable[[str], None] | None = None,
) -> Any:
    req = req or BookChapterCompileRequest()
    with store.transaction(write=False) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        chapter = next((c for c in book.chapters if c.id == chapter_id), None)
        if chapter is None:
            raise WorkspaceError(404, "forge_chapter_not_found", "未找到对应的教材章节。")
        if not preview and chapter.status == "ready" and not req.force and chapter.blocks:
            return book
        if expected_versions is not None and expected_versions != _block_versions(chapter):
            raise manuscript_conflict()
        prev_status = chapter.status
        had_blocks = bool(chapter.blocks)
        target = resolve_book_runtime_target(conn, book.config, req, prefer_fast=False)
        instruction = req.extra_instruction.strip() or str(book.config.get("extra_prompt") or "").strip()
        query_hint = " ".join(
            p for p in (chapter.title, chapter.goal, " ".join(chapter.key_concepts), instruction) if p
        )
        ch_budget, chapter_wire, allowance = chapter_material_budget(book, target)
        effective_style = _normalize_writing_style(req.writing_style or book.config.get("writing_style"))
        effective_custom_note = (
            req.custom_style_note
            if req.custom_style_note is not None
            else str(book.config.get("custom_style_note") or "")
        )
        style_directive, allow_visuals, allow_interactive = _build_writing_style_directives(
            conn, notebook_id, effective_style, custom_style_note=effective_custom_note
        )

    depth_meta = BOOK_DEPTH_META.get(book.depth_preset, BOOK_DEPTH_META["standard"])
    effective_widget_mode = _resolve_book_widget_mode(
        book.depth_preset,
        req.widget_mode or book.config.get("widget_mode"),
        allow_interactive=allow_interactive,
    )
    toc_lines = "\n".join(
        f"  第 {c.chapter_index} 章：{c.title}（{'重点深讲' if c.priority_flag == 'focus' else '常规'}｜{'跳过' if c.status == 'skipped' else '正文'}）"
        for c in book.chapters
    )
    focus_note = (
        "\n本章标记为「重点深讲」：适度加强易错点对比、关键推导与典型例题。"
        if chapter.priority_flag == "focus"
        else ""
    )
    grounding_rule = (
        "自由创作模式：围绕本章主题写出系统清晰的大学精讲内容。"
        if book.config.get("allow_free_generation") is True
        else "严格依据下方课程原件编写，公式、定义与例题条件忠于课件，每块填写 `source_refs` 标注所用摘录号（如 S1）；资料未说明的要求须明确写出缺少依据，不得猜测。"
    )

    visual_rule = (
        "仅在流程/状态机/对比趋势确需配图时，在 `markdown` 内自然插入简洁合法的 ```` ```mermaid ````（优先纵向 `flowchart TD`，节点≤14字）或 ```` ```chart ```` 代码块。"
        if allow_visuals
        else "学习者偏好纯文本优先：以清晰段落与精炼表格讲解，减少额外配图。"
    )
    if effective_widget_mode == "off":
        widget_rule = "交互微件：本章关闭交互微件，`widget_placeholders` 一律填 `[]`，严禁在 `markdown` 内输出 `widget` 或 HTML/JS 代码块。"
    else:
        widget_rule = (
            "交互微件（解耦占位，全章最多 0–1 处，深度版最多 2 处）：正文 `markdown` 保持纯净，严禁在 JSON 字符串内手写 HTML/JS `widget` 代码！"
            "仅在纯文字难以建立直觉的核心难点小节，于该 `concept` 块的 `widget_placeholders` 填入轻量占位 "
            '`{"widget_id":"w-1","title":"标题","goal":"互动目标与可调参数"}`，系统将由独立步骤生成并安全挂回。'
        )

    use_strict_schema = llm_bridge.target_supports_strict_json_schema(target)
    contract_body = (
        "按以下顺序输出 `blocks` 数组（不再单独拆 `worked_example` 块，例题融入对应 `concept` 小节）：\n"
        "1. `intro`（第 1 块，必选）：2–3 句开篇导语 + 严格 3 条凝练核心定锚（禁空话）+ 可选前置衔接。\n"
        f"2. `concept`（{depth_meta['section_range']}）：流畅完整正文（公式 `$...$`/`$$...$$`、对比表、`>` 易错引文、自然融入 `### 典型例题`，每小节用 `==重点==` 标亮 1–3 处短结论，勿在公式或代码内用 `==`）。\n"
        "3. `checkpoint_quiz`（1 块）：2–4 道紧扣本章的单选/判断检测题（含答案与精炼解析）。\n"
        "4. `flashcards`（1 块）：由你根据本章核心记忆点自主决定张数（约 3–8 张高价值记忆卡，`qa` 或 `cloze` 用 `{{c1::关键词}}`）。\n"
        f"- {visual_rule}\n- {widget_rule}\n"
        + ("" if use_strict_schema else f"\n{_BOOK_COMPACT_JSON_CONTRACT}")
    )

    sys_prompt = assemble_forge_prompt(
        goal="你是大学精装精讲教材作者，正在逐章撰写结构连贯、图文自然混排、重点突出的高质量课程教材。",
        grounding=grounding_rule,
        style=style_directive,
        depth=f"{depth_meta['label']}（目标篇幅：{depth_meta['word_range']}）：{depth_meta['prompt']}{focus_note}",
        output_contract=contract_body,
        done_criteria="至少包含 1 块 `intro` 与 1 块完整 `concept` 正文，每块必填字段完整无残缺；正文不塞原始 HTML/JS 交互微件源码。",
        extras=(CONDENSED_TYPESETTING_RULES,),
    )

    user_prompt = (
        f"教材名称：{book.title}\n"
        f"教材档位：{depth_meta['label']}（{depth_meta['word_range']}）\n"
        f"全书目录：\n{toc_lines}\n\n"
        f"【当前编写目标】第 {chapter.chapter_index} 章：{chapter.title}\n"
        f"本章学习目标：{chapter.goal}\n"
        f"本章核心概念：{', '.join(chapter.key_concepts) if chapter.key_concepts else '由资料提炼'}\n"
        + (f"用户补充要求：{instruction}\n" if instruction else "")
        + "\n"
    )
    # Budget the actual instructions, table of contents and structured output contract
    # before selecting passages. Leave room for at least one complete output unit.
    schema_cost = estimate_text_tokens(json.dumps(_CHAPTER_BLOCKS_JSON_SCHEMA, ensure_ascii=False)) if use_strict_schema else 0
    if ch_budget.context_window:
        ctx = ch_budget.context_window
        fixed = estimate_text_tokens(sys_prompt) + estimate_text_tokens(user_prompt) + schema_cost + 128
        reserve = min(int(depth_meta.get("estimated_content_tokens") or 9000), max(1536, int(ctx * .45)))
        available = ctx - fixed - reserve - min(2048, max(512, int(ctx * .02)))
        if available < 500:
            raise WorkspaceError(400, "book_context_small", "本章要求和输出预留已占满窗口，请缩短要求或换用更大窗口。")
        ch_budget = replace(ch_budget, max_chars=min(ch_budget.max_chars, int(available / 1.25)))
    with store.transaction(write=False) as conn:
        current = conn.execute(
            "SELECT revision FROM forge_books WHERE notebook_id = ? AND id = ?", (notebook_id, book_id)
        ).fetchone()
        if not current or current["revision"] != book.revision:
            raise manuscript_conflict()
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=_book_sources(conn, book, req.source_ids),
            chapter_topic=chapter.title,
            chapter_concepts=chapter.key_concepts,
            required_sources=req.source_ids is not None,
            conversation_ids=book.conversation_ids,
            allow_empty_evidence=book.config.get("allow_free_generation") is True,
            budget=ch_budget,
            cached_embeddings_only=preview,
            preview_trace=preview_trace,
            query_hint=query_hint or book.title,
            coverage_hint=instruction,
        )
    context = bundle.render_prompt_context(max_chars=ch_budget.max_chars)
    allowance["used_tokens"] = EstimatedCounter.estimate(context)
    if allowance["used_tokens"] > allowance["chapter_tokens"]:
        raise WorkspaceError(422, "book_budget_exceeded", "本章资料及出处超过额度，请缩小范围。")
    versions = book.meta.get("source_versions", {})
    evidence = []
    for number, chunk in enumerate(bundle.chunks, 1):
        if f"[S{number}] {chunk.filename} ({chunk.locator_label}):\n{chunk.text}" not in context:
            raise WorkspaceError(400, "book_evidence_cut", "摘录无法完整放入本次请求，请缩小范围。")
        page = re.fullmatch(r"第 (\d+) 页(?:幻灯片)?", chunk.locator_label)
        evidence.append({"id": chunk.source_id, "filename": chunk.filename,
                         "version": versions[chunk.source_id], "location": chunk.locator_label,
                         "page": int(page[1]) if page else None, "excerpt": chunk.text[:120]})
    gaps = list(dict.fromkeys(bundle.chapter_gaps))[:6]
    if not bundle.free_generation:
        body = "\n".join(c.text.lower() for c in bundle.chunks)
        for part in re.split(r"[，。！？、,;；\n]|以及|及", instruction):
            part = part.strip()
            if len(part) >= 3 and not any(part[i:i+2].lower() in body for i in range(len(part)-1)):
                gaps.append(f"摘录中未找到对应字词，请核对：{part[:80]}")
        for concept in chapter.key_concepts:
            if concept.strip() and concept.lower() not in body:
                gaps.append(f"摘录中未找到概念原词：{concept}")
        if chapter.title.lower() not in body:
            gaps.append("摘录中没有完整章名，请核对内容是否对应本章。")

    if gaps:
        warning = "【资料缺口】以下要求或原词未能完整核对，请明确标出缺少的依据，禁止编造事实或出处。\n"
        room = ch_budget.max_chars - len(context) - len(warning) - 1
        if room < 0:
            raise WorkspaceError(400, "book_evidence_cut", "窗口不足以同时容纳原文和缺口说明，请缩小范围。")
        user_prompt += warning + "\n".join(gaps)[:min(room, 800)] + "\n"
    user_prompt += context

    if preview:
        scope = req.source_ids if req.source_ids is not None else book.source_ids
        if preview_trace is not None:
            preview_trace.bind(bundle, ch_budget, book.config, user_prompt, sys_prompt)
        return {
            "title": chapter.title, "revision": book.revision, "sources": evidence, "gaps": gaps,
            "versions": {sid: versions[sid] for sid in scope},
            "budget": allowance,
            "max_chars": ch_budget.max_chars, "max_chunks": ch_budget.max_chunks,
        }

    chapter_timeout = (
        1200.0
        if llm_bridge.is_high_reasoning_effort(target.reasoning_effort)
        else 900.0
    )
    chapter_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="long_document",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=int(depth_meta.get("estimated_content_tokens") or 9000),
        timeout_seconds=chapter_timeout,
        compact_schema_contract=not use_strict_schema,
    )
    # Mark compiling & clear any stale chapter error / book pause_reason immediately
    with store.transaction(write=True) as conn:
        now_start = utc_now()
        conn.execute(
            "UPDATE forge_book_chapters SET status = 'compiling', error_message = '', updated_at = ? WHERE id = ?",
            (now_start, chapter_id),
        )
        if book.status in ("outline_draft", "paused_error"):
            brow_start = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
            bmeta_start = json.loads((brow_start["meta_json"] if brow_start else None) or "{}")
            bmeta_start["consecutive_failures"] = 0
            bmeta_start.pop("pause_reason", None)
            conn.execute(
                "UPDATE forge_books SET status = 'compiling', meta_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(bmeta_start, ensure_ascii=False), now_start, book_id),
            )

    if on_stage:
        on_stage(
            "generating",
            f"正在由 {target.display_label} 编排第 {chapter.chapter_index} 章《{chapter.title}》…",
            45,
            _format_target_label(target),
        )

    max_chapter_attempts = 3
    max_format_retries = 1
    total_attempts_used = 0
    transient_retries_used = 0
    format_retries_used = 0
    try:
        while True:
            remaining_calls = max(1, max_chapter_attempts - total_attempts_used)
            retry_limit_for_call = max(0, remaining_calls - 1)
            with (
                quiz_request(chapter_wire),
                llm_bridge.bind_forge_execution_plan(chapter_plan),
                llm_bridge.bind_forge_retry_limit(retry_limit_for_call),
            ):
                llm_res = await llm_bridge.call_forge_llm_with_runtime(
                    target,
                    system_instructions=sys_prompt,
                    user_prompt=user_prompt,
                    json_schema=_CHAPTER_BLOCKS_JSON_SCHEMA,
                    schema_name="forge_book_chapter_compile",
                    timeout_seconds=chapter_plan.timeout_seconds,
                    generation_params=chapter_plan.to_generation_params(),
                )
            attempts_this_call = max(1, int(getattr(llm_res, "attempts_used", 1) or 1))
            total_attempts_used += attempts_this_call
            transient_retries_used += max(0, attempts_this_call - 1)
            try:
                parsed = try_parse_json_object(llm_res.text)
                normalized = validate_and_normalize_book_blocks(
                    parsed,
                    model_name=llm_res.model,
                    allow_widget_placeholders=(effective_widget_mode != "off"),
                    truncated=llm_res.truncated,
                )
                break
            except WorkspaceError as parse_exc:
                if (
                    parse_exc.code == "forge_invalid_model_output"
                    and not llm_res.truncated
                    and format_retries_used < max_format_retries
                    and total_attempts_used < max_chapter_attempts
                ):
                    format_retries_used += 1
                    if on_stage:
                        on_stage(
                            "generating",
                            f"第 {chapter.chapter_index} 章返回结构偶发瑕疵，正在自动重试（第 {format_retries_used}/{max_format_retries} 次）…",
                            48,
                            _format_target_label(target),
                        )
                    continue
                raise
    except asyncio.CancelledError:
        restored_status: ChapterStatus = (
            "ready" if (prev_status == "ready" and had_blocks) else ("pending" if prev_status == "compiling" else prev_status)
        )
        with store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE forge_book_chapters SET status = ?, updated_at = ? WHERE id = ?",
                (restored_status, utc_now(), chapter_id),
            )
            _recompute_book_status(conn, book_id)
        raise
    except Exception as exc:
        transient_retries_used += max(0, int(getattr(exc, "retry_attempts", 0) or 0))
        total_retries = transient_retries_used + format_retries_used
        base_msg = str(getattr(exc, "message", None) or str(exc) or "章节编译失败").strip()
        if total_retries > 0 and not base_msg.startswith("已自动重试"):
            err_msg = f"已自动重试 {total_retries} 次仍失败：{base_msg}"
        else:
            err_msg = base_msg
        with store.transaction(write=True) as conn:
            # The attempt failed, but an existing manuscript remains readable and
            # must not be selected by the next batch of pending/failed chapters.
            keep_draft = conn.execute(
                "SELECT 1 FROM forge_book_blocks WHERE chapter_id = ? AND block_type != 'looseleaf_ref' LIMIT 1",
                (chapter_id,),
            ).fetchone() is not None
            conn.execute(
                "UPDATE forge_book_chapters SET status = ?, error_message = ?, updated_at = ? WHERE id = ?",
                ("ready" if keep_draft else "failed", "" if keep_draft else str(err_msg)[:400], utc_now(), chapter_id),
            )
            _recompute_book_status(conn, book_id)
        raise

    now = utc_now()
    compiled_model_label = f"{llm_res.provider_name} · {llm_res.model}"
    with _chapter_publish_transaction(
        store, chapter, effective_style, roster={c.id for c in book.chapters},
    ) as tx:
        llm_bridge.require_commit_login(llm_res)
        conn, bcfg, bmeta, ch_styles, prev_blocks_snap = tx
        usage = bmeta.setdefault("material_usage", {})
        usage[chapter_id] = max(usage.get(chapter_id, 0), allowance["used_tokens"])
        # Preserve previous style version as a switchable snapshot BEFORE replacing active blocks!
        if prev_blocks_snap:
            prev_style = _normalize_writing_style(ch_styles.get(chapter_id) or bcfg.get("writing_style"))
            if prev_style != effective_style:
                prev_crow = conn.execute(
                    "SELECT compiled_model, updated_at FROM forge_book_chapters WHERE id = ?",
                    (chapter_id,),
                ).fetchone()
                _upsert_chapter_style_snapshot(
                    bmeta,
                    chapter_id,
                    prev_style,
                    prev_blocks_snap,
                    compiled_model=str(prev_crow["compiled_model"] or "") if prev_crow else "",
                    updated_at=str(prev_crow["updated_at"] or now) if prev_crow else now,
                )

        # Preserve any user-attached looseleaf_ref blocks across recompilation!
        existing_looseleaf = conn.execute(
            """
            SELECT id, title, content_json, source_refs_json, created_at
            FROM forge_book_blocks
            WHERE chapter_id = ? AND block_type = 'looseleaf_ref'
            ORDER BY block_index ASC
            """,
            (chapter_id,),
        ).fetchall()
        conn.execute(
            "DELETE FROM forge_book_blocks WHERE chapter_id = ? AND block_type != 'looseleaf_ref'",
            (chapter_id,),
        )
        next_idx = 1
        new_blocks_snap: list[dict[str, Any]] = []
        for btype, btitle, bcontent, brefs in normalized:
            verified = _verified_book_refs(brefs, bundle.chunks, versions)
            if len(verified) < len(brefs) and "已移除无法对应本次摘录的出处，请核对原文。" not in gaps:
                gaps.append("已移除无法对应本次摘录的出处，请核对原文。")
            brefs = verified
            new_bid = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO forge_book_blocks (
                    id, chapter_id, book_id, notebook_id, block_index, block_type,
                    title, content_json, source_refs_json, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    new_bid,
                    chapter_id,
                    book_id,
                    notebook_id,
                    next_idx,
                    btype,
                    btitle,
                    json.dumps(bcontent, ensure_ascii=False),
                    json.dumps(brefs, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            new_blocks_snap.append(
                {
                    "id": new_bid,
                    "block_index": next_idx,
                    "block_type": btype,
                    "title": btitle,
                    "content": bcontent,
                    "source_refs": brefs,
                    "revision": 1,
                    "created_at": now,
                    "updated_at": now,
                }
            )
            next_idx += 1

        for lr in existing_looseleaf:
            conn.execute(
                "UPDATE forge_book_blocks SET block_index = ?, updated_at = ? WHERE id = ?",
                (next_idx, now, str(lr["id"])),
            )
            next_idx += 1

        conn.execute(
            """
            UPDATE forge_book_chapters
            SET status = 'ready', error_message = '', compiled_model = ?,
                revision = revision + 1, updated_at = ?
            WHERE id = ?
            """,
            (compiled_model_label, now, chapter_id),
        )
        # Save newly compiled style snapshot & track active style in book meta (zero schema migration!)
        _upsert_chapter_style_snapshot(
            bmeta,
            chapter_id,
            effective_style,
            new_blocks_snap,
            compiled_model=compiled_model_label,
            updated_at=now,
        )
        bmeta.setdefault("chapter_evidence", {}).setdefault(chapter_id, {})[effective_style] = {
            "sources": evidence, "gaps": gaps, "selection": req.source_ids, "budget": allowance,
        }
        ch_styles[chapter_id] = effective_style
        bmeta["chapter_styles"] = ch_styles
        bmeta["editorial_version"] = 2
        # Always persist the actual model & reasoning effort used to compile this chapter
        # so subsequent chapters / batch compile inherit this book's exact model & effort!
        bcfg.update(_runtime_to_model_config(target, actual_model=llm_res.model))
        bmeta["provider"] = llm_res.provider_name
        bmeta["model"] = llm_res.model
        bmeta["consecutive_failures"] = 0
        bmeta.pop("pause_reason", None)
        if req.save_as_book_default and req.writing_style:
            bcfg["writing_style"] = effective_style
            if req.custom_style_note is not None:
                bcfg["custom_style_note"] = req.custom_style_note.strip()[:160]
        conn.execute(
            "UPDATE forge_books SET config_json = ?, meta_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(bcfg, ensure_ascii=False), json.dumps(bmeta, ensure_ascii=False), now, book_id),
        )
        # Update last_chapter_id if not set
        rs = _ensure_reader_state_row(conn, book_id, notebook_id)
        if not rs["last_chapter_id"]:
            conn.execute(
                "UPDATE forge_book_reader_state SET last_chapter_id = ?, updated_at = ? WHERE book_id = ?",
                (chapter_id, now, book_id),
            )
        _recompute_book_status(conn, book_id)
        compiled_book = get_book_detail(conn, notebook_id, book_id)

    if on_chapter_manuscript_saved is not None:
        on_chapter_manuscript_saved(chapter_id)

    # Optional decoupled widget step: ONLY when widget_mode == "auto"; model failures
    # NEVER fail the chapter, but deleting the book/chapter/block/widget mid-flight MUST abort!
    if effective_widget_mode == "auto":
        compiled_book = await complete_pending_chapter_widgets(
            store,
            notebook_id,
            book_id,
            chapter_id,
            req,
            on_stage=on_stage,
            target_label=_format_target_label(target),
            fail_soft=True,
        )

    return compiled_book


async def complete_pending_chapter_widgets(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    req: BookChapterCompileRequest | BookCompileAllRequest | BookWidgetGenerateRequest | None = None,
    *,
    on_stage: Any = None,
    target_label: str = "",
    fail_soft: bool = True,
) -> BookDetailResponse:
    """Complete only pending/failed decoupled interactive widgets of an already-compiled chapter without rewriting its manuscript."""
    with store.transaction(write=False) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        chapter = next((c for c in book.chapters if c.id == chapter_id), None)
        if chapter is None:
            raise WorkspaceError(404, "forge_chapter_not_found", "目标教材章节已被删除，微件生成已中止。")
        if not target_label:
            rt = resolve_book_runtime_target(conn, book.config, req, prefer_fast=False)
            target_label = _format_target_label(rt)

    ready_widgets = 0
    pending_widgets: list[tuple[str, str]] = []
    for blk in chapter.blocks:
        if blk.block_type != "concept":
            continue
        for w in (blk.content.get("widgets") or []):
            if not isinstance(w, dict) or not w.get("widget_id"):
                continue
            status = str(w.get("status") or "")
            has_html = bool(str(w.get("html") or "").strip())
            if status == "ready" and has_html:
                ready_widgets += 1
            elif status in ("placeholder", "failed") and not has_html:
                pending_widgets.append((blk.id, str(w["widget_id"])))

    remaining_cap = max(0, 2 - ready_widgets)
    selected_widgets = pending_widgets[:remaining_cap]
    w_req = BookWidgetGenerateRequest(
        provider_kind=getattr(req, "provider_kind", None) if req else None,
        provider_id=getattr(req, "provider_id", None) if req else None,
        recipient_revision=getattr(req, "recipient_revision", None) if req else None,
        model=getattr(req, "model", None) if req else None,
        reasoning_effort=getattr(req, "reasoning_effort", None) if req else None,
    )
    compiled_book = book
    for idx_w, (blk_id, wid) in enumerate(selected_widgets, 1):
        if on_stage:
            on_stage(
                "generating",
                f"正在独立生成第 {chapter.chapter_index} 章互动微件（{idx_w}/{len(selected_widgets)}）…",
                88,
                target_label,
            )
        try:
            compiled_book = await generate_book_block_widget(
                store,
                notebook_id,
                book_id,
                chapter_id,
                blk_id,
                wid,
                w_req,
                fail_soft=fail_soft,
            )
        except asyncio.CancelledError:
            raise
        except WorkspaceError as ws_exc:
            if ws_exc.code in _BOOK_TARGET_DELETED_CODES:
                raise WorkspaceError(404, "forge_target_deleted", ws_exc.message or "目标教材或学习块已被删除，微件生成已中止。") from ws_exc
            if not fail_soft:
                raise
            _LOGGER.warning("Optional StudyBook widget %s skipped after error: %s", wid, ws_exc)
        except Exception as w_exc:
            if not fail_soft:
                raise
            _LOGGER.warning("Optional StudyBook widget %s skipped after error: %s", wid, w_exc)

    with store.transaction(write=False) as conn:
        latest_book = get_book_detail(conn, notebook_id, book_id)
        if not any(c.id == chapter_id for c in latest_book.chapters):
            raise WorkspaceError(404, "forge_chapter_not_found", "目标教材章节已被删除，微件生成已中止。")
        return latest_book


def _extract_widget_html_fragment(raw_text: str) -> str:
    text = str(raw_text or "").strip()
    if not text:
        return ""
    fence = re.search(r"```(?:widget|html|htm)?\s*\n([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence and fence.group(1).strip():
        text = fence.group(1).strip()
    return text.strip()


async def _generate_sanitized_widget_html(
    target: ForgeRuntimeTarget,
    *,
    book_title: str,
    chapter_title: str,
    section_title: str,
    section_markdown: str,
    widget_title: str,
    widget_goal: str,
    extra_instruction: str = "",
) -> tuple[str, str]:
    """Generate and deterministically sanitize a standalone interactive widget via code_artifact profile."""
    sys_prompt = assemble_forge_prompt(
        goal="你是教学交互微件工程师，请为精讲教材的单个知识点编写一个轻量、自包含、零外网依赖的纯原生 HTML+CSS+JS 互动演示组件。",
        depth="保持精炼专注（约 60–180 行），浅色纸白背景配合松青强调色 `#145c52`，控件清晰、响应式自适应高度。",
        output_contract=(
            "直接输出纯 HTML+CSS+JS 代码片段（可含 `<style>`、`<div>`、`<script>`），严禁任何外链 CDN、`<iframe>`、`<base>` 或外链图片；"
            "脚本不要依赖 `document.currentScript`，使用明确容器 ID 绑定事件。"
        ),
        done_criteria="用户打开即可交互操作并实时反馈计算/状态结果。",
    )
    user_prompt = (
        f"教材：《{book_title}》 · 章节：《{chapter_title}》 · 小节：《{section_title}》\n"
        f"微件标题：{widget_title}\n"
        f"互动目标：{widget_goal}\n"
        + (f"补充要求：{extra_instruction.strip()}\n" if extra_instruction.strip() else "")
        + f"\n【对应小节正文参考】\n{section_markdown[:2600]}"
    )
    widget_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="code_artifact",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=6000,
        step_max_tokens=32768,
        timeout_seconds=420.0,
    )
    with llm_bridge.bind_forge_execution_plan(widget_plan):
        llm_res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            schema_name="forge_book_widget",
            timeout_seconds=widget_plan.timeout_seconds,
            generation_params=widget_plan.to_generation_params(),
        )
    raw_frag = _extract_widget_html_fragment(llm_res.text)
    clean_html, _warnings = sanitize_source_html(raw_frag)
    if not clean_html or len(clean_html.strip()) < 24 or "<" not in clean_html:
        raise WorkspaceError(502, "forge_invalid_model_output", "互动微件未返回有效的 HTML/JS 代码，请重试。")
    return clean_html.strip()[:40_000], f"{llm_res.provider_name} · {llm_res.model}", llm_res.subscription_login


async def generate_book_block_widget(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
    widget_id: str,
    req: BookWidgetGenerateRequest | None = None,
    *,
    fail_soft: bool = False,
) -> BookDetailResponse:
    """Independently generate, sanitize, and attach a decoupled interactive widget to a concept block."""
    req = req or BookWidgetGenerateRequest()
    with store.transaction(write=False) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        chapter = next((c for c in book.chapters if c.id == chapter_id), None)
        if chapter is None:
            raise WorkspaceError(404, "forge_chapter_not_found", "未找到对应的教材章节。")
        block = next((b for b in chapter.blocks if b.id == block_id), None)
        if block is None or block.block_type != "concept":
            raise WorkspaceError(404, "forge_block_not_found", "未找到支持互动微件的正文小节。")
        widgets_list = [dict(w) for w in (block.content.get("widgets") or []) if isinstance(w, dict)]
        target_widget = next((w for w in widgets_list if str(w.get("widget_id")) == widget_id), None)
        if target_widget is None:
            raise WorkspaceError(404, "forge_widget_not_found", "未找到对应的互动微件占位。")
        target = resolve_book_runtime_target(conn, book.config, req, prefer_fast=False)

    expected_sub_login: Any = None
    if target.kind == "codex_siwc":
        from ... import subscription as _sub

        try:
            expected_sub_login = _sub.current_request_login()
        except _sub.AuthorizationRequired as exc:
            raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc

    sub_login: Any = expected_sub_login
    try:
        widget_res = await _generate_sanitized_widget_html(
            target,
            book_title=book.title,
            chapter_title=chapter.title,
            section_title=block.title,
            section_markdown=str(block.content.get("markdown") or ""),
            widget_title=str(target_widget.get("title") or block.title),
            widget_goal=str(target_widget.get("goal") or ""),
            extra_instruction=req.extra_instruction,
        )
        if len(widget_res) == 3:
            clean_html, model_label, returned_login = widget_res
            if returned_login is not None:
                sub_login = returned_login
        else:
            clean_html, model_label = widget_res
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if llm_bridge.is_fatal_auth_error(exc):
            raise
        if isinstance(exc, WorkspaceError) and exc.code in _BOOK_TARGET_DELETED_CODES:
            raise
        if expected_sub_login is not None:
            llm_bridge.verify_subscription_commit_login(expected_sub_login)
        err_msg = getattr(exc, "message", None) or str(exc) or "互动微件生成失败"
        now_fail = utc_now()
        with store.transaction(write=True) as conn:
            if expected_sub_login is not None:
                llm_bridge.verify_subscription_commit_login(expected_sub_login)
            if not conn.execute(
                "SELECT 1 FROM forge_books WHERE id = ? AND notebook_id = ?",
                (book_id, notebook_id),
            ).fetchone():
                raise WorkspaceError(404, "forge_target_deleted", "目标精讲教材已被删除，微件状态未写回。")
            if not conn.execute(
                "SELECT 1 FROM forge_book_chapters WHERE id = ? AND book_id = ? AND notebook_id = ?",
                (chapter_id, book_id, notebook_id),
            ).fetchone():
                raise WorkspaceError(404, "forge_chapter_not_found", "目标教材章节已被删除，微件状态未写回。")
            row = conn.execute(
                "SELECT content_json FROM forge_book_blocks WHERE id = ? AND chapter_id = ? AND book_id = ? AND notebook_id = ?",
                (block_id, chapter_id, book_id, notebook_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError(404, "forge_block_not_found", "目标教材学习块已被删除，微件状态未写回。")
            cdict = json.loads(row["content_json"] or "{}")
            wlist = [dict(w) for w in (cdict.get("widgets") or []) if isinstance(w, dict)]
            matched_fail = False
            for w in wlist:
                if str(w.get("widget_id")) == widget_id:
                    w["status"] = "failed"
                    w["error"] = str(err_msg)[:240]
                    matched_fail = True
            if not matched_fail:
                raise WorkspaceError(404, "forge_widget_not_found", "目标互动微件已被删除，微件状态未写回。")
            cdict["widgets"] = wlist
            conn.execute(
                "UPDATE forge_book_blocks SET content_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(cdict, ensure_ascii=False), now_fail, block_id),
            )
            _sync_active_chapter_snapshot_if_needed(conn, book_id, chapter_id, now=now_fail)
            if fail_soft:
                return get_book_detail(conn, notebook_id, book_id)
        raise

    now = utc_now()
    with store.transaction(write=True) as conn:
        llm_bridge.verify_subscription_commit_login(sub_login)
        if not conn.execute(
            "SELECT 1 FROM forge_books WHERE id = ? AND notebook_id = ?",
            (book_id, notebook_id),
        ).fetchone():
            raise WorkspaceError(404, "forge_target_deleted", "目标精讲教材已被删除，无法写回微件。")
        if not conn.execute(
            "SELECT 1 FROM forge_book_chapters WHERE id = ? AND book_id = ? AND notebook_id = ?",
            (chapter_id, book_id, notebook_id),
        ).fetchone():
            raise WorkspaceError(404, "forge_chapter_not_found", "目标教材章节已被删除，无法写回微件。")
        row = conn.execute(
            "SELECT content_json, revision FROM forge_book_blocks WHERE id = ? AND chapter_id = ? AND book_id = ? AND notebook_id = ?",
            (block_id, chapter_id, book_id, notebook_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "forge_block_not_found", "未找到对应的教材学习块。")
        cdict = json.loads(row["content_json"] or "{}")
        wlist = [dict(w) for w in (cdict.get("widgets") or []) if isinstance(w, dict)]
        matched = False
        for w in wlist:
            if str(w.get("widget_id")) == widget_id:
                w["status"] = "ready"
                w["html"] = clean_html
                w["model"] = model_label
                w["error"] = ""
                w["revision"] = int(w.get("revision") or 0) + 1
                matched = True
        if not matched:
            raise WorkspaceError(404, "forge_widget_not_found", "目标互动微件已被删除，无法写回。")
        cdict["widgets"] = wlist
        conn.execute(
            """
            UPDATE forge_book_blocks
            SET content_json = ?, revision = revision + 1, updated_at = ?
            WHERE id = ? AND chapter_id = ? AND book_id = ? AND notebook_id = ?
            """,
            (json.dumps(cdict, ensure_ascii=False), now, block_id, chapter_id, book_id, notebook_id),
        )
        conn.execute("UPDATE forge_books SET updated_at = ? WHERE id = ?", (now, book_id))
        _sync_active_chapter_snapshot_if_needed(conn, book_id, chapter_id, now=now)
        return get_book_detail(conn, notebook_id, book_id)


async def confirm_book_outline(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    req: BookConfirmRequest | None = None,
    *,
    on_stage: Any = None,
) -> BookDetailResponse:
    req = req or BookConfirmRequest()
    selected_ids: list[str] = []
    first_chapter_id: str | None = None
    with store.transaction(write=True) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        conn.execute(
            "UPDATE forge_books SET status = 'active', updated_at = ? WHERE id = ? AND notebook_id = ?",
            (utc_now(), book_id, notebook_id),
        )
        if req.chapter_ids is not None:
            wanted = {str(cid).strip() for cid in req.chapter_ids if str(cid).strip()}
            selected_ids = [c.id for c in book.chapters if c.id in wanted and c.status != "skipped"]
        for ch in book.chapters:
            if ch.status != "skipped":
                first_chapter_id = ch.id
                break
        anchor_cid = selected_ids[0] if selected_ids else first_chapter_id
        if anchor_cid:
            _ensure_reader_state_row(conn, book_id, notebook_id)
            conn.execute(
                "UPDATE forge_book_reader_state SET last_chapter_id = ?, updated_at = ? WHERE book_id = ?",
                (anchor_cid, utc_now(), book_id),
            )

    if req.chapter_ids is not None:
        if not selected_ids:
            with store.transaction(write=False) as conn:
                return get_book_detail(conn, notebook_id, book_id)
        return await compile_all_remaining_chapters(
            store,
            notebook_id,
            book_id,
            BookCompileAllRequest(
                book_id=book_id,
                chapter_ids=selected_ids,
                confirm_outline=False,
                retry_failed=True,
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.recipient_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
            ),
            on_stage=on_stage,
        )

    if req.compile_first_chapter and first_chapter_id:
        return await compile_book_chapter(
            store,
            notebook_id,
            book_id,
            first_chapter_id,
            BookChapterCompileRequest(
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.recipient_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
            ),
            on_stage=on_stage,
        )

    with store.transaction(write=False) as conn:
        return get_book_detail(conn, notebook_id, book_id)


async def compile_all_remaining_chapters(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    req: BookCompileAllRequest | None = None,
    *,
    on_stage: Any = None,
    on_chapter_done: Any = None,
    on_chapter_failed: Callable[[str], None] | None = None,
    expected_versions: dict[str, dict[str, int]] | None = None,
    saved_chapters: Collection[str] = (),
    on_chapter_manuscript_saved: Callable[[str], None] | None = None,
) -> BookDetailResponse:
    """Compile selected or all remaining pending/failed chapters with consecutive-failure circuit breaker."""
    recover_interrupted_study_books(store)
    with _track_active_book_compile(book_id):
        return await _compile_all_remaining_chapters_impl(
            store,
            notebook_id,
            book_id,
            req,
            on_stage=on_stage,
            on_chapter_done=on_chapter_done,
            on_chapter_failed=on_chapter_failed,
            expected_versions=expected_versions,
            saved_chapters=saved_chapters,
            on_chapter_manuscript_saved=on_chapter_manuscript_saved,
        )


async def _compile_all_remaining_chapters_impl(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    req: BookCompileAllRequest | None = None,
    *,
    on_stage: Any = None,
    on_chapter_done: Any = None,
    on_chapter_failed: Callable[[str], None] | None = None,
    expected_versions: dict[str, dict[str, int]] | None = None,
    saved_chapters: Collection[str] = (),
    on_chapter_manuscript_saved: Callable[[str], None] | None = None,
) -> BookDetailResponse:
    req = req or BookCompileAllRequest()
    saved_set = set(saved_chapters)
    with store.transaction(write=True) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        if book.status in ("outline_draft", "paused_error") or req.confirm_outline:
            brow_init = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
            bmeta_init = json.loads((brow_init["meta_json"] if brow_init else None) or "{}")
            bmeta_init["consecutive_failures"] = 0
            bmeta_init.pop("pause_reason", None)
            conn.execute(
                "UPDATE forge_books SET status = 'active', meta_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(bmeta_init, ensure_ascii=False), utc_now(), book_id),
            )
        resolved_target = resolve_book_runtime_target(conn, book.config, req, prefer_fast=False)
        model_badge = resolved_target.display_label
        if resolved_target.reasoning_effort:
            model_badge = f"{model_badge} ({resolved_target.reasoning_effort})"
        effective_style_all = _normalize_writing_style(req.writing_style or book.config.get("writing_style"))
        _, _, allow_interactive_all = _build_writing_style_directives(
            conn, notebook_id, effective_style_all, custom_style_note=str(book.config.get("custom_style_note") or "")
        )
        book_widget_mode = _resolve_book_widget_mode(
            book.depth_preset, book.config.get("widget_mode"), allow_interactive=allow_interactive_all
        )

        # Resume any chapter whose manuscript was already saved by this job before cancel/retry
        # by completing only its pending/failed widgets without rewriting its manuscript.
        saved_widget_chapters = [
            c for c in book.chapters
            if c.id in saved_set and c.status == "ready" and book_widget_mode == "auto"
        ]

        if req.chapter_ids is not None:
            wanted = {str(cid).strip() for cid in req.chapter_ids if str(cid).strip()}
            target_chapters = [
                c
                for c in book.chapters
                if c.id in wanted
                and c.id not in saved_set
                and c.status != "skipped"
                and (req.force_compiled or c.status != "ready")
            ]
        else:
            target_chapters = [
                c
                for c in book.chapters
                if c.id not in saved_set
                and (c.status == "pending" or (req.retry_failed and c.status == "failed"))
            ]

        if target_chapters:
            rs = _ensure_reader_state_row(conn, book_id, notebook_id)
            if not rs["last_chapter_id"]:
                conn.execute(
                    "UPDATE forge_book_reader_state SET last_chapter_id = ?, updated_at = ? WHERE book_id = ?",
                    (target_chapters[0].id, utc_now(), book_id),
                )

    for wch in saved_widget_chapters:
        await complete_pending_chapter_widgets(
            store,
            notebook_id,
            book_id,
            wch.id,
            req,
            on_stage=on_stage,
            target_label=model_badge,
            fail_soft=True,
        )

    if not target_chapters:
        with store.transaction(write=True) as conn:
            _recompute_book_status(conn, book_id)
            return get_book_detail(conn, notebook_id, book_id)

    consecutive_failures = 0
    done_in_batch = 0
    total = len(target_chapters)
    for idx, ch in enumerate(target_chapters, 1):
        start_pct = 10 + int(((idx - 1) / max(1, total)) * 84)
        end_pct = 10 + int((idx / max(1, total)) * 84)
        if on_stage:
            on_stage(
                "generating",
                f"正在编排第 {ch.chapter_index} 章《{ch.title}》（{idx}/{total}）…",
                start_pct,
                model_badge,
            )

        def _chapter_stage(
            _st: str,
            _lbl: str,
            sub_pct: int,
            sub_model: str = "",
            *,
            _s: int = start_pct,
            _e: int = end_pct,
            _ch_idx: int = ch.chapter_index,
            _ch_title: str = ch.title,
            _i: int = idx,
            _t: int = total,
        ) -> None:
            if not on_stage:
                return
            mapped = _s + int((max(0, min(100, sub_pct)) / 100.0) * max(1, _e - _s))
            on_stage(
                "generating",
                f"正在编排第 {_ch_idx} 章《{_ch_title}》（{_i}/{_t}）…",
                min(96, mapped),
                sub_model or model_badge,
            )

        try:
            await compile_book_chapter(
                store,
                notebook_id,
                book_id,
                ch.id,
                BookChapterCompileRequest(
                    force=True,
                    writing_style=req.writing_style,
                    provider_kind=req.provider_kind,
                    provider_id=req.provider_id,
                    recipient_revision=req.recipient_revision,
                    model=req.model,
                    reasoning_effort=req.reasoning_effort,
                ),
                on_stage=_chapter_stage,
                expected_versions=(
                    expected_versions.get(ch.id, {}) if expected_versions is not None else _block_versions(ch)
                ),
                on_chapter_manuscript_saved=on_chapter_manuscript_saved,
            )
            consecutive_failures = 0
            done_in_batch += 1
            if on_chapter_done:
                on_chapter_done(done_in_batch, total, ch.id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _LOGGER.warning("Book %s chapter %s compile failed: %s", book_id, ch.id, exc)
            if isinstance(exc, WorkspaceError) and (
                exc.code == "forge_manuscript_changed" or exc.code in _BOOK_TARGET_DELETED_CODES
            ):
                raise
            if on_chapter_failed:
                on_chapter_failed(ch.id)
            if llm_bridge.is_fatal_auth_error(exc):
                base_msg = (
                    exc.message
                    if isinstance(exc, WorkspaceError) and exc.message
                    else str(exc) or "Codex 订阅授权已失效，请重新登录 Codex。"
                )
                pause_msg = (
                    base_msg
                    if "重新登录" in base_msg
                    else f"{base_msg} 请在电脑端重新登录 Codex 后重试。"
                )
                with store.transaction(write=True) as conn:
                    row = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
                    meta = json.loads((row["meta_json"] if row else None) or "{}")
                    meta["consecutive_failures"] = consecutive_failures + 1
                    meta["pause_reason"] = pause_msg
                    conn.execute(
                        "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(meta, ensure_ascii=False), utc_now(), book_id),
                    )
                    _recompute_book_status(conn, book_id, paused_error=True)
                raise WorkspaceError(401, "provider_authorization_required", pause_msg) from exc
            if (
                isinstance(exc, WorkspaceError)
                and exc.code in {"forge_grounding_required", "forge_sources_unavailable"}
            ) or llm_bridge.is_fatal_access_or_model_error(exc):
                pause_msg = (
                    exc.message
                    if isinstance(exc, WorkspaceError) and exc.message
                    else str(exc) or "当前模型或账号受限，无法继续编排。"
                )
                with store.transaction(write=True) as conn:
                    row = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
                    meta = json.loads((row["meta_json"] if row else None) or "{}")
                    meta["consecutive_failures"] = consecutive_failures + 1
                    meta["pause_reason"] = pause_msg
                    conn.execute(
                        "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(meta, ensure_ascii=False), utc_now(), book_id),
                    )
                    _recompute_book_status(conn, book_id, paused_error=True)
                raise
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_COMPILE_FAILURES:
                with store.transaction(write=True) as conn:
                    row = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
                    meta = json.loads((row["meta_json"] if row else None) or "{}")
                    meta["consecutive_failures"] = consecutive_failures
                    meta["pause_reason"] = f"连续 {consecutive_failures} 章编译失败，已触发保护熔断并保留已完成章节，可稍后一键续编。"
                    conn.execute(
                        "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(meta, ensure_ascii=False), utc_now(), book_id),
                    )
                    _recompute_book_status(conn, book_id, paused_error=True)
                    return get_book_detail(conn, notebook_id, book_id)

    with store.transaction(write=True) as conn:
        row = conn.execute("SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)).fetchone()
        meta = json.loads((row["meta_json"] if row else None) or "{}")
        meta["consecutive_failures"] = 0
        meta.pop("pause_reason", None)
        conn.execute(
            "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(meta, ensure_ascii=False), utc_now(), book_id),
        )
        _recompute_book_status(conn, book_id)
        return get_book_detail(conn, notebook_id, book_id)


# ---------- Step 4: Single-Block Rewrite, Manual Edit & Loose-Leaf ----------


_REWRITE_PRESET_PROMPTS: dict[BlockRewritePreset, str] = {
    "simplify": "通俗改写并补充直观例子：用更接地气的语言和生活/工程类比把难点讲透，避免跳步，适合初学者一次看懂。",
    "condense": "压缩为考前速览：删去冗余铺垫，提炼成精炼的考点结论、对比要点与考场避坑口诀，一眼扫完。",
    "deepen": "深化推导与边界条件：补足关键公式推导步骤、适用前提、边界特例或反例辨析，提升学术严谨度。",
    "restyle": "按上方指定的目标写作风格彻底重构本小节的组织顺序、讲法、例证与行文节奏（保持核心知识点准确无遗漏）。",
    "custom": "严格按用户的自定义指令重写本块内容。",
}


async def rewrite_book_block(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
    req: BookBlockRewriteRequest,
) -> BookDetailResponse:
    with store.transaction(write=False) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        chapter = next((c for c in book.chapters if c.id == chapter_id), None)
        if chapter is None:
            raise WorkspaceError(404, "forge_chapter_not_found", "未找到对应的教材章节。")
        block = next((b for b in chapter.blocks if b.id == block_id), None)
        if block is None:
            raise WorkspaceError(404, "forge_block_not_found", "未找到对应的教材学习块。")
        if block.block_type == "looseleaf_ref":
            raise WorkspaceError(422, "invalid_block_type", "活页引用块不支持 AI 重写。")
        target = resolve_book_runtime_target(conn, book.config, req, prefer_fast=False)
        rw_budget = resolve_target_grounding_budget(target, 10, 5500)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=_book_sources(conn, book),
            conversation_ids=book.conversation_ids,
            allow_empty_evidence=book.config.get("allow_free_generation") is True,
            budget=rw_budget,
            query_hint=f"{chapter.title} {block.title} {req.instruction}".strip(),
        )
        effective_style = _normalize_writing_style(req.writing_style or book.config.get("writing_style"))
        effective_custom_note = (
            req.custom_style_note
            if req.custom_style_note is not None
            else str(book.config.get("custom_style_note") or "")
        )
        style_directive, _allow_vis, _allow_int = _build_writing_style_directives(
            conn, notebook_id, effective_style, custom_style_note=effective_custom_note
        )

    preset_desc = _REWRITE_PRESET_PROMPTS.get(req.preset, _REWRITE_PRESET_PROMPTS["simplify"])
    rewrite_schema = _REWRITE_SCHEMA_BY_TYPE.get(block.block_type, _SINGLE_BLOCK_REWRITE_SCHEMA)
    use_strict_rw = llm_bridge.target_supports_strict_json_schema(target)
    sys_prompt = assemble_forge_prompt(
        goal=f"你是大学精讲教材编辑，请重写这个 `{block.block_type}` 小节，保持块类型不变、忠于课程原件。",
        style=style_directive,
        depth=f"改写方向：{preset_desc}",
        output_contract=(
            "若原小节包含有效配图（`mermaid`/`chart`），除非要求删减请保留；可适度用 `==重点==` 标亮 1–3 处核心结论；正文不嵌入原始 HTML/JS 交互微件代码。"
            + ("" if use_strict_rw else f"\n{_compact_rewrite_contract_for_type(block.block_type)}")
        ),
        done_criteria="返回完整有效的单块 JSON 对象，必填字段不留空。",
        extras=(CONDENSED_TYPESETTING_RULES,),
    )
    user_prompt = (
        f"教材：《{book.title}》 · 第 {chapter.chapter_index} 章《{chapter.title}》\n"
        f"原学习块类型：{block.block_type}\n"
        f"原学习块内容：\n{json.dumps({'title': block.title, 'source_refs': block.source_refs, **block.content}, ensure_ascii=False)}\n\n"
        + (f"用户补充改写要求：{req.instruction.strip()}\n\n" if req.instruction.strip() else "")
        + bundle.render_prompt_context(max_chars=rw_budget.max_chars)
    )
    rewrite_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="medium_content",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=4500,
        timeout_seconds=420.0,
        compact_schema_contract=not use_strict_rw,
    )
    with llm_bridge.bind_forge_execution_plan(rewrite_plan):
        llm_res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            json_schema=rewrite_schema,
            schema_name="forge_book_block_rewrite",
            timeout_seconds=rewrite_plan.timeout_seconds,
            generation_params=rewrite_plan.to_generation_params(),
        )
    parsed = try_parse_json_object(llm_res.text) or {}
    parsed["block_type"] = block.block_type
    norm = _normalize_raw_block(parsed, fallback_type=block.block_type)
    if norm is None:
        raise WorkspaceError(502, "forge_invalid_model_output", "单块改写结果格式无效，请重试。")
    _, next_title, next_content, next_refs = norm
    next_refs = _verified_book_refs(next_refs, bundle.chunks, book.meta.get("source_versions", {}))
    # Preserve previously generated/attached decoupled widgets if rewrite didn't replace them
    if block.block_type == "concept" and not next_content.get("widgets") and block.content.get("widgets"):
        next_content["widgets"] = block.content["widgets"]

    now = utc_now()
    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        changed = conn.execute(
            """
            UPDATE forge_book_blocks
            SET title = ?, content_json = ?, source_refs_json = ?, revision = revision + 1, updated_at = ?
            WHERE id = ? AND chapter_id = ? AND book_id = ? AND notebook_id = ? AND revision = ?
            """,
            (
                next_title,
                json.dumps(next_content, ensure_ascii=False),
                json.dumps(next_refs, ensure_ascii=False),
                now,
                block_id,
                chapter_id,
                book_id,
                notebook_id,
                block.revision,
            ),
        ).rowcount
        if not changed:
            raise manuscript_conflict()
        conn.execute("UPDATE forge_books SET updated_at = ? WHERE id = ?", (now, book_id))
        _sync_active_chapter_snapshot_if_needed(conn, book_id, chapter_id, now=now)
        return get_book_detail(conn, notebook_id, book_id)


def update_book_block_manual(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
    req: BookBlockManualUpdateRequest,
) -> BookDetailResponse:
    row = conn.execute(
        """SELECT title, block_type, content_json, revision FROM forge_book_blocks
           WHERE id = ? AND chapter_id = ? AND book_id = ? AND notebook_id = ?""",
        (block_id, chapter_id, book_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "forge_block_not_found", "未找到对应的教材学习块。")
    merged = json.loads(row["content_json"] or "{}")
    # A legacy page sends the whole block, including stale, server-managed widgets.
    patch = {key: value for key, value in req.content.items() if key != "widgets"}
    revision = int(row["revision"])
    if req.base_revision is None and revision != 1:
        raise WorkspaceError(
            409, "forge_block_revision_required",
            "当前页面缺少版本信息，本次未保存。请先复制你的修改，刷新页面后再编辑。",
        )
    if req.base_revision is not None and req.base_revision != revision:
        # Widgets share the block revision. Rebase a text-only edit only when
        # both editable fields still match what the user opened.
        field = "problem_markdown" if row["block_type"] == "worked_example" else "markdown"
        if not (
            req.base_revision < revision
            and row["block_type"] in ("concept", "worked_example")
            and patch.keys() <= {field}
            and req.base_title == row["title"]
            and req.base_markdown is not None
            and req.base_markdown == merged.get(field)
        ):
            raise WorkspaceError(
                409, "forge_block_edit_conflict",
                "本节已有新版本，本次未保存。请先复制你的修改，再取消编辑，核对最新内容后重新编辑。",
            )
    merged.update(patch)
    next_title = req.title.strip()[:120] if (req.title and req.title.strip()) else str(row["title"])
    now = utc_now()
    changed = conn.execute(
        """
        UPDATE forge_book_blocks
        SET title = ?, content_json = ?, revision = revision + 1, updated_at = ?
        WHERE id = ? AND chapter_id = ? AND book_id = ? AND notebook_id = ? AND revision = ?
        """,
        (next_title, json.dumps(merged, ensure_ascii=False), now, block_id, chapter_id, book_id, notebook_id, revision),
    ).rowcount
    if not changed:
        raise WorkspaceError(409, "forge_block_edit_conflict", "本节已有新版本，本次未保存。请先复制你的修改，再重新编辑。")
    conn.execute("UPDATE forge_books SET updated_at = ? WHERE id = ?", (now, book_id))
    _sync_active_chapter_snapshot_if_needed(conn, book_id, chapter_id, now=now)
    return get_book_detail(conn, notebook_id, book_id)


def add_looseleaf_block(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    req: BookLooseleafAddRequest,
) -> BookDetailResponse:
    ch = conn.execute(
        "SELECT id FROM forge_book_chapters WHERE id = ? AND book_id = ? AND notebook_id = ?",
        (chapter_id, book_id, notebook_id),
    ).fetchone()
    if ch is None:
        raise WorkspaceError(404, "forge_chapter_not_found", "未找到对应的教材章节。")

    rows = conn.execute(
        "SELECT id, block_index FROM forge_book_blocks WHERE chapter_id = ? ORDER BY block_index ASC",
        (chapter_id,),
    ).fetchall()
    max_idx = max((int(r["block_index"]) for r in rows), default=0)
    insert_idx = max_idx + 1
    if req.after_block_id:
        for r in rows:
            if str(r["id"]) == req.after_block_id:
                insert_idx = int(r["block_index"]) + 1
                conn.execute(
                    "UPDATE forge_book_blocks SET block_index = block_index + 1 WHERE chapter_id = ? AND block_index >= ?",
                    (chapter_id, insert_idx),
                )
                break

    now = utc_now()
    content = {
        "asset_kind": req.asset_kind,
        "asset_id": req.asset_id,
        "asset_title": req.asset_title.strip()[:160],
        "note": req.note.strip()[:400],
    }
    conn.execute(
        """
        INSERT INTO forge_book_blocks (
            id, chapter_id, book_id, notebook_id, block_index, block_type,
            title, content_json, source_refs_json, revision, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 'looseleaf_ref', ?, ?, '[]', 1, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            chapter_id,
            book_id,
            notebook_id,
            insert_idx,
            req.asset_title.strip()[:120],
            json.dumps(content, ensure_ascii=False),
            now,
            now,
        ),
    )
    conn.execute("UPDATE forge_books SET updated_at = ? WHERE id = ?", (now, book_id))
    _sync_active_chapter_snapshot_if_needed(conn, book_id, chapter_id, now=now)
    return get_book_detail(conn, notebook_id, book_id)


def delete_book_block(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
) -> BookDetailResponse:
    changed = conn.execute(
        "DELETE FROM forge_book_blocks WHERE id = ? AND chapter_id = ? AND book_id = ? AND notebook_id = ?",
        (block_id, chapter_id, book_id, notebook_id),
    ).rowcount
    if not changed:
        raise WorkspaceError(404, "forge_block_not_found", "未找到对应的教材学习块。")
    now = utc_now()
    conn.execute("UPDATE forge_books SET updated_at = ? WHERE id = ?", (now, book_id))
    _sync_active_chapter_snapshot_if_needed(conn, book_id, chapter_id, now=now)
    return get_book_detail(conn, notebook_id, book_id)


# ---------- Non-Leaving Side Companion Q&A (Silent Background Persistence) ----------


def _ensure_companion_conversation(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    book_title: str,
    meta: dict[str, Any],
) -> tuple[str, str]:
    """Lazily find or create a dedicated non-primary companion conversation for this Study Book."""
    existing_id = str(meta.get("companion_conversation_id") or "").strip()
    if existing_id:
        row = conn.execute(
            "SELECT id, title FROM conversations WHERE id = ? AND notebook_id = ?",
            (existing_id, notebook_id),
        ).fetchone()
        if row is not None:
            return str(row["id"]), str(row["title"])

    conv_id = str(uuid.uuid4())
    conv_title = f"伴读 · {book_title[:70]}".strip()
    now = utc_now()
    conn.execute(
        """
        INSERT INTO conversations (id, notebook_id, title, is_primary, created_at, updated_at)
        VALUES (?, ?, ?, 0, ?, ?)
        """,
        (conv_id, notebook_id, conv_title, now, now),
    )
    next_meta = dict(meta)
    next_meta["companion_conversation_id"] = conv_id
    conn.execute(
        "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(next_meta, ensure_ascii=False), now, book_id),
    )
    return conv_id, conv_title


async def ask_book_companion(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    req: BookCompanionAskRequest,
) -> BookCompanionAskResponse:
    """Focused single-round side Q&A in Study Book; silently records Q&A in a companion conversation."""
    with store.transaction(write=False) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        chapter = next((c for c in book.chapters if c.id == chapter_id), None)
        if chapter is None:
            raise WorkspaceError(404, "forge_chapter_not_found", "未找到对应的教材章节。")
        target = resolve_book_runtime_target(conn, book.config, req, prefer_fast=True)
        ch_styles = book.meta.get("chapter_styles") if isinstance(book.meta, dict) else None
        active_ch_style = ch_styles.get(chapter_id) if isinstance(ch_styles, dict) else None
        effective_style = _normalize_writing_style(active_ch_style or book.config.get("writing_style"))
        style_directive, _av, _ai = _build_writing_style_directives(
            conn,
            notebook_id,
            effective_style,
            custom_style_note=str(book.config.get("custom_style_note") or ""),
        )
        query_text = f"{chapter.title} {req.selected_text[:180]} {req.question}".strip()
        comp_budget = resolve_target_grounding_budget(target, 8, 4500)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=_book_sources(conn, book),
            conversation_ids=book.conversation_ids,
            allow_empty_evidence=book.config.get("allow_free_generation") is True,
            budget=comp_budget,
            query_hint=query_text,
        )

    clean_quote = req.selected_text.strip()[:1600]
    clean_question = (
        req.question.strip()
        if req.question.strip()
        else "结合这一章的语境，帮我用更直观易懂的方式讲透这段内容，并举一个贴切的小例子。"
    )
    history_lines: list[str] = []
    for turn in req.round_history[-6:]:
        prefix = "读者追问" if turn.role == "user" else "伴读助教"
        history_lines.append(f"{prefix}：{turn.text.strip()[:1200]}")

    sys_prompt = (
        "你是嵌入在 ExamNotebook 交互书侧边小窗里的伴读助教。\n"
        "读者正在沉浸阅读教材，划中了一段文字向你提问。你的目标是**不打断阅读节奏**：\n"
        "- 直接、自然、清晰地回答读者的困惑（控制在 150–450 字为宜，除非推导确实需要更长）；\n"
        "- 紧扣划中片段、当前章节上下文与本课原始资料，必要时给一个直观类比或小算例；\n"
        "- 禁止套话寒暄和繁琐的「一、二、三」报告模板，像坐在身旁轻声点拨的好老师。\n"
        f"{style_directive}\n"
        f"{CONDENSED_TYPESETTING_RULES}"
    )

    user_parts = [
        f"当前教材：《{book.title}》 · 第 {chapter.chapter_index} 章《{chapter.title}》",
    ]
    if chapter.goal:
        user_parts.append(f"本章脉络：{chapter.goal}")
    if req.section_title.strip():
        user_parts.append(f"所在小节：{req.section_title.strip()}")
    if req.section_markdown.strip():
        user_parts.append(f"小节上下文节选：\n{req.section_markdown.strip()[:1800]}")
    user_parts.append(f"读者划中片段：\n> {clean_quote}")
    if history_lines:
        user_parts.append("本轮小窗前序交流：\n" + "\n".join(history_lines))
    user_parts.append(f"读者当前提问：{clean_question}")
    ev_ctx = bundle.render_prompt_context(max_chars=comp_budget.max_chars)
    if ev_ctx.strip():
        user_parts.append(ev_ctx)

    companion_user = "\n\n".join(user_parts)
    companion_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="medium_content",
        system_instructions=sys_prompt,
        user_prompt=companion_user,
        estimated_content_tokens=1800,
        step_max_tokens=8192,
        timeout_seconds=180.0,
    )
    with llm_bridge.bind_forge_execution_plan(companion_plan):
        llm_res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=companion_user,
            timeout_seconds=companion_plan.timeout_seconds,
            generation_params=companion_plan.to_generation_params(),
        )
    answer_text = (llm_res.text or "").strip()
    if not answer_text:
        raise WorkspaceError(502, "forge_invalid_model_output", "伴读模型未返回有效回答，请重试。")

    # Silently persist this Q&A turn into the book's dedicated non-primary companion conversation
    user_logged = (
        f"【第 {chapter.chapter_index} 章 · {chapter.title}】\n"
        f"> {clean_quote[:400]}{'…' if len(clean_quote) > 400 else ''}\n\n"
        f"{clean_question}"
    )
    now = utc_now()
    user_msg_id = str(uuid.uuid4())
    asst_msg_id = str(uuid.uuid4())

    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        brow = conn.execute(
            "SELECT title, meta_json FROM forge_books WHERE id = ? AND notebook_id = ?",
            (book_id, notebook_id),
        ).fetchone()
        if brow is None:
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的交互式精讲教材。")
        meta = json.loads(brow["meta_json"] or "{}")
        conv_id, conv_title = _ensure_companion_conversation(
            conn, notebook_id, book_id, str(brow["title"]), meta
        )
        # Track gentle per-chapter companion Q&A count in raw book meta
        latest_meta_row = conn.execute(
            "SELECT meta_json FROM forge_books WHERE id = ?", (book_id,)
        ).fetchone()
        latest_meta = json.loads((latest_meta_row["meta_json"] if latest_meta_row else None) or "{}")
        ask_counts = dict(latest_meta.get("companion_ask_counts") or {})
        ask_counts[chapter_id] = int(ask_counts.get(chapter_id) or 0) + 1
        latest_meta["companion_ask_counts"] = ask_counts
        conn.execute(
            "UPDATE forge_books SET meta_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(latest_meta, ensure_ascii=False), now, book_id),
        )
        max_pos_row = conn.execute(
            "SELECT COALESCE(MAX(position), 0) AS max_pos FROM messages WHERE conversation_id = ?",
            (conv_id,),
        ).fetchone()
        next_pos = int(max_pos_row["max_pos"]) + 1
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, ?, 'user', ?, ?, 'complete')",
            (user_msg_id, conv_id, next_pos, json.dumps({"text": user_logged}, ensure_ascii=False), now),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, ?, 'assistant', ?, ?, 'complete')",
            (
                asst_msg_id,
                conv_id,
                next_pos + 1,
                json.dumps(
                    {"text": answer_text},
                    ensure_ascii=False,
                ),
                now,
            ),
        )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ? AND notebook_id = ?",
            (now, conv_id, notebook_id),
        )

    return BookCompanionAskResponse(
        answer_markdown=answer_text,
        companion_conversation_id=conv_id,
        companion_conversation_title=conv_title,
        user_message_id=user_msg_id,
        assistant_message_id=asst_msg_id,
        model=llm_res.model,
        provider_name=llm_res.provider_name,
    )


# ---------- Reader State & Explicit Manual Mistake / Flashcard Integration ----------


def patch_book_reader_state(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    req: BookReaderStatePatchRequest,
) -> BookReaderStateResponse:
    book_exists = conn.execute(
        "SELECT 1 FROM forge_books WHERE id = ? AND notebook_id = ?", (book_id, notebook_id)
    ).fetchone()
    if book_exists is None:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的交互式精讲教材。")
    row = _ensure_reader_state_row(conn, book_id, notebook_id)
    last_ch = req.last_chapter_id if req.last_chapter_id is not None else row["last_chapter_id"]
    completed = req.completed_chapters if req.completed_chapters is not None else json.loads(row["completed_chapters_json"] or "[]")
    quiz_ans = dict(json.loads(row["quiz_answers_json"] or "{}"))
    if req.quiz_answers is not None:
        for qk, qv in req.quiz_answers.items():
            if qk != _CHAPTER_DOUBTS_KEY:
                quiz_ans[qk] = qv
    if req.chapter_doubts is not None:
        doubts_map = dict(quiz_ans.get(_CHAPTER_DOUBTS_KEY) or {}) if isinstance(quiz_ans.get(_CHAPTER_DOUBTS_KEY), dict) else {}
        for cid, note in req.chapter_doubts.items():
            if note is None:
                doubts_map.pop(cid, None)
            else:
                doubts_map[cid] = str(note).strip()[:240]
        quiz_ans[_CHAPTER_DOUBTS_KEY] = doubts_map
    block_notes = dict(json.loads(row["block_notes_json"] or "{}"))
    if req.block_notes is not None:
        block_notes.update(req.block_notes)
    now = utc_now()
    conn.execute(
        """
        UPDATE forge_book_reader_state
        SET last_chapter_id = ?, completed_chapters_json = ?, quiz_answers_json = ?,
            block_notes_json = ?, updated_at = ?
        WHERE book_id = ? AND notebook_id = ?
        """,
        (
            last_ch,
            json.dumps(completed, ensure_ascii=False),
            json.dumps(quiz_ans, ensure_ascii=False),
            json.dumps(block_notes, ensure_ascii=False),
            now,
            book_id,
            notebook_id,
        ),
    )
    updated = conn.execute(
        "SELECT * FROM forge_book_reader_state WHERE book_id = ? AND notebook_id = ?",
        (book_id, notebook_id),
    ).fetchone()
    return _row_to_reader_state(updated)


def _normalize_book_card_face(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _book_question_identity(
    q: dict[str, Any],
) -> tuple[str, str, list[str], Any, str, str]:
    """Return (db_qtype, stem, options, answer, legacy_fp, v2_fp) for an in-book checkpoint question."""
    from .quiz_service import canonical_retry_answer

    qtype_raw = str(q.get("question_type") or "single_choice")
    db_qtype = qtype_raw if qtype_raw in ("single_choice", "true_false") else "review_only"
    options = list(q.get("options") or [])
    answer = canonical_retry_answer(db_qtype, options, q.get("answer"))
    if answer is None:
        db_qtype, answer = "review_only", q.get("answer") or ""
    elif db_qtype == "true_false":
        options = ["正确", "错误"]
    stem = str(q.get("stem") or "").strip()
    legacy_fp = hashlib.sha256(f"{db_qtype}::{re.sub(r'\\s+', ' ', stem)}".encode("utf-8")).hexdigest()[:32]
    identity = json.dumps([legacy_fp, options, answer], ensure_ascii=False, separators=(",", ":"))
    v2_fp = "book:v2:" + hashlib.sha256(identity.encode()).hexdigest()
    return db_qtype, stem, options, answer, legacy_fp, v2_fp


def _reconcile_book_reader_state(
    conn: sqlite3.Connection,
    notebook_id: str,
    chapters: list[BookChapterResponse],
    reader_state: BookReaderStateResponse,
) -> BookReaderStateResponse:
    """Reconcile cached saved_mistakes / saved_flashcards against live Mistake Book & Flashcard Deck rows."""
    if not reader_state.saved_mistakes and not reader_state.saved_flashcards:
        return reader_state

    from .quiz_service import canonical_retry_answer

    question_map: dict[str, tuple[str, str, list[str], Any, str, str]] = {}
    card_map: dict[str, tuple[str, str]] = {}
    for ch in chapters:
        for blk in ch.blocks:
            if blk.block_type == "checkpoint_quiz":
                for q in blk.content.get("questions") or []:
                    if isinstance(q, dict) and q.get("id"):
                        question_map[f"{blk.id}:{q['id']}"] = _book_question_identity(q)
            elif blk.block_type == "flashcards":
                for c in blk.content.get("cards") or []:
                    if isinstance(c, dict) and c.get("id"):
                        card_map[f"{blk.id}:{c['id']}"] = (
                            _normalize_book_card_face(str(c.get("front") or "")),
                            _normalize_book_card_face(str(c.get("back") or "")),
                        )

    live_mistakes: list[str] = list(reader_state.saved_mistakes)
    if live_mistakes:
        active_rows = conn.execute(
            "SELECT question_fingerprint, question_type, options_json, answer_json "
            "FROM forge_mistakes WHERE notebook_id = ? AND is_removed = 0",
            (notebook_id,),
        ).fetchall()
        active_fps: set[str] = set()
        active_legacy: dict[str, tuple[list[str], Any]] = {}
        for mr in active_rows:
            fp_val = str(mr["question_fingerprint"])
            active_fps.add(fp_val)
            m_qtype = str(mr["question_type"])
            m_opts = json.loads(mr["options_json"] or "[]")
            raw_ans = json.loads(mr["answer_json"] or "null")
            if m_qtype == "review_only":
                m_ans = raw_ans or ""
            else:
                m_ans = canonical_retry_answer(m_qtype, m_opts, raw_ans)
                if m_qtype == "true_false" and m_ans is not None:
                    m_opts = ["正确", "错误"]
            active_legacy[fp_val] = (m_opts, m_ans)

        reconciled_m: list[str] = []
        for key in live_mistakes:
            ident = question_map.get(key)
            if ident is None:
                reconciled_m.append(key)
                continue
            _, _, options, answer, legacy_fp, v2_fp = ident
            if v2_fp in active_fps:
                reconciled_m.append(key)
            elif legacy_fp in active_legacy and active_legacy[legacy_fp] == (options, answer):
                reconciled_m.append(key)
        live_mistakes = reconciled_m

    live_cards: list[str] = list(reader_state.saved_flashcards)
    if live_cards:
        fc_rows = conn.execute(
            "SELECT front, back FROM forge_flashcards WHERE notebook_id = ?",
            (notebook_id,),
        ).fetchall()
        existing_pairs = {
            (_normalize_book_card_face(str(r["front"])), _normalize_book_card_face(str(r["back"])))
            for r in fc_rows
        }
        reconciled_c: list[str] = []
        for key in live_cards:
            pair = card_map.get(key)
            if pair is None:
                reconciled_c.append(key)
            elif pair in existing_pairs:
                reconciled_c.append(key)
        live_cards = reconciled_c

    if live_mistakes == reader_state.saved_mistakes and live_cards == reader_state.saved_flashcards:
        return reader_state
    return reader_state.model_copy(
        update={"saved_mistakes": live_mistakes, "saved_flashcards": live_cards}
    )


def _is_book_question_answered_correctly(
    db_qtype: str,
    options: list[str],
    answer: Any,
    req: BookSaveMistakeRequest,
    saved_quiz_entry: Any,
) -> bool:
    """Detect whether the learner answered this checkpoint quiz question correctly."""
    from .quiz_service import canonical_retry_answer

    if req.save_as == "good" or req.is_correct is True:
        return True
    if req.save_as == "mistake" and req.is_correct is False:
        return False

    if isinstance(saved_quiz_entry, dict):
        if saved_quiz_entry.get("is_correct") is True or saved_quiz_entry.get("correct") is True:
            return True

    candidate = req.user_answer.strip() if req.user_answer else ""
    if not candidate and isinstance(saved_quiz_entry, dict):
        candidate = str(saved_quiz_entry.get("selected") or "").strip()

    if candidate and db_qtype in ("single_choice", "true_false"):
        graded = canonical_retry_answer(db_qtype, options, candidate)
        if graded is not None and graded == answer:
            return True

    return False


def save_book_quiz_to_mistake(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    block_id: str,
    req: BookSaveMistakeRequest,
) -> dict[str, Any]:
    """Explicitly & manually save a single in-book checkpoint quiz question into the course Mistake Book."""
    book = get_book_detail(conn, notebook_id, book_id)
    target_ch: BookChapterResponse | None = None
    target_blk: BookBlockResponse | None = None
    for ch in book.chapters:
        for b in ch.blocks:
            if b.id == block_id:
                target_ch = ch
                target_blk = b
                break
    if target_ch is None or target_blk is None or target_blk.block_type != "checkpoint_quiz":
        raise WorkspaceError(404, "forge_block_not_found", "未找到对应的随堂快检块。")

    q = next(
        (item for item in (target_blk.content.get("questions") or []) if str(item.get("id")) == req.question_id),
        None,
    )
    if not isinstance(q, dict):
        raise WorkspaceError(404, "forge_question_not_found", "未找到对应的随堂快检题目。")

    from .quiz_service import canonical_retry_answer

    db_qtype, stem, options, answer, legacy_fp, v2_fp = _book_question_identity(q)
    # Keep a matching legacy record reachable, including archived entries.
    legacy = conn.execute(
        "SELECT options_json, answer_json FROM forge_mistakes WHERE notebook_id = ? AND question_fingerprint = ?",
        (notebook_id, legacy_fp),
    ).fetchone()
    fp = v2_fp
    if legacy is not None:
        old_options = json.loads(legacy["options_json"] or "[]")
        old_raw_ans = json.loads(legacy["answer_json"] or "null")
        if db_qtype == "review_only":
            old_answer = old_raw_ans or ""
        else:
            old_answer = canonical_retry_answer(db_qtype, old_options, old_raw_ans)
            if db_qtype == "true_false" and old_answer is not None:
                old_options = ["正确", "错误"]
        if old_options == options and old_answer == answer:
            fp = legacy_fp

    key = f"{block_id}:{req.question_id}"
    saved_quiz_entry = (book.reader_state.quiz_answers or {}).get(key)
    as_good = _is_book_question_answered_correctly(db_qtype, options, answer, req, saved_quiz_entry)

    citation = f"《{book.title}》第 {target_ch.chapter_index} 章 · {target_ch.title}"
    now = utc_now()
    mid = str(uuid.uuid4())
    res = conn.execute(
        """
        INSERT INTO forge_mistakes (
            id, notebook_id, question_fingerprint, question_type, stem,
            options_json, answer_json, explanation, knowledge_point, source_citation,
            difficulty, created_at, updated_at, wrong_option_counts_json,
            saved_as_good, wrong_count_offset
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'default', ?, ?, '{}', ?, ?)
        ON CONFLICT(notebook_id, question_fingerprint) DO UPDATE SET
            is_removed = 0,
            saved_as_good = MAX(saved_as_good, excluded.saved_as_good),
            updated_at = excluded.updated_at
        WHERE forge_mistakes.is_removed = 1
        """,
        (
            mid,
            notebook_id,
            fp,
            db_qtype,
            stem,
            json.dumps(options, ensure_ascii=False),
            json.dumps(answer, ensure_ascii=False),
            str(q.get("explanation") or "").strip(),
            str(q.get("knowledge_point") or target_ch.title)[:40],
            citation[:200],
            now,
            now,
            int(as_good),
            int(as_good),
        ),
    )
    added = res.rowcount > 0

    _ensure_reader_state_row(conn, book_id, notebook_id)
    saved_list = list(book.reader_state.saved_mistakes)
    if key not in saved_list:
        saved_list.append(key)
    conn.execute(
        "UPDATE forge_book_reader_state SET saved_mistakes_json = ?, updated_at = ? WHERE book_id = ?",
        (json.dumps(saved_list, ensure_ascii=False), now, book_id),
    )
    return {"saved": True, "added": added, "as_good": as_good, "key": key, "saved_mistakes": saved_list}


def save_book_card_to_flashcards(
    conn: sqlite3.Connection,
    notebook_id: str,
    book_id: str,
    block_id: str,
    req: BookSaveFlashcardRequest,
) -> dict[str, Any]:
    """Explicitly & manually add a single in-book flashcard into the course FSRS Flashcard Deck."""
    book = get_book_detail(conn, notebook_id, book_id)
    target_ch: BookChapterResponse | None = None
    target_blk: BookBlockResponse | None = None
    for ch in book.chapters:
        for b in ch.blocks:
            if b.id == block_id:
                target_ch = ch
                target_blk = b
                break
    if target_ch is None or target_blk is None or target_blk.block_type != "flashcards":
        raise WorkspaceError(404, "forge_block_not_found", "未找到对应的记忆卡块。")

    card = next(
        (item for item in (target_blk.content.get("cards") or []) if str(item.get("id")) == req.card_id),
        None,
    )
    if not isinstance(card, dict):
        raise WorkspaceError(404, "forge_card_not_found", "未找到对应的记忆卡。")

    front = str(card.get("front") or "").strip()
    back = str(card.get("back") or "").strip()
    norm_front = _normalize_book_card_face(front)
    norm_back = _normalize_book_card_face(back)
    same_front_rows = conn.execute(
        "SELECT id, front, back FROM forge_flashcards WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchall()
    exists = any(
        _normalize_book_card_face(str(r["front"])) == norm_front
        and _normalize_book_card_face(str(r["back"])) == norm_back
        for r in same_front_rows
    )
    added = False
    if not exists:
        create_flashcard(
            conn,
            notebook_id,
            FlashcardCreateRequest(
                card_type="cloze" if card.get("card_type") == "cloze" else "qa",
                front=front,
                back=back,
                hint=str(card.get("hint") or "")[:100],
                source_citation=f"《{book.title}》第 {target_ch.chapter_index} 章",
                tags=[target_ch.title[:24]],
            ),
        )
        added = True

    _ensure_reader_state_row(conn, book_id, notebook_id)
    saved_list = list(book.reader_state.saved_flashcards)
    key = f"{block_id}:{req.card_id}"
    now = utc_now()
    if key not in saved_list:
        saved_list.append(key)
    conn.execute(
        "UPDATE forge_book_reader_state SET saved_flashcards_json = ?, updated_at = ? WHERE book_id = ?",
        (json.dumps(saved_list, ensure_ascii=False), now, book_id),
    )
    return {"saved": True, "added": added, "key": key, "saved_flashcards": saved_list}


# ---------- Markdown & Typst PDF Export ----------


_FENCE_WIDGET_RE = re.compile(
    r"```(?:widget|spec)\b[^\n]*\n[\s\S]*?```",
    flags=re.IGNORECASE,
)


def _sanitize_markdown_for_export(md: str) -> str:
    """Convert book ==highlights== to bold outside code blocks & replace raw widget fences with static note."""
    if not md:
        return ""
    # Replace raw interactive widget/spec fences with a clean printable note
    cleaned = _FENCE_WIDGET_RE.sub(
        "> *【交互演示组件】请在 ExamNotebook 交互式精讲教材中在线交互体验。*",
        md,
    )
    # Split on fenced code blocks so == inside code is untouched
    parts = re.split(r"(```[\s\S]*?```)", cleaned)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(part)
            continue
        # Also protect inline code `...` and math $...$
        subparts = re.split(r"(`[^`\n]+`|\$\$[\s\S]*?\$\$|\$[^$\n]+\$)", part)
        converted: list[str] = []
        for sidx, sp in enumerate(subparts):
            if sidx % 2 == 1:
                converted.append(sp)
            else:
                converted.append(re.sub(r"==([^=\n][^=\n]*?)==", r"**\1**", sp))
        out.append("".join(converted))
    return "".join(out)


def render_book_markdown(book: BookDetailResponse, *, chapter_id: str | None = None) -> str:
    depth_meta = BOOK_DEPTH_META.get(book.depth_preset, BOOK_DEPTH_META["standard"])
    lines: list[str] = [f"# {book.title}", ""]
    if book.subtitle:
        lines.extend([f"> {book.subtitle} · {depth_meta['label']}", ""])

    chapters = [c for c in book.chapters if (not chapter_id or c.id == chapter_id) and c.status != "skipped"]
    notes_map = book.reader_state.block_notes or {}

    for ch in chapters:
        lines.extend(["---", "", f"## 第 {ch.chapter_index} 章：{ch.title}", ""])
        if ch.goal:
            lines.extend([f"**本章目标**：{ch.goal}", ""])
        if ch.status != "ready" or not ch.blocks:
            lines.extend(["*（本章尚未编译正文）*", ""])
            continue
        for blk in ch.blocks:
            if blk.block_type == "looseleaf_ref":
                continue
            c = blk.content or {}
            lines.append(f"### {blk.title}")
            lines.append("")
            if blk.block_type == "intro":
                if c.get("summary_markdown"):
                    lines.extend([_sanitize_markdown_for_export(str(c["summary_markdown"])), ""])
                for g in c.get("learning_goals") or []:
                    lines.append(f"- {g}")
                if c.get("prerequisite_hint"):
                    lines.extend(["", f"> **前置衔接**：{c['prerequisite_hint']}"])
                lines.append("")
            elif blk.block_type == "concept":
                if c.get("markdown"):
                    lines.extend([_sanitize_markdown_for_export(str(c["markdown"])), ""])
                if c.get("visual_kind") in ("mermaid", "chart") and c.get("visual_code"):
                    lang = "chart" if c["visual_kind"] == "chart" else "mermaid"
                    lines.extend([f"```{lang}", str(c["visual_code"]).strip(), "```", ""])
                for w in (c.get("widgets") or []):
                    if isinstance(w, dict) and (w.get("title") or w.get("goal")):
                        wtitle = str(w.get("title") or "互动演示").strip()
                        lines.extend([
                            f"> *【交互演示组件：{wtitle}】请在 ExamNotebook 交互式精讲教材中在线交互体验。*",
                            "",
                        ])
                if c.get("key_takeaway"):
                    lines.extend([f"> **核心提示**：{c['key_takeaway']}", ""])
            elif blk.block_type == "worked_example":
                if c.get("problem_markdown"):
                    lines.extend([f"**例题**：{_sanitize_markdown_for_export(str(c['problem_markdown']))}", ""])
                if c.get("hint"):
                    lines.extend([f"> **思路提示**：{c['hint']}", ""])
                for si, st in enumerate(c.get("steps") or [], 1):
                    lines.extend([
                        f"**步骤 {si} · {st.get('title', '')}**",
                        "",
                        _sanitize_markdown_for_export(str(st.get("body_markdown", ""))),
                        "",
                    ])
                if c.get("final_answer_markdown"):
                    lines.extend([f"**最终结论**：{_sanitize_markdown_for_export(str(c['final_answer_markdown']))}", ""])
            elif blk.block_type == "checkpoint_quiz":
                for qi, q in enumerate(c.get("questions") or [], 1):
                    lines.append(f"{qi}. {q.get('stem', '')}")
                    for opt in q.get("options") or []:
                        lines.append(f"   - {opt}")
                    lines.append(f"   - **参考答案**：{q.get('answer', '')}")
                    if q.get("explanation"):
                        lines.append(f"   - **解析**：{q['explanation']}")
                    lines.append("")
            elif blk.block_type == "flashcards":
                for fc in c.get("cards") or []:
                    lines.append(f"- **问**：{fc.get('front', '')}")
                    lines.append(f"  **答**：{fc.get('back', '')}")
                lines.append("")

            if blk.source_refs:
                lines.extend([f"*资料溯源：{' ｜ '.join(blk.source_refs)}*", ""])

            blk_notes = notes_map.get(blk.id) or []
            if blk_notes:
                lines.append("> **我的批注**：")
                for n in blk_notes:
                    txt = str(n.get("text") or "").strip()
                    if txt:
                        lines.append(f"> - {txt}")
                lines.append("")

    return "\n".join(lines).strip() + "\n"


def _safe_filename(title: str, ext: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (title or "study_book").strip())[:80].strip(" ._")
    return f"{clean or 'study_book'}.{ext}"


def export_book_markdown(book: BookDetailResponse, *, chapter_id: str | None = None) -> tuple[bytes, str]:
    md = render_book_markdown(book, chapter_id=chapter_id)
    suffix = ""
    if chapter_id:
        ch = next((c for c in book.chapters if c.id == chapter_id), None)
        if ch:
            suffix = f"_第{ch.chapter_index}章"
    return md.encode("utf-8"), _safe_filename(f"{book.title}{suffix}", "md")


def export_book_pdf(
    book: BookDetailResponse, *, chapter_id: str | None = None, style: HandoutStyle = HandoutStyle(),
    diagnostics: dict[str, bool] | None = None,
) -> tuple[bytes, str]:
    if chapter_id is not None and not any(c.id == chapter_id and c.status != "skipped" for c in book.chapters):
        raise WorkspaceError(404, "book_chapter_not_found", "找不到要导出的章节。")
    md = render_book_markdown(book, chapter_id=chapter_id)
    try:
        pdf_bytes, fallback = compile_report_pdf(book.title, md, handout=style)
    except ValueError as exc:
        raise WorkspaceError(422, "handout_layout_failed", "讲义排版失败，请检查教材内容。") from exc
    suffix = ""
    if chapter_id:
        ch = next((c for c in book.chapters if c.id == chapter_id), None)
        if ch:
            suffix = f"_第{ch.chapter_index}章"
    if diagnostics is not None:
        diagnostics["fallback"] = fallback
    return pdf_bytes, _safe_filename(f"{book.title}{suffix}", "pdf")
