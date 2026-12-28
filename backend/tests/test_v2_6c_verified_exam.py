"""V2-6c Regression tests: 3-layer verification sandbox, blueprint planning, SymPy/code/SQL verification, blind Critic & Solve, and local repair."""

from __future__ import annotations

import sys

import pytest

from backend.workspace.forge import verification_sandbox
from backend.workspace.forge.verification_sandbox import (
    SandboxRunResult,
    audit_verification_code,
    run_python_sandbox,
    run_sql_memory_sandbox,
    verify_sympy_equivalence,
)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object behavior")
def test_windows_sandbox_caps_memory_before_running_calculations(monkeypatch: pytest.MonkeyPatch) -> None:
    setup = verification_sandbox._build_windows_job_setup
    monkeypatch.setattr(
        verification_sandbox, "_build_windows_job_setup", lambda: setup(memory_limit_bytes=64 * 1024 * 1024),
    )

    within_limit = run_python_sandbox("assert len(bytearray(1024)) == 1024")
    assert within_limit.ok, within_limit

    over_limit = run_python_sandbox("buffer = bytearray(96 * 1024 * 1024)")
    assert not over_limit.ok
    assert over_limit.exception_type == "MemoryError"
    assert not over_limit.timed_out


def test_sandbox_sympy_latex_and_expression_equivalence() -> None:
    r1 = verify_sympy_equivalence(r"\int_0^1 x^2 \, dx", r"\frac{1}{3}", latex=True)
    assert r1.ok and r1.equivalent is True

    r2 = verify_sympy_equivalence(r"\frac{d}{dx}(x^3 + 2x)", r"3x^2 + 2", latex=True)
    assert r2.ok and r2.equivalent is True

    r3 = verify_sympy_equivalence("1/2", "1/3", latex=False)
    assert r3.ok and r3.equivalent is False


def test_sandbox_pandas_loc_monotonic_index_real_execution() -> None:
    code = (
        "import pandas as pd\n"
        "df = pd.DataFrame({'v': [10, 20, 30, 40]}, index=[1, 2, 3, 4])\n"
        "same = bool(df.loc[0:2].equals(df.iloc[0:2]))\n"
        "__VERIFY_RESULT__['same'] = same\n"
        "print('SAME=', same)\n"
    )
    res = run_python_sandbox(code, timeout_seconds=8.0)
    assert res.ok, f"Unexpected failure: {res}"
    assert res.payload.get("same") is True
    assert "SAME= True" in res.stdout


def test_sandbox_sql_in_memory_execution() -> None:
    sql = (
        "CREATE TABLE sales (city TEXT, amt INT);\n"
        "INSERT INTO sales VALUES ('BJ', 100), ('SH', 200), ('BJ', 150);\n"
        "SELECT city, SUM(amt) AS total FROM sales GROUP BY city ORDER BY total DESC;\n"
    )
    res = run_sql_memory_sandbox(sql, timeout_seconds=5.0)
    assert res.ok, f"SQL failed: {res}"
    assert res.payload["columns"] == ["city", "total"]
    assert res.payload["rows"] == [["BJ", 250], ["SH", 200]]


def test_sandbox_preserves_result_with_verbose_unicode_output() -> None:
    result = run_python_sandbox("print('核对完成' * 6000)\n__VERIFY_RESULT__['answer'] = 21")
    assert result.ok, result.exception_message
    assert result.stdout.startswith("核对完成")
    assert len(result.stdout) < 24_000
    assert result.payload == {"answer": 21}


def test_sandbox_reports_overlong_structured_result_cleanly() -> None:
    result = run_python_sandbox("__VERIFY_RESULT__['long_label'] = '核对完成' * 6000")
    assert not result.ok
    assert result.exception_type == "SandboxOutputError"
    assert result.exception_message == "验算结果超出输出上限。"
    assert result.payload == {}


def test_sandbox_sql_handles_comments_same_line_statements_and_literal_semicolon() -> None:
    result = run_sql_memory_sandbox(
        "-- Setup for the exercise\n"
        "CREATE TABLE example (label TEXT); INSERT INTO example VALUES ('A; B');\n"
        "/* Select the answer; */ SELECT label FROM example\n"
        "-- End of the exercise"
    )
    assert result.ok, result.exception_message
    assert result.payload["statement_count"] == 3
    assert result.payload["rows"] == [["A; B"]]


@pytest.mark.parametrize(
    "malicious_code",
    [
        "import os\nprint(os.listdir('.'))",
        "import subprocess\nsubprocess.run(['echo', 'hi'])",
        "import socket\nsocket.socket()",
        "open('secret.txt', 'w').write('x')",
        "print(().__class__.__bases__[0].__subclasses__())",
        "eval('1+1')",
        "exec('import os')",
        "__import__('os').system('whoami')",
        "type('X', (object,), {})",
        "import pandas as pd\npd.read_csv('secret.csv')",
    ],
)
def test_sandbox_blocks_security_escapes(malicious_code: str) -> None:
    assert audit_verification_code(malicious_code) is not None
    res = run_python_sandbox(malicious_code, timeout_seconds=3.0)
    assert not res.ok
    assert res.blocked_reason is not None


def test_sandbox_blocks_sqlite_file_path_and_kills_infinite_loop() -> None:
    res_file = run_python_sandbox("import sqlite3\nsqlite3.connect('evil.db')", timeout_seconds=5.0)
    assert not res_file.ok
    assert res_file.exception_type == "PermissionError"

    res_timeout = run_python_sandbox("while True:\n    pass", timeout_seconds=1.0)
    assert not res_timeout.ok
    assert res_timeout.timed_out is True


import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.app import app
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import llm_bridge, verifier_service
from backend.workspace.forge.blueprint_service import (
    PropositionBlueprint,
    build_fallback_exam_blueprint,
    render_blueprint_prompt_block,
)
from backend.workspace.forge.llm_bridge import (
    ForgeLLMResult,
    ForgeRuntimeTarget,
    resolve_critic_provider_runtime,
)
from backend.workspace.forge.models import QuizQuestion
from backend.workspace.forge.verifier_service import (
    VerificationOutcome,
    _run_l2_sandbox_verification,
    audit_exam_structure,
    audit_quiz_structure,
    split_exam_body_and_answers,
    strip_answers_for_blind_solve,
    verify_and_repair_exam_paper,
    verify_and_repair_quiz_questions,
)
from backend.workspace.providers.registry import (
    ProviderCreatePayload,
    ProviderModelEntry,
    SlotUpdateItem,
    create_provider,
    list_capability_slots,
    save_capability_slots,
)

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


def _dummy_target(model_id: str = "test-model", label: str = "Test · test-model") -> ForgeRuntimeTarget:
    return ForgeRuntimeTarget(
        kind="hub",
        cfg=None,
        model_id=model_id,
        display_label=label,
    )


