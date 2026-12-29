"""Storage root settings, native directory picker, and migration preview routes."""

from __future__ import annotations

from pathlib import Path
import hashlib
import json
import re
import tempfile
import os
import shutil
import subprocess
import sys
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator, model_validator

from .common import WorkspaceError, get_workspace_manager, verify_workspace_action, utc_now
from .directory_picker import pick_directory_async
from .course_files import export_course_files

router = APIRouter(tags=["settings"])


class StorageSettings(BaseModel):
    """Current workspace root, default root, and max upload byte threshold."""

    model_config = ConfigDict(extra="forbid")

    path: str
    default_path: str
    max_upload_bytes: int | None
    previous_path: str | None = None
    pending_path: str | None = None
    switch_error: str | None = None


class UpdateStorageSettingsRequest(BaseModel):
    """Target root path request payload for migrating workspace storage."""

    model_config = ConfigDict(extra="forbid", strict=True)

    path: StrictStr
    expected_current_path: StrictStr | None = None

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or "\x00" in cleaned:
            raise ValueError("存储路径不能为空或包含非法字符。")
        return cleaned

    @field_validator("expected_current_path")
    @classmethod
    def validate_expected_current_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or "\x00" in cleaned:
            raise ValueError("原工作区路径不能为空或包含非法字符。")
        return cleaned


class PickDirectoryResponse(BaseModel):
    """Result of invoking the native local directory picker."""

    model_config = ConfigDict(extra="forbid")

    path: str | None


class PreviewStorageTargetRequest(BaseModel):
    """Payload for pre-checking and resolving a storage migration target."""

    model_config = ConfigDict(extra="forbid", strict=True)

    path: StrictStr
    use_subdirectory: StrictBool | None = None

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or "\x00" in cleaned:
            raise ValueError("存储路径不能为空或包含非法字符。")
        return cleaned


class PreviewStorageTargetResponse(BaseModel):
    """Resolved migration target returned without side effects."""

    model_config = ConfigDict(extra="forbid")

    path: str
    use_subdirectory: bool
    current_path: str
    requested_path: str
    reason: Literal[
        "direct_empty",
        "direct_new",
        "parent_non_empty",
        "drive_root",
        "explicit_subdirectory",
    ]


_GUIDE_KEY = "welcome_status_v1"


class WelcomeChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["completed", "skipped"]


@router.get("/settings/welcome")
def welcome_status(request: Request) -> dict:
    """Never resolve credentials, warm an embedding model or probe external connections here."""
    from .knowledge.embeddings import local_model_state
    from .knowledge.parsers.base import load_parser_retrieval_settings

    manager = get_workspace_manager(request)
    with manager.lease() as store:
        with store.transaction(write=False) as conn:
            saved = conn.execute("SELECT value_json FROM workspace_settings WHERE key=?", (_GUIDE_KEY,)).fetchone()
            courses = conn.execute("SELECT count(*) FROM notebooks").fetchone()[0]
            channels = conn.execute("SELECT count(*) FROM provider_configs").fetchone()[0]
            slots = {row["slot"]: row["model_id"] for row in conn.execute(
                "SELECT slot, model_id FROM capability_slots WHERE model_id <> ''"
            )}
            from ..cloud.policy import CLOUD
            if CLOUD:
                return {"status": json.loads(saved[0]) if saved else "existing",
                        "courses": courses, "channels": channels, "slots": list(slots),
                        "chat_model": slots.get("chat"), "path": "远程工作区",
                        "writable": True, "free_bytes": None}
            cfg = load_parser_retrieval_settings(conn)
        try:
            free = shutil.disk_usage(store.root).free
        except OSError:
            free = None
        try:
            with tempfile.TemporaryFile(dir=store.root):
                pass
            writable = True
        except OSError:
            writable = False
        return {
            "status": json.loads(saved[0]) if saved else (
                "new" if manager.new_workspace and not courses and not channels else "existing"
            ),
            "path": str(store.root), "free_bytes": free, "writable": writable,
            "courses": courses, "channels": channels, "slots": list(slots), "chat_model": slots.get("chat"),
            "pdf": cfg.pdf_parser, "office": cfg.office_parser, "image": cfg.image_parser,
            "mineru": cfg.mineru_mode, "fallback": cfg.fallback_to_builtin,
            "retrieval": cfg.retrieval_strategy, "embedding": cfg.embedding_backend,
            "local_state": local_model_state(),
        }


