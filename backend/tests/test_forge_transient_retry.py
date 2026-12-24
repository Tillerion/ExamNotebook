"""Offline regression tests for item:99 Codex/Forge transient backoff retry, error classification,
sanitized CODEX_DIAG logging, TCP keepalive, and study-book chapter self-healing."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend import subscription
from backend.workspace.common import WorkspaceError
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import book_service, flashcard_service, llm_bridge
from backend.workspace.forge.book_service import (
    BookChapterCompileRequest,
    BookCompileAllRequest,
)
from backend.workspace.forge.models import FlashcardGenerateRequest
from backend.workspace.providers import public_network
from backend.workspace.providers.adapters import HubCompletionResult
from backend.workspace.providers.registry import (
    ProviderCreatePayload,
    ProviderModelEntry,
    SlotUpdateItem,
    create_provider,
    save_capability_slots,
)

_CATALOG = {
    "models": [
        {
            "slug": "gpt-6.2-sol",
            "display_name": "GPT 6.2 Sol",
            "visibility": "list",
            "supported_reasoning_levels": ["low", "medium", "high"],
            "default_reasoning_level": "medium",
            "supports_structured_outputs": True,
        }
    ]
}


def _make_account(*, token: str = "tok-secret-never-log-12345") -> dict[str, Any]:
    return {
        "sub": "user-test-retry",
        "client_id": "client-test-retry",
        "generation": uuid.uuid4().hex,
        "access_token": token,
        "refresh_token": "ref-secret-never-log-99999",
        "expires_at": time.time() + 3600.0,
        "scope": "resource.invoke chatgpt.tokens.use.direct",
    }


def _sse_event(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _completed_sse(output_text: str, model: str = "gpt-6.2-sol") -> bytes:
    return _sse_event(
        {
            "type": "response.completed",
            "response": {
                "id": "resp-ok",
                "model": model,
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": output_text}],
                    }
                ],
                "usage": {"input_tokens": 120, "output_tokens": 80},
            },
        }
    )


def _valid_chapter_json(title: str) -> str:
    return json.dumps(
        {
            "blocks": [
                {
                    "block_type": "intro",
                    "title": f"{title} · 导学",
                    "summary_markdown": f"本节梳理《{title}》的核心概念与推导方法。",
                    "learning_goals": ["理解核心定义", "掌握典型题型"],
                    "prerequisite_hint": "已掌握前序基础章节。",
                    "source_refs": ["算法讲义.md"],
                },
                {
                    "block_type": "concept",
                    "title": f"{title} · 核心精讲",
                    "markdown": f"《{title}》重点在于==分治与复杂度分析==。\n\n### 典型例题\n结合递推式求解时间复杂度。",
                    "key_takeaway": "抓住状态转移与边界条件。",
                    "visual_kind": "none",
                    "visual_code": "",
                    "widget_placeholders": [],
                    "source_refs": ["算法讲义.md"],
                },
                {
                    "block_type": "checkpoint_quiz",
                    "title": "小节自测",
                    "questions": [
                        {
                            "question_type": "single_choice",
                            "stem": f"关于《{title}》，以下哪项正确？",
                            "options": ["A. 边界条件可忽略", "B. 需同时明确递推式与边界"],
                            "answer": "B",
                            "explanation": "递推求解必须具备明确边界条件。",
                        }
                    ],
                    "source_refs": ["算法讲义.md"],
                },
                {
                    "block_type": "flashcards",
                    "title": "记忆卡片",
                    "cards": [
                        {
                            "card_type": "qa",
                            "front": f"《{title}》的核心步骤是什么？",
                            "back": "分解、递归求解、合并并分析复杂度。",
                            "hint": "三步法",
                        }
                    ],
                    "source_refs": ["算法讲义.md"],
                },
            ]
        },
        ensure_ascii=False,
    )


def _seed_book_with_chapters(
    tmp_path: Path,
    *,
    chapter_count: int,
    provider_kind: str = "hub",
) -> tuple[WorkspaceManager, str, str, list[str]]:
    ws = WorkspaceManager(tmp_path / "workspace")
    nb_id = str(uuid.uuid4())
    src_id = str(uuid.uuid4())
    book_id = str(uuid.uuid4())
    now = utc_now()
    chapter_ids: list[str] = []
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO notebooks (
                    id, title, description, subject_category, archived, created_at, updated_at
                ) VALUES (?, '示例测试课程', '测试课程', 'cs', 0, ?, ?)
                """,
                (nb_id, now, now),
            )
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, '算法讲义.md', ?, 'text/markdown', 120, ?, ?, 1, 'ready', 'markdown')
                """,
                (src_id, nb_id, f"test/{src_id}/算法讲义.md", uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":20}', ?)
                """,
                (str(uuid.uuid4()), nb_id, src_id, "分治法、动态规划、贪心策略、图论与摊还分析讲义原文。"),
            )
            if provider_kind == "hub":
                provider = create_provider(
                    conn,
                    ProviderCreatePayload(
                        name="Mock Retry Hub",
                        preset_id="openai",
                        protocol="openai_compat",
                        base_url="https://mock.invalid/v1",
                        api_key="sk-mock-retry",
                        enabled=True,
                        models=[
                            ProviderModelEntry(
                                id="mock-hub-llm",
                                display_name="Mock Hub LLM",
                                enabled=True,
                            )
                        ],
                    ),
                )
                save_capability_slots(
                    conn,
                    [
                        SlotUpdateItem(
                            slot="reasoning",
                            provider_id=provider.id,
                            model_id="mock-hub-llm",
                        )
                    ],
                )
                book_cfg = {
                    "provider_kind": "hub",
                    "provider_id": provider.id,
                    "model": "mock-hub-llm",
                    "widget_mode": "off",
                }
            else:
                book_cfg = {
                    "provider_kind": "codex_siwc",
                    "model": "gpt-6.2-sol",
                    "reasoning_effort": "high",
                    "widget_mode": "off",
                }

            conn.execute(
                """
                INSERT INTO forge_books (
                    id, notebook_id, title, subtitle, depth_preset, status,
                    config_json, meta_json, created_at, updated_at
                ) VALUES (?, ?, '示例测试课程 · 精讲教材', '', 'standard', 'outline_draft', ?, '{}', ?, ?)
                """,
                (book_id, nb_id, json.dumps(book_cfg, ensure_ascii=False), now, now),
            )
            for idx in range(1, chapter_count + 1):
                cid = str(uuid.uuid4())
                chapter_ids.append(cid)
                conn.execute(
                    """
                    INSERT INTO forge_book_chapters (
                        id, book_id, notebook_id, chapter_index, title, goal,
                        key_concepts_json, status, priority_flag, error_message,
                        compiled_model, revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '["核心考点"]', 'pending', 'normal', '', '', 0, ?, ?)
                    """,
                    (
                        cid,
                        book_id,
                        nb_id,
                        idx,
                        f"第{idx}章主题",
                        f"掌握第 {idx} 章核心内容",
                        now,
                        now,
                    ),
                )
    return ws, nb_id, book_id, chapter_ids


