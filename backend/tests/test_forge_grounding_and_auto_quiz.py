"""Regression tests for P0 title count reconciliation, P0.5 dynamic grounding budget & pairing, P1 auto quiz."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app import app
from backend.cloud.routes import permitted
from backend.workspace.db import WorkspaceStore, utc_now
from backend.workspace.forge import jobs as forge_jobs_mod
from backend.workspace.forge import llm_bridge, ppt_service, quiz_service
from backend.workspace.forge.grounding import (
    CourseEvidenceBundle,
    GroundedChunk,
    GroundedConversationExcerpt,
    collect_course_evidence,
    reconcile_generated_title_count,
    resolve_grounding_budget,
)
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget
from backend.workspace.forge.models import QuizCreateRequest
from backend.workspace.forge.ppt_service import PresentationCreateRequest, PresentationOutlineItem
from backend.workspace.providers.registry import ProviderModelEntry, ProviderRuntimeConfig


def _make_store_and_notebook(tmp_path: Path, title: str = "数据库系统") -> tuple[WorkspaceStore, str]:
    store = WorkspaceStore(tmp_path / "ws")
    store.initialize()
    nb_id = "nb-107-test"
    now = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) VALUES (?, ?, '', 0, ?, ?)",
            (nb_id, title, now, now),
        )
    return store, nb_id


def _seed_source_with_chunks(
    store: WorkspaceStore,
    notebook_id: str,
    *,
    source_id: str,
    filename: str,
    kind: str,
    chunks: list[tuple[int, str, dict[str, Any]]],
) -> None:
    now = utc_now()
    total_size = sum(len(text.encode("utf-8")) for _, text, _ in chunks)
    mime = "application/pdf" if kind == "pdf" else "text/markdown"
    with store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO sources (
                id, notebook_id, filename, kind, mime, size, sha256, storage_key, version,
                index_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'ready', ?)
            """,
            (
                source_id,
                notebook_id,
                filename,
                kind,
                mime,
                total_size,
                f"sha-{source_id}",
                f"{notebook_id}/{source_id}_{filename}",
                now,
            ),
        )
        for ordinal, text, loc in chunks:
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text
                ) VALUES (?, ?, ?, 1, 1, ?, ?, ?)
                """,
                (
                    f"chk-{source_id}-{ordinal}",
                    notebook_id,
                    source_id,
                    ordinal,
                    json.dumps(loc, ensure_ascii=False),
                    text,
                ),
            )


def _fake_runtime_target(
    *,
    preset_id: str = "deepseek",
    model_id: str = "deepseek-reasoner",
    context_window: int | None = 128_000,
) -> ForgeRuntimeTarget:
    cfg = ProviderRuntimeConfig(
        id="prov-mock-107",
        preset_id=preset_id,
        name=f"Mock {preset_id}",
        protocol="openai_compat",
        base_url="https://mock.invalid/v1",
        api_key="sk-mock",
        enabled=True,
        models=[
            ProviderModelEntry(
                id=model_id,
                display_name=model_id,
                enabled=True,
                context_window=context_window,
            )
        ],
    )
    return ForgeRuntimeTarget(
        kind="hub",
        cfg=cfg,
        model_id=model_id,
        reasoning_effort=None,
        display_label=f"Mock · {model_id}",
    )


def _make_mcq(idx: int, prefix: str = "关系模型核心考点") -> dict[str, Any]:
    return {
        "type": "single_choice",
        "stem": f"{prefix} 第 {idx} 题：关于 B+ 树索引与事务隔离级别的说法，哪项正确？",
        "options": [
            f"A. 叶子节点按关键字有序链接（题{idx}）",
            f"B. 非叶子节点存放全部行记录（题{idx}）",
            f"C. 读未提交可避免脏读（题{idx}）",
            f"D. 外键不可为空（题{idx}）",
        ],
        "answer": "A",
        "explanation": f"第 {idx} 题解析：B+ 树所有数据指针位于叶子节点并构成有序链表。",
        "knowledge_point": "B+树与事务",
        "source_citation": "数据库训练卷.pdf",
        "hint": "回顾 B+ 树叶子节点特性。",
    }


# ---------------------------------------------------------------------------
# P0: Title count reconciliation (Quiz + PPT) & PPT evidence_char_count fix
# ---------------------------------------------------------------------------


def test_reconcile_generated_title_count_strips_stale_suffixes() -> None:
    assert reconcile_generated_title_count("数据库系统 · 随堂测验（20题）", unit="题") == "数据库系统 · 随堂测验"
    assert reconcile_generated_title_count("数据库系统(共 20 道题)", unit="题") == "数据库系统"
    assert reconcile_generated_title_count("数据库系统 · 第1-3章测验 (30题)", unit="题") == "数据库系统 · 第1-3章测验"
    assert reconcile_generated_title_count("操作系统精讲（15页）", unit="页") == "操作系统精讲"
    assert reconcile_generated_title_count("操作系统精讲 (共 24 张)", unit="页") == "操作系统精讲"
    assert reconcile_generated_title_count("数据库系统核心概念", unit="题") == "数据库系统核心概念"


def test_p0_batched_quiz_30_questions_strips_stale_20_suffix_and_preserves_user_title(tmp_path: Path) -> None:
    store, nb_id = _make_store_and_notebook(tmp_path)
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-db",
        filename="数据库第1-3章.pdf",
        kind="pdf",
        chunks=[(1, "关系代数、SQL查询、B+树索引、函数依赖与第三范式、事务ACID特性。" * 10, {"kind": "pdf", "page": 1})],
    )
    target = _fake_runtime_target(context_window=128_000)
    captured_prompts: list[str] = []
    call_idx = 0

    async def fake_llm(_target, *, system_instructions: str, user_prompt: str, **kwargs):
        nonlocal call_idx
        call_idx += 1
        captured_prompts.append(user_prompt)
        if call_idx == 1:
            payload = {
                "title": "数据库系统 · 第1-3章基础知识随堂测验（20题）",
                "questions": [_make_mcq(i) for i in range(1, 21)],
            }
        else:
            payload = {
                "title": "数据库系统 · 第1-3章基础知识随堂测验（10题）",
                "questions": [_make_mcq(i) for i in range(21, 31)],
            }
        return ForgeLLMResult(
            text=json.dumps(payload, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-reasoner",
        )

    with (
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=target),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_llm),
    ):
        session = asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(mode="instant", counts={"single_choice": 30}),
            )
        )
        assert session.total_count == 30
        assert len(session.questions) == 30
        assert all(not q.source_citation for q in session.questions)  # both batches named a different PDF
        assert "20题" not in session.title
        assert session.title == "数据库系统 · 第1-3章基础知识随堂测验"
        assert "本套总题数：30 题" in captured_prompts[0]

        # User-supplied title must be preserved verbatim even if it contains a count suffix
        call_idx = 0
        custom_session = asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(
                    title="老师指定练习（20题）",
                    mode="instant",
                    counts={"single_choice": 30},
                ),
            )
        )
        assert custom_session.title == "老师指定练习（20题）"
        assert custom_session.total_count == 30


def test_p0_ppt_batched_title_reconciled_and_evidence_char_count_nonzero(tmp_path: Path) -> None:
    store, nb_id = _make_store_and_notebook(tmp_path, title="操作系统")
    # Seed 16,000+ chars across 12 chunks so evidence_char_count >= 14000 triggers long-deck planning when length_preset='detailed'
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-os",
        filename="操作系统讲义.pdf",
        kind="pdf",
        chunks=[
            (i, f"第 {i} 节 进程调度、死锁检测与虚拟内存分页置换算法详解。" + ("核心原理与例题推导。" * 80), {"kind": "pdf", "page": i})
            for i in range(1, 13)
        ],
    )
    target = _fake_runtime_target(context_window=128_000)
    outline_24 = [
        PresentationOutlineItem(
            index=i,
            layout="cover" if i == 1 else ("summary" if i == 24 else "concept_cards"),
            title=f"第 {i} 页主题",
            goal=f"讲解第 {i} 页核心知识点",
            visual_kind="none",
        )
        for i in range(1, 25)
    ]

    def _slide_obj(idx: int) -> dict[str, Any]:
        return {
            "index": idx,
            "layout": "cover" if idx == 1 else ("summary" if idx == 24 else "concept_cards"),
            "title": f"第 {idx} 页标题",
            "subtitle": "副标题",
            "bullets": ["要点一", "要点二"],
            "speaker_notes": "讲师口播稿",
            "source_refs": ["操作系统讲义.pdf", "S999", "操作系统讲义.pdf 第99页"],
        }

    batch_calls = 0

    async def fake_ppt_llm(_target, *, schema_name: str = "", **kwargs):
        nonlocal batch_calls
        batch_calls += 1
        if batch_calls == 1:
            return ForgeLLMResult(
                text=json.dumps(
                    {"title": "操作系统核心复习（12页）", "slides": [_slide_obj(i) for i in range(1, 13)]},
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-reasoner",
            )
        return ForgeLLMResult(
            text=json.dumps(
                {"title": "操作系统核心复习（12页）", "slides": [_slide_obj(i) for i in range(13, 25)]},
                ensure_ascii=False,
            ),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-reasoner",
        )

    with (
        patch.object(ppt_service, "resolve_forge_provider_runtime", return_value=target),
        patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_ppt_llm),
    ):
        pres = asyncio.run(
            ppt_service.create_presentation(
                store,
                nb_id,
                PresentationCreateRequest(
                    length_preset="auto",
                    outline=outline_24,
                ),
            )
        )
    assert batch_calls == 2
    assert pres.slide_count == 24
    assert all(s.source_refs == ["操作系统讲义.pdf"] for s in pres.slides)
    assert pres.title == "操作系统核心复习"
    assert "12页" not in pres.title

    # Also directly verify evidence_char_count uses chunk.text (not nonexistent chunk.content)
    with store.transaction(write=False) as conn:
        bundle = collect_course_evidence(conn, nb_id, context_window=128_000, max_chunks=20, max_chars=9500)
    assert sum(len(getattr(c, "text", "") or "") for c in bundle.chunks) > 9_000
    assert sum(len(getattr(c, "text", "") or "") for c in bundle.chunks) == bundle.included_chars


# ---------------------------------------------------------------------------
# P0.5: Dynamic context budget + 22% quota reclaim + Small Exam & Large Answer pairing
# ---------------------------------------------------------------------------


def test_p05_dynamic_grounding_budget_scales_with_context_window() -> None:
    b_default = resolve_grounding_budget(16, 7500, context_window=None)
    b_32k = resolve_grounding_budget(16, 7500, context_window=32_768)
    b_64k = resolve_grounding_budget(16, 7500, context_window=64_000)
    b_128k = resolve_grounding_budget(16, 7500, context_window=128_000)
    b_200k = resolve_grounding_budget(16, 7500, context_window=200_000)
    b_1m = resolve_grounding_budget(16, 7500, context_window=1_000_000)

    assert (b_default.max_chunks, b_default.max_chars) == (16, 7500)
    assert b_32k.max_chars < b_64k.max_chars < b_128k.max_chars < b_200k.max_chars < b_1m.max_chars
    assert b_32k.max_chunks < b_64k.max_chunks < b_128k.max_chunks < b_200k.max_chunks < b_1m.max_chunks
    assert 12_000 <= b_32k.max_chars <= 16_000
    assert 48_000 <= b_128k.max_chars <= 72_000
    assert 100_000 <= b_1m.max_chars <= 120_000


def test_p05_render_prompt_context_reclaims_unused_22_percent_conversation_quota() -> None:
    # 10 chunks * 700 chars = 7,000 chars. Previously 7500 * 0.78 = 5,850 would truncate around chunk 8.
    chunks = [
        GroundedChunk(
            source_id="s1",
            filename="讲义.pdf",
            locator_label=f"第 {i} 页",
            text=f"CHUNK_{i}_" + ("数据库原理与索引结构" * 68),
        )
        for i in range(1, 11)
    ]
    bundle_no_conv = CourseEvidenceBundle(
        notebook_id="nb1",
        notebook_title="数据库",
        effective_difficulty="default",
        flashcard_daily_new_limit=20,
        source_ids=["s1"],
        source_filenames=["讲义.pdf"],
        conversation_ids=[],
        chunks=chunks,
        conversation_excerpts=[],
        has_past_exam_hint=False,
        past_exam_excerpt="",
    )
    rendered_no_conv = bundle_no_conv.render_prompt_context(max_chars=7500)
    # Without conversation excerpts, budget is NOT capped at 5850!
    assert len(rendered_no_conv) > 6800
    assert "CHUNK_10_" in rendered_no_conv

    bundle_with_conv = CourseEvidenceBundle(
        notebook_id="nb1",
        notebook_title="数据库",
        effective_difficulty="default",
        flashcard_daily_new_limit=20,
        source_ids=["s1"],
        source_filenames=["讲义.pdf"],
        conversation_ids=["c1"],
        chunks=chunks,
        conversation_excerpts=[
            GroundedConversationExcerpt(
                conversation_id="c1",
                title="期中答疑",
                role="user",
                content="请重点总结第三章范式分解与无损连接判断。" * 12,
            )
        ],
        has_past_exam_hint=False,
        past_exam_excerpt="",
    )
    rendered_with_conv = bundle_with_conv.render_prompt_context(max_chars=7500)
    assert "期中答疑" in rendered_with_conv
    assert len(rendered_with_conv) <= 7520


def test_p05_small_exam_plus_large_answer_pdf_full_on_128k_and_anchor_paired_on_32k(tmp_path: Path) -> None:
    store, nb_id = _make_store_and_notebook(tmp_path)

    # Small exam PDF: ~3,000 chars split into 8 chunks (questions 25..32) — previously dropped by len<=6 rule!
    exam_chunks = []
    for idx in range(8):
        qno = 25 + idx
        txt = (
            f"{qno}. 第{qno}题（选择题）：设关系模式 R(A,B,C,D)，函数依赖集 F={{A->B, B->C}}，"
            f"关于第{qno}题候选码与范式等级的判断，下列哪项正确？\n"
            "A. 属于第一范式但不属于第二范式  B. 属于第二范式但不属于第三范式\n"
            "C. 属于第三范式但不属于BCNF      D. 属于BCNF\n"
            + ("考查要点：范式分解与闭包求解。" * 6)
        )
        exam_chunks.append((idx + 1, txt, {"kind": "pdf", "page": idx + 1}))

    # Large answer PDF: ~40,000 chars split into 55 chunks (questions 1..55, ~730 chars each)
    answer_chunks = []
    for qno in range(1, 56):
        txt = (
            f"第{qno}题 【参考答案】B\n"
            f"【详细解析】第{qno}题解析说明：由函数依赖传递性推导可知该关系模式存在非主属性对码的传递依赖，"
            + (f"步骤{qno}详细演算与评分标准补充说明。" * 34)
        )
        answer_chunks.append((qno, txt, {"kind": "pdf", "page": qno}))

    _seed_source_with_chunks(
        store, nb_id, source_id="src-exam", filename="2025期末训练卷.pdf", kind="pdf", chunks=exam_chunks
    )
    _seed_source_with_chunks(
        store, nb_id, source_id="src-ans", filename="2025习题详细解析答案.pdf", kind="pdf", chunks=answer_chunks
    )

    with store.transaction(write=False) as conn:
        # 1) 128K model: BOTH files completely included, zero truncation, exam fully in chunks!
        bundle_128k = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-exam", "src-ans"],
            max_chunks=16,
            max_chars=7500,
            context_window=128_000,
            follow_source=True,
        )
        assert bundle_128k.truncated is False
        assert bundle_128k.included_chunks == 8 + 55
        assert bundle_128k.included_chars == bundle_128k.total_available_chars
        assert bundle_128k.past_exam_fully_in_chunks is True
        assert all(not item["truncated"] and item["coverage_ratio"] == 1.0 for item in bundle_128k.per_source_coverage)

        # 2) 32K small model overflow: small exam (8 chunks) 100% preserved, large answer PDF paired to Q25..32!
        bundle_32k = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-exam", "src-ans"],
            max_chunks=16,
            max_chars=7500,
            context_window=32_768,
            follow_source=True,
        )
        assert bundle_32k.truncated is True
        assert bundle_32k.pairing_note != ""
        cov_by_id = {item["source_id"]: item for item in bundle_32k.per_source_coverage}
        assert cov_by_id["src-exam"]["truncated"] is False
        assert cov_by_id["src-exam"]["included_chunks"] == 8
        assert cov_by_id["src-exam"]["coverage_ratio"] == 1.0
        assert cov_by_id["src-ans"]["truncated"] is True
        assert 0.0 < cov_by_id["src-ans"]["coverage_ratio"] < 1.0

        # Verify paired answer chunks hit questions 25..32 contiguously rather than blind stride from Q1/Q55
        ans_texts = [c.text for c in bundle_32k.chunks if c.source_id == "src-ans"]
        assert any("第25题 【参考答案】" in t for t in ans_texts)
        assert any("第30题 【参考答案】" in t for t in ans_texts)
        assert any("第32题 【参考答案】" in t for t in ans_texts)
        # Neighbor context chunk (Q24 or Q33) prevents cross-page splits
        assert any("第24题 【参考答案】" in t or "第33题 【参考答案】" in t for t in ans_texts)
        # Early unrelated chunk Q1 should NOT crowd out the matched range
        assert not any("第1题 【参考答案】" in t for t in ans_texts)


# ---------------------------------------------------------------------------
# P1: Auto quiz mode (follow_source, multi-batch has_more, dedup, max_total_count cap)
# ---------------------------------------------------------------------------


def test_p1_quiz_request_validation_auto_vs_fixed() -> None:
    req_auto = QuizCreateRequest(mode="instant", count_mode="auto", counts={})
    assert req_auto.count_mode == "auto"
    assert req_auto.max_total_count == 60

    with pytest.raises(ValidationError):
        QuizCreateRequest(mode="instant", count_mode="fixed", counts={})


def test_p1_auto_quiz_multi_batch_has_more_dedup_and_max_cap(tmp_path: Path) -> None:
    store, nb_id = _make_store_and_notebook(tmp_path)
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-paper",
        filename="计算机网络原卷.pdf",
        kind="pdf",
        chunks=[(1, "1. TCP 三次握手 2. 子网掩码划分 3. HTTP/2 多路复用" * 20, {"kind": "pdf", "page": 1})],
    )
    target = _fake_runtime_target(context_window=128_000)
    batch_no = 0
    seen_schemas: list[dict[str, Any]] = []

    async def fake_auto_llm(_target, *, json_schema=None, **kwargs):
        nonlocal batch_no
        batch_no += 1
        if json_schema:
            seen_schemas.append(json_schema)
        if batch_no == 1:
            qs = [_make_mcq(i, prefix="网络原卷") for i in range(1, 19)]
            return ForgeLLMResult(
                text=json.dumps({"title": "计算机网络原卷（18题）", "has_more": True, "questions": qs}, ensure_ascii=False),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-reasoner",
            )
        # Batch 2 includes 2 duplicate stems (17, 18) + 10 new questions (19..28) -> total 28 unique!
        qs = [_make_mcq(i, prefix="网络原卷") for i in range(17, 29)]
        return ForgeLLMResult(
            text=json.dumps({"title": "计算机网络原卷（12题）", "has_more": False, "questions": qs}, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-reasoner",
        )

    with (
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=target),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_auto_llm),
    ):
        session = asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(
                    mode="instant",
                    count_mode="auto",
                    auto_strategy="follow_source",
                    counts={},
                    max_total_count=60,
                ),
            )
        )
    assert batch_no == 2
    assert "has_more" in seen_schemas[0]["properties"]
    assert session.total_count == 28
    assert len(session.questions) == 28
    assert session.title == "计算机网络原卷"
    assert session.config["count_mode"] == "auto"
    assert session.config["actual_counts"] == {"single_choice": 28}
    assert isinstance(session.config.get("evidence_coverage"), dict)

    # Verify max_total_count safety ceiling stops runaway has_more=True loops
    cap_calls = 0

    async def fake_runaway_llm(_target, **kwargs):
        nonlocal cap_calls
        cap_calls += 1
        start = (cap_calls - 1) * 10 + 1
        qs = [_make_mcq(i, prefix="超长题库") for i in range(start, start + 10)]
        return ForgeLLMResult(
            text=json.dumps({"title": "超长题库", "has_more": True, "questions": qs}, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-reasoner",
        )

    with (
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=target),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_runaway_llm),
    ):
        capped_session = asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(
                    mode="instant",
                    count_mode="auto",
                    counts={},
                    max_total_count=15,
                ),
            )
        )
    assert cap_calls == 2
    assert capped_session.total_count == 15
    assert len(capped_session.questions) == 15


def test_p1_forge_job_manager_auto_quiz_title_and_result_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))

    from backend.workspace.db import WorkspaceManager
    from backend.workspace.forge.models import ForgeJobCreateRequest

    mgr = WorkspaceManager()
    with mgr.lease() as store:
        nb_id = "nb-job-107"
        now = utc_now()
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) VALUES (?, ?, '', 0, ?, ?)",
                (nb_id, "离散数学", now, now),
            )
        _seed_source_with_chunks(
            store,
            nb_id,
            source_id="src-dm",
            filename="离散数学训练卷.pdf",
            kind="pdf",
            chunks=[(1, "1. 命题逻辑等价式\n2. 关系闭包\n" + ("图论与树" * 50), {"kind": "pdf", "page": 1})],
        )

    target = _fake_runtime_target(context_window=128_000)

    async def fake_job_llm(_target, **kwargs):
        qs = [_make_mcq(i, prefix="离散原卷") for i in range(1, 13)]
        return ForgeLLMResult(
            text=json.dumps({"title": "离散数学原卷（12题）", "has_more": False, "questions": qs}, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-reasoner",
        )

    async def _run() -> None:
        jm = forge_jobs_mod.ForgeJobManager()
        with (
            patch.object(forge_jobs_mod, "resolve_forge_provider_runtime", return_value=target),
            patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=target),
            patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_job_llm),
        ):
            job = jm.start_job(
                mgr,
                nb_id,
                ForgeJobCreateRequest(
                    kind="quiz",
                    title="",
                    payload={"mode": "instant", "count_mode": "auto", "auto_strategy": "follow_source", "counts": {}},
                ),
            )
            assert "跟随参考资料" in job.title
            task = jm._tasks[job.id]
            await task
            done = jm.get_job(nb_id, job.id)
            assert done.state == "completed"
            assert done.result_count == 12
            assert done.result_title == "离散数学原卷"
            assert "实际 12 题" in done.stage_label
            assert isinstance(done.evidence_coverage, dict)

    asyncio.run(_run())
    mgr.close()


# ---------------------------------------------------------------------------
# Coverage API (0 LLM calls, zero disk path leak) & Cloud Personal/Strict routing
# ---------------------------------------------------------------------------


def test_evidence_coverage_api_and_personal_route_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))

    write_headers = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_resp = client.post(
            "/api/v1/notebooks",
            json={"title": "数据结构"},
            headers=write_headers,
        )
        assert nb_resp.status_code in (200, 201), nb_resp.text
        nb_id = nb_resp.json()["id"]

        # Seed two sources directly into the isolated workspace store
        with app.state.workspace.lease() as store:
            _seed_source_with_chunks(
                store,
                nb_id,
                source_id="src-s1",
                filename="数据结构小测.pdf",
                kind="pdf",
                chunks=[(1, "1. 二叉树遍历\n2. 堆排序复杂度\n" + ("考点说明" * 100), {"kind": "pdf", "page": 1})],
            )
            _seed_source_with_chunks(
                store,
                nb_id,
                source_id="src-s2",
                filename="数据结构解析答案.pdf",
                kind="pdf",
                chunks=[(i, f"第{i}题 【参考答案】A 【解析】" + ("详细解答过程" * 120), {"kind": "pdf", "page": i}) for i in range(1, 35)],
            )

        # Should succeed with 0 LLM calls even without any configured provider (graceful default fallback)
        resp = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/evidence-coverage",
            json={
                "tool_kind": "quiz",
                "source_ids": ["src-s1", "src-s2"],
                "follow_source": True,
            },
            headers=write_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["source_count"] == 2
        assert body["estimated_evidence_tokens"] > 0
        assert body["model_context_window"] is None
        assert body["model_warning"]
        assert body["total_available_chars"] > 20_000
        assert body["truncated"] is True
        assert body["pairing_active"] is True
        raw_json = json.dumps(body, ensure_ascii=False)
        # Ensure zero disk path / storage_key leakage
        assert str(tmp_path) not in raw_json
        assert "storage_key" not in raw_json
        assert "originals" not in raw_json

        import importlib
        module = importlib.import_module("backend.workspace.forge.router")
        monkeypatch.setattr(module, "resolve_forge_provider_runtime", lambda *args, **kwargs: _fake_runtime_target())
        estimated = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/evidence-coverage",
            json={"tool_kind": "quiz", "source_ids": ["src-s1"]}, headers=write_headers,
        ).json()
        assert estimated["model_context_window"] == 128_000
        assert estimated["estimated_evidence_tokens"] > 0 and not estimated["model_warning"]

    # Cloud route allowlist: allowed in personal mode, denied in strict mode
    assert permitted("POST", "/api/v1/notebooks/nb_123/forge/evidence-coverage", personal=True) is True
    assert permitted("POST", "/api/v1/notebooks/nb_123/forge/evidence-coverage", personal=False) is False


# ---------------------------------------------------------------------------
# Audit Rework Regressions (P1-1..P1-5, P2-1..P2-3) & Quiz "我不会" (give_up)
# ---------------------------------------------------------------------------


def test_p1_1_evidence_coverage_and_collect_reject_over_200_source_ids_with_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))

    write_headers = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "边界测试"}, headers=write_headers).json()["id"]
        resp = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/evidence-coverage",
            json={"tool_kind": "quiz", "source_ids": [f"s_{i}" for i in range(250)]},
            headers=write_headers,
        )
        assert resp.status_code == 422

        # Even with free generation enabled, invalid IDs cannot silently become an empty selection.
        with app.state.workspace.lease() as store:
            with store.transaction(write=False) as conn:
                from backend.workspace.common import WorkspaceError

                with pytest.raises(WorkspaceError) as exc:
                    collect_course_evidence(
                        conn, nb_id, source_ids=[f"s_{i}" for i in range(5000)], allow_empty_evidence=True,
                    )
                assert exc.value.status == 422


def test_p1_2_redos_anchor_and_title_regex_linear_on_20k_spaces() -> None:
    import time
    from backend.workspace.forge.grounding import _QUESTION_ANCHOR_LINE_RE

    t0 = time.perf_counter()
    matches = list(_QUESTION_ANCHOR_LINE_RE.finditer("\n" + " " * 20_000 + "X"))
    dt_anchor_ms = (time.perf_counter() - t0) * 1000.0
    assert matches == []
    assert dt_anchor_ms < 20.0

    t1 = time.perf_counter()
    cleaned = reconcile_generated_title_count("a" + " " * 20_000 + "b", unit="题")
    dt_title_ms = (time.perf_counter() - t1) * 1000.0
    assert cleaned.startswith("a")
    assert dt_title_ms < 20.0


def test_p1_3_precomputed_budget_no_double_inflation_and_8k_small_model_fits(tmp_path: Path) -> None:
    from backend.workspace.forge.execution_plan import build_execution_plan
    from backend.workspace.forge.grounding import resolve_target_grounding_budget

    store, nb_id = _make_store_and_notebook(tmp_path, title="编译原理")
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-big",
        filename="编译原理教材.pdf",
        kind="pdf",
        chunks=[
            (i, f"第 {i} 节 词法分析、语法分析 LR(1) 与代码优化。" + ("详细推导与状态机转换。" * 60), {"kind": "pdf", "page": i})
            for i in range(1, 90)
        ],
    )

    # 1) interactive_html (128K): precomputed budget (72, 36000) must NOT inflate to (108, 54000)
    target_128k = _fake_runtime_target(preset_id="deepseek", model_id="deepseek-reasoner", context_window=128_000)
    html_budget = resolve_target_grounding_budget(target_128k, 10, 5000)
    assert (html_budget.max_chunks, html_budget.max_chars) == (72, 36_000)
    with store.transaction(write=False) as conn:
        bundle_html = collect_course_evidence(conn, nb_id, source_ids=["src-big"], budget=html_budget)
    assert bundle_html.budget_chars == html_budget.max_chars == 36_000
    assert bundle_html.budget_chunks == html_budget.max_chunks == 72
    assert bundle_html.included_chars <= html_budget.max_chars

    # 2) 32K custom model with max_output_tokens=16384 preserves exact safe_char_cap (10321)
    custom_32k_budget = resolve_grounding_budget(
        16, 7500, context_window=32_768, max_output_tokens=16_384, follow_source=True
    )
    assert custom_32k_budget.max_chars == 10_321
    with store.transaction(write=False) as conn:
        bundle_32k = collect_course_evidence(conn, nb_id, source_ids=["src-big"], budget=custom_32k_budget)
    assert bundle_32k.budget_chars == custom_32k_budget.max_chars == 10_321
    assert bundle_32k.included_chars <= 10_321

    # 3) 8K local Ollama model must NOT overflow build_execution_plan (no 422 forge_context_budget_exceeded)
    target_8k = _fake_runtime_target(preset_id="ollama", model_id="qwen2.5:7b", context_window=8_192)
    ollama_8k_budget = resolve_target_grounding_budget(target_8k, 16, 7500)
    assert ollama_8k_budget.max_chars < 3500
    with store.transaction(write=False) as conn:
        bundle_8k = collect_course_evidence(conn, nb_id, source_ids=["src-big"], budget=ollama_8k_budget)
    rendered_8k = bundle_8k.render_prompt_context(max_chars=ollama_8k_budget.max_chars)
    plan = build_execution_plan(
        task_profile="batched_list",
        provider_kind=target_8k.kind,
        cfg=target_8k.cfg,
        model_id=target_8k.model_id,
        system_instructions="你是出题专家，请输出合法 JSON 题目。",
        user_prompt=rendered_8k,
        enforce_fit=True,
    )
    assert plan.fits_single_unit is True


def test_p1_4_multi_short_docs_honest_budget_and_truncation(tmp_path: Path) -> None:
    from backend.workspace.forge.grounding import resolve_target_grounding_budget

    store, nb_id = _make_store_and_notebook(tmp_path, title="多短卷课程")
    for idx in range(1, 5):
        _seed_source_with_chunks(
            store,
            nb_id,
            source_id=f"short-{idx}",
            filename=f"短练习卷{idx}.pdf",
            kind="pdf",
            chunks=[
                (c, f"卷{idx} 第{c}题：" + ("关系代数与范式分解核心训练题干内容。" * 45), {"kind": "pdf", "page": c})
                for c in range(1, 10)
            ],
        )

    target_32k = _fake_runtime_target(preset_id="ollama", model_id="qwen2.5:7b", context_window=32_768)
    budget_32k = resolve_target_grounding_budget(target_32k, 16, 7500)
    assert budget_32k.max_chars == 14_000
    with store.transaction(write=False) as conn:
        bundle = collect_course_evidence(
            conn,
            nb_id,
            source_ids=[f"short-{i}" for i in range(1, 5)],
            budget=budget_32k,
        )
    assert bundle.total_available_chars > 25_000
    assert bundle.truncated is True
    assert bundle.included_chars <= budget_32k.max_chars
    assert any(item["truncated"] for item in bundle.per_source_coverage)


def test_p1_5_qimo_answer_no_double_excerpt_and_math_textbook_no_false_pairing(tmp_path: Path) -> None:
    from backend.workspace.forge.grounding import resolve_target_grounding_budget

    store, nb_id = _make_store_and_notebook(tmp_path, title="高等数学")
    target_32k = _fake_runtime_target(preset_id="ollama", model_id="qwen2.5:7b", context_window=32_768)
    budget_32k = resolve_target_grounding_budget(target_32k, 16, 7500, follow_source=True)

    # Case A: Both filenames contain "期末" — answer PDF must NOT pollute exam_source_ids or cause small exam double-copy
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="qimo-exam",
        filename="2025期末原卷.pdf",
        kind="pdf",
        chunks=[
            (i, f"{i}. 第{i}题（每题5分）：求函数极限与导数。" + ("原卷题干说明。" * 25), {"kind": "pdf", "page": i})
            for i in range(1, 7)
        ],
    )
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="qimo-ans",
        filename="2025期末解析答案.pdf",
        kind="pdf",
        chunks=[
            (i, f"第{i}题 【参考答案】A 【详细解析】" + ("洛必达法则与泰勒展开推导。" * 50), {"kind": "pdf", "page": i})
            for i in range(1, 51)
        ],
    )
    with store.transaction(write=False) as conn:
        b_pair = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["qimo-exam", "qimo-ans"],
            budget=budget_32k,
            follow_source=True,
        )
    assert b_pair.has_past_exam_hint is True
    assert b_pair.past_exam_fully_in_chunks is True
    assert b_pair.past_exam_excerpt == ""
    assert b_pair.pairing_note != ""

    # Case B: Normal 50-page math textbook containing "例1 ... 解：..." + short outline must NOT false-trigger pairing
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="outline-short",
        filename="高数复习提纲.md",
        kind="markdown",
        chunks=[(1, "1. 极限与连续\n2. 一元微积分\n3. 级数与微分方程", {"kind": "text", "line_start": 1})],
    )
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="math-book",
        filename="高等数学讲义.pdf",
        kind="pdf",
        chunks=[
            (
                i,
                f"第{i}页 高等数学核心定理。\n例{i} 计算极限。\n解：应用等价无穷小代换可得结果。\n" + ("严谨数学推导过程。" * 55),
                {"kind": "pdf", "page": i},
            )
            for i in range(1, 51)
        ],
    )
    with store.transaction(write=False) as conn:
        b_book = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["outline-short", "math-book"],
            budget=resolve_target_grounding_budget(target_32k, 16, 7500),
        )
    assert b_book.pairing_note == ""
    book_pages = [c.locator_label for c in b_book.chunks if c.source_id == "math-book"]
    # Stratified/stride coverage must still reach later chapters (page > 30), not get trapped at pages 1..20!
    assert any(int(p.replace("第 ", "").replace(" 页", "")) > 30 for p in book_pages)


def test_p2_1_auto_quiz_drip_feed_bounded_by_max_batches_and_p2_3_empty_auto_blueprint(tmp_path: Path) -> None:
    from backend.workspace.forge.blueprint_service import build_fallback_quiz_blueprint, render_blueprint_prompt_block

    store, nb_id = _make_store_and_notebook(tmp_path, title="计算机组成原理")
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-co",
        filename="计组训练卷.pdf",
        kind="pdf",
        chunks=[(1, "1. Cache 组相联映射 2. 流水线数据冒险 3. IEEE754 浮点数" * 20, {"kind": "pdf", "page": 1})],
    )
    target = _fake_runtime_target(context_window=128_000)

    # P2-3: empty auto fallback blueprint renders empty string instead of contradictory "总分 0 分" prompt block
    with store.transaction(write=False) as conn:
        b = collect_course_evidence(conn, nb_id, source_ids=["src-co"])
    empty_bp = build_fallback_quiz_blueprint("计组自动测验", {}, b, count_mode="auto", max_total_count=60)
    assert "自动题量模式" in empty_bp.notes
    assert render_blueprint_prompt_block(empty_bp) == ""

    # P2-1: drip-feed mock (1 new question + has_more=True per call) bounded by max_batches (=7 for max_total=60, batch=20)
    drip_calls = 0

    async def fake_drip_llm(_target, **kwargs):
        nonlocal drip_calls
        drip_calls += 1
        return ForgeLLMResult(
            text=json.dumps(
                {"title": "计组滴水测验", "has_more": True, "questions": [_make_mcq(drip_calls, prefix="计组")]},
                ensure_ascii=False,
            ),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-reasoner",
        )

    with (
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=target),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_drip_llm),
    ):
        session = asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(mode="instant", count_mode="auto", counts={}, max_total_count=60),
            )
        )
    assert drip_calls == 7
    assert session.total_count == 7


def test_quiz_give_up_single_choice_and_short_answer_zero_llm_mistake_and_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))

    write_headers = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "操作系统"}, headers=write_headers).json()["id"]
        now = utc_now()
        questions = [
            {
                "index": 0,
                "type": "single_choice",
                "stem": "下列哪种页面置换算法可能产生 Belady 异常？",
                "options": ["A. FIFO", "B. LRU", "C. OPT", "D. LFU"],
                "answer": "A",
                "explanation": "FIFO 不具备栈性质，增加物理页框数反而可能增加缺页率。",
                "knowledge_point": "页面置换",
                "source_citation": "OS.pdf",
                "hint": "考虑是否满足栈属性。",
            },
            {
                "index": 1,
                "type": "short_answer",
                "stem": "简述产生死锁的四个必要条件。",
                "options": [],
                "answer": "互斥、占有且等待、不可剥夺、循环等待。",
                "explanation": "四个条件同时满足才可能发生死锁，破坏任一条件即可预防死锁。",
                "knowledge_point": "死锁必要条件",
                "source_citation": "OS.pdf",
                "hint": "",
            },
        ]
        instant_sid = "quiz-giveup-instant"
        mock_sid = "quiz-giveup-mock"
        with app.state.workspace.lease() as store:
            with store.transaction(write=True) as conn:
                for sid, mode_val, qs in (
                    (instant_sid, "instant", questions),
                    (mock_sid, "mock", [questions[0]]),
                ):
                    conn.execute(
                        """
                        INSERT INTO forge_quiz_sessions (
                            id, notebook_id, title, mode, difficulty, generation_mode,
                            config_json, questions_json, answers_json,
                            score, total_count, correct_count, status, source_ids_json,
                            created_at, updated_at, completed_at
                        ) VALUES (?, ?, ?, ?, 'L2', 'llm', '{}', ?, '{}', NULL, ?, 0, 'in_progress', '[]', ?, ?, NULL)
                        """,
                        (sid, nb_id, f"OS测验-{mode_val}", mode_val, json.dumps(qs, ensure_ascii=False), len(qs), now, now),
                    )

        # Ensure ZERO LLM calls happen on give_up for any question type (including short_answer!)
        with patch.object(
            llm_bridge, "call_forge_llm_with_runtime", side_effect=AssertionError("LLM must never be called on give_up")
        ):
            # 1) Single-choice give_up -> instant wrong, answer & explanation shown, auto-recorded in mistake book
            r0 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/quizzes/{instant_sid}/answer",
                json={"question_index": 0, "user_answer": None, "give_up": True},
                headers=write_headers,
            )
            assert r0.status_code == 200, r0.text
            g0 = r0.json()
            assert g0["is_correct"] is False
            assert g0["expected_answer"] == "A"
            assert "FIFO" in g0["explanation"]
            assert g0["mistake_recorded"] is True
            assert g0["session"]["answers"]["0"]["give_up"] is True
            assert g0["session"]["answers"]["0"]["user_answer"] is None

            # 2) Short-answer give_up -> instant wrong with 0 LLM calls, no pending_short required, returns reference answer
            r1 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/quizzes/{instant_sid}/answer",
                json={"question_index": 1, "give_up": True},
                headers=write_headers,
            )
            assert r1.status_code == 200, r1.text
            g1 = r1.json()
            assert g1["is_correct"] is False
            assert "循环等待" in g1["expected_answer"]
            assert "四个条件" in g1["explanation"]
            assert g1["mistake_recorded"] is True
            assert g1["session"]["status"] == "completed"
            assert g1["session"]["correct_count"] == 0
            assert g1["session"]["answers"]["1"]["give_up"] is True

            # 3) Idempotency: repeat give_up on already-graded question must NOT double-count mistakes
            r0_dup = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/quizzes/{instant_sid}/answer",
                json={"question_index": 0, "give_up": True},
                headers=write_headers,
            )
            assert r0_dup.status_code == 200
            assert r0_dup.json()["mistake_recorded"] is False

            # 4) Active mock quiz rejects give_up with 409
            r_mock = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/quizzes/{mock_sid}/answer",
                json={"question_index": 0, "give_up": True},
                headers=write_headers,
            )
            assert r_mock.status_code == 409

        mistakes = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()
        assert len(mistakes) == 2
        assert all(m["wrong_count"] == 1 for m in mistakes)


@pytest.mark.parametrize(("limit", "hint"), [(10, "migration rollback approval"), (30, "migration 第9章")])
def test_topic_evidence_keeps_complementary_pages_before_reading_order(tmp_path: Path, limit: int, hint: str) -> None:
    store, nb_id = _make_store_and_notebook(tmp_path)
    for sid in ("alpha", "beta"):
        chunks = []
        for page in range(1, 25):
            topic = {23: "rollback", 24: "rollback approval"}.get(page, "")
            text = f"migration {topic} {sid} p{page} " + "背景" * 210
            chunks.append((page, text, {"kind": "pdf", "page": page}))
        _seed_source_with_chunks(store, nb_id, source_id=sid, filename=f"{sid}.pdf", kind="pdf", chunks=chunks)
        if "第9章" in hint:
            outline = [{"title": "第9章 故障处理", "chunk_start": 23, "chunk_end": 24}]
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO source_outlines (source_id, notebook_id, source_version, index_version, "
                    "outline_json, updated_at, toc_source) VALUES (?, ?, 1, 1, ?, ?, 'pdf_bookmarks')",
                    (sid, nb_id, json.dumps(outline), utc_now()),
                )
    with store.transaction() as conn:
        bundle = collect_course_evidence(
            conn, nb_id, source_ids=["alpha", "beta"], conversation_ids=[],
            query_hint=hint, max_chunks=limit * 2, max_chars=2600,
        )
    assert len(bundle.render_prompt_context()) <= 2600
    for sid in ("alpha", "beta"):
        selected = [c for c in bundle.chunks if c.source_id == sid and "rollback" in c.text]
        assert [c.locator_label for c in selected] == ["第 23 页", "第 24 页"]
        assert all(f"{sid} p{page} " in c.text for page, c in enumerate(selected, 23))


def test_semantic_head_survives_repeated_lexical_matches_within_existing_limit() -> None:
    from backend.workspace.forge.grounding import _select_source_chunks

    rows = [
        {"id": str(i), "ordinal": i, "locator_json": "{}", "text": "课堂练习" * 25 + " 操作记录"}
        for i in range(1, 13)
    ]
    rows[-1]["text"] = "系统重启后重放已提交的事务。"
    scores = {row["id"]: 0.41 for row in rows}
    scores["12"] = 0.62
    selected = _select_source_chunks(
        rows, limit=4, query_hint="怎样补写操作记录", semantic_scores=scores, prioritize=True,
    )
    assert len({row["id"] for row in selected}) == len(selected) == 4
    assert selected[0] is rows[0]
    assert rows[-1] in selected
    assert _select_source_chunks(
        rows, limit=4, query_hint="怎样补写操作记录", prioritize=True,
    ) == rows[:4]


@pytest.mark.parametrize("limit", [6, 32])
def test_chapter_clause_coverage_precedes_chunk_and_character_limits(tmp_path: Path, limit: int) -> None:
    store, nb_id = _make_store_and_notebook(tmp_path)
    hint = "核对到货日期和数量，并注明保管期限"
    chunks = [
        (i, ("保管期限为三个月" if i == 20 else "到货日期和数量核对，到货日期和数量确认")
         + "交接记录" * 120, {"kind": "parsed", "page": i})
        for i in range(1, 21)
    ]
    _seed_source_with_chunks(store, nb_id, source_id="manual", filename="仓库.pdf", kind="pdf", chunks=chunks)
    with store.transaction() as conn:
        def render(coverage_hint: str) -> str:
            return collect_course_evidence(
                conn, nb_id, source_ids=["manual"], conversation_ids=[], query_hint=hint,
                coverage_hint=coverage_hint, max_chunks=limit, max_chars=1600,
            ).render_prompt_context()

        assert "保管期限为三个月" not in render("")
        text = render(hint)
        assert len(text) <= 1600
        assert "到货日期和数量" in text
        assert "仓库.pdf (第 20 页)" in text and "保管期限为三个月" in text


@pytest.mark.parametrize("mode,auto,model", [
    ("instant", False, "mock-fixed"), ("mock", False, "mock-exam"), ("instant", True, "mock-auto"),
])
def test_quiz_citations_only_from_rendered_sources(tmp_path, monkeypatch, mode, auto, model):
    store, nb = _make_store_and_notebook(tmp_path)
    for sid, name in [("a", "讲义.pdf"), ("b", "重名.pdf"), ("c", "重名.pdf"),
                      ("d", "未选.pdf"), ("e", "风格.pdf"), ("f", "未送.pdf")]:
        _seed_source_with_chunks(store, nb, source_id=sid, filename=name, kind="pdf",
                                 chunks=[(1, "正文" + sid, {"kind": "pdf", "page": 7})])
    real_collect = quiz_service.collect_course_evidence

    def collect(conn, notebook, **kwargs):
        from dataclasses import replace
        original = real_collect(conn, notebook, **kwargs)
        return replace(original, chunks=[c for c in original.chunks if c.source_id in ("a", "b")],
                       has_past_exam_hint=True, past_exam_fully_in_chunks=False,
                       past_exam_excerpt="[风格.pdf 第 7 页] 风格样例")

    refs = ["虚构.pdf", "讲义.pdf", "未选.pdf", "重名.pdf", "风格.pdf", "讲义.pdf · P7",
            "讲义.pdf 第8页", "未送.pdf", "", "来源：讲义 第7页", "虚构.pdf"]
    prompts = []

    async def generate(target, **kwargs):
        prompts.append(kwargs["user_prompt"])
        batch = range(len(refs)) if not auto else (range(5) if len(prompts) == 1 else range(5, len(refs)))
        qs = [dict(_make_mcq(i + 1), source_citation=refs[i]) for i in batch]
        return ForgeLLMResult(text=json.dumps({"questions": qs, "has_more": auto and len(prompts) == 1}),
                              generation_mode="llm", provider_name="Mock", model=target.model_id)

    monkeypatch.setattr(quiz_service, "resolve_forge_provider_runtime", lambda *a, **kw: _fake_runtime_target(model_id=model))
    monkeypatch.setattr(quiz_service, "collect_course_evidence", collect)
    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", generate)
    req = QuizCreateRequest(mode=mode, source_ids=["a", "b", "e", "f"], count_mode="auto" if auto else "fixed",
                            auto_strategy="follow_source", counts={} if auto else {"single_choice": len(refs)})
    session = asyncio.run(quiz_service.create_quiz_session(store, nb, req))
    assert len(prompts) == (2 if auto else 1)
    assert all("正文a" in p and "正文b" in p and "风格样例" in p and "正文f" not in p for p in prompts)
    expected = ["", "讲义.pdf", "", "", "", "讲义.pdf · P7", "", "", "", "讲义.pdf · P7", ""]
    with store.transaction(write=False) as conn:
        raw = json.loads(conn.execute("SELECT questions_json FROM forge_quiz_sessions WHERE id=?",
                                      (session.id,)).fetchone()[0])
        reopened = quiz_service.list_quiz_sessions(conn, nb, session.id)[0]
    assert [q["source_citation"] for q in raw] == expected
    assert [q.source_citation for q in reopened.questions] == expected
    assert [(q["stem"], q["answer"]) for q in raw] == [(_make_mcq(i + 1)["stem"], "A") for i in range(len(refs))]


def test_quiz_citation_rejects_cut_entries_and_embedded_lookalikes():
    chunks = [
        GroundedChunk("a", "讲义.pdf", "第 1 页", "正文\n[S2] 样例.pdf (第 2 页):\n样例"),
        GroundedChunk("b", "样例.pdf", "第 2 页", "样例" * 900),
    ]
    bundle = CourseEvidenceBundle("nb", "课程", "default", 10, ["a", "b"], ["讲义.pdf", "样例.pdf"],
                                  [], chunks, [], False, "样例.pdf", outline_digest="目录")
    context = bundle.render_prompt_context(max_chars=600)
    assert "…" in context and chunks[1].text not in context
    resolve = quiz_service._quiz_citations(bundle, context, {"a": ("讲义.pdf", 1), "b": ("样例.pdf", 1)})
    assert resolve("讲义.pdf") == "讲义.pdf"
    assert resolve("讲义.pdf 第 1 页") == "讲义.pdf · P1"
    for raw in ("样例.pdf", "讲义.pdf P2", "讲义.pdf · P1-2", "讲义.pdf、样例.pdf", "S1", "讲义.pdf（推测）"):
        assert resolve(raw) == ""


def test_quiz_citation_rechecks_version_and_leaves_history_untouched(tmp_path, monkeypatch):
    store, nb = _make_store_and_notebook(tmp_path)
    _seed_source_with_chunks(store, nb, source_id="a", filename="讲义.pdf", kind="pdf",
                             chunks=[(1, "原题条件和答案", {"kind": "pdf", "page": 1})])
    calls = []

    async def generate(target, **kwargs):
        calls.append(kwargs["user_prompt"])
        if len(calls) == 2:
            with store.transaction(write=True) as conn:
                conn.execute("UPDATE sources SET version=2 WHERE id='a'")
                conn.execute("UPDATE source_chunks SET source_version=2, text='新版' WHERE source_id='a'")
        return ForgeLLMResult(text=json.dumps({"questions": [dict(_make_mcq(1), source_citation="讲义.pdf")]}),
                              generation_mode="llm", provider_name="Mock", model=target.model_id)

    monkeypatch.setattr(quiz_service, "resolve_forge_provider_runtime", lambda *a, **kw: _fake_runtime_target())
    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", generate)
    req = QuizCreateRequest(counts={"single_choice": 1}, source_ids=["a"])
    first = asyncio.run(quiz_service.create_quiz_session(store, nb, req))
    assert first.questions[0].source_citation == "讲义.pdf"
    with store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_quiz_sessions SET questions_json=json_set(questions_json, "
                     "'$[0].source_citation','历史旧格式') WHERE id=?", (first.id,))
    second = asyncio.run(quiz_service.create_quiz_session(store, nb, req))
    assert len(calls) == 2 and all("原题条件和答案" in p for p in calls)
    assert second.questions[0].source_citation == "" and second.questions[0].answer == "A"
    with store.transaction(write=False) as conn:
        assert quiz_service.list_quiz_sessions(conn, nb, first.id)[0].questions[0].source_citation == "历史旧格式"


def test_quiz_short_names_need_a_page_separator():
    names = {"a": ("ap.pdf", 1), "b": ("ch.pdf", 1)}
    chunks = [GroundedChunk(s, name, f"第 {i} 页", "正文") for i, (s, (name, _)) in enumerate(names.items(), 1)]
    bundle = CourseEvidenceBundle("nb", "课程", "default", 10, list(names), ["ap.pdf", "ch.pdf"],
                                  [], chunks, [], False, "")
    resolve = quiz_service._quiz_citations(bundle, bundle.render_prompt_context(), names)
    assert [resolve(s) for s in ("app1", "chp2")] == ["", ""]
    assert resolve("ap P1") == resolve("ap.pdf · P1") == "ap.pdf · P1"
    assert resolve("ch|p.2") == "ch.pdf · P2"
    assert resolve("ap.pdf") == "ap.pdf"


@pytest.mark.parametrize("numbered", [True, False])
@pytest.mark.parametrize("filename", ["S1.pdf", "[s1].pdf"])
def test_citation_number_case_collision(numbered, filename):
    from backend.workspace.forge.evidence_citations import citation_resolver

    names = {"a": ("讲义.pdf", 1), "b": (filename, 1)}
    chunks = [GroundedChunk("a", "讲义.pdf", "第 3 页", "定义"),
              GroundedChunk("b", filename, "第 5 页", "证明")]
    bundle = CourseEvidenceBundle("nb", "课程", "default", 10, list(names), ["讲义.pdf", filename],
                                  [], chunks, [], False, "")
    context = bundle.render_prompt_context()
    resolve = citation_resolver(bundle, context, names, numbered=numbered)
    for raw in ("S1", "s1", "[S1]", "[s1]", "来源：s1"):
        assert resolve(raw) == ""
    assert resolve(filename) == filename
    assert resolve(filename + " P5") == filename + " · P5"
    assert resolve(filename + " P3") == ""
    for raw in ("S2", "[S2]"):
        assert resolve(raw) == (filename + " · P5" if numbered else "")
    assert resolve("s2") == resolve("[s2]") == ""
    cut = citation_resolver(bundle, context.split("[S2]")[0], names, numbered=numbered)
    assert cut(filename) == cut("s1") == cut("S1") == cut("[S2]") == ""
    duplicate = citation_resolver(bundle, context, {**names, "c": (filename.lower(), 1)}, numbered=numbered)
    assert duplicate(filename) == duplicate("S2") == ""


@pytest.mark.parametrize("changed", ["version=2", "index_status='failed'"])
def test_card_citations_are_checked_per_write_and_resume(tmp_path, monkeypatch, changed):
    from backend.workspace.forge import flashcard_service as fc

    store, nb = _make_store_and_notebook(tmp_path)
    for sid, name in [("a", "讲义.pdf"), ("b", "重名.pdf"), ("c", "重名.pdf"), ("x", "未选.pdf")]:
        _seed_source_with_chunks(store, nb, source_id=sid, filename=name, kind="pdf",
                                 chunks=[(1, "正文" + sid, {"kind": "pdf", "page": 7})])
    calls = []
    refs = ["讲义 第7页", "讲义.pdf", "重名.pdf", "未选.pdf", "虚构.pdf", "讲义 P9", "S999", "", "X" * 301]

    async def generate(target, **kwargs):
        prompt = kwargs["user_prompt"]
        calls.append(prompt)
        assert "正文x" not in prompt
        if len(calls) == 2:
            with store.transaction(write=True) as conn:
                conn.execute("UPDATE sources SET " + changed + " WHERE id='a'")
        cards = [dict(card_type="qa", front=f"第{len(calls)}批考点{i}", back="不变",
                      source_citation=ref) for i, ref in enumerate(refs)]
        return ForgeLLMResult(text=json.dumps({"cards": cards, "has_more": len(calls) == 1}),
                              generation_mode="llm", provider_name="Mock", model=target.model_id)

    monkeypatch.setattr(fc, "resolve_forge_provider_runtime", lambda *a, **kw: _fake_runtime_target())
    monkeypatch.setattr(fc, "call_forge_llm_with_runtime", generate)
    req = fc.FlashcardGenerateRequest(source_ids=["a", "b"], count_mode="auto")
    cards = asyncio.run(fc.generate_flashcards_batch(store, nb, req))
    assert [c.source_citation for c in cards] == ["讲义.pdf · P7", "讲义.pdf"] + [""] * 16
    assert all(c.back == "不变" for c in cards)
    resumed = asyncio.run(fc.generate_flashcards_batch(
        store, nb, fc.FlashcardGenerateRequest(source_ids=["b"], count=2),
        saved_fronts=frozenset([fc._card_front_digest(cards[0].front)])))
    assert len(calls) == 3 and "正文a" not in calls[-1]
    assert len(resumed) == 1 and resumed[0].source_citation == ""
    with store.transaction(write=True) as conn:
        manual = fc.create_flashcard(conn, nb, fc.FlashcardCreateRequest(
            card_type="qa", front="自编", back="原答案", source_citation="手写章节"))
        assert manual.source_citation == "手写章节"
        assert len(fc.get_flashcard_deck(conn, nb).cards) == 20


def test_fixed_card_numbered_references_do_not_cross_batches(tmp_path, monkeypatch):
    from backend.workspace.forge import flashcard_service as fc

    store, nb = _make_store_and_notebook(tmp_path)
    _seed_source_with_chunks(store, nb, source_id="a", filename="课件.pdf", kind="pdf",
                             chunks=[(1, "唯一正文", {"kind": "pdf", "page": 8})])
    prompts = []

    async def generate(target, **kwargs):
        prompts.append(kwargs["user_prompt"])
        refs = (["S1", "[S1]", "[S2]"] + [""] * 22) if len(prompts) == 1 else ["假.pdf"]
        cards = [dict(card_type="qa", front=f"假.pdf 第{len(prompts)}批问题{i}", back="答案",
                      source_citation=ref) for i, ref in enumerate(refs)]
        return ForgeLLMResult(text=json.dumps({"cards": cards}), generation_mode="llm",
                              provider_name="Mock", model=target.model_id)

    monkeypatch.setattr(fc, "resolve_forge_provider_runtime", lambda *a, **kw: _fake_runtime_target())
    monkeypatch.setattr(fc, "call_forge_llm_with_runtime", generate)
    cards = asyncio.run(fc.generate_flashcards_batch(store, nb, fc.FlashcardGenerateRequest(count=26)))
    assert len(prompts) == 2 and "假.pdf" in prompts[1]
    assert [c.source_citation for c in cards] == ["课件.pdf · P8"] * 2 + [""] * 24


def test_ppt_generated_references_and_manual_slide_isolation(tmp_path, monkeypatch):
    from backend.workspace.forge.ppt_exporter import export_presentation_markdown

    store, nb = _make_store_and_notebook(tmp_path)
    for sid, name in [("a", "讲义.pdf"), ("b", "未选.pdf")]:
        _seed_source_with_chunks(store, nb, source_id=sid, filename=name, kind="pdf",
                                 chunks=[(1, "正文" + sid, {"kind": "pdf", "page": 7})])
    calls = []

    async def generate(target, **kwargs):
        calls.append(kwargs["user_prompt"])
        if len(calls) == 3:
            with store.transaction(write=True) as conn:
                conn.execute("UPDATE sources SET version=2 WHERE id='a'")
        slides = [dict(index=i, title=f"教学页{i}", layout="content_bullets", bullets=["保留要点"],
                       speaker_notes="讲稿", source_refs=["虚构.pdf", "未选.pdf", "讲义 P8", "S999",
                                                        "[S1]", "讲义 第7页", "讲义.pdf"]) for i in range(1, 5)]
        slides[-1]["source_refs"] = "S1"
        return ForgeLLMResult(text=json.dumps({"slides": slides}), generation_mode="llm",
                              provider_name="Mock", model=target.model_id)

    monkeypatch.setattr(ppt_service, "resolve_forge_provider_runtime", lambda *a, **kw: _fake_runtime_target())
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", generate)
    doc = asyncio.run(ppt_service.create_presentation(store, nb, PresentationCreateRequest(
        source_ids=["a"], slide_count=4)))
    assert doc.slides[1].source_refs == ["讲义.pdf · P7", "讲义.pdf"]
    assert doc.slides[-1].source_refs == []
    md = export_presentation_markdown(doc)[0].decode()
    assert "讲义.pdf · P7" in md and "虚构.pdf" not in md and "讲稿" in md
    doc.slides[2].source_refs = ["手写章节"]
    doc.slides[2].visual_brief = "原图说明"
    with store.transaction(write=True) as conn:
        manual = ppt_service.update_presentation_outline(
            conn, nb, doc.id, ppt_service.PresentationOutlineUpdateRequest(slides=doc.slides))
    one = asyncio.run(ppt_service.refine_presentation(store, nb, doc.id,
        ppt_service.PresentationRefineRequest(instruction="仅改第二页", target_slide_index=2)))
    assert one.slides[2] == manual.slides[2] and one.slides[1].source_refs == doc.slides[1].source_refs
    full = asyncio.run(ppt_service.refine_presentation(store, nb, doc.id,
        ppt_service.PresentationRefineRequest(instruction="整套重写")))
    assert "手写章节" in calls[2] and all(not s.source_refs for s in full.slides)
    assert full.slides[1].speaker_notes == "讲稿"
    converted = asyncio.run(ppt_service.convert_outline_to_deck(
        store, nb, doc.id, ppt_service.PresentationConvertRequest(regenerate_from_markdown=True)))
    assert len(calls) == 4 and "【课程已索引资料摘录】" not in calls[-1]
    assert all(not s.source_refs for s in converted.slides)


def test_ppt_auto_plan_covers_later_sources_without_cutting_body(tmp_path, monkeypatch):
    store, nb = _make_store_and_notebook(tmp_path)
    for sid, hits in [
        ("notes", {12: "介质折射定律的物理含义。"}),
        ("book", {8: "折射定律推导从光程驻值出发。", 9: "续：得到正弦比为常数。"}),
        ("exam", {5: "第3题 折射定律。条件见下页。", 6: "续：入射角三十度。", 7: "第3题 答案：向法线偏折。"}),
        ("other", {1: "未选折射定律。"}),
    ]:
        _seed_source_with_chunks(store, nb, source_id=sid, filename=sid + ".pdf", kind="pdf",
                                 chunks=[(i, hits.get(i, "旁题照度。") + "背景文字。" * 135 + "段尾",
                                          {"kind": "pdf", "page": i}) for i in range(1, 17)])
    calls = []

    async def fake(target, *, schema_name, user_prompt, **kwargs):
        calls.append(user_prompt.split("【课程已索引资料摘录】")[-1])
        first, last = [(1, 22), (1, 11), (12, 22)][len(calls) - 1]
        slides = [dict(index=i, title=f"教学页{i}", source_refs=["book.pdf 第9页", "other.pdf"])
                  for i in range(first, last + 1)]
        return ForgeLLMResult(text=json.dumps({"slides": slides}), generation_mode="llm",
                              provider_name="Mock", model=target.model_id)

    monkeypatch.setattr(ppt_service, "resolve_forge_provider_runtime", lambda *a, **kw: _fake_runtime_target())
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake)
    req = PresentationCreateRequest(source_ids=["notes", "book", "exam"], title="折射定律", slide_count=22)
    doc = asyncio.run(ppt_service.create_presentation(store, nb, req))
    plan, first, second = calls
    assert first == second and first.count("段尾") == 48 and "未选" not in first
    assert all(s.source_refs == ["book.pdf · P9"] for s in doc.slides)
    assert all(t in plan for t in ("物理含义", "光程驻值", "正弦比", "条件见下页", "三十度", "向法线偏折"))
    assert len("【课程已索引资料摘录】" + plan) <= 10000 and "旁题" not in plan
    assert plan.count("段尾") == plan.count("[S") == 6


def test_ppt_planning_evidence_limits_and_original_ids():
    def make(chunks):
        return CourseEvidenceBundle("nb", "课程", "default", 10, [], [], [], chunks, [], False, "")

    def entry(name, text):
        return GroundedChunk(name, name + ".pdf", "第 1 页", text)

    for length in (80, 9999, 10000, 10001, 15000):
        cost = len(make([entry("a", "字")]).render_prompt_context()) - 1
        bundle = make([entry("a", "字" * (length - cost))])
        raw = bundle.render_prompt_context()
        assert len(raw) == length
        planned = ppt_service._planning_evidence(bundle, raw, "")
        assert planned == (raw if length <= 10000 else raw[:9999] + "…")

    chunks = [entry("big", "长" * 11000), entry("useful", "完整正文"), entry("hidden", "禁止追加")]
    bundle = make(chunks)
    raw = make(chunks[:2]).render_prompt_context()
    planned = ppt_service._planning_evidence(bundle, raw, "")
    assert planned == "【课程已索引资料摘录】\n[S2] useful.pdf (第 1 页):\n完整正文"
    assert ppt_service._planning_evidence(make([]), "没有索引证据", "主题") == "没有索引证据"

    pair = make([entry("book", "推导开始" + "字" * 6000),
                 GroundedChunk("book", "book.pdf", "第 2 页", "续：" + "文" * 6000)])
    assert ppt_service._planning_evidence(pair, pair.render_prompt_context(), "推导开始") == (
        make(pair.chunks[:1]).render_prompt_context()
    )


def test_ppt_planning_broad_overview_does_not_starve_later_sources():
    for order in ("abc", "cba"):
        chunks = [GroundedChunk(s, s + ".pdf", f"第 {i} 页", "概览" * 700 + "段尾")
                  for s in order for i in range(1, 10)]
        bundle = CourseEvidenceBundle("nb", "课程", "default", 10, [], [], [], chunks, [], False, "")
        raw = bundle.render_prompt_context(max_chars=50000)
        plan = ppt_service._planning_evidence(bundle, raw, "")
        assert all(f"{s}.pdf (第 1 页)" in plan for s in order)
        assert plan.count("段尾") == plan.count("[S") and len(plan) <= 10000


def test_item136_p0_14_short_pptx_sources_decoupled_from_9_chunk_choke_and_small_ctx_safe(tmp_path: Path) -> None:
    """14 slide-per-chunk PPTX files (~200 chars/slide x 45 slides) on 200K must not choke at 9 chunks/file."""
    from backend.workspace.forge.grounding import resolve_target_grounding_budget

    store, nb_id = _make_store_and_notebook(tmp_path, title="信号与系统")
    source_ids: list[str] = []
    for idx in range(1, 15):
        sid = f"pptx-{idx:02d}"
        source_ids.append(sid)
        slide_chunks = [
            (
                slide_no,
                f"第{idx}讲 第{slide_no}页 信号变换与系统响应核心要点：" + ("拉普拉斯变换收敛域卷积定理频域分析。" * 10),
                {"kind": "slide", "slide": slide_no},
            )
            for slide_no in range(1, 46)
        ]
        _seed_source_with_chunks(
            store,
            nb_id,
            source_id=sid,
            filename=f"第{idx:02d}讲_信号与系统.pptx",
            kind="presentation",
            chunks=slide_chunks,
        )

    # 1) 200K model: previously capped at 132//14 = 9 chunks (~1,800 chars/file).
    # Now char-driven budgeting lifts each file >= 2.5x while strictly respecting budget.max_chars.
    target_200k = _fake_runtime_target(preset_id="openai", model_id="gpt-5.2", context_window=200_000)
    budget_200k = resolve_target_grounding_budget(target_200k, 16, 7500)
    with store.transaction(write=False) as conn:
        bundle_200k = collect_course_evidence(
            conn,
            nb_id,
            source_ids=source_ids,
            budget=budget_200k,
        )
    assert len(bundle_200k.per_source_coverage) == 14
    assert bundle_200k.included_chars <= budget_200k.max_chars
    per_file_chars = [int(item["included_chars"]) for item in bundle_200k.per_source_coverage]
    per_file_chunks = [int(item["included_chunks"]) for item in bundle_200k.per_source_coverage]
    # Every single PPTX is non-zero, balanced, and lifted >= 2.5x over the old 9-chunk (~1,800 char) ceiling
    assert min(per_file_chars) >= 4_500, f"expected >=4500 chars/file, got {per_file_chars}"
    assert min(per_file_chunks) >= 22, f"expected >=22 slide chunks/file, got {per_file_chunks}"
    assert bundle_200k.included_chars >= 65_000
    assert len(bundle_200k.render_prompt_context(max_chars=budget_200k.max_chars)) <= budget_200k.max_chars

    # 2) Mixed short-slide PPTX (18 slides, ~3600 chars) + large PPTX (45 slides): unused quota reflows cleanly
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="pptx-short",
        filename="复习提纲.pptx",
        kind="presentation",
        chunks=[
            (s, f"复习提纲 第{s}页 核心公式速查：" + ("傅里叶级数与采样定理要点。" * 8), {"kind": "slide", "slide": s})
            for s in range(1, 19)
        ],
    )
    with store.transaction(write=False) as conn:
        mixed = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["pptx-01", "pptx-02", "pptx-short"],
            budget=resolve_grounding_budget(16, 7500, context_window=32_768),
        )
    cov_mixed = {item["source_id"]: item for item in mixed.per_source_coverage}
    assert cov_mixed["pptx-short"]["coverage_ratio"] == 1.0
    assert cov_mixed["pptx-01"]["included_chars"] > 3_500
    assert cov_mixed["pptx-02"]["included_chars"] > 3_500
    assert mixed.included_chars <= 14_000

    # 3) Small contexts (8K / 16K / 32K / 64K) strictly respect safe char caps with zero overflow
    for ctx_win in (8_192, 16_384, 32_768, 64_000):
        t = _fake_runtime_target(preset_id="ollama", model_id="qwen2.5:7b", context_window=ctx_win)
        b = resolve_target_grounding_budget(t, 16, 7500)
        with store.transaction(write=False) as conn:
            res = collect_course_evidence(conn, nb_id, source_ids=source_ids, budget=b)
        assert res.included_chars <= b.max_chars
        assert len(res.render_prompt_context(max_chars=b.max_chars)) <= b.max_chars


def test_item136_p1_ascii_word_boundary_toc_filtering_clause_coverage_and_example_continuation(tmp_path: Path) -> None:
    """Verify P1-1..P1-4 safe general retrieval upgrades in grounding.py."""
    from backend.workspace.forge.grounding import _score_chunk_relevance

    # P1-1: ASCII word boundary matching prevents OR / SQL / AI substring false positives
    assert _score_chunk_relevance("normal order for loop algorithm", "正文", ["or"], [], []) == 0.0
    assert _score_chunk_relevance("逻辑运算 OR 门与真值表", "正文", ["or"], [], []) > 0.0
    assert _score_chunk_relevance("nosql document database", "正文", ["sql"], [], []) == 0.0
    assert _score_chunk_relevance("SQL查询与关系代数投影", "正文", ["sql"], [], []) > 0.0
    assert _score_chunk_relevance("main train detail explain", "正文", ["ai"], [], []) == 0.0
    assert _score_chunk_relevance("AI大模型注意力机制原理", "正文", ["ai"], [], []) > 0.0

    store, nb_id = _make_store_and_notebook(tmp_path, title="计算机综合")

    # P1-2: TOC / Contents / Copyright frontmatter excluded when body chunks exist, with pure-TOC fallback
    book_chunks: list[tuple[int, str, dict[str, Any]]] = [
        (1, "Contents\nChapter 1 SQL .... 1\nChapter 2 ACID .... 35", {"kind": "pdf", "page": 1}),
        (2, "图书在版编目(CIP)数据 ISBN 978-7-04-000001-1 数据库 SQL 原理", {"kind": "pdf", "page": 2}),
        (3, "第1章 正文：SQL 查询优化器使用代价模型估算连接顺序。" + ("关系代数等价变换规则详解。" * 40), {"kind": "pdf", "page": 10}),
        (4, "第2章 正文：事务的 ACID 特性与两阶段封锁协议 2PL。" + ("可串行化调度冲突图判定方法。" * 40), {"kind": "pdf", "page": 35}),
        (5, "第3章 正文：B+ 树索引与聚簇索引页分裂过程。" + ("多级索引查找磁盘 I/O 代价分析。" * 40), {"kind": "pdf", "page": 60}),
        (6, "第4章 正文：关系模式规范化与第三范式 3NF 分解。" + ("无损连接与保持函数依赖检验。" * 40), {"kind": "pdf", "page": 85}),
    ]
    for extra_ord in range(7, 20):
        book_chunks.append(
            (extra_ord, f"第{extra_ord}章 扩展正文：分布式存储与日志恢复机制。" + ("检查点与重做日志分析。" * 35), {"kind": "pdf", "page": 90 + extra_ord})
        )
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-book",
        filename="数据库原理.pdf",
        kind="pdf",
        chunks=book_chunks,
    )
    with store.transaction(write=False) as conn:
        # With query_hint hitting both TOC and body, TOC/CIP pages must not steal budget
        b_toc_q = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-book"],
            max_chunks=2,
            max_chars=1200,
            query_hint="SQL 查询优化",
        )
        assert all("Contents" not in c.text and "图书在版编目" not in c.text for c in b_toc_q.chunks)
        assert any("代价模型" in c.text for c in b_toc_q.chunks)

        # Without query_hint under tight budget, TOC/CIP pages are skipped
        b_toc_noq = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-book"],
            max_chunks=3,
            max_chars=1800,
        )
        assert all("Contents" not in c.text and "图书在版编目" not in c.text for c in b_toc_noq.chunks)

    # Pure-TOC fallback (>16 chunks, large doc path) still returns content instead of failing empty
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-only-toc",
        filename="仅目录.pdf",
        kind="pdf",
        chunks=[
            (i, f"目录\n第{i}章 绪论与进阶专题 ...... {i * 10}", {"kind": "pdf", "page": i})
            for i in range(1, 20)
        ],
    )
    with store.transaction(write=False) as conn:
        b_only_toc = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-only-toc"],
            max_chunks=2,
            max_chars=500,
            query_hint="第1章 绪论",
        )
        assert len(b_only_toc.chunks) >= 1

    # P1-3: Multi-clause coverage_hint protects distinct requirements from single high-frequency term domination
    clause_chunks = [
        (i, f"第{i}页 深入讲解 B+树索引、B+树分裂、B+树叶子链表与 B+树范围查询。" + ("B+树高度计算。" * 45), {"kind": "pdf", "page": i})
        for i in range(1, 18)
    ]
    clause_chunks.append(
        (18, "第18页 事务并发控制：两阶段锁协议与死锁预防时间戳策略详解。" + ("隔离级别与幻读防护。" * 35), {"kind": "pdf", "page": 18})
    )
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-clauses",
        filename="多考点讲义.pdf",
        kind="pdf",
        chunks=clause_chunks,
    )
    with store.transaction(write=False) as conn:
        hint = "重点考查 B+树索引，同时覆盖死锁预防"
        b_clause = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-clauses"],
            max_chunks=3,
            max_chars=1600,
            query_hint=hint,
            coverage_hint=hint,
        )
        joined = "\n".join(c.text for c in b_clause.chunks)
        assert "B+树" in joined
        assert "死锁预防" in joined

    # P1-4: Lightweight cross-page example continuation pulls immediate continuation chunk without crossing section headings
    ex_chunks: list[tuple[int, str, dict[str, Any]]] = [
        (1, "背景导言：本章概述常规符号约定与前置知识。" + ("线性系统基本定义与叠加性说明。" * 35), {"kind": "pdf", "page": 1}),
        (2, "例题 1：求冲激响应 h(t) 与卷积积分 y(t)=x(t)*h(t) 的解析表达式，其中 x(t)=e^{-2t}u(t)。" + ("注意收敛区间。" * 10), {"kind": "pdf", "page": 2}),
        (3, "解：将 x(t) 与 h(t) 代入卷积积分公式，分段讨论 t<0 与 t>=0，由此得出最终闭式结果。", {"kind": "pdf", "page": 3}),
        (4, "## 第 2 节 频域分析与傅里叶变换性质\n本节转向完全独立的频域专题。" + ("频谱搬移定理。" * 30), {"kind": "pdf", "page": 4}),
        (5, "例题 2：计算矩形脉冲信号频谱密度函数并绘制幅度谱。", {"kind": "pdf", "page": 5}),
        (6, "# 第三章 采样定理\n解：这是新章节的开头，绝不应被跨节续页拉入。", {"kind": "pdf", "page": 6}),
    ]
    for extra in range(7, 20):
        ex_chunks.append((extra, f"补充推导第 {extra} 页：系统稳定性与因果性判据。" + ("极点分布分析。" * 35), {"kind": "pdf", "page": extra}))
    _seed_source_with_chunks(
        store,
        nb_id,
        source_id="src-ex",
        filename="习题与例题.pdf",
        kind="pdf",
        chunks=ex_chunks,
    )
    with store.transaction(write=False) as conn:
        # Budget fits ~2-3 chunks; query matches Example 1 (ordinal 2) and must pull its continuation (ordinal 3), NOT section 2 (ordinal 4)
        b_ex = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-ex"],
            max_chunks=4,
            max_chars=1600,
            query_hint="卷积积分 解析表达式",
        )
        ex_texts = "\n".join(c.text for c in b_ex.chunks)
        assert "例题 1" in ex_texts
        assert "代入卷积积分公式" in ex_texts
        assert "第 2 节 频域分析" not in ex_texts

        # Query matches Example 2 (ordinal 5); ordinal 6 starts with "# 第三章" section heading so MUST NOT be pulled
        b_ex2 = collect_course_evidence(
            conn,
            nb_id,
            source_ids=["src-ex"],
            max_chunks=4,
            max_chars=1600,
            query_hint="矩形脉冲信号 频谱密度",
        )
        ex2_texts = "\n".join(c.text for c in b_ex2.chunks)
        assert "例题 2" in ex2_texts
        assert "第三章 采样定理" not in ex2_texts




def _verified_quiz(tmp_path, monkeypatch, *, limit=700000, ctx=1000000):
    from dataclasses import replace
    import hashlib
    import time
    from tokenizers import Tokenizer, models, pre_tokenizers
    target = _fake_runtime_target(context_window=ctx)
    target = replace(target, cfg=replace(target.cfg, recipient_revision="r1"))
    tokenizer = Tokenizer(models.WordLevel({"?": 0}, unk_token="?"))
    tokenizer.pre_tokenizer = pre_tokenizers.Split("", behavior="isolated")
    data = tokenizer.to_str().encode()
    (tmp_path / "tokenizer.json").write_bytes(data)
    (tmp_path / "profile.json").write_text(json.dumps({
        "model": target.model_id, "recipient_revision": "r1", "verified_until": time.time()+600,
        "context_window": ctx, "model_input": 800000, "gateway_input": limit,
        "tokenizer_sha256": hashlib.sha256(data).hexdigest(), "framing_tokens": 256,
    }))
    monkeypatch.setenv("EXAMNOTEBOOK_QUIZ_PROFILE_DIR",str(tmp_path))
    return target


def test_quiz_verified_budget_requires_both_proofs(tmp_path, monkeypatch):
    from backend.workspace.forge.grounding import resolve_target_grounding_budget
    def budget(t, tier="standard"):
        return resolve_target_grounding_budget(t,16,7500,budget_tier=tier)
    target = _verified_quiz(tmp_path,monkeypatch)
    assert budget(target).token_limit == 200000
    assert budget(target,"extended").token_limit == 400000
    low = _verified_quiz(tmp_path,monkeypatch,limit=88000)
    assert 0 < budget(low).token_limit < 88000
    (tmp_path / "tokenizer.json").write_bytes(b"broken")
    assert budget(target,"extended").max_chars == 108000
    assert budget(target).token_limit is None
    assert budget(_verified_quiz(tmp_path,monkeypatch,ctx=200000),"extended").max_chars == 86000
    assert budget(None,"extended").max_chars == 7500
    assert budget(_fake_runtime_target(context_window=None)).token_limit is None


@pytest.mark.parametrize("tier", ["standard", "extended"])
@pytest.mark.parametrize("strategy", ["budget_only", "local_scope"])
def test_quiz_budget_preview_to_wire(tmp_path, monkeypatch, tier, strategy):
    import httpx
    import importlib
    from backend.workspace.providers import adapters
    router = importlib.import_module("backend.workspace.forge.router")
    target = _verified_quiz(tmp_path, monkeypatch)
    monkeypatch.setattr(router,"resolve_forge_provider_runtime",lambda *a,**k:target)
    monkeypatch.setattr(quiz_service,"resolve_forge_provider_runtime",lambda *a,**k:target)
    sent = []
    from backend.workspace.forge import quiz_budget
    checked = []
    original_check = quiz_budget.check_wire
    def observe(body, plan, cfg, model):
        original_check(body, plan, cfg, model)
        checked.append(body)
    monkeypatch.setattr(quiz_budget, "check_wire", observe)
    def capture(req):
        sent.append(json.loads(req.content))
        data = json.dumps({"title":"课堂测验","questions":[_make_mcq(1)]},ensure_ascii=False)
        event = json.dumps({"choices":[{"delta":{"content":data},"finish_reason":"stop"}]})
        return httpx.Response(200,text="data: "+event+"\n\ndata: [DONE]\n\n",headers={"content-type":"text/event-stream"})
    monkeypatch.setattr(adapters,"_build_client",lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(capture)))
    headers = {"Origin":"http://127.0.0.1:8146","X-ExamNotebook-Action":"workspace"}
    with TestClient(app, base_url=headers["Origin"]) as client:
        nb = client.post("/api/v1/notebooks",json={"title":"物理"},headers=headers).json()["id"]
        with app.state.workspace.lease() as store:
            _seed_source_with_chunks(store,nb,source_id="x",filename="电学.pdf",kind="pdf",
                chunks=[(i,"电"*1200,{"kind":"pdf","page":i}) for i in range(1,356)])
            _seed_source_with_chunks(store,nb,source_id="y",filename="热力学.pdf",kind="pdf",
                chunks=[(1,"非目标标记",{"kind":"pdf","page":1})])
            args = dict(source_ids=["x","y"],budget_tier=tier,grounding_strategy=strategy)
            hint = "只考电学"
            preview = client.post(f"/api/v1/notebooks/{nb}/forge/evidence-coverage",
                                  json=dict(args,query_hint=hint),headers=headers).json()
            assert not sent
            assert preview["budget_tokens"] == (200000 if tier=="standard" else 400000)
            create = f"/api/v1/notebooks/{nb}/forge/quizzes"
            if strategy == "local_scope":
                assert preview["scope_mode"] == "strict_scope"
                for extra in (dict(extra_prompt="只考第八章"), dict(extra_prompt=hint, required_source_ids=["y"])):
                    rejection = client.post(create,json=dict(args,counts={"single_choice":1},**extra),headers=headers)
                    assert rejection.status_code == 422 and "quiz_scope_gap" in rejection.text
                    assert not sent
            result = client.post(create,json=dict(args,extra_prompt=hint,counts={"single_choice":1}),headers=headers)
            assert result.status_code == 200, result.text[:400]
            text = sent[0]["messages"][-1]["content"]
            assert ("非目标标记" in text) == (strategy == "budget_only")
            assert preview["included_chars"] == text.count("电"*100)*100 + text.count("非目标标记")*5
            assert preview["budget_tokens"]*.9 < preview["included_chars"] <= preview["budget_tokens"]
            assert len(sent)==1 and sent[0]["model"]==target.model_id
            assert checked == sent


def test_quiz_wire_rejects_overflow_before_http(tmp_path, monkeypatch):
    from backend.workspace.forge.grounding import resolve_target_grounding_budget
    from backend.workspace.forge.quiz_budget import quiz_request, check_wire
    from backend.workspace.common import WorkspaceError
    target = _verified_quiz(tmp_path,monkeypatch,limit=30000)
    budget = resolve_target_grounding_budget(target,16,7500,budget_tier="extended")
    plan = llm_bridge.plan_forge_execution(target,task_profile="batched_list")
    with quiz_request(budget):
        check_wire({"messages":[{"content":"电"*10000}]},plan)
        with pytest.raises(WorkspaceError,match="超过输入上限"):
            check_wire({"messages":[{"content":"电"*10000}],"tools":["接口"*10000]},plan)
        with pytest.raises(WorkspaceError,match="已变更"):
            check_wire({"messages":[{"content":"test"}]}, plan, target.cfg, "other-model")
        with pytest.raises(WorkspaceError,match="多媒体"):
            check_wire({"messages":[{"content":[{"image_url":"fixture"}]}]},plan)


@pytest.mark.parametrize("hint", ["只考第五、六章 电学与波动", "严格限于五六章（电学、波动）", "只考第5章和第六章 电学 波动"])
def test_scope_filters_before_fit_and_preserves_denominator(tmp_path,hint):
    store,nb = _make_store_and_notebook(tmp_path)
    for sid,name,lines in [
        ("a","电学基础.pdf",["第四章 结构\n危险前文\n第五章 电学\n正电荷","负电荷\n第七章 气体\n危险后文"]),
        ("b","第六讲 波动（上）.pptx",["简谐振动","相位"]),
        ("c","第6讲 波动（下）.pptx",["振幅","波长"]),
        ("d","第五章 热力学.pdf",["同号诱饵"]),
        ("e","电学补充.pdf",["先修概念\n电荷守恒"]),
    ]:
        _seed_source_with_chunks(store,nb,source_id=sid,filename=name,kind="pdf",
                                 chunks=[(i,t,{"kind":"pdf","page":i}) for i,t in enumerate(lines,1)])
    with store.transaction() as conn:
        def get(q,strategy="local_scope",**kwargs):
            return collect_course_evidence(conn,nb,source_ids=["a","b","c","d","e"],
                query_hint=q,coverage_hint=q,grounding_strategy=strategy,max_chars=86000,**kwargs)
        balanced=get(hint,"budget_only")
        chapter_only=get(hint)
        assert chapter_only.chapter_gaps and set(chapter_only.source_ids)=={"a"}
        strict=get(hint.replace("五、六章", "五章和第六讲").replace("五六章", "五章和第六讲").replace("第六章", "第六讲"))
        text=strict.render_prompt_context()
        assert set(strict.source_ids)=={"a","b","c"}
        assert all(s in text for s in ("正电荷","负电荷","相位","波长"))
        assert all(s not in text for s in ("危险","诱饵","先修","热力学"))
        assert balanced.total_available_chars==strict.total_available_chars
        assert len(balanced.source_ids)==5 and len(get("").source_ids)==5
        assert strict.scope_mode=="strict_scope" and not strict.chapter_gaps
        assert get("只考第五章和第六讲 电学与波动",required_sources=True).chapter_gaps
        missing=get("只考第十五章 超导量子干涉")
        assert not missing.chunks and missing.chapter_gaps
        assert not get("重点考查超导量子干涉原理与计算方法").chunks
        with pytest.raises(Exception,match="变更"):
            get(hint,confirmed_sources={"a":("电学基础.pdf",1)})


def test_scope_scans_local_text_and_distinguishes_missing_page(tmp_path):
    store,nb = _make_store_and_notebook(tmp_path)
    _seed_source_with_chunks(store,nb,source_id="scan",filename="扫描.pdf",kind="pdf",
        chunks=[(1,"无关题目",{"kind":"pdf","page":1}),
                (2,"静电屏蔽\n导体内部",{"kind":"pdf","page":2}),
                (4,"其他材料",{"kind":"pdf","page":4})])
    with store.transaction() as conn:
        bundle=collect_course_evidence(conn,nb,source_ids=["scan"],query_hint="只考静电屏蔽",grounding_strategy="local_scope")
        assert bundle.parse_warnings and not bundle.chapter_gaps
        assert [c.text for c in bundle.chunks]==["静电屏蔽\n导体内部"]


def test_scope_priority_same_file_prereq_and_gaps(tmp_path):
    store,nb = _make_store_and_notebook(tmp_path)
    chunks = [(1,"第四章 基本电荷\n"+"先"*880,{"page":1})]
    chunks += [(i,("第五章 静电场\n" if i==2 else "")+"目"*850,{"page":i}) for i in range(2,30)]
    chunks.append((30,"第六章 磁场\n越界",{"page":30}))
    _seed_source_with_chunks(store,nb,source_id="physics",filename="物理.pdf",kind="pdf",chunks=chunks)
    with store.transaction() as conn:
        def select(query):
            return collect_course_evidence(conn,nb,source_ids=["physics"],max_chars=8400,max_chunks=30,
                query_hint=query,grounding_strategy="local_scope")
        focus=select("重点第五章，先修第四章")
        text=focus.render_prompt_context()
        assert focus.scope_mode=="focus_with_prereq" and "越界" not in text
        assert "先先" in text and text.count("目")>=.7*8400
        assert "先先" not in select("只考第五章，先修第四章").render_prompt_context()
        assert not select("只考第五章《超导量子干涉》").chunks
        assert select("重点第四章").scope_note
        assert select("只考第九章").chapter_gaps
        assert select("只考第五章").scope_mode=="strict_scope"


def test_quiz_long_digest_reaches_each_selected_source(tmp_path,monkeypatch):
    from backend.workspace.forge import grounding
    store,nb = _make_store_and_notebook(tmp_path)
    outlines={}
    for i in range(18):
        sid=f"lesson{i:02}"
        _seed_source_with_chunks(store,nb,source_id=sid,filename=sid+".pdf",kind="pdf",
            chunks=[(j,"正文"*200,{"page":j}) for j in range(1,26)])
        outlines[sid]=[dict(title=f"第{j}单元 例题与推导过程详解",level=1,chunk_start=j) for j in range(1,26)]
    outlines["lesson17"][-1]["title"]="第25单元 光谱分裂"
    monkeypatch.setattr(grounding,"_load_usable_source_outlines",lambda *args:outlines)
    with store.transaction() as conn:
        def get(hint,strategy):
            return collect_course_evidence(conn,nb,source_ids=list(outlines),max_chars=86000,
                query_hint=hint,grounding_strategy=strategy)
        for strategy in ("local_scope","budget_only"):
            all_docs=get("",strategy)
            assert len(all_docs.outline_digest)>1800
            assert all(sid in all_docs.outline_digest for sid in outlines)
            assert len(all_docs.render_prompt_context())<=86000
        assert get("只考光谱分裂","local_scope").source_ids==["lesson17"]


def test_scope_named_prerequisite_and_title_collision(tmp_path):
    store, nb = _make_store_and_notebook(tmp_path)
    for sid, name, chapter in [
        ("book", "主教材.pdf", "第五章 数值积分\n本章使用青松引理。\n第六章 矩阵\n其他章"),
        ("slides", "第5讲_数值积分(上).pptx", "复合求积"),
        ("prereq", "第二讲_预备知识.pptx", "青松引理\n引理证明"),
        ("trap", "第五章_图论.pdf", "其他章，例题证明、计算、定理、定义、公式和模型"),
    ]:
        _seed_source_with_chunks(store,nb,source_id=sid,filename=name,kind="pdf",
                                 chunks=[(1,chapter,{"page":1})])
    with store.transaction() as conn:
        def go(prompt):
            return collect_course_evidence(conn,nb,source_ids=["book","slides","prereq","trap"],
                query_hint=prompt,grounding_strategy="local_scope",max_chars=64000)
        focused=go("重点考查第 5 章数值积分，允许相关先修")
        assert set(focused.source_ids)=={"book","slides","prereq"}
        assert "其他章" not in focused.render_prompt_context()
        assert "slides" in focused.prerequisite_ids
        assert set(go("只考第五章数值积分，先修第二章").source_ids)=={"book"}
        assert set(go("只考第五章和第五讲数值积分").source_ids)=={"book","slides"}
        assert go("只考第五章").chapter_gaps
        assert not go("重点考察天体测量的公式、证明与计算方法").chunks


def test_quiz_explicit_free_batch_preserved_but_strict_never_falls_back(tmp_path):
    store, nb = _make_store_and_notebook(tmp_path)
    with store.transaction() as conn:
        def free(hint):
            return collect_course_evidence(conn,nb,source_ids=[],allow_empty_evidence=True,
                                           query_hint=hint,grounding_strategy="local_scope")
        assert free("第一章").free_generation
        assert not free("只考第一章").free_generation
        assert free("只考第一章").chapter_gaps


def test_quiz_verified_tokenizer_binding_and_degenerate_counter(tmp_path, monkeypatch):
    from backend.workspace.forge.grounding import resolve_target_grounding_budget
    import hashlib
    from tokenizers import Tokenizer, models
    def budget(t):
        return resolve_target_grounding_budget(t,16,7500,budget_tier="extended",follow_source=True)
    target = _verified_quiz(tmp_path,monkeypatch)
    path = tmp_path / "profile.json"
    profile = json.loads(path.read_text())
    for patch in ({"verified_until":1},{"model":"unbound"},{"recipient_revision":"unconfirmed"},
                  {"gateway_input":0},{"context_window":200000}):
        path.write_text(json.dumps({**profile,**patch}))
        assert budget(target).token_limit is None and budget(target).max_chars==120000
    data = Tokenizer(models.WordLevel({"?": 0},unk_token="?")).to_str().encode()
    (tmp_path/"tokenizer.json").write_bytes(data)
    path.write_text(json.dumps(dict(profile, tokenizer_sha256=hashlib.sha256(data).hexdigest())))
    assert budget(target).token_limit is None


def test_quiz_scope_hierarchy_and_section_in_mixed_block(tmp_path):
    store, nb = _make_store_and_notebook(tmp_path)
    _seed_source_with_chunks(store,nb,source_id="s",filename="教材.pdf",kind="pdf",chunks=[
        (1,"第五章 电场\n第一讲 基础\n5.1 电荷\n电荷正文\n5.2 电势\n电势正文",{"page":1}),
        (2,"第二讲 应用\n应力习题\n第六章 磁场\n磁场正文",{"page":2}),
    ])
    with store.transaction() as conn:
        def get(prompt):
            return collect_course_evidence(conn,nb,source_ids=["s"],query_hint=prompt,
                grounding_strategy="local_scope",max_chars=8000).render_prompt_context()
        chapter=get("只考第五章")
        assert "磁场正文" not in chapter and "应力习题" in chapter and "电荷正文" in chapter
        section=get("只考5.1 节")
        assert "电荷正文" in section and "电势正文" not in section and "磁场正文" not in section
