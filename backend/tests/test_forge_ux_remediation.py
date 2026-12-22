from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.common import WorkspaceError
from backend.workspace.forge import quiz_service
from backend.workspace.forge.content_service import create_mindmap
from backend.workspace.forge.exam_service import create_exam_papers_batch
from backend.workspace.forge.flashcard_service import generate_flashcards_batch
from backend.workspace.forge.jobs import _format_quiz_score_pct, list_forge_feed
from backend.workspace.forge.models import (
    ExamPaperCreateRequest,
    FlashcardGenerateRequest,
    MindMapCreateRequest,
)
from backend.workspace.forge.study_hints import clean_flashcard_hint, clean_study_hint


WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    calls = install_forge_llm_stub(monkeypatch)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        yield client, app.state.workspace, calls


def _seed_indexed_source(ws: WorkspaceManager, notebook_id: str, filename: str, text: str) -> str:
    sid = str(uuid.uuid4())
    now = utc_now()
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, ?, ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (
                    sid,
                    notebook_id,
                    filename,
                    f"test/{sid}/{filename}",
                    len(text.encode("utf-8")),
                    uuid.uuid4().hex,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"pdf","page":3}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_quiz_score_percentage_does_not_multiply_hundred_point_scores():
    assert _format_quiz_score_pct(70.0) == 70
    assert _format_quiz_score_pct(100.0) == 100
    assert _format_quiz_score_pct(0.0) == 0


def test_study_hints_drop_scripted_answers_and_cloze_terms():
    assert clean_study_hint("先想买家需要知道哪些信息。", ["A", "报价透明"]) == "先想买家需要知道哪些信息。"
    assert clean_study_hint("请仔细想 A。", ["A"]) == ""
    assert clean_study_hint("可以考虑报价透明。", ["报价透明"]) == ""
    assert clean_study_hint("先计算，答案是 12。", ["12"]) == ""
    assert clean_flashcard_hint("先找机会成本。", "{{c1::机会成本}}用于比较取舍。", "放弃的最高价值") == ""
    assert clean_flashcard_hint("回想牺牲了哪项机会。", "{{c1::机会成本}}用于比较取舍。", "放弃的最高价值")


