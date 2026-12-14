"""Direct public HTTPS connections for cloud egress and untrusted signed URLs."""

import asyncio
import ipaddress
import os
import socket

import httpx

from ..common import WorkspaceError


def public_egress_enabled() -> bool:
    return os.environ.get("EXAMNOTEBOOK_PUBLIC_EGRESS_ONLY") == "1"


def _public_ip(url: httpx.URL) -> str:
    if url.scheme != "https" or not url.host:
        raise WorkspaceError(422, "invalid_input", "云端连接仅允许公网 HTTPS 地址。")
    try:
        records = socket.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    except (OSError, ValueError):
        raise WorkspaceError(503, "provider_unavailable", "无法解析服务域名。") from None
    for address in addresses:
        ip = getattr(address, "ipv4_mapped", None) or address
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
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


class PublicSyncTransport(httpx.HTTPTransport):
    def __init__(self):
        # A connection authenticated under one hostname must never be reused for
        # a different hostname resolving to the same IP.
        super().__init__(limits=httpx.Limits(max_keepalive_connections=0))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return super().handle_request(_pin_request(request, _public_ip(request.url)))


class PublicAsyncTransport(httpx.AsyncHTTPTransport):
    def __init__(self):
        super().__init__(limits=httpx.Limits(max_keepalive_connections=0))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            address = await asyncio.wait_for(asyncio.to_thread(_public_ip, request.url), timeout=10)
        except TimeoutError:
            raise WorkspaceError(504, "turn_timeout", "解析服务域名超时。") from None
        return await super().handle_async_request(_pin_request(request, address))
