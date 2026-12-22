"""Bounded, zero-external-fetch OOXML extraction for PPTX and DOCX with OCR and verified assets."""

from __future__ import annotations

import hashlib
import io
import json
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from PIL import Image

from ..common import WorkspaceError
from .contracts import (
    DocxLocator,
    EvidenceAssetMime,
    ExtractedAsset,
    ExtractedSegment,
    ExtractionResult,
    SlideLocator,
)
from .ocr import (
    DEFAULT_OCR_TIMEOUT_SECONDS,
    MAX_OCR_IMAGE_EDGE,
    MAX_OCR_IMAGE_PIXELS,
    ocr_image_files,
    prepare_ocr_png_from_bytes,
)

MAX_OOXML_BYTES = 32 * 1024 * 1024
MAX_OOXML_ZIP_ENTRIES = 4_000
MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_OOXML_XML_PART_BYTES = 4 * 1024 * 1024
MAX_PPTX_SLIDES = 200
MAX_PPTX_CHARTS = 100
MAX_EMBEDDED_IMAGES = 30
MAX_EMBEDDED_IMAGE_BYTES = 16 * 1024 * 1024
MAX_EMBEDDED_IMAGE_PIXELS = MAX_OCR_IMAGE_PIXELS
MAX_SHAPE_GROUP_DEPTH = 16
MIN_EMBEDDED_IMAGE_EDGE = 16

_NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_NS_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_NS_V = "urn:schemas-microsoft-com:vml"

_EXTERNAL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_GENERIC_IMG_NAME_RE = re.compile(
    r"^(picture|image|img|graphic|shape|图片|图像|对象)\s*\d*$", re.IGNORECASE
)
_CAPTION_PREFIX_RE = re.compile(
    r"^(图|表|示意|流程|fig\.?|figure|chart|diagram|table)\s*[\d一二三四五六七八九十\-–—:.：]",
    re.IGNORECASE,
)
_QUOTED_UNIT_RE = re.compile(r'"([^"\\]{1,24})"')
_CTRL_SINGLE_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")
_CTRL_MULTI_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_HORIZ_SPACE_RE = re.compile(r"[ \t\u00a0]+")

_DIRECT_SERVE_PIL_MIMES: dict[str, EvidenceAssetMime] = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}
_TRANSCODE_TO_PNG_PIL_FORMATS = frozenset({"BMP", "GIF", "TIFF"})
_ALLOWED_RASTER_PIL_FORMATS: tuple[str, ...] = (
    "PNG",
    "JPEG",
    "WEBP",
    "BMP",
    "GIF",
    "TIFF",
)

_BUILTIN_DISP_UNITS: dict[str, str] = {
    "hundreds": "百",
    "thousands": "千",
    "tenThousands": "万",
    "hundredThousands": "十万",
    "millions": "百万",
    "tenMillions": "千万",
    "hundredMillions": "亿",
    "billions": "十亿",
    "trillions": "万亿",
}

_CHART_TYPE_LABELS: dict[str, str] = {
    "barChart": "柱状/条形图",
    "bar3DChart": "三维柱状图",
    "lineChart": "折线图",
    "line3DChart": "三维折线图",
    "pieChart": "饼图",
    "pie3DChart": "三维饼图",
    "doughnutChart": "环形图",
    "areaChart": "面积图",
    "area3DChart": "三维面积图",
    "scatterChart": "散点图",
    "bubbleChart": "气泡图",
    "radarChart": "雷达图",
    "ofPieChart": "复合饼图",
    "stockChart": "股价图",
}


@dataclass(slots=True)
class _PendingImageJob:
    locator_kind: str  # "slide" | "docx"
    slide: int | None
    block_index: int | None
    asset: ExtractedAsset
    label: str | None
    context_text: str
    png_path: Path | None
    is_blank: bool


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _clean_inline(text: str) -> str:
    if not text:
        return ""
    return _HORIZ_SPACE_RE.sub(" ", _CTRL_SINGLE_RE.sub("", text)).strip()


def _clean_multiline(text: str) -> str:
    if not text:
        return ""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    norm = _CTRL_MULTI_RE.sub("", norm)
    out: list[str] = []
    prev_blank = False
    for line in norm.split("\n"):
        compact = _HORIZ_SPACE_RE.sub(" ", line).strip()
        if not compact:
            if out and not prev_blank:
                out.append("")
                prev_blank = True
            continue
        out.append(compact)
        prev_blank = False
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def _trim_label(text: str | None, max_len: int = 120) -> str | None:
    if not text:
        return None
    cleaned = _clean_inline(text)
    if not cleaned:
        return None
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


class _NoDtdTreeBuilder(ET.TreeBuilder):
    """Encoding-aware parser-level TreeBuilder that rejects any XML DOCTYPE/DTD."""

    def __init__(self, part_path: str) -> None:
        super().__init__()
        self._part_path = part_path

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise WorkspaceError(
            422,
            "index_parse_failed",
            f"Office 内部 XML 包含不被允许的 DTD 或实体声明：{self._part_path}",
        )


