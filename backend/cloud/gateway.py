"""Single-worker ASGI gateway. Business traffic is bearer-only. Browser rotation is same-origin."""

import asyncio
import json
import mimetypes
import os
import re
import sys
import time
from collections import Counter, deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from ..workspace.sandbox_host import (
    FORGE_HTML_HOST_CSP,
    FORGE_HTML_HOST_HTML,
    SANDBOX_HOST_CSP,
    SANDBOX_HOST_HTML,
)
from .public_assets import PUBLIC_CACHE, public_asset
from .auth import MIB, Auth
from .config import (
    CAPABILITIES,
    INTERNAL_HOST,
    PERSONAL,
    PROFILE,
    account,
    check_runtime,
    key,
    link,
    sign,
    target,
)

FORWARD = {
    "idempotency-key",
    "content-type",
    "range",
    "x-exam-reader",
    "x-exam-hot",
    "if-none-match",
    "x-examnotebook-preview",
    "x-examnotebook-turn-intent",
}
RETURN = {
    "x-overview-source",
    "x-forge-pdf-fallback",
    "x-forge-pdf-engine",
    "x-examnotebook-export-filename",
    "x-examnotebook-export-kind",
    "x-examnotebook-attachment-count",
    "content-type",
    "content-disposition",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "x-exam-unseal",
    "last-modified",
    "content-security-policy",
    "referrer-policy",
    "vary",
    "retry-after",
}
METHODS = "GET, HEAD, POST, PUT, PATCH, DELETE"
_WENYUAN_SHARDS = ("000-core", *(f"{i:03d}-ext" for i in range(1, 9)))
PUBLIC_FONT_PATHS: frozenset[bytes] = frozenset(
    path.encode("ascii")
    for path in (
        "/fonts/google-sans-text/GoogleSansText-Variable.woff2",
        "/fonts/outfit/outfit-latin.woff2",
        "/fonts/tex-gyre-termes/termes-400.woff2",
        "/fonts/tex-gyre-termes/termes-700.woff2",
        "/fonts/tex-gyre-termes/termes-400-italic.woff2",
        "/fonts/tex-gyre-termes/termes-700-italic.woff2",
        *(
            f"/fonts/wenyuan-serif-sc/wenyuan-serif-{w}-{s}.woff2"
            for w in (400, 500, 600, 700)
            for s in _WENYUAN_SHARDS
        ),
        *(f"/fonts/wenyuan-sans-sc/wenyuan-sans-sc-{s}.woff2" for s in _WENYUAN_SHARDS),
        *(f"/fonts/wenyuan-rounded-sc/wenyuan-rounded-sc-{s}.woff2" for s in _WENYUAN_SHARDS),
    )
)
PATH = re.compile(rb"/(?:api/v1|auth)(?:/[A-Za-z0-9_-]+(?:\.pdf)?)+")
_SKILL_SEG = rb"(?!\.+(?:/|$))(?:[A-Za-z0-9_.-]|(?::|%3[Aa]))+"
PERSONAL_SKILL_PATH = re.compile(
    rb"/api/v1/skills/(?!.*\.\.)" + _SKILL_SEG + rb"(?:/" + _SKILL_SEG + rb")*"
)
TURN = re.compile(
    r"/api/v1/notebooks/[\w-]+/conversations/[\w-]+/(?:turns|messages/[\w-]+/regenerate)"
)
STREAM_DOWNLOAD = re.compile(
    r"/api/v1/notebooks/[\w-]+/sources/[\w-]+/(?:file|preview(?:\.pdf)?)"
)
WEB_PATH = "/api/v1/auth"
WEB_COOKIE = "__Secure-exam_refresh"
COOKIE_FLAGS = {
    "path": WEB_PATH,
    "secure": True,
    "httponly": True,
    "samesite": "strict",
}


def clear_cookie(response):
    response.delete_cookie(WEB_COOKIE, **COOKIE_FLAGS)
    return response


MAX_BODY = 129 * MIB
BUSINESS_PER_MINUTE = 600
BUSINESS_CONCURRENCY = 24


class Refused(Exception):
    def __init__(self, status):
        self.status = status


