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
from backend.workspace.forge import llm_bridge, quiz_service, verifier_service
from backend.workspace.forge.jobs import ForgeJobManager
from backend.workspace.forge.models import ForgeJobCreateRequest

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}
QUESTION = dict(type="single_choice", stem="三个苹果加两个苹果等于几个？",
                options=["A. 三", "B. 四", "C. 五", "D. 六"], answer="B", explanation="应为五个。")
SOLVED = {"solved": [{"question_number": 1, "blind_answer": "C"}]}
REPAIR = {"repaired": [{"question_number": 1, "answer": "C"}]}
OUTPUT = dict(QUESTION, stem="Python 计算题，执行 print(8 + 3) 时会输出哪个整数？",
              options=["A. 10", "B. 11", "C. 12", "D. 13"], answer="A",
              knowledge_point="整数输出", explanation="输出为 10。")
FIX_OUTPUT = {"repaired": [{"question_number": 1, "answer": "B", "explanation": "输出为 11。"}]}


def _check(code, number=1, kind="python"):
    return {"checks": [dict(kind=kind, question_number=number, code=code, claim_summary="输出为 10")]}


def _computed(expr, stem=OUTPUT["stem"], *, kind="python", setup=""):
    return _check(f"{setup}__VERIFY_RESULT__['stem'] = {stem!r}\n__VERIFY_RESULT__['computed'] = {expr}",
                  kind=kind)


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


@pytest.mark.parametrize("retry_sql", ["SELECT 3+2;", "select 3 + 2;"])
def test_sql_conflict_survives_missing_check_despite_blind_agreement(responses, retry_sql):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        question = dict(QUESTION, stem="SQL 中 SELECT 3+2 FROM t 对每一行返回几？")
        check = dict(kind="sql", question_number=1, code="SELECT 3+2;", expected_rows_json="[[4]]")
        agree = {"solved": [{"question_number": 1, "blind_answer": "B"}]}
        responses.extend([{"questions": [question]}, {"checks": [check]}, agree, {"repaired": []}])
        _reject(client, path, payload)
        responses.extend([{"checks": []}, agree])
        _reject(client, path, payload)
        # A different query returning the old value, or a correct computation
        # compared with a new claim, must not clear the unchanged wrong key.
        for replacement in (dict(check, code="SELECT 2+2;"), dict(check, expected_rows_json="[[5]]")):
            responses.extend([{"checks": [replacement]}, agree])
            _reject(client, path, payload)
        responses.extend([{"checks": [check]}, SOLVED, REPAIR,
                          {"checks": [dict(check, code=retry_sql, expected_rows_json="[[5]]")]}, SOLVED])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["questions"][0]["answer"] == "C"
        assert not responses


def test_sql_recheck_must_preserve_spaces_in_string_literals(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        question = dict(OUTPUT, stem="SQL 计算题，SELECT length('abc  defghi') FROM (SELECT 1) 的结果是多少？")
        check = dict(kind="sql", question_number=1, code="SELECT length('abc  defghi') FROM (SELECT 1);",
                     expected_rows_json="[[10]]")
        responses.extend([{"questions": [question]}, {"checks": [check]}, {"repaired": []}])
        _reject(client, path, payload)
        responses.append({"checks": [dict(check, code="SELECT length('abc defghi') FROM (SELECT 1);")]})
        _reject(client, path, payload)
        assert not responses


@pytest.mark.parametrize("retry", [
    "print(8 + 3)", "pass", "assert True", "assert 6+4 == 10",
    "assert 8+3 == 11", "if False: assert 8+3 == 10",
])
def test_successful_script_without_answer_evidence_cannot_release_rejected_quiz(responses, retry):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [OUTPUT]}, _check("assert 8+3 == 10"), {"repaired": []}])
        _reject(client, path, payload)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        for code in (retry, "print(11)"):
            responses.append(_check(code))
            _reject(client, path, payload)
        assert not responses


