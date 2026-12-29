"""V2-5 Three-tier transparent course learning profile (L1/L2/L3), mastery scoring, and blind-spot extraction."""

from __future__ import annotations

import asyncio
import hashlib
from contextvars import copy_context
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from typing import Any, Callable, Literal, NamedTuple
from uuid import UUID, uuid4
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from .. import subscription
from .common import WorkspaceError, get_workspace, require_notebook, utc_now, verify_workspace_action
from .db import WorkspaceManager, WorkspaceStore
from .forge.llm_bridge import (
    ForgeRuntimeTarget,
    _select_chat_model,
    call_forge_llm_with_runtime,
    try_parse_json_object,
)
from .knowledge.retrieval import extract_char_ngrams
from .preferences import (
    load_global_learning_settings,
    memory_window_start,
    resolve_effective_learning_profile,
)
from .providers.public_network import model_dispatch_check
from .providers.registry import PRESET_BY_ID, get_codex_slot_model, resolve_slot_runtime
from .skills import auto_match_notebook_discipline

logger = logging.getLogger(__name__)

# Recency weights from oldest to newest (DeepTutor mastery.py inspired)
MASTERY_RECENCY_WEIGHTS: tuple[float, ...] = (0.5, 0.7, 0.85, 0.95, 1.0)
MASTERY_LOW_SAMPLE_CAPS: dict[int, float] = {1: 0.50, 2: 0.80}

AUTO_EXTRACT_MIN_TURNS = 4
MAX_FACT_CHARS = 240
MAX_ACTIVE_FACTS_PER_COURSE = 80
FACT_DEDUP_SIMILARITY = 0.62

# Anti-hallucination absolutist word guardrails (softened deterministically)
_ABSOLUTIST_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"彻底掌握|完全掌握|百分百掌握"), "当前表现较稳"),
    (re.compile(r"彻底理解|完全理解"), "目前理解较清晰"),
    (re.compile(r"一窍不通|完全不懂|毫无头绪"), "目前仍有明显薄弱点"),
    (re.compile(r"总是|每次都|必然|绝对会"), "近期多次"),
    (re.compile(r"从不|绝对不|完全没有"), "近期较少"),
)

_WHITESPACE_RE = re.compile(r"\s+")
_EXTRACT_LOCK_GUARD = threading.Lock()
# Both manual and automatic extractions reserve the course until the result is committed.
# The value is the latest automatic wakeup received while the course was busy.
_CourseKey = tuple[Path, str]
_EXTRACT_INFLIGHT: dict[_CourseKey, Callable[[], None] | None] = {}


class _Approval(NamedTuple):
    token: str
    recipient: str
    content: str


# One unused preview per course. No source text survives a request.
_PREVIEWS: WeakKeyDictionary[WorkspaceStore, dict[str, _Approval]] = WeakKeyDictionary()

FactKind = Literal["blind_spot", "misconception", "boundary_gap", "strength"]
FactStatus = Literal["pinned", "active", "resolved"]
RefKind = Literal["conversation", "message", "mistake", "quiz", "flashcard", "manual"]
RadarState = Literal["untested", "gap", "fuzzy", "self_known", "verified"]
SelfAssessment = Literal["unknown", "weak", "fuzzy", "confident"]


class MemoryFactRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: RefKind
    id: str
    label: str = ""


class CourseMemoryFactResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    topic: str
    fact_text: str
    fact_kind: FactKind
    status: FactStatus
    confidence: float
    evidence_count: int
    refs: list[MemoryFactRef]
    concept_node_id: str | None = None
    user_edited: bool = False
    days_ago: int = 0
    last_reinforced_at: str | None = None
    created_at: str
    updated_at: str


class TopicMasteryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str
    mastery_score: float
    attempt_count: int
    correct_count: int
    mistake_count: int
    due_flashcard_count: int
    top_reasons: list[str]
    days_ago: int | None = None
    concept_node_id: str | None = None
    is_capped: bool = False
    radar_state: RadarState = "untested"
    radar_evidence: str = "未检测"


class CourseProfileSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notebook_id: str
    summary_markdown: str
    user_locked: bool
    last_extracted_at: str | None = None
    last_extracted_turn_count: int = 0
    updated_at: str | None = None


class ChapterProgressItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_label: str
    chapter_order: int = 0
    total_nodes: int = 0
    mastered_nodes: int = 0
    avg_mastery: float = 0.0
    red_count: int = 0
    untested_count: int = 0
    gap_count: int = 0
    fuzzy_count: int = 0
    self_known_count: int = 0
    verified_count: int = 0


class CourseLearningProfileResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notebook_id: str
    notebook_title: str
    exam_date: str = ""
    days_until_exam: int | None = None
    summary: CourseProfileSummaryResponse
    facts: list[CourseMemoryFactResponse]
    topic_masteries: list[TopicMasteryItem]
    chapter_progress: list[ChapterProgressItem] = Field(default_factory=list)
    pending_new_turns: int = 0
    auto_extract_eligible: bool = True
    auto_extract_skip_reason: str = ""
    deliberate_memory_guidance: bool = False
    memory_enabled: bool = True
    memory_auto_extract_enabled: bool = True
    global_background_notes: str = ""


class CreateMemoryFactPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: StrictStr = Field(min_length=1, max_length=80)
    fact_text: StrictStr = Field(min_length=2, max_length=MAX_FACT_CHARS)
    fact_kind: FactKind = "blind_spot"
    status: FactStatus = "pinned"
    concept_node_id: StrictStr | None = None


class PatchMemoryFactPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: StrictStr | None = Field(default=None, min_length=1, max_length=80)
    fact_text: StrictStr | None = Field(default=None, min_length=2, max_length=MAX_FACT_CHARS)
    fact_kind: FactKind | None = None
    status: FactStatus | None = None
    concept_node_id: StrictStr | None = None


class UpdateProfileSummaryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary_markdown: StrictStr = Field(max_length=2400)
    base_updated_at: StrictStr | None = Field(default=None, max_length=64)
    user_locked: StrictBool = True


class ExtractLearningProfileResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extracted_count: int
    merged_count: int
    resolved_count: int
    skipped_reason: str = ""
    used_model: str = ""
    profile: CourseLearningProfileResponse


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        try:
            dt = datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def days_since_iso(value: str | None, *, now: datetime | None = None) -> int | None:
    dt = _parse_iso_datetime(value)
    if dt is None:
        return None
    ref = now or datetime.now(timezone.utc)
    delta = (ref - dt).total_seconds()
    if delta <= 0:
        return 0
    return int(delta // 86400)


def days_until_exam_date(exam_date: str | None, *, now: datetime | None = None) -> int | None:
    if not exam_date or not exam_date.strip():
        return None
    raw = exam_date.strip()[:10]
    try:
        target = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None
    today = (now or datetime.now(timezone.utc)).date()
    return (target - today).days


def _normalized_event_ts_key(ts: str | None) -> tuple[int, str]:
    dt = _parse_iso_datetime(ts)
    if dt is not None:
        return (1, dt.astimezone(timezone.utc).isoformat())
    return (0, str(ts or "").strip())


def compute_timestamped_mastery(events: list[tuple[str, bool]]) -> tuple[float, bool]:
    """Compute recency-weighted mastery invariant to ordering within identical timestamps.

    Events with the same timestamp share the average recency weight of the trailing
    slots they occupy, so simultaneous submissions (e.g. batch mock-quiz answers)
    produce identical scores regardless of row/UUID ordering. Distinct timestamps
    produce the exact same result as ``compute_mastery``.
    """
    n = len(events)
    if n == 0:
        return 0.0, False

    grouped: dict[tuple[int, str], list[int]] = {}
    for ts, ok in events:
        key = _normalized_event_ts_key(ts)
        entry = grouped.get(key)
        if entry is None:
            grouped[key] = [1, 1 if ok else 0]
        else:
            entry[0] += 1
            if ok:
                entry[1] += 1

    ordered = sorted(grouped.items(), key=lambda kv: kv[0])
    window_size = min(n, len(MASTERY_RECENCY_WEIGHTS))
    weights = MASTERY_RECENCY_WEIGHTS[-window_size:]
    cursor = window_size
    weighted_sum = 0.0
    total_weight = 0.0

    for _, (cnt, correct_cnt) in reversed(ordered):
        if cursor <= 0:
            break
        take = min(cursor, cnt)
        group_weight = sum(weights[cursor - take : cursor])
        weighted_sum += group_weight * (correct_cnt / cnt)
        total_weight += group_weight
        cursor -= take

    raw_score = weighted_sum / total_weight if total_weight > 0 else 0.0
    cap = MASTERY_LOW_SAMPLE_CAPS.get(n)
    if cap is not None and raw_score > cap:
        return round(cap, 4), True
    return round(max(0.0, min(1.0, raw_score)), 4), False


def compute_mastery(outcomes: list[bool]) -> tuple[float, bool]:
    """Compute recency-weighted mastery score with low-sample confidence capping.

    - outcomes: chronological list of booleans (oldest -> newest).
    - Low-sample cap: 1 observation <= 0.50, 2 observations <= 0.80.
    Returns (score_in_0_1, is_capped).
    """
    n = len(outcomes)
    if n == 0:
        return 0.0, False
    recent = outcomes[-len(MASTERY_RECENCY_WEIGHTS):]
    weights = MASTERY_RECENCY_WEIGHTS[-len(recent):]
    weighted_sum = sum(w for ok, w in zip(recent, weights, strict=True) if ok)
    total_weight = sum(weights)
    raw_score = weighted_sum / total_weight if total_weight > 0 else 0.0
    cap = MASTERY_LOW_SAMPLE_CAPS.get(n)
    if cap is not None and raw_score > cap:
        return round(cap, 4), True
    return round(max(0.0, min(1.0, raw_score)), 4), False


def resolve_concept_radar_state(
    *,
    self_assessment: str = "unknown",
    status: str = "active",
    mastery_score: float = 0.0,
    attempt_count: int = 0,
    mistake_count: int = 0,
    due_flashcard_count: int = 0,
    active_blind_spots: list[CourseMemoryFactResponse] | None = None,
    days_ago: int | None = None,
) -> tuple[RadarState, str]:
    """Resolve the honest 5-state learning radar state and human-readable evidence string.

    Separates 'untested (unknown)' from 'gap (real negative signal)', and distinguishes
    'self_known' (user self-report) from 'verified' (multi-attempt empirical evidence).
    """
    neg_spots = [
        f
        for f in (active_blind_spots or [])
        if f.status != "resolved" and f.fact_kind != "strength"
    ]
    is_weak_attempts = (
        (attempt_count == 1 and mastery_score < 0.50)
        or (attempt_count >= 2 and mastery_score < 0.60)
    )
    has_hard_gap = mistake_count > 0 or len(neg_spots) > 0 or is_weak_attempts
    if has_hard_gap or self_assessment == "weak":
        signals: list[str] = []
        if mistake_count > 0:
            signals.append(f"{mistake_count} 错题")
        if neg_spots:
            chat_spot_cnt = sum(
                1
                for f in neg_spots
                if any(r.kind in ("conversation", "message") for r in f.refs)
            )
            if chat_spot_cnt > 0:
                signals.append(f"提问疑点×{len(neg_spots)}")
            else:
                signals.append(f"{len(neg_spots)} 盲区")
        if is_weak_attempts:
            signals.append(f"近测偏弱({attempt_count}次)")
        if not signals and self_assessment == "weak":
            signals.append("自评不会")
        return "gap", " · ".join(signals[:2]) or "暴露漏洞"

    if attempt_count >= 3 and mastery_score >= 0.80:
        if days_ago is not None and days_ago > 28 and due_flashcard_count > 0:
            return "fuzzy", f"久未复习 · {due_flashcard_count} 张到期卡"
        return "verified", f"实测 {attempt_count} 次稳固"

    if self_assessment == "fuzzy" or due_flashcard_count > 0 or attempt_count > 0:
        if attempt_count > 0 and attempt_count < 3:
            return "fuzzy", f"已测 {attempt_count} 次 · 待巩固"
        if attempt_count >= 3:
            return "fuzzy", f"已测 {attempt_count} 次 · 尚不稳定"
        if due_flashcard_count > 0:
            return "fuzzy", f"{due_flashcard_count} 张到期闪卡"
        return "fuzzy", "自评模糊"

    if self_assessment == "confident" or status == "mastered":
        return "self_known", "自评已会"

    return "untested", "未检测"


def sanitize_fact_text(text: str) -> str:
    """Clean whitespace, soften absolutist phrasing, and enforce <= 240 chars."""
    cleaned = _WHITESPACE_RE.sub(" ", str(text or "")).strip()
    for pattern, replacement in _ABSOLUTIST_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > MAX_FACT_CHARS:
        cleaned = cleaned[: MAX_FACT_CHARS - 1].rstrip() + "…"
    return cleaned


def _normalize_topic(raw: str) -> str:
    text = _WHITESPACE_RE.sub(" ", str(raw or "")).strip()
    text = re.sub(r"^[#*\-\d.\s、:：]+", "", text).strip()
    if len(text) > 80:
        text = text[:79].rstrip() + "…"
    return text


def _topic_match_key(topic: str) -> str:
    return re.sub(r"[\s\-_·•/\\()（）【】\[\]：:，,。.;；]+", "", topic.lower())


def _fact_similarity(a_topic: str, a_text: str, b_topic: str, b_text: str) -> float:
    ta, tb = _topic_match_key(a_topic), _topic_match_key(b_topic)
    if ta and tb and ta == tb:
        ga = extract_char_ngrams(a_text)
        gb = extract_char_ngrams(b_text)
        if not ga or not gb:
            return 0.75
        sa, sb = set(ga.keys()), set(gb.keys())
        overlap_min = len(sa & sb) / max(1, min(len(sa), len(sb)))
        return min(1.0, 0.50 + 0.50 * overlap_min)
    ga = extract_char_ngrams(f"{a_topic} {a_text}")
    gb = extract_char_ngrams(f"{b_topic} {b_text}")
    if not ga or not gb:
        return 0.0
    sa, sb = set(ga.keys()), set(gb.keys())
    return len(sa & sb) / max(1, len(sa | sb))


def _parse_json_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _parse_refs_json(raw: str | None) -> list[MemoryFactRef]:
    items = _parse_json_list(raw)
    out: list[MemoryFactRef] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip()
        ref_id = str(item.get("id") or "").strip()
        label = str(item.get("label") or "").strip()
        if kind in ("conversation", "message", "mistake", "quiz", "flashcard", "manual") and ref_id:
            out.append(MemoryFactRef(kind=kind, id=ref_id, label=label[:80]))  # type: ignore[arg-type]
    return out


def _match_topic_to_concept_node(
    topic: str,
    nodes: list[tuple[str, str, list[str]]],
) -> str | None:
    """Match a topic string against [(node_id, title, aliases)]."""
    tkey = _topic_match_key(topic)
    if not tkey:
        return None
    best_id: str | None = None
    best_score = 0.0
    for node_id, title, aliases in nodes:
        candidates = [title, *aliases]
        for cand in candidates:
            ckey = _topic_match_key(cand)
            if not ckey:
                continue
            if ckey == tkey:
                return node_id
            if len(ckey) >= 3 and (ckey in tkey or tkey in ckey):
                score = min(len(ckey), len(tkey)) / max(len(ckey), len(tkey))
                if score > best_score and score >= 0.45:
                    best_score = score
                    best_id = node_id
    return best_id


def _load_concept_node_matchers(conn: sqlite3.Connection, notebook_id: str) -> list[tuple[str, str, list[str]]]:
    try:
        rows = conn.execute(
            "SELECT id, title, aliases_json FROM course_concept_nodes WHERE notebook_id = ?",
            (notebook_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    result: list[tuple[str, str, list[str]]] = []
    for row in rows:
        aliases = [str(a).strip() for a in _parse_json_list(row["aliases_json"]) if str(a).strip()]
        result.append((str(row["id"]), str(row["title"]), aliases))
    return result


def compute_course_topic_masteries(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    now: datetime | None = None,
) -> list[TopicMasteryItem]:
    """Deterministically compute per-topic capped mastery from Forge quiz attempts, mistakes, and FSRS flashcards."""
    ref_now = now or datetime.now(timezone.utc)
    node_matchers = _load_concept_node_matchers(conn, notebook_id)

    # topic_key -> bucket
    buckets: dict[str, dict[str, Any]] = {}

    def _get_bucket(raw_topic: str) -> dict[str, Any] | None:
        clean = _normalize_topic(raw_topic)
        if not clean:
            return None
        key = _topic_match_key(clean)
        if not key:
            return None
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "topic": clean,
                "events": [],  # list[(iso_ts, is_correct)]
                "quiz_wrong": 0,
                "quiz_correct": 0,
                "mistake_wrong_total": 0,
                "mistake_retry_total": 0,
                "mistake_wrong_ts": [],
                "mistake_retry_ts": [],
                "mistake_count": 0,
                "due_flashcard_count": 0,
                "reasons": {},  # reason -> count
                "latest_ts": None,
            }
            buckets[key] = bucket
        return bucket

    def _touch_ts(bucket: dict[str, Any], ts: str | None) -> None:
        if ts and (bucket["latest_ts"] is None or str(ts) > str(bucket["latest_ts"])):
            bucket["latest_ts"] = str(ts)

    from .forge.quiz_service import excluded_tainted_mistake_context

    excluded_mistakes, tainted_attempts, regraded_correct = excluded_tainted_mistake_context(
        conn, notebook_id
    )

    # 1. Quiz attempts (chronological)
    try:
        quiz_rows = conn.execute(
            "SELECT id, knowledge_point, is_correct, created_at "
            "FROM forge_quiz_attempts "
            "WHERE notebook_id = ? "
            "ORDER BY created_at ASC, id ASC",
            (notebook_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        quiz_rows = []
    for row in quiz_rows:
        aid = str(row["id"])
        if aid in tainted_attempts:
            continue
        kp = str(row["knowledge_point"] or "").strip()
        bucket = _get_bucket(kp)
        if bucket is None:
            continue
        ts = str(row["created_at"] or "")
        is_ok = True if aid in regraded_correct else bool(row["is_correct"])
        bucket["events"].append((ts, is_ok))
        if is_ok:
            bucket["quiz_correct"] += 1
        else:
            bucket["quiz_wrong"] += 1
        _touch_ts(bucket, ts)

    # 2. Active mistakes (real wrong count + 4-char reasons; avoid double-counting quiz attempts
    # and never let note/tag updated_at edits perturb event timestamps or mastery scores)
    try:
        mistake_rows = conn.execute(
            "SELECT id, knowledge_point, tags_json, reasons_json, wrong_count, wrong_count_offset, "
            "       retry_correct_count, saved_as_good, created_at "
            "FROM forge_mistakes "
            "WHERE notebook_id = ? AND is_removed = 0 "
            "ORDER BY created_at ASC, id ASC",
            (notebook_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        mistake_rows = []
    for row in mistake_rows:
        if str(row["id"]) in excluded_mistakes:
            continue
        real_wrong = max(0, int(row["wrong_count"] or 0) - int(row["wrong_count_offset"] or 0))
        retry_ok = max(0, int(row["retry_correct_count"] or 0))
        # Saved-as-good bookmarks with zero real errors and zero retries are not learning failures.
        if real_wrong <= 0 and retry_ok <= 0:
            continue
        kp = str(row["knowledge_point"] or "").strip()
        if not kp:
            tags = [str(t).strip() for t in _parse_json_list(row["tags_json"]) if str(t).strip()]
            kp = tags[0] if tags else ""
        bucket = _get_bucket(kp)
        if bucket is None:
            continue
        created_ts = str(row["created_at"] or "")
        if real_wrong > 0:
            bucket["mistake_count"] += 1
            bucket["mistake_wrong_total"] += real_wrong
            for _ in range(min(3, real_wrong)):
                bucket["mistake_wrong_ts"].append(created_ts)
        if retry_ok > 0:
            bucket["mistake_retry_total"] += retry_ok
            for _ in range(min(3, retry_ok)):
                bucket["mistake_retry_ts"].append(created_ts)
        for reason in _parse_json_list(row["reasons_json"]):
            r_str = str(reason).strip()
            if r_str:
                bucket["reasons"][r_str] = bucket["reasons"].get(r_str, 0) + 1

    # Add only unrecorded mistake/retry events (e.g. standalone book/chat/deleted-session mistakes)
    # so quiz attempts + mistake rows are never double-counted.
    for bucket in buckets.values():
        unrecorded_wrong = max(0, bucket["mistake_wrong_total"] - bucket["quiz_wrong"])
        for ts in bucket["mistake_wrong_ts"][: min(3, unrecorded_wrong)]:
            bucket["events"].append((ts, False))
            _touch_ts(bucket, ts)
        unrecorded_retry = max(0, bucket["mistake_retry_total"] - bucket["quiz_correct"])
        for ts in bucket["mistake_retry_ts"][: min(3, unrecorded_retry)]:
            bucket["events"].append((ts, True))
            _touch_ts(bucket, ts)

    # 3. FSRS flashcard reviews + due reviewed cards (unstudied reps == 0 cards never count as 0% weakness)
    now_iso = ref_now.isoformat().replace("+00:00", "Z")
    try:
        fc_rows = conn.execute(
            "SELECT id, front, tags_json, due_at, reps, lapses "
            "FROM forge_flashcards "
            "WHERE notebook_id = ?",
            (notebook_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        fc_rows = []
    card_topic_map: dict[str, str] = {}
    for row in fc_rows:
        tags = [str(t).strip() for t in _parse_json_list(row["tags_json"]) if str(t).strip()]
        topic = tags[0] if tags else ""
        if not topic:
            continue
        card_topic_map[str(row["id"])] = topic
        if int(row["reps"] or 0) > 0 and str(row["due_at"] or "") <= now_iso:
            bucket = _get_bucket(topic)
            if bucket is not None:
                bucket["due_flashcard_count"] += 1

    try:
        review_rows = conn.execute(
            "SELECT card_id, rating, reviewed_at "
            "FROM forge_flashcard_reviews "
            "WHERE notebook_id = ? "
            "ORDER BY reviewed_at ASC, id ASC",
            (notebook_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        review_rows = []
    for row in review_rows:
        topic = card_topic_map.get(str(row["card_id"]))
        if not topic:
            continue
        bucket = _get_bucket(topic)
        if bucket is None:
            continue
        ts = str(row["reviewed_at"] or "")
        # FSRS rating: 1=Again, 2=Hard, 3=Good, 4=Easy -> >=3 is pass
        bucket["events"].append((ts, int(row["rating"] or 0) >= 3))
        _touch_ts(bucket, ts)

    items: list[TopicMasteryItem] = []
    for bucket in buckets.values():
        events = bucket["events"]
        score, is_capped = compute_timestamped_mastery(events)
        top_reasons = [
            k for k, _ in sorted(bucket["reasons"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        node_id = _match_topic_to_concept_node(bucket["topic"], node_matchers)
        days_since = days_since_iso(bucket["latest_ts"], now=ref_now)
        r_state, r_evidence = resolve_concept_radar_state(
            mastery_score=score,
            attempt_count=len(events),
            mistake_count=int(bucket["mistake_count"]),
            due_flashcard_count=int(bucket["due_flashcard_count"]),
            days_ago=days_since,
        )
        items.append(
            TopicMasteryItem(
                topic=bucket["topic"],
                mastery_score=score,
                attempt_count=len(events),
                correct_count=sum(1 for _, ok in events if ok),
                mistake_count=int(bucket["mistake_count"]),
                due_flashcard_count=int(bucket["due_flashcard_count"]),
                top_reasons=top_reasons,
                days_ago=days_since,
                concept_node_id=node_id,
                is_capped=is_capped,
                radar_state=r_state,
                radar_evidence=r_evidence,
            )
        )

    # Sort empirically tested / mistake-bearing weak topics ahead of untested buckets
    items.sort(
        key=lambda x: (
            0 if (x.attempt_count > 0 or x.mistake_count > 0) else 1,
            x.mastery_score,
            -x.mistake_count,
            -x.attempt_count,
            x.topic,
        )
    )
    return items


def check_auto_extract_eligibility(
    conn: sqlite3.Connection,
    notebook_id: str,
    notebook_title: str,
) -> tuple[bool, str]:
    """Check Q-08 guard: test/misc/water courses (discipline_enabled=False) skip background auto-extraction."""
    global_cfg = load_global_learning_settings(conn)
    eff = resolve_effective_learning_profile(conn, notebook_id)
    if not eff.memory_enabled:
        return False, "本课已关闭学习记忆"
    if not global_cfg.memory_auto_extract_enabled:
        return False, "全局已关闭后台自动提炼"

    try:
        row = conn.execute(
            "SELECT discipline_enabled, user_overridden, auto_matched_reason "
            "FROM notebook_skill_bindings WHERE notebook_id = ?",
            (notebook_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None

    if row is not None:
        if int(row["discipline_enabled"] or 0) == 0:
            reason = str(row["auto_matched_reason"] or "").strip()
            return False, reason or "测试库或非体系课程默认跳过后台自动提炼（可随时手动点击整理）"
        return True, ""

    matched = auto_match_notebook_discipline(notebook_title)
    if not matched.discipline_enabled:
        return False, matched.reason or "测试库或非体系课程默认跳过后台自动提炼（可随时手动点击整理）"
    return True, ""


class _PendingTurns(BaseModel):
    revision: str = ""
    start: str = ""
    ids: list[str] = Field(default_factory=list, max_length=16)
    # A completed reply can be visible to manual extraction before its queue callback.
    manual_ids: list[str] = Field(default_factory=list, max_length=16)


def _pending(conn: sqlite3.Connection, notebook_id: str) -> _PendingTurns:
    row = conn.execute(
        "SELECT value_json FROM workspace_settings WHERE key = ?", ("memory_pending:" + notebook_id,)
    ).fetchone()
    if row:
        pending = _PendingTurns.model_validate_json(row[0])
        if pending.start > memory_window_start(conn, notebook_id):
            return pending
        # Receipts can only suppress admission. Never carry queued work across a reset.
        return _PendingTurns(manual_ids=pending.manual_ids)
    return _PendingTurns()


def _save_pending(conn: sqlite3.Connection, notebook_id: str, pending: _PendingTurns) -> None:
    # Only opaque IDs and a recipient revision. No question, credential or account data.
    conn.execute(
        "INSERT OR REPLACE INTO workspace_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
        ("memory_pending:" + notebook_id, pending.model_dump_json(), utc_now()),
    )


def count_pending_new_turns(conn: sqlite3.Connection, notebook_id: str) -> int:
    return len(_pending(conn, notebook_id).ids)


def _row_to_fact(row: sqlite3.Row, *, now: datetime | None = None) -> CourseMemoryFactResponse:
    ts = str(row["updated_at"] or row["created_at"] or "")
    return CourseMemoryFactResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        topic=str(row["topic"]),
        fact_text=str(row["fact_text"]),
        fact_kind=str(row["fact_kind"]),  # type: ignore[arg-type]
        status=str(row["status"]),  # type: ignore[arg-type]
        confidence=float(row["confidence"]),
        evidence_count=int(row["evidence_count"]),
        refs=_parse_refs_json(row["refs_json"]),
        concept_node_id=str(row["concept_node_id"]) if row["concept_node_id"] else None,
        user_edited=bool(row["user_edited"]),
        days_ago=days_since_iso(ts, now=now) or 0,
        last_reinforced_at=str(row["last_reinforced_at"]) if row["last_reinforced_at"] else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def list_course_memory_facts(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    status: str | None = None,
    now: datetime | None = None,
) -> list[CourseMemoryFactResponse]:
    sql = (
        "SELECT id, notebook_id, topic, fact_text, fact_kind, status, confidence, "
        "       evidence_count, refs_json, concept_node_id, user_edited, "
        "       last_reinforced_at, created_at, updated_at "
        "FROM course_memory_facts "
        "WHERE notebook_id = ? "
    )
    params: list[Any] = [notebook_id]
    if status in ("pinned", "active", "resolved"):
        sql += "AND status = ? "
        params.append(status)
    sql += (
        "ORDER BY CASE status WHEN 'pinned' THEN 0 WHEN 'active' THEN 1 ELSE 2 END ASC, "
        "         evidence_count DESC, updated_at DESC"
    )
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    return [_row_to_fact(r, now=now) for r in rows]


def rebuild_course_profile_summary(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    force_unlocked: bool = False,
    now: datetime | None = None,
) -> CourseProfileSummaryResponse:
    """Deterministically build the concise L3 1-page course study brief (~400-800 chars) from L2 state."""
    ref_now = now or datetime.now(timezone.utc)
    nb = require_notebook(conn, notebook_id)
    nb_title = str(nb["title"])
    exam_date = str(nb["exam_date"] or "") if "exam_date" in nb.keys() else ""
    days_left = days_until_exam_date(exam_date, now=ref_now)

    existing = conn.execute(
        "SELECT summary_markdown, user_locked, last_extracted_at, "
        "       last_extracted_message_created_at, last_extracted_turn_count, updated_at "
        "FROM course_profile_summaries WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchone()

    if existing is not None and bool(existing["user_locked"]) and not force_unlocked:
        return CourseProfileSummaryResponse(
            notebook_id=notebook_id,
            summary_markdown=str(existing["summary_markdown"]),
            user_locked=True,
            last_extracted_at=str(existing["last_extracted_at"]) if existing["last_extracted_at"] else None,
            last_extracted_turn_count=int(existing["last_extracted_turn_count"] or 0),
            updated_at=str(existing["updated_at"]) if existing["updated_at"] else None,
        )

    facts = list_course_memory_facts(conn, notebook_id, now=ref_now)
    masteries = compute_course_topic_masteries(conn, notebook_id, now=ref_now)

    lines: list[str] = []
    if days_left is not None:
        if days_left > 0:
            stage = "考前冲刺" if days_left <= 14 else ("考前巩固" if days_left <= 35 else "系统推进")
            lines.append(f"- **备考节奏**：距离《{nb_title}》目标考试（{exam_date}）还有 **{days_left} 天**（{stage}阶段）。")
        elif days_left == 0:
            lines.append(f"- **备考节奏**：今日为《{nb_title}》目标考试日（{exam_date}），聚焦高频易错边界与核心结论。")
        else:
            lines.append(f"- **备考节奏**：《{nb_title}》已过原定日期（{exam_date}），适合复盘巩固与查漏补缺。")
    else:
        lines.append(f"- **课程阶段**：《{nb_title}》常规学习与巩固（可在课程概览设置考试日期以启用倒计时冲刺排序）。")

    pinned_and_active = [f for f in facts if f.status in ("pinned", "active") and f.fact_kind != "strength"]
    if pinned_and_active:
        lines.append("")
        lines.append("### 当前重点盲区与易混点")
        for f in pinned_and_active[:6]:
            tag = "【置顶强化】" if f.status == "pinned" else ""
            recency = f"{f.days_ago} 天前" if f.days_ago > 0 else "今日"
            lines.append(f"- {tag}**{f.topic}**：{f.fact_text}（{recency} · {f.evidence_count} 条证据）")

    weak_topics = [
        m for m in masteries
        if m.radar_state in ("gap", "fuzzy") and (m.mistake_count > 0 or (m.attempt_count > 0 and m.mastery_score < 0.70))
    ][:5]
    if weak_topics:
        lines.append("")
        lines.append("### 实测暴露的薄弱与待巩固考点")
        for m in weak_topics:
            reason_note = f"，高频错因：{'/'.join(m.top_reasons)}" if m.top_reasons else ""
            lines.append(
                f"- **{m.topic}**：{m.radar_evidence}（{m.attempt_count} 次作答，{m.mistake_count} 道活跃错题{reason_note}）"
            )

    solid_topics = [m for m in masteries if m.radar_state == "verified"][:4]
    strength_facts = [f for f in facts if f.fact_kind == "strength" and f.status != "resolved"][:3]
    if solid_topics or strength_facts:
        lines.append("")
        lines.append("### 实测较稳考点（不必反复铺垫基础）")
        for m in solid_topics:
            lines.append(f"- **{m.topic}**：{m.radar_evidence}")
        for f in strength_facts:
            lines.append(f"- **{f.topic}**：{f.fact_text}")

    if len(lines) <= 1:
        lines.append("")
        lines.append("尚无足够对话盲区或刷题记录；随着日常提问、测验和错题积累，系统会自动提炼本课高信噪比学情简报。")

    summary_md = "\n".join(lines).strip()
    if len(summary_md) > 1200:
        summary_md = summary_md[:1196].rstrip() + "…"

    now_iso = utc_now()
    conn.execute(
        "INSERT INTO course_profile_summaries "
        "  (notebook_id, summary_markdown, user_locked, last_extracted_at, last_extracted_message_created_at, last_extracted_turn_count, updated_at) "
        "VALUES (?, ?, 0, ?, ?, ?, ?) "
        "ON CONFLICT(notebook_id) DO UPDATE SET "
        "  summary_markdown = excluded.summary_markdown, "
        "  user_locked = excluded.user_locked, "
        "  updated_at = excluded.updated_at",
        (
            notebook_id,
            summary_md,
            existing["last_extracted_at"] if existing else None,
            existing["last_extracted_message_created_at"] if existing else None,
            int(existing["last_extracted_turn_count"] or 0) if existing else 0,
            now_iso,
        ),
    )
    return CourseProfileSummaryResponse(
        notebook_id=notebook_id,
        summary_markdown=summary_md,
        user_locked=False,
        last_extracted_at=str(existing["last_extracted_at"]) if existing and existing["last_extracted_at"] else None,
        last_extracted_turn_count=int(existing["last_extracted_turn_count"] or 0) if existing else 0,
        updated_at=now_iso,
    )


def get_course_learning_profile(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    now: datetime | None = None,
) -> CourseLearningProfileResponse:
    ref_now = now or datetime.now(timezone.utc)
    nb = require_notebook(conn, notebook_id)
    nb_title = str(nb["title"])
    exam_date = str(nb["exam_date"] or "") if "exam_date" in nb.keys() else ""

    summary_row = conn.execute(
        "SELECT summary_markdown, user_locked, last_extracted_at, last_extracted_turn_count, updated_at "
        "FROM course_profile_summaries WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchone()
    if summary_row is None:
        summary = CourseProfileSummaryResponse(
            notebook_id=notebook_id,
            summary_markdown="",
            user_locked=False,
        )
    else:
        summary = CourseProfileSummaryResponse(
            notebook_id=notebook_id,
            summary_markdown=str(summary_row["summary_markdown"]),
            user_locked=bool(summary_row["user_locked"]),
            last_extracted_at=str(summary_row["last_extracted_at"]) if summary_row["last_extracted_at"] else None,
            last_extracted_turn_count=int(summary_row["last_extracted_turn_count"] or 0),
            updated_at=str(summary_row["updated_at"]) if summary_row["updated_at"] else None,
        )

    facts = list_course_memory_facts(conn, notebook_id, now=ref_now)
    masteries = compute_course_topic_masteries(conn, notebook_id, now=ref_now)
    if not summary.user_locked and not summary.summary_markdown and (facts or masteries or exam_date):
        # Build an in-memory default brief without mutating during a read-only transaction
        lines = []
        days_left = days_until_exam_date(exam_date, now=ref_now)
        if days_left is not None and days_left >= 0:
            lines.append(f"- **备考节奏**：距离《{nb_title}》目标考试（{exam_date}）还有 **{days_left} 天**。")
        for f in [x for x in facts if x.status in ("pinned", "active")][:4]:
            lines.append(f"- **{f.topic}**：{f.fact_text}")
        for m in [x for x in masteries if x.radar_state == "gap" or x.mistake_count > 0][:4]:
            lines.append(f"- **{m.topic}**：{m.radar_evidence}（{m.attempt_count} 次作答，{m.mistake_count} 道活跃错题）")
        summary = summary.model_copy(update={"summary_markdown": "\n".join(lines)})

    eligible, skip_reason = check_auto_extract_eligibility(conn, notebook_id, nb_title)
    eff = resolve_effective_learning_profile(conn, notebook_id)
    global_cfg = load_global_learning_settings(conn)

    chapter_progress: list[ChapterProgressItem] = []
    try:
        from .concept_graph import compute_course_chapter_progress

        raw_ch = compute_course_chapter_progress(conn, notebook_id, now=ref_now)
        chapter_progress = [ChapterProgressItem(**item) for item in raw_ch]
    except Exception:
        chapter_progress = []

    return CourseLearningProfileResponse(
        notebook_id=notebook_id,
        notebook_title=nb_title,
        exam_date=exam_date,
        days_until_exam=days_until_exam_date(exam_date, now=ref_now),
        summary=summary,
        facts=facts,
        topic_masteries=masteries,
        chapter_progress=chapter_progress,
        pending_new_turns=count_pending_new_turns(conn, notebook_id),
        auto_extract_eligible=eligible,
        auto_extract_skip_reason=skip_reason,
        deliberate_memory_guidance=bool(eff.deliberate_memory_guidance),
        memory_enabled=bool(eff.memory_enabled),
        memory_auto_extract_enabled=bool(global_cfg.memory_auto_extract_enabled),
        global_background_notes=str(global_cfg.global_background_notes or ""),
    )


def _memory_slot(conn: sqlite3.Connection) -> str:
    # ON DELETE SET NULL preserves model_id. A broken binding is not an empty slot.
    row = conn.execute(
        "SELECT provider_id, model_id, config_json FROM capability_slots WHERE slot='memory'"
    ).fetchone()
    if row is None or (not row["provider_id"] and not row["model_id"] and row["config_json"] == "{}"):
        return "chat"
    return "memory"


def resolve_memory_llm_target(conn: sqlite3.Connection) -> ForgeRuntimeTarget | None:
    """Only an intentionally empty memory slot follows the configured daily chat slot."""
    from .knowledge.provider import is_responses_available

    slot = _memory_slot(conn)
    codex = get_codex_slot_model(conn, slot)
    if codex is not None:
        if not is_responses_available():
            return None
        return ForgeRuntimeTarget(
            kind="codex_siwc", model_id=codex, reasoning_effort=None,
            display_label=f"Codex · {codex or '订阅默认模型'}",
        )
    resolved = resolve_slot_runtime(conn, slot)
    if resolved is None:
        return None
    cfg, model_id, _ = resolved
    preset = PRESET_BY_ID.get(cfg.preset_id)
    if not cfg.api_key and (preset is None or preset.requires_api_key):
        return None
    if not _select_chat_model(cfg, model_id):
        return None
    return ForgeRuntimeTarget(
        kind="hub", cfg=cfg, model_id=model_id, reasoning_effort="low",
        display_label=f"{cfg.name} · {model_id}",
    )


def _recipient_revision(conn: sqlite3.Connection, store: WorkspaceStore, notebook_id: str,
                        target: ForgeRuntimeTarget) -> str:
    slot = _memory_slot(conn)
    rows = conn.execute(
        "SELECT s.slot, s.updated_at, p.updated_at FROM capability_slots s "
        "LEFT JOIN provider_configs p ON p.id = s.provider_id "
        "WHERE s.slot IN ('memory', ?) ORDER BY s.slot", (slot,),
    )
    try:
        login = subscription.current_request_login()
    except subscription.AuthorizationRequired as exc:
        raise _changed() from exc
    identity = (
        str(store.root), notebook_id, memory_window_start(conn, notebook_id),
        login, target.kind, target.model_id,
        target.cfg.recipient_revision if target.cfg else None, [tuple(r) for r in rows],
    )
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _changed() -> WorkspaceError:
    return WorkspaceError(409, "memory_dispatch_changed", "整理确认已失效，请重新确认整理范围和接收方。")


_EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "fact_text": {"type": "string"},
                    "fact_kind": {
                        "type": "string",
                        "enum": ["blind_spot", "misconception", "boundary_gap", "strength"],
                    },
                    "confidence": {"type": "number"},
                    "ref_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["topic", "fact_text", "fact_kind", "confidence", "ref_ids"],
                "additionalProperties": False,
            },
        },
        "resolved_fact_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["facts", "resolved_fact_ids"],
    "additionalProperties": False,
}


def _collect_extraction_batch(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    pending: _PendingTurns | None,
    max_turns: int = 16,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, MemoryFactRef], str | None]:
    """Read admitted turns, or a bounded history for an explicitly confirmed manual request."""
    if pending is not None:
        # Only live turns admitted under this login, target and consent window.
        msg_rows = conn.execute(
            "SELECT m.id, m.conversation_id, m.role, m.content_json, m.created_at "
            "FROM messages AS a JOIN conversations AS c ON c.id = a.conversation_id "
            "JOIN messages AS m ON m.conversation_id = a.conversation_id "
            "AND m.position IN (a.position - 1, a.position) "
            "WHERE c.notebook_id = ? AND a.role = 'assistant' AND a.status = 'complete' "
            "AND a.id IN (SELECT value FROM json_each(?)) AND m.status = 'complete' "
            "AND m.created_at >= ? ORDER BY a.created_at, a.id, m.position",
            (notebook_id, json.dumps(pending.ids), pending.start),
        ).fetchall()
    else:
        msg_rows = conn.execute(
            "SELECT m.id, m.conversation_id, m.role, m.content_json, m.created_at "
            "FROM messages AS m "
            "JOIN conversations AS c ON c.id = m.conversation_id "
            "WHERE c.notebook_id = ? AND m.status = 'complete' "
            "ORDER BY m.created_at DESC, m.position DESC LIMIT 40",
            (notebook_id,),
        ).fetchall()
        msg_rows = list(reversed(msg_rows))

    valid_refs: dict[str, MemoryFactRef] = {}
    turns: list[dict[str, Any]] = []
    latest_assistant_ts: str | None = None

    def _extract_msg_text(raw: str) -> str:
        text = raw
        if raw.lstrip().startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    if isinstance(parsed.get("text"), str):
                        text = str(parsed["text"])
                    else:
                        parts = parsed.get("parts") or (parsed.get("answer") or {}).get("parts")
                        if isinstance(parts, list):
                            chunks = [
                                str(p.get("text") or p.get("content") or p.get("markdown") or "")
                                for p in parts
                                if isinstance(p, dict)
                            ]
                            text = " ".join(c for c in chunks if c)
                        elif isinstance(parsed.get("blocks"), list):
                            b_chunks = [
                                str(b.get("markdown") or b.get("text") or b.get("title") or "")
                                for b in parsed["blocks"]
                                if isinstance(b, dict)
                            ]
                            text = " ".join(c for c in b_chunks if c)
                        elif isinstance(parsed.get("summary"), str):
                            text = str(parsed["summary"])
                        elif isinstance(parsed.get("markdown"), str):
                            text = str(parsed["markdown"])
            except ValueError:
                pass
        return _WHITESPACE_RE.sub(" ", text).strip()

    # Pair user -> assistant messages within the same conversation
    last_user_by_conv: dict[str, sqlite3.Row] = {}
    for row in msg_rows:
        conv_id = str(row["conversation_id"])
        role = str(row["role"])
        if role == "user":
            last_user_by_conv[conv_id] = row
        elif role == "assistant":
            ts = str(row["created_at"])
            if latest_assistant_ts is None or ts > latest_assistant_ts:
                latest_assistant_ts = ts
            u_row = last_user_by_conv.pop(conv_id, None)
            if u_row is None:
                continue
            q_text = _extract_msg_text(str(u_row["content_json"] or ""))
            a_text = _extract_msg_text(str(row["content_json"] or ""))
            if not q_text or len(q_text) < 2:
                continue
            ref_key = f"msg:{row['id']}"
            valid_refs[ref_key] = MemoryFactRef(
                kind="conversation",
                id=conv_id,
                label=q_text[:36] + ("…" if len(q_text) > 36 else ""),
            )
            turns.append(
                {
                    "ref_id": ref_key,
                    "question": q_text[:280],
                    "answer_snippet": a_text[:360],
                    "created_at": ts,
                }
            )
    turns = turns[-max_turns:]

    # Recent active mistakes (at most 10)
    try:
        mistake_rows = conn.execute(
            "SELECT id, knowledge_point, stem, reasons_json, user_note, wrong_count, wrong_count_offset "
            "FROM forge_mistakes "
            "WHERE notebook_id = ? AND is_removed = 0 AND created_at >= ? "
            "ORDER BY updated_at DESC LIMIT 10",
            (notebook_id, pending.start if pending else ""),
        ).fetchall()
    except sqlite3.OperationalError:
        mistake_rows = []
    mistakes: list[dict[str, Any]] = []
    for m in mistake_rows:
        real_wrong = max(0, int(m["wrong_count"] or 0) - int(m["wrong_count_offset"] or 0))
        if real_wrong <= 0 and not str(m["user_note"] or "").strip():
            continue
        ref_key = f"mistake:{m['id']}"
        kp = str(m["knowledge_point"] or "").strip() or str(m["stem"] or "")[:24]
        valid_refs[ref_key] = MemoryFactRef(kind="mistake", id=str(m["id"]), label=kp[:36])
        mistakes.append(
            {
                "ref_id": ref_key,
                "knowledge_point": kp,
                "reasons": _parse_json_list(m["reasons_json"]),
                "stem_snippet": _WHITESPACE_RE.sub(" ", str(m["stem"] or "")).strip()[:160],
                "user_note": str(m["user_note"] or "").strip()[:120],
            }
        )

    return turns, mistakes, valid_refs, latest_assistant_ts


def _apply_extracted_facts(
    conn: sqlite3.Connection,
    notebook_id: str,
    raw_facts: list[dict[str, Any]],
    resolved_ids: list[str],
    valid_refs: dict[str, MemoryFactRef],
    *,
    latest_assistant_ts: str | None,
    processed_turn_count: int,
) -> tuple[int, int, int]:
    """Validate refs, apply anti-hallucination guardrails, dedup/merge idempotently, and update checkpoint."""
    now_iso = utc_now()
    existing_facts = list_course_memory_facts(conn, notebook_id)
    node_matchers = _load_concept_node_matchers(conn, notebook_id)

    extracted_count = 0
    merged_count = 0
    resolved_count = 0

    for candidate in raw_facts[:12]:
        if not isinstance(candidate, dict):
            continue
        topic = _normalize_topic(str(candidate.get("topic") or ""))
        fact_text = sanitize_fact_text(str(candidate.get("fact_text") or ""))
        fact_kind = str(candidate.get("fact_kind") or "blind_spot").strip()
        if fact_kind not in ("blind_spot", "misconception", "boundary_gap", "strength"):
            fact_kind = "blind_spot"
        if not topic or len(fact_text) < 4:
            continue

        # Anti-hallucination hard rule: MUST cite at least 1 real ref_id from the batch!
        raw_ref_ids = candidate.get("ref_ids")
        matched_refs: list[MemoryFactRef] = []
        if isinstance(raw_ref_ids, list):
            seen_ref_keys: set[tuple[str, str]] = set()
            for rid in raw_ref_ids:
                ref_obj = valid_refs.get(str(rid).strip())
                if ref_obj is not None and (ref_obj.kind, ref_obj.id) not in seen_ref_keys:
                    seen_ref_keys.add((ref_obj.kind, ref_obj.id))
                    matched_refs.append(ref_obj)
        if not matched_refs:
            continue

        try:
            conf = float(candidate.get("confidence", 0.65))
        except (TypeError, ValueError):
            conf = 0.65
        conf = max(0.2, min(0.95, conf))

        # Check deduplication against existing facts
        best_existing: CourseMemoryFactResponse | None = None
        best_sim = 0.0
        for ex in existing_facts:
            sim = _fact_similarity(topic, fact_text, ex.topic, ex.fact_text)
            if sim > best_sim:
                best_sim = sim
                best_existing = ex

        if best_existing is not None and best_sim >= FACT_DEDUP_SIMILARITY:
            # Merge refs & increment evidence count; respect user_edited wording and user-resolved status
            merged_refs_dict: dict[tuple[str, str], MemoryFactRef] = {
                (r.kind, r.id): r for r in best_existing.refs
            }
            added_new_ref = False
            for r in matched_refs:
                if (r.kind, r.id) not in merged_refs_dict:
                    merged_refs_dict[(r.kind, r.id)] = r
                    added_new_ref = True
            next_refs_json = json.dumps(
                [r.model_dump() for r in list(merged_refs_dict.values())[-8:]],
                ensure_ascii=False,
            )
            next_text = best_existing.fact_text if best_existing.user_edited else fact_text
            next_count = best_existing.evidence_count + (1 if added_new_ref else 0)
            next_conf = min(0.95, max(best_existing.confidence, conf))
            conn.execute(
                "UPDATE course_memory_facts "
                "SET fact_text = ?, confidence = ?, evidence_count = ?, refs_json = ?, updated_at = ? "
                "WHERE id = ? AND notebook_id = ?",
                (next_text, next_conf, next_count, next_refs_json, now_iso, best_existing.id, notebook_id),
            )
            merged_count += 1
            continue

        fact_id = str(uuid4())
        concept_node_id = _match_topic_to_concept_node(topic, node_matchers)
        refs_json = json.dumps([r.model_dump() for r in matched_refs[:6]], ensure_ascii=False)
        conn.execute(
            "INSERT INTO course_memory_facts "
            "  (id, notebook_id, topic, fact_text, fact_kind, status, confidence, evidence_count, "
            "   refs_json, concept_node_id, user_edited, last_reinforced_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, 0, NULL, ?, ?)",
            (
                fact_id,
                notebook_id,
                topic,
                fact_text,
                fact_kind,
                conf,
                len(matched_refs),
                refs_json,
                concept_node_id,
                now_iso,
                now_iso,
            ),
        )
        existing_facts.append(
            CourseMemoryFactResponse(
                id=fact_id,
                notebook_id=notebook_id,
                topic=topic,
                fact_text=fact_text,
                fact_kind=fact_kind,  # type: ignore[arg-type]
                status="active",
                confidence=conf,
                evidence_count=len(matched_refs),
                refs=matched_refs[:6],
                concept_node_id=concept_node_id,
                user_edited=False,
                days_ago=0,
                created_at=now_iso,
                updated_at=now_iso,
            )
        )
        extracted_count += 1

    # Apply conservative auto-resolve only to non-pinned, non-user-edited active facts
    existing_by_id = {f.id: f for f in existing_facts}
    for rid in resolved_ids[:8]:
        target = existing_by_id.get(str(rid).strip())
        if target is not None and target.status == "active" and not target.user_edited:
            conn.execute(
                "UPDATE course_memory_facts SET status = 'resolved', updated_at = ? "
                "WHERE id = ? AND notebook_id = ? AND status = 'active'",
                (now_iso, target.id, notebook_id),
            )
            resolved_count += 1

    # Prune oldest resolved facts if course exceeds cap
    conn.execute(
        "DELETE FROM course_memory_facts WHERE notebook_id = ? AND id NOT IN ("
        "  SELECT id FROM course_memory_facts WHERE notebook_id = ? "
        "  ORDER BY CASE status WHEN 'pinned' THEN 0 WHEN 'active' THEN 1 ELSE 2 END ASC, updated_at DESC "
        "  LIMIT ?"
        ")",
        (notebook_id, notebook_id, MAX_ACTIVE_FACTS_PER_COURSE),
    )

    # Update extraction checkpoint
    conn.execute(
        "INSERT INTO course_profile_summaries "
        "  (notebook_id, summary_markdown, user_locked, last_extracted_at, last_extracted_message_created_at, last_extracted_turn_count, updated_at) "
        "VALUES (?, '', 0, ?, ?, ?, ?) "
        "ON CONFLICT(notebook_id) DO UPDATE SET "
        "  last_extracted_at = excluded.last_extracted_at, "
        "  last_extracted_message_created_at = COALESCE(excluded.last_extracted_message_created_at, course_profile_summaries.last_extracted_message_created_at), "
        "  last_extracted_turn_count = course_profile_summaries.last_extracted_turn_count + excluded.last_extracted_turn_count, "
        "  updated_at = excluded.updated_at",
        (notebook_id, now_iso, latest_assistant_ts, processed_turn_count, now_iso),
    )
    rebuild_course_profile_summary(conn, notebook_id)
    return extracted_count, merged_count, resolved_count


def _extraction_input(
    conn: sqlite3.Connection, notebook_id: str, pending: _PendingTurns | None,
) -> tuple[dict[str, Any], dict[str, MemoryFactRef], str | None]:
    turns, mistakes, refs, latest = _collect_extraction_batch(conn, notebook_id, pending=pending)
    facts = [
        {"id": f.id, "topic": f.topic, "fact_text": f.fact_text, "status": f.status}
        for f in list_course_memory_facts(conn, notebook_id)
        if f.status in ("pinned", "active") and (pending is None or f.created_at >= pending.start)
    ][:20]
    return {
        "course_title": str(require_notebook(conn, notebook_id)["title"]),
        "existing_active_facts": facts,
        "recent_turns": turns,
        "recent_mistakes": mistakes,
    }, refs, latest


def _content_revision(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


async def extract_course_memory_facts(
    store: WorkspaceStore,
    notebook_id: str,
    *,
    force: bool = False,
    revision: str = "",
    approved_content: str | None = None,
) -> ExtractLearningProfileResponse:
    """Manual extraction includes history only after explicit confirmation."""
    def check(conn: sqlite3.Connection) -> ForgeRuntimeTarget:
        nb = require_notebook(conn, notebook_id)
        if not resolve_effective_learning_profile(conn, notebook_id).memory_enabled:
            raise WorkspaceError(409, "memory_disabled", "本课学习记忆已关闭，未整理历史。")
        if not force and not check_auto_extract_eligibility(conn, notebook_id, str(nb["title"]))[0]:
            raise _changed()
        target = resolve_memory_llm_target(conn)
        if target is None or _recipient_revision(conn, store, notebook_id, target) != revision:
            raise _changed()
        return target

    with store.transaction(write=False) as conn:
        target = check(conn)
        pending = None if force else _pending(conn, notebook_id)
        if pending is not None and pending.revision != revision:
            raise _changed()
        user_payload, valid_refs, latest_ts = _extraction_input(conn, notebook_id, pending)
        if force and _content_revision(user_payload) != approved_content:
            raise _changed()
        turns = user_payload["recent_turns"]
        if not force and len(turns) < AUTO_EXTRACT_MIN_TURNS:
            return ExtractLearningProfileResponse(
                extracted_count=0, merged_count=0, resolved_count=0,
                skipped_reason=f"新增有效问答不足 {AUTO_EXTRACT_MIN_TURNS} 轮，暂不触发后台提炼。",
                profile=get_course_learning_profile(conn, notebook_id),
            )

    if not turns and not user_payload["recent_mistakes"]:
        with store.transaction(write=True) as wconn:
            check(wconn)
            rebuild_course_profile_summary(wconn, notebook_id)
            profile = get_course_learning_profile(wconn, notebook_id)
        return ExtractLearningProfileResponse(
            extracted_count=0, merged_count=0, resolved_count=0,
            skipped_reason="当前暂无新增对话或活跃错题，已按规则刷新学情简报。",
            profile=profile,
        )

    system_prompt = (
        "你是大学备考学情整理助手。请从学生本课程的新增问答与错题记录中，精准提炼高信噪比的 L2 原子学情事实。\n"
        "严格规则：\n"
        "1. 每条 fact_text 必须 ≤ 200 字、以具体行为/卡点动词开头（如「容易混淆……」「推导时易漏掉……前提」「对……适用边界不熟」）。\n"
        "2. 严禁使用绝对化词汇（「彻底掌握」「完全理解」「总是」「从不」「一窍不通」等）。\n"
        "3. 每条事实必须至少引用 1 个真实出现在输入中的 ref_ids（如 msg:... 或 mistake:...）；无据可查的内容一律不要编造。\n"
        "4. 只提炼真正有复习价值的盲区（blind_spot）、概念误解（misconception）、条件/边界遗漏（boundary_gap）或明确表现稳健的考点（strength）；寒暄与普通查定义不要提炼。\n"
        "5. 若新对话中明确显示某条已有 active 盲区已被学生独立答对并理清，可将其 id 放入 resolved_fact_ids（不要放入 pinned 条目）。\n"
        "6. 仅输出符合 JSON Schema 的纯 JSON。"
    )

    def before_send() -> None:
        with store.transaction(write=False) as conn:
            check(conn)
            # Re-read the same admitted IDs for auto, the entire preview window
            # for manual. Never dispatch a buffered copy of a removed item.
            if _extraction_input(conn, notebook_id, pending)[0] != user_payload:
                raise _changed()

    # Recheck even after prompt assembly, catalog waits, DNS and retry backoff.
    token = model_dispatch_check.set(before_send)
    try:
        before_send()
        res = await call_forge_llm_with_runtime(
            target,
            system_instructions=system_prompt,
            user_prompt=json.dumps(user_payload, ensure_ascii=False),
            json_schema=_EXTRACT_SCHEMA,
            schema_name="course_memory_fact_extraction",
            timeout_seconds=90.0,
        )
    except WorkspaceError:
        # A transport can wrap the dispatch refusal as a generic provider failure.
        before_send()
        raise
    finally:
        model_dispatch_check.reset(token)
    parsed = try_parse_json_object(res.text)
    if parsed is None:
        raise WorkspaceError(
            502,
            "memory_extract_invalid_json",
            "学情整理模型返回的结果未能解析为有效结构，已保留原进度以便下次重试。",
        )
    raw_facts = parsed.get("facts") if isinstance(parsed.get("facts"), list) else []
    resolved_ids = parsed.get("resolved_fact_ids") if isinstance(parsed.get("resolved_fact_ids"), list) else []

    with store.transaction(write=True) as wconn:
        check(wconn)
        current = _pending(wconn, notebook_id)
        if force or current.revision == revision:
            processed = [t["ref_id"].removeprefix("msg:") for t in turns]
            current.ids = [mid for mid in current.ids if mid not in processed]
            if force:
                # Commit exact IDs with the facts and counter, including replies not yet
                # admitted. Neither an upstream error nor a rolled-back write consumes them.
                previous = [mid for mid in current.manual_ids if mid not in processed]
                current.manual_ids = (previous + processed)[-16:]
            _save_pending(wconn, notebook_id, current)
        ext_cnt, mrg_cnt, res_cnt = _apply_extracted_facts(
            wconn,
            notebook_id,
            raw_facts,
            [str(x) for x in resolved_ids],
            valid_refs,
            latest_assistant_ts=latest_ts,
            processed_turn_count=len(turns),
        )
        profile = get_course_learning_profile(wconn, notebook_id)

    return ExtractLearningProfileResponse(
        extracted_count=ext_cnt,
        merged_count=mrg_cnt,
        resolved_count=res_cnt,
        used_model=res.model,
        profile=profile,
    )


def _next_extraction(key: _CourseKey) -> Callable[[], None] | None:
    """Release a course or hand it directly to the queued automatic check."""
    with _EXTRACT_LOCK_GUARD:
        followup = _EXTRACT_INFLIGHT.pop(key)
        if followup is not None:
            _EXTRACT_INFLIGHT[key] = None
        return followup


def _start_extraction_worker(key: _CourseKey, first: Callable[[], None]) -> bool:
    def _runner() -> None:
        job: Callable[[], None] | None = first
        while job is not None:
            job()
            job = _next_extraction(key)

    try:
        threading.Thread(target=_runner, name=f"v25-mem-{key[1][:8]}", daemon=True).start()
        return True
    except RuntimeError:
        with _EXTRACT_LOCK_GUARD:
            _EXTRACT_INFLIGHT.pop(key, None)
        logger.exception("Cannot start course memory worker")
        return False


def schedule_background_memory_extraction(
    manager: WorkspaceManager,
    *,
    notebook_id: str,
    initial_root: Path,
    assistant_id: str,
) -> bool:
    """Admit this completed turn only. Never infer consent from unprocessed history."""
    try:
        with manager.lease() as store:
            if store.root != initial_root:
                return False
            root_key = (store.root, notebook_id)
            with store.transaction(write=True) as conn:
                nb = require_notebook(conn, notebook_id)
                if not check_auto_extract_eligibility(conn, notebook_id, str(nb["title"]))[0]:
                    return False
                row = conn.execute(
                    "SELECT m.created_at FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                    "WHERE c.notebook_id=? AND m.id=? AND m.role='assistant' AND m.status='complete'",
                    (notebook_id, assistant_id),
                ).fetchone()
                if row is None or row[0] <= memory_window_start(conn, notebook_id):
                    return False
                target = resolve_memory_llm_target(conn)
                if target is None:
                    return False
                revision = _recipient_revision(conn, store, notebook_id, target)
                pending = _pending(conn, notebook_id)
                if assistant_id in pending.manual_ids:
                    return False
                if pending.revision != revision:
                    pending = _PendingTurns(revision=revision, start=row[0], manual_ids=pending.manual_ids)
                if assistant_id not in pending.ids and row[0] >= pending.start:
                    pending.ids = [*pending.ids, assistant_id][-16:]
                    _save_pending(conn, notebook_id, pending)
                if len(pending.ids) < AUTO_EXTRACT_MIN_TURNS:
                    return False
    except Exception:
        return False

    def _run_once() -> None:
        try:
            with manager.lease() as leased_store:
                if leased_store is not store:
                    return
                asyncio.run(extract_course_memory_facts(leased_store, notebook_id, revision=revision))
        except (Exception, asyncio.CancelledError) as exc:
            logger.debug("Background V2-5 memory extraction skipped for %s: %s", notebook_id, exc)

    context = copy_context()

    def _admitted() -> None:
        context.run(_run_once)

    with _EXTRACT_LOCK_GUARD:
        if root_key in _EXTRACT_INFLIGHT:
            _EXTRACT_INFLIGHT[root_key] = _admitted
            return False
        # Even an empty model response can leave all previewed text unchanged.
        _PREVIEWS.get(store, {}).pop(notebook_id, None)
        _EXTRACT_INFLIGHT[root_key] = None

    return _start_extraction_worker(root_key, _admitted)


def build_course_memory_prompt_context(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    query: str,
    deliberate_guidance: bool = False,
) -> tuple[str, list[str]]:
    """Build compact L3 + relevant L2 memory context for chat prompts (replaces random 3-Q&A list).

    Returns (prompt_block, surfaced_fact_ids).
    """
    profile = get_course_learning_profile(conn, notebook_id)
    if not profile.memory_enabled:
        return "", []

    active_facts = [f for f in profile.facts if f.status in ("pinned", "active")]
    weak_topics = [
        m for m in profile.topic_masteries
        if m.mistake_count > 0 or (m.attempt_count > 0 and m.mastery_score < 0.70)
    ][:4]
    summary_md = profile.summary.summary_markdown.strip()

    if not active_facts and not weak_topics and not summary_md:
        return "", []

    # Score L2 facts against current query to surface relevant blind spots first
    q_grams = set(extract_char_ngrams(query).keys()) if query.strip() else set()
    scored_facts: list[tuple[float, CourseMemoryFactResponse]] = []
    for fact in active_facts:
        f_grams = set(extract_char_ngrams(f"{fact.topic} {fact.fact_text}").keys())
        overlap = len(q_grams & f_grams) / max(1, min(len(q_grams), len(f_grams))) if q_grams and f_grams else 0.0
        pin_bonus = 0.35 if fact.status == "pinned" else 0.0
        scored_facts.append((overlap + pin_bonus, fact))
    scored_facts.sort(key=lambda item: (-item[0], -item[1].evidence_count))
    top_facts = [f for _, f in scored_facts[:5]]

    lines: list[str] = ["## 本课程学情简报与已记录盲区（仅供教学参考，绝不可作为教材引用依据）"]
    if profile.days_until_exam is not None and profile.days_until_exam >= 0:
        lines.append(f"- 距离本课目标考试还有 {profile.days_until_exam} 天（{profile.exam_date}）。")
    if summary_md and profile.summary.user_locked:
        lines.append(f"- 学生确认的学情简报：\n{summary_md[:600]}")
    if top_facts:
        lines.append("- 待巩固盲区与易混点：")
        for f in top_facts:
            pin = "[置顶]" if f.status == "pinned" else ""
            recency = f"{f.days_ago}天前" if f.days_ago > 0 else "今日"
            lines.append(f"  - {pin}{f.topic}：{f.fact_text}（{recency}，{f.evidence_count}次证据）")
    if weak_topics:
        weak_str = "；".join(
            f"{m.topic}({int(round(m.mastery_score * 100))}%{'/' + m.top_reasons[0] if m.top_reasons else ''})"
            for m in weak_topics
        )
        lines.append(f"- 规则统计薄弱考点：{weak_str}")

    if deliberate_guidance:
        lines.append(
            "- 【主动巩固模式已开启】：若本次提问涉及上述盲区或薄弱考点，请在正常解答后自然点破易混边界，"
            "并在合适位置附带 1 道 10 秒快速辨析或反例小问帮助加深印象；若当前问题与盲区无关则正常作答。"
        )
    else:
        lines.append(
            "- 【温和关联提醒（默认）】：仅当本次提问自然触及上述盲区或薄弱考点时，顺带用 1 句话温和提醒易混前提或常见失误，不要生硬打断主线或强行出题。"
        )

    block = "\n".join(lines).strip()
    if len(block) > 1200:
        block = block[:1196].rstrip() + "…"
    return block, [f.id for f in top_facts]


def build_forge_weakness_focus_prompt(conn: sqlite3.Connection, notebook_id: str) -> str:
    """Build a compact weakness weighting instruction block for Forge Exam/Quiz/Flashcards."""
    facts = [
        f for f in list_course_memory_facts(conn, notebook_id)
        if f.status in ("pinned", "active") and f.fact_kind != "strength"
    ]
    masteries = [
        m for m in compute_course_topic_masteries(conn, notebook_id)
        if m.mistake_count > 0 or (m.attempt_count > 0 and m.mastery_score < 0.72)
    ]
    if not facts and not masteries:
        return ""

    lines = ["## 本课薄弱点与对话盲区优先覆盖（请提高以下考点与易混边界的命题权重）"]
    for f in facts[:6]:
        pin = "【高优先】" if f.status == "pinned" else ""
        lines.append(f"- {pin}{f.topic}：{f.fact_text}")
    for m in masteries[:6]:
        reasons = f"（高频错因：{'/'.join(m.top_reasons)}）" if m.top_reasons else ""
        lines.append(f"- {m.topic}：当前掌握度 {int(round(m.mastery_score * 100))}%，活跃错题 {m.mistake_count} 道{reasons}")
    text = "\n".join(lines).strip()
    return text[:900]


_CHAT_GAP_SKIP_PREFIXES: tuple[str, ...] = (
    "请对我进行「",
    "我刚复习完「",
    "请结合本课资料，系统精讲「",
    "请结合本课资料，梳理「",
    "请帮我把整门课",
    "帮我总结一下全部",
)

_CHAT_PROBLEM_CUE_RE = re.compile(
    r"不会|不懂|没懂|搞不懂|搞混|混淆|老搞混|易混|错在哪|哪里错|算不对|做错了|做错|选错了|答错了|"
    r"卡住|卡壳|为什么不是|不是应该|没理解|不理解|疑惑|怎么啥也没|为啥.*空|为什么.*空|怎么报错|报.*错|"
    r"求解|求证|怎么算|怎么求|怎么推导|怎么证明|怎么解|怎么判断|怎么分解|老是忘|记不住|"
    r"\b(?:stuck|confused|got it wrong|why does.*fail|keep mixing up)\b",
    re.IGNORECASE,
)

_CHAT_POSITIVE_OR_NON_GAP_RE = re.compile(
    r"已经做对|做对了|答对了|我已经会|已经懂了|已经掌握|给同学|发一句|抄一句|在哪一页|哪页讲|"
    r"第几页|目录|总结一下|帮我复习一下|给我一句话定义|只需.*定义",
    re.IGNORECASE,
)

_CHAT_HARD_MISTAKE_CUE_RE = re.compile(
    r"做错了|答错了|选错了|错在哪|哪里错|不会|不懂|没懂|搞不懂|搞混|混淆|卡住|卡壳|算不对|没理解|不理解",
    re.IGNORECASE,
)

_CHAT_STRONG_EXAM_CUE_RE = re.compile(
    r"错在哪|哪里错|算不对|做错了|答错了|卡住|卡壳|不会|不懂|没懂|搞不懂|搞混|错题",
    re.IGNORECASE,
)

_CHAT_CONFUSION_CUE_RE = re.compile(
    r"混淆|搞混|易混|老搞混|keep mixing up",
    re.IGNORECASE,
)

_CHAT_ADMIN_ONLY_RE = re.compile(
    r"^(?:你好|您好|hi|hello|谢谢|感谢|好的|明白|懂了|知道了|ok|okay)[!！。.\s]*$",
    re.IGNORECASE,
)


def _candidate_min_len(cand_key: str) -> int:
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in cand_key)
    return 2 if has_cjk else 3


def detect_and_record_chat_question_gaps(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    conversation_id: str,
    assistant_message_id: str,
    question: str,
    answer_text: str = "",
) -> list[str]:
    """Zero-LLM real-time radar hook: auto-tag matching concept nodes ONLY when a student
    genuinely signals a mistake, confusion, or stuck problem in chat (never on bare `?` or
    already-correct review/definition lookups).
    """
    q_clean = _WHITESPACE_RE.sub(" ", str(question or "")).strip()
    if len(q_clean) < 4 or _CHAT_ADMIN_ONLY_RE.match(q_clean):
        return []
    if any(q_clean.startswith(prefix) for prefix in _CHAT_GAP_SKIP_PREFIXES):
        return []

    has_hard_mistake = bool(_CHAT_HARD_MISTAKE_CUE_RE.search(q_clean))
    if _CHAT_POSITIVE_OR_NON_GAP_RE.search(q_clean) and not has_hard_mistake:
        return []

    has_problem_cue = bool(_CHAT_PROBLEM_CUE_RE.search(q_clean))
    if not has_problem_cue:
        return []

    node_matchers = _load_concept_node_matchers(conn, notebook_id)
    if not node_matchers:
        return []

    q_key = _topic_match_key(q_clean)
    strong_exam_cue = bool(_CHAT_STRONG_EXAM_CUE_RE.search(q_clean))
    a_head_key = _topic_match_key(str(answer_text or "")[:600]) if strong_exam_cue else ""

    # Score matches: direct hit in question beats answer-assisted hit; longer specific title beats shorter
    scored: list[tuple[int, int, str, str]] = []
    for node_id, title, aliases in node_matchers:
        best_tier = 0
        best_len = 0
        for cand in [title, *aliases]:
            ckey = _topic_match_key(cand)
            if len(ckey) < _candidate_min_len(ckey):
                continue
            if ckey in q_key:
                if best_tier < 2 or (best_tier == 2 and len(ckey) > best_len):
                    best_tier = 2
                    best_len = len(ckey)
            elif a_head_key and ckey in a_head_key:
                if best_tier < 1 or (best_tier == 1 and len(ckey) > best_len):
                    best_tier = 1
                    best_len = len(ckey)
        if best_tier > 0:
            scored.append((best_tier, best_len, node_id, title))

    if not scored:
        return []

    scored.sort(key=lambda item: (-item[0], -item[1], item[3]))
    matched = scored[:2]

    snippet = q_clean if len(q_clean) <= 110 else q_clean[:109].rstrip() + "…"
    fact_kind: FactKind = "misconception" if _CHAT_CONFUSION_CUE_RE.search(q_clean) else "blind_spot"
    fact_text = f"日常提问暴露疑点：「{snippet}」"
    if len(fact_text) > MAX_FACT_CHARS:
        fact_text = fact_text[: MAX_FACT_CHARS - 1].rstrip() + "…"
    now_iso = utc_now()
    new_ref = MemoryFactRef(
        kind="message",
        id=str(assistant_message_id or conversation_id or uuid4()),
        label="日常提问自动标记",
    )

    tagged_node_ids: list[str] = []
    for _tier, _clen, node_id, node_title in matched:
        existing_rows = conn.execute(
            "SELECT id, fact_text, status, evidence_count, refs_json, user_edited "
            "FROM course_memory_facts "
            "WHERE notebook_id = ? AND concept_node_id = ? "
            "ORDER BY updated_at DESC",
            (notebook_id, node_id),
        ).fetchall()

        target_row = None
        for er in existing_rows:
            refs = _parse_refs_json(er["refs_json"])
            if any(r.label == "日常提问自动标记" for r in refs):
                target_row = er
                break

        if target_row is not None:
            existing_refs = _parse_refs_json(target_row["refs_json"])
            if any(r.kind == new_ref.kind and r.id == new_ref.id for r in existing_refs):
                continue
            if str(target_row["status"]) == "resolved" and not has_hard_mistake:
                continue
            existing_refs.append(new_ref)
            merged_refs = [r.model_dump() for r in existing_refs[-6:]]
            next_status = "pinned" if str(target_row["status"]) == "pinned" else "active"
            next_text = str(target_row["fact_text"]) if int(target_row["user_edited"] or 0) == 1 else fact_text
            conn.execute(
                "UPDATE course_memory_facts "
                "SET fact_text = ?, fact_kind = ?, status = ?, evidence_count = evidence_count + 1, "
                "    refs_json = ?, last_reinforced_at = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    next_text,
                    fact_kind,
                    next_status,
                    json.dumps(merged_refs, ensure_ascii=False),
                    now_iso,
                    now_iso,
                    str(target_row["id"]),
                ),
            )
        else:
            conn.execute(
                "INSERT INTO course_memory_facts "
                "  (id, notebook_id, topic, fact_text, fact_kind, status, confidence, evidence_count, "
                "   refs_json, concept_node_id, user_edited, last_reinforced_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'active', 0.72, 1, ?, ?, 0, ?, ?, ?)",
                (
                    str(uuid4()),
                    notebook_id,
                    node_title,
                    fact_text,
                    fact_kind,
                    json.dumps([new_ref.model_dump()], ensure_ascii=False),
                    node_id,
                    now_iso,
                    now_iso,
                    now_iso,
                ),
            )
        tagged_node_ids.append(node_id)

    return tagged_node_ids


def record_chat_question_gaps_sync(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    conversation_id: str,
    assistant_message_id: str,
    question: str,
    answer_text: str = "",
) -> list[str]:
    """Thread-safe wrapper invoked asynchronously after a chat turn finishes."""
    try:
        with manager.lease() as store:
            if store.root != initial_root:
                return []
            with store.transaction(write=True) as conn:
                return detect_and_record_chat_question_gaps(
                    conn,
                    notebook_id,
                    conversation_id=conversation_id,
                    assistant_message_id=assistant_message_id,
                    question=question,
                    answer_text=answer_text,
                )
    except Exception:
        logger.debug("Chat question gap auto-tagging failed for notebook %s", notebook_id, exc_info=True)
        return []


# ---------------------------------------------------------------------------
# FastAPI Router (L1/L2/L3 Learning Profile)
# ---------------------------------------------------------------------------

router = APIRouter(tags=["learning-profile"])


@router.get(
    "/notebooks/{notebook_id}/learning-profile",
    response_model=CourseLearningProfileResponse,
)
def get_learning_profile_route(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> CourseLearningProfileResponse:
    with store.transaction(write=False) as conn:
        return get_course_learning_profile(conn, str(notebook_id))


class MemoryExtractionPreview(BaseModel):
    recipient: str
    revision: str


class MemoryExtractionConfirmation(BaseModel):
    revision: StrictStr = Field(min_length=64, max_length=64)


def _require_idle(key: _CourseKey) -> None:
    if key in _EXTRACT_INFLIGHT:
        raise WorkspaceError(409, "memory_extract_busy", "正在整理本课学情，请稍后重新预览。")


@router.post(
    "/notebooks/{notebook_id}/learning-profile/extract/preview",
    dependencies=[Depends(verify_workspace_action)],
)
def preview_memory_extraction(
    notebook_id: UUID, store: WorkspaceStore = Depends(get_workspace),
) -> MemoryExtractionPreview:
    nb_id = str(notebook_id)
    key = (store.root, nb_id)
    # Mark the start of the read: another preview or an automatic batch may
    # supersede it even if that batch finishes before the snapshot is ready.
    with _EXTRACT_LOCK_GUARD:
        _require_idle(key)
        previews = _PREVIEWS.setdefault(store, {})
        marker = _Approval(secrets.token_hex(32), "", "")
        previews[nb_id] = marker
    try:
        with store.transaction(write=False) as conn:
            require_notebook(conn, nb_id)
            if not resolve_effective_learning_profile(conn, nb_id).memory_enabled:
                raise WorkspaceError(409, "memory_disabled", "本课学习记忆已关闭，请先在学习偏好或课程规则中开启。")
            target = resolve_memory_llm_target(conn)
            if target is None:
                raise WorkspaceError(409, "memory_target_unavailable", "学情模型不可用，请检查学情整理小模型或默认主模型。")
            recipient = _recipient_revision(conn, store, nb_id, target)
            content = _content_revision(_extraction_input(conn, nb_id, None)[0])
    except Exception:
        with _EXTRACT_LOCK_GUARD:
            if previews.get(nb_id) is marker:
                del previews[nb_id]
        raise
    with _EXTRACT_LOCK_GUARD:
        _require_idle(key)
        if previews.get(nb_id) is not marker:
            raise _changed()
        previews[nb_id] = _Approval(marker.token, recipient, content)
    return MemoryExtractionPreview(recipient=target.display_label, revision=marker.token)


@router.post(
    "/notebooks/{notebook_id}/learning-profile/extract",
    response_model=ExtractLearningProfileResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def extract_learning_profile_route(
    notebook_id: UUID,
    confirmation: MemoryExtractionConfirmation,
    force: bool = Query(default=True),
    store: WorkspaceStore = Depends(get_workspace),
) -> ExtractLearningProfileResponse:
    nb_id = str(notebook_id)
    key = (store.root, nb_id)
    # Claim before any I/O. A stale request cannot burn a newer preview.
    with _EXTRACT_LOCK_GUARD:
        _require_idle(key)
        previews = _PREVIEWS.get(store, {})
        approval = previews.get(nb_id)
        if not force or not approval or approval.token != confirmation.revision:
            raise _changed()
        del previews[nb_id]
        _EXTRACT_INFLIGHT[key] = None
    try:
        return await extract_course_memory_facts(
            store, nb_id, force=True, revision=approval.recipient, approved_content=approval.content,
        )
    finally:
        followup = _next_extraction(key)
        if followup is not None:
            _start_extraction_worker(key, followup)


@router.put(
    "/notebooks/{notebook_id}/learning-profile/summary",
    response_model=CourseProfileSummaryResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def update_learning_profile_summary_route(
    notebook_id: UUID,
    payload: UpdateProfileSummaryPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> CourseProfileSummaryResponse:
    nb_id = str(notebook_id)
    now_iso = utc_now()
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        existing = conn.execute(
            "SELECT last_extracted_at, last_extracted_message_created_at, last_extracted_turn_count, updated_at "
            "FROM course_profile_summaries WHERE notebook_id = ?",
            (nb_id,),
        ).fetchone()
        # Explicit null means the editor opened before any summary existed.
        if "base_updated_at" in payload.model_fields_set:
            current = str(existing["updated_at"]) if existing else None
            if payload.base_updated_at != current:
                raise WorkspaceError(409, "summary_changed", "简报已更新，请先核对最新内容。")
        if not payload.user_locked and not payload.summary_markdown.strip():
            return rebuild_course_profile_summary(conn, nb_id, force_unlocked=True)
        conn.execute(
            "INSERT INTO course_profile_summaries "
            "  (notebook_id, summary_markdown, user_locked, last_extracted_at, last_extracted_message_created_at, last_extracted_turn_count, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(notebook_id) DO UPDATE SET "
            "  summary_markdown = excluded.summary_markdown, "
            "  user_locked = excluded.user_locked, "
            "  updated_at = excluded.updated_at",
            (
                nb_id,
                payload.summary_markdown.strip(),
                1 if payload.user_locked else 0,
                existing["last_extracted_at"] if existing else None,
                existing["last_extracted_message_created_at"] if existing else None,
                int(existing["last_extracted_turn_count"] or 0) if existing else 0,
                now_iso,
            ),
        )
        return CourseProfileSummaryResponse(
            notebook_id=nb_id,
            summary_markdown=payload.summary_markdown.strip(),
            user_locked=bool(payload.user_locked),
            last_extracted_at=str(existing["last_extracted_at"]) if existing and existing["last_extracted_at"] else None,
            last_extracted_turn_count=int(existing["last_extracted_turn_count"] or 0) if existing else 0,
            updated_at=now_iso,
        )


@router.post(
    "/notebooks/{notebook_id}/learning-profile/facts",
    response_model=CourseMemoryFactResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def create_memory_fact_route(
    notebook_id: UUID,
    payload: CreateMemoryFactPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> CourseMemoryFactResponse:
    nb_id = str(notebook_id)
    now_iso = utc_now()
    fact_id = str(uuid4())
    topic = _normalize_topic(payload.topic)
    fact_text = sanitize_fact_text(payload.fact_text)
    if not topic or not fact_text:
        raise WorkspaceError(422, "invalid_input", "请填写有效的考点名称与盲区描述。")

    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        node_id = payload.concept_node_id.strip() if payload.concept_node_id else None
        if node_id:
            node_exists = conn.execute(
                "SELECT 1 FROM course_concept_nodes WHERE id = ? AND notebook_id = ?",
                (node_id, nb_id),
            ).fetchone()
            if node_exists is None:
                node_id = None
        else:
            node_id = _match_topic_to_concept_node(topic, _load_concept_node_matchers(conn, nb_id))
        refs = [MemoryFactRef(kind="manual", id=fact_id, label="手动添加")]
        conn.execute(
            "INSERT INTO course_memory_facts "
            "  (id, notebook_id, topic, fact_text, fact_kind, status, confidence, evidence_count, "
            "   refs_json, concept_node_id, user_edited, last_reinforced_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 0.9, 1, ?, ?, 1, NULL, ?, ?)",
            (
                fact_id,
                nb_id,
                topic,
                fact_text,
                payload.fact_kind,
                payload.status,
                json.dumps([r.model_dump() for r in refs], ensure_ascii=False),
                node_id,
                now_iso,
                now_iso,
            ),
        )
        rebuild_course_profile_summary(conn, nb_id)
        row = conn.execute("SELECT * FROM course_memory_facts WHERE id = ?", (fact_id,)).fetchone()
        assert row is not None
        return _row_to_fact(row)


@router.patch(
    "/notebooks/{notebook_id}/learning-profile/facts/{fact_id}",
    response_model=CourseMemoryFactResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def patch_memory_fact_route(
    notebook_id: UUID,
    fact_id: UUID,
    payload: PatchMemoryFactPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> CourseMemoryFactResponse:
    nb_id = str(notebook_id)
    fid = str(fact_id)
    now_iso = utc_now()
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        row = conn.execute(
            "SELECT * FROM course_memory_facts WHERE id = ? AND notebook_id = ?",
            (fid, nb_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "not_found", "未找到对应的学情盲区条目。")

        next_topic = _normalize_topic(payload.topic) if payload.topic is not None else str(row["topic"])
        next_text = sanitize_fact_text(payload.fact_text) if payload.fact_text is not None else str(row["fact_text"])
        next_kind = payload.fact_kind if payload.fact_kind is not None else str(row["fact_kind"])
        next_status = payload.status if payload.status is not None else str(row["status"])
        next_user_edited = 1 if (payload.fact_text is not None or payload.topic is not None) else int(row["user_edited"])
        next_node_id = row["concept_node_id"]
        if payload.concept_node_id is not None:
            cleaned_nid = payload.concept_node_id.strip()
            if cleaned_nid:
                exists = conn.execute(
                    "SELECT 1 FROM course_concept_nodes WHERE id = ? AND notebook_id = ?",
                    (cleaned_nid, nb_id),
                ).fetchone()
                next_node_id = cleaned_nid if exists else None
            else:
                next_node_id = None

        conn.execute(
            "UPDATE course_memory_facts "
            "SET topic = ?, fact_text = ?, fact_kind = ?, status = ?, concept_node_id = ?, "
            "    user_edited = ?, updated_at = ? "
            "WHERE id = ? AND notebook_id = ?",
            (next_topic, next_text, next_kind, next_status, next_node_id, next_user_edited, now_iso, fid, nb_id),
        )
        rebuild_course_profile_summary(conn, nb_id)
        updated = conn.execute("SELECT * FROM course_memory_facts WHERE id = ?", (fid,)).fetchone()
        assert updated is not None
        return _row_to_fact(updated)


@router.delete(
    "/notebooks/{notebook_id}/learning-profile/facts/{fact_id}",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def delete_memory_fact_route(
    notebook_id: UUID,
    fact_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> None:
    nb_id = str(notebook_id)
    fid = str(fact_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        cur = conn.execute(
            "DELETE FROM course_memory_facts WHERE id = ? AND notebook_id = ?",
            (fid, nb_id),
        )
        if cur.rowcount == 0:
            raise WorkspaceError(404, "not_found", "未找到对应的学情盲区条目。")
        rebuild_course_profile_summary(conn, nb_id)
