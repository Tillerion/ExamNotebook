"""V2-6d Teaching Presentation (PPT) generation, outline planning, refinement & persistence service."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from ..common import WorkspaceError
from ..db import WorkspaceStore, utc_now
from ..preferences import ForgeDifficulty
from .evidence_citations import generated_citations, source_names
from .execution_plan import assemble_forge_prompt
from .grounding import (
    CONDENSED_TYPESETTING_RULES,
    CourseEvidenceBundle,
    _extract_query_terms,
    _score_chunk_relevance,
    DIFFICULTY_DESCRIPTIONS,
    collect_course_evidence,
    reconcile_generated_title_count,
    resolve_target_grounding_budget,
)
from . import llm_bridge
from .llm_bridge import (
    ForgeRuntimeTarget,
    resolve_forge_provider_runtime,
    try_parse_json_object,
)
from .models import ForgeModelSelectionMixin
from .visual_rasterizer import sanitize_svg_markup

_LOGGER = logging.getLogger(__name__)

_PPT_TARGET_DELETED_CODES: frozenset[str] = frozenset({
    "forge_asset_not_found",
    "forge_slide_not_found",
    "forge_target_deleted",
    "notebook_not_found",
})
_PPT_SKILL_PATH = Path(__file__).resolve().parent / "skills" / "ppt_master" / "SKILL.md"

PptTheme = Literal["academic_blue", "ink_minimal", "warm_editorial", "dark_tech"]
PptOutputMode = Literal["full_deck", "outline_only"]
PptPurpose = Literal["lecture", "exam_sprint", "defense", "self_study"]
PptDensity = Literal["concise", "balanced", "detailed"]
PptLengthPreset = Literal["auto", "brief", "standard", "custom"]
PptSvgVisualMode = Literal["placeholder", "auto"]
SlideVisualStatus = Literal["none", "placeholder", "ready", "failed"]
SlideLayout = Literal[
    "cover",
    "agenda",
    "section_divider",
    "concept_cards",
    "process_steps",
    "content_bullets",
    "two_column",
    "metric_cards",
    "diagram_focus",
    "formula_spotlight",
    "table_compare",
    "quiz_check",
    "summary",
]
SlideVisualKind = Literal["none", "mermaid", "chart", "svg"]

_VALID_SLIDE_LAYOUTS: tuple[str, ...] = (
    "cover",
    "agenda",
    "section_divider",
    "concept_cards",
    "process_steps",
    "content_bullets",
    "two_column",
    "metric_cards",
    "diagram_focus",
    "formula_spotlight",
    "table_compare",
    "quiz_check",
    "summary",
)

PPT_THEME_META: dict[PptTheme, dict[str, str]] = {
    "academic_blue": {"label": "学术藏青", "bg": "#f4f7fb", "accent": "#1d4ed8"},
    "ink_minimal": {"label": "极简墨韵", "bg": "#fafafa", "accent": "#18181b"},
    "warm_editorial": {"label": "暖纸出版", "bg": "#faf6f0", "accent": "#9a3412"},
    "dark_tech": {"label": "深空科技", "bg": "#0b1220", "accent": "#38bdf8"},
}

PPT_PURPOSE_META: dict[PptPurpose, dict[str, str]] = {
    "lecture": {
        "label": "课堂精讲",
        "audience": "课堂精讲与原理拆解",
        "prompt": "按名师授课节奏组织：先立全景骨架，再逐层拆解原理与对比，篇幅 ≥ 6 页时穿插 1–2 页随堂自测（quiz_check）检验理解，末页收束复盘。",
    },
    "exam_sprint": {
        "label": "考前冲刺",
        "audience": "考前高频考点冲刺与避坑自测",
        "prompt": "直奔高频考点、易混概念对比（two_column / table_compare）、核心公式与考场口诀，篇幅 ≥ 6 页时穿插 2 页贴近真题的随堂自测（quiz_check）并附秒杀解析。",
    },
    "defense": {
        "label": "汇报答辩",
        "audience": "学术组会、课题答辩与方案汇报",
        "prompt": "按「背景动机 → 方法架构 → 实验/核心论据 → 结论展望」的正式答辩弧线推进，多用架构拆解、数据指标与对比矩阵，默认不插入随堂测验（quiz_check），语言专业克制。",
    },
    "self_study": {
        "label": "自学梳理",
        "audience": "课后系统复习与知识体系梳理",
        "prompt": "兼顾独立可读性与脉络清晰度：每张卡片把核心定义、关键子要点与考点提示讲透，附带复习自检清单与清晰原件溯源，脱离演讲者也能看懂。",
    },
}

PPT_DENSITY_META: dict[PptDensity, dict[str, str]] = {
    "concise": {
        "label": "精炼演讲",
        "prompt": "精炼演讲型：画布语言高度凝练，每张卡片 1 句核心定义 + 2 条短子要点 + 1 句口诀锚点，把展开例子和故事重点写进 speaker_notes 演讲稿里，适合上台口播。",
    },
    "balanced": {
        "label": "均衡课件",
        "prompt": "均衡教学型（推荐）：每张卡片包含 1 句核心原理 + 2–3 条有信息量的拆解子要点 + 底部考点锚点，画面充实不空洞、一眼抓重点，兼顾放映与翻阅。",
    },
    "detailed": {
        "label": "详实讲义",
        "prompt": "详实讲义型：信息密度更高，充分融合课程原件中的公式推导、边界条件、实例数据与完整对比细节，并详细标注每页资料溯源（source_refs），极适合自学复盘或直接交付专业 PPT Agent 精修。",
    },
}

PPT_LENGTH_RANGES: dict[str, tuple[int, int]] = {
    "auto": (6, 32),
    "brief": (6, 10),
    "standard": (12, 20),
}

PPT_BATCH_THRESHOLD = 20
PPT_MAX_BATCH_SIZE = 15


class SlideCard(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tag: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=80)
    body: str = Field(default="", max_length=240)
    points: list[str] = Field(default_factory=list)
    highlight: str = Field(default="", max_length=120)


class SlideStep(BaseModel):
    model_config = ConfigDict(extra="ignore")

    step_no: str = Field(default="", max_length=20)
    title: str = Field(default="", max_length=80)
    detail: str = Field(default="", max_length=200)
    tag: str = Field(default="", max_length=64)


class SlideQuiz(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question: str = Field(default="", max_length=320)
    options: list[str] = Field(default_factory=list)
    answer: str = Field(default="", max_length=160)
    explanation: str = Field(default="", max_length=320)


class SlideColumn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    heading: str = Field(default="", max_length=80)
    points: list[str] = Field(default_factory=list)


class SlideMetric(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str = Field(default="", max_length=60)
    value: str = Field(default="", max_length=60)
    detail: str = Field(default="", max_length=120)


class SlideTable(BaseModel):
    model_config = ConfigDict(extra="ignore")

    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)


class SlideItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: int = Field(default=1, ge=1, le=60)
    layout: SlideLayout = "concept_cards"
    section_tag: str = Field(default="", max_length=48)
    title: str = Field(default="", max_length=120)
    subtitle: str = Field(default="", max_length=200)
    bullets: list[str] = Field(default_factory=list)
    cards: list[SlideCard] = Field(default_factory=list)
    steps: list[SlideStep] = Field(default_factory=list)
    left_column: SlideColumn | None = None
    right_column: SlideColumn | None = None
    metrics: list[SlideMetric] = Field(default_factory=list)
    table: SlideTable | None = None
    quiz: SlideQuiz | None = None
    formula_latex: str = Field(default="", max_length=1000)
    visual_kind: SlideVisualKind = "none"
    visual_code: str = Field(default="", max_length=16_000)
    visual_brief: str = Field(default="", max_length=360)
    visual_id: str = Field(default="", max_length=64)
    visual_status: SlideVisualStatus = "none"
    visual_error: str = Field(default="", max_length=240)
    source_refs: list[str] = Field(default_factory=list)
    takeaway: str = Field(default="", max_length=180)
    speaker_notes: str = Field(default="", max_length=1600)


class PresentationOutlineItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: int = Field(ge=1, le=40)
    layout: SlideLayout = "content_bullets"
    title: str = Field(min_length=1, max_length=120)
    goal: str = Field(default="", max_length=240)
    visual_kind: SlideVisualKind = "none"


class PresentationOutlineResponse(BaseModel):
    title: str
    subtitle: str = ""
    theme: PptTheme = "academic_blue"
    slides: list[PresentationOutlineItem] = Field(default_factory=list)


class PresentationCreateRequest(ForgeModelSelectionMixin):
    title: str = Field(default="", max_length=120)
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    difficulty: ForgeDifficulty | None = None
    output_mode: PptOutputMode = "full_deck"
    purpose: PptPurpose = "lecture"
    density: PptDensity = "balanced"
    length_preset: PptLengthPreset = "auto"
    theme: PptTheme = "academic_blue"
    slide_count: int | None = Field(default=None, ge=4, le=40)
    slide_count_min: int | None = Field(default=None, ge=4, le=40)
    slide_count_max: int | None = Field(default=None, ge=4, le=40)
    audience: str = Field(default="", max_length=80)
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False
    focus_weak_points: bool = False
    svg_visual_mode: PptSvgVisualMode = "placeholder"
    outline: list[PresentationOutlineItem] | None = Field(default=None, min_length=4, max_length=40)

    @model_validator(mode="after")
    def validate_page_plan(self) -> PresentationCreateRequest:
        if self.outline is not None:
            if self.slide_count is not None and len(self.outline) != self.slide_count:
                raise ValueError("确认的页序与指定页数不一致。")
            if any(it.index != i or not it.title.strip() for i, it in enumerate(self.outline, 1)):
                raise ValueError("请检查页序及每页标题。")
        if self.slide_count_min and self.slide_count_max and self.slide_count_min > self.slide_count_max:
            raise ValueError("最少页数不能高于最多页数。")
        return self


class PresentationRefineRequest(ForgeModelSelectionMixin):
    base_revision: int | None = Field(default=None, ge=1)
    instruction: str = Field(min_length=1, max_length=2000)
    theme: PptTheme | None = None
    target_slide_index: int | None = Field(default=None, ge=1, le=60)


class PresentationOutlineUpdateRequest(BaseModel):
    base_revision: int | None = Field(default=None, ge=1)
    title: str | None = Field(default=None, max_length=120)
    custom_markdown: str | None = Field(default=None, max_length=80_000)
    slides: list[SlideItem] | None = None
    output_mode: PptOutputMode | None = None


class PresentationConvertRequest(ForgeModelSelectionMixin):
    base_revision: int | None = Field(default=None, ge=1)
    theme: PptTheme | None = None
    regenerate_from_markdown: bool = False


class PresentationThemeUpdateRequest(BaseModel):
    theme: PptTheme


class PresentationVisualGenerateRequest(ForgeModelSelectionMixin):
    intent: Literal["fill", "redraw"] = "fill"
    base_revision: int | None = Field(default=None, ge=1)
    base_updated_at: str | None = Field(default=None, max_length=64)
    visual_id: str | None = Field(default=None, max_length=64)
    expected_status: SlideVisualStatus | None = None
    extra_instruction: str = Field(default="", max_length=1000)


class PresentationResponse(BaseModel):
    id: str
    notebook_id: str
    title: str
    theme: PptTheme
    output_mode: PptOutputMode = "full_deck"
    difficulty: ForgeDifficulty
    config: dict[str, Any] = Field(default_factory=dict)
    slides: list[SlideItem] = Field(default_factory=list)
    slide_count: int = 0
    outline_markdown: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)
    source_ids: list[str] = Field(default_factory=list)
    conversation_ids: list[str] = Field(default_factory=list)
    revision: int = 1
    created_at: str
    updated_at: str


_CARD_OBJ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tag": {"type": "string"},
        "title": {"type": "string"},
        "body": {"type": "string"},
        "points": {"type": "array", "items": {"type": "string"}},
        "highlight": {"type": "string"},
    },
    "required": ["tag", "title", "body", "points", "highlight"],
    "additionalProperties": False,
}

_STEP_OBJ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "step_no": {"type": "string"},
        "title": {"type": "string"},
        "detail": {"type": "string"},
        "tag": {"type": "string"},
    },
    "required": ["step_no", "title", "detail", "tag"],
    "additionalProperties": False,
}

_COLUMN_OBJ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "heading": {"type": "string"},
        "points": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["heading", "points"],
    "additionalProperties": False,
}

_METRIC_OBJ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "label": {"type": "string"},
        "value": {"type": "string"},
        "detail": {"type": "string"},
    },
    "required": ["label", "value", "detail"],
    "additionalProperties": False,
}

_TABLE_OBJ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headers": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
    },
    "required": ["headers", "rows"],
    "additionalProperties": False,
}

_QUIZ_OBJ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "question": {"type": "string"},
        "options": {"type": "array", "items": {"type": "string"}},
        "answer": {"type": "string"},
        "explanation": {"type": "string"},
    },
    "required": ["question", "options", "answer", "explanation"],
    "additionalProperties": False,
}


def _slide_variant_schema(layouts: list[str], extra_props: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = {
        "index": {"type": "integer"},
        "layout": {"type": "string", "enum": layouts},
        "section_tag": {"type": "string"},
        "title": {"type": "string"},
        **extra_props,
        "speaker_notes": {"type": "string"},
    }
    return {
        "type": "object",
        "properties": props,
        "required": list(props.keys()),
        "additionalProperties": False,
    }


# Compact discriminated-by-layout slide variants (replaces legacy 26-required-field flat wall).
_SLIDE_VARIANT_SCHEMAS: list[dict[str, Any]] = [
    _slide_variant_schema(["cover", "section_divider"], {"subtitle": {"type": "string"}}),
    _slide_variant_schema(
        ["agenda", "concept_cards", "summary"],
        {
            "subtitle": {"type": "string"},
            "cards": {"type": "array", "items": _CARD_OBJ_SCHEMA},
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["process_steps"],
        {
            "subtitle": {"type": "string"},
            "steps": {"type": "array", "items": _STEP_OBJ_SCHEMA},
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["content_bullets"],
        {
            "subtitle": {"type": "string"},
            "bullets": {"type": "array", "items": {"type": "string"}},
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["two_column"],
        {
            "subtitle": {"type": "string"},
            "left_column": _COLUMN_OBJ_SCHEMA,
            "right_column": _COLUMN_OBJ_SCHEMA,
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["metric_cards"],
        {
            "subtitle": {"type": "string"},
            "metrics": {"type": "array", "items": _METRIC_OBJ_SCHEMA},
            "bullets": {"type": "array", "items": {"type": "string"}},
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["table_compare"],
        {
            "subtitle": {"type": "string"},
            "table": _TABLE_OBJ_SCHEMA,
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["formula_spotlight"],
        {
            "subtitle": {"type": "string"},
            "formula_latex": {"type": "string"},
            "cards": {"type": "array", "items": _CARD_OBJ_SCHEMA},
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["quiz_check"],
        {
            "quiz": _QUIZ_OBJ_SCHEMA,
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _slide_variant_schema(
        ["diagram_focus"],
        {
            "subtitle": {"type": "string"},
            "bullets": {"type": "array", "items": {"type": "string"}},
            "visual_kind": {"type": "string", "enum": ["none", "mermaid", "chart", "svg"]},
            "visual_code": {"type": "string"},
            "visual_id": {"type": "string"},
            "visual_brief": {"type": "string"},
            "takeaway": {"type": "string"},
            "source_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
]

_SLIDE_ITEM_SCHEMA: dict[str, Any] = {
    "anyOf": _SLIDE_VARIANT_SCHEMAS,
}

_PPT_COMPACT_JSON_CONTRACT = (
    '输出单个 JSON 对象 `{"title":"演示标题","slides":[...]}`，每页按 `layout` 仅输出该版式所需字段（禁止堆叠无关空字段）：\n'
    '- 共用必填：`index`(从1递增整数)、`layout`、`section_tag`、`title`、`speaker_notes`；非封面/过渡页附 `source_refs`。\n'
    '- `cover` / `section_divider`: 加 `subtitle`。\n'
    '- `agenda` / `concept_cards` / `summary`: 加 `subtitle`、`cards:[{tag,title,body,points,highlight}]`、`takeaway`。\n'
    '- `process_steps`: 加 `subtitle`、`steps:[{step_no,title,detail,tag}]`、`takeaway`。\n'
    '- `content_bullets`: 加 `subtitle`、`bullets`、`takeaway`。\n'
    '- `two_column`: 加 `subtitle`、`left_column:{heading,points}`、`right_column:{heading,points}`、`takeaway`。\n'
    '- `metric_cards`: 加 `subtitle`、`metrics:[{label,value,detail}]`、`bullets`、`takeaway`。\n'
    '- `table_compare`: 加 `subtitle`、`table:{headers,rows}`、`takeaway`。\n'
    '- `formula_spotlight`: 加 `subtitle`、`formula_latex`、`cards`、`takeaway`。\n'
    '- `quiz_check`: 加 `quiz:{question,options,answer,explanation}`。\n'
    '- `diagram_focus`: 加 `subtitle`、`bullets`、`visual_kind`("chart"|"mermaid"|"svg"|"none")、`visual_code`、`visual_id`、`visual_brief`、`takeaway`。\n'
    '  【重型 SVG 解耦红线】当 `visual_kind` 为 `"svg"` 时，严禁在 JSON 内手写完整 `<svg>` 代码！必须将 `visual_code` 留空 `""`，填写稳定 `visual_id`（如 `"vis-s5"`）和清晰 `visual_brief`，由独立步骤绘制并安全挂回。'
)

_OUTLINE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "slides": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "layout": {"type": "string", "enum": list(_VALID_SLIDE_LAYOUTS)},
                    "title": {"type": "string"},
                    "goal": {"type": "string"},
                    "visual_kind": {"type": "string", "enum": ["none", "mermaid", "chart", "svg"]},
                },
                "required": ["index", "layout", "title", "goal", "visual_kind"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "subtitle", "slides"],
    "additionalProperties": False,
}

_DECK_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "slides": {
            "type": "array",
            "items": _SLIDE_ITEM_SCHEMA,
        },
    },
    "required": ["title", "slides"],
    "additionalProperties": False,
}

_SINGLE_SLIDE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "slide": _SLIDE_ITEM_SCHEMA,
    },
    "required": ["slide"],
    "additionalProperties": False,
}


def load_ppt_master_skill_prompt() -> str:
    try:
        if _PPT_SKILL_PATH.exists():
            return _PPT_SKILL_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return "设计 16:9 高颜值教学幻灯片：每页聚焦 1 个核心要点、多版式轮换、图表与公式清晰、演讲备注自然。"


def _normalize_one_slide(raw: dict[str, Any], index: int) -> SlideItem:
    valid_layouts = set(_VALID_SLIDE_LAYOUTS)
    valid_visuals = {"none", "mermaid", "chart", "svg"}
    layout = str(raw.get("layout") or "concept_cards").strip()
    if layout not in valid_layouts:
        layout = "concept_cards"
    section_tag = str(raw.get("section_tag") or "").strip()[:48]
    title = str(raw.get("title") or "").strip()[:120] or f"第 {index} 页"
    subtitle = str(raw.get("subtitle") or "").strip()[:200]
    bullets = [str(b).strip()[:240] for b in (raw.get("bullets") or []) if str(b).strip()][:8]
    takeaway = str(raw.get("takeaway") or "").strip()[:180]

    cards: list[SlideCard] = []
    for c in (raw.get("cards") or [])[:4]:
        if isinstance(c, dict) and (c.get("title") or c.get("body")):
            c_pts = [str(x).strip()[:120] for x in (c.get("points") or []) if str(x).strip()][:4]
            cards.append(
                SlideCard(
                    tag=str(c.get("tag") or "").strip()[:40],
                    title=str(c.get("title") or "").strip()[:80],
                    body=str(c.get("body") or "").strip()[:240],
                    points=c_pts,
                    highlight=str(c.get("highlight") or "").strip()[:120],
                )
            )

    steps: list[SlideStep] = []
    for si, st in enumerate((raw.get("steps") or [])[:5], 1):
        if isinstance(st, dict) and (st.get("title") or st.get("detail")):
            steps.append(
                SlideStep(
                    step_no=str(st.get("step_no") or f"0{si}").strip()[:20],
                    title=str(st.get("title") or "").strip()[:80],
                    detail=str(st.get("detail") or "").strip()[:200],
                    tag=str(st.get("tag") or "").strip()[:64],
                )
            )

    left_col = None
    if isinstance(raw.get("left_column"), dict):
        lc = raw["left_column"]
        left_col = SlideColumn(
            heading=str(lc.get("heading") or "").strip()[:80],
            points=[str(x).strip()[:200] for x in (lc.get("points") or []) if str(x).strip()][:6],
        )
    elif raw.get("left_heading") or raw.get("left_points"):
        left_col = SlideColumn(
            heading=str(raw.get("left_heading") or "").strip()[:80],
            points=[str(x).strip()[:200] for x in (raw.get("left_points") or []) if str(x).strip()][:6],
        )

    right_col = None
    if isinstance(raw.get("right_column"), dict):
        rc = raw["right_column"]
        right_col = SlideColumn(
            heading=str(rc.get("heading") or "").strip()[:80],
            points=[str(x).strip()[:200] for x in (rc.get("points") or []) if str(x).strip()][:6],
        )
    elif raw.get("right_heading") or raw.get("right_points"):
        right_col = SlideColumn(
            heading=str(raw.get("right_heading") or "").strip()[:80],
            points=[str(x).strip()[:200] for x in (raw.get("right_points") or []) if str(x).strip()][:6],
        )

    metrics: list[SlideMetric] = []
    for m in (raw.get("metrics") or [])[:4]:
        if isinstance(m, dict) and (m.get("label") or m.get("value")):
            metrics.append(
                SlideMetric(
                    label=str(m.get("label") or "").strip()[:60],
                    value=str(m.get("value") or "").strip()[:60],
                    detail=str(m.get("detail") or "").strip()[:120],
                )
            )

    table = None
    if isinstance(raw.get("table"), dict):
        tb = raw["table"]
        headers = [str(h).strip()[:60] for h in (tb.get("headers") or []) if str(h).strip()][:6]
        rows = [
            [str(c).strip()[:120] for c in r[: len(headers) or 6]]
            for r in (tb.get("rows") or [])[:8]
            if isinstance(r, list) and any(str(c).strip() for c in r)
        ]
        if headers or rows:
            table = SlideTable(headers=headers, rows=rows)
    elif raw.get("table_headers") or raw.get("table_rows"):
        headers = [str(h).strip()[:60] for h in (raw.get("table_headers") or []) if str(h).strip()][:6]
        rows = [
            [str(c).strip()[:120] for c in r[: len(headers) or 6]]
            for r in (raw.get("table_rows") or [])[:8]
            if isinstance(r, list) and any(str(c).strip() for c in r)
        ]
        if headers or rows:
            table = SlideTable(headers=headers, rows=rows)

    quiz = None
    if isinstance(raw.get("quiz"), dict) and raw["quiz"].get("question"):
        qz = raw["quiz"]
        quiz = SlideQuiz(
            question=str(qz.get("question") or "").strip()[:320],
            options=[str(o).strip()[:140] for o in (qz.get("options") or []) if str(o).strip()][:5],
            answer=str(qz.get("answer") or "").strip()[:160],
            explanation=str(qz.get("explanation") or "").strip()[:320],
        )
    elif str(raw.get("quiz_question") or "").strip():
        quiz = SlideQuiz(
            question=str(raw.get("quiz_question") or "").strip()[:320],
            options=[str(o).strip()[:140] for o in (raw.get("quiz_options") or []) if str(o).strip()][:5],
            answer=str(raw.get("quiz_answer") or "").strip()[:160],
            explanation=str(raw.get("quiz_explanation") or "").strip()[:320],
        )

    formula = str(raw.get("formula_latex") or "").strip()
    if formula.startswith("$$") and formula.endswith("$$") and len(formula) >= 4:
        formula = formula[2:-2].strip()
    elif formula.startswith("$") and formula.endswith("$") and len(formula) >= 2:
        formula = formula[1:-1].strip()

    vkind = str(raw.get("visual_kind") or "none").strip().lower()
    vcode = str(raw.get("visual_code") or "").strip()
    vbrief = str(raw.get("visual_brief") or "").strip()[:360]
    raw_vid = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw.get("visual_id") or "").strip())[:48]
    raw_vstatus = str(raw.get("visual_status") or "").strip().lower()
    verror = str(raw.get("visual_error") or "").strip()[:240]

    vstatus: SlideVisualStatus = "none"
    vid = ""
    if vkind not in valid_visuals:
        vkind = "none"
        vcode = ""
    elif vkind == "svg":
        if vcode:
            cleaned_svg = sanitize_svg_markup(vcode)
            if cleaned_svg:
                vcode = cleaned_svg
                vid = raw_vid or f"vis-s{index}"
                vstatus = "ready"
            elif vbrief or raw_vid:
                vcode = ""
                vid = raw_vid or f"vis-s{index}"
                vstatus = "placeholder"
            else:
                vkind = "none"
                vcode = ""
        elif vbrief or raw_vid or layout == "diagram_focus":
            vid = raw_vid or f"vis-s{index}"
            vstatus = "failed" if raw_vstatus == "failed" else "placeholder"
        else:
            vkind = "none"
    elif vkind in ("mermaid", "chart"):
        if vcode:
            vid = raw_vid or f"vis-s{index}"
            vstatus = "ready"
        else:
            vkind = "none"
            vcode = ""
    # Never truncate an untrusted string into a matching filename. Validate
    # before applying the five-reference display limit at the write boundary.
    refs = raw.get("source_refs")
    source_refs = [r for r in refs if isinstance(r, str) and len(r) <= 300] if isinstance(refs, list) else []

    return SlideItem(
        index=index,
        layout=layout,  # type: ignore[arg-type]
        section_tag=section_tag,
        title=title,
        subtitle=subtitle,
        bullets=bullets,
        cards=cards,
        steps=steps,
        left_column=left_col if (left_col and (left_col.heading or left_col.points)) else None,
        right_column=right_col if (right_col and (right_col.heading or right_col.points)) else None,
        metrics=metrics,
        table=table,
        quiz=quiz,
        formula_latex=formula[:1000],
        visual_kind=vkind,  # type: ignore[arg-type]
        visual_code=vcode[:16_000],
        visual_brief=vbrief,
        visual_id=vid,
        visual_status=vstatus,
        visual_error=verror if vstatus == "failed" else "",
        source_refs=source_refs,
        takeaway=takeaway,
        speaker_notes=str(raw.get("speaker_notes") or "").strip()[:1600],
    )


def _check_slide_refs(slides: list[SlideItem], resolve: Callable[[str], str]) -> None:
    for slide in slides:
        checked = []
        for raw in slide.source_refs:
            citation = resolve(raw)
            if citation and len(citation) <= 140 and citation not in checked:
                checked.append(citation)
                if len(checked) == 5:
                    break
        slide.source_refs = checked


def _checked_pages(
    result: llm_bridge.ForgeLLMResult, raw: Any, minimum: int, maximum: int, *, first: int = 1,
) -> list[dict[str, Any]]:
    """Check the original page sequence before normalization can silently renumber it."""
    if result.truncated:
        raise WorkspaceError(502, "forge_output_truncated", "模型输出被截断，请减少页数或重试。")
    if not isinstance(raw, list) or not minimum <= len(raw) <= maximum:
        count = len(raw) if isinstance(raw, list) else 0
        expected = str(minimum) if minimum == maximum else f"{minimum}–{maximum}"
        raise WorkspaceError(502, "forge_invalid_model_output", f"从第 {first} 页起应生成 {expected} 页，实际收到 {count} 页，请重试。")
    for i, page in enumerate(raw, first):
        if (not isinstance(page, dict) or type(page.get("index")) is not int or page["index"] != i
                or not isinstance(page.get("title"), str) or not page["title"].strip()):
            raise WorkspaceError(502, "forge_invalid_model_output", f"第 {i} 页的页码或标题有误，请重试。")
    return raw


def _normalize_slides(raw_slides: Any, fallback_title: str) -> list[SlideItem]:
    if not isinstance(raw_slides, list):
        return []
    out: list[SlideItem] = []
    for raw in raw_slides[:40]:
        if not isinstance(raw, dict):
            continue
        out.append(_normalize_one_slide(raw, len(out) + 1))
    if out and out[0].layout != "cover":
        out[0] = out[0].model_copy(update={"layout": "cover", "title": out[0].title or fallback_title})
    return out


_LAYOUT_LABELS: dict[str, str] = {
    "cover": "封面页（主标题 + 课程定位）",
    "agenda": "课程路线图（左总纲 + 右横向条带）",
    "section_divider": "章节过渡页（大号序号 + 核心问题）",
    "concept_cards": "三段式结构概念卡（顶带 + 子要点 + 考点锚点）",
    "process_steps": "横向里程碑流程链路（节点 + 动作 + 产出标）",
    "content_bullets": "结构化要点页",
    "two_column": "双栏对比页（左右分栏 + VS 分隔）",
    "metric_cards": "核心指标 / 权重看板",
    "diagram_focus": "图示主角页（主题配色图示 + 要点拆解）",
    "formula_spotlight": "核心公式与定理焦点页",
    "table_compare": "对比矩阵表",
    "quiz_check": "随堂自测 / 真题快检（点击揭晓答案）",
    "summary": "收束复盘与复习清单",
}


def render_presentation_markdown(pres: PresentationResponse) -> str:
    """Build a source-grounded Markdown PPT outline.

    In ``outline_only`` mode, intentionally strips all visual theme/color/layout
    directives so external PPT Agents / AiPPT / Gamma have full creative freedom
    while receiving rich, source-grounded academic content, citations, and notes.
    """
    cfg = pres.config or {}
    meta = pres.meta or {}
    is_outline_only = pres.output_mode == "outline_only"
    purpose_key = str(cfg.get("purpose") or "lecture")
    density_key = str(cfg.get("density") or "balanced")
    purpose_label = (PPT_PURPOSE_META.get(purpose_key) or PPT_PURPOSE_META["lecture"])["label"]  # type: ignore[arg-type]
    density_label = (PPT_DENSITY_META.get(density_key) or PPT_DENSITY_META["balanced"])["label"]  # type: ignore[arg-type]
    theme_meta = PPT_THEME_META.get(pres.theme, PPT_THEME_META["academic_blue"])
    audience = str(cfg.get("audience") or (PPT_PURPOSE_META.get(purpose_key) or PPT_PURPOSE_META["lecture"])["audience"])  # type: ignore[arg-type]
    source_files = [str(x).strip() for x in (meta.get("source_filenames") or []) if str(x).strip()]
    conv_titles = [str(x).strip() for x in (meta.get("conversation_titles") or []) if str(x).strip()]
    extra_prompt = str(cfg.get("extra_prompt") or "").strip()

    intro_quote = (
        "> **ExamNotebook 深度融合 PPT 内容大纲** · 纯内容结构化输出（含资料溯源与讲师口播备注，不含视觉配色与版式限制），可直接导入 AiPPT / Gamma / Kimi PPT / Slidev，或交付专业 PPT Agent 自由排版。"
        if is_outline_only
        else "> **ExamNotebook 深度融合 PPT 创作大纲** · 可直接导入 AiPPT / Gamma / Kimi PPT / Slidev，或交付专业 PPT Agent 执行视觉精修与母版排版。"
    )

    lines: list[str] = [
        f"# {pres.title}",
        "",
        intro_quote,
        "",
        "## 内容总览与资料融合说明" if is_outline_only else "## 创作总控与资料融合说明",
        "",
        "| 维度 | 设定 |",
        "| --- | --- |",
        f"| **演示场景** | {purpose_label}（{audience}） |",
        f"| **信息密度** | {density_label} |",
        f"| **计划页数** | 共 {len(pres.slides)} 页（版本 v{pres.revision}） |",
    ]
    if not is_outline_only:
        lines.append(
            f"| **建议视觉基调** | {theme_meta['label']}（画布 `{theme_meta['bg']}` / 主强调色 `{theme_meta['accent']}`） |"
        )
    lines.append(
        f"| **融合课程原件** | {'、'.join(f'`{f}`' for f in source_files) if source_files else '自由创作模式（未限定特定课程文件）'} |"
    )
    if conv_titles:
        lines.append(f"| **融合对话沉淀** | {'、'.join(conv_titles)} |")
    if extra_prompt:
        lines.append(f"| **补充定制指令** | {extra_prompt} |")

    for idx, s in enumerate(pres.slides, 1):
        lines.extend([
            "",
            "---",
            "",
            f"## 第 {idx:02d} 页：{s.title}",
            "",
        ])
        if is_outline_only:
            if s.section_tag.strip():
                lines.append(f"**所属章节**：`{s.section_tag.strip()}`")
        else:
            meta_bits = [f"**建议版式**：{_LAYOUT_LABELS.get(s.layout, s.layout)}"]
            if s.section_tag.strip():
                meta_bits.append(f"**章节定位**：`{s.section_tag.strip()}`")
            if s.visual_kind != "none":
                meta_bits.append(f"**配图类型**：`{s.visual_kind}`")
            lines.append(" · ".join(meta_bits))
        if s.subtitle.strip():
            lines.append(f"\n**核心结论**：{s.subtitle.strip()}" if is_outline_only else f"\n**副标题 / 核心洞察**：{s.subtitle.strip()}")

        if s.cards:
            lines.append("")
            for ci, c in enumerate(s.cards, 1):
                tag_prefix = f"[{c.tag}] " if c.tag.strip() else f"[{ci:02d}] "
                lines.append(f"### {tag_prefix}{c.title}")
                if c.body.strip():
                    lines.append(f"- **核心阐述**：{c.body.strip()}")
                for pt in c.points:
                    if pt.strip():
                        lines.append(f"- {pt.strip()}")
                if c.highlight.strip():
                    lines.append(f"- **考点 / 锚点**：`{c.highlight.strip()}`")
                lines.append("")

        if s.steps:
            lines.append("")
            for si, st in enumerate(s.steps, 1):
                no = st.step_no.strip() or f"{si:02d}"
                tag_part = f"（产出/条件：`{st.tag.strip()}`）" if st.tag.strip() else ""
                lines.append(f"{si}. **[{no}] {st.title}**{tag_part}：{st.detail}")

        if s.left_column or s.right_column:
            lines.append("")
            if s.left_column:
                heading_prefix = "" if is_outline_only else "左侧："
                lines.append(f"### {heading_prefix}{s.left_column.heading or '维度 A'}")
                for pt in s.left_column.points:
                    lines.append(f"- {pt}")
                lines.append("")
            if s.right_column:
                heading_prefix = "" if is_outline_only else "右侧："
                lines.append(f"### {heading_prefix}{s.right_column.heading or '维度 B'}")
                for pt in s.right_column.points:
                    lines.append(f"- {pt}")

        if s.metrics:
            lines.append("")
            lines.append("| 指标 / 维度 | 核心数值 | 说明 |")
            lines.append("| --- | --- | --- |")
            for m in s.metrics:
                lines.append(f"| {m.label} | **{m.value}** | {m.detail} |")

        if s.table and (s.table.headers or s.table.rows):
            lines.append("")
            headers = s.table.headers or [f"列 {i+1}" for i in range(max((len(r) for r in s.table.rows), default=1))]
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("| " + " | ".join("---" for _ in headers) + " |")
            for r in s.table.rows:
                padded = [r[i] if i < len(r) else "" for i in range(len(headers))]
                lines.append("| " + " | ".join(padded) + " |")

        if s.formula_latex.strip():
            lines.extend(["", "$$", s.formula_latex.strip(), "$$"])

        if s.quiz and s.quiz.question.strip():
            lines.extend(["", f"**随堂自测题干**：{s.quiz.question.strip()}"])
            for opt in s.quiz.options:
                lines.append(f"- {opt}")
            lines.append(f"- **参考答案**：{s.quiz.answer or '见解析'}")
            if s.quiz.explanation.strip():
                lines.append(f"- **一句话秒解**：{s.quiz.explanation.strip()}")

        if s.bullets and not (s.cards and s.layout in ("agenda", "concept_cards", "summary")):
            lines.append("")
            for b in s.bullets:
                if b.strip():
                    lines.append(f"- {b.strip()}")

        if is_outline_only:
            if s.visual_kind in ("chart", "mermaid") and s.visual_code.strip():
                lines.append("")
                lines.append("#### 图表数据 / 逻辑关系参考")
                lang = "json" if s.visual_kind == "chart" else s.visual_kind
                lines.extend([f"```{lang}", s.visual_code.strip(), "```"])
        elif s.visual_brief.strip() or (s.visual_kind != "none" and s.visual_code.strip()):
            lines.append("")
            lines.append("#### 可视化配图与设计指令")
            if s.visual_brief.strip():
                lines.append(f"- **构图建议**：{s.visual_brief.strip()}")
            if s.visual_kind != "none" and s.visual_code.strip():
                lang = "json" if s.visual_kind == "chart" else s.visual_kind
                lines.extend([f"```{lang}", s.visual_code.strip(), "```"])

        if s.takeaway.strip():
            lines.extend(["", f"> **本页核心提示 / 考场口诀**：{s.takeaway.strip()}"])

        if s.source_refs:
            lines.extend(["", f"**资料溯源**：{' ｜ '.join(s.source_refs)}"])

        if s.speaker_notes.strip():
            lines.extend(["", f"> **演讲者口播稿**：{s.speaker_notes.strip()}"])

    lines.append("")
    return "\n".join(lines)


def _row_to_presentation(row: sqlite3.Row) -> PresentationResponse:
    raw_slides = json.loads(row["slides_json"] or "[]")
    slides = [SlideItem.model_validate(s) for s in raw_slides if isinstance(s, dict)]
    theme = str(row["theme"] or "academic_blue")
    if theme not in PPT_THEME_META:
        theme = "academic_blue"
    cfg = json.loads(row["config_json"] or "{}")
    meta = json.loads(row["meta_json"] or "{}")
    out_mode: PptOutputMode = "outline_only" if cfg.get("output_mode") == "outline_only" else "full_deck"
    pres = PresentationResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        title=str(row["title"]),
        theme=theme,  # type: ignore[arg-type]
        output_mode=out_mode,
        difficulty=row["difficulty"],
        config=cfg,
        slides=slides,
        slide_count=len(slides),
        outline_markdown="",
        meta=meta,
        source_ids=json.loads(row["source_ids_json"] or "[]"),
        conversation_ids=json.loads(row["conversation_ids_json"] or "[]"),
        revision=int(row["revision"] or 1),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )
    custom_md = str(meta.get("custom_markdown") or "").strip()
    pres.outline_markdown = custom_md if custom_md else render_presentation_markdown(pres)
    return pres


def list_presentations(conn: sqlite3.Connection, notebook_id: str) -> list[PresentationResponse]:
    rows = conn.execute(
        """
        SELECT * FROM forge_presentations
        WHERE notebook_id = ?
        ORDER BY updated_at DESC, id DESC
        """,
        (notebook_id,),
    ).fetchall()
    return [_row_to_presentation(r) for r in rows]


def get_presentation(conn: sqlite3.Connection, notebook_id: str, pres_id: str) -> PresentationResponse:
    row = conn.execute(
        "SELECT * FROM forge_presentations WHERE id = ? AND notebook_id = ?",
        (pres_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的演示 PPT。")
    return _row_to_presentation(row)


def update_presentation_theme(
    conn: sqlite3.Connection, notebook_id: str, pres_id: str, theme: PptTheme
) -> PresentationResponse:
    now = utc_now()
    changed = conn.execute(
        "UPDATE forge_presentations SET theme = ?, updated_at = ? WHERE id = ? AND notebook_id = ?",
        (theme, now, pres_id, notebook_id),
    ).rowcount
    if not changed:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的演示 PPT。")
    return get_presentation(conn, notebook_id, pres_id)


def delete_presentation(
    conn: sqlite3.Connection,
    notebook_id: str,
    pres_id: str,
    *,
    base_revision: int | None,
    base_updated_at: str | None,
) -> None:
    # Optional images, theme changes and renames also change the confirmed snapshot.
    if not base_revision or not base_updated_at:
        raise WorkspaceError(409, "forge_revision_conflict", "无法确认要删除的版本，请刷新后重新确认。")
    changed = conn.execute(
        "DELETE FROM forge_presentations WHERE id = ? AND notebook_id = ? AND revision = ? AND updated_at = ?",
        (pres_id, notebook_id, base_revision, base_updated_at),
    ).rowcount
    if not changed:
        if not conn.execute(
            "SELECT 1 FROM forge_presentations WHERE id = ? AND notebook_id = ?",
            (pres_id, notebook_id),
        ).fetchone():
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的演示 PPT，请刷新后重新确认。")
        raise WorkspaceError(409, "forge_revision_conflict", "演示文稿已更新，未删除。请刷新后重新确认。")


def _resolve_slide_range(req: PresentationCreateRequest) -> tuple[int, int, str]:
    """Resolve slide count bounds (min_n, max_n, human_label) supporting AI auto-range (6–32) & exact custom count (4–40)."""
    if req.outline:
        n = max(4, min(40, len(req.outline)))
        return n, n, f"严格按大纲 {n} 页"
    if req.length_preset == "custom" and req.slide_count is not None:
        n = max(4, min(40, int(req.slide_count)))
        return n, n, f"指定 {n} 页"
    if req.length_preset in ("brief", "standard"):
        lo, hi = PPT_LENGTH_RANGES[req.length_preset]
        label = "精简速览" if req.length_preset == "brief" else "标准课件"
        return lo, hi, f"{label}（自主决定 {lo}–{hi} 页）"
    # length_preset == "auto": honor explicit min/max, or legacy direct slide_count if supplied without bounds
    if req.slide_count_min is not None or req.slide_count_max is not None:
        lo = max(4, min(40, int(req.slide_count_min or 6)))
        hi = max(lo, min(40, int(req.slide_count_max or max(lo, 32))))
        return lo, hi, f"AI 自适应（{lo}–{hi} 页）"
    if req.slide_count is not None:
        n = max(4, min(40, int(req.slide_count)))
        return n, n, f"指定 {n} 页"
    lo, hi = PPT_LENGTH_RANGES["auto"]
    return lo, hi, f"AI 自适应（依据资料体量自主决定 {lo}–{hi} 页：小专题 8–15 页、整章多资料 18–32 页，宁精勿水）"


def _resolve_conversation_titles(conn: sqlite3.Connection, notebook_id: str, conv_ids: list[str]) -> list[str]:
    clean_ids = list(dict.fromkeys(str(c).strip() for c in conv_ids if str(c).strip()))[:200]
    if not clean_ids:
        return []
    placeholders = ",".join("?" for _ in clean_ids)
    try:
        rows = conn.execute(
            f"SELECT title FROM conversations WHERE notebook_id = ? AND id IN ({placeholders})",
            (notebook_id, *clean_ids),
        ).fetchall()
        return [str(r["title"]).strip() for r in rows if str(r["title"]).strip()]
    except sqlite3.OperationalError:
        return []


def update_presentation_outline(
    conn: sqlite3.Connection,
    notebook_id: str,
    pres_id: str,
    req: PresentationOutlineUpdateRequest,
) -> PresentationResponse:
    current = get_presentation(conn, notebook_id, pres_id)
    if req.base_revision is not None and current.revision != req.base_revision:
        raise WorkspaceError(409, "forge_revision_conflict", "大纲已有更新，请刷新后重试。")

    next_title = req.title.strip()[:120] if (req.title and req.title.strip()) else current.title
    next_slides = req.slides if req.slides is not None else current.slides
    cfg = dict(current.config)
    meta = dict(current.meta)

    if req.output_mode is not None:
        cfg["output_mode"] = req.output_mode
    if req.custom_markdown is not None:
        cleaned_md = req.custom_markdown.strip()
        if cleaned_md:
            meta["custom_markdown"] = cleaned_md
        else:
            meta.pop("custom_markdown", None)
    elif req.slides is not None:
        # Structured slide edits invalidate stale custom_markdown snapshot
        meta.pop("custom_markdown", None)

    now = utc_now()
    next_rev = current.revision + 1
    conn.execute(
        """
        UPDATE forge_presentations
        SET title = ?, config_json = ?, slides_json = ?, slide_count = ?, meta_json = ?,
            revision = ?, updated_at = ?
        WHERE id = ? AND notebook_id = ?
        """,
        (
            next_title,
            json.dumps(cfg, ensure_ascii=False),
            json.dumps([s.model_dump() for s in next_slides], ensure_ascii=False),
            len(next_slides),
            json.dumps(meta, ensure_ascii=False),
            next_rev,
            now,
            pres_id,
            notebook_id,
        ),
    )
    return get_presentation(conn, notebook_id, pres_id)


def _check_presentation_snapshot(conn: sqlite3.Connection, current: PresentationResponse) -> None:
    # Theme switches and renames do not increment the content revision.
    row = conn.execute(
        "SELECT revision, theme, title FROM forge_presentations WHERE id = ? AND notebook_id = ?",
        (current.id, current.notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "forge_target_deleted", "目标演示文稿已被删除，操作已中止。")
    if (row["revision"], row["theme"], row["title"]) != (current.revision, current.theme, current.title):
        raise WorkspaceError(409, "forge_revision_conflict", "演示文稿在生成期间已有变化，请刷新后重试。")


async def convert_outline_to_deck(
    store: WorkspaceStore,
    notebook_id: str,
    pres_id: str,
    req: PresentationConvertRequest,
) -> PresentationResponse:
    """Promote an `outline_only` blueprint into a full playable 16:9 PPT deck.
    If the user manually edited `custom_markdown` (or requested regeneration), synchronize slides via LLM first.
    """
    with store.transaction(write=False) as conn:
        current = get_presentation(conn, notebook_id, pres_id)
        if req.base_revision is not None and current.revision != req.base_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "大纲已有更新，请刷新后重试。")
        custom_md = str((current.meta or {}).get("custom_markdown") or "").strip()
        need_llm = bool(custom_md or req.regenerate_from_markdown)
        target = (
            resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind or current.config.get("provider_kind"),
                provider_id=req.provider_id or current.config.get("provider_id"),
                recipient_revision=req.selected_revision,
                model=req.model or current.config.get("model"),
                reasoning_effort=req.reasoning_effort or current.config.get("reasoning_effort"),
            )
            if need_llm
            else None
        )

    slides = list(current.slides)
    next_title = current.title
    next_theme = req.theme or current.theme
    meta = dict(current.meta)

    if need_llm and target is not None:
        skill_block = load_ppt_master_skill_prompt()
        use_strict_conv = llm_bridge.target_supports_strict_json_schema(target)
        sys_prompt = assemble_forge_prompt(
            goal="将用户审核定稿的 PPT Markdown 大纲精准转译为 16:9 结构化幻灯片数组。",
            grounding="100% 尊重用户修订后的页序、标题、要点、公式与随堂题。",
            output_contract=(
                "每页仅按对应 `layout` 输出所需字段；若需 `svg` 图示请保持 `visual_code` 为空并填写 `visual_id` 与 `visual_brief`。"
                + ("" if use_strict_conv else f"\n{_PPT_COMPACT_JSON_CONTRACT}")
            ),
            done_criteria="页数与用户定稿大纲逐页一致，每页标题与结构完整；JSON 顶层 `title` 只写简洁主题名，严禁写入页数或张数后缀。",
            extras=(skill_block,),
        )
        user_prompt = (
            f"【用户定稿的 Markdown 大纲】\n{custom_md or current.outline_markdown}"
        )
        conv_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="long_document",
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            estimated_content_tokens=max(4000, min(14000, max(len(current.slides), 8) * 650)),
            timeout_seconds=600.0,
            compact_schema_contract=not use_strict_conv,
        )
        with llm_bridge.bind_forge_execution_plan(conv_plan):
            llm_res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=user_prompt,
                json_schema=_DECK_JSON_SCHEMA,
                schema_name="forge_presentation_convert",
                timeout_seconds=conv_plan.timeout_seconds,
                generation_params=conv_plan.to_generation_params(),
            )
        parsed = try_parse_json_object(llm_res.text) or {}
        # A manually edited outline may intentionally add or remove pages.
        headings = re.findall(r"^##\s+第\s*\d+\s*页", custom_md, flags=re.MULTILINE)
        count = len(headings) if custom_md else len(current.slides)
        lo, hi = (count, count) if count else (min(4, len(current.slides)) or 1, 40)
        slides = _normalize_slides(_checked_pages(llm_res, parsed.get("slides"), lo, min(hi, 40)), current.title)
        # Conversion receives only the edited outline, no indexed excerpts.
        for slide in slides:
            slide.source_refs = []
        next_title = reconcile_generated_title_count(str(parsed.get("title") or ""), unit="页") or current.title
        meta["model"] = llm_res.model
        meta.pop("custom_markdown", None)

    cfg = dict(current.config)
    cfg["output_mode"] = "full_deck"
    cfg["theme"] = next_theme
    cfg["slide_count"] = len(slides)
    now = utc_now()
    next_rev = current.revision + 1
    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        _check_presentation_snapshot(conn, current)
        conn.execute(
            """
            UPDATE forge_presentations
            SET title = ?, theme = ?, config_json = ?, slides_json = ?, slide_count = ?,
                meta_json = ?, revision = ?, updated_at = ?
            WHERE id = ? AND notebook_id = ?
            """,
            (
                next_title,
                next_theme,
                json.dumps(cfg, ensure_ascii=False),
                json.dumps([s.model_dump() for s in slides], ensure_ascii=False),
                len(slides),
                json.dumps(meta, ensure_ascii=False),
                next_rev,
                now,
                pres_id,
                notebook_id,
            ),
        )
        return get_presentation(conn, notebook_id, pres_id)


async def preview_presentation_outline(
    store: WorkspaceStore,
    notebook_id: str,
    req: PresentationCreateRequest,
) -> PresentationOutlineResponse:
    with store.transaction(write=False) as conn:
        effective_source_ids = (
            [] if (req.allow_free_generation and req.source_ids is None) else req.source_ids
        )
        query_hint = " ".join(p for p in (req.title.strip(), req.extra_prompt.strip()) if p)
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
        budget = resolve_target_grounding_budget(target, 18, 6500)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=effective_source_ids,
            conversation_ids=req.conversation_ids,
            requested_difficulty=req.difficulty,
            allow_empty_evidence=req.allow_free_generation,
            budget=budget,
            query_hint=query_hint or None,
            coverage_hint=req.extra_prompt.strip(),
        )
        if target_err is not None:
            raise target_err
        assert target is not None

    purpose_meta = PPT_PURPOSE_META.get(req.purpose, PPT_PURPOSE_META["lecture"])
    density_meta = PPT_DENSITY_META.get(req.density, PPT_DENSITY_META["balanced"])
    min_n, max_n, range_label = _resolve_slide_range(req)
    audience = req.audience.strip() or purpose_meta["audience"]
    title = req.title.strip() or f"{bundle.notebook_title} · {purpose_meta['label']}"
    skill_block = load_ppt_master_skill_prompt()
    page_rule = (
        f"请规划一套正好 {min_n} 页的演示文稿大纲"
        if min_n == max_n
        else f"请根据下方资料体量自主规划 {min_n}–{max_n} 页演示文稿大纲（宁精勿水，不凑空页）"
    )
    sys_prompt = (
        f"{skill_block}\n\n"
        f"【演示场景】{purpose_meta['label']}：{purpose_meta['prompt']}\n"
        f"【信息密度】{density_meta['label']}：{density_meta['prompt']}\n"
        f"{page_rule}，严格输出 JSON（第 1 页必为 cover，末页必为 summary，合理轮换版式并安排合适的数据图或分支架构图）。\n"
        "标题规则：JSON 中的 `title` 只写简洁主题名，严禁包含页数或张数后缀（如「（15页）」「(共20张)」）。"
    )
    user_prompt = (
        f"课程名称：{bundle.notebook_title}\n"
        f"PPT 标题：{title}\n"
        f"篇幅控制：{range_label}｜演示场景：{purpose_meta['label']}（{audience}）｜信息密度：{density_meta['label']}\n"
        + (f"用户补充要求：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
        + "\n"
        + bundle.render_prompt_context(max_chars=budget.max_chars)
    )
    ol_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="short_structured",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=2400,
        step_max_tokens=10240,
        timeout_seconds=180.0,
    )
    with llm_bridge.bind_forge_execution_plan(ol_plan):
        res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            json_schema=_OUTLINE_JSON_SCHEMA,
            schema_name="forge_ppt_outline",
            timeout_seconds=ol_plan.timeout_seconds,
            generation_params=ol_plan.to_generation_params(),
        )
    parsed = try_parse_json_object(res.text) or {}
    items = _parse_outline_items(_checked_pages(res, parsed.get("slides"), min_n, max_n))
    raw_outline_title = str(parsed.get("title") or "").strip()
    clean_outline_title = (
        req.title.strip()
        or reconcile_generated_title_count(raw_outline_title, unit="页")
        or title
    )
    return PresentationOutlineResponse(
        title=clean_outline_title[:120],
        subtitle=str(parsed.get("subtitle") or f"{bundle.notebook_title} · {audience}").strip()[:200],
        theme=req.theme,
        slides=items,
    )


def _split_outline_batches(
    items: list[PresentationOutlineItem], max_batch_size: int = PPT_MAX_BATCH_SIZE
) -> list[list[PresentationOutlineItem]]:
    """Split a long slide plan (>20 slides) into balanced sequential batches to avoid truncation."""
    total = len(items)
    if total <= max_batch_size:
        return [items] if items else []
    n_batches = math.ceil(total / max_batch_size)
    chunk_len = math.ceil(total / n_batches)
    return [items[i : i + chunk_len] for i in range(0, total, chunk_len)]


def _parse_outline_items(raw_slides: list[dict[str, Any]]) -> list[PresentationOutlineItem]:
    items: list[PresentationOutlineItem] = []
    valid_layouts = set(_VALID_SLIDE_LAYOUTS)
    valid_visuals = {"none", "mermaid", "chart", "svg"}
    for raw in raw_slides:
        lay = str(raw.get("layout") or "concept_cards")
        if lay not in valid_layouts:
            lay = "concept_cards"
        vk = str(raw.get("visual_kind") or "none")
        if vk not in valid_visuals:
            vk = "none"
        items.append(
            PresentationOutlineItem(
                index=len(items) + 1,
                layout=lay,  # type: ignore[arg-type]
                title=str(raw.get("title") or f"第 {len(items) + 1} 页").strip()[:120],
                goal=str(raw.get("goal") or "").strip()[:240],
                visual_kind=vk,  # type: ignore[arg-type]
            )
        )
    return items


def _planning_evidence(bundle: CourseEvidenceBundle, rendered: str, query: str) -> str:
    """Pack already rendered source entries for the long-deck outline only."""
    limit = 10_000
    if len(rendered) <= limit:
        return rendered
    marker = "【课程已索引资料摘录】\n"
    before, header, body = rendered.partition(marker)
    if not header or not bundle.chunks:
        return rendered[:limit]
    prefix = before + header
    entries = []
    offset = 0
    for i, chunk in enumerate(bundle.chunks, 1):
        entry = f"[S{i}] {chunk.filename} ({chunk.locator_label}):\n{chunk.text.strip()}"
        end = offset + len(entry)
        if not body.startswith(entry, offset) or (end < len(body) and not body.startswith("\n\n", end)):
            break  # never recover text excluded by the main grounding budget
        entries.append(entry)
        offset = end + 2
    if len(entries) == len(bundle.chunks) and len(prefix) + offset - 2 <= limit:
        return rendered[:limit]  # only the conversation tail crosses the cap

    chunks = bundle.chunks[:len(entries)]
    ascii_terms, cjk_terms, chapters = _extract_query_terms(query)
    # Repeated course vocabulary should not give every page the same priority.
    specific = [term for term in cjk_terms if 0 < sum(term in c.text for c in chunks) * 2 < len(chunks)]
    if specific:
        cjk_terms = specific
    scores = [_score_chunk_relevance(c.text, c.locator_label, ascii_terms, cjk_terms, chapters) for c in chunks]
    focused = any(scores)
    queues: dict[str, list[tuple[float, list[int]]]] = {}
    i = 0
    while i < len(chunks):
        first = chunks[i]
        group = [i]
        page = re.fullmatch(r"第 ([1-9][0-9]{0,5}) 页", first.locator_label)
        question = re.search(r"第\s*(\d{1,3})\s*题", first.text[:100])
        # Only link consecutive pages with explicit continuation or answer cues.
        while page and len(group) < 3 and group[-1] + 1 < len(chunks):
            j = group[-1] + 1
            following = chunks[j]
            if (following.source_id != first.source_id
                    or following.locator_label != f"第 {int(page[1]) + len(group)} 页"):
                break
            lead = following.text[:80]
            answer = re.match(r"^[^\u4e00-\u9fff。！？\n]{0,12}第\s*(\d{1,3})\s*题\s*[:：]?\s*(?:答案|解析|解答)", lead)
            if answer and question and answer[1] == question[1]:
                group.append(j)
                break
            if len(group) != 1 or not re.match(r"^[^\u4e00-\u9fff。！？\n]{0,12}(?:续|接上页)[:：]", lead):
                break
            if re.search(r"第\s*\d{1,3}\s*题", lead):
                break
            group.append(j)
        score = max(scores[k] for k in group)
        if score or not focused:
            queues.setdefault(first.source_id, []).append((score, group))
        i += len(group)

    # One group per source per round. Keep original order and S numbers in the prompt.
    rounds = []
    for queue in queues.values():
        for rank, (score, group) in enumerate(sorted(queue, key=lambda item: -item[0])):
            rounds.append((rank, -score, group))
    remaining = limit - len(prefix) + 2
    selected = []
    rounds.sort()
    for _, _, group in rounds:
        cost = sum(len(entries[k]) + 2 for k in group)
        if cost <= remaining:
            selected.extend(group)
            remaining -= cost
    if not selected:
        # A multi-page group may itself exceed the entire planning window.
        for _, _, group in rounds:
            for k in sorted(group, key=lambda n: -scores[n]):
                if len(entries[k]) + 2 <= remaining:
                    return prefix + entries[k]
        return rendered[:limit - 1] + "…"
    return prefix + "\n\n".join(entries[k] for k in sorted(selected))


async def create_presentation(
    store: WorkspaceStore,
    notebook_id: str,
    req: PresentationCreateRequest,
    *,
    on_stage: Any = None,
    on_presentation_saved: Callable[[PresentationResponse], None] | None = None,
) -> PresentationResponse:
    is_outline_only = req.output_mode == "outline_only"
    min_n, max_n, range_label = _resolve_slide_range(req)
    is_long_deck_eligible = max_n > PPT_BATCH_THRESHOLD or (req.outline is not None and len(req.outline) > PPT_BATCH_THRESHOLD)
    if on_stage:
        on_stage(
            "collecting",
            "正在深度读取课程原件并准备纯内容 PPT 大纲…" if is_outline_only else "正在读取课程资料并装载 PPT 设计规范…",
            14,
            "",
        )

    with store.transaction(write=False) as conn:
        effective_source_ids = (
            [] if (req.allow_free_generation and req.source_ids is None) else req.source_ids
        )
        query_hint = " ".join(p for p in (req.title.strip(), req.extra_prompt.strip()) if p)
        target_err: WorkspaceError | None = None
        try:
            target: ForgeRuntimeTarget | None = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.selected_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
            )
        except WorkspaceError as exc:
            target = None
            target_err = exc
        base_chunks = 32 if (is_outline_only or is_long_deck_eligible) else 20
        base_chars = 15000 if (is_outline_only or is_long_deck_eligible) else 9500
        budget = resolve_target_grounding_budget(target, base_chunks, base_chars)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=effective_source_ids,
            conversation_ids=req.conversation_ids,
            requested_difficulty=req.difficulty,
            allow_empty_evidence=req.allow_free_generation,
            budget=budget,
            query_hint=query_hint or None,
            coverage_hint=req.extra_prompt.strip(),
        )
        if target_err is not None:
            raise target_err
        assert target is not None
        names = source_names(conn, notebook_id)
        conv_titles = _resolve_conversation_titles(conn, notebook_id, bundle.conversation_ids)
        weakness_prompt = ""
        if req.focus_weak_points:
            from ..learning_profile import build_forge_weakness_focus_prompt

            weakness_prompt = build_forge_weakness_focus_prompt(conn, notebook_id)

    purpose_meta = PPT_PURPOSE_META.get(req.purpose, PPT_PURPOSE_META["lecture"])
    density_meta = PPT_DENSITY_META.get(req.density, PPT_DENSITY_META["balanced"])
    audience = req.audience.strip() or purpose_meta["audience"]
    default_suffix = "PPT 深度大纲" if is_outline_only else purpose_meta["label"]
    title = req.title.strip() or f"{bundle.notebook_title} · {default_suffix}"

    grounding_rule = (
        "自由制作模式（最高优先级）：围绕用户指定主题与要求直接设计专业演示内容，严禁以资料不匹配拒答。"
        if req.allow_free_generation
        else "严格立足下方课程资料与会话记录，禁止虚构课程外数据或公式；每页必须填写 `source_refs` 标明融合的资料依据。"
    )
    outline_mode_boost = (
        "\n\n【纯内容深度 PPT 大纲专精模式（将交付外部专业 PPT Agent / AiPPT / Gamma 自主排版）】\n"
        "- 请专注「课程原件 + 大模型深度融合」的学术内容质量：每张卡片务必写足三段式内容（核心阐述 + 2–3 条关键子要点 + 考点/结论锚点），充分展开公式、对比表、例题与易错辨析；\n"
        "- 每页认真填写 `source_refs`（标出融合自哪份原件或章节）与自然连贯的讲师口播稿 `speaker_notes`；\n"
        "- **严格禁止输出视觉配色、主题风格、版式框定或美工装饰指令**：`visual_brief` 必须留空字符串 `\"\"`；如需数据对比或流程关系，直接用表格、指标或步骤列出纯数据与逻辑关系，视觉与排版全权交由外部工具决定。"
        if is_outline_only
        else ""
    )
    page_instruction = (
        f"请严格生成正好 {min_n} 页幻灯片。"
        if min_n == max_n
        else f"请根据本次课程资料的实际知识体量自主决定最恰当的页数，严格控制在 {min_n}–{max_n} 页之间（小专题约 8–15 页，整章多资料可充分展开至 18–{max_n} 页，宁精勿水、严禁凑空页）。"
    )
    skill_block = load_ppt_master_skill_prompt()
    use_strict_deck = llm_bridge.target_supports_strict_json_schema(target)
    svg_decouple_rule = (
        "纯内容大纲模式不生成 SVG 图示。"
        if is_outline_only
        else "重型 SVG 解耦：若某页为 `diagram_focus` 且 `visual_kind=\"svg\"`，严禁在整套 JSON 内手写完整 `<svg>` 源码；请将 `visual_code` 留空 `\"\"`，填写稳定 `visual_id`（如 `vis-s5`）与详细 `visual_brief`，由独立步骤绘制并挂回。"
    )
    sys_prompt = assemble_forge_prompt(
        goal="你是 ExamNotebook Forge 教学课件设计师，负责编写结构清晰、多版式轮换的 16:9 演示文稿。",
        grounding=grounding_rule,
        depth=f"演示场景：{purpose_meta['label']}（{purpose_meta['prompt']}）\n信息密度：{density_meta['label']}（{density_meta['prompt']}）\n篇幅规划：{page_instruction}{outline_mode_boost}",
        output_contract=(
            f"{svg_decouple_rule}\n"
            + ("严格按紧凑 JSON Schema 输出每页对应版式字段。" if use_strict_deck else _PPT_COMPACT_JSON_CONTRACT)
        ),
        done_criteria="页码从 1 连续递增、第 1 页为 cover、每页包含非空标题与对应版式主体内容；JSON 顶层 `title` 只写简洁主题名，严禁写入页数或张数后缀（如「（15页）」）。",
        extras=(skill_block, CONDENSED_TYPESETTING_RULES),
    )
    if weakness_prompt:
        sys_prompt = f"{sys_prompt}\n\n{weakness_prompt}"

    context_budget = budget.max_chars
    evidence_text = bundle.render_prompt_context(max_chars=context_budget)
    evidence_char_count = sum(len(getattr(c, "text", "") or "") for c in getattr(bundle, "chunks", []) or [])
    evidence_chunk_count = len(getattr(bundle, "chunks", []) or [])

    # Decide whether to run master-outline planning + multi-batch expansion (>20 slides)
    master_plan: list[PresentationOutlineItem] | None = list(req.outline) if req.outline else None
    should_plan_first = (
        master_plan is None
        and (
            min_n > PPT_BATCH_THRESHOLD
            or (max_n > PPT_BATCH_THRESHOLD and (evidence_chunk_count >= 20 or evidence_char_count >= 14000))
        )
    )
    planned_title = title
    if should_plan_first:
        if on_stage:
            on_stage(
                "planning",
                f"检测到长篇幅/大容量资料，正在由 {target.display_label} 规划全套章节目录…",
                24,
                target.display_label,
            )
        plan_page_rule = (
            f"请规划一套正好 {min_n} 页的完整目录"
            if min_n == max_n
            else f"请依据资料体量自主规划 {min_n}–{max_n} 页的完整目录（小专题控制在 10–16 页，整章大资料可展开至 22–{max_n} 页，绝不凑水页）"
        )
        plan_sys = (
            f"{skill_block}\n\n{grounding_rule}\n\n"
            f"【演示场景】{purpose_meta['label']}：{purpose_meta['prompt']}\n"
            f"【信息密度】{density_meta['label']}：{density_meta['prompt']}\n"
            f"{plan_page_rule}，严格按 JSON Schema 输出每页标题与核心内容目标。\n"
            "标题规则：顶层 `title` 只写简洁主题名，严禁包含页数后缀。"
        )
        plan_user = (
            f"课程名称：{bundle.notebook_title}\n"
            f"演示标题：{title}\n"
            f"篇幅控制：{range_label}｜演示场景：{purpose_meta['label']}（{audience}）｜信息密度：{density_meta['label']}\n"
            + (f"用户补充要求：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
            + "\n"
            + _planning_evidence(bundle, evidence_text, query_hint)
        )
        bp_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="short_structured",
            system_instructions=plan_sys,
            user_prompt=plan_user,
            estimated_content_tokens=2600,
            step_max_tokens=10240,
            timeout_seconds=180.0,
        )
        with llm_bridge.bind_forge_execution_plan(bp_plan):
            plan_res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=plan_sys,
                user_prompt=plan_user,
                json_schema=_OUTLINE_JSON_SCHEMA,
                schema_name="forge_ppt_batch_plan",
                timeout_seconds=bp_plan.timeout_seconds,
                generation_params=bp_plan.to_generation_params(),
            )
        plan_parsed = try_parse_json_object(plan_res.text) or {}
        master_plan = _parse_outline_items(_checked_pages(plan_res, plan_parsed.get("slides"), min_n, max_n))
        planned_title = (
            req.title.strip()
            or reconcile_generated_title_count(str(plan_parsed.get("title") or ""), unit="页")
            or title
        )

    theme_line = "" if is_outline_only else f"视觉基调：{PPT_THEME_META[req.theme]['label']}\n"
    batched_mode = bool(master_plan and len(master_plan) > PPT_BATCH_THRESHOLD)
    batch_count = 1
    llm_res: Any = None

    if batched_mode and master_plan:
        batches = _split_outline_batches(master_plan, PPT_MAX_BATCH_SIZE)
        batch_count = len(batches)
        full_outline_ctx = "\n".join(
            f"  {it.index}. {it.title} — {it.goal}"
            if is_outline_only
            else f"  {it.index}. [{it.layout} / 图示:{it.visual_kind}] {it.title} — {it.goal}"
            for it in master_plan
        )
        collected_raw_slides: list[dict[str, Any]] = []
        final_title = planned_title

        for b_idx, batch_items in enumerate(batches, 1):
            start_no = batch_items[0].index
            end_no = batch_items[-1].index
            pct = 32 + int(((b_idx - 1) / max(1, batch_count)) * 52)
            if on_stage:
                on_stage(
                    "generating",
                    f"正在分批生成第 {start_no}–{end_no} 页（共 {len(master_plan)} 页 · 批次 {b_idx}/{batch_count}）…",
                    pct,
                    target.display_label,
                )
            slice_ctx = "\n".join(
                f"  第 {it.index} 页：{it.title} — {it.goal}"
                if is_outline_only
                else f"  第 {it.index} 页 [{it.layout} / 图示:{it.visual_kind}]：{it.title} — {it.goal}"
                for it in batch_items
            )
            batch_sys = (
                f"{sys_prompt}\n\n"
                f"【当前分批接力任务（第 {b_idx}/{batch_count} 批）】\n"
                f"请**仅生成第 {start_no} 页至第 {end_no} 页**这 {len(batch_items)} 页幻灯片（index 沿用全局页码，不要重复生成其他批次的页面），"
                "严格保持与全局目录的叙事连贯性，每页内容充实扎实、绝不敷衍缩水。"
            )
            batch_user = (
                f"课程名称：{bundle.notebook_title}\n"
                f"演示标题：{final_title}\n"
                f"演示场景：{purpose_meta['label']}（{audience}）｜信息密度：{density_meta['label']}\n"
                + theme_line
                + (f"用户补充要求：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
                + f"\n【全套总目录（共 {len(master_plan)} 页，供连贯性参考）】\n{full_outline_ctx}\n\n"
                + f"【本批必须生成的 {len(batch_items)} 页（第 {start_no}–{end_no} 页）】\n{slice_ctx}\n\n"
                + evidence_text
            )
            batch_plan = llm_bridge.plan_forge_execution(
                target,
                task_profile="long_document",
                system_instructions=batch_sys,
                user_prompt=batch_user,
                estimated_content_tokens=max(4500, min(14000, len(batch_items) * 650)),
                timeout_seconds=600.0,
                compact_schema_contract=not use_strict_deck,
            )
            with llm_bridge.bind_forge_execution_plan(batch_plan):
                llm_res = await llm_bridge.call_forge_llm_with_runtime(
                    target,
                    system_instructions=batch_sys,
                    user_prompt=batch_user,
                    json_schema=_DECK_JSON_SCHEMA,
                    schema_name=f"forge_presentation_deck_batch_{b_idx}",
                    timeout_seconds=batch_plan.timeout_seconds,
                    generation_params=batch_plan.to_generation_params(),
                )
            parsed_batch = try_parse_json_object(llm_res.text) or {}
            if b_idx == 1 and not req.title.strip():
                cand_t = reconcile_generated_title_count(str(parsed_batch.get("title") or ""), unit="页")
                if cand_t:
                    final_title = cand_t
            collected_raw_slides.extend(_checked_pages(
                llm_res, parsed_batch.get("slides"), len(batch_items), len(batch_items), first=start_no,
            ))

        slides = _normalize_slides(collected_raw_slides, final_title)
    else:
        outline_block = ""
        if master_plan:
            ol_lines = [
                f"  {it.index}. {it.title} — {it.goal}"
                if is_outline_only
                else f"  {it.index}. [{it.layout} / 图示:{it.visual_kind}] {it.title} — {it.goal}"
                for it in master_plan
            ]
            outline_block = "【已确认幻灯片目录（请严格按页序展开）】\n" + "\n".join(ol_lines) + "\n\n"

        user_prompt = (
            f"课程名称：{bundle.notebook_title}\n"
            f"演示标题：{planned_title}\n"
            f"篇幅控制：{range_label}｜演示场景：{purpose_meta['label']}（{audience}）｜信息密度：{density_meta['label']}\n"
            + theme_line
            + (f"用户补充要求：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
            + "\n"
            + outline_block
            + evidence_text
        )

        if on_stage:
            stage_msg = (
                f"正在由 {target.display_label} 融合资料生成纯内容 PPT 大纲…"
                if is_outline_only
                else f"正在由 {target.display_label} 编排教学 PPT…"
            )
            on_stage("generating", stage_msg, 44, target.display_label)

        deck_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="long_document",
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            estimated_content_tokens=max(4500, min(14000, max_n * 600)),
            timeout_seconds=600.0,
            compact_schema_contract=not use_strict_deck,
        )
        with llm_bridge.bind_forge_execution_plan(deck_plan):
            llm_res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=user_prompt,
                json_schema=_DECK_JSON_SCHEMA,
                schema_name="forge_presentation_deck",
                timeout_seconds=deck_plan.timeout_seconds,
                generation_params=deck_plan.to_generation_params(),
            )
        parsed = try_parse_json_object(llm_res.text)
        lo, hi = (len(master_plan), len(master_plan)) if master_plan else (min_n, max_n)
        slides = _normalize_slides(_checked_pages(llm_res, (parsed or {}).get("slides"), lo, hi), planned_title)
        final_title = (
            req.title.strip()
            or reconcile_generated_title_count(str((parsed or {}).get("title") or ""), unit="页")
            or planned_title
        )

    if is_outline_only:
        slides = [s.model_copy(update={"visual_brief": ""}) for s in slides]

    if on_stage:
        on_stage(
            "saving",
            f"正在保存 {len(slides)} 页纯内容 PPT 大纲…" if is_outline_only else f"正在保存 {len(slides)} 页演示文稿…",
            90,
            f"{llm_res.provider_name} · {llm_res.model}",
        )

    pres_id = str(uuid.uuid4())
    now = utc_now()
    config_payload = {
        "output_mode": req.output_mode,
        "purpose": req.purpose,
        "density": req.density,
        "length_preset": req.length_preset,
        "slide_count_min": min_n,
        "slide_count_max": max_n,
        "theme": req.theme,
        "slide_count": len(slides),
        "audience": audience,
        "extra_prompt": req.extra_prompt,
        "allow_free_generation": req.allow_free_generation,
        "svg_visual_mode": "placeholder" if is_outline_only else req.svg_visual_mode,
        "provider_kind": req.provider_kind,
        "provider_id": req.provider_id,
        "model": llm_res.model,
        "reasoning_effort": req.reasoning_effort,
    }
    meta_payload = {
        "provider": llm_res.provider_name,
        "model": llm_res.model,
        "source_filenames": bundle.source_filenames,
        "conversation_titles": conv_titles,
        "batched": batched_mode,
        "batch_count": batch_count,
        "refine_history": [],
    }
    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        # All expansion batches receive the same evidence_text. The shorter
        # planning prompt only supplies the outline, never slide references.
        _check_slide_refs(slides, generated_citations(conn, bundle, evidence_text, names))
        conn.execute(
            """
            INSERT INTO forge_presentations (
                id, notebook_id, title, theme, difficulty, config_json, slides_json,
                slide_count, meta_json, source_ids_json, conversation_ids_json,
                revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                pres_id,
                notebook_id,
                final_title,
                req.theme,
                bundle.effective_difficulty,
                json.dumps(config_payload, ensure_ascii=False),
                json.dumps([s.model_dump() for s in slides], ensure_ascii=False),
                len(slides),
                json.dumps(meta_payload, ensure_ascii=False),
                json.dumps(bundle.source_ids, ensure_ascii=False),
                json.dumps(bundle.conversation_ids, ensure_ascii=False),
                now,
                now,
            ),
        )
        created = get_presentation(conn, notebook_id, pres_id)

    if on_presentation_saved is not None:
        on_presentation_saved(created)

    # Optional decoupled SVG generation: ONLY when full_deck + svg_visual_mode == "auto";
    # missing/failed optional SVGs NEVER fail the presentation, but deleting the presentation
    # or target slide mid-flight MUST abort instead of reporting completion!
    if not is_outline_only and req.svg_visual_mode == "auto":
        created = await complete_pending_presentation_visuals(
            store,
            notebook_id,
            pres_id,
            req,
            on_stage=on_stage,
            target_label=target.display_label,
            auto_snapshot=created,
        )

    return created


