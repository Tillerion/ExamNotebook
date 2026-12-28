"""Comprehensive V2-1 tests: Provider Hub, pluggable parsers (MinerU), image/spreadsheet indexing,
supplementary quick-ingest, PageIndex tree retrieval, and cloud embedding slot."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend import app as backend_app
from backend.workspace.db import WorkspaceManager
from backend.workspace.knowledge import index_store, ocr
from backend.workspace.knowledge.parsers import mineru as mineru_mod
from backend.workspace.providers import adapters as hub_adapters
from backend.workspace.providers.crypto import decrypt_secret, encrypt_secret, mask_secret

WRITE = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _make_minimal_pdf(text: str = "Fallback builtin PDF text") -> bytes:
    """Create a tiny valid 1-page PDF using pypdf."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=400, height=300)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (240, 245, 250)).save(buf, format="PNG")
    return buf.getvalue()


def _make_mineru_zip() -> bytes:
    """Build a synthetic MinerU v4 archive containing per-page content_list.json with formulas and tables."""
    content_list = [
        {"type": "text", "page_idx": 0, "text": "# 第一章 消费者理论\n\n效用最大化条件满足边际替代率等于价格比。"},
        {"type": "equation", "page_idx": 0, "text": r"MRS_{12} = \frac{MU_1}{MU_2} = \frac{P_1}{P_2}"},
        {
            "type": "table",
            "page_idx": 1,
            "table_caption": ["表1-1 弹性系数对照"],
            "table_body": "| 类型 | 价格弹性 |\n| --- | --- |\n| 必需品 | < 1 |\n| 奢侈品 | > 1 |",
        },
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "demo_content_list.json",
            json.dumps(content_list, ensure_ascii=False),
        )
        zf.writestr("demo.md", "# 第一章 消费者理论\n")
    return buf.getvalue()


def _wait_source_settled(
    client: TestClient, notebook_id: str, source_id: str, timeout: float = 10.0
) -> dict[str, Any]:
    """Wait until background indexing settles for a source and return its latest metadata."""
    import time

    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/notebooks/{notebook_id}/sources")
        assert resp.status_code == 200
        for row in resp.json():
            if row["id"] == source_id:
                last = row
                if row["index_status"] in ("ready", "failed", "unsupported", "no_text"):
                    return row
                break
        time.sleep(0.03)
    return last


def _ensure_indexed(
    client: TestClient, notebook_id: str, source_id: str, *, force_reindex: bool = False
) -> dict[str, Any]:
    """Wait for any auto-indexing to settle, then optionally trigger an explicit re-index."""
    row = _wait_source_settled(client, notebook_id, source_id)
    if not force_reindex and row.get("index_status") == "ready":
        return row
    idx = client.post(
        f"/api/v1/notebooks/{notebook_id}/sources/{source_id}/index", headers=WRITE
    )
    assert idx.status_code == 200, idx.text
    return idx.json()


def _parse_sse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    cur_event: str | None = None
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:") and cur_event is not None:
            events.append((cur_event, json.loads(line[5:].strip())))
            cur_event = None
    return events


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data))
    monkeypatch.setenv("EXAMNOTEBOOK_SECRET_KEY", "test-v2-1-secret-key-2026")
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv(ocr.DISABLE_OCR_ENV, "1")
    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", None)
    monkeypatch.setattr(mineru_mod, "DEFAULT_MINERU_TRANSPORT", None)

    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client:
        yield client, backend_app.app.state.workspace


@pytest.mark.parametrize("url", [
    "file:///tmp/model",
    "https://[invalid",
    "https://api.example.test:99999/v1",
    "https://user:password@api.example.test/v1",
    "https://api.example.test/v1?token=secret",
    "https://api.example.test/v1#fragment",
    "http://169.254.169.254/v1",
    "http://[::ffff:169.254.169.254]/v1",
])
def test_invalid_provider_endpoint_returns_422(isolated_client, url):
    client, _ = isolated_client
    response = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "custom_openai", "name": "Invalid", "base_url": url},
    )
    assert response.status_code == 422
    assert "password" not in response.text


def test_provider_probe_hides_credentials_and_handles_invalid_success_body(
    isolated_client, monkeypatch,
):
    client, _ = isolated_client
    key = "synthetic-credential-2468"
    created = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "deepseek", "name": "Mock", "api_key": key},
    )
    assert created.status_code == 201
    probe_url = f"/api/v1/providers/{created.json()['id']}/test"
    for reply in (
        httpx.Response(401, json={"error": {"message": f"Invalid key {key}"}}),
        httpx.Response(200, text="not JSON"),
    ):
        monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(lambda _: reply))
        result = client.post(probe_url, headers=WRITE)
        assert result.status_code == 200
        assert not result.json()["ok"]
        assert key not in result.text


def test_successful_provider_probe_saves_the_full_catalog(isolated_client, monkeypatch):
    client, _ = isolated_client
    models = [
        {"id": f"openai/model-{number:03}", "display_name": f"Model {number:03}", "enabled": number == 0}
        for number in range(436)
    ]
    created = client.post(
        "/api/v1/providers", headers=WRITE,
        json={"preset_id": "openrouter", "name": "Catalog", "models": models},
    )
    assert created.status_code == 201
    endpoint = f"/api/v1/providers/{created.json()['id']}"
    image_id = "openai/gpt-image-2.6-sunburst"
    image = {"id": image_id, "architecture": {"output_modalities": ["image"]}}

    def catalog(request):
        if request.url.path.endswith("/images/models"):
            rows = [image]
        elif request.url.path.endswith("/audio/speech/models"):
            rows = []
        else:
            rows = [{"id": f"openai/model-{number:03}"} for number in range(707)]
        return httpx.Response(200, json={"data": rows})

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(catalog))
    result = client.post(f"{endpoint}/test", headers=WRITE).json()
    assert result["ok"] and result["model_count"] == 708
    saved = {entry["id"]: entry for entry in client.get(f"{endpoint}/models").json()["models"]}
    assert len(saved) == result["model_count"]
    assert saved[image_id]["output_modalities"] == ["image"]
    assert saved["openai/model-000"]["enabled"]
    assert not saved["openai/model-001"]["enabled"]

    def partial(request):
        if request.url.path.endswith("/images/models"):
            return httpx.Response(503)
        return catalog(request)

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(partial))
    assert not client.post(f"{endpoint}/test", headers=WRITE).json()["ok"]
    assert len(client.get(f"{endpoint}/models").json()["models"]) == 708


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/v1", "http://[::1]:1234/v1"])
def test_provider_accepts_loopback_endpoint(isolated_client, url):
    client, _ = isolated_client
    result = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "ollama", "name": "Local", "base_url": url},
    )
    assert result.status_code == 201
    assert result.json()["base_url"] == url


def test_existing_empty_master_key_is_not_replaced(tmp_path, monkeypatch):
    from backend.workspace.common import WorkspaceError

    monkeypatch.delenv("EXAMNOTEBOOK_SECRET_KEY", raising=False)
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path))
    key = tmp_path / "master.key"
    key.write_bytes(b"")
    with pytest.raises(WorkspaceError, match="主密钥"):
        encrypt_secret("temporary-credential")
    assert key.read_bytes() == b""


def test_corrupt_image_and_empty_csv_parse_outcomes(tmp_path):
    from backend.workspace.common import WorkspaceError
    from backend.workspace.knowledge.parsers.registry import parse_source_with_plugins

    corrupt = tmp_path / "invalid.png"
    corrupt.write_bytes(b"not a PNG")
    with pytest.raises(WorkspaceError) as error:
        parse_source_with_plugins("image", corrupt)
    assert error.value.code == "index_parse_failed"

    empty = tmp_path / "empty.csv"
    empty.write_text("\n,\n", encoding="utf-8")
    result, parser, _ = parse_source_with_plugins("spreadsheet", empty)
    assert parser == "builtin"
    assert result.segments == []


@pytest.mark.parametrize("failure", ["malformed", "empty", "echoed_token", "redirect"])
def test_mineru_fallback_sanitizes_errors(isolated_client, monkeypatch, tmp_path, caplog, failure):
    from backend.workspace.knowledge.parsers.base import ParserRetrievalSettings
    from backend.workspace.knowledge.parsers.registry import parse_source_with_plugins

    key = "synthetic-mineru-credential-2468"
    calls = []

    def upstream(req):
        calls.append(req.url)
        if failure == "malformed":
            return httpx.Response(200, text="not JSON")
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "https://redirect.example.test"})
        if req.url.path.endswith("/file-urls/batch"):
            return httpx.Response(200, json={
                "data": {"batch_id": "1", "file_urls": ["https://mineru.oss-cn-shanghai.aliyuncs.com"]}
            })
        if req.method == "PUT":
            return httpx.Response(204)
        item = (
            {"state": "failed", "err_msg": key} if failure == "echoed_token"
            else {"state": "done", "full_zip_url": "https://cdn-mineru.openxlab.org.cn"}
        )
        if req.url.host == "cdn-mineru.openxlab.org.cn":
            buff = io.BytesIO()
            with zipfile.ZipFile(buff, "w") as archive:
                archive.writestr("empty.md", "")
            return httpx.Response(200, content=buff.getvalue())
        return httpx.Response(200, json={"data": {"extract_result": [item]}})

    monkeypatch.setattr(mineru_mod, "DEFAULT_MINERU_TRANSPORT", httpx.MockTransport(upstream))
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(_make_minimal_pdf())
    _, parser, meta = parse_source_with_plugins(
        "pdf", pdf, settings=ParserRetrievalSettings(
            pdf_parser="mineru", mineru_api_token_encrypted=encrypt_secret(key),
        ),
    )
    assert parser == "builtin"
    assert meta["fallback"] is True
    assert key not in json.dumps(meta)
    assert key not in caplog.text
    assert all(url.host != "redirect.example.test" for url in calls)


