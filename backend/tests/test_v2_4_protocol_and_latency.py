"""Task 6 tests: Answer v4 natural mixed streaming, Pedagogy Kernel, SIWC boundary, and P95 latency."""

from __future__ import annotations

import json
import math
import time
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import subscription
from backend.workspace.common import register_workspace_errors
from backend.workspace.conversations import router as conversations_router
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge.answer import validate_answer
from backend.workspace.knowledge.contracts import TurnInput
from backend.workspace.knowledge.index_store import load_current_chunks
from backend.workspace.knowledge.provider import generate_answer
from backend.workspace.knowledge.retrieval import retrieve
from backend.workspace.knowledge.turn_routes import router as turn_router
from backend.workspace.knowledge.turns import TurnService
from backend.workspace.knowledge.v4_protocol import (
    parse_v4_raw_text_to_parts,
    validate_and_finalize_v4_answer,
)
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.providers import adapters as hub_adapters
from backend.workspace.providers.routes import router as providers_router

WRITE_HEADERS = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}


def _build_isolated_app(tmp_path) -> tuple[FastAPI, WorkspaceManager, TestClient]:
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    app = FastAPI()
    app.state.workspace = mgr
    app.state.turn_service = TurnService(
        mgr,
        load_current_chunks=load_current_chunks,
        retrieve=retrieve,
        generate_answer=generate_answer,
        validate_answer=validate_answer,
        provider_name="offline",
    )
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")
    app.include_router(providers_router, prefix="/api/v1")
    app.include_router(turn_router, prefix="/api/v1")
    client = TestClient(app, base_url="http://127.0.0.1")
    return app, mgr, client


def _create_nb_and_conv(client: TestClient) -> tuple[str, str]:
    nb = client.post(
        "/api/v1/notebooks",
        headers=WRITE_HEADERS,
        json={"title": "高数测试课"},
    ).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations",
        headers=WRITE_HEADERS,
        json={"title": "主会话"},
    ).json()
    return nb["id"], conv["id"]


def _seed_hub_provider(client: TestClient) -> str:
    res = client.post(
        "/api/v1/providers",
        headers=WRITE_HEADERS,
        json={
            "name": "Test Hub",
            "preset_id": "deepseek",
            "api_key": "sk-test-1234567890",
            "enabled": True,
        },
    )
    assert res.status_code in (200, 201), res.text
    return res.json()["id"]


