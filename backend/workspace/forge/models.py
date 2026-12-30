"""Pydantic schemas for Forge V2-2 modules."""

from __future__ import annotations

from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field, StrictBool, UUID4, field_validator, model_validator

from ..preferences import ForgeDifficulty, QuizQuestionCounts

ExamStyle = Literal["training", "standard"]
ExamAnswerMode = Literal["blank_plus_key", "teacher_annotated"]
ExamSmartWhitespace = Literal["off", "standard", "roomy"]
ExamStructureMode = Literal["mimic_past_exam", "custom"]
ExamQuestionType = Literal[
    "single_choice",
    "multiple_choice",
    "fill_blank",
    "calculation",
    "short_answer",
    "custom",
]
GenerationMode = Literal["llm", "grounded_offline"]
ForgeProviderKind = Literal["hub", "codex_siwc"]
QualityMode = Literal["fast", "standard", "deep"]


class ExamQuestionSelection(BaseModel):
    asset_id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=1)
    question_ids: list[str] = Field(min_length=1, max_length=20)
    mode: Literal["auto", "student", "teacher"] = "student"
    smart_whitespace: ExamSmartWhitespace | None = None
    include_answers: bool = False
    screenshots: bool = False


class StudyQuestionSelection(BaseModel):
    kind: Literal["quiz", "mistake"]
    item_id: str = Field(min_length=1, max_length=100)
    question_index: int | None = Field(default=None, ge=0)
    include_answers: bool = False
    screenshots: bool = False

    @model_validator(mode="after")
    def check_index(self):
        if (self.kind == "quiz") != (self.question_index is not None):
            raise ValueError("Quiz selection requires a question index")
        return self


TutorQuestionSelection = ExamQuestionSelection | StudyQuestionSelection


_SCOPE_KEYS = {
    "source_ids", "conversation_ids", "allow_free_generation", "required_source_ids",
    # The chat API and the UI use different names for the same selection.
    "selected_source_ids", "pin_source_ids", "sourceIds", "conversationIds", "allowFreeGeneration", "selectedSourceIds",
}


def misplaced_scope(data: Any, allowed: set[str]) -> str | None:
    """Inspect only request envelopes, never arbitrary content such as a blueprint."""
    pending = [("", data)]
    while pending:
        prefix, obj = pending.pop()
        if not isinstance(obj, dict):
            continue
        for key, value in obj.items():
            if key in _SCOPE_KEYS and prefix + key not in allowed:
                return prefix + key
            if key in ("payload", "shared_config"):
                pending.append((prefix + key + ".", value))
    return None


class _ForgeScopeRequest(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def check_scope_location(cls, data: Any) -> Any:
        allowed = _SCOPE_KEYS.intersection(cls.model_fields)
        if wrong := misplaced_scope(data, allowed):
            hint = f"生成参数仅支持直接指定 {', '.join(sorted(allowed))}。" if allowed else "此操作不支持更改资料范围。"
            raise ValueError(f"选源字段 {wrong} 无效。{hint}")
        return data


class ForgeModelSelectionMixin(_ForgeScopeRequest):
    provider_kind: ForgeProviderKind | None = None
    provider_id: str | None = None
    recipient_revision: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None

    @property
    def selected_revision(self) -> str | None:
        return (self.recipient_revision or "") if self.provider_id else None


class ForgeVerificationMixin(BaseModel):
    quality_mode: QualityMode = "fast"
    blueprint: dict[str, Any] | None = None
    critic_provider_kind: ForgeProviderKind | None = None
    critic_provider_id: str | None = None
    critic_recipient_revision: str | None = None
    critic_model: str | None = None
    critic_reasoning_effort: str | None = None

    @property
    def selected_critic_revision(self) -> str | None:
        return (self.critic_recipient_revision or "") if self.critic_provider_id else None


class QuizOutlineSelector(BaseModel, extra="forbid"):
    provider_id: str = Field(min_length=1, max_length=120)
    recipient_revision: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=120)
    query: str = Field(min_length=1, max_length=800)


class QuizOutlineConfirm(BaseModel, extra="forbid"):
    preview_id: str = Field(min_length=32, max_length=96)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: StrictBool


MEDIA_TOOLS = frozenset({"interactive_html", "audio_overview", "presentation"})
SELECTION_TOOLS = MEDIA_TOOLS | frozenset({"quiz", "exam_paper", "report", "mindmap", "flashcards"})


