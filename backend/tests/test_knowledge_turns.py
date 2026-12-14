import asyncio
import json
import socket
import sqlite3
import sys
import threading
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.workspace import WorkspaceError, WorkspaceManager, register_workspace_errors, utc_now
from backend.workspace.conversations import append_message, router as conversations_router
from backend.workspace.knowledge.contracts import (
    INDEX_VERSION,
    AnswerContentV2,
    AnswerDraft,
    AnswerPart,
    CitationSnapshot,
    PdfLocator,
    ProviderEvidence,
    RankedChunk,
    StoredChunk,
    TextLocator,
)
from backend.workspace.knowledge.turn_routes import router as turn_router
from backend.workspace.knowledge.turns import TurnCancelledError, TurnService
from backend.workspace.notebooks import router as notebooks_router

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}

ANSWER_TURNS_DDL = """
CREATE TABLE IF NOT EXISTS answer_turns (
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    user_message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    assistant_message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    PRIMARY KEY (conversation_id, run_id)
)
"""


def _install_answer_turns_table(manager: WorkspaceManager) -> None:
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(ANSWER_TURNS_DDL)


def _seed_source(
    manager: WorkspaceManager,
    notebook_id: str,
    *,
    filename: str = "notes.pdf",
    kind: str = "pdf",
    index_status: str = "ready",
    version: int = 1,
) -> str:
    src_id = str(uuid.uuid4())
    now = utc_now()
    with manager.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO sources "
                "(id, notebook_id, filename, storage_key, mime, size, sha256, "
                "created_at, version, index_status, kind) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    src_id,
                    notebook_id,
                    filename,
                    f"{notebook_id}/{src_id}.pdf",
                    "application/pdf" if kind == "pdf" else "text/plain",
                    128,
                    uuid.uuid4().hex + uuid.uuid4().hex,
                    now,
                    version,
                    index_status,
                    kind,
                ),
            )
    return src_id


def _make_chunk(
    notebook_id: str,
    source_id: str,
    *,
    ordinal: int = 1,
    text: str = "均衡价格满足需求量等于供给量。",
    filename: str = "market.pdf",
    page: int | None = 2,
    line_range: tuple[int, int] | None = None,
    source_version: int = 1,
) -> StoredChunk:
    locator = (
        TextLocator(kind="text", line_start=line_range[0], line_end=line_range[1])
        if line_range is not None
        else PdfLocator(kind="pdf", page=page or 1)
    )
    return StoredChunk(
        id=str(uuid.uuid4()),
        notebook_id=notebook_id,
        source_id=source_id,
        source_version=source_version,
        index_version=INDEX_VERSION,
        ordinal=ordinal,
        locator=locator,
        text=text,
        filename=filename,
    )


def _default_validate_answer(
    draft: AnswerDraft,
    mode: str,
    provider: str,
    citations_by_id: dict[str, CitationSnapshot],
) -> AnswerContentV2:
    used_citations: list[CitationSnapshot] = []
    seen: set[str] = set()
    for part in draft.parts:
        if part.origin == "course":
            if not part.citation_ids:
                raise WorkspaceError(502, "invalid_provider_answer", "缺少引用。")
            for cid in part.citation_ids:
                if cid not in citations_by_id:
                    raise WorkspaceError(502, "invalid_provider_answer", "越权引用。")
                if cid not in seen:
                    seen.add(cid)
                    used_citations.append(citations_by_id[cid])
        elif part.citation_ids:
            raise WorkspaceError(502, "invalid_provider_answer", "非资料段禁止引用。")

    return AnswerContentV2(
        schema_version=2,
        mode=mode,  # type: ignore[arg-type]
        provider=provider,  # type: ignore[arg-type]
        parts=draft.parts,
        citations=used_citations,
    )


async def _default_generate_answer(
    question: str, mode: str, evidence: list[ProviderEvidence]
) -> AnswerDraft:
    if mode == "free":
        return AnswerDraft(
            parts=[AnswerPart(origin="demo", markdown=f"自由演示：{question}", citation_ids=[])]
        )
    if mode == "mixed":
        if evidence:
            return AnswerDraft(
                parts=[
                    AnswerPart(
                        origin="course",
                        markdown=f"依据资料：{evidence[0].text}",
                        citation_ids=[evidence[0].citation_id],
                    ),
                    AnswerPart(origin="demo", markdown="补充说明：离线混合示例。", citation_ids=[]),
                ]
            )
        return AnswerDraft(
            parts=[AnswerPart(origin="demo", markdown="混合离线示例（无命中资料）。", citation_ids=[])]
        )
    if not evidence:
        return AnswerDraft(
            parts=[
                AnswerPart(
                    origin="insufficient",
                    markdown="当前所选资料中没有找到足够依据。",
                    citation_ids=[],
                )
            ]
        )
    return AnswerDraft(
        parts=[
            AnswerPart(
                origin="course",
                markdown=f"回答：{evidence[0].text}",
                citation_ids=[evidence[0].citation_id],
            )
        ]
    )


def _default_retrieve(
    question: str,
    chunks: list[StoredChunk],
    *,
    min_score: float = 0.12,
    check_cancelled=None,
) -> list[RankedChunk]:
    if check_cancelled is not None:
        check_cancelled()
    if "无证据" in question or not chunks:
        return []
    q_chars = set(question)
    scored: list[tuple[float, StoredChunk]] = []
    for chunk in chunks:
        overlap = len(q_chars & set(chunk.text))
        score = overlap / max(len(q_chars), 1)
        if score >= min_score:
            scored.append((score, chunk))
    scored.sort(key=lambda item: (-item[0], item[1].source_id, item[1].ordinal))
    return [RankedChunk(chunk=chunk, score=score) for score, chunk in scored[:5]]


def _build_app(
    manager: WorkspaceManager,
    *,
    chunks_by_source: dict[str, list[StoredChunk]] | None = None,
    load_current_chunks=None,
    retrieve=None,
    generate_answer=None,
    validate_answer=None,
    **service_kwargs: Any,
) -> FastAPI:
    chunk_map = chunks_by_source if chunks_by_source is not None else {}

    def default_loader(_conn: sqlite3.Connection, _nb_id: str, selected_source_ids: list[str]):
        loaded: list[StoredChunk] = []
        for sid in selected_source_ids:
            loaded.extend(chunk_map.get(sid, []))
        return loaded

    app = FastAPI()
    app.state.workspace = manager
    app.state.turn_service = TurnService(
        manager,
        load_current_chunks=load_current_chunks or default_loader,
        retrieve=retrieve or _default_retrieve,
        generate_answer=generate_answer or _default_generate_answer,
        validate_answer=validate_answer or _default_validate_answer,
        **service_kwargs,
    )
    register_workspace_errors(app)
    app.include_router(notebooks_router, prefix="/api/v1")
    app.include_router(conversations_router, prefix="/api/v1")
    app.include_router(turn_router, prefix="/api/v1")
    return app


