"""Select questions from a revision of a Forge exam and preserve its original markup."""

from __future__ import annotations

import base64
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import re
from functools import lru_cache
from typing import Any
from uuid import uuid4

import pypdfium2 as pdfium
from PIL import Image, ImageChops
import typst

from ..common import WorkspaceError, utc_now
from ..db import WorkspaceStore
from .exam_blocks import _ANSWER, _EXPLANATION, _OPTION, _QUESTION, choice_key, numbered_exam_blocks, split_exam_answer
from .exam_service import compile_exam_paper_asset_pdf, get_exam_paper_asset
from .models import ExamQuestionSelection, ExamSmartWhitespace, ForgeAssetResponse
from .quiz_service import _normalize_bool, canonical_retry_answer
from .typst_compiler import _strip_math_delimiters_plain, build_exam_typst_source, exam_student_markdown

_MARK_QUERY = '''
#context [#metadata(query(<exam-q-mark>).map(it => {
  let pos = it.location().position()
  (id: it.value.id, edge: it.value.edge, page: pos.page, y: pos.y.pt())
})) <exam-selection-positions>]
'''
_MAX_SELECTION_CHARS = 48_000


@dataclass(frozen=True)
class ExamQuestion:
    id: str
    number: int
    section: str
    stem: str
    options: tuple[str, ...]
    answer: str
    explanation: str
    kind: str
    grade_answer: Any

    @property
    def retryable(self) -> bool:
        return self.kind != "review_only"

    def markdown(self, include_answers: bool) -> str:
        parts = [f"### 第 {self.number} 题", self.stem]
        if self.options:
            parts.append("\n".join(self.options))
        if include_answers:
            if self.answer:
                parts.append(f"**参考答案**\n\n{self.answer}")
            if self.explanation:
                parts.append(f"**解析**\n\n{self.explanation}")
        return "\n\n".join(parts)


def _grade(section: str, stem: str, letters: list[str], answer: str) -> tuple[str, Any]:
    if letters and len(set(letters)) == len(letters):
        answer = choice_key(answer)
        if re.fullmatch(r"[A-F](?:[、,， /\t]*[A-F])*[。.]?", answer):
            picked = re.findall(r"[A-F]", answer)
            if len(set(picked)) == len(picked) and all(letter in letters for letter in picked):
                if len(picked) >= 2 or re.search(r"多[项选]|不定项", section):
                    return "multiple_choice", picked
                return "single_choice", picked[0]
    elif "判断" in section and (value := _normalize_bool(answer.strip("。！!."))) is not None:
        return "true_false", value
    elif "填空" in section and 0 < len(answer) <= 160 and "\n" not in answer:
        blanks = re.findall(r"[_＿]{2,}|[（(]\s+[)）]", stem)
        if len(blanks) <= 1 and not re.search(r"[;；]|(?:^|\s)[（(][12][)）]", answer):
            return "fill_blank", answer
    return "review_only", None


def extract_exam_questions(markdown: str) -> list[ExamQuestion]:
    blocks = numbered_exam_blocks(markdown)
    keyed = defaultdict(list)
    occurrences: Counter[int] = Counter()
    counts = Counter(block.number for block in blocks if not block.is_key)
    for block in blocks:
        if block.is_key:
            raw = markdown[block.start:block.end].strip()
            match = _QUESTION.match(raw.splitlines()[0])
            if match:
                keyed[block.number].append(match[3] + raw[match.end():])
    questions = []
    for block in blocks:
        if block.is_key:
            continue
        raw = markdown[block.start:block.end].strip()
        match = _QUESTION.match(raw.splitlines()[0])
        assert match is not None
        question = (match[3] + raw[match.end():]).strip()
        inline = _ANSWER.search(question) or _EXPLANATION.search(question)
        key = keyed[block.number]
        answer, explanation = split_exam_answer(question[inline.start():] if inline else key[0] if len(key) == 1 and counts[block.number] == 1 else "")
        if inline:
            question = question[:inline.start()].strip()
        option_marks = list(_OPTION.finditer(question))
        # Options are parsed only in a choice section; other lettered content stays in the stem.
        if option_marks and re.search(r"选择|单选|多选|不定项", block.section):
            options = tuple(question[item.start():option_marks[i + 1].start() if i + 1 < len(option_marks) else len(question)].strip()
                            for i, item in enumerate(option_marks))
            letters = [choice_key(item["label"]) for item in option_marks]
            question = question[:option_marks[0].start()].strip()
        else:
            options = ()
            letters = []
        occurrences[block.number] += 1
        kind, expected = _grade(block.section, question, letters, answer)
        if letters and canonical_retry_answer(kind, list(options), expected) is None:
            kind, expected = "review_only", None
        questions.append(ExamQuestion(f"q{block.number}-{occurrences[block.number]}", block.number, block.section,
                                      question, options, answer, explanation, kind, expected))
    return questions


