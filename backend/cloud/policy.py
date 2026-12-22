"""Worker-only policy. Consult it at side effects too, including background tasks."""

import json
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

from ..workspace.common import WorkspaceError
from .config import PERSONAL, PROFILE, ROOT, account, link

CLOUD = os.environ.get("EXAMNOTEBOOK_CLOUD") == "1"
USER = os.environ.get("EXAM_ACCOUNT", "")
NATIVE = ContextVar("authorized_native_model", default=None)
LOCK = threading.RLock()
_reserved = 0


def forbidden():
    raise WorkspaceError(403, "cloud_forbidden", "该账号或云端模式未开放此功能。")


def current():
    try:
        row = json.loads((link(USER) / "policy.json").read_bytes())
        if row.pop("profile", "strict") != PROFILE or row["name"] != USER:
            forbidden()
        return row
    except (KeyError, OSError, ValueError):
        forbidden()


def enabled():
    row = current()
    if not row["enabled"]:
        forbidden()
    return row


def search():
    if CLOUD and not enabled()["allow_web_search"]:
        forbidden()


def endpoint(url, *, web=False):
    if CLOUD:
        enabled()
        import httpx

        from ..workspace.providers.public_network import check_domain

        try:
            check_domain(httpx.URL(url))
        except (httpx.InvalidURL, WorkspaceError):
            forbidden()
        allow = os.environ.get(
            "EXAM_SEARCH_ENDPOINTS" if web else "EXAM_MODEL_BASES", ""
        ).split(",")
        parts = urlsplit(url)
        if (
            (not PERSONAL and url not in allow)
            or parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.fragment
            or parts.query
        ):
            forbidden()


def local_codex():
    return CLOUD and PERSONAL and os.getenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX") == "1"


def catalog_read(refresh):
    if CLOUD and refresh:
        forbidden()


def require_inference():
    if CLOUD:
        enabled()
        if not local_codex():
            raise WorkspaceError(
                403, "cloud_forbidden", "远程工作区未启用订阅，请选择 API 模型。"
            )


def provider(protocol, url):
    if CLOUD:
        if protocol in ("local_cli", "codex_siwc"):
            raise WorkspaceError(
                403,
                "cloud_forbidden",
                "远程工作区不能使用本机订阅或 CLI，请选择 API 模型。",
            )
        if protocol not in ("openai_compat", "anthropic", "gemini"):
            forbidden()
        endpoint(url)


def model_mode(cfg, model):
    """Server rules are authoritative even if an editable catalog hides search."""
    from ..workspace.providers.registry import infer_web_search_mode

    entry = cfg.find_model(model)
    if PERSONAL:
        if not entry or not entry.enabled:
            forbidden()
        return infer_web_search_mode(entry, entry.vendor)
    rules = json.loads(os.environ.get("EXAM_MODEL_RULES") or "{}")
    mode = rules.get(cfg.base_url, {}).get(model)
    if not entry or mode not in ("none", "optional", "native"):
        forbidden()
    if infer_web_search_mode(entry, entry.vendor) == "native":
        return "native"
    return mode


def check_model(cfg, model, optional=False):
    if not CLOUD:
        return
    provider(cfg.protocol, cfg.base_url)
    if (
        not cfg.api_key
        or not model
        or any(c in model for c in "?#%\\")
        or ".." in model
    ):
        forbidden()
    mode = model_mode(cfg, model)
    if optional:
        if mode != "optional":
            forbidden()
        search()
    if mode == "native":
        search()
        if NATIVE.get() != (cfg.id, model):
            forbidden()


def home():
    return ROOT / "users" / account(USER)


def usage():
    total = 0
    roots = [home()]
    if PERSONAL:
        from .personal import EXCLUDED_CONFIG, directories

        config, data = directories()
        # Do not walk WebView cookies, cache or subscription profiles.
        roots = [data]
        for p in config.iterdir():
            if p == data or p.name.lower() in EXCLUDED_CONFIG:
                continue
            if p.is_symlink() or p.resolve() != p:
                forbidden()
            if p.is_dir():
                roots.append(p)
            elif p.is_file():
                total += p.stat().st_size
    for path in (item for root in roots for item in root.rglob("*")):
        try:
            if path.is_symlink() or (
                hasattr(path, "is_junction") and path.is_junction()
            ):
                forbidden()
            if path.is_file():
                total += path.stat().st_size
        except FileNotFoundError:
            continue
    return total


def check_file(size):
    if CLOUD and size > enabled()["file_bytes"]:
        raise WorkspaceError(413, "file_quota", "超过本账号的单文件上限。")


def full():
    raise WorkspaceError(
        507, "disk_quota", "工作区容量不足，请删除资料或联系管理员调整配额。"
    )


@contextmanager
def reserve(size):
    """Count in-flight bytes conservatively, even before staging files are visible."""
    global _reserved
    if not CLOUD:
        yield
        return
    with LOCK:
        if usage() + _reserved + size > enabled()["total_bytes"]:
            full()
        _reserved += size
    try:
        yield
    finally:
        with LOCK:
            _reserved -= size


def pages(conn):
    return conn.execute("PRAGMA page_count").fetchone()[0]


def check_commit(conn, before):
    # SQLite has serialized writers. Include pending logical DB growth and WAL
    # frames for those pages; existing physical WAL, sidecars and staging count too.
    growth = pages(conn) - before
    if growth > 0:
        size = conn.execute("PRAGMA page_size").fetchone()[0]
        if usage() + growth * (2 * size + 24) > current()["total_bytes"]:
            full()
