"""Offline Wave 5C multi-stage handlers, using the isolated cross-route course."""
import json
from itertools import permutations

import httpx
import pytest
from backend import subscription
from backend.tests.test_quiz_cross_route import course, direct, mixed
from backend.tests.test_wave5a import MEDIA as PATHS, media_answer
from backend.workspace.forge import audio_service, html_service, llm_bridge
from backend.workspace.providers import adapters


@pytest.fixture(params=list(PATHS))
def media(request, mixed):
    c = mixed
    c.kind = request.param
    c.url = c.base + PATHS[c.kind]
    c.args.pop("counts")
    if c.kind == "interactive_html":
        c.args["prompt"] = c.args.pop("extra_prompt")
        c.args["auto_verify"] = False
    c.preview = lambda: c.client.post(c.url + "/outline-preview", json=c.args)
    return c


def test_preview(media):
    result = media.preview()
    assert result.is_success, result.text[:200]
    assert result.json()["skipped_source_count"] == 3
    assert not media.raw and not media.sends


def test_book_static_slots_and_model_changes():
    from backend.workspace.forge.book_service import _chapter_allowance
    for count in (1, 2, 13, 60):
        for million in (True, False):
            total = 400000 if million else 200000
            ceiling = 100000 if million else 50000
            assert _chapter_allowance(total, count, million) == min(ceiling, total // count)
            # Different workers, resumed and repeated subsets all see the same partition.
            assert sum(_chapter_allowance(total, count, i % 2 == 0) for i in range(count)) <= total
    assert _chapter_allowance(400000, 20, False) == 10000
    # Five chapters added after four large chapters have been written.
    previous = [90000, 85000, 80000, 75000]
    for _ in range(5):
        quota = _chapter_allowance(400000, 9, True, previous)
        assert quota == 14000
        previous.append(quota)
    assert sum(previous) == 400000


@pytest.mark.parametrize("directory", ["legacy", "new", "missing"])
def test_book_read_existing_index_preview_compile_retry(direct, monkeypatch, directory):
    from backend.tests.test_v2_6b_study_book import _mock_chapter_payload
    c = direct
    prompts = []
    async def generate(target, *, schema_name, user_prompt, **kwargs):
        if schema_name == "forge_book_outline":
            content = {"title": "陶艺", "chapters": [
                {"title": "釉色", "goal": "釉色", "key_concepts": ["釉色"]},
                {"title": "窑炉", "goal": "窑炉", "key_concepts": ["窑炉"]}]}
        else:
            prompts.append(user_prompt)
            content = _mock_chapter_payload("陶艺")
        return llm_bridge.ForgeLLMResult(text=json.dumps(content), generation_mode="llm",
                                         provider_name="Synthetic", model=target.model_id)
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    with c.store.transaction(write=True) as db:
        if directory == "missing":
            db.execute("DELETE FROM source_outlines")
        elif directory == "legacy":
            db.execute("UPDATE source_outlines SET outline_json=? WHERE source_id='a'",
                       (json.dumps([dict(level=2, title="第四讲 釉色", chunk_start=1, chunk_end=1),
                                    dict(level=2, title="配方", is_page_hint=True, chunk_start=2, chunk_end=2)]),))
    params = {k:c.args[k] for k in ("provider_kind","provider_id","model","recipient_revision")}
    outline = c.client.post(c.base+"books/outline", json=dict(params,source_ids=["a","b"]))
    assert outline.is_success, outline.text[:240]
    book = outline.json()
    path = c.base+"books/"+book["id"]
    summary = c.client.post(path+"/material-budget",json=params)
    assert summary.is_success, summary.text[:240]
    assert summary.json()["book_tokens"] == 400000
    url = path+"/chapters/"+book["chapters"][0]["id"]
    preview = c.client.post(url+"/preview",json={"selection":params}).json()
    assert preview["budget"]["chapter_tokens"] == summary.json()["chapter_tokens"]
    assert preview["sources"] and 0 < preview["budget"]["used_tokens"] <= 100000
    for _ in range(2):
        res = c.client.post(url+"/compile",json=dict(params,force=True))
        assert res.is_success, res.text[:200]
        assert preview["sources"][0]["excerpt"] in prompts[-1]
        assert sum(res.json()["meta"]["material_usage"].values()) == preview["budget"]["used_tokens"]
        assert res.json()["meta"]["chapter_evidence"][book["chapters"][0]["id"]]["budget"] == preview["budget"]
    assert not c.raw and not c.sends
    if directory == "new":
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda chapter: c.client.post(
                path + "/chapters/" + chapter["id"] + "/compile",
                json=dict(params, force=True)), book["chapters"]))
        assert all(r.is_success for r in replies)
        saved = c.client.get(path).json()["meta"]["material_usage"]
        assert len(saved) == 2 and sum(saved.values()) <= 400000


