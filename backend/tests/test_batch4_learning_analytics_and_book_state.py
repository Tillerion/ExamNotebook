"""Item 136 Batch 4 Commit 1 regressions: C03, C05, C08, C10, C12."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import analytics, book_service, flashcard_service, quiz_service
from backend.workspace.forge.models import (
    FlashcardCreateRequest,
    FlashcardReviewRequest,
    MistakeUpdateRequest,
    QuizAnswerRequest,
    QuizQuestion,
)
from backend.workspace.learning_profile import (
    build_course_memory_prompt_context,
    build_forge_weakness_focus_prompt,
    compute_course_topic_masteries,
    compute_timestamped_mastery,
    rebuild_course_profile_summary,
)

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


def _seed_book_with_quiz_and_card(conn, nb_id: str, *, book_id: str = "book-1") -> tuple[str, str]:
    now = utc_now()
    conn.execute(
        "INSERT INTO forge_books "
        "(id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json, "
        " source_ids_json, conversation_ids_json, revision, created_at, updated_at) "
        "VALUES (?, ?, '数据库精讲', '', 'standard', 'completed', '{}', '{}', '[]', '[]', 1, ?, ?)",
        (book_id, nb_id, now, now),
    )
    conn.execute(
        "INSERT INTO forge_book_chapters "
        "(id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag, "
        " estimated_minutes, key_concepts_json, created_at, updated_at) "
        "VALUES ('ch-1', ?, ?, 1, '事务与并发', '', 'ready', 'normal', 10, '[]', ?, ?)",
        (book_id, nb_id, now, now),
    )
    quiz_blk_id = "blk-quiz"
    fc_blk_id = "blk-fc"
    q_content = {
        "intro": "检验理解",
        "questions": [
            {
                "id": "q-1",
                "question_type": "single_choice",
                "stem": "下列哪种隔离级别可彻底避免幻读？",
                "options": ["A. 读未提交", "B. 读已提交", "C. 可串行化", "D. 快照隔离"],
                "answer": "C",
                "explanation": "可串行化通过严格顺序执行避免幻读。",
                "knowledge_point": "事务隔离级别",
            }
        ],
    }
    fc_content = {
        "intro": "核心记忆卡",
        "cards": [
            {
                "id": "c-1",
                "card_type": "qa",
                "front": "事务 ACID 中 I 的含义？",
                "back": "隔离性（Isolation）：并发事务互不干扰。",
                "hint": "思考并发控制",
            }
        ],
    }
    conn.execute(
        "INSERT INTO forge_book_blocks "
        "(id, chapter_id, book_id, notebook_id, block_index, block_type, title, content_json, "
        " source_refs_json, revision, created_at, updated_at) "
        "VALUES (?, 'ch-1', ?, ?, 1, 'checkpoint_quiz', '随堂快检', ?, '[]', 1, ?, ?)",
        (quiz_blk_id, book_id, nb_id, json.dumps(q_content, ensure_ascii=False), now, now),
    )
    conn.execute(
        "INSERT INTO forge_book_blocks "
        "(id, chapter_id, book_id, notebook_id, block_index, block_type, title, content_json, "
        " source_refs_json, revision, created_at, updated_at) "
        "VALUES (?, 'ch-1', ?, ?, 2, 'flashcards', '重点记忆卡', ?, '[]', 1, ?, ?)",
        (fc_blk_id, book_id, nb_id, json.dumps(fc_content, ensure_ascii=False), now, now),
    )
    return quiz_blk_id, fc_blk_id


def test_c03_no_double_counting_and_note_edit_preserves_mastery(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "高等数学"}, headers=WRITE).json()["id"]
    q1 = QuizQuestion(
        index=0,
        type="single_choice",
        stem="lim(x->0) sin(x)/x 等于多少？",
        options=["A. 1", "B. 0", "C. 2", "D. 不存在"],
        answer="A",
        explanation="重要极限。",
        knowledge_point="重要极限",
    )

    with ws.lease() as store, store.transaction(write=True) as conn:
        s1 = "sess-c03-1"
        conn.execute(
            "INSERT INTO forge_quiz_sessions "
            "(id, notebook_id, title, mode, difficulty, generation_mode, config_json, questions_json, "
            " answers_json, total_count, correct_count, status, source_ids_json, created_at, updated_at) "
            "VALUES (?, ?, '初测', 'instant', 'L2', 'llm', '{}', ?, '{}', 1, 0, 'in_progress', '[]', ?, ?)",
            (s1, nb_id, json.dumps([q1.model_dump()], ensure_ascii=False), "2026-12-01T10:00:00Z", "2026-12-01T10:00:00Z"),
        )
        # 1st attempt: wrong
        quiz_service.answer_quiz_question(conn, nb_id, s1, QuizAnswerRequest(question_index=0, user_answer="B"))
        conn.execute("UPDATE forge_quiz_attempts SET created_at = '2026-12-01T10:00:00Z' WHERE session_id = ?", (s1,))
        conn.execute("UPDATE forge_mistakes SET created_at = '2026-12-01T10:00:00Z', updated_at = '2026-12-01T10:00:00Z' WHERE notebook_id = ?", (nb_id,))
        m_id = conn.execute("SELECT id FROM forge_mistakes WHERE notebook_id = ?", (nb_id,)).fetchone()["id"]

        # 2nd attempt: retry right
        s2 = "sess-c03-2"
        q1_retry = q1.model_copy(update={"mistake_id": m_id})
        conn.execute(
            "INSERT INTO forge_quiz_sessions "
            "(id, notebook_id, title, mode, difficulty, generation_mode, config_json, questions_json, "
            " answers_json, total_count, correct_count, status, source_ids_json, created_at, updated_at) "
            "VALUES (?, ?, '重练', 'mistake_retry', 'L2', 'grounded_offline', '{}', ?, '{}', 1, 0, 'in_progress', '[]', ?, ?)",
            (s2, nb_id, json.dumps([q1_retry.model_dump()], ensure_ascii=False), "2026-12-02T10:00:00Z", "2026-12-02T10:00:00Z"),
        )
        quiz_service.answer_quiz_question(conn, nb_id, s2, QuizAnswerRequest(question_index=0, user_answer="A"))
        conn.execute("UPDATE forge_quiz_attempts SET created_at = '2026-12-02T10:00:00Z' WHERE session_id = ?", (s2,))
        conn.execute("UPDATE forge_mistakes SET updated_at = '2026-12-02T10:00:00Z' WHERE id = ?", (m_id,))

        # Verify 2 attempts (wrong then right) are counted as 2, NEVER 4!
        masteries = compute_course_topic_masteries(conn, nb_id)
        assert len(masteries) == 1
        assert masteries[0].attempt_count == 2
        assert masteries[0].correct_count == 1
        assert masteries[0].mistake_count == 1
        assert masteries[0].mastery_score == pytest.approx(round(1.0 / (0.95 + 1.0), 4))

        # Add a later wrong attempt on Dec 3, then edit mistake note/tags/reasons -> mastery MUST NOT change!
        conn.execute(
            "INSERT INTO forge_quiz_attempts "
            "(id, session_id, notebook_id, question_index, question_type, knowledge_point, is_correct, user_answer_json, elapsed_ms, created_at) "
            "VALUES (?, ?, ?, 0, 'single_choice', '重要极限', 0, '\"C\"', 0, '2026-12-03T10:00:00Z')",
            (str(uuid.uuid4()), s1, nb_id),
        )
        before = compute_course_topic_masteries(conn, nb_id)[0]
        an_before = analytics.compute_course_analytics(conn, nb_id)

        quiz_service.update_mistake(
            conn,
            nb_id,
            m_id,
            MistakeUpdateRequest(user_note="注意等价无穷小替换条件", tags=["高频"], reasons=["公式误用"]),
        )
        after = compute_course_topic_masteries(conn, nb_id)[0]
        an_after = analytics.compute_course_analytics(conn, nb_id)

        assert after.attempt_count == before.attempt_count == 3
        assert after.correct_count == before.correct_count == 1
        assert after.mastery_score == before.mastery_score
        assert after.days_ago == before.days_ago
        assert an_after["weak_points"] == an_before["weak_points"]


def test_c05_book_correct_answer_saved_as_good_not_error(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "数据库"}, headers=WRITE).json()["id"]
    with ws.lease() as store, store.transaction(write=True) as conn:
        quiz_blk_id, _ = _seed_book_with_quiz_and_card(conn, nb_id)

    # Record a CORRECT answer in reader state, then save to mistake book
    r_patch = client.patch(
        f"/api/v1/notebooks/{nb_id}/forge/books/book-1/reader-state",
        json={"quiz_answers": {f"{quiz_blk_id}:q-1": {"selected": "C. 可串行化", "is_correct": True, "revealed": True}}},
        headers=WRITE,
    )
    assert r_patch.status_code == 200

    r_save = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/books/book-1/blocks/{quiz_blk_id}/save-mistake",
        json={"question_id": "q-1", "user_answer": "C. 可串行化"},
        headers=WRITE,
    )
    assert r_save.status_code == 200, r_save.text
    assert r_save.json()["added"] is True
    assert r_save.json()["as_good"] is True

    mistakes = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()
    assert len(mistakes) == 1
    assert mistakes[0]["saved_as_good"] is True
    assert mistakes[0]["wrong_count"] == 0

    # Analytics & learning profile must NOT count this bookmark as an active error or weak point
    with ws.lease() as store, store.transaction(write=False) as conn:
        an = analytics.compute_course_analytics(conn, nb_id)
        assert an["overview"]["active_mistakes"] == 0
        assert an["weak_points"] == []
        masteries = compute_course_topic_masteries(conn, nb_id)
        assert masteries == []


def test_c08_unstudied_flashcards_never_treated_as_zero_mastery_or_crowd_out_weak_points(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "操作系统"}, headers=WRITE).json()["id"]

    with ws.lease() as store, store.transaction(write=True) as conn:
        # Create 8 brand-new unstudied flashcards (reps == 0)
        for i in range(8):
            flashcard_service.create_flashcard(
                conn,
                nb_id,
                FlashcardCreateRequest(front=f"概念 {i}", back=f"定义 {i}", tags=[f"未学新卡考点{i}"]),
            )
        # Create 1 reviewed flashcard rated Again (1) -> real studied weakness
        c_fail = flashcard_service.create_flashcard(
            conn, nb_id, FlashcardCreateRequest(front="Belady异常", back="FIFO可能触发", tags=["页面置换"])
        )
        flashcard_service.review_flashcard(conn, nb_id, c_fail.id, FlashcardReviewRequest(rating=1))

        # Create 1 real quiz weak topic (1 right, 2 wrong)
        sess_id = "sess-c08"
        now = utc_now()
        conn.execute(
            "INSERT INTO forge_quiz_sessions (id, notebook_id, title, mode, questions_json, created_at, updated_at) "
            "VALUES (?, ?, '小测', 'instant', '[]', ?, ?)",
            (sess_id, nb_id, now, now),
        )
        for idx, (ts, ok) in enumerate(
            [("2026-12-01T10:00:00Z", 0), ("2026-12-02T10:00:00Z", 1), ("2026-12-03T10:00:00Z", 0)]
        ):
            conn.execute(
                "INSERT INTO forge_quiz_attempts "
                "(id, session_id, notebook_id, question_index, question_type, knowledge_point, is_correct, created_at) "
                "VALUES (?, ?, ?, ?, 'single_choice', '死锁检测', ?, ?)",
                (str(uuid.uuid4()), sess_id, nb_id, idx, ok, ts),
            )

        masteries = compute_course_topic_masteries(conn, nb_id)
        topics = [m.topic for m in masteries]
        # None of the unstudied reps==0 cards should pollute topic_masteries as 0% weaknesses
        assert all(not t.startswith("未学新卡考点") for t in topics)
        assert set(topics) == {"页面置换", "死锁检测"}

        wf = build_forge_weakness_focus_prompt(conn, nb_id)
        assert "死锁检测" in wf
        assert "页面置换" in wf
        assert "未学新卡考点" not in wf

        mem_ctx, _ = build_course_memory_prompt_context(conn, nb_id, query="死锁")
        assert "死锁检测" in mem_ctx
        assert "未学新卡考点" not in mem_ctx

        summary = rebuild_course_profile_summary(conn, nb_id)
        assert "死锁检测" in summary.summary_markdown
        assert "未学新卡考点" not in summary.summary_markdown


def test_c12_simultaneous_answers_are_order_invariant(isolated_env) -> None:
    # Direct unit verification on compute_timestamped_mastery
    ts = "2026-12-10T10:00:00Z"
    s_ft, cap_ft = compute_timestamped_mastery([(ts, False), (ts, True)])
    s_tf, cap_tf = compute_timestamped_mastery([(ts, True), (ts, False)])
    assert s_ft == s_tf == 0.5
    assert cap_ft == cap_tf is False

    # 6 simultaneous events (spans beyond 5-slot window): still strictly permutation-invariant
    batch_a = [(ts, True), (ts, True), (ts, True), (ts, True), (ts, False), (ts, False)]
    batch_b = list(reversed(batch_a))
    batch_c = [(ts, False), (ts, True), (ts, False), (ts, True), (ts, True), (ts, True)]
    assert compute_timestamped_mastery(batch_a) == compute_timestamped_mastery(batch_b) == compute_timestamped_mastery(batch_c)

    # Mixed timestamps: earlier distinct + simultaneous batch
    t0 = "2026-12-09T10:00:00Z"
    mixed_1 = [(t0, False), (ts, False), (ts, True)]
    mixed_2 = [(ts, True), (t0, False), (ts, False)]
    assert compute_timestamped_mastery(mixed_1) == compute_timestamped_mastery(mixed_2)

    # End-to-end DB check: reverse insertion / UUID order produces identical topic mastery
    client, ws = isolated_env
    results = []
    for tag, seq in [("fwd", [0, 1, 0, 1]), ("rev", [1, 0, 1, 0])]:
        nb_id = client.post("/api/v1/notebooks", json={"title": f"C12-{tag}"}, headers=WRITE).json()["id"]
        with ws.lease() as store, store.transaction(write=True) as conn:
            now = utc_now()
            conn.execute(
                "INSERT INTO forge_quiz_sessions (id, notebook_id, title, mode, questions_json, created_at, updated_at) "
                "VALUES (?, ?, 'mock', 'mock', '[]', ?, ?)",
                (f"sess-{tag}", nb_id, now, now),
            )
            for idx, ok in enumerate(seq):
                conn.execute(
                    "INSERT INTO forge_quiz_attempts "
                    "(id, session_id, notebook_id, question_index, question_type, knowledge_point, is_correct, created_at) "
                    "VALUES (?, ?, ?, ?, 'single_choice', '同步交卷', ?, ?)",
                    (f"{tag}-att-{idx}", f"sess-{tag}", nb_id, idx, ok, ts),
                )
            results.append(compute_course_topic_masteries(conn, nb_id)[0].mastery_score)
    assert results[0] == results[1] == 0.5


def test_c10_book_saved_flags_clear_after_mistake_removal_and_flashcard_deletion(isolated_env) -> None:
    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "教材联动"}, headers=WRITE).json()["id"]
    with ws.lease() as store, store.transaction(write=True) as conn:
        quiz_blk_id, fc_blk_id = _seed_book_with_quiz_and_card(conn, nb_id)

    # Save both mistake and flashcard from book
    r_m = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/books/book-1/blocks/{quiz_blk_id}/save-mistake",
        json={"question_id": "q-1", "user_answer": "A. 读未提交"},
        headers=WRITE,
    )
    assert r_m.status_code == 200 and r_m.json()["added"] is True
    r_fc = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/books/book-1/blocks/{fc_blk_id}/save-flashcard",
        json={"card_id": "c-1"},
        headers=WRITE,
    )
    assert r_fc.status_code == 200 and r_fc.json()["added"] is True

    detail_before = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/book-1").json()
    assert f"{quiz_blk_id}:q-1" in detail_before["reader_state"]["saved_mistakes"]
    assert f"{fc_blk_id}:c-1" in detail_before["reader_state"]["saved_flashcards"]

    # Remove the mistake from Mistake Book & delete the flashcard from Flashcard Deck
    [mistake] = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()
    assert client.post(f"/api/v1/notebooks/{nb_id}/forge/mistakes/{mistake['id']}/remove", json={}, headers=WRITE).status_code == 200
    [card] = client.get(f"/api/v1/notebooks/{nb_id}/forge/flashcards").json()["cards"]
    assert client.delete(f"/api/v1/notebooks/{nb_id}/forge/flashcards/{card['id']}", headers=WRITE).status_code == 200

    # Reload book detail -> stale "已保存" flags MUST be cleared!
    detail_after = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/book-1").json()
    assert f"{quiz_blk_id}:q-1" not in detail_after["reader_state"]["saved_mistakes"]
    assert f"{fc_blk_id}:c-1" not in detail_after["reader_state"]["saved_flashcards"]

    # Re-adding both from book MUST succeed with added=True!
    r_m2 = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/books/book-1/blocks/{quiz_blk_id}/save-mistake",
        json={"question_id": "q-1", "user_answer": "A. 读未提交"},
        headers=WRITE,
    )
    assert r_m2.status_code == 200 and r_m2.json()["added"] is True
    assert f"{quiz_blk_id}:q-1" in r_m2.json()["saved_mistakes"]

    r_fc2 = client.post(
        f"/api/v1/notebooks/{nb_id}/forge/books/book-1/blocks/{fc_blk_id}/save-flashcard",
        json={"card_id": "c-1"},
        headers=WRITE,
    )
    assert r_fc2.status_code == 200 and r_fc2.json()["added"] is True
    assert f"{fc_blk_id}:c-1" in r_fc2.json()["saved_flashcards"]


def test_c10_legacy_review_only_book_mistake_preserved_on_reopen(isolated_env) -> None:
    """P2-2: Legacy pre-v2 review_only book mistake stays reconciled as saved until removed."""
    import hashlib

    client, ws = isolated_env
    nb_id = client.post("/api/v1/notebooks", json={"title": "旧教材兼容"}, headers=WRITE).json()["id"]
    now = utc_now()
    stem = "请简述两阶段提交协议的核心流程。"
    legacy_fp = hashlib.sha256(f"review_only::{stem}".encode("utf-8")).hexdigest()[:32]
    q_content = {
        "intro": "简答自测",
        "questions": [
            {
                "id": "q-sa",
                "question_type": "short_answer",
                "stem": stem,
                "options": [],
                "answer": "准备阶段与提交阶段。",
                "explanation": "2PC 分为投票和提交两阶段。",
                "knowledge_point": "分布式事务",
            }
        ],
    }

    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO forge_books "
            "(id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json, "
            " source_ids_json, conversation_ids_json, revision, created_at, updated_at) "
            "VALUES ('book-legacy', ?, '旧版教材', '', 'standard', 'completed', '{}', '{}', '[]', '[]', 1, ?, ?)",
            (nb_id, now, now),
        )
        conn.execute(
            "INSERT INTO forge_book_chapters "
            "(id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag, "
            " estimated_minutes, key_concepts_json, created_at, updated_at) "
            "VALUES ('ch-l', 'book-legacy', ?, 1, '分布式', '', 'ready', 'normal', 10, '[]', ?, ?)",
            (nb_id, now, now),
        )
        conn.execute(
            "INSERT INTO forge_book_blocks "
            "(id, chapter_id, book_id, notebook_id, block_index, block_type, title, content_json, "
            " source_refs_json, revision, created_at, updated_at) "
            "VALUES ('blk-l', 'ch-l', 'book-legacy', ?, 1, 'checkpoint_quiz', '随堂快检', ?, '[]', 1, ?, ?)",
            (nb_id, json.dumps(q_content, ensure_ascii=False), now, now),
        )
        conn.execute(
            "INSERT INTO forge_mistakes "
            "(id, notebook_id, question_fingerprint, question_type, stem, options_json, answer_json, "
            " explanation, knowledge_point, source_citation, difficulty, created_at, updated_at, "
            " wrong_option_counts_json, wrong_count_offset) "
            "VALUES ('m-legacy-ro', ?, ?, 'review_only', ?, '[]', ?, '2PC', '分布式事务', '旧版教材', 'default', ?, ?, '{}', 0)",
            (nb_id, legacy_fp, stem, json.dumps("准备阶段与提交阶段。", ensure_ascii=False), now, now),
        )
        conn.execute(
            "INSERT INTO forge_book_reader_state "
            "(book_id, notebook_id, saved_mistakes_json, saved_flashcards_json, updated_at) "
            "VALUES ('book-legacy', ?, ?, '[]', ?)",
            (nb_id, json.dumps(["blk-l:q-sa"]), now),
        )

    detail = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/book-legacy").json()
    assert "blk-l:q-sa" in detail["reader_state"]["saved_mistakes"]

    # Removing the legacy review_only mistake clears the saved flag cleanly
    assert client.post(f"/api/v1/notebooks/{nb_id}/forge/mistakes/m-legacy-ro/remove", json={}, headers=WRITE).status_code == 200
    detail_after = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/book-legacy").json()
    assert "blk-l:q-sa" not in detail_after["reader_state"]["saved_mistakes"]
