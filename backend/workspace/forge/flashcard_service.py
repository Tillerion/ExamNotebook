"""FSRS spaced-repetition Flashcard Deck service (Forge Stage 2)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import hashlib
import json
import math
import sqlite3
from typing import Any
import uuid

from fsrs import Card, Rating, Scheduler, State
from pydantic import ValidationError

from .selection import collect_selection, finish_selection, selected_generation, selection_coverage
from .quiz_budget import quiz_request
from ..common import WorkspaceError
from ..db import WorkspaceStore, utc_now
from ..preferences import load_global_learning_settings, resolve_effective_learning_profile, save_global_learning_settings
from .evidence_citations import generated_citations, source_names
from .grounding import (
    ConfirmedSources,
    CONDENSED_TYPESETTING_RULES,
    DIFFICULTY_DESCRIPTIONS,
    EXAM_CRAFT_RUBRIC,
    collect_course_evidence,
    resolve_target_grounding_budget,
)
from . import llm_bridge
from .llm_bridge import (
    call_forge_llm_with_runtime,
    resolve_forge_provider_runtime,
    try_parse_json_object,
)
from .models import (
    FlashcardCreateRequest,
    FlashcardDeckResponse,
    FlashcardPlanRequest,
    FlashcardGenerateRequest,
    FlashcardResponse,
    FlashcardReviewRequest,
    FlashcardUpdateRequest,
)

from .study_hints import STUDY_HINT_INSTRUCTION, clean_flashcard_hint, has_cloze_answer

_SCHEDULER = Scheduler()

RATING_MAP: dict[int, Rating] = {
    1: Rating.Again,
    2: Rating.Hard,
    3: Rating.Good,
    4: Rating.Easy,
}

FLASHCARD_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "has_more": {"type": "boolean"},
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "card_type": {"type": "string", "enum": ["qa", "cloze"]},
                    "front": {"type": "string"},
                    "back": {"type": "string"},
                    "hint": {"type": "string"},
                    "source_citation": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["card_type", "front", "back", "hint", "source_citation", "tags"],
            },
        },
    },
    "required": ["has_more", "cards"],
}

_FLASHCARD_BATCH_SIZE = 25
_FLASHCARD_MAX_TOTAL = 200

FOCUS_TAG_DESCRIPTIONS: dict[str, str] = {
    "core_keypoints": "核心高频考点（聚焦必考结论、核心判断与高分要点，精炼不冗余）",
    "concepts": "基础概念与定义（系统覆盖核心术语、定义边界、前提假设与分类）",
    "formulas": "公式与定理推导（聚焦数学表达式、推导前提、变量含义与适用条件）",
    "pitfalls": "易错辨析与细节（聚焦易混淆概念对比、常见陷阱、边界特例与反例）",
}


def _format_interval(now_dt: datetime, due_dt: datetime) -> str:
    delta_sec = max(0, int((due_dt - now_dt).total_seconds()))
    if delta_sec < 60:
        return "马上"
    if delta_sec < 3600:
        return f"{max(1, round(delta_sec / 60))} 分钟"
    if delta_sec < 86400:
        return f"{max(1, round(delta_sec / 3600))} 小时"
    days = round(delta_sec / 86400)
    if days < 30:
        return f"{max(1, days)} 天"
    if days < 365:
        return f"{round(days / 30, 1)} 个月"
    return f"{round(days / 365, 1)} 年"


def _load_fsrs_card(row: sqlite3.Row) -> Card | None:
    # A blank legacy state can only represent an unreviewed card. A read error
    # must never silently replace a learner's existing schedule with a fresh card.
    try:
        data = json.loads(row["fsrs_state_json"] or "{}")
        if data == {} and not row["reps"]:
            return Card()
        card = Card.from_dict(data)
        if card.state != State.Review and (type(data["step"]) is not int or card.step < 0):
            return None
        if card.stability is not None and (not math.isfinite(card.stability) or card.stability <= 0):
            return None
        if card.difficulty is not None and not 1 <= card.difficulty <= 10:
            return None
        if card.due.utcoffset() is None:
            return None
        if row["reps"] and (card.last_review is None or card.last_review.utcoffset() is None
                            or card.stability is None or card.difficulty is None):
            return None
        return card
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def _preview_next_intervals(card: Card, now_dt: datetime) -> dict[str, str]:
    previews: dict[str, str] = {}
    card_dict = card.to_dict()
    for code, rating in RATING_MAP.items():
        probe = Card.from_dict(card_dict)
        next_card, _ = _SCHEDULER.review_card(probe, rating, review_datetime=now_dt)
        previews[str(code)] = _format_interval(now_dt, next_card.due)
    return previews


def _row_to_flashcard(row: sqlite3.Row, *, now_dt: datetime, with_intervals: bool = False) -> FlashcardResponse:
    due_str = str(row["due_at"])
    is_due = due_str <= now_dt.isoformat()
    intervals: dict[str, str] = {}
    if with_intervals:
        card = _load_fsrs_card(row)
        if card is not None:
            intervals = _preview_next_intervals(card, now_dt)
    return FlashcardResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        card_type=row["card_type"],
        front=str(row["front"]),
        back=str(row["back"]),
        hint=str(row["hint"]),
        source_citation=str(row["source_citation"] or ""),
        source_id=row["source_id"],
        tags=json.loads(row["tags_json"] or "[]"),
        difficulty=row["difficulty"],
        due_at=due_str,
        reps=int(row["reps"]),
        lapses=int(row["lapses"]),
        state=int(row["state"]),
        is_due=is_due,
        next_intervals=intervals,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _extra_today(conn: sqlite3.Connection, notebook_id: str, day: str) -> int:
    row = conn.execute("SELECT value_json FROM workspace_settings WHERE key = ?",
                       ("flashcard_extra:" + notebook_id,)).fetchone()
    if row:
        data = json.loads(row["value_json"])
        if data["day"] == day:
            return data["extra"]
    return 0


def update_flashcard_plan(
    conn: sqlite3.Connection, notebook_id: str, request: FlashcardPlanRequest,
) -> FlashcardDeckResponse:
    # Compare and write in the same BEGIN IMMEDIATE transaction. Replaying +20
    # (including after a lost response) must never grant another twenty cards.
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    settings = load_global_learning_settings(conn)
    limit = settings.flashcard_daily_new_limit
    extra = _extra_today(conn, notebook_id, day)
    if (day, limit, extra) != (request.day, request.base_limit, request.base_extra):
        raise WorkspaceError(409, "plan_changed", "学习日或额度已变化，请核对最新计划。")
    if request.choice == "extra":
        if not limit:
            raise WorkspaceError(409, "unlimited", "当前新卡不限量，无需加练。")
        conn.execute(
            "INSERT OR REPLACE INTO workspace_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
            ("flashcard_extra:" + notebook_id, json.dumps({"day": day, "extra": extra + 20}), utc_now()),
        )
    else:
        settings.flashcard_daily_new_limit = request.choice
        save_global_learning_settings(conn, settings)
    return get_flashcard_deck(conn, notebook_id, now_dt=now)


def compute_due_flashcards_snapshot(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    now_dt: datetime | None = None,
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], list[sqlite3.Row], int, int]:
    """Return (all_rows, due_queue_rows, new_rows, daily_new_limit, reviewed_today).

    Enforces daily_new_limit across the entire UTC day by subtracting distinct cards
    whose first-ever review happened today!
    """
    now_dt = now_dt or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    today_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    profile = resolve_effective_learning_profile(conn, notebook_id)
    daily_new_limit = profile.flashcard_daily_new_limit

    reviewed_today = int(
        conn.execute(
            "SELECT COUNT(*) FROM forge_flashcard_reviews WHERE notebook_id = ? AND reviewed_at >= ?",
            (notebook_id, today_start),
        ).fetchone()[0]
    )
    introduced_today = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT card_id
                FROM forge_flashcard_reviews
                WHERE notebook_id = ?
                GROUP BY card_id
                HAVING MIN(reviewed_at) >= ?
            )
            """,
            (notebook_id, today_start),
        ).fetchone()[0]
    )
    extra = _extra_today(conn, notebook_id, now_dt.date().isoformat())
    remaining_new_quota = max(0, daily_new_limit + extra - introduced_today) if daily_new_limit else None

    rows = conn.execute(
        """
        SELECT * FROM forge_flashcards
        WHERE notebook_id = ?
        ORDER BY due_at ASC, created_at DESC
        """,
        (notebook_id,),
    ).fetchall()

    due_review_rows = [r for r in rows if int(r["reps"]) > 0 and str(r["due_at"]) <= now_iso]
    new_rows = [r for r in rows if int(r["reps"]) == 0]
    due_queue_rows = due_review_rows + new_rows[:remaining_new_quota]
    return rows, due_queue_rows, new_rows, daily_new_limit, reviewed_today


