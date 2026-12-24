"""V2-6c Defense-in-depth isolated verification sandbox for SymPy math, Python/Pandas code, and in-memory SQL.

Three-layer cross-platform isolation (Windows + Linux Docker, zero Windows-only dependencies):
1. AST static firewall: strict scientific/stdlib import allowlist, forbidden builtins & dunder traversal block.
2. Subprocess isolation: `sys.executable -I` in an empty temporary directory, stripped env, 64 KiB output cap,
   hard wall-clock timeout, a Windows Job Object and POSIX `RLIMIT_CPU`/`RLIMIT_AS` resource caps.
3. Runtime prelude: locked `__import__` allowlist, disabled `open`/`socket`, and `:memory:`-only `sqlite3.connect`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
from typing import Any

ALLOWED_TOP_MODULES: frozenset[str] = frozenset(
    {
        "sympy",
        "math",
        "cmath",
        "fractions",
        "decimal",
        "statistics",
        "itertools",
        "functools",
        "collections",
        "re",
        "json",
        "datetime",
        "sqlite3",
        "numpy",
        "pandas",
        "lark",
        "mpmath",
        "typing",
        "operator",
        "copy",
        "string",
        "random",
        "bisect",
        "heapq",
        "array",
    }
)

FORBIDDEN_CALL_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "memoryview",
        "help",
        "exit",
        "quit",
    }
)

FORBIDDEN_ATTR_NAMES: frozenset[str] = frozenset(
    {
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__mro__",
        "__bases__",
        "__base__",
        "__code__",
        "__closure__",
        "__class__",
        "__dict__",
        "__loader__",
        "__spec__",
        "__import__",
        "__reduce__",
        "__reduce_ex__",
        "__getattribute__",
        "gi_frame",
        "cr_frame",
        "ag_frame",
        "f_globals",
        "f_builtins",
        "f_locals",
        "f_back",
        "tb_frame",
        "to_csv",
        "to_excel",
        "to_pickle",
        "to_parquet",
        "to_feather",
        "to_hdf",
        "to_sql",
        "read_csv",
        "read_excel",
        "read_pickle",
        "read_parquet",
        "read_json",
        "read_html",
        "read_table",
        "read_fwf",
        "read_sql",
        "save",
        "savez",
        "savetxt",
        "load",
        "loadtxt",
        "genfromtxt",
        "fromfile",
        "tofile",
    }
)

MAX_CODE_CHARS = 16_000
MAX_OUTPUT_BYTES = 64 * 1024
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 12.0


@dataclass(frozen=True)
class SandboxRunResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    exception_type: str | None = None
    exception_message: str | None = None
    blocked_reason: str | None = None
    timed_out: bool = False
    elapsed_ms: int = 0
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SympyCheckResult:
    ok: bool
    equivalent: bool | None = None
    simplified_a: str | None = None
    simplified_b: str | None = None
    difference: str | None = None
    error: str | None = None
    elapsed_ms: int = 0


def audit_verification_code(code: str) -> str | None:
    """Validate verification Python code via AST firewall. Returns None if safe, else block reason."""
    if not isinstance(code, str) or not code.strip():
        return "待校验代码为空。"
    if len(code) > MAX_CODE_CHARS:
        return f"待校验代码超出安全长度上限（{MAX_CODE_CHARS} 字符）。"
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"语法错误（第 {exc.lineno or 0} 行）：{exc.msg}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top not in ALLOWED_TOP_MODULES:
                    return f"安全策略禁止导入模块 `{alias.name}`。"
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                return "安全策略禁止相对导入。"
            mod = node.module or ""
            top = mod.split(".", 1)[0]
            if top not in ALLOWED_TOP_MODULES:
                return f"安全策略禁止从模块 `{mod}` 导入。"
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ATTR_NAMES or (
                node.attr.startswith("__") and node.attr.endswith("__") and node.attr not in ("__name__", "__len__")
            ):
                return f"安全策略禁止访问受限属性 `{node.attr}`。"
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_CALL_NAMES:
                return f"安全策略禁止使用内置符号 `{node.id}`。"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                return f"安全策略禁止调用 `{node.func.id}()`。"
            if isinstance(node.func, ast.Name) and node.func.id == "type" and len(node.args) >= 3:
                return "安全策略禁止动态创建类 `type(name, bases, dict)`。"
    return None


def _build_stripped_env() -> dict[str, str]:
    """Minimal environment so Python/NumPy/Pandas DLLs load cleanly without leaking secrets."""
    env: dict[str, str] = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATH"):
            val = os.environ.get(key)
            if val:
                env[key] = val
    else:
        for key in ("PATH", "LD_LIBRARY_PATH", "LANG", "LC_ALL"):
            val = os.environ.get(key)
            if val:
                env[key] = val
    return env


def _build_windows_job_setup(memory_limit_bytes: int = 768 * 1024 * 1024) -> str:
    """Assign the Windows worker to a resource-limited job before any script executes."""
    return textwrap.dedent(
        f"""
        def _configure_windows_job():
            import ctypes
            from ctypes import wintypes

            class BasicLimits(ctypes.Structure):
                _fields_ = [
                    ("process_time", ctypes.c_longlong),
                    ("job_time", ctypes.c_longlong),
                    ("flags", wintypes.DWORD),
                    ("min_working_set", ctypes.c_size_t),
                    ("max_working_set", ctypes.c_size_t),
                    ("active_processes", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t),
                    ("priority_class", wintypes.DWORD),
                    ("scheduling_class", wintypes.DWORD),
                ]

            class ExtendedLimits(ctypes.Structure):
                _fields_ = [
                    ("basic", BasicLimits),
                    ("io_counters", ctypes.c_ulonglong * 6),
                    ("process_memory", ctypes.c_size_t),
                    ("job_memory", ctypes.c_size_t),
                    ("peak_process_memory", ctypes.c_size_t),
                    ("peak_job_memory", ctypes.c_size_t),
                ]

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
            kernel.CreateJobObjectW.restype = wintypes.HANDLE
            kernel.SetInformationJobObject.argtypes = (
                wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
            )
            kernel.SetInformationJobObject.restype = wintypes.BOOL
            kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            kernel.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle.restype = wintypes.BOOL

            job = kernel.CreateJobObjectW(None, None)
            if not job:
                raise ctypes.WinError(ctypes.get_last_error())
            limits = ExtendedLimits()
            job_object_extended_limit_information = 9
            limit_process_time = 0x0002
            limit_active_process = 0x0008
            limit_process_memory = 0x0100
            kill_on_job_close = 0x2000
            limits.basic.flags = (
                limit_process_time | limit_active_process | limit_process_memory | kill_on_job_close
            )
            limits.basic.process_time = 10 * 10_000_000
            limits.basic.active_processes = 1
            limits.process_memory = {memory_limit_bytes}
            if not kernel.SetInformationJobObject(
                job, job_object_extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits),
            ) or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
                error = ctypes.get_last_error()
                kernel.CloseHandle(job)
                raise ctypes.WinError(error)
            return job

        try:
            # Keep the non-inheritable handle open for the lifetime of the verification worker.
            _windows_job = _configure_windows_job()
        except OSError:
            print(json.dumps({{
                "ok": False,
                "exception_type": "SandboxIsolationError",
                "exception_message": "无法建立 Windows 验算进程的资源限制，本次验算未执行。",
            }}, ensure_ascii=False))
            sys.exit(1)
        """
    ).strip()


def _build_sandbox_runner_script() -> str:
    """Self-contained child runner with runtime import lock, disabled sockets/files, and :memory: SQLite."""
    allowed_json = json.dumps(sorted(ALLOWED_TOP_MODULES))
    windows_setup = textwrap.indent(_build_windows_job_setup(), " " * 8) if os.name == "nt" else ""
    return textwrap.dedent(
        f"""
        import builtins
        import contextlib
        import io
        import json
        import sys
        import traceback

        ALLOWED = set({allowed_json})
        _ORIG_IMPORT = builtins.__import__

