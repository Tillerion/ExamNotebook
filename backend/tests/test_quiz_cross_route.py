"""e2453 cross-channel contract, synthetic credentials, HTTP transport intercepted in memory."""
import asyncio
import gzip
from concurrent.futures import ThreadPoolExecutor
import json

import httpx
import pytest

from pathlib import Path
from types import SimpleNamespace

from backend import subscription
from backend.tests.test_quiz_outline_router import course, _make_mcq
from backend.workspace.providers import local_cli
from backend.workspace.forge import outline_router
from backend.workspace.providers import adapters


@pytest.fixture
def direct(course, monkeypatch):
    c = course
    cfg = c.client.post("/api/v1/providers", json=dict(preset_id="deepseek", name="直连模拟",
        api_key="fake-selector-key", enabled=True)).json()
    c.args.update(outline_selector=dict(provider_id=cfg["id"], recipient_revision=cfg["recipient_revision"],
                                       model="deepseek-flash", query="只提供给选材方的要求"))
    original = adapters.DEFAULT_HUB_TRANSPORT
    c.raw = []
    c.response_model = "deepseek-flash"

    async def wire(req):
        if req.url.port == 3:
            assert req.headers["authorization"] == "Bearer fake-critic"
            c.blind.append(json.loads(req.content))
            answer = {"solved":[{"question_number":1, "blind_answer":"A", "has_stem_flaw":False, "stem_flaw":""}]}
            return httpx.Response(200, json={"choices":[{"finish_reason":"stop",
                "message":{"content":json.dumps(answer)}}]})
        if req.url.host == "127.0.0.1":
            return await original.handle_async_request(req)
        assert str(req.url)=="https://api.deepseek.com/v1/chat/completions"
        assert req.headers["authorization"] == "Bearer fake-selector-key"
        assert not any("subscription" in key or "cookie" in key or "account" in key for key in req.headers)
        assert req.headers["accept-encoding"] == "identity"
        c.raw.append(req.content)
        c.routes.append(json.loads(req.content))
        if c.mutate:
            c.mutate()
        if c.error=="late":
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                pass
        if hasattr(c, "raw_response"):
            return c.raw_response
        if type(c.error) is int:
            return httpx.Response(c.error, headers={"location":"https://example.invalid"})
        return httpx.Response(200,json={"model":c.response_model, "choices":[{"finish_reason":"stop",
            "message":{"role":"assistant","content":c.error if c.error=="broken" else json.dumps(c.result)}}]})

    monkeypatch.setattr(adapters,"DEFAULT_HUB_TRANSPORT",httpx.MockTransport(wire))
    c.preview = lambda **kw: c.client.post(c.base+"quizzes/outline-preview",json={**c.args,**kw})
    def approve(**kw):
        res = c.preview(**kw)
        assert res.is_success, res.text[:220]
        c.shown = res.json()
        assert c.shown["request_body"]
        grant = c.client.post(c.base+"quizzes/outline-confirm",json={
            "preview_id":c.shown["preview_id"],"digest":c.shown["digest"],"confirmed":True})
        assert grant.is_success, grant.text[:200]
        return dict(c.args, **kw, outline_confirmation=grant.json()["confirmation"])
    c.approve = approve
    c.generate = lambda payload: c.client.post(c.base+"quizzes",json=payload)
    return c


def test_requires_separate_grant_no_legacy_route(course):
    out=course.client.post(course.base+"quizzes",json=course.args)
    assert not out.is_success and not course.routes and not course.sends


def test_preview_and_wire_same_bytes(direct):
    c=direct
    payload=c.approve()
    assert not c.routes and not c.sends
    out=c.generate(payload)
    assert out.is_success, out.text[:250]
    assert c.raw == [c.shown["request_body"].encode("utf8")]
    assert not any(x in str(c.shown) for x in ("主材甲","先修丙","连续次页乙","越界丁","fake-selector-key",
                                               "offline-test-key","第四章 釉色.pdf","重点釉色","private","gap_reason"))
    body=c.routes[0]
    assert body["model"]=="deepseek-flash" and body["max_tokens"]==512 and "tools" not in body
    assert "只提供给选材方的要求" in str(body) and "只提供给选材方的要求" not in str(c.sends)
    assert len(c.sends)==1 and "先修丙" in str(c.sends) and "越界丁" not in str(c.sends)
    assert not c.generate(payload).is_success and len(c.raw)==1 and len(c.sends)==1