def flashcard_deck_title(conn: sqlite3.Connection, notebook_id: str) -> str:
    row = conn.execute("SELECT title, forge_deck_title FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
    if row is None:
        return "FSRS 闪卡盒"
    return str(row["forge_deck_title"] or f"{row['title']} · FSRS 闪卡盒")


def get_flashcard_deck(
    conn: sqlite3.Connection, notebook_id: str, *, now_dt: datetime | None = None,
) -> FlashcardDeckResponse:
    now_dt = now_dt or datetime.now(timezone.utc)
    day = now_dt.date().isoformat()
    rows, due_queue_rows, new_rows, daily_new_limit, reviewed_today = compute_due_flashcards_snapshot(
        conn, notebook_id, now_dt=now_dt
    )

    due_queue = [_row_to_flashcard(r, now_dt=now_dt, with_intervals=True) for r in due_queue_rows]
    all_cards = [_row_to_flashcard(r, now_dt=now_dt, with_intervals=False) for r in rows]

    return FlashcardDeckResponse(
        study_day=day,
        extra_today=_extra_today(conn, notebook_id, day),
        title=flashcard_deck_title(conn, notebook_id),
        cards=all_cards,
        due_queue=due_queue,
        daily_new_limit=daily_new_limit,
        reviewed_today=reviewed_today,
        due_count=len(due_queue),
        new_count=len(new_rows),
    )


def _validate_card_text(card_type: str, front: str, back: str) -> None:
    if not front.strip() or not back.strip():
        raise WorkspaceError(422, "invalid_flashcard", "闪卡正面和背面不能留空。")
    if card_type == "cloze" and not has_cloze_answer(front):
        raise WorkspaceError(422, "invalid_flashcard", "挖空卡正面请用 {{c1::关键词}} 标记答案。")


def create_flashcard(
    conn: sqlite3.Connection,
    notebook_id: str,
    req: FlashcardCreateRequest,
) -> FlashcardResponse:
    _validate_card_text(req.card_type, req.front, req.back)
    if req.source_id:
        src_ok = conn.execute(
            "SELECT 1 FROM sources WHERE id = ? AND notebook_id = ?",
            (req.source_id, notebook_id),
        ).fetchone()
        if src_ok is None:
            raise WorkspaceError(404, "source_not_found", "所选来源不属于当前课程。")
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    card = Card()
    card_dict = card.to_dict()
    card_id = str(uuid.uuid4())
    clean_tags = [str(t).strip()[:30] for t in req.tags if str(t).strip()][:10]
    conn.execute(
        """
        INSERT INTO forge_flashcards (
            id, notebook_id, card_type, front, back, source_citation, source_id,
            tags_json, difficulty, fsrs_state_json, due_at, reps, lapses, state,
            created_at, updated_at, hint
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
        """,
        (
            card_id,
            notebook_id,
            req.card_type,
            req.front.strip(),
            req.back.strip(),
            req.source_citation.strip(),
            req.source_id,
            json.dumps(clean_tags, ensure_ascii=False),
            req.difficulty,
            json.dumps(card_dict, ensure_ascii=False),
            now_iso,
            int(card.state.value) if hasattr(card.state, "value") else int(card.state),
            now_iso,
            now_iso,
            clean_flashcard_hint(req.hint, req.front, req.back),
        ),
    )
    row = conn.execute("SELECT * FROM forge_flashcards WHERE id = ?", (card_id,)).fetchone()
    assert row is not None
    return _row_to_flashcard(row, now_dt=now_dt, with_intervals=True)


def update_flashcard(
    conn: sqlite3.Connection,
    notebook_id: str,
    card_id: str,
    req: FlashcardUpdateRequest,
) -> FlashcardResponse:
    row = conn.execute(
        "SELECT * FROM forge_flashcards WHERE id = ? AND notebook_id = ?",
        (card_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "flashcard_not_found", "未找到对应的闪卡。")

    now_dt = datetime.now(timezone.utc)
    if req.base_updated_at is not None and req.base_updated_at != row["updated_at"]:
        raise WorkspaceError(409, "flashcard_changed", "闪卡已更新，请重新核对后操作。")
    card_type = req.card_type or row["card_type"]
    front = req.front.strip() if req.front is not None else str(row["front"])
    back = req.back.strip() if req.back is not None else str(row["back"])
    if req.front is not None or req.back is not None or req.card_type is not None:
        _validate_card_text(card_type, front, back)
    hint = clean_flashcard_hint(req.hint if req.hint is not None else row["hint"], front, back)
    citation = (
        req.source_citation.strip()
        if req.source_citation is not None
        else str(row["source_citation"] or "")
    )
    tags = req.tags if req.tags is not None else json.loads(row["tags_json"] or "[]")
    clean_tags = [str(t).strip()[:30] for t in tags if str(t).strip()][:10]
    difficulty = req.difficulty or row["difficulty"]

    conn.execute(
        """
        UPDATE forge_flashcards
        SET card_type = ?, front = ?, back = ?, source_citation = ?,
            tags_json = ?, difficulty = ?, updated_at = ?, hint = ?
        WHERE id = ? AND notebook_id = ?
        """,
        (
            card_type,
            front,
            back,
            citation,
            json.dumps(clean_tags, ensure_ascii=False),
            difficulty,
            now_dt.isoformat(),
            hint,
            card_id,
            notebook_id,
        ),
    )
    updated = conn.execute("SELECT * FROM forge_flashcards WHERE id = ?", (card_id,)).fetchone()
    assert updated is not None
    return _row_to_flashcard(updated, now_dt=now_dt, with_intervals=True)


def delete_flashcard(conn: sqlite3.Connection, notebook_id: str, card_id: str) -> None:
    cur = conn.execute(
        "DELETE FROM forge_flashcards WHERE id = ? AND notebook_id = ?",
        (card_id, notebook_id),
    )
    if cur.rowcount == 0:
        raise WorkspaceError(404, "flashcard_not_found", "未找到对应的闪卡。")


def review_flashcard(
    conn: sqlite3.Connection,
    notebook_id: str,
    card_id: str,
    req: FlashcardReviewRequest,
) -> FlashcardResponse:
    row = conn.execute(
        "SELECT * FROM forge_flashcards WHERE id = ? AND notebook_id = ?",
        (card_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "flashcard_not_found", "未找到对应的闪卡。")

    now_dt = datetime.now(timezone.utc)
    # The review row is also the receipt. Its indexed text key retains the
    # original version; reviewed_at is the resulting card version. The write
    # transaction serializes prefix lookup and insert, including concurrent retries.
    if req.request_id:
        prefix = f"offline:{req.request_id}:"
        review_id = prefix + str(req.base_updated_at)
        receipt = conn.execute(
            "SELECT id, notebook_id, card_id, rating, elapsed_ms, reviewed_at "
            "FROM forge_flashcard_reviews WHERE id GLOB ?", (prefix + "*",),
        ).fetchone()
        if receipt is not None:
            if (receipt["id"], receipt["notebook_id"], receipt["card_id"], receipt["rating"],
                    receipt["elapsed_ms"]) != (review_id, notebook_id, card_id, req.rating, req.elapsed_ms):
                raise WorkspaceError(409, "review_request_conflict", "此请求号已用于其他评分，请核对。")
            if receipt["reviewed_at"] != row["updated_at"]:
                raise WorkspaceError(409, "flashcard_changed", "评分已保存，但闪卡随后有更新，请核对。")
            return _row_to_flashcard(row, now_dt=now_dt, with_intervals=True)
    else:
        review_id = str(uuid.uuid4())
    if req.base_updated_at is not None and req.base_updated_at != row["updated_at"]:
        raise WorkspaceError(409, "flashcard_changed", "闪卡已更新，请重新核对后操作。")
    card = _load_fsrs_card(row)
    if card is None:
        raise WorkspaceError(409, "flashcard_state_invalid", "闪卡复习记录异常，本次评分未保存，原记录已保留。")
    rating = RATING_MAP[req.rating]
    next_card, _review_log = _SCHEDULER.review_card(card, rating, review_datetime=now_dt)
    next_dict = next_card.to_dict()

    reps = int(row["reps"]) + 1
    lapses = int(row["lapses"]) + (1 if req.rating == 1 and int(row["reps"]) > 0 else 0)
    state_val = int(next_card.state.value) if hasattr(next_card.state, "value") else int(next_card.state)
    due_iso = next_card.due.isoformat()
    now_iso = now_dt.isoformat()

    conn.execute(
        """
        UPDATE forge_flashcards
        SET fsrs_state_json = ?, due_at = ?, reps = ?, lapses = ?, state = ?, updated_at = ?
        WHERE id = ? AND notebook_id = ?
        """,
        (
            json.dumps(next_dict, ensure_ascii=False),
            due_iso,
            reps,
            lapses,
            state_val,
            now_iso,
            card_id,
            notebook_id,
        ),
    )
    conn.execute(
        """
        INSERT INTO forge_flashcard_reviews (
            id, card_id, notebook_id, rating, elapsed_ms, reviewed_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (review_id, card_id, notebook_id, req.rating, req.elapsed_ms, now_iso),
    )
    updated = conn.execute("SELECT * FROM forge_flashcards WHERE id = ?", (card_id,)).fetchone()
    assert updated is not None
    return _row_to_flashcard(updated, now_dt=now_dt, with_intervals=True)


def _card_front_digest(front: str) -> str:
    normalized = " ".join(front.lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@selected_generation
async def generate_flashcards_batch(
    store: WorkspaceStore,
    notebook_id: str,
    req: FlashcardGenerateRequest,
    *,
    routing=None,
    on_coverage: Callable[[dict[str, Any]], None] | None = None,
    batch_scope_hint: str | None = None,
    on_stage: Any = None,
    confirmed_sources: ConfirmedSources | None = None,
    saved_fronts: frozenset[str] = frozenset(),
    on_batch_saved: Callable[[frozenset[str]], None] | None = None,
    on_batch_write: Callable[[sqlite3.Connection, list[FlashcardResponse], frozenset[str], bool], None] | None = None,
) -> list[FlashcardResponse]:
    if on_stage:
        on_stage("collecting", "正在读取课程资料…", 18, "")
    with store.transaction(write=False) as conn:
        fc_query = " ".join(
            p for p in (*(req.focus_tags or []), req.extra_prompt.strip()) if str(p).strip()
        )
        runtime_target, fc_budget, bundle, selection = collect_selection(
            conn, notebook_id, req, resolve_forge_provider_runtime, collect_course_evidence,
            hint=fc_query, scope_hint=batch_scope_hint, follow_source=req.count_mode == "auto", confirmed_sources=confirmed_sources,
        )
        if routing:
            routing.prepare(conn, runtime_target, None)
        names = source_names(conn, notebook_id)
        weakness_prompt = ""
        if req.focus_weak_points:
            from ..learning_profile import build_forge_weakness_focus_prompt

            weakness_prompt = build_forge_weakness_focus_prompt(conn, notebook_id)

    bundle = await finish_selection(store, notebook_id, routing, bundle, selection, collect_course_evidence)
    if on_coverage:
        on_coverage(selection_coverage(bundle, routing, fc_budget))
    diff_desc = DIFFICULTY_DESCRIPTIONS.get(
        bundle.effective_difficulty, DIFFICULTY_DESCRIPTIONS["default"]
    )
    focus_lines = [
        FOCUS_TAG_DESCRIPTIONS.get(tag, tag)
        for tag in (req.focus_tags or [])
        if str(tag).strip()
    ]
    focus_block = (
        "【制卡侧重点】\n" + "\n".join(f"- {fl}" for fl in focus_lines) + "\n"
        if focus_lines
        else ""
    )
    card_grounding_rule = (
        "自由制卡模式（最高优先级）：用户已显式开启不限课程资料的自由生成模式，请直接依据课程名称与用户补充提示词制作高质量闪卡；严禁以资料不匹配为由拒答。"
        if req.allow_free_generation and bundle.scope_mode == "balanced"
        else "严格要求：所有闪卡必须来源于下方提供的本课已索引资料或会话，禁止虚空编造。"
    )
    sys_prompt = (
        "你是 ExamNotebook Forge 的间隔重复闪卡制作专家。\n"
        f"{card_grounding_rule}\n\n"
        f"{CONDENSED_TYPESETTING_RULES}\n\n"
        f"{EXAM_CRAFT_RUBRIC}\n\n"
        f"【难度要求】{diff_desc}\n"
        f"{focus_block}"
        "支持两种卡型：qa（正面简短提问，背面精准结论与公式）和 cloze（正面用 `{{c1::关键术语或公式}}` 精准挖空，背面给出完整要点与条件）。\n"
        f"{STUDY_HINT_INSTRUCTION}\n"
        "请在 JSON 字段 `has_more` 中如实标记：若资料中仍有尚未覆盖的重要考点值得继续出卡则设为 `true`，若本批已基本覆盖完毕则设为 `false`。"
    )
    if weakness_prompt and bundle.scope_mode == "balanced":
        sys_prompt = f"{sys_prompt}\n\n{weakness_prompt}"

    is_auto = req.count_mode == "auto"
    target_total = _FLASHCARD_MAX_TOTAL if is_auto else max(1, min(_FLASHCARD_MAX_TOTAL, int(req.count)))
    # Retry state contains only normalized front hashes, never prior answers or edited cards.
    target_total -= len(saved_fronts)
    max_batches = max(1, (target_total + _FLASHCARD_BATCH_SIZE - 1) // _FLASHCARD_BATCH_SIZE)
    evidence_ctx = bundle.render_prompt_context(max_chars=fc_budget.max_chars)

    created: list[FlashcardResponse] = []
    seen_fronts = set(saved_fronts)
    generated_fronts_preview: list[str] = []

    for batch_idx in range(1, max_batches + 1):
        remaining = target_total - len(created)
        if remaining <= 0:
            break
        batch_request_count = min(_FLASHCARD_BATCH_SIZE, remaining)
        if is_auto:
            count_instruction = (
                f"当前为「AI 智能按需定数」模式（第 {batch_idx} 批，本批最多输出 {batch_request_count} 张，总上限 {_FLASHCARD_MAX_TOTAL} 张）："
                "请根据资料知识密度与侧重点，自主决定本批真正有价值的精炼闪卡张数——资料精炼则少而精绝不凑数，知识密集则系统拆解并在还有遗漏时将 `has_more` 置为 `true`；"
                "若本批后核心内容已覆盖完毕，请将 `has_more` 置为 `false`。"
            )
        else:
            count_instruction = (
                f"请生成 {batch_request_count} 张精炼高质量闪卡"
                + (
                    f"（共 {target_total} 张目标，当前第 {batch_idx}/{max_batches} 批，已生成 {len(created)} 张）"
                    if max_batches > 1
                    else ""
                )
                + "。"
            )

        dedup_hint = f"此前任务已保存 {len(saved_fronts)} 张，请继续补充新的考点。" if saved_fronts else ""
        if generated_fronts_preview:
            sample = "\n".join(f"- {f}" for f in generated_fronts_preview[-60:])
            dedup_hint = (
                "\n【防重复约束】以下为前几批已制作的闪卡正面，本批必须覆盖尚未涉及的新知识点，严禁重复：\n"
                f"{sample}\n"
            )

        user_prompt = (
            f"课程：{bundle.notebook_title}\n"
            f"{count_instruction}\n"
            f"允许卡型：{', '.join(req.card_types)}。\n"
            + (f"用户补充说明：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
            + dedup_hint
            + "\n"
            + evidence_ctx
        )

        if on_stage:
            if is_auto:
                stage_msg = (
                    f"正在由 {runtime_target.display_label} 智能规划并制作第 {batch_idx} 批闪卡"
                    + (f"（已入库 {len(created)} 张）…" if created else "…")
                )
            elif max_batches > 1:
                stage_msg = (
                    f"正在由 {runtime_target.display_label} 制作第 {batch_idx}/{max_batches} 批闪卡"
                    f"（已入库 {len(created)}/{target_total} 张）…"
                )
            else:
                stage_msg = f"正在由 {runtime_target.display_label} 制作闪卡…"
            on_stage("generating", stage_msg, 48, runtime_target.display_label)

        try:
            with quiz_request(fc_budget):
                fc_plan = llm_bridge.plan_forge_execution(
                    runtime_target,
                    task_profile="batched_list",
                    system_instructions=sys_prompt,
                    user_prompt=user_prompt,
                    estimated_content_tokens=max(1800, min(6000, batch_request_count * 200)),
                    timeout_seconds=600.0,
                )
                with llm_bridge.bind_forge_execution_plan(fc_plan):
                    llm_res = await call_forge_llm_with_runtime(
                        runtime_target,
                        system_instructions=sys_prompt,
                        user_prompt=user_prompt,
                        json_schema=FLASHCARD_JSON_SCHEMA,
                        schema_name="forge_flashcards_batch",
                        timeout_seconds=fc_plan.timeout_seconds,
                        generation_params=fc_plan.to_generation_params(),
                    )
        except WorkspaceError as exc:
            if not seen_fronts:
                raise
            raise WorkspaceError(exc.status, exc.code, f"本次已保存 {len(seen_fronts)} 张。{exc.message}") from exc

        parsed = try_parse_json_object(llm_res.text) or {}
        raw_cards = parsed.get("cards")
        has_more = parsed.get("has_more", False)
        drafts: list[FlashcardCreateRequest] = []
        references = []
        if isinstance(raw_cards, list) and not llm_res.truncated and isinstance(has_more, bool):
            for item in raw_cards:
                if not isinstance(item, dict) or item.get("card_type") not in req.card_types:
                    continue
                try:
                    draft = FlashcardCreateRequest(
                        card_type=item["card_type"], front=item.get("front"), back=item.get("back"),
                        tags=item.get("tags", []),
                        difficulty=bundle.effective_difficulty,
                    )
                    _validate_card_text(draft.card_type, draft.front, draft.back)
                except (ValidationError, WorkspaceError):
                    continue
                key = _card_front_digest(draft.front)
                if key in seen_fronts:
                    continue
                seen_fronts.add(key)
                generated_fronts_preview.append(draft.front.strip()[:60])
                draft.hint = clean_flashcard_hint(item.get("hint"), draft.front, draft.back)
                raw = item.get("source_citation")
                references.append(raw if isinstance(raw, str) and len(raw) <= 300 else "")
                drafts.append(draft)
                if len(drafts) == batch_request_count:
                    break

        if not drafts or (not is_auto and len(drafts) != batch_request_count):
            previous = f"本次已保存 {len(saved_fronts) + len(created)} 张。" if saved_fronts or created else ""
            expected = "至少 1" if is_auto else str(batch_request_count)
            raise WorkspaceError(
                502, "forge_invalid_model_output",
                f"{previous}本批需要 {expected} 张，有效且不重复的闪卡只有 {len(drafts)} 张，本批未入库，请重试。",
            )

        finished = batch_idx == max_batches or (is_auto and (not has_more or len(drafts) < 3))
        with store.transaction(write=True) as conn:
            llm_bridge.require_commit_login(llm_res)
            if routing:
                routing.check(conn)
            resolve = generated_citations(conn, bundle, evidence_ctx, names)
            for draft, raw in zip(drafts, references):
                citation = resolve(raw)
                draft.source_citation = citation if len(citation) <= 300 else ""
            batch = [create_flashcard(conn, notebook_id, draft) for draft in drafts]
            # The persistent queue must commit ownership and cards together, even on process loss.
            if on_batch_write:
                on_batch_write(conn, batch, frozenset(seen_fronts), finished)
        created.extend(batch)
        if on_batch_saved:
            on_batch_saved(frozenset(seen_fronts))

        if finished:
            break

    if on_stage:
        on_stage("saving", f"已完成入库 {len(created)} 张 FSRS 闪卡", 95, runtime_target.display_label)
    return created