class _BoundedOoxmlPackage:
    """Read-only bounded ZIP/XML reader enforcing security limits and zero external fetches."""

    def __init__(self, path: Path | io.BytesIO, *, max_bytes: int = MAX_OOXML_BYTES) -> None:
        if isinstance(path, io.BytesIO):
            size = path.getbuffer().nbytes
        else:
            try:
                st = path.stat()
            except OSError as exc:
                raise WorkspaceError(422, "index_parse_failed", "无法读取 Office 原件文件。") from exc
            if not path.is_file():
                raise WorkspaceError(422, "index_parse_failed", "Office 原件路径不是有效文件。")
            size = st.st_size
        if size > max_bytes:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"Office 文档体积超出索引上限（最多 {max_bytes} 字节）。",
            )

        try:
            self._zf = zipfile.ZipFile(path, "r")
        except (zipfile.BadZipFile, OSError, EOFError, zlib.error) as exc:
            raise WorkspaceError(
                422, "index_parse_failed", "Office 文档容器损坏或不是有效的 OOXML 文件。"
            ) from exc

        self._total_read_bytes = 0
        self._entries: dict[str, zipfile.ZipInfo] = {}
        try:
            infos = self._zf.infolist()
            if not infos or len(infos) > MAX_OOXML_ZIP_ENTRIES:
                raise WorkspaceError(
                    413 if len(infos) > MAX_OOXML_ZIP_ENTRIES else 422,
                    "index_budget_exceeded"
                    if len(infos) > MAX_OOXML_ZIP_ENTRIES
                    else "index_parse_failed",
                    "Office 文档内部条目数量超出索引安全上限或为空。",
                )
            total_declared = 0
            for info in infos:
                if info.flag_bits & 0x1:
                    raise WorkspaceError(
                        422, "index_parse_failed", "暂不支持对受密码加密的 Office 文档建立索引。"
                    )
                norm = info.filename.replace("\\", "/")
                if norm.startswith("/") or ".." in Path(norm).parts:
                    raise WorkspaceError(
                        422, "index_parse_failed", "Office 文档内部路径包含非法越界片段。"
                    )
                if norm.lower().endswith("vbaproject.bin"):
                    raise WorkspaceError(
                        415, "index_unsupported", "不支持对包含宏工程的 Office 文档建立索引。"
                    )
                total_declared += max(0, info.file_size)
                if total_declared > MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES * 4:
                    raise WorkspaceError(
                        413,
                        "index_budget_exceeded",
                        "Office 文档解压体积超出索引安全上限。",
                    )
                self._entries[norm] = info
        except Exception:
            self._zf.close()
            raise

    def __enter__(self) -> _BoundedOoxmlPackage:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._zf.close()

    def has_part(self, part_path: str) -> bool:
        return part_path.lstrip("/") in self._entries

    def read_bytes(self, part_path: str, *, max_part_bytes: int) -> bytes:
        norm = part_path.lstrip("/")
        info = self._entries.get(norm)
        if info is None:
            raise KeyError(norm)
        if info.file_size > max_part_bytes:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"Office 内部部件过大，超出安全读取上限：{norm}",
            )
        try:
            with self._zf.open(info, "r") as handle:
                data = handle.read(max_part_bytes + 1)
        except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error) as exc:
            raise WorkspaceError(
                422, "index_parse_failed", f"无法解压读取 Office 内部部件：{norm}"
            ) from exc
        if len(data) > max_part_bytes:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"Office 内部部件实际解压体积超出上限：{norm}",
            )
        self._total_read_bytes += len(data)
        if self._total_read_bytes > MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                "Office 文档累计解析解压体积超出安全上限。",
            )
        return data

    def read_xml(self, part_path: str) -> ET.Element:
        raw = self.read_bytes(part_path, max_part_bytes=MAX_OOXML_XML_PART_BYTES)
        parser = ET.XMLParser(target=_NoDtdTreeBuilder(part_path))
        try:
            return ET.fromstring(raw, parser=parser)
        except WorkspaceError:
            raise
        except ET.ParseError as exc:
            raise WorkspaceError(
                422, "index_parse_failed", f"Office 内部 XML 结构损坏：{part_path}"
            ) from exc

    def read_rels(self, owner_part: str) -> dict[str, tuple[str, str]]:
        """Return internal-only relationships ``rId -> (rel_type, resolved_archive_path)``.

        External relationships (``TargetMode='External'``, remote URI schemes, or
        escaping paths) are strictly ignored and never fetched.
        """
        norm_owner = owner_part.lstrip("/")
        owner_dir = posixpath.dirname(norm_owner)
        owner_name = posixpath.basename(norm_owner)
        rels_path = (
            f"{owner_dir}/_rels/{owner_name}.rels"
            if owner_dir
            else f"_rels/{owner_name}.rels"
        )
        if not self.has_part(rels_path):
            return {}
        root = self.read_xml(rels_path)
        result: dict[str, tuple[str, str]] = {}
        for child in root:
            if _local_name(child.tag) != "Relationship":
                continue
            target_mode = (child.attrib.get("TargetMode") or "").strip().lower()
            if target_mode == "external":
                continue
            rel_id = (child.attrib.get("Id") or "").strip()
            rel_type = (child.attrib.get("Type") or "").strip()
            target = (child.attrib.get("Target") or "").strip().replace("\\", "/")
            if not rel_id or not target:
                continue
            if target.startswith("//") or _EXTERNAL_SCHEME_RE.match(target):
                continue
            # Strip fragment/query if present in internal package references
            target = target.split("#", 1)[0].split("?", 1)[0]
            if not target:
                continue
            if target.startswith("/"):
                resolved = posixpath.normpath(target.lstrip("/"))
            else:
                base = owner_dir or "."
                resolved = posixpath.normpath(posixpath.join(base, target))
            if (
                not resolved
                or resolved == "."
                or resolved.startswith("/")
                or resolved == ".."
                or resolved.startswith("../")
            ):
                continue
            if self.has_part(resolved):
                result[rel_id] = (rel_type, resolved)
        return result


def _decode_and_verify_raster_image(
    raw_bytes: bytes,
    *,
    max_pixels: int | None = None,
) -> tuple[EvidenceAssetMime, bytes, int, int] | None:
    """Validate raster image bytes safely; return ``(mime, safe_bytes, w, h)`` or None.

    Rejects SVG/HTML/XML/EMF/WMF and non-raster payloads cleanly (returns None so
    non-raster vector graphics never fail the document or serve unsafe types).
    """
    if not raw_bytes:
        return None
    effective_max_pixels = (
        MAX_EMBEDDED_IMAGE_PIXELS if max_pixels is None else max_pixels
    )
    head = raw_bytes[:512].lstrip().lower()
    if (
        head.startswith(b"<svg")
        or head.startswith(b"<?xml")
        or head.startswith(b"<!doctype")
        or head.startswith(b"<html")
        or b"<svg" in head[:256]
    ):
        return None

    try:
        with Image.open(io.BytesIO(raw_bytes), formats=_ALLOWED_RASTER_PIL_FORMATS) as im:
            fmt = (im.format or "").upper()
            if fmt not in _DIRECT_SERVE_PIL_MIMES and fmt not in _TRANSCODE_TO_PNG_PIL_FORMATS:
                return None
            width, height = im.size
            if width <= 0 or height <= 0 or width * height > effective_max_pixels:
                return None
            im.load()
            if fmt in _DIRECT_SERVE_PIL_MIMES:
                return _DIRECT_SERVE_PIL_MIMES[fmt], raw_bytes, width, height
            # Transcode safe legacy raster (BMP/GIF/TIFF) into bounded PNG bytes.
            out = io.BytesIO()
            converted = im.convert("RGBA") if "A" in im.getbands() else im.convert("RGB")
            converted.save(out, format="PNG")
            return "image/png", out.getvalue(), width, height
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, EOFError, MemoryError):
        return None


def read_verified_ooxml_asset(
    archive_path: Path,
    *,
    part_path: str,
    expected_sha256: str,
    expected_mime: str,
) -> tuple[bytes, EvidenceAssetMime]:
    """Read and verify a single embedded raster asset from an owned PPTX/DOCX original."""
    if expected_mime not in ("image/png", "image/jpeg", "image/webp"):
        raise WorkspaceError(415, "unsupported_media_type", "不支持返回该证据资源类型。")
    norm_part = part_path.replace("\\", "/").lstrip("/")
    if not norm_part or ".." in Path(norm_part).parts:
        raise WorkspaceError(404, "not_found", "证据图像资源路径无效。")
    with _BoundedOoxmlPackage(archive_path) as pkg:
        try:
            raw_bytes = pkg.read_bytes(norm_part, max_part_bytes=MAX_EMBEDDED_IMAGE_BYTES)
        except KeyError as exc:
            raise WorkspaceError(404, "not_found", "原件中未找到对应的内嵌图像资源。") from exc
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha256:
        raise WorkspaceError(
            409, "asset_mismatch", "证据图像校验与索引记录不一致，请重新建立索引。"
        )
    decoded = _decode_and_verify_raster_image(raw_bytes)
    if decoded is None:
        raise WorkspaceError(415, "unsupported_media_type", "证据图像不是受支持的安全栅格格式。")
    mime, safe_bytes, _w, _h = decoded
    if mime != expected_mime:
        raise WorkspaceError(409, "asset_mismatch", "证据图像格式与索引记录不一致。")
    return safe_bytes, mime


# ---------------------------------------------------------------------------
# OOXML Chart Extraction (shared by PPTX and DOCX)
# ---------------------------------------------------------------------------


