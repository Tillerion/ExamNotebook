"""Ephemeral chat attachments (up to 9 images + temp documents), vision relay, and one-click archival to sources."""

from __future__ import annotations

import base64
import hashlib
import io
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict

from ..common import WorkspaceError, require_notebook, utc_now
from ..db import WorkspaceStore
from .contracts import (
    MAX_CHAT_DOC_ATTACHMENTS,
    MAX_CHAT_IMAGE_ATTACHMENTS,
    ProviderVisualAttachment,
)

MAX_CHAT_UPLOAD_IMAGE_RAW_BYTES = 20 * 1024 * 1024
MAX_CHAT_UPLOAD_DOC_RAW_BYTES = 25 * 1024 * 1024
MAX_CHAT_IMAGE_EDGE = 1600
MAX_CHAT_STORED_IMAGE_BYTES = 1_250_000
MAX_CHAT_DOC_EXTRACTED_CHARS = 36_000
LARGE_PDF_PAGE_HINT_THRESHOLD = 40

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
_TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".json",
        ".py",
        ".sql",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".go",
        ".rs",
        ".html",
        ".css",
        ".xml",
        ".yaml",
        ".yml",
    }
)
_DOC_EXTENSIONS = _TEXT_EXTENSIONS | {".pdf", ".docx", ".pptx"}


