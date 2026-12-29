"""B03 regression tests: disabled models and providers must never receive outbound requests."""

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

from backend.app import app
from backend.workspace import learning_profile as lp
from backend.workspace.common import WorkspaceError
from backend.workspace.forge import batch_service, jobs
from backend.workspace.providers import adapters
from backend.workspace.providers.registry import (
    ProviderModelEntry,
    ProviderRuntimeConfig,
    resolve_slot_runtime,
)


def _sse_openai(text: str = "合成回答") -> str:
    return (
        f"data: {json.dumps({'choices': [{'delta': {'content': text}}]})}\n\n"
        f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})}\n\n"
        "data: [DONE]\n\n"
    )


@pytest.fixture
def b03_env(monkeypatch):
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
        nb = client.post("/api/v1/notebooks", json={"title": "B03 合成课程"}).json()["id"]
        prov = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "custom_openai",
                "name": "LabOA",
                "base_url": "http://127.0.0.1:18939/v1",
                "api_key": "synthetic-only",
                "models": [
                    {"id": "alpha", "display_name": "alpha", "enabled": True, "slots": ["chat", "reasoning"]},
                    {"id": "alt", "display_name": "alt", "enabled": True, "slots": ["chat", "reasoning"]},
                    {"id": "eye", "display_name": "eye", "enabled": True, "supports_vision": True, "slots": ["chat", "vision"]},
                    {"id": "off_m", "display_name": "off_m", "enabled": False, "slots": ["chat", "reasoning"]},
                ],
            },
        ).json()
        yield client, nb, prov["id"]


def _disable_single_model(client: TestClient, pid: str, target_model: str) -> str:
    provs = client.get("/api/v1/providers").json()["providers"]
    prov = next(p for p in provs if p["id"] == pid)
    updated_models = [
        {**m, "enabled": (False if m["id"] == target_model else m["enabled"])}
        for m in prov["models"]
    ]
    patched = client.patch(f"/api/v1/providers/{pid}", json={"models": updated_models})
    patched.raise_for_status()
    return patched.json()["recipient_revision"]


def test_b03_stale_and_direct_disabled_model_blocked_with_zero_http(b03_env, monkeypatch):
    client, nb, pid = b03_env
    hits: list[str] = []

    def receive(request: httpx.Request) -> httpx.Response:
        hits.append(json.loads(request.content).get("model", ""))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai())

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    old_rev = next(p for p in client.get("/api/v1/providers").json()["providers"] if p["id"] == pid)["recipient_revision"]
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]

    # Disable 'alt' after UI already loaded old_rev
    new_rev = _disable_single_model(client, pid, "alt")

    # 1. Stale chat turn carrying old revision & disabled model -> 422, 0 HTTP
    r_stale = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "stale disabled",
            "mode": "free",
            "provider": "hub",
            "provider_id": pid,
            "model": "alt",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": old_rev, "vision": None, "backup": None},
        },
    )
    assert r_stale.status_code == 422
    assert hits == []

    # 2. Direct chat turn with fresh revision targeting disabled model -> 422, 0 HTTP
    r_direct = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "direct disabled",
            "mode": "free",
            "provider": "hub",
            "provider_id": pid,
            "model": "off_m",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": new_rev, "vision": None, "backup": None},
        },
    )
    assert r_direct.status_code == 422
    assert hits == []

    # 3. Direct Forge report & job targeting disabled model -> 422, 0 HTTP
    r_rep = client.post(
        f"/api/v1/notebooks/{nb}/forge/reports",
        json={
            "provider_kind": "hub",
            "provider_id": pid,
            "model": "off_m",
            "recipient_revision": new_rev,
            "allow_free_generation": True,
            "extra_prompt": "report",
            "source_ids": [],
        },
    )
    assert r_rep.status_code == 422
    assert hits == []

    # 4. Direct Playground stream targeting disabled model -> 422, 0 HTTP
    r_pg = client.post(
        "/api/v1/playground/stream",
        json={"provider_id": pid, "model": "off_m", "prompt": "hi"},
    )
    assert r_pg.status_code == 422
    assert hits == []

    # 5. Direct adapter call with disabled model entry -> 422, 0 HTTP
    cfg = ProviderRuntimeConfig(
        id=pid,
        preset_id="custom_openai",
        name="LabOA",
        protocol="openai_compat",
        base_url="http://127.0.0.1:18939/v1",
        api_key="synthetic-only",
        enabled=True,
        models=(ProviderModelEntry(id="off_m", display_name="off_m", enabled=False),),
    )
    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            adapters.run_hub_completion(
                cfg,
                model="off_m",
                instructions="sys",
                user_prompt="hi",
                transport=httpx.MockTransport(receive),
            )
        )
    assert exc_info.value.status == 422
    assert exc_info.value.code == "model_selection_invalid"
    assert hits == []

    # 6. Positive control: enabled model 'alpha' succeeds
    r_ok = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "valid enabled",
            "mode": "free",
            "provider": "hub",
            "provider_id": pid,
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": new_rev, "vision": None, "backup": None},
        },
    )
    assert r_ok.status_code == 200
    assert "event: completed" in r_ok.text
    assert hits == ["alpha"]


