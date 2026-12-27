"""Learning extraction may only send to the chosen recipient within the current consent window."""

import asyncio
import json
from pathlib import Path
import threading
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from backend import subscription
from backend.app import app
from backend.cloud.routes import permitted
from backend.workspace import learning_profile as lp
from backend.workspace.common import utc_now
from backend.workspace.providers import adapters
from backend.workspace.providers.registry import SlotUpdateItem, save_capability_slots

API = "/api/v1/"


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    with TestClient(app, base_url="http://127.0.0.1", headers={
        "Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace",
    }) as client:
        manager = app.state.workspace
        assert Path(manager.settings()["path"]).resolve().is_relative_to(tmp_path.resolve())
        nb = client.post(API + "notebooks", json={"title": "微积分"}).json()["id"]
        provider = client.post(API + "providers", json={
            "preset_id": "custom_openai", "name": "Local",
            "base_url": "http://127.0.0.1:1/v1", "api_key": "local-test-only",
            "models": [{"id": m, "display_name": m, "slots": ["chat", "reasoning"],
                        "enabled": m != "off"} for m in ("a", "b", "c", "off")],
        }).json()["id"]

        def slots(**targets):
            result = client.put(API + "providers/slots", json={"slots": [
                {"slot": key, "provider_id": provider if model else None, "model_id": model}
                for key, model in targets.items()
            ]})
            assert result.is_success, result.text

        slots(chat="a", reasoning="b", memory="")
        yield client, manager, nb, slots


def add_pair(manager, nb, tag):
    with manager.lease() as store, store.transaction(write=True) as conn:
        now, conv, answer = utc_now(), str(uuid4()), str(uuid4())
        conn.execute("INSERT INTO conversations(id, notebook_id, title, created_at, updated_at) "
                     "VALUES(?,?,?,?,?)", (conv, nb, tag, now, now))
        conn.executemany(
            "INSERT INTO messages(id,conversation_id,position,role,content_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            [(str(uuid4()), conv, 1, "user", json.dumps({"text": tag}), now),
             (answer, conv, 2, "assistant", json.dumps({"text": tag + "-answer"}), now)],
        )
    return answer


def test_memory_follows_only_chat_and_never_bypasses_a_broken_selection(lab):
    client, manager, _, slots = lab

    def selected():
        with manager.lease() as store, store.transaction() as conn:
            target = lp.resolve_memory_llm_target(conn)
            return target.model_id if target else None

    assert selected() == "a"
    slots(chat="b", reasoning="a")
    assert selected() == "b"
    slots(memory="c")
    assert selected() == "c"
    for model in ("off", "unknown"):
        slots(memory=model)
        assert selected() is None
    slots(memory="", chat="off")
    assert selected() is None
    slots(chat="")
    assert selected() is None


@pytest.mark.parametrize("model", ["", "deleted"])
def test_deleted_explicit_provider_does_not_redirect_memory(lab, model):
    client, _, nb, slots = lab
    path = API + f"notebooks/{nb}/learning-profile/extract/preview"
    pid = client.post(API + "providers", json={
        "preset_id": "custom_openai", "name": "Second", "api_key": "local-only",
        "base_url": "http://127.0.0.1:2/v1", "models": [{"id": "deleted", "display_name": "deleted"}],
    }).json()["id"]
    client.put(API + "providers/slots", json={"slots": [
        {"slot": "memory", "provider_id": pid, "model_id": model},
    ]}).raise_for_status()
    assert client.post(path).json()["recipient"] == "Second · deleted"
    client.delete(API + "providers/" + pid).raise_for_status()
    assert client.post(path).status_code == 409
    slots(memory="")
    assert client.post(path).json()["recipient"] == "Local · a"


@pytest.mark.parametrize("scope", ["auto", "course", "global"])
def test_reopening_preserves_history_without_recollecting_it(lab, scope):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/"
    for on in (False, True):
        if scope == "course":
            r = client.put(path + "learning-settings", json={"enabled": True, "memory_enabled": on})
        else:
            field = "memory_enabled" if scope == "global" else "memory_auto_extract_enabled"
            r = client.put(API + "settings/learning", json={field: on})
        assert r.is_success
        if not on:
            for i in range(4):
                add_pair(manager, nb, f"old-{i}")
    with manager.lease() as store, store.transaction() as conn:
        assert lp.count_pending_new_turns(conn, nb) == 0
        assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 8


