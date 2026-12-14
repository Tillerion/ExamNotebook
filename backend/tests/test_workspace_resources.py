import concurrent.futures
import time
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.workspace import (
    WorkspaceError,
    WorkspaceManager,
    register_workspace_errors,
)
from backend.workspace.conversations import append_message, router as conversations_router
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.notes import router as notes_router

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _build_app(manager: WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(notes_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")
    return app


@pytest.fixture()
def workspace_client(tmp_path):
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    manager = WorkspaceManager(config_root=cfg, data_root=data)
    client = TestClient(_build_app(manager), base_url="http://127.0.0.1")
    return manager, client, cfg, data


def _create_notebook(client: TestClient, title: str, description: str | None = None) -> dict:
    payload: dict[str, object] = {"title": title}
    if description is not None:
        payload["description"] = description
    res = client.post("/api/v1/notebooks", json=payload, headers=WRITE_HEADERS)
    assert res.status_code == 201
    return res.json()


def test_notebooks_crud_archive_restore_and_ordering(workspace_client):
    manager, client, _cfg, _data = workspace_client

    assert client.get("/api/v1/notebooks").json() == []
    assert client.get("/api/v1/notebooks?archived=true").json() == []

    nb1 = _create_notebook(client, "  Microeconomics  ", "Consumer choice")
    assert nb1["title"] == "Microeconomics"
    assert nb1["description"] == "Consumer choice"
    assert nb1["archived"] is False
    assert nb1["created_at"].endswith("Z")
    assert nb1["updated_at"].endswith("Z")
    uuid.UUID(nb1["id"])

    time.sleep(0.002)
    nb2 = _create_notebook(client, "Macroeconomics")
    assert nb2["description"] == ""

    # Active list is ordered by updated_at DESC, id ASC.
    active = client.get("/api/v1/notebooks").json()
    assert [item["id"] for item in active] == [nb2["id"], nb1["id"]]

    # Partial PATCH updates only title and bumps updated_at to move nb1 first.
    time.sleep(0.002)
    patched = client.patch(
        f"/api/v1/notebooks/{nb1['id']}",
        json={"title": "  Microeconomics II  "},
        headers=WRITE_HEADERS,
    )
    assert patched.status_code == 200
    nb1_updated = patched.json()
    assert nb1_updated["title"] == "Microeconomics II"
    assert nb1_updated["description"] == "Consumer choice"
    assert nb1_updated["archived"] is False
    assert nb1_updated["updated_at"] >= nb2["updated_at"]

    active_after_patch = client.get("/api/v1/notebooks").json()
    assert [item["id"] for item in active_after_patch] == [nb1["id"], nb2["id"]]

    # Seed a note and conversation under nb1 before archiving.
    note_res = client.post(
        f"/api/v1/notebooks/{nb1['id']}/notes",
        json={"title": "Lecture 1", "markdown": "# Utility\n\n$U(x,y)$"},
        headers=WRITE_HEADERS,
    )
    assert note_res.status_code == 201
    note_id = note_res.json()["id"]

    conv_res = client.post(
        f"/api/v1/notebooks/{nb1['id']}/conversations",
        json={},
        headers=WRITE_HEADERS,
    )
    assert conv_res.status_code == 201
    conv_id = conv_res.json()["id"]
    with manager.lease() as store:
        append_message(store, nb1["id"], conv_id, "user", "What is MRS?")

    # Archive nb1.
    archived_res = client.patch(
        f"/api/v1/notebooks/{nb1['id']}",
        json={"archived": True},
        headers=WRITE_HEADERS,
    )
    assert archived_res.status_code == 200
    assert archived_res.json()["archived"] is True

    assert [item["id"] for item in client.get("/api/v1/notebooks").json()] == [nb2["id"]]
    assert [item["id"] for item in client.get("/api/v1/notebooks?archived=true").json()] == [
        nb1["id"]
    ]

    # Archived notebook detail stays readable.
    detail_archived = client.get(f"/api/v1/notebooks/{nb1['id']}")
    assert detail_archived.status_code == 200
    assert detail_archived.json()["archived"] is True

    # Nested resources return 404 while archived.
    for method, url, kwargs in (
        ("GET", f"/api/v1/notebooks/{nb1['id']}/notes", {}),
        (
            "POST",
            f"/api/v1/notebooks/{nb1['id']}/notes",
            {"json": {"title": "Blocked"}, "headers": WRITE_HEADERS},
        ),
        ("GET", f"/api/v1/notebooks/{nb1['id']}/notes/{note_id}", {}),
        (
            "PATCH",
            f"/api/v1/notebooks/{nb1['id']}/notes/{note_id}",
            {"json": {"title": "Blocked"}, "headers": WRITE_HEADERS},
        ),
        ("GET", f"/api/v1/notebooks/{nb1['id']}/conversations", {}),
        (
            "POST",
            f"/api/v1/notebooks/{nb1['id']}/conversations",
            {"json": {}, "headers": WRITE_HEADERS},
        ),
        ("GET", f"/api/v1/notebooks/{nb1['id']}/conversations/{conv_id}/messages", {}),
    ):
        resp = client.request(method, url, **kwargs)
        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "not_found"

    with manager.lease() as store:
        with pytest.raises(WorkspaceError) as exc:
            append_message(store, nb1["id"], conv_id, "assistant", "Blocked")
        assert exc.value.status == 404

    # Restore archived notebook.
    restored = client.patch(
        f"/api/v1/notebooks/{nb1['id']}",
        json={"archived": False},
        headers=WRITE_HEADERS,
    )
    assert restored.status_code == 200
    assert restored.json()["archived"] is False

    assert [item["id"] for item in client.get("/api/v1/notebooks?archived=true").json()] == []
    assert nb1["id"] in [item["id"] for item in client.get("/api/v1/notebooks").json()]
    assert client.get(f"/api/v1/notebooks/{nb1['id']}/notes/{note_id}").status_code == 200
    assert (
        len(
            client.get(
                f"/api/v1/notebooks/{nb1['id']}/conversations/{conv_id}/messages"
            ).json()
        )
        == 1
    )


def test_same_timestamp_stable_ordering_across_resources(workspace_client):
    manager, client, _cfg, _data = workspace_client
    same_ts = "2026-11-24T12:00:00.000000Z"

    id_low = "00000000-0000-4000-8000-000000000001"
    id_high = "00000000-0000-4000-8000-000000000002"
    note_low = "10000000-0000-4000-8000-000000000001"
    note_high = "10000000-0000-4000-8000-000000000002"
    conv_low = "20000000-0000-4000-8000-000000000001"
    conv_high = "20000000-0000-4000-8000-000000000002"

    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            for nb_id, title in ((id_high, "B"), (id_low, "A")):
                conn.execute(
                    "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                    "VALUES (?, ?, '', 0, ?, ?)",
                    (nb_id, title, same_ts, same_ts),
                )
            for nid, title in ((note_high, "NB"), (note_low, "NA")):
                conn.execute(
                    "INSERT INTO notes (id, notebook_id, title, markdown, created_at, updated_at) "
                    "VALUES (?, ?, ?, '', ?, ?)",
                    (nid, id_low, title, same_ts, same_ts),
                )
            for cid, title in ((conv_high, "CB"), (conv_low, "CA")):
                conn.execute(
                    "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (cid, id_low, title, same_ts, same_ts),
                )

    assert [item["id"] for item in client.get("/api/v1/notebooks").json()] == [id_low, id_high]
    assert [item["id"] for item in client.get(f"/api/v1/notebooks/{id_low}/notes").json()] == [
        note_low,
        note_high,
    ]
    assert [
        item["id"] for item in client.get(f"/api/v1/notebooks/{id_low}/conversations").json()
    ] == [conv_low, conv_high]


def test_strict_validation_and_write_guards(workspace_client):
    _manager, client, _cfg, _data = workspace_client
    nb = _create_notebook(client, "Validation Course")
    note = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes",
        json={"title": "Note 1", "markdown": "body"},
        headers=WRITE_HEADERS,
    ).json()

    # Missing / bad write headers return 403.
    assert client.post("/api/v1/notebooks", json={"title": "NoHeaders"}).status_code == 403
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb['id']}",
            json={"title": "BadAction"},
            headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "generate"},
        ).status_code
        == 403
    )

    # Notebook input bounds and strictness -> 422.
    invalid_notebook_creates = [
        {},
        {"title": "   "},
        {"title": "x" * 121},
        {"title": 123},
        {"title": "Ok", "description": "d" * 2001},
        {"title": "Ok", "description": None},
        {"title": "Ok", "extra": True},
    ]
    for payload in invalid_notebook_creates:
        res = client.post("/api/v1/notebooks", json=payload, headers=WRITE_HEADERS)
        assert res.status_code == 422, payload
        assert res.json()["detail"]["code"] == "invalid_input"

    # Boundary values succeed.
    boundary_nb = client.post(
        "/api/v1/notebooks",
        json={"title": f"  {'t' * 120}  ", "description": "d" * 2000},
        headers=WRITE_HEADERS,
    )
    assert boundary_nb.status_code == 201
    assert len(boundary_nb.json()["title"]) == 120

    invalid_notebook_patches = [
        {},
        {"title": None},
        {"description": None},
        {"archived": None},
        {"archived": 1},
        {"archived": "true"},
        {"title": "   "},
        {"extra": 1},
    ]
    for payload in invalid_notebook_patches:
        res = client.patch(
            f"/api/v1/notebooks/{nb['id']}", json=payload, headers=WRITE_HEADERS
        )
        assert res.status_code == 422, payload
        assert res.json()["detail"]["code"] == "invalid_input"

    # Invalid UUID path -> 422.
    assert client.get("/api/v1/notebooks/not-a-uuid").status_code == 422
    assert client.get(f"/api/v1/notebooks/{uuid.uuid4()}").status_code == 404

    # Note Markdown UTF-8 512 KiB bound and empty/null PATCH -> 422.
    exact_limit_md = "a" * (512 * 1024)
    ok_note = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes",
        json={"title": "Max Bytes", "markdown": exact_limit_md},
        headers=WRITE_HEADERS,
    )
    assert ok_note.status_code == 201

    # Multi-byte UTF-8 under 524288 chars but over 524288 bytes must fail with 422.
    over_limit_utf8 = "中" * 180000  # 540,000 bytes > 524,288
    too_large_note = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes",
        json={"title": "Too Big", "markdown": over_limit_utf8},
        headers=WRITE_HEADERS,
    )
    assert too_large_note.status_code == 422
    assert too_large_note.json()["detail"]["code"] == "invalid_input"

    for payload in ({}, {"title": None}, {"markdown": None}, {"extra": "x"}):
        res = client.patch(
            f"/api/v1/notebooks/{nb['id']}/notes/{note['id']}",
            json=payload,
            headers=WRITE_HEADERS,
        )
        assert res.status_code == 422, payload
        assert res.json()["detail"]["code"] == "invalid_input"

    # Conversation title validation and invalid query/null JSON body -> 422.
    assert (
        client.get("/api/v1/notebooks?archived=not-a-bool").status_code == 422
    )
    assert (
        client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations",
            content=b"null",
            headers={**WRITE_HEADERS, "Content-Type": "application/json"},
        ).status_code
        == 422
    )
    for payload in ({"title": "   "}, {"title": "c" * 121}, {"title": None}, {"extra": 1}):
        res = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations",
            json=payload,
            headers=WRITE_HEADERS,
        )
        assert res.status_code == 422, payload
        assert res.json()["detail"]["code"] == "invalid_input"


