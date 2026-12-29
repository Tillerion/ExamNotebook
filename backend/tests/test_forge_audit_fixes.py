"""Regression tests for GPT-6.2-Sol V2-2 independent audit P1 & P2 fixes."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace.db import WorkspaceManager, utc_now

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    install_forge_llm_stub(monkeypatch)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        assert Path(app.state.workspace.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        yield client, app.state.workspace


def _seed_source(ws: WorkspaceManager, notebook_id: str, filename: str = "讲义.md") -> str:
    sid = str(uuid.uuid4())
    now = utc_now()
    text = (
        "带限信号的采样频率必须严格大于最高频率的两倍以避免频谱混叠。\n"
        "因果稳定线性时不变系统的收敛域必须包含单位圆或虚轴。\n"
        "有限长截断引起频谱泄漏，可通过汉宁窗或海明窗降低旁瓣幅度。"
    )
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, ?, ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (sid, notebook_id, filename, f"test/{sid}.md", len(text.encode("utf-8")), uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":3}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_p1_1_explicit_empty_sources_blocks_generation(isolated_client) -> None:
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "显式空源验证"}, headers=WRITE).json()
    _seed_source(ws, nb["id"])

    # Explicitly cleared `source_ids: []` MUST NOT silently pull all sources
    res = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/reports",
        json={"preset": "core_keypoints", "source_ids": []},
        headers=WRITE,
    )
    assert res.status_code == 400
    assert res.json()["detail"]["code"] == "forge_grounding_required"

    # Omitting source_ids uses default course scope and succeeds
    ok = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/reports",
        json={"preset": "core_keypoints"},
        headers=WRITE,
    )
    assert ok.status_code == 200
    assert len(ok.json()["source_ids"]) == 1


@pytest.fixture()
def scoped_course(isolated_client):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "范围校验"}, headers=WRITE).json()
    notebook_id = nb["id"]
    sid = _seed_source(ws, notebook_id, "UNSELECTED_FILE.md")
    now = utc_now()
    cid = str(uuid.uuid4())
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (cid, notebook_id, "隔离对话", now, now),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, position, content_json, created_at) "
            "VALUES (?, ?, 'user', 1, ?, ?)",
            (str(uuid.uuid4()), cid, json.dumps({"text": "UNSELECTED_CHAT"}), now),
        )
    return client, f"/api/v1/notebooks/{notebook_id}/forge", sid, cid


@pytest.mark.parametrize("change", ["deleted", "pending", "failed", "incompatible", "empty", "old_version"])
def test_missing_selected_evidence_blocks_partial_prompt_and_coverage(scoped_course, monkeypatch, change):
    client, base, sid, cid = scoped_course
    ws = app.state.workspace
    other = _seed_source(ws, base.split("/")[-2], "READY.md")
    calls = install_forge_llm_stub(monkeypatch)
    with ws.lease() as store, store.transaction(write=True) as conn:
        if change == "deleted":
            conn.execute("DELETE FROM sources WHERE id = ?", (sid,))
        elif change in ("pending", "failed"):
            conn.execute("UPDATE sources SET index_status = ? WHERE id = ?", (change, sid))
        elif change == "incompatible":
            conn.execute("UPDATE source_chunks SET index_version = 999 WHERE source_id = ?", (sid,))
        elif change == "old_version":
            conn.execute("UPDATE sources SET version = 2 WHERE id = ?", (sid,))
        else:
            conn.execute("UPDATE source_chunks SET text = ' ' WHERE source_id = ?", (sid,))
    for endpoint in ("reports", "evidence-coverage"):
        for free in (False, True):
            res = client.post(f"{base}/{endpoint}", headers=WRITE, json={
                "source_ids": [other, sid], "conversation_ids": [cid], "allow_free_generation": free,
            })
            assert res.status_code == 400, res.text[:200]
            assert "1/2" in res.json()["detail"]["message"]
    assert not calls
    ok = client.post(f"{base}/reports", headers=WRITE, json={"source_ids": [other]})
    assert ok.status_code == 200 and ok.json()["source_ids"] == [other]
    assert "UNSELECTED_" not in calls[-1]["user_prompt"]


def test_unindexed_html_never_enters_prompt_and_rebuild_recovers(isolated_client, monkeypatch):
    import asyncio
    from backend.workspace.knowledge.index_store import rebuild_index

    client, ws = isolated_client
    nb_id = client.post("/api/v1/notebooks", json={"title": "网页资料"}, headers=WRITE).json()["id"]
    base = f"/api/v1/notebooks/{nb_id}"
    calls = install_forge_llm_stub(monkeypatch)
    # Hold automatic indexing so the first request deterministically sees the original only.
    with monkeypatch.context() as pending:
        pending.setattr(app.state, "index_service", None)
        uploaded = client.post(f"{base}/sources", headers=WRITE, files={
            "file": ("fixture.html", b"<html><body>VISIBLE_TEXT<script>HIDDEN_SCRIPT</script></body></html>", "text/html"),
        })
    sid = uploaded.json()["id"]
    path = f"{base}/forge/reports"
    blocked = client.post(path, headers=WRITE, json={"source_ids": [sid]})
    assert blocked.status_code == 400 and not calls
    asyncio.run(rebuild_index(ws, nb_id, sid))
    result = client.post(path, headers=WRITE, json={"source_ids": [sid]})
    assert result.status_code == 200, result.text
    assert "VISIBLE_TEXT" in calls[-1]["user_prompt"]
    assert "HIDDEN_SCRIPT" not in str(calls)


@pytest.mark.parametrize("kind", ["reports", "mindmaps", "exams"])
def test_refinement_keeps_empty_source_and_chat_selection(scoped_course, monkeypatch, kind):
    client, base, _, _ = scoped_course
    calls = install_forge_llm_stub(monkeypatch)
    created = client.post(
        f"{base}/{kind}", headers=WRITE,
        json={"allow_free_generation": True, "source_ids": [], "conversation_ids": []},
    )
    assert created.status_code == 200, created.text
    assert created.json()["source_ids"] == []
    assert created.json()["conversation_ids"] == []
    assert "UNSELECTED_" not in calls[-1]["user_prompt"]
    calls.clear()
    refined = client.post(
        f"{base}/{kind}/{created.json()['id']}/refine", headers=WRITE, json={"instruction": "精简文字"},
    )
    assert refined.status_code == 200, refined.text
    assert calls
    assert all("UNSELECTED_" not in call["user_prompt"] for call in calls)


@pytest.mark.parametrize("scope", ["empty", "no_free", "implicit", "file", "chat"])
def test_html_respects_selected_sources_and_conversations(scoped_course, monkeypatch, scope):
    from backend.workspace.forge import html_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget

    client, base, sid, cid = scoped_course
    prompts = []

    async def capture(_target, *, user_prompt, **_kwargs):
        prompts.append(user_prompt)
        return ForgeLLMResult(
            text="<!DOCTYPE html><html><head><title>范围校验</title></head><body><main>"
                 "<h1>课程练习</h1><p>这是合成内容。</p><button>查看</button></main></body></html>",
            generation_mode="llm", provider_name="Test", model="fixture-html",
        )

    target = ForgeRuntimeTarget(kind="hub", cfg=None, model_id="fixture-html", reasoning_effort=None, display_label="Test")
    monkeypatch.setattr(html_service, "resolve_forge_provider_runtime", lambda *args, **kwargs: target)
    monkeypatch.setattr(html_service, "call_forge_llm_with_runtime", capture)
    payload = {"prompt": "生成学习网页", "auto_verify": False, "allow_free_generation": scope == "empty"}
    if scope != "implicit":
        payload["source_ids"] = [sid] if scope == "file" else []
        payload["conversation_ids"] = [cid] if scope == "chat" else []
    created = client.post(f"{base}/html-artifacts", json=payload, headers=WRITE)
    if scope == "no_free":
        assert created.status_code == 400, created.text[:200]
        assert created.json()["detail"]["code"] == "forge_grounding_required"
        assert not prompts
        return
    assert created.status_code == 200, created.text[:200]
    art = created.json()
    refined = client.post(
        f"{base}/html-artifacts/{art['id']}/refine",
        json={"instruction": "精简文字", "base_revision": 1}, headers=WRITE,
    )
    assert refined.status_code == 200, refined.text[:200]
    assert refined.json()["verification"]["status"] == "skipped"
    assert len(prompts) == 2
    for prompt in prompts:
        assert ("UNSELECTED_FILE" in prompt) == (scope in {"implicit", "file"})
        assert ("UNSELECTED_CHAT" in prompt) == (scope in {"implicit", "chat"})
    assert art["source_ids"] == ([sid] if scope in {"implicit", "file"} else [])
    assert art["conversation_ids"] == ([cid] if scope in {"implicit", "chat"} else [])
    if scope == "file":
        assert client.delete(f"{base.removesuffix('/forge')}/sources/{sid}", headers=WRITE).is_success
        path = f"{base}/html-artifacts/{art['id']}"
        blocked = client.post(f"{path}/refine", json={"instruction": "继续改写"}, headers=WRITE)
        assert blocked.status_code == 400 and len(prompts) == 2
        assert client.get(path).json()["current_revision"] == refined.json()["current_revision"]



@pytest.mark.parametrize("case", ["report", "hashtag", "single", "multiple", "empty_branch", "revision", "count"])
def test_forge_reports_and_maps_preserve_complete_content(scoped_course, monkeypatch, case):
    from backend.workspace.forge import content_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult

    client, base, _, _ = scoped_course
    kind = "reports" if case == "report" else "mindmaps"
    route = f"{base}/{kind}"
    original = "# 章节\n\n" + "正文" * 6200 + "\n\n保留附录末尾"
    tree = "# 课程\n## 章节甲\n- 例题"
    invalid = {"hashtag": "这是一段正文 C#。", "single": "# 只有标题", "multiple": "# 一\n## 甲\n# 二",
               "empty_branch": "# 只有标题\n##   "}
    prompts = []

    async def answer(target, *, user_prompt, **kwargs):
        prompts.append(user_prompt)
        text = invalid.get(case, tree)
        if case == "report":
            text = original if len(prompts) == 1 else user_prompt.split("【原报告】\n")[1].split("\n\n【")[0]
        elif len(prompts) == 2:
            text = "# 无效独根" if case == "revision" else "# 更新\n## 章节乙\n1. 题目\n2. 解析"
        return ForgeLLMResult(text=text, generation_mode="llm", provider_name="Test", model=f"mock-{len(prompts)}")

    monkeypatch.setattr(content_service, "call_forge_llm_with_runtime", answer)
    created = client.post(route, json={"source_ids": [], "allow_free_generation": True}, headers=WRITE)
    if case in invalid:
        assert created.status_code == 502, created.text[:120]
        assert client.get(route).json() == []
        return
    assert created.status_code == 200, created.text[:120]
    item = created.json()
    refined = client.post(f"{route}/{item['id']}/refine", json={"instruction": "保留正文", "base_revision": 1}, headers=WRITE)
    saved, = client.get(route).json()
    if case == "revision":
        assert refined.status_code == 502
        assert saved == item
        return
    assert refined.status_code == 200, refined.text[:120]
    assert saved["revision"] == 2
    if case == "report":
        assert original in prompts[1]
        assert "保留附录末尾" in saved["content_markdown"]
    else:
        assert saved["meta"]["node_count"] == 4
        assert saved["meta"]["model"] == "mock-2"
        feed = next(rec for rec in client.get(base + "/feed").json() if rec["id"] == item["id"])
        assert feed["subtitle"] == "4 个节点 · v2"
        assert feed["model"] == "mock-2"


@pytest.mark.parametrize("case", [
    "prose", "empty_stem", "no_key", "missing_key", "empty_key", "wrong_number",
    "duplicate", "teacher_missing", "inline_leak", "custom_short", "custom_type", "truncated", "declared_count", "blueprint",
])
def test_incomplete_exam_not_saved(scoped_course, monkeypatch, case):
    from backend.workspace.forge import exam_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult

    client, base, sid, _ = scoped_course
    request = {"source_ids": [sid]}
    paper = "# 验收卷\n\n## 一、简答题\n\n1. 第一题\n2. 第二题\n\n## 参考答案\n\n1. 答案：甲\n2. 答案：乙"
    if case == "blueprint":
        request.update(quality_mode="standard", blueprint={"items": [
            {"number": i, "knowledge_point": f"知识点{i}"} for i in (1, 2, 3)
        ]})
    if case == "teacher_missing":
        request["answer_mode"] = "teacher_annotated"
        paper = "# 教师卷\n\n## 简答题\n\n1. 第一题\n答案：甲\n2. 第二题"
    if case.startswith("custom_"):
        request.update(structure_mode="custom", sections=[{
            "type": "short_answer" if case == "custom_short" else "fill_blank",
            "count": 3 if case == "custom_short" else 2,
        }])
    markdown = {
        "declared_count": paper.replace("简答题", "简答题（共 3 题）"),
        "prose": "资料不够，暂时无法命题。",
        "empty_stem": paper.replace("第一题", ""),
        "no_key": paper.split("## 参考答案")[0],
        "missing_key": paper.split("2. 答案")[0],
        "empty_key": paper.replace("答案：乙", "答案："),
        "wrong_number": paper.replace("2. 答案", "3. 答案"),
        "duplicate": paper.replace("2.", "1."),
        "inline_leak": paper.replace("第一题", "第一题\n答案：甲"),
    }.get(case, paper)

    async def generate(*args, **kwargs):
        return ForgeLLMResult(text=markdown, generation_mode="llm", provider_name="Test",
                              model="fixture", truncated=case == "truncated")

    monkeypatch.setattr(exam_service, "call_forge_llm_with_runtime", generate)
    res = client.post(base + "/exams", headers=WRITE, json=request)
    assert res.status_code == 502, res.text[:200]
    assert client.get(base + "/exams").json() == []


def _finished_job(client, path, response):
    import time

    assert response.status_code == 200, response.text[:200]
    job_id = response.json()["id"]
    for _ in range(150):
        row = next(j for j in client.get(path).json() if j["id"] == job_id)
        if row["state"] in ("failed", "completed", "cancelled"):
            return row
        time.sleep(0.02)
    pytest.fail(f"任务未结束 {row}")


@pytest.mark.parametrize("stop", ["failed", "cancelled", "deleted"])
def test_exam_batch_retry_preserves_committed_papers(scoped_course, monkeypatch, stop):
    import asyncio
    import threading
    from backend.workspace.common import WorkspaceError
    from backend.workspace.forge import exam_service

    client, base, sid, _ = scoped_course
    path = base + "/jobs"
    original = exam_service.call_forge_llm_with_runtime
    prompts = []
    second_started = threading.Event()

    async def generate(target, **kwargs):
        prompts.append(kwargs["user_prompt"])
        if len(prompts) == 2:
            second_started.set()
            if stop == "cancelled":
                await asyncio.sleep(30)
            raise WorkspaceError(502, "test_interrupted", "第二套模拟失败")
        return await original(target, **kwargs)

    monkeypatch.setattr(exam_service, "call_forge_llm_with_runtime", generate)
    req = {"kind": "exam_paper", "payload": {"paper_count": 3, "source_ids": [sid], "title": "练习"}}
    first = client.post(path, headers=WRITE, json=req)
    assert first.status_code == 200 and second_started.wait(3)
    if stop == "cancelled":
        first = client.post(f"{path}/{first.json()['id']}/cancel", headers=WRITE)
    job = _finished_job(client, path, first)
    assert job["state"] == ("cancelled" if stop == "cancelled" else "failed")
    saved, = client.get(base + "/exams").json()
    assert saved["config"]["batch_index"] == 1
    assert job["result_count"] == 1
    assert "已保存 1 套" in (job["error_message"] or job["stage_label"])
    if stop == "deleted":
        assert client.delete(base + "/exams/" + saved["id"], headers=WRITE).is_success
    retry = client.post(f"{path}/{job['id']}/retry", headers=WRITE)
    if stop == "deleted":
        assert retry.status_code == 409
        assert len(prompts) == 2 and client.get(base + "/exams").json() == []
        return
    done = _finished_job(client, path, retry)
    assert done["state"] == "completed" and done["result_count"] == 3
    assert done["result_id"] == saved["id"]
    assert len(prompts) == 4
    assert "第 2/3 套" in prompts[2] and "第 3/3 套" in prompts[3]
    assert sorted(a["config"]["batch_index"] for a in client.get(base + "/exams").json()) == [1, 2, 3]
    assert client.post(f"{path}/{job['id']}/retry", headers=WRITE).status_code == 404


@pytest.mark.parametrize(("kind", "entry"), [
    ("quiz", "create_quiz_session"), ("report", "create_report"), ("mindmap", "create_mindmap"),
    ("interactive_html", "create_interactive_html_artifact"), ("exam_paper", "create_exam_paper"),
])
def test_failed_generation_can_retry_original_model(scoped_course, monkeypatch, kind, entry):
    from backend.workspace.common import WorkspaceError
    from backend.workspace.forge import jobs

    client, base, sid, _ = scoped_course
    path = base + "/jobs"
    seen = []
    resolve = jobs.resolve_forge_provider_runtime

    def changed_critic(conn, **kwargs):
        model = kwargs["critic_model"] or ("new-critic" if seen else "initial-critic")
        return resolve(conn, model=model)

    def changed_default(conn, **kwargs):
        kwargs["model"] = kwargs.get("model") or ("new-model" if seen else "initial-model")
        return resolve(conn, **kwargs)

    async def interrupted(store, notebook_id, req, **kwargs):
        seen.append((req.model, req.source_ids, getattr(req, "critic_model", None)))
        raise WorkspaceError(502, "test_interrupted", "上游模拟失败")

    monkeypatch.setattr(jobs, entry, interrupted)
    monkeypatch.setattr(jobs, "resolve_forge_provider_runtime", changed_default)
    monkeypatch.setattr(jobs, "resolve_critic_provider_runtime", changed_critic)
    payload = {"source_ids": [sid]}
    deep = kind in ("exam_paper", "quiz")
    if deep:
        payload["quality_mode"] = "deep"
    job = _finished_job(client, path, client.post(path, headers=WRITE, json={"kind": kind, "payload": payload}))
    assert job["state"] == "failed"
    for override in ({"source_ids": []}, {"payload": {"conversation_ids": ["chat"]}},
                     {"shared_config": {"allow_free_generation": True}}):
        rejected = client.post(f"{path}/{job['id']}/retry", headers=WRITE, json=override)
        assert rejected.status_code == 422
    assert client.get(path).json() == [job]
    saved = app.state.forge_jobs._jobs[job["id"]].retry_request
    saved.payload["shared_config"] = {"source_ids": []}
    assert client.post(f"{path}/{job['id']}/retry", headers=WRITE).status_code == 422
    assert client.get(path).json() == [job]
    del saved.payload["shared_config"]
    again = _finished_job(client, path, client.post(f"{path}/{job['id']}/retry", headers=WRITE))
    assert again["state"] == "failed" and again["id"] != job["id"]
    assert seen == [("initial-model", [sid], "initial-critic" if deep else None)] * 2
    assert len(client.get(path).json()) == 1


def _card_rows(first, count):
    return [{"card_type": "qa", "front": f"合成题目{i}", "back": f"合成答案{i}"} for i in range(first, first + count)]


@pytest.mark.parametrize("fault", ["missing", "duplicate", "blank", "type", "malformed", "cloze", "oversize"])
def test_fixed_flashcards_reject_invalid_batch(scoped_course, monkeypatch, fault):
    from backend.workspace.forge import flashcard_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult

    client, base, _, _ = scoped_course
    cards = _card_rows(1, 2)
    if fault == "missing":
        cards.pop()
    else:
        cards[1].update({
            "duplicate": {"front": " 合成题目1 "}, "blank": {"back": "   "}, "type": {"card_type": "other"},
            "malformed": {"front": ["非文本"]}, "cloze": {"card_type": "cloze"}, "oversize": {"back": "x" * 3001},
        }[fault])

    async def generate(*args, **kwargs):
        return ForgeLLMResult(text=json.dumps({"cards": cards}), generation_mode="llm", provider_name="Test", model="mock")

    monkeypatch.setattr(flashcard_service, "call_forge_llm_with_runtime", generate)
    url = base + "/flashcards"
    res = client.post(url + "/generate", headers=WRITE, json={"count": 2, "source_ids": [], "allow_free_generation": True})
    assert res.status_code == 502
    assert client.get(url).json()["cards"] == []


def test_partial_flashcards_resume_only_missing_batch(scoped_course, monkeypatch):
    import time
    from backend.workspace.forge import flashcard_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult

    client, base, _, _ = scoped_course
    calls = []
    responses = [_card_rows(1, 25), _card_rows(1, 5), _card_rows(1, 5), _card_rows(26, 5)]

    async def generate(target, *, user_prompt, **kwargs):
        calls.append(user_prompt)
        return ForgeLLMResult(text=json.dumps({"cards": responses.pop(0)}), generation_mode="llm",
                              provider_name="Test", model=target.model_id)

    def finish(res):
        assert res.is_success, res.text[:100]
        job_id = res.json()["id"]
        for _ in range(100):
            result = next(j for j in client.get(base + "/jobs").json() if j["id"] == job_id)
            if result["state"] in ("failed", "completed"):
                return result
            time.sleep(0.02)
        pytest.fail("闪卡任务未结束")

    monkeypatch.setattr(flashcard_service, "call_forge_llm_with_runtime", generate)
    req = {"kind": "flashcards", "payload": {"count": 30, "source_ids": [], "allow_free_generation": True}}
    job = finish(client.post(base + "/jobs", headers=WRITE, json=req))
    for _ in range(2):
        assert job["state"] == "failed", job
        assert job["result_count"] == 25
        assert "25" in job["error_message"]
        assert len(client.get(base + "/flashcards").json()["cards"]) == 25
        job = finish(client.post(f"{base}/jobs/{job['id']}/retry", headers=WRITE, json={}))
    assert job["state"] == "completed"
    assert job["result_count"] == 30
    assert len(calls) == 4
    assert all("请生成 5 张" in p for p in calls[1:])
    cards = client.get(base + "/flashcards").json()["cards"]
    assert len(cards) == len({c["front"] for c in cards}) == 30


@pytest.mark.parametrize("action", ["review", "edit", "blank"])
def test_flashcard_edits_and_reviews_match_displayed_card(scoped_course, action):
    client, base, _, _ = scoped_course
    url = base + "/flashcards"
    body = {"front": "概念", "back": "定义"}
    card = client.post(url, headers=WRITE, json=body).json()
    path = url + "/" + card["id"]
    if action == "blank":
        assert client.post(url, headers=WRITE, json={**body, "front": "  "}).status_code == 422
        assert client.patch(path, headers=WRITE, json={"back": "\t"}).status_code == 422
        return
    version = {"base_updated_at": card["updated_at"]}
    if action == "review":
        first = client.post(path + "/review", headers=WRITE, json={**version, "rating": 3})
        stale = client.post(path + "/review", headers=WRITE, json={**version, "rating": 1})
    else:
        first = client.patch(path, headers=WRITE, json={**version, "back": "新版定义"})
        stale = client.patch(path, headers=WRITE, json={**version, "back": "迟到的修改"})
    assert first.status_code == 200
    assert stale.status_code == 409
    saved, = client.get(url).json()["cards"]
    assert saved["reps"] == int(action == "review")
    assert saved["back"] == first.json()["back"]


@pytest.fixture()
def presentation_case(scoped_course, monkeypatch):
    from backend.workspace.forge import llm_bridge, ppt_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget

    client, base, _, _ = scoped_course
    target = ForgeRuntimeTarget(kind="hub", cfg=None, model_id="fixture", reasoning_effort=None, display_label="Test")
    monkeypatch.setattr(ppt_service, "resolve_forge_provider_runtime", lambda *args, **kwargs: target)
    replies, calls = {}, []

    async def answer(_target, *, schema_name, user_prompt, **kwargs):
        calls.append((schema_name, user_prompt))
        payload = replies.get(schema_name, {"slides": _pages(1, 4)})
        if callable(payload):
            return ForgeLLMResult(text=await payload(), generation_mode="llm", provider_name="Test", model="fixture")
        return ForgeLLMResult(
            text=json.dumps(payload), generation_mode="llm", provider_name="Test", model="fixture",
            truncated=payload.get("truncated", False),
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", answer)
    req = {"source_ids": [], "allow_free_generation": True, "length_preset": "custom", "slide_count": 4}
    return client, base + "/presentations", req, replies, calls


def _pages(first, last):
    return [{"index": i, "title": f"测试第{i}页", "layout": "content_bullets"} for i in range(first, last + 1)]


@pytest.mark.parametrize("case", ["legacy", "missing_stamp", "missing_revision", "edited", "same_revision"])
def test_ppt_delete_requires_confirmed_version(presentation_case, case):
    client, url, req, _, _ = presentation_case
    deck = client.post(url, json=req, headers=WRITE).json()
    path = f"{url}/{deck['id']}"
    params = {"base_revision": deck["revision"], "base_updated_at": deck["updated_at"]}
    if case == "legacy":
        params.clear()
    elif case == "missing_stamp":
        del params["base_updated_at"]
    elif case == "missing_revision":
        del params["base_revision"]
    elif case == "edited":
        assert client.patch(path + "/outline", json={"title": "新版"}, headers=WRITE).status_code == 200
    else:
        assert client.patch(path + "/theme", json={"theme": "dark_tech"}, headers=WRITE).status_code == 200
    before = client.get(path).json()
    rejected = client.delete(path, params=params, headers=WRITE)
    assert rejected.status_code == 409
    assert "刷新" in rejected.json()["detail"]["message"]
    assert client.get(path).json() == before
    confirmed = {"base_revision": before["revision"], "base_updated_at": before["updated_at"]}
    assert client.delete(path, params=confirmed, headers=WRITE).status_code == 200
    assert client.get(path).status_code == 404


@pytest.fixture()
def blocked_svg(presentation_case):
    client, url, req, replies, _ = presentation_case
    pages = _pages(1, 4)
    for page in pages[1:3]:
        page.update(layout="diagram_focus", visual_kind="svg", visual_id=f"fig-{page['index']}", visual_brief="原图")
    replies["forge_presentation_deck"] = {"slides": pages}
    started, release = threading.Event(), threading.Event()
    requests = []

    async def draw():
        number = len(requests) + 1
        requests.append(number)
        if number == 1:
            started.set()
            assert await asyncio.to_thread(release.wait, 10)
        if number == 2 and "manual_gate" in replies:
            entered, resume = replies["manual_gate"]
            entered.set()
            assert await asyncio.to_thread(resume.wait, 10)
        if number == replies.get("invalid_svg"):
            return "invalid"
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><text>图{number}</text></svg>'

    replies["forge_presentation_visual_svg"] = draw
    return client, url, req, started, release, requests


@pytest.mark.parametrize("entry,change", [
    ("auto", "remove"), ("auto", "reorder"), ("auto", "rename"), ("auto", "revision"),
    ("auto", "manual"), ("auto", "unchanged"), ("manual", "body"), ("manual", "theme"),
    ("manual", "manual"), ("manual", "remove"), ("manual", "same_revision_failure"),
])
def test_ppt_late_visual_checks_original_page_and_pending_queue(blocked_svg, presentation_case, entry, change):
    client, url, req, started, release, requests = blocked_svg
    _, _, _, replies, _ = presentation_case
    if change in {"body", "rename"}:
        replies["invalid_svg"] = 1
    elif change == "same_revision_failure":
        replies["invalid_svg"] = 2
    if entry == "manual":
        deck = client.post(url, json=req, headers=WRITE).json()
        target = f"{url}/{deck['id']}/slides/2/visual/generate"
    else:
        target = url
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, target, headers=WRITE,
                              json={**req, "svg_visual_mode": "auto"} if entry == "auto" else {})
        try:
            assert started.wait(10)
            deck, = client.get(url).json()
            path = f"{url}/{deck['id']}"
            slides = deck["slides"]
            if change == "rename":
                saved = client.patch(f"{url.removesuffix('/presentations')}/artifacts/presentation/{deck['id']}/title",
                                     json={"title": "另一主题"}, headers=WRITE)
            elif change == "theme":
                saved = client.patch(path + "/theme", json={"theme": "dark_tech"}, headers=WRITE)
            elif change == "manual":
                saved = client.post(path + "/slides/2/visual/generate", json={"extra_instruction": "新图"}, headers=WRITE)
                assert "图2" in saved.json()["slides"][1]["visual_code"]
            elif change == "same_revision_failure":
                failed = client.post(path + "/slides/2/visual/generate", json={}, headers=WRITE)
                assert failed.status_code == 502
                saved = client.get(path)
                assert saved.json()["revision"] == 1 and saved.json()["slides"][1]["visual_status"] == "failed"
            elif change == "unchanged":
                saved = client.get(path)
            else:
                if change == "remove":
                    slides[1].update(title="新页", visual_kind="none", visual_status="none", visual_id="", visual_brief="")
                elif change == "reorder":
                    slides[1], slides[2] = slides[2], slides[1]
                elif change == "body":
                    slides[1]["bullets"] = ["已修改正文"]
                saved = client.patch(path + "/outline", json={"base_revision": 1, "slides": slides}, headers=WRITE)
            assert saved.status_code == 200, saved.text
            before = client.get(path).json()
        finally:
            release.set()
        result = pending.result(timeout=10)
    after = client.get(path).json()
    if change == "unchanged":
        assert after["revision"] == 1
        assert [s["visual_status"] for s in after["slides"][1:3]] == ["ready", "ready"]
    else:
        assert after == before
    assert len(requests) == (2 if change in {"manual", "unchanged", "same_revision_failure"} else 1)
    if entry == "auto":
        assert result.status_code == 200 and result.json() == after
    else:
        assert result.status_code == 409 and result.json()["detail"]["code"] == "forge_revision_conflict"


def test_ppt_manual_visual_after_reorder_requires_current_selection(blocked_svg, presentation_case):
    client, url, req, _, release, requests = blocked_svg
    _, _, _, _, calls = presentation_case
    deck = client.post(url, json=req, headers=WRITE).json()
    path = f"{url}/{deck['id']}"
    slides = deck["slides"]
    slides[1], slides[2] = slides[2], slides[1]
    assert client.patch(path + "/outline", json={"slides": slides}, headers=WRITE).status_code == 200
    target = path + "/slides/2/visual/generate"
    release.set()
    for stale in [{"base_revision": 1}, {"base_revision": 2, "visual_id": "fig-2"}]:
        assert client.post(target, json=stale, headers=WRITE).status_code == 409
    assert not requests
    updated = client.get(path).json()
    for revision in (2, 3):
        payload = {"base_revision": revision, "visual_id": "fig-3"}
        if revision == 3:
            payload.update(intent="redraw", base_updated_at=updated["updated_at"])
        result = client.post(target, json=payload, headers=WRITE)
        assert result.status_code == 200
        updated = result.json()
        assert "第 2 页《测试第3页》" in calls[-1][1]
        assert updated["revision"] == revision + 1
        assert f"图{revision - 1}" in updated["slides"][1]["visual_code"]
        assert updated["slides"][2] == slides[2]


@pytest.mark.parametrize("intent", [None, "fill", "redraw"])
def test_ppt_completed_auto_visual_is_not_a_missing_slot(blocked_svg, intent):
    client, url, req, _, release, requests = blocked_svg
    release.set()
    deck = client.post(url, json={**req, "svg_visual_mode": "auto"}, headers=WRITE).json()
    assert deck["revision"] == 1 and deck["slides"][1]["visual_status"] == "ready"
    path = f"{url}/{deck['id']}"
    target = path + "/slides/2/visual/generate"
    payload = {"base_revision": 1, "visual_id": "fig-2"}
    if intent:
        payload.update(intent=intent)
    denied = client.post(target, json=payload, headers=WRITE)
    assert denied.status_code == 409 and "刷新" in denied.json()["detail"]["message"]
    assert len(requests) == 2 and client.get(path).json() == deck
    payload.update(intent="redraw", base_updated_at=deck["updated_at"])
    redrawn = client.post(target, json=payload, headers=WRITE).json()
    assert redrawn["revision"] == 2 and "图3" in redrawn["slides"][1]["visual_code"]
    assert redrawn["slides"][2] == deck["slides"][2]


def test_ppt_fill_rechecks_failure_state_and_allows_retry(blocked_svg, presentation_case):
    client, url, req, _, release, requests = blocked_svg
    presentation_case[3]["invalid_svg"] = 1
    release.set()
    deck = client.post(url, json=req, headers=WRITE).json()
    target = f"{url}/{deck['id']}/slides/2/visual/generate"
    payload = {"intent": "fill", "base_revision": 1, "visual_id": "fig-2", "expected_status": "placeholder"}
    assert client.post(target, json=payload, headers=WRITE).status_code == 502
    assert client.post(target, json=payload, headers=WRITE).status_code == 409
    assert len(requests) == 1
    payload["expected_status"] = "failed"
    result = client.post(target, json=payload, headers=WRITE)
    assert result.status_code == 200 and result.json()["slides"][1]["visual_status"] == "ready"


def test_ppt_auto_visual_finishing_while_fill_waits(blocked_svg, presentation_case):
    client, url, req, started, release, _ = blocked_svg
    entered, resume = threading.Event(), threading.Event()
    presentation_case[3]["manual_gate"] = entered, resume
    with ThreadPoolExecutor(max_workers=2) as pool:
        auto = pool.submit(client.post, url, json={**req, "svg_visual_mode": "auto"}, headers=WRITE)
        try:
            assert started.wait(10)
            deck, = client.get(url).json()
            path = f"{url}/{deck['id']}"
            fill = pool.submit(client.post, path + "/slides/2/visual/generate", headers=WRITE,
                               json={"intent": "fill", "base_revision": 1, "visual_id": "fig-2"})
            assert entered.wait(10)
            release.set()
            ready = auto.result(timeout=10).json()
            assert ready["revision"] == 1 and "图1" in ready["slides"][1]["visual_code"]
        finally:
            release.set()
            resume.set()
        assert fill.result(timeout=10).status_code == 409
    assert client.get(path).json() == ready


@pytest.mark.parametrize("outline", [_pages(1, 3), _pages(1, 3) + _pages(3, 3), _pages(1, 5)])
def test_ppt_bad_confirmed_plan_never_starts_generation(presentation_case, outline):
    client, url, req, _, calls = presentation_case
    res = client.post(url, json={**req, "outline": outline}, headers=WRITE)
    assert res.status_code == 422
    assert not calls


def test_ppt_missing_source_blocks_refinement_before_model(presentation_case, scoped_course):
    client, url, req, _, calls = presentation_case
    _, base, sid, _ = scoped_course
    created = client.post(url, json={**req, "source_ids": [sid], "allow_free_generation": False}, headers=WRITE)
    assert created.status_code == 200, created.text
    path = f"{url}/{created.json()['id']}"
    assert client.delete(f"{base.removesuffix('/forge')}/sources/{sid}", headers=WRITE).is_success
    calls.clear()
    blocked = client.post(f"{path}/refine", json={"instruction": "整理格式"}, headers=WRITE)
    assert blocked.status_code == 400 and not calls
    assert client.get(path).json()["slides"] == created.json()["slides"]


def test_ppt_does_not_cut_off_long_user_edits(presentation_case):
    client, url, req, replies, calls = presentation_case
    deck = client.post(url, json={**req, "output_mode": "outline_only"}, headers=WRITE).json()
    path = url + "/" + deck["id"]
    saved = client.patch(path + "/outline", json={"custom_markdown": "开头" * 12000 + "保留尾页"}, headers=WRITE)
    assert saved.status_code == 200
    res = client.post(path + "/refine", json={"instruction": "整理格式"}, headers=WRITE)
    assert res.status_code == 200
    assert "保留尾页" in calls[-1][1]


@pytest.mark.parametrize("fault", [
    "empty", "short", "repeat", "blank", "invalid", "truncated", "confirmed", "plan", "second", "restart",
])
def test_ppt_refuses_incomplete_pages(presentation_case, fault):
    client, url, req, replies, calls = presentation_case
    pages = _pages(1, 4)
    if fault in {"plan", "second", "restart"}:
        req["slide_count"] = 30
        replies["forge_ppt_batch_plan"] = {"slides": _pages(1, 29 if fault == "plan" else 30)}
        replies["forge_presentation_deck_batch_1"] = {"slides": _pages(1, 15)}
        replies["forge_presentation_deck_batch_2"] = {"slides": _pages(1, 15) if fault == "restart" else _pages(16, 29)}
    elif fault == "confirmed":
        req["outline"] = pages
        replies["forge_presentation_deck"] = {"slides": pages[:2]}
    else:
        if fault == "blank":
            pages[2]["title"] = "   "
        elif fault == "invalid":
            pages[2] = None
        elif fault == "repeat":
            pages[2]["index"] = 2
        replies["forge_ppt_outline"] = {
            "slides": pages[:{"empty": 0, "short": 3}.get(fault, 4)], "truncated": fault == "truncated",
        }
    route = url + "/outline" if "forge_ppt_outline" in replies else url
    res = client.post(route, json=req, headers=WRITE)
    assert res.status_code == 502, res.text[:200]
    assert len(calls) == (3 if fault in {"second", "restart"} else 1)
    assert client.get(url).json() == []


@pytest.mark.parametrize("fault", ["missing", "markdown", "wrong", "ambiguous", "truncated", "convert"])
def test_ppt_invalid_revision_preserves_original(presentation_case, fault):
    client, url, req, replies, calls = presentation_case
    if fault in {"markdown", "convert"}:
        req["output_mode"] = "outline_only"
    deck = client.post(url, json=req, headers=WRITE).json()
    path = url + "/" + deck["id"]
    if req.get("output_mode"):
        saved = client.patch(path + "/outline", json={"custom_markdown": "# 手改内容"}, headers=WRITE)
        assert saved.status_code == 200
        deck = saved.json()
    calls.clear()
    replies["forge_presentation_refine"] = {
        "wrong": {"slide": _pages(1, 1)[0]},
        "ambiguous": {"slides": _pages(2, 2) * 2},
        "truncated": {"slides": _pages(1, 4), "truncated": True},
    }.get(fault, {"slides": _pages(1, 4)})
    replies["forge_presentation_convert"] = {"slides": _pages(1, 1)}
    body = {"instruction": "更新举例"}
    if fault != "truncated":
        body["target_slide_index"] = 5 if fault == "missing" else 2
    res = (client.post(path + "/convert", json={}, headers=WRITE) if fault == "convert"
           else client.post(path + "/refine", json=body, headers=WRITE))
    before_call = fault in {"missing", "markdown"}
    assert res.status_code == (422 if before_call else 502), res.text[:200]
    assert len(calls) == (0 if before_call else 1)
    assert client.get(path).json() == deck


@pytest.mark.parametrize("kind", ["book", "presentation"])
def test_book_and_slides_keep_unlinked_material_out_of_followups(scoped_course, monkeypatch, kind):
    from backend.workspace.forge import book_service, llm_bridge, ppt_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget

    client, base, _, _ = scoped_course
    prompts = {}
    chapter = {"title": "集合", "goal": "理解集合", "estimated_minutes": 10}
    intro = {"block_type": "intro", "title": "导学", "summary_markdown": "理解集合基本概念。", "learning_goals": ["集合定义"]}
    concept = {"block_type": "concept", "title": "定义", "markdown": "集合是元素的全体。"}
    slide = {"index": 1, "layout": "cover", "title": "集合"}
    responses = {
        "forge_book_outline": {"title": "集合入门", "chapters": [chapter, {**chapter, "title": "运算"}]},
        "forge_book_chapter_goal_suggest": {"items": [{**chapter, "index": 1}]},
        "forge_book_chapter_compile": {"blocks": [intro, concept]},
        "forge_book_block_rewrite": concept,
        "forge_presentation_deck": {"title": "集合", "slides": [{**slide, "index": i} for i in range(1, 5)]},
        "forge_presentation_refine": {"slide": slide},
        "companion": "合成回答",
    }

    async def capture(_target, *, user_prompt, schema_name="companion", **_kwargs):
        prompts[schema_name] = user_prompt
        return ForgeLLMResult(
            text=json.dumps(responses[schema_name]), generation_mode="llm", provider_name="Test", model="fixture",
        )

    target = ForgeRuntimeTarget(kind="hub", cfg=None, model_id="fixture", reasoning_effort=None, display_label="Test")
    for service in (book_service, ppt_service):
        monkeypatch.setattr(service, "resolve_forge_provider_runtime", lambda *args, **kwargs: target)
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", capture)

    def post(path, payload):
        response = client.post(base + path, json=payload, headers=WRITE)
        assert response.status_code == 200, response.text[:300]
        return response.json()

    empty = {"allow_free_generation": True, "source_ids": [], "conversation_ids": []}
    if kind == "book":
        book = post("/books/outline", empty)
        path = f"/books/{book['id']}"
        post(path + "/outline/suggest-chapters", {"chapters": [{"index": 1, "title": "集合"}]})
        compiled = post(path + "/confirm", {})["chapters"][0]
        chapter_path = f"{path}/chapters/{compiled['id']}"
        post(chapter_path + "/ask", {"selected_text": "集合", "question": "请解释"})
        post(chapter_path + f"/blocks/{compiled['blocks'][0]['id']}/rewrite", {"preset": "simplify"})
        assert len(prompts) == 5
    else:
        deck = post("/presentations", {**empty, "slide_count": 4})
        post(f"/presentations/{deck['id']}/refine", {"instruction": "精简文字", "target_slide_index": 1})
        assert len(prompts) == 2
    assert [key for key, prompt in prompts.items() if "UNSELECTED_" in prompt] == []


@pytest.mark.parametrize("kind", ["report", "html", "presentation", "convert", "theme", "rename"])
def test_forge_late_model_reply_does_not_overwrite_newer_edits(scoped_course, monkeypatch, kind):
    from backend.workspace.forge import content_service, html_service, llm_bridge, ppt_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget

    client, base, _, _ = scoped_course
    nb_id = base.split("/")[4]
    target = ForgeRuntimeTarget(kind="hub", model_id="fixture")
    for module in (content_service, html_service, ppt_service):
        monkeypatch.setattr(module, "resolve_forge_provider_runtime", lambda *a, **kw: target)

    is_deck = kind in {"presentation", "convert", "theme", "rename"}
    route = "presentations" if is_deck else "reports" if kind == "report" else "html-artifacts"
    slides = [{"title": f"合成第{i}页", "index": i, "layout": "content_bullets"} for i in range(1, 5)]
    writing = False
    calls = []

    async def reply(*args, **kwargs):
        calls.append(kind)
        if writing:
            with app.state.workspace.lease() as store, store.transaction(write=True) as conn:
                if kind == "rename":
                    conn.execute("UPDATE forge_presentations SET title = '新标题' WHERE id = ?", (asset_id,))
                elif kind == "theme":
                    ppt_service.update_presentation_theme(conn, nb_id, asset_id, "dark_tech")
                elif is_deck:
                    ppt_service.update_presentation_outline(
                        conn, nb_id, asset_id,
                        ppt_service.PresentationOutlineUpdateRequest(custom_markdown="# 新窗口手改大纲"),
                    )
                elif kind == "html":
                    html_service.restore_interactive_html_version(conn, nb_id, asset_id, 1)
                else:
                    conn.execute("UPDATE forge_assets SET content_markdown = '新窗口手改内容', revision = 2 WHERE id = ?", (asset_id,))
        content = "旧回复" if writing else "第一版"
        if kind == "html":
            content = f"<!DOCTYPE html><html><head><title>隔离</title></head><body><main><h1>{content}</h1><p>这里是用于并发校验的合成内容。</p><button>查看</button></main></body></html>"
        elif is_deck:
            content = json.dumps({"title": content, "slides": slides})
        return ForgeLLMResult(text=content, generation_mode="llm", provider_name="Mock", model="fixture")

    for module in (content_service, html_service, llm_bridge):
        monkeypatch.setattr(module, "call_forge_llm_with_runtime", reply)

    payload = {"allow_free_generation": True, "source_ids": [], "conversation_ids": []}
    if is_deck:
        payload.update(slide_count=4, output_mode="outline_only" if kind in {"convert", "rename"} else "full_deck")
    elif kind == "html":
        payload.update(prompt="练习页面", auto_verify=False)
    created = client.post(f"{base}/{route}", json=payload, headers=WRITE)
    assert created.status_code == 200, created.text[:200]
    asset_id = created.json()["id"]
    path = f"{base}/{route}/{asset_id}"
    writing = True
    action = "convert" if kind in {"convert", "rename"} else "refine"
    request = {"base_revision": 1, "instruction": "精简文字", "regenerate_from_markdown": True}
    response = client.post(f"{path}/{action}", headers=WRITE, json=request)
    assert len(calls) == 2
    latest = client.get(f"{base}/reports").json()[0] if kind == "report" else client.get(path).json()
    assert response.status_code == 409, (
        response.status_code, latest.get("revision"), latest.get("current_revision"), latest.get("theme"),
        latest.get("meta", {}).get("custom_markdown"), latest.get("content_markdown"),
    )
    assert response.json()["detail"]["code"] == "forge_revision_conflict"
    if kind == "rename":
        assert latest["title"] == "新标题"
    elif kind == "theme":
        assert latest["theme"] == "dark_tech"
    elif is_deck:
        assert latest["revision"] == 2 and latest["meta"]["custom_markdown"] == "# 新窗口手改大纲"
    elif kind == "html":
        assert latest["current_revision"] == 2 and "旧回复" not in json.dumps(latest, ensure_ascii=False)
    else:
        assert latest["revision"] == 2 and latest["content_markdown"] == "新窗口手改内容"
        assert client.post(f"{path}/refine", headers=WRITE, json=request).status_code == 409
        assert len(calls) == 2


def test_p1_2_and_p1_3_mock_masking_and_idempotent_submissions(isolated_client) -> None:
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "幂等与防剧透"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])

    # Mock quiz hides answers on create AND list, and rejects /answer before submit
    mock = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes",
        json={
            "mode": "mock",
            "source_ids": [src_id],
            "counts": {"single_choice": 1, "multiple_choice": 0, "true_false": 0, "fill_blank": 0},
        },
        headers=WRITE,
    ).json()
    assert mock["questions"][0]["answer"] is None
    listed = client.get(f"/api/v1/notebooks/{nb['id']}/forge/quizzes").json()
    assert listed[0]["questions"][0]["answer"] is None

    blocked = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{mock['id']}/answer",
        json={"question_index": 0, "user_answer": "A"},
        headers=WRITE,
    )
    assert blocked.status_code == 409

    # Submit wrong answer TWICE -> attempts and wrong_count MUST remain 1 (idempotent)
    s1 = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{mock['id']}/submit",
        json={"answers": {"0": "D"}},
        headers=WRITE,
    ).json()
    s2 = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{mock['id']}/submit",
        json={"answers": {"0": "D"}},
        headers=WRITE,
    ).json()
    assert s1["status"] == "completed"
    assert s1["questions"][0]["answer"] == "A"
    assert s2["score"] == s1["score"]

    mistakes = client.get(f"/api/v1/notebooks/{nb['id']}/forge/mistakes").json()
    assert len(mistakes) == 1
    assert mistakes[0]["wrong_count"] == 1

    # Mistake retry: submitting the same correct answer TWICE only increments retry_correct_count ONCE
    retry = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes",
        json={"mode": "mistake_retry"},
        headers=WRITE,
    ).json()
    r1 = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{retry['id']}/answer",
        json={"question_index": 0, "user_answer": "A"},
        headers=WRITE,
    ).json()
    r2 = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{retry['id']}/answer",
        json={"question_index": 0, "user_answer": "A"},
        headers=WRITE,
    ).json()
    assert r1["retry_correct_count"] == 1
    assert r2["retry_correct_count"] == 1
    mistakes_after = client.get(f"/api/v1/notebooks/{nb['id']}/forge/mistakes").json()
    assert mistakes_after[0]["retry_correct_count"] == 1


def test_p2_3_daily_new_flashcard_limit_enforced_across_reviews(isolated_client) -> None:
    client, _ = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "闪卡上限验证"}, headers=WRITE).json()
    # Set daily new limit to 5
    upd = client.put(
        "/api/v1/settings/learning",
        json={"flashcard_daily_new_limit": 5},
        headers=WRITE,
    )
    assert upd.status_code == 200
    for i in range(6):
        client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/flashcards",
            json={"card_type": "qa", "front": f"Q{i}", "back": f"A{i}"},
            headers=WRITE,
        )
    deck1 = client.get(f"/api/v1/notebooks/{nb['id']}/forge/flashcards").json()
    assert deck1["due_count"] == 5

    # Review 1 new card with Good -> remaining daily new quota drops to 4, does NOT refill 6th card today!
    first_id = deck1["due_queue"][0]["id"]
    client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/flashcards/{first_id}/review",
        json={"rating": 3},
        headers=WRITE,
    )
    deck2 = client.get(f"/api/v1/notebooks/{nb['id']}/forge/flashcards").json()
    assert deck2["due_count"] == 4
    summary = client.get(f"/api/v1/notebooks/{nb['id']}/forge/summary").json()
    assert summary["due_flashcards"] == 4


def test_p2_6_and_p2_7_refine_max_length_cross_course_refs_and_archived(isolated_client) -> None:
    client, ws = isolated_client
    nb1 = client.post("/api/v1/notebooks", json={"title": "课程A"}, headers=WRITE).json()
    nb2 = client.post("/api/v1/notebooks", json={"title": "课程B"}, headers=WRITE).json()
    src1 = _seed_source(ws, nb1["id"])

    # P2-6: 2000-char extra_prompt + offline refine must NOT return 500
    long_prompt = "考" * 2000
    paper = client.post(
        f"/api/v1/notebooks/{nb1['id']}/forge/exams",
        json={"source_ids": [src1], "extra_prompt": long_prompt},
        headers=WRITE,
    )
    assert paper.status_code == 200
    ref = client.post(
        f"/api/v1/notebooks/{nb1['id']}/forge/exams/{paper.json()['id']}/refine",
        json={"instruction": "改为教师解析版", "answer_mode": "teacher_annotated"},
        headers=WRITE,
    )
    assert ref.status_code == 200
    assert ref.json()["revision"] == 2

    # P2-7: Cross-course source_id rejected on flashcard and bookmark creation
    fc_bad = client.post(
        f"/api/v1/notebooks/{nb2['id']}/forge/flashcards",
        json={"card_type": "qa", "front": "Q", "back": "A", "source_id": src1},
        headers=WRITE,
    )
    assert fc_bad.status_code == 404
    bm_bad = client.post(
        f"/api/v1/notebooks/{nb2['id']}/forge/bookmarks",
        json={"title": "T", "excerpt": "E", "source_id": src1},
        headers=WRITE,
    )
    assert bm_bad.status_code == 404

    # P2-7: Archived notebook rejected on Forge summary & generation
    arch = client.patch(
        f"/api/v1/notebooks/{nb1['id']}",
        json={"archived": True},
        headers=WRITE,
    )
    assert arch.status_code == 200
    assert client.get(f"/api/v1/notebooks/{nb1['id']}/forge/summary").status_code == 404
    assert (
        client.post(
            f"/api/v1/notebooks/{nb1['id']}/forge/reports",
            json={"preset": "core_keypoints"},
            headers=WRITE,
        ).status_code
        == 404
    )
