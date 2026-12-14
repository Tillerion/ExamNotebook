"""Validation and shared generation guidance for optional study hints."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

STUDY_HINT_INSTRUCTION = (
    "hint 填写一条不超过 100 字的简短思考提示，只指出先检查的条件、比较角度或解题起点。"
    "不要透露正确选项字母或复述正确选项、判断结论、挖空词、最后数值或完整推导。"
    "无法给出有用且不泄露答案的线索时，hint 填空字符串。"
)

_DIRECT_ANSWER = re.compile(
    r"(?:正确答案|参考答案|标准答案|答案为|答案是|应该选|应选|选项[：:]?\s*[A-H]\b|"
    r"结论[是为：:]|本题[为是](?:对|错|正确|错误)|\b(?:answer|choose)\s*[:：]?\s*[A-H]\b)",
    re.IGNORECASE,
)
_CLOZE = re.compile(r"\{\{c\d+::((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})+)\}\}")


def _normalized(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def clean_study_hint(value: object, answer_terms: Iterable[str] = ()) -> str:
    if not isinstance(value, str):
        return ""
    hint = " ".join(value.split()).strip()
    if not hint or len(hint) > 100 or _DIRECT_ANSWER.search(hint) or _CLOZE.search(hint):
        return ""
    normalized = _normalized(hint)
    for answer in answer_terms:
        term = _normalized(answer)
        if not term:
            continue
        if (len(term) > 1 and term in normalized) or term == normalized:
            return ""
        if len(term) == 1 and (term.isdigit() or term.isascii()):
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", hint, re.I):
                return ""
    return hint


def has_cloze_answer(front: str) -> bool:
    return any(match.group(1).split("::", 1)[0].strip() for match in _CLOZE.finditer(front))


def clean_flashcard_hint(value: object, front: str, back: str) -> str:
    blanks = (match.group(1).split("::", 1)[0] for match in _CLOZE.finditer(front))
    first_back_sentence = re.split(r"[。！？；\n]", back, maxsplit=1)[0].strip()
    return clean_study_hint(value, (*blanks, first_back_sentence))
