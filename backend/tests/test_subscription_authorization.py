import asyncio
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

pytest.importorskip("win32crypt")
from backend import siwc as authorize
from backend import subscription


@pytest.mark.parametrize(
    ("issued_offset", "expiry_offset", "expected_error"),
    [
        (3, 60, None),
        (30, 60, jwt.ImmatureSignatureError),
        (-60, -1, jwt.ExpiredSignatureError),
    ],
)
def test_id_token_clock_tolerance_keeps_expiration_strict(
    monkeypatch, issued_offset, expiry_offset, expected_error
):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        jwt,
        "PyJWKClient",
        lambda *args, **kwargs: SimpleNamespace(
            get_signing_key_from_jwt=lambda _raw: SimpleNamespace(key=key.public_key())
        ),
    )
    now = int(time.time())
    id_token = jwt.encode(
        {
            "iss": authorize.ISSUER,
            "aud": "example-client",
            "sub": "example-user",
            "nonce": "example-nonce",
            "iat": now + issued_offset,
            "exp": now + expiry_offset,
        },
        key,
        algorithm="RS256",
    )
    tokens = {
        "scope": "resource.invoke chatgpt.tokens.use.direct",
        "access_token": "example-bearer",
        "token_type": "Bearer",
        "expires_in": 60,
        "id_token": id_token,
    }

    outcome = pytest.raises(expected_error) if expected_error else nullcontext()
    with outcome:
        record = authorize.validated_record(tokens, "example-client", "example-nonce", {})
        assert record["sub"] == "example-user"


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
def test_code_exchange_retries_only_connection_failures(monkeypatch, failure):
    attempts = []

    def post(*args, **kwargs):
        attempts.append(kwargs["data"])
        if len(attempts) == 1:
            raise failure("synthetic connection failure")
        return httpx.Response(200)

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    request_data = {"code": "synthetic-code"}
    if failure is httpx.ReadTimeout:
        with pytest.raises(httpx.ReadTimeout):
            authorize.exchange_code(request_data)
        assert attempts == [request_data]
    else:
        assert authorize.exchange_code(request_data).status_code == 200
        assert attempts == [request_data, request_data]


@pytest.fixture
def expired_registration(monkeypatch, tmp_path):
    profile = tmp_path / "registration.dpapi"
    monkeypatch.setattr(authorize, "APP", tmp_path)
    monkeypatch.setattr(authorize, "PROFILE", profile)
    monkeypatch.setattr(subscription, "DIRECTORY", tmp_path)
    account = {
        "client_id": "issued-test-client",
        "sub": "test-subject",
        "scope": "offline_access resource.invoke chatgpt.tokens.use.direct",
        "id_token": "test-identity",
        "access_token": "expired-access",
        "refresh_token": "prior-refresh",
        "expires_at": time.time() - 100,
    }
    authorize.protected_write(account)
    return account


def test_expired_registration_can_renew_once_for_concurrent_turns(
    monkeypatch, expired_registration
):
    requests = []

    def post(url, **kwargs):
        requests.append((url, kwargs["data"]))
        return httpx.Response(200, json={
            "access_token": "new-access",
            "refresh_token": "new-refresh",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": expired_registration["scope"],
        })

    monkeypatch.setattr(httpx, "post", post)
    assert subscription.grant() == expired_registration
    assert requests == []
    with ThreadPoolExecutor(max_workers=2) as pool:
        accounts = list(pool.map(lambda _: subscription.renew_local_grant(), range(2)))
    assert accounts[0] == accounts[1] == authorize.registration()
    assert accounts[0]["access_token"] == "new-access"
    assert accounts[0]["refresh_token"] == "new-refresh"
    assert accounts[0]["sub"] == expired_registration["sub"]
    assert requests == [(authorize.ISSUER + "/api/accounts/oauth/token", {
        "grant_type": "refresh_token",
        "client_id": "issued-test-client",
        "refresh_token": "prior-refresh",
        "resource": authorize.RESOURCE,
    })]