def test_local_provider_address_change_preserves_key_on_blank_input(isolated_client):
    client, _ = isolated_client
    created = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "name": "Local fixture",
            "preset_id": "custom_openai",
            "base_url": "https://models.example/v1",
            "api_key": "synthetic-local-key-1234",
        },
    )
    assert created.status_code == 201
    provider = created.json()
    new_url = "https://alternate.example/v1"
    patched = client.patch(
        f"/api/v1/providers/{provider['id']}",
        headers=WRITE,
        json={"base_url": new_url, "api_key": " \t "},
    )
    assert patched.status_code == 200
    assert patched.json()["base_url"] == new_url
    assert patched.json()["has_api_key"] is True
    assert patched.json()["api_key_masked"] == provider["api_key_masked"]


def _chat_slot(client):
    return next(s for s in client.get("/api/v1/providers/slots").json()["slots"] if s["slot"] == "chat")


def test_first_provider_concurrent_chat_default(isolated_client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, _ = isolated_client
    barrier = Barrier(2)

    def add(name):
        barrier.wait(timeout=5)
        response = client.post("/api/v1/providers", headers=WRITE, json={
            "preset_id": "ollama", "name": name, "models": [
                {"id": "off", "display_name": "off", "enabled": False},
                {"id": "picture", "display_name": "picture", "output_modalities": ["image"]},
                {"id": name, "display_name": name}, {"id": "last", "display_name": "last"},
            ],
        })
        assert response.status_code == 201
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        providers = list(pool.map(add, ["alpha", "beta"]))
    slot = _chat_slot(client)
    assert (slot["provider_id"], slot["model_id"]) in [(p["id"], p["name"]) for p in providers]
    assert client.get("/api/v1/settings/welcome").json()["chat_model"] == slot["model_id"]
    assert client.patch("/api/v1/providers/" + slot["provider_id"], headers=WRITE, json={"name": "edited"}).is_success
    assert _chat_slot(client) == dict(slot, provider_name="edited")


@pytest.mark.parametrize("case", ["disabled", "no_text", "bound", "second", "missing_key", "empty_slot"])
def test_first_provider_binding_boundaries(isolated_client, case):
    client, _ = isolated_client
    api = "/api/v1/providers"
    payload = {"preset_id": "ollama", "name": "Local"}
    if case in ("bound", "empty_slot"):
        slot = {"slot": "chat"}
        if case == "bound":
            slot.update(provider_kind="codex_siwc", model_id="existing")
        assert client.put(api + "/slots", headers=WRITE, json={"slots": [slot]}).is_success
    if case == "second":
        assert client.post(api, headers=WRITE, json=dict(payload, enabled=False)).is_success
    if case == "no_text":
        payload["models"] = [{"id": "vector", "display_name": "vector", "slots": ["embedding"]}]
    if case == "disabled":
        payload["enabled"] = False
    if case == "missing_key":
        payload["preset_id"] = "deepseek"
    before = _chat_slot(client)
    created = client.post(api, headers=WRITE, json=payload)
    assert created.status_code == 201
    if case == "empty_slot":
        assert _chat_slot(client)["provider_id"] == created.json()["id"]
    else:
        assert _chat_slot(client) == before
        assert client.patch(api + "/" + created.json()["id"], headers=WRITE, json={"enabled": True}).is_success
        assert _chat_slot(client) == before


def test_crypto_and_provider_hub_crud_masking_and_slots(isolated_client):
    client, _mgr = isolated_client

    # Direct crypto round-trip
    enc = encrypt_secret("sk-live-secret-9876543210")
    assert enc.startswith("enc:v1:")
    assert "9876543210" not in enc
    assert decrypt_secret(enc) == "sk-live-secret-9876543210"
    assert mask_secret("sk-live-secret-9876543210") == "sk-l••••3210"

    # Presets include 20+ mainstream providers AND Coding Plan presets
    presets_resp = client.get("/api/v1/providers/presets")
    assert presets_resp.status_code == 200
    presets = presets_resp.json()["presets"]
    assert len(presets) >= 28
    preset_ids = {p["id"] for p in presets}
    assert "antigravity_coding" not in preset_ids
    assert {
        "claude_coding",
        "grok_coding",
        "zhipu_coding",
        "qwen_coding",
        "volcengine_coding",
        "kimi_coding",
        "minimax_coding",
        "openai",
        "gemini",
        "anthropic",
        "deepseek",
        "qwen",
        "siliconflow",
        "openrouter",
        "ollama",
        "custom_openai",
    } <= preset_ids

    # Create a Coding Plan provider with local gateway URL & verify protocol switch on PATCH
    cp = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "claude_coding",
            "name": "Claude Coding 本机网关",
            "base_url": "http://127.0.0.1:8317/v1",
            "api_key": "",
        },
    )
    assert cp.status_code == 201, cp.text
    cp_body = cp.json()
    assert cp_body["protocol"] == "anthropic"
    cp_patched = client.patch(
        f"/api/v1/providers/{cp_body['id']}",
        headers=WRITE,
        json={"protocol": "openai_compat"},
    )
    assert cp_patched.status_code == 200
    assert cp_patched.json()["protocol"] == "openai_compat"
    assert client.delete(f"/api/v1/providers/{cp_body['id']}", headers=WRITE).status_code == 204

    # Create DeepSeek & Gemini providers; key must NEVER come back plaintext
    ds = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "deepseek",
            "name": "DeepSeek 测试",
            "api_key": "sk-deepseek-secret-abcd1234",
        },
    )
    assert ds.status_code == 201, ds.text
    ds_body = ds.json()
    assert ds_body["has_api_key"] is True
    assert "abcd1234" not in ds_body["api_key_masked"]
    assert ds_body["api_key_masked"].endswith("1234")
    assert "sk-deepseek-secret" not in ds.text

    # Patching display name without api_key preserves existing encrypted key
    patched = client.patch(
        f"/api/v1/providers/{ds_body['id']}",
        headers=WRITE,
        json={"name": "DeepSeek 主力"},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "DeepSeek 主力"
    assert patched.json()["has_api_key"] is True
    assert patched.json()["api_key_masked"].endswith("1234")

    # Bind capability slots and verify persistence
    slots_resp = client.put(
        "/api/v1/providers/slots",
        headers=WRITE,
        json={
            "slots": [
                {"slot": "chat", "provider_id": ds_body["id"], "model_id": "deepseek-chat"},
                {"slot": "reasoning", "provider_id": ds_body["id"], "model_id": "deepseek-reasoner"},
            ]
        },
    )
    assert slots_resp.status_code == 200
    slots_map = {s["slot"]: s for s in slots_resp.json()["slots"]}
    assert slots_map["chat"]["provider_id"] == ds_body["id"]
    assert slots_map["chat"]["model_id"] == "deepseek-chat"
    assert "chat_backup" in slots_map
    assert "memory" in slots_map
    assert "critic" in slots_map
    assert len(slots_map) == 11

    # Deleting provider cascades capability_slots.provider_id -> NULL
    del_resp = client.delete(f"/api/v1/providers/{ds_body['id']}", headers=WRITE)
    assert del_resp.status_code == 204
    slots_after = {s["slot"]: s for s in client.get("/api/v1/providers/slots").json()["slots"]}
    assert slots_after["chat"]["provider_id"] is None


def test_multi_provider_streaming_rich_reply_across_openai_anthropic_gemini(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    client, _mgr = isolated_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "宏观经济学"}).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "多厂商测试"}
    ).json()

    # Upload & index a markdown course source
    src = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={"file": ("货币政策.md", "# 货币政策\n\n公开市场操作是央行调节货币供给的主要工具。\n".encode("utf-8"), "text/markdown")},
    ).json()
    idx = _ensure_indexed(client, nb["id"], src["id"])
    assert idx["index_status"] == "ready"

    # Add 3 distinct protocol providers: OpenAI-compat (DeepSeek), Anthropic, Gemini
    p_openai = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "deepseek", "name": "DeepSeek", "api_key": "sk-ds-12345678"},
    ).json()
    p_anth = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "anthropic", "name": "Claude", "api_key": "sk-ant-12345678"},
    ).json()
    p_gem = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "gemini", "name": "Gemini", "api_key": "AIzaSy-test-123456"},
    ).json()

    # Provider capability now reflects hub_available=True
    cap = client.get("/api/v1/knowledge/provider").json()
    assert cap["hub_available"] is True

    v3_reply_json = json.dumps(
        {
            "blocks": [
                {
                    "kind": "markdown",
                    "origin": "course",
                    "basis": "course_excerpt",
                    "markdown": "**结论**：公开市场操作是央行调节货币供给的核心工具。",
                    "citation_ids": ["S1"],
                }
            ]
        },
        ensure_ascii=False,
    )

    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(f"{request.url.host}{request.url.path}")
        if request.url.path.endswith("/models"):
            if "anthropic" in request.url.host:
                return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-20250514"}]})
            if "googleapis" in request.url.host:
                return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-flash"}]})
            return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}]})

        if "anthropic" in request.url.host:
            sse = (
                f'data: {json.dumps({"type": "message_start", "message": {"usage": {"input_tokens": 42}}})}\n\n'
                f'data: {json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": v3_reply_json}})}\n\n'
                f'data: {json.dumps({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 18}})}\n\n'
            )
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

        if "googleapis" in request.url.host:
            sse = (
                f'data: {json.dumps({"candidates": [{"content": {"parts": [{"text": v3_reply_json}]}, "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 55, "candidatesTokenCount": 21}})}\n\n'
            )
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

        # OpenAI-compat SSE
        mid = len(v3_reply_json) // 2
        sse = (
            f'data: {json.dumps({"choices": [{"delta": {"content": v3_reply_json[:mid]}}]})}\n\n'
            f'data: {json.dumps({"choices": [{"delta": {"content": v3_reply_json[mid:]}}], "usage": {"prompt_tokens": 30, "completion_tokens": 15}})}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(handler))

    # Connectivity test endpoint works on all 3
    for prov in (p_openai, p_anth, p_gem):
        t = client.post(f"/api/v1/providers/{prov['id']}/test", headers=WRITE)
        assert t.status_code == 200
        assert t.json()["ok"] is True

    # Run turns sequentially across DeepSeek, Claude, Gemini, and Offline in the same conversation
    # The connectivity checks above synchronized the catalogs before selection.
    revisions = {p["id"]: p["recipient_revision"] for p in client.get("/api/v1/providers").json()["providers"]}
    for prov_id, model_slug in [
        (p_openai["id"], "deepseek-chat"),
        (p_anth["id"], "claude-sonnet-4-20250514"),
        (p_gem["id"], "gemini-2.5-flash"),
    ]:
        turn_resp = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
            headers=WRITE,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "什么是公开市场操作？",
                "mode": "sources_only",
                "selected_source_ids": [src["id"]],
                "provider": "hub",
                "provider_id": prov_id,
                "recipients": dict(primary=revisions[prov_id], backup=None, vision=None),
                "model": model_slug,
                "response_format": "v3",
            },
        )
        assert turn_resp.status_code == 200, turn_resp.text
        events = _parse_sse_events(turn_resp.text)
        event_names = [e[0] for e in events]
        assert "delta" in event_names
        assert event_names[-1] == "completed"
        assistant = events[-1][1]["messages"][1]["content_json"]
        assert assistant["schema_version"] == 3
        assert assistant["provider"] == "hub"
        assert assistant["model"] == model_slug
        assert assistant["citations"][0]["citation_id"] == "S1"

    # Also verify offline channel still works seamlessly
    off_resp = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "公开市场操作",
            "mode": "sources_only",
            "selected_source_ids": [src["id"]],
            "provider": "offline",
        },
    )
    assert off_resp.status_code == 200
    assert _parse_sse_events(off_resp.text)[-1][0] == "completed"


