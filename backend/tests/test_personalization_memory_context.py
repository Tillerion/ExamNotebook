"""Tests for learning personalization (global + per-course), context tiers, auto-compact, and course memory."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import app as fastapi_app
from backend.workspace.db import WorkspaceStore
from backend.workspace.knowledge.context import (
    compact_conversation_context,
    compute_scope_signature,
    maybe_auto_compact_context,
)
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge.embeddings import DISABLE_EMBEDDINGS_ENV
from backend.workspace.knowledge.turns import (
    _load_scoped_context_from_conn,
    compute_request_hash,
)
from backend.workspace.preferences import EffectiveLearningProfile

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1:8146",
    "X-ExamNotebook-Action": "workspace",
}


@pytest.mark.parametrize(("rounds", "question_chars", "last_chars"), [(10, 720, 2000), (16, 30, 20)])
def test_auto_compaction_boundary_and_scope(tmp_path, rounds, question_chars, last_chars):
    store = WorkspaceStore(tmp_path / "context")
    store.initialize()
    with store.transaction(write=True) as conn:
        conn.execute("INSERT INTO notebooks (id,title,created_at,updated_at) VALUES ('n','N','t','t')")
        conn.execute(
            "INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) "
            "VALUES ('c','n','C','t','t')"
        )
        for i in range(rounds):
            mode = "mixed" if i == 0 else "free"
            q = ("OLD_SCOPE" if i == 0 else "CURRENT_SCOPE").ljust(question_chars, "问")
            answer = {
                "schema_version": 2, "mode": mode, "provider": "responses", "citations": [],
                "parts": [{"origin": "general", "markdown": "答" * last_chars, "citation_ids": []}],
            }
            for id_, position, role, content in (
                (f"u{i}", i * 2 + 1, "user", {"text": q}),
                (f"a{i}", i * 2 + 2, "assistant", answer),
            ):
                conn.execute(
                    "INSERT INTO messages (id,conversation_id,position,role,content_json,created_at,status) "
                    "VALUES (?,'c',?,?,?,'t','complete')",
                    (id_, position, role, json.dumps(content)),
                )
            conn.execute(
                "INSERT INTO answer_turns (conversation_id,run_id,request_hash,user_message_id,assistant_message_id) VALUES ('c',?,?,?,?)",
                (f"r{i}", compute_request_hash(q, mode, [], provider="responses"), f"u{i}", f"a{i}"),
            )
        scope = dict(
            notebook_id="n", conversation_id="c", mode="free", provider="responses",
            sorted_source_ids=[], expected_source_versions={},
        )
        def positions():
            found: set[int] = set()
            _load_scoped_context_from_conn(conn, **scope, scoped_positions=found)
            return found

        auto_compact = dict(
            notebook_id="n", conversation_id="c",
            scope_hash=compute_scope_signature(mode="free", provider="responses", sorted_source_ids=[]),
            get_scoped_positions=positions,
        )
        if rounds == 10:
            answer["parts"][0]["markdown"] = "答" * (last_chars - 1)
            conn.execute("UPDATE messages SET content_json=? WHERE id='a9'", (json.dumps(answer),))
            assert maybe_auto_compact_context(conn, **auto_compact) is None
            answer["parts"][0]["markdown"] += "答"
            conn.execute("UPDATE messages SET content_json=? WHERE id='a9'", (json.dumps(answer),))
        assert maybe_auto_compact_context(
            conn, **auto_compact, profile=EffectiveLearningProfile(auto_compact_enabled=False),
        ) is None
        checkpoint = maybe_auto_compact_context(conn, **auto_compact)
        assert checkpoint is not None
        assert checkpoint.context.active_turns == 2
        assert checkpoint.context.total_turns == rounds
        assert "CURRENT_SCOPE" in checkpoint.compaction.summary_text
        assert "OLD_SCOPE" not in checkpoint.compaction.summary_text
        assert len(_load_scoped_context_from_conn(conn, **scope)) == 3
        assert _load_scoped_context_from_conn(conn, **(scope | {"mode": "mixed"})) == []
        assert maybe_auto_compact_context(conn, **auto_compact) is None


def test_v4_context_and_manual_summary_are_bound_to_recipient_and_source_version(tmp_path):
    store = WorkspaceStore(tmp_path / "context")
    store.initialize()
    scope = dict(
        notebook_id="n", conversation_id="c", mode="mixed", provider="hub",
        sorted_source_ids=["s"], expected_source_versions={"s": 2}, recipient="current",
    )

    def add_turn(conn, i, label, *, recipient="current", truncated=False, marked=True):
        answer = {
            "schema_version": 4, "mode": "mixed", "provider": "hub", "citations": [],
            "parts": [{"id": "p1", "kind": "markdown", "content": label}], "raw_text": label, "truncated": truncated,
        }
        if marked:
            answer["context_scope_hash"] = compute_scope_signature(
                mode="mixed", provider="hub", sorted_source_ids=["s"],
                source_versions={"s": 2}, recipient=recipient,
            )
        for key, position, role, content in (
            (f"u{i}", 2 * i - 1, "user", {"text": f"question{i}"}),
            (f"a{i}", 2 * i, "assistant", answer),
        ):
            conn.execute(
                "INSERT INTO messages (id,conversation_id,position,role,content_json,created_at,status) "
                "VALUES (?,'c',?,?,?,'t','complete')",
                (key, position, role, json.dumps(content)),
            )
        conn.execute(
            "INSERT INTO answer_turns (conversation_id,run_id,request_hash,user_message_id,assistant_message_id) VALUES ('c',?,?,?,?)",
            (f"r{i}", compute_request_hash(f"question{i}", "mixed", ["s"], provider="hub"), f"u{i}", f"a{i}"),
        )

    with store.transaction(write=True) as conn:
        conn.execute("INSERT INTO notebooks (id,title,created_at,updated_at) VALUES ('n','N','t','t')")
        conn.execute("INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES ('c','n','C','t','t')")
        add_turn(conn, 1, "other course material", recipient="previous")
        add_turn(conn, 2, "current answer")
        add_turn(conn, 3, "latest answer")
        assert [t.assistant_text for t in _load_scoped_context_from_conn(conn, **scope)] == [
            "current answer", "latest answer",
        ]
        checkpoint = compact_conversation_context(conn, notebook_id="n", conversation_id="c")
        assert "current answer" in checkpoint.compaction.summary_text
        assert "other course material" not in checkpoint.compaction.summary_text

    with store.transaction(write=True) as conn:
        summary, last = _load_scoped_context_from_conn(conn, **scope)
        assert summary.is_compaction and "current answer" in summary.assistant_text
        assert last.assistant_text == "latest answer"
        for change in ({"recipient": "previous"}, {"expected_source_versions": {"s": 3}},
                       {"sorted_source_ids": []}, {"visual_review": True}, {"mode": "free"}):
            assert _load_scoped_context_from_conn(conn, **(scope | change)) == []
        add_turn(conn, 4, "unmarked", marked=False)
        assert _load_scoped_context_from_conn(conn, **scope) == []
        add_turn(conn, 5, "interrupted", truncated=True)
        assert _load_scoped_context_from_conn(conn, **scope) == []


def _sse_completed(payload: dict) -> bytes:
    output_text = json.dumps(payload, ensure_ascii=False)
    obj = {
        "type": "response.completed",
        "response": {
            "id": "resp_pref_test",
            "status": "completed",
            "model": "gpt-5-mini-visible",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": output_text}],
                }
            ],
            "usage": {"input_tokens": 500, "output_tokens": 90},
        },
    }
    return f"event: response.completed\ndata: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")


def test_global_and_per_course_personalization_context_tiers_and_course_memory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv(knowledge_provider.WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(DISABLE_EMBEDDINGS_ENV, "1")

    recorded_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"models": [{"slug": "gpt-5-mini-visible", "visibility": "list"}]},
            )
        body = json.loads(request.content.decode("utf-8"))
        recorded_bodies.append(body)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_completed(
                {
                    "parts": [
                        {
                            "origin": "general",
                            "markdown": "税收归宿取决于需求与供给价格弹性的相对大小：弹性更小的一方承担更重的实际税负。",
                            "citation_ids": [],
                        }
                    ]
                }
            ),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        httpx.MockTransport(handler),
    )
    monkeypatch.setattr(
        knowledge_provider.subscription,
        "grant",
        lambda: {"access_token": "tok_pref", "account_id": "acct_1", "expires_at": 9_999_999_999},
    )

    with TestClient(fastapi_app, base_url="http://127.0.0.1:8146") as client:
        nb_econ = client.post(
            "/api/v1/notebooks",
            headers=WRITE_HEADERS,
            json={"title": "微观经济学"},
        ).json()
        nb_other = client.post(
            "/api/v1/notebooks",
            headers=WRITE_HEADERS,
            json={"title": "数据结构"},
        ).json()

        # 1) Global settings default -> balanced (32,000 chars, 16 turns)
        g0 = client.get("/api/v1/settings/learning").json()
        assert g0["context_tier"] == "balanced"
        assert g0["auto_compact_enabled"] is True

        # Update global settings -> aggressive tier + custom global instruction
        g1 = client.put(
            "/api/v1/settings/learning",
            headers=WRITE_HEADERS,
            json={
                **g0,
                "teaching_style": "cram",
                "answer_structure": "derivation_first",
                "context_tier": "aggressive",
                "custom_instruction": "我是经管大二学生，请标出得分点。",
            },
        ).json()
        assert g1["context_tier"] == "aggressive"

        # 2) Per-course override on nb_econ -> extreme tier + feynman style + course instruction
        ov = client.put(
            f"/api/v1/notebooks/{nb_econ['id']}/learning-settings",
            headers=WRITE_HEADERS,
            json={
                "enabled": True,
                "teaching_style": "feynman",
                "answer_structure": None,
                "calc_depth": "step_by_step",
                "pitfall_reminders": None,
                "math_style": None,
                "visual_preference": None,
                "layout_density": None,
                "closing_followup": None,
                "context_tier": "extreme",
                "auto_compact_enabled": True,
                "memory_enabled": True,
                "course_instruction": "微观经济学请沿用高鸿业教材符号。",
            },
        ).json()
        assert ov["effective"]["using_course_override"] is True
        assert ov["effective"]["teaching_style"] == "feynman"
        assert ov["effective"]["answer_structure"] == "derivation_first"  # inherited from global!
        assert ov["effective"]["context_tier"] == "extreme"
        assert ov["effective"]["course_instruction"] == "微观经济学请沿用高鸿业教材符号。"

        # Check nb_other still inherits global aggressive tier (64,000 chars)
        conv_econ_1 = client.post(
            f"/api/v1/notebooks/{nb_econ['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "会话一"},
        ).json()
        conv_other = client.post(
            f"/api/v1/notebooks/{nb_other['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "算法会话"},
        ).json()

        ctx_econ = client.get(
            f"/api/v1/notebooks/{nb_econ['id']}/conversations/{conv_econ_1['id']}/context"
        ).json()
        ctx_other = client.get(
            f"/api/v1/notebooks/{nb_other['id']}/conversations/{conv_other['id']}/context"
        ).json()
        assert ctx_econ["context_budget_chars"] == 128_000
        assert ctx_econ["context_tier"] == "extreme"
        assert ctx_other["context_budget_chars"] == 64_000
        assert ctx_other["context_tier"] == "aggressive"

        # 3) Run Turn 1 in conv_econ_1 -> verifies instructions & records course memory
        r1 = client.post(
            f"/api/v1/notebooks/{nb_econ['id']}/conversations/{conv_econ_1['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "税收归宿和供需弹性是什么关系？",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "responses",
            },
        )
        assert r1.status_code == 200
        instr1 = recorded_bodies[-1]["instructions"]
        assert "Feynman explainer" not in instr1
        assert "我是经管大二学生，请标出得分点。" in instr1
        assert "高鸿业教材符号" in instr1
        inbound_preferences = json.dumps(recorded_bodies[-1]["input"], ensure_ascii=False)
        assert "高鸿业教材符号" not in inbound_preferences
        assert "我是经管大二学生，请标出得分点。" not in inbound_preferences

        # Wait briefly for async background memory recording
        memories = []
        for _ in range(30):
            memories = client.get(f"/api/v1/notebooks/{nb_econ['id']}/memories").json()
            if memories:
                break
            time.sleep(0.05)
        assert len(memories) == 1
        assert "税收归宿" in memories[0]["question"]
        # Course isolation: nb_other has 0 memories!
        assert client.get(f"/api/v1/notebooks/{nb_other['id']}/memories").json() == []
        cross_course = client.post(
            f"/api/v1/notebooks/{nb_other['id']}/conversations/{conv_other['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "税收归宿和供需弹性是什么关系？",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "responses",
            },
        )
        assert cross_course.status_code == 200
        assert "本课程过往学习记忆" not in json.dumps(recorded_bodies[-1]["input"], ensure_ascii=False)

        # 4) Open a NEW conversation in nb_econ and ask a related question -> cross-conversation memory injected!
        conv_econ_2 = client.post(
            f"/api/v1/notebooks/{nb_econ['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "会话二"},
        ).json()
        r2 = client.post(
            f"/api/v1/notebooks/{nb_econ['id']}/conversations/{conv_econ_2['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "再讲一下税收归宿与供需弹性的计算逻辑",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "responses",
            },
        )
        assert r2.status_code == 200
        outbound2 = json.dumps(recorded_bodies[-1]["input"], ensure_ascii=False)
        assert "本课程过往学习记忆" in outbound2
        assert "税收归宿" in outbound2

        # Wait briefly for Turn 2 async background memory recording before clearing all memories
        for _ in range(30):
            if len(client.get(f"/api/v1/notebooks/{nb_econ['id']}/memories").json()) >= 2:
                break
            time.sleep(0.05)

        # 5) Delete & reset override work cleanly
        del_res = client.delete(
            f"/api/v1/notebooks/{nb_econ['id']}/memories",
            headers=WRITE_HEADERS,
        ).json()
        assert del_res["deleted_count"] >= 1
        assert client.get(f"/api/v1/notebooks/{nb_econ['id']}/memories").json() == []

        reset_res = client.delete(
            f"/api/v1/notebooks/{nb_econ['id']}/learning-settings",
            headers=WRITE_HEADERS,
        ).json()
        assert reset_res["effective"]["using_course_override"] is False
        assert reset_res["effective"]["context_tier"] == "aggressive"

        # Check both channel directions on the wire, with cross-chat recall cleared.
        from backend.workspace.providers import adapters as hub_adapters

        hub = client.post("/api/v1/providers", headers=WRITE_HEADERS, json={
            "name": "跨通道测试", "preset_id": "deepseek", "api_key": "fixture",
            "models": [{"id": "deepseek-flash", "display_name": "Flash", "enabled": True}],
        })
        assert hub.is_success
        hub_bodies = []

        def hub_response(request):
            hub_bodies.append(json.loads(request.content))
            frame = {"choices": [{"index": 0, "delta": {"content": "hub-example-197"}}]}
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode())

        monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(hub_response))
        path = f"/api/v1/notebooks/{nb_econ['id']}/conversations/{conv_econ_2['id']}/turns"
        for platform in ["hub", "responses"]:
            data = {"run_id": str(uuid.uuid4()), "question": f"continue-{platform}", "mode": "free",
                    "selected_source_ids": [], "provider": platform}
            if platform == "hub":
                data.update(provider_id=hub.json()["id"], model="deepseek-flash", response_format="v4")
            result = client.post(path, headers=WRITE_HEADERS, json=data)
            assert "event: completed" in result.text, result.text
        assert "再讲一下税收归宿" in json.dumps(hub_bodies[-1]["messages"], ensure_ascii=False)
        assert "hub-example-197" in json.dumps(recorded_bodies[-1]["input"])
