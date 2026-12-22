"""Normalization and wire guidance shared by answer formats."""

from __future__ import annotations

import re

FOLLOWUP_INSTRUCTION = (
    "Suggest one concise next-step action command in 'suggested_followup', written strictly "
    "from the USER's perspective instructing the AI what to do next (imperative/direct request, "
    "in the student's language, at most 45 characters; e.g. '给我出一道同类型的易错变式题', "
    "'用生活里的例子再通俗讲一遍', '整理成考前速记的 3 条核心结论'). "
    "NEVER phrase it as a polite AI offer or rhetorical question to the user "
    "(forbidden: '要不要', '需不需要', '是否需要', '想不想', '需要我…吗', '请问是否', '要我帮你…吗'). "
    "Use null if there is no useful next step."
)

V4_FOLLOWUP_INSTRUCTION = (
    "OPTIONAL FOLLOW-UP LINE: If helpful, end the very last line with "
    "`[推荐追问] <1句不超过45字、站在用户向AI发指令视角的简短行动指令>` "
    "(e.g. `给我出一道同类型的易错变式题`, `用生活里的例子再通俗讲一遍`, `整理成考前速记的 3 条核心结论`). "
    "NEVER write polite AI questions like `要不要`/`需不需要`/`是否需要`/`想不想`/`需要我…吗`/`请问是否`."
)

_POLITE_AI_OFFER_PREFIX_RE = re.compile(
    r"^(?:"
    r"请问(?:您|你)?\s*(?:是否(?:需要|想要|要)|要不要|需不需要|想不想|需要我|要我)"
    r"|(?:您|你)?\s*(?:要不要|需不需要|是否需要|是否想要|想不想|需要我|要我|要不我)"
    r")(?:\s*(?:让我|我|再))?\s*"
)
_POLITE_TRAILING_Q_RE = re.compile(r"(?:吗|呢|好吗|可以吗|行吗)\s*[？?]*$|[？?]+$")


def _rewrite_ai_offer_pronouns(text: str) -> str:
    """Convert AI-to-user second-person offer pronouns to user-to-AI first-person request pronouns."""
    out = text
    for src, dst in (
        ("帮您", "帮我"),
        ("帮你", "帮我"),
        ("为您", "为我"),
        ("为你", "为我"),
        ("给您", "给我"),
        ("给你", "给我"),
        ("带您", "带我"),
        ("带你", "带我"),
    ):
        out = out.replace(src, dst)
    return out


def normalize_followup(value: object) -> str | None:
    if not isinstance(value, str) or "\x00" in value:
        return None
    cleaned = " ".join(value.split())[:140].rstrip()
    if not cleaned:
        return None

    stripped = _POLITE_AI_OFFER_PREFIX_RE.sub("", cleaned, count=1).strip()
    if stripped != cleaned:
        stripped = _rewrite_ai_offer_pronouns(stripped)
        stripped = _POLITE_TRAILING_Q_RE.sub("", stripped).strip()
        cleaned = stripped

    if not cleaned:
        return None
    return cleaned[:140].rstrip() or None