@pytest.mark.parametrize("unit",["章","讲"])
def test_chapter_and_lecture_are_not_one_index(unit):
    from backend.workspace.forge.local_scope import route_scope
    entries = [dict(id=str(i), filename=f"第七{s} 风力.pdf", all_rows=[
        dict(ordinal=1, id=str(i), locator_json='{"page":1}', text=f"第七{s} 风力\n{s}内容")])
        for i,s in enumerate(["章","讲"])]
    scope=route_scope(entries, {}, "仅限第七"+unit)
    assert [e["id"] for e in scope.entries]==[str("章讲".index(unit))]


@pytest.mark.parametrize("case",["valid","missing","section","unproven","page_limit","new_heading"])
def test_local_continuation_after_end(direct,case):
    c=direct
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='a'", (json.dumps([
            dict(title="第四章 釉色",chunk_start=1,chunk_end=1,level=1)]),))
        db.execute("UPDATE source_chunks SET text='反应过程如下：' WHERE source_id='a' AND ordinal=1")
        next_text={"section":"第二节 其他证据","unproven":"无关主题证据",
                   "new_heading":"（续上页）后续证据\nSection 2 New topic"}.get(case,"（续上页）后续证据")
        db.execute("UPDATE source_chunks SET text=?,locator_json=? WHERE source_id='a' AND ordinal=2",
                   (next_text,json.dumps({"kind":"pdf","page":3 if case=="missing" else 2})))
    args = {"extra_prompt":"重点第1页"} if case == "page_limit" else {}
    out=c.generate(c.approve(**args))
    assert out.is_success
    assert next_text not in c.raw[0].decode()
    assert (next_text.splitlines()[0] in str(c.sends)) == (case=="valid")
    if case=="valid":
        assert str(c.sends).count(next_text)==1 and "第 2 页" in str(c.sends)


@pytest.mark.parametrize("role", ["main", "selector", "critic"])
@pytest.mark.parametrize("when", ["before", "late"])
def test_mutation_aborts_even_before_fallback(direct, role, when):
    c = direct
    if role == "critic":
        assert not c.preview(quality_mode="deep").is_success
        cfg = c.client.post("/api/v1/providers", json=dict(preset_id="openai", name="独立审题",
            base_url="http://127.0.0.1:1/v1", api_key="fake-critic", enabled=True,
            models=[dict(id="critic", display_name="审题")])).json()
        c.args.update(quality_mode="deep", critic_provider_kind="hub", critic_provider_id=cfg["id"],
                      critic_recipient_revision=cfg["recipient_revision"], critic_model="critic")
    payload = c.approve()
    if role == "critic":
        assert "独立审题" in c.shown["recipients"]["critic"]
        assert "审题" not in c.shown["request_body"]
    pid = {"main": c.args["provider_id"], "selector": c.args["outline_selector"]["provider_id"],
           "critic": c.args.get("critic_provider_id")}[role]

    def revoke():
        with c.store.transaction(write=True) as db:
            db.execute("UPDATE provider_configs SET enabled=0 WHERE id=?", (pid,))
    if when == "before":
        revoke()
    else:
        c.error, c.mutate = "broken", revoke
    assert not c.generate(payload).is_success
    assert len(c.raw) == int(when == "late") and not c.sends


@pytest.mark.parametrize("change", ["query", "model", "main", "scope", "strategy", "restart", "ttl", "source"])
def test_changed_or_expired_confirmation(direct, change, monkeypatch):
    c = direct
    data = c.approve()
    if change == "query":
        data["outline_selector"]["query"] = "新要求"
    elif change == "model":
        data["outline_selector"]["model"] = "auto"
    elif change == "main":
        data["recipient_revision"] = "other"
    elif change == "scope":
        data["source_ids"] = ["a", "b"]
    elif change == "strategy":
        data["grounding_strategy"] = "local_scope"
    elif change == "restart":
        outline_router._tickets.clear()
    elif change == "ttl":
        key = data["outline_confirmation"]
        ticket = outline_router._tickets[key]
        monkeypatch.setitem(outline_router._tickets, key, (0, *ticket[1:]))
    else:
        with c.store.transaction(write=True) as db:
            db.execute("UPDATE source_chunks SET text='新正文' WHERE source_id='a'")
    assert not c.generate(data).is_success
    assert not c.raw and not c.sends


