"""Independent SIWC browser consent and Windows registration. Only the local user and OpenAI handle consent."""

import base64
import hashlib
import hmac
import json
import threading
import os
import secrets
import tempfile
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from . import subscription

try:
    import msvcrt
    import win32crypt
except (ImportError, OSError):
    win32crypt = None

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
ID_TOKEN_CLOCK_SKEW_SECONDS = 5
APP = subscription.DIRECTORY
PROFILE = APP / "registration.dpapi"
_INITIAL_APP = APP
_INITIAL_PROFILE = PROFILE


def _app_dir() -> Path:
    if APP != _INITIAL_APP:
        return APP
    return subscription._phase0_directory()


def _profile_path() -> Path:
    if PROFILE != _INITIAL_PROFILE:
        return PROFILE
    return _app_dir() / "registration.dpapi"


def registration_lock():
    return _file_lock("registration.lock")


def renewal_lock():
    # Only refreshers wait for upstream I/O. Logout and login must be able to
    # invalidate that generation while its token exchange is outstanding.
    return _file_lock("renewal.lock")


@contextmanager
def _file_lock(name):
    app_dir = _app_dir()
    app_dir.mkdir(parents=True, exist_ok=True)
    with (app_dir / name).open("a+b") as lock:
        deadline = time.monotonic() + 25
        lock.seek(0)
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Authorization update is busy") from error
                time.sleep(0.05)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def protected_write(record):
    app_dir = _app_dir()
    profile_path = _profile_path()
    app_dir.mkdir(parents=True, exist_ok=True)
    data = win32crypt.CryptProtectData(
        json.dumps(record).encode(), "ExamNotebook", None, None, None, 1
    )
    with tempfile.NamedTemporaryFile(dir=app_dir, delete=False) as handle:
        handle.write(data)
        temp = Path(handle.name)
    try:
        temp.replace(profile_path)
    finally:
        temp.unlink(missing_ok=True)


def registration():
    profile_path = _profile_path()
    if profile_path.exists():
        raw = win32crypt.CryptUnprotectData(profile_path.read_bytes(), None, None, None, 1)[
            1
        ]
        return json.loads(raw)
    return {}


def host_id():
    app_dir = _app_dir()
    app_dir.mkdir(parents=True, exist_ok=True)
    path = app_dir / "host-id"
    try:
        with path.open("x", encoding="ascii") as out:
            out.write("urn:uuid:" + str(uuid.uuid4()))
    except FileExistsError:
        pass
    value = path.read_text(encoding="ascii")
    if not value.startswith("urn:uuid:") or uuid.UUID(value[9:]).version != 4:
        raise ValueError("Invalid ExamNotebook host ID")
    return value


class PublicKeys(jwt.PyJWKClient):
    """Honor the same restricted egress policy as subscription inference."""

    def fetch_data(self):
        with httpx.Client(timeout=15, follow_redirects=False,
                          **subscription._subscription_egress_options(synchronous=True)) as client:
            response = client.get(self.uri)
            response.raise_for_status()
            return response.json()


def validated_record(tokens, client, nonce, previous):
    from .workspace.providers.public_network import public_egress_enabled

    if not subscription.PLAN_SCOPES <= set(
        tokens.get("scope", "").split()
    ):
        raise ValueError("ChatGPT plan permission was not granted")
    if tokens.get("token_type", "").lower() != "bearer" or not tokens.get(
        "access_token"
    ):
        raise ValueError("Missing OAuth bearer credential")
    raw = tokens["id_token"]
    jwks = PublicKeys if public_egress_enabled() else jwt.PyJWKClient
    key = jwks(
        ISSUER + "/.well-known/jwks.json", timeout=15
    ).get_signing_key_from_jwt(raw)
    claims = jwt.decode(
        raw,
        key.key,
        algorithms=["RS256"],
        issuer=ISSUER,
        audience=client,
        options={"require": ["iss", "aud", "exp", "nonce", "sub"]},
        leeway=ID_TOKEN_CLOCK_SKEW_SECONDS,
    )
    # Tolerate a small future issue/not-before time without extending token lifetime.
    if int(claims["exp"]) <= time.time():
        raise jwt.ExpiredSignatureError("ID token expired")
    if (
        "azp" in claims or (isinstance(claims["aud"], list) and len(claims["aud"]) > 1)
    ) and claims.get("azp") != client:
        raise ValueError("OIDC authorized party mismatch")
    if not hmac.compare_digest(claims["nonce"], nonce):
        raise ValueError("OIDC nonce mismatch")
    if previous and claims["sub"] != previous["sub"]:
        raise ValueError("Registered account identity changed")
    if "at_hash" in claims:
        digest = hashlib.sha256(tokens["access_token"].encode()).digest()[:16]
        expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        if not hmac.compare_digest(expected, claims["at_hash"]):
            raise ValueError("Token binding mismatch")
    if int(tokens["expires_in"]) <= 30 or not tokens["access_token"].strip():
        raise ValueError("Invalid bearer lifetime or token")
    return dict(
        tokens,
        sub=claims["sub"],
        client_id=client,
        expires_at=time.time() + int(tokens["expires_in"]),
    )