def _same_visual_target(latest: PresentationResponse, original: PresentationResponse, position: int) -> bool:
    # Renames/themes and optional SVG writes can change without incrementing revision.
    # Page numbers and visual IDs alone are reusable. Include the entire page and its visual intent.
    return (
        latest.id == original.id
        and latest.notebook_id == original.notebook_id
        and latest.revision == original.revision
        and latest.title == original.title
        and latest.theme == original.theme
        and 1 <= position <= min(len(latest.slides), len(original.slides))
        and latest.slides[position - 1] == original.slides[position - 1]
    )


async def complete_pending_presentation_visuals(
    store: WorkspaceStore,
    notebook_id: str,
    pres_id: str,
    req: PresentationCreateRequest | PresentationVisualGenerateRequest | None = None,
    *,
    on_stage: Any = None,
    target_label: str = "",
    auto_snapshot: PresentationResponse | None = None,
) -> PresentationResponse:
    """Complete only pending/failed decoupled SVG visuals on an already-saved presentation without rewriting slides."""
    with store.transaction(write=False) as conn:
        created = get_presentation(conn, notebook_id, pres_id)
        if not target_label:
            rt = resolve_forge_provider_runtime(
                conn,
                provider_kind=(getattr(req, "provider_kind", None) if req else None) or created.config.get("provider_kind"),
                provider_id=(getattr(req, "provider_id", None) if req else None) or created.config.get("provider_id"),
                recipient_revision=getattr(req, "selected_revision", None) if req else None,
                model=(getattr(req, "model", None) if req else None) or created.config.get("model"),
                reasoning_effort=(getattr(req, "reasoning_effort", None) if req else None) or created.config.get("reasoning_effort"),
            )
            target_label = rt.display_label

    # Every queued page belongs to this original plan, even after the first drawing returns.
    original = auto_snapshot or created
    ready_svg_count = sum(
        1
        for s in original.slides
        if s.visual_kind == "svg" and s.visual_code.strip() and s.visual_status == "ready"
    )
    remaining_cap = max(0, 4 - ready_svg_count)
    pending_svg_indices = [
        position
        for position, s in enumerate(original.slides, 1)
        if s.visual_kind == "svg"
        and not s.visual_code.strip()
        and s.visual_status in ("placeholder", "failed")
    ][:remaining_cap]

    vis_req = PresentationVisualGenerateRequest(
        provider_kind=getattr(req, "provider_kind", None) if req else None,
        provider_id=getattr(req, "provider_id", None) if req else None,
        recipient_revision=getattr(req, "recipient_revision", None) if req else None,
        model=getattr(req, "model", None) if req else None,
        reasoning_effort=getattr(req, "reasoning_effort", None) if req else None,
    )
    for v_idx, slide_no in enumerate(pending_svg_indices, 1):
        if on_stage:
            on_stage(
                "generating",
                f"正在独立绘制第 {slide_no} 页 SVG 矢量图示（{v_idx}/{len(pending_svg_indices)}）…",
                94,
                target_label,
            )
        try:
            created = await generate_presentation_slide_visual(
                store,
                notebook_id,
                pres_id,
                slide_no,
                vis_req,
                fail_soft=True,
                auto_snapshot=original,
            )
        except asyncio.CancelledError:
            raise
        except WorkspaceError as ws_exc:
            if ws_exc.code in _PPT_TARGET_DELETED_CODES:
                raise WorkspaceError(404, "forge_target_deleted", ws_exc.message or "目标演示文稿或幻灯片已被删除，配图任务已中止。") from ws_exc
            _LOGGER.warning("Optional PPT SVG for slide %s skipped: %s", slide_no, ws_exc)
        except Exception as svg_exc:
            _LOGGER.warning("Optional PPT SVG for slide %s skipped: %s", slide_no, svg_exc)

    # Re-verify presentation still exists before returning (never report success for deleted deck).
    with store.transaction(write=False) as conn:
        try:
            return get_presentation(conn, notebook_id, pres_id)
        except WorkspaceError as exc:
            if exc.code in _PPT_TARGET_DELETED_CODES:
                raise WorkspaceError(404, "forge_target_deleted", "目标演示文稿已被删除，任务已中止。") from exc
            raise


