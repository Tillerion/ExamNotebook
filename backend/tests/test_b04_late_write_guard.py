"""B04 regression tests: logout/account switch/re-login between final check and DB write must block late writes."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import subscription
from backend.app import app
from backend.workspace.common import WorkspaceError
from backend.workspace.forge import flashcard_service
from backend.workspace.forge.models import FlashcardGenerateRequest

_CATALOG = {
    "models": [
        {
            "slug": "synth-sub",
            "display_name": "Synth Sub",
            "visibility": "list",
            "supported_reasoning_levels": ["low", "medium", "high"],
            "default_reasoning_level": "medium",
            "supports_structured_outputs": True,
        }
    ]
}


def _acc(sub: str, gen: str, token: str, *, expires_in: float = 3600.0) -> dict[str, Any]:
    return {
        "sub": sub,
        "client_id": "client-b04",
        "login_generation": gen,
        "access_token": token,
        "refresh_token": f"ref-{token}",
        "expires_at": time.time() + expires_in,
        "scope": "resource.invoke chatgpt.tokens.use.direct",
    }


def _completed_sse(text: str, model: str = "synth-sub") -> bytes:
    ev = {
        "type": "response.completed",
        "response": {
            "id": "resp-b04",
            "model": model,
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text}],
                }
            ],
            "usage": {"input_tokens": 10, "output_tokens": 12},
        },
    }
    return f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")


@pytest.mark.parametrize("mutation", ["logout", "switch_account", "same_account_relogin", "rotate_same_gen"])
def test_b04_stream_close_window_rechecks_login_generation(monkeypatch, mutation):
    """Exact handover.json window: mutation during async stream aclose() AFTER response.completed."""
    state: dict[str, Any] = {"account": _acc("alice", "gen-1", "tok-1")}
    monkeypatch.setattr(subscription, "grant", lambda: state["account"])
    monkeypatch.setattr(subscription, "_profile", lambda: state["account"])

    def mutate() -> None:
        if mutation == "logout":
            state["account"] = None
        elif mutation == "switch_account":
            state["account"] = _acc("bob", "gen-2", "tok-bob")
        elif mutation == "same_account_relogin":
            state["account"] = _acc("alice", "gen-2", "tok-alice-newgen")
        elif mutation == "rotate_same_gen":
            state["account"] = _acc("alice", "gen-1", "tok-1-rotated", expires_in=7200.0)

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _CloseMutateStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _completed_sse("合成完成回复")

            async def aclose(self):
                # Trigger mutation during async stream teardown, AFTER inner _check_stream_current!
                mutate()

        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_CloseMutateStream(),
        )

    async def run():
        with subscription.bind_request_login():
            return await subscription.run_structured_response(
                input_items=[{"role": "user", "content": "hi"}],
                instructions="sys",
                selected_model="synth-sub",
                transport=httpx.MockTransport(upstream),
            )

    if mutation == "rotate_same_gen":
        res = asyncio.run(run())
        assert res.output_text == "合成完成回复"
    else:
        with pytest.raises(subscription.AuthorizationRequired):
            asyncio.run(run())


@pytest.mark.parametrize("mutation", ["logout", "switch_account", "same_account_relogin", "rotate_same_gen"])
def test_b04_chat_and_forge_commit_guard_blocks_late_write(monkeypatch, mutation):
    """Even if stream finishes before logout/switch, commit-time login generation check blocks persistence."""
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    state: dict[str, Any] = {"account": _acc("alice", "gen-1", "tok-1")}
    monkeypatch.setattr(subscription, "grant", lambda: state["account"])
    monkeypatch.setattr(subscription, "_profile", lambda: state["account"])

    def apply_mutation() -> None:
        if mutation == "logout":
            state["account"] = None
        elif mutation == "switch_account":
            state["account"] = _acc("bob", "gen-2", "tok-bob")
        elif mutation == "same_account_relogin":
            state["account"] = _acc("alice", "gen-2", "tok-a2")
        elif mutation == "rotate_same_gen":
            state["account"] = _acc("alice", "gen-1", "tok-1-rot", expires_in=7200.0)

    async def fake_run_sr(**kwargs):
        res = subscription.ResponsesResult(
            model="synth-sub",
            output_text="迟到但必须校验的回答",
            elapsed_ms=10,
            input_tokens=5,
            output_tokens=5,
        )
        # Mutate AFTER run_structured_response finishes, BEFORE TurnService/Forge DB commit!
        apply_mutation()
        return res

    monkeypatch.setattr(subscription, "run_structured_response", fake_run_sr)

    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"},
    ) as client:
        assert (
            Path(app.state.workspace.settings()["path"]).resolve()
            == Path(os.environ["EXAMNOTEBOOK_DATA_DIR"]).resolve()
        )
        monkeypatch.setattr(app.state.turn_service, "_responses_available_fn", lambda: state["account"] is not None)
        nb = client.post("/api/v1/notebooks", json={"title": "B04 课程"}).json()["id"]

        # 1. Chat turn
        state["account"] = _acc("alice", "gen-1", "tok-1")
        cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
        resp = client.post(
            f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
            json={
                "run_id": str(uuid.uuid4()),
                "question": "b04 chat",
                "mode": "free",
                "provider": "responses",
                "model": "synth-sub",
                "selected_source_ids": [],
                "response_format": "v4",
                "recipients": {"primary": "responses", "vision": None, "backup": None},
            },
        )
        msgs = client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json()
        if mutation == "rotate_same_gen":
            assert "event: completed" in resp.text
            assert len(msgs) == 2
        else:
            assert "event: error" in resp.text
            assert "provider_authorization_required" in resp.text
            assert len(msgs) == 0

        # 2. Forge report
        state["account"] = _acc("alice", "gen-1", "tok-1")
        before_feed = len(client.get(f"/api/v1/notebooks/{nb}/forge/feed").json())
        r_rep = client.post(
            f"/api/v1/notebooks/{nb}/forge/reports",
            json={
                "provider_kind": "codex_siwc",
                "model": "synth-sub",
                "allow_free_generation": True,
                "extra_prompt": "b04 report",
                "source_ids": [],
            },
        )
        after_feed = len(client.get(f"/api/v1/notebooks/{nb}/forge/feed").json())
        if mutation == "rotate_same_gen":
            assert r_rep.status_code == 200
            assert after_feed - before_feed == 1
        else:
            assert r_rep.status_code == 401
            assert after_feed - before_feed == 0


def test_b04_sqlite_write_lock_overlap_blocks_commit_after_logout(monkeypatch):
    """Exact overlap.json race: logout completes while commit thread waits on SQLite write lock."""
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    state: dict[str, Any] = {"account": _acc("alice", "gen-1", "tok-1")}
    monkeypatch.setattr(subscription, "grant", lambda: state["account"])
    monkeypatch.setattr(subscription, "_profile", lambda: state["account"])

    async def clean_sr(**kwargs):
        return subscription.ResponsesResult(
            model="synth-sub",
            output_text=json.dumps(
                {
                    "cards": [
                        {
                            "card_type": "qa",
                            "front": "B04 锁重叠题面",
                            "back": "B04 答案",
                            "tags": ["b04"],
                            "hint": "hint",
                            "source_citation": "",
                        }
                    ],
                    "has_more": False,
                },
                ensure_ascii=False,
            ),
            elapsed_ms=10,
            input_tokens=5,
            output_tokens=5,
        )

    monkeypatch.setattr(subscription, "run_structured_response", clean_sr)

    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"},
    ) as client:
        nb = client.post("/api/v1/notebooks", json={"title": "B04 锁重叠"}).json()["id"]
        with app.state.workspace.lease() as store:
            lock_held = threading.Event()
            release_lock = threading.Event()

            def hold_write_lock():
                with store.transaction(write=True) as conn:
                    conn.execute("UPDATE notebooks SET title = title WHERE id = ?", (nb,))
                    lock_held.set()
                    release_lock.wait(5)

            locker = threading.Thread(target=hold_write_lock, daemon=True)
            locker.start()
            assert lock_held.wait(5)

            # Hook into flashcard_service write tx start: logout while waiting for SQLite write lock
            orig_tx = store.transaction

            def tx_with_logout(write: bool = False):
                if write:
                    state["account"] = None
                    release_lock.set()
                    locker.join(timeout=5)
                return orig_tx(write=write)

            monkeypatch.setattr(store, "transaction", tx_with_logout)
            with pytest.raises(WorkspaceError) as exc_info:
                with subscription.bind_request_login():
                    asyncio.run(
                        flashcard_service.generate_flashcards_batch(
                            store,
                            nb,
                            FlashcardGenerateRequest(
                                provider_kind="codex_siwc",
                                model="synth-sub",
                                count=1,
                                card_types=["qa"],
                                allow_free_generation=True,
                            ),
                        )
                    )
            assert exc_info.value.status == 401
            assert exc_info.value.code == "provider_authorization_required"

        # Verify zero flashcards were persisted
        deck = client.get(f"/api/v1/notebooks/{nb}/forge/flashcards").json()
        assert deck["cards"] == []


@pytest.mark.parametrize("mutation", ["logout", "switch_account", "rotate_same_gen"])
def test_b04_secondary_codex_write_paths_block_late_commit(monkeypatch, mutation):
    """P1-02: concept_graph, book companion/rewrite/widget, ppt slide svg, and notebook overview must guard DB commits."""
    from fastapi import Response
    from backend.workspace import concept_graph, notebooks as nb_mod
    from backend.workspace.db import utc_now
    from backend.workspace.forge import book_service, llm_bridge, ppt_service

    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    state: dict[str, Any] = {"account": _acc("alice", "gen-1", "tok-1")}
    monkeypatch.setattr(subscription, "grant", lambda: state["account"])
    monkeypatch.setattr(subscription, "_profile", lambda: state["account"])
    monkeypatch.setattr(llm_bridge, "is_responses_available", lambda: state["account"] is not None)

    def mutate() -> None:
        if mutation == "logout":
            state["account"] = None
        elif mutation == "switch_account":
            state["account"] = _acc("bob", "gen-2", "tok-bob")
        elif mutation == "rotate_same_gen":
            state["account"] = _acc("alice", "gen-1", "tok-1-rot", expires_in=7200.0)

    def reset_alice() -> None:
        state["account"] = _acc("alice", "gen-1", "tok-1")

    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"},
    ) as client:
        nb = client.post("/api/v1/notebooks", json={"title": "P1-02 课程"}).json()["id"]
        now = utc_now()
        src_id = str(uuid.uuid4())
        book_id = str(uuid.uuid4())
        ch_id = str(uuid.uuid4())
        blk_id = str(uuid.uuid4())
        pres_id = str(uuid.uuid4())

        with app.state.workspace.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute(
                    """INSERT INTO sources(id, notebook_id, filename, storage_key, mime, size, sha256,
                       created_at, version, index_status, kind)
                       VALUES(?, ?, 'notes.md', 'notes.md', 'text/markdown', 64, ?, ?, 1, 'ready', 'markdown')""",
                    (src_id, nb, "a" * 64, now),
                )
                conn.execute(
                    """INSERT INTO source_chunks(id, notebook_id, source_id, source_version, index_version,
                       ordinal, locator_json, text)
                       VALUES(?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":5}', '极限与微积分核心概念讲义。')""",
                    (str(uuid.uuid4()), nb, src_id),
                )
                conn.execute(
                    """INSERT INTO forge_books(id, notebook_id, title, subtitle, depth_preset, status,
                       config_json, meta_json, source_ids_json, conversation_ids_json, revision, created_at, updated_at)
                       VALUES(?, ?, '微积分精讲', '', 'standard', 'completed', ?, ?, ?, '[]', 1, ?, ?)""",
                    (
                        book_id,
                        nb,
                        json.dumps({"provider_kind": "codex_siwc", "model": "synth-sub", "allow_free_generation": True}),
                        json.dumps({"source_versions": {src_id: 1}}),
                        json.dumps([src_id]),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """INSERT INTO forge_book_chapters(id, book_id, notebook_id, chapter_index, title, goal,
                       key_concepts_json, status, priority_flag, error_message, compiled_model, revision, created_at, updated_at)
                       VALUES(?, ?, ?, 1, '极限基础', '理解极限', '["极限"]', 'ready', 'normal', '', 'Codex', 1, ?, ?)""",
                    (ch_id, book_id, nb, now, now),
                )
                conn.execute(
                    """INSERT INTO forge_book_blocks(id, chapter_id, book_id, notebook_id, block_index, block_type,
                       title, content_json, source_refs_json, revision, created_at, updated_at)
                       VALUES(?, ?, ?, ?, 1, 'concept', '原小节标题', ?, '[]', 1, ?, ?)""",
                    (
                        blk_id,
                        ch_id,
                        book_id,
                        nb,
                        json.dumps(
                            {
                                "markdown": "原正文内容",
                                "key_takeaway": "原要点",
                                "visual_kind": "none",
                                "visual_code": "",
                                "widgets": [
                                    {"widget_id": "w1", "title": "演示", "goal": "演示极限", "status": "placeholder", "html": ""}
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """INSERT INTO forge_presentations(id, notebook_id, title, theme, difficulty, config_json,
                       slides_json, slide_count, meta_json, source_ids_json, conversation_ids_json, revision, created_at, updated_at)
                       VALUES(?, ?, '微积分PPT', 'academic_blue', 'default', ?, ?, 1, '{}', '[]', '[]', 1, ?, ?)""",
                    (
                        pres_id,
                        nb,
                        json.dumps({"provider_kind": "codex_siwc", "model": "synth-sub"}),
                        json.dumps(
                            [
                                {
                                    "index": 1,
                                    "layout": "diagram_focus",
                                    "title": "第1页",
                                    "subtitle": "",
                                    "bullets": ["要点1"],
                                    "visual_kind": "svg",
                                    "visual_brief": "坐标系示意",
                                    "visual_status": "placeholder",
                                    "visual_code": "",
                                }
                            ],
                            ensure_ascii=False,
                        ),
                        now,
                        now,
                    ),
                )

            payload_by_schema = {
                "course_concept_graph_draft": json.dumps(
                    {
                        "nodes": [
                            {
                                "key": "n1",
                                "title": "极限定义",
                                "node_type": "concept",
                                "chapter_label": "第1章",
                                "chapter_order": 1,
                                "summary": "描述函数趋势",
                                "applicability_notes": "邻域内有定义",
                                "priority_tier": "red",
                                "exam_weight": 3.0,
                                "aliases": [],
                            }
                        ],
                        "edges": [],
                    },
                    ensure_ascii=False,
                ),
                "course_concept_nodes_enrich": json.dumps(
                    {
                        "nodes": [
                            {
                                "key": "n2",
                                "title": "洛必达法则",
                                "node_type": "procedure",
                                "chapter_label": "第2章",
                                "chapter_order": 2,
                                "summary": "未定式求导",
                                "applicability_notes": "0/0或无穷/无穷",
                                "priority_tier": "yellow",
                                "exam_weight": 2.5,
                                "aliases": [],
                            }
                        ],
                        "edges": [],
                    },
                    ensure_ascii=False,
                ),
                "forge_book_block_rewrite": json.dumps(
                    {
                        "block_type": "concept",
                        "title": "改写后小节标题",
                        "markdown": "改写后正文内容",
                        "key_takeaway": "新要点",
                        "visual_kind": "none",
                        "visual_code": "",
                        "source_refs": [],
                    },
                    ensure_ascii=False,
                ),
                "forge_book_widget": '<div id="w-demo"><p>互动演示微件内容足够长以满足校验阈值</p></div>',
                "forge_presentation_visual_svg": '<svg viewBox="0 0 200 100"><rect x="10" y="10" width="180" height="80" fill="#eef"/></svg>',
                "course_overview_summary": json.dumps(
                    {"description": "AI生成的课程简介内容", "subject_category": "数学"},
                    ensure_ascii=False,
                ),
            }

            async def post_llm_mutate_call(target, *, schema_name="forge_output", **kwargs):
                login_snap = subscription.current_request_login()
                text = payload_by_schema.get(schema_name, "伴读回答正文")
                mutate()
                return llm_bridge.ForgeLLMResult(
                    text=text,
                    generation_mode="llm",
                    provider_name="Codex 官方订阅",
                    model="synth-sub",
                    subscription_login=login_snap,
                )

            monkeypatch.setattr(concept_graph, "call_forge_llm_with_runtime", post_llm_mutate_call)
            monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", post_llm_mutate_call)

            expect_ok = mutation == "rotate_same_gen"

            # 1. concept_graph.generate_course_concept_graph
            reset_alice()
            if expect_ok:
                with subscription.bind_request_login():
                    g_res = asyncio.run(
                        concept_graph.generate_course_concept_graph(
                            store, nb, provider_kind="codex_siwc", model="synth-sub"
                        )
                    )
                assert g_res.created_nodes >= 1
            else:
                with pytest.raises(WorkspaceError) as exc:
                    with subscription.bind_request_login():
                        asyncio.run(
                            concept_graph.generate_course_concept_graph(
                                store, nb, provider_kind="codex_siwc", model="synth-sub"
                            )
                        )
                assert exc.value.status == 401
                with store.transaction(write=False) as conn:
                    assert conn.execute("SELECT COUNT(*) FROM course_concept_nodes WHERE notebook_id = ?", (nb,)).fetchone()[0] == 0

            # 2. concept_graph.enrich_course_concept_nodes
            reset_alice()
            before_nodes = store.transaction(write=False)
            with before_nodes as conn:
                cnt_before = conn.execute("SELECT COUNT(*) FROM course_concept_nodes WHERE notebook_id = ?", (nb,)).fetchone()[0]
            if expect_ok:
                with subscription.bind_request_login():
                    e_res = asyncio.run(
                        concept_graph.enrich_course_concept_nodes(
                            store, nb, titles=["洛必达法则"], provider_kind="codex_siwc", model="synth-sub"
                        )
                    )
                assert e_res.created_nodes >= 1
            else:
                with pytest.raises(WorkspaceError) as exc:
                    with subscription.bind_request_login():
                        asyncio.run(
                            concept_graph.enrich_course_concept_nodes(
                                store, nb, titles=["洛必达法则"], provider_kind="codex_siwc", model="synth-sub"
                            )
                        )
                assert exc.value.status == 401
                with store.transaction(write=False) as conn:
                    assert conn.execute("SELECT COUNT(*) FROM course_concept_nodes WHERE notebook_id = ?", (nb,)).fetchone()[0] == cnt_before

            # 3. book_service.ask_book_companion
            reset_alice()
            comp_req = book_service.BookCompanionAskRequest(selected_text="原正文内容", question="讲一下")
            if expect_ok:
                with subscription.bind_request_login():
                    c_res = asyncio.run(book_service.ask_book_companion(store, nb, book_id, ch_id, comp_req))
                assert c_res.answer_markdown == "伴读回答正文"
            else:
                with pytest.raises(WorkspaceError) as exc:
                    with subscription.bind_request_login():
                        asyncio.run(book_service.ask_book_companion(store, nb, book_id, ch_id, comp_req))
                assert exc.value.status == 401
                with store.transaction(write=False) as conn:
                    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0

            # 4. book_service.rewrite_book_block
            reset_alice()
            rw_req = book_service.BookBlockRewriteRequest(instruction="更精炼")
            if expect_ok:
                with subscription.bind_request_login():
                    asyncio.run(book_service.rewrite_book_block(store, nb, book_id, ch_id, blk_id, rw_req))
                with store.transaction(write=False) as conn:
                    assert conn.execute("SELECT title FROM forge_book_blocks WHERE id = ?", (blk_id,)).fetchone()[0] == "改写后小节标题"
            else:
                with pytest.raises(WorkspaceError) as exc:
                    with subscription.bind_request_login():
                        asyncio.run(book_service.rewrite_book_block(store, nb, book_id, ch_id, blk_id, rw_req))
                assert exc.value.status == 401
                with store.transaction(write=False) as conn:
                    assert conn.execute("SELECT title FROM forge_book_blocks WHERE id = ?", (blk_id,)).fetchone()[0] == "原小节标题"

            # 5. book_service.generate_book_block_widget
            reset_alice()
            if expect_ok:
                with subscription.bind_request_login():
                    asyncio.run(book_service.generate_book_block_widget(store, nb, book_id, ch_id, blk_id, "w1"))
                with store.transaction(write=False) as conn:
                    cdict = json.loads(conn.execute("SELECT content_json FROM forge_book_blocks WHERE id = ?", (blk_id,)).fetchone()[0])
                    assert cdict["widgets"][0]["status"] == "ready"
            else:
                with pytest.raises(WorkspaceError) as exc:
                    with subscription.bind_request_login():
                        asyncio.run(book_service.generate_book_block_widget(store, nb, book_id, ch_id, blk_id, "w1"))
                assert exc.value.status == 401
                with store.transaction(write=False) as conn:
                    cdict = json.loads(conn.execute("SELECT content_json FROM forge_book_blocks WHERE id = ?", (blk_id,)).fetchone()[0])
                    assert cdict["widgets"][0]["status"] == "placeholder"

            # 6. ppt_service.generate_presentation_slide_visual
            reset_alice()
            if expect_ok:
                with subscription.bind_request_login():
                    asyncio.run(ppt_service.generate_presentation_slide_visual(store, nb, pres_id, 1))
                with store.transaction(write=False) as conn:
                    slides = json.loads(conn.execute("SELECT slides_json FROM forge_presentations WHERE id = ?", (pres_id,)).fetchone()[0])
                    assert slides[0]["visual_status"] == "ready"
            else:
                with pytest.raises(WorkspaceError) as exc:
                    with subscription.bind_request_login():
                        asyncio.run(ppt_service.generate_presentation_slide_visual(store, nb, pres_id, 1))
                assert exc.value.status == 401
                with store.transaction(write=False) as conn:
                    slides = json.loads(conn.execute("SELECT slides_json FROM forge_presentations WHERE id = ?", (pres_id,)).fetchone()[0])
                    assert slides[0]["visual_status"] == "placeholder"

            # 7. notebooks.generate_notebook_overview
            reset_alice()
            resp_obj = Response()
            if expect_ok:
                with subscription.bind_request_login():
                    ov = asyncio.run(nb_mod.generate_notebook_overview(uuid.UUID(nb), resp_obj, store))
                assert ov.description == "AI生成的课程简介内容"
            else:
                with pytest.raises(WorkspaceError) as exc:
                    with subscription.bind_request_login():
                        asyncio.run(nb_mod.generate_notebook_overview(uuid.UUID(nb), resp_obj, store))
                assert exc.value.status == 401
                with store.transaction(write=False) as conn:
                    assert conn.execute("SELECT description FROM notebooks WHERE id = ?", (nb,)).fetchone()[0] == ""


def test_b04_failover_subscription_vision_relay_marks_used_subscription_and_blocks_late_write(monkeypatch):
    """P1-02 (turns.py:4511): failover to text Hub backup using SubscriptionRecipient vision relay must guard commit."""
    import io
    from PIL import Image
    from backend.workspace.providers import adapters

    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    state: dict[str, Any] = {"account": _acc("alice", "gen-1", "tok-1")}
    monkeypatch.setattr(subscription, "grant", lambda: state["account"])
    monkeypatch.setattr(subscription, "_profile", lambda: state["account"])
    monkeypatch.setattr(subscription, "has_usable_grant", lambda acc: acc is not None)

    async def fake_sub_vision(**kwargs):
        return subscription.ResponsesResult(
            model="sub-eye",
            output_text="完整题目转写内容",
            elapsed_ms=5,
            input_tokens=5,
            output_tokens=5,
        )

    monkeypatch.setattr(subscription, "run_structured_response", fake_sub_vision)

    def hub_transport(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if body.get("model") == "vis-primary":
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        # Logout occurs while text-backup is responding, AFTER subscription vision relay ran!
        state["account"] = None
        sse = (
            f"data: {json.dumps({'choices': [{'delta': {'content': '迟到备用回答'}}]})}\n\n"
            f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})}\n\n"
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse)

    monkeypatch.setattr(adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(hub_transport))

    with TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"},
    ) as client:
        monkeypatch.setattr(app.state.turn_service, "_responses_available_fn", lambda: state["account"] is not None)
        nb = client.post("/api/v1/notebooks", json={"title": "B04 备用订阅看图"}).json()["id"]
        prov = client.post(
            "/api/v1/providers",
            json={
                "preset_id": "custom_openai",
                "name": "LabOA",
                "base_url": "http://127.0.0.1:18939/v1",
                "api_key": "synth-oa",
                "models": [
                    {"id": "vis-primary", "display_name": "vis-primary", "enabled": True, "supports_vision": True, "slots": ["chat", "vision"]},
                    {"id": "text-backup", "display_name": "text-backup", "enabled": True, "slots": ["chat"]},
                ],
            },
        ).json()
        client.put(
            "/api/v1/providers/slots",
            json={
                "slots": [
                    {"slot": "chat", "provider_id": prov["id"], "model_id": "vis-primary"},
                    {"slot": "chat_backup", "provider_id": prov["id"], "model_id": "text-backup"},
                    {"slot": "vision", "provider_kind": "codex_siwc", "provider_id": None, "model_id": "sub-eye"},
                ]
            },
        ).raise_for_status()
        cap = client.get("/api/v1/knowledge/provider").json()
        cid = client.post(f"/api/v1/notebooks/{nb}/conversations", json={}).json()["id"]
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(255, 255, 255)).save(buf, format="PNG")
        att_id = client.post(
            f"/api/v1/notebooks/{nb}/chat-attachments",
            data={"conversation_id": cid},
            files={"files": ("p.png", buf.getvalue(), "image/png")},
        ).json()[0]["id"]
        resp = client.post(
            f"/api/v1/notebooks/{nb}/conversations/{cid}/turns",
            json={
                "run_id": str(uuid.uuid4()),
                "question": "帮我解图",
                "mode": "free",
                "provider": "hub",
                "provider_id": prov["id"],
                "model": "vis-primary",
                "selected_source_ids": [],
                "attachment_ids": [att_id],
                "response_format": "v4",
                "recipients": {
                    "primary": prov["recipient_revision"],
                    "vision": cap["attachment_vision_helper"],
                    "backup": cap["attachment_chat_backup"],
                },
            },
        )
        assert "event: error" in resp.text
        assert "provider_authorization_required" in resp.text
        assert client.get(f"/api/v1/notebooks/{nb}/conversations/{cid}/messages").json() == []
