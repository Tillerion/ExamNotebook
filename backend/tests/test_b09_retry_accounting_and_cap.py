"""B09 regression tests: duplicate backup deduplication, stream_options stripping, hard HTTP cap, and exact attempts reconciliation."""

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
from backend.workspace.common import WorkspaceError
from backend.workspace.forge import llm_bridge
from backend.workspace.providers import adapters
from backend.workspace.providers.registry import ProviderModelEntry, ProviderRuntimeConfig


def _sse_openai(text: str = "合成回答") -> str:
    return (
        f"data: {json.dumps({'choices': [{'delta': {'content': text}}]})}\n\n"
        f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})}\n\n"
        "data: [DONE]\n\n"
    )


def _valid_quiz_json() -> str:
    return json.dumps(
        {
            "title": "B09 合成测验",
            "questions": [
                {
                    "type": "single_choice",
                    "stem": "下列哪项描述正确？",
                    "options": ["A. 选项一", "B. 选项二", "C. 选项三", "D. 选项四"],
                    "answer": "A",
                    "explanation": "A 为合成正确答案。",
                    "knowledge_point": "核心概念",
                    "difficulty": "medium",
                    "source_citation": "",
                }
            ],
        },
        ensure_ascii=False,
    )


@pytest.fixture
def b09_env(monkeypatch):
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
        nb = client.post("/api/v1/notebooks", json={"title": "B09 重试对账课程"}).json()["id"]
        p1 = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "custom_openai",
                "name": "OA-Primary",
                "base_url": "http://127.0.0.1:18939/v1",
                "api_key": "synth-oa",
                "models": [
                    {"id": "alpha", "display_name": "alpha", "enabled": True, "slots": ["chat", "reasoning"]},
                    {"id": "beta", "display_name": "beta", "enabled": True, "slots": ["chat", "reasoning"]},
                ],
            },
        ).json()
        # Separate provider record pointing to the exact same normalized endpoint + model
        p2_alias = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "custom_openai",
                "name": "OA-SameEndpointAlias",
                "base_url": "http://127.0.0.1:18939/v1/",
                "api_key": "synth-oa",
                "models": [
                    {"id": "alpha", "display_name": "alpha", "enabled": True, "slots": ["chat", "reasoning"]},
                ],
            },
        ).json()
        yield client, nb, p1, p2_alias


