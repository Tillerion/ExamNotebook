"""V2-5 / V2-5.1 Course Concept Prerequisite Graph, AI Concept Enricher & Adaptive Study/Sprint/Chapter Path."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import logging
import re
import sqlite3
from typing import Any, Literal
from uuid import UUID, uuid4

_LOGGER = logging.getLogger(__name__)

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from .common import WorkspaceError, get_workspace, require_notebook, utc_now, verify_workspace_action
from .db import WorkspaceStore
from .forge.llm_bridge import (
    ForgeRuntimeTarget,
    call_forge_llm_with_runtime,
    require_commit_login,
    resolve_forge_provider_runtime,
    try_parse_json_object,
)
from .forge.models import ForgeProviderKind
from .knowledge.retrieval import extract_char_ngrams
from .learning_profile import (
    CourseMemoryFactResponse,
    RadarState,
    SelfAssessment,
    TopicMasteryItem,
    _match_topic_to_concept_node,
    _normalize_topic,
    _parse_json_list,
    compute_course_topic_masteries,
    days_until_exam_date,
    list_course_memory_facts,
    resolve_concept_radar_state,
    resolve_memory_llm_target,
)
from .sources import OBSIDIAN_SOURCE_VISIBLE_SQL

ConceptNodeType = Literal["memory", "concept", "procedure", "design"]
ConceptNodeStatus = Literal["active", "mastered", "skipped"]
ConceptEdgeRelation = Literal["depends_on", "contrasts_with", "extends"]
PriorityTier = Literal["auto", "red", "yellow", "blue", "green", "gray"]
EffectivePriorityTier = Literal["red", "yellow", "blue", "green", "gray"]
StudyPathMode = Literal["chapter", "sprint", "mastery"]
StudyPathPace = Literal["probe_first", "teach_first"]
StudyPathViewLayout = Literal["list", "quadrant", "chapter"]
RecommendedActionKind = Literal[
    "flashcards",
    "feynman_chat",
    "explain_chat",
    "mistake_retry",
    "micro_quiz",
]


class ConceptNodeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    title: str
    node_type: ConceptNodeType
    summary: str = ""
    applicability_notes: str = ""
    chapter_label: str = ""
    chapter_order: int = 0
    priority_tier: PriorityTier = "auto"
    effective_priority_tier: EffectivePriorityTier = "gray"
    exam_weight: float = 1.0
    aliases: list[str] = Field(default_factory=list)
    source_refs: list[str] = Field(default_factory=list)
    sort_order: int = 0
    status: ConceptNodeStatus = "active"
    self_assessment: SelfAssessment = "unknown"
    radar_state: RadarState = "untested"
    radar_evidence: str = "未检测"
    # Live enriched metrics (computed from L1/L2)
    mastery_score: float = 0.0
    attempt_count: int = 0
    mistake_count: int = 0
    due_flashcard_count: int = 0
    active_blind_spots: list[CourseMemoryFactResponse] = Field(default_factory=list)
    is_capped: bool = False
    prerequisite_ids: list[str] = Field(default_factory=list)
    contrast_ids: list[str] = Field(default_factory=list)
    extends_ids: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class ConceptEdgeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    from_node_id: str
    to_node_id: str
    relation: ConceptEdgeRelation
    note: str = ""
    created_at: str


class ConceptGraphResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notebook_id: str
    notebook_title: str
    nodes: list[ConceptNodeResponse]
    edges: list[ConceptEdgeResponse]
    ready_source_count: int = 0


class GenerateConceptGraphPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    replace_existing: bool = False
    max_nodes: int = Field(default=16, ge=4, le=30)
    user_prompt: StrictStr = Field(default="", max_length=2000)
    source_ids: list[StrictStr] | None = Field(default=None, max_length=200)
    provider_kind: ForgeProviderKind | None = None
    provider_id: StrictStr | None = None
    model: StrictStr | None = None
    reasoning_effort: StrictStr | None = None


class EnrichConceptNodesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    titles: list[StrictStr] = Field(min_length=1, max_length=20)
    user_prompt: StrictStr = Field(default="", max_length=2000)
    source_ids: list[StrictStr] | None = Field(default=None, max_length=200)
    priority_tier: PriorityTier = "auto"
    provider_kind: ForgeProviderKind | None = None
    provider_id: StrictStr | None = None
    model: StrictStr | None = None
    reasoning_effort: StrictStr | None = None


class GenerateConceptGraphResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created_nodes: int
    created_edges: int
    used_model: str = ""
    graph: ConceptGraphResponse


class CreateConceptNodePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prerequisite_id: UUID | None = None

    title: StrictStr = Field(min_length=1, max_length=80)
    node_type: ConceptNodeType = "concept"
    summary: StrictStr = Field(default="", max_length=320)
    applicability_notes: StrictStr = Field(default="", max_length=280)
    chapter_label: StrictStr = Field(default="", max_length=80)
    chapter_order: int = Field(default=0, ge=0, le=999)
    priority_tier: PriorityTier = "auto"
    exam_weight: float = Field(default=1.0, ge=0.1, le=5.0)
    aliases: list[StrictStr] = Field(default_factory=list, max_length=12)
    self_assessment: SelfAssessment = "unknown"


class PatchConceptNodePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: StrictStr | None = Field(default=None, min_length=1, max_length=80)
    node_type: ConceptNodeType | None = None
    summary: StrictStr | None = Field(default=None, max_length=320)
    applicability_notes: StrictStr | None = Field(default=None, max_length=280)
    chapter_label: StrictStr | None = Field(default=None, max_length=80)
    chapter_order: int | None = Field(default=None, ge=0, le=999)
    priority_tier: PriorityTier | None = None
    exam_weight: float | None = Field(default=None, ge=0.1, le=5.0)
    aliases: list[StrictStr] | None = Field(default=None, max_length=12)
    status: ConceptNodeStatus | None = None
    self_assessment: SelfAssessment | None = None


class CreateConceptEdgePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_node_id: UUID
    to_node_id: UUID
    relation: ConceptEdgeRelation
    note: StrictStr = Field(default="", max_length=160)


class PathActionRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: RecommendedActionKind
    label: str
    prompt_hint: str = ""
    topic: str = ""


class PrerequisiteAlert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    node_title: str
    prerequisite_id: str
    prerequisite_title: str
    prerequisite_mastery: float
    message: str


class StudyPathStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    title: str
    node_type: ConceptNodeType
    summary: str = ""
    applicability_notes: str = ""
    chapter_label: str = ""
    chapter_order: int = 0
    priority_tier: PriorityTier = "auto"
    effective_priority_tier: EffectivePriorityTier = "gray"
    priority_score: float
    self_assessment: SelfAssessment = "unknown"
    radar_state: RadarState = "untested"
    radar_evidence: str = "未检测"
    mastery_score: float
    attempt_count: int
    mistake_count: int
    due_flashcard_count: int
    blind_spot_count: int
    reason: str
    stage: Literal["today", "upcoming", "completed", "skipped", "deferred"]
    prerequisite_alert: PrerequisiteAlert | None = None
    actions: list[PathActionRecommendation]


class StudyPathResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notebook_id: str
    notebook_title: str
    exam_date: str = ""
    days_until_exam: int | None = None
    mode: StudyPathMode = "sprint"
    pace: StudyPathPace = "probe_first"
    view_layout: StudyPathViewLayout = "list"
    daily_target_nodes: int = 3
    total_nodes: int = 0
    mastered_nodes: int = 0
    prerequisite_alerts: list[PrerequisiteAlert] = Field(default_factory=list)
    steps: list[StudyPathStep] = Field(default_factory=list)
    updated_at: str | None = None


class UpdateStudyPathPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: StudyPathMode | None = None
    pace: StudyPathPace | None = None
    view_layout: StudyPathViewLayout | None = None
    daily_target_nodes: int | None = Field(default=None, ge=1, le=12)
    node_action: Literal["complete", "skip", "defer", "reset"] | None = None
    node_id: UUID | None = None


def resolve_effective_priority_tier(
    *,
    explicit_tier: str,
    status: str,
    exam_weight: float,
    mastery_score: float,
    attempt_count: int,
    mistake_count: int,
    due_flashcard_count: int,
    active_blind_spots: list[CourseMemoryFactResponse],
    dependent_count: int,
    days_until_exam: int | None,
    node_type: str = "concept",
    self_assessment: str = "unknown",
    radar_state: str | None = None,
) -> EffectivePriorityTier:
    """Resolve Eisenhower 5-color quadrant tier:
    red (重要且紧急) / yellow (重要不紧急) / blue (紧急不重要) / green (不紧急不重要/已稳固) / gray (未标注/其他).
    User manual selection always wins unless set to 'auto'.
    """
    if explicit_tier in ("red", "yellow", "blue", "green", "gray"):
        return explicit_tier  # type: ignore[return-value]
    if status == "skipped":
        return "gray"
    is_solid = (
        radar_state in ("verified", "self_known")
        or status == "mastered"
        or (attempt_count >= 3 and mastery_score >= 0.85 and mistake_count == 0 and not active_blind_spots)
    )
    if is_solid:
        return "green"

    has_pinned = any(f.status == "pinned" for f in active_blind_spots)
    is_important = exam_weight >= 1.5 or has_pinned or dependent_count >= 2
    is_urgent = (
        radar_state == "gap"
        or self_assessment == "weak"
        or mistake_count > 0
        or len(active_blind_spots) > 0
        or (days_until_exam is not None and days_until_exam <= 14)
        or (attempt_count > 0 and mastery_score < 0.60)
    )
    if is_important and is_urgent:
        return "red"
    if not is_important and (is_urgent or due_flashcard_count > 0):
        return "blue"
    # Calibrated fresh-course gradient so brand-new courses never dump 100% of nodes into yellow
    if attempt_count == 0 and (
        exam_weight >= 2.35 or (exam_weight >= 1.9 and dependent_count >= 2)
    ):
        return "red"
    if is_important:
        return "yellow"
    if attempt_count > 0 and mastery_score >= 0.65:
        return "green"
    if exam_weight >= 1.25 or dependent_count >= 1:
        return "yellow"
    if node_type == "memory" and exam_weight >= 1.0:
        return "blue"
    if exam_weight >= 0.95:
        return "green"
    return "gray"


def _resolve_graph_llm_target(
    conn: sqlite3.Connection,
    *,
    provider_kind: ForgeProviderKind | None,
    provider_id: str | None,
    model: str | None,
    reasoning_effort: str | None,
) -> ForgeRuntimeTarget:
    """Resolve user-selected Forge model & reasoning effort first, else fall back to memory/chat slot."""
    has_explicit = any(
        bool(str(v or "").strip())
        for v in (provider_kind, provider_id, model, reasoning_effort)
    )
    if has_explicit:
        return resolve_forge_provider_runtime(
            conn,
            provider_kind=provider_kind,
            provider_id=provider_id,
            model=model,
            reasoning_effort=reasoning_effort,
        )
    target = resolve_memory_llm_target(conn)
    if target is None:
        raise WorkspaceError(
            503,
            "model_required",
            "尚未配置可用的 AI 模型，请先在「设置 → 模型与厂商」启用模型或完成订阅授权。",
        )
    return target


def _has_depends_on_cycle(
    edges: list[tuple[str, str]],
    candidate_from: str,
    candidate_to: str,
) -> bool:
    """Return True if adding candidate_from --depends_on--> candidate_to creates a cycle."""
    if candidate_from == candidate_to:
        return True
    adj: dict[str, list[str]] = {}
    for src, dst in edges:
        adj.setdefault(src, []).append(dst)
    adj.setdefault(candidate_from, []).append(candidate_to)
    visited: set[str] = set()
    queue: deque[str] = deque([candidate_to])
    while queue:
        cur = queue.popleft()
        if cur == candidate_from:
            return True
        if cur in visited:
            continue
        visited.add(cur)
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                queue.append(nxt)
    return False


def get_course_concept_graph(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    now: datetime | None = None,
) -> ConceptGraphResponse:
    ref_now = now or datetime.now(timezone.utc)
    nb = require_notebook(conn, notebook_id)
    nb_title = str(nb["title"])
    exam_date = str(nb["exam_date"] or "") if "exam_date" in nb.keys() else ""
    days_left = days_until_exam_date(exam_date, now=ref_now)

    node_rows = conn.execute(
        "SELECT id, notebook_id, title, node_type, summary, applicability_notes, "
        "       chapter_label, chapter_order, priority_tier, exam_weight, "
        "       source_refs_json, aliases_json, sort_order, status, self_assessment, created_at, updated_at "
        "FROM course_concept_nodes "
        "WHERE notebook_id = ? "
        "ORDER BY chapter_order ASC, sort_order ASC, created_at ASC",
        (notebook_id,),
    ).fetchall()
    edge_rows = conn.execute(
        "SELECT id, notebook_id, from_node_id, to_node_id, relation, note, created_at "
        "FROM course_concept_edges "
        "WHERE notebook_id = ? "
        "ORDER BY created_at ASC",
        (notebook_id,),
    ).fetchall()

    ready_sources_row = conn.execute(
        "SELECT COUNT(*) FROM sources AS s WHERE s.notebook_id = ? "
        f"AND s.index_status = 'ready' AND {OBSIDIAN_SOURCE_VISIBLE_SQL}",
        (notebook_id,),
    ).fetchone()
    ready_source_count = int(ready_sources_row[0]) if ready_sources_row else 0

    masteries = compute_course_topic_masteries(conn, notebook_id, now=ref_now)
    facts = list_course_memory_facts(conn, notebook_id, now=ref_now)

    matchers = [
        (
            str(r["id"]),
            str(r["title"]),
            [str(a).strip() for a in _parse_json_list(r["aliases_json"]) if str(a).strip()],
        )
        for r in node_rows
    ]

    mastery_by_node: dict[str, list[TopicMasteryItem]] = {}
    for m in masteries:
        nid = m.concept_node_id or _match_topic_to_concept_node(m.topic, matchers)
        if nid:
            mastery_by_node.setdefault(nid, []).append(m)

    facts_by_node: dict[str, list[CourseMemoryFactResponse]] = {}
    for f in facts:
        if f.status == "resolved":
            continue
        nid = f.concept_node_id or _match_topic_to_concept_node(f.topic, matchers)
        if nid:
            facts_by_node.setdefault(nid, []).append(f)

    prereqs: dict[str, list[str]] = {}
    dependents_cnt: dict[str, int] = {}
    contrasts: dict[str, list[str]] = {}
    extends_map: dict[str, list[str]] = {}
    edges: list[ConceptEdgeResponse] = []
    for er in edge_rows:
        edge = ConceptEdgeResponse(
            id=str(er["id"]),
            notebook_id=str(er["notebook_id"]),
            from_node_id=str(er["from_node_id"]),
            to_node_id=str(er["to_node_id"]),
            relation=str(er["relation"]),  # type: ignore[arg-type]
            note=str(er["note"] or ""),
            created_at=str(er["created_at"]),
        )
        edges.append(edge)
        if edge.relation == "depends_on":
            prereqs.setdefault(edge.from_node_id, []).append(edge.to_node_id)
            dependents_cnt[edge.to_node_id] = dependents_cnt.get(edge.to_node_id, 0) + 1
        elif edge.relation == "contrasts_with":
            contrasts.setdefault(edge.from_node_id, []).append(edge.to_node_id)
            contrasts.setdefault(edge.to_node_id, []).append(edge.from_node_id)
        elif edge.relation == "extends":
            extends_map.setdefault(edge.from_node_id, []).append(edge.to_node_id)

    nodes: list[ConceptNodeResponse] = []
    for nr in node_rows:
        nid = str(nr["id"])
        m_items = mastery_by_node.get(nid, [])
        total_attempts = sum(x.attempt_count for x in m_items)
        total_mistakes = sum(x.mistake_count for x in m_items)
        total_due = sum(x.due_flashcard_count for x in m_items)
        if m_items:
            weight_sum = sum(max(1, x.attempt_count) for x in m_items)
            avg_mastery = sum(x.mastery_score * max(1, x.attempt_count) for x in m_items) / max(1, weight_sum)
            is_capped = any(x.is_capped for x in m_items) and total_attempts < 3
        else:
            avg_mastery = 1.0 if str(nr["status"]) == "mastered" else 0.0
            is_capped = False

        raw_priority = str(nr["priority_tier"] or "auto")
        if raw_priority not in ("auto", "red", "yellow", "blue", "green", "gray"):
            raw_priority = "auto"
        raw_self_assess = str(nr["self_assessment"] or "unknown")
        if raw_self_assess not in ("unknown", "weak", "fuzzy", "confident"):
            raw_self_assess = "unknown"
        blind_spots = facts_by_node.get(nid, [])
        latest_days_ago = min((x.days_ago for x in m_items if x.days_ago is not None), default=None)
        r_state, r_evidence = resolve_concept_radar_state(
            self_assessment=raw_self_assess,
            status=str(nr["status"]),
            mastery_score=avg_mastery,
            attempt_count=total_attempts,
            mistake_count=total_mistakes,
            due_flashcard_count=total_due,
            active_blind_spots=blind_spots,
            days_ago=latest_days_ago,
        )
        eff_tier = resolve_effective_priority_tier(
            explicit_tier=raw_priority,
            status=str(nr["status"]),
            exam_weight=float(nr["exam_weight"] or 1.0),
            mastery_score=avg_mastery,
            attempt_count=total_attempts,
            mistake_count=total_mistakes,
            due_flashcard_count=total_due,
            active_blind_spots=blind_spots,
            dependent_count=dependents_cnt.get(nid, 0),
            days_until_exam=days_left,
            node_type=str(nr["node_type"]),
            self_assessment=raw_self_assess,
            radar_state=r_state,
        )

        nodes.append(
            ConceptNodeResponse(
                id=nid,
                notebook_id=str(nr["notebook_id"]),
                title=str(nr["title"]),
                node_type=str(nr["node_type"]),  # type: ignore[arg-type]
                summary=str(nr["summary"] or ""),
                applicability_notes=str(nr["applicability_notes"] or ""),
                chapter_label=str(nr["chapter_label"] or ""),
                chapter_order=int(nr["chapter_order"] or 0),
                priority_tier=raw_priority,  # type: ignore[arg-type]
                effective_priority_tier=eff_tier,
                exam_weight=float(nr["exam_weight"] or 1.0),
                aliases=[str(a).strip() for a in _parse_json_list(nr["aliases_json"]) if str(a).strip()],
                source_refs=[str(s).strip() for s in _parse_json_list(nr["source_refs_json"]) if str(s).strip()],
                sort_order=int(nr["sort_order"] or 0),
                status=str(nr["status"]),  # type: ignore[arg-type]
                self_assessment=raw_self_assess,  # type: ignore[arg-type]
                radar_state=r_state,
                radar_evidence=r_evidence,
                mastery_score=round(avg_mastery, 4),
                attempt_count=total_attempts,
                mistake_count=total_mistakes,
                due_flashcard_count=total_due,
                active_blind_spots=blind_spots,
                is_capped=is_capped,
                prerequisite_ids=prereqs.get(nid, []),
                contrast_ids=list(dict.fromkeys(contrasts.get(nid, []))),
                extends_ids=extends_map.get(nid, []),
                created_at=str(nr["created_at"]),
                updated_at=str(nr["updated_at"]),
            )
        )

    return ConceptGraphResponse(
        notebook_id=notebook_id,
        notebook_title=nb_title,
        nodes=nodes,
        edges=edges,
        ready_source_count=ready_source_count,
    )


_CONCEPT_GRAPH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "node_type": {
                        "type": "string",
                        "enum": ["memory", "concept", "procedure", "design"],
                    },
                    "summary": {"type": "string"},
                    "applicability_notes": {"type": "string"},
                    "chapter_label": {"type": "string"},
                    "chapter_order": {"type": "integer"},
                    "priority_tier": {
                        "type": "string",
                        "enum": ["auto", "red", "yellow", "blue", "green", "gray"],
                    },
                    "exam_weight": {"type": "number"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "key",
                    "title",
                    "node_type",
                    "summary",
                    "applicability_notes",
                    "chapter_label",
                    "chapter_order",
                    "priority_tier",
                    "exam_weight",
                    "aliases",
                ],
                "additionalProperties": False,
            },
        },
        "edges": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "from_key": {"type": "string"},
                    "to_key": {"type": "string"},
                    "relation": {
                        "type": "string",
                        "enum": ["depends_on", "contrasts_with", "extends"],
                    },
                    "note": {"type": "string"},
                },
                "required": ["from_key", "to_key", "relation", "note"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["nodes", "edges"],
    "additionalProperties": False,
}


_MEANINGLESS_OUTLINE_TITLES = frozenset({
    "封面", "封底", "书名", "书名页", "版权", "版权页", "前言", "序", "序言", "自序",
    "目录", "目 录", "参考文献", "附录", "后记", "致谢", "索引", "contents", "cover",
    "preface", "foreword", "copyright", "references", "index",
})
_NUMERIC_ONLY_TITLE_RE = re.compile(r"^[ivxlcdm\d\s.\-—–_]+$", re.IGNORECASE)
_TOC_CHAPTER_LINE_RE = re.compile(
    r"^\s*(?:第\s*[0-9一二三四五六七八九十百]+\s*[章节篇讲回单元]\s*[^\n]{1,60}"
    r"|(?:chapter|unit|part)\s+\d+[^\n]{1,60}"
    r"|\d{1,2}\.\d{1,2}(?:\.\d{1,2})?\s*[\u4e00-\u9fffA-Za-z][^\n]{1,50}"
    r"|#{1,3}\s+[^\n]{2,60})",
    re.IGNORECASE,
)
_TOC_PAGE_TAIL_RE = re.compile(r"[\s.·…•\-—–]*\d{1,4}\s*$")
_TOC_NOISE_CHUNK_RE = re.compile(r"(\.{4,}|…{2,}|^\s*目\s*录\b|ISBN\s*[\d\-]+|图书在版编目)", re.IGNORECASE)


def _clean_outline_heading(raw: str) -> str:
    txt = " ".join(str(raw or "").split()).strip()
    if not txt:
        return ""
    txt = re.sub(r"^#{1,3}\s+", "", txt)
    txt = _TOC_PAGE_TAIL_RE.sub("", txt).strip(" .·…•-—–")
    if not txt or len(txt) < 2 or len(txt) > 90:
        return ""
    low = txt.lower().replace(" ", "")
    if txt.lower() in _MEANINGLESS_OUTLINE_TITLES or low in _MEANINGLESS_OUTLINE_TITLES:
        return ""
    if _NUMERIC_ONLY_TITLE_RE.match(txt):
        return ""
    return txt


def _extract_toc_headings_from_chunks(chunks_text: list[str], limit: int = 80) -> list[str]:
    """Extract real chapter/section headings from textbook TOC pages (prioritizing top-level chapters first)."""
    chapters: list[str] = []
    sections: list[str] = []
    seen: set[str] = set()
    top_ch_re = re.compile(r"^(?:第\s*[0-9一二三四五六七八九十百]+\s*[章节篇讲回单元]|chapter\s+\d+)", re.IGNORECASE)
    for text in chunks_text:
        for line in (text or "").splitlines():
            st = line.strip()
            if not st or len(st) > 100:
                continue
            if not _TOC_CHAPTER_LINE_RE.match(st):
                continue
            cleaned = _clean_outline_heading(st)
            if not cleaned:
                continue
            key = cleaned.lower().replace(" ", "")
            if key not in seen:
                seen.add(key)
                if top_ch_re.match(cleaned):
                    chapters.append(cleaned)
                else:
                    sections.append(cleaned)
    return (chapters + sections)[:limit]


def _collect_course_curriculum_evidence(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    source_ids: list[str] | None = None,
    query_titles: list[str] | None = None,
) -> dict[str, Any]:
    """Collect indexed filenames, real outlines (plus TOC-page fallback), evenly sampled/matched chunks, and topics."""
    from .forge.grounding import _read_plain_text_source_fallback

    clean_sids = list(dict.fromkeys(str(s).strip() for s in (source_ids or []) if str(s).strip()))[:200]
    if clean_sids:
        ph = ",".join("?" for _ in clean_sids)
        sources = conn.execute(
            "SELECT id, filename, kind, storage_key, version, index_status FROM sources AS s "
            "WHERE s.notebook_id = ? AND (s.index_status = 'ready' OR s.kind IN ('markdown', 'text')) "
            f"AND s.id IN ({ph}) AND {OBSIDIAN_SOURCE_VISIBLE_SQL} ORDER BY s.filename ASC",
            [notebook_id, *clean_sids],
        ).fetchall()
    else:
        sources = conn.execute(
            "SELECT id, filename, kind, storage_key, version, index_status FROM sources AS s "
            "WHERE s.notebook_id = ? AND (s.index_status = 'ready' OR s.kind IN ('markdown', 'text')) "
            f"AND {OBSIDIAN_SOURCE_VISIBLE_SQL} ORDER BY s.filename ASC LIMIT 24",
            (notebook_id,),
        ).fetchall()

    allowed_ids = [str(s["id"]) for s in sources]
    source_meta = {str(s["id"]): s for s in sources}
    outlines_by_source: dict[str, list[str]] = {sid: [] for sid in allowed_ids}
    outlines: list[str] = []

    if allowed_ids:
        ph = ",".join("?" for _ in allowed_ids)
        o_rows = conn.execute(
            f"SELECT o.source_id, o.outline_json, s.filename FROM source_outlines AS o "
            f"JOIN sources AS s ON s.id = o.source_id AND s.version = o.source_version "
            f"WHERE o.notebook_id = ? AND o.source_id IN ({ph}) "
            f"ORDER BY s.filename ASC",
            [notebook_id, *allowed_ids],
        ).fetchall()
        for r in o_rows:
            sid = str(r["source_id"])
            fname = str(r["filename"])
            raw_json = r["outline_json"]
            try:
                parsed = json.loads(raw_json) if isinstance(raw_json, str) and raw_json else []
            except ValueError:
                parsed = []
            nodes = parsed if isinstance(parsed, list) else (parsed.get("nodes") if isinstance(parsed, dict) else [])
            if not isinstance(nodes, list):
                continue
            seen_local: set[str] = set()
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                cleaned = _clean_outline_heading(str(node.get("title") or ""))
                if not cleaned:
                    continue
                key = cleaned.lower().replace(" ", "")
                if key not in seen_local:
                    seen_local.add(key)
                    outlines_by_source[sid].append(f"{fname}: {cleaned}")
                    if len(outlines_by_source[sid]) >= 80:
                        break

    chunk_snippets: list[str] = []
    if allowed_ids:
        chunks_by_source: dict[str, list[tuple[str, str, int, str]]] = {sid: [] for sid in allowed_ids}
        # Query per source so one huge PDF never starves smaller files or syllabi
        for sid in allowed_ids:
            s_rows = conn.execute(
                "SELECT c.id, c.source_id, c.text, s.filename, c.ordinal FROM source_chunks AS c "
                "JOIN sources AS s ON s.id = c.source_id AND s.version = c.source_version "
                "WHERE c.notebook_id = ? AND c.source_id = ? "
                "ORDER BY c.ordinal ASC LIMIT 10000",
                (notebook_id, sid),
            ).fetchall()
            for r in s_rows:
                chunks_by_source[sid].append(
                    (str(r["filename"]), str(r["text"] or ""), int(r["ordinal"] or 0), str(r["id"]))
                )

        # Fallback for unindexed .md/.txt sources (e.g. uploaded syllabus or edited note-as-source)
        for sid, srow in source_meta.items():
            if not chunks_by_source[sid] and str(srow["kind"] or "") in ("markdown", "text"):
                disk_text = _read_plain_text_source_fallback(conn, str(srow["storage_key"] or ""))
                if disk_text:
                    chunks_by_source[sid].append((str(srow["filename"]), disk_text, 1, f"disk:{sid}"))

        # When PDF bookmarks were absent or bare page numbers (< 6 meaningful headings),
        # recover real chapters/sections from the textbook's TOC pages and headings!
        for sid in allowed_ids:
            fname = str(source_meta[sid]["filename"])
            src_chunks = chunks_by_source[sid]
            if len(outlines_by_source[sid]) < 6 and src_chunks:
                early_texts = [t for _, t, ord_n, _ in src_chunks if ord_n <= 32]
                if not early_texts:
                    early_texts = [t for _, t, _, _ in src_chunks[:12]]
                toc_headings = _extract_toc_headings_from_chunks(early_texts, limit=80)
                if toc_headings:
                    outlines_by_source[sid] = [f"{fname}: {h}" for h in toc_headings]

        for sid in allowed_ids:
            outlines.extend(outlines_by_source[sid])

        # Gather chunk snippets: preserve short .md/.txt sources in full (up to 3600 chars, never cut at 600!),
        # then rank via BGE semantic + lexical when querying or stratify by chapter buckets across long sources.
        all_chunks: list[tuple[str, str, int, str]] = []
        for sid in allowed_ids:
            src_chunks = chunks_by_source[sid]
            total_src_chars = sum(len(t) for _, t, _, _ in src_chunks)
            if str(source_meta[sid]["kind"] or "") in ("markdown", "text") and total_src_chars <= 8_000:
                joined = "\n".join(" ".join(txt.split()) for _, txt, _, _ in src_chunks if txt.strip())
                if joined:
                    if len(joined) > 3600:
                        joined_excerpt = joined[:2400] + "\n...\n" + joined[-1200:]
                    else:
                        joined_excerpt = joined
                    chunk_snippets.append(f"{source_meta[sid]['filename']}: {joined_excerpt}")
            else:
                all_chunks.extend(src_chunks)

        if query_titles and all_chunks:
            q_grams = set()
            for qt in query_titles:
                q_grams.update(extract_char_ngrams(qt).keys())
            sem_scores: dict[str, float] = {}
            try:
                from .knowledge.embeddings import DEFAULT_EMBEDDING_MODEL, embed_query, load_chunk_embeddings
                import numpy as np

                q_vec = embed_query(" ".join(query_titles)[:400])
                if q_vec is not None:
                    emb_map = load_chunk_embeddings(
                        conn,
                        notebook_id=notebook_id,
                        source_ids=allowed_ids,
                        model_name=DEFAULT_EMBEDDING_MODEL,
                    )
                    for cid, vec in emb_map.items():
                        sem_scores[cid] = float(np.dot(q_vec, vec))
            except (WorkspaceError, ImportError, OSError, RuntimeError) as exc:
                _LOGGER.warning("Concept graph semantic scoring fallback to lexical: %s", exc)
                sem_scores = {}

            scored: list[tuple[float, str]] = []
            for fn, raw_txt, _ord, cid in all_chunks:
                txt = " ".join(raw_txt.split())
                if not txt:
                    continue
                c_grams = set(extract_char_ngrams(txt[:500]).keys())
                direct = sum(1 for qt in query_titles if qt.lower() in txt.lower())
                overlap = len(q_grams & c_grams) / max(1, len(q_grams)) if q_grams else 0.0
                sem = max(0.0, sem_scores.get(cid, 0.0))
                score = direct * 2.0 + overlap + sem * 1.6
                if score > 0.08:
                    scored.append((score, f"{fn}: {txt[:320]}"))
            scored.sort(key=lambda x: -x[0])
            chunk_snippets.extend(s for _, s in scored[:28])
        elif all_chunks:
            body_chunks = [c for c in all_chunks if not _TOC_NOISE_CHUNK_RE.search(c[1])]
            pool = body_chunks if len(body_chunks) >= 12 else all_chunks
            # Chapter-bucket stratified sampling (ensuring even short tail chapters are represented!)
            buckets: list[list[tuple[str, str, int, str]]] = []
            current_bucket: list[tuple[str, str, int, str]] = []
            chap_re = re.compile(r"(?:^|\s)(?:第\s*[0-9一二三四五六七八九十百两]+\s*[章单元篇]|Chapter\s+\d+)", re.IGNORECASE)
            for item in pool:
                if current_bucket and chap_re.search(item[1][:180]):
                    buckets.append(current_bucket)
                    current_bucket = [item]
                else:
                    current_bucket.append(item)
            if current_bucket:
                buckets.append(current_bucket)
            target_n = min(30, len(pool))
            selected_items: list[tuple[str, str, int, str]] = []
            seen_cids: set[str] = set()
            if len(buckets) >= 2:
                per_bucket = max(1, target_n // len(buckets))
                for b in buckets:
                    take = min(len(b), per_bucket)
                    step = (len(b) - 1) / float(max(1, take - 1)) if take > 1 else 0.0
                    for i in range(take):
                        cand = b[min(len(b) - 1, int(round(i * step)))]
                        if cand[3] not in seen_cids:
                            seen_cids.add(cand[3])
                            selected_items.append(cand)
            if len(selected_items) < target_n:
                step = (len(pool) - 1) / float(max(1, target_n - 1)) if target_n > 1 else 0.0
                for i in range(target_n):
                    cand = pool[min(len(pool) - 1, int(round(i * step)))]
                    if cand[3] not in seen_cids:
                        seen_cids.add(cand[3])
                        selected_items.append(cand)
                        if len(selected_items) >= target_n:
                            break
            for fn, raw_txt, _ord, _cid in selected_items[:target_n]:
                snippet = " ".join(raw_txt.split())[:260]
                if snippet:
                    chunk_snippets.append(f"{fn}: {snippet}")

    existing_topics: set[str] = set()
    for table, col in (
        ("forge_mistakes", "knowledge_point"),
        ("forge_quiz_attempts", "knowledge_point"),
        ("course_memory_facts", "topic"),
    ):
        try:
            rows = conn.execute(
                f"SELECT DISTINCT {col} FROM {table} WHERE notebook_id = ? LIMIT 30",
                (notebook_id,),
            ).fetchall()
            for r in rows:
                t = _normalize_topic(str(r[0] or ""))
                if t:
                    existing_topics.add(t)
        except sqlite3.OperationalError as exc:
            err_l = str(exc).lower()
            if "no such table" in err_l or "no such column" in err_l:
                _LOGGER.warning("Concept graph legacy schema fallback on %s.%s: %s", table, col, exc)
            else:
                raise

    return {
        "filenames": [str(s["filename"]) for s in sources],
        "outline_samples": outlines[:100],
        "chunk_snippets": chunk_snippets[:34],
        "existing_topics": sorted(existing_topics)[:30],
    }


def _persist_drafted_graph(
    conn: sqlite3.Connection,
    notebook_id: str,
    raw_nodes: list[dict[str, Any]],
    raw_edges: list[dict[str, Any]],
    *,
    replace_existing: bool,
    max_nodes: int,
    default_priority_tier: PriorityTier = "auto",
    update_existing_details: bool = False,
) -> tuple[int, int]:
    now_iso = utc_now()
    created_nodes = 0
    created_edges = 0

    if replace_existing:
        conn.execute("DELETE FROM course_concept_edges WHERE notebook_id = ?", (notebook_id,))
        conn.execute("DELETE FROM course_concept_nodes WHERE notebook_id = ?", (notebook_id,))

    existing_rows = conn.execute(
        "SELECT id, title, summary FROM course_concept_nodes WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchall()
    title_to_id = {str(r["title"]).strip().lower(): str(r["id"]) for r in existing_rows}
    existing_key_to_id = {f"existing:{r['id']}": str(r["id"]) for r in existing_rows}
    base_sort = len(existing_rows)

    key_to_id: dict[str, str] = dict(existing_key_to_id)
    for idx, item in enumerate(raw_nodes[:max_nodes]):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or f"n{idx}").strip()
        title = _normalize_topic(str(item.get("title") or ""))
        if not title:
            continue
        node_type = str(item.get("node_type") or "concept").strip()
        if node_type not in ("memory", "concept", "procedure", "design"):
            node_type = "concept"
        summary = str(item.get("summary") or "").strip()[:300]
        app_notes = str(item.get("applicability_notes") or "").strip()[:260]
        chapter_label = str(item.get("chapter_label") or "").strip()[:80]
        try:
            chapter_order = max(0, min(999, int(item.get("chapter_order", idx + 1))))
        except (TypeError, ValueError):
            chapter_order = idx + 1
        raw_tier = str(item.get("priority_tier") or default_priority_tier).strip()
        if raw_tier not in ("auto", "red", "yellow", "blue", "green", "gray"):
            raw_tier = default_priority_tier
        if default_priority_tier != "auto":
            raw_tier = default_priority_tier
        try:
            weight = max(0.1, min(5.0, float(item.get("exam_weight", 1.0))))
        except (TypeError, ValueError):
            weight = 1.0
        aliases_raw = item.get("aliases") if isinstance(item.get("aliases"), list) else []
        aliases = [str(a).strip()[:60] for a in aliases_raw if str(a).strip()][:10]

        existing_id = title_to_id.get(title.lower())
        if existing_id:
            key_to_id[key] = existing_id
            if update_existing_details:
                conn.execute(
                    "UPDATE course_concept_nodes "
                    "SET node_type = ?, summary = CASE WHEN ? != '' THEN ? ELSE summary END, "
                    "    applicability_notes = CASE WHEN ? != '' THEN ? ELSE applicability_notes END, "
                    "    chapter_label = CASE WHEN ? != '' THEN ? ELSE chapter_label END, "
                    "    chapter_order = CASE WHEN ? > 0 THEN ? ELSE chapter_order END, "
                    "    priority_tier = CASE WHEN ? != 'auto' THEN ? ELSE priority_tier END, "
                    "    exam_weight = ?, aliases_json = ?, updated_at = ? "
                    "WHERE id = ? AND notebook_id = ?",
                    (
                        node_type,
                        summary,
                        summary,
                        app_notes,
                        app_notes,
                        chapter_label,
                        chapter_label,
                        chapter_order,
                        chapter_order,
                        raw_tier,
                        raw_tier,
                        weight,
                        json.dumps(aliases, ensure_ascii=False),
                        now_iso,
                        existing_id,
                        notebook_id,
                    ),
                )
            continue

        nid = str(uuid4())
        conn.execute(
            "INSERT INTO course_concept_nodes "
            "  (id, notebook_id, title, node_type, summary, applicability_notes, "
            "   chapter_label, chapter_order, priority_tier, exam_weight, "
            "   source_refs_json, aliases_json, sort_order, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, 'active', ?, ?)",
            (
                nid,
                notebook_id,
                title,
                node_type,
                summary,
                app_notes,
                chapter_label,
                chapter_order,
                raw_tier,
                weight,
                json.dumps(aliases, ensure_ascii=False),
                base_sort + created_nodes,
                now_iso,
                now_iso,
            ),
        )
        key_to_id[key] = nid
        title_to_id[title.lower()] = nid
        created_nodes += 1

    cur_dep_rows = conn.execute(
        "SELECT from_node_id, to_node_id FROM course_concept_edges "
        "WHERE notebook_id = ? AND relation = 'depends_on'",
        (notebook_id,),
    ).fetchall()
    dep_edges = [(str(r["from_node_id"]), str(r["to_node_id"])) for r in cur_dep_rows]

    for item in raw_edges[: max_nodes * 4]:
        if not isinstance(item, dict):
            continue
        raw_from = str(item.get("from_key") or item.get("from") or "").strip()
        raw_to = str(item.get("to_key") or item.get("to") or "").strip()
        f_id = key_to_id.get(raw_from) or title_to_id.get(raw_from.lower())
        t_id = key_to_id.get(raw_to) or title_to_id.get(raw_to.lower())
        relation = str(item.get("relation") or "").strip()
        if not f_id or not t_id or f_id == t_id or relation not in ("depends_on", "contrasts_with", "extends"):
            continue
        if relation == "depends_on" and _has_depends_on_cycle(dep_edges, f_id, t_id):
            continue
        note = str(item.get("note") or "").strip()[:160]
        try:
            conn.execute(
                "INSERT INTO course_concept_edges "
                "  (id, notebook_id, from_node_id, to_node_id, relation, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (str(uuid4()), notebook_id, f_id, t_id, relation, note, now_iso),
            )
            if relation == "depends_on":
                dep_edges.append((f_id, t_id))
            created_edges += 1
        except sqlite3.IntegrityError:
            continue

    matchers = [
        (
            str(r["id"]),
            str(r["title"]),
            [str(a).strip() for a in _parse_json_list(r["aliases_json"]) if str(a).strip()],
        )
        for r in conn.execute(
            "SELECT id, title, aliases_json FROM course_concept_nodes WHERE notebook_id = ?",
            (notebook_id,),
        ).fetchall()
    ]
    unlinked = conn.execute(
        "SELECT id, topic FROM course_memory_facts WHERE notebook_id = ? AND concept_node_id IS NULL",
        (notebook_id,),
    ).fetchall()
    for uf in unlinked:
        matched_nid = _match_topic_to_concept_node(str(uf["topic"]), matchers)
        if matched_nid:
            conn.execute(
                "UPDATE course_memory_facts SET concept_node_id = ? WHERE id = ?",
                (matched_nid, str(uf["id"])),
            )

    return created_nodes, created_edges


async def generate_course_concept_graph(
    store: WorkspaceStore,
    notebook_id: str,
    *,
    replace_existing: bool = False,
    max_nodes: int = 16,
    user_prompt: str = "",
    source_ids: list[str] | None = None,
    provider_kind: ForgeProviderKind | None = None,
    provider_id: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> GenerateConceptGraphResponse:
    """On-demand AI drafting of the course prerequisite concept graph with model/effort, source filter & teacher-focus prompt."""
    clean_prompt = user_prompt.strip()
    with store.transaction(write=False) as conn:
        nb = require_notebook(conn, notebook_id)
        nb_title = str(nb["title"])
        evidence = _collect_course_curriculum_evidence(conn, notebook_id, source_ids=source_ids)
        if not evidence["filenames"] and not evidence["existing_topics"] and not clean_prompt:
            raise WorkspaceError(
                422,
                "no_course_evidence",
                "本课程尚未有已索引资料或重点说明；请先导入至少一份课件/讲义，或在上方「老师划重点」中填入考点范围后再生成。",
            )
        target = _resolve_graph_llm_target(
            conn,
            provider_kind=provider_kind,
            provider_id=provider_id,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    focus_instruction = (
        f"\n【最高优先级 · 用户 / 老师划重点要求】\n{clean_prompt}\n"
        "请严格围绕上述重点分配权重与四象限颜色：老师明确强调必考/大题的核心概念设 priority_tier='red' 且 exam_weight 设为 2.5~4.0；"
        "重要基础设 priority_tier='yellow'；零碎小题/快记公式设 priority_tier='blue'；入门/低频设 priority_tier='green'；老师说明不考的内容不要纳入（或仅保留必要前置并标 gray）。\n"
        if clean_prompt
        else (
            "\n【主动四象限分级要求（用户未额外划重点时务必由你专业判断，严禁把所有节点都标成同一个颜色或全填 auto！）】\n"
            "请结合大学该学科的典型考试规律、课件篇幅、先修枢纽度与题型特征，把生成的概念合理分散到四个象限：\n"
            "- red（重要且紧急 · 核心必考大题 / 高频重难点 / 核心推导，约占 20%~35%，exam_weight 2.4~3.6）；\n"
            "- yellow（重要不紧急 · 核心主干概念与关键先修基础，约占 30%~45%，exam_weight 1.5~2.3）；\n"
            "- blue（紧急不重要 · 零碎易忘的术语、定义、小题公式或速记规则，约占 15%~25%，exam_weight 1.0~1.4）；\n"
            "- green（不紧急不重要 · 入门概览、常识铺垫或低频辅助概念，约占 10%~20%，exam_weight 0.8~1.1）；\n"
            "- gray（拓展选读或边缘概念，按需少量标注）。\n"
        )
    )

    system_prompt = (
        "你是大学课程知识结构与备考规划专家。请依据本课程的资料目录、章节摘录、已有考点以及用户提供的重点提示，构建一张结构清晰、按章节有序的「概念先修依赖图谱」。\n"
        f"{focus_instruction}"
        "严格要求：\n"
        f"1. 生成 6 到 {max_nodes} 个核心概念节点（node_type 选 memory 记忆型 / concept 概念型 / procedure 解题流程型 / design 综合建模型）。\n"
        "2. 每个节点必须给出：\n"
        "   - chapter_label：简洁所属章节/课件名（如「第 1 章 随机过程基础」「第 3 章 伊藤积分与引理」），便于按章节顺序复习；\n"
        "   - chapter_order：正整数章节顺序（1, 2, 3...，同章相同数字）；\n"
        "   - summary：精准易懂的核心内容说明（≤120字，能让学生点开就看懂在讲什么）；\n"
        "   - applicability_notes：核心适用条件、假设前提或易混边界（≤100字）；\n"
        "   - priority_tier：务必根据上述四象限规则明确给出具体颜色（red / yellow / blue / green / gray），不要偷懒全填 auto 或全填 yellow；\n"
        "   - exam_weight（1.0~4.0）与 aliases（同义简称/常见考点名）。\n"
        "3. 有向边 relation 只能是：\n"
        "   - depends_on：from_key 依赖于前置概念 to_key（学 from_key 前必须先懂 to_key），严禁构成环！\n"
        "   - contrasts_with：两者常被混淆、适合对比辨析；\n"
        "   - extends：from_key 是 to_key 的深化或拓展。\n"
        "4. 仅输出符合 JSON Schema 的纯 JSON。"
    )
    user_payload = {
        "course_title": nb_title,
        "max_nodes": max_nodes,
        "user_exam_focus": clean_prompt,
        **evidence,
    }
    res = await call_forge_llm_with_runtime(
        target,
        system_instructions=system_prompt,
        user_prompt=json.dumps(user_payload, ensure_ascii=False),
        json_schema=_CONCEPT_GRAPH_SCHEMA,
        schema_name="course_concept_graph_draft",
        timeout_seconds=180.0,
    )
    parsed = try_parse_json_object(res.text) or {}
    raw_nodes = parsed.get("nodes") if isinstance(parsed.get("nodes"), list) else []
    raw_edges = parsed.get("edges") if isinstance(parsed.get("edges"), list) else []
    if not raw_nodes:
        raise WorkspaceError(502, "empty_graph", "模型未返回有效的概念节点，请重试。")

    with store.transaction(write=True) as conn:
        require_commit_login(res)
        require_notebook(conn, notebook_id)
        created_nodes, created_edges = _persist_drafted_graph(
            conn,
            notebook_id,
            raw_nodes,
            raw_edges,
            replace_existing=replace_existing,
            max_nodes=max_nodes,
        )
        graph = get_course_concept_graph(conn, notebook_id)

    return GenerateConceptGraphResponse(
        created_nodes=created_nodes,
        created_edges=created_edges,
        used_model=res.model,
        graph=graph,
    )


async def enrich_course_concept_nodes(
    store: WorkspaceStore,
    notebook_id: str,
    *,
    titles: list[str],
    user_prompt: str = "",
    source_ids: list[str] | None = None,
    priority_tier: PriorityTier = "auto",
    provider_kind: ForgeProviderKind | None = None,
    provider_id: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> GenerateConceptGraphResponse:
    """AI auto-complete one or a batch of user-supplied concept names using course materials and existing graph."""
    clean_titles = list(dict.fromkeys(_normalize_topic(t) for t in titles if _normalize_topic(t)))[:20]
    if not clean_titles:
        raise WorkspaceError(422, "invalid_input", "请至少输入 1 个概念名称。")

    with store.transaction(write=False) as conn:
        nb = require_notebook(conn, notebook_id)
        nb_title = str(nb["title"])
        evidence = _collect_course_curriculum_evidence(
            conn, notebook_id, source_ids=source_ids, query_titles=clean_titles
        )
        existing_nodes = [
            {
                "key": f"existing:{r['id']}",
                "title": str(r["title"]),
                "chapter_label": str(r["chapter_label"] or ""),
            }
            for r in conn.execute(
                "SELECT id, title, chapter_label FROM course_concept_nodes WHERE notebook_id = ? LIMIT 40",
                (notebook_id,),
            ).fetchall()
        ]
        target = _resolve_graph_llm_target(
            conn,
            provider_kind=provider_kind,
            provider_id=provider_id,
            model=model,
            reasoning_effort=reasoning_effort,
        )

    system_prompt = (
        "你是大学备考课程助手。学生只给出了想要复习的概念/考点名称清单（通常来自老师考前划的重点），不清楚具体细节。\n"
        "请优先结合本课已索引资料摘录与大纲（若资料中未覆盖则结合标准大学课程知识准确补充），为列表中的【每一个】概念补全：\n"
        "1. title 保持与学生给定名称一致（仅修正明显笔误）；\n"
        "2. summary（60~140字清晰核心内容介绍，包含关键公式/定义直觉，让学生点开就能看懂）；\n"
        "3. applicability_notes（适用前提、常见坑点或易混边界，≤100字）；\n"
        "4. chapter_label（所属章节名）与 chapter_order（章节顺序号）；\n"
        "5. node_type（memory/concept/procedure/design）、priority_tier（按四象限主动判断 red 必考难点 / yellow 核心主干 / blue 速记小题 / green 入门铺垫 / gray 拓展，避免无脑全标 yellow）与 exam_weight；\n"
        "6. 在 edges 中自动建立这些新概念之间、以及与 existing_nodes（直接复用其 key 如 existing:... 或准确标题）之间的 depends_on / contrasts_with / extends 关系，让新概念自然融入原有知识图谱的正确章节与先修链条，严禁构成先修环。\n"
        "仅输出符合 JSON Schema 的纯 JSON。"
    )
    user_payload = {
        "course_title": nb_title,
        "requested_concept_titles": clean_titles,
        "user_note": user_prompt.strip(),
        "existing_nodes": existing_nodes,
        **evidence,
    }
    res = await call_forge_llm_with_runtime(
        target,
        system_instructions=system_prompt,
        user_prompt=json.dumps(user_payload, ensure_ascii=False),
        json_schema=_CONCEPT_GRAPH_SCHEMA,
        schema_name="course_concept_nodes_enrich",
        timeout_seconds=150.0,
    )
    parsed = try_parse_json_object(res.text) or {}
    raw_nodes = parsed.get("nodes") if isinstance(parsed.get("nodes"), list) else []
    raw_edges = parsed.get("edges") if isinstance(parsed.get("edges"), list) else []
    if not raw_nodes:
        raise WorkspaceError(502, "empty_graph", "AI 未能补全所输入的概念，请重试。")

    with store.transaction(write=True) as conn:
        require_commit_login(res)
        require_notebook(conn, notebook_id)
        created_nodes, created_edges = _persist_drafted_graph(
            conn,
            notebook_id,
            raw_nodes,
            raw_edges,
            replace_existing=False,
            max_nodes=len(clean_titles) + 4,
            default_priority_tier=priority_tier,
            update_existing_details=True,
        )
        graph = get_course_concept_graph(conn, notebook_id)

    return GenerateConceptGraphResponse(
        created_nodes=created_nodes,
        created_edges=created_edges,
        used_model=res.model,
        graph=graph,
    )


def compute_course_chapter_progress(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Aggregate chapter-by-chapter progress from concept graph nodes for the learning profile brief."""
    graph = get_course_concept_graph(conn, notebook_id, now=now)
    if not graph.nodes:
        return []
    groups: dict[tuple[int, str], list[ConceptNodeResponse]] = {}
    for n in graph.nodes:
        label = n.chapter_label.strip() or "未分章 / 综合概念"
        order = n.chapter_order if n.chapter_label.strip() else 999
        groups.setdefault((order, label), []).append(n)
    out: list[dict[str, Any]] = []
    for (order, label), items in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        untested_cnt = sum(1 for x in items if x.radar_state == "untested")
        gap_cnt = sum(1 for x in items if x.radar_state == "gap")
        fuzzy_cnt = sum(1 for x in items if x.radar_state == "fuzzy")
        self_known_cnt = sum(1 for x in items if x.radar_state == "self_known")
        verified_cnt = sum(1 for x in items if x.radar_state == "verified")
        mastered = verified_cnt + self_known_cnt
        avg_m = sum(x.mastery_score for x in items) / max(1, len(items))
        red_cnt = sum(1 for x in items if x.effective_priority_tier == "red")
        out.append(
            {
                "chapter_label": label,
                "chapter_order": order,
                "total_nodes": len(items),
                "mastered_nodes": mastered,
                "avg_mastery": round(avg_m, 4),
                "red_count": red_cnt,
                "untested_count": untested_cnt,
                "gap_count": gap_cnt,
                "fuzzy_count": fuzzy_cnt,
                "self_known_count": self_known_cnt,
                "verified_count": verified_cnt,
            }
        )
    return out


