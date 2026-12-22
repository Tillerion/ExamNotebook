"""V2-6d Unified multi-vendor TTS adapter (OpenRouter, MiniMax domestic/international, OpenAI/SiliconFlow, Edge-TTS)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Literal

import aiohttp
import edge_tts
import httpx
from pydantic import BaseModel, Field

from ..common import WorkspaceError
from .public_network import (
    PublicAsyncTransport,
    PublicSyncTransport,
    _public_ip,
    personal_service,
    proxy_enabled,
    public_egress_enabled,
    service_options,
    system_proxy,
)
from .registry import (
    ProviderModelEntry,
    ProviderRuntimeConfig,
    get_provider_runtime,
    list_providers,
    resolve_slot_runtime,
)

_LOGGER = logging.getLogger(__name__)

TtsEngineKind = Literal["edge_tts", "openrouter", "minimax_native", "openai_compat"]

_EDGE_EGRESS_NOTICE = "受控出站模式下 Edge 语音已停用。请在设置中启用使用公网 HTTPS 的语音厂商。"

DEFAULT_PREVIEW_TEXT = "你好，这是当前音色和语速的播客试听效果，听起来自然流畅吗？"

EDGE_TTS_VOICES: tuple[dict[str, str], ...] = (
    {"id": "zh-CN-XiaoxiaoNeural", "label": "晓晓（女 · 自然知性）", "gender": "female", "lang": "zh-CN"},
    {"id": "zh-CN-YunxiNeural", "label": "云希（男 · 阳光清朗）", "gender": "male", "lang": "zh-CN"},
    {"id": "zh-CN-YunjianNeural", "label": "云健（男 · 沉稳讲解）", "gender": "male", "lang": "zh-CN"},
    {"id": "zh-CN-XiaoyiNeural", "label": "晓伊（女 · 轻快活泼）", "gender": "female", "lang": "zh-CN"},
    {"id": "zh-CN-YunyangNeural", "label": "云扬（男 · 播音质感）", "gender": "male", "lang": "zh-CN"},
    {"id": "en-US-AriaNeural", "label": "Aria (Female · Natural EN)", "gender": "female", "lang": "en-US"},
    {"id": "en-US-GuyNeural", "label": "Guy (Male · Warm EN)", "gender": "male", "lang": "en-US"},
)

MINIMAX_PRESET_VOICES: tuple[dict[str, str], ...] = (
    {"id": "female-shaonv", "label": "清甜女声 (female-shaonv)", "gender": "female", "lang": "zh-CN"},
    {"id": "male-qn-qingse", "label": "青涩男声 (male-qn-qingse)", "gender": "male", "lang": "zh-CN"},
    {"id": "female-yujie", "label": "知性御姐 (female-yujie)", "gender": "female", "lang": "zh-CN"},
    {"id": "male-qn-jingying", "label": "沉稳精英 (male-qn-jingying)", "gender": "male", "lang": "zh-CN"},
    {"id": "presenter_male", "label": "播客男主持 (presenter_male)", "gender": "male", "lang": "zh-CN"},
    {"id": "presenter_female", "label": "播客女主持 (presenter_female)", "gender": "female", "lang": "zh-CN"},
    {"id": "Chinese (Mandarin)_Warm_Bestie", "label": "温暖闺蜜 (Warm Bestie)", "gender": "female", "lang": "zh-CN"},
    {"id": "Chinese (Mandarin)_Gentleman", "label": "儒雅先生 (Gentleman)", "gender": "male", "lang": "zh-CN"},
    {"id": "English_expressive_narrator", "label": "Expressive Narrator (EN)", "gender": "male", "lang": "en-US"},
)

OPENAI_PRESET_VOICES: tuple[dict[str, str], ...] = (
    {"id": "coral", "label": "Coral（自然温暖）", "gender": "female", "lang": "multi"},
    {"id": "ash", "label": "Ash（沉稳磁性）", "gender": "male", "lang": "multi"},
    {"id": "alloy", "label": "Alloy（均衡中性）", "gender": "neutral", "lang": "multi"},
    {"id": "nova", "label": "Nova（清脆明亮）", "gender": "female", "lang": "multi"},
    {"id": "echo", "label": "Echo（舒缓男声）", "gender": "male", "lang": "multi"},
    {"id": "sage", "label": "Sage（知性讲解）", "gender": "female", "lang": "multi"},
)

SILICONFLOW_PRESET_VOICES: tuple[dict[str, str], ...] = (
    {"id": "FunAudioLLM/CosyVoice2-0.5B:alex", "label": "Alex（沉稳男声）", "gender": "male", "lang": "zh-CN"},
    {"id": "FunAudioLLM/CosyVoice2-0.5B:anna", "label": "Anna（清亮女声）", "gender": "female", "lang": "zh-CN"},
    {"id": "FunAudioLLM/CosyVoice2-0.5B:bella", "label": "Bella（温柔女声）", "gender": "female", "lang": "zh-CN"},
    {"id": "FunAudioLLM/CosyVoice2-0.5B:benjamin", "label": "Benjamin（低沉男声）", "gender": "male", "lang": "zh-CN"},
    {"id": "FunAudioLLM/CosyVoice2-0.5B:claire", "label": "Claire（柔和知性）", "gender": "female", "lang": "zh-CN"},
    {"id": "FunAudioLLM/CosyVoice2-0.5B:david", "label": "David（清晰播报）", "gender": "male", "lang": "zh-CN"},
)

_OPENROUTER_TTS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_OPENROUTER_TTS_TTL = 600.0


class TtsVoiceOption(BaseModel):
    id: str
    label: str
    gender: str = "neutral"
    lang: str = "zh-CN"


class TtsModelOption(BaseModel):
    key: str
    engine: TtsEngineKind
    provider_id: str | None = None
    provider_name: str
    preset_id: str | None = None
    vendor: str | None = None
    model_id: str
    display_name: str
    is_free: bool = False
    is_default: bool = False
    speed_min: float = 0.7
    speed_max: float = 1.4
    supports_instructions: bool = False
    supports_minimax_tags: bool = False
    voices: list[TtsVoiceOption] = Field(default_factory=list)


class TtsOptionsResponse(BaseModel):
    default_key: str
    models: list[TtsModelOption] = Field(default_factory=list)
    edge_disabled_reason: str | None = None


def ensure_tts_engine_allowed(engine: TtsEngineKind) -> None:
    if engine == "edge_tts" and public_egress_enabled() and not personal_service():
        raise WorkspaceError(403, "tts_edge_disabled", _EDGE_EGRESS_NOTICE)


def _tts_client_options(
    transport_type: type[PublicAsyncTransport] | type[PublicSyncTransport],
) -> dict[str, Any]:
    options: dict[str, Any] = {"follow_redirects": False}
    if public_egress_enabled():
        options.update(service_options(transport_type))
    return options


def _reject_tts_redirect(status_code: int) -> None:
    if 300 <= status_code < 400:
        raise WorkspaceError(502, "tts_redirect_blocked", "语音服务返回了跳转，已停止请求。请检查服务地址。")


def _detect_tts_engine(cfg: ProviderRuntimeConfig, model_id: str) -> TtsEngineKind:
    base = (cfg.base_url or "").lower()
    preset = (cfg.preset_id or "").lower()
    if preset == "openrouter" or "openrouter.ai" in base:
        return "openrouter"
    if (
        preset == "minimax"
        or "minimaxi.com" in base
        or "minimax.io" in base
        or "minimax.chat" in base
    ):
        return "minimax_native"
    return "openai_compat"


def _is_minimax_speech_model(model_id: str) -> bool:
    low = (model_id or "").lower()
    return "speech-2" in low or "speech-0" in low or ("minimax" in low and "speech" in low)


def prepare_text_for_tts(text: str, *, supports_minimax_tags: bool = False) -> str:
    """Clean spoken script text and adapt MiniMax pause/interjection tags to target engine capabilities."""
    s = (text or "").strip()
    placeholders: dict[str, str] = {}
    if supports_minimax_tags:
        def _keep_pause(m: re.Match[str]) -> str:
            tok = f"\x00MMPAUSE{len(placeholders)}\x00"
            placeholders[tok] = m.group(0)
            return tok

        s = re.sub(r"<#[\d.]+#>", _keep_pause, s)
    else:
        # Strip MiniMax pause markers and interjection tags BEFORE markdown stripping so '#'/'<' aren't mangled
        s = re.sub(r"<#[\d.]+#>", "，", s)
        s = re.sub(
            r"\((?:laughs|chuckle|coughs|clear-throat|groans|breath|pant|inhale|exhale|gasps|sniffs|sighs|snorts|burps|lip-smacking|humming|hissing|emm|sneezes)\)",
            "",
            s,
            flags=re.IGNORECASE,
        )
    # Remove any accidental markdown formatting characters
    s = re.sub(r"[*_`#>]+", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    if supports_minimax_tags:
        for tok, orig in placeholders.items():
            s = s.replace(tok, orig)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_id3_frames(mp3_bytes: bytes) -> bytes:
    """Strip leading ID3v2 and trailing ID3v1 tags from an MP3 chunk for clean gapless concatenation."""
    data = mp3_bytes
    if len(data) >= 10 and data[:3] == b"ID3":
        # Synchsafe 28-bit integer size
        size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        offset = 10 + size
        if offset < len(data):
            data = data[offset:]
    if len(data) >= 128 and data[-128:-125] == b"TAG":
        data = data[:-128]
    return data


_MPEG1_L3_BITRATES = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
_MPEG2_L3_BITRATES = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
_MPEG1_SR = [44100, 48000, 32000, 0]
_MPEG2_SR = [22050, 24000, 16000, 0]
_MPEG25_SR = [11025, 12000, 8000, 0]


def estimate_mp3_duration_seconds(mp3_bytes: bytes) -> float:
    """Parse MPEG audio frame headers in pure Python to measure exact MP3 playback duration."""
    data = strip_id3_frames(mp3_bytes)
    n = len(data)
    if n < 4:
        return 0.0
    pos = 0
    total_sec = 0.0
    frames = 0
    while pos + 4 <= n:
        if data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0:
            version_bits = (data[pos + 1] >> 3) & 0x03
            layer_bits = (data[pos + 1] >> 1) & 0x03
            bitrate_idx = (data[pos + 2] >> 4) & 0x0F
            sr_idx = (data[pos + 2] >> 2) & 0x03
            padding = (data[pos + 2] >> 1) & 0x01
            if version_bits == 1 or layer_bits != 1 or bitrate_idx in (0, 15) or sr_idx == 3:
                pos += 1
                continue
            if version_bits == 3:  # MPEG 1 Layer III
                bitrate = _MPEG1_L3_BITRATES[bitrate_idx] * 1000
                sr = _MPEG1_SR[sr_idx]
                samples = 1152
                frame_len = int((144 * bitrate) // sr) + padding
            else:  # MPEG 2 / 2.5 Layer III
                bitrate = _MPEG2_L3_BITRATES[bitrate_idx] * 1000
                sr = _MPEG2_SR[sr_idx] if version_bits == 2 else _MPEG25_SR[sr_idx]
                samples = 576
                frame_len = int((72 * bitrate) // sr) + padding
            if frame_len < 4 or pos + frame_len > n:
                return 0.0
            total_sec += samples / float(sr)
            frames += 1
            pos += frame_len
        else:
            pos += 1
    if frames > 0:
        return round(total_sec, 3)
    # A byte count alone cannot distinguish a recording from an HTTP error page.
    return 0.0


def _fetch_openrouter_tts_models(cfg: ProviderRuntimeConfig) -> list[dict[str, Any]]:
    cache_key = f"{cfg.id}:{cfg.base_url}"
    now = time.monotonic()
    cached = _OPENROUTER_TTS_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _OPENROUTER_TTS_TTL:
        return cached[1]
    base = cfg.base_url.rstrip("/")
    url = f"{base}/audio/speech/models"
    headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
    try:
        with httpx.Client(timeout=8.0, **_tts_client_options(PublicSyncTransport)) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code == 200:
                payload = resp.json()
                raw_list = payload.get("data") if isinstance(payload, dict) else payload
                if isinstance(raw_list, list):
                    _OPENROUTER_TTS_CACHE[cache_key] = (now, raw_list)
                    return raw_list
    except (httpx.HTTPError, WorkspaceError, ValueError) as exc:
        _LOGGER.debug("OpenRouter TTS model discovery fallback: %s", type(exc).__name__)
    return []


def _voices_for_model(engine: TtsEngineKind, model_id: str, preset_id: str = "", raw_meta: dict[str, Any] | None = None) -> list[TtsVoiceOption]:
    if raw_meta:
        # Extract dynamic voice enum published by OpenRouter /audio/speech/models if present
        raw_voices = raw_meta.get("voices") or raw_meta.get("supported_voices") or []
        if isinstance(raw_voices, list) and raw_voices:
            out: list[TtsVoiceOption] = []
            for v in raw_voices[:40]:
                if isinstance(v, str) and v.strip():
                    out.append(TtsVoiceOption(id=v.strip(), label=v.strip()))
                elif isinstance(v, dict) and v.get("id"):
                    vid = str(v["id"]).strip()
                    vname = str(v.get("name") or v.get("display_name") or vid).strip()
                    out.append(TtsVoiceOption(id=vid, label=vname))
            if out:
                return out
    if engine == "edge_tts":
        return [TtsVoiceOption(**v) for v in EDGE_TTS_VOICES]
    if engine == "minimax_native" or _is_minimax_speech_model(model_id):
        return [TtsVoiceOption(**v) for v in MINIMAX_PRESET_VOICES]
    if preset_id == "siliconflow" or "cosyvoice" in model_id.lower():
        return [TtsVoiceOption(**v) for v in SILICONFLOW_PRESET_VOICES]
    return [TtsVoiceOption(**v) for v in OPENAI_PRESET_VOICES]


def _enabled_tts_model(model: ProviderModelEntry) -> bool:
    return model.enabled and (
        "tts" in (model.slots or [])
        or "audio" in (model.output_modalities or [])
        or _is_minimax_speech_model(model.id)
        or any(k in model.id.lower() for k in ("tts", "cosyvoice", "fish-speech", "speech-"))
    )


def resolve_selected_tts_provider(
    conn: sqlite3.Connection, engine: TtsEngineKind, provider_id: str | None, model_id: str,
) -> ProviderRuntimeConfig:
    """Recheck the current opt-in before using a cloud voice, including a cached preview or retry."""
    if not provider_id:
        raise WorkspaceError(422, "tts_provider_required", "请重新选择语音厂商。")
    cfg = get_provider_runtime(conn, provider_id, require_enabled=True)
    if model_id and cfg.protocol not in ("codex_siwc", "local_cli") and engine == _detect_tts_engine(cfg, model_id):
        if any(model.id == model_id and _enabled_tts_model(model) for model in cfg.models):
            return cfg
        binding = resolve_slot_runtime(conn, "tts")
        if binding and (binding[0].id, binding[1]) == (provider_id, model_id):
            return cfg
    raise WorkspaceError(422, "tts_model_unavailable", "所选语音模型不可用，请刷新并重新选择配音模型。")


def list_selectable_tts_options(conn: sqlite3.Connection, *, fetch_remote: bool = False) -> TtsOptionsResponse:
    """List configured cloud models and Edge when the server policy permits it."""
    restricted = public_egress_enabled() and not personal_service()
    options: list[TtsModelOption] = []
    seen_keys: set[str] = set()

    slot_pair: tuple[str, str] | None = None
    try:
        resolved = resolve_slot_runtime(conn, "tts")
        if resolved is not None:
            scfg, smodel, _ = resolved
            if scfg.enabled and smodel:
                slot_pair = (scfg.id, smodel)
    except WorkspaceError:
        pass

    default_key = "" if restricted else "edge_tts::default"

    for prov in list_providers(conn):
        if not prov.enabled or prov.protocol in ("codex_siwc", "local_cli"):
            continue
        try:
            cfg = get_provider_runtime(conn, prov.id, require_enabled=True)
        except WorkspaceError:
            continue
        engine = _detect_tts_engine(cfg, "")

        # STRICT OPT-IN: only surface cloud TTS models explicitly enabled by the user in Settings
        # (or explicitly bound to the `tts` capability slot). Never silently inject unchecked models!
        selected_models: list[tuple[str, str, str | None, bool]] = []
        seen_prov_mids: set[str] = set()
        for m in prov.models:
            is_bound_slot = bool(slot_pair and slot_pair == (prov.id, m.id))
            if _enabled_tts_model(m) or is_bound_slot:
                if m.id not in seen_prov_mids:
                    seen_prov_mids.add(m.id)
                    m_vendor = m.vendor or (m.id.split("/", 1)[0] if "/" in m.id else None)
                    selected_models.append((m.id, m.display_name or m.id, m_vendor, bool(m.is_free)))
        if slot_pair and slot_pair[0] == prov.id and slot_pair[1] not in seen_prov_mids:
            seen_prov_mids.add(slot_pair[1])
            s_vendor = slot_pair[1].split("/", 1)[0] if "/" in slot_pair[1] else None
            selected_models.append((slot_pair[1], slot_pair[1], s_vendor, False))

        if not selected_models:
            continue

        remote_by_id: dict[str, dict[str, Any]] = {}
        if engine == "openrouter" and fetch_remote:
            for item in _fetch_openrouter_tts_models(cfg):
                mid_r = str(item.get("id") or "").strip()
                if mid_r:
                    remote_by_id[mid_r] = item

        for mid, label, m_vendor, m_is_free in selected_models:
            key = f"{engine}:{prov.id}:{mid}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            is_def = bool(slot_pair and slot_pair == (prov.id, mid))
            if is_def:
                default_key = key
            is_mm = engine == "minimax_native" or _is_minimax_speech_model(mid)
            is_eleven = "elevenlabs" in mid.lower()
            smin = 0.7 if is_eleven else (0.5 if is_mm else 0.25)
            smax = 1.2 if is_eleven else (2.0 if is_mm else 4.0)
            options.append(
                TtsModelOption(
                    key=key,
                    engine=engine,
                    provider_id=prov.id,
                    provider_name=prov.name,
                    preset_id=prov.preset_id,
                    vendor=m_vendor,
                    model_id=mid,
                    display_name=label,
                    is_free=m_is_free,
                    is_default=is_def,
                    speed_min=smin,
                    speed_max=smax,
                    supports_instructions="gpt-4o-mini-tts" in mid.lower(),
                    supports_minimax_tags=is_mm,
                    voices=_voices_for_model(engine, mid, prov.preset_id, remote_by_id.get(mid)),
                )
            )

    # Edge uses its own WebSocket stack and cannot use the public HTTPS transport.
    if restricted:
        if not default_key and options:
            options[0].is_default = True
            default_key = options[0].key
        return TtsOptionsResponse(default_key=default_key, models=options, edge_disabled_reason=_EDGE_EGRESS_NOTICE)

    edge_opt = TtsModelOption(
        key="edge_tts::default",
        engine="edge_tts",
        provider_id=None,
        provider_name="微软 Edge 神经语音",
        preset_id="edge_tts",
        vendor="microsoft",
        model_id="edge-neural",
        display_name="Edge Neural TTS（免费开箱即用）",
        is_free=True,
        is_default=(default_key == "edge_tts::default"),
        speed_min=0.7,
        speed_max=1.4,
        supports_instructions=False,
        supports_minimax_tags=False,
        voices=[TtsVoiceOption(**v) for v in EDGE_TTS_VOICES],
    )
    options.append(edge_opt)

    return TtsOptionsResponse(default_key=default_key, models=options)


class _EdgeConnector(aiohttp.TCPConnector):
    """Check each WS connection, including redirects, before opening a socket."""

    host = "speech.platform.bing.com"

    def __init__(self, proxy):
        super().__init__(force_close=True, use_dns_cache=False)
        self.expected_proxy = proxy

    async def connect(self, req, *args, **kwargs):
        if (req.url.scheme != "wss" or req.url.host != self.host or req.url.port != 443
                or req.url.path != "/consumer/speech/synthesize/readaloud/edge/v1"
                or req.url.user is not None
                or (str(req.proxy) if req.proxy else None) != self.expected_proxy):
            raise WorkspaceError(403, "tts_destination", "语音服务地址或代理未获允许。")
        if self.expected_proxy:
            await self.checked_address()
        return await super().connect(req, *args, **kwargs)

    async def checked_address(self):
        return await asyncio.wait_for(asyncio.to_thread(
            _public_ip, httpx.URL("https://" + self.host), configured=True), timeout=10)

    async def _resolve_host(self, host, port, *args, **kwargs):
        if host == self.host:
            host = await self.checked_address()
        return await super()._resolve_host(host, port, *args, **kwargs)


async def _synth_edge_tts(text: str, voice: str, speed: float) -> bytes:
    clean_voice = voice.strip() or "zh-CN-XiaoxiaoNeural"
    clamped = max(0.7, min(1.4, float(speed or 1.0)))
    pct = round((clamped - 1.0) * 100)
    rate_str = f"+{pct}%" if pct >= 0 else f"{pct}%"
    ensure_tts_engine_allowed("edge_tts")
    proxy = system_proxy() if proxy_enabled() else None
    connector = _EdgeConnector(proxy) if personal_service() else None
    chunks: list[bytes] = []
    try:
        kwargs = {"proxy": proxy, "connector": connector} if connector is not None else {}
        comm = edge_tts.Communicate(text=text, voice=clean_voice, rate=rate_str, **kwargs)
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                chunks.append(bytes(chunk["data"]))
    except WorkspaceError:
        raise
    except Exception:
        if connector is not None:
            raise WorkspaceError(502, "tts_unavailable", "Edge 语音暂时不可用。") from None
        raise
    finally:
        if connector is not None:
            await connector.close()
    raw = b"".join(chunks)
    if not raw:
        raise WorkspaceError(502, "tts_empty_audio", "Edge 语音合成未返回有效音频数据，请稍后重试。")
    return raw


async def _synth_minimax_native(
    cfg: ProviderRuntimeConfig,
    *,
    model_id: str,
    text: str,
    voice: str,
    speed: float,
    timeout_seconds: float = 60.0,
) -> bytes:
    """MiniMax native T2A v2 adapter — seamlessly supports BOTH api.minimaxi.com (CN) & api.minimax.io (Intl)."""
    base = cfg.base_url.rstrip("/")
    if base.endswith("/t2a_v2"):
        url = base
    elif base.endswith("/v1"):
        url = f"{base}/t2a_v2"
    else:
        url = f"{base}/v1/t2a_v2"

    clamped_speed = round(max(0.5, min(2.0, float(speed or 1.0))), 2)
    body: dict[str, Any] = {
        "model": model_id or "speech-2.8-hd",
        "text": text,
        "stream": False,
        "output_format": "hex",
        "voice_setting": {
            "voice_id": voice.strip() or "female-shaonv",
            "speed": clamped_speed,
            "vol": 1.0,
            "pitch": 0,
        },
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "mp3",
            "channel": 1,
        },
    }
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds, **_tts_client_options(PublicAsyncTransport)) as client:
            resp = await client.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise WorkspaceError(502, "tts_upstream_error", f"MiniMax 语音接口网络异常：{type(exc).__name__}") from exc

    _reject_tts_redirect(resp.status_code)
    if resp.status_code >= 400:
        raise WorkspaceError(
            502 if resp.status_code >= 500 else resp.status_code,
            "tts_upstream_error",
            f"MiniMax 语音合成失败（HTTP {resp.status_code}），请核对国内版(api.minimaxi.com)/国际版(api.minimax.io)域名与 API Key 是否匹配。",
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        raise WorkspaceError(502, "tts_invalid_response", "MiniMax 语音接口返回了非 JSON 响应。") from exc

    base_resp = payload.get("base_resp") or {}
    status_code = int(base_resp.get("status_code") or 0)
    if status_code != 0:
        msg = "请检查语音配置" if public_egress_enabled() else str(base_resp.get("status_msg") or "未知错误")[:160]
        raise WorkspaceError(502, "tts_upstream_error", f"MiniMax 语音合成报错（{status_code}）：{msg}")

    hex_audio = (payload.get("data") or {}).get("audio")
    if not isinstance(hex_audio, str) or not hex_audio.strip():
        raise WorkspaceError(502, "tts_empty_audio", "MiniMax 未返回音频数据。")
    try:
        return bytes.fromhex(hex_audio.strip())
    except ValueError as exc:
        raise WorkspaceError(502, "tts_invalid_response", "MiniMax 返回的音频编码无法解码。") from exc


async def _synth_openai_or_openrouter(
    cfg: ProviderRuntimeConfig,
    *,
    engine: Literal["openrouter", "openai_compat"],
    model_id: str,
    text: str,
    voice: str,
    speed: float,
    instructions: str = "",
    timeout_seconds: float = 60.0,
) -> bytes:
    """OpenAI / OpenRouter / SiliconFlow unified /audio/speech adapter."""
    base = cfg.base_url.rstrip("/")
    url = base if base.endswith("/audio/speech") else f"{base}/audio/speech"

    is_eleven = "elevenlabs" in (model_id or "").lower()
    smin, smax = (0.7, 1.2) if is_eleven else (0.5, 2.0)
    clamped_speed = round(max(smin, min(smax, float(speed or 1.0))), 2)

    default_voice = "female-shaonv" if _is_minimax_speech_model(model_id) else "coral"
    body: dict[str, Any] = {
        "model": model_id,
        "input": text,
        "voice": voice.strip() or default_voice,
        "response_format": "mp3",
        "speed": clamped_speed,
    }
    if instructions.strip() and "gpt-4o-mini-tts" in (model_id or "").lower():
        body["instructions"] = instructions.strip()[:400]

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    if engine == "openrouter":
        headers["HTTP-Referer"] = "https://examnotebook.local"
        headers["X-Title"] = "ExamNotebook Forge Audio"

    try:
        async with httpx.AsyncClient(timeout=timeout_seconds, **_tts_client_options(PublicAsyncTransport)) as client:
            resp = await client.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise WorkspaceError(502, "tts_upstream_error", f"云端语音合成网络异常：{type(exc).__name__}") from exc

    _reject_tts_redirect(resp.status_code)
    if resp.status_code >= 400:
        err_hint = ""
        try:
            err_json = resp.json()
            err_hint = "" if public_egress_enabled() else str((err_json.get("error") or {}).get("message") or err_json.get("detail") or "")[:180]
        except ValueError:
            err_hint = "" if public_egress_enabled() else (resp.text or "")[:140]
        raise WorkspaceError(
            502 if resp.status_code >= 500 else resp.status_code,
            "tts_upstream_error",
            f"云端语音合成失败（HTTP {resp.status_code}）{f'：{err_hint}' if err_hint else ''}",
        )

    raw = resp.content
    if not raw or len(raw) < 64:
        raise WorkspaceError(502, "tts_empty_audio", "云端语音模型返回了空音频。")
    return raw


async def synthesize_speech_bytes(
    conn: sqlite3.Connection | None,
    *,
    engine: TtsEngineKind,
    provider_id: str | None = None,
    model_id: str = "",
    text: str,
    voice: str = "",
    speed: float = 1.0,
    instructions: str = "",
    runtime_cfg: ProviderRuntimeConfig | None = None,
) -> bytes:
    """Synthesize a single spoken text turn into MP3 bytes using the chosen TTS backend."""
    ensure_tts_engine_allowed(engine)
    supports_mm = engine == "minimax_native" or _is_minimax_speech_model(model_id)
    cleaned = prepare_text_for_tts(text, supports_minimax_tags=supports_mm)
    if not cleaned:
        raise WorkspaceError(422, "invalid_input", "待合成的文本不能为空。")

    if engine == "edge_tts":
        return await _synth_edge_tts(cleaned, voice, speed)

    cfg = runtime_cfg
    if cfg is None:
        if conn is None or not provider_id:
            raise WorkspaceError(422, "tts_provider_required", "请选择已启用的云端语音厂商或切换到免费 Edge 语音。")
        cfg = get_provider_runtime(conn, provider_id, require_enabled=True)

    actual_engine = _detect_tts_engine(cfg, model_id)
    if actual_engine == "minimax_native":
        return await _synth_minimax_native(cfg, model_id=model_id, text=cleaned, voice=voice, speed=speed)
    return await _synth_openai_or_openrouter(
        cfg,
        engine=actual_engine,  # type: ignore[arg-type]
        model_id=model_id,
        text=cleaned,
        voice=voice,
        speed=speed,
        instructions=instructions,
    )


async def synthesize_cached_preview(
    cache_root: Path,
    *,
    conn: sqlite3.Connection | None,
    engine: TtsEngineKind,
    provider_id: str | None = None,
    model_id: str = "",
    voice: str = "",
    speed: float = 1.0,
    sample_text: str = "",
    runtime_cfg: ProviderRuntimeConfig | None = None,
) -> tuple[bytes, bool]:
    """Synthesize (or serve from local disk cache) a lightweight ~3-second voice/speed preview MP3."""
    ensure_tts_engine_allowed(engine)
    text = (sample_text or "").strip()[:60] or DEFAULT_PREVIEW_TEXT
    cache_dir = cache_root / "tts_preview_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    sig = hashlib.sha256(
        json.dumps(
            [engine, provider_id or "", model_id, voice, round(float(speed or 1.0), 2), text],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()[:24]
    cache_file = cache_dir / f"preview_{sig}.mp3"
    if cache_file.exists():
        cached = cache_file.read_bytes()
        if estimate_mp3_duration_seconds(cached) > 0:
            return cached, True

    audio_bytes = await synthesize_speech_bytes(
        conn,
        engine=engine,
        provider_id=provider_id,
        model_id=model_id,
        text=text,
        voice=voice,
        speed=speed,
        runtime_cfg=runtime_cfg,
    )
    if estimate_mp3_duration_seconds(audio_bytes) <= 0:
        raise WorkspaceError(502, "tts_invalid_audio", "试听音频缺失或损坏，请重新试听。")
    try:
        cache_file.write_bytes(audio_bytes)
    except OSError:
        pass
    return audio_bytes, False
