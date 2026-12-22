"""V2-8a 2.6 isolated rotation, headless processes and network boundaries."""

import asyncio
import json
import sqlite3
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from yarl import URL

from backend.tests.test_cloud import API, NB, cluster, wait_for  # noqa: F401
from backend.tests.test_personal import personal  # noqa: F401
from backend.workspace.common import WorkspaceError

COOKIE = "__Secure-exam_refresh"


@pytest.mark.parametrize("profile,days", [("cluster", 7), ("personal", 30)])
def test_browser_session(request, profile, days):
    c = request.getfixturevalue(profile)
    if days == 30:
        c.start()
    base = c.urls["gateway"]
    web = API + "/auth/"
    headers = {
        "origin": base,
        "sec-fetch-site": "same-origin",
        "x-exam-session": "browser",
    }
    with httpx.Client(base_url=base, trust_env=False) as client:
        data = {"username": "alice", "password": c.pw["alice"]}
        response = client.post(web + "login", headers=headers, json=data)
        assert response.is_success and "refresh_token" not in response.json()
        assert "cookie_expires" not in response.json()
        token = response.cookies[COOKIE]
        auth = {"authorization": "Bearer " + response.json()["access_token"]}
        browser = {**headers, "cookie": COOKIE + "=" + token}
        legacy = c.login("alice")
        for path in ("refresh", "logout", "logout-all"):
            for invalid in (
                {"origin": c.client_origin},
                {"sec-fetch-site": "same-site"},
                {"x-exam-session": "api"},
            ):
                assert (
                    client.post(
                        web + path, headers={**browser, **auth, **invalid}, json={}
                    ).status_code
                    == 403
                )
        assert client.post("/auth/login", headers=headers, json=data).status_code == 403
        assert (
            client.post("/auth/refresh", json={"refresh_token": token}).status_code
            == 401
        )
        assert (
            client.post(
                web + "refresh",
                headers={**headers, "cookie": COOKIE + "=" + legacy["refresh_token"]},
                json={},
            ).status_code
            == 401
        )
        assert (
            client.post(
                web + "refresh", headers=browser, json={"expected": "bob"}
            ).status_code
            == 401
        )
        with sqlite3.connect(c.root / "auth/auth.sqlite3") as conn:
            expiry = conn.execute(
                "SELECT expires FROM sessions WHERE sid LIKE 'web-%'"
            ).fetchone()[0]
            assert abs(expiry - time.time() - days * 86400) < 30
            conn.execute(
                "UPDATE sessions SET expires=expires-300 WHERE sid LIKE 'web-%'"
            )
            conn.commit()

            def rotate(_):
                return client.post(
                    web + "refresh", headers=browser, json={"expected": "alice"}
                )

            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(rotate, range(2)))
            assert sorted(r.status_code for r in results) == [200, 401]
            fresh = next(r for r in results if r.is_success)
            assert (
                "refresh_token" not in fresh.json() and fresh.cookies[COOKIE] != token
            )
            new = conn.execute(
                "SELECT expires FROM sessions WHERE sid LIKE 'web-%'"
            ).fetchone()[0]
            assert new >= expiry if days == 30 else new == expiry - 300
            assert client.get("/auth/me", headers=auth).is_success
            assert (
                client.post(web + "logout-all", headers={**browser, **auth}).status_code
                == 401
            )
            browser["cookie"] = COOKIE + "=" + fresh.cookies[COOKIE]
            out = client.post(web + "logout-all", headers={**browser, **auth})
            assert out.status_code == 204 and "Max-Age=0" in out.headers["set-cookie"]
            assert rotate(None).status_code == 401
            assert c.clients["alice"].get("/auth/me").status_code == 401
            token = client.post(web + "login", headers=headers, json=data).cookies[
                COOKIE
            ]
            browser["cookie"] = COOKIE + "=" + token
            conn.execute("UPDATE sessions SET expires=0")
            conn.commit()
            assert rotate(None).status_code == 401
        if days == 7:
            # A different login replaces that device's old principal only.
            first = client.post(web + "login", headers=headers, json=data)
            before = {"authorization": "Bearer " + first.json()["access_token"]}
            browser["cookie"] = COOKIE + "=" + first.cookies[COOKIE]
            other = client.post(
                web + "login",
                headers=browser,
                json={"username": "bob", "password": c.pw["bob"]},
            )
            assert (
                other.is_success
                and client.get("/auth/me", headers=before).status_code == 401
            )
            browser["cookie"] = COOKIE + "=" + other.cookies[COOKIE]
            assert rotate(None).status_code == 401
            auth = {"authorization": "Bearer " + other.json()["access_token"]}
            assert client.get("/auth/me", headers=auth).json()["name"] == "bob"
            c.login("bob")
            changed = client.post(
                web + "password",
                headers={**browser, **auth},
                json={
                    "current_password": c.pw["bob"],
                    "new_password": uuid.uuid4().hex,
                },
            )
            assert (
                changed.status_code == 204
                and "Max-Age=0" in changed.headers["set-cookie"]
            )
            assert c.clients["bob"].get("/auth/me").status_code == 401


