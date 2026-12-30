"""V2-6c Three-layer proposition verifier & targeted local repair engine (L1 Structure + L2 SymPy/Code/SQL Sandbox + L3 Blind Critic & Solve)."""

from __future__ import annotations

import ast
import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
import json
import logging
import re
import unicodedata
from typing import Any, Callable, Literal

from ..common import WorkspaceError
from ..providers.adapters import _extract_json_payload
from . import llm_bridge
from .blueprint_service import PropositionBlueprint
from .exam_blocks import _ANSWER, _EXPLANATION, _KEY_HEADING, numbered_exam_blocks
from .llm_bridge import ForgeRuntimeTarget
from .models import QualityMode, QuizQuestion
from .verification_sandbox import run_python_sandbox, run_sql_memory_sandbox

_LOGGER = logging.getLogger(__name__)
# Limit concurrent child processes without occupying the server's general-purpose workers.
_L2_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="forge-verifier")

_ANSWER_HEAD_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:\*\*)?(?:参考答案与解析|参考答案及解析|参考答案与评分标准|参考答案|答案与解析|试题解析)(?:\*\*)?\s*$"
)
_Q_NUM_LINE_RE = re.compile(
    r"^\s*(?:#{1,4}\s*)?(?:\*\*)?(?:第\s*(\d{1,3})\s*题(?:\*\*)?\s*[：:.、．]?|(\d{1,3})\s*(?:[.．](?!\d)|、)(?:\*\*)?)\s*(.*)$"
)
_CHOICE_OPT_RE = re.compile(r"^\s*([A-D])\s*[.、．)]\s*(.+)$")

_VERDICTS = ("ok", "answer", "explanation", "points", "stem", "uncertain")
_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {"reviews": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "question_number": {"type": "integer"},
                "verdict": {"type": "string", "enum": list(_VERDICTS)},
                "reason": {"type": "string"},
            },
            "required": ["question_number", "verdict", "reason"],
            "additionalProperties": False,
        },
    }},
    "required": ["reviews"],
    "additionalProperties": False,
}

_L2_CHECKS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "checks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question_number": {"type": "integer"},
                    "kind": {"type": "string", "enum": ["math", "python", "sql"]},
                    "claim_summary": {"type": "string"},
                    "code": {"type": "string"},
                    "expected_rows_json": {"type": "string"},
                },
                "required": ["question_number", "kind", "claim_summary", "code", "expected_rows_json"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["checks"],
    "additionalProperties": False,
}
_PATCH_BLOCK_RE = re.compile(
    r"<<<<<<<\s*SEARCH\s*\n([\s\S]*?)\n=======\s*\n([\s\S]*?)\n>>>>>>>\s*REPLACE",
    re.MULTILINE,
)

_MATH_CUE_RE = re.compile(
    r"(?:\\frac|\\int|\\sum|\\lim|\\sqrt|\\prod|\\det|\\begin\{(?:pmatrix|bmatrix|cases)\}|"
    r"求导|积分|极限|方差|期望|特征值|矩阵|行列式|概率|方程|解集|最大值|最小值|计算题)"
)
_PYTHON_CUE_RE = re.compile(
    r"(?:```(?:python|py)\b|\b(?:pandas|numpy|pd\.|np\.|df\.|\.iloc\[|\.loc\[|def\s+\w+\(|print\(|list\(|dict\(|range\()\b)",
    re.IGNORECASE,
)
_SQL_CUE_RE = re.compile(
    r"(?:```sql\b|\b(?:SELECT\s+.+\s+FROM|CREATE\s+TABLE|GROUP\s+BY|LEFT\s+JOIN|INNER\s+JOIN)\b)",
    re.IGNORECASE,
)


@dataclass
class VerificationIssue:
    question_number: int
    layer: Literal["L1_structure", "L2_sandbox", "L3_blind_critic"]
    summary: str
    evidence: str = ""
    verify_kind: str = "none"


@dataclass
class VerificationOutcome:
    quality_mode: QualityMode
    blueprint_used: bool = False
    l1_issues_found: int = 0
    l2_status: Literal["not_requested", "incomplete", "completed"] = "not_requested"
    l2_checks_run: int = 0
    l2_math_checks: int = 0
    l2_code_checks: int = 0
    l2_sql_checks: int = 0
    l2_failures: int = 0
    l3_status: Literal["not_requested", "incomplete", "completed"] = "not_requested"
    l3_critic_run: bool = False
    l3_critic_model: str | None = None
    l3_conflicts: int = 0
    repair_rounds: int = 0
    repaired_questions: list[int] = field(default_factory=list)
    remaining_issues: list[dict[str, Any]] = field(default_factory=list)
    passed: bool = True
    # Per-pass coverage, not part of persisted counters or public metadata.
    _checked: set[tuple[int, str]] = field(default_factory=set, init=False, repr=False)
    _reviewed: set[int] = field(default_factory=set, init=False, repr=False)
    _required_checks: set[tuple[int, str]] = field(default_factory=set, repr=False)
    _failed_calculations: dict[tuple[int, str], str] = field(default_factory=dict, repr=False)
    _quiz_proofs: dict[tuple[int, str], tuple[str, str] | None] = field(default_factory=dict, init=False, repr=False)
    # Empty value means requested but not verified. A positive result is
    # reusable only for the identical item, never for a disputed check.
    _quiz_checks: dict[tuple[int, str], str] = field(default_factory=dict, repr=False)
    _quiz_proposed: set[tuple[int, str]] = field(default_factory=set, init=False, repr=False)
    _quiz_expected: set[int] = field(default_factory=set, init=False, repr=False)

    _on_conflicts: Callable[[set[tuple[int, str]]], None] | None = field(default=None, repr=False)

    def require_no_conflicts(self, required_checks: set[tuple[int, str]] | None = None) -> None:
        # A missing check is distinct from an explicit unresolved contradiction.
        required_checks = self._required_checks.union(required_checks or ())
        covered = self._checked | {(number, "blind") for number in self._reviewed}
        if (required_checks and not required_checks <= covered) or any(
            issue.get("layer") in {"L2_sandbox", "L3_blind_critic"} for issue in self.remaining_issues
        ):
            if required_checks and any(
                kind in {"python", "math", "sql"} and (number, kind) not in self._failed_calculations
                for number, kind in required_checks - covered
            ):
                raise WorkspaceError(502, "forge_verification_conflict",
                                     "验算依据不明确，无法确认答案，未保存此次结果。请修改补充提示词后重新生成。")
            raise WorkspaceError(502, "forge_verification_conflict",
                                 "纠偏后仍有题目或答案存在冲突，未保存此次结果，请重新生成。")
        if self._quiz_expected - {n for n, _ in self._checked} or self._quiz_checks.keys() - self._checked:
            raise WorkspaceError(502, "forge_verification_conflict",
                                 "部分题目未完成必要验算，未保存此次结果。请重试，仍无法确认时请修改补充提示词重新生成。")

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "quality_mode": self.quality_mode,
            "blueprint_used": self.blueprint_used,
            "l1_issues_found": self.l1_issues_found,
            "l2_status": self.l2_status,
            "l2_checks_run": self.l2_checks_run,
            "l2_math_checks": self.l2_math_checks,
            "l2_code_checks": self.l2_code_checks,
            "l2_sql_checks": self.l2_sql_checks,
            "l2_failures": self.l2_failures,
            "l3_status": self.l3_status,
            "l3_critic_run": self.l3_critic_run,
            "l3_critic_model": self.l3_critic_model,
            "l3_conflicts": self.l3_conflicts,
            "repair_rounds": self.repair_rounds,
            "repaired_questions": list(self.repaired_questions),
            "remaining_issue_count": len(self.remaining_issues),
            "remaining_issues": self.remaining_issues[:12],
            "passed": self.passed,
        }

    def to_summary_dict(self) -> dict[str, Any]:
        return self.to_meta_dict()


def _parse_verification_object(text: str) -> dict[str, Any] | None:
    """Reject ambiguous JSON without dropping valid verdicts on unrelated questions."""
    def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        fields = dict(pairs)
        # Compare encoded values so true and 1 never count as identical.
        if len(fields) == len(pairs) or all(
            json.dumps(fields[key]) == json.dumps(value) for key, value in pairs
        ):
            return fields
        # Keep only a unique index. The missing verdict/check/answer makes
        # this row incomplete and prevents it from changing a question.
        numbers = [value for key, value in pairs if key == "question_number"]
        return {"question_number": numbers[0]} if len(numbers) == 1 else {}

    try:
        result = json.loads(_extract_json_payload(text), object_pairs_hook=unique_fields)
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def split_exam_body_and_answers(markdown: str) -> tuple[str, str]:
    """Split exam Markdown into (stems_body, trailing_answer_key) respecting CommonMark code fences."""
    lines = (markdown or "").splitlines()
    open_char: str | None = None
    open_len = 0
    split_idx: int | None = None
    for idx, ln in enumerate(lines):
        if open_char is None:
            m_open = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$", ln)
            if m_open:
                marker = m_open.group(1)
                info = m_open.group(2)
                if not (marker[0] == "`" and "`" in info):
                    open_char = marker[0]
                    open_len = len(marker)
                    continue
        else:
            if re.match(rf"^[ \t]{{0,3}}{re.escape(open_char)}{{{open_len},}}[ \t]*$", ln):
                open_char = None
                open_len = 0
            continue
        heading = re.match(r"^#{1,4}\s+(.+)", ln.strip())
        if _ANSWER_HEAD_RE.match(ln.strip()) or (heading and _KEY_HEADING.match(heading[1])):
            split_idx = idx
            break
    if split_idx is None:
        return markdown, ""
    return "\n".join(lines[:split_idx]).rstrip(), "\n".join(lines[split_idx:]).strip()


def strip_answers_for_blind_solve(markdown: str) -> str:
    """Remove trailing answer key AND inline `答案：`/`解析：` lines so blind Critic sees ONLY pure stems."""
    body, _ = split_exam_body_and_answers(markdown)
    out: list[str] = []
    open_char: str | None = None
    open_len = 0
    skipping_inline_ans = False
    for ln in body.splitlines():
        if open_char is None:
            m_open = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$", ln)
            if m_open:
                marker = m_open.group(1)
                info = m_open.group(2)
                if not (marker[0] == "`" and "`" in info):
                    open_char = marker[0]
                    open_len = len(marker)
                    if not skipping_inline_ans:
                        out.append(ln)
                    continue
        else:
            if re.match(rf"^[ \t]{{0,3}}{re.escape(open_char)}{{{open_len},}}[ \t]*$", ln):
                open_char = None
                open_len = 0
            if not skipping_inline_ans:
                out.append(ln)
            continue

        stripped = ln.strip()
        if _ANSWER.match(stripped) or _EXPLANATION.match(stripped) or re.match(r"^详解\s*[：:]", stripped):
            skipping_inline_ans = True
            continue
        if skipping_inline_ans:
            if _Q_NUM_LINE_RE.match(stripped) or stripped.startswith("## "):
                skipping_inline_ans = False
            else:
                continue
        inline = re.search(r"(?:\*\*)?(?:(?:参考答案|标准答案|答案|解析|详解)\s*(?:\*\*)?\s*[：:]|【(?:答案|解析|详解)】)", ln)
        if inline:
            if prefix := ln[:inline.start()].rstrip():
                out.append(prefix)
            skipping_inline_ans = True
            continue
        out.append(ln)
    return "\n".join(out).strip()