@pytest.mark.parametrize("kind", ["python", "math"])
def test_recheck_must_match_current_answer_and_subject_after_repair(responses, kind):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload.update(quality_mode="standard", counts={"single_choice": 2})
        other = dict(OUTPUT, stem="Python 计算题，执行 print(6 + 4) 时会输出哪个整数？")
        failed = _check("assert 8+3 == 10", kind=kind)
        responses.extend([{"questions": [OUTPUT, other]}, failed, FIX_OUTPUT, _check("pass", kind=kind)])
        _reject(client, path, payload)
        for number in (2, 1):
            responses.append(_check("assert 6+4 == 10", number, kind))
            _reject(client, path, payload)
        responses.extend([failed, FIX_OUTPUT, _check("assert 8+3 == 11", kind=kind)])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert [q["answer"] for q in result.json()["questions"]] == ["B", "A"]
        assert not responses


def test_blind_python_recalculation_checks_stem_expression_and_displayed_value(responses, monkeypatch):
    original = llm_bridge.call_forge_llm_with_runtime
    prompts = []

    async def capture(*args, **kwargs):
        if kwargs["schema_name"] == "forge_l2_sandbox_scripts":
            prompts.append(kwargs["user_prompt"])
        return await original(*args, **kwargs)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", capture)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [OUTPUT]}, _check("assert 8+3 == 10"), {"repaired": []}])
        _reject(client, path, payload)
        for invalid in (_computed("8+3", "另一道题"), _computed("6+4"), _computed("10")):
            responses.append(invalid)
            _reject(client, path, payload)
        responses.extend([_computed("8 + 3"), FIX_OUTPUT, _computed("8 + 3")])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["questions"][0]["answer"] == "B"
        assert '"answer"' in prompts[0]
        assert all('"answer"' not in p and '"explanation"' not in p for p in prompts[1:])
        assert not responses


def test_normal_python_quiz_still_publishes_without_prior_conflict(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [dict(OUTPUT, answer="B", explanation="输出 11。")]},
                          _check("assert 8+3 == 11")])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["config"]["verification_summary"]["passed"] is True
        assert not responses


@pytest.mark.parametrize("kind", ["python", "math"])
def test_variable_assertion_cannot_be_cleared_by_neighbor_calculation(responses, kind):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload.update(quality_mode="standard", counts={"single_choice": 2})
        other = dict(OUTPUT, stem="Python 计算题，执行 print(6 + 4) 时会输出哪个整数？")
        failed = _check("total = 8+3\nassert total == 10", kind=kind)
        failed["checks"].extend(_check("assert 6+4 == 10", 2, kind)["checks"])
        responses.extend([{"questions": [OUTPUT, other]}, failed, {"repaired": []}])
        _reject(client, path, payload)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        for invalid in (_computed("6+4", kind=kind), _computed("total", setup="total=6+4\n", kind=kind),
                        _check("assert 6+4 == 10", kind=kind), _computed("10", kind=kind),
                        _check("print(8+3)", kind=kind)):
            responses.append(invalid)
            _reject(client, path, payload)
        responses.extend([_computed("8+3", kind=kind), FIX_OUTPUT,
                          _computed("answer", setup="answer = (8 + 3)\n", kind=kind)])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert [q["answer"] for q in result.json()["questions"]] == ["B", "A"]
        assert not responses


@pytest.mark.parametrize("source", ["complex", "legacy", "ambiguous", "unrecognized_result"])
def test_missing_calculation_cannot_be_supplied_by_a_later_retry(responses, source):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        checks = _check("x=8+3\ny=x\nassert y == 10" if source == "complex" else "assert 8+3 == 10")
        if source == "ambiguous":
            checks["checks"] = _check("assert 6+4 == 11")["checks"] + checks["checks"]
        responses.extend([{"questions": [OUTPUT]}, checks, {"repaired": []}])
        _reject(client, path, payload)
        if source == "unrecognized_result":
            responses.append(_computed("sum([8, 3])"))
            _reject(client, path, payload)
        if source == "legacy":
            with app.state.workspace.lease() as store, store.transaction(write=True) as conn:
                saved = json.loads(conn.execute("SELECT questions_json FROM forge_quiz_checkpoints").fetchone()[0])
                del saved["failed_calculations"]
                conn.execute("UPDATE forge_quiz_checkpoints SET questions_json = ?", (json.dumps(saved),))
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        responses.append(_computed("6+4"))
        _reject(client, path, payload)
        responses.extend([_check("assert 6+4 == 11"), {"repaired": []}])
        _reject(client, path, payload)
        responses.append(_computed("6+4"))
        _reject(client, path, payload)
        assert not responses


