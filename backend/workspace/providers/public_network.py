"""Direct public HTTPS connections for cloud egress and untrusted signed URLs."""

import asyncio
import ipaddress
import os
import re
import socket
from urllib import request as system

import httpx

from ..common import WorkspaceError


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
