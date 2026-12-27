"""P0 regression & security suite: Codex stream auth, DPAPI stat cache, proactive renewal, 401 early-stop."""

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

pytest.importorskip("win32crypt")

from backend import siwc, subscription
from backend.workspace.common import WorkspaceError
from backend.workspace.db import WorkspaceManager
from backend.workspace.forge import (
    blueprint_service,
    book_service,
    llm_bridge,
    models as forge_models,
)
from backend.workspace.knowledge import provider as knowledge_provider
from desktop import sidecar


def _sse_event(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _completed_event(model: str, text: str) -> bytes:
    return _sse_event(
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "model": model,
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ],
                "usage": {"input_tokens": 120, "output_tokens": 240},
            },
        }
    )


_CATALOG = {
    "models": [
        {
            "slug": "gpt-6.3-astra",
            "display_name": "GPT-6.3 Astra",
            "visibility": "list",
            "supported_reasoning_levels": ["low", "medium", "high"],
            "default_reasoning_level": "medium",
            "supports_vision": True,
            "supports_structured_outputs": True,
        }
    ]
}


def _make_record(
    *,
    sub: str = "user-alpha",
    generation: str | None = None,
    access_token: str = "tok-v1",
    refresh_token: str = "ref-v1",
    expires_at: float | None = None,
) -> dict[str, Any]:
    return {
        "sub": sub,
        "client_id": "client-p0",
        "login_generation": generation or uuid.uuid4().hex,
        "scope": siwc.SCOPE,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "Bearer",
        "expires_in": 3600,
        "expires_at": (time.time() + 3600.0) if expires_at is None else expires_at,
    }


def _write_dpapi(record: dict[str, Any]) -> dict[str, Any]:
    with siwc.registration_lock():
        siwc.protected_write(record)
    return record


@pytest.fixture
def isolated_dpapi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    reg_dir = tmp_path / "phase0"
    reg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(siwc, "APP", reg_dir)
    monkeypatch.setattr(siwc, "PROFILE", reg_dir / "registration.dpapi")
    monkeypatch.setattr(subscription, "DIRECTORY", reg_dir)
    monkeypatch.delenv("EXAMNOTEBOOK_CLOUD", raising=False)
    monkeypatch.delenv("EXAM_DESKTOP_GATEWAY", raising=False)
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "0")
    subscription.clear_model_catalog_cache()
    yield reg_dir
    subscription.clear_model_catalog_cache()


