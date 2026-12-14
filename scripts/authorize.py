"""Interactive Windows-only SIWC probe. Only the local user and OpenAI handle consent."""

import base64
import hashlib
import hmac
import json
import msvcrt
import os
import secrets
import sys
import tempfile
import time
import uuid
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pywintypes
import win32crypt

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
ID_TOKEN_CLOCK_SKEW_SECONDS = 5
APP = Path(os.environ["LOCALAPPDATA"]) / "ExamNotebook" / "phase0"
PROFILE = APP / "registration.dpapi"


@contextmanager
def registration_lock():
    """Serialize renewable credential updates across local workbench processes."""
    APP.mkdir(parents=True, exist_ok=True)
    with (APP / "registration.lock").open("a+b") as lock:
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
    data = win32crypt.CryptProtectData(
        json.dumps(record).encode(), "ExamNotebook", None, None, None, 1
    )
    with tempfile.NamedTemporaryFile(dir=APP, delete=False) as handle:
        handle.write(data)
        temp = Path(handle.name)
    try:
        temp.replace(PROFILE)
    finally:
        temp.unlink(missing_ok=True)


def registration():
    if PROFILE.exists():
        raw = win32crypt.CryptUnprotectData(PROFILE.read_bytes(), None, None, None, 1)[
            1
        ]
        return json.loads(raw)
    return {}


def host_id():
    APP.mkdir(parents=True, exist_ok=True)
    path = APP / "host-id"
    try:
        with path.open("x", encoding="ascii") as out:
            out.write("urn:uuid:" + str(uuid.uuid4()))
    except FileExistsError:
        pass
    value = path.read_text(encoding="ascii")
    if not value.startswith("urn:uuid:") or uuid.UUID(value[9:]).version != 4:
        raise ValueError("Invalid ExamNotebook host ID")
    return value


def validated_record(tokens, client, nonce, previous):
    if not {"resource.invoke", "chatgpt.tokens.use.direct"} <= set(
        tokens.get("scope", "").split()
    ):
        raise ValueError("ChatGPT plan permission was not granted")
    if tokens.get("token_type", "").lower() != "bearer" or not tokens.get(
        "access_token"
    ):
        raise ValueError("Missing OAuth bearer credential")
    raw = tokens["id_token"]
    key = jwt.PyJWKClient(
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
    if claims.get("at_hash"):
        digest = hashlib.sha256(tokens["access_token"].encode()).digest()[:16]
        expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        if not hmac.compare_digest(expected, claims["at_hash"]):
            raise ValueError("Token binding mismatch")
    return dict(
        tokens,
        sub=claims["sub"],
        client_id=client,
        expires_at=time.time() + int(tokens["expires_in"]),
    )


def exchange_code(data):
    endpoint = ISSUER + "/api/accounts/oauth/token"
    try:
        return httpx.post(endpoint, timeout=20, data=data)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        # Only retry failures establishing the connection, before sending the one-use code.
        time.sleep(0.25)
        return httpx.post(endpoint, timeout=20, data=data)


def authorize():
    host = host_id()
    previous = registration()
    client = previous.get("client_id", "dynamic_agent_client")
    verifier, nonce, state = (secrets.token_urlsafe(48) for _ in range(3))
    callback = {}
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Callback parameters contain a single-use authorization code.

        def do_GET(self):
            parsed = urlsplit(self.path)
            values = parse_qs(parsed.query)
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(400)
                return
            if parsed.path != "/auth/callback":
                self.send_error(404)
                return
            if any(len(v) != 1 for v in values.values()) or not hmac.compare_digest(
                values.get("state", [""])[0], state
            ):
                self.send_error(400)
                return
            callback.update({k: v[0] for k, v in values.items()})
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                "ExamNotebook 已收到回调。可关闭此页，授权验证结果见本地终端。".encode()
            )

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
        query = {
            "client_id": client,
            "ext_agent_host_id": host,
            "scope": SCOPE,
            "response_type": "code",
            "resource": RESOURCE,
            "redirect_uri": redirect,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if not previous:
            query["agent_name_hint"] = "ExamNotebook"
        url = ISSUER + "/api/accounts/authorize?" + urlencode(query)
        if not webbrowser.open(url):
            raise RuntimeError("System browser did not open")
        print("BROWSER_OPENED: ExamNotebook consent pending (10 minutes)", flush=True)
        server.timeout = 1
        until = time.monotonic() + 600
        while not callback and time.monotonic() < until:
            server.handle_request()
    if not callback:
        raise TimeoutError("Browser confirmation timed out")
    if "error" in callback:
        raise PermissionError("Consent was declined or unavailable")
    issued = callback.get("client_id", client)
    if issued == "dynamic_agent_client" or (previous and issued != client):
        raise ValueError("Invalid registered client ID")
    response = exchange_code(
        {
            "grant_type": "authorization_code",
            "client_id": issued,
            "code": callback["code"],
            "code_verifier": verifier,
            "redirect_uri": redirect,
            "resource": RESOURCE,
        },
    )
    response.raise_for_status()
    record = validated_record(response.json(), issued, nonce, previous)
    with registration_lock():
        protected_write(record)
    print(
        "VERIFIED: ID signature, issuer, audience, expiry, nonce and ChatGPT plan scopes"
    )


if __name__ == "__main__":
    try:
        authorize()
    except httpx.HTTPStatusError as error:
        sys.exit(
            f"Authorization HTTP {error.response.status_code}; credentials were not updated"
        )
    except (TimeoutError, PermissionError) as error:
        sys.exit(str(error))
    except (
        OSError,
        RuntimeError,
        KeyError,
        TypeError,
        ValueError,
        jwt.PyJWTError,
        httpx.RequestError,
        pywintypes.error,
    ) as error:
        sys.exit(
            f"Authorization stopped ({type(error).__name__}); credentials were not updated"
        )
