"""MinerU document parser plugin (Cloud API v4 preferred + optional local CLI)."""

from __future__ import annotations

from collections import Counter
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ...common import WorkspaceError
from ...providers.crypto import decrypt_secret
from ...providers.public_network import (
    PublicSyncTransport,
    public_egress_enabled,
    service_options,
)
from ...providers.registry import validate_base_url
from ..contracts import (
    ExtractedSegment,
    ExtractionResult,
    ImageLocator,
    ParsedLocator,
    PdfLocator,
)
from .base import ParserAvailability, ParserRetrievalSettings
from .mineru_pdf import MAX_BOOK_PAGES, MineruPdfCheckpoint, parse_cloud_pdf

_LOGGER = logging.getLogger(__name__)

DEFAULT_MINERU_TRANSPORT: httpx.BaseTransport | None = None
MINERU_POLL_INTERVAL_SECONDS = 1.5
MINERU_MAX_WAIT_SECONDS = 480.0
MAX_MINERU_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_MINERU_ARCHIVE_BYTES = 96 * 1024 * 1024
MAX_MINERU_TEXT_BYTES = 16 * 1024 * 1024
MINERU_STORAGE_HOSTS = frozenset({"mineru.oss-cn-shanghai.aliyuncs.com", "cdn-mineru.openxlab.org.cn"})
MINERU_CLOUD_NATIVE_EXTENSIONS = frozenset({
    ".pdf",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".gif",
    ".jp2",
    ".epub",
    ".html",
    ".htm",
})
_MINERU_CONVERTIBLE_OFFICE_EXTENSIONS = frozenset({
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".pps",
    ".ppsx",
    ".odt",
    ".odp",
    ".rtf",
})
_PAGE_SPLIT_RE = re.compile(r"(?:^|\n)---\s*(?:page|第)\s*(\d+)\s*(?:页)?\s*---\n", re.IGNORECASE)


def _find_mineru_cli() -> str | None:
    return shutil.which("mineru") or shutil.which("magic-pdf")


def _build_mineru_locator(
    kind: str,
    page_no: int | None,
    *,
    filename: str,
) -> PdfLocator | ParsedLocator | ImageLocator:
    if kind == "image":
        return ImageLocator(kind="image", label=(filename or "image")[:160], parser_id="mineru")
    if kind == "pdf" and page_no is not None:
        return PdfLocator(kind="pdf", page=page_no)
    return ParsedLocator(page=page_no)


def _signed_storage_url(raw: str, base: str) -> str:
    url = validate_base_url(raw, signed_url=True)
    configured = {
        domain.strip().lower().rstrip(".")
        for domain in os.environ.get("EXAMNOTEBOOK_MINERU_STORAGE_HOSTS", "").split(",")
        if domain.strip()
    }
    authorities = {*MINERU_STORAGE_HOSTS, *configured}
    # A same-origin HTTPS custom deployment may also host its result archives.
    target = urlsplit(url)
    origin = urlsplit(base)
    same_origin = (target.scheme, target.hostname, target.port or 443) == (
        origin.scheme, origin.hostname, origin.port or 443
    )
    if not same_origin and (target.hostname not in authorities or target.port not in (None, 443)):
        raise WorkspaceError(502, "index_parse_failed", "MinerU 返回未授权的存储域名。")
    return url


def _read_archive_text(archive: zipfile.ZipFile, member: str) -> str:
    if archive.getinfo(member).file_size > MAX_MINERU_TEXT_BYTES:
        raise WorkspaceError(413, "index_budget_exceeded", "MinerU 解析文本超出大小上限。")
    with archive.open(member) as entry:
        data = entry.read(MAX_MINERU_TEXT_BYTES + 1)
    if len(data) > MAX_MINERU_TEXT_BYTES:
        raise WorkspaceError(413, "index_budget_exceeded", "MinerU 解析文本超出大小上限。")
    return data.decode("utf-8", errors="replace")


def _read_json(client: httpx.Client, method: str, url: str, **kwargs: Any) -> Any:
    with client.stream(method, url, **kwargs) as response:
        if response.status_code != 200:
            raise WorkspaceError(503, "parser_unavailable", f"MinerU 云端请求失败（HTTP {response.status_code}）。")
        data = bytearray()
        for chunk in _response_chunks(response):
            if len(data) + len(chunk) > MAX_MINERU_TEXT_BYTES:
                raise WorkspaceError(413, "index_budget_exceeded", "MinerU 响应超出大小上限。")
            data.extend(chunk)
    return json.loads(data)


