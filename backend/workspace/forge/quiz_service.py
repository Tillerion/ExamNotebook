"""Interactive Quiz & Mistake Book service (Forge Stage 2)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
import sqlite3
from collections import Counter
from typing import Any
import uuid
from weakref import WeakValueDictionary

from fastapi import HTTPException

from .selection import collect_selection, finish_selection, selected_generation, selection_coverage
from ..common import WorkspaceError
from ..db import WorkspaceStore, utc_now
from ..preferences import load_global_learning_settings
from .quiz_budget import quiz_request
from .outline_router import OutlineRun
from .evidence_citations import citation_resolver as _quiz_citations, source_names as _quiz_source_names
from .blueprint_service import (
    PropositionBlueprint,
    generate_quiz_blueprint,
    render_blueprint_prompt_block,
)
from .exam_blocks import _OPTION, choice_key
from .execution_plan import resolve_model_capability
from .grounding import (
    ConfirmedSources,
    CONDENSED_TYPESETTING_RULES,
    CREATIVITY_LEVEL_DESCRIPTIONS,
    DIFFICULTY_DESCRIPTIONS,
    EXAM_CRAFT_RUBRIC,
    collect_course_evidence,
    reconcile_generated_title_count,
    resolve_target_grounding_budget,
)
from . import llm_bridge
from .llm_bridge import (
    call_forge_llm_with_runtime,
    resolve_critic_provider_runtime,
    resolve_forge_provider_runtime,
    try_parse_json_object,
)
from .typst_compiler import strip_inline_citation_noise
from .study_hints import STUDY_HINT_INSTRUCTION, clean_study_hint
from .verifier_service import (
    VerificationOutcome,
    audit_quiz_source_key_conflicts,
    verify_and_repair_quiz_questions,
)
from .models import (
    MistakeResponse,
    MistakeUpdateRequest,
    QuizAnswerRequest,
    QuizReferenceRequest,
    QuizBatchSubmitRequest,
    QuizCreateRequest,
    QuizGradeResultResponse,
    QuizQuestion,
    QuizQuestionType,
    QuizSessionResponse,
)

QUIZ_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string"},
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer"],
                    },
                    "stem": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "answer": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "boolean"},
                            {"type": "array", "items": {"type": "string"}},
                        ]
                    },
                    "explanation": {"type": "string"},
                    "knowledge_point": {"type": "string"},
                    "source_citation": {"type": "string"},
                    "hint": {"type": "string"},
                },
                "required": [
                    "type",
                    "stem",
                    "options",
                    "answer",
                    "explanation",
                    "knowledge_point",
                    "source_citation",
                    "hint",
                ],
            },
        },
    },
    "required": ["title", "questions"],
}

QUIZ_AUTO_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string"},
        "has_more": {"type": "boolean"},
        "questions": QUIZ_JSON_SCHEMA["properties"]["questions"],
    },
    "required": ["title", "has_more", "questions"],
}

_QUIZ_BATCH_SIZE = 20
_QUIZ_MAX_RETRIES = 2
_quiz_generation_locks: WeakValueDictionary[tuple, asyncio.Lock] = WeakValueDictionary()


def _question_fingerprint(qtype: str, stem: str) -> str:
    norm = re.sub(r"\s+", " ", stem.strip().lower())
    return hashlib.sha256(f"{qtype}:{norm}".encode("utf-8")).hexdigest()[:32]


def _question_dedup_fingerprint(q: QuizQuestion) -> str:
    """Identity fingerprint for quiz deduplication that preserves same-stem questions with different options/answers."""
    norm_stem = re.sub(r"\s+", " ", q.stem.strip().lower())
    norm_opts = sorted(
        re.sub(r"\s+", " ", (_choice_parts(o)[1] or o).strip().lower())
        for o in (q.options or [])
        if str(o).strip()
    )
    if q.type in ("single_choice", "multiple_choice") and norm_opts:
        payload: list[Any] = [q.type, norm_stem, norm_opts]
    else:
        if isinstance(q.answer, list):
            ans_key: Any = sorted(str(a).strip().lower() for a in q.answer)
        else:
            ans_key = str(q.answer).strip().lower() if q.answer is not None else ""
        payload = [q.type, norm_stem, norm_opts, ans_key]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:32]


def _normalize_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value if value is not None else "").strip().lower())


def _normalize_math_answer(value: Any) -> str:
    """Normalize equivalent LaTeX / Unicode math expressions without collapsing operators."""
    raw = str(value if value is not None else "").strip()
    if not raw:
        return ""
    # Strip outer math delimiters iteratively
    for _ in range(2):
        if raw.startswith("$$") and raw.endswith("$$") and len(raw) >= 4:
            raw = raw[2:-2].strip()
        elif raw.startswith("$") and raw.endswith("$") and len(raw) >= 2:
            raw = raw[1:-1].strip()
        elif raw.startswith(r"\(") and raw.endswith(r"\)") and len(raw) >= 4:
            raw = raw[2:-2].strip()
        elif raw.startswith(r"\[") and raw.endswith(r"\]") and len(raw) >= 4:
            raw = raw[2:-2].strip()
    # Unwrap styling wrappers like \mathrm{...}, \text{...}, \operatorname{...}
    raw = re.sub(r"\\(?:mathrm|text|operatorname|mathbf|mathit)\{([^{}]+)\}", r"\1", raw)
    raw = re.sub(r"\\(?:left|right)\b", "", raw)
    # Normalize LaTeX operator commands before removing spaces
    latex_ops = (
        (r"\\(?:ast|star|times|cdot)\b", "*"),
        (r"\\div\b", "/"),
        (r"\\(?:leq|le)\b", "<="),
        (r"\\(?:geq|ge)\b", ">="),
        (r"\\(?:neq|ne)\b", "!="),
        (r"\\approx\b", "~"),
        (r"\\pm\b", "+-"),
        (r"\\pi\b", "pi"),
        (r"\\omega\b", "omega"),
        (r"\\alpha\b", "alpha"),
        (r"\\beta\b", "beta"),
        (r"\\gamma\b", "gamma"),
        (r"\\delta\b", "delta"),
        (r"\\theta\b", "theta"),
        (r"\\lambda\b", "lambda"),
        (r"\\mu\b", "mu"),
        (r"\\sigma\b", "sigma"),
    )
    for pat, repl in latex_ops:
        raw = re.sub(pat, repl, raw)
    # Normalize Unicode operators & fullwidth ASCII characters
    trans_table = str.maketrans(
        {
            "∗": "*",
            "×": "*",
            "·": "*",
            "⋅": "*",
            "＊": "*",
            "−": "-",
            "–": "-",
            "—": "-",
            "－": "-",
            "＋": "+",
            "＝": "=",
            "÷": "/",
            "／": "/",
            "（": "(",
            "）": ")",
            "，": ",",
            "≤": "<=",
            "≥": ">=",
            "≠": "!=",
            "≈": "~",
            "±": "+-",
            "π": "pi",
            "ω": "omega",
            "α": "alpha",
            "β": "beta",
            "γ": "gamma",
            "δ": "delta",
            "θ": "theta",
            "λ": "lambda",
            "μ": "mu",
            "σ": "sigma",
        }
    )
    raw = raw.translate(trans_table)
    # Convert fullwidth ASCII digits/letters if present
    raw = "".join(
        chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch
        for ch in raw
    )
    # Remove remaining $ wrappers inside mixed strings and collapse whitespace
    raw = raw.replace("$", "").replace(r"\%", "%")
    # Only a single script token can lose its braces without changing grouping.
    raw = re.sub(r"([_^])\{([a-zA-Z0-9])\}", r"\1\2", raw)
    return re.sub(r"\s+", "", raw)


_UNIT_SYMBOL = re.compile(
    r"(?:[qryzafpnuμmcdhkMGTPEZYRQ]|da)?"
    r"(?:m|g|s|A|K|mol|cd|Hz|N|Pa|J|W|C|V|F|Ω|S|Wb|T|H|Bq|Gy|Sv|kat|rad|sr|L|l|eV"
    r"|[AW]h|i?[Bb](?:ps)?)"
)
_IGNORE_CASE = re.compile(
    r"(?:不|无需|不必|不用|不需要)区分大小写|忽略大小写|大小写(?:不限|不敏感|(?:不|无需|不必|不用|不需要)区分)"
    r"|notcasesensitive|caseinsensitive|ignorecase"
)
_REQUIRE_CASE = re.compile(r"区分大小写|大小写(?:需要?|必须|应当?|须|要)?(?:严格)?(?:区分|敏感)|casesensitive")


def _plain_words(stem: str, expected: str) -> bool:
    """Limit case folding to prose. A formula, symbol or unit must match exactly."""
    if not re.fullmatch(r"[a-zA-Z\u4e00-\u9fff\s'-]+", expected):
        return False
    if re.search(r"变量|符号|单位|\b(?:variable|symbol|unit)\b", stem, re.I):
        return False
    # Explicit instructions override word heuristics. Resolve negation before
    # matching the positive instruction contained in e.g. "not case sensitive".
    instruction = re.sub(r"[-\s‐–‑]+", "", stem.lower())
    if _IGNORE_CASE.search(instruction):
        return True
    if _REQUIRE_CASE.search(instruction):
        return False
    if re.search(r"单词|介词|代词|冠词|\b(?:word|pronoun|preposition|article)\b", stem, re.I):
        return True
    return all(len(word) > 1 and not _UNIT_SYMBOL.fullmatch(word)
               for word in re.findall(r"[a-zA-Z]+", expected))


def _normalize_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    s = _normalize_text(value)
    if s in ("true", "t", "1", "对", "正确", "是", "yes", "√"):
        return True
    if s in ("false", "f", "0", "错", "错误", "否", "no", "×"):
        return False
    return None


def _choice_parts(raw: str) -> tuple[str, str]:
    """Match the importer's Markdown labels without stripping emphasis from the body."""
    raw = raw.strip()
    mark = _OPTION.match(raw)
    if _OPTION.search(raw, 1):
        # Older imports sometimes swallowed the next label into the previous body.
        return "", ""
    if not mark:
        return "", raw
    text = raw[mark.end():].strip()
    if mark["paren"] and not mark[0].endswith((")", "）")):
        return "", ""
    wrapper = mark["outer"] or mark["inner"]
    if (mark["outer"] and mark["inner"]) or (mark["close"] and mark["close"] != wrapper):
        return "", ""
    if wrapper and not mark["close"]:
        if text.startswith(wrapper):  # **C.** body
            text = text[len(wrapper):].strip()
        elif text.endswith(wrapper):  # **C. body**
            text = wrapper + text
        else:
            return "", ""
    return choice_key(mark["label"]), text


def _choice_body(text: str) -> str:
    for wrapper in ("**", "__", "*", "_"):
        if text.startswith(wrapper) and text.endswith(wrapper):
            return text[len(wrapper):-len(wrapper)].strip()
    return text


def _choices(options: list[str]) -> list[tuple[str, str]]:
    parts = [_choice_parts(raw) for raw in options]
    labels = [label for label, _ in parts if label]
    if labels and (len(labels) != len(parts) or len(set(labels)) != len(parts)):
        return []
    bodies = {re.sub(r"\s+", "", _choice_body(text)) for _, text in parts}
    if "" in bodies or len(bodies) != len(parts):
        return []
    return [(label or chr(65 + i), text) for i, (label, text) in enumerate(parts)]


def canonical_retry_answer(kind: str, options: list[str], answer: Any) -> Any:
    """Accept both letter keys and option text in book exercises and older snapshots."""
    if kind == "multiple_choice":
        if not isinstance(answer, list) or not answer:
            return None
        keys = [canonical_retry_answer("single_choice", options, item) for item in answer]
        return keys if None not in keys and len(set(keys)) == len(keys) else None
    if kind not in {"single_choice", "true_false"}:
        return answer
    if kind == "true_false" and (truth := _normalize_bool(answer)) is not None:
        return truth
    if not isinstance(answer, str) or not answer.strip():
        return None
    key = answer.strip()
    label, body = _choice_parts(key)
    if not label and not body:
        return None
    if re.fullmatch("[A-FＡ-Ｆ]", key, re.I):
        label, body = choice_key(key), ""
    matches = []
    for letter, text in _choices(options):
        text = _choice_body(text)
        if label and not body and choice_key(text) == label and label != letter:
            return None  # The same key denotes another option's literal text.
        if (label and letter != label) or (body and _choice_body(body) != text):
            continue
        matches.append(_normalize_bool(text) if kind == "true_false" else letter)
    return matches[0] if len(matches) == 1 else None


