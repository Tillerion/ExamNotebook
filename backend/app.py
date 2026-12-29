"""ExamNotebook local workspace application."""

import hashlib
import hmac
import json
import mimetypes
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

if "EXAM_CLOUD_PROFILE" in os.environ and os.environ.get("EXAMNOTEBOOK_CLOUD") != "1":
    raise RuntimeError("EXAM_CLOUD_PROFILE requires EXAMNOTEBOOK_CLOUD=1")

if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
    from .cloud.worker import Guard, configure
    _cloud_volume_lock = configure()

from . import subscription, siwc
from .update_check import router as update_router
from .workspace.common import WorkspaceError, register_workspace_errors
from .workspace.concept_graph import router as concept_graph_router
from .workspace.sandbox_host import (
    FORGE_HTML_SANDBOX_CSP as _FORGE_HTML_SANDBOX_CSP,
    SANDBOX_DOCUMENT_CSP as _SANDBOX_DOCUMENT_CSP,
    SANDBOX_HOST_CSP as _SANDBOX_HOST_CSP,
    SANDBOX_HOST_HTML as _SANDBOX_HOST_HTML,
)
from .workspace.conversations import router as conversations_router
from .workspace.db import WorkspaceManager
from .workspace.forge.batch_service import recover_interrupted_forge_batches
from .workspace.forge.book_service import recover_interrupted_study_books
from .workspace.forge.router import router as forge_router
from .workspace.knowledge.answer import validate_answer
from .workspace.knowledge.index_queue import attach_index_service
from .workspace.knowledge.index_routes import router as index_router
from .workspace.knowledge.index_store import load_current_chunks
from .workspace.knowledge.memory import router as memory_router
from .workspace.knowledge.parsers.routes import router as parsers_router
from .workspace.knowledge.provider import (
    generate_answer,
    is_responses_available,
    is_visual_review_available,
)
from .workspace.knowledge.retrieval import DEFAULT_MIN_SCORE, retrieve
from .workspace.knowledge.turn_routes import router as turn_router
from .workspace.knowledge.turns import TurnService
from .workspace.learning_profile import router as learning_profile_router
from .workspace.notebooks import router as notebooks_router
from .workspace.notes import router as notes_router
from .workspace.obsidian.router import router as obsidian_router
from .workspace.office_preview import router as office_preview_router
from .workspace.preferences import router as preferences_router
from .workspace.providers.routes import router as providers_router
from .workspace.settings import router as storage_router
from .workspace.sheets import router as sheets_router
from .workspace.skills import router as skills_router
from .workspace.sources import router as sources_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.workspace = None
    app.state.workspace_error = None
    try:
        app.state.workspace = WorkspaceManager(serving=True)
    except WorkspaceError as error:
        if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" or error.code in ("workspace_busy", "lock_failed"):
            raise
        app.state.workspace_error = (error.status, error.code, error.message)

    app.state.reader_id = None
    if os.getenv("EXAM_CLOUD_PROFILE") == "personal":
        from .cloud.config import key, link

        user = os.environ["EXAM_ACCOUNT"]
        with app.state.workspace.lease() as store:
            path = store.db_path
            stat = path.stat()
            identity = f"reader-v1:{user}:{path}:{stat.st_dev}:{stat.st_ino}:{getattr(stat, 'st_birthtime_ns', '')}"
            app.state.hot_secret = hmac.digest(
                key(link(user) / "service.key"), b"online-cache-v1:" + identity.encode(), "sha256"
            )
            app.state.reader_id = hmac.digest(
                key(link(user) / "service.key"), identity.encode(), "sha256"
            ).hex()

    service = TurnService(
        app.state.workspace,
        load_current_chunks=load_current_chunks,
        retrieve=retrieve,
        generate_answer=generate_answer,
        validate_answer=validate_answer,
        provider_name="offline",
        responses_available_fn=is_responses_available,
        visual_review_available_fn=is_visual_review_available,
        min_score=DEFAULT_MIN_SCORE,
    )
    app.state.turn_service = service
    index_service = attach_index_service(app, app.state.workspace)
    if app.state.workspace is not None:
        try:
            with app.state.workspace.lease() as store:
                recover_interrupted_forge_batches(store)
                recover_interrupted_study_books(store)
        except Exception:
            pass
    try:
        await index_service.start()
        yield
    finally:
        siwc.login.cancel()
        try:
            if batches := getattr(app.state, "forge_batches", None):
                await batches.aclose()
                app.state.forge_batches = None
            if jobs := getattr(app.state, "forge_jobs", None):
                await jobs.aclose()
                app.state.forge_jobs = None
            await index_service.aclose()
        finally:
            try:
                await service.aclose()
            finally:
                if app.state.workspace:
                    app.state.workspace.close()


