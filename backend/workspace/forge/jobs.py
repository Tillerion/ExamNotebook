"""Async background job queue and unified generated-content feed for Forge."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from pydantic import ValidationError

from ..common import WorkspaceError, sanitize_error_text, utc_now
from ..db import WorkspaceManager
from .audio_service import AudioOverviewCreateRequest, create_audio_overview
from .book_service import (
    BOOK_DEPTH_META,
    BookChapterCompileRequest,
    BookCompileAllRequest,
    BookOutlineCreateRequest,
    compile_all_remaining_chapters,
    compile_book_chapter,
    complete_pending_chapter_widgets,
    create_book_outline,
    manuscript_conflict,
    recover_interrupted_study_books,
    resolve_book_runtime_target,
)
from .content_service import (
    REPORT_PRESET_SPECS,
    create_mindmap,
    create_report,
    find_report_by_client_request_id,
    normalize_client_request_id,
    refine_mindmap,
)
from .exam_service import create_exam_paper, create_exam_papers_batch, refine_exam_paper
from .flashcard_service import compute_due_flashcards_snapshot, flashcard_deck_title, generate_flashcards_batch
from .html_service import (
    PAGE_TYPE_LABELS as HTML_PAGE_TYPE_LABELS,
    create_interactive_html_artifact,
    refine_interactive_html_artifact,
)
from .llm_bridge import (
    ForgeRecipients, bind_forge_recipients, bind_forge_stream_progress, forge_recipient,
    resolve_critic_provider_runtime, resolve_forge_provider_runtime,
)
from .ppt_service import (
    PPT_THEME_META,
    PresentationCreateRequest,
    PresentationRefineRequest,
    complete_pending_presentation_visuals,
    create_presentation,
    refine_presentation,
)
from .models import (
    GroundedCreateRequest,
    ExamPaperCreateRequest,
    ExamPaperRefineRequest,
    FlashcardGenerateRequest,
    ForgeFeedItem,
    ForgeJobCreateRequest,
    ForgeJobKind,
    ForgeJobResponse,
    ForgeJobState,
    InteractiveHtmlCreateRequest,
    InteractiveHtmlRefineRequest,
    MindMapCreateRequest,
    MindMapRefineRequest,
    QuizCreateRequest,
    ReportCreateRequest,
)
from .quiz_service import create_quiz_session

_LOGGER = logging.getLogger(__name__)

_QUIZ_MODE_LABELS = {
    "instant": "即时刷题",
    "mock": "模拟小测",
    "mistake_retry": "错题重刷",
}

_JOB_KIND_LABELS: dict[ForgeJobKind, str] = {
    "exam_paper": "模拟试卷",
    "quiz": "交互测验",
    "flashcards": "FSRS 闪卡",
    "report": "精选报告",
    "mindmap": "交互导图",
    "interactive_html": "交互网页",
    "presentation": "教学 PPT",
    "audio_overview": "音频概览",
    "study_book_outline": "精讲教材目录",
    "study_book_compile_chapter": "编排教材章节",
    "study_book_compile_all": "编排精讲教材",
    "exam_refine": "微调试卷",
    "mindmap_refine": "微调导图",
    "interactive_html_refine": "迭代交互网页",
    "presentation_refine": "修订教学 PPT",
}

_BOUND_GENERATION_KINDS = (
    "presentation", "flashcards", "report", "mindmap", "quiz", "exam_paper", "interactive_html",
    "study_book_outline", "audio_overview",
)

_REFINE_KINDS = {
    "exam_refine": "exam_paper",
    "mindmap_refine": "mindmap",
    "interactive_html_refine": "interactive_html",
    "presentation_refine": "presentation",
}
_ACTIVE_STATES = ("queued", "collecting", "generating", "saving")
_TARGET_DELETED_ERROR_CODES: frozenset[str] = frozenset({
    "forge_target_deleted",
    "forge_asset_not_found",
    "forge_slide_not_found",
    "forge_chapter_not_found",
    "forge_block_not_found",
    "forge_widget_not_found",
    "html_artifact_not_found",
    "notebook_not_found",
})


def _safe_json_loads(raw: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _format_quiz_score_pct(raw_score: Any) -> int:
    """Normalize quiz score whether stored as 0..1 ratio or 0..100 percentage."""
    val = float(raw_score)
    pct = round(val * 100) if 0.0 <= val <= 1.0 else round(val)
    return max(0, min(100, pct))


def list_forge_feed(conn: sqlite3.Connection, notebook_id: str, *, limit: int | None = 60) -> list[ForgeFeedItem]:
    """Return a unified chronological feed of generated Forge assets and quiz sessions."""
    items: list[ForgeFeedItem] = []

    asset_rows = conn.execute(
        """
        SELECT id, kind, title, config_json, meta_json, revision, created_at, updated_at
        FROM forge_assets
        WHERE notebook_id = ? AND kind IN ('exam_paper', 'report', 'mindmap')
        ORDER BY updated_at DESC, id DESC
        LIMIT ?
        """,
        (notebook_id, -1 if limit is None else limit),
    ).fetchall()

    for row in asset_rows:
        kind = str(row["kind"])
        cfg = _safe_json_loads(row["config_json"])
        meta = _safe_json_loads(row["meta_json"])
        model = str(meta.get("model") or cfg.get("model") or "")
        rev = int(row["revision"] or 1)
        if kind == "exam_paper":
            style_label = "全真标准卷" if cfg.get("exam_style") == "standard" else "模拟训练卷"
            subtitle = f"{style_label} · v{rev}"
            badge = style_label
        elif kind == "report":
            preset = str(cfg.get("preset") or "core_keypoints")
            preset_spec = REPORT_PRESET_SPECS.get(preset)  # type: ignore[arg-type]
            preset_label = preset_spec[0] if preset_spec else "精选报告"
            subtitle = f"{preset_label} · v{rev}"
            badge = preset_label
        else:
            nodes = int(meta.get("node_count") or 0)
            subtitle = f"{nodes} 个节点 · v{rev}" if nodes > 0 else f"交互导图 · v{rev}"
            badge = "导图"

        items.append(
            ForgeFeedItem(
                id=str(row["id"]),
                kind=kind,  # type: ignore[arg-type]
                title=str(row["title"]),
                subtitle=subtitle,
                badge=badge,
                model=model,
                revision=rev,
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )

    quiz_rows = conn.execute(
        """
        SELECT id, title, mode, config_json, total_count, correct_count, score, status,
               answers_json, created_at, updated_at
        FROM forge_quiz_sessions
        WHERE notebook_id = ?
        ORDER BY updated_at DESC, id DESC
        LIMIT ?
        """,
        (notebook_id, -1 if limit is None else limit),
    ).fetchall()

    for row in quiz_rows:
        mode_label = _QUIZ_MODE_LABELS.get(str(row["mode"]), "测验")
        cfg = _safe_json_loads(row["config_json"])
        model = str(cfg.get("model") or "")
        total = int(row["total_count"] or 0)
        if row["status"] == "completed":
            subtitle = "已完成"
            if total > 0:
                correct = max(0, min(total, int(row["correct_count"] or 0)))
                subtitle += f" · 正确率 {round(100 * correct / total)}%（{correct}/{total}）"
            elif row["score"] is not None:
                subtitle += f" · 正确率 {_format_quiz_score_pct(row['score'])}%"
        else:
            answers = _safe_json_loads(row["answers_json"])
            saved = [answers.get(str(index)) for index in range(total)]
            answered = sum(isinstance(answer, dict) for answer in saved)
            graded = [answer["is_correct"] for answer in saved
                      if isinstance(answer, dict) and isinstance(answer.get("is_correct"), bool)]
            if row["mode"] == "mock":
                state = "待交卷"
            elif graded:
                correct = sum(graded)
                state = f"当前正确率 {round(100 * correct / len(graded))}%（{correct}/{len(graded)}）"
            else:
                state = "进行中"
            subtitle = f"已答 {answered}/{total} 题 · {state}"
            # Mock drafts live in the current tab. A server count of zero
            # cannot tell whether the student has already selected answers.
            if row["mode"] == "mock" and not answered:
                subtitle = f"共 {total} 题 · 待交卷"
            elif row["mode"] != "mock" and isinstance(cfg.get("pending_short"), dict) and cfg["pending_short"]:
                subtitle = f"已判 {answered}/{total} 题 · {len(cfg['pending_short'])} 题待自评"
        items.append(
            ForgeFeedItem(
                id=str(row["id"]),
                kind="quiz",
                quiz_mode=row["mode"],
                title=str(row["title"]),
                subtitle=subtitle,
                badge=mode_label,
                model=model,
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )

    # Include FSRS flashcard deck summary in the generated-content feed when cards exist
    all_cards, due_queue_rows, _, _, _ = compute_due_flashcards_snapshot(conn, notebook_id)
    if all_cards:
        latest_card_ts = max(str(r["updated_at"] or r["created_at"] or "") for r in all_cards)
        items.append(
            ForgeFeedItem(
                id="flashcard-deck",
                kind="flashcards",
                title=flashcard_deck_title(conn, notebook_id),
                subtitle=f"待复习 {len(due_queue_rows)} 张 · 共 {len(all_cards)} 张",
                badge="闪卡盒",
                model="",
                updated_at=latest_card_ts,
            )
        )

    # Include V2-6a Interactive HTML artifacts
    try:
        html_rows = conn.execute(
            """
            SELECT id, title, page_type, current_revision, config_json, meta_json, verification_json, created_at, updated_at
            FROM forge_html_artifacts
            WHERE notebook_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (notebook_id, -1 if limit is None else limit),
        ).fetchall()
    except sqlite3.OperationalError:
        html_rows = []
    for row in html_rows:
        cfg = _safe_json_loads(row["config_json"])
        meta = _safe_json_loads(row["meta_json"])
        verif = _safe_json_loads(row["verification_json"])
        model = str(meta.get("model") or cfg.get("model") or "")
        rev = int(row["current_revision"] or 1)
        ptype = str(row["page_type"] or "auto")
        type_label = HTML_PAGE_TYPE_LABELS.get(ptype, "交互网页")  # type: ignore[arg-type]
        v_tag = " · 已体检" if verif.get("status") == "passed" else ""
        items.append(
            ForgeFeedItem(
                id=str(row["id"]),
                kind="interactive_html",
                title=str(row["title"]),
                subtitle=f"{type_label} · v{rev}{v_tag}",
                badge="交互网页",
                model=model,
                revision=rev,
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )

    # Include V2-6d Teaching Presentations
    try:
        ppt_rows = conn.execute(
            """
            SELECT id, title, theme, slide_count, revision, config_json, meta_json, created_at, updated_at
            FROM forge_presentations
            WHERE notebook_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (notebook_id, -1 if limit is None else limit),
        ).fetchall()
    except sqlite3.OperationalError:
        ppt_rows = []
    for row in ppt_rows:
        cfg = _safe_json_loads(row["config_json"])
        meta = _safe_json_loads(row["meta_json"])
        model = str(meta.get("model") or cfg.get("model") or "")
        rev = int(row["revision"] or 1)
        scnt = int(row["slide_count"] or 0)
        theme_label = (PPT_THEME_META.get(str(row["theme"] or "academic_blue")) or {}).get("label", "演示")  # type: ignore[arg-type]
        is_outline = str(cfg.get("output_mode") or "") == "outline_only"
        items.append(
            ForgeFeedItem(
                id=str(row["id"]),
                kind="presentation",
                title=str(row["title"]),
                subtitle=f"{scnt} 页 · 深度大纲 · v{rev}" if is_outline else f"{scnt} 页 · {theme_label} · v{rev}",
                badge="PPT 大纲" if is_outline else "教学 PPT",
                model=model,
                revision=rev,
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )

    # Include V2-6d Audio Overviews / Podcasts
    try:
        audio_rows = conn.execute(
            """
            SELECT id, title, format_mode, duration_seconds, meta_json, created_at, updated_at
            FROM forge_audio_overviews
            WHERE notebook_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (notebook_id, -1 if limit is None else limit),
        ).fetchall()
    except sqlite3.OperationalError:
        audio_rows = []
    for row in audio_rows:
        meta = _safe_json_loads(row["meta_json"])
        fmt = "双人播客" if row["format_mode"] == "duo_podcast" else "单人串讲"
        dur = float(row["duration_seconds"] or 0.0)
        mins, secs = divmod(max(0, int(round(dur))), 60)
        dur_str = f"{mins}:{secs:02d}"
        items.append(
            ForgeFeedItem(
                id=str(row["id"]),
                kind="audio_overview",
                title=str(row["title"]),
                subtitle=f"{fmt} · {dur_str}",
                badge="音频概览",
                model=str(meta.get("tts_model") or meta.get("script_model") or ""),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )

    # Include V2-6b Interactive Study Books
    try:
        book_rows = conn.execute(
            """
            SELECT id, title, depth_preset, status, revision, meta_json, created_at, updated_at
            FROM forge_books
            WHERE notebook_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (notebook_id, -1 if limit is None else limit),
        ).fetchall()
    except sqlite3.OperationalError:
        book_rows = []
    for row in book_rows:
        bid = str(row["id"])
        meta = _safe_json_loads(row["meta_json"])
        ch_rows = conn.execute(
            "SELECT status FROM forge_book_chapters WHERE book_id = ?", (bid,)
        ).fetchall()
        active_ch = [str(c["status"]) for c in ch_rows if str(c["status"]) != "skipped"]
        ready_cnt = sum(1 for s in active_ch if s == "ready")
        total_cnt = len(active_ch)
        depth_label = (BOOK_DEPTH_META.get(str(row["depth_preset"] or "standard")) or {}).get("label", "精讲")  # type: ignore[arg-type]
        st = str(row["status"] or "outline_draft")
        sub = (
            f"大纲待确认 · {total_cnt} 章 · {depth_label}"
            if st == "outline_draft"
            else f"已编 {ready_cnt}/{total_cnt} 章 · {depth_label}"
        )
        items.append(
            ForgeFeedItem(
                id=bid,
                kind="study_book",
                title=str(row["title"]),
                subtitle=sub,
                badge="教材大纲" if st == "outline_draft" else "精讲教材",
                model=str(meta.get("model") or ""),
                revision=int(row["revision"] or 1),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
        )

    items.sort(key=lambda item: (item.updated_at, item.id), reverse=True)
    return items[:limit]


@dataclass
class _JobRecord:
    id: str
    notebook_id: str
    kind: ForgeJobKind
    title: str
    state: ForgeJobState
    stage_label: str
    progress_pct: int
    model_label: str
    result_id: str | None
    result_kind: str | None
    result_title: str | None
    result_count: int | None
    error_message: str | None
    created_at: str
    updated_at: str
    finished_at: str | None = None
    target_asset_id: str | None = None
    evidence_coverage: dict[str, Any] | None = None
    retry_request: ForgeJobCreateRequest | None = None
    manuscript_versions: dict[str, dict[str, int]] | None = None
    recipients: ForgeRecipients = ()
    saved_fronts: frozenset[str] = frozenset()
    saved_papers: tuple[str, ...] = ()
    saved_presentation_id: str | None = None
    saved_book_chapters: tuple[str, ...] = ()
    client_request_id: str | None = None

    def progress_note(self) -> str:
        if self.saved_fronts:
            return f"已保存 {len(self.saved_fronts)} 张"
        if self.saved_papers:
            return f"已保存 {len(self.saved_papers)} 套"
        if self.saved_presentation_id:
            return "已保存演示文稿主稿"
        if self.saved_book_chapters:
            return f"已保存 {len(self.saved_book_chapters)} 章正文"
        return ""

    def to_response(self) -> ForgeJobResponse:
        return ForgeJobResponse(
            id=self.id,
            notebook_id=self.notebook_id,
            kind=self.kind,
            title=self.title,
            state=self.state,
            stage_label=self.stage_label,
            progress_pct=self.progress_pct,
            model_label=self.model_label,
            target_asset_id=self.target_asset_id,
            result_id=self.result_id,
            result_kind=self.result_kind,
            result_title=self.result_title,
            result_count=self.result_count,
            error_message=self.error_message,
            evidence_coverage=self.evidence_coverage,
            created_at=self.created_at,
            updated_at=self.updated_at,
            finished_at=self.finished_at,
        )


def _parse_job_payload(kind: ForgeJobKind, payload: dict[str, Any]) -> Any:
    model_cls: dict[ForgeJobKind, type] = {
        "exam_paper": ExamPaperCreateRequest,
        "quiz": QuizCreateRequest,
        "flashcards": FlashcardGenerateRequest,
        "report": ReportCreateRequest,
        "mindmap": MindMapCreateRequest,
        "interactive_html": InteractiveHtmlCreateRequest,
        "presentation": PresentationCreateRequest,
        "audio_overview": AudioOverviewCreateRequest,
        "study_book_outline": BookOutlineCreateRequest,
        "study_book_compile_chapter": BookChapterCompileRequest,
        "study_book_compile_all": BookCompileAllRequest,
        "exam_refine": ExamPaperRefineRequest,
        "mindmap_refine": MindMapRefineRequest,
        "interactive_html_refine": InteractiveHtmlRefineRequest,
        "presentation_refine": PresentationRefineRequest,
    }
    try:
        return model_cls[kind].model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        msg = first.get("msg") or "生成参数无效。"
        if first.get("loc") == ("allow_free_generation",):
            msg = "allow_free_generation 必须是布尔值 true 或 false。"
        raise WorkspaceError(422, "invalid_input", f"生成参数校验失败：{msg}") from exc


class ForgeJobManager:
    """In-process asyncio background job coordinator scoped to a FastAPI app."""

    def __init__(self, *, max_history_per_notebook: int = 30) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, _JobRecord] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._max_history = max_history_per_notebook

    async def aclose(self) -> None:
        with self._lock:
            tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def list_jobs(self, notebook_id: str) -> list[ForgeJobResponse]:
        with self._lock:
            records = [j for j in self._jobs.values() if j.notebook_id == notebook_id]
            records.sort(key=lambda r: r.created_at, reverse=True)
            return [r.to_response() for r in records[: self._max_history]]

    def get_job(self, notebook_id: str, job_id: str) -> ForgeJobResponse:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.notebook_id != notebook_id:
                raise WorkspaceError(404, "job_not_found", "未找到对应的生成任务。")
            return rec.to_response()

    def start_job(
        self,
        manager: WorkspaceManager,
        notebook_id: str,
        req: ForgeJobCreateRequest,
        *,
        saved_fronts: frozenset[str] = frozenset(),
        saved_papers: tuple[str, ...] = (),
        saved_presentation_id: str | None = None,
        saved_book_chapters: tuple[str, ...] = (),
        manuscript_versions: dict[str, dict[str, int]] | None = None,
        expected_recipients: ForgeRecipients = (),
        client_request_id: str | None = None,
    ) -> ForgeJobResponse:
        resolved_req_key = normalize_client_request_id(
            client_request_id
            or req.client_request_id
            or (req.payload.get("client_request_id") if isinstance(req.payload, dict) else None)
        )
        if resolved_req_key is not None and isinstance(req.payload, dict) and req.kind == "report":
            req = req.model_copy(
                update={
                    "client_request_id": resolved_req_key,
                    "payload": {**req.payload, "client_request_id": resolved_req_key},
                }
            )
        parsed_req = _parse_job_payload(req.kind, req.payload)
        if isinstance(parsed_req, GroundedCreateRequest):
            if parsed_req.grounding_strategy != "llm_outline" and (
                parsed_req.outline_confirmation or parsed_req.outline_selector
            ):
                raise WorkspaceError(409, "quiz_confirmation_changed", "选材策略已变更，请重新确认。")
            # Only typed input belongs in retry state. Do not retain arbitrary
            # fields (headers, tokens) from the client envelope.
            req = req.model_copy(update={"payload": parsed_req.model_dump(mode="json", exclude_unset=True)})
        if resolved_req_key is not None:
            with self._lock:
                for existing in self._jobs.values():
                    if (
                        existing.notebook_id == notebook_id
                        and existing.kind == req.kind
                        and existing.client_request_id == resolved_req_key
                        and existing.state in (*_ACTIVE_STATES, "completed")
                    ):
                        return existing.to_response()
        target_kind = _REFINE_KINDS.get(req.kind)
        is_book_compile = req.kind in ("study_book_compile_all", "study_book_compile_chapter")
        target_id = (
            req.payload.get("asset_id")
            if target_kind
            else (getattr(parsed_req, "book_id", None) or req.payload.get("book_id") if is_book_compile else None)
        )
        if target_kind and (not isinstance(target_id, str) or not target_id or not parsed_req.base_revision):
            raise WorkspaceError(422, "invalid_refine_target", "请选择要微调的成果及版本。")
        if is_book_compile and (not isinstance(target_id, str) or not target_id.strip()):
            raise WorkspaceError(422, "invalid_book_target", "请指定要编排的交互式精讲教材。")
        if req.kind == "study_book_compile_chapter":
            ch_id = getattr(parsed_req, "chapter_id", None) or req.payload.get("chapter_id")
            if not isinstance(ch_id, str) or not ch_id.strip():
                raise WorkspaceError(422, "invalid_chapter_target", "请指定要编排的教材章节。")
        target_config: dict[str, Any] = {}
        target_title = ""

        # Pre-flight validation: verify notebook exists and AI model is configured before queuing.
        with manager.lease() as store:
            if is_book_compile:
                recover_interrupted_study_books(store)
            with store.transaction(write=False) as conn:
                row = conn.execute(
                    "SELECT id, title, archived FROM notebooks WHERE id = ?",
                    (notebook_id,),
                ).fetchone()
                if row is None or int(row["archived"]) != 0:
                    raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")
                course_title = str(row["title"])
                if resolved_req_key is not None and req.kind == "report":
                    existing_report = find_report_by_client_request_id(conn, notebook_id, resolved_req_key)
                    if existing_report is not None:
                        existing_ts = existing_report.updated_at or existing_report.created_at or utc_now()
                        reused = _JobRecord(
                            id=f"fjob_{uuid.uuid4().hex[:12]}",
                            notebook_id=notebook_id,
                            kind="report",
                            title=existing_report.title,
                            state="completed",
                            stage_label="制作完成",
                            progress_pct=100,
                            model_label=str(existing_report.meta.get("model") or existing_report.config.get("model") or ""),
                            result_id=existing_report.id,
                            result_kind="report",
                            result_title=existing_report.title,
                            result_count=1,
                            error_message=None,
                            created_at=existing_ts,
                            updated_at=existing_ts,
                            finished_at=existing_ts,
                            client_request_id=resolved_req_key,
                        )
                        with self._lock:
                            self._jobs[reused.id] = reused
                            self._prune_old_jobs(notebook_id)
                        return reused.to_response()
                for paper_id in saved_papers:
                    if not conn.execute(
                        "SELECT 1 FROM forge_assets WHERE id = ? AND notebook_id = ? AND kind = 'exam_paper'",
                        (paper_id, notebook_id),
                    ).fetchone():
                        raise WorkspaceError(409, "forge_batch_changed", "已保存的试卷已移除，请确认剩余套数后重新生成。")
                if saved_presentation_id:
                    pres_row = conn.execute(
                        "SELECT title FROM forge_presentations WHERE id = ? AND notebook_id = ?",
                        (saved_presentation_id, notebook_id),
                    ).fetchone()
                    if pres_row is None:
                        raise WorkspaceError(404, "forge_target_deleted", "已保存的教学 PPT 已被删除，无法继续补全配图。")
                    target_title = str(pres_row["title"])
                if target_kind:
                    if target_kind == "interactive_html":
                        target = conn.execute(
                            "SELECT title, current_revision AS revision, config_json "
                            "FROM forge_html_artifacts WHERE id = ? AND notebook_id = ?",
                            (target_id, notebook_id),
                        ).fetchone()
                    elif target_kind == "presentation":
                        target = conn.execute(
                            "SELECT title, revision, config_json "
                            "FROM forge_presentations WHERE id = ? AND notebook_id = ?",
                            (target_id, notebook_id),
                        ).fetchone()
                    else:
                        target = conn.execute(
                            "SELECT title, revision, config_json FROM forge_assets WHERE id = ? AND notebook_id = ? AND kind = ?",
                            (target_id, notebook_id, target_kind),
                        ).fetchone()
                    if target is None:
                        raise WorkspaceError(404, "forge_asset_not_found", "未找到需要微调的成果。")
                    if target["revision"] != parsed_req.base_revision:
                        raise WorkspaceError(409, "forge_revision_conflict", "成果已有更新，请打开最新版再提交。")
                    with self._lock:
                        existing_jobs = list(self._jobs.values())
                    for existing in existing_jobs:
                        if existing.notebook_id == notebook_id and existing.target_asset_id == target_id and existing.state in _ACTIVE_STATES:
                            if existing.retry_request == req:
                                return existing.to_response()
                            raise WorkspaceError(409, "forge_refine_in_progress", "此成果正在微调，请等待完成或先取消任务。")
                    target_config = _safe_json_loads(target["config_json"])
                    target_title = target["title"]
                elif is_book_compile:
                    book_row = conn.execute(
                        "SELECT title, config_json FROM forge_books WHERE id = ? AND notebook_id = ?",
                        (target_id, notebook_id),
                    ).fetchone()
                    if book_row is None:
                        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的交互式精讲教材。")
                    if req.kind == "study_book_compile_chapter":
                        ch_id = getattr(parsed_req, "chapter_id", None) or req.payload.get("chapter_id")
                        ch_row = conn.execute(
                            "SELECT id FROM forge_book_chapters WHERE id = ? AND book_id = ? AND notebook_id = ?",
                            (ch_id, target_id, notebook_id),
                        ).fetchone()
                        if ch_row is None:
                            raise WorkspaceError(404, "forge_chapter_not_found", "未找到对应的教材章节。")
                    # Pin the submitted chapters through queueing and retries. A retry must
                    # not turn an old force request into consent to replace a newer draft.
                    versions: dict[str, dict[str, int]] = {}
                    for block in conn.execute(
                        """SELECT chapter_id, id, revision FROM forge_book_blocks
                           WHERE book_id = ? AND notebook_id = ? AND block_type != 'looseleaf_ref'""",
                        (target_id, notebook_id),
                    ):
                        versions.setdefault(block["chapter_id"], {})[block["id"]] = block["revision"]
                    if manuscript_versions is not None:
                        saved_chapter_set = set(saved_book_chapters)
                        if isinstance(parsed_req, BookChapterCompileRequest):
                            targets = [] if ch_id in saved_chapter_set else [ch_id]
                        elif parsed_req.force_compiled:
                            targets = [cid for cid in (parsed_req.chapter_ids or []) if cid not in saved_chapter_set]
                        else:
                            targets = []
                        if any(versions.get(cid, {}) != manuscript_versions.get(cid, {}) for cid in targets):
                            raise manuscript_conflict()
                    else:
                        manuscript_versions = versions
                    with self._lock:
                        existing_jobs = list(self._jobs.values())
                    for existing in existing_jobs:
                        if (
                            existing.notebook_id == notebook_id
                            and existing.target_asset_id == target_id
                            and existing.kind in ("study_book_compile_all", "study_book_compile_chapter")
                            and existing.state in _ACTIVE_STATES
                        ):
                            if existing.retry_request == req:
                                return existing.to_response()
                            raise WorkspaceError(
                                409,
                                "forge_book_compile_in_progress",
                                "这本精讲教材当前已有编排任务在进行中，请等待完成或先取消原任务。",
                            )
                    target_config = _safe_json_loads(book_row["config_json"])
                    target_title = str(book_row["title"])
                if req.kind == "audio_overview" and getattr(parsed_req, "confirmed_turns", None):
                    runtime = None
                elif is_book_compile:
                    runtime = resolve_book_runtime_target(conn, target_config, parsed_req, prefer_fast=False)
                else:
                    runtime = resolve_forge_provider_runtime(
                        conn,
                        provider_kind=parsed_req.provider_kind or target_config.get("provider_kind"),
                        provider_id=parsed_req.provider_id or target_config.get("provider_id"),
                        recipient_revision=parsed_req.selected_revision,
                        model=parsed_req.model or target_config.get("model"),
                        # Match the services' fast defaults before freezing execution and retry.
                        prefer_fast=req.kind in ("audio_overview", "interactive_html") or (
                            req.kind == "study_book_outline" and not (
                                parsed_req.provider_kind or parsed_req.provider_id
                                or parsed_req.model or parsed_req.reasoning_effort
                            )
                        ),
                        strict_slots=req.kind in _BOUND_GENERATION_KINDS,
                        reasoning_effort=parsed_req.reasoning_effort or target_config.get("reasoning_effort"),
                    )

                critic = None
                if req.kind in ("exam_paper", "quiz") and parsed_req.quality_mode == "deep":
                    critic = resolve_critic_provider_runtime(
                        conn, primary_target=runtime,
                        critic_provider_kind=parsed_req.critic_provider_kind,
                        critic_provider_id=parsed_req.critic_provider_id,
                        critic_recipient_revision=parsed_req.selected_critic_revision,
                        critic_model=parsed_req.critic_model,
                        critic_reasoning_effort=parsed_req.critic_reasoning_effort,
                    )

        now = utc_now()
        job_id = f"fjob_{uuid.uuid4().hex[:12]}"
        custom_title = req.title.strip() or str(getattr(parsed_req, "title", "") or "").strip()
        if target_kind:
            display_title = f"{_JOB_KIND_LABELS[req.kind]} · {target_title}"
        elif custom_title:
            display_title = custom_title
        elif req.kind == "quiz" and getattr(parsed_req, "count_mode", "fixed") == "auto":
            quiz_mode_label = _QUIZ_MODE_LABELS.get(str(getattr(parsed_req, "mode", "instant")), "交互测验")
            display_title = f"{course_title} · {quiz_mode_label}（跟随参考资料）"
        else:
            display_title = f"{course_title} · {_JOB_KIND_LABELS[req.kind]}"
        if runtime is not None:
            model_label = runtime.display_label or runtime.model_id or "默认 AI 模型"
            if runtime.reasoning_effort:
                model_label = f"{model_label} ({runtime.reasoning_effort})"
        else:
            tts_cfg = getattr(parsed_req, "tts", None)
            model_label = getattr(tts_cfg, "model_id", None) or "语音合成"

        recipients: ForgeRecipients = ()
        if runtime is not None and req.kind in _BOUND_GENERATION_KINDS:
            recipients = tuple(forge_recipient(t) for t in (runtime, critic) if t is not None)
            if expected_recipients and recipients != expected_recipients:
                raise WorkspaceError(422, "model_selection_invalid", "原模型配置已变更，请重新选择模型后生成。")
            if not runtime.model_id:
                raise WorkspaceError(422, "model_selection_invalid", "无法确认任务型号，请重新选择具体模型。")
            # Keep the reviewed plan on the same model even if default slots change during a retry.
            binding = {
                "provider_kind": runtime.kind,
                "provider_id": getattr(runtime.cfg, "id", None) if runtime.kind == "hub" else None,
                "recipient_revision": runtime.cfg.recipient_revision if runtime.kind == "hub" else None,
                "model": runtime.model_id,
                "reasoning_effort": runtime.reasoning_effort,
            }
            if critic is not None:
                binding.update({
                    "critic_provider_kind": critic.kind,
                    "critic_provider_id": getattr(critic.cfg, "id", None) if critic.kind == "hub" else None,
                    "critic_recipient_revision": critic.cfg.recipient_revision if critic.kind == "hub" else None,
                    "critic_model": critic.model_id,
                    "critic_reasoning_effort": critic.reasoning_effort,
                })
            if isinstance(parsed_req, GroundedCreateRequest) and parsed_req.grounding_strategy == "llm_outline":
                # Never turn defaults into explicit recipients or queue arbitrary
                # headers from the raw envelope. A retry needs a fresh review.
                if expected_recipients or not parsed_req.outline_confirmation or not parsed_req.outline_selector:
                    raise WorkspaceError(409, "quiz_confirmation_required", "请重新预览并确认本次选材。")
            else:
                req = req.model_copy(update={"payload": {**req.payload, **binding}})
                parsed_req = parsed_req.model_copy(update=binding)

        record = _JobRecord(
            id=job_id,
            notebook_id=notebook_id,
            kind=req.kind,
            title=display_title,
            state="queued",
            stage_label="已加入队列，准备读取课程资料…",
            progress_pct=5,
            model_label=model_label,
            result_id=target_id if is_book_compile else saved_presentation_id,
            result_kind="study_book" if is_book_compile else ("presentation" if saved_presentation_id else None),
            result_title=target_title if (is_book_compile or saved_presentation_id) else None,
            result_count=len(saved_fronts) or len(saved_papers) or len(saved_book_chapters) or None,
            error_message=None,
            created_at=now,
            updated_at=now,
            target_asset_id=target_id,
            saved_fronts=saved_fronts,
            saved_papers=saved_papers,
            saved_presentation_id=saved_presentation_id,
            saved_book_chapters=saved_book_chapters,
            client_request_id=resolved_req_key,
            # Do not retain an approval or a private selector query for retries.
            retry_request=None if isinstance(parsed_req, GroundedCreateRequest) and parsed_req.grounding_strategy == "llm_outline" else req,
            manuscript_versions=manuscript_versions,
            recipients=recipients,
        )
        with self._lock:
            self._jobs[job_id] = record
            if is_book_compile and target_id:
                # Drop superseded finished/failed compile jobs for this book so dismissing
                # the new job later cannot resurrect an older failure banner/card.
                superseded_ids = [
                    old_id
                    for old_id, old_rec in self._jobs.items()
                    if old_id != job_id
                    and old_rec.notebook_id == notebook_id
                    and old_rec.target_asset_id == target_id
                    and old_rec.kind in ("study_book_compile_all", "study_book_compile_chapter")
                    and old_rec.state in ("completed", "failed", "cancelled")
                ]
                for old_id in superseded_ids:
                    self._jobs.pop(old_id, None)
                    self._tasks.pop(old_id, None)
            self._prune_old_jobs(notebook_id)

            task = asyncio.create_task(self._execute_job(manager, record, parsed_req))
            self._tasks[job_id] = task
            return record.to_response()

    def retry_job(self, manager: WorkspaceManager, notebook_id: str, job_id: str) -> ForgeJobResponse:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.notebook_id != notebook_id:
                raise WorkspaceError(404, "job_not_found", "未找到对应的微调任务。")
            if rec.state not in ("failed", "cancelled") or rec.retry_request is None:
                raise WorkspaceError(409, "forge_retry_unavailable", "此任务当前无法重试。")
            retry_req = rec.retry_request
            saved_fronts = rec.saved_fronts
            saved_papers = rec.saved_papers
            saved_presentation_id = rec.saved_presentation_id
            saved_book_chapters = rec.saved_book_chapters
            client_request_id = rec.client_request_id
        result = self.start_job(
            manager, notebook_id, retry_req,
            saved_fronts=saved_fronts, saved_papers=saved_papers,
            saved_presentation_id=saved_presentation_id,
            saved_book_chapters=saved_book_chapters,
            manuscript_versions=rec.manuscript_versions,
            expected_recipients=rec.recipients,
            client_request_id=client_request_id,
        )
        self.dismiss_job(notebook_id, job_id)
        return result

    def cancel_job(self, notebook_id: str, job_id: str) -> ForgeJobResponse:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.notebook_id != notebook_id:
                raise WorkspaceError(404, "job_not_found", "未找到对应的生成任务。")
            task = self._tasks.get(job_id)
            if rec.state not in ("completed", "failed", "cancelled"):
                now = utc_now()
                rec.state = "cancelled"
                rec.stage_label = "已取消微调" if rec.kind in _REFINE_KINDS else "已取消生成"
                if note := rec.progress_note():
                    rec.stage_label += f"，{note}"
                rec.updated_at = now
                rec.finished_at = now
            response = rec.to_response()
        if task is not None and not task.done():
            task.cancel()
        return response

    def dismiss_job(self, notebook_id: str, job_id: str) -> bool:
        task_to_cancel: asyncio.Task[Any] | None = None
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.notebook_id != notebook_id:
                return False
            if rec.state in _ACTIVE_STATES:
                now = utc_now()
                rec.state = "cancelled"
                rec.stage_label = "已取消微调" if rec.kind in _REFINE_KINDS else "已取消生成"
                if note := rec.progress_note():
                    rec.stage_label += f"，{note}"
                rec.updated_at = now
                rec.finished_at = now
                task_to_cancel = self._tasks.get(job_id)
            self._jobs.pop(job_id, None)
            self._tasks.pop(job_id, None)
        if task_to_cancel is not None and not task_to_cancel.done():
            task_to_cancel.cancel()
        return True

    def _prune_old_jobs(self, notebook_id: str) -> None:
        with self._lock:
            nb_jobs = [j for j in self._jobs.values() if j.notebook_id == notebook_id]
            if len(nb_jobs) <= self._max_history:
                return
            nb_jobs.sort(key=lambda r: r.created_at, reverse=True)
            for stale in nb_jobs[self._max_history :]:
                if stale.state in ("completed", "failed", "cancelled"):
                    self._jobs.pop(stale.id, None)
                    self._tasks.pop(stale.id, None)

    async def _execute_job(
        self,
        manager: WorkspaceManager,
        rec: _JobRecord,
        parsed_req: Any,
    ) -> None:
        def on_stage(stage: str, label: str, pct: int, model_label: str = "") -> None:
            with self._lock:
                if rec.state == "cancelled":
                    return
                if stage in ("queued", "collecting", "generating", "saving"):
                    rec.state = stage  # type: ignore[assignment]
                elif stage in ("blueprint", "verifying", "critic", "repairing"):
                    rec.state = "generating"
                rec.progress_pct = max(0, min(99, int(pct)))
                rec.stage_label = label
                if model_label:
                    rec.model_label = model_label
                rec.updated_at = utc_now()

        try:
            with (
                manager.lease() as store,
                bind_forge_stream_progress(on_stage),
                bind_forge_recipients(store, rec.recipients),
            ):
                if rec.kind in _REFINE_KINDS and rec.target_asset_id:
                    if rec.kind == "interactive_html_refine":
                        art = await refine_interactive_html_artifact(
                            store, rec.notebook_id, rec.target_asset_id, parsed_req, on_stage=on_stage
                        )
                        rec.result_id = art.id
                        rec.result_kind = "interactive_html"
                        rec.result_title = art.title
                    elif rec.kind == "presentation_refine":
                        pres = await refine_presentation(
                            store, rec.notebook_id, rec.target_asset_id, parsed_req, on_stage=on_stage
                        )
                        rec.result_id = pres.id
                        rec.result_kind = "presentation"
                        rec.result_title = pres.title
                    else:
                        service = refine_exam_paper if rec.kind == "exam_refine" else refine_mindmap
                        asset = await service(store, rec.notebook_id, rec.target_asset_id, parsed_req, on_stage=on_stage)
                        rec.result_id = asset.id
                        rec.result_kind = asset.kind
                        rec.result_title = asset.title
                elif rec.kind == "interactive_html":
                    art = await create_interactive_html_artifact(
                        store, rec.notebook_id, parsed_req, on_stage=on_stage
                    )
                    rec.result_id = art.id
                    rec.result_kind = "interactive_html"
                    rec.result_title = art.title
                    rec.evidence_coverage = (getattr(art, "meta", None) or {}).get("evidence_coverage")
                elif rec.kind == "presentation":
                    if rec.saved_presentation_id:
                        pres = await complete_pending_presentation_visuals(
                            store, rec.notebook_id, rec.saved_presentation_id, parsed_req, on_stage=on_stage
                        )
                    else:
                        def remember_presentation(saved_pres: Any) -> None:
                            with self._lock:
                                rec.saved_presentation_id = saved_pres.id
                                rec.result_id = saved_pres.id
                                rec.result_kind = "presentation"
                                rec.result_title = saved_pres.title
                                rec.result_count = saved_pres.slide_count
                                rec.updated_at = utc_now()

                        pres = await create_presentation(
                            store,
                            rec.notebook_id,
                            parsed_req,
                            on_stage=on_stage,
                            on_presentation_saved=remember_presentation,
                        )
                    rec.result_id = pres.id
                    rec.result_kind = "presentation"
                    rec.result_title = pres.title
                    rec.result_count = pres.slide_count
                    rec.evidence_coverage = (getattr(pres, "meta", None) or {}).get("evidence_coverage")
                elif rec.kind == "audio_overview":
                    aud = await create_audio_overview(
                        store, rec.notebook_id, parsed_req, on_stage=on_stage
                    )
                    rec.result_id = aud.id
                    rec.result_kind = "audio_overview"
                    rec.result_title = aud.title
                    rec.evidence_coverage = (getattr(aud, "meta", None) or {}).get("evidence_coverage")
                elif rec.kind == "study_book_outline":
                    book = await create_book_outline(
                        store, rec.notebook_id, parsed_req, on_stage=on_stage
                    )
                    rec.result_id = book.id
                    rec.result_kind = "study_book"
                    rec.result_title = book.title
                    rec.result_count = len(book.chapters)
                elif rec.kind == "study_book_compile_chapter":
                    bid = str(
                        getattr(parsed_req, "book_id", None)
                        or rec.target_asset_id
                        or (rec.retry_request.payload if rec.retry_request else {}).get("book_id")
                        or ""
                    )
                    cid = str(
                        getattr(parsed_req, "chapter_id", None)
                        or (rec.retry_request.payload if rec.retry_request else {}).get("chapter_id")
                        or ""
                    )
                    if cid in rec.saved_book_chapters:
                        book = await complete_pending_chapter_widgets(
                            store, rec.notebook_id, bid, cid, parsed_req, on_stage=on_stage
                        )
                    else:
                        def remember_single_chapter(saved_cid: str) -> None:
                            with self._lock:
                                if saved_cid not in rec.saved_book_chapters:
                                    rec.saved_book_chapters += (saved_cid,)
                                rec.result_id = bid
                                rec.result_kind = "study_book"
                                rec.updated_at = utc_now()

                        book = await compile_book_chapter(
                            store,
                            rec.notebook_id,
                            bid,
                            cid,
                            parsed_req,
                            on_stage=on_stage,
                            expected_versions=(rec.manuscript_versions or {}).get(cid, {}),
                            on_chapter_manuscript_saved=remember_single_chapter,
                        )
                    rec.result_id = book.id
                    rec.result_kind = "study_book"
                    rec.result_title = book.title
                    rec.result_count = sum(1 for c in book.chapters if c.status == "ready")
                elif rec.kind == "study_book_compile_all":
                    bid = str(
                        getattr(parsed_req, "book_id", None)
                        or rec.target_asset_id
                        or (rec.retry_request.payload if rec.retry_request else {}).get("book_id")
                        or ""
                    )

                    def on_chapter_done(done_cnt: int, total_cnt: int, _cid: str) -> None:
                        with self._lock:
                            if rec.state == "cancelled":
                                return
                            rec.result_id = bid
                            rec.result_kind = "study_book"
                            rec.result_count = done_cnt
                            rec.progress_pct = max(
                                rec.progress_pct,
                                min(96, 10 + int((done_cnt / max(1, total_cnt)) * 84)),
                            )
                            rec.updated_at = utc_now()

                    def remember_batch_chapter(saved_cid: str) -> None:
                        with self._lock:
                            if saved_cid not in rec.saved_book_chapters:
                                rec.saved_book_chapters += (saved_cid,)
                            rec.result_id = bid
                            rec.result_kind = "study_book"
                            rec.updated_at = utc_now()

                    failed_chapter_ids: list[str] = []
                    book = await compile_all_remaining_chapters(
                        store,
                        rec.notebook_id,
                        bid,
                        parsed_req,
                        on_stage=on_stage,
                        on_chapter_done=on_chapter_done,
                        on_chapter_failed=failed_chapter_ids.append,
                        expected_versions=rec.manuscript_versions,
                        saved_chapters=rec.saved_book_chapters,
                        on_chapter_manuscript_saved=remember_batch_chapter,
                    )
                    rec.result_id = book.id
                    rec.result_kind = "study_book"
                    rec.result_title = book.title
                    rec.result_count = sum(1 for c in book.chapters if c.status == "ready")
                    if book.status == "paused_error":
                        pause_reason = str(
                            (book.meta or {}).get("pause_reason")
                            or "连续编排失败，已触发保护熔断并保留已完成章节，可点击重试续编。"
                        )
                        raise WorkspaceError(502, "forge_book_compile_paused", pause_reason)
                    if failed_chapter_ids:
                        if rec.retry_request is not None:
                            retry_payload = {**rec.retry_request.payload, "chapter_ids": failed_chapter_ids}
                            rec.retry_request = rec.retry_request.model_copy(update={"payload": retry_payload})
                        raise WorkspaceError(
                            502,
                            "forge_book_compile_partial",
                            f"{len(failed_chapter_ids)} 章编排失败，已完成章节已保留。点击重试可继续编排失败章节。",
                        )
                elif rec.kind == "exam_paper":
                    if int(getattr(parsed_req, "paper_count", 1) or 1) > 1:
                        def remember_paper(asset_id: str) -> None:
                            rec.saved_papers += (asset_id,)
                            rec.result_count = len(rec.saved_papers)

                        assets = await create_exam_papers_batch(
                            store, rec.notebook_id, parsed_req, on_stage=on_stage,
                            saved_ids=rec.saved_papers, on_paper_saved=remember_paper,
                        )
                        rec.result_id = assets[0].id if assets else None
                        rec.result_kind = "exam_paper"
                        rec.result_count = len(assets)
                        rec.result_title = f"已生成 {len(assets)} 套模拟试卷"
                        if assets:
                            rec.evidence_coverage = assets[0].config.get("evidence_coverage")
                    else:
                        asset = await create_exam_paper(
                            store, rec.notebook_id, parsed_req, on_stage=on_stage
                        )
                        rec.result_id = asset.id
                        rec.result_kind = "exam_paper"
                        rec.result_title = asset.title
                        rec.evidence_coverage = asset.config.get("evidence_coverage")
                elif rec.kind == "quiz":
                    session = await create_quiz_session(
                        store, rec.notebook_id, parsed_req, on_stage=on_stage
                    )
                    rec.result_id = session.id
                    rec.result_kind = "quiz"
                    rec.result_title = session.title
                    rec.result_count = session.total_count
                    cov = session.config.get("evidence_coverage")
                    if isinstance(cov, dict):
                        rec.evidence_coverage = cov
                elif rec.kind == "flashcards":
                    def remember_batch(keys: frozenset[str]) -> None:
                        rec.saved_fronts = keys
                        rec.result_count = len(keys)

                    cards = await generate_flashcards_batch(
                        store, rec.notebook_id, parsed_req, on_stage=on_stage,
                        saved_fronts=rec.saved_fronts, on_batch_saved=remember_batch,
                        on_coverage=lambda info: setattr(rec, "evidence_coverage", info),
                    )
                    rec.saved_fronts = frozenset()
                    rec.result_id = cards[0].id if cards else None
                    rec.result_kind = "flashcards"
                    rec.result_title = f"新增 {rec.result_count} 张 FSRS 闪卡"
                elif rec.kind == "report":
                    asset = await create_report(
                        store, rec.notebook_id, parsed_req, on_stage=on_stage
                    )
                    rec.result_id = asset.id
                    rec.result_kind = "report"
                    rec.result_title = asset.title
                    rec.evidence_coverage = asset.config.get("evidence_coverage")
                elif rec.kind == "mindmap":
                    asset = await create_mindmap(
                        store, rec.notebook_id, parsed_req, on_stage=on_stage
                    )
                    rec.result_id = asset.id
                    rec.result_kind = "mindmap"
                    rec.result_title = asset.title
                    rec.evidence_coverage = asset.config.get("evidence_coverage")

                self._verify_job_target_alive(store, rec, parsed_req)

            with self._lock:
                if rec.state == "cancelled" or rec.id not in self._jobs:
                    return
                now = utc_now()
                is_refine = rec.kind in _REFINE_KINDS
                rec.retry_request = None
                rec.saved_papers = ()
                rec.saved_presentation_id = None
                rec.saved_book_chapters = ()
                rec.state = "completed"
                rec.progress_pct = 100
                if rec.kind == "quiz" and getattr(parsed_req, "count_mode", "fixed") == "auto" and rec.result_count:
                    rec.stage_label = f"制作完成 · 实际 {rec.result_count} 题"
                else:
                    rec.stage_label = "微调完成" if is_refine else "制作完成"
                rec.updated_at = now
                rec.finished_at = now
            try:
                from ..obsidian.sync_service import schedule_obsidian_auto_sync_if_enabled

                schedule_obsidian_auto_sync_if_enabled(manager, rec.notebook_id)
            except Exception:
                _LOGGER.debug("Obsidian auto-sync hook skipped", exc_info=True)
        except asyncio.CancelledError:
            with self._lock:
                if rec.state not in ("completed", "failed"):
                    now = utc_now()
                    is_refine = rec.kind in _REFINE_KINDS
                    rec.state = "cancelled"
                    rec.stage_label = "已取消微调" if is_refine else "已取消生成"
                    if note := rec.progress_note():
                        rec.stage_label += f"，{note}"
                    rec.updated_at = now
                    rec.finished_at = now
            raise
        except WorkspaceError as exc:
            with self._lock:
                if rec.state == "cancelled" or rec.id not in self._jobs:
                    return
                now = utc_now()
                is_refine = rec.kind in _REFINE_KINDS
                if hasattr(exc, "quiz_routing"):
                    rec.evidence_coverage = exc.quiz_routing
                clean_msg = sanitize_error_text(exc.message, max_len=400, collapse_whitespace=True)
                if exc.code in _TARGET_DELETED_ERROR_CODES:
                    rec.state = "cancelled"
                    rec.retry_request = None
                    rec.saved_presentation_id = None
                    rec.saved_book_chapters = ()
                    rec.stage_label = "目标已删除，任务已中止"
                    rec.error_message = clean_msg or "目标成果在执行期间已被删除，任务已中止。"
                else:
                    rec.state = "failed"
                    rec.stage_label = "微调失败" if is_refine else "生成失败"
                    rec.error_message = clean_msg or "后台任务执行失败，请稍后重试。"
                    if (note := rec.progress_note()) and not rec.error_message.startswith("本次已保存"):
                        rec.error_message = f"{note}。{rec.error_message}"
                rec.updated_at = now
                rec.finished_at = now
        except Exception:
            _LOGGER.exception("Unexpected Forge job failure for %s", rec.kind)
            with self._lock:
                if rec.state == "cancelled" or rec.id not in self._jobs:
                    return
                now = utc_now()
                is_refine = rec.kind in _REFINE_KINDS
                rec.state = "failed"
                rec.stage_label = "微调失败" if is_refine else "生成失败"
                rec.error_message = "后台任务遇到异常，请稍后重试。"
                if note := rec.progress_note():
                    rec.error_message = f"{note}。{rec.error_message}"
                rec.updated_at = now
                rec.finished_at = now
        finally:
            with self._lock:
                self._tasks.pop(rec.id, None)

    def _verify_job_target_alive(self, store: Any, rec: _JobRecord, parsed_req: Any) -> None:
        """Ensure the target/produced entity was not deleted mid-flight before marking the job completed."""
        with store.transaction(write=False) as conn:
            if rec.kind in ("presentation", "presentation_refine") and rec.result_id:
                row = conn.execute(
                    "SELECT 1 FROM forge_presentations WHERE id = ? AND notebook_id = ?",
                    (rec.result_id, rec.notebook_id),
                ).fetchone()
                if row is None:
                    raise WorkspaceError(404, "forge_target_deleted", "目标演示文稿已被删除，任务已中止。")
            elif rec.kind == "study_book_compile_chapter":
                bid = rec.result_id or rec.target_asset_id
                cid = getattr(parsed_req, "chapter_id", None) or (rec.retry_request.payload if rec.retry_request else {}).get("chapter_id")
                if bid and not conn.execute(
                    "SELECT 1 FROM forge_books WHERE id = ? AND notebook_id = ?",
                    (bid, rec.notebook_id),
                ).fetchone():
                    raise WorkspaceError(404, "forge_target_deleted", "目标精讲教材已被删除，任务已中止。")
                if bid and cid and not conn.execute(
                    "SELECT 1 FROM forge_book_chapters WHERE id = ? AND book_id = ? AND notebook_id = ?",
                    (cid, bid, rec.notebook_id),
                ).fetchone():
                    raise WorkspaceError(404, "forge_target_deleted", "目标教材章节已被删除，任务已中止。")
            elif rec.kind in ("study_book_compile_all", "study_book_outline") and (rec.result_id or rec.target_asset_id):
                bid = rec.result_id or rec.target_asset_id
                if not conn.execute(
                    "SELECT 1 FROM forge_books WHERE id = ? AND notebook_id = ?",
                    (bid, rec.notebook_id),
                ).fetchone():
                    raise WorkspaceError(404, "forge_target_deleted", "目标精讲教材已被删除，任务已中止。")
            elif rec.kind in ("interactive_html", "interactive_html_refine") and rec.result_id:
                if not conn.execute(
                    "SELECT 1 FROM forge_html_artifacts WHERE id = ? AND notebook_id = ?",
                    (rec.result_id, rec.notebook_id),
                ).fetchone():
                    raise WorkspaceError(404, "forge_target_deleted", "目标交互网页已被删除，任务已中止。")
            elif rec.kind in ("exam_refine", "mindmap_refine") and rec.result_id:
                if not conn.execute(
                    "SELECT 1 FROM forge_assets WHERE id = ? AND notebook_id = ?",
                    (rec.result_id, rec.notebook_id),
                ).fetchone():
                    raise WorkspaceError(404, "forge_target_deleted", "目标成果已被删除，任务已中止。")


def get_forge_job_manager(request: Request) -> ForgeJobManager:
    """Return the per-app ForgeJobManager instance, creating it lazily if needed."""
    mgr = getattr(request.app.state, "forge_jobs", None)
    if mgr is None:
        mgr = ForgeJobManager()
        request.app.state.forge_jobs = mgr
    return mgr
