"""B05 regression tests: truncated auxiliary vision transcription must never silently feed half-stems to primary models."""

from __future__ import annotations

import io
import json
import os
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend import subscription
from backend.app import app
from backend.workspace.providers import adapters


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 120), color=(240, 240, 240)).save(buf, format="PNG")
    return buf.getvalue()


def _sse_openai(text: str, finish_reason: str = "stop") -> str:
    return (
        f"data: {json.dumps({'choices': [{'delta': {'content': text}}]})}\n\n"
        f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': finish_reason}]})}\n\n"
        "data: [DONE]\n\n"
    )


def _sse_anthropic(text: str, stop_reason: str = "end_turn") -> str:
    return (
        f"data: {json.dumps({'type': 'message_start', 'message': {'usage': {'input_tokens': 10}}})}\n\n"
        f"data: {json.dumps({'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': text}})}\n\n"
        f"data: {json.dumps({'type': 'message_delta', 'delta': {'stop_reason': stop_reason}, 'usage': {'output_tokens': 8}})}\n\n"
        f"data: {json.dumps({'type': 'message_stop'})}\n\n"
    )


def _sse_gemini(text: str, finish_reason: str = "STOP") -> str:
    return (
        f"data: {json.dumps({'candidates': [{'content': {'parts': [{'text': text}]}}]})}\n\n"
        f"data: {json.dumps({'candidates': [{'content': {'parts': []}, 'finishReason': finish_reason}]})}\n\n"
    )


@pytest.fixture
def b05_env(monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"},
    ) as client:
        assert (
            Path(app.state.workspace.settings()["path"]).resolve()
            == Path(os.environ["EXAMNOTEBOOK_DATA_DIR"]).resolve()
        )
        nb = client.post("/api/v1/notebooks", json={"title": "B05 看图课程"}).json()["id"]
        oa = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "custom_openai",
                "name": "LabOA",
                "base_url": "http://127.0.0.1:18939/v1",
                "api_key": "synth-oa",
                "models": [
                    {"id": "text-main", "display_name": "text-main", "enabled": True, "slots": ["chat"]},
                    {"id": "text-backup", "display_name": "text-backup", "enabled": True, "slots": ["chat"]},
                    {"id": "eye-oa", "display_name": "eye-oa", "enabled": True, "supports_vision": True, "slots": ["chat", "vision"]},
                ],
            },
        ).json()
        ant = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "anthropic",
                "name": "LabANT",
                "base_url": "http://127.0.0.1:18939/ant",
                "api_key": "synth-ant",
                "models": [
                    {"id": "eye-ant", "display_name": "eye-ant", "enabled": True, "supports_vision": True, "slots": ["chat", "vision"]},
                ],
            },
        ).json()
        gem = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "gemini",
                "name": "LabGEM",
                "base_url": "http://127.0.0.1:18939/gem",
                "api_key": "synth-gem",
                "models": [
                    {"id": "eye-gem", "display_name": "eye-gem", "enabled": True, "supports_vision": True, "slots": ["chat", "vision"]},
                ],
            },
        ).json()
        yield client, nb, oa, ant, gem


@pytest.mark.parametrize("proto", ["openai", "anthropic", "gemini"])
def test_b05_auxiliary_vision_truncation_blocks_primary_call_and_save(b05_env, monkeypatch, proto):
    client, nb, oa, ant, gem = b05_env
    vision_target = {
        "openai": (oa["id"], "eye-oa"),
        "anthropic": (ant["id"], "eye-ant"),
        "gemini": (gem["id"], "eye-gem"),
    }[proto]
    client.put(
        "/api/v1/providers/slots",
        json={
            "slots": [
                {"slot": "chat", "provider_id": oa["id"], "model_id": "text-main"},
                {"slot": "vision", "provider_id": vision_target[0], "model_id": vision_target[1]},
                {"slot": "chat_backup", "provider_id": None, "model_id": ""},
            ]
        },
    ).raise_for_status()

    calls: list[str] = []

    def receive(req: httpx.Request) -> httpx.Response:
        if "/gem/" in str(req.url):
            calls.append("eye-gem")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_gemini("HALF_STEM_GEM", "MAX_TOKENS"))
        body = json.loads(req.content)
        model = body.get("model", "")
        calls.append(model)
        if model == "eye-oa":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai("HALF_STEM_OA", "length"))
        if model == "eye-ant":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_anthropic("HALF_STEM_ANT", "max_tokens"))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai("MUST NOT BE CALLED"))

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    att_id = client.post(
        f"/api/v1/notebooks/{nb}/chat-attachments",
        data={"conversation_id": cid},
        files={"files": ("problem.png", _png_bytes(), "image/png")},
    ).json()[0]["id"]
    cap = client.get("/api/v1/knowledge/provider").json()

    resp = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我解这道图里的题",
            "mode": "free",
            "provider": "hub",
            "provider_id": oa["id"],
            "model": "text-main",
            "selected_source_ids": [],
            "attachment_ids": [att_id],
            "response_format": "v4",
            "recipients": {
                "primary": oa["recipient_revision"],
                "vision": cap["attachment_vision_helper"],
                "backup": cap["attachment_chat_backup"],
            },
        },
    )
    assert "event: error" in resp.text
    assert "vision_relay_truncated" in resp.text
    assert "event: completed" not in resp.text
    assert calls == [vision_target[1]]
    assert client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json() == []


