"""Bounded local Windows.Media.Ocr runner and defensible OCR artifact normalization.

Supported runtime requirements:
- Windows 10/11 desktop host with Windows PowerShell (``powershell.exe``) and the
  built-in ``Windows.Media.Ocr`` WinRT API.
- At least one installed Windows OCR language pack (prefers ``zh-Hans-CN`` for
  mixed Simplified Chinese / Latin text, falling back to ``en-US`` or user-profile
  recognizer languages).
- Zero model weight downloads and zero network requests. Non-Windows hosts or
  environments lacking Windows OCR language packs degrade cleanly without raising.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from ..common import WorkspaceError

MAX_OCR_BATCH_IMAGES = 40
MAX_OCR_IMAGE_EDGE = 2200
MAX_OCR_IMAGE_PIXELS = 16_000_000
DEFAULT_OCR_TIMEOUT_SECONDS = 30.0
DEFAULT_OCR_LANGUAGES: tuple[str, ...] = ("zh-Hans-CN", "en-US")
DISABLE_OCR_ENV = "EXAMNOTEBOOK_DISABLE_OCR"
_OCR_ALLOWED_PIL_FORMATS: tuple[str, ...] = ("PNG", "JPEG", "WEBP", "BMP", "GIF", "TIFF")

_WORKER_SCRIPT = Path(__file__).resolve().with_name("win_ocr_worker.ps1")

_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_HORIZ_SPACE_RE = re.compile(r"[ \t\u00a0]+")
# Windows.Media.Ocr zh-Hans-CN inserts spaces between adjacent CJK characters and
# around full-width CJK punctuation, and can render a decimal point as the
# unambiguous full-width period '．' (\uFF0E) surrounded by spaces between digits.
# Middle dot '·' (\u00B7) is preserved verbatim even between digits because in
# math/science prose it may represent multiplication (e.g. "32 · 8").
_CJK_CHAR = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_PUNCT = r"\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
_INTER_CJK_SPACE_RE = re.compile(rf"(?<=[{_CJK_CHAR}]) +(?=[{_CJK_CHAR}])")
_AFTER_CJK_PUNCT_SPACE_RE = re.compile(rf"(?<=[{_CJK_PUNCT}]) +")
_BEFORE_CJK_PUNCT_SPACE_RE = re.compile(rf" +(?=[{_CJK_PUNCT}])")
_NUMERIC_FULLWIDTH_DOT_RE = re.compile(r"(?<=\d)\s*．\s*(?=\d)")
_SPACE_BEFORE_CLOSE_PUNCT_RE = re.compile(r"(?<=[\w\u4e00-\u9fff]) +(?=[,.;:!?%\]\)\}])")
_SPACE_AFTER_OPEN_PUNCT_RE = re.compile(r"(?<=[\[\(\{]) +")


@dataclass(frozen=True, slots=True)
class OcrWordBox:
    """Pixel-space word bounding box returned by Windows.Media.Ocr."""

    text: str
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class OcrLine:
    """Single reading-order OCR line with raw text, normalized text, and word boxes."""

    raw_text: str
    text: str
    words: tuple[OcrWordBox, ...]


@dataclass(frozen=True, slots=True)
class OcrImageResult:
    """OCR result for a single rasterized page or embedded image."""

    path: str
    ok: bool
    width: int
    height: int
    raw_text: str
    text: str
    lines: tuple[OcrLine, ...]
    error: str | None = None


@dataclass(frozen=True, slots=True)
class OcrAvailability:
    """Local Windows OCR capability probe result."""

    available: bool
    language: str | None
    available_languages: tuple[str, ...]
    reason: str | None = None
    max_image_dimension: int | None = None


@dataclass(frozen=True, slots=True)
class OcrBatchResult:
    """Batch OCR outcome for one or more local image files."""

    available: bool
    language: str | None
    available_languages: tuple[str, ...]
    results: dict[str, OcrImageResult]
    reason: str | None = None


def normalize_ocr_line(raw_line: str) -> str:
    """Normalize only defensible Windows.Media.Ocr spacing and full-width decimal-dot artifacts.

    Rules applied:
    1. Strip control characters and collapse horizontal whitespace.
    2. Normalize the unambiguous full-width decimal dot (``．``, U+FF0E) flanked by
       ASCII digits into an ASCII decimal point ``.``.
    3. Remove Windows OCR inter-character spaces between adjacent CJK ideographs
       and spurious spaces adjacent to full-width CJK punctuation or bracket edges.

    Explicitly NOT applied:
    - Never rewrites middle dot (``·``, U+00B7), even when flanked by digits
      (e.g. ``32 · 8``), because in educational material it can denote multiplication.
    - Never rewrites ambiguous glyphs (e.g. ``I``/``l``/``1``, ``O``/``0``) or
      guesses digits; numeric uncertainty is preserved verbatim.
    - Never infers chart trends, arrows, or flow directions.
    """
    if not raw_line:
        return ""
    text = _CTRL_CHARS_RE.sub("", raw_line)
    text = _HORIZ_SPACE_RE.sub(" ", text).strip()
    if not text:
        return ""
    text = _NUMERIC_FULLWIDTH_DOT_RE.sub(".", text)
    # Apply twice to eliminate consecutive single-char CJK runs ("需 求 曲 线").
    for _ in range(2):
        text = _INTER_CJK_SPACE_RE.sub("", text)
    text = _AFTER_CJK_PUNCT_SPACE_RE.sub("", text)
    text = _BEFORE_CJK_PUNCT_SPACE_RE.sub("", text)
    text = _SPACE_AFTER_OPEN_PUNCT_RE.sub("", text)
    text = _SPACE_BEFORE_CLOSE_PUNCT_RE.sub("", text)
    return _HORIZ_SPACE_RE.sub(" ", text).strip()


def normalize_ocr_text(raw_text: str) -> str:
    """Normalize multi-line OCR output line by line while preserving blank-line removal."""
    if not raw_text:
        return ""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [normalize_ocr_line(line) for line in normalized.split("\n")]
    return "\n".join(line for line in lines if line)


def is_uniform_image(image: Image.Image) -> bool:
    """Return True if an RGB/L image has identical pixels across the whole frame."""
    rgb = image.convert("RGB") if image.mode not in ("RGB", "L") else image
    extrema = rgb.getextrema()
    if isinstance(extrema, tuple) and extrema and isinstance(extrema[0], tuple):
        return all(lo == hi for lo, hi in extrema)
    if isinstance(extrema, tuple) and len(extrema) == 2:
        return extrema[0] == extrema[1]
    return False


def prepare_ocr_png_from_pil(
    image: Image.Image,
    dest_path: Path,
    *,
    max_edge: int = MAX_OCR_IMAGE_EDGE,
) -> tuple[int, int, bool]:
    """Composite alpha onto white, cap dimensions for WinRT OCR, and write a local PNG.

    Returns ``(orig_width, orig_height, is_blank)``.
    """
    orig_w, orig_h = image.size
    if orig_w <= 0 or orig_h <= 0:
        raise WorkspaceError(422, "index_parse_failed", "待识别图片尺寸无效。")

    working = image
    if working.mode in ("RGBA", "LA") or (
        working.mode == "P" and "transparency" in working.info
    ):
        rgba = working.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        working = bg
    elif working.mode != "RGB":
        working = working.convert("RGB")

    blank = is_uniform_image(working)
    if blank:
        return orig_w, orig_h, True

    cur_w, cur_h = working.size
    if max(cur_w, cur_h) > max_edge:
        ratio = max_edge / float(max(cur_w, cur_h))
        new_w = max(1, int(round(cur_w * ratio)))
        new_h = max(1, int(round(cur_h * ratio)))
        working = working.resize((new_w, new_h), Image.Resampling.LANCZOS)

    working.save(dest_path, format="PNG")
    return orig_w, orig_h, False


def prepare_ocr_png_from_bytes(
    image_bytes: bytes,
    dest_path: Path,
    *,
    max_pixels: int | None = None,
    max_edge: int | None = None,
) -> tuple[int, int, bool]:
    """Safely decode bounded raster image bytes and emit a WinRT-ready PNG.

    Enforces local format and header dimension checks before pixel decoding
    without mutating process-wide Pillow globals.
    """
    if not image_bytes:
        raise WorkspaceError(422, "index_parse_failed", "内嵌图片内容损坏或无法解码。")
    effective_max_pixels = MAX_OCR_IMAGE_PIXELS if max_pixels is None else max_pixels
    effective_max_edge = MAX_OCR_IMAGE_EDGE if max_edge is None else max_edge
    try:
        with Image.open(io.BytesIO(image_bytes), formats=_OCR_ALLOWED_PIL_FORMATS) as img:
            fmt = (img.format or "").upper()
            if fmt not in _OCR_ALLOWED_PIL_FORMATS:
                raise WorkspaceError(
                    422, "index_parse_failed", "内嵌图片格式不受支持或无法解码。"
                )
            w, h = img.size
            if w <= 0 or h <= 0 or w * h > effective_max_pixels:
                raise WorkspaceError(
                    413,
                    "index_budget_exceeded",
                    "内嵌图片像素尺寸超出安全解析上限。",
                )
            img.load()
            return prepare_ocr_png_from_pil(img, dest_path, max_edge=effective_max_edge)
    except WorkspaceError:
        raise
    except Image.DecompressionBombError as exc:
        raise WorkspaceError(
            413, "index_budget_exceeded", "内嵌图片像素总数超出安全解码上限。"
        ) from exc
    except (OSError, SyntaxError, ValueError, EOFError, MemoryError) as exc:
        raise WorkspaceError(
            422, "index_parse_failed", "内嵌图片内容损坏或无法解码。"
        ) from exc


def _find_powershell() -> str | None:
    from ...cloud import policy
    if policy.CLOUD:
        if not policy.PERSONAL:
            return None
    elif os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" and os.environ.get("EXAM_CLOUD_PROFILE") != "personal":
        return None
    if sys.platform != "win32":
        return None
    return shutil.which("powershell.exe") or shutil.which("powershell")


def _spawn_ocr_worker(powershell_exe: str) -> subprocess.Popen[str]:
    command = [
        powershell_exe,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(_WORKER_SCRIPT),
    ]
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    )
    return subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )


def _terminate_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.communicate(timeout=2.0)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _invoke_winrt_worker(
    request_payload: dict[str, Any], *, timeout_seconds: float
) -> dict[str, Any] | None:
    if os.environ.get(DISABLE_OCR_ENV, "").strip() == "1":
        return {
            "available": False,
            "reason": "ocr_disabled_by_env",
            "language": None,
            "available_languages": [],
            "results": [],
        }
    if sys.platform != "win32":
        return {
            "available": False,
            "reason": "non_windows_host",
            "language": None,
            "available_languages": [],
            "results": [],
        }
    ps_exe = _find_powershell()
    if not ps_exe:
        return {
            "available": False,
            "reason": "powershell_unavailable",
            "language": None,
            "available_languages": [],
            "results": [],
        }
    if not _WORKER_SCRIPT.is_file():
        return {
            "available": False,
            "reason": "ocr_worker_script_missing",
            "language": None,
            "available_languages": [],
            "results": [],
        }

    proc: subprocess.Popen[str] | None = None
    try:
        try:
            proc = _spawn_ocr_worker(ps_exe)
        except OSError:
            return {
                "available": False,
                "reason": "ocr_worker_spawn_failed",
                "language": None,
                "available_languages": [],
                "results": [],
            }
        try:
            stdout, _stderr = proc.communicate(
                input=json.dumps(request_payload, ensure_ascii=False),
                timeout=max(0.5, float(timeout_seconds)),
            )
        except subprocess.TimeoutExpired as exc:
            _terminate_proc(proc)
            raise WorkspaceError(
                504, "index_timeout", "本地 Windows OCR 识别超过时间上限，请重试。"
            ) from exc

        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        if not lines:
            return {
                "available": False,
                "reason": "ocr_worker_empty_output",
                "language": None,
                "available_languages": [],
                "results": [],
            }
        try:
            parsed = json.loads(lines[-1])
        except ValueError:
            return {
                "available": False,
                "reason": "ocr_worker_invalid_json",
                "language": None,
                "available_languages": [],
                "results": [],
            }
        return parsed if isinstance(parsed, dict) else None
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_proc(proc)


def probe_windows_ocr(
    *,
    preferred_languages: Sequence[str] = DEFAULT_OCR_LANGUAGES,
    timeout_seconds: float = 10.0,
) -> OcrAvailability:
    """Check whether local Windows.Media.Ocr and language packs are available."""
    payload = _invoke_winrt_worker(
        {
            "mode": "probe",
            "preferred_languages": list(preferred_languages),
        },
        timeout_seconds=timeout_seconds,
    )
    if not isinstance(payload, dict):
        return OcrAvailability(
            available=False,
            language=None,
            available_languages=(),
            reason="ocr_probe_failed",
        )
    langs = tuple(
        str(lang)
        for lang in (payload.get("available_languages") or [])
        if isinstance(lang, str) and lang
    )
    max_dim = payload.get("max_image_dimension")
    return OcrAvailability(
        available=bool(payload.get("available")),
        language=payload.get("language") if isinstance(payload.get("language"), str) else None,
        available_languages=langs,
        reason=payload.get("reason") if isinstance(payload.get("reason"), str) else None,
        max_image_dimension=int(max_dim) if isinstance(max_dim, int) and max_dim > 0 else None,
    )


def _parse_ocr_lines(raw_lines: Any) -> tuple[OcrLine, ...]:
    if not isinstance(raw_lines, list):
        return ()
    parsed_lines: list[OcrLine] = []
    for item in raw_lines:
        if not isinstance(item, dict):
            continue
        raw_text = item.get("text")
        if not isinstance(raw_text, str):
            continue
        words_out: list[OcrWordBox] = []
        raw_words = item.get("words")
        if isinstance(raw_words, list):
            for word in raw_words:
                if not isinstance(word, dict):
                    continue
                w_text = word.get("text")
                if not isinstance(w_text, str) or not w_text:
                    continue
                try:
                    words_out.append(
                        OcrWordBox(
                            text=w_text,
                            x=float(word.get("x", 0.0)),
                            y=float(word.get("y", 0.0)),
                            width=float(word.get("width", 0.0)),
                            height=float(word.get("height", 0.0)),
                        )
                    )
                except (TypeError, ValueError):
                    continue
        normalized_line = normalize_ocr_line(raw_text)
        if normalized_line:
            parsed_lines.append(
                OcrLine(
                    raw_text=raw_text,
                    text=normalized_line,
                    words=tuple(words_out),
                )
            )
    return tuple(parsed_lines)


def ocr_image_files(
    paths: Sequence[Path | str],
    *,
    preferred_languages: Sequence[str] = DEFAULT_OCR_LANGUAGES,
    timeout_seconds: float = DEFAULT_OCR_TIMEOUT_SECONDS,
) -> OcrBatchResult:
    """Run bounded local Windows.Media.Ocr over one or more local image files."""
    resolved_paths = [str(Path(p).resolve()) for p in paths]
    if not resolved_paths:
        return OcrBatchResult(
            available=True,
            language=None,
            available_languages=(),
            results={},
        )
    if len(resolved_paths) > MAX_OCR_BATCH_IMAGES:
        raise WorkspaceError(
            413,
            "index_budget_exceeded",
            f"单次待识别图片数量超出上限（最多 {MAX_OCR_BATCH_IMAGES} 张）。",
        )

    payload = _invoke_winrt_worker(
        {
            "mode": "ocr",
            "paths": resolved_paths,
            "preferred_languages": list(preferred_languages),
        },
        timeout_seconds=timeout_seconds,
    )
    if not isinstance(payload, dict) or not payload.get("available"):
        reason = (
            payload.get("reason")
            if isinstance(payload, dict) and isinstance(payload.get("reason"), str)
            else "ocr_unavailable"
        )
        langs = (
            tuple(
                str(lang)
                for lang in (payload.get("available_languages") or [])
                if isinstance(lang, str) and lang
            )
            if isinstance(payload, dict)
            else ()
        )
        return OcrBatchResult(
            available=False,
            language=None,
            available_languages=langs,
            results={},
            reason=reason,
        )

    langs = tuple(
        str(lang)
        for lang in (payload.get("available_languages") or [])
        if isinstance(lang, str) and lang
    )
    language = payload.get("language") if isinstance(payload.get("language"), str) else None
    results_map: dict[str, OcrImageResult] = {}
    raw_results = payload.get("results")
    if isinstance(raw_results, list):
        for entry in raw_results:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                continue
            path_key = str(Path(entry["path"]).resolve())
            lines = _parse_ocr_lines(entry.get("lines"))
            raw_text = entry.get("text") if isinstance(entry.get("text"), str) else ""
            if lines:
                normalized_text = "\n".join(line.text for line in lines)
            else:
                normalized_text = normalize_ocr_text(raw_text)
            results_map[path_key] = OcrImageResult(
                path=path_key,
                ok=bool(entry.get("ok")),
                width=int(entry.get("width", 0) or 0),
                height=int(entry.get("height", 0) or 0),
                raw_text=raw_text,
                text=normalized_text,
                lines=lines,
                error=entry.get("error") if isinstance(entry.get("error"), str) else None,
            )

    return OcrBatchResult(
        available=True,
        language=language,
        available_languages=langs,
        results=results_map,
        reason=None,
    )


__all__ = [
    "DEFAULT_OCR_LANGUAGES",
    "DEFAULT_OCR_TIMEOUT_SECONDS",
    "DISABLE_OCR_ENV",
    "MAX_OCR_BATCH_IMAGES",
    "MAX_OCR_IMAGE_EDGE",
    "MAX_OCR_IMAGE_PIXELS",
    "OcrAvailability",
    "OcrBatchResult",
    "OcrImageResult",
    "OcrLine",
    "OcrWordBox",
    "is_uniform_image",
    "normalize_ocr_line",
    "normalize_ocr_text",
    "ocr_image_files",
    "prepare_ocr_png_from_bytes",
    "prepare_ocr_png_from_pil",
    "probe_windows_ocr",
]
