"""Stage 3 tests: Curated Reports, Interactive Mind Maps, Bookmarks & course isolation."""

from __future__ import annotations

from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace.db import WorkspaceManager, utc_now

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    install_forge_llm_stub(monkeypatch)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        yield client, app.state.workspace


def _seed_source(ws: WorkspaceManager, notebook_id: str) -> str:
    sid = str(uuid.uuid4())
    now = utc_now()
    text = (
        "操作系统进程调度算法包含先来先服务 FCFS、短作业优先 SJF、时间片轮转 RR 与多级反馈队列。\n"
        "死锁产生的四个必要条件为互斥条件、请求与保持条件、不可剥夺条件和循环等待条件。\n"
        "分页存储管理通过页表实现逻辑地址到物理地址的映射，快表 TLB 可显著降低访存开销。"
    )
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, '操作系统核心讲义.md', ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (sid, notebook_id, f"test/{sid}.md", len(text.encode("utf-8")), uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":3}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_reports_mindmaps_and_bookmarks_lifecycle(isolated_client) -> None:
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "操作系统"}, headers=WRITE).json()
    nb2 = client.post("/api/v1/notebooks", json={"title": "编译原理"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])

    # Report create + refine
    rep = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/reports",
        json={"preset": "topic_comparison", "difficulty": "L2", "source_ids": [src_id]},
        headers=WRITE,
    )
    assert rep.status_code == 200, rep.text
    rep_data = rep.json()
    assert rep_data["kind"] == "report"
    assert "| 序号 |" in rep_data["content_markdown"]

    rep_ref = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/reports/{rep_data['id']}/refine",
        json={"instruction": "补充死锁银行家算法要点"},
        headers=WRITE,
    ).json()
    assert rep_ref["revision"] == 2
    assert "银行家算法" in rep_ref["content_markdown"]

    # MindMap create + refine
    mm = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/mindmaps",
        json={"title": "操作系统思维导图", "source_ids": [src_id]},
        headers=WRITE,
    )
    assert mm.status_code == 200, mm.text
    mm_data = mm.json()
    assert mm_data["kind"] == "mindmap"
    assert mm_data["content_markdown"].startswith("# ")

    mm_ref = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/mindmaps/{mm_data['id']}/refine",
        json={"instruction": "细分分页与分段差异"},
        headers=WRITE,
    ).json()
    assert mm_ref["revision"] == 2

    # Bookmarks create + list + isolation + delete
    bm = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/bookmarks",
        json={
            "title": "死锁四条件",
            "excerpt": "互斥、请求与保持、不可剥夺、循环等待",
            "source_id": src_id,
            "source_title": "操作系统核心讲义.md",
            "page_number": 1,
        },
        headers=WRITE,
    ).json()
    assert len(client.get(f"/api/v1/notebooks/{nb['id']}/forge/bookmarks").json()) == 1
    assert client.get(f"/api/v1/notebooks/{nb2['id']}/forge/bookmarks").json() == []
    assert (
        client.delete(
            f"/api/v1/notebooks/{nb2['id']}/forge/bookmarks/{bm['id']}",
            headers=WRITE,
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/v1/notebooks/{nb['id']}/forge/bookmarks/{bm['id']}",
            headers=WRITE,
        ).status_code
        == 200
    )

    summary = client.get(f"/api/v1/notebooks/{nb['id']}/forge/summary").json()
    assert summary["reports_count"] == 1
    assert summary["mindmaps_count"] == 1
    assert summary["bookmarks_count"] == 0
