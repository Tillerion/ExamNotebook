"""Per-turn semantic visual review gating, model allowlist, and bounded verified image prep."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from ... import subscription
from ..common import WorkspaceError, require_notebook
from ..db import WorkspaceManager
from ..sources import source_path
from .contracts import (
    INDEX_VERSION,
    DocxLocator,
    EvidenceAssetMime,
    ProviderVisualAttachment,
    RankedChunk,
    SlideLocator,
    StoredChunk,
)
from .ooxml import MAX_EMBEDDED_IMAGE_PIXELS, read_verified_ooxml_asset

WORKSPACE_RESPONSES_ENV = "EXAMNOTEBOOK_WORKSPACE_RESPONSES"
WORKSPACE_VISUAL_REVIEW_ENV = "EXAMNOTEBOOK_WORKSPACE_VISUAL_REVIEW"
WORKSPACE_VISION_MODEL_ENV = "EXAMNOTEBOOK_WORKSPACE_VISION_MODEL"

MAX_VISUAL_REVIEW_IMAGES = 2
MAX_VISUAL_IMAGE_EDGE = 1280
MAX_VISUAL_IMAGE_BYTES = 1_000_000
MAX_VISUAL_TOTAL_BYTES = 1_600_000
MAX_VISUAL_IMAGE_DECODE_PIXELS = MAX_EMBEDDED_IMAGE_PIXELS
MAX_DOCX_ADJACENT_BLOCK_DISTANCE = 2

_ALLOWED_VISUAL_PIL_FORMATS: tuple[str, ...] = ("PNG", "JPEG", "WEBP")
_JPEG_QUALITY = 85

# Positively documented OpenAI Responses image-capable models per
# https://developers.openai.com/api/docs/guides/images-vision.
# GPT-6 Luna: https://developers.openai.com/api/docs/models/gpt-6-luna.
# Intentionally excludes Codex, audio, realtime, transcribe, tts, search,
# embeddings, o1-mini, o3-mini, and unknown custom slugs.
_KNOWN_VISION_MODEL_RE = re.compile(
    r"^(?:"
    r"gpt-4o(?:-mini)?|"
    r"gpt-4\.1(?:-(?:mini|nano))?|"
    r"gpt-5(?:\.[1-4])?(?:-(?:mini|nano))?|"
    r"gpt-5-chat-latest|"
    r"gpt-5\.6-luna|gpt-6-luna|"
    r"o3|"
    r"o4-mini"
    r")(?:-20\d{2}-\d{2}-\d{2})?$"
)

_FIGURE_TOKEN_RE = re.compile(r"(?:图|fig\.?|figure|chart|图表)\s*([0-9一二三四五六七八九十]+)", re.IGNORECASE)
_QUERY_TOKEN_RE = re.compile(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", re.IGNORECASE)


class VisualReviewCancelledError(Exception):
    """Raised cooperatively when a turn is cancelled during image verification/encoding."""


@dataclass(frozen=True, slots=True)
class VerifiedAssetRecord:
    """Version-bound DB metadata for an embedded OOXML raster asset."""

    citation_id: str
    source_id: str
    source_version: int
    index_version: int
    asset_id: str
    part_path: str
    expected_mime: EvidenceAssetMime
    expected_sha256: str
    archive_path: Path
    label: str | None


def is_positively_known_vision_model(slug: str | None) -> bool:
    """Return True only when ``slug`` is a positively known image-capable Responses model."""
    if not isinstance(slug, str):
        return False
    cleaned = slug.strip()
    if not cleaned or len(cleaned) > 80:
        return False
    return bool(_KNOWN_VISION_MODEL_RE.fullmatch(cleaned))


def get_configured_vision_model() -> str | None:
    """Return explicitly configured vision model slug from env, or None if unset."""
    raw = os.environ.get(WORKSPACE_VISION_MODEL_ENV, "").strip()
    return raw or None


def is_visual_review_enabled() -> bool:
    """Per-turn visual review is off by default unless explicitly opted in with =1."""
    return os.environ.get(WORKSPACE_VISUAL_REVIEW_ENV, "").strip() == "1"


def _is_workspace_responses_enabled() -> bool:
    return os.environ.get(WORKSPACE_RESPONSES_ENV, "").strip() == "1"


def get_visual_review_unavailable_reason(
    *,
    grant_loader: Callable[[], Mapping[str, Any] | None] | None = None,
) -> str | None:
    """Return a concise local unavailability reason, or None when visual review is ready.

    Checks local environment gates, local app-owned SIWC grant validity, and
    configured positive vision-model allowlist ONLY (never issues network calls).
    """
    if not _is_workspace_responses_enabled():
        return "真实订阅回答通道当前未启用，无法执行视觉复核。"
    if not is_visual_review_enabled():
        return "视觉复核功能当前未启用，本轮未发送图片。"
    loader = grant_loader or subscription.grant
    if not subscription.has_usable_grant(loader()):
        return "请先在本机通过授权脚本登录 ExamNotebook 后再使用视觉复核。"
    configured = get_configured_vision_model()
    if not configured:
        return "尚未配置支持图像输入的订阅模型，无法执行视觉复核。"
    if not is_positively_known_vision_model(configured):
        return "当前配置的视觉模型不在受支持的图像能力模型范围内，未发送图片。"
    return None


def is_visual_review_available(
    *,
    grant_loader: Callable[[], Mapping[str, Any] | None] | None = None,
) -> bool:
    """Return True only when responses, visual-review gate, local grant, and known vision model all pass."""
    return get_visual_review_unavailable_reason(grant_loader=grant_loader) is None


def require_configured_vision_model(
    *,
    grant_loader: Callable[[], Mapping[str, Any] | None] | None = None,
) -> str:
    """Validate all local visual-review preconditions and return the configured vision slug."""
    reason = get_visual_review_unavailable_reason(grant_loader=grant_loader)
    if reason is not None:
        raise WorkspaceError(503, "visual_review_unavailable", reason)
    configured = get_configured_vision_model()
    assert configured is not None
    return configured


def _chunk_asset_id(chunk: StoredChunk) -> str | None:
    loc = chunk.locator
    if isinstance(loc, (SlideLocator, DocxLocator)) and loc.object_kind == "image":
        return loc.asset_id
    return None


def _chunk_label(chunk: StoredChunk) -> str | None:
    loc = chunk.locator
    if isinstance(loc, (SlideLocator, DocxLocator)):
        return loc.object_label
    return None


def _query_figure_numbers(question: str) -> set[str]:
    return {m.group(1).lower() for m in _FIGURE_TOKEN_RE.finditer(question)}


def _shares_query_cue(question: str, chunk: StoredChunk) -> bool:
    q_figs = _query_figure_numbers(question)
    haystack = f"{_chunk_label(chunk) or ''} {chunk.text}".lower()
    if q_figs:
        c_figs = {m.group(1).lower() for m in _FIGURE_TOKEN_RE.finditer(haystack)}
        return bool(q_figs & c_figs)
    q_tokens = {tok.lower() for tok in _QUERY_TOKEN_RE.findall(question)}
    if not q_tokens:
        return False
    return any(tok in haystack for tok in q_tokens if len(tok) >= 2)


def select_visual_candidate_chunks(
    question: str,
    ranked: Sequence[RankedChunk],
    candidate_image_chunks: Sequence[StoredChunk],
    *,
    max_images: int = MAX_VISUAL_REVIEW_IMAGES,
) -> list[StoredChunk]:
    """Select at most ``max_images`` pertinent version-bound image chunks for visual review.

    Priority:
    1. Image chunks directly present in ``ranked`` (highest confidence).
    2. Bounded structural lookup from matched non-image chunks when OCR produced
       no useful text:
       - Same PPTX ``(source_id, slide)`` image chunk(s).
       - Immediately nearby DOCX ``(source_id, block_index)`` image chunk(s)
         within ``MAX_DOCX_ADJACENT_BLOCK_DISTANCE`` blocks.

    Multiple images connected to one matched slide or DOCX neighborhood need a
    query cue to disambiguate them, even when some images were already selected.
    """
    if max_images < 1 or not ranked:
        return []

    selected: list[StoredChunk] = []
    seen_keys: set[tuple[str, str]] = set()

    def try_add(chunk: StoredChunk) -> bool:
        asset_id = _chunk_asset_id(chunk)
        if not asset_id:
            return False
        dedup_key = (chunk.source_id, asset_id)
        if dedup_key in seen_keys:
            return False
        if len(selected) >= max_images:
            return False
        seen_keys.add(dedup_key)
        selected.append(chunk)
        return True

    # 1. Prefer directly ranked image evidence first.
    for item in ranked:
        if _chunk_asset_id(item.chunk):
            try_add(item.chunk)
            if len(selected) >= max_images:
                return selected

    if not candidate_image_chunks:
        return selected

    # Index available image chunks by (source_id, slide) and by source_id for DOCX.
    by_slide: dict[tuple[str, int], list[StoredChunk]] = {}
    docx_by_source: dict[str, list[StoredChunk]] = {}
    for img_chunk in candidate_image_chunks:
        if not _chunk_asset_id(img_chunk):
            continue
        loc = img_chunk.locator
        if isinstance(loc, SlideLocator):
            by_slide.setdefault((img_chunk.source_id, loc.slide), []).append(img_chunk)
        elif isinstance(loc, DocxLocator):
            docx_by_source.setdefault(img_chunk.source_id, []).append(img_chunk)

    # 2. Bounded structural connection from ranked same-slide or nearby DOCX chunks.
    for item in ranked:
        if len(selected) >= max_images:
            break
        if _chunk_asset_id(item.chunk):
            continue
        loc = item.chunk.locator
        connected: list[StoredChunk] = []

        if isinstance(loc, SlideLocator):
            connected = by_slide.get((item.chunk.source_id, loc.slide), [])
        elif isinstance(loc, DocxLocator):
            source_imgs = docx_by_source.get(item.chunk.source_id, [])
            nearby: list[tuple[int, StoredChunk]] = []
            for img_c in source_imgs:
                img_loc = img_c.locator
                if not isinstance(img_loc, DocxLocator):
                    continue
                dist = abs(img_loc.block_index - loc.block_index)
                if dist <= 1:
                    nearby.append((dist, img_c))
                elif dist <= MAX_DOCX_ADJACENT_BLOCK_DISTANCE and (
                    _chunk_label(img_c) or _shares_query_cue(question, img_c)
                ):
                    nearby.append((dist, img_c))
            nearby.sort(key=lambda pair: (pair[0], pair[1].ordinal))
            connected = [c for _d, c in nearby]

        connected = list({_chunk_asset_id(c): c for c in connected}.values())
        if len(connected) > 1:
            connected = [c for c in connected if _shares_query_cue(question, c)]
            if len(connected) > max_images:
                continue

        for img_c in connected:
            try_add(img_c)
            if len(selected) >= max_images:
                break

    return selected


def resolve_verified_asset_records(
    manager: WorkspaceManager,
    *,
    initial_root: Path,
    notebook_id: str,
    expected_source_versions: Mapping[str, int],
    visual_targets: Sequence[tuple[str, StoredChunk]],
) -> list[VerifiedAssetRecord]:
    """Bind each visual target to SQLite asset metadata and managed original path in one short lease."""
    if not visual_targets:
        return []

    records: list[VerifiedAssetRecord] = []
    with manager.lease() as store:
        if store.root != initial_root:
            raise WorkspaceError(
                409,
                "workspace_changed",
                "工作区存储目录已迁移，请在新工作区重新发起问答。",
            )
        with store.transaction(write=False) as conn:
            require_notebook(conn, notebook_id)
            for citation_id, chunk in visual_targets:
                asset_id = _chunk_asset_id(chunk)
                if not asset_id:
                    raise WorkspaceError(
                        422, "visual_review_unavailable", "候选证据缺少有效的内嵌图像标识。"
                    )
                expected_version = expected_source_versions.get(chunk.source_id)
                if (
                    chunk.notebook_id != notebook_id
                    or expected_version is None
                    or chunk.source_version != expected_version
                    or chunk.index_version != INDEX_VERSION
                ):
                    raise WorkspaceError(
                        409,
                        "source_not_ready",
                        "所选资料版本已变化或不在当前课程范围内，未发送图片。",
                    )
                row = conn.execute(
                    "SELECT a.asset_id, a.part_path, a.mime, a.sha256, "
                    "       s.storage_key, s.version, s.index_status "
                    "FROM source_evidence_assets AS a "
                    "INNER JOIN sources AS s "
                    "  ON s.id = a.source_id "
                    " AND s.notebook_id = a.notebook_id "
                    " AND s.version = a.source_version "
                    "WHERE a.notebook_id = ? "
                    "  AND a.source_id = ? "
                    "  AND a.source_version = ? "
                    "  AND a.index_version = ? "
                    "  AND a.asset_id = ? "
                    "  AND s.index_status = 'ready'",
                    (
                        notebook_id,
                        chunk.source_id,
                        expected_version,
                        INDEX_VERSION,
                        asset_id,
                    ),
                ).fetchone()
                if row is None:
                    raise WorkspaceError(
                        409,
                        "source_not_ready",
                        "所选图像资产不存在、已删除或索引版本不一致，未发送图片。",
                    )
                expected_mime = str(row["mime"])
                if expected_mime not in ("image/png", "image/jpeg", "image/webp"):
                    raise WorkspaceError(
                        415,
                        "unsupported_media_type",
                        "不支持将非安全光栅格式的图像用于视觉复核。",
                    )
                archive_path = source_path(store, row)
                records.append(
                    VerifiedAssetRecord(
                        citation_id=citation_id,
                        source_id=chunk.source_id,
                        source_version=expected_version,
                        index_version=INDEX_VERSION,
                        asset_id=asset_id,
                        part_path=str(row["part_path"]),
                        expected_mime=expected_mime,  # type: ignore[arg-type]
                        expected_sha256=str(row["sha256"]),
                        archive_path=archive_path,
                        label=_chunk_label(chunk),
                    )
                )
    return records


def _reencode_bounded_raster(
    raw_bytes: bytes,
    original_mime: EvidenceAssetMime,
    *,
    max_edge: int,
    max_bytes: int,
    max_decode_pixels: int,
) -> tuple[bytes, EvidenceAssetMime, int, int]:
    """Decode, cap dimensions/bytes locally without mutating Pillow globals."""
    try:
        with Image.open(
            io.BytesIO(raw_bytes), formats=_ALLOWED_VISUAL_PIL_FORMATS
        ) as im:
            fmt = (im.format or "").upper()
            if fmt not in _ALLOWED_VISUAL_PIL_FORMATS:
                raise WorkspaceError(
                    415,
                    "unsupported_media_type",
                    "证据图像不是受支持的安全栅格格式，未发送图片。",
                )
            width, height = im.size
            if width <= 0 or height <= 0 or width * height > max_decode_pixels:
                raise WorkspaceError(
                    413,
                    "visual_review_budget_exceeded",
                    "匹配到的图像像素尺寸超出视觉复核安全上限，未发送图片。",
                )
            im.load()

            # Preserve exact verified bytes whenever already within edge and byte bounds.
            if max(width, height) <= max_edge and len(raw_bytes) <= max_bytes:
                return raw_bytes, original_mime, width, height

            working: Image.Image = im
            if max(width, height) > max_edge:
                ratio = max_edge / float(max(width, height))
                new_w = max(1, int(round(width * ratio)))
                new_h = max(1, int(round(height * ratio)))
                working = working.resize((new_w, new_h), Image.Resampling.LANCZOS)
                width, height = new_w, new_h

            # Try PNG first for crisp diagrams/charts when source was PNG or has alpha.
            if original_mime == "image/png" or "A" in working.getbands():
                png_out = io.BytesIO()
                png_img = (
                    working.convert("RGBA")
                    if "A" in working.getbands()
                    else working.convert("RGB")
                )
                png_img.save(png_out, format="PNG", optimize=True)
                png_bytes = png_out.getvalue()
                if len(png_bytes) <= max_bytes:
                    return png_bytes, "image/png", width, height

            # Fallback to RGB JPEG (compositing any transparency onto white) for tight byte cap.
            if "A" in working.getbands():
                rgba = working.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, (255, 255, 255))
                rgb.paste(rgba, mask=rgba.split()[-1])
            elif working.mode != "RGB":
                rgb = working.convert("RGB")
            else:
                rgb = working

            jpg_out = io.BytesIO()
            rgb.save(jpg_out, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
            jpg_bytes = jpg_out.getvalue()
            if len(jpg_bytes) <= max_bytes:
                return jpg_bytes, "image/jpeg", width, height

            raise WorkspaceError(
                413,
                "visual_review_budget_exceeded",
                "匹配到的图像压缩后仍超出单图体积上限，未发送图片。",
            )
    except WorkspaceError:
        raise
    except Image.DecompressionBombError as exc:
        raise WorkspaceError(
            413,
            "visual_review_budget_exceeded",
            "匹配到的图像像素尺寸超出视觉复核安全上限，未发送图片。",
        ) from exc
    except (OSError, SyntaxError, ValueError, EOFError, MemoryError) as exc:
        raise WorkspaceError(
            422,
            "visual_review_unavailable",
            "匹配到的图像无法安全解码，未发送图片。",
        ) from exc


def prepare_visual_attachments_sync(
    records: Sequence[VerifiedAssetRecord],
    *,
    cancel_flag: threading.Event | None = None,
    max_edge: int | None = None,
    max_image_bytes: int | None = None,
    max_total_bytes: int | None = None,
    max_decode_pixels: int | None = None,
) -> list[ProviderVisualAttachment]:
    """Verify OOXML asset digests, bound dimensions/bytes, and build data URLs off-loop."""
    if len(records) > MAX_VISUAL_REVIEW_IMAGES:
        raise WorkspaceError(
            413,
            "visual_review_budget_exceeded",
            f"单轮视觉复核最多附带 {MAX_VISUAL_REVIEW_IMAGES} 张图像。",
        )
    effective_edge = MAX_VISUAL_IMAGE_EDGE if max_edge is None else max_edge
    effective_img_bytes = (
        MAX_VISUAL_IMAGE_BYTES if max_image_bytes is None else max_image_bytes
    )
    effective_total_bytes = (
        MAX_VISUAL_TOTAL_BYTES if max_total_bytes is None else max_total_bytes
    )
    effective_pixels = (
        MAX_VISUAL_IMAGE_DECODE_PIXELS
        if max_decode_pixels is None
        else max_decode_pixels
    )

    attachments: list[ProviderVisualAttachment] = []
    total_bytes = 0

    for record in records:
        if cancel_flag is not None and cancel_flag.is_set():
            raise VisualReviewCancelledError("视觉复核图像准备已取消。")

        safe_bytes, verified_mime = read_verified_ooxml_asset(
            record.archive_path,
            part_path=record.part_path,
            expected_sha256=record.expected_sha256,
            expected_mime=record.expected_mime,
        )

        if cancel_flag is not None and cancel_flag.is_set():
            raise VisualReviewCancelledError("视觉复核图像准备已取消。")

        out_bytes, out_mime, width, height = _reencode_bounded_raster(
            safe_bytes,
            verified_mime,
            max_edge=effective_edge,
            max_bytes=effective_img_bytes,
            max_decode_pixels=effective_pixels,
        )

        total_bytes += len(out_bytes)
        if total_bytes > effective_total_bytes:
            raise WorkspaceError(
                413,
                "visual_review_budget_exceeded",
                "本轮视觉复核图像总大小超出安全上限，未发送图片。",
            )

        encoded = base64.b64encode(out_bytes).decode("ascii")
        data_url = f"data:{out_mime};base64,{encoded}"
        attachments.append(
            ProviderVisualAttachment(
                citation_id=record.citation_id,
                asset_id=record.asset_id,
                mime=out_mime,
                data_url=data_url,
                byte_size=len(out_bytes),
                width=width,
                height=height,
                sha256=hashlib.sha256(out_bytes).hexdigest(),
                label=record.label,
            )
        )

    return attachments


def no_eligible_image_message(*, has_scanned_pdf_match: bool) -> str:
    """Return a concise, honest message explaining why visual review could not send images."""
    if has_scanned_pdf_match:
        return (
            "当前视觉复核仅支持已索引 PPTX/DOCX 中的相关内嵌图表与图片；"
            "扫描 PDF 沿用本地 OCR 文本与原页定位，不上传整份文档或整页截图。"
            "请关闭视觉复核以进行文本问答。"
        )
    return (
        "当前问题在所选资料中未匹配到可复核的相关内嵌图表或图片，未向模型发送图片。"
        "请在问题中注明图号或标题，并确认已选择对应的 PPTX/DOCX。"
    )


__all__ = [
    "MAX_DOCX_ADJACENT_BLOCK_DISTANCE",
    "MAX_VISUAL_IMAGE_BYTES",
    "MAX_VISUAL_IMAGE_DECODE_PIXELS",
    "MAX_VISUAL_IMAGE_EDGE",
    "MAX_VISUAL_REVIEW_IMAGES",
    "MAX_VISUAL_TOTAL_BYTES",
    "WORKSPACE_VISION_MODEL_ENV",
    "WORKSPACE_VISUAL_REVIEW_ENV",
    "VerifiedAssetRecord",
    "VisualReviewCancelledError",
    "get_configured_vision_model",
    "get_visual_review_unavailable_reason",
    "is_positively_known_vision_model",
    "is_visual_review_available",
    "is_visual_review_enabled",
    "no_eligible_image_message",
    "prepare_visual_attachments_sync",
    "require_configured_vision_model",
    "resolve_verified_asset_records",
    "select_visual_candidate_chunks",
]
