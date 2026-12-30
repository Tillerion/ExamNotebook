"""Official SIWC Responses transport for Phase 0 demo and workspace turns."""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import Field

from .messages import Contract, Message, ProbeAnswer
from .workspace.common import WorkspaceError

_LOGGER = logging.getLogger(__name__)
_REASONING_DELTA_EVENT_TYPES = frozenset(
    {
        "response.reasoning_summary_text.delta",
        "response.reasoning_text.delta",
    }
)
_ACTIVITY_EVENT_TYPES = frozenset(
    {
        "response.created",
        "response.in_progress",
        "response.output_item.added",
        "response.output_item.done",
        "response.reasoning_summary_part.added",
        "response.content_part.added",
    }
)

def _default_phase0_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local_app_data) if local_app_data else Path.home()
    return base / "ExamNotebook" / "phase0"


DIRECTORY = _default_phase0_directory()
RESULT = DIRECTORY / "last-live.json"
_INITIAL_DIRECTORY = DIRECTORY
_INITIAL_RESULT = RESULT


def _phase0_directory() -> Path:
    if DIRECTORY != _INITIAL_DIRECTORY:
        return DIRECTORY
    return _default_phase0_directory()


def _result_path() -> Path:
    if RESULT != _INITIAL_RESULT:
        return RESULT
    return _phase0_directory() / "last-live.json"
PROMPT = (
    "用中文简短解释市场均衡及需求截距提高的影响。需求 Qd=a-bP，供给 Qs=c+dP。"
    "formula 字段仅包含均衡价格与数量的一般 LaTeX 公式，不加数学定界符。"
)
API = "https://api.openai.com/v1"

MAX_CATALOG_BYTES = 2_000_000
MAX_SSE_BYTES = 2_000_000
MAX_OUTPUT_TEXT_BYTES = 24_000
DEFAULT_REQUEST_TIMEOUT_SECONDS = 35.0
DEFAULT_OVERALL_TIMEOUT_SECONDS = 90.0
GRANT_EXPIRY_BUFFER_SECONDS = 30.0
PROACTIVE_RENEW_WINDOW_SECONDS = 300.0
DESKTOP_WAIT_TIMEOUT_SECONDS = 18.0
ALLOWED_OUTPUT_ITEM_TYPES = frozenset({"message", "reasoning"})
PLAN_SCOPES = {"resource.invoke", "chatgpt.tokens.use.direct"}
TERMINAL_REFRESH_ERRORS = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}
SIGN_IN_MESSAGE = "请在电脑端重新登录 Codex 订阅。"
STALE_MESSAGE = "订阅登录已更改，本次请求已取消。"
PROXY_MESSAGE = "订阅代理连接失败，请在电脑端检查代理设置。"


class Unavailable(Exception):
    def __init__(
        self,
        status: int,
        reason: str,
        *,
        retryable: bool = False,
        error_kind: str = "",
    ):
        super().__init__(reason)
        self.status = status
        self.retryable = bool(retryable)
        self.error_kind = str(error_kind or "")


class ProtocolViolation(Unavailable):
    """Raised when an upstream response violates strict output or tool-free rules."""


class OutputTruncated(Unavailable):
    """Raised when upstream explicitly reports output truncation (e.g. max_output_tokens)."""


class AuthorizationRequired(Unavailable):
    def __init__(self, reason=SIGN_IN_MESSAGE):
        super().__init__(401, reason)


@dataclass(frozen=True, slots=True)
class ResponsesResult:
    model: str
    output_text: str
    elapsed_ms: int
    input_tokens: int | None
    output_tokens: int | None
    reasoning_effort: str | None = None


@dataclass(frozen=True, slots=True)
class CatalogModel:
    slug: str
    display_name: str
    reasoning_efforts: tuple[str, ...]
    default_reasoning_effort: str | None
    supports_vision: bool
    supports_structured_outputs: bool
    context_window: int | None


_CATALOG_CACHE_TTL_SECONDS = 300.0
_CATALOG_TRANSIENT_RETRY_DELAYS: tuple[float, ...] = (0.6, 1.5)
_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_GENERATION = 0
_CATALOG_CACHE: dict[str, tuple[float, list[CatalogModel], str]] = {}


def _sanitize_diag_token(value: str, *, default: str = "none", max_len: int = 48) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    cleaned = cleaned.strip("_")[:max_len]
    return cleaned or default


def _log_codex_diag(
    *,
    phase: str,
    kind: str,
    exc: BaseException,
    elapsed_s: float,
    stats: Mapping[str, Any] | None = None,
) -> None:
    s = stats or {}
    _LOGGER.warning(
        "CODEX_DIAG phase=%s kind=%s exc=%s elapsed=%.1fs events=%d bytes=%d thinking=%d text=%d last=%s",
        _sanitize_diag_token(phase, default="unknown"),
        _sanitize_diag_token(kind, default="unknown"),
        _sanitize_diag_token(type(exc).__name__, default="Exception"),
        max(0.0, float(elapsed_s)),
        int(s.get("sse_events", 0) or 0),
        int(s.get("sse_bytes", 0) or 0),
        int(s.get("thinking_chars", 0) or 0),
        int(s.get("text_chars", 0) or 0),
        _sanitize_diag_token(str(s.get("last_event_type") or ""), default="none"),
    )

_KNOWN_CATALOG_VISION_RE = re.compile(
    r"^(?:"
    r"gpt-4o(?:-mini)?|"
    r"gpt-4\.1(?:-(?:mini|nano))?|"
    r"gpt-5(?:\.[1-4])?(?:-(?:mini|nano))?|"
    r"gpt-5-chat-latest|"
    r"gpt-5\.6-luna|gpt-6-luna|"
    r"o3|"
    r"o4-mini"
    r")(?:-20\d{2}-\d{2}-\d{2})?$"
)


def model_catalog_generation() -> int:
    with _CATALOG_CACHE_LOCK:
        return _CATALOG_GENERATION


def clear_model_catalog_cache() -> None:
    """Clear the in-memory per-account model catalog cache."""
    global _CATALOG_GENERATION
    with _CATALOG_CACHE_LOCK:
        _CATALOG_GENERATION += 1
        _CATALOG_CACHE.clear()


class SavedReply(Contract):
    provider: Literal["siwc_responses"]
    model: str
    elapsed_ms: int = Field(ge=0)
    input_tokens: int | None
    output_tokens: int | None
    message: Message


def has_valid_grant(account: Any, *, now: float | None = None) -> bool:
    """Verify an authorization record has a non-empty bearer token and valid expiry."""
    if not isinstance(account, Mapping):
        return False
    token = account.get("access_token")
    if not isinstance(token, str) or not token.strip():
        return False
    expires_at = account.get("expires_at")
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        return False
    current_time = time.time() if now is None else now
    return float(expires_at) > current_time + GRANT_EXPIRY_BUFFER_SECONDS


def proactive_renew_window(account: Any) -> float:
    """Return adaptive proactive renewal lead time in seconds.

    Uses PROACTIVE_RENEW_WINDOW_SECONDS (300s) for standard 1-hour tokens and
    scales down to 25% of expires_in (clamped to [30s, 300s]) for short-lived
    grants so a freshly issued short grant never immediately re-triggers renewal.
    """
    if isinstance(account, Mapping):
        raw_lifetime = account.get("expires_in")
        if (
            isinstance(raw_lifetime, (int, float))
            and not isinstance(raw_lifetime, bool)
            and float(raw_lifetime) > 0.0
        ):
            return min(
                PROACTIVE_RENEW_WINDOW_SECONDS,
                max(GRANT_EXPIRY_BUFFER_SECONDS, float(raw_lifetime) * 0.25),
            )
    return PROACTIVE_RENEW_WINDOW_SECONDS


def needs_proactive_renewal(account: Any, *, now: float | None = None) -> bool:
    """Return True when a grant is expired or inside its proactive renewal window."""
    if not isinstance(account, Mapping):
        return False
    token = account.get("access_token")
    if not isinstance(token, str) or not token.strip():
        return True
    expires_at = account.get("expires_at")
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        return True
    current_time = time.time() if now is None else now
    return float(expires_at) <= current_time + proactive_renew_window(account)


def _has_refresh_grant(account: Any) -> bool:
    if not isinstance(account, Mapping):
        return False
    scopes = account.get("scope")
    client = account.get("client_id")
    token = account.get("refresh_token")
    return (
        isinstance(client, str)
        and bool(client.strip())
        and client != "dynamic_agent_client"
        and isinstance(token, str)
        and bool(token.strip())
        and isinstance(scopes, str)
        and PLAN_SCOPES <= set(scopes.split())
    )


class _WaitingForDesktop(dict):
    """Identity only. Never a bearer or a grant to renew in the worker."""


def has_usable_grant(account: Any) -> bool:
    """Check whether the saved authorization can be used or renewed locally."""
    return isinstance(account, _WaitingForDesktop) or has_valid_grant(account) or _has_refresh_grant(account)