def test_refresh_failure_preserves_or_clears_session_by_error(
    monkeypatch, expired_registration
):
    def fail_post(*args, **kwargs):
        raise httpx.ConnectError("synthetic connection failure")

    monkeypatch.setattr(httpx, "post", fail_post)
    with pytest.raises(subscription.Unavailable) as network:
        subscription.renew_local_grant()
    assert network.value.status == 502
    assert authorize.registration() == expired_registration

    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: httpx.Response(
        400, json={"error": "invalid_grant"},
    ))
    with pytest.raises(subscription.Unavailable) as invalid:
        subscription.renew_local_grant()
    assert invalid.value.status == 401
    assert subscription.grant() is None
    saved = authorize.registration()
    assert saved["client_id"] == expired_registration["client_id"]
    assert "access_token" not in saved
    assert "refresh_token" not in saved


def test_response_uses_renewed_access_and_catalog_checks_do_not_refresh_on_their_own(
    monkeypatch, expired_registration
):
    from backend.workspace.knowledge.provider import is_responses_available

    sequence = []

    def renew(*args, **kwargs):
        sequence.append("refresh")
        return httpx.Response(200, json={
            "access_token": "renewed-bearer",
            "refresh_token": "next-refresh",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": expired_registration["scope"],
        })

    def upstream(request):
        assert request.headers["Authorization"] == "Bearer renewed-bearer"
        sequence.append(request.url.path)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"models": [
                {"slug": "synthetic-model", "visibility": "list"},
            ]})
        return httpx.Response(429)

    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    monkeypatch.setattr(httpx, "post", renew)
    assert is_responses_available()
    assert sequence == []
    with pytest.raises(subscription.Unavailable) as error:
        asyncio.run(subscription.run_structured_response(
            input_items=[{"role": "user", "content": "synthetic"}],
            instructions="synthetic",
            schema_name="synthetic",
            json_schema={"type": "object"},
            transport=httpx.MockTransport(upstream),
        ))
    assert error.value.status == 429
    assert sequence == ["refresh", "/v1/models", "/v1/responses"]


def _subscription_fixture_dns(host, port, **kwargs):
    addresses = {"auth.openai.com": "93.184.216.34", "api.openai.com": "93.184.216.35"}
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (addresses[host], port))]


def test_restricted_refresh_uses_pinned_official_transport(monkeypatch, expired_registration):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(socket, "getaddrinfo", _subscription_fixture_dns)
    received = []

    def respond(_transport, request):
        received.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
        assert request.url.path == "/api/accounts/oauth/token"
        return httpx.Response(200, json={
            "access_token": "test-renewed",
            "refresh_token": "test-replacement",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": expired_registration["scope"],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    assert subscription.renew_local_grant()["access_token"] == "test-renewed"
    assert received == [("93.184.216.34", "auth.openai.com", "auth.openai.com")]


@pytest.mark.parametrize("restricted", [False, True])
def test_subscription_catalog_and_response_use_configured_egress(monkeypatch, restricted):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1" if restricted else "0")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(socket, "getaddrinfo", _subscription_fixture_dns)
    account = {"access_token": "test-catalog-and-response", "expires_at": time.time() + 500}
    received = []

    async def respond(_transport, request):
        assert request.headers["Authorization"] == "Bearer test-catalog-and-response"
        received.append((request.url.host, request.headers["host"], request.extensions.get("sni_hostname")))
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"models": [{"slug": "fixture-only", "visibility": "list"}]})
        assert request.url.path == "/v1/responses"
        return httpx.Response(429)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    models, _ = asyncio.run(subscription.fetch_model_catalog(account=account, force_refresh=True))
    assert models[0].slug == "fixture-only"
    with pytest.raises(subscription.Unavailable) as error:
        asyncio.run(subscription.run_structured_response(
            account=account,
            input_items=[{"role": "user", "content": "synthetic only"}],
            instructions="synthetic only",
        ))
    assert error.value.status == 429
    expected = ("93.184.216.35", "api.openai.com", "api.openai.com") if restricted else (
        "api.openai.com", "api.openai.com", None,
    )
    assert received == [expected, expected]