def grade_answer(question: QuizQuestion, user_answer: Any) -> bool:
    qtype = question.type
    expected = question.answer
    if qtype == "single_choice":
        return _normalize_text(user_answer) == _normalize_text(expected)
    if qtype == "multiple_choice":
        exp_list = expected if isinstance(expected, list) else [str(expected)]
        usr_list = user_answer if isinstance(user_answer, list) else [str(user_answer)]
        exp_set = {_normalize_text(x) for x in exp_list if str(x).strip()}
        usr_set = {_normalize_text(x) for x in usr_list if str(x).strip()}
        return bool(exp_set) and exp_set == usr_set
    if qtype == "true_false":
        eb = _normalize_bool(expected)
        ub = _normalize_bool(user_answer)
        return eb is not None and eb == ub
    if qtype == "fill_blank":
        usr_math = _normalize_math_answer(user_answer)
        if not usr_math:
            return False
        exp_variants = expected if isinstance(expected, list) else [expected]
        for variant in exp_variants:
            exp_math = _normalize_math_answer(variant)
            if usr_math == exp_math or (
                _plain_words(question.stem, str(variant)) and usr_math.lower() == exp_math.lower()
            ):
                return True
        return False
    return False


def _mistake_key(stem_key: str, options: list[str], answer: Any) -> str:
    # Identical wording may refer to different source versions or answer choices.
    if isinstance(answer, list):
        answer = sorted(answer, key=str)
    raw = json.dumps([stem_key, options, answer], ensure_ascii=False, separators=(",", ":"))
    return "quiz:v2:" + hashlib.sha256(raw.encode()).hexdigest()


def _quiz_key(q: QuizQuestion) -> str:
    return _mistake_key(_question_fingerprint(q.type, q.stem), q.options, q.answer)


def _stored_key(row: sqlite3.Row) -> str:
    key = row["question_fingerprint"]
    if key == _question_fingerprint(row["question_type"], row["stem"]):
        return _mistake_key(key, json.loads(row["options_json"]), json.loads(row["answer_json"]))
    return key


def _active_mistakes(conn: sqlite3.Connection, notebook_id: str) -> dict[str, bool]:
    membership: dict[str, bool] = {}
    for row in conn.execute(
        "SELECT id, question_fingerprint, question_type, stem, options_json, answer_json, saved_as_good "
        "FROM forge_mistakes WHERE notebook_id = ? AND is_removed = 0",
        (notebook_id,),
    ):
        membership[f"id:{row['id']}"] = membership[f"fp:{_stored_key(row)}"] = bool(row["saved_as_good"])
    return membership


def _row_to_session(
    row: sqlite3.Row, *, include_secrets: bool = False, active_mistakes: dict[str, bool] | None = None,
) -> QuizSessionResponse:
    raw_qs = json.loads(row["questions_json"] or "[]")
    config = json.loads(row["config_json"] or "{}")
    answers = json.loads(row["answers_json"] or "{}")
    # Park submitted responses separately until rated. Existing progress and
    # analytics count answers_json entries as completed attempts.
    pending = config.pop("pending_short", {}) if row["mode"] != "mock" else {}
    hide_answers = (not include_secrets) and row["mode"] == "mock" and row["status"] != "completed"
    questions: list[QuizQuestion] = []
    for q in raw_qs:
        parsed = QuizQuestion(**q)
        if parsed.type in ("single_choice", "multiple_choice"):
            # Decode legacy keys for display and grading, never rewrite stored answers or results.
            key = canonical_retry_answer(parsed.type, parsed.options, parsed.answer)
            if key is not None or str(parsed.index) not in answers:
                parsed = parsed.model_copy(update={"answer": key})
        if (not include_secrets and parsed.type == "short_answer"
                and str(parsed.index) not in pending and str(parsed.index) not in answers):
            parsed = parsed.model_copy(update={"answer": None, "explanation": "", "hint": ""})
        if hide_answers:
            parsed = parsed.model_copy(update={
                "answer": None, "explanation": "",
                "hint": parsed.hint if config.get("allow_mock_hints") is True and str(parsed.index) not in answers else "",
            })
        questions.append(parsed)
    if hide_answers:
        answers = {
            key: {field: value for field, value in answer.items() if field in {"user_answer", "answered_at"}}
            for key, answer in answers.items()
            if isinstance(answer, dict)
        }
    in_book: list[int] = []
    good_indices: list[int] = []
    if active_mistakes and not hide_answers:
        for question in questions:
            grade = answers.get(str(question.index))
            correct = grade.get("is_correct") if isinstance(grade, dict) else None
            if not isinstance(correct, bool):
                continue
            key = f"id:{question.mistake_id}" if question.mistake_id else f"fp:{_quiz_key(question)}"
            if key in active_mistakes:
                in_book.append(question.index)
                if row["mode"] == "instant" and correct and active_mistakes[key]:
                    good_indices.append(question.index)
    return QuizSessionResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        title=str(row["title"]),
        mode=row["mode"],
        difficulty=row["difficulty"],
        generation_mode=row["generation_mode"],
        config=config,
        questions=questions,
        pending_short=pending,
        answers=answers,
        score=None if hide_answers else row["score"],
        total_count=int(row["total_count"]),
        correct_count=0 if hide_answers else int(row["correct_count"]),
        status=row["status"],
        source_ids=json.loads(row["source_ids_json"] or "[]"),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        completed_at=row["completed_at"],
        collected_indices=good_indices,
        in_mistake_book_indices=in_book,
    )


def _option_indices(kind: str, options: list[str], selection: Any) -> set[int]:
    if kind == "true_false":
        value = _normalize_bool(selection)
        return set() if value is None else {0 if value else 1}
    if kind not in {"single_choice", "multiple_choice"}:
        return set()
    values = selection if isinstance(selection, list) else [selection]
    letters = {choice_key(str(value).strip()) for value in values}
    return {i for i, (label, _) in enumerate(_choices(options)) if label in letters}


def _wrong_option_indices(kind: str, options: list[str], answer: Any, selection: Any) -> set[int]:
    correct = _option_indices(kind, options, answer)
    return _option_indices(kind, options, selection) - correct if correct else set()


def _legacy_option_counts(
    conn: sqlite3.Connection, notebook_id: str, rows: list[sqlite3.Row],
) -> dict[str, Counter[int]]:
    targets = {
        _stored_key(r): r for r in rows
        if r["wrong_option_counts_json"] is None and r["question_type"] != "fill_blank"
    }
    if not targets:
        return {}
    by_id = {r["id"]: r for r in targets.values()}
    matches: dict[tuple[str, int], tuple[str, dict]] = {}
    for session in conn.execute(
        "SELECT id, questions_json FROM forge_quiz_sessions WHERE notebook_id = ?", (notebook_id,),
    ):
        for value in json.loads(session["questions_json"] or "[]"):
            if not isinstance(value, dict):
                continue
            row = by_id.get(value.get("mistake_id") or "") or targets.get(
                _mistake_key(_question_fingerprint(str(value.get("type") or ""), str(value.get("stem") or "")),
                             value.get("options", []), value.get("answer")),
            )
            if (
                row is None
                or value.get("type") != row["question_type"]
                or value.get("options", []) != json.loads(row["options_json"] or "[]")
            ):
                continue
            if isinstance(value.get("index"), int):
                matches[(session["id"], value["index"])] = (row["id"], value)
    counters: dict[str, Counter[int]] = {}
    for attempt in conn.execute(
        """SELECT session_id, question_index, user_answer_json FROM forge_quiz_attempts
           WHERE notebook_id = ? AND is_correct = 0 ORDER BY created_at, id""", (notebook_id,),
    ):
        match = matches.pop((attempt["session_id"], attempt["question_index"]), None)
        if match:
            mistake_id, q = match
            picked = json.loads(attempt["user_answer_json"] or "null")
            counters.setdefault(mistake_id, Counter()).update(
                _wrong_option_indices(q["type"], q.get("options", []), q.get("answer"), picked),
            )
    return counters


_MISTAKE_KEY_REVIEWS_PREFIX = "mistake_key_reviews:"