# ---------------------------------------------------------------------------
# 1. subscription.py: 5-category error classification + sanitized CODEX_DIAG log
# ---------------------------------------------------------------------------


def test_subscription_error_classification_and_sanitized_codex_diag_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_token = "tok-super-secret-bearer-xyz"
    secret_proxy = "http://alice:hunter2@127.0.0.1:7890"
    secret_reasoning = "SECRET_CHAIN_OF_THOUGHT_DO_NOT_LOG"
    secret_body = "SECRET_RESPONSE_BODY_TEXT"
    secret_path = "C:/Users/private-user/secrets.dpapi"
    account = _make_account(token=secret_token)

    def _assert_diag_sanitized(records: list[logging.LogRecord], expected_kind: str) -> None:
        diag_msgs = [r.getMessage() for r in records if "CODEX_DIAG " in r.getMessage()]
        assert diag_msgs, f"expected CODEX_DIAG log for kind={expected_kind}"
        combined = "\n".join(diag_msgs)
        assert f"kind={expected_kind}" in combined
        for forbidden in (
            secret_token,
            secret_proxy,
            "hunter2",
            secret_reasoning,
            secret_body,
            secret_path,
            "Authorization",
            "Bearer",
        ):
            assert forbidden not in combined

    # 1a. ConnectError -> retryable=True, error_kind="connect_error"
    def connect_fail(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        raise httpx.ConnectError(f"proxy {secret_proxy} failed for {secret_path}")

    with caplog.at_level(logging.WARNING, logger="backend.subscription"):
        caplog.clear()
        with pytest.raises(subscription.Unavailable) as exc:
            asyncio.run(
                subscription.run_structured_response(
                    input_items=[{"role": "user", "content": "hi"}],
                    instructions="sys",
                    account=account,
                    transport=httpx.MockTransport(connect_fail),
                )
            )
    assert exc.value.status == 502
    assert exc.value.retryable is True
    assert exc.value.error_kind == "connect_error"
    assert "连接订阅服务失败" in str(exc.value)
    _assert_diag_sanitized(caplog.records, "connect_error")

    # 1b. RemoteProtocolError / ReadError / WriteError / ProtocolError -> stream_disconnected + progress summary
    for err_cls in (
        httpx.RemoteProtocolError,
        httpx.ReadError,
        httpx.WriteError,
        httpx.ProtocolError,
    ):
        def _mid_stream_drop(req: httpx.Request, _cls=err_cls) -> httpx.Response:
            if req.url.path.endswith("/models"):
                return httpx.Response(200, json=_CATALOG)

            class _DroppingStream(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield _sse_event({"type": "response.reasoning_summary_text.delta", "delta": secret_reasoning})
                    yield _sse_event({"type": "response.output_text.delta", "delta": secret_body})
                    raise _cls(f"peer closed {secret_proxy} {secret_token}")

            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=_DroppingStream(),
            )

        with caplog.at_level(logging.WARNING, logger="backend.subscription"):
            caplog.clear()
            with pytest.raises(subscription.Unavailable) as exc:
                asyncio.run(
                    subscription.run_structured_response(
                        input_items=[{"role": "user", "content": "hi"}],
                        instructions="sys",
                        account=account,
                        transport=httpx.MockTransport(_mid_stream_drop),
                    )
                )
        assert exc.value.status == 502
        assert exc.value.retryable is True
        assert exc.value.error_kind == "stream_disconnected"
        assert "流式连接中途断开" in str(exc.value)
        assert "正文阶段" in str(exc.value)
        assert secret_body not in str(exc.value)
        assert secret_reasoning not in str(exc.value)
        _assert_diag_sanitized(caplog.records, "stream_disconnected")

    # 1c. SSE premature disconnect & response.failed -> retryable=True
    def sse_failed(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _FailedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.created"})
                yield _sse_event({"type": "response.failed"})

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_FailedStream())

    with caplog.at_level(logging.WARNING, logger="backend.subscription"):
        caplog.clear()
        with pytest.raises(subscription.Unavailable) as exc:
            asyncio.run(
                subscription.run_structured_response(
                    input_items=[{"role": "user", "content": "hi"}],
                    instructions="sys",
                    account=account,
                    transport=httpx.MockTransport(sse_failed),
                )
            )
    assert exc.value.retryable is True
    assert exc.value.error_kind == "sse_failed"
    _assert_diag_sanitized(caplog.records, "sse_failed")

    # 1d. Upstream HTTP 502/503 -> retryable=True; 401/403/429 -> retryable=False
    for code, expect_retryable in ((502, True), (503, True), (401, False), (403, False), (429, False)):
        def _http_err(req: httpx.Request, _code=code) -> httpx.Response:
            if req.url.path.endswith("/models"):
                return httpx.Response(200, json=_CATALOG)
            return httpx.Response(_code)

        with pytest.raises(subscription.Unavailable) as exc:
            asyncio.run(
                subscription.run_structured_response(
                    input_items=[{"role": "user", "content": "hi"}],
                    instructions="sys",
                    account=account,
                    transport=httpx.MockTransport(_http_err),
                )
            )
        assert exc.value.retryable is expect_retryable

    # 1e. JSONDecodeError / UnicodeDecodeError / DecodingError -> decode_error + retryable=True
    def bad_json_sse(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _BadJsonStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _sse_event({"type": "response.output_text.delta", "delta": "hello"})
                yield b"data: {corrupted-json\n\n"

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_BadJsonStream())

    with caplog.at_level(logging.WARNING, logger="backend.subscription"):
        caplog.clear()
        with pytest.raises(subscription.Unavailable) as exc:
            asyncio.run(
                subscription.run_structured_response(
                    input_items=[{"role": "user", "content": "hi"}],
                    instructions="sys",
                    account=account,
                    transport=httpx.MockTransport(bad_json_sse),
                )
            )
    assert exc.value.retryable is True
    assert exc.value.error_kind == "decode_error"
    assert "数据帧解析异常" in str(exc.value)
    assert "正文阶段" in str(exc.value)
    _assert_diag_sanitized(caplog.records, "decode_error")

    def bad_utf8_sse(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)

        class _BadUtf8Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"\xff\xfe\xfd"

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_BadUtf8Stream())

    with pytest.raises(subscription.Unavailable) as exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "hi"}],
                instructions="sys",
                account=account,
                transport=httpx.MockTransport(bad_utf8_sse),
            )
        )
    assert exc.value.retryable is True
    assert exc.value.error_kind == "decode_error"

    def httpx_decode_err(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        raise httpx.DecodingError(f"bad gzip {secret_token}")

    with pytest.raises(subscription.Unavailable) as exc:
        asyncio.run(
            subscription.run_structured_response(
                input_items=[{"role": "user", "content": "hi"}],
                instructions="sys",
                account=account,
                transport=httpx.MockTransport(httpx_decode_err),
            )
        )
    assert exc.value.retryable is True
    assert exc.value.error_kind == "decode_error"

    # 1f. KeyError / TypeError -> retryable=False (never masked as transient network noise)
    def key_bug(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=_CATALOG)
        raise KeyError("unexpected_internal_field")

    with caplog.at_level(logging.WARNING, logger="backend.subscription"):
        caplog.clear()
        with pytest.raises(subscription.Unavailable) as exc:
            asyncio.run(
                subscription.run_structured_response(
                    input_items=[{"role": "user", "content": "hi"}],
                    instructions="sys",
                    account=account,
                    transport=httpx.MockTransport(key_bug),
                )
            )
    assert exc.value.retryable is False
    assert exc.value.error_kind == "internal_data_error"
    _assert_diag_sanitized(caplog.records, "internal_data_error")


# ---------------------------------------------------------------------------
# 2. fetch_model_catalog: 2 transient retries + 401/logout/cancel zero-retry
# ---------------------------------------------------------------------------


def test_fetch_model_catalog_transient_retry_and_auth_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subscription, "_CATALOG_TRANSIENT_RETRY_DELAYS", (0.0, 0.0))
    account = _make_account()

    # 2a. Recovers on 3rd attempt after ConnectError + HTTP 503
    calls = {"n": 0}

    def flaky_models(_req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("transient dns/socket")
        if calls["n"] == 2:
            return httpx.Response(503)
        return httpx.Response(200, json=_CATALOG)

    models, _ = asyncio.run(
        subscription.fetch_model_catalog(
            account=account,
            transport=httpx.MockTransport(flaky_models),
        )
    )
    assert calls["n"] == 3
    assert [m.slug for m in models] == ["gpt-6.2-sol"]

    # 2b. 401 -> zero retries
    auth_calls = {"n": 0}

    def unauthorized_models(_req: httpx.Request) -> httpx.Response:
        auth_calls["n"] += 1
        return httpx.Response(401)

    with pytest.raises(subscription.Unavailable) as exc:
        asyncio.run(
            subscription.fetch_model_catalog(
                account=account,
                transport=httpx.MockTransport(unauthorized_models),
            )
        )
    assert exc.value.status == 401
    assert auth_calls["n"] == 1

    # 2c. ProxyError -> zero retries, exact PROXY_MESSAGE
    proxy_calls = {"n": 0}

    def proxy_fail(_req: httpx.Request) -> httpx.Response:
        proxy_calls["n"] += 1
        raise httpx.ProxyError("proxy down")

    with pytest.raises(subscription.Unavailable) as exc:
        asyncio.run(
            subscription.fetch_model_catalog(
                account=account,
                transport=httpx.MockTransport(proxy_fail),
            )
        )
    assert str(exc.value) == subscription.PROXY_MESSAGE
    assert proxy_calls["n"] == 1

    # 2d. Account logout/change between attempts stops retry immediately via _check_current
    logout_calls = {"n": 0}
    check_calls = {"n": 0}

    def _check_then_logout(_acc: Any) -> None:
        check_calls["n"] += 1
        if check_calls["n"] >= 3:
            raise subscription.AuthorizationRequired(subscription.STALE_MESSAGE)

    def drop_models(_req: httpx.Request) -> httpx.Response:
        logout_calls["n"] += 1
        raise httpx.ReadError("reset")

    monkeypatch.setattr(subscription, "_check_current", _check_then_logout)
    monkeypatch.setattr(subscription, "_check_stream_current", lambda _acc, *_a, **_k: None)
    with pytest.raises(subscription.AuthorizationRequired) as exc:
        asyncio.run(
            subscription.fetch_model_catalog(
                account=account,
                transport=httpx.MockTransport(drop_models),
                _managed=True,
            )
        )
    assert subscription.STALE_MESSAGE in str(exc.value)
    assert logout_calls["n"] == 1

    # 2e. CancelledError during backoff cancels immediately with zero extra requests
    monkeypatch.setattr(subscription, "_CATALOG_TRANSIENT_RETRY_DELAYS", (5.0, 5.0))
    cancel_calls = {"n": 0}
    first_done = asyncio.Event()

    async def _run_cancel() -> None:
        def _fail_once(_req: httpx.Request) -> httpx.Response:
            cancel_calls["n"] += 1
            first_done.set()
            raise httpx.ConnectError("temporary")

        task = asyncio.create_task(
            subscription.fetch_model_catalog(
                account=account,
                transport=httpx.MockTransport(_fail_once),
            )
        )
        await asyncio.wait_for(first_done.wait(), timeout=2.0)
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    t0 = time.monotonic()
    asyncio.run(_run_cancel())
    assert cancel_calls["n"] == 1
    assert time.monotonic() - t0 < 1.5


# ---------------------------------------------------------------------------
# 3. public_network.py: TCP SO_KEEPALIVE + graceful degradation
# ---------------------------------------------------------------------------


def test_public_network_tcp_keepalive_and_graceful_fallback() -> None:
    class _FakeSocket:
        def __init__(self, *, fail_ioctl: bool = False) -> None:
            self.sockopts: list[tuple[Any, ...]] = []
            self.ioctls: list[tuple[Any, ...]] = []
            self.fail_ioctl = fail_ioctl

        def setsockopt(self, *args: Any) -> None:
            self.sockopts.append(args)

        def ioctl(self, *args: Any) -> None:
            if self.fail_ioctl:
                raise OSError("unsupported")
            self.ioctls.append(args)

    sock = _FakeSocket()
    assert public_network._enable_tcp_keepalive(sock) is True
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in sock.sockopts
    if hasattr(socket, "SIO_KEEPALIVE_VALS"):
        assert (socket.SIO_KEEPALIVE_VALS, (1, 30_000, 10_000)) in sock.ioctls

    # Wrapper without .ioctl() (mirrors asyncio.trsock.TransportSocket) delegates to ._sock.ioctl()
    class _TransportSocketWrapper:
        def __init__(self, inner: _FakeSocket) -> None:
            self._sock = inner

        def setsockopt(self, *args: Any) -> None:
            self._sock.setsockopt(*args)

    wrapped_inner = _FakeSocket()
    wrapped = _TransportSocketWrapper(wrapped_inner)
    assert not hasattr(wrapped, "ioctl")
    assert public_network._enable_tcp_keepalive(wrapped) is True
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in wrapped_inner.sockopts
    if hasattr(socket, "SIO_KEEPALIVE_VALS"):
        assert (socket.SIO_KEEPALIVE_VALS, (1, 30_000, 10_000)) in wrapped_inner.ioctls

    # Real asyncio TransportSocket over loopback applies SO_KEEPALIVE & SIO_KEEPALIVE_VALS without error
    async def _verify_real_loopback_transport_socket() -> None:
        async def _noop_handler(
            _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(_noop_handler, "127.0.0.1", 0)
        try:
            port = server.sockets[0].getsockname()[1]
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                tr_sock = writer.get_extra_info("socket")
                assert tr_sock is not None
                assert public_network._enable_tcp_keepalive(tr_sock) is True
                assert tr_sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0
                if hasattr(socket, "SIO_KEEPALIVE_VALS"):
                    raw_sock = tr_sock if hasattr(tr_sock, "ioctl") else getattr(tr_sock, "_sock", None)
                    assert raw_sock is not None and hasattr(raw_sock, "ioctl")
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_verify_real_loopback_transport_socket())

    # Graceful fallback when ioctl fails
    sock_fallback = _FakeSocket(fail_ioctl=True)
    assert public_network._enable_tcp_keepalive(sock_fallback) is True

    # Graceful fallback on broken socket
    class _BrokenSocket:
        def setsockopt(self, *_args: Any) -> None:
            raise OSError("broken")

    assert public_network._enable_tcp_keepalive(_BrokenSocket()) is False

    # PublicAsyncTransport keeps max_keepalive_connections=0 and wraps network backend
    transport = public_network.PublicAsyncTransport(configured=False)
    try:
        assert transport._pool._max_keepalive_connections == 0
        assert isinstance(
            transport._pool._network_backend,
            public_network._KeepaliveAsyncNetworkBackend,
        )
    finally:
        asyncio.run(transport.aclose())


# ---------------------------------------------------------------------------
# 4. llm_bridge: transient retry + stage feedback + ALL blacklist zero-retry
# ---------------------------------------------------------------------------


def test_llm_bridge_codex_and_hub_transient_retry_with_stage_feedback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)

    # 4a. Codex SIWC: 2 transient disconnects -> 3rd succeeds + stage messages emitted
    codex_calls = {"n": 0}

    async def flaky_codex(**kwargs: Any) -> subscription.ResponsesResult:
        codex_calls["n"] += 1
        if codex_calls["n"] == 1:
            raise subscription.Unavailable(
                502,
                "订阅服务流式连接中途断开（正文阶段，已接收 120 字），请重试。",
                retryable=True,
                error_kind="stream_disconnected",
            )
        if codex_calls["n"] == 2:
            raise subscription.Unavailable(
                503,
                "订阅服务暂不可用。",
                retryable=True,
                error_kind="http_503",
            )
        return subscription.ResponsesResult(
            model="gpt-6.2-sol",
            output_text='{"ok": true}',
            elapsed_ms=50,
            input_tokens=10,
            output_tokens=10,
        )

    monkeypatch.setattr(subscription, "run_structured_response", flaky_codex)
    stages: list[tuple[str, str, int, str]] = []
    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc", model_id="gpt-6.2-sol", display_label="Codex · gpt-6.2-sol"
    )
    with llm_bridge.bind_forge_stream_progress(
        lambda st, lbl, pct, mdl: stages.append((st, lbl, pct, mdl))
    ):
        res = asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
            )
        )
    assert res.text == '{"ok": true}'
    assert res.attempts_used == 3
    assert codex_calls["n"] == 3
    labels = [s[1] for s in stages]
    assert any("第 1/2 次" in lbl for lbl in labels)
    assert any("第 2/2 次" in lbl for lbl in labels)

    # 4b. Codex exhausted retries attaches retry_attempts=2
    exhaust_calls = {"n": 0}

    async def always_drop(**_kwargs: Any) -> subscription.ResponsesResult:
        exhaust_calls["n"] += 1
        raise subscription.Unavailable(
            502,
            "订阅服务流式连接中途断开（深度思考阶段，已思考 500 字），请重试。",
            retryable=True,
            error_kind="stream_disconnected",
        )

    monkeypatch.setattr(subscription, "run_structured_response", always_drop)
    with pytest.raises(WorkspaceError) as exc:
        asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
            )
        )
    assert exhaust_calls["n"] == 3
    assert exc.value.status == 502
    assert getattr(exc.value, "retry_attempts", 0) == 2

    # 4c. Provider Hub: provider_stream_interrupted & 503 transient recover on 3rd try
    hub_calls = {"n": 0}

    async def flaky_hub(*_args: Any, **_kwargs: Any) -> HubCompletionResult:
        hub_calls["n"] += 1
        if hub_calls["n"] == 1:
            raise WorkspaceError(502, "provider_stream_interrupted", "模型回复在完成前中断，请重试。")
        if hub_calls["n"] == 2:
            raise WorkspaceError(503, "provider_unavailable", "模型厂商「Test」服务暂不可用（HTTP 503）。")
        return HubCompletionResult(
            provider_id="p1",
            provider_name="Mock Hub",
            model="mock-llm",
            output_text='{"ok": true}',
            web_citations=(),
            elapsed_ms=30,
            input_tokens=10,
            output_tokens=10,
        )

    monkeypatch.setattr(llm_bridge, "run_hub_completion", flaky_hub)
    hub_target = llm_bridge.ForgeRuntimeTarget(
        kind="hub", cfg=object(), model_id="mock-llm", display_label="Mock Hub · mock-llm"
    )
    res_hub = asyncio.run(
        llm_bridge.call_forge_llm_with_runtime(
            hub_target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
        )
    )
    assert res_hub.attempts_used == 3
    assert hub_calls["n"] == 3


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: subscription.AuthorizationRequired(subscription.SIGN_IN_MESSAGE),
        lambda: subscription.AuthorizationRequired(subscription.STALE_MESSAGE),
        lambda: subscription.Unavailable(401, "未授权"),
        lambda: subscription.Unavailable(403, "无权限"),
        lambda: subscription.Unavailable(422, "所选模型不可用"),
        lambda: subscription.Unavailable(429, "触发限流"),
        lambda: subscription.Unavailable(402, "余额不足"),
        lambda: subscription.OutputTruncated(502, "输出达到长度上限被截断"),
        lambda: subscription.ProtocolViolation(502, "模型回复包含工具调用"),
        lambda: subscription.Unavailable(502, subscription.PROXY_MESSAGE),
        lambda: subscription.Unavailable(
            504, "达到总时长上限", retryable=False, error_kind="overall_timeout"
        ),
        lambda: asyncio.CancelledError(),
    ],
)
def test_llm_bridge_codex_blacklist_strictly_zero_retries(
    monkeypatch: pytest.MonkeyPatch, exc_factory: Any
) -> None:
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    calls = {"n": 0}

    async def fail_once(**_kwargs: Any) -> subscription.ResponsesResult:
        calls["n"] += 1
        raise exc_factory()

    monkeypatch.setattr(subscription, "run_structured_response", fail_once)
    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc", model_id="gpt-6.2-sol", display_label="Codex"
    )
    with pytest.raises((WorkspaceError, asyncio.CancelledError)):
        asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
            )
        )
    assert calls["n"] == 1


