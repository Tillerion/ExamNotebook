"""Phase 2 round-two live Responses adapter, scoped multi-turn context, and regression tests."""

from __future__ import annotations

import asyncio
import json
import socket
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import app as backend_app
from backend import subscription
from backend.workspace.conversations import append_message
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge.answer import INSUFFICIENT_EVIDENCE_MESSAGE
from backend.workspace.knowledge.contracts import (
    MAX_CONTEXT_TOTAL_CHARS,
    MAX_CONTEXT_TURNS,
)
from backend.workspace.knowledge.provider import (
    WORKSPACE_RESPONSES_ENV,
    ProviderUnavailableError,
    build_responses_wire_schema,
    generate_answer,
)
from backend.workspace.knowledge.turns import (
    compute_request_hash,
    is_followup_question,
)

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}

SYNTHETIC_TOKEN = "sn-synthetic-test-bearer-token-do-not-leak"


@pytest.fixture(autouse=True)
def _block_all_non_loopback_sockets(monkeypatch):
    """Guarantee zero real network or TLS traffic during simulated upstream tests."""
    connect = socket.socket.connect

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if host in ("127.0.0.1", "::1", None):
            return connect(sock, address)
        pytest.fail(f"Live-chat test attempted external network connection to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.delenv(WORKSPACE_RESPONSES_ENV, raising=False)
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", None)


def _valid_grant(token: str = SYNTHETIC_TOKEN) -> dict[str, Any]:
    return {
        "access_token": token,
        "expires_at": time.time() + 3600,
        "sub": "synthetic-user-id",
    }


def _sse_completed_body(
    answer_payload: dict[str, Any] | str,
    *,
    model: str = "gpt-5-mini-visible",
    output_items: list[dict[str, Any]] | None = None,
    status: str = "completed",
    extra_events: list[dict[str, Any]] | None = None,
) -> bytes:
    raw_text = (
        answer_payload
        if isinstance(answer_payload, str)
        else json.dumps(answer_payload, ensure_ascii=False)
    )
    items = (
        output_items
        if output_items is not None
        else [
            {"type": "reasoning", "id": "rs_1", "summary": []},
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": raw_text}],
            },
        ]
    )
    events: list[dict[str, Any]] = list(extra_events or [])
    events.append(
        {
            "type": "response.completed",
            "response": {
                "id": "resp_test_1",
                "status": status,
                "model": model,
                "output": items,
                "usage": {"input_tokens": 120, "output_tokens": 48},
            },
        }
    )
    frames = [
        f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        for ev in events
    ]
    frames.append("data: [DONE]\n\n")
    return "".join(frames).encode("utf-8")


def _parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        event_name = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        assert event_name is not None
        frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


def _make_mock_upstream(
    responder: Callable[[dict[str, Any], httpx.Request], httpx.Response],
    *,
    models_payload: dict[str, Any] | None = None,
    models_status: int = 200,
    recorded_requests: list[tuple[str, str, dict[str, str], dict[str, Any] | None]] | None = None,
) -> httpx.MockTransport:
    default_catalog = (
        models_payload
        if models_payload is not None
        else {
            "models": [
                {"slug": "internal-hidden-model", "visibility": "hide"},
                {"slug": "gpt-5-mini-visible", "visibility": "list"},
                {"slug": "gpt-5-second-visible", "visibility": "list"},
            ]
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        parsed_body: dict[str, Any] | None = None
        if request.content:
            parsed_body = json.loads(request.content.decode("utf-8"))
        if recorded_requests is not None:
            recorded_requests.append(
                (request.method, str(request.url), dict(request.headers), parsed_body)
            )
        if request.method == "GET" and str(request.url) == f"{subscription.API}/models":
            return httpx.Response(models_status, json=default_catalog)
        if request.method == "POST" and str(request.url) == f"{subscription.API}/responses":
            assert parsed_body is not None
            return responder(parsed_body, request)
        return httpx.Response(404, json={"error": {"message": "unexpected path"}})

    return httpx.MockTransport(handler)


def _seed_indexed_text_source(
    client: TestClient,
    notebook_id: str,
    *,
    filename: str,
    content: str,
) -> dict[str, Any]:
    mime = "text/markdown" if filename.endswith(".md") else "text/plain"
    upload = client.post(
        f"/api/v1/notebooks/{notebook_id}/sources",
        headers=WRITE_HEADERS,
        files={"file": (filename, content.encode("utf-8"), mime)},
    )
    assert upload.status_code == 201, upload.text
    src = upload.json()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        sources = client.get(f"/api/v1/notebooks/{notebook_id}/sources")
        assert sources.status_code == 200, sources.text
        indexed = next(item for item in sources.json() if item["id"] == src["id"])
        if indexed["index_status"] == "ready":
            return indexed
        assert indexed["index_status"] == "indexing", indexed
        time.sleep(0.05)
    pytest.fail(f"Automatic index did not complete for {filename}")


@pytest.fixture
def configured_client(tmp_path, monkeypatch):
    """Run the REAL FastAPI backend.app:app against an isolated temp workspace."""
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "workspace"))
    monkeypatch.setattr(subscription, "DIRECTORY", tmp_path / "phase0")
    monkeypatch.setattr(subscription, "RESULT", tmp_path / "phase0" / "last-live.json")
    monkeypatch.setattr(subscription, "grant", lambda: None)
    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client:
        yield client


