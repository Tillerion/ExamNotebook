"""One identity per process, initialized before app lifespan or any background service."""

import os
import re
import time

import anyio
import jwt
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from ..workspace.common import WorkspaceError
from . import policy
from .config import (
    INTERNAL_HOST,
    PERSONAL,
    PROFILE,
    check_runtime,
    key,
    link,
    target,
    verify,
)

ID = r"[0-9a-f-]{36}"
ALLOWED = re.compile(
    rf"/api/v1/(?:health|knowledge/provider|knowledge/parsers/settings|settings/(?:learning|code-palette)"
    rf"|providers(?:/(?:slots|presets|web-search/(?:config|test)|{ID}(?:/test|/models(?:/auto-select)?)?))?"
    rf"|conversations/cleanup-empty|notebooks(?:/{ID}(?:/"
    rf"(?:overview/generate|learning-settings(?:/sharing)?|composer-defaults|memories(?:/{ID})?"
    rf"|notes(?:/(?:{ID}|from-chat-turns?))?|note-assets/{ID}/content|source-folders(?:/{ID})?"
    rf"|chat-attachments(?:/{ID}(?:/content|/save-to-sources)?)?"
    rf"|sources(?:/move|/{ID}(?:/(?:file|assets/{ID}|content|properties|epub-chapters|annotations(?:/[0-9]+)?|index|preview(?:\.pdf)?|sheets|cells))?)?"
    rf"|conversations(?:/{ID}(?:/(?:set-primary|branch|context|compact|pending-attachments|export-markdown"
    rf"|messages(?:/{ID}/(?:ui-state|question-images/[0-9]+))?|turns(?:/{ID}/cancel)?))?)?)"
    rf")?)?)"
)


def allowed(method, path):
    from .routes import permitted

    return permitted(method, path, PERSONAL) and (
        PERSONAL or bool(ALLOWED.fullmatch(path))
    )


def configure():
    from filelock import FileLock

    check_runtime()
    policy.current()
    if PERSONAL:
        from .personal import directories

        directories()
        os.environ.update(
            EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY="1",
            HF_HUB_OFFLINE="1",
            EXAMNOTEBOOK_WORKSPACE_RESPONSES="0",
            EXAMNOTEBOOK_WORKSPACE_VISUAL_REVIEW="0",
        )
        # WorkspaceManager takes the actual config and workspace locks before verification.
        return None
    home = policy.home()
    config = home / "config"
    volume = home / "workspace"
    config.mkdir(parents=True, exist_ok=True)
    if (
        any(p.is_symlink() or p.resolve() != p for p in (config, home, volume))
        or any(
            (config / name).exists()
            for name in ("workspace-location.json", "workspace-next.json")
        )
        or os.environ.get("EXAMNOTEBOOK_SECRET_KEY")
    ):
        raise RuntimeError("cloud workspace must be fixed and private")
    # Hold the lock on the real volume even when containers have separate /tmp mounts.
    volume_lock = FileLock(str(home / ".worker.lock"), timeout=0, thread_local=False)
    volume_lock.acquire()
    marker = home / "account"
    if not marker.exists():
        if volume.exists() or (config / "master.key").exists():
            raise RuntimeError("unbound workspace")
        with marker.open("x") as file:
            file.write(policy.USER)
    if marker.read_text() != policy.USER:
        raise RuntimeError("wrong account volume")
    if (volume / "workspace.sqlite3").exists() and not (
        config / "master.key"
    ).is_file():
        raise RuntimeError("master.key missing")
    os.environ.update(
        EXAMNOTEBOOK_CONFIG_DIR=str(config),
        EXAMNOTEBOOK_DATA_DIR=str(volume),
        LOCALAPPDATA=str(home),
        EXAMNOTEBOOK_MODEL_DIR=str(home / "models"),
        EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY="1",
        HF_HUB_OFFLINE="1",
        EXAMNOTEBOOK_OFFICE_MAX_JOBS="1",
        EXAMNOTEBOOK_OFFICE_MAX_OUTPUT_BYTES=str(64 * 1024**2),
    )
    from ..workspace.providers.crypto import _load_or_create_master_key

    _load_or_create_master_key()
    policy.current()
    return volume_lock


class Guard:
    def __init__(self, app):
        self.app = app
        self.key = key(link(policy.USER) / "service.key")
        self.used = {}

    def authorize(self, scope):
        headers = Headers(scope=scope)
        try:
            if PERSONAL and (
                scope["server"][0] != "127.0.0.1"
                or scope["client"][0] != "127.0.0.1"
                or headers.getlist("host") != [INTERNAL_HOST]
            ):
                policy.forbidden()
            claim = verify(headers["x-exam-cloud"], self.key, "workspace")
            row = policy.enabled()
            if (
                claim["sub"] != policy.USER
                or claim["request"] != target(scope)
                or claim["policy"] != row
                or claim.get("profile", "strict") != PROFILE
                or not allowed(scope["method"], scope["path"])
                or claim["jti"] in self.used
            ):
                policy.forbidden()
            now = time.time()
            self.used = {k: v for k, v in self.used.items() if v > now}
            self.used[claim["jti"]] = claim["exp"]
            if "/web-search/" in scope["path"]:
                policy.search()
        except (KeyError, jwt.InvalidTokenError, ValueError):
            policy.forbidden()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        reservation = None
        try:
            self.authorize(scope)
            if scope["method"] in ("POST", "PUT", "PATCH") and not scope[
                "path"
            ].endswith("/cancel"):
                # Chunked requests reserve the largest accepted body up front.
                headers = Headers(scope=scope)
                size = int(headers.get("content-length", 129 * 1024**2))
                reservation = policy.reserve(size + 65536)
                await anyio.to_thread.run_sync(reservation.__enter__)
        except WorkspaceError as e:
            return await JSONResponse(
                {"detail": {"code": e.code, "message": e.message}}, e.status
            )(scope, receive, send)
        scope["headers"] = [
            (k, b"127.0.0.1" if PERSONAL and k == b"host" else v)
            for k, v in scope["headers"]
            if k != b"x-exam-cloud"
        ]
        try:
            await self.app(scope, receive, send)
        finally:
            if reservation:
                reservation.__exit__(None, None, None)