def _calculation_cases(kind):
    if kind == "sql":
        question = dict(OUTPUT, stem="SQL 计算题，SELECT 22 / 2 FROM (SELECT 1) 的唯一值是多少？")

        def query(expr, value):
            return {"checks": [dict(kind=kind, question_number=1, code=f"SELECT {expr} FROM (SELECT 1);",
                                    expected_rows_json=json.dumps([[value]]))]}

        return question, query("20 / 2", 11), query("22 / 2", 10), query("20 / 2", 10), query("22/2", 11)
    question = OUTPUT if kind == "python" else dict(OUTPUT, stem="计算题，求 19 减去 8 的差。")
    other, original = ("6+4", "8+3") if kind == "python" else ("20-10", "19-8")
    return (question, _check(f"assert {other} == 11", kind=kind),
            _check(f"total={original}\nassert total == 10", kind=kind),
            _computed(other, question["stem"], kind=kind), _computed(original, question["stem"], kind=kind))


@pytest.mark.parametrize("kind", ["python", "math", "sql"])
@pytest.mark.parametrize("grouped,reverse", [(False, False), (False, True), (True, False), (True, True)])
def test_distinct_failures_stay_ambiguous_across_rounds_and_restarts(responses, kind, grouped, reverse):
    question, neighbor, original, old_value, correct = _calculation_cases(kind)
    first, second = (original, neighbor) if reverse else (neighbor, original)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        initial = {"checks": first["checks"] + second["checks"]} if grouped else first
        responses.extend([{"questions": [question]}, initial, {"repaired": []}])
        _reject(client, path, payload)
        if not grouped:
            responses.extend([second, {"repaired": []}])
            _reject(client, path, payload)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        responses.append(old_value)
        _reject(client, path, payload)
        # Neither the last failure nor a later duplicate can restore a unique basis.
        responses.extend([original, FIX_OUTPUT])
        _reject(client, path, payload)
        responses.append(correct)
        _reject(client, path, payload)
        responses.append(old_value)
        _reject(client, path, payload)
        assert not responses


@pytest.mark.parametrize("kind,assertion", [
    ("python", False), ("math", False), ("sql", False), ("python", True), ("math", True),
])
@pytest.mark.parametrize("grouped,reverse", [(False, False), (False, True), (True, False), (True, True)])
def test_verified_result_contradicting_the_key_cannot_be_forgotten(responses, kind, assertion, grouped, reverse):
    question, neighbor, _, old_value, correct = _calculation_cases(kind)
    if assertion:
        expr = "8+3" if kind == "python" else "19-8"
        correct = _check(f"assert {expr} == 11", kind=kind)
    first, second = (correct, neighbor) if reverse else (neighbor, correct)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        initial = {"checks": first["checks"] + second["checks"]} if grouped else first
        responses.extend([{"questions": [question]}, initial, {"repaired": []}])
        _reject(client, path, payload)
        if not grouped:
            responses.append(second)
            if reverse:
                responses.append({"repaired": []})
            _reject(client, path, payload)
        with app.state.workspace.lease() as store, store.transaction() as conn:
            saved = json.loads(conn.execute("SELECT questions_json FROM forge_quiz_checkpoints").fetchone()[0])
            assert saved["required_checks"] == [[1, kind]]
            assert saved["failed_calculations"] == []
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        responses.append(old_value)
        _reject(client, path, payload)
        assert not responses


@pytest.mark.parametrize("kind", ["python", "math", "sql"])
def test_successful_intermediate_and_other_question_do_not_poison_correction(responses, kind):
    question, _, original, _, correct = _calculation_cases(kind)
    other = dict(OUTPUT, stem={
        "python": "Python 执行 print(6 + 4) 的输出是多少？",
        "math": "计算题，求 6+4 的值。",
        "sql": "SQL 计算题，SELECT 6+4 FROM (SELECT 1) 的唯一值是多少？",
    }[kind])
    intermediate = (dict(kind="sql", question_number=1, code="SELECT 1+1;", expected_rows_json="[[2]]")
                    if kind == "sql" else _check("assert 1+1 == 2", kind=kind)["checks"][0])
    unrelated = (dict(kind="sql", question_number=2, code="SELECT 6+4 FROM (SELECT 1);", expected_rows_json="[[10]]")
                 if kind == "sql" else _check("assert 6+4 == 10", 2, kind)["checks"][0])
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload.update(quality_mode="standard", counts={"single_choice": 2})
        responses.extend([{"questions": [question, other]},
                          {"checks": [*original["checks"], intermediate, unrelated]}, FIX_OUTPUT,
                          {"checks": [intermediate, unrelated, *correct["checks"]]}])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert [q["answer"] for q in result.json()["questions"]] == ["B", "A"]
        assert not responses