def test_study_collections_and_rename_are_atomic_and_course_scoped(isolated_client):
    client, workspace, _ = isolated_client
    notebook = client.post("/api/v1/notebooks", json={"title": "课内题库"}, headers=WRITE).json()["id"]
    other = client.post("/api/v1/notebooks", json={"title": "外课题库"}, headers=WRITE).json()["id"]
    base = f"/api/v1/notebooks/{notebook}/forge"
    outside = f"/api/v1/notebooks/{other}/forge"
    now = utc_now()
    quiz = str(uuid.uuid4())
    question = {
        "index": 0, "type": "fill_blank", "stem": "收录测试填空 ……", "answer": "市场",
        "explanation": "这里填写市场。", "hint": "回想买卖双方互动的场景。",
    }
    with workspace.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO forge_quiz_sessions (id, notebook_id, title, mode, questions_json, total_count, created_at, updated_at) "
                "VALUES (?, ?, '待改名', 'instant', ?, 1, ?, ?)", (quiz, notebook, json.dumps([question]), now, now),
            )
    url = f"{base}/quizzes/{quiz}"
    assert client.post(f"{url}/collect", json={"question_index": 0}, headers=WRITE).status_code == 409
    assert client.post(f"{url}/answer", json={"question_index": 0, "user_answer": "市场"}, headers=WRITE).status_code == 200
    good = client.post(f"{url}/collect", json={"question_index": 0}, headers=WRITE).json()
    assert (good["saved_as_good"], good["wrong_count"], good["hint"]) == (True, 0, question["hint"])
    assert client.post(f"{base}/quizzes", json={"mode": "mistake_retry"}, headers=WRITE).status_code == 400
    notes = {"user_note": "记住适用条件", "reasons": ["公式误用"], "tags": ["经济, 期末"]}
    item_url = f"{base}/mistakes/{good['id']}"
    baseline = {"user_note": "", "tags": [], "reasons": []}
    assert client.patch(item_url, json={**notes, "expected": baseline}, headers=WRITE).status_code == 200
    assert client.patch(item_url, json={"user_note": "", "expected": baseline}, headers=WRITE).status_code == 409
    assert client.patch(f"{outside}/artifacts/quiz/{quiz}/title", json={"title": "外课改名"}, headers=WRITE).status_code == 404
    assert client.patch(f"{base}/artifacts/quiz/{quiz}/title", json={"title": "  新测验  "}, headers=WRITE).json() == {"title": "新测验"}
    assert client.get(f"{base}/quizzes").json()[0]["collected_indices"] == [0]
    artifact_folder = client.post(f"{base}/folders/artifacts", json={"name": "真题与测验"}, headers=WRITE).json()["id"]
    outside_folder = client.post(f"{outside}/folders/artifacts", json={"name": "别的课程"}, headers=WRITE).json()["id"]
    question_folder = client.post(f"{base}/folders/mistakes", json={"name": "待复习"}, headers=WRITE).json()["id"]
    folders_url = f"{base}/artifacts/quiz/{quiz}/folders"
    for invalid_folder in (outside_folder, question_folder):
        assert client.patch(folders_url, json={"add": [artifact_folder, invalid_folder]}, headers=WRITE).status_code == 404
        assert client.get(folders_url).json() == []
    assert client.patch(folders_url, json={"add": [artifact_folder]}, headers=WRITE).json() == [artifact_folder]
    assert client.post(f"{base}/mistakes/move", json={
        "folder_id": question_folder, "mistake_ids": [good["id"], str(uuid.uuid4())],
    }, headers=WRITE).status_code == 404
    assert client.get(f"{base}/mistakes").json()[0]["folder_id"] is None
    library = client.get(f"{base}/library", params={"folder_id": artifact_folder}).json()
    assert library["total"] == 1 and library["items"][0]["title"] == "新测验"
    assert client.delete(f"{base}/folders/artifacts/{artifact_folder}", headers=WRITE).status_code == 200
    assert client.get(f"{base}/library").json()["total"] == 1
    assert _format_quiz_score_pct(0.75) == 75
    assert _format_quiz_score_pct(1.0) == 100


def test_report_snapshot_is_indexed_and_used_by_the_next_forge_job(isolated_client):
    client, ws, calls = isolated_client
    notebook = client.post("/api/v1/notebooks", json={"title": "反馈验收"}, headers=WRITE).json()
    nb = notebook["id"]
    now = utc_now()
    asset = str(uuid.uuid4())
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """INSERT INTO forge_assets
               (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
               VALUES (?, ?, 'report', '切片笔记', '# 原创快照\n\n校验信号是 aperiodic-acorn。', ?, ?)""",
            (asset, nb, now, now),
        )
    path = f"/api/v1/notebooks/{nb}"
    publish = {"kind": "report", "asset_id": asset, "revision": 1}
    response = client.post(f"{path}/forge/sources", json=publish, headers=WRITE)
    assert response.status_code == 201, response.text
    snapshot = response.json()
    sid = snapshot["id"]
    repeat = client.post(f"{path}/forge/sources", json=publish, headers=WRITE)
    assert repeat.status_code == 200
    assert repeat.json()["id"] == sid
    for _ in range(60):
        source = next(s for s in client.get(f"{path}/sources").json() if s["id"] == sid)
        if source["index_status"] == "ready":
            break
        time.sleep(0.05)
    assert source["index_status"] == "ready"
    assert source["forge_provenance"]["asset_id"] == asset
    response = client.post(f"{path}/forge/quizzes", json={"source_ids": [sid], "counts": {"single_choice": 1}}, headers=WRITE)
    assert response.status_code == 200, response.text
    assert response.json()["source_ids"] == [sid]
    assert "aperiodic-acorn" in calls[-1]["user_prompt"]
    assert "Forge 生成" in calls[-1]["user_prompt"]
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_assets SET revision = 2, content_markdown = '# New revision' WHERE id = ?", (asset,))
    new_source = client.post(f"{path}/forge/sources", json={**publish, "revision": 2}, headers=WRITE).json()
    assert new_source["id"] != sid
    assert "aperiodic-acorn" in client.get(f"{path}/sources/{sid}/file").text
    assert client.put(f"{path}/sources/{sid}/content", json={"content": "Changed"}, headers=WRITE).status_code == 409