def test_b09_implicit_and_explicit_same_target_backup_deduplicated_while_distinct_backup_works(b09_env, monkeypatch):
    client, nb, p1, p2_same_key = b09_env
    # Third provider pointing to the exact same normalized endpoint + model, but with a DIFFERENT API key (multi-account failover)
    p3_diff_key = client.post(
        "/api/v1/providers",
        json={
            "preset_id": "custom_openai",
            "name": "OA-SecondAccount",
            "base_url": "HTTP://127.0.0.1:18939/v1/",
            "api_key": "synth-oa-second-key",
            "models": [
                {"id": "alpha", "display_name": "alpha", "enabled": True, "slots": ["chat", "reasoning"]},
            ],
        },
    ).json()
    hits: list[tuple[str, str]] = []

    def receive(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        model = body.get("model", "")
        hits.append((str(req.url), model))
        if len(hits) == 1:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai("备用成功"))

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))

    # 1. Explicit primary == explicit backup on same provider -> 1 HTTP hit only, NO failover!
    client.put(
        "/api/v1/providers/slots",
        json={
            "slots": [
                {"slot": "chat", "provider_id": p1["id"], "model_id": "alpha"},
                {"slot": "chat_backup", "provider_id": p1["id"], "model_id": "alpha"},
            ]
        },
    ).raise_for_status()
    cap_same = client.get("/api/v1/knowledge/provider").json()
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    r_same = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "b09 same provider same model",
            "mode": "free",
            "provider": "hub",
            "provider_id": p1["id"],
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {
                "primary": p1["recipient_revision"],
                "vision": None,
                "backup": cap_same["attachment_chat_backup"],
            },
        },
    )
    assert "event: error" in r_same.text
    assert len(hits) == 1

    # 2. P1-03: Separate provider row with SAME normalized endpoint + SAME API key + SAME model -> strictly 1 HTTP hit!
    hits.clear()
    client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat_backup", "provider_id": p2_same_key["id"], "model_id": "alpha"}]},
    ).raise_for_status()
    cap_alias = client.get("/api/v1/knowledge/provider").json()
    r_alias = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "b09 same endpoint same key alias",
            "mode": "free",
            "provider": "hub",
            "provider_id": p1["id"],
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {
                "primary": p1["recipient_revision"],
                "vision": None,
                "backup": cap_alias["attachment_chat_backup"],
            },
        },
    )
    assert "event: error" in r_alias.text
    assert len(hits) == 1

    # 3. URL normalization & implicit primary model key equivalence check (scheme/host case, default ports, trailing slash)
    from backend.workspace.providers.registry import get_provider_runtime

    with app.state.workspace.lease() as store, store.transaction(write=False) as conn:
        rt1 = get_provider_runtime(conn, p1["id"])
        rt2 = get_provider_runtime(conn, p2_same_key["id"])
    assert app.state.turn_service._normalized_target_key("hub", rt1, None, provider_id=p1["id"]) == (
        app.state.turn_service._normalized_target_key("hub", rt2, "alpha", provider_id=p2_same_key["id"])
    )
    assert app.state.turn_service._normalize_endpoint_url("HTTPS://API.Example.COM:443/v1/") == (
        app.state.turn_service._normalize_endpoint_url("https://api.example.com/v1")
    )
    assert app.state.turn_service._normalize_endpoint_url("http://127.0.0.1:80/v1/") == (
        app.state.turn_service._normalize_endpoint_url("http://127.0.0.1/v1")
    )
    assert app.state.turn_service._normalize_endpoint_url("http://127.0.0.1:18939/v1/") != (
        app.state.turn_service._normalize_endpoint_url("http://127.0.0.1:18940/v1/")
    )

    # 4. Positive control: distinct backup model 'beta' on same provider succeeds in 2 HTTP hits
    hits.clear()
    client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat_backup", "provider_id": p1["id"], "model_id": "beta"}]},
    ).raise_for_status()
    cap_diff = client.get("/api/v1/knowledge/provider").json()
    r_ok = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "b09 distinct backup model",
            "mode": "free",
            "provider": "hub",
            "provider_id": p1["id"],
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {
                "primary": p1["recipient_revision"],
                "vision": None,
                "backup": cap_diff["attachment_chat_backup"],
            },
        },
    )
    assert "event: completed" in r_ok.text
    assert [m for _, m in hits] == ["alpha", "beta"]

    # 5. P1-03 Positive control: SAME endpoint + DIFFERENT API key multi-account failover succeeds in 2 HTTP hits!
    hits.clear()
    client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat_backup", "provider_id": p3_diff_key["id"], "model_id": "alpha"}]},
    ).raise_for_status()
    cap_p3 = client.get("/api/v1/knowledge/provider").json()
    r_ok2 = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "b09 same endpoint different api key failover",
            "mode": "free",
            "provider": "hub",
            "provider_id": p1["id"],
            "model": "alpha",
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {
                "primary": p1["recipient_revision"],
                "vision": None,
                "backup": cap_p3["attachment_chat_backup"],
            },
        },
    )
    assert "event: completed" in r_ok2.text
    assert len(hits) == 2