def _seed_book_with_chapters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    chapter_count: int = 2,
    first_ready: bool = False,
) -> tuple[WorkspaceManager, str, str, list[str]]:
    config_dir = tmp_path / "workspace_config"
    data_dir = tmp_path / "workspace_data"
    local_app_data = tmp_path / "localappdata"
    config_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    local_app_data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    ws = WorkspaceManager(config_root=config_dir, data_root=data_dir)
    nb_id = str(uuid.uuid4())
    book_id = str(uuid.uuid4())
    now = "2026-12-23T06:00:00Z"
    ch_ids: list[str] = []
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO notebooks (id, title, description, created_at, updated_at)
                VALUES (?, ?, '', ?, ?)
                """,
                (nb_id, "P0 合成时钟测试课", now, now),
            )
            conn.execute(
                """
                INSERT INTO forge_books (
                    id, notebook_id, title, subtitle, status,
                    config_json, meta_json, source_ids_json, conversation_ids_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, '', 'active', ?, '{}', '[]', '[]', ?, ?)
                """,
                (
                    book_id,
                    nb_id,
                    "交互式精讲教材",
                    json.dumps(
                        {
                            "depth_preset": "standard",
                            "writing_style": "tutor",
                            "allow_free_generation": True,
                            "provider_kind": "codex_siwc",
                            "model": "gpt-6.3-astra",
                            "reasoning_effort": "medium",
                        },
                        ensure_ascii=False,
                    ),
                    now,
                    now,
                ),
            )
            for idx in range(1, chapter_count + 1):
                cid = str(uuid.uuid4())
                ch_ids.append(cid)
                status = "ready" if (first_ready and idx == 1) else "pending"
                conn.execute(
                    """
                    INSERT INTO forge_book_chapters (
                        id, book_id, notebook_id, chapter_index, title, goal, key_concepts_json,
                        status, compiled_model, error_message, revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '["核心概念"]', ?, ?, '', 1, ?, ?)
                    """,
                    (
                        cid,
                        book_id,
                        nb_id,
                        idx,
                        f"第 {idx} 章 标题",
                        f"第 {idx} 章 学习目标",
                        status,
                        "Codex 官方订阅 · gpt-6.3-astra" if status == "ready" else "",
                        now,
                        now,
                    ),
                )
                if status == "ready":
                    conn.execute(
                        """
                        INSERT INTO forge_book_blocks (
                            id, chapter_id, book_id, notebook_id, block_index, block_type, title,
                            content_json, source_refs_json, revision, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, 1, 'intro', '已就绪导读', ?, '[]', 1, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            cid,
                            book_id,
                            nb_id,
                            json.dumps({"markdown": "已完成章节正文"}, ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
    return ws, nb_id, book_id, ch_ids


def _sample_chapter_json(chapter_no: int) -> str:
    return json.dumps(
        {
            "blocks": [
                {
                    "block_type": "intro",
                    "title": f"第{chapter_no}章导读",
                    "markdown": f"这是第 {chapter_no} 章的导读内容。",
                    "source_refs": [],
                    "problem": "",
                    "solution_steps": [],
                    "final_answer": "",
                    "common_pitfall": "",
                    "stem": "",
                    "quiz_type": "",
                    "options": [],
                    "answer": "",
                    "explanation": "",
                    "hint": "",
                    "knowledge_point": "",
                    "cards": [],
                },
                {
                    "block_type": "concept",
                    "title": f"核心定理 {chapter_no}",
                    "markdown": f"深入讲解第 {chapter_no} 章核心概念。",
                    "source_refs": [],
                    "problem": "",
                    "solution_steps": [],
                    "final_answer": "",
                    "common_pitfall": "",
                    "stem": "",
                    "quiz_type": "",
                    "options": [],
                    "answer": "",
                    "explanation": "",
                    "hint": "",
                    "knowledge_point": "",
                    "cards": [],
                },
            ]
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# 1. Synthetic Clock 3/3 Scenarios (2-Chapter StudyBook + Ordinary Chat)
# ---------------------------------------------------------------------------


def test_synthetic_clock_two_chapter_book_survives_expiry_boundary_and_same_gen_rotation(
    isolated_dpapi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Crossing expires_at-30s + same-account same-generation rotation succeeds across 2 chapters."""
    clock = {"now": 1_800_000_000.0}
    monkeypatch.setattr(subscription.time, "time", lambda: clock["now"])

    gen = uuid.uuid4().hex
    _write_dpapi(
        _make_record(
            sub="alice",
            generation=gen,
            access_token="tok-hour-1",
            refresh_token="ref-hour-1",
            expires_at=clock["now"] + 60.0,  # valid now (> +30s)
        )
    )

    ws, nb_id, book_id, ch_ids = _seed_book_with_chapters(tmp_path, monkeypatch, chapter_count=2)
    seen_auth_headers: list[str] = []
    chapter_no = {"n": 0}

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        seen_auth_headers.append(request.headers["Authorization"])
        chapter_no["n"] += 1
        cur = chapter_no["n"]
        body_json = _sample_chapter_json(cur)

        class _RotatingStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.created"})
                yield _sse_event({"type": "response.output_text.delta", "delta": body_json[:25]})
                if cur == 1:
                    # 1) Cross expires_at - 30s while file is untouched: must NOT self-kill!
                    clock["now"] += 45.0  # now = expires_at - 15s (past 30s buffer!)
                    yield _sse_event({"type": "response.output_text.delta", "delta": body_json[25:55]})
                    # 2) Background renewal rotates token with SAME sub + SAME login_generation!
                    _write_dpapi(
                        _make_record(
                            sub="alice",
                            generation=gen,
                            access_token="tok-hour-2",
                            refresh_token="ref-hour-2",
                            expires_at=clock["now"] + 3600.0,
                        )
                    )
                    yield _sse_event({"type": "response.output_text.delta", "delta": body_json[55:]})
                else:
                    yield _sse_event({"type": "response.output_text.delta", "delta": body_json[25:]})
                yield _completed_event("gpt-6.3-astra", body_json)

        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_RotatingStream(),
        )

    orig_run = subscription.run_structured_response

    async def _run_with_mock(**kwargs):
        kwargs["transport"] = httpx.MockTransport(upstream)
        return await orig_run(**kwargs)

    monkeypatch.setattr(llm_bridge.subscription, "run_structured_response", _run_with_mock)

    stage_labels: list[str] = []
    with ws.lease() as store, llm_bridge.bind_forge_stream_progress(
        lambda _s, lbl, _p, _m="": stage_labels.append(lbl)
    ):
        detail = asyncio.run(
            book_service.compile_all_remaining_chapters(
                store, nb_id, book_id, book_service.BookCompileAllRequest()
            )
        )

    assert detail.status == "completed"
    assert [c.status for c in detail.chapters] == ["ready", "ready"]
    assert all(len(c.blocks) == 2 for c in detail.chapters)
    # Chapter 1 opened with tok-hour-1, finished across expiry + rotation; chapter 2 used tok-hour-2!
    assert seen_auth_headers == ["Bearer tok-hour-1", "Bearer tok-hour-2"]
    assert any("已输出" in lbl for lbl in stage_labels)


def test_synthetic_clock_ordinary_chat_survives_expiry_and_same_gen_rotation_including_cloud_readonly(
    isolated_dpapi: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ordinary chat stream completes across expires_at-30s and same-gen rotation (local & personal worker)."""
    clock = {"now": 1_800_000_000.0}
    monkeypatch.setattr(subscription.time, "time", lambda: clock["now"])

    gen = uuid.uuid4().hex
    _write_dpapi(
        _make_record(
            sub="alice",
            generation=gen,
            access_token="tok-chat-1",
            refresh_token="ref-chat-1",
            expires_at=clock["now"] + 60.0,
        )
    )

    # Simulate personal worker mode (EXAMNOTEBOOK_CLOUD=1) where grant() would return _WaitingForDesktop
    # once expires_at - 30s is crossed, verifying healthy open stream still finishes smoothly!
    from backend.cloud import policy

    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", True)
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX", "1")
    monkeypatch.setattr(policy, "require_inference", lambda: None)

    chunks = ["第一段", "跨过过期缓冲段", "换票后收尾段"]
    full_text = "".join(chunks)

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _ChatStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.output_text.delta", "delta": chunks[0]})
                # Cross expires_at - 30s BEFORE desktop renews (file unchanged)
                clock["now"] += 45.0
                yield _sse_event({"type": "response.output_text.delta", "delta": chunks[1]})
                # Desktop renews token for SAME account + SAME generation
                _write_dpapi(
                    _make_record(
                        sub="alice",
                        generation=gen,
                        access_token="tok-chat-2",
                        refresh_token="ref-chat-2",
                        expires_at=clock["now"] + 3600.0,
                    )
                )
                yield _sse_event({"type": "response.output_text.delta", "delta": chunks[2]})
                yield _completed_event("gpt-6.3-astra", full_text)

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_ChatStream())

    emitted: list[str] = []
    with subscription.bind_request_login(desktop_reader=True):
        res = asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "解释供需均衡"}],
                instructions="直接回答",
                transport=httpx.MockTransport(upstream),
                on_text_delta=emitted.append,
            )
        )
    assert res.output_text == full_text
    assert emitted == chunks