def _build_node_actions(node: ConceptNodeResponse, *, pace: StudyPathPace) -> list[PathActionRecommendation]:
    actions: list[PathActionRecommendation] = []
    if node.node_type == "memory":
        actions.append(
            PathActionRecommendation(
                kind="flashcards",
                label=f"刷到期闪卡（{node.due_flashcard_count}）" if node.due_flashcard_count > 0 else "刷记忆闪卡",
                topic=node.title,
            )
        )
        actions.append(
            PathActionRecommendation(
                kind="micro_quiz",
                label="5 题填空快测",
                topic=node.title,
            )
        )
    elif node.node_type == "concept":
        if pace == "probe_first":
            actions.append(
                PathActionRecommendation(
                    kind="feynman_chat",
                    label="先测：费曼复述快检",
                    topic=node.title,
                    prompt_hint=f"请对我进行「{node.title}」的费曼复述快检：先让我用自己的话解释核心定义与适用边界，不要直接给答案，等我回复后再指出漏洞并追问 1 个易混反例。",
                )
            )
        actions.append(
            PathActionRecommendation(
                kind="explain_chat",
                label="概念精讲",
                topic=node.title,
                prompt_hint=f"请结合本课资料，系统精讲「{node.title}」的核心直觉、严格前提条件以及常见易混边界。",
            )
        )
        if pace == "teach_first":
            actions.append(
                PathActionRecommendation(
                    kind="feynman_chat",
                    label="费曼复述检验",
                    topic=node.title,
                    prompt_hint=f"我刚复习完「{node.title}」，请用费曼快检模式考我：让我用自己的话复述并判断适用边界。",
                )
            )
    else:
        if node.mistake_count > 0:
            actions.append(
                PathActionRecommendation(
                    kind="mistake_retry",
                    label=f"重练关联错题（{node.mistake_count}）",
                    topic=node.title,
                )
            )
        actions.append(
            PathActionRecommendation(
                kind="micro_quiz",
                label="5 题定向微测验",
                topic=node.title,
            )
        )
        actions.append(
            PathActionRecommendation(
                kind="explain_chat",
                label="解题步骤精讲",
                topic=node.title,
                prompt_hint=f"请结合本课资料，梳理「{node.title}」的标准解题流程、易错关键步和 1 道典型例题。",
            )
        )
    return actions