@pytest.mark.parametrize(
    "hub_exc",
    [
        WorkspaceError(401, "provider_authorization_required", "鉴权失败"),
        WorkspaceError(403, "provider_forbidden", "禁止访问"),
        WorkspaceError(422, "model_selection_invalid", "模型不可用"),
        WorkspaceError(422, "forge_model_required", "未选模型"),
        WorkspaceError(429, "provider_rate_limited", "触发限流"),
        WorkspaceError(402, "provider_rate_limited", "余额不足"),
        WorkspaceError(502, "forge_output_truncated", "输出被截断"),
        WorkspaceError(503, "provider_unavailable", "模型厂商「X」当前已禁用。"),
    ],
)
def test_llm_bridge_hub_blacklist_strictly_zero_retries(
    monkeypatch: pytest.MonkeyPatch, hub_exc: WorkspaceError
) -> None:
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    calls = {"n": 0}

    async def fail_hub(*_args: Any, **_kwargs: Any) -> HubCompletionResult:
        calls["n"] += 1
        raise hub_exc

    monkeypatch.setattr(llm_bridge, "run_hub_completion", fail_hub)
    target = llm_bridge.ForgeRuntimeTarget(
        kind="hub", cfg=object(), model_id="mock-llm", display_label="Mock Hub"
    )
    with pytest.raises(WorkspaceError):
        asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
            )
        )
    assert calls["n"] == 1


