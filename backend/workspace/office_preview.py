"""Local LibreOffice conversion, hardening, atomic PDF caching, and Range serving."""

from __future__ import annotations

import atexit
import ctypes
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from functools import cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict

from .common import WorkspaceError, get_workspace, sanitize_error_text, utc_now, verify_workspace_action
from .db import COPY_CHUNK_BYTES, WorkspaceStore
from .providers.public_network import public_egress_enabled
from .sources import (
    PDF_CANVAS_PREVIEW_HEADER,
    PDF_CANVAS_PREVIEW_MIME,
    is_canvas_preview_request,
    require_source,
    source_path,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["office-preview"])

PREVIEW_ENGINE_HEADER = "X-ExamNotebook-Preview-Engine"
OfficePreviewEnginePref = Literal["auto", "ms_office", "wps", "libreoffice"]
_OFFICE_PREVIEW_ENGINE_KEY = "office_preview_engine"
_COM_SUPPORTED_EXTENSIONS = frozenset({".doc", ".docx", ".rtf", ".ppt", ".pptx", ".pps", ".ppsx"})
_VALID_ENGINE_PREFS = frozenset({"auto", "ms_office", "wps", "libreoffice"})
_PRERENDER_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="office-prerender")
_PRERENDER_INFLIGHT_GUARD = threading.Lock()
_PRERENDER_INFLIGHT_KEYS: set[str] = set()
_FOREGROUND_WAITERS_LOCK = threading.Lock()
_FOREGROUND_WAITERS = 0
_LO_PROFILE_SLOT_GUARD = threading.Lock()
_LO_PROFILE_SLOTS: dict[int, threading.Lock] = {}
_COM_DAEMON_IDLE_SECONDS = 90.0
_COM_DAEMON_POOL_GUARD = threading.Lock()
_COM_DAEMON_SLOTS: dict[tuple[str, str], "_WarmOfficeComWorker"] = {}

APPROVED_EXTENSIONS_BY_KIND: dict[str, frozenset[str]] = {
    "document": frozenset({".doc", ".docx", ".odt", ".rtf"}),
    "presentation": frozenset({".ppt", ".pptx", ".pps", ".ppsx", ".odp"}),
}

_ODF_MEDIA_TYPES: dict[str, str] = {
    ".odt": "application/vnd.oasis.opendocument.text",
    ".odp": "application/vnd.oasis.opendocument.presentation",
}

_OOXML_REQUIRED_PART: dict[str, str] = {
    ".docx": "word/document.xml",
    ".pptx": "ppt/presentation.xml",
    ".ppsx": "ppt/presentation.xml",
}

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLE2_MIN_BYTES = 512
_OLE2_STREAM_MARKERS: dict[str, bytes] = {
    ".doc": "WordDocument".encode("utf-16-le"),
    ".ppt": "PowerPoint Document".encode("utf-16-le"),
    ".pps": "PowerPoint Document".encode("utf-16-le"),
}

DEFAULT_MAX_INPUT_BYTES = 256 * 1024 * 1024
DEFAULT_MAX_OUTPUT_BYTES = 512 * 1024 * 1024
DEFAULT_CONVERSION_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_CONCURRENT_JOBS = 2
DEFAULT_QUEUE_WAIT_SECONDS = 45.0
DEFAULT_BACKGROUND_QUEUE_WAIT_SECONDS = 2.0

MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_XML_INSPECT_BYTES = 2 * 1024 * 1024
MIN_PDF_BYTES = 64
INLINE_RESPONSE_LIMIT_BYTES = 2 * 1024 * 1024

_SINGLE_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

_locks_guard = threading.Lock()
_inflight_locks: dict[Path, tuple[threading.Lock, int]] = {}

_slot_guard = threading.Lock()
_slot_state: tuple[int, threading.BoundedSemaphore] | None = None


def _env_positive_int(name: str, default: int, *, maximum: int | None = None) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise WorkspaceError(
            500, "invalid_config", f"环境变量 {name} 必须为正整数。"
        ) from exc
    if value <= 0:
        raise WorkspaceError(
            500, "invalid_config", f"环境变量 {name} 必须大于 0。"
        )
    return min(value, maximum) if maximum is not None else value


def _env_positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise WorkspaceError(
            500, "invalid_config", f"环境变量 {name} 必须为正数。"
        ) from exc
    if value <= 0 or value != value or value == float("inf"):
        raise WorkspaceError(
            500, "invalid_config", f"环境变量 {name} 必须为有限正数。"
        )
    return value


def _row_value(row: sqlite3.Row | Mapping[str, Any], key: str, default: Any = None) -> Any:
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _prefer_windows_console_launcher(candidate: Path) -> Path:
    if os.name == "nt" and candidate.name.lower() == "soffice.exe":
        sibling = candidate.with_name("soffice.com")
        if sibling.is_file():
            return sibling
    return candidate


def _resolve_soffice_candidate(raw: str | Path) -> Path | None:
    text = str(raw).strip().strip('"')
    if not text or "\x00" in text:
        return None
    candidate = Path(text)
    if not candidate.exists() and not candidate.is_absolute() and "/" not in text and "\\" not in text:
        found = shutil.which(text)
        if found:
            candidate = Path(found)
    if candidate.is_dir():
        for rel in (
            Path("soffice.com"),
            Path("soffice.exe"),
            Path("soffice"),
            Path("program/soffice.com"),
            Path("program/soffice.exe"),
            Path("program/soffice"),
        ):
            probe = candidate / rel
            if probe.is_file():
                return _prefer_windows_console_launcher(probe.resolve())
        return None
    if candidate.is_file():
        return _prefer_windows_console_launcher(candidate.resolve())
    return None


def _windows_fixed_drives() -> list[Path]:
    drives: list[Path] = []
    listdrives = getattr(os, "listdrives", None)
    if listdrives is None:
        return drives
    kernel32 = getattr(ctypes, "windll", None)
    get_drive_type = getattr(kernel32.kernel32, "GetDriveTypeW", None) if kernel32 else None
    for root in listdrives():
        if get_drive_type is not None:
            # 3 == DRIVE_FIXED; skip optical, removable, and slow network shares.
            if get_drive_type(str(root)) != 3:
                continue
        drives.append(Path(root))
    return drives


def _windows_registry_soffice_candidates() -> list[Path]:
    if os.name != "nt":
        return []
    import winreg

    candidates: list[Path] = []
    registry_keys = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\LibreOffice\UNO\InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\LibreOffice\UNO\InstallPath"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\LibreOffice\UNO\InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\soffice.com"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\soffice.exe"),
    )
    for hive, subkey in registry_keys:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                index = 0
                while True:
                    try:
                        _name, value, _kind = winreg.EnumValue(key, index)
                    except OSError:
                        break
                    index += 1
                    if isinstance(value, str) and value.strip():
                        candidates.append(Path(value.strip()))
        except OSError:
            continue
    return candidates


def _iter_discovered_candidates() -> Iterator[Path]:
    for command in ("soffice.com", "soffice", "soffice.exe", "libreoffice"):
        found = shutil.which(command)
        if found:
            yield Path(found)

    if os.name == "nt":
        yield from _windows_registry_soffice_candidates()
        for env_var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_var, "").strip()
            if not base:
                continue
            base_path = Path(base)
            yield base_path / "LibreOffice" / "program"
            yield base_path / "Programs" / "LibreOffice" / "program"
        for drive in _windows_fixed_drives():
            for rel in (
                Path("Programs/LibreOffice/program"),
                Path("Program Files/LibreOffice/program"),
                Path("Program Files (x86)/LibreOffice/program"),
                Path("LibreOffice/program"),
            ):
                yield drive / rel
    else:
        for posix_candidate in (
            Path("/usr/bin/soffice"),
            Path("/usr/local/bin/soffice"),
            Path("/usr/bin/libreoffice"),
            Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
        ):
            yield posix_candidate