class GroundedCreateRequest(ForgeModelSelectionMixin):
    # Bound by the endpoint, never by a client-supplied discriminator.
    tool_kind: ClassVar[str]

    @property
    def implicit_source_scope(self) -> bool:
        # HTML historically uses [] as its default and distinguishes omitted selectors.
        omitted = self.source_ids is None or (
            self.tool_kind == "interactive_html" and not ({"source_ids", "conversation_ids"} & self.model_fields_set)
        )
        return omitted and not self.allow_free_generation and not self.conversation_ids

    outline_selector: QuizOutlineSelector | None = None
    outline_confirmation: str | None = Field(default=None, min_length=32, max_length=96, repr=False)
    budget_tier: Literal["standard", "extended"] = "standard"
    grounding_strategy: Literal["budget_only", "local_scope", "llm_outline"] = "local_scope"
    required_source_ids: list[str] = Field(default_factory=list, max_length=200)


class ExamSectionSpec(BaseModel):
    type: ExamQuestionType
    label: str = Field(default="", max_length=60)
    count: int = Field(default=5, ge=1, le=50)
    points_each: float = Field(default=4.0, gt=0, le=100)


class ExamPaperCreateRequest(GroundedCreateRequest, ForgeVerificationMixin):
    tool_kind = "exam_paper"
    title: str = Field(default="", max_length=120)
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    difficulty: ForgeDifficulty | None = None
    creativity_level: int = Field(default=2, ge=1, le=5)
    paper_count: int = Field(default=1, ge=1, le=10)
    exam_style: ExamStyle = "training"
    answer_mode: ExamAnswerMode = "blank_plus_key"
    smart_whitespace: ExamSmartWhitespace = "standard"
    structure_mode: ExamStructureMode = "mimic_past_exam"
    sections: list[ExamSectionSpec] = Field(default_factory=list, max_length=30)
    duration_minutes: int = Field(default=120, ge=15, le=300)
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False
    focus_weak_points: bool = False


class ExamPaperRefineRequest(ForgeModelSelectionMixin):
    base_revision: int | None = Field(default=None, ge=1)
    instruction: str = Field(min_length=1, max_length=2000)
    exam_style: ExamStyle | None = None
    answer_mode: ExamAnswerMode | None = None
    difficulty: ForgeDifficulty | None = None


class ForgeAssetResponse(BaseModel):
    id: str
    notebook_id: str
    kind: Literal["exam_paper", "report", "mindmap"]
    title: str
    difficulty: ForgeDifficulty
    generation_mode: GenerationMode
    config: dict[str, Any]
    content_markdown: str
    meta: dict[str, Any]
    source_ids: list[str]
    conversation_ids: list[str]
    parent_asset_id: str | None = None
    revision: int
    created_at: str
    updated_at: str


ForgeArtifactKind = Literal[
    "exam_paper",
    "report",
    "mindmap",
    "quiz",
    "flashcards",
    "interactive_html",
    "presentation",
    "audio_overview",
    "study_book",
]


class ForgeRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)


class ForgeCourseSummaryResponse(BaseModel):
    indexed_sources: int
    due_flashcards: int
    active_mistakes: int
    quiz_accuracy_7d: float | None = None
    exam_papers_count: int
    reports_count: int
    mindmaps_count: int
    bookmarks_count: int
    generated_count: int


# ---------- Stage 2: Interactive Quiz, Mistakes & FSRS Flashcards ----------

QuizMode = Literal["instant", "mock", "mistake_retry"]
QuizCountMode = Literal["fixed", "auto"]
QuizAutoStrategy = Literal["follow_source", "coverage"]
QuizQuestionType = Literal["single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer"]


class QuizQuestion(BaseModel):
    index: int
    type: QuizQuestionType
    stem: str
    options: list[str] = Field(default_factory=list)
    answer: Any = None  # str | list[str] | bool | None (masked while mock quiz in progress)
    explanation: str = ""
    knowledge_point: str = ""
    source_citation: str = ""
    mistake_id: str | None = None
    hint: str = ""
    source_key_conflict: bool = False
    source_key_conflict_reason: str = ""
    source_key_evidence: str = ""