def _profile():
    cloud = os.environ.get("EXAMNOTEBOOK_CLOUD") == "1"
    if cloud:
        from .cloud.policy import local_codex
        if not local_codex():
            return None
        if os.name != "nt" or not (_phase0_directory() / "registration.dpapi").exists():
            return None
    else:
        from .siwc import disabled_reason
        if disabled_reason() or not (_phase0_directory() / "registration.dpapi").exists():
            return None
    import pywintypes

    from .siwc import registration

    try:
        profile = registration()
        if not (
            isinstance(profile, dict)
            and profile.get("sub")
            and profile.get("client_id")
            and PLAN_SCOPES <= set(profile.get("scope", "").split())
        ):
            return None
        return profile
    except (OSError, ValueError, KeyError, TypeError, AttributeError, pywintypes.error):
        return None


def grant():
    profile = _profile()
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
        if (_desktop_reader.get() and profile and profile.get("login_generation")
                and not has_valid_grant(profile) and _has_refresh_grant(profile)):
            return _WaitingForDesktop({key: profile[key] for key in ("sub", "client_id", "login_generation")})
        return _readonly_account(profile)
    return profile if has_usable_grant(profile) else None


def sign_in_reason():
    profile = _profile()
    if profile and profile.get("access_token") and not has_valid_grant(profile):
        return "订阅授权已过期，请在电脑端的桌面应用中重新登录 Codex。"
    return SIGN_IN_MESSAGE


def login_key(account):
    if not account:
        return None
    # Pre-generation registrations keep the same opaque identity through
    # their first renewal. Every new consent creates a fresh random generation.
    generation = account.get("login_generation")
    if not generation:
        legacy = account.get("id_token") or account.get("access_token") or account.get("refresh_token")
        generation = hashlib.sha256(str(legacy).encode()).hexdigest()
    return account.get("sub"), account.get("client_id"), generation


_UNBOUND = object()
_request_login = ContextVar("subscription_request_login", default=_UNBOUND)
_desktop_reader = ContextVar("subscription_desktop_reader", default=False)


@contextmanager
def bind_request_login(*, desktop_reader=False):
    # Capture before route dispatch, thread pool queueing and background job
    # creation. A signed-out request must not acquire a subsequent login.
    reader = _desktop_reader.set(desktop_reader)
    try:
        token = _request_login.set(login_key(grant()))
        try:
            yield
        finally:
            _request_login.reset(token)
    finally:
        _desktop_reader.reset(reader)


def current_request_login():
    """Return only the login identity and reject a changed request context."""
    current = login_key(grant())
    bound = _request_login.get()
    if bound is not _UNBOUND and bound != current:
        raise AuthorizationRequired(STALE_MESSAGE)
    return current


def verify_commit_login(
    expected_login: Any,
    *,
    expected_token_hash: str | None = None,
) -> None:
    """Re-verify subscription identity & generation right before persisting results.

    Permits same-account, same-generation token rotation. Rejects logout, account
    switch, same-account re-login (new generation), explicit token revocation,
    corrupted credentials, or disabled subscription policy.
    """
    if expected_login is None or expected_login is _UNBOUND:
        return
    bound = _request_login.get()
    if bound is not _UNBOUND and bound != expected_login:
        raise AuthorizationRequired(STALE_MESSAGE)

    if grant is not _DEFAULT_GRANT or _profile is not _DEFAULT_PROFILE:
        current = _profile() if _profile is not _DEFAULT_PROFILE else grant()
        if isinstance(current, _WaitingForDesktop):
            _require_login(current, expected_login)
            return
        if not current or login_key(current) != expected_login:
            raise AuthorizationRequired(STALE_MESSAGE)
        if isinstance(current, Mapping) and "access_token" in current:
            raw_tok = current.get("access_token")
            if not isinstance(raw_tok, str) or not raw_tok.strip():
                raise AuthorizationRequired(STALE_MESSAGE)
            if expected_token_hash and _token_digest(raw_tok) != expected_token_hash:
                raw_exp = current.get("expires_at")
                if raw_exp is not None and (
                    isinstance(raw_exp, bool)
                    or not isinstance(raw_exp, (int, float))
                    or float(raw_exp) <= time.time() + GRANT_EXPIRY_BUFFER_SECONDS
                ):
                    raise AuthorizationRequired(STALE_MESSAGE)
        return

    if not _policy_allows_subscription():
        raise AuthorizationRequired(STALE_MESSAGE)
    profile = _profile()
    meta = _extract_non_secret_stream_meta(profile)
    if meta is None:
        raise AuthorizationRequired(STALE_MESSAGE)
    current_key, current_token_hash, has_token, expires_at = meta
    if current_key != expected_login or not has_token:
        raise AuthorizationRequired(STALE_MESSAGE)
    if expected_token_hash:
        if current_token_hash == expected_token_hash:
            if expires_at is None:
                raise AuthorizationRequired(STALE_MESSAGE)
            return
        if expires_at is None or expires_at <= time.time() + GRANT_EXPIRY_BUFFER_SECONDS:
            raise AuthorizationRequired(STALE_MESSAGE)


def _require_login(account, expected):
    bound = _request_login.get()
    if not account or login_key(account) != expected or (bound is not _UNBOUND and bound != expected):
        raise AuthorizationRequired(STALE_MESSAGE)


def _registration_stat_sig() -> tuple[str, int, int, int] | None:
    """Return a lightweight non-secret filesystem signature for registration.dpapi."""
    profile_path = _phase0_directory() / "registration.dpapi"
    try:
        st = profile_path.stat()
    except OSError:
        return None
    return (str(profile_path), st.st_mtime_ns, st.st_size, st.st_ino)


def _policy_allows_subscription() -> bool:
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
        from .cloud.policy import local_codex

        return bool(local_codex()) and os.name == "nt"
    from .siwc import disabled_reason

    return not disabled_reason()


def _token_digest(token: Any) -> str:
    if not isinstance(token, str) or not token.strip():
        return ""
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def _extract_non_secret_stream_meta(
    account: Mapping[str, Any] | None,
) -> tuple[Any, str, bool, float | None] | None:
    """Extract non-secret identity/expiry metadata for stream-time auth checks."""
    if not isinstance(account, Mapping):
        return None
    key = login_key(account)
    if key is None:
        return None
    raw_token = account.get("access_token")
    has_token = isinstance(raw_token, str) and bool(raw_token.strip())
    token_hash = _token_digest(raw_token) if has_token else ""
    raw_exp = account.get("expires_at")
    expires_at = (
        float(raw_exp)
        if isinstance(raw_exp, (int, float)) and not isinstance(raw_exp, bool)
        else None
    )
    return (key, token_hash, has_token, expires_at)


def _check_current(account):
    # The registration is atomically replaced. Never open a writable lock
    # file in a read-only consumer, or hold it over a network operation.
    current = grant()
    _require_login(current, login_key(account))
    if current.get("access_token") != account.get("access_token") or not has_valid_grant(current):
        raise AuthorizationRequired(STALE_MESSAGE)


def _seed_stream_auth_cache(
    account: Mapping[str, Any],
    cache: dict[str, Any],
    *,
    sig_before: tuple[str, int, int, int] | None,
) -> None:
    """Seed per-stream stat cache only when the file did not change during pre-check."""
    if grant is not _DEFAULT_GRANT or _profile is not _DEFAULT_PROFILE:
        return
    if sig_before is None:
        return
    sig_after = _registration_stat_sig()
    if sig_after != sig_before:
        return
    meta = _extract_non_secret_stream_meta(account)
    if meta is not None:
        cache["sig"] = sig_after
        cache["meta"] = meta


def _verify_stream_meta(
    meta: tuple[Any, str, bool, float | None] | None,
    *,
    expected_key: Any,
    initial_token_hash: str,
) -> None:
    bound = _request_login.get()
    if bound is not _UNBOUND and bound != expected_key:
        raise AuthorizationRequired(STALE_MESSAGE)
    if meta is None:
        raise AuthorizationRequired(STALE_MESSAGE)
    current_key, current_token_hash, has_token, expires_at = meta
    if current_key != expected_key or not has_token:
        raise AuthorizationRequired(STALE_MESSAGE)
    # Allow the exact token that opened this healthy stream to finish across
    # expires_at - 30s, OR a freshly rotated valid token of the SAME account &
    # login_generation. Any logout, account switch, same-account re-login,
    # revocation (stripped bearer token), or invalid replacement fails closed.
    if current_token_hash == initial_token_hash:
        if expires_at is None:
            raise AuthorizationRequired(STALE_MESSAGE)
        return
    if expires_at is None or expires_at <= time.time() + GRANT_EXPIRY_BUFFER_SECONDS:
        raise AuthorizationRequired(STALE_MESSAGE)