def _extract_chart_rich_text(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    texts: list[str] = []
    for node in elem.iter():
        lname = _local_name(node.tag)
        if lname in ("t", "v") and node.text:
            cleaned = _clean_inline(node.text)
            if cleaned:
                texts.append(cleaned)
    return _clean_inline(" ".join(texts))


def _extract_ordered_cache_values(parent: ET.Element | None) -> tuple[list[str], str | None]:
    """Extract ordered values and optional formatCode from a chart str/num ref or lit."""
    if parent is None:
        return [], None

    fmt_code: str | None = None
    for fmt_node in parent.iter():
        if _local_name(fmt_node.tag) == "formatCode" and fmt_node.text:
            fmt_code = fmt_node.text.strip()
            break

    # Multi-level category reference: join levels per idx (e.g. "2025 Q1").
    multi_lvl = next(
        (n for n in parent.iter() if _local_name(n.tag) == "multiLvlStrCache"), None
    )
    if multi_lvl is not None:
        levels: list[dict[int, str]] = []
        max_idx = -1
        for lvl in multi_lvl:
            if _local_name(lvl.tag) != "lvl":
                continue
            mapping: dict[int, str] = {}
            for pt in lvl:
                if _local_name(pt.tag) != "pt":
                    continue
                try:
                    idx = int(pt.attrib.get("idx", "-1"))
                except ValueError:
                    continue
                v_node = next((c for c in pt if _local_name(c.tag) == "v"), None)
                if idx >= 0 and v_node is not None and v_node.text is not None:
                    mapping[idx] = _clean_inline(v_node.text)
                    max_idx = max(max_idx, idx)
            if mapping:
                levels.append(mapping)
        if levels and max_idx >= 0:
            # Outer levels are typically later in OOXML multiLvlStrCache; keep leaf-last readable order.
            ordered: list[str] = []
            for idx in range(max_idx + 1):
                parts = [lvl[idx] for lvl in reversed(levels) if idx in lvl and lvl[idx]]
                ordered.append(" / ".join(parts))
            return ordered, fmt_code

    pts: dict[int, str] = {}
    for node in parent.iter():
        if _local_name(node.tag) != "pt":
            continue
        try:
            idx = int(node.attrib.get("idx", "-1"))
        except ValueError:
            continue
        if idx < 0:
            continue
        v_node = next((c for c in node if _local_name(c.tag) == "v"), None)
        if v_node is not None and v_node.text is not None:
            pts[idx] = _clean_inline(v_node.text)

    if pts:
        return [pts.get(i, "") for i in range(max(pts) + 1)], fmt_code

    # Direct single value fallback (<c:v>)
    v_direct = next((n for n in parent.iter() if _local_name(n.tag) == "v" and n.text), None)
    if v_direct is not None and v_direct.text:
        return [_clean_inline(v_direct.text)], fmt_code
    return [], fmt_code


def _extract_unit_from_format_code(format_code: str | None) -> tuple[bool, str, str]:
    """Return ``(is_percent, prefix_unit, suffix_unit)`` inferred strictly from OOXML numFmt."""
    if not format_code:
        return False, "", ""
    primary = format_code.split(";", 1)[0].strip()
    if not primary or primary.lower() == "general":
        return False, "", ""

    quoted = _QUOTED_UNIT_RE.findall(primary)
    unquoted = _QUOTED_UNIT_RE.sub("", primary)
    is_percent = "%" in unquoted

    prefix = ""
    suffix = ""
    if quoted:
        first_quote_pos = primary.find('"')
        first_num_pos = min(
            (pos for ch in ("0", "#") if (pos := primary.find(ch)) >= 0),
            default=-1,
        )
        if first_num_pos >= 0 and first_quote_pos < first_num_pos:
            prefix = quoted[0].strip()
            if len(quoted) > 1:
                suffix = quoted[-1].strip()
        else:
            suffix = "".join(q.strip() for q in quoted)

    for symbol in ("¥", "￥", "$", "€", "£"):
        if symbol in unquoted and symbol not in prefix and symbol not in suffix:
            prefix = symbol + prefix
            break
    if is_percent and "%" not in suffix:
        suffix = "%" + suffix
    return is_percent, prefix, suffix


def _format_chart_number(
    raw_val: str,
    *,
    format_code: str | None,
    disp_unit_label: str = "",
) -> str:
    cleaned = _clean_inline(raw_val)
    if not cleaned:
        return ""
    is_percent, prefix, suffix = _extract_unit_from_format_code(format_code)
    formatted_num = cleaned
    try:
        dec = Decimal(cleaned)
        if is_percent:
            scaled = dec * Decimal(100)
            formatted_num = format(scaled.normalize(), "f")
            if "." in formatted_num:
                formatted_num = formatted_num.rstrip("0").rstrip(".")
        else:
            # Avoid float noise while keeping exact XML decimal precision
            if "e" in cleaned.lower():
                formatted_num = format(dec.normalize(), "f")
                if "." in formatted_num:
                    formatted_num = formatted_num.rstrip("0").rstrip(".")
    except (InvalidOperation, ValueError):
        return cleaned

    unit_suffix = suffix
    if disp_unit_label and disp_unit_label not in unit_suffix and disp_unit_label not in prefix:
        unit_suffix = f"{unit_suffix}{disp_unit_label}"
    return f"{prefix}{formatted_num}{unit_suffix}"


def _extract_axis_metadata(plot_area: ET.Element) -> dict[str, dict[str, str]]:
    axes: dict[str, dict[str, str]] = {}
    for child in plot_area:
        lname = _local_name(child.tag)
        if lname not in ("catAx", "valAx", "dateAx", "serAx"):
            continue
        ax_id_el = next((c for c in child if _local_name(c.tag) == "axId"), None)
        ax_id = ax_id_el.attrib.get("val", "") if ax_id_el is not None else ""
        title_el = next((c for c in child if _local_name(c.tag) == "title"), None)
        title = _extract_chart_rich_text(title_el)
        num_fmt_el = next((c for c in child if _local_name(c.tag) == "numFmt"), None)
        fmt_code = num_fmt_el.attrib.get("formatCode", "") if num_fmt_el is not None else ""
        disp_unit = ""
        disp_el = next((c for c in child if _local_name(c.tag) == "dispUnits"), None)
        if disp_el is not None:
            lbl_el = next((c for c in disp_el if _local_name(c.tag) == "dispUnitsLbl"), None)
            lbl_text = _extract_chart_rich_text(lbl_el)
            built_in = next((c for c in disp_el if _local_name(c.tag) == "builtInUnit"), None)
            cust = next((c for c in disp_el if _local_name(c.tag) == "custUnit"), None)
            if lbl_text:
                disp_unit = lbl_text
            elif built_in is not None:
                val = built_in.attrib.get("val", "")
                disp_unit = _BUILTIN_DISP_UNITS.get(val, val)
            elif cust is not None and cust.attrib.get("val"):
                disp_unit = f"×{cust.attrib['val']}"
        meta = {
            "kind": lname,
            "title": title,
            "format_code": fmt_code,
            "disp_unit": disp_unit,
        }
        axes[ax_id or f"{lname}_{len(axes)}"] = meta
    return axes


def _extract_chart_xml(chart_root: ET.Element) -> tuple[str | None, str]:
    """Parse an OOXML ``c:chartSpace`` element into ``(chart_title, structured_text)``."""
    chart_el = next((c for c in chart_root if _local_name(c.tag) == "chart"), None)
    if chart_el is None:
        return None, ""

    title_el = next((c for c in chart_el if _local_name(c.tag) == "title"), None)
    chart_title = _extract_chart_rich_text(title_el) or None

    plot_area = next((c for c in chart_el if _local_name(c.tag) == "plotArea"), None)
    if plot_area is None:
        return chart_title, f"[原生图表] 标题：{chart_title}" if chart_title else ""

    axes_by_id = _extract_axis_metadata(plot_area)
    val_axes = [m for m in axes_by_id.values() if m["kind"] == "valAx"]
    cat_axes = [m for m in axes_by_id.values() if m["kind"] in ("catAx", "dateAx")]

    lines: list[str] = []
    chart_types: list[str] = []
    series_lines: list[str] = []

    for child in plot_area:
        lname = _local_name(child.tag)
        if lname not in _CHART_TYPE_LABELS:
            continue
        chart_types.append(_CHART_TYPE_LABELS[lname])
        plot_ax_ids = [
            c.attrib.get("val", "") for c in child if _local_name(c.tag) == "axId"
        ]
        plot_val_axis = next(
            (
                axes_by_id[aid]
                for aid in plot_ax_ids
                if aid in axes_by_id and axes_by_id[aid]["kind"] == "valAx"
            ),
            val_axes[0] if val_axes else None,
        )
        axis_fmt = plot_val_axis["format_code"] if plot_val_axis else ""
        axis_disp_unit = plot_val_axis["disp_unit"] if plot_val_axis else ""

        for ser_idx, ser in enumerate(
            (c for c in child if _local_name(c.tag) == "ser"), start=1
        ):
            tx_el = next((c for c in ser if _local_name(c.tag) == "tx"), None)
            ser_name = _extract_chart_rich_text(tx_el) or f"系列 {ser_idx}"

            cat_el = next(
                (c for c in ser if _local_name(c.tag) in ("cat", "xVal")), None
            )
            val_el = next(
                (c for c in ser if _local_name(c.tag) in ("val", "yVal")), None
            )
            bubble_el = next(
                (c for c in ser if _local_name(c.tag) == "bubbleSize"), None
            )

            cats, _cat_fmt = _extract_ordered_cache_values(cat_el)
            vals, val_fmt = _extract_ordered_cache_values(val_el)
            bubbles, _bubble_fmt = _extract_ordered_cache_values(bubble_el)
            effective_fmt = val_fmt or axis_fmt

            pairs: list[str] = []
            count = max(len(cats), len(vals))
            for i in range(count):
                cat_label = cats[i] if i < len(cats) and cats[i] else f"项{i + 1}"
                raw_v = vals[i] if i < len(vals) else ""
                if not raw_v:
                    continue
                fmt_v = _format_chart_number(
                    raw_v,
                    format_code=effective_fmt,
                    disp_unit_label=axis_disp_unit,
                )
                if i < len(bubbles) and bubbles[i]:
                    pairs.append(f"{cat_label}={fmt_v}（气泡={bubbles[i]}）")
                else:
                    pairs.append(f"{cat_label}={fmt_v}")

            if pairs:
                series_lines.append(f"系列「{ser_name}」：" + "，".join(pairs))
            elif ser_name:
                series_lines.append(f"系列「{ser_name}」")

    if not chart_title and not series_lines:
        return None, ""

    type_note = " / ".join(dict.fromkeys(chart_types))
    header_parts = ["[原生图表]"]
    if chart_title:
        header_parts.append(f"图表标题：{chart_title}")
    if type_note:
        header_parts.append(f"类型：{type_note}")
    lines.append(" ".join(header_parts))

    axis_notes: list[str] = []
    for axis in cat_axes:
        if axis["title"]:
            axis_notes.append(f"分类轴：{axis['title']}")
    for axis in val_axes:
        parts = []
        if axis["title"]:
            parts.append(axis["title"])
        if axis["disp_unit"] and axis["disp_unit"] not in axis["title"]:
            parts.append(f"显示单位：{axis['disp_unit']}")
        if parts:
            axis_notes.append("数值轴：" + "，".join(parts))
    if axis_notes:
        lines.append("；".join(dict.fromkeys(axis_notes)))

    lines.extend(series_lines)
    return chart_title, _clean_multiline("\n".join(lines))


# ---------------------------------------------------------------------------
# PPTX Extraction
# ---------------------------------------------------------------------------


def _extract_drawingml_paragraphs(tx_body: ET.Element | None) -> str:
    if tx_body is None:
        return ""
    paragraphs: list[str] = []
    for p in tx_body:
        if _local_name(p.tag) != "p":
            continue
        runs: list[str] = []
        for node in p.iter():
            lname = _local_name(node.tag)
            if lname == "t" and node.text:
                runs.append(node.text)
            elif lname == "br":
                runs.append("\n")
            elif lname == "tab":
                runs.append("\t")
        para_text = _clean_multiline("".join(runs))
        if para_text:
            paragraphs.append(para_text)
    return "\n".join(paragraphs)


def _extract_drawingml_table(tbl: ET.Element) -> str:
    rows_out: list[str] = []
    for tr in tbl:
        if _local_name(tr.tag) != "tr":
            continue
        cells: list[str] = []
        for tc in tr:
            if _local_name(tc.tag) != "tc":
                continue
            tx_body = next((c for c in tc if _local_name(c.tag) == "txBody"), None)
            cell_text = _clean_inline(_extract_drawingml_paragraphs(tx_body))
            cells.append(cell_text)
        if any(cells):
            rows_out.append(" | ".join(cells))
    return "\n".join(rows_out)


def _extract_shape_label(nv_elem: ET.Element | None) -> str | None:
    if nv_elem is None:
        return None
    cnv = next((c for c in nv_elem if _local_name(c.tag) == "cNvPr"), None)
    if cnv is None:
        return None
    for attr in ("descr", "title", "name"):
        val = _clean_inline(cnv.attrib.get(attr, ""))
        if val and not _GENERIC_IMG_NAME_RE.match(val):
            return _trim_label(val)
    return None


def _is_title_shape(sp: ET.Element) -> bool:
    for node in sp.iter():
        if _local_name(node.tag) == "ph":
            ph_type = (node.attrib.get("type") or "").lower()
            if ph_type in ("title", "ctrtitle", "subtitle"):
                return True
    return False


def _is_slide_number_placeholder(sp: ET.Element) -> bool:
    for node in sp.iter():
        if _local_name(node.tag) == "ph":
            ph_type = (node.attrib.get("type") or "").lower()
            if ph_type in ("sldnum", "dt", "ftr", "hdr"):
                return True
    return False


def _collect_pptx_slide_elements(
    container: ET.Element,
    *,
    depth: int,
    text_blocks: list[tuple[bool, str]],
    tables: list[tuple[str | None, str]],
    chart_rids: list[tuple[str | None, str]],
    image_rids: list[tuple[str | None, str]],
) -> None:
    if depth > MAX_SHAPE_GROUP_DEPTH:
        return
    for child in container:
        lname = _local_name(child.tag)
        if lname == "grpSp":
            _collect_pptx_slide_elements(
                child,
                depth=depth + 1,
                text_blocks=text_blocks,
                tables=tables,
                chart_rids=chart_rids,
                image_rids=image_rids,
            )
            continue
        if lname == "sp":
            if _is_slide_number_placeholder(child):
                continue
            tx_body = next((c for c in child if _local_name(c.tag) == "txBody"), None)
            text = _extract_drawingml_paragraphs(tx_body)
            if text:
                text_blocks.append((_is_title_shape(child), text))
            # Check for embedded blip image fill inside a shape (r:embed only; ignore r:link)
            sp_label = _extract_shape_label(
                next((c for c in child if _local_name(c.tag) == "nvSpPr"), None)
            )
            for node in child.iter():
                if _local_name(node.tag) == "blip":
                    embed_id = node.attrib.get(f"{{{_NS_R}}}embed")
                    if embed_id:
                        image_rids.append((sp_label or _trim_label(text), embed_id))
            continue
        if lname == "pic":
            pic_label = _extract_shape_label(
                next((c for c in child if _local_name(c.tag) == "nvPicPr"), None)
            )
            for node in child.iter():
                if _local_name(node.tag) == "blip":
                    embed_id = node.attrib.get(f"{{{_NS_R}}}embed")
                    if embed_id:
                        image_rids.append((pic_label, embed_id))
                        break
            continue
        if lname == "graphicFrame":
            frame_label = _extract_shape_label(
                next((c for c in child if _local_name(c.tag) == "nvGraphicFramePr"), None)
            )
            for node in child.iter():
                node_lname = _local_name(node.tag)
                if node_lname == "tbl":
                    tbl_text = _extract_drawingml_table(node)
                    if tbl_text:
                        tables.append((frame_label, tbl_text))
                elif node_lname == "chart":
                    chart_rid = node.attrib.get(f"{{{_NS_R}}}id")
                    if chart_rid:
                        chart_rids.append((frame_label, chart_rid))


def _choose_slide_caption_context(
    slide_title: str | None, text_blocks: list[tuple[bool, str]]
) -> list[str]:
    captions: list[str] = []
    if slide_title:
        captions.append(slide_title)
    for is_title, txt in text_blocks:
        if is_title:
            continue
        for line in txt.split("\n"):
            compact = _clean_inline(line)
            if compact and _CAPTION_PREFIX_RE.match(compact) and compact not in captions:
                captions.append(compact)
    return captions[:2]


def _slide_targets(pkg: _BoundedOoxmlPackage) -> list[str]:
    if not pkg.has_part("ppt/presentation.xml"):
        raise WorkspaceError(
            422, "index_parse_failed", "PPTX 缺少主演示文稿部件 ppt/presentation.xml。"
        )
    pres_root = pkg.read_xml("ppt/presentation.xml")
    pres_rels = pkg.read_rels("ppt/presentation.xml")

    slide_targets: list[str] = []
    sld_id_lst = next(
        (n for n in pres_root.iter() if _local_name(n.tag) == "sldIdLst"),
        None,
    )
    if sld_id_lst is not None:
        for sld_id in sld_id_lst:
            if _local_name(sld_id.tag) != "sldId":
                continue
            rid = sld_id.attrib.get(f"{{{_NS_R}}}id")
            if rid and rid in pres_rels:
                _rel_type, target = pres_rels[rid]
                if target not in slide_targets:
                    slide_targets.append(target)

    if len(slide_targets) > MAX_PPTX_SLIDES:
        raise WorkspaceError(
            413,
            "index_budget_exceeded",
            f"PPTX 幻灯片页数（{len(slide_targets)} 页）超出索引上限（最多 {MAX_PPTX_SLIDES} 页）。",
        )
    return slide_targets


def extract_ooxml_attachment(raw: bytes, ext: str, limit: int) -> tuple[str, bool]:
    """Only read paragraph text. Never run converters, OCR or resolve external links."""
    parts: list[str] = []
    size = 0
    with _BoundedOoxmlPackage(io.BytesIO(raw)) as pkg:
        paths = ["word/document.xml"] if ext == ".docx" else _slide_targets(pkg)
        for path in paths:
            if not pkg.has_part(path):
                raise WorkspaceError(422, "invalid_input", "Office 附件缺少正文部件。")
            root = pkg.read_xml(path)
            for paragraph in root.iter():
                if _local_name(paragraph.tag) != "p":
                    continue
                text = "".join(n.text or "" for n in paragraph.iter() if _local_name(n.tag) == "t").strip()
                if text:
                    size += len(text) + int(bool(parts))
                    parts.append(text)
                    if size > limit:
                        return "\n".join(parts)[:limit], True
    if not parts:
        raise WorkspaceError(422, "invalid_input", "Office 附件未提取到正文，请改用截图或上传至课程资料。")
    return "\n".join(parts), False


def _extract_pptx_bundle(
    path: Path,
    *,
    max_bytes: int,
    max_chars: int,
    timeout_seconds: float,
) -> ExtractionResult:
    segments: list[ExtractedSegment] = []
    assets: list[ExtractedAsset] = []
    pending_images: list[_PendingImageJob] = []
    seen_asset_ids: set[str] = set()
    total_chars = 0
    total_charts = 0

    def check_char_budget(text: str) -> None:
        nonlocal total_chars
        total_chars += len(text)
        if total_chars > max_chars:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
            )

    with tempfile.TemporaryDirectory(prefix="sn-pptx-ocr-") as temp_dir:
        temp_root = Path(temp_dir)
        with _BoundedOoxmlPackage(path, max_bytes=max_bytes) as pkg:
            slide_targets = _slide_targets(pkg)
            for slide_no, slide_part in enumerate(slide_targets, start=1):
                slide_root = pkg.read_xml(slide_part)
                slide_rels = pkg.read_rels(slide_part)
                sp_tree = next(
                    (n for n in slide_root.iter() if _local_name(n.tag) == "spTree"),
                    None,
                )
                if sp_tree is None:
                    continue

                text_blocks: list[tuple[bool, str]] = []
                tables: list[tuple[str | None, str]] = []
                chart_rids: list[tuple[str | None, str]] = []
                image_rids: list[tuple[str | None, str]] = []

                _collect_pptx_slide_elements(
                    sp_tree,
                    depth=0,
                    text_blocks=text_blocks,
                    tables=tables,
                    chart_rids=chart_rids,
                    image_rids=image_rids,
                )

                slide_title: str | None = None
                for is_title, txt in text_blocks:
                    if is_title:
                        slide_title = _trim_label(txt.split("\n", 1)[0])
                        break
                if slide_title is None and text_blocks:
                    first_line = _clean_inline(text_blocks[0][1].split("\n", 1)[0])
                    if 1 <= len(first_line) <= 80:
                        slide_title = _trim_label(first_line)

                # 1) Native slide text
                if text_blocks:
                    combined_text = _clean_multiline("\n\n".join(txt for _, txt in text_blocks))
                    if combined_text:
                        check_char_budget(combined_text)
                        segments.append(
                            ExtractedSegment(
                                locator=SlideLocator(
                                    kind="slide",
                                    slide=slide_no,
                                    object_kind="text",
                                    object_label=slide_title,
                                ),
                                raw_text=combined_text,
                                text=combined_text,
                            )
                        )

                # 2) Native slide tables
                for tbl_idx, (tbl_label, tbl_text) in enumerate(tables, start=1):
                    label = tbl_label or slide_title or f"表格 {tbl_idx}"
                    prefixed = f"[幻灯片表格] {label}\n{tbl_text}" if label else f"[幻灯片表格]\n{tbl_text}"
                    cleaned = _clean_multiline(prefixed)
                    if cleaned:
                        check_char_budget(cleaned)
                        segments.append(
                            ExtractedSegment(
                                locator=SlideLocator(
                                    kind="slide",
                                    slide=slide_no,
                                    object_kind="table",
                                    object_label=_trim_label(label),
                                ),
                                raw_text=cleaned,
                                text=cleaned,
                            )
                        )

                # 3) Native OOXML charts
                for chart_idx, (frame_label, chart_rid) in enumerate(chart_rids, start=1):
                    if chart_rid not in slide_rels:
                        continue
                    total_charts += 1
                    if total_charts > MAX_PPTX_CHARTS:
                        raise WorkspaceError(
                            413,
                            "index_budget_exceeded",
                            f"PPTX 图表数量超出索引上限（最多 {MAX_PPTX_CHARTS} 个）。",
                        )
                    _rel_type, chart_part = slide_rels[chart_rid]
                    chart_root = pkg.read_xml(chart_part)
                    chart_title, chart_text = _extract_chart_xml(chart_root)
                    if chart_text:
                        best_label = _trim_label(chart_title or frame_label or slide_title or f"图表 {chart_idx}")
                        if slide_title and slide_title not in chart_text:
                            chart_text = f"幻灯片：{slide_title}\n{chart_text}"
                        check_char_budget(chart_text)
                        segments.append(
                            ExtractedSegment(
                                locator=SlideLocator(
                                    kind="slide",
                                    slide=slide_no,
                                    object_kind="chart",
                                    object_label=best_label,
                                ),
                                raw_text=chart_text,
                                text=chart_text,
                            )
                        )

                # 4) Embedded slide images (internal r:embed only; never fetch external links)
                nearby_captions = _choose_slide_caption_context(slide_title, text_blocks)
                for img_idx, (pic_label, embed_rid) in enumerate(image_rids, start=1):
                    if len(pending_images) >= MAX_EMBEDDED_IMAGES:
                        break
                    if embed_rid not in slide_rels:
                        continue
                    _rel_type, media_part = slide_rels[embed_rid]
                    try:
                        raw_img = pkg.read_bytes(
                            media_part, max_part_bytes=MAX_EMBEDDED_IMAGE_BYTES
                        )
                    except (KeyError, WorkspaceError):
                        continue
                    decoded = _decode_and_verify_raster_image(raw_img)
                    if decoded is None:
                        continue
                    mime, safe_bytes, width, height = decoded
                    if min(width, height) < MIN_EMBEDDED_IMAGE_EDGE:
                        continue
                    raw_sha = hashlib.sha256(raw_img).hexdigest()
                    asset_id = f"ppt_s{slide_no}_i{img_idx}_{raw_sha[:12]}"
                    if asset_id in seen_asset_ids:
                        continue
                    seen_asset_ids.add(asset_id)

                    best_label = _trim_label(
                        pic_label
                        or (nearby_captions[-1] if len(nearby_captions) > 1 else None)
                        or slide_title
                        or f"第 {slide_no} 页图片 {img_idx}"
                    )
                    context_parts: list[str] = []
                    for cap in nearby_captions:
                        if cap not in context_parts:
                            context_parts.append(cap)
                    if pic_label and pic_label not in context_parts:
                        context_parts.append(pic_label)

                    asset = ExtractedAsset(
                        asset_id=asset_id,
                        part_path=media_part,
                        mime=mime,
                        sha256=raw_sha,
                        width=width,
                        height=height,
                        location_json=json.dumps(
                            {
                                "kind": "slide",
                                "slide": slide_no,
                                "object_kind": "image",
                                "object_label": best_label,
                            },
                            ensure_ascii=False,
                        ),
                    )
                    assets.append(asset)

                    ocr_png = temp_root / f"{asset_id}.png"
                    try:
                        _w, _h, is_blank = prepare_ocr_png_from_bytes(
                            safe_bytes,
                            ocr_png,
                            max_pixels=MAX_EMBEDDED_IMAGE_PIXELS,
                            max_edge=MAX_OCR_IMAGE_EDGE,
                        )
                    except WorkspaceError:
                        is_blank = True
                        ocr_png = None

                    pending_images.append(
                        _PendingImageJob(
                            locator_kind="slide",
                            slide=slide_no,
                            block_index=None,
                            asset=asset,
                            label=best_label,
                            context_text="；".join(context_parts),
                            png_path=None if is_blank else ocr_png,
                            is_blank=is_blank,
                        )
                    )

                # 5) Optional speaker notes
                for rel_type, notes_part in slide_rels.values():
                    if not rel_type.endswith("/notesSlide"):
                        continue
                    try:
                        notes_root = pkg.read_xml(notes_part)
                    except WorkspaceError:
                        continue
                    notes_tree = next(
                        (n for n in notes_root.iter() if _local_name(n.tag) == "spTree"),
                        None,
                    )
                    if notes_tree is None:
                        continue
                    notes_texts: list[str] = []
                    for node in notes_tree:
                        if _local_name(node.tag) != "sp" or _is_slide_number_placeholder(node):
                            continue
                        tx_body = next((c for c in node if _local_name(c.tag) == "txBody"), None)
                        t = _extract_drawingml_paragraphs(tx_body)
                        if t:
                            notes_texts.append(t)
                    notes_joined = _clean_multiline("\n".join(notes_texts))
                    if notes_joined:
                        notes_seg = f"[演讲者备注]\n{notes_joined}"
                        check_char_budget(notes_seg)
                        segments.append(
                            ExtractedSegment(
                                locator=SlideLocator(
                                    kind="slide",
                                    slide=slide_no,
                                    object_kind="text",
                                    object_label=_trim_label(
                                        f"{slide_title} · 备注" if slide_title else "演讲者备注"
                                    ),
                                ),
                                raw_text=notes_seg,
                                text=notes_seg,
                            )
                        )
                    break

        # Run single bounded batch Windows OCR across all non-blank embedded images.
        _append_ocr_image_segments(
            pending_images=pending_images,
            segments=segments,
            check_char_budget=check_char_budget,
            timeout_seconds=timeout_seconds,
        )

    # Sort segments stably by slide order while preserving intra-slide order
    segments.sort(
        key=lambda seg: (
            seg.locator.slide if isinstance(seg.locator, SlideLocator) else 0,
        )
    )
    return ExtractionResult(segments=segments, assets=assets)


