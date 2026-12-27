"""A rejected quiz checkpoint needs positive verification before publication."""

import asyncio
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace.common import WorkspaceError
from backend.workspace.forge import llm_bridge, quiz_service
from backend.workspace.forge.jobs import ForgeJobManager
from backend.workspace.forge.models import ForgeJobCreateRequest

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}
QUESTION = dict(type="single_choice", stem="三个苹果加两个苹果等于几个？",
                options=["A. 三", "B. 四", "C. 五", "D. 六"], answer="B", explanation="应为五个。")
SOLVED = {"solved": [{"question_number": 1, "blind_answer": "C"}]}
REPAIR = {"repaired": [{"question_number": 1, "answer": "C"}]}


@pytest.fixture()
def responses(monkeypatch):
    install_forge_llm_stub(monkeypatch)
    queue = []

    async def call(target, *, schema_name, **kwargs):
        if schema_name == "forge_interactive_quiz" and "本套已收录 1 题" in kwargs["user_prompt"]:
            return llm_bridge.ForgeLLMResult(text='{"questions": []}', generation_mode="llm",
                                             provider_name="Stub", model=target.model_id)
        if not queue:
            pytest.fail(f"Unexpected {schema_name} request")
        result = queue.pop(0)
        if isinstance(result, asyncio.Event):
            result.set()
            await asyncio.Future()  # The job must cancel this call.
        if isinstance(result, Exception):
            raise result
        expected = {"forge_interactive_quiz": "questions", "forge_l3_quiz_blind_solve": "solved",
                    "forge_l2_sandbox_scripts": "checks", "forge_quiz_local_repair": "repaired"}
        if expected.get(schema_name) not in result:
            pytest.fail(f"Unexpected {schema_name} request for {result}")
        return llm_bridge.ForgeLLMResult(text=json.dumps(result), generation_mode="llm",
                                         provider_name="Stub", model=target.model_id)

    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", call)
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", call)
    return queue


def _request(client, **kwargs):
    assert Path(app.state.workspace.settings()["path"]).resolve() == Path(os.environ["EXAMNOTEBOOK_DATA_DIR"]).resolve()
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "审题重试"}).json()["id"]
    return f"/api/v1/notebooks/{nb}/forge/quizzes", dict(
        quality_mode="deep", allow_free_generation=True, counts={"single_choice": 1},
        blueprint={"title": "加法", "target_kind": "quiz"}, **kwargs,
    )


def _reject(client, path, payload):
    response = client.post(path, headers=WRITE, json=payload)
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "forge_verification_conflict"
    assert client.get(path).json() == []
    with app.state.workspace.lease() as store, store.transaction() as conn:
        for table in ("forge_quiz_sessions", "forge_quiz_attempts", "forge_mistakes"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("mode,count_mode", [("instant", "fixed"), ("instant", "auto"), ("mock", "auto")])
def test_rejected_answer_survives_restart_and_incomplete_retry(responses, mode, count_mode):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client, mode=mode, count_mode=count_mode)
        responses.extend([{"questions": [QUESTION]}, SOLVED, {"repaired": []}])
        _reject(client, path, payload)
        assert not responses

    with TestClient(app, base_url=WRITE["Origin"]) as client:
        for result in ({"solved": []}, RuntimeError("truncated"), {"solved": [{"question_number": 1}]}):
            responses.append(result)
            _reject(client, path, payload)
            assert not responses
        responses.extend([SOLVED, REPAIR, {"solved": []}])
        _reject(client, path, payload)
        responses.extend([SOLVED, REPAIR, SOLVED])
        session = client.post(path, headers=WRITE, json=payload)
        assert session.status_code == 200, session.text
        assert not responses
        with app.state.workspace.lease() as store, store.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM forge_quiz_checkpoints").fetchone()[0] == 0
            row = conn.execute("SELECT questions_json FROM forge_quiz_sessions").fetchone()
            assert json.loads(row[0])[0]["answer"] == "C"
        if mode == "instant":
            graded = client.post(f"{path}/{session.json()['id']}/answer", headers=WRITE,
                                 json={"question_index": 0, "user_answer": "C"})
            assert graded.json()["is_correct"] is True