def test_mineru_cloud_parser_plugin_and_builtin_fallback(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    client, mgr = isolated_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "微经教材"}).json()

    # Configure MinerU Cloud API token and switch PDF parser to mineru
    put_res = client.put(
        "/api/v1/knowledge/parsers/settings",
        headers=WRITE,
        json={
            "pdf_parser": "mineru",
            "mineru_mode": "cloud_api",
            "mineru_api_token": "mineru-tok-secret-9988",
            "fallback_to_builtin": True,
        },
    )
    assert put_res.status_code == 200
    overview = put_res.json()
    assert overview["settings"]["has_mineru_token"] is True
    assert "9988" in overview["settings"]["mineru_token_masked"]
    assert "mineru-tok-secret" not in put_res.text
    mineru_avail = {p["id"]: p for p in overview["parsers"]}["mineru"]
    assert mineru_avail["available"] is True

    zip_bytes = _make_mineru_zip()
    mineru_should_fail = {"flag": False}

    def mineru_handler(request: httpx.Request) -> httpx.Response:
        if mineru_should_fail["flag"]:
            return httpx.Response(503, json={"msg": "upstream busy"})
        if request.url.path.endswith("/file-urls/batch"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": "batch-001",
                        "file_urls": ["https://mineru.oss-cn-shanghai.aliyuncs.com/slot/0"],
                    },
                },
            )
        if request.method == "PUT" and request.url.host == "mineru.oss-cn-shanghai.aliyuncs.com":
            return httpx.Response(200)
        if request.url.path.endswith("/extract-results/batch/batch-001"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "extract_result": [
                            {
                                "state": "done",
                                "full_zip_url": "https://cdn-mineru.openxlab.org.cn/out/batch-001.zip",
                            }
                        ]
                    },
                },
            )
        if request.url.host == "cdn-mineru.openxlab.org.cn":
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    monkeypatch.setattr(mineru_mod, "DEFAULT_MINERU_TRANSPORT", httpx.MockTransport(mineru_handler))

    # Upload a PDF and index via MinerU Cloud API
    pdf_src = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={"file": ("消费者理论.pdf", _make_minimal_pdf(), "application/pdf")},
    ).json()
    idx = _ensure_indexed(client, nb["id"], pdf_src["id"])
    assert idx["index_status"] == "ready"

    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            chunks = index_store.load_current_chunks(conn, nb["id"], [pdf_src["id"]])
            assert any("MRS_{12}" in c.text and c.locator.page == 1 for c in chunks)
            assert any("必需品" in c.text and c.locator.page == 2 for c in chunks)
            meta = conn.execute(
                "SELECT parser_id FROM source_parse_meta WHERE source_id = ?",
                (pdf_src["id"],),
            ).fetchone()
            assert meta["parser_id"] == "mineru"

    # Now simulate MinerU outage -> fallback_to_builtin gracefully runs builtin (no crash)
    mineru_should_fail["flag"] = True
    idx_fb = _ensure_indexed(client, nb["id"], pdf_src["id"], force_reindex=True)
    assert idx_fb["index_status"] in ("ready", "no_text")
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            meta2 = conn.execute(
                "SELECT parser_id, detail_json FROM source_parse_meta WHERE source_id = ?",
                (pdf_src["id"],),
            ).fetchone()
            assert meta2["parser_id"] == "builtin"
            assert json.loads(meta2["detail_json"])["fallback"] is True


def test_supplementary_quick_ingest_standalone_image_and_spreadsheet_indexing(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    client, mgr = isolated_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "数据分析"}).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "传图与表格"}
    ).json()

    # 1) Configure Vision provider & bind vision + chat slots
    prov = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "openai", "name": "OpenAI Vision", "api_key": "sk-vision-123456"},
    ).json()
    client.put(
        "/api/v1/providers/slots",
        headers=WRITE,
        json={
            "slots": [
                {"slot": "chat", "provider_id": prov["id"], "model_id": "gpt-4o"},
                {"slot": "vision", "provider_id": prov["id"], "model_id": "gpt-4o"},
            ]
        },
    )

    captured_visual_request = {"saw_image": False}

    def vision_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        msgs = body.get("messages") or []
        last_content = msgs[-1].get("content") if msgs else None
        if isinstance(last_content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in last_content
        ):
            captured_visual_request["saw_image"] = True
        if "response_format" in body:
            reply = json.dumps(
                {
                    "blocks": [
                        {
                            "kind": "markdown",
                            "origin": "course",
                            "basis": "course_excerpt",
                            "markdown": "根据截图题目，均衡价格为 $P^* = 20$。",
                            "citation_ids": ["S1"],
                        }
                    ]
                },
                ensure_ascii=False,
            )
            return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})
        # Vision indexing plain transcription
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "题目：已知 $Q_d = 100 - 2P$，$Q_s = 20 + 2P$，求均衡价格。"}}]},
        )

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(vision_handler))

    # 2) Quick-ingest screenshot into protected 「补充资料」 folder
    png_bytes = _make_png_bytes()
    img_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources?folder_kind=supplementary&dedupe_reuse=1",
        headers=WRITE,
        files={"file": ("截图_题1.png", png_bytes, "image/png")},
    )
    assert img_res.status_code == 201, img_res.text
    img_src = img_res.json()
    assert img_src["folder_id"] is not None

    # Protected supplementary folder cannot be renamed or deleted
    folders = client.get(f"/api/v1/notebooks/{nb['id']}/source-folders").json()
    supp_folders = [f for f in folders if f["system_kind"] == "supplementary"]
    assert len(supp_folders) == 1
    assert supp_folders[0]["name"] == "补充资料"
    assert supp_folders[0]["id"] == img_src["folder_id"]
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb['id']}/source-folders/{supp_folders[0]['id']}",
            headers=WRITE,
            json={"name": "改名"},
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"/api/v1/notebooks/{nb['id']}/source-folders/{supp_folders[0]['id']}",
            headers=WRITE,
        ).status_code
        == 409
    )

    # Re-pasting identical screenshot with dedupe_reuse=1 returns 200 with same source ID
    dup_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources?folder_kind=supplementary&dedupe_reuse=1",
        headers=WRITE,
        files={"file": ("截图_重复.png", png_bytes, "image/png")},
    )
    assert dup_res.status_code == 200
    assert dup_res.json()["id"] == img_src["id"]

    # Index standalone image via Vision slot and verify ImageLocator chunk
    idx_img = _ensure_indexed(client, nb["id"], img_src["id"])
    assert idx_img["index_status"] == "ready"

    # Ask about the pasted screenshot in the same turn -> auto-attaches image & cites S1
    captured_visual_request["saw_image"] = False
    turn = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "帮我解一下这道题的均衡价格",
            "mode": "sources_only",
            "selected_source_ids": [img_src["id"]],
            "provider": "hub",
            "provider_id": prov["id"],
            "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
            "model": "gpt-4o",
            "response_format": "v3",
        },
    )
    assert turn.status_code == 200
    events = _parse_sse_events(turn.text)
    assert events[-1][0] == "completed", events[-1]
    assert captured_visual_request["saw_image"] is True
    cits = events[-1][1]["messages"][1]["content_json"]["citations"]
    assert cits[0]["locator"]["kind"] == "image"

    # 3) Spreadsheet (.csv) structured indexing with SpreadsheetLocator
    csv_bytes = "年份,GDP增长率,CPI通胀\n2023,5.2%,0.2%\n2024,5.0%,0.3%\n".encode("utf-8")
    csv_src = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={"file": ("宏观指标.csv", csv_bytes, "text/csv")},
    ).json()
    idx_csv = _ensure_indexed(client, nb["id"], csv_src["id"])
    assert idx_csv["index_status"] == "ready"
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            chunks = index_store.load_current_chunks(conn, nb["id"], [csv_src["id"]])
            assert any(
                c.locator.kind == "spreadsheet"
                and c.locator.sheet == "数据"
                and "GDP增长率" in c.text
                and "5.2%" in c.text
                for c in chunks
            )


