"""Stage 2 tests: Interactive Quiz (3 modes, 5 types), Mistake Book retry counter + manual remove, FSRS Flashcards."""

from __future__ import annotations

from dataclasses import replace
from itertools import permutations
import json
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import quiz_service

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    install_forge_llm_stub(monkeypatch)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        yield client, app.state.workspace


def _seed_source(ws: WorkspaceManager, notebook_id: str) -> str:
    sid = str(uuid.uuid4())
    now = utc_now()
    text = (
        "香农采样定理指出带限信号的采样频率必须大于最高频率的两倍才能无失真恢复原信号。"
        "拉普拉斯变换的收敛域决定系统因果性与稳定性，因果稳定系统的收敛域必须包含虚轴。"
        "卷积运算满足交换律、结合律和分配律，线性时不变系统的输出等于输入与单位冲激响应的卷积。"
        "巴特沃斯滤波器具有最大平坦幅频响应特性，阶数越高过渡带越陡峭。"
    )
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, '信号系统讲义.md', ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (sid, notebook_id, f"test/{sid}.md", len(text.encode("utf-8")), uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":4}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_quiz_instant_mistakes_retry_and_manual_remove(isolated_client) -> None:
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "信号系统"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])

    # Create instant quiz with all 4 question types
    quiz = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes",
        json={
            "mode": "instant",
            "difficulty": "L2",
            "source_ids": [src_id],
            "counts": {
                "single_choice": 1,
                "multiple_choice": 1,
                "true_false": 1,
                "fill_blank": 1,
            },
        },
        headers=WRITE,
    )
    assert quiz.status_code == 200, quiz.text
    qdata = quiz.json()
    assert qdata["total_count"] == 4
    assert [q["type"] for q in qdata["questions"]] == [
        "single_choice",
        "multiple_choice",
        "true_false",
        "fill_blank",
    ]

    # Answer question 0 WRONGLY -> auto-added to mistake book
    g0 = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{qdata['id']}/answer",
        json={"question_index": 0, "user_answer": "D"},
        headers=WRITE,
    ).json()
    assert g0["is_correct"] is False
    assert g0["mistake_recorded"] is True

    mistakes = client.get(f"/api/v1/notebooks/{nb['id']}/forge/mistakes").json()
    assert len(mistakes) == 1
    m = mistakes[0]
    assert m["retry_correct_count"] == 0
    assert m["correct_option_indices"] == [0]
    assert m["wrong_option_counts"] == {"3": 1}

    # Edit mistake note & tags
    patched = client.patch(
        f"/api/v1/notebooks/{nb['id']}/forge/mistakes/{m['id']}",
        json={"user_note": "注意区分收敛域边界", "tags": ["拉普拉斯", "高频易错"]},
        headers=WRITE,
    ).json()
    assert patched["user_note"] == "注意区分收敛域边界"
    assert patched["tags"] == ["拉普拉斯", "高频易错"]

    # Launch mistake_retry session and answer it CORRECTLY -> retry_correct_count increments, NOT auto-removed!
    retry_quiz = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes",
        json={"mode": "mistake_retry"},
        headers=WRITE,
    ).json()
    assert retry_quiz["mode"] == "mistake_retry"
    assert retry_quiz["total_count"] == 1

    expected_ans = retry_quiz["questions"][0]["answer"]
    g_retry = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{retry_quiz['id']}/answer",
        json={"question_index": 0, "user_answer": expected_ans},
        headers=WRITE,
    ).json()
    assert g_retry["is_correct"] is True
    assert g_retry["retry_correct_count"] == 1

    # Still in active mistakes until user manually removes it
    still_active = client.get(f"/api/v1/notebooks/{nb['id']}/forge/mistakes").json()
    assert len(still_active) == 1
    assert still_active[0]["retry_correct_count"] == 1

    # Manual removal works cleanly
    removed = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/mistakes/{m['id']}/remove",
        json={},
        headers=WRITE,
    ).json()
    assert removed["is_removed"] is True
    assert client.get(f"/api/v1/notebooks/{nb['id']}/forge/mistakes").json() == []
    quiz_path = f"/api/v1/notebooks/{nb['id']}/forge/quizzes"
    original_quiz = next(item for item in client.get(quiz_path).json() if item["mode"] == "instant")
    assert original_quiz["in_mistake_book_indices"] == []
    collected = client.post(
        f"{quiz_path}/{original_quiz['id']}/collect", json={"question_index": 0}, headers=WRITE,
    ).json()
    assert collected["id"] == m["id"]
    assert collected["wrong_count"] == 1
    assert collected["retry_correct_count"] == 1
    mistake_path = f"/api/v1/notebooks/{nb['id']}/forge/mistakes/{m['id']}"
    second_removal = client.post(f"{mistake_path}/remove", json={}, headers=WRITE).json()
    stale = client.post(
        f"{mistake_path}/restore", json={"expected_removed_at": removed["updated_at"]}, headers=WRITE,
    )
    assert stale.status_code == 409
    for _ in range(2):
        restored = client.post(
            f"{mistake_path}/restore", json={"expected_removed_at": second_removal["updated_at"]}, headers=WRITE,
        ).json()
        assert restored["id"] == m["id"]
        assert restored["is_removed"] is False
        assert restored["retry_correct_count"] == 1