def test_study_question_screenshot_is_sent_saved_and_survives_storage_migration(configured_client, monkeypatch, tmp_path):
    from backend.workspace.knowledge.vision import WORKSPACE_VISION_MODEL_ENV

    recorded = []
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(knowledge_provider.WORKSPACE_VISUAL_REVIEW_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-4.1-mini")
    monkeypatch.setattr(subscription, "grant", _valid_grant)
    monkeypatch.setattr(backend_app.app.state.turn_service, "_visual_review_available_fn", lambda: True)
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", _make_mock_upstream(
        lambda _body, _req: httpx.Response(200, content=_sse_completed_body({
            "parts": [{"origin": "general", "markdown": "可先约分并观察根号内表达式。", "citation_ids": []}],
        }, model="gpt-4.1-mini")), recorded_requests=recorded,
        models_payload={"models": [{"slug": "gpt-4.1-mini", "visibility": "list", "supports_vision": True}]},
    ))
    nb = configured_client.post("/api/v1/notebooks", json={"title": "函数"}, headers=WRITE_HEADERS).json()["id"]
    course = f"/api/v1/notebooks/{nb}"
    other = configured_client.post("/api/v1/notebooks", json={"title": "其它"}, headers=WRITE_HEADERS).json()["id"]
    conversation = configured_client.post(f"{course}/conversations", json={}, headers=WRITE_HEADERS).json()["id"]
    conv = f"{course}/conversations/{conversation}"
    quiz = str(uuid.uuid4())
    stem = r"求 $\sqrt{\frac{9}{4}}$ 的值。"
    quiz_data = [{
        "index": 0, "type": "single_choice", "stem": stem,
        "options": ["A. 1", "B. 2"], "answer": "B", "explanation": "HIDDEN_EXPLANATION",
    }]
    with backend_app.app.state.workspace.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """INSERT INTO forge_quiz_sessions(id, notebook_id, title, mode, questions_json, total_count, created_at, updated_at)
                VALUES (?, ?, '核对题', 'instant', ?, 1, datetime('now'), datetime('now'))""",
                (quiz, nb, json.dumps(quiz_data)),
            )
    selection = {"kind": "quiz", "item_id": quiz, "question_index": 0, "screenshots": True, "include_answers": False}
    payload = {"run_id": str(uuid.uuid4()), "question": "请讲题", "mode": "free", "provider": "responses",
               "selected_source_ids": [], "exam_selection": selection}
    response = configured_client.post(f"{conv}/turns", json=payload, headers=WRITE_HEADERS)
    frame, result = _parse_sse(response.text)[-1]
    assert frame == "completed", response.text
    sent = next(item[3] for item in recorded if item[0] == "POST")
    serialized = json.dumps(sent, ensure_ascii=False)
    assert "input_image" in serialized and "HIDDEN_EXPLANATION" not in serialized
    message = result["messages"][0]
    assert "HIDDEN_EXPLANATION" not in message["content_json"]["exam_context"]
    assert message["content_json"]["exam_image_count"] == 1
    image_url = f"{conv}/messages/{message['id']}/question-images/1"
    image = configured_client.get(image_url)
    assert image.status_code == 200 and image.content.startswith(bytes.fromhex("ffd8"))
    assert configured_client.get(image_url.replace(nb, other)).status_code == 404
    blocked = configured_client.post(f"{conv}/turns", headers=WRITE_HEADERS, json={
        **payload, "run_id": str(uuid.uuid4()),
        "exam_selection": {**selection, "include_answers": True, "screenshots": False},
    })
    assert _parse_sse(blocked.text)[-1][1]["code"] == "forge_question_locked"
    workspace = backend_app.app.state.workspace
    target = tmp_path / "other-root"
    workspace.migrate(target)
    assert configured_client.get(image_url).content == image.content
    reopened = WorkspaceManager(config_root=workspace.config_root)
    assert reopened.settings()["path"] == str(target)
    with reopened.lease() as store, store.transaction(write=False) as conn:
        saved_image = conn.execute("SELECT content FROM conversation_question_images WHERE message_id = ?", (message["id"],)).fetchone()
        assert saved_image["content"] == image.content