def test_notes_markdown_unchanged_on_reopen_and_course_isolation(workspace_client):
    _manager, client, cfg, data = workspace_client
    nb_a = _create_notebook(client, "Course A")
    nb_b = _create_notebook(client, "Course B")

    raw_markdown = (
        "  # Leading spaces preserved\r\n\r\n"
        "- item 1\n"
        "- $$E = mc^2$$\n\n"
        "```python\nprint('hello')\n```\n"
        "Trailing newline and spaces   \n"
    )
    created = client.post(
        f"/api/v1/notebooks/{nb_a['id']}/notes",
        json={"title": "  Exact Note  ", "markdown": raw_markdown},
        headers=WRITE_HEADERS,
    )
    assert created.status_code == 201
    note = created.json()
    assert note["title"] == "Exact Note"
    assert note["markdown"] == raw_markdown

    # Update title only; markdown stays identical.
    patched = client.patch(
        f"/api/v1/notebooks/{nb_a['id']}/notes/{note['id']}",
        json={"title": "Renamed Note"},
        headers=WRITE_HEADERS,
    )
    assert patched.status_code == 200
    assert patched.json()["markdown"] == raw_markdown

    # Course isolation: notebook B cannot list, read, or patch notebook A's note.
    assert client.get(f"/api/v1/notebooks/{nb_b['id']}/notes").json() == []
    assert (
        client.get(f"/api/v1/notebooks/{nb_b['id']}/notes/{note['id']}").status_code == 404
    )
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb_b['id']}/notes/{note['id']}",
            json={"title": "Cross Hijack"},
            headers=WRITE_HEADERS,
        ).status_code
        == 404
    )

    # Reopen a brand new WorkspaceManager/TestClient against the same persisted disk state.
    reopened_manager = WorkspaceManager(config_root=cfg, data_root=data)
    reopened_client = TestClient(_build_app(reopened_manager), base_url="http://127.0.0.1")
    reopened_note = reopened_client.get(
        f"/api/v1/notebooks/{nb_a['id']}/notes/{note['id']}"
    )
    assert reopened_note.status_code == 200
    assert reopened_note.json()["title"] == "Renamed Note"
    assert reopened_note.json()["markdown"] == raw_markdown