def test_b09_non_search_stream_options_400_strips_field_and_recovers(b09_env, monkeypatch):
    client, nb, _p1, _p2 = b09_env
    ds = client.post(
        "/api/v1/providers",
        json={
            "preset_id": "deepseek",
            "name": "DS-Synth",
            "base_url": "http://127.0.0.1:18939/ds/v1",
            "api_key": "synth-ds",
            "models": [{"id": "deepseek-chat", "display_name": "ds", "enabled": True, "slots": ["chat"]}],
        },
    ).json()
    client.put(
        "/api/v1/providers/slots",
        json={"slots": [{"slot": "chat_backup", "provider_id": None, "model_id": ""}]},
    ).raise_for_status()

    seen_stream_options: list[bool] = []

    def receive(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        has_so = "stream_options" in body
        seen_stream_options.append(has_so)
        if has_so:
            return httpx.Response(400, json={"error": {"message": "unsupported parameter: stream_options"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai("去掉stream_options后成功"))

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
    resp = client.post(
        f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "stream_options non-search test",
            "mode": "free",
            "provider": "hub",
            "provider_id": ds["id"],
            "model": "deepseek-chat",
            "reasoning_effort": "high",
            "generation_params": {"temperature": 0.5, "max_tokens": 512},
            "selected_source_ids": [],
            "response_format": "v4",
            "recipients": {"primary": ds["recipient_revision"], "vision": None, "backup": None},
        },
    )
    assert "event: completed" in resp.text
    assert seen_stream_options == [True, False]


def test_b09_stacked_compat_and_transient_retries_capped_and_batch_attempts_reconciled(b09_env, monkeypatch):
    client, nb, p1, _p2 = b09_env

    # 3-item batch: item 0 hits stacked [400, 400, 504] repeatedly; items 1 & 2 succeed on 1st HTTP call.
    per_scope_hits: dict[str, int] = {"第一章": 0, "第二章": 0, "第三章": 0}
    total_http = {"n": 0}

    def receive(req: httpx.Request) -> httpx.Response:
        total_http["n"] += 1
        text = req.content.decode("utf-8", errors="ignore")
        for scope in ("第一章", "第二章", "第三章"):
            if scope in text:
                per_scope_hits[scope] += 1
                if scope == "第一章":
                    pos = (per_scope_hits[scope] - 1) % 3
                    if pos < 2:
                        return httpx.Response(400, json={"error": {"message": "bad param"}})
                    return httpx.Response(504, json={"error": {"message": "timeout"}})
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text=_sse_openai(_valid_quiz_json()),
                )
        raise AssertionError(f"Unexpected request payload: {text[:120]}")

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(receive))
    b_resp = client.post(
        f"/api/v1/notebooks/{nb}/forge/batches",
        json={
            "kind": "quiz",
            "split_mode": "per_scope",
            "scopes": ["第一章", "第二章", "第三章"],
            "shared_config": {
                "provider_kind": "hub",
                "provider_id": p1["id"],
                "model": "alpha",
                "recipient_revision": p1["recipient_revision"],
                "reasoning_effort": "high",
                "allow_free_generation": True,
                "counts": {"single_choice": 1},
            },
        },
    )
    assert b_resp.status_code == 201, b_resp.text
    bid = b_resp.json()["id"]

    for _ in range(150):
        st = client.get(f"/api/v1/notebooks/{nb}/forge/batches/{bid}").json()
        if st["status"] in ("completed", "partial_failed", "failed", "paused_error", "cancelled"):
            break
        time.sleep(0.02)

    assert st["status"] == "partial_failed"
    assert per_scope_hits["第一章"] <= adapters.DEFAULT_MAX_HTTP_ATTEMPTS
    assert per_scope_hits["第一章"] == adapters.DEFAULT_MAX_HTTP_ATTEMPTS
    assert per_scope_hits["第二章"] == 1
    assert per_scope_hits["第三章"] == 1
    # Exact reconciliation: reported attempts on EVERY item equals actual HTTP calls sent!
    assert st["items"][0]["attempts"] == per_scope_hits["第一章"]
    assert st["items"][1]["attempts"] == per_scope_hits["第二章"]
    assert st["items"][2]["attempts"] == per_scope_hits["第三章"]
    assert sum(it["attempts"] for it in st["items"]) == total_http["n"]