def test_pageindex_outline_tree_and_cloud_embedding_slot(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    client, mgr = isolated_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "长教材与向量"}).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "PageIndex测试"}
    ).json()

    # Build a >46,000-char structured multi-chapter textbook (exceeds 45k direct_read threshold)
    filler = "这是用于模拟长篇教材正文推导与案例说明的稳定语料段落，讨论一般均衡与资源配置效率。" * 450
    long_md = (
        f"# 第一章 导论与稀缺性\n\n{filler}\n\n"
        f"# 第二章 垄断市场与价格歧视\n\n三级价格歧视要求在不同弹性子市场分别定价，使各市场边际收益等于边际成本。\n\n{filler}\n\n"
        f"# 第三章 外部性与科斯定理\n\n当产权明晰且交易成本为零时，私人协商即可实现帕累托最优资源配置。\n\n{filler}\n"
    )
    assert len(long_md) > 46_000

    # Configure OpenAI-compat provider for both chat and cloud embedding
    prov = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "openai", "name": "CloudAI", "api_key": "sk-cloud-999999"},
    ).json()
    client.put(
        "/api/v1/providers/slots",
        headers=WRITE,
        json={
            "slots": [
                {"slot": "chat", "provider_id": prov["id"], "model_id": "gpt-4.1-mini"},
                {"slot": "embedding", "provider_id": prov["id"], "model_id": "text-embedding-3-small"},
            ]
        },
    )
    client.put(
        "/api/v1/knowledge/parsers/settings",
        headers=WRITE,
        json={"embedding_backend": "provider_slot", "retrieval_strategy": "auto"},
    )

    seen_evidence_text = {"text": ""}
    sent_embedding_inputs: list[str] = []

    def cloud_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path.endswith("/embeddings"):
            assert request.url.host == "api.openai.com"
            assert body["model"] == "text-embedding-3-small"
            inputs = body["input"]
            assert all(isinstance(value, str) for value in inputs)
            sent_embedding_inputs.extend(inputs)
            data = []
            for idx, txt in enumerate(inputs):
                # Deterministic 4-dim semantic vector distinguishing chapter topics
                vec = [
                    1.0 if "科斯" in txt or "外部性" in txt else 0.1,
                    1.0 if "价格歧视" in txt or "垄断" in txt else 0.1,
                    0.2,
                    0.2,
                ]
                data.append({"index": idx, "embedding": vec})
            return httpx.Response(200, json={"data": data})

        msgs = body.get("messages") or []
        seen_evidence_text["text"] = str(msgs[-1].get("content", ""))
        reply = json.dumps(
            {
                "blocks": [
                    {
                        "kind": "markdown",
                        "origin": "course",
                        "basis": "course_excerpt",
                        "markdown": "**科斯定理**指出：在产权明晰且交易成本为零时，私人协商可达成帕累托最优。",
                        "citation_ids": ["S1"],
                    }
                ]
            },
            ensure_ascii=False,
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    monkeypatch.setattr(hub_adapters, "DEFAULT_HUB_TRANSPORT", httpx.MockTransport(cloud_handler))

    # Upload & index the >46k textbook -> generates hierarchical source_outlines AND cloud embeddings!
    book = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={"file": ("中级微观经济学.md", long_md.encode("utf-8"), "text/markdown")},
    ).json()
    idx_res = _ensure_indexed(client, nb["id"], book["id"])
    assert idx_res["index_status"] == "ready"

    assert any("三级价格歧视要求" in value for value in sent_embedding_inputs)
    assert all(len(value) <= 2_000 for value in sent_embedding_inputs)
    expected_model_key = f"hub:{prov['id']}:text-embedding-3-small"
    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            outlines = index_store.load_source_outlines(conn, nb["id"], [book["id"]])
            _, nodes = outlines[book["id"]]
            assert len(nodes) == 3
            assert nodes[2]["title"] == "第三章 外部性与科斯定理"
            assert nodes[2]["chunk_end"] >= nodes[2]["chunk_start"]
            emb_cnt = conn.execute(
                "SELECT COUNT(*) FROM source_chunk_embeddings WHERE source_id = ? AND model_name = ?",
                (book["id"], expected_model_key),
            ).fetchone()[0]
            assert emb_cnt > 0

    # 1) PageIndex mode locates Chapter 3 directly via outline tree and sets retrieval_mode='pageindex'
    pi_turn = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "科斯定理成立的前提条件是什么？",
            "mode": "sources_only",
            "selected_source_ids": [book["id"]],
            "provider": "hub",
            "provider_id": prov["id"],
            "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
            "model": "gpt-4.1-mini",
            "response_format": "v3",
            "retrieval_strategy": "pageindex",
        },
    )
    assert pi_turn.status_code == 200
    pi_events = _parse_sse_events(pi_turn.text)
    assert pi_events[-1][0] == "completed"
    pi_ans = pi_events[-1][1]["messages"][1]["content_json"]
    assert pi_ans["retrieval_mode"] == "pageindex"
    assert "【目录章节：第三章 外部性与科斯定理】" in seen_evidence_text["text"]

    # 2) Hybrid mode uses cloud embedding slot vectors cleanly
    before_query = len(sent_embedding_inputs)
    hyb_turn = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "外部性与科斯协商",
            "mode": "sources_only",
            "selected_source_ids": [book["id"]],
            "provider": "hub",
            "provider_id": prov["id"],
            "recipients": dict(primary=prov["recipient_revision"], backup=None, vision=None),
            "model": "gpt-4.1-mini",
            "response_format": "v3",
            "retrieval_strategy": "hybrid",
        },
    )
    assert "外部性与科斯协商" in sent_embedding_inputs[before_query:]
    assert hyb_turn.status_code == 200
    hyb_events = _parse_sse_events(hyb_turn.text)
    assert hyb_events[-1][0] == "completed"
    assert hyb_events[-1][1]["messages"][1]["content_json"]["retrieval_mode"] == "hybrid"


def _make_minimal_docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>需求价格弹性定义与公式推导。</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    return buf.getvalue()


def _make_minimal_pptx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
            '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:sldSz cx="9144000" cy="6858000"/>'
            "</p:presentation>",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>第一章 边际效用</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
            "</p:sld>",
        )
    return buf.getvalue()


def test_local_cli_detection_enable_and_sandboxed_turn(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    from backend.workspace.providers import local_cli as local_cli_mod
    import sys

    client, _mgr = isolated_client

    # Without explicit valid binary, only agy_cli is shown (not launchable);
    # unimplemented CLIs and unconfigured claude_cli remain hidden.
    monkeypatch.delenv("EXAMNOTEBOOK_AGY_CLI_PATH", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", raising=False)
    monkeypatch.delenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(local_cli_mod, "DEFAULT_CLI_WHICH", lambda _name: None)

    overview = client.get("/api/v1/providers").json()
    clis = {c["preset_id"]: c for c in overview["local_clis"]}
    assert set(clis.keys()) == {"agy_cli"}
    assert clis["agy_cli"]["detected"] is False
    assert clis["agy_cli"]["launchable"] is False

    # Enabling agy_cli without an installed binary returns 503.
    restricted = client.post("/api/v1/providers/local-cli/agy_cli/enable", headers=WRITE)
    assert restricted.status_code == 503

    # Opting into the Claude profile unlocks its visibility and catalog.
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_PATH", sys.executable)
    monkeypatch.setenv("EXAMNOTEBOOK_CLAUDE_CLI_OAUTH_TOKEN", "isolated-test")
    overview_claude = client.get("/api/v1/providers").json()
    clis_claude = {c["preset_id"]: c for c in overview_claude["local_clis"]}
    assert clis_claude["claude_cli"]["detected"] is True
    assert clis_claude["claude_cli"]["launchable"] is True
    claude_resp = client.post("/api/v1/providers/local-cli/claude_cli/enable", headers=WRITE)
    assert claude_resp.status_code == 200, claude_resp.text
    claude_prov = claude_resp.json()
    assert claude_prov["protocol"] == "local_cli"
    assert claude_prov["has_api_key"] is False
    assert claude_prov["models"][0]["id"] == "sonnet"

    gem_resp = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={"preset_id": "gemini", "name": "Google Gemini API", "api_key": "AIza-test-123456"},
    )
    assert gem_resp.status_code == 201
    assert gem_resp.json()["id"] != claude_prov["id"]

    # Stream a v3 turn through local_cli runner and verify suggested_followup + delta
    async def fake_cli_runner(
        *,
        cfg,
        model,
        instructions,
        user_prompt,
        history_messages,
        visual_attachments,
        json_schema,
        timeout_seconds,
        on_text_delta,
    ):
        assert cfg.protocol == "local_cli"
        assert cfg.preset_id == "claude_cli"
        assert json_schema is not None
        assert "suggested_followup" in json_schema["properties"]
        payload = json.dumps(
            {
                "blocks": [
                    {
                        "kind": "markdown",
                        "origin": "general",
                        "markdown": "边际替代率递减规律源于凸性偏好。",
                        "citation_ids": [],
                    }
                ],
                "suggested_followup": "凸性偏好失效时无差异曲线会是什么形状？",
            },
            ensure_ascii=False,
        )
        if on_text_delta is not None:
            on_text_delta(payload)
        return {
            "output_text": payload,
            "input_tokens": 50,
            "output_tokens": 30,
            "model": model,
            "latency_ms": 120,
        }

    monkeypatch.setattr(local_cli_mod, "DEFAULT_LOCAL_CLI_RUNNER", fake_cli_runner)

    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "反重力测试"}).json()
    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "CLI 对话"}
    ).json()

    turn = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        headers=WRITE,
        json={
            "run_id": str(uuid.uuid4()),
            "question": "解释一下边际替代率递减",
            "mode": "free",
            "selected_source_ids": [],
            "provider": "hub",
            "provider_id": claude_prov["id"],
            "recipients": dict(primary=claude_prov["recipient_revision"], backup=None, vision=None),
            "model": "sonnet",
            "response_format": "v3",
        },
    )
    assert turn.status_code == 200
    events = _parse_sse_events(turn.text)
    assert events[-1][0] == "completed", events[-1]
    ans = events[-1][1]["messages"][1]["content_json"]
    assert ans["suggested_followup"] == "凸性偏好失效时无差异曲线会是什么形状？"


