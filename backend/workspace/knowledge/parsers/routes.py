"""FastAPI routes for pluggable document parsers & retrieval settings."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, ConfigDict, Field

from ...common import WorkspaceError, get_workspace, verify_workspace_action
from ...db import WorkspaceStore
from ...providers.registry import resolve_slot_runtime
from ..embeddings import DEFAULT_EMBEDDING_MODEL, embeddings_disabled
from ..ocr import probe_windows_ocr
from .base import (
    ParserAvailability,
    ParserRetrievalSettingsResponse,
    ParserRetrievalSettingsUpdate,
    load_parser_retrieval_settings,
    save_parser_retrieval_settings,
    to_public_parser_settings,
)
from .registry import list_parser_availabilities

router = APIRouter(tags=["parsers"])


class EmbeddingStatusSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_backend: str
    local_model: str
    local_enabled: bool
    cloud_slot_ready: bool
    cloud_provider_name: str | None = None
    cloud_model_id: str | None = None


class ImageMethodAvailability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Literal["vision_llm", "windows_ocr"]
    display_name: str
    available: bool
    status_message: str


class ParserHubOverviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    settings: ParserRetrievalSettingsResponse
    parsers: list[ParserAvailability]
    embedding: EmbeddingStatusSummary
    image_methods: list[ImageMethodAvailability] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )


@router.get("/knowledge/parsers", response_model=ParserHubOverviewResponse)
def get_parsers_overview(
    include_image_methods: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> ParserHubOverviewResponse:
    """Return available document parser plugins, retrieval settings, and embedding status."""
    with store.transaction(write=False) as conn:
        cfg = load_parser_retrieval_settings(conn)
        cloud_emb = resolve_slot_runtime(conn, "embedding")
        vision_ready = include_image_methods and resolve_slot_runtime(conn, "vision") is not None
    image_methods = None
    if include_image_methods:
        ocr = probe_windows_ocr(timeout_seconds=3.0)
        image_methods = [
            ImageMethodAvailability(
                id="vision_llm",
                display_name="视觉大模型",
                available=vision_ready,
                status_message="视觉模型槽位已配置。" if vision_ready else "请在设置中配置视觉模型槽位。",
            ),
            ImageMethodAvailability(
                id="windows_ocr",
                display_name="Windows 本机 OCR",
                available=ocr.available,
                status_message="本机 OCR 已就绪。" if ocr.available else "当前系统或语言包不支持 Windows OCR。",
            ),
        ]
    return ParserHubOverviewResponse(
        image_methods=image_methods,
        settings=to_public_parser_settings(cfg),
        parsers=list_parser_availabilities(cfg),
        embedding=EmbeddingStatusSummary(
            active_backend=cfg.embedding_backend,
            local_model=DEFAULT_EMBEDDING_MODEL,
            local_enabled=not embeddings_disabled(),
            cloud_slot_ready=cloud_emb is not None,
            cloud_provider_name=cloud_emb[0].name if cloud_emb else None,
            cloud_model_id=cloud_emb[1] if cloud_emb else None,
        ),
    )


@router.put(
    "/knowledge/parsers/settings",
    response_model=ParserHubOverviewResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def put_parsers_settings(
    payload: ParserRetrievalSettingsUpdate = Body(...),
    store: WorkspaceStore = Depends(get_workspace),
) -> ParserHubOverviewResponse:
    """Persist parser plugin selection, MinerU/Docling config, and retrieval strategy."""
    from ....cloud import policy
    _PERSONAL_SENSITIVE_FIELDS = {
        "mineru_mode",
        "mineru_api_base",
        "mineru_api_token",
        "clear_mineru_token",
        "docling_serve_url",
    }
    if policy.CLOUD:
        if not policy.PERSONAL:
            if payload.model_fields_set - {"embedding_backend", "retrieval_strategy"}:
                policy.forbidden()
        else:
            if payload.model_fields_set & _PERSONAL_SENSITIVE_FIELDS:
                policy.forbidden()
    with store.transaction(write=True) as conn:
        current_cfg = load_parser_retrieval_settings(conn)
        if policy.CLOUD and policy.PERSONAL:
            mineru_cloud_ready = (
                current_cfg.mineru_mode == "cloud_api"
                and bool(current_cfg.mineru_api_token_encrypted)
            )
            docling_cloud_ready = bool(current_cfg.docling_serve_url.strip())
            for choice in (payload.pdf_parser, payload.office_parser):
                if choice is None or choice == "builtin":
                    continue
                if choice == "mineru" and mineru_cloud_ready:
                    continue
                if choice == "docling" and docling_cloud_ready:
                    continue
                policy.forbidden()
            if payload.image_parser == "mineru" and not mineru_cloud_ready:
                policy.forbidden()
        cloud_emb = resolve_slot_runtime(conn, "embedding")
        if (payload.embedding_backend == "provider_slot" and cloud_emb is None
                and current_cfg.embedding_backend != "provider_slot"):
            raise WorkspaceError(422, "invalid_input", "请先绑定可用的向量模型槽位。")
        cfg = save_parser_retrieval_settings(conn, payload)
    return ParserHubOverviewResponse(
        settings=to_public_parser_settings(cfg),
        parsers=[] if (policy.CLOUD and not policy.PERSONAL) else list_parser_availabilities(cfg),
        embedding=EmbeddingStatusSummary(
            active_backend=cfg.embedding_backend,
            local_model=DEFAULT_EMBEDDING_MODEL,
            local_enabled=not embeddings_disabled(),
            cloud_slot_ready=cloud_emb is not None,
            cloud_provider_name=cloud_emb[0].name if cloud_emb else None,
            cloud_model_id=cloud_emb[1] if cloud_emb else None,
        ),
    )