def exchange_code(data):
    endpoint = ISSUER + "/api/accounts/oauth/token"

    def post():
        options = subscription._subscription_egress_options(synchronous=True)
        if options:
            with httpx.Client(timeout=20, follow_redirects=False, **options) as client:
                return client.post(endpoint, data=data)
        return httpx.post(endpoint, timeout=20, data=data)

    try:
        return post()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        # Only retry failures establishing the connection, before sending the one-use code.
        time.sleep(0.25)
        return post()


def disabled_reason():
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
        return "云端模式不支持远程登录或续期订阅。"
    if os.environ.get("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1").strip() != "1":
        return "订阅通道已由 EXAMNOTEBOOK_WORKSPACE_RESPONSES 禁用。"
    if os.name != "nt":
        return "目前仅支持在 Windows 本机登录订阅。"
    if win32crypt is None or not os.environ.get("LOCALAPPDATA"):
        return "无法使用 Windows DPAPI 或本机用户目录，请检查安装。"
    return ""


class Callback(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_):
        pass  # Never log callback arguments, even for malformed requests.

    def send_error(self, code, *_):
        self.page(code, "无效的授权回调，请返回工作台重试。")

    def page(self, code, message):
        self.send_response(code)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(('<!doctype html><html lang="zh"><meta charset="utf-8">'
                          '<title>ExamNotebook</title><h1>ExamNotebook</h1><p>'
                          + message + '</p><p>可关闭此页，返回工作台。</p></html>').encode())

    def do_GET(self):
        if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
            return self.send_error(400)
        # Check the raw target too, before BaseHTTPRequestHandler's // normalization.
        if self.requestline.split()[1].partition("?")[0] != "/auth/callback" or "#" in self.path:
            return self.send_error(404)
        try:
            values = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=32)
            state = values.get("state", [""])[0]
            if any(len(v) != 1 for v in values.values()) or not hmac.compare_digest(
                state.encode(), self.server.state.encode()
            ):
                return self.send_error(400)
        except ValueError:
            return self.send_error(400)
        ok, message = self.server.owner.complete(self.server, {k: v[0] for k, v in values.items()})
        self.page(200 if ok else 400, message)


class Attempt(ThreadingHTTPServer):
    allow_reuse_address = False
    claimed = False

    def handle_error(self, *_):
        pass  # Do not print exception contexts from the exchange.

    def __init__(self, owner):
        self.owner = owner
        self.verifier, self.nonce, self.state = (secrets.token_urlsafe(48) for _ in range(3))
        self.previous = registration()
        host = host_id()
        self.client = self.previous.get("client_id", "dynamic_agent_client")
        super().__init__(("127.0.0.1", 0), Callback)
        self.redirect = f"http://127.0.0.1:{self.server_port}/auth/callback"
        query = {
            "client_id": self.client, "ext_agent_host_id": host, "scope": SCOPE,
            "response_type": "code", "resource": RESOURCE, "redirect_uri": self.redirect,
            "state": self.state, "nonce": self.nonce, "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(
                hashlib.sha256(self.verifier.encode()).digest()
            ).decode().rstrip("="),
        }
        if not self.previous:
            query["agent_name_hint"] = "ExamNotebook"
        self.url = ISSUER + "/api/accounts/authorize?" + urlencode(query)
        self.deadline = time.monotonic() + owner.timeout
        self.timer = threading.Timer(owner.timeout, owner.expire, args=(self,))
        self.timer.daemon = True

    def exchange(self, callback):
        issued = callback.get("client_id", self.client)
        if (not issued.strip() or issued == "dynamic_agent_client"
                or (self.previous and issued != self.client) or not callback.get("code")):
            raise ValueError("Invalid callback")
        response = exchange_code({
            "grant_type": "authorization_code", "client_id": issued, "code": callback["code"],
            "code_verifier": self.verifier, "redirect_uri": self.redirect, "resource": RESOURCE,
        })
        response.raise_for_status()
        return validated_record(response.json(), issued, self.nonce, self.previous)


