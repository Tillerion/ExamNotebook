"""Approved source format registry, Windows filename validation, and structural checks.

Legacy WPS formats (.wps/.et/.dps) and macro-enabled Office formats
(.docm/.xlsm/.pptm) are intentionally excluded unless dedicated preview and
verification coverage is added for those classes.
"""

from __future__ import annotations

import asyncio
import codecs
import csv
import logging
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile

import olefile
import pypdf
import python_calamine
from PIL import Image, ImageFile
from pypdf.errors import PdfReadError, PdfStreamError

from .common import WorkspaceError

SourceKind = Literal[
    "pdf",
    "markdown",
    "text",
    "image",
    "document",
    "presentation",
    "spreadsheet",
]

STREAM_CHUNK_BYTES = 64 * 1024
MAX_FILENAME_CHARS = 255
MAX_IMAGE_PIXELS = 100_000_000
MAX_ZIP_ENTRIES = 20_000
MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_MANIFEST_XML_BYTES = 2 * 1024 * 1024
MAX_CSV_INSPECT_BYTES = 256 * 1024
MAX_CSV_INSPECT_ROWS = 200

_WINDOWS_FORBIDDEN_CHARS = set('<>:"/\\|?*')
_WINDOWS_RESERVED_STEMS = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
    "COM¹",
    "COM²",
    "COM³",
    "LPT¹",
    "LPT²",
    "LPT³",
}

_LEGACY_WPS_EXTENSIONS = frozenset({".wps", ".et", ".dps"})
_MACRO_OFFICE_EXTENSIONS = frozenset({".docm", ".xlsm", ".pptm"})

_OOXML_MAIN_WORD = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
_OOXML_MAIN_PPT = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"
)
_OOXML_MAIN_PPSX = (
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml"
)
_OOXML_MAIN_XLSX = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
)

_ODF_MIME_ODT = "application/vnd.oasis.opendocument.text"
_ODF_MIME_ODP = "application/vnd.oasis.opendocument.presentation"
_ODF_MIME_ODS = "application/vnd.oasis.opendocument.spreadsheet"

_PYPDF_LOGGER = logging.getLogger("pypdf")


@dataclass(frozen=True, slots=True)
class FormatSpec:
    """Frozen specification for an approved source file format."""

    extension: str
    kind: SourceKind
    mime: str
    allow_inline: bool
    validator: str


APPROVED_FORMATS: dict[str, FormatSpec] = {
    ".pdf": FormatSpec(".pdf", "pdf", "application/pdf", True, "pdf"),
    ".md": FormatSpec(".md", "markdown", "text/markdown", True, "text"),
    ".markdown": FormatSpec(".markdown", "markdown", "text/markdown", True, "text"),
    ".txt": FormatSpec(".txt", "text", "text/plain", True, "text"),
    ".html": FormatSpec(".html", "text", "text/html", False, "html"),
    ".htm": FormatSpec(".htm", "text", "text/html", False, "html"),
    ".png": FormatSpec(".png", "image", "image/png", True, "png"),
    ".jpg": FormatSpec(".jpg", "image", "image/jpeg", True, "jpeg"),
    ".jpeg": FormatSpec(".jpeg", "image", "image/jpeg", True, "jpeg"),
    ".webp": FormatSpec(".webp", "image", "image/webp", True, "webp"),
    ".bmp": FormatSpec(".bmp", "image", "image/bmp", True, "bmp"),
    ".gif": FormatSpec(".gif", "image", "image/gif", True, "gif"),
    ".jp2": FormatSpec(".jp2", "image", "image/jp2", True, "jp2"),
    ".doc": FormatSpec(".doc", "document", "application/msword", False, "ole_doc"),
    ".docx": FormatSpec(
        ".docx",
        "document",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        False,
        "ooxml_docx",
    ),
    ".odt": FormatSpec(".odt", "document", _ODF_MIME_ODT, False, "odf_odt"),
    ".rtf": FormatSpec(".rtf", "document", "application/rtf", False, "rtf"),
    ".epub": FormatSpec(".epub", "document", "application/epub+zip", False, "epub"),
    ".ppt": FormatSpec(
        ".ppt", "presentation", "application/vnd.ms-powerpoint", False, "ole_ppt"
    ),
    ".pps": FormatSpec(
        ".pps", "presentation", "application/vnd.ms-powerpoint", False, "ole_ppt"
    ),
    ".pptx": FormatSpec(
        ".pptx",
        "presentation",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        False,
        "ooxml_pptx",
    ),
    ".ppsx": FormatSpec(
        ".ppsx",
        "presentation",
        "application/vnd.openxmlformats-officedocument.presentationml.slideshow",
        False,
        "ooxml_ppsx",
    ),
    ".odp": FormatSpec(".odp", "presentation", _ODF_MIME_ODP, False, "odf_odp"),
    ".xls": FormatSpec(
        ".xls", "spreadsheet", "application/vnd.ms-excel", False, "ole_xls"
    ),
    ".xlsx": FormatSpec(
        ".xlsx",
        "spreadsheet",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        False,
        "ooxml_xlsx",
    ),
    ".ods": FormatSpec(".ods", "spreadsheet", _ODF_MIME_ODS, False, "odf_ods"),
    ".csv": FormatSpec(".csv", "spreadsheet", "text/csv", False, "csv"),
    ".tsv": FormatSpec(
        ".tsv", "spreadsheet", "text/tab-separated-values", False, "tsv"
    ),
}