async def generate_presentation_slide_visual(
    store: WorkspaceStore,
    notebook_id: str,
    pres_id: str,
    slide_index: int,
    req: PresentationVisualGenerateRequest | None = None,
    *,
    fail_soft: bool = False,
    auto_snapshot: PresentationResponse | None = None,
) -> PresentationResponse:
    """Independently generate, sanitize, and attach a decoupled SVG diagram for one slide."""
    req = req or PresentationVisualGenerateRequest()
    with store.transaction(write=False) as conn:
        current = get_presentation(conn, notebook_id, pres_id)
        if auto_snapshot is not None and not _same_visual_target(current, auto_snapshot, slide_index):
            return current
        if req.base_revision is not None and current.revision != req.base_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "演示文稿已有更新，请刷新后重试。")
        if slide_index < 1 or slide_index > len(current.slides):
            raise WorkspaceError(404, "forge_slide_not_found", "未找到对应的幻灯片页面。")
        slide = current.slides[slide_index - 1]
        expected_visual_id = (slide.visual_id or "").strip()
        if req.visual_id is not None and slide.visual_id != req.visual_id:
            raise WorkspaceError(409, "forge_revision_conflict", "本页配图已有变化，请刷新后重试。")
        # Automatic drawings keep both revision and visual_id. A stale placeholder
        # (including a legacy client) must never be interpreted as a redraw.
        if req.intent == "fill":
            allowed = (
                slide.visual_kind == "svg"
                and not slide.visual_code.strip()
                and (
                    slide.visual_status in ("placeholder", "failed")
                    or (slide.visual_status == "none" and bool(slide.visual_id or slide.visual_brief))
                )
            )
        else:
            allowed = (
                slide.visual_kind == "svg"
                and bool(slide.visual_code.strip())
                and req.base_revision == current.revision
                and req.visual_id == slide.visual_id
                and req.base_updated_at == current.updated_at
            )
        if not allowed or (req.expected_status is not None and req.expected_status != slide.visual_status):
            raise WorkspaceError(409, "forge_revision_conflict", "本页配图状态已变化，请刷新后重新确认。")
        target = resolve_forge_provider_runtime(
            conn,
            provider_kind=req.provider_kind or current.config.get("provider_kind"),
            provider_id=req.provider_id or current.config.get("provider_id"),
            recipient_revision=req.selected_revision,
            model=req.model or current.config.get("model"),
            reasoning_effort=req.reasoning_effort or current.config.get("reasoning_effort"),
        )

    theme_meta = PPT_THEME_META.get(current.theme, PPT_THEME_META["academic_blue"])
    sys_prompt = assemble_forge_prompt(
        goal="你是教学演示文稿矢量图示设计师，请为单页 16:9 教学 PPT 绘制一张清晰、无遮挡、无文字截断的纯 SVG 原理图/架构图。",
        depth=f"配色协调当前主题「{theme_meta['label']}」（背景参考 {theme_meta['bg']}，主强调色 {theme_meta['accent']}）。",
        output_contract=(
            '直接输出单个合法 `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340">...</svg>` 代码；'
            "严禁 `<script>`、`<foreignObject>`、`<iframe>`、事件属性或外链资源；所有标签字体清晰居中、不重叠。"
        ),
        done_criteria="返回完整可渲染的 `<svg>...</svg>` 源码。",
    )
    user_prompt = (
        f"演示文稿：《{current.title}》 · 第 {slide_index} 页《{slide.title}》\n"
        f"副标题：{slide.subtitle}\n"
        f"图示说明（visual_brief）：{slide.visual_brief or slide.title}\n"
        + (f"页面要点：{'；'.join(slide.bullets[:5])}\n" if slide.bullets else "")
        + (f"补充要求：{req.extra_instruction.strip()}\n" if req.extra_instruction.strip() else "")
    )
    svg_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="code_artifact",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=4500,
        step_max_tokens=24576,
        timeout_seconds=360.0,
    )
    failure = None
    llm_res = None
    expected_sub_login: Any = None
    if target.kind == "codex_siwc":
        from ... import subscription as _sub

        try:
            expected_sub_login = _sub.current_request_login()
        except _sub.AuthorizationRequired as exc:
            raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc

    try:
        with llm_bridge.bind_forge_execution_plan(svg_plan):
            llm_res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=user_prompt,
                schema_name="forge_presentation_visual_svg",
                timeout_seconds=svg_plan.timeout_seconds,
                generation_params=svg_plan.to_generation_params(),
            )
        cleaned_svg = sanitize_svg_markup(llm_res.text)
        if not cleaned_svg:
            raise WorkspaceError(502, "forge_invalid_model_output", "模型未返回合法的 SVG 矢量图示，请重试。")
        visual = {"visual_code": cleaned_svg[:16_000], "visual_status": "ready", "visual_error": ""}
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if llm_bridge.is_fatal_auth_error(exc):
            raise
        if isinstance(exc, WorkspaceError) and exc.code in _PPT_TARGET_DELETED_CODES:
            raise
        if expected_sub_login is not None:
            llm_bridge.verify_subscription_commit_login(expected_sub_login)
        failure = exc
        err_msg = getattr(exc, "message", None) or str(exc) or "SVG 图示生成失败"
        visual = {"visual_status": "failed", "visual_error": str(err_msg)[:240]}

    # Check success and failure in the same write transaction as the update.
    with store.transaction(write=True) as conn:
        if llm_res is not None:
            llm_bridge.require_commit_login(llm_res)
        if expected_sub_login is not None:
            llm_bridge.verify_subscription_commit_login(expected_sub_login)
        latest = get_presentation(conn, notebook_id, pres_id)
        if slide_index < 1 or slide_index > len(latest.slides):
            raise WorkspaceError(404, "forge_slide_not_found", "目标幻灯片已被删除，无法写回配图。")
        updated_slides = list(latest.slides)
        cur_s = updated_slides[slide_index - 1]
        cur_vid = (cur_s.visual_id or "").strip()
        slide_deleted_or_shifted = (
            (len(latest.slides) < len(current.slides) or latest.revision == current.revision)
            and (
                (bool(expected_visual_id) and (cur_vid != expected_visual_id or cur_s.visual_kind != "svg"))
                or (not expected_visual_id and cur_s.visual_kind != "svg")
            )
        )
        if slide_deleted_or_shifted:
            raise WorkspaceError(404, "forge_slide_not_found", "目标幻灯片已变更或被删除，无法写回配图。")
        if not _same_visual_target(latest, current, slide_index):
            if fail_soft:
                return latest
            raise WorkspaceError(409, "forge_revision_conflict", "本页在配图期间已有变化，请刷新后重试。")
        updated_slides[slide_index - 1] = cur_s.model_copy(
            update={
                "visual_kind": "svg",
                "visual_id": cur_s.visual_id or f"vis-s{slide_index}",
                **visual,
            }
        )
        next_rev = latest.revision if fail_soft or failure is not None else latest.revision + 1
        conn.execute(
            """
            UPDATE forge_presentations
            SET slides_json = ?, revision = ?, updated_at = ?
            WHERE id = ? AND notebook_id = ?
            """,
            (
                json.dumps([s.model_dump() for s in updated_slides], ensure_ascii=False),
                next_rev,
                utc_now(),
                pres_id,
                notebook_id,
            ),
        )
        saved = get_presentation(conn, notebook_id, pres_id)
    if failure is not None and not fail_soft:
        raise failure
    return saved