def _seed_source(ws: WorkspaceManager, notebook_id: str, filename: str, text: str) -> str:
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
                (sid, notebook_id, filename, f"test/{sid}/{filename}", len(text.encode("utf-8")), uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":5}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_l1_exam_audit_and_fence_aware_answer_stripping() -> None:
    md_missing_ans = (
        "# 测试卷\n\n"
        "## 一、单项选择题\n\n"
        "1. 示例题干（见下方代码）：\n"
        "```markdown\n"
        "## 参考答案与解析\n"
        "1. 答案：A\n"
        "```\n"
        "A. 选项一\n"
        "B. 选项二\n"
    )
    issues = audit_exam_structure(md_missing_ans, answer_mode="blank_plus_key")
    codes = [i.summary for i in issues]
    assert any("参考答案" in s for s in codes)
    assert any("选项不完整" in s for s in codes)

    clean_md = (
        "# 测试卷\n\n"
        "## 一、单项选择题\n\n"
        "1. 下列关于需求的表述正确的是：\n"
        "A. 价格上升需求量减少\n"
        "B. 价格上升需求量增加\n"
        "C. 需求曲线垂直于横轴\n"
        "D. 价格与需求量无关\n\n"
        "---\n\n"
        "## 参考答案与解析\n\n"
        "1. 答案：A\n"
        "解析：依据需求定律，其他条件不变时价格上升导致需求量减少。\n"
    )
    assert audit_exam_structure(clean_md, answer_mode="blank_plus_key") == []
    stems_only = strip_answers_for_blind_solve(clean_md)
    _, answer_sec = split_exam_body_and_answers(clean_md)
    assert "答案：A" not in stems_only
    assert "参考答案与解析" not in stems_only
    assert "答案：A" in answer_sec


def test_l1_quiz_audit_catches_structural_defects() -> None:
    dup_stem = "关于完全竞争市场长期均衡状态下厂商经济利润与价格关系的经典表述，下列哪项是正确的？"
    qs = [
        QuizQuestion(
            index=0,
            type="single_choice",
            stem=dup_stem,
            options=["A. 一", "B. 二"],
            answer="Z",
            explanation="",
        ),
        QuizQuestion(
            index=1,
            type="single_choice",
            stem=dup_stem,
            options=["A. 一", "B. 二", "C. 三", "D. 四"],
            answer="A",
            explanation="正常解析",
        ),
    ]
    issues = audit_quiz_structure(qs)
    assert len(issues) >= 3
    assert any(i.question_number == 1 for i in issues)
    assert any(i.question_number == 2 and "重复" in i.summary for i in issues)


@pytest.mark.parametrize("kind, code", [("python", "assert 3 * 7 == 21"), ("sql", "SELECT 42;")])
def test_l2_yields_during_local_verification(monkeypatch: pytest.MonkeyPatch, kind: str, code: str) -> None:
    async def fake_llm(*args: Any, **kwargs: Any) -> ForgeLLMResult:
        return ForgeLLMResult(
            text=json.dumps({"checks": [{"question_number": 1, "kind": kind, "code": code}]}),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-verifier",
        )

    async def exercise() -> None:
        outcome = VerificationOutcome(quality_mode="standard")
        verification = asyncio.create_task(
            _run_l2_sandbox_verification("Synthetic quiz item", {kind}, _dummy_target(), outcome)
        )
        await asyncio.sleep(0)
        remained_responsive = not verification.done()
        assert await verification == []
        assert outcome.l2_checks_run == 1
        assert outcome.l2_failures == 0
        assert remained_responsive, "Local verification ran to completion without yielding the server event loop"

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    asyncio.run(exercise())


@pytest.mark.parametrize("missing", ["timeout", "no_scripts", "provider_error", "memory_limit", "isolation_setup"])
def test_standard_exam_reports_incomplete_local_verification(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    exam = (
        "# 合成微积分试卷\n\n## 一、计算题\n\n"
        "1. 求 $\\int_0^1 x \\, dx$ 的值。\n\n---\n\n"
        "## 参考答案与解析\n\n1. 答案：1/2。\n解析：对 x 积分。"
    )

    async def fake_llm(*args: Any, schema_name: str, **kwargs: Any) -> ForgeLLMResult:
        assert schema_name == "forge_l2_sandbox_scripts"
        if missing == "provider_error":
            raise TimeoutError("Synthetic provider timeout")
        checks = [{"question_number": 1, "kind": "math", "code": "assert 2 == 2"}] if missing != "no_scripts" else []
        return ForgeLLMResult(
            text=json.dumps({"checks": checks}),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-verifier",
        )

    errors = {
        "timeout": "TimeoutError",
        "memory_limit": "MemoryError",
        "isolation_setup": "SandboxIsolationError",
    }
    if missing in errors:
        def fake_execution_failure(*args: Any, **kwargs: Any) -> SandboxRunResult:
            return SandboxRunResult(ok=False, timed_out=missing == "timeout", exception_type=errors[missing])

        monkeypatch.setattr(verifier_service, "run_python_sandbox", fake_execution_failure)
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    markdown, outcome = asyncio.run(
        verify_and_repair_exam_paper(
            exam, quality_mode="standard", answer_mode="blank_plus_key",
            blueprint=None, gen_target=_dummy_target(),
        )
    )
    assert markdown == exam
    assert outcome.passed is False
    assert outcome.l2_failures == 0
    assert outcome.to_summary_dict()["l2_status"] == "incomplete"


def test_l2_sympy_catches_wrong_integral_and_local_repair_fixes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    wrong_md = (
        "# 微积分模拟卷\n\n"
        "## 一、计算题\n\n"
        "1. 计算定积分 $\\int_0^1 x^2 \\, dx$ 的值。\n\n"
        "---\n\n"
        "## 参考答案与解析\n\n"
        "1. 答案：$\\frac{1}{2}$\n"
        "解析：原函数计算结果误写为 1/2。\n"
    )
    calls: list[str] = []

    async def fake_llm(target: ForgeRuntimeTarget, *, system_instructions: str, user_prompt: str, schema_name: str = "forge_output", **kwargs: Any) -> ForgeLLMResult:
        calls.append(schema_name)
        if schema_name == "forge_l2_sandbox_scripts":
            if "\\frac{1}{2}" in user_prompt:
                # Script asserting the paper's claimed answer 1/2 against exact SymPy integral 1/3 -> FAILS!
                return ForgeLLMResult(
                    text=json.dumps({
                        "checks": [{
                            "question_number": 1,
                            "kind": "math",
                            "description": "用 SymPy 验算定积分 int_0^1 x^2 dx 是否等于参考答案 1/2",
                            "code": (
                                "import sympy as sp\n"
                                "x = sp.Symbol('x')\n"
                                "exact = sp.integrate(x**2, (x, 0, 1))\n"
                                "claimed = sp.Rational(1, 2)\n"
                                "assert sp.simplify(exact - claimed) == 0, f'exact={exact}, claimed={claimed}'\n"
                            ),
                        }]
                    }),
                    generation_mode="llm",
                    provider_name="Mock",
                    model="mock-math",
                )
            # Re-verification after repair: paper now says 1/3 -> PASSES!
            return ForgeLLMResult(
                text=json.dumps({
                    "checks": [{
                        "question_number": 1,
                        "kind": "math",
                        "description": "复验修正后定积分结果 1/3",
                        "code": (
                            "import sympy as sp\n"
                            "x = sp.Symbol('x')\n"
                            "exact = sp.integrate(x**2, (x, 0, 1))\n"
                            "assert sp.simplify(exact - sp.Rational(1, 3)) == 0\n"
                        ),
                    }]
                }),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-math",
            )
        if schema_name == "forge_exam_local_repair":
            return ForgeLLMResult(
                text=(
                    "<<<<<<< SEARCH\n"
                    "1. 答案：$\\frac{1}{2}$\n"
                    "解析：原函数计算结果误写为 1/2。\n"
                    "=======\n"
                    "1. 答案：$\\frac{1}{3}$\n"
                    "解析：由牛顿-莱布尼茨公式，原函数为 $\\frac{x^3}{3}$，代入上下限得 $\\frac{1}{3}$。\n"
                    ">>>>>>> REPLACE"
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-math",
            )
        raise AssertionError(f"Unexpected call: {schema_name}")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    repaired_md, outcome = asyncio.run(
        verify_and_repair_exam_paper(
            wrong_md,
            quality_mode="standard",
            answer_mode="blank_plus_key",
            blueprint=None,
            gen_target=_dummy_target(),
        )
    )
    assert outcome.passed is True
    assert outcome.l2_failures >= 1
    assert outcome.l2_checks_run >= 2
    assert outcome.l2_math_checks >= 2
    assert outcome.repair_rounds == 1
    assert outcome.repaired_questions == [1]
    assert "\\frac{1}{3}" in repaired_md
    assert "\\frac{1}{2}" not in repaired_md
    assert "forge_exam_local_repair" in calls


def test_l2_pandas_loc_error_caught_by_real_sandbox_and_repaired(monkeypatch: pytest.MonkeyPatch) -> None:
    wrong_pandas_md = (
        "# Python 数据分析模拟卷\n\n"
        "## 一、单项选择题\n\n"
        "1. 已知 `df = pd.DataFrame({'v': [10, 20, 30, 40]}, index=[1, 2, 3, 4])`，执行 `df.loc[0:2]` 的结果是：\n"
        "A. 抛出 KeyError\n"
        "B. 返回前两行（索引 1 和 2）\n"
        "C. 返回空 DataFrame\n"
        "D. 抛出 IndexError\n\n"
        "---\n\n"
        "## 参考答案与解析\n\n"
        "1. 答案：A\n"
        "解析：因为索引中不存在标签 0，所以必然抛出 KeyError。\n"
    )

    async def fake_llm(target: ForgeRuntimeTarget, *, system_instructions: str, user_prompt: str, schema_name: str = "forge_output", **kwargs: Any) -> ForgeLLMResult:
        if schema_name == "forge_l2_sandbox_scripts":
            if "答案：A" in user_prompt:
                return ForgeLLMResult(
                    text=json.dumps({
                        "checks": [{
                            "question_number": 1,
                            "kind": "python",
                            "description": "验证单调整数索引 df.loc[0:2] 是否抛出 KeyError",
                            "code": (
                                "import pandas as pd\n"
                                "df = pd.DataFrame({'v': [10, 20, 30, 40]}, index=[1, 2, 3, 4])\n"
                                "raised = False\n"
                                "try:\n"
                                "    res = df.loc[0:2]\n"
                                "except KeyError:\n"
                                "    raised = True\n"
                                "assert raised, f'Expected KeyError per answer A, but got rows={list(res.index)}'\n"
                            ),
                        }]
                    }),
                    generation_mode="llm",
                    provider_name="Mock",
                    model="mock-py",
                )
            return ForgeLLMResult(
                text=json.dumps({
                    "checks": [{
                        "question_number": 1,
                        "kind": "python",
                        "description": "复验 df.loc[0:2] 返回索引 [1, 2]",
                        "code": (
                            "import pandas as pd\n"
                            "df = pd.DataFrame({'v': [10, 20, 30, 40]}, index=[1, 2, 3, 4])\n"
                            "assert list(df.loc[0:2].index) == [1, 2]\n"
                        ),
                    }]
                }),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-py",
            )
        if schema_name == "forge_exam_local_repair":
            return ForgeLLMResult(
                text=(
                    "<<<<<<< SEARCH\n"
                    "1. 答案：A\n"
                    "解析：因为索引中不存在标签 0，所以必然抛出 KeyError。\n"
                    "=======\n"
                    "1. 答案：B\n"
                    "解析：对于单调递增的整数索引，pandas 区间切片 `df.loc[0:2]` 不会抛 KeyError，而是返回落在该区间内的索引 1 和 2 两行。\n"
                    ">>>>>>> REPLACE"
                ),
                generation_mode="llm",
                provider_name="Mock",
                model="mock-py",
            )
        raise AssertionError(f"Unexpected call: {schema_name}")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    repaired_md, outcome = asyncio.run(
        verify_and_repair_exam_paper(
            wrong_pandas_md,
            quality_mode="standard",
            answer_mode="blank_plus_key",
            blueprint=None,
            gen_target=_dummy_target(),
        )
    )
    assert outcome.passed is True
    assert outcome.l2_failures >= 1
    assert outcome.l2_code_checks >= 2
    assert outcome.repair_rounds == 1
    assert "答案：B" in repaired_md
    assert "单调递增" in repaired_md


def test_pure_prose_economics_exam_skips_l2_sandbox_with_zero_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    prose_md = (
        "# 经济学原理模拟卷\n\n"
        "## 一、单项选择题\n\n"
        "1. 下列因素中会导致需求曲线整体向右平移的是：\n"
        "A. 商品自身价格下降\n"
        "B. 消费者收入显著增加（正常品）\n"
        "C. 生产原料成本上升\n"
        "D. 政府对厂商征收从量税\n\n"
        "---\n\n"
        "## 参考答案与解析\n\n"
        "1. 答案：B\n"
        "解析：正常品在消费者收入增加时，同一价格下的需求量增加，需求曲线右移。\n"
    )
    calls: list[str] = []

    async def fail_if_called(*args: Any, **kwargs: Any) -> ForgeLLMResult:
        calls.append(kwargs.get("schema_name", "unknown"))
        raise AssertionError("Pure prose paper should skip L2 and repair with 0 LLM calls!")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fail_if_called)
    out_md, outcome = asyncio.run(
        verify_and_repair_exam_paper(
            prose_md,
            quality_mode="standard",
            answer_mode="blank_plus_key",
            blueprint=None,
            gen_target=_dummy_target(),
        )
    )
    assert calls == []
    assert out_md == prose_md
    assert outcome.passed is True
    assert outcome.l2_checks_run == 0
    assert outcome.repair_rounds == 0


@pytest.mark.parametrize("reply", [
    None,
    '{"solved": []}',
    '{"solved": [{"question_number": "第1题", "blind_answer": "A"}]}',
    '{"solved": [{"question_number": 2, "blind_answer": "A"}]}',
])
def test_deep_exam_does_not_pass_when_blind_review_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, reply: str | None,
) -> None:
    exam = (
        "# 合成概念测验\n\n## 一、单项选择题\n\n"
        "1. 正常品的收入提高通常如何改变需求曲线？\n"
        "A. 整体右移\nB. 整体左移\nC. 沿原曲线移动\nD. 不变\n\n"
        "---\n\n## 参考答案与解析\n\n1. 答案：A\n解析：正常品的需求随收入增加。\n"
    )
    calls: list[str] = []

    async def review_response(target: ForgeRuntimeTarget, *, schema_name: str, **kwargs: Any) -> ForgeLLMResult:
        calls.append(schema_name)
        if reply is None:
            raise TimeoutError("Synthetic critic timeout")
        return ForgeLLMResult(text=reply, generation_mode="llm", provider_name="Fixture", model=target.model_id)

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", review_response)
    saved, outcome = asyncio.run(
        verify_and_repair_exam_paper(
            exam,
            quality_mode="deep",
            answer_mode="blank_plus_key",
            blueprint=None,
            gen_target=_dummy_target(),
        )
    )
    assert calls == ["forge_l3_blind_solve"]
    assert saved == exam
    assert outcome.l2_status == "not_requested"
    assert outcome.l3_status == "incomplete"
    assert outcome.passed is False


@pytest.mark.parametrize("recheck_ok", [True, False])
def test_l3_deep_blind_critic_strips_answers_and_repairs_quiz(
    monkeypatch: pytest.MonkeyPatch, recheck_ok: bool,
) -> None:
    qs = [
        QuizQuestion(
            index=0,
            type="single_choice",
            stem="在完全竞争市场长期均衡中，单个厂商的经济利润等于：",
            options=["A. 正超额利润", "B. 零", "C. 负利润", "D. 等于固定成本"],
            answer="A",  # deliberately wrong reference answer!
            explanation="错误解析：误以为长期存在正经济利润。",
            knowledge_point="完全竞争长期均衡",
        ),
    ]
    blind_prompts: list[str] = []
    critic_models_seen: list[str] = []

    async def fake_llm(target: ForgeRuntimeTarget, *, system_instructions: str, user_prompt: str, schema_name: str = "forge_output", **kwargs: Any) -> ForgeLLMResult:
        if schema_name == "forge_l3_quiz_blind_solve":
            blind_prompts.append(user_prompt)
            critic_models_seen.append(target.model_id)
            solved = [{"question_number": 1, "blind_answer": "B", "stem_flaw": ""}]
            if len(blind_prompts) == 2 and not recheck_ok:
                solved = []
            return ForgeLLMResult(
                text=json.dumps({"solved": solved}),
                generation_mode="llm",
                provider_name="Critic",
                model=target.model_id,
            )
        if schema_name == "forge_quiz_local_repair":
            return ForgeLLMResult(
                text=json.dumps({
                    "repaired": [{
                        "question_number": 1,
                        "type": "single_choice",
                        "stem": qs[0].stem,
                        "options": qs[0].options,
                        "answer": "B",
                        "explanation": "自由进出使完全竞争市场长期均衡时经济利润为零。",
                        "knowledge_point": "完全竞争长期均衡",
                        "source_citation": "",
                        "hint": "",
                    }]
                }),
                generation_mode="llm",
                provider_name="Gen",
                model=target.model_id,
            )
        raise AssertionError(f"Unexpected call: {schema_name}")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    repaired_qs, outcome = asyncio.run(
        verify_and_repair_quiz_questions(
            qs,
            quality_mode="deep",
            blueprint=None,
            gen_target=_dummy_target("primary-model", "Primary · primary-model"),
            critic_target=_dummy_target("critic-model", "Critic · critic-model"),
        )
    )
    assert len(blind_prompts) == 2
    assert all("错误解析" not in prompt and '"answer"' not in prompt for prompt in blind_prompts)
    assert critic_models_seen == ["critic-model", "critic-model"]
    assert outcome.l3_critic_run is True
    assert outcome.l3_conflicts == 1
    assert outcome.l3_critic_model == "Critic · critic-model"
    assert outcome.repair_rounds == 1
    assert outcome.l3_status == ("completed" if recheck_ok else "incomplete")
    assert outcome.passed is recheck_ok
    assert repaired_qs[0].answer == "B"


def test_critic_slot_persistence_resolution_and_http_blueprint_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")

    seen_prompts: list[tuple[str, str]] = []

    async def fake_llm(target: ForgeRuntimeTarget, *, system_instructions: str, user_prompt: str, schema_name: str = "forge_output", **kwargs: Any) -> ForgeLLMResult:
        seen_prompts.append((schema_name, user_prompt))
        if schema_name == "forge_exam_blueprint":
            return ForgeLLMResult(
                text=json.dumps({
                    "title": "微观经济学蓝图",
                    "total_score": 20,
                    "discipline_hint": "经济学",
                    "notes": "覆盖均衡与弹性",
                    "sections": [{"label": "单项选择题", "question_type": "single_choice", "count": 2, "points_each": 10}],
                    "items": [
                        {"number": 1, "section_label": "单项选择题", "question_type": "single_choice", "points": 10, "knowledge_point": "供需均衡移动", "difficulty_tag": "基础", "verify_kind": "none", "design_note": "区分需求量与需求变化"},
                        {"number": 2, "section_label": "单项选择题", "question_type": "single_choice", "points": 10, "knowledge_point": "价格弹性", "difficulty_tag": "中等", "verify_kind": "none", "design_note": "总收益与弹性关系"},
                    ],
                }),
                generation_mode="llm",
                provider_name="MockHub",
                model=target.model_id,
            )
        if schema_name == "forge_quiz_blueprint":
            return ForgeLLMResult(
                text=json.dumps({
                    "title": "微观测验蓝图",
                    "total_score": 1,
                    "discipline_hint": "经济学",
                    "notes": "单题概念检测",
                    "sections": [{"label": "单选题", "question_type": "single_choice", "count": 1, "points_each": 1}],
                    "items": [
                        {"number": 1, "section_label": "单选题", "question_type": "single_choice", "points": 1, "knowledge_point": "边际效用递减", "difficulty_tag": "基础", "verify_kind": "none", "design_note": "经典消费选择"},
                    ],
                }),
                generation_mode="llm",
                provider_name="MockHub",
                model=target.model_id,
            )
        if schema_name == "forge_interactive_quiz":
            return ForgeLLMResult(
                text=json.dumps({
                    "title": "微观测验",
                    "questions": [{
                        "type": "single_choice",
                        "stem": "边际效用递减规律说明随着消费量增加：",
                        "options": ["A. 总效用必然减少", "B. 边际效用逐步下降", "C. 价格必然上升", "D. 机会成本归零"],
                        "answer": "B",
                        "explanation": "随着连续消费同一物品，每增加一单位消费带来的新增效用递减。",
                        "knowledge_point": "边际效用递减",
                        "source_citation": "micro.md",
                        "hint": "思考新增一单位带来的满足感变化。",
                    }],
                }),
                generation_mode="llm",
                provider_name="MockHub",
                model=target.model_id,
            )
        return ForgeLLMResult(
            text=(
                "# 微观经济学蓝图\n\n"
                "## 一、单项选择题（共 2 题，每题 10 分）\n\n"
                "1. 关于需求曲线移动（用户自定义考点：消费者剩余与福利损失），表述正确的是：\n"
                "A. 消费者剩余是愿付价与实付价之差\nB. 价格上限总能增加总剩余\nC. 税收无谓损失恒为零\nD. 供给曲线越陡需求弹性越大\n\n"
                "2. 需求富有弹性时，小幅降价会如何改变总收益？\nA. 增加\nB. 减少\nC. 不变\nD. 变为零\n\n"
                "---\n\n"
                "## 参考答案与解析\n\n"
                "1. 答案：A\n解析：消费者剩余衡量买方净福利。\n"
                "2. 答案：A\n解析：需求量增加的比例大于价格下降的比例。\n"
            ),
            generation_mode="llm",
            provider_name="MockHub",
            model=target.model_id,
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", fake_llm)
    from backend.workspace.forge import exam_service, quiz_service

    monkeypatch.setattr(exam_service, "call_forge_llm_with_runtime", fake_llm)
    monkeypatch.setattr(quiz_service, "call_forge_llm_with_runtime", fake_llm)

    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        ws = app.state.workspace
        with ws.lease() as store:
            with store.transaction(write=True) as conn:
                prov = create_provider(
                    conn,
                    ProviderCreatePayload(
                        preset_id="custom",
                        name="测试厂商",
                        protocol="openai_compat",
                        base_url="https://api.example.com/v1",
                        api_key="sk-test-123",
                        enabled=True,
                        models=[
                            ProviderModelEntry(id="gen-model", display_name="主命题模型", slots=["chat", "reasoning"], supports_reasoning=True),
                            ProviderModelEntry(id="critic-model-x", display_name="独立审题模型X", slots=["chat", "reasoning"], supports_reasoning=True),
                        ],
                    ),
                )
                save_capability_slots(
                    conn,
                    [
                        SlotUpdateItem(slot="chat", provider_id=prov.id, model_id="gen-model"),
                        SlotUpdateItem(slot="critic", provider_id=prov.id, model_id="critic-model-x"),
                    ],
                )
                slots = {s.slot: s for s in list_capability_slots(conn)}
                assert slots["critic"].provider_id == prov.id
                assert slots["critic"].model_id == "critic-model-x"

                primary = _dummy_target("gen-model", "测试厂商 · gen-model")
                resolved_critic = resolve_critic_provider_runtime(conn, primary_target=primary)
                assert resolved_critic.model_id == "critic-model-x"

                explicit_critic = resolve_critic_provider_runtime(
                    conn,
                    primary_target=primary,
                    critic_provider_kind="hub",
                    critic_provider_id=prov.id,
                    critic_model="gen-model",
                )
                assert explicit_critic.model_id == "gen-model"

        models_resp = client.get("/api/v1/forge/models").json()
        assert models_resp["critic_slot_key"] == f"hub:{prov.id}:critic-model-x"
        assert "独立审题模型X" in (models_resp["critic_slot_label"] or "")

        nb = client.post("/api/v1/notebooks", json={"title": "微观经济学"}, headers=WRITE).json()
        src_id = _seed_source(ws, nb["id"], "micro.md", "需求曲线、供给均衡、消费者剩余与边际效用递减规律。")

        # 1. Exam blueprint preview route
        bp_resp = client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/exams/blueprint",
            json={"source_ids": [src_id], "quality_mode": "standard"},
            headers=WRITE,
        )
        assert bp_resp.status_code == 200, bp_resp.text
        bp_data = bp_resp.json()
        assert bp_data["target_kind"] == "exam_paper"
        assert len(bp_data["items"]) == 2

        # User edits blueprint item 1 and submits confirmed blueprint to exam creation
        bp_data["items"][0]["knowledge_point"] = "消费者剩余与福利损失"
        exam_resp = client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/exams",
            json={
                "source_ids": [src_id],
                "quality_mode": "standard",
                "blueprint": bp_data,
            },
            headers=WRITE,
        )
        assert exam_resp.status_code == 200, exam_resp.text
        paper = exam_resp.json()
        assert paper["config"]["quality_mode"] == "standard"
        assert paper["config"]["sections"][0]["count"] == 2
        assert "2. 答案：A" in paper["content_markdown"]
        assert paper["meta"]["verification_summary"]["passed"] is True
        assert paper["meta"]["verification_summary"]["blueprint_used"] is True
        assert any("消费者剩余与福利损失" in p for _, p in seen_prompts)

        # 2. Quiz blueprint preview route + standard quiz creation
        qbp_resp = client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/quizzes/blueprint",
            json={"mode": "instant", "source_ids": [src_id], "counts": {"single_choice": 1, "multiple_choice": 0, "true_false": 0, "fill_blank": 0}},
            headers=WRITE,
        )
        assert qbp_resp.status_code == 200, qbp_resp.text
        qbp = qbp_resp.json()
        assert qbp["target_kind"] == "quiz"

        quiz_resp = client.post(
            f"/api/v1/notebooks/{nb['id']}/forge/quizzes",
            json={
                "mode": "instant",
                "source_ids": [src_id],
                "counts": {"single_choice": 1, "multiple_choice": 0, "true_false": 0, "fill_blank": 0},
                "quality_mode": "standard",
                "blueprint": qbp,
            },
            headers=WRITE,
        )
        assert quiz_resp.status_code == 200, quiz_resp.text
        quiz = quiz_resp.json()
        assert quiz["config"]["quality_mode"] == "standard"
        assert quiz["config"]["verification_summary"]["passed"] is True