def test_capability_endpoint_and_default_off_gate_never_hit_upstream(
    configured_client, monkeypatch
):
    recorded: list[tuple[str, str, dict[str, str], dict[str, Any] | None]] = []
    transport = _make_mock_upstream(
        lambda _body, _req: httpx.Response(500),
        recorded_requests=recorded,
    )
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", transport)

    # 1) Default env (unset) + no grant -> false, no network
    cap_default = configured_client.get("/api/v1/knowledge/provider")
    assert cap_default.status_code == 200
    assert cap_default.json() == {
        "default_provider": "offline",
        "responses_available": False,
        "visual_review_available": False,
        "responses_visual_review_available": False,
        "hub_available": False,
        "hub_vision_available": False,
        "attachment_vision_helper": None,
        "attachment_chat_backup": None,
    }
    assert recorded == []

    # 2) Valid grant present, but gate is still unset or non-"1" -> still false!
    monkeypatch.setattr(subscription, "grant", _valid_grant)
    for bad_env in ("", "0", "false", "true", "yes"):
        monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, bad_env)
        assert configured_client.get("/api/v1/knowledge/provider").json() == {
            "default_provider": "offline",
            "responses_available": False,
            "visual_review_available": False,
            "responses_visual_review_available": False,
            "hub_available": False,
            "hub_vision_available": False,
            "attachment_vision_helper": None,
            "attachment_chat_backup": None,
        }

    # 3) Gate = 1, expired or missing grant -> false
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(
        subscription,
        "grant",
        lambda: {"access_token": "expired", "expires_at": time.time() - 5},
    )
    assert configured_client.get("/api/v1/knowledge/provider").json() == {
        "default_provider": "offline",
        "responses_available": False,
        "visual_review_available": False,
        "responses_visual_review_available": False,
        "hub_available": False,
        "hub_vision_available": False,
        "attachment_vision_helper": None,
        "attachment_chat_backup": None,
    }

    # 4) Gate = 1 + valid grant -> responses true, visual review still false by default, ZERO network!
    monkeypatch.setattr(subscription, "grant", _valid_grant)
    assert configured_client.get("/api/v1/knowledge/provider").json() == {
        "default_provider": "offline",
        "responses_available": True,
        "visual_review_available": False,
        "responses_visual_review_available": False,
        "hub_available": False,
        "hub_vision_available": False,
        "attachment_vision_helper": None,
        "attachment_chat_backup": None,
    }
    assert recorded == []

    # 5) Create notebook + conversation; when gate is off, provider="responses" is rejected with 503
    #    and default/omitted provider still succeeds offline with ZERO outbound requests!
    nb_id = configured_client.post(
        "/api/v1/notebooks", json={"title": "门控测试课程"}, headers=WRITE_HEADERS
    ).json()["id"]
    conv_id = configured_client.post(
        f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
    ).json()["id"]
    turns_url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

    monkeypatch.delenv(WORKSPACE_RESPONSES_ENV, raising=False)
    refused = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "尝试调用订阅通道",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
        },
    )
    assert refused.status_code == 503
    assert refused.json()["detail"]["code"] == "provider_unavailable"
    assert recorded == []

    # Default omitted provider stays offline even when Responses IS enabled + granted
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    offline_default = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "默认应走离线",
            "mode": "free",
            "selected_source_ids": [],
        },
    )
    assert offline_default.status_code == 200
    frames = _parse_sse(offline_default.text)
    assert frames[-1][0] == "completed"
    assert frames[-1][1]["messages"][1]["content_json"]["provider"] == "offline"
    assert frames[-1][1]["messages"][1]["content_json"]["parts"][0]["origin"] == "demo"
    assert recorded == []

    # Health check stays intact; removed Phase 0 /demo endpoints return 404
    health = configured_client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ready"
    assert configured_client.get("/api/v1/messages/demo").status_code == 404
    assert configured_client.get("/demo").status_code == 404