def test_followup_suggestion_toggle_and_empty_conversation_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data))
    monkeypatch.setenv("EXAMNOTEBOOK_SECRET_KEY", "test-v2-1-secret-key-2026")
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv(ocr.DISABLE_OCR_ENV, "1")

    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client:
        nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "自动清理与追问"}).json()
        c_keep = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "有消息会话"}
        ).json()
        c_empty_open = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "未关闭空会话"}
        ).json()
        c_empty_closed = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations", headers=WRITE, json={"title": "已关闭空会话"}
        ).json()

        # Default followup_suggestion_enabled=True -> offline turn includes suggested_followup
        turn_on = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{c_keep['id']}/turns",
            headers=WRITE,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "什么是机会成本？",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "offline",
            },
        )
        assert turn_on.status_code == 200
        ev_on = _parse_sse_events(turn_on.text)
        assert ev_on[-1][0] == "completed"
        assert ev_on[-1][1]["messages"][1]["content_json"].get("suggested_followup")

        # Turn off followup_suggestion_enabled -> next turn omits suggested_followup
        cur_settings = client.get("/api/v1/settings/learning").json()
        assert cur_settings["followup_suggestion_enabled"] is True
        cur_settings["followup_suggestion_enabled"] = False
        put_res = client.put("/api/v1/settings/learning", headers=WRITE, json=cur_settings)
        assert put_res.status_code == 200
        assert put_res.json()["followup_suggestion_enabled"] is False

        turn_off = client.post(
            f"/api/v1/notebooks/{nb['id']}/conversations/{c_keep['id']}/turns",
            headers=WRITE,
            json={
                "run_id": str(uuid.uuid4()),
                "question": "再举一个沉没成本的例子",
                "mode": "free",
                "selected_source_ids": [],
                "provider": "offline",
            },
        )
        assert turn_off.status_code == 200
        ev_off = _parse_sse_events(turn_off.text)
        assert ev_off[-1][0] == "completed"
        assert "suggested_followup" not in ev_off[-1][1]["messages"][1]["content_json"]

        # A stale frontend cannot prove ownership of any empty conversation.
        other = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "并行课程"}).json()
        other_draft = client.post(
            f"/api/v1/notebooks/{other['id']}/conversations", headers=WRITE, json={}
        ).json()
        clean = client.post(
            "/api/v1/conversations/cleanup-empty",
            headers=WRITE,
            json={"exclude_ids": [c_empty_open["id"]]},
        )
        assert clean.status_code == 200
        assert clean.json()["deleted_count"] == 0
        remaining_ids = {
            c["id"] for c in client.get(f"/api/v1/notebooks/{nb['id']}/conversations").json()
        }
        assert remaining_ids == {c_keep["id"], c_empty_open["id"], c_empty_closed["id"]}
        assert client.get(
            f"/api/v1/notebooks/{other['id']}/conversations/{other_draft['id']}/messages"
        ).status_code == 200
        safe = client.post("/api/v1/conversations/cleanup-empty", headers=WRITE, json={
            "notebook_id": nb["id"],
            "exclude_ids": [c_empty_open["id"]],
            "candidates": {row["id"]: row["updated_at"] for row in (c_keep, c_empty_closed, c_empty_open, other_draft)},
        })
        assert safe.json()["deleted_ids"] == [c_empty_closed["id"]]
        remaining_ids.remove(c_empty_closed["id"])

    # A restart preserves drafts as well as committed history.
    with TestClient(backend_app.app, base_url="http://127.0.0.1") as client2:
        after_restart = client2.get(f"/api/v1/notebooks/{nb['id']}/conversations").json()
        assert {c["id"] for c in after_restart} == remaining_ids
        assert client2.get("/demo").status_code == 404
        assert client2.get("/api/v1/messages/demo").status_code == 404


def test_mineru_multi_format_docx_pptx_and_image_indexing(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    client, mgr = isolated_client
    nb = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "MinerU多格式"}).json()

    put = client.put(
        "/api/v1/knowledge/parsers/settings",
        headers=WRITE,
        json={
            "pdf_parser": "mineru",
            "office_parser": "mineru",
            "image_parser": "mineru",
            "mineru_mode": "cloud_api",
            "mineru_api_base": "https://mineru.test/api/v4",
            "mineru_api_token": "mineru-multi-token-999",
            "fallback_to_builtin": False,
        },
    )
    assert put.status_code == 200, put.text
    assert put.json()["settings"]["office_parser"] == "mineru"
    assert put.json()["settings"]["image_parser"] == "mineru"

    zip_bytes = _make_mineru_zip()

    def mineru_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/file-urls/batch"):
            return httpx.Response(
                200,
                json={"code": 0, "data": {"batch_id": "b-multi", "file_urls": ["https://mineru.oss-cn-shanghai.aliyuncs.com/put"]}},
            )
        if request.url.host == "mineru.oss-cn-shanghai.aliyuncs.com":
            return httpx.Response(200)
        if "/extract-results/batch/" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "extract_result": [
                            {"state": "done", "full_zip_url": "https://cdn-mineru.openxlab.org.cn/multi.zip"}
                        ]
                    },
                },
            )
        if request.url.host == "cdn-mineru.openxlab.org.cn":
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    monkeypatch.setattr(mineru_mod, "DEFAULT_MINERU_TRANSPORT", httpx.MockTransport(mineru_handler))

    # 1) DOCX via MinerU
    docx_src = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={
            "file": (
                "讲义.docx",
                _make_minimal_docx_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    ).json()
    assert _ensure_indexed(client, nb["id"], docx_src["id"])["index_status"] == "ready"

    # 2) PPTX via MinerU
    pptx_src = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={
            "file": (
                "课件.pptx",
                _make_minimal_pptx_bytes(),
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
        },
    ).json()
    assert _ensure_indexed(client, nb["id"], pptx_src["id"])["index_status"] == "ready"

    # 3) Standalone image via MinerU
    img_src = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        headers=WRITE,
        files={"file": ("手写推导.png", _make_png_bytes(), "image/png")},
    ).json()
    assert _ensure_indexed(client, nb["id"], img_src["id"])["index_status"] == "ready"

    with mgr.lease() as store:
        with store.transaction(write=False) as conn:
            docx_chunks = index_store.load_current_chunks(conn, nb["id"], [docx_src["id"]])
            pptx_chunks = index_store.load_current_chunks(conn, nb["id"], [pptx_src["id"]])
            img_chunks = index_store.load_current_chunks(conn, nb["id"], [img_src["id"]])

            assert any(c.locator.kind == "parsed" and c.locator.page == 1 and "MRS_{12}" in c.text for c in docx_chunks)
            assert any(c.locator.kind == "parsed" and c.locator.page == 1 and "MRS_{12}" in c.text for c in pptx_chunks)
            assert any(
                c.locator.kind == "image" and c.locator.parser_id == "mineru" and "MRS_{12}" in c.text
                for c in img_chunks
            )
            for sid in (docx_src["id"], pptx_src["id"], img_src["id"]):
                meta = conn.execute(
                    "SELECT parser_id FROM source_parse_meta WHERE source_id = ?",
                    (sid,),
                ).fetchone()
                assert meta["parser_id"] == "mineru"