def _response_chunks(response: httpx.Response):
    if response.is_stream_consumed:
        # MockTransport can supply a pre-buffered response.
        yield response.content
    else:
        yield from response.iter_raw(65536)


def _heading_text(line: str) -> str:
    return re.sub(r"^#{1,6}[ \t]+", "", line).strip()


def _anchored_pages(md: str, by_page: dict[int, list[str]]) -> list[tuple[int, str]] | None:
    """Without page labels only an internal, doubly anchored gap has a location."""
    lines = md.split("\n")
    positions = {}
    keys = [_heading_text(line) for line in lines]
    for i, key in enumerate(keys):
        if key:
            positions.setdefault(key, []).append(i)
    # Bound total verification work even when every line is a common delimiter.
    remaining = 4 * len(md)
    pages = []
    cursor = 0
    for number in sorted(by_page):
        start = cursor
        previous = ""
        for piece in by_page[number]:
            block = piece.split("\n")
            first = _heading_text(block[0])
            # Probe the least frequent nonblank line, then verify the whole
            # ordered block globally. A shared opener is not itself ambiguous.
            candidates = [(j, positions.get(key, ())) for j, line in enumerate(block)
                          if (key := _heading_text(line))]
            if not candidates:
                return None
            pivot, hits = min(candidates, key=lambda item: len(item[1]))
            at = None
            for hit in hits:
                start_at = hit - pivot
                remaining -= len(piece)
                if remaining < 0:
                    return None
                if (start_at < 0 or keys[start_at] != first
                        or lines[start_at + 1:start_at + len(block)] != block[1:]):
                    continue
                if at is not None:
                    return None
                at = start_at
            if at is None or at < cursor:
                return None
            if any(line.strip() for line in lines[cursor:at]):
                # A gap before the first item could belong to either page.
                if not previous or not all(_strong_anchor(x) for x in (previous, first)):
                    return None
            cursor = at + len(block)
            previous = first if len(block) == 1 else ""
        pages.append((number, "\n".join(lines[start:cursor]).strip()))
    if any(line.strip() for line in lines[cursor:]):
        return None
    return pages


def _strong_anchor(line: str) -> bool:
    count = 0
    for char in line:
        if char.isalnum():
            count += 1
            if count == 6:
                return True
    return False


def _content_line(line: str) -> bool:
    # Repeated delimiters, table rows and short labels are not independent
    # passages. Compare those as part of the complete added block instead.
    return not (line in ("$$", r"\[", r"\]") or line.startswith(("|", "<"))
                or re.fullmatch(r"[^:：]{1,8}[:：]", line))