app = FastAPI(title="ExamNotebook", docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
register_workspace_errors(app)
app.include_router(update_router)
app.include_router(notebooks_router, prefix="/api/v1")
app.include_router(notes_router, prefix="/api/v1")
app.include_router(conversations_router, prefix="/api/v1")
app.include_router(turn_router, prefix="/api/v1")
app.include_router(storage_router, prefix="/api/v1")
app.include_router(sources_router, prefix="/api/v1")
app.include_router(index_router, prefix="/api/v1")
app.include_router(office_preview_router, prefix="/api/v1")
app.include_router(sheets_router, prefix="/api/v1")
app.include_router(preferences_router, prefix="/api/v1")
app.include_router(memory_router, prefix="/api/v1")
app.include_router(providers_router, prefix="/api/v1")
app.include_router(parsers_router, prefix="/api/v1")
app.include_router(forge_router, prefix="/api/v1")
app.include_router(skills_router, prefix="/api/v1")
app.include_router(learning_profile_router, prefix="/api/v1")
app.include_router(concept_graph_router, prefix="/api/v1")
app.include_router(obsidian_router, prefix="/api/v1")


_FORGE_HTML_PREVIEW_PATH_RE = re.compile(
    r"^/api/v1/notebooks/[^/]+/forge/html-artifacts/[^/]+/preview$"
)


def _client_origins():
    import re
    origins = os.getenv("EXAM_CLIENT_GATEWAYS", "").split(",")
    return " ".join(url for url in origins if re.fullmatch(
        r"(?:https://[a-zA-Z0-9.-]+|http://127[.]0[.]0[.]1)(?::[0-9]{1,5})?", url
    ))


_READER_JSON = re.compile(
    r"/api/v1/notebooks/[\w-]+/(?:notes|conversations/[\w-]+/messages|"
    r"forge/(?:mindmaps|reports|quizzes|flashcards|mistakes|bookmarks))"
)


@app.middleware("http")
async def local_content(request: Request, call_next):
    path = request.url.path
    reader = request.headers.get("x-exam-reader")
    if reader is not None and (not reader or reader != getattr(app.state, "reader_id", None)):
        return Response(status_code=403, headers={"Cache-Control": "no-store"})
    if path.startswith("/api/v1/") and (
        request.method == "POST" or path.endswith(("/knowledge/models", "/forge/models"))
    ):
        with subscription.bind_request_login(
            desktop_reader=getattr(request.app.state, "desktop_subscription_reader", False),
        ):
            response = await call_next(request)
    else:
        response = await call_next(request)
    # A fresh successful same-resource read is required to unlock the local
    # copy. Never release an account-wide key or issue one for a failed read.
    hot = request.headers.get("x-exam-hot") if reader else None
    browse = hot and request.method == "POST" and re.fullmatch(
        r"/api/v1/notebooks/[\w-]+/forge/mistakes/browse", path
    )
    json_read = request.method == "GET" and _READER_JSON.fullmatch(path)
    if hot and request.method == "GET" and re.fullmatch(r"/api/v1/notebooks/[\w-]+/notes/[\w-]+", path):
        json_read = True
    canvas = (request.method == "GET" and re.fullmatch(
        r"/api/v1/notebooks/[\w-]+/sources/[\w-]+/(file|preview)", path
    ) and response.headers.get("content-type") == "application/vnd.examnotebook.canvas-stream"
        and response.status_code in (200, 206) and "etag" in response.headers)
    if (hot in ("read", "unlock") and (canvas or ((json_read or browse) and response.status_code == 200
            and response.headers.get("content-type") == "application/json"))):
        binding = request.url.path + "?" + request.url.query + ":" + request.headers.get("range", "")
        material = hmac.digest(app.state.hot_secret, binding.encode(), "sha256").hex()
        if hot == "unlock":
            return Response(status_code=204, headers={"Cache-Control": "no-store", "X-Exam-Unseal": material})
        response.headers["X-Exam-Unseal"] = material
        response.headers["Cache-Control"] = "no-store"
    # Only after Guard, course checks and successful endpoint serialization.
    # Never consume streaming responses or expose validators on errors.
    if (reader and (json_read or browse)
            and response.status_code == 200 and "content-length" in response.headers
            and response.headers.get("content-type") == "application/json"):
        body = b"".join([part async for part in response.body_iterator])
        # FSRS previews include random scheduling jitter. Offline reading has
        # no due queue or ratings and must not invalidate unchanged card text.
        if path.endswith("/forge/flashcards") and request.query_params.get("snapshot") == "1":
            from fastapi.responses import JSONResponse
            body = JSONResponse({"cards": json.loads(body)["cards"]}).body
        version = body
        if hot and path.endswith("/forge/flashcards"):
            # Only the display estimates are randomized. Keep the real due
            # queue, scheduling state, counts and content in the validator.
            deck = json.loads(body)
            for card in deck.get("due_queue", []):
                card.pop("next_intervals", None)
            version = json.dumps(deck, separators=(",", ":")).encode()
        tag = '"' + hashlib.sha256(reader.encode() + request.url.path.encode() + version).hexdigest() + '"'
        headers = dict(response.headers)
        headers.pop("content-length", None)
        headers["etag"] = tag
        unchanged = request.headers.get("if-none-match") == tag
        if unchanged:
            headers.pop("x-exam-unseal", None)
        response = Response(b"" if unchanged else body, status_code=(204 if browse else 304) if unchanged else 200, headers=headers)
    if request.url.path == "/api/v1/sandbox/frame":
        response.headers["Content-Security-Policy"] = _SANDBOX_HOST_CSP
    elif _FORGE_HTML_PREVIEW_PATH_RE.match(request.url.path):
        response.headers["Content-Security-Policy"] = _FORGE_HTML_SANDBOX_CSP
    else:
        connect = " ".join(filter(None, ("'self'", _client_origins())))
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' blob: data:; "
            f"connect-src {connect} https://api.github.com/repos/Tillerion/ExamNotebook/releases; frame-src 'self'; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
        )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/") and request.url.path != "/api/v1/sandbox/frame":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/v1/sandbox/frame", include_in_schema=False)
