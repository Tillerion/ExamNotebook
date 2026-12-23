"""Offline contract, budget, legacy compatibility & serialization benchmark tests for P1 Unified Forge Architecture.

Zero external network requests: all provider calls use httpx.MockTransport or local monkeypatches.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app import app
from backend.workspace.common import WorkspaceError
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import (
    audio_service,
    book_service,
    content_service,
    exam_service,
    flashcard_service,
    html_service,
    jobs,
    llm_bridge,
    ppt_exporter,
    ppt_service,
    quiz_service,
)
from backend.workspace.forge.execution_plan import (
    ExecutionPlan,
    TaskProfile,
    build_execution_plan,
    resolve_model_capability,
)
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget
from backend.workspace.providers.adapters import run_hub_completion
from backend.workspace.providers.registry import (
    ProviderCreatePayload,
    ProviderModelEntry,
    ProviderRuntimeConfig,
    SlotUpdateItem,
    create_provider,
    save_capability_slots,
)

WRITE_HEADERS = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


def _make_cfg(
    preset_id: str,
    *,
    protocol: str = "openai_compat",
    base_url: str = "https://mock.local/v1",
    model_id: str = "mock-model",
    context_window: int | None = None,
) -> ProviderRuntimeConfig:
    return ProviderRuntimeConfig(
        id=f"p-{preset_id}",
        preset_id=preset_id,
        name=f"Mock-{preset_id}",
        protocol=protocol,  # type: ignore[arg-type]
        base_url=base_url,
        api_key="sk-offline-test",
        enabled=True,
        models=[
            ProviderModelEntry(
                id=model_id,
                display_name=model_id,
                enabled=True,
                supports_reasoning=True,
                context_window=context_window,
            )
        ],
    )


def _setup_mock_hub_workspace(ws: WorkspaceManager) -> None:
    with ws.lease() as store, store.transaction(write=True) as conn:
        prov = create_provider(
            conn,
            ProviderCreatePayload(
                preset_id="deepseek",
                name="Mock DeepSeek",
                protocol="openai_compat",
                base_url="https://api.deepseek.com/v1",
                api_key="sk-offline-only",
                enabled=True,
                models=[
                    ProviderModelEntry(
                        id="deepseek-flash",
                        display_name="DeepSeek Flash",
                        enabled=True,
                        supports_reasoning=True,
                        default_reasoning_effort="on",
                    )
                ],
            ),
        )
        save_capability_slots(
            conn,
            [
                SlotUpdateItem(slot="chat", provider_id=prov.id, model_id="deepseek-flash"),
                SlotUpdateItem(slot="reasoning", provider_id=prov.id, model_id="deepseek-flash"),
            ],
        )


def _seed_course_source(ws: WorkspaceManager, nb_id: str, title: str, text: str) -> str:
    now = utc_now()
    sid = f"src-{title.replace('.', '-')}"
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO sources (
                id, notebook_id, filename, storage_key, mime, size, sha256,
                created_at, version, index_status, kind
            ) VALUES (?, ?, ?, ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
            """,
            (sid, nb_id, title, f"inline/{sid}/{title}", len(text.encode("utf-8")), "deadbeef", now),
        )
        conn.execute(
            """
            INSERT INTO source_chunks (
                id, notebook_id, source_id, source_version, index_version, ordinal,
                locator_json, text
            ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":12}', ?)
            """,
            (f"chk-{sid}", nb_id, sid, text),
        )
    return sid


# ===========================================================================
# 1. ExecutionPlan × 5 TaskProfiles × All Providers + Adapter Translation + Retry
# ===========================================================================


def test_p1_execution_plan_matrix_across_profiles_and_all_providers() -> None:
    """Verify single-source ExecutionPlan across 5 TaskProfiles and every provider/channel family."""
    # DeepSeek thinking ON: short/batched tasks must NOT be blindly bumped to 65536;
    # code_artifact (HTML) STILL gets full 64K headroom!
    ds_cfg = _make_cfg("deepseek", model_id="deepseek-flash")
    plan_short = build_execution_plan(
        task_profile="short_structured",
        cfg=ds_cfg,
        model_id="deepseek-flash",
        reasoning_effort="on",
        system_instructions="规划大纲",
        user_prompt="课程资料摘要",
    )
    plan_batch = build_execution_plan(
        task_profile="batched_list",
        cfg=ds_cfg,
        model_id="deepseek-flash",
        reasoning_effort="on",
        estimated_content_tokens=3200,
        step_max_tokens=12288,
    )
    plan_medium = build_execution_plan(
        task_profile="medium_content",
        cfg=ds_cfg,
        model_id="deepseek-flash",
        reasoning_effort="on",
    )
    plan_long = build_execution_plan(
        task_profile="long_document",
        cfg=ds_cfg,
        model_id="deepseek-flash",
        reasoning_effort="on",
        estimated_content_tokens=9000,
    )
    plan_code = build_execution_plan(
        task_profile="code_artifact",
        cfg=ds_cfg,
        model_id="deepseek-flash",
        reasoning_effort="on",
    )
    assert plan_short.max_output_tokens is not None and plan_short.max_output_tokens <= 12288
    assert plan_batch.max_output_tokens is not None and plan_batch.max_output_tokens <= 12288
    assert plan_medium.max_output_tokens is not None and plan_medium.max_output_tokens < 32768
    assert plan_long.max_output_tokens is not None and 16000 <= plan_long.max_output_tokens <= 40960
    assert plan_code.max_output_tokens == 65536
    assert plan_short.capability.supports_strict_json_schema is False
    assert plan_short.capability.thinking_shares_output_budget is True

    # Codex SIWC & Local CLI: cannot enforce max_output_tokens -> explicitly marked chunk_prompt_timeout
    plan_codex = build_execution_plan(
        task_profile="long_document",
        provider_kind="codex_siwc",
        model_id="gpt-6.3-astra",
        reasoning_effort="medium",
    )
    assert plan_codex.can_enforce_max_output_tokens is False
    assert plan_codex.max_output_tokens is None
    assert plan_codex.volume_control_mode == "chunk_prompt_timeout"
    assert plan_codex.supports_strict_json_schema is True
    assert plan_codex.to_generation_params() == {}

    cli_cfg = _make_cfg("claude_cli", protocol="local_cli", model_id="claude-sonnet")
    plan_cli = build_execution_plan(
        task_profile="medium_content",
        cfg=cli_cfg,
        model_id="claude-sonnet",
    )
    assert plan_cli.can_enforce_max_output_tokens is False
    assert plan_cli.max_output_tokens is None
    assert plan_cli.volume_control_mode == "chunk_prompt_timeout"

    # OpenAI GPT-5/o3 uses max_completion_tokens + strict schema; GPT-4o uses max_tokens
    oai_cfg = _make_cfg("openai", model_id="gpt-5.2")
    plan_oai = build_execution_plan(
        task_profile="long_document",
        cfg=oai_cfg,
        model_id="gpt-5.2",
        reasoning_effort="medium",
    )
    assert plan_oai.output_limit_field == "max_completion_tokens"
    assert plan_oai.supports_strict_json_schema is True

    # Anthropic, Gemini, Qwen, GLM, OpenRouter, Ollama, Unknown route
    anth_cfg = _make_cfg("anthropic", protocol="anthropic", model_id="claude-sonnet-4-5")
    plan_anth = build_execution_plan(
        task_profile="medium_content",
        cfg=anth_cfg,
        model_id="claude-sonnet-4-5",
        reasoning_effort="high",
    )
    assert plan_anth.output_limit_field == "max_tokens"
    assert plan_anth.thinking_budget_tokens is not None
    assert plan_anth.max_output_tokens is not None
    assert plan_anth.thinking_budget_tokens < plan_anth.max_output_tokens

    gem_cfg = _make_cfg("gemini", protocol="gemini", model_id="gemini-2.5-flash")
    plan_gem = build_execution_plan(
        task_profile="batched_list",
        cfg=gem_cfg,
        model_id="gemini-2.5-flash",
        reasoning_effort="medium",
    )
    assert plan_gem.output_limit_field == "maxOutputTokens"
    assert plan_gem.max_output_tokens is not None and plan_gem.max_output_tokens <= 20480

    qwen_cfg = _make_cfg("qwen", model_id="qwen3-max")
    plan_qwen = build_execution_plan(
        task_profile="short_structured",
        cfg=qwen_cfg,
        model_id="qwen3-max",
        reasoning_effort="medium",
    )
    assert plan_qwen.thinking_budget_tokens is not None
    assert plan_qwen.max_output_tokens is not None and plan_qwen.max_output_tokens <= 12288

    glm_cfg = _make_cfg("zhipu", model_id="glm-4.6")
    plan_glm = build_execution_plan(
        task_profile="short_structured",
        cfg=glm_cfg,
        model_id="glm-4.6",
        reasoning_effort="on",
    )
    assert plan_glm.max_output_tokens is not None and plan_glm.max_output_tokens <= 12288

    or_cfg = _make_cfg("openrouter", model_id="openai/gpt-5-mini")
    plan_or = build_execution_plan(
        task_profile="long_document",
        cfg=or_cfg,
        model_id="openai/gpt-5-mini",
        reasoning_effort="medium",
    )
    assert plan_or.output_limit_field == "max_completion_tokens"
    assert plan_or.supports_strict_json_schema is True

    ollama_cfg = _make_cfg("ollama", model_id="qwen2.5:14b")
    plan_ollama = build_execution_plan(
        task_profile="batched_list",
        cfg=ollama_cfg,
        model_id="qwen2.5:14b",
    )
    assert plan_ollama.recommended_batch_scale < 1.0
    assert plan_ollama.max_output_tokens is not None and plan_ollama.max_output_tokens <= 8192

    unknown_cfg = _make_cfg("custom_my_proxy", model_id="mystery-model-x")
    plan_unknown = build_execution_plan(
        task_profile="batched_list",
        cfg=unknown_cfg,
        model_id="mystery-model-x",
    )
    assert plan_unknown.capability.is_unknown_route is True
    assert plan_unknown.capability.thinking_shares_output_budget is True
    assert plan_unknown.recommended_batch_scale == 0.6