@pytest.mark.parametrize("kind", ["python", "math", "sql"])
def test_duplicate_failure_is_one_basis_and_allows_verified_correction(responses, kind):
    question, _, original, _, correct = _calculation_cases(kind)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [question]}, {"checks": original["checks"] * 2}, {"repaired": []}])
        _reject(client, path, payload)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        responses.extend([original, FIX_OUTPUT, correct])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["questions"][0]["answer"] == "B"
        assert not responses


def test_second_failure_persists_before_repair_is_interrupted(responses):
    question, neighbor, original, old_value, _ = _calculation_cases("python")
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [question]}, neighbor, {"repaired": []}])
        _reject(client, path, payload)
        responses.extend([original, WorkspaceError(502, "interrupted", "中断")])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.json()["detail"]["code"] == "interrupted"
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        responses.append(old_value)
        _reject(client, path, payload)
        assert not responses


@pytest.mark.parametrize("version", [None, 1, 2])
def test_legacy_first_only_digest_is_not_a_complete_history(responses, version):
    question, neighbor, _, old_value, correct = _calculation_cases("python")
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [question]}, neighbor, {"repaired": []}])
        _reject(client, path, payload)
        with app.state.workspace.lease() as store, store.transaction(write=True) as conn:
            saved = json.loads(conn.execute("SELECT questions_json FROM forge_quiz_checkpoints").fetchone()[0])
            legacy = {k: saved[k] for k in ("questions", "required_checks", "failed_calculations")}
            if version is not None:
                legacy["calculation_history_version"] = version
            # Reproduce an older checkpoint which trusted a neighbor's expression.
            from backend.workspace.forge.verifier_service import _quiz_calculation
            legacy["failed_calculations"] = [[1, "python", _quiz_calculation("assert 6+4 == 11")[0]]]
            conn.execute("UPDATE forge_quiz_checkpoints SET questions_json = ?", (json.dumps(legacy),))
        responses.append(old_value)
        _reject(client, path, payload)
        # A fresh generation must not inherit the old question's obligations.
        responses.extend([{"questions": [dict(question, answer="B")]}, correct])
        result = client.post(path, headers=WRITE, json=dict(payload, title="全新测验"))
        assert result.status_code == 200, result.text
        assert not responses


@pytest.mark.parametrize("kind", ["python", "math"])
@pytest.mark.parametrize("reverse,split", [(False, False), (True, False), (False, True), (True, True)])
def test_unrecognized_computed_contradiction_cannot_be_lost(responses, kind, reverse, split):
    q = OUTPUT if kind == "python" else dict(OUTPUT, stem="计算题，求 8 + 3 的值。")
    neighbor = _check("assert 6+4 == 11", kind=kind)
    alias = _computed("result", q["stem"], kind=kind, setup="s=8+3\nresult=s\n")
    first, second = (alias, neighbor) if reverse else (neighbor, alias)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.append({"questions": [q]})
        for batch in ([first, second] if split else [{"checks": first["checks"] + second["checks"]}]):
            responses.append(batch)
            if neighbor["checks"][0] in batch["checks"]:
                responses.append({"repaired": []})
            _reject(client, path, payload)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        responses.append(_computed("6+4", q["stem"], kind=kind))
        _reject(client, path, payload)
        assert not responses


