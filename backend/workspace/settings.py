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

FONT_PREFERENCE_DEFAULTS: dict[str, str] = {
    "readingZhFont": "wenyuan-serif",
    "readingLatinFont": "serif-classic",
    "uiZhFont": "wenyuan-sans",
    "uiLatinFont": "google-sans",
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


def _dump_desktop_preferences(record: DesktopPreferenceWrite) -> dict:
    dumped = record.model_dump(exclude_unset=True)
    prefs = dumped.get("preferences")
    if isinstance(prefs, dict):
        for field, default in FONT_PREFERENCE_DEFAULTS.items():
            prefs.setdefault(field, default)
    return dumped


def _desktop_preferences(root: Path, conn) -> dict:
    # Bind in-flight requests to their original root. Migration copies the row,
    # but the destination gets its own scope without a schema change.
    scope = hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest()
    row = conn.execute("SELECT value_json FROM workspace_settings WHERE key=?", (_DESKTOP_PREFS_KEY,)).fetchone()
    if not row:
        return {"scope": scope, "revision": 0, "preferences": None}
    return _dump_desktop_preferences(DesktopPreferenceWrite(**json.loads(row[0]), scope=scope))


@router.get("/settings/desktop-preferences")
def desktop_preferences(request: Request) -> dict:
    with get_workspace_manager(request).lease() as store, store.transaction(write=False) as conn:
        return _desktop_preferences(store.root, conn)


@router.put("/settings/desktop-preferences", dependencies=[Depends(verify_workspace_action)])
def save_desktop_preferences(payload: DesktopPreferenceWrite, request: Request) -> dict:
    with get_workspace_manager(request).lease() as store, store.transaction(write=True) as conn:
        current = _desktop_preferences(store.root, conn)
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
        payload = DesktopPreferenceWrite(
            scope=payload.scope,
            revision=payload.revision,
            preferences=DesktopPreferences(**merged),
        )
        normalized = _dump_desktop_preferences(payload)
        if payload.scope == current["scope"] and normalized["preferences"] == current["preferences"]:
            # A lost receipt or redundant save must acknowledge the stored revision.
            return current
        if payload.scope != current["scope"] or payload.revision != current["revision"] + 1:
            raise WorkspaceError(409, "stale_preferences", "工作区或偏好已改变，请重新读取。")
        conn.execute(
            """INSERT INTO workspace_settings(key,value_json,updated_at) VALUES(?,?,?)
               ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
            (_DESKTOP_PREFS_KEY, json.dumps({k: v for k, v in normalized.items() if k != "scope"}), utc_now()),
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