def test_repair_interruption_does_not_forget_critic(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        responses.extend([{"questions": [QUESTION]}, SOLVED, WorkspaceError(502, "interrupted", "中断")])
        assert client.post(path, headers=WRITE, json=payload).json()["detail"]["code"] == "interrupted"
        responses.append({"solved": []})
        _reject(client, path, payload)


def test_first_missing_review_is_not_a_conflict(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        responses.extend([{"questions": [dict(QUESTION, answer="C")]}, {"solved": []}])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert not responses


def test_conflict_is_scoped_to_one_course_and_positive_recheck_can_clear_it(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        first, payload = _request(client)
        second, other = _request(client)
        correct = dict(QUESTION, answer="C")
        disagreement = {"solved": [{"question_number": 1, "blind_answer": "B"}]}
        responses.extend([{"questions": [correct]}, disagreement, {"repaired": []}])
        _reject(client, first, payload)
        responses.extend([{"questions": [correct]}, {"solved": []}])
        assert client.post(second, headers=WRITE, json=other).status_code == 200
        responses.append({"solved": []})
        assert client.post(first, headers=WRITE, json=payload).status_code == 502
        assert client.get(first).json() == []
        responses.append(SOLVED)
        assert client.post(first, headers=WRITE, json=payload).status_code == 200
        assert not responses


def test_retry_must_recheck_the_rejected_item_not_its_neighbor(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["counts"] = {"single_choice": 2}
        other = dict(QUESTION, stem="两个苹果再加两个有几个？", explanation="四个。")
        responses.extend([{"questions": [QUESTION, other]}, SOLVED, {"repaired": []}])
        _reject(client, path, payload)
        responses.append({"solved": [{"question_number": 2, "blind_answer": "B"}]})
        _reject(client, path, payload)
        assert not responses


def test_sql_conflict_survives_missing_check_despite_blind_agreement(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        question = dict(QUESTION, stem="SQL 中 SELECT 3+2 FROM t 对每一行返回几？")
        check = dict(kind="sql", question_number=1, code="SELECT 3+2;", expected_rows_json="[[4]]")
        agree = {"solved": [{"question_number": 1, "blind_answer": "B"}]}
        responses.extend([{"questions": [question]}, {"checks": [check]}, agree, {"repaired": []}])
        _reject(client, path, payload)
        responses.extend([{"checks": []}, agree])
        _reject(client, path, payload)
        responses.extend([{"checks": [check]}, SOLVED, REPAIR,
                          {"checks": [dict(check, expected_rows_json="[[5]]")]}, SOLVED])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["questions"][0]["answer"] == "C"
        assert not responses


def test_unmarked_legacy_complete_checkpoint_is_regenerated(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        responses.extend([{"questions": [QUESTION]}, SOLVED, {"repaired": []}])
        _reject(client, path, payload)
        with app.state.workspace.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE forge_quiz_checkpoints SET questions_json = ?",
                         (json.dumps([dict(QUESTION, index=0)]),))
        responses.extend([{"questions": [dict(QUESTION, answer="C")]}, SOLVED])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["questions"][0]["answer"] == "C"
        assert not responses


@pytest.mark.parametrize("conflict", [False, True])
def test_job_cancel_retry_distinguishes_missing_review_from_rejected_key(responses, conflict):
    async def run(ws, nb, payload):
        jobs = ForgeJobManager()
        paused = asyncio.Event()
        responses.append({"questions": [QUESTION if conflict else dict(QUESTION, answer="C")]})
        if conflict:
            responses.append(SOLVED)
        responses.append(paused)
        try:
            job = jobs.start_job(ws, nb, ForgeJobCreateRequest(kind="quiz", payload=payload))
            task = jobs._tasks[job.id]
            await asyncio.wait_for(paused.wait(), timeout=5)
            assert jobs.cancel_job(nb, job.id).state == "cancelled"
            with pytest.raises(asyncio.CancelledError):
                await task
            responses.append({"solved": []})
            retry = jobs.retry_job(ws, nb, job.id)
            await asyncio.wait_for(jobs._tasks[retry.id], timeout=5)
            result = jobs.get_job(nb, retry.id)
            assert result.state == ("failed" if conflict else "completed")
            assert bool(result.result_id) == (not conflict)
            assert not responses
        finally:
            await jobs.aclose()

    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        asyncio.run(run(app.state.workspace, path.split("/")[-3], payload))
        assert len(client.get(path).json()) == (0 if conflict else 1)