@pytest.mark.parametrize("heading", ["参考答案与评分解析", "标准答案", "参考解答", "答案及解析"])
def test_blind_solve_hides_supported_keys_and_multiline_teaching_notes(heading):
    md = ("# 卷\n## 一、简答\n1. 问题甲\n【答案】隐藏甲\n\n隐藏推导\n"
          "2. 问题乙\n**答案**：隐藏乙\n\n```python\n# 隐藏代码\n```\n"
          f"## {heading}\n1. 隐藏甲\n2. 隐藏乙")
    stripped = strip_answers_for_blind_solve(md)
    assert "问题甲" in stripped and "问题乙" in stripped
    assert "隐藏" not in stripped
    assert "隐藏乙" in split_exam_body_and_answers(md)[1]


def _reply(text, truncated=False):
    return ForgeLLMResult(text=text, generation_mode="llm", provider_name="Fixture",
                          model="test-only", truncated=truncated)


@pytest.mark.parametrize("answer,cut", [("AB", False), ("A", True)])
def test_inconclusive_critic_not_treated_as_single_choice_pass(monkeypatch, answer, cut):
    async def respond(*args, **kwargs):
        return _reply(json.dumps({"solved": [{"question_number": 1, "blind_answer": answer}]}), cut)
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    question = QuizQuestion(index=0, type="single_choice", stem="哪个较小？",
                            options=["1", "2", "3", "4"], answer="A", explanation="1最小")
    outcome = VerificationOutcome(quality_mode="deep")
    asyncio.run(verifier_service._run_l3_blind_critic_quiz([question], _dummy_target(), outcome))
    assert outcome.l3_status == "incomplete"