# ---------------------------------------------------------------------------
# DOCX Extraction
# ---------------------------------------------------------------------------


def _extract_docx_paragraph_text(p: ET.Element) -> str:
    parts: list[str] = []
    for node in p.iter():
        lname = _local_name(node.tag)
        if lname == "t" and node.text:
            parts.append(node.text)
        elif lname == "tab":
            parts.append("\t")
        elif lname in ("br", "cr"):
            parts.append("\n")
    return _clean_multiline("".join(parts))


def _docx_paragraph_style(p: ET.Element) -> str:
    ppr = next((c for c in p if _local_name(c.tag) == "pPr"), None)
    if ppr is None:
        return ""
    pstyle = next((c for c in ppr if _local_name(c.tag) == "pStyle"), None)
    if pstyle is None:
        return ""
    return (pstyle.attrib.get(f"{{{_NS_W}}}val") or "").strip()


def _is_docx_heading_style(style_name: str) -> bool:
    low = style_name.lower()
    return (
        low.startswith("heading")
        or low.startswith("title")
        or low in {"1", "2", "3", "4"}
        or "标题" in style_name
    )


def _is_docx_caption_style(style_name: str) -> bool:
    low = style_name.lower()
    return "caption" in low or "题注" in style_name or "图注" in style_name


def _extract_docx_drawings(elem: ET.Element) -> tuple[list[tuple[str | None, str]], list[tuple[str | None, str]]]:
    """Return ``(embedded_image_rids, chart_rids)`` inside a DOCX paragraph or cell.

    Strictly extracts internal ``r:embed`` / internal ``v:imagedata`` references
    and ignores external ``r:link`` targets.
    """
    images: list[tuple[str | None, str]] = []
    charts: list[tuple[str | None, str]] = []

    for node in elem.iter():
        lname = _local_name(node.tag)
        if lname == "drawing":
            label: str | None = None
            for sub in node.iter():
                sub_lname = _local_name(sub.tag)
                if sub_lname in ("docPr", "cNvPr"):
                    for attr in ("descr", "title", "name"):
                        cand = _clean_inline(sub.attrib.get(attr, ""))
                        if cand and not _GENERIC_IMG_NAME_RE.match(cand):
                            label = _trim_label(cand)
                            break
                    if label:
                        break
            for sub in node.iter():
                sub_lname = _local_name(sub.tag)
                if sub_lname == "blip":
                    embed_id = sub.attrib.get(f"{{{_NS_R}}}embed")
                    if embed_id:
                        images.append((label, embed_id))
                elif sub_lname == "chart":
                    chart_id = sub.attrib.get(f"{{{_NS_R}}}id")
                    if chart_id:
                        charts.append((label, chart_id))
        elif lname == "imagedata":
            rid = node.attrib.get(f"{{{_NS_R}}}id")
            if rid:
                title = _clean_inline(node.attrib.get(f"{{{_NS_V}}}title", "") or node.attrib.get("title", ""))
                lbl = _trim_label(title) if title and not _GENERIC_IMG_NAME_RE.match(title) else None
                images.append((lbl, rid))

    return images, charts