def test_b05_controls_complete_relay_direct_multimodal_regenerate_and_failover(b05_env, monkeypatch):
    client, nb, oa, _ant, _gem = b05_env
    client.put(
        "/api/v1/providers/slots",
        json={
            "slots": [
                {"slot": "chat", "provider_id": oa["id"], "model_id": "text-main"},
                {"slot": "vision", "provider_id": oa["id"], "model_id": "eye-oa"},
                {"slot": "chat_backup", "provider_id": oa["id"], "model_id": "text-backup"},
            ]
        },
    ).raise_for_status()

    mode = {"vision_finish": "stop", "direct_finish": "length", "eye_status": 200}
    calls: list[str] = []

    def receive(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        model = body.get("model", "")
        calls.append(model)
        if model == "eye-oa":
            if mode["eye_status"] != 200:
                status = mode["eye_status"]
                mode["eye_status"] = 200
                return httpx.Response(status, json={"error": {"message": "rate limited"}})
            fr = mode["direct_finish"] if "直接解" in str(body) else mode["vision_finish"]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai("完整题干与解答", fr))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai("主模型完整解答", "stop"))

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    cap = client.get("/api/v1/knowledge/provider").json()

    # 1. Positive control: normal complete vision relay succeeds
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    att_id = client.post(
        f"/api/v1/notebooks/{nb}/chat-attachments",
        data={"conversation_id": cid},
        files={"files": ("ok.png", _png_bytes(), "image/png")},
    ).json()[0]["id"]
    r_ok = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "正常转写题",
            "mode": "free",
            "provider": "hub",
            "provider_id": oa["id"],
            "model": "text-main",
            "selected_source_ids": [],
            "attachment_ids": [att_id],
            "response_format": "v4",
            "recipients": {
                "primary": oa["recipient_revision"],
                "vision": cap["attachment_vision_helper"],
                "backup": cap["attachment_chat_backup"],
            },
        },
    )
    assert "event: completed" in r_ok.text
    assert calls == ["eye-oa", "text-main"]
    msgs = client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json()
    assert len(msgs) == 2

    # 2. Explicit regenerate when vision relay truncates -> primary NOT called, original message untouched
    calls.clear()
    mode["vision_finish"] = "length"
    r_regen = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/messages/{msgs[-1]['id']}/regenerate",
        json={
            "run_id": str(uuid.uuid4()),
            "style": "retry",
            "provider": "hub",
            "provider_id": oa["id"],
            "model": "text-main",
            "recipients": {
                "primary": oa["recipient_revision"],
                "vision": cap["attachment_vision_helper"],
                "backup": cap["attachment_chat_backup"],
            },
        },
    )
    assert "event: error" in r_regen.text
    assert "vision_relay_truncated" in r_regen.text
    assert calls == ["eye-oa"]
    assert client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json() == msgs

    # 3. Native multimodal direct vision truncation -> still saves V4 answer with truncated=True (zero regression)
    calls.clear()
    cid_direct = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    att_direct = client.post(
        f"/api/v1/notebooks/{nb}/chat-attachments",
        data={"conversation_id": cid_direct},
        files={"files": ("direct.png", _png_bytes(), "image/png")},
    ).json()[0]["id"]
    r_direct = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid_direct}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "直接解这道图题",
            "mode": "free",
            "provider": "hub",
            "provider_id": oa["id"],
            "model": "eye-oa",
            "selected_source_ids": [],
            "attachment_ids": [att_direct],
            "response_format": "v4",
            "recipients": {
                "primary": oa["recipient_revision"],
                "vision": cap["attachment_vision_helper"],
                "backup": cap["attachment_chat_backup"],
            },
        },
    )
    assert "event: completed" in r_direct.text
    direct_msgs = client.get(f"/api/v1/notebooks/{nb}/conversations/{cid_direct}/messages").json()
    assert len(direct_msgs) == 2
    assert direct_msgs[-1]["content_json"]["truncated"] is True
    assert direct_msgs[-1]["content_json"]["finish_reason"] == "length"

    # 4. Failover from vision primary (429) to text backup with truncated vision relay -> text-backup NOT called
    calls.clear()
    mode["eye_status"] = 429
    mode["vision_finish"] = "length"
    cid_fo = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    att_fo = client.post(
        f"/api/v1/notebooks/{nb}/chat-attachments",
        data={"conversation_id": cid_fo},
        files={"files": ("fo.png", _png_bytes(), "image/png")},
    ).json()[0]["id"]
    r_fo = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid_fo}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "备用转写截断测试",
            "mode": "free",
            "provider": "hub",
            "provider_id": oa["id"],
            "model": "eye-oa",
            "selected_source_ids": [],
            "attachment_ids": [att_fo],
            "response_format": "v4",
            "recipients": {
                "primary": oa["recipient_revision"],
                "vision": cap["attachment_vision_helper"],
                "backup": cap["attachment_chat_backup"],
            },
        },
    )
    assert "event: error" in r_fo.text
    assert "vision_relay_truncated" in r_fo.text
    assert "text-backup" not in calls
    assert client.get(f"/api/v1/notebooks/{nb}/conversations/{cid_fo}/messages").json() == []


