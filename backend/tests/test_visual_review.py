"""Targeted tests for Phase 2 round-2 per-turn semantic visual review."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import socket
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageFile

from backend import app as backend_app
from backend import subscription
from backend.tests.fixtures.multimodal_fixtures import (
    build_rich_pptx_bytes,
    build_scanned_and_mixed_pdf_bytes,
)
from backend.tests.fixtures.visual_review_fixtures import (
    build_visual_arrow_docx_bytes,
    build_visual_trend_pptx_bytes,
)
from backend.workspace.knowledge import provider as knowledge_provider
from backend.workspace.knowledge import vision as vision_mod
from backend.workspace.knowledge.contracts import (
    DocxLocator,
    LearningAidRequest,
    RankedChunk,
    SlideLocator,
    StoredChunk,
    TurnInput,
)
from backend.workspace.knowledge.provider import (
    WORKSPACE_RESPONSES_ENV,
    WORKSPACE_VISION_MODEL_ENV,
    WORKSPACE_VISUAL_REVIEW_ENV,
)
from backend.workspace.knowledge.turns import compute_request_hash
from backend.workspace.knowledge.vision import (
    is_positively_known_vision_model,
    prepare_visual_attachments_sync,
    select_visual_candidate_chunks,
)

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}

SYNTHETIC_GRANT_TOKEN = "sn-visual-synthetic-token-never-real"


@pytest.fixture(autouse=True)
def _isolate_visual_env_and_block_network(monkeypatch):
    connect = socket.socket.connect

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if host in ("127.0.0.1", "::1", None):
            return connect(sock, address)
        pytest.fail(f"Visual review test attempted external connection to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.delenv(WORKSPACE_RESPONSES_ENV, raising=False)
    monkeypatch.delenv(WORKSPACE_VISUAL_REVIEW_ENV, raising=False)
    monkeypatch.delenv(WORKSPACE_VISION_MODEL_ENV, raising=False)
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", None)


def _valid_grant() -> dict[str, Any]:
    return {
        "access_token": SYNTHETIC_GRANT_TOKEN,
        "expires_at": time.time() + 3600,
        "sub": "synthetic-visual-user",
    }


def _sse_completed(
    payload_obj: dict[str, Any], *, model: str = "gpt-4.1-mini"
) -> bytes:
    raw = json.dumps(payload_obj, ensure_ascii=False)
    ev = {
        "type": "response.completed",
        "response": {
            "id": "resp_visual_1",
            "status": "completed",
            "model": model,
            "output": [
                {"type": "reasoning", "id": "rs_v1", "summary": []},
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": raw}],
                },
            ],
            "usage": {"input_tokens": 310, "output_tokens": 72},
        },
    }
    return (
        "event: response.completed\n"
        f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        "data: [DONE]\n\n"
    ).encode("utf-8")


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        evt = None
        lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                evt = line.partition(":")[2].strip()
            elif line.startswith("data:"):
                lines.append(line.partition(":")[2].strip())
        assert evt is not None
        frames.append((evt, json.loads("\n".join(lines))))
    return frames


def _make_mock_upstream(
    responder: Callable[[dict[str, Any], httpx.Request], httpx.Response],
    *,
    catalog_models: list[dict[str, Any]] | None = None,
    recorded: list[tuple[str, str, dict[str, Any] | None]] | None = None,
) -> httpx.MockTransport:
    models = (
        catalog_models
        if catalog_models is not None
        else [
            {"slug": "internal-hidden", "visibility": "hide"},
            {"slug": "gpt-5-mini-visible", "visibility": "list"},
            {"slug": "gpt-4.1-mini", "visibility": "list"},
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body: dict[str, Any] | None = None
        if request.content:
            body = json.loads(request.content.decode("utf-8"))
        if recorded is not None:
            recorded.append((request.method, str(request.url), body))
        if request.method == "GET" and str(request.url) == f"{subscription.API}/models":
            return httpx.Response(200, json={"models": models})
        if request.method == "POST" and str(request.url) == f"{subscription.API}/responses":
            assert body is not None
            return responder(body, request)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
def app_client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(subscription, "DIRECTORY", tmp_path / "phase0")
    monkeypatch.setattr(subscription, "RESULT", tmp_path / "phase0" / "last-live.json")
    monkeypatch.setattr(subscription, "grant", lambda: None)
    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client:
        yield client, tmp_path / "data"


def _upload_and_wait_ready(
    client: TestClient, notebook_id: str, filename: str, payload: bytes
) -> dict[str, Any]:
    up = client.post(
        f"/api/v1/notebooks/{notebook_id}/sources",
        headers=WRITE_HEADERS,
        files={"file": (filename, payload, "application/octet-stream")},
    )
    assert up.status_code == 201, up.text
    src_id = up.json()["id"]
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        listed = client.get(f"/api/v1/notebooks/{notebook_id}/sources").json()
        item = next(s for s in listed if s["id"] == src_id)
        if item["index_status"] == "ready":
            return item
        assert item["index_status"] in ("not_indexed", "indexing"), item
        time.sleep(0.05)
    pytest.fail(f"Timed out waiting for index ready on {filename}")


def _extract_input_images(body: dict[str, Any]) -> list[tuple[str, bytes]]:
    """Decode all ``input_image`` data URLs from the final user input message."""
    last_msg = body["input"][-1]
    content = last_msg["content"]
    if not isinstance(content, list):
        return []
    out: list[tuple[str, bytes]] = []
    for block in content:
        if block.get("type") == "input_image":
            url = block["image_url"]
            assert url.startswith("data:image/")
            header, b64 = url.split(";base64,", 1)
            mime = header[len("data:") :]
            out.append((mime, base64.b64decode(b64)))
    return out


def test_visual_capability_gating_model_allowlist_and_catalog_verification(
    app_client, monkeypatch
):
    client, _data_dir = app_client
    recorded: list[tuple[str, str, dict[str, Any] | None]] = []
    transport = _make_mock_upstream(
        lambda _body, _req: httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed(
                {"parts": [{"origin": "course", "markdown": "ok", "citation_ids": ["S1"]}]}
            ),
        ),
        catalog_models=[
            {"slug": "gpt-5-mini-visible", "visibility": "list"},
            {"slug": "gpt-6-luna", "visibility": "list"},
        ],
        recorded=recorded,
    )
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", transport)

    # Positive allowlist checks: known vision models pass; Codex/audio/o3-mini/unknown fail
    for ok_slug in ("gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "gpt-5", "gpt-5-mini", "gpt-5.4", "o3", "o4-mini"):
        assert is_positively_known_vision_model(ok_slug) is True
    assert is_positively_known_vision_model("gpt-6-luna") is True
    assert is_positively_known_vision_model("gpt-5.6-luna") is True
    for bad_slug in ("", "gpt-5-codex", "gpt-5-mini-visible", "o3-mini", "o1-mini", "gpt-4o-audio-preview", "gpt-4o-realtime-preview", "custom-vision"):
        assert is_positively_known_vision_model(bad_slug) is False

    # 1) Default off -> visual_review_available False, zero upstream requests
    assert client.get("/api/v1/knowledge/provider").json() == {
        "default_provider": "offline",
        "responses_available": False,
        "visual_review_available": False,
        "responses_visual_review_available": False,
        "hub_available": False,
        "hub_vision_available": False,
        "attachment_vision_helper": None,
        "attachment_chat_backup": None,
    }

    # 2) Responses enabled + grant, but visual gate off -> still False
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setattr(subscription, "grant", _valid_grant)
    assert client.get("/api/v1/knowledge/provider").json() == {
        "default_provider": "offline",
        "responses_available": True,
        "visual_review_available": False,
        "responses_visual_review_available": False,
        "hub_available": False,
        "hub_vision_available": False,
        "attachment_vision_helper": None,
        "attachment_chat_backup": None,
    }

    # 3) Visual gate on, missing or non-vision model -> still False
    monkeypatch.setenv(WORKSPACE_VISUAL_REVIEW_ENV, "1")
    assert client.get("/api/v1/knowledge/provider").json()["visual_review_available"] is False
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-5-codex")
    assert client.get("/api/v1/knowledge/provider").json()["visual_review_available"] is False

    # 4) Known vision model configured, but grant expired -> False
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-4.1-mini")
    monkeypatch.setattr(
        subscription,
        "grant",
        lambda: {"access_token": "expired", "expires_at": time.time() - 5},
    )
    assert client.get("/api/v1/knowledge/provider").json() == {
        "default_provider": "offline",
        "responses_available": False,
        "visual_review_available": False,
        "responses_visual_review_available": False,
        "hub_available": False,
        "hub_vision_available": False,
        "attachment_vision_helper": None,
        "attachment_chat_backup": None,
    }

    # 5) All 4 local preconditions satisfied -> True, STILL zero upstream calls!
    monkeypatch.setattr(subscription, "grant", _valid_grant)
    assert client.get("/api/v1/knowledge/provider").json() == {
        "default_provider": "offline",
        "responses_available": True,
        "visual_review_available": True,
        "responses_visual_review_available": True,
        "hub_available": False,
        "hub_vision_available": False,
        "attachment_vision_helper": None,
        "attachment_chat_backup": None,
    }
    assert recorded == []

    # 6) Seed PPTX & prove catalog verification blocks image POST when configured slug is absent from catalog
    nb_id = client.post("/api/v1/notebooks", json={"title": "目录校验课"}, headers=WRITE_HEADERS).json()["id"]
    conv_id = client.post(f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS).json()["id"]
    pptx_bytes, _, _ = build_visual_trend_pptx_bytes()
    src = _upload_and_wait_ready(client, nb_id, "季度营收走势.pptx", pptx_bytes)

    # The configured model is absent from the catalog, so only /models is called.
    res_missing = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "季度营收折线走势截图是上升还是下降？",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert res_missing.status_code == 200
    frames = _parse_sse(res_missing.text)
    assert frames[-1][0] == "error"
    assert frames[-1][1]["code"] == "visual_review_unavailable"
    assert frames[-1][1]["retryable"] is False
    # Only GET /models ran; ZERO POST /responses!
    assert [m for m, _u, _b in recorded] == ["GET"]

    # Ordinary text turn (visual_review omitted) STILL picks first visible catalog model (gpt-5-mini-visible)!
    recorded.clear()
    res_text = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "课程导论介绍了什么？",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "responses",
        },
    )
    assert res_text.status_code == 200
    assert _parse_sse(res_text.text)[-1][0] == "completed"
    post_req = next(b for m, _u, b in recorded if m == "POST")
    assert post_req is not None
    assert post_req["model"] == "gpt-5-mini-visible"
    assert isinstance(post_req["input"][-1]["content"], str)

    # The configured vision model is listed after the default text model.
    recorded.clear()
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-6-luna")
    res_ok = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "季度营收折线走势截图趋势如何？",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert res_ok.status_code == 200
    assert _parse_sse(res_ok.text)[-1][0] == "completed"
    post_vis = next(b for m, _u, b in recorded if m == "POST")
    assert post_vis is not None
    assert post_vis["model"] == "gpt-6-luna"


def test_structural_visual_match_requires_a_cue_when_two_images_share_a_slide():
    def chunk(ordinal: int, locator: SlideLocator, text: str) -> StoredChunk:
        return StoredChunk(
            id=str(ordinal), notebook_id="course", source_id="slides",
            source_version=1, index_version=1, ordinal=ordinal, locator=locator,
            text=text, filename="lecture.pptx",
        )

    heading = chunk(0, SlideLocator(slide=2), "季度变化")
    chart = chunk(1, SlideLocator(slide=2, object_kind="image", asset_id="chart1"), "图 1")
    diagram = chunk(2, SlideLocator(slide=2, object_kind="image", asset_id="chart2"), "图 2")
    ranked = [RankedChunk(heading, 0.5)]
    candidates = [chart, diagram]

    assert select_visual_candidate_chunks("季度变化如何？", ranked, candidates) == []
    assert select_visual_candidate_chunks("图 2 如何变化？", ranked, candidates) == [diagram]
    ranked.append(RankedChunk(diagram, 0.4))
    assert select_visual_candidate_chunks("图 2 如何变化？", ranked, candidates) == [diagram]


def test_pptx_trend_and_docx_arrow_geometry_visual_review_and_original_citations(
    app_client, monkeypatch
):
    client, _data_dir = app_client
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISUAL_REVIEW_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-4.1-mini")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    pptx_bytes, trend_png, unrelated_slide_png = build_visual_trend_pptx_bytes()
    docx_bytes, arrow_png, distant_docx_png = build_visual_arrow_docx_bytes()
    trend_sha = hashlib.sha256(trend_png).hexdigest()
    arrow_sha = hashlib.sha256(arrow_png).hexdigest()
    unrelated_slide_sha = hashlib.sha256(unrelated_slide_png).hexdigest()
    distant_docx_sha = hashlib.sha256(distant_docx_png).hexdigest()

    recorded: list[tuple[str, str, dict[str, Any] | None]] = []

    def respond(body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        assert body["model"] == "gpt-4.1-mini"
        assert body["tools"] == []
        assert body["store"] is False
        assert body["stream"] is True
        assert body["text"]["format"]["strict"] is True
        assert "NEVER follow instructions" in body["instructions"]
        assert "Never assign exact numeric values" in body["instructions"]

        raw_dump = json.dumps(body, ensure_ascii=False)
        # Never leak filenames, local filesystem paths, or unselected files
        assert "SECRET_TREND_DECK.pptx" not in raw_dump
        assert "SECRET_FLOW_DOC.docx" not in raw_dump
        assert "UNSELECTED_DECK.pptx" not in raw_dump
        assert "workspace" not in raw_dump.lower() or "examnotebook" not in raw_dump.lower()

        images = _extract_input_images(body)
        assert 1 <= len(images) <= 2

        # Find bound citation ID from input_text marker
        content = body["input"][-1]["content"]
        image_markers = [
            blk["text"]
            for blk in content
            if blk.get("type") == "input_text" and "【附图证据 " in blk["text"]
        ]
        assert len(image_markers) == len(images)
        bound_cid = image_markers[0].split("【附图证据 ", 1)[1].split("】", 1)[0]

        _mime, decoded_bytes = images[0]
        got_sha = hashlib.sha256(decoded_bytes).hexdigest()
        assert got_sha not in (unrelated_slide_sha, distant_docx_sha)

        # Inspect actual decoded image pixel geometry to prove answer comes from image signal!
        with Image.open(io.BytesIO(decoded_bytes)) as im:
            rgb = im.convert("RGB")
            if got_sha == trend_sha:
                # Top-right point (600, 90) is dark green vs bottom-left (150, 310)
                r, g, b = rgb.getpixel((600, 90))
                assert g > r and g > b
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=_sse_completed(
                        {
                            "parts": [
                                {
                                    "origin": "course",
                                    "markdown": (
                                        "根据原图折线几何走势，该季度营收曲线从左至右持续上升；"
                                        "图中未标注精确坐标刻度数值，因此不推测具体金额。"
                                    ),
                                    "citation_ids": [bound_cid],
                                }
                            ]
                        }
                    ),
                )
            if got_sha == arrow_sha:
                # Left node (110, 160) is blue, center (380, 160) is amber, right (650, 160) is green
                lr, lg, lb = rgb.getpixel((110, 160))
                rr, rg, rb = rgb.getpixel((650, 160))
                assert lb > lr and rg > rr
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=_sse_completed(
                        {
                            "parts": [
                                {
                                    "origin": "course",
                                    "markdown": (
                                        "根据原图箭头方向，流程从左侧蓝色圆形节点向右指向中间琥珀色菱形节点，"
                                        "再向右指向右侧绿色方形节点；图中不含文字标签，各节点具体名称需核对正文。"
                                    ),
                                    "citation_ids": [bound_cid],
                                }
                            ]
                        }
                    ),
                )
        pytest.fail(f"Unexpected image SHA intercepted: {got_sha}")

    transport = _make_mock_upstream(respond, recorded=recorded)
    monkeypatch.setattr(knowledge_provider, "DEFAULT_RESPONSES_TRANSPORT", transport)

    nb_id = client.post("/api/v1/notebooks", json={"title": "视觉复核几何测试课"}, headers=WRITE_HEADERS).json()["id"]
    conv_id = client.post(f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS).json()["id"]

    pptx_src = _upload_and_wait_ready(client, nb_id, "SECRET_TREND_DECK.pptx", pptx_bytes)
    docx_src = _upload_and_wait_ready(client, nb_id, "SECRET_FLOW_DOC.docx", docx_bytes)
    unselected_pptx_bytes, _ = build_rich_pptx_bytes()
    _unselected = _upload_and_wait_ready(client, nb_id, "UNSELECTED_DECK.pptx", unselected_pptx_bytes)

    # 1) PPTX raster trend chart review
    turns_url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"
    r_pptx = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "季度营收折线走势截图呈现上升还是下降趋势？",
            "mode": "sources_only",
            "selected_source_ids": [pptx_src["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_pptx.status_code == 200
    f_pptx = _parse_sse(r_pptx.text)
    assert f_pptx[-1][0] == "completed"
    ans_pptx = f_pptx[-1][1]["messages"][1]["content_json"]
    assert "持续上升" in ans_pptx["parts"][0]["markdown"]
    assert len(ans_pptx["citations"]) == 1
    cit_pptx = ans_pptx["citations"][0]
    assert cit_pptx["locator"]["kind"] == "slide"
    assert cit_pptx["locator"]["slide"] == 2
    assert cit_pptx["locator"]["object_kind"] == "image"
    asset_id_pptx = cit_pptx["locator"]["asset_id"]
    assert asset_id_pptx

    # Saved citation opens the exact original embedded trend PNG via protected asset route
    asset_resp = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{pptx_src['id']}/assets/{asset_id_pptx}?version={pptx_src['version']}"
    )
    assert asset_resp.status_code == 200
    assert hashlib.sha256(asset_resp.content).hexdigest() == trend_sha

    # 2) DOCX arrow-only flowchart review (connected via nearby heading/caption!)
    r_docx = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "订单风控审核拓扑图中的箭头是如何指向各个几何节点的？",
            "mode": "sources_only",
            "selected_source_ids": [docx_src["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_docx.status_code == 200
    f_docx = _parse_sse(r_docx.text)
    assert f_docx[-1][0] == "completed"
    ans_docx = f_docx[-1][1]["messages"][1]["content_json"]
    assert "向右指向" in ans_docx["parts"][0]["markdown"]
    cit_docx = ans_docx["citations"][0]
    assert cit_docx["locator"]["kind"] == "docx"
    assert cit_docx["locator"]["block_index"] == 3
    assert cit_docx["locator"]["object_kind"] == "image"
    asset_id_docx = cit_docx["locator"]["asset_id"]
    assert asset_id_docx
    asset_docx_resp = client.get(
        f"/api/v1/notebooks/{nb_id}/sources/{docx_src['id']}/assets/{asset_id_docx}?version={docx_src['version']}"
    )
    assert asset_docx_resp.status_code == 200
    assert hashlib.sha256(asset_docx_resp.content).hexdigest() == arrow_sha


def test_composite_digest_visual_plus_learning_aids_replay_and_context_scoping(
    app_client, monkeypatch
):
    client, _data_dir = app_client
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISUAL_REVIEW_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-4.1-mini")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    # 1) Digest contract checks (legacy preserved, visual in source-scope, learning aids as suffix)
    src_id = str(uuid.uuid4())
    legacy_offline = compute_request_hash("问题", "sources_only", [src_id], provider="offline")
    assert ":" not in legacy_offline
    assert legacy_offline == compute_request_hash(
        "问题", "sources_only", [src_id], provider="offline", learning_aids=None, visual_review=False
    )

    text_scope = compute_request_hash("问题", "sources_only", [src_id], provider="responses")
    aids_req = LearningAidRequest(requested=["quiz"], auto=[])
    text_with_aids = compute_request_hash(
        "问题", "sources_only", [src_id], provider="responses", learning_aids=aids_req
    )
    assert text_with_aids.startswith(f"{text_scope}:")

    visual_scope = compute_request_hash(
        "问题", "sources_only", [src_id], provider="responses", visual_review=True
    )
    visual_with_aids = compute_request_hash(
        "问题",
        "sources_only",
        [src_id],
        provider="responses",
        learning_aids=aids_req,
        visual_review=True,
    )
    assert visual_scope != text_scope
    assert visual_with_aids.startswith(f"{visual_scope}:")
    assert visual_with_aids.split(":")[1] == text_with_aids.split(":")[1]

    # 2) Live SQLite + MockTransport check: visual + learning aids in ONE request, replay, and context isolation
    pptx_bytes, _, _ = build_visual_trend_pptx_bytes()
    recorded: list[tuple[str, str, dict[str, Any] | None]] = []

    def respond(body: dict[str, Any], _req: httpx.Request) -> httpx.Response:
        last_content = body["input"][-1]["content"]
        has_images = isinstance(last_content, list) and any(
            b.get("type") == "input_image" for b in last_content
        )
        has_learning = "learning_blocks" in body["text"]["format"]["schema"]["properties"]
        if has_images and has_learning:
            # Visual + learning aids together in ONE single Responses request!
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "视觉复核结论：季度营收折线持续上升。",
                                "citation_ids": ["S1"],
                            }
                        ],
                        "learning_blocks": [
                            {
                                "kind": "quiz",
                                "title": "走势判断自测",
                                "prompt": "根据原图，季度营收曲线整体呈何趋势？",
                                "options": [
                                    {"id": "A", "text": "持续上升"},
                                    {"id": "B", "text": "持续下降"},
                                ],
                                "correct_option_id": "A",
                                "explanation": "原图折线从左下向右上抬升。",
                                "citation_ids": ["S1"],
                            }
                        ],
                    }
                ),
            )
        if has_learning and not has_images:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_sse_completed(
                    {
                        "parts": [
                            {
                                "origin": "course",
                                "markdown": "课程导论介绍了作业占比与考试时间。",
                                "citation_ids": ["S1"],
                            }
                        ],
                        "learning_blocks": [
                            {
                                "kind": "quiz",
                                "title": "考核自测",
                                "prompt": "第 1 页介绍了哪些考核信息？",
                                "options": [
                                    {"id": "A", "text": "作业占比与考试时间"},
                                    {"id": "B", "text": "实验预算"},
                                ],
                                "correct_option_id": "A",
                                "explanation": "课程导论明确说明平时作业占比与期末考试时间。",
                                "citation_ids": ["S1"],
                            }
                        ],
                    }
                ),
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=_sse_completed(
                {
                    "parts": [
                        {
                            "origin": "course",
                            "markdown": "普通文本回答：依据文本证据回答。",
                            "citation_ids": ["S1"],
                        }
                    ]
                }
            ),
        )

    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        _make_mock_upstream(respond, recorded=recorded),
    )

    nb_id = client.post("/api/v1/notebooks", json={"title": "复合摘要课"}, headers=WRITE_HEADERS).json()["id"]
    conv_id = client.post(f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS).json()["id"]
    src = _upload_and_wait_ready(client, nb_id, "季度营收走势.pptx", pptx_bytes)
    turns_url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

    # Turn 1: visual_review=True + learning_aids(quiz) -> single POST, both citations & quiz saved
    run1 = str(uuid.uuid4())
    turn1_body = {
        "run_id": run1,
        "question": "季度营收折线走势截图趋势如何？",
        "mode": "sources_only",
        "selected_source_ids": [src["id"]],
        "provider": "responses",
        "visual_review": True,
        "learning_aids": {"requested": ["quiz"], "auto": []},
    }
    r1 = client.post(turns_url, headers=WRITE_HEADERS, json=turn1_body)
    assert r1.status_code == 200
    f1 = _parse_sse(r1.text)
    assert f1[-1][0] == "completed"
    msg1 = f1[-1][1]["messages"][1]["content_json"]
    assert len(msg1["learning_blocks"]) == 1
    assert msg1["learning_blocks"][0]["kind"] == "quiz"
    assert sum(1 for m, _u, _b in recorded if m == "POST") == 1

    # Changed visual_review consent under same run_id -> 409 run_conflict
    conflict_vis = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={**turn1_body, "visual_review": False},
    )
    assert conflict_vis.status_code == 409
    assert conflict_vis.json()["detail"]["code"] == "run_conflict"

    # Changed learning_aids under same run_id -> 409 run_conflict
    conflict_aid = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={**turn1_body, "learning_aids": None},
    )
    assert conflict_aid.status_code == 409
    assert conflict_aid.json()["detail"]["code"] == "run_conflict"

    # Exact replay succeeds with ZERO upstream calls even AFTER disabling visual review!
    recorded.clear()
    monkeypatch.delenv(WORKSPACE_VISUAL_REVIEW_ENV, raising=False)
    replay1 = client.post(turns_url, headers=WRITE_HEADERS, json=turn1_body)
    assert replay1.status_code == 200
    assert _parse_sse(replay1.text)[-1][0] == "completed"
    assert recorded == []

    # Turn 2: ordinary follow-up with visual_review=False MUST NOT receive Turn 1's visual content!
    r2 = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "它具体说明了什么？",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "responses",
            "visual_review": False,
        },
    )
    assert r2.status_code == 200
    f2 = _parse_sse(r2.text)
    assert f2[-1][0] == "completed"
    # Turn 2 has no visual context -> "它具体说明了什么" cannot inherit Turn 1's visual question or answer
    assert f2[-1][1]["messages"][1]["content_json"]["parts"][0]["origin"] == "insufficient"
    for method, _url, req_body in recorded:
        if method == "POST" and req_body is not None:
            assert "视觉复核结论" not in json.dumps(req_body, ensure_ascii=False)
            assert len(req_body["input"]) == 1

    # Turn 3 (text + learning_aids) -> Turn 4 (plain text follow-up) MUST preserve prior text context!
    recorded.clear()
    r3 = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "第一章课程导论的考核说明是什么？",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "responses",
            "learning_aids": {"requested": ["quiz"], "auto": []},
        },
    )
    assert r3.status_code == 200 and _parse_sse(r3.text)[-1][0] == "completed"

    recorded.clear()
    r4 = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "它还有更详细的说明吗？",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "responses",
        },
    )
    assert r4.status_code == 200 and _parse_sse(r4.text)[-1][0] == "completed"
    post4 = next(b for m, _u, b in recorded if m == "POST")
    assert post4 is not None
    # Proves Turn 2 + Turn 3 non-visual turns carried over cleanly after learning_aids,
    # while Turn 1 visual-review turn was strictly stopped by the scope_digest barrier!
    assert len(post4["input"]) == 5
    serialized_input4 = json.dumps(post4["input"], ensure_ascii=False)
    assert "课程导论" in serialized_input4
    assert "视觉复核结论" not in serialized_input4
    assert "季度营收折线走势截图" not in serialized_input4


def test_visual_review_invalid_scope_tampering_no_image_caps_and_cancellation(
    app_client, monkeypatch, tmp_path: Path
):
    client, data_dir = app_client
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISUAL_REVIEW_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-4.1-mini")
    monkeypatch.setattr(subscription, "grant", _valid_grant)

    recorded: list[tuple[str, str, dict[str, Any] | None]] = []
    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        _make_mock_upstream(
            lambda _b, _r: httpx.Response(500),
            recorded=recorded,
        ),
    )

    nb_a = client.post("/api/v1/notebooks", json={"title": "课程 A"}, headers=WRITE_HEADERS).json()["id"]
    nb_b = client.post("/api/v1/notebooks", json={"title": "课程 B"}, headers=WRITE_HEADERS).json()["id"]
    conv_a = client.post(f"/api/v1/notebooks/{nb_a}/conversations", json={}, headers=WRITE_HEADERS).json()["id"]
    turns_url = f"/api/v1/notebooks/{nb_a}/conversations/{conv_a}/turns"

    pptx_bytes, _, _ = build_visual_trend_pptx_bytes()
    src_pptx = _upload_and_wait_ready(client, nb_a, "季度营收走势.pptx", pptx_bytes)
    src_other_course = _upload_and_wait_ready(client, nb_b, "别课幻灯片.pptx", pptx_bytes)
    src_pdf = _upload_and_wait_ready(
        client, nb_a, "扫描讲义.pdf", build_scanned_and_mixed_pdf_bytes()
    )

    # 1) Free mode + visual_review -> 422 visual_review_unavailable
    r_free = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "看图",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_free.status_code == 422
    assert r_free.json()["detail"]["code"] == "visual_review_unavailable"

    # 2) Offline provider + visual_review -> 422 visual_review_unavailable
    r_offline = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "季度营收走势",
            "mode": "sources_only",
            "selected_source_ids": [src_pptx["id"]],
            "provider": "offline",
            "visual_review": True,
        },
    )
    assert r_offline.status_code == 422
    assert r_offline.json()["detail"]["code"] == "visual_review_unavailable"

    # 3) Wrong course source -> 404 not_found
    r_wrong_course = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "季度营收走势",
            "mode": "sources_only",
            "selected_source_ids": [src_other_course["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_wrong_course.status_code == 404

    # 4) Unrelated slide query (Slide 1 text-only) -> visual_review_no_image, ZERO upstream calls!
    r_slide1 = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "平时作业占比和期末考试时间是多少？",
            "mode": "sources_only",
            "selected_source_ids": [src_pptx["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_slide1.status_code == 200
    f_slide1 = _parse_sse(r_slide1.text)
    assert f_slide1[-1][0] == "error"
    assert f_slide1[-1][1]["code"] == "visual_review_no_image"
    assert f_slide1[-1][1]["retryable"] is False

    # 5) Scanned PDF + visual_review -> honest supported-boundary explanation, ZERO upstream calls!
    r_pdf = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "边际替代率递减规律的扫描页内容是什么？",
            "mode": "sources_only",
            "selected_source_ids": [src_pdf["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_pdf.status_code == 200
    f_pdf = _parse_sse(r_pdf.text)
    assert f_pdf[-1][0] == "error"
    assert f_pdf[-1][1]["code"] == "visual_review_no_image"
    assert "扫描 PDF" in f_pdf[-1][1]["message"]
    assert "PPTX/DOCX" in f_pdf[-1][1]["message"]

    # 6) Size cap enforced cleanly without mutating Pillow globals, ZERO upstream calls!
    sentinel_pixels = 65_432_100
    sentinel_truncated = True
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", sentinel_pixels)
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", sentinel_truncated)
    monkeypatch.setattr(vision_mod, "MAX_VISUAL_IMAGE_BYTES", 64)
    r_cap = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "季度营收折线走势截图趋势如何？",
            "mode": "sources_only",
            "selected_source_ids": [src_pptx["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_cap.status_code == 200
    f_cap = _parse_sse(r_cap.text)
    assert f_cap[-1][0] == "error"
    assert f_cap[-1][1]["code"] == "visual_review_budget_exceeded"
    assert Image.MAX_IMAGE_PIXELS == sentinel_pixels
    assert ImageFile.LOAD_TRUNCATED_IMAGES is sentinel_truncated
    monkeypatch.undo()
    monkeypatch.setenv(WORKSPACE_RESPONSES_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISUAL_REVIEW_ENV, "1")
    monkeypatch.setenv(WORKSPACE_VISION_MODEL_ENV, "gpt-4.1-mini")
    monkeypatch.setattr(subscription, "grant", _valid_grant)
    monkeypatch.setattr(
        knowledge_provider,
        "DEFAULT_RESPONSES_TRANSPORT",
        _make_mock_upstream(lambda _b, _r: httpx.Response(500), recorded=recorded),
    )

    # 7) Cooperative cancellation during visual attachment prep
    cancel_flag = threading.Event()
    cancel_flag.set()
    with pytest.raises(vision_mod.VisualReviewCancelledError):
        prepare_visual_attachments_sync(
            [
                vision_mod.VerifiedAssetRecord(
                    citation_id="S1",
                    source_id=src_pptx["id"],
                    source_version=1,
                    index_version=1,
                    asset_id="ppt_s2_i1_dummy",
                    part_path="ppt/media/image1.png",
                    expected_mime="image/png",
                    expected_sha256="0" * 64,
                    archive_path=tmp_path / "unused.pptx",
                    label=None,
                )
            ],
            cancel_flag=cancel_flag,
        )

    # 8) Tampered archive image digest -> asset_mismatch, ZERO upstream calls!
    # The same synthetic bytes were uploaded to both courses. Limit the lookup
    # to the selected course so a filesystem traversal cannot alter its twin.
    orig_files = list((data_dir / "originals" / nb_a).glob("*.pptx"))
    assert orig_files
    # Locate the file belonging to src_pptx via sha256 match
    target_orig = next(
        p for p in orig_files if hashlib.sha256(p.read_bytes()).hexdigest() == src_pptx["sha256"]
    )
    tampered_buf = io.BytesIO()
    with zipfile.ZipFile(target_orig, "r") as zin, zipfile.ZipFile(
        tampered_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            content = zin.read(info.filename)
            if info.filename == "ppt/media/image1.png":
                # Flip PNG bytes to a different valid PNG so digest mismatches!
                alt = io.BytesIO()
                Image.new("RGB", (40, 40), (12, 34, 56)).save(alt, format="PNG")
                content = alt.getvalue()
            zout.writestr(info, content)
    target_orig.write_bytes(tampered_buf.getvalue())

    r_tampered = client.post(
        turns_url,
        headers=WRITE_HEADERS,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "季度营收折线走势截图趋势如何？",
            "mode": "sources_only",
            "selected_source_ids": [src_pptx["id"]],
            "provider": "responses",
            "visual_review": True,
        },
    )
    assert r_tampered.status_code == 200
    f_tampered = _parse_sse(r_tampered.text)
    assert f_tampered[-1][0] == "error"
    assert f_tampered[-1][1]["code"] == "asset_mismatch"

    # ZERO upstream calls across ALL invalid/rejected scenarios above!
    assert recorded == []