class ChatAttachmentMeta(BaseModel):
    """Lightweight serialized chat attachment metadata (no raw blob)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    notebook_id: str
    kind: Literal["image", "document"]
    filename: str
    mime: str
    byte_size: int
    width: int | None = None
    height: int | None = None
    preview_url: str | None = None
    extracted_chars: int = 0
    large_document_hint: bool = False
    saved_source_id: str | None = None
    created_at: str


def _safe_filename(raw: str | None, fallback: str) -> str:
    cleaned = Path(str(raw or "").strip()).name.replace("\x00", "").strip()
    if not cleaned:
        return fallback
    return cleaned[:160]


def _encode_chat_image_bytes(raw_bytes: bytes) -> tuple[bytes, Literal["image/png", "image/jpeg", "image/webp"], int, int]:
    """Decode, orient, bound-resize, and compress a chat image safely."""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            img = ImageOps.exif_transpose(opened)
            img.load()
            w, h = img.size
            if w <= 0 or h <= 0 or w * h > 40_000_000:
                raise WorkspaceError(413, "invalid_image", "图片分辨率异常或过大，无法处理。")
            if max(w, h) > MAX_CHAT_IMAGE_EDGE:
                scale = MAX_CHAT_IMAGE_EDGE / float(max(w, h))
                img = img.resize(
                    (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                    Image.Resampling.LANCZOS,
                )
            w, h = img.size
            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            )
            # Try crisp PNG first for screenshots with sharp formulas/text if within budget
            if has_alpha or len(raw_bytes) <= MAX_CHAT_STORED_IMAGE_BYTES:
                buf = io.BytesIO()
                if has_alpha:
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    rgba = img.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    img_rgb = bg
                else:
                    img_rgb = img.convert("RGB")
                img_rgb.save(buf, format="PNG", optimize=True)
                png_bytes = buf.getvalue()
                if len(png_bytes) <= MAX_CHAT_STORED_IMAGE_BYTES:
                    return png_bytes, "image/png", w, h
            else:
                img_rgb = img.convert("RGB")

            for quality in (90, 82, 72, 60):
                buf = io.BytesIO()
                img_rgb.save(buf, format="JPEG", quality=quality, optimize=True)
                jpg_bytes = buf.getvalue()
                if len(jpg_bytes) <= MAX_CHAT_STORED_IMAGE_BYTES:
                    return jpg_bytes, "image/jpeg", w, h

            # Final downscale fallback for ultra-dense images
            img_small = img_rgb.copy()
            img_small.thumbnail((1100, 1100), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img_small.save(buf, format="JPEG", quality=72, optimize=True)
            out_bytes = buf.getvalue()
            if len(out_bytes) > MAX_CHAT_STORED_IMAGE_BYTES:
                raise WorkspaceError(413, "visual_review_budget_exceeded", "单张图片压缩后仍超出安全大小限制。")
            return out_bytes, "image/jpeg", img_small.size[0], img_small.size[1]
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(422, "invalid_image", "无法解析该图片文件，请确认格式为 PNG/JPG/WebP。") from exc


def _extract_temp_doc_text(filename: str, raw_bytes: bytes) -> tuple[str, bool]:
    """Quickly extract text from a temporary document without running MinerU/chunk indexing."""
    ext = Path(filename).suffix.lower()
    if ext in {".docx", ".pptx"}:
        from .ooxml import extract_ooxml_attachment

        return extract_ooxml_attachment(raw_bytes, ext, MAX_CHAT_DOC_EXTRACTED_CHARS)
    if ext == ".pdf":
        parts: list[str] = []
        total_pages = 0
        try:
            import pypdfium2 as pdfium  # type: ignore[import-untyped]

            doc = pdfium.PdfDocument(raw_bytes)
            try:
                total_pages = len(doc)
                max_pages = min(total_pages, LARGE_PDF_PAGE_HINT_THRESHOLD)
                for i in range(max_pages):
                    page = doc[i]
                    tp = page.get_textpage()
                    txt = (tp.get_text_bounded() or "").strip()
                    if txt:
                        parts.append(f"[第 {i + 1} 页]\n{txt}")
                    tp.close()
                    page.close()
                    if sum(len(p) for p in parts) >= MAX_CHAT_DOC_EXTRACTED_CHARS:
                        break
            finally:
                doc.close()
        except Exception:
            try:
                from pypdf import PdfReader

                reader = PdfReader(io.BytesIO(raw_bytes))
                total_pages = len(reader.pages)
                for i, page in enumerate(reader.pages[:LARGE_PDF_PAGE_HINT_THRESHOLD]):
                    txt = (page.extract_text() or "").strip()
                    if txt:
                        parts.append(f"[第 {i + 1} 页]\n{txt}")
                    if sum(len(p) for p in parts) >= MAX_CHAT_DOC_EXTRACTED_CHARS:
                        break
            except Exception as exc:
                raise WorkspaceError(422, "invalid_input", "无法提取临时 PDF 文本，请尝试存入本课资料库解析。") from exc
        joined = "\n\n".join(parts).strip()
        large = total_pages > LARGE_PDF_PAGE_HINT_THRESHOLD or len(joined) > MAX_CHAT_DOC_EXTRACTED_CHARS
        return joined[:MAX_CHAT_DOC_EXTRACTED_CHARS], large

    # Plain text / Markdown / code / CSV
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = raw_bytes.decode("gb18030", errors="replace")
        except Exception:
            text = raw_bytes.decode("utf-8", errors="replace")
    text = text.replace("\x00", "").strip()
    large = len(text) > MAX_CHAT_DOC_EXTRACTED_CHARS
    return text[:MAX_CHAT_DOC_EXTRACTED_CHARS], large


def image_blob_intact(row: sqlite3.Row) -> bool:
    """Check stored chat or note image bytes before giving them a new owner."""
    blob = row["content_blob"]
    return (
        isinstance(blob, bytes) and bool(blob) and len(blob) == row["byte_size"]
        and hashlib.sha256(blob).hexdigest() == row["sha256"]
    )


def _build_preview_url(notebook_id: str, attachment_id: str, kind: str) -> str | None:
    if kind != "image":
        return None
    return f"/api/v1/notebooks/{notebook_id}/chat-attachments/{attachment_id}/content"


# Older workspaces can retain IDs of sources that were later deleted.
LIVE_SOURCE_COLUMN = (
    "(SELECT s.id FROM sources s WHERE s.id=chat_attachments.saved_source_id "
    "AND s.notebook_id=chat_attachments.notebook_id) AS saved_source_id"
)


def row_to_chat_attachment_meta(row: sqlite3.Row) -> ChatAttachmentMeta:
    extracted = str(row["extracted_text"] or "")
    kind: Literal["image", "document"] = "image" if row["kind"] == "image" else "document"
    nb_id = str(row["notebook_id"])
    att_id = str(row["id"])
    return ChatAttachmentMeta(
        id=att_id,
        notebook_id=nb_id,
        kind=kind,
        filename=str(row["filename"]),
        mime=str(row["mime"]),
        byte_size=int(row["byte_size"]),
        width=int(row["width"]) if row["width"] is not None else None,
        height=int(row["height"]) if row["height"] is not None else None,
        preview_url=_build_preview_url(nb_id, att_id, kind),
        extracted_chars=len(extracted),
        large_document_hint=bool(kind == "document" and len(extracted) >= MAX_CHAT_DOC_EXTRACTED_CHARS),
        saved_source_id=str(row["saved_source_id"]) if row["saved_source_id"] else None,
        created_at=str(row["created_at"]),
    )


@dataclass(frozen=True)
class PreparedAttachment:
    meta: ChatAttachmentMeta
    content: bytes
    text: str
    sha256: str


def prepare_chat_attachment(
    notebook_id: str,
    *,
    filename: str,
    content_type: str | None,
    raw_bytes: bytes,
    attachment_id: str,
) -> PreparedAttachment:
    """Decode outside the write lock. A bad sibling must not leave partial uploads."""
    if not raw_bytes:
        raise WorkspaceError(422, "invalid_input", "上传的附件为空。")
    safe_name = _safe_filename(filename, "attachment")
    ext = Path(safe_name).suffix.lower()
    ctype = (content_type or "").split(";", 1)[0].strip().lower()

    is_heic = ext in {".heic", ".heif"} or ctype in {"image/heic", "image/heif"}
    is_image = is_heic or ext in _IMAGE_EXTENSIONS or ctype.startswith("image/")
    if is_image:
        if len(raw_bytes) > MAX_CHAT_UPLOAD_IMAGE_RAW_BYTES:
            raise WorkspaceError(413, "file_too_large", "单张图片超过 20 MB 上限。")
        try:
            stored_blob, mime, w, h = _encode_chat_image_bytes(raw_bytes)
        except WorkspaceError as exc:
            if is_heic and exc.status != 413:
                raise WorkspaceError(415, "unsupported_media_type", "无法读取 HEIC/HEIF 图片，请转为 JPG 或 PNG 再上传。") from None
            raise
        kind: Literal["image", "document"] = "image"
        extracted_text = ""
        large_hint = False
    elif ext in _DOC_EXTENSIONS or ctype.startswith("text/") or ctype == "application/pdf":
        if len(raw_bytes) > MAX_CHAT_UPLOAD_DOC_RAW_BYTES:
            raise WorkspaceError(413, "file_too_large", "临时文档超过 25 MB 上限，建议直接上传到本课资料库。")
        extracted_text, large_hint = _extract_temp_doc_text(safe_name, raw_bytes)
        stored_blob = raw_bytes
        mime = "application/pdf" if ext == ".pdf" else (ctype or "text/plain")
        w, h = None, None
        kind = "document"
    else:
        raise WorkspaceError(
            415,
            "unsupported_media_type",
            f"临时附件暂不支持该格式（{ext or ctype or '未知'}）。图片支持 PNG/JPG/WebP，文档支持 PDF/DOCX/PPTX/MD/TXT/代码；旧版 Office 请先另存为 DOCX 或 PPTX。",
        )

    meta = ChatAttachmentMeta(
        id=attachment_id,
        notebook_id=notebook_id,
        kind=kind,
        filename=safe_name,
        mime=mime,
        byte_size=len(stored_blob),
        width=w,
        height=h,
        preview_url=_build_preview_url(notebook_id, attachment_id, kind),
        extracted_chars=len(extracted_text),
        large_document_hint=large_hint,
        saved_source_id=None,
        created_at=utc_now(),
    )
    return PreparedAttachment(meta, stored_blob, extracted_text, hashlib.sha256(stored_blob).hexdigest())


def store_chat_attachments(
    store: WorkspaceStore,
    notebook_id: str,
    conversation_id: str | None,
    items: Sequence[PreparedAttachment],
) -> list[ChatAttachmentMeta]:
    """Commit a whole batch, or recover a completed batch after a lost response."""
    with store.transaction(write=True) as conn:
        require_notebook(conn, notebook_id)
        if conversation_id and not conn.execute(
            "SELECT 1 FROM conversations WHERE id=? AND notebook_id=?", (conversation_id, notebook_id),
        ).fetchone():
            raise WorkspaceError(404, "not_found", "对话不存在，请重新打开对话后添加附件。")
        result = []
        for item in items:
            meta = item.meta
            existing = conn.execute(
                "SELECT notebook_id, conversation_id, message_id, filename, mime, sha256, created_at "
                "FROM chat_attachments WHERE id=?", (meta.id,),
            ).fetchone()
            if existing:
                if (existing["notebook_id"] != notebook_id or existing["conversation_id"] != conversation_id
                        or existing["message_id"] or existing["filename"] != meta.filename
                        or existing["mime"] != meta.mime or existing["sha256"] != item.sha256):
                    raise WorkspaceError(409, "upload_conflict", "附件上传记录已变化，请重新选择文件。")
                result.append(meta.model_copy(update={"created_at": existing["created_at"]}))
                continue
            conn.execute(
                """
                INSERT INTO chat_attachments (
                    id, notebook_id, conversation_id, kind, filename, mime,
                    byte_size, width, height, sha256, content_blob, extracted_text, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (meta.id, notebook_id, conversation_id, meta.kind, meta.filename, meta.mime,
                 meta.byte_size, meta.width, meta.height, item.sha256, item.content, item.text, meta.created_at),
            )
            result.append(meta)
        return result