def _parse_sse_frames(body: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


def test_turn_input_turn_intent_normalization_and_validation():
    ti = TurnInput(
        run_id=uuid.uuid4(),
        question="请帮我分析",
        mode="free",
        selected_source_ids=[],
        response_format="v4",
        turn_intent="diagnose_error",
    )
    assert ti.turn_intent == "diagnose"
    ti2 = TurnInput(
        run_id=uuid.uuid4(),
        question="出个脚手架",
        mode="free",
        selected_source_ids=[],
        response_format="v4",
        turn_intent="guided_step",
    )
    assert ti2.turn_intent == "scaffold"


def test_v4_parser_handles_money_specs_widgets_and_rejects_external_cdn():
    raw = (
        "这道题预算为 $100，成本公式为 $C(q) = q^2 + 10$。\n\n"
        "```spec\n"
        '{"op":"add","path":"/root","value":"root"}\n'
        '{"op":"add","path":"/elements","value":{"root":{"type":"BoundaryCard","props":{"title":"洛必达法则条件","premises":["$0/0$ 或 $\\\\infty/\\\\infty$ 型"],"failureBoundaries":["分母导数为零时失效"]}}}}\n'
        '{"op":"add","path":"/__proto__/polluted","value":true}\n'
        "```\n\n"
        "```widget\n"
        '<!-- meta {"title":"离线演示","height":280,"libs":["three"]} -->\n'
        "<style>.box{color:#111}</style>\n"
        '<div class="box">OK</div>\n'
        "<script>window.THREE && window.StudySandbox.ready();</script>\n"
        "```\n\n"
        "```widget\n"
        '<!-- meta {"title":"非法外网","libs":["three"]} -->\n'
        '<script src="https://cdn.example.com/evil.js"></script>\n'
        "```"
    )
    parts = parse_v4_raw_text_to_parts(raw)
    kinds = [p.kind for p in parts]
    # External CDN widget is degraded to markdown note, not executed as widget
    assert kinds == ["markdown", "spec", "widget", "markdown"]
    assert "$100" in (parts[0].content or "")
    assert parts[1].spec is not None
    assert parts[1].spec["root"] == "root"
    assert "__proto__" not in json.dumps(parts[1].spec)
    assert parts[2].meta == {"libs": ["three"], "title": "离线演示", "height": 280}
    assert "忽略不符合本地安全沙箱规范" in (parts[3].content or "")


def test_v4_citation_guard_strips_hallucinated_ids_and_extracts_followup():
    from backend.workspace.knowledge.contracts import CitationSnapshot, PdfLocator

    c1 = CitationSnapshot(
        citation_id="S1",
        source_id=str(uuid.uuid4()),
        source_version=1,
        index_version=1,
        filename="第2章_极限.pdf",
        locator=PdfLocator(kind="pdf", page=12),
        excerpt="洛必达法则前提要求分子分母在邻域内可导。",
    )
    out = validate_and_finalize_v4_answer(
        "结论见教材定义 [S1]，切勿轻信 [S99] 的错误说法。\n[推荐追问] 请再举例说明洛必达法则何时失效。",
        mode="sources_only",
        provider="hub",
        citations_by_id={"S1": c1},
        include_followup=True,
    )
    assert "[S1]" in out.raw_text
    assert "[S99]" not in out.raw_text
    assert [c.citation_id for c in out.citations] == ["S1"]
    assert out.suggested_followup == "请再举例说明洛必达法则何时失效。"


def test_codex_siwc_v4_keeps_zero_tools_and_omits_json_schema(tmp_path, monkeypatch):
    _, _, client = _build_isolated_app(tmp_path)
    nb_id, conv_id = _create_nb_and_conv(client)

    captured: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "slug": "gpt-test-v4",
                            "display_name": "GPT Test V4",
                            "visibility": "list",
                            "supports_structured_outputs": False,
                            "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
                            "default_reasoning_level": "low",
                        }
                    ]
                },
            )
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        sse_lines = [
            f'data: {json.dumps({"type": "response.output_text.delta", "delta": "步骤一：$100 本金，"})}\n\n',
            f'data: {json.dumps({"type": "response.output_text.delta", "delta": "直接流式返回！"})}\n\n',
            f'data: {json.dumps({"type": "response.completed", "response": {"status": "completed", "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "步骤一：$100 本金，直接流式返回！"}]}], "usage": {"input_tokens": 42, "output_tokens": 18}}})}\n\n',
        ]
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content="".join(sse_lines).encode("utf-8"),
        )

    from backend.workspace.knowledge import provider as provider_mod

    subscription.clear_model_catalog_cache()
    monkeypatch.setenv(provider_mod.WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(
        subscription,
        "grant",
        lambda: {"access_token": "tok-test", "account_id": "acct_1", "expires_at": int(time.time()) + 3600},
    )
    monkeypatch.setattr(provider_mod, "DEFAULT_RESPONSES_TRANSPORT", httpx.MockTransport(_handler))

    res = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers={**WRITE_HEADERS, "X-ExamNotebook-Turn-Intent": "scaffold"},
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我逐步拆解极限题",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "response_format": "v4",
            "reasoning_effort": "low",
        },
    )
    assert res.status_code == 200, res.text
    frames = _parse_sse_frames(res.text)
    assert not [d for ev, d in frames if ev == "error"], frames
    deltas = [d["text"] for ev, d in frames if ev == "delta"]
    assert "".join(deltas) == "步骤一：$100 本金，直接流式返回！"
    completed = [d for ev, d in frames if ev == "completed"][0]
    asst_json = completed["messages"][1]["content_json"]
    assert asst_json["schema_version"] == 4
    assert asst_json["turn_intent"] == "scaffold"
    assert len(captured) == 1
    assert captured[0]["tools"] == []
    assert captured[0]["store"] is False
    assert captured[0]["stream"] is True
    assert "text" not in captured[0]
    assert "Step-by-Step" in captured[0]["instructions"]
    assert "StepScaffold" in captured[0]["instructions"]


