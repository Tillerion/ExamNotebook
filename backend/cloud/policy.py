"""Worker-only policy. Consult it at side effects too, including background tasks."""

import ipaddress
import json
import os
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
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


def is_personal_ollama_url(url):
    """Allow loopback or RFC1918 LAN endpoints for persisted personal Ollama providers only."""
    if not isinstance(url, str) or not url.strip():
        return False
    parts = urlsplit(url.strip())
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        return False
    host = parts.hostname.strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Allow local mDNS/LAN hostnames only, never metadata/instance-data aliases.
        if host.split(".")[0] in ("metadata", "instance-data"):
            return False
        return host.endswith((".local", ".lan", ".home.arpa"))
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    if ip.is_loopback:
        return True
    if ip.version == 4:
        return (
            ip in ipaddress.ip_network("10.0.0.0/8")
            or ip in ipaddress.ip_network("172.16.0.0/12")
            or ip in ipaddress.ip_network("192.168.0.0/16")
        )
    return ip in ipaddress.ip_network("fc00::/7")


def is_personal_ollama(preset_id, protocol, url, *, persisted=False):
    return (
        CLOUD
        and PERSONAL
        and persisted
        and preset_id == "ollama"
        and protocol == "openai_compat"
        and is_personal_ollama_url(url)
    )


def local_codex():
    return CLOUD and PERSONAL and os.getenv("EXAM_PERSONAL_ALLOW_LOCAL_CODEX") == "1"


def personal_agy_cli_pref_path() -> Path:
    from ..workspace.providers.crypto import _config_dir

    return _config_dir() / "personal-agy-cli.json"


def _is_symlink_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def get_allow_personal_agy_cli() -> bool:
    """Host-only persisted opt-in switch for sharing agy_cli in personal cloud. Default strictly False."""
    if (
        not os.environ.get("EXAMNOTEBOOK_CONFIG_DIR", "").strip()
        and (
            os.environ.get("EXAMNOTEBOOK_TEST_MODE") == "1"
            or bool(os.environ.get("PYTEST_CURRENT_TEST", "").strip())
            or "pytest" in sys.modules
        )
    ):
        return False
    path = personal_agy_cli_pref_path()
    try:
        if not path.exists() or _is_symlink_or_junction(path) or not path.is_file():
            return False
        if _is_symlink_or_junction(path.parent):
            return False
        resolved = path.resolve(strict=True)
        if os.path.normcase(str(resolved)) != os.path.normcase(str(path.absolute())):
            return False
        raw = json.loads(path.read_bytes())
        return isinstance(raw, dict) and raw.get("allow_personal_agy_cli") is True
    except (OSError, ValueError):
        return False


def set_allow_personal_agy_cli(allow: bool) -> bool:
    """Persist host-only opt-in preference. Strictly forbidden in ANY cloud mode (strict or personal)."""
    if CLOUD:
        forbidden()
    flag = bool(allow)
    path = personal_agy_cli_pref_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if _is_symlink_or_junction(path.parent) or _is_symlink_or_junction(path):
        forbidden()
    try:
        resolved_parent = path.parent.resolve(strict=True)
    except OSError:
        forbidden()
    if os.path.normcase(str(resolved_parent)) != os.path.normcase(str(path.parent.absolute())):
        forbidden()
    payload = json.dumps({"allow_personal_agy_cli": flag}, ensure_ascii=False)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return flag


def is_personal_agy_cli_allowed() -> bool:
    """True ONLY in personal cloud mode when the host owner has explicitly opted in."""
    return bool(CLOUD and PERSONAL and get_allow_personal_agy_cli())


def is_personal_agy_cli(preset_id, protocol, *, persisted=False) -> bool:
    return bool(
        persisted
        and preset_id == "agy_cli"
        and protocol == "local_cli"
        and is_personal_agy_cli_allowed()
    )


def catalog_read(refresh):
    if CLOUD and not PERSONAL and refresh:
        forbidden()


def require_inference():
    if CLOUD:
        enabled()
        if not local_codex():
            raise WorkspaceError(
                403, "cloud_forbidden", "远程工作区未启用订阅，请选择 API 模型。"
            )


def provider(protocol, url, *, preset_id=None, persisted=False):
    if CLOUD:
        if is_personal_agy_cli(preset_id, protocol, persisted=persisted):
            enabled()
            return
        if protocol in ("local_cli", "codex_siwc"):
            raise WorkspaceError(
                403,
                "cloud_forbidden",
                "远程工作区不能使用本机订阅或 CLI，请选择 API 模型。",
            )
        if protocol not in ("openai_compat", "anthropic", "gemini"):
            forbidden()
        if is_personal_ollama(preset_id, protocol, url, persisted=persisted):
            enabled()
            return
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
    ollama_ok = is_personal_ollama(cfg.preset_id, cfg.protocol, cfg.base_url, persisted=True)
    agy_ok = is_personal_agy_cli(cfg.preset_id, cfg.protocol, persisted=True)
    provider(cfg.protocol, cfg.base_url, preset_id=cfg.preset_id, persisted=True)
    if (
        (not cfg.api_key and not ollama_ok and not agy_ok)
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