def list_pending_attachments(
    store: WorkspaceStore, notebook_id: str, conversation_id: str, ids: Sequence[str],
) -> list[ChatAttachmentMeta]:
    """Return metadata for this tab's draft, never other drafts or sent files."""
    ordered = list(dict.fromkeys(ids))
    placeholders = ",".join("?" for _ in ordered)
    with store.transaction(write=False) as conn:
        require_notebook(conn, notebook_id)
        rows = conn.execute(
            f"SELECT id, notebook_id, kind, filename, mime, byte_size, width, height, "
            f"extracted_text, {LIVE_SOURCE_COLUMN}, created_at FROM chat_attachments "
            f"WHERE notebook_id=? AND conversation_id=? AND message_id IS NULL AND id IN ({placeholders})",
            (notebook_id, conversation_id, *ordered),
        ).fetchall()
    by_id = {row["id"]: row_to_chat_attachment_meta(row) for row in rows}
    return [by_id[i] for i in ordered if i in by_id]


def get_chat_attachment_blob(
    store: WorkspaceStore, notebook_id: str, attachment_id: str
) -> tuple[bytes, str, str]:
    with store.transaction(write=False) as conn:
        require_notebook(conn, notebook_id)
        row = conn.execute(
            "SELECT content_blob, mime, filename FROM chat_attachments "
            "WHERE id = ? AND notebook_id = ?",
            (attachment_id, notebook_id),
        ).fetchone()
    if row is None or not row["content_blob"]:
        raise WorkspaceError(404, "not_found", "未找到对应的临时附件。")
    return bytes(row["content_blob"]), str(row["mime"]), str(row["filename"])