def validate_windows_filename(raw_filename: str) -> tuple[str, FormatSpec]:
    """Validate an uploaded filename against Windows rules and approved extensions."""
    if not isinstance(raw_filename, str) or not raw_filename:
        raise WorkspaceError(422, "invalid_input", "文件名不能为空。")
    if len(raw_filename) > MAX_FILENAME_CHARS:
        raise WorkspaceError(
            422,
            "invalid_input",
            f"文件名长度不能超过 {MAX_FILENAME_CHARS} 个字符。",
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_filename):
        raise WorkspaceError(422, "invalid_input", "文件名包含不允许的控制字符。")
    if "/" in raw_filename or "\\" in raw_filename or ":" in raw_filename:
        raise WorkspaceError(
            422, "invalid_input", "文件名不能包含路径分隔符、盘符或冒号。"
        )
    if any(ch in _WINDOWS_FORBIDDEN_CHARS for ch in raw_filename):
        raise WorkspaceError(
            422, "invalid_input", "文件名包含 Windows 不允许的特殊字符。"
        )
    if raw_filename != raw_filename.strip() or raw_filename.endswith("."):
        raise WorkspaceError(
            422, "invalid_input", "文件名首尾不能包含空格，且不能以点号结尾。"
        )
    if raw_filename in {".", ".."}:
        raise WorkspaceError(422, "invalid_input", "文件名无效。")

    reserved_stem = raw_filename.split(".", 1)[0].rstrip(" ").upper()
    if reserved_stem in _WINDOWS_RESERVED_STEMS:
        raise WorkspaceError(
            422, "invalid_input", "文件名不能使用 Windows 系统保留名称。"
        )

    dot_index = raw_filename.rfind(".")
    if dot_index == 0:
        raise WorkspaceError(422, "invalid_input", "文件名无效，缺少点号前的主文件名。")
    if dot_index < 0 or dot_index == len(raw_filename) - 1:
        raise WorkspaceError(
            415, "unsupported_media_type", "文件缺少有效扩展名，无法识别类型。"
        )

    ext = raw_filename[dot_index:].lower()
    if ext in _LEGACY_WPS_EXTENSIONS:
        raise WorkspaceError(
            415,
            "unsupported_media_type",
            "暂不支持旧版 WPS（.wps/.et/.dps）格式导入，请先转换为 DOCX/XLSX/PPTX 或 PDF。",
        )
    if ext in _MACRO_OFFICE_EXTENSIONS:
        raise WorkspaceError(
            415,
            "unsupported_media_type",
            "暂不支持启用宏的 Office 格式（.docm/.xlsm/.pptm），请先另存为无宏版本。",
        )

    spec = APPROVED_FORMATS.get(ext)
    if spec is None:
        raise WorkspaceError(
            415,
            "unsupported_media_type",
            "不支持的文件类型，请导入受支持的 PDF、文本、图片、Office 或表格文件。",
        )
    return raw_filename, spec


def _validate_utf8_stream(path: Path) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(STREAM_CHUNK_BYTES):
                if b"\x00" in chunk:
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        "文件内容包含二进制空字节，与文本格式不符。",
                    )
                decoder.decode(chunk, final=False)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError as exc:
        raise WorkspaceError(
            422,
            "invalid_input",
            "文本文件必须使用有效的 UTF-8 编码（可带 UTF-8 BOM）。",
        ) from exc