@pytest.mark.parametrize("version", ["v2", "v3", "v4"])
@pytest.mark.parametrize("shared", [False, True])
def test_switch_hub_keeps_old_turns_readable_and_respects_course_policy(
    tmp_path, monkeypatch, version, shared
):
    _, mgr, client = _build_isolated_app(tmp_path)
    nb_id, conv_id = _create_nb_and_conv(client)
    a = _seed_hub_provider(client)
    b = _seed_hub_provider(client)
    assert a != b
    from backend.workspace.preferences import NotebookLearningOverride, save_notebook_learning_override

    with mgr.lease() as store, store.transaction(write=True) as conn:
        save_notebook_learning_override(conn, nb_id, NotebookLearningOverride(share_across_providers=shared))
    base = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}"
    requests = []

    def reply(request):
        requests.append(request.content.decode("utf-8"))
        text = f"orchid-answer-{len(requests)}"
        if version != "v4" and len(requests) in (1, 2, 4):
            part = {"origin": "general", "markdown": text, "citation_ids": []}
            if version == "v3":
                text = json.dumps({"blocks": [dict(part, kind="markdown", basis=None)]})
            else:
                text = json.dumps({"parts": [part]})
        data = {"choices": [{"index": 0, "delta": {"content": text}}]}
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"},
            content=f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n".encode(),
        )

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(reply))

    def ask(platform, question, fmt):
        res = client.post(
            f"{base}/turns", headers=WRITE_HEADERS,
            json={"run_id": str(uuid.uuid4()), "question": question, "mode": "free",
                  "selected_source_ids": [], "provider": "hub", "provider_id": platform,
                  "response_format": fmt},
        )
        assert res.status_code == 200, res.text
        frames = _parse_sse_frames(res.text)
        assert frames[-1][0] == "completed", frames[-1]
        answer = frames[-1][1]["messages"][1]["content_json"]
        assert answer["schema_version"] == int(fmt[1:])
        assert "context_scope_hash" not in answer

    ask(a, "violet-question-1", version)
    ask(a, "violet-question-2", version)
    assert "violet-question-1" in requests[1] and "orchid-answer-1" in requests[1]
    ask(b, "new topic", "v4")
    assert len(requests) == 3
    if shared:
        assert "violet-question-1" in requests[2] and "orchid-answer-2" in requests[2]
    else:
        assert "violet-question" not in requests[2] and "orchid-answer" not in requests[2]
    ask(b, "second topic", version)
    assert "new topic" in requests[3] and "orchid-answer-3" in requests[3]
    if shared:
        assert "violet-question-2" in requests[3]
    else:
        assert "violet-question" not in requests[3]
    hist = client.get(f"{base}/messages").json()
    assert len(hist) == 8 and "orchid-answer-1" in json.dumps(hist)
    assert "context_scope_hash" not in json.dumps(hist)

    # Simulate reopening a conversation created before scope stamps existed.
    with mgr.lease() as store, store.transaction(write=True) as conn:
        for message in hist[1::2]:
            conn.execute("UPDATE messages SET content_json = ? WHERE id = ?",
                         (json.dumps(message["content_json"]), message["id"]))
    assert client.get(f"{base}/messages").json() == hist
    ask(b, "another question", "v4")
    assert len(requests) == 5
    assert "orchid-answer" not in requests[4] and "second topic" not in requests[4]