def delete_chat_attachment(
    store: WorkspaceStore, notebook_id: str, attachment_id: str
) -> None:
    with store.transaction(write=True) as conn:
        require_notebook(conn, notebook_id)
        row = conn.execute(
            "SELECT message_id FROM chat_attachments WHERE id = ? AND notebook_id = ?",
            (attachment_id, notebook_id),
        ).fetchone()
        if row is None:
            return
        if row["message_id"] is not None:
            raise WorkspaceError(409, "attachment_committed", "已随消息发送的附件无法单独删除。")
        conn.execute(
            "DELETE FROM chat_attachments WHERE id = ? AND notebook_id = ?",
            (attachment_id, notebook_id),
        )


def load_chat_attachments_for_turn(
    conn: sqlite3.Connection,
    notebook_id: str,
    attachment_ids: Sequence[str],
) -> tuple[list[ProviderVisualAttachment], list[tuple[str, str]], list[ChatAttachmentMeta]]:
    """Validate and materialize temporary chat attachments for a single Q&A turn."""
    if not attachment_ids:
        return [], [], []
    placeholders = ",".join("?" for _ in attachment_ids)
    rows = conn.execute(
        f"SELECT id, notebook_id, kind, filename, mime, byte_size, width, height, sha256, "
        f"content_blob, extracted_text, {LIVE_SOURCE_COLUMN}, created_at "
        f"FROM chat_attachments WHERE notebook_id = ? AND id IN ({placeholders})",
        (notebook_id, *attachment_ids),
    ).fetchall()
    by_id = {str(r["id"]): r for r in rows}
    if len(by_id) != len(attachment_ids):
        raise WorkspaceError(404, "not_found", "部分临时附件不存在或不属于当前课程，请重新上传。")

    visuals: list[ProviderVisualAttachment] = []
    docs: list[tuple[str, str]] = []
    metas: list[ChatAttachmentMeta] = []
    for aid in attachment_ids:
        row = by_id[aid]
        meta = row_to_chat_attachment_meta(row)
        metas.append(meta)
        if meta.kind == "image":
            blob = bytes(row["content_blob"] or b"")
            if not blob:
                continue
            b64 = base64.b64encode(blob).decode("ascii")
            mime = meta.mime if meta.mime in ("image/png", "image/jpeg", "image/webp") else "image/jpeg"
            visuals.append(
                ProviderVisualAttachment(
                    citation_id="",
                    asset_id=f"chat-{meta.id[:12]}",
                    mime=mime,  # type: ignore[arg-type]
                    data_url=f"data:{mime};base64,{b64}",
                    byte_size=len(blob),
                    width=meta.width or 1,
                    height=meta.height or 1,
                    sha256=str(row["sha256"]),
                    label=meta.filename,
                    purpose="chat_attachment",
                )
            )
        else:
            txt = str(row["extracted_text"] or "").strip()
            if txt:
                docs.append((meta.filename, txt))

    if len(visuals) > MAX_CHAT_IMAGE_ATTACHMENTS:
        raise WorkspaceError(
            413,
            "visual_review_budget_exceeded",
            f"单轮最多上传 {MAX_CHAT_IMAGE_ATTACHMENTS} 张图片，当前选择了 {len(visuals)} 张。",
        )
    if len(docs) > MAX_CHAT_DOC_ATTACHMENTS:
        raise WorkspaceError(
            413,
            "invalid_input",
            f"单轮最多附带 {MAX_CHAT_DOC_ATTACHMENTS} 份临时文档，更多资料请存入本课资料库。",
        )
    return visuals, docs, metas


