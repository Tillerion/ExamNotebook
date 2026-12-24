"""Base protocol and persisted configuration for pluggable document parsers & retrieval."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from ...common import WorkspaceError, utc_now
from ...providers.crypto import decrypt_secret, encrypt_secret, mask_secret
from ...providers.registry import validate_base_url
from ..contracts import ExtractionResult

PARSER_RETRIEVAL_SETTINGS_KEY = "parser_retrieval_v1"

PdfParserChoice = Literal["builtin", "mineru", "markitdown", "docling"]
OfficeParserChoice = Literal["builtin", "mineru", "markitdown", "docling"]
ImageParserChoice = Literal["vision_or_ocr", "mineru", "local_ocr"]
ImageMethod = Literal["auto", "vision_llm", "windows_ocr"]
MinerUMode = Literal["cloud_api", "local_cli"]
RetrievalStrategyChoice = Literal["auto", "hybrid", "pageindex"]
EmbeddingBackendChoice = Literal["local_onnx", "provider_slot"]


class ParserAvailability(BaseModel):
    """Runtime availability report for a single DocumentParser plugin (zero network calls)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    description: str
    supported_kinds: list[str]
    available: bool
    mode: Literal["builtin", "cloud_api", "local_cli", "python_pkg", "http_service"]
    status_message: str
    requires_config: bool = False


class ParserRetrievalSettings(BaseModel):
    """Internal persisted parser + retrieval settings (stores encrypted MinerU token)."""

    model_config = ConfigDict(extra="ignore")

    pdf_parser: PdfParserChoice = "builtin"
    office_parser: OfficeParserChoice = "builtin"
    image_parser: ImageParserChoice = "vision_or_ocr"
    image_vision_enabled: StrictBool = True
    fallback_to_builtin: StrictBool = True
    mineru_mode: MinerUMode = "cloud_api"
    mineru_api_base: StrictStr = Field(default="https://mineru.net/api/v4", max_length=512)
    mineru_api_token_encrypted: StrictStr = ""
    docling_serve_url: StrictStr = Field(default="", max_length=512)
    retrieval_strategy: RetrievalStrategyChoice = "auto"
    embedding_backend: EmbeddingBackendChoice = "local_onnx"


class ParserRetrievalSettingsResponse(BaseModel):
    """Public wire representation of parser & retrieval settings (token always masked)."""

    model_config = ConfigDict(extra="forbid")

    pdf_parser: PdfParserChoice
    office_parser: OfficeParserChoice
    image_parser: ImageParserChoice
    image_vision_enabled: bool
    fallback_to_builtin: bool
    mineru_mode: MinerUMode
    mineru_api_base: str
    has_mineru_token: bool
    mineru_token_masked: str
    docling_serve_url: str
    retrieval_strategy: RetrievalStrategyChoice
    embedding_backend: EmbeddingBackendChoice


class ParserRetrievalSettingsUpdate(BaseModel):
    """Partial update payload for parser & retrieval settings."""

    model_config = ConfigDict(extra="forbid")

    pdf_parser: PdfParserChoice | None = None
    office_parser: OfficeParserChoice | None = None
    image_parser: ImageParserChoice | None = None
    image_vision_enabled: StrictBool | None = None
    fallback_to_builtin: StrictBool | None = None
    mineru_mode: MinerUMode | None = None
    mineru_api_base: StrictStr | None = Field(default=None, max_length=512)
    mineru_api_token: StrictStr | None = Field(default=None, max_length=4096)
    clear_mineru_token: StrictBool = False
    docling_serve_url: StrictStr | None = Field(default=None, max_length=512)
    retrieval_strategy: RetrievalStrategyChoice | None = None
    embedding_backend: EmbeddingBackendChoice | None = None