def sandbox_frame_host():
    return HTMLResponse(_SANDBOX_HOST_HTML)


@app.get("/api/v1/health")
def health():
    payload = {
        "status": "ready",
        **({"workspace_id": app.state.reader_id} if getattr(app.state, "reader_id", None) else {}),
        **({"profile": os.environ.get("EXAM_CLOUD_PROFILE", "strict")} if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1" else {}),
        "subscription_ready": subscription.has_valid_grant(subscription.grant()),
    }
    if os.environ.get("EXAMNOTEBOOK_TEST_MODE") == "1":
        payload["test_mode"] = True
        payload["test_nonce"] = os.environ.get("EXAMNOTEBOOK_TEST_NONCE", "")
    return payload


if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
    # Outermost middleware, including requests to static mounts.
    app.add_middleware(Guard)

assets = Path(os.environ.get("EXAMNOTEBOOK_TEST_DIST") or Path(__file__).resolve().parents[1] / "frontend/dist")
if assets.is_dir():
    # Windows MIME associations can classify the bundled PDF.js worker as plain text.
    mimetypes.add_type("text/javascript", ".mjs")

    @app.get("/playground/genui", include_in_schema=False)
    def serve_genui_playground():
        return FileResponse(assets / "index.html")

    app.mount("/", StaticFiles(directory=assets, html=True), name="frontend")