def _check_stream_current(
    account: Mapping[str, Any],
    cache: dict[str, Any] | None = None,
) -> None:
    """Verify active stream / pre-publish identity without per-token DPAPI decrypts.

    Tolerates same-account, same-login_generation background token rotation and
    healthy open streams crossing expires_at - 30s. Immediately fails closed on
    logout, account switch, same-account re-login, explicit revocation, policy
    disable, or unreadable/corrupted authorization state.
    """
    if _check_current is not _DEFAULT_CHECK_CURRENT:
        _check_current(account)
        return

    expected_key = login_key(account)
    initial_token_hash = _token_digest(account.get("access_token"))
    bound = _request_login.get()
    if expected_key is None or (bound is not _UNBOUND and bound != expected_key):
        raise AuthorizationRequired(STALE_MESSAGE)

    # Fallback path when unit tests monkeypatch subscription.grant or _profile directly.
    if grant is not _DEFAULT_GRANT or _profile is not _DEFAULT_PROFILE:
        current = _profile() if _profile is not _DEFAULT_PROFILE else grant()
        if isinstance(current, _WaitingForDesktop):
            _require_login(current, expected_key)
            return
        _verify_stream_meta(
            _extract_non_secret_stream_meta(current),
            expected_key=expected_key,
            initial_token_hash=initial_token_hash,
        )
        return

    if not _policy_allows_subscription():
        raise AuthorizationRequired(STALE_MESSAGE)

    sig = _registration_stat_sig()
    if sig is None:
        if cache is not None:
            cache.clear()
        raise AuthorizationRequired(STALE_MESSAGE)

    if cache is not None and cache.get("sig") == sig and cache.get("meta") is not None:
        _verify_stream_meta(
            cache["meta"],
            expected_key=expected_key,
            initial_token_hash=initial_token_hash,
        )
        return

    profile = _profile()
    meta = _extract_non_secret_stream_meta(profile)
    _verify_stream_meta(
        meta,
        expected_key=expected_key,
        initial_token_hash=initial_token_hash,
    )
    if cache is not None:
        sig_after = _registration_stat_sig()
        if sig_after == sig:
            cache["sig"] = sig
            cache["meta"] = meta
        else:
            cache.clear()


_DEFAULT_PROFILE = _profile
_DEFAULT_GRANT = grant
_DEFAULT_CHECK_CURRENT = _check_current


def _guard_dispatch(options, account):
    from .workspace.providers.public_network import check_model_dispatch

    def verify():
        _check_current(account)
        check_model_dispatch()

    # Public egress may queue DNS on the default executor. Recheck after
    # that wait and immediately before HTTP Core sends the request headers.
    if "transport" in options:
        options["transport"].before_send = verify

    async def trace(event, _info):
        if event.endswith(".send_request_headers.started"):
            verify()

    async def attach(request):
        check_model_dispatch()
        request.extensions["trace"] = trace

    options["event_hooks"] = {"request": [attach]}


async def _wait_for_desktop(expected):
    """Observe only. No request, message or writable lock reaches the owner."""
    deadline = time.monotonic() + DESKTOP_WAIT_TIMEOUT_SECONDS
    use_stat_cache = grant is _DEFAULT_GRANT and _profile is _DEFAULT_PROFILE
    last_waiting_sig = None
    if use_stat_cache:
        if not _policy_allows_subscription():
            raise AuthorizationRequired(STALE_MESSAGE)
        sig_before = _registration_stat_sig()
        if sig_before is None:
            raise AuthorizationRequired(STALE_MESSAGE)
        current = grant()
        _require_login(current, expected)
        if has_valid_grant(current):
            return current
        sig_after = _registration_stat_sig()
        last_waiting_sig = sig_before if sig_after == sig_before else None
    while time.monotonic() < deadline:
        await asyncio.sleep(0.1)
        if use_stat_cache:
            if not _policy_allows_subscription():
                raise AuthorizationRequired(STALE_MESSAGE)
            current_sig = _registration_stat_sig()
            if current_sig is None:
                raise AuthorizationRequired(STALE_MESSAGE)
            if last_waiting_sig is not None and current_sig == last_waiting_sig:
                continue
            sig_before = current_sig
            current = grant()
            _require_login(current, expected)
            if has_valid_grant(current):
                return current
            sig_after = _registration_stat_sig()
            last_waiting_sig = sig_before if sig_after == sig_before else None
            continue
        current = grant()
        _require_login(current, expected)
        if has_valid_grant(current):
            return current
    raise AuthorizationRequired(sign_in_reason())


async def _resolve_grant(account):
    if account is not None:
        if not has_valid_grant(account):
            raise AuthorizationRequired()
        return account
    initial = grant()
    if not initial:
        raise AuthorizationRequired(sign_in_reason())
    _require_login(initial, login_key(initial))
    if isinstance(initial, _WaitingForDesktop):
        initial = await _wait_for_desktop(login_key(initial))
    elif not has_valid_grant(initial):
        initial = await asyncio.to_thread(renew_local_grant, initial)
    _check_current(initial)
    return initial


def _readonly_account(profile):
    # No token exchange, renewal or credential writes in a remote worker.
    if not has_valid_grant(profile):
        return None
    return {key: value for key, value in profile.items() if key != "refresh_token"}


def _without_bearer_tokens(account: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in account.items()
        if key not in {
            "access_token", "refresh_token", "expires_at", "expires_in", "earliest_refresh_at",
        }
    }


def _reject_local_grant(rejected):
    """Ignore a late 401 for a replaced or already removed registration."""
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
        return
    from .siwc import registration, registration_lock, protected_write, disabled_reason

    if disabled_reason():
        return
    try:
        with registration_lock():
            current = registration()
            if (
                current
                and current == rejected
                and login_key(current) == login_key(rejected)
                and current.get("access_token") == rejected.get("access_token")
            ):
                protected_write(_without_bearer_tokens(current))
                clear_model_catalog_cache()
    except Exception:
        # Preserve the original sanitized error if the local file is unavailable.
        pass


def _subscription_egress_options(*, synchronous: bool = False) -> dict[str, Any]:
    # Load lazily because the Provider Hub also imports subscription support.
    from .workspace.providers.public_network import (
        PublicAsyncTransport,
        PublicSyncTransport,
        proxy_enabled,
        public_egress_enabled,
        service_options,
    )

    if not public_egress_enabled():
        return {}
    # Only the fixed cloud catalog and Responses endpoints, never token renewal.
    if not synchronous and proxy_enabled():
        from .cloud.policy import local_codex

        if local_codex():
            return service_options(PublicAsyncTransport)
    transport = PublicSyncTransport() if synchronous else PublicAsyncTransport()
    return {"transport": transport, "trust_env": False}


def renew_local_grant(expected=None) -> Mapping[str, Any]:
    """Single-flight across processes, with a short compare-and-write lock."""
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
        raise AuthorizationRequired()
    from .siwc import disabled_reason
    if disabled_reason():
        raise AuthorizationRequired()
    import pywintypes

    from .siwc import ISSUER, RESOURCE, protected_write, registration_lock, renewal_lock

    key = login_key(expected if expected is not None else grant())

    def save_if_current(record):
        with registration_lock():
            if grant() != account:
                raise AuthorizationRequired(STALE_MESSAGE)
            protected_write(record)

    try:
        with renewal_lock():
            with registration_lock():
                account = grant()
                _require_login(account, key)
            if has_valid_grant(account) and (
                not needs_proactive_renewal(account)
                or (
                    isinstance(expected, Mapping)
                    and account.get("access_token") != expected.get("access_token")
                )
            ):
                return account
            if not _has_refresh_grant(account):
                raise AuthorizationRequired()
            earliest = account.get("earliest_refresh_at")
            if isinstance(earliest, (int, float)) and earliest > time.time():
                raise Unavailable(503, "订阅授权暂不能续期，请稍后重试。")

            endpoint = ISSUER + "/api/accounts/oauth/token"
            refresh_data = {
                "grant_type": "refresh_token",
                "client_id": account["client_id"],
                "refresh_token": account["refresh_token"],
                "resource": RESOURCE,
            }
            client_options = _subscription_egress_options(synchronous=True)

            def check_rotation():
                with registration_lock():
                    if grant() != account:
                        raise AuthorizationRequired(STALE_MESSAGE)

            if client_options:
                client_options["transport"].before_send = check_rotation
                with httpx.Client(timeout=15, follow_redirects=False, **client_options) as client:
                    check_rotation()
                    response = client.post(endpoint, data=refresh_data)
            else:
                check_rotation()
                response = httpx.post(endpoint, data=refresh_data, timeout=15, follow_redirects=False)
            _require_login(grant(), key)
            if response.status_code == 429 or response.status_code >= 500:
                raise Unavailable(503, "订阅授权服务暂不可用，请稍后重试。")
            payload = response.json()
            if not isinstance(payload, dict):
                raise Unavailable(502, "订阅授权服务返回格式异常，请稍后重试。")
            if not response.is_success:
                error = payload.get("error")
                if isinstance(error, str) and error in TERMINAL_REFRESH_ERRORS:
                    save_if_current(_without_bearer_tokens(account))
                    raise AuthorizationRequired()
                if error == "invalid_client":
                    raise Unavailable(403, "订阅授权的客户端配置已失效，请检查应用授权。")
                raise Unavailable(502, "订阅授权续期失败，请稍后重试。")

            access = payload.get("access_token")
            refresh = payload.get("refresh_token")
            lifetime = payload.get("expires_in")
            token_type = payload.get("token_type")
            scopes = payload.get("scope")
            if (
                not isinstance(access, str) or not access.strip()
                or not isinstance(refresh, str) or not refresh.strip()
                or type(lifetime) not in (int, float) or not (30 < lifetime <= 86400)
                or not isinstance(token_type, str) or token_type.lower() != "bearer"
                or not isinstance(scopes, str)
            ):
                raise Unavailable(502, "订阅授权续期返回格式异常，请稍后重试。")
            if not PLAN_SCOPES <= set(scopes.split()):
                save_if_current(_without_bearer_tokens(account))
                raise AuthorizationRequired()
            updated = {
                **_without_bearer_tokens(account),
                "login_generation": key[2],
                "access_token": access,
                "refresh_token": refresh,
                "expires_in": lifetime,
                "expires_at": time.time() + lifetime,
                "token_type": token_type,
                "scope": scopes,
            }
            if type(payload.get("earliest_refresh_at")) in (int, float):
                updated["earliest_refresh_at"] = payload["earliest_refresh_at"]
            identity = payload.get("id_token")
            if isinstance(identity, str) and identity:
                updated["id_token"] = identity
            save_if_current(updated)
            return updated
    except WorkspaceError as error:
        raise Unavailable(error.status, error.message) from None
    except httpx.ProxyError:
        raise Unavailable(502, PROXY_MESSAGE) from None
    except httpx.TimeoutException as error:
        raise Unavailable(504, "订阅授权续期超时，请稍后重试。") from error
    except (httpx.RequestError, ValueError) as error:
        raise Unavailable(502, "订阅授权服务连接或返回异常，请稍后重试。") from error
    except (OSError, pywintypes.error) as error:
        raise Unavailable(503, "暂时无法更新本机订阅授权，请稍后重试。") from error


