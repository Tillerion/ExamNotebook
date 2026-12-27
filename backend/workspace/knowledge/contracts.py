"""Shared wire and internal data types for course knowledge and answer turns."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    field_validator,
    model_serializer,
    model_validator,
)

from ..forge.models import TutorQuestionSelection
from ..preferences import GenerationParams
from ..web_citations import WebCitation
from .followup import normalize_followup
from .learning import (
    LearningAidKind,
    LearningAidMode,
    LearningAidRequest,
    LearningBlock,
)
from .rich_reply import (
    MAX_V3_BLOCKS,
    AnswerBlockV3,
    AnswerDraftV3,
    AnswerUsage,
)

INDEX_VERSION = 1
TOP_K = 5
RESPONSES_TOP_K = 20
V4_MAX_EVIDENCE_ITEMS = 36
MAX_CHUNK_CHARS = 800
MAX_EVIDENCE_CHARS = 4_000
RESPONSES_MAX_EVIDENCE_CHARS = 22_000
DIRECT_READ_MAX_CHARS = 45_000
MAX_SELECTED_SOURCES = 50
MAX_CANDIDATE_CHUNKS = 20_000
MAX_QUESTION_CHARS = 2_000
MAX_EXAM_QUESTION_IMAGES = 8
MAX_CHAT_IMAGE_ATTACHMENTS = 9
MAX_CHAT_DOC_ATTACHMENTS = 3
MAX_CHAT_ATTACHMENTS_PER_TURN = 12
MAX_CONTEXT_TURNS = 16
MAX_CONTEXT_QUESTION_CHARS = 800
MAX_CONTEXT_ASSISTANT_CHARS = 2_000
MAX_CONTEXT_TOTAL_CHARS = 32_000

INDEXABLE_KINDS = frozenset({"pdf", "markdown", "text", "image", "spreadsheet"})
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DOC_MIME = "application/msword"
ODT_MIME = "application/vnd.oasis.opendocument.text"
RTF_MIME = "application/rtf"
EPUB_MIME = "application/epub+zip"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
PPSX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.slideshow"
PPT_MIME = "application/vnd.ms-powerpoint"
ODP_MIME = "application/vnd.oasis.opendocument.presentation"
INDEXABLE_DOCUMENT_EXTENSIONS = frozenset({".docx", ".doc", ".odt", ".rtf", ".epub"})
INDEXABLE_PRESENTATION_EXTENSIONS = frozenset({".pptx", ".ppt", ".pps", ".ppsx", ".odp"})
INDEXABLE_OFFICE_EXTENSIONS = INDEXABLE_DOCUMENT_EXTENSIONS | INDEXABLE_PRESENTATION_EXTENSIONS
INDEXABLE_DOCUMENT_MIMES = frozenset({DOCX_MIME, DOC_MIME, ODT_MIME, RTF_MIME, EPUB_MIME})
INDEXABLE_PRESENTATION_MIMES = frozenset({PPTX_MIME, PPSX_MIME, PPT_MIME, ODP_MIME})
INDEXABLE_OFFICE_MIMES = INDEXABLE_DOCUMENT_MIMES | INDEXABLE_PRESENTATION_MIMES

ASSET_ID_RE = re.compile(r"^[a-z0-9_-]{4,64}$")

TurnMode = Literal["sources_only", "mixed", "free"]
ProviderName = Literal["offline", "responses", "hub"]
ResponseFormat = Literal["v2", "v3", "v4"]
TurnIntent = Literal["auto", "diagnose", "scaffold", "cram"]
RegenerateStyle = Literal["retry", "shorter", "detailed", "simpler", "rigorous"]
MessageVersionStyle = Literal["original", "retry", "shorter", "detailed", "simpler", "rigorous"]
RetrievalMode = Literal["direct_read", "hybrid", "lexical", "pageindex"]
RetrievalStrategy = Literal["auto", "hybrid", "pageindex"]
IndexStatus = Literal["not_indexed", "indexing", "ready", "no_text", "unsupported", "failed"]
AnswerOrigin = Literal["course", "general", "demo", "insufficient"]
EvidenceAssetMime = Literal["image/png", "image/jpeg", "image/webp"]

REGENERATE_STYLE_INSTRUCTIONS: dict[RegenerateStyle, str] = {
    "retry": (
        "REGENERATE STYLE — DIRECT RETRY: Re-answer the user's original question freshly "
        "from scratch with clean structure and full factual accuracy."
    ),
    "shorter": (
        "REGENERATE STYLE — SHORTER & CONCISE: Condense the answer sharply. Lead immediately "
        "with the core conclusion and essential steps/formulas; cut filler, repetition, and "
        "secondary tangents while keeping accuracy and required citations."
    ),
    "detailed": (
        "REGENERATE STYLE — MORE DETAILED: Expand into a thorough, step-by-step explanation "
        "with complete derivations, explicit boundary/applicability conditions, common pitfalls, "
        "and a concrete worked example."
    ),
    "simpler": (
        "REGENERATE STYLE — SIMPLER & INTUITIVE: Rewrite in plain, everyday language using "
        "vivid real-life analogies and clear mental models before formal jargon, without "
        "sacrificing correctness."
    ),
    "rigorous": (
        "REGENERATE STYLE — MORE RIGOROUS & ACADEMIC: Present the answer using formal textbook "
        "terminology, exact definitions/theorems, precise mathematical/academic notation, and "
        "standard exam-grade logical structure."
    ),
}


def is_live_provider(provider: str) -> bool:
    """Return True when ``provider`` is an online LLM channel (Codex SIWC or Provider Hub)."""
    return provider in ("responses", "hub")


def is_indexable_source(
    kind: str,
    *,
    filename: str | None = None,
    mime: str | None = None,
    extension: str | None = None,
) -> bool:
    """Return whether a source with ``kind`` and filename/mime/extension is indexable.

    All approved course source kinds (PDF, Markdown, text/HTML, images, spreadsheets,
    EPUB, and Office documents/presentations including .doc/.ppt/.pps/.ppsx/.odt/.odp/.rtf)
    are indexable via built-in extractors, MinerU Cloud API, or local Office preview conversion.
    """
    if kind in INDEXABLE_KINDS:
        return True
    ext = ""
    if extension:
        ext = extension.lower()
    elif filename:
        ext = Path(filename).suffix.lower()

    if kind == "document":
        if ext:
            return ext in INDEXABLE_DOCUMENT_EXTENSIONS
        return mime in INDEXABLE_DOCUMENT_MIMES
    if kind == "presentation":
        if ext:
            return ext in INDEXABLE_PRESENTATION_EXTENSIONS
        return mime in INDEXABLE_PRESENTATION_MIMES
    return False


def indexable_source_sql(alias: str = "s") -> str:
    """Return a SQL predicate matching indexable rows in the ``sources`` table."""
    prefix = f"{alias}." if alias else ""
    doc_clauses = " OR ".join(
        f"lower({prefix}filename) LIKE '%{ext}'" for ext in sorted(INDEXABLE_DOCUMENT_EXTENSIONS)
    )
    pres_clauses = " OR ".join(
        f"lower({prefix}filename) LIKE '%{ext}'" for ext in sorted(INDEXABLE_PRESENTATION_EXTENSIONS)
    )
    return (
        f"({prefix}kind IN ('pdf', 'markdown', 'text', 'image', 'spreadsheet') "
        f"OR ({prefix}kind = 'document' AND ({doc_clauses})) "
        f"OR ({prefix}kind = 'presentation' AND ({pres_clauses})))"
    )


def _validate_optional_label(value: str | None) -> str | None:
    if value is None:
        return None
    if "\x00" in value:
        raise ValueError("定位标签不能包含空字符。")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("定位标签不能为空白字符串。")
    return cleaned


def _validate_optional_asset_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not ASSET_ID_RE.fullmatch(value):
        raise ValueError("引用资源标识格式无效。")
    return value


class PdfLocator(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["pdf"] = "pdf"
    page: int = Field(ge=1)


class TextLocator(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["text"] = "text"
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)

    @model_validator(mode="after")
    def check_line_range(self):
        if self.line_end < self.line_start:
            raise ValueError("引用结束行不能早于起始行。")
        return self


class SlideLocator(BaseModel):
    """Structured locator for PPTX slides, native tables/charts, and slide-owned images."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["slide"] = "slide"
    slide: int = Field(ge=1)
    object_kind: Literal["text", "table", "chart", "image"] = "text"
    object_label: str | None = Field(default=None, min_length=1, max_length=160)
    asset_id: str | None = Field(default=None, min_length=4, max_length=64)

    @field_validator("object_label")
    @classmethod
    def check_label(cls, value: str | None) -> str | None:
        return _validate_optional_label(value)

    @field_validator("asset_id")
    @classmethod
    def check_asset_id(cls, value: str | None) -> str | None:
        return _validate_optional_asset_id(value)

    @model_validator(mode="after")
    def check_asset_binding(self):
        if self.asset_id is not None and self.object_kind != "image":
            raise ValueError("仅幻灯片图片定位可绑定内嵌图像资源。")
        return self


