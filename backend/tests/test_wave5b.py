"""Exam-specific cases supplementing the shared four-channel wire suite."""
import json

import httpx
import pytest

from backend.tests.test_forge_grounding_and_auto_quiz import _seed_source_with_chunks
from backend.tests.test_quiz_cross_route import course, direct
from backend.tests.test_wave5a import EXAM
from backend.workspace.providers import adapters


@pytest.fixture
def exam(direct, monkeypatch):
    c = direct
    c.args.pop("counts")
    c.args.update(quality_mode="fast", source_ids=["a", "b", "paper", "answer"])
    for sid, name, texts in [
        ("paper", "陶艺期末试卷.pdf", ["一、简答题（每题 7 分，共 7 分）\n1. 历史样题，禁止作为范围。", "结构末页样记"]),
        ("answer", "陶艺参考答案解析.pdf", ["1. 配对首段", "解析承接次页"] + ["解析材料" * 200] * 14),
    ]:
        _seed_source_with_chunks(c.store, c.notebook, source_id=sid, filename=name, kind="pdf",
            chunks=[(i, t, {"page": i, "kind": "pdf"}) for i, t in enumerate(texts, 1)])
    c.hosts = []
    original = adapters.DEFAULT_HUB_TRANSPORT

    async def dispatch(req):
        if req.url.host == "api.deepseek.com":
            return await original.handle_async_request(req)
        body = json.loads(req.content)
        c.sends.append(body)
        c.hosts.append(req.url.port)
        sys = str(body["messages"][0])
        answer = EXAM
        if "本次只生成第 2 大题" in str(body):
            answer = "## 二、窑温辨析（每题 9 分，共 9 分）\n\n2. 说明窑温影响。\n\n## 参考答案\n\n2. 合成解答"
        if getattr(c, "wrong_points", False):
            answer = answer.replace("7 分", "6 分")
        if "命题组长" in sys:
            answer = json.dumps({"title":"陶艺", "sections":[{"label":"简答题","count":1,"points_each":7,
                "question_type":"short_answer"}], "items":[{"number":1,"section_label":"简答题","points":7,
                "knowledge_point":"釉色","question_type":"short_answer","verify_kind":"none"}]})
        if "blind_answer" in sys:
            answer = '{"solved":[{"question_number":1,"blind_answer":"氧化","stem_flaw":""}]}'
        if "reviews" in sys:
            answer = '{"reviews":[{"question_number":1,"verdict":"ok","reason":""}]}'
        return httpx.Response(200, json={"choices":[{"finish_reason":"stop","message":{"content":answer}}]})

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(dispatch))
    c.post = lambda path, data: c.client.post(c.base + "exams" + path, json=data)
    c.local = {k:v for k,v in c.args.items() if k not in ("outline_selector","grounding_strategy")}

    def grant(data):
        r = c.post("/outline-preview", data)
        assert r.is_success, r.text[:100]
        c.shown = r.json()
        c.ticket = dict(preview_id=c.shown["preview_id"],digest=c.shown["digest"],confirmed=True)
        auth = c.post("/outline-confirm", c.ticket)
        assert auth.is_success
        return dict(data, outline_confirmation=auth.json()["confirmation"])
    c.grant_exam = grant
    return c


@pytest.mark.parametrize("routed",[False,True])
def test_structure_and_pairing(exam,routed):
    c = exam
    out = c.post("", c.grant_exam(c.args) if routed else dict(c.local,extra_prompt="只考第四章釉色"))
    assert out.is_success, out.text[:160]
    msg = str(c.sends[0])
    for marker in ["结构末页样记","配对首段","解析承接次页","主材甲","仅供结构参考"]:
        assert marker in msg
    if routed:
        assert c.raw == [c.shown["request_body"].encode()]
        assert all(s not in c.raw[0].decode() for s in ["陶艺期末","配对首段","历史样题","结构末页样记"])
    else:
        assert "先修丙" not in msg and not c.raw
    assert out.json()["config"]["total_score"] == 7