def test_p1_execution_plan_forbids_silent_truncation_and_preserves_hard_limit_on_retry() -> None:
    """Overflowing context or undersized user cap raises explicit 422; 400 retry never drops hard cap."""
    ds_cfg = _make_cfg("deepseek", model_id="deepseek-flash", context_window=8192)
    # 1. Context window nearly consumed -> explicit 422 error instead of silently cutting content/thinking
    with pytest.raises(WorkspaceError) as exc_ctx:
        build_execution_plan(
            task_profile="long_document",
            cfg=ds_cfg,
            model_id="deepseek-flash",
            reasoning_effort="on",
            estimated_input_tokens=7200,
        )
    assert exc_ctx.value.status == 422
    assert exc_ctx.value.code == "forge_context_budget_exceeded"

    # 2. User hard cap smaller than minimal single unit + thinking floor -> explicit 422 error
    with pytest.raises(WorkspaceError) as exc_cap:
        build_execution_plan(
            task_profile="long_document",
            cfg=_make_cfg("deepseek", model_id="deepseek-flash"),
            model_id="deepseek-flash",
            reasoning_effort="on",
            user_max_tokens=1024,
        )
    assert exc_cap.value.status == 422
    assert exc_cap.value.code == "forge_context_budget_exceeded"

    # 3. Adapter translates ExecutionPlan cleanly (NO blanket 65536 bump!) AND keeps hard limit across 400 retry,
    #    AND skips dumping giant 3.4KB schema when compact_schema_contract=True!
    ds_full = _make_cfg("deepseek", model_id="deepseek-flash")
    plan_audio = build_execution_plan(
        task_profile="batched_list",
        cfg=ds_full,
        model_id="deepseek-flash",
        reasoning_effort="on",
        estimated_content_tokens=3000,
        step_max_tokens=10240,
        compact_schema_contract=True,
    )
    assert plan_audio.max_output_tokens is not None and plan_audio.max_output_tokens < 12000

    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        # First call returns 400 to force sampling/reasoning downgrade retry
        if len(captured) == 1:
            return httpx.Response(400, json={"error": {"message": "unsupported temperature"}})
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    res = asyncio.run(
        run_hub_completion(
            ds_full,
            model="deepseek-flash",
            instructions="你是助手。紧凑契约：只返回 {\"ok\":true}。",
            user_prompt="测试",
            json_schema=book_service._CHAPTER_BLOCKS_JSON_SCHEMA,
            schema_name="forge_book_chapter_compile",
            reasoning_effort="on",
            generation_params={"temperature": 0.7, **plan_audio.to_generation_params()},
            execution_plan=plan_audio,
            transport=httpx.MockTransport(handler),
        )
    )
    assert res.output_text == '{"ok": true}'
    assert len(captured) == 2
    # Attempt 1 & retry attempt 2 BOTH preserve exact planned max_tokens (NEVER bumped to 65536, NEVER dropped!)
    assert captured[0]["max_tokens"] == plan_audio.max_output_tokens
    assert captured[1]["max_tokens"] == plan_audio.max_output_tokens
    assert captured[0]["max_tokens"] < 65536
    # Non-strict route with compact_schema_contract=True uses json_object WITHOUT dumping raw schema wall
    assert captured[0]["response_format"] == {"type": "json_object"}
    sys_msg = captured[0]["messages"][0]["content"]
    assert "widget_placeholders" not in sys_msg
    assert len(sys_msg) < 300


# ===========================================================================
# 2. All 9 Legacy Forge Artifacts DB Compatibility (Zero Schema Migration)
# ===========================================================================