def _iter_docx_body_blocks(container: ET.Element) -> list[ET.Element]:
    blocks: list[ET.Element] = []
    for child in container:
        lname = _local_name(child.tag)
        if lname in ("p", "tbl"):
            blocks.append(child)
        elif lname == "sdt":
            sdt_content = next((c for c in child if _local_name(c.tag) == "sdtContent"), None)
            if sdt_content is not None:
                blocks.extend(_iter_docx_body_blocks(sdt_content))
    return blocks


def _extract_docx_table_text(tbl: ET.Element) -> str:
    rows_out: list[str] = []
    for tr in tbl:
        if _local_name(tr.tag) != "tr":
            continue
        cells: list[str] = []
        for tc in tr:
            if _local_name(tc.tag) != "tc":
                continue
            cell_paras = [
                _extract_docx_paragraph_text(c)
                for c in tc
                if _local_name(c.tag) == "p"
            ]
            cell_text = _clean_inline(" ".join(p for p in cell_paras if p))
            cells.append(cell_text)
        if any(cells):
            rows_out.append(" | ".join(cells))
    return "\n".join(rows_out)


def _extract_docx_bundle(
    path: Path,
    *,
    max_bytes: int,
    max_chars: int,
    timeout_seconds: float,
) -> ExtractionResult:
    segments: list[ExtractedSegment] = []
    assets: list[ExtractedAsset] = []
    pending_images: list[_PendingImageJob] = []
    seen_asset_ids: set[str] = set()
    total_chars = 0
    total_charts = 0

    def check_char_budget(text: str) -> None:
        nonlocal total_chars
        total_chars += len(text)
        if total_chars > max_chars:
            raise WorkspaceError(
                413,
                "index_budget_exceeded",
                f"资料提取字符数超出上限（最多 {max_chars} 个字符）。",
            )

    with tempfile.TemporaryDirectory(prefix="sn-docx-ocr-") as temp_dir:
        temp_root = Path(temp_dir)
        with _BoundedOoxmlPackage(path, max_bytes=max_bytes) as pkg:
            if not pkg.has_part("word/document.xml"):
                raise WorkspaceError(
                    422, "index_parse_failed", "DOCX 缺少主文档部件 word/document.xml。"
                )
            doc_root = pkg.read_xml("word/document.xml")
            doc_rels = pkg.read_rels("word/document.xml")
            body = next((c for c in doc_root if _local_name(c.tag) == "body"), None)
            if body is None:
                return ExtractionResult(segments=[], assets=[])

            blocks = _iter_docx_body_blocks(body)
            # Pre-scan paragraphs so images can accurately attach adjacent caption paragraphs.
            block_meta: list[dict[str, Any]] = []
            for idx, elem in enumerate(blocks, start=1):
                lname = _local_name(elem.tag)
                if lname == "p":
                    text = _extract_docx_paragraph_text(elem)
                    style = _docx_paragraph_style(elem)
                    imgs, charts = _extract_docx_drawings(elem)
                    block_meta.append(
                        {
                            "block_index": idx,
                            "kind": "p",
                            "text": text,
                            "style": style,
                            "is_heading": _is_docx_heading_style(style),
                            "is_caption": _is_docx_caption_style(style)
                            or bool(text and _CAPTION_PREFIX_RE.match(text)),
                            "images": imgs,
                            "charts": charts,
                        }
                    )
                else:
                    tbl_text = _extract_docx_table_text(elem)
                    imgs, charts = _extract_docx_drawings(elem)
                    block_meta.append(
                        {
                            "block_index": idx,
                            "kind": "tbl",
                            "text": tbl_text,
                            "style": "",
                            "is_heading": False,
                            "is_caption": False,
                            "images": imgs,
                            "charts": charts,
                        }
                    )

            def find_nearby_caption(pos: int) -> str | None:
                # Prefer an explicit following caption paragraph, then preceding caption paragraph.
                for offset in (1, -1):
                    neighbor_idx = pos + offset
                    if 0 <= neighbor_idx < len(block_meta):
                        nb = block_meta[neighbor_idx]
                        if nb["kind"] == "p" and nb["text"] and nb["is_caption"]:
                            return _trim_label(nb["text"])
                # Fallback: immediately adjacent short single-line text label (<= 100 chars).
                for offset in (1, -1):
                    neighbor_idx = pos + offset
                    if 0 <= neighbor_idx < len(block_meta):
                        nb = block_meta[neighbor_idx]
                        if (
                            nb["kind"] == "p"
                            and nb["text"]
                            and not nb["images"]
                            and len(nb["text"]) <= 100
                        ):
                            return _trim_label(nb["text"])
                return None

            current_heading: str | None = None
            table_ordinal = 0

            for pos, meta in enumerate(block_meta):
                block_index = int(meta["block_index"])
                if meta["kind"] == "p":
                    text = str(meta["text"])
                    if meta["is_heading"] and text:
                        current_heading = _trim_label(text)
                    if text:
                        check_char_budget(text)
                        segments.append(
                            ExtractedSegment(
                                locator=DocxLocator(
                                    kind="docx",
                                    block_index=block_index,
                                    object_kind="paragraph",
                                    object_label=current_heading,
                                ),
                                raw_text=text,
                                text=text,
                            )
                        )
                else:
                    table_ordinal += 1
                    tbl_text = str(meta["text"])
                    if tbl_text:
                        caption = find_nearby_caption(pos)
                        label = _trim_label(caption or current_heading or f"表格 {table_ordinal}")
                        prefixed = f"[Word 表格] {label}\n{tbl_text}" if label else f"[Word 表格]\n{tbl_text}"
                        cleaned = _clean_multiline(prefixed)
                        check_char_budget(cleaned)
                        segments.append(
                            ExtractedSegment(
                                locator=DocxLocator(
                                    kind="docx",
                                    block_index=block_index,
                                    object_kind="table",
                                    object_label=label,
                                ),
                                raw_text=cleaned,
                                text=cleaned,
                            )
                        )

                # Native charts embedded in DOCX
                for chart_idx, (chart_label, chart_rid) in enumerate(meta["charts"], start=1):
                    if chart_rid not in doc_rels:
                        continue
                    total_charts += 1
                    if total_charts > MAX_PPTX_CHARTS:
                        raise WorkspaceError(
                            413,
                            "index_budget_exceeded",
                            f"Word 图表数量超出索引上限（最多 {MAX_PPTX_CHARTS} 个）。",
                        )
                    _rel_type, chart_part = doc_rels[chart_rid]
                    chart_root = pkg.read_xml(chart_part)
                    chart_title, chart_text = _extract_chart_xml(chart_root)
                    if chart_text:
                        best_label = _trim_label(
                            chart_title or chart_label or current_heading or f"图表 {chart_idx}"
                        )
                        check_char_budget(chart_text)
                        segments.append(
                            ExtractedSegment(
                                locator=DocxLocator(
                                    kind="docx",
                                    block_index=block_index,
                                    object_kind="chart",
                                    object_label=best_label,
                                ),
                                raw_text=chart_text,
                                text=chart_text,
                            )
                        )

                # Embedded images in DOCX (internal r:embed only; never guess page numbers)
                if meta["images"]:
                    nearby_caption = find_nearby_caption(pos)
                    same_block_text = _trim_label(str(meta["text"]), 120) if meta["kind"] == "p" else None
                    for img_idx, (doc_img_label, embed_rid) in enumerate(
                        meta["images"], start=1
                    ):
                        if len(pending_images) >= MAX_EMBEDDED_IMAGES:
                            break
                        if embed_rid not in doc_rels:
                            continue
                        _rel_type, media_part = doc_rels[embed_rid]
                        try:
                            raw_img = pkg.read_bytes(
                                media_part, max_part_bytes=MAX_EMBEDDED_IMAGE_BYTES
                            )
                        except (KeyError, WorkspaceError):
                            continue
                        decoded = _decode_and_verify_raster_image(raw_img)
                        if decoded is None:
                            continue
                        mime, safe_bytes, width, height = decoded
                        if min(width, height) < MIN_EMBEDDED_IMAGE_EDGE:
                            continue
                        raw_sha = hashlib.sha256(raw_img).hexdigest()
                        asset_id = f"docx_b{block_index}_i{img_idx}_{raw_sha[:12]}"
                        if asset_id in seen_asset_ids:
                            continue
                        seen_asset_ids.add(asset_id)

                        best_label = _trim_label(
                            nearby_caption
                            or doc_img_label
                            or same_block_text
                            or current_heading
                            or f"文档第 {block_index} 处图片"
                        )
                        context_parts: list[str] = []
                        for candidate in (current_heading, nearby_caption, doc_img_label, same_block_text):
                            if candidate and candidate not in context_parts:
                                context_parts.append(candidate)

                        asset = ExtractedAsset(
                            asset_id=asset_id,
                            part_path=media_part,
                            mime=mime,
                            sha256=raw_sha,
                            width=width,
                            height=height,
                            location_json=json.dumps(
                                {
                                    "kind": "docx",
                                    "block_index": block_index,
                                    "object_kind": "image",
                                    "object_label": best_label,
                                },
                                ensure_ascii=False,
                            ),
                        )
                        assets.append(asset)

                        ocr_png = temp_root / f"{asset_id}.png"
                        try:
                            _w, _h, is_blank = prepare_ocr_png_from_bytes(
                                safe_bytes,
                                ocr_png,
                                max_pixels=MAX_EMBEDDED_IMAGE_PIXELS,
                                max_edge=MAX_OCR_IMAGE_EDGE,
                            )
                        except WorkspaceError:
                            is_blank = True
                            ocr_png = None

                        pending_images.append(
                            _PendingImageJob(
                                locator_kind="docx",
                                slide=None,
                                block_index=block_index,
                                asset=asset,
                                label=best_label,
                                context_text="；".join(context_parts),
                                png_path=None if is_blank else ocr_png,
                                is_blank=is_blank,
                            )
                        )

        _append_ocr_image_segments(
            pending_images=pending_images,
            segments=segments,
            check_char_budget=check_char_budget,
            timeout_seconds=timeout_seconds,
        )

    segments.sort(
        key=lambda seg: (
            seg.locator.block_index if isinstance(seg.locator, DocxLocator) else 0,
        )
    )
    return ExtractionResult(segments=segments, assets=assets)


