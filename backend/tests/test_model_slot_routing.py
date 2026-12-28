"""Slot recipients must survive channel selection and Forge retries."""

import io
import json
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend import subscription
from backend.app import app
from backend.workspace.providers import adapters


@pytest.fixture
def workspace(monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    with TestClient(app, base_url="http://127.0.0.1", headers={
        "Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace",
    }) as client:
        assert Path(app.state.workspace.settings()["path"]).resolve() == Path(os.environ["EXAMNOTEBOOK_DATA_DIR"]).resolve()
        nb = client.post("/api/v1/notebooks", json={"title": "合成课程"}).json()["id"]
        models = [{"id": m, "display_name": m, "enabled": m != "disabled",
                   "supports_vision": m == "eye", "slots": ["chat", "reasoning"]}
                  for m in ("alpha", "beta", "eye", "disabled")]
        pid = client.post("/api/v1/providers", json={
            "preset_id": "custom_openai", "name": "Lab", "base_url": "https://lab.invalid/v1",
            "api_key": "synthetic-only", "models": models,
        }).json()["id"]
        yield client, f"/api/v1/notebooks/{nb}", pid


def bind(client, **targets):
    rows = [{"slot": slot, "model_id": model, **(
        {"provider_id": pid} if pid else {"provider_kind": "codex_siwc"}
    )} for slot, (pid, model) in targets.items()]
    assert client.put("/api/v1/providers/slots", json={"slots": rows}).is_success


@pytest.mark.parametrize("browser", [True, False])
@pytest.mark.parametrize("change", ["none", "backup", "address"])
def test_unverified_hub_cannot_route_by_id_alone(workspace, monkeypatch, browser, change):
    client, url, pid = workspace
    calls = []

    def receive(request):
        calls.append(request.url)
        return httpx.Response(401)

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    if change == "backup":
        bind(client, chat_backup=(pid, "beta"))
    elif change == "address":
        assert client.patch("/api/v1/providers/" + pid, json={"base_url": "https://other.invalid/v1"}).is_success
    cid = client.post(url + "/conversations", json={}).json()["id"]
    result = client.post(f"{url}/conversations/{cid}/turns", json={
        "run_id": str(uuid.uuid4()), "question": "保留合成题", "mode": "free",
        "provider": "hub", "provider_id": pid, "model": "alpha", "selected_source_ids": [],
    }, headers={"Sec-Fetch-Mode": "cors"} if browser else {})
    assert result.status_code == 409 and "刷新" in result.text and not calls
    assert client.get(f"{url}/conversations/{cid}/messages").json() == []


def test_direct_hub_requires_reselection_after_address_change(workspace, monkeypatch):
    client, url, pid = workspace
    calls = []

    async def hub(cfg, *, model, **kwargs):
        calls.append((cfg.base_url, model))
        return adapters.HubCompletionResult(provider_id=cfg.id, provider_name=cfg.name, model=model,
                                            output_text="合成回答", elapsed_ms=1, input_tokens=1, output_tokens=1)

    monkeypatch.setattr(adapters, "run_hub_completion", hub)
    cid = client.post(url + "/conversations", json={}).json()["id"]
    conv = f"{url}/conversations/{cid}"
    revision = client.get("/api/v1/providers").json()["providers"][0]["recipient_revision"]
    payload = dict(run_id=str(uuid.uuid4()), question="合成题", mode="free", selected_source_ids=[],
                   provider="hub", provider_id=pid, model="alpha", response_format="v4",
                   recipients=dict(primary=revision, vision=None, backup=None))
    changed = client.patch("/api/v1/providers/" + pid, json={"base_url": "https://other.invalid/v1"}).json()
    assert client.post(conv + "/turns", json=payload).status_code == 422
    assert not calls and client.get(conv + "/messages").json() == []
    payload["recipients"]["primary"] = changed["recipient_revision"]
    assert "event: completed" in client.post(conv + "/turns", json=payload).text
    history = client.get(conv + "/messages").json()
    regen = client.post(conv + "/messages/" + history[-1]["id"] + "/regenerate", json={
        "run_id": str(uuid.uuid4()), "provider": "hub", "provider_id": pid, "model": "alpha",
    })
    assert regen.status_code == 409 and "刷新" in regen.text
    assert client.get(conv + "/messages").json() == history
    assert calls == [("https://other.invalid/v1", "alpha")]


@pytest.mark.parametrize("route", ["jobs", "reports"])
def test_forge_checks_displayed_address_before_acceptance(workspace, monkeypatch, route):
    client, url, pid = workspace
    calls = []

    def receive(request):
        calls.append(request.url)
        return httpx.Response(401)

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    old = next(m for m in client.get("/api/v1/forge/models").json()["models"] if m["model_id"] == "beta")
    assert client.patch(f"/api/v1/providers/{pid}", json={"base_url": "https://other.invalid/v1"}).is_success
    for revision in [old.get("recipient_revision"), None]:
        data = dict(provider_kind="hub", provider_id=pid, model="beta", recipient_revision=revision,
                    source_ids=[], extra_prompt="合成报告", allow_free_generation=True)
        result = client.post(url + "/forge/" + route,
                             json=dict(kind="report", payload=data) if route == "jobs" else data)
        assert result.status_code == 422 and "重新选择" in result.text and not calls
    assert old["recipient_revision"] and "synthetic-only" not in str(old)


@pytest.mark.parametrize("scenario,expected", [
    ("sub_limit", ["first", "second"]), ("sub_timeout", ["first", "alpha"]),
    ("sub_denied", ["first"]), ("changed_backup", []), ("changed_image", []),
    ("default", ["second"]), ("manual", ["first"]), ("backup", ["alpha", "second"]),
    ("timeout", ["alpha", "second"]), ("image", ["second", "alpha"]), ("stale_image", []),
    ("disabled_image", []), ("stale_subscription_image", []),
    ("subscription_image_gate", []), ("subscription_image_text", ["second", "text"]), ("stale_chat", []), ("disabled_backup", ["alpha"]),
])
def test_chat_slot_recipients(workspace, monkeypatch, scenario, expected):
    from backend.workspace.common import WorkspaceError

    client, url, pid = workspace
    calls = []
    monkeypatch.setattr(subscription, "grant", lambda: {"synthetic": True})
    monkeypatch.setattr(subscription, "has_usable_grant", lambda _: True)

    async def respond(*, selected_model, require_vision, input_items, **kwargs):
        if selected_model == "gone":
            raise subscription.Unavailable(422, "请重新选择模型")
        calls.append(selected_model or "first")
        if selected_model == "first" and scenario.startswith("sub_"):
            status = {"sub_limit": 429, "sub_timeout": 504, "sub_denied": 422}[scenario]
            raise subscription.Unavailable(status, "合成失败")
        assert require_vision == ("input_image" in str(input_items))
        return subscription.ResponsesResult(selected_model or "first", "合成转写内容", 1, 1, 1)

    async def hub(cfg, *, model, visual_attachments=(), user_prompt, **kwargs):
        calls.append(model)
        if scenario in ("backup", "disabled_backup"):
            raise WorkspaceError(429, "provider_rate_limited", "限流")
        if scenario == "timeout":
            raise WorkspaceError(504, "turn_timeout", "超时")
        if scenario == "image":
            assert not visual_attachments and "合成转写内容" in user_prompt
        return adapters.HubCompletionResult(provider_id=cfg.id, provider_name=cfg.name, model=model,
                                            output_text="合成回答", elapsed_ms=1, input_tokens=1, output_tokens=1)

    monkeypatch.setattr(subscription, "run_structured_response", respond)
    monkeypatch.setattr(adapters, "run_hub_completion", hub)

    async def catalog():
        return SimpleNamespace(available=True, models=[
            SimpleNamespace(slug="second", supports_vision=True),
            SimpleNamespace(slug="text", supports_vision=False),
        ])

    monkeypatch.setattr("backend.workspace.knowledge.provider.get_model_catalog_response", catalog)
    sub = (None, "second")
    targets = dict(chat=(pid, "disabled") if scenario == "stale_chat" else sub,
                   vision={"disabled_image": (pid, "disabled"), "stale_image": (None, "gone")}.get(scenario, sub))
    if scenario != "default":
        targets["chat_backup"] = (pid, "disabled") if scenario == "disabled_backup" else sub
    bind(client, **targets)
    cid = client.post(url + "/conversations", json={}).json()["id"]
    payload = dict(run_id=str(uuid.uuid4()), question="解释合成题", mode="free", response_format="v4",
                   selected_source_ids=[], provider="responses")
    if scenario.startswith("sub_"):
        if scenario == "sub_timeout":
            bind(client, chat_backup=(pid, "alpha"))
        payload.update(model="first")
    elif scenario == "manual":
        payload.update(model="first")
    elif scenario == "stale_subscription_image":
        payload.update(model="gone")
    elif scenario == "subscription_image_gate":
        payload.update(model="second")
    elif scenario == "subscription_image_text":
        payload.update(model="text")
    elif scenario == "stale_chat":
        payload.update(provider="hub")
    elif scenario != "default":
        payload.update(provider="hub", provider_id=pid, model="alpha")
    if "image" in scenario:
        buf = io.BytesIO()
        Image.new("RGB", (120, 120)).save(buf, format="PNG")
        upload = client.post(url + "/chat-attachments", data={"conversation_id": cid},
                             files={"files": ("fixture.png", buf.getvalue(), "image/png")})
        payload.update(attachment_ids=[upload.json()[0]["id"]])
    if payload.get("model"):
        cap = client.get("/api/v1/knowledge/provider").json()
        revision = client.get("/api/v1/providers").json()["providers"][0]["recipient_revision"]
        payload.update(recipients=dict(primary=revision if payload["provider"] == "hub" else "responses",
                                       vision=cap["attachment_vision_helper"],
                                       backup=cap["attachment_chat_backup"]))
    if scenario.startswith("changed_"):
        bind(client, **({"vision": (pid, "eye")} if scenario == "changed_image" else {"chat_backup": (pid, "alpha")}))
    result = client.post(f"{url}/conversations/{cid}/turns", json=payload)
    if scenario == "sub_denied":
        assert calls == expected and "event: error" in result.text
        return
    assert calls == expected, result.text[-500:]
    if not expected or scenario == "disabled_backup":
        assert "选择" in result.text or "切换" in result.text
    else:
        assert "event: completed" in result.text, result.text[-500:]


@pytest.mark.parametrize("kind", ["study_book_outline", "audio_overview"])
def test_fast_job_keeps_original_recipient_on_retry(workspace, monkeypatch, kind):
    client, url, pid = workspace
    calls = []

    def reject(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(401, json={"error": {"message": "fixture"}})

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(reject))
    bind(client, chat=(pid, "alpha"), reasoning=(pid, "beta"))
    jobs = url + "/forge/jobs"
    job = client.post(jobs, json={"kind": kind, "payload": {
        "allow_free_generation": True, "extra_prompt": "解释合成题", "source_ids": [],
    }}).json()
    for i in range(2):
        if i:
            bind(client, chat=(pid, "eye"), reasoning=(pid, "eye"))
            job = client.post(f"{jobs}/{job['id']}/retry").json()
        for _ in range(150):
            state = next(j for j in client.get(jobs).json() if j["id"] == job["id"])
            if state["state"] == "failed":
                break
            time.sleep(0.02)
        assert state["state"] == "failed"
        assert calls == ["alpha"] * (i + 1)
        assert "alpha" in job["model_label"] and "alpha" in state["model_label"]
    client.patch("/api/v1/providers/" + pid, json={"base_url": "https://other.invalid/v1"}).raise_for_status()
    retry = client.post(f"{jobs}/{job['id']}/retry")
    assert retry.is_error and "重新选择" in retry.text and calls == ["alpha", "alpha"]
    client.patch("/api/v1/providers/" + pid, json={"enabled": False}).raise_for_status()
    retry = client.post(f"{jobs}/{job['id']}/retry")
    assert retry.is_error and "重新选择" in retry.text and calls == ["alpha", "alpha"]


@pytest.mark.parametrize("kind", ["report", "study_book_outline", "audio_overview"])
def test_unavailable_default_never_substitutes_other_slot(workspace, kind, monkeypatch):
    calls = []

    def reject(request):
        calls.append(request.url)
        return httpx.Response(401)

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(reject))
    client, url, pid = workspace
    bad = (pid, "disabled")
    good = (pid, "alpha")
    bind(client, chat=good if kind == "report" else bad, reasoning=bad if kind == "report" else good)
    result = client.post(url + "/forge/jobs", json={"kind": kind, "payload": {
        "allow_free_generation": True, "extra_prompt": "合成题", "source_ids": [],
    }})
    assert result.status_code == 422 and "重新选择" in result.text
    assert client.get(url + "/forge/jobs").json() == [] and not calls