def saved():
    try:
        result_path = _result_path()
        if result_path.stat().st_size <= 48000:
            return SavedReply.model_validate_json(result_path.read_bytes())
    except (ValueError, OSError):
        pass
    return None


def save(reply):
    directory = _phase0_directory()
    result_path = _result_path()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        handle.write(reply.model_dump_json().encode())
        name = Path(handle.name)
    try:
        name.replace(result_path)
    finally:
        name.unlink(missing_ok=True)


def check_http(response):
    if response.is_success:
        return
    messages = {
        401: "订阅服务未接受当前授权，请在电脑端重新登录。",
        403: "此账号或工作区未允许订阅请求。",
        429: "已达到用量限制，请在 ChatGPT 用量设置中查看。",
        503: "订阅服务暂不可用。",
    }
    status = response.status_code
    is_transient_http = status in (502, 503)
    raise Unavailable(
        status if status in messages else 502,
        messages.get(status, f"订阅服务返回 HTTP {status}。"),
        retryable=is_transient_http,
        error_kind=f"http_{status}" if is_transient_http else "",
    )


def _extract_reasoning_efforts(item: Mapping[str, Any]) -> tuple[str, ...]:
    raw_levels = (
        item.get("supported_reasoning_levels")
        or item.get("reasoning_levels")
        or item.get("reasoning_efforts")
    )
    if not isinstance(raw_levels, list):
        return ()
    efforts: list[str] = []
    seen: set[str] = set()
    for entry in raw_levels:
        raw_effort: Any = None
        if isinstance(entry, str):
            raw_effort = entry
        elif isinstance(entry, Mapping):
            raw_effort = entry.get("effort") or entry.get("level") or entry.get("id")
        if isinstance(raw_effort, str):
            cleaned = raw_effort.strip().lower()
            if cleaned and len(cleaned) <= 32 and cleaned not in seen:
                seen.add(cleaned)
                efforts.append(cleaned)
    return tuple(efforts)


def _extract_supports_vision(item: Mapping[str, Any], slug: str) -> bool:
    modalities = item.get("input_modalities")
    if isinstance(modalities, list):
        return any(
            isinstance(m, str) and m.strip().lower() == "image" for m in modalities
        )
    if isinstance(item.get("supports_vision"), bool):
        return bool(item["supports_vision"])
    capabilities = item.get("capabilities")
    if isinstance(capabilities, Mapping) and isinstance(
        capabilities.get("vision"), bool
    ):
        return bool(capabilities["vision"])
    return bool(_KNOWN_CATALOG_VISION_RE.fullmatch(slug))


def _extract_supports_structured_outputs(item: Mapping[str, Any]) -> bool:
    if isinstance(item.get("supports_structured_outputs"), bool):
        return bool(item["supports_structured_outputs"])
    capabilities = item.get("capabilities")
    if isinstance(capabilities, Mapping) and isinstance(
        capabilities.get("structured_outputs"), bool
    ):
        return bool(capabilities["structured_outputs"])
    return True


def _extract_context_window(item: Mapping[str, Any]) -> int | None:
    for key in ("context_window", "max_context_tokens", "context_length"):
        val = item.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    return None


def parse_catalog_models(catalog_payload: Any) -> list[CatalogModel]:
    """Parse visible models and their advertised capabilities from /v1/models."""
    if not isinstance(catalog_payload, Mapping):
        raise Unavailable(502, "订阅服务连接或返回格式异常。")
    raw_models = catalog_payload.get("models")
    if not isinstance(raw_models, list):
        raise Unavailable(502, "订阅服务连接或返回格式异常。")
    models: list[CatalogModel] = []
    seen_slugs: set[str] = set()
    for item in raw_models:
        if not isinstance(item, Mapping):
            continue
        if item.get("visibility") != "list":
            continue
        slug_raw = item.get("slug")
        if not isinstance(slug_raw, str) or not slug_raw.strip():
            continue
        slug = slug_raw.strip()
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        raw_display = item.get("display_name") or item.get("name")
        display_name = (
            raw_display.strip()
            if isinstance(raw_display, str) and raw_display.strip()
            else slug
        )
        efforts = _extract_reasoning_efforts(item)
        raw_default_effort = item.get("default_reasoning_level") or item.get(
            "default_reasoning_effort"
        )
        default_effort: str | None = None
        if isinstance(raw_default_effort, str):
            cleaned_def = raw_default_effort.strip().lower()
            if cleaned_def and (not efforts or cleaned_def in efforts):
                default_effort = cleaned_def
        if default_effort is None and efforts:
            default_effort = "medium" if "medium" in efforts else efforts[0]
        models.append(
            CatalogModel(
                slug=slug,
                display_name=display_name,
                reasoning_efforts=efforts,
                default_reasoning_effort=default_effort,
                supports_vision=_extract_supports_vision(item, slug),
                supports_structured_outputs=_extract_supports_structured_outputs(item),
                context_window=_extract_context_window(item),
            )
        )
    if not models:
        raise Unavailable(403, "此账号没有可选模型。")
    return models


def _extract_visible_catalog_models(catalog_payload: Any) -> list[str]:
    return [entry.slug for entry in parse_catalog_models(catalog_payload)]


def _account_cache_key(account: Mapping[str, Any], api_base: str) -> str:
    client_id = str(account.get("client_id") or "")
    token = str(account.get("access_token") or "")
    identity = str(account.get("id_token") or "")
    fingerprint = hashlib.sha256(
        f"{api_base}|{client_id}|{identity or token}|{login_key(account)}".encode("utf-8")
    ).hexdigest()
    return fingerprint