@pytest.mark.parametrize("defect", ["missing", "wrong_type", "duplicate", "ungradable"])
def test_mock_quiz_cannot_publish_incomplete_or_ungradable_questions(isolated_client, monkeypatch, defect) -> None:
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "模拟小测配额"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])
    path = f"/api/v1/notebooks/{nb['id']}/forge/quizzes"
    generate = quiz_service.call_forge_llm_with_runtime
    calls = []

    async def generate_incomplete(*args, **kwargs):
        calls.append(kwargs["schema_name"])
        result = await generate(*args, **kwargs)
        payload = json.loads(result.text)
        questions = payload["questions"]
        if defect == "missing":
            questions.pop()
        elif defect == "wrong_type":
            questions[-1] = {**questions[0], "stem": "另一道有效的单选题"}
        elif defect == "duplicate":
            questions[1] = questions[0]
        else:
            questions[0]["answer"] = "Z"
        return replace(result, text=json.dumps(payload))

    request = {
        "mode": "mock",
        "quality_mode": "fast",
        "source_ids": [src_id],
        "counts": {"single_choice": 2, "true_false": 1},
    }
    with monkeypatch.context() as generation:
        generation.setattr(quiz_service, "call_forge_llm_with_runtime", generate_incomplete)
        refused = client.post(path, json=request, headers=WRITE)
    assert refused.status_code == 502, refused.text
    assert refused.json()["detail"]["code"] == "forge_invalid_model_output"
    assert calls == ["forge_interactive_quiz"]
    assert client.get(path).json() == []

    retry = client.post(path, json=request, headers=WRITE)
    assert retry.status_code == 200, retry.text
    quiz = retry.json()
    assert quiz["total_count"] == 3
    assert [question["type"] for question in quiz["questions"]] == ["single_choice", "single_choice", "true_false"]
    assert all(question["answer"] is None for question in quiz["questions"])
    submitted = client.post(
        f"{path}/{quiz['id']}/submit",
        json={"answers": {"0": "A", "1": "A", "2": True}},
        headers=WRITE,
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["score"] == 100.0


@pytest.mark.parametrize("mode", ["mock", "instant"])
def test_mock_quiz_rechecks_question_types_after_quality_repair(isolated_client, monkeypatch, mode) -> None:
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "模拟小测纠偏"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])
    path = f"/api/v1/notebooks/{nb['id']}/forge/quizzes"

    async def repair(questions, **_kwargs):
        [q] = questions
        return [q.model_copy(update={"type": "true_false", "answer": True})], None

    monkeypatch.setattr(quiz_service, "verify_and_repair_quiz_questions", repair)
    response = client.post(
        path,
        json={
            "mode": mode,
            "quality_mode": "standard",
            "source_ids": [src_id],
            "counts": {"single_choice": 1},
        },
        headers=WRITE,
    )
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "forge_invalid_model_output"
    assert client.get(path).json() == []


def test_mock_quiz_and_fsrs_flashcards_lifecycle(isolated_client) -> None:
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "控制工程"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])

    # Mock quiz masks answers while in progress, then reveals & scores on batch submit
    mock = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes",
        json={
            "mode": "mock",
            "source_ids": [src_id],
            "counts": {"single_choice": 2, "multiple_choice": 0, "true_false": 0, "fill_blank": 0},
        },
        headers=WRITE,
    ).json()
    assert mock["questions"][0]["answer"] is None
    assert mock["questions"][0]["explanation"] == ""
    mock_path = f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{mock['id']}"
    assert client.post(f"{mock_path}/collect", json={"question_index": 1}, headers=WRITE).status_code == 409
    submitted = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{mock['id']}/submit",
        json={"answers": {"0": "A", "1": "Z"}},
        headers=WRITE,
    ).json()
    assert submitted["status"] == "completed"
    assert submitted["questions"][0]["answer"] == "A"
    assert submitted["correct_count"] == 1
    assert submitted["score"] == 50.0
    assert submitted["in_mistake_book_indices"] == [1]
    mistakes_path = f"/api/v1/notebooks/{nb['id']}/forge/mistakes"
    [mistake] = client.get(mistakes_path).json()
    assert client.post(f"{mistakes_path}/{mistake['id']}/remove", json={}, headers=WRITE).status_code == 200
    restored = client.post(f"{mock_path}/collect", json={"question_index": 1}, headers=WRITE).json()
    assert restored["id"] == mistake["id"]
    assert restored["wrong_count"] == mistake["wrong_count"]

    # Batch generate FSRS flashcards
    gen = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/flashcards/generate",
        json={"count": 4, "card_types": ["qa", "cloze"], "source_ids": [src_id], "difficulty": "L3"},
        headers=WRITE,
    )
    assert gen.status_code == 200, gen.text
    cards = gen.json()
    assert len(cards) == 4
    assert any(c["card_type"] == "cloze" for c in cards)
    assert any(c["card_type"] == "qa" for c in cards)

    deck = client.get(f"/api/v1/notebooks/{nb['id']}/forge/flashcards").json()
    assert deck["due_count"] == 4
    assert deck["daily_new_limit"] == 20
    first = deck["due_queue"][0]
    assert set(first["next_intervals"].keys()) == {"1", "2", "3", "4"}

    # Review card with Rating=Good (3) -> FSRS pushes due_at into future
    reviewed = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/flashcards/{first['id']}/review",
        json={"rating": 3, "elapsed_ms": 2500},
        headers=WRITE,
    ).json()
    assert reviewed["reps"] == 1
    assert reviewed["due_at"] > first["due_at"]

    # Manual create, edit, delete
    created = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/flashcards",
        json={"card_type": "qa", "front": "什么是采样定理？", "back": "fs > 2 fmax"},
        headers=WRITE,
    ).json()
    updated = client.patch(
        f"/api/v1/notebooks/{nb['id']}/forge/flashcards/{created['id']}",
        json={"back": "$f_s > 2 f_{\\max}$"},
        headers=WRITE,
    ).json()
    assert updated["back"] == "$f_s > 2 f_{\\max}$"
    assert (
        client.delete(
            f"/api/v1/notebooks/{nb['id']}/forge/flashcards/{created['id']}",
            headers=WRITE,
        ).status_code
        == 200
    )