def _extract_numbered_blocks_outside_fences(text: str) -> dict[int, str]:
    """Extract {question_number: block_text} while ignoring lines inside fenced code blocks."""
    blocks: dict[int, list[str]] = {}
    cur_num: int | None = None
    open_char: str | None = None
    open_len = 0
    for ln in (text or "").splitlines():
        if open_char is None:
            m_open = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$", ln)
            if m_open:
                marker = m_open.group(1)
                info = m_open.group(2)
                if not (marker[0] == "`" and "`" in info):
                    open_char = marker[0]
                    open_len = len(marker)
                    if cur_num is not None:
                        blocks[cur_num].append(ln)
                    continue
        else:
            if re.match(rf"^[ \t]{{0,3}}{re.escape(open_char)}{{{open_len},}}[ \t]*$", ln):
                open_char = None
                open_len = 0
            if cur_num is not None:
                blocks[cur_num].append(ln)
            continue

        if ln.strip().startswith("## "):
            cur_num = None
            continue
        m_q = _Q_NUM_LINE_RE.match(ln)
        if m_q:
            num = int(m_q.group(1) or m_q.group(2))
            if 1 <= num <= 200 and num not in blocks:
                cur_num = num
                blocks[cur_num] = [ln]
                continue
        if cur_num is not None:
            blocks[cur_num].append(ln)
    return {k: "\n".join(v).strip() for k, v in blocks.items()}


# -------------------- L1: Structural Audit --------------------


def audit_exam_structure(
    markdown: str,
    *,
    answer_mode: str = "blank_plus_key",
) -> list[VerificationIssue]:
    """L1 fast deterministic structural integrity checks for exam Markdown."""
    issues: list[VerificationIssue] = []
    body, answer_sec = split_exam_body_and_answers(markdown)
    q_blocks = _extract_numbered_blocks_outside_fences(body)

    if answer_mode == "blank_plus_key":
        if not answer_sec:
            issues.append(
                VerificationIssue(
                    question_number=0,
                    layer="L1_structure",
                    summary="缺少文末「参考答案与解析」区块。",
                    evidence="blank_plus_key 模式要求在试卷末尾统一提供完整参考答案与解析。",
                )
            )
        else:
            a_blocks = _extract_numbered_blocks_outside_fences(answer_sec)
            for qn in sorted(q_blocks.keys()):
                if qn not in a_blocks:
                    issues.append(
                        VerificationIssue(
                            question_number=qn,
                            layer="L1_structure",
                            summary=f"第 {qn} 题在参考答案区缺失对应答案与解析。",
                            verify_kind="missing_key",
                            evidence=f"题干存在第 {qn} 题，但文末参考答案区未找到题号 {qn}。",
                        )
                    )

    seen_stems: dict[str, int] = {}
    for qn, blk in sorted(q_blocks.items()):
        # Check choice option completeness when A./B. options exist
        opts = [m.group(1) for ln in blk.splitlines() for m in [_CHOICE_OPT_RE.match(ln)] if m]
        if opts:
            if len(opts) < 4 or set(opts[:4]) != {"A", "B", "C", "D"}:
                issues.append(
                    VerificationIssue(
                        question_number=qn,
                        layer="L1_structure",
                        summary=f"第 {qn} 题选择题选项不完整或标号重复（检测到：{', '.join(opts)}）。",
                        evidence=blk[:240],
                    )
                )
        # Check obvious placeholder shortcuts
        if re.search(r"(?:TODO|待补充|此处省略|略去不写|请自行填写)", blk):
            issues.append(
                VerificationIssue(
                    question_number=qn,
                    layer="L1_structure",
                    summary=f"第 {qn} 题包含未完成的占位省略文本。",
                    evidence=blk[:240],
                )
            )
        norm = re.sub(r"\s+", "", blk)
        if len(norm) >= 24:
            if norm in seen_stems:
                issues.append(
                    VerificationIssue(
                        question_number=qn,
                        layer="L1_structure",
                        summary=f"第 {qn} 题与第 {seen_stems[norm]} 题题干与选项高度重复。",
                        evidence=blk[:200],
                    )
                )
            else:
                seen_stems[norm] = qn
    return issues


