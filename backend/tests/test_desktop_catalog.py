"""Offline desktop pipe. No client credentials, issuer, or network transport."""
import asyncio
import os
import time

import httpx
import pytest

from backend import subscription
from backend.cloud import policy
from backend.workspace.forge import llm_bridge
from backend.workspace.knowledge.provider import get_model_catalog_response
from desktop.personal_host import CatalogPipe


@pytest.fixture
def directory(monkeypatch, tmp_path):
    initial = dict(sub="owner", client_id="synthetic", login_generation="first",
                   expires_at=time.time() + 900, access_token="test-only")
    state = dict(current=initial, slug="before", calls=0)
    monkeypatch.setattr(subscription, "_CATALOG_CACHE", {})
    monkeypatch.setattr(subscription, "_CATALOG_GENERATION", 0)
    monkeypatch.setattr(subscription, "_profile", lambda: state["current"])
    monkeypatch.setattr(llm_bridge, "_default_config_root", lambda: tmp_path)
    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX", "1")
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", True)
    monkeypatch.setattr(policy, "enabled", lambda: {})

    async def handle(request):
        assert request.url.path == "/v1/models" and request.method == "GET"
        state["calls"] += 1
        slug = state["slug"]
        if "pause" in state:
            await state.pop("pause")()
        if not slug:
            return httpx.Response(503)
        return httpx.Response(200, json={"models": [{"slug": slug, "visibility": "list"}]})

    monkeypatch.setattr(subscription, "_subscription_egress_options",
                        lambda: {"transport": httpx.MockTransport(handle)})
    monkeypatch.setattr(subscription, "renew_local_grant", lambda *a: pytest.fail("credential write"))
    return state


def test_pipe_refresh_shared_ttl_snapshot_failure_and_retry(directory, monkeypatch):
    async def run():
        pipe = CatalogPipe()
        owner = pipe.identity()
        assert (await get_model_catalog_response()).models[0].slug == "before"
        assert (await get_model_catalog_response()).models[0].slug == "before"
        assert directory["calls"] == 1
        directory["slug"] = "after"
        assert all(await asyncio.gather(*(pipe.execute("catalog", str(i), owner) for i in range(5))))
        assert directory["calls"] == 2
        assert await pipe.execute("verify", "1", owner)
        assert not await pipe.execute("verify", "1", owner)
        assert (await get_model_catalog_response()).models[0].slug == "after"
        forge = await llm_bridge._assemble_forge_models_response(None, [])
        assert forge.codex_status == "ready" and forge.models[0].model_id == "after"
        assert directory["calls"] == 2
        snapshot = llm_bridge._codex_catalog_snapshot_path()
        assert "after" in snapshot.read_text("utf8")
        directory["slug"] = None
        assert not await pipe.execute("catalog", "failed", owner)
        assert not await pipe.execute("verify", "failed", owner)
        assert (await llm_bridge._get_forge_codex_catalog(force_refresh=False))[1] == "stale"
        expired = time.time() - llm_bridge._CODEX_CATALOG_SNAPSHOT_TTL_SECONDS - 60
        os.utime(snapshot, (expired, expired))
        assert not await pipe.execute("catalog", "expired", owner)
        assert llm_bridge._read_codex_catalog_snapshot(snapshot) is None
        directory["slug"] = "retry"
        assert await pipe.execute("catalog", "retry", owner)
        assert not await pipe.execute("verify", "2", owner)
        assert "retry" in snapshot.read_text("utf8")
        monkeypatch.setattr(policy, "PERSONAL", False)
        assert not await pipe.execute("catalog", "strict", owner)
        assert not await pipe.execute("verify", "retry", owner)

    asyncio.run(run())


def test_pipe_thread_preserves_readonly_context(directory, monkeypatch):
    from desktop import personal_host

    async def run():
        pipe = CatalogPipe()
        loop = asyncio.get_running_loop()
        replies = asyncio.Queue()
        def receive(*args, **kwargs):
            loop.call_soon_threadsafe(replies.put_nowait, args)
        monkeypatch.setattr(personal_host, "print", receive, raising=False)
        async def check_context():
            assert subscription._desktop_reader.get()
            assert subscription._request_login.get() == pipe.identity()
        directory["pause"] = check_context
        ticket = "a" * 32
        for action in ("catalog", "verify"):
            await asyncio.to_thread(pipe.submit, loop, action, ticket)
            assert await asyncio.wait_for(replies.get(), 3) == ("DIRECTORY", ticket, "ok")
        assert directory["calls"] == 1
    asyncio.run(run())


@pytest.mark.parametrize("change", ["logout", "other", "same"])
def test_discard_during_fetch_and_before_ui(directory, change):
    async def run():
        pipe = CatalogPipe()
        owner = pipe.identity()
        snapshot = llm_bridge._codex_catalog_snapshot_path()
        assert await pipe.execute("catalog", "prior", owner)
        saved = snapshot.read_bytes()

        async def switch():
            directory["current"] = None if change == "logout" else dict(
                directory["current"], sub="other" if change == "other" else "owner",
                login_generation="next")

        directory.update(slug="late", pause=switch)
        assert not await pipe.execute("catalog", "late", owner)
        assert not await pipe.execute("verify", "prior", owner)
        assert not await pipe.execute("catalog", "queued", owner)
        assert snapshot.read_bytes() == saved
        assert not subscription._CATALOG_CACHE
        assert directory["calls"] == 2

    asyncio.run(run())


def test_ordinary_late_read_cannot_replace_forced_cache(directory):
    async def run():
        ready, done = asyncio.Event(), asyncio.Event()

        async def pause():
            ready.set()
            await done.wait()

        directory.update(pause=pause)
        old = asyncio.create_task(llm_bridge._get_forge_codex_catalog(force_refresh=False))
        await asyncio.wait_for(ready.wait(), 3)
        pipe = CatalogPipe()
        directory.update(slug="fresh")
        assert await pipe.execute("catalog", "new", pipe.identity())
        done.set()
        assert (await old)[1] != "ready"
        assert (await get_model_catalog_response()).models[0].slug == "fresh"
        assert "fresh" in llm_bridge._codex_catalog_snapshot_path().read_text("utf8")
        assert directory["calls"] == 2

    asyncio.run(run())
