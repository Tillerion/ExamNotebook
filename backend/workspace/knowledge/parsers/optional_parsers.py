"""Optional MarkItDown and Docling document parser plugins with graceful availability checks."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import httpx

from ...common import WorkspaceError, sanitize_error_text
from ...providers.public_network import (
    PublicSyncTransport,
    public_egress_enabled,
    service_options,
)
from ...providers.registry import validate_base_url
from ..contracts import (
    DocxLocator,
    ExtractedSegment,
    ExtractionResult,
    PdfLocator,
    SlideLocator,
    TextLocator,
)
from .base import ParserAvailability, ParserRetrievalSettings

DEFAULT_DOCLING_TRANSPORT: httpx.BaseTransport | None = None


def _markdown_to_segments(kind: str, md_text: str) -> list[ExtractedSegment]:
    cleaned = md_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return []
    if kind == "pdf":
        return [
            ExtractedSegment(
                locator=PdfLocator(kind="pdf", page=1),
                raw_text=cleaned,
                text=cleaned,
            )
        ]
    if kind == "presentation":
        slides = [part.strip() for part in cleaned.split("\n---\n") if part.strip()]
        return [
            ExtractedSegment(
                locator=SlideLocator(kind="slide", slide=idx, object_kind="text"),
                raw_text=part,
                text=part,
            )
            for idx, part in enumerate(slides, start=1)
        ]
    if kind == "document":
        blocks = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
        return [
            ExtractedSegment(
                locator=DocxLocator(kind="docx", block_index=idx, object_kind="paragraph"),
                raw_text=blk,
                text=blk,
            )
            for idx, blk in enumerate(blocks, start=1)
        ]
    lines = cleaned.splitlines()
    return [
        ExtractedSegment(
            locator=TextLocator(kind="text", line_start=idx, line_end=idx),
            raw_text=line,
            text=line.strip(),
        )
        for idx, line in enumerate(lines, start=1)
        if line.strip()
    ]


class MarkItDownParser:
    """Optional Microsoft MarkItDown plugin for clean Office/PDF-to-Markdown conversion."""

    id = "markitdown"
    display_name = "MarkItDown（微软轻量文档转 Markdown）"
    supported_kinds = ("pdf", "document", "presentation", "spreadsheet")

    def check_availability(
        self, settings: ParserRetrievalSettings
    ) -> ParserAvailability:
        from ....cloud import policy
        if policy.CLOUD:
            return ParserAvailability(
                id=self.id,
                display_name=self.display_name,
                description="轻量开源多格式转换器，擅长把 DOCX / PPTX / XLSX 转为干净 Markdown。",
                supported_kinds=list(self.supported_kinds),
                available=False,
                mode="python_pkg",
                status_message="联网模式不支持本机 MarkItDown 插件，请在单机模式下使用。",
                requires_config=False,
            )
        installed = importlib.util.find_spec("markitdown") is not None
        return ParserAvailability(
            id=self.id,
            display_name=self.display_name,
            description="轻量开源多格式转换器，擅长把 DOCX / PPTX / XLSX 转为干净 Markdown。",
            supported_kinds=list(self.supported_kinds),
            available=installed,
            mode="python_pkg",
            status_message=(
                "已检测到本机 markitdown Python 包，可直接选用。"
                if installed
                else "可选插件未安装（如需启用，运行 pip install markitdown 即可自动识别）。"
            ),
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
        conn: Any = None,
    ) -> ExtractionResult:
        if importlib.util.find_spec("markitdown") is None:
            raise WorkspaceError(
                503,
                "parser_unavailable",
                "本机未安装 markitdown 包，请先安装或切换到内置解析器。",
            )
        try:
            from markitdown import MarkItDown

            md = MarkItDown()
            result = md.convert(str(file_path))
            text = getattr(result, "text_content", "") or ""
            return ExtractionResult(segments=_markdown_to_segments(kind, text), assets=[])
        except WorkspaceError:
            raise
        except Exception as exc:
            raise WorkspaceError(
                422,
                "index_parse_failed",
                f"MarkItDown 解析失败：{sanitize_error_text(str(exc), max_len=240, collapse_whitespace=True)}",
            ) from exc


class DoclingParser:
    """Optional Docling plugin (supports remote/container Docling Serve HTTP API or local Python pkg)."""

    id = "docling"
    display_name = "Docling（IBM 结构化版面与表格解析）"
    supported_kinds = ("pdf", "document", "presentation")

    def check_availability(
        self, settings: ParserRetrievalSettings
    ) -> ParserAvailability:
        from ....cloud import policy
        has_url = bool(settings.docling_serve_url.strip())
        if policy.CLOUD:
            if has_url:
                return ParserAvailability(
                    id=self.id,
                    display_name=self.display_name,
                    description="通过独立部署的 Docling Serve HTTP 服务解析复杂版面与表格（Linux 容器友好）。",
                    supported_kinds=list(self.supported_kinds),
                    available=True,
                    mode="http_service",
                    status_message="已配置 Docling Serve 云端服务（地址请在电脑单机模式中修改）。",
                    requires_config=True,
                )
            return ParserAvailability(
                id=self.id,
                display_name=self.display_name,
                description="IBM 开源高精度文档版面与表格解析引擎，支持填写 Docling Serve 地址或本机安装。",
                supported_kinds=list(self.supported_kinds),
                available=False,
                mode="http_service",
                status_message="尚未配置 Docling Serve 服务，请切回电脑单机模式填写服务地址。",
                requires_config=True,
            )
        installed = importlib.util.find_spec("docling") is not None
        if has_url:
            return ParserAvailability(
                id=self.id,
                display_name=self.display_name,
                description="通过独立部署的 Docling Serve HTTP 服务解析复杂版面与表格（Linux 容器友好）。",
                supported_kinds=list(self.supported_kinds),
                available=True,
                mode="http_service",
                status_message=f"已配置 Docling Serve：{settings.docling_serve_url}",
                requires_config=True,
            )
        return ParserAvailability(
            id=self.id,
            display_name=self.display_name,
            description="IBM 开源高精度文档版面与表格解析引擎，支持填写 Docling Serve 地址或本机安装。",
            supported_kinds=list(self.supported_kinds),
            available=installed,
            mode="python_pkg",
            status_message=(
                "已检测到本机 docling Python 包。"
                if installed
                else "未配置 Docling Serve 地址且本机未安装 docling（可按需部署容器或在下方填写服务 URL）。"
            ),
            requires_config=True,
        )

    def _parse_via_http(
        self,
        kind: str,
        file_path: Path,
        *,
        filename: str,
        serve_url: str,
    ) -> ExtractionResult:
        url = f"{validate_base_url(serve_url)}/v1/convert/file"
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(30.0, read=120.0)}
        if DEFAULT_DOCLING_TRANSPORT is not None:
            kwargs["transport"] = DEFAULT_DOCLING_TRANSPORT
        elif public_egress_enabled():
            kwargs.update(service_options(PublicSyncTransport))
        try:
            with httpx.Client(**kwargs) as client:
                with file_path.open("rb") as fh:
                    resp = client.post(
                        url,
                        files={"files": (filename, fh, "application/octet-stream")},
                        data={"to_formats": "md"},
                    )
            if resp.status_code != 200:
                raise WorkspaceError(
                    503,
                    "parser_unavailable",
                    f"Docling Serve 返回错误（HTTP {resp.status_code}）。",
                )
            body = resp.json()
            doc = body.get("document") or {}
            md_text = str(doc.get("md_content") or body.get("markdown") or "").strip()
            return ExtractionResult(segments=_markdown_to_segments(kind, md_text), assets=[])
        except WorkspaceError:
            raise
        except (httpx.HTTPError, httpx.InvalidURL):
            raise WorkspaceError(503, "parser_unavailable", "连接 Docling Serve 失败。") from None
        except (ValueError, TypeError, AttributeError):
            raise WorkspaceError(502, "index_parse_failed", "Docling Serve 返回了无效的解析结果。") from None

    def parse(
        self,
        kind: str,
        file_path: Path,
        *,
        filename: str | None = None,
        mime: str | None = None,
        settings: ParserRetrievalSettings | None = None,
        conn: Any = None,
    ) -> ExtractionResult:
        cfg = settings or ParserRetrievalSettings()
        if cfg.docling_serve_url.strip():
            return self._parse_via_http(
                kind,
                file_path,
                filename=filename or file_path.name,
                serve_url=cfg.docling_serve_url.strip(),
            )
        if importlib.util.find_spec("docling") is None:
            raise WorkspaceError(
                503,
                "parser_unavailable",
                "未配置 Docling Serve 地址且本机未安装 docling 包。",
            )
        try:
            from docling.document_converter import DocumentConverter

            converter = DocumentConverter()
            res = converter.convert(str(file_path))
            md_text = res.document.export_to_markdown()
            return ExtractionResult(segments=_markdown_to_segments(kind, md_text), assets=[])
        except Exception as exc:
            raise WorkspaceError(
                422,
                "index_parse_failed",
                f"Docling 解析失败：{sanitize_error_text(str(exc), max_len=240, collapse_whitespace=True)}",
            ) from exc