def discover_soffice(explicit: str | Path | None = None) -> Path:
    """Locate a local LibreOffice executable via explicit path, env, or standard install paths."""
    from ..cloud import policy
    if policy.CLOUD and not policy.PERSONAL and (explicit is not None or os.environ.get("EXAMNOTEBOOK_SOFFICE") != "/opt/office-offline"):
        policy.forbidden()
    if explicit is not None:
        resolved = _resolve_soffice_candidate(explicit)
        if resolved is None:
            raise WorkspaceError(
                503,
                "converter_unavailable",
                "指定的 LibreOffice 转换程序不存在或无法执行，原件仍可下载。",
            )
        return resolved

    env_path = os.environ.get("EXAMNOTEBOOK_SOFFICE", "").strip()
    if env_path:
        resolved = _resolve_soffice_candidate(env_path)
        if resolved is None:
            raise WorkspaceError(
                503,
                "converter_unavailable",
                "环境变量 EXAMNOTEBOOK_SOFFICE 指向的 LibreOffice 程序不可用，原件仍可下载。",
            )
        return resolved

    seen: set[Path] = set()
    for candidate in _iter_discovered_candidates():
        if candidate in seen:
            continue
        seen.add(candidate)
        resolved = _resolve_soffice_candidate(candidate)
        if resolved is not None:
            return resolved

    raise WorkspaceError(
        503,
        "converter_unavailable",
        "本机未找到可用的 LibreOffice 预览转换程序，请安装 LibreOffice 或配置 EXAMNOTEBOOK_SOFFICE。原件仍可下载。",
    )


def preview_cache_path(
    store: WorkspaceStore, source: sqlite3.Row | Mapping[str, Any]
) -> Path:
    """Return the validated cache path scoped by notebook, source, version, and digest."""
    try:
        notebook_id = str(UUID(str(_row_value(source, "notebook_id", ""))))
        source_id = str(UUID(str(_row_value(source, "id", ""))))
    except ValueError as exc:
        raise WorkspaceError(422, "invalid_input", "资料标识格式无效。") from exc

    raw_version = _row_value(source, "version", 1)
    try:
        version = int(raw_version)
    except (TypeError, ValueError) as exc:
        raise WorkspaceError(422, "invalid_input", "资料版本号无效。") from exc
    if version < 1:
        raise WorkspaceError(422, "invalid_input", "资料版本号无效。")

    raw_sha = str(_row_value(source, "sha256") or "").strip().lower()
    sha_tag = (
        raw_sha[:16]
        if len(raw_sha) >= 16 and all(ch in "0123456789abcdef" for ch in raw_sha[:16])
        else "digest"
    )

    previews_root = store.previews.resolve(strict=False)
    cache_path = (previews_root / notebook_id / source_id / f"v{version}-{sha_tag}.pdf").resolve(
        strict=False
    )
    if not cache_path.is_relative_to(previews_root):
        raise WorkspaceError(422, "invalid_input", "预览缓存路径越界。")
    return cache_path


def is_valid_pdf(path: Path, *, max_bytes: int | None = None) -> bool:
    """Verify the target exists as a non-empty bounded PDF with header and EOF markers."""
    try:
        if not path.is_file():
            return False
        size = path.stat().st_size
        if size < MIN_PDF_BYTES:
            return False
        if max_bytes is not None and size > max_bytes:
            return False
        with path.open("rb") as handle:
            head = handle.read(16)
            if not head.startswith(b"%PDF-"):
                return False
            tail_offset = max(0, size - 2048)
            handle.seek(tail_offset)
            tail = handle.read(2048)
            return b"%%EOF" in tail
    except OSError:
        return False


def _validate_zip_package(original_path: Path, ext: str) -> None:
    try:
        with zipfile.ZipFile(original_path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise WorkspaceError(
                    415, "invalid_format", "压缩包结构条目过多，无法生成预览。"
                )
            total_uncompressed = 0
            names: set[str] = set()
            for info in infos:
                if info.flag_bits & 0x1:
                    raise WorkspaceError(
                        415,
                        "invalid_format",
                        "受密码保护或加密的文档无法生成预览，原件仍可下载。",
                    )
                total_uncompressed += max(0, info.file_size)
                if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise WorkspaceError(
                        413,
                        "preview_input_too_large",
                        "文档解压后体积超出预览限制，请直接下载原件查看。",
                    )
                names.add(info.filename)

            if ext in _ODF_MEDIA_TYPES:
                _validate_odf_zip(archive, names, ext)
            else:
                _validate_ooxml_zip(archive, names, ext)
    except WorkspaceError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, ValueError) as exc:
        raise WorkspaceError(
            415,
            "invalid_format",
            "文件实际结构无效或已损坏，无法生成 PDF 预览，原件仍可下载。",
        ) from exc


def _read_bounded_zip_entry(
    archive: zipfile.ZipFile, name: str, *, limit: int
) -> bytes:
    info = archive.getinfo(name)
    if info.file_size > limit:
        raise WorkspaceError(
            415, "invalid_format", "文档内部元数据异常过大，无法生成预览。"
        )
    with archive.open(info, "r") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise WorkspaceError(
            415, "invalid_format", "文档内部元数据超出安全读取限制，无法生成预览。"
        )
    return data


def _validate_odf_zip(
    archive: zipfile.ZipFile, names: set[str], ext: str
) -> None:
    if "mimetype" not in names or "content.xml" not in names:
        raise WorkspaceError(
            415, "invalid_format", "ODF 文档缺少必要结构，无法生成 PDF 预览。"
        )
    raw_mime = _read_bounded_zip_entry(archive, "mimetype", limit=256)
    actual_mime = raw_mime.decode("ascii", errors="strict").strip()
    if actual_mime != _ODF_MEDIA_TYPES[ext]:
        raise WorkspaceError(
            415, "invalid_format", "文件实际格式与扩展名不符，无法生成 PDF 预览。"
        )


def _validate_ooxml_zip(
    archive: zipfile.ZipFile, names: set[str], ext: str
) -> None:
    required_part = _OOXML_REQUIRED_PART[ext]
    if "[Content_Types].xml" not in names or required_part not in names:
        raise WorkspaceError(
            415, "invalid_format", "Office 文档缺少必要内容结构，无法生成 PDF 预览。"
        )
    if any(name.lower().endswith("/vbaproject.bin") or name.lower() == "vbaproject.bin" for name in names):
        raise WorkspaceError(
            415,
            "invalid_format",
            "包含宏工程的伪装文档不允许转换为预览，请直接下载原件。",
        )

    ct_bytes = _read_bounded_zip_entry(
        archive, "[Content_Types].xml", limit=MAX_XML_INSPECT_BYTES
    )
    if b"<!DOCTYPE" in ct_bytes.upper() or b"<!ENTITY" in ct_bytes.upper():
        raise WorkspaceError(
            415, "invalid_format", "文档包含不受支持的 XML 实体声明。"
        )
    if b"macroenabled" in ct_bytes.lower():
        raise WorkspaceError(
            415,
            "invalid_format",
            "带宏的文档格式不支持通过伪装扩展名预览，请直接下载原件。",
        )
    try:
        ET.fromstring(ct_bytes)
    except ET.ParseError as exc:
        raise WorkspaceError(
            415, "invalid_format", "Office 文档类型清单无效，无法生成 PDF 预览。"
        ) from exc


def _validate_ole2_document(original_path: Path, ext: str) -> None:
    marker = _OLE2_STREAM_MARKERS[ext]
    overlap = len(marker) - 1
    try:
        size = original_path.stat().st_size
        if size < _OLE2_MIN_BYTES:
            raise WorkspaceError(
                415, "invalid_format", "OLE 文档结构不完整，无法生成 PDF 预览。"
            )
        with original_path.open("rb") as handle:
            head = handle.read(len(_OLE2_MAGIC))
            if head != _OLE2_MAGIC:
                raise WorkspaceError(
                    415, "invalid_format", "文件实际格式不是有效的旧版 Office 二进制文档。"
                )
            handle.seek(0)
            tail = b""
            while chunk := handle.read(COPY_CHUNK_BYTES):
                window = tail + chunk
                if marker in window:
                    return
                tail = window[-overlap:] if overlap > 0 else b""
    except WorkspaceError:
        raise
    except OSError as exc:
        raise WorkspaceError(
            415, "invalid_format", "无法校验旧版 Office 文档结构。"
        ) from exc

    raise WorkspaceError(
        415,
        "invalid_format",
        "文件缺少匹配的 Word/PowerPoint 流标识，无法生成 PDF 预览，原件仍可下载。",
    )