def test_configured_pipeline_three_modes_wire_contract_and_privacy(
    configured_client, monkeypatch
):
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    recorded: list[tuple[str, str, dict[str, str], dict[str, Any] | None]] = []

    def respond(body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        schema_name = body["text"]["format"]["name"]
        if schema_name == "examnotebook_answer_sources_only":
            payload = {
                "parts": [
                    {
                        "origin": "course",
                        "markdown": "根据课程资料，缺失值填补可使用 `fillna()` 并结合中位数。",
                        "citation_ids": ["S1"],
                    }
                ]
            }
        elif schema_name == "examnotebook_answer_mixed":
            last_text = body["input"][-1]["content"]
            if "[S1]" in last_text:
                payload = {
                    "parts": [
                        {
                            "origin": "course",
                            "markdown": "课程资料指出 `groupby` 用于按键分组聚合。",
                            "citation_ids": ["S1"],
                        },
                        {
                            "origin": "general",
                            "markdown": "补充说明：在数据分析中常配合 `agg()` 同时计算多种统计量。",
                            "citation_ids": [],
                        },
                    ]
                }
            else:
                payload = {
                    "parts": [
                        {
                            "origin": "general",
                            "markdown": "未选择课程资料时的通用解释：均值对异常值敏感。",
                            "citation_ids": [],
                        }
                    ]
                }
        else:
            payload = {
                "parts": [
                    {
                        "origin": "general",
                        "markdown": "自由问答：市场均衡满足 $Q_d = Q_s$。",
                        "citation_ids": [],
                    }
                ]
            }
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed_body(payload),
        )

    transport = _make_mock_upstream(respond, recorded_requests=recorded)
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", transport)

    # Seed two courses: active course (secret title) + unselected source + other course
    secret_course_title = "SECRET_COURSE_TITLE_991"
    nb_a = configured_client.post(
        "/api/v1/notebooks", json={"title": secret_course_title}, headers=WRITE_HEADERS
    ).json()["id"]
    nb_b = configured_client.post(
        "/api/v1/notebooks", json={"title": "其他课程"}, headers=WRITE_HEADERS
    ).json()["id"]
    conv_a = configured_client.post(
        f"/api/v1/notebooks/{nb_a}/conversations", json={}, headers=WRITE_HEADERS
    ).json()["id"]

    src_selected = _seed_indexed_text_source(
        configured_client,
        nb_a,
        filename="SECRET_SELECTED_FILENAME.md",
        content=(
            "# 数据清洗\n"
            "在 pandas 中，缺失值填补常用 fillna 函数完成，可用中位数填补空值。\n"
            "groupby 用来按指定键分组并执行聚合计算。\n"
        ),
    )
    _seed_indexed_text_source(
        configured_client,
        nb_a,
        filename="UNSELECTED_SECRET_FILE.txt",
        content="UNSELECTED_MARKER_DO_NOT_LEAK 缺失值填补 fillna",
    )
    _seed_indexed_text_source(
        configured_client,
        nb_b,
        filename="OTHER_COURSE_FILE.txt",
        content="OTHER_COURSE_MARKER_DO_NOT_LEAK 缺失值填补 fillna",
    )

    turns_url = f"/api/v1/notebooks/{nb_a}/conversations/{conv_a}/turns"

    # 1) sources_only with hits
    res_so = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "缺失值填补用什么函数？",
            "mode": "sources_only",
            "selected_source_ids": [src_selected["id"]],
            "provider": "responses",
        },
    )
    assert res_so.status_code == 200
    frames_so = _parse_sse(res_so.text)
    assert [ev for ev, _ in frames_so] == ["status", "status", "status", "completed"]
    asst_so = frames_so[-1][1]["messages"][1]["content_json"]
    assert asst_so["provider"] == "responses"
    assert asst_so["mode"] == "sources_only"
    assert [p["origin"] for p in asst_so["parts"]] == ["course"]
    assert asst_so["citations"][0]["citation_id"] == "S1"
    assert asst_so["citations"][0]["filename"] == "SECRET_SELECTED_FILENAME.md"
    assert asst_so["citations"][0]["source_id"] == src_selected["id"]

    # Inspect outbound /models and /responses contract + privacy isolation
    assert len(recorded) == 2
    get_method, get_url, get_headers, _ = recorded[0]
    post_method, post_url, post_headers, post_body = recorded[1]
    assert (get_method, get_url) == ("GET", "https://api.openai.com/v1/models")
    assert get_headers["authorization"] == f"Bearer {SYNTHETIC_TOKEN}"
    assert (post_method, post_url) == ("POST", "https://api.openai.com/v1/responses")
    assert post_headers["authorization"] == f"Bearer {SYNTHETIC_TOKEN}"
    assert post_body is not None
    assert post_body["model"] == "gpt-5-mini-visible"
    assert post_body["tools"] == []
    assert post_body["store"] is False
    assert post_body["stream"] is True
    assert post_body["text"]["format"]["type"] == "json_schema"
    assert post_body["text"]["format"]["strict"] is True
    # Wire schema must not contain unsupported Pydantic length keywords
    schema_dump = json.dumps(post_body["text"]["format"]["schema"])
    for unsupported_kw in ("minLength", "maxLength", "minItems", "maxItems", "$defs"):
        assert unsupported_kw not in schema_dump

    serialized_outbound = json.dumps(post_body, ensure_ascii=False)
    for forbidden in (
        secret_course_title,
        "SECRET_SELECTED_FILENAME.md",
        "UNSELECTED_SECRET_FILE.txt",
        "UNSELECTED_MARKER_DO_NOT_LEAK",
        "OTHER_COURSE_MARKER_DO_NOT_LEAK",
        "originals",
        "workspace.sqlite3",
    ):
        assert forbidden not in serialized_outbound

    # 2) sources_only with zero retrieval hits skips upstream completely!
    calls_before_empty = len(recorded)
    res_no_hit = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "如何用卷积训练图片分类？",
            "mode": "sources_only",
            "selected_source_ids": [src_selected["id"]],
            "provider": "responses",
        },
    )
    assert res_no_hit.status_code == 200
    frames_no_hit = _parse_sse(res_no_hit.text)
    assert frames_no_hit[-1][0] == "completed"
    no_hit_content = frames_no_hit[-1][1]["messages"][1]["content_json"]
    assert no_hit_content["provider"] == "responses"
    assert no_hit_content["parts"] == [
        {
            "origin": "insufficient",
            "markdown": INSUFFICIENT_EVIDENCE_MESSAGE,
            "citation_ids": [],
        }
    ]
    assert no_hit_content["citations"] == []
    assert len(recorded) == calls_before_empty

    # 3) mixed with selected source hits -> course before general
    res_mixed = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "groupby 用来做什么？",
            "mode": "mixed",
            "selected_source_ids": [src_selected["id"]],
            "provider": "responses",
        },
    )
    assert res_mixed.status_code == 200
    mixed_content = _parse_sse(res_mixed.text)[-1][1]["messages"][1]["content_json"]
    assert mixed_content["provider"] == "responses"
    assert [p["origin"] for p in mixed_content["parts"]] == ["course", "general"]
    assert len(mixed_content["citations"]) == 1

    # 4) mixed with empty sources -> general only
    res_mixed_empty = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "均值为什么受异常值影响？",
            "mode": "mixed",
            "selected_source_ids": [],
            "provider": "responses",
        },
    )
    assert res_mixed_empty.status_code == 200
    mixed_empty_content = _parse_sse(res_mixed_empty.text)[-1][1]["messages"][1]["content_json"]
    assert mixed_empty_content["provider"] == "responses"
    assert [p["origin"] for p in mixed_empty_content["parts"]] == ["general"]
    assert mixed_empty_content["citations"] == []

    # 5) free mode -> general only, no retrieval
    res_free = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "简述市场均衡条件",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
        },
    )
    assert res_free.status_code == 200
    frames_free = _parse_sse(res_free.text)
    assert [(ev, d.get("stage")) for ev, d in frames_free] == [
        ("status", "answering"),
        ("status", "saving"),
        ("completed", None),
    ]
    free_content = frames_free[-1][1]["messages"][1]["content_json"]
    assert free_content["provider"] == "responses"
    assert [p["origin"] for p in free_content["parts"]] == ["general"]
    assert free_content["citations"] == []


