"""Zero-dependency cross-platform EPUB and HTML parsers with chapter reading support."""

from __future__ import annotations

import html as html_lib
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from ...common import WorkspaceError
from ..contracts import (
    DocxLocator,
    ExtractedSegment,
    ExtractionResult,
    TextLocator,
)

MAX_EPUB_FILE_BYTES = 256 * 1024 * 1024
MAX_EPUB_CHAPTER_BYTES = 8 * 1024 * 1024
MAX_EPUB_CHAPTERS = 1_500
MAX_EPUB_TOTAL_CHARS = 4_000_000
MAX_HTML_FILE_BYTES = 32 * 1024 * 1024
MAX_HTML_TOTAL_CHARS = 2_000_000

_WS_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")


@dataclass(frozen=True, slots=True)
class EpubChapter:
    """One normalized reading chapter extracted from an EPUB spine item."""

    index: int
    chapter_id: str
    href: str
    title: str
    markdown: str
    char_count: int


@dataclass(frozen=True, slots=True)
class EpubBook:
    """Structured EPUB book metadata and ordered chapter list."""

    title: str
    author: str | None
    chapters: list[EpubChapter]


class _HtmlToMarkdownParser(HTMLParser):
    """Lightweight safe HTML/XHTML to clean Markdown converter using stdlib only."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "head"})
    _BLOCK_TAGS = frozenset(
        {
            "p",
            "div",
            "section",
            "article",
            "main",
            "header",
            "footer",
            "aside",
            "nav",
            "blockquote",
            "figure",
            "figcaption",
            "hr",
            "table",
            "tr",
            "dt",
            "dd",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_pre = False
        self._in_title = False
        self._heading_level: int | None = None
        self._heading_buf: list[str] = []
        self._in_list_item = False
        self._in_table_cell = False
        self._table_row: list[str] = []
        self._cell_buf: list[str] = []
        self._out: list[str] = []
        self.page_title: str = ""
        self.first_heading: str = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            if t == "head":
                # Keep <title> readable even inside <head>.
                return
            self._skip_depth += 1
            return
        if t == "title":
            self._in_title = True
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._heading_level = int(t[1])
            self._heading_buf = []
            self._ensure_blank_line()
        elif t == "br":
            if self._in_table_cell:
                self._cell_buf.append(" ")
            else:
                self._out.append("\n")
        elif t == "hr":
            self._ensure_blank_line()
            self._out.append("---\n\n")
        elif t == "pre":
            self._in_pre = True
            self._ensure_blank_line()
            self._out.append("```\n")
        elif t == "li":
            self._in_list_item = True
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
            self._out.append("- ")
        elif t == "blockquote":
            self._ensure_blank_line()
            self._out.append("> ")
        elif t == "tr":
            self._table_row = []
        elif t in ("td", "th"):
            self._in_table_cell = True
            self._cell_buf = []
        elif t in self._BLOCK_TAGS:
            self._ensure_blank_line()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and t != "head":
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if t == "title":
            self._in_title = False
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4", "h5", "h6") and self._heading_level is not None:
            heading_text = _WS_RE.sub(" ", "".join(self._heading_buf)).strip()
            if heading_text:
                if not self.first_heading:
                    self.first_heading = heading_text
                self._out.append(f"{'#' * self._heading_level} {heading_text}\n\n")
            self._heading_level = None
            self._heading_buf = []
        elif t == "pre":
            if self._in_pre:
                if self._out and not self._out[-1].endswith("\n"):
                    self._out.append("\n")
                self._out.append("```\n\n")
                self._in_pre = False
        elif t == "li":
            self._in_list_item = False
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
        elif t in ("td", "th"):
            if self._in_table_cell:
                cell = _WS_RE.sub(" ", "".join(self._cell_buf)).strip().replace("|", "\\|")
                self._table_row.append(cell)
                self._cell_buf = []
                self._in_table_cell = False
        elif t == "tr":
            if self._table_row and any(self._table_row):
                self._out.append("| " + " | ".join(self._table_row) + " |\n")
            self._table_row = []
        elif t in self._BLOCK_TAGS:
            self._ensure_blank_line()

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_title:
            self.page_title += data
            return
        if self._skip_depth > 0:
            return
        if self._heading_level is not None:
            self._heading_buf.append(data)
            return
        if self._in_table_cell:
            self._cell_buf.append(data)
            return
        if self._in_pre:
            self._out.append(data)
            return
        normalized = _WS_RE.sub(" ", data.replace("\n", " "))
        if normalized.strip():
            self._out.append(normalized)
        elif normalized and self._out and not self._out[-1].endswith((" ", "\n")):
            self._out.append(" ")

    def _ensure_blank_line(self) -> None:
        if not self._out:
            return
        tail = "".join(self._out[-2:])
        if tail.endswith("\n\n"):
            return
        if tail.endswith("\n"):
            self._out.append("\n")
        else:
            self._out.append("\n\n")

    def markdown(self) -> str:
        raw = "".join(self._out)
        lines = [line.rstrip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        cleaned = _MULTI_NL_RE.sub("\n\n", "\n".join(lines)).strip()
        return cleaned


def html_to_markdown(raw_html: str) -> tuple[str, str]:
    """Convert raw HTML/XHTML string to (markdown_text, best_title)."""
    parser = _HtmlToMarkdownParser()
    parser.feed(raw_html)
    parser.close()
    title = _WS_RE.sub(" ", html_lib.unescape(parser.first_heading or parser.page_title)).strip()
    return parser.markdown(), title


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _safe_parse_xml(raw: bytes) -> ET.Element:
    if b"<!ENTITY" in raw.upper():
        raise WorkspaceError(415, "unsupported_media_type", "EPUB 清单包含不允许的 XML 实体声明。")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise WorkspaceError(422, "index_parse_failed", "EPUB 内部 XML 结构无效。") from exc


def _resolve_zip_path(base_dir: str, href: str) -> str:
    cleaned = unquote(href.split("#", 1)[0].split("?", 1)[0]).strip()
    joined = posixpath.normpath(posixpath.join(base_dir, cleaned)) if base_dir else posixpath.normpath(cleaned)
    return joined.lstrip("/")


def _read_bounded_member(zf: zipfile.ZipFile, name: str, limit: int) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > limit:
        raise WorkspaceError(413, "index_budget_exceeded", f"EPUB 章节文件 {name} 超出解析大小上限。")
    with zf.open(info, "r") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise WorkspaceError(413, "index_budget_exceeded", f"EPUB 章节文件 {name} 解压体积超出上限。")
    return data


def _extract_toc_titles(
    zf: zipfile.ZipFile,
    opf_dir: str,
    manifest: dict[str, tuple[str, str, str]],
    spine_toc_id: str | None,
) -> dict[str, str]:
    """Build a best-effort map of normalized zip path -> TOC label from EPUB3 nav or EPUB2 NCX."""
    titles: dict[str, str] = {}
    name_set = set(zf.namelist())

    # 1. EPUB 3 nav document (properties contains "nav")
    nav_href: str | None = None
    for _item_id, (href, media_type, props) in manifest.items():
        if "nav" in props.split():
            nav_href = href
            break
    if nav_href:
        nav_path = _resolve_zip_path(opf_dir, nav_href)
        if nav_path in name_set:
            try:
                root = _safe_parse_xml(_read_bounded_member(zf, nav_path, MAX_EPUB_CHAPTER_BYTES))
                nav_dir = posixpath.dirname(nav_path)
                for elem in root.iter():
                    if _strip_ns(elem.tag) == "a":
                        href_attr = elem.attrib.get("href") or ""
                        label = _WS_RE.sub(" ", "".join(elem.itertext())).strip()
                        if href_attr and label:
                            target = _resolve_zip_path(nav_dir, href_attr)
                            titles.setdefault(target, label)
            except WorkspaceError:
                pass

    # 2. EPUB 2 NCX document
    ncx_href: str | None = None
    if spine_toc_id and spine_toc_id in manifest:
        ncx_href = manifest[spine_toc_id][0]
    else:
        for _item_id, (href, media_type, _props) in manifest.items():
            if "dtbncx" in media_type.lower() or href.lower().endswith(".ncx"):
                ncx_href = href
                break
    if ncx_href:
        ncx_path = _resolve_zip_path(opf_dir, ncx_href)
        if ncx_path in name_set:
            try:
                root = _safe_parse_xml(_read_bounded_member(zf, ncx_path, MAX_EPUB_CHAPTER_BYTES))
                ncx_dir = posixpath.dirname(ncx_path)
                for np in root.iter():
                    if _strip_ns(np.tag) != "navpoint":
                        continue
                    label_text = ""
                    src_href = ""
                    for child in np:
                        ctag = _strip_ns(child.tag)
                        if ctag == "navlabel":
                            label_text = _WS_RE.sub(" ", "".join(child.itertext())).strip()
                        elif ctag == "content":
                            src_href = child.attrib.get("src") or ""
                    if label_text and src_href:
                        target = _resolve_zip_path(ncx_dir, src_href)
                        titles.setdefault(target, label_text)
            except WorkspaceError:
                pass

    return titles


def read_epub_book(path: Path | str, *, max_chars: int = MAX_EPUB_TOTAL_CHARS) -> EpubBook:
    """Parse an EPUB file into metadata and ordered Markdown chapters."""
    resolved = Path(path)
    try:
        st = resolved.stat()
    except OSError as exc:
        raise WorkspaceError(422, "index_parse_failed", "无法读取 EPUB 文件。") from exc
    if st.st_size > MAX_EPUB_FILE_BYTES:
        raise WorkspaceError(413, "index_budget_exceeded", "EPUB 文件超出解析体积上限（256 MiB）。")

    try:
        zf = zipfile.ZipFile(resolved, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise WorkspaceError(422, "index_parse_failed", "EPUB 压缩结构损坏，无法解析。") from exc

    with zf:
        names = zf.namelist()
        name_set = set(names)
        if "META-INF/container.xml" not in name_set:
            raise WorkspaceError(422, "index_parse_failed", "EPUB 缺少 META-INF/container.xml。")

        container_root = _safe_parse_xml(_read_bounded_member(zf, "META-INF/container.xml", 2 * 1024 * 1024))
        opf_path = ""
        for elem in container_root.iter():
            if _strip_ns(elem.tag) == "rootfile":
                candidate = (elem.attrib.get("full-path") or "").strip()
                if candidate:
                    opf_path = candidate.lstrip("/")
                    break
        if not opf_path or opf_path not in name_set:
            raise WorkspaceError(422, "index_parse_failed", "EPUB 缺少有效的 OPF 包清单文件。")

        opf_root = _safe_parse_xml(_read_bounded_member(zf, opf_path, 4 * 1024 * 1024))
        opf_dir = posixpath.dirname(opf_path)

        book_title = ""
        book_author: str | None = None
        manifest: dict[str, tuple[str, str, str]] = {}
        spine_ids: list[str] = []
        spine_toc_id: str | None = None

        for child in opf_root:
            tag = _strip_ns(child.tag)
            if tag == "metadata":
                for meta in child.iter():
                    mtag = _strip_ns(meta.tag)
                    text = _WS_RE.sub(" ", "".join(meta.itertext())).strip()
                    if mtag == "title" and text and not book_title:
                        book_title = text
                    elif mtag == "creator" and text and not book_author:
                        book_author = text
            elif tag == "manifest":
                for item in child:
                    if _strip_ns(item.tag) != "item":
                        continue
                    item_id = item.attrib.get("id") or ""
                    href = item.attrib.get("href") or ""
                    media_type = item.attrib.get("media-type") or ""
                    props = item.attrib.get("properties") or ""
                    if item_id and href:
                        manifest[item_id] = (href, media_type, props)
            elif tag == "spine":
                spine_toc_id = child.attrib.get("toc")
                for itemref in child:
                    if _strip_ns(itemref.tag) != "itemref":
                        continue
                    if (itemref.attrib.get("linear") or "yes").lower() == "no":
                        continue
                    idref = itemref.attrib.get("idref") or ""
                    if idref:
                        spine_ids.append(idref)

        toc_titles = _extract_toc_titles(zf, opf_dir, manifest, spine_toc_id)

        # Fallback to all XHTML/HTML items if spine is empty.
        ordered_items: list[tuple[str, str]] = []
        for idref in spine_ids:
            entry = manifest.get(idref)
            if entry is None:
                continue
            href, media_type, _props = entry
            lower_mt = media_type.lower()
            if "html" in lower_mt or href.lower().endswith((".xhtml", ".html", ".htm")):
                ordered_items.append((idref, _resolve_zip_path(opf_dir, href)))
        if not ordered_items:
            for item_id, (href, media_type, _props) in manifest.items():
                lower_mt = media_type.lower()
                if "html" in lower_mt or href.lower().endswith((".xhtml", ".html", ".htm")):
                    ordered_items.append((item_id, _resolve_zip_path(opf_dir, href)))

        chapters: list[EpubChapter] = []
        total_chars = 0
        for chapter_id, member_path in ordered_items[:MAX_EPUB_CHAPTERS]:
            if member_path not in name_set:
                continue
            raw_bytes = _read_bounded_member(zf, member_path, MAX_EPUB_CHAPTER_BYTES)
            raw_text = _decode_text_bytes(raw_bytes)
            md_body, inferred_title = html_to_markdown(raw_text)
            if not md_body:
                continue
            total_chars += len(md_body)
            if total_chars > max_chars:
                raise WorkspaceError(
                    413,
                    "index_budget_exceeded",
                    f"EPUB 提取字符数超出上限（最多 {max_chars} 个字符）。",
                )
            idx = len(chapters) + 1
            title = toc_titles.get(member_path) or inferred_title or f"第 {idx} 章"
            chapters.append(
                EpubChapter(
                    index=idx,
                    chapter_id=chapter_id,
                    href=member_path,
                    title=title[:160],
                    markdown=md_body,
                    char_count=len(md_body),
                )
            )

    return EpubBook(
        title=(book_title or resolved.stem)[:200],
        author=book_author[:160] if book_author else None,
        chapters=chapters,
    )


def extract_epub_source(
    path: Path | str,
    *,
    filename: str | None = None,
    max_chars: int = MAX_EPUB_TOTAL_CHARS,
) -> ExtractionResult:
    """Extract an EPUB book into chapter-level indexed segments with headings."""
    book = read_epub_book(path, max_chars=max_chars)
    segments: list[ExtractedSegment] = []
    for chapter in book.chapters:
        text = chapter.markdown
        if not text:
            continue
        segments.append(
            ExtractedSegment(
                locator=DocxLocator(
                    kind="docx",
                    block_index=chapter.index,
                    object_kind="paragraph",
                    object_label=chapter.title[:160] if chapter.title else None,
                ),
                raw_text=text,
                text=text,
            )
        )
    return ExtractionResult(segments=segments, assets=[])


def extract_html_source(
    path: Path | str,
    *,
    filename: str | None = None,
    max_bytes: int = MAX_HTML_FILE_BYTES,
    max_chars: int = MAX_HTML_TOTAL_CHARS,
) -> ExtractionResult:
    """Extract an HTML/HTM file into clean Markdown line segments."""
    resolved = Path(path)
    try:
        st = resolved.stat()
    except OSError as exc:
        raise WorkspaceError(422, "index_parse_failed", "无法读取 HTML 文件。") from exc
    if st.st_size > max_bytes:
        raise WorkspaceError(413, "index_budget_exceeded", f"HTML 文件超出大小上限（{max_bytes} 字节）。")
    raw = resolved.read_bytes()
    decoded = _decode_text_bytes(raw)
    md_text, _title = html_to_markdown(decoded)
    if not md_text:
        return ExtractionResult(segments=[], assets=[])
    if len(md_text) > max_chars:
        raise WorkspaceError(413, "index_budget_exceeded", f"HTML 提取字符数超出上限（最多 {max_chars} 个字符）。")
    segments: list[ExtractedSegment] = []
    for line_no, line in enumerate(md_text.splitlines(), start=1):
        cleaned = line.strip()
        if not cleaned:
            continue
        segments.append(
            ExtractedSegment(
                locator=TextLocator(kind="text", line_start=line_no, line_end=line_no),
                raw_text=line,
                text=cleaned,
            )
        )
    return ExtractionResult(segments=segments, assets=[])