@pytest.mark.parametrize("key,blind", [("mW", "MW"), ("MW", "mW"), ("X", "x"), ("x", "X"),
                                       ("mA", "MA"), ("MA", "mA"), ("blue", "Blue")])
def test_blind_fill_keeps_symbol_case(monkeypatch, key, blind):
    async def respond(*args, **kwargs):
        return _reply(json.dumps({"solved": [{"question_number": 1, "blind_answer": blind}]}))
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    q = QuizQuestion(index=0, type="fill_blank", stem="填写符号" if key != "blue" else "英文单词，忽略大小写", answer=key)
    outcome = VerificationOutcome(quality_mode="deep")
    issues = asyncio.run(verifier_service._run_l3_blind_critic_quiz([q], _dummy_target(), outcome))
    assert len(issues) == outcome.l3_conflicts == int(key != "blue")


@pytest.mark.parametrize("stem,key,blind,conflicts", [
    ("电池容量为三千____，填毫安时的缩写", "mAh", "MAh", 1),
    ("网络速率每秒兆字节，写作____", "MBps", "Mbps", 1),
    ("填写", "mWh", "MWh", 1), ("填写", "kWh", "kwh", 1),
    ("英文介词，不区分大小写", "as", "AS", 0),
    ("英文代词，不区分大小写", "us", "US", 0),
    ("请填入单词，忽略大小写", "a", "A", 0),
    ("填入英文介词，大小写需区分", "as", "AS", 1),
    ("Fill in the preposition (case sensitive)", "as", "AS", 1),
    ("Fill in the preposition (case insensitive)", "as", "AS", 0),
    ("填入英文介词，大小写无需区分", "as", "AS", 0),
])
def test_blind_fill_compound_units_and_words(monkeypatch, stem, key, blind, conflicts):
    async def respond(*args, **kwargs):
        return _reply(json.dumps({"solved": [{"question_number": 1, "blind_answer": blind}]}))
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    q = QuizQuestion(index=0, type="fill_blank", stem=stem, answer=key)
    outcome = VerificationOutcome(quality_mode="deep")
    issues = asyncio.run(verifier_service._run_l3_blind_critic_quiz([q], _dummy_target(), outcome))
    assert len(issues) == outcome.l3_conflicts == conflicts