def test_no_console(personal):  # noqa: F811
    c = personal
    for name, port in c.ports.items():
        log = c.base / f"{name}.log"
        role = "gateway" if name == "gateway" else "worker"
        c.processes[name] = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys,runpy;sys.stdout=sys.stderr=None;runpy.run_module('backend.cloud',run_name='__main__')",
                role,
                "--port",
                str(port),
            ],
            env=dict(c.env(), EXAM_ACCOUNT=name, EXAM_CLOUD_LOG=str(log)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    for name, url in c.urls.items():
        path = "/auth/health" if name == "gateway" else API + "/health"
        wait_for(
            lambda url=url, path=path, name=name: (
                httpx.get(url + path, trust_env=False).status_code
                == (200 if name == "gateway" else 403)
            ),
            30,
        )
    c.login("alice")
    assert c.clients["alice"].get(NB).is_success
    for name in c.ports:
        role = "gateway" if name == "gateway" else "worker"
        log = c.base / f"{name}.log"
        assert [line.split()[1:] for line in log.read_text().splitlines()] == [[role, "starting"]]


@pytest.mark.parametrize(
    "profile,flag,allow",
    [("strict", "1", False), ("personal", "0", False), ("personal", "1", True)],
)
def test_service_policy(monkeypatch, tmp_path, profile, flag, allow):
    from backend.cloud import policy
    from backend.workspace.knowledge.parsers import mineru, optional_parsers
    from backend.workspace.providers import (
        adapters,
        web_search,
    )
    from backend.workspace.providers import public_network as net
    from backend.workspace.providers import tts_adapter as tts

    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_CLOUD_PROFILE", profile)
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_SYSTEM_PROXY", flag)
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", profile == "personal")
    monkeypatch.setattr(policy, "enabled", lambda: {"allow_web_search": True})
    monkeypatch.setenv("EXAM_SEARCH_ENDPOINTS", "https://search.example/api")
    proxy = "http://127.0.0.1:9876"

    def system():
        assert allow
        return {"https": proxy}

    monkeypatch.setattr(net.system, "getproxies", system)
    ips = ["198.19.255.254"]
    monkeypatch.setattr(
        net.socket,
        "getaddrinfo",
        lambda *a, **kw: [(0, 0, 0, "", (ip, 443)) for ip in ips],
    )
    delivered = []

    def capture(self, request):
        assert self.allow_proxy == allow
        assert self.proxy == (proxy if allow else None)
        delivered.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://127.0.0.1"})

    async def async_capture(self, request):
        return capture(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", capture)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", async_capture)
    monkeypatch.setattr(mineru, "decrypt_secret", lambda _: "isolated")
    file = tmp_path / "source.pdf"
    file.write_bytes(b"test")
    config = SimpleNamespace(
        mineru_api_base="https://miner.example", mineru_api_token_encrypted="test"
    )

    async def exercise():
        async with adapters._build_client(timeout_seconds=1) as client:
            assert client.trust_env == allow and not client.follow_redirects
            if allow:
                assert (await client.get("https://chat.example")).status_code == 302
            else:
                with pytest.raises(WorkspaceError):
                    await client.get("https://chat.example")
        with pytest.raises(WorkspaceError):
            await web_search.search(
                web_search.SearchRuntime(
                    endpoint="https://search.example/api",
                    preset="searxng",
                    encrypted="",
                    revision="x" * 36,
                ),
                "probe",
                probe=True,
            )
        async with httpx.AsyncClient(
            **tts._tts_client_options(net.PublicAsyncTransport)
        ) as client:
            if allow:
                assert (await client.get("https://tts.example")).status_code == 302
            else:
                with pytest.raises(WorkspaceError):
                    await client.get("https://tts.example")
        if profile == "strict":
            with pytest.raises(WorkspaceError):
                await tts._synth_edge_tts("offline", "", 1)
        else:

            async def simulate_edge(self):
                assert self.proxy == (proxy if allow else None)
                assert isinstance(self.connector, tts._EdgeConnector)
                yield {"type": "audio", "data": b"synthetic-audio"}

            monkeypatch.setattr(tts.edge_tts.Communicate, "stream", simulate_edge)
            assert await tts._synth_edge_tts("sample", "", 1) == b"synthetic-audio"
            connector = tts._EdgeConnector(proxy if allow else None)
            try:
                for dest in [
                    "wss://bad.example/",
                    "https://speech.platform.bing.com/",
                    "wss://speech.platform.bing.com/wrong",
                ]:
                    with pytest.raises(WorkspaceError):
                        await connector.connect(
                            SimpleNamespace(url=URL(dest), proxy=None)
                        )
                if allow:
                    assert await connector.checked_address() == ips[0]
                else:
                    with pytest.raises(WorkspaceError):
                        await connector.checked_address()
            finally:
                await connector.close()

    asyncio.run(exercise())
    with pytest.raises(WorkspaceError):
        mineru.MinerUDocumentParser()._parse_via_cloud_api(
            file, kind="pdf", filename=file.name, settings=config
        )
    with pytest.raises(WorkspaceError):
        optional_parsers.DoclingParser()._parse_via_http(
            "pdf", file, filename=file.name, serve_url="https://doc.example"
        )
    assert delivered == (
        [
            "chat.example",
            "search.example",
            "tts.example",
            "miner.example",
            "doc.example",
        ]
        if allow
        else []
    )
    for invalid in [
        "https://1.1.1.1",
        "http://chat.example",
        "https://workstation",
        "https://a.local",
        "https://a.ts.net",
        "https://127.1",
        "https://0x7f.1",
        "https://[::1]",
        "https://a@chat.example",
        "https://metadata.google.internal",
    ]:
        with pytest.raises(WorkspaceError):
            net._public_ip(httpx.URL(invalid), configured=True)
    for unsafe in [
        "127.0.0.1",
        "10.1.2.3",
        "100.100.100.100",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "fc00::1",
        "fe80::1",
        "192.168.1.1",
        "224.0.0.1",
        "0.0.0.0",
        "172.16.0.1",
    ]:
        ips[:] = ["1.1.1.1", unsafe]
        with pytest.raises(WorkspaceError):
            net._public_ip(httpx.URL("https://chat.example"), configured=True)
    ips[:] = ["198.18.0.1"]
    with pytest.raises(WorkspaceError):
        net._public_ip(httpx.URL("https://chat.example"))


def test_subscription_readonly(personal, monkeypatch):  # noqa: F811
    from backend import subscription
    from backend.tests.test_cloud import PRO, ok

    c = personal
    env = c.env
    monkeypatch.setattr(
        c,
        "env",
        lambda: dict(env(), EXAM_PERSONAL_ALLOW_LOCAL_CODEX="1", FIXTURE_CODEX="1"),
    )
    c.start()
    c.login("alice")
    client = c.clients["alice"]
    info = client.get(PRO)
    assert ok(info)["codex_siwc"]["available"] and not ok(info)["local_clis"]
    assert not any(
        word in info.text
        for word in ["fixture-readonly", "never-export", "registration.dpapi"]
    )
    for path in ("/local-cli/test/enable", "/codex/login", "/codex/logout"):
        assert client.post(PRO + path, json={}).status_code == 403
    assert (
        subscription._readonly_account({"expires_at": 0, "access_token": "fixture"})
        is None
    )
    assert "refresh_token" not in subscription._readonly_account(
        {"access_token": "fixture", "expires_at": 9999999999, "refresh_token": "fake"}
    )
    models = ok(client.get(API + "/forge/models"))["models"]
    assert any(m["key"] == "codex_siwc::fixture-codex" for m in models)
    nb = NB + "/" + ok(client.get(NB))[0]["id"]
    conv = ok(client.post(nb + "/conversations", json={"title": "inference"}))
    response = client.post(
        nb + "/conversations/" + conv["id"] + "/turns",
        json={
            "provider": "responses",
            "model": "fixture-codex",
            "question": "test",
            "mode": "free",
            "run_id": str(uuid.uuid4()),
            "selected_source_ids": [],
        },
    )
    assert "isolated output" in response.text, response.text[-600:]
    jobs = nb + "/forge/jobs"
    job = ok(
        client.post(
            jobs,
            json={
                "kind": "mindmap",
                "payload": {
                    "title": "Biology",
                    "provider_kind": "codex_siwc",
                    "model": "fixture-codex",
                    "allow_free_generation": True,
                },
            },
        )
    )

    def state():
        return next(item for item in ok(client.get(jobs)) if item["id"] == job["id"])[
            "state"
        ]

    wait_for(lambda: state() in ("completed", "failed"))
    assert state() == "completed"
    assert set(c.events("alice")) == {"subscription-chat", "subscription-forge"}


@pytest.mark.parametrize("profile", ["personal", "cluster"])
def test_gateway_never_grants_native_management(profile, request):
    from backend.tests.test_cloud import PRO

    c = request.getfixturevalue(profile)
    if profile == "personal":
        c.start()
    c.login("alice")
    client = c.clients["alice"]
    for action in ("start", "cancel", "status", "logout", "refresh", "login", "local"):
        response = client.post(
            PRO + "/codex/" + action,
            headers={"X-ExamNotebook-Action": "workspace", "X-Exam-Desktop": "true"},
            json={"personal": True, "confirm": True},
        )
        assert response.status_code == 403
        assert "authorize_url" not in response.text
    assert not c.events("alice")


@pytest.mark.parametrize("allow_proxy", [False, True])
def test_readonly_codex_system_proxy(monkeypatch, allow_proxy):
    from backend import subscription
    from backend.cloud import policy
    from backend.tests.test_batch_b_rich_and_context import _sse_completed
    from backend.workspace.providers import public_network as net

    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_CLOUD_PROFILE", "personal")
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX", "1")
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_SYSTEM_PROXY", "1" if allow_proxy else "0")
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", True)
    monkeypatch.setattr(policy, "enabled", lambda: {"enabled": True})
    monkeypatch.setattr(subscription, "_CATALOG_CACHE", {})
    account = {"access_token": "fixture", "expires_at": time.time() + 3600}
    monkeypatch.setattr(subscription, "grant", lambda: account)
    proxy = "http://127.0.0.1:9876"

    def proxies():
        assert allow_proxy
        return {"https": proxy}

    def resolve(host, port, **kwargs):
        assert (host, port) == ("api.openai.com", 443)
        return [(0, 0, 0, "", ("198.18.0.42", port))]

    # Keep the real catalog, inference, DNS policy and HTTPX proxy setup.
    init = httpx.AsyncHTTPTransport.__init__
    options = []
    paths = []

    def record_init(self, **kwargs):
        options.append((kwargs["proxy"], kwargs["trust_env"]))
        init(self, **kwargs)

    async def respond(self, request):
        assert request.url.host == "api.openai.com"
        assert request.headers["authorization"] == "Bearer fixture"
        paths.append(request.url.path)
        if request.url.path == "/v1/models":
            model = {"slug": "fixture-codex", "visibility": "list"}
            return httpx.Response(200, json={"models": [model]})
        body = json.loads(request.content)
        assert body["tools"] == [] and body["store"] is False
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_completed("fixture-codex", {"markdown": "ok"}),
        )

    monkeypatch.setattr(net.system, "getproxies", proxies)
    monkeypatch.setattr(net.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "__init__", record_init)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    inference = subscription.run_structured_response(
        input_items=[], instructions="fixture", selected_model="fixture-codex"
    )
    if allow_proxy:
        assert json.loads(asyncio.run(inference).output_text) == {"markdown": "ok"}
        assert paths == ["/v1/models", "/v1/responses"]
        assert options == [(proxy, True)] * 2
    else:
        with pytest.raises(subscription.Unavailable) as error:
            asyncio.run(inference)
        assert error.value.status == 422
        assert paths == []
        assert options == [(None, False)] * 2