def _parse_sse_frames(body: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    normalized = body.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        if not block.strip():
            continue
        event_name = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        assert event_name is not None
        frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


def _create_notebook_and_conv(client: TestClient, title: str = "经济学") -> tuple[str, str]:
    nb = client.post(
        "/api/v1/notebooks", json={"title": title}, headers=WRITE_HEADERS
    )
    assert nb.status_code == 201
    nb_id = nb.json()["id"]
    conv = client.post(
        f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
    )
    assert conv.status_code == 201
    return nb_id, conv.json()["id"]


@pytest.fixture(autouse=True)
def _block_non_loopback_network(monkeypatch):
    connect = socket.socket.connect

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if host in ("127.0.0.1", "::1", None):
            return connect(sock, address)
        pytest.fail(f"Offline turn tests attempted external connection to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


def test_preflight_validation_and_ownership_before_streaming(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    _install_answer_turns_table(mgr)
    app = _build_app(mgr)
    client = TestClient(app, base_url="http://127.0.0.1")

    nb_a, conv_a = _create_notebook_and_conv(client, "Course A")
    nb_b, _conv_b = _create_notebook_and_conv(client, "Course B")

    src_ready = _seed_source(mgr, nb_a, filename="a.pdf", index_status="ready")
    src_unindexed = _seed_source(mgr, nb_a, filename="b.pdf", index_status="not_indexed")
    src_failed = _seed_source(mgr, nb_a, filename="c.pdf", index_status="failed")
    src_no_text = _seed_source(mgr, nb_a, filename="scan.pdf", index_status="no_text")
    src_image = _seed_source(mgr, nb_a, filename="img.png", kind="image", index_status="unsupported")
    src_other_course = _seed_source(mgr, nb_b, filename="other.pdf", index_status="ready")

    url = f"/api/v1/notebooks/{nb_a}/conversations/{conv_a}/turns"
    run_id = str(uuid.uuid4())

    # 1) Missing / bad write headers -> 403 JSON
    r_forbidden = client.post(
        url,
        json={
            "run_id": run_id,
            "question": "什么是需求曲线？",
            "mode": "free",
            "selected_source_ids": [],
        },
    )
    assert r_forbidden.status_code == 403
    assert r_forbidden.json()["detail"]["code"] == "forbidden"

    # 2) Invalid payloads (extra field / duplicate source / blank question) -> 422 invalid_input
    for bad_body in (
        {"run_id": run_id, "question": "   ", "mode": "free", "selected_source_ids": []},
        {"run_id": run_id, "question": "问题", "mode": "free", "selected_source_ids": [], "extra": 1},
        {"run_id": run_id, "question": "问题", "mode": "sources_only", "selected_source_ids": [src_ready, src_ready]},
    ):
        r_bad_shape = client.post(url, headers=WRITE_HEADERS, json=bad_body)
        assert r_bad_shape.status_code == 422
        assert r_bad_shape.json()["detail"]["code"] == "invalid_input"

    # 2b) Free mode with selected sources -> 422 invalid_input
    r_free_nonempty = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_id,
            "question": "什么是需求曲线？",
            "mode": "free",
            "selected_source_ids": [src_ready],
        },
    )
    assert r_free_nonempty.status_code == 422
    assert r_free_nonempty.json()["detail"]["code"] == "invalid_input"

    # 3) sources_only with empty sources -> 422 sources_required
    r_sources_req = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_id,
            "question": "什么是需求曲线？",
            "mode": "sources_only",
            "selected_source_ids": [],
        },
    )
    assert r_sources_req.status_code == 422
    assert r_sources_req.json()["detail"]["code"] == "sources_required"

    # 4) Cross-course conversation or source -> 404 not_found
    r_cross_conv = client.post(
        f"/api/v1/notebooks/{nb_b}/conversations/{conv_a}/turns",
        headers=WRITE_HEADERS,
        json={
            "run_id": run_id,
            "question": "什么是需求曲线？",
            "mode": "free",
            "selected_source_ids": [],
        },
    )
    assert r_cross_conv.status_code == 404
    assert r_cross_conv.json()["detail"]["code"] == "not_found"

    r_cross_src = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_id,
            "question": "什么是需求曲线？",
            "mode": "sources_only",
            "selected_source_ids": [src_other_course],
        },
    )
    assert r_cross_src.status_code == 404
    assert r_cross_src.json()["detail"]["code"] == "not_found"

    # 5) Unindexed, failed, no_text, or unsupported source -> 409 source_not_ready (NOT stored in terminal cache!)
    for bad_src in (src_unindexed, src_failed, src_no_text, src_image):
        r_not_ready = client.post(
            url,
            headers=WRITE_HEADERS,
            json={
                "run_id": run_id,
                "question": "什么是需求曲线？",
                "mode": "sources_only",
                "selected_source_ids": [bad_src],
            },
        )
        assert r_not_ready.status_code == 409
        assert r_not_ready.json()["detail"]["code"] == "source_not_ready"

    # 6) Archived notebook -> 404 not_found
    assert (
        client.patch(
            f"/api/v1/notebooks/{nb_a}",
            headers=WRITE_HEADERS,
            json={"archived": True},
        ).status_code
        == 200
    )
    r_archived = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_id,
            "question": "什么是需求曲线？",
            "mode": "free",
            "selected_source_ids": [],
        },
    )
    assert r_archived.status_code == 404
    assert r_archived.json()["detail"]["code"] == "not_found"

    assert (
        client.patch(
            f"/api/v1/notebooks/{nb_a}",
            headers=WRITE_HEADERS,
            json={"archived": False},
        ).status_code
        == 200
    )

    # Same run_id can still succeed after earlier pre-flight errors!
    r_ok = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_id,
            "question": "什么是需求曲线？",
            "mode": "free",
            "selected_source_ids": [],
        },
    )
    assert r_ok.status_code == 200
    frames = _parse_sse_frames(r_ok.text)
    assert [name for name, _ in frames] == ["status", "status", "completed"]