class DocxLocator(BaseModel):
    """Structured locator for DOCX blocks and embedded images without guessing Word pages."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["docx"] = "docx"
    block_index: int = Field(ge=1)
    object_kind: Literal["paragraph", "table", "image", "chart"] = "paragraph"
    object_label: str | None = Field(default=None, min_length=1, max_length=160)
    asset_id: str | None = Field(default=None, min_length=4, max_length=64)

    @field_validator("object_label")
    @classmethod
    def check_label(cls, value: str | None) -> str | None:
        return _validate_optional_label(value)

    @field_validator("asset_id")
    @classmethod
    def check_asset_id(cls, value: str | None) -> str | None:
        return _validate_optional_asset_id(value)

    @model_validator(mode="after")
    def check_asset_binding(self):
        if self.asset_id is not None and self.object_kind != "image":
            raise ValueError("仅 Word 图片定位可绑定内嵌图像资源。")
        return self


class ImageLocator(BaseModel):
    """Structured locator for standalone image sources."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["image"] = "image"
    label: str | None = Field(default=None, min_length=1, max_length=160)
    parser_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("label")
    @classmethod
    def check_label(cls, value: str | None) -> str | None:
        return _validate_optional_label(value)


class SpreadsheetLocator(BaseModel):
    """Structured locator for spreadsheet worksheet row/column ranges."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["spreadsheet"] = "spreadsheet"
    sheet: str = Field(min_length=1, max_length=160)
    sheet_index: int = Field(default=0, ge=0)
    row_start: int = Field(ge=1)
    row_end: int = Field(ge=1)
    col_start: int = Field(default=1, ge=1)
    col_end: int = Field(default=1, ge=1)

    @field_validator("sheet")
    @classmethod
    def check_sheet(cls, value: str) -> str:
        cleaned = _validate_optional_label(value)
        if not cleaned:
            raise ValueError("工作表名称不能为空。")
        return cleaned

    @model_validator(mode="after")
    def check_ranges(self):
        if self.row_end < self.row_start:
            raise ValueError("表格结束行不能早于起始行。")
        if self.col_end < self.col_start:
            raise ValueError("表格结束列不能早于起始列。")
        return self


class ParsedLocator(BaseModel):
    """Page within parser output, with no verified original-file location."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    kind: Literal["parsed"] = "parsed"
    parser_id: Literal["mineru", "builtin"] = "mineru"
    page: int | None = Field(default=None, ge=1)