@router.put("/settings/welcome", dependencies=[Depends(verify_workspace_action)])
def finish_welcome(payload: WelcomeChoice, request: Request) -> WelcomeChoice:
    _save_preference(request, _GUIDE_KEY, payload.status)
    return payload


def _save_preference(request: Request, key: str, value: str | list[str]) -> None:
    with get_workspace_manager(request).lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """INSERT INTO workspace_settings(key,value_json,updated_at) VALUES(?,?,?)
               ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
            (key, json.dumps(value), utc_now()),
        )


_FORGE_TOOLS_KEY = "forge_tools_v1"


class ForgeTools(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tools: list[str]

    @field_validator("tools")
    @classmethod
    def validate_tools(cls, value: list[str]) -> list[str]:
        if len(value) > 128 or any(not re.fullmatch("[a-z0-9-]{1,80}", item) for item in value):
            raise ValueError("常用工具标识无效")
        return list(dict.fromkeys(value))


@router.get("/settings/forge-tools")
def forge_tools(request: Request) -> ForgeTools | None:
    with get_workspace_manager(request).lease() as store, store.transaction(write=False) as conn:
        row = conn.execute("SELECT value_json FROM workspace_settings WHERE key=?", (_FORGE_TOOLS_KEY,)).fetchone()
    return ForgeTools(tools=json.loads(row[0])) if row else None


@router.put("/settings/forge-tools", dependencies=[Depends(verify_workspace_action)])
def save_forge_tools(payload: ForgeTools, request: Request) -> ForgeTools:
    _save_preference(request, _FORGE_TOOLS_KEY, payload.tools)
    return payload


_DESKTOP_PREFS_KEY = "desktop_preferences_v1"
_DEVICE_PREFS_KEY = "device_preferences_v1"

DeviceProfile = Literal["desktop", "tablet", "mobile"]
VALID_DEVICE_PROFILES: tuple[DeviceProfile, ...] = ("desktop", "tablet", "mobile")


class ComposerChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider: Literal["responses", "hub", "offline"]
    providerId: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    model: str | None = Field(None, max_length=256)
    reasoningEffort: str | None = Field(None, max_length=32, pattern=r"^[a-zA-Z0-9_-]*$")


class ForgeChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(max_length=330, pattern=r"^(hub:[A-Za-z0-9_-]+:|codex_siwc::).+$")
    reasoning_effort: str | None = Field(None, max_length=32, pattern=r"^[a-zA-Z0-9_-]*$")
    fast_reasoning_effort: str | None = Field(None, max_length=32, pattern=r"^[a-zA-Z0-9_-]*$")


MIN_READING_SIZE = 10.0
MAX_READING_SIZE = 36.0
MIN_READING_SPACING = 1.1
MAX_READING_SPACING = 3.0

ReadingZhFont = Literal[
    "wenyuan-serif",
    "wenyuan-sans",
    "wenyuan-rounded",
    "harmonyos-sans",
    "system-yahei",
    "system-simsun",
    "system-kaiti",
]
ReadingLatinFont = Literal[
    "serif-classic",
    "outfit",
    "google-sans",
    "system-sans",
    "mono-tabular",
]
UiZhFont = Literal[
    "wenyuan-sans",
    "wenyuan-rounded",
    "harmonyos-sans",
    "system-yahei",
]
UiLatinFont = Literal[
    "google-sans",
    "outfit",
    "system-sans",
]
ReadingWeight = Literal[400, 450, 500]

FONT_PREFERENCE_DEFAULTS: dict[str, str] = {
    "readingZhFont": "wenyuan-serif",
    "readingLatinFont": "serif-classic",
    "uiZhFont": "wenyuan-sans",
    "uiLatinFont": "google-sans",
}

DEVICE_PREF_FIELDS: frozenset[str] = frozenset({
    "themeMode",
    "accentColor",
    "customAccentHex",
    "uiScale",
    "readingPaper",
    "readingSize",
    "readingSpacing",
    "readingWidth",
    "readingZhFont",
    "readingLatinFont",
    "readingWeight",
    "uiZhFont",
    "uiLatinFont",
    "courseArt",
    "leftWidth",
    "rightWidth",
    "leftCollapsed",
    "rightCollapsed",
    "pdfFlowSize",
})

GLOBAL_PREF_FIELDS: frozenset[str] = frozenset({
    "instantGrade",
    "forgeNewTab",
    "composerModel",
    "forgeModel",
})

_INHERITED_STYLE_FIELDS: tuple[str, ...] = (
    "themeMode",
    "accentColor",
    "customAccentHex",
    "readingPaper",
    "readingZhFont",
    "readingLatinFont",
    "readingWeight",
    "uiZhFont",
    "uiLatinFont",
    "courseArt",
)

_BASE_DEVICE_DEFAULTS: dict[str, object] = {
    "themeMode": "light",
    "accentColor": "green",
    "customAccentHex": "#2643e6",
    "uiScale": 1.0,
    "readingPaper": "white",
    "readingSize": 17.5,
    "readingSpacing": 1.8,
    "readingWidth": "standard",
    **FONT_PREFERENCE_DEFAULTS,
    "courseArt": True,
    "leftWidth": 271,
    "rightWidth": 317,
    "leftCollapsed": False,
    "rightCollapsed": False,
    "pdfFlowSize": 19.0,
}

_PROFILE_LAYOUT_DEFAULTS: dict[DeviceProfile, dict[str, object]] = {
    "desktop": {
        "readingSize": 17.5,
        "readingSpacing": 1.8,
        "uiScale": 1.0,
        "readingWidth": "standard",
        "pdfFlowSize": 19.0,
    },
    "tablet": {
        "readingSize": 16.5,
        "readingSpacing": 1.75,
        "uiScale": 1.0,
        "readingWidth": "standard",
        "pdfFlowSize": 18.0,
    },
    "mobile": {
        "readingSize": 15.5,
        "readingSpacing": 1.7,
        "uiScale": 1.0,
        "readingWidth": "standard",
        "pdfFlowSize": 17.0,
    },
}

_BASE_GLOBAL_DEFAULTS: dict[str, object] = {
    "instantGrade": True,
    "forgeNewTab": True,
    "shortcuts": {},
}


class DesktopPreferences(BaseModel):
    """Only non-sensitive UI choices. Forge ordering has a separate endpoint."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    composerModel: ComposerChoice | None = None
    forgeModel: ForgeChoice | None = None
    themeMode: Literal["system", "light", "dark"]
    accentColor: Literal["green", "blue", "purple", "sea", "iris", "chestnut", "wine", "graphite", "custom"]
    customAccentHex: str = Field(pattern=r"^#[a-fA-F0-9]{6}$")
    readingWidth: Literal["standard", "wide", "full"]
    readingPaper: Literal["white", "warm", "parchment", "sage"]
    readingZhFont: ReadingZhFont = "wenyuan-serif"
    readingLatinFont: ReadingLatinFont = "serif-classic"
    readingWeight: ReadingWeight | None = None
    uiZhFont: UiZhFont = "wenyuan-sans"
    uiLatinFont: UiLatinFont = "google-sans"
    shortcuts: dict[str, str] = Field(default_factory=dict, max_length=15)
    @field_validator("shortcuts")
    @classmethod
    def check_keys(cls, keys: dict[str, str]) -> dict[str, str]:
        defaults = dict(zip(
            ["search", "chat", "input", "settings", "sources", "threads", "notes", "book", "forge", "theme", "focus", "exit", "help"],
            ["Ctrl+K", "Alt+N", "Alt+L", "Ctrl+,", "Alt+1", "Alt+2", "Alt+3", "Alt+4", "Alt+5", "Alt+Shift+D", "Alt+Shift+F", "Escape", "F1"],
            strict=True,
        ))
        if keys.keys() - defaults.keys() or len(set((defaults | keys).values())) != len(defaults):
            raise ValueError("未知操作或快捷键冲突")
        for key in keys.values():
            if key == "Alt+D" or not re.fullmatch(r"Escape|F1|Alt\+(Shift\+)?[0-9A-Z]|Ctrl\+(K|,|Shift\+[AFHKLMOSUXY])", key):
                raise ValueError("不可用的快捷键")
        return keys

    readingSize: float = Field(ge=MIN_READING_SIZE, le=MAX_READING_SIZE, multiple_of=0.1)
    readingSpacing: float = Field(ge=MIN_READING_SPACING, le=MAX_READING_SPACING, multiple_of=0.01)
    pdfFlowSize: float | None = Field(default=None, ge=MIN_READING_SIZE, le=MAX_READING_SIZE, multiple_of=0.1)
    instantGrade: bool
    uiScale: float = Field(ge=0.5, le=2)
    leftWidth: int = Field(ge=200, le=420)
    rightWidth: int = Field(ge=220, le=440)
    leftCollapsed: bool
    rightCollapsed: bool
    courseArt: bool
    forgeNewTab: bool


class DesktopPreferenceWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: int = Field(ge=1, le=2**53 - 1)
    preferences: DesktopPreferences


def _parse_device_profile(profile: str | None) -> tuple[DeviceProfile, bool]:
    if profile is None:
        return "desktop", False
    if profile not in VALID_DEVICE_PROFILES:
        raise WorkspaceError(
            422,
            "invalid_device_profile",
            "无效的设备档位，仅支持 desktop、tablet 或 mobile。",
        )
    return profile, True  # type: ignore[return-value]


def _dump_desktop_preferences(
    record: DesktopPreferenceWrite,
    *,
    include_default_pdf_flow: bool = False,
    profile: DeviceProfile = "desktop",
) -> dict:
    dumped = record.model_dump(exclude_unset=True)
    prefs = dumped.get("preferences")
    if isinstance(prefs, dict):
        for field, default in FONT_PREFERENCE_DEFAULTS.items():
            prefs.setdefault(field, default)
        if prefs.get("pdfFlowSize") is None:
            if include_default_pdf_flow:
                prefs["pdfFlowSize"] = _PROFILE_LAYOUT_DEFAULTS[profile]["pdfFlowSize"]
            else:
                prefs.pop("pdfFlowSize", None)
        if prefs.get("readingWeight") is None:
            prefs.pop("readingWeight", None)
    return dumped


