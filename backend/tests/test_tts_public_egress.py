"""Isolated voice requests through the configured egress policy."""

import asyncio
import socket

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app import app
from backend.workspace.common import WorkspaceError
from backend.workspace.forge import audio_service
from backend.workspace.providers import public_network, tts_adapter
from backend.workspace.providers.registry import ProviderRuntimeConfig


AUDIO = b"synthetic audio payload" * 8
PUBLIC_IP = "93.184.216.34"


def provider(preset: str, url: str) -> ProviderRuntimeConfig:
    return ProviderRuntimeConfig(
        id=preset, preset_id=preset, name="Synthetic voice provider", protocol="openai_compat",
        base_url=url, api_key="synthetic-test-token", enabled=True,
    )


@pytest.fixture
def transport_calls(monkeypatch):
    calls: list[httpx.Request] = []

    def mock_dns(host, port, **kwargs):
        address = "127.0.0.1" if host == "private.voice.test" else PUBLIC_IP
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def respond(request):
        calls.append(request)
        if request.headers["host"] == "redirect.voice.test":
            return httpx.Response(307, headers={"Location": "https://private.voice.test/voice"})
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "synthetic-tts", "voices": ["voice-1"]}]})
        if request.url.path.endswith("/t2a_v2"):
            return httpx.Response(200, json={"base_resp": {"status_code": 0}, "data": {"audio": AUDIO.hex()}})
        return httpx.Response(200, content=AUDIO)

    async def async_wire(self, request):
        return respond(request)

    def sync_wire(self, request):
        return respond(request)

    # Patch below the public transport so policy checks, DNS pinning, and redirects stay real.
    monkeypatch.setattr(public_network.socket, "getaddrinfo", mock_dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", async_wire)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", sync_wire)
    return calls


def speak(engine, cfg):
    return asyncio.run(tts_adapter.synthesize_speech_bytes(
        None, engine=engine, runtime_cfg=cfg, model_id="synthetic-tts", text="Fictional course material",
    ))


@pytest.mark.parametrize("engine,preset", [("minimax_native", "minimax"), ("openrouter", "openrouter"), ("openai_compat", "custom")])
def test_cloud_voice_pins_approved_host_under_public_policy(monkeypatch, transport_calls, engine, preset):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    monkeypatch.setenv("HTTPS_PROXY", "http://synthetic-proxy.invalid:8080")
    assert speak(engine, provider(preset, "https://approved.voice.test/v1")) == AUDIO
    assert len(transport_calls) == 1
    request = transport_calls[0]
    assert request.url.host == PUBLIC_IP
    assert request.headers["host"] == request.extensions["sni_hostname"] == "approved.voice.test"


@pytest.mark.parametrize("engine,preset", [("minimax_native", "minimax"), ("openai_compat", "custom")])
@pytest.mark.parametrize("url", ["http://approved.voice.test/v1", "https://private.voice.test/v1"])
def test_cloud_voice_blocks_disallowed_target_before_transport(monkeypatch, transport_calls, engine, preset, url):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    with pytest.raises(WorkspaceError) as failure:
        speak(engine, provider(preset, url))
    assert failure.value.code == "invalid_input"
    assert transport_calls == []


def test_voice_redirect_does_not_send_a_second_request(monkeypatch, transport_calls):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    with pytest.raises(WorkspaceError) as failure:
        speak("openai_compat", provider("custom", "https://redirect.voice.test/v1"))
    assert failure.value.code == "tts_redirect_blocked"
    assert [request.headers["host"] for request in transport_calls] == ["redirect.voice.test"]


def test_cloud_voice_catalog_applies_same_public_policy(monkeypatch, transport_calls):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    monkeypatch.setattr(tts_adapter, "_OPENROUTER_TTS_CACHE", {})
    assert tts_adapter._fetch_openrouter_tts_models(provider("openrouter", "https://private.voice.test/v1")) == []
    assert transport_calls == []
    items = tts_adapter._fetch_openrouter_tts_models(provider("openrouter", "https://approved.voice.test/v1"))
    assert [item["id"] for item in items] == ["synthetic-tts"]
    assert len(transport_calls) == 1
    assert transport_calls[0].url.host == PUBLIC_IP
    assert transport_calls[0].url.path == "/v1/audio/speech/models"


def test_edge_voice_is_disabled_before_preview_or_script_generation(monkeypatch, tmp_path):
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")

    async def forbidden(*args, **kwargs):
        pytest.fail("Neither Edge nor a script model may be called for a blocked audio job")

    monkeypatch.setattr(tts_adapter, "_synth_edge_tts", forbidden)
    monkeypatch.setattr(audio_service, "_generate_podcast_script", forbidden)
    with pytest.raises(WorkspaceError) as preview:
        asyncio.run(tts_adapter.synthesize_cached_preview(tmp_path, conn=None, engine="edge_tts"))
    assert preview.value.code == "tts_edge_disabled"
    assert not (tmp_path / "tts_preview_cache").exists()
    with pytest.raises(WorkspaceError) as create:
        asyncio.run(audio_service.create_audio_overview(None, "synthetic-course", audio_service.AudioOverviewCreateRequest()))
    assert create.value.code == "tts_edge_disabled"


def test_tts_options_only_offers_edge_when_policy_permits(monkeypatch, tmp_path):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", "1")
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        response = client.get("/api/v1/forge/tts/options")
        assert response.status_code == 200
        assert response.json()["models"] == []
        assert response.json()["default_key"] == ""
        monkeypatch.delenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY")
        standard = client.get("/api/v1/forge/tts/options").json()
        assert [item["key"] for item in standard["models"]] == ["edge_tts::default"]
        assert standard["default_key"] == "edge_tts::default"


def test_standard_policy_keeps_custom_http_tts(monkeypatch, transport_calls):
    monkeypatch.delenv("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY", raising=False)
    assert speak("openai_compat", provider("custom", "http://configured.voice.test/v1")) == AUDIO
    assert transport_calls[0].url.host == "configured.voice.test"
