"""Real backend process for the isolated test. Only external I/O and notebook UUID are fixtures."""

import asyncio
import json
import os
import socket
import uuid
from types import SimpleNamespace

import httpx

from backend.cloud.__main__ import main
from backend.cloud.config import ROOT

# Test processes can never open non-loopback TCP connections.
_connect = socket.socket.connect


def local(sock, address):
    if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
        raise RuntimeError("cloud fixture is offline")
    return _connect(sock, address)


socket.socket.connect = local

if __name__ == "__main__":
    from backend.app import app  # noqa: F401 - configure cloud before installing offline fixtures
    from backend.workspace import notebooks
    from backend.workspace.knowledge import turns
    from backend.workspace.providers import public_network

    user = os.environ["EXAM_ACCOUNT"]
    if os.getenv("FIXTURE_HEARTBEAT") == "1":
        turns.SSE_HEARTBEAT_SECONDS = 0.5
    first_id = iter([uuid.UUID(os.environ["FIXTURE_ID"])])
    notebooks.uuid = SimpleNamespace(uuid4=lambda: next(first_id, uuid.uuid4()))

    def record(kind):
        with (ROOT / (user + ".events")).open("a", encoding="utf-8") as out:
            print(kind, file=out)

    async def service(self, request):
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=[{"tag_name": "v0.9.0-pre", "prerelease": True}])
        if request.url.host == "api.openai.com" and os.getenv("FIXTURE_CODEX"):
            from backend.tests import forge_llm_stub
            from backend.tests.test_batch_b_rich_and_context import _sse_completed

            if os.getenv("FIXTURE_CODEX") != "1":
                record(request.url.path)
            assert request.headers["authorization"] == "Bearer fixture-readonly"
            assert not self.allow_proxy
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {
                                "slug": "fixture-codex",
                                "visibility": "list",
                                "supports_structured_outputs": True,
                            }
                        ]
                    },
                )
            assert request.url.path == "/v1/responses"
            body = json.loads(request.content)
            assert body["model"] == "fixture-codex"
            assert body["tools"] == [] and body["store"] is False
            if "examnotebook_answer" in body["text"]["format"]["name"]:
                record("subscription-chat")
                if os.getenv("FIXTURE_CODEX") == "stream":
                    class SubscriptionStream(httpx.AsyncByteStream):
                        async def __aiter__(self):
                            for part in ('{"parts":[{"origin":"general","markdown":"visible-first', 'late-piece'):
                                value = {"type": "response.output_text.delta", "delta": part}
                                yield ("data: " + json.dumps(value) + "\n\n").encode()
                                record("piece-consumed")
                                for _ in range(400):
                                    if (ROOT / "release-stream").exists():
                                        break
                                    await asyncio.sleep(0.025)
                    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                          stream=SubscriptionStream())
                payload = {
                    "parts": [
                        {
                            "origin": "general",
                            "markdown": "isolated output",
                            "citation_ids": [],
                        }
                    ]
                }
            else:
                record("subscription-forge")
                payload = {"markdown": forge_llm_stub._build_stub_mindmap("")}
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse_completed("fixture-codex", payload),
            )
        assert request.url.host in ("models.example", "search.example")
        assert "cookie" not in request.headers and "x-exam-cloud" not in request.headers
        if request.url.host == "search.example":
            record("web")
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://public.example/a",
                            "title": "item",
                            "content": "result",
                        }
                    ]
                },
            )
        assert request.headers.get("authorization") == "Bearer synthetic-" + user
        data = json.loads(request.content)
        if request.url.path.endswith("embeddings"):
            record("vectors")
            vec = [1.0, 0.0, 0.0] if user == "alice" else [0.0, 1.0, 0.0]
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": vec}
                        for i in range(len(data["input"]))
                    ]
                },
            )
        assert request.url.path.endswith("chat/completions")
        if "独立检索内容" in request.content.decode():
            assert "独立检索内容 " + user in request.content.decode()
            record("retrieved")
        record(
            "native"
            if data["model"] == "sonar"
            else "optional"
            if "web_search_options" in data
            else "chat"
        )
        if (
            "stream-fixture" in request.content.decode()
            and "slow-fixture" not in request.content.decode()
        ):

            class Fragments(httpx.AsyncByteStream):
                async def __aiter__(self):
                    continuous = b"busy-stream-fixture" in request.content
                    delay = 4.3 if b"quiet-stream-fixture" in request.content else 0.6
                    for text in (["first-piece"] + [" tick"] * 120 if continuous
                                 else ("first-piece", " second-piece")):
                        value = {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": text},
                                    "finish_reason": None,
                                }
                            ]
                        }
                        yield ("data: " + json.dumps(value) + "\n\n").encode()
                        if continuous or text == "first-piece" or delay == 0.6:
                            await asyncio.sleep(0.05 if continuous else delay)
                    yield b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, stream=Fragments()
            )
        if "slow-fixture" in request.content.decode():
            record("waiting")
            try:
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                record("cancelled")
                raise
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "fixture " + user}, "finish_reason": "stop"}
                ]
            },
        )

    public_network.PublicAsyncTransport.handle_async_request = service

    if os.getenv("FIXTURE_CODEX") in ("managed", "stream"):
        from backend import subscription
        from desktop.personal_host import configure_subscription_reader

        configure_subscription_reader(app)
        wait = subscription._wait_for_desktop

        async def observe_wait(expected):
            record("waiting")
            return await wait(expected)

        subscription._wait_for_desktop = observe_wait
    elif os.getenv("FIXTURE_CODEX") == "1":
        from backend import subscription

        subscription.grant = lambda: subscription._readonly_account(
            {
                "access_token": "fixture-readonly",
                "refresh_token": "never-export",
                "expires_at": 9999999999,
            }
        )

    import edge_tts

    async def edge_stream(self):
        record("edge-fixture")
        yield {"type": "audio", "data": (bytes.fromhex("fffb9064") + bytes(413)) * 10}

    edge_tts.Communicate.stream = edge_stream
    if os.getenv("EXAM_CLOUD_PROFILE") == "personal":
        from backend.cloud import policy
        from backend.tests import forge_llm_stub as stub
        from backend.workspace.forge import llm_bridge

        async def generate(
            cfg, *, model, instructions, user_prompt, schema_name, **kwargs
        ):
            policy.check_model(cfg, model)
            assert cfg.api_key == "synthetic-alice"
            record("forge")
            await asyncio.sleep(0.3)
            if schema_name == "course_memory_fact_extraction":
                turns = json.loads(user_prompt)["recent_turns"]
                record(f"memory:{model}:{len(turns)}")
                result = json.dumps({"facts": [], "resolved_fact_ids": []})
            elif "Biology interactive_html" in user_prompt:
                result = (
                    "<!doctype html><html><head><title>Biology lab</title></head>"
                    '\n<body><h1>Biology demo</h1>\n<p class="result">Photosynthesis produces oxygen.</p>'
                    "\n<button>Next</button>\n</body></html>"
                )
            elif schema_name == "forge_interactive_quiz":
                result = stub._build_stub_quiz(user_prompt)
            elif schema_name == "forge_flashcards_batch":
                result = stub._build_stub_flashcards(user_prompt)
            elif "Markmap" in instructions or "思维导图" in instructions:
                result = stub._build_stub_mindmap(user_prompt)
            elif "学习报告" in instructions or "报告体裁" in user_prompt:
                result = stub._build_stub_report(user_prompt)
            elif "试卷" in instructions or "命题" in instructions:
                result = stub._build_stub_exam(instructions, user_prompt)
            else:
                result = stub._build_stub_report(user_prompt)
            return SimpleNamespace(
                output_text=result,
                model=model,
                provider_name="Fixture",
                truncated=False,
                finish_reason="stop",
            )

        llm_bridge.run_hub_completion = generate
    main()