def _topological_order(nodes: list[ConceptNodeResponse]) -> list[ConceptNodeResponse]:
    """Topological sort where prerequisite (to_node_id in depends_on) comes BEFORE dependent (from_node_id)."""
    by_id = {n.id: n for n in nodes}
    in_degree: dict[str, int] = {n.id: 0 for n in nodes}
    dependents: dict[str, list[str]] = {n.id: [] for n in nodes}
    for n in nodes:
        for pre_id in n.prerequisite_ids:
            if pre_id in by_id and pre_id != n.id:
                dependents[pre_id].append(n.id)
                in_degree[n.id] += 1

    ready = sorted(
        [nid for nid, deg in in_degree.items() if deg == 0],
        key=lambda nid: (by_id[nid].chapter_order, by_id[nid].sort_order, by_id[nid].title),
    )
    queue: deque[str] = deque(ready)
    ordered: list[ConceptNodeResponse] = []
    seen: set[str] = set()
    while queue:
        cur = queue.popleft()
        if cur in seen:
            continue
        seen.add(cur)
        ordered.append(by_id[cur])
        next_ready: list[str] = []
        for dep in dependents[cur]:
            in_degree[dep] -= 1
            if in_degree[dep] == 0:
                next_ready.append(dep)
        for nxt in sorted(next_ready, key=lambda nid: (by_id[nid].chapter_order, by_id[nid].sort_order, by_id[nid].title)):
            queue.append(nxt)
    for n in nodes:
        if n.id not in seen:
            ordered.append(n)
    return ordered


