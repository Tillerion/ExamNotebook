"""Course-scoped search and pagination for the question book."""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from pydantic import BaseModel, Field

from .folders import require_folder
from .models import MistakeResponse
from .quiz_service import (
    canonical_retry_answer,
    is_mistake_disputed_unresolved,
    load_mistake_key_reviews,
    serialize_mistakes,
)

_DIMENSIONS = {
    "types": "effective_type",
    "topics": "knowledge_point",
    "exams": "json_extract(exam_origin_json, '$.asset_id')",
}
_ARRAY_DIMENSIONS = {"reasons": "reasons_json", "tags": "tags_json"}


class MistakeBrowseRequest(BaseModel):
    search: str = Field(default="", max_length=240)
    reasons: list[str] = Field(default_factory=list, max_length=50)
    tags: list[str] = Field(default_factory=list, max_length=50)
    types: list[str] = Field(default_factory=list, max_length=10)
    topics: list[str] = Field(default_factory=list, max_length=50)
    exams: list[str] = Field(default_factory=list, max_length=50)
    origins: list[Literal["wrong", "good"]] = Field(default_factory=list, max_length=2)
    retryable: bool | None = None
    practised: bool | None = None
    sort: Literal["recent", "wrong"] = "recent"
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=24, ge=1, le=100)
    folder_id: str | None = None


class MistakeOption(BaseModel):
    value: str
    label: str


class MistakePage(BaseModel):
    items: list[MistakeResponse]
    total: int
    retry_ids: list[str]
    default_retryable: int
    facets: dict[str, list[MistakeOption]]


def browse_mistakes(conn: sqlite3.Connection, notebook_id: str, req: MistakeBrowseRequest) -> MistakePage:
    base = "notebook_id = ? AND is_removed = 0"
    # Legacy imports retain their stored type. Apply the same read-time check as
    # serialization before filtering, counting or building the cross-page retry list.
    ambiguous = [
        row["id"] for row in conn.execute(
            f"SELECT id, question_type, options_json, answer_json FROM forge_mistakes WHERE {base} "
            "AND question_type IN ('single_choice', 'multiple_choice', 'true_false')", (notebook_id,),
        )
        if canonical_retry_answer(row["question_type"], json.loads(row["options_json"] or "[]"),
                                  json.loads(row["answer_json"] or "null")) is None
    ]
    source = "(SELECT *, CASE WHEN id IN (SELECT value FROM json_each(?)) THEN 'review_only' " \
             "ELSE question_type END AS effective_type FROM forge_mistakes)"
    base_params = [json.dumps(ambiguous), notebook_id]
    where = [base]
    parameters: list[object] = [*base_params]
    if req.folder_id == "unfiled":
        where.append("folder_id IS NULL")
    elif req.folder_id is not None:
        require_folder(conn, notebook_id, "mistakes", req.folder_id)
        where.append("folder_id = ?")
        parameters.append(req.folder_id)
    needle = req.search.strip()
    if needle:
        where.append("(instr(lower(stem), lower(?)) > 0 OR EXISTS ("
                     "SELECT 1 FROM json_each(tags_json) WHERE instr(lower(value), lower(?)) > 0))")
        parameters.extend((needle, needle))
    for key, column in _DIMENSIONS.items():
        values = getattr(req, key)
        if values:
            where.append(f"{column} IN (SELECT value FROM json_each(?))")
            parameters.append(json.dumps(values, ensure_ascii=False))
    for key, column in _ARRAY_DIMENSIONS.items():
        values = getattr(req, key)
        if values:
            where.append(f"EXISTS (SELECT 1 FROM json_each({column}) WHERE value IN (SELECT value FROM json_each(?)))")
            parameters.append(json.dumps(values, ensure_ascii=False))
    origin_clauses = []
    if "wrong" in req.origins:
        origin_clauses.append("wrong_count > wrong_count_offset")
    if "good" in req.origins:
        origin_clauses.append("saved_as_good = 1")
    if origin_clauses:
        where.append("(" + " OR ".join(origin_clauses) + ")")
    if req.retryable is not None:
        where.append("effective_type <> 'review_only'" if req.retryable else "effective_type = 'review_only'")
    if req.practised is not None:
        where.append("retry_correct_count > 0" if req.practised else "retry_correct_count = 0")
    sql_filter = " AND ".join(where)
    order = "wrong_count - wrong_count_offset DESC, " if req.sort == "wrong" else ""
    order += "updated_at DESC, id DESC"
    rows = conn.execute(
        f"SELECT * FROM {source} WHERE {sql_filter} ORDER BY {order} LIMIT ? OFFSET ?",
        [*parameters, req.limit, req.offset],
    ).fetchall()
    count = conn.execute(f"SELECT COUNT(*) FROM {source} WHERE {sql_filter}", parameters).fetchone()[0]
    key_reviews = load_mistake_key_reviews(conn, notebook_id)
    disputed_unresolved = {
        mid for mid, rev in key_reviews.items() if is_mistake_disputed_unresolved(rev)
    }
    retry_ids = [
        row["id"]
        for row in conn.execute(
            f"SELECT id FROM {source} WHERE {sql_filter} AND effective_type <> 'review_only' ORDER BY {order}",
            parameters,
        )
        if str(row["id"]) not in disputed_unresolved
    ]
    default_retryable_rows = conn.execute(
        f"SELECT id FROM {source} WHERE {base} AND effective_type <> 'review_only' "
        "AND (saved_as_good = 0 OR wrong_count > wrong_count_offset OR exam_origin_json IS NOT NULL)",
        base_params,
    ).fetchall()
    default_retryable = sum(1 for row in default_retryable_rows if str(row["id"]) not in disputed_unresolved)

    facets: dict[str, list[MistakeOption]] = {}
    for key, column in _DIMENSIONS.items():
        if key == "exams":
            values = conn.execute(
                f"SELECT {column} AS value, MAX(json_extract(exam_origin_json, '$.title')) AS label "
                f"FROM forge_mistakes WHERE {base} AND exam_origin_json IS NOT NULL GROUP BY value ORDER BY label",
                (notebook_id,),
            )
            facets[key] = [MistakeOption(value=row["value"], label=row["label"] or row["value"]) for row in values if row["value"]]
        else:
            values = conn.execute(f"SELECT DISTINCT {column} FROM {source} WHERE {base} ORDER BY {column}", base_params)
            facets[key] = [MistakeOption(value=row[0], label=row[0] or "未标注") for row in values]
    for key, column in _ARRAY_DIMENSIONS.items():
        values = conn.execute(
            f"SELECT DISTINCT value FROM forge_mistakes, json_each({column}) WHERE {base} ORDER BY value",
            (notebook_id,),
        )
        facets[key] = [MistakeOption(value=row[0], label=row[0]) for row in values]
    return MistakePage(
        items=serialize_mistakes(conn, notebook_id, rows), total=count, retry_ids=retry_ids,
        default_retryable=default_retryable, facets=facets,
    )