def test_modes_sse_stages_citations_idempotency_and_phase1_history_compat(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    _install_answer_turns_table(mgr)

    chunks_map: dict[str, list[StoredChunk]] = {}
    retrieve_calls = 0
    provider_calls: list[tuple[str, str, list[ProviderEvidence]]] = []

    def tracking_retrieve(question, chunks, *, min_score=0.12, check_cancelled=None):
        nonlocal retrieve_calls
        retrieve_calls += 1
        return _default_retrieve(
            question, chunks, min_score=min_score, check_cancelled=check_cancelled
        )

    async def tracking_provider(question: str, mode: str, evidence: list[ProviderEvidence]):
        provider_calls.append((question, mode, evidence))
        return await _default_generate_answer(question, mode, evidence)

    app = _build_app(
        mgr,
        chunks_by_source=chunks_map,
        retrieve=tracking_retrieve,
        generate_answer=tracking_provider,
    )
    client = TestClient(app, base_url="http://127.0.0.1")
    nb_id, conv_id = _create_notebook_and_conv(client)

    # Seed Phase 1 legacy {text} messages first.
    with mgr.lease() as store:
        append_message(store, nb_id, conv_id, "user", "Phase 1 旧提问")
        append_message(store, nb_id, conv_id, "assistant", "Phase 1 旧回答")

    src1 = _seed_source(mgr, nb_id, filename="市场均衡.pdf", kind="pdf", index_status="ready")
    src2 = _seed_source(mgr, nb_id, filename="经济术语.txt", kind="text", index_status="ready")
    chunks_map[src1] = [_make_chunk(nb_id, src1, filename="市场均衡.pdf", page=2, text="均衡价格在供需交叉点。")]
    chunks_map[src2] = [
        _make_chunk(
            nb_id,
            src2,
            filename="经济术语.txt",
            line_range=(3, 4),
            text="价格上限是法定最高价格。",
        )
    ]

    url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

    # 1) sources_only with evidence
    run1 = str(uuid.uuid4())
    res1 = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run1,
            "question": "  怎么算均衡价格？  ",
            "mode": "sources_only",
            "selected_source_ids": [src2, src1],
        },
    )
    assert res1.status_code == 200
    assert res1.headers["content-type"].startswith("text/event-stream")
    frames1 = _parse_sse_frames(res1.text)
    assert [(ev, d.get("stage")) for ev, d in frames1] == [
        ("status", "retrieving"),
        ("status", "answering"),
        ("status", "saving"),
        ("completed", None),
    ]
    completed1 = frames1[-1][1]
    assert completed1["run_id"] == run1
    user_msg, asst_msg = completed1["messages"]
    assert user_msg["position"] == 3
    assert user_msg["content_json"] == {"text": "怎么算均衡价格？"}
    assert asst_msg["position"] == 4
    assert asst_msg["content_json"]["schema_version"] == 2
    assert asst_msg["content_json"]["provider"] == "offline"
    assert len(asst_msg["content_json"]["citations"]) == 1
    assert asst_msg["content_json"]["citations"][0]["filename"] == "市场均衡.pdf"
    assert asst_msg["content_json"]["citations"][0]["locator"] == {"kind": "pdf", "page": 2}
    # Provider saw only citation_id + text, never filenames or course names.
    assert len(provider_calls) == 1
    assert [ev.citation_id for ev in provider_calls[0][2]] == ["S1", "S2"]

    # 2) Replay committed run1 with reordered source IDs and whitespace, even after src1 turns not_ready!
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET index_status = 'failed' WHERE id = ?", (src1,))

    replay1 = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run1,
            "question": "怎么算均衡价格？",
            "mode": "sources_only",
            "selected_source_ids": [src1, src2],
        },
    )
    assert replay1.status_code == 200
    replay_frames = _parse_sse_frames(replay1.text)
    assert replay_frames == [("completed", completed1)]
    assert retrieve_calls == 1
    assert len(provider_calls) == 1

    # Conflicting payload for committed run1 -> 409 run_conflict (checked before source_not_ready!)
    conflict1 = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run1,
            "question": "另一个问题？",
            "mode": "sources_only",
            "selected_source_ids": [src1, src2],
        },
    )
    assert conflict1.status_code == 409
    assert conflict1.json()["detail"]["code"] == "run_conflict"

    # Cross-restart idempotent replay with brand-new TurnService instance.
    reopened_app = _build_app(mgr, chunks_by_source=chunks_map)
    reopened_client = TestClient(reopened_app, base_url="http://127.0.0.1")
    replay_after_restart = reopened_client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run1,
            "question": "怎么算均衡价格？",
            "mode": "sources_only",
            "selected_source_ids": [src1, src2],
        },
    )
    assert replay_after_restart.status_code == 200
    assert _parse_sse_frames(replay_after_restart.text) == [("completed", completed1)]

    # Restore src1 to ready for remaining cases.
    with mgr.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET index_status = 'ready' WHERE id = ?", (src1,))

    # 3) sources_only with zero retrieval hits -> skips answering & Provider!
    run_no_hit = str(uuid.uuid4())
    res_no_hit = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_no_hit,
            "question": "这是无证据问题",
            "mode": "sources_only",
            "selected_source_ids": [src2],
        },
    )
    assert res_no_hit.status_code == 200
    frames_no_hit = _parse_sse_frames(res_no_hit.text)
    assert [(ev, d.get("stage")) for ev, d in frames_no_hit] == [
        ("status", "retrieving"),
        ("status", "saving"),
        ("completed", None),
    ]
    assert len(provider_calls) == 1  # Provider was NOT called!
    no_hit_asst = frames_no_hit[-1][1]["messages"][1]
    assert no_hit_asst["content_json"]["parts"] == [
        {
            "origin": "insufficient",
            "markdown": "当前所选资料中没有找到足够依据。",
            "citation_ids": [],
        }
    ]
    assert no_hit_asst["content_json"]["citations"] == []

    # 4) mixed with empty selection -> skips retrieving, runs answering
    run_mixed_empty = str(uuid.uuid4())
    res_mixed_empty = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_mixed_empty,
            "question": "混合空选择",
            "mode": "mixed",
            "selected_source_ids": [],
        },
    )
    assert res_mixed_empty.status_code == 200
    assert [(ev, d.get("stage")) for ev, d in _parse_sse_frames(res_mixed_empty.text)] == [
        ("status", "answering"),
        ("status", "saving"),
        ("completed", None),
    ]

    # 5) mixed with selected source and hits
    run_mixed = str(uuid.uuid4())
    res_mixed = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_mixed,
            "question": "价格上限怎么定义？",
            "mode": "mixed",
            "selected_source_ids": [src2],
        },
    )
    assert res_mixed.status_code == 200
    mixed_asst = _parse_sse_frames(res_mixed.text)[-1][1]["messages"][1]
    assert [p["origin"] for p in mixed_asst["content_json"]["parts"]] == ["course", "demo"]
    assert mixed_asst["content_json"]["citations"][0]["locator"] == {
        "kind": "text",
        "line_start": 3,
        "line_end": 4,
    }

    # 6) History GET returns both Phase 1 {text} and Phase 2 v2 messages in exact position order.
    history = reopened_client.get(
        f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages"
    )
    assert history.status_code == 200
    items = history.json()
    assert [item["position"] for item in items] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert items[0]["content_json"] == {"text": "Phase 1 旧提问"}
    assert items[1]["content_json"] == {"text": "Phase 1 旧回答"}
    assert items[2]["content_json"] == {"text": "怎么算均衡价格？"}
    assert items[3]["content_json"]["schema_version"] == 2
    assert items[5]["content_json"]["parts"][0]["origin"] == "insufficient"
    assert items[9]["content_json"]["parts"][0]["origin"] == "course"