@pytest.mark.parametrize("answer,attempt,correct", [
    ("1000", "100", False), ("2026", "20260", False), ("1000", "-1000", False),
    ("可以通过", "不可以通过", False), ("能够收敛", "不能够收敛", False),
    ("0", 0, True), ("0", "", False), ("80%", r"$80\%$", True),
    (["标准差", "标准偏差"], "标准偏差", True),
])
def test_grade_fill_blank_requires_a_complete_answer(answer, attempt, correct):
    q = quiz_service.QuizQuestion(index=0, type="fill_blank", stem="填空", answer=answer)
    assert quiz_service.grade_answer(q, attempt) is correct


@pytest.mark.parametrize("key,attempt,correct", [
    ("MW", "mW", False), ("mW", "MW", False), ("mA", "MA", False), ("MA", "mA", False),
    ("X", "x", False), ("x", "X", False), ("10 mW", "10 MW", False),
    (r"$\mathrm{mA}$", "MA", False), ("$X+y$", "x+y", False),
    ("−2", "-2", True), ("x+y", "x-y", False), ("π", r"\pi", True),
    ("ＭＷ", "MW", True), ("blue", " BLUE ", True), ("New York", "new york", True),
    ("r^{2}", "r^2", True), ("r^{23}", "r^23", False),
])
def test_fill_symbol_case(key, attempt, correct):
    q = quiz_service.QuizQuestion(index=0, type="fill_blank", stem="填空", answer=key)
    assert quiz_service.grade_answer(q, attempt) is correct


@pytest.mark.parametrize("style", ["{}.", "**{}.**", "- {}.", "- **{}.**", "{}）", "**{}**："])
def test_permuted_choice_labels(style):
    from backend.workspace.forge.exam_selection import extract_exam_questions

    for order in permutations("ABCD"):
        options = [f"{style.format(letter)} {ord(letter) - 64}" for letter in order]
        for kind, key in (("single_choice", "C"), ("multiple_choice", ["B", "D"])):
            section = "单项选择题" if kind == "single_choice" else "多项选择题"
            paper = f"## 一、{section}\n\n1. 选数\n\n" + "\n".join(options) + "\n\n## 参考答案\n\n1. " + "、".join(key)
            item, = extract_exam_questions(paper)
            assert (item.kind, list(item.options), item.grade_answer) == (kind, options, key)
            q = quiz_service.QuizQuestion(index=0, type=kind, stem="选数", options=options,
                                          answer=key, explanation="按数值选择")
            assert quiz_service._valid_generated_question(q)
            assert quiz_service.canonical_retry_answer(kind, options, key) == key
            assert quiz_service._option_indices(kind, options, key) == {order.index(k) for k in key}
            assert quiz_service._wrong_option_indices(kind, options, key, ["A"]) == {order.index("A")}
        assert quiz_service.canonical_retry_answer("single_choice", options, "3") == "C"