def test_hub_v4_diagnose_pedagogy_mixed_spec_and_v1_v2_v3_v4_coexistence(tmp_path, monkeypatch):
    _, mgr, client = _build_isolated_app(tmp_path)
    nb_id, conv_id = _create_nb_and_conv(client)
    provider_id = _seed_hub_provider(client)

    # Seed legacy v1 / v2 / v3 messages in same conversation before running v4 turn
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            now = "2026-12-01T10:00:00Z"
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                "VALUES (?, ?, 1, 'user', ?, ?, 'complete')",
                (str(uuid.uuid4()), conv_id, json.dumps({"text": "历史问题1"}), now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                "VALUES (?, ?, 2, 'assistant', ?, ?, 'complete')",
                (
                    str(uuid.uuid4()),
                    conv_id,
                    json.dumps(
                        {
                            "schema_version": 2,
                            "mode": "free",
                            "provider": "offline",
                            "parts": [{"origin": "demo", "markdown": "旧版 v2 回答", "citation_ids": []}],
                            "citations": [],
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                "VALUES (?, ?, 3, 'user', ?, ?, 'complete')",
                (str(uuid.uuid4()), conv_id, json.dumps({"text": "历史问题2"}), now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                "VALUES (?, ?, 4, 'assistant', ?, ?, 'complete')",
                (
                    str(uuid.uuid4()),
                    conv_id,
                    json.dumps(
                        {
                            "schema_version": 3,
                            "mode": "free",
                            "provider": "hub",
                            "blocks": [
                                {"kind": "markdown", "origin": "general", "basis": None, "markdown": "旧版 v3 富回答", "citation_ids": []}
                            ],
                            "citations": [],
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )

    recorded_bodies: list[dict] = []
    v4_reply = (
        "### 题目与作答转写\n"
        "> 学生原解：令 $\\\\lim_{x\\\\to 0}\\\\frac{e^x-1-x}{x^2}=1$，价格为 $100。\n\n"
        "**第一处断点**：直接套用等价无穷小替换减法 $e^x - 1 \\\\sim x$ 时忽略了高阶项，导致分子退化。\n\n"
        "```spec\n"
        '{"op":"add","path":"/root","value":"diag-acc"}\n'
        '{"op":"add","path":"/elements","value":{"diag-acc":{"type":"Accordion","props":{"items":[{"id":"opt","title":"展开查看考场最优解","content":"用泰勒展开 $e^x = 1 + x + \\\\frac{1}{2}x^2 + o(x^2)$ 直接得 $\\\\frac{1}{2}$。","defaultOpen":false}]}}}}\n'
        "```\n"
        "[推荐追问] 想再练一道泰勒展开减法代换的陷阱题吗？"
    )

    def _hub_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        recorded_bodies.append(body)
        assert "response_format" not in body
        chunks = [v4_reply[i : i + 28] for i in range(0, len(v4_reply), 28)]
        sse = []
        for idx, ch in enumerate(chunks):
            evt = {
                "choices": [{"index": 0, "delta": {"content": ch}}],
                **(
                    {"usage": {"prompt_tokens": 110, "completion_tokens": 95}}
                    if idx == len(chunks) - 1
                    else {}
                ),
            }
            sse.append(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n")
        sse.append("data: [DONE]\n\n")
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content="".join(sse).encode("utf-8"),
        )

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(_hub_handler))

    res = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我看看这步哪里错了：我算出来是1",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": provider_id,
            "response_format": "v4",
            "turn_intent": "diagnose",
        },
    )
    assert res.status_code == 200, res.text
    frames = _parse_sse_frames(res.text)
    completed = [d for ev, d in frames if ev == "completed"][0]
    asst = completed["messages"][1]["content_json"]
    assert asst["schema_version"] == 4
    assert asst["turn_intent"] == "diagnose"
    assert asst["suggested_followup"] == "想再练一道泰勒展开减法代换的陷阱题吗？"
    assert [p["kind"] for p in asst["parts"]] == ["markdown", "spec"]
    assert recorded_bodies[0]["messages"][0]["role"] == "system"
    sys_msg = recorded_bodies[0]["messages"][0]["content"]
    assert "ERROR & HANDWRITING DIAGNOSIS" in sys_msg
    assert "Accordion" in sys_msg

    # Verify full conversation history reload contains v1, v2, v3, and v4 together cleanly
    hist = client.get(f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages").json()
    assert len(hist) == 6
    assert hist[1]["content_json"]["schema_version"] == 2
    assert hist[3]["content_json"]["schema_version"] == 3
    assert hist[5]["content_json"]["schema_version"] == 4

    # Verify context usage accounting understands v4 turns alongside v2/v3
    ctx = client.get(f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/context").json()
    assert ctx["active_turns"] == 3


def test_hot_pure_text_first_token_overhead_p95_under_300ms(tmp_path, monkeypatch):
    _, _, client = _build_isolated_app(tmp_path)
    nb_id, conv_id = _create_nb_and_conv(client)
    provider_id = _seed_hub_provider(client)

    upstream_emit_ts: list[float] = []

    class _MockAsyncDeltaStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            # Mark exact time upstream sends the first content delta over SSE
            upstream_emit_ts.append(time.perf_counter())
            first_evt = {"choices": [{"index": 0, "delta": {"content": "你好"}}]}
            yield f"data: {json.dumps(first_evt, ensure_ascii=False)}\n\n".encode("utf-8")
            last_evt = {
                "choices": [{"index": 0, "delta": {"content": "，这里是纯文本首字流式基准测试。"}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 12},
            }
            yield f"data: {json.dumps(last_evt, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

    class _AsyncBenchmarkTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_MockAsyncDeltaStream(),
            )

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", _AsyncBenchmarkTransport())

    # Warm-up run (fills SQLite connection state & FastAPI app warm path)
    warm = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "预热热启动",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": provider_id,
            "response_format": "v4",
        },
    )
    assert warm.status_code == 200

    backend_overheads_ms: list[float] = []
    client_overheads_ms: list[float] = []

    for i in range(20):
        idx_before = len(upstream_emit_ts)
        with client.stream(
            "POST",
            f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": f"热启动测试 #{i}",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "hub",
                "provider_id": provider_id,
                "response_format": "v4",
            },
        ) as resp:
            assert resp.status_code == 200
            first_client_delta_ts: float | None = None
            raw_chunks: list[str] = []
            for line in resp.iter_lines():
                raw_chunks.append(line)
                if first_client_delta_ts is None and '"你好"' in line:
                    first_client_delta_ts = time.perf_counter()

        assert len(upstream_emit_ts) == idx_before + 1
        assert first_client_delta_ts is not None
        client_overheads_ms.append((first_client_delta_ts - upstream_emit_ts[-1]) * 1000.0)

        frames = _parse_sse_frames("\n".join(raw_chunks))
        completed = [d for ev, d in frames if ev == "completed"][0]
        timing = completed["messages"][1]["content_json"]["timing"]
        assert timing["retrieval_ms"] == 0
        assert isinstance(timing["upstream_to_sse_overhead_ms"], int)
        backend_overheads_ms.append(float(timing["upstream_to_sse_overhead_ms"]))

    sorted_client = sorted(client_overheads_ms)
    sorted_backend = sorted(backend_overheads_ms)
    p95_idx = min(len(sorted_client) - 1, max(0, math.ceil(0.95 * len(sorted_client)) - 1))
    assert sorted_backend[p95_idx] <= 300.0, f"Backend P95 overhead too high: {sorted_backend}"
    assert sorted_client[p95_idx] <= 300.0, f"Client P95 overhead too high: {sorted_client}"


def test_v4_pedagogy_kernel_supports_all_preference_enum_combinations():
    from backend.workspace.knowledge.v4_protocol import build_pedagogy_kernel_instructions
    from backend.workspace.preferences import EffectiveLearningProfile

    for guidance in ("step_by_step", "direct", "socratic"):
        for boundary in ("moderate", "proactive", "off"):
            for ui_pref in ("auto", "proactive", "text_first"):
                profile = EffectiveLearningProfile(
                    guidance_mode=guidance,
                    boundary_remind=boundary,
                    ui_preference=ui_pref,
                )
                lines, meta = build_pedagogy_kernel_instructions(
                    profile, turn_intent="auto", question="如何判定函数极限存在？"
                )
                joined = "\n".join(lines)
                assert joined.strip()
                assert meta["guidance_mode"] == guidance
                assert meta["boundary_remind"] == boundary
                assert meta["ui_preference"] == ui_pref


def test_v4_protocol_parses_native_mermaid_chart_and_shorthand_spec():
    from backend.workspace.knowledge.v4_protocol import parse_v4_raw_text_to_parts

    raw = (
        "下面给出标准 ER 图：\n\n"
        "```mermaid\n"
        "erDiagram\n"
        '  STUDENT }o--o{ COURSE : "选修(m:n)"\n'
        "```\n\n"
        "各题型分值分布：\n\n"
        "```chart\n"
        '{"title":"各题型分值","chartType":"bar","categories":["单选","填空"],"series":[{"name":"分值","data":[10,15]}]}\n'
        "```\n\n"
        "```spec\n"
        '{"type":"BoundaryCard","props":{"title":"不考边界","failureBoundaries":["第8-10章不考"]}}\n'
        "```\n"
    )
    parts = parse_v4_raw_text_to_parts(raw)
    spec_parts = [p for p in parts if p.kind == "spec"]
    assert len(spec_parts) == 3
    assert spec_parts[0].spec["elements"]["mermaid"]["type"] == "MermaidDiagram"
    assert "erDiagram" in spec_parts[0].spec["elements"]["mermaid"]["props"]["chart"]
    assert spec_parts[1].spec["elements"]["chart"]["type"] == "Chart"
    assert spec_parts[1].spec["elements"]["chart"]["props"]["series"][0]["data"] == [10, 15]
    assert spec_parts[2].spec["elements"]["root"]["type"] == "BoundaryCard"


def test_v246_widget_css_preserved_unclosed_script_recovered_and_svg_ns_allowed():
    from backend.workspace.knowledge.contracts import CitationSnapshot, PdfLocator

    c1 = CitationSnapshot(
        citation_id="S1",
        source_id=str(uuid.uuid4()),
        source_version=1,
        index_version=1,
        filename="第2章_线性变换.pdf",
        locator=PdfLocator(kind="pdf", page=8),
        excerpt="二维矩阵线性变换。",
    )
    raw = (
        "结论见教材 [S1] [S99] 。\n\n"
        "```widget\n"
        '<!-- meta {"title":"矩阵实验室","height":380,"libs":["echarts"]} -->\n'
        "<style>\n"
        "#mtlab .cvwrap { display: flex; }\n"
        ".card .lab { color: var(--sn-muted); }\n"
        "</style>\n"
        '<div id="mtlab"><div class="cvwrap"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"></svg></div></div>\n'
        "<script>\n"
        "(function(){ const x = 1; //init chart\n"
        "window.__ok = x; })();\n"
        "```\n"
    )
    out = validate_and_finalize_v4_answer(
        raw,
        mode="mixed",
        provider="hub",
        citations_by_id={"S1": c1},
    )
    assert "结论见教材 [S1]。" in out.raw_text
    assert "[S99]" not in out.raw_text
    widget_parts = [p for p in out.parts if p.kind == "widget"]
    assert len(widget_parts) == 1
    w = widget_parts[0]
    assert "#mtlab .cvwrap" in (w.style or "")
    assert ".card .lab" in (w.style or "")
    assert "http://www.w3.org/2000/svg" in (w.html or "")
    assert "window.__ok = x;" in (w.script or "")
    assert "<script" not in (w.html or "").lower()

    # Also verify ```html carrying <!-- meta {...} --> auto-upgrades to interactive widget
    html_as_widget = (
        "先看演示：\n\n"
        "```html\n"
        '<!-- meta {"title":"矩阵实验室","height":420,"libs":[]} -->\n'
        "<style>.a .b { color: red; }</style>\n"
        '<div class="a"><span class="b">OK</span></div>\n'
        "<script>console.log(1);</script>\n"
        "```\n"
    )
    parts = parse_v4_raw_text_to_parts(html_as_widget)
    assert [p.kind for p in parts] == ["markdown", "widget"]
    assert parts[1].meta["title"] == "矩阵实验室"
    assert ".a .b" in (parts[1].style or "")

    # Also verify spec JSON with swapped trailing brackets (e.g. "}}]}") auto-repairs cleanly
    swapped_quiz = (
        "来检验一下：\n\n"
        "```spec\n"
        '{"type":"Quiz","props":{"title":"m:n测试","questions":[{"id":"q1","questionType":"single","prompt":"选哪项？","options":[{"id":"A","text":"独立成表"}],"correctOptionId":"A","explanation":"必须独立成表。"}}]}\n'
        "```\n"
    )
    q_parts = parse_v4_raw_text_to_parts(swapped_quiz)
    assert [p.kind for p in q_parts] == ["markdown", "spec"]
    assert q_parts[1].spec["elements"]["root"]["type"] == "Quiz"


def test_v4_strict_sources_distinguishes_derived_partial_conflicting_and_unknown_answers():
    from backend.workspace.knowledge.v4_protocol import (
        INSUFFICIENT_EVIDENCE_MESSAGE, build_v4_system_instructions,
    )

    prompt, _ = build_v4_system_instructions(
        "sources_only", has_evidence=True, has_context=True,
        question="求平均速率并说明测量人的姓名。只写结果和引用。",
    )
    assert "逐项核对" in prompt and "单位" in prompt and "可直接算出" in prompt
    assert "先回答有依据的部分" in prompt and "冲突" in prompt
    assert "未提及" in prompt and "只回答所问" in prompt
    assert INSUFFICIENT_EVIDENCE_MESSAGE in prompt
    grouped, _ = build_v4_system_instructions(
        "sources_only", has_evidence=True, has_context=False, question="请逐项回答。",
    )
    assert "每个问题只列一次" in grouped and "不写拒答前言" in grouped
    assert "每个问题只列一次" not in prompt
    assert "authoritative course evidence" in prompt
    for mode, evidence in [("mixed", True), ("free", False), ("sources_only", False)]:
        other, _ = build_v4_system_instructions(mode, has_evidence=evidence, has_context=False)
        assert INSUFFICIENT_EVIDENCE_MESSAGE not in other
        assert "先回答有依据的部分" not in other


def test_v246_smart_auto_triggers_keep_casual_chat_clean_and_inject_on_demand_cards():
    from backend.workspace.knowledge.v4_protocol import build_v4_system_instructions

    casual, _ = build_v4_system_instructions(
        "free", has_evidence=False, has_context=False, question="解释一下 BCNF 范式的定义"
    )
    assert "correctOptionId" not in casual
    assert "Flashcards" not in casual
    assert "ClarifyCard" not in casual

    quiz_prompt, _ = build_v4_system_instructions(
        "free", has_evidence=False, has_context=False, question="帮我出2道 BCNF 选择题考考我"
    )
    assert '"type":"Quiz"' in quiz_prompt
    assert "correctOptionId" in quiz_prompt
    assert '"type":"Flashcards"' not in quiz_prompt

    fc_prompt, _ = build_v4_system_instructions(
        "free", has_evidence=False, has_context=False, question="做3张事务隔离级别的记忆闪卡"
    )
    assert '"type":"Flashcards"' in fc_prompt
    assert '"type":"Quiz"' not in fc_prompt

    clarify_prompt, _ = build_v4_system_instructions(
        "free", has_evidence=False, has_context=False, question="快期末了，完全不知道从哪开始复习数据库"
    )
    assert '"type":"ClarifyCard"' in clarify_prompt
    assert '"type":"Quiz"' not in clarify_prompt


def test_v247_adaptive_reasoning_router_and_live_thinking_sse(tmp_path, monkeypatch):
    from backend.workspace.knowledge.learning import LearningAidRequest
    from backend.workspace.knowledge.v4_protocol import resolve_adaptive_reasoning_effort

    # 1. Routine questions default to fast mode ("off" on toggle providers, "minimal"/"low" on tiered)
    assert (
        resolve_adaptive_reasoning_effort(
            None,
            provider_preset_id="zhipu_coding",
            model="glm-5",
            available_efforts=["off", "on"],
            question="帮我画一张学生-选修-课程的 ER 图",
        )
        == "off"
    )
    assert (
        resolve_adaptive_reasoning_effort(
            "auto",
            provider_preset_id="deepseek",
            model="deepseek-chat",
            available_efforts=["off", "on"],
            question="解释一下什么是 B+ 树索引",
        )
        == "off"
    )
    assert (
        resolve_adaptive_reasoning_effort(
            "auto",
            provider_preset_id="gemini",
            model="gemini-3-flash-preview",
            available_efforts=["minimal", "low", "medium", "high"],
            question="总结数据库三级模式结构",
        )
        == "minimal"
    )

    # 2. Complex derivations, error diagnosis, interactive widgets escalate to deep reasoning
    assert (
        resolve_adaptive_reasoning_effort(
            "auto",
            provider_preset_id="zhipu_coding",
            model="glm-5",
            available_efforts=["off", "on"],
            question="帮我证明这个关系分解是否满足无损连接并求候选码",
        )
        == "on"
    )
    assert (
        resolve_adaptive_reasoning_effort(
            None,
            provider_preset_id="zhipu_coding",
            model="glm-5",
            available_efforts=["off", "on"],
            question="看下我的步骤哪里错了",
            turn_intent="diagnose",
        )
        == "on"
    )
    assert (
        resolve_adaptive_reasoning_effort(
            "auto",
            provider_preset_id="zhipu_coding",
            model="glm-5",
            available_efforts=["off", "on"],
            question="给个滑块看看参数变化",
            learning_aids=LearningAidRequest(requested=["interactive"]),
        )
        == "on"
    )

    # 3. Explicit user overrides are always honored verbatim
    assert (
        resolve_adaptive_reasoning_effort(
            "on",
            provider_preset_id="zhipu_coding",
            model="glm-5",
            available_efforts=["off", "on"],
            question="什么是主码",
        )
        == "on"
    )
    assert (
        resolve_adaptive_reasoning_effort(
            "off",
            provider_preset_id="zhipu_coding",
            model="glm-5",
            available_efforts=["off", "on"],
            question="严格证明无损连接分解",
        )
        == "off"
    )

    # 4. End-to-end SSE emits live `thinking` events from reasoning_content without polluting answer text
    _, _, client = _build_isolated_app(tmp_path)
    nb_id, conv_id = _create_nb_and_conv(client)
    provider_id = _seed_hub_provider(client)

    def _thinking_handler(request: httpx.Request) -> httpx.Response:
        frames = [
            {"choices": [{"index": 0, "delta": {"reasoning_content": "先检查等价无穷小前提："}}]},
            {"choices": [{"index": 0, "delta": {"reasoning_content": "分子存在加减相消，需要展开到二阶。"}}]},
            {"choices": [{"index": 0, "delta": {"content": "正确答案是 $\\frac{1}{2}$。"}}], "usage": {"prompt_tokens": 30, "completion_tokens": 25}},
        ]
        sse = "".join(f"data: {json.dumps(f, ensure_ascii=False)}\n\n" for f in frames) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(_thinking_handler))

    res = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我推导求极限 e^x - 1 - x 除以 x^2",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": provider_id,
            "response_format": "v4",
            "reasoning_effort": "auto",
        },
    )
    assert res.status_code == 200, res.text
    sse_frames = _parse_sse_frames(res.text)
    thinking_chunks = [d["text"] for ev, d in sse_frames if ev == "thinking"]
    assert "".join(thinking_chunks) == "先检查等价无穷小前提：分子存在加减相消，需要展开到二阶。"
    completed = [d for ev, d in sse_frames if ev == "completed"][0]
    asst_raw = completed["messages"][1]["content_json"]["raw_text"]
    assert "正确答案是" in asst_raw
    assert "先检查等价无穷小前提" not in asst_raw