@pytest.mark.parametrize("status", [400, 404, 422])
def test_hub_rejected_request_never_triggers_backup(workspace, monkeypatch, status):
    client, url, pid = workspace
    calls = []

    def reject(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(status, json={"error": {"message": "rejected"}})

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(reject))
    bind(client, chat=(pid, "alpha"), chat_backup=(pid, "beta"))
    cid = client.post(url + "/conversations", json={}).json()["id"]
    cap = client.get("/api/v1/knowledge/provider").json()
    revision = client.get("/api/v1/providers").json()["providers"][0]["recipient_revision"]
    result = client.post(f"{url}/conversations/{cid}/turns", json={
        "recipients": dict(primary=revision, vision=None, backup=cap["attachment_chat_backup"]), "model": "alpha",
        "run_id": str(uuid.uuid4()), "question": "解释合成题", "mode": "free",
        "response_format": "v4", "selected_source_ids": [], "provider": "hub",
    })
    assert calls and set(calls) == {"alpha"}
    assert "model_selection_invalid" in result.text


@pytest.mark.parametrize("phase", ["queued", "sending"])
def test_job_rechecks_same_provider_after_address_change(workspace, monkeypatch, phase):
    from backend.workspace.forge.jobs import ForgeJobManager

    client, url, pid = workspace
    bind(client, chat=(pid, "alpha"))
    calls = []

    def receive(request):
        calls.append(request.url)
        return httpx.Response(401)

    owner, entry = (ForgeJobManager, "_execute_job") if phase == "queued" else (adapters, "_run_openai_compat")
    original = getattr(owner, entry)
    changed = []

    async def replace_address(*args, **kwargs):
        with app.state.workspace.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE provider_configs SET base_url=? WHERE id=?", ("https://other.invalid/v1", pid))
        changed.append(True)
        return await original(*args, **kwargs)

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    monkeypatch.setattr(owner, entry, replace_address)
    jobs = url + "/forge/jobs"
    job = client.post(jobs, json={"kind": "study_book_outline", "payload": {
        "allow_free_generation": True, "extra_prompt": "解释合成题", "source_ids": [],
    }}).json()
    for _ in range(150):
        state = next(j for j in client.get(jobs).json() if j["id"] == job["id"])
        if state["state"] == "failed":
            break
        time.sleep(0.02)
    assert changed and not calls
    assert state["state"] == "failed" and "重新选择" in state["error_message"]