def deep(c, key="offline-critic"):
    cfg = c.client.post("/api/v1/providers", json=dict(
        preset_id="openai", name="盲解", enabled=True, api_key=key, base_url="http://127.0.0.1:9/v1",
        models=[dict(id="gpt-4.1-mini", display_name="独立核验", context_window=200000)]
    )).json()
    return dict(c.args, quality_mode="deep", critic_provider_kind="hub", critic_provider_id=cfg["id"],
                critic_recipient_revision=cfg["recipient_revision"], critic_model="gpt-4.1-mini")


def test_blueprint_deep(exam):
    c = exam
    data = deep(c)
    bp = c.post("/blueprint", data)
    assert bp.is_success, bp.text[:180]
    assert not c.raw and len(c.sends) == 1
    assert "结构末页样记" in str(c.sends[0])
    payload = c.grant_exam(dict(data, blueprint=bp.json()))
    assert c.shown["recipients"].keys() == {"generation","selection","critic"}
    out = c.post("", payload)
    assert out.is_success, out.text[:220]
    assert c.hosts == [1,1,9,1]
    assert "原卷密答标记" not in str(c.sends[2]) and "原卷密答标记" in str(c.sends[3])
    assert "配对首段" not in str(c.sends[2])
    assert c.raw == [c.shown["request_body"].encode()]


def test_shared_selector_secret_rejected(exam):
    c = exam
    data = deep(c, "fake-selector-key")
    assert c.post("/outline-preview", data).status_code == 409
    assert c.post("/blueprint", data).status_code == 409
    assert not c.raw and not c.sends


@pytest.mark.parametrize("path",["quizzes","reports","flashcards","mindmaps"])
@pytest.mark.parametrize("reverse",[False,True])
def test_cross_board(exam, path, reverse):
    c = exam
    src, dst = (path, "exams") if reverse else ("exams", path)
    data = dict(c.args,source_ids=["a","b"])
    view = c.client.post(c.base+src+"/outline-preview",json=data).json()
    ticket = dict(preview_id=view["preview_id"],digest=view["digest"],confirmed=True)
    assert c.client.post(c.base+dst+"/outline-confirm",json=ticket).status_code == 409
    view = c.client.post(c.base+src+"/outline-preview",json=data).json()
    ticket.update(preview_id=view["preview_id"],digest=view["digest"])
    token = c.client.post(c.base+src+"/outline-confirm",json=ticket).json()["confirmation"]
    result = c.client.post(c.base+dst+("/generate" if dst=="flashcards" else ""),
                           json=dict(data,outline_confirmation=token))
    assert result.status_code in (409,422)
    assert not c.raw and not c.sends


def test_blueprint_version(exam):
    c = exam
    bp = c.post("/blueprint", dict(c.local,quality_mode="standard")).json()
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE sources SET version=version+1 WHERE id='paper'")
    result = c.post("",dict(c.local,quality_mode="standard",blueprint=bp))
    assert not result.is_success and len(c.sends)==1 and not c.raw


@pytest.mark.parametrize("confirmed", [False, True])
def test_parallel_papers(exam, confirmed):
    import time
    c = exam
    request = dict(deep(c) if confirmed else c.args, paper_count=2)
    if confirmed:
        plan = c.post("/blueprint", request)
        assert plan.is_success and not c.raw
        request["blueprint"] = plan.json()
    data = c.grant_exam(request)
    job = c.client.post(c.base+"jobs",json=dict(kind="exam_paper",payload=data)).json()
    for _ in range(120):
        status = next(item for item in c.client.get(c.base+"jobs").json() if item["id"] == job["id"])
        if status["state"] in ("completed","failed","cancelled"):
            break
        time.sleep(.025)
    assert status["state"] == "completed", status.get("error_message")
    assert c.raw == [c.shown["request_body"].encode()]
    if confirmed:
        assert c.hosts == [1, 1, 9, 1, 1, 9, 1]
        assert all("原卷密答标记" not in str(c.sends[index]) for index in (2, 5))
    else:
        assert c.hosts == [1, 1]
    assert all("结构末页样记" in str(c.sends[i]) for i in ((1, 4) if confirmed else (0, 1)))


