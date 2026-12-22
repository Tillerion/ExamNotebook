"""Actual desktop SIWC timer, isolated personal gateway + worker, offline issuer."""
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import httpx
import pytest

pytest.importorskip("win32crypt")
from backend import siwc, subscription
from backend.tests.test_cloud import API, NB, ok, wait_for
from backend.tests.test_personal import personal  # noqa: F401
from desktop.sidecar import maintain_subscription


@pytest.fixture
def pipeline(personal, monkeypatch, request):
    cluster = personal
    mode = getattr(request, "param", "managed")
    env = cluster.env
    monkeypatch.setattr(cluster, "env", lambda: dict(
        env(), EXAM_PERSONAL_ALLOW_LOCAL_CODEX="1", FIXTURE_CODEX=mode))
    directory = cluster.root / "local/ExamNotebook/phase0"
    monkeypatch.setattr(siwc, "APP", directory)
    monkeypatch.setattr(siwc, "PROFILE", directory / "registration.dpapi")
    monkeypatch.setattr(subscription, "DIRECTORY", directory)
    monkeypatch.setenv("LOCALAPPDATA", str(cluster.root / "local"))
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "0")
    cluster.start()
    cluster.login("alice")
    client = cluster.clients["alice"]
    nb = NB + "/" + ok(client.get(NB))[0]["id"]

    def turn():
        conv = ok(client.post(nb + "/conversations", json={"title": "fixture"}))
        return client.post(nb + "/conversations/" + conv["id"] + "/turns", json={
            "provider": "responses", "model": "fixture-codex", "mode": "free",
            "question": "offline", "selected_source_ids": [], "run_id": str(uuid.uuid4()),
        })

    def catalog():
        return client.get(API + "/knowledge/models")

    rotations = []
    started, release = threading.Event(), threading.Event()

    def rotate(url, **options):
        rotations.append(1)
        assert url == siwc.ISSUER + "/api/accounts/oauth/token"
        assert options["data"]["grant_type"] == "refresh_token"
        started.set()
        assert release.wait(12)
        return httpx.Response(200, json={
            "access_token": "fixture-readonly", "refresh_token": "synthetic-next",
            "scope": siwc.SCOPE, "token_type": "Bearer", "expires_in": 3600,
        })

    monkeypatch.setattr(httpx, "post", rotate)
    return cluster, catalog, turn, rotations, started, release


def replace(subject, *, expired=False):
    record = dict(
        sub=subject, client_id="fixture-client", login_generation=uuid.uuid4().hex,
        scope=siwc.SCOPE, access_token="fixture-readonly", refresh_token="synthetic-original",
        expires_at=1 if expired else time.time() + 3600,
    ) if subject else {}
    with siwc.registration_lock():
        siwc.protected_write(record)
    return record


@contextmanager
def desktop_timer(release):
    stop = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        owner = pool.submit(maintain_subscription, stop)
        try:
            yield
        finally:
            stop.set()
            release.set()
            owner.result(timeout=5)


def test_expired_personal_requests_wait_for_independent_timer(pipeline):
    cluster, catalog, turn, rotations, started, release = pipeline
    initial = replace("one", expired=True)
    with ThreadPoolExecutor(2) as pool, desktop_timer(release):
        # Timer fires before any client request.
        assert started.wait(4)
        directory, answer = pool.submit(catalog), pool.submit(turn)
        wait_for(lambda: cluster.events("alice").count("waiting") == 2, 7)
        assert cluster.events("alice") == ["waiting", "waiting"]
        release.set()
        models = ok(directory.result())
        assert models["status"] == "ready" and models["models"][0]["slug"] == "fixture-codex"
        first = answer.result()
        assert "isolated output" in first.text
        second = turn()
        assert "isolated output" in second.text
        assert all(word not in str(models) + first.text + second.text
                   for word in ("fixture-readonly", "synthetic-next", "synthetic-original", "login_generation"))
        assert siwc.registration()["login_generation"] == initial["login_generation"]
        assert rotations == [1]
        assert cluster.events("alice").count("/v1/responses") == 2
        print("managed queued=2 rotations=1 completed=2 subsequent=1")


@pytest.mark.parametrize("next_subject", [None, "two", "one"])
def test_old_personal_queue_never_borrows_login(pipeline, next_subject):
    cluster, catalog, turn, rotations, _, release = pipeline
    replace("one", expired=True)
    with ThreadPoolExecutor(2) as pool:
        directory, answer = pool.submit(catalog), pool.submit(turn)
        wait_for(lambda: cluster.events("alice").count("waiting") == 2, 7)
        current = replace(next_subject)
        with desktop_timer(release):
            assert ok(directory.result())["status"] == "unauthorized"
            assert "isolated output" not in answer.result().text
    assert cluster.events("alice") == ["waiting", "waiting"]
    assert not rotations and siwc.registration() == current
    print(f"next={next_subject} models=0 responses=0 rotations=0 overwritten=0")


def test_desktop_rotation_in_flight_discards_late_result(pipeline):
    cluster, catalog, turn, rotations, started, release = pipeline
    replace("one", expired=True)
    with ThreadPoolExecutor(2) as pool, desktop_timer(release):
        assert started.wait(4)
        directory, answer = pool.submit(catalog), pool.submit(turn)
        wait_for(lambda: cluster.events("alice").count("waiting") == 2, 7)
        current = replace("two")
        release.set()
        assert ok(directory.result())["status"] == "unauthorized"
        assert "isolated output" not in answer.result().text
    assert siwc.registration() == current
    assert rotations == [1] and cluster.events("alice") == ["waiting", "waiting"]
    print("late rotation=1 overwritten=0 models=0 responses=0")


@pytest.mark.parametrize("pipeline", ["external"], indirect=True)
def test_external_manager_remains_readonly(pipeline):
    cluster, catalog, turn, rotations, _, _ = pipeline
    initial = replace("one", expired=True)
    result = ok(catalog())
    assert result["status"] == "unauthorized"
    assert "电脑端" in result["message"] and "重新登录" in result["message"]
    response = turn()
    assert "重新登录" in response.text
    assert not rotations and not cluster.events("alice") and siwc.registration() == initial
    print("external rotations=0 models=0 responses=0 native-login hint=yes")


@pytest.mark.parametrize("pipeline", ["stream"], indirect=True)
def test_stream_is_not_replayed_after_login_change(pipeline):
    cluster, _, turn, rotations, _, _ = pipeline
    replace("one")
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(turn)
        wait_for(lambda: "piece-consumed" in cluster.events("alice"), 7)
        current = replace("one")
        (cluster.root / "release-stream").touch()
        response = answer.result()
    assert "visible-first" in response.text and "late-piece" not in response.text
    assert cluster.events("alice").count("/v1/responses") == 1
    assert not rotations and siwc.registration() == current
    print("visible stream pieces=1 responses=1 replays=0")