def test_reconciliation_includes_question_and_distractors_after_blind_step(monkeypatch):
    calls = []
    async def respond(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return _reply('{"solved":[{"question_number":1,"blind_answer":"A","stem_flaw":""}]}')
        return _reply('{"conflicts":[]}', truncated=True)
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    paper = ("# 卷\n## 单选题\n1. 选出总合格率\nA. 80%\nB. 65%\nC. 60%\nD. 50%\n"
             "## 参考答案\n1. 答案：A\n解析：只有样本量相同时两种平均才相等。")
    outcome = VerificationOutcome(quality_mode="deep")
    asyncio.run(verifier_service._run_l3_blind_critic_exam(paper, _dummy_target(), outcome))
    assert len(calls) == 2 and "样本量" not in calls[0]["user_prompt"]
    assert "D. 50%" in calls[1]["user_prompt"] and "样本量" in calls[1]["user_prompt"]
    assert outcome.l3_status == "incomplete"


@pytest.mark.parametrize("number", ["第二题", 2, True, 1.8])
def test_quiz_repair_rejects_invalid_or_unrequested_question(monkeypatch, number):
    async def respond(*args, **kwargs):
        return _reply(json.dumps({"repaired": [{"question_number": number, "answer": "B"}]}))
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    qs = [QuizQuestion(index=i, type="single_choice", stem=f"第{i+1}题", answer="A") for i in range(2)]
    issues = [verifier_service.VerificationIssue(1, "L3_blind_critic", "核对第一题")]
    assert asyncio.run(verifier_service._repair_quiz_questions(qs, issues, _dummy_target())) == (qs, [])


@pytest.mark.parametrize("target", ["甲", "1. 答案：甲"])
def test_exam_repair_does_not_modify_unflagged_question(monkeypatch, target):
    paper = "# 卷\n## 简答\n1. 第一题\n2. 第二题\n## 参考答案\n1. 答案：甲\n2. 答案：甲"
    async def respond(*args, **kwargs):
        return _reply(f"<<<<<<< SEARCH\n{target}\n=======\n{target.replace('甲', '乙')}\n>>>>>>> REPLACE")
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    issues = [verifier_service.VerificationIssue(2, "L3_blind_critic", "核对第二题")]
    revised, changed = asyncio.run(verifier_service._repair_exam_markdown(paper, issues, _dummy_target()))
    assert "1. 答案：甲" in revised
    assert changed == ([2] if "2. 答案：乙" in revised else [])


@pytest.mark.parametrize("verdict,expected", [("ok", []), ("explanation", [1]), ("unknown", [])])
def test_exam_review_must_cover_every_question_with_explicit_verdict(monkeypatch, verdict, expected):
    async def respond(*args, schema_name, **kwargs):
        if schema_name == "forge_l3_blind_solve":
            return _reply('{"solved":[{"question_number":1,"blind_answer":"A"}]}')
        return _reply(json.dumps({"reviews":[{"question_number":1, "verdict":verdict,
                                               "reason":"选项归因有误" if expected else "答案正确"}]}))
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    paper = "# 测试\n## 单选\n1. 单选\n## 参考答案\n1. 答案：A"
    outcome = VerificationOutcome(quality_mode="deep")
    issues = asyncio.run(verifier_service._run_l3_blind_critic_exam(paper, _dummy_target(), outcome))
    assert outcome.l3_status == ("incomplete" if verdict == "unknown" else "completed")
    assert [i.question_number for i in issues] == expected


@pytest.mark.parametrize("expected,status,failures", [("[[3]]", "completed", 1), ("[[2]]", "completed", 0),
                                                      ("", "incomplete", 0)])
def test_sql_verification_requires_comparison_with_claim(monkeypatch, expected, status, failures):
    async def respond(*args, **kw):
        return _reply(json.dumps({"checks":[{"kind":"sql", "question_number":1,
            "claim_summary":"计数", "expected_rows_json":expected,
            "code":"CREATE TABLE t(x); INSERT INTO t VALUES (2),(NULL),(2); SELECT COUNT(x) FROM t;"}]}))
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    outcome = VerificationOutcome(quality_mode="standard")
    issues = asyncio.run(_run_l2_sandbox_verification("1. COUNT(x)", {"sql"}, _dummy_target(), outcome))
    assert len(issues) == failures == outcome.l2_failures
    assert outcome.l2_status == status


def test_exam_final_review_can_clear_a_false_blind_warning(monkeypatch):
    async def respond(*args, schema_name, **kw):
        if schema_name == "forge_l3_blind_solve":
            return _reply('{"solved":[{"question_number":1,"blind_answer":"A","stem_flaw":"不构成多解，题干无缺失。"}]}')
        assert "不构成多解" in kw["user_prompt"]
        return _reply('{"reviews":[{"question_number":1,"verdict":"ok","reason":""}]}')
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    paper = "# 卷\n## 选择题\n1. 哪个最小？\nA. 1\nB. 2\nC. 3\nD. 4\n## 参考答案\n1. 答案：A"
    outcome = VerificationOutcome(quality_mode="deep")
    issues = asyncio.run(verifier_service._run_l3_blind_critic_exam(paper, _dummy_target(), outcome))
    assert not issues and outcome.l3_status == "completed" and outcome.l3_conflicts == 0


_OPEN_PAPER = "# 阅读\n## 简答\n1. 任选一个季节，写出理由。\n## 参考答案\n1. 答案：春天\n解析：便于出游。"


@pytest.mark.parametrize("review", ["uncertain", "cut", "timeout", "missing"])
def test_general_unconfirmed_blind_note_cannot_rewrite_open_answer(monkeypatch, review):
    calls = []

    async def respond(*args, schema_name, **kw):
        calls.append(schema_name)
        if schema_name == "forge_l3_blind_solve":
            return _reply('{"solved":[{"question_number":1,"blind_answer":"秋天","stem_flaw":"有多种合理选择，不影响作答。"}]}')
        if review == "timeout":
            raise TimeoutError()
        if review == "missing":
            return _reply('{"reviews":[]}')
        return _reply('{"reviews":[{"question_number":1,"verdict":"uncertain","reason":""}]}', review == "cut")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    paper, out = asyncio.run(verify_and_repair_exam_paper(
        _OPEN_PAPER, quality_mode="deep", answer_mode="blank_plus_key", blueprint=None, gen_target=_dummy_target()))
    assert calls == ["forge_l3_blind_solve", "forge_l3_reconcile"]
    assert paper == _OPEN_PAPER and not out.passed and out.l3_status == "incomplete"
    assert not out.l3_conflicts and not out.remaining_issues
    out.require_no_conflicts()


@pytest.mark.parametrize("verdict,old,new,allowed", [
    ("points", "春天", "秋天", False),
    ("explanation", "任选一个季节", "仅限冬季", False),
    ("explanation", "春天", "秋天", False),
    ("answer", "# 阅读", "# 改题", False),
    ("answer", "任选一个季节", "仅限冬季", False),
    ("explanation", "便于出游。", "气候温和，适合出游。", True),
    ("answer", "春天", "秋天", True),
])
def test_general_exam_preserves_scope_of_verdict(monkeypatch, verdict, old, new, allowed):
    async def respond(*args, schema_name, **kw):
        if schema_name == "forge_l3_blind_solve":
            return _reply('{"solved":[{"question_number":1,"blind_answer":"秋天"}]}')
        if schema_name == "forge_l3_reconcile":
            return _reply(json.dumps({"reviews":[{"question_number":1, "verdict":verdict, "reason":"模拟异议"}]}))
        return _reply(_OPEN_PAPER.replace(old, new))

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    out = VerificationOutcome(quality_mode="deep")
    findings = asyncio.run(verifier_service._run_l3_blind_critic_exam(_OPEN_PAPER, _dummy_target(), out))
    assert len(findings) == 1
    result = asyncio.run(verifier_service._repair_exam_markdown(_OPEN_PAPER, findings, _dummy_target()))
    assert result == ((_OPEN_PAPER.replace(old, new), [1]) if allowed else (_OPEN_PAPER, []))


def test_general_decimal_derivation_stays_out_of_blind_solve():
    text = "# 卷\n## 简答\n1. 给出一个近似值。\n答案：见下\n3.14 是近似值\n2. 下一题"
    stripped = strip_answers_for_blind_solve(text)
    assert "3.14" not in stripped and "下一题" in stripped


@pytest.mark.parametrize("flaw,flag,expected", [
    ("题干无缺陷，答案唯一。", None, "incomplete"),
    ({"note":"不确定"}, True, "incomplete"),
    ("选项重复", True, "conflict"),
    ("", False, "completed"),
])
def test_general_quiz_flaw_needs_explicit_judgment(monkeypatch, flaw, flag, expected):
    row = dict(question_number=1, blind_answer=True, stem_flaw=flaw)
    if flag is not None:
        row["has_stem_flaw"] = flag

    async def respond(*args, **kw):
        return _reply(json.dumps({"solved":[row]}))

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    q = QuizQuestion(index=0, type="true_false", stem="水是化合物。", answer=True)
    out = VerificationOutcome(quality_mode="deep")
    findings = asyncio.run(verifier_service._run_l3_blind_critic_quiz([q], _dummy_target(), out))
    assert bool(findings) == (expected == "conflict")
    assert out.l3_status == ("incomplete" if expected == "incomplete" else "completed")


@pytest.mark.parametrize("drift", [{"stem":"水是单质。"}, {"source_citation":"捏造出处"}, {"options":["修改"]}])
def test_general_wrong_quiz_critic_cannot_replace_question(monkeypatch, drift):
    q = QuizQuestion(index=0, type="true_false", stem="水是化合物。", answer=True, explanation="水由氢氧两种元素组成。", source_citation="教材")

    async def respond(*args, schema_name, **kw):
        if schema_name == "forge_l3_quiz_blind_solve":
            return _reply('{"solved":[{"question_number":1,"blind_answer":false,"stem_flaw":""}]}')
        return _reply(json.dumps({"repaired":[{"question_number":1, "answer":False, **drift}]}))

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    result, out = asyncio.run(verify_and_repair_quiz_questions(
        [q], quality_mode="deep", blueprint=None, gen_target=_dummy_target()))
    assert result == [q] and out.remaining_issues and not out.passed


@pytest.mark.parametrize("content", ["1. 计算", '[{"question_number":1,"stem":"计算"}]'])
def test_general_unrelated_check_cannot_reject_paper(monkeypatch, content):
    async def respond(*args, **kwargs):
        return _reply('{"checks":[{"question_number":99,"kind":"math","code":"assert False"}]}')

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    out = VerificationOutcome(quality_mode="standard")
    assert not asyncio.run(_run_l2_sandbox_verification(content, {"math"}, _dummy_target(), out))
    assert out.l2_status == "incomplete" and not out.l2_checks_run


def test_general_prompts_separate_question_types_and_show_valid_json(monkeypatch):
    from backend.workspace.forge.exam_service import _build_exam_system_prompt
    prompts = {}

    async def respond(*args, schema_name, system_instructions, **kwargs):
        prompts[schema_name] = system_instructions
        return _reply('{"solved":[{"question_number":1,"blind_answer":true}]}')

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    out = VerificationOutcome(quality_mode="deep")
    q = QuizQuestion(index=0, type="true_false", stem="题目", answer=True)
    asyncio.run(verifier_service._run_l3_blind_critic_quiz([q], _dummy_target(), out))
    asyncio.run(verifier_service._run_l3_blind_critic_exam(_OPEN_PAPER, _dummy_target(), out))
    asyncio.run(_run_l2_sandbox_verification("1. 计算", {"math"}, _dummy_target(), out))
    quiz = prompts["forge_l3_quiz_blind_solve"]
    assert json.loads(quiz[quiz.index("{"):])["solved"]
    for system in [_build_exam_system_prompt("training", "blank_plus_key", "default"),
                   prompts["forge_l3_blind_solve"], prompts["forge_l3_reconcile"]]:
        assert "开放" in system
    combined = "\n".join(prompts.values()) + _build_exam_system_prompt("training", "blank_plus_key", "default")
    for hint in ("两组指标", "统计分组", "批号", "区间切片", "计数3写作", "KeyError/TypeError"):
        assert hint not in combined


def test_general_partial_quiz_repair_keeps_unresolved_conflict_after_incomplete_recheck(monkeypatch):
    qs = [QuizQuestion(index=i, type="true_false", stem=s, answer=True, explanation="旧解析")
          for i, s in enumerate(("冰比水密度大。", "水是单质。"))]
    blind = iter([[{"question_number":n, "blind_answer":False} for n in (1, 2)],
                  [{"question_number":1, "blind_answer":False}]])

    async def respond(*args, schema_name, **kw):
        if schema_name == "forge_l3_quiz_blind_solve":
            return _reply(json.dumps({"solved":next(blind)}))
        return _reply('{"repaired":[{"question_number":1,"answer":false,"explanation":"冰的密度小。"}]}')

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    result, out = asyncio.run(verify_and_repair_quiz_questions(qs, quality_mode="deep", blueprint=None,
                                                               gen_target=_dummy_target()))
    assert result[0].answer is False and result[1].answer is True
    assert out.l3_status == "incomplete" and not out.passed
    assert [i["question_number"] for i in out.remaining_issues] == [2]
    with pytest.raises(verifier_service.WorkspaceError, match="冲突"):
        out.require_no_conflicts()


def test_general_recheck_cannot_substitute_another_question_for_failed_check(monkeypatch):
    paper = "# 卷\n## 计算题\n1. 计算 $2+2$。\n2. 计算 $3+3$。\n## 参考答案\n1. 答案：3\n2. 答案：6"
    checks = iter([(1, "assert 2+2 == 3"), (2, "assert 3+3 == 6")])

    async def respond(*args, schema_name, **kw):
        if schema_name == "forge_exam_local_repair":
            return _reply(paper.replace("答案：3", "答案：5"))
        n, code = next(checks)
        return _reply(json.dumps({"checks":[{"question_number":n, "kind":"math", "code":code}]}))

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    _, out = asyncio.run(verify_and_repair_exam_paper(
        paper, quality_mode="standard", answer_mode="blank_plus_key", blueprint=None, gen_target=_dummy_target()))
    assert out.l2_checks_run == 2 and out.l2_failures == 1
    assert not out.passed and [i["question_number"] for i in out.remaining_issues] == [1]


@pytest.mark.parametrize("ambiguous", [
    '"verdict":"answer","reason":"错误","reason":"原答案正确"',
    '"verdict":"ok","verdict":"stem","reason":"缺条件"',
])
def test_general_duplicate_fields_are_not_evidence_or_a_pass(monkeypatch, ambiguous):
    paper = "# 理科\n## 简答\n1. 甲\n2. 乙\n## 参考答案\n1. 甲\n2. 乙"

    async def respond(*args, schema_name, **kw):
        if schema_name == "forge_l3_blind_solve":
            return _reply('{"solved":[{"question_number":1,"blind_answer":"甲"},{"question_number":2,"blind_answer":"丙"}]}')
        return _reply('{"reviews":[{"question_number":1,' + ambiguous +
                      '},{"question_number":2,"verdict":"answer","reason":"应为丙"}]}')

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    out = VerificationOutcome(quality_mode="deep")
    issues = asyncio.run(verifier_service._run_l3_blind_critic_exam(paper, _dummy_target(), out))
    assert out.l3_status == "incomplete" and [i.question_number for i in issues] == [2]


def test_general_duplicate_quiz_answer_cannot_drive_grading(monkeypatch):
    q = QuizQuestion(index=0, type="true_false", stem="水是化合物。", answer=True, explanation="两种元素。")

    async def respond(*args, **kw):
        return _reply('{"repaired":[{"question_number":1,"answer":true,"answer":false}]}')

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    issues = [verifier_service.VerificationIssue(1, "L3_blind_critic", "异议", verify_kind="answer")]
    assert asyncio.run(verifier_service._repair_quiz_questions([q], issues, _dummy_target())) == ([q], [])


@pytest.mark.parametrize("new_answer", [True, False])
def test_general_missing_explanation_cannot_change_quiz_answer(monkeypatch, new_answer):
    q = QuizQuestion(index=0, type="true_false", stem="水是化合物。", answer=True)

    async def respond(*args, **kw):
        return _reply(json.dumps({"repaired":[{"question_number":1,"answer":new_answer,"explanation":"补充解析。"}]}))

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    result, changed = asyncio.run(verifier_service._repair_quiz_questions(
        [q], audit_quiz_structure([q]), _dummy_target()))
    assert result[0].answer is True and changed == ([1] if new_answer else [])


def test_general_identical_repeated_fields_keep_the_verdict(monkeypatch):
    async def respond(*args, schema_name, **kw):
        if schema_name == "forge_l3_blind_solve":
            return _reply('{"solved":[{"question_number":1,"blind_answer":"秋天"}]}')
        return _reply('{"reviews":[{"question_number":1,"verdict":"ok","reason":"","reason":""}]}')

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    out = VerificationOutcome(quality_mode="deep")
    assert not asyncio.run(verifier_service._run_l3_blind_critic_exam(_OPEN_PAPER, _dummy_target(), out))
    assert out.l3_status == "completed"


def test_general_missing_recheck_cannot_authorize_second_edit(monkeypatch):
    q = QuizQuestion(index=0, type="true_false", stem="水是单质。", answer=True, explanation="旧解析")
    calls = []
    blind = iter([[{"question_number":1, "blind_answer":False}], []])

    async def respond(*args, schema_name, **kw):
        calls.append(schema_name)
        if schema_name == "forge_l3_quiz_blind_solve":
            return _reply(json.dumps({"solved":next(blind)}))
        return _reply('{"repaired":[{"question_number":1,"answer":false,"explanation":"水是化合物。"}]}')

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    _, out = asyncio.run(verify_and_repair_quiz_questions(
        [q], quality_mode="deep", blueprint=None, gen_target=_dummy_target()))
    assert calls.count("forge_quiz_local_repair") == 1
    assert not out.passed and out.l3_status == "incomplete"
    with pytest.raises(verifier_service.WorkspaceError, match="冲突"):
        out.require_no_conflicts()


def test_quiz_short_answer_is_checked_but_not_auto_graded(monkeypatch):
    q = QuizQuestion(index=0, type="short_answer", stem="概述短缺。", answer="需求量大于供给量。", explanation="同一价格下比较。")
    assert not audit_quiz_structure([q])
    assert audit_quiz_structure([q.model_copy(update={"answer": ""})])

    async def respond(*args, **kw):
        return _reply(json.dumps({"solved": [{
            "question_number": 1, "blind_answer": "供不应求", "has_stem_flaw": False, "stem_flaw": "",
        }]}))

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", respond)
    out = VerificationOutcome(quality_mode="deep")
    assert not asyncio.run(verifier_service._run_l3_blind_critic_quiz([q], _dummy_target(), out))
    assert out.l3_status == "incomplete" and out.l3_conflicts == 0