def log_interruption(exc):
    # Never format the exception, its cause, locals, source text or filenames.
    category = (
        "session" if isinstance(exc, Refused) and exc.status == 401 else
        "timeout" if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else
        "transport" if isinstance(exc, (httpx.HTTPError, OSError)) else
        "internal"
    )
    frames = []
    trace = exc.__traceback__
    while trace:
        code = trace.tb_frame.f_code
        if code.co_filename == __file__ and code.co_name in {
            "__call__", "dispatch", "proxy", "relay", "revoked", "check_session", "output"
        }:
            frames.append(code.co_name)
        trace = trace.tb_next
    message = f"gateway stream {category} {'/'.join(frames)}"
    try:
        destination = os.getenv("EXAM_CLOUD_LOG")
        if destination:
            path = Path(destination)
            if path.is_absolute() and path.suffix.lower() == ".log" and not path.is_symlink():
                with path.open("a", encoding="utf-8") as out:
                    print(datetime.now(UTC).isoformat(), message, file=out)
        elif sys.stderr is not None:
            print(message, file=sys.stderr)
    except (OSError, ValueError, AttributeError):
        pass


def error(status):
    return JSONResponse(
        {
            "detail": {
                "code": "gateway",
                "message": {
                    401: "请重新登录。",
                    403: "云端未开放该操作。",
                    413: "请求体过大。",
                    429: "请求频繁，请稍后重试。",
                    502: "工作区不可用。",
                    504: "工作区响应超时。",
                }.get(status, "请求无效。"),
            }
        },
        status,
    )


def validate_map():
    mapping = json.loads(os.environ["EXAM_BACKENDS"])
    if not mapping or len(set(mapping.values())) != len(mapping):
        raise ValueError("one distinct backend per account")
    if PERSONAL:
        from .auth import db

        with db() as conn:
            owners = [row[0] for row in conn.execute("SELECT name FROM accounts")]
        if len(owners) != 1 or list(mapping) != owners:
            raise ValueError("personal profile requires exactly its one owner")
    for user, url in mapping.items():
        account(user)
        parts = urlsplit(url)
        # Docker service names are derived from trusted deployment configuration.
        if not parts.port or url not in (
            f"http://127.0.0.1:{parts.port}",
            f"http://worker-{user}:{parts.port}",
        ):
            raise ValueError("invalid internal service")
        if PERSONAL and parts.hostname != "127.0.0.1":
            raise ValueError("personal backend must be loopback")
        key(link(user) / "service.key")
    return mapping


class Window:
    def __init__(self):
        self.times = deque()

    def charge(self, count):
        now = time.monotonic()
        while self.times and self.times[0] < now - 60:
            self.times.popleft()
        if len(self.times) >= count:
            raise Refused(429)
        self.times.append(now)


async def chunks(request, maximum):
    size = 0
    async with asyncio.timeout(90):
        async for block in request.stream():
            size += len(block)
            if size > maximum:
                raise Refused(413)
            if block:
                yield block


async def credentials(request):
    media_type = request.headers.get("content-type", "").split(";", 1)[0]
    if media_type.strip().lower() != "application/json":
        raise Refused(400)
    try:
        data = json.loads(b"".join([b async for b in chunks(request, 4096)]))
        if not isinstance(data, dict) or not all(
            isinstance(v, str) and len(v) <= 256 and v.isprintable()
            for v in data.values()
        ):
            raise Refused(400)
        return data
    except (ValueError, RecursionError):
        raise Refused(400) from None