def test_b03_disabled_slots_backup_vision_reasoning_memory_and_provider_toggle(b03_env, monkeypatch):
    client, nb, pid = b03_env
    hits: list[str] = []

    def receive(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content).get("model", "")
        hits.append(model)
        if model == "alpha":
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai())

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))

    # Bind vision, chat_backup, reasoning, memory all to disabled model 'off_m'
    client.put(
        "/api/v1/providers/slots",
        json={
            "slots": [
                {"slot": "chat", "provider_id": pid, "model_id": "alpha"},
                {"slot": "chat_backup", "provider_id": pid, "model_id": "off_m"},
                {"slot": "vision", "provider_id": pid, "model_id": "off_m"},
                {"slot": "reasoning", "provider_id": pid, "model_id": "off_m"},
                {"slot": "memory", "provider_id": pid, "model_id": "off_m"},
            ]
        },
    ).raise_for_status()

    # resolve_slot_runtime must refuse disabled models across all slots
    with app.state.workspace.lease() as store, store.transaction(write=False) as conn:
        assert resolve_slot_runtime(conn, "chat")[1] == "alpha"
        assert resolve_slot_runtime(conn, "chat_backup") is None
        assert resolve_slot_runtime(conn, "vision") is None
        assert resolve_slot_runtime(conn, "reasoning") is None
        assert resolve_slot_runtime(conn, "memory") is None
        assert lp.resolve_memory_llm_target(conn) is None

    # Provider capability must not claim hub_vision_available when vision slot is disabled
    cap = client.get("/api/v1/knowledge/provider").json()
    assert cap["hub_vision_available"] is False
    assert cap["attachment_vision_helper"] is None
    assert cap["attachment_chat_backup"] is None

    # Primary hits 429 -> disabled chat_backup must NOT receive any HTTP request
    rev = next(p for p in client.get("/api/v1/providers").json()["providers"] if p["id"] == pid)["recipient_revision"]
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    r_turn = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "backup disabled test",
            "mode": "free",
            "provider": "hub",
            "provider_id": pid,
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": rev, "vision": None, "backup": None},
        },
    )
    assert "event: error" in r_turn.text
    assert hits == ["alpha"]

    # Forge batch with disabled reasoning slot -> 422, 0 new HTTP requests
    hits.clear()
    r_batch = client.post(
        f"/api/v1/notebooks/{nb}/forge/batches",
        json={
            "kind": "report",
            "split_mode": "per_scope",
            "scopes": ["第1章"],
            "shared_config": {"allow_free_generation": True},
        },
    )
    assert r_batch.status_code == 422
    assert hits == []

    # Whole provider disabled -> new chat & forge both blocked with 0 HTTP requests
    client.patch(f"/api/v1/providers/{pid}", json={"enabled": False}).raise_for_status()
    r_whole_chat = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "whole provider off",
            "mode": "free",
            "provider": "hub",
            "provider_id": pid,
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": rev, "vision": None, "backup": None},
        },
    )
    assert r_whole_chat.status_code == 422
    assert hits == []


