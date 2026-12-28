"""Locate numbered Markdown exam questions without treating subquestions as main questions."""

from __future__ import annotations

from dataclasses import dataclass
import re

# Splitting the paper and decoding a stored choice must recognize the same labels.
# Never consume a newline here: it may start a second (possibly duplicate) option.
_OPTION = re.compile(
    r"^[^\S\r\n]*(?:[-*+•][^\S\r\n]+)?"
    r"(?P<outer>\*{1,2}|_{1,2})?(?:(?P<paren>[（(])[^\S\r\n]*(?P<inner>\*{1,2}|_{1,2})?)?"
    r"(?P<label>[A-FＡ-Ｆ])(?P<close>\*{1,2}|_{1,2})?[^\S\r\n]*[.．、:：）)]",
    re.M | re.I,
)
_LABEL_WIDTH = str.maketrans("ＡＢＣＤＥＦａｂｃｄｅｆ", "ABCDEFabcdef")


def choice_key(value: str) -> str:
    return value.translate(_LABEL_WIDTH).upper()


_HEADING = re.compile(r"^#{1,4}\s+(.+)$")
_QUESTION = re.compile(r"^(?:\*\*)?(?:第\s*(\d+)\s*题|([0-9]+)[.．、](?=$|\s|\*\*|[（(【\u4e00-\u9fff]))\s*(?:\*\*)?\s*(.*)$")
_KEY_HEADING = re.compile(r"^(?:【|\*\*)*(?:参考答案|标准答案|参考解答|答案与解析|答案及解析|试题解析|评分标准)")
_NOTICE_TITLE = re.compile(r"^(?:\*\*)?(?:注意事项|考试须知|作答须知)[：:]?(?:\*\*)?$")


def _labeled_line(label: str) -> re.Pattern[str]:
    return re.compile(rf"(?m)^[ \t>]*(?:(?:\*\*)?(?:{label})(?:\*\*)?[ \t]*[：:](?:\*\*)?|[【\[](?:{label})[】\]])[ \t]*")


_ANSWER = _labeled_line("参考答案|标准答案|答案")
_EXPLANATION = _labeled_line("教师解析|解析(?:与得分点)?|评分标准|评分细则")


def split_exam_answer(raw: str) -> tuple[str, str]:
    raw = raw.strip()
    answer = _ANSWER.match(raw)
    if answer:
        raw = raw[answer.end():].strip()
    explanation = _EXPLANATION.search(raw)
    if explanation:
        return raw[:explanation.start()].strip(), raw[explanation.end():].strip()
    return raw, ""


@dataclass(frozen=True)
class ExamBlock:
    number: int
    section: str
    section_index: int
    is_key: bool
    start: int
    end: int


def numbered_exam_blocks(markdown: str) -> list[ExamBlock]:
    blocks: list[ExamBlock] = []
    pending: tuple[int, str, int, bool, int] | None = None
    section = ""
    section_index = 0
    in_key = False
    in_notice = False
    fence: str | None = None
    offset = 0
    for raw in markdown.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        start = offset
        offset += len(raw)
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            delimiter = marker[1]
            if fence is None:
                fence = delimiter
            elif delimiter.startswith(fence):
                fence = None
            continue
        if fence is not None:
            continue
        heading = _HEADING.match(line)
        match = _QUESTION.match(line)
        divider = re.fullmatch(r"\s*(?:-{3,}|\*{3,}|_{3,})\s*", line)
        if _NOTICE_TITLE.fullmatch(line.strip()):
            in_notice = True
            continue
        if not (heading or match or divider):
            continue
        if pending is not None:
            blocks.append(ExamBlock(*pending, start))
            pending = None
        if heading:
            section = heading[1].strip()
            section_index += 1
            in_key = in_key or bool(_KEY_HEADING.match(section))
            in_notice = bool(_NOTICE_TITLE.fullmatch(section))
        elif match and (section_index > 0 or match[1]):
            if in_notice and not re.search(r"[（(]\s*\d+(?:\.\d+)?\s*分\s*[）)]|_{3,}", line):
                continue
            in_notice = False
            pending = (int(match[1] or match[2]), section, section_index, in_key, start)
    if pending is not None:
        blocks.append(ExamBlock(*pending, offset))
    return blocks