class Gateway:
    def __init__(self, verified_ip=None):
        self.verified_ip = verified_ip
        check_runtime()
        self.backends = validate_map()
        self.origin = os.environ["EXAM_ORIGIN"]
        url = urlsplit(self.origin)
        if (
            not url.hostname
            or "*" in self.origin
            or url.username is not None
            or self.origin != f"{url.scheme}://{url.netloc}"
            or (
                url.scheme != "https"
                and not (url.scheme == "http" and url.hostname == "127.0.0.1")
            )
        ):
            raise ValueError("one exact HTTPS origin required")
        self.host = url.netloc
        self.origins = {self.origin}
        for entry in filter(None, os.getenv("EXAM_CLIENT_ORIGINS", "").split(",")):
            parts = urlsplit(entry)
            if not parts.port or entry != f"http://127.0.0.1:{parts.port}":
                raise ValueError("expected exact loopback client origin")
            self.origins.add(entry)
        # Windows may register module workers as text/plain. Keep nosniff enabled.
        mimetypes.add_type("text/javascript", ".mjs")
        mimetypes.add_type("font/woff2", ".woff2")
        self.dist = Path(__file__).resolve().parents[2] / "frontend/dist"
        self.auth = Auth()
        self.active = Counter()
        self.passwords = asyncio.Semaphore(2)
        self.logins = Window()
        self.rates = {name: Window() for name in self.backends}
        self.attempts = {name: Window() for name in self.backends}
        self.bind_issues = {name: Window() for name in self.backends}
        self.bind_verifies = Window()
        self.unknown = Window()

    @asynccontextmanager
    async def lifespan(self, app):
        from filelock import FileLock

        from .auth import AUTH

        with FileLock(str(AUTH / "gateway.lock"), timeout=0):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(180, connect=4, pool=4, write=90),
                limits=httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=3.0),
                trust_env=False,
                follow_redirects=False,
            ) as client:
                self.client = client
                yield

    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        started = False
        public = False

        async def output(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = message["headers"]
                headers.extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-accel-buffering", b"no"),
                    ]
                )
                if request.headers.get("origin") in self.origins:
                    headers.extend(
                        [
                            (
                                b"access-control-allow-origin",
                                request.headers["origin"].encode(),
                            ),
                            (b"vary", b"Origin"),
                            (
                                b"access-control-expose-headers",
                                b"Content-Disposition, Content-Range, Accept-Ranges, ETag, X-Forge-Pdf-Fallback, X-Forge-Pdf-Engine, X-Overview-Source, X-ExamNotebook-Export-Filename, X-ExamNotebook-Export-Kind, X-ExamNotebook-Attachment-Count",
                            ),
                            (b"access-control-allow-methods", METHODS.encode()),
                            (
                                b"access-control-allow-headers",
                                b"Authorization, Content-Type, Range, X-ExamNotebook-Action, X-ExamNotebook-Turn-Intent, X-ExamNotebook-Preview, Idempotency-Key, Cache-Control, Pragma",
                            ),
                        ]
                    )
                if not public:
                    headers.append((b"cache-control", b"no-store"))
            await send(message)

        try:
            async with asyncio.timeout(900):
                reply = await self.dispatch(request, output)
                if reply is not None:
                    public = (
                        request.url.path.startswith(("/assets/", "/fonts/"))
                        and reply.headers.get("cache-control") == PUBLIC_CACHE
                    )
                    await reply(scope, receive, output)
                return
        except ClientDisconnect:
            return
        except Exception as exc:
            if started:
                log_interruption(exc)
                # Leave the body incomplete. Uvicorn closes the transport without
                # printing an exception traceback (which includes local paths).
                return
            if isinstance(exc, Refused):
                status = exc.status
            elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                status = 504
            elif isinstance(exc, (httpx.HTTPError, OSError)):
                status = 502
            else:
                raise
        await error(status)(scope, receive, output)

    async def dispatch(self, req, send):
        headers = req.headers
        if PERSONAL:
            # ASGI entry points outside the bundled launcher must also fail closed.
            from ipaddress import ip_address, ip_network

            host, port = req.scope["server"]
            if host == "127.0.0.1":
                if (
                    self.origin != f"http://127.0.0.1:{port}"
                    or not req.client
                    or req.client.host != "127.0.0.1"
                ):
                    raise Refused(403)
            elif (
                req.scope["scheme"] != "https"
                or port != 8443
                or ip_address(host) not in ip_network("100.64.0.0/10")
                or self.verified_ip != host
                or not req.client
                or ip_address(req.client.host) not in ip_network("100.64.0.0/10")
            ):
                raise Refused(403)
        if headers.getlist("host") != [self.host] or (
            headers.getlist("origin")
            and (
                len(headers.getlist("origin")) != 1
                or headers["origin"] not in self.origins
            )
        ):
            raise Refused(403)
        if (
            any(
                k.startswith(
                    (
                        "x-tenant",
                        "x-user",
                        "x-account",
                        "x-backend",
                        "x-cloud",
                        "x-profile",
                        "x-exam-profile",
                        "x-exam-cloud",
                        "x-forwarded",
                        "forwarded",
                        "x-real-ip",
                        "x-examnotebook-tenant",
                        "x-examnotebook-backend",
                        "x-examnotebook-user",
                        "x-original-url",
                        "x-rewrite-url",
                    )
                )
                for k in headers
            )
            or not (
                PATH.fullmatch(req.scope["raw_path"])
                or (
                    PERSONAL
                    and req.method in ("PATCH", "DELETE")
                    and PERSONAL_SKILL_PATH.fullmatch(req.scope["raw_path"])
                )
                or (
                    req.method in ("GET", "HEAD")
                    and (
                        re.fullmatch(
                            rb"/(?:sw[.]js|manifest[.]webmanifest|icons/(?:app[.]svg|(?:192|512)[.]png)|assets/[A-Za-z0-9._-]+)?",
                            req.scope["raw_path"],
                        )
                        or req.scope["raw_path"] in PUBLIC_FONT_PATHS
                        or (
                            PERSONAL
                            and req.scope["raw_path"] in (b"/sandbox/frame", b"/sandbox/html-host")
                        )
                    )
                )
            )
            or len(req.scope["query_string"]) > 4096
            or any(
                name.lower()
                in (
                    "profile",
                    "tenant",
                    "tenant_id",
                    "user_id",
                    "backend",
                    "access_token",
                    "refresh_token",
                    "token",
                    "account",
                )
                for name in req.query_params
            )
        ):
            raise Refused(403)
        if req.method == "OPTIONS":
            return Response(status_code=204)
        if req.method not in METHODS.split(", ") or "content-encoding" in headers:
            raise Refused(400)
        path = req.scope["path"]
        if path == "/sw.js" and req.method in ("GET", "HEAD"):
            worker = await StaticFiles(directory=self.dist).get_response("sw.js", req.scope)
            worker.headers["content-type"] = "text/javascript"
            worker.headers["cache-control"] = "no-cache"
            return worker
        if path in (
            "/manifest.webmanifest",
            "/icons/192.png",
            "/icons/512.png",
            "/icons/app.svg",
        ):
            static = await StaticFiles(directory=self.dist).get_response(
                path[1:], req.scope
            )
            static.headers["content-type"] = (
                "application/manifest+json"
                if path.endswith(".webmanifest")
                else "image/svg+xml"
                if path.endswith(".svg")
                else "image/png"
            )
            return static
        if path == "/" and (self.dist / "index.html").is_file():
            html = (self.dist / "index.html").read_text("utf-8")
            frame_src = "'self'" if PERSONAL else "'none'"
            return HTMLResponse(
                html.replace("<head>", '<head><meta name="exam-cloud" content="1">'
                             f'<meta name="exam-profile" content="{PROFILE}">', 1),
                headers={
                    "Content-Security-Policy": f"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; object-src 'none'; frame-ancestors 'none'; frame-src {frame_src}; form-action 'none'; base-uri 'none'",
                    "Referrer-Policy": "no-referrer",
                },
            )
        if path == "/sandbox/frame" and req.method in ("GET", "HEAD"):
            if not PERSONAL:
                raise Refused(403)
            return HTMLResponse(
                SANDBOX_HOST_HTML,
                headers={
                    "Content-Security-Policy": SANDBOX_HOST_CSP,
                    "Referrer-Policy": "no-referrer",
                },
            )
        if path == "/sandbox/html-host" and req.method in ("GET", "HEAD"):
            if not PERSONAL:
                raise Refused(403)
            return HTMLResponse(
                FORGE_HTML_HOST_HTML,
                headers={
                    "Content-Security-Policy": FORGE_HTML_HOST_CSP,
                    "Referrer-Policy": "no-referrer",
                },
            )
        if path.startswith("/fonts/") and (self.dist / "fonts").is_dir():
            font_resp = await StaticFiles(directory=self.dist / "fonts").get_response(
                path[7:], req.scope
            )
            if font_resp.status_code in (200, 206, 304):
                font_resp.headers.setdefault("Cache-Control", PUBLIC_CACHE)
            return font_resp
        if path.startswith("/assets/") and (self.dist / "assets").is_dir():
            return await public_asset(self.dist / "assets", path[8:], req)
        if path == "/auth/health" and req.method == "GET":
            return JSONResponse({"status": "ready"})
        browser = path.startswith(WEB_PATH + "/")
        cookie = req.cookies.get(WEB_COOKIE, "")
        if browser:
            if (
                req.method != "POST"
                or headers.getlist("origin") != [self.origin]
                or headers.getlist("sec-fetch-site") != ["same-origin"]
                or headers.getlist("x-exam-session") != ["browser"]
                or len(headers.getlist("cookie")) > 1
            ):
                raise Refused(403)
            path = path[len("/api/v1") :]
            if path not in (
                "/auth/login",
                "/auth/refresh",
                "/auth/logout",
                "/auth/logout-all",
                "/auth/password",
                "/auth/android-bind",
            ):
                raise Refused(403)
        elif (
            path.startswith("/auth/")
            and req.method == "POST"
            and (
                cookie
                or "x-exam-session" in headers
                or headers.get("origin") == self.origin
                or headers.get("sec-fetch-site") == "same-origin"
            )
        ):
            raise Refused(403)
        if path in ("/auth/login", "/auth/refresh") and req.method == "POST":
            if browser and path == "/auth/refresh" and not cookie:
                return Response(status_code=204)
            self.logins.charge(40)
            data = await credentials(req)
            if path == "/auth/login" and data.keys() == {"username", "password"}:
                user = data["username"]
                # Existing single-account deployments may predate the desktop owner name.
                if PERSONAL and browser and user == "owner":
                    user = next(iter(self.backends))
                self.attempts.get(user, self.unknown).charge(8)
                if self.passwords.locked():
                    raise Refused(429)
                async with self.passwords:
                    result = await asyncio.to_thread(
                        self.auth.login,
                        user,
                        data["password"],
                        browser=browser,
                        previous=cookie,
                    )
            elif browser and path == "/auth/refresh" and data.keys() <= {"expected"}:
                result = await asyncio.to_thread(
                    self.auth.refresh,
                    cookie,
                    browser=True,
                    expected=data.get("expected"),
                )
            elif (
                not browser
                and path == "/auth/refresh"
                and data.keys() == {"refresh_token"}
            ):
                result = await asyncio.to_thread(
                    self.auth.refresh, data["refresh_token"]
                )
            else:
                raise Refused(400)
            if browser and result:
                refresh = result.pop("refresh_token")
                expiry = result.pop("cookie_expires")
                if PERSONAL and path == "/auth/login" and user != data["username"]:
                    result["personal_name"] = user
                response = JSONResponse(result)
                response.set_cookie(
                    WEB_COOKIE,
                    refresh,
                    max_age=max(0, expiry - int(time.time())),
                    **COOKIE_FLAGS,
                )
                return response
            return JSONResponse(result) if result else error(401)
        if path == "/auth/android-bind/verify" and req.method == "POST":
            if not PERSONAL:
                raise Refused(403)
            if (
                browser
                or "cookie" in headers
                or "authorization" in headers
                or "origin" in headers
                or "sec-fetch-site" in headers
                or "x-exam-session" in headers
            ):
                raise Refused(403)
            self.bind_verifies.charge(40)
            data = await credentials(req)
            if data.keys() != {"code", "challenge"}:
                raise Refused(400)
            verified = await asyncio.to_thread(
                self.auth.consume_android_bind,
                data["code"],
                data["challenge"],
                expected_origin=self.origin,
            )
            if not verified:
                return error(401)
            account_row, identity = verified
            user = identity["account_id"]
            if user not in self.backends:
                raise Refused(403)
            workspace = await self._personal_workspace(user, account_row)
            if workspace != identity["workspace_id"]:
                raise Refused(403)
            return JSONResponse(identity)

        if len(headers.getlist("authorization")) != 1 or not headers[
            "authorization"
        ].startswith("Bearer "):
            raise Refused(401)
        token = headers["authorization"][7:]
        logout = path in ("/auth/logout", "/auth/logout-all") and req.method == "POST"
        watch = None
        if not browser and (
            (req.method == "POST" and TURN.fullmatch(path))
            or (req.method == "GET" and STREAM_DOWNLOAD.fullmatch(path))
        ):
            row, watch = await asyncio.to_thread(self.auth.admit_turn, token)
        else:
            row = await asyncio.to_thread(
                self.auth.current,
                token,
                logout,
                all_devices=path == "/auth/logout-all",
                cookie=cookie if browser else None,
            )
        if not row:
            raise Refused(401)
        if logout:
            response = Response(status_code=204)
            return clear_cookie(response) if browser else response
        user = row["name"]
        if path == "/auth/password" and req.method == "POST":
            self.logins.charge(40)
            self.attempts.get(user, self.unknown).charge(8)
            data = await credentials(req)
            if data.keys() != {"current_password", "new_password"}:
                raise Refused(400)
            if self.passwords.locked():
                raise Refused(429)
            async with self.passwords:
                status = await asyncio.to_thread(
                    self.auth.change_password,
                    token,
                    data["current_password"],
                    data["new_password"],
                )
            if status != 204:
                return error(status)
            response = Response(status_code=204)
            return clear_cookie(response) if browser else response
        if user not in self.backends:
            raise Refused(403)
        self.rates[user].charge(BUSINESS_PER_MINUTE)
        if path == "/auth/me" and req.method == "GET":
            if PERSONAL:
                workspace = await self._personal_workspace(user, row)
                if workspace:
                    gen = await asyncio.to_thread(self.auth.account_generation, user)
                    row = dict(
                        row,
                        account_id=user,
                        account_generation=gen,
                        workspace_id=workspace,
                    )
            return JSONResponse(dict(row, profile=PROFILE, capabilities=CAPABILITIES))
        if path == "/auth/android-bind" and req.method == "POST":
            if not PERSONAL:
                raise Refused(403)
            self.bind_issues[user].charge(30)
            data = await credentials(req)
            if data.keys() != {"challenge"}:
                raise Refused(400)
            workspace = await self._personal_workspace(user, row)
            if not workspace:
                raise Refused(403)
            try:
                issued = await asyncio.to_thread(
                    self.auth.issue_android_bind,
                    token,
                    origin=self.origin,
                    workspace_id=workspace,
                    challenge=data["challenge"],
                    cookie=cookie if browser else None,
                )
            except ValueError:
                raise Refused(400) from None
            if not issued:
                raise Refused(401)
            return JSONResponse(issued)
        if not path.startswith("/api/v1/"):
            raise Refused(403)
        # Reading models is a workspace operation. In strict mode, explicit
        # directory refresh is blocked; personal mode allows refreshing saved
        # provider catalogs and TTS voices without exposing write credentials.
        if (not PERSONAL and req.method == "GET" and path.rstrip("/").endswith(("/models", "/forge/tts/options"))
                and any(name.lower() == "refresh" for name in req.query_params)):
            raise Refused(403)
        if self.active[user] >= BUSINESS_CONCURRENCY + int(path.endswith("/cancel")):
            raise Refused(429)
        self.active[user] += 1
        try:
            await self.proxy(req, send, row, token, watch)
        finally:
            self.active[user] -= 1

    async def _personal_workspace(self, user, row):
        # Do not advertise capabilities until the worker accepts the signed profile.
        assertion = sign(
            key(link(user) / "service.key"),
            "workspace",
            30,
            sub=user,
            request="GET /api/v1/health?",
            policy=row,
            profile=PROFILE,
        )
        health = await self.client.get(
            self.backends[user] + "/api/v1/health",
            headers={"host": INTERNAL_HOST, "x-exam-cloud": assertion},
            timeout=5,
        )
        if health.status_code != 200 or health.json().get("profile") != PROFILE:
            raise Refused(403)
        workspace = health.json().get("workspace_id")
        if isinstance(workspace, str) and re.fullmatch("[0-9a-f]{64}", workspace):
            return workspace
        return None

    async def proxy(self, req, send, row, token, watch=None):
        user = row["name"]
        upload = req.scope["path"].endswith(("/sources", "/chat-attachments"))
        maximum = MAX_BODY if upload else 16 * MIB
        length = req.headers.get("content-length")
        if length and (
            not length.isdecimal() or len(length) > 10 or int(length) > maximum
        ):
            raise Refused(413)
        url = httpx.URL(
            self.backends[user] + req.scope["path"],
            query=req.scope["query_string"] or None,
        )
        secret = key(link(user) / "service.key")
        path_part, _, query_part = url.raw_path.partition(b"?")
        signed_request = (
            req.scope["method"]
            + " "
            + path_part.decode("ascii")
            + "?"
            + query_part.decode("ascii")
        )
        assertion = sign(
            secret,
            "workspace",
            30,
            sub=user,
            request=signed_request,
            policy=row,
            profile=PROFILE,
        )
        headers = {k: v for k, v in req.headers.items() if k in FORWARD}
        headers.update(
            {
                "host": INTERNAL_HOST,
                "origin": "http://127.0.0.1",
                "x-examnotebook-action": "workspace",
                "x-exam-cloud": assertion,
                "accept-encoding": "identity",
            }
        )
        if length:
            headers["content-length"] = length
        uploaded = asyncio.Event()
        streaming = False
        stopped = False

        def check_session():
            if streaming:
                return watch() and key(link(user) / "service.key") == secret
            return self.auth.current(token) == row

        async def check():
            nonlocal stopped
            try:
                async with asyncio.timeout(0.30):
                    if await asyncio.to_thread(check_session) and not stopped:
                        return
            except Exception as exc:
                log_interruption(exc)
            stopped = True
            raise Refused(401)

        async def body():
            async for block in chunks(req, maximum):
                yield block
            uploaded.set()

        no_body = (req.method in {"GET", "HEAD", "DELETE"} and length is None
                   and "transfer-encoding" not in req.headers)
        if no_body:
            uploaded.set()

        async def relay():
            nonlocal streaming
            upstream = self.client.build_request(
                req.method, url, headers=headers, content=None if no_body else body()
            )
            upstream.headers.pop("cookie", None)
            res = await self.client.send(upstream, stream=True)
            try:
                if 300 <= res.status_code < 400 and not (
                    res.status_code == 304 and req.method == "GET"
                    and "x-exam-reader" in headers and "if-none-match" in headers
                    and res.headers.get("etag") == headers["if-none-match"]
                ):
                    raise Refused(502)
                is_turn_stream = (
                    req.method == "POST"
                    and res.status_code == 200
                    and res.headers.get("content-type", "").partition(";")[0].strip().lower()
                    == "text/event-stream"
                )
                is_file_stream = (
                    req.method == "GET"
                    and STREAM_DOWNLOAD.fullmatch(req.scope["path"]) is not None
                    and res.status_code in (200, 206)
                )
                streaming = watch is not None and (is_turn_stream or is_file_stream)
                if streaming:
                    await check()
                await send(
                    {
                        "type": "http.response.start",
                        "status": res.status_code,
                        "headers": [
                            (k.lower(), v)
                            for k, v in res.headers.raw
                            if k.decode().lower() in RETURN
                        ],
                    }
                )
                last_check = time.monotonic()
                async for chunk in res.aiter_raw():
                    if streaming:
                        now = time.monotonic()
                        if is_turn_stream or now - last_check >= 0.2:
                            await check()
                            last_check = now
                    await send(
                        {"type": "http.response.body", "body": chunk, "more_body": True}
                    )
                await send({"type": "http.response.body", "body": b""})
            finally:
                await res.aclose()

        async def disconnected():
            await uploaded.wait()
            while True:
                msg = await req.receive()
                if msg["type"] == "http.disconnect":
                    return
                # Defensive yield: body() already drained request stream; never spin on unexpected messages.
                await asyncio.sleep(0.05)

        async def revoked():
            while True:
                await asyncio.sleep(0.25 if watch else 1)
                if watch:
                    await check()
                elif await asyncio.to_thread(self.auth.current, token) != row:
                    raise Refused(401)

        tasks = [asyncio.create_task(coro()) for coro in (relay, disconnected, revoked)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def create_app(*, verified_ip=None):
    gateway = Gateway(verified_ip)
    return Starlette(routes=[Route("/{rest:path}", gateway)], lifespan=gateway.lifespan)