def _aligned_pages(
    md: str, by_page: dict[int | None, list[str]], *, kind: str, filename: str, generic: bool = False,
) -> list[ExtractedSegment] | None:
    """Accept only a page-aligned, ordered superset of structured passages."""
    if None in by_page or kind == "image" or "\ufffd" in md:
        return None
    if not by_page or len(by_page) > MAX_BOOK_PAGES or max(by_page) > MAX_BOOK_PAGES:
        return None
    if md.count("\n") + sum(piece.count("\n") for items in by_page.values() for piece in items) > 100_000:
        return None
    md = md.replace("\r\n", "\n").strip()
    parts = _PAGE_SPLIT_RE.split(md + "\n")
    if len(parts) == 1:
        pages = _anchored_pages(md, by_page)
        if not pages:
            return None
    else:
        if parts[0].strip() or len(parts) > 2 * MAX_BOOK_PAGES + 1:
            return None
        pages = []
        for i in range(1, len(parts), 2):
            if not re.fullmatch(r"[1-9][0-9]{0,3}", parts[i]):
                return None
            page = int(parts[i])
            if page > MAX_BOOK_PAGES or (pages and page <= pages[-1][0]):
                return None
            pages.append((page, parts[i + 1].strip()))
    if generic:
        # full.md carries no document identity. Require independent, unique
        # textual anchors in addition to matching every structured item.
        counts = Counter(_heading_text(line) for line in md.split("\n"))
        anchors = {_heading_text(piece) for items in by_page.values() for piece in items if "\n" not in piece}
        if sum(counts[a] == 1 and _strong_anchor(a) for a in anchors) < 2:
            return None
    result = []
    known = set()
    additions = set()
    code_blocks = set()
    blocks = {piece for items in by_page.values() for piece in items}
    for page, body in pages:
        if not body:
            return None
        original = by_page.get(page)
        if not original:
            # No extrapolation at either edge or across a run of missing pages.
            if page - 1 not in by_page or page + 1 not in by_page:
                return None
        else:
            known.add(page)
        # Each structured item must match as a whole (including multiline
        # formulas and tables). Only insert complete lines between/after items.
        anchors = (piece.split("\n") for piece in original or [])
        anchor = next(anchors, None)
        matched = False
        lines = iter(body.split("\n"))
        added = []
        fence = None
        for line in lines:
            if not line.strip():
                if added and added[-1]:
                    added.append("")
                continue
            if re.match(r"^\s*---\s*(?:page|第)", line, re.IGNORECASE):
                return None  # malformed page marker, never treat it as prose
            if fence is not None:
                if line.strip() == fence:
                    code = "\n".join(added[code_start:]).strip()
                    if not code or code in code_blocks:
                        return None
                    code_blocks.add(code)
                    added.append(line)
                    fence = None
                    continue
                if re.match(r"^\s*(?:`{3,}|~{3,})", line):
                    return None
            if fence is None and anchor is not None and (anchor[0] == line or (
                    len(anchor) == 1 and line.startswith("#") and _heading_text(line) == anchor[0])):
                if any(next(lines, None) != tail for tail in anchor[1:]):
                    return None
                if added and added[-1]:
                    added.append("")
                matched = True
                anchor = next(anchors, None)
            elif original and not matched:
                return None
            else:
                opening = re.fullmatch(r" {0,3}(`{3,}|~{3,})[ \t]*[\w.+-]*", line.rstrip())
                if opening:
                    fence = opening[1]
                    code_start = len(added) + 1
                    added.append(line)
                    continue
                key = _heading_text(line)
                if _content_line(key):
                    if key in additions:
                        return None
                    additions.add(key)
                added.append(line)
        if anchor is not None or fence is not None:
            return None
        if added:
            for block in "\n".join(added).strip().split("\n\n"):
                if re.fullmatch(r"[^:：\n]{1,8}[:：]", block):
                    continue
                if block in blocks:
                    return None
                blocks.add(block)
        if original and not added:
            body = "\n\n".join(original)
        result.append(ExtractedSegment(
            locator=_build_mineru_locator(kind, page, filename=filename), text=body, raw_text=body,
        ))
    if known != by_page.keys():
        return None
    if additions and any(_heading_text(line) in additions for pieces in by_page.values()
                         for piece in pieces for line in piece.split("\n")):
        return None
    return result


