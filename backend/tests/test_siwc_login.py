"""Offline SIWC integration. Only ephemeral loopback servers and synthetic identities."""
import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

pytest.importorskip("win32crypt")
from backend import siwc, subscription
from backend.app import app
from backend.workspace.forge import llm_bridge as forge
from backend.tests.test_knowledge_live import _sse_completed_body

ROOT = "/api/v1/providers/codex/"
HEADERS = {"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"}


def digest(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


class MockIssuer(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, obj, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())

    def do_GET(self):
        mock = self.server
        if self.path == "/.well-known/jwks.json":
            key = jwt.algorithms.RSAAlgorithm.to_jwk(mock.key.public_key(), as_dict=True)
            self.reply({"keys": [dict(key, kid="local", alg="RS256", use="sig")]})
        elif self.path == "/v1/models":
            mock.models += 1
            assert self.headers["Authorization"] == "Bearer " + mock.access
            self.reply({"models": [{"slug": "synthetic", "visibility": "list"}]}, mock.status)
        elif self.path == "/consent":
            self.reply(mock.consent())
        else:
            self.send_error(404)

    def do_POST(self):
        mock = self.server
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/api/accounts/oauth/token":
            fields = parse_qs(data.decode())
            query = mock.query
            if (fields["code"] != [mock.code] or fields["redirect_uri"] != query["redirect_uri"]
                    or [digest(hashlib.sha256(fields["code_verifier"][0].encode()).digest())]
                    != query["code_challenge"]):
                return self.reply({}, 400)
            mock.started.set()
            mock.release.wait(5)
            claims = dict(iss=siwc.ISSUER, aud="issued", azp="issued", nonce=query["nonce"][0],
                          sub=mock.subject, exp=time.time() + 120,
                          at_hash=digest(hashlib.sha256(mock.access.encode()).digest()[:16]))
            claims.update(mock.invalid)
            signed = jwt.encode(claims, mock.key, algorithm="RS256", headers={"kid": "local"})
            self.reply(dict(scope=mock.scope, token_type="Bearer", access_token=mock.access,
                            id_token=signed, expires_in=1800))
        elif self.path == "/v1/responses":
            assert self.headers["Authorization"] == "Bearer " + mock.access
            body = json.loads(data)
            assert body["model"] == "synthetic" and body["tools"] == []
            mock.turns += 1
            schema_name = ((body.get("text") or {}).get("format") or {}).get("name")
            if body.get("instructions") == "test" and schema_name is None:
                payload = "合成练习"
            elif schema_name == "forge_output":
                payload = {"markdown": "合成练习"}
            else:
                payload = {"parts": [{"origin": "general", "markdown": "合成回答", "citation_ids": []}]}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_sse_completed_body(payload, model="synthetic"))
        else:
            self.send_error(404)


@pytest.fixture
def mock(monkeypatch, tmp_path):
    for name in ("LOCALAPPDATA", "EXAMNOTEBOOK_CONFIG_DIR", "EXAMNOTEBOOK_DATA_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.delenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "0")
    original = socket.socket.connect

    def local(sock, address):
        assert address[0] == "127.0.0.1"
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local)
    directory = tmp_path / "LOCALAPPDATA/ExamNotebook/phase0"
    monkeypatch.setattr(siwc, "APP", directory)
    monkeypatch.setattr(siwc, "PROFILE", directory / "registration.dpapi")
    monkeypatch.setattr(subscription, "DIRECTORY", directory)
    subscription.clear_model_catalog_cache()
    with ThreadingHTTPServer(("127.0.0.1", 0), MockIssuer) as server:
        server.base = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(siwc, "ISSUER", server.base)
        for name in ("fetch_model_catalog", "run_structured_response"):
            monkeypatch.setattr(subscription, name, partial(getattr(subscription, name), api_base=server.base + "/v1"))
        server.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        server.scope, server.subject, server.invalid = siwc.SCOPE, "one", {}
        server.models, server.turns, server.status = 0, 0, 200
        server.access, server.code = secrets.token_urlsafe(), secrets.token_urlsafe()
        server.started, server.release = threading.Event(), threading.Event()
        server.release.set()

        def consent():
            query = parse_qs(urlsplit(siwc.login.status()["authorize_url"]).query)
            assert query["code_challenge_method"] == ["S256"] and "code_verifier" not in query
            server.query = query
            response = httpx.get(query["redirect_uri"][0], trust_env=False, params={
                "state": query["state"][0], "code": server.code, "client_id": "issued"})
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["referrer-policy"] == "no-referrer"
            assert server.access not in response.text and server.code not in response.text
            return response.status_code

        server.consent = consent
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        try:
            yield server
        finally:
            siwc.login.cancel()
            server.release.set()
            server.shutdown()
            subscription.clear_model_catalog_cache()


