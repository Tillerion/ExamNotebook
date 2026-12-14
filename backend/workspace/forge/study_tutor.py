"""Build a course-scoped study attachment without exposing grading state."""

from contextlib import closing
import base64
import hashlib
import json

from PIL import Image, ImageChops
import pypdfium2 as pdfium

from ..common import WorkspaceError
from ..db import WorkspaceStore
from .models import StudyQuestionSelection
from .quiz_service import _row_to_session
from .typst_compiler import compile_exam_paper_pdf_with_meta


def prepare_study_bundle(store: WorkspaceStore, notebook_id: str, selection: StudyQuestionSelection) -> tuple[str, str]:
    with store.transaction(write=False) as conn:
        if selection.kind == "quiz":
            row = conn.execute(
                "SELECT * FROM forge_quiz_sessions WHERE notebook_id = ? AND id = ?",
                (notebook_id, selection.item_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError(404, "forge_question_missing", "未找到本课程的测验。")
            quiz = _row_to_session(row, include_secrets=True)
            question = next((q for q in quiz.questions if q.index == selection.question_index), None)
            if question is None:
                raise WorkspaceError(404, "forge_question_missing", "未找到对应试题。")
            if quiz.mode == "mock" and quiz.status != "completed":
                raise WorkspaceError(409, "forge_question_locked", "交卷后才能带题问 AI。")
            attempt = quiz.answers.get(str(question.index))
            if selection.include_answers and not (isinstance(attempt, dict) and isinstance(attempt.get("is_correct"), bool)):
                raise WorkspaceError(409, "forge_question_locked", "完成作答后才能附带参考答案与解析。")
            stem, options, kind = question.stem, question.options, question.type
            answer, explanation = question.answer, question.explanation
        else:
            row = conn.execute(
                "SELECT * FROM forge_mistakes WHERE notebook_id = ? AND id = ? AND is_removed = 0",
                (notebook_id, selection.item_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError(404, "forge_question_missing", "未找到本课程的收录题目。")
            stem, options, kind = row["stem"], json.loads(row["options_json"]), row["question_type"]
            exam_origin = json.loads(row["exam_origin_json"] or "{}") or {}
            answer = exam_origin.get("answer_markdown") or json.loads(row["answer_json"] or "null")
            explanation = row["explanation"]

    if kind == "true_false":
        options = ["正确", "错误"]
    original = "\n\n".join([stem, *options])
    parts = [original]
    if selection.include_answers:
        if isinstance(answer, bool):
            answer = "正确" if answer else "错误"
        elif isinstance(answer, list):
            answer = "、".join(str(value) for value in answer)
        if answer is not None and str(answer).strip():
            parts.append(f"**参考答案**\n\n{answer}")
        if explanation:
            parts.append(f"**解析**\n\n{explanation}")
    markdown = "\n\n".join(parts)
    if len(markdown) > 48_000:
        raise WorkspaceError(422, "forge_question_too_large", "题目内容过长。")
    return markdown, original


def render_study_question_images(original: str):
    from ..knowledge.contracts import MAX_EXAM_QUESTION_IMAGES, ProviderVisualAttachment
    from ..knowledge.parsers.image_parser import _encode_bounded_image_data_url

    pdf, fallback = compile_exam_paper_pdf_with_meta("题目", original, smart_whitespace="off")
    if fallback != "none":
        raise WorkspaceError(422, "forge_question_image_unavailable", "题目无法完整绘制，请取消截图后发送。")
    images = []
    with pdfium.PdfDocument(pdf) as document:
        if len(document) > MAX_EXAM_QUESTION_IMAGES:
            raise WorkspaceError(422, "forge_question_image_budget", "截图页数过多，请取消截图后发送。")
        for index in range(len(document)):
            with closing(document[index]) as page:
                bitmap = page.render(scale=2)
                try:
                    image = bitmap.to_pil().convert("RGB")
                    bounds = ImageChops.difference(image, Image.new("RGB", image.size, "white")).getbbox()
                    if not bounds:
                        continue
                    mime, url, size, width, height = _encode_bounded_image_data_url(image.crop(bounds))
                finally:
                    bitmap.close()
            images.append(ProviderVisualAttachment(
                citation_id="", asset_id=f"study-question-{index + 1}", mime=mime,
                data_url=url, byte_size=size, width=width, height=height,
                sha256=hashlib.sha256(base64.b64decode(url.split(",", 1)[1])).hexdigest(),
                label=f"原题截图 · 第 {index + 1} 页", purpose="exam_question",
            ))
    if not images:
        raise WorkspaceError(422, "forge_question_image_unavailable", "没有可用截图，请取消截图后发送。")
    return images