def require_exam_revision(store: WorkspaceStore, notebook_id: str, asset_id: str, revision: int) -> ForgeAssetResponse:
    with store.transaction(write=False) as conn:
        asset = get_exam_paper_asset(conn, notebook_id, asset_id)
    if asset.revision != revision:
        raise WorkspaceError(409, "forge_revision_conflict", "试卷已有新版，请刷新后重新勾选题目。")
    return asset


def selected_questions(asset: ForgeAssetResponse, ids: list[str]) -> list[ExamQuestion]:
    selected = [q for q in extract_exam_questions(asset.content_markdown) if q.id in ids]
    if len(selected) != len(ids):
        raise WorkspaceError(422, "forge_exam_selection_invalid", "有选题重复或已不存在，请重新勾选。")
    return selected


@lru_cache(maxsize=10)
def _query_positions(source: str) -> dict[str, dict[str, dict[str, float]]]:
    raw = typst.query((source + _MARK_QUERY).encode("utf-8"), "<exam-selection-positions>", field="value", one=True)
    positions = defaultdict(dict)
    for mark in json.loads(raw):
        positions[mark["id"]][mark["edge"]] = {"page": mark["page"], "y": mark["y"]}
    return dict(positions)


def exam_pdf_selection_layout(asset: ForgeAssetResponse, mode: str, whitespace: ExamSmartWhitespace | None):
    data, _, stage = compile_exam_paper_asset_pdf(asset, mode=mode, smart_whitespace=whitespace)
    markdown = asset.content_markdown if stage != "plain-math" else _strip_math_delimiters_plain(asset.content_markdown)
    saved_whitespace = asset.config.get("smart_whitespace")
    level = whitespace or (saved_whitespace if saved_whitespace in ("off", "standard", "roomy") else "standard")
    source = build_exam_typst_source(
        asset.title, markdown, exam_style=asset.config.get("exam_style") or "training",
        answer_mode=asset.config.get("answer_mode") or "blank_plus_key", mode=mode,
        smart_whitespace=level,
        include_svgs=stage == "none", question_marks=True,
    )
    positions = _query_positions(source)
    parsed_ids = Counter(q.number for q in extract_exam_questions(asset.content_markdown))
    rendered_ids = Counter(int(item.split("-", 1)[0][1:]) for item in positions)
    # Old layouts can fail to parse a section. Suppress ambiguous duplicate numbering.
    positions = {key: value for key, value in positions.items()
                 if (number := int(key.split("-", 1)[0][1:])) in parsed_ids and parsed_ids[number] == rendered_ids[number]}
    return data, positions


def list_exam_pdf_questions(
    asset: ForgeAssetResponse, mode: str, whitespace: ExamSmartWhitespace | None, *, sheet: bool = False,
):
    questions = extract_exam_questions(asset.content_markdown)
    positions = {}
    spans = {}
    if sheet:
        text = asset.content_markdown
        if mode == "student":
            text = exam_student_markdown(text, answer_mode=asset.config.get("answer_mode") or "blank_plus_key")
        blocks = [block for block in numbered_exam_blocks(text) if not block.is_key]
        counts = Counter(block.number for block in blocks)
        expected = Counter(q.number for q in questions)
        occurrences: Counter[int] = Counter()
        offset = cursor = 0
        for block in blocks:
            occurrences[block.number] += 1
            offset += len(text[cursor:block.start].encode("utf-16-le")) // 2
            cursor = block.start
            if counts[block.number] == expected[block.number]:
                end = offset + len(text[block.start:block.end].encode("utf-16-le")) // 2
                spans[f"q{block.number}-{occurrences[block.number]}"] = dict(start=offset, end=end)
    else:
        _, positions = exam_pdf_selection_layout(asset, mode, whitespace)
    return [
        dict(id=q.id, number=q.number, section=q.section, preview=q.stem[:110], retryable=q.retryable,
             has_answer=bool(q.answer or q.explanation), start=positions.get(q.id, {}).get("start"),
             sheet_span=spans.get(q.id))
        for q in questions
    ]