def _extract_segments_from_mineru_zip(
    zip_bytes: Any,
    *,
    kind: str = "pdf",
    filename: str = "",
) -> list[ExtractedSegment]:
    """Parse MinerU output archive preferring per-page content_list JSON, falling back to .md."""
    segments: list[ExtractedSegment] = []
    archive_file = io.BytesIO(zip_bytes) if isinstance(zip_bytes, bytes) else zip_bytes
    with zipfile.ZipFile(archive_file, "r") as zf:
        names = zf.namelist()
        if len(names) > 20_000:
            raise WorkspaceError(413, "index_budget_exceeded", "MinerU 结果包文件数超出上限。")
        lists = [n for n in names if n.lower().endswith("content_list.json")]
        markdown = [n for n in names if n.lower().endswith(".md")]
        content_list_name = lists[0] if lists else None
        if content_list_name:
            raw = json.loads(_read_archive_text(zf, content_list_name))
            if isinstance(raw, list):
                by_page: dict[int | None, list[str]] = {}
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    page_idx = item.get("page_idx")
                    page_no = page_idx + 1 if type(page_idx) is int and page_idx >= 0 else None
                    item_type = str(item.get("type") or "text").lower()
                    piece = ""
                    if item_type == "equation":
                        eq = str(item.get("text") or "").strip()
                        if eq:
                            piece = eq if eq.startswith("$") else f"$$\n{eq}\n$$"
                    elif item_type == "table":
                        body = str(item.get("table_body") or item.get("text") or "").strip()
                        caption = " ".join(str(c) for c in (item.get("table_caption") or []) if c).strip()
                        piece = f"{caption}\n{body}".strip() if caption else body
                    else:
                        piece = str(item.get("text") or "").strip()
                    if piece:
                        by_page.setdefault(page_no, []).append(piece)
                for page_no in sorted(by_page, key=lambda page: page or 0):
                    joined = "\n\n".join(by_page[page_no]).strip()
                    if joined:
                        segments.append(
                            ExtractedSegment(
                                locator=_build_mineru_locator(kind, page_no, filename=filename),
                                raw_text=joined,
                                text=joined,
                            )
                        )
                if segments:
                    if not markdown:
                        return segments
                    # A second member is optional. Keep structured success even
                    # if its companion is corrupt, ambiguous or over budget.
                    stem = content_list_name.removesuffix("_content_list.json")
                    directory, slash, _ = content_list_name.rpartition("/")
                    generic = markdown[0] != stem + ".md"
                    if (len(lists) != 1 or len(markdown) != 1 or stem == content_list_name
                            or not stem or (generic and markdown[0] != directory + slash + "full.md")):
                        _LOGGER.warning("MinerU 结果包文档配对不明确，保留逐页结构。")
                        return segments
                    if zf.getinfo(content_list_name).file_size + zf.getinfo(markdown[0]).file_size > MAX_MINERU_TEXT_BYTES:
                        _LOGGER.warning("MinerU 补充文本超出读取预算，保留逐页结构。")
                        return segments
                    try:
                        aligned = _aligned_pages(_read_archive_text(zf, markdown[0]), by_page,
                                                 kind=kind, filename=filename, generic=generic)
                    except (WorkspaceError, zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error):
                        aligned = None
                    if aligned is not None:
                        return aligned
                    _LOGGER.warning("MinerU 补充文本不可读、页码不明确或正文冲突，保留逐页结构。")
                    return segments

        md_name = markdown[0] if markdown else None
        if md_name:
            md_text = _read_archive_text(zf, md_name).strip()
            if md_text:
                return _segments_from_markdown(md_text, kind=kind, filename=filename)
    return segments


def _segments_from_markdown(
    md_text: str,
    *,
    kind: str = "pdf",
    filename: str = "",
) -> list[ExtractedSegment]:
    cleaned = md_text.strip()
    if not cleaned:
        return []
    parts = _PAGE_SPLIT_RE.split(cleaned)
    if len(parts) >= 3:
        segments: list[ExtractedSegment] = []
        if parts[0].strip():
            segments.append(
                ExtractedSegment(
                    locator=_build_mineru_locator(kind, None, filename=filename),
                    raw_text=parts[0].strip(),
                    text=parts[0].strip(),
                )
            )
        idx = 1
        while idx + 1 < len(parts):
            page_no = max(1, int(parts[idx]))
            body = parts[idx + 1].strip()
            if body:
                segments.append(
                    ExtractedSegment(
                        locator=_build_mineru_locator(kind, page_no, filename=filename),
                        raw_text=body,
                        text=body,
                    )
                )
            idx += 2
        if segments:
            return segments
    return [
        ExtractedSegment(
            locator=_build_mineru_locator(kind, None, filename=filename),
            raw_text=cleaned,
            text=cleaned,
        )
    ]


