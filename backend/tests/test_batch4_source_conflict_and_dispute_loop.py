"""Item 136 Batch 4 Commit 3 regressions: A03 (source-vs-key conflict) & C07 (dispute/correction loop)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.db import utc_now
from backend.workspace.forge import analytics, quiz_service, verifier_service
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget
from backend.workspace.forge.mistake_browse import MistakeBrowseRequest, browse_mistakes
from backend.workspace.forge.models import QuizCreateRequest, QuizQuestion
from backend.workspace.knowledge.memory import collect_deliberate_weak_memory_guidance
from backend.workspace.learning_profile import compute_course_topic_masteries
from backend.workspace.providers.registry import ProviderModelEntry, ProviderRuntimeConfig

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    local_dir = tmp_path / "local"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    local_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(local_dir))
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        assert Path(app.state.workspace.settings()["path"]).resolve() == data_dir.resolve()
        yield client, app.state.workspace


def _fake_target() -> ForgeRuntimeTarget:
    cfg = ProviderRuntimeConfig(
        id="prov-a03",
        preset_id="deepseek",
        name="Mock",
        protocol="openai_compat",
        base_url="http://127.0.0.1:18999/v1",
        api_key="sk-mock",
        enabled=True,
        models=[ProviderModelEntry(id="mock-model", display_name="mock-model", enabled=True, context_window=128_000)],
    )
    return ForgeRuntimeTarget(kind="hub", cfg=cfg, model_id="mock-model", display_label="Mock · mock-model")


def _seed_source(ws, nb_id: str, sid: str, filename: str, text: str) -> str:
    now = utc_now()
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO sources (id, notebook_id, filename, kind, mime, size, sha256, storage_key, version, index_status, created_at) "
            "VALUES (?, ?, ?, 'markdown', 'text/markdown', ?, ?, ?, 1, 'ready', ?)",
            (sid, nb_id, filename, len(text.encode("utf-8")), f"sha-{sid}", f"{nb_id}/{sid}", now),
        )
        conn.execute(
            "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
            "VALUES (?, ?, ?, 1, 1, 1, '{}', ?)",
            (f"chk-{sid}", nb_id, sid, text),
        )
    return sid


def test_a03_fast_mode_marks_source_key_conflict_and_blocks_blind_grading_and_mistakes(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "存储引擎"}, headers=WRITE).json()["id"]
    src_text = "存储引擎规范：InnoDB 默认数据页大小为 16384 字节（16 KB），日志缓冲默认刷新周期为 1 秒。"
    _seed_source(ws, nb_id, "s-innodb", "存储规范.md", src_text)

    bad_payload = {
        "title": "存储规范测验",
        "questions": [
            {
                "type": "single_choice",
                "stem": "InnoDB 默认数据页大小是多少字节？",
                "options": ["A. 4096 字节", "B. 16384 字节", "C. 8192 字节", "D. 32768 字节"],
                "answer": "A",
                "explanation": "默认数据页大小为 4096 字节。",
                "knowledge_point": "InnoDB页大小",
                "source_citation": "存储规范.md",
                "hint": "",
            }
        ],
    }

    async def fake_llm(_target, **_kwargs):
        return ForgeLLMResult(
            text=json.dumps(bad_payload, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-model",
        )

    with (
        ws.lease() as store,
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=_fake_target()),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_llm),
    ):
        session = asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(mode="instant", quality_mode="fast", counts={"single_choice": 1}, source_ids=["s-innodb"]),
            )
        )

    assert session.questions[0].source_key_conflict is True
    assert "16384" in session.questions[0].source_key_evidence
    assert session.config.get("source_key_conflicts")

    # Grading entry MUST block blind wrong-grading & prevent mistake insertion
    grade_resp = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes/{session.id}/answer",
        json={"question_index": 0, "user_answer": "B"},
        headers=WRITE,
    )
    assert grade_resp.status_code == 409
    assert grade_resp.json()["detail"]["code"] == "quiz_source_key_conflict"
    assert client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json() == []
    with ws.lease() as store, store.transaction(write=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM forge_quiz_attempts WHERE notebook_id = ?", (nb_id,)).fetchone()[0] == 0


def test_a03_mock_quiz_excludes_conflicted_item_from_penalty_and_mistakes(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "网络协议"}, headers=WRITE).json()["id"]
    src_text = "HTTP 协议规定：状态码 404 表示资源未找到；TCP 建立连接需要 3 次握手。"
    _seed_source(ws, nb_id, "s-http", "协议讲义.md", src_text)

    mixed_payload = {
        "title": "协议模拟卷",
        "questions": [
            {
                "type": "single_choice",
                "stem": "TCP 建立连接需要几次握手？",
                "options": ["A. 2 次", "B. 3 次", "C. 4 次", "D. 5 次"],
                "answer": "A",  # Wrong key contradicting source "3 次"!
                "explanation": "建立连接需要 2 次。",
                "knowledge_point": "TCP握手",
                "source_citation": "协议讲义.md",
                "hint": "",
            },
            {
                "type": "single_choice",
                "stem": "HTTP 中哪个状态码表示资源未找到？",
                "options": ["A. 200", "B. 404", "C. 500", "D. 302"],
                "answer": "B",  # Correct key matching source "404"
                "explanation": "404 表示资源未找到。",
                "knowledge_point": "HTTP状态码",
                "source_citation": "协议讲义.md",
                "hint": "",
            },
        ],
    }

    async def fake_llm(_target, **_kwargs):
        return ForgeLLMResult(
            text=json.dumps(mixed_payload, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-model",
        )

    with (
        ws.lease() as store,
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=_fake_target()),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_llm),
    ):
        session = asyncio.run(
            quiz_service.create_quiz_session(
                store,
                nb_id,
                QuizCreateRequest(mode="mock", quality_mode="fast", counts={"single_choice": 2}, source_ids=["s-http"]),
            )
        )

    assert session.questions[0].source_key_conflict is True
    assert session.questions[1].source_key_conflict is False

    submit_resp = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes/{session.id}/submit",
        json={"answers": {"0": "B", "1": "B"}},
        headers=WRITE,
    )
    assert submit_resp.status_code == 200, submit_resp.text
    body = submit_resp.json()
    assert body["answers"]["0"]["conflict_excluded"] is True
    assert body["answers"]["0"]["is_correct"] is None
    assert body["answers"]["1"]["is_correct"] is True
    assert body["score"] == 100.0
    assert client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json() == []


def test_a03_standard_mode_blocks_unresolved_source_conflict_and_allows_repaired_key(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "编译原理"}, headers=WRITE).json()["id"]
    src_text = "实验规则：词法分析器最大回退缓冲区长度为 512 字节。"
    _seed_source(ws, nb_id, "s-comp", "实验手册.md", src_text)

    bad_q = {
        "type": "single_choice",
        "stem": "词法分析器最大回退缓冲区长度是多少字节？",
        "options": ["A. 256 字节", "B. 512 字节", "C. 1024 字节", "D. 2048 字节"],
        "answer": "A",
        "explanation": "缓冲区长度为 256 字节。",
        "knowledge_point": "词法缓冲区",
        "source_citation": "实验手册.md",
        "hint": "",
    }
    captured_repair_prompts: list[str] = []

    async def fake_unresolved(_target, *, schema_name, user_prompt, **_kwargs):
        if schema_name == "forge_interactive_quiz":
            return ForgeLLMResult(
                text=json.dumps({"title": "编译测验", "questions": [bad_q]}, ensure_ascii=False),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
            )
        if schema_name == "forge_quiz_local_repair":
            captured_repair_prompts.append(user_prompt)
            return ForgeLLMResult(text='{"repaired": []}', generation_mode="llm", provider_name="Mock", model="mock-model")
        return ForgeLLMResult(text='{"checks": []}', generation_mode="llm", provider_name="Mock", model="mock-model")

    req = QuizCreateRequest(
        mode="instant",
        quality_mode="standard",
        counts={"single_choice": 1},
        source_ids=["s-comp"],
        blueprint={"title": "编译测验", "target_kind": "quiz"},
    )
    with (
        ws.lease() as store,
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=_fake_target()),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_unresolved),
        patch.object(verifier_service.llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_unresolved),
    ):
        with pytest.raises(quiz_service.WorkspaceError) as exc_info:
            asyncio.run(quiz_service.create_quiz_session(store, nb_id, req))
        assert exc_info.value.status == 502
        assert exc_info.value.code == "forge_verification_conflict"

    assert captured_repair_prompts and "512 字节" in captured_repair_prompts[0]
    assert client.get(f"/api/v1/notebooks/{nb_id}/forge/quizzes").json() == []

    # When repair fixes the key to B (512 字节), publication succeeds cleanly!
    async def fake_repaired(_target, *, schema_name, **_kwargs):
        if schema_name == "forge_interactive_quiz":
            return ForgeLLMResult(
                text=json.dumps({"title": "编译测验", "questions": [bad_q]}, ensure_ascii=False),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
            )
        if schema_name == "forge_quiz_local_repair":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "repaired": [
                            {
                                "question_number": 1,
                                "answer": "B",
                                "explanation": "依据实验手册，最大回退缓冲区长度为 512 字节。",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
            )
        return ForgeLLMResult(text='{"checks": []}', generation_mode="llm", provider_name="Mock", model="mock-model")

    with (
        ws.lease() as store,
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=_fake_target()),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_repaired),
        patch.object(verifier_service.llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_repaired),
    ):
        ok_session = asyncio.run(quiz_service.create_quiz_session(store, nb_id, req))
    assert ok_session.questions[0].answer == "B"
    assert ok_session.questions[0].source_key_conflict is False


def test_a03_audit_handles_explicit_key_explanation_conflict_and_negated_stem_safely() -> None:
    # 1. Negated stem ("不正确的是") must NOT trigger false positive numeric conflict
    neg_q = QuizQuestion(
        index=0,
        type="single_choice",
        stem="关于 InnoDB 数据页大小，下列说法不正确的是？",
        options=["A. 默认 4096 字节", "B. 默认 16384 字节", "C. 支持压缩页", "D. 属于 B+ 树节点"],
        answer="A",
        explanation="默认是 16384 字节，故 A 不正确。",
    )
    assert verifier_service.audit_quiz_source_key_conflicts([neg_q], "InnoDB 默认数据页大小为 16384 字节。") == []

    # 2. Explicit answer key in source contradicting generated answer
    src_with_key = "1. 二分查找在有序数组上的最坏时间复杂度是多少？ A. O(1) B. O(log n) C. O(n) D. O(n^2) 【参考答案】B"
    wrong_key_q = QuizQuestion(
        index=0,
        type="single_choice",
        stem="二分查找在有序数组上的最坏时间复杂度是多少？",
        options=["A. O(1)", "B. O(log n)", "C. O(n)", "D. O(n^2)"],
        answer="C",
        explanation="线性扫描。",
    )
    issues = verifier_service.audit_quiz_source_key_conflicts([wrong_key_q], src_with_key)
    assert len(issues) == 1 and issues[0].verify_kind == "source_key_conflict"

    # 3. Explanation contradicts answer letter
    self_contradict_q = QuizQuestion(
        index=0,
        type="single_choice",
        stem="快速排序平均时间复杂度为？",
        options=["A. O(n)", "B. O(n log n)", "C. O(n^2)", "D. O(1)"],
        answer="A",
        explanation="分治递归平均复杂度为 O(n log n)，故选 B。",
    )
    issues_exp = verifier_service.audit_quiz_source_key_conflicts([self_contradict_q], "快速排序平均复杂度。")
    assert len(issues_exp) == 1 and issues_exp[0].verify_kind == "source_key_conflict"


def test_c07_disputed_and_corrected_mistake_controls_retry_and_weak_points(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "数据库系统"}, headers=WRITE).json()["id"]
    now = utc_now()
    # Seed a quiz session with a WRONG original answer key ("A" instead of true "B")
    q_wrong_key = QuizQuestion(
        index=0,
        type="single_choice",
        stem="InnoDB 默认数据页大小是多少？",
        options=["A. 4 KB", "B. 16 KB", "C. 64 KB", "D. 128 KB"],
        answer="A",
        explanation="原错误解析。",
        knowledge_point="数据页大小",
    )
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO forge_quiz_sessions "
            "(id, notebook_id, title, mode, difficulty, generation_mode, config_json, questions_json, "
            " answers_json, total_count, correct_count, status, source_ids_json, created_at, updated_at) "
            "VALUES ('sess-c07', ?, '小测', 'instant', 'L2', 'llm', '{}', ?, '{}', 1, 0, 'in_progress', '[]', ?, ?)",
            (nb_id, json.dumps([q_wrong_key.model_dump()], ensure_ascii=False), now, now),
        )

    # Student answers the TRUE answer "B" -> wrongly marked incorrect and inserted into mistakes!
    g = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes/sess-c07/answer",
        json={"question_index": 0, "user_answer": "B"},
        headers=WRITE,
    )
    assert g.status_code == 200 and g.json()["is_correct"] is False
    [mistake] = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()
    mid = mistake["id"]

    # Step 1: Mark answer_disputed=True (without corrected answer yet)
    p1 = client.patch(
        f"/api/v1/notebooks/{nb_id}/forge/mistakes/{mid}",
        json={"answer_disputed": True, "dispute_reason": "教材明确说明 InnoDB 默认页为 16 KB，原答案 A 有误"},
        headers=WRITE,
    )
    assert p1.status_code == 200, p1.text
    m1 = p1.json()
    assert m1["answer_disputed"] is True
    assert m1["original_answer"] == "A"
    assert m1["corrected_answer"] is None

    # Default mistake_retry MUST skip disputed mistake; explicit retry MUST return 409 mistake_answer_disputed
    r_def = client.post(f"/api/v1/notebooks/{nb_id}/forge/quizzes", json={"mode": "mistake_retry"}, headers=WRITE)
    assert r_def.status_code == 400 and r_def.json()["detail"]["code"] == "no_active_mistakes"
    r_exp = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes",
        json={"mode": "mistake_retry", "mistake_ids": [mid]},
        headers=WRITE,
    )
    assert r_exp.status_code == 409 and r_exp.json()["detail"]["code"] == "mistake_answer_disputed"

    # Browse, analytics, learning_profile, summary, and memory MUST exclude disputed mistake!
    with ws.lease() as store, store.transaction(write=False) as conn:
        page = browse_mistakes(conn, nb_id, MistakeBrowseRequest())
        assert page.retry_ids == []
        assert page.default_retryable == 0
        an = analytics.compute_course_analytics(conn, nb_id)
        assert an["overview"]["active_mistakes"] == 0
        assert an["weak_points"] == []
        assert compute_course_topic_masteries(conn, nb_id) == []
        assert collect_deliberate_weak_memory_guidance(conn, notebook_id=nb_id, question="InnoDB 数据页") is None
    summary = client.get(f"/api/v1/notebooks/{nb_id}/forge/summary").json()
    assert summary["active_mistakes"] == 0
    assert summary["quiz_accuracy_7d"] is None

    # Step 2: Apply corrected_answer="B" -> preserves original_answer="A", enables retry graded against "B",
    # and re-evaluates student's prior "B" attempt as correct so weak_points stay clean!
    p2 = client.patch(
        f"/api/v1/notebooks/{nb_id}/forge/mistakes/{mid}",
        json={"corrected_answer": "B"},
        headers=WRITE,
    )
    assert p2.status_code == 200, p2.text
    m2 = p2.json()
    assert m2["answer"] == "B"
    assert m2["corrected_answer"] == "B"
    assert m2["original_answer"] == "A"
    assert m2["answer_disputed"] is False
    assert m2["correct_option_indices"] == [1]

    # P1-2: Summary quiz_accuracy_7d MUST match analytics after correction (1.0, not stale 0.0)
    summary_after_fix = client.get(f"/api/v1/notebooks/{nb_id}/forge/summary").json()
    assert summary_after_fix["quiz_accuracy_7d"] == 1.0
    assert summary_after_fix["active_mistakes"] == 0

    retry = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes",
        json={"mode": "mistake_retry", "mistake_ids": [mid]},
        headers=WRITE,
    )
    assert retry.status_code == 200, retry.text
    retry_sess = retry.json()
    assert retry_sess["questions"][0]["answer"] == "B"

    # Answering "B" in retry MUST now grade as CORRECT (not wrong against old key "A"!)
    g_retry = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes/{retry_sess['id']}/answer",
        json={"question_index": 0, "user_answer": "B"},
        headers=WRITE,
    )
    assert g_retry.status_code == 200
    assert g_retry.json()["is_correct"] is True
    assert g_retry.json()["expected_answer"] == "B"

    # Re-evaluated analytics & mastery reflect 100% accuracy (0 weak points!)
    with ws.lease() as store, store.transaction(write=False) as conn:
        an2 = analytics.compute_course_analytics(conn, nb_id)
        assert an2["overview"]["overall_accuracy"] == 1.0
        assert an2["weak_points"] == []
        tm2 = compute_course_topic_masteries(conn, nb_id)
        assert len(tm2) == 1 and tm2[0].correct_count == tm2[0].attempt_count == 2
        assert tm2[0].mistake_count == 0

    # Step 3: If corrected_answer="C" instead (so student's earlier "B" was genuinely wrong!),
    # the mistake stays active as a real weak point and grades against "C"!
    p3 = client.patch(
        f"/api/v1/notebooks/{nb_id}/forge/mistakes/{mid}",
        json={"corrected_answer": "C"},
        headers=WRITE,
    )
    assert p3.status_code == 200 and p3.json()["answer"] == "C" and p3.json()["original_answer"] == "A"
    with ws.lease() as store, store.transaction(write=False) as conn:
        an3 = analytics.compute_course_analytics(conn, nb_id)
        assert an3["overview"]["active_mistakes"] == 1
        assert [w["knowledge_point"] for w in an3["weak_points"]] == ["数据页大小"]


def test_c07_redisputing_already_corrected_mistake_suspends_retry_and_excludes_stats(isolated_env) -> None:
    """P1-3 + P1-2: Re-marking answer_disputed=True on an already-corrected mistake must suspend retry & stats."""
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "复议闭环"}, headers=WRITE).json()["id"]
    now = utc_now()
    q = QuizQuestion(
        index=0,
        type="single_choice",
        stem="InnoDB 默认数据页大小是多少？",
        options=["A. 4 KB", "B. 16 KB", "C. 64 KB", "D. 128 KB"],
        answer="A",
        explanation="原解析。",
        knowledge_point="页大小",
    )
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO forge_quiz_sessions "
            "(id, notebook_id, title, mode, difficulty, generation_mode, config_json, questions_json, "
            " answers_json, total_count, correct_count, status, source_ids_json, created_at, updated_at) "
            "VALUES ('sess-p13', ?, '小测', 'instant', 'L2', 'llm', '{}', ?, '{}', 1, 0, 'in_progress', '[]', ?, ?)",
            (nb_id, json.dumps([q.model_dump()], ensure_ascii=False), now, now),
        )

    assert client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes/sess-p13/answer",
        json={"question_index": 0, "user_answer": "B"},
        headers=WRITE,
    ).status_code == 200
    [mistake] = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()
    mid = mistake["id"]

    # First correct to "C" (so student's "B" is still wrong and item is retryable)
    c1 = client.patch(
        f"/api/v1/notebooks/{nb_id}/forge/mistakes/{mid}",
        json={"corrected_answer": "C"},
        headers=WRITE,
    )
    assert c1.status_code == 200 and c1.json()["corrected_answer"] == "C" and c1.json()["answer_disputed"] is False
    with ws.lease() as store, store.transaction(write=False) as conn:
        assert mid in browse_mistakes(conn, nb_id, MistakeBrowseRequest()).retry_ids

    # Now re-dispute WITHOUT clearing corrected_answer -> must suspend retry & exclude from analytics/summary!
    d2 = client.patch(
        f"/api/v1/notebooks/{nb_id}/forge/mistakes/{mid}",
        json={"answer_disputed": True, "dispute_reason": "更正为 C 后仍存在疑点"},
        headers=WRITE,
    )
    assert d2.status_code == 200, d2.text
    body = d2.json()
    assert body["answer_disputed"] is True
    assert body["corrected_answer"] == "C"
    assert body["original_answer"] == "A"

    with ws.lease() as store, store.transaction(write=False) as conn:
        page = browse_mistakes(conn, nb_id, MistakeBrowseRequest())
        assert mid not in page.retry_ids
        assert page.default_retryable == 0
        an = analytics.compute_course_analytics(conn, nb_id)
        assert an["overview"]["active_mistakes"] == 0
        assert an["overview"]["quiz_accuracy_7d"] is None
        assert an["weak_points"] == []
        assert compute_course_topic_masteries(conn, nb_id) == []

    summary = client.get(f"/api/v1/notebooks/{nb_id}/forge/summary").json()
    assert summary["active_mistakes"] == 0
    assert summary["quiz_accuracy_7d"] is None

    r_exp = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes",
        json={"mode": "mistake_retry", "mistake_ids": [mid]},
        headers=WRITE,
    )
    assert r_exp.status_code == 409 and r_exp.json()["detail"]["code"] == "mistake_answer_disputed"


def test_a03_unit_mismatch_nonnumeric_distractor_and_true_false_conflicts() -> None:
    """P1-4: Explicit unit mismatch must never fall back to bare number; non-numeric distractors & TF covered."""
    src = "存储引擎规范：InnoDB 默认数据页大小为 16KB，日志缓冲默认刷新周期为 1 秒。"

    # 1. Explicit unit conflict: 16MB vs source 16KB MUST be caught (never fall back to bare '16')
    q_unit_bad = QuizQuestion(
        index=0,
        type="single_choice",
        stem="InnoDB 默认数据页大小是多少？",
        options=["A. 16B", "B. 16KB", "C. 16MB", "D. 16GB"],
        answer="C",
        explanation="默认 16MB。",
    )
    issues_unit = verifier_service.audit_quiz_source_key_conflicts([q_unit_bad], src)
    assert len(issues_unit) == 1 and issues_unit[0].verify_kind == "source_key_conflict"

    # Positive control: matching 16KB must NOT be flagged
    q_unit_ok = q_unit_bad.model_copy(update={"answer": "B"})
    assert verifier_service.audit_quiz_source_key_conflicts([q_unit_ok], src) == []

    # 2. Non-numeric distractor ("D. 以上都不对") must NOT disable conflict detection on wrong numeric answer
    q_nonnum = QuizQuestion(
        index=0,
        type="single_choice",
        stem="InnoDB 默认数据页大小是多少？",
        options=["A. 8KB", "B. 16KB", "C. 32KB", "D. 以上都不对"],
        answer="A",
        explanation="默认 8KB。",
    )
    issues_nonnum = verifier_service.audit_quiz_source_key_conflicts([q_nonnum], src)
    assert len(issues_nonnum) == 1 and issues_nonnum[0].verify_kind == "source_key_conflict"

    # Non-numeric answer D stays free of false positives
    assert verifier_service.audit_quiz_source_key_conflicts([q_nonnum.model_copy(update={"answer": "D"})], src) == []

    # 3. true_false numeric conflict: stem asserts 8KB with answer=True vs source 16KB
    q_tf_bad = QuizQuestion(
        index=0,
        type="true_false",
        stem="InnoDB 存储引擎默认数据页大小为 8KB。",
        options=["正确", "错误"],
        answer=True,
        explanation="正确。",
    )
    issues_tf = verifier_service.audit_quiz_source_key_conflicts([q_tf_bad], src)
    assert len(issues_tf) == 1 and issues_tf[0].verify_kind == "source_key_conflict"

    # 4. true_false unit conflict: 16MB vs 16KB with answer=True
    q_tf_unit_bad = q_tf_bad.model_copy(update={"stem": "InnoDB 存储引擎默认数据页大小为 16MB。"})
    issues_tf_unit = verifier_service.audit_quiz_source_key_conflicts([q_tf_unit_bad], src)
    assert len(issues_tf_unit) == 1 and issues_tf_unit[0].verify_kind == "source_key_conflict"

    # 5. Anti-false-positive controls for true_false (matching true, valid false, negated, comparative)
    for safe_q in (
        q_tf_bad.model_copy(update={"stem": "InnoDB 存储引擎默认数据页大小为 16KB。", "answer": True}),
        q_tf_bad.model_copy(update={"answer": False}),
        q_tf_bad.model_copy(update={"stem": "InnoDB 存储引擎默认数据页大小不是 8KB。", "answer": True}),
        q_tf_bad.model_copy(update={"stem": "InnoDB 存储引擎默认数据页大小大于 8KB。", "answer": True}),
    ):
        assert verifier_service.audit_quiz_source_key_conflicts([safe_q], src) == []