def _grant(c, path, args, dest=None):
    preview = c.client.post(c.base + path + "/outline-preview", json=args)
    assert preview.is_success, preview.text[:240]
    view = preview.json()
    c.expected = view["request_body"].encode()
    grant = c.client.post(c.base + (dest or path) + "/outline-confirm", json=dict(
        preview_id=view["preview_id"], digest=view["digest"], confirmed=True))
    if dest:
        assert grant.status_code == 409
        return
    assert grant.is_success, grant.text[:200]
    return dict(args, outline_confirmation=grant.json()["confirmation"])


@pytest.mark.parametrize("src,dst", list(permutations(
    ["quizzes", "exams", "reports", "flashcards", "mindmaps", *PATHS.values()], 2)))
def test_all_cross_board_tickets(direct, src, dst):
    c = direct
    data = dict(c.args, prompt=c.args["extra_prompt"], quality_mode="fast", source_ids=["a","b"])
    _grant(c, src, data, dst)
    out = c.client.post(c.base + dst + ("/generate" if dst == "flashcards" else ""),
                        json=_grant(c, src, data))
    assert out.status_code in (409, 422), out.text[:160]
    assert not c.raw and not c.sends


@pytest.mark.parametrize("case", ["ok", "reindex", "relogin", "server"])
def test_stage_chain(media, monkeypatch, case):
    from backend.tests.test_forge_transient_retry import _CATALOG, _completed_sse, _make_account
    from backend.tests.test_v2_6d_multimedia import _make_valid_mp3_bytes

    c = media
    path = PATHS[c.kind]
    if c.kind == "presentation":
        c.args.update(slide_count=21, svg_visual_mode="auto")
    if c.kind == "interactive_html":
        c.args.update(auto_verify=True)
    account = dict(_make_account(), login_generation="first")
    if case == "relogin":
        monkeypatch.setattr(subscription, "grant", lambda: account)
        monkeypatch.setattr(llm_bridge, "is_responses_available", lambda: True)
        c.args.update(provider_kind="codex_siwc", provider_id=None, recipient_revision=None, model="gpt-6.2-sol")
    if case == "server":
        c.error = 500
    original = adapters.DEFAULT_HUB_TRANSPORT
    tts, verifications = [], []

    async def synth(*args, text, **kwargs):
        tts.append(text)
        return _make_valid_mp3_bytes()

    async def verify(html):
        verifications.append(html)
        return html_service.HtmlVerificationReport(status="failed" if len(verifications) == 1 else "passed",
                                                    passed=len(verifications) > 1)

    def respond(request):
        c.sends.append(json.loads(request.content))
        step = len(c.sends)
        if step == 1 and case == "reindex":
            with c.store.transaction(write=True) as db:
                db.execute("UPDATE source_chunks SET id=id||'-new' WHERE source_id='a'")
        if step == 1 and case == "relogin":
            account["login_generation"] = "second"
        if c.kind != "presentation":
            return media_answer(c.kind)
        if step == 4:
            return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 200"><circle cx="100" cy="100" r="80"/></svg>'
        slides = [dict(index=i, title=f"釉色{i}", goal="烧制", layout="cover" if i == 1 else "concept_cards",
                       source_refs=["S1"]) for i in range(1,22)]
        slides[1].update(layout="diagram_focus", visual_kind="svg", visual_id="diagram", visual_brief="烧制流程")
        return json.dumps({"slides": slides if step == 1 else slides[:11] if step == 2 else slides[11:]})

    async def hub(request):
        if request.url.host == "api.deepseek.com":
            return await original.handle_async_request(request)
        assert request.url.host == "127.0.0.1"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                             "message": {"role": "assistant", "content": respond(request)}}]})

    def codex(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        assert request.url.path.endswith("/responses")
        return httpx.Response(200, content=_completed_sse(respond(request)),
                              headers={"content-type": "text/event-stream"})

    original_run = subscription.run_structured_response

    async def offline(**kwargs):
        return await original_run(account=account, transport=httpx.MockTransport(codex), **kwargs)

    monkeypatch.setattr(subscription, "run_structured_response", offline)
    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(hub))
    monkeypatch.setattr(html_service, "verify_bundled_html_async", verify)
    monkeypatch.setattr(audio_service.tts_adapter, "synthesize_speech_bytes", synth)
    payload = _grant(c, path, c.args)
    out = c.client.post(c.url, json=payload)
    assert c.raw == [c.expected]
    if case == "server":
        assert out.status_code == 502 and not c.sends and not tts
    elif case != "ok":
        assert out.status_code == (401 if case == "relogin" else 409), out.text[:220]
        if case == "relogin":
            assert out.json()["detail"]["code"] == "provider_authorization_required"
        assert len(c.sends) == 1 and not tts
    else:
        assert out.is_success, out.text[:200]
        assert out.json()["meta"]["evidence_coverage"]["routing_llm_calls"] == 1
        assert "只提供给选材方" not in str(c.sends)
        if c.kind == "presentation":
            assert len(c.sends) == 4
            assert out.json()["slides"][1]["visual_status"] == "ready"
            assert all("主材甲" in str(req) and "先修丙" in str(req) for req in c.sends[:3])
            assert "主材甲" not in str(c.sends[-1])
        elif c.kind == "interactive_html":
            assert len(verifications) == len(c.sends) == 2
            assert "主材甲" not in str(c.sends[-1])
        else:
            assert len(c.sends) == 1 and tts == ["瓷器是在高温下烧成的。"]
            assert out.json()["source_ids"] == ["a", "b"]


