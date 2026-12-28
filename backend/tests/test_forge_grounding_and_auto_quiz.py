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
            "source_refs": ["操作系统讲义.pdf"],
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
        assert body["total_available_chars"] > 20_000
        assert body["truncated"] is True
        assert body["pairing_active"] is True
        raw_json = json.dumps(body, ensure_ascii=False)
        # Ensure zero disk path / storage_key leakage
        assert str(tmp_path) not in raw_json
        assert "storage_key" not in raw_json
        assert "originals" not in raw_json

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