def _read_raw_preference_rows(conn) -> tuple[dict | None, dict[str, dict]]:
    row = conn.execute(
        "SELECT value_json FROM workspace_settings WHERE key=?",
        (_DESKTOP_PREFS_KEY,),
    ).fetchone()
    desktop_row = json.loads(row[0]) if row else None
    dev_row = conn.execute(
        "SELECT value_json FROM workspace_settings WHERE key=?",
        (_DEVICE_PREFS_KEY,),
    ).fetchone()
    raw_devices = json.loads(dev_row[0]) if dev_row else {}
    device_buckets: dict[str, dict] = {}
    if isinstance(raw_devices, dict):
        for prof in VALID_DEVICE_PROFILES:
            bucket = raw_devices.get(prof)
            if isinstance(bucket, dict):
                device_buckets[prof] = {
                    k: v for k, v in bucket.items() if k in DEVICE_PREF_FIELDS
                }
    return desktop_row, device_buckets


def _resolve_desktop_device_bucket(
    desktop_row: dict | None,
    device_buckets: dict[str, dict],
) -> dict[str, object]:
    desktop_prefs = (
        desktop_row.get("preferences")
        if isinstance(desktop_row, dict) and isinstance(desktop_row.get("preferences"), dict)
        else {}
    )
    bucket: dict[str, object] = {
        k: v for k, v in _BASE_DEVICE_DEFAULTS.items() if k != "pdfFlowSize"
    }
    for k, v in desktop_prefs.items():
        if k in DEVICE_PREF_FIELDS and v is not None:
            bucket[k] = v
    for k, v in device_buckets.get("desktop", {}).items():
        if k in DEVICE_PREF_FIELDS and v is not None:
            bucket[k] = v
    return bucket