def test_llm_bridge_budget_guard_and_cancel_during_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)
    target = llm_bridge.ForgeRuntimeTarget(
        kind="codex_siwc", model_id="gpt-6.2-sol", display_label="Codex"
    )

    # 4d. Budget guard stops retry when remaining < 60s (total 300s, elapsed 250s -> remaining 50s)
    fake_now = {"t": 1000.0}
    monkeypatch.setattr(llm_bridge.time, "monotonic", lambda: fake_now["t"])
    calls = {"n": 0}

    async def slow_then_drop(**_kwargs: Any) -> subscription.ResponsesResult:
        calls["n"] += 1
        fake_now["t"] += 250.0  # remaining 50s < 60s and elapsed > 75%
        raise subscription.Unavailable(
            502, "断流", retryable=True, error_kind="stream_disconnected"
        )

    monkeypatch.setattr(subscription, "run_structured_response", slow_then_drop)
    with pytest.raises(WorkspaceError):
        asyncio.run(
            llm_bridge.call_forge_llm_with_runtime(
                target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
            )
        )
    assert calls["n"] == 1

    # 4e. Budget guard passes reduced remaining timeout to next attempt
    fake_now["t"] = 2000.0
    seen_timeouts: list[float] = []

    async def drop_once_then_ok(**kwargs: Any) -> subscription.ResponsesResult:
        seen_timeouts.append(float(kwargs["overall_timeout"]))
        if len(seen_timeouts) == 1:
            fake_now["t"] += 120.0  # 180s left (>= 60s and 40% < 75%)
            raise subscription.Unavailable(
                502, "断流", retryable=True, error_kind="stream_disconnected"
            )
        return subscription.ResponsesResult(
            model="gpt-6.2-sol", output_text='{"ok": true}', elapsed_ms=10, input_tokens=1, output_tokens=1
        )

    monkeypatch.setattr(subscription, "run_structured_response", drop_once_then_ok)
    res = asyncio.run(
        llm_bridge.call_forge_llm_with_runtime(
            target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
        )
    )
    assert res.attempts_used == 2
    assert seen_timeouts == [300.0, 180.0]

    # 4f. CancelledError during backoff sleep cancels immediately without second outbound call
    monkeypatch.undo()
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (5.0, 5.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)
    cancel_calls = {"n": 0}
    failed_once = asyncio.Event()

    async def _run_cancel_backoff() -> None:
        async def _drop_once(**_kwargs: Any) -> subscription.ResponsesResult:
            cancel_calls["n"] += 1
            failed_once.set()
            raise subscription.Unavailable(
                502, "断流", retryable=True, error_kind="stream_disconnected"
            )

        monkeypatch.setattr(subscription, "run_structured_response", _drop_once)
        task = asyncio.create_task(
            llm_bridge.call_forge_llm_with_runtime(
                target, system_instructions="sys", user_prompt="prompt", timeout_seconds=300.0
            )
        )
        await asyncio.wait_for(failed_once.wait(), timeout=2.0)
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    t0 = time.monotonic()
    asyncio.run(_run_cancel_backoff())
    assert cancel_calls["n"] == 1
    assert time.monotonic() - t0 < 1.5


