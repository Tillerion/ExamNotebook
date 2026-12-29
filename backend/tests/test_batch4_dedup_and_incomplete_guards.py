"""Item 136 Batch 4 Commit 2 regressions: C06, C09, D07, C11, C13."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.db import utc_now
from backend.workspace.forge import (
    book_service,
    chat_mistake_import,
    flashcard_service,
    quiz_service,
    verifier_service,
)
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget
from backend.workspace.forge.models import (
    FlashcardCreateRequest,
    FlashcardGenerateRequest,
    QuizBatchSubmitRequest,
    QuizCreateRequest,
    QuizQuestion,
)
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


def _seed_source(ws, nb_id: str, filename: str = "原卷.pdf", text: str = "数据库原卷试题与解析") -> str:
    sid = "src-b4-" + filename
    now = utc_now()
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO sources (id, notebook_id, filename, kind, mime, size, sha256, storage_key, version, index_status, created_at) "
            "VALUES (?, ?, ?, 'pdf', 'application/pdf', ?, ?, ?, 1, 'ready', ?)",
            (sid, nb_id, filename, len(text.encode("utf-8")), f"sha-{sid}", f"{nb_id}/{sid}", now),
        )
        conn.execute(
            "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
            "VALUES (?, ?, ?, 1, 1, 1, '{\"kind\":\"pdf\",\"page\":1}', ?)",
            (f"chk-{sid}", nb_id, sid, text),
        )
    return sid


def _fake_target() -> ForgeRuntimeTarget:
    cfg = ProviderRuntimeConfig(
        id="prov-b4",
        preset_id="deepseek",
        name="Mock",
        protocol="openai_compat",
        base_url="http://127.0.0.1:18999/v1",
        api_key="sk-mock",
        enabled=True,
        models=[ProviderModelEntry(id="mock-model", display_name="mock-model", enabled=True, context_window=128_000)],
    )
    return ForgeRuntimeTarget(kind="hub", cfg=cfg, model_id="mock-model", display_label="Mock · mock-model")


def test_c06_same_stem_different_options_preserved_same_and_cross_batch(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "数据库"}, headers=WRITE).json()["id"]
    sid = _seed_source(ws, nb_id)
    shared_stem = "下列关于数据库事务隔离级别与并发控制的说法中，正确的是哪一项？"

    q1 = {
        "type": "single_choice",
        "stem": shared_stem,
        "options": ["A. 读未提交可避免脏读", "B. 可串行化可避免幻读", "C. 读已提交可避免不可重复读", "D. 脏读属于写偏斜"],
        "answer": "B",
        "explanation": "可串行化隔离级别最高，可避免幻读。",
        "knowledge_point": "事务隔离",
        "source_citation": "原卷.pdf",
        "hint": "",
    }
    q2 = {
        "type": "single_choice",
        "stem": shared_stem,
        "options": ["A. 两阶段锁保证无死锁", "B. 共享锁与排他锁互斥", "C. MVCC 不需要版本号", "D. 死锁只能预防不能检测"],
        "answer": "B",
        "explanation": "S 锁与 X 锁互斥。",
        "knowledge_point": "并发锁",
        "source_citation": "原卷.pdf",
        "hint": "",
    }
    # L1 audit must NOT flag same-stem different-options as duplicate
    l1_issues = verifier_service.audit_quiz_structure([QuizQuestion(index=0, **q1), QuizQuestion(index=1, **q2)])
    assert l1_issues == []

    # True duplicate (same stem AND same options) MUST still be rejected
    with pytest.raises(Exception):
        quiz_service._validate_quiz_questions(
            [QuizQuestion(index=0, **q1), QuizQuestion(index=1, **q1)],
            quiz_service.Counter({"single_choice": 2}),
        )

    # Multi-batch auto-quiz (follow_source) must keep q1 in batch 1 and q2 in batch 2
    calls = 0

    async def fake_llm(_target, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ForgeLLMResult(
                text=json.dumps({"title": "事务原卷", "has_more": True, "questions": [q1]}, ensure_ascii=False),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
            )
        return ForgeLLMResult(
            text=json.dumps({"title": "事务原卷", "has_more": False, "questions": [q2]}, ensure_ascii=False),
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
                QuizCreateRequest(
                    mode="instant",
                    count_mode="auto",
                    auto_strategy="follow_source",
                    counts={},
                    source_ids=[sid],
                ),
            )
        )
    assert session.total_count == 2
    assert len(session.questions) == 2
    assert session.questions[0].options != session.questions[1].options


def test_d07_same_stem_with_different_image_or_answer_creates_distinct_mistakes(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "电路分析"}, headers=WRITE).json()["id"]
    now = utc_now()
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) VALUES ('cv-d07', ?, '拍题', ?, ?)",
                (nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, position, role, content_json, status, created_at) "
                "VALUES ('m-d07', 'cv-d07', 1, 'user', '{}', 'complete', ?)",
                (now,),
            )
            import hashlib

            img1_bytes = b"\x89PNG"
            img2_bytes = b"\xff\xd8\xff\xe0"
            conn.execute(
                "INSERT INTO chat_attachments (id, notebook_id, conversation_id, message_id, kind, filename, mime, byte_size, width, height, sha256, content_blob, created_at) "
                "VALUES ('att-img1', ?, 'cv-d07', 'm-d07', 'image', 'circuit1.png', 'image/png', ?, 10, 10, ?, ?, ?)",
                (nb_id, len(img1_bytes), hashlib.sha256(img1_bytes).hexdigest(), img1_bytes, now),
            )
            conn.execute(
                "INSERT INTO chat_attachments (id, notebook_id, conversation_id, message_id, kind, filename, mime, byte_size, width, height, sha256, content_blob, created_at) "
                "VALUES ('att-img2', ?, 'cv-d07', 'm-d07', 'image', 'circuit2.png', 'image/png', ?, 10, 10, ?, ?, ?)",
                (nb_id, len(img2_bytes), hashlib.sha256(img2_bytes).hexdigest(), img2_bytes, now),
            )

        # 1. Original image + answer 2A
        r1 = chat_mistake_import.save_extracted_chat_mistakes(
            store,
            nb_id,
            chat_mistake_import.SaveChatMistakesRequest(
                items=[
                    chat_mistake_import.SaveChatMistakeItem(
                        question_type="fill_blank",
                        stem="如图所示，求支路电流 I 的大小。",
                        answer="2A",
                        keep_images=True,
                    )
                ],
                source_attachment_ids=["att-img1"],
            ),
        )
        assert r1.added == 1 and r1.existing == 0

        # 2. Same stem + DIFFERENT image (same answer!) -> MUST NOT be swallowed!
        r2 = chat_mistake_import.save_extracted_chat_mistakes(
            store,
            nb_id,
            chat_mistake_import.SaveChatMistakesRequest(
                items=[
                    chat_mistake_import.SaveChatMistakeItem(
                        question_type="fill_blank",
                        stem="如图所示，求支路电流 I 的大小。",
                        answer="2A",
                        keep_images=True,
                    )
                ],
                source_attachment_ids=["att-img2"],
            ),
        )
        assert r2.added == 1 and r2.existing == 0

        # 3. Same stem + same image1 + DIFFERENT answer (5A) -> MUST NOT be swallowed!
        r3 = chat_mistake_import.save_extracted_chat_mistakes(
            store,
            nb_id,
            chat_mistake_import.SaveChatMistakesRequest(
                items=[
                    chat_mistake_import.SaveChatMistakeItem(
                        question_type="fill_blank",
                        stem="如图所示，求支路电流 I 的大小。",
                        answer="5A",
                        keep_images=True,
                    )
                ],
                source_attachment_ids=["att-img1"],
            ),
        )
        assert r3.added == 1 and r3.existing == 0

        # 4. Exact duplicate (same stem + image1 + 2A) -> idempotent existing=1
        r4 = chat_mistake_import.save_extracted_chat_mistakes(
            store,
            nb_id,
            chat_mistake_import.SaveChatMistakesRequest(
                items=[
                    chat_mistake_import.SaveChatMistakeItem(
                        question_type="fill_blank",
                        stem="如图所示，求支路电流 I 的大小。",
                        answer="2A",
                        keep_images=True,
                    )
                ],
                source_attachment_ids=["att-img1"],
            ),
        )
        assert r4.added == 0 and r4.existing == 1

    mistakes = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()
    assert len(mistakes) == 3


def test_c09_same_front_different_back_flashcards_are_not_overwritten_or_dropped(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "计算机网络"}, headers=WRITE).json()["id"]
    sid = _seed_source(ws, nb_id, filename="网络讲义.pdf", text="TCP 与 OSI 模型知识点")
    now = utc_now()

    # Part A: Book save with same front, different back
    with ws.lease() as store, store.transaction(write=True) as conn:
        flashcard_service.create_flashcard(
            conn, nb_id, FlashcardCreateRequest(front="什么是滑动窗口", back="旧解释：发送方维护连续序号窗口。")
        )
        conn.execute(
            "INSERT INTO forge_books (id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json, source_ids_json, conversation_ids_json, revision, created_at, updated_at) "
            "VALUES ('bk-c09', ?, '网络教材', '', 'standard', 'completed', '{}', '{}', '[]', '[]', 1, ?, ?)",
            (nb_id, now, now),
        )
        conn.execute(
            "INSERT INTO forge_book_chapters (id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag, estimated_minutes, key_concepts_json, created_at, updated_at) "
            "VALUES ('ch-c09', 'bk-c09', ?, 1, '传输层', '', 'ready', 'normal', 10, '[]', ?, ?)",
            (nb_id, now, now),
        )
        conn.execute(
            "INSERT INTO forge_book_blocks (id, chapter_id, book_id, notebook_id, block_index, block_type, title, content_json, source_refs_json, revision, created_at, updated_at) "
            "VALUES ('blk-c09', 'ch-c09', 'bk-c09', ?, 1, 'flashcards', '记忆卡', ?, '[]', 1, ?, ?)",
            (
                nb_id,
                json.dumps(
                    {
                        "intro": "",
                        "cards": [
                            {
                                "id": "c-new",
                                "card_type": "qa",
                                "front": "什么是滑动窗口",
                                "back": "新解释：接收方通过 rwnd 动态通告剩余缓存空间实现流量控制。",
                                "hint": "",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                now,
                now,
            ),
        )
        res = book_service.save_book_card_to_flashcards(
            conn, nb_id, "bk-c09", "blk-c09", book_service.BookSaveFlashcardRequest(card_id="c-new")
        )
        assert res["added"] is True
        # Saving the exact same (front, back) again stays idempotent
        res_dup = book_service.save_book_card_to_flashcards(
            conn, nb_id, "bk-c09", "blk-c09", book_service.BookSaveFlashcardRequest(card_id="c-new")
        )
        assert res_dup["added"] is False

    # Part B: Existing deck card with same front must NOT block generating/saving a new card with different back
    async def fake_fc_llm(_target, **_kwargs):
        return ForgeLLMResult(
            text=json.dumps(
                {
                    "has_more": False,
                    "cards": [
                        {"card_type": "qa", "front": "什么是滑动窗口", "back": "补充角度：窗口大小受拥塞窗口 cwnd 与接收窗口 rwnd 最小值限制。", "hint": "", "source_citation": "", "tags": ["拥塞控制"]},
                    ],
                },
                ensure_ascii=False,
            ),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-model",
        )

    with (
        ws.lease() as store,
        patch.object(flashcard_service, "resolve_forge_provider_runtime", return_value=_fake_target()),
        patch.object(flashcard_service, "call_forge_llm_with_runtime", side_effect=fake_fc_llm),
    ):
        gen = asyncio.run(
            flashcard_service.generate_flashcards_batch(
                store,
                nb_id,
                FlashcardGenerateRequest(count=1, count_mode="fixed", source_ids=[sid]),
            )
        )
    assert len(gen) == 1
    assert gen[0].back == "补充角度：窗口大小受拥塞窗口 cwnd 与接收窗口 rwnd 最小值限制。"
    deck = client.get(f"/api/v1/notebooks/{nb_id}/forge/flashcards").json()
    assert len(deck["cards"]) == 3
    assert len({c["back"] for c in deck["cards"]}) == 3


@pytest.mark.parametrize("failure_kind", ["truncated", "corrupt_json", "malformed_item", "empty_after_has_more"])
def test_c11_incomplete_followup_batch_never_published_as_complete_quiz(isolated_env, failure_kind: str) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": f"C11-{failure_kind}"}, headers=WRITE).json()["id"]
    sid = _seed_source(ws, nb_id)

    batch1_qs = [
        {
            "type": "single_choice",
            "stem": f"原卷第 {i} 题：关于算法复杂度的说法正确的是？",
            "options": [f"A. 选项{i}a", f"B. 选项{i}b", f"C. 选项{i}c", f"D. 选项{i}d"],
            "answer": "A",
            "explanation": f"第 {i} 题解析。",
            "knowledge_point": "算法复杂度",
            "source_citation": "原卷.pdf",
            "hint": "",
        }
        for i in range(1, 4)
    ]
    call_no = 0

    async def fake_llm(_target, **_kwargs):
        nonlocal call_no
        call_no += 1
        if call_no == 1:
            return ForgeLLMResult(
                text=json.dumps({"title": "算法原卷", "has_more": True, "questions": batch1_qs}, ensure_ascii=False),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
            )
        if failure_kind == "truncated":
            return ForgeLLMResult(
                text='{"title":"算法原卷","has_more":false,"questions":[{"type":"single_choice","stem":"半截',
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
                truncated=True,
            )
        if failure_kind == "corrupt_json":
            return ForgeLLMResult(
                text="not json at all",
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
            )
        if failure_kind == "malformed_item":
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "title": "算法原卷",
                        "has_more": False,
                        "questions": [
                            {
                                "type": "single_choice",
                                "stem": "残缺第4题",
                                "options": ["A. 只有一个选项"],
                                "answer": "A",
                                "explanation": "",
                                "knowledge_point": "算法",
                                "source_citation": "",
                                "hint": "",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-model",
            )
        return ForgeLLMResult(
            text=json.dumps({"title": "算法原卷", "has_more": False, "questions": []}, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-model",
        )

    with (
        ws.lease() as store,
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=_fake_target()),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_llm),
    ):
        with pytest.raises(quiz_service.WorkspaceError) as exc_info:
            asyncio.run(
                quiz_service.create_quiz_session(
                    store,
                    nb_id,
                    QuizCreateRequest(
                        mode="instant",
                        count_mode="auto",
                        auto_strategy="follow_source",
                        counts={},
                        source_ids=[sid],
                    ),
                )
            )
        expected_code = "forge_output_truncated" if failure_kind == "truncated" else "forge_incomplete_quiz_batch"
        assert exc_info.value.status == 502
        assert exc_info.value.code == expected_code

    # Crucially, NO incomplete quiz session may be published into forge_quiz_sessions!
    assert client.get(f"/api/v1/notebooks/{nb_id}/forge/quizzes").json() == []


def test_c13_empty_mock_quiz_submission_rejected_and_not_locked(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "模拟卷保护"}, headers=WRITE).json()["id"]
    now = utc_now()
    q1 = QuizQuestion(
        index=0,
        type="single_choice",
        stem="1 + 1 = ?",
        options=["A. 1", "B. 2", "C. 3", "D. 4"],
        answer="B",
        explanation="1+1=2。",
        knowledge_point="加法",
    )
    q2 = QuizQuestion(
        index=1,
        type="true_false",
        stem="2 是偶数。",
        options=["正确", "错误"],
        answer=True,
        explanation="2 能被 2 整除。",
        knowledge_point="奇偶性",
    )
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO forge_quiz_sessions "
            "(id, notebook_id, title, mode, difficulty, generation_mode, config_json, questions_json, "
            " answers_json, total_count, correct_count, status, source_ids_json, created_at, updated_at) "
            "VALUES ('mock-c13', ?, '模拟测试', 'mock', 'L2', 'llm', '{}', ?, '{}', 2, 0, 'in_progress', '[]', ?, ?)",
            (nb_id, json.dumps([q1.model_dump(), q2.model_dump()], ensure_ascii=False), now, now),
        )

    # Empty dict or whitespace-only answers MUST be rejected (400), leaving session unlocked & 0 mistakes
    for empty_answers in ({}, {"0": "", "1": ""}, {"0": "   ", "1": None}):
        resp = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/quizzes/mock-c13/submit",
            json={"answers": empty_answers},
            headers=WRITE,
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "mock_quiz_empty_submission"

    sessions = client.get(f"/api/v1/notebooks/{nb_id}/forge/quizzes").json()
    assert sessions[0]["status"] == "in_progress"
    assert sessions[0]["score"] is None
    assert client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json() == []

    # Answering at least 1 question allows submission and grades properly
    ok_resp = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/quizzes/mock-c13/submit",
        json={"answers": {"0": "B", "1": ""}},
        headers=WRITE,
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["status"] == "completed"
    assert ok_resp.json()["correct_count"] == 1
    assert ok_resp.json()["score"] == 50.0


def test_c11_max_batches_with_has_more_marks_incomplete_and_preserves_checkpoint(isolated_env) -> None:
    """P1-5: When bounded drip-feed hits max_batches with has_more=True, mark incomplete & keep checkpoint."""
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "C11上限断点"}, headers=WRITE).json()["id"]
    sid = _seed_source(ws, nb_id, filename="大题库原卷.pdf", text="1. 算法题库 2. 数据结构原卷")
    drip = 0

    async def fake_drip(_target, **_kwargs):
        nonlocal drip
        drip += 1
        q = {
            "type": "single_choice",
            "stem": f"原卷第 {drip} 题：时间复杂度分析正确的是？",
            "options": [f"A. O(n^{drip + 1})", f"B. O(n^{drip + 1} log n)", f"C. O({drip + 1}^n)", "D. O(1)"],
            "answer": "A",
            "explanation": f"第 {drip} 题解析。",
            "knowledge_point": "复杂度",
            "source_citation": "大题库原卷.pdf",
            "hint": "",
        }
        return ForgeLLMResult(
            text=json.dumps({"title": "大题库原卷", "has_more": True, "questions": [q]}, ensure_ascii=False),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-model",
        )

    with (
        ws.lease() as store,
        patch.object(quiz_service, "resolve_forge_provider_runtime", return_value=_fake_target()),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_drip),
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
                    max_total_count=50,
                    source_ids=[sid],
                ),
            )
        )
    assert session.total_count == drip
    assert session.config.get("incomplete_extraction") is True
    assert session.config.get("extracted_count") == drip
    assert "has_more=true" in str(session.config.get("incomplete_reason") or "")
    with ws.lease() as store, store.transaction(write=False) as conn:
        cp_count = conn.execute(
            "SELECT COUNT(*) FROM forge_quiz_checkpoints WHERE notebook_id = ?", (nb_id,)
        ).fetchone()[0]
        assert cp_count == 1