def test_instant_quiz_preserves_valid_batches_on_interruption(isolated_client, monkeypatch):
    client, _, calls = isolated_client
    notebook = client.post("/api/v1/notebooks", json={"title": "大题量测验"}, headers=WRITE).json()
    endpoint = f"/api/v1/notebooks/{notebook['id']}/forge/quizzes"
    original = quiz_service.call_forge_llm_with_runtime
    interrupted = False

    async def interrupt_second_batch(*args, **kwargs):
        nonlocal interrupted
        if "本套已收录 20 题" in kwargs["user_prompt"] and not interrupted:
            interrupted = True
            raise WorkspaceError(502, "test_upstream_interrupted", "测试中断")
        return await original(*args, **kwargs)

    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", interrupt_second_batch)
    params = {"mode": "instant", "counts": {"single_choice": 45}, "allow_free_generation": True}
    failure = client.post(endpoint, json=params, headers=WRITE)
    assert failure.status_code == 502
    assert "20/45" in failure.json()["detail"]["message"]
    assert client.get(endpoint).json() == []
    success = client.post(endpoint, json=params, headers=WRITE)
    assert success.status_code == 200, success.text
    assert len({q["stem"] for q in success.json()["questions"]}) == 45
    assert sum("本套已收录 0 题" in c["user_prompt"] for c in calls) == 1
    invalid = client.post(endpoint, json={**params, "counts": {"single_choice": 101}}, headers=WRITE)
    assert invalid.status_code == 422


def test_forge_feed_distinguishes_answer_progress_from_submitted_accuracy(isolated_client):
    client, ws, _ = isolated_client
    notebook_id = client.post("/api/v1/notebooks", json={"title": "测验进度"}, headers=WRITE).json()["id"]
    now = utc_now()
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.executemany(
                """INSERT INTO forge_quiz_sessions
                   (id, notebook_id, title, mode, total_count, correct_count, score,
                    status, answers_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 5, ?, ?, ?, ?, ?, ?)""",
                [
                    ("a", notebook_id, "刷题进行中", "instant", 1, 20, "in_progress",
                     '{"0":{"is_correct":false},"1":{"is_correct":true}}', now, now),
                    ("draft", notebook_id, "仅标签页有草稿", "mock", 0, None, "in_progress", "{}", now, now),
                    ("b", notebook_id, "小测未交卷", "mock", 1, 20, "in_progress",
                     '{"0":{"is_correct":true}}', now, now),
                    ("c", notebook_id, "小测已交卷", "mock", 4, 80, "completed",
                     '{"0":{},"1":{},"2":{},"3":{},"4":{}}', now, now),
                    ("d", notebook_id, "旧错题重刷", "mistake_retry", 0, 0, "in_progress",
                     '{"0":{"is_correct":false},"123":{"is_correct":true}}', now, now),
                ],
            )

    response = client.get(f"/api/v1/notebooks/{notebook_id}/forge/feed")
    assert response.status_code == 200
    subtitles = {item["id"]: item["subtitle"] for item in response.json()}
    assert subtitles == {
        "a": "已答 2/5 题 · 当前正确率 50%（1/2）",
        "draft": "共 5 题 · 待交卷",
        "b": "已答 1/5 题 · 待交卷",
        "c": "已完成 · 正确率 80%（4/5）",
        "d": "已答 1/5 题 · 当前正确率 0%（0/1）",
    }
    response = client.get(f"/api/v1/notebooks/{notebook_id}/forge/quizzes")
    pending = next(item for item in response.json() if item["id"] == "b")
    assert pending["score"] is None
    assert pending["correct_count"] == 0
    assert "is_correct" not in pending["answers"]["0"]