def test_proven_scope_followup_retrieval_scope_changes_and_stale_version_rejection(
    configured_client, monkeypatch
):
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    captured_inputs: list[list[dict[str, Any]]] = []

    def respond(body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        captured_inputs.append(body["input"])
        last_content = body["input"][-1]["content"]
        if body["text"]["format"]["name"] == "examnotebook_answer_free":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_sse_completed_body(
                    {
                        "parts": [
                            {
                                "origin": "general",
                                "markdown": "自由回答内容",
                                "citation_ids": [],
                            }
                        ]
                    }
                ),
            )
        if "[S1]" in last_content:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_sse_completed_body(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": (
                                    "基于当前轮资料回答（助手额外辅助词：ASSISTANT_ONLY_MARKER_Z9）。"
                                ),
                                "citation_ids": ["S1"],
                            }
                        ]
                    }
                ),
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed_body(
                {
                    "parts": [
                        {
                            "origin": "general",
                            "markdown": "混合通用回复",
                            "citation_ids": [],
                        }
                    ]
                }
            ),
        )

    transport = _make_mock_upstream(respond)
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", transport)

    nb_id = configured_client.post(
        "/api/v1/notebooks", json={"title": "多轮上下文课程"}, headers=WRITE_HEADERS
    ).json()["id"]
    conv_id = configured_client.post(
        f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
    ).json()["id"]

    src1 = _seed_indexed_text_source(
        configured_client,
        nb_id,
        filename="cleaning.md",
        content=(
            "# 数据清洗\n"
            "缺失值填补可使用 fillna 函数，常用中位数或均值填充空单元格。\n"
            "删除整行缺失时使用 dropna 函数。\n"
        ),
    )
    src2 = _seed_indexed_text_source(
        configured_client,
        nb_id,
        filename="tables.md",
        content=(
            "# 表格合并\n"
            "横向按列合并表格可以使用 concat 并设置 axis=1。\n"
            "ASSISTANT_ONLY_MARKER_Z9 用于验证旧助手文本不会被当作检索词。\n"
        ),
    )
    turns_url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

    # Turn 1 enables a learning aid. Presentation options must not split the text context.
    r1 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "缺失值填补用什么函数？",
            "mode": "sources_only",
            "selected_source_ids": [src1["id"], src2["id"]],
            "provider": "responses",
            "learning_aids": {"auto": ["chart"]},
        },
    )
    assert r1.status_code == 200
    assert _parse_sse(r1.text)[-1][0] == "completed"
    assert len(captured_inputs) == 1
    assert len(captured_inputs[0]) == 1  # No prior history yet

    # Turn 2: real elliptical follow-up wording ("它具体怎么用？") with REORDERED [src2, src1] (same set!)
    assert is_followup_question("它具体怎么用？")
    r2 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "它具体怎么用？",
            "mode": "sources_only",
            "selected_source_ids": [src2["id"], src1["id"]],
            "provider": "responses",
        },
    )
    assert r2.status_code == 200
    frames2 = _parse_sse(r2.text)
    assert frames2[-1][0] == "completed"
    msg2 = frames2[-1][1]["messages"][1]["content_json"]
    assert msg2["provider"] == "responses"
    # Follow-up retrieval found cleaning.md via Turn 1's user question (NOT tables.md via ASSISTANT_ONLY_MARKER_Z9!)
    assert msg2["citations"][0]["source_id"] == src1["id"]
    assert "fillna" in msg2["citations"][0]["excerpt"]
    assert len(captured_inputs) == 2
    # Included Turn 1 (user + assistant) + current Turn 2 user message
    assert len(captured_inputs[1]) == 3
    assert captured_inputs[1][0] == {"role": "user", "content": "缺失值填补用什么函数？"}
    assert captured_inputs[1][1]["role"] == "assistant"
    assert "fillna" in captured_inputs[1][2]["content"]
    # Ensure tables.md's ASSISTANT_ONLY_MARKER_Z9 was NOT retrieved into current evidence
    assert "ASSISTANT_ONLY_MARKER_Z9" not in captured_inputs[1][2]["content"]

    # Turn 3: unrelated standalone out-of-scope question on SAME sources -> must NOT trigger follow-up retrieval!
    assert not is_followup_question("如何用卷积训练图片分类？")
    calls_before_unrelated = len(captured_inputs)
    r3 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "如何用卷积训练图片分类？",
            "mode": "sources_only",
            "selected_source_ids": [src1["id"], src2["id"]],
            "provider": "responses",
        },
    )
    assert r3.status_code == 200
    msg3 = _parse_sse(r3.text)[-1][1]["messages"][1]["content_json"]
    assert msg3["parts"][0]["origin"] == "insufficient"
    assert len(captured_inputs) == calls_before_unrelated

    # Turn 4: Selection change ([src1, src2] -> [src2]) MUST discard all prior context!
    r4 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "横向按列合并表格用什么？",
            "mode": "sources_only",
            "selected_source_ids": [src2["id"]],
            "provider": "responses",
        },
    )
    assert r4.status_code == 200
    assert _parse_sse(r4.text)[-1][0] == "completed"
    assert len(captured_inputs[-1]) == 1  # Prior context discarded on selection change!

    # Turn 5: Switch selection BACK to [src1, src2] -> contiguous tail broke on [src2], context stays empty!
    r5 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "缺失值填补用什么函数？",
            "mode": "sources_only",
            "selected_source_ids": [src1["id"], src2["id"]],
            "provider": "responses",
        },
    )
    assert r5.status_code == 200
    assert len(captured_inputs[-1]) == 1

    # Turn 6: Mode change (sources_only -> mixed on SAME [src1, src2]) MUST discard context!
    r6 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "它还有什么用法？",
            "mode": "mixed",
            "selected_source_ids": [src1["id"], src2["id"]],
            "provider": "responses",
        },
    )
    assert r6.status_code == 200
    assert len(captured_inputs[-1]) == 1

    # Turn 7: Same mixed scope follow-up reuses Turn 6 context, THEN bump src1 version -> Turn 8 rejects stale cited version!
    r7 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "缺失值填补用什么函数？",
            "mode": "mixed",
            "selected_source_ids": [src1["id"]],
            "provider": "responses",
        },
    )
    assert r7.status_code == 200
    assert len(captured_inputs[-1]) == 1  # selection changed to [src1]
    assert _parse_sse(r7.text)[-1][1]["messages"][1]["content_json"]["citations"][0]["source_version"] == 1

    # Bump src1 version from 1 -> 2 in SQLite (simulating source update + reindex)
    mgr: WorkspaceManager = backend_app.app.state.workspace
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET version = 2 WHERE id = ?", (src1["id"],))
            conn.execute(
                "UPDATE source_chunks SET source_version = 2 WHERE source_id = ?",
                (src1["id"],),
            )

    r8 = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "它具体怎么用？",
            "mode": "mixed",
            "selected_source_ids": [src1["id"]],
            "provider": "responses",
        },
    )
    assert r8.status_code == 200
    # Stale cited v1 source in Turn 7 MUST reject Turn 7 from context!
    assert len(captured_inputs[-1]) == 1

    # Turn 9: Provider change (offline turn committed in between) MUST discard context for responses!
    r_off = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "离线测试",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "offline",
        },
    )
    assert r_off.status_code == 200
    r_live_free = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "它是什么意思？",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
        },
    )
    assert r_live_free.status_code == 200
    assert len(captured_inputs[-1]) == 1

    # Turn 10: Legacy Phase 1 message appended at tail breaks contiguous proof -> context discarded!
    with mgr.lease() as store:
        append_message(store, nb_id, conv_id, "user", "Phase 1 旧追问")
        append_message(store, nb_id, conv_id, "assistant", "Phase 1 旧回复")
    r_after_legacy = configured_client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "继续说明",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
        },
    )
    assert r_after_legacy.status_code == 200
    assert len(captured_inputs[-1]) == 1


