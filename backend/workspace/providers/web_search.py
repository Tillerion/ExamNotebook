"""One workspace-wide search slot. Never expose its stored JSON via generic slots."""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ..common import WorkspaceError
from ..web_citations import MAX_SNIPPET, WebCitation, domain
from .crypto import decrypt_secret, encrypt_secret
from .public_network import PublicAsyncTransport, public_egress_enabled, service_options

MAX_BYTES = 512 * 1024
MAX_QUERY = 160


class SearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    preset: Literal["tavily", "brave", "searxng"]
    endpoint: str = Field(min_length=1, max_length=512)
    allow: list[str] = Field(default_factory=list, max_length=50)
    deny: list[str] = Field(default_factory=list, max_length=50)
    count: StrictInt = Field(default=5, ge=1, le=8)
    revision: str = Field(default="", max_length=36)


class SearchUpdate(SearchConfig):
    api_key: str | None = Field(default=None, max_length=4096, repr=False)


class SearchRuntime(SearchConfig):
    revision: str = Field(min_length=36, max_length=36)
    encrypted: str = Field(repr=False)

    def public(self) -> dict:
        return {**self.model_dump(exclude={"encrypted"}), "has_key": bool(self.encrypted)}

    def key(self) -> str:
        return decrypt_secret(self.encrypted) if self.encrypted else ""


def changed() -> WorkspaceError:
    return WorkspaceError(409, "web_search_changed", "联网配置或接收方已变更，请刷新设置并重新选择模型及联网方式。")


def load_search(conn: sqlite3.Connection) -> SearchRuntime | None:
    row = conn.execute("SELECT config_json FROM capability_slots WHERE slot='web_search'").fetchone()
    if row is None:
        return None
    try:
        raw = json.loads(row[0])
        if raw == {}:
            return None
        if not isinstance(raw, dict) or not isinstance(raw.get("revision"), str):
            raise ValueError
        return SearchRuntime.model_validate(raw)
    except (ValueError, TypeError):
        raise changed() from None


def check_endpoint(endpoint: str) -> str:
    from .registry import validate_base_url

    try:
        validate_base_url(endpoint, signed_url=public_egress_enabled())
        if "?" in endpoint or httpx.URL(endpoint).host != urlsplit(endpoint).hostname:
            raise ValueError
        return endpoint.strip()
    except (ValueError, httpx.InvalidURL, WorkspaceError):
        raise WorkspaceError(422, "invalid_input", "搜索端点无效。请填写完整地址，受控模式只允许公网 HTTPS。") from None


def configure(conn: sqlite3.Connection, payload: SearchUpdate) -> dict:
    old = load_search(conn)
    if payload.revision != (old.revision if old else ""):
        raise changed()
    from ...cloud import policy
    policy.search()
    policy.endpoint(payload.endpoint, web=True)
    endpoint = check_endpoint(payload.endpoint)
    key = (payload.api_key or "").strip()
    if key and (not key.isascii() or not key.isprintable() or key in endpoint):
        raise WorkspaceError(422, "invalid_input", "请检查搜索密钥，地址中不得含密钥。")
    encrypted = encrypt_secret(key) if key else ""
    if old and payload.api_key is None and (old.endpoint, old.preset) == (endpoint, payload.preset):
        encrypted = old.encrypted
    if not encrypted and payload.preset != "searxng":
        raise WorkspaceError(422, "invalid_input", "请填写搜索密钥，更换端点后需重新输入。")
    try:
        runtime = SearchRuntime(
            preset=payload.preset, endpoint=endpoint, count=payload.count,
            allow=[domain(d) for d in payload.allow], deny=[domain(d) for d in payload.deny],
            revision=str(uuid4()), encrypted=encrypted,
        )
    except ValueError:
        raise WorkspaceError(422, "invalid_input", "名单只接受域名，请去掉协议、路径和通配符。") from None
    conn.execute(
        "INSERT OR REPLACE INTO capability_slots(slot,provider_id,model_id,config_json,updated_at) "
        "VALUES ('web_search', NULL, '', ?, CURRENT_TIMESTAMP)", (runtime.model_dump_json(),),
    )
    return runtime.public()