def test_batch_exam_papers_and_creativity_level(isolated_client):
    client, ws, calls = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "微观经济学"}, headers=WRITE).json()
    _seed_indexed_source(ws, nb["id"], "micro.md", "# 均衡价格\n需求曲线向右下方倾斜，供给曲线向右上方倾斜。")

    req = ExamPaperCreateRequest(
        title="微观期中套卷",
        paper_count=2,
        creativity_level=2,
    )
    with ws.lease() as store:
        papers = asyncio.run(create_exam_papers_batch(store, nb["id"], req))

    assert len(papers) == 2
    assert papers[0].title.endswith("（第 1 套）")
    assert papers[1].title.endswith("（第 2 套）")
    assert papers[0].config["creativity_level"] == 2
    assert papers[1].config["creativity_level"] == 2
    assert len(calls) == 2
    assert "严格" in calls[0]["system_instructions"] or "考点" in calls[0]["system_instructions"]
    assert "避免" in calls[1]["user_prompt"] or "第 2 套" in calls[1]["user_prompt"]


def test_flashcards_multi_batch_and_feed_entry(isolated_client):
    client, ws, calls = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "微观闪卡测试"}, headers=WRITE).json()
    _seed_indexed_source(ws, nb["id"], "micro.md", "# 弹性\n价格弹性公式为 $E_d = -\\frac{dQ}{dP}\\frac{P}{Q}$。")

    req = FlashcardGenerateRequest(
        count=30,
        count_mode="fixed",
        focus_tags=["core_concepts", "formulas"],
    )
    with ws.lease() as store:
        cards = asyncio.run(generate_flashcards_batch(store, nb["id"], req))
        with store.transaction(write=False) as conn:
            feed = list_forge_feed(conn, nb["id"])

    assert len(calls) == 2
    assert len(cards) == len({card.front for card in cards}) == 30
    assert all(card.hint for card in cards)
    assert any(item.kind == "flashcards" for item in feed)


def test_mindmap_persists_preselected_layout_and_style(isolated_client):
    client, ws, calls = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "市场失灵"}, headers=WRITE).json()
    _seed_indexed_source(ws, nb["id"], "failure.md", "# 市场失灵\n外部性与信息不对称导致资源配置偏离帕累托最优。")

    req = MindMapCreateRequest(
        title="市场失灵鱼骨图",
        layout="fishbone",
        style_mode="card",
    )
    with ws.lease() as store:
        asset = asyncio.run(create_mindmap(store, nb["id"], req))

    assert len(calls) == 1
    assert "鱼骨图" in calls[0]["system_instructions"]
    assert "3–4 个分支" in calls[0]["system_instructions"]
    assert "遗漏知识点" in calls[0]["system_instructions"]
    assert asset.config["layout"] == "fishbone"
    assert asset.config["style_mode"] == "card"


def test_codex_siwc_call_overrides_35s_default_request_timeout(monkeypatch):
    from types import SimpleNamespace
    from backend.workspace.forge import llm_bridge

    captured_kwargs: dict[str, object] = {}

    async def _fake_run_structured_response(**kwargs):
        captured_kwargs.update(kwargs)
        return SimpleNamespace(output_text="# ok", model="gpt-6.2-sol")

    monkeypatch.setattr(
        "backend.workspace.forge.llm_bridge.subscription.run_structured_response",
        _fake_run_structured_response,
    )
    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc",
        model_id="gpt-6.2-sol",
        reasoning_effort="high",
        display_label="Codex 官方订阅",
    )
    res = asyncio.run(
        llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions="sys",
            user_prompt="user",
            timeout_seconds=900.0,
        )
    )
    assert res.text == "# ok"
    assert captured_kwargs["json_schema"] is None
    assert captured_kwargs["schema_name"] is None
    assert captured_kwargs["instructions"] == "sys"
    assert captured_kwargs["overall_timeout"] == 900.0
    assert float(captured_kwargs["request_timeout"]) >= 90.0
    assert float(captured_kwargs["request_timeout"]) == 300.0
    assert int(captured_kwargs["max_output_bytes"]) >= 256_000