def load_mistake_key_reviews(conn: sqlite3.Connection, notebook_id: str) -> dict[str, dict[str, Any]]:
    """Load per-mistake answer-dispute / key-correction overlays from workspace_settings."""
    try:
        row = conn.execute(
            "SELECT value_json FROM workspace_settings WHERE key = ?",
            (_MISTAKE_KEY_REVIEWS_PREFIX + notebook_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        return {}
    if row is None or not row["value_json"]:
        return {}
    try:
        parsed = json.loads(row["value_json"])
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}


def save_mistake_key_reviews(
    conn: sqlite3.Connection,
    notebook_id: str,
    reviews: dict[str, dict[str, Any]],
) -> None:
    key = _MISTAKE_KEY_REVIEWS_PREFIX + notebook_id
    if not reviews:
        conn.execute("DELETE FROM workspace_settings WHERE key = ?", (key,))
        return
    conn.execute(
        "INSERT OR REPLACE INTO workspace_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
        (key, json.dumps(reviews, ensure_ascii=False), utc_now()),
    )


def is_mistake_disputed_unresolved(review: dict[str, Any] | None) -> bool:
    # Setting a corrected answer clears `disputed` to False; re-disputing later sets `disputed` back to True.
    return bool(review and review.get("disputed"))


def _validate_corrected_answer(kind: str, options: list[str], raw_answer: Any) -> Any:
    if kind in ("single_choice", "multiple_choice", "true_false"):
        key = canonical_retry_answer(kind, options, raw_answer)
        if key is None:
            raise WorkspaceError(422, "invalid_corrected_answer", "更正后的答案格式无效或不在有效选项范围内。")
        return key
    if isinstance(raw_answer, str) and raw_answer.strip():
        return raw_answer.strip()
    raise WorkspaceError(422, "invalid_corrected_answer", "更正后的参考答案不能为空。")


def excluded_tainted_mistake_context(
    conn: sqlite3.Connection,
    notebook_id: str,
) -> tuple[set[str], set[str], set[str]]:
    """Return (excluded_mistake_ids, tainted_attempt_ids, regraded_correct_attempt_ids).

    - Unresolved disputed mistakes and their historical attempts are excluded from weak-point penalties.
    - Corrected mistakes re-evaluate matching historical attempts against the corrected answer; if a learner
      was only penalized due to the old wrong key, that mistake is excluded from weak-point penalties too.
    """
    reviews = load_mistake_key_reviews(conn, notebook_id)
    if not reviews:
        return set(), set(), set()

    reviewed_ids = list(reviews.keys())
    placeholders = ",".join("?" for _ in reviewed_ids)
    m_rows = conn.execute(
        f"SELECT * FROM forge_mistakes WHERE notebook_id = ? AND is_removed = 0 AND id IN ({placeholders})",
        (notebook_id, *reviewed_ids),
    ).fetchall()
    if not m_rows:
        return set(), set(), set()

    excluded_mistakes: set[str] = set()
    tainted_attempts: set[str] = set()
    regraded_correct_attempts: set[str] = set()

    # Map session questions to mistake keys for matching attempts cleanly
    session_rows = conn.execute(
        "SELECT id, questions_json FROM forge_quiz_sessions WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchall()
    session_q_map: dict[str, list[dict[str, Any]]] = {}
    for sr in session_rows:
        try:
            qs = json.loads(sr["questions_json"] or "[]")
            if isinstance(qs, list):
                session_q_map[str(sr["id"])] = qs
        except ValueError:
            continue

    attempt_rows = conn.execute(
        "SELECT id, session_id, question_index, user_answer_json, is_correct "
        "FROM forge_quiz_attempts WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchall()

    for mr in m_rows:
        mid = str(mr["id"])
        rev = reviews.get(mid)
        if not rev:
            continue
        m_key = _stored_key(mr)
        options = json.loads(mr["options_json"] or "[]")
        raw_ans = json.loads(mr["answer_json"] or "null")
        qtype = str(mr["question_type"])
        matching_attempts: list[sqlite3.Row] = []
        for att in attempt_rows:
            qs = session_q_map.get(str(att["session_id"]), [])
            q_idx = int(att["question_index"])
            if not (0 <= q_idx < len(qs)):
                continue
            qd = qs[q_idx]
            if not isinstance(qd, dict):
                continue
            if qd.get("mistake_id") == mid:
                matching_attempts.append(att)
                continue
            try:
                q_obj = QuizQuestion(**qd)
                if _quiz_key(q_obj) == m_key:
                    matching_attempts.append(att)
            except Exception:
                continue

        if is_mistake_disputed_unresolved(rev):
            excluded_mistakes.add(mid)
            for att in matching_attempts:
                tainted_attempts.add(str(att["id"]))
        elif rev.get("has_corrected_answer"):
            corrected = rev.get("corrected_answer")
            if qtype in ("single_choice", "multiple_choice", "true_false", "fill_blank"):
                q_corrected = QuizQuestion(
                    index=0,
                    type=qtype,  # type: ignore[arg-type]
                    stem=str(mr["stem"]),
                    options=options,
                    answer=corrected,
                    explanation=str(mr["explanation"] or ""),
                    knowledge_point=str(mr["knowledge_point"] or ""),
                )
                regraded_any_correct = False
                still_wrong = False
                for att in matching_attempts:
                    try:
                        user_ans = json.loads(att["user_answer_json"] or "null")
                    except ValueError:
                        user_ans = None
                    if grade_answer(q_corrected, user_ans):
                        regraded_correct_attempts.add(str(att["id"]))
                        regraded_any_correct = True
                    else:
                        still_wrong = True
                if regraded_any_correct and not still_wrong:
                    excluded_mistakes.add(mid)
            else:
                # For review_only/short_answer with corrected key, keep traceable without forcing error penalty
                if raw_ans != corrected and not matching_attempts:
                    excluded_mistakes.add(mid)

    return excluded_mistakes, tainted_attempts, regraded_correct_attempts


def _row_to_mistake(
    row: sqlite3.Row,
    counts: dict[int, int] | None = None,
    images: list[Any] | None = None,
    key_review: dict[str, Any] | None = None,
) -> MistakeResponse:
    options = json.loads(row["options_json"] or "[]")
    answer = json.loads(row["answer_json"] or "null")
    kind = row["question_type"]
    if kind in ("single_choice", "multiple_choice", "true_false"):
        key = canonical_retry_answer(kind, options, answer)
        if key is None:
            kind = "review_only"
        else:
            answer = key
            if kind == "true_false":
                options = ["正确", "错误"]

    original_answer: Any = None
    corrected_answer: Any = None
    answer_disputed = False
    dispute_reason = ""
    if key_review:
        answer_disputed = bool(key_review.get("disputed"))
        dispute_reason = str(key_review.get("dispute_reason") or "")
        if key_review.get("has_corrected_answer"):
            original_answer = answer
            corrected_answer = key_review.get("corrected_answer")
            answer = corrected_answer
        elif answer_disputed:
            original_answer = answer

    return MistakeResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        source_session_id=row["source_session_id"],
        question_type=kind,
        stem=str(row["stem"]),
        options=options,
        answer=answer,
        explanation=str(row["explanation"] or ""),
        knowledge_point=str(row["knowledge_point"] or ""),
        source_citation=str(row["source_citation"] or ""),
        difficulty=row["difficulty"],
        retry_correct_count=int(row["retry_correct_count"]),
        wrong_count=int(row["wrong_count"]) - int(row["wrong_count_offset"]),
        exam_origin=json.loads(row["exam_origin_json"]) if row["exam_origin_json"] else None,
        correct_option_indices=sorted(_option_indices(kind, options, answer)),
        wrong_option_counts=counts if counts is not None else json.loads(row["wrong_option_counts_json"] or "{}"),
        user_note=str(row["user_note"] or ""),
        tags=json.loads(row["tags_json"] or "[]"),
        reasons=json.loads(row["reasons_json"] or "[]"),
        saved_as_good=bool(row["saved_as_good"]),
        folder_id=row["folder_id"],
        hint=str(row["hint"]),
        images=list(images or []),
        answer_disputed=answer_disputed,
        dispute_reason=dispute_reason,
        corrected_answer=corrected_answer,
        original_answer=original_answer,
        is_removed=bool(row["is_removed"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


async def preview_quiz_blueprint(
    store: WorkspaceStore,
    notebook_id: str,
    req: QuizCreateRequest,
) -> PropositionBlueprint:
    """Generate an editable Stage-1 proposition blueprint draft for an interactive quiz."""
    is_auto_count = req.count_mode == "auto"
    if req.mode != "mistake_retry" and not is_auto_count and "counts" not in req.model_fields_set:
        with store.transaction(write=False) as conn:
            defaults = load_global_learning_settings(conn).forge_quiz_defaults
        counts = defaults.instant if req.mode == "instant" else defaults.mock
        req = req.model_copy(update={"counts": counts.model_dump()})
    total_requested = sum(max(0, int(v)) for v in req.counts.values())
    if not is_auto_count and total_requested <= 0:
        raise WorkspaceError(400, "invalid_quiz_counts", "请至少选择一种题型并设置不少于 1 道题。")
    with store.transaction(write=False) as conn:
        effective_source_ids = (
            [] if (req.allow_free_generation and req.source_ids is None) else req.source_ids
        )
        target_err: WorkspaceError | None = None
        try:
            runtime_target = resolve_forge_provider_runtime(
                conn,
                provider_kind=req.provider_kind,
                provider_id=req.provider_id,
                recipient_revision=req.selected_revision,
                model=req.model,
                reasoning_effort=req.reasoning_effort,
            )
        except WorkspaceError as exc:
            runtime_target = None
            target_err = exc
        follow_src = is_auto_count and req.auto_strategy == "follow_source"
        bp_budget = resolve_target_grounding_budget(runtime_target, 16, 7500, follow_source=follow_src, budget_tier=req.budget_tier)
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=effective_source_ids,
            conversation_ids=req.conversation_ids,
            requested_difficulty=req.difficulty,
            allow_empty_evidence=req.allow_free_generation,
            budget=bp_budget,
            follow_source=follow_src,
            query_hint=req.extra_prompt.strip() or None,
            coverage_hint=req.extra_prompt.strip(),
            grounding_strategy=req.grounding_strategy,
            required_source_ids=req.required_source_ids,
        )
        if target_err is not None:
            raise target_err
        if bundle.chapter_gaps:
            raise WorkspaceError(422, "quiz_scope_gap", " ".join(bundle.chapter_gaps))
        assert runtime_target is not None
    mode_label = "即时刷题" if req.mode == "instant" else "模拟小测"
    title = req.title.strip() or f"{bundle.notebook_title} · {mode_label}"
    with quiz_request(bp_budget):
        return await generate_quiz_blueprint(bundle, req, title, runtime_target)


async def create_quiz_session(
    store: WorkspaceStore,
    notebook_id: str,
    req: QuizCreateRequest,
    *,
    on_stage: Any = None,
    confirmed_sources: ConfirmedSources | None = None,
    batch_provenance: tuple[str, str] | None = None,
) -> QuizSessionResponse:
    if batch_provenance is not None:
        with store.transaction(write=False) as conn:
            existing = conn.execute(
                """
                SELECT * FROM forge_quiz_sessions
                WHERE notebook_id = ?
                  AND json_extract(config_json, '$.batch_id') = ?
                  AND json_extract(config_json, '$.batch_item_id') = ?
                ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (notebook_id, batch_provenance[0], batch_provenance[1]),
            ).fetchone()
            if existing is not None:
                return _row_to_session(existing)
    if req.mode != "mistake_retry" and req.count_mode == "fixed" and "counts" not in req.model_fields_set:
        with store.transaction(write=False) as conn:
            defaults = load_global_learning_settings(conn).forge_quiz_defaults
        counts = defaults.instant if req.mode == "instant" else defaults.mock
        req = req.model_copy(update={"counts": counts.model_dump()})
    if req.mode != "instant" and req.count_mode != "auto":
        return await _create_quiz_session(
            store, notebook_id, req, on_stage=on_stage, confirmed_sources=confirmed_sources, batch_provenance=batch_provenance
        )
    request_json = json.dumps(req.model_dump(mode="json", exclude={"outline_confirmation", "outline_selector"}),
                              ensure_ascii=False, sort_keys=True)
    lock_key = (store.root, notebook_id, request_json)
    lock = _quiz_generation_locks.setdefault(lock_key, asyncio.Lock())
    if lock.locked():
        raise WorkspaceError(409, "quiz_generation_in_progress", "相同的测验正在生成。")
    async with lock:
        return await _create_quiz_session(
            store, notebook_id, req, on_stage=on_stage, confirmed_sources=confirmed_sources, batch_provenance=batch_provenance
        )


def _parse_quiz_questions(parsed: dict | None) -> list[QuizQuestion]:
    raw = parsed.get("questions") if parsed else None
    questions: list[QuizQuestion] = []
    if not isinstance(raw, list):
        return questions
    for item in raw:
        if not isinstance(item, dict) or item.get("type") not in (
            "single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer",
        ):
            continue
        stem = strip_inline_citation_noise(str(item.get("stem") or "").strip())
        options = item.get("options") or []
        if not stem or not isinstance(options, list) or not all(isinstance(o, str) for o in options):
            continue
        kind = item["type"]
        answer = item.get("answer")
        if kind in ("single_choice", "multiple_choice"):
            if isinstance(answer, str):
                answer = choice_key(answer.strip())
            elif isinstance(answer, list):
                answer = [choice_key(a.strip()) if isinstance(a, str) else a for a in answer]
            terms = [
                _choice_parts(options[index])[1]
                for index in _option_indices(kind, options, answer)
            ]
            terms.extend(str(value) for value in (answer if isinstance(answer, list) else [answer]) if value)
        elif kind == "true_false":
            terms = ["此说法正确", "此说法错误", "这个说法成立", "这个说法不成立"]
        else:
            terms = [answer] if isinstance(answer, str) else []
        questions.append(QuizQuestion(
            index=len(questions), type=item["type"], stem=stem,
            options=[strip_inline_citation_noise(option) for option in options],
            answer=answer,
            explanation=strip_inline_citation_noise(str(item.get("explanation") or "")),
            knowledge_point=str(item.get("knowledge_point") or "")[:40],
            source_citation=item["source_citation"] if isinstance(item.get("source_citation"), str) else "",
            hint=clean_study_hint(item.get("hint"), terms),
        ))
    return questions


def _valid_generated_question(q: QuizQuestion) -> bool:
    if not q.explanation.strip():
        return False
    if q.type == "true_false":
        return isinstance(q.answer, bool)
    if q.type in {"fill_blank", "short_answer"}:
        return not q.options and isinstance(q.answer, str) and bool(q.answer.strip())
    if len(q.options) != 4:
        return False
    if q.type == "single_choice" and not isinstance(q.answer, str):
        return False
    if q.type == "multiple_choice" and (
        not isinstance(q.answer, list) or not 2 <= len(q.answer) <= 4
    ):
        return False
    selections = q.answer if isinstance(q.answer, list) else [q.answer]
    # Every displayed option must have its own selectable label, including distractors.
    return (
        all(isinstance(x, str) and x in ("A", "B", "C", "D") for x in selections)
        and len(set(selections)) == len(selections)
        and canonical_retry_answer(q.type, q.options, q.answer) == q.answer
        and len(_option_indices(q.type, q.options, list("ABCD"))) == 4
    )


def _validate_quiz_questions(
    questions: list[QuizQuestion],
    requested: Counter[str],
    *,
    count_mode: str = "fixed",
    mode: str = "instant",
) -> None:
    if count_mode == "auto":
        if not questions:
            raise WorkspaceError(
                502,
                "forge_invalid_model_output",
                "测验未生成任何有效题目。未保存这次小测，可以按原设置重试。",
            )
        if mode == "mock" and any(q.type == "short_answer" for q in questions):
            raise WorkspaceError(
                502,
                "forge_invalid_model_output",
                "模拟小测不支持简答自评题。未保存这次小测，可以重试。",
            )
    else:
        actual = Counter(q.type for q in questions)
        if actual != requested:
            raise WorkspaceError(
                502,
                "forge_invalid_model_output",
                f"测验的题数或题型不符合设置（需要 {requested.total()} 题，收到 {actual.total()} 题）。"
                "未保存这次小测，可以按原设置重试。",
            )
    unique_questions = {_question_dedup_fingerprint(q) for q in questions}
    if len(unique_questions) != len(questions) or not all(_valid_generated_question(q) for q in questions):
        raise WorkspaceError(
            502,
            "forge_invalid_model_output",
            "测验有重复或无效的题目。未保存这次小测，可以按原设置重试。",
        )


@selected_generation
async def _create_quiz_session(
    store: WorkspaceStore,
    notebook_id: str,
    req: QuizCreateRequest,
    *,
    routing: OutlineRun | None = None,
    on_stage: Any = None,
    confirmed_sources: ConfirmedSources | None = None,
    batch_provenance: tuple[str, str] | None = None,
) -> QuizSessionResponse:
    # Mode: mistake_retry builds directly from active mistakes without calling LLM
    if req.mode == "mistake_retry":
        with store.transaction(write=True) as conn:
            nb = conn.execute(
                "SELECT title, archived FROM notebooks WHERE id = ?", (notebook_id,)
            ).fetchone()
            if nb is None or int(nb["archived"]) != 0:
                raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")
            if req.mistake_ids:
                mrows = conn.execute(
                    """
                    SELECT * FROM forge_mistakes
                    WHERE notebook_id = ? AND is_removed = 0 AND question_type != 'review_only'
                    AND id IN (SELECT value FROM json_each(?))
                    ORDER BY updated_at DESC, id DESC
                    """,
                    (notebook_id, json.dumps(req.mistake_ids)),
                )
            else:
                mrows = conn.execute(
                    """
                    SELECT * FROM forge_mistakes
                    WHERE notebook_id = ? AND is_removed = 0 AND question_type != 'review_only'
                    AND (saved_as_good = 0 OR wrong_count > wrong_count_offset OR exam_origin_json IS NOT NULL)
                    ORDER BY retry_correct_count ASC, updated_at DESC
                    """,
                    (notebook_id,),
                )

            key_reviews = load_mistake_key_reviews(conn, notebook_id)
            questions = []
            for m in mrows:
                mid = str(m["id"])
                review = key_reviews.get(mid)
                if is_mistake_disputed_unresolved(review):
                    if req.mistake_ids:
                        raise WorkspaceError(
                            409,
                            "mistake_answer_disputed",
                            "所选错题已标记答案存疑且尚未更正答案，已暂停按原答案重练；请先更正答案或取消争议后再练。",
                        )
                    continue
                options = json.loads(m["options_json"] or "[]")
                raw_ans = review["corrected_answer"] if (review and review.get("has_corrected_answer")) else json.loads(m["answer_json"] or "null")
                key = canonical_retry_answer(m["question_type"], options, raw_ans)
                if key is None:
                    if req.mistake_ids:
                        raise WorkspaceError(409, "mistake_answer_ambiguous", "所选错题中有无法确定正确选项的题目，请单独复习。")
                    continue
                questions.append(QuizQuestion(
                    index=len(questions),
                    type=m["question_type"],
                    stem=str(m["stem"]),
                    options=options,
                    answer=key,
                    explanation=str(m["explanation"] or ""),
                    knowledge_point=str(m["knowledge_point"] or ""),
                    source_citation=str(m["source_citation"] or ""),
                    mistake_id=mid,
                    hint=str(m["hint"]),
                ))
                if not req.mistake_ids and len(questions) == 20:
                    break
            if not questions:
                raise WorkspaceError(
                    400, "no_active_mistakes", "当前没有可重做的错题。复习条目可在错题本里查看。"
                )
            session_id = str(uuid.uuid4())
            now = utc_now()
            title = req.title.strip() or f"{nb['title']} · 错题重刷（{len(questions)} 题）"
            conn.execute(
                """
                INSERT INTO forge_quiz_sessions (
                    id, notebook_id, title, mode, difficulty, generation_mode,
                    config_json, questions_json, answers_json,
                    score, total_count, correct_count, status, source_ids_json,
                    created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, 'mistake_retry', ?, 'grounded_offline', ?, ?, '{}', NULL, ?, 0, 'in_progress', '[]', ?, ?, NULL)
                """,
                (
                    session_id,
                    notebook_id,
                    title,
                    req.difficulty or "default",
                    json.dumps({"mode": "mistake_retry"}, ensure_ascii=False),
                    json.dumps([q.model_dump() for q in questions], ensure_ascii=False),
                    len(questions),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM forge_quiz_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        assert row is not None
        return _row_to_session(row)

    is_auto_count = req.count_mode == "auto"
    follow_source = is_auto_count and req.auto_strategy == "follow_source"
    total_requested = sum(max(0, int(v)) for v in req.counts.values())
    if not is_auto_count and total_requested <= 0:
        raise WorkspaceError(400, "invalid_quiz_counts", "请至少选择一种题型并设置不少于 1 道题。")

    if on_stage:
        on_stage("collecting", "正在读取课程资料…", 18, "")

    with store.transaction(write=False) as conn:
        runtime_target, quiz_budget, bundle, selection = collect_selection(
            conn, notebook_id, req, resolve_forge_provider_runtime, collect_course_evidence,
            follow_source=follow_source, confirmed_sources=confirmed_sources,
        )
        source_names = _quiz_source_names(conn, notebook_id)
        critic_target = (
            resolve_critic_provider_runtime(
                conn,
                primary_target=runtime_target,
                critic_provider_kind=req.critic_provider_kind,
                critic_provider_id=req.critic_provider_id,
                critic_recipient_revision=req.selected_critic_revision,
                critic_model=req.critic_model,
                critic_reasoning_effort=req.critic_reasoning_effort,
            )
            if req.quality_mode == "deep"
            else None
        )
        if routing:
            routing.prepare(conn, runtime_target, critic_target)
        from ..skills import resolve_skills_prompt

        quiz_skills = resolve_skills_prompt(conn, notebook_id, scope="quiz")
        weakness_prompt = ""
        if req.focus_weak_points and bundle.scope_mode == "balanced":
            from ..learning_profile import build_forge_weakness_focus_prompt

            weakness_prompt = build_forge_weakness_focus_prompt(conn, notebook_id)

    bundle = await finish_selection(store, notebook_id, routing, bundle, selection, collect_course_evidence)
    if bundle.scope_mode != "balanced":
        weakness_prompt = ""

    runtime_cap = resolve_model_capability(
        provider_kind=runtime_target.kind,
        cfg=runtime_target.cfg,
        model_id=runtime_target.model_id,
        reasoning_effort=runtime_target.reasoning_effort,
    )
    diff_desc = DIFFICULTY_DESCRIPTIONS.get(
        bundle.effective_difficulty, DIFFICULTY_DESCRIPTIONS["default"]
    )
    creativity_desc = CREATIVITY_LEVEL_DESCRIPTIONS.get(
        int(req.creativity_level), CREATIVITY_LEVEL_DESCRIPTIONS[2]
    )
    grounding_line = (
        "自由出题模式（最高优先级）：用户已主动开启不限课程资料的自由命题模式，请直接围绕用户指定的主题与补充提示词命制高质量题目；即使附带其他学科资料也严禁以资料不匹配为由拒答。"
        if req.allow_free_generation and bundle.scope_mode == "balanced"
        else (
            "严格要求：所有题目必须完全基于下方提供的课程已索引资料或会话内容，严禁虚空编造！"
            if int(req.creativity_level) <= 3
            else "命题锚点：以下方课程资料为主干，按思维发散档位要求适度拓展迁移，保证学科严谨性。"
        )
    )
    auto_mode_rules = ""
    if is_auto_count:
        if follow_source:
            auto_mode_rules = (
                "\n【自动题量 · 原卷/参考完整提取规则】\n"
                "- 请严格按所选原卷/参考资料的题号顺序与原始题型完整提取全部题目，绝不凭空编造原卷中未出现的题目，也不要遗漏原卷题目。\n"
                "- 若参考资料同时附带答案/解析文档，请严格按原卷题号逐题对齐正确答案与解析。\n"
                "- 在 JSON 字段 `has_more` 中如实标记：若原卷中仍有尚未提取的后续题目则设为 `true`，全部提取完毕后设为 `false`。\n"
            )
        else:
            auto_mode_rules = (
                "\n【自动题量 · 按资料知识密度覆盖规则】\n"
                "- 请依据课程资料的知识密度自主决定恰当的题型与题量，宁精勿水、绝不凑数。\n"
                "- 在 JSON 字段 `has_more` 中如实标记：若资料中仍有核心考点尚未覆盖值得继续出题则设为 `true`，已覆盖完毕设为 `false`。\n"
            )
        if req.mode == "mock":
            auto_mode_rules += "- 本次为模拟小测模式，严禁生成 `short_answer` 简答题。\n"

    sys_prompt = (
        "你是 ExamNotebook Forge 的交互测验出题专家。\n"
        f"{grounding_line}\n\n"
        f"{CONDENSED_TYPESETTING_RULES}\n\n"
        f"{EXAM_CRAFT_RUBRIC}\n\n"
        f"【难度要求】{diff_desc}\n"
        f"【思维发散度】{creativity_desc}\n"
        "【标题规范】JSON 中的 `title` 只写简洁主题名，严禁在标题中包含具体题数（如「（20题）」「(共30题)」）。\n"
        "请严格按照 JSON Schema 输出题目数组：\n"
        "- single_choice: options 为 4 项（如 `A. ...`），选项精炼等长，answer 为单个字母如 `A`。\n"
        "- multiple_choice: options 为 4 项，answer 为字母数组如 `[\"A\", \"C\"]`。\n"
        "- true_false: options 为 `[\"正确\", \"错误\"]`，answer 为布尔值 `true` 或 `false`。\n"
        "- short_answer: options 为空数组，answer 为简答参考答案，explanation 写明自评要点，hint 留空。\n"
        "- fill_blank: options 为空数组 `[]`，answer 为简短准确答案字符串。\n"
        "每题填写简明解析 explanation（不要在解析正文中重复“出自某资料”）、knowledge_point（不超过 15 字的考点名）以及极简 source_citation（仅写简短文件名或留空）。\n"
        + auto_mode_rules
        + (STUDY_HINT_INSTRUCTION if req.mode == "instant" or req.allow_mock_hints else "本次模拟小测的 hint 留空。")
    )
    if bundle.scope_mode == "strict_scope":
        sys_prompt += "\n严格限于所选范围的原文，不得加入先修、其他章节或外部知识。"
    elif bundle.scope_mode == "focus_with_prereq":
        sys_prompt += "\n重点考查指定范围，只将相关先修用作必要背景。"
    if quiz_skills.prompt_block:
        sys_prompt = f"{sys_prompt}\n\n{quiz_skills.prompt_block}"
    if weakness_prompt:
        sys_prompt = f"{sys_prompt}\n\n{weakness_prompt}"
    mode_label_hint = "即时刷题" if req.mode == "instant" else "模拟小测"
    draft_title = req.title.strip() or f"{bundle.notebook_title} · {mode_label_hint}"
    blueprint: PropositionBlueprint | None = None
    if req.quality_mode != "fast":
        if req.blueprint:
            try:
                blueprint = PropositionBlueprint.model_validate(req.blueprint)
            except Exception:
                blueprint = None
        if blueprint is None:
            with quiz_request(quiz_budget):
                blueprint = await generate_quiz_blueprint(
                    bundle, req, draft_title, runtime_target, on_stage=on_stage
                )

    past_exam_block = ""
    if bundle.has_past_exam_hint:
        if bundle.past_exam_fully_in_chunks:
            past_exam_block = "【提示】下方资料摘录已完整收录本课原卷/考纲全文，请直接参照其原题与风格，无需重复摘抄。\n"
        else:
            past_exam_block = f"参考本课真题出题口吻：\n{bundle.past_exam_excerpt[:2500]}\n"

    blueprint_block = render_blueprint_prompt_block(blueprint) if blueprint is not None else ""
    context = bundle.render_prompt_context(max_chars=quiz_budget.max_chars)
    citation = _quiz_citations(bundle, context, source_names)

    def sanitize(items: list[QuizQuestion]) -> list[QuizQuestion]:
        for item in items:
            item.source_citation = citation(item.source_citation)
        return items

    user_prompt = (
        f"课程名称：{bundle.notebook_title}\n"
        f"测验模式：{'即时刷题' if req.mode == 'instant' else '模拟小测'}\n"
        + past_exam_block
        + (f"用户补充说明：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
        + (f"\n{blueprint_block}\n" if blueprint_block else "")
        + "\n"
        + context
    )

    quiz_subscription_login: Any = None

    async def generate(
        counts: dict[str, int],
        existing: list[QuizQuestion],
        timeout: float,
        *,
        auto_batch_limit: int | None = None,
    ):
        nonlocal quiz_subscription_login
        if is_auto_count:
            batch_limit = max(1, int(auto_batch_limit or _QUIZ_BATCH_SIZE))
            strategy_note = "按原卷/参考完整提取" if follow_source else "按资料知识密度智能覆盖"
            header_line = (
                f"出题模式：自动题量（{strategy_note}，总上限 {req.max_total_count} 题；"
                f"本批最多输出 {batch_limit} 题，若还有未提取题目请将 has_more 设为 true，提取完毕后设为 false）"
            )
            batch_q_count = batch_limit
            active_schema = QUIZ_AUTO_JSON_SCHEMA
        else:
            counts_text = "、".join(f"{kind}: {count} 题" for kind, count in counts.items() if count > 0)
            if req.mode == "instant" and total_requested > sum(counts.values()):
                header_line = f"本套总题数：{total_requested} 题｜本批题型与数量：{counts_text}"
            else:
                header_line = f"题型与数量：{counts_text}"
            batch_q_count = max(1, sum(counts.values()))
            active_schema = QUIZ_JSON_SCHEMA

        avoid = ""
        if req.mode == "instant" or is_auto_count:
            recent = "\n".join(f"- {q.stem[:120]}" for q in existing[-24:])
            avoid = f"本套已收录 {len(existing)} 题。题干与考查场景须有所区别，不要复述这些题目：\n{recent}\n"
        full_user_prompt = f"{header_line}\n{avoid}{user_prompt}"
        with quiz_request(quiz_budget):
            quiz_plan = llm_bridge.plan_forge_execution(
                runtime_target,
                task_profile="batched_list",
                system_instructions=sys_prompt,
                user_prompt=full_user_prompt,
                estimated_content_tokens=max(1800, min(12000, batch_q_count * 320)),
                timeout_seconds=timeout,
            )
        if routing:
            await asyncio.sleep(0)
            routing.check()
        with quiz_request(quiz_budget), llm_bridge.bind_forge_execution_plan(quiz_plan):
            llm_res = await call_forge_llm_with_runtime(
                runtime_target, system_instructions=sys_prompt,
                user_prompt=full_user_prompt,
                json_schema=active_schema, schema_name="forge_interactive_quiz",
                timeout_seconds=quiz_plan.timeout_seconds,
                generation_params=quiz_plan.to_generation_params(),
            )
            if routing:
                routing.check()
            if llm_res.subscription_login is not None:
                quiz_subscription_login = llm_res.subscription_login
            return llm_res

    checkpoint_key = None
    parsed_title = ""
    provider, model = runtime_target.display_label, runtime_target.model_id
    questions: list[QuizQuestion] = []
    required_checks: set[tuple[int, str]] = set()
    failed_calculations: dict[tuple[int, str], str] = {}
    quiz_checks: dict[tuple[int, str], str] = {}
    if is_auto_count or req.mode == "instant":
        checkpoint_key = hashlib.sha256(json.dumps(
            [
                req.model_dump(mode="json", exclude={"outline_confirmation", "outline_selector"}), sys_prompt, user_prompt, bundle.source_ids,
                bundle.conversation_ids, runtime_target.kind, getattr(runtime_target.cfg, "id", None),
                runtime_target.model_id, runtime_target.reasoning_effort,
            ],
            sort_keys=True, ensure_ascii=False,
        ).encode()).hexdigest()
        with store.transaction(write=False) as conn:
            checkpoint = conn.execute(
                "SELECT questions_json, title FROM forge_quiz_checkpoints WHERE notebook_id = ? AND request_key = ?",
                (notebook_id, checkpoint_key),
            ).fetchone()
        if checkpoint:
            saved = json.loads(checkpoint["questions_json"])
            if isinstance(saved, list):
                # Old complete batches have no record of prior rejections. Only
                # fast quizzes and unfinished fixed batches are safe to resume.
                if req.quality_mode == "fast" or (not is_auto_count and len(saved) < total_requested):
                    questions = [QuizQuestion(**q) for q in saved]
            else:
                questions = [QuizQuestion(**q) for q in saved["questions"]]
                required_checks = {(number, kind) for number, kind in saved["required_checks"]}
                # Older histories could attribute an intermediate step to the
                # final answer. Preserve obligations, never the unsafe digest.
                if saved.get("calculation_history_version") == 3:
                    failed_calculations = {(n, k): digest for n, k, digest in saved.get("failed_calculations", [])}
                    quiz_checks = {(n, k): stamp for n, k, stamp in saved.get("quiz_checks", [])}
            if questions:
                sanitize(questions)
                parsed_title = reconcile_generated_title_count(str(checkpoint["title"]), unit="题")

    def save_checkpoint() -> None:
        rows = [q.model_dump() for q in questions]
        payload = rows if req.quality_mode == "fast" else {
            "questions": rows, "required_checks": sorted(required_checks),
            "calculation_history_version": 3,
            "quiz_checks": [[n, k, stamp] for (n, k), stamp in sorted(quiz_checks.items())],
            "failed_calculations": [[n, k, digest] for (n, k), digest in sorted(failed_calculations.items())],
        }
        with store.transaction(write=True) as conn:
            if routing:
                routing.check(conn)
            llm_bridge.verify_subscription_commit_login(quiz_subscription_login)
            conn.execute(
                """INSERT INTO forge_quiz_checkpoints (notebook_id, request_key, questions_json, title)
                   VALUES (?, ?, ?, ?) ON CONFLICT (notebook_id, request_key)
                   DO UPDATE SET questions_json = excluded.questions_json, title = excluded.title""",
                (notebook_id, checkpoint_key, json.dumps(payload, ensure_ascii=False), parsed_title),
            )

    def remember_conflicts(checks: set[tuple[int, str]]) -> None:
        # Keep the original batch until the verified result is committed. A
        # cancelled or failed repair must not remove any review obligations.
        # A new failure can invalidate a digest without adding a check.
        required_checks.update(checks)
        save_checkpoint()

    incomplete_extraction_reason: str | None = None
    if is_auto_count:
        auto_batch_size = 12 if runtime_cap.recommended_batch_scale <= 0.6 else _QUIZ_BATCH_SIZE
        max_total = int(req.max_total_count)
        seen = {_question_dedup_fingerprint(q) for q in questions}
        stalled = 0
        batch_num = 0
        max_batches = max(6, math.ceil(max_total / max(1, auto_batch_size)) + 4)
        prior_has_more = False
        has_more = False
        while not required_checks and len(questions) < max_total and batch_num < max_batches:
            batch_num += 1
            batch_limit = min(auto_batch_size, max_total - len(questions))
            if on_stage:
                pct = min(84, 22 + int(60 * len(questions) / max(1, max_total)))
                stage_text = (
                    f"已自动提取 {len(questions)} 题，正在继续提取第 {batch_num} 批…"
                    if questions
                    else f"正在按参考资料自动识别并提取题目（第 {batch_num} 批）…"
                )
                on_stage("generating", stage_text, pct, runtime_target.display_label)
            before = len(questions)
            try:
                res = await generate({}, questions, 480.0, auto_batch_limit=batch_limit)
            except WorkspaceError as exc:
                if questions:
                    raise WorkspaceError(
                        exc.status, exc.code,
                        f"已保存 {len(questions)} 题。用相同设置重新生成可继续。{exc.message}",
                    ) from exc
                raise
            if res.truncated:
                raise WorkspaceError(
                    502,
                    "forge_output_truncated",
                    (
                        f"已保存 {len(questions)} 题，但第 {batch_num} 批输出达到长度上限被截断，试卷不完整，未发布为成品。用相同设置重新生成可继续。"
                        if questions
                        else "模型输出达到长度上限被截断，题目不完整，未保存本次测验。请重试或切换更长输出模型。"
                    ),
                )
            model, provider = res.model, res.provider_name
            parsed = try_parse_json_object(res.text)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("questions"), list):
                stalled += 1
                if stalled > _QUIZ_MAX_RETRIES:
                    raise WorkspaceError(
                        502,
                        "forge_incomplete_quiz_batch" if questions else "forge_invalid_model_output",
                        (
                            f"已保存 {len(questions)} 题，但第 {batch_num} 批返回残缺或无法解析的内容，未将缺题试卷发布为成品。用相同设置重新生成可继续。"
                            if questions
                            else f"模型「{model}」连续未返回符合题库结构的有效题目，请重试或切换更强模型。"
                        ),
                    )
                continue
            if not parsed_title:
                parsed_title = reconcile_generated_title_count(str(parsed.get("title") or ""), unit="题")
            raw_has_more = parsed.get("has_more")
            if prior_has_more and not isinstance(raw_has_more, bool):
                stalled += 1
                if stalled > _QUIZ_MAX_RETRIES:
                    raise WorkspaceError(
                        502,
                        "forge_incomplete_quiz_batch",
                        f"已保存 {len(questions)} 题，但第 {batch_num} 批缺少续传完成标记（has_more），无法确认原卷已完整提取，未发布为成品。用相同设置重新生成可继续。",
                    )
                continue
            has_more = bool(raw_has_more) if isinstance(raw_has_more, bool) else False
            raw_list = parsed["questions"]
            parsed_items = sanitize(_parse_quiz_questions(parsed))
            malformed_raw = len(raw_list) - len(parsed_items)
            invalid_items = 0
            valid_candidates: list[tuple[QuizQuestion, str]] = []
            batch_seen = set(seen)
            for q in parsed_items:
                if req.mode == "mock" and q.type == "short_answer":
                    invalid_items += 1
                    continue
                fingerprint = _question_dedup_fingerprint(q)
                if fingerprint in batch_seen:
                    continue
                if not _valid_generated_question(q):
                    invalid_items += 1
                    continue
                batch_seen.add(fingerprint)
                valid_candidates.append((q, fingerprint))
            if malformed_raw > 0 or invalid_items > 0:
                stalled += 1
                if stalled > _QUIZ_MAX_RETRIES:
                    raise WorkspaceError(
                        502,
                        "forge_incomplete_quiz_batch" if questions else "forge_invalid_model_output",
                        (
                            f"已保存 {len(questions)} 题，但第 {batch_num} 批包含 {malformed_raw + invalid_items} 道残缺或无效题目，未将缺题试卷发布为成品。用相同设置重新生成可继续。"
                            if questions
                            else f"模型「{model}」返回的题目包含残缺或无效条目，未保存本次测验，请重试。"
                        ),
                    )
                continue
            for q, fingerprint in valid_candidates:
                if len(questions) >= max_total:
                    break
                questions.append(q.model_copy(update={"index": len(questions)}))
                seen.add(fingerprint)
            added_now = len(questions) - before
            if added_now > 0:
                stalled = 0
                prior_has_more = has_more
                save_checkpoint()
            else:
                if questions and not has_more and not (prior_has_more and len(raw_list) == 0):
                    break
                stalled += 1
                if stalled > _QUIZ_MAX_RETRIES:
                    raise WorkspaceError(
                        502,
                        "forge_incomplete_quiz_batch" if questions else "forge_invalid_model_output",
                        (
                            f"已保存 {len(questions)} 题，但后续批次未能续完剩余题目（返回空题集或持续未完），未将残缺试卷发布为成品。用相同设置重新生成可继续。"
                            if questions
                            else f"模型「{model}」连续未返回符合题库结构的有效题目，请重试或切换更强模型。"
                        ),
                    )
                continue
            if not has_more or len(questions) >= max_total:
                break
        if has_more and len(questions) < max_total and not required_checks:
            incomplete_extraction_reason = (
                f"已提取 {len(questions)} 题，但达到分批上限时仍有未提取题目（has_more=true），试卷不完整，用相同设置重新生成可继续。"
            )
    elif req.mode == "instant":
        remaining = Counter(req.counts)
        remaining.subtract(q.type for q in questions)
        seen = {_question_dedup_fingerprint(q) for q in questions}
        stalled = 0
        while len(questions) < total_requested:
            quota = _QUIZ_BATCH_SIZE
            batch: dict[str, int] = {}
            for kind, count in remaining.items():
                if count > 0 and quota > 0:
                    batch[kind] = min(count, quota)
                    quota -= batch[kind]
            if on_stage:
                pct = 20 + int(65 * len(questions) / total_requested)
                on_stage("generating", f"已生成 {len(questions)}/{total_requested} 题，正在补充下一批", pct, runtime_target.display_label)
            before = len(questions)
            try:
                res = await generate(batch, questions, 480.0)
            except WorkspaceError as exc:
                raise WorkspaceError(
                    exc.status, exc.code,
                    f"已保存 {len(questions)}/{total_requested} 题。用相同设置重新生成可继续。{exc.message}",
                ) from exc
            if res.truncated:
                raise WorkspaceError(
                    502,
                    "forge_output_truncated",
                    f"已保存 {len(questions)}/{total_requested} 题。模型输出被截断，未发布残缺测验，用相同设置重新生成可继续。",
                )
            model, provider = res.model, res.provider_name
            parsed = try_parse_json_object(res.text)
            if not parsed_title and parsed:
                parsed_title = reconcile_generated_title_count(str(parsed.get("title") or ""), unit="题")
            for q in sanitize(_parse_quiz_questions(parsed)):
                fingerprint = _question_dedup_fingerprint(q)
                if batch.get(q.type, 0) <= 0 or fingerprint in seen or not _valid_generated_question(q):
                    continue
                questions.append(q.model_copy(update={"index": len(questions)}))
                seen.add(fingerprint)
                batch[q.type] -= 1
                remaining[q.type] -= 1
            if len(questions) == before:
                stalled += 1
                if stalled > _QUIZ_MAX_RETRIES:
                    raise WorkspaceError(502, "forge_invalid_model_output",
                        f"已保存 {len(questions)}/{total_requested} 题。模型连续返回重复或无效题目，用相同设置可继续生成。")
                continue
            stalled = 0
            save_checkpoint()
    else:
        if on_stage:
            on_stage("generating", f"正在由 {runtime_target.display_label} 出题…", 48, runtime_target.display_label)
        res = await generate(req.counts, [], 900.0)
        if res.truncated:
            raise WorkspaceError(
                502,
                "forge_output_truncated",
                "模型输出达到长度上限被截断，未保存残缺测验。请重试或减少单次题量。",
            )
        model, provider = res.model, res.provider_name
        parsed = try_parse_json_object(res.text)
        parsed_title = reconcile_generated_title_count(str(parsed.get("title") or ""), unit="题") if parsed else ""
        questions = sanitize(_parse_quiz_questions(parsed))
        _validate_quiz_questions(questions, +Counter(req.counts), count_mode=req.count_mode, mode=req.mode)

    if not questions:
        raise WorkspaceError(
            502,
            "forge_invalid_model_output",
            f"模型「{model}」未返回符合题库结构的有效题目，请重试或切换更强模型。",
        )

    grounded_source_context = context if (not bundle.free_generation and bundle.chunks) else ""
    verification_outcome: VerificationOutcome | None = None
    source_key_conflicts_summary: list[dict[str, Any]] = []
    if req.quality_mode != "fast":
        questions, verification_outcome = await verify_and_repair_quiz_questions(
            questions,
            quality_mode=req.quality_mode,
            blueprint=blueprint,
            gen_target=runtime_target,
            critic_target=critic_target,
            on_stage=on_stage,
            required_checks=required_checks,
            failed_calculations=failed_calculations,
            quiz_checks=quiz_checks,
            on_conflicts=remember_conflicts if checkpoint_key is not None else None,
            source_context=grounded_source_context,
        )
    elif grounded_source_context:
        # In fast mode, deterministically audit source-vs-key conflicts so conflicting items carry
        # traceable conflict flags and are blocked from blind wrong-grading or mistake-book writes.
        src_conflicts = audit_quiz_source_key_conflicts(questions, grounded_source_context)
        if src_conflicts:
            conflict_by_num = {iss.question_number: iss for iss in src_conflicts}
            flagged: list[QuizQuestion] = []
            for idx, q in enumerate(questions, 1):
                iss = conflict_by_num.get(idx)
                if iss is not None:
                    flagged.append(
                        q.model_copy(
                            update={
                                "source_key_conflict": True,
                                "source_key_conflict_reason": iss.summary,
                                "source_key_evidence": iss.evidence,
                            }
                        )
                    )
                    source_key_conflicts_summary.append(
                        {
                            "question_number": idx,
                            "summary": iss.summary,
                            "evidence": iss.evidence,
                        }
                    )
                else:
                    flagged.append(q)
            questions = flagged
    # Recheck repaired items and resumed instant batches before publication.
    _validate_quiz_questions(questions, +Counter(req.counts), count_mode=req.count_mode, mode=req.mode)
    if verification_outcome is not None:
        verification_outcome.require_no_conflicts(required_checks)

    if on_stage:
        on_stage("saving", f"正在保存 {len(questions)} 道题…", 92, f"{provider} · {model}")

    mode_label = "即时刷题" if req.mode == "instant" else "模拟小测"
    clean_parsed_title = reconcile_generated_title_count(parsed_title, unit="题")
    title = req.title.strip() or clean_parsed_title or f"{bundle.notebook_title} · {mode_label}"
    session_id = str(uuid.uuid4())
    now = utc_now()
    actual_counts = dict(Counter(q.type for q in questions))
    quiz_config_payload: dict[str, Any] = {
        "counts": actual_counts if is_auto_count else req.counts,
        "actual_counts": actual_counts,
        "count_mode": req.count_mode,
        "auto_strategy": req.auto_strategy,
        "max_total_count": req.max_total_count,
        "extra_prompt": req.extra_prompt,
        "quality_mode": req.quality_mode,
        "provider": provider,
        "model": model,
        "allow_mock_hints": req.mode == "mock" and req.allow_mock_hints,
        "budget_tier": req.budget_tier,
        "grounding_strategy": req.grounding_strategy,
        "evidence_coverage": selection_coverage(bundle, routing, quiz_budget),
    }
    if is_auto_count and incomplete_extraction_reason:
        quiz_config_payload["incomplete_extraction"] = True
        quiz_config_payload["incomplete_reason"] = incomplete_extraction_reason
        quiz_config_payload["extracted_count"] = len(questions)
    if source_key_conflicts_summary:
        quiz_config_payload["source_key_conflicts"] = source_key_conflicts_summary
    if verification_outcome is not None:
        quiz_config_payload["verification_summary"] = verification_outcome.to_summary_dict()
    if batch_provenance is not None:
        quiz_config_payload["batch_id"] = batch_provenance[0]
        quiz_config_payload["batch_item_id"] = batch_provenance[1]

    with store.transaction(write=True) as conn:
        if routing:
            routing.check(conn)
        llm_bridge.verify_subscription_commit_login(quiz_subscription_login)
        if batch_provenance is not None:
            existing_row = conn.execute(
                """
                SELECT * FROM forge_quiz_sessions
                WHERE notebook_id = ?
                  AND json_extract(config_json, '$.batch_id') = ?
                  AND json_extract(config_json, '$.batch_item_id') = ?
                ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (notebook_id, batch_provenance[0], batch_provenance[1]),
            ).fetchone()
            if existing_row is not None:
                return _row_to_session(existing_row)
        # Repairs can return new text and files can change while the model runs.
        current = _quiz_source_names(conn, notebook_id)
        if current != source_names:
            citation = _quiz_citations(bundle, context, source_names, current)
        sanitize(questions)
        conn.execute(
            """
            INSERT INTO forge_quiz_sessions (
                id, notebook_id, title, mode, difficulty, generation_mode,
                config_json, questions_json, answers_json,
                score, total_count, correct_count, status, source_ids_json,
                created_at, updated_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, 'llm', ?, ?, '{}', NULL, ?, 0, 'in_progress', ?, ?, ?, NULL)
            """,
            (
                session_id,
                notebook_id,
                title,
                req.mode,
                bundle.effective_difficulty,
                json.dumps(quiz_config_payload, ensure_ascii=False),
                json.dumps([q.model_dump() for q in questions], ensure_ascii=False),
                len(questions),
                json.dumps(bundle.source_ids, ensure_ascii=False),
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM forge_quiz_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if checkpoint_key is not None and not incomplete_extraction_reason:
            conn.execute(
                "DELETE FROM forge_quiz_checkpoints WHERE notebook_id = ? AND request_key = ?",
                (notebook_id, checkpoint_key),
            )
    assert row is not None
    return _row_to_session(row)


def _insert_mistake_snapshot(
    conn: sqlite3.Connection, notebook_id: str, session_id: str, difficulty: str,
    question: QuizQuestion, now: str, *, selected: Any = None, as_good: bool = False,
) -> str:
    mistake_id = str(uuid.uuid4())
    wrong_options = {} if as_good else dict.fromkeys(_wrong_option_indices(
        question.type, question.options, question.answer, selected,
    ), 1)
    conn.execute(
        """
        INSERT INTO forge_mistakes (
            id, notebook_id, source_session_id, question_fingerprint, question_type, stem,
            options_json, answer_json, explanation, knowledge_point, source_citation, difficulty,
            created_at, updated_at, wrong_option_counts_json, hint, saved_as_good, wrong_count_offset
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mistake_id, notebook_id, session_id, _quiz_key(question),
            question.type, question.stem, json.dumps(question.options, ensure_ascii=False),
            json.dumps(question.answer, ensure_ascii=False), question.explanation, question.knowledge_point,
            question.source_citation, difficulty, now, now, json.dumps(wrong_options),
            question.hint, int(as_good), int(as_good),
        ),
    )
    return mistake_id


def collect_quiz_question(
    conn: sqlite3.Connection, notebook_id: str, session_id: str, question_index: int,
) -> MistakeResponse:
    row = conn.execute(
        "SELECT * FROM forge_quiz_sessions WHERE notebook_id = ? AND id = ?", (notebook_id, session_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "quiz_session_not_found", "未找到对应的测验会话。")
    session = _row_to_session(row, include_secrets=True)
    answer = session.answers.get(str(question_index))
    correct = answer.get("is_correct") if isinstance(answer, dict) else None
    if (not 0 <= question_index < len(session.questions) or not isinstance(correct, bool)
            or (session.mode == "mock" and session.status != "completed")
            or (correct and session.mode != "instant")):
        raise WorkspaceError(409, "quiz_question_not_collectable", "判分后可收录答错的题目，也可收录即时刷题中答对的好题。")
    question = session.questions[question_index]
    existing = _find_quiz_mistake(conn, notebook_id, question)
    now = utc_now()
    if existing is None:
        mistake_id = _insert_mistake_snapshot(
            conn, notebook_id, session_id, session.difficulty, question, now,
            as_good=correct, selected=answer.get("user_answer"),
        )
    else:
        mistake_id = str(existing["id"])
        if (correct and not existing["saved_as_good"]) or existing["is_removed"]:
            conn.execute(
                "UPDATE forge_mistakes SET saved_as_good = MAX(saved_as_good, ?), is_removed = 0, updated_at = ?, "
                "hint = CASE WHEN hint = '' THEN ? ELSE hint END WHERE id = ?",
                (int(correct), now, question.hint, mistake_id),
            )
    saved = conn.execute("SELECT * FROM forge_mistakes WHERE id = ?", (mistake_id,)).fetchone()
    assert saved is not None
    return _row_to_mistake(saved, _legacy_option_counts(conn, notebook_id, [saved]).get(mistake_id))


def _find_quiz_mistake(
    conn: sqlite3.Connection, notebook_id: str, question: QuizQuestion,
) -> sqlite3.Row | None:
    if question.mistake_id:
        existing = conn.execute(
            "SELECT * FROM forge_mistakes WHERE id = ? AND notebook_id = ?",
            (question.mistake_id, notebook_id),
        ).fetchone()
        if existing is not None:
            return existing
    key = _quiz_key(question)
    candidates = conn.execute(
        "SELECT * FROM forge_mistakes WHERE notebook_id = ? AND question_fingerprint IN (?, ?)",
        (notebook_id, key, _question_fingerprint(question.type, question.stem)),
    )
    return next((row for row in candidates if _stored_key(row) == key), None)


def _record_mistake_or_retry(
    conn: sqlite3.Connection,
    *,
    notebook_id: str,
    session_id: str,
    difficulty: str,
    question: QuizQuestion,
    user_answer: Any,
    is_correct: bool,
    now: str,
) -> tuple[bool, int | None]:
    existing = _find_quiz_mistake(conn, notebook_id, question)

    if not is_correct:
        if existing is not None:
            raw_counts = existing["wrong_option_counts_json"]
            if raw_counts is None:
                counts = dict(_legacy_option_counts(conn, notebook_id, [existing]).get(existing["id"], {}))
            else:
                counts = {int(index): count for index, count in json.loads(raw_counts).items()}
                if question.options == json.loads(existing["options_json"] or "[]"):
                    for index in _wrong_option_indices(question.type, question.options, question.answer, user_answer):
                        counts[index] = counts.get(index, 0) + 1
            conn.execute(
                """
                UPDATE forge_mistakes
                SET wrong_count = wrong_count + 1, is_removed = 0, updated_at = ?, wrong_option_counts_json = ?,
                    hint = CASE WHEN hint = '' THEN ? ELSE hint END
                WHERE id = ?
                """,
                (now, json.dumps(counts), question.hint, existing["id"]),
            )
            return True, int(existing["retry_correct_count"])
        _insert_mistake_snapshot(conn, notebook_id, session_id, difficulty, question, now, selected=user_answer)
        return True, 0

    # Correct answer: if it's in the mistake book (active), increment retry_correct_count (manual removal only!)
    if existing is not None and int(existing["is_removed"]) == 0:
        next_retry = int(existing["retry_correct_count"]) + 1
        conn.execute(
            "UPDATE forge_mistakes SET retry_correct_count = ?, updated_at = ? WHERE id = ?",
            (next_retry, now, existing["id"]),
        )
        return False, next_retry
    return False, None


def reveal_reference(
    conn: sqlite3.Connection, notebook_id: str, session_id: str, req: QuizReferenceRequest,
) -> QuizSessionResponse:
    row = conn.execute("SELECT * FROM forge_quiz_sessions WHERE notebook_id=? AND id=?",
                       (notebook_id, session_id)).fetchone()
    if row is None:
        raise WorkspaceError(404, "quiz_session_not_found", "未找到对应的测验会话。")
    session = _row_to_session(row)
    if (session.mode == "mock" or req.question_index >= len(session.questions)
            or session.questions[req.question_index].type != "short_answer"):
        raise WorkspaceError(409, "not_short_answer", "仅随堂简答题和对应错题可查看自评参考。")
    key = str(req.question_index)
    text = req.user_answer.strip()
    if not text:
        raise WorkspaceError(400, "empty_short_answer", "请先写下你的答案。")
    if key in session.answers or session.pending_short.get(key, text) != text:
        raise WorkspaceError(409, "short_answer_locked", "该题已提交，请刷新查看。")
    if key not in session.pending_short:
        session.pending_short[key] = text
        config = {**session.config, "pending_short": session.pending_short}
        conn.execute("UPDATE forge_quiz_sessions SET config_json=?, updated_at=? WHERE notebook_id=? AND id=?",
                     (json.dumps(config, ensure_ascii=False), utc_now(), notebook_id, session_id))
        row = conn.execute("SELECT * FROM forge_quiz_sessions WHERE notebook_id=? AND id=?",
                           (notebook_id, session_id)).fetchone()
    return _row_to_session(row, active_mistakes=_active_mistakes(conn, notebook_id))


def answer_quiz_question(
    conn: sqlite3.Connection,
    notebook_id: str,
    session_id: str,
    req: QuizAnswerRequest,
) -> QuizGradeResultResponse:
    row = conn.execute(
        "SELECT * FROM forge_quiz_sessions WHERE id = ? AND notebook_id = ?",
        (session_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "quiz_session_not_found", "未找到对应的测验会话。")

    session = _row_to_session(row, include_secrets=True)
    if session.mode == "mock" and session.status != "completed":
        raise WorkspaceError(
            409,
            "mock_quiz_requires_batch_submit",
            "模拟小测进行中不支持逐题提前判分，请全部作答后统一交卷。",
        )
    if req.question_index >= len(session.questions):
        raise WorkspaceError(400, "invalid_question_index", "题目索引超出范围。")

    question = session.questions[req.question_index]
    key = str(req.question_index)

    # Idempotency guard: if this question was already graded in this session, return existing result without double-counting!
    existing_ans = session.answers.get(key)
    if question.source_key_conflict:
        raise WorkspaceError(
            409,
            "quiz_source_key_conflict",
            question.source_key_conflict_reason or "本题参考答案与课程原文存在直接冲突，暂不参与自动判分或写入错题本。",
        )
    if question.type in ("single_choice", "multiple_choice") and question.answer is None:
        raise WorkspaceError(409, "mistake_answer_ambiguous", "题目标号或答案有歧义，仅供复习。")
    if req.give_up:
        if isinstance(existing_ans, dict) and "is_correct" in existing_ans:
            m_row = _find_quiz_mistake(conn, notebook_id, question)
            return QuizGradeResultResponse(
                session=_row_to_session(row, active_mistakes=_active_mistakes(conn, notebook_id)),
                question_index=req.question_index,
                is_correct=bool(existing_ans["is_correct"]),
                expected_answer=question.answer,
                explanation=question.explanation,
                mistake_recorded=False,
                retry_correct_count=int(m_row["retry_correct_count"]) if m_row and not m_row["is_removed"] else None,
            )
        if question.type == "short_answer" and key in session.pending_short:
            session.pending_short.pop(key, None)
            config = dict(session.config)
            if session.pending_short:
                config["pending_short"] = session.pending_short
            else:
                config.pop("pending_short", None)
            conn.execute(
                "UPDATE forge_quiz_sessions SET config_json=? WHERE notebook_id=? AND id=?",
                (json.dumps(config, ensure_ascii=False), notebook_id, session_id),
            )
        is_correct = False
        stored_user_answer: Any = None
    else:
        if question.type == "short_answer":
            if req.self_correct is None or not isinstance(req.user_answer, str) or not req.user_answer.strip():
                raise WorkspaceError(400, "self_rating_required", "请填写简答并对照参考答案自评。")
            submitted = existing_ans["user_answer"] if existing_ans else session.pending_short.get(key)
            if (submitted != req.user_answer.strip()
                    or (existing_ans and existing_ans["is_correct"] != req.self_correct)):
                raise WorkspaceError(409, "short_answer_conflict", "请先提交简答并以已保存的作答自评，不可重复修改。")
        elif req.self_correct is not None:
            raise WorkspaceError(400, "unexpected_self_rating", "该题型不能自评。")
        if isinstance(existing_ans, dict) and "is_correct" in existing_ans:
            m_row = _find_quiz_mistake(conn, notebook_id, question)
            return QuizGradeResultResponse(
                session=_row_to_session(row, active_mistakes=_active_mistakes(conn, notebook_id)),
                question_index=req.question_index,
                is_correct=bool(existing_ans["is_correct"]),
                expected_answer=question.answer,
                explanation=question.explanation,
                mistake_recorded=False,
                retry_correct_count=int(m_row["retry_correct_count"]) if m_row and not m_row["is_removed"] else None,
            )

        if question.type == "short_answer":
            is_correct = req.self_correct
            stored_user_answer = session.pending_short.pop(key)
            config = dict(session.config)
            if session.pending_short:
                config["pending_short"] = session.pending_short
            conn.execute("UPDATE forge_quiz_sessions SET config_json=? WHERE notebook_id=? AND id=?",
                         (json.dumps(config, ensure_ascii=False), notebook_id, session_id))
        else:
            is_correct = grade_answer(question, req.user_answer)
            stored_user_answer = req.user_answer
    now = utc_now()

    answers = dict(session.answers)
    answer_entry: dict[str, Any] = {
        "user_answer": stored_user_answer,
        "is_correct": is_correct,
        "answered_at": now,
    }
    if req.give_up:
        answer_entry["give_up"] = True
    answers[key] = answer_entry

    conn.execute(
        """
        INSERT INTO forge_quiz_attempts (
            id, session_id, notebook_id, question_index, question_type,
            knowledge_point, is_correct, user_answer_json, elapsed_ms, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            session_id,
            notebook_id,
            req.question_index,
            question.type,
            question.knowledge_point,
            1 if is_correct else 0,
            json.dumps(stored_user_answer, ensure_ascii=False),
            req.elapsed_ms,
            now,
        ),
    )

    mistake_recorded, retry_count = _record_mistake_or_retry(
        conn,
        notebook_id=notebook_id,
        session_id=session_id,
        difficulty=session.difficulty,
        question=question,
        user_answer=stored_user_answer,
        is_correct=is_correct,
        now=now,
    )

    correct_count = sum(1 for v in answers.values() if isinstance(v, dict) and v.get("is_correct"))
    all_done = len(answers) >= session.total_count and session.total_count > 0
    score = round((correct_count / session.total_count) * 100, 1) if session.total_count else 0.0
    status = "completed" if all_done else "in_progress"
    completed_at = now if all_done else session.completed_at

    conn.execute(
        """
        UPDATE forge_quiz_sessions
        SET answers_json = ?, correct_count = ?, score = ?,
            status = ?, updated_at = ?, completed_at = ?
        WHERE id = ? AND notebook_id = ?
        """,
        (
            json.dumps(answers, ensure_ascii=False),
            correct_count,
            score,
            status,
            now,
            completed_at,
            session_id,
            notebook_id,
        ),
    )

    updated_row = conn.execute(
        "SELECT * FROM forge_quiz_sessions WHERE id = ?", (session_id,)
    ).fetchone()
    assert updated_row is not None
    return QuizGradeResultResponse(
        session=_row_to_session(updated_row, active_mistakes=_active_mistakes(conn, notebook_id)),
        question_index=req.question_index,
        is_correct=is_correct,
        expected_answer=question.answer,
        explanation=question.explanation,
        mistake_recorded=mistake_recorded,
        retry_correct_count=retry_count,
    )


def _has_submitted_answer(value: Any) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, list):
        return any(str(v).strip() for v in value)
    if value is None:
        return False
    return bool(str(value).strip())


def submit_mock_quiz(
    conn: sqlite3.Connection,
    notebook_id: str,
    session_id: str,
    req: QuizBatchSubmitRequest,
) -> QuizSessionResponse:
    row = conn.execute(
        "SELECT * FROM forge_quiz_sessions WHERE id = ? AND notebook_id = ?",
        (session_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "quiz_session_not_found", "未找到对应的测验会话。")

    session = _row_to_session(row, include_secrets=True)
    if session.mode != "mock":
        raise WorkspaceError(409, "not_mock_quiz", "仅模拟小测支持统一交卷。")
    # Idempotency guard: already completed mock quiz returns stored score without duplicating attempts/mistakes
    if session.status == "completed":
        return _row_to_session(row, active_mistakes=_active_mistakes(conn, notebook_id))

    if any(q.type in ("single_choice", "multiple_choice") and q.answer is None for q in session.questions):
        raise WorkspaceError(409, "mistake_answer_ambiguous", "试卷含标号或答案有歧义的题目，仅供复习。")

    if session.questions and not any(_has_submitted_answer(req.answers.get(str(q.index))) for q in session.questions):
        raise WorkspaceError(
            400,
            "mock_quiz_empty_submission",
            "模拟小测尚未作答任何题目，未锁定交卷；请至少作答 1 题后再提交。",
        )

    gradable_questions = [q for q in session.questions if not q.source_key_conflict]
    if session.questions and not gradable_questions:
        raise WorkspaceError(
            409,
            "quiz_source_key_conflict",
            "本套模拟小测题目参考答案与课程原文存在直接冲突，已拦截自动判分与错题写入。",
        )

    now = utc_now()
    answers: dict[str, Any] = dict(session.answers)
    per_q_ms = req.elapsed_ms // max(1, len(gradable_questions))

    for q in session.questions:
        key = str(q.index)
        user_ans = req.answers.get(key)
        if q.source_key_conflict:
            answers[key] = {
                "user_answer": user_ans,
                "is_correct": None,
                "conflict_excluded": True,
                "conflict_reason": q.source_key_conflict_reason,
                "answered_at": now,
            }
            continue
        is_correct = grade_answer(q, user_ans)
        answers[key] = {
            "user_answer": user_ans,
            "is_correct": is_correct,
            "answered_at": now,
        }
        conn.execute(
            """
            INSERT INTO forge_quiz_attempts (
                id, session_id, notebook_id, question_index, question_type,
                knowledge_point, is_correct, user_answer_json, elapsed_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                session_id,
                notebook_id,
                q.index,
                q.type,
                q.knowledge_point,
                1 if is_correct else 0,
                json.dumps(user_ans, ensure_ascii=False),
                per_q_ms,
                now,
            ),
        )
        _record_mistake_or_retry(
            conn,
            notebook_id=notebook_id,
            session_id=session_id,
            difficulty=session.difficulty,
            question=q,
            user_answer=user_ans,
            is_correct=is_correct,
            now=now,
        )

    correct_count = sum(1 for v in answers.values() if isinstance(v, dict) and v.get("is_correct") is True)
    denom = max(1, len(gradable_questions))
    score = round((correct_count / denom) * 100, 1)
    conn.execute(
        """
        UPDATE forge_quiz_sessions
        SET answers_json = ?, correct_count = ?, score = ?,
            status = 'completed', updated_at = ?, completed_at = ?
        WHERE id = ? AND notebook_id = ?
        """,
        (
            json.dumps(answers, ensure_ascii=False),
            correct_count,
            score,
            now,
            now,
            session_id,
            notebook_id,
        ),
    )
    updated_row = conn.execute(
        "SELECT * FROM forge_quiz_sessions WHERE id = ?", (session_id,)
    ).fetchone()
    assert updated_row is not None
    return _row_to_session(updated_row, active_mistakes=_active_mistakes(conn, notebook_id))


def list_quiz_sessions(conn: sqlite3.Connection, notebook_id: str, target_id: str | None = None) -> list[QuizSessionResponse]:
    rows = conn.execute(
        """
        SELECT * FROM forge_quiz_sessions
        WHERE notebook_id = ?
        ORDER BY (id = ?) DESC, updated_at DESC, id ASC
        LIMIT 30
        """,
        (notebook_id, target_id),
    ).fetchall()
    active = _active_mistakes(conn, notebook_id)
    return [_row_to_session(r, active_mistakes=active) for r in rows]


def delete_quiz_session(conn: sqlite3.Connection, notebook_id: str, session_id: str) -> None:
    legacy = conn.execute(
        "SELECT * FROM forge_mistakes WHERE notebook_id = ? AND wrong_option_counts_json IS NULL",
        (notebook_id,),
    ).fetchall()
    counts = _legacy_option_counts(conn, notebook_id, legacy)
    conn.executemany(
        "UPDATE forge_mistakes SET wrong_option_counts_json = ? WHERE id = ?",
        [(json.dumps(counts.get(row["id"], {})), row["id"]) for row in legacy],
    )
    cur = conn.execute(
        "DELETE FROM forge_quiz_sessions WHERE id = ? AND notebook_id = ?",
        (session_id, notebook_id),
    )
    if cur.rowcount == 0:
        raise WorkspaceError(404, "quiz_session_not_found", "未找到对应的测验会话。")


def list_mistakes(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    include_removed: bool = False,
) -> list[MistakeResponse]:
    if include_removed:
        rows = conn.execute(
            """
            SELECT * FROM forge_mistakes
            WHERE notebook_id = ?
            ORDER BY is_removed ASC, updated_at DESC
            """,
            (notebook_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM forge_mistakes
            WHERE notebook_id = ? AND is_removed = 0
            ORDER BY updated_at DESC
            """,
            (notebook_id,),
        ).fetchall()
    return serialize_mistakes(conn, notebook_id, rows)


def serialize_mistakes(conn: sqlite3.Connection, notebook_id: str, rows: list[sqlite3.Row]) -> list[MistakeResponse]:
    from .chat_mistake_import import list_mistake_images_map

    counts = _legacy_option_counts(conn, notebook_id, rows)
    images_map = list_mistake_images_map(conn, notebook_id, [str(r["id"]) for r in rows])
    reviews = load_mistake_key_reviews(conn, notebook_id)
    return [
        _row_to_mistake(r, counts.get(r["id"]), images_map.get(str(r["id"])), reviews.get(str(r["id"])))
        for r in rows
    ]


def _next_monotonic_timestamp(previous: str | None) -> str:
    """Return a UTC timestamp strictly greater than *previous* even under coarse Windows clocks."""
    now = utc_now()
    if not previous or now > previous:
        return now
    try:
        parsed = datetime.fromisoformat(previous.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        bumped = (parsed + timedelta(microseconds=1)).astimezone(timezone.utc)
        return bumped.isoformat(timespec="microseconds").replace("+00:00", "Z")
    except ValueError:
        return now


def _raise_mistake_conflict(latest: MistakeResponse) -> None:
    raise HTTPException(
        status_code=409,
        detail={
            "code": "mistake_edit_conflict",
            "message": "这道题的资料已在其他窗口更新，未覆盖最新内容。请核对已保存内容后再决定。",
            "latest": latest.model_dump(),
        },
    )


def update_mistake(
    conn: sqlite3.Connection,
    notebook_id: str,
    mistake_id: str,
    req: MistakeUpdateRequest,
) -> MistakeResponse:
    row = conn.execute(
        "SELECT * FROM forge_mistakes WHERE id = ? AND notebook_id = ?",
        (mistake_id, notebook_id),
    ).fetchone()
    if row is None or row["is_removed"]:
        raise WorkspaceError(404, "mistake_not_found", "未找到对应的错题记录。")
    current = serialize_mistakes(conn, notebook_id, [row])[0]
    saved = {
        "user_note": current.user_note,
        "tags": current.tags,
        "reasons": current.reasons,
    }
    expected_stamps = [stamp for stamp in (req.base_updated_at, req.expected_updated_at) if stamp is not None]
    stamp_conflict = any(stamp != row["updated_at"] for stamp in expected_stamps)
    fields_conflict = req.expected is not None and req.expected.model_dump() != saved
    topic_conflict = (
        req.expected_knowledge_point is not None
        and req.expected_knowledge_point != str(row["knowledge_point"] or "")
    )
    if stamp_conflict or fields_conflict or topic_conflict:
        _raise_mistake_conflict(current)
    note = req.user_note if req.user_note is not None else saved["user_note"]
    tags = req.tags if req.tags is not None else saved["tags"]
    reasons = req.reasons if req.reasons is not None else saved["reasons"]
    clean_tags = list(dict.fromkeys(t.strip()[:30] for t in tags if t.strip()))[:12]
    clean_reasons = list(dict.fromkeys(reason.strip()[:40] for reason in reasons if reason.strip()))[:16]
    knowledge_point = req.knowledge_point.strip() if req.knowledge_point is not None else row["knowledge_point"]
    now = _next_monotonic_timestamp(str(row["updated_at"] or ""))
    changed = conn.execute(
        """
        UPDATE forge_mistakes
        SET user_note = ?, tags_json = ?, reasons_json = ?, knowledge_point = ?, updated_at = ?
        WHERE id = ? AND notebook_id = ? AND is_removed = 0 AND updated_at = ?
        """,
        (
            note,
            json.dumps(clean_tags, ensure_ascii=False),
            json.dumps(clean_reasons, ensure_ascii=False),
            knowledge_point,
            now,
            mistake_id,
            notebook_id,
            row["updated_at"],
        ),
    ).rowcount
    if not changed:
        refreshed = conn.execute(
            "SELECT * FROM forge_mistakes WHERE id = ? AND notebook_id = ?",
            (mistake_id, notebook_id),
        ).fetchone()
        if refreshed is None or refreshed["is_removed"]:
            raise WorkspaceError(404, "mistake_not_found", "未找到对应的错题记录。")
        _raise_mistake_conflict(serialize_mistakes(conn, notebook_id, [refreshed])[0])

    reviews = load_mistake_key_reviews(conn, notebook_id)
    has_review_patch = (
        req.answer_disputed is not None
        or req.dispute_reason is not None
        or "corrected_answer" in req.model_fields_set
    )
    if has_review_patch:
        review_entry = dict(reviews.get(mistake_id) or {})
        options = json.loads(row["options_json"] or "[]")
        raw_orig = json.loads(row["answer_json"] or "null")
        qtype = str(row["question_type"])
        if "corrected_answer" in req.model_fields_set:
            if req.corrected_answer is None or (isinstance(req.corrected_answer, str) and not req.corrected_answer.strip()):
                review_entry["has_corrected_answer"] = False
                review_entry.pop("corrected_answer", None)
            else:
                validated = _validate_corrected_answer(qtype, options, req.corrected_answer)
                review_entry["has_corrected_answer"] = True
                review_entry["corrected_answer"] = validated
                if req.answer_disputed is None:
                    review_entry["disputed"] = False
        if req.answer_disputed is not None:
            review_entry["disputed"] = bool(req.answer_disputed)
        if req.dispute_reason is not None:
            review_entry["dispute_reason"] = req.dispute_reason.strip()[:500]
        review_entry["original_answer"] = raw_orig
        review_entry["updated_at"] = now
        if not review_entry.get("disputed") and not review_entry.get("has_corrected_answer") and not review_entry.get("dispute_reason"):
            reviews.pop(mistake_id, None)
        else:
            reviews[mistake_id] = review_entry
        save_mistake_key_reviews(conn, notebook_id, reviews)

    updated = conn.execute("SELECT * FROM forge_mistakes WHERE id = ?", (mistake_id,)).fetchone()
    assert updated is not None
    return serialize_mistakes(conn, notebook_id, [updated])[0]


def set_mistake_removed(
    conn: sqlite3.Connection,
    notebook_id: str,
    mistake_id: str,
    *,
    removed: bool,
    expected_removed_at: str | None = None,
) -> MistakeResponse:
    row = conn.execute(
        "SELECT * FROM forge_mistakes WHERE id = ? AND notebook_id = ?",
        (mistake_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "mistake_not_found", "未找到对应的错题记录。")
    if bool(row["is_removed"]) != removed:
        if not removed and row["updated_at"] != expected_removed_at:
            raise WorkspaceError(409, "mistake_remove_changed", "这道题已有新的移出记录，请回到原测验重新收录。")
        row = conn.execute(
            "UPDATE forge_mistakes SET is_removed = ?, updated_at = ? WHERE id = ? RETURNING *",
            (int(removed), utc_now(), mistake_id),
        ).fetchone()
        assert row is not None
    counts = _legacy_option_counts(conn, notebook_id, [row])
    reviews = load_mistake_key_reviews(conn, notebook_id)
    return _row_to_mistake(row, counts.get(mistake_id), key_review=reviews.get(mistake_id))
