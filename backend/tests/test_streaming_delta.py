"""Tests for incremental JSON markdown streaming extraction and SSE delta delivery."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import app as fastapi_app
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge.embeddings import DISABLE_EMBEDDINGS_ENV
from backend.workspace.knowledge.stream_parser import MarkdownJsonStreamExtractor

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1:8146",
    "X-ExamNotebook-Action": "workspace",
}


def test_markdown_stream_extractor_handles_v2_splits_escapes_and_surrogates():
    raw_json = (
        '{"parts":['
        '{"origin":"course","markdown":"第一段：需求法则 \\"P\\" 与 \\\\frac{a}{b}\\n第二行 \\u4e2d\\u6587 \\ud83d\\udcc8","citation_ids":["S1"]},'
        '{"origin":"general","markdown":"补充解释内容。","citation_ids":[]}'
        "]}"
    )

    # Feed 1 character at a time to stress every escape/surrogate boundary.
    extractor = MarkdownJsonStreamExtractor()
    pieces: list[str] = []
    for ch in raw_json:
        piece = extractor.feed(ch)
        if piece:
            pieces.append(piece)

    combined = "".join(pieces)
    assert combined == (
        '第一段：需求法则 "P" 与 \\frac{a}{b}\n第二行 中文 📈\n\n补充解释内容。'
    )
    assert '"origin"' not in combined
    assert '"citation_ids"' not in combined


def test_markdown_stream_extractor_handles_v3_mixed_blocks_without_leaking_json():
    v3_payload = {
        "blocks": [
            {
                "kind": "markdown",
                "origin": "course",
                "basis": "course_excerpt",
                "markdown": "## 核心结论\n需求弹性越小，税负越重。",
                "citation_ids": ["S1"],
            },
            {
                "kind": "chart",
                "chart_type": "bar",
                "title": "税负分担比例",
                "data_origin": "course",
                "citation_ids": ["S1"],
                "categories": ["买方", "卖方"],
                "series": [{"name": "税负", "values": [60, 40]}],
            },
            {
                "kind": "markdown",
                "origin": "course",
                "basis": "course_derived",
                "markdown": "结合图例可知买方承担 60%。",
                "citation_ids": ["S1"],
            },
        ]
    }
    raw_json = json.dumps(v3_payload, ensure_ascii=False)
    extractor = MarkdownJsonStreamExtractor()
    # Feed in irregular chunks (size 7)
    emitted = "".join(
        extractor.feed(raw_json[i : i + 7]) for i in range(0, len(raw_json), 7)
    )
    assert emitted == "## 核心结论\n需求弹性越小，税负越重。\n\n结合图例可知买方承担 60%。"
    assert "税负分担比例" not in emitted
    assert "course_excerpt" not in emitted


def _parse_sse_events(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    event_name = ""
    data_lines: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            if event_name and data_lines:
                events.append((event_name, json.loads("\n".join(data_lines))))
            event_name = ""
            data_lines = []
            continue
        if line.startswith("event:"):
            event_name = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())
    return events


def test_responses_turn_streams_incremental_delta_events_before_completed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv(knowledge_provider.WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(DISABLE_EMBEDDINGS_ENV, "1")

    final_draft = {
        "parts": [
            {
                "origin": "course",
                "markdown": "税收归宿由供需弹性相对大小决定：弹性更小的一方承担更多税负 [S1]。",
                "citation_ids": ["S1"],
            }
        ]
    }
    output_text = json.dumps(final_draft, ensure_ascii=False)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"models": [{"slug": "gpt-5-mini-visible", "visibility": "list"}]},
            )
        # Emit incremental response.output_text.delta chunks before response.completed!
        frames: list[str] = []
        for idx in range(0, len(output_text), 11):
            piece = output_text[idx : idx + 11]
            frames.append(
                f"event: response.output_text.delta\n"
                f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': piece}, ensure_ascii=False)}\n\n"
            )
        completed_obj = {
            "type": "response.completed",
            "response": {
                "id": "resp_stream_1",
                "status": "completed",
                "model": "gpt-5-mini-visible",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": output_text}],
                    }
                ],
                "usage": {"input_tokens": 300, "output_tokens": 55},
            },
        }
        frames.append(
            f"event: response.completed\ndata: {json.dumps(completed_obj, ensure_ascii=False)}\n\n"
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(frames).encode("utf-8"),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        httpx.MockTransport(handler),
    )
    monkeypatch.setattr(
        knowledge_provider.subscription,
        "grant",
        lambda: {"access_token": "tok_stream", "account_id": "acct_1", "expires_at": 9_999_999_999},
    )

    with TestClient(fastapi_app, base_url="http://127.0.0.1:8146") as client:
        nb = client.post(
            "/api/v1/notebooks",
            headers=WRITE_HEADERS,
            json={"title": "流式输出验收"},
        ).json()
        conv = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations",
            headers=WRITE_HEADERS,
            json={"title": "流式测试"},
        ).json()
        src = client.post(
            f"/api/v1/notebooks/{nb['id']}/sources",
            headers=WRITE_HEADERS,
            files={
                "file": (
                    "tax.md",
                    "税收归宿由供给弹性与需求弹性的相对大小决定，弹性较小一方承担更重税负。".encode("utf-8"),
                    "text/markdown",
                )
            },
        ).json()
        for _ in range(50):
            sources = client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
            cur = next(s for s in sources if s["id"] == src["id"])
            if cur["index_status"] == "ready":
                break
            time.sleep(0.05)
        assert cur["index_status"] == "ready"

        res = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
            headers=WRITE_HEADERS,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "税收归宿由什么决定？",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "responses",
            },
        )
        assert res.status_code == 200
        events = _parse_sse_events(res.text)
        event_names = [name for name, _ in events]

        assert event_names[0] == "status" and events[0][1]["stage"] == "retrieving"
        assert event_names[1] == "status" and events[1][1]["stage"] == "answering"
        delta_events = [data["text"] for name, data in events if name == "delta"]
        assert len(delta_events) >= 3
        assert "".join(delta_events) == final_draft["parts"][0]["markdown"]
        assert event_names[-2] == "status" and events[-2][1]["stage"] == "saving"
        assert event_names[-1] == "completed"
        asst = events[-1][1]["messages"][1]["content_json"]
        assert asst["parts"][0]["markdown"] == final_draft["parts"][0]["markdown"]
        assert [c["citation_id"] for c in asst["citations"]] == ["S1"]