def _append_ocr_image_segments(
    *,
    pending_images: list[_PendingImageJob],
    segments: list[ExtractedSegment],
    check_char_budget,
    timeout_seconds: float,
) -> None:
    if not pending_images:
        return

    ocr_paths = [job.png_path for job in pending_images if job.png_path is not None]
    ocr_batch = (
        ocr_image_files(ocr_paths, timeout_seconds=timeout_seconds)
        if ocr_paths
        else None
    )

    for job in pending_images:
        ocr_text = ""
        if ocr_batch is not None and ocr_batch.available and job.png_path is not None:
            res = ocr_batch.results.get(str(job.png_path.resolve()))
            if res is not None and res.ok and res.text:
                ocr_text = res.text

        lines: list[str] = []
        if job.context_text:
            lines.append(f"[内嵌图片] {job.context_text}")
        else:
            lines.append("[内嵌图片]")

        if ocr_text:
            lines.append(ocr_text)
            lines.append("（OCR识别，精确数值与图示关系请核对原图）")
        elif job.context_text:
            if ocr_batch is not None and not ocr_batch.available:
                lines.append("（本地 OCR 不可用，请打开原图查看）")
            else:
                lines.append("（未识别出清晰文字，请打开原图查看）")
        else:
            # No OCR text and no meaningful nearby label -> skip noisy blank/decorative image.
            continue

        segment_text = _clean_multiline("\n".join(lines))
        if not segment_text:
            continue
        check_char_budget(segment_text)

        if job.locator_kind == "slide":
            assert job.slide is not None
            locator: SlideLocator | DocxLocator = SlideLocator(
                kind="slide",
                slide=job.slide,
                object_kind="image",
                object_label=job.label,
                asset_id=job.asset.asset_id,
            )
        else:
            assert job.block_index is not None
            locator = DocxLocator(
                kind="docx",
                block_index=job.block_index,
                object_kind="image",
                object_label=job.label,
                asset_id=job.asset.asset_id,
            )

        segments.append(
            ExtractedSegment(
                locator=locator,
                raw_text=segment_text,
                text=segment_text,
            )
        )


