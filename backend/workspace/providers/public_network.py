"""Direct public HTTPS connections for cloud egress and untrusted signed URLs."""

import asyncio
import ipaddress
import os
import re
import socket
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any
from urllib import request as system

import httpx

from ..common import WorkspaceError

# Opt-in, request-local check for deferred model work. Never retain it on a shared transport.
model_dispatch_check: ContextVar[Callable[[], None] | None] = ContextVar("model_dispatch_check", default=None)


def check_model_dispatch() -> None:
    check = model_dispatch_check.get()
    if check is not None:
        check()


_TCP_KEEPALIVE_IDLE_MS = 30_000
_TCP_KEEPALIVE_INTERVAL_MS = 10_000
_TCP_KEEPALIVE_IDLE_SECONDS = 30
_TCP_KEEPALIVE_INTERVAL_SECONDS = 10
_TCP_KEEPALIVE_COUNT = 6


def _enable_tcp_keepalive(sock: Any) -> bool:
    """Best-effort TCP SO_KEEPALIVE setup to reduce proxy/NAT idle cuts on long streams."""
    if sock is None:
        return False
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except (OSError, AttributeError, ValueError):
        return False
    if hasattr(socket, "SIO_KEEPALIVE_VALS"):
        ioctl_target = sock if hasattr(sock, "ioctl") else getattr(sock, "_sock", None)
        if ioctl_target is not None and hasattr(ioctl_target, "ioctl"):
            try:
                ioctl_target.ioctl(
                    socket.SIO_KEEPALIVE_VALS,
                    (1, _TCP_KEEPALIVE_IDLE_MS, _TCP_KEEPALIVE_INTERVAL_MS),
                )
            except (OSError, AttributeError, ValueError):
                pass
    else:
        for opt_name, value in (
            ("TCP_KEEPIDLE", _TCP_KEEPALIVE_IDLE_SECONDS),
            ("TCP_KEEPALIVE", _TCP_KEEPALIVE_IDLE_SECONDS),
            ("TCP_KEEPINTVL", _TCP_KEEPALIVE_INTERVAL_SECONDS),
            ("TCP_KEEPCNT", _TCP_KEEPALIVE_COUNT),
        ):
            opt = getattr(socket, opt_name, None)
            if opt is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, opt, value)
                except (OSError, AttributeError, ValueError):
                    pass
    return True


class _KeepaliveAsyncNetworkBackend:
    """Thin httpcore AsyncNetworkBackend wrapper that enables TCP keepalive on new connections."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> Any:
        stream = await self._inner.connect_tcp(
            host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )
        try:
            sock = stream.get_extra_info("socket")
        except Exception:
            sock = None
        _enable_tcp_keepalive(sock)
        return stream

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Any = None,
    ) -> Any:
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def public_egress_enabled() -> bool:
    return (
        os.environ.get("EXAMNOTEBOOK_CLOUD") == "1"
        or os.environ.get("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY") == "1"
    )


def personal_service() -> bool:
    return (
        os.getenv("EXAMNOTEBOOK_CLOUD") == "1"
        and os.getenv("EXAM_CLOUD_PROFILE") == "personal"
    )


def proxy_enabled() -> bool:
    return personal_service() and os.getenv("EXAM_PERSONAL_ALLOW_SYSTEM_PROXY") == "1"


def system_proxy() -> str | None:
    # HTTPX doesn't discover proxies with an explicit transport. urllib uses
    # environment variables first, then WinINET settings on Windows.
    proxies = system.getproxies()
    proxy = proxies.get("https") or proxies.get("all")
    if proxy and not proxy.startswith(("http://", "https://")):
        raise WorkspaceError(503, "provider_unavailable", "系统代理协议不受支持。")
    return proxy or None


def service_options(transport):
    allow = proxy_enabled()
    return {"transport": transport(configured=True), "trust_env": allow}


def check_domain(url: httpx.URL) -> None:
    host = url.raw_host.decode("ascii").lower().rstrip(".")
    if (
        url.scheme != "https"
        or url.userinfo
        or not host
        or "." not in host
        or ":" in host
        or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
        or re.fullmatch(r"(?:0x[a-f0-9]+|\d+)(?:\.(?:0x[a-f0-9]+|\d+))*", host)
        or host.endswith(
            (".localhost", ".local", ".internal", ".home.arpa", ".ts.net", ".lan")
        )
        or host.split(".")[0] in ("localhost", "metadata", "instance-data")
        or host in {socket.gethostname().lower(), os.getenv("COMPUTERNAME", "").lower()}
    ):
        raise WorkspaceError(422, "invalid_input", "仅允许公网 HTTPS 服务域名。")


def _public_ip(url: httpx.URL, *, configured=False) -> str:
    if configured:
        check_domain(url)
    if url.scheme != "https" or not url.host:
        raise WorkspaceError(422, "invalid_input", "云端连接仅允许公网 HTTPS 地址。")
    try:
        records = socket.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    except (OSError, ValueError):
        raise WorkspaceError(
            503, "provider_unavailable", "无法解析服务域名。"
        ) from None
    for address in addresses:
        ip = getattr(address, "ipv4_mapped", None) or address
        if (
            configured
            and proxy_enabled()
            and address in ipaddress.ip_network("198.18.0.0/15")
        ):
            continue
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_link_local
            or ip.is_loopback
            or ip.is_unspecified
            or ip.is_private
            or (ip.version == 6 and (ip.is_site_local or ip.sixtofour or ip.teredo))
        ):
            raise WorkspaceError(422, "invalid_input", "服务域名必须仅解析到公网地址。")
    if not addresses:
        raise WorkspaceError(503, "provider_unavailable", "域名没有可用地址。")
    return str(addresses[0])


def _pin_request(request: httpx.Request, address: str) -> httpx.Request:
    # Preserve HTTP Host and TLS certificate validation for the original name.
    return httpx.Request(
        request.method,
        request.url.copy_with(host=address),
        headers=request.headers,
        stream=request.stream,
        extensions={**request.extensions, "sni_hostname": request.url.host},
    )


class _Policy:
    before_send = None

    def __init__(self, *, configured=False):
        self.configured = configured
        self.allow_proxy = configured and proxy_enabled()
        self.proxy = system_proxy() if self.allow_proxy else None
        super().__init__(
            limits=httpx.Limits(max_keepalive_connections=0),
            proxy=self.proxy,
            trust_env=self.allow_proxy,
        )

    def prepare(self, request):
        address = _public_ip(request.url, configured=self.configured)
        # For CONNECT, the trusted machine proxy resolves the original domain
        # (including Fake-IP/TUN). Direct TLS always pins the checked address.
        return request if self.proxy else _pin_request(request, address)


class PublicSyncTransport(_Policy, httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        prepared = self.prepare(request)
        if self.before_send:
            self.before_send()
        return super().handle_request(prepared)


class PublicAsyncTransport(_Policy, httpx.AsyncHTTPTransport):
    def __init__(self, *, configured=False):
        super().__init__(configured=configured)
        pool = getattr(self, "_pool", None)
        backend = getattr(pool, "_network_backend", None)
        if (
            pool is not None
            and backend is not None
            and not isinstance(backend, _KeepaliveAsyncNetworkBackend)
        ):
            pool._network_backend = _KeepaliveAsyncNetworkBackend(backend)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            prepared = await asyncio.wait_for(
                asyncio.to_thread(self.prepare, request), timeout=10
            )
        except TimeoutError:
            raise WorkspaceError(504, "turn_timeout", "解析服务域名超时。") from None
        if self.before_send:
            self.before_send()
        return await super().handle_async_request(prepared)