def _validate_csv_or_tsv(path: Path, delimiter: str) -> None:
    _validate_utf8_stream(path)
    sample_lines: list[str] = []
    consumed_bytes = 0
    truncated_at_budget = False
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for _ in range(MAX_CSV_INSPECT_ROWS):
            line = handle.readline(MAX_CSV_INSPECT_BYTES - consumed_bytes + 1)
            if not line:
                break
            consumed_bytes += len(line.encode("utf-8"))
            if consumed_bytes > MAX_CSV_INSPECT_BYTES:
                truncated_at_budget = True
                break
            sample_lines.append(line)
        else:
            truncated_at_budget = bool(handle.read(1))

    if not sample_lines:
        if truncated_at_budget:
            return
        raise WorkspaceError(422, "invalid_input", "表格文本内容为空。")

    try:
        rows = list(csv.reader(sample_lines, delimiter=delimiter, strict=True))
    except csv.Error as exc:
        if truncated_at_budget and str(exc) == "unexpected end of data":
            return
        raise WorkspaceError(
            415, "unsupported_media_type", "分隔符表格格式无效或引号未正确闭合。"
        ) from exc
    if not rows:
        raise WorkspaceError(415, "unsupported_media_type", "无法解析任何表格数据行。")


_LARGE_PDF_FAST_VALIDATE_BYTES = 16 * 1024 * 1024