async def fetch_model_catalog(
    *,
    account: Mapping[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    api_base: str = API,
    timeout: float = 15.0,
    force_refresh: bool = False,
    _managed: bool = False,
) -> tuple[list[CatalogModel], str]:
    """Fetch authorized visible models and capabilities from /v1/models (no generation)."""
    global _CATALOG_GENERATION
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
        from .cloud import policy

        policy.require_inference()
        if api_base != API:
            policy.forbidden()
    with _CATALOG_CACHE_LOCK:
        generation = _CATALOG_GENERATION
    resolved_account = await _resolve_grant(account)
    managed = account is None or _managed
    if managed:
        _check_current(resolved_account)

    cache_key = _account_cache_key(resolved_account, api_base)
    now_mono = time.monotonic()
    if transport is None:
        with _CATALOG_CACHE_LOCK:
            if force_refresh:
                # A failed manual refresh must not make the next request look healthy.
                _CATALOG_CACHE.pop(cache_key, None)
            else:
                cached = _CATALOG_CACHE.get(cache_key)
                if cached is not None and (now_mono - cached[0]) < _CATALOG_CACHE_TTL_SECONDS:
                    return list(cached[1]), cached[2]

    token = str(resolved_account["access_token"]).strip()

    def _build_catalog_client_kwargs() -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "headers": {"Authorization": f"Bearer {token}"},
            "timeout": max(1.0, float(timeout)),
            "follow_redirects": False,
        }
        if transport is not None:
            kwargs["transport"] = transport
        else:
            kwargs.update(_subscription_egress_options())
            if managed:
                _guard_dispatch(kwargs, resolved_account)
        return kwargs

    retry_delays = tuple(_CATALOG_TRANSIENT_RETRY_DELAYS)
    parsed: list[CatalogModel] | None = None
    for attempt in range(len(retry_delays) + 1):
        attempt_start = time.monotonic()
        retry_exc: Unavailable | None = None
        retry_cause: BaseException | None = None
        try:
            async with httpx.AsyncClient(**_build_catalog_client_kwargs()) as client:
                if managed:
                    _check_current(resolved_account)
                catalog = await client.get(api_base + "/models")
                if managed:
                    _check_stream_current(resolved_account)
                check_http(catalog)
                if len(catalog.content) > MAX_CATALOG_BYTES:
                    raise Unavailable(502, "模型目录响应超出大小上限。")
                parsed = parse_catalog_models(catalog.json())
                break
        except asyncio.CancelledError:
            raise
        except Unavailable as exc:
            if exc.status == 401 and account is None and not isinstance(exc, AuthorizationRequired):
                await asyncio.to_thread(_reject_local_grant, resolved_account)
            if exc.retryable and exc.status in (502, 503):
                _log_codex_diag(
                    phase="models",
                    kind=exc.error_kind or f"http_{exc.status}",
                    exc=exc,
                    elapsed_s=time.monotonic() - attempt_start,
                )
                retry_exc = exc
                retry_cause = exc
            else:
                raise
        except WorkspaceError as error:
            raise Unavailable(error.status, error.message) from None
        except httpx.ProxyError:
            raise Unavailable(502, PROXY_MESSAGE) from None
        except (TimeoutError, httpx.TimeoutException) as error:
            kind = "connect_timeout" if isinstance(error, httpx.ConnectTimeout) else "timeout"
            _log_codex_diag(
                phase="models",
                kind=kind,
                exc=error,
                elapsed_s=time.monotonic() - attempt_start,
            )
            retry_exc = Unavailable(
                504,
                "获取模型目录超时，请稍后重试。",
                retryable=True,
                error_kind=kind,
            )
            retry_cause = error
        except httpx.ConnectError as error:
            _log_codex_diag(
                phase="models",
                kind="connect_error",
                exc=error,
                elapsed_s=time.monotonic() - attempt_start,
            )
            retry_exc = Unavailable(
                502,
                "连接订阅服务失败（请检查网络或代理设置），请重试。",
                retryable=True,
                error_kind="connect_error",
            )
            retry_cause = error
        except (
            httpx.RemoteProtocolError,
            httpx.ReadError,
            httpx.WriteError,
            httpx.ProtocolError,
        ) as error:
            _log_codex_diag(
                phase="models",
                kind="stream_disconnected",
                exc=error,
                elapsed_s=time.monotonic() - attempt_start,
            )
            retry_exc = Unavailable(
                502,
                "订阅服务流式连接中途断开（获取模型目录阶段），请重试。",
                retryable=True,
                error_kind="stream_disconnected",
            )
            retry_cause = error
        except (httpx.DecodingError, json.JSONDecodeError, UnicodeDecodeError) as error:
            _log_codex_diag(
                phase="models",
                kind="decode_error",
                exc=error,
                elapsed_s=time.monotonic() - attempt_start,
            )
            raise Unavailable(
                502,
                "订阅服务返回数据帧解析异常（获取模型目录阶段），请重试。",
                retryable=True,
                error_kind="decode_error",
            ) from error
        except httpx.RequestError as error:
            _log_codex_diag(
                phase="models",
                kind="request_error",
                exc=error,
                elapsed_s=time.monotonic() - attempt_start,
            )
            retry_exc = Unavailable(
                502,
                "连接订阅服务失败（请检查网络或代理设置），请重试。",
                retryable=True,
                error_kind="request_error",
            )
            retry_cause = error
        except (KeyError, TypeError) as error:
            _log_codex_diag(
                phase="models",
                kind="internal_data_error",
                exc=error,
                elapsed_s=time.monotonic() - attempt_start,
            )
            raise Unavailable(
                502,
                "订阅服务响应数据结构异常。",
                retryable=False,
                error_kind="internal_data_error",
            ) from error
        except ValueError as error:
            _log_codex_diag(
                phase="models",
                kind="value_error",
                exc=error,
                elapsed_s=time.monotonic() - attempt_start,
            )
            raise Unavailable(
                502,
                "订阅服务返回格式异常。",
                retryable=False,
                error_kind="value_error",
            ) from error

        if retry_exc is not None:
            if attempt >= len(retry_delays):
                if retry_cause is not None and retry_cause is not retry_exc:
                    raise retry_exc from retry_cause
                raise retry_exc
            if managed:
                _check_current(resolved_account)
            delay = max(0.0, float(retry_delays[attempt]))
            if delay > 0:
                await asyncio.sleep(delay)
            if managed:
                _check_current(resolved_account)

    assert parsed is not None

    fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if managed:
        _check_stream_current(resolved_account)
    if transport is None:
        with _CATALOG_CACHE_LOCK:
            if generation != _CATALOG_GENERATION:
                raise AuthorizationRequired()
            if managed:
                _check_stream_current(resolved_account)
            if force_refresh:
                # Ordinary requests started while the forced read was in flight
                # may never replace the just-verified result.
                _CATALOG_GENERATION += 1
            _CATALOG_CACHE.clear()
            _CATALOG_CACHE[cache_key] = (time.monotonic(), list(parsed), fetched_at)
    return parsed, fetched_at


def select_catalog_model(catalog_payload: Any) -> str:
    """Select the first visible model slug from an authorized /v1/models catalog."""
    return _extract_visible_catalog_models(catalog_payload)[0]


def select_verified_catalog_model(
    catalog_payload: Any, *, required_slug: str
) -> str:
    """Verify an explicitly configured model slug is offered by the authorized catalog."""
    target = required_slug.strip()
    if not target:
        raise Unavailable(403, "尚未配置可用的视觉复核模型，未发送图片。")
    models = _extract_visible_catalog_models(catalog_payload)
    if target not in models:
        raise Unavailable(
            403,
            "当前授权账号的模型目录未提供已配置的视觉复核模型，未发送图片。",
        )
    return target


def _select_catalog_entry(
    models: Sequence[CatalogModel],
    *,
    required_model: str | None = None,
    selected_model: str | None = None,
    reasoning_effort: str | None = None,
    require_vision: bool = False,
    require_structured_outputs: bool = True,
) -> tuple[CatalogModel, str | None]:
    if not models:
        raise Unavailable(502, "当前授权账号暂无可用模型。")
    by_slug = {entry.slug: entry for entry in models}

    if required_model is not None:
        target = required_model.strip()
        if not target:
            raise Unavailable(403, "尚未配置可用的视觉复核模型，未发送图片。")
        entry = by_slug.get(target)
        if entry is None:
            raise Unavailable(
                403,
                "当前授权账号的模型目录未提供已配置的视觉复核模型，未发送图片。",
            )
    elif selected_model is not None and selected_model.strip():
        target = selected_model.strip()
        entry = by_slug.get(target)
        if entry is None:
            raise Unavailable(
                422,
                f"当前授权账号的模型目录未提供所选模型「{target}」，请刷新目录并重新选择。",
            )
    else:
        entry = models[0]

    if require_vision and not entry.supports_vision:
        raise Unavailable(
            422,
            f"所选模型「{entry.slug}」不支持图像输入，请切换支持视觉的模型或关闭本轮视觉复核。",
        )

    if require_structured_outputs and not entry.supports_structured_outputs:
        raise Unavailable(
            422,
            f"所选模型「{entry.slug}」不支持结构化输出，请重新选择其他模型。",
        )

    resolved_effort: str | None = None
    if (reasoning_effort or "").strip().lower() not in ("", "auto", "default"):
        effort = reasoning_effort.strip().lower()
        if not entry.reasoning_efforts:
            raise Unavailable(
                422,
                f"所选模型「{entry.slug}」不支持自定义推理档位「{effort}」，请使用默认设置。",
            )
        if effort not in entry.reasoning_efforts:
            supported = " / ".join(entry.reasoning_efforts)
            raise Unavailable(
                422,
                f"模型「{entry.slug}」不支持推理档位「{effort}」（可选：{supported}），请重新选择。",
            )
        resolved_effort = effort

    return entry, resolved_effort


def resolve_catalog_selection(
    catalog_payload: Any,
    *,
    required_model: str | None = None,
    selected_model: str | None = None,
    reasoning_effort: str | None = None,
    require_vision: bool = False,
    require_structured_outputs: bool = True,
) -> tuple[CatalogModel, str | None]:
    """Resolve and strictly validate a model & reasoning effort against /v1/models."""
    models = parse_catalog_models(catalog_payload)
    return _select_catalog_entry(
        models,
        required_model=required_model,
        selected_model=selected_model,
        reasoning_effort=reasoning_effort,
        require_vision=require_vision,
        require_structured_outputs=require_structured_outputs,
    )