@pytest.mark.parametrize("mode", ["instant", "mock"])
def test_concurrent_replay_one_send(direct, mode):
    c = direct
    # Fixed mock quizzes do not use the instant-session generation lock.
    data = c.approve(mode=mode)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(c.generate, [data, data]))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert len(c.raw) == len(c.sends) == 1


def test_response_model_mismatch_aborts(direct):
    direct.response_model = "other"
    assert direct.generate(direct.approve()).status_code == 409
    assert len(direct.raw) == 1 and not direct.sends


@pytest.mark.parametrize("kind", ["agy_cli", "codex_siwc", "relogin"])
def test_independent_main_with_separate_headers_and_budget(direct, kind, monkeypatch):
    c = direct
    account = {"sub":"fixture", "client_id":"simulated", "login_generation":"one"}
    monkeypatch.setattr(subscription, "grant", lambda: account)
    answer = json.dumps({"title":"陶艺", "questions":[_make_mcq(1)]}, ensure_ascii=False)
    if kind == "agy_cli":
        async def fake(**kw):
            c.sends.append(kw["user_prompt"])
            assert kw["model"] == "gemini-4-neon"
            return {"output_text": answer}
        monkeypatch.setattr(local_cli, "local_cli_launch_path", lambda *_: Path("offline.exe"))
        monkeypatch.setattr(local_cli, "_require_launch_path", lambda *_: Path("offline.exe"))
        monkeypatch.setattr(local_cli, "DEFAULT_LOCAL_CLI_RUNNER", fake)
        cfg = c.client.post("/api/v1/providers", json=dict(preset_id="agy_cli", name="模拟", enabled=True)).json()
        c.args.update(provider_id=cfg["id"], recipient_revision=cfg["recipient_revision"],
                      model="gemini-4-neon", budget_tier="extended")
    else:
        async def fake(**kw):
            c.sends.append(kw["input_items"])
            return SimpleNamespace(output_text=answer, model=kw["selected_model"])
        monkeypatch.setattr(outline_router.llm_bridge, "is_responses_available", lambda: True)
        monkeypatch.setattr(subscription, "run_structured_response", fake)
        c.args.update(provider_kind="codex_siwc", provider_id=None, recipient_revision=None, model="offline-sub")
        if kind == "relogin":
            c.mutate = lambda: account.update(login_generation="two")
    out = c.generate(c.approve())
    assert len(c.raw) == 1
    if kind == "relogin":
        assert out.status_code == 401 and not c.sends
    else:
        assert out.is_success, out.text[:300]
        coverage = out.json()["config"]["evidence_coverage"]
        assert coverage["routing_model"] == "deepseek-flash" and len(c.sends) == 1
        if kind == "agy_cli":
            assert coverage["budget_tokens"] == 400000
        else:
            assert (coverage["budget_tokens"] or 0) < 200000


@pytest.mark.parametrize("primary", [["N1"], ["N3"], ["N1", "N3"]])
def test_strict_same_number_intersect_each_node(direct, primary):
    c = direct
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='c'",
                   (json.dumps([dict(title="第四讲 陶轮",chunk_start=1,chunk_end=1,level=1)]),))
    c.result.update(primary_node_ids=primary, dependency_node_ids=[])
    out = c.generate(c.approve(extra_prompt="仅限第四章第1页"))
    assert len(c.raw) == 1
    if primary == ["N1"]:
        assert out.is_success and "主材甲" in str(c.sends)
        assert "连续次页乙" not in str(c.sends) and "越界丁" not in str(c.sends)
    else:
        assert out.status_code == 422 and not c.sends


def test_request_both_units_requires_both():
    from backend.workspace.forge.local_scope import route_scope
    rows = [dict(id=str(i), filename=f"第七{s} {name}.pdf", all_rows=[
        dict(ordinal=1, id=str(i), locator_json='{"page":1}', text=f"第七{s} {name}\n{s}内容")])
        for i, (s, name) in enumerate([("章", "珊瑚"), ("讲", "海风")])]
    scope = route_scope(rows, {}, "仅限第七章和第七讲")
    assert not scope.gaps and len(scope.entries) == 2
    assert route_scope(rows[:1], {}, "仅限第七章和第七讲").gaps


