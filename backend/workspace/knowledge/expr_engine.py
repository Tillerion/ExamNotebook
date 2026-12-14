"""Restricted, deterministic mathematical expression parser and evaluator for interactive learning blocks.

Strictly forbids arbitrary code execution (no ``eval``/``exec``/attribute access).
Only whitelisted numeric literals, declared variable identifiers, arithmetic/comparison
operators, ternary expressions, and pure math functions are accepted.
"""

from __future__ import annotations

import ast
import io
import math
import re
import tokenize
from collections.abc import Mapping, Set as AbstractSet

MAX_EXPR_CHARS = 180
MAX_AST_NODES = 72
MAX_EXPONENT_ABS = 64.0
MAX_RESULT_ABS = 1e12

_BUILTIN_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}


def _safe_ln(x: float) -> float:
    if x <= 0:
        raise ValueError("ln domain")
    return math.log(x)


def _safe_log10(x: float) -> float:
    if x <= 0:
        raise ValueError("log10 domain")
    return math.log10(x)


def _safe_sqrt(x: float) -> float:
    if x < 0:
        raise ValueError("sqrt domain")
    return math.sqrt(x)


def _safe_exp(x: float) -> float:
    if x > 40.0 or x < -40.0:
        raise ValueError("exp overflow")
    return math.exp(x)


def _safe_clamp(val: float, lo: float, hi: float) -> float:
    if lo > hi:
        lo, hi = hi, lo
    return max(lo, min(hi, val))


def _safe_round(x: float, n: float = 0) -> float:
    scale = 10 ** int(max(0, min(6, n)))
    scaled = x * scale
    lower = math.floor(scaled)
    return (lower + (scaled - lower >= 0.5)) / scale


def _safe_if_else(cond: float, a: float, b: float) -> float:
    return a if cond > 0 else b


_ALLOWED_FUNCTIONS: dict[str, tuple[int | tuple[int, ...], object]] = {
    "abs": (1, abs),
    "min": ((2, 3), min),
    "max": ((2, 3), max),
    "sqrt": (1, _safe_sqrt),
    "exp": (1, _safe_exp),
    "ln": (1, _safe_ln),
    "log": (1, _safe_ln),
    "log10": (1, _safe_log10),
    "sin": (1, math.sin),
    "cos": (1, math.cos),
    "tan": (1, math.tan),
    "floor": (1, lambda x: float(math.floor(x))),
    "ceil": (1, lambda x: float(math.ceil(x))),
    "round": ((1, 2), _safe_round),
    "clamp": (3, _safe_clamp),
    "if_else": (3, _safe_if_else),
}


def _check_arity(expected: int | tuple[int, ...], actual: int) -> bool:
    if isinstance(expected, int):
        return actual == expected
    return actual in expected


def _validate_ast(tree: ast.AST, allowed_vars: AbstractSet[str]) -> None:
    function_names = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    node_count = 0
    for node in ast.walk(tree):
        node_count += 1
        if node_count > MAX_AST_NODES:
            raise ValueError("数学表达式过于复杂。")

        if isinstance(node, ast.Expression):
            continue
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError("数学表达式只允许有限数字常量。")
            if not math.isfinite(float(node.value)):
                raise ValueError("数学表达式不能包含 NaN 或无穷大。")
            continue
        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                raise ValueError("数学表达式不允许赋值操作。")
            if id(node) not in function_names and node.id not in allowed_vars and node.id not in _BUILTIN_CONSTANTS:
                raise ValueError(f"数学表达式引用了未声明的变量：{node.id}。")
            continue
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.UAdd, ast.USub)):
                raise ValueError("数学表达式包含不支持的一元运算符。")
            continue
        if isinstance(node, ast.BinOp):
            if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
                raise ValueError("数学表达式只允许基础四则与幂运算。")
            continue
        if isinstance(node, ast.IfExp):
            continue
        if isinstance(node, ast.Compare):
            if len(node.ops) != 1 or len(node.comparators) != 1:
                raise ValueError("条件表达式仅支持单次比较。")
            if not isinstance(
                node.ops[0],
                (ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq),
            ):
                raise ValueError("条件表达式包含不支持的比较运算。")
            continue
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.keywords:
                raise ValueError("数学表达式只允许调用白名单数学函数。")
            fn_spec = _ALLOWED_FUNCTIONS.get(node.func.id)
            if fn_spec is None:
                raise ValueError(f"数学表达式不允许调用函数：{node.func.id}。")
            if not _check_arity(fn_spec[0], len(node.args)):
                raise ValueError(f"函数 {node.func.id} 的参数个数不正确。")
            continue
        if isinstance(
            node,
            (
                ast.Load,
                ast.Add,
                ast.Sub,
                ast.Mult,
                ast.Div,
                ast.Pow,
                ast.UAdd,
                ast.USub,
                ast.Lt,
                ast.LtE,
                ast.Gt,
                ast.GtE,
                ast.Eq,
                ast.NotEq,
            ),
        ):
            continue
        raise ValueError(f"数学表达式包含不允许的语法结构：{type(node).__name__}。")