def test_no_secondary_route_in_draft_or_confirmed_script(direct):
    c = direct
    for path in ("presentations/outline", "audio-overviews/script"):
        result = c.client.post(c.base + path, json=c.args)
        assert result.status_code == 409
    turns = [dict(index=0, speaker="host", speaker_name="甲", text="陶艺。")]
    assert c.client.post(c.base+"audio-overviews", json=dict(c.args, confirmed_turns=turns)).status_code == 409
    assert not c.raw and not c.sends


@pytest.mark.parametrize("million", [False, True])
def test_book_budget_at_final_dispatch(direct, monkeypatch, million):
    from backend.tests.test_v2_6b_study_book import _mock_chapter_payload
    from backend.workspace.forge import quiz_budget

    c = direct
    if not million:
        provider = c.client.post("/api/v1/providers", json=dict(
            preset_id="openai", name="受限模型", enabled=True, api_key="offline-test-key",
            base_url="http://127.0.0.1:1/v1",
            models=[dict(id="gpt-4.1-mini", display_name="受限", context_window=128000)],
        )).json()
        c.args.update(provider_id=provider["id"], recipient_revision=provider["recipient_revision"],
                      model="gpt-4.1-mini")
    params = {k: c.args[k] for k in ("provider_kind", "provider_id", "model", "recipient_revision")}
    limits = []
    check = quiz_budget.check_wire

    def observe(body, plan, *args, **kwargs):
        check(body, plan, *args, **kwargs)
        limits.append(quiz_budget._ACTIVE.get().token_limit)

    async def intercept(request):
        assert request.url.host == "127.0.0.1"
        payload = _mock_chapter_payload("陶艺") if c.sends else {
            "title": "陶艺", "chapters": [
                {"title": "釉色", "goal": "釉色", "key_concepts": ["釉色"]},
                {"title": "窑炉", "goal": "窑炉", "key_concepts": ["窑炉"]},
            ],
        }
        c.sends.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                             "message": {"role": "assistant", "content": json.dumps(payload)}}]})

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(intercept))
    monkeypatch.setattr(quiz_budget, "check_wire", observe)
    result = c.client.post(c.base + "books/outline", json=dict(params, source_ids=["a", "b"]))
    assert result.is_success, result.text[:200]
    book = result.json()
    path = c.base + "books/" + book["id"]
    url = path + "/chapters/" + book["chapters"][0]["id"]
    estimate = c.client.post(path + "/material-budget", json=params).json()
    assert estimate["book_tokens"] == (400000 if million else 200000)
    assert estimate["chapter_tokens"] == (100000 if million else 50000)
    preview = c.client.post(url + "/preview", json={"selection": params}).json()
    assert len(c.sends) == 1
    compiled = c.client.post(url + "/compile", json=params)
    assert compiled.is_success, compiled.text[:200]
    assert len(c.sends) == 2 and not c.raw
    assert all(req["model"] == params["model"] for req in c.sends)
    assert preview["sources"][0]["excerpt"] in str(c.sends[1])
    assert limits[-1] == estimate["chapter_tokens"] == preview["budget"]["chapter_tokens"]


@pytest.mark.parametrize("when", ["before_generation", "after_script"])
def test_changed_voice_route_never_receives_script(direct, monkeypatch, when):
    c = direct
    provider = c.client.post("/api/v1/providers", json={
        "name": "配音替身", "preset_id": "custom_openai", "protocol": "openai_compat",
        "base_url": "https://voice.invalid/v1", "api_key": "fake-voice",
        "models": [{"id": "fixture-tts", "display_name": "合成", "enabled": True, "slots": ["tts"]}],
    }).json()
    c.args["tts"] = dict(engine="openai_compat", provider_id=provider["id"], model_id="fixture-tts")
    path = "audio-overviews"
    data = _grant(c, path, c.args)
    original = adapters.DEFAULT_HUB_TRANSPORT

    def rotate():
        with c.store.transaction(write=True) as db:
            db.execute("UPDATE provider_configs SET base_url=? WHERE id=?",
                       ("https://other.invalid/v1", provider["id"]))

    async def intercept(request):
        if request.url.host == "api.deepseek.com":
            return await original.handle_async_request(request)
        assert request.url.host == "127.0.0.1"
        c.sends.append(request)
        if when == "after_script":
            rotate()
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": media_answer("audio_overview"),
        }}]})

    speech = []

    async def capture_voice(*args, **kwargs):
        from backend.tests.test_v2_6d_multimedia import _make_valid_mp3_bytes
        speech.append(kwargs["text"])
        return _make_valid_mp3_bytes()

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(intercept))
    monkeypatch.setattr(audio_service.tts_adapter, "synthesize_speech_bytes", capture_voice)
    if when == "before_generation":
        rotate()
    result = c.client.post(c.base + path, json=data)
    assert not speech
    assert result.status_code == 409, result.text[:200]
    assert len(c.raw) == len(c.sends) == int(when == "after_script")