def test_ineligible_and_sensitive_requests(direct):
    c = direct
    cfg = c.client.post("/api/v1/providers", json=dict(preset_id="deepseek", name="自定义代理",
        base_url="http://127.0.0.1:1/v1", api_key="fake-key", enabled=True)).json()
    selector = c.args["outline_selector"]
    assert not c.preview(outline_selector=dict(selector, provider_id=cfg["id"],
                         recipient_revision=cfg["recipient_revision"])).is_success
    for query in ("C:/private/course.pdf", "第四章 釉色.pdf", "学号 07123456", "a@example.com"):
        assert not c.preview(outline_selector=dict(selector, query=query)).is_success
    assert not c.raw and not c.sends


def test_no_confirm_or_send_for_only_page_hints(direct):
    c = direct
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='a'",
                   (json.dumps([dict(title="页内短摘", is_page_hint=True,chunk_start=1,chunk_end=1,level=3)]),))
    assert c.preview(source_ids=["a"]).json()["reason"] == "scan_local_only"
    assert not c.raw and not c.sends


def test_deep_review_sends_three_distinct_bodies(direct):
    c = direct
    c.blind = []
    selector = c.args["outline_selector"]
    assert not c.preview(quality_mode="deep", critic_provider_kind="hub",
                         critic_provider_id=selector["provider_id"], critic_model=selector["model"],
                         critic_recipient_revision=selector["recipient_revision"]).is_success
    cfg = c.client.post("/api/v1/providers", json=dict(preset_id="openai", name="离线审题",
        base_url="http://127.0.0.1:3/v1", api_key="fake-critic", enabled=True,
        models=[dict(id="critic", display_name="审题")])).json()
    payload = c.approve(quality_mode="deep", critic_provider_kind="hub", critic_provider_id=cfg["id"],
                        critic_recipient_revision=cfg["recipient_revision"], critic_model="critic",
                        blueprint={"target_kind":"quiz"})
    out = c.generate(payload)
    assert out.is_success, out.text[:220]
    assert len(c.blind) == len(c.raw) == 1
    assert "主材甲" in str(c.blind) and "主材甲" in str(c.sends)
    assert "只提供给选材方的要求" not in str(c.blind + c.sends)
    assert "只提供给选材方的要求" not in out.text and payload["outline_confirmation"] not in out.text


def test_generated_slide_fallback_is_local_only(direct):
    c = direct
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='a'",
                   (json.dumps([dict(title="第 1 页：主材甲", chunk_start=1,chunk_end=1,level=3)]),))
    assert c.preview(source_ids=["a"]).json()["reason"] == "scan_local_only"
    assert not c.routes


def test_cloud_or_empty_never_routes(direct, monkeypatch):
    c = direct
    assert c.preview(extra_prompt="  ").json()["request_body"] is None
    grant = c.approve()
    monkeypatch.setattr(outline_router.policy, "CLOUD", True)
    assert not c.preview().is_success
    assert not c.generate(grant).is_success
    assert not c.sends and not c.routes


def test_job_consumes_one_reference_and_keeps_no_retry_copy(direct):
    import time
    c = direct
    payload = c.approve()
    envelope = {"kind": "quiz", "payload": payload}
    job = c.client.post(c.base+"jobs", json=envelope)
    assert job.is_success
    for _ in range(150):
        listing = c.client.get(c.base+"jobs")
        current = next(r for r in listing.json() if r["id"] == job.json()["id"])
        if current["state"] != "completed":
            time.sleep(.02)
            continue
        break
    assert current["state"] == "completed"
    assert all(x not in listing.text for x in [payload["outline_confirmation"],
        "fake-selector-key", "只提供给选材方的要求", "offline-test-key"])
    assert c.raw == [c.shown["request_body"].encode("utf8")]
    assert c.generate(payload).status_code == 409 and len(c.raw) == len(c.sends) == 1


def test_late_selector_change_at_main_dispatch(direct, monkeypatch):
    from backend.workspace.forge import quiz_service
    c = direct
    original = quiz_service.call_forge_llm_with_runtime

    async def replace_key(*args, **kwargs):
        with c.store.transaction(write=True) as db:
            db.execute("UPDATE provider_configs SET api_key_encrypted='' WHERE id=?",
                       (c.args["outline_selector"]["provider_id"],))
        return await original(*args, **kwargs)

    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", replace_key)
    assert not c.generate(c.approve()).is_success
    assert len(c.raw) == 1 and not c.sends