def _validate_rtf_document(original_path: Path) -> None:
    try:
        with original_path.open("rb") as handle:
            head = handle.read(16)
    except OSError as exc:
        raise WorkspaceError(415, "invalid_format", "无法读取 RTF 文档头。") from exc
    if not head.startswith(b"{\\rtf"):
        raise WorkspaceError(
            415, "invalid_format", "文件实际内容不是有效的 RTF 文档，原件仍可下载。"
        )


def validate_office_source(
    source: sqlite3.Row | Mapping[str, Any],
    original_path: Path,
    *,
    max_input_bytes: int | None = None,
) -> str:
    """Verify source metadata, bounded size, and real binary/container structure."""
    if not original_path.is_file():
        raise WorkspaceError(404, "not_found", "资料原件文件不存在。")

    kind = str(_row_value(source, "kind") or "")
    allowed_exts = APPROVED_EXTENSIONS_BY_KIND.get(kind)
    if allowed_exts is None:
        raise WorkspaceError(
            415,
            "unsupported_format",
            "该资料类型不支持转换为 Office PDF 预览，仍可直接读取或下载原件。",
        )

    filename = str(_row_value(source, "filename") or "")
    ext = Path(filename).suffix.lower() or original_path.suffix.lower()
    if ext not in allowed_exts:
        raise WorkspaceError(
            415,
            "unsupported_format",
            f"格式 {ext or '(未知)'} 不在已批准的 Office 预览范围内，原件仍可下载。",
        )

    limit = (
        max_input_bytes
        if max_input_bytes is not None
        else _env_positive_int("EXAMNOTEBOOK_OFFICE_MAX_INPUT_BYTES", DEFAULT_MAX_INPUT_BYTES)
    )
    size = original_path.stat().st_size
    if size <= 0:
        raise WorkspaceError(
            415, "invalid_format", "文件为空，无法生成 PDF 预览。"
        )
    if size > limit:
        raise WorkspaceError(
            413,
            "preview_input_too_large",
            "文档体积超过本地预览转换限制，请直接下载原件查看。",
        )

    if ext == ".rtf":
        _validate_rtf_document(original_path)
    elif ext in _OLE2_STREAM_MARKERS:
        with original_path.open("rb") as handle:
            head = handle.read(8)
        if head.startswith(b"PK\x03\x04"):
            zip_ext = ".docx" if ext == ".doc" else ".pptx"
            _validate_zip_package(original_path, zip_ext)
        elif ext == ".doc" and head.startswith(b"{\\rtf"):
            _validate_rtf_document(original_path)
        else:
            _validate_ole2_document(original_path, ext)
    else:
        _validate_zip_package(original_path, ext)

    return ext


def _write_hardened_profile(profile_dir: Path) -> None:
    user_dir = profile_dir / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    xcu = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <item oor:path="/org.openoffice.Setup/Office">
    <prop oor:name="ooSetupInstCompleted" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Misc">
    <prop oor:name="ShowLinkWarningDialog" oor:op="fuse"><value>false</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisablePythonRuntime" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisableOLEAutomation" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Writer/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>0</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Jobs/Jobs/UpdateCheck/Arguments">
    <prop oor:name="AutoCheckEnabled" oor:op="fuse"><value>false</value></prop>
  </item>