class QuizCreateRequest(GroundedCreateRequest, ForgeVerificationMixin):
    tool_kind = "quiz"
    title: str = Field(default="", max_length=120)
    mode: QuizMode = "instant"
    count_mode: QuizCountMode = "fixed"
    auto_strategy: QuizAutoStrategy = "follow_source"
    max_total_count: int = Field(default=60, ge=5, le=120)
    difficulty: ForgeDifficulty | None = None
    creativity_level: int = Field(default=2, ge=1, le=5)
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    counts: dict[QuizQuestionType, int] = Field(
        default_factory=lambda: QuizQuestionCounts().model_dump(),
    )
    mistake_ids: list[str] = Field(default_factory=list, max_length=200)
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False
    allow_mock_hints: bool = False
    focus_weak_points: bool = False

    @model_validator(mode="after")
    def validate_instant_counts(self):
        if self.mode != "instant" and self.counts.get("short_answer", 0):
            raise ValueError("简答自评仅适用于随堂测验。")
        if self.count_mode == "auto":
            if any(not 0 <= value <= 100 for value in self.counts.values()):
                raise ValueError("题型数量须在 0–100 之间。")
            return self
        if self.mode == "instant" and (
            not any(self.counts.values()) or any(not 0 <= value <= 100 for value in self.counts.values())
        ):
            raise ValueError("即时测验每种题型可设 0–100 题，至少需设置 1 题。")
        return self


class QuizReferenceRequest(BaseModel, extra="forbid"):
    question_index: int = Field(ge=0, strict=True)
    user_answer: str = Field(min_length=1, max_length=8000, strict=True)


class QuizAnswerRequest(BaseModel):
    self_correct: bool | None = Field(default=None, strict=True)
    question_index: int = Field(ge=0, strict=True)
    user_answer: Any = None
    give_up: bool = False
    elapsed_ms: int = Field(default=0, ge=0)


class QuizBatchSubmitRequest(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)
    elapsed_ms: int = Field(default=0, ge=0)


class QuizCollectRequest(BaseModel):
    question_index: int = Field(ge=0)


class QuizSessionResponse(BaseModel):
    id: str
    notebook_id: str
    title: str
    mode: QuizMode
    difficulty: ForgeDifficulty
    generation_mode: GenerationMode
    config: dict[str, Any]
    questions: list[QuizQuestion]
    pending_short: dict[str, str] = Field(default_factory=dict)
    answers: dict[str, Any]
    score: float | None = None
    total_count: int
    correct_count: int
    status: Literal["in_progress", "completed"]
    source_ids: list[str]
    created_at: str
    updated_at: str
    completed_at: str | None = None
    collected_indices: list[int] = Field(default_factory=list)
    in_mistake_book_indices: list[int] = Field(default_factory=list)


class QuizGradeResultResponse(BaseModel):
    session: QuizSessionResponse
    question_index: int
    is_correct: bool
    expected_answer: Any
    explanation: str
    mistake_recorded: bool = False
    retry_correct_count: int | None = None


class MistakeImageMeta(BaseModel):
    id: str
    filename: str
    mime: str
    width: int | None = None
    height: int | None = None
    url: str


class MistakeResponse(BaseModel):
    id: str
    notebook_id: str
    source_session_id: str | None = None
    question_type: str
    exam_origin: dict[str, Any] | None = None
    stem: str
    options: list[str]
    answer: Any
    explanation: str
    knowledge_point: str
    source_citation: str
    difficulty: ForgeDifficulty
    retry_correct_count: int
    wrong_count: int
    correct_option_indices: list[int] = Field(default_factory=list)
    wrong_option_counts: dict[int, int] = Field(default_factory=dict)
    user_note: str
    tags: list[str]
    reasons: list[str] = Field(default_factory=list)
    saved_as_good: bool = False
    folder_id: str | None = None
    hint: str = ""
    images: list[MistakeImageMeta] = Field(default_factory=list)
    answer_disputed: bool = False
    dispute_reason: str = ""
    corrected_answer: Any = None
    original_answer: Any = None
    is_removed: bool
    created_at: str
    updated_at: str


class MistakeEditableFields(BaseModel):
    user_note: str = Field(max_length=2000)
    tags: list[str] = Field(max_length=12)
    reasons: list[str] = Field(max_length=16)