@pytest.mark.parametrize("options,key", [
    (["**C.** 七", "A. 八", "- C. 九", "B. 十"], "A"),
    (["**C.** 七", "八", "九", "十"], "C"),
    (["A. 七", "B. 八", "C. 九", "D. 十"], "C. 七"),
    (["A. 七", "B. 七", "C. 九", "D. 十"], "七"),
    (["七", "八", "九", "十"], ["A", "E"]),
    (["七", "八", "九", "十"], ["A", "A"]),
    (["C", "D", "B", "A"], "C"),
    (["A. **七**", "B. 七", "C. 九", "D. 十"], "A"),
    (["A. *七*", "B. 七", "C. 九", "D. 十"], "A"),
    (["**C**. 蓝色", "**A**. 黄色\nC) 红色", "**D**. 绿色"], "C"),
])
def test_mistake_key_must_be_unambiguous(options, key):
    kind = "multiple_choice" if isinstance(key, list) else "single_choice"
    assert quiz_service.canonical_retry_answer(kind, options, key) is None


@pytest.mark.parametrize("mark", [
    "C)", "C）", "Ｃ．", "c:", "• **C：**", "Ｃ、", "C .", "C.", "（Ｃ）", "(C)", "*C*.",
    "\u3000C)", "C\u3000)", "（**C**）", "（ __Ｃ__ ）", "•\u00a0(*c*)", "\u2002**（Ｃ）**",
])
def test_exam_mixed_duplicate_labels_are_review_only(mark):
    from backend.workspace.forge.exam_selection import extract_exam_questions

    paper = f"## 一、单项选择题\n\n1. 找出红色\n\n**C**. 蓝色\n**A**. 黄色\n{mark}红色\n**D**. 绿色\n\n## 参考答案\n\n1. C"
    item, = extract_exam_questions(paper)
    assert item.kind == "review_only" and item.grade_answer is None
    assert len(item.options) == 4
    merged = ["**C**. 蓝色", f"**A**. 黄色\n{mark}红色", "**D**. 绿色"]
    assert quiz_service.canonical_retry_answer("single_choice", merged, "C") is None


def test_exam_mixed_width_labels_retain_identity():
    from backend.workspace.forge.exam_selection import extract_exam_questions

    paper = "## 一、多项选择题\n\n1. 偶数\n\n（**Ｃ**） 3\nA）1\n-\u3000Ｂ：2\nD\u3000) 4\n\n## 参考答案\n\n1. Ｄ、Ｂ"
    item, = extract_exam_questions(paper)
    assert item.kind == "multiple_choice" and item.grade_answer == ["D", "B"]
    assert quiz_service._option_indices(item.kind, list(item.options), item.grade_answer) == {2, 3}


def test_old_merged_choices_are_excluded_before_paging_and_retry_limit(isolated_client):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "重练"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge"
    with ws.lease() as store, store.transaction(write=True) as conn:
        for i in range(21):
            options = ["C. 蓝", "A. 黄\n　C) 红" if i else "A. 黄", "D. 绿"]
            conn.execute("""INSERT INTO forge_mistakes
                (id, notebook_id, question_fingerprint, question_type, stem, options_json, answer_json, created_at, updated_at)
                VALUES (?, ?, ?, 'single_choice', ?, ?, ?, ?, ?)""",
                (str(i), nb, str(i), f"颜色 {i}", json.dumps(options), json.dumps("C"), utc_now(), utc_now()))
    def browse(**filters):
        return client.post(path + "/mistakes/browse", json=filters, headers=WRITE).json()
    page = browse(limit=1)
    assert page["items"][0]["question_type"] == "review_only"
    assert page["retry_ids"] == ["0"] and page["default_retryable"] == 1
    assert browse(retryable=True)["total"] == 1
    assert browse(retryable=False)["total"] == browse(types=["review_only"])["total"] == 20
    retry = client.post(path + "/quizzes", json={"mode": "mistake_retry"}, headers=WRITE).json()
    assert [q["mistake_id"] for q in retry["questions"]] == ["0"]


@pytest.mark.parametrize("stem,key,attempt,correct", [
    ("电池容量为三千____，填毫安时的缩写", "mAh", "MAh", False),
    ("网络速率每秒兆字节，写作____", "MBps", "Mbps", False),
    ("填写", "mWh", "MWh", False), ("填写", "kWh", "kwh", False),
    ("填写", "Mbps", "MBps", False), ("填写", "ＭＢｐｓ", "MBps", True),
    ("英文介词，不区分大小写", "as", "AS", True),
    ("英文代词，不区分大小写", "us", "US", True),
    ("请填入单词，忽略大小写", "a", "A", True),
    ("填入英文介词", "as", "AS", True), ("填写英文冠词", "a", "A", True),
    ("填写变量名", "a", "A", False), ("填写时间单位符号", "as", "AS", False),
    ("英文介词，不区分大小写", "as", "us", False),
    ("填入英文介词，大小写需区分", "as", "AS", False),
    ("Fill in the preposition (case sensitive)", "as", "AS", False),
    ("填写单词，大小写必须区分", "blue", "BLUE", False),
    ("填写单词，需要区分 大小写", "blue", "BLUE", False),
    ("Fill in the word (CASE–SENSITIVE)", "blue", "BLUE", False),
    ("填空，大小写无需区分", "as", "AS", True),
    ("填空，无需区分大小写", "as", "AS", True),
    ("Fill in the blank (not case sensitive)", "as", "AS", True),
    ("填空，大小写不敏感", "as", "AS", True),
])
def test_compound_units_and_plain_words(stem, key, attempt, correct):
    q = quiz_service.QuizQuestion(index=0, type="fill_blank", stem=stem, answer=key)
    assert quiz_service.grade_answer(q, attempt) is correct


