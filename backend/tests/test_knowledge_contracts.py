from uuid import UUID

import pytest
from pydantic import ValidationError

from backend.workspace.knowledge.contracts import AnswerDraft, TextLocator, TurnInput


def test_turn_input_trims_question_and_parses_source_ids():
    source_id = "ec687770-c7a6-4e80-9149-9aa995363db2"
    value = TurnInput.model_validate(
        {
            "run_id": "7a222629-9914-46e5-83a1-468636ea8aa7",
            "question": "  How does the price change?  ",
            "mode": "sources_only",
            "selected_source_ids": [source_id],
        }
    )
    assert value.question == "How does the price change?"
    assert value.selected_source_ids == [UUID(source_id)]
    assert value.provider == "offline"
    assert "provider" not in value.model_fields_set

    explicit_live = TurnInput.model_validate(
        {
            "run_id": "7a222629-9914-46e5-83a1-468636ea8aa7",
            "question": "What is equilibrium?",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
        }
    )
    assert explicit_live.provider == "responses"
    assert "provider" in explicit_live.model_fields_set

    for bad_provider in (None, "openai", "sdk", 123):
        with pytest.raises(ValidationError):
            TurnInput.model_validate(
                {
                    "run_id": "7a222629-9914-46e5-83a1-468636ea8aa7",
                    "question": "Hi",
                    "mode": "free",
                    "selected_source_ids": [],
                    "provider": bad_provider,
                }
            )


def test_turn_input_rejects_duplicate_sources_and_invalid_question():
    source_id = "ec687770-c7a6-4e80-9149-9aa995363db2"
    payload = {
        "run_id": "7a222629-9914-46e5-83a1-468636ea8aa7",
        "question": "  ",
        "mode": "sources_only",
        "selected_source_ids": [source_id, source_id],
    }
    with pytest.raises(ValidationError) as error:
        TurnInput.model_validate(payload)
    assert {item["loc"] for item in error.value.errors()} == {
        ("question",),
        ("selected_source_ids",),
    }


def test_rejects_backwards_text_locator_and_unknown_provider_fields():
    with pytest.raises(ValidationError):
        TextLocator(kind="text", line_start=8, line_end=4)
    with pytest.raises(ValidationError):
        AnswerDraft.model_validate(
            {
                "parts": [{"origin": "course", "markdown": "Answer", "citation_ids": ["S1"]}],
                "filename": "untrusted.md",
            }
        )