def test_mineru_large_pdf_retries_only_failed_part_and_keeps_original_page_numbers(
    isolated_client, monkeypatch,
):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, NumberObject

    client, manager = isolated_client
    writer = PdfWriter()
    for page_no in range(1, 202):
        page = writer.add_blank_page(400, 300)
        page[NameObject("/ProbePage")] = NumberObject(page_no)
    writer.add_outline_item(title="Second chapter", page_number=140)
    original = io.BytesIO()
    writer.write(original)

    uploaded: dict[str, list[int]] = {}
    submissions: list[str] = []
    fail_second_part = True

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/file-urls/batch"):
            name = json.loads(request.read())["files"][0]["name"].removesuffix(".pdf")
            submissions.append(name)
            return httpx.Response(200, json={
                "code": 0,
                "data": {"batch_id": name, "file_urls": [f"https://mineru.oss-cn-shanghai.aliyuncs.com/{name}"]},
            })
        batch = request.url.path.rsplit("/", 1)[-1]
        if request.method == "PUT":
            pages = PdfReader(io.BytesIO(request.read())).pages
            uploaded[batch] = [int(page["/ProbePage"]) for page in pages]
            return httpx.Response(200)
        if request.url.host == "cdn-mineru.openxlab.org.cn":
            pages = uploaded[batch]
            buff = io.BytesIO()
            with zipfile.ZipFile(buff, "w") as archive:
                archive.writestr("result_content_list.json", json.dumps([
                    {"type": "text", "page_idx": idx, "text": f"Synthetic original page {pages[idx]}"}
                    for idx in (0, len(pages) - 1)
                ]))
            return httpx.Response(200, content=buff.getvalue())
        if fail_second_part and batch == "pages-141-201":
            return httpx.Response(200, json={"data": {"extract_result": [{"state": "failed"}]}})
        return httpx.Response(200, json={
            "data": {"extract_result": [{"state": "done", "full_zip_url": f"https://cdn-mineru.openxlab.org.cn/{batch}"}]},
        })

    monkeypatch.setattr(mineru_mod, "DEFAULT_MINERU_TRANSPORT", httpx.MockTransport(upstream))
    assert client.put("/api/v1/knowledge/parsers/settings", headers=WRITE, json={
        "pdf_parser": "mineru", "mineru_api_token": "synthetic-token", "fallback_to_builtin": True,
    }).status_code == 200
    notebook = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "Long PDF"}).json()["id"]
    sources = f"/api/v1/notebooks/{notebook}/sources"
    uploaded_response = client.post(sources, headers=WRITE, files={
        "file": ("book.pdf", original.getvalue(), "application/pdf"),
    })
    assert uploaded_response.status_code == 201
    source = uploaded_response.json()["id"]

    failed = _wait_source_settled(client, notebook, source)
    assert failed["index_status"] == "failed"
    assert failed["index_pdf_progress"] == {"processed_pages": 140, "total_pages": 201}
    assert submissions == ["pages-1-140", "pages-141-201"]
    assert client.get(f"{sources}/{source}/file").content == original.getvalue()

    fail_second_part = False
    retry = client.post(f"{sources}/{source}/index", headers=WRITE)
    assert retry.status_code == 200, retry.text
    assert retry.json()["index_pdf_progress"] == {"processed_pages": 201, "total_pages": 201}
    assert submissions == ["pages-1-140", "pages-141-201", "pages-141-201"]
    assert uploaded["pages-1-140"] + uploaded["pages-141-201"] == list(range(1, 202))
    completed = _wait_source_settled(client, notebook, source)
    assert completed["index_parser"] == "mineru"
    assert completed["index_pdf_progress"] == {"processed_pages": 201, "total_pages": 201}
    with manager.lease() as store, store.transaction() as conn:
        chunks = index_store.load_current_chunks(conn, notebook, [source])
        assert [chunk.locator.page for chunk in chunks] == [1, 140, 141, 201]
        assert conn.execute("SELECT COUNT(*) FROM source_mineru_pdf_parts").fetchone()[0] == 0


def test_openrouter_modality_parsing_auto_select_and_forge_filtering(isolated_client, monkeypatch):
    from backend.workspace.providers import adapters as prov_adapters
    from backend.workspace.providers.registry import (
        is_text_chat_capable,
        select_default_enabled_aggregator_models,
    )

    assert prov_adapters.MAX_SSE_BYTES >= 32_000_000
    assert prov_adapters.MAX_OUTPUT_TEXT_BYTES >= 512_000

    client, _mgr = isolated_client

    # Seed an OpenRouter provider
    created = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "openrouter",
            "name": "OpenRouter",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": "sk-or-test-key",
        },
    )
    assert created.status_code == 201, created.text
    prov_id = created.json()["id"]

    fake_openrouter_payload = {
        "data": [
            {
                "id": "anthropic/claude-sonnet-4",
                "name": "Anthropic: Claude Sonnet 4",
                "context_length": 200000,
                "architecture": {"input_modalities": ["text", "image", "file"], "output_modalities": ["text"]},
                "supported_parameters": ["tools", "reasoning"],
                "pricing": {"prompt": "0.000003", "completion": "0.000015"},
            },
            {
                "id": "anthropic/claude-sonnet-4.5",
                "name": "Anthropic: Claude Sonnet 4.5",
                "context_length": 200000,
                "architecture": {"input_modalities": ["text", "image", "file"], "output_modalities": ["text"]},
                "supported_parameters": ["tools", "reasoning"],
                "pricing": {"prompt": "0.000003", "completion": "0.000015"},
            },
            {
                "id": "google/gemini-2.5-flash",
                "name": "Google: Gemini 2.5 Flash",
                "context_length": 1000000,
                "architecture": {"input_modalities": ["text", "image", "audio", "video"], "output_modalities": ["text"]},
                "supported_parameters": ["tools", "reasoning"],
                "pricing": {"prompt": "0.00000015", "completion": "0.0000006"},
            },
            {
                "id": "google/gemini-3.5-flash",
                "name": "Google: Gemini 3.5 Flash",
                "context_length": 1000000,
                "architecture": {"input_modalities": ["text", "image", "audio", "video"], "output_modalities": ["text"]},
                "supported_parameters": ["tools", "reasoning"],
                "pricing": {"prompt": "0.0000002", "completion": "0.0000008"},
            },
            {
                "id": "google/nano-banana-2",
                "name": "Google: Nano Banana 2 (Image Gen)",
                "context_length": 32768,
                "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image"]},
                "supported_parameters": [],
                "pricing": {"prompt": "0.000001", "completion": "0.00001"},
            },
            {
                "id": "google/lyria-3-pro",
                "name": "Google: Lyria 3 Pro",
                "context_length": 8192,
                "architecture": {"input_modalities": ["text"], "output_modalities": ["audio"]},
                "supported_parameters": [],
                "pricing": {"prompt": "0.000001", "completion": "0.00001"},
            },
            {
                "id": "openai/gpt-4o",
                "name": "OpenAI: GPT-4o",
                "context_length": 128000,
                "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
                "supported_parameters": ["tools"],
                "pricing": {"prompt": "0.0000025", "completion": "0.00001"},
            },
            {
                "id": "openai/gpt-5",
                "name": "OpenAI: GPT-5",
                "context_length": 256000,
                "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
                "supported_parameters": ["tools", "reasoning"],
                "pricing": {"prompt": "0.000003", "completion": "0.000012"},
            },
            {
                "id": "deepseek/deepseek-v3.2",
                "name": "DeepSeek: DeepSeek V3.2",
                "context_length": 128000,
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                "supported_parameters": ["tools"],
                "pricing": {"prompt": "0.0000002", "completion": "0.0000004"},
            },
            {
                "id": "deepseek/deepseek-v4.1-flash",
                "name": "DeepSeek: DeepSeek V4.1 Flash",
                "context_length": 128000,
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                "supported_parameters": ["tools", "reasoning"],
                "pricing": {"prompt": "0.0000001", "completion": "0.0000003"},
            },
            {
                "id": "qwen/qwen3-max",
                "name": "Qwen: Qwen3 Max",
                "context_length": 128000,
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                "supported_parameters": ["tools", "reasoning"],
                "pricing": {"prompt": "0.0000005", "completion": "0.0000015"},
            },
            {
                "id": "mistralai/mistral-large-2411",
                "name": "Mistral Large",
                "context_length": 128000,
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                "supported_parameters": ["tools"],
                "pricing": {"prompt": "0.000002", "completion": "0.000006"},
            },
            {
                "id": "openai/text-embedding-3-large",
                "name": "OpenAI Embedding 3 Large",
                "context_length": 8192,
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
                "supported_parameters": [],
                "pricing": {"prompt": "0.0000001", "completion": "0"},
            },
        ]
    }

    parsed = [
        prov_adapters._parse_openrouter_or_openai_model_item(item, preset_id="openrouter")
        for item in fake_openrouter_payload["data"]
    ]
    parsed = [m for m in parsed if m is not None]
    by_id = {m.id: m for m in parsed}

    # Verify modality parsing
    assert by_id["google/nano-banana-2"].output_modalities == ["image"]
    assert is_text_chat_capable(by_id["google/nano-banana-2"]) is False
    assert by_id["google/lyria-3-pro"].output_modalities == ["audio"]
    assert is_text_chat_capable(by_id["google/lyria-3-pro"]) is False
    assert is_text_chat_capable(by_id["openai/text-embedding-3-large"]) is False
    assert "pdf" in by_id["anthropic/claude-sonnet-4.5"].input_modalities
    assert by_id["anthropic/claude-sonnet-4.5"].supports_reasoning is True
    assert is_text_chat_capable(by_id["anthropic/claude-sonnet-4.5"]) is True

    # Auto-select picks latest per family across the 5 mainstream vendors and disables non-mainstream / non-text
    enabled_ids = select_default_enabled_aggregator_models(parsed)
    assert "anthropic/claude-sonnet-4.5" in enabled_ids
    assert "anthropic/claude-sonnet-4" not in enabled_ids
    assert "google/gemini-3.5-flash" in enabled_ids
    assert "google/gemini-2.5-flash" not in enabled_ids
    assert "openai/gpt-5" in enabled_ids
    assert "deepseek/deepseek-v4.1-flash" in enabled_ids
    assert "qwen/qwen3-max" in enabled_ids
    assert "mistralai/mistral-large-2411" not in enabled_ids
    assert "google/nano-banana-2" not in enabled_ids
    assert "google/lyria-3-pro" not in enabled_ids
    assert "openai/text-embedding-3-large" not in enabled_ids

    # Persist all models (initially all enabled) and verify POST /auto-select + Forge model filtering
    patch_resp = client.patch(
        f"/api/v1/providers/{prov_id}",
        headers=WRITE,
        json={"models": [m.model_dump() for m in parsed]},
    )
    assert patch_resp.status_code == 200, patch_resp.text

    auto_resp = client.post(f"/api/v1/providers/{prov_id}/models/auto-select", headers=WRITE)
    assert auto_resp.status_code == 200, auto_resp.text
    auto_body = auto_resp.json()
    assert sum(1 for m in auto_body["models"] if m["enabled"]) >= 5

    forge_models_resp = client.get("/api/v1/forge/models")
    assert forge_models_resp.status_code == 200, forge_models_resp.text
    forge_models = forge_models_resp.json()["models"]
    forge_model_ids = {m["model_id"] for m in forge_models if m["provider_id"] == prov_id}
    assert "google/nano-banana-2" not in forge_model_ids
    assert "google/lyria-3-pro" not in forge_model_ids
    assert "openai/text-embedding-3-large" not in forge_model_ids
    assert "mistralai/mistral-large-2411" not in forge_model_ids
    assert "deepseek/deepseek-v4.1-flash" in forge_model_ids
    assert "anthropic/claude-sonnet-4.5" in forge_model_ids

    # Verify API reasoning_efforts auto-enrichment & web_search_mode semantics
    claude_opt = next(m for m in forge_models if m["model_id"] == "anthropic/claude-sonnet-4.5")
    assert claude_opt["reasoning_efforts"] == ["off", "low", "medium", "high"]
    assert claude_opt["default_reasoning_effort"] == "medium"

    from backend.workspace.providers.registry import ProviderModelEntry, enrich_model_entry

    sonar = enrich_model_entry(
        ProviderModelEntry(id="perplexity/sonar-pro", display_name="Sonar Pro"),
        provider_preset_id="openrouter",
    )
    assert sonar.web_search_mode == "native"
    opt_web = enrich_model_entry(
        ProviderModelEntry(id="openai/gpt-5", display_name="GPT-5", supports_web_search=True, supports_reasoning=True),
        provider_preset_id="openrouter",
    )
    assert opt_web.web_search_mode == "optional"
    assert "high" in opt_web.reasoning_efforts

    # Direct toggle-only providers expose only off/on (P1-03)
    ds_direct = enrich_model_entry(
        ProviderModelEntry(id="deepseek-chat", display_name="DeepSeek Chat", supports_reasoning=True),
        provider_preset_id="deepseek",
    )
    assert ds_direct.reasoning_efforts == ["off", "on"]
    assert ds_direct.default_reasoning_effort == "on"