def _validate_pdf_fast_pdfium(path: Path) -> bool:
    """Fast C++ PDFium validation for large PDFs (>16 MiB) to avoid pure-Python RAM spikes."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return False

    try:
        doc = pdfium.PdfDocument(str(path))
    except Exception as exc:
        msg = str(exc).lower()
        if "password" in msg or "encrypt" in msg:
            raise WorkspaceError(
                422, "invalid_input", "暂不支持受密码保护的 PDF 文件。"
            ) from exc
        raise WorkspaceError(
            415, "unsupported_media_type", "PDF 文件结构无效或已损坏。"
        ) from exc
    try:
        if len(doc) < 1:
            raise WorkspaceError(
                415, "unsupported_media_type", "PDF 文档不包含任何有效页面。"
            )
        page0 = doc[0]
        try:
            _ = page0.get_size()
        finally:
            page0.close()
    finally:
        doc.close()
    return True


def _validate_pdf(path: Path) -> None:
    size = path.stat().st_size
    with path.open("rb") as handle:
        head = handle.read(1024)
        idx = head.find(b"%PDF-")
        if idx == -1 or idx + 8 > len(head):
            raise WorkspaceError(
                415, "unsupported_media_type", "文件内容不是有效的 PDF 文档。"
            )
        version_slice = head[idx + 5 : idx + 8]
        if not (
            len(version_slice) == 3
            and version_slice[1:2] == b"."
            and chr(version_slice[0]) in {"1", "2"}
            and chr(version_slice[2]).isdigit()
        ):
            raise WorkspaceError(
                415, "unsupported_media_type", "PDF 文件头版本号无效。"
            )

        tail_len = min(size, 2048)
        handle.seek(size - tail_len)
        tail = handle.read(tail_len)
        if b"%%EOF" not in tail:
            raise WorkspaceError(
                415, "unsupported_media_type", "PDF 文件缺少结束标记 %%EOF 或已截断。"
            )

    if size >= _LARGE_PDF_FAST_VALIDATE_BYTES and _validate_pdf_fast_pdfium(path):
        return

    with path.open("rb") as handle:
        prev_level = _PYPDF_LOGGER.level
        _PYPDF_LOGGER.setLevel(logging.ERROR)
        try:
            reader = pypdf.PdfReader(handle, strict=False)
            if reader.is_encrypted:
                try:
                    decrypted = reader.decrypt("")
                except Exception as exc:
                    raise WorkspaceError(
                        422, "invalid_input", "暂不支持受密码保护的 PDF 文件。"
                    ) from exc
                if not decrypted:
                    raise WorkspaceError(
                        422, "invalid_input", "暂不支持受密码保护的 PDF 文件。"
                    )
            if "/Root" not in reader.trailer:
                raise WorkspaceError(
                    415, "unsupported_media_type", "PDF 结构缺少文档根目录。"
                )
            page_count = len(reader.pages)
            if page_count < 1:
                raise WorkspaceError(
                    415, "unsupported_media_type", "PDF 文档不包含任何有效页面。"
                )
            _ = reader.pages[0]
        except WorkspaceError:
            raise
        except (
            PdfReadError,
            PdfStreamError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            RecursionError,
            OSError,
            zlib.error,
            struct.error,
        ) as exc:
            raise WorkspaceError(
                415, "unsupported_media_type", "PDF 文件结构无效或已损坏。"
            ) from exc
        finally:
            _PYPDF_LOGGER.setLevel(prev_level)


def _validate_html(path: Path) -> None:
    """Validate an HTML/HTM document is non-binary text (UTF-8 or common CJK text encodings)."""
    sample = bytearray()
    with path.open("rb") as handle:
        while chunk := handle.read(STREAM_CHUNK_BYTES):
            if b"\x00" in chunk:
                raise WorkspaceError(
                    415,
                    "unsupported_media_type",
                    "HTML 文件包含二进制空字节，与网页文本格式不符。",
                )
            if len(sample) < 64 * 1024:
                sample.extend(chunk[: 64 * 1024 - len(sample)])
    if not sample.strip():
        raise WorkspaceError(422, "invalid_input", "HTML 文件内容为空。")
    decoded = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            decoded = bytes(sample).decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        raise WorkspaceError(422, "invalid_input", "无法解码 HTML 文本内容。")


def _validate_epub(path: Path) -> None:
    """Validate an EPUB ZIP container has a safe META-INF/container.xml pointing to an OPF package."""
    with _inspect_zip_container(path) as zf:
        if "mimetype" in zf.namelist():
            mt = _read_zip_entry_bounded(zf, "mimetype", 256).strip()
            if mt and mt != b"application/epub+zip":
                raise WorkspaceError(
                    415,
                    "unsupported_media_type",
                    "EPUB mimetype 声明无效，与 .epub 格式不符。",
                )
        container_bytes = _read_zip_entry_bounded(
            zf, "META-INF/container.xml", MAX_MANIFEST_XML_BYTES
        )
        root = _parse_safe_xml(container_bytes, "META-INF/container.xml")
        if root.tag.rsplit("}", 1)[-1].lower() != "container":
            raise WorkspaceError(
                415, "unsupported_media_type", "EPUB META-INF/container.xml 根节点无效。"
            )
        has_rootfile = False
        names = set(zf.namelist())
        for elem in root.iter():
            if elem.tag.rsplit("}", 1)[-1].lower() == "rootfile":
                full_path = (elem.attrib.get("full-path") or "").strip().lstrip("/")
                if full_path and full_path in names:
                    has_rootfile = True
                    break
        if not has_rootfile:
            raise WorkspaceError(
                415, "unsupported_media_type", "EPUB 缺少有效的 OPF 包清单文件。"
            )


def _validate_image(path: Path, expected_format: str) -> None:
    with path.open("rb") as handle:
        magic = handle.read(16)

    if expected_format == "PNG" and not magic.startswith(b"\x89PNG\r\n\x1a\n"):
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的 PNG 图片。"
        )
    if expected_format == "JPEG" and not magic.startswith(b"\xff\xd8\xff"):
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的 JPEG 图片。"
        )
    if expected_format == "WEBP" and (
        len(magic) < 12 or magic[:4] != b"RIFF" or magic[8:12] != b"WEBP"
    ):
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的 WebP 图片。"
        )
    if expected_format == "BMP" and not magic.startswith(b"BM"):
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的 BMP 图片。"
        )
    if expected_format == "GIF" and not magic.startswith((b"GIF87a", b"GIF89a")):
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的 GIF 图片。"
        )
    if expected_format == "JPEG2000" and not (
        magic.startswith(b"\x00\x00\x00\x0cjP  \r\n\x87\n")
        or magic.startswith(b"\xff\x4f\xff\x51")
    ):
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的 JPEG2000 (JP2) 图片。"
        )

    prev_truncated = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        with Image.open(path) as im:
            if im.format != expected_format:
                raise WorkspaceError(
                    415, "unsupported_media_type", "图片实际格式与文件扩展名不符。"
                )
            width, height = im.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise WorkspaceError(
                    422, "invalid_input", "图片尺寸无效或像素总数超出安全上限。"
                )
            im.verify()

        with Image.open(path) as im:
            if im.format != expected_format:
                raise WorkspaceError(
                    415, "unsupported_media_type", "图片实际格式与文件扩展名不符。"
                )
            im.load()
    except WorkspaceError:
        raise
    except Image.DecompressionBombError as exc:
        raise WorkspaceError(
            422, "invalid_input", "图片像素尺寸过大，超出安全检查上限。"
        ) from exc
    except (OSError, SyntaxError, ValueError, EOFError, MemoryError) as exc:
        raise WorkspaceError(
            415, "unsupported_media_type", "图片文件结构无效或已损坏。"
        ) from exc
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = prev_truncated


def _read_zip_entry_bounded(zf: zipfile.ZipFile, name: str, max_bytes: int) -> bytes:
    try:
        info = zf.getinfo(name)
    except KeyError as exc:
        raise WorkspaceError(
            415, "unsupported_media_type", f"压缩包缺少必要结构文件：{name}"
        ) from exc
    if info.file_size > max_bytes:
        raise WorkspaceError(
            415, "unsupported_media_type", f"文档清单文件过大，超出解析上限：{name}"
        )
    with zf.open(info, "r") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise WorkspaceError(
            415, "unsupported_media_type", f"文档清单文件实际大小超出上限：{name}"
        )
    return data


def _parse_safe_xml(raw: bytes, label: str) -> ET.Element:
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise WorkspaceError(
            415, "unsupported_media_type", f"{label} 包含不被允许的 XML 实体声明。"
        )
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise WorkspaceError(
            415, "unsupported_media_type", f"{label} XML 结构无效。"
        ) from exc


def _verify_xml_root_streaming(
    zf: zipfile.ZipFile, entry_name: str, expected_local_names: set[str]
) -> None:
    try:
        info = zf.getinfo(entry_name)
    except KeyError as exc:
        raise WorkspaceError(
            415, "unsupported_media_type", f"文档缺少主内容部件：{entry_name}"
        ) from exc
    with zf.open(info, "r") as handle:
        prefix = handle.read(4096)
        if b"<!DOCTYPE" in prefix.upper() or b"<!ENTITY" in prefix.upper():
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                f"{entry_name} 包含不被允许的 XML 实体声明。",
            )
    with zf.open(info, "r") as handle:
        try:
            for _event, elem in ET.iterparse(handle, events=("start",)):
                local_name = elem.tag.rsplit("}", 1)[-1]
                if local_name not in expected_local_names:
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        f"文档主内容根元素与声明格式不符：{local_name}",
                    )
                return
        except ET.ParseError as exc:
            raise WorkspaceError(
                415, "unsupported_media_type", f"{entry_name} 不是有效的 XML 文档。"
            ) from exc
    raise WorkspaceError(415, "unsupported_media_type", f"{entry_name} 为空 XML 文档。")


def _inspect_zip_container(path: Path) -> zipfile.ZipFile:
    try:
        zf = zipfile.ZipFile(path, "r")
    except (BadZipFile, OSError, EOFError, zlib.error) as exc:
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的压缩文档容器。"
        ) from exc

    try:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_ZIP_ENTRIES:
            raise WorkspaceError(
                415, "unsupported_media_type", "文档容器条目数量异常或为空。"
            )
        total_uncompressed = 0
        for info in infos:
            if info.flag_bits & 0x1:
                raise WorkspaceError(
                    422, "invalid_input", "暂不支持受密码加密的文档容器。"
                )
            norm = info.filename.replace("\\", "/")
            if norm.startswith("/") or ".." in Path(norm).parts:
                raise WorkspaceError(
                    415, "unsupported_media_type", "文档容器内部路径存在越界片段。"
                )
            total_uncompressed += max(0, info.file_size)
            if total_uncompressed > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
                raise WorkspaceError(
                    422, "invalid_input", "文档解压总大小超出安全检查上限。"
                )
        return zf
    except Exception:
        zf.close()
        raise


def _inspect_calamine_workbook(path: Path) -> None:
    workbook = None
    try:
        workbook = python_calamine.CalamineWorkbook.from_path(str(path))
        if not workbook.sheet_names:
            raise WorkspaceError(
                415, "unsupported_media_type", "电子表格不包含任何工作表。"
            )
    except WorkspaceError:
        raise
    except python_calamine.PasswordError as exc:
        raise WorkspaceError(
            422, "invalid_input", "暂不支持受密码保护的电子表格。"
        ) from exc
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        raise WorkspaceError(
            415, "unsupported_media_type", "电子表格结构无效或无法解析。"
        ) from exc
    finally:
        if workbook is not None:
            try:
                workbook.close()
            except Exception:
                pass


def _validate_ooxml(
    path: Path,
    *,
    required_content_type: str,
    expected_main_part: str,
    expected_root_tags: set[str],
    check_calamine: bool = False,
) -> None:
    with _inspect_zip_container(path) as zf:
        entry_names = {info.filename for info in zf.infolist()}
        if any(name.lower().endswith("vbaproject.bin") for name in entry_names):
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                "检测到宏工程组件，不支持将该文件作为无宏格式导入。",
            )

        ct_bytes = _read_zip_entry_bounded(
            zf, "[Content_Types].xml", MAX_MANIFEST_XML_BYTES
        )
        ct_root = _parse_safe_xml(ct_bytes, "[Content_Types].xml")
        if ct_root.tag.rsplit("}", 1)[-1] != "Types":
            raise WorkspaceError(
                415, "unsupported_media_type", "[Content_Types].xml 根节点无效。"
            )
        content_types = {
            elem.attrib.get("ContentType", "")
            for elem in ct_root
            if elem.tag.rsplit("}", 1)[-1] in {"Override", "Default"}
        }
        if any("macroEnabled" in ct for ct in content_types):
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                "文件内容为启用宏的 Office 文档，不支持当前无宏扩展名。",
            )
        if required_content_type not in content_types:
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                "Office 清单类型与声明的文件扩展名不符。",
            )

        rels_bytes = _read_zip_entry_bounded(zf, "_rels/.rels", MAX_MANIFEST_XML_BYTES)
        rels_root = _parse_safe_xml(rels_bytes, "_rels/.rels")
        if rels_root.tag.rsplit("}", 1)[-1] != "Relationships":
            raise WorkspaceError(
                415, "unsupported_media_type", "_rels/.rels 根节点无效。"
            )
        rel_targets = {
            elem.attrib.get("Target", "").lstrip("/")
            for elem in rels_root
            if elem.tag.rsplit("}", 1)[-1] == "Relationship"
            and elem.attrib.get("Type", "").endswith("/officeDocument")
        }
        if expected_main_part not in entry_names:
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                f"文档缺少主内容部件：{expected_main_part}",
            )
        if rel_targets and expected_main_part not in rel_targets:
            raise WorkspaceError(
                415, "unsupported_media_type", "Office 主文档关系指向与文件格式不符。"
            )

        _verify_xml_root_streaming(zf, expected_main_part, expected_root_tags)

    if check_calamine:
        _inspect_calamine_workbook(path)


def _validate_odf(
    path: Path, expected_mime: str, *, check_calamine: bool = False
) -> None:
    with _inspect_zip_container(path) as zf:
        raw_mime = _read_zip_entry_bounded(zf, "mimetype", 256).strip()
        if raw_mime != expected_mime.encode("ascii"):
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                "OpenDocument mimetype 清单与声明的文件扩展名不符。",
            )

        manifest_bytes = _read_zip_entry_bounded(
            zf, "META-INF/manifest.xml", MAX_MANIFEST_XML_BYTES
        )
        manifest_root = _parse_safe_xml(manifest_bytes, "META-INF/manifest.xml")
        if manifest_root.tag.rsplit("}", 1)[-1] != "manifest":
            raise WorkspaceError(
                415, "unsupported_media_type", "META-INF/manifest.xml 根节点无效。"
            )
        has_root_mime = False
        for elem in manifest_root:
            if elem.tag.rsplit("}", 1)[-1] != "file-entry":
                continue
            full_path = next(
                (v for k, v in elem.attrib.items() if k.endswith("full-path")), ""
            )
            media_type = next(
                (v for k, v in elem.attrib.items() if k.endswith("media-type")), ""
            )
            if full_path == "/" and media_type == expected_mime:
                has_root_mime = True
                break
        if not has_root_mime:
            raise WorkspaceError(
                415,
                "unsupported_media_type",
                "OpenDocument 清单缺少匹配的根媒体类型声明。",
            )

        _verify_xml_root_streaming(zf, "content.xml", {"document-content"})

    if check_calamine:
        _inspect_calamine_workbook(path)


def _validate_rtf(path: Path) -> None:
    with path.open("rb") as handle:
        head = handle.read(8)
        if (
            len(head) < 6
            or not head.startswith(b"{\\rtf")
            or not chr(head[5]).isdigit()
        ):
            raise WorkspaceError(
                415, "unsupported_media_type", "文件内容不是有效的 RTF 文档。"
            )
        handle.seek(0)
        depth = 0
        saw_root_close = False
        escape = False
        in_bin_count = False
        bin_digits: list[bytes] = []
        skip_bin_bytes = 0
        ctrl_buf = bytearray()

        while chunk := handle.read(STREAM_CHUNK_BYTES):
            if b"\x00" in chunk:
                raise WorkspaceError(
                    415, "unsupported_media_type", "RTF 文件包含非法的空字节。"
                )
            for idx in range(len(chunk)):
                b = chunk[idx]
                if skip_bin_bytes > 0:
                    skip_bin_bytes -= 1
                    continue
                ch = bytes([b])
                if saw_root_close:
                    if b not in (0x20, 0x09, 0x0A, 0x0D):
                        raise WorkspaceError(
                            415, "unsupported_media_type", "RTF 文档末尾存在多余内容。"
                        )
                    continue
                if escape:
                    escape = False
                    if ch in (b"{", b"}", b"\\"):
                        ctrl_buf.clear()
                        continue
                    if ch.isalpha():
                        ctrl_buf.extend(ch)
                        continue
                    ctrl_buf.clear()
                    continue
                if ctrl_buf:
                    if ch.isalpha() and not in_bin_count:
                        ctrl_buf.extend(ch)
                        if len(ctrl_buf) > 32:
                            ctrl_buf.clear()
                        continue
                    if ctrl_buf == b"bin" and ch.isdigit():
                        in_bin_count = True
                        bin_digits.append(ch)
                        if len(bin_digits) > 10:
                            raise WorkspaceError(
                                415,
                                "unsupported_media_type",
                                "RTF 二进制长度字段过大。",
                            )
                        continue
                    if in_bin_count:
                        in_bin_count = False
                        count = int(b"".join(bin_digits))
                        bin_digits.clear()
                        ctrl_buf.clear()
                        if ch == b" ":
                            skip_bin_bytes = count
                            continue
                        if count > 0:
                            skip_bin_bytes = count - 1
                            continue
                        # Zero-length \bin0 followed immediately by delimiter token.
                    else:
                        ctrl_buf.clear()

                if ch == b"\\":
                    escape = True
                elif ch == b"{":
                    depth += 1
                elif ch == b"}":
                    depth -= 1
                    if depth < 0:
                        raise WorkspaceError(
                            415, "unsupported_media_type", "RTF 文档花括号不匹配。"
                        )
                    if depth == 0:
                        saw_root_close = True

        if depth != 0 or not saw_root_close or skip_bin_bytes > 0:
            raise WorkspaceError(
                415, "unsupported_media_type", "RTF 文档结构不完整或花括号未闭合。"
            )


def _validate_ole_compound(path: Path, kind_key: str) -> None:
    with path.open("rb") as handle:
        head = handle.read(8)

    # Real-world .doc/.ppt files exported by WPS or renamed from OOXML/RTF are common.
    if kind_key == "ole_doc":
        if head.startswith(b"PK\x03\x04"):
            _validate_ooxml(
                path,
                required_content_type=_OOXML_MAIN_WORD,
                expected_main_part="word/document.xml",
                expected_root_tags={"document"},
            )
            return
        if head.startswith(b"{\\rtf"):
            _validate_rtf(path)
            return
    elif kind_key == "ole_ppt" and head.startswith(b"PK\x03\x04"):
        try:
            _validate_ooxml(
                path,
                required_content_type=_OOXML_MAIN_PPT,
                expected_main_part="ppt/presentation.xml",
                expected_root_tags={"presentation"},
            )
            return
        except WorkspaceError:
            _validate_ooxml(
                path,
                required_content_type=_OOXML_MAIN_PPSX,
                expected_main_part="ppt/presentation.xml",
                expected_root_tags={"presentation"},
            )
            return

    try:
        is_ole = olefile.isOleFile(str(path))
    except OSError as exc:
        raise WorkspaceError(
            415, "unsupported_media_type", "无法识别文档的复合流结构。"
        ) from exc
    if not is_ole:
        raise WorkspaceError(
            415, "unsupported_media_type", "文件内容不是有效的 OLE2 Office 二进制文档。"
        )

    try:
        with olefile.OleFileIO(str(path)) as ole:
            if kind_key == "ole_doc":
                if not ole.exists("WordDocument"):
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        "OLE2 文档缺少 WordDocument 流，与 .doc 格式不符。",
                    )
                with ole.openstream("WordDocument") as stream:
                    fib = stream.read(68)
                if len(fib) < 32:
                    raise WorkspaceError(
                        415, "unsupported_media_type", "DOC 文件信息头长度不足。"
                    )
                w_ident = int.from_bytes(fib[:2], "little")
                if w_ident not in {0xA5EC, 0xA5DC, 0xA5DB}:
                    raise WorkspaceError(
                        415, "unsupported_media_type", "DOC 文件魔数校验失败。"
                    )
                flags = int.from_bytes(fib[10:12], "little")
                if flags & 0x0100:
                    raise WorkspaceError(
                        422, "invalid_input", "暂不支持受密码保护的 DOC 文档。"
                    )
                if w_ident == 0xA5EC and (
                    len(fib) < 68 or not (ole.exists("1Table") or ole.exists("0Table"))
                ):
                    raise WorkspaceError(
                        415, "unsupported_media_type", "DOC 文档缺少必要的表流结构。"
                    )
            elif kind_key == "ole_ppt":
                if ole.exists("EncryptedSummary"):
                    raise WorkspaceError(
                        422, "invalid_input", "暂不支持受密码或权限保护的演示文稿。"
                    )
                if not ole.exists("PowerPoint Document"):
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        "OLE2 文档缺少 PowerPoint Document 流，与 .ppt 格式不符。",
                    )
                with ole.openstream("PowerPoint Document") as stream:
                    ppt_hdr = stream.read(8)
                if len(ppt_hdr) < 8:
                    raise WorkspaceError(
                        415, "unsupported_media_type", "PPT/PPS 复合流记录头损坏。"
                    )
                if ole.exists("Current User"):
                    with ole.openstream("Current User") as stream:
                        cur_hdr = stream.read(8)
                    if len(cur_hdr) < 8:
                        raise WorkspaceError(
                            415, "unsupported_media_type", "PPT/PPS Current User 流损坏。"
                        )
            elif kind_key == "ole_xls":
                if not (ole.exists("Workbook") or ole.exists("Book")):
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        "OLE2 文档缺少 Workbook/Book 流，与 .xls 格式不符。",
                    )
            else:  # pragma: no cover - defensive guard
                raise WorkspaceError(
                    415, "unsupported_media_type", "不支持的复合文档类型。"
                )
    except WorkspaceError:
        raise
    except (OSError, EOFError, ValueError, struct.error) as exc:
        raise WorkspaceError(
            415, "unsupported_media_type", "Office 二进制复合文档结构损坏或无效。"
        ) from exc

    if kind_key == "ole_xls":
        _inspect_calamine_workbook(path)


def validate_source_file(path: Path, spec: FormatSpec) -> None:
    """Validate genuine file structure on a staged file against its FormatSpec."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise WorkspaceError(
            500, "staging_failed", "无法读取已暂存的上传文件。"
        ) from exc
    if size <= 0:
        raise WorkspaceError(422, "invalid_input", "不能上传空文件。")

    validator = spec.validator
    if validator == "text":
        _validate_utf8_stream(path)
    elif validator == "html":
        _validate_html(path)
    elif validator == "epub":
        _validate_epub(path)
    elif validator == "csv":
        _validate_csv_or_tsv(path, ",")
    elif validator == "tsv":
        _validate_csv_or_tsv(path, "\t")
    elif validator == "pdf":
        _validate_pdf(path)
    elif validator == "png":
        _validate_image(path, "PNG")
    elif validator == "jpeg":
        _validate_image(path, "JPEG")
    elif validator == "webp":
        _validate_image(path, "WEBP")
    elif validator == "bmp":
        _validate_image(path, "BMP")
    elif validator == "gif":
        _validate_image(path, "GIF")
    elif validator == "jp2":
        _validate_image(path, "JPEG2000")
    elif validator == "ooxml_docx":
        _validate_ooxml(
            path,
            required_content_type=_OOXML_MAIN_WORD,
            expected_main_part="word/document.xml",
            expected_root_tags={"document"},
        )
    elif validator == "ooxml_pptx":
        _validate_ooxml(
            path,
            required_content_type=_OOXML_MAIN_PPT,
            expected_main_part="ppt/presentation.xml",
            expected_root_tags={"presentation"},
        )
    elif validator == "ooxml_ppsx":
        _validate_ooxml(
            path,
            required_content_type=_OOXML_MAIN_PPSX,
            expected_main_part="ppt/presentation.xml",
            expected_root_tags={"presentation"},
        )
    elif validator == "ooxml_xlsx":
        _validate_ooxml(
            path,
            required_content_type=_OOXML_MAIN_XLSX,
            expected_main_part="xl/workbook.xml",
            expected_root_tags={"workbook"},
            check_calamine=True,
        )
    elif validator == "odf_odt":
        _validate_odf(path, _ODF_MIME_ODT)
    elif validator == "odf_odp":
        _validate_odf(path, _ODF_MIME_ODP)
    elif validator == "odf_ods":
        _validate_odf(path, _ODF_MIME_ODS, check_calamine=True)
    elif validator == "rtf":
        _validate_rtf(path)
    elif validator in {"ole_doc", "ole_ppt", "ole_xls"}:
        _validate_ole_compound(path, validator)
    else:  # pragma: no cover - defensive guard
        raise WorkspaceError(415, "unsupported_media_type", "不支持的文件格式。")