def _resolve_profile_device_bucket(
    profile: DeviceProfile,
    desktop_row: dict | None,
    device_buckets: dict[str, dict],
    *,
    explicit_profile: bool,
) -> dict[str, object]:
    desktop_bucket = _resolve_desktop_device_bucket(desktop_row, device_buckets)
    if profile == "desktop":
        bucket = dict(desktop_bucket)
        if explicit_profile and "pdfFlowSize" not in bucket:
            bucket["pdfFlowSize"] = _PROFILE_LAYOUT_DEFAULTS["desktop"]["pdfFlowSize"]
        return bucket

    if profile in device_buckets:
        bucket = {**_BASE_DEVICE_DEFAULTS, **_PROFILE_LAYOUT_DEFAULTS[profile]}
        for k, v in device_buckets[profile].items():
            if k in DEVICE_PREF_FIELDS and v is not None:
                bucket[k] = v
        return bucket

    # Lazy migration for first read on mobile/tablet: inherit theme/colors/fonts from
    # desktop so dark-mode users don't get flashed, while keeping device-friendly typography.
    bucket = {**_BASE_DEVICE_DEFAULTS, **_PROFILE_LAYOUT_DEFAULTS[profile]}
    has_desktop_source = bool(desktop_row) or ("desktop" in device_buckets)
    if has_desktop_source:
        for field in _INHERITED_STYLE_FIELDS:
            if field in desktop_bucket:
                bucket[field] = desktop_bucket[field]
    return bucket


def _desktop_preferences(
    root: Path,
    conn,
    *,
    profile: DeviceProfile = "desktop",
    explicit_profile: bool = False,
) -> dict:
    # Bind in-flight requests to their original root. Migration copies the row,
    # but the destination gets its own scope without a schema change.
    scope = hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest()
    desktop_row, device_buckets = _read_raw_preference_rows(conn)
    if not desktop_row and not device_buckets:
        return {"scope": scope, "revision": 0, "preferences": None}

    revision = int(desktop_row.get("revision", 0)) if isinstance(desktop_row, dict) else 0
    if revision < 1:
        return {"scope": scope, "revision": 0, "preferences": None}

    desktop_prefs = (
        desktop_row.get("preferences")
        if isinstance(desktop_row, dict) and isinstance(desktop_row.get("preferences"), dict)
        else {}
    )
    bucket = _resolve_profile_device_bucket(
        profile,
        desktop_row,
        device_buckets,
        explicit_profile=explicit_profile,
    )
    merged: dict[str, object] = {
        **_BASE_GLOBAL_DEFAULTS,
        **bucket,
    }
    for field in GLOBAL_PREF_FIELDS:
        if field in desktop_prefs:
            merged[field] = desktop_prefs[field]
    if "shortcuts" in desktop_prefs and isinstance(desktop_prefs["shortcuts"], dict):
        merged["shortcuts"] = desktop_prefs["shortcuts"]

    record = DesktopPreferenceWrite(
        scope=scope,
        revision=revision,
        preferences=DesktopPreferences(**merged),
    )
    return _dump_desktop_preferences(
        record,
        include_default_pdf_flow=explicit_profile,
        profile=profile,
    )


def _extract_device_profile(request: Request) -> tuple[DeviceProfile, bool]:
    values = request.query_params.getlist("device_profile")
    if len(values) > 1:
        raise WorkspaceError(
            422,
            "invalid_device_profile",
            "不允许重复传递 device_profile 参数。",
        )
    return _parse_device_profile(values[0] if values else None)


@router.get("/settings/desktop-preferences")
def desktop_preferences(request: Request, device_profile: str | None = None) -> dict:
    _ = device_profile
    effective_profile, explicit_profile = _extract_device_profile(request)
    with get_workspace_manager(request).lease() as store, store.transaction(write=False) as conn:
        return _desktop_preferences(
            store.root,
            conn,
            profile=effective_profile,
            explicit_profile=explicit_profile,
        )