def test_native_consent_only_uses_login_manager(mock, monkeypatch):
    from desktop import sidecar

    pipe = []

    def native_open(url, *, flush):
        assert flush and url == siwc.login.status()["authorize_url"]
        assert mock.access not in url and mock.code not in url
        pipe.append(mock.consent())

    monkeypatch.setattr(sidecar, "print", native_open, raising=False)
    assert sidecar.desktop_consent() == 0
    original = siwc.registration()
    assert sidecar.desktop_consent() == 0
    current = siwc.registration()
    assert original["sub"] == current["sub"]
    assert original["login_generation"] != current["login_generation"]
    for flag in ("EXAMNOTEBOOK_CLOUD", "EXAM_DESKTOP_GATEWAY"):
        monkeypatch.setenv(flag, "1")
        assert sidecar.desktop_consent() == 2
        monkeypatch.delenv(flag)
    assert pipe == [200, 200]
    assert siwc.registration() == current
    assert mock.models == mock.turns == 0


def test_login_chat_forge_revocation_and_switch(mock, monkeypatch):
    with TestClient(app, base_url=HEADERS["Origin"]) as client:
        def post(action, **body):
            return client.post(ROOT + action, headers=HEADERS, json=body)
        for action in ("status", "start", "logout", "cancel"):
            assert client.post(ROOT + action).status_code == 403
        assert not client.get("/api/v1/health").json()["subscription_ready"]
        assert not client.get("/api/v1/forge/models").json()["models"]
        assert mock.models == 0
        assert post("start").json()["status"] == "pending"
        assert mock.consent() == 200
        assert post("status").json()["authorize_url"] is None
        assert client.get("/api/v1/health").json()["subscription_ready"]
        assert client.get("/api/v1/forge/models").json()["codex_status"] == "ready"
        snapshot = forge._codex_catalog_snapshot_path()
        assert snapshot.is_file()
        nb = client.post("/api/v1/notebooks", json={"title": "合成课程"}, headers=HEADERS).json()["id"]
        path = f"/api/v1/notebooks/{nb}/conversations"
        conv = client.post(path, json={}, headers=HEADERS).json()["id"]
        result = client.post(f"{path}/{conv}/turns", headers=HEADERS, json={
            "run_id": str(uuid.uuid4()), "question": "离线测试", "mode": "free",
            "selected_source_ids": [], "provider": "responses"})
        assert "合成回答" in result.text
        with app.state.workspace.lease() as store, store.transaction(write=False) as conn:
            target = forge.resolve_forge_provider_runtime(conn)
        assert asyncio.run(forge.call_forge_llm_with_runtime(
            target, system_instructions="test", user_prompt="test")).text == "合成练习"
        assert mock.turns == 2
        provider = client.post("/api/v1/providers", headers=HEADERS, json={
            "preset_id": "deepseek", "name": "Synthetic", "enabled": True,
            "api_key": secrets.token_urlsafe(),
            "models": [{"id": "deepseek-chat", "display_name": "Synthetic"}],
        })
        assert provider.status_code == 201
        pid = provider.json()["id"]
        assert client.put("/api/v1/providers/slots", headers=HEADERS, json={"slots": [
            {"slot": "chat", "provider_id": pid, "model_id": "deepseek-chat"},
        ]}).status_code == 200
        saved = client.get("/api/v1/providers").json()
        assert post("logout").status_code == 400
        assert post("logout", confirm=True).json()["registered"] is False
        assert not snapshot.exists() and not subscription._CATALOG_CACHE
        mock.subject = "two"
        post("start")
        assert mock.consent() == 200 and siwc.registration()["sub"] == "two"
        after = client.get("/api/v1/providers").json()
        assert saved["providers"] == after["providers"] and saved["slots"] == after["slots"]
        assert client.get("/api/v1/forge/models").json()["default_key"] == f"hub:{pid}:deepseek-chat"
        monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "0")
        assert not post("start").json()["enabled"]
        assert not client.get("/api/v1/health").json()["subscription_ready"]
        before = mock.models
        client.get("/api/v1/forge/models")
        assert before == mock.models
        monkeypatch.delenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES")
        mock.status = 401
        assert client.get("/api/v1/forge/models?refresh=true").json()["codex_status"] == "unauthorized"
        assert not post("status").json()["authorized"]


