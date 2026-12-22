"""Deterministic offline races against the product's isolated DPAPI registration."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import threading
from unittest.mock import patch

import httpx
import pytest

pytest.importorskip("win32crypt")
from backend import siwc, subscription as sub
from backend.tests.test_siwc_login import mock


def login(server, *, expired=True):
    assert siwc.login.start()["status"] == "pending"
    assert server.consent() == 200
    if expired:
        with siwc.registration_lock():
            siwc.protected_write(dict(siwc.registration(), refresh_token="synthetic", expires_at=1))
    return siwc.registration()


def request(catalog=False, **kwargs):
    if catalog:
        return sub.fetch_model_catalog(force_refresh=True, **kwargs)
    return sub.run_structured_response(
        input_items=[], instructions="offline", selected_model="synthetic",
        schema_name="forge_output", json_schema={"type": "object"}, **kwargs,
    )


@pytest.mark.parametrize("next_subject", [None, "two", "one"])
def test_queued_pair_cancelled_before_egress(mock, next_subject, monkeypatch):
    login(mock)
    refreshes = []
    post = httpx.post

    def count(url, **kwargs):
        if kwargs["data"]["grant_type"] == "refresh_token":
            refreshes.append(1)
            return httpx.Response(400, json={"error": "invalid_grant"})
        return post(url, **kwargs)

    monkeypatch.setattr(httpx, "post", count)

    async def run():
        loop = asyncio.get_running_loop()
        pool = ThreadPoolExecutor(max_workers=1)
        loop.set_default_executor(pool)
        release = threading.Event()
        waiting = loop.run_in_executor(None, release.wait, 15)
        both_queued = asyncio.Event()
        submitted = 0
        original = asyncio.to_thread

        async def barrier(func, *args, **kwargs):
            nonlocal submitted
            if func == sub.renew_local_grant:
                submitted += 1
                if submitted == 2:
                    both_queued.set()
            return await original(func, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", barrier)
        tasks = [asyncio.create_task(request(catalog)) for catalog in (True, False)]
        try:
            await asyncio.wait_for(both_queued.wait(), 3)
            if next_subject != "one":
                assert not siwc.login.logout()["registered"]
            if next_subject:
                mock.subject = next_subject
                login(mock, expired=False)
            current = siwc.registration()
            assert not waiting.done()
        finally:
            release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        print(f"queued next={next_subject} models={mock.models} responses={mock.turns} renew={len(refreshes)}")
        assert mock.models == mock.turns == len(refreshes) == 0
        assert all(isinstance(e, sub.AuthorizationRequired) for e in results)
        assert siwc.registration() == current

    asyncio.run(run())


def refreshed():
    return httpx.Response(200, json=dict(
        access_token="new", refresh_token="next", expires_in=3600,
        token_type="Bearer", scope=siwc.SCOPE,
    ))


@pytest.mark.parametrize("outcome", ["success", "invalid_grant", "scope"])
def test_rotation_cannot_replace_relogin(mock, monkeypatch, outcome):
    login(mock)
    started, release = threading.Event(), threading.Event()
    post = httpx.post

    def delayed(url, **kwargs):
        if kwargs["data"]["grant_type"] != "refresh_token":
            return post(url, **kwargs)
        started.set()
        assert release.wait(8)
        if outcome == "invalid_grant":
            return httpx.Response(400, json={"error": outcome})
        if outcome == "scope":
            return httpx.Response(200, json=dict(refreshed().json(), scope="openid"))
        return refreshed()

    monkeypatch.setattr(httpx, "post", delayed)
    with ThreadPoolExecutor(1) as pool:
        late = pool.submit(sub.renew_local_grant)
        try:
            assert started.wait(3)
            current = login(mock, expired=False)
        finally:
            release.set()
        with pytest.raises(sub.AuthorizationRequired):
            late.result(timeout=4)
    assert siwc.registration() == current
    assert mock.turns == mock.models == 0


def _renew_in_process(directory, barrier, calls):
    siwc.APP = sub.DIRECTORY = directory
    siwc.PROFILE = directory / "registration.dpapi"

    def post(*args, **kwargs):
        with calls.get_lock():
            calls.value += 1
        return refreshed()

    with patch.object(httpx, "post", post):
        account = sub.grant()
        assert account and not sub.has_valid_grant(account)
        barrier.wait(10)
        assert sub.renew_local_grant(account)["access_token"] == "new"


def test_same_generation_two_processes_one_refresh(mock):
    login(mock)
    ctx = multiprocessing.get_context("spawn")
    calls, barrier = ctx.Value("i", 0), ctx.Barrier(2)
    workers = [ctx.Process(target=_renew_in_process, args=(siwc.APP, barrier, calls)) for _ in range(2)]
    for worker in workers:
        worker.start()
    try:
        for worker in workers:
            worker.join(20)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(5)
    print(f"processes=2 renew={calls.value}")
    assert calls.value == 1
    assert siwc.registration()["access_token"] == "new"


def test_switch_after_catalog_before_responses(mock):
    login(mock, expired=False)
    paths = []

    def upstream(req):
        paths.append(req.url.path)
        login(mock, expired=False)
        return httpx.Response(200, json={"models": [{"slug": "synthetic", "visibility": "list"}]})

    with pytest.raises(sub.AuthorizationRequired):
        asyncio.run(request(transport=httpx.MockTransport(upstream)))
    assert paths == ["/v1/models"]


def test_request_context_survives_background_queue(mock):
    login(mock, expired=False)

    async def run():
        release = asyncio.Event()

        async def job():
            await release.wait()
            await request()

        with sub.bind_request_login():
            task = asyncio.create_task(job())
        login(mock, expired=False)
        release.set()
        with pytest.raises(sub.AuthorizationRequired):
            await task

    asyncio.run(run())
    assert mock.models == mock.turns == 0


def test_dns_queue_rechecks_before_dispatch(mock, monkeypatch):
    from backend.workspace.providers import public_network

    login(mock, expired=False)
    sent = []

    def prepare(transport, req):
        assert not siwc.login.logout()["registered"]
        return req

    async def send(transport, req):
        sent.append(req.url.path)
        return httpx.Response(401)

    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    monkeypatch.setattr(public_network.PublicAsyncTransport, "prepare", prepare)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with pytest.raises(sub.AuthorizationRequired):
        asyncio.run(request())
    assert sent == []


def test_stream_cancelled_without_replay(mock):
    login(mock, expired=False)
    paths, output = [], []

    def upstream(req):
        paths.append(req.url.path)
        if req.method == "GET":
            return httpx.Response(200, json={"models": [{"slug": "synthetic", "visibility": "list"}]})
        return httpx.Response(200, content=b'data: {"type":"response.output_text.delta","delta":"a"}\n\n' * 2)

    def delta(text):
        output.append(text)
        login(mock, expired=False)

    with pytest.raises(sub.AuthorizationRequired):
        asyncio.run(request(transport=httpx.MockTransport(upstream), on_text_delta=delta))
    assert paths == ["/v1/models", "/v1/responses"]
    assert output == ["a"]


def test_readonly_expiry_and_disabled_are_distinct(mock, monkeypatch):
    from backend.cloud import policy
    from backend.workspace.knowledge.provider import get_model_catalog_response

    record = login(mock)
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", True)
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX", "0")
    assert asyncio.run(get_model_catalog_response()).status == "disabled"
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX", "1")
    expired = asyncio.run(get_model_catalog_response())
    assert expired.status == "unauthorized" and "过期" in expired.message and "电脑端" in expired.message
    with pytest.raises(sub.AuthorizationRequired):
        sub.renew_local_grant()
    assert siwc.registration() == record
    assert mock.models == mock.turns == 0


def test_proxy_error_preserves_login_and_redacts_detail(mock):
    current = login(mock, expired=False)

    def proxy(req):
        raise httpx.ProxyError("synthetic-private-detail")

    with pytest.raises(sub.Unavailable) as exc:
        asyncio.run(request(transport=httpx.MockTransport(proxy)))
    assert exc.value.status == 502 and str(exc.value) == sub.PROXY_MESSAGE
    assert siwc.registration() == current
    assert not siwc.login.logout()["registered"]
    assert sub.sign_in_reason() == sub.SIGN_IN_MESSAGE