def audit_quiz_structure(questions: list[QuizQuestion]) -> list[VerificationIssue]:
    """L1 fast deterministic structural integrity checks for interactive quiz questions."""
    issues: list[VerificationIssue] = []
    seen_stems: dict[str, list[tuple[int, set[str]]]] = {}
    for idx, q in enumerate(questions):
        qnum = idx + 1
        if not q.stem.strip():
            issues.append(VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题题干为空。"))
        if not q.explanation.strip():
            issues.append(VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题缺少解析。", verify_kind="explanation"))
        if q.type == "single_choice":
            if len(q.options) < 4:
                issues.append(
                    VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题单选题选项不足 4 个（当前 {len(q.options)} 个）。")
                )
            ans = str(q.answer or "").strip().upper()
            valid_letters = {chr(65 + i) for i in range(len(q.options))}
            if ans not in valid_letters:
                issues.append(
                    VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题单选题答案 `{q.answer}` 不在有效选项中。", verify_kind="answer")
                )
        elif q.type == "multiple_choice":
            ans_list = q.answer if isinstance(q.answer, list) else []
            valid_letters = {chr(65 + i) for i in range(len(q.options))}
            if not ans_list or any(str(a).strip().upper() not in valid_letters for a in ans_list):
                issues.append(
                    VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题多选题答案 `{q.answer}` 无效。", verify_kind="answer")
                )
        elif q.type == "true_false":
            if not isinstance(q.answer, bool):
                issues.append(
                    VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题判断题答案必须为布尔值，实际为 `{q.answer}`。", verify_kind="answer")
                )
        elif q.type == "short_answer":
            if q.options or not isinstance(q.answer, str) or not q.answer.strip():
                issues.append(VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题简答参考答案或选项格式错误。", verify_kind="answer"))
        elif q.type == "fill_blank":
            if not str(q.answer or "").strip():
                issues.append(VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题填空题答案为空。", verify_kind="answer"))

        norm_stem = re.sub(r"\s+", "", q.stem)
        opt_bodies = {
            re.sub(r"^\s*[A-F]\s*[.、．:：）)]\s*", "", re.sub(r"\s+", "", o), flags=re.I)
            for o in q.options
            if str(o).strip()
        }
        stem_key = f"{q.type}:{norm_stem}"
        if len(norm_stem) >= 20:
            prior = seen_stems.setdefault(stem_key, [])
            dup_num = next(
                (
                    prev_num
                    for prev_num, prev_opts in prior
                    if not prev_opts or not opt_bodies or prev_opts <= opt_bodies or opt_bodies <= prev_opts
                ),
                None,
            )
            if dup_num is not None:
                issues.append(
                    VerificationIssue(qnum, "L1_structure", f"第 {qnum} 题与第 {dup_num} 题题干和选项重复。")
                )
            else:
                prior.append((qnum, opt_bodies))
    return issues


# -------------------- L2: Deterministic SymPy / Python / SQL Sandbox Verification --------------------


def _quiz_comparison_value(question: dict[str, Any]) -> Any:
    """Resolve the displayed answer, not the choice letter or an LLM's claim_summary."""
    from .quiz_service import _option_indices

    answer = question["answer"]
    kind = question["type"]
    if kind not in ("single_choice", "multiple_choice"):
        return answer
    options = question["options"]
    indices = _option_indices(kind, options, answer)
    values = [re.sub(r"^\s*[A-F]\s*[.、．:：）)]\s*", "", options[i], flags=re.I).strip()
              for i in sorted(indices)]
    if kind == "single_choice":
        return values[0] if len(values) == 1 else None
    return values if isinstance(answer, list) and len(values) == len(answer) else None


def _quiz_calculation(code: str) -> tuple[str, Any] | None:
    """Identify a calculation separately from its claimed value. Never run code in the host."""
    try:
        body = ast.parse(code).body
        match body:
            case [*setup, ast.Assert(test=ast.Compare(
                left=expr, ops=[ast.Eq()], comparators=[ast.Constant(value=claim)]
            ))]:
                pass
            case [*setup, ast.Assign(targets=[ast.Subscript(
                value=ast.Name(id="__VERIFY_RESULT__"), slice=ast.Constant(value="computed")
            )], value=expr)]:
                claim = None
                # The copied stem is metadata, never evidence of the calculation.
                for i, stmt in enumerate(setup):
                    match stmt:
                        case ast.Assign(targets=[ast.Subscript(
                            value=ast.Name(id="__VERIFY_RESULT__"), slice=ast.Constant(value="stem")
                        )], value=ast.Constant()):
                            setup.pop(i)
                            break
            case _:
                return None
        # Accept one unambiguous temporary. Hash its defining expression,
        # never the name, which a neighboring question could reuse.
        if setup:
            match setup, expr:
                case [ast.Assign(targets=[ast.Name(id=name)], value=value)], ast.Name(id=ref) if ref == name:
                    expr = value
                case _:
                    return None
        if not isinstance(expr, ast.BinOp) or any(
            not isinstance(node, (ast.BinOp, ast.operator, ast.UnaryOp, ast.unaryop, ast.Constant))
            for node in ast.walk(expr)
        ):
            return None
        return hashlib.sha256(ast.dump(expr).encode()).hexdigest(), claim
    except (SyntaxError, ValueError, RecursionError):
        return None


def _quiz_sql_digest(query: str) -> str:
    # Normalize only simple arithmetic SELECTs. Preserve quoted text,
    # comments, identifiers and multi-statement scripts byte-for-byte.
    if (re.fullmatch(r"select\b(?:\b(?:select|from)\b|[0-9+*/(),\s-])+", query, re.I | re.ASCII)
            and "--" not in query and "/*" not in query):
        # Peel only parentheses enclosing the entire arithmetic projection.
        # Keep internal grouping, operator order and the full source intact.
        parts = re.fullmatch(
            r"select\s+([0-9()+*/ \t-]{1,80})(\s+from\s+\(\s*select\s+1\s*\))?", query, re.I | re.ASCII,
        )
        if parts:
            expr = parts[1].strip()
            while expr.startswith("(") and expr.endswith(")"):
                depth = 0
                for char in expr[:-1]:
                    depth += (char == "(") - (char == ")")
                    if depth == 0:
                        break
                if depth != 1:
                    break
                expr = expr[1:-1].strip()
            query = "select " + expr + (parts[2] or "")
        query = " ".join(re.findall(r"\w+|\S", query.lower()))
    return hashlib.sha256(query.encode()).hexdigest()


def _quiz_result_matches(question: dict[str, Any], actual: Any) -> bool:
    expected = _quiz_comparison_value(question)
    if isinstance(expected, bool):
        return actual is expected
    if isinstance(expected, list):
        return (isinstance(actual, list) and all(isinstance(v, str) for v in actual)
                and sorted(actual) == sorted(expected))
    if type(actual) is int and isinstance(expected, str) and len(expected) == 1:
        # A scalar SQL result may be displayed as a Chinese numeral.
        if "\u4e00" <= expected <= "\u9fff":
            return unicodedata.numeric(expected, None) == actual
    return (isinstance(expected, str) and bool(expected.strip())
            and type(actual) in (str, int, float) and str(actual) == expected.strip())


def _quiz_target(question: dict[str, Any], kind: str) -> tuple[str, str] | None:
    """Read a whole, context-free arithmetic question. Never search for an expression inside prose."""
    if question["type"] != "single_choice":
        return None
    stem = re.sub(r"^新题[一二三四五六七八九十百零\d]+。\s*", "", question["stem"].strip())
    if kind == "sql":
        # Isolate the entire projection and source before comparing the SQL.
        # Only the per-row question permits omitting a table-independent source.
        start = re.search(r"(?<![A-Za-z0-9_])SELECT\s+", stem, re.I)
        if not start or not re.fullmatch(
            r"(?:SQL|计算题|中|执行|查询|[：:，,\s])*", stem[:start.start()], re.I
        ):
            return None
        suffix = re.search(r"(的唯一(?:返回)?值是多少|返回什么值|对每一行返回几)？$", stem)
        if not suffix:
            return None
        sql = stem[start.end():suffix.start()].strip()
        if "--" in sql or "/*" in sql:
            return None
        if suffix[1] == "对每一行返回几":
            row = re.fullmatch(r"([0-9()+*/ \t-]{1,80})\s+FROM\s+[a-z_]\w*", sql, re.I | re.ASCII)
            if not row:
                return None
            sql = row[1].strip()
        elif not re.fullmatch(r"[0-9()+*/ \t-]{1,80}(?:\s+FROM\s+\(\s*SELECT\s+1\s*\))?", sql, re.I):
            return None
        query = "SELECT " + sql
        return _quiz_sql_digest(query), query
    match = re.fullmatch(
        r"Python\s*(?:计算题，)?执行\s*print\(([0-9()+* \t-]{1,80})\)\s*"
        r"(?:时会输出哪个整数|输出多少|的输出是多少)？", stem,
    )
    if not match and kind == "math":
        match = re.fullmatch(r"计算题，求\s*([0-9()+* \t-]{1,80})\s*的(?:值|结果)[。？?]", stem)
        if not match:
            match = re.fullmatch(r"计算题，求\s*([0-9]+\s*减去\s*[0-9]+)\s*的差[。？?]", stem)
    if not match or "**" in stem:
        return None
    code = "__VERIFY_RESULT__['computed'] = " + match[1].replace("减去", "-").strip()
    calculation = _quiz_calculation(code)
    return (calculation[0], code) if calculation else None


def _quiz_proof(question: dict[str, Any], kind: str) -> tuple[str, str] | None:
    """Bind a server-derived target to its sandbox result and one unambiguous option."""
    target = _quiz_target(question, kind)
    if not target:
        return None
    digest, code = target
    if kind == "sql":
        result = run_sql_memory_sandbox(code, timeout_seconds=4.0)
        rows = result.payload.get("rows")
        if not result.ok or not rows or len(rows) != 1 or len(rows[0]) != 1:
            return None
        actual = rows[0][0]
    else:
        result = run_python_sandbox(code, timeout_seconds=5.0)
        if not result.ok:
            return None
        actual = result.payload.get("computed")
    if type(actual) is not int:
        return None
    labels = []
    for label in "ABCD":
        value = _quiz_comparison_value(dict(question, answer=label))
        if not value or not re.fullmatch(r"-?[0-9]{1,80}|[零一二三四五六七八九十]", value):
            return None
        if (unicodedata.numeric(value, None) if len(value) == 1 else int(value)) == actual:
            labels.append(label)
    return (digest, labels[0]) if len(labels) == 1 else None


def _detect_verifiable_modalities(
    text: str,
    blueprint: PropositionBlueprint | None = None,
) -> set[str]:
    """Detect whether content actually needs math/python/sql sandbox verification (0ms skip for pure prose)."""
    needed: set[str] = set()
    if blueprint is not None:
        for it in blueprint.items:
            if it.verify_kind in ("math", "python", "sql"):
                needed.add(it.verify_kind)
    if _MATH_CUE_RE.search(text or ""):
        needed.add("math")
    if _PYTHON_CUE_RE.search(text or ""):
        needed.add("python")
    if _SQL_CUE_RE.search(text or ""):
        needed.add("sql")
    return needed


async def _run_l2_sandbox_verification(
    content_for_check: str,
    modalities: set[str],
    target: ForgeRuntimeTarget,
    outcome: VerificationOutcome,
    *,
    max_checks: int = 12,
    quiz_methods: dict[int, set[str]] | None = None,
) -> list[VerificationIssue]:
    """Generate compact deterministic verification scripts for math/python/sql items & run in isolated sandbox."""
    if not modalities:
        return []

    outcome._checked.clear()
    outcome._quiz_proofs.clear()
    outcome.l2_status = "incomplete"
    from ...cloud import policy
    if policy.CLOUD and not policy.PERSONAL:
        return []
    mod_list = ", ".join(sorted(modalities))
    sys_prompt = (
        "你是严谨的自动化命题验算工程师。请阅读下面试题与参考答案，**仅针对涉及数学计算推导、Python/NumPy/Pandas 代码运行输出或边界行为、或 SQL 查询的题目**，"
        "编写极简、完全自包含的验算脚本，以单个合法 JSON 对象输出：\n"
        '{"checks":[{"question_number":1,"kind":"math|python|sql","claim_summary":"原答案核心结论","code":"验算脚本","expected_rows_json":"非SQL填空字符串"}]}\n'
        "严格规范：\n"
        "1. 纯概念论述/记忆题不要生成脚本（checks 可为空数组）。\n"
        "2. kind='math'：使用 `import sympy as sp` 独立计算题干数学结果，并用 `assert sp.simplify(computed - claimed) == 0, f'FAIL: computed={computed}, claimed={claimed}'` 校验原参考答案是否正确。\n"
        "3. kind='python'：直接构造题干中的真实数据/变量（可用 `pandas`/`numpy`/`math`/`re` 等纯内存库，禁止文件/网络/os/sys），真实执行题干代码，核验原答案声称的输出或异常（若实际输出或异常与原答案不符，必须用 `assert False, f'FAIL: actual=..., claimed=...'` 暴露！）。\n"
        "4. kind='sql'：code 直接写标准 SQLite DDL + INSERT 示例数据 + 查询 SELECT 语句（无需 Python 包装），expected_rows_json 填原答案声称的查询结果二维数组的 JSON 字符串，不能用自行计算结果替代。只核对确定顺序或已排序的结果，无法确定则填空字符串。\n"
        f"5. 最多输出 {max_checks} 条高价值验算脚本；禁止任何文件读写或网络调用。"
    )
    rechecks = {(n, kind) for n, kind in outcome._required_checks if kind in ("python", "math")}
    quiz = None
    if content_for_check.lstrip().startswith("["):
        try:
            quiz = json.loads(content_for_check)
        except ValueError:
            pass
    prompt_content = content_for_check
    if rechecks and isinstance(quiz, list):
        disputed = {n for n, _ in rechecks}
        prompt_content = json.dumps([
            {k: v for k, v in row.items() if k not in ("answer", "explanation")} if n in disputed else row
            for n, row in enumerate(quiz, 1)
        ], ensure_ascii=False)
        sys_prompt += (
            "\n以下测验题有未解决的验算冲突，请优先按指定方式独立复算："
            + "、".join(f"第{n}题 {kind}" for n, kind in sorted(rechecks))
            + "。这些题已隐藏参考答案，请独立求解，按顺序写入 __VERIFY_RESULT__['stem'] = 原题干全文，"
            "__VERIFY_RESULT__['computed'] = 实际计算表达式。简单算式只写这两行，直接代入原式，不得填常量或只打印。"
            "单选返回选项内容而非字母，多选返回所选内容的字符串列表，判断返回布尔值，其他返回答案文本。"
        )
    user_prompt = (
        f"本套试题检测到的可验算模态：{mod_list}\n\n"
        f"## 完整试题与参考答案\n{prompt_content[:24_000]}"
    )

    try:
        l2_plan = llm_bridge.plan_forge_execution(
            target,
            task_profile="short_structured",
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            estimated_content_tokens=2600,
            step_max_tokens=12288,
            timeout_seconds=240.0,
        )
        with llm_bridge.bind_forge_execution_plan(l2_plan):
            res = await llm_bridge.call_forge_llm_with_runtime(
                target,
                system_instructions=sys_prompt,
                user_prompt=user_prompt,
                json_schema=_L2_CHECKS_JSON_SCHEMA,
                schema_name="forge_l2_sandbox_scripts",
                timeout_seconds=l2_plan.timeout_seconds,
                generation_params=l2_plan.to_generation_params(),
            )
        parsed = None if res.truncated else _parse_verification_object(res.text)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if llm_bridge.is_fatal_batch_error(exc):
            raise
        _LOGGER.warning("L2 verification script synthesis failed: %s", type(exc).__name__)
        return []

    checks = parsed.get("checks") if isinstance(parsed, dict) else None
    if not isinstance(checks, list) or not checks:
        return []

    issues: list[VerificationIssue] = []
    loop = asyncio.get_running_loop()
    completed = 0
    if isinstance(quiz, list):
        numbers = set(range(1, len(quiz) + 1))
    else:
        body, _ = split_exam_body_and_answers(content_for_check)
        numbers = set(_extract_numbered_blocks_outside_fences(body)) or {1}
    selected_checks = checks[:max_checks]
    unavailable: set[tuple[int, str]] = set()
    if isinstance(quiz, list):
        # Count obligations before filtering, including the part over budget.
        # A proposed method cannot grant itself permission to execute.
        for index, item in enumerate(checks):
            if not isinstance(item, dict):
                continue
            number, method = item.get("question_number"), item.get("kind")
            if type(number) is not int or number not in numbers or method not in ("math", "python", "sql"):
                continue
            key = (number, method)
            outcome._quiz_proposed.add(key)
            outcome._quiz_checks[key] = ""
            if (index >= max_checks or method not in modalities
                    or (quiz_methods is not None and method not in quiz_methods[number])
                    or not isinstance(item.get("code"), str) or not item["code"].strip()):
                unavailable.add(key)
        if outcome._on_conflicts and outcome._quiz_checks:
            outcome._on_conflicts(set())

    def record_conflict(number: int, method: str, digest: str | None) -> None:
        key = (number, method)
        if isinstance(quiz, list):
            # Merge each failure, whether in one batch, a repair or a later retry.
            # A required check without a digest is permanently ambiguous for
            # this candidate. Repetition cannot turn it back into a unique one.
            outcome._checked.discard(key)
            proof = outcome._quiz_proofs.get(key)
            if not proof or proof[0] != digest:
                digest = None
            if key not in outcome._required_checks:
                outcome._required_checks.add(key)
                if digest:
                    outcome._failed_calculations[key] = digest
            elif key in outcome._failed_calculations and outcome._failed_calculations[key] != digest:
                del outcome._failed_calculations[key]
            else:
                return
        if outcome._on_conflicts:
            outcome._on_conflicts({key})

    for item in selected_checks:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        code = item.get("code")
        qnum = item.get("question_number")
        if kind not in ("math", "python", "sql") or not isinstance(code, str) or not code.strip():
            continue
        if (type(qnum) is not int or qnum not in numbers or kind not in modalities
                or (quiz_methods is not None and kind not in quiz_methods[qnum])):
            continue
        code = code.strip()
        claim = str(item.get("claim_summary") or "").strip()[:200]
        key = (qnum, kind)
        if isinstance(quiz, list) and key not in outcome._quiz_proofs:
            outcome._quiz_proofs[key] = await loop.run_in_executor(
                _L2_EXECUTOR, _quiz_proof, quiz[qnum - 1], kind,
            )

        outcome.l2_checks_run += 1
        if kind == "math":
            outcome.l2_math_checks += 1
            run_check = partial(run_python_sandbox, code, timeout_seconds=5.0)
        elif kind == "python":
            outcome.l2_code_checks += 1
            run_check = partial(run_python_sandbox, code, timeout_seconds=6.0)
        else:
            outcome.l2_sql_checks += 1
            run_check = partial(run_sql_memory_sandbox, code, timeout_seconds=4.0)
        run_res = await loop.run_in_executor(_L2_EXECUTOR, run_check)

        # Incomplete execution cannot establish an issue in the generated answer.
        if run_res.blocked_reason or run_res.timed_out or run_res.exception_type in {
            "SyntaxError", "SandboxOutputError", "SandboxRuntimeError", "PermissionError",
            "SandboxIsolationError", "MemoryError",
        }:
            unavailable.add(key)
            continue

        calculation = None
        if kind == "sql" and run_res.ok:
            # A successful SELECT alone says nothing about the claimed result.
            try:
                expected = json.loads(item.get("expected_rows_json") or "")
            except (TypeError, ValueError):
                unavailable.add(key)
                continue
            rows = run_res.payload.get("rows")
            if (not isinstance(expected, list) or not all(isinstance(row, list) for row in expected)
                    or not run_res.payload.get("columns") or not isinstance(rows, list) or len(rows) >= 100):
                unavailable.add(key)
                continue
            query = code.rstrip(";").strip()
            sql_digest = _quiz_sql_digest(query)
            if rows != expected:
                completed += 1
                outcome.l2_failures += 1
                record_conflict(qnum, kind, sql_digest)
                issues.append(VerificationIssue(
                    qnum, "L2_sandbox", "SQL 查询结果与原答案不一致。",
                    f"声称 {str(expected)[:180]}，实际 {str(rows)[:180]}", "sql",
                ))
                continue
            if isinstance(quiz, list):
                value = (rows[0][0] if len(rows) == 1 and len(rows[0]) == 1
                         else json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
                calculation = sql_digest, value
        if not run_res.ok and run_res.exception_type != "AssertionError":
            unavailable.add(key)
            continue
        stdout_fail = "FAIL:" in (run_res.stdout or "")
        mismatch = False
        if run_res.ok and not stdout_fail and isinstance(quiz, list):
            # Examine successful results from the very first check. The set
            # used to build the prompt predates all evidence in this batch.
            question = quiz[qnum - 1]
            proof = outcome._quiz_proofs[key]
            explicit = False
            if kind != "sql":
                comparison = _quiz_calculation(code)
                if run_res.payload.get("stem") == question["stem"] and "computed" in run_res.payload:
                    value = run_res.payload["computed"]
                    if _valid_blind_answer(value) or type(value) in (int, float):
                        calculation = (comparison[0] if comparison else None), value
                        explicit = True
                elif comparison and not run_res.payload and comparison[1] is not None:
                    calculation = comparison
            if calculation:
                digest, actual = calculation
                matches = _quiz_result_matches(question, actual)
                full = proof and digest == proof[0]
                if not full:
                    # A successful step cannot disprove the independently
                    # verified final answer, even if a distractor equals it.
                    competing = question["type"] == "single_choice" and any(
                        _quiz_result_matches(dict(question, answer=label), actual) for label in "ABCD"
                    )
                    if not matches and (explicit or (competing and not proof)):
                        record_conflict(qnum, kind, None)
                    elif key not in outcome._required_checks and proof and proof[1] != question["answer"]:
                        record_conflict(qnum, kind, proof[0])
                    completed += 1
                    continue
                if not matches or proof[1] != question["answer"]:
                    if key in outcome._required_checks and (
                        not explicit or outcome._failed_calculations.get(key) != digest
                    ):
                        record_conflict(qnum, kind, digest)
                        continue
                    mismatch = True
                elif key in outcome._required_checks and outcome._failed_calculations.get(key) != digest:
                    continue
            else:
                unavailable.add(key)
                continue
        if run_res.ok and not stdout_fail and not mismatch:
            outcome._checked.add((qnum, kind))
        else:
            outcome.l2_failures += 1
            if isinstance(quiz, list) and run_res.exception_type == "AssertionError":
                calculation = _quiz_calculation(code)
            record_conflict(qnum, kind, calculation[0] if calculation else None)
            ev_parts = []
            if mismatch:
                ev_parts.append(f"独立复算结果：{str(actual)[:180]}，与当前答案不一致。")
            if run_res.exception_type:
                ev_parts.append(f"{run_res.exception_type}: {run_res.exception_message}")
            if run_res.stdout.strip():
                ev_parts.append(f"stdout: {run_res.stdout.strip()[:400]}")
            evidence = " | ".join(ev_parts) or "验算断言未通过"
            issues.append(
                VerificationIssue(
                    question_number=qnum,
                    layer="L2_sandbox",
                    verify_kind=kind,
                    summary=f"第 {qnum} 题（{kind}）本地确定性验算发现答案与真实计算/运行结果矛盾（原声称：{claim}）。",
                    evidence=evidence,
                )
            )
        completed += 1
    if isinstance(quiz, list):
        outcome._checked.difference_update(unavailable)
    if completed == len(selected_checks) == len(checks) and len(content_for_check) <= 24_000:
        outcome.l2_status = "completed"
    return issues


# -------------------- L3: Independent Blind Critic & Solve --------------------


def _critic_rows(data: Any, key: str) -> dict[int, dict[str, Any]] | None:
    rows = data.get(key) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None

    by_number: dict[int, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        number = row.get("question_number")
        if isinstance(number, str) and re.fullmatch(r"[0-9]{1,3}", number):
            number = int(number)
        if type(number) is not int or number < 1 or number in by_number:
            return None
        by_number[number] = row
    return by_number


def _valid_blind_answer(answer: Any) -> bool:
    if isinstance(answer, str):
        return bool(answer.strip())
    if isinstance(answer, list):
        return bool(answer) and all(isinstance(item, str) and item.strip() for item in answer)
    return isinstance(answer, bool)


async def _run_l3_blind_critic_exam(
    markdown: str,
    critic_target: ForgeRuntimeTarget,
    outcome: VerificationOutcome,
    review_target: ForgeRuntimeTarget | None = None,
) -> list[VerificationIssue]:
    """Independent blind solve on answer-stripped exam stems, then compare against original answers."""
    outcome._reviewed.clear()
    outcome.l3_status = "incomplete"
    stems_only = strip_answers_for_blind_solve(markdown)
    _, answer_sec = split_exam_body_and_answers(markdown)
    question_numbers = set(_extract_numbered_blocks_outside_fences(stems_only))
    if not question_numbers:
        return []

    comparison_text = answer_sec or markdown
    reference_blocks = _extract_numbered_blocks_outside_fences(comparison_text)
    reference_present = question_numbers <= reference_blocks.keys()
    if reference_present and not answer_sec:
        reference_present = all(
            _ANSWER.search(reference_blocks[number])
            for number in question_numbers
        )

    outcome.l3_critic_run = True
    outcome.l3_critic_model = critic_target.display_label

    # Step 1: Blind solve with ZERO access to original reference answers
    blind_sys = (
        "你是独立盲解审题专家。你看不到原参考答案，请严格按学科规范独立解答以下所有题目（选择题只填写选项字母），检查题目要求是否明确、条件是否足够。按题型判断答案数量，开放题只需给出一种合理解法，多种合理观点本身不是缺陷。\n"
        "输出单个合法 JSON 对象：\n"
        '{"solved":[{"question_number":1,"blind_answer":"你的独立简明答案","stem_flaw":"若题干无缺陷留空字符串，否则写清缺陷"}]}'
    )
    try:
        blind_user = stems_only[:20_000]
        from .grounding import resolve_target_grounding_budget
        from .quiz_budget import quiz_request
        blind_budget = resolve_target_grounding_budget(critic_target, 24, 10000, budget_tier="standard",
                                                        tool_kind="exam_paper")
        blind_plan = llm_bridge.plan_forge_execution(
            critic_target,
            task_profile="medium_content",
            system_instructions=blind_sys,
            user_prompt=blind_user,
            estimated_content_tokens=3600,
            step_max_tokens=16384,
            timeout_seconds=300.0,
        )
        with quiz_request(blind_budget), llm_bridge.bind_forge_execution_plan(blind_plan):
            blind_res = await llm_bridge.call_forge_llm_with_runtime(
                critic_target,
                system_instructions=blind_sys,
                user_prompt=blind_user,
                schema_name="forge_l3_blind_solve",
                timeout_seconds=blind_plan.timeout_seconds,
                generation_params=blind_plan.to_generation_params(),
            )
        blind_parsed = None if blind_res.truncated else _parse_verification_object(blind_res.text)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if llm_bridge.is_fatal_batch_error(exc):
            raise
        _LOGGER.warning("L3 blind critic solve failed: %s", exc)
        return []

    solutions = _critic_rows(blind_parsed, "solved")
    if not solutions:
        return []

    # A blind note is evidence for reconciliation, never a final verdict.
    issues: list[VerificationIssue] = []
    if (
        reference_present
        and solutions.keys() == question_numbers
        and all(_valid_blind_answer(item.get("blind_answer")) for item in solutions.values())
        and len(stems_only) <= 20_000
        and len(solutions) <= 40
        and len(comparison_text) <= 14_000
    ):
        cmp_sys = (
            "你负责独立复核原卷。盲解可能出错，仅供参考，不得因答案不同直接判错。逐题核对：\n"
            "① 根据题型检查条件、可作答性和答案数量。开放题接受多种合理答案，核对任务与评分依据。"
            "② 检查标准答案及等价表达。③ 单独检查解析与各选项的理由。涉及计算时独立复算，"
            "对必要条件、充分条件和绝对判断尝试反例。④ 分别核对显式分值，区分示例、评分规则、分项与小计，不把不同口径的分数相加。\n"
            "仅在能给出具体依据时判错，证据不足用 uncertain。每题只返回 question_number、verdict、reason 三个字段，每个字段仅写一次。"
            "verdict 取 ok（原卷正确）、stem（题干错误）、answer（标准答案错误）、"
            "explanation（推理或归因错误）、points（分值错误）、uncertain（不确定）。"
            "reason 简述错误与依据，正确则留空。只输出一个 JSON 对象，reviews 数组包含所有题目的裁定。"
        )
        # Only the second stage sees the reference. It also needs each distractor and premise.
        context = f"## 原题与选项\n{stems_only}\n\n" if answer_sec else ""
        cmp_user = (
            f"{context}"
            f"## 独立盲解答案\n{json.dumps(list(solutions.values()), ensure_ascii=False)}\n\n"
            f"## 原卷参考答案\n{comparison_text}"
        )
        try:
            cmp_plan = llm_bridge.plan_forge_execution(
                review_target or critic_target,
                task_profile="short_structured",
                system_instructions=cmp_sys,
                user_prompt=cmp_user,
                estimated_content_tokens=2600,
                step_max_tokens=12288,
                timeout_seconds=240.0,
            )
            with llm_bridge.bind_forge_execution_plan(cmp_plan):
                cmp_res = await llm_bridge.call_forge_llm_with_runtime(
                    review_target or critic_target,
                    system_instructions=cmp_sys,
                    user_prompt=cmp_user,
                    schema_name="forge_l3_reconcile",
                    json_schema=_REVIEW_SCHEMA,
                    timeout_seconds=cmp_plan.timeout_seconds,
                    generation_params=cmp_plan.to_generation_params(),
                )
            cmp_parsed = None if cmp_res.truncated else _parse_verification_object(cmp_res.text)
            reviews = _critic_rows(cmp_parsed, "reviews")
            if reviews and reviews.keys() <= question_numbers:
                complete = reviews.keys() == question_numbers
                for qnum, review in reviews.items():
                    verdict = review.get("verdict")
                    reason = review.get("reason")
                    if (verdict not in _VERDICTS or verdict == "uncertain" or not isinstance(reason, str)
                            or (verdict != "ok" and not reason.strip())):
                        complete = False
                        continue
                    if verdict == "ok":
                        outcome._reviewed.add(qnum)
                        continue
                    issues.append(VerificationIssue(
                        question_number=qnum, layer="L3_blind_critic", verify_kind=verdict,
                        summary=f"第 {qnum} 题复核发现实质冲突（{verdict}）。",
                        evidence=reason.strip()[:500],
                    ))
                if complete:
                    outcome.l3_status = "completed"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if llm_bridge.is_fatal_batch_error(exc):
                raise
            _LOGGER.warning("L3 exam reconciliation failed: %s", exc)
    outcome.l3_conflicts += len(issues)
    return issues


_NEGATED_STEM_RE = re.compile(
    r"不正确|错误的是|不属于|不是|除了|无关|不能|不会|不包括|不可能|说法错误|哪项错|以下错|\b(?:incorrect|false|not|except)\b",
    re.IGNORECASE,
)
_VALUE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.])-?\d+(?:\.\d+)?(?:\s*(?:%|‰|kHz|MHz|GHz|Hz|KB|MB|GB|TB|k字节|字节|bits|bit|B|ms|毫秒|分钟|小时|秒|s|mm|cm|km|kg|mol|m|g|天|次|个|位|页|层|级|度|V|A|W|Ω))?",
    re.IGNORECASE,
)
_FILL_FACT_RE = re.compile(
    r"(?:默认|最大|最小|至少|至多|共计?|标准|通常)?[^\n。；;，,]{0,24}(?:为|是|等于|=|约)\s*(-?\d+(?:\.\d+)?(?:\s*(?:%|‰|kHz|MHz|GHz|Hz|KB|MB|GB|TB|k字节|字节|bits|bit|B|ms|毫秒|分钟|小时|秒|s|mm|cm|km|kg|m|g|天|次|个|位|页|层|级|度|V|A|W|Ω))?)",
    re.IGNORECASE,
)
_TF_SKIP_RE = re.compile(
    r"并非|不等|大于|小于|超过|高于|低于|少于|多于|至少|至多|不少于|不多于|不超过|不低于|以上|以下|之间|范围|不大于|不小于|约|左右|大约|[<>≤≥≠]|~",
    re.IGNORECASE,
)
_UNIT_ALIASES: dict[str, tuple[str, ...]] = {
    "b": ("b", "字节", "byte", "bytes"),
    "字节": ("字节", "b", "byte", "bytes"),
    "kb": ("kb", "kib", "k字节", "千字节"),
    "k字节": ("k字节", "kb", "kib", "千字节"),
    "mb": ("mb", "mib", "m字节", "兆字节"),
    "gb": ("gb", "gib", "g字节"),
    "tb": ("tb", "tib", "t字节"),
    "s": ("s", "秒", "sec", "secs"),
    "秒": ("秒", "s", "sec", "secs"),
    "ms": ("ms", "毫秒"),
    "毫秒": ("毫秒", "ms"),
    "bit": ("bit", "bits", "位"),
    "bits": ("bits", "bit", "位"),
    "位": ("位", "bit", "bits"),
}
_EXPLAIN_CHOICE_CONCL_RE = re.compile(
    r"(?:正确\s*答案|标准\s*答案|参考\s*答案|故\s*选|因此\s*选|所以\s*选|应\s*选|选\s*项)\s*(?:为|是|：|:)?\s*([A-D])(?![A-Za-z0-9])"
)
_SOURCE_EXPLICIT_KEY_RE = re.compile(
    r"(?:【\s*(?:参考|标准|正确)?答案\s*】|(?:参考|标准|正确)?答案\s*[：:])\s*([A-D]|正确|错误|true|false|-?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_SUBJECT_STOPWORDS = frozenset({
    "下列", "以下", "关于", "说法", "正确", "的是", "哪个", "哪项", "多少", "什么", "属于",
    "中", "的", "是", "为", "有", "与", "和", "在", "对", "可", "能", "会", "可以", "一般",
    "默认", "通常", "大小", "数值", "结果", "值为", "等于",
})


def _extract_subject_tokens(text: str) -> set[str]:
    cleaned = re.sub(r"[？?。，,、；;：:（）()\[\]【】\"'“”‘’]+", " ", str(text or ""))
    tokens: set[str] = set()
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_+#.-]{1,24}", cleaned):
        lw = word.lower()
        if lw not in {"the", "and", "for", "with", "that", "this", "what", "which", "is", "are", "of", "in", "to"}:
            tokens.add(lw)
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", cleaned):
        if seg in _SUBJECT_STOPWORDS:
            continue
        if len(seg) <= 4:
            tokens.add(seg)
        else:
            for size in (2, 3):
                for i in range(0, len(seg) - size + 1):
                    gram = seg[i : i + size]
                    if gram not in _SUBJECT_STOPWORDS:
                        tokens.add(gram)
    return tokens


def _extract_option_value_signature(opt_text: str) -> list[str]:
    body = re.sub(r"^\s*[A-F]\s*[.、．:：）)]\s*", "", str(opt_text or "").strip(), flags=re.IGNORECASE).strip()
    nums = [re.sub(r"\s+", "", m.group(0)).lower() for m in _VALUE_TOKEN_RE.finditer(body)]
    return nums


def _value_in_sentence(val_token: str, sentence: str) -> bool:
    if not val_token:
        return False
    compact_sent = re.sub(r"\s+", "", sentence).lower()
    # Match numeric portion with strict numeric boundaries so "2" does not match "20" or "12".
    m_num = re.match(r"^(-?\d+(?:\.\d+)?)(.*)$", val_token)
    if m_num:
        num_part, unit_part = m_num.group(1), m_num.group(2)
        if unit_part:
            aliases = _UNIT_ALIASES.get(unit_part, (unit_part,))
            for alias in aliases:
                if re.search(r"[a-z0-9]$", alias):
                    pat = rf"(?<![0-9.]){re.escape(num_part)}{re.escape(alias)}(?![a-z0-9])"
                else:
                    pat = rf"(?<![0-9.]){re.escape(num_part)}{re.escape(alias)}"
                if re.search(pat, compact_sent):
                    return True
            # Never fall back to a bare number when an explicit unit failed to match (e.g. 16MB vs 16KB).
            return False
        pat_num = rf"(?<![0-9.]){re.escape(num_part)}(?![0-9.])"
        return bool(re.search(pat_num, compact_sent))
    return val_token in compact_sent


def _best_matching_clauses(joined_text: str, stem_tokens: set[str]) -> str:
    clauses = [c.strip() for c in re.split(r"[，,；;。]+", joined_text) if c.strip()]
    if len(clauses) <= 1:
        return joined_text
    scored = [
        (sum(1 for tok in stem_tokens if tok in clause.lower()), clause)
        for clause in clauses
    ]
    max_hits = max((h for h, _ in scored), default=0)
    if max_hits <= 0:
        return joined_text
    best = [c for h, c in scored if h == max_hits]
    return "；".join(best)


def audit_quiz_source_key_conflicts(
    questions: list[QuizQuestion],
    source_text: str,
) -> list[VerificationIssue]:
    """Deterministically detect direct contradictions between generated question answer keys and explicit source evidence."""
    src = (source_text or "").strip()
    if not src or not questions:
        return []

    raw_sentences = [
        s.strip()
        for s in re.split(r"[\n。！？；;]+", src)
        if len(s.strip()) >= 6 and not s.strip().startswith(("===", "---", "[S"))
    ]
    issues: list[VerificationIssue] = []

    for idx, q in enumerate(questions):
        qnum = idx + 1
        stem = q.stem.strip()
        if not stem:
            continue

        # 1. Explicit explanation vs key contradiction for single_choice
        if q.type == "single_choice" and isinstance(q.answer, str):
            ans_letter = q.answer.strip().upper()
            conclusions = {m.group(1).upper() for m in _EXPLAIN_CHOICE_CONCL_RE.finditer(q.explanation or "")}
            if len(conclusions) == 1:
                concluded = next(iter(conclusions))
                if concluded != ans_letter:
                    issues.append(
                        VerificationIssue(
                            question_number=qnum,
                            layer="L2_sandbox",
                            verify_kind="source_key_conflict",
                            summary=f"第 {qnum} 题题钥（{ans_letter}）与解析结论（{concluded}）直接冲突。",
                            evidence=f"解析摘录：{(q.explanation or '')[:180]}",
                        )
                    )
                    continue

        # 2. Direct explicit answer key embedded in source near matching stem
        stem_core = re.sub(r"^\s*(?:第?\s*\d+\s*[题.、．)]\s*)", "", stem)
        stem_core_clean = re.sub(r"\s+", "", stem_core)
        if len(stem_core_clean) >= 8:
            probe = stem_core_clean[: min(24, len(stem_core_clean))]
            compact_src = re.sub(r"\s+", "", src)
            pos = compact_src.find(probe)
            if pos >= 0:
                window = compact_src[pos : pos + 450]
                m_key = _SOURCE_EXPLICIT_KEY_RE.search(window)
                if m_key:
                    src_key_raw = m_key.group(1).strip()
                    conflict_detected = False
                    if q.type == "single_choice" and re.fullmatch(r"[A-D]", src_key_raw, re.I):
                        if src_key_raw.upper() != str(q.answer or "").strip().upper():
                            conflict_detected = True
                    elif q.type == "true_false" and src_key_raw.lower() in ("正确", "true", "错误", "false"):
                        src_bool = src_key_raw.lower() in ("正确", "true")
                        if isinstance(q.answer, bool) and src_bool != q.answer:
                            conflict_detected = True
                    elif q.type == "fill_blank" and re.fullmatch(r"-?\d+(?:\.\d+)?", src_key_raw):
                        if str(q.answer or "").strip() != src_key_raw:
                            conflict_detected = True
                    if conflict_detected:
                        issues.append(
                            VerificationIssue(
                                question_number=qnum,
                                layer="L2_sandbox",
                                verify_kind="source_key_conflict",
                                summary=f"第 {qnum} 题题钥（{q.answer}）与原文显式答案（{src_key_raw}）直接冲突。",
                                evidence=window[:220],
                            )
                        )
                        continue

        # 3. Unambiguous source numeric/value fact contradiction (skip negated questions)
        if _NEGATED_STEM_RE.search(stem):
            continue
        stem_tokens = _extract_subject_tokens(stem)
        if not stem_tokens:
            continue
        matched_sentences: list[tuple[int, str]] = []
        for sent in raw_sentences:
            sent_lower = sent.lower()
            hits = sum(1 for tok in stem_tokens if tok in sent_lower)
            if hits >= 2 or (len(stem_tokens) == 1 and hits == 1):
                matched_sentences.append((hits, sent))
        if not matched_sentences:
            continue
        matched_sentences.sort(key=lambda item: -item[0])
        top_hits = matched_sentences[0][0]
        top_sents = [s for h, s in matched_sentences if h >= max(2, top_hits - 1)][:3]
        joined_top = "；".join(top_sents)

        if q.type == "single_choice" and isinstance(q.answer, str) and len(q.options) >= 2:
            ans_letter = q.answer.strip().upper()
            option_sigs: dict[str, list[str]] = {}
            for opt_idx, opt in enumerate(q.options):
                m_lbl = re.match(r"^\s*([A-F])\s*[.、．:：）)]", opt, re.IGNORECASE)
                lbl = m_lbl.group(1).upper() if m_lbl else chr(65 + opt_idx)
                option_sigs[lbl] = _extract_option_value_signature(opt)
            chosen_vals = option_sigs.get(ans_letter, [])
            if chosen_vals:
                chosen_supported = all(_value_in_sentence(v, joined_top) for v in chosen_vals)
                if not chosen_supported:
                    supporting_others = [
                        lbl
                        for lbl, vals in option_sigs.items()
                        if lbl != ans_letter and vals and all(_value_in_sentence(v, joined_top) for v in vals)
                    ]
                    if len(supporting_others) == 1:
                        other_lbl = supporting_others[0]
                        issues.append(
                            VerificationIssue(
                                question_number=qnum,
                                layer="L2_sandbox",
                                verify_kind="source_key_conflict",
                                summary=(
                                    f"第 {qnum} 题题钥选 {ans_letter}（{', '.join(chosen_vals)}），"
                                    f"但引用原文明确给出 {other_lbl}（{', '.join(option_sigs[other_lbl])}），存在直接冲突。"
                                ),
                                evidence=joined_top[:240],
                            )
                        )
                        continue
        elif q.type == "fill_blank" and isinstance(q.answer, str):
            ans_vals = _extract_option_value_signature(q.answer)
            focused_src = _best_matching_clauses(joined_top, stem_tokens)
            if len(ans_vals) == 1 and not _value_in_sentence(ans_vals[0], focused_src):
                src_vals = {
                    re.sub(r"\s+", "", m.group(1)).lower()
                    for m in _FILL_FACT_RE.finditer(focused_src)
                    if m.group(1)
                }
                if len(src_vals) == 1:
                    src_val = next(iter(src_vals))
                    if not _value_in_sentence(src_val, q.answer):
                        issues.append(
                            VerificationIssue(
                                question_number=qnum,
                                layer="L2_sandbox",
                                verify_kind="source_key_conflict",
                                summary=f"第 {qnum} 题填空题钥（{q.answer}）与原文明确数值（{src_val}）直接冲突。",
                                evidence=focused_src[:240],
                            )
                        )
        elif q.type == "true_false" and q.answer is True and not _TF_SKIP_RE.search(stem):
            stem_no_num = re.sub(r"^\s*(?:第?\s*\d+\s*[题.、．)]\s*)", "", stem)
            stem_vals = _extract_option_value_signature(stem_no_num)
            focused_src = _best_matching_clauses(joined_top, stem_tokens)
            if len(stem_vals) == 1 and not _value_in_sentence(stem_vals[0], focused_src):
                src_vals = {
                    re.sub(r"\s+", "", m.group(1)).lower()
                    for m in _FILL_FACT_RE.finditer(focused_src)
                    if m.group(1)
                }
                if len(src_vals) == 1:
                    src_val = next(iter(src_vals))
                    if not _value_in_sentence(src_val, stem_no_num):
                        issues.append(
                            VerificationIssue(
                                question_number=qnum,
                                layer="L2_sandbox",
                                verify_kind="source_key_conflict",
                                summary=(
                                    f"第 {qnum} 题判断题断言为「{stem_vals[0]}」且题钥为正确，"
                                    f"但引用原文明确给出「{src_val}」，存在直接冲突。"
                                ),
                                evidence=focused_src[:240],
                            )
                        )
    return issues


async def _run_l3_blind_critic_quiz(
    questions: list[QuizQuestion],
    critic_target: ForgeRuntimeTarget,
    outcome: VerificationOutcome,
    *,
    source_context: str = "",
) -> list[VerificationIssue]:
    """Independent blind solve on answer-stripped quiz items, then deterministically compare answers."""
    outcome._reviewed.clear()
    outcome.l3_status = "incomplete"
    if not questions:
        return []
    outcome.l3_critic_run = True
    outcome.l3_critic_model = critic_target.display_label

    stems_payload = [
        {
            "question_number": idx + 1,
            "type": q.type,
            "stem": q.stem,
            "options": q.options,
        }
        for idx, q in enumerate(questions[:40])
    ]
    blind_sys = (
        "你是独立盲解审题专家。只根据题干和选项独立作答。单选用字母字符串，多选用字母数组，"
        "判断用 JSON 布尔值，填空和简答用字符串。按题型判断是否缺条件、选项错误或存在事实矛盾。"
        "有明确缺陷时 has_stem_flaw 为 true，并在 stem_flaw 写明证据，否则为 false 且说明留空。\n"
        "严格输出单个 JSON，格式示例：\n"
        '{"solved":[{"question_number":1,"blind_answer":true,"has_stem_flaw":false,"stem_flaw":""}]}'
    )
    try:
        qblind_user = json.dumps(stems_payload, ensure_ascii=False)
        if source_context.strip():
            qblind_user += f"\n\n## 课程来源原文依据（用于核对课程特定数值、定义与结论）\n{source_context.strip()[:10_000]}"
        qblind_plan = llm_bridge.plan_forge_execution(
            critic_target,
            task_profile="medium_content",
            system_instructions=blind_sys,
            user_prompt=qblind_user,
            estimated_content_tokens=3000,
            step_max_tokens=14336,
            timeout_seconds=300.0,
        )
        with llm_bridge.bind_forge_execution_plan(qblind_plan):
            res = await llm_bridge.call_forge_llm_with_runtime(
                critic_target,
                system_instructions=blind_sys,
                user_prompt=qblind_user,
                schema_name="forge_l3_quiz_blind_solve",
                timeout_seconds=qblind_plan.timeout_seconds,
                generation_params=qblind_plan.to_generation_params(),
            )
        parsed = None if res.truncated else _parse_verification_object(res.text)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if llm_bridge.is_fatal_batch_error(exc):
            raise
        _LOGGER.warning("L3 quiz blind critic failed: %s", exc)
        return []

    solutions = _critic_rows(parsed, "solved")
    if not solutions:
        return []

    complete = solutions.keys() == set(range(1, len(questions) + 1)) and len(questions) <= 40
    issues: list[VerificationIssue] = []
    for qnum, item in solutions.items():
        if not (1 <= qnum <= min(len(questions), 40)):
            continue
        orig = questions[qnum - 1]
        blind_ans = item.get("blind_answer")
        flaw = item.get("stem_flaw", "")
        flagged = item.get("has_stem_flaw", False)
        if (not isinstance(flaw, str) or not isinstance(flagged, bool)
                or flagged != bool(flaw.strip())):
            complete = False
            continue
        if flagged:
            outcome.l3_conflicts += 1
            issues.append(
                VerificationIssue(
                    question_number=qnum,
                    layer="L3_blind_critic", verify_kind="stem",
                    summary=f"第 {qnum} 题独立盲解发现题干/选项缺陷：{flaw[:180]}",
                    evidence=f"盲解={blind_ans!r}，原答案={orig.answer!r}",
                )
            )
            continue

        if not _valid_blind_answer(blind_ans):
            complete = False
            continue

        mismatch = False
        if orig.type == "short_answer":
            # Free text cannot be verified by deterministic answer comparison.
            complete = False
            continue
        if orig.type == "single_choice":
            choice = str(blind_ans).strip().upper()
            if not isinstance(blind_ans, str) or choice not in {"A", "B", "C", "D"}:
                complete = False
                continue
            mismatch = choice != str(orig.answer or "").strip().upper()
        elif orig.type == "multiple_choice":
            b_set = {x.strip().upper() for x in blind_ans} if isinstance(blind_ans, list) else set()
            if not b_set or len(b_set) != len(blind_ans) or not b_set <= {"A", "B", "C", "D"}:
                complete = False
                continue
            o_set = {str(x).strip().upper() for x in orig.answer} if isinstance(orig.answer, list) else set()
            mismatch = b_set != o_set
        elif orig.type == "true_false":
            if not isinstance(blind_ans, bool):
                complete = False
                continue
            mismatch = blind_ans != orig.answer
        elif orig.type == "fill_blank":
            if not isinstance(blind_ans, str):
                complete = False
                continue
            from .quiz_service import grade_answer

            mismatch = not grade_answer(orig, blind_ans)
        if mismatch:
            outcome.l3_conflicts += 1
            issues.append(
                VerificationIssue(
                    question_number=qnum,
                    layer="L3_blind_critic", verify_kind="answer",
                    summary=f"第 {qnum} 题独立盲解答案（{blind_ans!r}）与原答案（{orig.answer!r}）不一致。",
                    evidence=f"题干：{orig.stem[:160]}",
                )
            )
        else:
            outcome._reviewed.add(qnum)
    if issues and outcome._on_conflicts:
        outcome._on_conflicts({(issue.question_number, "blind") for issue in issues})
    if complete:
        outcome.l3_status = "completed"
    return issues


# -------------------- Targeted Local Repair --------------------


def _apply_search_replace_patches(original: str, patch_text: str) -> tuple[str, int]:
    """Apply `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` patches cleanly; return (new_text, applied_count)."""
    updated = original
    applied = 0
    for m in _PATCH_BLOCK_RE.finditer(patch_text or ""):
        search_blk = m.group(1)
        replace_blk = m.group(2)
        if search_blk and updated.count(search_blk) == 1:
            updated = updated.replace(search_blk, replace_blk, 1)
            applied += 1
    return updated, applied


def _repair_scope(issues: list[VerificationIssue], number: int) -> str:
    relevant = [i for i in issues if i.question_number == number]
    if any(i.verify_kind == "stem" or (i.layer == "L1_structure" and i.verify_kind == "none")
           for i in relevant):
        return "stem"
    if relevant and all(i.verify_kind in {"explanation", "points"} for i in relevant):
        return "explanation"
    return "answer"


def _protected_prefix(block: str, is_key: bool, scope: str) -> str:
    if scope == "stem" or (is_key and scope == "answer"):
        return ""
    if not is_key and not _ANSWER.search(block):
        return block
    marker = (_EXPLANATION if scope == "explanation" else _ANSWER).search(block)
    return block[:marker.start()].rstrip() if marker else block


async def _repair_exam_markdown(
    markdown: str,
    issues: list[VerificationIssue],
    target: ForgeRuntimeTarget,
) -> tuple[str, list[int]]:
    """Locally repair ONLY failing questions in exam Markdown via SEARCH/REPLACE patches."""
    issue_lines = "\n".join(
        f"- [{iss.layer}] 第 {iss.question_number} 题：{iss.summary}（实测证据：{iss.evidence}）"
        for iss in issues
    )
    sys_prompt = (
        "你是极其严谨的高校试卷校对与修题专家。下面列出了本地数学/代码沙箱实测或盲解审题发现的具体错误。\n"
        "请**只修复出错的题目及其对应参考答案与解析**，严格使用 `<<<<<<< SEARCH\\n原文精确片段\\n=======\\n修正后片段\\n>>>>>>> REPLACE` 补丁格式输出（可输出多段补丁），绝不要改动未出错的其他题目！\n"
        "先独立核实异议。只涉及解析或评分时只改解析或评分细则，答案错误时只改答案与解析。仅题干或选项本身有缺陷时才可改动它们。若异议不成立或无法确定，不要输出该题补丁。"
    )
    user_prompt = (
        f"## 本轮待核实的问题\n{issue_lines}\n\n"
        f"## 当前试卷完整 Markdown\n{markdown[:40_000]}"
    )
    exam_repair_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="medium_content",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=6000,
        step_max_tokens=24576,
        timeout_seconds=300.0,
    )
    with llm_bridge.bind_forge_execution_plan(exam_repair_plan):
        res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            schema_name="forge_exam_local_repair",
            timeout_seconds=exam_repair_plan.timeout_seconds,
            generation_params=exam_repair_plan.to_generation_params(),
        )
    if res.truncated:
        return markdown, []
    patched, count = _apply_search_replace_patches(markdown, res.text)
    if not count:
        cleaned = res.text.strip()
        if not cleaned.startswith("# ") or len(cleaned) < len(markdown) * 0.65:
            return markdown, []
        patched = cleaned
    requested = {issue.question_number for issue in issues}
    before, after = numbered_exam_blocks(markdown), numbered_exam_blocks(patched)
    # A missing answer section is a paper-level defect. It can add keys but
    # must not change previously sound questions.
    def blocks(text, rows):
        return {(b.number, b.is_key): (b.section, text[b.start:b.end].strip()) for b in rows}

    old, new = blocks(markdown, before), blocks(patched, after)
    if len(old) != len(before) or len(new) != len(after) or not old.keys() <= new.keys():
        return markdown, []

    def outline(text, rows):
        # Includes shared context, order, titles and headings outside numbered blocks.
        cursor = 0
        parts = []
        for b in rows:
            parts.append((text[cursor:b.start].strip(), b.number, b.is_key))
            cursor = b.end
        return parts, text[cursor:].strip()

    if old.keys() != new.keys():
        missing = {i.question_number for i in issues if i.verify_kind == "missing_key"}
        if 0 not in requested and not all(n in missing for n, _ in new.keys() - old.keys()):
            return markdown, []
        # Adding a missing answer key cannot change the shared paper header.
        if before and after and markdown[:before[0].start].strip() != patched[:after[0].start].strip():
            return markdown, []
    elif outline(markdown, before) != outline(patched, after):
        return markdown, []
    changed = set()
    for key, value in new.items():
        number, is_key = key
        if key not in old and (not is_key or (number, False) not in old):
            return markdown, []
        if old.get(key) == value:
            continue
        if number not in requested and not (0 in requested and is_key and key not in old):
            return markdown, []
        if key in old:
            scope = _repair_scope(issues, number)
            if _protected_prefix(old[key][1], is_key, scope) != _protected_prefix(value[1], is_key, scope):
                return markdown, []
        changed.add(number)
    return (patched, sorted(changed)) if changed else (markdown, [])