@pytest.mark.parametrize(
    "mutation",
    [
        "logout_delete",
        "switch_account",
        "same_account_relogin",
        "explicit_revocation",
        "corrupt_file",
    ],
)
def test_midstream_and_prepublish_security_mutations_abort_immediately_with_zero_leak_or_persist(
    isolated_dpapi: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    """Logout, account switch, SAME-ACCOUNT RELOGIN, revocation, or corruption aborts immediately."""
    gen = uuid.uuid4().hex
    initial = _write_dpapi(_make_record(sub="alice", generation=gen, access_token="tok-init"))

    def apply_mutation() -> None:
        if mutation == "logout_delete":
            siwc.PROFILE.unlink(missing_ok=True)
        elif mutation == "switch_account":
            _write_dpapi(_make_record(sub="bob", generation=uuid.uuid4().hex, access_token="tok-bob"))
        elif mutation == "same_account_relogin":
            # Same sub="alice" & same client_id, but NEW login_generation!
            _write_dpapi(_make_record(sub="alice", generation=uuid.uuid4().hex, access_token="tok-relogin"))
        elif mutation == "explicit_revocation":
            # Terminal revocation strips access_token/refresh_token while keeping sub/login_generation
            _write_dpapi(subscription._without_bearer_tokens(initial))
        elif mutation == "corrupt_file":
            siwc.PROFILE.write_bytes(b"corrupted-dpapi-bytes")

    # Part A: Mid-stream mutation in ordinary chat -> stops before second delta, zero replay
    emitted: list[str] = []
    responses_hits = {"n": 0}

    def chat_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        responses_hits["n"] += 1

        class _MutatingStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.output_text.delta", "delta": "first-ok"})
                apply_mutation()
                yield _sse_event({"type": "response.output_text.delta", "delta": "MUST-NOT-LEAK"})
                yield _completed_event("gpt-6.3-astra", "first-okMUST-NOT-LEAK")

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_MutatingStream())

    with pytest.raises(subscription.AuthorizationRequired):
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "hi"}],
                instructions="sys",
                transport=httpx.MockTransport(chat_upstream),
                on_text_delta=emitted.append,
            )
        )
    assert emitted == ["first-ok"]
    assert "MUST-NOT-LEAK" not in emitted
    assert responses_hits["n"] == 1

    # Part B: Pre-publish mutation (happens right before response.completed, zero deltas after)
    # inside StudyBook compile -> MUST NOT persist any chapter blocks!
    _write_dpapi(initial)
    ws, nb_id, book_id, ch_ids = _seed_book_with_chapters(tmp_path, monkeypatch, chapter_count=1)
    body_json = _sample_chapter_json(1)

    def book_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _PrePublishMutateStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.output_text.delta", "delta": body_json})
                apply_mutation()
                yield _completed_event("gpt-6.3-astra", body_json)

        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_PrePublishMutateStream()
        )

    orig_run = subscription.run_structured_response

    async def _run_book(**kwargs):
        kwargs["transport"] = httpx.MockTransport(book_upstream)
        return await orig_run(**kwargs)

    monkeypatch.setattr(llm_bridge.subscription, "run_structured_response", _run_book)

    with ws.lease() as store:
        with pytest.raises(WorkspaceError) as exc_info:
            asyncio.run(
                book_service.compile_book_chapter(
                    store, nb_id, book_id, ch_ids[0], book_service.BookChapterCompileRequest()
                )
            )
        assert exc_info.value.status == 401
        assert exc_info.value.code == "provider_authorization_required"
        with store.transaction(write=False) as conn:
            detail = book_service.get_book_detail(conn, nb_id, book_id)
            assert detail.chapters[0].status == "failed"
            assert detail.chapters[0].blocks == []


def test_late_401_from_old_inflight_request_never_clears_rotated_new_token(
    isolated_dpapi: Path,
) -> None:
    """A late 401 for an older in-flight token must never wipe a newly rotated valid token."""
    gen = uuid.uuid4().hex
    _write_dpapi(_make_record(sub="alice", generation=gen, access_token="tok-old", refresh_token="ref-old"))
    rotated: dict[str, Any] = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        # While POST /responses with tok-old is in flight, background renewal writes tok-new!
        rotated.update(
            _write_dpapi(
                _make_record(sub="alice", generation=gen, access_token="tok-new", refresh_token="ref-new")
            )
        )
        return httpx.Response(401, json={"error": "token_revoked"})

    with pytest.raises(subscription.Unavailable) as exc_info:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "hi"}],
                instructions="sys",
                transport=httpx.MockTransport(upstream),
            )
        )
    assert exc_info.value.status == 401
    # Disk registration MUST still contain the rotated new token intact!
    current = siwc.registration()
    assert current == rotated
    assert current["access_token"] == "tok-new"
    assert current["refresh_token"] == "ref-new"