def _two_steps(kind):
    q = dict(OUTPUT, answer="B", explanation="完整结果是 11。", stem={
        "python": "Python 计算题，执行 print((6+4)+1) 输出多少？",
        "math": "计算题，求 (6+4)+1 的结果。",
        "sql": "SQL 计算题，执行 SELECT (6+4)+1 返回什么值？",
    }[kind])

    def run(expr, claim):
        if kind == "sql":
            return dict(kind=kind, question_number=1, code=f"SELECT {expr};", expected_rows_json=json.dumps([[claim]]))
        return _check(f"assert {expr} == {claim}", kind=kind)["checks"][0]

    return q, run("6+4", 10), run("(6+4)+1", 11), run("6+4", 11), run("(6+4)+1", 10)


@pytest.mark.parametrize("kind", ["python", "math", "sql"])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("repair", [True, False])
def test_intermediate_distractor_cannot_override_complete_result(responses, kind, reverse, repair):
    q, step, final, _, fail = _two_steps(kind)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        payload["blueprint"]["items"] = [{"number": 1, "knowledge_point": "两步加法", "verify_kind": kind}]
        responses.append({"questions": [dict(q, answer="A") if repair else q]})
        if repair:
            responses.extend([{"checks": [fail]}, FIX_OUTPUT])
        responses.append({"checks": [final, step] if reverse else [step, final]})
        if not repair:
            responses.append({"repaired": []})
        response = client.post(path, headers=WRITE, json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["questions"][0]["answer"] == "B"
        assert response.json()["config"]["verification_summary"]["passed"]
        assert responses == ([] if repair else [{"repaired": []}])


@pytest.mark.parametrize("kind", ["python", "math", "sql"])
def test_intermediate_failure_cannot_authorize_wrong_repair(responses, kind):
    q, step, _, trigger, _ = _two_steps(kind)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        payload["blueprint"]["items"] = [{"number": 1, "knowledge_point": "两步加法", "verify_kind": kind}]
        responses.extend([{"questions": [q]}, {"checks": [trigger]}, {"repaired": []}])
        _reject(client, path, payload)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        wrong = {"repaired": [{"question_number": 1, "answer": "A", "explanation": "输出为 10。"}]}
        responses.extend([{"checks": [trigger]}, wrong, {"checks": [step]}])
        _reject(client, path, payload)
        assert responses == [{"checks": [step]}]  # The wrong proposal was never adopted.


@pytest.mark.parametrize("change", [
    {"stem": "Python 计算题，先求 8+3，再求结果加一，输出多少？"},
    {"options": ["A. 10", "B. 11", "C. 11.0", "D. 13"]},
])
def test_uncertain_goal_or_nonunique_option_cannot_authorize_repair(responses, change, monkeypatch):
    q = dict(OUTPUT, **change)
    runs = []
    original = verifier_service.run_python_sandbox

    def observe(code, **kwargs):
        runs.append(code)
        return original(code, **kwargs)

    monkeypatch.setattr(verifier_service, "run_python_sandbox", observe)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [q]}, _check("assert 8+3 == 10"), FIX_OUTPUT,
                          _computed("8+3", q["stem"])])
        _reject(client, path, payload)
        if "stem" in change:
            assert runs == []
            assert responses == [FIX_OUTPUT, _computed("8+3", q["stem"])]
        else:
            assert responses == [_computed("8+3", q["stem"])]


@pytest.mark.parametrize("mode,count_mode", [
    ("instant", "fixed"), ("mock", "fixed"), ("instant", "auto"), ("mock", "auto"),
])
def test_required_check_missing_before_publication_is_retryable(responses, mode, count_mode):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client, mode=mode, count_mode=count_mode)
        payload["quality_mode"] = "standard"
        batch = {"questions": [dict(OUTPUT, answer="B")]}
        responses.extend([batch, {"checks": []}])
        _reject(client, path, payload)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        if (mode, count_mode) == ("mock", "fixed"):
            responses.append(batch)
        responses.append(_check("assert 8+3 == 11"))
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["config"]["verification_summary"]["passed"]
        assert not responses


@pytest.mark.parametrize("code", ["pass", "assert 6+4 == 10", "print(11)", "x =", "1/0", ""])
def test_required_check_needs_full_result_not_just_execution(responses, code):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [dict(OUTPUT, answer="B")]}, _check(code)])
        _reject(client, path, payload)
        assert not responses