def test_history_get_rejects_corrupt_v2_messages(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    _install_answer_turns_table(mgr)
    app = _build_app(mgr)
    client = TestClient(app, base_url="http://127.0.0.1")
    nb_id, conv_id = _create_notebook_and_conv(client)

    bad_payloads = [
        ("user", {"schema_version": 2, "mode": "free", "provider": "offline", "parts": [{"origin": "demo", "markdown": "hi", "citation_ids": []}], "citations": []}),
        ("assistant", {"schema_version": 3, "text": "bad"}),
        ("assistant", {"schema_version": 2, "mode": "sources_only", "provider": "offline", "parts": [{"origin": "course", "markdown": "missing cite", "citation_ids": []}], "citations": []}),
        ("assistant", {"schema_version": 2, "mode": "sources_only", "provider": "offline", "parts": [{"origin": "course", "markdown": "unknown", "citation_ids": ["S9"]}], "citations": []}),
        ("assistant", {"schema_version": 2, "mode": "mixed", "provider": "offline", "parts": [{"origin": "demo", "markdown": "first", "citation_ids": []}, {"origin": "course", "markdown": "second", "citation_ids": ["S1"]}], "citations": [{"citation_id": "S1", "source_id": str(uuid.uuid4()), "source_version": 1, "index_version": 1, "filename": "a.pdf", "locator": {"kind": "pdf", "page": 1}, "excerpt": "x", "origin": "course"}]}),
    ]

    for idx, (role, bad_obj) in enumerate(bad_payloads, start=1):
        with mgr.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
                conn.execute(
                    "INSERT INTO messages (id, conversation_id, position, role, content_json, created_at, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'complete')",
                    (str(uuid.uuid4()), conv_id, idx, role, json.dumps(bad_obj), utc_now()),
                )
        res = client.get(f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages")
        assert res.status_code == 500
        assert res.json()["detail"]["code"] == "corrupt_message"


def test_active_replay_ordering_and_short_terminal_retention_ttl_and_capacity(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        fake_now = [1000.0]
        provider_entered = asyncio.Event()
        release_provider = asyncio.Event()
        provider_calls = 0

        async def gated_provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            nonlocal provider_calls
            provider_calls += 1
            if "fail-now" in question:
                raise WorkspaceError(503, "provider_unavailable", "模型服务不可用。")
            provider_entered.set()
            await release_provider.wait()
            return AnswerDraft(
                parts=[AnswerPart(origin="demo", markdown="ok", citation_ids=[])]
            )

        app = _build_app(
            mgr,
            generate_answer=gated_provider,
            terminal_ttl_seconds=300.0,
            max_terminal_entries=3,
            monotonic=lambda: fake_now[0],
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_res = await client.post(
                "/api/v1/notebooks", json={"title": "Retention"}, headers=WRITE_HEADERS
            )
            nb_id = nb_res.json()["id"]
            conv_res = await client.post(
                f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
            )
            conv_id = conv_res.json()["id"]
            src_unready = _seed_source(mgr, nb_id, filename="unready.pdf", index_status="not_indexed")
            url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

            # 1) Active run checked BEFORE source readiness / concurrency!
            active_run = str(uuid.uuid4())
            active_payload = {
                "run_id": active_run,
                "question": "keep waiting",
                "mode": "free",
                "selected_source_ids": [],
            }
            active_task = asyncio.create_task(
                client.post(url, headers=WRITE_HEADERS, json=active_payload)
            )
            await asyncio.wait_for(provider_entered.wait(), timeout=2.0)

            same_payload_busy = await client.post(url, headers=WRITE_HEADERS, json=active_payload)
            assert same_payload_busy.status_code == 409
            assert same_payload_busy.json()["detail"]["code"] == "turn_busy"

            diff_payload_conflict = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": active_run,
                    "question": "different question",
                    "mode": "sources_only",
                    "selected_source_ids": [src_unready],
                },
            )
            assert diff_payload_conflict.status_code == 409
            assert diff_payload_conflict.json()["detail"]["code"] == "run_conflict"

            release_provider.set()
            assert (await asyncio.wait_for(active_task, timeout=2.0)).status_code == 200

            # 2) Failed run enters short terminal retention: replayable for 300s, max 3 entries.
            fail_runs = [str(uuid.uuid4()) for _ in range(4)]
            first_fail_payload = {
                "run_id": fail_runs[0],
                "question": "fail-now 0",
                "mode": "free",
                "selected_source_ids": [],
            }
            res_f0 = await client.post(url, headers=WRITE_HEADERS, json=first_fail_payload)
            assert res_f0.status_code == 200
            assert _parse_sse_frames(res_f0.text)[-1][0] == "error"
            calls_after_f0 = provider_calls

            # Same payload replays error without re-invoking provider.
            replay_f0 = await client.post(url, headers=WRITE_HEADERS, json=first_fail_payload)
            assert replay_f0.status_code == 200
            assert _parse_sse_frames(replay_f0.text) == [
                (
                    "error",
                    {
                        "run_id": fail_runs[0],
                        "code": "provider_unavailable",
                        "message": "模型服务不可用。",
                        "retryable": True,
                    },
                )
            ]
            assert provider_calls == calls_after_f0

            # Different payload on retained failed run -> 409 run_conflict.
            conflict_f0 = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": fail_runs[0],
                    "question": "changed question",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert conflict_f0.status_code == 409
            assert conflict_f0.json()["detail"]["code"] == "run_conflict"

            # Cancel on failed run -> 404 turn_not_found.
            cancel_f0 = await client.post(
                f"{url}/{fail_runs[0]}/cancel", headers=WRITE_HEADERS
            )
            assert cancel_f0.status_code == 404
            assert cancel_f0.json()["detail"]["code"] == "turn_not_found"

            # Fill capacity (max_terminal_entries=3): fail_runs[1,2,3] evicts fail_runs[0]!
            for idx in (1, 2, 3):
                r = await client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": fail_runs[idx],
                        "question": f"fail-now {idx}",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
                assert r.status_code == 200

            # Evicted fail_runs[0] can now be re-initiated!
            reinitiated = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": fail_runs[0],
                    "question": "now succeeds",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert reinitiated.status_code == 200
            assert _parse_sse_frames(reinitiated.text)[-1][0] == "completed"

            # Advance clock past 300s TTL -> fail_runs[3] expires and can be re-initiated!
            fake_now[0] += 301.0
            after_ttl = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": fail_runs[3],
                    "question": "after ttl succeeds",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert after_ttl.status_code == 200
            assert _parse_sse_frames(after_ttl.text)[-1][0] == "completed"

    asyncio.run(exercise())


def test_explicit_cancel_and_provider_cleanup_and_cancel_states(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        provider_started = asyncio.Event()
        provider_closed = asyncio.Event()

        async def slow_provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            provider_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                # Simulate async/sync cleanup before cancel finishes.
                await asyncio.sleep(0.02)
                provider_closed.set()
            raise AssertionError("unreachable")

        app = _build_app(mgr, generate_answer=slow_provider)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "Cancel"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv_id = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

            # Unknown run_id -> 404 turn_not_found
            missing_cancel = await client.post(
                f"{url}/{uuid.uuid4()}/cancel", headers=WRITE_HEADERS
            )
            assert missing_cancel.status_code == 404
            assert missing_cancel.json()["detail"]["code"] == "turn_not_found"

            run_id = str(uuid.uuid4())
            turn_task = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": run_id,
                        "question": "将会被取消",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            await asyncio.wait_for(provider_started.wait(), timeout=2.0)

            cancel_res = await client.post(
                f"{url}/{run_id}/cancel", headers=WRITE_HEADERS
            )
            assert cancel_res.status_code == 200
            assert cancel_res.json() == {"run_id": run_id, "state": "cancelled"}
            # Provider MUST be fully closed before cancel returns!
            assert provider_closed.is_set()

            stream_res = await asyncio.wait_for(turn_task, timeout=2.0)
            assert stream_res.status_code == 200
            frames = _parse_sse_frames(stream_res.text)
            assert frames == [
                ("status", {"run_id": run_id, "stage": "answering"}),
                ("cancelled", {"run_id": run_id}),
            ]

            # Nothing saved to history or answer_turns.
            msgs = (
                await client.get(
                    f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages"
                )
            ).json()
            assert msgs == []

            # Idempotent cancel and replay within retention window.
            cancel_again = await client.post(
                f"{url}/{run_id}/cancel", headers=WRITE_HEADERS
            )
            assert cancel_again.status_code == 200
            assert cancel_again.json() == {"run_id": run_id, "state": "cancelled"}

            replay_cancelled = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": run_id,
                    "question": "将会被取消",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert replay_cancelled.status_code == 200
            assert _parse_sse_frames(replay_cancelled.text) == [
                ("cancelled", {"run_id": run_id})
            ]

    asyncio.run(exercise())


def test_real_http_sse_disconnect_cancels_uncommitted_turn_and_frees_slot(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        provider_started = asyncio.Event()
        provider_closed = asyncio.Event()
        second_call = False

        async def provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            nonlocal second_call
            if not second_call:
                second_call = True
                provider_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await asyncio.sleep(0.02)
                    provider_closed.set()
            return AnswerDraft(
                parts=[AnswerPart(origin="demo", markdown="恢复后成功", citation_ids=[])]
            )

        app = _build_app(mgr, generate_answer=provider, max_concurrent_runs=1)

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        serve_task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            await asyncio.sleep(0.01)

        base_url = f"http://127.0.0.1:{port}"
        headers = {
            "Origin": base_url,
            "X-ExamNotebook-Action": "workspace",
        }
        try:
            async with httpx.AsyncClient(base_url=base_url) as client:
                nb_id = (
                    await client.post(
                        "/api/v1/notebooks", json={"title": "SSE Disconnect"}, headers=headers
                    )
                ).json()["id"]
                conv_id = (
                    await client.post(
                        f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=headers
                    )
                ).json()["id"]
                url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

                run1 = str(uuid.uuid4())
                async with client.stream(
                    "POST",
                    url,
                    headers=headers,
                    json={
                        "run_id": run1,
                        "question": "断流测试",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                ) as stream_resp:
                    assert stream_resp.status_code == 200
                    saw_answering = False
                    async for line in stream_resp.aiter_lines():
                        if '"answering"' in line:
                            saw_answering = True
                            break
                    assert saw_answering
                    await asyncio.wait_for(provider_started.wait(), timeout=2.0)
                # Exiting `async with client.stream(...)` closes the TCP socket mid-stream!

                await asyncio.wait_for(provider_closed.wait(), timeout=3.0)
                # Poll briefly until terminal state is visible on server.
                for _ in range(50):
                    c = await client.post(f"{url}/{run1}/cancel", headers=headers)
                    if c.status_code == 200:
                        assert c.json() == {"run_id": run1, "state": "cancelled"}
                        break
                    await asyncio.sleep(0.02)
                else:
                    pytest.fail("Disconnected run did not settle into cancelled state")

                # Slot is freed and history remains empty -> new run succeeds cleanly!
                run2 = str(uuid.uuid4())
                res2 = await client.post(
                    url,
                    headers=headers,
                    json={
                        "run_id": run2,
                        "question": "重新提问",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
                assert res2.status_code == 200
                assert _parse_sse_frames(res2.text)[-1][0] == "completed"
        finally:
            server.should_exit = True
            await asyncio.wait_for(serve_task, timeout=5.0)
            await app.state.turn_service.aclose()
            sock.close()

    asyncio.run(
        exercise(),
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None,
    )


def test_commit_versus_cancel_ordering_and_post_commit_cancel(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        app = _build_app(mgr)
        service: TurnService = app.state.turn_service

        entered_commit = threading.Event()
        allow_commit_finish = threading.Event()
        original_commit = service._commit_turn

        def blocking_commit(run, manager, validated):
            entered_commit.set()
            assert allow_commit_finish.wait(timeout=5.0)
            return original_commit(run, manager, validated)

        service._commit_turn = blocking_commit  # type: ignore[method-assign]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "CommitVsCancel"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv_id = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

            run_id = str(uuid.uuid4())
            turn_task = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": run_id,
                        "question": "提交互斥测试",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            while not entered_commit.is_set():
                await asyncio.sleep(0.01)

            # While _commit_turn is running in its worker thread, cancel returns 409 turn_committing!
            committing_cancel = await client.post(
                f"{url}/{run_id}/cancel", headers=WRITE_HEADERS
            )
            assert committing_cancel.status_code == 409
            assert committing_cancel.json()["detail"]["code"] == "turn_committing"

            # Disconnect signal during committing MUST NOT abort or mark cancelled!
            service.request_disconnect_cancel(nb_id, conv_id, run_id)

            # Same-payload reconnect while still committing returns 409 turn_busy.
            while_committing = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": run_id,
                    "question": "提交互斥测试",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert while_committing.status_code == 409
            assert while_committing.json()["detail"]["code"] == "turn_busy"

            allow_commit_finish.set()
            res = await asyncio.wait_for(turn_task, timeout=2.0)
            assert res.status_code == 200
            assert _parse_sse_frames(res.text)[-1][0] == "completed"

            # Cancel AFTER commit finished -> returns {"run_id": run_id, "state": "completed"}!
            post_commit_cancel = await client.post(
                f"{url}/{run_id}/cancel", headers=WRITE_HEADERS
            )
            assert post_commit_cancel.status_code == 200
            assert post_commit_cancel.json() == {"run_id": run_id, "state": "completed"}

            # Cancel invoked BEFORE commit authority is claimed wins and prevents commit!
            service._commit_turn = original_commit  # type: ignore[method-assign]
            provider_entered = asyncio.Event()
            release_provider = asyncio.Event()

            async def racing_provider(question, mode, evidence):
                provider_entered.set()
                await release_provider.wait()
                return AnswerDraft(
                    parts=[AnswerPart(origin="demo", markdown="should not save", citation_ids=[])]
                )

            service._generate_answer = racing_provider
            run2 = str(uuid.uuid4())
            t2 = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": run2,
                        "question": "取消胜出测试",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            await asyncio.wait_for(provider_entered.wait(), timeout=2.0)
            c2 = await client.post(f"{url}/{run2}/cancel", headers=WRITE_HEADERS)
            assert c2.status_code == 200
            assert c2.json() == {"run_id": run2, "state": "cancelled"}
            release_provider.set()
            r2 = await asyncio.wait_for(t2, timeout=2.0)
            assert _parse_sse_frames(r2.text)[-1][0] == "cancelled"

            # Only the first committed turn exists in history (2 messages total).
            msgs = (
                await client.get(
                    f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/messages"
                )
            ).json()
            assert len(msgs) == 2

    asyncio.run(exercise())


def test_bounded_concurrency_and_overall_timeout(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        gates: dict[str, asyncio.Event] = {}
        release_all = asyncio.Event()
        closed_on_timeout = asyncio.Event()

        async def provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            if question == "timeout-me":
                try:
                    await asyncio.Event().wait()
                finally:
                    closed_on_timeout.set()
            gates.setdefault(question, asyncio.Event()).set()
            await release_all.wait()
            return AnswerDraft(
                parts=[AnswerPart(origin="demo", markdown=question, citation_ids=[])]
            )

        app = _build_app(
            mgr,
            generate_answer=provider,
            max_concurrent_runs=2,
            turn_timeout_seconds=0.15,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "Concurrency"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            convs = [
                (
                    await client.post(
                        f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                    )
                ).json()["id"]
                for _ in range(3)
            ]

            # Launch 1st run in conv[0] and 2nd run in conv[1].
            gates["q1"] = asyncio.Event()
            gates["q2"] = asyncio.Event()
            t1 = asyncio.create_task(
                client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations/{convs[0]}/turns",
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": str(uuid.uuid4()),
                        "question": "q1",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            t2 = asyncio.create_task(
                client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations/{convs[1]}/turns",
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": str(uuid.uuid4()),
                        "question": "q2",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            await asyncio.wait_for(gates["q1"].wait(), timeout=2.0)
            await asyncio.wait_for(gates["q2"].wait(), timeout=2.0)

            # Same conversation rejected with 409 turn_busy.
            same_conv_busy = await client.post(
                f"/api/v1/notebooks/{nb_id}/conversations/{convs[0]}/turns",
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "q1b",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert same_conv_busy.status_code == 409
            assert same_conv_busy.json()["detail"]["code"] == "turn_busy"

            # Third conversation rejected at service limit (2) with 409 turn_busy.
            service_busy = await client.post(
                f"/api/v1/notebooks/{nb_id}/conversations/{convs[2]}/turns",
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "q3",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert service_busy.status_code == 409
            assert service_busy.json()["detail"]["code"] == "turn_busy"

            release_all.set()
            r1, r2 = await asyncio.gather(t1, t2)
            assert r1.status_code == 200 and r2.status_code == 200

            # Timeout run emits retryable turn_timeout, closes provider, and leaves DB clean.
            timeout_run = str(uuid.uuid4())
            r_to = await client.post(
                f"/api/v1/notebooks/{nb_id}/conversations/{convs[2]}/turns",
                headers=WRITE_HEADERS,
                json={
                    "run_id": timeout_run,
                    "question": "timeout-me",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert r_to.status_code == 200
            assert closed_on_timeout.is_set()
            frames_to = _parse_sse_frames(r_to.text)
            assert frames_to[-1][0] == "error"
            assert frames_to[-1][1]["code"] == "turn_timeout"
            assert frames_to[-1][1]["retryable"] is True
            msgs_c2 = (
                await client.get(
                    f"/api/v1/notebooks/{nb_id}/conversations/{convs[2]}/messages"
                )
            ).json()
            assert msgs_c2 == []

    asyncio.run(exercise())


def test_cooperative_cancellation_during_retrieval_worker_thread(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        retrieve_entered = threading.Event()
        retrieve_saw_cancel = threading.Event()
        retrieve_thread_ids: list[int] = []
        loop_thread_id = threading.get_ident()
        provider_called = False
        chunks_map: dict[str, list[StoredChunk]] = {}

        def cooperative_retrieve(question, chunks, *, min_score=0.12, check_cancelled=None):
            retrieve_thread_ids.append(threading.get_ident())
            retrieve_entered.set()
            for _ in range(200):
                if check_cancelled is not None:
                    check_cancelled()
                threading.Event().wait(0.01)
            return _default_retrieve(question, chunks, min_score=min_score)

        async def forbidden_provider(*_args):
            nonlocal provider_called
            provider_called = True
            raise AssertionError("Provider must not run after cancelled retrieval")

        # Wrap cooperative_retrieve to record TurnCancelledError.
        def wrapped_retrieve(question, chunks, *, min_score=0.12, check_cancelled=None):
            try:
                return cooperative_retrieve(
                    question, chunks, min_score=min_score, check_cancelled=check_cancelled
                )
            except TurnCancelledError:
                retrieve_saw_cancel.set()
                raise

        app = _build_app(
            mgr,
            chunks_by_source=chunks_map,
            retrieve=wrapped_retrieve,
            generate_answer=forbidden_provider,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "CoopCancel"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv_id = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            src_id = _seed_source(mgr, nb_id, filename="doc.pdf", index_status="ready")
            chunks_map[src_id] = [_make_chunk(nb_id, src_id, filename="doc.pdf")]
            url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

            run_id = str(uuid.uuid4())
            turn_task = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": run_id,
                        "question": "检索阶段取消",
                        "mode": "sources_only",
                        "selected_source_ids": [src_id],
                    },
                )
            )
            while not retrieve_entered.is_set():
                await asyncio.sleep(0.01)

            cancel_res = await client.post(
                f"{url}/{run_id}/cancel", headers=WRITE_HEADERS
            )
            assert cancel_res.status_code == 200
            assert cancel_res.json() == {"run_id": run_id, "state": "cancelled"}
            assert retrieve_saw_cancel.is_set()
            assert retrieve_thread_ids and retrieve_thread_ids[0] != loop_thread_id
            assert not provider_called

            res = await asyncio.wait_for(turn_task, timeout=2.0)
            assert _parse_sse_frames(res.text) == [
                ("status", {"run_id": run_id, "stage": "retrieving"}),
                ("cancelled", {"run_id": run_id}),
            ]

    asyncio.run(exercise())


def test_lease_released_during_retrieval_and_provider_and_no_write_to_old_root_after_migration(
    tmp_path,
):
    async def exercise():
        cfg = tmp_path / "cfg"
        old_root = tmp_path / "old_root"
        new_root = tmp_path / "new_root"
        mgr = WorkspaceManager(config_root=cfg, data_root=old_root)
        _install_answer_turns_table(mgr)

        chunks_map: dict[str, list[StoredChunk]] = {}
        retrieve_entered = threading.Event()
        retrieve_proceed = threading.Event()
        provider_entered = asyncio.Event()
        provider_proceed = asyncio.Event()

        def slow_retrieve(question, chunks, *, min_score=0.12, check_cancelled=None):
            retrieve_entered.set()
            assert retrieve_proceed.wait(timeout=5.0)
            return _default_retrieve(
                question, chunks, min_score=min_score, check_cancelled=check_cancelled
            )

        async def slow_provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            provider_entered.set()
            await provider_proceed.wait()
            return await _default_generate_answer(question, mode, evidence)

        app = _build_app(
            mgr,
            chunks_by_source=chunks_map,
            retrieve=slow_retrieve,
            generate_answer=slow_provider,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "Migration"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv_id = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            src_id = _seed_source(mgr, nb_id, filename="迁移测试.pdf", index_status="ready")
            chunks_map[src_id] = [
                _make_chunk(
                    nb_id,
                    src_id,
                    filename="迁移测试.pdf",
                    text="迁移不写入旧根的课程证据。",
                )
            ]
            url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

            run1 = str(uuid.uuid4())
            turn_task = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": run1,
                        "question": "迁移不写入旧根",
                        "mode": "sources_only",
                        "selected_source_ids": [src_id],
                    },
                )
            )
            while not retrieve_entered.is_set():
                await asyncio.sleep(0.01)

            # Retrieval holds NO workspace lease (active_leases == 0).
            assert mgr._active_leases == 0
            retrieve_proceed.set()

            await asyncio.wait_for(provider_entered.wait(), timeout=2.0)
            # Provider wait also holds NO workspace lease -> live migration succeeds immediately!
            assert mgr._active_leases == 0
            migrated_store = mgr.migrate(new_root, expected_current_path=old_root)
            assert migrated_store.root == new_root.resolve()

            provider_proceed.set()
            res = await asyncio.wait_for(turn_task, timeout=2.0)
            assert res.status_code == 200
            frames = _parse_sse_frames(res.text)
            assert frames[-1][0] == "error"
            assert frames[-1][1]["code"] == "workspace_changed"
            assert frames[-1][1]["retryable"] is True

            # Verify NEITHER old_root NOR new_root received uncommitted messages or answer_turns!
            for db_path in (old_root / "workspace.sqlite3", new_root / "workspace.sqlite3"):
                conn = sqlite3.connect(db_path)
                try:
                    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
                    assert conn.execute("SELECT COUNT(*) FROM answer_turns").fetchone()[0] == 0
                finally:
                    conn.close()

            # Retrying with a new run_id succeeds cleanly and writes ONLY to new_root!
            run2 = str(uuid.uuid4())
            res2 = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": run2,
                    "question": "迁移后新工作区重试",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert res2.status_code == 200
            assert _parse_sse_frames(res2.text)[-1][0] == "completed"

            old_conn = sqlite3.connect(old_root / "workspace.sqlite3")
            new_conn = sqlite3.connect(new_root / "workspace.sqlite3")
            try:
                assert old_conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
                assert old_conn.execute("SELECT COUNT(*) FROM answer_turns").fetchone()[0] == 0
                assert new_conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
                assert new_conn.execute("SELECT COUNT(*) FROM answer_turns").fetchone()[0] == 1
            finally:
                old_conn.close()
                new_conn.close()

    asyncio.run(exercise())


def test_retrieval_budget_provider_validation_errors_and_shutdown(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        # Case A: retrieval budget exceeded (> MAX_CANDIDATE_CHUNKS)
        from backend.workspace.knowledge.contracts import MAX_CANDIDATE_CHUNKS

        src_chunks: dict[str, list[StoredChunk]] = {}
        app_budget = _build_app(
            mgr,
            load_current_chunks=lambda _c, nb_id, sids: [
                _make_chunk(nb_id, sids[0], ordinal=i + 1)
                for i in range(MAX_CANDIDATE_CHUNKS + 1)
            ],
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_budget), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "Errors"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv_id = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            src_id = _seed_source(mgr, nb_id, filename="big.pdf", index_status="ready")
            url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

            res_budget = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "超预算",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert res_budget.status_code == 200
            err = _parse_sse_frames(res_budget.text)[-1]
            assert err[0] == "error"
            assert err[1]["code"] == "retrieval_budget_exceeded"
            assert err[1]["retryable"] is False

        # Case B: invalid provider answer (forged citation_id / tampered snapshot) -> invalid_provider_answer
        async def bad_provider(_q, _m, _ev):
            return AnswerDraft(
                parts=[AnswerPart(origin="course", markdown="bad", citation_ids=["S99"])]
            )

        app_bad_ans = _build_app(
            mgr,
            chunks_by_source=src_chunks,
            generate_answer=bad_provider,
        )
        src_chunks[src_id] = [
            _make_chunk(nb_id, src_id, filename="big.pdf", text="均衡价格满足需求量等于供给量。")
        ]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_bad_ans), base_url="http://127.0.0.1"
        ) as client:
            res_bad = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "怎么算均衡价格？",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert res_bad.status_code == 200
            err_bad = _parse_sse_frames(res_bad.text)[-1]
            assert err_bad[0] == "error"
            assert err_bad[1]["code"] == "invalid_provider_answer"
            assert err_bad[1]["retryable"] is False

        # Case B2: tampered CitationSnapshot returned by validate_answer is rejected
        def tampering_validator(draft, mode, provider, citations_by_id):
            validated = _default_validate_answer(draft, mode, provider, citations_by_id)
            tampered = validated.citations[0].model_copy(update={"excerpt": "被篡改的摘录"})
            return validated.model_copy(update={"citations": [tampered]})

        app_tamper = _build_app(
            mgr,
            chunks_by_source=src_chunks,
            validate_answer=tampering_validator,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_tamper), base_url="http://127.0.0.1"
        ) as client:
            res_tamper = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "怎么算均衡价格？",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert res_tamper.status_code == 200
            err_tamper = _parse_sse_frames(res_tamper.text)[-1]
            assert err_tamper[0] == "error"
            assert err_tamper[1]["code"] == "invalid_provider_answer"
            assert err_tamper[1]["retryable"] is False

        # Case C: shutdown stops remaining uncommitted runs cleanly.
        shutdown_started = asyncio.Event()
        shutdown_cleaned = asyncio.Event()

        async def wait_forever(_q, _m, _ev):
            shutdown_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                shutdown_cleaned.set()
            raise AssertionError("unreachable")

        app_shutdown = _build_app(mgr, generate_answer=wait_forever)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_shutdown), base_url="http://127.0.0.1"
        ) as client:
            t = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": str(uuid.uuid4()),
                        "question": "停机关闭",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            await asyncio.wait_for(shutdown_started.wait(), timeout=2.0)
            await app_shutdown.state.turn_service.aclose()
            assert shutdown_cleaned.is_set()
            r_shut = await asyncio.wait_for(t, timeout=2.0)
            assert _parse_sse_frames(r_shut.text)[-1][0] == "cancelled"
            r_after_close = await client.post(
                url,
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "关闭后请求",
                    "mode": "free",
                    "selected_source_ids": [],
                },
            )
            assert r_after_close.status_code == 503
            assert r_after_close.json()["detail"]["code"] == "service_unavailable"

    asyncio.run(exercise())


def test_source_version_mismatch_and_migration_in_progress_during_publish(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)
        chunks_map: dict[str, list[StoredChunk]] = {}
        provider_entered = asyncio.Event()
        provider_release = asyncio.Event()

        async def gated_provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            provider_entered.set()
            await provider_release.wait()
            return await _default_generate_answer(question, mode, evidence)

        app = _build_app(mgr, chunks_by_source=chunks_map, generate_answer=gated_provider)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "PublishGuards"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv_id = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            src_id = _seed_source(mgr, nb_id, filename="v1.pdf", index_status="ready", version=1)
            chunks_map[src_id] = [_make_chunk(nb_id, src_id, filename="v1.pdf", source_version=1)]
            url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

            # 1) Source version bumps while waiting on Provider -> publish refuses!
            t1 = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": str(uuid.uuid4()),
                        "question": "均衡价格",
                        "mode": "sources_only",
                        "selected_source_ids": [src_id],
                    },
                )
            )
            await asyncio.wait_for(provider_entered.wait(), timeout=2.0)
            with mgr.lease() as store:
                with store.transaction(write=True) as conn:
                    conn.execute("UPDATE sources SET version = 2 WHERE id = ?", (src_id,))
            provider_release.set()

            r1 = await asyncio.wait_for(t1, timeout=2.0)
            assert _parse_sse_frames(r1.text)[-1][1]["code"] == "source_not_ready"

            # 2) Active migration during publish -> retryable migration_in_progress!
            provider_entered.clear()
            provider_release.clear()
            t2 = asyncio.create_task(
                client.post(
                    url,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": str(uuid.uuid4()),
                        "question": "迁移中发布",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            await asyncio.wait_for(provider_entered.wait(), timeout=2.0)
            with mgr._cond:
                mgr._migrating = True
            provider_release.set()
            try:
                r2 = await asyncio.wait_for(t2, timeout=2.0)
            finally:
                with mgr._cond:
                    mgr._migrating = False
                    mgr._cond.notify_all()
            err2 = _parse_sse_frames(r2.text)[-1]
            assert err2[0] == "error"
            assert err2[1]["code"] == "migration_in_progress"
            assert err2[1]["retryable"] is True

    asyncio.run(exercise())


def test_default_128_terminal_retention_capacity_limit(tmp_path):
    mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
    _install_answer_turns_table(mgr)

    async def failing_provider(_q, _m, _ev):
        raise WorkspaceError(503, "provider_unavailable", "离线故障。")

    app = _build_app(mgr, generate_answer=failing_provider)
    client = TestClient(app, base_url="http://127.0.0.1")
    nb_id, conv_id = _create_notebook_and_conv(client)
    url = f"/api/v1/notebooks/{nb_id}/conversations/{conv_id}/turns"

    run_ids = [str(uuid.uuid4()) for _ in range(129)]
    for rid in run_ids:
        res = client.post(
            url,
            headers=WRITE_HEADERS,
            json={
                "run_id": rid,
                "question": "触发失败",
                "mode": "free",
                "selected_source_ids": [],
            },
        )
        assert res.status_code == 200
        assert _parse_sse_frames(res.text)[-1][0] == "error"

    # Latest 128 are still retained -> conflicting payload returns 409 run_conflict.
    conflict_latest = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_ids[1],
            "question": "新问题",
            "mode": "free",
            "selected_source_ids": [],
        },
    )
    assert conflict_latest.status_code == 409
    assert conflict_latest.json()["detail"]["code"] == "run_conflict"

    # Oldest (index 0) was evicted at 129th insertion -> can be re-initiated with new payload!
    app.state.turn_service._generate_answer = _default_generate_answer
    reinit_oldest = client.post(
        url,
        headers=WRITE_HEADERS,
        json={
            "run_id": run_ids[0],
            "question": "淘汰后重发",
            "mode": "free",
            "selected_source_ids": [],
        },
    )
    assert reinit_oldest.status_code == 200
    assert _parse_sse_frames(reinit_oldest.text)[-1][0] == "completed"


def test_load_current_chunks_ownership_and_readiness_preflight_vs_replay(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        loader_calls = 0
        loader_behavior: dict[str, Any] = {"mode": "ok", "chunks": []}

        def strict_loader(_conn: sqlite3.Connection, _nb_id: str, _sids: list[str]):
            nonlocal loader_calls
            loader_calls += 1
            mode = loader_behavior["mode"]
            if mode == "not_found":
                raise WorkspaceError(404, "not_found", "所选资料不存在或不属于当前课程。")
            if mode == "not_ready":
                raise WorkspaceError(409, "source_not_ready", "所选资料缺少当前版本索引块。")
            if mode == "budget":
                raise WorkspaceError(413, "retrieval_budget_exceeded", "候选块超出 6000 条限制。")
            return list(loader_behavior["chunks"])

        provider_entered = asyncio.Event()
        provider_release = asyncio.Event()

        async def gated_provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            provider_entered.set()
            await provider_release.wait()
            return await _default_generate_answer(question, mode, evidence)

        app = _build_app(
            mgr,
            load_current_chunks=strict_loader,
            generate_answer=gated_provider,
            max_concurrent_runs=1,
        )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "StrictLoader"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv1 = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv2 = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            src_id = _seed_source(mgr, nb_id, filename="strict.pdf", index_status="ready")
            chunk = _make_chunk(nb_id, src_id, filename="strict.pdf", text="均衡价格计算方法。")
            loader_behavior["chunks"] = [chunk]

            url1 = f"/api/v1/notebooks/{nb_id}/conversations/{conv1}/turns"
            url2 = f"/api/v1/notebooks/{nb_id}/conversations/{conv2}/turns"

            # 1) Commit a turn first so we can verify durable replay bypasses load_current_chunks.
            committed_run = str(uuid.uuid4())
            t_ok = asyncio.create_task(
                client.post(
                    url1,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": committed_run,
                        "question": "均衡价格",
                        "mode": "sources_only",
                        "selected_source_ids": [src_id],
                    },
                )
            )
            await asyncio.wait_for(provider_entered.wait(), timeout=2.0)
            provider_release.set()
            r_ok = await asyncio.wait_for(t_ok, timeout=2.0)
            assert r_ok.status_code == 200
            assert _parse_sse_frames(r_ok.text)[-1][0] == "completed"
            assert loader_calls == 1

            # Occupy the only service worker slot with a live run in conv2.
            provider_entered.clear()
            provider_release.clear()
            live_run = str(uuid.uuid4())
            t_live = asyncio.create_task(
                client.post(
                    url2,
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": live_run,
                        "question": "占用槽位",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            await asyncio.wait_for(provider_entered.wait(), timeout=2.0)

            # Even when load_current_chunks would now fail with 409 source_not_ready and slot is busy:
            # durable replay MUST resolve before readiness/slot checks without calling loader!
            loader_behavior["mode"] = "not_ready"
            calls_before_replay = loader_calls
            r_replay = await client.post(
                url1,
                headers=WRITE_HEADERS,
                json={
                    "run_id": committed_run,
                    "question": "均衡价格",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert r_replay.status_code == 200
            assert _parse_sse_frames(r_replay.text)[-1][0] == "completed"
            assert loader_calls == calls_before_replay

            # 2) Fresh turn while slot is busy STILL returns load_current_chunks 409 source_not_ready
            #    and 404 not_found as HTTP JSON BEFORE SSE starts (and before 409 turn_busy)!
            r_not_ready = await client.post(
                url1,
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "新鲜请求缺块",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert r_not_ready.status_code == 409
            assert r_not_ready.headers["content-type"].startswith("application/json")
            assert r_not_ready.json()["detail"]["code"] == "source_not_ready"

            loader_behavior["mode"] = "not_found"
            r_not_found = await client.post(
                url1,
                headers=WRITE_HEADERS,
                json={
                    "run_id": str(uuid.uuid4()),
                    "question": "新鲜请求跨课",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert r_not_found.status_code == 404
            assert r_not_found.headers["content-type"].startswith("application/json")
            assert r_not_found.json()["detail"]["code"] == "not_found"

            provider_release.set()
            assert (await asyncio.wait_for(t_live, timeout=2.0)).status_code == 200

            # 3) retrieval_budget_exceeded raised by load_current_chunks surfaces as in-stream SSE error.
            loader_behavior["mode"] = "budget"
            budget_run = str(uuid.uuid4())
            r_budget = await client.post(
                url1,
                headers=WRITE_HEADERS,
                json={
                    "run_id": budget_run,
                    "question": "超预算测试",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert r_budget.status_code == 200
            budget_frames = _parse_sse_frames(r_budget.text)
            assert budget_frames == [
                ("status", {"run_id": budget_run, "stage": "retrieving"}),
                (
                    "error",
                    {
                        "run_id": budget_run,
                        "code": "retrieval_budget_exceeded",
                        "message": "候选块超出 6000 条限制。",
                        "retryable": False,
                    },
                ),
            ]

            # Recent terminal replay on budget error also bypasses load_current_chunks!
            calls_before_term_replay = loader_calls
            r_budget_replay = await client.post(
                url1,
                headers=WRITE_HEADERS,
                json={
                    "run_id": budget_run,
                    "question": "超预算测试",
                    "mode": "sources_only",
                    "selected_source_ids": [src_id],
                },
            )
            assert r_budget_replay.status_code == 200
            assert _parse_sse_frames(r_budget_replay.text)[0][0] == "error"
            assert loader_calls == calls_before_term_replay

    asyncio.run(exercise())


def test_aclose_waits_for_committing_run_past_timeout_and_cancels_uncommitted_run(tmp_path):
    async def exercise():
        mgr = WorkspaceManager(config_root=tmp_path / "cfg", data_root=tmp_path / "data")
        _install_answer_turns_table(mgr)

        uncommitted_started = asyncio.Event()
        uncommitted_cancelled = asyncio.Event()

        async def gating_provider(question: str, mode: str, evidence: list[ProviderEvidence]):
            if "hang-uncommitted" in question:
                uncommitted_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    uncommitted_cancelled.set()
                    raise
            return AnswerDraft(
                parts=[AnswerPart(origin="demo", markdown="已进入提交", citation_ids=[])]
            )

        app = _build_app(mgr, generate_answer=gating_provider, max_concurrent_runs=2)
        service: TurnService = app.state.turn_service

        entered_commit = threading.Event()
        release_commit = threading.Event()
        original_commit = service._commit_turn

        def slow_commit(run, manager, validated):
            entered_commit.set()
            assert release_commit.wait(timeout=10.0)
            return original_commit(run, manager, validated)

        service._commit_turn = slow_commit  # type: ignore[method-assign]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            nb_id = (
                await client.post(
                    "/api/v1/notebooks", json={"title": "ShutdownCommit"}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv1 = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]
            conv2 = (
                await client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations", json={}, headers=WRITE_HEADERS
                )
            ).json()["id"]

            commit_run_id = str(uuid.uuid4())
            uncommitted_run_id = str(uuid.uuid4())

            t_commit = asyncio.create_task(
                client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations/{conv1}/turns",
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": commit_run_id,
                        "question": "commit-past-aclose-timeout",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            while not entered_commit.is_set():
                await asyncio.sleep(0.01)

            t_uncommitted = asyncio.create_task(
                client.post(
                    f"/api/v1/notebooks/{nb_id}/conversations/{conv2}/turns",
                    headers=WRITE_HEADERS,
                    json={
                        "run_id": uncommitted_run_id,
                        "question": "hang-uncommitted",
                        "mode": "free",
                        "selected_source_ids": [],
                    },
                )
            )
            await asyncio.wait_for(uncommitted_started.wait(), timeout=2.0)

            commit_key = (nb_id, conv1, commit_run_id)
            with service._lock:
                commit_run_obj = service._active_runs[commit_key]
                assert commit_run_obj.phase == "committing"

            # Hold _commit_turn past the 5-second aclose() grace timeout via background timer.
            timer = threading.Timer(5.2, release_commit.set)
            timer.start()
            try:
                await service.aclose()
            finally:
                timer.cancel()
                release_commit.set()

            res_commit = await asyncio.wait_for(t_commit, timeout=2.0)
            res_uncommitted = await asyncio.wait_for(t_uncommitted, timeout=2.0)

            # Uncommitted run was explicitly cancelled cleanly; committing run settled as completed!
            assert uncommitted_cancelled.is_set()
            assert _parse_sse_frames(res_uncommitted.text)[-1][0] == "cancelled"
            assert commit_run_obj.final_state == "completed"
            assert _parse_sse_frames(res_commit.text)[-1][0] == "completed"

            with mgr.lease() as store:
                with store.transaction(write=False) as conn:
                    turn_count = conn.execute("SELECT COUNT(*) FROM answer_turns").fetchone()[0]
                    assert turn_count == 1
                    row = conn.execute(
                        "SELECT run_id FROM answer_turns WHERE conversation_id = ?",
                        (conv1,),
                    ).fetchone()
                    assert row is not None and row["run_id"] == commit_run_id
                    assert (
                        conn.execute(
                            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?",
                            (conv1,),
                        ).fetchone()[0]
                        == 2
                    )
                    assert (
                        conn.execute(
                            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?",
                            (conv2,),
                        ).fetchone()[0]
                        == 0
                    )

    asyncio.run(exercise())