def test_b09_direct_forge_llm_call_records_exact_http_attempts_on_recovery_and_cap(monkeypatch):
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)
    cfg = ProviderRuntimeConfig(
        id="p-b09",
        preset_id="custom_openai",
        name="B09Lab",
        protocol="openai_compat",
        base_url="http://127.0.0.1:18939/v1",
        api_key="synth",
        enabled=True,
        models=(ProviderModelEntry(id="alpha", display_name="alpha", enabled=True, slots=["chat", "reasoning"]),),
    )
    target = llm_bridge.ForgeRuntimeTarget(kind="hub", cfg=cfg, model_id="alpha", reasoning_effort="high", display_label="B09Lab · alpha")

    # 1. Recover on 4th real HTTP call ([400, 400, 504] round 1 -> 200 on round 2)
    seq1 = {"n": 0}

    def recover_4th(req: httpx.Request) -> httpx.Response:
        seq1["n"] += 1
        if seq1["n"] in (1, 2):
            return httpx.Response(400, json={"error": {"message": "bad"}})
        if seq1["n"] == 3:
            return httpx.Response(504, json={"error": {"message": "timeout"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=_sse_openai('{"ok": true}'))

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(recover_4th))
    res = asyncio.run(
        llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions="sys",
            user_prompt="user",
            json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
            schema_name="b09_test",
        )
    )
    assert seq1["n"] == 4
    assert res.http_attempts == 4
    assert res.attempts_used == 2

    # 2. Endless [400, 400, 504] stops strictly at DEFAULT_MAX_HTTP_ATTEMPTS (6), never 9!
    seq2 = {"n": 0}

    def always_stack(req: httpx.Request) -> httpx.Response:
        seq2["n"] += 1
        if (seq2["n"] - 1) % 3 < 2:
            return httpx.Response(400, json={"error": {"message": "bad"}})
        return httpx.Response(504, json={"error": {"message": "timeout"}})

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(always_stack))
    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions="sys",
                user_prompt="user",
                json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
                schema_name="b09_test",
            )
        )
    assert seq2["n"] == adapters.DEFAULT_MAX_HTTP_ATTEMPTS
    assert getattr(exc_info.value, "http_attempts", 0) == seq2["n"]


def test_b09_presend_validation_zero_http_nested_budget_chain_and_responses_accounting(monkeypatch):
    """P2-03: pre-send 422/401 must report http_attempts=0, 3-level parent budgets must propagate, and SIWC chat must account."""
    from backend import subscription
    from backend.workspace.knowledge import provider as kprov

    # 1. Pre-send disabled model 422 -> 0 real HTTP hits and exc.http_attempts == 0
    hits = {"n": 0}
    monkeypatch.setattr(
        adapters,
        "DEFAULT_HUB_TRANSPORT",
        httpx.MockTransport(lambda req: (hits.__setitem__("n", hits["n"] + 1), httpx.Response(200))[1]),
    )
    disabled_cfg = ProviderRuntimeConfig(
        id="p-off",
        preset_id="custom_openai",
        name="OffLab",
        protocol="openai_compat",
        base_url="http://127.0.0.1:18939/v1",
        api_key="synth",
        enabled=True,
        models=(ProviderModelEntry(id="off_m", display_name="off_m", enabled=False, slots=["chat"]),),
    )
    target = llm_bridge.ForgeRuntimeTarget(kind="hub", cfg=disabled_cfg, model_id="off_m", display_label="OffLab · off_m")
    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions="sys",
                user_prompt="user",
            )
        )
    assert exc_info.value.status == 422
    assert hits["n"] == 0
    assert getattr(exc_info.value, "http_attempts", None) == 0

    # 2. 3-level nested HttpAttemptBudget propagates record_http all the way to root
    with adapters.bind_http_attempt_budget(max_attempts=0) as root_b:
        with adapters.bind_http_attempt_budget(max_attempts=10) as mid_b:
            with adapters.bind_http_attempt_budget(max_attempts=4) as leaf_b:
                leaf_b.record_http()
                leaf_b.record_http(is_compat_retry=True)
    assert leaf_b.http_attempts == 2 and leaf_b.compat_retries == 1
    assert mid_b.http_attempts == 2 and mid_b.compat_retries == 1
    assert root_b.http_attempts == 2 and root_b.compat_retries == 1

    # 3. Codex SIWC chat provider accounts into current_http_attempt_budget()
    acc = {
        "sub": "alice",
        "client_id": "c1",
        "login_generation": "gen-b09",
        "access_token": "tok-b09",
        "expires_at": time.time() + 3600,
    }
    monkeypatch.setattr(subscription, "grant", lambda: acc)

    async def fake_sr(**kwargs):
        return subscription.ResponsesResult(
            model="synth-sub",
            output_text="订阅回答",
            elapsed_ms=5,
            input_tokens=5,
            output_tokens=5,
        )

    monkeypatch.setattr(subscription, "run_structured_response", fake_sr)
    with adapters.bind_http_attempt_budget(max_attempts=6) as sub_budget:
        draft = asyncio.run(
            kprov.generate_answer(
                "测试订阅计数",
                "free",
                [],
                provider="responses",
                selected_model="synth-sub",
                response_format="v4",
                grant_loader=lambda: acc,
            )
        )
    assert draft.raw_text == "订阅回答"
    assert sub_budget.http_attempts == 1