@pytest.mark.parametrize("neighbor", [False, True])
def test_filtered_method_cannot_borrow_permission_or_coverage(responses, monkeypatch, neighbor):
    q = dict(OUTPUT, stem="Python 计算题，先求 8+3，再求结果加一，输出多少？")
    runs = []
    original = verifier_service.run_python_sandbox

    def observe(code, **kwargs):
        runs.append(code)
        return original(code, **kwargs)

    monkeypatch.setattr(verifier_service, "run_python_sandbox", observe)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        items = [q, dict(OUTPUT, answer="B")] if neighbor else [q]
        payload.update(quality_mode="standard", counts={"single_choice": len(items)})
        script = _check("assert 8+3 == 10")
        if neighbor:
            script["checks"] += _check("assert 8+3 == 11", 2)["checks"]
        responses.extend([{"questions": items}, script, {"repaired": []}])
        _reject(client, path, payload)
        assert "assert 8+3 == 10" not in runs
        assert responses == [{"repaired": []}]
        if not neighbor:
            assert not runs
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        responses.clear()
        responses.append({"checks": []})
        _reject(client, path, payload)
        assert not responses


def test_explicit_method_does_not_authorize_partial_answer(responses):
    q = dict(OUTPUT, stem="Python 计算题，先求 8+3，再求结果加一，输出多少？")
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        payload["blueprint"]["items"] = [{"number": 1, "knowledge_point": "求和", "verify_kind": "python"}]
        responses.extend([{"questions": [q]}, _check("assert 8+3 == 10"), FIX_OUTPUT])
        _reject(client, path, payload)
        assert not responses


@pytest.mark.parametrize("query", ["SELECT 11;", "SELECT 22/2;", "SELECT 22/2 FROM (SELECT 2);"])
def test_same_sql_value_without_same_projection_and_source_is_not_proof(responses, query):
    q, _, fail, _, correct = _calculation_cases("sql")
    wrong_source = dict(correct["checks"][0], code=query)
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [q]}, fail, FIX_OUTPUT, {"checks": [wrong_source]}])
        _reject(client, path, payload)
        responses.extend([fail, FIX_OUTPUT, correct])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["questions"][0]["answer"] == "B"
        assert not responses


@pytest.mark.parametrize("scenario", ["math", "sql", "missing", "both", "conflict", "reopen"])
def test_sql_correction_does_not_grant_sql_to_arithmetic_neighbor(responses, monkeypatch, scenario):
    q, _, fail, _, correct = _calculation_cases("sql")
    neighbor = dict(OUTPUT, stem="计算题，求 6+4 的值。")
    step = dict(kind="sql", question_number=1, code="SELECT 1+1;", expected_rows_json="[[2]]")
    denied = dict(kind="sql", question_number=2, code="SELECT 6+4;", expected_rows_json="[[10]]")
    allowed = _check("assert 6+4 == 10", 2, "math")["checks"][0]

    seen = []
    original = verifier_service.run_sql_memory_sandbox

    def observe(sql, **kwargs):
        seen.append(sql)
        return original(sql, **kwargs)

    monkeypatch.setattr(verifier_service, "run_sql_memory_sandbox", observe)

    def attempt(client, *checks, after_repair=None, publish=False):
        second = checks if after_repair is None else after_repair
        responses.extend([{"checks": [*fail["checks"], step, *checks]}, FIX_OUTPUT,
                          {"checks": [step, *second, *correct["checks"]]}])
        if publish:
            result = client.post(path, headers=WRITE, json=payload)
            assert result.status_code == 200, result.text
            assert [item["answer"] for item in result.json()["questions"]] == ["B", "A"]
        else:
            _reject(client, path, payload)
        assert "SELECT 6+4;" not in seen
        assert "SELECT 22/2 FROM (SELECT 1);" in seen
        assert not responses

    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload.update(quality_mode="standard", counts={"single_choice": 2})
        responses.append({"questions": [q, neighbor]})
        if scenario == "reopen":
            # A repair pass in the original request cannot hide a denied proposal.
            attempt(client, denied, after_repair=[allowed])
        elif scenario != "math":
            attempt(client, denied)
        if scenario == "missing":
            attempt(client)  # Only question 1 has evidence.
        if scenario == "both":
            attempt(client, allowed, denied)
        elif scenario == "conflict":
            attempt(client, dict(allowed, code="assert 7+3 == 11"))
            attempt(client, allowed)
        elif scenario != "reopen":
            attempt(client, allowed, publish=True)
    if scenario == "reopen":
        with TestClient(app, base_url=WRITE["Origin"]) as client:
            attempt(client, allowed, publish=True)