_ALLOWED_CHARS = re.compile(r"[A-Za-z0-9_.+*/^<>=!(), \t-]+")
_DECIMAL = re.compile(r"(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _parse_expression(expr: str, allowed_vars: AbstractSet[str]) -> tuple[str, ast.Expression]:
    if not isinstance(expr, str) or "\x00" in expr:
        raise ValueError("数学表达式必须为非空字符串。")
    cleaned = expr.strip()
    if not cleaned or len(cleaned) > MAX_EXPR_CHARS:
        raise ValueError(f"数学表达式长度必须在 1–{MAX_EXPR_CHARS} 字符之间。")
    # Support caret '^' as exponentiation for convenience while staying valid Python AST.
    if not _ALLOWED_CHARS.fullmatch(cleaned):
        raise ValueError("Invalid expression syntax")
    if re.search(r"\*\^|\^\*|\^\^", cleaned):
        raise ValueError("Invalid power operator")
    normalized = cleaned.replace("^", "**")
    try:
        for token in tokenize.generate_tokens(io.StringIO(normalized).readline):
            if token.type == tokenize.NUMBER and not _DECIMAL.fullmatch(token.string):
                raise ValueError("Expected a decimal literal")
        tree = ast.parse(normalized, mode="eval")
    except (SyntaxError, tokenize.TokenError) as exc:
        raise ValueError("数学表达式语法无效。") from exc
    _validate_ast(tree, allowed_vars)
    return cleaned, tree


def validate_safe_expression(expr: str, allowed_vars: AbstractSet[str]) -> str:
    """Validate and normalize a restricted math expression string."""
    return _parse_expression(expr, allowed_vars)[0]


def _checked(value: float) -> float:
    if not math.isfinite(value) or abs(value) > MAX_RESULT_ABS:
        raise ValueError("result out of range")
    return value


def _eval_node(node: ast.AST, env: Mapping[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, env)
    if isinstance(node, ast.Constant):
        return _checked(float(node.value))  # type: ignore[arg-type]
    if isinstance(node, ast.Name):
        if node.id in env:
            return _checked(float(env[node.id]))
        if node.id in _BUILTIN_CONSTANTS:
            return _BUILTIN_CONSTANTS[node.id]
        raise ValueError(f"Unknown variable: {node.id}")
    if isinstance(node, ast.UnaryOp):
        val = _eval_node(node.operand, env)
        return val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, env)
        right = _eval_node(node.right, env)
        if isinstance(node.op, ast.Add):
            res = left + right
        elif isinstance(node.op, ast.Sub):
            res = left - right
        elif isinstance(node.op, ast.Mult):
            res = left * right
        elif isinstance(node.op, ast.Div):
            if abs(right) < 1e-12:
                raise ZeroDivisionError("division by zero")
            res = left / right
        elif isinstance(node.op, ast.Pow):
            if abs(right) > MAX_EXPONENT_ABS:
                raise ValueError("exponent too large")
            if left < 0 and not float(right).is_integer():
                raise ValueError("fractional power of negative base")
            res = math.pow(left, right)
        else:
            raise ValueError("unsupported binary operator")
        return _checked(res)
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, env)
        right = _eval_node(node.comparators[0], env)
        op = node.ops[0]
        if isinstance(op, ast.Lt):
            return 1.0 if left < right else 0.0
        if isinstance(op, ast.LtE):
            return 1.0 if left <= right else 0.0
        if isinstance(op, ast.Gt):
            return 1.0 if left > right else 0.0
        if isinstance(op, ast.GtE):
            return 1.0 if left >= right else 0.0
        if isinstance(op, ast.Eq):
            return 1.0 if abs(left - right) < 1e-9 else 0.0
        if isinstance(op, ast.NotEq):
            return 1.0 if abs(left - right) >= 1e-9 else 0.0
        raise ValueError("unsupported compare")
    if isinstance(node, ast.IfExp):
        cond = _eval_node(node.test, env)
        return _eval_node(node.body, env) if cond > 0 else _eval_node(node.orelse, env)
    if isinstance(node, ast.Call):
        assert isinstance(node.func, ast.Name)
        fn_spec = _ALLOWED_FUNCTIONS[node.func.id]
        args = [_eval_node(a, env) for a in node.args]
        res = float(fn_spec[1](*args))  # type: ignore[operator]
        return _checked(res)
    raise ValueError("unsupported AST node")


