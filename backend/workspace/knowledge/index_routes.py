"""Manual per-source indexing API route and queue wiring exports mounted under /api/v1."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from ..common import WorkspaceError, get_workspace_manager, verify_workspace_action
from ..sources import IndexedSourceResponse
from .index_queue import IndexQueueService, attach_index_service, get_index_service
from .index_store import rebuild_index
from .parsers.base import ImageMethod

router = APIRouter(tags=["knowledge"])


@router.post(
    "/notebooks/{notebook_id}/sources/{source_id}/index",
    response_model=IndexedSourceResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def index_source(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    parser_id: str | None = Query(default=None),
    image_method: ImageMethod = Query(default="auto"),
) -> IndexedSourceResponse:
    """Trigger synchronous bounded extraction and versioned index rebuild for one source."""
    from ...cloud import policy
    if policy.CLOUD and not policy.PERSONAL and (parser_id not in (None, "builtin") or image_method == "windows_ocr"):
        policy.forbidden()
    raw_body = (await request.body()).strip()
    if raw_body and raw_body != b"{}":
        raise WorkspaceError(422, "invalid_input", "建立索引接口不接受请求体参数。")
    manager = get_workspace_manager(request)
    index_service = get_index_service(request)
    try:
        return await rebuild_index(
            manager, notebook_id, source_id,
            parser_id_override=parser_id, image_method=image_method,
        )
    finally:
        if index_service is not None:
            index_service.notify()


__all__ = [
    "IndexQueueService",
    "attach_index_service",
    "get_index_service",
    "router",
]
