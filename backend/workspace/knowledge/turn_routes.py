"""FastAPI routes for course Q&A turns (SSE streaming) and cooperative cancellation.

Coordinator integration in ``backend/app.py``:
1. Construct and store ``TurnService`` on ``app.state.turn_service`` inside ``lifespan``
   and close it on teardown:

   ```python
   from .workspace.knowledge.answer import validate_answer
   from .workspace.knowledge.index_store import load_current_chunks
   from .workspace.knowledge.provider import generate_answer
   from .workspace.knowledge.retrieval import retrieve
   from .workspace.knowledge.turn_routes import router as turn_router
   from .workspace.knowledge.turns import TurnService

   @asynccontextmanager
   async def lifespan(app: FastAPI):
       app.state.workspace = None
       app.state.workspace_error = None
       try:
           app.state.workspace = WorkspaceManager()
       except WorkspaceError as error:
           app.state.workspace_error = (error.status, error.code, error.message)
       app.state.turn_service = TurnService(
           app.state.workspace,
           load_current_chunks=load_current_chunks,
           retrieve=retrieve,
           generate_answer=generate_answer,
           validate_answer=validate_answer,
           provider_name="offline",
       )
       try:
           yield
       finally:
           await app.state.turn_service.aclose()
   ```

2. Mount the router alongside the existing workspace routers:

   ```python
   app.include_router(turn_router, prefix="/api/v1")
   ```
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from ..common import WorkspaceError, get_workspace, get_workspace_manager, verify_workspace_action
from ..db import WorkspaceManager, WorkspaceStore
from .context import (
    CompactRequest,
    CompactResponse,
    ContextUsageResponse,
    compact_conversation_context,
    compute_context_usage,
)
from .chat_attachments import (
    ChatAttachmentMeta,
    prepare_chat_attachment,
    store_chat_attachments,
    delete_chat_attachment,
    get_chat_attachment_blob,
    list_pending_attachments,
    save_chat_attachment_to_sources,
)
from .contracts import (
    MAX_CHAT_ATTACHMENTS_PER_TURN,
    KnowledgeProviderCapability,
    ModelCatalogResponse,
    RegenerateTurnInput,
    TurnInput,
)
from .provider import (
    get_model_catalog_response,
    is_responses_available,
    is_visual_review_available,
)
from .turns import (
    CancelTurnResponse,
    PreparedReplay,
    TurnService,
    format_sse_frame,
)

router = APIRouter(tags=["turns"])


class _TurnStreamingResponse(StreamingResponse):
    """StreamingResponse that ensures body_iterator closes and runs settle after disconnect."""

    def __init__(
        self,
        *args,
        on_cleanup: Callable[[], Awaitable[None]] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._on_cleanup = on_cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                with suppress(BaseException):
                    await aclose()
            if self._on_cleanup is not None:
                try:
                    await asyncio.shield(self._on_cleanup())
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass


def get_turn_service(request: Request) -> TurnService:
    """Resolve the configured ``TurnService`` instance from ``app.state.turn_service``."""
    service = getattr(request.app.state, "turn_service", None)
    if service is None:
        raise WorkspaceError(
            503, "turn_service_unavailable", "问答服务尚未初始化。"
        )
    return service


def _resolve_manager(request: Request, service: TurnService) -> WorkspaceManager:
    if service.workspace_manager is not None:
        return service.workspace_manager
    return get_workspace_manager(request)


async def _single_frame_stream(frame: str) -> AsyncIterator[str]:
    yield frame


@router.get(
    "/knowledge/provider",
    response_model=KnowledgeProviderCapability,
)
def get_knowledge_provider(request: Request) -> KnowledgeProviderCapability:
    """Report workspace provider defaults and Responses availability without model calls."""
    service = getattr(request.app.state, "turn_service", None)
    if service is not None:
        return service.get_provider_capability()
    responses_vision = is_visual_review_available()
    return KnowledgeProviderCapability(
        default_provider="offline",
        responses_available=is_responses_available(),
        visual_review_available=responses_vision,
        responses_visual_review_available=responses_vision,
    )


@router.get(
    "/knowledge/models",
    response_model=ModelCatalogResponse,
)
async def get_knowledge_models(
    refresh: bool = Query(default=False),
) -> ModelCatalogResponse:
    """Return authorized account model catalog and reasoning capabilities (no generation)."""
    from ...cloud.policy import catalog_read
    catalog_read(refresh)
    return await get_model_catalog_response(force_refresh=refresh)


@router.get(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/context",
    response_model=ContextUsageResponse,
)
def get_conversation_context(
    notebook_id: UUID,
    conversation_id: UUID,
    model_context_window: int | None = Query(default=None, ge=1000, le=10_000_000),
    store: WorkspaceStore = Depends(get_workspace),
) -> ContextUsageResponse:
    """Return honest active context window usage and compaction state for a conversation."""
    with store.transaction(write=False) as conn:
        return compute_context_usage(
            conn,
            notebook_id=str(notebook_id),
            conversation_id=str(conversation_id),
            model_context_window=model_context_window,
        )


@router.post(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/compact",
    response_model=CompactResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def compact_conversation(
    notebook_id: UUID,
    conversation_id: UUID,
    payload: CompactRequest = Body(default_factory=CompactRequest),
    store: WorkspaceStore = Depends(get_workspace),
) -> CompactResponse:
    """Deterministically compact older turns into a persisted context checkpoint."""
    with store.transaction(write=True) as conn:
        return compact_conversation_context(
            conn,
            notebook_id=str(notebook_id),
            conversation_id=str(conversation_id),
            keep_recent_turns=payload.keep_recent_turns,
            custom_instruction=payload.custom_instruction,
        )


@router.post(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/turns",
    dependencies=[Depends(verify_workspace_action)],
)
async def create_turn(
    notebook_id: UUID,
    conversation_id: UUID,
    payload: TurnInput,
    request: Request,
    service: TurnService = Depends(get_turn_service),
) -> StreamingResponse:
    """Validate pre-flight turn checks, then stream status and a single terminal SSE event."""
    manager = _resolve_manager(request, service)
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    keys = request.headers.getlist("Idempotency-Key")
    if keys and keys != [str(payload.run_id)]:
        raise WorkspaceError(409, "turn_id_mismatch", "请求编号与本次提问不一致。")
    raw_header_intent = request.headers.get("X-ExamNotebook-Turn-Intent")
    if payload.turn_intent is None and raw_header_intent:
        with suppress(ValueError):
            normalized_header = TurnInput.check_turn_intent(raw_header_intent)
            if normalized_header is not None:
                payload = payload.model_copy(update={"turn_intent": normalized_header})  # type: ignore[arg-type]
    prepared = await service.prepare_turn(
        manager, nb_id, conv_id, payload, require_recipients="sec-fetch-mode" in request.headers,
    )
    headers = {
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
    }

    if isinstance(prepared, PreparedReplay):
        frame = format_sse_frame(prepared.event, prepared.data)
        return StreamingResponse(
            _single_frame_stream(frame),
            media_type="text/event-stream",
            headers=headers,
        )

    run = prepared.run

    async def on_cleanup() -> None:
        await service.wait_for_run_settlement(nb_id, conv_id, run.run_id)

    return _TurnStreamingResponse(
        service.stream_run(run, is_disconnected=request.is_disconnected),
        media_type="text/event-stream",
        headers=headers,
        on_cleanup=on_cleanup,
    )


@router.post(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/messages/{message_id}/regenerate",
    dependencies=[Depends(verify_workspace_action)],
)
async def regenerate_message_turn(
    notebook_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    payload: RegenerateTurnInput,
    request: Request,
    service: TurnService = Depends(get_turn_service),
) -> StreamingResponse:
    """Regenerate an existing assistant answer in-place as a new version snapshot via SSE."""
    manager = _resolve_manager(request, service)
    nb_id = str(notebook_id)
    conv_id = str(conversation_id)
    msg_id = str(message_id)
    keys = request.headers.getlist("Idempotency-Key")
    if keys and keys != [str(payload.run_id)]:
        raise WorkspaceError(409, "turn_id_mismatch", "请求编号与本次重新生成不一致。")
    prepared = await service.prepare_regenerate_turn(
        manager, nb_id, conv_id, msg_id, payload, require_recipients="sec-fetch-mode" in request.headers,
    )
    headers = {
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
    }

    if isinstance(prepared, PreparedReplay):
        frame = format_sse_frame(prepared.event, prepared.data)
        return StreamingResponse(
            _single_frame_stream(frame),
            media_type="text/event-stream",
            headers=headers,
        )

    run = prepared.run

    async def on_cleanup() -> None:
        await service.wait_for_run_settlement(nb_id, conv_id, run.run_id)

    return _TurnStreamingResponse(
        service.stream_run(run, is_disconnected=request.is_disconnected),
        media_type="text/event-stream",
        headers=headers,
        on_cleanup=on_cleanup,
    )


@router.post(
    "/notebooks/{notebook_id}/conversations/{conversation_id}/turns/{run_id}/cancel",
    response_model=CancelTurnResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def cancel_turn(
    notebook_id: UUID,
    conversation_id: UUID,
    run_id: UUID,
    request: Request,
    service: TurnService = Depends(get_turn_service),
) -> CancelTurnResponse:
    """Cancel an active uncommitted run or query an already-cancelled/completed turn."""
    manager = _resolve_manager(request, service)
    return await service.cancel_turn(
        manager,
        str(notebook_id),
        str(conversation_id),
        str(run_id),
    )


@router.post(
    "/notebooks/{notebook_id}/chat-attachments",
    response_model=list[ChatAttachmentMeta],
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
async def upload_chat_attachments(
    notebook_id: UUID,
    files: list[UploadFile] = File(...),
    conversation_id: str | None = Form(default=None),
    upload_id: UUID | None = Form(default=None),
    store: WorkspaceStore = Depends(get_workspace),
) -> list[ChatAttachmentMeta]:
    """Upload temporary chat images (up to 9) or short documents without polluting Course Sources."""
    if not files:
        raise WorkspaceError(422, "invalid_input", "请选择至少一个要上传的文件。")
    if len(files) > MAX_CHAT_ATTACHMENTS_PER_TURN:
        raise WorkspaceError(
            413,
            "visual_review_budget_exceeded",
            f"单次最多上传 {MAX_CHAT_ATTACHMENTS_PER_TURN} 个临时附件。",
        )
    nb_id = str(notebook_id)
    conv_id = conversation_id.strip() if isinstance(conversation_id, str) and conversation_id.strip() else None
    prepared = []
    for index, item in enumerate(files):
        from ...cloud.policy import check_file
        check_file(item.size or 0)
        raw = await item.read()
        check_file(len(raw))
        meta = await asyncio.to_thread(
            prepare_chat_attachment,
            nb_id,
            attachment_id=str(uuid5(notebook_id, f"{upload_id}:{index}") if upload_id else uuid4()),
            filename=item.filename or "attachment",
            content_type=item.content_type,
            raw_bytes=raw,
        )
        prepared.append(meta)
    return await asyncio.to_thread(store_chat_attachments, store, nb_id, conv_id, prepared)


@router.get("/notebooks/{notebook_id}/conversations/{conversation_id}/pending-attachments")
def pending_chat_attachments(
    notebook_id: UUID,
    conversation_id: UUID,
    ids: list[UUID] = Query(min_length=1, max_length=MAX_CHAT_ATTACHMENTS_PER_TURN),
    store: WorkspaceStore = Depends(get_workspace),
) -> list[ChatAttachmentMeta]:
    return list_pending_attachments(store, str(notebook_id), str(conversation_id), [str(i) for i in ids])


@router.get("/notebooks/{notebook_id}/chat-attachments/{attachment_id}/content")
def get_chat_attachment_content_route(
    notebook_id: UUID,
    attachment_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Serve stored temporary chat attachment bytes (used for message thumbnails & lightbox)."""
    blob, mime, _filename = get_chat_attachment_blob(store, str(notebook_id), str(attachment_id))
    return Response(
        blob,
        media_type=mime,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete(
    "/notebooks/{notebook_id}/chat-attachments/{attachment_id}",
    dependencies=[Depends(verify_workspace_action)],
)
def delete_chat_attachment_route(
    notebook_id: UUID,
    attachment_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, str]:
    """Remove an uncommitted temporary chat attachment draft."""
    delete_chat_attachment(store, str(notebook_id), str(attachment_id))
    return {"deleted": str(attachment_id)}


@router.post(
    "/notebooks/{notebook_id}/chat-attachments/{attachment_id}/save-to-sources",
    dependencies=[Depends(verify_workspace_action)],
)
async def save_chat_attachment_to_sources_route(
    notebook_id: UUID,
    attachment_id: UUID,
    request: Request,
    response: Response,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, object]:
    """One-click archive a temporary chat attachment into permanent Course Sources."""
    return await save_chat_attachment_to_sources(
        store, request, response, str(notebook_id), str(attachment_id)
    )