def query_words(question: str) -> str:
    text = re.sub(
        r"(?is)\x60{3}.*?(?:\x60{3}|$)|https?://\S+|(?<!\S)\S+@\S+|"
        r"(?:api[_ -]?key|token|密码|密钥)\s*[:=：]?\s*\S+|sk-\S+",
        " ", question,
    )
    terms = re.findall(r"\w+(?:[.-]\w+)*", text)
    query = " ".join(dict.fromkeys(terms))[:MAX_QUERY].strip()
    if not query:
        raise WorkspaceError(422, "web_search_failed", "无法提取查询词，请修改问题或关闭联网。")
    return query


def _clean(value: str) -> str:
    return " ".join(re.sub(r"<[^<>]*>|[\x00-\x1f\u202a-\u202e\u2066-\u2069]", " ", value[:4096]).split())


def parse_results(config: SearchRuntime, data: dict, key: str) -> list[WebCitation]:
    rows = data["web"]["results"] if config.preset == "brave" else data["results"]
    if not isinstance(rows, list) or data.get("error") or data.get("errors"):
        raise ValueError
    return snapshots(rows, key, count=config.count, allow=config.allow, deny=config.deny)


def snapshots(rows: list, key: str, *, count: int = 8, allow=(), deny=()) -> list[WebCitation]:
    results: list[WebCitation] = []
    seen = set()
    for row in rows[:100]:
        try:
            url = row["url"]
            if not isinstance(url, str) or len(url) > 2048:
                continue
            host = domain(urlsplit(url).hostname or "")
            if url in seen or any(host == d or host.endswith("." + d) for d in deny):
                continue
            if allow and not any(host == d or host.endswith("." + d) for d in allow):
                continue
            item = WebCitation(
                citation_id=f"W{len(results)+1}", domain=host, url=url,
                title=_clean(row.get("title") or host)[:160],
                snippet=_clean(row.get("content") or row.get("description") or row.get("snippet") or "")[:MAX_SNIPPET],
            )
            if key and any(key in text for text in (item.url, item.title, item.snippet)):
                continue
            seen.add(url)
            results.append(item)
        except (AttributeError, KeyError, TypeError, ValueError, httpx.InvalidURL):
            continue
        if len(results) == count:
            break
    return results


async def search(config: SearchRuntime, question: str, *, probe: bool = False) -> list[WebCitation]:
    from ...cloud import policy
    policy.search()
    policy.endpoint(config.endpoint, web=True)
    query = query_words(question)
    endpoint = check_endpoint(config.endpoint)
    try:
        key = config.key()
        if not key and config.preset != "searxng":
            raise changed()
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if key:
            if config.preset == "brave":
                headers["X-Subscription-Token"] = key
            else:
                headers["Authorization"] = f"Bearer {key}"
        count = 1 if probe else config.count
        if config.preset == "tavily":
            method, params = "POST", {"json": {"query": query, "max_results": count}}
        elif config.preset == "brave":
            method, params = "GET", {"params": {"q": query, "count": count}}
        else:
            method, params = "GET", {"params": {"q": query, "format": "json"}}
        options = service_options(PublicAsyncTransport) if public_egress_enabled() else {"trust_env": False}
        async with asyncio.timeout(12), httpx.AsyncClient(
            timeout=10, follow_redirects=False, **options,
        ) as client:
            async with client.stream(method, endpoint, headers=headers, **params) as response:
                status = response.status_code
                if status != 200:
                    reason = ("拒绝重定向" if 300 <= status < 400 else
                              "鉴权失败，请检查密钥" if status in (401, 403) else
                              "请求过多，请稍后重试" if status == 429 else "服务暂不可用")
                    raise WorkspaceError(502, "web_search_failed", f"联网搜索失败：{reason}。")
                if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                    raise ValueError
                buf = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(buf) + len(chunk) > MAX_BYTES:
                        raise ValueError
                    buf.extend(chunk)
        results = parse_results(config, json.loads(buf.decode("utf8")), key)
        if not results and not probe:
            raise WorkspaceError(502, "web_search_failed", "没有符合条件的网页，请调整域名名单、问题或关闭联网。")
        return results
    except WorkspaceError:
        raise
    except (TimeoutError, httpx.TimeoutException):
        raise WorkspaceError(504, "web_search_failed", "联网搜索超时，请重试或关闭联网。") from None
    except Exception:
        raise WorkspaceError(502, "web_search_failed", "无法连接搜索服务或响应格式无效，请检查配置后重试。") from None