async def refine_presentation(
    store: WorkspaceStore,
    notebook_id: str,
    pres_id: str,
    req: PresentationRefineRequest,
    *,
    on_stage: Any = None,
) -> PresentationResponse:
    if on_stage:
        on_stage("collecting", "正在读取原内容、课程资料与修订要求…", 18, "")
    with store.transaction(write=False) as conn:
        current = get_presentation(conn, notebook_id, pres_id)
        if req.base_revision is not None and current.revision != req.base_revision:
            raise WorkspaceError(409, "forge_revision_conflict", "演示文稿已有更新，请刷新后重试。")
        target_idx = req.target_slide_index
        custom_md = str(current.meta.get("custom_markdown") or "").strip()
        if target_idx is not None and (target_idx > len(current.slides) or custom_md):
            raise WorkspaceError(422, "forge_invalid_slide_target", "无法定位要修改的页面，请核对页码或先将手改大纲转为课件。")
        target = resolve_forge_provider_runtime(
            conn,
            provider_kind=req.provider_kind or current.config.get("provider_kind"),
            provider_id=req.provider_id or current.config.get("provider_id"),
            recipient_revision=req.selected_revision,
            model=req.model or current.config.get("model"),
            reasoning_effort=req.reasoning_effort or current.config.get("reasoning_effort"),
        )
        ref_budget = resolve_target_grounding_budget(target, 12, 5000)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=current.source_ids,
            conversation_ids=current.conversation_ids,
            allow_empty_evidence=current.config.get("allow_free_generation") is True,
            budget=ref_budget,
            query_hint=req.instruction.strip() or current.title,
            coverage_hint=req.instruction.strip(),
        )
        names = source_names(conn, notebook_id)
        evidence_excerpt = bundle.render_prompt_context(max_chars=ref_budget.max_chars)

    skill_block = load_ppt_master_skill_prompt()
    use_strict_ref = llm_bridge.target_supports_strict_json_schema(target)
    if target_idx is not None:
        target_slide = current.slides[target_idx - 1]
        outline_ctx = "\n".join(f"  {s.index}. [{s.layout}] {s.title}" for s in current.slides)
        sys_prompt = assemble_forge_prompt(
            goal=f"根据用户指令仅修订第 {target_idx} 页幻灯片。",
            output_contract=(
                '输出单个 JSON 对象 `{"slide":{...}}`，仅填写该页版式所需字段；若需 `svg` 图示请保持 `visual_code` 为空并填写 `visual_id` 与 `visual_brief`。'
                + ("" if use_strict_ref else f"\n{_PPT_COMPACT_JSON_CONTRACT}")
            ),
            done_criteria=f"返回 `index == {target_idx}` 的完整单页结构。",
            extras=(skill_block,),
        )
        user_prompt = (
            f"【单页修订指令（仅改第 {target_idx} 页）】\n{req.instruction.strip()}\n\n"
            f"【整套 PPT 大纲参考（共 {len(current.slides)} 页）】\n{outline_ctx}\n\n"
            f"【当前第 {target_idx} 页原文】\n{json.dumps(target_slide.model_dump(), ensure_ascii=False)}"
            + (f"\n\n【相关课程原件摘录】\n{evidence_excerpt}" if evidence_excerpt else "")
        )
        if on_stage:
            on_stage("generating", f"正在由 {target.display_label} 局部修订第 {target_idx} 页…", 52, target.display_label)
        single_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="medium_content",
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            estimated_content_tokens=2400,
            step_max_tokens=12288,
            timeout_seconds=300.0,
            compact_schema_contract=not use_strict_ref,
        )
        with llm_bridge.bind_forge_execution_plan(single_plan):
            llm_res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=user_prompt,
                json_schema=_SINGLE_SLIDE_JSON_SCHEMA,
                schema_name="forge_presentation_refine",
                timeout_seconds=single_plan.timeout_seconds,
                generation_params=single_plan.to_generation_params(),
            )
        parsed = try_parse_json_object(llm_res.text) or {}
        candidates = [parsed["slide"]] if "slide" in parsed else parsed.get("slides")
        if isinstance(candidates, list):
            candidates = [s for s in candidates if isinstance(s, dict) and s.get("index") == target_idx]
        raw_one = _checked_pages(llm_res, candidates, 1, 1, first=target_idx)[0]
        updated_slide = _normalize_one_slide(raw_one, target_idx)
        slides = list(current.slides)
        slides[target_idx - 1] = updated_slide
    else:
        sys_prompt = (
            f"{skill_block}\n\n"
            "请根据用户的修订指令精准更新下面现有幻灯片/大纲（保留未要求改动页面的结构与内容，结合课程原件补足必要依据），严格按 JSON Schema 输出更新后的完整幻灯片数组。"
            + (
                "\n当前为「纯内容深度大纲」模式：请专注学术内容、资料溯源与讲师口播稿，禁止输出视觉配色或美工排版指令（`visual_brief` 保持空字符串 `\"\"`）。"
                if current.output_mode == "outline_only"
                else ""
            )
            + ("" if use_strict_ref else f"\n\n{_PPT_COMPACT_JSON_CONTRACT}")
        )
        base_doc = (
            f"【用户最近手动修改过的 Markdown 大纲（以此为最新权威底稿）】\n{custom_md}"
            if custom_md
            else f"【当前 PPT（第 {current.revision} 版，共 {len(current.slides)} 页）】\n"
            f"{json.dumps({'title': current.title, 'slides': [s.model_dump() for s in current.slides]}, ensure_ascii=False)}"
        )
        user_prompt = (
            f"【用户修订指令】\n{req.instruction.strip()}\n\n"
            f"{base_doc}"
            + (f"\n\n【相关课程原件摘录】\n{evidence_excerpt}" if evidence_excerpt else "")
        )

        if on_stage:
            on_stage("generating", f"正在由 {target.display_label} 修订演示大纲与内容…", 52, target.display_label)

        full_ref_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="long_document",
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            estimated_content_tokens=max(4500, min(14000, max(len(current.slides), 6) * 650)),
            timeout_seconds=600.0,
            compact_schema_contract=not use_strict_ref,
        )
        with llm_bridge.bind_forge_execution_plan(full_ref_plan):
            llm_res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=user_prompt,
                json_schema=_DECK_JSON_SCHEMA,
                schema_name="forge_presentation_refine",
                timeout_seconds=full_ref_plan.timeout_seconds,
                generation_params=full_ref_plan.to_generation_params(),
            )
        parsed = try_parse_json_object(llm_res.text)
        pages = _checked_pages(llm_res, (parsed or {}).get("slides"), min(4, len(current.slides)) or 1, 40)
        slides = _normalize_slides(pages, current.title)

    if current.output_mode == "outline_only":
        slides = [s.model_copy(update={"visual_brief": ""}) for s in slides]

    next_theme = req.theme or current.theme
    next_rev = current.revision + 1
    now = utc_now()
    meta = dict(current.meta)
    meta.pop("custom_markdown", None)
    history = list(meta.get("refine_history") or [])
    history.append({"revision": next_rev, "instruction": req.instruction.strip()[:200], "at": now})
    meta["refine_history"] = history[-12:]
    meta["model"] = llm_res.model

    if on_stage:
        on_stage("saving", "正在保存修订版内容…", 92, f"{llm_res.provider_name} · {llm_res.model}")

    with store.transaction(write=True) as conn:
        llm_bridge.require_commit_login(llm_res)
        _check_presentation_snapshot(conn, current)
        rewritten = [slides[target_idx - 1]] if target_idx is not None else slides
        _check_slide_refs(rewritten, generated_citations(conn, bundle, evidence_excerpt, names))
        conn.execute(
            """
            UPDATE forge_presentations
            SET theme = ?, slides_json = ?, slide_count = ?, meta_json = ?,
                revision = ?, updated_at = ?
            WHERE id = ? AND notebook_id = ?
            """,
            (
                next_theme,
                json.dumps([s.model_dump() for s in slides], ensure_ascii=False),
                len(slides),
                json.dumps(meta, ensure_ascii=False),
                next_rev,
                now,
                pres_id,
                notebook_id,
            ),
        )
        return get_presentation(conn, notebook_id, pres_id)