# ---------------------------------------------------------------------------
# 2. 10,000 SSE Delta Stress Test: Strictly 0 DPAPI Decrypts While Unchanged
# ---------------------------------------------------------------------------


def test_ten_thousand_sse_deltas_trigger_zero_dpapi_decrypts_and_single_check_per_event(
    isolated_dpapi: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10,000 SSE deltas perform 0 CryptUnprotectData calls while file unchanged, 1 on rotation."""
    gen = uuid.uuid4().hex
    _write_dpapi(_make_record(sub="alice", generation=gen, access_token="tok-stress-1"))

    dpapi_calls = {"n": 0}
    orig_unprotect = siwc.win32crypt.CryptUnprotectData

    def counting_unprotect(*args, **kwargs):
        dpapi_calls["n"] += 1
        return orig_unprotect(*args, **kwargs)

    monkeypatch.setattr(siwc.win32crypt, "CryptUnprotectData", counting_unprotect)

    total_deltas = 10_000
    pre_stream_calls = {"n": 0}
    during_deltas_calls = {"n": -1}

    def upstream_unchanged(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _TenKStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                # Reset counter right when the SSE stream begins!
                pre_stream_calls["n"] = dpapi_calls["n"]
                dpapi_calls["n"] = 0
                yield _sse_event({"type": "response.created"})
                chunk = b"".join(
                    _sse_event({"type": "response.output_text.delta", "delta": "a"})
                    for _ in range(500)
                )
                for _ in range(total_deltas // 500):
                    yield chunk
                # All 10,000 deltas have now been processed; sample before response.completed!
                during_deltas_calls["n"] = dpapi_calls["n"]
                yield _completed_event("gpt-6.3-astra", "a" * total_deltas)

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_TenKStream())

    text_events = {"n": 0}
    activity_events = {"n": 0}
    res = asyncio.run(
        subscription.run_structured_response(
            input_items=[{"role": "user", "content": "stress"}],
            instructions="sys",
            transport=httpx.MockTransport(upstream_unchanged),
            max_sse_bytes=32_000_000,
            max_output_bytes=64_000,
            on_text_delta=lambda _d: text_events.__setitem__("n", text_events["n"] + 1),
            on_activity=lambda _e: activity_events.__setitem__("n", activity_events["n"] + 1),
        )
    )
    assert len(res.output_text) == total_deltas
    assert text_events["n"] == total_deltas
    assert pre_stream_calls["n"] >= 1
    assert during_deltas_calls["n"] == 0, f"Expected 0 DPAPI calls during 10k deltas, got {during_deltas_calls['n']}"
    # Exactly 1 real DPAPI decrypt after stream end for the cache-bypassed pre-publish check!
    assert dpapi_calls["n"] == 1, f"Expected 1 final pre-publish DPAPI decrypt, got {dpapi_calls['n']}"

    # Verify single auth check per delta event in _handle_sse_data (no double check for text+activity)
    before_event_hits = {"n": 0}
    subscription._handle_sse_data(
        json.dumps({"type": "response.output_text.delta", "delta": "hi"}),
        selected_model="gpt-6.3-astra",
        start_monotonic=time.monotonic(),
        max_output_bytes=1024,
        disallowed_item_message="disallowed",
        on_before_event=lambda: before_event_hits.__setitem__("n", before_event_hits["n"] + 1),
        on_text_delta=lambda _d: None,
        on_activity=lambda _e: None,
    )
    assert before_event_hits["n"] == 1

    # Verify a mid-stream file rotation at delta #5,000 triggers exactly 1 DPAPI decrypt (not 5,000!)
    midway_deltas_calls = {"n": -1}

    def upstream_with_single_rotation(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _RotateMidwayStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                dpapi_calls["n"] = 0
                batch = b"".join(
                    _sse_event({"type": "response.output_text.delta", "delta": "b"})
                    for _ in range(500)
                )
                for _ in range(10):  # 5,000 deltas
                    yield batch
                _write_dpapi(_make_record(sub="alice", generation=gen, access_token="tok-stress-2"))
                for _ in range(10):  # 5,000 deltas after rotation
                    yield batch
                midway_deltas_calls["n"] = dpapi_calls["n"]
                yield _completed_event("gpt-6.3-astra", "b" * total_deltas)

        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_RotateMidwayStream()
        )

    res2 = asyncio.run(
        subscription.run_structured_response(
            input_items=[{"role": "user", "content": "stress2"}],
            instructions="sys",
            transport=httpx.MockTransport(upstream_with_single_rotation),
            max_sse_bytes=32_000_000,
            max_output_bytes=64_000,
            on_text_delta=lambda _d: None,
            on_activity=lambda _e: None,
        )
    )
    assert len(res2.output_text) == total_deltas
    assert midway_deltas_calls["n"] == 1, f"Expected 1 mid-stream DPAPI decrypt on rotation, got {midway_deltas_calls['n']}"
    # 1 mid-stream rotation decrypt + 1 final cache-bypassed pre-publish decrypt = 2 total
    assert dpapi_calls["n"] == 2, f"Expected 2 total DPAPI decrypts (1 rotation + 1 pre-publish), got {dpapi_calls['n']}"


def test_prepublish_final_check_bypasses_stat_cache_on_same_tick_inplace_corruption(
    isolated_dpapi: Path,
) -> None:
    """Same-tick, same-size in-place DPAPI corruption is still caught before returning output."""
    gen = uuid.uuid4().hex
    _write_dpapi(_make_record(sub="alice", generation=gen, access_token="tok-inplace"))

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _CorruptSameTickStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.output_text.delta", "delta": "part-1"})
                # Overwrite registration.dpapi IN-PLACE with identical byte length & preserved mtime_ns!
                st_orig = siwc.PROFILE.stat()
                corrupted = b"\x00" * st_orig.st_size
                with open(siwc.PROFILE, "r+b") as fh:
                    fh.seek(0)
                    fh.write(corrupted)
                    fh.flush()
                os.utime(siwc.PROFILE, ns=(st_orig.st_atime_ns, st_orig.st_mtime_ns))
                st_after = siwc.PROFILE.stat()
                assert (st_after.st_mtime_ns, st_after.st_size, st_after.st_ino) == (
                    st_orig.st_mtime_ns,
                    st_orig.st_size,
                    st_orig.st_ino,
                )
                yield _completed_event("gpt-6.3-astra", "secret-payload")

        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_CorruptSameTickStream()
        )

    with pytest.raises(subscription.AuthorizationRequired):
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "probe-6b"}],
                instructions="sys",
                transport=httpx.MockTransport(upstream),
                on_text_delta=lambda _d: None,
            )
        )


@pytest.mark.parametrize("short_lifetime", [240, 60, 31])
def test_short_lived_grants_never_trigger_refresh_storm(
    isolated_dpapi: Path, monkeypatch: pytest.MonkeyPatch, short_lifetime: int
) -> None:
    """Short-lived valid tokens (30 < expires_in <= 300s) trigger only 1 refresh across multiple polls."""
    assert subscription.proactive_renew_window({"expires_in": 3600}) == 300.0
    assert subscription.proactive_renew_window({"expires_in": 240}) == 60.0
    assert subscription.proactive_renew_window({"expires_in": 60}) == 30.0
    assert subscription.proactive_renew_window({}) == 300.0

    monkeypatch.setattr(sidecar, "_MAINTAIN_POLL_INTERVAL_SECONDS", 0.03)
    gen = uuid.uuid4().hex
    now = time.time()
    _write_dpapi(
        {
            **_make_record(
                sub="alice",
                generation=gen,
                access_token="tok-short-0",
                refresh_token="ref-short-0",
                expires_at=now + 10.0,  # expired/within window so first renewal fires immediately
            ),
            "expires_in": short_lifetime,
        }
    )

    refresh_calls: list[int] = []

    def fake_short_renew(url: str, **kwargs) -> httpx.Response:
        idx = len(refresh_calls) + 1
        refresh_calls.append(idx)
        return httpx.Response(
            200,
            json={
                "access_token": f"tok-short-{idx}",
                "refresh_token": f"ref-short-{idx}",
                "expires_in": short_lifetime,
                "token_type": "Bearer",
                "scope": siwc.SCOPE,
            },
        )

    monkeypatch.setattr(httpx, "post", fake_short_renew)

    stop = threading.Event()
    worker = threading.Thread(target=sidecar.maintain_subscription, args=(stop,), daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 2.0
        while not refresh_calls and time.monotonic() < deadline:
            time.sleep(0.02)
        # Keep polling across ~10+ poll intervals: MUST NOT storm!
        time.sleep(0.38)
        assert len(refresh_calls) == 1, f"Refresh storm for expires_in={short_lifetime}: {len(refresh_calls)} calls"
        assert siwc.registration()["access_token"] == "tok-short-1"
    finally:
        stop.set()
        worker.join(timeout=3.0)


def test_wait_for_desktop_returns_immediately_when_fresh_grant_written_before_entry(
    isolated_dpapi: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Probe 5A regression: _wait_for_desktop returns immediately if desktop wrote fresh grant right before entry."""
    from backend.cloud import policy

    monkeypatch.setenv("EXAMNOTEBOOK_CLOUD", "1")
    monkeypatch.setattr(policy, "CLOUD", True)
    monkeypatch.setattr(policy, "PERSONAL", True)
    monkeypatch.setenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX", "1")
    monkeypatch.setattr(subscription, "DESKTOP_WAIT_TIMEOUT_SECONDS", 2.0)

    gen = uuid.uuid4().hex
    _write_dpapi(
        _make_record(
            sub="alice",
            generation=gen,
            access_token="tok-expired",
            refresh_token="ref-expired",
            expires_at=time.time() - 60.0,
        )
    )

    with subscription.bind_request_login(desktop_reader=True):
        initial = subscription.grant()
        assert isinstance(initial, subscription._WaitingForDesktop)
        expected = subscription.login_key(initial)

        # Desktop finishes renewal and writes fresh valid grant BEFORE _wait_for_desktop starts!
        _write_dpapi(
            _make_record(
                sub="alice",
                generation=gen,
                access_token="tok-fresh-already-written",
                refresh_token="ref-fresh",
                expires_at=time.time() + 3600.0,
            )
        )

        t0 = time.monotonic()
        resolved = asyncio.run(subscription._wait_for_desktop(expected))
        elapsed = time.monotonic() - t0

    assert resolved["access_token"] == "tok-fresh-already-written"
    assert elapsed < 0.5, f"Expected immediate return (<0.5s), took {elapsed:.3f}s"


# ---------------------------------------------------------------------------
# 3. maintain_subscription Daemon Regression: 5-min Proactive, Backoff, Terminal
# ---------------------------------------------------------------------------


def test_maintain_subscription_proactive_5min_transient_backoff_and_terminal_stop(
    isolated_dpapi: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proactive ~5 min trigger; transient 504 retries with backoff and succeeds; terminal 401 stops."""
    assert subscription.PROACTIVE_RENEW_WINDOW_SECONDS == 300.0
    assert subscription.DESKTOP_WAIT_TIMEOUT_SECONDS > 15.0
    assert sidecar._RENEW_BACKOFF_SECONDS == (5.0, 15.0, 30.0, 60.0)

    clock = {"now": 1_800_000_000.0}
    monkeypatch.setattr(subscription.time, "time", lambda: clock["now"])
    monkeypatch.setattr(sidecar.time, "time", lambda: clock["now"])
    monkeypatch.setattr(sidecar, "_MAINTAIN_POLL_INTERVAL_SECONDS", 0.03)
    monkeypatch.setattr(sidecar, "_RENEW_BACKOFF_SECONDS", (0.04, 0.06, 0.08, 0.1))

    gen = uuid.uuid4().hex
    _write_dpapi(
        _make_record(
            sub="alice",
            generation=gen,
            access_token="tok-initial",
            refresh_token="ref-initial",
            expires_at=clock["now"] + 350.0,  # > 300s: must NOT refresh yet!
        )
    )

    attempts: list[str] = []

    def fake_renew(url: str, **kwargs) -> httpx.Response:
        attempts.append(str(kwargs["data"]["refresh_token"]))
        if len(attempts) <= 2:
            # First two attempts hit transient 504 timeout -> must backoff & retry, NEVER permanently stall!
            raise httpx.ReadTimeout("transient 504")
        return httpx.Response(
            200,
            json={
                "access_token": "tok-renewed",
                "refresh_token": "ref-renewed",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": siwc.SCOPE,
            },
        )

    monkeypatch.setattr(httpx, "post", fake_renew)

    stop = threading.Event()
    worker = threading.Thread(target=sidecar.maintain_subscription, args=(stop,), daemon=True)
    worker.start()
    try:
        # Outside 5-minute window (+350s): zero renewals
        time.sleep(0.15)
        assert attempts == []

        # Advance synthetic clock into the 5-minute proactive window (+290s remaining, still > +30s!)
        clock["now"] += 60.0
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            reg = siwc.registration()
            if reg.get("access_token") == "tok-renewed":
                break
            time.sleep(0.03)
        assert siwc.registration()["access_token"] == "tok-renewed"
        assert len(attempts) == 3  # 2 transient failures + 1 success!

        # Verify subsequent steady-state does not spin or re-trigger
        time.sleep(0.15)
        assert len(attempts) == 3

        # Now test terminal AuthorizationRequired (invalid_grant): must attempt ONCE and stop!
        terminal_attempts: list[int] = []

        def terminal_post(url: str, **kwargs) -> httpx.Response:
            terminal_attempts.append(1)
            return httpx.Response(400, json={"error": "invalid_grant"})

        monkeypatch.setattr(httpx, "post", terminal_post)
        _write_dpapi(
            _make_record(
                sub="alice",
                generation=uuid.uuid4().hex,
                access_token="tok-term",
                refresh_token="ref-term",
                expires_at=clock["now"] + 100.0,
            )
        )
        deadline = time.monotonic() + 2.0
        while not terminal_attempts and time.monotonic() < deadline:
            time.sleep(0.03)
        time.sleep(0.25)
        assert len(terminal_attempts) == 1
        assert "access_token" not in siwc.registration()
    finally:
        stop.set()
        worker.join(timeout=3.0)


def test_maintain_subscription_checks_stat_before_retry_and_skips_when_updated_externally(
    isolated_dpapi: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If registration.dpapi is updated before backoff retry, sidecar inspects file instead of blind retry."""
    monkeypatch.setattr(sidecar, "_MAINTAIN_POLL_INTERVAL_SECONDS", 0.03)
    monkeypatch.setattr(sidecar, "_RENEW_BACKOFF_SECONDS", (0.25, 0.5))

    gen = uuid.uuid4().hex
    _write_dpapi(_make_record(sub="alice", generation=gen, access_token="tok-1", expires_at=1.0))

    attempts = {"n": 0}
    first_failed = threading.Event()

    def flaky_renew(account):
        attempts["n"] += 1
        first_failed.set()
        raise subscription.Unavailable(503, "transient")

    monkeypatch.setattr(subscription, "renew_local_grant", flaky_renew)

    stop = threading.Event()
    worker = threading.Thread(target=sidecar.maintain_subscription, args=(stop,), daemon=True)
    worker.start()
    try:
        assert first_failed.wait(2.0)
        # External process updates registration.dpapi with a fresh valid token during backoff!
        _write_dpapi(
            _make_record(
                sub="alice",
                generation=gen,
                access_token="tok-external-fresh",
                expires_at=time.time() + 3600.0,
            )
        )
        time.sleep(0.4)
        assert attempts["n"] == 1
    finally:
        stop.set()
        worker.join(timeout=3.0)


# ---------------------------------------------------------------------------
# 4. 401 Batch Early-Stop, 403 No-Clear / No-502, Honest Error Classification
# ---------------------------------------------------------------------------


def test_study_book_401_early_stops_batch_preserves_ready_chapter_and_zero_calls_to_next(
    isolated_dpapi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chapter 1 ready + Chapter 2 hits 401 -> Chapter 3 gets 0 requests, Ch1 stays ready, raises 401."""
    _write_dpapi(_make_record(sub="alice", access_token="tok-active"))
    ws, nb_id, book_id, ch_ids = _seed_book_with_chapters(
        tmp_path, monkeypatch, chapter_count=3, first_ready=True
    )
    llm_calls: list[str] = []

    async def failing_401(target, **kwargs):
        llm_calls.append(kwargs.get("user_prompt", "")[:40])
        raise WorkspaceError(
            401,
            "provider_authorization_required",
            "订阅授权已过期，请在电脑端的桌面应用中重新登录 Codex。",
        )

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", failing_401)

    with ws.lease() as store:
        with pytest.raises(WorkspaceError) as exc_info:
            asyncio.run(
                book_service.compile_all_remaining_chapters(
                    store, nb_id, book_id, book_service.BookCompileAllRequest()
                )
            )
        assert exc_info.value.status == 401
        assert exc_info.value.code == "provider_authorization_required"
        assert "重新登录" in exc_info.value.message
        assert len(llm_calls) == 1  # Strictly 0 requests to chapter 3!
        with store.transaction(write=False) as conn:
            detail = book_service.get_book_detail(conn, nb_id, book_id)
            assert detail.status == "paused_error"
            assert detail.chapters[0].status == "ready"
            assert len(detail.chapters[0].blocks) == 1  # Ready chapter preserved!
            assert detail.chapters[1].status == "failed"
            assert detail.chapters[2].status == "pending"  # Never touched!


def test_403_and_model_restricted_never_clear_local_codex_token_and_never_swallow_to_502(
    isolated_dpapi: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """403 / model restricted preserves local Codex tokens and surfaces 403/422 (never 502)."""
    saved = _write_dpapi(_make_record(sub="alice", access_token="tok-keep", refresh_token="ref-keep"))

    def forbidden_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        return httpx.Response(403, json={"error": "model_not_allowed"})

    orig_run = subscription.run_structured_response

    async def _run_403(**kwargs):
        kwargs["transport"] = httpx.MockTransport(forbidden_upstream)
        return await orig_run(**kwargs)

    monkeypatch.setattr(llm_bridge.subscription, "run_structured_response", _run_403)

    ws, nb_id, book_id, _ = _seed_book_with_chapters(tmp_path, monkeypatch, chapter_count=2)
    with ws.lease() as store:
        with pytest.raises(WorkspaceError) as exc_info:
            asyncio.run(
                book_service.compile_all_remaining_chapters(
                    store, nb_id, book_id, book_service.BookCompileAllRequest()
                )
            )
        assert exc_info.value.status == 403
        assert exc_info.value.code == "provider_forbidden"
        with store.transaction(write=False) as conn:
            detail = book_service.get_book_detail(conn, nb_id, book_id)
            assert detail.chapters[0].status == "failed"
            assert detail.chapters[1].status == "pending"  # Early-stopped, no 2nd chapter request!

    # Local Codex registration MUST remain 100% untouched!
    assert siwc.registration() == saved


def test_blueprint_never_swallows_401_into_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Blueprint planning propagates 401 auth errors instead of falling back to skeleton."""
    from backend.workspace.forge.grounding import CourseEvidenceBundle, GroundedChunk

    async def boom_401(*_a, **_kw):
        raise WorkspaceError(401, "provider_authorization_required", "请重新登录 Codex。")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", boom_401)
    bundle = CourseEvidenceBundle(
        notebook_id="nb1",
        notebook_title="数学",
        effective_difficulty="medium",
        flashcard_daily_new_limit=20,
        source_ids=["s1"],
        source_filenames=["数学.md"],
        conversation_ids=[],
        chunks=[GroundedChunk("s1", "数学.md", "第一节", "一次函数的斜率表示变化率。")],
        conversation_excerpts=[],
        has_past_exam_hint=False,
        past_exam_excerpt="",
    )
    target = llm_bridge.ForgeRuntimeTarget(kind="codex_siwc", model_id="gpt-6.3-astra", display_label="Codex")
    with pytest.raises(WorkspaceError) as exc_info:
        asyncio.run(
            blueprint_service.generate_quiz_blueprint(
                bundle,
                forge_models.QuizCreateRequest(mode="instant", counts={"single_choice": 5}),
                "小测",
                target,
            )
        )
    assert exc_info.value.status == 401
    assert exc_info.value.code == "provider_authorization_required"


def test_honest_error_classification_heartbeat_timeout_truncation_incomplete_and_eof() -> None:
    """Heartbeats never extend overall_timeout; max_output_tokens vs incomplete vs EOF stay distinct."""
    account = _make_record(access_token="tok-class")
    secret_reasoning = "SECRET_RAW_REASONING_CHAIN_DO_NOT_PERSIST"

    # 1. Heartbeat SSE comments must NEVER silently extend overall_timeout
    def heartbeat_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _HeartbeatOnlyStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.created"})
                yield _sse_event({"type": "response.reasoning_summary_text.delta", "delta": secret_reasoning})
                for _ in range(50):
                    await asyncio.sleep(0.05)
                    yield b": keep-alive\n\n"

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_HeartbeatOnlyStream())

    stats: dict[str, Any] = {}
    t0 = time.monotonic()
    with pytest.raises(subscription.Unavailable) as hb_exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "hb"}],
                instructions="sys",
                account=account,
                transport=httpx.MockTransport(heartbeat_upstream),
                overall_timeout=0.35,
                request_timeout=0.30,
                stream_stats_out=stats,
            )
        )
    elapsed = time.monotonic() - t0
    assert hb_exc.value.status == 504
    assert elapsed < 1.2
    assert "总时长上限" in str(hb_exc.value)
    assert secret_reasoning not in str(hb_exc.value)
    assert secret_reasoning not in json.dumps(stats, ensure_ascii=False)

    # 2. response.incomplete with reason == "max_output_tokens" -> OutputTruncated
    def truncated_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _TruncStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.reasoning_summary_text.delta", "delta": secret_reasoning})
                yield _sse_event({"type": "response.output_text.delta", "delta": "正文片段"})
                yield _sse_event(
                    {
                        "type": "response.incomplete",
                        "response": {"incomplete_details": {"reason": "max_output_tokens"}},
                    }
                )

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_TruncStream())

    with pytest.raises(subscription.OutputTruncated) as trunc_exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "trunc"}],
                instructions="sys",
                account=account,
                transport=httpx.MockTransport(truncated_upstream),
            )
        )
    assert "长度上限" in str(trunc_exc.value) and "截断" in str(trunc_exc.value)
    assert secret_reasoning not in str(trunc_exc.value)

    # 3. response.incomplete with non-length reason -> NOT OutputTruncated!
    def incomplete_other_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _OtherIncomplete(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event(
                    {
                        "type": "response.incomplete",
                        "response": {"incomplete_details": {"reason": "content_filter"}},
                    }
                )

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_OtherIncomplete())

    with pytest.raises(subscription.Unavailable) as inc_exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "inc"}],
                instructions="sys",
                account=account,
                transport=httpx.MockTransport(incomplete_other_upstream),
            )
        )
    assert not isinstance(inc_exc.value, subscription.OutputTruncated)
    assert "未完成状态" in str(inc_exc.value) and "长度上限" not in str(inc_exc.value)

    # 4. Stream premature disconnect -> distinct disconnect message, zero raw reasoning leak
    def eof_upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _EofStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.reasoning_summary_text.delta", "delta": secret_reasoning})
                yield _sse_event({"type": "response.output_text.delta", "delta": "半截正文"})

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_EofStream())

    with pytest.raises(subscription.Unavailable) as eof_exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "eof"}],
                instructions="sys",
                account=account,
                transport=httpx.MockTransport(eof_upstream),
            )
        )
    assert not isinstance(eof_exc.value, subscription.OutputTruncated)
    assert "中途断开" in str(eof_exc.value) and "4 字" in str(eof_exc.value)
    assert secret_reasoning not in str(eof_exc.value)

    # 5. Forge llm_bridge maps OutputTruncated -> forge_output_truncated & upstream 401 -> provider_authorization_required
    orig_run = subscription.run_structured_response

    async def _run_trunc(**kwargs):
        kwargs["transport"] = httpx.MockTransport(truncated_upstream)
        kwargs["account"] = account
        return await orig_run(**kwargs)

    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc", model_id="gpt-6.3-astra", display_label="Codex"
    )
    orig_attr = llm_bridge.subscription.run_structured_response
    llm_bridge.subscription.run_structured_response = _run_trunc
    try:
        with pytest.raises(WorkspaceError) as forge_trunc:
            asyncio.run(
                llm_bridge.call_forge_llm_with_runtime(
                    target, system_instructions="sys", user_prompt="hi"
                )
            )
        assert forge_trunc.value.status == 502
        assert forge_trunc.value.code == "forge_output_truncated"
        assert "长度上限" in forge_trunc.value.message
    finally:
        llm_bridge.subscription.run_structured_response = orig_attr