@pytest.mark.parametrize("routed", [False, True])
def test_two_sections(exam, routed):
    c = exam
    data = dict(c.args if routed else c.local, structure_mode="custom", sections=[
        dict(type="short_answer",label="简答题",count=1,points_each=7),
        dict(type="custom",label="窑温辨析",count=1,points_each=9)])
    res = c.post("",c.grant_exam(data) if routed else data)
    assert res.is_success, res.text[:200]
    assert res.json()["config"]["total_score"] == 16
    assert "2. 合成解答" in res.json()["content_markdown"]
    assert len(c.sends) == 2 and len(c.raw) == int(routed)
    assert all("结构末页样记" in str(m) and "主材甲" in str(m) for m in c.sends)


def test_wrong_points_fail_closed(exam):
    exam.wrong_points = True
    res = exam.post("",dict(exam.local,structure_mode="custom",sections=[
        dict(type="short_answer",label="简答题",count=1,points_each=7)]))
    assert res.status_code == 502


@pytest.mark.parametrize("routed",[False, True])
def test_anchor_beats_stride_or_prefix(exam, routed):
    c = exam
    cfg = c.client.post("/api/v1/providers", json=dict(
        preset_id="openai", name="小窗口", enabled=True, api_key="offline-test-key",
        base_url="http://127.0.0.1:1/v1", models=[dict(id="demo", display_name="合成", context_window=64000)]
    )).json()
    texts = ["基础提示" * 350] * 80
    texts[64:66] = ["1. 题号命中段", "紧邻续解"]
    _seed_source_with_chunks(c.store,c.notebook,source_id="long",filename="完整答案解析.pdf",kind="pdf",
                             chunks=[(i,t,{"page": i, "kind":"pdf"}) for i,t in enumerate(texts,1)])
    data = dict(c.args if routed else c.local, provider_id=cfg["id"],recipient_revision=cfg["recipient_revision"],
                source_ids=["a","b","paper","long"], model="demo")
    out = c.post("",c.grant_exam(data) if routed else data)
    assert out.is_success, out.text[:160]
    msg = str(c.sends[0])
    assert "题号命中段" in msg and "紧邻续解" in msg and "结构末页样记" in msg


@pytest.mark.parametrize("case",["exact","wire","decoded","500"])
def test_transport_limits(exam,case):
    import gzip
    from backend.tests.test_quiz_cross_route import _Fragments

    c = exam
    if case == "500":
        c.error = 500
    else:
        raw = json.dumps({"model":c.response_model,"choices":[{"finish_reason":"stop",
            "message":{"role":"assistant","content":json.dumps(c.result)}}]}).encode()
        encoded = gzip.compress(raw.ljust(32769 if case == "decoded" else 32768),
                                compresslevel=0 if case == "wire" else 6)
        c.raw_response = httpx.Response(200, headers={"Content-Encoding":"gzip"},stream=_Fragments(encoded))
    out = c.post("",c.grant_exam(c.args))
    assert len(c.raw)==1
    assert (out.is_success and len(c.sends)==1) if case=="exact" else (out.status_code==502 and not c.sends)

def test_inline_key_is_not_a_blind_stem():
    from backend.workspace.forge.verifier_service import strip_answers_for_blind_solve

    stems = strip_answers_for_blind_solve(
        "1. 说明火候。 **答案：**密答甲\n解析续文\n2. 说明釉色。【解析】密答乙\n3. 继续作答。"
    )
    assert all(text in stems for text in ("说明火候", "说明釉色", "继续作答"))
    assert not any(text in stems for text in ("密答甲", "解析续文", "密答乙"))


def test_only_reference_never_establishes_scope(exam):
    c = exam
    data = dict(c.local, source_ids=["paper", "answer"], extra_prompt="只考历史样题")
    out = c.post("", data)
    assert out.status_code == 422 and not c.raw and not c.sends


def test_blueprint_reindexed_before_selection_preview(exam):
    c = exam
    bp = c.post("/blueprint", dict(c.local, quality_mode="standard")).json()
    with c.store.transaction(write=True) as db:
        db.execute("UPDATE source_chunks SET text='结构已变更' WHERE source_id='paper'")
    stale = dict(c.args, quality_mode="standard", blueprint=bp)
    assert c.post("/outline-preview", stale).status_code == 409
    assert c.post("", dict(c.local, quality_mode="standard", blueprint=bp)).status_code == 409
    assert not c.raw and len(c.sends) == 1