def extract_completed_output(
    response: Any,
    selected: str,
    elapsed: int,
    *,
    max_output_bytes: int = MAX_OUTPUT_TEXT_BYTES,
    disallowed_item_message: str = "订阅回复包含允许范围之外的内容。",
) -> ResponsesResult:
    """Validate a completed Responses payload and extract bounded assistant output text."""
    if not isinstance(response, Mapping):
        raise ProtocolViolation(502, "模型返回格式异常。")
    status = response.get("status")
    if status != "completed":
        if status == "incomplete":
            details = response.get("incomplete_details")
            reason = (
                str(details.get("reason") or "").strip().lower()
                if isinstance(details, Mapping)
                else ""
            )
            if reason == "max_output_tokens":
                raise OutputTruncated(
                    502,
                    "订阅模型输出达到长度上限被截断，建议精简任务范围、拆批或调低思考档位后重试。",
                )
            raise Unavailable(502, "订阅服务返回未完成状态，本次生成未完整结束，请重试。")
        raise Unavailable(502, "模型未完成回答。")
    output_items = response.get("output")
    if not isinstance(output_items, list):
        raise ProtocolViolation(502, "模型返回缺少有效的 output 列表。")

    texts: list[str] = []
    for item in output_items:
        if not isinstance(item, Mapping):
            raise ProtocolViolation(502, disallowed_item_message)
        item_type = item.get("type")
        if item_type not in ALLOWED_OUTPUT_ITEM_TYPES:
            raise ProtocolViolation(502, disallowed_item_message)
        if item_type != "message":
            continue
        if item.get("role") != "assistant":
            raise ProtocolViolation(502, disallowed_item_message)
        content = item.get("content")
        if not isinstance(content, list):
            raise ProtocolViolation(502, "模型返回消息内容格式异常。")
        for part in content:
            if not isinstance(part, Mapping):
                raise ProtocolViolation(502, "模型返回消息分段格式异常。")
            part_type = part.get("type")
            if part_type == "refusal":
                raise ProtocolViolation(502, "模型拒绝返回符合协议的结构化回答。")
            if part_type != "output_text":
                raise ProtocolViolation(502, disallowed_item_message)
            text = part.get("text")
            if not isinstance(text, str):
                raise ProtocolViolation(502, "模型返回文本字段类型无效。")
            texts.append(text)

    raw = "".join(texts)
    if not raw or len(raw.encode("utf-8")) > max_output_bytes:
        raise ProtocolViolation(502, "回复为空或过长。")

    usage = response.get("usage")
    if not isinstance(usage, Mapping):
        usage = {}
    in_tokens = usage.get("input_tokens")
    out_tokens = usage.get("output_tokens")
    model_name = response.get("model")
    resolved_model = (
        model_name.strip()
        if isinstance(model_name, str) and model_name.strip()
        else selected
    )
    return ResponsesResult(
        model=resolved_model,
        output_text=raw,
        elapsed_ms=max(0, int(elapsed)),
        input_tokens=(
            in_tokens
            if isinstance(in_tokens, int) and not isinstance(in_tokens, bool)
            else None
        ),
        output_tokens=(
            out_tokens
            if isinstance(out_tokens, int) and not isinstance(out_tokens, bool)
            else None
        ),
    )


def parse_final(response, selected, elapsed):
    extracted = extract_completed_output(
        response,
        selected,
        elapsed,
        disallowed_item_message="订阅回复包含样例范围之外的内容。",
    )
    try:
        message = ProbeAnswer.model_validate_json(extracted.output_text).message()
        return SavedReply(
            provider="siwc_responses",
            model=extracted.model,
            elapsed_ms=extracted.elapsed_ms,
            input_tokens=extracted.input_tokens,
            output_tokens=extracted.output_tokens,
            message=message,
        )
    except ValueError as error:
        raise ProtocolViolation(502, "模型回复未通过消息格式校验。") from error


def _is_rate_limit_event(event: Mapping[str, Any]) -> bool:
    candidates: list[Any] = [event.get("code"), event.get("error")]
    response = event.get("response")
    if isinstance(response, Mapping):
        candidates.append(response.get("error"))
    for item in candidates:
        if isinstance(item, str) and item in ("rate_limit_exceeded", "insufficient_quota"):
            return True
        if isinstance(item, Mapping):
            code = item.get("code")
            err_type = item.get("type")
            if code in ("rate_limit_exceeded", "insufficient_quota") or err_type in (
                "rate_limit_error",
                "insufficient_quota",
            ):
                return True
    return False


def _invoke_sse_callback(
    cb: Callable[[str], None] | None,
    value: str,
    *,
    label: str,
) -> None:
    """Run an SSE progress/delta callback while never breaking a healthy stream on UI errors."""
    if cb is None:
        return
    try:
        cb(value)
    except (AuthorizationRequired, Unavailable, asyncio.CancelledError):
        raise
    except Exception:
        _LOGGER.debug(
            "Codex SIWC SSE callback (%s) ignored error",
            label,
            exc_info=True,
        )


def _incomplete_reason(event: Mapping[str, Any]) -> str:
    """Return the normalized upstream incomplete_details.reason when explicitly provided."""
    candidates: list[Any] = []
    response = event.get("response")
    if isinstance(response, Mapping):
        candidates.append(response.get("incomplete_details"))
    candidates.append(event.get("incomplete_details"))
    for details in candidates:
        if isinstance(details, Mapping):
            reason = details.get("reason")
            if isinstance(reason, str) and reason.strip():
                return reason.strip().lower()
    return ""


def _format_progress_summary(stats_out: Mapping[str, Any] | None) -> str:
    """Format sanitized observable progress counts only (never raw reasoning text)."""
    if not isinstance(stats_out, Mapping):
        return ""
    text_chars = int(stats_out.get("text_chars", 0) or 0)
    thinking_chars = int(stats_out.get("thinking_chars", 0) or 0)
    sse_events = int(stats_out.get("sse_events", 0) or 0)
    if text_chars > 0:
        return f"（正文阶段，已接收 {text_chars:,} 字）"
    if thinking_chars > 0:
        return f"（深度思考阶段，已思考 {thinking_chars:,} 字）"
    if sse_events > 0:
        return f"（流式传输阶段，已接收 {sse_events} 条事件）"
    return ""


def _handle_sse_data(
    raw_data: str,
    *,
    selected_model: str,
    start_monotonic: float,
    max_output_bytes: int,
    disallowed_item_message: str,
    sse_event_name: str = "",
    on_before_event: Callable[[], None] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
    on_reasoning_delta: Callable[[str], None] | None = None,
    on_activity: Callable[[str], None] | None = None,
    timing_out: dict[str, float] | None = None,
    stats_out: dict[str, Any] | None = None,
) -> ResponsesResult | Literal["done"] | None:
    value = raw_data.strip()
    if not value:
        return None
    if value == "[DONE]":
        if sse_event_name == "error":
            summary = _format_progress_summary(stats_out)
            raise Unavailable(
                502,
                f"订阅服务未完成本次生成{summary}。",
                retryable=True,
                error_kind="sse_failed",
            )
        return "done"
    event = json.loads(value)
    if not isinstance(event, Mapping):
        summary = _format_progress_summary(stats_out)
        raise Unavailable(
            502,
            f"订阅服务返回数据帧解析异常{summary}，请重试。",
            retryable=True,
            error_kind="decode_error",
        )
    event_type = event.get("type")
    if isinstance(event_type, str) and stats_out is not None:
        stats_out["sse_events"] = int(stats_out.get("sse_events", 0)) + 1
        stats_out["last_event_type"] = event_type.replace("\r", "").replace("\n", "")[:64]
    if sse_event_name == "error" or event_type in ("error", "response.failed") or event.get("error") is not None:
        if _is_rate_limit_event(event):
            raise Unavailable(429, "已达到用量限制，请在 ChatGPT 用量设置中查看。")
        summary = _format_progress_summary(stats_out)
        raise Unavailable(
            502,
            f"订阅服务未完成本次生成{summary}。",
            retryable=True,
            error_kind="sse_failed",
        )
    if event_type == "response.incomplete":
        if _is_rate_limit_event(event):
            raise Unavailable(429, "已达到用量限制，请在 ChatGPT 用量设置中查看。")
        summary = _format_progress_summary(stats_out)
        reason = _incomplete_reason(event)
        if reason == "max_output_tokens":
            raise OutputTruncated(
                502,
                f"订阅模型输出达到长度上限被截断{summary}，建议精简任务范围、拆批或调低思考档位后重试。",
            )
        raise Unavailable(
            502,
            f"订阅服务返回未完成状态{summary}，本次生成未完整结束，请重试。",
            retryable=(reason != "content_filter"),
            error_kind="sse_incomplete",
        )
    if event_type in ("error", "response.failed"):
        if _is_rate_limit_event(event):
            raise Unavailable(429, "已达到用量限制，请在 ChatGPT 用量设置中查看。")
        summary = _format_progress_summary(stats_out)
        raise Unavailable(
            502,
            f"订阅服务未完成本次生成{summary}。",
            retryable=True,
            error_kind="sse_failed",
        )
    if isinstance(event_type, str) and event_type in _ACTIVITY_EVENT_TYPES:
        if on_before_event is not None:
            on_before_event()
        _invoke_sse_callback(on_activity, event_type, label="activity")
        return None
    if isinstance(event_type, str) and event_type in _REASONING_DELTA_EVENT_TYPES:
        delta_text = event.get("delta")
        if isinstance(delta_text, str) and delta_text:
            if on_before_event is not None:
                on_before_event()
            if stats_out is not None:
                stats_out["thinking_chars"] = int(stats_out.get("thinking_chars", 0)) + len(delta_text)
            if timing_out is not None and "t_upstream_first_thinking" not in timing_out:
                timing_out["t_upstream_first_thinking"] = time.perf_counter()
            _invoke_sse_callback(on_reasoning_delta, delta_text, label="reasoning_delta")
            _invoke_sse_callback(on_activity, event_type, label="activity")
        return None
    if event_type == "response.output_text.delta":
        delta_text = event.get("delta")
        if isinstance(delta_text, str) and delta_text:
            if on_before_event is not None:
                on_before_event()
            if stats_out is not None:
                stats_out["text_chars"] = int(stats_out.get("text_chars", 0)) + len(delta_text)
            if timing_out is not None and "t_upstream_first_text" not in timing_out:
                timing_out["t_upstream_first_text"] = time.perf_counter()
            _invoke_sse_callback(on_text_delta, delta_text, label="text_delta")
            _invoke_sse_callback(on_activity, event_type, label="activity")
        return None
    if event_type == "response.completed":
        if on_before_event is not None:
            on_before_event()
        return extract_completed_output(
            event.get("response"),
            selected_model,
            round((time.monotonic() - start_monotonic) * 1000),
            max_output_bytes=max_output_bytes,
            disallowed_item_message=disallowed_item_message,
        )
    return None