@pytest.mark.parametrize("disable_scope", ["single_model", "whole_provider"])
def test_b03_queued_forge_job_aborts_when_disabled_before_dispatch(b03_env, monkeypatch, disable_scope):
    client, nb, pid = b03_env
    hits: list[str] = []

    def receive(request: httpx.Request) -> httpx.Response:
        hits.append(json.loads(request.content).get("model", ""))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai())

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    rev = next(p for p in client.get("/api/v1/providers").json()["providers"] if p["id"] == pid)["recipient_revision"]

    orig_exec = jobs.ForgeJobManager._execute_job
    mutated = {"done": False}

    async def disable_before_exec(self, manager, rec, parsed_req):
        if not mutated["done"]:
            mutated["done"] = True
            with manager.lease() as store, store.transaction(write=True) as conn:
                if disable_scope == "whole_provider":
                    conn.execute("UPDATE provider_configs SET enabled = 0 WHERE id = ?", (pid,))
                else:
                    row = conn.execute("SELECT models_json FROM provider_configs WHERE id = ?", (pid,)).fetchone()
                    models = json.loads(row["models_json"])
                    for m in models:
                        if m["id"] == "alpha":
                            m["enabled"] = False
                    conn.execute(
                        "UPDATE provider_configs SET models_json = ? WHERE id = ?",
                        (json.dumps(models, ensure_ascii=False), pid),
                    )
        return await orig_exec(self, manager, rec, parsed_req)

    monkeypatch.setattr(jobs.ForgeJobManager, "_execute_job", disable_before_exec)
    job = client.post(
        f"/api/v1/notebooks/{nb}/forge/jobs",
        json={
            "kind": "report",
            "payload": {
                "provider_kind": "hub",
                "provider_id": pid,
                "model": "alpha",
                "recipient_revision": rev,
                "allow_free_generation": True,
                "extra_prompt": "queued disable test",
                "source_ids": [],
            },
        },
    ).json()

    for _ in range(150):
        state = next(j for j in client.get(f"/api/v1/notebooks/{nb}/forge/jobs").json() if j["id"] == job["id"])
        if state["state"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.02)
    assert mutated["done"] is True
    assert state["state"] == "failed"
    assert hits == []


def test_b03_tts_explicit_slot_opt_in_preserved_while_embeddings_and_mistake_import_block_disabled(
    b03_env, monkeypatch
):
    client, nb, pid = b03_env
    hits: list[str] = []

    def receive(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai())

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))

    # 1. P1-01: explicit TTS slot opt-in must still resolve even when model checkbox is disabled in catalog
    tts_prov = client.post(
        "/api/v1/providers",
        json={
            "preset_id": "openrouter",
            "name": "OR-TTS",
            "base_url": "http://127.0.0.1:18939/or/v1",
            "api_key": "synth-or",
            "models": [
                {
                    "id": "openai/gpt-audio-mini",
                    "display_name": "GPT Audio Mini",
                    "enabled": False,
                    "output_modalities": ["audio"],
                    "slots": ["tts"],
                }
            ],
        },
    ).json()
    client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "tts", "provider_id": tts_prov["id"], "model_id": "openai/gpt-audio-mini"}]},
    ).raise_for_status()
    with app.state.workspace.lease() as store, store.transaction(write=False) as conn:
        resolved_tts = resolve_slot_runtime(conn, "tts")
        assert resolved_tts is not None
        assert resolved_tts[0].id == tts_prov["id"]
        assert resolved_tts[1] == "openai/gpt-audio-mini"

    # 2. P2-01a: run_hub_embeddings directly blocks disabled model with 422 and 0 HTTP
    emb_cfg = ProviderRuntimeConfig(
        id=pid,
        preset_id="custom_openai",
        name="LabOA",
        protocol="openai_compat",
        base_url="http://127.0.0.1:18939/v1",
        api_key="synthetic-only",
        enabled=True,
        models=(ProviderModelEntry(id="emb-off", display_name="emb-off", enabled=False, slots=["embedding"]),),
    )
    with pytest.raises(WorkspaceError) as emb_exc:
        asyncio.run(
            adapters.run_hub_embeddings(
                emb_cfg,
                model="emb-off",
                texts=["hello"],
                transport=httpx.MockTransport(receive),
            )
        )
    assert emb_exc.value.status == 422
    assert emb_exc.value.code == "model_selection_invalid"
    assert hits == []

    # 3. P2-01b: chat_mistake_import explicitly targeting disabled model returns 422 with 0 HTTP (no silent switch)
    rev = next(p for p in client.get("/api/v1/providers").json()["providers"] if p["id"] == pid)["recipient_revision"]
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    turn_resp = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "求解极限",
            "mode": "free",
            "provider": "hub",
            "provider_id": pid,
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": rev, "vision": None, "backup": None},
        },
    )
    assert "event: completed" in turn_resp.text
    msgs = client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json()
    hits.clear()
    ext_resp = client.post(
        f"/api/v1/notebooks/{nb}/forge/mistakes/extract-from-turn",
        json={
            "conversation_id": cid,
            "user_message_id": msgs[0]["id"],
            "assistant_message_id": msgs[1]["id"],
            "provider_id": pid,
            "model": "off_m",
        },
    )
    assert ext_resp.status_code == 422
    assert ext_resp.json()["detail"]["code"] == "model_selection_invalid"
    assert hits == []
