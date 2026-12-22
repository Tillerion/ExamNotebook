"""Manual release lookup. Never consume links supplied by the upstream."""
import asyncio
import json
import re

import httpx
from fastapi import APIRouter, HTTPException

from .workspace.common import WorkspaceError
from .workspace.providers import public_network

router = APIRouter()
URL = "https://api.github.com/repos/Tillerion/ExamNotebook/releases"
VERSION = re.compile(
    r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*))?"
    r"(?:\+[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)?", re.ASCII
)


def latest(rows):
    if not isinstance(rows, list):
        raise ValueError
    candidates = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("draft"):
            continue
        tag = row.get("tag_name")
        if not isinstance(tag, str) or len(tag) > 120 or not (m := VERSION.fullmatch(tag)):
            continue
        suffix = (m[4] or "").split(".")
        if any(x.isdigit() and len(x)>1 and x.startswith("0") for x in suffix):
            continue
        parts = [(0, int(x)) if x.isdigit() else (1, x) for x in suffix]
        key = (*map(int, m.groups()[:3]), not (m[4] or row.get("prerelease")), tuple(parts))
        candidates[key] = {
            "tag": tag,
            "name": row["name"][:120] if isinstance(row.get("name"), str) else tag,
            "body": row["body"][:550] if isinstance(row.get("body"), str) else "",
        }
    if not candidates:
        raise ValueError
    return candidates[max(candidates)]


@router.get("/api/v1/system/check-update")
async def check_update():
    try:
        async with asyncio.timeout(7), httpx.AsyncClient(
            **public_network.service_options(public_network.PublicAsyncTransport),
            timeout=5, follow_redirects=False,
        ) as client:
            async with client.stream("GET", URL) as response:
                if response.status_code in (403, 429):
                    raise HTTPException(429, "更新服务暂时限流")
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 4_000_000:
                        raise ValueError
                return latest(json.loads(data))
    except (TimeoutError, httpx.TimeoutException):
        raise HTTPException(504, "检查更新超时") from None
    except (WorkspaceError, httpx.HTTPError, ValueError, RecursionError):
        raise HTTPException(502, "无法读取版本信息") from None
