"""Extract structured, clean Mistake Book entries from a chat turn (images + AI answer) and persist with independent image copies."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..common import WorkspaceError, require_notebook, utc_now
from ..db import WorkspaceStore
from ..knowledge.chat_attachments import (
    ChatAttachmentMeta,
    image_blob_intact,
    list_message_attachments_map,
    resolve_vision_helper_runtime,
)
from ..knowledge.contracts import ProviderVisualAttachment
from .models import ForgeDifficulty, MistakeImageMeta, MistakeResponse
from .quiz_service import _row_to_mistake, serialize_mistakes

CANONICAL_MISTAKE_REASONS: tuple[str, ...] = (
    "条件误读",
    "公式误用",
    "推理失误",
    "方法不当",
    "单位符号",
    "读图失误",
    "粗心大意",
    "知识遗忘",
)

ExtractedQuestionType = Literal[
    "single_choice",
    "multiple_choice",
    "true_false",
    "fill_blank",
    "review_only",
]


class ExtractMistakesFromTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(min_length=1, max_length=80)
    user_message_id: str = Field(min_length=1, max_length=80)
    assistant_message_id: str = Field(min_length=1, max_length=80)
    provider_id: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, max_length=120)


class ExtractedMistakeDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question_type: ExtractedQuestionType = "review_only"
    stem: str = Field(min_length=1, max_length=8000)
    options: list[str] = Field(default_factory=list, max_length=8)
    answer: Any = ""
    explanation: str = Field(default="", max_length=12000)
    hint: str = Field(default="", max_length=200)
    knowledge_point: str = Field(default="", max_length=40)
    difficulty: ForgeDifficulty = "L3"
    tags: list[str] = Field(default_factory=list, max_length=8)
    reasons: list[str] = Field(default_factory=list, max_length=4)
    has_essential_figure: bool = False


class ExtractMistakesFromTurnResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    drafts: list[ExtractedMistakeDraft]
    source_attachments: list[ChatAttachmentMeta] = Field(default_factory=list)
    used_model: str = ""


class SaveChatMistakeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_type: ExtractedQuestionType = "review_only"
    stem: str = Field(min_length=1, max_length=8000)
    options: list[str] = Field(default_factory=list, max_length=8)
    answer: Any = ""
    explanation: str = Field(default="", max_length=12000)
    hint: str = Field(default="", max_length=200)
    knowledge_point: str = Field(default="", max_length=40)
    difficulty: ForgeDifficulty = "L3"
    tags: list[str] = Field(default_factory=list, max_length=12)
    reasons: list[str] = Field(default_factory=list, max_length=8)
    user_note: str = Field(default="", max_length=2000)
    keep_images: bool = True


class SaveChatMistakesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SaveChatMistakeItem] = Field(min_length=1, max_length=10)
    save_as: Literal["mistake", "good"] = "mistake"
    folder_id: str | None = Field(default=None, max_length=80)
    source_attachment_ids: list[str] = Field(default_factory=list, max_length=9)
    source_citation: str = Field(default="", max_length=200)


class SaveChatMistakesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    added: int
    existing: int
    items: list[MistakeResponse]


def _extract_plain_message_text(raw_content_json: str, role: str) -> str:
    try:
        parsed = json.loads(raw_content_json)
    except Exception:
        return ""
    if not isinstance(parsed, dict):
        return ""
    if role == "user":
        parts = []
        txt = str(parsed.get("text") or "").strip()
        if txt:
            parts.append(txt)
        exam_ctx = str(parsed.get("exam_context") or "").strip()
        if exam_ctx:
            parts.append(exam_ctx)
        return "\n\n".join(parts)
    if parsed.get("schema_version") == 4:
        return str(parsed.get("raw_text") or "").strip()
    if parsed.get("schema_version") == 3:
        blocks = parsed.get("blocks") or []
        return "\n\n".join(
            str(b.get("markdown") or "") for b in blocks if isinstance(b, dict) and b.get("markdown")
        ).strip()
    parts = parsed.get("parts") or []
    return "\n\n".join(
        str(p.get("markdown") or "") for p in parts if isinstance(p, dict) and p.get("markdown")
    ).strip()


def _strip_chat_fences_for_fallback(text: str) -> str:
    cleaned = re.sub(r"```(?:spec|widget|mermaid|chart|echarts|vis-chart)[\s\S]*?```", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _parse_json_loose(raw_text: str) -> dict[str, Any] | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(text[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def _normalize_draft(raw: dict[str, Any], *, has_images: bool) -> ExtractedMistakeDraft | None:
    stem = str(raw.get("stem") or "").strip()
    if not stem:
        return None
    qtype = str(raw.get("question_type") or "review_only").strip()
    if qtype not in ("single_choice", "multiple_choice", "true_false", "fill_blank", "review_only"):
        qtype = "review_only"
    raw_opts = raw.get("options")
    options = [str(o).strip() for o in raw_opts if str(o).strip()][:8] if isinstance(raw_opts, list) else []
    if qtype in ("single_choice", "multiple_choice") and len(options) < 2:
        qtype = "review_only"
        options = []
    answer = raw.get("answer")
    if answer is None:
        answer = ""
    if qtype == "true_false":
        ans_l = str(answer).strip().lower()
        if ans_l in ("true", "t", "yes", "1", "对", "正确"):
            answer = True
        elif ans_l in ("false", "f", "no", "0", "错", "错误"):
            answer = False
    explanation = str(raw.get("explanation") or "").strip()
    hint = str(raw.get("hint") or "").strip()[:200]
    kp = str(raw.get("knowledge_point") or "").strip()[:40]
    diff_raw = str(raw.get("difficulty") or "L3").strip()
    diff_alias = {
        "easy": "L2",
        "medium": "L3",
        "hard": "L4",
        "基础": "L1",
        "简单": "L2",
        "中等": "L3",
        "较难": "L4",
        "压轴": "L5",
    }
    diff = diff_alias.get(diff_raw.lower(), diff_raw.upper() if diff_raw.lower().startswith("l") else diff_raw)
    if diff not in ("default", "L1", "L2", "L3", "L4", "L5"):
        diff = "L3"
    raw_tags = raw.get("tags")
    tags = [str(t).strip()[:24] for t in raw_tags if str(t).strip()][:6] if isinstance(raw_tags, list) else []
    raw_reasons = raw.get("reasons")
    reasons = (
        [str(r).strip() for r in raw_reasons if str(r).strip() in CANONICAL_MISTAKE_REASONS][:3]
        if isinstance(raw_reasons, list)
        else []
    )
    has_fig = bool(raw.get("has_essential_figure")) if "has_essential_figure" in raw else has_images
    return ExtractedMistakeDraft(
        question_type=qtype,  # type: ignore[arg-type]
        stem=stem[:8000],
        options=options,
        answer=answer,
        explanation=explanation[:12000],
        hint=hint,
        knowledge_point=kp,
        difficulty=diff,  # type: ignore[arg-type]
        tags=tags,
        reasons=reasons,
        has_essential_figure=has_fig,
    )


async def extract_mistakes_from_chat_turn(
    store: WorkspaceStore,
    notebook_id: str,
    req: ExtractMistakesFromTurnRequest,
) -> ExtractMistakesFromTurnResponse:
    """Use an LLM to distill a clean, standalone Mistake Book draft from a chat turn's images + answer."""
    from ..providers.adapters import run_hub_completion
    from ..providers.registry import get_provider_runtime, list_providers, resolve_slot_runtime

    with store.transaction(write=False) as conn:
        require_notebook(conn, notebook_id)
        conv = conn.execute(
            "SELECT id FROM conversations WHERE id = ? AND notebook_id = ?",
            (req.conversation_id, notebook_id),
        ).fetchone()
        if conv is None:
            raise WorkspaceError(404, "not_found", "未找到对应会话。")
        msg_rows = conn.execute(
            "SELECT id, role, content_json FROM messages WHERE conversation_id = ? AND id IN (?, ?)",
            (req.conversation_id, req.user_message_id, req.assistant_message_id),
        ).fetchall()
        msg_by_id = {str(r["id"]): r for r in msg_rows}
        user_row = msg_by_id.get(req.user_message_id)
        asst_row = msg_by_id.get(req.assistant_message_id)
        if user_row is None or asst_row is None:
            raise WorkspaceError(404, "not_found", "未找到对应的问答消息。")

        user_text = _extract_plain_message_text(str(user_row["content_json"]), "user")
        asst_text = _extract_plain_message_text(str(asst_row["content_json"]), "assistant")

        att_map = list_message_attachments_map(conn, notebook_id, [req.user_message_id])
        att_metas = att_map.get(req.user_message_id, [])
        image_visuals: list[ProviderVisualAttachment] = []
        image_ids = [a.id for a in att_metas if a.kind == "image"]
        if image_ids:
            placeholders = ",".join("?" for _ in image_ids)
            blob_rows = conn.execute(
                f"SELECT id, filename, mime, width, height, sha256, content_blob "
                f"FROM chat_attachments WHERE notebook_id = ? AND id IN ({placeholders})",
                (notebook_id, *image_ids),
            ).fetchall()
            for r in blob_rows:
                blob = bytes(r["content_blob"] or b"")
                if not blob:
                    continue
                mime = str(r["mime"]) if str(r["mime"]) in ("image/png", "image/jpeg", "image/webp") else "image/jpeg"
                b64 = base64.b64encode(blob).decode("ascii")
                image_visuals.append(
                    ProviderVisualAttachment(
                        citation_id="",
                        asset_id=f"chat-{str(r['id'])[:12]}",
                        mime=mime,  # type: ignore[arg-type]
                        data_url=f"data:{mime};base64,{b64}",
                        byte_size=len(blob),
                        width=int(r["width"] or 1),
                        height=int(r["height"] or 1),
                        sha256=str(r["sha256"]),
                        label=str(r["filename"]),
                        purpose="chat_attachment",
                    )
                )

        # Pick best runtime: prefer vision-capable model when images exist, otherwise chat model
        runtime = None
        model_id = ""
        if req.provider_id:
            try:
                rt = get_provider_runtime(conn, req.provider_id, require_enabled=True)
            except WorkspaceError as exc:
                if exc.code in ("provider_not_found", "provider_unavailable"):
                    raise WorkspaceError(
                        422, "model_selection_invalid", "所选错题整理模型厂商已停用或不存在，请重新选择模型。"
                    ) from exc
                raise
            req_model = (req.model or "").strip()
            if req_model:
                entry = rt.find_model(req_model)
                if rt.models and (entry is None or not entry.enabled):
                    raise WorkspaceError(
                        422,
                        "model_selection_invalid",
                        f"所选模型「{rt.name} · {req_model}」已停用或不存在，请重新选择模型。",
                    )
                cand_model = req_model
            else:
                cand_model = next((m.id for m in rt.models if m.enabled), "")
                entry = rt.find_model(cand_model) if cand_model else None
                if not cand_model or (entry is not None and not entry.enabled):
                    raise WorkspaceError(
                        422,
                        "model_selection_invalid",
                        f"所选厂商「{rt.name}」当前没有已启用的可用模型，请重新选择模型。",
                    )
            supports_vis = bool(
                entry and (entry.supports_vision or "image" in (entry.input_modalities or []))
            )
            if not image_visuals or supports_vis:
                runtime, model_id = rt, cand_model
        if runtime is None and image_visuals:
            v_helper = resolve_vision_helper_runtime(conn)
            if v_helper is not None:
                runtime, model_id = v_helper
        if runtime is None:
            chat_slot = resolve_slot_runtime(conn, "chat")
            if chat_slot is not None:
                runtime, model_id, _ = chat_slot
            else:
                enabled = [p for p in list_providers(conn) if p.enabled and p.protocol != "codex_siwc"]
                for prov in enabled:
                    try:
                        cand_rt = get_provider_runtime(conn, prov.id, require_enabled=True)
                    except WorkspaceError:
                        continue
                    cand_id = next((m.id for m in cand_rt.models if m.enabled), "")
                    if cand_id:
                        runtime, model_id = cand_rt, cand_id
                        break

    fallback_explanation = _strip_chat_fences_for_fallback(asst_text)[:6000]
    fallback_draft = ExtractedMistakeDraft(
        question_type="review_only",
        stem=user_text[:4000] or "（请补充题目题干）",
        options=[],
        answer="",
        explanation=fallback_explanation,
        hint="",
        knowledge_point="",
        difficulty="L3",
        tags=[],
        reasons=[],
        has_essential_figure=bool(image_visuals),
    )

    if runtime is None or not model_id:
        return ExtractMistakesFromTurnResponse(
            drafts=[fallback_draft],
            source_attachments=att_metas,
            used_model="",
        )

    # Check if chosen runtime can receive raw images
    entry = runtime.find_model(model_id)
    send_visuals = image_visuals if (
        entry is not None and (entry.supports_vision or "image" in (entry.input_modalities or []))
    ) else []

    instructions = (
        "你是专业的「错题本结构化整理助手」。请根据用户发来的题目图片/文字和 AI 刚给出的聊天解答，"
        "提炼出 1 道或多道干净、规范、独立可读的错题本条目，严格只输出一个 JSON 对象：\n"
        "{\n"
        '  "questions": [\n'
        "    {\n"
        '      "question_type": "single_choice | multiple_choice | true_false | fill_blank | review_only",\n'
        '      "stem": "完整、准确、去除了聊天口水话的标准题干（数学公式用 $...$ 或 $$...$$）",\n'
        '      "options": ["A. ...", "B. ...", "C. ...", "D. ..."],\n'
        '      "answer": "单选填选项字母如 C；多选填字母数组如 [\\"A\\",\\"C\\"]；判断填 true/false；填空或解答题填干净的标准参考答案 Markdown",\n'
        '      "explanation": "独立重写的一份清晰、严谨、教科书风格的分步解析（严禁照搬聊天里的开场白、客套话或与本题无关的追问）",\n'
        '      "hint": "一句话核心破题思路（不超过 60 字）",\n'
        '      "knowledge_point": "核心知识板块名称（不超过 20 字，如：关系模式规范化 / 洛必达法则）",\n'
        '      "difficulty": "L1 | L2 | L3 | L4 | L5（L1基础、L3中等、L5压轴）",\n'
        '      "tags": ["标签1", "标签2"],\n'
        '      "reasons": ["从以下固定列表中选 0~2 个最相关易错原因：条件误读、公式误用、推理失误、方法不当、单位符号、读图失误、粗心大意、知识遗忘"],\n'
        '      "has_essential_figure": true\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "硬性规则：\n"
        "1. 若图片中包含多道清晰独立的小题（例如第1题、第2题），请拆分为多条放入 questions（最多 6 条）；若是同一道大题的多个子问 (1)(2)，合并为 1 条 review_only。\n"
        "2. 客观题（单选/多选/判断/填空）务必准确填入 question_type、options（非选择题填 []）和 answer，便于后续互动重练。\n"
        "3. 所有数学公式使用标准 LaTeX，严禁编造题目中不存在的条件；若题干含几何图、函数图、电路图、E-R 图等纯文字不可替代的图形，将 has_essential_figure 设为 true。"
    )
    user_prompt = (
        f"【用户原提问】\n{user_text[:3000]}\n\n"
        f"【本轮 AI 解答参考（请去噪并独立整理为规范答案与解析）】\n{asst_text[:8000]}"
    )

    try:
        res = await run_hub_completion(
            runtime,
            model=model_id,
            instructions=instructions,
            user_prompt=user_prompt,
            visual_attachments=send_visuals,
            reasoning_effort="off",
            timeout_seconds=45.0,
        )
        parsed = _parse_json_loose(res.output_text)
        raw_list = parsed.get("questions") if isinstance(parsed, dict) else None
        drafts: list[ExtractedMistakeDraft] = []
        if isinstance(raw_list, list):
            for item in raw_list[:6]:
                if isinstance(item, dict):
                    norm = _normalize_draft(item, has_images=bool(image_visuals))
                    if norm is not None:
                        drafts.append(norm)
        if not drafts:
            drafts = [fallback_draft]
        return ExtractMistakesFromTurnResponse(
            drafts=drafts,
            source_attachments=att_metas,
            used_model=f"{res.provider_name} · {res.model}",
        )
    except Exception:
        return ExtractMistakesFromTurnResponse(
            drafts=[fallback_draft],
            source_attachments=att_metas,
            used_model="",
        )