def import_exam_mistakes(store: WorkspaceStore, notebook_id: str, selection: ExamQuestionSelection) -> dict:
    asset = require_exam_revision(store, notebook_id, selection.asset_id, selection.revision)
    questions = selected_questions(asset, selection.question_ids)
    added = 0
    with store.transaction(write=True) as conn:
        if get_exam_paper_asset(conn, notebook_id, asset.id).revision != asset.revision:
            raise WorkspaceError(409, "forge_revision_conflict", "试卷已有新版，请刷新后重新勾选题目。")
        now = utc_now()
        for q in questions:
            origin = {"asset_id": asset.id, "revision": asset.revision, "question_id": q.id, "number": q.number, "title": asset.title}
            fingerprint = "exam:" + hashlib.sha256(f"{asset.id}:{asset.revision}:{q.id}".encode()).hexdigest()
            saved = conn.execute(
                """INSERT INTO forge_mistakes
                   (id, notebook_id, question_fingerprint, question_type, stem, options_json, answer_json,
                    explanation, source_citation, difficulty, created_at, updated_at, wrong_option_counts_json, exam_origin_json, wrong_count_offset)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, 1)
                   ON CONFLICT(notebook_id, question_fingerprint) DO UPDATE SET is_removed = 0, updated_at = excluded.updated_at
                   WHERE forge_mistakes.is_removed = 1""",
                (str(uuid4()), notebook_id, fingerprint, q.kind, q.stem, json.dumps(q.options, ensure_ascii=False),
                 json.dumps(q.grade_answer if q.retryable else q.answer, ensure_ascii=False), q.explanation,
                 f"{asset.title} · 第 {q.number} 题（第 {asset.revision} 版）", asset.difficulty, now, now,
                 json.dumps({**origin, "answer_markdown": q.answer}, ensure_ascii=False)),
            )
            added += saved.rowcount
    return {"added": added, "existing": len(questions) - added, "retryable": sum(q.retryable for q in questions)}


def prepare_exam_bundle(store: WorkspaceStore, notebook_id: str, selection: ExamQuestionSelection):
    asset = require_exam_revision(store, notebook_id, selection.asset_id, selection.revision)
    questions = selected_questions(asset, selection.question_ids)
    markdown = f"试卷《{asset.title}》第 {asset.revision} 版\n\n" + "\n\n".join(
        q.markdown(selection.include_answers) for q in questions
    )
    if len(markdown) > _MAX_SELECTION_CHARS:
        raise WorkspaceError(422, "forge_exam_bundle_too_large", "这批题目内容过长，请减少题数后再发送。")
    return asset, questions, markdown


def render_exam_question_images(asset: ForgeAssetResponse, questions: list[ExamQuestion], selection: ExamQuestionSelection):
    from ..knowledge.contracts import MAX_EXAM_QUESTION_IMAGES, ProviderVisualAttachment
    from ..knowledge.parsers.image_parser import _encode_bounded_image_data_url

    # Always crop the student version to exclude inline and trailing answers.
    data, positions = exam_pdf_selection_layout(asset, "student", selection.smart_whitespace)
    margin = 24 if asset.config.get("exam_style") == "standard" else 23
    top_margin = margin * 72 / 25.4
    bottom_margin = (margin - 2) * 72 / 25.4
    result = []
    with pdfium.PdfDocument(data) as document:
        for q in questions:
            bounds = positions.get(q.id, {})
            start, end = bounds.get("start"), bounds.get("end")
            if not start or not end or end["page"] < start["page"]:
                raise WorkspaceError(422, "forge_exam_crop_unavailable", f"第 {q.number} 题无法定位截图，请选择原题文本。")
            for page_number in range(start["page"], end["page"] + 1):
                with closing(document[page_number - 1]) as page:
                    width, height = page.get_size()
                    top = max(0, start["y"] - 5) if page_number == start["page"] else top_margin
                    bottom = min(height, end["y"] - 2) if page_number == end["page"] else height - bottom_margin
                    if bottom - top < 12:
                        continue
                    if len(result) >= MAX_EXAM_QUESTION_IMAGES:
                        raise WorkspaceError(422, "forge_exam_crop_budget", "截图页数过多，请减少勾选题目或仅发送原题文本。")
                    bitmap = page.render(scale=2, crop=(24, height - bottom, 24, top))
                    try:
                        image = bitmap.to_pil().convert("RGB")
                        ink = ImageChops.difference(image, Image.new("RGB", image.size, "white")).getbbox()
                        if ink is None:
                            continue
                        image = image.crop((0, max(0, ink[1] - 8), image.width, min(image.height, ink[3] + 8)))
                        mime, url, size, w, h = _encode_bounded_image_data_url(image)
                    finally:
                        bitmap.close()
                    label = f"第 {q.number} 题 · 学生卷第 {page_number} 页"
                    result.append(ProviderVisualAttachment(
                        citation_id="", asset_id=f"exam-{q.id}-{page_number}", mime=mime, data_url=url,
                        byte_size=size, width=w, height=h, sha256=hashlib.sha256(base64.b64decode(url.split(",", 1)[1])).hexdigest(),
                        label=label, purpose="exam_question",
                    ))
    if not result:
        raise WorkspaceError(422, "forge_exam_crop_unavailable", "当前题目没有可用截图，请选择原题文本。")
    return result