Locator = Annotated[
    PdfLocator | TextLocator | SlideLocator | DocxLocator | ImageLocator | SpreadsheetLocator | ParsedLocator,
    Field(discriminator="kind"),
]


@dataclass(frozen=True, slots=True)
class ExtractedSegment:
    locator: Locator
    raw_text: str
    text: str


@dataclass(frozen=True, slots=True)
class ExtractedAsset:
    """Verified embedded raster image asset bound to an OOXML source version."""

    asset_id: str
    part_path: str
    mime: EvidenceAssetMime
    sha256: str
    width: int
    height: int
    location_json: str


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """Combined extracted text segments and verified embedded visual assets."""

    segments: list[ExtractedSegment]
    assets: list[ExtractedAsset] = field(default_factory=list)
    segmented_pdf_pages: int | None = None


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    ordinal: int
    locator: Locator
    text: str


@dataclass(frozen=True, slots=True)
class StoredChunk:
    id: str
    notebook_id: str
    source_id: str
    source_version: int
    index_version: int
    ordinal: int
    locator: Locator
    text: str
    filename: str


@dataclass(frozen=True, slots=True)
class RankedChunk:
    chunk: StoredChunk
    score: float


@dataclass(frozen=True, slots=True)
class ProviderEvidence:
    citation_id: str
    text: str


@dataclass(frozen=True, slots=True)
class ProviderVisualAttachment:
    """Verified bounded raster image data URL attached to a single visual-review turn."""

    citation_id: str
    asset_id: str
    mime: EvidenceAssetMime
    data_url: str
    byte_size: int
    width: int
    height: int
    sha256: str
    label: str | None = None
    purpose: Literal["course", "exam_question", "chat_attachment"] = "course"


