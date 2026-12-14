"""Batch C expression, policy, wire protocol and durable composer regressions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.workspace.common import WorkspaceError, register_workspace_errors
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge.expr_engine import (
    compute_trapezoid_area,
    evaluate_safe_expression,
    solve_curve_intersection,
)
from backend.workspace.knowledge.learning import LearningAidRequest
from backend.workspace.knowledge.rich_reply import (
    build_responses_v3_wire_schema,
    parse_answer_draft_v3,
    validate_blocks_v3_invariants,
)
from backend.workspace.knowledge.scheduler import schedule_rich_components
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.preferences import EffectiveLearningProfile, router as preferences_router

FIXTURES = Path(__file__).parent / "fixtures"
WRITE = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}
NEW_KINDS = {"interactive_lab", "data_table", "glossary", "flashcards", "quiz_set"}


@pytest.mark.parametrize(
    ("expr", "values", "expected"),
    json.loads((FIXTURES / "batch_c_expressions.json").read_text(encoding="utf-8")),
)
def test_shared_expression_cases(expr, values, expected):
    assert evaluate_safe_expression(expr, values) == expected


def test_intersection_and_area_at_both_tax_amounts():
    for tax, quantity, buyer_price, lost_area in [(0, 40, 30, 0), (10, 30, 35, 50)]:
        assert solve_curve_intersection("50-x/2", "10+x/2+t", 0, 60, {"t": tax}) == pytest.approx(
            (quantity, buyer_price)
        )
        assert compute_trapezoid_area("50-x/2", "10+x/2", quantity, 40, {}) == pytest.approx(lost_area)
    assert solve_curve_intersection("1/x", "0", -1, 1, {}) is None
    assert solve_curve_intersection("1 if x < .01 else -1", "0", -1, 1, {}) is None
    assert compute_trapezoid_area("x", "0", 3, 0, {}) == pytest.approx(-4.5)
    assert compute_trapezoid_area("1/x", "0", 0, 2, {}) is None


def test_schedule_intent_and_simple_lookup():
    plan = schedule_rich_components(
        question="比较税额从量税变动时的均衡，并给我闪卡和小测",
        learning_profile=None, learning_aids=None, has_image_citations=False,
    )
    assert {"interactive_lab", "data_table", "flashcards", "quiz_set"} <= set(plan.prioritized_kinds)
    simple = schedule_rich_components(
        question="供给是什么？", has_image_citations=False, learning_aids=None,
        learning_profile=EffectiveLearningProfile(visual_preference="proactive", quiz_preference="proactive"),
    )
    assert not simple.prioritized_kinds


@pytest.mark.parametrize("mode", ["auto", "proactive", "manual", "off"])
def test_scheduling_modes_and_explicit_override(mode):
    profile = EffectiveLearningProfile(
        visual_preference="text_first", interactive_preference=mode,
        flashcards_preference=mode, quiz_preference=mode,
    )
    plan = schedule_rich_components(
        question="请解释这段较长的章节内容", learning_profile=profile,
        learning_aids=None, has_image_citations=False,
    )
    kinds = {"interactive_lab", "flashcards", "quiz_set"}
    assert (kinds <= plan.allowed_block_kinds) == (mode in ("auto", "proactive"))
    assert ("quiz_set" in plan.prioritized_kinds) == (mode == "proactive")
    assert "diagram" not in plan.allowed_block_kinds
    explicit = schedule_rich_components(
        question="请讲解", learning_profile=profile, has_image_citations=False,
        learning_aids=LearningAidRequest(requested=["chart", "interactive", "flashcards", "quiz"]),
    )
    assert set(explicit.required_kinds) == kinds | {"diagram"}


@pytest.fixture
def reply():
    return json.loads((FIXTURES / "batch_c_reply.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("mode", ["sources_only", "mixed", "free"])
def test_strict_wire_schema_for_all_nested_objects(mode):
    plan = schedule_rich_components(
        mode=mode, question="请讲解", learning_profile=None, has_image_citations=True,
        learning_aids=LearningAidRequest(requested=["chart", "interactive", "flashcards", "quiz", "supply_demand"]),
    )
    schema = build_responses_v3_wire_schema(mode, ["S1"], scheduled_plan=plan, image_citation_ids=["S1"])
    variants = schema["properties"]["blocks"]["items"]["anyOf"]
    by_kind = {item["properties"]["kind"]["enum"][0]: item["properties"] for item in variants}
    assert NEW_KINDS <= by_kind.keys()
    for kind in NEW_KINDS:
        assert ("example" in by_kind[kind]["data_origin"]["enum"]) == (mode != "sources_only")
    assert ("source_image" in by_kind) == (mode != "free")
    bases = by_kind["markdown"]["basis"]["anyOf"][1]["enum"]
    assert ("teaching_example" in bases) == (mode != "sources_only")

    def assert_strict(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for child in node.values():
                assert_strict(child)
        elif isinstance(node, list):
            for child in node:
                assert_strict(child)

    assert_strict(schema)


@pytest.mark.parametrize(
    ("kind", "field"),
    [
        ("interactive_lab", "controls"), ("data_table", "rows"),
        ("glossary", "terms"), ("flashcards", "cards"), ("quiz_set", "questions"),
    ],
)
def test_new_blocks_validate_shape_and_source_mode(reply, kind, field):
    blocks = parse_answer_draft_v3(reply).blocks
    assert NEW_KINDS <= {block.kind for block in blocks}
    validate = dict(mode="sources_only", provider="responses", citations_by_id={"S1": {}})
    assert validate_blocks_v3_invariants(blocks, **validate) == {"S1"}
    raw = next(block for block in reply["blocks"] if block["kind"] == kind)
    example = {**raw, "data_origin": "example"}
    uncertified = {**raw, "citation_ids": []}
    if kind in {"glossary", "flashcards", "quiz_set"}:
        uncertified[field] = [{**item, "citation_ids": []} for item in raw[field]]
    for invalid in (example, uncertified, {**raw, "citation_ids": ["S2"]}):
        parsed = parse_answer_draft_v3({"blocks": [reply["blocks"][0], invalid]})
        with pytest.raises(WorkspaceError):
            validate_blocks_v3_invariants(parsed.blocks, **validate)
    with pytest.raises(WorkspaceError):
        parse_answer_draft_v3({"blocks": [{**raw, field: []}]})


def test_composer_defaults_survive_reopen_and_isolate_courses(tmp_path):
    def open_client():
        app = FastAPI()
        app.state.workspace = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        register_workspace_errors(app)
        for router in (notebooks_router, preferences_router):
            app.include_router(router, prefix="/api/v1")
        return TestClient(app, base_url="http://127.0.0.1")

    with open_client() as client:
        notebook, other = [
            client.post("/api/v1/notebooks", json={"title": title}, headers=WRITE).json()["id"]
            for title in ("Economics", "Physics")
        ]
        settings_url = "/api/v1/settings/learning"
        defaults = {
            "default_provider": "responses", "default_model": "sample-model",
            "default_reasoning_effort": "high", "new_conversation_source_policy": "last_selected",
        }
        settings = client.get(settings_url).json()
        assert client.put(settings_url, json={**settings, **defaults}, headers=WRITE).status_code == 200
        url = f"/api/v1/notebooks/{notebook}/composer-defaults"
        composer = {
            "source_ids": ["source-1"], "select_all_ready": False, "mode": "mixed",
            "provider": "responses", "model": "sample-model", "reasoning_effort": "high",
        }
        assert client.put(url, json=composer, headers=WRITE).json() == composer
    with open_client() as client:
        assert client.get(url).json() == composer
        assert client.get(f"/api/v1/notebooks/{other}/composer-defaults").json()["source_ids"] == []
        restored = client.get(settings_url).json()
        assert {key: restored[key] for key in defaults} == defaults
        assert client.put(url, json={**composer, "source_ids": []}, headers=WRITE).status_code == 200
        assert client.get(url).json()["source_ids"] == []


def test_sources_only_rejects_example_markdown_basis(reply):
    raw = {**reply["blocks"][0], "basis": "teaching_example"}
    draft = parse_answer_draft_v3({"blocks": [raw]})
    with pytest.raises(WorkspaceError):
        validate_blocks_v3_invariants(
            draft.blocks, mode="sources_only", provider="responses", citations_by_id={"S1": {}},
        )


def test_forge_difficulty_and_flashcard_limit_persistence(tmp_path):
    app = FastAPI()
    app.state.workspace = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(preferences_router, prefix="/api/v1")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        nb = client.post("/api/v1/notebooks", json={"title": "微积分"}, headers=WRITE).json()["id"]
        g = client.get("/api/v1/settings/learning").json()
        assert g["forge_default_difficulty"] == "default"
        assert g["flashcard_daily_new_limit"] == 20

        updated = client.put(
            "/api/v1/settings/learning",
            json={**g, "forge_default_difficulty": "L3", "flashcard_daily_new_limit": 30},
            headers=WRITE,
        )
        assert updated.status_code == 200
        assert updated.json()["forge_default_difficulty"] == "L3"
        assert updated.json()["flashcard_daily_new_limit"] == 30

        # Invalid difficulty rejected
        bad = client.put(
            "/api/v1/settings/learning",
            json={**g, "forge_default_difficulty": "L9"},
            headers=WRITE,
        )
        assert bad.status_code == 422

        # Course override inherits global unless enabled and explicitly set
        nb_cfg = client.get(f"/api/v1/notebooks/{nb}/learning-settings").json()
        assert nb_cfg["effective"]["forge_default_difficulty"] == "L3"
        ov = {**nb_cfg["override"], "enabled": True, "forge_default_difficulty": "L5"}
        saved_ov = client.put(
            f"/api/v1/notebooks/{nb}/learning-settings",
            json=ov,
            headers=WRITE,
        ).json()
        assert saved_ov["effective"]["forge_default_difficulty"] == "L5"