def test_anthropic_and_gemini_reasoning_400_fallback_and_honest_telemetry():
    import asyncio
    from backend.workspace.providers.adapters import run_hub_completion
    from backend.workspace.providers.registry import ProviderRuntimeConfig

    # 1. Anthropic Claude 4.7 sends adaptive thinking first, retries cleanly on 400 without thinking
    anth_bodies: list[dict[str, Any]] = []

    def anth_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read().decode("utf-8"))
        anth_bodies.append(body)
        if "thinking" in body:
            return httpx.Response(400, json={"error": {"message": "unsupported thinking config"}})
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "Anthropic fallback ok"}],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    anth_cfg = ProviderRuntimeConfig(
        id="p-anth",
        preset_id="anthropic",
        name="Anthropic",
        protocol="anthropic",
        base_url="https://api.anthropic.com/v1",
        api_key="sk-ant-test",
        enabled=True,
    )
    anth_res = asyncio.run(
        run_hub_completion(
            anth_cfg,
            model="claude-opus-4-7",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="medium",
            transport=httpx.MockTransport(anth_handler),
        )
    )
    assert len(anth_bodies) == 2
    assert anth_bodies[0].get("thinking") == {"type": "adaptive"}
    assert "thinking" not in anth_bodies[1]
    assert anth_res.output_text == "Anthropic fallback ok"
    assert anth_res.reasoning_effort is None

    # 2. Gemini 3 Pro sends thinkingLevel first, retries cleanly on 400 without thinkingConfig
    gem_bodies: list[dict[str, Any]] = []

    def gem_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read().decode("utf-8"))
        gem_bodies.append(body)
        if "thinkingConfig" in (body.get("generationConfig") or {}):
            return httpx.Response(400, json={"error": {"message": "invalid thinkingConfig"}})
        return httpx.Response(
            200,
            json=[{"candidates": [{"content": {"parts": [{"text": "Gemini fallback ok"}]}}]}],
        )

    gem_cfg = ProviderRuntimeConfig(
        id="p-gem",
        preset_id="gemini",
        name="Gemini",
        protocol="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key="gm-test",
        enabled=True,
    )
    gem_res = asyncio.run(
        run_hub_completion(
            gem_cfg,
            model="gemini-3-pro-preview",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="high",
            transport=httpx.MockTransport(gem_handler),
        )
    )
    assert len(gem_bodies) == 2
    assert gem_bodies[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "HIGH"}
    assert "thinkingConfig" not in (gem_bodies[1].get("generationConfig") or {})
    assert gem_res.output_text == "Gemini fallback ok"
    assert gem_res.reasoning_effort is None
    for cfg, model, handler, requests in (
        (gem_cfg, "gemini-3-pro-preview", gem_handler, gem_bodies),
        (anth_cfg, "claude-opus-4-7", anth_handler, anth_bodies),
        (anth_cfg, "claude-sonnet-4-5", anth_handler, anth_bodies),
    ):
        for value in (None, "", "auto", "default"):
            before = len(requests)
            asyncio.run(run_hub_completion(
                cfg, model=model, instructions="system", user_prompt="复杂证明" * 100,
                reasoning_effort=value, transport=httpx.MockTransport(handler),
            ))
            assert len(requests) == before + 1
            assert not {"thinking", "output_config", "reasoning"} & requests[-1].keys()
            assert "thinkingConfig" not in requests[-1].get("generationConfig", {})

    # 3. P1-03 truthful effort tiers, legacy saved catalog healing, and honest wire telemetry
    from backend.workspace.providers.registry import ProviderModelEntry, enrich_model_entry

    g3_pro = enrich_model_entry(
        ProviderModelEntry(
            id="gemini-3-pro-preview",
            display_name="Gemini 3 Pro Preview",
            supports_reasoning=True,
            reasoning_efforts=["low", "medium", "high"],
            default_reasoning_effort="medium",
        ),
        provider_preset_id="gemini",
    )
    assert g3_pro.reasoning_efforts == ["low", "high"]
    assert g3_pro.default_reasoning_effort == "high"

    g3_flash = enrich_model_entry(
        ProviderModelEntry(
            id="gemini-3-flash-preview",
            display_name="Gemini 3 Flash Preview",
            supports_reasoning=True,
            reasoning_efforts=["off", "low", "medium", "high"],
        ),
        provider_preset_id="gemini",
    )
    assert g3_flash.reasoning_efforts == ["minimal", "low", "medium", "high"]

    g38_flash = enrich_model_entry(
        ProviderModelEntry(
            id="gemini-3.8-flash",
            display_name="Gemini 3.8 Flash",
            supports_reasoning=True,
            reasoning_efforts=["minimal", "low", "medium", "high"],
        ),
        provider_preset_id="gemini",
    )
    assert g38_flash.reasoning_efforts == ["low", "medium", "high"]

    ds_legacy = enrich_model_entry(
        ProviderModelEntry(
            id="deepseek-chat",
            display_name="DeepSeek Chat",
            supports_reasoning=True,
            reasoning_efforts=["low", "medium", "high"],
            default_reasoning_effort="high",
        ),
        provider_preset_id="deepseek",
    )
    assert ds_legacy.reasoning_efforts == ["off", "on"]
    assert ds_legacy.default_reasoning_effort == "on"

    ds_reasoner_legacy = enrich_model_entry(
        ProviderModelEntry(
            id="deepseek-reasoner",
            display_name="DeepSeek Reasoner",
            supports_reasoning=True,
            reasoning_efforts=["low", "medium", "high"],
        ),
        provider_preset_id="deepseek",
    )
    assert ds_reasoner_legacy.reasoning_efforts == []

    # Wire check: direct DeepSeek with legacy "high" sends thinking.enabled and truthfully reports "on"
    ds_bodies: list[dict[str, Any]] = []

    def ds_ok(request: httpx.Request) -> httpx.Response:
        ds_bodies.append(json.loads(request.read().decode("utf-8")))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "DeepSeek ok"}}]},
        )

    ds_cfg = ProviderRuntimeConfig(
        id="p-ds",
        preset_id="deepseek",
        name="DeepSeek",
        protocol="openai_compat",
        base_url="https://api.deepseek.com/v1",
        api_key="ds-test",
        enabled=True,
    )
    ds_res = asyncio.run(
        run_hub_completion(
            ds_cfg,
            model="deepseek-chat",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="high",
            transport=httpx.MockTransport(ds_ok),
        )
    )
    assert ds_bodies[0].get("thinking") == {"type": "enabled"}
    assert ds_res.reasoning_effort == "on"

    # Wire check: Gemini 3 Flash with "off" sends MINIMAL and truthfully reports "minimal"
    g3f_bodies: list[dict[str, Any]] = []

    def g3f_ok(request: httpx.Request) -> httpx.Response:
        g3f_bodies.append(json.loads(request.read().decode("utf-8")))
        return httpx.Response(
            200,
            json=[{"candidates": [{"content": {"parts": [{"text": "Flash ok"}]}}]}],
        )

    g3f_res = asyncio.run(
        run_hub_completion(
            gem_cfg,
            model="gemini-3-flash-preview",
            instructions="sys",
            user_prompt="hi",
            reasoning_effort="off",
            transport=httpx.MockTransport(g3f_ok),
        )
    )
    assert g3f_bodies[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert g3f_res.reasoning_effort == "minimal"


def test_forge_free_generation_opt_in_vs_strict_grounding_default(isolated_client):
    from backend.workspace.common import WorkspaceError
    from backend.workspace.forge.grounding import collect_course_evidence

    client, mgr = isolated_client
    nb_id = client.post("/api/v1/notebooks", headers=WRITE, json={"title": "新高考数学一卷"}).json()["id"]

    with mgr.lease() as store, store.transaction() as conn:
        # Default strict mode still refuses empty sources
        with pytest.raises(WorkspaceError) as exc:
            collect_course_evidence(conn, nb_id, source_ids=[])
        assert exc.value.code == "forge_grounding_required"

        # Opt-in free generation succeeds cleanly with empty evidence
        bundle = collect_course_evidence(
            conn,
            nb_id,
            source_ids=[],
            allow_empty_evidence=True,
        )
        assert bundle.chunks == []
        assert bundle.conversation_excerpts == []
        prompt_text = bundle.render_prompt_context()
        assert "自由命题" in prompt_text or "通用学科知识" in prompt_text

    # Free-generation system prompt explicitly forbids cross-subject refusal ("可选方案如下")
    # and forbids Markdown ** bolding asterisks in exam body
    from backend.workspace.forge.exam_service import _build_exam_system_prompt

    free_sys = _build_exam_system_prompt("training", "blank_plus_key", "default", free_generation=True)
    assert "自由命题模式" in free_sys
    assert "严禁以" in free_sys and "拒答" in free_sys
    assert "严禁在正文或标号上使用" in free_sys


def test_manual_image_reindex_can_choose_engine_and_preserves_existing_index(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    from PIL import ImageDraw

    from backend.workspace.knowledge.parsers import image_parser

    client, _ = isolated_client
    notebook = client.post(
        "/api/v1/notebooks", headers=WRITE, json={"title": "Image reindexing"}
    ).json()
    sources = f"/api/v1/notebooks/{notebook['id']}/sources"
    config = client.put(
        "/api/v1/knowledge/parsers/settings", headers=WRITE, json={"image_parser": "local_ocr"}
    )
    assert config.status_code == 200

    image = Image.new("RGB", (320, 120), "white")
    ImageDraw.Draw(image).text((20, 45), "SOURCE INDEX TEST", fill="black")
    original = io.BytesIO()
    image.save(original, format="PNG")
    source = client.post(
        sources, headers=WRITE, files={"file": ("index.png", original.getvalue(), "image/png")}
    ).json()
    _wait_source_settled(client, notebook["id"], source["id"])
    index_url = f"{sources}/{source['id']}/index"

    calls = []

    def vision(*_args, **_kwargs):
        calls.append("vision")
        return "Vision transcription"

    def winrt(paths):
        calls.append("winrt")
        result = ocr.OcrImageResult(str(paths[0]), True, 320, 120, "WinRT transcription", "WinRT transcription", ())
        return ocr.OcrBatchResult(True, "zh-Hans", ("zh-Hans",), {str(paths[0]): result})

    monkeypatch.setattr(image_parser, "_run_vision_transcribe_sync", vision)
    monkeypatch.setattr(image_parser, "_transcribe_with_tesseract", lambda *_: "Tesseract transcription")
    monkeypatch.setattr(image_parser, "ocr_image_files", winrt)

    via_vision = client.post(index_url, params={"image_method": "vision_llm"}, headers=WRITE)
    assert via_vision.status_code == 200, via_vision.text
    assert via_vision.json()["index_image_method"] == "vision_slot"
    assert calls == ["vision"]

    via_winrt = client.post(index_url, params={"image_method": "windows_ocr"}, headers=WRITE)
    assert via_winrt.status_code == 200, via_winrt.text
    assert via_winrt.json()["index_image_method"] == "local_ocr"
    assert calls == ["vision", "winrt"]

    via_auto = client.post(index_url, params={"image_method": "auto"}, headers=WRITE)
    assert via_auto.status_code == 200, via_auto.text
    assert via_auto.json()["index_image_method"] == "tesseract"
    assert calls == ["vision", "winrt"]

    monkeypatch.setattr(image_parser, "_run_vision_transcribe_sync", lambda *_args, **_kwargs: None)
    failed = client.post(index_url, params={"image_method": "vision_llm"}, headers=WRITE)
    assert failed.status_code == 422, failed.text
    properties = client.get(f"{sources}/{source['id']}/properties").json()
    assert properties["index_status"] == "ready"
    assert properties["index_image_method"] == "tesseract"

    text = client.post(
        sources, headers=WRITE, files={"file": ("notes.txt", b"index notes", "text/plain")}
    ).json()
    text_index_url = f"{sources}/{text['id']}/index"
    assert client.post(text_index_url, params={"image_method": "windows_ocr"}, headers=WRITE).status_code == 422
    assert client.post(index_url, params={"image_method": "invalid"}, headers=WRITE).status_code == 422
    assert client.post(index_url, params={"image_method": "windows_ocr", "parser_id": "mineru"}, headers=WRITE).status_code == 422
    assert client.get("/api/v1/knowledge/parsers").json()["settings"]["image_parser"] == "local_ocr"


def test_parser_overview_optionally_reports_image_engine_availability(isolated_client):
    client, _ = isolated_client
    overview = client.get("/api/v1/knowledge/parsers?include_image_methods=true")
    assert overview.status_code == 200, overview.text
    methods = {method["id"]: method for method in overview.json()["image_methods"]}
    assert set(methods) == {"vision_llm", "windows_ocr"}
    assert not methods["vision_llm"]["available"]
    assert not methods["windows_ocr"]["available"]
def test_model_catalog_merges_openrouter_modalities_without_truncation():
    import asyncio

    from backend.workspace.providers.adapters import fetch_provider_models
    from backend.workspace.providers.registry import ProviderModelEntry, ProviderRuntimeConfig, is_text_chat_capable

    image_id = "openai/gpt-image-2.6-flare"
    image = {"id": image_id, "architecture": {"output_modalities": ["image"]}}
    calls = []

    def upstream(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/images/models"):
            return httpx.Response(200, json={"data": [image, {**image, "id": "openai/gpt-image-2.6-sunburst"}]})
        if request.url.path.endswith("/audio/speech/models"):
            return httpx.Response(200, json={"data": [{"id": "minimax/speech-2.8-hd", "name": "MiniMax Speech 2.8 HD"}]})
        rows = [{"id": f"vendor/model-{index:03}"} for index in range(620)]
        if request.url.params.get("output_modalities") == "all":
            rows += [image, {"id": "media/render-video", "architecture": {"output_modalities": ["video"]}}]
        return httpx.Response(200, json={"data": rows})

    cfg = ProviderRuntimeConfig(
        "prov", "openrouter", "OpenRouter", "openai_compat", "https://openrouter.ai/api/v1", "", True,
        models=(ProviderModelEntry(id="vendor/model-619", display_name="Tail", enabled=True),
                ProviderModelEntry(id="vendor/my-model", display_name="Manual", enabled=True)),
    )
    rows = asyncio.run(fetch_provider_models(cfg, transport=httpx.MockTransport(upstream)))
    models = {row.id: row for row in rows}
    assert calls == ["/api/v1/models", "/api/v1/images/models", "/api/v1/audio/speech/models"]
    assert len(rows) == len(models) == 625
    assert models[image_id].output_modalities == ["image"]
    assert models[image_id].catalog_api == "images"
    assert models["minimax/speech-2.8-hd"].catalog_api == "audio"
    assert not models["minimax/speech-2.8-hd"].enabled
    assert not is_text_chat_capable(models["media/render-video"].model_copy(update={"enabled": True}))
    assert models["vendor/model-619"].enabled
    assert models["vendor/my-model"].enabled


def test_provider_catalog_pagination_uses_native_tokens_and_rejects_partial_failure():
    import asyncio

    from backend.workspace.common import WorkspaceError
    from backend.workspace.providers.adapters import fetch_provider_models
    from backend.workspace.providers.registry import ProviderRuntimeConfig

    for provider, base_url, cursor, first, last in [
        ("gemini", "https://generativelanguage.googleapis.com/v1beta", "pageToken",
         {"models": [{"name": "models/gemini-first"}], "nextPageToken": "page-2"},
         {"models": [{"name": "models/imagen-last", "supportedGenerationMethods": ["predict"]}]}),
        ("anthropic", "https://api.anthropic.com/v1", "after_id",
         {"data": [{"id": "claude-first"}], "has_more": True, "last_id": "page-2"},
         {"data": [{"id": "claude-last"}], "has_more": False}),
    ]:
        cfg = ProviderRuntimeConfig("prov", provider, provider, provider, base_url, "catalog-test", True)

        def upstream(request):
            return httpx.Response(200, json=last if request.url.params.get(cursor) == "page-2" else first)

        def partial(request):
            if request.url.params.get(cursor) == "page-2":
                return httpx.Response(403)
            return httpx.Response(200, json=first)

        rows = asyncio.run(fetch_provider_models(cfg, transport=httpx.MockTransport(upstream)))
        assert len(rows) == 2
        if provider == "gemini":
            assert rows[1].output_modalities == ["image"]
        with pytest.raises(WorkspaceError, match="同步"):
            asyncio.run(fetch_provider_models(cfg, transport=httpx.MockTransport(partial)))