@pytest.mark.parametrize("claim,value", [
    ("nonce", "different"), ("exp", 1), ("iss", "bad"), ("aud", "bad"),
    ("azp", "bad"), ("at_hash", "bad"), ("scope", "openid"),
])
def test_invalid_claims(mock, claim, value):
    if claim == "scope":
        mock.scope = value
    else:
        mock.invalid[claim] = value
    siwc.login.start()
    assert mock.consent() == 400
    assert siwc.login.status()["status"] == "failed" and not siwc.PROFILE.exists()


def test_public_only_does_not_send_consent_to_loopback(mock, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    siwc.login.start()
    assert mock.consent() == 400
    assert not mock.started.is_set() and not siwc.PROFILE.exists()


def test_invalid_callback_and_denial(mock):
    login = siwc.login
    login.start()
    url = login.active.redirect
    params = {"state": login.active.state, "error": "access_denied"}
    with httpx.Client(trust_env=False) as client:
        assert client.get(url, headers={"Host": "localhost"}, params=params).status_code == 400
        assert client.get(url + "/", params=params).status_code == 404
        assert client.get(url, params={"state": "wrong"}).status_code == 400
        assert client.get(url, params=params).status_code == 400
    assert login.status()["status"] == "failed" and not mock.started.is_set()


def test_cancel_during_exchange_and_timeout(mock, monkeypatch):
    login = siwc.login
    mock.release.clear()
    with ThreadPoolExecutor(4) as pool:
        assert len(set(pool.map(lambda _: login.start()["authorize_url"], range(4)))) == 1
        old = login.active
        late = pool.submit(mock.consent)
        assert mock.started.wait(3)
        assert login.cancel()["status"] == "cancelled" and old.fileno() == -1
        monkeypatch.setattr(login, "timeout", 0.25)
        login.start()
        new = login.active
        mock.release.set()
        assert late.result() == 400
        new.timer.join(2)
        assert login.status()["status"] == "failed" and new.fileno() == -1
        assert not siwc.PROFILE.exists()


@pytest.mark.skipif(not os.getenv("SIWC_BROWSER_OUTPUT"), reason="requires built frontend and local Chromium")
def test_browser_flow(mock, monkeypatch):
    import uvicorn

    # Present the official origin to the UI only. The browser intercepts window.open,
    # and the test issuer still handles both token exchange and JWKS on loopback.
    original = siwc.login.status

    def status():
        view = original()
        if view["authorize_url"]:
            view["authorize_url"] = view["authorize_url"].replace(mock.base, "https://auth.openai.com")
        return view

    monkeypatch.setattr(siwc.login, "status", status)
    out = Path(os.environ["SIWC_BROWSER_OUTPUT"]).resolve()
    out.mkdir(exist_ok=True, parents=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            subprocess.run(["node", "desktop/tests/siwc-browser.mjs", str(sock.getsockname()[1]),
                            mock.base, out], check=True, timeout=120)
        finally:
            server.should_exit = True
            thread.join(8)


def test_unavailable_or_invalid_record_cannot_enable_subscription(mock, monkeypatch):
    siwc.APP.mkdir(parents=True)
    siwc.PROFILE.write_bytes(b"invalid")
    assert not siwc.login.status()["authorized"]
    assert siwc.login.start()["status"] == "failed"
    assert not siwc.login.logout()["registered"]
    monkeypatch.setattr(siwc, "win32crypt", None)
    assert "DPAPI" in siwc.login.start()["message"]
    assert not siwc.login.active and not mock.started.is_set() and mock.models == 0