def bind_chat_attachments_to_message(
    conn: sqlite3.Connection,
    *,
    notebook_id: str,
    conversation_id: str,
    message_id: str,
    attachment_ids: Sequence[str],
) -> None:
    if not attachment_ids:
        return
    placeholders = ",".join("?" for _ in attachment_ids)
    conn.execute(
        f"UPDATE chat_attachments SET conversation_id = ?, message_id = ? "
        f"WHERE notebook_id = ? AND id IN ({placeholders}) AND message_id IS NULL",
        (conversation_id, message_id, notebook_id, *attachment_ids),
    )


def list_message_attachments_map(
    conn: sqlite3.Connection,
    notebook_id: str,
    message_ids: Sequence[str],
) -> dict[str, list[ChatAttachmentMeta]]:
    if not message_ids:
        return {}
    placeholders = ",".join("?" for _ in message_ids)
    try:
        rows = conn.execute(
            f"SELECT id, notebook_id, message_id, kind, filename, mime, byte_size, width, height, "
            f"extracted_text, {LIVE_SOURCE_COLUMN}, created_at "
            f"FROM chat_attachments WHERE notebook_id = ? AND message_id IN ({placeholders}) "
            f"ORDER BY created_at ASC",
            (notebook_id, *message_ids),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    out: dict[str, list[ChatAttachmentMeta]] = {}
    for row in rows:
        mid = str(row["message_id"])
        out.setdefault(mid, []).append(row_to_chat_attachment_meta(row))
    return out


async def save_chat_attachment_to_sources(
    store: WorkspaceStore,
    request: Any,
    response: Any,
    notebook_id: str,
    attachment_id: str,
) -> dict[str, Any]:
    """Archive a temporary chat attachment into permanent Course Sources ('补充资料') and trigger indexing."""
    import tempfile
    from ..sources import APPROVED_FORMATS, _ingest_staged_source

    with store.transaction(write=False) as conn:
        require_notebook(conn, notebook_id)
        row = conn.execute(
            f"SELECT id, filename, mime, content_blob, {LIVE_SOURCE_COLUMN} "
            "FROM chat_attachments WHERE id = ? AND notebook_id = ?",
            (attachment_id, notebook_id),
        ).fetchone()
    if row is None or not row["content_blob"]:
        raise WorkspaceError(404, "not_found", "未找到对应的临时附件。")
    if row["saved_source_id"]:
        return {
            "attachment_id": attachment_id,
            "source_id": str(row["saved_source_id"]),
            "already_saved": True,
        }

    filename = str(row["filename"])
    mime = str(row["mime"] or "")
    blob = bytes(row["content_blob"])
    ext = Path(filename).suffix.lower()
    if ext not in APPROVED_FORMATS:
        mime_to_ext = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
            "application/pdf": ".pdf",
            "text/markdown": ".md",
            "text/csv": ".csv",
            "text/tab-separated-values": ".tsv",
        }
        ext = mime_to_ext.get(mime, ".txt")
        if not filename.lower().endswith(ext):
            filename = f"{filename}{ext}"
    spec = APPROVED_FORMATS[ext]
    store.staging.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=store.staging, suffix=".upload", delete=False) as handle:
        staged = Path(handle.name)
        try:
            handle.write(blob)
        except OSError:
            handle.close()
            staged.unlink(missing_ok=True)
            raise
    source = await _ingest_staged_source(
        store,
        request,
        response,
        notebook_id,
        staged,
        filename,
        spec,
        len(blob),
        hashlib.sha256(blob).hexdigest(),
        folder_kind="supplementary",
        dedupe_reuse=True,
    )
    with store.transaction(write=True) as conn:
        conn.execute(
            "UPDATE chat_attachments SET saved_source_id = ? WHERE id = ? AND notebook_id = ?",
            (source.id, attachment_id, notebook_id),
        )
    return {
        "attachment_id": attachment_id,
        "source_id": source.id,
        "filename": source.filename,
        "index_status": source.index_status,
        "already_saved": False,
    }


