"""V2-4.8 regressions: native/unified reasoning tiers, generation params, backup failover,
9-image ephemeral chat attachments (direct vision + vision relay + save-to-sources),
and chat-to-mistake-book structured extraction with independent image lifecycle.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.app import app
from backend.workspace.db import WorkspaceManager
from backend.workspace.preferences import GenerationParams
from backend.workspace.providers.adapters import (
    HubCompletionResult,
    _parse_openrouter_or_openai_model_item,
    run_hub_completion,
)
from backend.workspace.providers.registry import (
    ProviderModelEntry,
    ProviderRuntimeConfig,
    infer_reasoning_efforts,
)

WRITE = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}


def _shown_recipients(client, primary_id):
    cap = client.get("/api/v1/knowledge/provider").json()
    providers = client.get("/api/v1/providers").json()["providers"]
    revision = next(item["recipient_revision"] for item in providers if item["id"] == primary_id)
    return dict(primary=revision, backup=cap["attachment_chat_backup"], vision=cap["attachment_vision_helper"])




def _make_png_bytes(label: str = "Q1", size: tuple[int, int] = (240, 120)) -> bytes:
    img = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, size[0] - 10, size[1] - 10], outline=(30, 64, 175), width=2)
    draw.text((24, 42), label, fill=(15, 23, 42))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    ev = ""
    for line in raw.splitlines():
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:") and ev:
            events.append((ev, json.loads(line[5:].strip())))
            ev = ""
    return events


@pytest.fixture()
def v248_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, app.state.workspace


def test_reasoning_tiers_native_vs_unified_and_siliconflow_detection():
    # 1. OpenRouter keeps native effort tiers
    or_entry = _parse_openrouter_or_openai_model_item(
        {"id": "openai/gpt-5", "name": "GPT-5", "supported_parameters": ["reasoning"]},
        preset_id="openrouter",
    )
    assert or_entry.supports_reasoning is True
    assert or_entry.reasoning_efforts == ["off", "minimal", "low", "medium", "high"]

    # 2. SiliconFlow recognizes modern thinking models even without supported_parameters
    for mid in ("Qwen/Qwen3-32B", "deepseek-ai/DeepSeek-V3.2", "deepseek-ai/DeepSeek-R1", "THUDM/GLM-4.5"):
        sf_entry = _parse_openrouter_or_openai_model_item({"id": mid, "name": mid}, preset_id="siliconflow")
        assert sf_entry.supports_reasoning is True, f"{mid} should be recognized as reasoning-capable"
        assert sf_entry.reasoning_efforts == ["off", "medium", "high"]

    # 3. Direct DeepSeek / Zhipu keep clean binary toggle
    ds_entry = ProviderModelEntry(id="deepseek-chat", display_name="DeepSeek", supports_reasoning=True)
    effs, _ = infer_reasoning_efforts(ds_entry, "deepseek")
    assert effs == ["off", "on"]


def test_generation_params_forwarding_protocol_guards_and_400_fallback():
    captured_bodies: list[dict[str, Any]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        # First call with top_k returns 400 to test graceful stripping & retry
        if "top_k" in body:
            return httpx.Response(400, json={"error": {"message": "unsupported top_k"}})
        sse = (
            'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    transport = httpx.MockTransport(_mock_handler)
    sf_cfg = ProviderRuntimeConfig(
        id="sf-1",
        preset_id="siliconflow",
        name="硅基流动",
        protocol="openai_compat",
        base_url="https://api.siliconflow.cn/v1",
        api_key="sk-test",
        enabled=True,
    )
    res = asyncio.run(
        run_hub_completion(
            sf_cfg,
            model="Qwen/Qwen3-32B",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="medium",
            generation_params={"temperature": 0.25, "top_p": 0.9, "top_k": 40, "max_tokens": 2048},
            transport=transport,
        )
    )
    assert res.output_text == "OK"
    assert len(captured_bodies) == 2
    assert captured_bodies[0]["top_k"] == 40
    assert captured_bodies[0]["temperature"] == 0.25
    assert captured_bodies[0]["enable_thinking"] is True
    assert captured_bodies[0]["thinking_budget"] == 6144
    # Second retry cleanly stripped sampling params while keeping reasoning
    assert "top_k" not in captured_bodies[1]
    assert "temperature" not in captured_bodies[1]

    # OpenAI reasoning models (gpt-5 / o3) omit temperature & top_k automatically
    captured_bodies.clear()
    oai_cfg = ProviderRuntimeConfig(
        id="oai-1",
        preset_id="openai",
        name="OpenAI",
        protocol="openai_compat",
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
        enabled=True,
    )
    asyncio.run(
        run_hub_completion(
            oai_cfg,
            model="gpt-5",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="high",
            generation_params={"temperature": 0.3, "top_k": 32, "max_tokens": 1024},
            transport=transport,
        )
    )
    assert len(captured_bodies) == 1
    assert "temperature" not in captured_bodies[0]
    assert "top_k" not in captured_bodies[0]
    assert captured_bodies[0]["max_completion_tokens"] == 1024
    assert captured_bodies[0]["reasoning_effort"] == "high"


def test_course_sharing_defaults_and_is_independent_of_style_overrides(v248_client):
    client, _ = v248_client

    def course(title):
        nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": title}).json()
        return f"/api/v1/notebooks/{nb['id']}/learning-settings"

    a, b = course("甲"), course("乙")
    old = client.get(a).json()["override"]
    assert client.get(a).json()["effective"]["share_across_providers"] is True
    assert client.put(a + "/sharing", headers=WRITE, json={"share_across_providers": "false"}).status_code == 422
    changed = client.put(a + "/sharing", headers=WRITE, json={"share_across_providers": False}).json()
    assert not changed["effective"]["share_across_providers"] and not changed["override"]["enabled"]
    assert client.get(b).json()["effective"]["share_across_providers"] is True
    for payload in [old, {"enabled": True, "memory_enabled": False}]:
        assert client.put(a, headers=WRITE, json=payload).json()["effective"]["share_across_providers"] is False
    assert client.delete(a, headers=WRITE).json()["effective"]["share_across_providers"] is False


@pytest.mark.parametrize("route", [
    "same", "switch", "other_conversation", "fallback", "legacy", "deleted",
    "shared_switch", "shared_recall", "shared_backup", "shared_deleted", "shared_compact",
    "disable_after_sharing", "shared_legacy", "shared_off", "shared_branch", "shared_old_stamp", "shared_restored",
])
def test_course_review_memory_respects_origin_platform_and_backup(v248_client, monkeypatch, route):
    client, manager = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "合格率"}).json()
    base = f"/api/v1/notebooks/{nb['id']}"
    model = "deepseek-flash"

    def create_platform(name):
        res = client.post("/api/v1/providers", headers=WRITE, json={
            "preset_id": "deepseek", "name": name, "api_key": f"fixture-{name}",
            "models": [{"id": model, "display_name": "Flash", "enabled": True}],
        })
        assert res.is_success
        return res.json()["id"]

    monkeypatch.setattr("backend.workspace.learning_profile.build_course_memory_prompt_context",
                        lambda *args, **kwargs: ("学情 PROFILE721", []))
    a, b = create_platform("甲"), create_platform("乙")
    assert a != b
    if not route.startswith("shared") and route != "disable_after_sharing":
        assert client.put(base + "/learning-settings/sharing", headers=WRITE,
                          json={"share_across_providers": False}).is_success
    if route == "shared_off":
        assert client.put(base + "/learning-settings", headers=WRITE,
                          json={"enabled": True, "memory_enabled": False}).is_success
    if route in ("fallback", "shared_backup"):
        res = client.put("/api/v1/providers/slots", headers=WRITE, json={"slots": [
            {"slot": "chat", "provider_id": a, "model_id": model},
            {"slot": "chat_backup", "provider_id": b, "model_id": model},
        ]})
        assert res.is_success

    calls = []

    async def respond(cfg, *, user_prompt, on_text_delta, **kwargs):
        calls.append((cfg.id, user_prompt, json.dumps(kwargs["history_messages"])))
        if route in ("fallback", "shared_backup") and len(calls) == 2:
            from backend.workspace.common import WorkspaceError
            raise WorkspaceError(429, "provider_rate_limited", "合成限流")
        text = "项目代号 PX749，合格数 72，总数 100，合格率 72%。" if len(calls) == 1 else (
            "项目代号 ZZ987，合格数 32，总数 100，合格率 32%。" if route == "shared_branch" else "完成"
        )
        on_text_delta(text)
        return HubCompletionResult(provider_id=cfg.id, provider_name=cfg.name, model=model,
                                   output_text=text, elapsed_ms=10, input_tokens=10, output_tokens=10)

    monkeypatch.setattr("backend.workspace.providers.adapters.run_hub_completion", respond)

    def new_chat(title):
        return client.post(base + "/conversations", headers=WRITE, json={"title": title}).json()["id"]

    def ask(chat, platform, question):
        res = client.post(f"{base}/conversations/{chat}/turns", headers=WRITE, json={
            "run_id": str(uuid.uuid4()), "question": question, "mode": "free", "selected_source_ids": [],
            "provider": "hub", "provider_id": platform, "model": model, "response_format": "v4",
            "recipients": _shown_recipients(client, platform),
        })
        frames = _parse_sse(res.text)
        assert frames[-1][0] == "completed", frames[-1]
        return frames[-1][1]["messages"][1]

    chat = new_chat("起始")
    source = ask(chat, a, "合成项目代号 PX749。合格数 72，总数 100，回答项目代号和合格率。")
    if route == "shared_off":
        ask(new_chat("复习"), b, "总数不变，又有 9 个合格，按上轮数据回答项目代号和新合格率，不要解释。")
        assert "PX749" not in str(calls[-1])
        return
    # A short response or querying before the background write misses this second path.
    for _ in range(100):
        if client.get(base + "/memories").json():
            break
        time.sleep(0.03)
    memories = client.get(base + "/memories").json()
    assert len(memories) == 1 and "PX749" in memories[0]["question"]
    assert "shared_context_hash" not in source["content_json"]
    if route == "shared_old_stamp":
        with manager.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE messages SET content_json=json_remove(content_json, '$.shared_context_hash') "
                         "WHERE id=?", (source["id"],))
    if route == "shared_restored":
        for value in (False, True):
            assert client.put(base + "/learning-settings/sharing", headers=WRITE,
                              json={"share_across_providers": value}).is_success
        assert client.get(base + "/memories").json() == memories
    if route == "shared_branch":
        future = "合成项目代号 ZZ987。合格数 32，总数 100，回答项目代号和合格率。"
        ask(chat, a, future)
        for _ in range(100):
            if len(client.get(base + "/memories").json()) == 2:
                break
            time.sleep(0.03)
        assert any("ZZ987" in m["question"] for m in client.get(base + "/memories").json())
        branch = client.post(f"{base}/conversations/{chat}/branch", headers=WRITE,
                             json={"message_id": source["id"], "title": "分支"})
        assert branch.is_success, branch.text
        ask(branch.json()["id"], b, "合成项目代号。合格数，总数 100，回答项目代号和合格率。")
        assert "PX749" in calls[-1][2]
        assert "ZZ987" not in str(calls[-1])
        return
    if route == "disable_after_sharing":
        assert client.put(base + "/learning-settings/sharing", headers=WRITE,
                          json={"share_across_providers": False}).is_success
    if route == "shared_compact":
        res = client.post(f"{base}/conversations/{chat}/compact", headers=WRITE, json={"keep_recent_turns": 0})
        assert res.is_success
    if route in ("legacy", "shared_legacy"):
        with manager.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE messages SET content_json=? WHERE id=?",
                         (json.dumps(source["content_json"]), source["id"]))
    if route in ("deleted", "shared_deleted"):
        assert client.delete(f"{base}/conversations/{chat}", headers=WRITE).is_success
    target = a if route in ("same", "fallback", "shared_backup", "legacy", "deleted") else b
    same_chat = route in ("switch", "shared_switch", "shared_compact", "disable_after_sharing")
    ask(chat if same_chat else new_chat("复习"), target,
        "总数不变，又有 9 个合格，按上轮数据回答项目代号和新合格率，不要解释。")
    assert [c[0] for c in calls] == ([a, a, b] if route in ("fallback", "shared_backup") else [a, target])
    assert ("PROFILE721" in calls[-1][1]) == route.startswith("shared")
    if route in ("shared_switch", "shared_compact"):
        assert "PX749" in calls[-1][2] and "PX749" not in calls[-1][1]
        return
    if route in ("shared_recall", "shared_backup", "shared_old_stamp", "shared_restored"):
        assert "PX749" in calls[-1][1] and calls[-1][2] == "[]"
        return
    if route in ("same", "fallback"):
        assert "PX749" in calls[1][1]
    if route != "same":
        assert "PX749" not in calls[-1][1]
        assert "PX749" not in calls[-1][2]


def test_backup_model_auto_failover_and_notice_persistence(
    v248_client: tuple[TestClient, WorkspaceManager], monkeypatch: pytest.MonkeyPatch
):
    client, _mgr = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "数据库"}).json()
    conv = client.post(f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "主备测试"}).json()

    p1 = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "zhipu",
            "name": "主模型智谱",
            "api_key": "sk-p1",
            "models": [{"id": "glm-5.3-flashx", "display_name": "GLM", "enabled": True}],
        },
    ).json()
    p2 = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "deepseek",
            "name": "备用DeepSeek",
            "api_key": "sk-p2",
            "models": [{"id": "deepseek-chat", "display_name": "DeepSeek", "enabled": True}],
        },
    ).json()
    slot_res = client.put(
        "/api/v1/providers/slots",
        headers=WRITE,
        json={
            "slots": [
                {"slot": "chat", "provider_id": p1["id"], "model_id": "glm-5.3-flashx"},
                {"slot": "chat_backup", "provider_id": p2["id"], "model_id": "deepseek-chat"},
            ]
        },
    )
    assert slot_res.status_code == 200

    calls: list[tuple[str, str]] = []

    async def _fake_run_hub(cfg, *, model, on_text_delta=None, **kwargs):
        calls.append((cfg.id, model))
        if cfg.id == p1["id"]:
            from backend.workspace.common import WorkspaceError
            raise WorkspaceError(429, "provider_rate_limited", "触发限流")
        text = "已由备用模型顺利完成解答。"
        if on_text_delta:
            on_text_delta(text)
        return HubCompletionResult(
            provider_id=cfg.id,
            provider_name=cfg.name,
            model=model,
            output_text=text,
            elapsed_ms=120,
            input_tokens=10,
            output_tokens=20,
        )

    monkeypatch.setattr("backend.workspace.providers.adapters.run_hub_completion", _fake_run_hub)

    resp = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "什么是主键？",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": p1["id"],
            "recipients": _shown_recipients(client, p1["id"]),
            "model": "glm-5.3-flashx",
            "response_format": "v4",
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    completed = [d for ev, d in events if ev == "completed"]
    assert len(completed) == 1, f"events={events}"
    assert calls == [(p1["id"], "glm-5.3-flashx"), (p2["id"], "deepseek-chat")]

    asst_msg = completed[0]["messages"][1]
    assert asst_msg["content_json"]["model"] == "deepseek-chat"
    assert "备用DeepSeek" in (asst_msg["content_json"].get("failover_notice") or "")
    assert "限流" in (asst_msg["content_json"].get("failover_notice") or "")


@pytest.mark.parametrize("backup_path", ["direct", "transcribed", "missing_transcription"])
def test_image_turn_failover_requires_equivalent_input(v248_client, monkeypatch, backup_path):
    from backend.workspace.common import WorkspaceError

    client, _ = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "合成图像测试"}).json()
    conv = client.post(f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE,
                       json={"title": "图片问答回归"}).json()
    url = f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}"

    def add_provider(name, model, vision):
        response = client.post("/api/v1/providers", headers=WRITE, json={
            "preset_id": "zhipu", "name": name, "api_key": "synthetic-only",
            "models": [{"id": model, "display_name": name, "enabled": True, "supports_vision": vision}],
        })
        assert response.status_code == 201
        return response.json()["id"]

    primary = add_provider("测试主模型", "fixture-primary", True)
    backup = add_provider("测试备用模型", "fixture-backup", backup_path == "direct")
    relay = add_provider("测试转写模型", "fixture-relay", True)
    slots = client.put("/api/v1/providers/slots", headers=WRITE, json={"slots": [
        {"slot": "chat", "provider_id": primary, "model_id": "fixture-primary"},
        {"slot": "chat_backup", "provider_id": backup, "model_id": "fixture-backup"},
        {"slot": "vision", "provider_id": relay, "model_id": "fixture-relay"},
    ]})
    assert slots.status_code == 200
    upload = client.post(f"/api/v1/notebooks/{nb['id']}/chat-attachments", headers=WRITE,
                         files=[("files", ("synthetic.png", _make_png_bytes("TEST"), "image/png"))],
                         data={"conversation_id": conv["id"]})
    assert upload.status_code == 201

    calls = []
    transcription_marker = "SYNTHETIC_TRANSCRIPTION"

    async def respond(cfg, *, model, user_prompt, visual_attachments=(), **kwargs):
        calls.append((cfg.id, len(visual_attachments), transcription_marker in user_prompt))
        if cfg.id == primary or (cfg.id == relay and backup_path == "missing_transcription"):
            raise WorkspaceError(429, "provider_rate_limited", "synthetic rate limit")
        return HubCompletionResult(
            provider_id=cfg.id, provider_name=cfg.name, model=model,
            output_text=transcription_marker if cfg.id == relay else "合成完整回答。",
            elapsed_ms=1, input_tokens=1, output_tokens=1,
        )

    monkeypatch.setattr("backend.workspace.providers.adapters.run_hub_completion", respond)
    result = client.post(f"{url}/turns", headers=WRITE, json={
        "run_id": str(uuid.uuid4()), "question": "请回答图片里的合成题目。",
        "mode": "free", "selected_source_ids": [], "provider": "hub", "provider_id": primary,
        "recipients": _shown_recipients(client, primary),
        "model": "fixture-primary", "response_format": "v4",
        "attachment_ids": [upload.json()[0]["id"]],
    })
    assert result.status_code == 200
    events = _parse_sse(result.text)
    history = client.get(f"{url}/messages").json()
    if backup_path == "missing_transcription":
        assert events[-1][0] == "error"
        assert events[-1][1]["code"] == "vision_relay_failed"
        assert events[-1][1]["retryable"] is True
        assert history == []
        assert calls == [(primary, 1, False), (relay, 1, False)]
    else:
        assert events[-1][0] == "completed"
        assert len(history) == 2
        assert calls == (
            [(primary, 1, False), (backup, 1, False)] if backup_path == "direct"
            else [(primary, 1, False), (relay, 1, False), (backup, 0, True)]
        )


@pytest.mark.parametrize("explicit_helper", [True, False])
def test_chat_attachments_9_images_vision_relay_archive_and_mistake_import(
    v248_client: tuple[TestClient, WorkspaceManager], monkeypatch: pytest.MonkeyPatch, explicit_helper: bool,
):
    client, _mgr = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "高等数学"}).json()
    conv = client.post(f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "拍题问AI"}).json()

    # Configure text-only primary (DeepSeek) + vision helper (Zhipu Vision)
    ds = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "deepseek",
            "name": "DeepSeek文本",
            "api_key": "sk-ds",
            "models": [{"id": "deepseek-chat", "display_name": "DeepSeek Chat", "enabled": True, "supports_vision": False}],
        },
    ).json()
    vis = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "zhipu",
            "name": "智谱视觉",
            "api_key": "sk-vis",
            "models": [
                {
                    "id": "glm-4.6v",
                    "display_name": "GLM-4.6V",
                    "enabled": True,
                    "supports_vision": True,
                    "input_modalities": ["text", "image"],
                    "slots": ["chat", "vision"],
                }
            ],
        },
    ).json()
    slots = [{"slot": "chat", "provider_id": ds["id"], "model_id": "deepseek-chat"}]
    if explicit_helper:
        slots.append({"slot": "vision", "provider_id": vis["id"], "model_id": "glm-4.6v"})
    configured = client.put("/api/v1/providers/slots", headers=WRITE, json={"slots": slots})
    assert configured.status_code == 200, configured.text

    capability = client.get("/api/v1/knowledge/provider")
    assert capability.status_code == 200, capability.text
    assert capability.json()["attachment_vision_helper"] == {
        "provider_name": "智谱视觉", "model": "glm-4.6v", "revision": vis["recipient_revision"],
    }
    assert capability.json()["attachment_chat_backup"] is None
    assert "sk-vis" not in capability.text

    # 1. Upload 10 images to verify 9-image per-turn limit & ZERO pollution of Course Sources
    uploaded_ids: list[str] = []
    for idx in range(10):
        up = client.post(
            f"/api/v1/notebooks/{nb['id']}/chat-attachments",
            headers=WRITE,
            files=[("files", (f"q_{idx + 1}.png", _make_png_bytes(f"Q{idx + 1}"), "image/png"))],
            data={"conversation_id": conv["id"]},
        )
        assert up.status_code == 201, up.text
        uploaded_ids.append(up.json()[0]["id"])

    # Course Sources MUST remain empty!
    assert client.get(f"/api/v1/notebooks/{nb['id']}/sources").json() == []

    # 10 images in one turn must be rejected cleanly with 413
    too_many = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我解这 10 张图",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": ds["id"],
            "model": "deepseek-chat",
            "response_format": "v4",
            "recipients": _shown_recipients(client, ds["id"]),
            "attachment_ids": uploaded_ids,
        },
    )
    assert too_many.status_code == 413

    # 2. Text-only primary (DeepSeek) + 2 images -> auto Vision Relay via GLM-4.6V!
    hub_trace: list[dict[str, Any]] = []

    async def _fake_hub(cfg, *, model, user_prompt="", visual_attachments=(), on_text_delta=None, **kwargs):
        hub_trace.append(
            {
                "provider_id": cfg.id,
                "model": model,
                "visual_count": len(visual_attachments),
                "prompt": user_prompt,
            }
        )
        if cfg.id == vis["id"] and "转写" in user_prompt:
            return HubCompletionResult(
                provider_id=cfg.id,
                provider_name=cfg.name,
                model=model,
                output_text="题目：求极限 $\\lim_{x\\to 0} \\frac{e^x - 1 - x}{x^2}$。",
                elapsed_ms=80,
                input_tokens=10,
                output_tokens=20,
            )
        if "错题本" in kwargs.get("instructions", ""):
            payload = {
                "questions": [
                    {
                        "question_type": "fill_blank",
                        "stem": "求极限 $\\lim_{x\\to 0} \\frac{e^x - 1 - x}{x^2}$。",
                        "options": [],
                        "answer": "$\\frac{1}{2}$",
                        "explanation": "由泰勒展开 $e^x = 1 + x + \\frac{x^2}{2} + o(x^2)$，代入得原式 $= \\frac{1}{2}$。",
                        "hint": "二阶分母需要展开到 $x^2$ 项",
                        "knowledge_point": "泰勒展开求极限",
                        "difficulty": "medium",
                        "tags": ["极限", "泰勒展开"],
                        "reasons": ["公式误用"],
                        "has_essential_figure": True,
                    }
                ]
            }
            return HubCompletionResult(
                provider_id=cfg.id,
                provider_name=cfg.name,
                model=model,
                output_text=json.dumps(payload, ensure_ascii=False),
                elapsed_ms=90,
                input_tokens=10,
                output_tokens=20,
            )
        ans = "用泰勒展开可得答案为 $\\frac{1}{2}$。"
        if on_text_delta:
            on_text_delta(ans)
        return HubCompletionResult(
            provider_id=cfg.id,
            provider_name=cfg.name,
            model=model,
            output_text=ans,
            elapsed_ms=100,
            input_tokens=10,
            output_tokens=20,
        )

    monkeypatch.setattr("backend.workspace.providers.adapters.run_hub_completion", _fake_hub)

    turn_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我解这两张题目图片",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": ds["id"],
            "recipients": _shown_recipients(client, ds["id"]),
            "model": "deepseek-chat",
            "response_format": "v4",
            "attachment_ids": uploaded_ids[:2],
        },
    )
    assert turn_res.status_code == 200
    events = _parse_sse(turn_res.text)
    completed = [d for ev, d in events if ev == "completed"]
    assert len(completed) == 1, f"events={events}"
    user_msg, asst_msg = completed[0]["messages"]
    assert len(user_msg["attachments"]) == 2
    pending = f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/pending-attachments"
    assert client.get(pending, params={"ids": uploaded_ids[:2]}).json() == []
    assert "glm-4.6v" in (asst_msg["content_json"].get("vision_relay_notice") or "").lower()
    # Verify Vision Relay received 2 raw images, while text-only DeepSeek received 0 raw images + transcribed text
    assert hub_trace[0]["provider_id"] == vis["id"] and hub_trace[0]["visual_count"] == 2
    assert hub_trace[1]["provider_id"] == ds["id"] and hub_trace[1]["visual_count"] == 0
    assert "e^x - 1 - x" in hub_trace[1]["prompt"]

    # 2b. Regression: Vision Relay MUST also work in sources_only mode with 0 course sources (no false insufficient-evidence short-circuit!)
    turn_so = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "仅看这两张图解答",
            "mode": "sources_only",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": ds["id"],
            "recipients": _shown_recipients(client, ds["id"]),
            "model": "deepseek-chat",
            "response_format": "v4",
            "attachment_ids": uploaded_ids[2:3],
        },
    )
    assert turn_so.status_code == 200
    so_completed = [d for ev, d in _parse_sse(turn_so.text) if ev == "completed"]
    assert len(so_completed) == 1
    _, so_asst = so_completed[0]["messages"]
    assert "没有找到足够依据" not in (so_asst["content_json"].get("raw_text") or "")
    assert "泰勒展开" in (so_asst["content_json"].get("raw_text") or "")
    assert "glm-4.6v" in (so_asst["content_json"].get("vision_relay_notice") or "").lower()

    # Reload history preserves attachments & thumbnail URL works
    hist = client.get(f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages").json()
    assert len(hist[0]["attachments"]) == 2
    thumb_resp = client.get(hist[0]["attachments"][0]["preview_url"])
    assert thumb_resp.status_code == 200 and thumb_resp.headers["content-type"] == "image/png"

    # 3. One-click archive to Course Sources
    arch = client.post(
        f"/api/v1/notebooks/{nb['id']}/chat-attachments/{uploaded_ids[0]}/save-to-sources",
        headers=WRITE,
    )
    assert arch.status_code == 200
    assert arch.json()["already_saved"] is False
    sources_after = client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
    assert len(sources_after) == 1

    # 4. Extract structured Mistake Book draft from turn + save as mistake & good + independent image lifecycle
    ext = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/mistakes/extract-from-turn",
        headers=WRITE,
        json={
            "conversation_id": conv["id"],
            "user_message_id": user_msg["id"],
            "assistant_message_id": asst_msg["id"],
        },
    )
    assert ext.status_code == 200, ext.text
    ext_body = ext.json()
    assert len(ext_body["drafts"]) == 1
    draft = ext_body["drafts"][0]
    assert draft["difficulty"] == "L3"  # normalized from "medium"
    assert draft["knowledge_point"] == "泰勒展开求极限"

    save_item = {k: v for k, v in draft.items() if k != "has_essential_figure"}
    saved = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/mistakes/save-from-chat",
        headers=WRITE,
        json={
            "items": [{**save_item, "user_note": "注意高阶项", "keep_images": True}],
            "save_as": "good",
            "source_attachment_ids": uploaded_ids[:2],
        },
    )
    assert saved.status_code == 201, saved.text
    saved_body = saved.json()
    assert saved_body["added"] == 1
    mistake = saved_body["items"][0]
    assert mistake["saved_as_good"] is True
    assert mistake["wrong_count"] == 0
    assert len(mistake["images"]) == 2
    img_url = mistake["images"][0]["url"]

    # Deleting the original chat conversation MUST NOT break the saved Mistake Book image!
    del_conv = client.delete(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}",
        headers=WRITE,
    )
    assert del_conv.status_code == 200
    mistake_img = client.get(img_url)
    assert mistake_img.status_code == 200
    assert mistake_img.headers["content-type"] == "image/png"


def test_save_chat_turn_to_note_with_independent_images_and_docs(v248_client) -> None:
    """Save-to-note includes Q+A, copies images into independent note_assets, embeds short docs & archives long docs."""
    client, _ = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "笔记独立配图与文档测试"}).json()

    img_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/chat-attachments",
        headers=WRITE,
        files=[("files", ("problem_photo.png", _make_png_bytes("Q1", (160, 100)), "image/png"))],
    )
    assert img_res.status_code == 201, img_res.text
    img_id = img_res.json()[0]["id"]

    short_py = b"def fib(n):\n    return n if n < 2 else fib(n - 1) + fib(n - 2)\n"
    short_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/chat-attachments",
        headers=WRITE,
        files=[("files", ("fib.py", short_py, "text/x-python"))],
    )
    assert short_res.status_code == 201, short_res.text
    short_id = short_res.json()[0]["id"]

    long_txt = ("这是课程长篇补充材料段落，用来测试超过1500字时的摘要与归档逻辑。" * 80).encode("utf-8")
    long_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/chat-attachments",
        headers=WRITE,
        files=[("files", ("long_handout.txt", long_txt, "text/plain"))],
    )
    assert long_res.status_code == 201, long_res.text
    long_id = long_res.json()[0]["id"]

    save_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes/from-chat-turn",
        headers=WRITE,
        json={
            "mode": "create",
            "title": "递归与真题复盘",
            "user_question": "请结合这张图和代码解释时间复杂度",
            "answer_markdown": "递归版斐波那契的时间复杂度为 $O(2^n)$。",
            "include_question": True,
            "include_images": True,
            "archive_long_docs": True,
            "attachment_ids": [img_id, short_id, long_id],
        },
    )
    assert save_res.status_code == 201, save_res.text
    body = save_res.json()
    assert body["copied_images"] == 1
    assert body["archived_sources"] == 1
    md = body["note"]["markdown"]
    assert "## 问：请结合这张图和代码解释时间复杂度" in md
    assert "### 解答与笔记" in md
    assert "```python" in md and "def fib(n):" in md
    assert "sn-source://" in md and "已归档至补充资料" in md

    import re as _re
    m = _re.search(r"\(/api/v1/notebooks/[^)]+/note-assets/[^)]+/content\)", md)
    assert m is not None, f"missing note-asset image URL in markdown: {md}"
    note_img_url = m.group(0)[1:-1]

    # Deleting the temporary chat image MUST NOT break the Note's independent image copy!
    del_att = client.delete(
        f"/api/v1/notebooks/{nb['id']}/chat-attachments/{img_id}",
        headers=WRITE,
    )
    assert del_att.status_code == 200
    fetched = client.get(note_img_url)
    assert fetched.status_code == 200
    assert fetched.headers["content-type"] == "image/png"


def test_save_multi_turn_notes_obsidian_export_and_shape_annotations(v248_client):
    """V2-4.11: Multi-turn note save, Obsidian/Standard .md & .zip export with custom /附件 folder, and shape annotations."""
    import base64 as _b64
    import io as _io
    import zipfile as _zf

    client, _ = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "数据库系统"}).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations",
        headers=WRITE,
        json={"title": "完整性约束专题讨论"},
    ).json()

    # Upload 1 course source (for annotation + citation test)
    src_up = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={"file": ("第5章 数据库完整性.md", "# 实体完整性\n主码非空。\n".encode("utf-8"), "text/markdown")},
    )
    assert src_up.status_code == 201
    src = src_up.json()

    # Upload 1 temporary chat PNG image
    png_bytes = _make_png_bytes("ER Diagram")
    img_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/chat-attachments",
        headers=WRITE,
        files=[("files", ("er_diagram.png", png_bytes, "image/png"))],
    )
    assert img_res.status_code == 201
    img_id = img_res.json()[0]["id"]

    # 1. Multi-turn save to note (/notes/from-chat-turns)
    multi_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes/from-chat-turns",
        headers=WRITE,
        json={
            "mode": "create",
            "title": "完整性多轮总结",
            "include_question": True,
            "include_images": True,
            "archive_long_docs": False,
            "include_toc": True,
            "turns": [
                {
                    "user_question": "实体完整性是什么意思？",
                    "answer_markdown": "主属性不能取空值。",
                    "attachment_ids": [img_id],
                    "citations": [{"source_id": src["id"], "filename": "第5章 数据库完整性.md"}],
                },
                {
                    "user_question": "参照完整性呢？",
                    "answer_markdown": "外码要么为空，要么等于被参照关系的主码。",
                    "citations": [{"source_id": src["id"], "filename": "第5章 数据库完整性.md"}],
                },
            ],
        },
    )
    assert multi_res.status_code == 201, multi_res.text
    multi_body = multi_res.json()
    assert multi_body["copied_images"] == 1
    multi_md = multi_body["note"]["markdown"]
    assert "## 问答目录" in multi_md
    assert "## 第 1 轮 · 问：实体完整性是什么意思？" in multi_md
    assert "## 第 2 轮 · 问：参照完整性呢？" in multi_md
    assert multi_md.count("sn-source://") == 1  # deduplicated citations across turns

    # 2a. Pure-text Obsidian export -> single .md directly (no unnecessary .zip)
    md_only = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/export-markdown",
        headers=WRITE,
        json={
            "flavor": "obsidian",
            "attachment_folder": "附件",
            "include_question": True,
            "include_images": True,
            "include_toc": True,
            "include_widget_html": True,
            "turns": [
                {
                    "user_question": "实体完整性",
                    "answer_markdown": "> [!warning] 避坑\n> 主属性不可为空。",
                    "citations": [{"source_id": src["id"], "filename": "第5章 数据库完整性.md"}],
                }
            ],
        },
    )
    assert md_only.status_code == 200, md_only.text
    assert md_only.headers.get("X-ExamNotebook-Export-Kind") == "markdown"
    md_text = md_only.content.decode("utf-8")
    assert "examnotebook_managed: true" in md_text
    assert "[[第5章 数据库完整性]]" in md_text
    assert "<!-- examnotebook:user-notes-start -->" in md_text

    # 2b. Rich Obsidian export with image + SVG + widget HTML -> .zip with custom "附件/" folder & shortest-path ![[unique]]
    svg_b64 = _b64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>').decode()
    html_b64 = _b64.b64encode(b"<!doctype html><html><body>Lab</body></html>").decode()
    zip_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/export-markdown",
        headers=WRITE,
        json={
            "flavor": "obsidian",
            "attachment_folder": "附件",
            "include_question": True,
            "include_images": True,
            "include_toc": True,
            "include_widget_html": True,
            "turns": [
                {
                    "user_question": "带图与交互实验",
                    "answer_markdown": "看图示：\n\n{{EXPORT_ASSET:svg1}}\n\n{{EXPORT_ASSET:lab1}}",
                    "attachment_ids": [img_id],
                    "captured_assets": [
                        {
                            "token": "svg1",
                            "kind": "svg",
                            "filename_hint": "关系图.svg",
                            "mime": "image/svg+xml",
                            "data_base64": svg_b64,
                            "alt": "关系图",
                        },
                        {
                            "token": "lab1",
                            "kind": "widget_html",
                            "filename_hint": "约束实验.html",
                            "mime": "text/html",
                            "data_base64": html_b64,
                            "alt": "约束实验",
                        },
                    ],
                }
            ],
        },
    )
    assert zip_res.status_code == 200, zip_res.text
    assert zip_res.headers.get("X-ExamNotebook-Export-Kind") == "zip"
    with _zf.ZipFile(_io.BytesIO(zip_res.content), "r") as zf:
        names = zf.namelist()
        md_files = [n for n in names if n.endswith(".md")]
        att_files = [n for n in names if n.startswith("附件/")]
        assert len(md_files) == 1
        assert len(att_files) == 3  # PNG + SVG + HTML all inside custom 附件/ folder
        exported_md = zf.read(md_files[0]).decode("utf-8")
        # Obsidian shortest-path embeds without hardcoded assets/ or 附件/ prefix
        assert "![[" in exported_md
        assert "![[assets/" not in exported_md
        assert "![[附件/" not in exported_md
        assert any(f.endswith(".html") for f in att_files)

    # 2c. Export with include_widget_html=False omits .html from ZIP while keeping images
    zip_no_html = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/export-markdown",
        headers=WRITE,
        json={
            "flavor": "standard",
            "attachment_folder": "附件",
            "include_question": True,
            "include_images": True,
            "include_toc": False,
            "include_widget_html": False,
            "turns": [
                {
                    "user_question": "标准导出不要html",
                    "answer_markdown": "看图：{{EXPORT_ASSET:svg1}}\n\n{{EXPORT_ASSET:lab1}}",
                    "captured_assets": [
                        {
                            "token": "svg1",
                            "kind": "svg",
                            "filename_hint": "关系图.svg",
                            "mime": "image/svg+xml",
                            "data_base64": svg_b64,
                            "alt": "关系图",
                        },
                        {
                            "token": "lab1",
                            "kind": "widget_html",
                            "filename_hint": "约束实验.html",
                            "mime": "text/html",
                            "data_base64": html_b64,
                            "alt": "约束实验",
                        },
                    ],
                }
            ],
        },
    )
    assert zip_no_html.status_code == 200
    with _zf.ZipFile(_io.BytesIO(zip_no_html.content), "r") as zf:
        names = zf.namelist()
        assert not any(n.endswith(".html") for n in names)
        assert any(n.startswith("附件/") and n.endswith(".svg") for n in names)
        std_md = zf.read([n for n in names if n.endswith(".md")][0]).decode("utf-8")
        assert "![关系图](" in std_md

    # 3. Source page geometric annotations (line, dashed, ellipse, straight highlighter) persist cleanly
    ann_items = [
        {"id": "l1", "type": "line", "color": "#dc2626", "width": 4.0, "x1": 0.1, "y1": 0.2, "x2": 0.8, "y2": 0.2, "dashed": False},
        {"id": "l2", "type": "line", "color": "#2563eb", "width": 4.0, "x1": 0.1, "y1": 0.3, "x2": 0.8, "y2": 0.3, "dashed": True},
        {"id": "c1", "type": "ellipse", "color": "#16a34a", "width": 4.0, "cx": 0.5, "cy": 0.5, "rx": 0.12, "ry": 0.08},
        {"id": "h1", "type": "highlighter", "color": "#facc15", "width": 18, "opacity": 0.36, "straight": True, "points": [[0.1, 0.6], [0.9, 0.6]]},
    ]
    put_ann = client.put(
        f"/api/v1/notebooks/{nb['id']}/sources/{src['id']}/annotations/1",
        headers=WRITE,
        json={"items": ann_items},
    )
    assert put_ann.status_code == 200, put_ann.text
    saved_items = put_ann.json()["pages"]["1"]
    assert len(saved_items) == 4
    assert [it["type"] for it in saved_items] == ["line", "line", "ellipse", "highlighter"]
    assert saved_items[1]["dashed"] is True
    assert saved_items[3]["straight"] is True


@pytest.mark.parametrize("preset,protocol,model,effort,field", [
    ("deepseek", "openai_compat", "deepseek-flash", "on", "max_tokens"),
    ("openrouter", "openai_compat", "deepseek/deepseek-v4.1-flash-1017", "low", "max_tokens"),
    ("openrouter", "openai_compat", "openai/gpt-5.4-nano", "low", "max_completion_tokens"),
    ("qwen", "openai_compat", "qwen3-32b", "medium", "max_tokens"),
    ("anthropic", "anthropic", "claude-3-7-sonnet", "high", "max_tokens"),
    ("gemini", "gemini", "gemini-2.5-flash", "medium", "maxOutputTokens"),
    ("deepseek", "openai_compat", "deepseek-flash", "off", "max_tokens"),
])
def test_chat_cap_survives_thinking_and_400_retry(preset, protocol, model, effort, field):
    from backend.workspace.common import WorkspaceError
    from backend.workspace.knowledge.provider import generate_answer

    cfg = ProviderRuntimeConfig(
        id="synthetic", preset_id=preset, name="synthetic", protocol=protocol,
        base_url="https://example.invalid/v1", api_key="synthetic", enabled=True,
        models=(ProviderModelEntry(id=model, display_name="test", supports_reasoning=True),),
    )
    bodies = []

    def reject(request):
        body = json.loads(request.content)
        bodies.append(body.get("generationConfig", body))
        return httpx.Response(400, json={"error": {"message": "unsupported"}})

    def submit(cap):
        asyncio.run(generate_answer(
            "总数为 100，合格 73，合格率是多少？", "free", [], provider="hub",
            hub_runtime=cfg, selected_model=model, response_format="v4", reasoning_effort=effort,
            generation_params={"temperature": 0.4, "max_tokens": cap},
            transport=httpx.MockTransport(reject),
        ))

    cap = 256
    if protocol == "anthropic":
        with pytest.raises(WorkspaceError, match="上限"):
            submit(cap)
        assert bodies == []
        cap = 2048
    with pytest.raises(WorkspaceError):
        submit(cap)
    assert len(bodies) >= 2
    assert [b.get(field) for b in bodies] == [cap] * len(bodies)
    for b in bodies:
        assert b.get("thinking", {}).get("budget_tokens", 0) < cap
        assert b.get("thinking_budget", 0) < 256
        assert b.get("thinkingConfig", {}).get("thinkingBudget", 0) < 256


@pytest.mark.parametrize("effort", ["off", "none", "auto", "medium", "default", "", None, "minimal"])
def test_openrouter_flash_lite_requires_reasoning(effort):
    from backend.workspace.knowledge.provider import generate_answer
    from backend.workspace.providers.registry import infer_reasoning_efforts

    model = "google/gemini-3.5-flash-lite"
    entry = ProviderModelEntry(
        id=model, display_name="Lite", supports_reasoning=True,
        reasoning_efforts=["off", "low", "medium", "high"], default_reasoning_effort="off",
    )
    cfg = ProviderRuntimeConfig(
        id="synthetic", preset_id="openrouter", name="synthetic", protocol="openai_compat",
        base_url="https://example.invalid/v1", api_key="synthetic", enabled=True, models=(entry,),
    )
    bodies = []

    def reply(request):
        body = json.loads(request.content)
        bodies.append(body)
        if body.get("reasoning") == {"enabled": False}:
            return httpx.Response(400, json={"error": {"message": "Reasoning is mandatory"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "答案为二。"}, "finish_reason": "stop"}]})

    asyncio.run(generate_answer(
        "一加一是多少？", "free", [], provider="hub", hub_runtime=cfg,
        selected_model=model, response_format="v4", reasoning_effort=effort,
        transport=httpx.MockTransport(reply),
    ))
    assert len(bodies) == 1 and bodies[0]["model"] == model
    if effort in ("auto", "default", "", None):
        assert not {"reasoning", "reasoning_effort", "thinking", "enable_thinking", "thinking_budget"} & bodies[0].keys()
    else:
        assert bodies[0]["reasoning"] == {"effort": effort if effort in ("medium", "minimal") else "low"}
    assert "off" not in infer_reasoning_efforts(entry, "openrouter")[0]
    assert "off" in infer_reasoning_efforts(entry.model_copy(update={"id": "other/model"}), "openrouter")[0]


@pytest.mark.parametrize("multi", [False, True])
def test_chat_note_receipt_prevents_duplicate_assets_and_append(v248_client, multi):
    from concurrent.futures import ThreadPoolExecutor

    client, manager = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "附件重试"}).json()
    path = f"/api/v1/notebooks/{nb['id']}"
    note = client.post(path + "/notes", headers=WRITE, json={"title": "实验", "markdown": "初始"}).json()
    image = client.post(path + "/chat-attachments", headers=WRITE, files=[
        ("files", ("diagram.png", _make_png_bytes("fig", (160, 100)), "image/png")),
    ]).json()[0]
    url = path + "/notes/from-chat-turn" + ("s" if multi else "")
    turn = {"answer_markdown": "实验内容", "attachment_ids": [image["id"]]}
    data = {"request_id": str(uuid.uuid4()), "mode": "append", "target_note_id": note["id"]}
    data.update({"turns": [turn, {"answer_markdown": "第二答"}]} if multi else turn)

    def submit():
        return client.post(url, headers=WRITE, json=data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    assert [r.status_code for r in results] == [201, 201]
    assert results[0].json() == results[1].json()
    assert results[0].json()["copied_images"] == 1
    saved = results[0].json()["note"]
    assert saved["markdown"].count("实验内容") == 1
    with manager.lease() as store, store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM note_assets WHERE note_id=?", (note["id"],)).fetchone()[0] == 1
    changed = client.post(url, headers=WRITE, json={**data, "include_images": False})
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "note_request_conflict"
    note_url = path + "/notes/" + note["id"]
    updated = client.patch(note_url, headers=WRITE, json={"title": "改名"}).json()
    assert submit().json()["note"] == updated
    assert client.get(note_url).json()["markdown"] == saved["markdown"]
    source = next(s for s in client.get(path + "/sources").json() if s["note_id"] == note["id"])
    assert client.delete(path + "/sources/" + source["id"], headers=WRITE).status_code == 204
    assert submit().status_code == 410
    assert client.get(path + "/notes").json() == []


def test_chat_note_create_replay_preserves_long_doc_and_does_not_resurrect(v248_client):
    client, _ = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title":"归档回读"}).json()
    path = f"/api/v1/notebooks/{nb['id']}"
    doc = client.post(path + "/chat-attachments", headers=WRITE, files=[
        ("files", ("long.txt", ("合成文档" * 700).encode(), "text/plain")),
    ]).json()[0]
    url = path + "/notes/from-chat-turn"
    payload = {"request_id": str(uuid.uuid4()), "mode": "create", "answer_markdown": "完整答案",
               "attachment_ids": [doc["id"]], "archive_long_docs": True}
    first = client.post(url, headers=WRITE, json=payload)
    assert first.status_code == 201 and first.json()["archived_sources"] == 1
    assert client.post(url, headers=WRITE, json=payload).json() == first.json()
    sources = client.get(path + "/sources").json()
    assert len(sources) == 2
    mirror = next(s for s in sources if s["note_id"] == first.json()["note"]["id"])
    assert client.delete(path + "/sources/" + mirror["id"], headers=WRITE).status_code == 204
    assert client.post(url, headers=WRITE, json=payload).status_code == 410
    assert client.get(path + "/notes").json() == []

    # Reusing a request number in another course cannot replay the first course's result.
    other = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "第二课"}).json()
    other_path = f"/api/v1/notebooks/{other['id']}/notes/from-chat-turn"
    assert client.post(other_path, headers=WRITE, json=payload).status_code == 409
    separate = client.post(other_path, headers=WRITE, json={
        "request_id": payload["request_id"], "answer_markdown": "另一课记录",
    })
    assert separate.status_code == 201
    assert separate.json()["note"]["notebook_id"] == other["id"]
    assert client.post(url, headers=WRITE, json=payload).status_code == 410


@pytest.mark.parametrize("multi", [False, True])
def test_chat_note_missing_attachment_is_not_a_silent_success(v248_client, multi):
    client, _ = v248_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "缺失附件"}).json()
    path = f"/api/v1/notebooks/{nb['id']}"
    doc = client.post(path + "/chat-attachments", headers=WRITE, files=[
        ("files", ("long.txt", ("原始记录" * 700).encode(), "text/plain")),
    ]).json()[0]
    turn = {"answer_markdown": "须结合附件阅读", "attachment_ids": [doc["id"], str(uuid.uuid4())]}
    payload = {"request_id": str(uuid.uuid4()), "archive_long_docs": True}
    payload.update({"turns": [turn]} if multi else turn)
    saved = client.post(path + "/notes/from-chat-turn" + ("s" if multi else ""), headers=WRITE, json=payload)
    assert saved.status_code == 409 and saved.json()["detail"]["code"] == "note_attachment_missing"
    assert client.get(path + "/notes").json() == []
    assert client.get(path + "/sources").json() == []

def _attachment_course(client):
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "附件恢复"}).json()
    path = f"/api/v1/notebooks/{nb['id']}"
    conv = client.post(path + "/conversations", headers=WRITE, json={"title": "实验"}).json()
    return path, conv["id"]


def _course_image(client, path, conv, label):
    response = client.post(path + "/chat-attachments", headers=WRITE, data={"conversation_id": conv},
                           files=[("files", (label + ".png", _make_png_bytes(label), "image/png"))])
    assert response.status_code == 201, response.text
    return response.json()[0]


@pytest.mark.parametrize("delete_original", [True, False])
def test_note_copy_owns_images_and_replays_after_deletion(v248_client, delete_original):
    client, manager = v248_client
    path, conv = _attachment_course(client)
    images = [_course_image(client, path, conv, label) for label in ("A", "B")]
    original = client.post(path + "/notes/from-chat-turn", headers=WRITE, json={
        "answer_markdown": "解法", "attachment_ids": [i["id"] for i in images],
    }).json()["note"]
    url = path + "/notes/" + original["id"]
    assert client.patch(url, headers=WRITE, json={"title": "甲"}).status_code == 200
    stale = {"expected_updated_at": original["updated_at"], "markdown": original["markdown"] + "乙"}
    assert client.patch(url, headers=WRITE, json=stale).status_code == 409
    payload = {"title": "副本", "markdown": stale["markdown"] * 2, "request_id": str(uuid.uuid4())}

    def submit():
        return client.post(path + "/notes", headers=WRITE, json=payload)

    copied = submit().json()
    assert submit().json() == copied
    original_urls = re.findall(r"/api/[^)]+/content", original["markdown"])
    copied_urls = re.findall(r"/api/[^)]+/content", copied["markdown"])
    expected = [client.get(u).content for u in original_urls]
    assert len(set(expected)) == 2
    assert copied_urls[:2] == copied_urls[2:] and len(set(copied_urls)) == 2
    assert set(original_urls).isdisjoint(copied_urls)
    with manager.lease() as store, store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM note_assets WHERE note_id=?", (copied["id"],)).fetchone()[0] == 2
    deleted = original if delete_original else copied
    source = next(s for s in client.get(path + "/sources").json() if s["note_id"] == deleted["id"])
    assert client.delete(path + "/sources/" + source["id"], headers=WRITE).status_code == 204
    surviving_urls = copied_urls[:2] if delete_original else original_urls
    assert [client.get(u).content for u in surviving_urls] == expected
    if delete_original:
        assert submit().json() == copied
        assert client.patch(path + "/notes/" + copied["id"], headers=WRITE, json={"title": "修改"}).status_code == 200
        assert submit().status_code == 409
        payload["markdown"] += "变更"
        assert submit().status_code == 409
        payload["request_id"] = str(uuid.uuid4())
        assert submit().status_code == 409
    else:
        assert submit().status_code == 410
    assert len(client.get(path + "/notes").json()) == 1


def test_note_copy_missing_or_foreign_image_rolls_back(v248_client):
    client, manager = v248_client
    path, conv = _attachment_course(client)
    other, _ = _attachment_course(client)
    image = _course_image(client, path, conv, "A")
    note = client.post(path + "/notes/from-chat-turn", headers=WRITE, json={
        "answer_markdown": "解法", "attachment_ids": [image["id"]],
    }).json()["note"]
    markdown = note["markdown"]
    data = {"title": "另存", "request_id": str(uuid.uuid4()), "markdown": markdown}
    for target, body in [(other, markdown), (other, markdown.replace(path, other)),
                         (path, markdown + f"\n![缺图]({path}/note-assets/{uuid.uuid4()}/content)")]:
        result = client.post(target + "/notes", headers=WRITE, json={**data, "markdown": body})
        assert result.status_code == 409
        assert result.json()["detail"]["code"] == "note_attachment_missing"
    with manager.lease() as store, store.transaction() as conn:
        for table in ("notes", "sources", "note_assets"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
    url = re.search(r"/api/[^)]+/content", markdown).group()
    examples = f"\n\n原链接 {url}\n\n~~~md\n{markdown}\n~~~"
    data["markdown"] = f"![引用][图]\n\n[图]: {url}" + examples
    saved = client.post(path + "/notes", headers=WRITE, json=data)
    assert saved.status_code == 201
    assert saved.json()["markdown"].endswith(examples)
    assert f"[图]: {url}" not in saved.json()["markdown"]


def _image_note(client, path, conv):
    images = [_course_image(client, path, conv, label) for label in ("A", "B")]
    note = client.post(path + "/notes/from-chat-turn", headers=WRITE, json={
        "answer_markdown": "原稿", "attachment_ids": [i["id"] for i in images],
    }).json()["note"]
    return note, re.findall(r"/api/[^)]+/content", note["markdown"])


@pytest.mark.parametrize("fault", ["deleted", "missing", "damaged", "other", "forged"])
def test_note_patch_refuses_unavailable_images_atomically(v248_client, fault):
    client, manager = v248_client
    path, conv = _attachment_course(client)
    note, urls = _image_note(client, path, conv)
    target = note
    if fault in ("other", "forged"):
        path, _ = _attachment_course(client)
    if fault in ("deleted", "other", "forged"):
        target = client.post(path + "/notes", headers=WRITE, json={"title": "目标", "markdown": "旧稿"}).json()
    if fault == "deleted":
        source = next(s for s in client.get(path + "/sources").json() if s["note_id"] == note["id"])
        assert client.delete(path + "/sources/" + source["id"], headers=WRITE).status_code == 204
        assert client.get(urls[0]).status_code == 404
    if fault in ("missing", "damaged"):
        with manager.lease() as store, store.transaction(write=True) as conn:
            sql = "DELETE FROM note_assets" if fault == "missing" else "UPDATE note_assets SET content_blob=zeroblob(byte_size)"
            conn.execute(sql + " WHERE id=?", (urls[1].split("/")[-2],))
    body = note["markdown"] + "\n离线稿"
    if fault == "forged":
        body = body.replace(note["notebook_id"], target["notebook_id"])
    url = path + "/notes/" + target["id"]
    payload = {"markdown": body, "expected_updated_at": target["updated_at"]}

    def snapshot():
        with manager.lease() as store, store.transaction() as conn:
            return (
                conn.execute("SELECT id, version, sha256 FROM sources ORDER BY id").fetchall(),
                conn.execute("SELECT id, note_id, sha256 FROM note_assets ORDER BY id").fetchall(),
                conn.execute("SELECT * FROM note_save_receipts ORDER BY request_id").fetchall(),
            )

    before = snapshot()
    refused = client.patch(url, headers=WRITE, json=payload)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "note_attachment_missing"
    assert client.get(url).json() == target
    assert snapshot() == before
    payload["markdown"] = "已主动移除图片"
    assert client.patch(url, headers=WRITE, json=payload).json()["markdown"] == payload["markdown"]


def test_note_patch_preserves_owner_and_copies_only_foreign_links(v248_client):
    client, manager = v248_client
    path, conv = _attachment_course(client)
    donor, urls = _image_note(client, path, conv)
    target, own = _image_note(client, path, conv)
    url = path + "/notes/" + target["id"]
    expected = client.get(urls[0]).content
    body = target["markdown"] + f"\n\n![图]({urls[0]})\n![重复]({urls[0]})\n\n`{urls[0]}`"
    payload = {"markdown": body, "expected_updated_at": target["updated_at"]}
    missing = f"\n![缺图]({path}/note-assets/{uuid.uuid4()}/content)"
    assert client.patch(url, headers=WRITE, json={**payload, "markdown": body + missing}).status_code == 409
    assert client.get(url).json() == target
    with manager.lease() as store, store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM note_assets").fetchone()[0] == 4
    result = client.patch(url, headers=WRITE, json=payload).json()
    copied = re.findall(r"/api/[^)]+/content", result["markdown"])[2]
    assert copied not in own + urls
    assert result["markdown"] == body.replace(urls[0], copied, 2)
    assert result.pop("attachment_rewrites") == [{"from": urls[0], "to": copied}]
    assert client.get(url).json() == result
    source = next(s for s in client.get(path + "/sources").json() if s["note_id"] == donor["id"])
    assert client.delete(path + "/sources/" + source["id"], headers=WRITE).status_code == 204
    assert client.get(urls[0]).status_code == 404
    assert client.get(copied).content == expected
    with manager.lease() as store, store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM note_assets WHERE note_id=?", (target["id"],)).fetchone()[0] == 3
    current = {"markdown": result["markdown"], "expected_updated_at": result["updated_at"]}
    assert client.patch(url, headers=WRITE, json=current).json()["markdown"] == result["markdown"]


def test_note_patch_append_replays_only_intact_owned_images(v248_client):
    client, manager = v248_client
    path, conv = _attachment_course(client)
    donor, urls = _image_note(client, path, conv)
    target = client.post(path + "/notes", headers=WRITE, json={"title": "目标"}).json()
    url = path + "/notes/" + target["id"]
    payload = {"append_markdown": donor["markdown"], "request_id": str(uuid.uuid4())}
    saved = client.patch(url, headers=WRITE, json=payload).json()
    assert all(link not in saved["markdown"] for link in urls)
    source = next(s for s in client.get(path + "/sources").json() if s["note_id"] == donor["id"])
    assert client.delete(path + "/sources/" + source["id"], headers=WRITE).status_code == 204
    assert client.patch(url, headers=WRITE, json=payload).json() == saved
    with manager.lease() as store, store.transaction(write=True) as conn:
        assert conn.execute("SELECT count(*) FROM note_assets").fetchone()[0] == 2
        assert conn.execute("SELECT copied_images FROM note_save_receipts").fetchone()[0] == 2
        conn.execute("DELETE FROM note_assets WHERE note_id=?", (target["id"],))
    refused = client.patch(url, headers=WRITE, json=payload)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "note_attachment_missing"
    assert client.get(url).json() == saved


@pytest.mark.parametrize("kind", ["mistake", "good"])
@pytest.mark.parametrize("partial", [False, True])
def test_chat_question_images_require_complete_batch(v248_client, kind, partial):
    client, _ = v248_client
    path, conv = _attachment_course(client)
    other, _ = _attachment_course(client)
    second = client.post(path + "/conversations", headers=WRITE, json={"title": "第二轮"}).json()["id"]
    images = [_course_image(client, path, conv, "A"), _course_image(client, path, second, "B")]
    expected = [client.get(i["preview_url"]).content for i in images]
    target = "/forge/mistakes/save-from-chat"
    data = {"save_as": kind, "source_attachment_ids": [i["id"] for i in images],
            "items": [{"stem": "纯文字", "keep_images": False}, {"stem": "图题", "keep_images": True}]}
    assert client.delete(path + "/conversations/" + conv, headers=WRITE).status_code == 200
    if not partial:
        assert client.delete(path + "/conversations/" + second, headers=WRITE).status_code == 200
    for course in (path, other):
        result = client.post(course + target, headers=WRITE, json=data)
        assert result.status_code == 409
        assert result.json()["detail"]["code"] == "mistake_image_missing"
        assert client.get(course + "/forge/mistakes").json() == []
    data["items"][1]["keep_images"] = False
    saved = client.post(path + target, headers=WRITE, json=data).json()
    assert saved["added"] == 2 and all(not i["images"] for i in saved["items"])
    new = client.post(path + "/conversations", headers=WRITE, json={"title": "重传"}).json()["id"]
    ids = [_course_image(client, path, new, label)["id"] for label in ("A", "B")]
    data.update(items=[{"stem": "新图题", "keep_images": True}], source_attachment_ids=ids)
    saved = client.post(path + target, headers=WRITE, json=data).json()
    assert saved["added"] == 1
    assert client.post(path + target, headers=WRITE, json=data).json()["existing"] == 1
    assert client.delete(path + "/conversations/" + new, headers=WRITE).status_code == 200
    assert [client.get(i["url"]).content for i in saved["items"][0]["images"]] == expected


def test_chat_question_images_corrupt_bytes_rejected_by_all_transfers(v248_client):
    client, manager = v248_client
    path, conv = _attachment_course(client)
    image = _course_image(client, path, conv, "A")
    with manager.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE chat_attachments SET content_blob=zeroblob(byte_size) WHERE id=?", (image["id"],))
    turn = {"answer_markdown": "解法", "attachment_ids": [image["id"]]}
    for suffix, data in [
        ("/notes/from-chat-turn", turn),
        ("/notes/from-chat-turns", {"turns": [turn]}),
        ("/forge/mistakes/save-from-chat", {"items": [{"stem": "图题", "keep_images": True}],
                                           "source_attachment_ids": [image["id"]]}),
        ("/forge/mistakes/save-from-chat", {"items": [{"stem": "图题", "keep_images": True}],
                                           "source_attachment_ids": []}),
    ]:
        assert client.post(path + suffix, headers=WRITE, json=data).status_code == 409, suffix
    for endpoint in ("/notes", "/sources", "/forge/mistakes"):
        assert client.get(path + endpoint).json() == []
    assert client.post(path + "/forge/mistakes/save-from-chat", headers=WRITE,
                       json={"items": [{"stem": "无图题"}]}).status_code == 201


def test_temp_office_attachments_read_text_and_reject_damaged_batch(v248_client):
    from backend.tests.test_workspace_office_preview import (
        _make_minimal_docx_bytes,
        _make_minimal_pptx_bytes,
    )

    client, manager = v248_client
    path, conv_id = _attachment_course(client)
    word = ("files", ("lecture.docx", _make_minimal_docx_bytes("课堂讲义"), "application/octet-stream"))
    slides = ("files", ("lesson.pptx", _make_minimal_pptx_bytes("第一讲"), "application/octet-stream"))
    url = path + "/chat-attachments"
    data = {"conversation_id": conv_id}
    bad = ("files", ("broken.pptx", b"broken", "application/octet-stream"))
    assert client.post(url, headers=WRITE, data=data, files=[word, bad]).status_code == 422
    result = client.post(url, headers=WRITE, data=data, files=[word, slides])
    assert result.is_success, result.text
    assert all(a["kind"] == "document" for a in result.json())
    with manager.lease() as store, store.transaction() as conn:
        rows = conn.execute("SELECT filename, extracted_text FROM chat_attachments").fetchall()
        assert len(rows) == 2
        texts = {r["filename"]: r["extracted_text"] for r in rows}
        assert "课堂讲义" in texts["lecture.docx"] and "第一讲" in texts["lesson.pptx"]


def test_attachment_batch_rejects_partial_and_deleted_conversation(v248_client):
    client, manager = v248_client
    path, conv_id = _attachment_course(client)
    good = ("files", ("one.txt", b"draft", "text/plain"))
    bad = ("files", ("empty.txt", b"", "text/plain"))
    for conv, files, expected in [(conv_id, [good, bad], 422), (str(uuid.uuid4()), [good], 404)]:
        result = client.post(path + "/chat-attachments", headers=WRITE,
                             data={"conversation_id": conv}, files=files)
        assert result.status_code == expected
        with manager.lease() as store, store.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM chat_attachments").fetchone()[0] == 0


def test_attachment_upload_lost_receipt_across_reopen(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    files = [("files", ("one.txt", b"draft", "text/plain")),
             ("files", ("blue.png", _make_png_bytes(), "image/png"))]
    with TestClient(app, base_url="http://127.0.0.1") as client:
        path, conv_id = _attachment_course(client)
        form = {"conversation_id": conv_id, "upload_id": str(uuid.uuid4())}
        url = path + "/chat-attachments"
        first = client.post(url, headers=WRITE, data=form, files=files)
        assert first.status_code == 201
    with TestClient(app, base_url="http://127.0.0.1") as reopened:
        repeated = reopened.post(url, headers=WRITE, data=form, files=files)
        assert repeated.status_code == 201
        assert repeated.json() == first.json()
        ids = [att["id"] for att in first.json()]
        pending = path + "/conversations/" + conv_id + "/pending-attachments"
        listed = reopened.get(pending, params={"ids": ids[::-1]})
        assert listed.status_code == 200
        assert listed.json() == first.json()[::-1]
        other = reopened.post(path + "/conversations", headers=WRITE, json={"title": "另一个对话"}).json()
        other_url = path + "/conversations/" + other["id"] + "/pending-attachments"
        assert reopened.get(other_url, params={"ids": ids}).json() == []
        foreign, foreign_conv = _attachment_course(reopened)
        foreign_url = foreign + "/conversations/" + foreign_conv + "/pending-attachments"
        assert reopened.get(foreign_url, params={"ids": ids}).json() == []
        changed = [files[0], ("files", ("blue.png", _make_png_bytes("new"), "image/png"))]
        assert reopened.post(url, headers=WRITE, data=form, files=changed).status_code == 409
        with app.state.workspace.lease() as store, store.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM chat_attachments").fetchone()[0] == 2
        assert reopened.delete(path + "/conversations/" + conv_id, headers=WRITE).is_success
        for meta in first.json():
            assert reopened.get(url + "/" + meta["id"] + "/content").status_code == 404


@pytest.mark.parametrize("target", ["direct", "single", "multi"])
def test_attachment_archive_can_be_recreated_after_source_deleted(v248_client, target):
    client, manager = v248_client
    path, conv_id = _attachment_course(client)
    data = ("记录一二三" * 800).encode()
    [att] = client.post(path + "/chat-attachments", headers=WRITE,
                        data={"conversation_id": conv_id}, files=[
                            ("files", ("lab.txt", data, "text/plain")),
                        ]).json()
    archive = path + "/chat-attachments/" + att["id"] + "/save-to-sources"
    previous = client.post(archive, headers=WRITE).json()["source_id"]
    assert client.delete(path + "/sources/" + previous, headers=WRITE).status_code == 204
    # Simulate a reference left by a previous version as well.
    with manager.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE chat_attachments SET saved_source_id=? WHERE id=?", (previous, att["id"]))
    if target == "direct":
        saved = client.post(archive, headers=WRITE).json()
        assert saved["already_saved"] is False
        source_id = saved["source_id"]
    else:
        turn = {"answer_markdown": "结果", "attachment_ids": [att["id"]]}
        payload = {"archive_long_docs": True}
        payload.update({"turns": [turn]} if target == "multi" else turn)
        result = client.post(path + "/notes/from-chat-turn" + ("s" if target == "multi" else ""),
                             headers=WRITE, json=payload)
        assert result.status_code == 201
        assert result.json()["archived_sources"] == 1
        source_id = client.post(archive, headers=WRITE).json()["source_id"]
        assert "sn-source://" + source_id in result.json()["note"]["markdown"]
    assert source_id != previous
    assert client.get(path + "/sources/" + source_id + "/file").content == data

@pytest.mark.parametrize("multi", [False, True])
def test_interrupted_chat_archive_retry(v248_client, monkeypatch, multi):
    from backend.workspace import notes
    from backend.workspace.common import WorkspaceError

    client, _ = v248_client
    path, conv_id = _attachment_course(client)
    data = b"line of lesson material\n" * 160
    [att] = client.post(path + "/chat-attachments", headers=WRITE,
                        data={"conversation_id": conv_id}, files=[
                            ("files", ("lab.txt", data, "text/plain")),
                        ]).json()
    turn = {"answer_markdown": "课程讨论", "attachment_ids": [att["id"]]}
    payload = {"archive_long_docs": True, "request_id": str(uuid.uuid4())}
    payload.update({"turns": [turn]} if multi else turn)
    url = path + "/notes/from-chat-turn" + ("s" if multi else "")

    def fail_mirror(*args, **kwargs):
        raise WorkspaceError(503, "test_interrupted", "模拟笔记同步中断")

    with monkeypatch.context() as fault:
        fault.setattr(notes, "sync_note_to_source", fail_mirror)
        failed = client.post(url, headers=WRITE, json=payload)
        assert failed.status_code == 503
    assert client.get(path + "/notes").json() == []
    [original] = client.get(path + "/sources").json()
    assert client.get(path + "/sources/" + original["id"] + "/file").content == data
    retry = client.post(url, headers=WRITE, json=payload)
    assert retry.status_code == 201
    assert "sn-source://" + original["id"] in retry.json()["note"]["markdown"]
    assert client.post(url, headers=WRITE, json=payload).json() == retry.json()
    assert len(client.get(path + "/sources").json()) == 2
    assert len(client.get(path + "/notes").json()) == 1


def test_cleanup_protects_pending_upload_and_active_turn(v248_client, monkeypatch):
    client, _ = v248_client
    path, conv_id = _attachment_course(client)
    uploaded = client.post(path + "/chat-attachments", headers=WRITE, data={"conversation_id": conv_id},
                           files=[("files", ("one.txt", b"draft", "text/plain"))])
    assert uploaded.is_success
    running = client.post(path + "/conversations", headers=WRITE, json={}).json()
    stale = client.post(path + "/conversations", headers=WRITE, json={}).json()
    candidates = {row["id"]: row["updated_at"] for row in client.get(path + "/conversations").json()}
    candidates[stale["id"]] = "old-version"
    monkeypatch.setattr(client.app.state.turn_service, "has_active_turn", lambda _, cid: cid == running["id"])
    result = client.post("/api/v1/conversations/cleanup-empty", headers=WRITE, json={
        "notebook_id": path.rsplit("/", 1)[-1], "candidates": candidates,
    })
    assert result.json()["deleted_count"] == 0
    assert {row["id"] for row in client.get(path + "/conversations").json()} == set(candidates)