class MistakeUpdateRequest(BaseModel):
    user_note: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=12)
    reasons: list[str] | None = Field(default=None, max_length=16)
    expected: MistakeEditableFields | None = None
    base_updated_at: str | None = Field(default=None, min_length=1, max_length=64)
    expected_updated_at: str | None = Field(default=None, min_length=1, max_length=64)
    expected_knowledge_point: str | None = Field(default=None, max_length=40)
    knowledge_point: str | None = Field(default=None, max_length=40)
    answer_disputed: bool | None = None
    dispute_reason: str | None = Field(default=None, max_length=500)
    corrected_answer: Any = None


class MistakeRestoreRequest(BaseModel):
    expected_removed_at: str = Field(min_length=1, max_length=50)


FlashcardType = Literal["qa", "cloze"]


class FlashcardCreateRequest(BaseModel):
    card_type: FlashcardType = "qa"
    front: str = Field(min_length=1, max_length=2000)
    back: str = Field(min_length=1, max_length=3000)
    hint: str = Field(default="", max_length=100)
    source_citation: str = Field(default="", max_length=300)
    source_id: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=50)
    difficulty: ForgeDifficulty = "default"


class FlashcardUpdateRequest(BaseModel):
    base_updated_at: str | None = Field(default=None, min_length=1, max_length=64)
    card_type: FlashcardType | None = None
    front: str | None = Field(default=None, min_length=1, max_length=2000)
    back: str | None = Field(default=None, min_length=1, max_length=3000)
    hint: str | None = Field(default=None, max_length=100)
    source_citation: str | None = Field(default=None, max_length=300)
    tags: list[str] | None = Field(default=None, max_length=50)
    difficulty: ForgeDifficulty | None = None


FlashcardCountMode = Literal["fixed", "auto"]


class FlashcardGenerateRequest(GroundedCreateRequest):
    tool_kind = "flashcards"
    count: int = Field(default=8, ge=1, le=200)
    count_mode: FlashcardCountMode = "fixed"
    focus_tags: list[str] = Field(default_factory=list, max_length=32)
    card_types: list[FlashcardType] = Field(default_factory=lambda: ["qa", "cloze"], min_length=1, max_length=4)
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    difficulty: ForgeDifficulty | None = None
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False
    focus_weak_points: bool = False


class FlashcardReviewRequest(BaseModel):
    base_updated_at: str | None = Field(default=None, min_length=1, max_length=64)
    request_id: UUID4 | None = None
    rating: int = Field(ge=1, le=4)  # 1=Again, 2=Hard, 3=Good, 4=Easy
    elapsed_ms: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def require_review_version(self) -> FlashcardReviewRequest:
        if self.request_id and not self.base_updated_at:
            raise ValueError("带请求号的评分需要原卡片版本。")
        return self


class FlashcardResponse(BaseModel):
    id: str
    notebook_id: str
    card_type: FlashcardType
    front: str
    back: str
    hint: str = ""
    source_citation: str
    source_id: str | None = None
    tags: list[str]
    difficulty: ForgeDifficulty
    due_at: str
    reps: int
    lapses: int
    state: int
    is_due: bool
    next_intervals: dict[str, str] = Field(default_factory=dict)
    created_at: str
    updated_at: str