@dataclass(frozen=True)
class SubscriptionRecipient:
    """A subscription slot has no Hub provider id or Hub credentials."""

    name: str = "Codex 官方订阅"
    id: None = None
    protocol: str = "codex_siwc"


def resolve_vision_helper_runtime(
    conn: sqlite3.Connection,
) -> tuple[Any, str] | None:
    """Resolve explicit 'vision' capability slot, or auto-pick an enabled vision-capable Hub model."""
    from ..providers.registry import get_provider_runtime, has_slot_binding, list_providers, resolve_slot_runtime

    explicit = resolve_slot_runtime(conn, "vision")
    if explicit is not None:
        runtime, model, _ = explicit
        entry = runtime.find_model(model)
        if entry and entry.enabled and (entry.supports_vision or "image" in (entry.input_modalities or [])):
            return runtime, model
        return None
    if has_slot_binding(conn, "vision"):
        return None

    for prov in list_providers(conn):
        if not prov.enabled or prov.protocol in ("codex_siwc", "local_cli"):
            continue
        vision_models = [
            m
            for m in prov.models
            if m.enabled and (m.supports_vision or "image" in (m.input_modalities or []))
        ]
        if vision_models:
            try:
                rt = get_provider_runtime(conn, prov.id, require_enabled=True)
                return rt, vision_models[0].id
            except WorkspaceError:
                continue
    return None