# ---------------------------------------------------------------------------
# 5. 16-chapter study book end-to-end recovery + continuous outage circuit breaker
#    + single-chapter JSON format self-healing & retry prefix error_message
# ---------------------------------------------------------------------------


def test_study_book_16_chapters_recovers_from_drops_and_trips_breaker_on_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)
    monkeypatch.setattr(llm_bridge, "is_responses_available", lambda: True)
    monkeypatch.setattr(book_service.llm_bridge, "is_responses_available", lambda: True)

    # 5a. 16-chapter book: chapters 3, 8, 13 hit 1-2 transient stream drops -> completes in ONE pass
    ws, nb_id, book_id, _ch_ids = _seed_book_with_chapters(
        tmp_path / "recover16", chapter_count=16, provider_kind="codex_siwc"
    )
    drop_plan = {3: 1, 8: 2, 13: 2}
    attempts_per_chapter: dict[int, int] = {}

    async def flaky_16_codex(**kwargs: Any) -> subscription.ResponsesResult:
        prompt = str(kwargs["input_items"][0]["content"][0]["text"])
        ch_num = next(i for i in range(16, 0, -1) if f"【当前编写目标】第 {i} 章：" in prompt)
        attempts_per_chapter[ch_num] = attempts_per_chapter.get(ch_num, 0) + 1
        if attempts_per_chapter[ch_num] <= drop_plan.get(ch_num, 0):
            raise subscription.Unavailable(
                502,
                f"订阅服务流式连接中途断开（第 {ch_num} 章正文阶段），请重试。",
                retryable=True,
                error_kind="stream_disconnected",
            )
        return subscription.ResponsesResult(
            model="gpt-6.2-sol",
            output_text=_valid_chapter_json(f"第{ch_num}章主题"),
            elapsed_ms=20,
            input_tokens=50,
            output_tokens=100,
        )

    monkeypatch.setattr(subscription, "run_structured_response", flaky_16_codex)
    with ws.lease() as store:
        detail = asyncio.run(
            book_service.compile_all_remaining_chapters(
                store,
                nb_id,
                book_id,
                BookCompileAllRequest(
                    provider_kind="codex_siwc",
                    model="gpt-6.2-sol",
                    reasoning_effort="high",
                ),
            )
        )
    assert detail.status == "completed"
    assert len(detail.chapters) == 16
    assert all(ch.status == "ready" and not ch.error_message for ch in detail.chapters)
    assert attempts_per_chapter[3] == 2
    assert attempts_per_chapter[8] == 3
    assert attempts_per_chapter[13] == 3
    assert attempts_per_chapter[1] == 1

    # 5b. Continuous outage -> retries exhaust per chapter, error_message prefixed, circuit breaker trips after 2 chapters
    ws_out, nb_out, book_out, ch_out = _seed_book_with_chapters(
        tmp_path / "outage16", chapter_count=16, provider_kind="codex_siwc"
    )
    outage_calls: dict[int, int] = {}

    async def total_outage_codex(**kwargs: Any) -> subscription.ResponsesResult:
        prompt = str(kwargs["input_items"][0]["content"][0]["text"])
        ch_num = next(i for i in range(16, 0, -1) if f"【当前编写目标】第 {i} 章：" in prompt)
        outage_calls[ch_num] = outage_calls.get(ch_num, 0) + 1
        raise subscription.Unavailable(
            502,
            "连接订阅服务失败（请检查网络或代理设置），请重试。",
            retryable=True,
            error_kind="connect_error",
        )

    monkeypatch.setattr(subscription, "run_structured_response", total_outage_codex)
    with ws_out.lease() as store:
        out_detail = asyncio.run(
            book_service.compile_all_remaining_chapters(
                store,
                nb_out,
                book_out,
                BookCompileAllRequest(
                    provider_kind="codex_siwc",
                    model="gpt-6.2-sol",
                ),
            )
        )
    assert out_detail.status == "paused_error"
    assert sorted(outage_calls.keys()) == [1, 2]
    assert outage_calls[1] == 3 and outage_calls[2] == 3
    assert out_detail.chapters[0].status == "failed"
    assert out_detail.chapters[0].error_message.startswith("已自动重试 2 次仍失败：")
    assert "连接订阅服务失败" in out_detail.chapters[0].error_message
    assert out_detail.chapters[2].status == "pending"