def test_context_turn_and_char_bounds_and_cross_restart_proof(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(subscription, "grant", _valid_grant)
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))

    captured_inputs: list[list[dict[str, Any]]] = []

    def respond(body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        captured_inputs.append(body["input"])
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed_body(
                {
                    "parts": [
                        {
                            "origin": "general",
                            "markdown": "回" * 700,
                            "citation_ids": [],
                        }
                    ]
                }
            ),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        _make_mock_upstream(respond),
    )

    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client1:
        nb_id = client1.post(
            "/api/v1/notebooks", json={"title": "边界课程"}, headers=WRITE_HEADERS
        ).json()["id"]
        conv_id = client1.post(
            f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
        ).json()["id"]
        turns_url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

        for idx in range(MAX_CONTEXT_TURNS + 2):
            res = client1.post(
                turns_url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": f"第{idx}轮：" + ("问" * 450),
                    "mode": "free",
                    "selected_source_ids": [],
                    "provider": "responses",
                },
            )
            assert res.status_code == 200
            assert _parse_sse(res.text)[-1][0] == "completed"

    # Restart FastAPI app completely against same SQLite DB: durable request_hash still proves scope!
    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client2:
        res_after_restart = client2.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "重启后继续追问",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "responses",
            },
        )
        assert res_after_restart.status_code == 200
        assert _parse_sse(res_after_restart.text)[-1][0] == "completed"

    last_input = captured_inputs[-1]
    prior_messages = last_input[:-1]
    assert len(prior_messages) >= 2
    assert len(prior_messages) <= MAX_CONTEXT_TURNS * 2
    total_context_chars = sum(len(item["content"]) for item in prior_messages)
    assert total_context_chars <= MAX_CONTEXT_TOTAL_CHARS