def test_verifier_and_batch_services_propagate_401_early_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifier stages and multi-paper exam batch immediately stop on 401 without extra LLM calls."""
    from backend.workspace.forge import exam_service, verifier_service

    calls = {"n": 0}

    async def boom_401(*_a, **_kw):
        calls["n"] += 1
        raise WorkspaceError(401, "provider_authorization_required", "请重新登录 Codex。")

    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", boom_401)
    target = llm_bridge.ForgeRuntimeTarget(kind="codex_siwc", model_id="gpt-6.3-astra", display_label="Codex")

    # Verifier L3 quiz blind critic propagates 401 instead of swallowing
    q = forge_models.QuizQuestion(
        index=0,
        type="single_choice",
        stem="1+1=?",
        options=["A. 1", "B. 2"],
        answer="B",
        explanation="2",
        knowledge_point="加法",
    )
    with pytest.raises(WorkspaceError) as exc_v:
        asyncio.run(
            verifier_service._run_l3_blind_critic_quiz(
                [q], target, verifier_service.VerificationOutcome(quality_mode="deep")
            )
        )
    assert exc_v.value.status == 401
    assert exc_v.value.code == "provider_authorization_required"
    assert calls["n"] == 1

    # Multi-paper exam batch stops at paper 1 (paper 2 gets 0 calls)
    paper_calls = {"n": 0}

    async def fail_paper_401(*_a, **_kw):
        paper_calls["n"] += 1
        raise WorkspaceError(401, "provider_authorization_required", "请重新登录 Codex。")

    monkeypatch.setattr(exam_service, "create_exam_paper", fail_paper_401)
    with pytest.raises(WorkspaceError) as exc_e:
        asyncio.run(
            exam_service.create_exam_papers_batch(
                None,  # type: ignore[arg-type]
                "nb1",
                forge_models.ExamPaperCreateRequest(paper_count=3),
            )
        )
    assert exc_e.value.status == 401
    assert paper_calls["n"] == 1