def test_study_book_single_chapter_invalid_json_light_retry_and_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)
    ws, nb_id, book_id, ch_ids = _seed_book_with_chapters(
        tmp_path / "fmt_retry", chapter_count=2, provider_kind="hub"
    )

    # First attempt returns malformed JSON (non-truncated), second returns valid chapter -> succeeds
    calls_ch1 = {"n": 0}

    async def malformed_once(*_args: Any, **_kwargs: Any) -> HubCompletionResult:
        calls_ch1["n"] += 1
        text = '{"blocks": []}' if calls_ch1["n"] == 1 else _valid_chapter_json("第1章主题")
        return HubCompletionResult(
            provider_id="p1",
            provider_name="Mock Retry Hub",
            model="mock-hub-llm",
            output_text=text,
            web_citations=(),
            elapsed_ms=15,
            input_tokens=10,
            output_tokens=20,
        )

    monkeypatch.setattr(llm_bridge, "run_hub_completion", malformed_once)
    with ws.lease() as store:
        detail = asyncio.run(
            book_service.compile_book_chapter(
                store, nb_id, book_id, ch_ids[0], BookChapterCompileRequest(force=True)
            )
        )
    assert calls_ch1["n"] == 2
    assert detail.chapters[0].status == "ready"

    # Persistent malformed JSON -> only 1 format retry (2 calls total), error_message shows "已自动重试 1 次仍失败："
    calls_ch2 = {"n": 0}

    async def always_malformed(*_args: Any, **_kwargs: Any) -> HubCompletionResult:
        calls_ch2["n"] += 1
        return HubCompletionResult(
            provider_id="p1",
            provider_name="Mock Retry Hub",
            model="mock-hub-llm",
            output_text='{"blocks": []}',
            web_citations=(),
            elapsed_ms=15,
            input_tokens=10,
            output_tokens=20,
        )

    monkeypatch.setattr(llm_bridge, "run_hub_completion", always_malformed)
    with ws.lease() as store:
        with pytest.raises(WorkspaceError) as exc:
            asyncio.run(
                book_service.compile_book_chapter(
                    store, nb_id, book_id, ch_ids[1], BookChapterCompileRequest(force=True)
                )
            )
        assert exc.value.code == "forge_invalid_model_output"
        assert calls_ch2["n"] == 2
        with store.transaction(write=False) as conn:
            row = conn.execute(
                "SELECT status, error_message FROM forge_book_chapters WHERE id = ?",
                (ch_ids[1],),
            ).fetchone()
            assert row["status"] == "failed"
            assert str(row["error_message"]).startswith("已自动重试 1 次仍失败：")