async def _consume_bounded_responses_sse(
    stream: httpx.Response,
    *,
    selected_model: str,
    start_monotonic: float,
    max_sse_bytes: int,
    max_output_bytes: int,
    disallowed_item_message: str,
    on_before_event: Callable[[], None] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
    on_reasoning_delta: Callable[[str], None] | None = None,
    on_activity: Callable[[str], None] | None = None,
    timing_out: dict[str, float] | None = None,
    stats_out: dict[str, Any] | None = None,
) -> ResponsesResult:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    total_bytes = 0
    line_buffer = ""
    pending_cr = False
    data_lines: list[str] = []
    current_event_name = ""

    def flush_event() -> ResponsesResult | Literal["done"] | None:
        nonlocal data_lines, current_event_name
        ev_name = current_event_name
        current_event_name = ""
        if not data_lines:
            return None
        joined = "\n".join(data_lines)
        data_lines = []
        return _handle_sse_data(
            joined,
            selected_model=selected_model,
            start_monotonic=start_monotonic,
            max_output_bytes=max_output_bytes,
            disallowed_item_message=disallowed_item_message,
            sse_event_name=ev_name,
            on_before_event=on_before_event,
            on_text_delta=on_text_delta,
            on_reasoning_delta=on_reasoning_delta,
            on_activity=on_activity,
            timing_out=timing_out,
            stats_out=stats_out,
        )

    def process_line(line: str) -> ResponsesResult | Literal["done"] | None:
        nonlocal current_event_name
        if line == "":
            return flush_event()
        if line.startswith(":"):
            return None
        if line.startswith("event:"):
            current_event_name = line[6:].strip()
            return None
        if line.startswith("data:"):
            raw_val = line[5:]
            if raw_val.startswith(" "):
                raw_val = raw_val[1:]
            stripped = raw_val.strip()
            if stripped == "[DONE]":
                ev_name = current_event_name
                pending = flush_event()
                if pending is not None:
                    return pending
                if ev_name == "error":
                    return _handle_sse_data(
                        "[DONE]",
                        selected_model=selected_model,
                        start_monotonic=start_monotonic,
                        max_output_bytes=max_output_bytes,
                        disallowed_item_message=disallowed_item_message,
                        sse_event_name=ev_name,
                        on_before_event=on_before_event,
                        on_text_delta=on_text_delta,
                        on_reasoning_delta=on_reasoning_delta,
                        on_activity=on_activity,
                        timing_out=timing_out,
                        stats_out=stats_out,
                    )
                return "done"
            # Support both standard blank-line-delimited SSE and newline-separated JSON data lines.
            if (
                len(data_lines) == 1
                and data_lines[0].strip().startswith("{")
                and data_lines[0].strip().endswith("}")
                and stripped.startswith("{")
            ):
                pending = flush_event()
                if pending is not None:
                    return pending
            data_lines.append(raw_val)
        return None

    async for chunk in stream.aiter_bytes():
        total_bytes += len(chunk)
        if stats_out is not None:
            stats_out["sse_bytes"] = total_bytes
        if total_bytes > max_sse_bytes:
            raise Unavailable(502, "回复超出大小上限。")
        text = decoder.decode(chunk, final=False)
        if not text:
            continue
        if pending_cr:
            pending_cr = False
            text = "\n" + text[1:] if text.startswith("\n") else "\n" + text
        if text.endswith("\r"):
            pending_cr = True
            text = text[:-1]
        line_buffer += text.replace("\r\n", "\n").replace("\r", "\n")
        while True:
            nl = line_buffer.find("\n")
            if nl == -1:
                break
            line = line_buffer[:nl]
            line_buffer = line_buffer[nl + 1 :]
            outcome = process_line(line)
            if isinstance(outcome, ResponsesResult):
                return outcome
            if outcome == "done":
                summary = _format_progress_summary(stats_out)
                raise Unavailable(
                    502,
                    f"回复流中途断开，未收到完成事件{summary}，请重试。",
                    retryable=True,
                    error_kind="stream_disconnected",
                )

    tail = decoder.decode(b"", final=True)
    if pending_cr:
        tail = "\n" + tail
    line_buffer += tail.replace("\r\n", "\n").replace("\r", "\n")
    if line_buffer:
        for line in line_buffer.split("\n"):
            outcome = process_line(line)
            if isinstance(outcome, ResponsesResult):
                return outcome
            if outcome == "done":
                summary = _format_progress_summary(stats_out)
                raise Unavailable(
                    502,
                    f"回复流中途断开，未收到完成事件{summary}，请重试。",
                    retryable=True,
                    error_kind="stream_disconnected",
                )
    outcome = flush_event()
    if isinstance(outcome, ResponsesResult):
        return outcome
    summary = _format_progress_summary(stats_out)
    raise Unavailable(
        502,
        f"回复流中途断开，未收到完成事件{summary}，请重试。",
        retryable=True,
        error_kind="stream_disconnected",
    )