def test_background_refine_tracks_retry_and_rejects_stale_revision(isolated_client, monkeypatch):
    from backend.workspace.forge import content_service

    client, ws, _ = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "后台微调"}, headers=WRITE).json()["id"]
    asset = str(uuid.uuid4())
    now = utc_now()
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """INSERT INTO forge_assets (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
               VALUES (?, ?, 'mindmap', '样例导图', '# 原导图', ?, ?)""",
            (asset, nb, now, now),
        )
    original = content_service.call_forge_llm_with_runtime
    calls = 0

    async def controlled_model(*args, **kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.25)
        if calls == 1:
            raise WorkspaceError(504, "provider_timeout", "模型等待超时")
        return await original(*args, **kwargs)

    monkeypatch.setattr(content_service, "call_forge_llm_with_runtime", controlled_model)
    path = f"/api/v1/notebooks/{nb}/forge/jobs"
    payload = {
        "kind": "mindmap_refine",
        "payload": {"asset_id": asset, "base_revision": 1, "instruction": "调整分支"},
    }
    first = client.post(path, json=payload, headers=WRITE)
    assert first.status_code == 200, first.text
    job_id = first.json()["id"]
    assert first.json()["target_asset_id"] == asset
    duplicate = client.post(path, json=payload, headers=WRITE)
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == job_id

    def wait_for(job, state):
        for _ in range(100):
            row = next(r for r in client.get(path).json() if r["id"] == job)
            if row["state"] == state:
                return row
            time.sleep(0.02)
        pytest.fail(f"job did not reach {state}: {row}")

    assert "超时" in wait_for(job_id, "failed")["error_message"]
    retry = client.post(f"{path}/{job_id}/retry", headers=WRITE)
    assert retry.status_code == 200, retry.text
    completed = wait_for(retry.json()["id"], "completed")
    assert (completed["result_kind"], completed["result_id"]) == ("mindmap", asset)
    stale = client.post(path, json=payload, headers=WRITE)
    assert stale.status_code == 409
    assert calls == 2


def test_numbered_refinement_keeps_long_unedited_content_and_checks_key():
    from backend.workspace.forge.exam_service import _single_refine_target, _validate_exam_refinement
    from backend.workspace.forge.exam_blocks import numbered_exam_blocks

    old = "# 卷\n\n## 计算题\n\n1. " + "长材料" * 4500 + "\n\n2. 旧题\n\n## 参考答案\n\n1. 答案：原答案\n\n2. 答案：旧值\n"
    blocks = numbered_exam_blocks(old)
    target = _single_refine_target("修改第 2 题的数值", blocks)
    model = "# 卷\n\n2. 新题\n\n## 参考答案\n\n2. 答案：新值\n"
    result = _validate_exam_refinement(old, model, blocks, target, "blank_plus_key")
    assert result == old.replace("旧题", "新题").replace("旧值", "新值")
    with pytest.raises(WorkspaceError, match="原卷已保留"):
        _validate_exam_refinement(old, "# 卷\n\n2. 新题", blocks, target, "blank_plus_key")