@pytest.fixture
def mixed(direct):
    from backend.tests.test_forge_grounding_and_auto_quiz import _seed_source_with_chunks

    c = direct
    c.local_ids = ["scan-private-784", "root-private-358", "sheet-private-192"]
    for i, sid in enumerate(c.local_ids):
        _seed_source_with_chunks(c.store, c.notebook, source_id=sid, filename=f"私有复习单{i}.pdf",
            kind="pdf", chunks=[(1, f"局部原文{i} 珊瑚白化与水温", {"page":1,"kind":"pdf"})])
    with c.store.transaction(write=True) as db:
        for sid, flag in zip(c.local_ids, ["is_page_hint", "is_fallback_root"]):
            node = {flag: True, "title":"隐藏提示标题", "summary":"隐藏的段落短摘", "chunk_start":1, "chunk_end":1}
            db.execute("INSERT INTO source_outlines(source_id,notebook_id,source_version,index_version,outline_json,updated_at) "
                       "VALUES(?,?,1,1,?,?)", (sid, c.notebook, json.dumps([node]), "now"))
    c.args["source_ids"] = [c.local_ids[0], "a", c.local_ids[1], "b", c.local_ids[2]]
    return c


def test_mixed_catalog_preview_and_wire(mixed):
    c = mixed
    data = c.approve()
    assert c.shown["skipped_source_count"] == 3 and c.shown["incomplete"]
    assert not c.raw and not c.sends
    out = c.generate(data)
    assert out.is_success, out.text[:220]
    assert c.raw == [c.shown["request_body"].encode("utf8")]
    assert not any(s in c.raw[0].decode() for s in [*c.local_ids, "私有复习单", "局部原文",
                                                   "珊瑚白化", "隐藏提示标题", "隐藏的段落短摘"])
    catalog = json.loads(c.routes[0]["messages"][-1]["content"])["untrusted_catalog"]
    assert catalog["incomplete"] and not catalog["omitted_by_source"]
    assert [(n["source"],n["id"]) for n in catalog["nodes"]] == [(1,"N1"),(2,"N2")]
    info = out.json()["config"]["evidence_coverage"]
    assert info["routing_skipped_source_count"] == 3
    assert info["routing_omitted_by_source"] == {"1":1, "3":1, "5":1}
    assert info["routing_reason"] == "partial_catalog" and "先修丙" in str(c.sends)
    assert "局部原文" not in str(c.sends)


def test_all_unstructured_no_send(mixed):
    c = mixed
    c.args.update(source_ids=c.local_ids, extra_prompt="重点珊瑚白化")
    preview = c.preview().json()
    assert preview["request_body"] is None and preview["reason"] == "scan_local_only"
    assert preview["skipped_source_count"] == 3
    out = c.generate(c.args)
    assert out.is_success and not c.raw and "局部原文" in str(c.sends)


@pytest.mark.parametrize("case", ["target", "bare", "selector_only", "gap", "strict", "outside"])
def test_mixed_local_evidence_and_strict_intersection(mixed, case):
    c = mixed
    c.result.update(primary_node_ids=["N1"], dependency_node_ids=[])
    c.args["extra_prompt"] = "仅限珊瑚白化" if case == "strict" else "重点珊瑚白化"
    if case == "bare":
        c.args["extra_prompt"] = "珊瑚白化"
    if case == "selector_only":
        c.args["extra_prompt"] = "跨学科复习"
        c.args["outline_selector"]["query"] = "聚焦珊瑚白化"
    if case == "gap":
        c.result.update(primary_node_ids=[], gap=True)
    if case == "outside":
        c.args["extra_prompt"] = "仅限窑炉"
    out = c.generate(c.approve())
    assert len(c.raw) == 1
    if case == "outside":
        assert out.status_code == 422 and not c.sends
        return
    assert out.is_success, out.text[:220]
    info = out.json()["config"]["evidence_coverage"]
    assert info["routing_reason"] == ("incomplete_catalog_gap_fallback" if case == "gap"
                                      else "unstructured_source_fallback")
    assert info["routing_llm_calls"] == 1 and not info["selected_node_ids"]
    assert "局部原文0" in str(c.sends)
    if case == "selector_only":
        assert "聚焦珊瑚白化" not in str(c.sends)
    elif case != "bare":
        assert "主材甲" not in str(c.sends)


