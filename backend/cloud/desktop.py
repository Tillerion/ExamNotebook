"""Opt-in loopback static frontend for a WebView that shares a running gateway."""

import mimetypes
import os
import re
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, HTMLResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..workspace.sandbox_host import (
    FORGE_HTML_HOST_CSP,
    FORGE_HTML_HOST_HTML,
    SANDBOX_HOST_CSP,
    SANDBOX_HOST_HTML,
)


def frontend(origin):
    if not re.fullmatch(
        r"(?:https://[A-Za-z0-9.-]+[.]ts[.]net:8443|http://127[.]0[.]0[.]1:[0-9]{1,5})",
        origin,
    ):
        raise ValueError("invalid EXAM_DESKTOP_GATEWAY")
    root = Path(__file__).resolve().parents[2] / "frontend/dist"
    mimetypes.add_type("text/javascript", ".mjs")
    mimetypes.add_type("font/woff2", ".woff2")
    html = (
        (root / "index.html")
        .read_text("utf8")
        .replace("<head>", f'<head><meta name="exam-gateway" content="{origin}">', 1)
    )

    sandbox_enabled = os.environ.get("EXAM_CLOUD_PROFILE") != "strict"
    frame_src = "'self'" if sandbox_enabled else "'none'"

    async def index(request):
        return HTMLResponse(
            html,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "font-src 'self' data:; img-src 'self' data: blob:; media-src 'self' blob:; "
                f"frame-src {frame_src}; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; "
                f"form-action 'none'; connect-src 'self' {origin}",
            },
        )

    async def sandbox_frame(request):
        if not sandbox_enabled:
            return Response(status_code=403, headers={"Cache-Control": "no-store"})
        return HTMLResponse(
            SANDBOX_HOST_HTML,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": SANDBOX_HOST_CSP,
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def sandbox_html_host(request):
        if not sandbox_enabled:
            return Response(status_code=403, headers={"Cache-Control": "no-store"})
        return HTMLResponse(
            FORGE_HTML_HOST_HTML,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": FORGE_HTML_HOST_CSP,
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def manifest(request):
        return FileResponse(
            root / "manifest.webmanifest",
            media_type="application/manifest+json",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/sandbox/frame", sandbox_frame, methods=["GET", "HEAD"]),
            Route("/sandbox/html-host", sandbox_html_host, methods=["GET", "HEAD"]),
            Route("/manifest.webmanifest", manifest),
            *[
                Mount("/" + name, app=StaticFiles(directory=root / name))
                for name in ("assets", "fonts", "icons")
            ],
        ]
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    app.state.frontend_only = True
    return app
