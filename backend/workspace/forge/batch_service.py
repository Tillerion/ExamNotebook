"""SQLite-persisted serial batch queue for Forge (quiz, flashcards, report, exam_paper)."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any
import uuid

from fastapi import Request
from pydantic import ValidationError

from ..common import WorkspaceError, sanitize_error_text, utc_now
from ..db import WorkspaceManager, WorkspaceStore
from ..knowledge.contracts import INDEX_VERSION
from ..sources import OBSIDIAN_SOURCE_VISIBLE_SQL
from .content_service import create_report
from .exam_service import create_exam_paper
from .flashcard_service import generate_flashcards_batch
from .grounding import ConfirmedSources, ready_forge_sources
from ..providers.adapters import bind_http_attempt_budget
from .llm_bridge import (
    ForgeRecipients,
    bind_forge_recipients,
    is_fatal_access_or_model_error,
    is_fatal_auth_error,
    resolve_critic_provider_runtime,
    resolve_forge_provider_runtime,
)
from .models import (
    ExamPaperCreateRequest,
    FlashcardGenerateRequest,
    FlashcardResponse,
    ForgeBatchCreateRequest,
    ForgeBatchItemResponse,
    ForgeBatchJobResponse,
    ForgeBatchKind,
    ForgeBatchRetryItem,
    ForgeBatchRetryPreview,
    ForgeBatchScopeGroup,
    ForgeBatchScopeSuggestionsResponse,
    QuizCreateRequest,
    ReportCreateRequest,
    misplaced_scope,
)
from .quiz_service import create_quiz_session

_LOGGER = logging.getLogger(__name__)

MAX_BATCH_ITEMS = 20
MAX_SCOPE_LENGTH = 120
MAX_SCOPE_SUGGESTION_SOURCE_IDS = 200
MAX_CONSECUTIVE_FAILURES = 2
MAX_RECENT_BATCHES_PER_NOTEBOOK = 30
RESTART_INTERRUPTED_MESSAGE = "服务重启中断，可点击继续/重试剩余项"
_TERMINAL_BATCH_STATUSES: frozenset[str] = frozenset({"completed", "partial_failed", "cancelled"})

_TOOL_SHORT_LABELS: dict[ForgeBatchKind, str] = {
    "quiz": "随堂测验",
    "flashcards": "记忆闪卡",
    "report": "精讲报告",
    "exam_paper": "模拟试卷",
}

_COMMON_MODEL_KEYS: frozenset[str] = frozenset(
    {
        "provider_kind",
        "provider_id",
        "recipient_revision",
        "model",
        "reasoning_effort",
    }
)
_VERIFICATION_KEYS: frozenset[str] = frozenset(
    {
        "quality_mode",
        "critic_provider_kind",
        "critic_provider_id",
        "critic_recipient_revision",
        "critic_model",
        "critic_reasoning_effort",
    }
)
_ALLOWED_SHARED_CONFIG_KEYS: dict[ForgeBatchKind, frozenset[str]] = {
    "quiz": _COMMON_MODEL_KEYS
    | _VERIFICATION_KEYS
    | frozenset(
        {
            "mode",
            "count_mode",
            "auto_strategy",
            "max_total_count",
            "difficulty",
            "creativity_level",
            "counts",
            "allow_free_generation",
            "allow_mock_hints",
            "focus_weak_points",
        }
    ),
    "flashcards": _COMMON_MODEL_KEYS
    | frozenset(
        {
            "count",
            "count_mode",
            "focus_tags",
            "card_types",
            "difficulty",
            "allow_free_generation",
            "focus_weak_points",
        }
    ),
    "report": _COMMON_MODEL_KEYS
    | frozenset(
        {
            "preset",
            "difficulty",
            "allow_free_generation",
        }
    ),
    "exam_paper": _COMMON_MODEL_KEYS
    | _VERIFICATION_KEYS
    | frozenset(
        {
            "difficulty",
            "creativity_level",
            "exam_style",
            "answer_mode",
            "smart_whitespace",
            "structure_mode",
            "sections",
            "duration_minutes",
            "allow_free_generation",
            "focus_weak_points",
        }
    ),
}

_ITEM_REQUEST_MODELS: dict[ForgeBatchKind, type] = {
    "quiz": QuizCreateRequest,
    "flashcards": FlashcardGenerateRequest,
    "report": ReportCreateRequest,
    "exam_paper": ExamPaperCreateRequest,
}

_BARE_NUMERIC_OUTLINE_RE = re.compile(r"^\d+(?:[.\-]\d+)*$")


def sanitize_batch_text(raw: str | None, *, max_len: int = 300) -> str:
    """Strip local absolute paths and credential-like tokens before persistence or response."""
    return sanitize_error_text(raw, max_len=max_len, collapse_whitespace=True)


def _safe_json_loads(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _strip_extension(filename: str) -> str:
    cleaned = str(filename or "").strip()
    if not cleaned:
        return "未命名资料"
    stem = Path(cleaned).stem.strip()
    return (stem or cleaned)[:100]


def _dedup_strings(values: Collection[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        val = str(raw or "").strip()
        if not val or val in seen:
            continue
        seen.add(val)
        out.append(val)
    return out


def _clean_scopes(raw_scopes: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in raw_scopes:
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not text:
            continue
        if len(text) > MAX_SCOPE_LENGTH:
            raise WorkspaceError(
                422,
                "invalid_input",
                f"单条范围描述不能超过 {MAX_SCOPE_LENGTH} 字：{text[:24]}…",
            )
        if text not in seen:
            seen.add(text)
            cleaned.append(text)
    if not cleaned:
        raise WorkspaceError(422, "invalid_input", "请至少填写 1 条有效范围（每行 1–120 字）。")
    if len(cleaned) > MAX_BATCH_ITEMS:
        raise WorkspaceError(
            422,
            "batch_limit_exceeded",
            f"单批最多支持 {MAX_BATCH_ITEMS} 项，当前共有 {len(cleaned)} 条范围，请分批提交。",
        )
    return cleaned


def _batch_free_generation(config: dict[str, Any]) -> bool:
    # This untyped dictionary must agree with the StrictBool on every child request.
    flag = config.get("allow_free_generation", False)
    if not isinstance(flag, bool):
        raise WorkspaceError(
            422, "invalid_input",
            "自由生成开关 allow_free_generation 必须是布尔值 true 或 false，请检查后重新创建批次。",
        )
    return flag


def _validate_retry_scope(raw_payload: str, *, allow_free: bool, split_mode: str) -> list[str]:
    # Old batches could store a raw string/number on the parent and a coerced
    # boolean with the whole course on the child. Never infer intent from that list.
    payload = _safe_json_loads(raw_payload)
    ids = payload.get("source_ids")
    # Earlier quiz jobs serialized empty defaults. A durable split never
    # carries per-generation approval, selector or additional required IDs.
    if payload.get("required_source_ids") == []:
        payload.pop("required_source_ids")
    if (
        payload.get("outline_selector") is not None or payload.get("outline_confirmation") is not None
        or payload.get("grounding_strategy") == "llm_outline"
        or misplaced_scope(payload, {"source_ids", "conversation_ids", "allow_free_generation"})
        or _batch_free_generation(payload) != allow_free
        or not isinstance(ids, list)
        or any(not isinstance(sid, str) or not sid.strip() for sid in ids)
        or (not ids and not allow_free)
        or (split_mode == "per_source" and len(ids) != 1)
        or payload.get("conversation_ids")
    ):
        raise WorkspaceError(422, "invalid_input", "保存的批量资料范围无效或与自由生成开关不一致，请重新选源并创建批次。")
    return ids


def _legacy_scope(row: sqlite3.Row, shared: dict[str, Any]) -> bool:
    # An older per-scope job may have discarded the user's original selection.
    return row["split_mode"] == "per_scope" and shared.get("scope_validated") is not True


# Kept only for this run. A recovered queue must request a fresh confirmation.
RetryTargets = dict[str, ConfirmedSources | None]


def _retry_targets(
    conn: sqlite3.Connection, row: sqlite3.Row, item_id: str | None, confirmation_epoch: str,
) -> tuple[str, RetryTargets, ForgeBatchRetryPreview | None]:
    """Resolve the same saved targets for read-only preview and transactional recheck."""
    shared = _safe_json_loads(row["shared_payload_json"])
    if misplaced_scope(shared, {"allow_free_generation"}):
        raise WorkspaceError(422, "invalid_input", "保存的批量共享设置包含错位选源，请重新选源并创建批次。")
    allow_free = _batch_free_generation(shared)
    channel = str(shared.get("channel_key") or "default:default")
    children = conn.execute(
        """SELECT id, label, status, attempts, updated_at, payload_json FROM forge_batch_items
           WHERE batch_id = ? AND (? IS NULL OR id = ?) ORDER BY item_index""",
        (row["id"], item_id, item_id),
    ).fetchall()
    if item_id is not None:
        if not children:
            raise WorkspaceError(404, "batch_item_not_found", "未找到对应的批量子项。")
        if children[0]["status"] not in ("failed", "cancelled"):
            raise WorkspaceError(409, "batch_item_not_retryable", "该子项当前状态无需重试。")
    targets = [c for c in children if c["status"] in ("failed", "cancelled", "queued")]
    if not targets:
        raise WorkspaceError(409, "batch_nothing_to_retry", "该批次没有可重试或可继续的子项。")
    selection = {
        c["id"]: _validate_retry_scope(c["payload_json"], allow_free=allow_free, split_mode=row["split_mode"])
        for c in targets
    }
    if not _legacy_scope(row, shared) or not any(selection.values()):
        return channel, dict.fromkeys(selection), None

    # Never resolve the current course defaults. Reject unavailable or foreign IDs.
    ids = list(dict.fromkeys(sid for selected in selection.values() for sid in selected))
    files = {
        s["id"]: (s["filename"], s["version"])
        for s in ready_forge_sources(conn, row["notebook_id"], ids, error_status=422)
    }
    items = [
        ForgeBatchRetryItem(
            id=c["id"], label=c["label"],
            filenames=[files[sid][0] for sid in selection[c["id"]]],
            versions=[files[sid][1] for sid in selection[c["id"]]],
        )
        for c in targets
    ]
    # Expire open previews on restart, even if recovery did not modify any row.
    snapshot = [
        confirmation_epoch, row["notebook_id"], row["id"], row["updated_at"], item_id, row["shared_payload_json"],
        [tuple(c) for c in targets], files,
    ]
    confirmation = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    confirmed: RetryTargets = {key: {sid: files[sid] for sid in ids} for key, ids in selection.items()}
    return channel, confirmed, ForgeBatchRetryPreview(items=items, confirmation=confirmation)


def _whitelist_shared_config(kind: ForgeBatchKind, raw_config: dict[str, Any]) -> dict[str, Any]:
    allowed = _ALLOWED_SHARED_CONFIG_KEYS[kind]
    raw = raw_config if isinstance(raw_config, dict) else {}
    if kind in {"quiz", "flashcards", "report", "exam_paper"}:
        allowed = allowed | {"budget_tier"}
        if raw.get("grounding_strategy") == "llm_outline" or any(
            key in raw for key in ("outline_selector", "outline_confirmation")
        ):
            raise WorkspaceError(422, "invalid_input", "按资料拆分任务仅支持本地匹配。")
    normalized: dict[str, Any] = {}
    for key in allowed:
        if key in raw and raw[key] is not None:
            normalized[key] = raw[key]
    # Accept model_id alias cleanly if model was not explicitly set.
    if "model" not in normalized and isinstance(raw.get("model_id"), str) and raw["model_id"].strip():
        normalized["model"] = raw["model_id"].strip()
    if kind == "quiz" and normalized.get("mode") == "mistake_retry":
        raise WorkspaceError(
            422,
            "invalid_input",
            "批量生成不支持错题重刷模式，请选择即时刷题或模拟小测。",
        )
    if kind == "exam_paper":
        # Always force single paper per batch item to avoid nested batch explosion.
        normalized["paper_count"] = 1
    return normalized


def _render_item_title(
    *,
    kind: ForgeBatchKind,
    split_mode: str,
    title_template: str,
    course_title: str,
    label: str,
) -> str:
    tool_label = _TOOL_SHORT_LABELS[kind]
    tpl = title_template.strip()
    if tpl:
        rendered = tpl.replace("{{来源名}}", label).replace("{{范围}}", label)
    elif split_mode == "per_source":
        rendered = f"{label} · {tool_label}"
    else:
        rendered = f"{course_title} · {label} · {tool_label}"
    rendered = re.sub(r"\s+", " ", rendered).strip()
    return rendered[:120]


def _render_item_prompt(
    *,
    split_mode: str,
    prompt_template: str,
    label: str,
) -> str:
    tpl = prompt_template.strip()
    if split_mode == "per_scope":
        if "{{范围}}" in tpl:
            rendered = tpl.replace("{{范围}}", label).replace("{{来源名}}", label)
        else:
            prefix = f"【范围限制：仅覆盖 {label}】"
            rendered = f"{prefix}\n{tpl}" if tpl else prefix
    else:
        rendered = tpl.replace("{{来源名}}", label).replace("{{范围}}", label)
    return rendered.strip()[:2000]


def _tag_instruction(label: str) -> str:
    tag = label[:40].strip()
    return f"【专题标签：{tag}】请尽量在生成闪卡的 tags 中保留「{tag}」标签以便按章筛选。" if tag else ""


def _build_validated_item_payload(
    *,
    kind: ForgeBatchKind,
    split_mode: str,
    shared_config: dict[str, Any],
    source_ids: list[str],
    label: str,
    item_title: str,
    prompt_template: str,
) -> dict[str, Any]:
    item_payload: dict[str, Any] = dict(shared_config)
    item_payload["source_ids"] = list(source_ids)
    item_payload["conversation_ids"] = []
    rendered_prompt = _render_item_prompt(
        split_mode=split_mode,
        prompt_template=prompt_template,
        label=label,
    )

    if kind == "flashcards":
        existing_tags = item_payload.get("focus_tags")
        focus_tags = (
            [str(t).strip() for t in existing_tags if str(t).strip()]
            if isinstance(existing_tags, list)
            else []
        )
        scope_tag = label[:40].strip()
        if scope_tag and scope_tag not in focus_tags:
            focus_tags.append(scope_tag)
        item_payload["focus_tags"] = focus_tags[:10]
        tag_hint = _tag_instruction(label)
        combined = "\n".join(p for p in (rendered_prompt, tag_hint) if p).strip()[:2000]
        item_payload["extra_prompt"] = combined
    else:
        item_payload["title"] = item_title
        item_payload["extra_prompt"] = rendered_prompt
        if kind == "exam_paper":
            item_payload["paper_count"] = 1

    model_cls = _ITEM_REQUEST_MODELS[kind]
    try:
        validated = model_cls.model_validate(item_payload)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        msg = first.get("msg") or "批量参数校验失败。"
        raise WorkspaceError(422, "invalid_input", f"批量参数校验失败：{sanitize_batch_text(msg, max_len=160)}") from exc
    return validated.model_dump(mode="json", exclude={"outline_selector", "outline_confirmation", "required_source_ids"})


def _row_to_item_response(row: sqlite3.Row) -> ForgeBatchItemResponse:
    payload = _safe_json_loads(row["payload_json"])
    raw_sids = payload.get("source_ids")
    source_ids = [str(s) for s in raw_sids if isinstance(s, str)] if isinstance(raw_sids, list) else []
    item_title = str(payload.get("title") or "").strip() or str(row["label"])
    return ForgeBatchItemResponse(
        id=str(row["id"]),
        batch_id=str(row["batch_id"]),
        item_index=int(row["item_index"]),
        label=str(row["label"]),
        title=item_title,
        status=row["status"],
        source_ids=source_ids,
        result_id=row["result_id"],
        result_kind=row["result_kind"],
        result_title=row["result_title"],
        result_count=row["result_count"],
        error_message=sanitize_batch_text(row["error_message"]),
        attempts=int(row["attempts"] or 0),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_batch_response(
    row: sqlite3.Row,
    item_rows: list[sqlite3.Row],
) -> ForgeBatchJobResponse:
    shared = _safe_json_loads(row["shared_payload_json"])
    model_label = sanitize_batch_text(str(shared.get("model_label") or ""), max_len=120)
    items = [_row_to_item_response(item) for item in item_rows]
    return ForgeBatchJobResponse(
        id=str(row["id"]),
        notebook_id=str(row["notebook_id"]),
        kind=row["kind"],
        title=str(row["title"]),
        split_mode=row["split_mode"],
        status=row["status"],
        total_items=int(row["total_items"] or 0),
        completed_items=int(row["completed_items"] or 0),
        failed_items=int(row["failed_items"] or 0),
        concurrency=int(row["concurrency"] or 1),
        model_label=model_label,
        error_message=sanitize_batch_text(row["error_message"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        finished_at=row["finished_at"],
        items=items,
        needs_retry_confirmation=_legacy_scope(row, shared) and any(item.source_ids for item in items),
    )


def _recount_batch_stats(conn: sqlite3.Connection, batch_id: str) -> tuple[int, int, int, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS cnt FROM forge_batch_items WHERE batch_id = ? GROUP BY status",
        (batch_id,),
    ).fetchall()
    counts = {str(r["status"]): int(r["cnt"]) for r in rows}
    return (
        counts.get("completed", 0),
        counts.get("failed", 0),
        counts.get("queued", 0),
        counts.get("cancelled", 0),
    )


def _reconcile_persisted_batch_item(
    conn: sqlite3.Connection,
    notebook_id: str,
    kind: str,
    batch_id: str,
    item_row: sqlite3.Row,
) -> tuple[str | None, str, str, int] | None:
    """Check whether a batch item's artifact was already committed to its business table before crash."""
    item_id = str(item_row["id"])
    if kind == "report":
        row = conn.execute(
            """
            SELECT id, title FROM forge_assets
            WHERE notebook_id = ? AND kind = 'report'
              AND (
                  (json_extract(meta_json, '$.batch_id') = ? AND json_extract(meta_json, '$.batch_item_id') = ?)
                  OR json_extract(meta_json, '$.client_request_id') = ?
              )
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (notebook_id, batch_id, item_id, f"fbatch:{batch_id}:{item_id}"),
        ).fetchone()
        if row is not None:
            return str(row["id"]), "report", str(row["title"]), 1
        return None

    if kind == "exam_paper":
        row = conn.execute(
            """
            SELECT id, title FROM forge_assets
            WHERE notebook_id = ? AND kind = 'exam_paper'
              AND json_extract(meta_json, '$.batch_id') = ?
              AND json_extract(meta_json, '$.batch_item_id') = ?
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (notebook_id, batch_id, item_id),
        ).fetchone()
        if row is not None:
            return str(row["id"]), "exam_paper", str(row["title"]), 1
        return None

    if kind == "quiz":
        row = conn.execute(
            """
            SELECT id, title, total_count FROM forge_quiz_sessions
            WHERE notebook_id = ?
              AND json_extract(config_json, '$.batch_id') = ?
              AND json_extract(config_json, '$.batch_item_id') = ?
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (notebook_id, batch_id, item_id),
        ).fetchone()
        if row is not None:
            return str(row["id"]), "quiz", str(row["title"]), int(row["total_count"] or 0)
        return None

    if kind == "flashcards":
        payload = _safe_json_loads(item_row["payload_json"])
        progress = payload.pop(_CARD_PROGRESS, None)
        saved_count = int(item_row["result_count"] or 0)
        if not isinstance(progress, dict) or not isinstance(payload.get("source_ids"), list):
            return None
        ids, hashes, finished = progress.get("ids"), progress.get("fronts"), progress.get("finished")
        if (
            finished is not True
            or not isinstance(ids, list)
            or not isinstance(hashes, list)
            or not all(isinstance(x, str) and x for x in ids + hashes)
            or len(ids) != saved_count
            or len(set(ids)) != saved_count
            or len(set(hashes)) != saved_count
            or progress != _card_progress(batch_id, item_id, payload, ids, frozenset(hashes), finished)
        ):
            return None
        result_id: str | None = None
        if ids:
            ph = ",".join("?" for _ in ids)
            live = {
                str(r[0])
                for r in conn.execute(
                    f"SELECT id FROM forge_flashcards WHERE notebook_id = ? AND id IN ({ph})",
                    (notebook_id, *ids),
                )
            }
            result_id = next((cid for cid in ids if cid in live), None)
        label = str(item_row["label"])
        return result_id, "flashcards", f"{label} · 新增 {len(ids)} 张闪卡", len(ids)

    return None


def _apply_reconciled_item(
    conn: sqlite3.Connection,
    item_id: str,
    reconciled: tuple[str | None, str, str, int],
    *,
    now: str,
) -> None:
    res_id, res_kind, res_title, res_count = reconciled
    conn.execute(
        """
        UPDATE forge_batch_items
        SET status = 'completed',
            result_id = ?,
            result_kind = ?,
            result_title = ?,
            result_count = ?,
            error_message = '',
            updated_at = ?
        WHERE id = ?
        """,
        (
            res_id,
            res_kind,
            sanitize_batch_text(res_title, max_len=160),
            int(res_count),
            now,
            item_id,
        ),
    )


def _finalize_recovered_batch_status(
    conn: sqlite3.Connection,
    batch_id: str,
    *,
    total_items: int,
    now: str,
    interrupted_message: str = RESTART_INTERRUPTED_MESSAGE,
) -> str:
    """Set the accurate post-recovery batch status, auto-completing if all items are already done."""
    completed_cnt, failed_cnt, queued_cnt, cancelled_cnt = _recount_batch_stats(conn, batch_id)
    if (
        failed_cnt == 0
        and queued_cnt == 0
        and cancelled_cnt == 0
        and completed_cnt > 0
        and (total_items == 0 or completed_cnt >= total_items)
    ):
        conn.execute(
            """
            UPDATE forge_batch_jobs
            SET status = 'completed',
                completed_items = ?,
                failed_items = 0,
                error_message = '',
                updated_at = ?,
                finished_at = COALESCE(finished_at, ?)
            WHERE id = ?
            """,
            (completed_cnt, now, now, batch_id),
        )
        return "completed"
    if failed_cnt == 0 and queued_cnt == 0 and cancelled_cnt > 0:
        cancel_msg = (
            f"已取消剩余任务（已保留 {completed_cnt} 项已完成成果）"
            if completed_cnt > 0
            else "已取消批量任务"
        )
        conn.execute(
            """
            UPDATE forge_batch_jobs
            SET status = 'cancelled',
                completed_items = ?,
                failed_items = 0,
                error_message = ?,
                updated_at = ?,
                finished_at = COALESCE(finished_at, ?)
            WHERE id = ?
            """,
            (completed_cnt, cancel_msg, now, now, batch_id),
        )
        return "cancelled"
    conn.execute(
        """
        UPDATE forge_batch_jobs
        SET status = 'paused_error',
            completed_items = ?,
            failed_items = ?,
            error_message = ?,
            updated_at = ?,
            finished_at = NULL
        WHERE id = ?
        """,
        (completed_cnt, failed_cnt, interrupted_message, now, batch_id),
    )
    return "paused_error"


def recover_interrupted_forge_batches(
    store: WorkspaceStore,
    *,
    active_batch_ids: Collection[str] = (),
) -> int:
    """Reconcile already-persisted artifacts and recover orphaned batches after server restart."""
    active_set = set(active_batch_ids)
    with store.transaction(write=False) as conn:
        batch_rows = conn.execute(
            """
            SELECT id FROM forge_batch_jobs
            WHERE status IN ('running', 'queued', 'paused_error')
            """
        ).fetchall()
        item_batch_rows = conn.execute(
            "SELECT DISTINCT batch_id FROM forge_batch_items WHERE status = 'running'"
        ).fetchall()
    candidate_ids = (
        {str(r["id"]) for r in batch_rows} | {str(r["batch_id"]) for r in item_batch_rows}
    ) - active_set
    if not candidate_ids:
        return 0

    now = utc_now()
    recovered = 0
    with store.transaction(write=True) as conn:
        for batch_id in sorted(candidate_ids):
            if batch_id in active_set:
                continue
            row = conn.execute(
                "SELECT id, notebook_id, kind, status, total_items FROM forge_batch_jobs WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if row is None:
                continue
            notebook_id = str(row["notebook_id"])
            kind = str(row["kind"])
            orig_status = str(row["status"])
            total_items = int(row["total_items"] or 0)

            running_rows = conn.execute(
                "SELECT * FROM forge_batch_items WHERE batch_id = ? AND status = 'running' ORDER BY item_index ASC",
                (batch_id,),
            ).fetchall()
            reconciled_running = 0
            interrupted_running = 0
            for item_row in running_rows:
                reconciled = _reconcile_persisted_batch_item(conn, notebook_id, kind, batch_id, item_row)
                if reconciled is not None:
                    _apply_reconciled_item(conn, str(item_row["id"]), reconciled, now=now)
                    reconciled_running += 1
                else:
                    conn.execute(
                        "UPDATE forge_batch_items SET status = 'failed', error_message = ?, updated_at = ? "
                        "WHERE id = ? AND status = 'running'",
                        (RESTART_INTERRUPTED_MESSAGE, now, str(item_row["id"])),
                    )
                    interrupted_running += 1

            # Also reconcile any previously-failed or queued items whose artifact is already persisted.
            reconcilable_rows = conn.execute(
                "SELECT * FROM forge_batch_items WHERE batch_id = ? AND status IN ('failed', 'queued') AND result_id IS NULL ORDER BY item_index ASC",
                (batch_id,),
            ).fetchall()
            reconciled_other = 0
            for item_row in reconcilable_rows:
                reconciled = _reconcile_persisted_batch_item(conn, notebook_id, kind, batch_id, item_row)
                if reconciled is not None:
                    _apply_reconciled_item(conn, str(item_row["id"]), reconciled, now=now)
                    reconciled_other += 1

            completed_cnt, failed_cnt, queued_cnt, cancelled_cnt = _recount_batch_stats(conn, batch_id)
            all_done = (
                failed_cnt == 0
                and queued_cnt == 0
                and cancelled_cnt == 0
                and completed_cnt > 0
                and (total_items == 0 or completed_cnt >= total_items)
            )
            if orig_status in ("running", "queued") or running_rows or reconciled_other > 0 or (orig_status == "paused_error" and all_done):
                _finalize_recovered_batch_status(
                    conn,
                    batch_id,
                    total_items=total_items,
                    now=now,
                    interrupted_message=RESTART_INTERRUPTED_MESSAGE,
                )
                recovered += 1
    return recovered


_CARD_PROGRESS = "_flashcard_progress_v1"


def _card_progress(
    batch_id: str, item_id: str, payload: dict[str, Any],
    ids: list[str], fronts: frozenset[str], finished: bool,
) -> dict[str, Any]:
    # Bind saved work to this exact child and original request, including its source selection.
    data = [batch_id, item_id, payload, ids, sorted(fronts), finished]
    checksum = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return {"ids": ids, "fronts": sorted(fronts), "finished": finished, "checksum": checksum}


async def _generate_item_cards(
    store: WorkspaceStore, notebook_id: str, batch_id: str, item_id: str, label: str,
    payload: dict[str, Any], saved_count: int, *, confirmed_sources: ConfirmedSources | None,
) -> tuple[str | None, str, str, int]:
    progress = payload.pop(_CARD_PROGRESS, None)
    # An attempted legacy item may have committed cards without recording any ownership.
    # Never infer progress from a deck's size, current text, timestamps or editable tags.
    invalid = WorkspaceError(409, "flashcard_progress_unknown", "无法确认此项已保存的闪卡，已停止补做。请核对卡盒后另建剩余任务。")
    if not isinstance(progress, dict) or not isinstance(payload.get("source_ids"), list):
        raise invalid
    ids, hashes, finished = progress.get("ids"), progress.get("fronts"), progress.get("finished")
    if (
        not isinstance(ids, list) or not isinstance(hashes, list) or not isinstance(finished, bool)
        or not all(isinstance(x, str) and x for x in ids + hashes)
        or len(ids) != saved_count or len(set(ids)) != saved_count or len(set(hashes)) != saved_count
        or progress != _card_progress(batch_id, item_id, payload, ids, frozenset(hashes), finished)
    ):
        raise invalid
    req = FlashcardGenerateRequest.model_validate(payload)
    # Generated tagging instructions and opaque list labels are not source
    # requirements. Preserve the user's actual topic, chapter and restrictions.
    from .local_scope import _GROUP, _STRICT, _terms

    scope_hint = req.extra_prompt.removesuffix(_tag_instruction(label)).strip()
    prefix = f"【范围限制：仅覆盖 {label}】"
    if scope_hint.startswith(prefix) and not (_terms(label) or _GROUP.search(label) or _STRICT.search(label)):
        scope_hint = scope_hint[len(prefix):].strip()

    def save_chunk(
        conn: sqlite3.Connection, cards: list[FlashcardResponse], fronts: frozenset[str], done: bool,
    ) -> None:
        tag = re.sub(r"\s+", " ", label).strip()[:40]
        source_id = req.source_ids[0] if len(req.source_ids) == 1 else None
        for card in cards:
            tags = card.tags + ([tag] if tag and tag not in card.tags else [])
            conn.execute(
                "UPDATE forge_flashcards SET tags_json = ?, source_id = ? WHERE notebook_id = ? AND id = ?",
                (json.dumps(tags, ensure_ascii=False), source_id, notebook_id, card.id),
            )
        ids.extend(c.id for c in cards)
        snapshot = _card_progress(batch_id, item_id, payload, ids, fronts, done)
        updated = conn.execute(
            """UPDATE forge_batch_items SET payload_json = ?, result_count = ?, updated_at = ?
               WHERE id = ? AND batch_id = ? AND status = 'running' AND COALESCE(result_count, 0) = ?""",
            (json.dumps({**payload, _CARD_PROGRESS: snapshot}, ensure_ascii=False), len(ids), utc_now(),
             item_id, batch_id, len(ids) - len(cards)),
        )
        if updated.rowcount != 1:
            raise invalid

    if not finished:
        await generate_flashcards_batch(
            store, notebook_id, req, saved_fronts=frozenset(hashes), on_batch_write=save_chunk,
            confirmed_sources=confirmed_sources, batch_scope_hint=scope_hint,
        )

    # Deletion does not undo generation or authorize a replacement. Link only to a surviving card.
    with store.transaction(write=False) as conn:
        placeholders = ",".join("?" for _ in ids)
        live = {row[0] for row in conn.execute(
            f"SELECT id FROM forge_flashcards WHERE notebook_id = ? AND id IN ({placeholders})",
            (notebook_id, *ids),
        )}
    result_id = next((cid for cid in ids if cid in live), None)
    return result_id, "flashcards", f"{label} · 新增 {len(ids)} 张闪卡", len(ids)


def get_batch_scope_suggestions(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    source_ids: list[str] | None = None,
) -> ForgeBatchScopeSuggestionsResponse:
    """Summarize active StudyBook chapters and ready source outlines for one-click scope import."""
    book_groups: list[ForgeBatchScopeGroup] = []
    book_rows = conn.execute(
        """
        SELECT id, title FROM forge_books
        WHERE notebook_id = ?
        ORDER BY updated_at DESC, id ASC
        LIMIT 5
        """,
        (notebook_id,),
    ).fetchall()
    for brow in book_rows:
        chapters = conn.execute(
            """
            SELECT chapter_index, title FROM forge_book_chapters
            WHERE book_id = ? AND notebook_id = ? AND status != 'skipped'
            ORDER BY chapter_index ASC, id ASC
            """,
            (brow["id"], notebook_id),
        ).fetchall()
        scopes = []
        for ch in chapters:
            t = re.sub(r"\s+", " ", str(ch["title"] or "")).strip()[:MAX_SCOPE_LENGTH]
            if t and t not in scopes:
                scopes.append(t)
        if scopes:
            book_groups.append(
                ForgeBatchScopeGroup(
                    id=str(brow["id"]),
                    label=str(brow["title"] or "精讲教材"),
                    scopes=scopes[:MAX_BATCH_ITEMS],
                )
            )

    outline_groups: list[ForgeBatchScopeGroup] = []
    filter_ids = _dedup_strings(source_ids or [])
    if len(filter_ids) > MAX_SCOPE_SUGGESTION_SOURCE_IDS:
        raise WorkspaceError(
            422,
            "invalid_input",
            f"source_ids 最多支持 {MAX_SCOPE_SUGGESTION_SOURCE_IDS} 项。",
        )
    if source_ids is not None and not filter_ids:
        outline_rows = []
    elif filter_ids:
        ph = ",".join("?" for _ in filter_ids)
        outline_rows = conn.execute(
            f"""
            SELECT o.source_id, s.filename, o.outline_json
            FROM source_outlines AS o
            JOIN sources AS s
              ON s.id = o.source_id
             AND s.notebook_id = o.notebook_id
             AND s.version = o.source_version
            WHERE o.notebook_id = ? AND s.index_status = 'ready' AND o.source_id IN ({ph})
              AND o.index_version = ? AND {OBSIDIAN_SOURCE_VISIBLE_SQL}
            ORDER BY s.created_at DESC, s.id ASC
            LIMIT 20
            """,
            (notebook_id, *filter_ids, INDEX_VERSION),
        ).fetchall()
    else:
        outline_rows = conn.execute(
            f"""
            SELECT o.source_id, s.filename, o.outline_json
            FROM source_outlines AS o
            JOIN sources AS s
              ON s.id = o.source_id
             AND s.notebook_id = o.notebook_id
             AND s.version = o.source_version
            WHERE o.notebook_id = ? AND s.index_status = 'ready'
              AND o.index_version = ? AND {OBSIDIAN_SOURCE_VISIBLE_SQL}
            ORDER BY s.created_at DESC, s.id ASC
            LIMIT 12
            """,
            (notebook_id, INDEX_VERSION),
        ).fetchall()

    for orow in outline_rows:
        raw = orow["outline_json"]
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            nodes = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(nodes, list):
            continue
        scopes: list[str] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("is_fallback_root"):
                continue
            level = node.get("level")
            if isinstance(level, int) and level > 1:
                continue
            title = re.sub(r"\s+", " ", str(node.get("title") or "")).strip()
            if not title or _BARE_NUMERIC_OUTLINE_RE.match(title):
                continue
            title = title[:MAX_SCOPE_LENGTH]
            if title not in scopes:
                scopes.append(title)
            if len(scopes) >= MAX_BATCH_ITEMS:
                break
        if scopes:
            outline_groups.append(
                ForgeBatchScopeGroup(
                    id=str(orow["source_id"]),
                    label=_strip_extension(str(orow["filename"] or "")),
                    scopes=scopes,
                )
            )

    return ForgeBatchScopeSuggestionsResponse(
        book_chapters=book_groups,
        source_outlines=outline_groups,
    )


class ForgeBatchManager:
    """Process-level serial scheduler for SQLite-persisted Forge batches."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._confirmation_epoch = uuid.uuid4().hex
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._active_batch_ids: set[str] = set()
        self._cancelled_batches: set[str] = set()
        self._recovered_stores: set[int] = set()
        self._shutting_down: bool = False
        self._channel_semaphores: dict[str, asyncio.Semaphore] = {}

    def active_batch_ids(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._active_batch_ids)

    def _is_cancelled(self, batch_id: str) -> bool:
        with self._lock:
            return batch_id in self._cancelled_batches

    def _ensure_recovered(self, store: WorkspaceStore) -> None:
        store_key = id(store)
        with self._lock:
            if store_key in self._recovered_stores:
                return
            active_snapshot = frozenset(self._active_batch_ids)
            recover_interrupted_forge_batches(store, active_batch_ids=active_snapshot)
            self._recovered_stores.add(store_key)

    def _channel_semaphore(self, channel_key: str) -> asyncio.Semaphore:
        sem = self._channel_semaphores.get(channel_key)
        if sem is None:
            sem = asyncio.Semaphore(1)
            self._channel_semaphores[channel_key] = sem
        return sem

    async def aclose(self) -> None:
        with self._lock:
            self._shutting_down = True
            tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        with self._lock:
            self._tasks.clear()
            self._active_batch_ids.clear()
            self._cancelled_batches.clear()

    def _load_batch(
        self,
        conn: sqlite3.Connection,
        notebook_id: str,
        batch_id: str,
    ) -> ForgeBatchJobResponse:
        row = conn.execute(
            "SELECT * FROM forge_batch_jobs WHERE id = ? AND notebook_id = ?",
            (batch_id, notebook_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "batch_not_found", "未找到对应的批量生成任务。")
        items = conn.execute(
            "SELECT * FROM forge_batch_items WHERE batch_id = ? ORDER BY item_index ASC",
            (batch_id,),
        ).fetchall()
        return _row_to_batch_response(row, list(items))

    def list_batches(
        self,
        store: WorkspaceStore,
        notebook_id: str,
        *,
        limit: int = MAX_RECENT_BATCHES_PER_NOTEBOOK,
    ) -> list[ForgeBatchJobResponse]:
        self._ensure_recovered(store)
        with store.transaction(write=False) as conn:
            rows = conn.execute(
                """
                SELECT * FROM forge_batch_jobs
                WHERE notebook_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (notebook_id, max(1, min(limit, 50))),
            ).fetchall()
            if not rows:
                return []
            batch_ids = [str(r["id"]) for r in rows]
            ph = ",".join("?" for _ in batch_ids)
            item_rows = conn.execute(
                f"SELECT * FROM forge_batch_items WHERE batch_id IN ({ph}) ORDER BY item_index ASC",
                tuple(batch_ids),
            ).fetchall()
            grouped: dict[str, list[sqlite3.Row]] = {bid: [] for bid in batch_ids}
            for item in item_rows:
                grouped.setdefault(str(item["batch_id"]), []).append(item)
            return [_row_to_batch_response(r, grouped.get(str(r["id"]), [])) for r in rows]

    def get_batch(
        self,
        store: WorkspaceStore,
        notebook_id: str,
        batch_id: str,
        *,
        preview_retry: bool = False,
        item_id: str | None = None,
    ) -> ForgeBatchJobResponse:
        self._ensure_recovered(store)
        with store.transaction(write=False) as conn:
            batch = self._load_batch(conn, notebook_id, batch_id)
            if preview_retry:
                row = conn.execute(
                    "SELECT * FROM forge_batch_jobs WHERE id = ? AND notebook_id = ?", (batch_id, notebook_id),
                ).fetchone()
                _, _, batch.retry_preview = _retry_targets(conn, row, item_id, self._confirmation_epoch)
            return batch

    def create_batch(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        req: ForgeBatchCreateRequest,
    ) -> ForgeBatchJobResponse:
        allow_free = _batch_free_generation(req.shared_config)
        shared_clean = _whitelist_shared_config(req.kind, req.shared_config)
        requested_source_ids = _dedup_strings(req.source_ids)

        if req.split_mode == "per_source":
            if len(requested_source_ids) > MAX_BATCH_ITEMS:
                raise WorkspaceError(
                    422,
                    "batch_limit_exceeded",
                    f"单批最多支持 {MAX_BATCH_ITEMS} 项，当前选择了 {len(requested_source_ids)} 份资料，请分批提交。",
                )
            if not requested_source_ids:
                raise WorkspaceError(422, "invalid_input", "请至少选择 1 份已索引资料用于按资料批量生成。")
            scopes: list[str] = []
        else:
            scopes = _clean_scopes(req.scopes)

        with manager.lease() as store:
            with store.transaction(write=False) as conn:
                nb_row = conn.execute(
                    "SELECT id, title, archived FROM notebooks WHERE id = ?",
                    (notebook_id,),
                ).fetchone()
                if nb_row is None or int(nb_row["archived"]) != 0:
                    raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")
                course_title = str(nb_row["title"])

                use_defaults = (
                    req.split_mode == "per_scope" and "source_ids" not in req.model_fields_set
                    and not allow_free
                )
                rows = ready_forge_sources(
                    conn, notebook_id, None if use_defaults else requested_source_ids, error_status=422,
                )
                ready_source_map = {str(row["id"]): str(row["filename"]) for row in rows}
                valid_source_ids = list(ready_source_map) if use_defaults else requested_source_ids
                if not valid_source_ids and not allow_free:
                    raise WorkspaceError(
                        422, "invalid_input", "请至少勾选 1 份已索引资料，或在工具内开启自由生成模式。",
                    )

                runtime = resolve_forge_provider_runtime(
                    conn,
                    provider_kind=shared_clean.get("provider_kind"),
                    provider_id=shared_clean.get("provider_id"),
                    recipient_revision=shared_clean.get("recipient_revision") or "",
                    model=shared_clean.get("model"),
                    reasoning_effort=shared_clean.get("reasoning_effort"),
                    strict_slots=True,
                )
                critic = None
                if req.kind in ("exam_paper", "quiz") and shared_clean.get("quality_mode") == "deep":
                    critic = resolve_critic_provider_runtime(
                        conn,
                        primary_target=runtime,
                        critic_provider_kind=shared_clean.get("critic_provider_kind"),
                        critic_provider_id=shared_clean.get("critic_provider_id"),
                        critic_recipient_revision=shared_clean.get("critic_recipient_revision") or "",
                        critic_model=shared_clean.get("critic_model"),
                        critic_reasoning_effort=shared_clean.get("critic_reasoning_effort"),
                    )

            binding: dict[str, Any] = {
                "provider_kind": runtime.kind,
                "provider_id": getattr(runtime.cfg, "id", None) if runtime.kind == "hub" else None,
                "recipient_revision": getattr(runtime.cfg, "recipient_revision", None),
                "model": runtime.model_id,
                "reasoning_effort": runtime.reasoning_effort,
            }
            if critic is not None:
                binding.update(
                    {
                        "critic_provider_kind": critic.kind,
                        "critic_provider_id": getattr(critic.cfg, "id", None) if critic.kind == "hub" else None,
                        "critic_recipient_revision": getattr(critic.cfg, "recipient_revision", None),
                        "critic_model": critic.model_id,
                        "critic_reasoning_effort": critic.reasoning_effort,
                    }
                )
            shared_bound = {**shared_clean, **{k: v for k, v in binding.items() if v is not None}}
            model_label = runtime.display_label or runtime.model_id or "默认 AI 模型"
            if runtime.reasoning_effort:
                model_label = f"{model_label} ({runtime.reasoning_effort})"
            channel_key = f"{runtime.kind}:{binding.get('provider_id') or 'default'}"

            synthesized: list[tuple[str, dict[str, Any]]] = []
            if req.split_mode == "per_source":
                for sid in valid_source_ids:
                    label = _strip_extension(ready_source_map[sid])
                    item_title = _render_item_title(
                        kind=req.kind,
                        split_mode="per_source",
                        title_template=req.title_template,
                        course_title=course_title,
                        label=label,
                    )
                    payload_dict = _build_validated_item_payload(
                        kind=req.kind,
                        split_mode="per_source",
                        shared_config=shared_bound,
                        source_ids=[sid],
                        label=label,
                        item_title=item_title,
                        prompt_template=req.prompt_template,
                    )
                    synthesized.append((label, payload_dict))
            else:
                for scope in scopes:
                    label = scope
                    item_title = _render_item_title(
                        kind=req.kind,
                        split_mode="per_scope",
                        title_template=req.title_template,
                        course_title=course_title,
                        label=label,
                    )
                    payload_dict = _build_validated_item_payload(
                        kind=req.kind,
                        split_mode="per_scope",
                        shared_config=shared_bound,
                        source_ids=valid_source_ids,
                        label=label,
                        item_title=item_title,
                        prompt_template=req.prompt_template,
                    )
                    synthesized.append((label, payload_dict))

            now = utc_now()
            batch_id = f"fbatch_{uuid.uuid4().hex[:12]}"
            tool_label = _TOOL_SHORT_LABELS[req.kind]
            batch_title = (
                sanitize_batch_text(req.title, max_len=120)
                or f"{course_title} · 批量{tool_label}（{len(synthesized)} 项）"[:120]
            )
            stored_shared = {
                **shared_bound,
                "scope_validated": True,
                "model_label": sanitize_batch_text(model_label, max_len=120),
                "channel_key": channel_key,
            }

            with self._lock:
                self._active_batch_ids.add(batch_id)
                self._cancelled_batches.discard(batch_id)

            try:
                with store.transaction(write=True) as conn:
                    conn.execute(
                        """
                        INSERT INTO forge_batch_jobs (
                            id, notebook_id, kind, title, split_mode, shared_payload_json,
                            status, total_items, completed_items, failed_items, concurrency,
                            error_message, created_at, updated_at, finished_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, 0, 0, 1, '', ?, ?, NULL)
                        """,
                        (
                            batch_id,
                            notebook_id,
                            req.kind,
                            batch_title,
                            req.split_mode,
                            json.dumps(stored_shared, ensure_ascii=False),
                            len(synthesized),
                            now,
                            now,
                        ),
                    )
                    for idx, (label, item_payload) in enumerate(synthesized):
                        item_id = f"fbitem_{uuid.uuid4().hex[:12]}"
                        conn.execute(
                            """
                            INSERT INTO forge_batch_items (
                                id, batch_id, item_index, label, payload_json,
                                status, result_id, result_kind, result_title, result_count,
                                error_message, attempts, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, 'queued', NULL, NULL, NULL, NULL, '', 0, ?, ?)
                            """,
                            (
                                item_id,
                                batch_id,
                                idx,
                                label,
                                json.dumps(item_payload, ensure_ascii=False),
                                now,
                                now,
                            ),
                        )
                    response = self._load_batch(conn, notebook_id, batch_id)
                self._spawn_batch_runner(manager, notebook_id, batch_id, channel_key=channel_key)
            except BaseException:
                with self._lock:
                    if batch_id not in self._tasks:
                        self._active_batch_ids.discard(batch_id)
                raise

        return response

    def cancel_batch(
        self,
        store: WorkspaceStore,
        notebook_id: str,
        batch_id: str,
    ) -> ForgeBatchJobResponse:
        now = utc_now()
        task_to_cancel: asyncio.Task[Any] | None = None
        with store.transaction(write=True) as conn:
            row = conn.execute(
                "SELECT id, status FROM forge_batch_jobs WHERE id = ? AND notebook_id = ?",
                (batch_id, notebook_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError(404, "batch_not_found", "未找到对应的批量生成任务。")
            if str(row["status"]) in _TERMINAL_BATCH_STATUSES:
                return self._load_batch(conn, notebook_id, batch_id)

            with self._lock:
                task = self._tasks.get(batch_id)
                if task is not None and not task.done():
                    self._cancelled_batches.add(batch_id)
                    task_to_cancel = task

            conn.execute(
                """
                UPDATE forge_batch_items
                SET status = 'cancelled', updated_at = ?
                WHERE batch_id = ? AND status IN ('queued', 'running')
                """,
                (now, batch_id),
            )
            completed_cnt, failed_cnt, _, _ = _recount_batch_stats(conn, batch_id)
            cancel_msg = (
                f"已取消剩余任务（已保留 {completed_cnt} 项已完成成果）"
                if completed_cnt > 0
                else "已取消批量任务"
            )
            conn.execute(
                """
                UPDATE forge_batch_jobs
                SET status = 'cancelled',
                    completed_items = ?,
                    failed_items = ?,
                    error_message = ?,
                    updated_at = ?,
                    finished_at = ?
                WHERE id = ?
                """,
                (completed_cnt, failed_cnt, cancel_msg, now, now, batch_id),
            )
            response = self._load_batch(conn, notebook_id, batch_id)

        if task_to_cancel is not None and not task_to_cancel.done():
            task_to_cancel.cancel()
        return response

    def retry_batch(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        batch_id: str,
        *,
        item_id: str | None = None,
        confirmation: str | None = None,
    ) -> ForgeBatchJobResponse:
        now = utc_now()
        reserved_active = False
        with manager.lease() as store:
            self._ensure_recovered(store)
            try:
                with store.transaction(write=True) as conn:
                    nb_row = conn.execute(
                        "SELECT id, archived FROM notebooks WHERE id = ?",
                        (notebook_id,),
                    ).fetchone()
                    if nb_row is None or int(nb_row["archived"]) != 0:
                        raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")
                    row = conn.execute(
                        "SELECT * FROM forge_batch_jobs WHERE id = ? AND notebook_id = ?",
                        (batch_id, notebook_id),
                    ).fetchone()
                    if row is None:
                        raise WorkspaceError(404, "batch_not_found", "未找到对应的批量生成任务。")

                    with self._lock:
                        if batch_id in self._active_batch_ids:
                            raise WorkspaceError(
                                409,
                                "batch_in_progress",
                                "该批量任务正在运行中，请等待当前项完成或先取消。",
                            )
                        self._active_batch_ids.add(batch_id)
                        self._cancelled_batches.discard(batch_id)
                        reserved_active = True

                    # Reconcile any persisted items before retrying; if all items are already
                    # completed, finalize idempotently instead of getting stuck with 409.
                    if item_id is None:
                        b_kind = str(row["kind"])
                        b_total = int(row["total_items"] or 0)
                        pending_rows = conn.execute(
                            "SELECT * FROM forge_batch_items WHERE batch_id = ? AND status IN ('failed', 'queued', 'running') ORDER BY item_index ASC",
                            (batch_id,),
                        ).fetchall()
                        for prow in pending_rows:
                            reconciled = _reconcile_persisted_batch_item(conn, notebook_id, b_kind, batch_id, prow)
                            if reconciled is not None:
                                _apply_reconciled_item(conn, str(prow["id"]), reconciled, now=now)
                        c_cnt, f_cnt, q_cnt, x_cnt = _recount_batch_stats(conn, batch_id)
                        if f_cnt == 0 and q_cnt == 0 and x_cnt == 0 and c_cnt > 0 and (b_total == 0 or c_cnt >= b_total):
                            if str(row["status"]) != "completed":
                                _finalize_recovered_batch_status(conn, batch_id, total_items=b_total, now=now)
                            done_response = self._load_batch(conn, notebook_id, batch_id)
                            with self._lock:
                                self._active_batch_ids.discard(batch_id)
                            return done_response

                    channel_key, retry_targets, preview = _retry_targets(conn, row, item_id, self._confirmation_epoch)
                    if confirmation != (preview.confirmation if preview else None):
                        raise WorkspaceError(
                            409, "batch_retry_confirmation_required",
                            "请重新核对本次重试的资料范围并确认，任务尚未加入队列。",
                        )
                    conn.executemany(
                        """UPDATE forge_batch_items SET status = 'queued', error_message = '', updated_at = ?
                           WHERE batch_id = ? AND id = ? AND status IN ('failed', 'cancelled')""",
                        [(now, batch_id, target) for target in retry_targets],
                    )

                    completed_cnt, failed_cnt, _, _ = _recount_batch_stats(conn, batch_id)
                    conn.execute(
                        """
                        UPDATE forge_batch_jobs
                        SET status = 'queued',
                            completed_items = ?,
                            failed_items = ?,
                            error_message = '',
                            finished_at = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (completed_cnt, failed_cnt, now, batch_id),
                    )
                    response = self._load_batch(conn, notebook_id, batch_id)

                self._spawn_batch_runner(
                    manager,
                    notebook_id,
                    batch_id,
                    channel_key=channel_key,
                    retry_targets=retry_targets,
                )
            except BaseException:
                if reserved_active:
                    with self._lock:
                        if batch_id not in self._tasks:
                            self._active_batch_ids.discard(batch_id)
                raise

        return response

    def _spawn_batch_runner(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        batch_id: str,
        *,
        channel_key: str,
        retry_targets: RetryTargets | None = None,
    ) -> None:
        def _cleanup_done_task(done_task: asyncio.Task[Any]) -> None:
            with self._lock:
                if self._tasks.get(batch_id) is done_task:
                    self._tasks.pop(batch_id, None)
                    self._active_batch_ids.discard(batch_id)
                    self._cancelled_batches.discard(batch_id)

        with self._lock:
            self._active_batch_ids.add(batch_id)
            self._cancelled_batches.discard(batch_id)
            task = asyncio.create_task(
                self._run_batch(
                    manager,
                    notebook_id,
                    batch_id,
                    channel_key=channel_key,
                    retry_targets=retry_targets,
                )
            )
            self._tasks[batch_id] = task
        task.add_done_callback(_cleanup_done_task)

    async def _execute_single_item(
        self,
        store: WorkspaceStore,
        notebook_id: str,
        kind: ForgeBatchKind,
        label: str,
        payload_dict: dict[str, Any],
        batch_id: str,
        item_id: str,
        saved_count: int,
        *,
        confirmed_sources: ConfirmedSources | None = None,
    ) -> tuple[str | None, str, str, int]:
        if kind in {"quiz", "report", "flashcards", "exam_paper"} and (
            payload_dict.get("grounding_strategy") == "llm_outline"
            or payload_dict.get("outline_selector") is not None
            or payload_dict.get("outline_confirmation") is not None
        ):
            raise WorkspaceError(422, "invalid_input", "持久化批次不接受选材授权，请重新创建批次。")
        rec_pairs: list[tuple[str, str]] = []
        primary_rev = payload_dict.get("recipient_revision")
        primary_mod = str(payload_dict.get("model") or "").strip()
        if isinstance(primary_rev, str) and primary_rev and primary_mod:
            rec_pairs.append((primary_rev, primary_mod))
        critic_rev = payload_dict.get("critic_recipient_revision")
        critic_mod = str(payload_dict.get("critic_model") or "").strip()
        if isinstance(critic_rev, str) and critic_rev and critic_mod:
            rec_pairs.append((critic_rev, critic_mod))
        recipients: ForgeRecipients = tuple(rec_pairs)

        with bind_forge_recipients(store, recipients):
            if kind == "flashcards":
                return await _generate_item_cards(store, notebook_id, batch_id, item_id, label, payload_dict, saved_count, confirmed_sources=confirmed_sources)
            with store.transaction(write=False) as conn:
                item_row = conn.execute(
                    "SELECT * FROM forge_batch_items WHERE id = ? AND batch_id = ?",
                    (item_id, batch_id),
                ).fetchone()
                if item_row is not None:
                    reconciled = _reconcile_persisted_batch_item(conn, notebook_id, kind, batch_id, item_row)
                    if reconciled is not None:
                        return reconciled
            model_cls = _ITEM_REQUEST_MODELS[kind]
            parsed_req = model_cls.model_validate(payload_dict)

            if kind == "quiz":
                session = await create_quiz_session(
                    store, notebook_id, parsed_req, confirmed_sources=confirmed_sources, batch_provenance=(batch_id, item_id)
                )
                return session.id, "quiz", session.title, int(session.total_count)
            if kind == "report":
                asset = await create_report(
                    store, notebook_id, parsed_req, confirmed_sources=confirmed_sources, batch_provenance=(batch_id, item_id)
                )
                return asset.id, "report", asset.title, 1
            if kind == "exam_paper":
                if getattr(parsed_req, "paper_count", 1) != 1:
                    parsed_req = parsed_req.model_copy(update={"paper_count": 1})
                asset = await create_exam_paper(
                    store, notebook_id, parsed_req, confirmed_sources=confirmed_sources, batch_provenance=(batch_id, item_id)
                )
                return asset.id, "exam_paper", asset.title, 1
            raise WorkspaceError(422, "invalid_input", f"不支持的批量类型：{kind}")

    async def _run_batch(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        batch_id: str,
        *,
        channel_key: str,
        retry_targets: RetryTargets | None = None,
    ) -> None:
        sem = self._channel_semaphore(channel_key)
        consecutive_failures = 0
        current_item_id: str | None = None
        paused_reason: str | None = None

        try:
            with manager.lease() as store:
                with store.transaction(write=True) as conn:
                    batch_row = conn.execute(
                        "SELECT id, kind, status FROM forge_batch_jobs WHERE id = ? AND notebook_id = ?",
                        (batch_id, notebook_id),
                    ).fetchone()
                    if batch_row is None or str(batch_row["status"]) == "cancelled":
                        return
                    kind: ForgeBatchKind = batch_row["kind"]
                    conn.execute(
                        "UPDATE forge_batch_jobs SET status = 'running', updated_at = ? WHERE id = ?",
                        (utc_now(), batch_id),
                    )
                    queued_rows = conn.execute(
                        """
                        SELECT id, label, payload_json, attempts, result_count
                        FROM forge_batch_items
                        WHERE batch_id = ? AND status = 'queued'
                        ORDER BY item_index ASC
                        """,
                        (batch_id,),
                    ).fetchall()

            target_items = [
                (str(r["id"]), str(r["label"]), _safe_json_loads(r["payload_json"]),
                 int(r["attempts"]), int(r["result_count"] or 0))
                for r in queued_rows
                if retry_targets is None or str(r["id"]) in retry_targets
            ]

            for item_id, label, payload_dict, attempts, saved_count in target_items:
                if self._is_cancelled(batch_id):
                    break

                async with sem:
                    if self._is_cancelled(batch_id):
                        break

                    current_item_id = item_id
                    start_now = utc_now()
                    with manager.lease() as store:
                        with store.transaction(write=True) as conn:
                            status_row = conn.execute(
                                "SELECT status FROM forge_batch_jobs WHERE id = ?",
                                (batch_id,),
                            ).fetchone()
                            if status_row is None or str(status_row["status"]) == "cancelled":
                                break
                            if kind == "flashcards" and not attempts and _CARD_PROGRESS not in payload_dict:
                                # Mark a known empty start atomically with the first attempt.
                                payload_dict[_CARD_PROGRESS] = _card_progress(
                                    batch_id, item_id, payload_dict, [], frozenset(), False,
                                )
                                conn.execute(
                                    "UPDATE forge_batch_items SET payload_json = ? WHERE id = ?",
                                    (json.dumps(payload_dict, ensure_ascii=False), item_id),
                                )
                            conn.execute(
                                """
                                UPDATE forge_batch_items
                                SET status = 'running',
                                    attempts = attempts + 1,
                                    error_message = '',
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (start_now, item_id),
                            )
                            conn.execute(
                                "UPDATE forge_batch_jobs SET status = 'running', updated_at = ? WHERE id = ?",
                                (start_now, batch_id),
                            )

                    prior_attempts = attempts
                    item_http_attempts = 0
                    try:
                        with manager.lease() as store, bind_http_attempt_budget(max_attempts=0) as item_http_tracker:
                            try:
                                result_id, result_kind, result_title, result_count = await self._execute_single_item(
                                    store,
                                    notebook_id,
                                    kind,
                                    label,
                                    payload_dict,
                                    batch_id,
                                    item_id,
                                    saved_count,
                                    confirmed_sources=retry_targets[item_id] if retry_targets is not None else None,
                                )
                            finally:
                                item_http_attempts = item_http_tracker.http_attempts
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        is_fatal = is_fatal_auth_error(exc) or is_fatal_access_or_model_error(exc)
                        raw_err = exc.message if isinstance(exc, WorkspaceError) else "该子项生成失败，请稍后重试。"
                        err_msg = sanitize_batch_text(raw_err, max_len=240) or "该子项生成失败，请稍后重试。"
                        if not isinstance(exc, WorkspaceError):
                            _LOGGER.exception("Unexpected error in Forge batch item %s", item_id)
                        reconciled_attempts = prior_attempts + max(1, item_http_attempts)
                        _LOGGER.info(
                            "Forge batch item failed: item_id=%s http_attempts=%d reported_attempts=%d",
                            item_id,
                            item_http_attempts,
                            reconciled_attempts,
                        )

                        fail_now = utc_now()
                        with manager.lease() as store:
                            with store.transaction(write=True) as conn:
                                conn.execute(
                                    """
                                    UPDATE forge_batch_items
                                    SET status = 'failed',
                                        attempts = ?,
                                        error_message = ?,
                                        updated_at = ?
                                    WHERE id = ?
                                    """,
                                    (reconciled_attempts, err_msg, fail_now, item_id),
                                )
                                completed_cnt, failed_cnt, _, _ = _recount_batch_stats(conn, batch_id)
                                conn.execute(
                                    """
                                    UPDATE forge_batch_jobs
                                    SET completed_items = ?,
                                        failed_items = ?,
                                        updated_at = ?
                                    WHERE id = ?
                                    """,
                                    (completed_cnt, failed_cnt, fail_now, batch_id),
                                )
                        current_item_id = None

                        if is_fatal:
                            paused_reason = f"遇到模型或授权错误，已立即暂停队列：{err_msg}"
                            break

                        consecutive_failures += 1
                        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                            paused_reason = (
                                f"连续 {consecutive_failures} 项生成失败，已触发保护熔断并暂停剩余队列，可检查配置后点击继续/重试。"
                            )
                            break
                        continue

                    # Success path: reset consecutive failures and persist result
                    consecutive_failures = 0
                    reconciled_attempts = prior_attempts + max(1, item_http_attempts)
                    done_now = utc_now()
                    with manager.lease() as store:
                        with store.transaction(write=True) as conn:
                            conn.execute(
                                """
                                UPDATE forge_batch_items
                                SET status = 'completed',
                                    attempts = ?,
                                    result_id = ?,
                                    result_kind = ?,
                                    result_title = ?,
                                    result_count = ?,
                                    error_message = '',
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    reconciled_attempts,
                                    result_id,
                                    result_kind,
                                    sanitize_batch_text(result_title, max_len=160),
                                    int(result_count),
                                    done_now,
                                    item_id,
                                ),
                            )
                            completed_cnt, failed_cnt, _, _ = _recount_batch_stats(conn, batch_id)
                            conn.execute(
                                """
                                UPDATE forge_batch_jobs
                                SET completed_items = ?,
                                    failed_items = ?,
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (completed_cnt, failed_cnt, done_now, batch_id),
                            )
                    current_item_id = None
                    try:
                        from ..obsidian.sync_service import schedule_obsidian_auto_sync_if_enabled

                        schedule_obsidian_auto_sync_if_enabled(manager, notebook_id)
                    except Exception:
                        _LOGGER.debug("Obsidian auto-sync hook skipped after batch item", exc_info=True)

            # Finalize batch state if not cancelled
            final_now = utc_now()
            with manager.lease() as store:
                with store.transaction(write=True) as conn:
                    status_row = conn.execute(
                        "SELECT status, total_items FROM forge_batch_jobs WHERE id = ?",
                        (batch_id,),
                    ).fetchone()
                    if status_row is None:
                        return
                    if self._is_cancelled(batch_id) or str(status_row["status"]) == "cancelled":
                        conn.execute(
                            """
                            UPDATE forge_batch_items
                            SET status = 'cancelled', updated_at = ?
                            WHERE batch_id = ? AND status IN ('queued', 'running')
                            """,
                            (final_now, batch_id),
                        )
                        completed_cnt, failed_cnt, _, _ = _recount_batch_stats(conn, batch_id)
                        cancel_msg = (
                            f"已取消剩余任务（已保留 {completed_cnt} 项已完成成果）"
                            if completed_cnt > 0
                            else "已取消批量任务"
                        )
                        conn.execute(
                            """
                            UPDATE forge_batch_jobs
                            SET status = 'cancelled',
                                completed_items = ?,
                                failed_items = ?,
                                error_message = ?,
                                updated_at = ?,
                                finished_at = ?
                            WHERE id = ?
                            """,
                            (completed_cnt, failed_cnt, cancel_msg, final_now, final_now, batch_id),
                        )
                        return

                    completed_cnt, failed_cnt, queued_cnt, cancelled_cnt = _recount_batch_stats(conn, batch_id)
                    total_items = int(status_row["total_items"] or 0)
                    if paused_reason is not None:
                        conn.execute(
                            """
                            UPDATE forge_batch_jobs
                            SET status = 'paused_error',
                                completed_items = ?,
                                failed_items = ?,
                                error_message = ?,
                                updated_at = ?,
                                finished_at = NULL
                            WHERE id = ?
                            """,
                            (completed_cnt, failed_cnt, sanitize_batch_text(paused_reason, max_len=280), final_now, batch_id),
                        )
                    elif queued_cnt > 0:
                        # Single-item retry finished while other queued items remain paused.
                        conn.execute(
                            """
                            UPDATE forge_batch_jobs
                            SET status = 'paused_error',
                                completed_items = ?,
                                failed_items = ?,
                                error_message = ?,
                                updated_at = ?,
                                finished_at = NULL
                            WHERE id = ?
                            """,
                            (
                                completed_cnt,
                                failed_cnt,
                                f"已完成 {completed_cnt}/{total_items} 项，仍有 {queued_cnt} 项待继续。",
                                final_now,
                                batch_id,
                            ),
                        )
                    elif failed_cnt > 0:
                        conn.execute(
                            """
                            UPDATE forge_batch_jobs
                            SET status = 'partial_failed',
                                completed_items = ?,
                                failed_items = ?,
                                error_message = ?,
                                updated_at = ?,
                                finished_at = ?
                            WHERE id = ?
                            """,
                            (
                                completed_cnt,
                                failed_cnt,
                                f"已完成 {completed_cnt}/{total_items} 项，{failed_cnt} 项失败，可单条或一键重试。",
                                final_now,
                                final_now,
                                batch_id,
                            ),
                        )
                    elif cancelled_cnt > 0:
                        conn.execute(
                            """
                            UPDATE forge_batch_jobs
                            SET status = 'cancelled',
                                completed_items = ?,
                                failed_items = ?,
                                error_message = ?,
                                updated_at = ?,
                                finished_at = ?
                            WHERE id = ?
                            """,
                            (
                                completed_cnt,
                                failed_cnt,
                                f"已取消剩余任务（已保留 {completed_cnt} 项已完成成果）",
                                final_now,
                                final_now,
                                batch_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE forge_batch_jobs
                            SET status = 'completed',
                                completed_items = ?,
                                failed_items = 0,
                                error_message = '',
                                updated_at = ?,
                                finished_at = ?
                            WHERE id = ?
                            """,
                            (completed_cnt, final_now, final_now, batch_id),
                        )
        except asyncio.CancelledError:
            cancel_now = utc_now()
            is_user_cancel = self._is_cancelled(batch_id)
            try:
                with manager.lease() as store:
                    with store.transaction(write=True) as conn:
                        if is_user_cancel:
                            if current_item_id is not None:
                                conn.execute(
                                    """
                                    UPDATE forge_batch_items
                                    SET status = 'cancelled', updated_at = ?
                                    WHERE id = ? AND status = 'running'
                                    """,
                                    (cancel_now, current_item_id),
                                )
                            conn.execute(
                                """
                                UPDATE forge_batch_items
                                SET status = 'cancelled', updated_at = ?
                                WHERE batch_id = ? AND status IN ('queued', 'running')
                                """,
                                (cancel_now, batch_id),
                            )
                            completed_cnt, failed_cnt, _, _ = _recount_batch_stats(conn, batch_id)
                            cancel_msg = (
                                f"已取消剩余任务（已保留 {completed_cnt} 项已完成成果）"
                                if completed_cnt > 0
                                else "已取消批量任务"
                            )
                            conn.execute(
                                """
                                UPDATE forge_batch_jobs
                                SET status = 'cancelled',
                                    completed_items = ?,
                                    failed_items = ?,
                                    error_message = ?,
                                    updated_at = ?,
                                    finished_at = ?
                                WHERE id = ?
                                """,
                                (completed_cnt, failed_cnt, cancel_msg, cancel_now, cancel_now, batch_id),
                            )
                        else:
                            # Graceful shutdown / non-user task cancellation: reconcile already-committed
                            # items first, then either finalize as completed or mark paused_error for resume.
                            job_row = conn.execute(
                                "SELECT kind, total_items FROM forge_batch_jobs WHERE id = ?",
                                (batch_id,),
                            ).fetchone()
                            job_kind = str(job_row["kind"]) if job_row else ""
                            total_items = int(job_row["total_items"] or 0) if job_row else 0
                            running_rows = conn.execute(
                                "SELECT * FROM forge_batch_items WHERE batch_id = ? AND status = 'running'",
                                (batch_id,),
                            ).fetchall()
                            for rrow in running_rows:
                                reconciled = _reconcile_persisted_batch_item(conn, notebook_id, job_kind, batch_id, rrow)
                                if reconciled is not None:
                                    _apply_reconciled_item(conn, str(rrow["id"]), reconciled, now=cancel_now)
                                else:
                                    conn.execute(
                                        """
                                        UPDATE forge_batch_items
                                        SET status = 'failed',
                                            error_message = ?,
                                            updated_at = ?
                                        WHERE id = ? AND status = 'running'
                                        """,
                                        (RESTART_INTERRUPTED_MESSAGE, cancel_now, str(rrow["id"])),
                                    )
                            _finalize_recovered_batch_status(
                                conn,
                                batch_id,
                                total_items=total_items,
                                now=cancel_now,
                                interrupted_message=RESTART_INTERRUPTED_MESSAGE,
                            )
            except Exception:
                _LOGGER.debug("Failed to update cancelled batch state on shutdown", exc_info=True)
            raise
        except Exception:
            _LOGGER.exception("Unexpected Forge batch runner failure for %s", batch_id)
            err_now = utc_now()
            try:
                with manager.lease() as store:
                    with store.transaction(write=True) as conn:
                        if current_item_id is not None:
                            conn.execute(
                                """
                                UPDATE forge_batch_items
                                SET status = 'failed',
                                    error_message = '批量调度异常，请点击重试。',
                                    updated_at = ?
                                WHERE id = ? AND status = 'running'
                                """,
                                (err_now, current_item_id),
                            )
                        completed_cnt, failed_cnt, _, _ = _recount_batch_stats(conn, batch_id)
                        conn.execute(
                            """
                            UPDATE forge_batch_jobs
                            SET status = 'paused_error',
                                completed_items = ?,
                                failed_items = ?,
                                error_message = '批量调度遇到异常，已暂停队列，可点击继续/重试。',
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (completed_cnt, failed_cnt, err_now, batch_id),
                        )
            except Exception:
                _LOGGER.debug("Failed to persist fallback batch error state", exc_info=True)
        finally:
            current_task = asyncio.current_task()
            with self._lock:
                if current_task is None or self._tasks.get(batch_id) is current_task:
                    self._tasks.pop(batch_id, None)
                    self._active_batch_ids.discard(batch_id)
                    self._cancelled_batches.discard(batch_id)


def get_forge_batch_manager(request: Request) -> ForgeBatchManager:
    """Return the per-app ForgeBatchManager instance, creating it lazily if needed."""
    mgr = getattr(request.app.state, "forge_batches", None)
    if mgr is None:
        mgr = ForgeBatchManager()
        request.app.state.forge_batches = mgr
    return mgr