async def run_structured_response(
    *,
    input_items: list[dict[str, Any]],
    instructions: str,
    schema_name: str | None = None,
    json_schema: dict[str, Any] | None = None,
    account: Mapping[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    overall_timeout: float = DEFAULT_OVERALL_TIMEOUT_SECONDS,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    max_sse_bytes: int = MAX_SSE_BYTES,
    max_output_bytes: int = MAX_OUTPUT_TEXT_BYTES,
    api_base: str = API,
    disallowed_item_message: str = "订阅回复包含允许范围之外的内容。",
    required_model: str | None = None,
    selected_model: str | None = None,
    reasoning_effort: str | None = None,
    require_vision: bool = False,
    on_text_delta: Callable[[str], None] | None = None,
    on_reasoning_delta: Callable[[str], None] | None = None,
    on_activity: Callable[[str], None] | None = None,
    timing_out: dict[str, float] | None = None,
    stream_stats_out: dict[str, Any] | None = None,
    before_send: Callable[[dict[str, Any]], None] | None = None,
) -> ResponsesResult:
    """Call /v1/models and /v1/responses with optional strict JSON schema and zero tools."""
    if os.environ.get("EXAMNOTEBOOK_CLOUD") == "1":
        from .cloud import policy

        policy.require_inference()
        if api_base != API:
            policy.forbidden()
    resolved_account = await _resolve_grant(account)
    stream_auth_cache: dict[str, Any] = {}

    def check_current():
        if account is None:
            _check_current(resolved_account)

    def check_stream_current():
        if account is None:
            _check_stream_current(resolved_account, stream_auth_cache)

    token = str(resolved_account["access_token"]).strip()
    start = time.monotonic()
    effective_overall = max(0.05, float(overall_timeout))
    effective_request = min(float(request_timeout), effective_overall)
    stream_stats: dict[str, Any] = {
        "elapsed_s": 0.0,
        "sse_events": 0,
        "sse_bytes": 0,
        "thinking_chars": 0,
        "text_chars": 0,
        "last_event_type": "",
    }
    response_connected = False
    checking_dispatch = False

    def _sync_stream_stats() -> float:
        elapsed_s = round(max(0.0, time.monotonic() - start), 3)
        stream_stats["elapsed_s"] = elapsed_s
        if stream_stats_out is not None:
            stream_stats_out.clear()
            stream_stats_out.update(stream_stats)
        return elapsed_s

    client_kwargs: dict[str, Any] = {
        "headers": {"Authorization": f"Bearer {token}"},
        "timeout": effective_request,
        "follow_redirects": False,
    }
    if transport is not None:
        client_kwargs["transport"] = transport
    else:
        client_kwargs.update(_subscription_egress_options())
        if account is None:
            _guard_dispatch(client_kwargs, resolved_account)

    try:
        async with (
            asyncio.timeout(effective_overall),
            httpx.AsyncClient(**client_kwargs) as client,
        ):
            if transport is None:
                models, _ = await fetch_model_catalog(
                    account=resolved_account,
                    _managed=account is None,
                    transport=None,
                    api_base=api_base,
                    timeout=effective_request,
                )
                entry, resolved_effort = _select_catalog_entry(
                    models,
                    required_model=required_model,
                    selected_model=selected_model,
                    reasoning_effort=reasoning_effort,
                    require_vision=require_vision,
                    require_structured_outputs=json_schema is not None,
                )
            else:
                check_current()
                catalog = await client.get(api_base + "/models")
                check_stream_current()
                check_http(catalog)
                if len(catalog.content) > MAX_CATALOG_BYTES:
                    raise Unavailable(502, "模型目录响应超出大小上限。")
                catalog_json = catalog.json()
                entry, resolved_effort = resolve_catalog_selection(
                    catalog_json,
                    required_model=required_model,
                    selected_model=selected_model,
                    reasoning_effort=reasoning_effort,
                    require_vision=require_vision,
                    require_structured_outputs=json_schema is not None,
                )
            model = entry.slug

            payload: dict[str, Any] = {
                "model": model,
                "input": input_items,
                "instructions": instructions,
                "tools": [],
                "store": False,
                "stream": True,
            }
            if json_schema is not None:
                if not schema_name:
                    raise ValueError("schema_name is required when json_schema is provided")
                payload["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "strict": True,
                        "schema": json_schema,
                    }
                }
            if resolved_effort is not None:
                payload["reasoning"] = {"effort": resolved_effort}
            if timing_out is not None:
                timing_out["t_upstream_request_sent"] = time.perf_counter()
            sig_before_stream = _registration_stat_sig() if account is None else None
            check_current()
            if account is None:
                _seed_stream_auth_cache(
                    resolved_account,
                    stream_auth_cache,
                    sig_before=sig_before_stream,
                )
            if before_send is not None:
                checking_dispatch = True
                before_send(payload)
                checking_dispatch = False
            async with client.stream(
                "POST", api_base + "/responses", json=payload
            ) as stream:
                check_stream_current()
                check_http(stream)
                response_connected = True
                if timing_out is not None:
                    timing_out["t_upstream_connect"] = time.perf_counter()
                result = await _consume_bounded_responses_sse(
                    stream,
                    selected_model=model,
                    start_monotonic=start,
                    max_sse_bytes=max_sse_bytes,
                    max_output_bytes=max_output_bytes,
                    disallowed_item_message=disallowed_item_message,
                    on_before_event=check_stream_current if account is None else None,
                    on_text_delta=on_text_delta,
                    on_reasoning_delta=on_reasoning_delta,
                    on_activity=on_activity,
                    timing_out=timing_out,
                    stats_out=stream_stats,
                )
        # Final identity/generation re-check AFTER async stream & HTTP client close completes.
        # Bypasses stream_auth_cache to perform one real DPAPI check so logout/switch/relogin
        # or same-tick in-place corruption during stream teardown can never slip through.
        if account is None:
            _check_stream_current(resolved_account, None)
        _sync_stream_stats()
        return ResponsesResult(
            model=result.model,
            output_text=result.output_text,
            elapsed_ms=result.elapsed_ms,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            reasoning_effort=resolved_effort,
        )
    except Unavailable as exc:
        elapsed_s = _sync_stream_stats()
        if exc.retryable:
            _log_codex_diag(
                phase="responses" if response_connected else "responses_connect",
                kind=exc.error_kind or f"http_{exc.status}",
                exc=exc,
                elapsed_s=elapsed_s,
                stats=stream_stats,
            )
        if exc.status == 401 and account is None and not isinstance(exc, AuthorizationRequired):
            await asyncio.to_thread(_reject_local_grant, resolved_account)
        raise
    except WorkspaceError as error:
        _sync_stream_stats()
        if checking_dispatch:
            # The caller's guard rejected the request before transport.
            raise
        raise Unavailable(error.status, error.message) from None
    except httpx.ProxyError:
        _sync_stream_stats()
        raise Unavailable(502, PROXY_MESSAGE) from None
    except httpx.ReadTimeout as error:
        elapsed_s = _sync_stream_stats()
        req_s = max(1, int(round(effective_request)))
        shown_elapsed = max(1, int(round(elapsed_s)))
        _LOGGER.warning(
            "Codex SIWC read timeout: elapsed_s=%.2f request_timeout=%.1f overall_timeout=%.1f "
            "sse_events=%d sse_bytes=%d thinking_chars=%d text_chars=%d last_event=%s",
            elapsed_s,
            effective_request,
            effective_overall,
            int(stream_stats["sse_events"]),
            int(stream_stats["sse_bytes"]),
            int(stream_stats["thinking_chars"]),
            int(stream_stats["text_chars"]),
            str(stream_stats["last_event_type"] or "none"),
        )
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="read_timeout",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        raise Unavailable(
            504,
            f"订阅服务连续 {req_s} 秒无新响应（已等待 {shown_elapsed} 秒），请检查网络或重试。",
            retryable=True,
            error_kind="read_timeout",
        ) from error
    except httpx.TimeoutException as error:
        elapsed_s = _sync_stream_stats()
        shown_elapsed = max(1, int(round(elapsed_s)))
        timeout_kind = (
            "connect_timeout"
            if isinstance(error, httpx.ConnectTimeout)
            else "transport_timeout"
        )
        _LOGGER.warning(
            "Codex SIWC transport timeout (%s): elapsed_s=%.2f request_timeout=%.1f overall_timeout=%.1f",
            type(error).__name__,
            elapsed_s,
            effective_request,
            effective_overall,
        )
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind=timeout_kind,
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        raise Unavailable(
            504,
            f"连接订阅服务超时（已等待 {shown_elapsed} 秒），请检查网络或重试。",
            retryable=isinstance(
                error, (httpx.ConnectTimeout, httpx.PoolTimeout, httpx.WriteTimeout)
            ),
            error_kind=timeout_kind,
        ) from error
    except TimeoutError as error:
        elapsed_s = _sync_stream_stats()
        shown_elapsed = max(1, int(round(elapsed_s)))
        overall_s = max(1, int(round(effective_overall)))
        thinking_chars = int(stream_stats["thinking_chars"])
        text_chars = int(stream_stats["text_chars"])
        sse_events = int(stream_stats["sse_events"])
        _LOGGER.warning(
            "Codex SIWC overall timeout: elapsed_s=%.2f overall_timeout=%.1f request_timeout=%.1f "
            "sse_events=%d sse_bytes=%d thinking_chars=%d text_chars=%d last_event=%s",
            elapsed_s,
            effective_overall,
            effective_request,
            sse_events,
            int(stream_stats["sse_bytes"]),
            thinking_chars,
            text_chars,
            str(stream_stats["last_event_type"] or "none"),
        )
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="overall_timeout",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        if text_chars > 0:
            phase_hint = f"正在输出正文，已接收 {text_chars:,} 字"
        elif thinking_chars > 0:
            phase_hint = f"处于深度思考阶段，已思考 {thinking_chars:,} 字"
        elif sse_events > 0 or response_connected:
            phase_hint = "已持续流式连接并等待模型完成"
        else:
            phase_hint = "等待订阅服务响应"
        raise Unavailable(
            504,
            f"订阅任务已运行 {shown_elapsed} 秒（达到 {overall_s} 秒总时长上限，{phase_hint}）仍未完成，建议调低思考档位、精简单次任务范围或重试。",
            retryable=False,
            error_kind="overall_timeout",
        ) from error
    except httpx.ConnectError as error:
        elapsed_s = _sync_stream_stats()
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="connect_error",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        raise Unavailable(
            502,
            "连接订阅服务失败（请检查网络或代理设置），请重试。",
            retryable=True,
            error_kind="connect_error",
        ) from error
    except (
        httpx.RemoteProtocolError,
        httpx.ReadError,
        httpx.WriteError,
        httpx.ProtocolError,
    ) as error:
        elapsed_s = _sync_stream_stats()
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="stream_disconnected",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        summary = _format_progress_summary(stream_stats)
        raise Unavailable(
            502,
            f"订阅服务流式连接中途断开{summary}，请重试。",
            retryable=True,
            error_kind="stream_disconnected",
        ) from error
    except (httpx.DecodingError, json.JSONDecodeError, UnicodeDecodeError) as error:
        elapsed_s = _sync_stream_stats()
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="decode_error",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        summary = _format_progress_summary(stream_stats)
        raise Unavailable(
            502,
            f"订阅服务返回数据帧解析异常{summary}，请重试。",
            retryable=True,
            error_kind="decode_error",
        ) from error
    except httpx.RequestError as error:
        elapsed_s = _sync_stream_stats()
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="request_error",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        summary = _format_progress_summary(stream_stats)
        raise Unavailable(
            502,
            f"订阅服务流式连接中途断开{summary}，请重试。",
            retryable=True,
            error_kind="request_error",
        ) from error
    except (KeyError, TypeError) as error:
        elapsed_s = _sync_stream_stats()
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="internal_data_error",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        raise Unavailable(
            502,
            "订阅服务响应数据结构异常。",
            retryable=False,
            error_kind="internal_data_error",
        ) from error
    except ValueError as error:
        elapsed_s = _sync_stream_stats()
        _log_codex_diag(
            phase="responses" if response_connected else "responses_connect",
            kind="value_error",
            exc=error,
            elapsed_s=elapsed_s,
            stats=stream_stats,
        )
        raise Unavailable(
            502,
            "订阅服务返回格式异常。",
            retryable=False,
            error_kind="value_error",
        ) from error


async def generate():
    result = await run_structured_response(
        input_items=[{"role": "user", "content": PROMPT}],
        instructions=(
            "Provide only the requested teaching explanation. Use the response schema."
        ),
        schema_name="study_example",
        json_schema=ProbeAnswer.model_json_schema(),
        disallowed_item_message="订阅回复包含样例范围之外的内容。",
    )
    try:
        message = ProbeAnswer.model_validate_json(result.output_text).message()
    except ValueError as error:
        raise ProtocolViolation(502, "模型回复未通过消息格式校验。") from error
    return SavedReply(
        provider="siwc_responses",
        model=result.model,
        elapsed_ms=result.elapsed_ms,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        message=message,
    )