def test_conversations_default_title_append_message_ordering_and_isolation(workspace_client):
    manager, client, cfg, data = workspace_client
    nb_a = _create_notebook(client, "Course A")
    nb_b = _create_notebook(client, "Course B")

    # Omitted body and empty object both use default title "新会话".
    conv1_res = client.post(
        f"/api/v1/notebooks/{nb_a['id']}/conversations", headers=WRITE_HEADERS
    )
    assert conv1_res.status_code == 201
    conv1 = conv1_res.json()
    assert conv1["title"] == "新会话"

    time.sleep(0.002)
    conv2_res = client.post(
        f"/api/v1/notebooks/{nb_a['id']}/conversations",
        json={"title": "  Review Session  "},
        headers=WRITE_HEADERS,
    )
    assert conv2_res.status_code == 201
    conv2 = conv2_res.json()
    assert conv2["title"] == "Review Session"

    convs_before = client.get(f"/api/v1/notebooks/{nb_a['id']}/conversations").json()
    assert [c["id"] for c in convs_before] == [conv2["id"], conv1["id"]]
    assert (
        client.get(
            f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv1['id']}/messages"
        ).json()
        == []
    )

    # Append messages to conv1 -> sequential positions and updates conv1.updated_at.
    time.sleep(0.002)
    with manager.lease() as store:
        m1 = append_message(store, nb_a["id"], conv1["id"], "user", "First question")
        m2 = append_message(store, nb_a["id"], conv1["id"], "assistant", "First answer")

        # Cross-notebook append rejected with 404.
        with pytest.raises(WorkspaceError) as cross_exc:
            append_message(store, nb_b["id"], conv1["id"], "user", "Wrong course")
        assert cross_exc.value.status == 404

        # Invalid role or blank text rejected with 422.
        with pytest.raises(WorkspaceError) as role_exc:
            append_message(store, nb_a["id"], conv1["id"], "system", "Nope")
        assert role_exc.value.status == 422

        with pytest.raises(WorkspaceError) as empty_exc:
            append_message(store, nb_a["id"], conv1["id"], "user", "   ")
        assert empty_exc.value.status == 422

    assert m1["position"] == 1
    assert m1["role"] == "user"
    assert m1["content_json"] == {"text": "First question"}
    assert m1["status"] == "complete"
    assert m2["position"] == 2
    assert m2["role"] == "assistant"

    # conv1 now has a newer updated_at than conv2, so conv1 moves first.
    convs_after = client.get(f"/api/v1/notebooks/{nb_a['id']}/conversations").json()
    assert [c["id"] for c in convs_after] == [conv1["id"], conv2["id"]]
    assert convs_after[0]["updated_at"] > conv1["updated_at"]

    # Concurrent append_message calls produce contiguous unique positions.
    def _append_worker(idx: int) -> dict:
        with manager.lease() as store:
            return append_message(store, nb_a["id"], conv1["id"], "user", f"Concurrent {idx}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_append_worker, range(6)))
    assert sorted(item["position"] for item in results) == [3, 4, 5, 6, 7, 8]

    # Course isolation on GET conversations/messages.
    assert client.get(f"/api/v1/notebooks/{nb_b['id']}/conversations").json() == []
    assert (
        client.get(
            f"/api/v1/notebooks/{nb_b['id']}/conversations/{conv1['id']}/messages"
        ).status_code
        == 404
    )

    # Reopen manager and verify full message history order.
    reopened_manager = WorkspaceManager(config_root=cfg, data_root=data)
    reopened_client = TestClient(_build_app(reopened_manager), base_url="http://127.0.0.1")
    msgs = reopened_client.get(
        f"/api/v1/notebooks/{nb_a['id']}/conversations/{conv1['id']}/messages"
    ).json()
    assert [m["position"] for m in msgs] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert msgs[0]["content_json"] == {"text": "First question"}
    assert msgs[1]["content_json"] == {"text": "First answer"}


def test_note_edit_checks_original_version_after_append(workspace_client):
    _, client, *_ = workspace_client
    nb = _create_notebook(client, "笔记并发")
    path = f"/api/v1/notebooks/{nb['id']}/notes"
    note = client.post(path, headers=WRITE_HEADERS, json={"title": "记录", "markdown": "开始"}).json()
    path += "/" + note["id"]
    version = {"expected_updated_at": note["updated_at"]}
    assert client.patch(path, headers=WRITE_HEADERS, json=version).status_code == 422
    first = client.patch(path, headers=WRITE_HEADERS, json={**version, "markdown": "笔记修订"})
    assert first.status_code == 200
    appended = client.patch(path, headers=WRITE_HEADERS, json={"append_markdown": "追加的回答"})
    assert appended.status_code == 200
    assert appended.json()["markdown"] == "笔记修订\n\n---\n\n追加的回答"
    stale = client.patch(path, headers=WRITE_HEADERS, json={
        "expected_updated_at": first.json()["updated_at"], "title": "旧标题", "markdown": "迟到的保存",
    })
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "note_conflict"
    assert client.get(path).json() == appended.json()
    latest = client.patch(path, headers=WRITE_HEADERS, json={
        "expected_updated_at": appended.json()["updated_at"], "title": "新标题",
    })
    assert latest.status_code == 200
    assert latest.json()["markdown"] == appended.json()["markdown"]
