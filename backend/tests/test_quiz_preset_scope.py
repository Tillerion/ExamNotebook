"""Synthetic course and product-catalog regressions. Never start a CLI or send HTTP."""
import asyncio
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.tests.test_forge_grounding_and_auto_quiz import (
    _make_mcq, _make_store_and_notebook, _seed_source_with_chunks,
)
from backend.workspace.forge import grounding, quiz_budget, quiz_service
from backend.workspace.forge.llm_bridge import ForgeRuntimeTarget
from backend.workspace.providers import adapters, local_cli
from backend.workspace.providers.registry import PRESET_BY_ID, ProviderRuntimeConfig

PRODUCTS = [(p.id, m.id) for p in PRESET_BY_ID.values() for m in p.default_models
            if (m.context_window or 0) >= 1_000_000]


def product(pid, mid):
    preset = PRESET_BY_ID[pid]
    cfg = ProviderRuntimeConfig(id="fixture", preset_id=pid, name=preset.name,
        protocol=preset.protocol, base_url=preset.default_base_url, api_key="offline",
        enabled=True, models=tuple(preset.default_models))
    return ForgeRuntimeTarget(kind="hub", cfg=cfg, model_id=mid)


@pytest.mark.parametrize("pid,mid", PRODUCTS)
def test_product_preview_send_and_overflow(pid, mid, monkeypatch):
    monkeypatch.delenv("EXAMNOTEBOOK_QUIZ_PROFILE_DIR", raising=False)
    target = product(pid, mid)
    router = importlib.import_module("backend.workspace.forge.router")
    for module in (router, quiz_service):
        monkeypatch.setattr(module, "resolve_forge_provider_runtime", lambda *a, **kw: target)
    sent = []
    checked = []
    check = quiz_budget.check_wire

    def observe(body, plan, cfg=None, model=None):
        checked.append(("stdin" if "stdin" in body else "contents" if "contents" in body else "messages",
                        model, len(json.dumps(body, ensure_ascii=False))))
        return check(body, plan, cfg, model)

    monkeypatch.setattr(quiz_budget, "check_wire", observe)
    answer = json.dumps({"title":"海洋", "questions":[_make_mcq(1)]}, ensure_ascii=False)
    def intercept(req):
        sent.append(req.content.decode())
        if pid == "gemini":
            return httpx.Response(200, json={"candidates":[{"content":{"parts":[{"text":answer}]}}]})
        return httpx.Response(200, json={"choices":[{"message":{"content":answer},"finish_reason":"stop"}]})
    monkeypatch.setattr(adapters, "_build_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(intercept)))
    monkeypatch.setattr(local_cli, "_require_launch_path", lambda *a: Path("fake.exe"))
    monkeypatch.setattr(local_cli, "DEFAULT_LOCAL_CLI_RUNNER", None)
    launches = []
    async def spawn(*args, **kwargs):
        launches.append(args)
        event = json.dumps(dict(event="result", status="SUCCESS", response=answer)).encode()
        return SimpleNamespace(stdin=SimpleNamespace(write=lambda raw: sent.append(raw.decode()),
            drain=AsyncMock(), close=Mock()), stdout=SimpleNamespace(readline=AsyncMock(side_effect=[event,b""])),
            stderr=SimpleNamespace(read=AsyncMock(return_value=b"")), wait=AsyncMock(return_value=0))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    headers = {"Origin":"http://127.0.0.1:8146","X-ExamNotebook-Action":"workspace"}
    with TestClient(app, base_url=headers["Origin"]) as client:
        nb = client.post("/api/v1/notebooks",json={"title":"海洋"},headers=headers).json()["id"]
        base = f"/api/v1/notebooks/{nb}/forge/"
        with app.state.workspace.lease() as store:
            _seed_source_with_chunks(store,nb,source_id="ocean",filename="海洋.pdf",kind="pdf",
                chunks=[(i,"潮"*1100,{"kind":"pdf","page":i}) for i in range(1,301)])
        for tier, cap in [("standard",200000),("extended",400000)]:
            args = dict(source_ids=["ocean"], budget_tier=tier)
            before = len(sent)
            preview = client.post(base+"evidence-coverage",json=args,headers=headers).json()
            assert len(sent)==before
            assert preview["budget_tokens"]==cap and "估算" in preview["budget_note"]
            args["counts"] = {"single_choice":1}
            response = client.post(base+"quizzes",json=args,headers=headers)
            assert response.status_code==200, response.text[:300]
            assert len(sent)==before+1 and sent[-1].count("潮")==preview["included_chars"]>120000
            assert len(checked) == len(sent) and checked[-1][1] == mid
            assert checked[-1][0] == {"agy_cli":"stdin","gemini":"contents"}.get(pid, "messages")
            assert cap*.95 < preview["estimated_evidence_tokens"] <= cap
            print("MATRIX",pid,mid,tier,cap,preview["included_chars"],preview["estimated_evidence_tokens"])
        # Enlarge the final system message after planning. Neither HTTP nor process launch may occur.
        original = quiz_service.call_forge_llm_with_runtime
        async def enlarge(*a, **kw):
            kw["system_instructions"] += "潮"*3_500_000
            return await original(*a, **kw)
        monkeypatch.setattr(quiz_service,"call_forge_llm_with_runtime",enlarge)
        started = len(launches)
        response = client.post(base+"quizzes",json=dict(args,extra_prompt="简明"),headers=headers)
        assert response.status_code==422 and "forge_context_budget_exceeded" in response.text
        assert len(sent)==2 and len(launches)==started
        assert len(checked) == 3 and checked[-1][2] > 3500000
        print("BLOCK", pid, mid, *checked[-1], "additional sends=0 launches=0")
        if pid == "openai" and mid == "gpt-4.1":
            monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", original)
            target.cfg.extra["gateway_input"] = 70000
            small = dict(source_ids=["ocean"], budget_tier="extended")
            preview = client.post(base+"evidence-coverage", json=small, headers=headers).json()
            assert preview["budget_tokens"] == 70000 - 2048 - 4096 - 16384
            response = client.post(base+"quizzes", json=dict(args, extra_prompt="紧凑"), headers=headers)
            assert response.status_code == 200, response.text[:300]
            assert len(sent) == 3 and sent[-1].count("潮") == preview["included_chars"]
            print("GATEWAY", preview["budget_tokens"], preview["included_chars"])
            target.cfg.extra["gateway_input"] = 15000
            response = client.post(base+"quizzes", json=dict(args, extra_prompt="更紧凑"), headers=headers)
            assert response.status_code == 422 and len(sent) == 3



@pytest.mark.parametrize("keyword",["仅基于","只根据","仅限"])
def test_split_chapter_ranges_and_scope_denominator(tmp_path, monkeypatch, keyword):
    store,nb = _make_store_and_notebook(tmp_path)
    materials = [("第八章 海岸地貌（上）","岬角"), ("第8讲 海岸（下）","沙洲"),
                 ("教材.pdf","第八章 海岸地貌\n海湾\n第九章 山脉\n越界"),
                 ("第八章 气候","同号无关")] + [(f"第{i+20}章 其他","无关") for i in range(14)]
    for i,(name,body) in enumerate(materials):
        _seed_source_with_chunks(store,nb,source_id=str(i),filename=name+".pdf",kind="pdf",
                                 chunks=[(1,body,{"page":1})])
    with store.transaction() as conn:
        def get(prompt,**kw):
            return grounding.collect_course_evidence(conn,nb,source_ids=list(map(str,range(18))),
                grounding_strategy="local_scope",query_hint=prompt,max_chars=32000,**kw)
        bundle=get(keyword+"第八章 海岸地貌与海岸，先修第二十章")
        assert bundle.scope_mode=="strict_scope"
        assert set(bundle.source_ids)=={"0","2"} and "沙洲" not in bundle.render_prompt_context()
        bundle=get(keyword+"第八章和第八讲 海岸地貌与海岸，先修第二十章")
        assert set(bundle.source_ids)=={"0","1","2"}
        assert not any(t in bundle.render_prompt_context() for t in ("越界","同号无关","无关"))
        summary=bundle.coverage_summary()
        assert summary["scope_source_count"]==3 and summary["source_count"]==18
        assert summary["scope_available_chars"]==bundle.included_chars<bundle.total_available_chars
        assert sum(r["scope_excluded"] for r in bundle.per_source_coverage)==15 and not bundle.truncated
        assert get(keyword+"第八章 海岸地貌",required_source_ids=["3"]).chapter_gaps
        assert len(get("").source_ids)==18


def test_outline_end_and_ocr_local_hit(tmp_path,monkeypatch):
    store,nb = _make_store_and_notebook(tmp_path)
    _seed_source_with_chunks(store,nb,source_id="scan",filename="图片.pdf",kind="pdf",chunks=[
        (1,"引言",{"page":1}),(2,"接续",{"page":2}),(3,"禁止",{"page":3}),
        (4,"杂记\n"+"远"*270+"此处为珊瑚白化的观察",{"page":5}),(5,"无关",{"page":6})])
    monkeypatch.setattr(grounding,"_load_usable_source_outlines",lambda *a:{"scan":[
        dict(title="第三讲 岩石",chunk_start=1,chunk_end=2),
        dict(title="杂记",chunk_start=4,chunk_end=4,is_page_hint=True)]})
    with store.transaction() as conn:
        def get(q):
            return grounding.collect_course_evidence(conn,nb,source_ids=["scan"],query_hint=q,
                grounding_strategy="local_scope",max_chars=32000)
        assert [c.text for c in get("只考第三讲").chunks]==["引言","接续"]
        hit=get("仅基于第十章 珊瑚白化")
        assert not hit.chapter_gaps and hit.parse_warnings and len(hit.chunks)==1
        assert "珊瑚白化" in hit.chunks[0].text
        assert not get("仅基于第十章 火星地貌").chunks


def test_estimator_margin_gateway_and_unknown(monkeypatch):
    from dataclasses import replace
    from backend.workspace.forge.execution_plan import estimate_text_tokens
    monkeypatch.delenv("EXAMNOTEBOOK_QUIZ_PROFILE_DIR", raising=False)
    target = product("openai","gpt-4.1")
    def budget(cfg):
        return grounding.resolve_target_grounding_budget(replace(target,cfg=cfg),16,7500,budget_tier="extended")
    cfg = target.cfg
    counter = budget(cfg).counter
    for sample in ("深海水压和洋流", r"\int_0^{a} x^2\,dx = a^3/3", "def f(x):\n    return x ** 2",
                   "浓度 = 1.02 mg/L + δ²", "混合abc公式 17！" * 50000):
        assert counter.count(sample) >= 1.25 * estimate_text_tokens(sample)
    low = budget(replace(cfg,extra={"gateway_input":70000}))
    assert 0 < low.token_limit < 70000
    assert not budget(replace(cfg,preset_id="custom")).token_limit
    assert not budget(replace(cfg,protocol="gemini")).token_limit
    entry=cfg.find_model(target.model_id)
    assert not budget(replace(cfg,models=(entry.model_copy(update={"context_window":200000}),))).token_limit
    assert not budget(replace(cfg,models=(entry.model_copy(update={"enabled":False}),))).token_limit
    inflated = budget(replace(cfg,models=(entry.model_copy(update={"context_window":4_000_000}),)))
    assert inflated.context_window == entry.context_window
    plan = SimpleNamespace(context_window=4_000_000, context_safety_margin=2048,
        planned_target_tokens=20480, capability=SimpleNamespace(thinking_shares_output_budget=True))
    with quiz_budget.quiz_request(inflated), pytest.raises(quiz_budget.WorkspaceError, match="输入上限"):
        quiz_budget.check_wire({"messages":[{"content":"a" * (2 * (entry.context_window - 12000))}]},
                               plan, cfg, target.model_id)


def test_chapter_set_handles_part_labels_and_file_title_headers(tmp_path):
    store,nb = _make_store_and_notebook(tmp_path)
    names=["第十一章 滨海地理（上篇）.md","第11讲 滨海地理（下篇）.md",
           "第12讲 上篇：泥沙输运.pdf","第十二讲 下篇：堤坝.pdf","第13章 外部.pdf"]
    for i,name in enumerate(names):
        _seed_source_with_chunks(store,nb,source_id=str(i),filename=name,kind="pdf",
                                 chunks=[(1,name+"\n本页内容",{"page":1})])
    with store.transaction() as conn:
        data=grounding.collect_course_evidence(conn,nb,source_ids=list(map(str,range(5))),
            grounding_strategy="local_scope",query_hint="仅基于第十一、十二章",max_chars=32000)
        assert data.chapter_gaps and set(data.source_ids)=={"0"}
        data=grounding.collect_course_evidence(conn,nb,source_ids=list(map(str,range(5))),
            grounding_strategy="local_scope",query_hint="仅基于第十一章和第十一、十二讲",max_chars=32000)
        assert not data.chapter_gaps
        assert set(data.source_ids)=={"0","1","2","3"}


def test_scope_budget_zero_is_not_excluded(tmp_path):
    store,nb = _make_store_and_notebook(tmp_path)
    for i in range(6):
        _seed_source_with_chunks(store,nb,source_id=str(i),filename=f"第{i+1}章 地质.pdf",kind="pdf",
                                 chunks=[(1,"土"*1300,{"page":1})])
    with store.transaction() as conn:
        data=grounding.collect_course_evidence(conn,nb,source_ids=list(map(str,range(6))),
            grounding_strategy="local_scope",query_hint="只考第一至五章",max_chars=800)
        assert data.coverage_summary()["scope_source_count"]==5
        assert any(not i["scope_excluded"] and not i["included_chars"] for i in data.per_source_coverage)
        assert [i["source_id"] for i in data.per_source_coverage if i["scope_excluded"]]==["5"]

def test_local_topic_does_not_expand_generic_file_or_lose_scan(tmp_path):
    store, nb = _make_store_and_notebook(tmp_path)
    for sid, filename, pages in [
        ("scan", "扫描稿.pdf", ["背景", "成因：强风形成的离 岸 流。", "离岸流的防护要点", "洋流类型"]),
        ("other", "海岸专题讲义.pdf", ["基础术语", "无关的沙洲"]),
    ]:
        _seed_source_with_chunks(store, nb, source_id=sid, filename=filename, kind="pdf",
            chunks=[(i,t,{"page":i}) for i,t in enumerate(pages,1)])
    with store.transaction() as conn:
        bundle = grounding.collect_course_evidence(conn,nb,source_ids=["scan","other"],
            grounding_strategy="local_scope", query_hint="仅限海岸专题中的离岸流成因与防护")
        assert bundle.source_ids == ["scan"]
        assert len(bundle.chunks) == 2
        assert "背景" not in bundle.render_prompt_context()


def test_split_suffixes_and_real_chapter_end(tmp_path, monkeypatch):
    store, nb = _make_store_and_notebook(tmp_path)
    files = [
        ("vol1","第三章 港湾地形（上篇）.pdf", ["岬"]),
        ("vol2","第3章 泥沙淤积（下篇）.pdf", ["沙洲的形成"]),
        ("book","教材.pdf", ["第三章 港湾地形详述\n礁", "海蚀", "其他章节"]),
        ("noise","第三章 园林.pdf", ["亭台"]),
    ]
    for sid, name, pages in files:
        _seed_source_with_chunks(store, nb, source_id=sid, filename=name, kind="pdf",
            chunks=[(i,t,{"page":i}) for i,t in enumerate(pages,1)])
    monkeypatch.setattr(grounding, "_load_usable_source_outlines", lambda *a: {
        "book":[dict(title="第三章 港湾地形",chunk_start=1,chunk_end=2)]})
    with store.transaction() as conn:
        bundle = grounding.collect_course_evidence(conn, nb, source_ids=[f[0] for f in files],
            grounding_strategy="local_scope", query_hint="只根据第三章 港湾地形")
        assert set(bundle.source_ids) == {"book","vol1","vol2"}
        assert "其他章节" not in bundle.render_prompt_context()
        assert "海蚀" in bundle.render_prompt_context()


def test_numbered_topic_can_be_a_single_character_and_part_labels_can_be_short(tmp_path):
    store, nb = _make_store_and_notebook(tmp_path)
    for i, title in enumerate(["第七章 铁（上）", "第7章 冶炼（下）", "第七章 铜", "第八章 铁"]):
        _seed_source_with_chunks(store, nb, source_id=str(i), filename=title+".pdf", kind="pdf",
                                 chunks=[(1, "材料"+str(i), {"page":1})])
    with store.transaction() as conn:
        bundle = grounding.collect_course_evidence(conn, nb, source_ids=["0","1","2","3"],
            grounding_strategy="local_scope", query_hint="仅限第七章 铁")
        assert set(bundle.source_ids) == {"0","1"} and not bundle.chapter_gaps


@pytest.mark.parametrize("target,other", [
    ("漆器装饰", "木胎成型"), ("漆器装饰", "螺钿镶嵌"), ("漆器装饰", "漆器装饰史"), ("漆", "螺钿镶嵌"),
])
def test_numbered_title_precedes_inner_topic(tmp_path, target, other):
    store, nb = _make_store_and_notebook(tmp_path)
    for sid, title in [("target", target), ("other", other)]:
        _seed_source_with_chunks(store, nb, source_id=sid, filename=f"第十四章 {title}.pdf",
                                 kind="pdf", chunks=[(1, sid, {"page": 1})])
    with store.transaction() as conn:
        def select(query):
            return grounding.collect_course_evidence(conn, nb, source_ids=["target", "other"],
                grounding_strategy="local_scope", query_hint=query)
        scoped = select(f"仅限第14章{target}中的螺钿镶嵌")
        assert not scoped.chapter_gaps and scoped.source_ids == ["target"]
        assert "other" not in scoped.render_prompt_context()
        ambiguous = select("仅限第十四章")
        assert ambiguous.chapter_gaps and not ambiguous.chunks


@pytest.mark.parametrize("first,second", [
    ("（上）：嵌线", "（下）：贴金"),
    ("上篇—嵌线", "下篇—贴金"),
    ("上卷（嵌线）", "下卷（贴金）"),
    ("（1）：嵌线", "（2）：贴金"),
    ("（上）_嵌线", "（下）_贴金"),
    ("-1", "-2"),
])
def test_numbered_parts_with_subtitles_share_only_the_same_core(tmp_path, first, second):
    store, nb = _make_store_and_notebook(tmp_path)
    files = {"a": "漆器装饰" + first, "b": "漆器装饰" + second,
             "noise": "漆器养护" + second, "prefix": "漆器"}
    for sid, title in files.items():
        _seed_source_with_chunks(store, nb, source_id=sid, filename=f"第十五章 {title}.pdf",
                                 kind="pdf", chunks=[(1, sid, {"page": 1})])
    with store.transaction() as conn:
        for mode in ("只考", "重点"):
            topic = "嵌线" if "嵌线" in first else "漆器装饰"
            scoped = grounding.collect_course_evidence(conn, nb, source_ids=list(files),
                grounding_strategy="local_scope", query_hint=mode + "第15章" + topic)
            assert not scoped.chapter_gaps and set(scoped.source_ids) == {"a", "b"}