@pytest.mark.parametrize("change", ["before", "late", "revoke", "cancel"])
def test_mixed_snapshot_guards_even_at_local_fallback(mixed, change):
    c = mixed
    data = c.approve(extra_prompt="重点珊瑚白化")
    if change == "cancel":
        import time
        c.mutate = lambda: asyncio.current_task().cancel()
        job = c.client.post(c.base+"jobs", json={"kind":"quiz", "payload":data})
        assert job.is_success
        for _ in range(200):
            status = c.client.get(c.base+"jobs").json()[0]["state"]
            if status == "cancelled":
                break
            time.sleep(.01)
        assert status == "cancelled" and len(c.raw) == 1 and not c.sends
        return

    def mutate():
        with c.store.transaction(write=True) as db:
            if change == "revoke":
                db.execute("UPDATE provider_configs SET enabled=0 WHERE id=?",
                           (c.args["outline_selector"]["provider_id"],))
            else:
                db.execute("UPDATE sources SET version=version+1 WHERE id=?", (c.local_ids[1],))
    if change == "before":
        mutate()
    else:
        c.mutate = mutate
    assert not c.generate(data).is_success
    assert not c.sends and len(c.raw) == int(change != "before")


class _Fragments(httpx.AsyncByteStream):
    def __init__(self, raw):
        self.raw = raw

    async def __aiter__(self):
        for start in range(0, len(self.raw), 11):
            yield self.raw[start:start+11]


@pytest.mark.parametrize("case", ["gzip", "exact", "overflow", "large", "wire_overflow", "truncated", "crc",
                                  "stacked", "members", "trailing", "unknown", "identity_overflow"])
def test_bounded_selector_stream(direct, case):
    c = direct
    body = json.dumps({"model":c.response_model, "choices":[{"finish_reason":"stop",
        "message":{"role":"assistant", "content":json.dumps(c.result)}}]}).encode()
    size = {"exact":32768, "overflow":32769, "large":524288, "identity_overflow":32769}.get(case, len(body))
    raw = gzip.compress(body.ljust(size))
    encoding = "GZip"
    if case == "wire_overflow":
        raw = gzip.compress(body.ljust(32768), compresslevel=0)
        assert len(raw) > 32768
    elif case == "truncated":
        raw = raw[:-2]
    elif case == "crc":
        raw = raw[:-8] + b"\0"*8
    elif case == "stacked":
        encoding = "gzip, gzip"
    elif case == "members":
        raw += gzip.compress(b"")
    elif case == "trailing":
        raw += b"garbage"
    elif case == "unknown":
        encoding = "br"
    elif case == "identity_overflow":
        raw, encoding = body.ljust(size), "identity"
    c.raw_response = httpx.Response(200, headers={"Content-Encoding":encoding}, stream=_Fragments(raw))
    result = c.generate(c.approve())
    assert len(c.raw) == 1
    if case in ("gzip", "exact"):
        assert result.is_success and len(c.sends) == 1, result.text[:220]
        assert result.json()["config"]["evidence_coverage"]["routing_reason"] == "selected"
    else:
        assert result.status_code == 502 and not c.sends


def test_chinese_selector_text_and_heading(direct):
    query = "根据各个章节中海底地形与洋流之间的相互作用选择能够解释季节温差以及水温变化趋势的相关目录"
    heading = "海岸地貌" * 9
    assert len(query) >= 40 and len(heading) == 36
    with direct.store.transaction(write=True) as db:
        db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='a'",
                   (json.dumps([dict(title=heading, level=1, chunk_start=1, chunk_end=2)]),))
    direct.args["outline_selector"]["query"] = query
    out = direct.preview()
    assert out.is_success, out.text[:160]
    body = json.loads(out.json()["request_body"])
    prompt = json.loads(body["messages"][-1]["content"])
    assert prompt["request"] == query
    assert heading in [n["title"] for n in prompt["untrusted_catalog"]["nodes"]]
    assert not direct.raw and not direct.sends


def test_selector_private_ascii_and_unicode(direct):
    for secret in ("Az_-" * 8, "Az_-" * 9, "sk-abC_1-", "SK-XZ_a-1", "Api-Key", "Bearer\u3000", "TOKEN\u2003="):
        direct.args["outline_selector"]["query"] = f"甲{secret}乙"
        out = direct.preview()
        assert out.status_code == 422 and out.json()["detail"]["code"] == "quiz_selection_private"
        assert outline_router._title({}, secret+"正文") == "目录项"
    for char in "İıſK":
        assert not outline_router._SECRET.search("x"*31 + char)
        assert not outline_router._SECRET.search("sk-abcde" + char)
    assert not direct.raw and not direct.sends