async def _repair_quiz_questions(
    questions: list[QuizQuestion],
    issues: list[VerificationIssue],
    target: ForgeRuntimeTarget,
    *,
    source_context: str = "",
) -> tuple[list[QuizQuestion], list[int]]:
    """Locally repair ONLY failing QuizQuestion items and splice back at exact indices."""
    bad_nums = sorted({iss.question_number for iss in issues if 1 <= iss.question_number <= len(questions)})
    if not bad_nums:
        return questions, []

    target_payload = [
        {
            "question_number": qn,
            "question": questions[qn - 1].model_dump(),
            "issues": [
                {"layer": iss.layer, "summary": iss.summary, "evidence": iss.evidence}
                for iss in issues
                if iss.question_number == qn
            ],
        }
        for qn in bad_nums
    ]
    sys_prompt = (
        "请独立核实测验异议，不盲从盲解。答案异议只能修改答案和解析。不得改变来源、知识点或提示。证据不足或原题正确时跳过该题，无需修正时返回空 repaired 数组。\n"
        '严格输出单个 JSON 对象：{"repaired":[{"question_number":1,"type":"single_choice|multiple_choice|true_false|fill_blank|short_answer",'
        '"stem":"...","options":["A. ..."],"answer":"A","explanation":"...","knowledge_point":"...","source_citation":"...","hint":"..."}]}'
    )
    qrep_user = json.dumps(target_payload, ensure_ascii=False)
    if source_context.strip():
        qrep_user += f"\n\n## 课程来源原文依据（请严格以原文数值与结论为准修正题钥与解析）\n{source_context.strip()[:10_000]}"
    qrep_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="medium_content",
        system_instructions=sys_prompt,
        user_prompt=qrep_user,
        estimated_content_tokens=3200,
        step_max_tokens=16384,
        timeout_seconds=300.0,
    )
    with llm_bridge.bind_forge_execution_plan(qrep_plan):
        res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=qrep_user,
            schema_name="forge_quiz_local_repair",
            timeout_seconds=qrep_plan.timeout_seconds,
            generation_params=qrep_plan.to_generation_params(),
        )
    parsed = None if res.truncated else _parse_verification_object(res.text)
    repaired_list = parsed.get("repaired") if isinstance(parsed, dict) else None
    if not isinstance(repaired_list, list):
        return questions, []

    updated = list(questions)
    repaired_nums: list[int] = []
    rows = _critic_rows(parsed, "repaired")
    if not rows or not rows.keys() <= set(bad_nums):
        return questions, []
    for qn, entry in rows.items():
        orig = updated[qn - 1]
        if len(entry) == 1 or entry.get("type", orig.type) != orig.type:
            continue
        try:
            new_q = QuizQuestion(
                index=orig.index,
                type=entry.get("type") or orig.type,
                stem=str(entry.get("stem") or orig.stem).strip(),
                options=list(entry.get("options") if isinstance(entry.get("options"), list) else orig.options),
                answer=entry.get("answer") if "answer" in entry else orig.answer,
                explanation=str(entry.get("explanation") or orig.explanation).strip(),
                knowledge_point=str(entry.get("knowledge_point") or orig.knowledge_point).strip(),
                source_citation=str(entry.get("source_citation") or orig.source_citation).strip(),
                mistake_id=orig.mistake_id,
                hint=str(entry.get("hint") or orig.hint).strip(),
            )
            if (new_q.source_citation != orig.source_citation or new_q.knowledge_point != orig.knowledge_point
                    or new_q.hint != orig.hint):
                continue
            scope = _repair_scope(issues, qn)
            if scope == "explanation" and new_q.answer != orig.answer:
                continue
            if scope != "stem" and (new_q.stem != orig.stem or new_q.options != orig.options):
                continue
            if new_q == orig:
                continue
            updated[qn - 1] = new_q
            repaired_nums.append(qn)
        except Exception:
            continue
    return updated, sorted(set(repaired_nums))


