import pytest

from backend.workspace.knowledge.answer import parse_answer_draft
from backend.workspace.knowledge.provider import build_responses_wire_schema
from backend.workspace.knowledge.rich_reply import parse_answer_draft_v3


@pytest.mark.parametrize(
    ("parse", "body"),
    [
        (parse_answer_draft, {"parts": [{"origin": "general", "markdown": "answer", "citation_ids": []}]}),
        (parse_answer_draft_v3, {"blocks": [{"kind": "markdown", "origin": "general", "markdown": "answer", "citation_ids": []}]}),
    ],
)
def test_bad_followup_cannot_destroy_a_valid_answer(parse, body):
    assert parse({**body, "suggested_followup": 42}).suggested_followup is None
    assert len(parse({**body, "suggested_followup": "问" * 141}).suggested_followup) == 140
    assert parse({**body, "suggested_followup": "  再举例\n可以吗？ "}).suggested_followup == "再举例 可以吗？"


def test_v2_can_request_a_nullable_followup():
    enabled = build_responses_wire_schema("free", [], include_followup_suggestion=True)
    assert "suggested_followup" in enabled["required"]
    disabled = build_responses_wire_schema("free", [], include_followup_suggestion=False)
    assert "suggested_followup" not in disabled["properties"]