def test_p1_all_9_legacy_forge_artifacts_read_display_and_export_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Insert legacy-format rows for all 9 Forge types (0 migration) and verify read, feed & export."""
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post(
            "/api/v1/notebooks", json={"title": "全9类兼容课", "description": ""}, headers=WRITE_HEADERS
        ).json()["id"]
        ws = WorkspaceManager()
        now = utc_now()

        with ws.lease() as store, store.transaction(write=True) as conn:
            # 1) Legacy Exam Paper
            conn.execute(
                """
                INSERT INTO forge_assets (
                    id, notebook_id, kind, title, difficulty, generation_mode, config_json,
                    content_markdown, meta_json, source_ids_json, conversation_ids_json,
                    revision, created_at, updated_at
                ) VALUES (?, ?, 'exam_paper', '旧版模拟卷', 'default', 'llm', '{}', ?, '{}', '[]', '[]', 1, ?, ?)
                """,
                ("legacy-exam-1", nb_id, "# 旧版模拟卷\n\n## 一、单选题\n\n1. 1+1=？\nA. 1\nB. 2\n\n---\n## 参考答案与评分解析\n1. 答案：B\n解析：基础算术。", now, now),
            )
            # 2) Legacy Curated Report
            conn.execute(
                """
                INSERT INTO forge_assets (
                    id, notebook_id, kind, title, difficulty, generation_mode, config_json,
                    content_markdown, meta_json, source_ids_json, conversation_ids_json,
                    revision, created_at, updated_at
                ) VALUES (?, ?, 'report', '旧版精选报告', 'default', 'llm', '{"preset":"core_keypoints"}', '# 报告\n核心要点总结。', '{}', '[]', '[]', 1, ?, ?)
                """,
                ("legacy-report-1", nb_id, now, now),
            )
            # 3) Legacy MindMap
            conn.execute(
                """
                INSERT INTO forge_assets (
                    id, notebook_id, kind, title, difficulty, generation_mode, config_json,
                    content_markdown, meta_json, source_ids_json, conversation_ids_json,
                    revision, created_at, updated_at
                ) VALUES (?, ?, 'mindmap', '旧版思维导图', 'default', 'llm', '{"layout":"mindMap"}', '# 中心主题\n## 分支一\n### 细节A', '{"node_count":3}', '[]', '[]', 1, ?, ?)
                """,
                ("legacy-mm-1", nb_id, now, now),
            )
            # 4) Legacy Quiz Session
            legacy_qs = [
                {
                    "index": 0,
                    "type": "single_choice",
                    "stem": "事务四大特性简称是？",
                    "options": ["A. ACID", "B. BASE"],
                    "answer": "A",
                    "explanation": "ACID",
                    "knowledge_point": "事务",
                    "source_citation": "",
                    "hint": "",
                }
            ]
            conn.execute(
                """
                INSERT INTO forge_quiz_sessions (
                    id, notebook_id, title, mode, difficulty, generation_mode, config_json,
                    questions_json, answers_json, total_count, correct_count, status,
                    source_ids_json, created_at, updated_at
                ) VALUES (?, ?, '旧版随堂测验', 'instant', 'default', 'llm', '{}', ?, '{}', 1, 0, 'in_progress', '[]', ?, ?)
                """,
                ("legacy-quiz-1", nb_id, json.dumps(legacy_qs, ensure_ascii=False), now, now),
            )
            # 5) Legacy Flashcard
            from backend.workspace.forge.models import FlashcardCreateRequest
            flashcard_service.create_flashcard(
                conn,
                nb_id,
                FlashcardCreateRequest(
                    card_type="qa",
                    front="什么是脏读？",
                    back="读到未提交数据。",
                    tags=["事务"],
                ),
            )
            # 6) Legacy Interactive HTML
            legacy_html = "<!DOCTYPE html><html><head><title>旧网页</title></head><body><h1>旧版交互网页</h1></body></html>"
            conn.execute(
                """
                INSERT INTO forge_html_artifacts (
                    id, notebook_id, title, page_type, depth, prompt, source_ids_json,
                    conversation_ids_json, config_json, current_revision, current_html,
                    meta_json, verification_json, created_at, updated_at
                ) VALUES (?, ?, '旧版交互网页', 'explainer', 'detailed', 'demo', '[]', '[]', '{}', 1, ?, '{}', '{}', ?, ?)
                """,
                ("legacy-html-1", nb_id, legacy_html, now, now),
            )
            conn.execute(
                """
                INSERT INTO forge_html_versions (
                    id, artifact_id, notebook_id, revision, instruction, html_content,
                    provider, model, verification_json, created_at
                ) VALUES (?, 'legacy-html-1', ?, 1, 'init', ?, 'Mock', 'old', '{}', ?)
                """,
                ("legacy-html-v1", nb_id, legacy_html, now),
            )
            # 7) Legacy 26-field PPT with inline SVG (no visual_id / visual_status columns!)
            legacy_slides = [
                {
                    "index": 1,
                    "layout": "cover",
                    "section_tag": "旧版",
                    "title": "旧版 26 字段 PPT",
                    "subtitle": "完全兼容验证",
                    "bullets": [],
                    "cards": [],
                    "steps": [],
                    "metrics": [],
                    "formula_latex": "",
                    "visual_kind": "none",
                    "visual_code": "",
                    "visual_brief": "",
                    "source_refs": [],
                    "takeaway": "",
                    "speaker_notes": "开场白",
                },
                {
                    "index": 2,
                    "layout": "diagram_focus",
                    "section_tag": "图示",
                    "title": "旧版内嵌 SVG 页",
                    "subtitle": "",
                    "bullets": ["要点一"],
                    "cards": [],
                    "steps": [],
                    "metrics": [],
                    "formula_latex": "",
                    "visual_kind": "svg",
                    "visual_code": '<svg viewBox="0 0 200 100"><rect width="200" height="100" fill="#eee"/></svg>',
                    "visual_brief": "示意图",
                    "source_refs": ["讲义.pdf"],
                    "takeaway": "记住要点",
                    "speaker_notes": "讲解图示",
                },
            ]
            conn.execute(
                """
                INSERT INTO forge_presentations (
                    id, notebook_id, title, theme, difficulty, config_json, slides_json,
                    slide_count, meta_json, source_ids_json, conversation_ids_json,
                    revision, created_at, updated_at
                ) VALUES (?, ?, '旧版教学 PPT', 'academic_blue', 'default', '{}', ?, 2, '{}', '[]', '[]', 1, ?, ?)
                """,
                ("legacy-ppt-1", nb_id, json.dumps(legacy_slides, ensure_ascii=False), now, now),
            )
            # 8) Legacy Audio Overview
            conn.execute(
                """
                INSERT INTO forge_audio_overviews (
                    id, notebook_id, title, format_mode, status, script_json,
                    audio_storage_key, audio_mime, duration_seconds, tts_config_json,
                    config_json, meta_json, source_ids_json, conversation_ids_json,
                    created_at, updated_at
                ) VALUES (?, ?, '旧版音频概览', 'solo_lecture', 'ready', ?, '', 'audio/mpeg', 45.0, '{}', '{}', '{}', '[]', '[]', ?, ?)
                """,
                ("legacy-audio-1", nb_id, json.dumps([{"index": 0, "speaker": "host", "speaker_name": "晓晓", "text": "欢迎收听。"}], ensure_ascii=False), now, now),
            )
            # 9) Legacy 17-field StudyBook with inline ```widget``` AND legacy worked_example
            conn.execute(
                """
                INSERT INTO forge_books (
                    id, notebook_id, title, subtitle, depth_preset, status, config_json,
                    meta_json, source_ids_json, conversation_ids_json, revision, created_at, updated_at
                ) VALUES (?, ?, '旧版 17 字段精讲教材', '兼容测试', 'standard', 'completed', '{"writing_style":"beginner_vivid"}', '{}', '[]', '[]', 1, ?, ?)
                """,
                ("legacy-book-1", nb_id, now, now),
            )
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status,
                    priority_flag, estimated_minutes, key_concepts_json, error_message,
                    compiled_model, revision, created_at, updated_at
                ) VALUES (?, 'legacy-book-1', ?, 1, '旧版第一章', '理解事务', 'ready', 'normal', 10, '["ACID"]', '', 'LegacyModel', 1, ?, ?)
                """,
                ("legacy-ch-1", nb_id, now, now),
            )
            conn.execute(
                """
                INSERT INTO forge_book_blocks (
                    id, chapter_id, book_id, notebook_id, block_index, block_type, title,
                    content_json, source_refs_json, revision, created_at, updated_at
                ) VALUES (?, 'legacy-ch-1', 'legacy-book-1', ?, 1, 'concept', '旧版内嵌微件节', ?, '["旧讲义.md"]', 1, ?, ?)
                """,
                (
                    "legacy-blk-1",
                    nb_id,
                    json.dumps(
                        {
                            "markdown": "旧版正文 ==高亮==。\n\n```widget\n<div>legacy inline widget</div>\n```",
                            "key_takeaway": "旧提要",
                            "visual_kind": "none",
                            "visual_code": "",
                        },
                        ensure_ascii=False,
                    ),
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO forge_book_blocks (
                    id, chapter_id, book_id, notebook_id, block_index, block_type, title,
                    content_json, source_refs_json, revision, created_at, updated_at
                ) VALUES (?, 'legacy-ch-1', 'legacy-book-1', ?, 2, 'worked_example', '旧版独立例题块', ?, '[]', 1, ?, ?)
                """,
                (
                    "legacy-blk-2",
                    nb_id,
                    json.dumps(
                        {
                            "problem_markdown": "求 $1+1$。",
                            "hint": "加法",
                            "steps": [{"title": "第一步", "body_markdown": "等于 2"}],
                            "final_answer_markdown": "2",
                        },
                        ensure_ascii=False,
                    ),
                    now,
                    now,
                ),
            )

        base = f"/api/v1/notebooks/{nb_id}/forge"
        # Feed lists ALL 9 legacy kinds without error
        feed = client.get(f"{base}/feed")
        assert feed.status_code == 200, feed.text
        feed_kinds = {item["kind"] for item in feed.json()}
        assert feed_kinds == {
            "exam_paper",
            "report",
            "mindmap",
            "quiz",
            "flashcards",
            "interactive_html",
            "presentation",
            "audio_overview",
            "study_book",
        }

        # Verify read + export of Legacy StudyBook (including inline widget sanitization)
        r_book = client.get(f"{base}/books/legacy-book-1")
        assert r_book.status_code == 200
        assert len(r_book.json()["chapters"][0]["blocks"]) == 2
        r_book_md = client.get(f"{base}/books/legacy-book-1/export?format=md")
        assert r_book_md.status_code == 200
        assert "**高亮**" in r_book_md.text
        assert "legacy inline widget" not in r_book_md.text
        assert "交互演示组件" in r_book_md.text

        # Verify read + export of Legacy 26-field PPT (inline SVG preserved & exported to MD)
        r_ppt = client.get(f"{base}/presentations/legacy-ppt-1")
        assert r_ppt.status_code == 200
        assert r_ppt.json()["slides"][1]["visual_kind"] == "svg"
        assert "<svg" in r_ppt.json()["slides"][1]["visual_code"]
        r_ppt_md = client.get(f"{base}/presentations/legacy-ppt-1/export?format=md")
        assert r_ppt_md.status_code == 200
        assert "旧版内嵌 SVG 页" in r_ppt_md.text

        # Verify read/export of remaining 7 legacy types
        assert client.get(f"{base}/exams/legacy-exam-1").status_code == 200
        reports_resp = client.get(f"{base}/reports")
        assert reports_resp.status_code == 200 and any(r["id"] == "legacy-report-1" for r in reports_resp.json())
        assert client.get(f"{base}/reports/legacy-report-1/export?format=md").status_code == 200
        mm_resp = client.get(f"{base}/mindmaps")
        assert mm_resp.status_code == 200 and any(m["id"] == "legacy-mm-1" for m in mm_resp.json())
        qz_resp = client.get(f"{base}/quizzes")
        assert qz_resp.status_code == 200 and any(q["id"] == "legacy-quiz-1" for q in qz_resp.json())
        assert client.get(f"{base}/flashcards").status_code == 200
        assert client.get(f"{base}/audio-overviews/legacy-audio-1").status_code == 200
        assert client.get(f"{base}/html-artifacts/legacy-html-1").status_code == 200
        assert client.get(f"{base}/html-artifacts/legacy-html-1/export").status_code == 200


# ===========================================================================
# 3. StudyBook & PPT Compact Protocols, Strict/Non-Strict Validator & Decoupled Assets
# ===========================================================================


def _assert_recursive_strict_schema(node: Any, path: str = "$") -> None:
    if not isinstance(node, dict):
        return
    if node.get("type") == "object":
        props = node.get("properties") or {}
        req = node.get("required") or []
        assert node.get("additionalProperties") is False, f"{path} missing additionalProperties=False"
        assert set(req) == set(props.keys()), f"{path} required mismatch"
        for k, v in props.items():
            _assert_recursive_strict_schema(v, f"{path}.{k}")
    if "items" in node:
        _assert_recursive_strict_schema(node["items"], f"{path}[]")
    for key in ("anyOf", "oneOf"):
        if isinstance(node.get(key), list):
            for idx, branch in enumerate(node[key]):
                _assert_recursive_strict_schema(branch, f"{path}.{key}[{idx}]")


def test_p1_compact_schemas_recursive_strict_and_shared_validator() -> None:
    """Verify compact anyOf schemas satisfy strict JSON Schema rules and shared validator catches broken outputs."""
    _assert_recursive_strict_schema(book_service._CHAPTER_BLOCKS_JSON_SCHEMA, "book_chapter")
    _assert_recursive_strict_schema(book_service._SINGLE_BLOCK_REWRITE_SCHEMA, "book_rewrite")
    for btype, sch in book_service._REWRITE_SCHEMA_BY_TYPE.items():
        _assert_recursive_strict_schema(sch, f"book_rewrite_{btype}")
    _assert_recursive_strict_schema(ppt_service._DECK_JSON_SCHEMA, "ppt_deck")
    _assert_recursive_strict_schema(ppt_service._SINGLE_SLIDE_JSON_SCHEMA, "ppt_single")

    # Verify zero legacy unlimited-wording regressions in BOOK_DEPTH_META
    for depth_key, meta in book_service.BOOK_DEPTH_META.items():
        combined = f"{meta['hint']} {meta['word_range']} {meta['prompt']}"
        assert "不设硬性字数上限" not in combined, f"{depth_key} still contains unlimited wording"
        assert "彻底不设" not in combined, f"{depth_key} still contains unlimited wording"
        assert "不限字数" not in combined, f"{depth_key} still contains unlimited wording"

    # Shared local validator blocks residual 1-block output, missing concept, invalid order, >36 blocks, malformed blocks
    with pytest.raises(WorkspaceError):
        book_service.validate_and_normalize_book_blocks(
            {"blocks": [{"block_type": "intro", "title": "导学", "summary_markdown": "只有一块", "learning_goals": ["A"]}]},
            model_name="m",
        )
    with pytest.raises(WorkspaceError):
        book_service.validate_and_normalize_book_blocks(
            {"blocks": [{"block_type": "concept", "title": "残余单块", "markdown": "仅有一块"}]},
            model_name="m",
        )
    with pytest.raises(WorkspaceError):
        book_service.validate_and_normalize_book_blocks(
            {
                "blocks": [
                    {"block_type": "concept", "title": "正文在前", "markdown": "内容"},
                    {"block_type": "intro", "title": "导语在后", "summary_markdown": "顺序错误", "learning_goals": ["A"]},
                ]
            },
            model_name="m",
        )
    with pytest.raises(WorkspaceError):
        book_service.validate_and_normalize_book_blocks(
            {
                "blocks": [
                    {"block_type": "intro", "title": "导学", "summary_markdown": "ok", "learning_goals": ["A"]},
                    {"block_type": "concept", "title": "缺正文", "markdown": ""},
                ]
            },
            model_name="m",
        )
    with pytest.raises(WorkspaceError):
        book_service.validate_and_normalize_book_blocks(
            {
                "blocks": [
                    {"block_type": "intro", "title": "导学", "summary_markdown": "ok", "learning_goals": ["A"]},
                    *[
                        {"block_type": "concept", "title": f"节 {i}", "markdown": f"内容 {i}"}
                        for i in range(40)
                    ],
                ]
            },
            model_name="m",
        )


def test_p1_decoupled_book_widgets_and_ppt_svgs_sanitize_attach_and_fail_soft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify StudyBook widgets & PPT SVGs decouple from main JSON, sanitize on attach, and fail soft when optional."""
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    widget_should_fail = {"flag": False}
    svg_should_fail = {"flag": False}

    async def fake_llm(
        target: ForgeRuntimeTarget,
        *,
        system_instructions: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "forge_output",
        timeout_seconds: float = 900.0,
        generation_params: dict[str, Any] | None = None,
    ) -> ForgeLLMResult:
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "算法精讲",
                        "subtitle": "解耦微件验证",
                        "chapters": [
                            {"title": "分治与归并", "goal": "掌握归并复杂度", "priority_flag": "focus", "estimated_minutes": 10, "key_concepts": ["归并排序"]},
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        if schema_name == "forge_book_chapter_compile":
            assert "彻底不设" not in system_instructions
            assert "不设硬性字数上限" not in system_instructions
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "blocks": [
                            {
                                "block_type": "intro",
                                "title": "本章导学",
                                "summary_markdown": "分治算法将大问题拆分为独立子问题。",
                                "learning_goals": ["递归树分析", "归并稳定性", "主定理条件"],
                                "prerequisite_hint": "",
                                "source_refs": ["算法.md"],
                            },
                            {
                                "block_type": "concept",
                                "title": "1.1 归并排序递归过程",
                                "markdown": "归并排序时间复杂度为 $O(n \\log n)$，==归并过程稳定且无最坏退化==。",
                                "key_takeaway": "稳定 O(n log n)",
                                "source_refs": ["算法.md"],
                                "widget_placeholders": [
                                    {
                                        "widget_id": "w-merge",
                                        "title": "归并排序分治步进器",
                                        "goal": "点击单步观察拆分与有序合并过程",
                                    }
                                ],
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        if schema_name == "forge_book_widget":
            if widget_should_fail["flag"]:
                raise WorkspaceError(502, "provider_unavailable", "微件生成服务暂时不可用")
            # Intentionally include unsafe external script & iframe to verify sanitizer strips them!
            return ForgeLLMResult(
                text=(
                    "```html\n"
                    '<script src="https://evil.cdn.test/x.js"></script>'
                    '<iframe src="https://evil.test"></iframe>'
                    '<div id="merge-demo"><button id="step">下一步</button><span id="out">0</span></div>'
                    "<script>document.getElementById('step').onclick=()=>{document.getElementById('out').textContent='1'};</script>\n"
                    "```"
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        if schema_name == "forge_presentation_deck":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "算法课件",
                        "slides": [
                            {
                                "index": 1,
                                "layout": "cover",
                                "section_tag": "算法",
                                "title": "分治与归并",
                                "subtitle": "解耦 SVG 演示",
                                "speaker_notes": "开场",
                            },
                            {
                                "index": 2,
                                "layout": "diagram_focus",
                                "section_tag": "原理",
                                "title": "递归树分解示意",
                                "subtitle": "深度 log n",
                                "bullets": ["每层合并代价 O(n)", "总计 log n 层"],
                                "visual_kind": "svg",
                                "visual_code": "",
                                "visual_id": "vis-merge-tree",
                                "visual_brief": "绘制 3 层归并排序递归树，标注每层合并代价 cn",
                                "takeaway": "T(n)=2T(n/2)+O(n)",
                                "source_refs": ["算法.md"],
                                "speaker_notes": "重点看每层总代价",
                            },
                            {
                                "index": 3,
                                "layout": "content_bullets",
                                "section_tag": "性质",
                                "title": "稳定性与空间代价",
                                "subtitle": "",
                                "bullets": ["稳定排序", "额外空间 O(n)"],
                                "takeaway": "时间换空间",
                                "source_refs": ["算法.md"],
                                "speaker_notes": "对比快排",
                            },
                            {
                                "index": 4,
                                "layout": "summary",
                                "section_tag": "复盘",
                                "title": "核心结论",
                                "subtitle": "",
                                "cards": [
                                    {"tag": "01", "title": "归并", "body": "稳定分治", "points": ["O(n log n)"], "highlight": "必考"}
                                ],
                                "takeaway": "记住主定理",
                                "source_refs": ["算法.md"],
                                "speaker_notes": "结束",
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        if schema_name == "forge_presentation_visual_svg":
            if svg_should_fail["flag"]:
                raise WorkspaceError(502, "provider_unavailable", "SVG 绘制超时")
            # Intentionally include malicious <script> & onclick to verify sanitize_svg_markup strips them!
            return ForgeLLMResult(
                text=(
                    '<svg viewBox="0 0 640 340">'
                    "<script>alert(1)</script>"
                    '<rect x="20" y="20" width="600" height="300" fill="#f4f7fb" onclick="hack()"/>'
                    '<text x="320" y="170" text-anchor="middle">递归树每层代价 cn</text>'
                    "</svg>"
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "算法课"}, headers=WRITE_HEADERS).json()["id"]
        ws = WorkspaceManager()
        _setup_mock_hub_workspace(ws)
        sid = _seed_course_source(ws, nb_id, "算法.md", "# 归并排序\n分治法实现稳定 O(n log n) 排序。")
        base = f"/api/v1/notebooks/{nb_id}/forge"

        # A. StudyBook standard mode -> placeholder widget -> 1-click generate + sanitize + attach
        b_out = client.post(
            f"{base}/books/outline",
            json={"source_ids": [sid], "depth_preset": "standard"},
            headers=WRITE_HEADERS,
        ).json()
        book_id = b_out["id"]
        ch_id = b_out["chapters"][0]["id"]
        assert b_out["config"]["widget_mode"] == "placeholder"

        b_comp = client.post(
            f"{base}/books/{book_id}/chapters/{ch_id}/compile",
            json={"force": True},
            headers=WRITE_HEADERS,
        ).json()
        assert b_comp["chapters"][0]["status"] == "ready"
        concept_blk = next(b for b in b_comp["chapters"][0]["blocks"] if b["block_type"] == "concept")
        assert len(concept_blk["content"]["widgets"]) == 1
        w0 = concept_blk["content"]["widgets"][0]
        assert w0["widget_id"] == "w-merge"
        assert w0["status"] == "placeholder"
        assert w0["html"] == ""

        # On-demand 1-click widget generation
        b_wid = client.post(
            f"{base}/books/{book_id}/chapters/{ch_id}/blocks/{concept_blk['id']}/widgets/w-merge/generate",
            json={},
            headers=WRITE_HEADERS,
        )
        assert b_wid.status_code == 200, b_wid.text
        c_after = next(b for b in b_wid.json()["chapters"][0]["blocks"] if b["id"] == concept_blk["id"])
        w_ready = c_after["content"]["widgets"][0]
        assert w_ready["status"] == "ready"
        assert w_ready["revision"] == 2
        assert "merge-demo" in w_ready["html"]
        assert "evil.cdn.test" not in w_ready["html"]
        assert "<iframe" not in w_ready["html"].lower()

        # B. StudyBook deep mode with widget failure -> chapter STILL ready, widget marked failed for 1-click retry!
        widget_should_fail["flag"] = True
        b_deep = client.post(
            f"{base}/books/outline",
            json={"source_ids": [sid], "depth_preset": "deep"},
            headers=WRITE_HEADERS,
        ).json()
        deep_ch_id = b_deep["chapters"][0]["id"]
        b_deep_comp = client.post(
            f"{base}/books/{b_deep['id']}/chapters/{deep_ch_id}/compile",
            json={"force": True},
            headers=WRITE_HEADERS,
        )
        assert b_deep_comp.status_code == 200, b_deep_comp.text
        assert b_deep_comp.json()["chapters"][0]["status"] == "ready"
        deep_concept = next(b for b in b_deep_comp.json()["chapters"][0]["blocks"] if b["block_type"] == "concept")
        assert deep_concept["content"]["widgets"][0]["status"] == "failed"

        # C. StudyBook exam_sprint -> widget_mode defaults to off -> no placeholders attached
        b_sprint = client.post(
            f"{base}/books/outline",
            json={"source_ids": [sid], "depth_preset": "exam_sprint"},
            headers=WRITE_HEADERS,
        ).json()
        assert b_sprint["config"]["widget_mode"] == "off"
        b_sp_comp = client.post(
            f"{base}/books/{b_sprint['id']}/chapters/{b_sprint['chapters'][0]['id']}/compile",
            json={"force": True},
            headers=WRITE_HEADERS,
        ).json()
        sp_concept = next(b for b in b_sp_comp["chapters"][0]["blocks"] if b["block_type"] == "concept")
        assert not sp_concept["content"].get("widgets")

        # D. Teaching PPT decoupled SVG placeholder -> 1-click generate + sanitize + attach
        ppt_res = client.post(
            f"{base}/presentations",
            json={"source_ids": [sid], "length_preset": "custom", "slide_count": 4, "svg_visual_mode": "placeholder"},
            headers=WRITE_HEADERS,
        )
        assert ppt_res.status_code == 200, ppt_res.text
        ppt = ppt_res.json()
        s2 = ppt["slides"][1]
        assert s2["visual_kind"] == "svg"
        assert s2["visual_id"] == "vis-merge-tree"
        assert s2["visual_status"] == "placeholder"
        assert s2["visual_code"] == ""

        svg_res = client.post(
            f"{base}/presentations/{ppt['id']}/slides/2/visual/generate",
            json={},
            headers=WRITE_HEADERS,
        )
        assert svg_res.status_code == 200, svg_res.text
        s2_after = svg_res.json()["slides"][1]
        assert s2_after["visual_status"] == "ready"
        assert svg_res.json()["revision"] == ppt["revision"] + 1
        assert "<svg" in s2_after["visual_code"]
        assert "<script" not in s2_after["visual_code"].lower()
        assert "onclick" not in s2_after["visual_code"].lower()

        # E. Teaching PPT svg_visual_mode="auto" with SVG failure -> deck STILL succeeds, slide marked failed!
        svg_should_fail["flag"] = True
        ppt_auto = client.post(
            f"{base}/presentations",
            json={"source_ids": [sid], "length_preset": "custom", "slide_count": 4, "svg_visual_mode": "auto"},
            headers=WRITE_HEADERS,
        )
        assert ppt_auto.status_code == 200, ppt_auto.text
        assert ppt_auto.json()["slide_count"] == 4
        assert ppt_auto.json()["slides"][1]["visual_status"] == "failed"


# ===========================================================================
# 4. Offline Serialization Volume Benchmark (Old Flat Wall vs New Compact Decoupled)
# ===========================================================================


def _build_legacy_flat_book_block(block: dict[str, Any]) -> dict[str, Any]:
    """Expand a block into the legacy 17-required-field flat StudyBook wire format."""
    template = {
        "block_type": "concept",
        "title": "",
        "source_refs": [],
        "summary_markdown": "",
        "learning_goals": [],
        "prerequisite_hint": "",
        "markdown": "",
        "key_takeaway": "",
        "visual_kind": "none",
        "visual_code": "",
        "problem_markdown": "",
        "hint": "",
        "steps": [],
        "final_answer_markdown": "",
        "intro": "",
        "questions": [],
        "cards": [],
    }
    template.update({k: v for k, v in block.items() if k in template})
    return template


def _build_legacy_flat_ppt_slide(slide: dict[str, Any]) -> dict[str, Any]:
    """Expand a slide into the legacy 26-required-field flat PPT wire format."""
    template = {
        "index": 1,
        "layout": "concept_cards",
        "section_tag": "",
        "title": "",
        "subtitle": "",
        "bullets": [],
        "cards": [],
        "steps": [],
        "left_heading": "",
        "left_points": [],
        "right_heading": "",
        "right_points": [],
        "metrics": [],
        "table_headers": [],
        "table_rows": [],
        "quiz_question": "",
        "quiz_options": [],
        "quiz_answer": "",
        "quiz_explanation": "",
        "formula_latex": "",
        "visual_kind": "none",
        "visual_code": "",
        "visual_brief": "",
        "source_refs": [],
        "takeaway": "",
        "speaker_notes": "",
    }
    if "left_column" in slide:
        template["left_heading"] = slide["left_column"]["heading"]
        template["left_points"] = slide["left_column"]["points"]
    if "right_column" in slide:
        template["right_heading"] = slide["right_column"]["heading"]
        template["right_points"] = slide["right_column"]["points"]
    if "table" in slide:
        template["table_headers"] = slide["table"]["headers"]
        template["table_rows"] = slide["table"]["rows"]
    if "quiz" in slide:
        template["quiz_question"] = slide["quiz"]["question"]
        template["quiz_options"] = slide["quiz"]["options"]
        template["quiz_answer"] = slide["quiz"]["answer"]
        template["quiz_explanation"] = slide["quiz"]["explanation"]
    template.update({k: v for k, v in slide.items() if k in template})
    return template


def test_p1_offline_serialization_volume_benchmark_exceeds_25pct_reduction() -> None:
    """Measure serialized JSON byte reduction: Old flat schema+inline widget/SVG vs New compact+decoupled."""
    sample_inline_widget = (
        "\n\n```widget\n"
        "<style>.box{padding:16px;font-family:system-ui;background:#fbfbfa;border:1px solid #d8dfe6;border-radius:10px}"
        ".row{display:flex;gap:8px;align-items:center;margin:8px 0}.bar{height:24px;background:#145c52;color:#fff;padding:0 8px;border-radius:4px}</style>\n"
        '<div class="box" id="tx-sim"><h4>隔离级别并发事务模拟器</h4>'
        '<div class="row"><label>隔离级别</label><select id="lv"><option value="ru">读未提交</option><option value="rc">读已提交</option>'
        '<option value="rr">可重复读</option><option value="ser">可串行化</option></select>'
        '<button id="run">执行并发调度</button></div>'
        '<div id="timeline"></div><div id="anomaly"></div></div>\n'
        "<script>(function(){const lv=document.getElementById('lv'),tl=document.getElementById('timeline'),an=document.getElementById('anomaly');"
        "const table={ru:['脏读:会','不可重复读:会','幻读:会'],rc:['脏读:避免','不可重复读:会','幻读:会'],rr:['脏读:避免','不可重复读:避免','幻读:可能'],ser:['脏读:避免','不可重复读:避免','幻读:避免']};"
        "function render(){const rows=table[lv.value]||[];tl.innerHTML=rows.map(r=>'<div class=\"bar\">'+r+'</div>').join('');"
        "an.textContent='当前级别 '+lv.options[lv.selectedIndex].text+' 共检测 '+rows.length+' 项并发异常边界。';}"
        "document.getElementById('run').addEventListener('click',render);lv.addEventListener('change',render);render();})();</script>\n"
        "```"
    )
    # 1. StudyBook equivalent chapter sample (1 intro + 4 concepts + 1 quiz + 1 flashcards)
    compact_book = {
        "blocks": [
            {
                "block_type": "intro",
                "title": "本章导学",
                "summary_markdown": "事务是数据库并发控制与故障恢复的基本单位。",
                "learning_goals": ["掌握 ACID 四大特性", "区分三类并发异常", "理解 2PL 与 MVCC 权衡"],
                "prerequisite_hint": "熟悉关系模型与 SQL 基本操作。",
                "source_refs": ["数据库讲义.pdf · 第10章"],
            },
            {
                "block_type": "concept",
                "title": "1.1 并发异常与四大隔离级别",
                "markdown": "并发执行多个事务时，若缺乏隔离会产生 **脏读**、**不可重复读** 与 **幻读**。==读已提交消除脏读，可重复读消除不可重复读==。",
                "key_takeaway": "由弱到强依次消除三类异常",
                "source_refs": ["数据库讲义.pdf · 第10章"],
                "widget_placeholders": [
                    {"widget_id": "w-tx", "title": "隔离级别并发事务模拟器", "goal": "切换四种隔离级别观察脏读/不可重复读/幻读表现"}
                ],
            },
            {
                "block_type": "concept",
                "title": "1.2 两阶段封锁协议（2PL）",
                "markdown": "两阶段封锁分为 **扩展阶段**（只加锁不放锁）与 **收缩阶段**（只放锁不加锁）。==严格 2PL 将排他锁持有到提交，可彻底避免级联回滚==。",
                "key_takeaway": "Strict 2PL 避免级联回滚",
                "source_refs": ["数据库讲义.pdf · 第11章"],
                "widget_placeholders": [],
            },
            {
                "block_type": "concept",
                "title": "1.3 MVCC 多版本并发控制",
                "markdown": "MVCC 为每条记录维护版本链与事务号 `ReadView`，实现 **读不阻塞写、写不阻塞读**。",
                "key_takeaway": "快照读显著提升读并发",
                "source_refs": ["数据库讲义.pdf · 第11章"],
                "widget_placeholders": [],
            },
            {
                "block_type": "concept",
                "title": "1.4 故障恢复与 WAL 预写日志",
                "markdown": "WAL 要求日志记录必须先于对应脏页落盘，系统崩溃重启后通过 **Redo 重做已提交事务** 与 **Undo 撤销未提交事务** 恢复一致性。",
                "key_takeaway": "先写日志再写数据页",
                "source_refs": ["数据库讲义.pdf · 第12章"],
                "widget_placeholders": [],
            },
            {
                "block_type": "checkpoint_quiz",
                "title": "随堂快检",
                "intro": "快速检验本章核心概念。",
                "questions": [
                    {
                        "question_type": "single_choice",
                        "stem": "下列哪项协议可以避免级联回滚？",
                        "options": ["A. 基本 2PL", "B. 严格 2PL", "C. 读未提交", "D. 无锁并发"],
                        "answer": "B",
                        "explanation": "严格 2PL 在事务提交前不释放排他锁。",
                        "knowledge_point": "严格 2PL",
                    }
                ],
                "source_refs": ["数据库讲义.pdf"],
            },
            {
                "block_type": "flashcards",
                "title": "本章记忆卡",
                "intro": "翻转自测关键术语。",
                "cards": [
                    {"card_type": "qa", "front": "WAL 核心原则是什么？", "back": "日志先于数据页写入持久化存储。", "hint": "故障恢复"}
                ],
                "source_refs": ["数据库讲义.pdf"],
            },
        ]
    }
    legacy_book_blocks = []
    for idx, blk in enumerate(compact_book["blocks"]):
        cloned = dict(blk)
        if idx == 1:
            cloned["markdown"] = cloned["markdown"] + sample_inline_widget
        legacy_book_blocks.append(_build_legacy_flat_book_block(cloned))
    legacy_book = {"blocks": legacy_book_blocks}

    book_old_bytes = len(json.dumps(legacy_book, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    book_new_bytes = len(json.dumps(compact_book, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    book_reduction = (book_old_bytes - book_new_bytes) / book_old_bytes

    # 2. Teaching PPT equivalent 8-slide deck sample (including 1 complex SVG diagram slide)
    sample_inline_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340">'
        '<rect x="16" y="16" width="608" height="308" rx="14" fill="#f4f7fb" stroke="#cbd5e1"/>'
        '<rect x="44" y="48" width="150" height="64" rx="10" fill="#dbeafe" stroke="#1d4ed8"/><text x="119" y="85" text-anchor="middle" font-size="15">外模式（视图层）</text>'
        '<rect x="245" y="48" width="150" height="64" rx="10" fill="#e0e7ff" stroke="#4338ca"/><text x="320" y="85" text-anchor="middle" font-size="15">概念模式（逻辑层）</text>'
        '<rect x="446" y="48" width="150" height="64" rx="10" fill="#ccfbf1" stroke="#0f766e"/><text x="521" y="85" text-anchor="middle" font-size="15">内模式（物理层）</text>'
        '<line x1="194" y1="80" x2="245" y2="80" stroke="#1d4ed8" stroke-width="2"/>'
        '<line x1="395" y1="80" x2="446" y2="80" stroke="#0f766e" stroke-width="2"/>'
        '<rect x="64" y="164" width="220" height="96" rx="10" fill="#ffffff" stroke="#94a3b8"/>'
        '<text x="174" y="202" text-anchor="middle" font-size="14">逻辑数据独立性</text>'
        '<text x="174" y="228" text-anchor="middle" font-size="12">外模式 / 概念模式映像保障</text>'
        '<rect x="356" y="164" width="220" height="96" rx="10" fill="#ffffff" stroke="#94a3b8"/>'
        '<text x="466" y="202" text-anchor="middle" font-size="14">物理数据独立性</text>'
        '<text x="466" y="228" text-anchor="middle" font-size="12">概念模式 / 内模式映像保障</text>'
        "</svg>"
    )
    compact_ppt = {
        "title": "数据库系统核心架构",
        "slides": [
            {"index": 1, "layout": "cover", "section_tag": "第1讲", "title": "数据库三级模式与事务", "subtitle": "高频核心考点精讲", "speaker_notes": "开场导引"},
            {
                "index": 2,
                "layout": "agenda",
                "section_tag": "路线图",
                "title": "本讲三大模块",
                "subtitle": "从结构到并发",
                "cards": [
                    {"tag": "01", "title": "三级模式", "body": "外/概念/内模式", "points": ["逻辑独立性", "物理独立性"], "highlight": "必考简答"},
                    {"tag": "02", "title": "规范化", "body": "消除冗余异常", "points": ["2NF 去部分依赖", "3NF 去传递依赖"], "highlight": "分解大题"},
                ],
                "takeaway": "抓主线不背散点",
                "source_refs": ["讲义.pdf"],
                "speaker_notes": "概览节奏",
            },
            {"index": 3, "layout": "section_divider", "section_tag": "PART 01", "title": "三级模式与两级映像", "subtitle": "数据独立性如何实现？", "speaker_notes": "进入第一部分"},
            {
                "index": 4,
                "layout": "diagram_focus",
                "section_tag": "架构图",
                "title": "三级模式与两级映像全景",
                "subtitle": "隔离逻辑与物理变更",
                "bullets": ["外模式/模式映像保障逻辑独立性", "模式/内模式映像保障物理独立性"],
                "visual_kind": "svg",
                "visual_code": "",
                "visual_id": "vis-s4",
                "visual_brief": "绘制外模式、概念模式、内模式三层及两级映像关系架构图",
                "takeaway": "映像隔离变化",
                "source_refs": ["讲义.pdf · 第1章"],
                "speaker_notes": "对照图示讲清两级独立性",
            },
            {
                "index": 5,
                "layout": "two_column",
                "section_tag": "对比",
                "title": "逻辑独立性 vs 物理独立性",
                "subtitle": "高频易混辨析",
                "left_column": {"heading": "逻辑独立性", "points": ["概念模式修改时应用程序不变", "由外模式/模式映像实现"]},
                "right_column": {"heading": "物理独立性", "points": ["存储结构调整时逻辑模式不变", "由模式/内模式映像实现"]},
                "takeaway": "看改动发生在哪一层",
                "source_refs": ["讲义.pdf · 第1章"],
                "speaker_notes": "区分两类独立性",
            },
            {
                "index": 6,
                "layout": "process_steps",
                "section_tag": "流程",
                "title": "规范化逐级分解步骤",
                "subtitle": "从 1NF 到 BCNF",
                "steps": [
                    {"step_no": "01", "title": "1NF", "detail": "属性原子不可再分", "tag": "基础要求"},
                    {"step_no": "02", "title": "2NF", "detail": "消除非主属性部分依赖", "tag": "拆复合码"},
                    {"step_no": "03", "title": "3NF", "detail": "消除非主属性传递依赖", "tag": "去传递"},
                ],
                "takeaway": "每步消一类依赖",
                "source_refs": ["讲义.pdf · 第6章"],
                "speaker_notes": "结合例题演示",
            },
            {
                "index": 7,
                "layout": "quiz_check",
                "section_tag": "快检",
                "title": "随堂自测：物理独立性",
                "quiz": {
                    "question": "调整索引存储结构而不影响逻辑表定义，体现了？",
                    "options": ["A. 逻辑独立性", "B. 物理独立性", "C. 实体完整性", "D. 参照完整性"],
                    "answer": "B",
                    "explanation": "存储结构属于内模式变更，由模式/内模式映像屏蔽。",
                },
                "source_refs": ["讲义.pdf"],
                "speaker_notes": "停顿三秒揭晓",
            },
            {
                "index": 8,
                "layout": "summary",
                "section_tag": "收束",
                "title": "本讲复盘清单",
                "subtitle": "考前速检",
                "cards": [
                    {"tag": "01", "title": "背两级映像", "body": "精准对应独立性", "points": ["外/概→逻辑", "概/内→物理"], "highlight": "满分口诀"}
                ],
                "takeaway": "体系化记忆最省力",
                "source_refs": ["讲义.pdf"],
                "speaker_notes": "课后布置练习",
            },
        ],
    }
    legacy_ppt_slides = []
    for s in compact_ppt["slides"]:
        cloned = dict(s)
        if cloned["index"] == 4:
            cloned["visual_code"] = sample_inline_svg
        legacy_ppt_slides.append(_build_legacy_flat_ppt_slide(cloned))
    legacy_ppt = {"title": compact_ppt["title"], "slides": legacy_ppt_slides}

    ppt_old_bytes = len(json.dumps(legacy_ppt, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    ppt_new_bytes = len(json.dumps(compact_ppt, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    ppt_reduction = (ppt_old_bytes - ppt_new_bytes) / ppt_old_bytes

    # Both StudyBook and PPT compact decoupled protocols MUST cut serialized JSON bytes by >= 25%!
    assert book_reduction >= 0.25, f"StudyBook reduction {book_reduction:.1%} < 25% ({book_old_bytes} -> {book_new_bytes})"
    assert ppt_reduction >= 0.25, f"PPT reduction {ppt_reduction:.1%} < 25% ({ppt_old_bytes} -> {ppt_new_bytes})"
    # Also verify non-strict compact contract prompt size is far smaller than raw 3.4KB schema dump
    assert len(book_service._BOOK_COMPACT_JSON_CONTRACT.encode("utf-8")) < 1200
    assert len(ppt_service._PPT_COMPACT_JSON_CONTRACT.encode("utf-8")) < 1600


# ===========================================================================
# 5. Blocker-1 / Blocker-2 / Blocker-3 Audit Remediation Regressions
# ===========================================================================


def _assert_openai_strict_schema_compliant(schema: dict[str, Any], name: str) -> None:
    """Recursively verify OpenAI Responses / Chat Completions strict JSON Schema rules."""
    forbidden_keys = {
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "default",
        "examples",
        "propertyNames",
        "patternProperties",
        "oneOf",
    }

    def _walk(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        bad = forbidden_keys.intersection(node.keys())
        assert not bad, f"{name} at {path} contains unsupported strict keys: {sorted(bad)}"
        if node.get("type") == "object" or "properties" in node:
            assert node.get("additionalProperties") is False, f"{name} at {path} missing additionalProperties: false"
            props = node.get("properties")
            if isinstance(props, dict):
                req = node.get("required")
                assert isinstance(req, list), f"{name} at {path} missing required list"
                assert set(req) == set(props.keys()), (
                    f"{name} at {path} required mismatch: {sorted(req)} != {sorted(props.keys())}"
                )
                for k, v in props.items():
                    _walk(v, f"{path}.properties.{k}")
        if "items" in node:
            _walk(node["items"], f"{path}.items")
        for uk in ("anyOf", "allOf"):
            if isinstance(node.get(uk), list):
                for idx, br in enumerate(node[uk]):
                    _walk(br, f"{path}.{uk}[{idx}]")

    _walk(schema, "$")


def test_p1_strict_json_schema_static_probe_and_hub_strictify() -> None:
    """All Forge schemas pass OpenAI strict probe AND Provider Hub strict_mode=True always runs strictify."""
    from backend.workspace.forge import audio_service, flashcard_service, quiz_service, verifier_service
    from backend.workspace.providers.adapters import strictify_json_schema

    all_forge_schemas: list[tuple[str, dict[str, Any]]] = [
        ("audio._SCRIPT_JSON_SCHEMA", audio_service._SCRIPT_JSON_SCHEMA),
        ("book._OUTLINE_JSON_SCHEMA", book_service._OUTLINE_JSON_SCHEMA),
        ("book._CHAPTER_GOAL_SUGGEST_SCHEMA", book_service._CHAPTER_GOAL_SUGGEST_SCHEMA),
        ("book._CHAPTER_BLOCKS_JSON_SCHEMA", book_service._CHAPTER_BLOCKS_JSON_SCHEMA),
        *[
            (f"book._REWRITE_SCHEMA_BY_TYPE[{bt}]", sc)
            for bt, sc in book_service._REWRITE_SCHEMA_BY_TYPE.items()
        ],
        ("flashcard.FLASHCARD_JSON_SCHEMA", flashcard_service.FLASHCARD_JSON_SCHEMA),
        ("ppt._OUTLINE_JSON_SCHEMA", ppt_service._OUTLINE_JSON_SCHEMA),
        ("ppt._DECK_JSON_SCHEMA", ppt_service._DECK_JSON_SCHEMA),
        ("ppt._SINGLE_SLIDE_JSON_SCHEMA", ppt_service._SINGLE_SLIDE_JSON_SCHEMA),
        ("quiz.QUIZ_JSON_SCHEMA", quiz_service.QUIZ_JSON_SCHEMA),
        ("verifier._REVIEW_SCHEMA", verifier_service._REVIEW_SCHEMA),
        ("verifier._L2_CHECKS_JSON_SCHEMA", verifier_service._L2_CHECKS_JSON_SCHEMA),
    ]
    for name, schema in all_forge_schemas:
        _assert_openai_strict_schema_compliant(schema, name)
        _assert_openai_strict_schema_compliant(llm_bridge._strictify_schema(schema), f"strictified:{name}")

    # Verify strictify_json_schema strips unsupported constraint keywords and normalizes oneOf / required
    dirty_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 120, "pattern": "^[A-Z]", "default": "x"},
            "score": {"type": "number", "minimum": 0, "maximum": 100},
            "tags": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "string", "format": "uri"}},
            "variant": {
                "oneOf": [
                    {"type": "object", "properties": {"a": {"type": "string"}}, "required": []},
                    {"type": "object", "properties": {"b": {"type": "integer", "minimum": 1}}},
                ]
            },
        },
        "required": ["title"],
    }
    cleaned = strictify_json_schema(dirty_schema)
    _assert_openai_strict_schema_compliant(cleaned, "cleaned_dirty_schema")
    assert "anyOf" in cleaned["properties"]["variant"]

    # Verify Provider Hub openai_compat strict_mode=True sends strictified schema on the wire!
    oai_cfg = _make_cfg("openai", model_id="gpt-5.2")
    captured_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_bodies.append(body)
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [{"message": {"content": '{"title":"A","score":90,"tags":["t"],"variant":{"a":"ok"}}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 30},
            },
        )

    plan = build_execution_plan(
        task_profile="short_structured",
        cfg=oai_cfg,
        model_id="gpt-5.2",
    )
    res = asyncio.run(
        run_hub_completion(
            oai_cfg,
            model="gpt-5.2",
            instructions="输出结构化结果",
            user_prompt="测试",
            json_schema=dirty_schema,
            schema_name="dirty_probe",
            transport=httpx.MockTransport(handler),
            execution_plan=plan,
        )
    )
    assert res.output_text
    assert len(captured_bodies) == 1
    rf = captured_bodies[0]["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["strict"] is True
    _assert_openai_strict_schema_compliant(rf["json_schema"]["schema"], "wire_hub_strict_schema")


def test_p1_ppt_full_refine_non_strict_includes_compact_contract_without_raw_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DeepSeek non-strict full PPT refine injects _PPT_COMPACT_JSON_CONTRACT and omits raw 7KB schema."""
    from backend.workspace.providers import adapters as provider_adapters

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    captured_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        revised_deck = {
            "title": "归并排序修订版",
            "slides": [
                {"index": 1, "layout": "cover", "title": "归并排序修订版", "subtitle": "分治法精讲", "speaker_notes": "开场"},
                {"index": 2, "layout": "content_bullets", "title": "拆分与合并", "bullets": ["递归二分", "双指针线性合并"], "speaker_notes": "讲解步骤"},
                {"index": 3, "layout": "diagram_focus", "title": "递归树分析", "bullets": ["深度 log2(n)", "每层代价 cn"], "visual_kind": "svg", "visual_code": "", "visual_id": "vis-ref", "visual_brief": "四层递归树", "speaker_notes": "图示"},
                {"index": 4, "layout": "summary", "title": "小结", "bullets": ["稳定 O(n log n)"], "speaker_notes": "收尾"},
            ],
        }
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [{"message": {"content": json.dumps(revised_deck, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 180},
            },
        )

    monkeypatch.setattr(provider_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(handler))

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "PPT 全套修订课"}, headers=WRITE_HEADERS).json()["id"]
        ws = WorkspaceManager()
        _setup_mock_hub_workspace(ws)
        sid = _seed_course_source(ws, nb_id, "排序.md", "# 归并排序\n稳定 O(n log n) 排序。")
        now = utc_now()
        initial_slides = [
            {"index": 1, "layout": "cover", "title": "归并排序", "subtitle": "初版", "bullets": [], "cards": [], "steps": [], "metrics": [], "formula_latex": "", "visual_kind": "none", "visual_code": "", "visual_brief": "", "source_refs": ["排序.md"], "takeaway": "", "speaker_notes": ""},
            {"index": 2, "layout": "content_bullets", "title": "要点", "subtitle": "", "bullets": ["分治"], "cards": [], "steps": [], "metrics": [], "formula_latex": "", "visual_kind": "none", "visual_code": "", "visual_brief": "", "source_refs": ["排序.md"], "takeaway": "", "speaker_notes": ""},
            {"index": 3, "layout": "content_bullets", "title": "复杂度", "subtitle": "", "bullets": ["O(n log n)"], "cards": [], "steps": [], "metrics": [], "formula_latex": "", "visual_kind": "none", "visual_code": "", "visual_brief": "", "source_refs": ["排序.md"], "takeaway": "", "speaker_notes": ""},
            {"index": 4, "layout": "summary", "title": "总结", "subtitle": "", "bullets": ["稳定排序"], "cards": [], "steps": [], "metrics": [], "formula_latex": "", "visual_kind": "none", "visual_code": "", "visual_brief": "", "source_refs": ["排序.md"], "takeaway": "", "speaker_notes": ""},
        ]
        with ws._store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO forge_presentations (
                    id, notebook_id, title, theme, difficulty, config_json, slides_json,
                    slide_count, meta_json, source_ids_json, conversation_ids_json,
                    revision, created_at, updated_at
                ) VALUES (?, ?, '归并排序初版', 'academic_blue', 'default', '{}', ?, 4, '{}', ?, '[]', 1, ?, ?)
                """,
                ("ppt-ref-1", nb_id, json.dumps(initial_slides, ensure_ascii=False), json.dumps([sid]), now, now),
            )

        resp = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/presentations/ppt-ref-1/refine",
            json={"instruction": "把递归树复杂度讲得更透彻，并在第 3 页加图示占位"},
            headers=WRITE_HEADERS,
        )
        assert resp.status_code == 200, resp.text
        updated = resp.json()
        assert updated["revision"] == 2
        assert updated["slide_count"] == 4
        assert len(captured_requests) == 1
        req_body = captured_requests[0]
        assert req_body.get("response_format") == {"type": "json_object"}
        sys_msg = req_body["messages"][0]["content"]
        assert ppt_service._PPT_COMPACT_JSON_CONTRACT in sys_msg
        assert '"additionalProperties": false' not in sys_msg
        assert len(sys_msg.encode("utf-8")) < len(json.dumps(ppt_service._DECK_JSON_SCHEMA, ensure_ascii=False).encode("utf-8")) + 4000


def test_p1_cloud_routes_personal_vs_strict_widget_and_svg_endpoints() -> None:
    """New widget/SVG 1-click completion endpoints are allowed in personal mode and strictly denied in strict mode."""
    from backend.cloud import routes as cloud_routes

    widget_path = "/api/v1/notebooks/nb_1/forge/books/book_1/chapters/ch_1/blocks/blk_1/widgets/w_1/generate"
    svg_path = "/api/v1/notebooks/nb_1/forge/presentations/pres_1/slides/2/visual/generate"

    assert cloud_routes.permitted("POST", widget_path, personal=True) is True
    assert cloud_routes.permitted("POST", widget_path, personal=False) is False
    assert cloud_routes.permitted("GET", widget_path, personal=True) is False
    assert cloud_routes.permitted("DELETE", widget_path, personal=True) is False

    assert cloud_routes.permitted("POST", svg_path, personal=True) is True
    assert cloud_routes.permitted("POST", svg_path, personal=False) is False
    assert cloud_routes.permitted("GET", svg_path, personal=True) is False
    assert cloud_routes.permitted("DELETE", svg_path, personal=True) is False