{windows_setup}

        # Apply POSIX resource caps when running on Linux containers
        try:
            import resource as _res
            _res.setrlimit(_res.RLIMIT_CPU, (10, 10))
            try:
                _res.setrlimit(_res.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
            except Exception:
                pass
        except Exception:
            pass

        # Preload safe heavy libraries requested by user code BEFORE locking socket/filesystem
        _user_code = sys.stdin.buffer.read().decode("utf-8")

        # Detect which allowed heavy modules user code references so their internal imports succeed
        _preloaded = {{}}
        for _mod_name in ("sympy", "numpy", "pandas", "sqlite3", "lark", "mpmath"):
            if _mod_name in _user_code:
                try:
                    _preloaded[_mod_name] = _ORIG_IMPORT(_mod_name)
                except Exception:
                    pass

        # Lock sqlite3.connect to :memory: only
        if "sqlite3" in _preloaded:
            _sq = _preloaded["sqlite3"]
            _orig_connect = _sq.connect

            def _safe_sqlite_connect(database, *args, **kwargs):
                if str(database).strip() != ":memory:":
                    raise PermissionError("Sandbox sqlite3.connect only allows ':memory:'.")
                kwargs.pop("uri", None)
                return _orig_connect(":memory:", *args, **kwargs)

            _sq.connect = _safe_sqlite_connect

        # Disable all outbound/inbound sockets before running user code
        try:
            import socket as _sock

            class _BlockedSocket:
                def __init__(self, *args, **kwargs):
                    raise PermissionError("Network access is disabled inside verification sandbox.")

            _sock.socket = _BlockedSocket
            _sock.create_connection = _BlockedSocket
        except Exception:
            pass

        # Lock runtime __import__ to scientific/stdlib allowlist (allowing internal submodule loads of already-loaded packages)
        def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
            if level and level > 0:
                # Allow internal relative imports inside already-imported scientific libraries
                caller_pkg = (globals or {{}}).get("__package__") or ""
                if caller_pkg.split(".", 1)[0] in ALLOWED:
                    return _ORIG_IMPORT(name, globals, locals, fromlist, level)
                raise PermissionError(f"Relative import blocked: {{name}}")
            top = str(name).split(".", 1)[0]
            if top not in ALLOWED:
                caller_pkg = (globals or {{}}).get("__package__") or ""
                if caller_pkg.split(".", 1)[0] in ALLOWED:
                    return _ORIG_IMPORT(name, globals, locals, fromlist, level)
                raise PermissionError(f"Import of module '{{name}}' is blocked in sandbox.")
            return _ORIG_IMPORT(name, globals, locals, fromlist, level)

        _SAFE_BUILTINS = {{
            k: getattr(builtins, k)
            for k in (
                "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes",
                "callable", "chr", "complex", "dict", "divmod", "enumerate", "filter",
                "float", "format", "frozenset", "hash", "hex", "int", "isinstance",
                "issubclass", "iter", "len", "list", "map", "max", "min", "next",
                "object", "oct", "ord", "pow", "print", "range", "repr", "reversed",
                "round", "set", "slice", "sorted", "str", "sum", "tuple", "type", "zip",
                "Exception", "ValueError", "TypeError", "KeyError", "IndexError",
                "ZeroDivisionError", "RuntimeError", "AssertionError", "AttributeError",
                "StopIteration", "NameError", "SyntaxError", "OverflowError", "PermissionError",
            )
            if hasattr(builtins, k)
        }}
        _SAFE_BUILTINS["__import__"] = _guarded_import

        class _BoundedLog(io.StringIO):
            def __init__(self, limit):
                super().__init__()
                self._limit = limit

            def write(self, text):
                remaining = self._limit - self.tell()
                if remaining > 0:
                    super().write(text[:remaining])
                return len(text)

        _stdout_buf = _BoundedLog(8192)
        _stderr_buf = _BoundedLog(2048)
        _result_payload = {{}}
        _exc_type = None
        _exc_msg = None

        _ns = {{
            "__builtins__": _SAFE_BUILTINS,
            "__name__": "__main__",
            "__VERIFY_RESULT__": _result_payload,
        }}
        _ns.update(_preloaded)

        with contextlib.redirect_stdout(_stdout_buf), contextlib.redirect_stderr(_stderr_buf):
            try:
                _compiled = compile(_user_code, "<verify_sandbox>", "exec")
                exec(_compiled, _ns, _ns)
            except BaseException as exc:
                _exc_type = type(exc).__name__
                _exc_msg = str(exc)[:600]

        _out = {{
            "ok": _exc_type is None,
            "stdout": _stdout_buf.getvalue(),
            "stderr": _stderr_buf.getvalue(),
            "exception_type": _exc_type,
            "exception_message": _exc_msg,
            "payload": _result_payload if isinstance(_result_payload, dict) else {{}},
        }}
        _response = json.dumps(_out, ensure_ascii=False, default=str).encode("utf-8", errors="backslashreplace")
        if len(_response) > {MAX_OUTPUT_BYTES}:
            _out["payload"] = {{}}
            if _out["ok"]:
                _out["ok"] = False
                _out["exception_type"] = "SandboxOutputError"
                _out["exception_message"] = "验算结果超出输出上限。"
            _response = json.dumps(_out, ensure_ascii=False).encode("utf-8", errors="backslashreplace")
        sys.__stdout__.buffer.write(_response)
        sys.__stdout__.buffer.flush()
        """
    ).strip()


def run_python_sandbox(
    code: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> SandboxRunResult:
    """Execute untrusted verification Python/SymPy/Pandas snippet inside the 3-layer isolated sandbox."""
    from ...cloud import policy
    if policy.CLOUD and not policy.PERSONAL:
        return SandboxRunResult(ok=False, blocked_reason="远程工作区未执行代码验算。")
    t0 = time.perf_counter()
    block_reason = audit_verification_code(code)
    if block_reason is not None:
        return SandboxRunResult(
            ok=False,
            blocked_reason=block_reason,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )

    clamped_timeout = max(0.5, min(MAX_TIMEOUT_SECONDS, float(timeout_seconds)))
    runner_src = _build_sandbox_runner_script()
    env = _build_stripped_env()

    with tempfile.TemporaryDirectory(prefix="en_verify_") as tmp_dir:
        runner_path = Path(tmp_dir) / "_runner.py"
        runner_path.write_text(runner_src, encoding="utf-8")
        # Pass sys.path of our venv site-packages via a tiny bootstrap only when isolated -I strips venv path
        # Note: in a venv on Windows/Linux, `sys.executable -I` still keeps venv's site-packages via pyvenv.cfg!
        cmd = [sys.executable, "-I", str(runner_path)]
        try:
            proc = subprocess.run(
                cmd,
                input=code.encode("utf-8"),
                capture_output=True,
                cwd=tmp_dir,
                env=env,
                timeout=clamped_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return SandboxRunResult(
                ok=False,
                timed_out=True,
                exception_type="TimeoutError",
                exception_message=f"验算执行超时（超过 {clamped_timeout:.1f} 秒已强制终止）。",
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )
        except OSError as exc:
            return SandboxRunResult(
                ok=False,
                exception_type=type(exc).__name__,
                exception_message=str(exc)[:400],
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    raw_out = (proc.stdout or b"")[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
    raw_err = (proc.stderr or b"")[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()

    if not raw_out:
        return SandboxRunResult(
            ok=False,
            stderr=raw_err[:2000],
            exception_type="SandboxRuntimeError",
            exception_message=raw_err[:400] or f"验算子进程异常退出（exit={proc.returncode}）。",
            elapsed_ms=elapsed_ms,
        )

    try:
        parsed = json.loads(raw_out)
    except ValueError:
        return SandboxRunResult(
            ok=False,
            stdout=raw_out[:2000],
            stderr=raw_err[:2000],
            exception_type="SandboxOutputError",
            exception_message="验算子进程输出非 JSON 格式。",
            elapsed_ms=elapsed_ms,
        )

    return SandboxRunResult(
        ok=bool(parsed.get("ok")),
        stdout=str(parsed.get("stdout") or ""),
        stderr=str(parsed.get("stderr") or raw_err),
        exception_type=parsed.get("exception_type"),
        exception_message=parsed.get("exception_message"),
        timed_out=False,
        elapsed_ms=elapsed_ms,
        payload=parsed.get("payload") if isinstance(parsed.get("payload"), dict) else {},
    )


def verify_sympy_equivalence(
    expr_a: str,
    expr_b: str,
    *,
    latex: bool = False,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> SympyCheckResult:
    """Symbolically & numerically verify whether two mathematical expressions are equivalent inside sandbox."""
    a_lit = json.dumps(str(expr_a or "").strip())
    b_lit = json.dumps(str(expr_b or "").strip())
    use_latex = "True" if latex else "False"
    code = textwrap.dedent(
        f"""
        import sympy as sp
        from sympy.parsing.sympy_parser import (
            parse_expr,
            standard_transformations,
            implicit_multiplication_application,
            convert_xor,
        )
        _TRANS = standard_transformations + (implicit_multiplication_application, convert_xor)

        def _parse(raw):
            if {use_latex}:
                from sympy.parsing.latex import parse_latex
                return parse_latex(raw, backend="lark")
            return parse_expr(raw, transformations=_TRANS)

        ea = _parse({a_lit})
        eb = _parse({b_lit})
        diff = sp.simplify(ea - eb)
        eq = bool(diff == 0)
        if not eq and not diff.free_symbols:
            try:
                eq = abs(complex(diff.evalf())) < 1e-9
            except Exception:
                pass
        __VERIFY_RESULT__["equivalent"] = eq
        __VERIFY_RESULT__["simplified_a"] = str(sp.simplify(ea))
        __VERIFY_RESULT__["simplified_b"] = str(sp.simplify(eb))
        __VERIFY_RESULT__["difference"] = str(diff)
        """
    ).strip()
    res = run_python_sandbox(code, timeout_seconds=timeout_seconds)
    if not res.ok:
        return SympyCheckResult(
            ok=False,
            error=res.blocked_reason or res.exception_message or "SymPy 验算失败。",
            elapsed_ms=res.elapsed_ms,
        )
    return SympyCheckResult(
        ok=True,
        equivalent=bool(res.payload.get("equivalent")),
        simplified_a=res.payload.get("simplified_a"),
        simplified_b=res.payload.get("simplified_b"),
        difference=res.payload.get("difference"),
        elapsed_ms=res.elapsed_ms,
    )


def run_sql_memory_sandbox(
    sql_script: str,
    *,
    timeout_seconds: float = 4.0,
) -> SandboxRunResult:
    """Execute SQL statements inside an isolated :memory: SQLite database in subprocess."""
    sql_lit = json.dumps(str(sql_script or "").strip())
    code = textwrap.dedent(
        rf"""
        import re
        import sqlite3
        conn = sqlite3.connect(":memory:")
        cur = conn.cursor()
        script = {sql_lit}
        # Let SQLite distinguish statement endings from semicolons inside quoted text and triggers.
        statements = []
        start = 0
        for separator in re.finditer(";", script):
            end = separator.end()
            candidate = script[start:end]
            if sqlite3.complete_statement(candidate):
                statements.append(candidate)
                start = end
        statements.append(script[start:])
        last_rows = []
        last_cols = []
        stmt_count = 0
        for statement in statements:
            statement = re.sub(r"\A(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/|;)*", "", statement, flags=re.S)
            if not statement:
                continue
            cur.execute(statement)
            stmt_count += 1
            if cur.description is not None:
                last_cols = [d[0] for d in cur.description]
                last_rows = [list(row) for row in cur.fetchmany(100)]
        __VERIFY_RESULT__["statement_count"] = stmt_count
        __VERIFY_RESULT__["columns"] = last_cols
        __VERIFY_RESULT__["rows"] = last_rows
        print(f"SQL_OK statements={{stmt_count}} cols={{last_cols}} rows={{last_rows}}")
        conn.close()
        """
    ).strip()
    return run_python_sandbox(code, timeout_seconds=timeout_seconds)