def compute_adaptive_study_path(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    now: datetime | None = None,
) -> StudyPathResponse:
    ref_now = now or datetime.now(timezone.utc)
    nb = require_notebook(conn, notebook_id)
    nb_title = str(nb["title"])
    exam_date = str(nb["exam_date"] or "") if "exam_date" in nb.keys() else ""
    days_left = days_until_exam_date(exam_date, now=ref_now)

    cfg_row = conn.execute(
        "SELECT mode, pace, view_layout, daily_target_nodes, skipped_node_ids_json, "
        "       completed_node_ids_json, deferred_node_ids_json, updated_at "
        "FROM course_study_paths WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchone()

    mode: StudyPathMode = str(cfg_row["mode"]) if cfg_row else "sprint"  # type: ignore[assignment]
    pace: StudyPathPace = str(cfg_row["pace"]) if cfg_row else "probe_first"  # type: ignore[assignment]
    view_layout: StudyPathViewLayout = (
        str(cfg_row["view_layout"]) if cfg_row and cfg_row["view_layout"] else "list"
    )  # type: ignore[assignment]
    daily_target = int(cfg_row["daily_target_nodes"]) if cfg_row else 3
    skipped_ids = set(str(x) for x in _parse_json_list(cfg_row["skipped_node_ids_json"])) if cfg_row else set()
    completed_ids = set(str(x) for x in _parse_json_list(cfg_row["completed_node_ids_json"])) if cfg_row else set()
    deferred_ids = set(str(x) for x in _parse_json_list(cfg_row["deferred_node_ids_json"])) if cfg_row else set()
    updated_at = str(cfg_row["updated_at"]) if cfg_row and cfg_row["updated_at"] else None

    graph = get_course_concept_graph(conn, notebook_id, now=ref_now)
    nodes = graph.nodes
    by_id = {n.id: n for n in nodes}

    dependent_count: dict[str, int] = {n.id: 0 for n in nodes}
    for n in nodes:
        for pre_id in n.prerequisite_ids:
            if pre_id in dependent_count:
                dependent_count[pre_id] += 1

    if days_left is not None and days_left <= 7:
        urgency = 1.6
    elif days_left is not None and days_left <= 21:
        urgency = 1.3
    elif days_left is not None and days_left <= 45:
        urgency = 1.1
    else:
        urgency = 1.0

    alerts_by_node: dict[str, PrerequisiteAlert] = {}
    all_alerts: list[PrerequisiteAlert] = []
    for n in nodes:
        if n.status == "skipped" or n.id in skipped_ids:
            continue
        is_struggling = (
            n.radar_state == "gap"
            or n.mistake_count > 0
            or len(n.active_blind_spots) > 0
            or (n.attempt_count > 0 and n.mastery_score < 0.65)
        )
        if not is_struggling:
            continue
        weak_prereqs = [
            by_id[pid]
            for pid in n.prerequisite_ids
            if pid in by_id and by_id[pid].radar_state not in ("verified", "self_known") and by_id[pid].status != "mastered"
        ]
        if weak_prereqs:
            radar_rank = {"gap": 0, "fuzzy": 1, "untested": 2}
            weak_prereqs.sort(key=lambda p: (radar_rank.get(p.radar_state, 2), p.mastery_score, -p.mistake_count))
            w = weak_prereqs[0]
            if w.radar_state == "untested":
                alert_msg = f"「{n.title}」已暴露薄弱/疑点，其前置概念「{w.title}」尚未排查，建议先花几分钟确认前置基础再回来攻克。"
            elif w.radar_state == "gap":
                alert_msg = f"「{n.title}」存在薄弱或错题，其前置概念「{w.title}」同样存在漏洞（{w.radar_evidence}），建议先补前置再回来攻克。"
            else:
                alert_msg = f"「{n.title}」存在薄弱或错题，其前置概念「{w.title}」仍待巩固（{w.radar_evidence}），建议先巩固前置再回来攻克。"
            alert = PrerequisiteAlert(
                node_id=n.id,
                node_title=n.title,
                prerequisite_id=w.id,
                prerequisite_title=w.title,
                prerequisite_mastery=w.mastery_score,
                message=alert_msg,
            )
            alerts_by_node[n.id] = alert
            all_alerts.append(alert)

    _TIER_BONUS: dict[str, float] = {"red": 2.4, "yellow": 1.3, "blue": 0.9, "green": -0.6, "gray": -1.0}
    _RADAR_GAP_WEIGHT: dict[str, float] = {
        "gap": 1.15,
        "fuzzy": 0.85,
        "untested": 0.65,
        "self_known": 0.15,
        "verified": 0.05,
    }

    def _priority(n: ConceptNodeResponse) -> float:
        gap = _RADAR_GAP_WEIGHT.get(n.radar_state, 0.65)
        prereq_boost = 0.25 * dependent_count.get(n.id, 0)
        pinned_boost = 0.6 if any(f.status == "pinned" for f in n.active_blind_spots) else 0.0
        blind_boost = 0.25 * len(n.active_blind_spots)
        mistake_boost = 0.2 * min(4, n.mistake_count)
        tier_boost = _TIER_BONUS.get(n.effective_priority_tier, 0.0)
        return round(
            max(0.0, urgency * n.exam_weight * gap + prereq_boost + pinned_boost + blind_boost + mistake_boost + tier_boost),
            3,
        )

    if mode == "chapter":
        ordered_nodes = sorted(
            nodes,
            key=lambda n: (n.chapter_order if n.chapter_label else 999, n.chapter_label, n.sort_order, n.title),
        )
    elif mode == "mastery":
        ordered_nodes = _topological_order(nodes)
    else:
        base_scores = {n.id: _priority(n) for n in nodes}
        for alert in all_alerts:
            base_scores[alert.prerequisite_id] = max(
                base_scores.get(alert.prerequisite_id, 0.0),
                base_scores.get(alert.node_id, 0.0) + 0.35,
            )
        ordered_nodes = sorted(nodes, key=lambda n: (-base_scores[n.id], n.chapter_order, n.sort_order, n.title))

    steps: list[StudyPathStep] = []
    today_assigned = 0
    mastered_count = 0

    for n in ordered_nodes:
        score = _priority(n)
        is_mastered = (
            n.radar_state in ("verified", "self_known")
            or (n.status == "mastered" and n.radar_state != "gap")
            or (n.id in completed_ids and n.radar_state != "gap")
        )
        if is_mastered:
            mastered_count += 1
            stage: Literal["today", "upcoming", "completed", "skipped", "deferred"] = "completed"
            reason = (
                f"实测稳固（{n.radar_evidence}）"
                if n.radar_state == "verified"
                else "自评已会（已从重点队列降噪，考前可按需抽查）"
            )
        elif n.status == "skipped" or n.id in skipped_ids:
            stage = "skipped"
            reason = "已手动跳过"
        elif n.id in deferred_ids:
            stage = "deferred"
            reason = "已延后至后续复习"
        elif today_assigned < daily_target:
            stage = "today"
            today_assigned += 1
            reasons: list[str] = []
            if any(a.prerequisite_id == n.id for a in all_alerts):
                reasons.append("薄弱点的关键前置基础")
            if n.effective_priority_tier == "red":
                reasons.append("重要且紧急")
            elif n.effective_priority_tier == "yellow":
                reasons.append("核心重点")
            if any(f.status == "pinned" for f in n.active_blind_spots):
                reasons.append("含置顶强化盲区")
            elif n.active_blind_spots:
                reasons.append(f"含 {len(n.active_blind_spots)} 条未攻克盲区")
            if n.mistake_count > 0:
                reasons.append(f"{n.mistake_count} 道活跃错题")
            if mode == "chapter" and n.chapter_label:
                reasons.append(f"按章节推进 · {n.chapter_label}")
            elif mode == "mastery":
                reasons.append("按先修拓扑顺序推进")
            reason = " · ".join(reasons[:3]) or "建议今日推进"
        else:
            stage = "upcoming"
            reason = f"排在后续队列{(' · ' + n.chapter_label) if n.chapter_label else ''}"

        steps.append(
            StudyPathStep(
                node_id=n.id,
                title=n.title,
                node_type=n.node_type,
                summary=n.summary,
                applicability_notes=n.applicability_notes,
                chapter_label=n.chapter_label,
                chapter_order=n.chapter_order,
                priority_tier=n.priority_tier,
                effective_priority_tier=n.effective_priority_tier,
                priority_score=score,
                self_assessment=n.self_assessment,
                radar_state=n.radar_state,
                radar_evidence=n.radar_evidence,
                mastery_score=n.mastery_score,
                attempt_count=n.attempt_count,
                mistake_count=n.mistake_count,
                due_flashcard_count=n.due_flashcard_count,
                blind_spot_count=len(n.active_blind_spots),
                reason=reason,
                stage=stage,
                prerequisite_alert=alerts_by_node.get(n.id),
                actions=_build_node_actions(n, pace=pace),
            )
        )

    return StudyPathResponse(
        notebook_id=notebook_id,
        notebook_title=nb_title,
        exam_date=exam_date,
        days_until_exam=days_left,
        mode=mode,
        pace=pace,
        view_layout=view_layout,
        daily_target_nodes=daily_target,
        total_nodes=len(nodes),
        mastered_nodes=mastered_count,
        prerequisite_alerts=all_alerts,
        steps=steps,
        updated_at=updated_at,
    )


# ---------------------------------------------------------------------------
# FastAPI Router (Concept Graph, AI Enrich & Adaptive Study Path)
# ---------------------------------------------------------------------------

router = APIRouter(tags=["concept-graph-and-study-path"])


@router.get(
    "/notebooks/{notebook_id}/concept-graph",
    response_model=ConceptGraphResponse,
)
def get_concept_graph_route(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> ConceptGraphResponse:
    with store.transaction(write=False) as conn:
        return get_course_concept_graph(conn, str(notebook_id))


@router.post(
    "/notebooks/{notebook_id}/concept-graph/generate",
    response_model=GenerateConceptGraphResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def generate_concept_graph_route(
    notebook_id: UUID,
    payload: GenerateConceptGraphPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> GenerateConceptGraphResponse:
    return await generate_course_concept_graph(
        store,
        str(notebook_id),
        replace_existing=payload.replace_existing,
        max_nodes=payload.max_nodes,
        user_prompt=payload.user_prompt,
        source_ids=payload.source_ids,
        provider_kind=payload.provider_kind,
        provider_id=payload.provider_id,
        model=payload.model,
        reasoning_effort=payload.reasoning_effort,
    )


@router.post(
    "/notebooks/{notebook_id}/concept-graph/enrich-nodes",
    response_model=GenerateConceptGraphResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def enrich_concept_nodes_route(
    notebook_id: UUID,
    payload: EnrichConceptNodesPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> GenerateConceptGraphResponse:
    return await enrich_course_concept_nodes(
        store,
        str(notebook_id),
        titles=payload.titles,
        user_prompt=payload.user_prompt,
        source_ids=payload.source_ids,
        priority_tier=payload.priority_tier,
        provider_kind=payload.provider_kind,
        provider_id=payload.provider_id,
        model=payload.model,
        reasoning_effort=payload.reasoning_effort,
    )


@router.post(
    "/notebooks/{notebook_id}/concept-graph/nodes",
    response_model=ConceptNodeResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def create_concept_node_route(
    notebook_id: UUID,
    payload: CreateConceptNodePayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> ConceptNodeResponse:
    nb_id = str(notebook_id)
    now_iso = utc_now()
    title = _normalize_topic(payload.title)
    if not title:
        raise WorkspaceError(422, "invalid_input", "概念节点名称不能为空。")

    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        prerequisite_id = str(payload.prerequisite_id) if payload.prerequisite_id else None
        if prerequisite_id and not conn.execute(
            "SELECT 1 FROM course_concept_nodes WHERE notebook_id = ? AND id = ?",
            (nb_id, prerequisite_id),
        ).fetchone():
            raise WorkspaceError(409, "prerequisite_unavailable", "所选先修概念已不可用，请重新选择。")
        cnt_row = conn.execute(
            "SELECT COUNT(*) FROM course_concept_nodes WHERE notebook_id = ?",
            (nb_id,),
        ).fetchone()
        sort_order = int(cnt_row[0]) if cnt_row else 0
        nid = str(uuid4())
        aliases = [str(a).strip()[:60] for a in payload.aliases if str(a).strip()]
        conn.execute(
            "INSERT INTO course_concept_nodes "
            "  (id, notebook_id, title, node_type, summary, applicability_notes, "
            "   chapter_label, chapter_order, priority_tier, exam_weight, "
            "   source_refs_json, aliases_json, sort_order, status, self_assessment, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, 'active', ?, ?, ?)",
            (
                nid,
                nb_id,
                title,
                payload.node_type,
                payload.summary.strip(),
                payload.applicability_notes.strip(),
                payload.chapter_label.strip(),
                payload.chapter_order,
                payload.priority_tier,
                payload.exam_weight,
                json.dumps(aliases, ensure_ascii=False),
                sort_order,
                payload.self_assessment,
                now_iso,
                now_iso,
            ),
        )
        if prerequisite_id:
            # This node is new and has no incoming edges. Its first dependency cannot form a cycle.
            conn.execute(
                "INSERT INTO course_concept_edges "
                "(id, notebook_id, from_node_id, to_node_id, relation, note, created_at) "
                "VALUES (?, ?, ?, ?, 'depends_on', '', ?)",
                (str(uuid4()), nb_id, nid, prerequisite_id, now_iso),
            )
        graph = get_course_concept_graph(conn, nb_id)
        return next(n for n in graph.nodes if n.id == nid)


@router.patch(
    "/notebooks/{notebook_id}/concept-graph/nodes/{node_id}",
    response_model=ConceptNodeResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def patch_concept_node_route(
    notebook_id: UUID,
    node_id: UUID,
    payload: PatchConceptNodePayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> ConceptNodeResponse:
    nb_id = str(notebook_id)
    nid = str(node_id)
    now_iso = utc_now()
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        row = conn.execute(
            "SELECT * FROM course_concept_nodes WHERE id = ? AND notebook_id = ?",
            (nid, nb_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "not_found", "未找到对应的概念节点。")

        next_title = _normalize_topic(payload.title) if payload.title is not None else str(row["title"])
        next_type = payload.node_type if payload.node_type is not None else str(row["node_type"])
        next_summary = payload.summary.strip() if payload.summary is not None else str(row["summary"])
        next_app = (
            payload.applicability_notes.strip()
            if payload.applicability_notes is not None
            else str(row["applicability_notes"])
        )
        next_ch_label = (
            payload.chapter_label.strip()
            if payload.chapter_label is not None
            else str(row["chapter_label"] or "")
        )
        next_ch_order = (
            payload.chapter_order
            if payload.chapter_order is not None
            else int(row["chapter_order"] or 0)
        )
        next_priority = (
            payload.priority_tier
            if payload.priority_tier is not None
            else str(row["priority_tier"] or "auto")
        )
        next_weight = payload.exam_weight if payload.exam_weight is not None else float(row["exam_weight"])
        next_aliases = (
            json.dumps([str(a).strip()[:60] for a in payload.aliases if str(a).strip()], ensure_ascii=False)
            if payload.aliases is not None
            else str(row["aliases_json"])
        )
        next_self_assess = (
            payload.self_assessment
            if payload.self_assessment is not None
            else str(row["self_assessment"] or "unknown")
        )
        next_status = payload.status if payload.status is not None else str(row["status"])
        if payload.self_assessment is not None and payload.status is None:
            if payload.self_assessment in ("weak", "fuzzy", "unknown") and next_status == "mastered":
                next_status = "active"
            elif payload.self_assessment == "confident" and next_status == "skipped":
                next_status = "active"
        conn.execute(
            "UPDATE course_concept_nodes "
            "SET title = ?, node_type = ?, summary = ?, applicability_notes = ?, "
            "    chapter_label = ?, chapter_order = ?, priority_tier = ?, "
            "    exam_weight = ?, aliases_json = ?, status = ?, self_assessment = ?, updated_at = ? "
            "WHERE id = ? AND notebook_id = ?",
            (
                next_title,
                next_type,
                next_summary,
                next_app,
                next_ch_label,
                next_ch_order,
                next_priority,
                next_weight,
                next_aliases,
                next_status,
                next_self_assess,
                now_iso,
                nid,
                nb_id,
            ),
        )
        graph = get_course_concept_graph(conn, nb_id)
        return next(n for n in graph.nodes if n.id == nid)


@router.delete(
    "/notebooks/{notebook_id}/concept-graph/nodes/{node_id}",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def delete_concept_node_route(
    notebook_id: UUID,
    node_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> None:
    nb_id = str(notebook_id)
    nid = str(node_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        cur = conn.execute(
            "DELETE FROM course_concept_nodes WHERE id = ? AND notebook_id = ?",
            (nid, nb_id),
        )
        if cur.rowcount == 0:
            raise WorkspaceError(404, "not_found", "未找到对应的概念节点。")


@router.post(
    "/notebooks/{notebook_id}/concept-graph/edges",
    response_model=ConceptEdgeResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def create_concept_edge_route(
    notebook_id: UUID,
    payload: CreateConceptEdgePayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> ConceptEdgeResponse:
    nb_id = str(notebook_id)
    f_id = str(payload.from_node_id)
    t_id = str(payload.to_node_id)
    if f_id == t_id:
        raise WorkspaceError(422, "invalid_edge", "概念节点不能指向自身。")

    now_iso = utc_now()
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        owned = conn.execute(
            "SELECT id FROM course_concept_nodes WHERE notebook_id = ? AND id IN (?, ?)",
            (nb_id, f_id, t_id),
        ).fetchall()
        if len(owned) != 2:
            raise WorkspaceError(404, "not_found", "连线两端的概念节点必须属于当前课程。")

        if payload.relation == "depends_on":
            cur_deps = [
                (str(r["from_node_id"]), str(r["to_node_id"]))
                for r in conn.execute(
                    "SELECT from_node_id, to_node_id FROM course_concept_edges "
                    "WHERE notebook_id = ? AND relation = 'depends_on'",
                    (nb_id,),
                ).fetchall()
            ]
            if _has_depends_on_cycle(cur_deps, f_id, t_id):
                raise WorkspaceError(422, "cycle_detected", "该先修依赖会形成循环依赖，无法添加。")

        eid = str(uuid4())
        try:
            conn.execute(
                "INSERT INTO course_concept_edges "
                "  (id, notebook_id, from_node_id, to_node_id, relation, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (eid, nb_id, f_id, t_id, payload.relation, payload.note.strip(), now_iso),
            )
        except sqlite3.IntegrityError as exc:
            raise WorkspaceError(409, "edge_exists", "这两个概念之间已存在相同类型的关系连线。") from exc
        return ConceptEdgeResponse(
            id=eid,
            notebook_id=nb_id,
            from_node_id=f_id,
            to_node_id=t_id,
            relation=payload.relation,
            note=payload.note.strip(),
            created_at=now_iso,
        )


@router.delete(
    "/notebooks/{notebook_id}/concept-graph/edges/{edge_id}",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def delete_concept_edge_route(
    notebook_id: UUID,
    edge_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> None:
    nb_id = str(notebook_id)
    eid = str(edge_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        cur = conn.execute(
            "DELETE FROM course_concept_edges WHERE id = ? AND notebook_id = ?",
            (eid, nb_id),
        )
        if cur.rowcount == 0:
            raise WorkspaceError(404, "not_found", "未找到对应的概念关系边。")


@router.get(
    "/notebooks/{notebook_id}/study-path",
    response_model=StudyPathResponse,
)
def get_study_path_route(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> StudyPathResponse:
    with store.transaction(write=False) as conn:
        return compute_adaptive_study_path(conn, str(notebook_id))


@router.put(
    "/notebooks/{notebook_id}/study-path",
    response_model=StudyPathResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def update_study_path_route(
    notebook_id: UUID,
    payload: UpdateStudyPathPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> StudyPathResponse:
    nb_id = str(notebook_id)
    now_iso = utc_now()
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        existing = conn.execute(
            "SELECT mode, pace, view_layout, daily_target_nodes, skipped_node_ids_json, "
            "       completed_node_ids_json, deferred_node_ids_json "
            "FROM course_study_paths WHERE notebook_id = ?",
            (nb_id,),
        ).fetchone()
        mode = payload.mode or (str(existing["mode"]) if existing else "sprint")
        pace = payload.pace or (str(existing["pace"]) if existing else "probe_first")
        view_layout = payload.view_layout or (
            str(existing["view_layout"]) if existing and existing["view_layout"] else "list"
        )
        daily = payload.daily_target_nodes or (int(existing["daily_target_nodes"]) if existing else 3)
        skipped = set(str(x) for x in _parse_json_list(existing["skipped_node_ids_json"])) if existing else set()
        completed = set(str(x) for x in _parse_json_list(existing["completed_node_ids_json"])) if existing else set()
        deferred = set(str(x) for x in _parse_json_list(existing["deferred_node_ids_json"])) if existing else set()

        if payload.node_action and payload.node_id:
            nid = str(payload.node_id)
            exists = conn.execute(
                "SELECT 1 FROM course_concept_nodes WHERE id = ? AND notebook_id = ?",
                (nid, nb_id),
            ).fetchone()
            if exists is None:
                raise WorkspaceError(404, "not_found", "未找到对应的概念节点。")
            skipped.discard(nid)
            completed.discard(nid)
            deferred.discard(nid)
            if payload.node_action == "complete":
                completed.add(nid)
                conn.execute(
                    "UPDATE course_concept_nodes SET status = 'mastered', self_assessment = 'confident', updated_at = ? WHERE id = ?",
                    (now_iso, nid),
                )
            elif payload.node_action == "skip":
                skipped.add(nid)
                conn.execute(
                    "UPDATE course_concept_nodes SET status = 'skipped', updated_at = ? WHERE id = ?",
                    (now_iso, nid),
                )
            elif payload.node_action == "defer":
                deferred.add(nid)
                conn.execute(
                    "UPDATE course_concept_nodes SET status = 'active', updated_at = ? WHERE id = ?",
                    (now_iso, nid),
                )
            elif payload.node_action == "reset":
                conn.execute(
                    "UPDATE course_concept_nodes SET status = 'active', self_assessment = 'unknown', updated_at = ? WHERE id = ?",
                    (now_iso, nid),
                )

        conn.execute(
            "INSERT INTO course_study_paths "
            "  (notebook_id, mode, pace, view_layout, daily_target_nodes, skipped_node_ids_json, "
            "   completed_node_ids_json, deferred_node_ids_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(notebook_id) DO UPDATE SET "
            "  mode = excluded.mode, "
            "  pace = excluded.pace, "
            "  view_layout = excluded.view_layout, "
            "  daily_target_nodes = excluded.daily_target_nodes, "
            "  skipped_node_ids_json = excluded.skipped_node_ids_json, "
            "  completed_node_ids_json = excluded.completed_node_ids_json, "
            "  deferred_node_ids_json = excluded.deferred_node_ids_json, "
            "  updated_at = excluded.updated_at",
            (
                nb_id,
                mode,
                pace,
                view_layout,
                daily,
                json.dumps(sorted(skipped), ensure_ascii=False),
                json.dumps(sorted(completed), ensure_ascii=False),
                json.dumps(sorted(deferred), ensure_ascii=False),
                now_iso,
            ),
        )
        return compute_adaptive_study_path(conn, nb_id)