@pytest.mark.parametrize(
    ("case_name", "expected_code", "expected_retryable"),
    [
        ("unknown_citation", "invalid_provider_answer", False),
        ("duplicate_citation", "invalid_provider_answer", False),
        ("general_in_sources_only", "invalid_provider_answer", False),
        ("demo_in_responses", "invalid_provider_answer", False),
        ("extra_json_field", "invalid_provider_answer", False),
        ("markdown_over_2000", "invalid_provider_answer", False),
        ("parts_over_6", "invalid_provider_answer", False),
        ("non_json_output", "invalid_provider_answer", False),
        ("tool_call_in_output", "invalid_provider_answer", False),
        ("refusal_in_output", "invalid_provider_answer", False),
        ("premature_eof", "provider_unavailable", True),
        ("upstream_failed_event", "provider_unavailable", True),
        ("upstream_rate_limit_event", "provider_rate_limited", True),
        ("http_429", "provider_rate_limited", True),
        ("http_401", "provider_unavailable", True),
        ("http_503", "provider_unavailable", True),
        ("empty_catalog", "provider_unavailable", True),
    ],
)
def test_upstream_failures_and_invalid_outputs_never_downgrade_or_leak(
    configured_client, monkeypatch, case_name, expected_code, expected_retryable
):
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    secret_upstream_error = f"UPSTREAM_RAW_SECRET_{SYNTHETIC_TOKEN}_INTERNAL_STACK"
    models_payload = (
        {"models": [{"slug": "hidden-only", "visibility": "hide"}]}
        if case_name == "empty_catalog"
        else None
    )

    def respond(_body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        if case_name == "unknown_citation":
            body = _sse_completed_body(
                {"parts": [{"origin": "course", "markdown": "引用越界", "citation_ids": ["S9"]}]}
            )
        elif case_name == "duplicate_citation":
            body = _sse_completed_body(
                {
                    "parts": [
                        {"origin": "course", "markdown": "重复引用", "citation_ids": ["S1", "S1"]}
                    ]
                }
            )
        elif case_name == "general_in_sources_only":
            body = _sse_completed_body(
                {"parts": [{"origin": "general", "markdown": "越权常识", "citation_ids": []}]}
            )
        elif case_name == "demo_in_responses":
            body = _sse_completed_body(
                {"parts": [{"origin": "demo", "markdown": "非法演示段", "citation_ids": []}]}
            )
        elif case_name == "extra_json_field":
            body = _sse_completed_body(
                {
                    "parts": [{"origin": "course", "markdown": "有效", "citation_ids": ["S1"]}],
                    "filename": "spoof.pdf",
                }
            )
        elif case_name == "markdown_over_2000":
            body = _sse_completed_body(
                {"parts": [{"origin": "course", "markdown": "字" * 2001, "citation_ids": ["S1"]}]}
            )
        elif case_name == "parts_over_6":
            body = _sse_completed_body(
                {
                    "parts": [
                        {"origin": "course", "markdown": f"段{i}", "citation_ids": ["S1"]}
                        for i in range(7)
                    ]
                }
            )
        elif case_name == "non_json_output":
            body = _sse_completed_body("not-valid-json")
        elif case_name == "tool_call_in_output":
            body = _sse_completed_body(
                {"parts": [{"origin": "course", "markdown": "ok", "citation_ids": ["S1"]}]},
                output_items=[
                    {
                        "type": "function_call",
                        "name": "exec_shell",
                        "arguments": "{}",
                    }
                ],
            )
        elif case_name == "refusal_in_output":
            body = _sse_completed_body(
                "",
                output_items=[
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "refusal", "refusal": "cannot comply"}],
                    }
                ],
            )
        elif case_name == "premature_eof":
            body = b'event: response.created\ndata: {"type":"response.created"}\n\n'
        elif case_name == "upstream_failed_event":
            body = (
                f'data: {json.dumps({"type": "response.failed", "error": {"message": secret_upstream_error}})}\n\n'
            ).encode("utf-8")
        elif case_name == "upstream_rate_limit_event":
            body = (
                f'data: {json.dumps({"type": "response.failed", "response": {"error": {"code": "rate_limit_exceeded", "message": secret_upstream_error}}})}\n\n'
            ).encode("utf-8")
        elif case_name == "http_429":
            return httpx.Response(429, text=secret_upstream_error)
        elif case_name == "http_401":
            return httpx.Response(401, text=secret_upstream_error)
        elif case_name == "http_503":
            return httpx.Response(503, text=secret_upstream_error)
        else:
            raise AssertionError(f"Unhandled case {case_name}")
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=body
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        _make_mock_upstream(respond, models_payload=models_payload),
    )

    nb_id = configured_client.post(
        "/api/v1/notebooks", json={"title": f"故障测试-{case_name}"}, headers=WRITE_HEADERS
    ).json()["id"]
    conv_id = configured_client.post(
        f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
    ).json()["id"]
    src = _seed_indexed_text_source(
        configured_client,
        nb_id,
        filename="doc.txt",
        content="缺失值填补常用 fillna 函数。",
    )
    res = configured_client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "缺失值填补用什么函数？",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "responses",
        },
    )
    assert res.status_code == 200
    frames = _parse_sse(res.text)
    assert frames[-1][0] == "error"
    err = frames[-1][1]
    assert err["code"] == expected_code
    assert err["retryable"] is expected_retryable
    assert secret_upstream_error not in err["message"]
    assert SYNTHETIC_TOKEN not in err["message"]

    # Must NEVER downgrade or save partial history!
    history = configured_client.get(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages"
    ).json()
    assert history == []


