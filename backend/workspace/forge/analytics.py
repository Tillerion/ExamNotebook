"""Pandas-powered learning analytics core shared by FastAPI and CLI scripts (Forge Stage 4)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
from typing import Any

import pandas as pd

from .flashcard_service import compute_due_flashcards_snapshot
from .quiz_service import excluded_tainted_mistake_context


def compute_course_analytics(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    days: int = 14,
) -> dict[str, Any]:
    """Analyze course quiz attempts, mistakes, and FSRS flashcard reviews with Pandas."""
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    since_iso = (now_dt - timedelta(days=max(1, days))).isoformat()
    seven_days_iso = (now_dt - timedelta(days=7)).isoformat()

    nb_row = conn.execute(
        "SELECT id, title FROM notebooks WHERE id = ?", (notebook_id,)
    ).fetchone()
    nb_title = str(nb_row["title"]) if nb_row else ""

    indexed_sources = int(
        conn.execute(
            "SELECT COUNT(*) FROM sources WHERE notebook_id = ? AND index_status = 'ready'",
            (notebook_id,),
        ).fetchone()[0]
    )

    excluded_mistakes, tainted_attempts, regraded_correct = excluded_tainted_mistake_context(
        conn, notebook_id
    )

    attempt_rows = conn.execute(
        """
        SELECT id, question_type, knowledge_point, is_correct, elapsed_ms, created_at
        FROM forge_quiz_attempts
        WHERE notebook_id = ? AND created_at >= ?
        ORDER BY created_at ASC
        """,
        (notebook_id, since_iso),
    ).fetchall()
    filtered_attempts: list[dict[str, Any]] = []
    for r in attempt_rows:
        aid = str(r["id"])
        if aid in tainted_attempts:
            continue
        item = dict(r)
        if aid in regraded_correct:
            item["is_correct"] = 1
        filtered_attempts.append(item)

    mistake_rows = [
        r
        for r in conn.execute(
            """
            SELECT id, knowledge_point, question_type,
                   wrong_count - wrong_count_offset AS wrong_count, retry_correct_count
            FROM forge_mistakes
            WHERE notebook_id = ? AND is_removed = 0 AND (saved_as_good = 0 OR wrong_count > wrong_count_offset)
            """,
            (notebook_id,),
        ).fetchall()
        if str(r["id"]) not in excluded_mistakes
    ]

    card_rows = conn.execute(
        """
        SELECT state, reps, lapses, due_at
        FROM forge_flashcards
        WHERE notebook_id = ?
        """,
        (notebook_id,),
    ).fetchall()

    review_rows = conn.execute(
        """
        SELECT rating, elapsed_ms, reviewed_at
        FROM forge_flashcard_reviews
        WHERE notebook_id = ? AND reviewed_at >= ?
        ORDER BY reviewed_at ASC
        """,
        (notebook_id, since_iso),
    ).fetchall()

    # 1. Pandas DataFrame for quiz attempts & accuracy trend
    attempts_df = pd.DataFrame(
        filtered_attempts,
        columns=["question_type", "knowledge_point", "is_correct", "elapsed_ms", "created_at"],
    )
    total_attempts = int(len(attempts_df))
    overall_accuracy: float | None = None
    accuracy_7d: float | None = None
    accuracy_trend: list[dict[str, Any]] = []
    by_question_type: list[dict[str, Any]] = []

    if total_attempts > 0:
        attempts_df["is_correct"] = pd.to_numeric(attempts_df["is_correct"], errors="coerce").fillna(0)
        attempts_df["dt"] = pd.to_datetime(attempts_df["created_at"], utc=True, errors="coerce")
        attempts_df["date"] = attempts_df["dt"].dt.strftime("%Y-%m-%d")

        overall_accuracy = round(float(attempts_df["is_correct"].mean()), 4)
        recent_7d = attempts_df[attempts_df["created_at"] >= seven_days_iso]
        if len(recent_7d) > 0:
            accuracy_7d = round(float(recent_7d["is_correct"].mean()), 4)

        grouped_day = (
            attempts_df.dropna(subset=["date"])
            .groupby("date", as_index=False)
            .agg(attempts=("is_correct", "count"), correct=("is_correct", "sum"))
            .sort_values("date")
        )
        for _, r in grouped_day.iterrows():
            att = int(r["attempts"])
            cor = int(r["correct"])
            accuracy_trend.append(
                {
                    "date": str(r["date"]),
                    "attempts": att,
                    "correct": cor,
                    "accuracy": round(cor / att, 4) if att else 0.0,
                }
            )

        grouped_type = (
            attempts_df.groupby("question_type", as_index=False)
            .agg(attempts=("is_correct", "count"), correct=("is_correct", "sum"))
        )
        for _, r in grouped_type.iterrows():
            att = int(r["attempts"])
            cor = int(r["correct"])
            by_question_type.append(
                {
                    "question_type": str(r["question_type"]),
                    "attempts": att,
                    "correct": cor,
                    "accuracy": round(cor / att, 4) if att else 0.0,
                }
            )

    # 2. Weak knowledge points (combine wrong attempts + active mistakes via Pandas)
    weak_scores: dict[str, dict[str, Any]] = {}
    window_results: dict[str, tuple[int, int]] = {}
    if total_attempts > 0:
        attempts_df["knowledge_point"] = attempts_df["knowledge_point"].fillna("").astype(str).str.strip()
        kp_df = attempts_df[attempts_df["knowledge_point"] != ""]
        if len(kp_df) > 0:
            kp_grp = kp_df.groupby("knowledge_point", as_index=False).agg(
                attempts=("is_correct", "count"),
                correct=("is_correct", "sum"),
            )
            for _, r in kp_grp.iterrows():
                kp = str(r["knowledge_point"]).strip()
                att = int(r["attempts"])
                cor = int(r["correct"])
                window_results[kp] = (att, cor)

    # Retained mistakes can predate the window or overlap its attempts.
    # Sum across distinct cards, but never treat a stored mistake as a new attempt.
    retained: dict[str, tuple[int, int]] = {}
    for mr in mistake_rows:
        kp = str(mr["knowledge_point"] or "").strip() or "综合知识点"
        count, wrong = retained.get(kp, (0, 0))
        retained[kp] = (count + 1, wrong + int(mr["wrong_count"]))

    for kp in sorted(window_results.keys() | retained.keys()):
        att, cor = window_results.get(kp, (0, 0))
        count, stored_wrong = retained.get(kp, (0, 0))
        if not count and att == cor:
            continue
        weak_scores[kp] = {
            "knowledge_point": kp,
            "attempts": att,
            "active_mistakes": count,
            "active_wrong_count": stored_wrong,
            "window_wrong_count": att - cor,
            # Preserve the legacy ranking measure without double-counting overlapping sets.
            "wrong_count": max(att - cor, stored_wrong),
            "accuracy": round(cor / att, 4) if att else 0.0,
        }

    weak_points = sorted(
        weak_scores.values(),
        key=lambda x: (-x["active_mistakes"], -x["wrong_count"], x["accuracy"]),
    )[:8]

    # 3. FSRS flashcard mastery breakdown
    cards_df = pd.DataFrame(
        [dict(r) for r in card_rows], columns=["state", "reps", "lapses", "due_at"]
    )
    total_flashcards = int(len(cards_df))
    due_flashcards = 0
    mastery = {"new": 0, "learning": 0, "review": 0, "relearning": 0}
    if total_flashcards > 0:
        _, due_queue_rows, _, _, _ = compute_due_flashcards_snapshot(
            conn, notebook_id, now_dt=now_dt
        )
        due_flashcards = len(due_queue_rows)
        for _, r in cards_df.iterrows():
            reps = int(r["reps"])
            st = int(r["state"])
            if reps == 0:
                mastery["new"] += 1
            elif st == 2:
                mastery["review"] += 1
            elif st == 3:
                mastery["relearning"] += 1
            else:
                mastery["learning"] += 1

    reviews_df = pd.DataFrame(
        [dict(r) for r in review_rows], columns=["rating", "elapsed_ms", "reviewed_at"]
    )
    total_reviews = int(len(reviews_df))

    # Study streak (distinct active dates across attempts + reviews)
    active_dates: set[str] = set()
    if total_attempts > 0:
        active_dates.update(attempts_df["date"].dropna().astype(str).tolist())
    if total_reviews > 0:
        rev_dates = pd.to_datetime(reviews_df["reviewed_at"], utc=True, errors="coerce").dt.strftime("%Y-%m-%d")
        active_dates.update(rev_dates.dropna().astype(str).tolist())

    streak = 0
    cursor_day = now_dt.date()
    while cursor_day.isoformat() in active_dates:
        streak += 1
        cursor_day -= timedelta(days=1)

    return {
        "notebook_id": notebook_id,
        "notebook_title": nb_title,
        "window_days": days,
        "overview": {
            "indexed_sources": indexed_sources,
            "total_attempts": total_attempts,
            "overall_accuracy": overall_accuracy,
            "quiz_accuracy_7d": accuracy_7d,
            "active_mistakes": len(mistake_rows),
            "total_flashcards": total_flashcards,
            "due_flashcards": due_flashcards,
            "total_reviews": total_reviews,
            "study_streak_days": streak,
        },
        "accuracy_trend": accuracy_trend,
        "by_question_type": by_question_type,
        "weak_points": weak_points,
        "flashcard_mastery": mastery,
    }
