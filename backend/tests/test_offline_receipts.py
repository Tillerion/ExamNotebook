"""Offline retries must identify the operation and the revision it committed."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.app import app


@contextmanager
def open_client():
    origin = "http://127.0.0.1:8146"
    with TestClient(app, base_url=origin, headers={
        "Origin": origin, "X-ExamNotebook-Action": "workspace",
    }) as client:
        assert Path(app.state.workspace.settings()["path"]).resolve() == Path(os.environ["EXAMNOTEBOOK_DATA_DIR"]).resolve()
        yield client


@pytest.fixture
def offline_client():
    with open_client() as client:
        yield client


def course(client):
    return "/api/v1/notebooks/" + client.post("/api/v1/notebooks", json={"title": "同名课"}).json()["id"]


@pytest.mark.parametrize("kind", ["review", "note"])
def test_offline_lost_response(offline_client, kind):
    client = offline_client
    base, other = course(client), course(client)
    if kind == "review":
        item = client.post(base + "/forge/flashcards", json={"front": "问题", "back": "答案"}).json()
        path = "/forge/flashcards/" + item["id"] + "/review"
        submit, change = client.post, {"rating": 3}
        version = "base_updated_at"
    else:
        item = client.post(base + "/notes", json={"title": "笔记", "markdown": "原文"}).json()
        path = "/notes/" + item["id"]
        submit, change = client.patch, {"markdown": "本地稿"}
        version = "expected_updated_at"
    url = base + path
    body = dict(change, request_id=str(uuid4()), **{version: item["updated_at"]})
    first = submit(url, json=body)
    assert first.status_code == 200, first.text
    replay = submit(url, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["updated_at"] == first.json()["updated_at"]
    assert submit(other + path, json=body).status_code == 404
    assert submit(url, json=body, headers={"x-exam-reader": "wrong"}).status_code == 403
    assert submit(url, json={**body, "request_id": str(uuid4())}).status_code == 409
    assert submit(url, json={**body, version: first.json()["updated_at"]}).status_code == 409
    changed = {"rating": 1} if kind == "review" else {"markdown": "改稿"}
    assert submit(url, json={**body, **changed}).status_code == 409
    assert submit(url, json={**change, "request_id": body["request_id"]}).status_code == 422
    assert submit(url, json={**body, "request_id": "invalid"}).status_code == 422
    with app.state.workspace.lease() as store, store.transaction(write=False) as conn:
        if kind == "review":
            assert conn.execute("SELECT count(*) FROM forge_flashcard_reviews").fetchone()[0] == 1
            assert conn.execute("SELECT reps FROM forge_flashcards").fetchone()[0] == 1
        else:
            assert conn.execute("SELECT count(*) FROM note_save_receipts").fetchone()[0] == 1
            assert conn.execute("SELECT version FROM sources WHERE note_id=?", (item["id"],)).fetchone()[0] == 2

    # A later write, even of identical content, must not silently rebase the local copy.
    assert submit(url, json=change).status_code == 200
    assert submit(url, json=body).status_code == 409
    if kind == "review":
        delete_url = url.removesuffix("/review")
    else:
        source = next(s for s in client.get(base + "/sources").json() if s["note_id"] == item["id"])
        delete_url = base + "/sources/" + source["id"]
    assert client.delete(delete_url).is_success
    assert submit(url, json=body).status_code in (404, 410)


@pytest.mark.parametrize("kind", ["review", "note"])
@pytest.mark.parametrize("same_request", [True, False])
def test_concurrent_receipts_and_reopen(kind, same_request):
    with open_client() as client:
        base = course(client)
        if kind == "review":
            path = base + "/forge/flashcards"
            card = client.post(path, json={"front": "题", "back": "答"}).json()
            method, url = "POST", path + "/" + card["id"] + "/review"
            body = {"rating": 3, "base_updated_at": card["updated_at"], "request_id": str(uuid4())}
        else:
            note = client.post(base + "/notes", json={"title": "笔记"}).json()
            method, url = "PATCH", base + "/notes/" + note["id"]
            body = {"markdown": "稿", "expected_updated_at": note["updated_at"], "request_id": str(uuid4())}
        other = body if same_request else {**body, "request_id": str(uuid4())}
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda payload: client.request(method, url, json=payload), [body, other]))
        assert sorted(r.status_code for r in results) == [200, 200 if same_request else 409]
        winner = next(i for i, result in enumerate(results) if result.status_code == 200)
    with open_client() as reopened:
        replay = reopened.request(method, url, json=[body, other][winner])
        assert replay.status_code == 200
        assert replay.json()["updated_at"] == results[winner].json()["updated_at"]
        if kind == "review":
            assert reopened.get(path).json()["reviewed_today"] == 1
        else:
            assert reopened.get(base + "/sources").json()[0]["version"] == 2


def test_offline_note_receipt_replay_preserves_image_rewrites_after_donor_deleted(offline_client):
    """Combined PR #23 + PR #22: offline note PATCH carrying foreign image replays with rewrites even after donor deletion."""
    import re
    from backend.tests.test_v2_4_8_params_failover_attachments_mistakes import _make_png_bytes

    client = offline_client
    base = course(client)
    conv = client.post(base + "/conversations", json={"title": "配图会话"}).json()["id"]
    uploaded = client.post(
        base + "/chat-attachments",
        data={"conversation_id": conv},
        files=[("files", ("a.png", _make_png_bytes("A"), "image/png"))],
    )
    assert uploaded.status_code == 201, uploaded.text
    donor = client.post(
        base + "/notes/from-chat-turn",
        json={"answer_markdown": "原题", "attachment_ids": [uploaded.json()[0]["id"]]},
    ).json()["note"]
    donor_url = re.search(r"/api/[^)]+/content", donor["markdown"]).group()
    expected_bytes = client.get(donor_url).content

    target = client.post(base + "/notes", json={"title": "离线目标", "markdown": "初始"}).json()
    body = {
        "markdown": f"离线编辑\n![配图]({donor_url})",
        "expected_updated_at": target["updated_at"],
        "request_id": str(uuid4()),
    }
    first = client.patch(base + "/notes/" + target["id"], json=body)
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert len(first_data["attachment_rewrites"]) == 1
    assert first_data["attachment_rewrites"][0]["from"] == donor_url
    rewritten_url = first_data["attachment_rewrites"][0]["to"]
    assert rewritten_url != donor_url
    assert rewritten_url in first_data["markdown"]

    # Delete donor note (and its source) before offline client retries after lost receipt.
    donor_source = next(s for s in client.get(base + "/sources").json() if s["note_id"] == donor["id"])
    assert client.delete(base + "/sources/" + donor_source["id"]).status_code == 204
    assert client.get(donor_url).status_code == 404

    replay = client.patch(base + "/notes/" + target["id"], json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first_data
    assert client.get(rewritten_url).content == expected_bytes