@pytest.fixture
def deliveries(monkeypatch):
    received = []

    async def capture(request):
        body = json.loads(request.content)
        received.append((body["model"], json.loads(body["messages"][-1]["content"])))
        answer = '{"facts":[],"resolved_fact_ids":[]}'
        if body.get("stream"):
            frame = {"choices": [{"delta": {"content": answer}, "finish_reason": "stop"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(capture))
    return received


def test_manual_history_requires_current_preview_even_when_auto_is_off(lab, deliveries):
    client, manager, nb, slots = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    assert permitted("POST", path + "/preview", True)
    assert not permitted("POST", path + "/preview", False)
    client.put(API + "settings/learning", json={"memory_auto_extract_enabled": False}).raise_for_status()
    # An unrelated style save must not restore automatic collection.
    saved = client.put(API + "settings/learning", json={"custom_instruction": "省略寒暄"})
    assert saved.json()["memory_auto_extract_enabled"] is False
    other = client.post(API + "notebooks", json={"title": "物理"}).json()["id"]
    add_pair(manager, other, "other-course")
    for i in range(22):
        add_pair(manager, nb, f"old-{i}")
    assert client.post(path + "?force=true").status_code == 422
    preview = client.post(path + "/preview").json()
    assert preview["recipient"] == "Local · a"
    slots(memory="c")
    assert client.post(path, json={"revision": preview["revision"]}).status_code == 409
    assert not deliveries
    revision = client.post(path + "/preview").json()["revision"]
    assert client.post(path, json={"revision": revision}).json()["used_model"] == "c"
    (target, payload), = deliveries
    assert target == "c"
    assert [t["question"] for t in payload["recent_turns"]] == [f"old-{i}" for i in range(6, 22)]
    client.put(API + "settings/learning", json={"memory_enabled": False}).raise_for_status()
    assert client.post(path + "/preview").status_code == 409
    assert client.post(path, json={"revision": revision}).status_code == 409
    assert len(deliveries) == 1


@pytest.mark.parametrize("change", ["relogin", "switch", "logout", "rotate", "retarget", "reopen", "disable"])
def test_queued_turns_revalidated_before_wire_and_not_reused(lab, deliveries, monkeypatch, change):
    client, manager, nb, slots = lab
    account = dict(sub="alice", client_id="client", login_generation="one", access_token="fake")
    monkeypatch.setattr(subscription, "grant", lambda: account or None)
    entered, release = threading.Event(), threading.Event()
    bridge = lp.call_forge_llm_with_runtime
    original = lp.extract_course_memory_facts

    async def pause(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return await delegate(*args, **kwargs)

    if change in ("switch", "rotate", "logout"):
        delegate = original
        monkeypatch.setattr(lp, "extract_course_memory_facts", pause)
    else:
        delegate = bridge
        monkeypatch.setattr(lp, "call_forge_llm_with_runtime", pause)

    root = Path(manager.settings()["path"])

    def enqueue(i):
        with subscription.bind_request_login():
            return lp.schedule_background_memory_extraction(
                manager, notebook_id=nb, initial_root=root, assistant_id=add_pair(manager, nb, f"tag-{i}"),
            )

    def finish():
        workers = [t for t in threading.enumerate() if t.name == f"v25-mem-{nb[:8]}"]
        for t in workers:
            t.join(6)
            assert not t.is_alive()

    try:
        assert [enqueue(i) for i in range(4)] == [False, False, False, True]
        assert entered.wait(5)
        if change == "switch":
            account.update(sub="bob", login_generation="two")
        if change == "relogin":
            account.update(login_generation="two")
        if change == "logout":
            account.clear()
        if change == "rotate":
            account.update(access_token="renewed")
        if change == "retarget":
            slots(memory="c")
        if change in ("reopen", "disable"):
            for on in ([False, True] if change == "reopen" else [False]):
                client.put(API + "settings/learning", json={"memory_auto_extract_enabled": on}).raise_for_status()
    finally:
        release.set()
        finish()
    if change == "rotate":
        assert len(deliveries) == 1
    else:
        assert not deliveries
    if change == "disable":
        client.put(API + "settings/learning", json={"memory_auto_extract_enabled": True}).raise_for_status()
    assert [enqueue(i) for i in range(4, 8)] == [False, False, False, True]
    finish()
    assert len(deliveries) == (2 if change == "rotate" else 1)
    target, payload = deliveries[-1]
    assert target == ("c" if change == "retarget" else "a")
    assert [t["question"] for t in payload["recent_turns"]] == [f"tag-{i}" for i in range(4, 8)]


def test_subscription_catalog_wait_does_not_outlive_confirmation(lab, monkeypatch):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    add_pair(manager, nb, "history")
    account = dict(sub="alice", client_id="local", login_generation="first",
                   access_token="synthetic", expires_at=9999999999)
    monkeypatch.setattr(subscription, "grant", lambda: account)
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    client.put(API + "providers/slots", json={"slots": [
        {"slot": "memory", "provider_kind": "codex_siwc", "model_id": "fixture"},
    ]}).raise_for_status()
    revision = client.post(path + "/preview").json()["revision"]
    requests = []

    async def catalog(request):
        requests.append(request.method)
        assert request.url.path.endswith("/models")
        with manager.lease() as store, store.transaction(write=True) as conn:
            pid = conn.execute("SELECT provider_id FROM capability_slots WHERE slot='chat'").fetchone()[0]
            save_capability_slots(conn, [SlotUpdateItem(slot="memory", provider_id=pid, model_id="c")])
        return httpx.Response(200, json={"models": [
            {"slug": "fixture", "visibility": "list", "supports_structured_outputs": True},
        ]})

    subscription.clear_model_catalog_cache()
    monkeypatch.setattr(subscription, "_subscription_egress_options", lambda **kw: {
        "transport": httpx.MockTransport(catalog), "trust_env": False,
    })
    try:
        result = client.post(path, json={"revision": revision})
        assert result.status_code == 409, result.text
        assert client.post(path + "/preview").json()["recipient"] == "Local · c"
        assert requests == ["GET"]
    finally:
        subscription.clear_model_catalog_cache()


@pytest.mark.parametrize("change", ["new_turn", "new_fact", "edited_fact", "delete_before_send", "replay"])
def test_manual_consent_is_single_use_and_bound_to_content(lab, deliveries, monkeypatch, change):
    client, manager, nb, _ = lab
    base = API + f"notebooks/{nb}/learning-profile"
    path = base + "/extract"
    add_pair(manager, nb, "authorized")
    fact = client.post(base + "/facts", json={"topic": "极限", "fact_text": "删除前的盲区"}).json()
    item = base + "/facts/" + fact["id"]
    approval = client.post(path + "/preview").json()
    if change == "new_turn":
        add_pair(manager, nb, "new-after-preview")
    elif change == "new_fact":
        client.post(base + "/facts", json={"topic": "其他", "fact_text": "预览后新增"}).raise_for_status()
    elif change == "edited_fact":
        client.patch(item, json={"fact_text": "预览后修改"}).raise_for_status()
    elif change == "delete_before_send":
        bridge = lp.call_forge_llm_with_runtime

        async def remove_then_send(*args, **kwargs):
            with manager.lease() as store, store.transaction(write=True) as conn:
                assert conn.execute("DELETE FROM course_memory_facts WHERE id=?", (fact["id"],)).rowcount == 1
            return await bridge(*args, **kwargs)

        monkeypatch.setattr(lp, "call_forge_llm_with_runtime", remove_then_send)
    else:
        assert client.post(path, json=approval).status_code == 200
        assert len(deliveries) == 1
        add_pair(manager, nb, "new-after-consent")
    assert client.post(path, json=approval).status_code == 409
    assert len(deliveries) == int(change == "replay")


def test_failed_manual_send_needs_new_consent(lab, deliveries, monkeypatch):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    add_pair(manager, nb, "try-again")
    approval = client.post(path + "/preview").json()

    async def fail(*args, **kwargs):
        raise lp.WorkspaceError(502, "fixture_failure", "合成上游失败")

    with monkeypatch.context() as patch:
        patch.setattr(lp, "call_forge_llm_with_runtime", fail)
        assert client.post(path, json=approval).status_code == 502
    assert client.post(path, json=approval).status_code == 409
    assert not deliveries
    fresh = client.post(path + "/preview").json()
    assert client.post(path, json=fresh).status_code == 200
    assert len(deliveries) == 1


def test_one_manual_sender_for_concurrent_confirmations(lab, deliveries, monkeypatch):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    add_pair(manager, nb, "only-once")
    superseded = client.post(path + "/preview").json()
    approval = client.post(path + "/preview").json()
    assert client.post(path, json=superseded).status_code == 409
    entered, release = threading.Event(), threading.Event()
    bridge = lp.call_forge_llm_with_runtime

    async def hold_first(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert await asyncio.to_thread(release.wait, 5)
        return await bridge(*args, **kwargs)

    monkeypatch.setattr(lp, "call_forge_llm_with_runtime", hold_first)
    first = []
    worker = threading.Thread(target=lambda: first.append(client.post(path, json=approval).status_code))
    worker.start()
    try:
        assert entered.wait(5)
        assert client.post(path, json=approval).status_code == 409
        assert client.post(path + "/preview").status_code == 409
        assert not deliveries
    finally:
        release.set()
        worker.join(6)
    assert first == [200]
    assert client.post(path, json=approval).status_code == 409
    assert len(deliveries) == 1
    assert client.post(path + "/preview").status_code == 200


@pytest.mark.parametrize("change", ["reopen", "switch", "stop_again"])
def test_four_new_turns_are_rescheduled_when_old_worker_exits(lab, deliveries, monkeypatch, change):
    client, manager, nb, slots = lab
    root = Path(manager.settings()["path"])
    account = dict(sub="alice", client_id="client", login_generation="one", access_token="fake")
    monkeypatch.setattr(subscription, "grant", lambda: account)
    entered, release = threading.Event(), threading.Event()
    bridge = lp.call_forge_llm_with_runtime

    async def hold_response(*args, **kwargs):
        result = await bridge(*args, **kwargs)
        entered.set()
        assert release.wait(5)
        return result

    def batch(prefix):
        for i in range(4):
            with subscription.bind_request_login():
                lp.schedule_background_memory_extraction(
                    manager, notebook_id=nb, initial_root=root, assistant_id=add_pair(manager, nb, f"{prefix}-{i}"),
                )

    def enable(on):
        client.put(API + "settings/learning", json={"memory_auto_extract_enabled": on}).raise_for_status()

    monkeypatch.setattr(lp, "call_forge_llm_with_runtime", hold_response)
    try:
        batch("old")
        assert entered.wait(5)
        enable(False)
        batch("disabled")
        if change == "switch":
            account.update(sub="bob", login_generation="two")
        enable(True)
        slots(memory="c")
        batch("fresh")
        if change == "stop_again":
            enable(False)
    finally:
        release.set()
        for worker in threading.enumerate():
            if worker.name == f"v25-mem-{nb[:8]}":
                worker.join(6)
                assert not worker.is_alive()
    assert [model for model, _ in deliveries] == (["a"] if change == "stop_again" else ["a", "c"])
    if change != "stop_again":
        assert [t["question"] for t in deliveries[1][1]["recent_turns"]] == [f"fresh-{i}" for i in range(4)]
        with manager.lease() as store, store.transaction() as conn:
            assert lp.count_pending_new_turns(conn, nb) == 0


def _admit(manager, nb, ids):
    root = Path(manager.settings()["path"])
    for mid in ids:
        lp.schedule_background_memory_extraction(manager, notebook_id=nb, initial_root=root, assistant_id=mid)


def _join_extraction(nb):
    for worker in threading.enumerate():
        if worker.name == f"v25-mem-{nb[:8]}":
            worker.join(6)
            assert not worker.is_alive()


def _progress(manager, nb):
    with manager.lease() as store, store.transaction() as conn:
        row = conn.execute(
            "SELECT last_extracted_turn_count FROM course_profile_summaries WHERE notebook_id=?", (nb,),
        ).fetchone()
        return (row[0] if row else 0, lp.count_pending_new_turns(conn, nb))


@pytest.mark.parametrize("when", ["busy_preview", "busy_submit", "after_auto"])
def test_auto_excludes_manual_for_same_batch_only(lab, deliveries, monkeypatch, when):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    ids = [add_pair(manager, nb, f"batch-{i}") for i in range(4)]
    approval = client.post(path + "/preview").json()
    entered, release = threading.Event(), threading.Event()
    bridge = lp.call_forge_llm_with_runtime

    async def hold_first(*args, **kwargs):
        result = await bridge(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            assert await asyncio.to_thread(release.wait, 5)
        return result

    monkeypatch.setattr(lp, "call_forge_llm_with_runtime", hold_first)
    try:
        _admit(manager, nb, ids)
        assert entered.wait(5)
        if when == "busy_preview":
            response = client.post(path + "/preview")
            assert response.status_code == 409 and "memory_extract_busy" in response.text
        elif when == "busy_submit":
            assert client.post(path, json=approval).status_code == 409
        other = client.post(API + "notebooks", json={"title": "物理"}).json()["id"]
        add_pair(manager, other, "unrelated")
        other_path = API + f"notebooks/{other}/learning-profile/extract"
        assert client.post(other_path, json=client.post(other_path + "/preview").json()).status_code == 200
        assert _progress(manager, other) == (1, 0)
    finally:
        release.set()
        _join_extraction(nb)
    # A model returning no facts leaves the visible payload unchanged.
    assert client.post(path, json=approval).status_code == 409
    assert _progress(manager, nb) == (4, 0)
    assert len(deliveries) == 2
    assert client.post(path, json=client.post(path + "/preview").json()).status_code == 200
    assert len(deliveries) == 3


@pytest.mark.parametrize("extra", [0, 4])
def test_manual_first_drains_only_new_automatic_turns(lab, deliveries, monkeypatch, extra):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    ids = [add_pair(manager, nb, f"original-{i}") for i in range(4)]
    _admit(manager, nb, ids[:3])
    approval = client.post(path + "/preview").json()
    entered, release = threading.Event(), threading.Event()
    bridge = lp.call_forge_llm_with_runtime

    async def hold_manual(*args, **kwargs):
        result = await bridge(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            assert await asyncio.to_thread(release.wait, 5)
        return result

    monkeypatch.setattr(lp, "call_forge_llm_with_runtime", hold_manual)
    status = []
    worker = threading.Thread(target=lambda: status.append(client.post(path, json=approval).status_code))
    worker.start()
    try:
        assert entered.wait(5)
        # The last answer is visible to manual extraction before the scheduler admits it.
        _admit(manager, nb, ids[3:])
        _admit(manager, nb, [add_pair(manager, nb, f"fresh-{i}") for i in range(extra)])
        _join_extraction(nb)
        assert len(deliveries) == 1
        assert _progress(manager, nb) == (0, 4 + extra)
    finally:
        release.set()
        worker.join(6)
        _join_extraction(nb)
    assert status == [200]
    assert _progress(manager, nb) == (4 + extra, 0)
    assert len(deliveries) == (2 if extra else 1)
    if extra:
        assert [t["question"] for t in deliveries[-1][1]["recent_turns"]] == [f"fresh-{i}" for i in range(4)]


@pytest.mark.parametrize("mode", ["manual_cancel", "auto_cancel", "auto_error"])
def test_failed_or_cancelled_extraction_releases_course(lab, deliveries, monkeypatch, mode):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    ids = [add_pair(manager, nb, f"initial-{i}") for i in range(4)]
    entered = asyncio.Event()
    bridge = lp.call_forge_llm_with_runtime

    async def interrupted(*args, **kwargs):
        if mode == "auto_error":
            raise lp.WorkspaceError(502, "fixture_failure", "合成上游失败")
        if mode == "auto_cancel":
            raise asyncio.CancelledError()
        if not entered.is_set():
            entered.set()
            await asyncio.Future()
        return await bridge(*args, **kwargs)

    async def cancel_manual(store, token):
        task = asyncio.create_task(lp.extract_learning_profile_route(
            UUID(nb), lp.MemoryExtractionConfirmation(revision=token), force=True, store=store,
        ))
        await asyncio.wait_for(entered.wait(), 5)
        _admit(manager, nb, ids)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with monkeypatch.context() as patch:
        patch.setattr(lp, "call_forge_llm_with_runtime", interrupted)
        if mode == "manual_cancel":
            token = client.post(path + "/preview").json()["revision"]
            with manager.lease() as store:
                asyncio.run(cancel_manual(store, token))
        else:
            _admit(manager, nb, ids)
        _join_extraction(nb)
    assert _progress(manager, nb) == ((4, 0) if mode == "manual_cancel" else (0, 4))
    assert len(deliveries) == int(mode == "manual_cancel")
    assert client.post(path, json=client.post(path + "/preview").json()).status_code == 200
    assert _progress(manager, nb)[1] == 0


@pytest.mark.parametrize("already_admitted", [0, 3])
def test_successful_manual_extraction_excludes_late_admissions(lab, deliveries, already_admitted):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    original = [add_pair(manager, nb, f"original-{i}") for i in range(4)]
    _admit(manager, nb, original[:already_admitted])
    approval = client.post(path + "/preview").json()
    assert client.post(path, json=approval).status_code == 200
    assert _progress(manager, nb) == (4, 0)
    assert [t["ref_id"] for t in deliveries[0][1]["recent_turns"]] == [f"msg:{mid}" for mid in original]

    # Database commit has already made the replies visible to the manual request.
    # The completion callback for one or more of them runs only after it succeeds.
    _admit(manager, nb, original[already_admitted:])
    _join_extraction(nb)
    assert _progress(manager, nb) == (4, 0)
    fresh = [add_pair(manager, nb, f"fresh-{i}") for i in range(3)]
    _admit(manager, nb, fresh)
    _join_extraction(nb)
    assert len(deliveries) == 1 and _progress(manager, nb) == (4, 3)
    fresh.append(add_pair(manager, nb, "fresh-3"))
    _admit(manager, nb, fresh[-1:])
    _join_extraction(nb)
    assert len(deliveries) == 2 and _progress(manager, nb) == (8, 0)
    assert [t["ref_id"] for t in deliveries[1][1]["recent_turns"]] == [f"msg:{mid}" for mid in fresh]

    assert client.post(path, json=client.post(path + "/preview").json()).status_code == 200
    assert len(deliveries) == 3 and _progress(manager, nb) == (16, 0)


@pytest.mark.parametrize("outcome", ["error", "cancel", "rollback"])
def test_unsuccessful_manual_extraction_does_not_consume_late_turn(lab, deliveries, monkeypatch, outcome):
    client, manager, nb, _ = lab
    path = API + f"notebooks/{nb}/learning-profile/extract"
    ids = [add_pair(manager, nb, f"retry-{i}") for i in range(4)]
    _admit(manager, nb, ids[:3])
    approval = client.post(path + "/preview").json()

    async def interrupt(*args, **kwargs):
        if outcome == "cancel":
            raise asyncio.CancelledError()
        raise lp.WorkspaceError(502, "fixture_failure", "合成上游失败")

    def rollback(*args, **kwargs):
        raise lp.WorkspaceError(500, "fixture_rollback", "模拟写入回滚")

    with monkeypatch.context() as patch, manager.lease() as store:
        if outcome == "rollback":
            patch.setattr(lp, "_apply_extracted_facts", rollback)
        else:
            patch.setattr(lp, "call_forge_llm_with_runtime", interrupt)
        with pytest.raises(asyncio.CancelledError if outcome == "cancel" else lp.WorkspaceError):
            asyncio.run(lp.extract_learning_profile_route(
                UUID(nb), lp.MemoryExtractionConfirmation(**approval), force=True, store=store,
            ))
    # In the rollback case the failed manual operation already reached the mock provider.
    assert len(deliveries) == int(outcome == "rollback") and _progress(manager, nb) == (0, 3)
    _admit(manager, nb, ids[3:])
    _join_extraction(nb)
    assert len(deliveries) == 1 + int(outcome == "rollback") and _progress(manager, nb) == (4, 0)
    assert [t["ref_id"] for t in deliveries[-1][1]["recent_turns"]] == [f"msg:{mid}" for mid in ids]