@router.put("/settings/desktop-preferences", dependencies=[Depends(verify_workspace_action)])
def save_desktop_preferences(
    payload: DesktopPreferenceWrite,
    request: Request,
    device_profile: str | None = None,
) -> dict:
    _ = device_profile
    effective_profile, explicit_profile = _extract_device_profile(request)
    with get_workspace_manager(request).lease() as store, store.transaction(write=True) as conn:
        desktop_row, device_buckets = _read_raw_preference_rows(conn)
        current = _desktop_preferences(
            store.root,
            conn,
            profile=effective_profile,
            explicit_profile=explicit_profile,
        )
        # Old desktop clients omit newer optional fields. Preserve a newer device's choices
        # and normalize missing font fields to defaults seamlessly.
        previous = current["preferences"] or {}
        merged = payload.preferences.model_dump(exclude_unset=True)
        for field in ("composerModel", "forgeModel"):
            if field in previous and field not in payload.preferences.model_fields_set:
                merged[field] = previous[field]
        for field, default in FONT_PREFERENCE_DEFAULTS.items():
            if field not in payload.preferences.model_fields_set:
                merged[field] = previous.get(field, default)
        if "pdfFlowSize" not in payload.preferences.model_fields_set:
            if "pdfFlowSize" in previous and previous["pdfFlowSize"] is not None:
                merged["pdfFlowSize"] = previous["pdfFlowSize"]
            elif explicit_profile:
                merged["pdfFlowSize"] = _PROFILE_LAYOUT_DEFAULTS[effective_profile]["pdfFlowSize"]
        elif merged.get("pdfFlowSize") is None:
            merged.pop("pdfFlowSize", None)
            if explicit_profile:
                merged["pdfFlowSize"] = _PROFILE_LAYOUT_DEFAULTS[effective_profile]["pdfFlowSize"]
        if "readingWeight" not in payload.preferences.model_fields_set:
            if "readingWeight" in previous and previous["readingWeight"] is not None:
                merged["readingWeight"] = previous["readingWeight"]
        elif merged.get("readingWeight") is None:
            merged.pop("readingWeight", None)

        # Desktop-only shortcuts must never be clobbered by mobile/tablet writes.
        if effective_profile != "desktop":
            existing_shortcuts = (
                previous.get("shortcuts")
                if isinstance(previous.get("shortcuts"), dict)
                else {}
            )
            merged["shortcuts"] = existing_shortcuts

        validated = DesktopPreferenceWrite(
            scope=payload.scope,
            revision=payload.revision,
            preferences=DesktopPreferences(**merged),
        )
        normalized = _dump_desktop_preferences(
            validated,
            include_default_pdf_flow=explicit_profile,
            profile=effective_profile,
        )
        if payload.scope == current["scope"] and normalized["preferences"] == current["preferences"]:
            # A lost receipt or redundant save must acknowledge the stored revision.
            return current
        if payload.scope != current["scope"] or payload.revision != current["revision"] + 1:
            raise WorkspaceError(409, "stale_preferences", "工作区或偏好已改变，请重新读取。")

        now = utc_now()
        new_device_bucket = {
            k: v
            for k, v in normalized["preferences"].items()
            if k in DEVICE_PREF_FIELDS and v is not None
        }
        updated_buckets = dict(device_buckets)
        updated_buckets[effective_profile] = new_device_bucket

        # Preserve desktop appearance untouched when saving from mobile/tablet;
        # mirror desktop appearance + latest global fields into desktop_preferences_v1
        # for seamless backward compatibility and rollback safety.
        if effective_profile == "desktop":
            desktop_mirror = dict(normalized["preferences"])
        else:
            existing_desktop_device = _resolve_desktop_device_bucket(desktop_row, device_buckets)
            existing_desktop_prefs = (
                desktop_row.get("preferences")
                if isinstance(desktop_row, dict) and isinstance(desktop_row.get("preferences"), dict)
                else {}
            )
            desktop_mirror = {
                **_BASE_GLOBAL_DEFAULTS,
                **existing_desktop_device,
            }
            if isinstance(existing_desktop_prefs.get("shortcuts"), dict):
                desktop_mirror["shortcuts"] = existing_desktop_prefs["shortcuts"]
            for field in GLOBAL_PREF_FIELDS:
                if field in normalized["preferences"]:
                    desktop_mirror[field] = normalized["preferences"][field]
                elif field in existing_desktop_prefs and field not in payload.preferences.model_fields_set:
                    desktop_mirror[field] = existing_desktop_prefs[field]

        conn.execute(
            """INSERT INTO workspace_settings(key,value_json,updated_at) VALUES(?,?,?)
               ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
            (_DEVICE_PREFS_KEY, json.dumps(updated_buckets), now),
        )
        # Strip newer device-only fields (like pdfFlowSize / readingWeight) from desktop_preferences_v1
        # so rolling back to v1.0.5 (which enforces extra="forbid") succeeds cleanly.
        desktop_mirror.pop("pdfFlowSize", None)
        desktop_mirror.pop("readingWeight", None)
        conn.execute(
            """INSERT INTO workspace_settings(key,value_json,updated_at) VALUES(?,?,?)
               ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
            (
                _DESKTOP_PREFS_KEY,
                json.dumps({"revision": payload.revision, "preferences": desktop_mirror}),
                now,
            ),
        )
    return normalized