# -------------------- Public Entrypoints --------------------


def _unrechecked_conflicts(
    previous: list[VerificationIssue], current: list[VerificationIssue], outcome: VerificationOutcome,
) -> list[VerificationIssue]:
    """A skipped check neither clears a contradiction nor justifies another edit."""
    pending = []
    for issue in previous:
        number, layer = issue.question_number, issue.layer
        if layer == "L1_structure":
            continue
        if layer == "L2_sandbox" and (number, issue.verify_kind) in outcome._checked:
            continue
        if layer == "L3_blind_critic" and number in outcome._reviewed:
            continue
        if not any(i.question_number == number and i.layer == layer
                   and (layer == "L3_blind_critic" or i.verify_kind == issue.verify_kind) for i in current):
            pending.append(issue)
    return pending


async def verify_and_repair_exam_paper(
    markdown: str,
    *,
    quality_mode: QualityMode,
    answer_mode: str,
    blueprint: PropositionBlueprint | None,
    gen_target: ForgeRuntimeTarget,
    critic_target: ForgeRuntimeTarget | None = None,
    on_stage: Callable[[str, str, int, str | None], None] | None = None,
) -> tuple[str, VerificationOutcome]:
    """Run L1 (+ L2 sandbox for standard/deep, + L3 blind critic for deep) and local repair on exam Markdown."""
    outcome = VerificationOutcome(
        quality_mode=quality_mode,
        blueprint_used=blueprint is not None,
    )
    if quality_mode == "fast":
        return markdown, outcome

    current_md = markdown
    effective_critic = critic_target or gen_target

    if on_stage:
        on_stage("verifying", "正在执行试题体检与本地数学/代码验算…", 72, gen_target.display_label)

    # L1 structural audit
    issues = audit_exam_structure(current_md, answer_mode=answer_mode)
    outcome.l1_issues_found = len(issues)

    # L2 deterministic SymPy / Python / SQL sandbox verification (0ms skip if pure prose!)
    modalities = _detect_verifiable_modalities(current_md, blueprint)
    if modalities:
        l2_issues = await _run_l2_sandbox_verification(current_md, modalities, gen_target, outcome)
        issues.extend(l2_issues)

    # L3 independent blind Critic & Solve (deep mode only)
    if quality_mode == "deep":
        if on_stage:
            on_stage("critic", "正在由独立审题视角进行无答案盲解核验…", 80, effective_critic.display_label)
        l3_issues = await _run_l3_blind_critic_exam(current_md, effective_critic, outcome, gen_target)
        issues.extend(l3_issues)

    # Targeted local repair (up to 1 round for standard, 2 for deep; 0 calls when clean!)
    max_repairs = 2 if quality_mode == "deep" else 1
    round_idx = 0
    while issues and round_idx < max_repairs:
        round_idx += 1
        if on_stage:
            on_stage(
                "repairing",
                f"发现 {len(issues)} 处问题，正在执行第 {round_idx} 轮定向纠偏…",
                86,
                gen_target.display_label,
            )
        repaired_md, repaired_qs = await _repair_exam_markdown(current_md, issues, gen_target)
        if not repaired_qs or repaired_md == current_md:
            break
        current_md = repaired_md
        outcome.repair_rounds += 1
        outcome.repaired_questions = sorted(set(outcome.repaired_questions) | set(repaired_qs))

        # Repair may also change previously verified calculations.
        outcome._checked.clear()
        new_issues = audit_exam_structure(current_md, answer_mode=answer_mode)
        modalities = _detect_verifiable_modalities(current_md, blueprint)
        if modalities:
            new_issues.extend(
                await _run_l2_sandbox_verification(current_md, modalities, gen_target, outcome, max_checks=6)
            )
        if quality_mode == "deep":
            new_issues.extend(await _run_l3_blind_critic_exam(current_md, effective_critic, outcome, gen_target))
        pending = _unrechecked_conflicts(issues, new_issues, outcome)
        issues = new_issues + pending
        if pending:
            break

    outcome.remaining_issues = [
        {"question_number": i.question_number, "layer": i.layer, "summary": i.summary}
        for i in issues
    ]
    outcome.passed = not issues and outcome.l2_status != "incomplete" and outcome.l3_status != "incomplete"
    return current_md, outcome