class MinerUDocumentParser:
    """MinerU Cloud API v4 for PDF, Office, EPUB, HTML and images, plus local CLI for PDF."""

    id = "mineru"
    display_name = "MinerU（PDF · Office · EPUB · HTML · 图片）"
    supported_kinds = ("pdf", "document", "presentation", "image", "text")

    def check_availability(
        self, settings: ParserRetrievalSettings
    ) -> ParserAvailability:
        if settings.mineru_mode == "local_cli":
            restricted = public_egress_enabled()
            cli = None if restricted else _find_mineru_cli()
            return ParserAvailability(
                id=self.id,
                display_name=self.display_name,
                description="本机 MinerU CLI 离线解析复杂学术 PDF（公式、双栏、表格）。",
                supported_kinds=["pdf"],
                available=bool(cli),
                mode="local_cli",
                status_message=(
                    f"已检测到本机 CLI：{cli}"
                    if cli
                    else "受控出站模式禁用本机 MinerU CLI。" if restricted
                    else "未在 PATH 中检测到 mineru / magic-pdf，可切换到云端 API。"
                ),
                requires_config=False,
            )

        has_token = False
        if settings.mineru_api_token_encrypted:
            try:
                has_token = bool(decrypt_secret(settings.mineru_api_token_encrypted))
            except Exception:
                has_token = False
        return ParserAvailability(
            id=self.id,
            display_name=self.display_name,
            description="MinerU 云端 API（免本机 GPU，高精度还原 LaTeX 公式、双栏阅读顺序与复杂表格）。",
            supported_kinds=list(self.supported_kinds),
            available=has_token,
            mode="cloud_api",
            status_message=(
                "云端 Token 已配置，支持 PDF、DOC/DOCX、PPT/PPTX、EPUB、HTML 与主流图片（超 180MB/200页自动分段续传）。"
                if has_token
                else "尚未填写 MinerU API Token（可在 mineru.net 申请后于下方填入）。"
            ),
            requires_config=True,
        )

    def _parse_via_cloud_api(
        self,
        file_path: Path,
        *,
        kind: str,
        filename: str,
        settings: ParserRetrievalSettings,
    ) -> ExtractionResult:
        if not settings.mineru_api_token_encrypted:
            raise WorkspaceError(503, "parser_unavailable", "尚未配置 MinerU 云端 API Token。")
        token = decrypt_secret(settings.mineru_api_token_encrypted)
        if not token:
            raise WorkspaceError(503, "parser_unavailable", "MinerU 云端 API Token 为空。")

        base = validate_base_url(settings.mineru_api_base)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(30.0, read=60.0),
            "follow_redirects": False,
            "headers": {"Accept-Encoding": "identity"},
        }
        if DEFAULT_MINERU_TRANSPORT is not None:
            client_kwargs["transport"] = DEFAULT_MINERU_TRANSPORT

        elif public_egress_enabled():
            client_kwargs.update(service_options(PublicSyncTransport))

        size = file_path.stat().st_size
        if size > MAX_MINERU_UPLOAD_BYTES:
            raise WorkspaceError(413, "index_budget_exceeded", "原件超出 MinerU 上传大小上限。")
        storage_kwargs = {
            **client_kwargs,
            "timeout": httpx.Timeout(30.0, read=120.0, write=300.0),
            **(service_options(PublicSyncTransport) if public_egress_enabled() and DEFAULT_MINERU_TRANSPORT is None
               else {"transport": DEFAULT_MINERU_TRANSPORT or PublicSyncTransport(), "trust_env": False}),
        }
        try:
            with httpx.Client(**client_kwargs) as client, httpx.Client(**storage_kwargs) as storage:
                batch_payload = _read_json(
                    client, "POST",
                    f"{base}/file-urls/batch",
                    headers=headers,
                    json={
                        "enable_formula": True,
                        "enable_table": True,
                        "language": "ch",
                        "files": [{"name": filename, "is_ocr": True}],
                    },
                )
                data = batch_payload.get("data") or {}
                batch_id = data.get("batch_id")
                file_urls = data.get("file_urls") or data.get("files") or []
                if not isinstance(batch_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", batch_id) or not file_urls:
                    raise WorkspaceError(502, "index_parse_failed", "MinerU 返回缺少上传地址或批次 ID。")

                upload_url = _signed_storage_url(file_urls[0], base)
                with file_path.open("rb") as original, storage.stream(
                    "PUT", upload_url, content=original, headers={"Content-Length": str(size)}
                ) as put_resp:
                    if put_resp.status_code not in (200, 201, 204):
                        raise WorkspaceError(
                            503, "parser_unavailable", f"MinerU 上传原件失败（HTTP {put_resp.status_code}）。"
                        )

                # Step 3: Poll batch extraction status until done
                deadline = time.monotonic() + MINERU_MAX_WAIT_SECONDS
                full_zip_url: str | None = None
                direct_markdown: str | None = None
                while time.monotonic() < deadline:
                    poll_payload = _read_json(
                        client, "GET",
                        f"{base}/extract-results/batch/{batch_id}",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    poll_data = (poll_payload or {}).get("data") or {}
                    results = poll_data.get("extract_result") or []
                    if results:
                        item = results[0]
                        state = str(item.get("state") or "").lower()
                        if state == "done":
                            full_zip_url = item.get("full_zip_url")
                            direct_markdown = item.get("markdown")
                            break
                        if state in ("failed", "error"):
                            low = str(item.get("err_msg") or item.get("message") or "").lower()
                            if "timeout" in low or "timed out" in low:
                                detail_msg = "MinerU 云端单段处理超时，系统将尝试缩小分段重试。"
                            elif "page" in low or "limit" in low or "exceed" in low:
                                detail_msg = "MinerU 云端返回页数或体积超限。"
                            elif "quota" in low or "credit" in low or "balance" in low or "rate" in low:
                                detail_msg = "MinerU 云端额度不足或触发限流，请稍后重试。"
                            elif "encrypt" in low or "password" in low or "corrupt" in low:
                                detail_msg = "MinerU 无法解析该文档（可能加密或格式损坏）。"
                            else:
                                detail_msg = "MinerU 云端解析任务失败。"
                            raise WorkspaceError(422, "index_parse_failed", detail_msg)
                    time.sleep(0.05 if DEFAULT_MINERU_TRANSPORT is not None else MINERU_POLL_INTERVAL_SECONDS)

                if direct_markdown:
                    return ExtractionResult(
                        segments=_segments_from_markdown(
                            str(direct_markdown), kind=kind, filename=filename
                        ),
                        assets=[],
                    )
                if not full_zip_url:
                    raise WorkspaceError(504, "index_timeout", "MinerU 云端解析超时。")

                download_url = _signed_storage_url(full_zip_url, base)
                with tempfile.TemporaryFile() as archive, storage.stream("GET", download_url) as zip_resp:
                    if zip_resp.status_code != 200:
                        raise WorkspaceError(503, "parser_unavailable", "下载 MinerU 解析结果包失败。")
                    transfer_deadline = time.monotonic() + MINERU_MAX_WAIT_SECONDS
                    for chunk in _response_chunks(zip_resp):
                        if archive.tell() + len(chunk) > MAX_MINERU_ARCHIVE_BYTES:
                            raise WorkspaceError(413, "index_budget_exceeded", "MinerU 结果包超出大小上限。")
                        if time.monotonic() > transfer_deadline:
                            raise WorkspaceError(504, "index_timeout", "MinerU 结果包下载超时。")
                        archive.write(chunk)
                    archive.seek(0)
                    segments = _extract_segments_from_mineru_zip(archive, kind=kind, filename=filename)
                return ExtractionResult(segments=segments, assets=[])
        except WorkspaceError:
            raise
        except httpx.TimeoutException:
            raise WorkspaceError(504, "index_timeout", "MinerU 云端上传或解析请求超时。") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise WorkspaceError(503, "parser_unavailable", "MinerU 云端接口连接失败。") from None
        except (ValueError, TypeError, AttributeError, IndexError, RuntimeError, zipfile.BadZipFile):
            raise WorkspaceError(502, "index_parse_failed", "MinerU 返回了无效的解析结果。") from None

    def _parse_via_local_cli(self, file_path: Path) -> ExtractionResult:
        cli = _find_mineru_cli()
        if not cli:
            raise WorkspaceError(503, "parser_unavailable", "未检测到本机 MinerU CLI。")
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        )
        with tempfile.TemporaryDirectory(prefix="examnotebook-mineru-") as out_dir:
            cmd = [cli, "-p", str(file_path), "-o", out_dir]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=MINERU_MAX_WAIT_SECONDS,
                    creationflags=creationflags,
                )
            except subprocess.TimeoutExpired as exc:
                raise WorkspaceError(504, "index_timeout", "本机 MinerU 解析超时。") from exc
            if proc.returncode != 0:
                raise WorkspaceError(
                    422,
                    "index_parse_failed",
                    f"本机 MinerU 解析失败（退出码 {proc.returncode}）。",
                )
            out_root = Path(out_dir)
            json_files = list(out_root.rglob("*content_list.json"))
            if json_files:
                raw = json.loads(json_files[0].read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw, list):
                    by_page: dict[int, list[str]] = {}
                    for item in raw:
                        if isinstance(item, dict):
                            pno = int(item.get("page_idx", 0)) + 1
                            txt = str(item.get("text") or item.get("table_body") or "").strip()
                            if txt:
                                by_page.setdefault(max(1, pno), []).append(txt)
                    segs = [
                        ExtractedSegment(
                            locator=PdfLocator(kind="pdf", page=pno),
                            raw_text="\n\n".join(parts),
                            text="\n\n".join(parts),
                        )
                        for pno, parts in sorted(by_page.items())
                    ]
                    if segs:
                        return ExtractionResult(segments=segs, assets=[])
            md_files = list(out_root.rglob("*.md"))
            if md_files:
                md_text = md_files[0].read_text(encoding="utf-8", errors="replace")
                return ExtractionResult(segments=_segments_from_markdown(md_text), assets=[])
            return ExtractionResult(segments=[], assets=[])

    def parse(
        self,
        kind: str,
        file_path: Path,
        *,
        filename: str | None = None,
        mime: str | None = None,
        settings: ParserRetrievalSettings | None = None,
        conn: Any = None,
        pdf_checkpoint: MineruPdfCheckpoint | None = None,
    ) -> ExtractionResult:
        if kind not in self.supported_kinds:
            raise WorkspaceError(415, "index_unsupported", f"MinerU 解析器暂不支持 {kind} 类型。")
        cfg = settings or ParserRetrievalSettings()
        resolved_name = filename or file_path.name
        if cfg.mineru_mode == "local_cli":
            if public_egress_enabled():
                raise WorkspaceError(503, "parser_unavailable", "受控出站模式禁用本机 MinerU CLI。")
            if kind != "pdf":
                raise WorkspaceError(
                    415,
                    "index_unsupported",
                    "本机 MinerU CLI 仅支持 PDF；DOCX/PPTX/图片请切换 MinerU 为云端 API 模式。",
                )
            return self._parse_via_local_cli(file_path)
        def parse_file(path: Path, name: str) -> ExtractionResult:
            return self._parse_via_cloud_api(path, kind=kind, filename=name, settings=cfg)

        ext = Path(resolved_name).suffix.lower() or file_path.suffix.lower()
        if kind == "text" and ext not in {".html", ".htm"}:
            raise WorkspaceError(
                415,
                "index_unsupported",
                "纯文本文件请使用内置解析器；MinerU 文本通道仅用于 HTML/HTM 网页文档。",
            )

        live_cloud = DEFAULT_MINERU_TRANSPORT is None
        if kind == "pdf":
            return parse_cloud_pdf(
                file_path,
                resolved_name,
                endpoint=cfg.mineru_api_base,
                parse_file=parse_file,
                checkpoint=pdf_checkpoint,
                part_retries=2 if live_cloud else 0,
                adaptive_halve=live_cloud,
            )

        if ext == ".epub":
            from .mineru_pdf import TARGET_PART_BYTES

            if file_path.stat().st_size > TARGET_PART_BYTES:
                from .epub_parser import extract_epub_source

                return extract_epub_source(file_path, filename=resolved_name)
            return parse_file(file_path, resolved_name)

        if kind in ("document", "presentation"):
            from .mineru_pdf import TARGET_PART_BYTES

            file_size = file_path.stat().st_size
            needs_pdf_slice = (
                ext not in MINERU_CLOUD_NATIVE_EXTENSIONS
                or file_size > TARGET_PART_BYTES
            )
            if needs_pdf_slice and ext in _MINERU_CONVERTIBLE_OFFICE_EXTENSIONS:
                from ...office_preview import convert_office_file_to_temp_pdf

                with tempfile.TemporaryDirectory(prefix="examnotebook-mineru-office-") as tmp_dir:
                    pdf_path = Path(tmp_dir) / "converted.pdf"
                    convert_office_file_to_temp_pdf(
                        file_path,
                        ext=ext,
                        output_pdf=pdf_path,
                        max_input_bytes=max(file_size, 256 * 1024 * 1024),
                    )
                    return parse_cloud_pdf(
                        pdf_path,
                        f"{Path(resolved_name).stem}.pdf",
                        endpoint=cfg.mineru_api_base,
                        parse_file=parse_file,
                        checkpoint=pdf_checkpoint,
                        part_retries=2 if live_cloud else 0,
                        adaptive_halve=live_cloud,
                    )

        return parse_file(file_path, resolved_name)
