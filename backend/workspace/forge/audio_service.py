"""V2-6d Audio Overview / Podcast workshop service (human-sounding 2-stage script + multi-vendor TTS synthesis)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager, suppress
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ..common import WorkspaceError
from ..db import WorkspaceStore, _sha256_file, utc_now
from ..providers import tts_adapter
from ..providers.registry import ProviderRuntimeConfig
from ..providers.tts_adapter import (
    TtsEngineKind,
    estimate_mp3_duration_seconds,
    strip_id3_frames,
)
from . import llm_bridge
from .grounding import collect_course_evidence
from .llm_bridge import resolve_forge_provider_runtime, try_parse_json_object
from .selection import collect_selection, finish_selection, selected_generation, selection_coverage
from .quiz_budget import quiz_request
from .models import ForgeModelSelectionMixin, GroundedCreateRequest

_LOGGER = logging.getLogger(__name__)

_AUDIO_FILE_SUFFIXES = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"})
_DELETE_BUSY_RETRIES = 3
_DELETE_BUSY_RETRY_DELAY_SECONDS = 0.025
_IN_FLIGHT_AUDIO_LOCK = threading.Lock()
_IN_FLIGHT_AUDIO_PATHS: set[Path] = set()

AudioFormatMode = Literal["solo_lecture", "duo_podcast"]
AudioStyleTone = Literal["conversational", "exam_sprint", "deep_story"]

_STYLE_DESC: dict[AudioStyleTone, str] = {
    "conversational": "像两个熟悉彼此的学长学姐在咖啡馆聊天复盘，轻松自然、多举生活化比喻、节奏轻快。",
    "exam_sprint": "考前高效串讲节奏，直击高频考点、常见陷阱与对比口诀，干脆利落不拖泥带水。",
    "deep_story": "先抛反直觉现象或真实场景引出悬念，再剥洋葱式拆解底层原理，听完恍然大悟。",
}


class AudioScriptTurn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    index: int = Field(default=0, ge=0)
    speaker: Literal["host", "guest"] = "host"
    speaker_name: str = Field(default="晓晓", max_length=40)
    text: str = Field(min_length=1, max_length=1500)
    start_sec: float = Field(default=0.0, ge=0.0)
    duration_sec: float = Field(default=0.0, ge=0.0)


class AudioScriptPreviewResponse(BaseModel):
    title: str
    format_mode: AudioFormatMode
    hooks: list[str] = Field(default_factory=list)
    turns: list[AudioScriptTurn] = Field(default_factory=list)


class AudioTtsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    engine: TtsEngineKind = "edge_tts"
    provider_id: str | None = None
    model_id: str = "edge-neural"
    host_voice: str = "zh-CN-XiaoxiaoNeural"
    guest_voice: str = "zh-CN-YunxiNeural"
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    instructions: str = Field(default="", max_length=300)


class AudioOverviewCreateRequest(GroundedCreateRequest):
    tool_kind = "audio_overview"
    title: str = Field(default="", max_length=120)
    source_ids: list[str] | None = Field(default=None, max_length=200)
    conversation_ids: list[str] | None = Field(default=None, max_length=200)
    format_mode: AudioFormatMode = "duo_podcast"
    style_tone: AudioStyleTone = "conversational"
    target_minutes: int = Field(default=3, ge=1, le=10)
    extra_prompt: str = Field(default="", max_length=2000)
    allow_free_generation: StrictBool = False
    focus_weak_points: bool = False
    tts: AudioTtsConfig = Field(default_factory=AudioTtsConfig)
    confirmed_turns: list[AudioScriptTurn] | None = Field(default=None, min_length=1, max_length=40)


class AudioPreviewTtsRequest(BaseModel):
    engine: TtsEngineKind = "edge_tts"
    provider_id: str | None = None
    model_id: str = "edge-neural"
    voice: str = "zh-CN-XiaoxiaoNeural"
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    sample_text: str = Field(default="", max_length=60)


class AudioOverviewResponse(BaseModel):
    id: str
    notebook_id: str
    title: str
    format_mode: AudioFormatMode
    status: Literal["script_draft", "synthesizing", "ready", "failed"]
    turns: list[AudioScriptTurn] = Field(default_factory=list)
    audio_url: str = ""
    audio_mime: str = "audio/mpeg"
    duration_seconds: float = 0.0
    tts_config: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)
    source_ids: list[str] = Field(default_factory=list)
    conversation_ids: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


_SCRIPT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "hooks": {"type": "array", "items": {"type": "string"}},
        "turns": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "speaker": {"type": "string", "enum": ["host", "guest"]},
                    "speaker_name": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["speaker", "speaker_name", "text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "hooks", "turns"],
    "additionalProperties": False,
}


def sanitize_spoken_script_text(raw: str) -> str:
    """Clean written-only symbols so spoken podcast lines sound 100% natural and never read raw LaTeX/Markdown."""
    s = (raw or "").strip()
    s = re.sub(r"```[\s\S]*?```", "", s)
    s = re.sub(r"\$\$|\$", "", s)
    s = re.sub(r"\\(?:frac|dfrac|tfrac)\{([^{}]+)\}\{([^{}]+)\}", r"\1 除以 \2", s)
    s = re.sub(r"\\(?:times|cdot)\b", " 乘以 ", s)
    s = re.sub(r"\\(?:leq|le)\b", " 小于等于 ", s)
    s = re.sub(r"\\(?:geq|ge)\b", " 大于等于 ", s)
    s = re.sub(r"\\(?:neq|ne)\b", " 不等于 ", s)
    s = re.sub(r"\\[a-zA-Z]+\s*", "", s)
    # Preserve MiniMax <#0.5#> pause tokens while stripping markdown hashes/asterisks
    s = re.sub(r"(<#[\d.]+#>)|[*_`#\[\]{}]+", lambda match: match.group(1) or "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _audio_file_path(store: WorkspaceStore, storage_key: str) -> Path:
    root = (store.root / "forge_audio").resolve()
    target = (store.root / storage_key).resolve()
    if not target.is_relative_to(root):
        raise WorkspaceError(400, "invalid_storage_key", "音频存储路径无效。")
    return target


def inspect_audio_file(
    store_root: Path,
    storage_key: str,
    meta: dict[str, Any] | None = None,
) -> tuple[str | None, str | None, int | None, str | None]:
    """Verify a persisted audio file on disk.

    Returns ``(issue_code, detail_message, actual_size, actual_sha256)``.
    ``issue_code`` is ``None`` only when the recording exists, is non-empty,
    readable, within ``forge_audio``, and matches any recorded size/sha256.
    """
    key = (storage_key or "").strip()
    if not key:
        return "missing", "音频文件缺失，请重新合成。", None, None
    resolved_root = store_root.resolve()
    audio_root = (resolved_root / "forge_audio").resolve()
    candidate = resolved_root / key
    resolved_candidate = candidate.resolve(strict=False)
    if not resolved_candidate.is_relative_to(audio_root):
        return "invalid_path", "音频存储路径无效。", None, None
    if candidate.is_symlink():
        return "invalid_path", "音频文件包含不受支持的符号链接。", None, None
    if not candidate.exists():
        return "missing", "音频文件已丢失，请重新合成。", None, None
    if not candidate.is_file():
        return "invalid_path", "音频存储目标不是有效文件。", None, None
    if resolved_candidate != candidate:
        return "invalid_path", "音频文件路径存在重定向或符号链接。", None, None
    try:
        actual_sha, actual_size = _sha256_file(candidate)
    except OSError:
        return "unreadable", "音频文件无法读取，请检查磁盘状态或权限。", None, None
    if actual_size <= 0:
        return "truncated", "音频文件为空（0 字节），请重新合成。", 0, actual_sha
    meta_dict = meta if isinstance(meta, dict) else {}
    expected_bytes = meta_dict.get("bytes")
    if isinstance(expected_bytes, int) and not isinstance(expected_bytes, bool) and expected_bytes > 0:
        if actual_size < expected_bytes:
            return (
                "truncated",
                f"音频文件已截短（登记 {expected_bytes} 字节，实际 {actual_size} 字节），请重新合成。",
                actual_size,
                actual_sha,
            )
        if actual_size != expected_bytes:
            return (
                "size_mismatch",
                f"音频文件大小与登记不符（登记 {expected_bytes} 字节，实际 {actual_size} 字节），请重新合成。",
                actual_size,
                actual_sha,
            )
    expected_sha = meta_dict.get("sha256")
    if isinstance(expected_sha, str) and len(expected_sha.strip()) == 64:
        if actual_sha.lower() != expected_sha.strip().lower():
            return (
                "hash_mismatch",
                "音频文件内容校验不符（可能已损坏），请重新合成。",
                actual_size,
                actual_sha,
            )
    return None, None, actual_size, actual_sha


def validate_audio_recordings(
    conn: sqlite3.Connection,
    store_root: Path,
    version: int,
) -> tuple[list[tuple[str, str, int, str]], list[dict[str, Any]]]:
    """Validate all ready audio overview recordings in ``conn`` against ``store_root``.

    Returns ``(verified_entries, issues)`` where each verified entry is
    ``(audio_id, storage_key, actual_size, actual_sha256)`` and each issue dict
    describes a missing, empty, truncated, or corrupted recording.
    """
    if version < 32:
        return [], []
    rows = conn.execute(
        "SELECT id, title, audio_storage_key, meta_json "
        "FROM forge_audio_overviews "
        "WHERE status = 'ready' "
        "ORDER BY id"
    ).fetchall()
    verified: list[tuple[str, str, int, str]] = []
    issues: list[dict[str, Any]] = []
    for row in rows:
        audio_id = str(row[0])
        title = str(row[1] or "")
        storage_key = str(row[2] or "")
        try:
            meta = json.loads(row[3] or "{}")
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        # Legacy draft-like rows with no key and no recorded bytes carry no audio file.
        if not storage_key and not meta.get("bytes") and not meta.get("sha256"):
            continue
        code, detail, actual_size, actual_sha = inspect_audio_file(store_root, storage_key, meta)
        if code is not None:
            issues.append(
                {
                    "id": audio_id,
                    "title": title,
                    "storage_key": storage_key,
                    "code": code,
                    "detail": detail or "音频文件校验失败。",
                    "expected_bytes": meta.get("bytes"),
                    "actual_size": actual_size,
                }
            )
        else:
            assert actual_size is not None and actual_sha is not None
            verified.append((audio_id, storage_key, actual_size, actual_sha))
    return verified, issues


def _row_to_audio(row: sqlite3.Row, *, store_root: Path | None = None) -> AudioOverviewResponse:
    turns_raw = json.loads(row["script_json"] or "[]")
    turns = [AudioScriptTurn.model_validate(t) for t in turns_raw if isinstance(t, dict)]
    audio_id = str(row["id"])
    nb_id = str(row["notebook_id"])
    raw_status = str(row["status"])
    storage_key = str(row["audio_storage_key"] or "")
    try:
        meta = json.loads(row["meta_json"] or "{}")
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}

    effective_status = raw_status
    has_audio = bool(storage_key) and raw_status == "ready"
    if raw_status == "ready":
        if not storage_key:
            has_audio = False
            if meta.get("bytes") or meta.get("sha256"):
                effective_status = "failed"
                meta = {
                    **meta,
                    "audio_integrity_error": "missing",
                    "audio_integrity_message": "音频文件缺失，请重新合成（文稿已保留）。",
                }
        elif store_root is not None:
            issue_code, detail, _, _ = inspect_audio_file(store_root, storage_key, meta)
            if issue_code is not None:
                effective_status = "failed"
                has_audio = False
                meta = {
                    **meta,
                    "audio_integrity_error": issue_code,
                    "audio_integrity_message": f"{detail}（同步文稿已保留）",
                }

    return AudioOverviewResponse(
        id=audio_id,
        notebook_id=nb_id,
        title=str(row["title"]),
        format_mode=row["format_mode"],
        status=effective_status,
        turns=turns,
        audio_url=f"/api/v1/notebooks/{nb_id}/forge/audio-overviews/{audio_id}/stream" if has_audio else "",
        audio_mime=str(row["audio_mime"] or "audio/mpeg"),
        duration_seconds=float(row["duration_seconds"] or 0.0),
        tts_config=json.loads(row["tts_config_json"] or "{}"),
        config=json.loads(row["config_json"] or "{}"),
        meta=meta,
        source_ids=json.loads(row["source_ids_json"] or "[]"),
        conversation_ids=json.loads(row["conversation_ids_json"] or "[]"),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def list_audio_overviews(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    store_root: Path | None = None,
) -> list[AudioOverviewResponse]:
    rows = conn.execute(
        "SELECT * FROM forge_audio_overviews WHERE notebook_id = ? ORDER BY updated_at DESC, id DESC",
        (notebook_id,),
    ).fetchall()
    return [_row_to_audio(r, store_root=store_root) for r in rows]


def get_audio_overview(
    conn: sqlite3.Connection,
    notebook_id: str,
    audio_id: str,
    *,
    store_root: Path | None = None,
) -> AudioOverviewResponse:
    row = conn.execute(
        "SELECT * FROM forge_audio_overviews WHERE id = ? AND notebook_id = ?",
        (audio_id, notebook_id),
    ).fetchone()
    if row is None:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的音频概览。")
    return _row_to_audio(row, store_root=store_root)


def get_audio_overview_bytes(store: WorkspaceStore, notebook_id: str, audio_id: str) -> tuple[bytes, str, str]:
    with store.transaction(write=False) as conn:
        row = conn.execute(
            "SELECT title, audio_storage_key, audio_mime, meta_json FROM forge_audio_overviews WHERE id = ? AND notebook_id = ?",
            (audio_id, notebook_id),
        ).fetchone()
    if row is None or not row["audio_storage_key"]:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的音频文件。")
    storage_key = str(row["audio_storage_key"])
    try:
        meta = json.loads(row["meta_json"] or "{}")
    except (TypeError, ValueError):
        meta = {}
    issue_code, detail, _, _ = inspect_audio_file(store.root, storage_key, meta)
    if issue_code == "missing":
        raise WorkspaceError(404, "audio_file_missing", detail or "音频文件已丢失，请重新合成。")
    if issue_code == "invalid_path":
        raise WorkspaceError(400, "invalid_storage_key", detail or "音频存储路径无效。")
    if issue_code is not None:
        raise WorkspaceError(422, "audio_file_corrupted", detail or "音频文件已损坏或被截短，请重新合成。")
    path = _audio_file_path(store, storage_key)
    clean_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(row["title"] or "podcast").strip())[:80]
    return path.read_bytes(), str(row["audio_mime"] or "audio/mpeg"), f"{clean_title or 'podcast'}.mp3"


def _is_busy_os_error(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    winerror = getattr(exc, "winerror", None)
    return winerror in (5, 32, 33)


def _remove_audio_file_with_retry(
    store: WorkspaceStore,
    path: Path,
    *,
    max_attempts: int = _DELETE_BUSY_RETRIES,
) -> tuple[bool, OSError | None]:
    """Attempt to remove an audio file with short retries for transient lock release."""
    if not path.exists() and not path.is_symlink():
        return True, None
    attempts = max(1, int(max_attempts))
    last_err: OSError | None = None
    for attempt in range(attempts):
        try:
            path.unlink()
            last_err = None
            break
        except FileNotFoundError:
            last_err = None
            break
        except OSError as exc:
            last_err = exc
            if _is_busy_os_error(exc) and attempt + 1 < attempts:
                time.sleep(_DELETE_BUSY_RETRY_DELAY_SECONDS)
                continue
            return False, exc
    if path.exists():
        return False, last_err or PermissionError("audio file still exists after unlink")
    audio_root = (store.root / "forge_audio").resolve(strict=False)
    if path.parent != audio_root:
        with suppress(OSError):
            path.parent.rmdir()
    return True, None


def registered_audio_paths(
    conn: sqlite3.Connection,
    store_root: Path,
    version: int,
) -> set[Path]:
    """Return resolved disk paths for all audio files still referenced in ``forge_audio_overviews``."""
    if version < 32:
        return set()
    resolved_root = store_root.resolve()
    audio_root = (resolved_root / "forge_audio").resolve()
    paths: set[Path] = set()
    for (storage_key,) in conn.execute(
        "SELECT audio_storage_key FROM forge_audio_overviews WHERE audio_storage_key != ''"
    ):
        key = str(storage_key or "").strip()
        if not key:
            continue
        candidate = (resolved_root / key).resolve(strict=False)
        if candidate.is_relative_to(audio_root):
            paths.add(candidate)
    return paths


def find_unreferenced_audio_files(
    conn: sqlite3.Connection,
    store_root: Path,
    version: int,
) -> list[Path]:
    """Find orphaned audio files under ``forge_audio`` not referenced by any DB row."""
    resolved_root = store_root.resolve()
    audio_root = resolved_root / "forge_audio"
    if not audio_root.exists() or audio_root.is_symlink() or not audio_root.is_dir():
        return []
    registered = registered_audio_paths(conn, resolved_root, version)
    orphans: list[Path] = []
    for entry in sorted(audio_root.rglob("*")):
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.suffix.lower() not in _AUDIO_FILE_SUFFIXES:
            continue
        resolved = entry.resolve(strict=False)
        if resolved not in registered:
            orphans.append(resolved)
    return orphans


def cleanup_unreferenced_audio_files(store: WorkspaceStore) -> tuple[int, list[Path]]:
    """Safely remove unreferenced audio files after rechecking active DB references."""
    with store.transaction(write=False) as conn:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        candidates = find_unreferenced_audio_files(conn, store.root, version)
    if not candidates:
        return 0, []
    cleaned = 0
    still_busy: list[Path] = []
    resolved_root = store.root.resolve()
    for path in candidates:
        resolved_path = path.resolve(strict=False)
        with _IN_FLIGHT_AUDIO_LOCK:
            if resolved_path in _IN_FLIGHT_AUDIO_PATHS:
                continue
        with store.transaction(write=False) as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if resolved_path in registered_audio_paths(conn, resolved_root, version):
                continue
        with _IN_FLIGHT_AUDIO_LOCK:
            if resolved_path in _IN_FLIGHT_AUDIO_PATHS:
                continue
            removed, _ = _remove_audio_file_with_retry(store, path, max_attempts=1)
        if removed:
            cleaned += 1
        else:
            still_busy.append(path)
    return cleaned, still_busy


def delete_audio_overview(store: WorkspaceStore, notebook_id: str, audio_id: str) -> None:
    with store.transaction(write=False) as conn:
        row = conn.execute(
            "SELECT audio_storage_key FROM forge_audio_overviews WHERE id = ? AND notebook_id = ?",
            (audio_id, notebook_id),
        ).fetchone()
        if row is None:
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的音频概览。")
        storage_key = str(row["audio_storage_key"] or "")

    if storage_key:
        target = _audio_file_path(store, storage_key)
        removed, err = _remove_audio_file_with_retry(store, target)
        if not removed:
            if err is not None and _is_busy_os_error(err):
                raise WorkspaceError(
                    409,
                    "audio_file_busy",
                    "音频文件正被播放或被其他程序占用，暂时无法删除。请停止播放或关闭占用程序后重试。",
                ) from None
            raise WorkspaceError(
                500,
                "audio_delete_failed",
                "删除音频文件失败，请检查文件权限后重试。",
            ) from None

    with store.transaction(write=True) as conn:
        cursor = conn.execute(
            "DELETE FROM forge_audio_overviews WHERE id = ? AND notebook_id = ?",
            (audio_id, notebook_id),
        )
        if cursor.rowcount != 1:
            raise WorkspaceError(404, "forge_asset_not_found", "未找到对应的音频概览。")


async def _generate_podcast_script(
    store: WorkspaceStore,
    notebook_id: str,
    req: AudioOverviewCreateRequest,
    *,
    routing,
    on_stage: Any = None,
) -> tuple[AudioScriptPreviewResponse, Any, Any, str, str, Any]:
    if on_stage:
        on_stage("collecting", "正在提炼本课资料中的核心钩子与易错点…", 14, "")
    with store.transaction(write=False) as conn:
        query_hint = " ".join(p for p in (req.title.strip(), req.extra_prompt.strip()) if p)
        target, audio_budget, bundle, selection = collect_selection(
            conn, notebook_id, req, resolve_forge_provider_runtime, collect_course_evidence,
            hint=query_hint, prefer_fast=True,
        )
        routing.prepare(conn, target, None)
        weakness_prompt = ""
        if req.focus_weak_points:
            from ..learning_profile import build_forge_weakness_focus_prompt

            weakness_prompt = build_forge_weakness_focus_prompt(conn, notebook_id)

    bundle = await finish_selection(store, notebook_id, routing, bundle, selection, collect_course_evidence)
    routing.coverage = selection_coverage(bundle, routing, audio_budget)

    title = req.title.strip() or f"{bundle.notebook_title} · {'双人播客精讲' if req.format_mode == 'duo_podcast' else '单人语音串讲'}"
    target_turns = max(4, min(22, req.target_minutes * (5 if req.format_mode == "duo_podcast" else 3)))
    supports_mm = req.tts.engine == "minimax_native" or tts_adapter._is_minimax_speech_model(req.tts.model_id)

    role_rules = (
        "【双人播客角色分工（真实认知碰撞，绝不捧哏复读）】\n"
        "- host（主讲人「晓晓」）：思路清晰，擅长用生活化类比把抽象原理讲透；\n"
        "- guest（追问搭档「云希」）：代表听众视角，会自然打断追问（“等等，那刚才那个和……有啥区别？”“考试时是不是经常有人在这里踩坑？”），并用自己的大白话复述确认。\n"
        "- 两人交替对话，避免连续大段独白；每轮控制在 25–75 个汉字，听感轻快。"
        if req.format_mode == "duo_podcast"
        else "【单人精讲角色（speaker 全部填 host，speaker_name 填「晓晓」）】\n"
        "- 像一位极会讲课的学长在耳机里聊天式复盘，每段 45–95 个汉字，用问题引入、用类比点破、用一句话收束。"
    )
    mm_hint = (
        "- 当前配音引擎支持自然停顿 `<#0.4#>`，仅在关键转折或抛问前克制地使用 1–2 次即可，不要滥用。\n"
        if supports_mm
        else "- 不要输出任何 `<#0.5#>` 或 `(laughs)` 等标签，纯靠自然中文标点控制节奏。\n"
    )
    grounding_rule = (
        "自由串讲模式：直接围绕标题和用户要求创作高质量播客稿。"
        if req.allow_free_generation
        else "严格依据下方课程资料与会话记录，禁止虚构课程外结论。"
    )
    sys_prompt = (
        "你是金牌知识播客编剧，专门把高校课程资料写成**极富人味、完全听不出 AI 播音腔**的音频脚本。\n"
        f"{grounding_rule}\n"
        f"【节目口吻】{_STYLE_DESC[req.style_tone]}\n"
        f"{role_rules}\n"
        "【去 AI 味与听觉化铁律】\n"
        "1. 先在 `hooks` 中提炼 3–4 个最抓耳的悬念、反直觉点或易错误区，再围绕它们自然展开，严禁像念目录一样按“第一点、第二点、综上所述、值得注意的是”顺着背教材！\n"
        "2. **严禁出现任何视觉符号与原始公式/代码语法**：禁止 Markdown 星号/井号/括号编号，数学公式与代码必须翻译成口语大白话（绝不写 `\\frac`、`$`、代码花括号）。\n"
        "3. 多用真实口语连接词（“其实你想啊”“说到这儿有个特容易混的地方”“换个角度看”），少用书面排比。\n"
        f"{mm_hint}"
        f"请输出约 {target_turns} 轮对话（总时长约 {req.target_minutes} 分钟），严格遵循 JSON Schema。"
    )
    if weakness_prompt:
        sys_prompt = f"{sys_prompt}\n\n{weakness_prompt}"

    user_prompt = (
        f"课程名称：{bundle.notebook_title}\n"
        f"节目主题：{title}\n"
        f"形式：{'双人对话播客' if req.format_mode == 'duo_podcast' else '单人语音串讲'}｜目标时长：约 {req.target_minutes} 分钟\n"
        + (f"用户补充要求：{req.extra_prompt.strip()}\n" if req.extra_prompt.strip() else "")
        + "\n"
        + bundle.render_prompt_context(max_chars=audio_budget.max_chars)
    )
    if on_stage:
        on_stage("generating", f"正在由 {target.display_label} 撰写口语播客稿…", 34, target.display_label)

    audio_plan = llm_bridge.plan_forge_execution(
        target,
        task_profile="batched_list",
        system_instructions=sys_prompt,
        user_prompt=user_prompt,
        estimated_content_tokens=max(1600, min(5000, target_turns * 240)),
        step_max_tokens=12288,
        timeout_seconds=360.0,
    )
    with quiz_request(audio_budget), llm_bridge.bind_forge_execution_plan(audio_plan):
        res = await llm_bridge.call_forge_llm_with_runtime(
            target,
            system_instructions=sys_prompt,
            user_prompt=user_prompt,
            json_schema=_SCRIPT_JSON_SCHEMA,
            schema_name="forge_audio_script",
            timeout_seconds=audio_plan.timeout_seconds,
            generation_params=audio_plan.to_generation_params(),
        )
    routing.check()
    parsed = try_parse_json_object(res.text) or {}
    turns: list[AudioScriptTurn] = []
    raw_turns = parsed.get("turns")
    if res.truncated or not isinstance(raw_turns, list) or not 1 <= len(raw_turns) <= 40:
        raise WorkspaceError(502, "forge_invalid_model_output", "模型返回的播客文稿不完整或段数不合法，请重试。")
    for raw in raw_turns:
        txt = raw.get("text") if isinstance(raw, dict) else None
        txt = sanitize_spoken_script_text(txt) if isinstance(txt, str) else ""
        if not txt or len(txt) > 1500:
            raise WorkspaceError(502, "forge_invalid_model_output", "模型返回了空白或过长的播客段落，请重试。")
        spk = "guest" if (req.format_mode == "duo_podcast" and str(raw.get("speaker")) == "guest") else "host"
        spk_name = str(raw.get("speaker_name") or ("云希" if spk == "guest" else "晓晓")).strip()[:30]
        turns.append(AudioScriptTurn(index=len(turns), speaker=spk, speaker_name=spk_name, text=txt))
    preview = AudioScriptPreviewResponse(
        title=req.title.strip() or str(parsed.get("title") or title).strip()[:120],
        format_mode=req.format_mode,
        hooks=[str(h).strip()[:120] for h in (parsed.get("hooks") or []) if str(h).strip()][:5],
        turns=turns,
    )
    return preview, bundle, target, res.provider_name, res.model, res.subscription_login


@selected_generation(preview=True)
async def preview_audio_script(
    store: WorkspaceStore,
    notebook_id: str,
    req: AudioOverviewCreateRequest,
    *, routing=None,
) -> AudioScriptPreviewResponse:
    preview, _bundle, _target, _prov, _model, _sub_login = await _generate_podcast_script(store, notebook_id, req, routing=routing)
    return preview


@contextmanager
def _new_recording(path: Path, content: bytes) -> Iterator[None]:
    """Keep the new file only when both the write and enclosing database commit succeed."""
    resolved = path.resolve(strict=False)
    with _IN_FLIGHT_AUDIO_LOCK:
        _IN_FLIGHT_AUDIO_PATHS.add(resolved)
    try:
        stream = path.open("xb")
        try:
            with stream:
                stream.write(content)
            yield
        except BaseException:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                _LOGGER.warning("Failed to remove an uncommitted audio recording")
            raise
    finally:
        with _IN_FLIGHT_AUDIO_LOCK:
            _IN_FLIGHT_AUDIO_PATHS.discard(resolved)


@selected_generation
async def create_audio_overview(
    store: WorkspaceStore,
    notebook_id: str,
    req: AudioOverviewCreateRequest,
    *,
    routing=None,
    on_stage: Any = None,
) -> AudioOverviewResponse:
    """End-to-end podcast generation: 2-stage human script (or user-confirmed script) -> concurrent TTS -> timestamped MP3."""
    tts_adapter.ensure_tts_engine_allowed(req.tts.engine)
    source_ids: list[str] = list(req.source_ids or [])
    conversation_ids: list[str] = list(req.conversation_ids or [])
    script_provider = ""
    script_model = ""
    script_subscription_login: Any = None
    hooks: list[str] = []

    if req.confirmed_turns:
        turns = [
            AudioScriptTurn(
                index=idx,
                speaker="guest" if (req.format_mode == "duo_podcast" and t.speaker == "guest") else "host",
                speaker_name=t.speaker_name.strip() or ("云希" if t.speaker == "guest" else "晓晓"),
                text=sanitize_spoken_script_text(t.text),
            )
            for idx, t in enumerate(req.confirmed_turns)
            if sanitize_spoken_script_text(t.text)
        ]
        if not turns:
            raise WorkspaceError(422, "invalid_input", "请至少保留一条非空播客文稿再合成音频。")
        with store.transaction(write=False) as conn:
            nb = conn.execute("SELECT title, archived FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
            if nb is None or int(nb["archived"]) != 0:
                raise WorkspaceError(404, "notebook_not_found", "未找到对应活跃课程。")
            final_title = req.title.strip() or f"{nb['title']} · 音频概览"
    else:
        preview, bundle, _target, script_provider, script_model, script_subscription_login = await _generate_podcast_script(
            store, notebook_id, req, routing=routing, on_stage=on_stage
        )
        turns = preview.turns
        final_title = preview.title
        hooks = preview.hooks
        source_ids = list(bundle.source_ids)
        conversation_ids = list(bundle.conversation_ids)

    # Resolve TTS runtime config outside async network I/O
    tts_runtime_cfg: ProviderRuntimeConfig | None = None
    if req.tts.engine != "edge_tts":
        with store.transaction(write=False) as conn:
            tts_runtime_cfg = tts_adapter.resolve_selected_tts_provider(
                conn, req.tts.engine, req.tts.provider_id, req.tts.model_id,
            )

    tts_label = (
        f"{tts_runtime_cfg.name} · {req.tts.model_id}"
        if tts_runtime_cfg is not None
        else "Edge 神经语音（免费）"
    )
    if on_stage:
        on_stage("generating", f"正在合成 {len(turns)} 段语音（{tts_label}）…", 58, tts_label)

    async def _synth_turn(turn: AudioScriptTurn) -> tuple[int, bytes, float]:
        voice = req.tts.guest_voice if turn.speaker == "guest" else req.tts.host_voice
        if routing:
            routing.check()
        if tts_runtime_cfg:
            with store.transaction(write=False) as conn:
                latest = tts_adapter.resolve_selected_tts_provider(
                    conn, req.tts.engine, req.tts.provider_id, req.tts.model_id,
                )
                if latest.recipient_revision != tts_runtime_cfg.recipient_revision:
                    raise WorkspaceError(409, "tts_recipient_changed", "语音接收方已变化，请重新选择。")
        raw = await tts_adapter.synthesize_speech_bytes(
            None,
            engine=req.tts.engine,
            provider_id=req.tts.provider_id,
            model_id=req.tts.model_id,
            text=turn.text,
            voice=voice,
            speed=req.tts.speed,
            instructions=req.tts.instructions,
            runtime_cfg=tts_runtime_cfg,
        )
        if routing:
            routing.check()
        duration = estimate_mp3_duration_seconds(raw)
        if duration <= 0:
            raise WorkspaceError(502, "tts_invalid_audio", f"第 {turn.index + 1} 段音频缺失或损坏，请重新合成。")
        return turn.index, raw, duration

    # Schedule at most three requests. Check the entire completed set before sending more text.
    chunks: dict[int, tuple[bytes, float]] = {}
    pending: set[asyncio.Task[tuple[int, bytes, float]]] = set()
    remaining = iter(turns)
    try:
        while len(chunks) < len(turns):
            while len(pending) < 3 and (turn := next(remaining, None)) is not None:
                pending.add(asyncio.create_task(_synth_turn(turn)))
            finished, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in finished:
                index, raw, duration = task.result()
                chunks[index] = (raw, duration)
            pending.difference_update(finished)
            if on_stage:
                pct = 58 + int(30 * len(chunks) / len(turns))
                on_stage("generating", f"已完成语音合成 {len(chunks)}/{len(turns)} 段…", pct, tts_label)
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    merged_parts: list[bytes] = []
    timed_turns: list[AudioScriptTurn] = []
    cursor_sec = 0.0
    for turn in turns:
        raw_chunk, dur = chunks[turn.index]
        clean_chunk = strip_id3_frames(raw_chunk) if merged_parts else raw_chunk
        timed_turns.append(
            turn.model_copy(
                update={
                    "start_sec": round(cursor_sec, 2),
                    "duration_sec": round(dur, 2),
                }
            )
        )
        merged_parts.append(clean_chunk)
        cursor_sec += dur

    full_mp3 = b"".join(merged_parts)
    total_duration = round(cursor_sec, 2)

    audio_id = str(uuid.uuid4())
    rel_key = f"forge_audio/{notebook_id}/{audio_id}.mp3"
    out_path = _audio_file_path(store, rel_key)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if on_stage:
        on_stage("saving", "正在保存音频概览与同步文稿…", 94, tts_label)

    now = utc_now()
    llm_bridge.verify_subscription_commit_login(script_subscription_login)
    with _new_recording(out_path, full_mp3), store.transaction(write=True) as conn:
        if routing:
            routing.check(conn)
        llm_bridge.verify_subscription_commit_login(script_subscription_login)
        conn.execute(
            """
            INSERT INTO forge_audio_overviews (
                id, notebook_id, title, format_mode, status, script_json,
                audio_storage_key, audio_mime, duration_seconds, tts_config_json,
                config_json, meta_json, source_ids_json, conversation_ids_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'ready', ?, ?, 'audio/mpeg', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audio_id,
                notebook_id,
                final_title,
                req.format_mode,
                json.dumps([t.model_dump() for t in timed_turns], ensure_ascii=False),
                rel_key,
                total_duration,
                json.dumps(req.tts.model_dump(), ensure_ascii=False),
                json.dumps(
                    {
                        "format_mode": req.format_mode,
                        "style_tone": req.style_tone,
                        "target_minutes": req.target_minutes,
                        "extra_prompt": req.extra_prompt,
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "evidence_coverage": routing.coverage if routing else {},
                        "script_provider": script_provider,
                        "script_model": script_model,
                        "tts_label": tts_label,
                        "tts_model": req.tts.model_id,
                        "hooks": hooks,
                        "bytes": len(full_mp3),
                        "sha256": hashlib.sha256(full_mp3).hexdigest(),
                    },
                    ensure_ascii=False,
                ),
                json.dumps(source_ids, ensure_ascii=False),
                json.dumps(conversation_ids, ensure_ascii=False),
                now,
                now,
            ),
        )
        return get_audio_overview(conn, notebook_id, audio_id, store_root=store.root)