class FlashcardPlanRequest(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    base_limit: int = Field(ge=0, le=200)
    base_extra: int = Field(ge=0)
    choice: Literal[0, 10, 20, 50, 100, "extra"]

    @field_validator("choice", mode="before")
    @classmethod
    def validate_choice(cls, value: Any) -> Any:
        if value != "extra" and type(value) is not int:
            raise ValueError("请选择整数额度或今日加练")
        return value


class FlashcardDeckResponse(BaseModel):
    study_day: str
    extra_today: int
    title: str = ""
    cards: list[FlashcardResponse]
    due_queue: list[FlashcardResponse]
    daily_new_limit: int
    reviewed_today: int
    due_count: int
    new_count: int


# ---------- Stage 3: Curated Reports, Interactive Mind Maps & Bookmarks ----------

ReportPreset = Literal[
    "core_keypoints",
    "formula_cheatsheet",
    "pitfalls_guide",
    "topic_comparison",
    "custom",
]


class ReportCreateRequest(GroundedCreateRequest):
    tool_kind = "report"
    title: str = Field(default="", max_length=120)
    preset: ReportPreset = "core_keypoints"
    difficulty: ForgeDifficulty | None = None
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False
    client_request_id: str | None = Field(default=None, max_length=128)


class ReportRefineRequest(ForgeModelSelectionMixin):
    base_revision: int | None = Field(default=None, ge=1)
    instruction: str = Field(min_length=1, max_length=2000)
    difficulty: ForgeDifficulty | None = None


MindMapLayoutType = Literal[
    "mindMap",
    "logicalStructure",
    "organizationStructure",
    "catalogOrganization",
    "timeline",
    "fishbone",
]
MindMapStyleType = Literal["card", "line"]


class MindMapCreateRequest(GroundedCreateRequest):
    tool_kind = "mindmap"
    title: str = Field(default="", max_length=120)
    difficulty: ForgeDifficulty | None = None
    layout: MindMapLayoutType = "mindMap"
    style_mode: MindMapStyleType = "card"
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False


class MindMapRefineRequest(ForgeModelSelectionMixin):
    base_revision: int | None = Field(default=None, ge=1)
    instruction: str = Field(min_length=1, max_length=2000)


class BookmarkCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    excerpt: str = Field(min_length=1, max_length=4000)
    source_id: str | None = None
    source_title: str = Field(default="", max_length=200)
    page_number: int | None = Field(default=None, ge=1)
    conversation_id: str | None = None
    message_id: str | None = None
    note: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=50)


class BookmarkResponse(BaseModel):
    id: str
    notebook_id: str
    title: str
    excerpt: str
    source_id: str | None = None
    source_title: str
    page_number: int | None = None
    conversation_id: str | None = None
    message_id: str | None = None
    note: str
    tags: list[str]
    created_at: str


# ---------- Unified Model Catalog, Feed & Async Jobs ----------


class ForgeModelOption(BaseModel):
    supports_outline_routing: bool = False
    outline_routing_unsupported_reason: str | None = None
    key: str
    provider_kind: ForgeProviderKind
    provider_id: str | None = None
    recipient_revision: str | None = None
    preset_id: str = ""
    provider_name: str
    provider_category: Literal["agent_or_plan", "api"] = "api"
    vendor: str = ""
    model_id: str
    display_name: str
    input_modalities: list[str] = Field(default_factory=lambda: ["text"])
    output_modalities: list[str] = Field(default_factory=lambda: ["text"])
    supports_vision: bool = False
    supports_reasoning: bool = False
    supports_tools: bool = False
    supports_web_search: bool = False
    web_search_mode: Literal["none", "optional", "native"] = "none"
    is_free: bool = False
    reasoning_efforts: list[str] = Field(default_factory=list)
    default_reasoning_effort: str | None = None
    is_default: bool = False


ForgeCodexStatus = Literal["ready", "stale", "unauthorized", "disabled", "error"]


class ForgeModelsResponse(BaseModel):
    available: bool
    default_key: str | None = None
    critic_slot_key: str | None = None
    critic_slot_label: str | None = None
    models: list[ForgeModelOption] = Field(default_factory=list)
    notice: str | None = None
    codex_status: ForgeCodexStatus
    codex_notice: str | None = None


ForgeFeedKind = Literal[
    "exam_paper",
    "quiz",
    "report",
    "mindmap",
    "flashcards",
    "interactive_html",
    "presentation",
    "audio_overview",
    "study_book",
]


class ForgeFeedItem(BaseModel):
    id: str
    kind: ForgeFeedKind
    title: str
    subtitle: str
    badge: str = ""
    model: str = ""
    revision: int | None = None
    created_at: str | None = None
    updated_at: str
    quiz_mode: QuizMode | None = None


ForgeJobKind = Literal[
    "exam_paper",
    "quiz",
    "flashcards",
    "report",
    "mindmap",
    "interactive_html",
    "presentation",
    "audio_overview",
    "study_book_outline",
    "study_book_compile_chapter",
    "study_book_compile_all",
    "exam_refine",
    "mindmap_refine",
    "interactive_html_refine",
    "presentation_refine",
]
ForgeJobState = Literal["queued", "collecting", "generating", "saving", "completed", "failed", "cancelled"]


# ---------------------------------------------------------------------------
# V2-6a Forge Interactive HTML Models
# ---------------------------------------------------------------------------

