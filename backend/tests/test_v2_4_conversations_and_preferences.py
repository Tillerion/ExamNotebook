"""Phase C Task 5 regression & TDD tests: Migration 23, primary/pin/branch/delete, ui_state_json, and preference migration."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.workspace import db
from backend.workspace.common import register_workspace_errors
from backend.workspace.conversations import append_message, resolve_primary_conversation_id
from backend.workspace.conversations import router as conversations_router
from backend.workspace.notebooks import router as notebooks_router
from backend.workspace.preferences import router as preferences_router

WRITE_HEADERS = {"X-ExamNotebook-Action": "workspace", "Origin": "http://127.0.0.1"}


def _build_app(manager: db.WorkspaceManager) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")
    app.include_router(preferences_router, prefix="/api/v1")
    return app


def test_migration_23_from_v22_backfills_preferences_and_new_columns(tmp_path: Path, monkeypatch):
    data = tmp_path / "v22_data"
    cfg = tmp_path / "v22_cfg"
    nb_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    msg_id = str(uuid.uuid4())
    store = db.WorkspaceStore(data)
    with monkeypatch.context() as old:
        old.setattr(db, "MIGRATIONS", db.MIGRATIONS[:22])
        store.initialize()

    with store.transaction(write=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 22
        conn.execute(
            "INSERT INTO notebooks (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (nb_id, "旧库高数", "2026-11-20T00:00:00Z", "2026-11-20T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (conv_id, nb_id, "旧会话", "2026-11-20T00:00:00Z", "2026-11-20T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
            "VALUES (?, ?, 1, 'user', ?, ?, 'complete')",
            (msg_id, conv_id, json.dumps({"text": "旧问题"}), "2026-11-20T00:00:00Z"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO workspace_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
            (
                "learning_profile_v1",
                json.dumps(
                    {
                        "teaching_style": "cram",
                        "answer_structure": "bullet_notes",
                        "calc_depth": "key_equations",
                        "pitfall_reminders": "proactive",
                        "visual_preference": "text_first",
                        "interactive_preference": "off",
                        "flashcards_preference": "manual",
                        "quiz_preference": "manual",
                        "custom_instruction": "旧指令保留",
                    }
                ),
                "2026-11-20T00:00:00Z",
            ),
        )
        conn.execute(
            "INSERT INTO notebook_learning_overrides (notebook_id, override_json, updated_at) VALUES (?, ?, ?)",
            (
                nb_id,
                json.dumps(
                    {
                        "enabled": True,
                        "teaching_style": "socratic",
                        "pitfall_reminders": "off",
                        "interactive_preference": "proactive",
                        "course_instruction": "本课旧微调保留",
                    }
                ),
                "2026-11-20T00:00:00Z",
            ),
        )

    # Upgrade to v23 + idempotent re-run
    store.initialize()
    store.initialize()

    with store.transaction(write=False) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 23
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        conv_cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        outline_cols = {r["name"] for r in conn.execute("PRAGMA table_info(source_outlines)").fetchall()}
        assert {"is_primary", "pinned", "parent_conversation_id", "branched_from_message_id"}.issubset(conv_cols)
        assert "ui_state_json" in msg_cols
        assert {"toc_source", "node_count"}.issubset(outline_cols)

        row_global = conn.execute(
            "SELECT value_json FROM workspace_settings WHERE key = 'learning_profile_v1'"
        ).fetchone()
        migrated_global = json.loads(row_global["value_json"])
        assert migrated_global["guidance_mode"] == "direct"
        assert migrated_global["boundary_remind"] == "proactive"
        assert migrated_global["ui_preference"] == "text_first"
        assert migrated_global["custom_instruction"] == "旧指令保留"

        row_ov = conn.execute(
            "SELECT override_json FROM notebook_learning_overrides WHERE notebook_id = ?",
            (nb_id,),
        ).fetchone()
        migrated_ov = json.loads(row_ov["override_json"])
        assert migrated_ov["guidance_mode"] == "socratic"
        assert migrated_ov["boundary_remind"] == "off"
        assert migrated_ov["ui_preference"] == "proactive"
        assert migrated_ov["course_instruction"] == "本课旧微调保留"

    manager = db.WorkspaceManager(config_root=cfg, data_root=data)
    client = TestClient(_build_app(manager), base_url="http://127.0.0.1")
    nb_res = client.get(f"/api/v1/notebooks/{nb_id}/learning-settings")
    assert nb_res.status_code == 200
    nb_settings = nb_res.json()
    assert nb_settings["effective"]["guidance_mode"] == "socratic"
    assert nb_settings["effective"]["boundary_remind"] == "off"
    assert nb_settings["effective"]["ui_preference"] == "proactive"

    # Primary conversation gracefully falls back on upgraded legacy notebook without explicit primary flag
    with manager.lease() as s:
        with s.transaction(write=False) as c:
            assert resolve_primary_conversation_id(c, nb_id) == conv_id


def test_primary_pin_branch_delete_pagination_and_ui_state_isolation(tmp_path: Path):
    manager = db.WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    client = TestClient(_build_app(manager), base_url="http://127.0.0.1")

    nb1 = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "数据库原理"}).json()
    nb2 = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "离散数学"}).json()

    c1 = client.post(
        f"/api/v1/notebooks/{nb1['id']}/conversations", headers=WRITE_HEADERS, json={"title": "会话一"}
    ).json()
    c2 = client.post(
        f"/api/v1/notebooks/{nb1['id']}/conversations", headers=WRITE_HEADERS, json={"title": "会话二"}
    ).json()
    c_other = client.post(
        f"/api/v1/notebooks/{nb2['id']}/conversations", headers=WRITE_HEADERS, json={"title": "离散会话"}
    ).json()

    # 1. Single primary switch atomically clears sibling primary flag and enforces course isolation
    res_p1 = client.post(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}/set-primary",
        headers=WRITE_HEADERS,
    )
    assert res_p1.status_code == 200 and res_p1.json()["is_primary"] is True

    res_p2 = client.post(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c2['id']}/set-primary",
        headers=WRITE_HEADERS,
    )
    assert res_p2.status_code == 200 and res_p2.json()["is_primary"] is True

    assert (
        client.post(
            f"/api/v1/notebooks/{nb2['id']}/conversations/{c1['id']}/set-primary",
            headers=WRITE_HEADERS,
        ).status_code
        == 404
    )

    listed_nb1 = client.get(f"/api/v1/notebooks/{nb1['id']}/conversations").json()
    assert [item["id"] for item in listed_nb1][:1] == [c2["id"]]
    assert sum(1 for item in listed_nb1 if item["is_primary"]) == 1

    # 2. Pin toggle + sort order
    pin_res = client.patch(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}",
        headers=WRITE_HEADERS,
        json={"pinned": True},
    )
    assert pin_res.status_code == 200 and pin_res.json()["pinned"] is True

    # 3. Populate messages, persist ui_state_json, test pagination & cross-course 404
    with manager.lease() as store:
        m1 = append_message(store, nb1["id"], c1["id"], "user", "什么是 B+ 树？")
        m2 = append_message(store, nb1["id"], c1["id"], "assistant", "B+ 树是多路平衡查找树。")
        m3 = append_message(store, nb1["id"], c1["id"], "user", "它和 B 树区别？")
        m4 = append_message(store, nb1["id"], c1["id"], "assistant", "所有数据记录均在叶子节点。")
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO conversation_question_images (message_id, position, mime, content) VALUES (?, 1, 'image/png', ?)",
                (m1["id"], b"fake-png-bytes"),
            )

    ui_patch = client.patch(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}/messages/{m2['id']}/ui-state",
        headers=WRITE_HEADERS,
        json={"ui_state": {"/scaf/revealedCount": 2, "/quiz/answered": True}},
    )
    assert ui_patch.status_code == 200
    assert ui_patch.json()["ui_state_json"] == {"/scaf/revealedCount": 2, "/quiz/answered": True}

    assert (
        client.patch(
            f"/api/v1/notebooks/{nb2['id']}/conversations/{c1['id']}/messages/{m2['id']}/ui-state",
            headers=WRITE_HEADERS,
            json={"ui_state": {"/x": 1}},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}/messages/{m2['id']}/ui-state",
            headers=WRITE_HEADERS,
            json={"ui_state": {"/huge": "x" * 70_000}},
        ).status_code
        == 422
    )

    page_latest = client.get(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}/messages?limit=2"
    ).json()
    assert [m["position"] for m in page_latest] == [3, 4]
    page_older = client.get(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}/messages?limit=2&before_position=3"
    ).json()
    assert [m["position"] for m in page_older] == [1, 2]
    assert page_older[1]["ui_state_json"] == {"/scaf/revealedCount": 2, "/quiz/answered": True}

    # 4. Branch at m2 -> copies only position <= 2 + cloned question image + deep isolation
    branch_res = client.post(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}/branch",
        headers=WRITE_HEADERS,
        json={"message_id": m2["id"]},
    )
    assert branch_res.status_code == 201
    branch = branch_res.json()
    assert branch["parent_conversation_id"] == c1["id"]
    assert branch["branched_from_message_id"] == m2["id"]
    assert branch["is_primary"] is False
    assert branch["message_count"] == 2

    branch_msgs = client.get(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{branch['id']}/messages"
    ).json()
    assert [m["position"] for m in branch_msgs] == [1, 2]
    assert branch_msgs[0]["id"] != m1["id"]
    assert branch_msgs[1]["id"] != m2["id"]
    assert branch_msgs[1]["ui_state_json"] == {"/scaf/revealedCount": 2, "/quiz/answered": True}

    # Cloned question image works independently on branch
    img_res = client.get(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{branch['id']}/messages/{branch_msgs[0]['id']}/question-images/1"
    )
    assert img_res.status_code == 200 and img_res.content == b"fake-png-bytes"

    # Mutating ui_state on branch does not mutate parent
    client.patch(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{branch['id']}/messages/{branch_msgs[1]['id']}/ui-state",
        headers=WRITE_HEADERS,
        json={"ui_state": {"/scaf/revealedCount": 99}},
    )
    parent_msgs = client.get(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}/messages"
    ).json()
    assert parent_msgs[1]["ui_state_json"]["/scaf/revealedCount"] == 2

    # 5. Cross-notebook branch & delete must return 404
    assert (
        client.post(
            f"/api/v1/notebooks/{nb2['id']}/conversations/{c1['id']}/branch",
            headers=WRITE_HEADERS,
            json={"message_id": m2["id"]},
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/v1/notebooks/{nb2['id']}/conversations/{c1['id']}",
            headers=WRITE_HEADERS,
        ).status_code
        == 404
    )

    # 6. Deleting parent conversation preserves independent branch conversation + its messages; deleting primary also safe
    del_parent = client.delete(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c1['id']}",
        headers=WRITE_HEADERS,
    )
    assert del_parent.status_code == 200
    assert (
        client.get(
            f"/api/v1/notebooks/{nb1['id']}/conversations/{branch['id']}/messages"
        ).status_code
        == 200
    )

    del_primary = client.delete(
        f"/api/v1/notebooks/{nb1['id']}/conversations/{c2['id']}",
        headers=WRITE_HEADERS,
    )
    assert del_primary.status_code == 200
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert resolve_primary_conversation_id(conn, nb1["id"]) == branch["id"]
            assert resolve_primary_conversation_id(conn, nb2["id"]) == c_other["id"]