def test_b05_subscription_vision_relay_truncation_blocks_primary(b05_env, monkeypatch):
    client, nb, oa, _ant, _gem = b05_env
    acc = {
        "sub": "alice",
        "client_id": "c1",
        "login_generation": "gen-b05",
        "access_token": "tok-b05",
        "expires_at": time.time() + 3600,
    }
    monkeypatch.setattr(subscription, "grant", lambda: acc)
    monkeypatch.setattr(subscription, "has_usable_grant", lambda _: True)
    monkeypatch.setattr(app.state.turn_service, "_responses_available_fn", lambda: True)

    async def truncated_sub(**kwargs):
        raise subscription.OutputTruncated(502, "订阅模型输出达到长度上限被截断")

    monkeypatch.setattr(subscription, "run_structured_response", truncated_sub)
    hub_hits: list[str] = []
    monkeypatch.setattr(
        adapters,
        "DEFAULT_HUB_TRANSPORT",
        httpx.MockTransport(
            lambda req: (
                hub_hits.append(json.loads(req.content).get("model", "")),
                httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai("no")),
            )[1]
        ),
    )

    client.put(
        "/api/v1/providers/slots",
        json={
            "slots": [
                {"slot": "chat", "provider_id": oa["id"], "model_id": "text-main"},
                {"slot": "vision", "provider_kind": "codex_siwc", "provider_id": None, "model_id": "sub-eye"},
                {"slot": "chat_backup", "provider_id": None, "model_id": ""},
            ]
        },
    ).raise_for_status()
    cap = client.get("/api/v1/knowledge/provider").json()
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    att_id = client.post(
        f"/api/v1/notebooks/{nb}/chat-attachments",
        data={"conversation_id": cid},
        files={"files": ("sub.png", _png_bytes(), "image/png")},
    ).json()[0]["id"]
    resp = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "订阅看图截断",
            "mode": "free",
            "provider": "hub",
            "provider_id": oa["id"],
            "model": "text-main",
            "selected_source_ids": [],
            "attachment_ids": [att_id],
            "response_format": "v4",
            "recipients": {
                "primary": oa["recipient_revision"],
                "vision": cap["attachment_vision_helper"],
                "backup": cap["attachment_chat_backup"],
            },
        },
    )
    assert "event: error" in resp.text
    assert "vision_relay_truncated" in resp.text
    assert hub_hits == []
    assert client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json() == []