async def transcribe_images_with_vision_relay(
    images: Sequence[ProviderVisualAttachment],
    *,
    vision_runtime: Any,
    vision_model: str,
    user_question: str,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_seconds: float = 45.0,
) -> tuple[str, str]:
    """Use a vision-capable helper model to faithfully transcribe images for a text-only primary model."""
    from ..providers.adapters import run_hub_completion

    instructions = (
        "你是高精度的学术识图转写助手。用户将发送 1~9 张题目、讲义、图表或手写草稿图片。"
        "你的唯一职责是忠实、完整、精确地提取图片内容供后续推理模型解答，不要提前替用户给出最终答案：\n"
        "1. 逐图按顺序转写全部题干文字、选项（A/B/C/D）、条件和要求；\n"
        "2. 所有数学公式、上下标、矩阵、分数、积分、极限必须转写为标准 LaTeX（行内 `$...$`，独立 `$$...$$`）；\n"
        "3. 若包含几何图形、坐标系、电路图、E-R 图、表格或流程图，请用清晰的结构化文字准确描述图形元素、标注数值、连线关系与坐标特征；\n"
        "4. 若包含学生手写解题步骤，请逐行原样转写（绝不擅自帮学生纠错，字迹不清处标 `[字迹不清: 疑似...]`）。"
    )
    labels = "、".join(att.label or att.asset_id for att in images)
    prompt = (
        f"请完整转写以下 {len(images)} 张图片（{labels}）中的题目、公式、图表与手写过程。"
        f"\n用户提问参考：{user_question.strip()[:300]}"
    )
    if isinstance(vision_runtime, SubscriptionRecipient):
        from ... import subscription
        from ...cloud import policy
        from .provider import is_responses_available

        policy.require_inference()
        if not vision_model or not is_responses_available():
            raise WorkspaceError(422, "vision_model_required", "订阅看图模型不可用，请重新选择。")
        try:
            res = await subscription.run_structured_response(
                input_items=[{"role": "user", "content": [
                    {"type": "input_text", "text": prompt},
                    *({"type": "input_image", "image_url": image.data_url, "detail": "high"} for image in images),
                ]}],
                instructions=instructions, selected_model=vision_model, require_vision=True,
                overall_timeout=timeout_seconds, transport=transport,
            )
        except subscription.OutputTruncated as exc:
            raise WorkspaceError(
                502,
                "vision_relay_truncated",
                f"订阅看图模型「{vision_runtime.name} · {vision_model}」转写图片时达到输出长度上限被截断，"
                "为避免按残缺题干误答，本次未发给主模型也未保存；请重试、精简图片数量或更换看图模型。",
            ) from exc
        except subscription.Unavailable as exc:
            raise WorkspaceError(422, "vision_relay_failed", "订阅看图模型不可用或转写失败，请重新选择或重试。") from exc
        if not res.output_text.strip():
            raise WorkspaceError(502, "vision_relay_failed", "订阅看图模型未返回转写内容，请重试。")
        return res.output_text.strip(), f"当前主模型不支持直接看图，已由「{vision_runtime.name} · {res.model}」识图转写后交由主模型解答。"

    res = await run_hub_completion(
        vision_runtime,
        model=vision_model,
        instructions=instructions,
        user_prompt=prompt,
        visual_attachments=list(images),
        reasoning_effort="off",
        timeout_seconds=min(60.0, max(20.0, timeout_seconds)),
        transport=transport,
    )
    if res.truncated:
        raise WorkspaceError(
            502,
            "vision_relay_truncated",
            f"辅助看图模型「{res.provider_name} · {res.model}」转写图片时达到输出长度上限被截断，"
            "为避免按残缺题干误答，本次未发给主模型也未保存；请重试、精简图片数量或更换看图模型。",
        )
    if not res.output_text.strip():
        raise WorkspaceError(
            502,
            "vision_relay_failed",
            f"辅助看图模型「{res.provider_name} · {res.model}」未返回有效转写内容，本次未发给主模型也未保存，请重试。",
        )
    notice = f"当前主模型不支持直接看图，已由「{res.provider_name} · {res.model}」识图转写后交由主模型解答。"
    return res.output_text.strip(), notice