@pytest.mark.parametrize("stem,kind,code,valid", [
    ("计算题，求 (6+4)+1 的值？", "math", "assert (6+4)+1 == 11", True),
    ("计算题，求 (6+4)*1 的值？", "math", "assert (6+4)+1 == 11", False),
    ("新题二。" + OUTPUT["stem"], "python", "assert 8+3 == 11", True),
    ("新题二。先将结果翻倍。" + OUTPUT["stem"], "python", "assert 8+3 == 11", False),
    ("SQL 计算题，SELECT 22 / 2 FROM (SELECT 1) 的唯一值是多少？", "sql",
     "SELECT (22/2) FROM (SELECT 1);", True),
    ("SQL 计算题，SELECT 22 / 2 FROM (SELECT 1) 的唯一值是多少？", "sql",
     "SELECT (22/2) FROM (SELECT 2);", False),
    ("SQL 计算题，SELECT (20+2)/2 FROM (SELECT 1) 的唯一值是多少？", "sql",
     "SELECT 20+(2/2) FROM (SELECT 1);", False),
    ("SQL 计算题，SELECT (6+4)+1 FROM (SELECT 1) 的唯一值是多少？", "sql",
     "SELECT 6+(4+1) FROM (SELECT 1);", False),
    ("SQL 计算题，SELECT (6+4)+(2-1) FROM (SELECT 1) 的唯一值是多少？", "sql",
     "SELECT ((6+4)+(2-1)) FROM (SELECT 1);", True),
    ("SQL 计算题，SELECT (6+4)+(2-1) FROM (SELECT 1) 的唯一值是多少？", "sql",
     "SELECT 6+4+2-1 FROM (SELECT 1);", False),
    # The empty blueprint does not authorize SQL on a bare SELECT without FROM.
    ("SQL 计算题，SELECT (6+4)+(2-1) 的唯一值是多少？", "sql", "SELECT ((6+4)+(2-1));", False),
])
def test_whole_target_allows_only_cosmetic_changes(responses, stem, kind, code, valid):
    script = _check(code, kind=kind)
    if kind == "sql":
        script["checks"][0]["expected_rows_json"] = "[[11]]"
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload["quality_mode"] = "standard"
        responses.extend([{"questions": [dict(OUTPUT, stem=stem, answer="B")]}, script])
        if valid:
            result = client.post(path, headers=WRITE, json=payload)
            assert result.status_code == 200, result.text
            assert result.json()["questions"][0]["answer"] == "B"
        else:
            responses.append({"repaired": []})
            _reject(client, path, payload)


def test_unrelated_invalid_checks_do_not_require_a_concept_question_to_be_calculated(responses):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload.update(quality_mode="standard", counts={"single_choice": 2})
        checks = _check("assert 8+3 == 11")["checks"]
        checks.extend(_check("assert False", n)["checks"][0] for n in (99, True))
        responses.extend([{"questions": [dict(OUTPUT, answer="B"), dict(QUESTION, answer="C")]},
                          {"checks": checks}])
        result = client.post(path, headers=WRITE, json=payload)
        assert result.status_code == 200, result.text
        assert [q["answer"] for q in result.json()["questions"]] == ["B", "C"]
        assert not responses


@pytest.mark.parametrize("limit", [False, True])
def test_required_second_question_cannot_be_omitted_or_over_budget(responses, limit):
    with TestClient(app, base_url=WRITE["Origin"]) as client:
        path, payload = _request(client)
        payload.update(quality_mode="standard", counts={"single_choice": 2})
        first = dict(OUTPUT, stem="Python 执行 print(6 + 4) 的输出是多少？")
        checks = _check("assert 6+4 == 10")["checks"]
        if limit:
            checks = checks * 12 + _check("assert 8+3 == 10", 2)["checks"]
        responses.extend([{"questions": [first, OUTPUT]}, {"checks": checks}])
        _reject(client, path, payload)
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