@pytest.mark.parametrize("routed", [False, True])
def test_stop_before_next_section(exam, routed, monkeypatch):
    c = exam
    original = adapters.DEFAULT_HUB_TRANSPORT

    async def mutate(req):
        response = await original.handle_async_request(req)
        if c.sends:
            with c.store.transaction(write=True) as db:
                db.execute("UPDATE source_chunks SET text='解析已变更' WHERE source_id='answer'")
        return response

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(mutate))
    data = dict(c.args if routed else c.local, structure_mode="custom", sections=[
        dict(type="short_answer", label="简答题", count=1, points_each=7),
        dict(type="custom", label="窑温辨析", count=1, points_each=9)])
    res = c.post("", c.grant_exam(data) if routed else data)
    assert res.status_code == 409 and len(c.sends) == 1 and len(c.raw) == int(routed)


@pytest.mark.parametrize("stage", ["preview", "confirmed", "inflight"])
def test_exam_same_account_login_rotation(exam, monkeypatch, stage):
    from backend import subscription
    from backend.workspace.forge import llm_bridge

    c = exam
    account = {"sub": "same", "client_id": "offline", "login_generation": "first"}
    monkeypatch.setattr(subscription, "grant", lambda: account)
    monkeypatch.setattr(llm_bridge, "is_responses_available", lambda: True)
    data = dict(c.args, provider_kind="codex_siwc", provider_id=None, recipient_revision=None, model="offline-sub")

    def renew():
        account.update(login_generation="second")

    if stage == "preview":
        view = c.post("/outline-preview", data).json()
        renew()
        out = c.post("/outline-confirm", dict(preview_id=view["preview_id"], digest=view["digest"], confirmed=True))
    else:
        payload = c.grant_exam(data)
        if stage == "inflight":
            c.mutate = renew
        else:
            renew()
        out = c.post("", payload)
    assert out.status_code == 401 and len(c.raw) == int(stage == "inflight") and not c.sends


@pytest.mark.parametrize("transport", ["bridge", "responses"])
@pytest.mark.parametrize("status,code", [
    (401, "provider_authorization_required"),
    (409, "quiz_confirmation_changed"),
    (422, "forge_context_budget_exceeded"),
])
def test_subscription_guard_before_second_section(exam, monkeypatch, status, code, transport):
    from backend import subscription
    from backend.tests.test_forge_transient_retry import _CATALOG, _completed_sse, _make_account
    from backend.workspace.common import WorkspaceError
    from backend.workspace.forge import llm_bridge

    c = exam
    account = dict(_make_account(), login_generation="first")
    monkeypatch.setattr(subscription, "grant", lambda: account)
    monkeypatch.setattr(llm_bridge, "is_responses_available", lambda: True)
    original = subscription.run_structured_response
    codex_calls = []
    checks = []

    def intercept(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        assert request.url.path.endswith("/responses")
        codex_calls.append(json.loads(request.content))
        return httpx.Response(200, content=_completed_sse(EXAM), headers={"content-type": "text/event-stream"})

    async def offline(*, before_send, **kwargs):
        def guard(payload):
            checks.append(payload)
            if len(checks) == 2:
                if status == 401:
                    account.update(login_generation="second")
                else:
                    raise WorkspaceError(status, code, "合成守卫")
            before_send(payload)

        if transport == "bridge":
            from types import SimpleNamespace
            payload = {"model": kwargs["selected_model"], "input": kwargs["input_items"]}
            guard(payload)
            codex_calls.append(payload)
            return SimpleNamespace(output_text=EXAM, model=payload["model"])
        return await original(account=account, transport=httpx.MockTransport(intercept),
                              before_send=guard, **kwargs)

    monkeypatch.setattr(subscription, "run_structured_response", offline)
    data = dict(c.args, provider_kind="codex_siwc", provider_id=None, recipient_revision=None,
                model="gpt-6.2-sol", structure_mode="custom", sections=[
                    dict(type="short_answer", label="简答题", count=1, points_each=7),
                    dict(type="custom", label="窑温辨析", count=1, points_each=9)])
    out = c.post("", c.grant_exam(data))
    assert len(checks) == 2 and "本次只生成第 2 大题" in str(checks[1])
    assert codex_calls == [checks[0]] and len(c.raw) == 1 and not c.sends
    assert out.status_code == status and out.json()["detail"]["code"] == code