class Login:
    """One live attempt per process. Never wait for the upstream while holding a lock."""

    def __init__(self, timeout=600):
        self.timeout = timeout
        self.lock = threading.RLock()
        self.active = None
        self.state = "idle"
        self.message = ""

    def status(self):
        with self.lock:
            reason = disabled_reason()
            saved = not reason and _profile_path().exists()
            account = subscription.grant() if saved else None
            if self.state == "succeeded" and not account:
                self.state, self.message = "idle", ""
            return {
                "status": self.state, "message": reason or self.message,
                "enabled": not reason, "registered": bool(saved), "authorized": bool(account),
                "authorize_url": self.active.url if self.active and not reason else None,
            }

    def start(self):
        with self.lock:
            if self.active or disabled_reason():
                return self.status()
        try:
            # Same order as logout and commit. Duplicate starts share one URL.
            with registration_lock(), self.lock:
                if not self.active:
                    attempt = Attempt(self)
                    threading.Thread(target=attempt.serve_forever, args=(0.03,), daemon=True).start()
                    self.active = attempt
                    self.state, self.message = "pending", "等待授权，请在系统浏览器中确认。链接 10 分钟内有效。"
                    attempt.timer.start()
        except Exception:
            with self.lock:
                if not self.active:
                    self._finish("failed", "无法启动登录，请检查本机授权记录和回调端口。")
        return self.status()

    def _finish(self, state, message):
        self.state, self.message = state, message
        attempt, self.active = self.active, None
        if attempt:
            attempt.timer.cancel()
            attempt.shutdown()
            attempt.server_close()
        return state == "succeeded", message

    def expire(self, attempt):
        with self.lock:
            if self.active is attempt:
                self._finish("failed", "等待授权超时，请重新登录。")

    def cancel(self):
        with self.lock:
            if self.active:
                self._finish("cancelled", "已取消授权。")
            return self.status()

    def complete(self, attempt, callback):
        stale = False, "此授权请求已结束。"
        with self.lock:
            if self.active is not attempt or attempt.claimed:
                return stale
            attempt.claimed = True
            if "error" in callback:
                return self._finish("failed", "授权被拒绝或不可用，请重新登录。")
        try:
            record = attempt.exchange(callback)
            with registration_lock(), self.lock:
                if self.active is not attempt:
                    return stale
                if time.monotonic() >= attempt.deadline or disabled_reason():
                    return self._finish("failed", "授权已超时或禁用，请重试。")
                if registration() != attempt.previous:
                    return self._finish("failed", "授权记录已更改，请重新登录。")
                protected_write(dict(record, login_generation=uuid.uuid4().hex))
                subscription.clear_model_catalog_cache()
                return self._finish("succeeded", "登录成功，订阅授权已保存。")
        except Exception:
            with self.lock:
                if self.active is not attempt:
                    return stale
                return self._finish("failed", "授权验证失败，请检查订阅权限、网络与系统时间后重试。")

    def logout(self):
        from .workspace.forge.llm_bridge import _codex_catalog_snapshot_path

        if disabled_reason():
            return self.status()
        try:
            with registration_lock(), self.lock:
                self.cancel()
                try:
                    profile = registration()
                except Exception:
                    profile = {}
                path = _codex_catalog_snapshot_path(profile if isinstance(profile, dict) else {})
                if path:
                    path.unlink(missing_ok=True)
                _profile_path().unlink(missing_ok=True)
                subscription.clear_model_catalog_cache()
                self._finish("idle", "已退出本机订阅。")
        except Exception:
            with self.lock:
                self._finish("failed", "无法清除本机授权或目录，请稍后重试。")
        return self.status()


login = Login()
