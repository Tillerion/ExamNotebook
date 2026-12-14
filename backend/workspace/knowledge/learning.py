"""Bounded optional learning-assistance blocks, strict validation, and Responses schema."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator, model_validator

from ...messages import Parameters
from ..common import WorkspaceError

LearningAidKind = Literal[
    "diagram",
    "chart",
    "supply_demand",
    "quiz",
    "interactive",
    "flashcards",
    "scaffold_card",
]
LearningAidMode = Literal["disabled", "manual", "auto"]
LearningDataOrigin = Literal["course", "example"]
QuizOptionId = Literal["A", "B", "C", "D"]
TurnModeLike = Literal["sources_only", "mixed", "free"]

LEARNING_AID_KINDS: tuple[LearningAidKind, ...] = (
    "diagram",
    "chart",
    "supply_demand",
    "quiz",
    "interactive",
    "flashcards",
    "scaffold_card",
)
QUIZ_OPTION_IDS: tuple[QuizOptionId, ...] = ("A", "B", "C", "D")

MAX_LEARNING_BLOCKS = len(LEARNING_AID_KINDS)
MAX_TITLE_CHARS = 80
MAX_AXIS_LABEL_CHARS = 40
MAX_UNIT_CHARS = 20
MAX_CAPTION_CHARS = 200
MIN_CHART_CATEGORIES = 2
MAX_CHART_CATEGORIES = 12
MAX_CATEGORY_LABEL_CHARS = 24
MIN_CHART_SERIES = 1
MAX_CHART_SERIES = 3
MAX_SERIES_NAME_CHARS = 32
MAX_CHART_ABS_VALUE = 1_000_000_000.0
MIN_QUIZ_OPTIONS = 2
MAX_QUIZ_OPTIONS = 4
MAX_QUIZ_PROMPT_CHARS = 300
MAX_QUIZ_OPTION_CHARS = 160
MAX_QUIZ_EXPLANATION_CHARS = 400
MAX_BLOCK_CITATIONS = 20

_UNSAFE_HTML_OR_SVG_RE = re.compile(
    r"<\s*/?\s*(?:svg|script|iframe|object|embed|style|link|meta|form|input|textarea|select|button|img|a|html|head|body|div|span|foreignobject|math)\b",
    re.IGNORECASE,
)
_UNSAFE_URI_OR_LINK_RE = re.compile(
    r"(?:\b(?:javascript|vbscript)\s*:|data\s*:\s*(?:text/html|image/svg)|https?://|\[[^\]]+\]\s*\()",
    re.IGNORECASE,
)


def _validate_plain_text(
    value: str,
    *,
    field_label: str,
    min_len: int,
    max_len: int,
    allow_newlines: bool = False,
) -> str:
    if "\x00" in value:
        raise ValueError(f"{field_label}不能包含空字符。")
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    for ch in normalized:
        code = ord(ch)
        if code < 32:
            if allow_newlines and ch == "\n":
                continue
            raise ValueError(f"{field_label}包含非法控制字符。")
    cleaned = normalized.strip()
    if len(cleaned) < min_len or len(cleaned) > max_len:
        if min_len == 0:
            raise ValueError(f"{field_label}长度不能超过 {max_len} 个字符。")
        raise ValueError(f"{field_label}长度必须在 {min_len}–{max_len} 个字符之间。")
    if "```" in cleaned:
        raise ValueError(f"{field_label}不允许包含代码块围栏。")
    if _UNSAFE_HTML_OR_SVG_RE.search(cleaned):
        raise ValueError(f"{field_label}不允许包含原始 HTML 或 SVG 标签。")
    if _UNSAFE_URI_OR_LINK_RE.search(cleaned):
        raise ValueError(f"{field_label}不允许包含外部链接或可执行协议。")
    return cleaned


def _validate_citation_id_list(values: list[str]) -> list[str]:
    if len(values) > MAX_BLOCK_CITATIONS:
        raise ValueError(f"单块引用数量不能超过 {MAX_BLOCK_CITATIONS} 条。")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        cid = raw.strip()
        if not cid or "\x00" in cid:
            raise ValueError("引用编号必须是非空字符串。")
        if cid in seen:
            raise ValueError("同一学习辅助块内不能重复引用相同编号。")
        seen.add(cid)
        cleaned.append(cid)
    return cleaned


class LearningAidRequest(BaseModel):
    """Per-turn learning-aid intent: explicit one-shot manual triggers and auto-allowed kinds."""

    model_config = ConfigDict(extra="forbid", strict=True)

    requested: list[LearningAidKind] = Field(default_factory=list, max_length=7)
    auto: list[LearningAidKind] = Field(default_factory=list, max_length=7)

    @field_validator("requested", "auto")
    @classmethod
    def check_unique_kinds(cls, values: list[LearningAidKind]) -> list[LearningAidKind]:
        if len(values) != len(set(values)):
            raise ValueError("学习辅助请求列表不能包含重复类型。")
        return values

    @model_validator(mode="after")
    def check_disjoint(self) -> LearningAidRequest:
        overlap = set(self.requested) & set(self.auto)
        if overlap:
            raise ValueError("同一学习辅助类型不能同时出现在手动触发和自动允许列表中。")
        return self

    def is_empty(self) -> bool:
        return not self.requested and not self.auto

    def allowed_kinds(self) -> frozenset[LearningAidKind]:
        return frozenset(self.requested) | frozenset(self.auto)

    def canonical(self) -> LearningAidRequest:
        order = {kind: idx for idx, kind in enumerate(LEARNING_AID_KINDS)}
        return LearningAidRequest(
            requested=sorted(self.requested, key=lambda k: order[k]),
            auto=sorted(self.auto, key=lambda k: order[k]),
        )


def normalize_learning_aid_request(
    request: LearningAidRequest | None,
) -> LearningAidRequest | None:
    """Return canonical non-empty request, or ``None`` when no auxiliary aid is enabled."""
    if request is None or request.is_empty():
        return None
    return request.canonical()


class ChartSeries(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    name: StrictStr
    values: list[int | float] = Field(
        min_length=MIN_CHART_CATEGORIES, max_length=MAX_CHART_CATEGORIES
    )

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="图表系列名称", min_len=1, max_len=MAX_SERIES_NAME_CHARS
        )

    @field_validator("values")
    @classmethod
    def check_values(cls, values: list[int | float]) -> list[int | float]:
        for item in values:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError("图表数值必须是有限数字。")
            num = float(item)
            if not math.isfinite(num) or abs(num) > MAX_CHART_ABS_VALUE:
                raise ValueError("图表数值必须有限且在安全范围内。")
        return values


class ChartLearningBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    kind: Literal["chart"] = "chart"
    chart_type: Literal["line", "bar"]
    title: StrictStr
    data_origin: LearningDataOrigin
    citation_ids: list[StrictStr] = Field(max_length=MAX_BLOCK_CITATIONS)
    x_label: StrictStr = ""
    y_label: StrictStr = ""
    y_unit: StrictStr = ""
    categories: list[StrictStr] = Field(
        min_length=MIN_CHART_CATEGORIES, max_length=MAX_CHART_CATEGORIES
    )
    series: list[ChartSeries] = Field(
        min_length=MIN_CHART_SERIES, max_length=MAX_CHART_SERIES
    )
    caption: StrictStr = ""

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="图表标题", min_len=1, max_len=MAX_TITLE_CHARS
        )

    @field_validator("x_label")
    @classmethod
    def check_x_label(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="横轴名称", min_len=0, max_len=MAX_AXIS_LABEL_CHARS
        )

    @field_validator("y_label")
    @classmethod
    def check_y_label(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="纵轴名称", min_len=0, max_len=MAX_AXIS_LABEL_CHARS
        )

    @field_validator("y_unit")
    @classmethod
    def check_y_unit(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="纵轴单位", min_len=0, max_len=MAX_UNIT_CHARS
        )

    @field_validator("caption")
    @classmethod
    def check_caption(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="图表说明", min_len=0, max_len=MAX_CAPTION_CHARS
        )

    @field_validator("categories")
    @classmethod
    def check_categories(cls, values: list[str]) -> list[str]:
        return [
            _validate_plain_text(
                item,
                field_label="图表分类标签",
                min_len=1,
                max_len=MAX_CATEGORY_LABEL_CHARS,
            )
            for item in values
        ]

    @field_validator("citation_ids")
    @classmethod
    def check_citations(cls, values: list[str]) -> list[str]:
        return _validate_citation_id_list(values)

    @model_validator(mode="after")
    def check_series_alignment(self) -> ChartLearningBlock:
        expected_len = len(self.categories)
        seen_names: set[str] = set()
        for item in self.series:
            if item.name in seen_names:
                raise ValueError("图表系列名称不能重复。")
            seen_names.add(item.name)
            if len(item.values) != expected_len:
                raise ValueError("每个图表系列的数值个数必须与分类标签数量一致。")
        return self


class SupplyDemandLearningBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    kind: Literal["supply_demand"] = "supply_demand"
    title: StrictStr
    data_origin: LearningDataOrigin
    citation_ids: list[StrictStr] = Field(max_length=MAX_BLOCK_CITATIONS)
    params: Parameters
    caption: StrictStr = ""

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="供需演示标题", min_len=1, max_len=MAX_TITLE_CHARS
        )

    @field_validator("caption")
    @classmethod
    def check_caption(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="供需演示说明", min_len=0, max_len=MAX_CAPTION_CHARS
        )

    @field_validator("citation_ids")
    @classmethod
    def check_citations(cls, values: list[str]) -> list[str]:
        return _validate_citation_id_list(values)


class QuizOption(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: QuizOptionId
    text: StrictStr

    @field_validator("text")
    @classmethod
    def check_text(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="选项内容", min_len=1, max_len=MAX_QUIZ_OPTION_CHARS
        )


class QuizLearningBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["quiz"] = "quiz"
    title: StrictStr
    prompt: StrictStr
    options: list[QuizOption] = Field(
        min_length=MIN_QUIZ_OPTIONS, max_length=MAX_QUIZ_OPTIONS
    )
    correct_option_id: QuizOptionId
    explanation: StrictStr
    citation_ids: list[StrictStr] = Field(max_length=MAX_BLOCK_CITATIONS)

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return _validate_plain_text(
            value, field_label="小测标题", min_len=1, max_len=MAX_TITLE_CHARS
        )

    @field_validator("prompt")
    @classmethod
    def check_prompt(cls, value: str) -> str:
        return _validate_plain_text(
            value,
            field_label="小测题干",
            min_len=1,
            max_len=MAX_QUIZ_PROMPT_CHARS,
            allow_newlines=True,
        )

    @field_validator("explanation")
    @classmethod
    def check_explanation(cls, value: str) -> str:
        return _validate_plain_text(
            value,
            field_label="小测解析",
            min_len=1,
            max_len=MAX_QUIZ_EXPLANATION_CHARS,
            allow_newlines=True,
        )

    @field_validator("citation_ids")
    @classmethod
    def check_citations(cls, values: list[str]) -> list[str]:
        return _validate_citation_id_list(values)

    @model_validator(mode="after")
    def check_options_and_answer(self) -> QuizLearningBlock:
        option_ids = [opt.id for opt in self.options]
        expected_ids = list(QUIZ_OPTION_IDS[: len(self.options)])
        if option_ids != expected_ids:
            raise ValueError("小测选项编号必须从 A 起按顺序唯一排列。")
        if self.correct_option_id not in option_ids:
            raise ValueError("小测正确答案必须是已提供的选项编号之一。")
        return self


LearningBlock = Annotated[
    ChartLearningBlock | SupplyDemandLearningBlock | QuizLearningBlock,
    Field(discriminator="kind"),
]


def validate_learning_blocks(
    blocks: Sequence[LearningBlock] | None,
    *,
    mode: TurnModeLike,
    allowed_citation_ids: AbstractSet[str],
    allowed_kinds: AbstractSet[LearningAidKind],
    allow_empty_when_disallowed: bool = False,
    error_status: int = 502,
    error_code: str = "invalid_provider_answer",
) -> tuple[list[LearningBlock] | None, set[str]]:
    """Enforce bounds, allowed-kind gating, mode semantics, and citation validity."""
    if blocks is None:
        return None, set()

    if not allowed_kinds:
        if len(blocks) > 0 or not allow_empty_when_disallowed:
            raise WorkspaceError(
                error_status,
                error_code,
                "当前回合未启用任何学习辅助组件，不允许返回附加组件。",
            )
        return None, set()

    if len(blocks) > MAX_LEARNING_BLOCKS:
        raise WorkspaceError(
            error_status,
            error_code,
            f"单条回答最多只能包含 {MAX_LEARNING_BLOCKS} 个学习辅助组件。",
        )

    seen_kinds: set[LearningAidKind] = set()
    used_citation_ids: set[str] = set()
    validated: list[LearningBlock] = []

    for block in blocks:
        kind = block.kind
        if kind not in allowed_kinds:
            raise WorkspaceError(
                error_status,
                error_code,
                f"当前回合未允许返回学习辅助组件类型：{kind}。",
            )
        if kind in seen_kinds:
            raise WorkspaceError(
                error_status,
                error_code,
                f"单条回答不能包含重复的学习辅助组件类型：{kind}。",
            )
        seen_kinds.add(kind)

        cids = list(block.citation_ids)
        if len(cids) != len(set(cids)):
            raise WorkspaceError(
                error_status,
                error_code,
                "学习辅助块内不能重复引用相同证据编号。",
            )
        for cid in cids:
            if cid not in allowed_citation_ids:
                raise WorkspaceError(
                    error_status,
                    error_code,
                    f"学习辅助块引用了不在本轮候选范围内的编号：{cid!r}。",
                )

        if isinstance(block, (ChartLearningBlock, SupplyDemandLearningBlock)):
            if block.data_origin == "course":
                if mode == "free":
                    raise WorkspaceError(
                        error_status,
                        error_code,
                        "自由问答模式不允许输出课程数据类型的图表或模拟组件。",
                    )
                if not cids:
                    raise WorkspaceError(
                        error_status,
                        error_code,
                        "来自课程资料的图表或模拟参数必须至少携带一条有效引用。",
                    )
            else:
                if mode == "sources_only":
                    raise WorkspaceError(
                        error_status,
                        error_code,
                        "仅限资料模式不允许输出示例数据或示例参数。",
                    )
                if cids:
                    raise WorkspaceError(
                        error_status,
                        error_code,
                        "示例数据或示例参数不能附带课程资料引用编号。",
                    )
        else:
            # QuizLearningBlock
            if mode == "sources_only" and not cids:
                raise WorkspaceError(
                    error_status,
                    error_code,
                    "仅限资料模式下的随堂小测必须至少携带一条当前有效课程引用。",
                )
            if mode == "free" and cids:
                raise WorkspaceError(
                    error_status,
                    error_code,
                    "自由问答模式下的随堂小测不能携带课程资料引用。",
                )

        used_citation_ids.update(cids)
        validated.append(block)

    return (validated if validated else None), used_citation_ids


def _citation_id_array_schema(
    mode: TurnModeLike, allowed_citation_ids: Sequence[str]
) -> dict[str, Any]:
    item_schema: dict[str, Any] = {"type": "string"}
    if allowed_citation_ids and mode != "free":
        item_schema["enum"] = list(allowed_citation_ids)
    return {"type": "array", "items": item_schema}


def _allowed_data_origins_for_mode(
    mode: TurnModeLike, allowed_citation_ids: Sequence[str]
) -> list[str]:
    if mode == "sources_only":
        return ["course"]
    if mode == "mixed":
        return ["course", "example"] if allowed_citation_ids else ["example"]
    return ["example"]


def _chart_wire_schema(
    mode: TurnModeLike, allowed_citation_ids: Sequence[str]
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "kind",
            "chart_type",
            "title",
            "data_origin",
            "citation_ids",
            "x_label",
            "y_label",
            "y_unit",
            "categories",
            "series",
            "caption",
        ],
        "properties": {
            "kind": {"type": "string", "enum": ["chart"]},
            "chart_type": {"type": "string", "enum": ["line", "bar"]},
            "title": {"type": "string"},
            "data_origin": {
                "type": "string",
                "enum": _allowed_data_origins_for_mode(mode, allowed_citation_ids),
            },
            "citation_ids": _citation_id_array_schema(mode, allowed_citation_ids),
            "x_label": {"type": "string"},
            "y_label": {"type": "string"},
            "y_unit": {"type": "string"},
            "categories": {"type": "array", "items": {"type": "string"}},
            "series": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "values"],
                    "properties": {
                        "name": {"type": "string"},
                        "values": {"type": "array", "items": {"type": "number"}},
                    },
                },
            },
            "caption": {"type": "string"},
        },
    }


def _supply_demand_wire_schema(
    mode: TurnModeLike, allowed_citation_ids: Sequence[str]
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "kind",
            "title",
            "data_origin",
            "citation_ids",
            "params",
            "caption",
        ],
        "properties": {
            "kind": {"type": "string", "enum": ["supply_demand"]},
            "title": {"type": "string"},
            "data_origin": {
                "type": "string",
                "enum": _allowed_data_origins_for_mode(mode, allowed_citation_ids),
            },
            "citation_ids": _citation_id_array_schema(mode, allowed_citation_ids),
            "params": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "demand_intercept",
                    "demand_slope",
                    "supply_intercept",
                    "supply_slope",
                ],
                "properties": {
                    "demand_intercept": {"type": "integer"},
                    "demand_slope": {"type": "number"},
                    "supply_intercept": {"type": "integer"},
                    "supply_slope": {"type": "number"},
                },
            },
            "caption": {"type": "string"},
        },
    }


def _quiz_wire_schema(
    mode: TurnModeLike, allowed_citation_ids: Sequence[str]
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "kind",
            "title",
            "prompt",
            "options",
            "correct_option_id",
            "explanation",
            "citation_ids",
        ],
        "properties": {
            "kind": {"type": "string", "enum": ["quiz"]},
            "title": {"type": "string"},
            "prompt": {"type": "string"},
            "options": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "text"],
                    "properties": {
                        "id": {"type": "string", "enum": list(QUIZ_OPTION_IDS)},
                        "text": {"type": "string"},
                    },
                },
            },
            "correct_option_id": {"type": "string", "enum": list(QUIZ_OPTION_IDS)},
            "explanation": {"type": "string"},
            "citation_ids": _citation_id_array_schema(mode, allowed_citation_ids),
        },
    }


def build_learning_blocks_wire_schema(
    mode: TurnModeLike,
    allowed_citation_ids: Sequence[str],
    learning_aids: LearningAidRequest | None,
) -> dict[str, Any] | None:
    """Build strict OpenAI Responses schema for only the explicitly allowed learning blocks."""
    normalized = normalize_learning_aid_request(learning_aids)
    if normalized is None:
        return None
    allowed = normalized.allowed_kinds()
    item_schemas: list[dict[str, Any]] = []
    for kind in LEARNING_AID_KINDS:
        if kind not in allowed:
            continue
        if kind == "chart":
            item_schemas.append(_chart_wire_schema(mode, allowed_citation_ids))
        elif kind == "supply_demand":
            item_schemas.append(_supply_demand_wire_schema(mode, allowed_citation_ids))
        elif kind == "quiz":
            item_schemas.append(_quiz_wire_schema(mode, allowed_citation_ids))
    if not item_schemas:
        return None
    if len(item_schemas) == 1:
        return {"type": "array", "items": item_schemas[0]}
    return {"type": "array", "items": {"anyOf": item_schemas}}


def build_learning_aids_instructions(
    mode: TurnModeLike,
    *,
    has_evidence: bool,
    learning_aids: LearningAidRequest | None,
) -> list[str]:
    """Return strict instructions for allowed learning blocks, or empty list when none enabled."""
    normalized = normalize_learning_aid_request(learning_aids)
    if normalized is None:
        return []

    allowed = normalized.allowed_kinds()
    lines = [
        "Optional learning_blocks rules:",
        f"You may include AT MOST ONE block per allowed kind in learning_blocks (allowed kinds for this turn: {', '.join(k for k in LEARNING_AID_KINDS if k in allowed)}). Return learning_blocks=[] if no block fits the current mode and evidence rules.",
        "Never include raw SVG, HTML, scripts, code fences, or URLs/links inside any learning_blocks field; return plain structured text and finite numbers only.",
    ]
    if normalized.requested:
        lines.append(
            f"User explicitly requested these manual learning block(s) for this turn: {', '.join(normalized.requested)}. Include each requested block if valid under the current mode and evidence rules."
        )
    if normalized.auto:
        lines.append(
            f"User enabled automatic mode for: {', '.join(normalized.auto)}. Include these only when they clearly help understanding and satisfy the current mode and evidence rules."
        )

    if "chart" in allowed:
        lines.append(
            "For 'chart': chart_type is 'line' or 'bar'; categories has 2-12 short labels; series has 1-3 named series whose finite numeric values match categories length; use y_unit='' if no unit."
        )
    if "supply_demand" in allowed:
        lines.append(
            "For 'supply_demand': params must satisfy integer demand_intercept and supply_intercept in 0..160 and finite demand_slope and supply_slope in 0.5..8 (Qd=a-bP, Qs=c+dP)."
        )
    if "quiz" in allowed:
        lines.append(
            "For 'quiz': single-choice question with 2-4 options sequentially labeled A..D, valid correct_option_id, and concise explanation."
        )

    data_kinds = [k for k in ("chart", "supply_demand") if k in allowed]
    data_label = "/".join(data_kinds)
    has_quiz = "quiz" in allowed

    if mode == "sources_only":
        parts_rules: list[str] = []
        if data_label:
            parts_rules.append(
                f"{data_label} MUST use data_origin='course' with >=1 current citation_id (never 'example')"
            )
        if has_quiz:
            parts_rules.append("quiz MUST include >=1 current citation_id")
        parts_rules.append("an 'insufficient' answer MUST return learning_blocks=[]")
        lines.append("In sources_only mode: " + "; ".join(parts_rules) + ".")
    elif mode == "mixed":
        parts_rules = []
        if has_evidence:
            if data_label:
                parts_rules.append(
                    f"course-derived {data_label} MUST use data_origin='course' with >=1 current citation_id; illustrative {data_label} MUST use data_origin='example' with citation_ids=[]"
                )
            if has_quiz:
                parts_rules.append(
                    "quiz may cite current citation_ids if sourced or [] if general"
                )
            lines.append("In mixed mode: " + "; ".join(parts_rules) + ".")
        else:
            if data_label:
                parts_rules.append(
                    f"{data_label} MUST use data_origin='example' with citation_ids=[]"
                )
            if has_quiz:
                parts_rules.append("quiz MUST use citation_ids=[]")
            lines.append(
                "In mixed mode with no course evidence: " + "; ".join(parts_rules) + "."
            )
    else:
        parts_rules = []
        if data_label:
            parts_rules.append(
                f"{data_label} MUST use data_origin='example' with citation_ids=[]"
            )
        if has_quiz:
            parts_rules.append("quiz MUST use citation_ids=[]")
        lines.append("In free mode: " + "; ".join(parts_rules) + ".")

    return lines