@router.get("/settings/storage", response_model=StorageSettings, response_model_exclude_unset=True)
def get_storage_settings(request: Request) -> StorageSettings:
    manager = get_workspace_manager(request)
    return StorageSettings(**manager.settings())


@router.post("/settings/storage/course-files", dependencies=[Depends(verify_workspace_action)])
def save_course_files(request: Request) -> dict[str, str]:
    with get_workspace_manager(request).lease() as store:
        return {"path": str(export_course_files(store))}


@router.post("/settings/storage/open", dependencies=[Depends(verify_workspace_action)])
def open_workspace_directory(request: Request) -> dict[str, str]:
    manager = get_workspace_manager(request)
    with manager.lease() as store:
        path = str(store.root)
    try:
        if os.name == "nt":
            os.startfile(path)
        else:
            opener = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
            if not opener or (sys.platform != "darwin" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))):
                raise OSError("Desktop opener unavailable")
            subprocess.Popen([opener, path], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"path": path}
    except OSError as exc:
        raise WorkspaceError(503, "storage_open_unavailable", "无法打开文件管理器，可以复制当前数据目录。") from exc


@router.post(
    "/settings/storage/pick-directory",
    response_model=PickDirectoryResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def pick_storage_directory(request: Request) -> PickDirectoryResponse:
    raw_body = (await request.body()).strip()
    if raw_body and raw_body != b"{}":
        raise WorkspaceError(422, "invalid_input", "选择文件夹接口不接受请求参数。")
    selected = await pick_directory_async(is_disconnected=request.is_disconnected)
    return PickDirectoryResponse(path=selected)


@router.post(
    "/settings/storage/preview",
    response_model=PreviewStorageTargetResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def preview_storage_migration(
    payload: PreviewStorageTargetRequest,
    request: Request,
) -> PreviewStorageTargetResponse:
    manager = get_workspace_manager(request)
    result = manager.preview_target(
        Path(payload.path),
        use_subdirectory=payload.use_subdirectory,
    )
    return PreviewStorageTargetResponse(**result)


@router.put(
    "/settings/storage",
    response_model=StorageSettings, response_model_exclude_unset=True,
    dependencies=[Depends(verify_workspace_action)],
)
def update_storage_settings(
    payload: UpdateStorageSettingsRequest,
    request: Request,
) -> StorageSettings:
    manager = get_workspace_manager(request)
    expected = (
        Path(payload.expected_current_path)
        if payload.expected_current_path is not None
        else None
    )
    manager.migrate(Path(payload.path), expected_current_path=expected)
    return StorageSettings(**manager.settings())


class ExistingWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["open", "copy"]
    source: str = Field(min_length=1)
    target: str | None = None

    @model_validator(mode="after")
    def check_destination(self):
        if (self.action == "copy") != (self.target is not None):
            raise ValueError("仅复制操作需要指定副本目录。")
        return self


class ConfirmExisting(ExistingWorkspace):
    confirmation: str = Field(pattern="^[0-9a-f]{64}$")


class CancelSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str


@router.post("/settings/storage/existing/preview", dependencies=[Depends(verify_workspace_action)])
def inspect_existing(payload: ExistingWorkspace, request: Request) -> dict:
    return get_workspace_manager(request).existing(payload.source, payload.target)


@router.post("/settings/storage/existing", dependencies=[Depends(verify_workspace_action)])
def schedule_existing(payload: ConfirmExisting, request: Request) -> StorageSettings:
    return StorageSettings(**get_workspace_manager(request).existing(
        payload.source, payload.target, payload.confirmation,
    ))


@router.post("/settings/storage/existing/cancel", dependencies=[Depends(verify_workspace_action)])
def cancel_switch(payload: CancelSwitch, request: Request) -> StorageSettings:
    return StorageSettings(**get_workspace_manager(request).cancel_switch(payload.path))
