"""Tests for Batch B: model catalog/reasoning selection, context usage + /compact, and ordered rich reply v3."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import subscription
from backend.workspace.common import register_workspace_errors, utc_now
from backend.workspace.conversations import append_message
from backend.workspace.conversations import router as conversations_router
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge.answer import validate_answer
from backend.workspace.knowledge.contracts import (
    AnswerContentV3,
    CitationSnapshot,
    SlideLocator,
    TextLocator,
)
from backend.workspace.knowledge.index_routes import router as index_router
from backend.workspace.knowledge.index_store import load_current_chunks
from backend.workspace.knowledge.retrieval import DEFAULT_MIN_SCORE, retrieve
from backend.workspace.knowledge.turn_routes import router as turn_router
from backend.workspace.knowledge.turns import TurnService
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.sources import router as sources_router

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _sse_completed(model: str, payload: dict[str, Any], in_tok: int = 120, out_tok: int = 85) -> bytes:
    event = {
        "type": "response.completed",
        "response": {
            "status": "completed",
            "model": model,
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(payload, ensure_ascii=False),
                        }
                    ],
                }
            ],
            "usage": {"input_tokens": in_tok, "output_tokens": out_tok},
        },
    }
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode("utf-8")


def _parse_sse_frames(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    event_name = "message"
    data_lines: list[str] = []
    for line in raw_text.replace("\r\n", "\n").split("\n"):
        if line == "":
            if data_lines:
                frames.append((event_name, json.loads("\n".join(data_lines))))
                event_name = "message"
                data_lines = []
        elif line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


@pytest.fixture()
def batch_b_app(tmp_path):
    manager = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(sources_router, prefix="/api/v1")
    app.include_router(index_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")
    app.include_router(turn_router, prefix="/api/v1")
    app.state.turn_service = TurnService(
        manager,
        load_current_chunks=load_current_chunks,
        retrieve=retrieve,
        generate_answer=knowledge_provider.generate_answer,
        validate_answer=validate_answer,
        provider_name="offline",
        responses_available_fn=knowledge_provider.is_responses_available,
        visual_review_available_fn=knowledge_provider.is_visual_review_available,
        min_score=DEFAULT_MIN_SCORE,
    )
    client = TestClient(app, base_url="http://127.0.0.1")
    yield manager, client
    subscription.clear_model_catalog_cache()


def _create_nb_and_conv(client: TestClient) -> tuple[str, str]:
    nb = client.post(
        "/api/v1/notebooks",
        json={"title": "西方经济学"},
        headers=WRITE_HEADERS,
    ).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations",
        json={"title": "弹性与均衡"},
        headers=WRITE_HEADERS,
    ).json()
    return nb["id"], conv["id"]


def test_model_catalog_disabled_and_mocked_capabilities(batch_b_app, monkeypatch):
    _, client = batch_b_app
    subscription.clear_model_catalog_cache()
    monkeypatch.delenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", raising=False)

    # Disabled by default -> zero network calls, honest disabled status
    res_disabled = client.get("/api/v1/knowledge/models")
    assert res_disabled.status_code == 200
    body = res_disabled.json()
    assert body["available"] is False
    assert body["status"] == "disabled"
    assert body["models"] == []

    # Enabled + unauthorized -> unauthorized status
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    monkeypatch.setattr(subscription, "grant", lambda: None)
    res_unauth = client.get("/api/v1/knowledge/models")
    assert res_unauth.status_code == 200
    assert res_unauth.json()["status"] == "unauthorized"

    # Enabled + authorized + mocked /v1/models catalog
    fake_account = {
        "client_id": "test-client",
        "access_token": "test-token-123",
        "expires_at": 9_999_999_999.0,
    }
    monkeypatch.setattr(subscription, "grant", lambda: fake_account)
    catalog_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal catalog_calls
        assert request.method == "GET"
        assert str(request.url) == f"{subscription.API}/models"
        catalog_calls += 1
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "slug": "gpt-6.2-sol",
                        "display_name": "GPT-6.2 Sol",
                        "visibility": "list",
                        "supported_reasoning_levels": [
                            {"effort": "low"},
                            {"effort": "medium"},
                            {"effort": "high"},
                            {"effort": "xhigh"},
                        ],
                        "default_reasoning_level": "medium",
                        "input_modalities": ["text", "image"],
                        "context_window": 200000,
                    },
                    {
                        "slug": "gpt-6-luna",
                        "display_name": "GPT-6 Luna",
                        "visibility": "list",
                        "supported_reasoning_levels": ["low", "high"],
                        "context_window": 128000,
                    },
                    {
                        "slug": "hidden-internal",
                        "visibility": "hide",
                    },
                ]
            },
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        httpx.MockTransport(handler),
    )

    res_ready = client.get("/api/v1/knowledge/models?refresh=true")
    assert res_ready.status_code == 200
    data = res_ready.json()
    assert data["available"] is True
    assert data["status"] == "ready"
    assert data["default_model"] == "gpt-6.2-sol"
    assert len(data["models"]) == 2
    assert data["models"][0]["reasoning_efforts"] == ["low", "medium", "high", "xhigh"]
    assert data["models"][0]["supports_vision"] is True
    assert data["models"][0]["context_window"] == 200000
    assert data["models"][1]["supports_vision"] is True
    assert catalog_calls == 1


def test_conversation_default_model_persistence_and_model_effort_selection(
    batch_b_app, monkeypatch
):
    _, client = batch_b_app
    nb_id, conv_id = _create_nb_and_conv(client)

    # Persist conversation default model & reasoning effort
    patch_res = client.patch(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}",
        json={"default_model": "gpt-6.2-sol", "default_reasoning_effort": "high"},
        headers=WRITE_HEADERS,
    )
    assert patch_res.status_code == 200
    patched = patch_res.json()
    assert patched["default_model"] == "gpt-6.2-sol"
    assert patched["default_reasoning_effort"] == "high"

    # Verify outbound /v1/responses receives exact model + reasoning.effort + v3 ordered blocks
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    fake_account = {
        "client_id": "test-client",
        "access_token": "tok-abc",
        "expires_at": 9_999_999_999.0,
    }
    monkeypatch.setattr(subscription, "grant", lambda: fake_account)
    captured_requests: list[dict[str, Any]] = []

    v3_draft = {
        "blocks": [
            {
                "kind": "markdown",
                "origin": "general",
                "basis": "teaching_example",
                "markdown": "## 市场均衡直观图解\n均衡价格满足 $Q_d = Q_s$。",
                "citation_ids": [],
            },
            {
                "kind": "diagram",
                "diagram_type": "flowchart",
                "title": "价格调整机制",
                "data_origin": "example",
                "citation_ids": [],
                "caption": "超额需求推动价格上升直至出清。",
                "direction": "LR",
                "nodes": [
                    {"id": "n1", "label": "超额需求", "sublabel": "Qd > Qs", "tone": "accent"},
                    {"id": "n2", "label": "价格上涨", "sublabel": "P 上移", "tone": "neutral"},
                    {"id": "n3", "label": "市场出清", "sublabel": "Qd = Qs", "tone": "highlight"},
                ],
                "edges": [
                    {"from_id": "n1", "to_id": "n2", "label": "买方竞价", "style": "solid"},
                    {"from_id": "n2", "to_id": "n3", "label": "供增需减", "style": "solid"},
                ],
                "x_label": "",
                "y_label": "",
                "x_min": None,
                "x_max": None,
                "y_min": None,
                "y_max": None,
                "curves": [],
                "shaded_regions": [],
                "annotations": [],
            },
            {
                "kind": "metric_cards",
                "title": "均衡核心指标",
                "data_origin": "example",
                "citation_ids": [],
                "cards": [
                    {"label": "均衡价格 P*", "value": "30", "unit": "元", "delta": "+5", "trend": "up", "note": "需求扩大后"},
                    {"label": "均衡销量 Q*", "value": "40", "unit": "件", "delta": "+10", "trend": "up", "note": "新交点"},
                ],
                "linked_chart_title": "不同价格下的供需对比",
                "caption": "教学示例数值。",
            },
            {
                "kind": "chart",
                "chart_type": "stacked_bar",
                "title": "不同价格下的供需对比",
                "data_origin": "example",
                "citation_ids": [],
                "x_label": "价格",
                "y_label": "数量",
                "y_unit": "件",
                "categories": ["P=20", "P=30", "P=40"],
                "series": [
                    {"name": "需求量", "values": [60, 40, 20]},
                    {"name": "供给量", "values": [20, 40, 60]},
                ],
                "annotations": [
                    {"category_index": 1, "value": 40, "label": "均衡点 E"}
                ],
                "caption": "柱状/堆叠对比图。",
            },
            {
                "kind": "markdown",
                "origin": "general",
                "basis": "teaching_example",
                "markdown": "**结论**：在 $P^*=30$ 处市场出清。",
                "citation_ids": [],
            },
        ]
    }

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and str(request.url).endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "slug": "gpt-6.2-sol",
                            "visibility": "list",
                            "supported_reasoning_levels": ["low", "medium", "high"],
                        }
                    ]
                },
            )
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_completed("gpt-6.2-sol", v3_draft, in_tok=310, out_tok=245),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        httpx.MockTransport(mock_handler),
    )

    turn_res = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "请结合流程图、指标卡和图表讲解市场均衡",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "high",
            "response_format": "v3",
            "learning_aids": {"requested": ["chart"], "auto": []},
        },
        headers=WRITE_HEADERS,
    )
    assert turn_res.status_code == 200
    frames = _parse_sse_frames(turn_res.text)
    assert frames[-1][0] == "completed"
    asst_content = frames[-1][1]["messages"][1]["content_json"]
    assert asst_content["schema_version"] == 3
    assert asst_content["model"] == "gpt-6.2-sol"
    assert asst_content["reasoning_effort"] == "high"
    assert asst_content["usage"] == {"input_tokens": 310, "output_tokens": 245}
    assert [b["kind"] for b in asst_content["blocks"]] == [
        "markdown",
        "diagram",
        "metric_cards",
        "chart",
        "markdown",
    ]
    assert captured_requests[0]["model"] == "gpt-6.2-sol"
    assert captured_requests[0]["reasoning"] == {"effort": "high"}
    assert captured_requests[0]["text"]["format"]["name"] == "examnotebook_answer_v3_free"

    # Unavailable reasoning effort must fail explicitly without silent fallback
    bad_effort_res = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "测试无效推理档位",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
            "response_format": "v3",
        },
        headers=WRITE_HEADERS,
    )
    assert bad_effort_res.status_code == 200
    bad_frames = _parse_sse_frames(bad_effort_res.text)
    assert bad_frames[-1][0] == "error"
    assert bad_frames[-1][1]["code"] == "model_selection_invalid"
    assert bad_frames[-1][1]["retryable"] is False


def test_context_usage_and_compact_checkpoint_lifecycle(batch_b_app):
    manager, client = batch_b_app
    nb_id, conv_id = _create_nb_and_conv(client)

    # Empty conversation context
    ctx0 = client.get(f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/context").json()
    assert ctx0["total_turns"] == 0
    assert ctx0["active_turns"] == 0
    assert ctx0["can_compact"] is False
    assert ctx0["has_compaction"] is False

    # Compact on empty conversation -> 409
    empty_compact = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/compact",
        json={},
        headers=WRITE_HEADERS,
    )
    assert empty_compact.status_code == 409
    assert empty_compact.json()["detail"]["code"] == "nothing_to_compact"

    # Seed 3 committed turns
    with manager.lease() as store:
        for i in range(1, 4):
            append_message(store, nb_id, conv_id, "user", f"第 {i} 个关于需求弹性的问题？")
            append_message(
                store,
                nb_id,
                conv_id,
                "assistant",
                f"第 {i} 轮解答：需求价格弹性衡量需求量对价格变动的敏感程度。" + ("细节补充。" * 40),
            )

    ctx_before = client.get(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/context"
    ).json()
    assert ctx_before["total_turns"] == 3
    assert ctx_before["active_turns"] == 3
    assert ctx_before["can_compact"] is True
    assert ctx_before["context_chars"] > 400
    assert ctx_before["estimated_tokens"] > 0

    # Run /compact keeping 1 most recent turn
    comp_res = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/compact",
        json={"keep_recent_turns": 1, "custom_instruction": "保留核心公式和结论"},
        headers=WRITE_HEADERS,
    )
    assert comp_res.status_code == 200
    comp_body = comp_res.json()
    assert comp_body["compaction"]["compacted_turn_count"] == 2
    assert comp_body["compaction"]["up_to_position"] == 4
    assert "保留核心公式和结论" in comp_body["compaction"]["summary_text"]
    assert comp_body["context"]["has_compaction"] is True
    assert comp_body["context"]["compacted_turns"] == 2
    assert comp_body["context"]["active_turns"] == 1
    assert comp_body["context"]["context_chars"] < ctx_before["context_chars"]

    # Persistence check across fresh GET
    ctx_after = client.get(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/context"
    ).json()
    assert ctx_after["latest_compaction"]["id"] == comp_body["compaction"]["id"]
    assert ctx_after["compacted_turns"] == 2


def test_v3_source_image_and_citation_validation():
    img_cit = CitationSnapshot(
        citation_id="S1",
        source_id=str(uuid.uuid4()),
        source_version=1,
        index_version=1,
        filename="宏观走势.pptx",
        locator=SlideLocator(
            kind="slide",
            slide=2,
            object_kind="image",
            object_label="图 1 季度趋势",
            asset_id="img_slide2_01",
        ),
        excerpt="图 1 季度趋势",
    )
    txt_cit = CitationSnapshot(
        citation_id="S2",
        source_id=str(uuid.uuid4()),
        source_version=1,
        index_version=1,
        filename="讲义.md",
        locator=TextLocator(kind="text", line_start=1, line_end=3),
        excerpt="季度指标连续增长。",
    )
    validated = validate_answer(
        {
            "blocks": [
                {
                    "kind": "markdown",
                    "origin": "course",
                    "basis": "course_excerpt",
                    "markdown": "课件显示趋势上升。",
                    "citation_ids": ["S2"],
                },
                {
                    "kind": "source_image",
                    "title": "课件原图",
                    "citation_id": "S1",
                    "caption": "第 2 页幻灯片原图",
                },
            ]
        },
        "sources_only",
        "responses",
        {"S1": img_cit, "S2": txt_cit},
        allowed_rich_kinds=frozenset({"source_image"}),
    )
    assert isinstance(validated, AnswerContentV3)
    assert validated.schema_version == 3
    assert len(validated.citations) == 2

    # Source image referencing a text-only citation must be rejected
    with pytest.raises(Exception):
        validate_answer(
            {
                "blocks": [
                    {
                        "kind": "markdown",
                        "origin": "course",
                        "basis": "course_excerpt",
                        "markdown": "测试。",
                        "citation_ids": ["S2"],
                    },
                    {
                        "kind": "source_image",
                        "title": "伪造原图",
                        "citation_id": "S2",
                        "caption": "",
                    },
                ]
            },
            "sources_only",
            "responses",
            {"S1": img_cit, "S2": txt_cit},
            allowed_rich_kinds=frozenset({"source_image"}),
        )