# ---------------------------------------------------------------------------
# 6. Multi-step Forge (flashcard_service) transient stream drop auto-recovery
# ---------------------------------------------------------------------------


def test_flashcard_service_auto_recovers_from_transient_stream_disconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_BASE_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(llm_bridge, "TRANSIENT_RETRY_JITTER_RATIO", 0.0)
    ws, nb_id, _book_id, _ch_ids = _seed_book_with_chapters(
        tmp_path / "flashcards", chapter_count=1, provider_kind="hub"
    )
    calls = {"n": 0}

    async def flaky_flashcard_hub(*_args: Any, **_kwargs: Any) -> HubCompletionResult:
        calls["n"] += 1
        if calls["n"] == 1:
            raise WorkspaceError(
                502, "provider_stream_interrupted", "模型回复在完成前中断，本次回答未保存，请重试。"
            )
        payload = {
            "cards": [
                {
                    "card_type": "qa",
                    "front": "主定理（Master Theorem）适用什么递推式？",
                    "back": "适用于形如 T(n) = aT(n/b) + f(n) 的分治递推式。",
                    "source_citation": "算法讲义.md",
                    "tags": ["分治"],
                    "hint": "a>=1, b>1",
                },
                {
                    "card_type": "qa",
                    "front": "动态规划的两个核心前提是什么？",
                    "back": "最优子结构与重叠子问题。",
                    "source_citation": "算法讲义.md",
                    "tags": ["动态规划"],
                    "hint": "两个性质",
                },
            ],
            "has_more": False,
        }
        return HubCompletionResult(
            provider_id="p1",
            provider_name="Mock Retry Hub",
            model="mock-hub-llm",
            output_text=json.dumps(payload, ensure_ascii=False),
            web_citations=(),
            elapsed_ms=25,
            input_tokens=40,
            output_tokens=60,
        )

    monkeypatch.setattr(llm_bridge, "run_hub_completion", flaky_flashcard_hub)
    with ws.lease() as store:
        cards = asyncio.run(
            flashcard_service.generate_flashcards_batch(
                store,
                nb_id,
                FlashcardGenerateRequest(count=2, card_types=["qa"]),
            )
        )
    assert calls["n"] == 2
    assert len(cards) == 2
