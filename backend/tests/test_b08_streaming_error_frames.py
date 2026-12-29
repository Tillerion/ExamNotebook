"""B08 regression tests: abnormal streaming frames across all 4 protocols must never save partial text as completed."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import subscription
from backend.app import app
from backend.workspace.forge import llm_bridge
from backend.workspace.providers import adapters


def _sse_openai(chunks, finish_reason="stop", extra_lines=(), emit_done=True):
    lines = []
    for c in chunks:
        lines.append(f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n")
    for el in extra_lines:
        lines.append(el)
    if finish_reason is not None:
        lines.append(f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': finish_reason}]})}\n\n")
    if emit_done:
        lines.append("data: [DONE]\n\n")
    return "".join(lines)


def _sse_anthropic(chunks, stop_reason="end_turn", extra_events=(), emit_stop=True):
    lines = [
        f"data: {json.dumps({'type': 'message_start', 'message': {'usage': {'input_tokens': 10}}})}\n\n",
        f"data: {json.dumps({'type': 'ping'})}\n\n",
    ]
    for c in chunks:
        lines.append(f"data: {json.dumps({'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': c}})}\n\n")
    for ev in extra_events:
        lines.append(ev)
    if stop_reason is not None:
        lines.append(f"data: {json.dumps({'type': 'message_delta', 'delta': {'stop_reason': stop_reason}, 'usage': {'output_tokens': 5}})}\n\n")
    if emit_stop:
        lines.append(f"data: {json.dumps({'type': 'message_stop'})}\n\n")
    return "".join(lines)


def _sse_gemini(chunks, finish_reason="STOP", extra_events=()):
    lines = []
    for c in chunks:
        lines.append(f"data: {json.dumps({'candidates': [{'content': {'parts': [{'text': c}]}}]})}\n\n")
    for ev in extra_events:
        lines.append(ev)
    if finish_reason is not None:
        lines.append(f"data: {json.dumps({'candidates': [{'content': {'parts': []}, 'finishReason': finish_reason}]})}\n\n")
    return "".join(lines)


@pytest.fixture
def b08_env(monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)
    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"},
    ) as client:
        assert (
            Path(app.state.workspace.settings()["path"]).resolve()
            == Path(os.environ["EXAMNOTEBOOK_DATA_DIR"]).resolve()
        )
        nb = client.post("/api/v1/notebooks", json={"title": "B08 流式边界课程"}).json()["id"]
        oa = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "custom_openai",
                "name": "OA",
                "base_url": "http://127.0.0.1:18939/v1",
                "api_key": "synth-oa",
                "models": [{"id": "alpha", "display_name": "alpha", "enabled": True, "slots": ["chat", "reasoning"]}],
            },
        ).json()
        ant = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "anthropic",
                "name": "ANT",
                "base_url": "http://127.0.0.1:18939/ant",
                "api_key": "synth-ant",
                "models": [{"id": "claude-synth", "display_name": "claude-synth", "enabled": True, "slots": ["chat", "reasoning"]}],
            },
        ).json()
        gem = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "gemini",
                "name": "GEM",
                "base_url": "http://127.0.0.1:18939/gem",
                "api_key": "synth-gem",
                "models": [{"id": "gemini-synth", "display_name": "gemini-synth", "enabled": True, "slots": ["chat", "reasoning"]}],
            },
        ).json()
        client.put(
            "/api/v1/providers/slots",
            json={"slots": [{"slot": "chat_backup", "provider_id": None, "model_id": ""}]},
        ).raise_for_status()
        yield client, nb, {"oa": oa, "ant": ant, "gem": gem}


@pytest.mark.parametrize(
    "case_name,prov_key,model,stream_factory,expect_success,expected_code",
    [
        # 1. Error event followed by message_stop / [DONE] / STOP
        (
            "ant_error_then_message_stop",
            "ant",
            "claude-synth",
            lambda: _sse_anthropic(
                ["partial"],
                stop_reason=None,
                extra_events=[f"event: error\ndata: {json.dumps({'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'boom'}})}\n\n"],
            ),
            False,
            "provider_unavailable",
        ),
        (
            "oa_error_then_done",
            "oa",
            "alpha",
            lambda: _sse_openai(
                ["partial"],
                finish_reason=None,
                extra_lines=[f"event: error\ndata: {json.dumps({'error': {'message': 'boom'}})}\n\n"],
            ),
            False,
            "provider_unavailable",
        ),
        (
            "gem_error_then_stop",
            "gem",
            "gemini-synth",
            lambda: _sse_gemini(
                ["partial"],
                finish_reason="STOP",
                extra_events=[f"data: {json.dumps({'error': {'code': 500, 'message': 'internal'}})}\n\n"],
            ),
            False,
            "provider_unavailable",
        ),
        # 2. Corrupt JSON mid-stream or unexpected EOF
        (
            "oa_corrupt_json_mid",
            "oa",
            "alpha",
            lambda: _sse_openai(
                ["part1"],
                finish_reason="stop",
                extra_lines=["data: {corrupt_json_broken\n\n", f"data: {json.dumps({'choices': [{'delta': {'content': 'part2'}}]})}\n\n"],
            ),
            False,
            "provider_stream_interrupted",
        ),
        (
            "ant_corrupt_json_mid",
            "ant",
            "claude-synth",
            lambda: _sse_anthropic(
                ["part1"],
                stop_reason="end_turn",
                extra_events=["data: {corrupt_json\n\n", f"data: {json.dumps({'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': 'part2'}})}\n\n"],
            ),
            False,
            "provider_stream_interrupted",
        ),
        (
            "gem_corrupt_json_mid",
            "gem",
            "gemini-synth",
            lambda: _sse_gemini(
                ["part1"],
                finish_reason="STOP",
                extra_events=["data: {corrupt_json\n\n", f"data: {json.dumps({'candidates': [{'content': {'parts': [{'text': 'part2'}]}}]})}\n\n"],
            ),
            False,
            "provider_stream_interrupted",
        ),
        (
            "oa_unexpected_eof",
            "oa",
            "alpha",
            lambda: _sse_openai(["half"], finish_reason=None, emit_done=False),
            False,
            "provider_stream_interrupted",
        ),
        (
            "ant_unexpected_eof",
            "ant",
            "claude-synth",
            lambda: _sse_anthropic(["half"], stop_reason=None, emit_stop=False),
            False,
            "provider_stream_interrupted",
        ),
        # 3. Content filter / SAFETY / refusal
        (
            "oa_content_filter",
            "oa",
            "alpha",
            lambda: _sse_openai(["filtered_partial"], finish_reason="content_filter"),
            False,
            "provider_content_filtered",
        ),
        (
            "ant_refusal",
            "ant",
            "claude-synth",
            lambda: _sse_anthropic(["refused_partial"], stop_reason="refusal"),
            False,
            "provider_content_filtered",
        ),
        (
            "gem_safety",
            "gem",
            "gemini-synth",
            lambda: _sse_gemini(["safety_partial"], finish_reason="SAFETY"),
            False,
            "provider_content_filtered",
        ),
        # 4. Unexpected tool termination
        (
            "oa_tool_calls",
            "oa",
            "alpha",
            lambda: _sse_openai(["tool_partial"], finish_reason="tool_calls"),
            False,
            "provider_stream_interrupted",
        ),
        (
            "ant_tool_use",
            "ant",
            "claude-synth",
            lambda: _sse_anthropic(["tool_partial"], stop_reason="tool_use"),
            False,
            "provider_stream_interrupted",
        ),
        (
            "gem_malformed_function_call",
            "gem",
            "gemini-synth",
            lambda: _sse_gemini(["tool_partial"], finish_reason="MALFORMED_FUNCTION_CALL"),
            False,
            "provider_stream_interrupted",
        ),
        # 5. CRITICAL POSITIVE CONTROLS: normal streams with missing finish_reason/stop_reason + valid terminal frame
        (
            "oa_missing_finish_reason_with_done_is_valid",
            "oa",
            "alpha",
            lambda: ": keep-alive\n\n" + _sse_openai(["完整正文"], finish_reason=None, emit_done=True),
            True,
            None,
        ),
        (
            "ant_missing_stop_reason_with_message_stop_is_valid",
            "ant",
            "claude-synth",
            lambda: _sse_anthropic(["完整正文"], stop_reason=None, emit_stop=True),
            True,
            None,
        ),
        (
            "gem_normal_stop_is_valid",
            "gem",
            "gemini-synth",
            lambda: _sse_gemini(["完整正文"], finish_reason="STOP"),
            True,
            None,
        ),
        (
            "gem_missing_finish_reason_with_done_is_valid",
            "gem",
            "gemini-synth",
            lambda: _sse_gemini(["完整正文"], finish_reason=None, extra_events=["data: [DONE]\n\n"]),
            True,
            None,
        ),
        (
            "gem_unexpected_eof_without_done_rejected",
            "gem",
            "gemini-synth",
            lambda: _sse_gemini(["半截正文"], finish_reason=None),
            False,
            "provider_stream_interrupted",
        ),
    ],
)
def test_b08_hub_streaming_frame_matrix_chat_and_forge(
    b08_env, monkeypatch, case_name, prov_key, model, stream_factory, expect_success, expected_code
):
    client, nb, provs = b08_env
    prov = provs[prov_key]
    monkeypatch.setattr(
        adapters,
        "DEFAULT_HUB_TRANSPORT",
        httpx.MockTransport(
            lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, text=stream_factory())
        ),
    )

    # Chat path
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    r_chat = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": f"b08 chat {case_name}",
            "mode": "free",
            "provider": "hub",
            "provider_id": prov["id"],
            "model": model,
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": prov["recipient_revision"], "vision": None, "backup": None},
        },
    )
    msgs = client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json()
    if expect_success:
        assert "event: completed" in r_chat.text, r_chat.text
        assert len(msgs) == 2
    else:
        assert "event: error" in r_chat.text, r_chat.text
        assert "event: completed" not in r_chat.text
        if expected_code:
            assert expected_code in r_chat.text
        assert len(msgs) == 0

    # Forge report path
    before_feed = len(client.get(f"/api/v1/notebooks/{nb}/forge/feed").json())
    r_rep = client.post(
        f"/api/v1/notebooks/{nb}/forge/reports",
        json={
            "provider_kind": "hub",
            "provider_id": prov["id"],
            "model": model,
            "recipient_revision": prov["recipient_revision"],
            "allow_free_generation": True,
            "extra_prompt": f"b08 report {case_name}",
            "source_ids": [],
        },
    )
    after_feed = len(client.get(f"/api/v1/notebooks/{nb}/forge/feed").json())
    if expect_success:
        assert r_rep.status_code == 200
        assert after_feed - before_feed == 1
    else:
        assert r_rep.status_code >= 500
        assert after_feed - before_feed == 0


@pytest.mark.parametrize(
    "bad_mode,expected_kind",
    [
        ("event_error_then_completed", "sse_failed"),
        ("event_error_with_done", "sse_failed"),
        ("corrupt_json", None),
        ("content_filter_incomplete", "sse_incomplete"),
        ("unexpected_eof", "stream_disconnected"),
    ],
)
def test_b08_responses_protocol_abnormal_frames_rejected(monkeypatch, bad_mode, expected_kind):
    acc = {
        "sub": "alice",
        "client_id": "c1",
        "login_generation": "gen-b08",
        "access_token": "tok-b08",
        "expires_at": time.time() + 3600,
    }
    monkeypatch.setattr(subscription, "grant", lambda: acc)
    monkeypatch.setattr(subscription, "_profile", lambda: acc)

    completed_ev = json.dumps(
        {
            "type": "response.completed",
            "response": {
                "id": "r1",
                "model": "synth-sub",
                "status": "completed",
                "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "partial"}]}],
            },
        }
    )
    delta_ev = json.dumps({"type": "response.output_text.delta", "delta": "partial"})

    def upstream(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"models": [{"slug": "synth-sub", "visibility": "list"}]})
        if bad_mode == "event_error_then_completed":
            body = f"data: {delta_ev}\n\nevent: error\ndata: {json.dumps({'message': 'mid-stream fail'})}\n\ndata: {completed_ev}\n\n"
        elif bad_mode == "event_error_with_done":
            body = f"data: {delta_ev}\n\nevent: error\ndata: [DONE]\n\n"
        elif bad_mode == "corrupt_json":
            body = f"data: {delta_ev}\n\ndata: {{broken-json\n\ndata: {completed_ev}\n\n"
        elif bad_mode == "content_filter_incomplete":
            inc = json.dumps({"type": "response.incomplete", "response": {"incomplete_details": {"reason": "content_filter"}}})
            body = f"data: {delta_ev}\n\ndata: {inc}\n\n"
        else:
            body = f"data: {delta_ev}\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    with pytest.raises(subscription.Unavailable) as exc_info:
        with subscription.bind_request_login():
            asyncio.run(
                subscription.run_structured_response(
                    input_items=[{"role": "user", "content": "hi"}],
                    instructions="sys",
                    selected_model="synth-sub",
                    transport=httpx.MockTransport(upstream),
                )
            )
    if expected_kind is not None:
        assert exc_info.value.error_kind == expected_kind