def extract_ooxml_source(
    kind: str,
    path: Path,
    *,
    filename: str | None = None,
    max_bytes: int = MAX_OOXML_BYTES,
    max_chars: int = 500_000,
    timeout_seconds: float = DEFAULT_OCR_TIMEOUT_SECONDS,
) -> ExtractionResult:
    """Extract structured segments and verified embedded raster assets from PPTX or DOCX."""
    ext = Path(filename).suffix.lower() if filename else path.suffix.lower()
    if kind == "presentation" and ext == ".pptx":
        return _extract_pptx_bundle(
            path,
            max_bytes=max_bytes,
            max_chars=max_chars,
            timeout_seconds=timeout_seconds,
        )
    if kind == "document" and ext == ".docx":
        return _extract_docx_bundle(
            path,
            max_bytes=max_bytes,
            max_chars=max_chars,
            timeout_seconds=timeout_seconds,
        )
    raise WorkspaceError(
        415,
        "index_unsupported",
        "当前资料格式暂不支持建立索引（文档与演示目前仅支持 .docx 与 .pptx，旧版 .doc/.ppt 仍可预览和下载原件）。",
    )


__all__ = [
    "MAX_EMBEDDED_IMAGES",
    "MAX_EMBEDDED_IMAGE_BYTES",
    "MAX_EMBEDDED_IMAGE_PIXELS",
    "MAX_OOXML_BYTES",
    "MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES",
    "MAX_OOXML_XML_PART_BYTES",
    "MAX_OOXML_ZIP_ENTRIES",
    "MAX_PPTX_CHARTS",
    "MAX_PPTX_SLIDES",
    "extract_ooxml_source",
    "read_verified_ooxml_asset",
]
