"""Course-scoped learning memory: automatic local BGE-indexed Q&A memory for cross-conversation review."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import numpy as np
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from ..common import (
    WorkspaceError,
    get_workspace,
    require_notebook,
    utc_now,
    verify_workspace_action,
)
from ..db import WorkspaceManager, WorkspaceStore
from .embeddings import DEFAULT_EMBEDDING_MODEL, embed_passages
from .retrieval import extract_char_ngrams, normalize_for_matching

logger = logging.getLogger(__name__)

MEMORY_DEDUP_COSINE = 0.88
MEMORY_RETRIEVE_MIN_COSINE = 0.62
MAX_MEMORIES_PER_COURSE = 200
_WHITESPACE_RE = re.compile(r"\s+")
_FENCE_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[ \t]*$|\Z)")


class CourseMemoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    notebook_id: str
    conversation_id: str | None = None
    category: Literal["chat", "mistake", "flashcard"] = "chat"
    badge_text: str = ""
    question: str
    topic_summary: str
    key_takeaway: str
    cited_filenames: list[str]
    ask_count: int
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CourseMemoryHit:
    id: str
    question: str
    topic_summary: str
    key_takeaway: str
    ask_count: int
    score: float
    updated_at: str


def _clean_text(text: str, max_len: int) -> str:
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(1, max_len - 1)].rstrip() + "…"


def _row_to_memory(row: sqlite3.Row) -> CourseMemoryResponse:
    cited: list[str] = []
    raw_cited = row["cited_filenames_json"]
    if isinstance(raw_cited, str) and raw_cited:
        try:
            loaded = json.loads(raw_cited)
            if isinstance(loaded, list):
                cited = [str(item) for item in loaded if isinstance(item, str) and item.strip()]
        except ValueError:
            cited = []
    return CourseMemoryResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        conversation_id=str(row["conversation_id"]) if row["conversation_id"] else None,
        question=str(row["question"]),
        topic_summary=str(row["topic_summary"]),
        key_takeaway=str(row["key_takeaway"]),
        cited_filenames=cited,
        ask_count=int(row["ask_count"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _lexical_similarity(q_a: str, q_b: str) -> float:
    fa = extract_char_ngrams(q_a)
    fb = extract_char_ngrams(q_b)
    if not fa or not fb:
        return 0.0
    keys_a = set(fa.keys())
    keys_b = set(fb.keys())
    common = keys_a & keys_b
    if len(common) < 3:
        return 0.0
    return len(common) / max(1, min(len(keys_a), len(keys_b)))


def record_turn_memory_sync(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    conversation_id: str,
    assistant_message_id: str,
    question: str,
    answer_text: str,
    cited_filenames: Sequence[str] = (),
) -> str | None:
    """Persist or reinforce a course learning memory entry after a completed turn."""
    q_clean = _clean_text(question, 220)
    a_clean = _clean_text(_FENCE_RE.sub("", answer_text), 280)
    if len(q_clean) < 4 or len(a_clean) < 18:
        return None
    topic_summary = _clean_text(q_clean, 100)
    unique_files = list(dict.fromkeys(f.strip() for f in cited_filenames if f and f.strip()))[:8]

    # Compute local BGE embedding outside any DB lock.
    embed_text = f"{q_clean}\n{a_clean[:180]}"
    embedded = embed_passages([embed_text])
    model_name: str | None = None
    dim: int | None = None
    vector_blob: bytes | None = None
    new_vec: np.ndarray | None = None
    if embedded is not None and embedded[2]:
        model_name, dim, blobs = embedded
        vector_blob = blobs[0]
        new_vec = np.frombuffer(vector_blob, dtype=np.float32)

    try:
        with manager.lease() as store:
            if store.root != initial_root:
                return None
            with store.transaction(write=True) as conn:
                existing_rows = conn.execute(
                    "SELECT id, question, ask_count, model_name, dim, vector, cited_filenames_json "
                    "FROM course_learning_memories "
                    "WHERE notebook_id = ? "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (notebook_id, MAX_MEMORIES_PER_COURSE),
                ).fetchall()

                norm_new_q = normalize_for_matching(q_clean)
                matched_id: str | None = None
                matched_count = 1
                matched_files: list[str] = []

                for row in existing_rows:
                    old_q = str(row["question"])
                    if normalize_for_matching(old_q) == norm_new_q:
                        matched_id = str(row["id"])
                        matched_count = int(row["ask_count"])
                        try:
                            matched_files = json.loads(row["cited_filenames_json"] or "[]")
                        except ValueError:
                            matched_files = []
                        break
                    if (
                        new_vec is not None
                        and row["vector"]
                        and row["dim"] == dim
                        and row["model_name"] == model_name
                    ):
                        old_vec = np.frombuffer(row["vector"], dtype=np.float32)
                        if old_vec.shape == new_vec.shape and float(old_vec @ new_vec) >= MEMORY_DEDUP_COSINE:
                            matched_id = str(row["id"])
                            matched_count = int(row["ask_count"])
                            try:
                                matched_files = json.loads(row["cited_filenames_json"] or "[]")
                            except ValueError:
                                matched_files = []
                            break

                now = utc_now()
                if matched_id is not None:
                    merged_files = list(dict.fromkeys([*matched_files, *unique_files]))[:8]
                    conn.execute(
                        "UPDATE course_learning_memories "
                        "SET conversation_id = ?, source_message_id = ?, question = ?, topic_summary = ?, "
                        "    key_takeaway = ?, cited_filenames_json = ?, "
                        "    ask_count = ?, model_name = COALESCE(?, model_name), "
                        "    dim = COALESCE(?, dim), vector = COALESCE(?, vector), "
                        "    updated_at = ? "
                        "WHERE id = ? AND notebook_id = ?",
                        (
                            conversation_id,
                            assistant_message_id,
                            q_clean,
                            topic_summary,
                            a_clean,
                            json.dumps(merged_files, ensure_ascii=False),
                            matched_count + 1,
                            model_name,
                            dim,
                            vector_blob,
                            now,
                            matched_id,
                            notebook_id,
                        ),
                    )
                    return matched_id

                mem_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO course_learning_memories "
                    "(id, notebook_id, conversation_id, source_message_id, question, "
                    " topic_summary, key_takeaway, cited_filenames_json, ask_count, "
                    " model_name, dim, vector, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
                    (
                        mem_id,
                        notebook_id,
                        conversation_id,
                        assistant_message_id,
                        q_clean,
                        topic_summary,
                        a_clean,
                        json.dumps(unique_files, ensure_ascii=False),
                        model_name,
                        dim,
                        vector_blob,
                        now,
                        now,
                    ),
                )
                # Keep memory table bounded per course.
                if len(existing_rows) >= MAX_MEMORIES_PER_COURSE:
                    conn.execute(
                        "DELETE FROM course_learning_memories "
                        "WHERE notebook_id = ? AND id NOT IN ("
                        "  SELECT id FROM course_learning_memories "
                        "  WHERE notebook_id = ? ORDER BY updated_at DESC LIMIT ?"
                        ")",
                        (notebook_id, notebook_id, MAX_MEMORIES_PER_COURSE),
                    )
                return mem_id
    except (WorkspaceError, sqlite3.Error) as exc:
        logger.debug("Skipped recording course learning memory: %s", exc)
        return None


def retrieve_course_memories(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    question: str,
    query_embedding: Any | None = None,
    accepted_scopes: tuple[str, ...],
    exclude_conversation_id: str,
    exclude_recent_questions: Sequence[str] = (),
    top_k: int = 3,
    min_cosine: float = MEMORY_RETRIEVE_MIN_COSINE,
) -> list[CourseMemoryHit]:
    """Reuse Q&A summaries only from another chat with the same verified scope."""
    # A memory may outlive its source. Never infer the recipient from the course
    # or model name, or let this path reintroduce a break in the current chat.
    try:
        rows = connection.execute(
            # Branches already contain the prefix up to the fork. Ancestor recall
            # would silently reintroduce the later turns the learner branched away from.
            "WITH RECURSIVE lineage(id) AS (SELECT ? UNION "
            "SELECT c.parent_conversation_id FROM conversations c JOIN lineage l ON l.id = c.id "
            "WHERE c.parent_conversation_id IS NOT NULL) "
            "SELECT m.id, m.question, m.topic_summary, m.key_takeaway, "
            "       CASE WHEN json_valid(a.content_json) THEN json_extract(a.content_json, '$.context_scope_hash') END AS origin, "
            "       CASE WHEN json_valid(a.content_json) THEN json_extract(a.content_json, '$.shared_context_hash') END AS shared, "
            "       m.ask_count, m.model_name, m.dim, m.vector, m.updated_at "
            "FROM course_learning_memories AS m "
            "JOIN conversations AS c ON c.id = m.conversation_id AND c.notebook_id = m.notebook_id "
            "JOIN messages AS a ON a.id = m.source_message_id AND a.conversation_id = c.id "
            "WHERE m.notebook_id = ? AND m.conversation_id NOT IN (SELECT id FROM lineage) "
            "AND a.role = 'assistant' AND a.status = 'complete' "
            "ORDER BY m.updated_at DESC LIMIT ?",
            (exclude_conversation_id, notebook_id, MAX_MEMORIES_PER_COURSE),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    if not rows:
        return []

    excluded_norms = {
        normalize_for_matching(q)
        for q in exclude_recent_questions
        if q and q.strip()
    }
    q_vec: np.ndarray | None = None
    if query_embedding is not None:
        arr = np.asarray(query_embedding, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(arr))
        if arr.size > 0 and norm > 0.0:
            q_vec = arr / norm if abs(norm - 1.0) > 1e-3 else arr

    hits: list[CourseMemoryHit] = []
    for row in rows:
        if not row["origin"] or (row["origin"] not in accepted_scopes and row["shared"] not in accepted_scopes):
            continue
        mem_q = str(row["question"])
        if normalize_for_matching(mem_q) in excluded_norms:
            continue
        score = 0.0
        if (
            q_vec is not None
            and row["vector"]
            and row["dim"] == q_vec.shape[0]
            and row["model_name"] == DEFAULT_EMBEDDING_MODEL
        ):
            m_vec = np.frombuffer(row["vector"], dtype=np.float32)
            if m_vec.shape == q_vec.shape:
                cos = float(m_vec @ q_vec)
                if cos >= min_cosine:
                    score = cos
        if score == 0.0:
            lex = _lexical_similarity(question, f"{mem_q} {row['key_takeaway']}")
            if lex >= 0.28:
                score = 0.50 + min(0.35, lex * 0.5)

        if score <= 0.0:
            continue
        ask_count = int(row["ask_count"])
        boosted = score + min(0.04, (ask_count - 1) * 0.015)
        hits.append(
            CourseMemoryHit(
                id=str(row["id"]),
                question=mem_q,
                topic_summary=str(row["topic_summary"]),
                key_takeaway=str(row["key_takeaway"]),
                ask_count=ask_count,
                score=boosted,
                updated_at=str(row["updated_at"]),
            )
        )

    hits.sort(key=lambda h: (-h.score, -h.ask_count, h.updated_at))
    return hits[: max(1, top_k)]


def format_course_memories_prompt(
    memories: Sequence[CourseMemoryHit],
    *,
    max_chars: int = 1_200,
) -> str | None:
    """Format retrieved course memories into a clearly demarcated non-authoritative study section."""
    if not memories:
        return None
    header = (
        "【本课程过往学习记忆（用户此前在本课程问过的相关考点，仅用于衔接复习与提醒易错点，"
        "严禁当作教材原文证据或编造课程引用编号）】"
    )
    lines = [header]
    used = len(header)
    for mem in memories:
        entry = json.dumps(
            {"topic": mem.topic_summary, "takeaway": mem.key_takeaway, "ask_count": mem.ask_count},
            ensure_ascii=False,
        )
        if used + len(entry) + 1 > max_chars:
            break
        lines.append(entry)
        used += len(entry) + 1
    return "\n".join(lines) if len(lines) > 1 else None


def collect_deliberate_weak_memory_guidance(
    connection: sqlite3.Connection,
    *,
    notebook_id: str,
    question: str,
    max_items: int = 4,
    max_chars: int = 900,
) -> str | None:
    """Optional tutor guidance block built from mistakes and struggling flashcards.

    ONLY called when the user explicitly enables `deliberate_memory_guidance` (default OFF).
    """
    candidates: list[tuple[float, dict[str, Any]]] = []
    q_norm = question.strip()

    try:
        from ..forge.quiz_service import excluded_tainted_mistake_context

        excluded_mistakes, _, _ = excluded_tainted_mistake_context(connection, notebook_id)
        mistake_rows = connection.execute(
            "SELECT id, knowledge_point, stem, explanation, "
            "       (wrong_count - COALESCE(wrong_count_offset, 0)) AS real_wrong_count "
            "FROM forge_mistakes "
            "WHERE notebook_id = ? AND is_removed = 0 AND (wrong_count - COALESCE(wrong_count_offset, 0)) >= 1 "
            "ORDER BY real_wrong_count DESC, updated_at DESC LIMIT 20",
            (notebook_id,),
        ).fetchall()
        for r in mistake_rows:
            if str(r["id"]) in excluded_mistakes:
                continue
            kp = str(r["knowledge_point"] or "").strip()
            stem = _clean_text(str(r["stem"] or ""), 120)
            exp = _clean_text(str(r["explanation"] or ""), 140)
            lex = _lexical_similarity(q_norm, f"{kp} {stem} {exp}") if q_norm else 0.0
            real_wrong = max(1, int(r["real_wrong_count"] or 1))
            score = lex + min(0.25, real_wrong * 0.06)
            if lex >= 0.14 or real_wrong >= 2:
                candidates.append(
                    (
                        score,
                        {
                            "source": "高频错题",
                            "topic": kp or stem[:40],
                            "detail": exp or stem,
                            "wrong_count": real_wrong,
                        },
                    )
                )
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            import logging
            logging.getLogger(__name__).warning("Legacy schema fallback reading forge_mistakes: %s", exc)
        else:
            raise

    try:
        card_rows = connection.execute(
            "SELECT front, back, lapses, state "
            "FROM forge_flashcards "
            "WHERE notebook_id = ? AND (lapses >= 1 OR state = 3) "
            "ORDER BY lapses DESC, updated_at DESC LIMIT 20",
            (notebook_id,),
        ).fetchall()
        for r in card_rows:
            front = _clean_text(str(r["front"] or ""), 110)
            back = _clean_text(str(r["back"] or ""), 130)
            lex = _lexical_similarity(q_norm, f"{front} {back}") if q_norm else 0.0
            score = lex + min(0.2, int(r["lapses"] or 1) * 0.05)
            if lex >= 0.14 or int(r["lapses"] or 0) >= 2:
                candidates.append(
                    (
                        score,
                        {
                            "source": "生疏闪卡",
                            "topic": front[:50],
                            "detail": back,
                            "lapses": int(r["lapses"] or 0),
                        },
                    )
                )
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            import logging
            logging.getLogger(__name__).warning("Legacy schema fallback reading forge_flashcards: %s", exc)
        else:
            raise

    if not candidates:
        return None

    candidates.sort(key=lambda item: -item[0])
    header = (
        "【薄弱点刻意引导（用户主动开启了本选项：请在回答当前问题时自然衔接下列薄弱考点，"
        "用简短提示帮用户巩固易错点，严禁编造教材原文引用）】"
    )
    lines = [header]
    used = len(header)
    for _, entry_obj in candidates[:max_items]:
        encoded = json.dumps(entry_obj, ensure_ascii=False)
        if used + len(encoded) + 1 > max_chars:
            break
        lines.append(encoded)
        used += len(encoded) + 1
    return "\n".join(lines) if len(lines) > 1 else None


def _collect_forge_memory_items(
    connection: sqlite3.Connection,
    notebook_id: str,
) -> list[CourseMemoryResponse]:
    derived: list[CourseMemoryResponse] = []
    try:
        from ..forge.quiz_service import excluded_tainted_mistake_context

        excluded_mistakes, _, _ = excluded_tainted_mistake_context(connection, notebook_id)
        mistake_rows = connection.execute(
            "SELECT id, knowledge_point, stem, explanation, source_citation, "
            "       (wrong_count - COALESCE(wrong_count_offset, 0)) AS real_wrong_count, created_at, updated_at "
            "FROM forge_mistakes "
            "WHERE notebook_id = ? AND is_removed = 0 AND (wrong_count - COALESCE(wrong_count_offset, 0)) >= 1 "
            "ORDER BY real_wrong_count DESC, updated_at DESC LIMIT 60",
            (notebook_id,),
        ).fetchall()
        for r in mistake_rows:
            if str(r["id"]) in excluded_mistakes:
                continue
            kp = str(r["knowledge_point"] or "").strip()
            stem = _clean_text(str(r["stem"] or ""), 160)
            exp = str(r["explanation"] or "").strip()
            citation = str(r["source_citation"] or "").strip()
            wrong_cnt = max(1, int(r["real_wrong_count"] or 1))
            derived.append(
                CourseMemoryResponse(
                    id=f"mistake:{r['id']}",
                    notebook_id=notebook_id,
                    conversation_id=None,
                    category="mistake",
                    badge_text=f"错 {wrong_cnt} 次",
                    question=f"{kp}：{stem}" if kp else stem,
                    topic_summary=kp or "高频错题",
                    key_takeaway=exp or stem,
                    cited_filenames=[citation] if citation else [],
                    ask_count=wrong_cnt,
                    created_at=str(r["created_at"]),
                    updated_at=str(r["updated_at"]),
                )
            )
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            import logging
            logging.getLogger(__name__).warning("Legacy schema fallback listing forge_mistakes: %s", exc)
        else:
            raise

    try:
        card_rows = connection.execute(
            "SELECT id, front, back, source_citation, lapses, state, created_at, updated_at "
            "FROM forge_flashcards "
            "WHERE notebook_id = ? AND (lapses >= 1 OR state = 3) "
            "ORDER BY lapses DESC, updated_at DESC LIMIT 60",
            (notebook_id,),
        ).fetchall()
        for r in card_rows:
            front = _clean_text(str(r["front"] or ""), 160)
            back = str(r["back"] or "").strip()
            citation = str(r["source_citation"] or "").strip()
            lapses = int(r["lapses"] or 0)
            derived.append(
                CourseMemoryResponse(
                    id=f"flashcard:{r['id']}",
                    notebook_id=notebook_id,
                    conversation_id=None,
                    category="flashcard",
                    badge_text=f"遗忘 {lapses} 次" if lapses > 0 else "重学中",
                    question=front,
                    topic_summary="生疏闪卡",
                    key_takeaway=back,
                    cited_filenames=[citation] if citation else [],
                    ask_count=max(1, lapses),
                    created_at=str(r["created_at"]),
                    updated_at=str(r["updated_at"]),
                )
            )
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            import logging
            logging.getLogger(__name__).warning("Legacy schema fallback listing forge_flashcards: %s", exc)
        else:
            raise

    return derived


router = APIRouter(tags=["learning-memories"])


@router.get(
    "/notebooks/{notebook_id}/memories",
    response_model=list[CourseMemoryResponse],
)
def list_course_memories_route(
    notebook_id: UUID,
    q: str | None = Query(default=None, max_length=120),
    include_forge: bool = Query(default=True),
    store: WorkspaceStore = Depends(get_workspace),
) -> list[CourseMemoryResponse]:
    nb_id = str(notebook_id)
    with store.transaction(write=False) as conn:
        require_notebook(conn, nb_id)
        rows = conn.execute(
            "SELECT id, notebook_id, conversation_id, question, topic_summary, "
            "       key_takeaway, cited_filenames_json, ask_count, created_at, updated_at "
            "FROM course_learning_memories "
            "WHERE notebook_id = ? "
            "ORDER BY updated_at DESC, id ASC LIMIT ?",
            (nb_id, MAX_MEMORIES_PER_COURSE),
        ).fetchall()
        items = [_row_to_memory(r) for r in rows]
        if include_forge:
            items.extend(_collect_forge_memory_items(conn, nb_id))
            items.sort(key=lambda item: item.updated_at, reverse=True)
        if q and q.strip():
            needle = q.strip().casefold()
            items = [
                item
                for item in items
                if needle in item.question.casefold()
                or needle in item.key_takeaway.casefold()
                or needle in item.topic_summary.casefold()
            ]
        return items


@router.delete(
    "/notebooks/{notebook_id}/memories/{memory_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def delete_course_memory_route(
    notebook_id: UUID,
    memory_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, str]:
    nb_id = str(notebook_id)
    mem_id = str(memory_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        cur = conn.execute(
            "DELETE FROM course_learning_memories WHERE id = ? AND notebook_id = ?",
            (mem_id, nb_id),
        )
        if cur.rowcount == 0:
            raise WorkspaceError(404, "not_found", "学习记忆条目不存在。")
    return {"deleted": mem_id}


@router.delete(
    "/notebooks/{notebook_id}/memories",
    dependencies=[Depends(verify_workspace_action)],
)
def clear_course_memories_route(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, int]:
    nb_id = str(notebook_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        cur = conn.execute(
            "DELETE FROM course_learning_memories WHERE notebook_id = ?",
            (nb_id,),
        )
        return {"deleted_count": int(cur.rowcount)}
