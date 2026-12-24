"""Built-in cross-platform DocumentParser and central plugin dispatcher."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from ...common import WorkspaceError
from ..contracts import ExtractionResult
from ..extract import extract_source_bundle
from .base import (
    DocumentParser,
    ImageMethod,
    ParserAvailability,
    ParserRetrievalSettings,
    load_parser_retrieval_settings,
)
from .image_parser import extract_standalone_image_source
from .mineru import MinerUDocumentParser
from .mineru_pdf import MineruPdfCheckpoint, MineruPdfPartError
from .optional_parsers import DoclingParser, MarkItDownParser
from .spreadsheet import extract_spreadsheet_source

logger = logging.getLogger(__name__)


class BuiltinDocumentParser:
    """Zero-extra-dependency cross-platform parser covering PDF, text, OOXML, spreadsheets, and images."""

    id = "builtin"
    display_name = "内置跨平台轻量解析器"
    supported_kinds = ("pdf", "markdown", "text", "document", "presentation", "spreadsheet", "image")

    def check_availability(
        self, settings: ParserRetrievalSettings
    ) -> ParserAvailability:
        return ParserAvailability(
            id=self.id,
            display_name=self.display_name,
            description="内置零依赖解析（pypdf / OOXML / calamine 表格 / 视觉或本地 OCR 独立图片），Windows 与 Linux 容器均可稳定运行。",
            supported_kinds=list(self.supported_kinds),
            available=True,
            mode="builtin",
            status_message="内置就绪（默认兜底引擎）。",
            requires_config=False,
        )

    def parse(
        self,
        kind: str,
        file_path: Path,
        *,
        filename: str | None = None,
        mime: str | None = None,
        settings: ParserRetrievalSettings | None = None,
        conn: sqlite3.Connection | None = None,
        image_method: ImageMethod = "auto",
    ) -> ExtractionResult:
        if kind == "spreadsheet":
            return extract_spreadsheet_source(file_path, filename=filename)
        if kind == "image":
            return extract_standalone_image_source(
                file_path, filename=filename, settings=settings, conn=conn,
                image_method=image_method,
            )
        return extract_source_bundle(kind, file_path, filename=filename, mime=mime)


_BUILTIN = BuiltinDocumentParser()
_MINERU = MinerUDocumentParser()
_MARKITDOWN = MarkItDownParser()
_DOCLING = DoclingParser()

ALL_PARSERS: tuple[DocumentParser, ...] = (_BUILTIN, _MINERU, _MARKITDOWN, _DOCLING)
PARSERS_BY_ID: dict[str, DocumentParser] = {p.id: p for p in ALL_PARSERS}


def list_parser_availabilities(
    settings: ParserRetrievalSettings,
) -> list[ParserAvailability]:
    return [parser.check_availability(settings) for parser in ALL_PARSERS]


def _select_parser_id(
    kind: str,
    settings: ParserRetrievalSettings,
    override_parser_id: str | None = None,
    filename: str | None = None,
) -> str:
    ext = Path(filename).suffix.lower() if filename else ""
    from ....cloud import policy
    if policy.CLOUD and not policy.PERSONAL and override_parser_id not in (None, "builtin"):
        policy.forbidden()
    if override_parser_id is not None:
        parser = PARSERS_BY_ID.get(override_parser_id)
        if parser is None or kind not in parser.check_availability(settings).supported_kinds:
            raise WorkspaceError(422, "invalid_input", "所选解析器不支持此资料格式。")
        if override_parser_id == "mineru" and kind == "text" and ext not in {".html", ".htm"}:
            raise WorkspaceError(422, "invalid_input", "纯文本文件请使用内置解析器，MinerU 仅支持 HTML/HTM。")
        return override_parser_id
    if kind == "pdf":
        return settings.pdf_parser
    if kind in ("document", "presentation"):
        if ext == ".epub":
            # Built-in chapter-aware EPUB parser is instant and offline; user can still override to MinerU.
            return "builtin"
        return settings.office_parser
    if kind == "image" and settings.image_parser == "mineru":
        return "mineru"
    return "builtin"


def parse_source_with_plugins(
    kind: str,
    file_path: Path,
    *,
    filename: str | None = None,
    mime: str | None = None,
    conn: sqlite3.Connection | None = None,
    settings: ParserRetrievalSettings | None = None,
    parser_id_override: str | None = None,
    image_method: ImageMethod = "auto",
    pdf_checkpoint: MineruPdfCheckpoint | None = None,
) -> tuple[ExtractionResult, str, dict[str, Any]]:
    """Run the configured DocumentParser with optional graceful fallback to builtin."""
    cfg = settings if settings is not None else load_parser_retrieval_settings(conn)
    chosen_id = (
        "builtin" if image_method != "auto"
        else _select_parser_id(kind, cfg, parser_id_override, filename=filename or file_path.name)
    )
    from ....cloud import policy
    if policy.CLOUD:
        configured_remote = policy.PERSONAL and (
            (chosen_id == "mineru" and cfg.mineru_mode == "cloud_api" and bool(cfg.mineru_api_token_encrypted))
            or (chosen_id == "docling" and bool(cfg.docling_serve_url.strip()))
        )
        allow_ocr = policy.PERSONAL
        if (image_method == "windows_ocr" and not allow_ocr) or (chosen_id != "builtin" and not configured_remote):
            policy.forbidden()
    parser = PARSERS_BY_ID.get(chosen_id, _BUILTIN)
    if kind not in parser.supported_kinds:
        parser = _BUILTIN
        chosen_id = "builtin"

    if chosen_id == "builtin":
        bundle = _BUILTIN.parse(
            kind, file_path, filename=filename, mime=mime, settings=cfg, conn=conn,
            image_method=image_method,
        )
        method = next((s.locator.parser_id for s in bundle.segments if s.locator.kind == "image"), None)
        return bundle, "builtin", {"requested_parser": chosen_id, "fallback": False, "image_method": method}

    try:
        if isinstance(parser, MinerUDocumentParser):
            bundle = parser.parse(
                kind, file_path, filename=filename, mime=mime, settings=cfg,
                conn=conn, pdf_checkpoint=pdf_checkpoint,
            )
        else:
            bundle = parser.parse(
                kind, file_path, filename=filename, mime=mime, settings=cfg, conn=conn
            )
        if not bundle.segments and bundle.segmented_pdf_pages is None:
            raise WorkspaceError(422, "index_parse_failed", "所选解析器未提取到可索引内容。")
        return bundle, chosen_id, {"requested_parser": chosen_id, "fallback": False}
    except MineruPdfPartError:
        raise
    except WorkspaceError as exc:
        if not cfg.fallback_to_builtin or parser_id_override is not None:
            raise
        logger.warning(
            "Parser %s failed for %s (%s); falling back to builtin parser.",
            chosen_id,
            filename or file_path.name,
            exc.message,
        )
        bundle = _BUILTIN.parse(
            kind, file_path, filename=filename, mime=mime, settings=cfg, conn=conn
        )
        return (
            bundle,
            "builtin",
            {
                "requested_parser": chosen_id,
                "fallback": True,
                "fallback_reason": exc.message,
                "image_method": next((s.locator.parser_id for s in bundle.segments if s.locator.kind == "image"), None),
            },
        )
