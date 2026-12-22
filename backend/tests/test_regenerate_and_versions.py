"""Regression & feature tests for in-place answer regeneration, multi-version snapshots, context following, and cloud route permissions."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.cloud.routes import permitted as cloud_route_permitted
from backend.workspace import db
from backend.workspace.common import register_workspace_errors
from backend.workspace.conversations import append_message, router as conversations_router
from backend.workspace.knowledge.answer import validate_answer
from backend.workspace.knowledge.contracts import (
    AnswerDraftV4,
    REGENERATE_STYLE_INSTRUCTIONS,
    RegenerateStyle,
)
from backend.workspace.knowledge.index_store import load_current_chunks
from backend.workspace.knowledge.provider import generate_answer as default_generate_answer
from backend.workspace.knowledge.retrieval import retrieve
from backend.workspace.knowledge.turn_routes import router as turn_router
from backend.workspace.knowledge.turns import TurnService
from backend.workspace.notebooks import router as notebooks_router

WRITE_HEADERS = {"X-ExamNotebook-Action": "workspace", "Origin": "http://127.0.0.1"}


def _parse_sse_events(raw: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event = "message"
    data_lines: list[str] = []
    for line in raw.splitlines():
        if line == "":
            if data_lines:
                events.append((cur_event, json.loads("\n".join(data_lines))))
                cur_event = "message"
                data_lines = []
        elif line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
    if data_lines:
        events.append((cur_event, json.loads("\n".join(data_lines))))
    return events


def _build_app(
    manager: db.WorkspaceManager,
    *,
    generate_fn=default_generate_answer,
    provider_name: str = "offline",
    responses_available: bool = False,
) -> FastAPI:
    app = FastAPI()
    app.state.workspace = manager
    app.state.turn_service = TurnService(
        manager,
        load_current_chunks=load_current_chunks,
        retrieve=retrieve,
        generate_answer=generate_fn,
        validate_answer=validate_answer,
        provider_name=provider_name,  # type: ignore[arg-type]
        responses_available_fn=lambda: responses_available,
    )
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")
    app.include_router(turn_router, prefix="/api/v1")
    return app


def test_migration_37_upgrades_v36_cleanly_and_keeps_legacy_messages_compact(
    tmp_path: Path, monkeypatch
):
    data = tmp_path / "v36_data"
    cfg = tmp_path / "v36_cfg"
    nb_id = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    store = db.WorkspaceStore(data)

    with monkeypatch.context() as old:
        old.setattr(db, "MIGRATIONS", tuple(m for m in db.MIGRATIONS if m[0] <= 36))
        store.initialize()

    with store.transaction(write=True) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 36
        conn.execute(
            "INSERT INTO notebooks (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (nb_id, "旧库概率论", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (conv_id, nb_id, "旧会话", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )
    append_message(store, nb_id, conv_id, "user", "什么是大数定律？")
    append_message(store, nb_id, conv_id, "assistant", "大数定律描述样本均值收敛到期望。")

    # Upgrade to v37 (and verify idempotency)
    store.initialize()
    store.initialize()

    with store.transaction(write=False) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] >= 37
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        at_cols = {r["name"] for r in conn.execute("PRAGMA table_info(answer_turns)").fetchall()}
        assert "active_version_index" in msg_cols
        assert "request_meta_json" in at_cols
        assert (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_versions'"
            ).fetchone()
            is not None
        )

    manager = db.WorkspaceManager(config_root=cfg, data_root=data)
    client = TestClient(_build_app(manager), base_url="http://127.0.0.1")
    msgs = client.get(f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages").json()
    assert len(msgs) == 2
    # Single-version legacy messages omit versions/active_version_index to keep UI & API compact
    assert "versions" not in msgs[1]
    assert "active_version_index" not in msgs[1]


def test_inplace_regenerate_version_snapshots_and_context_follows_active_version(tmp_path: Path):
    recorded_calls: list[dict[str, Any]] = []

    async def fake_generate(
        question: str,
        mode: str,
        evidence: list[Any],
        *,
        recent_context: list[Any] = (),
        regenerate_style: RegenerateStyle | None = None,
        on_text_delta=None,
        **kwargs,
    ):
        recorded_calls.append(
            {
                "question": question,
                "mode": mode,
                "recent_context": [(t.question, t.assistant_text) for t in recent_context],
                "regenerate_style": regenerate_style,
            }
        )
        if regenerate_style == "simpler":
            text = "【直白版本】用抛硬币的例子讲贝叶斯：看到新线索后更新猜测概率。"
        elif regenerate_style == "rigorous":
            text = "【严谨版本】设事件 $A,B$ 满足 $P(B)>0$，则 $P(A|B)=\\frac{P(B|A)P(A)}{P(B)}$。"
        elif regenerate_style == "shorter":
            text = "【简短版本】后验概率 = 似然 × 先验 / 证据。"
        elif regenerate_style == "detailed":
            text = "【详尽版本】完整推导条件概率定义、全概率公式与典型例题。"
        elif regenerate_style == "retry":
            text = "【重试版本】重新整理的贝叶斯定理核心讲解。"
        else:
            text = f"【初版回答】回答「{question}」的初始内容。"
        if on_text_delta is not None:
            on_text_delta(text)
        return AnswerDraftV4(
            raw_text=text,
            suggested_followup="给我出一道同类型的易错变式题",
        )

    manager = db.WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    client = TestClient(
        _build_app(
            manager,
            generate_fn=fake_generate,
            provider_name="responses",
            responses_available=True,
        ),
        base_url="http://127.0.0.1",
    )

    nb = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "概率论"}).json()
    nb2 = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "线性代数"}).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE_HEADERS, json={"title": "贝叶斯"}
    ).json()

    # Turn 1 (original)
    r1 = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "解释贝叶斯定理",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r1.status_code == 200
    ev1 = _parse_sse_events(r1.text)
    completed1 = [d for name, d in ev1 if name == "completed"][0]
    turn1_user, turn1_assistant = completed1["messages"]
    assert "versions" not in turn1_assistant
    assert "【初版回答】" in turn1_assistant["content_json"]["raw_text"]

    # Regenerate Turn 1 in-place with style='simpler'
    regen_run_id = str(uuid.uuid4())
    r_regen = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{turn1_assistant['id']}/regenerate",
        headers=WRITE_HEADERS,
        json={
            "run_id": regen_run_id,
            "style": "simpler",
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r_regen.status_code == 200
    ev_regen = _parse_sse_events(r_regen.text)
    assert any(name == "delta" for name, _ in ev_regen)
    completed_regen = [d for name, d in ev_regen if name == "completed"][0]
    u_after, a_after = completed_regen["messages"]
    assert u_after["id"] == turn1_user["id"]
    assert a_after["id"] == turn1_assistant["id"]
    assert a_after["active_version_index"] == 1
    assert len(a_after["versions"]) == 2
    assert a_after["versions"][0]["style"] == "original"
    assert a_after["versions"][1]["style"] == "simpler"
    assert "【直白版本】" in a_after["content_json"]["raw_text"]

    # Idempotent replay with same regen_run_id does not add a 3rd version
    r_replay = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{turn1_assistant['id']}/regenerate",
        headers=WRITE_HEADERS,
        json={
            "run_id": regen_run_id,
            "style": "simpler",
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r_replay.status_code == 200
    msgs_after_replay = client.get(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages"
    ).json()
    assert len(msgs_after_replay) == 2
    assert len(msgs_after_replay[1]["versions"]) == 2

    # Verify Turn 2 sees the active version (v1: 【直白版本】) in recent_context!
    r2 = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "再举一个医学检测例子",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r2.status_code == 200
    assert len(recorded_calls[-1]["recent_context"]) == 1
    assert "【直白版本】" in recorded_calls[-1]["recent_context"][0][1]

    # Switch Turn 1 back to version 0 (original) via PATCH active-version
    sw0 = client.patch(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{turn1_assistant['id']}/active-version",
        headers=WRITE_HEADERS,
        json={"version_index": 0},
    )
    assert sw0.status_code == 200
    sw0_body = sw0.json()
    assert sw0_body["active_version_index"] == 0
    assert "【初版回答】" in sw0_body["content_json"]["raw_text"]

    # Cross-notebook & invalid version index & user message must be rejected
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb2['id']}/conversations/{conv['id']}/messages/{turn1_assistant['id']}/active-version",
            headers=WRITE_HEADERS,
            json={"version_index": 0},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{turn1_assistant['id']}/active-version",
            headers=WRITE_HEADERS,
            json={"version_index": 9},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{turn1_user['id']}/active-version",
            headers=WRITE_HEADERS,
            json={"version_index": 0},
        ).status_code
        == 422
    )

    # Regenerate Turn 1 AGAIN (earlier turn while Turn 2 exists) with style='rigorous':
    # must only see context BEFORE Turn 1 (i.e. empty), and must not touch Turn 2!
    r_regen_earlier = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{turn1_assistant['id']}/regenerate",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "style": "rigorous",
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r_regen_earlier.status_code == 200
    assert recorded_calls[-1]["recent_context"] == []
    assert recorded_calls[-1]["regenerate_style"] == "rigorous"

    all_msgs = client.get(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages"
    ).json()
    assert len(all_msgs) == 4  # Turn 1 (2 msgs) + Turn 2 (2 msgs) intact!
    assert all_msgs[1]["active_version_index"] == 2
    assert len(all_msgs[1]["versions"]) == 3
    assert [v["style"] for v in all_msgs[1]["versions"]] == ["original", "simpler", "rigorous"]
    assert "【严谨版本】" in all_msgs[1]["content_json"]["raw_text"]

    # Turn 3 should now see Turn 1's active version (【严谨版本】) + Turn 2 in recent_context!
    r3 = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "总结以上两点",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r3.status_code == 200
    ctx_turn3 = recorded_calls[-1]["recent_context"]
    assert len(ctx_turn3) == 2
    assert "【严谨版本】" in ctx_turn3[0][1]


def test_all_five_regenerate_styles_have_instructions_and_cloud_routes_permitted():
    expected_styles = {"retry", "shorter", "detailed", "simpler", "rigorous"}
    assert set(REGENERATE_STYLE_INSTRUCTIONS.keys()) == expected_styles
    for style in expected_styles:
        assert len(REGENERATE_STYLE_INSTRUCTIONS[style]) > 20

    nb = str(uuid.uuid4())
    conv = str(uuid.uuid4())
    msg = str(uuid.uuid4())
    regen_path = f"/api/v1/notebooks/{nb}/conversations/{conv}/messages/{msg}/regenerate"
    switch_path = f"/api/v1/notebooks/{nb}/conversations/{conv}/messages/{msg}/active-version"

    # Both personal direct sync and standard cloud sessions allow regenerate & active-version
    assert cloud_route_permitted("POST", regen_path, personal=True) is True
    assert cloud_route_permitted("POST", regen_path, personal=False) is True
    assert cloud_route_permitted("PATCH", switch_path, personal=True) is True
    assert cloud_route_permitted("PATCH", switch_path, personal=False) is True

    # Disallowed verbs remain blocked
    assert cloud_route_permitted("GET", regen_path, personal=True) is False
    assert cloud_route_permitted("DELETE", switch_path, personal=True) is False
    assert cloud_route_permitted("POST", switch_path, personal=False) is False


def test_regenerate_reuses_original_attachments_and_respects_strict_cloud_policy(
    tmp_path: Path, monkeypatch
):
    from backend.cloud import policy as cloud_policy
    from backend.workspace.knowledge.chat_attachments import (
        prepare_chat_attachment,
        store_chat_attachments,
    )

    seen_questions: list[str] = []

    async def fake_generate(question: str, mode: str, evidence: list[Any], **kwargs):
        seen_questions.append(question)
        return AnswerDraftV4(raw_text=f"收到问题长度={len(question)}")

    manager = db.WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    client = TestClient(
        _build_app(
            manager,
            generate_fn=fake_generate,
            provider_name="responses",
            responses_available=True,
        ),
        base_url="http://127.0.0.1",
    )
    nb = client.post("/api/v1/notebooks", headers=WRITE_HEADERS, json={"title": "微积分"}).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE_HEADERS, json={"title": "附件测试"}
    ).json()

    att_id = str(uuid.uuid4())
    with manager.lease() as store:
        meta = prepare_chat_attachment(
            nb["id"],
            attachment_id=att_id,
            filename="homework.txt",
            content_type="text/plain",
            raw_bytes="已知 f(x) = x^3 - 3x，求极值。".encode("utf-8"),
        )
        store_chat_attachments(store, nb["id"], conv["id"], [meta])

    r1 = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我解附件里的题",
            "mode": "free",
            "selected_source_ids": [],
            "attachment_ids": [att_id],
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r1.status_code == 200
    ev1 = _parse_sse_events(r1.text)
    assistant_msg = [d for name, d in ev1 if name == "completed"][0]["messages"][1]
    assert "f(x) = x^3 - 3x" in seen_questions[-1]

    # Regenerate without passing attachment_ids — backend must automatically reuse bound attachment!
    r2 = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{assistant_msg['id']}/regenerate",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "style": "detailed",
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r2.status_code == 200
    assert "f(x) = x^3 - 3x" in seen_questions[-1]

    # Strict cloud policy must still block local Codex subscription ('responses') on regenerate
    monkeypatch.setattr(cloud_policy, "CLOUD", True)
    monkeypatch.setattr(cloud_policy, "PERSONAL", False)
    monkeypatch.setattr(cloud_policy, "enabled", lambda: {"enabled": True, "allow_web_search": False})
    r_blocked = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages/{assistant_msg['id']}/regenerate",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "style": "shorter",
            "provider": "responses",
            "response_format": "v4",
        },
    )
    assert r_blocked.status_code == 403

