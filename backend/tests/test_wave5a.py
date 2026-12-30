"""Wave 5A. Real Forge handlers, isolated workspace and in-memory transports."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import time

import httpx
import pytest

from backend import subscription
from backend.tests.test_quiz_cross_route import course, direct, mixed
from backend.workspace.forge import content_service, exam_service, flashcard_service, outline_router, quiz_budget
from backend.workspace.providers import adapters


EXAM = "# 陶艺\n\n## 一、简答题（每题 7 分，共 7 分）\n\n1. 请说明釉色变化的主要因素。\n\n## 参考答案\n\n1. 原卷密答标记\n"


MEDIA = {"interactive_html": "html-artifacts", "presentation": "presentations", "audio_overview": "audio-overviews"}


def media_answer(kind):
    if kind == "audio_overview":
        return json.dumps({"turns": [{"speaker": "host", "text": "瓷器是在高温下烧成的。"}]})
    if kind == "presentation":
        return json.dumps({"slides": [{"index": n, "layout": "cover" if n == 1 else "bullets",
                                       "title": "窑炉", "bullets": ["火候"]} for n in range(1, 5)]})
    return "<!DOCTYPE html><html><body><p>" + "观察釉色" * 40 + "</p></body></html>"


@pytest.fixture(params=["report", "mindmap", "flashcards", "exam_paper", *MEDIA])
def tool(request, mixed, monkeypatch):
    c = mixed
    c.kind = request.param
    c.path = c.kind if c.kind == "flashcards" else c.kind + "s"
    c.args.pop("counts")
    if c.kind in MEDIA:
        c.path = MEDIA[c.kind]
    if c.kind == "presentation":
        c.args["slide_count"] = 4
    if c.kind == "audio_overview":
        from backend.tests.test_v2_6d_multimedia import _make_valid_mp3_bytes
        from backend.workspace.forge import audio_service

        async def synth(*args, text, **kw):
            assert text == "瓷器是在高温下烧成的。"
            return _make_valid_mp3_bytes()

        monkeypatch.setattr(audio_service.tts_adapter, "synthesize_speech_bytes", synth)
    if c.kind == "interactive_html":
        c.args["auto_verify"] = False

    def encode(data):
        data = dict(data)
        if c.kind == "interactive_html":
            data["prompt"] = data.pop("extra_prompt")
        return data
    if c.kind == "flashcards":
        c.args["count"] = 1
    if c.kind == "exam_paper":
        c.path = "exams"
        c.args.update(quality_mode="fast")
    original = adapters.DEFAULT_HUB_TRANSPORT

    async def wire(req):
        if req.url.host == "api.deepseek.com":
            return await original.handle_async_request(req)
        assert req.url.host == "127.0.0.1" and req.headers["authorization"] == "Bearer offline-test-key"
        c.sends.append(json.loads(req.content))
        if getattr(c, "drop_first", False) and len(c.sends) == 1:
            raise httpx.ReadError("simulated interruption", request=req)
        content = "# 陶艺\n## 釉色\n- 纹样\n- 光泽\n## 烧制\n- 温度"
        if c.kind == "exam_paper":
            content = EXAM
        if c.kind == "flashcards":
            content = json.dumps({"cards": [
                dict(card_type="qa", front=f"批次{len(c.sends)}题目{i}", back="合成回答", tags=[])
                for i in range(25)], "has_more": False})
        if c.kind in MEDIA:
            content = media_answer(c.kind)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": content}}]})

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(wire))
    c.preview = lambda **kw: c.client.post(c.base + c.path + "/outline-preview", json=encode(dict(c.args, **kw)))

    def approve(**kw):
        preview = c.preview(**kw)
        assert preview.is_success, preview.text[:180]
        c.shown = preview.json()
        assert c.shown["request_body"]
        c.grant = dict(preview_id=c.shown["preview_id"], digest=c.shown["digest"], confirmed=True)
        result = c.client.post(c.base + c.path + "/outline-confirm", json=c.grant)
        assert result.is_success
        return dict(c.args, **kw, outline_confirmation=result.json()["confirmation"])

    c.approve = approve
    c.generate = lambda data: c.client.post(c.base + c.path + ("/generate" if c.kind == "flashcards" else ""), json=encode(data))
    c.local = {k: v for k, v in c.args.items() if k not in ("outline_selector", "grounding_strategy")}
    return c


def test_preview_wire_replay_and_batches(tool):
    c = tool
    cards = c.kind == "flashcards"
    payload = c.approve(**({"count": 26} if cards else {}))
    assert not c.raw and not c.sends and c.shown["skipped_source_count"] == 3
    out = c.generate(payload)
    assert out.is_success, out.text[:200]
    assert c.raw == [c.shown["request_body"].encode()]
    assert not any(t in c.raw[0].decode() for t in [*c.local_ids, "局部原文", "主材甲", "先修丙", ".pdf", "重点釉色"])
    assert len(c.sends) == (2 if cards else 1)
    for body in c.sends:
        assert "先修丙" in str(body) and "主材甲" in str(body) and "局部原文" not in str(body)
        assert "只提供给选材方" not in str(body)
    assert not c.generate(payload).is_success and len(c.raw) == 1


def test_strict_local_and_gap(tool):
    c = tool
    res = c.generate(dict(c.local, extra_prompt="只考第一章窑炉"))
    assert res.is_success, res.text[:200]
    assert "先修丙" in str(c.sends) and "主材甲" not in str(c.sends)
    assert c.generate(dict(c.local, extra_prompt="仅限第九章")).status_code == 422
    assert not c.raw and len(c.sends) == 1


def test_no_dispatch_on_preview_empty_cloud_and_required(tool, monkeypatch):
    c = tool
    res = c.client.post(c.base + "evidence-coverage", json=dict(
        c.local, tool_kind=c.kind, query_hint="只考第一章", budget_tier="extended"))
    assert res.is_success and res.json()["scope_source_count"] == 1
    assert sum(i["scope_excluded"] for i in res.json()["per_source_coverage"]) == 4
    assert not c.raw and not c.sends
    assert c.preview(extra_prompt="  ").json()["request_body"] is None
    assert c.generate(dict(c.args, extra_prompt="  ")).is_success
    data = dict(c.args, required_source_ids=c.local_ids[:1], extra_prompt="重点珊瑚白化")
    assert c.preview(**data).json()["request_body"] is None
    assert c.generate(data).is_success and "局部原文0" in str(c.sends[-1])
    monkeypatch.setattr(outline_router.policy, "CLOUD", True)
    assert not c.preview().is_success and not c.generate(c.args).is_success
    assert not c.raw and len(c.sends) == 2


@pytest.mark.parametrize("case", ["timeout", "gap", "complete_gap", "oversize", "invalid"])
def test_guarded_fallback(tool, monkeypatch, case):
    c = tool
    if case == "complete_gap":
        c.args["source_ids"] = ["a", "b"]
    data = c.approve()
    if case == "timeout":
        monkeypatch.setattr(outline_router, "TIMEOUT_SECONDS", .05)
        c.error = "late"
    elif case == "oversize":
        c.raw_response = httpx.Response(200, content=b"x" * 32769)
    elif case == "invalid":
        c.result = dict(primary_node_ids=["N9898"], dependency_node_ids=[], gap=False)
    else:
        c.result = dict(primary_node_ids=[], dependency_node_ids=[], gap=True)
    out = c.generate(data)
    assert len(c.raw) == 1
    if case in ("complete_gap", "oversize"):
        assert out.status_code == (422 if case == "complete_gap" else 502) and not c.sends
    else:
        assert out.is_success and len(c.sends) == 1 and "主材甲" in str(c.sends)
        if c.kind != "flashcards":
            assert out.json()["meta" if c.kind in MEDIA else "config"]["evidence_coverage"]["routing_reason"] == {
                "gap": "incomplete_catalog_gap_fallback", "timeout": "timeout", "invalid": "invalid_response"
            }[case]
    assert not c.generate(data).is_success and len(c.raw) == 1


@pytest.mark.parametrize("side", ["main", "selector", "snapshot", "relogin", "expiry"])
def test_inflight_invalidates_even_fallback(tool, monkeypatch, side):
    c = tool
    state = {"sub": "fixture", "client_id": "offline", "login_generation": "old"}
    if side == "relogin":
        monkeypatch.setattr(subscription, "grant", lambda: state)
        monkeypatch.setattr(outline_router.llm_bridge, "is_responses_available", lambda: True)
        c.args.update(provider_kind="codex_siwc", provider_id=None, recipient_revision=None, model="offline-sub")

    def revoke():
        if side == "relogin":
            state.update(login_generation="new")
        elif side == "expiry":
            now = time.monotonic()
            monkeypatch.setattr(outline_router, "time", type("Expired", (), {"monotonic": lambda: now + 125}))
        else:
            with c.store.transaction(write=True) as db:
                if side == "snapshot":
                    db.execute("UPDATE sources SET version=version+1 WHERE id=?", (c.local_ids[0],))
                else:
                    pid = (c.args if side == "main" else c.args["outline_selector"])["provider_id"]
                    db.execute("UPDATE provider_configs SET enabled=0 WHERE id=?", (pid,))

    c.error, c.mutate = "broken", revoke
    out = c.generate(c.approve())
    assert not out.is_success and len(c.raw) == 1 and not c.sends


@pytest.mark.parametrize("side", ["main", "selector"])
def test_dispatch_recheck(tool, monkeypatch, side):
    c = tool
    service = flashcard_service if c.kind == "flashcards" else exam_service if c.kind == "exam_paper" else content_service
    if c.kind in MEDIA:
        from backend.workspace.forge import html_service, llm_bridge
        service = html_service if c.kind == "interactive_html" else llm_bridge
    original = service.call_forge_llm_with_runtime

    async def revoke(*args, **kwargs):
        pid = (c.args if side == "main" else c.args["outline_selector"])["provider_id"]
        with c.store.transaction(write=True) as db:
            db.execute("UPDATE provider_configs SET api_key_encrypted='' WHERE id=?", (pid,))
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "call_forge_llm_with_runtime", revoke)
    out = c.generate(c.approve())
    assert not out.is_success and len(c.raw) == 1 and not c.sends


def test_cross_tool_and_concurrent_replay(tool):
    c = tool
    other = "mindmaps" if c.kind == "report" else "reports"
    preview = c.preview().json()
    wrong = c.client.post(c.base + other + "/outline-confirm", json={
        "preview_id": preview["preview_id"], "digest": preview["digest"], "confirmed": True})
    assert wrong.status_code == 409
    assert c.client.post(c.base + other, json=c.approve()).status_code == 409
    data = c.approve()
    assert not c.raw
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(c.generate, [data, data]))
    assert sorted(r.is_success for r in results) == [False, True]
    assert len(c.raw) == len(c.sends) == 1


@pytest.mark.parametrize("outcome", ["completed", "cancelled", "failed"])
def test_job_retry_recovery(tool, outcome, monkeypatch):
    c = tool
    payload = c.approve()
    if outcome == "cancelled":
        c.mutate = lambda: asyncio.current_task().cancel()
    if outcome == "failed":
        c.error = 503
    job = c.client.post(c.base + "jobs", json={"kind": c.kind, "payload": dict(payload, prompt=payload["extra_prompt"]) if c.kind == "interactive_html" else payload})
    assert job.is_success, job.text[:160]
    for _ in range(150):
        listing = c.client.get(c.base + "jobs")
        item = next(i for i in listing.json() if i["id"] == job.json()["id"])
        if item["state"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(.02)
    assert item["state"] == outcome, item.get("error_message")
    if outcome == "completed":
        assert item["evidence_coverage"]["routing_llm_calls"] == 1
    assert all(x not in listing.text for x in (payload["outline_confirmation"], "fake-selector-key",
                                               "只提供给选材方", "offline-test-key"))
    assert not c.client.post(c.base + "jobs/" + job.json()["id"] + "/retry", json={}).is_success
    monkeypatch.setattr(outline_router, "_tickets", {})
    assert c.generate(payload).status_code == 409 and len(c.raw) == 1
    assert len(c.sends) == int(outcome == "completed")


def test_main_budget_tiers_and_serialized_limit(tool, monkeypatch):
    c = tool
    observed = []
    check = quiz_budget.check_wire
    over = False

    def observe(body, plan, cfg=None, model=None):
        if model == c.args["model"]:
            observed.append((quiz_budget._ACTIVE.get().token_limit, plan.task_profile))
            if over:
                body = dict(body, tools=["超" * 700000])
        check(body, plan, cfg, model)

    monkeypatch.setattr(quiz_budget, "check_wire", observe)
    for tier, limit in (("standard", 200000), ("extended", 400000)):
        coverage = c.client.post(c.base + "evidence-coverage", json=dict(
            c.local, tool_kind=c.kind, budget_tier=tier, query_hint="重点釉色"))
        assert coverage.json()["budget_tokens"] == limit
        assert c.generate(c.approve(budget_tier=tier)).is_success
        assert observed[-1] == (limit, {"report": "long_document", "exam_paper": "long_document", "mindmap": "medium_content",
                                        "flashcards": "batched_list", "presentation": "long_document",
                                        "interactive_html": "code_artifact", "audio_overview": "batched_list"}[c.kind])
    over = True
    result = c.generate(c.local)
    assert result.status_code == 422 and len(c.sends) == len(c.raw) == 2


def test_subscription_final_envelope(tool, monkeypatch):
    from backend.tests.test_forge_transient_retry import _CATALOG, _completed_sse, _make_account

    c = tool
    account = dict(_make_account(), login_generation="offline")
    original = subscription.run_structured_response
    monkeypatch.setattr(subscription, "grant", lambda: account)
    monkeypatch.setattr(outline_router.llm_bridge, "is_responses_available", lambda: True)
    c.args.update(provider_kind="codex_siwc", provider_id=None, recipient_revision=None, model="gpt-6.2-sol")
    observed = []
    check = quiz_budget.check_wire

    def capture(body, plan, *args, **kwargs):
        if "input" in body:
            observed.append(body)
        check(body, plan, *args, **kwargs)

    def intercept(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        assert request.url.path.endswith("/responses")
        c.sends.append(json.loads(request.content))
        answer = EXAM if c.kind == "exam_paper" else "# 陶艺\n## 釉色\n- 纹样\n- 光泽\n## 烧制\n- 温度"
        if c.kind == "flashcards":
            answer = json.dumps({"cards": [dict(card_type="qa", front="考点", back="解答", tags=[])],
                                 "has_more": False})
        if c.kind in MEDIA:
            answer = media_answer(c.kind)
        return httpx.Response(200, content=_completed_sse(answer), headers={"content-type": "text/event-stream"})

    async def offline(**kwargs):
        return await original(account=account, transport=httpx.MockTransport(intercept), **kwargs)

    monkeypatch.setattr(quiz_budget, "check_wire", capture)
    monkeypatch.setattr(subscription, "run_structured_response", offline)
    res = c.generate(c.approve())
    assert res.is_success, res.text[:160]
    assert len(c.raw) == len(c.sends) == 1 and observed == c.sends
    assert ("text" in observed[0]) == (c.kind in ("flashcards", "presentation", "audio_overview"))


def test_strict_routed_intersection_and_invalid_primary(tool):
    c = tool
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='c'",
                   (json.dumps([dict(title="第四讲 陶轮", chunk_start=1, chunk_end=1, level=1)]),))
    c.args.update(source_ids=["a", "b", "c"], extra_prompt="仅限第四章第1页")
    c.result.update(primary_node_ids=["N1"], dependency_node_ids=[])
    assert c.generate(c.approve()).is_success
    assert "主材甲" in str(c.sends) and "连续次页乙" not in str(c.sends)
    c.result.update(primary_node_ids=["N1", "N3"])
    assert c.generate(c.approve()).status_code == 422 and len(c.sends) == 1


def test_business_fields_tampering_and_recovery(tool, monkeypatch):
    c = tool
    payload = c.approve()
    assert not c.generate(dict(payload, budget_tier="extended")).is_success
    payload = c.approve()
    assert not c.generate(dict(payload, outline_selector=dict(payload["outline_selector"], query="不同要求"))).is_success
    payload = c.approve()
    assert not c.generate(dict(payload, model="unknown")).is_success
    payload = c.approve()
    monkeypatch.setattr(outline_router, "_tickets", {})
    assert c.generate(payload).status_code == 409 and not c.raw and not c.sends


def test_main_retry_reuses_immutable_selection(tool, monkeypatch):
    from backend.workspace.forge import grounding, llm_bridge

    c = tool
    c.drop_first = True
    monkeypatch.setattr(llm_bridge, "_compute_retry_delay", lambda *_: 0)
    seen = []
    original = grounding.CourseEvidenceBundle.render_prompt_context

    def capture(bundle, *args, **kwargs):
        if isinstance(bundle.chunks, tuple) and bundle.chunks:
            seen.append(bundle.chunks)
        return original(bundle, *args, **kwargs)

    monkeypatch.setattr(grounding.CourseEvidenceBundle, "render_prompt_context", capture)
    res = c.generate(c.approve())
    assert res.is_success, res.text[:160]
    assert len(c.raw) == 1 and len(c.sends) == 2
    assert c.sends[0]["messages"] == c.sends[1]["messages"]
    assert [entry.source_id for entry in seen[-1]] == ["a", "a", "b"]
    assert all(t.source_version == 1 and t.locator_label and t.chunk_id for t in seen[-1])


def test_gateway_binds_main_independently(tool):
    from backend.workspace.providers.registry import get_provider_runtime

    c = tool
    with c.store.transaction(write=True) as conn:
        pid = c.args["provider_id"]
        conn.execute("UPDATE provider_configs SET extra_json=? WHERE id=?",
                     (json.dumps({"gateway_input": 80000}), pid))
        c.args.update(recipient_revision=get_provider_runtime(conn, pid).recipient_revision)
    cov = c.client.post(c.base + "evidence-coverage", json=dict(c.args, tool_kind=c.kind, budget_tier="extended"))
    assert cov.json()["budget_tokens"] == 80000 - 2048 - 4096 - 16384
    assert c.generate(c.approve(budget_tier="extended")).is_success
    assert len(c.raw) == len(c.sends) == 1


@pytest.mark.parametrize("model,context", [("gpt-4.1-mini", 200000), ("unknown-demo", 1000000)])
def test_small_or_unverified_window_stays_conservative(tool, model, context):
    c = tool
    provider = c.client.post("/api/v1/providers", json=dict(
        preset_id="openai", name="受限主模型", enabled=True, api_key="offline-test-key",
        base_url="http://127.0.0.1:1/v1", models=[dict(id=model, display_name="受限", context_window=context)]
    )).json()
    c.args.update(provider_id=provider["id"], recipient_revision=provider["recipient_revision"], model=model)
    limits = []
    for tier in ("standard", "extended"):
        res = c.client.post(c.base + "evidence-coverage", json=dict(c.args, tool_kind=c.kind, budget_tier=tier))
        assert res.json()["budget_tokens"] is None
        limits.append(res.json()["budget_chars"])
    assert 0 < limits[0] == limits[1] < 130000
    assert c.generate(c.approve(budget_tier="extended")).is_success
    assert len(c.raw) == len(c.sends) == 1 and c.sends[0]["model"] == model
