"""One-shot, loopback-only order comparison of visible chapter excerpts."""
import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import time
from threading import Lock

import httpx
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ..common import WorkspaceError
from .book_service import BookChapterCompileRequest, _chapter_operation
from .preview_candidates import CandidateTrace


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection: BookChapterCompileRequest
    ticket: str | None = Field(default=None, min_length=32, max_length=64)
    confirmed: StrictBool = False
    expanded: StrictBool = False


# Process-local and short-lived. Never retain documents or provider credentials.
_pending: dict[str, tuple[float, bytes]] = {}
_lock = Lock()


def _recipient(request: Request):
    port = os.getenv("EXAMNOTEBOOK_PREVIEW_RERANK_PORT", "")
    model = os.getenv("EXAMNOTEBOOK_PREVIEW_RERANK_MODEL", "")
    if (os.getenv("EXAMNOTEBOOK_CLOUD") == "1" or not request.client
            or request.client.host not in ("127.0.0.1", "::1")
            or not re.fullmatch(r"[1-9][0-9]{3,4}", port) or not 1024 <= int(port) <= 65535
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,119}", model)):
        return None
    return {"url": f"http://127.0.0.1:{port}/v1/rerank", "model": model}


async def _rank(recipient, title, documents):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=4) as client:
        async with client.stream("POST", recipient["url"], headers={"Accept-Encoding": "identity"},
                                 json={"model": recipient["model"], "query": title,
                                       "documents": documents}) as response:
            if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError
            raw = bytearray()
            async for part in response.aiter_raw():
                if len(raw) + len(part) > 65536:
                    raise ValueError
                raw.extend(part)
    results = json.loads(raw)["results"]
    if not isinstance(results, list) or len(results) != len(documents):
        raise ValueError
    scores = {}
    for row in results:
        i, score = row["index"], row["relevance_score"]
        if (type(i) is not int or not 0 <= i < len(documents) or i in scores
                or type(score) not in (float, int) or not math.isfinite(score)):
            raise ValueError
        scores[i] = score
    return sorted(range(len(documents)), key=lambda i: -scores[i])


def preview_book_budget(store, notebook_id, book_id, selection):
    from .book_service import chapter_material_budget, get_book_detail, resolve_book_runtime_target

    with store.transaction(write=False) as conn:
        book = get_book_detail(conn, notebook_id, book_id)
        target = resolve_book_runtime_target(conn, book.config, selection, prefer_fast=False)
        _, _, allowance = chapter_material_budget(book, target)
        return allowance


async def preview_chapter(request, store, notebook_id, book_id, chapter_id, payload: PreviewRequest):
    # The personal gateway itself connects over loopback. Never enter the local
    # ranking flow (including ticket lookup and expanded candidates) in cloud mode.
    if os.getenv("EXAMNOTEBOOK_CLOUD") == "1":
        if (os.getenv("EXAM_CLOUD_PROFILE") != "personal" or payload.ticket is not None
                or payload.confirmed or payload.expanded):
            raise WorkspaceError(403, "cloud_forbidden", "联网模式仅支持预览本章取材。")
        return await _chapter_operation(store, notebook_id, book_id, chapter_id, payload.selection, preview=True)

    invalid = WorkspaceError(409, "preview_changed", "确认已失效，请重新预览并核对资料及接收方。")
    recipient = _recipient(request)
    if payload.ticket is not None:
        with _lock:
            saved = _pending.pop(payload.ticket, None)
        if not saved or not recipient or saved[0] <= time.monotonic():
            raise invalid
    elif payload.confirmed:
        raise invalid

    trace = CandidateTrace(payload.expanded) if recipient else None
    snapshot = await _chapter_operation(store, notebook_id, book_id, chapter_id, payload.selection,
                                        preview=True, preview_trace=trace)
    if recipient and len(snapshot["sources"]) > 80:
        if payload.ticket:
            raise invalid
        return dict(snapshot, warning="已选段超过 80 条，仅显示基线。")
    if recipient:
        snapshot["can_expand"] = True
    if trace and payload.expanded:
        warning = trace.prepare(snapshot, payload.selection.source_ids is not None)
        if warning:
            if payload.ticket:
                raise invalid
            return dict(snapshot, warning=warning)
    documents = [item["excerpt"] for item in snapshot["sources"] + snapshot.get("extra", [])]
    if not recipient or len(documents) < 2:
        if payload.ticket:
            raise invalid
        return snapshot

    binding = [id(store), notebook_id, book_id, chapter_id, payload.selection.model_dump(mode="json"),
               snapshot, recipient, payload.expanded, trace.signature if trace else None]
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).digest()
    if not payload.ticket:
        ticket = secrets.token_urlsafe(32)
        with _lock:
            while len(_pending) >= 128:
                del _pending[next(iter(_pending))]
            _pending[ticket] = (time.monotonic() + 180, digest)
        return dict(snapshot, recipient=recipient, ticket=ticket)

    if saved[1] != digest or saved[0] <= time.monotonic() or recipient != _recipient(request):
        raise invalid
    if not payload.confirmed:
        return dict(snapshot, cancelled=True)
    try:
        order = await asyncio.wait_for(_rank(recipient, snapshot["title"], documents), timeout=5)
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return dict(snapshot, warning="本机重排失败或返回异常，已保留原顺序。")
    if trace and payload.expanded:
        return dict(snapshot, comparison=trace.compare(order))
    return dict(snapshot, order=order)