async def verify_and_repair_quiz_questions(
    questions: list[QuizQuestion],
    *,
    quality_mode: QualityMode,
    blueprint: PropositionBlueprint | None,
    gen_target: ForgeRuntimeTarget,
    critic_target: ForgeRuntimeTarget | None = None,
    on_stage: Callable[[str, str, int, str | None], None] | None = None,
    required_checks: set[tuple[int, str]] | None = None,
    failed_calculations: dict[tuple[int, str], str] | None = None,
    quiz_checks: dict[tuple[int, str], str] | None = None,
    on_conflicts: Callable[[set[tuple[int, str]]], None] | None = None,
    source_context: str = "",
) -> tuple[list[QuizQuestion], VerificationOutcome]:
    """Run L1 (+ L2 sandbox for standard/deep, + L3 blind critic for deep) and local repair on QuizQuestion list."""
    outcome = VerificationOutcome(
        quality_mode=quality_mode,
        blueprint_used=blueprint is not None,
        _required_checks=set(required_checks or ()),
        _failed_calculations=failed_calculations if failed_calculations is not None else {},
        _quiz_checks=quiz_checks if quiz_checks is not None else {},
        _on_conflicts=on_conflicts,
    )
    if quality_mode == "fast" or not questions:
        return questions, outcome

    current_qs = list(questions)
    effective_critic = critic_target or gen_target

    if on_stage:
        on_stage("verifying", "正在执行测验体检与本地数学/代码验算…", 72, gen_target.display_label)

    issues = audit_quiz_structure(current_qs)
    outcome.l1_issues_found = len(issues)
    if source_context.strip():
        issues.extend(audit_quiz_source_key_conflicts(current_qs, source_context))

    async def verify_current(max_checks: int) -> list[VerificationIssue]:
        rows = [dict(question_number=n, type=q.type, stem=q.stem, options=q.options,
                     answer=q.answer, explanation=q.explanation) for n, q in enumerate(current_qs, 1)]
        serialized = json.dumps(rows, ensure_ascii=False)
        modalities = _detect_verifiable_modalities(serialized, blueprint)
        methods = {n: _detect_verifiable_modalities(q.stem) for n, q in enumerate(current_qs, 1)}
        if blueprint:
            for item in blueprint.items:
                if item.number in methods and item.verify_kind in ("python", "math", "sql"):
                    methods[item.number].add(item.verify_kind)
                    outcome._quiz_checks.setdefault((item.number, item.verify_kind), "")
        stamps = {}
        for n, row in enumerate(rows, 1):
            stamps[n] = hashlib.sha256(json.dumps(row, ensure_ascii=False).encode()).hexdigest()
            if ("计算题" in row["stem"] or methods[n] & {"python", "sql"}
                    or any(_quiz_target(row, k) for k in ("python", "math", "sql"))):
                outcome._quiz_expected.add(n)
        outcome._checked.clear()
        outcome._quiz_proofs.clear()
        found = []
        if modalities:
            found = await _run_l2_sandbox_verification(
                serialized, modalities, gen_target, outcome, max_checks=max_checks, quiz_methods=methods,
            )
        # A forbidden suggestion from an earlier request cannot be fulfilled.
        # Replace only that empty obligation, with fresh whole-item evidence.
        # Proposals from any pass of this request and real disputes still bind.
        verified = {n for n, _ in outcome._checked}
        for key in outcome._quiz_checks.keys() - outcome._quiz_proposed - outcome._required_checks:
            n, kind = key
            if n in verified and kind not in methods[n] and not outcome._quiz_checks[key]:
                del outcome._quiz_checks[key]
        for key, stamp in outcome._quiz_checks.items():
            n, kind = key
            if key in outcome._checked:
                outcome._quiz_checks[key] = stamps[n]
            elif (key not in outcome._required_checks and stamp and stamp == stamps.get(n)
                  and kind in methods[n] and kind in modalities):
                outcome._checked.add(key)
        if outcome._on_conflicts and outcome._quiz_checks:
            outcome._on_conflicts(set())
        return found

    issues.extend(await verify_current(12))

    if quality_mode == "deep":
        if on_stage:
            on_stage("critic", "正在由独立审题视角进行无答案盲解核验…", 80, effective_critic.display_label)
        l3_issues = await _run_l3_blind_critic_quiz(
            current_qs, effective_critic, outcome, source_context=source_context
        )
        issues.extend(l3_issues)

    max_repairs = 2 if quality_mode == "deep" else 1
    round_idx = 0
    while issues and round_idx < max_repairs:
        outcome._required_checks.update(
            (i.question_number, i.verify_kind)
            for i in issues
            if i.layer == "L2_sandbox" and i.verify_kind != "source_key_conflict"
        )
        round_idx += 1
        if on_stage:
            on_stage(
                "repairing",
                f"发现 {len(issues)} 处问题，正在执行第 {round_idx} 轮定向纠偏…",
                86,
                gen_target.display_label,
            )
        repaired_qs, repaired_nums = await _repair_quiz_questions(
            current_qs, issues, gen_target, source_context=source_context
        )
        # A repair request is only a proposal. Each disputed calculation
        # must independently authorize the proposed answer on the original item.
        disputed = outcome._required_checks.union(outcome._quiz_checks)
        source_conflict_nums = {i.question_number for i in issues if i.verify_kind == "source_key_conflict"}
        for number in list(repaired_nums):
            old, new = current_qs[number - 1], repaired_qs[number - 1]
            keys = [key for key in disputed if key[0] == number and key[1] not in ("blind", "source_key_conflict")]
            if number in source_conflict_nums and not keys:
                if new.stem != old.stem or new.options != old.options:
                    repaired_qs[number - 1] = old
                    repaired_nums.remove(number)
                continue
            if not keys and number not in outcome._quiz_expected:
                continue
            if (not keys or new.stem != old.stem or new.options != old.options or any(
                not (proof := outcome._quiz_proofs.get(key)) or new.answer != proof[1]
                or (key in outcome._required_checks and outcome._failed_calculations.get(key) != proof[0])
                for key in keys
            )):
                repaired_qs[number - 1] = old
                repaired_nums.remove(number)
        if not repaired_nums:
            break
        current_qs = repaired_qs
        outcome.repair_rounds += 1
        outcome.repaired_questions = sorted(set(outcome.repaired_questions) | set(repaired_nums))

        outcome._checked.clear()
        new_issues = audit_quiz_structure(current_qs)
        if source_context.strip():
            new_issues.extend(audit_quiz_source_key_conflicts(current_qs, source_context))
        new_issues.extend(await verify_current(6))
        if quality_mode == "deep":
            new_issues.extend(
                await _run_l3_blind_critic_quiz(
                    current_qs, effective_critic, outcome, source_context=source_context
                )
            )
        pending = _unrechecked_conflicts(
            [i for i in issues if i.verify_kind != "source_key_conflict"], new_issues, outcome
        )
        issues = new_issues + pending
        if pending:
            break

    outcome.remaining_issues = [
        {"question_number": i.question_number, "layer": i.layer, "summary": i.summary}
        for i in issues
    ]
    outcome.passed = not issues and outcome.l2_status != "incomplete" and outcome.l3_status != "incomplete"
    return current_qs, outcome