InteractiveHtmlPageType = Literal["auto", "explainer", "simulator", "data_report", "interactive_quiz"]
InteractiveHtmlDepth = Literal["concise", "detailed", "deep"]
InteractiveHtmlVisualStyle = Literal["lab", "editorial", "studio"]
InteractiveHtmlFeature = Literal["math", "interactive_charts", "sliders", "animation", "quiz"]


class InteractiveHtmlCreateRequest(GroundedCreateRequest):
    tool_kind = "interactive_html"

    @property
    def extra_prompt(self) -> str:
        return self.prompt

    title: str | None = Field(default=None, max_length=120)
    prompt: str = Field(default="", max_length=2400)
    page_type: InteractiveHtmlPageType = "auto"
    depth: InteractiveHtmlDepth = "detailed"
    visual_style: InteractiveHtmlVisualStyle = "lab"
    features: list[InteractiveHtmlFeature] = Field(default_factory=list, max_length=8)
    source_ids: list[str] = Field(default_factory=list, max_length=200)
    conversation_ids: list[str] = Field(default_factory=list, max_length=200)
    allow_free_generation: StrictBool = False
    auto_verify: bool = True


class InteractiveHtmlRefineRequest(ForgeModelSelectionMixin):
    instruction: str = Field(min_length=2, max_length=2000)
    base_revision: int | None = Field(default=None, ge=1)
    auto_verify: bool = True


class InteractiveHtmlRestoreRequest(BaseModel):
    revision: int = Field(ge=1)


class InteractiveHtmlVersionResponse(BaseModel):
    id: str
    artifact_id: str
    revision: int
    instruction: str = ""
    html_content: str = ""
    provider: str = ""
    model: str = ""
    verification: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class InteractiveHtmlArtifactResponse(BaseModel):
    id: str
    notebook_id: str
    title: str
    page_type: InteractiveHtmlPageType
    depth: InteractiveHtmlDepth
    prompt: str = ""
    source_ids: list[str] = Field(default_factory=list)
    conversation_ids: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    current_revision: int = 1
    current_html: str = ""
    preview_html: str = ""
    libs_inlined: list[str] = Field(default_factory=list)
    security_warnings: list[str] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)
    verification: dict[str, Any] = Field(default_factory=dict)
    versions: list[InteractiveHtmlVersionResponse] = Field(default_factory=list)
    created_at: str
    updated_at: str


class ForgeJobCreateRequest(BaseModel):
    kind: ForgeJobKind
    title: str = Field(default="", max_length=120)
    payload: dict[str, Any] = Field(default_factory=dict)
    client_request_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="before")
    @classmethod
    def check_scope_location(cls, data: Any) -> Any:
        allowed = {"payload.source_ids", "payload.conversation_ids", "payload.allow_free_generation"}
        if isinstance(data, dict) and isinstance(data.get("kind"), str) and data["kind"] in SELECTION_TOOLS:
            allowed.add("payload.required_source_ids")
        if wrong := misplaced_scope(data, allowed):
            raise ValueError(
                f"选源字段 {wrong} 无效。请在 payload 内指定 source_ids、conversation_ids 和 allow_free_generation。"
            )
        return data


class ForgeJobRetryRequest(_ForgeScopeRequest):
    """A retry reuses the saved request and cannot override its scope."""


class ForgeEvidenceCoverageRequest(ForgeModelSelectionMixin):
    budget_tier: Literal["standard", "extended"] = "standard"
    grounding_strategy: Literal["budget_only", "local_scope", "llm_outline"] = "local_scope"
    required_source_ids: list[str] = Field(default_factory=list, max_length=200)
    tool_kind: ForgeArtifactKind = "quiz"
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    allow_free_generation: StrictBool = False
    follow_source: bool = False
    query_hint: str = Field(default="", max_length=2000)
    ranking_hint: str = Field(default="", max_length=2000)


class SourceCoverageItem(BaseModel):
    scope_excluded: bool = False
    source_id: str
    title: str
    total_chars: int
    included_chars: int
    total_chunks: int
    included_chunks: int
    coverage_ratio: float
    truncated: bool