def _chat_question_fingerprint(question_type: str, stem: str) -> str:
    norm = re.sub(r"\s+", " ", stem.strip().lower())
    return "chat:" + hashlib.sha256(f"{question_type}:{norm}".encode("utf-8")).hexdigest()


def _normalize_chat_identity_answer(answer: Any) -> Any:
    if isinstance(answer, list):
        return sorted(re.sub(r"\s+", " ", str(a).strip().lower()) for a in answer)
    if isinstance(answer, bool):
        return answer
    return re.sub(r"\s+", " ", str(answer if answer is not None else "").strip().lower())


def _normalize_chat_identity_options(options: list[str]) -> list[str]:
    return [re.sub(r"\s+", " ", str(o).strip().lower()) for o in (options or []) if str(o).strip()]


def _chat_question_fingerprint_v2(
    question_type: str,
    stem: str,
    options: list[str],
    answer: Any,
    image_hashes: list[str],
) -> str:
    norm_stem = re.sub(r"\s+", " ", stem.strip().lower())
    payload = [
        question_type,
        norm_stem,
        _normalize_chat_identity_options(options),
        _normalize_chat_identity_answer(answer),
        sorted(h for h in image_hashes if h),
    ]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return "chat:v2:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def save_extracted_chat_mistakes(
    store: WorkspaceStore,
    notebook_id: str,
    req: SaveChatMistakesRequest,
) -> SaveChatMistakesResponse:
    """Persist confirmed extracted questions into forge_mistakes with independent image copies."""
    now = utc_now()
    date_tag = datetime.now().strftime("%Y-%m-%d")
    citation_label = req.source_citation.strip() or f"对话拍题 · {date_tag}"
    as_good = req.save_as == "good"

    added = 0
    existing = 0
    saved_ids: list[str] = []

    with store.transaction(write=True) as conn:
        require_notebook(conn, notebook_id)
        folder_id: str | None = None
        if req.folder_id:
            f_row = conn.execute(
                "SELECT id FROM forge_folders WHERE id = ? AND notebook_id = ?",
                (req.folder_id, notebook_id),
            ).fetchone()
            if f_row is not None:
                folder_id = str(f_row["id"])

        # A text-only import may still carry stale IDs after the user unchecks the images.
        source_blobs: list[sqlite3.Row] = []
        # Legacy text-only requests omit keep_images (its historical default is True).
        keep_images = any(
            item.keep_images and (req.source_attachment_ids or "keep_images" in item.model_fields_set)
            for item in req.items
        )
        if keep_images and req.source_attachment_ids:
            placeholders = ",".join("?" for _ in req.source_attachment_ids)
            source_blobs = conn.execute(
                f"SELECT id, filename, mime, width, height, byte_size, sha256, content_blob "
                f"FROM chat_attachments WHERE notebook_id = ? AND kind = 'image' "
                f"AND id IN ({placeholders}) ORDER BY created_at ASC",
                (notebook_id, *req.source_attachment_ids),
            ).fetchall()
        if keep_images and (
            not source_blobs or len(source_blobs) != len(set(req.source_attachment_ids))
            or not all(image_blob_intact(row) for row in source_blobs)
        ):
            raise WorkspaceError(
                409, "mistake_image_missing",
                "原题配图缺失或损坏，本次未收录。请恢复配图，或取消勾选「附带原题配图」后重试。",
            )
        source_image_hashes = [
            hashlib.sha256(bytes(r["content_blob"] or b"")).hexdigest()
            for r in source_blobs
            if bytes(r["content_blob"] or b"")
        ]

        for item in req.items:
            item_img_hashes = source_image_hashes if item.keep_images else []
            legacy_fp = _chat_question_fingerprint(item.question_type, item.stem)
            v2_fp = _chat_question_fingerprint_v2(
                item.question_type,
                item.stem,
                item.options,
                item.answer,
                item_img_hashes,
            )
            clean_tags = [t.strip()[:24] for t in item.tags if t.strip()][:12]
            clean_reasons = (
                []
                if as_good
                else [r.strip() for r in item.reasons if r.strip()][:8]
            )
            found = conn.execute(
                "SELECT id, is_removed, saved_as_good FROM forge_mistakes "
                "WHERE notebook_id = ? AND question_fingerprint = ?",
                (notebook_id, v2_fp),
            ).fetchone()
            if found is None:
                legacy_row = conn.execute(
                    "SELECT id, is_removed, saved_as_good, options_json, answer_json FROM forge_mistakes "
                    "WHERE notebook_id = ? AND question_fingerprint = ?",
                    (notebook_id, legacy_fp),
                ).fetchone()
                if legacy_row is not None:
                    old_opts = _normalize_chat_identity_options(json.loads(legacy_row["options_json"] or "[]"))
                    old_ans = _normalize_chat_identity_answer(json.loads(legacy_row["answer_json"] or "null"))
                    old_imgs = sorted(
                        hashlib.sha256(bytes(ir["content_blob"] or b"")).hexdigest()
                        for ir in conn.execute(
                            "SELECT content_blob FROM forge_mistake_images WHERE notebook_id = ? AND mistake_id = ?",
                            (notebook_id, str(legacy_row["id"])),
                        ).fetchall()
                        if bytes(ir["content_blob"] or b"")
                    )
                    if (
                        old_opts == _normalize_chat_identity_options(item.options)
                        and old_ans == _normalize_chat_identity_answer(item.answer)
                        and old_imgs == sorted(item_img_hashes)
                    ):
                        found = legacy_row
            fp = v2_fp
            if found is not None:
                mid = str(found["id"])
                if found["is_removed"] or (as_good and not found["saved_as_good"]):
                    conn.execute(
                        "UPDATE forge_mistakes SET is_removed = 0, saved_as_good = MAX(saved_as_good, ?), "
                        "updated_at = ? WHERE id = ?",
                        (int(as_good), now, mid),
                    )
                existing += 1
                saved_ids.append(mid)
                continue

            mid = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO forge_mistakes (
                    id, notebook_id, source_session_id, question_fingerprint, question_type,
                    stem, options_json, answer_json, explanation, knowledge_point,
                    source_citation, difficulty, created_at, updated_at,
                    wrong_option_counts_json, user_note, tags_json, reasons_json,
                    saved_as_good, folder_id, hint, wrong_count_offset
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    notebook_id,
                    fp,
                    item.question_type,
                    item.stem.strip(),
                    json.dumps(item.options, ensure_ascii=False),
                    json.dumps(item.answer, ensure_ascii=False),
                    item.explanation.strip(),
                    item.knowledge_point.strip()[:40],
                    citation_label,
                    item.difficulty,
                    now,
                    now,
                    item.user_note.strip()[:2000],
                    json.dumps(clean_tags, ensure_ascii=False),
                    json.dumps(clean_reasons, ensure_ascii=False),
                    int(as_good),
                    folder_id,
                    item.hint.strip()[:200],
                    int(as_good),  # good questions start at real wrong_count = 0
                ),
            )
            if item.keep_images and source_blobs:
                for pos, blob_row in enumerate(source_blobs, start=1):
                    blob = bytes(blob_row["content_blob"])
                    conn.execute(
                        """
                        INSERT INTO forge_mistake_images (
                            id, notebook_id, mistake_id, position, filename, mime,
                            width, height, content_blob, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            notebook_id,
                            mid,
                            pos,
                            str(blob_row["filename"]),
                            str(blob_row["mime"]),
                            blob_row["width"],
                            blob_row["height"],
                            blob,
                            now,
                        ),
                    )
            added += 1
            saved_ids.append(mid)

        placeholders = ",".join("?" for _ in saved_ids)
        rows = conn.execute(
            f"SELECT * FROM forge_mistakes WHERE notebook_id = ? AND id IN ({placeholders})",
            (notebook_id, *saved_ids),
        ).fetchall()
        serialized = serialize_mistakes(conn, notebook_id, rows)

    return SaveChatMistakesResponse(added=added, existing=existing, items=serialized)


def list_mistake_images_map(
    conn: sqlite3.Connection,
    notebook_id: str,
    mistake_ids: list[str],
) -> dict[str, list[MistakeImageMeta]]:
    if not mistake_ids:
        return {}
    placeholders = ",".join("?" for _ in mistake_ids)
    try:
        rows = conn.execute(
            f"SELECT id, mistake_id, filename, mime, width, height "
            f"FROM forge_mistake_images "
            f"WHERE notebook_id = ? AND mistake_id IN ({placeholders}) "
            f"ORDER BY position ASC",
            (notebook_id, *mistake_ids),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    out: dict[str, list[MistakeImageMeta]] = {}
    for row in rows:
        mid = str(row["mistake_id"])
        img_id = str(row["id"])
        out.setdefault(mid, []).append(
            MistakeImageMeta(
                id=img_id,
                filename=str(row["filename"]),
                mime=str(row["mime"]),
                width=int(row["width"]) if row["width"] is not None else None,
                height=int(row["height"]) if row["height"] is not None else None,
                url=f"/api/v1/notebooks/{notebook_id}/forge/mistakes/{mid}/images/{img_id}",
            )
        )
    return out


def get_mistake_image_blob(
    store: WorkspaceStore,
    notebook_id: str,
    mistake_id: str,
    image_id: str,
) -> tuple[bytes, str]:
    with store.transaction(write=False) as conn:
        require_notebook(conn, notebook_id)
        row = conn.execute(
            "SELECT content_blob, mime FROM forge_mistake_images "
            "WHERE id = ? AND mistake_id = ? AND notebook_id = ?",
            (image_id, mistake_id, notebook_id),
        ).fetchone()
    if row is None or not row["content_blob"]:
        raise WorkspaceError(404, "not_found", "未找到错题配图。")
    return bytes(row["content_blob"]), str(row["mime"])