def test_sse_byte_limit_and_output_byte_limit_and_cancel_and_timeout(monkeypatch):
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")

    # 1) SSE size bound enforced on incoming raw bytes (even without newlines!)
    huge_sse_transport = _make_mock_upstream(
        lambda _body, _req: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=b"a" * (subscription.MAX_SSE_BYTES + 1024),
        )
    )
    with pytest.raises(ProviderUnavailableError) as sse_exc:
        asyncio.run(
            generate_answer(
                "测试流大小限制",
                "free",
                [],
                provider="responses",
                grant_loader=_valid_grant,
                transport=huge_sse_transport,
            )
        )
    assert sse_exc.value.code == "provider_unavailable"

    # 2) Output text byte bound (> 24,000 bytes) rejected as invalid_provider_answer
    oversized_output_transport = _make_mock_upstream(
        lambda _body, _req: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed_body(
                {"parts": [{"origin": "general", "markdown": "x" * 25_000, "citation_ids": []}]}
            ),
        )
    )
    with pytest.raises(Exception) as out_exc:
        asyncio.run(
            generate_answer(
                "测试输出大小限制",
                "free",
                [],
                provider="responses",
                grant_loader=_valid_grant,
                transport=oversized_output_transport,
            )
        )
    assert getattr(out_exc.value, "code", None) == "invalid_provider_answer"

    # 3) Cooperative cancellation closes upstream stream cleanly
    async def test_cancel_and_timeout():
        stream_entered = asyncio.Event()
        stream_closed = asyncio.Event()

        class HangingStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                stream_entered.set()
                yield b'event: response.created\ndata: {"type":"response.created"}\n\n'
                try:
                    await asyncio.Event().wait()
                finally:
                    stream_closed.set()

            async def aclose(self) -> None:
                stream_closed.set()

        hang_transport = _make_mock_upstream(
            lambda _body, _req: httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=HangingStream(),
            )
        )
        task = asyncio.create_task(
            generate_answer(
                "取消测试",
                "free",
                [],
                provider="responses",
                grant_loader=_valid_grant,
                transport=hang_transport,
            )
        )
        await asyncio.wait_for(stream_entered.wait(), timeout=2.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream_closed.is_set()

        # Timeout maps to turn_timeout
        stream_entered.clear()
        stream_closed.clear()
        with pytest.raises(Exception) as timeout_exc:
            await generate_answer(
                "超时测试",
                "free",
                [],
                provider="responses",
                grant_loader=_valid_grant,
                transport=hang_transport,
                timeout_seconds=0.1,
            )
        assert getattr(timeout_exc.value, "code", None) == "turn_timeout"
        assert stream_closed.is_set()

    asyncio.run(test_cancel_and_timeout())


def test_idempotency_legacy_offline_replay_and_live_replay_after_disabling_responses(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    upstream_calls = 0

    def respond(_body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        nonlocal upstream_calls
        upstream_calls += 1
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed_body(
                {"parts": [{"origin": "general", "markdown": "已提交的订阅回答", "citation_ids": []}]}
            ),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        _make_mock_upstream(respond),
    )

    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client:
        nb_id = client.post(
            "/api/v1/notebooks", json={"title": "幂等回放课程"}, headers=WRITE_HEADERS
        ).json()["id"]
        conv_id = client.post(
            f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
        ).json()["id"]
        turns_url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

        # 1) Legacy offline hash compatibility
        assert compute_request_hash("问题", "free", []) == compute_request_hash(
            "问题", "free", [], provider="offline"
        )
        assert compute_request_hash("问题", "free", [], provider="offline") != compute_request_hash(
            "问题", "free", [], provider="responses"
        )

        offline_run = str(uuid.uuid4())
        r_off = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": offline_run,
                "question": "离线回放测试",
                "mode": "free",
                "selected_source_ids": [],
            },
        )
        assert r_off.status_code == 200
        off_completed = _parse_sse(r_off.text)[-1][1]

        # Replaying with explicit provider="offline" matches legacy hash
        r_off_replay = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": offline_run,
                "question": "离线回放测试",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "offline",
            },
        )
        assert r_off_replay.status_code == 200
        assert _parse_sse(r_off_replay.text) == [("completed", off_completed)]

        # Same run_id with different provider -> 409 run_conflict
        r_off_conflict = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": offline_run,
                "question": "离线回放测试",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "responses",
            },
        )
        assert r_off_conflict.status_code == 409
        assert r_off_conflict.json()["detail"]["code"] == "run_conflict"

        # 2) Commit a live responses turn
        live_run = str(uuid.uuid4())
        r_live = client.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": live_run,
                "question": "真实订阅回放测试",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "responses",
            },
        )
        assert r_live.status_code == 200
        live_completed = _parse_sse(r_live.text)[-1][1]
        assert live_completed["messages"][1]["content_json"]["provider"] == "responses"
        assert upstream_calls == 1

    # 3) Disable live channel, remove grant, restart app -> committed responses turn STILL replays!
    monkeypatch.delenv(WORKSPACE_RESPONSES_ENV, raising=False)
    monkeypatch.setattr(subscription, "grant", lambda: None)

    with TestClient(backend_app.app, base_url="http://127.0.0.1") as restarted:
        assert restarted.get("/api/v1/knowledge/provider").json()["responses_available"] is False
        r_live_replay = restarted.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": live_run,
                "question": "真实订阅回放测试",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "responses",
            },
        )
        assert r_live_replay.status_code == 200
        assert _parse_sse(r_live_replay.text) == [("completed", live_completed)]
        assert upstream_calls == 1

        # Same live_run with provider="offline" -> 409 run_conflict even when live is disabled
        r_live_conflict = restarted.post(
            turns_url,
            headers=WRITE_HEADERS,
            json={
                "run_id": live_run,
                "question": "真实订阅回放测试",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "offline",
            },
        )
        assert r_live_conflict.status_code == 409
        assert r_live_conflict.json()["detail"]["code"] == "run_conflict"


def test_wire_schema_matches_openai_strict_rules():
    for mode, cids in (
        ("sources_only", ["S1", "S2"]),
        ("mixed", ["S1"]),
        ("mixed", []),
        ("free", []),
    ):
        schema = build_responses_wire_schema(mode, cids)
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert schema["required"] == ["parts"]
        part_schema = schema["properties"]["parts"]["items"]
        assert part_schema["additionalProperties"] is False
        assert set(part_schema["required"]) == {"origin", "markdown", "citation_ids"}
        dumped = json.dumps(schema)
        for banned in ("minLength", "maxLength", "minItems", "maxItems", "$ref"):
            assert banned not in dumped