@dataclass(frozen=True, slots=True)
class ConversationContextTurn:
    """Bounded prior committed turn proven to belong to the exact same scope."""

    question: str
    assistant_text: str
    is_compaction: bool = False


class AttachmentModelRecipient(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_name: str
    model: str
    revision: str


class TurnRecipients(BaseModel):
    """What the composer displayed, including the absence of a backup or helper."""

    model_config = ConfigDict(extra="forbid")
    primary: StrictStr
    vision: AttachmentModelRecipient | None
    backup: AttachmentModelRecipient | None


class KnowledgeProviderCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_provider: Literal["offline"] = "offline"
    responses_available: bool
    visual_review_available: bool = False
    responses_visual_review_available: bool = False
    hub_available: bool = False
    hub_vision_available: bool = False
    attachment_vision_helper: AttachmentModelRecipient | None = None
    attachment_chat_backup: AttachmentModelRecipient | None = None


class ModelCatalogItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    display_name: str
    reasoning_efforts: list[str] = Field(default_factory=list)
    default_reasoning_effort: str | None = None
    supports_vision: bool = False
    supports_structured_outputs: bool = True
    context_window: int | None = None
    provider_id: str | None = None
    provider_name: str | None = None


class ModelCatalogResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool
    status: Literal["ready", "disabled", "unauthorized", "error"]
    message: str | None = None
    models: list[ModelCatalogItem] = Field(default_factory=list)
    default_model: str | None = None
    fetched_at: str | None = None


class TurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    recipients: TurnRecipients | None = None
    question: StrictStr
    exam_selection: TutorQuestionSelection | None = None
    mode: TurnMode
    selected_source_ids: list[UUID] = Field(max_length=MAX_SELECTED_SOURCES)
    provider: ProviderName = "offline"
    provider_id: StrictStr | None = Field(default=None, max_length=80)
    learning_aids: LearningAidRequest | None = None
    web_search: StrictBool = False
    web_search_target: StrictStr | None = Field(default=None, max_length=320)
    visual_review: StrictBool = False
    model: StrictStr | None = Field(default=None, max_length=120)
    reasoning_effort: StrictStr | None = Field(default=None, max_length=32)
    response_format: ResponseFormat | None = None
    turn_intent: TurnIntent | None = None
    visual_style: Literal["text_first", "auto", "proactive"] | None = None
    active_skill_ids: list[str] = Field(default_factory=list, max_length=6)
    retrieval_strategy: RetrievalStrategy | None = None
    pin_source_ids: list[UUID] = Field(default_factory=list, max_length=10)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=MAX_CHAT_ATTACHMENTS_PER_TURN)
    generation_params: GenerationParams | None = None

    @field_validator("question")
    @classmethod
    def check_question(cls, value: str) -> str:
        question = value.strip()
        if not 1 <= len(question) <= MAX_QUESTION_CHARS or "\x00" in question:
            raise ValueError(f"问题必须包含 1–{MAX_QUESTION_CHARS} 个字符，且不能包含空字符。")
        return question

    @field_validator("selected_source_ids", "pin_source_ids", "attachment_ids")
    @classmethod
    def check_unique_sources(cls, values: list[UUID]) -> list[UUID]:
        if len(values) != len(set(values)):
            raise ValueError("所选资料或附件列表不能重复。")
        return values

    @field_validator("model")
    @classmethod
    def check_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("模型名称包含非法空字符。")
        cleaned = value.strip()
        return cleaned or None

    @field_validator("reasoning_effort")
    @classmethod
    def check_reasoning_effort(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("推理档位包含非法空字符。")
        cleaned = value.strip().lower()
        return cleaned or None

    @field_validator("turn_intent", mode="before")
    @classmethod
    def check_turn_intent(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("本轮意图格式无效。")
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        alias_map = {
            "general": "auto",
            "auto": "auto",
            "diagnose": "diagnose",
            "diagnose_error": "diagnose",
            "scaffold": "scaffold",
            "guided_step": "scaffold",
            "cram": "cram",
            "exam_sprint": "cram",
        }
        mapped = alias_map.get(cleaned)
        if mapped is None:
            raise ValueError(f"不支持的本轮意图：{value!r}。")
        return mapped


class RegenerateTurnInput(BaseModel):
    """Payload for in-place regeneration of an existing assistant message with a style preset."""

    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    recipients: TurnRecipients | None = None
    style: RegenerateStyle = "retry"
    mode: TurnMode | None = None
    selected_source_ids: list[UUID] | None = Field(default=None, max_length=MAX_SELECTED_SOURCES)
    provider: ProviderName | None = None
    provider_id: StrictStr | None = Field(default=None, max_length=80)
    model: StrictStr | None = Field(default=None, max_length=120)
    reasoning_effort: StrictStr | None = Field(default=None, max_length=32)
    response_format: ResponseFormat | None = None
    visual_review: StrictBool | None = None
    retrieval_strategy: RetrievalStrategy | None = None
    turn_intent: TurnIntent | None = None
    visual_style: Literal["text_first", "auto", "proactive"] | None = None
    active_skill_ids: list[str] | None = Field(default=None, max_length=6)
    learning_aids: LearningAidRequest | None = None
    generation_params: GenerationParams | None = None
    web_search: StrictBool = False
    web_search_target: StrictStr | None = Field(default=None, max_length=320)

    @field_validator("selected_source_ids")
    @classmethod
    def check_unique_regen_sources(cls, values: list[UUID] | None) -> list[UUID] | None:
        if values is not None and len(values) != len(set(values)):
            raise ValueError("所选资料列表不能重复。")
        return values

    @field_validator("model")
    @classmethod
    def check_regen_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("模型名称包含非法空字符。")
        cleaned = value.strip()
        return cleaned or None

    @field_validator("reasoning_effort")
    @classmethod
    def check_regen_effort(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("推理档位包含非法空字符。")
        cleaned = value.strip().lower()
        return cleaned or None

    @field_validator("turn_intent", mode="before")
    @classmethod
    def check_regen_turn_intent(cls, value: object) -> str | None:
        return TurnInput.check_turn_intent(value)


class AnswerPart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    origin: AnswerOrigin
    markdown: str = Field(min_length=1, max_length=2_000)
    citation_ids: list[str] = Field(max_length=RESPONSES_TOP_K)


class AnswerDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    parts: list[AnswerPart] = Field(min_length=1, max_length=6)
    learning_blocks: list[LearningBlock] | None = None
    suggested_followup: str | None = Field(default=None, max_length=140)

    @field_validator("suggested_followup", mode="before")
    @classmethod
    def check_suggested_followup(cls, value: object) -> str | None:
        return normalize_followup(value)


class CitationSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    citation_id: str
    source_id: str
    source_version: int = Field(ge=1)
    index_version: int = Field(ge=1)
    filename: str
    locator: Locator
    excerpt: str = Field(min_length=1, max_length=MAX_CHUNK_CHARS)
    origin: Literal["course"] = "course"


class AnswerContentV2(AnswerDraft):
    schema_version: Literal[2] = 2
    mode: TurnMode
    provider: ProviderName
    web_citations: list[WebCitation] = Field(default_factory=list, max_length=8)
    web_search: StrictBool = False
    context_scope_hash: str | None = Field(default=None, exclude=True)
    shared_context_hash: str | None = Field(default=None, exclude=True)
    citations: list[CitationSnapshot] = Field(max_length=RESPONSES_TOP_K)
    model: str | None = None
    reasoning_effort: str | None = None
    usage: AnswerUsage | None = None
    retrieval_mode: RetrievalMode | None = None

    @model_serializer(mode="wrap")
    def _serialize_without_empty_learning_blocks(self, handler):
        data = handler(self)
        if not self.web_search and not self.web_citations:
            data.pop("web_search", None)
            data.pop("web_citations", None)
        if not data.get("learning_blocks"):
            data.pop("learning_blocks", None)
        if data.get("model") is None:
            data.pop("model", None)
        if data.get("reasoning_effort") is None:
            data.pop("reasoning_effort", None)
        if data.get("usage") is None:
            data.pop("usage", None)
        if data.get("retrieval_mode") is None:
            data.pop("retrieval_mode", None)
        if not data.get("suggested_followup"):
            data.pop("suggested_followup", None)
        return data


class AnswerContentV3(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[3] = 3
    mode: TurnMode
    provider: ProviderName
    web_citations: list[WebCitation] = Field(default_factory=list, max_length=8)
    web_search: StrictBool = False
    context_scope_hash: str | None = Field(default=None, exclude=True)
    shared_context_hash: str | None = Field(default=None, exclude=True)
    model: str | None = None
    reasoning_effort: str | None = None
    usage: AnswerUsage | None = None
    retrieval_mode: RetrievalMode | None = None
    blocks: list[AnswerBlockV3] = Field(min_length=1, max_length=MAX_V3_BLOCKS)
    citations: list[CitationSnapshot] = Field(max_length=RESPONSES_TOP_K)
    suggested_followup: str | None = Field(default=None, max_length=140)

    @model_serializer(mode="wrap")
    def _serialize_compact(self, handler):
        data = handler(self)
        if not self.web_search and not self.web_citations:
            data.pop("web_search", None)
            data.pop("web_citations", None)
        if data.get("model") is None:
            data.pop("model", None)
        if data.get("reasoning_effort") is None:
            data.pop("reasoning_effort", None)
        if data.get("usage") is None:
            data.pop("usage", None)
        if data.get("retrieval_mode") is None:
            data.pop("retrieval_mode", None)
        if not data.get("suggested_followup"):
            data.pop("suggested_followup", None)
        return data


class AnswerPartV4(BaseModel):
    """Normalized segment of an Answer v4 mixed Markdown / json-render / Sandbox reply."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=80)
    kind: Literal["markdown", "spec", "widget"]
    content: str | None = None
    raw: str | None = None
    spec: dict[str, Any] | None = None
    meta: dict[str, Any] | None = None
    style: str | None = None
    html: str | None = None
    script: str | None = None


class AnswerTimingBreakdown(BaseModel):
    """Sub-stage timing telemetry measured in milliseconds for an answer turn."""

    model_config = ConfigDict(extra="ignore")

    prepare_ms: int | None = None
    history_ms: int | None = None
    retrieval_ms: int | None = None
    upstream_ttfb_ms: int | None = None
    upstream_first_text_ms: int | None = None
    backend_first_delta_ms: int | None = None
    sse_first_delta_ms: int | None = None
    upstream_to_sse_overhead_ms: int | None = None
    browser_first_token_ms: int | None = None
    persist_ms: int | None = None
    total_ms: int | None = None


class AnswerDraftV4(BaseModel):
    """Unvalidated provider draft returned by Live Answer v4 natural streaming."""

    model_config = ConfigDict(extra="ignore")

    raw_text: str = Field(min_length=1, max_length=120_000)
    turn_intent: TurnIntent | None = None
    pedagogy_meta: dict[str, Any] | None = None
    suggested_followup: str | None = Field(default=None, max_length=140)
    is_insufficient: bool = False
    truncated: bool = False
    finish_reason: str | None = None

    @field_validator("suggested_followup", mode="before")
    @classmethod
    def check_suggested_followup(cls, value: object) -> str | None:
        return normalize_followup(value)


class AnswerContentV4(BaseModel):
    """Validated Answer v4 persisted message content."""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal[4] = 4
    web_citations: list[WebCitation] = Field(default_factory=list, max_length=8)
    web_search: StrictBool = False
    context_scope_hash: str | None = Field(default=None, exclude=True)
    shared_context_hash: str | None = Field(default=None, exclude=True)
    mode: TurnMode
    provider: ProviderName
    raw_text: str = Field(min_length=1, max_length=120_000)
    parts: list[AnswerPartV4] = Field(default_factory=list)
    citations: list[CitationSnapshot] = Field(default_factory=list, max_length=V4_MAX_EVIDENCE_ITEMS)
    model: str | None = None
    reasoning_effort: str | None = None
    usage: AnswerUsage | None = None
    retrieval_mode: RetrievalMode | None = None
    retrieval_trace: dict[str, Any] | None = None
    timing: AnswerTimingBreakdown | None = None
    turn_intent: TurnIntent | None = None
    pedagogy_meta: dict[str, Any] | None = None
    suggested_followup: str | None = Field(default=None, max_length=140)
    failover_notice: str | None = Field(default=None, max_length=240)
    vision_relay_notice: str | None = Field(default=None, max_length=240)
    truncated: bool = False
    finish_reason: str | None = Field(default=None, max_length=64)

    @model_serializer(mode="wrap")
    def _serialize_compact(self, handler):
        data = handler(self)
        if not self.web_search and not self.web_citations:
            data.pop("web_search", None)
            data.pop("web_citations", None)
        for key in (
            "model",
            "reasoning_effort",
            "usage",
            "retrieval_mode",
            "retrieval_trace",
            "timing",
            "turn_intent",
            "pedagogy_meta",
            "suggested_followup",
            "failover_notice",
            "vision_relay_notice",
            "finish_reason",
        ):
            if data.get(key) is None or data.get(key) == "":
                data.pop(key, None)
        if not data.get("truncated"):
            data.pop("truncated", None)
        return data


AnswerContent = AnswerContentV2 | AnswerContentV3 | AnswerContentV4