def evaluate_safe_expression(
    expr: str,
    env: Mapping[str, float],
    *,
    allowed_vars: AbstractSet[str] | None = None,
) -> float | None:
    """Evaluate a validated safe math expression; returns None on domain/range errors."""
    var_names = allowed_vars if allowed_vars is not None else frozenset(env.keys())
    try:
        _, tree = _parse_expression(expr, var_names)
        return _eval_node(tree, env)
    except (ValueError, ZeroDivisionError, OverflowError, TypeError):
        return None


def solve_curve_intersection(
    expr_a: str,
    expr_b: str,
    x_min: float,
    x_max: float,
    env: Mapping[str, float],
    *,
    samples: int = 120,
) -> tuple[float, float] | None:
    """Find the first real intersection (x, y) of two curves within [x_min, x_max]."""
    if not (math.isfinite(x_min) and math.isfinite(x_max)) or x_max <= x_min or samples < 4:
        return None
    vars_set = frozenset(env.keys()) | {"x"}
    try:
        _, tree_a = _parse_expression(expr_a, vars_set)
        _, tree_b = _parse_expression(expr_b, vars_set)
    except ValueError:
        return None

    def diff(xv: float) -> float | None:
        local = dict(env)
        local["x"] = xv
        try:
            va = _eval_node(tree_a, local)
            vb = _eval_node(tree_b, local)
            return va - vb
        except (ValueError, ZeroDivisionError, OverflowError):
            return None

    step = (x_max - x_min) / samples
    prev_x = x_min
    prev_d = diff(prev_x)
    for i in range(1, samples + 1):
        cur_x = x_min + i * step
        cur_d = diff(cur_x)
        if prev_d is not None and abs(prev_d) < 1e-9:
            local = dict(env)
            local["x"] = prev_x
            return (prev_x, _eval_node(tree_a, local))
        if prev_d is not None and cur_d is not None and prev_d * cur_d <= 0:
            lo, hi = prev_x, cur_x
            d_lo = prev_d
            for _ in range(36):
                mid = (lo + hi) / 2.0
                d_mid = diff(mid)
                if d_mid is None:
                    return None
                if abs(d_mid) < 1e-9:
                    lo = hi = mid
                    break
                if d_lo * d_mid <= 0:
                    hi = mid
                else:
                    lo = mid
                    d_lo = d_mid
            root_x = (lo + hi) / 2.0
            local = dict(env)
            local["x"] = root_x
            try:
                residual = diff(root_x)
                if residual is not None and abs(residual) < 1e-7:
                    return (root_x, _eval_node(tree_a, local))
            except (ValueError, ZeroDivisionError, OverflowError):
                return None
        prev_x = cur_x
        prev_d = cur_d
    return None


def compute_trapezoid_area(
    top_expr: str,
    bottom_expr: str,
    x_from: float,
    x_to: float,
    env: Mapping[str, float],
    *,
    steps: int = 80,
) -> float | None:
    """Compute signed trapezoid area of (top_expr - bottom_expr) over [x_from, x_to]."""
    if steps < 1 or not (math.isfinite(x_from) and math.isfinite(x_to)):
        return None
    if abs(x_to - x_from) < 1e-12:
        return 0.0
    lo, hi = (x_from, x_to) if x_from <= x_to else (x_to, x_from)
    sign = 1.0 if x_from <= x_to else -1.0
    vars_set = frozenset(env.keys()) | {"x"}
    try:
        _, tree_top = _parse_expression(top_expr, vars_set)
        _, tree_bot = _parse_expression(bottom_expr, vars_set)
    except ValueError:
        return None
    h = (hi - lo) / steps
    total = 0.0
    for i in range(steps + 1):
        xv = lo + i * h
        local = dict(env)
        local["x"] = xv
        try:
            diff_val = _eval_node(tree_top, local) - _eval_node(tree_bot, local)
        except (ValueError, ZeroDivisionError, OverflowError):
            return None
        weight = 0.5 if i in (0, steps) else 1.0
        total += weight * diff_val
    return sign * total * h
