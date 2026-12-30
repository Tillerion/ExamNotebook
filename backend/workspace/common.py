"""Shared workspace errors, request guards, dependencies, and helpers."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

if TYPE_CHECKING:
    from .db import WorkspaceManager, WorkspaceStore

_WORKSPACE_PATH_PREFIXES = (
    "/api/v1/notebooks",
    "/api/v1/settings",
    "/api/v1/forge",
    "/notebooks",
    "/settings",
    "/forge",
)

_HTTP_STATUS_CODES = {
    400: "bad_request",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "invalid_input",
    503: "service_unavailable",
}


_QUOTED_WIN_PATH_RE = re.compile(r"""(?i)(["'])[A-Z]:[\\/][^"'\r\n<>|]+\1""")
_WIN_PATH_RE = re.compile(
    r"""(?i)[A-Z]:(?:\\(?:[^\s:\\/\r\n"'<>|]+(?: +[^\s:\\/\r\n"'<>|]+)*\\)*[^\s"'<>|]+|/[^\s"'<>|]+)"""
)
_QUOTED_UNC_PATH_RE = re.compile(r"""(["'])(?:\\\\|/\\|\\/)[^"'\r\n<>|]+\1""")
_UNC_PATH_RE = re.compile(
    r"""\\\\(?:[^\s\\/\r\n"'<>|]+(?: +[^\s\\/\r\n"'<>|]+)*\\)*[^\s"'<>|]+"""
)
_MIXED_UNC_PATH_RE = re.compile(r"""(?:/\\|\\/)[^\\/\s"'<>|]+[\\/][^\s"'<>|]*""")
_QUOTED_POSIX_PATH_RE = re.compile(
    r"""(["'])/(?:Users|home|var|tmp|etc|opt|root|srv|mnt|private)/[^"'\r\n<>|]+\1"""
)
_POSIX_PATH_RE = re.compile(
    r"""(?<!\w)/(?:Users|home|var|tmp|etc|opt|root|srv|mnt|private)/[^\s"'<>|]+"""
)
_SECRET_TOKEN_RE = re.compile(
    r"(?i)(?:\bsk-[A-Za-z0-9_-]{8,}\b|Bearer\s+[A-Za-z0-9._~+/=-]+|"
    r"\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|authorization)\s*[:=]\s*\S+)"
)


def sanitize_error_text(
    raw: str | None,
    *,
    max_len: int | None = None,
    collapse_whitespace: bool = False,
) -> str:
    """Strip local absolute paths (Windows/UNC/mixed-UNC/POSIX) and secret tokens in linear time."""
    if not raw:
        return ""
    text = str(raw)
    text = _SECRET_TOKEN_RE.sub("[已脱敏]", text)
    text = _QUOTED_WIN_PATH_RE.sub(r"\1[路径已隐藏]\1", text)
    text = _WIN_PATH_RE.sub("[路径已隐藏]", text)
    text = _QUOTED_UNC_PATH_RE.sub(r"\1[路径已隐藏]\1", text)
    text = _UNC_PATH_RE.sub("[路径已隐藏]", text)
    text = _MIXED_UNC_PATH_RE.sub("[路径已隐藏]", text)
    text = _QUOTED_POSIX_PATH_RE.sub(r"\1[路径已隐藏]\1", text)
    text = _POSIX_PATH_RE.sub("[路径已隐藏]", text)
    if collapse_whitespace:
        text = re.sub(r"\s+", " ", text).strip()
    if max_len is not None and len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


class WorkspaceError(Exception):
    """Structured domain error serialized as ``{"detail": {"code", "message"}}``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def utc_now() -> str:
    """Return a fixed-width UTC ISO-8601 timestamp ending with ``Z``."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def get_workspace_manager(request: Request) -> WorkspaceManager:
    """Fetch the initialized WorkspaceManager from ``app.state.workspace``."""
    manager = getattr(request.app.state, "workspace", None)
    if manager is None:
        startup_error = getattr(request.app.state, "workspace_error", None)
        if startup_error is not None:
            raise WorkspaceError(*startup_error)
        raise WorkspaceError(503, "workspace_unavailable", "工作区存储尚未初始化。")
    return manager


def get_workspace(request: Request) -> Iterator[WorkspaceStore]:
    """FastAPI yield dependency holding a shared workspace lease for the request."""
    manager = get_workspace_manager(request)
    with manager.lease() as store:
        yield store


def verify_workspace_action(request: Request) -> None:
    """Require an exact loopback Origin matching Host and ``X-ExamNotebook-Action: workspace``."""
    origin = request.headers.get("origin")
    action = request.headers.get("x-examnotebook-action")
    expected_origin = f"{request.url.scheme}://{request.url.netloc}"
    if not origin or origin != expected_origin or action != "workspace":
        raise WorkspaceError(403, "forbidden", "仅接受本机工作区页面发起的写请求。")

    parsed = urlsplit(origin)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.hostname not in ("127.0.0.1", "localhost")
        or request.url.hostname not in ("127.0.0.1", "localhost")
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise WorkspaceError(403, "forbidden", "仅接受本机工作区页面发起的写请求。")


def require_notebook(connection: sqlite3.Connection, notebook_id: str) -> sqlite3.Row:
    """Return the active (non-archived) notebook row or raise 404."""
    row = connection.execute(
        "SELECT id, title, description, subject_category, exam_date, archived, created_at, updated_at "
        "FROM notebooks WHERE id = ? AND archived = 0",
        (str(notebook_id),),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "not_found", "课程不存在或已归档。")
    return row


def _is_workspace_path(path: str) -> bool:
    return any(
        path == prefix or path.startswith(prefix + "/")
        for prefix in _WORKSPACE_PATH_PREFIXES
    )


def _format_validation_error(exc: RequestValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "请求参数校验失败。"
    first = errors[0]
    loc = [str(part) for part in first.get("loc", ()) if part not in ("body", "query", "path")]
    field = ".".join(loc)
    err_type = first.get("type", "")
    if err_type == "extra_forbidden":
        return f"存在不支持的字段：{field}" if field else "存在不支持的额外字段。"
    if err_type == "missing":
        return f"缺少必填字段：{field}" if field else "缺少必填参数。"
    msg = first.get("msg") or "参数格式不正确。"
    return f"参数 {field} 无效：{msg}" if field else f"请求参数无效：{msg}"


def register_workspace_errors(app: FastAPI) -> None:
    """Register workspace exception handlers without altering Phase 0 error shapes."""

    @app.exception_handler(WorkspaceError)
    async def handle_workspace_error(
        _request: Request, exc: WorkspaceError
    ) -> JSONResponse:
        from ..cloud.policy import CLOUD

        message = sanitize_error_text(exc.message) if CLOUD else exc.message
        detail = {"code": exc.code, "message": message}
        if exc.code == "quiz_scope_gap" and hasattr(exc, "quiz_routing"):
            detail["routing"] = exc.quiz_routing
        return JSONResponse(status_code=exc.status, content={"detail": detail})

    @app.exception_handler(sqlite3.OperationalError)
    async def handle_sqlite_error(request: Request, exc: sqlite3.OperationalError):
        code = getattr(exc, "sqlite_errorcode", None)
        # Extended SQLite codes carry their primary result in the low byte.
        busy = (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) if code is not None else (
            str(exc).lower() in {"database is locked", "database is busy", "database table is locked",
                                 "database schema is locked"}
        )
        if not busy:
            raise exc
        return await handle_workspace_error(request, WorkspaceError(
            503, "workspace_busy", "工作区正忙，请稍后刷新核对，再重试。"
        ))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ):
        from ..cloud.policy import CLOUD
        if CLOUD or _is_workspace_path(request.url.path):
            return JSONResponse(
                status_code=422,
                content={
                    "detail": {
                        "code": "invalid_input",
                        "message": _format_validation_error(exc),
                    }
                },
            )
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ):
        if _is_workspace_path(request.url.path):
            if (
                isinstance(exc.detail, dict)
                and "code" in exc.detail
                and "message" in exc.detail
            ):
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=exc.headers,
                )
            code = _HTTP_STATUS_CODES.get(exc.status_code, "request_error")
            message = str(exc.detail) if exc.detail else "请求处理失败。"
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": {"code": code, "message": message}},
                headers=exc.headers,
            )
        return await http_exception_handler(request, exc)