def test_v247_zhipu_flashx_always_thinking_uses_top_level_reasoning_effort(monkeypatch):
    import asyncio
    from backend.workspace.providers.registry import ProviderModelEntry, ProviderRuntimeConfig

    captured_bodies: list[dict] = []

    def _capture_handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        sse = (
            'data: {"choices":[{"index":0,"delta":{"content":"OK"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse.encode("utf-8"))

    cfg = ProviderRuntimeConfig(
        id="z1",
        preset_id="zhipu_coding",
        name="智谱",
        protocol="openai_compat",
        base_url="https://open.bigmodel.cn/api/coding/paas/v4",
        api_key="test-key",
        enabled=True,
        models=[ProviderModelEntry(id="glm-5.3-flashx", display_name="GLM 5.3 FlashX", supports_reasoning=True)],
    )
    res_fast = asyncio.run(
        hub_adapters.run_hub_completion(
            cfg,
            model="glm-5.3-flashx",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="off",
            transport=httpx.MockTransport(_capture_handler),
        )
    )
    assert res_fast.reasoning_effort == "low"
    assert captured_bodies[-1].get("reasoning_effort") == "low"
    assert "thinking" not in captured_bodies[-1]

    res_deep = asyncio.run(
        hub_adapters.run_hub_completion(
            cfg,
            model="glm-5.3-flashx",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="on",
            transport=httpx.MockTransport(_capture_handler),
        )
    )
    assert res_deep.reasoning_effort == "high"
    assert captured_bodies[-1].get("reasoning_effort") == "high"
    assert "thinking" not in captured_bodies[-1]
