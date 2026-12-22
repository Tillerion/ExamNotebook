import asyncio
import pytest

from backend.workspace.knowledge.answer import parse_answer_draft
from backend.workspace.knowledge.contracts import ProviderEvidence
from backend.workspace.knowledge.followup import (
    FOLLOWUP_INSTRUCTION,
    V4_FOLLOWUP_INSTRUCTION,
    normalize_followup,
)
from backend.workspace.knowledge.provider import build_responses_wire_schema, generate_answer
from backend.workspace.knowledge.rich_reply import parse_answer_draft_v3
from backend.workspace.preferences import EffectiveLearningProfile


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
    assert parse({**body, "suggested_followup": "  给我出一道\n同类型易错变式题 "}).suggested_followup == "给我出一道 同类型易错变式题"


def test_v2_can_request_a_nullable_followup():
    enabled = build_responses_wire_schema("free", [], include_followup_suggestion=True)
    assert "suggested_followup" in enabled["required"]
    disabled = build_responses_wire_schema("free", [], include_followup_suggestion=False)
    assert "suggested_followup" not in disabled["properties"]


def test_followup_instructions_forbid_polite_ai_questions_and_require_user_imperatives():
    for prompt in (FOLLOWUP_INSTRUCTION, V4_FOLLOWUP_INSTRUCTION):
        assert "45" in prompt
        for forbidden in ("要不要", "需不需要", "是否需要", "想不想", "请问是否"):
            assert forbidden in prompt
        assert "给我出一道同类型的易错变式题" in prompt


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("要不要我给你出一道同类型的易错变式题？", "给我出一道同类型的易错变式题"),
        ("需不需要整理成考前速记的 3 条核心结论？", "整理成考前速记的 3 条核心结论"),
        ("请问是否需要用生活里的例子再通俗讲一遍吗？", "用生活里的例子再通俗讲一遍"),
        ("想不想看一个对比表格？", "看一个对比表格"),
        ("需要我帮你拆解这道题的易错步骤吗？", "帮我拆解这道题的易错步骤"),
        ("给我出一道同类型的易错变式题", "给我出一道同类型的易错变式题"),
    ],
)
def test_normalize_followup_rewrites_polite_ai_offers_into_user_commands(raw: str, expected: str):
    assert normalize_followup(raw) == expected


def test_offline_followup_uses_user_perspective_imperatives():
    profile = EffectiveLearningProfile(followup_suggestion_enabled=True)
    free_draft = asyncio.run(
        generate_answer("什么是贝叶斯定理？", "free", [], provider="offline", learning_profile=profile)
    )
    assert free_draft.suggested_followup is not None
    assert len(free_draft.suggested_followup) <= 45
    for forbidden in ("要不要", "需不需要", "是否需要", "想不想", "吗？", "请问是否"):
        assert forbidden not in free_draft.suggested_followup

    course_draft = asyncio.run(
        generate_answer(
            "解释拉格朗日中值定理",
            "sources_only",
            [ProviderEvidence(citation_id="S1", text="拉格朗日中值定理描述函数在区间上的平均变化率。")],
            provider="offline",
            learning_profile=profile,
        )
    )
    assert course_draft.suggested_followup is not None
    assert len(course_draft.suggested_followup) <= 45
    assert "拉格朗日中值定理" in course_draft.suggested_followup
    for forbidden in ("要不要", "需不需要", "是否需要", "想不想", "吗？", "请问是否"):
        assert forbidden not in course_draft.suggested_followup