def test_pdf_selection_import_keeps_markup_and_never_grades_review_questions(isolated_client):
    from backend.workspace.forge.exam_selection import prepare_exam_bundle, render_exam_question_images
    from backend.workspace.forge.models import ExamQuestionSelection
    from backend.workspace.knowledge.provider import _validate_visual_attachments, build_responses_input_items

    client, ws, _ = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "PDF 选题"}, headers=WRITE).json()["id"]
    other = client.post("/api/v1/notebooks", json={"title": "另一门课"}, headers=WRITE).json()["id"]
    asset = str(uuid.uuid4())
    now = utc_now()
    md = r"""# 选题验收

## 一、单项选择题

1. 求 $\frac{1}{2}+\frac{1}{2}$。

A. 1
B. 2

## 二、解答题

2.（12 分）写出 `ORIGINAL`。

| 名称 | 值 |
| --- | --- |
| X | 1 |

## 参考答案与解析

1. 答案：A
解析：相加得到 1。

2. 答案：原始数据。
解析：说明完整过程。
"""
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """INSERT INTO forge_assets (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
               VALUES (?, ?, 'exam_paper', '选题验收', ?, ?, ?)""",
            (asset, nb, md, now, now),
        )
    path = f"/api/v1/notebooks/{nb}/forge"
    result = client.get(f"{path}/exams/{asset}/questions", params={"revision": 1, "mode": "student"})
    assert result.status_code == 200, result.text
    listed = result.json()
    assert [q["id"] for q in listed] == ["q1-1", "q2-1"]
    assert all(q["start"]["page"] == 1 for q in listed)
    payload = {"asset_id": asset, "revision": 1, "question_ids": [q["id"] for q in listed], "screenshots": True}
    selection = ExamQuestionSelection.model_validate(payload)
    with ws.lease() as store:
        exam, selected, text = prepare_exam_bundle(store, nb, selection)
        assert r"\frac{1}{2}" in text and "| 名称 | 值 |" in text and "原始数据" not in text
        images = render_exam_question_images(exam, selected, selection)
        assert len(images) == 2 and all(image.width > 900 and image.height > 45 for image in images)
        assert _validate_visual_attachments(images, []) == images
        content = build_responses_input_items(text, "mixed", [], [], images)[-1]["content"]
        assert len([item for item in content if item["type"] == "input_image"]) == 2
        assert "第 2 题" in content[-2]["text"] and "不生成课程引用编号" in content[-2]["text"]

    assert client.post(f"/api/v1/notebooks/{other}/forge/mistakes/import-exam", json=payload, headers=WRITE).status_code == 404
    assert client.post(f"{path}/mistakes/import-exam", json=payload, headers=WRITE).json()["added"] == 2
    assert client.post(f"{path}/mistakes/import-exam", json=payload, headers=WRITE).json()["existing"] == 2
    old_rows = client.get(f"{path}/mistakes").json()
    old_review = next(row for row in old_rows if row["question_type"] == "review_only")
    assert client.post(f"{path}/mistakes/{old_review['id']}/remove", headers=WRITE).is_success
    assert client.post(f"{path}/mistakes/import-exam", json=payload, headers=WRITE).json()["added"] == 1
    assert {row["id"] for row in client.get(f"{path}/mistakes").json()} == {row["id"] for row in old_rows}
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_assets SET revision = 2, content_markdown = '# 新版' WHERE id = ?", (asset,))
    assert client.post(f"{path}/mistakes/import-exam", json=payload, headers=WRITE).status_code == 409
    rows = client.get(f"{path}/mistakes").json()
    assert all(row["wrong_count"] == 0 and row["exam_origin"]["revision"] == 1 for row in rows)
    review = next(row for row in rows if row["question_type"] == "review_only")
    assert "ORIGINAL" in review["stem"] and review["answer"] == "原始数据。"
    quiz = client.post(f"{path}/quizzes", json={"mode": "mistake_retry"}, headers=WRITE).json()
    assert [q["type"] for q in quiz["questions"]] == ["single_choice"]


def test_mindmap_focused_read_respects_course_and_kind(isolated_client):
    client, ws, _ = isolated_client
    first, other = [client.post("/api/v1/notebooks", json={"title": title}, headers=WRITE).json()["id"]
                    for title in ("第一课", "第二课")]
    now = utc_now()
    ids = [str(uuid.uuid4()) for _ in range(4)]
    with ws.lease() as store, store.transaction(write=True) as conn:
        for asset, course, kind in zip(ids, [first, first, other, first], ["mindmap"] * 3 + ["report"]):
            conn.execute(
                """INSERT INTO forge_assets (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
                   VALUES (?, ?, ?, '测试', '# 内容', ?, ?)""",
                (asset, course, kind, now, now),
            )
    url = f"/api/v1/notebooks/{first}/forge/mindmaps"
    assert {item["id"] for item in client.get(url).json()} == set(ids[:2])
    for asset in ids:
        items = client.get(url, params={"asset_id": asset}).json()
        assert [item["id"] for item in items] == ([asset] if asset in ids[:2] else [])