@pytest.mark.parametrize("personal_mode,flag", [(True, "0"), (False, "1")])
def test_readonly_gate(monkeypatch, personal_mode, flag):
    from backend import subscription
    from backend.cloud import policy

    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", personal_mode)
    monkeypatch.setattr(policy, "enabled", lambda: {"enabled": True})
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX", flag)
    assert subscription.grant() is None
    with pytest.raises(WorkspaceError):
        asyncio.run(subscription.fetch_model_catalog())


def test_cloud_turn_skips_desktop_vault(monkeypatch):
    from backend.cloud import policy
    from backend.workspace.obsidian.mount_service import (
        expand_obsidian_wikilink_neighbors,
        refresh_mounted_obsidian_files_fast,
    )

    monkeypatch.setattr(policy, "CLOUD", True)
    manager = SimpleNamespace(lease=lambda: pytest.fail("desktop vault lookup"))
    assert refresh_mounted_obsidian_files_fast(manager, "fixture") == 0
    rows = [object()]
    assert expand_obsidian_wikilink_neighbors(manager, "fixture", rows, []) == (
        rows,
        [],
    )


def test_heic_explains_conversion():
    from backend.workspace.knowledge.chat_attachments import prepare_chat_attachment

    with pytest.raises(WorkspaceError, match="HEIC.*JPG"):
        prepare_chat_attachment(
            "fixture",
            filename="photo.heic",
            content_type="image/heic",
            raw_bytes=b"synthetic",
            attachment_id="photo",
        )