</oor:items>
"""
    (user_dir / "registrymodifications.xcu").write_text(xcu, encoding="utf-8")


@contextmanager
def _cache_key_lock(cache_path: Path) -> Iterator[None]:
    with _locks_guard:
        lock, waiters = _inflight_locks.get(cache_path, (threading.Lock(), 0))
        _inflight_locks[cache_path] = (lock, waiters + 1)
    try:
        with lock:
            yield
    finally:
        with _locks_guard:
            stored_lock, waiters = _inflight_locks[cache_path]
            if waiters <= 1:
                _inflight_locks.pop(cache_path, None)
            else:
                _inflight_locks[cache_path] = (stored_lock, waiters - 1)


@contextmanager
def _conversion_slot(
    max_jobs: int,
    queue_wait: float,
    *,
    background: bool = False,
) -> Iterator[None]:
    global _slot_state, _FOREGROUND_WAITERS
    if background:
        with _FOREGROUND_WAITERS_LOCK:
            if _FOREGROUND_WAITERS > 0:
                raise WorkspaceError(
                    503,
                    "preview_busy",
                    "前台正在转换预览，后台预热自动让行。",
                )
    else:
        with _FOREGROUND_WAITERS_LOCK:
            _FOREGROUND_WAITERS += 1
    with _slot_guard:
        if _slot_state is None or _slot_state[0] != max_jobs:
            _slot_state = (max_jobs, threading.BoundedSemaphore(max_jobs))
        semaphore = _slot_state[1]
    acquired = False
    try:
        acquired = semaphore.acquire(timeout=queue_wait)
        if not acquired:
            raise WorkspaceError(
                503,
                "preview_busy",
                "本地预览转换队列繁忙，请稍后重试或直接下载原件。",
            )
    finally:
        if not background:
            with _FOREGROUND_WAITERS_LOCK:
                _FOREGROUND_WAITERS = max(0, _FOREGROUND_WAITERS - 1)
    try:
        yield
    finally:
        semaphore.release()


def _stage_bounded_copy(
    original_path: Path, staged_path: Path, *, max_input_bytes: int
) -> str:
    digest = hashlib.sha256()
    copied = 0
    with original_path.open("rb") as reader, staged_path.open("wb") as writer:
        while chunk := reader.read(COPY_CHUNK_BYTES):
            copied += len(chunk)
            if copied > max_input_bytes:
                raise WorkspaceError(
                    413,
                    "preview_input_too_large",
                    "文档体积超过本地预览转换限制，请直接下载原件查看。",
                )
            digest.update(chunk)
            writer.write(chunk)
    if copied <= 0:
        raise WorkspaceError(415, "invalid_format", "文件为空，无法生成 PDF 预览。")
    return digest.hexdigest()


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            pass
    else:
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _build_isolated_env(profile_home: Path) -> dict[str, str]:
    env = os.environ.copy()
    home_str = str(profile_home)
    env["HOME"] = home_str
    if os.name == "nt":
        env["USERPROFILE"] = home_str
        env["APPDATA"] = str(profile_home / "AppData" / "Roaming")
        env["LOCALAPPDATA"] = str(profile_home / "AppData" / "Local")
        Path(env["APPDATA"]).mkdir(parents=True, exist_ok=True)
        Path(env["LOCALAPPDATA"]).mkdir(parents=True, exist_ok=True)
    else:
        env["XDG_CONFIG_HOME"] = str(profile_home / ".config")
        env["XDG_CACHE_HOME"] = str(profile_home / ".cache")
        Path(env["XDG_CONFIG_HOME"]).mkdir(parents=True, exist_ok=True)
        Path(env["XDG_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)
    return env


def _run_libreoffice_convert(
    soffice: Path,
    staged_input: Path,
    output_dir: Path,
    profile_dir: Path,
    profile_home: Path,
    *,
    timeout_seconds: float,
) -> None:
    cmd = [
        str(soffice),
        "--headless",
        "--nologo",
        "--nodefault",
        "--norestore",
        "--nolockcheck",
        "--invisible",
        f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
        "--convert-to",
        "pdf",
        "--outdir",
        str(output_dir),
        str(staged_input),
    ]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": str(output_dir),
        "env": _build_isolated_env(profile_home),
    }
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        )
        kwargs["startupinfo"] = startupinfo
    else:
        kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except OSError as exc:
        raise WorkspaceError(
            503,
            "converter_unavailable",
            "无法启动本地 LibreOffice 预览转换程序，原件仍可下载。",
        ) from exc

    try:
        _stdout, _stderr = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        _terminate_process_tree(proc)
        raise WorkspaceError(
            504,
            "preview_timeout",
            "Office 文档生成 PDF 预览超时，请稍后重试或直接下载原件。",
        ) from exc

    if proc.returncode != 0:
        raise WorkspaceError(
            422,
            "conversion_failed",
            "LibreOffice 无法将该文档转换为 PDF 预览，原件仍可下载。",
        )


def _publish_pdf_atomically(
    generated_pdf: Path, cache_path: Path, *, max_output_bytes: int
) -> None:
    if not generated_pdf.is_file():
        raise WorkspaceError(
            422,
            "conversion_failed",
            "转换完成但未生成 PDF 文件，原件仍可下载。",
        )
    out_size = generated_pdf.stat().st_size
    from ..cloud import policy
    policy.check_file(out_size)
    if out_size > max_output_bytes:
        raise WorkspaceError(
            413,
            "preview_output_too_large",
            "生成的 PDF 预览体积超出限制，请直接下载原件查看。",
        )
    if not is_valid_pdf(generated_pdf, max_bytes=max_output_bytes):
        raise WorkspaceError(
            422,
            "conversion_failed",
            "生成的预览文件不是有效的 PDF，已拒绝缓存，原件仍可下载。",
        )

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with policy.reserve(out_size + 4096), tempfile.NamedTemporaryFile(
            dir=cache_path.parent,
            prefix=f".{cache_path.stem}-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            with generated_pdf.open("rb") as reader:
                while chunk := reader.read(COPY_CHUNK_BYTES):
                    handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        tmp_path.replace(cache_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _short_profile_base() -> Path:
    """Choose a short temp directory so LibreOffice profile paths stay well under Windows MAX_PATH."""
    sys_temp = Path(tempfile.gettempdir())
    if os.name == "nt" and len(str(sys_temp)) > 110:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            candidate = Path(local_app) / "Temp"
            if candidate.is_dir() and len(str(candidate)) < len(str(sys_temp)):
                return candidate
    return sys_temp


def _windows_short_path(path: Path) -> Path:
    if os.name != "nt":
        return path
    buf = ctypes.create_unicode_buffer(4096)
    res = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    return Path(buf.value) if res else path


def _detect_windows_ms_office() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        for subkey in (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WINWORD.EXE",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\POWERPNT.EXE",
        ):
            with suppress(OSError):
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    if val and Path(str(val)).is_file():
                        return True
    except Exception:
        pass
    for candidate in (
        Path(r"C:\Program Files\Microsoft Office\Root\Office16\WINWORD.EXE"),
        Path(r"C:\Program Files\Microsoft Office\Root\Office16\POWERPNT.EXE"),
        Path(r"C:\Program Files (x86)\Microsoft Office\Root\Office16\WINWORD.EXE"),
    ):
        if candidate.is_file():
            return True
    return False


def _detect_windows_wps() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for subkey in (
                r"SOFTWARE\Kingsoft\Office\6.0\Common",
                r"SOFTWARE\Classes\KWPS.Application",
                r"SOFTWARE\Classes\KWPP.Application",
            ):
                with suppress(OSError):
                    with winreg.OpenKey(root, subkey):
                        return True
    except Exception:
        pass
    return False


def _detect_pywin32_available() -> bool:
    if os.name != "nt":
        return False
    import importlib.util

    return importlib.util.find_spec("win32com") is not None


def detect_office_preview_engines() -> dict[str, Any]:
    """Return cross-platform availability of MS Office, WPS, and LibreOffice preview converters."""
    has_pywin32 = _detect_pywin32_available()
    has_ms = has_pywin32 and _detect_windows_ms_office()
    has_wps = has_pywin32 and _detect_windows_wps()
    has_lo = False
    try:
        discover_soffice()
        has_lo = True
    except WorkspaceError:
        has_lo = False
    available = [
        name
        for name, ok in (("ms_office", has_ms), ("wps", has_wps), ("libreoffice", has_lo))
        if ok
    ]
    return {
        "ms_office": has_ms,
        "wps": has_wps,
        "libreoffice": has_lo,
        "available_engines": available,
    }


def _load_preview_engine_preference(conn: sqlite3.Connection | None = None) -> OfficePreviewEnginePref:
    env_pref = os.environ.get("EXAMNOTEBOOK_OFFICE_PREVIEW_ENGINE", "").strip().lower()
    if env_pref in _VALID_ENGINE_PREFS:
        return env_pref  # type: ignore[return-value]
    if conn is not None:
        with suppress(sqlite3.OperationalError):
            row = conn.execute(
                "SELECT value_json FROM workspace_settings WHERE key = ?",
                (_OFFICE_PREVIEW_ENGINE_KEY,),
            ).fetchone()
            if row is not None:
                val = json.loads(str(row["value_json"]))
                if isinstance(val, str) and val.lower() in _VALID_ENGINE_PREFS:
                    return val.lower()  # type: ignore[return-value]
    return "auto"


def _candidate_preview_engines(
    *,
    ext: str,
    soffice_path: str | Path | None = None,
    engine_pref: OfficePreviewEnginePref = "auto",
) -> list[str]:
    from ..cloud import policy
    if policy.CLOUD and not policy.PERSONAL:
        return ["libreoffice"]
    # Explicit soffice override or EXAMNOTEBOOK_LIBREOFFICE_PATH keeps LibreOffice tests deterministic.
    if soffice_path is not None:
        return ["libreoffice"]
    if (
        (
            os.environ.get("EXAMNOTEBOOK_SOFFICE", "").strip()
            or os.environ.get("EXAMNOTEBOOK_LIBREOFFICE_PATH", "").strip()
        )
        and os.environ.get("EXAMNOTEBOOK_OFFICE_PREVIEW_ENGINE", "").strip() == ""
    ):
        return ["libreoffice"]
    if os.name != "nt" or ext not in _COM_SUPPORTED_EXTENSIONS or engine_pref == "libreoffice":
        return ["libreoffice"]

    detected = detect_office_preview_engines()
    order: list[str] = []
    if engine_pref == "ms_office":
        if detected["ms_office"]:
            order.append("ms_office")
        order.append("libreoffice")
    elif engine_pref == "wps":
        if detected["wps"]:
            order.append("wps")
        order.append("libreoffice")
    else:  # auto
        if detected["ms_office"]:
            order.append("ms_office")
        if detected["wps"]:
            order.append("wps")
        order.append("libreoffice")
    return order


class _WarmOfficeComWorker:
    """Manages one warm isolated Windows COM worker subprocess per (engine, kind) with idle auto-exit."""

    def __init__(self, engine: Literal["ms_office", "wps"], kind: Literal["document", "presentation"]) -> None:
        self.engine = engine
        self.kind = kind
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._stdout_q: queue.Queue[bytes | None] = queue.Queue()

    def _spawn_locked(self, startup_timeout: float) -> None:
        self._kill_locked()
        worker = Path(__file__).resolve().with_name("office_com_worker.py")
        cmd = [
            sys.executable,
            str(worker),
            "--daemon",
            "--engine",
            self.engine,
            "--kind",
            self.kind,
            "--idle-timeout",
            str(_COM_DAEMON_IDLE_SECONDS),
        ]
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        }
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            kwargs["creationflags"] = (
                subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            )
            kwargs["startupinfo"] = startupinfo

        proc = subprocess.Popen(cmd, **kwargs)
        out_q: queue.Queue[bytes | None] = queue.Queue()

        def _pump() -> None:
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    out_q.put(raw)
            finally:
                out_q.put(None)

        threading.Thread(target=_pump, daemon=True).start()
        self._proc = proc
        self._stdout_q = out_q

        try:
            first = out_q.get(timeout=min(startup_timeout, 30.0))
        except queue.Empty as exc:
            self._kill_locked()
            raise WorkspaceError(504, "preview_timeout", f"启动本机 {self.engine} 预览服务超时。") from exc

        if first is None:
            self._kill_locked()
            raise WorkspaceError(422, "conversion_failed", f"本机 {self.engine} 预览进程未能就绪。")
        try:
            payload = json.loads(first.decode("utf-8", errors="replace").strip())
        except ValueError:
            self._kill_locked()
            raise WorkspaceError(422, "conversion_failed", f"本机 {self.engine} 预览进程握手失败。")
        if not payload.get("ready"):
            err = sanitize_error_text(str(payload.get("error") or ""), max_len=240, collapse_whitespace=True)
            self._kill_locked()
            raise WorkspaceError(422, "conversion_failed", f"本机 {self.engine} 初始化失败。{err}".strip())

    def _kill_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        with suppress(OSError, ValueError):
            if proc.stdin:
                proc.stdin.close()
        if proc.poll() is None:
            _terminate_process_tree(proc)

    def shutdown(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None and proc.stdin is not None:
                with suppress(OSError, ValueError):
                    proc.stdin.write(b'{"cmd":"quit"}\n')
                    proc.stdin.flush()
                    proc.wait(timeout=3.0)
            self._kill_locked()

    def convert(self, staged_input: Path, output_pdf: Path, *, timeout_seconds: float) -> None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._spawn_locked(timeout_seconds)
            assert self._proc is not None and self._proc.stdin is not None
            req_line = (
                json.dumps({"input": str(staged_input), "output": str(output_pdf)}, ensure_ascii=True)
                + "\n"
            ).encode("utf-8")
            try:
                self._proc.stdin.write(req_line)
                self._proc.stdin.flush()
            except OSError:
                # Worker exited due to idle timeout between poll and write; respawn once.
                self._spawn_locked(timeout_seconds)
                assert self._proc is not None and self._proc.stdin is not None
                self._proc.stdin.write(req_line)
                self._proc.stdin.flush()

            try:
                resp_line = self._stdout_q.get(timeout=timeout_seconds)
            except queue.Empty as exc:
                self._kill_locked()
                raise WorkspaceError(
                    504,
                    "preview_timeout",
                    f"本机 {self.engine} 导出 PDF 预览超时。",
                ) from exc

            if resp_line is None:
                self._kill_locked()
                raise WorkspaceError(
                    422,
                    "conversion_failed",
                    f"本机 {self.engine} 导出进程意外退出。",
                )
            try:
                parsed = json.loads(resp_line.decode("utf-8", errors="replace").strip())
            except ValueError as exc:
                self._kill_locked()
                raise WorkspaceError(
                    422,
                    "conversion_failed",
                    f"本机 {self.engine} 返回了无效响应。",
                ) from exc
            if not parsed.get("ok") or not output_pdf.is_file():
                detail = str(parsed.get("error") or "")
                raise WorkspaceError(
                    422,
                    "conversion_failed",
                    f"本机 {self.engine} 无法将该文档导出为 PDF 预览。{detail}".strip(),
                )


def _shutdown_warm_com_workers() -> None:
    with _COM_DAEMON_POOL_GUARD:
        workers = list(_COM_DAEMON_SLOTS.values())
        _COM_DAEMON_SLOTS.clear()
    for w in workers:
        with suppress(Exception):
            w.shutdown()


atexit.register(_shutdown_warm_com_workers)


def _run_native_office_com_convert(
    engine: Literal["ms_office", "wps"],
    kind: str,
    staged_input: Path,
    output_pdf: Path,
    *,
    timeout_seconds: float,
) -> None:
    norm_kind: Literal["document", "presentation"] = (
        "presentation" if kind == "presentation" else "document"
    )
    key = (engine, norm_kind)
    with _COM_DAEMON_POOL_GUARD:
        worker = _COM_DAEMON_SLOTS.get(key)
        if worker is None:
            worker = _WarmOfficeComWorker(engine, norm_kind)
            _COM_DAEMON_SLOTS[key] = worker
    worker.convert(staged_input, output_pdf, timeout_seconds=timeout_seconds)


@cache
def _lo_worker_root(pid: int, temp_base: Path, workspace: Path | None) -> Path:
    # Slot locks are process-local. Never let a second app use the same LibreOffice
    # instance, even for long paths that fall back to the same system temp folder.
    root = Path(tempfile.mkdtemp(prefix="snlo-", dir=temp_base))

    @atexit.register
    def cleanup() -> None:
        if os.getpid() == pid:
            shutil.rmtree(root, ignore_errors=True)

    return root


@contextmanager
def _acquire_persistent_lo_profile(store: WorkspaceStore | None, max_jobs: int) -> Iterator[tuple[Path, Path]]:
    """Reuse a per-slot hardened LibreOffice profile to skip repeated cold font-cache initialization."""
    slot_idx = 0
    chosen_lock: threading.Lock | None = None
    with _LO_PROFILE_SLOT_GUARD:
        for i in range(max(1, max_jobs)):
            lock = _LO_PROFILE_SLOTS.setdefault(i, threading.Lock())
            if lock.acquire(blocking=False):
                slot_idx = i
                chosen_lock = lock
                break
        if chosen_lock is None:
            chosen_lock = _LO_PROFILE_SLOTS.setdefault(0, threading.Lock())
            chosen_lock.acquire()

    try:
        base_root = _lo_worker_root(
            os.getpid(), _short_profile_base(), store.previews if store is not None else None,
        )
        slot_root = _windows_short_path(base_root / f"s{slot_idx}")
        profile_dir = slot_root / "p"
        profile_home = slot_root / "h"
        profile_home.mkdir(parents=True, exist_ok=True)
        _write_hardened_profile(profile_dir)
        yield profile_dir, profile_home
    finally:
        chosen_lock.release()


def _engine_sidecar_path(cache_path: Path) -> Path:
    return cache_path.with_suffix(".engine")


def _read_cached_engine(cache_path: Path) -> str | None:
    sidecar = _engine_sidecar_path(cache_path)
    if not sidecar.is_file():
        return None
    with suppress(OSError):
        val = sidecar.read_text(encoding="utf-8").strip()
        if val in ("ms_office", "wps", "libreoffice"):
            return val
    return None


def _write_cached_engine(cache_path: Path, engine: str) -> None:
    with suppress(OSError):
        _engine_sidecar_path(cache_path).write_text(engine, encoding="utf-8")


def _convert_staged_office_to_pdf(
    *,
    staged_input: Path,
    ext: str,
    kind: str,
    output_pdf: Path,
    store: WorkspaceStore | None,
    soffice_path: str | Path | None,
    timeout_seconds: float,
    max_jobs: int,
    engine_pref: OfficePreviewEnginePref,
) -> str:
    engines = _candidate_preview_engines(ext=ext, soffice_path=soffice_path, engine_pref=engine_pref)
    last_error: WorkspaceError | None = None
    output_dir = output_pdf.parent

    for engine in engines:
        if engine in ("ms_office", "wps"):
            try:
                _run_native_office_com_convert(
                    engine,  # type: ignore[arg-type]
                    kind,
                    staged_input,
                    output_pdf,
                    timeout_seconds=timeout_seconds,
                )
                return engine
            except WorkspaceError as exc:
                last_error = exc
                output_pdf.unlink(missing_ok=True)
                logger.info("Native %s preview conversion failed for %s (%s); trying fallback.", engine, ext, exc.message)
                continue

        # LibreOffice conversion (persistent hardened profile for 2-3x faster repeat runs)
        try:
            soffice = discover_soffice(explicit=soffice_path)
            with _acquire_persistent_lo_profile(store, max_jobs) as (profile_dir, profile_home):
                _run_libreoffice_convert(
                    soffice,
                    staged_input,
                    output_dir,
                    profile_dir,
                    profile_home,
                    timeout_seconds=timeout_seconds,
                )
            generated = output_dir / f"{staged_input.stem}.pdf"
            if generated != output_pdf and generated.is_file():
                generated.replace(output_pdf)
            return "libreoffice"
        except WorkspaceError as exc:
            last_error = exc

    if last_error is not None:
        raise last_error
    raise WorkspaceError(503, "converter_unavailable", "未检测到可用的 Office 或 LibreOffice 预览转换引擎，原件仍可下载。")


def _is_cache_upgrade_needed(
    cache_path: Path,
    *,
    ext: str,
    soffice_path: str | Path | None,
    engine_pref: OfficePreviewEnginePref,
) -> bool:
    """Return True when an existing PDF cache was generated by legacy/LibreOffice while native MS Office/WPS is now preferred."""
    candidates = _candidate_preview_engines(ext=ext, soffice_path=soffice_path, engine_pref=engine_pref)
    if not candidates or candidates[0] not in ("ms_office", "wps"):
        return False
    cached_engine = _read_cached_engine(cache_path)
    # Missing sidecar => legacy pre-update LibreOffice cache; upgrade to native Office!
    return cached_engine is None or cached_engine == "libreoffice"


def ensure_office_preview(
    store: WorkspaceStore,
    source: sqlite3.Row | Mapping[str, Any],
    original_path: Path,
    *,
    soffice_path: str | Path | None = None,
    timeout_seconds: float | None = None,
    max_input_bytes: int | None = None,
    max_output_bytes: int | None = None,
    max_concurrent_jobs: int | None = None,
    queue_wait_seconds: float | None = None,
    force_refresh: bool = False,
    engine_pref: OfficePreviewEnginePref | None = None,
    background: bool = False,
) -> Path:
    """Validate an authorized Office source and return a validated, cached PDF preview path."""
    in_limit = (
        max_input_bytes
        if max_input_bytes is not None
        else _env_positive_int("EXAMNOTEBOOK_OFFICE_MAX_INPUT_BYTES", DEFAULT_MAX_INPUT_BYTES)
    )
    out_limit = (
        max_output_bytes
        if max_output_bytes is not None
        else _env_positive_int("EXAMNOTEBOOK_OFFICE_MAX_OUTPUT_BYTES", DEFAULT_MAX_OUTPUT_BYTES)
    )
    timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else _env_positive_float("EXAMNOTEBOOK_OFFICE_TIMEOUT_SECONDS", DEFAULT_CONVERSION_TIMEOUT_SECONDS)
    )
    max_jobs = (
        max_concurrent_jobs
        if max_concurrent_jobs is not None
        else _env_positive_int("EXAMNOTEBOOK_OFFICE_MAX_JOBS", DEFAULT_MAX_CONCURRENT_JOBS, maximum=8)
    )
    queue_wait = (
        queue_wait_seconds
        if queue_wait_seconds is not None
        else (
            DEFAULT_BACKGROUND_QUEUE_WAIT_SECONDS
            if background
            else _env_positive_float("EXAMNOTEBOOK_OFFICE_QUEUE_WAIT_SECONDS", DEFAULT_QUEUE_WAIT_SECONDS)
        )
    )

    from ..cloud import policy
    if policy.CLOUD:
        out_limit = min(out_limit, policy.enabled()["file_bytes"])
    ext = validate_office_source(source, original_path, max_input_bytes=in_limit)
    kind = str(_row_value(source, "kind") or "document")
    cache_path = preview_cache_path(store, source)

    if engine_pref is None:
        with store.transaction(write=False) as conn:
            resolved_pref = _load_preview_engine_preference(conn)
    else:
        resolved_pref = engine_pref

    upgrade_needed = (
        is_valid_pdf(cache_path, max_bytes=out_limit)
        and _is_cache_upgrade_needed(
            cache_path, ext=ext, soffice_path=soffice_path, engine_pref=resolved_pref
        )
    )
    if not force_refresh and not upgrade_needed and is_valid_pdf(cache_path, max_bytes=out_limit):
        return cache_path

    with _cache_key_lock(cache_path):
        upgrade_needed = (
            is_valid_pdf(cache_path, max_bytes=out_limit)
            and _is_cache_upgrade_needed(
                cache_path, ext=ext, soffice_path=soffice_path, engine_pref=resolved_pref
            )
        )
        if not force_refresh and not upgrade_needed and is_valid_pdf(cache_path, max_bytes=out_limit):
            return cache_path
        if not upgrade_needed:
            if cache_path.exists():
                cache_path.unlink(missing_ok=True)
            _engine_sidecar_path(cache_path).unlink(missing_ok=True)

        # Ensure at least one engine is discoverable before claiming a conversion slot.
        candidates = _candidate_preview_engines(ext=ext, soffice_path=soffice_path, engine_pref=resolved_pref)
        if candidates == ["libreoffice"]:
            discover_soffice(explicit=soffice_path)

        store.staging.mkdir(parents=True, exist_ok=True)
        staging_base = (
            store.staging
            if os.name != "nt" or len(str(store.staging)) <= 110
            else _short_profile_base()
        )

        with _conversion_slot(max_jobs, queue_wait, background=background), policy.reserve(
            original_path.stat().st_size + out_limit if policy.CLOUD else 0
        ):
            with tempfile.TemporaryDirectory(
                dir=staging_base,
                prefix="op-",
                ignore_cleanup_errors=True,
            ) as tmp_dir_str:
                work_dir = _windows_short_path(Path(tmp_dir_str))
                input_dir = work_dir / "i"
                output_dir = work_dir / "o"
                input_dir.mkdir(parents=True, exist_ok=True)
                output_dir.mkdir(parents=True, exist_ok=True)

                staged_input = input_dir / f"source{ext}"
                _stage_bounded_copy(
                    original_path, staged_input, max_input_bytes=in_limit
                )
                generated_pdf = output_dir / "source.pdf"
                used_engine = _convert_staged_office_to_pdf(
                    staged_input=staged_input,
                    ext=ext,
                    kind=kind,
                    output_pdf=generated_pdf,
                    store=store,
                    soffice_path=soffice_path,
                    timeout_seconds=timeout,
                    max_jobs=max_jobs,
                    engine_pref=resolved_pref,
                )
                _publish_pdf_atomically(
                    generated_pdf, cache_path, max_output_bytes=out_limit
                )
                _write_cached_engine(cache_path, used_engine)

    return cache_path


def schedule_office_preview_prerender(
    store: WorkspaceStore,
    source: Mapping[str, Any],
    original_path: Path,
) -> None:
    """Fire-and-forget low-priority background pre-rendering right after Office source upload or course open."""
    if os.environ.get("EXAMNOTEBOOK_DISABLE_OFFICE_PRERENDER", "").strip().lower() in ("1", "true", "yes"):
        return
    # Skip automatic pre-render inside pytest runs unless explicitly opted in.
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("EXAMNOTEBOOK_ENABLE_PRERENDER_IN_TEST") != "1":
        return

    kind = str(source.get("kind") or "")
    filename = str(source.get("filename") or "")
    ext = Path(filename).suffix.lower()
    allowed = APPROVED_EXTENSIONS_BY_KIND.get(kind)
    if not allowed or ext not in allowed:
        return

    key = f"{store.root}:{source.get('id')}:v{source.get('version', 1)}"
    with _PRERENDER_INFLIGHT_GUARD:
        if key in _PRERENDER_INFLIGHT_KEYS:
            return
        _PRERENDER_INFLIGHT_KEYS.add(key)

    source_snapshot = dict(source)

    def _run() -> None:
        try:
            if not original_path.is_file():
                return
            ensure_office_preview(store, source_snapshot, original_path, background=True)
        except Exception as exc:
            logger.debug("Background Office preview pre-render skipped for %s: %s", filename, exc)
        finally:
            with _PRERENDER_INFLIGHT_GUARD:
                _PRERENDER_INFLIGHT_KEYS.discard(key)

    with suppress(RuntimeError):
        _PRERENDER_POOL.submit(_run)


def schedule_notebook_office_prerender(
    store: WorkspaceStore,
    sources: list[Mapping[str, Any]],
    *,
    max_enqueue: int = 12,
) -> None:
    """Quietly warm missing or legacy-LibreOffice previews for Office files when opening a course."""
    if os.environ.get("EXAMNOTEBOOK_DISABLE_OFFICE_PRERENDER", "").strip().lower() in ("1", "true", "yes"):
        return
    if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("EXAMNOTEBOOK_ENABLE_PRERENDER_IN_TEST") != "1":
        return
    try:
        with store.transaction(write=False) as conn:
            pref = _load_preview_engine_preference(conn)
    except Exception:
        pref = "auto"

    enqueued = 0
    for src in sources:
        if enqueued >= max_enqueue:
            break
        kind = str(src.get("kind") or "")
        filename = str(src.get("filename") or "")
        ext = Path(filename).suffix.lower()
        allowed = APPROVED_EXTENSIONS_BY_KIND.get(kind)
        if not allowed or ext not in allowed:
            continue
        cache_path = preview_cache_path(store, src)
        has_valid = is_valid_pdf(cache_path, max_bytes=DEFAULT_MAX_OUTPUT_BYTES)
        needs_upgrade = has_valid and _is_cache_upgrade_needed(
            cache_path, ext=ext, soffice_path=None, engine_pref=pref
        )
        if has_valid and not needs_upgrade:
            continue
        storage_key = src.get("storage_key")
        if not storage_key:
            continue
        orig = store.originals / str(storage_key)
        if not orig.is_file():
            continue
        schedule_office_preview_prerender(store, src, orig)
        enqueued += 1


def _build_content_disposition(filename: str) -> str:
    stem = Path(filename or "preview").stem.strip() or "preview"
    safe_utf8 = stem.replace("\r", "").replace("\n", "") + ".pdf"
    ascii_stem = "".join(
        ch if ("0" <= ch <= "9" or "a" <= ch.lower() <= "z" or ch in "-_.") else "_"
        for ch in stem
    ).strip("_") or "preview"
    return (
        f'inline; filename="{ascii_stem}.pdf"; '
        f"filename*=UTF-8''{quote(safe_utf8, safe='')}"
    )


def _parse_single_byte_range(
    header_value: str | None, total_size: int
) -> tuple[int, int] | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw.lower().startswith("bytes="):
        return None
    if "," in raw:
        return None
    match = _SINGLE_RANGE_RE.match(raw)
    if match is None:
        raise WorkspaceError(416, "invalid_range", "请求的字节范围格式无效。")

    start_text, end_text = match.groups()
    if not start_text and not end_text:
        raise WorkspaceError(416, "invalid_range", "请求的字节范围格式无效。")
    if total_size <= 0:
        raise WorkspaceError(416, "invalid_range", "预览文件为空。")

    if not start_text:
        suffix_len = int(end_text)
        if suffix_len <= 0:
            raise WorkspaceError(416, "invalid_range", "请求的字节范围超出预览文件大小。")
        start = max(0, total_size - suffix_len)
        end = total_size - 1
        return start, end

    start = int(start_text)
    if start >= total_size:
        raise WorkspaceError(416, "invalid_range", "请求的字节范围超出预览文件大小。")
    if not end_text:
        return start, total_size - 1
    end = min(int(end_text), total_size - 1)
    if end < start:
        raise WorkspaceError(416, "invalid_range", "请求的字节范围起止顺序无效。")
    return start, end


def _stream_file_slice(path: Path, start: int, length: int) -> Iterator[bytes]:
    with path.open("rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = handle.read(min(COPY_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _serve_pdf_response(
    request: Request, pdf_path: Path, *, filename: str
) -> Response:
    total_size = pdf_path.stat().st_size
    canvas_preview = is_canvas_preview_request(request)
    base_headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "X-Content-Type-Options": "nosniff",
        "Vary": PDF_CANVAS_PREVIEW_HEADER,
    }
    if canvas_preview:
        media_type = PDF_CANVAS_PREVIEW_MIME
        base_headers["Cache-Control"] = "no-store"
        from .sources import canvas_unchanged
        if canvas_unchanged(request, pdf_path, base_headers):
            return Response(status_code=304, headers=base_headers)
    else:
        media_type = "application/pdf"
        base_headers["Content-Disposition"] = _build_content_disposition(filename)

    try:
        byte_range = _parse_single_byte_range(
            request.headers.get("range"), total_size
        )
    except WorkspaceError as exc:
        err_headers = {
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes */{total_size}",
            "X-Content-Type-Options": "nosniff",
            "Vary": PDF_CANVAS_PREVIEW_HEADER,
        }
        if canvas_preview:
            err_headers["Cache-Control"] = "no-store"
        return JSONResponse(
            status_code=416,
            content={"detail": {"code": exc.code, "message": exc.message}},
            headers=err_headers,
        )

    if byte_range is None:
        status_code = 200
        start = 0
        length = total_size
        headers = base_headers | {"Content-Length": str(total_size)}
    else:
        status_code = 206
        start, end = byte_range
        length = end - start + 1
        headers = base_headers | {
            "Content-Range": f"bytes {start}-{end}/{total_size}",
            "Content-Length": str(length),
        }

    if request.method == "HEAD":
        return Response(
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )

    if length <= INLINE_RESPONSE_LIMIT_BYTES:
        with pdf_path.open("rb") as handle:
            handle.seek(start)
            payload = handle.read(length)
        return Response(
            content=payload,
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )

    return StreamingResponse(
        _stream_file_slice(pdf_path, start, length),
        status_code=status_code,
        media_type=media_type,
        headers=headers,
    )


def convert_office_file_to_temp_pdf(
    original_path: Path,
    *,
    ext: str,
    output_pdf: Path,
    soffice_path: str | Path | None = None,
    timeout_seconds: float | None = None,
    max_input_bytes: int | None = None,
    max_output_bytes: int | None = None,
) -> Path:
    """Convert an Office file (.doc/.docx/.ppt/.pptx/.pps/.ppsx/.odt/.odp/.rtf) to ``output_pdf``."""
    in_limit = (
        max_input_bytes
        if max_input_bytes is not None
        else _env_positive_int("EXAMNOTEBOOK_OFFICE_MAX_INPUT_BYTES", DEFAULT_MAX_INPUT_BYTES)
    )
    out_limit = (
        max_output_bytes
        if max_output_bytes is not None
        else _env_positive_int("EXAMNOTEBOOK_OFFICE_MAX_OUTPUT_BYTES", DEFAULT_MAX_OUTPUT_BYTES)
    )
    timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else _env_positive_float("EXAMNOTEBOOK_OFFICE_TIMEOUT_SECONDS", DEFAULT_CONVERSION_TIMEOUT_SECONDS)
    )
    max_jobs = _env_positive_int("EXAMNOTEBOOK_OFFICE_MAX_JOBS", DEFAULT_MAX_CONCURRENT_JOBS, maximum=8)
    queue_wait = _env_positive_float("EXAMNOTEBOOK_OFFICE_QUEUE_WAIT_SECONDS", DEFAULT_QUEUE_WAIT_SECONDS)

    if not original_path.is_file():
        raise WorkspaceError(404, "not_found", "资料原件文件不存在。")
    if original_path.stat().st_size > in_limit:
        raise WorkspaceError(413, "preview_input_too_large", "文档体积超过本地转换限制。")

    kind = "presentation" if ext in APPROVED_EXTENSIONS_BY_KIND["presentation"] else "document"
    profile_base = _short_profile_base()
    with _conversion_slot(max_jobs, queue_wait):
        with tempfile.TemporaryDirectory(dir=profile_base, prefix="opx-", ignore_cleanup_errors=True) as tmp_dir_str:
            work_dir = _windows_short_path(Path(tmp_dir_str))
            input_dir = work_dir / "i"
            output_dir = work_dir / "o"
            input_dir.mkdir(parents=True, exist_ok=True)
            output_dir.mkdir(parents=True, exist_ok=True)

            staged_input = input_dir / f"source{ext}"
            shutil.copyfile(original_path, staged_input)
            generated_pdf = output_dir / "source.pdf"
            _convert_staged_office_to_pdf(
                staged_input=staged_input,
                ext=ext,
                kind=kind,
                output_pdf=generated_pdf,
                store=None,
                soffice_path=soffice_path,
                timeout_seconds=timeout,
                max_jobs=max_jobs,
                engine_pref=_load_preview_engine_preference(None),
            )
            _publish_pdf_atomically(generated_pdf, output_pdf, max_output_bytes=out_limit)
    return output_pdf


def _handle_office_preview(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    store: WorkspaceStore,
    *,
    refresh: bool = False,
) -> Response:
    with store.transaction(write=False) as conn:
        row = require_source(conn, notebook_id, source_id)
        orig_path = source_path(store, row)

    pdf_path = ensure_office_preview(store, row, orig_path, force_refresh=refresh)
    filename = str(_row_value(row, "filename") or "preview.pdf")
    resp = _serve_pdf_response(request, pdf_path, filename=filename)
    engine = _read_cached_engine(pdf_path)
    if engine:
        resp.headers[PREVIEW_ENGINE_HEADER] = engine
    return resp


class OfficePreviewSettingsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engine: OfficePreviewEnginePref = "auto"


@router.get("/settings/office-preview")
def get_office_preview_settings(
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, Any]:
    """Return available Office preview engines and active preference."""
    with store.transaction(write=False) as conn:
        pref = _load_preview_engine_preference(conn)
    detected = detect_office_preview_engines()
    return {
        "engine": pref,
        **detected,
    }


@router.put(
    "/settings/office-preview",
    dependencies=[Depends(verify_workspace_action)],
)
def update_office_preview_settings(
    payload: OfficePreviewSettingsPayload,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, Any]:
    """Persist user preference for Office preview engine (auto/ms_office/wps/libreoffice)."""
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO workspace_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
            (_OFFICE_PREVIEW_ENGINE_KEY, json.dumps(payload.engine), utc_now()),
        )
    detected = detect_office_preview_engines()
    return {
        "engine": payload.engine,
        **detected,
    }


def _assert_local_desktop_request(request: Request) -> None:
    if public_egress_enabled():
        raise WorkspaceError(403, "local_open_disabled", "当前部署处于受控云端模式，已禁用本机外部程序启动。")
    client_host = request.client.host if request.client else ""
    if client_host and client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise WorkspaceError(403, "local_open_disabled", "仅允许在本机环回访问时调用本机 Office 打开副本。")


def open_source_local_internal(
    store: WorkspaceStore,
    notebook_id: UUID | str,
    source_id: UUID | str,
) -> dict[str, Any]:
    """Launch the OS default Office/document app on the workspace copy (desktop-owned call only)."""
    with store.transaction(write=False) as conn:
        row = require_source(conn, notebook_id, source_id)
        orig_path = source_path(store, row)
        filename = str(row["filename"])
    if not orig_path.is_file():
        raise WorkspaceError(404, "not_found", "资料原件文件不存在。")
    try:
        if os.name == "nt":
            os.startfile(str(orig_path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(orig_path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", str(orig_path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise WorkspaceError(503, "local_open_failed", f"无法调用系统默认程序打开 {filename}。") from exc
    return {"opened": True, "filename": filename}


def sync_source_local_internal(
    store: WorkspaceStore,
    notebook_id: UUID | str,
    source_id: UUID | str,
    *,
    index_service: Any = None,
) -> dict[str, Any]:
    """Re-hash workspace copy after local Office editing, bump version if changed, and refresh preview/index."""
    nb_id = str(notebook_id)
    src_id = str(source_id)
    with store.transaction(write=False) as conn:
        row = require_source(conn, nb_id, src_id)
        orig_path = source_path(store, row)
        old_sha = str(row["sha256"])
        old_version = int(row["version"])
        filename = str(row["filename"])
        kind = str(row["kind"])

    if not orig_path.is_file():
        raise WorkspaceError(404, "not_found", "资料原件文件不存在。")

    digest = hashlib.sha256()
    new_size = 0
    with orig_path.open("rb") as handle:
        while chunk := handle.read(COPY_CHUNK_BYTES):
            digest.update(chunk)
            new_size += len(chunk)
    new_sha = digest.hexdigest()
    changed = new_sha != old_sha
    new_version = old_version + 1 if changed else old_version

    if changed:
        with store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE sources SET size = ?, sha256 = ?, version = ?, index_status = 'not_indexed' "
                "WHERE id = ? AND notebook_id = ?",
                (new_size, new_sha, new_version, src_id, nb_id),
            )
            if index_service is not None:
                now = utc_now()
                conn.execute(
                    "INSERT OR REPLACE INTO source_index_jobs "
                    "(source_id, notebook_id, source_version, state, requested_at, updated_at) "
                    "VALUES (?, ?, ?, 'queued', ?, ?)",
                    (src_id, nb_id, new_version, now, now),
                )
        if index_service is not None and hasattr(index_service, "notify"):
            index_service.notify()

    # Invalidate old preview cache and re-render immediately when Office document.
    updated_row = {
        "id": src_id,
        "notebook_id": nb_id,
        "filename": filename,
        "kind": kind,
        "version": new_version,
        "sha256": new_sha,
    }
    ext = Path(filename).suffix.lower()
    if ext in APPROVED_EXTENSIONS_BY_KIND.get(kind, frozenset()):
        cache_path = preview_cache_path(store, updated_row)
        cache_path.unlink(missing_ok=True)
        _engine_sidecar_path(cache_path).unlink(missing_ok=True)
        schedule_office_preview_prerender(store, updated_row, orig_path)

    return {
        "source_id": src_id,
        "changed": changed,
        "version": new_version,
        "size": new_size,
        "sha256": new_sha,
    }


@router.post(
    "/notebooks/{notebook_id}/sources/{source_id}/open-local",
    dependencies=[Depends(verify_workspace_action)],
)
def open_source_in_local_app(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, Any]:
    """Launch the OS default Office/document app on the workspace copy (loopback desktop only)."""
    _assert_local_desktop_request(request)
    return open_source_local_internal(store, notebook_id, source_id)


@router.post(
    "/notebooks/{notebook_id}/sources/{source_id}/sync-local",
    dependencies=[Depends(verify_workspace_action)],
)
def sync_source_after_local_edit(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    store: WorkspaceStore = Depends(get_workspace),
) -> dict[str, Any]:
    """Re-hash workspace copy after local Office editing, bump version if changed, and refresh preview/index."""
    _assert_local_desktop_request(request)
    index_service = getattr(request.app.state, "index_service", None)
    return sync_source_local_internal(
        store,
        notebook_id,
        source_id,
        index_service=index_service,
    )


@router.get("/notebooks/{notebook_id}/sources/{source_id}/preview.pdf")
def get_office_preview(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    refresh: bool = Query(default=False),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Return or lazily convert a validated PDF preview for an authorized Office source."""
    return _handle_office_preview(notebook_id, source_id, request, store, refresh=refresh)


@router.head(
    "/notebooks/{notebook_id}/sources/{source_id}/preview.pdf",
    include_in_schema=False,
)
def head_office_preview(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    refresh: bool = Query(default=False),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Serve PDF preview headers without body for HEAD requests."""
    return _handle_office_preview(notebook_id, source_id, request, store, refresh=refresh)


@router.get(
    "/notebooks/{notebook_id}/sources/{source_id}/preview",
    include_in_schema=False,
)
def get_office_preview_stream(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    refresh: bool = Query(default=False),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Extensionless alias for Office PDF preview stream used by the in-app canvas reader."""
    return _handle_office_preview(notebook_id, source_id, request, store, refresh=refresh)


@router.head(
    "/notebooks/{notebook_id}/sources/{source_id}/preview",
    include_in_schema=False,
)
def head_office_preview_stream(
    notebook_id: UUID,
    source_id: UUID,
    request: Request,
    refresh: bool = Query(default=False),
    store: WorkspaceStore = Depends(get_workspace),
) -> Response:
    """Serve extensionless Office preview headers without body for HEAD requests."""
    return _handle_office_preview(notebook_id, source_id, request, store, refresh=refresh)