class ForgeEvidenceCoverageResponse(BaseModel):
    scope_source_count: int | None = None
    scope_available_chars: int | None = None
    scope_mode: str = "balanced"
    scope_note: str = ""
    parse_warnings: list[str] = Field(default_factory=list)
    budget_tokens: int | None = None
    budget_note: str = ""
    budget_tier: str | None = None
    estimated_evidence_tokens: int | None = None
    model_warning: str = ""
    chapter_gaps: list[str] = Field(default_factory=list)
    source_count: int = 0
    total_available_chars: int = 0
    included_chars: int = 0
    total_available_chunks: int = 0
    included_chunks: int = 0
    budget_chars: int = 0
    budget_chunks: int = 0
    model_context_window: int | None = None
    model_label: str = ""
    coverage_ratio: float = 1.0
    truncated: bool = False
    pairing_active: bool = False
    per_source_coverage: list[SourceCoverageItem] = Field(default_factory=list)


class ForgeJobResponse(BaseModel):
    id: str
    notebook_id: str
    kind: ForgeJobKind
    title: str
    state: ForgeJobState
    stage_label: str
    progress_pct: int
    model_label: str = ""
    target_asset_id: str | None = None
    result_id: str | None = None
    result_kind: str | None = None
    result_title: str | None = None
    result_count: int | None = None
    error_message: str | None = None
    evidence_coverage: dict[str, Any] | None = None
    created_at: str
    updated_at: str
    finished_at: str | None = None


# ---------- Forge P2: Persistent Serial Batch Queue ----------

ForgeBatchKind = Literal["quiz", "flashcards", "report", "exam_paper"]
ForgeBatchSplitMode = Literal["per_source", "per_scope"]
ForgeBatchStatus = Literal[
    "queued",
    "running",
    "completed",
    "partial_failed",
    "paused_error",
    "cancelled",
]
ForgeBatchItemStatus = Literal["queued", "running", "completed", "failed", "cancelled"]


class ForgeBatchCreateRequest(BaseModel):
    kind: ForgeBatchKind
    split_mode: ForgeBatchSplitMode
    title: str = Field(default="", max_length=120)
    title_template: str = Field(default="", max_length=120)
    source_ids: list[str] = Field(default_factory=list, max_length=200)
    scopes: list[str] = Field(default_factory=list, max_length=20)
    prompt_template: str = Field(default="", max_length=4000)
    shared_config: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def check_scope_location(cls, data: Any) -> Any:
        if wrong := misplaced_scope(data, {"source_ids", "shared_config.allow_free_generation"}):
            raise ValueError(
                f"选源字段 {wrong} 无效。批量仅支持顶层 source_ids 和 shared_config.allow_free_generation，不支持对话。"
            )
        return data


class ForgeBatchRetryRequest(BaseModel, extra="forbid"):
    item_id: str | None = Field(default=None, min_length=1, max_length=100)
    confirmation: str | None = Field(default=None, max_length=64)


class ForgeBatchRetryItem(BaseModel):
    id: str
    label: str
    filenames: list[str]
    versions: list[int]


class ForgeBatchRetryPreview(BaseModel):
    items: list[ForgeBatchRetryItem]
    confirmation: str


class ForgeBatchItemResponse(BaseModel):
    id: str
    batch_id: str
    item_index: int
    label: str
    title: str = ""
    status: ForgeBatchItemStatus
    source_ids: list[str] = Field(default_factory=list)
    result_id: str | None = None
    result_kind: str | None = None
    result_title: str | None = None
    result_count: int | None = None
    error_message: str = ""
    attempts: int = 0
    created_at: str
    updated_at: str


class ForgeBatchJobResponse(BaseModel):
    id: str
    notebook_id: str
    kind: ForgeBatchKind
    title: str
    split_mode: ForgeBatchSplitMode
    status: ForgeBatchStatus
    total_items: int
    completed_items: int
    failed_items: int
    concurrency: int = 1
    model_label: str = ""
    error_message: str = ""
    created_at: str
    updated_at: str
    finished_at: str | None = None
    items: list[ForgeBatchItemResponse] = Field(default_factory=list)
    needs_retry_confirmation: bool = False
    retry_preview: ForgeBatchRetryPreview | None = None


class ForgeBatchScopeGroup(BaseModel):
    id: str
    label: str
    scopes: list[str] = Field(default_factory=list)


class ForgeBatchScopeSuggestionsResponse(BaseModel):
    book_chapters: list[ForgeBatchScopeGroup] = Field(default_factory=list)
    source_outlines: list[ForgeBatchScopeGroup] = Field(default_factory=list)