class DocumentParser(Protocol):
    """Standard interface implemented by every pluggable document parser."""

    id: str
    display_name: str
    supported_kinds: tuple[str, ...]

    def check_availability(
        self, settings: ParserRetrievalSettings
    ) -> ParserAvailability: ...

    def parse(
        self,
        kind: str,
        file_path: Path,
        *,
        filename: str | None = None,
        mime: str | None = None,
        settings: ParserRetrievalSettings | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> ExtractionResult: ...


def load_parser_retrieval_settings(
    connection: sqlite3.Connection | None,
) -> ParserRetrievalSettings:
    if connection is None:
        return ParserRetrievalSettings()
    try:
        row = connection.execute(
            "SELECT value_json FROM workspace_settings WHERE key = ?",
            (PARSER_RETRIEVAL_SETTINGS_KEY,),
        ).fetchone()
    except sqlite3.OperationalError:
        return ParserRetrievalSettings()
    if row is None or not row["value_json"]:
        return ParserRetrievalSettings()
    try:
        return ParserRetrievalSettings.model_validate_json(row["value_json"])
    except Exception:
        return ParserRetrievalSettings()


def save_parser_retrieval_settings(
    connection: sqlite3.Connection,
    update: ParserRetrievalSettingsUpdate,
) -> ParserRetrievalSettings:
    current = load_parser_retrieval_settings(connection)
    data = current.model_dump()
    if update.pdf_parser is not None:
        data["pdf_parser"] = update.pdf_parser
    if update.office_parser is not None:
        data["office_parser"] = update.office_parser
    if update.image_parser is not None:
        data["image_parser"] = update.image_parser
        data["image_vision_enabled"] = update.image_parser == "vision_or_ocr"
    elif update.image_vision_enabled is not None:
        data["image_vision_enabled"] = update.image_vision_enabled
        if not update.image_vision_enabled and data.get("image_parser") == "vision_or_ocr":
            data["image_parser"] = "local_ocr"
        elif update.image_vision_enabled and data.get("image_parser") == "local_ocr":
            data["image_parser"] = "vision_or_ocr"
    if update.fallback_to_builtin is not None:
        data["fallback_to_builtin"] = update.fallback_to_builtin
    if update.mineru_mode is not None:
        data["mineru_mode"] = update.mineru_mode
    if update.mineru_api_base is not None:
        data["mineru_api_base"] = validate_base_url(
            update.mineru_api_base.strip() or "https://mineru.net/api/v4"
        )
    if update.clear_mineru_token:
        data["mineru_api_token_encrypted"] = ""
    elif update.mineru_api_token is not None and update.mineru_api_token.strip():
        data["mineru_api_token_encrypted"] = encrypt_secret(update.mineru_api_token)
    if update.docling_serve_url is not None:
        data["docling_serve_url"] = validate_base_url(update.docling_serve_url, allow_empty=True)
    if update.retrieval_strategy is not None:
        data["retrieval_strategy"] = update.retrieval_strategy
    if update.embedding_backend is not None:
        data["embedding_backend"] = update.embedding_backend

    merged = ParserRetrievalSettings.model_validate(data)
    if (
        merged.mineru_mode == "local_cli"
        and (merged.office_parser == "mineru" or merged.image_parser == "mineru")
    ):
        raise WorkspaceError(422, "invalid_input", "本机 MinerU 仅支持 PDF。Office 和图片请选择云端 MinerU 或其他引擎。")
    now = utc_now()
    connection.execute(
        "INSERT INTO workspace_settings (key, value_json, updated_at) "
        "VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (PARSER_RETRIEVAL_SETTINGS_KEY, merged.model_dump_json(), now),
    )
    return merged


def to_public_parser_settings(
    settings: ParserRetrievalSettings,
) -> ParserRetrievalSettingsResponse:
    from ....cloud import policy
    has_token = False
    masked = ""
    if settings.mineru_api_token_encrypted:
        try:
            plain = decrypt_secret(settings.mineru_api_token_encrypted)
            has_token = bool(plain)
            masked = ("••••" if has_token else "") if policy.CLOUD else mask_secret(plain)
        except Exception:
            has_token = True
            masked = "••••" if policy.CLOUD else "••••（需重新保存）"
    return ParserRetrievalSettingsResponse(
        pdf_parser=settings.pdf_parser,
        office_parser=settings.office_parser,
        image_parser=settings.image_parser,
        image_vision_enabled=bool(settings.image_vision_enabled),
        fallback_to_builtin=bool(settings.fallback_to_builtin),
        mineru_mode=settings.mineru_mode,
        mineru_api_base="" if policy.CLOUD else settings.mineru_api_base,
        has_mineru_token=has_token,
        mineru_token_masked=masked,
        docling_serve_url="" if policy.CLOUD else settings.docling_serve_url,
        retrieval_strategy=settings.retrieval_strategy,
        embedding_backend=settings.embedding_backend,
    )