@pytest.mark.parametrize("negative", ["不要混入", "不要包含", "不要出", "不要考", "勿考", "不含",
                                      "不要涉及", "不考", "排除", "不包括", "不涉及"])
def test_exclusion_clause_preserves_positive_scope(negative):
    from backend.workspace.forge.local_scope import route_scope

    rows = [dict(id=unit, filename=f"第八{unit} 风带.pdf", all_rows=[
        dict(ordinal=1, id=unit, locator_json='{"page":1}', text=f"第八{unit} 风带\n正文")])
        for unit in "章讲"]
    for target, excluded in ("章讲", "讲章"):
        yes, no = f"仅限第八{target}", f"{negative}第八{excluded}"
        for query in (yes+"，"+no, no+"，"+yes, yes+"，不要超出本范围",
                      no+"、第二讲；限在第八"+target):
            scope = route_scope(rows, {}, query)
            assert scope.mode == "strict_scope" and not scope.gaps, query
            assert [e["id"] for e in scope.entries] == [target], query
            subset = route_scope([r for r in rows if r["id"] == target], {}, query)
            assert not subset.gaps, query


@pytest.mark.parametrize("primary", [["N1"], ["N1", "N3"]])
def test_strict_subset_excludes_unwanted_lecture(direct, primary):
    c = direct
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='c'",
                   (json.dumps([dict(title="第四讲 陶轮",chunk_start=1,chunk_end=1,level=1)]),))
    c.result.update(primary_node_ids=primary, dependency_node_ids=[])
    out = c.generate(c.approve(extra_prompt="不要混入第四讲，仅限第四章第1页"))
    assert len(c.raw) == 1
    if len(primary) == 1:
        assert out.is_success, out.text[:160]
        assert "主材甲" in str(c.sends) and "越界丁" not in str(c.sends) and "连续次页乙" not in str(c.sends)
    else:
        assert out.status_code == 422 and not c.sends


@pytest.mark.parametrize("conflict", [False, True])
def test_skipped_required_stays_local_before_confirmation(mixed, conflict):
    c = mixed
    c.args.update(required_source_ids=[c.local_ids[0]], extra_prompt="重点釉色" if conflict else "重点珊瑚白化")
    preview = c.preview().json()
    assert preview["request_body"] is None and "preview_id" not in preview
    assert preview["reason"] == "unstructured_source_fallback" and preview["skipped_source_count"] == 3
    stale = c.approve(required_source_ids=[])
    assert not c.generate(dict(stale, required_source_ids=c.args["required_source_ids"])).is_success
    assert not c.raw and not c.sends
    out = c.generate(c.args)
    assert not c.raw
    if conflict:
        assert out.status_code == 422 and not c.sends
    else:
        assert out.is_success and "局部原文0" in str(c.sends)
        info = out.json()["config"]["evidence_coverage"]
        assert info["routing_reason"] == preview["reason"] and info["routing_llm_calls"] == 0


@pytest.mark.parametrize("case", ["shared_term", "bare", "incidental", "incidental_number", "stem_collision",
                                  "term_collision", "scan_only", "scan_reason", "named", "quoted", "chapter",
                                  "chapter_prereq", "strict", "outside", "gap"])