@pytest.mark.parametrize("mode", ["instant", "mock"])
def test_legacy_ambiguous_session_cannot_record_attempts(isolated_client, mode):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "旧题"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge/quizzes"
    session = client.post(path, json={"mode": mode, "source_ids": [_seed_source(ws, nb)],
                                      "counts": {"single_choice": 2}}, headers=WRITE).json()
    sid = session["id"]
    with ws.lease() as store, store.transaction(write=True) as conn:
        questions = json.loads(conn.execute("SELECT questions_json FROM forge_quiz_sessions WHERE id=?", (sid,)).fetchone()[0])
        questions[1]["options"] = ["**C.** 七", "A. 八", "- C. 九", "B. 十"]
        raw = json.dumps(questions)
        conn.execute("UPDATE forge_quiz_sessions SET questions_json=? WHERE id=?", (raw, sid))
    if mode == "mock":
        result = client.post(f"{path}/{sid}/submit", json={"answers": {"0": "A", "1": "A"}}, headers=WRITE)
    else:
        result = client.post(f"{path}/{sid}/answer", json={"question_index": 1, "user_answer": "A"}, headers=WRITE)
    assert result.status_code == 409
    assert client.get(f"/api/v1/notebooks/{nb}/forge/mistakes").json() == []
    with ws.lease() as store, store.transaction(write=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM forge_quiz_attempts WHERE session_id=?", (sid,)).fetchone()[0] == 0
        assert conn.execute("SELECT questions_json FROM forge_quiz_sessions WHERE id=?", (sid,)).fetchone()[0] == raw


def test_batch_submit_cannot_regrade_an_instant_session(isolated_client):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "判分"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge/quizzes"
    session = client.post(path, json={"mode": "instant", "source_ids": [_seed_source(ws, nb)],
        "counts": {"single_choice": 2}}, headers=WRITE).json()
    url = f"{path}/{session['id']}"
    first = client.post(url + "/answer", json={"question_index": 0, "user_answer": "A"}, headers=WRITE)
    assert first.json()["is_correct"]
    res = client.post(url + "/submit", json={"answers": {"0": "B", "1": "B"}}, headers=WRITE)
    assert res.status_code == 409
    saved = client.get(path).json()[0]
    assert saved["answers"]["0"]["is_correct"] and "1" not in saved["answers"]
    assert client.get(f"/api/v1/notebooks/{nb}/forge/mistakes").json() == []
    with ws.lease() as store, store.transaction(write=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM forge_quiz_attempts WHERE session_id = ?", (session["id"],)).fetchone()[0] == 1


@pytest.mark.parametrize("options,answer", [
    (["A.甲", "B.乙", "B.丙", "D.丁"], "A"),
    (["A.甲", "B.乙", "C.丙", "D.丁"], " A "),
])
def test_all_generated_options_must_be_selectable(options, answer):
    q = quiz_service.QuizQuestion(index=0, type="single_choice", stem="选出甲", options=options,
                                  answer=answer, explanation="第一项")
    assert not quiz_service._valid_generated_question(q)


def test_mistake_identity_includes_options_and_key_across_sessions(isolated_client, monkeypatch):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "版本"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge"
    sid = _seed_source(ws, nb)
    generate = quiz_service.call_forge_llm_with_runtime
    variant = "old"

    async def produce(*args, **kwargs):
        result = await generate(*args, **kwargs)
        parsed = json.loads(result.text)
        q = parsed["questions"][0]
        q.update(stem="本期资料的合格率为多少？", options=["A. 80%", "B. 60%", "C. 50%", "D. 40%"],
                 answer="A" if variant == "old" else "B")
        if variant == "new-options":
            q["options"][0] = "A. 85%"
        return replace(result, text=json.dumps(parsed))

    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", produce)
    def submit(choice):
        quiz = client.post(path + "/quizzes", json={"mode": "instant", "counts": {"single_choice": 1},
                           "source_ids": [sid]}, headers=WRITE).json()
        return client.post(f"{path}/quizzes/{quiz['id']}/answer",
                           json={"question_index": 0, "user_answer": choice}, headers=WRITE).json()

    assert submit("D")["mistake_recorded"]
    # Simulate the stem-only key stored by an older build.
    old_key = quiz_service._question_fingerprint("single_choice", "本期资料的合格率为多少？")
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_mistakes SET question_fingerprint = ? WHERE notebook_id = ?", (old_key, nb))
    assert submit("D")["mistake_recorded"]
    assert len(client.get(path + "/mistakes").json()) == 1
    variant = "new-key"
    correct = submit("B")
    assert correct["is_correct"] and correct["retry_correct_count"] is None
    assert correct["session"]["in_mistake_book_indices"] == []
    submit("D")
    variant = "new-options"
    submit("D")
    saved = client.get(path + "/mistakes").json()
    assert sorted(m["wrong_count"] for m in saved) == [1, 1, 2]
    assert sorted(m["answer"] for m in saved) == ["A", "B", "B"]
    assert all(m["retry_correct_count"] == 0 for m in saved)


@pytest.mark.parametrize("bad_state", ["{", "{}", '{"due":"bad"}', "invalid_stability", "invalid_step"])
def test_damaged_fsrs_state_is_never_reset_by_review(isolated_client, bad_state):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "复习"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge/flashcards"
    card = client.post(path, json={"card_type": "qa", "front": "送检", "back": "50"}, headers=WRITE).json()
    url = f"{path}/{card['id']}/review"
    payload = {"rating": 3, "base_updated_at": card["updated_at"]}
    first = client.post(url, json=payload, headers=WRITE).json()
    assert first["reps"] == 1
    assert client.post(url, json=payload, headers=WRITE).status_code == 409
    with ws.lease() as store, store.transaction(write=True) as conn:
        if bad_state.startswith("invalid_"):
            state = json.loads(conn.execute("SELECT fsrs_state_json FROM forge_flashcards WHERE id = ?",
                                            (card["id"],)).fetchone()[0])
            if bad_state == "invalid_stability":
                state["stability"] = "NaN"
            else:
                state.update(state=1, step="broken")
            bad_state = json.dumps(state)
        conn.execute("UPDATE forge_flashcards SET fsrs_state_json = ?, due_at = ? WHERE id = ?",
                     (bad_state, card["due_at"], card["id"]))
    deck = client.get(path).json()
    assert deck["cards"][0]["reps"] == 1
    res = client.post(url, json={"rating": 1, "base_updated_at": first["updated_at"]}, headers=WRITE)
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "flashcard_state_invalid"
    with ws.lease() as store, store.transaction(write=False) as conn:
        saved = conn.execute("SELECT * FROM forge_flashcards WHERE id = ?", (card["id"],)).fetchone()
        assert saved["fsrs_state_json"] == bad_state and saved["reps"] == 1
        assert conn.execute("SELECT COUNT(*) FROM forge_flashcard_reviews WHERE card_id = ?", (card["id"],)).fetchone()[0] == 1


def test_matching_course_names_do_not_share_quizzes_mistakes_or_reviews(isolated_client):
    client, ws = isolated_client
    ids = [client.post("/api/v1/notebooks", json={"title": "同名课"}, headers=WRITE).json()["id"]
           for _ in range(2)]
    a, b = [f"/api/v1/notebooks/{nb}/forge" for nb in ids]
    assert a != b
    sid = _seed_source(ws, ids[0])
    quiz = client.post(a + "/quizzes", json={"mode": "instant", "source_ids": [sid],
                       "counts": {"single_choice": 1}}, headers=WRITE).json()
    path = f"/quizzes/{quiz['id']}/answer"
    answer = {"question_index": 0, "user_answer": "D"}
    assert client.post(b + path, json=answer, headers=WRITE).status_code == 404
    assert client.post(a + path, json=answer, headers=WRITE).json()["mistake_recorded"]
    m = client.get(a + "/mistakes").json()[0]
    assert client.get(b + "/mistakes").json() == []
    retry = client.post(b + "/quizzes", json={"mode": "mistake_retry", "mistake_ids": [m["id"]]}, headers=WRITE)
    assert retry.status_code == 400 and retry.json()["detail"]["code"] == "no_active_mistakes"
    card = client.post(a + "/flashcards", json={"card_type": "qa", "front": "送检", "back": "50"}, headers=WRITE).json()
    rate = f"/flashcards/{card['id']}/review"
    payload = {"rating": 3, "base_updated_at": card["updated_at"]}
    assert client.post(b + rate, json=payload, headers=WRITE).status_code == 404
    assert client.get(b + "/flashcards").json()["cards"] == []
    assert client.get(a + "/flashcards").json()["cards"][0]["reps"] == 0
    assert client.post(a + rate, json=payload, headers=WRITE).json()["reps"] == 1
    assert client.post(a + rate, json=payload, headers=WRITE).status_code == 409
    assert client.get(a + "/flashcards").json()["reviewed_today"] == 1


def test_unresolved_critic_conflict_cannot_become_a_gradable_quiz(isolated_client, monkeypatch):
    from backend.workspace.forge.verifier_service import VerificationOutcome
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "独立审题"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge/quizzes"

    async def failed(questions, **kwargs):
        return questions, VerificationOutcome(quality_mode="deep", passed=False,
            remaining_issues=[{"layer":"L3_blind_critic", "question_number":1, "summary":"参考答案矛盾"}])

    monkeypatch.setattr(quiz_service, "verify_and_repair_quiz_questions", failed)
    before = client.get(path).json()
    resp = client.post(path, json={"mode":"instant", "quality_mode":"deep", "source_ids":[_seed_source(ws, nb)],
                                  "counts":{"single_choice":1}}, headers=WRITE)
    assert resp.status_code == 502 and resp.json()["detail"]["code"] == "forge_verification_conflict"
    assert client.get(path).json() == before


def test_daily_new_quota_resets_at_utc_midnight_separately_from_due_cards(isolated_client):
    from datetime import datetime, timedelta, timezone
    from backend.workspace.forge.flashcard_service import compute_due_flashcards_snapshot

    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "跨天复习"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge/flashcards"
    client.put("/api/v1/settings/learning", headers=WRITE, json={"flashcard_daily_new_limit": 5}).raise_for_status()
    cards = [client.post(path, headers=WRITE, json={"front": f"问题{i}", "back": "答案"}).json() for i in range(6)]
    card = cards[0]
    client.post(f"{path}/{card['id']}/review", json={"rating": 3}, headers=WRITE).raise_for_status()
    midnight = datetime(2026, 12, 14, tzinfo=timezone.utc)
    due = midnight - timedelta(minutes=10)
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_flashcard_reviews SET reviewed_at=? WHERE card_id=?",
                     ((due - timedelta(minutes=10)).isoformat(), card["id"]))
        conn.execute("UPDATE forge_flashcards SET due_at=? WHERE id=?", (due.isoformat(), card["id"]))
        for now, count, today in [(due - timedelta(seconds=1), 4, 1), (due, 5, 1), (midnight, 6, 0)]:
            _, queue, new, limit, reviewed = compute_due_flashcards_snapshot(conn, nb, now_dt=now)
            assert (len(queue), len(new), limit, reviewed) == (count, 5, 5, today)
            assert (card["id"] in {row["id"] for row in queue}) == (now >= due)


def test_quiz_short_answer_reveal_then_rate_and_retry(isolated_client):
    client, ws = isolated_client
    a, b = [client.post("/api/v1/notebooks", json={"title": name}, headers=WRITE).json()["id"]
            for name in ("信号", "电路")]
    path = f"/api/v1/notebooks/{a}/forge/quizzes"
    data = {"mode": "instant", "source_ids": [_seed_source(ws, a)], "counts": {"short_answer": 1}}
    post = lambda url, **fields: client.post(url, headers=WRITE, json=fields)
    assert post(path, **{**data, "mode": "mock"}).status_code == 422
    res = post(path, **data)
    assert res.status_code == 200, res.text
    session = res.json()
    assert not session["questions"][0]["answer"] and not session["questions"][0]["explanation"]
    url = path + "/" + session["id"]
    draft = {"question_index": 0, "user_answer": "不太清楚"}
    assert post(url + "/answer", **draft, self_correct=True).status_code == 409
    for invalid in ("   ", True, [], "字" * 8001):
        assert post(url + "/reference", question_index=0, user_answer=invalid).status_code in (400, 422)
    assert post(url.replace(a, b) + "/reference", **draft).status_code == 404
    for _ in range(2):
        reveal = post(url + "/reference", **draft).json()
        assert reveal["questions"][0]["answer"] == "频谱副本重叠"
        assert reveal["answers"] == {} and reveal["score"] is None and reveal["correct_count"] == 0
    assert client.get(path).json()[0]["pending_short"] == {"0": "不太清楚"}
    assert post(url + "/collect", question_index=0).status_code == 409
    assert post(url + "/answer", **draft).status_code == 400
    assert post(url + "/answer", **dict(draft, question_index=False), self_correct=False).status_code == 422
    assert post(url.replace(a, b) + "/answer", **draft, self_correct=True).status_code == 404
    assert post(url + "/answer", **draft, self_correct="true").status_code == 422
    for action in ("/reference", "/answer"):
        changed = dict(draft, user_answer="看过后修改")
        if action == "/answer":
            changed["self_correct"] = True
        assert post(url + action, **changed).status_code == 409
    for _ in range(2):
        graded = post(url + "/answer", **draft, self_correct=False).json()["session"]
        assert graded["score"] == 0 and graded["status"] == "completed"
    assert post(url + "/answer", **draft, self_correct=True).status_code == 409
    mistakes = path.replace("quizzes", "mistakes")
    mistake, = client.get(mistakes).json()
    assert mistake["wrong_count"] == 1 and mistake["question_type"] == "short_answer"
    retry = post(path, mode="mistake_retry", mistake_ids=[mistake["id"]]).json()
    retry_url = path + "/" + retry["id"]
    assert retry["questions"][0]["answer"] is None
    draft["user_answer"] = "采样后频谱发生重叠"
    assert post(retry_url + "/reference", **draft).status_code == 200
    for _ in range(2):
        result = post(retry_url + "/answer", **draft, self_correct=True).json()
        assert result["session"]["score"] == 100 and result["retry_correct_count"] == 1
    with ws.lease() as store, store.transaction(write=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM forge_quiz_attempts WHERE notebook_id=?", (a,)).fetchone()[0] == 2
    assert client.get(mistakes).json()[0]["retry_correct_count"] == 1
    mock = post(path, mode="mock", source_ids=data["source_ids"], counts={"single_choice": 1}).json()
    assert post(path + "/" + mock["id"] + "/reference", **draft).status_code == 409
    assert mock["questions"][0]["answer"] is None and mock["questions"][0]["explanation"] == ""


def test_mixed_quiz_survives_application_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    install_forge_llm_stub(monkeypatch)
    origin = WRITE["Origin"]
    with TestClient(app, base_url=origin) as client:
        nb = client.post("/api/v1/notebooks", json={"title": "混合测验"}, headers=WRITE).json()["id"]
        path = f"/api/v1/notebooks/{nb}/forge/quizzes"
        session = client.post(path, headers=WRITE, json={
            "mode": "instant", "source_ids": [_seed_source(app.state.workspace, nb)],
            "counts": {"single_choice": 1, "short_answer": 2},
        }).json()
        url = path + "/" + session["id"]
        objective = {"question_index": 0, "user_answer": "A"}
        assert client.post(url + "/answer", headers=WRITE, json={**objective, "self_correct": True}).status_code == 400
        assert client.post(url + "/answer", headers=WRITE, json=objective).json()["is_correct"]
        for i in (1, 2):
            draft = {"question_index": i, "user_answer": f"混叠 {i}"}
            result = client.post(url + "/reference", headers=WRITE, json=draft).json()
            assert result["correct_count"] == 1 and result["status"] == "in_progress"
            if i == 1:
                assert result["questions"][2]["answer"] is None

    with TestClient(app, base_url=origin) as client:
        session, = client.get(path).json()
        assert session["pending_short"] == {"1": "混叠 1", "2": "混叠 2"}
        assert list(session["answers"]) == ["0"]
        for i in (2, 1):
            graded = client.post(url + "/answer", headers=WRITE, json={
                "question_index": i, "user_answer": f"混叠 {i}", "self_correct": True,
            }).json()["session"]
            assert graded["pending_short"] == ({"1": "混叠 1"} if i == 2 else {})

    with TestClient(app, base_url=origin) as client:
        session, = client.get(path).json()
        assert session["correct_count"] == 3 and session["score"] == 100
        assert session["status"] == "completed" and not session["pending_short"]
        with app.state.workspace.lease() as store, store.transaction(write=False) as conn:
            assert conn.execute("SELECT count(*) FROM forge_quiz_attempts WHERE notebook_id=?", (nb,)).fetchone()[0] == 3


def test_flashcard_plan_extra_is_day_and_course_scoped_and_rejects_stale_writes(isolated_client):
    from datetime import datetime, timedelta, timezone
    from backend.workspace.forge.flashcard_service import compute_due_flashcards_snapshot

    client, ws = isolated_client
    a, b = [client.post("/api/v1/notebooks", json={"title": title}, headers=WRITE).json()["id"]
            for title in ("电路", "信号")]
    path = f"/api/v1/notebooks/{a}/forge/flashcards"
    for i in range(32):
        client.post(path, headers=WRITE, json={"front": f"问题{i}", "back": "答案"}).raise_for_status()
    def change(deck, value):
        return client.post(path + "/plan", headers=WRITE, json={
            "day": deck["study_day"], "base_limit": deck["daily_new_limit"],
            "base_extra": deck["extra_today"], "choice": value,
        })

    deck = client.get(path).json()
    limited = change(deck, 10).json()
    assert limited["due_count"] == 10
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: change(limited, "extra"), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    more = next(r.json() for r in results if r.status_code == 200)
    assert (more["due_count"], more["daily_new_limit"], more["extra_today"]) == (30, 10, 20)
    assert change(limited, "extra").status_code == 409
    assert change({**more, "study_day": "2000-01-01"}, "extra").status_code == 409
    for invalid in (1000, False, "0", 10.0):
        assert change(more, invalid).status_code == 422
    client.put("/api/v1/settings/learning", headers=WRITE, json={"forge_default_difficulty": "L3"}).raise_for_status()
    assert client.get("/api/v1/settings/learning").json()["flashcard_daily_new_limit"] == 10
    assert client.get(path).json()["due_count"] == 30
    other = client.get(path.replace(a, b)).json()
    assert (other["daily_new_limit"], other["extra_today"]) == (10, 0)
    with ws.lease() as store, store.transaction() as conn:
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        assert len(compute_due_flashcards_snapshot(conn, a, now_dt=tomorrow)[1]) == 10
    unlimited = change(more, 0).json()
    assert unlimited["due_count"] == 32 and unlimited["reviewed_today"] == 0
    assert change(unlimited, 20).json()["daily_new_limit"] == 20
    assert client.get("/api/v1/settings/learning").json()["forge_default_difficulty"] == "L3"
    from backend.cloud.routes import permitted
    assert permitted("POST", path + "/plan", personal=True)
    assert not permitted("POST", path + "/plan", personal=False)
