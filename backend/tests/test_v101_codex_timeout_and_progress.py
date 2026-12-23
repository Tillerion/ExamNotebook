"""Regression tests for ExamNotebook v1.0.1 Codex timeout, SSE progress, wrapper removal & chat timeouts."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from backend import subscription
from backend.workspace.common import utc_now
from backend.workspace.db import WorkspaceManager
from backend.workspace.forge import (
    audio_service,
    blueprint_service,
    book_service,
    html_service,
    llm_bridge,
    quiz_service,
    verifier_service,
)
from backend.workspace.forge.book_service import (
    BookBlockRewriteRequest,
    BookChapterCompileRequest,
)
from backend.workspace.forge.models import (
    ExamPaperCreateRequest,
    InteractiveHtmlCreateRequest,
    InteractiveHtmlRefineRequest,
    QuizCreateRequest,
    QuizQuestion,
)
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge import turns as knowledge_turns
from backend.workspace.knowledge.contracts import ProviderEvidence


_FAKE_ACCOUNT = {
    "access_token": "secret-access-token-do-not-leak-987654",
    "refresh_token": "secret-refresh-token-do-not-leak",
    "sub": "user-sub-test",
    "client_id": "client-test",
    "expires_at": 9_999_999_999,
}

_FAKE_CATALOG = {
    "models": [
        {
            "slug": "gpt-6.3-astra",
            "display_name": "GPT-6.3 Astra",
            "visibility": "list",
            "supported_in_api": True,
            "supported_reasoning_levels": [
                {"effort": "low"},
                {"effort": "medium"},
                {"effort": "high"},
                {"effort": "xhigh"},
                {"effort": "max"},
            ],
            "default_reasoning_level": "medium",
            "input_modalities": ["text", "image"],
            "supports_reasoning_summaries": True,
        }
    ]
}


def _sse_event(obj: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")


def _completed_event(model: str, text: str) -> bytes:
    return _sse_event(
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "model": model,
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ],
                "usage": {"input_tokens": 120, "output_tokens": 45},
            },
        }
    )


def test_codex_siwc_sse_streams_reasoning_activity_and_text_progress(monkeypatch):
    """Codex SIWC streams activity, reasoning deltas, and text deltas to Forge stage callbacks."""
    captured_payload: dict[str, Any] = {}
    final_html = "<!DOCTYPE html><html><head><title>Demo</title></head><body><h1>OK</h1></body></html>"

    class _StreamingBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _sse_event({"type": "response.created"})
            yield _sse_event({"type": "response.in_progress"})
            yield _sse_event({"type": "response.output_item.added", "item": {"type": "reasoning"}})
            yield _sse_event(
                {
                    "type": "response.reasoning_summary_text.delta",
                    "delta": "先分析时间复杂度与主定理边界条件",
                }
            )
            yield _sse_event(
                {
                    "type": "response.reasoning_text.delta",
                    "delta": "，再设计交互动画步骤。",
                }
            )
            yield _sse_event(
                {
                    "type": "response.output_text.delta",
                    "delta": final_html[:35],
                }
            )
            yield _sse_event(
                {
                    "type": "response.output_text.delta",
                    "delta": final_html[35:],
                }
            )
            yield _completed_event("gpt-6.3-astra", final_html)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_FAKE_CATALOG)
        if request.url.path.endswith("/responses"):
            captured_payload.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=_StreamingBody(),
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_run = subscription.run_structured_response
    stats_out: dict[str, Any] = {}

    async def _run_with_mock_transport(**kwargs):
        kwargs["transport"] = transport
        kwargs["account"] = _FAKE_ACCOUNT
        kwargs["stream_stats_out"] = stats_out
        return await orig_run(**kwargs)

    monkeypatch.setattr(
        "backend.workspace.forge.llm_bridge.subscription.run_structured_response",
        _run_with_mock_transport,
    )

    stage_events: list[tuple[str, str, int, str]] = []

    def _on_stage(stage: str, label: str, pct: int, model_label: str) -> None:
        stage_events.append((stage, label, pct, model_label))

    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc",
        model_id="gpt-6.3-astra",
        reasoning_effort="medium",
        display_label="Codex · gpt-6.3-astra",
    )
    with llm_bridge.bind_forge_stream_progress(_on_stage):
        res = asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions="直接输出完整 HTML5 文档。",
                user_prompt="制作排序可视化",
                json_schema=None,
                timeout_seconds=900.0,
            )
        )

    assert res.text == final_html
    # P1-1: No Markdown wrapper schema or conflicting instruction when json_schema is None
    assert "text" not in captured_payload
    assert captured_payload["instructions"] == "直接输出完整 HTML5 文档。"
    assert "markdown" not in captured_payload["instructions"].lower()
    # P0-2: Real-time progress callbacks fired for activity, reasoning, and text phases
    labels = [label for _, label, _, _ in stage_events]
    assert any("深度思考中（已耗时" in lbl for lbl in labels), labels
    assert any("深度思考中（已思考" in lbl and "已耗时" in lbl for lbl in labels), labels
    assert any("正在生成（已输出" in lbl for lbl in labels), labels
    assert all(model_label == "Codex · gpt-6.3-astra" for _, _, _, model_label in stage_events)
    # Observable telemetry populated cleanly
    assert stats_out["sse_events"] >= 7
    assert stats_out["sse_bytes"] > 0
    assert stats_out["thinking_chars"] == len("先分析时间复杂度与主定理边界条件，再设计交互动画步骤。")
    assert stats_out["text_chars"] == len(final_html)
    assert stats_out["last_event_type"] == "response.completed"
    assert stats_out["elapsed_s"] >= 0.0


def test_codex_siwc_preserves_strict_json_schema_when_provided(monkeypatch):
    """Callers passing json_schema still send strict JSON schema to /v1/responses."""
    captured_payload: dict[str, Any] = {}
    body_json = json.dumps({"blocks": []}, ensure_ascii=False)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_FAKE_CATALOG)
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_completed_event("gpt-6.3-astra", body_json),
        )

    transport = httpx.MockTransport(handler)
    orig_run = subscription.run_structured_response

    async def _run_with_mock(**kwargs):
        kwargs["transport"] = transport
        kwargs["account"] = _FAKE_ACCOUNT
        return await orig_run(**kwargs)

    monkeypatch.setattr(
        "backend.workspace.forge.llm_bridge.subscription.run_structured_response",
        _run_with_mock,
    )
    schema = {"type": "object", "properties": {"blocks": {"type": "array", "items": {"type": "string"}}}}
    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc",
        model_id="gpt-6.3-astra",
        reasoning_effort="medium",
        display_label="Codex · gpt-6.3-astra",
    )
    res = asyncio.run(
        llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions="输出严格 JSON",
            user_prompt="测试",
            json_schema=schema,
            schema_name="forge_strict_test",
            timeout_seconds=900.0,
        )
    )
    assert json.loads(res.text) == {"blocks": []}
    fmt = captured_payload["text"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["name"] == "forge_strict_test"
    assert fmt["strict"] is True
    assert fmt["schema"]["additionalProperties"] is False


def test_subscription_timeout_distinguishes_read_timeout_and_overall_timeout():
    """ReadTimeout and overall_timeout produce distinct, human-readable, redacted 504 errors."""
    secret_body = "TOP_SECRET_CHAPTER_TEXT_DO_NOT_LEAK"

    # Case 1: httpx.ReadTimeout (upstream silent)
    async def read_timeout_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_FAKE_CATALOG)
        raise httpx.ReadTimeout("upstream silent")

    with pytest.raises(subscription.Unavailable) as read_exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": [{"type": "input_text", "text": secret_body}]}],
                instructions="sys",
                account=_FAKE_ACCOUNT,
                transport=httpx.MockTransport(read_timeout_handler),
                overall_timeout=10.0,
                request_timeout=2.0,
            )
        )
    assert read_exc.value.status == 504
    read_msg = str(read_exc.value)
    assert "无新响应" in read_msg
    assert "总时长上限" not in read_msg
    assert _FAKE_ACCOUNT["access_token"] not in read_msg
    assert secret_body not in read_msg

    # Case 2: overall_timeout during active reasoning stream
    class _SlowReasoningStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _sse_event({"type": "response.created"})
            yield _sse_event(
                {"type": "response.reasoning_summary_text.delta", "delta": "正在推导核心定理" + secret_body}
            )
            await asyncio.sleep(2.0)

    async def slow_reasoning_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_FAKE_CATALOG)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SlowReasoningStream(),
        )

    stats_thinking: dict[str, Any] = {}
    with pytest.raises(subscription.Unavailable) as think_exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": [{"type": "input_text", "text": secret_body}]}],
                instructions="sys",
                account=_FAKE_ACCOUNT,
                transport=httpx.MockTransport(slow_reasoning_handler),
                overall_timeout=0.25,
                request_timeout=5.0,
                stream_stats_out=stats_thinking,
            )
        )
    assert think_exc.value.status == 504
    think_msg = str(think_exc.value)
    assert "总时长上限" in think_msg
    assert "深度思考阶段" in think_msg
    assert "已思考" in think_msg
    assert "调低思考档位" in think_msg
    assert _FAKE_ACCOUNT["access_token"] not in think_msg
    assert secret_body not in think_msg
    assert stats_thinking["thinking_chars"] > 0

    # Case 3: overall_timeout during active output text stream
    class _SlowOutputStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _sse_event({"type": "response.created"})
            yield _sse_event({"type": "response.output_text.delta", "delta": "第一章正文" + secret_body})
            await asyncio.sleep(2.0)

    async def slow_output_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_FAKE_CATALOG)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_SlowOutputStream(),
        )

    stats_output: dict[str, Any] = {}
    with pytest.raises(subscription.Unavailable) as out_exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": [{"type": "input_text", "text": secret_body}]}],
                instructions="sys",
                account=_FAKE_ACCOUNT,
                transport=httpx.MockTransport(slow_output_handler),
                overall_timeout=0.25,
                request_timeout=5.0,
                stream_stats_out=stats_output,
            )
        )
    assert out_exc.value.status == 504
    out_msg = str(out_exc.value)
    assert "总时长上限" in out_msg
    assert "正在输出正文" in out_msg
    assert "已接收" in out_msg
    assert _FAKE_ACCOUNT["access_token"] not in out_msg
    assert secret_body not in out_msg
    assert stats_output["text_chars"] > 0


def test_forge_services_apply_updated_timeout_budgets(tmp_path, monkeypatch):
    """All updated Forge services pass the new v1.0.1 timeout budgets (including high-effort 1200s)."""
    manager = WorkspaceManager(tmp_path / "data")
    nb_id = "nb-timeout-check"
    now = utc_now()
    book_id = "book-1"
    chap_id = "chap-1"
    block_id = "blk-1"
    html_id = "html-1"

    with manager.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO notebooks (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (nb_id, "算法分析", now, now),
        )
        conn.execute(
            """INSERT INTO forge_books
               (id, notebook_id, title, depth_preset, status, config_json, meta_json, created_at, updated_at)
               VALUES (?, ?, ?, 'standard', 'active', '{"writing_style":"beginner_vivid"}', '{}', ?, ?)""",
            (book_id, nb_id, "算法精讲教材", now, now),
        )
        conn.execute(
            """INSERT INTO forge_book_chapters
               (id, book_id, notebook_id, chapter_index, title, goal, key_concepts_json, status, created_at, updated_at)
               VALUES (?, ?, ?, 1, '绪论', '理解渐近分析', '["大O"]', 'pending', ?, ?)""",
            (chap_id, book_id, nb_id, now, now),
        )
        conn.execute(
            """INSERT INTO forge_book_blocks
               (id, chapter_id, book_id, notebook_id, block_index, block_type, title, content_json, source_refs_json, revision, created_at, updated_at)
               VALUES (?, ?, ?, ?, 0, 'concept', '复杂度', '{"markdown":"原正文"}', '[]', 1, ?, ?)""",
            (block_id, chap_id, book_id, nb_id, now, now),
        )
        conn.execute(
            """INSERT INTO forge_html_artifacts
               (id, notebook_id, title, page_type, depth, prompt, source_ids_json, conversation_ids_json,
                config_json, current_revision, current_html, meta_json, verification_json, created_at, updated_at)
               VALUES (?, ?, '排序演示', 'auto', 'detailed', '排序', '[]', '[]', '{}', 1, ?, '{}', '{}', ?, ?)""",
            (
                html_id,
                nb_id,
                "<!DOCTYPE html><html><head><title>排序演示</title></head><body><main><h1>排序演示</h1><p>" + "x" * 150 + "</p></main></body></html>",
                now,
                now,
            ),
        )

    recorded: list[tuple[str, float]] = []

    def _make_target(effort: str | None) -> llm_bridge.ForgeRuntimeTarget:
        return llm_bridge.ForgeRuntimeTarget(
            kind="codex_siwc",
            model_id="gpt-6.3-astra",
            reasoning_effort=effort,
            display_label="Codex · gpt-6.3-astra",
        )

    async def _fake_call(target, *, system_instructions, user_prompt, json_schema=None, schema_name="forge_output", timeout_seconds=900.0, generation_params=None):
        recorded.append((schema_name, float(timeout_seconds)))
        if schema_name == "forge_book_chapter_compile":
            text = json.dumps(
                {
                    "blocks": [
                        {
                            "block_type": "intro",
                            "title": "本章导学",
                            "summary_markdown": "理解渐近复杂度分析的核心方法。",
                            "learning_goals": ["大O记号定义", "时间复杂度分析", "空间复杂度权衡"],
                            "prerequisite_hint": "",
                            "source_refs": [],
                        },
                        {
                            "block_type": "concept",
                            "title": "时间复杂度",
                            "markdown": "渐近上界定义与增长率比较。",
                            "key_takeaway": "",
                            "source_refs": [],
                            "widget_placeholders": [],
                        },
                    ]
                },
                ensure_ascii=False,
            )
        elif schema_name == "forge_book_block_rewrite":
            text = json.dumps(
                {
                    "block_type": "concept",
                    "title": "时间复杂度重写",
                    "markdown": "重写后的正文。",
                    "summary": "",
                    "key_points": [],
                    "estimated_minutes": 5,
                    "source_refs": [],
                    "questions": [],
                    "cards": [],
                },
                ensure_ascii=False,
            )
        elif schema_name == "forge_interactive_quiz":
            text = json.dumps(
                {
                    "title": "随堂测验",
                    "questions": [
                        {
                            "type": "true_false",
                            "stem": "归并排序时间复杂度为 O(n log n)。",
                            "options": [],
                            "answer": True,
                            "explanation": "分治递归树共 log n 层。",
                            "knowledge_point": "归并排序",
                            "source_citation": "",
                            "hint": "",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        elif schema_name == "forge_audio_script":
            text = json.dumps(
                {
                    "title": "算法播客",
                    "hooks": ["复杂度误区"],
                    "turns": [{"speaker": "host", "speaker_name": "晓晓", "text": "大家好，今天聊算法复杂度。"}],
                },
                ensure_ascii=False,
            )
        elif schema_name in ("forge_exam_blueprint", "forge_quiz_blueprint"):
            text = json.dumps(
                {
                    "title": "蓝图",
                    "total_score": 100,
                    "discipline_hint": "CS",
                    "notes": "ok",
                    "sections": [{"label": "单选", "question_type": "single_choice", "count": 1, "points_each": 10}],
                    "items": [],
                },
                ensure_ascii=False,
            )
        elif schema_name == "forge_l2_sandbox_scripts":
            text = json.dumps({"checks": []})
        elif schema_name == "forge_l3_blind_solve":
            text = json.dumps({"solved": [{"question_number": 1, "blind_answer": "A", "stem_flaw": ""}]})
        elif schema_name == "forge_l3_reconcile":
            text = json.dumps({"reviews": [{"question_number": 1, "verdict": "ok", "reason": ""}]})
        elif schema_name == "forge_l3_quiz_blind_solve":
            text = json.dumps({"solved": [{"question_number": 1, "blind_answer": True, "has_stem_flaw": False, "stem_flaw": ""}]})
        elif schema_name == "forge_exam_local_repair":
            text = ""
        elif schema_name == "forge_quiz_local_repair":
            text = json.dumps({"repaired": []})
        else:
            text = "<!DOCTYPE html><html><head><title>New</title></head><body><main><h1>OK</h1><p>" + "y" * 160 + "</p></main></body></html>"
        return llm_bridge.ForgeLLMResult(
            text=text,
            generation_mode="llm",
            provider_name="Codex 官方订阅",
            model="gpt-6.3-astra",
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", _fake_call)
    monkeypatch.setattr(html_service, "call_forge_llm_with_runtime", _fake_call)
    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", _fake_call)

    current_effort = {"val": "medium"}

    def _fake_resolve(conn, **kwargs):
        return _make_target(kwargs.get("reasoning_effort") or current_effort["val"])

    monkeypatch.setattr(llm_bridge, "resolve_forge_provider_runtime", _fake_resolve)
    monkeypatch.setattr(html_service, "resolve_forge_provider_runtime", _fake_resolve)
    monkeypatch.setattr(quiz_service, "resolve_forge_provider_runtime", _fake_resolve)
    monkeypatch.setattr(audio_service, "resolve_forge_provider_runtime", _fake_resolve)
    monkeypatch.setattr(quiz_service, "resolve_critic_provider_runtime", lambda *a, **k: _make_target("medium"))

    async def _fake_verify_html_pass(bundled_html: str):
        return html_service.HtmlVerificationReport(passed=True, issues=[], console_errors=[], blank_screen=False)

    monkeypatch.setattr(html_service, "verify_bundled_html_async", _fake_verify_html_pass)

    with manager.lease() as store:
        # 1. Book chapter compile: medium -> 900s, high -> 1200s
        asyncio.run(book_service.compile_book_chapter(store, nb_id, book_id, chap_id, BookChapterCompileRequest(reasoning_effort="medium", force=True)))
        assert recorded[-1] == ("forge_book_chapter_compile", 900.0)
        asyncio.run(book_service.compile_book_chapter(store, nb_id, book_id, chap_id, BookChapterCompileRequest(reasoning_effort="high", force=True)))
        assert recorded[-1] == ("forge_book_chapter_compile", 1200.0)

        # 2. Book block rewrite -> 420s
        with store.transaction(write=False) as conn:
            latest_blk = conn.execute("SELECT id FROM forge_book_blocks WHERE chapter_id = ? LIMIT 1", (chap_id,)).fetchone()["id"]
        asyncio.run(book_service.rewrite_book_block(store, nb_id, book_id, chap_id, latest_blk, BookBlockRewriteRequest(preset="simplify")))
        assert recorded[-1] == ("forge_book_block_rewrite", 420.0)

        # 3. HTML create & refine: medium -> 900s, xhigh -> 1200s
        asyncio.run(
            html_service.create_interactive_html_artifact(
                store, nb_id, InteractiveHtmlCreateRequest(prompt="演示", allow_free_generation=True, auto_verify=False, reasoning_effort="medium")
            )
        )
        assert recorded[-1] == ("forge_output", 900.0)
        asyncio.run(
            html_service.create_interactive_html_artifact(
                store, nb_id, InteractiveHtmlCreateRequest(prompt="演示", allow_free_generation=True, auto_verify=False, reasoning_effort="xhigh")
            )
        )
        assert recorded[-1] == ("forge_output", 1200.0)
        asyncio.run(
            html_service.refine_interactive_html_artifact(
                store, nb_id, html_id, InteractiveHtmlRefineRequest(instruction="加按钮", auto_verify=False, reasoning_effort="medium")
            )
        )
        assert recorded[-1] == ("forge_output", 900.0)
        asyncio.run(
            html_service.refine_interactive_html_artifact(
                store, nb_id, html_id, InteractiveHtmlRefineRequest(instruction="加动画", auto_verify=False, reasoning_effort="max")
            )
        )
        assert recorded[-1] == ("forge_output", 1200.0)

        # 4. HTML auto-repair -> 300s
        fail_then_pass = iter([
            html_service.HtmlVerificationReport(status="failed", passed=False, issues=["ReferenceError"], console_errors=["ReferenceError"], blank_screen=False),
            html_service.HtmlVerificationReport(status="passed", passed=True, issues=[], console_errors=[], blank_screen=False),
        ])
        monkeypatch.setattr(html_service, "verify_bundled_html_async", lambda _: asyncio.sleep(0, result=next(fail_then_pass)))
        asyncio.run(
            html_service._verify_and_auto_repair_html(
                source_html="<!DOCTYPE html><html><head><title>T</title></head><body><h1>" + "a" * 150 + "</h1></body></html>",
                target=_make_target("medium"),
                system_instructions="sys",
                context_hint="demo",
                auto_verify=True,
                visual_style="lab",
            )
        )
        assert recorded[-1] == ("forge_output", 300.0)

        # 5. Instant quiz batch -> 480s
        asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(
                    counts={"true_false": 1},
                    mode="instant",
                    quality_mode="fast",
                    allow_free_generation=True,
                ),
            )
        )
        assert recorded[-1] == ("forge_interactive_quiz", 480.0)

        # 6. Audio script -> 360s
        asyncio.run(
            audio_service._generate_podcast_script(
                store,
                nb_id,
                audio_service.AudioOverviewCreateRequest(allow_free_generation=True),
            )
        )
        assert recorded[-1] == ("forge_audio_script", 360.0)

    # 7. Blueprint exam & quiz -> 240s each
    bundle = SimpleNamespace(
        notebook_title="算法分析",
        effective_difficulty="medium",
        has_past_exam_hint=False,
        source_ids=[],
        conversation_ids=[],
        render_prompt_context=lambda max_chars=6500: "课程摘要",
    )
    exam_req = ExamPaperCreateRequest(allow_free_generation=True)
    asyncio.run(
        blueprint_service.generate_exam_blueprint(
            bundle,
            exam_req,
            list(exam_req.sections),
            "期末模拟卷",
            _make_target("medium"),
        )
    )
    assert recorded[-1] == ("forge_exam_blueprint", 240.0)
    asyncio.run(
        blueprint_service.generate_quiz_blueprint(
            bundle,
            QuizCreateRequest(counts={"single_choice": 1}, allow_free_generation=True),
            "随堂测验",
            _make_target("medium"),
        )
    )
    assert recorded[-1] == ("forge_quiz_blueprint", 240.0)

    # 8. Verifier L2 (240s), L3 exam blind solve (300s), L3 exam reconcile (240s),
    #    L3 quiz blind solve (300s), exam repair (300s), quiz repair (300s)
    outcome = verifier_service.VerificationOutcome(quality_mode="deep")
    asyncio.run(
        verifier_service._run_l2_sandbox_verification(
            "1. 计算 2+2。\n参考答案：4",
            {"math"},
            _make_target("medium"),
            outcome,
        )
    )
    assert recorded[-1] == ("forge_l2_sandbox_scripts", 240.0)

    exam_md = "# 模拟试卷\n\n## 一、选择题\n\n1. 1+1=？\nA. 2\nB. 3\n\n## 参考答案与解析\n\n1. 答案：A\n解析：基础加法。"
    asyncio.run(verifier_service._run_l3_blind_critic_exam(exam_md, _make_target("medium"), outcome))
    assert ("forge_l3_blind_solve", 300.0) in recorded
    assert ("forge_l3_reconcile", 240.0) in recorded

    q = QuizQuestion(index=0, type="true_false", stem="1+1=2", options=[], answer=True, explanation="ok")
    asyncio.run(verifier_service._run_l3_blind_critic_quiz([q], _make_target("medium"), outcome))
    assert recorded[-1] == ("forge_l3_quiz_blind_solve", 300.0)

    issue = verifier_service.VerificationIssue(1, "L3_blind_critic", "错", "ev", "answer")
    asyncio.run(verifier_service._repair_exam_markdown(exam_md, [issue], _make_target("medium")))
    assert recorded[-1] == ("forge_exam_local_repair", 300.0)

    asyncio.run(verifier_service._repair_quiz_questions([q], [issue], _make_target("medium")))
    assert recorded[-1] == ("forge_quiz_local_repair", 300.0)


def test_main_chat_codex_timeouts_scale_with_reasoning_effort(monkeypatch):
    """Main chat Codex provider and TurnCoordinator protect high/xhigh reasoning turns."""
    assert knowledge_provider.resolve_codex_chat_timeouts(None) == (60.0, 90.0)
    assert knowledge_provider.resolve_codex_chat_timeouts("low") == (60.0, 90.0)
    assert knowledge_provider.resolve_codex_chat_timeouts("medium") == (90.0, 180.0)
    assert knowledge_provider.resolve_codex_chat_timeouts("high") == (180.0, 360.0)
    assert knowledge_provider.resolve_codex_chat_timeouts("xhigh") == (300.0, 600.0)
    assert knowledge_provider.resolve_codex_chat_timeouts("max") == (300.0, 600.0)

    # TurnCoordinator helper protects deep reasoning without breaking tiny test timeouts or offline
    assert knowledge_turns.resolve_turn_timeout_seconds(0.15, reasoning_effort="xhigh", provider="responses") == 0.15
    assert knowledge_turns.resolve_turn_timeout_seconds(90.0, reasoning_effort="xhigh", provider="offline") == 90.0
    assert knowledge_turns.resolve_turn_timeout_seconds(90.0, reasoning_effort="low", provider="responses") == 90.0
    assert knowledge_turns.resolve_turn_timeout_seconds(90.0, reasoning_effort="high", provider="responses") == 360.0
    assert knowledge_turns.resolve_turn_timeout_seconds(90.0, reasoning_effort="xhigh", provider="responses") == 600.0

    # Verify _generate_responses_answer explicitly passes request_timeout & overall_timeout
    calls: list[dict[str, Any]] = []

    async def _fake_run(**kwargs):
        calls.append(dict(kwargs))
        return subscription.ResponsesResult(
            model="gpt-6.3-astra",
            output_text="结论明确。",
            elapsed_ms=120,
            input_tokens=10,
            output_tokens=5,
            reasoning_effort=kwargs.get("reasoning_effort"),
        )

    monkeypatch.setattr(knowledge_provider, "is_workspace_responses_enabled", lambda: True)
    monkeypatch.setattr(knowledge_provider.subscription, "has_valid_grant", lambda acc: True)
    monkeypatch.setattr(knowledge_provider.subscription, "run_structured_response", _fake_run)

    ev = ProviderEvidence(citation_id="c1", text="示例内容")
    for effort, expected_req, expected_overall in [
        ("low", 60.0, 90.0),
        ("high", 180.0, 360.0),
        ("xhigh", 300.0, 600.0),
    ]:
        asyncio.run(
            knowledge_provider._generate_responses_answer(
                "解释主定理",
                "sources_only",
                [ev],
                recent_context=[],
                learning_aids=None,
                visual_attachments=[],
                selected_model="gpt-6.3-astra",
                reasoning_effort=effort,
                response_format="v4",
                image_citation_ids=[],
                metadata_out={},
                grant_loader=lambda: _FAKE_ACCOUNT,
                transport=None,
                timeout_seconds=None,
            )
        )
        assert calls[-1]["request_timeout"] == expected_req
        assert calls[-1]["overall_timeout"] == expected_overall


def test_sse_and_stage_callbacks_isolate_ui_errors_without_breaking_stream(monkeypatch):
    """Ordinary exceptions from SSE/stage progress callbacks never abort a healthy stream."""
    final_text = "最终完整输出正文"
    seen_callbacks: list[str] = []

    class _HealthyStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _sse_event({"type": "response.created"})
            yield _sse_event({"type": "response.reasoning_summary_text.delta", "delta": "思考片段"})
            yield _sse_event({"type": "response.output_text.delta", "delta": final_text})
            yield _completed_event("gpt-6.3-astra", final_text)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_FAKE_CATALOG)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_HealthyStream(),
        )

    def _boom_activity(event_type: str) -> None:
        seen_callbacks.append(f"activity:{event_type}")
        raise ValueError("ui progress hiccup")

    def _boom_reasoning(delta: str) -> None:
        seen_callbacks.append(f"reasoning:{delta}")
        raise RuntimeError("ui progress hiccup")

    def _boom_text(delta: str) -> None:
        seen_callbacks.append(f"text:{delta}")
        raise KeyError("ui progress hiccup")

    # 1. Direct subscription.run_structured_response isolates ValueError / RuntimeError / KeyError
    res = asyncio.run(
        subscription.run_structured_response(
            input_items=[{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
            instructions="sys",
            account=_FAKE_ACCOUNT,
            transport=httpx.MockTransport(handler),
            on_activity=_boom_activity,
            on_reasoning_delta=_boom_reasoning,
            on_text_delta=_boom_text,
        )
    )
    assert res.output_text == final_text
    assert any(item.startswith("activity:") for item in seen_callbacks)
    assert any(item.startswith("reasoning:") for item in seen_callbacks)
    assert any(item.startswith("text:") for item in seen_callbacks)

    # 2. Forge stage_cb raising RuntimeError never aborts call_forge_llm_with_runtime
    orig_run = subscription.run_structured_response
    stage_hits = {"n": 0}

    async def _run_with_mock(**kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        kwargs["account"] = _FAKE_ACCOUNT
        return await orig_run(**kwargs)

    monkeypatch.setattr(
        "backend.workspace.forge.llm_bridge.subscription.run_structured_response",
        _run_with_mock,
    )

    def _boom_stage(*_args):
        stage_hits["n"] += 1
        raise RuntimeError("ui progress hiccup")

    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc",
        model_id="gpt-6.3-astra",
        reasoning_effort="medium",
        display_label="Codex · gpt-6.3-astra",
    )
    with llm_bridge.bind_forge_stream_progress(_boom_stage):
        forge_res = asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions="sys",
                user_prompt="hi",
                json_schema=None,
                timeout_seconds=900.0,
            )
        )
    assert forge_res.text == final_text
    assert stage_hits["n"] >= 2


def test_sse_and_stage_callbacks_never_swallow_auth_or_cancellation(monkeypatch):
    """Security (AuthorizationRequired/account switch) and CancelledError propagate immediately."""
    final_text = "不应到达这里"

    class _HealthyStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _sse_event({"type": "response.created"})
            yield _sse_event({"type": "response.reasoning_summary_text.delta", "delta": "思考中"})
            yield _sse_event({"type": "response.output_text.delta", "delta": final_text})
            yield _completed_event("gpt-6.3-astra", final_text)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_FAKE_CATALOG)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_HealthyStream(),
        )

    # 1. AuthorizationRequired from mid-stream account switch (_check_current) propagates immediately
    async def _fake_resolve(_account):
        return dict(_FAKE_ACCOUNT)

    checks = {"n": 0}

    def _stale_on_delta(_acc):
        checks["n"] += 1
        # Allow /models and stream open, then revoke account on the very first SSE callback
        if checks["n"] >= 5:
            raise subscription.AuthorizationRequired(subscription.STALE_MESSAGE)

    monkeypatch.setattr(subscription, "_resolve_grant", _fake_resolve)
    monkeypatch.setattr(subscription, "_check_current", _stale_on_delta)

    with pytest.raises(subscription.AuthorizationRequired, match="订阅登录已更改"):
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
                instructions="sys",
                account=None,
                transport=httpx.MockTransport(handler),
                on_activity=lambda _evt: None,
                on_reasoning_delta=lambda _d: None,
                on_text_delta=lambda _d: None,
            )
        )

    # 2. Direct AuthorizationRequired and CancelledError inside SSE callbacks are never swallowed
    def _raise_auth(_val: str) -> None:
        raise subscription.AuthorizationRequired("revoked")

    def _raise_cancel(_val: str) -> None:
        raise asyncio.CancelledError()

    with pytest.raises(subscription.AuthorizationRequired):
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
                instructions="sys",
                account=_FAKE_ACCOUNT,
                transport=httpx.MockTransport(handler),
                on_reasoning_delta=_raise_auth,
            )
        )

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
                instructions="sys",
                account=_FAKE_ACCOUNT,
                transport=httpx.MockTransport(handler),
                on_text_delta=_raise_cancel,
            )
        )

    # 3. CancelledError & AuthorizationRequired inside Forge stage_cb are never swallowed
    with llm_bridge.bind_forge_stream_progress(lambda *_a: (_ for _ in ()).throw(asyncio.CancelledError())):
        on_text, on_think, on_act = llm_bridge._build_stage_stream_callbacks("Codex")
        assert on_act is not None and on_think is not None and on_text is not None
        with pytest.raises(asyncio.CancelledError):
            on_act("response.created")

    with llm_bridge.bind_forge_stream_progress(
        lambda *_a: (_ for _ in ()).throw(subscription.AuthorizationRequired("revoked"))
    ):
        on_text, on_think, on_act = llm_bridge._build_stage_stream_callbacks("Codex")
        assert on_think is not None
        with pytest.raises(subscription.AuthorizationRequired):
            on_think("思考")