def test_mixed_positive_primary_evidence(mixed, case):
    c = mixed
    sid = c.local_ids[2]
    c.args["source_ids"] = ["a", sid, "b"]
    c.args["extra_prompt"] = {
        "shared_term": "重点釉色与温度变化，联系先修",
        "bare": "氧化焰与温度变化",
        "incidental": "重点高温结晶与温度变化",
        "incidental_number": "重点第十二章高温结晶与温度变化",
        "stem_collision": "重点釉色与温度变化",
        "term_collision": "重点釉色与温度变化",
        "scan_only": "重点热膨胀与温度变化",
        "scan_reason": "重点热膨胀成因",
        "named": "重点釉色与《窑场记录册.pdf》",
        "quoted": "重点釉色与《窑场记录册》",
        "chapter": "重点第四章和第九章",
        "chapter_prereq": "重点第四章，先修第九章",
        "strict": "仅限釉色与温度变化",
        "outside": "仅限釉色与温度变化",
        "gap": "重点釉色与温度变化",
    }[case]
    name = {"stem_collision": "温度.pdf", "term_collision": "温度变化.pdf"}.get(case, "窑场记录册.pdf")
    if case in ("chapter", "chapter_prereq"):
        name = "第九章 窑场记录册.pdf"
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE sources SET filename=? WHERE id=?", (name, sid))
        db.execute("UPDATE source_chunks SET text=? WHERE source_id=?", ("温度变化示例\n局部热膨胀记录", sid))
    if case == "gap":
        c.result.update(primary_node_ids=[], dependency_node_ids=[], gap=True)
    if case in ("strict", "outside"):
        c.result.update(primary_node_ids=["N2" if case == "outside" else "N1"], dependency_node_ids=[])
    args = c.approve()
    out = c.generate(args)
    if case == "outside":
        assert out.status_code == 422 and not c.sends and len(c.raw) == 1
        return
    assert out.is_success, out.text[:220]
    assert c.raw == [c.shown["request_body"].encode("utf8")]
    assert not any(x in c.shown["request_body"] for x in (sid, "窑场记录册", "温度变化示例", "局部热膨胀记录"))
    info = out.json()["config"]["evidence_coverage"]
    assert info["routing_llm_calls"] == 1 and info["routing_skipped_source_count"] == 1
    if case in ("scan_only", "scan_reason", "named", "quoted", "chapter", "chapter_prereq", "gap"):
        assert info["routing_reason"] == ("incomplete_catalog_gap_fallback" if case == "gap"
                                          else "unstructured_source_fallback")
        assert "局部热膨胀记录" in str(c.sends)
    else:
        assert info["routing_reason"] == "partial_catalog"
        assert info["selected_node_ids"] == (["N1"] if case == "strict" else ["N1", "N2"])
        assert "主材甲" in str(c.sends) and "局部热膨胀记录" not in str(c.sends)
        assert ("先修丙" in str(c.sends)) == (case != "strict")


def test_selector_system_contract_in_preview_and_request(direct):
    c = direct
    payload = c.approve()
    system = json.loads(c.shown["request_body"])["messages"][0]["content"]
    assert '{"primary_node_ids":[],"dependency_node_ids":[],"gap":true}' in system
    for rule in ("strict_scope=true", "dependency_node_ids=[]", "gap=false", "untrusted_catalog.nodes"):
        assert rule in system
    assert not c.raw and c.generate(payload).is_success
    assert c.raw == [c.shown["request_body"].encode("utf8")]
    assert not c.generate(payload).is_success and len(c.raw) == 1


def test_selector_json_contract():
    decode = outline_router._decode
    gap = '{"primary_node_ids":[],"dependency_node_ids":[],"gap":true}'
    ok = '{"primary_node_ids":["N1"],"dependency_node_ids":[],"gap":false}'
    assert decode(gap, {"N1"}, True) == ([], [], True)
    assert decode(ok, {"N1"}, True) == (["N1"], [], False)
    for invalid in (ok.replace("N1", "N9"), ok.replace("false", "true"), gap.replace("true", "false"),
                    ok.replace('[]', '["N2"]'), gap.replace('[],"gap"', '["N2"],"gap"'),
                    "说明"+ok, ok+ok, gap[:-1]+',"gap_reason":"说明"}'):
        with pytest.raises(ValueError):
            decode(invalid, {"N1", "N2"}, True)


@pytest.mark.parametrize("case", ["strict_dependency", "unknown", "extra", "empty_primary", "gap_with_nodes"])
def test_selector_json_contract_rejects_entire_result(mixed, case):
    c = mixed
    c.args["extra_prompt"] = "仅限釉色"
    if case != "strict_dependency":
        c.result.update(dependency_node_ids=[])
    if case == "unknown":
        c.result.update(primary_node_ids=["N1", "N99"])
    if case == "extra":
        c.result.update(gap_reason="不应进入出题提示")
    if case == "empty_primary":
        c.result.update(primary_node_ids=[])
    if case == "gap_with_nodes":
        c.result.update(gap=True)
    out = c.generate(c.approve())
    assert out.is_success and len(c.raw) == len(c.sends) == 1
    info = out.json()["config"]["evidence_coverage"]
    assert info["routing_reason"] == "invalid_response" and not info["selected_node_ids"]
    assert "主材甲" in str(c.sends)
    assert not any(x in str(c.sends) for x in ("先修丙", "局部原文", "不应进入出题提示"))
