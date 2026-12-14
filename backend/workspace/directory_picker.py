"""Controlled native directory picker backed by an isolated Tk subprocess."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

if __package__:
    from .common import WorkspaceError
else:  # Direct subprocess execution (`python directory_picker.py --dialog`)
    class WorkspaceError(Exception):  # type: ignore[no-redef]
        def __init__(self, status: int, code: str, message: str) -> None:
            super().__init__(message)
            self.status = status
            self.code = code
            self.message = message

PICKER_TIMEOUT_SECONDS = 120.0
PICKER_POLL_INTERVAL_SECONDS = 0.05
PICKER_DIALOG_TITLE = "选择数据目录"

_PICKER_LOCK = threading.Lock()


def _check_picker_supported() -> None:
    if sys.platform not in ("win32", "darwin"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise WorkspaceError(
                503,
                "directory_picker_unavailable",
                "当前无图形界面环境，无法打开文件夹选择器，请手动输入目标路径。",
            )
    if importlib.util.find_spec("tkinter") is None:
        raise WorkspaceError(
            503,
            "directory_picker_unavailable",
            "当前运行环境缺少文件夹选择器组件（Tkinter），请手动输入目标路径。",
        )


def _spawn_picker_process() -> subprocess.Popen[str]:
    script_path = str(Path(__file__).resolve())
    command = [sys.executable, script_path, "--dialog"]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=creationflags,
    )


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1.0)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.communicate(timeout=2.0)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass


def _parse_picker_output(stdout: str, returncode: int) -> str | None:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise WorkspaceError(
            503,
            "directory_picker_unavailable",
            "本机文件夹选择器未返回结果，请手动输入目标路径。",
        )
    try:
        payload = json.loads(lines[-1])
    except ValueError as exc:
        raise WorkspaceError(
            503,
            "directory_picker_unavailable",
            "本机文件夹选择器返回数据异常，请手动输入目标路径。",
        ) from exc

    if not isinstance(payload, dict):
        raise WorkspaceError(
            503,
            "directory_picker_unavailable",
            "本机文件夹选择器返回格式无效，请手动输入目标路径。",
        )

    status = payload.get("status")
    if status == "ok":
        raw_path = payload.get("path")
        if raw_path is None:
            return None
        if not isinstance(raw_path, str):
            raise WorkspaceError(
                503,
                "directory_picker_unavailable",
                "本机文件夹选择器返回了无效的路径类型，请手动输入目标路径。",
            )
        cleaned = raw_path.strip()
        if not cleaned:
            return None
        if "\x00" in cleaned:
            raise WorkspaceError(
                422,
                "invalid_path",
                "所选目录路径包含非法字符，请重新选择或手动输入。",
            )
        normalized = os.path.normpath(cleaned)
        if not Path(normalized).is_absolute():
            raise WorkspaceError(
                422,
                "invalid_path",
                "所选目录必须为绝对路径，请重新选择或手动输入。",
            )
        return normalized

    if status == "error":
        code = payload.get("code")
        message = payload.get("message")
        raise WorkspaceError(
            503,
            code if isinstance(code, str) and code else "directory_picker_unavailable",
            message
            if isinstance(message, str) and message
            else "当前环境无法打开本机文件夹选择器，请手动输入目标路径。",
        )

    raise WorkspaceError(
        503,
        "directory_picker_unavailable",
        f"本机文件夹选择器异常退出（代码 {returncode}），请手动输入目标路径。",
    )


async def pick_directory_async(
    *,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    timeout_seconds: float | None = None,
) -> str | None:
    """Open the native directory dialog in a controlled subprocess and return the chosen path."""
    _check_picker_supported()
    if not _PICKER_LOCK.acquire(blocking=False):
        raise WorkspaceError(
            409,
            "directory_picker_busy",
            "已有文件夹选择窗口正在打开，请先完成或取消当前选择。",
        )

    proc: subprocess.Popen[str] | None = None
    timeout = PICKER_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    deadline = time.monotonic() + timeout
    try:
        try:
            proc = _spawn_picker_process()
        except OSError as exc:
            raise WorkspaceError(
                503,
                "directory_picker_unavailable",
                "无法启动本机文件夹选择器，请手动输入目标路径。",
            ) from exc

        while proc.poll() is None:
            if time.monotonic() >= deadline:
                _terminate_process(proc)
                raise WorkspaceError(
                    504,
                    "directory_picker_timeout",
                    "文件夹选择已超时并关闭，请重试或手动输入目标路径。",
                )
            if is_disconnected is not None and await is_disconnected():
                _terminate_process(proc)
                raise WorkspaceError(
                    409,
                    "directory_picker_cancelled",
                    "文件夹选择请求已取消。",
                )
            await asyncio.sleep(PICKER_POLL_INTERVAL_SECONDS)

        stdout, _stderr = proc.communicate(timeout=5.0)
        return _parse_picker_output(stdout, proc.returncode)
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_process(proc)
        _PICKER_LOCK.release()


def _emit_cli_json(payload: dict[str, object]) -> None:
    print(json.dumps(payload, ensure_ascii=True), flush=True)


def _run_dialog_cli() -> int:
    """Subprocess entry point invoked strictly with ``--dialog``."""
    if sys.argv[1:] != ["--dialog"]:
        _emit_cli_json(
            {
                "status": "error",
                "code": "invalid_input",
                "message": "文件夹选择器仅支持受控固定参数调用。",
            }
        )
        return 2

    root = None
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except tkinter.TclError:
            pass
        root.update_idletasks()
        selected = filedialog.askdirectory(
            parent=root,
            title=PICKER_DIALOG_TITLE,
            mustexist=True,
        )
        path_value = os.path.normpath(selected) if isinstance(selected, str) and selected.strip() else None
        _emit_cli_json({"status": "ok", "path": path_value})
        return 0
    except Exception:
        _emit_cli_json(
            {
                "status": "error",
                "code": "directory_picker_unavailable",
                "message": "当前环境无法打开本机文件夹选择器，请手动输入目标路径。",
            }
        )
        return 1
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(_run_dialog_cli())
