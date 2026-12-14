"""Normalization and wire guidance shared by answer formats."""

FOLLOWUP_INSTRUCTION = (
    "Suggest one concise follow-up question grounded in the answer in 'suggested_followup'. "
    "Use the student's language and at most 45 characters. Use null if there is no useful next question."
)


def normalize_followup(value: object) -> str | None:
    if not isinstance(value, str) or "\x00" in value:
        return None
    return " ".join(value.split())[:140].rstrip() or None
