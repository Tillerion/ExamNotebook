"""FastAPI routes for Forge V2-2 modules."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import re
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import HTMLResponse, Response

from ..common import WorkspaceError, get_workspace, get_workspace_manager, utc_now, verify_workspace_action
from ..course_files import archive_forge_pdf
from .report_pdf import HandoutStyle
from ..db import WorkspaceManager, WorkspaceStore
from ..sources import SourceResponse, ingest_forge_snapshot
from ..providers.tts_adapter import (
    TtsOptionsResponse,
    list_selectable_tts_options,
    resolve_selected_tts_provider,
    synthesize_cached_preview,
)
from .analytics import compute_course_analytics
from .grounding import (
    FORGE_TOOL_GROUNDING_DEFAULTS,
    collect_course_evidence,
    indexed_exam_references,
    resolve_target_grounding_budget,
)
from .audio_service import (
    AudioOverviewCreateRequest,
    AudioOverviewResponse,
    AudioPreviewTtsRequest,
    AudioScriptPreviewResponse,
    create_audio_overview,
    delete_audio_overview,
    get_audio_overview,
    get_audio_overview_bytes,
    list_audio_overviews,
    preview_audio_script,
)
from .chapter_preview import PreviewRequest, preview_book_budget, preview_chapter
from .book_service import (
    BookBlockManualUpdateRequest,
    BookBlockRewriteRequest,
    BookChapterCompileRequest,
    BookChapterStyleSwitchRequest,
    BookCompanionAskRequest,
    BookCompanionAskResponse,
    BookCompileAllRequest,
    BookConfigUpdateRequest,
    BookConfirmRequest,
    BookChapterGoalSuggestRequest,
    BookChapterGoalSuggestResponse,
    BookDetailResponse,
    BookLooseleafAddRequest,
    BookOutlineCreateRequest,
    BookOutlineUpdateRequest,
    BookReaderStatePatchRequest,
    BookReaderStateResponse,
    BookSaveFlashcardRequest,
    BookSaveMistakeRequest,
    BookSummaryResponse,
    BookWidgetGenerateRequest,
    add_looseleaf_block,
    ask_book_companion,
    compile_all_remaining_chapters,
    compile_book_chapter,
    confirm_book_outline,
    create_book_outline,
    delete_book,
    delete_book_block,
    export_book_markdown,
    export_book_pdf,
    generate_book_block_widget,
    get_book_detail,
    list_books,
    patch_book_reader_state,
    recover_interrupted_study_books,
    rewrite_book_block,
    save_book_card_to_flashcards,
    save_book_quiz_to_mistake,
    suggest_book_chapter_goals,
    switch_book_chapter_style,
    update_book_block_manual,
    update_book_config,
    update_book_outline,
)
from .chat_mistake_import import (
    ExtractMistakesFromTurnRequest,
    ExtractMistakesFromTurnResponse,
    SaveChatMistakesRequest,
    SaveChatMistakesResponse,
    extract_mistakes_from_chat_turn,
    get_mistake_image_blob,
    save_extracted_chat_mistakes,
)
from .blueprint_service import PropositionBlueprint
from .exam_selection import ExamQuestionSelection, import_exam_mistakes, list_exam_pdf_questions, require_exam_revision
from .content_service import (
    create_bookmark,
    create_mindmap,
    create_report,
    delete_bookmark,
    list_bookmarks,
    refine_mindmap,
    refine_report,
)
from .exam_service import (
    ExamBlueprint,
    compile_exam_paper_asset_pdf,
    create_exam_paper,
    delete_forge_asset,
    get_exam_paper_asset,
    get_forge_asset,
    list_forge_assets,
    preview_exam_blueprint,
    refine_exam_paper,
)
from .execution_plan import estimate_text_tokens
from .flashcard_service import (
    update_flashcard_plan,
    compute_due_flashcards_snapshot,
    create_flashcard,
    delete_flashcard,
    generate_flashcards_batch,
    get_flashcard_deck,
    review_flashcard,
    update_flashcard,
)
from .folders import (
    ArtifactFolderUpdate, FolderName, FolderScope, ForgeFolder, ForgeFolders, MoveMistakesRequest,
    artifact_folders, delete_folder, list_folders, move_mistakes, update_artifact_folders, write_folder,
)
from .html_service import (
    create_interactive_html_artifact,
    delete_interactive_html_artifact,
    export_interactive_html_bundle,
    get_interactive_html_artifact,
    list_interactive_html_artifacts,
    refine_interactive_html_artifact,
    restore_interactive_html_version,
    reverify_interactive_html_artifact,
)
from .jobs import ForgeJobManager, get_forge_job_manager, list_forge_feed
from .batch_service import (
    ForgeBatchManager,
    MAX_SCOPE_SUGGESTION_SOURCE_IDS,
    get_batch_scope_suggestions,
    get_forge_batch_manager,
)
from .library import ForgeLibraryPage, browse_library
from .llm_bridge import list_selectable_forge_models_from_store, resolve_forge_provider_runtime
from .mistake_browse import MistakeBrowseRequest, MistakePage, browse_mistakes
from .models import (
    SELECTION_TOOLS,
    BookmarkCreateRequest,
    BookmarkResponse,
    ExamPaperCreateRequest,
    ExamPaperRefineRequest,
    ExamSmartWhitespace,
    FlashcardCreateRequest,
    FlashcardDeckResponse,
    FlashcardPlanRequest,
    FlashcardGenerateRequest,
    FlashcardResponse,
    FlashcardReviewRequest,
    FlashcardUpdateRequest,
    ForgeAssetResponse,
    ForgeArtifactKind,
    ForgeBatchCreateRequest,
    ForgeBatchJobResponse,
    ForgeBatchRetryRequest,
    ForgeBatchScopeSuggestionsResponse,
    ForgeCourseSummaryResponse,
    ForgeEvidenceCoverageRequest,
    ForgeEvidenceCoverageResponse,
    ForgeFeedItem,
    ForgeJobCreateRequest,
    ForgeJobRetryRequest,
    ForgeJobResponse,
    ForgeModelsResponse,
    ForgeRenameRequest,
    SourceCoverageItem,
    InteractiveHtmlArtifactResponse,
    InteractiveHtmlCreateRequest,
    InteractiveHtmlRefineRequest,
    InteractiveHtmlRestoreRequest,
    MindMapCreateRequest,
    MindMapRefineRequest,
    MistakeResponse,
    MistakeRestoreRequest,
    MistakeUpdateRequest,
    QuizAnswerRequest,
    QuizReferenceRequest,
    QuizBatchSubmitRequest,
    QuizCollectRequest,
    QuizCreateRequest,
    QuizOutlineConfirm,
    QuizGradeResultResponse,
    QuizSessionResponse,
    ReportCreateRequest,
    ReportRefineRequest,
    misplaced_scope,
)
from .ppt_exporter import (
    export_presentation_markdown,
    export_presentation_pdf,
    export_presentation_pptx,
)
from .ppt_service import (
    PresentationConvertRequest,
    PresentationCreateRequest,
    PresentationOutlineResponse,
    PresentationOutlineUpdateRequest,
    PresentationRefineRequest,
    PresentationResponse,
    PresentationThemeUpdateRequest,
    PresentationVisualGenerateRequest,
    convert_outline_to_deck,
    create_presentation,
    delete_presentation,
    generate_presentation_slide_visual,
    get_presentation,
    list_presentations,
    preview_presentation_outline,
    refine_presentation,
    update_presentation_outline,
    update_presentation_theme,
)
from .quiz_service import (
    answer_quiz_question,
    reveal_reference,
    collect_quiz_question,
    create_quiz_session,
    delete_quiz_session,
    excluded_tainted_mistake_context,
    list_mistakes,
    list_quiz_sessions,
    preview_quiz_blueprint,
    set_mistake_removed,
    submit_mock_quiz,
    update_mistake,
)
from .report_pdf import compile_report_pdf
from .source_snapshots import ForgeSourcePublishRequest, build_forge_source_snapshot

router = APIRouter(tags=["forge"])


async def _reject_scope_query(request: Request) -> None:
    # Only the GET scope-suggestions API accepts source_ids in the query.
    if wrong := misplaced_scope(dict(request.query_params), set()):
        raise WorkspaceError(422, "invalid_input", f"不支持查询参数 {wrong}。生成时请在请求正文中选源，重试沿用原范围。")


@router.post(
    "/notebooks/{notebook_id}/forge/jobs/{job_id}/retry",
    response_model=ForgeJobResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_retry_forge_job(
    notebook_id: str,
    job_id: str,
    payload: ForgeJobRetryRequest | None = None,
    manager: WorkspaceManager = Depends(get_workspace_manager),
    jobs: ForgeJobManager = Depends(get_forge_job_manager),
) -> ForgeJobResponse:
    return jobs.retry_job(manager, notebook_id, job_id)


@router.post(
    "/notebooks/{notebook_id}/forge/sources",
    status_code=201,
    response_model=SourceResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_publish_forge_source(
    notebook_id: str,
    payload: ForgeSourcePublishRequest,
    request: Request,
    response: Response,
    store: WorkspaceStore = Depends(get_workspace),
) -> SourceResponse:
    with store.transaction(write=False) as conn:
        snapshot = build_forge_source_snapshot(conn, notebook_id, payload)
    return await ingest_forge_snapshot(
        store, request, response, notebook_id, snapshot.title, snapshot.markdown, snapshot.provenance,
    )


def _ensure_notebook_exists(conn, notebook_id: str) -> None:
    row = conn.execute(
        "SELECT id, archived FROM notebooks WHERE id = ?", (notebook_id,)
    ).fetchone()
    if row is None or int(row["archived"]) != 0:
        raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")


@router.get("/forge/models", response_model=ForgeModelsResponse)
async def api_list_forge_models(
    refresh: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeModelsResponse:
    from ...cloud.policy import catalog_read
    catalog_read(refresh)
    return await list_selectable_forge_models_from_store(store, force_refresh=refresh)


@router.get(
    "/notebooks/{notebook_id}/forge/feed",
    response_model=list[ForgeFeedItem],
)
def api_get_forge_feed(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[ForgeFeedItem]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_forge_feed(conn, notebook_id)


@router.get("/notebooks/{notebook_id}/forge/library", response_model=ForgeLibraryPage)
def api_forge_library(
    notebook_id: str, category: str = Query(default="", max_length=40),
    folder_id: str = Query(default="", max_length=64), search: str = Query(default="", max_length=240),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=24, ge=1, le=100),
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeLibraryPage:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return browse_library(conn, notebook_id, category=category, folder_id=folder_id, search=search, offset=offset, limit=limit)


@router.patch(
    "/notebooks/{notebook_id}/forge/artifacts/{kind}/{artifact_id}/title",
    response_model=ForgeRenameRequest,
    dependencies=[Depends(verify_workspace_action)],
)
def api_rename_forge_artifact(
    notebook_id: str,
    kind: ForgeArtifactKind,
    artifact_id: str,
    payload: ForgeRenameRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeRenameRequest:
    title = payload.title.strip()
    if not title or any(ord(character) < 32 for character in title):
        raise WorkspaceError(422, "invalid_forge_title", "请输入单行成果名称。")
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        if kind == "quiz":
            changed = conn.execute(
                "UPDATE forge_quiz_sessions SET title = ?, updated_at = ? WHERE notebook_id = ? AND id = ?",
                (title, utc_now(), notebook_id, artifact_id),
            ).rowcount
        elif kind == "flashcards":
            changed = artifact_id == "flashcard-deck" and conn.execute(
                "UPDATE notebooks SET forge_deck_title = ? WHERE id = ? "
                "AND EXISTS (SELECT 1 FROM forge_flashcards WHERE notebook_id = ?)",
                (title, notebook_id, notebook_id),
            ).rowcount
        elif kind == "interactive_html":
            changed = conn.execute(
                "UPDATE forge_html_artifacts SET title = ?, updated_at = ? WHERE notebook_id = ? AND id = ?",
                (title, utc_now(), notebook_id, artifact_id),
            ).rowcount
        elif kind == "presentation":
            changed = conn.execute(
                "UPDATE forge_presentations SET title = ?, updated_at = ? WHERE notebook_id = ? AND id = ?",
                (title, utc_now(), notebook_id, artifact_id),
            ).rowcount
        elif kind == "audio_overview":
            changed = conn.execute(
                "UPDATE forge_audio_overviews SET title = ?, updated_at = ? WHERE notebook_id = ? AND id = ?",
                (title, utc_now(), notebook_id, artifact_id),
            ).rowcount
        elif kind == "study_book":
            changed = conn.execute(
                "UPDATE forge_books SET title = ?, updated_at = ? WHERE notebook_id = ? AND id = ?",
                (title, utc_now(), notebook_id, artifact_id),
            ).rowcount
        else:
            changed = conn.execute(
                "UPDATE forge_assets SET title = ?, updated_at = ? WHERE notebook_id = ? AND id = ? AND kind = ?",
                (title, utc_now(), notebook_id, artifact_id, kind),
            ).rowcount
        if not changed:
            raise WorkspaceError(404, "forge_asset_not_found", "未找到这份课程成果。")
    return ForgeRenameRequest(title=title)


@router.get("/notebooks/{notebook_id}/forge/folders/{scope}", response_model=ForgeFolders)
def api_list_forge_folders(
    notebook_id: str, scope: FolderScope, store: WorkspaceStore = Depends(get_workspace),
) -> ForgeFolders:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_folders(conn, notebook_id, scope)


@router.post("/notebooks/{notebook_id}/forge/folders/{scope}", response_model=ForgeFolder, status_code=201,
             dependencies=[Depends(verify_workspace_action)])
def api_create_forge_folder(
    notebook_id: str, scope: FolderScope, payload: FolderName, store: WorkspaceStore = Depends(get_workspace),
) -> ForgeFolder:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return write_folder(conn, notebook_id, scope, payload.name)


@router.patch("/notebooks/{notebook_id}/forge/folders/{scope}/{folder_id}", response_model=ForgeFolder,
              dependencies=[Depends(verify_workspace_action)])
def api_rename_forge_folder(
    notebook_id: str, scope: FolderScope, folder_id: str, payload: FolderName, store: WorkspaceStore = Depends(get_workspace),
) -> ForgeFolder:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return write_folder(conn, notebook_id, scope, payload.name, folder_id=folder_id)


@router.delete("/notebooks/{notebook_id}/forge/folders/{scope}/{folder_id}",
               dependencies=[Depends(verify_workspace_action)])
def api_delete_forge_folder(
    notebook_id: str, scope: FolderScope, folder_id: str, store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        delete_folder(conn, notebook_id, scope, folder_id)
    return {"deleted": True}


@router.post("/notebooks/{notebook_id}/forge/mistakes/move", dependencies=[Depends(verify_workspace_action)])
def api_move_mistakes(
    notebook_id: str, payload: MoveMistakesRequest, store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, int]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return {"moved": move_mistakes(conn, notebook_id, payload)}


@router.get("/notebooks/{notebook_id}/forge/artifacts/{kind}/{artifact_id}/folders", response_model=list[str])
def api_get_forge_artifact_folders(
    notebook_id: str, kind: ForgeArtifactKind, artifact_id: str, store: WorkspaceStore = Depends(get_workspace),
) -> list[str]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return artifact_folders(conn, notebook_id, kind, artifact_id)


@router.patch("/notebooks/{notebook_id}/forge/artifacts/{kind}/{artifact_id}/folders", response_model=list[str],
              dependencies=[Depends(verify_workspace_action)])
def api_update_forge_artifact_folders(
    notebook_id: str, kind: ForgeArtifactKind, artifact_id: str, payload: ArtifactFolderUpdate,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[str]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return update_artifact_folders(conn, notebook_id, kind, artifact_id, payload)


@router.get(
    "/notebooks/{notebook_id}/forge/jobs",
    response_model=list[ForgeJobResponse],
)
def api_list_forge_jobs(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
    jobs: ForgeJobManager = Depends(get_forge_job_manager),
) -> list[ForgeJobResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
    return jobs.list_jobs(notebook_id)


@router.post(
    "/notebooks/{notebook_id}/forge/jobs",
    response_model=ForgeJobResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_start_forge_job(
    notebook_id: str,
    payload: ForgeJobCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    manager: WorkspaceManager = Depends(get_workspace_manager),
    jobs: ForgeJobManager = Depends(get_forge_job_manager),
) -> ForgeJobResponse:
    return jobs.start_job(
        manager,
        notebook_id,
        payload,
        client_request_id=payload.client_request_id or idempotency_key,
    )


@router.post(
    "/notebooks/{notebook_id}/forge/jobs/{job_id}/cancel",
    response_model=ForgeJobResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_cancel_forge_job(
    notebook_id: str,
    job_id: str,
    store: WorkspaceStore = Depends(get_workspace),
    jobs: ForgeJobManager = Depends(get_forge_job_manager),
) -> ForgeJobResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
    return jobs.cancel_job(notebook_id, job_id)


@router.delete(
    "/notebooks/{notebook_id}/forge/jobs/{job_id}",
    dependencies=[Depends(verify_workspace_action)],
)
async def api_dismiss_forge_job(
    notebook_id: str,
    job_id: str,
    store: WorkspaceStore = Depends(get_workspace),
    jobs: ForgeJobManager = Depends(get_forge_job_manager),
) -> dict[str, bool]:
    def validate():
        with store.transaction(write=False) as conn:
            _ensure_notebook_exists(conn, notebook_id)

    # Task cancellation must still run on the owning event loop.
    await asyncio.to_thread(validate)
    return {"dismissed": jobs.dismiss_job(notebook_id, job_id)}


@router.get(
    "/notebooks/{notebook_id}/forge/batch-scope-suggestions",
    response_model=ForgeBatchScopeSuggestionsResponse,
)
def api_get_forge_batch_scope_suggestions(
    notebook_id: str,
    source_ids: list[str] | None = Query(default=None),
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeBatchScopeSuggestionsResponse:
    parsed_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw in source_ids or []:
        for part in str(raw).split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in seen_ids:
                seen_ids.add(cleaned)
                parsed_ids.append(cleaned)
                if len(parsed_ids) > MAX_SCOPE_SUGGESTION_SOURCE_IDS:
                    raise WorkspaceError(
                        422,
                        "invalid_input",
                        f"source_ids 最多支持 {MAX_SCOPE_SUGGESTION_SOURCE_IDS} 项。",
                    )
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return get_batch_scope_suggestions(
            conn,
            notebook_id,
            source_ids=parsed_ids if source_ids is not None else None,
        )


@router.get(
    "/notebooks/{notebook_id}/forge/batches",
    response_model=list[ForgeBatchJobResponse],
)
def api_list_forge_batches(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
    batches: ForgeBatchManager = Depends(get_forge_batch_manager),
) -> list[ForgeBatchJobResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
    return batches.list_batches(store, notebook_id)


@router.post(
    "/notebooks/{notebook_id}/forge/batches",
    status_code=201,
    response_model=ForgeBatchJobResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_forge_batch(
    notebook_id: str,
    payload: ForgeBatchCreateRequest,
    manager: WorkspaceManager = Depends(get_workspace_manager),
    batches: ForgeBatchManager = Depends(get_forge_batch_manager),
) -> ForgeBatchJobResponse:
    return batches.create_batch(manager, notebook_id, payload)


@router.get(
    "/notebooks/{notebook_id}/forge/batches/{batch_id}",
    response_model=ForgeBatchJobResponse,
)
def api_get_forge_batch(
    notebook_id: str,
    batch_id: str,
    preview_retry: bool = False,
    item_id: str | None = Query(default=None, min_length=1, max_length=100),
    store: WorkspaceStore = Depends(get_workspace),
    batches: ForgeBatchManager = Depends(get_forge_batch_manager),
) -> ForgeBatchJobResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
    return batches.get_batch(store, notebook_id, batch_id, preview_retry=preview_retry, item_id=item_id)


@router.post(
    "/notebooks/{notebook_id}/forge/batches/{batch_id}/cancel",
    response_model=ForgeBatchJobResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_cancel_forge_batch(
    notebook_id: str,
    batch_id: str,
    store: WorkspaceStore = Depends(get_workspace),
    batches: ForgeBatchManager = Depends(get_forge_batch_manager),
) -> ForgeBatchJobResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
    return batches.cancel_batch(store, notebook_id, batch_id)


@router.post(
    "/notebooks/{notebook_id}/forge/batches/{batch_id}/retry",
    response_model=ForgeBatchJobResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_retry_forge_batch(
    notebook_id: str,
    batch_id: str,
    payload: ForgeBatchRetryRequest | None = None,
    manager: WorkspaceManager = Depends(get_workspace_manager),
    batches: ForgeBatchManager = Depends(get_forge_batch_manager),
) -> ForgeBatchJobResponse:
    item_id = payload.item_id if payload is not None else None
    return batches.retry_batch(
        manager, notebook_id, batch_id, item_id=item_id, confirmation=payload.confirmation if payload else None,
    )


@router.get(
    "/notebooks/{notebook_id}/forge/summary",
    response_model=ForgeCourseSummaryResponse,
)
def get_forge_summary(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeCourseSummaryResponse:
    now_dt = datetime.now(timezone.utc)
    seven_days_ago = (now_dt - timedelta(days=7)).isoformat()
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        indexed_sources = int(
            conn.execute(
                "SELECT COUNT(*) FROM sources WHERE notebook_id = ? AND index_status = 'ready'",
                (notebook_id,),
            ).fetchone()[0]
        )
        all_cards, due_queue_rows, _, _, _ = compute_due_flashcards_snapshot(
            conn, notebook_id, now_dt=now_dt
        )
        due_flashcards = len(due_queue_rows)
        excluded_mistakes, tainted_attempts, regraded_correct = excluded_tainted_mistake_context(
            conn, notebook_id
        )
        active_mistake_rows = conn.execute(
            "SELECT id FROM forge_mistakes WHERE notebook_id = ? AND is_removed = 0 "
            "AND (saved_as_good = 0 OR wrong_count > wrong_count_offset)",
            (notebook_id,),
        ).fetchall()
        active_mistakes = sum(1 for r in active_mistake_rows if str(r["id"]) not in excluded_mistakes)
        attempt_rows_7d = conn.execute(
            """
            SELECT id, is_correct
            FROM forge_quiz_attempts
            WHERE notebook_id = ? AND created_at >= ?
            """,
            (notebook_id, seven_days_ago),
        ).fetchall()
        total_7d = 0
        correct_7d = 0
        for ar in attempt_rows_7d:
            aid = str(ar["id"])
            if aid in tainted_attempts:
                continue
            total_7d += 1
            if aid in regraded_correct or int(ar["is_correct"] or 0) == 1:
                correct_7d += 1
        accuracy_7d = round(correct_7d / total_7d, 4) if total_7d > 0 else None

        exam_papers_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_assets WHERE notebook_id = ? AND kind = 'exam_paper'",
                (notebook_id,),
            ).fetchone()[0]
        )
        reports_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_assets WHERE notebook_id = ? AND kind = 'report'",
                (notebook_id,),
            ).fetchone()[0]
        )
        mindmaps_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_assets WHERE notebook_id = ? AND kind = 'mindmap'",
                (notebook_id,),
            ).fetchone()[0]
        )
        bookmarks_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_bookmarks WHERE notebook_id = ?",
                (notebook_id,),
            ).fetchone()[0]
        )
        quiz_count = int(conn.execute(
            "SELECT COUNT(*) FROM forge_quiz_sessions WHERE notebook_id = ?", (notebook_id,),
        ).fetchone()[0])
        html_artifacts_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_html_artifacts WHERE notebook_id = ?",
                (notebook_id,),
            ).fetchone()[0]
        )
        presentations_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_presentations WHERE notebook_id = ?",
                (notebook_id,),
            ).fetchone()[0]
        )
        audio_overviews_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_audio_overviews WHERE notebook_id = ?",
                (notebook_id,),
            ).fetchone()[0]
        )
        study_books_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM forge_books WHERE notebook_id = ?",
                (notebook_id,),
            ).fetchone()[0]
        )
    return ForgeCourseSummaryResponse(
        indexed_sources=indexed_sources,
        due_flashcards=due_flashcards,
        active_mistakes=active_mistakes,
        quiz_accuracy_7d=accuracy_7d,
        exam_papers_count=exam_papers_count,
        reports_count=reports_count,
        mindmaps_count=mindmaps_count,
        bookmarks_count=bookmarks_count,
        generated_count=(
            exam_papers_count
            + reports_count
            + mindmaps_count
            + quiz_count
            + html_artifacts_count
            + presentations_count
            + audio_overviews_count
            + study_books_count
            + int(bool(all_cards))
        ),
    )


@router.get(
    "/notebooks/{notebook_id}/forge/exams",
    response_model=list[ForgeAssetResponse],
)
def api_list_exams(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[ForgeAssetResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_forge_assets(conn, notebook_id, kind="exam_paper")


@router.get("/notebooks/{notebook_id}/forge/exam-references")
def api_exam_references(
    notebook_id: str, store: WorkspaceStore = Depends(get_workspace),
) -> list[str]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return indexed_exam_references(conn, notebook_id)


@router.post(
    "/notebooks/{notebook_id}/forge/evidence-coverage",
    response_model=ForgeEvidenceCoverageResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
def api_estimate_forge_evidence_coverage(
    notebook_id: str,
    payload: ForgeEvidenceCoverageRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeEvidenceCoverageResponse:
    """Fast read-only preview of grounding coverage & truncation without calling any LLM."""
    base_chunks, base_chars = FORGE_TOOL_GROUNDING_DEFAULTS.get(payload.tool_kind, (16, 7500))
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        target = None
        model_label = ""
        model_warning = ""
        try:
            target = resolve_forge_provider_runtime(
                conn,
                provider_kind=payload.provider_kind,
                provider_id=payload.provider_id,
                recipient_revision=payload.recipient_revision,
                model=payload.model,
                reasoning_effort=payload.reasoning_effort,
                prefer_fast=payload.tool_kind in ("audio_overview", "interactive_html"),
            )
            model_label = target.display_label or target.model_id or ""
        except WorkspaceError as exc:
            model_warning = exc.message
            target = None
        budget = resolve_target_grounding_budget(
            target,
            base_chunks,
            base_chars,
            tool_kind=payload.tool_kind,
            budget_tier=payload.budget_tier if payload.tool_kind in SELECTION_TOOLS else None,
            follow_source=payload.follow_source,
        )
        effective_source_ids = (
            [] if (payload.allow_free_generation and payload.source_ids is None) else payload.source_ids
        )
        bundle = collect_course_evidence(
            conn,
            notebook_id,
            source_ids=effective_source_ids,
            conversation_ids=payload.conversation_ids,
            allow_empty_evidence=payload.allow_free_generation,
            budget=budget,
            grounding_strategy=payload.grounding_strategy if payload.tool_kind in SELECTION_TOOLS else None,
            required_source_ids=payload.required_source_ids if payload.tool_kind in SELECTION_TOOLS else None,
            follow_source=payload.follow_source,
            query_hint=(payload.ranking_hint.strip() if payload.tool_kind in SELECTION_TOOLS else "")
                       or payload.query_hint.strip() or None,
            coverage_hint=payload.query_hint.strip(),
            scope_hint=payload.query_hint.strip(),
            exam_selection=payload.tool_kind == "exam_paper",
            cached_embeddings_only=True,
        )
    summary = bundle.coverage_summary()
    return ForgeEvidenceCoverageResponse(
        scope_source_count=summary["scope_source_count"], scope_available_chars=summary["scope_available_chars"],
        scope_mode=bundle.scope_mode, scope_note=bundle.scope_note, parse_warnings=bundle.parse_warnings,
        budget_tokens=budget.token_limit, budget_note=budget.budget_note, budget_tier=budget.budget_tier,
        estimated_evidence_tokens=(0 if not bundle.chunks and not bundle.conversation_excerpts else
            (budget.counter.count if budget.counter else estimate_text_tokens)(bundle.render_prompt_context())),
        model_warning=model_warning,
        chapter_gaps=bundle.chapter_gaps,
        source_count=int(summary["source_count"]),
        total_available_chars=int(summary["total_available_chars"]),
        included_chars=int(summary["included_chars"]),
        total_available_chunks=int(summary["total_available_chunks"]),
        included_chunks=int(summary["included_chunks"]),
        budget_chars=int(summary["budget_chars"]),
        budget_chunks=int(summary["budget_chunks"]),
        model_context_window=summary["model_context_window"],
        model_label=model_label,
        coverage_ratio=float(summary["coverage_ratio"]),
        truncated=bool(summary["truncated"]),
        pairing_active=bool(summary["pairing_active"]),
        per_source_coverage=[SourceCoverageItem(**item) for item in summary["per_source_coverage"]],
    )


@router.post(
    "/notebooks/{notebook_id}/forge/exams/blueprint",
    response_model=ExamBlueprint,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_preview_exam_blueprint(
    notebook_id: str,
    payload: ExamPaperCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PropositionBlueprint:
    return await preview_exam_blueprint(store, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/exams",
    response_model=ForgeAssetResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_exam(
    request: Request,
    notebook_id: str,
    payload: ExamPaperCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeAssetResponse:
    return await _generate_connected(request, payload, lambda: create_exam_paper(store, notebook_id, payload))


@router.get(
    "/notebooks/{notebook_id}/forge/exams/{asset_id}",
    response_model=ForgeAssetResponse,
)
def api_get_exam(
    notebook_id: str,
    asset_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeAssetResponse:
    with store.transaction(write=False) as conn:
        return get_forge_asset(conn, notebook_id, asset_id)


@router.get("/notebooks/{notebook_id}/forge/exams/{asset_id}/student-content")
def api_exam_student_content(
    notebook_id: str,
    asset_id: str,
    revision: int | None = Query(default=None, ge=1),
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, str]:
    from .typst_compiler import exam_student_markdown

    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        asset = get_exam_paper_asset(conn, notebook_id, asset_id)
    if revision is not None and revision != asset.revision:
        raise WorkspaceError(409, "forge_revision_conflict", "试卷已有新版，请刷新后重新打开。")
    answer_mode = str(asset.config.get("answer_mode") or "blank_plus_key")
    return {"content_markdown": exam_student_markdown(asset.content_markdown, answer_mode=answer_mode)}


@router.get("/notebooks/{notebook_id}/forge/exams/{asset_id}/pdf")
def api_export_exam_pdf(
    notebook_id: str,
    asset_id: str,
    request: Request,
    mode: Literal["auto", "student", "teacher"] = Query(default="auto"),
    smart_whitespace: ExamSmartWhitespace | None = Query(default=None),
    download: bool = Query(default=True),
    preview_mode: str | None = Header(default=None, alias="X-ExamNotebook-Preview"),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        asset = get_exam_paper_asset(conn, notebook_id, asset_id)
    # Run Typst compilation outside the SQLite read transaction (with LRU caching)
    pdf_bytes, filename, fallback_stage = compile_exam_paper_asset_pdf(
        asset, mode=mode, smart_whitespace=smart_whitespace
    )
    if (preview_mode or "").strip().lower() == "canvas":
        return Response(
            content=pdf_bytes,
            media_type="application/vnd.examnotebook.canvas-stream",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "X-ExamNotebook-Preview": "canvas",
                "X-Forge-Pdf-Engine": "typst",
                "X-Forge-Pdf-Fallback": fallback_stage,
            },
        )
    disposition_type = "attachment" if download else "inline"
    encoded_name = quote(filename, safe="")
    headers = {
        "Content-Disposition": f'{disposition_type}; filename="exam_paper.pdf"; filename*=UTF-8\'\'{encoded_name}',
        "X-Forge-Pdf-Engine": "typst",
        "X-Forge-Pdf-Fallback": fallback_stage,
    }
    if download:
        _archive_download(request, store, asset, f"{mode}-{smart_whitespace or 'default'}", pdf_bytes, headers)
    return Response(content=pdf_bytes, media_type="application/pdf", headers=headers)


def _archive_download(request: Request, store, asset, variant: str, data: bytes, headers: dict) -> None:
    if request.url.hostname not in {"127.0.0.1", "localhost"}:
        return
    if request.headers.get("sec-fetch-site") != "same-origin":
        try:
            verify_workspace_action(request)
        except WorkspaceError:
            return
    try:
        archive_forge_pdf(store, asset, variant, data)
        headers["X-ExamNotebook-Archive"] = "saved"
    except (WorkspaceError, OSError, ValueError):
        headers["X-ExamNotebook-Archive"] = "failed"


@router.get("/notebooks/{notebook_id}/forge/exams/{asset_id}/preview-stream")
def api_preview_exam_canvas_stream(
    notebook_id: str,
    asset_id: str,
    mode: Literal["auto", "student", "teacher"] = Query(default="auto"),
    smart_whitespace: ExamSmartWhitespace | None = Query(default=None),
    revision: int | None = Query(default=None, ge=1),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """IDM-safe canvas stream endpoint for inline PDF.js preview (no `.pdf` path suffix or MIME)."""
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        asset = get_exam_paper_asset(conn, notebook_id, asset_id)
    if revision is not None and asset.revision != revision:
        raise WorkspaceError(409, "forge_revision_conflict", "试卷已有新版，请刷新预览。")
    pdf_bytes, _filename, fallback_stage = compile_exam_paper_asset_pdf(
        asset, mode=mode, smart_whitespace=smart_whitespace
    )
    return Response(
        content=pdf_bytes,
        media_type="application/vnd.examnotebook.canvas-stream",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-ExamNotebook-Preview": "canvas",
            "X-Forge-Pdf-Engine": "typst",
            "X-Forge-Pdf-Fallback": fallback_stage,
        },
    )


@router.get("/notebooks/{notebook_id}/forge/exams/{asset_id}/questions")
def api_list_exam_questions(
    notebook_id: str,
    asset_id: str,
    revision: int = Query(ge=1),
    mode: Literal["auto", "student", "teacher"] = Query(default="student"),
    smart_whitespace: ExamSmartWhitespace | None = Query(default=None),
    sheet: bool = Query(default=False),
    store: WorkspaceStore = Depends(get_workspace),
):
    asset = require_exam_revision(store, notebook_id, asset_id, revision)
    return list_exam_pdf_questions(asset, mode, smart_whitespace, sheet=sheet)


@router.post("/notebooks/{notebook_id}/forge/mistakes/import-exam", dependencies=[Depends(verify_workspace_action)])
def api_import_exam_mistakes(
    notebook_id: str,
    payload: ExamQuestionSelection,
    store: WorkspaceStore = Depends(get_workspace),
):
    return import_exam_mistakes(store, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/exams/{asset_id}/refine",
    response_model=ForgeAssetResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_refine_exam(
    notebook_id: str,
    asset_id: str,
    payload: ExamPaperRefineRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeAssetResponse:
    return await refine_exam_paper(store, notebook_id, asset_id, payload)


@router.delete(
    "/notebooks/{notebook_id}/forge/exams/{asset_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_exam(
    notebook_id: str,
    asset_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        delete_forge_asset(conn, notebook_id, asset_id)
    return {"deleted": True}


# ---------- Stage 2: Interactive Quiz & Mistake Book ----------


@router.get(
    "/notebooks/{notebook_id}/forge/quizzes",
    response_model=list[QuizSessionResponse],
)
def api_list_quizzes(
    notebook_id: str,
    target_id: str | None = Query(default=None, max_length=100),
    store: WorkspaceStore = Depends(get_workspace),
) -> list[QuizSessionResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_quiz_sessions(conn, notebook_id, target_id)


@router.post(
    "/notebooks/{notebook_id}/forge/quizzes/blueprint",
    response_model=PropositionBlueprint,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_preview_quiz_blueprint(
    notebook_id: str,
    payload: QuizCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PropositionBlueprint:
    return await preview_quiz_blueprint(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/exams/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_exam_outline(notebook_id: str, payload: ExamPaperCreateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/exams/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_exam_outline(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload, "exam_paper")


@router.post("/notebooks/{notebook_id}/forge/html-artifacts/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_interactive_html_outline(notebook_id: str, payload: InteractiveHtmlCreateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/html-artifacts/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_interactive_html_outline(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload, "interactive_html")


@router.post("/notebooks/{notebook_id}/forge/presentations/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_presentation_selection(notebook_id: str, payload: PresentationCreateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/presentations/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_presentation_selection(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload, "presentation")


@router.post("/notebooks/{notebook_id}/forge/audio-overviews/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_audio_overview_outline(notebook_id: str, payload: AudioOverviewCreateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/audio-overviews/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_audio_overview_outline(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload, "audio_overview")


@router.post("/notebooks/{notebook_id}/forge/reports/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_report_outline(notebook_id: str, payload: ReportCreateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/reports/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_report_outline(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload, "report")


@router.post("/notebooks/{notebook_id}/forge/mindmaps/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_mindmap_outline(notebook_id: str, payload: MindMapCreateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/mindmaps/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_mindmap_outline(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload, "mindmap")


@router.post("/notebooks/{notebook_id}/forge/flashcards/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_flashcards_outline(notebook_id: str, payload: FlashcardGenerateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/flashcards/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_flashcards_outline(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload, "flashcards")


@router.post("/notebooks/{notebook_id}/forge/quizzes/outline-preview",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def preview_quiz_outline(notebook_id: str, payload: QuizCreateRequest,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import preview
    return preview(store, notebook_id, payload)


@router.post("/notebooks/{notebook_id}/forge/quizzes/outline-confirm",
             dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)])
async def confirm_quiz_outline(notebook_id: str, payload: QuizOutlineConfirm,
                               store: WorkspaceStore = Depends(get_workspace)):
    from .outline_router import confirm
    return confirm(store, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/quizzes",
    response_model=QuizSessionResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_quiz(
    request: Request,
    notebook_id: str,
    payload: QuizCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> QuizSessionResponse:
    return await _generate_connected(request, payload, lambda: create_quiz_session(store, notebook_id, payload))


async def _generate_connected(request, payload, generate):
    if payload.grounding_strategy != "llm_outline":
        return await generate()
    # Direct requests have no job handle. Cancel the same coroutine that owns
    # the upstream stream, including the window between routing and generation.
    owner = asyncio.current_task()

    async def watch_disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass
        owner.cancel()

    watcher = asyncio.create_task(watch_disconnect())
    try:
        return await generate()
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


@router.post(
    "/notebooks/{notebook_id}/forge/quizzes/{session_id}/reference",
    response_model=QuizSessionResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_quiz_reference(
    notebook_id: str,
    session_id: str,
    payload: QuizReferenceRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> QuizSessionResponse:
    with store.transaction(write=True) as conn:
        return reveal_reference(conn, notebook_id, session_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/quizzes/{session_id}/answer",
    response_model=QuizGradeResultResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_answer_quiz(
    notebook_id: str,
    session_id: str,
    payload: QuizAnswerRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> QuizGradeResultResponse:
    with store.transaction(write=True) as conn:
        return answer_quiz_question(conn, notebook_id, session_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/quizzes/{session_id}/collect",
    response_model=MistakeResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_collect_quiz_question(
    notebook_id: str,
    session_id: str,
    payload: QuizCollectRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> MistakeResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return collect_quiz_question(conn, notebook_id, session_id, payload.question_index)


@router.post(
    "/notebooks/{notebook_id}/forge/quizzes/{session_id}/submit",
    response_model=QuizSessionResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_submit_mock_quiz(
    notebook_id: str,
    session_id: str,
    payload: QuizBatchSubmitRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> QuizSessionResponse:
    with store.transaction(write=True) as conn:
        return submit_mock_quiz(conn, notebook_id, session_id, payload)


@router.delete(
    "/notebooks/{notebook_id}/forge/quizzes/{session_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_quiz(
    notebook_id: str,
    session_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        delete_quiz_session(conn, notebook_id, session_id)
    return {"deleted": True}


@router.get(
    "/notebooks/{notebook_id}/forge/mistakes",
    response_model=list[MistakeResponse],
)
def api_list_mistakes(
    notebook_id: str,
    include_removed: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[MistakeResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_mistakes(conn, notebook_id, include_removed=include_removed)


@router.post(
    "/notebooks/{notebook_id}/forge/mistakes/browse",
    response_model=MistakePage,
    dependencies=[Depends(verify_workspace_action)],
)
def api_browse_mistakes(
    notebook_id: str,
    payload: MistakeBrowseRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> MistakePage:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return browse_mistakes(conn, notebook_id, payload)


@router.get("/notebooks/{notebook_id}/forge/mistakes/tag-history")
def api_mistake_tag_history(
    notebook_id: str,
    search: str = Query(default="", max_length=30),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    store: WorkspaceStore = Depends(get_workspace),
) -> dict:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        rows = conn.execute(
            """SELECT tag FROM forge_mistake_tag_history
               WHERE notebook_id = ? AND instr(lower(tag), lower(?)) > 0
               ORDER BY used_order DESC LIMIT ? OFFSET ?""",
            (notebook_id, search.strip(), limit + 1, offset),
        ).fetchall()
    return {"tags": [row["tag"] for row in rows[:limit]], "has_more": len(rows) > limit}


@router.post(
    "/notebooks/{notebook_id}/forge/mistakes/extract-from-turn",
    response_model=ExtractMistakesFromTurnResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_extract_mistakes_from_turn(
    notebook_id: str,
    payload: ExtractMistakesFromTurnRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ExtractMistakesFromTurnResponse:
    return await extract_mistakes_from_chat_turn(store, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/mistakes/save-from-chat",
    response_model=SaveChatMistakesResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
def api_save_mistakes_from_chat(
    notebook_id: str,
    payload: SaveChatMistakesRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> SaveChatMistakesResponse:
    return save_extracted_chat_mistakes(store, notebook_id, payload)


@router.get("/notebooks/{notebook_id}/forge/mistakes/{mistake_id}/images/{image_id}")
def api_get_mistake_image(
    notebook_id: str,
    mistake_id: str,
    image_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    blob, mime = get_mistake_image_blob(store, notebook_id, mistake_id, image_id)
    return Response(
        blob,
        media_type=mime,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.patch(
    "/notebooks/{notebook_id}/forge/mistakes/{mistake_id}",
    response_model=MistakeResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_mistake(
    notebook_id: str,
    mistake_id: str,
    payload: MistakeUpdateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> MistakeResponse:
    with store.transaction(write=True) as conn:
        return update_mistake(conn, notebook_id, mistake_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/mistakes/{mistake_id}/remove",
    response_model=MistakeResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_remove_mistake(
    notebook_id: str,
    mistake_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> MistakeResponse:
    with store.transaction(write=True) as conn:
        return set_mistake_removed(conn, notebook_id, mistake_id, removed=True)


@router.post(
    "/notebooks/{notebook_id}/forge/mistakes/{mistake_id}/restore",
    response_model=MistakeResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_restore_mistake(
    notebook_id: str,
    mistake_id: str,
    payload: MistakeRestoreRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> MistakeResponse:
    with store.transaction(write=True) as conn:
        return set_mistake_removed(
            conn, notebook_id, mistake_id, removed=False, expected_removed_at=payload.expected_removed_at,
        )


# ---------- Stage 2: FSRS Flashcards ----------


@router.get(
    "/notebooks/{notebook_id}/forge/flashcards",
    response_model=FlashcardDeckResponse,
)
def api_get_flashcards(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> FlashcardDeckResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return get_flashcard_deck(conn, notebook_id)


@router.post(
    "/notebooks/{notebook_id}/forge/flashcards/plan",
    response_model=FlashcardDeckResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_flashcard_plan(
    notebook_id: str,
    payload: FlashcardPlanRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> FlashcardDeckResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return update_flashcard_plan(conn, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/flashcards",
    response_model=FlashcardResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_create_flashcard(
    notebook_id: str,
    payload: FlashcardCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> FlashcardResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return create_flashcard(conn, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/flashcards/generate",
    response_model=list[FlashcardResponse],
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_generate_flashcards(
    request: Request,
    notebook_id: str,
    payload: FlashcardGenerateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[FlashcardResponse]:
    return await _generate_connected(request, payload, lambda: generate_flashcards_batch(store, notebook_id, payload))


@router.patch(
    "/notebooks/{notebook_id}/forge/flashcards/{card_id}",
    response_model=FlashcardResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_flashcard(
    notebook_id: str,
    card_id: str,
    payload: FlashcardUpdateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> FlashcardResponse:
    with store.transaction(write=True) as conn:
        return update_flashcard(conn, notebook_id, card_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/flashcards/{card_id}/review",
    response_model=FlashcardResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_review_flashcard(
    notebook_id: str,
    card_id: str,
    payload: FlashcardReviewRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> FlashcardResponse:
    with store.transaction(write=True) as conn:
        return review_flashcard(conn, notebook_id, card_id, payload)


@router.delete(
    "/notebooks/{notebook_id}/forge/flashcards/{card_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_flashcard(
    notebook_id: str,
    card_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        delete_flashcard(conn, notebook_id, card_id)
    return {"deleted": True}


# ---------- Stage 3: Curated Reports, Mind Maps & Bookmarks ----------


@router.get(
    "/notebooks/{notebook_id}/forge/reports",
    response_model=list[ForgeAssetResponse],
)
def api_list_reports(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[ForgeAssetResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_forge_assets(conn, notebook_id, kind="report")


@router.post(
    "/notebooks/{notebook_id}/forge/reports",
    response_model=ForgeAssetResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_report(
    request: Request,
    notebook_id: str,
    payload: ReportCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeAssetResponse:
    if not payload.client_request_id and idempotency_key:
        payload = payload.model_copy(update={"client_request_id": idempotency_key})
    return await _generate_connected(request, payload, lambda: create_report(store, notebook_id, payload))


@router.post(
    "/notebooks/{notebook_id}/forge/reports/{asset_id}/refine",
    response_model=ForgeAssetResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_refine_report(
    notebook_id: str,
    asset_id: str,
    payload: ReportRefineRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeAssetResponse:
    return await refine_report(store, notebook_id, asset_id, payload)


@router.delete(
    "/notebooks/{notebook_id}/forge/reports/{asset_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_report(
    notebook_id: str,
    asset_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        delete_forge_asset(conn, notebook_id, asset_id)
    return {"deleted": True}


@router.get("/notebooks/{notebook_id}/forge/reports/{asset_id}/export")
def api_export_report(
    notebook_id: str,
    asset_id: str,
    request: Request,
    format: Literal["md", "pdf"],
    revision: int | None = Query(default=None, ge=1),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        report = get_forge_asset(conn, notebook_id, asset_id)
        if report.kind != "report":
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的精选报告。")
        if revision is not None and report.revision != revision:
            raise WorkspaceError(409, "forge_revision_changed", "报告已更新，请刷新后重新下载。")
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", report.title).strip(" .")[:96] or "report"
    filename = quote(f"{title} - v{report.revision}.{format}", safe="")
    headers = {
        "Content-Disposition": f"attachment; filename=\"report.{format}\"; filename*=UTF-8''{filename}",
    }
    if format == "md":
        return Response(report.content_markdown, media_type="text/markdown", headers=headers)
    pdf, math_fallback = compile_report_pdf(report.title, report.content_markdown)
    headers.update({"X-Forge-Pdf-Engine": "typst", "X-Forge-Pdf-Fallback": "plain-math" if math_fallback else "none"})
    _archive_download(request, store, report, "report", pdf, headers)
    return Response(pdf, media_type="application/pdf", headers=headers)


@router.get(
    "/notebooks/{notebook_id}/forge/mindmaps",
    response_model=list[ForgeAssetResponse],
)
def api_list_mindmaps(
    notebook_id: str,
    asset_id: str | None = None,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[ForgeAssetResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_forge_assets(conn, notebook_id, kind="mindmap", asset_id=asset_id)


@router.post(
    "/notebooks/{notebook_id}/forge/mindmaps",
    response_model=ForgeAssetResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_mindmap(
    request: Request,
    notebook_id: str,
    payload: MindMapCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeAssetResponse:
    return await _generate_connected(request, payload, lambda: create_mindmap(store, notebook_id, payload))


@router.post(
    "/notebooks/{notebook_id}/forge/mindmaps/{asset_id}/refine",
    response_model=ForgeAssetResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_refine_mindmap(
    notebook_id: str,
    asset_id: str,
    payload: MindMapRefineRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ForgeAssetResponse:
    return await refine_mindmap(store, notebook_id, asset_id, payload)


@router.delete(
    "/notebooks/{notebook_id}/forge/mindmaps/{asset_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_mindmap(
    notebook_id: str,
    asset_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        delete_forge_asset(conn, notebook_id, asset_id)
    return {"deleted": True}


@router.get(
    "/notebooks/{notebook_id}/forge/bookmarks",
    response_model=list[BookmarkResponse],
)
def api_list_bookmarks(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[BookmarkResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_bookmarks(conn, notebook_id)


@router.post(
    "/notebooks/{notebook_id}/forge/bookmarks",
    response_model=BookmarkResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_create_bookmark(
    notebook_id: str,
    payload: BookmarkCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookmarkResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return create_bookmark(conn, notebook_id, payload)


@router.delete(
    "/notebooks/{notebook_id}/forge/bookmarks/{bookmark_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_bookmark(
    notebook_id: str,
    bookmark_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        delete_bookmark(conn, notebook_id, bookmark_id)
    return {"deleted": True}


# ---------- Stage 4: Pandas Learning Analytics ----------


@router.get("/notebooks/{notebook_id}/forge/analytics")
def api_get_analytics(
    notebook_id: str,
    days: int = 14,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict:
    safe_days = max(1, min(90, int(days)))
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return compute_course_analytics(conn, notebook_id, days=safe_days)


# ---------- V2-6a: Forge Interactive HTML Artifacts ----------


@router.get(
    "/notebooks/{notebook_id}/forge/html-artifacts",
    response_model=list[InteractiveHtmlArtifactResponse],
)
def api_list_html_artifacts(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[InteractiveHtmlArtifactResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_interactive_html_artifacts(conn, notebook_id)


@router.post(
    "/notebooks/{notebook_id}/forge/html-artifacts",
    response_model=InteractiveHtmlArtifactResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_html_artifact(
    request: Request,
    notebook_id: str,
    payload: InteractiveHtmlCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> InteractiveHtmlArtifactResponse:
    return await _generate_connected(request, payload, lambda: create_interactive_html_artifact(store, notebook_id, payload))


@router.get(
    "/notebooks/{notebook_id}/forge/html-artifacts/{artifact_id}",
    response_model=InteractiveHtmlArtifactResponse,
)
def api_get_html_artifact(
    notebook_id: str,
    artifact_id: str,
    revision: int | None = Query(default=None, ge=1),
    theme: Literal["light", "dark"] = Query(default="light"),
    store: WorkspaceStore = Depends(get_workspace),
) -> InteractiveHtmlArtifactResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return get_interactive_html_artifact(
            conn, notebook_id, artifact_id, revision=revision, theme=theme
        )


@router.post(
    "/notebooks/{notebook_id}/forge/html-artifacts/{artifact_id}/refine",
    response_model=InteractiveHtmlArtifactResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_refine_html_artifact(
    notebook_id: str,
    artifact_id: str,
    payload: InteractiveHtmlRefineRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> InteractiveHtmlArtifactResponse:
    return await refine_interactive_html_artifact(store, notebook_id, artifact_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/html-artifacts/{artifact_id}/restore",
    response_model=InteractiveHtmlArtifactResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_restore_html_artifact(
    notebook_id: str,
    artifact_id: str,
    payload: InteractiveHtmlRestoreRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> InteractiveHtmlArtifactResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return restore_interactive_html_version(conn, notebook_id, artifact_id, payload.revision)


@router.post(
    "/notebooks/{notebook_id}/forge/html-artifacts/{artifact_id}/verify",
    response_model=InteractiveHtmlArtifactResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_verify_html_artifact(
    notebook_id: str,
    artifact_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> InteractiveHtmlArtifactResponse:
    return await reverify_interactive_html_artifact(store, notebook_id, artifact_id)


@router.get("/notebooks/{notebook_id}/forge/html-artifacts/{artifact_id}/preview")
def api_preview_html_artifact(
    notebook_id: str,
    artifact_id: str,
    revision: int | None = Query(default=None, ge=1),
    theme: Literal["light", "dark"] = Query(default="light"),
    store: WorkspaceStore = Depends(get_workspace),
) -> HTMLResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        _title, html_doc = export_interactive_html_bundle(
            conn, notebook_id, artifact_id, revision=revision, mode="preview", theme=theme
        )
    return HTMLResponse(
        content=html_doc,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/notebooks/{notebook_id}/forge/html-artifacts/{artifact_id}/export")
def api_export_html_artifact(
    notebook_id: str,
    artifact_id: str,
    revision: int | None = Query(default=None, ge=1),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        title, html_doc = export_interactive_html_bundle(
            conn, notebook_id, artifact_id, revision=revision, mode="export"
        )
    safe_name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title).strip() or "interactive_page"
    rev_suffix = f"_v{revision}" if revision else ""
    encoded = quote(f"{safe_name}{rev_suffix}.html")
    return Response(
        content=html_doc.encode("utf-8"),
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"interactive_page.html\"; filename*=UTF-8''{encoded}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete(
    "/notebooks/{notebook_id}/forge/html-artifacts/{artifact_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_html_artifact(
    notebook_id: str,
    artifact_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        delete_interactive_html_artifact(conn, notebook_id, artifact_id)
    return {"deleted": True}


# ===========================================================================
# V2-6d: Teaching Presentations (PPT) & Audio Overviews / Podcasts
# ===========================================================================


@router.get("/notebooks/{notebook_id}/forge/presentations", response_model=list[PresentationResponse])
def api_list_presentations(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[PresentationResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_presentations(conn, notebook_id)


@router.get("/notebooks/{notebook_id}/forge/presentations/{pres_id}", response_model=PresentationResponse)
def api_get_presentation(
    notebook_id: str,
    pres_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return get_presentation(conn, notebook_id, pres_id)


@router.post(
    "/notebooks/{notebook_id}/forge/presentations/outline",
    response_model=PresentationOutlineResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_preview_presentation_outline(
    notebook_id: str,
    payload: PresentationCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationOutlineResponse:
    return await preview_presentation_outline(store, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/presentations",
    response_model=PresentationResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_presentation(
    request: Request,
    notebook_id: str,
    payload: PresentationCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationResponse:
    return await _generate_connected(request, payload, lambda: create_presentation(store, notebook_id, payload))


@router.post(
    "/notebooks/{notebook_id}/forge/presentations/{pres_id}/refine",
    response_model=PresentationResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_refine_presentation(
    notebook_id: str,
    pres_id: str,
    payload: PresentationRefineRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationResponse:
    return await refine_presentation(store, notebook_id, pres_id, payload)


@router.patch(
    "/notebooks/{notebook_id}/forge/presentations/{pres_id}/theme",
    response_model=PresentationResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_presentation_theme(
    notebook_id: str,
    pres_id: str,
    payload: PresentationThemeUpdateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return update_presentation_theme(conn, notebook_id, pres_id, payload.theme)


@router.patch(
    "/notebooks/{notebook_id}/forge/presentations/{pres_id}/outline",
    response_model=PresentationResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_presentation_outline(
    notebook_id: str,
    pres_id: str,
    payload: PresentationOutlineUpdateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return update_presentation_outline(conn, notebook_id, pres_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/presentations/{pres_id}/convert",
    response_model=PresentationResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_convert_presentation_outline(
    notebook_id: str,
    pres_id: str,
    payload: PresentationConvertRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationResponse:
    return await convert_outline_to_deck(store, notebook_id, pres_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/presentations/{pres_id}/slides/{slide_index}/visual/generate",
    response_model=PresentationResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_generate_presentation_slide_visual(
    notebook_id: str,
    pres_id: str,
    slide_index: int,
    payload: PresentationVisualGenerateRequest | None = None,
    store: WorkspaceStore = Depends(get_workspace),
) -> PresentationResponse:
    return await generate_presentation_slide_visual(store, notebook_id, pres_id, slide_index, payload)


@router.get("/notebooks/{notebook_id}/forge/presentations/{pres_id}/export")
def api_export_presentation(
    notebook_id: str,
    pres_id: str,
    format: Literal["pptx", "pdf", "md"] = Query(default="pptx"),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        pres = get_presentation(conn, notebook_id, pres_id)
    visual_pages: set[int] = set()
    if format == "md":
        data, filename = export_presentation_markdown(pres)
        media_type = "text/markdown; charset=utf-8"
        fallback_name = "presentation_outline.md"
    elif format == "pdf":
        data, filename = export_presentation_pdf(pres, visual_pages=visual_pages)
        media_type = "application/pdf"
        fallback_name = "presentation.pdf"
    else:
        data, filename = export_presentation_pptx(pres, visual_pages=visual_pages)
        media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        fallback_name = "presentation.pptx"
    encoded = quote(filename, safe="")
    headers = {
        "Content-Disposition": f'attachment; filename="{fallback_name}"; filename*=UTF-8\'\'{encoded}',
        "X-Content-Type-Options": "nosniff",
    }
    if format != "md":
        missing = [
            str(page)
            for page, slide in enumerate(pres.slides, 1)
            if slide.visual_kind != "none" and page not in visual_pages
        ]
        if missing:
            headers["X-Missing-Visual-Pages"] = ",".join(missing)
    return Response(content=data, media_type=media_type, headers=headers)


@router.delete(
    "/notebooks/{notebook_id}/forge/presentations/{pres_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_presentation(
    notebook_id: str,
    pres_id: str,
    base_revision: int | None = Query(default=None, ge=1),
    base_updated_at: str | None = Query(default=None, max_length=64),
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        delete_presentation(
            conn,
            notebook_id,
            pres_id,
            base_revision=base_revision,
            base_updated_at=base_updated_at,
        )
    return {"deleted": True}


@router.get("/forge/tts/options", response_model=TtsOptionsResponse)
def api_list_tts_options(
    refresh: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> TtsOptionsResponse:
    from ...cloud.policy import catalog_read
    catalog_read(refresh)
    with store.transaction(write=False) as conn:
        return list_selectable_tts_options(conn, fetch_remote=refresh)


@router.post(
    "/forge/tts/preview",
    dependencies=[Depends(verify_workspace_action)],
)
async def api_preview_tts_voice(
    payload: AudioPreviewTtsRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    runtime_cfg = None
    if payload.engine != "edge_tts":
        with store.transaction(write=False) as conn:
            runtime_cfg = resolve_selected_tts_provider(conn, payload.engine, payload.provider_id, payload.model_id)
    audio_bytes, from_cache = await synthesize_cached_preview(
        store.root,
        conn=None,
        engine=payload.engine,
        provider_id=payload.provider_id,
        model_id=payload.model_id,
        voice=payload.voice,
        speed=payload.speed,
        sample_text=payload.sample_text,
        runtime_cfg=runtime_cfg,
    )
    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-TTS-Preview-Cache": "hit" if from_cache else "miss",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/notebooks/{notebook_id}/forge/audio-overviews", response_model=list[AudioOverviewResponse])
def api_list_audio_overviews(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[AudioOverviewResponse]:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_audio_overviews(conn, notebook_id, store_root=store.root)


@router.get("/notebooks/{notebook_id}/forge/audio-overviews/{audio_id}", response_model=AudioOverviewResponse)
def api_get_audio_overview(
    notebook_id: str,
    audio_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> AudioOverviewResponse:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return get_audio_overview(conn, notebook_id, audio_id, store_root=store.root)


@router.post(
    "/notebooks/{notebook_id}/forge/audio-overviews/script",
    response_model=AudioScriptPreviewResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_preview_audio_script(
    notebook_id: str,
    payload: AudioOverviewCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> AudioScriptPreviewResponse:
    return await preview_audio_script(store, notebook_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/audio-overviews",
    response_model=AudioOverviewResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_audio_overview(
    request: Request,
    notebook_id: str,
    payload: AudioOverviewCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> AudioOverviewResponse:
    return await _generate_connected(request, payload, lambda: create_audio_overview(store, notebook_id, payload))


@router.get("/notebooks/{notebook_id}/forge/audio-overviews/{audio_id}/stream")
def api_stream_audio_overview(
    notebook_id: str,
    audio_id: str,
    download: bool = Query(default=False),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    data, mime, filename = get_audio_overview_bytes(store, notebook_id, audio_id)
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes",
    }
    if download:
        encoded = quote(filename, safe="")
        headers["Content-Disposition"] = f'attachment; filename="podcast.mp3"; filename*=UTF-8\'\'{encoded}'
    return Response(content=data, media_type=mime, headers=headers)


@router.delete(
    "/notebooks/{notebook_id}/forge/audio-overviews/{audio_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_audio_overview(
    notebook_id: str,
    audio_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    delete_audio_overview(store, notebook_id, audio_id)
    return {"deleted": True}


# ===========================================================================
# V2-6b Interactive Study Books (交互式精讲教材)
# ===========================================================================


@router.get(
    "/notebooks/{notebook_id}/forge/books",
    response_model=list[BookSummaryResponse],
)
def api_list_study_books(
    notebook_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[BookSummaryResponse]:
    recover_interrupted_study_books(store)
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return list_books(conn, notebook_id)


@router.get(
    "/notebooks/{notebook_id}/forge/books/{book_id}",
    response_model=BookDetailResponse,
)
def api_get_study_book(
    notebook_id: str,
    book_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    recover_interrupted_study_books(store)
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return get_book_detail(conn, notebook_id, book_id)


@router.post(
    "/notebooks/{notebook_id}/forge/books/outline",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
async def api_create_study_book_outline(
    notebook_id: str,
    payload: BookOutlineCreateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    return await create_book_outline(store, notebook_id, payload)


@router.patch(
    "/notebooks/{notebook_id}/forge/books/{book_id}/outline",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_study_book_outline(
    notebook_id: str,
    book_id: str,
    payload: BookOutlineUpdateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return update_book_outline(conn, notebook_id, book_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/outline/suggest-chapters",
    response_model=BookChapterGoalSuggestResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_suggest_study_book_chapter_goals(
    notebook_id: str,
    book_id: str,
    payload: BookChapterGoalSuggestRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookChapterGoalSuggestResponse:
    return await suggest_book_chapter_goals(store, notebook_id, book_id, payload)


@router.patch(
    "/notebooks/{notebook_id}/forge/books/{book_id}/config",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_study_book_config(
    notebook_id: str,
    book_id: str,
    payload: BookConfigUpdateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return update_book_config(conn, notebook_id, book_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/ask",
    response_model=BookCompanionAskResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_ask_study_book_companion(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    payload: BookCompanionAskRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookCompanionAskResponse:
    return await ask_book_companion(store, notebook_id, book_id, chapter_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/confirm",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_confirm_study_book_outline(
    notebook_id: str,
    book_id: str,
    payload: BookConfirmRequest | None = None,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    return await confirm_book_outline(store, notebook_id, book_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/material-budget",
    dependencies=[Depends(verify_workspace_action), Depends(_reject_scope_query)],
)
def api_book_material_budget(notebook_id: str, book_id: str, payload: BookChapterCompileRequest,
                             store: WorkspaceStore = Depends(get_workspace)):
    return preview_book_budget(store, notebook_id, book_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/preview",
    dependencies=[Depends(verify_workspace_action)],
)
async def api_preview_chapter(
    request: Request, response: Response, notebook_id: str, book_id: str, chapter_id: str,
    payload: PreviewRequest, store: WorkspaceStore = Depends(get_workspace),
):
    response.headers["Cache-Control"] = "no-store"
    return await preview_chapter(request, store, notebook_id, book_id, chapter_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/compile",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_compile_study_book_chapter(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    payload: BookChapterCompileRequest | None = None,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    return await compile_book_chapter(store, notebook_id, book_id, chapter_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/style-version",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_switch_study_book_chapter_style(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    payload: BookChapterStyleSwitchRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return switch_book_chapter_style(conn, notebook_id, book_id, chapter_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/compile-all",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_compile_all_study_book_chapters(
    notebook_id: str,
    book_id: str,
    payload: BookCompileAllRequest | None = None,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    return await compile_all_remaining_chapters(store, notebook_id, book_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/blocks/{block_id}/rewrite",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_rewrite_study_book_block(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
    payload: BookBlockRewriteRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    return await rewrite_book_block(store, notebook_id, book_id, chapter_id, block_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/blocks/{block_id}/widgets/{widget_id}/generate",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_generate_study_book_widget(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
    widget_id: str,
    payload: BookWidgetGenerateRequest | None = None,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    return await generate_book_block_widget(
        store, notebook_id, book_id, chapter_id, block_id, widget_id, payload
    )


@router.patch(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/blocks/{block_id}",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_study_book_block(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
    payload: BookBlockManualUpdateRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return update_book_block_manual(conn, notebook_id, book_id, chapter_id, block_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/looseleaf",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_add_study_book_looseleaf(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    payload: BookLooseleafAddRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return add_looseleaf_block(conn, notebook_id, book_id, chapter_id, payload)


@router.delete(
    "/notebooks/{notebook_id}/forge/books/{book_id}/chapters/{chapter_id}/blocks/{block_id}",
    response_model=BookDetailResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_study_book_block(
    notebook_id: str,
    book_id: str,
    chapter_id: str,
    block_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookDetailResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return delete_book_block(conn, notebook_id, book_id, chapter_id, block_id)


@router.patch(
    "/notebooks/{notebook_id}/forge/books/{book_id}/reader-state",
    response_model=BookReaderStateResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_patch_study_book_reader_state(
    notebook_id: str,
    book_id: str,
    payload: BookReaderStatePatchRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> BookReaderStateResponse:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return patch_book_reader_state(conn, notebook_id, book_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/blocks/{block_id}/save-mistake",
    dependencies=[Depends(verify_workspace_action)],
)
def api_save_study_book_mistake(
    notebook_id: str,
    book_id: str,
    block_id: str,
    payload: BookSaveMistakeRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, Any]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return save_book_quiz_to_mistake(conn, notebook_id, book_id, block_id, payload)


@router.post(
    "/notebooks/{notebook_id}/forge/books/{book_id}/blocks/{block_id}/save-flashcard",
    dependencies=[Depends(verify_workspace_action)],
)
def api_save_study_book_flashcard(
    notebook_id: str,
    book_id: str,
    block_id: str,
    payload: BookSaveFlashcardRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, Any]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        return save_book_card_to_flashcards(conn, notebook_id, book_id, block_id, payload)


@router.get("/notebooks/{notebook_id}/forge/books/{book_id}/export")
def api_export_study_book(
    notebook_id: str,
    book_id: str,
    format: Literal["md", "pdf"] = Query(default="md"),
    chapter_id: str | None = Query(default=None),
    style: Literal["standard", "theme", "mono"] = Query("standard"),
    accent: str = Query("#145c52", pattern=r"^#[0-9a-fA-F]{6}$"),
    paper: str = Query("#ffffff", pattern=r"^#[0-9a-fA-F]{6}$"),
    preview: bool = Query(False),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    with store.transaction(write=False) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        book = get_book_detail(conn, notebook_id, book_id)
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if preview and format != "pdf":
        raise WorkspaceError(422, "invalid_book_preview", "仅支持预览 PDF 讲义。")
    if format == "pdf":
        if preview and not any(
            c.status == "ready" and (chapter_id is None or c.id == chapter_id)
            and any(
                b.block_type != "looseleaf_ref" and any(
                    (isinstance(value, str) and value.strip()) or (isinstance(value, list) and value)
                    for value in b.content.values()
                )
                for b in c.blocks
            )
            for c in book.chapters
        ):
            raise WorkspaceError(404, "no_handout", "暂无可排版的教材正文。")
        diagnostics: dict[str, bool] = {}
        data, filename = export_book_pdf(
            book, chapter_id=chapter_id, style=HandoutStyle(style, accent, paper), diagnostics=diagnostics,
        )
        headers.update({"X-Book-Style": style, "X-Forge-Pdf-Fallback": "text" if diagnostics["fallback"] else "none"})
        if preview:
            headers["X-ExamNotebook-Preview"] = "canvas"
            return Response(content=data, media_type="application/vnd.examnotebook.canvas-stream", headers=headers)
        media_type = "application/pdf"
        fallback_name = "study_book.pdf"
    else:
        data, filename = export_book_markdown(book, chapter_id=chapter_id)
        media_type = "text/markdown; charset=utf-8"
        fallback_name = "study_book.md"
    encoded = quote(filename, safe="")
    return Response(
        content=data,
        media_type=media_type,
        headers={
            **headers,
            "Content-Disposition": f'attachment; filename="{fallback_name}"; filename*=UTF-8\'\'{encoded}',
        },
    )


@router.delete(
    "/notebooks/{notebook_id}/forge/books/{book_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_study_book(
    notebook_id: str,
    book_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, bool]:
    with store.transaction(write=True) as conn:
        _ensure_notebook_exists(conn, notebook_id)
        delete_book(conn, notebook_id, book_id)
    return {"deleted": True}
