"""Offline isolated regression tests for Item 136 Batch 3B (J03-J08):
Forge background job retry, target deletion awareness, report idempotency,
and crash/restart recovery reconciliation.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.workspace.common import WorkspaceError, utc_now
from backend.workspace.db import WorkspaceManager
from backend.workspace.forge import batch_service, book_service, content_service, exam_service, html_service, jobs as forge_jobs_mod, llm_bridge, ppt_service, quiz_service
from backend.workspace.forge.llm_bridge import ForgeLLMResult
from backend.workspace.forge.models import ForgeJobCreateRequest
from backend.tests.test_v102_p1_forge_unified_arch import (
    _seed_course_source,
    _setup_mock_hub_workspace,
)

WRITE_HEADERS = {"Origin": "http://127.0.0.1:8198", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_forge_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    ws = WorkspaceManager()
    actual = Path(ws.settings()["path"]).resolve()
    data_dir = Path(os.environ["EXAMNOTEBOOK_DATA_DIR"]).resolve()
    assert str(actual).startswith(str(data_dir)), f"Workspace path escaped isolation: {actual}"
    _setup_mock_hub_workspace(ws)
    with TestClient(app, base_url="http://127.0.0.1:8198") as client:
        nb_id = client.post("/api/v1/notebooks", json={"title": "算法与数据结构"}, headers=WRITE_HEADERS).json()["id"]
    sid = _seed_course_source(
        ws,
        nb_id,
        "algo_notes.md",
        "归并排序采用分治策略，时间复杂度 O(n log n)，空间复杂度 O(n)，属于稳定排序。快速排序平均 O(n log n)。",
    )
    return ws, nb_id, sid


def _poll_job(client: TestClient, nb_id: str, job_id: str, *, timeout: float = 8.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        jobs = client.get(f"/api/v1/notebooks/{nb_id}/forge/jobs").json()
        cur = next((j for j in jobs if j["id"] == job_id), None)
        if cur is not None and cur["state"] in ("completed", "failed", "cancelled"):
            return cur
        time.sleep(0.03)
    raise TimeoutError(f"Forge job {job_id} did not settle within {timeout}s")


def _sample_ppt_deck(title: str = "归并排序课件") -> str:
    slides = [
        {"index": 1, "layout": "cover", "title": "归并排序", "subtitle": "分治法", "bullets": [], "speaker_notes": "开场", "source_refs": ["S1"]},
        {
            "index": 2,
            "layout": "diagram_focus",
            "title": "递归拆分树",
            "subtitle": "分层合并",
            "bullets": ["二分拆解", "有序归并"],
            "visual_kind": "svg",
            "visual_id": "vis-s2",
            "visual_brief": "归并排序递归树示意",
            "visual_code": "",
            "speaker_notes": "讲解图示",
            "source_refs": ["S1"],
        },
        {"index": 3, "layout": "concept_cards", "title": "复杂度分析", "bullets": ["时间 O(n log n)", "空间 O(n)"], "speaker_notes": "推导", "source_refs": ["S1"]},
        {"index": 4, "layout": "summary_takeaway", "title": "核心总结", "bullets": ["稳定排序"], "speaker_notes": "收尾", "source_refs": ["S1"]},
    ]
    return json.dumps({"title": title, "slides": slides}, ensure_ascii=False)


def _sample_book_outline(title: str = "排序精讲教材", chapter_count: int = 1) -> str:
    chapters = [
        {
            "index": idx,
            "title": f"第{idx}章 归并排序",
            "goal": "掌握分治与复杂度",
            "priority_flag": "normal",
            "estimated_minutes": 10,
            "key_concepts": ["归并排序"],
        }
        for idx in range(1, chapter_count + 1)
    ]
    return json.dumps({"title": title, "subtitle": "分治专题", "chapters": chapters}, ensure_ascii=False)


def _sample_book_chapter(markdown: str = "归并排序采用分治策略，时间复杂度 $O(n\\log n)$。") -> str:
    return json.dumps(
        {
            "blocks": [
                {
                    "block_type": "intro",
                    "title": "本章导语",
                    "summary_markdown": "本章系统讲解归并排序。",
                    "learning_goals": ["掌握分治思想", "推导复杂度", "理解稳定性"],
                    "source_refs": ["S1"],
                },
                {
                    "block_type": "concept",
                    "title": "分治与归并",
                    "markdown": markdown,
                    "key_takeaway": "稳定 O(n log n) 排序",
                    "source_refs": ["S1"],
                    "widget_placeholders": [
                        {"widget_id": "w-merge", "title": "归并拆分演示", "goal": "交互演示拆分与有序合并"}
                    ],
                },
            ]
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# J03: Retrying PPT visual or StudyBook widget MUST NOT regenerate main draft
# ---------------------------------------------------------------------------


def test_j03_ppt_visual_cancel_retry_only_completes_svg_without_rewriting_deck(isolated_forge_env) -> None:
    _, nb_id, sid = isolated_forge_env
    deck_calls = 0
    svg_calls = 0
    svg_started = threading.Event()

    async def fake_llm(target, *, schema_name=None, **kw):
        nonlocal deck_calls, svg_calls
        if schema_name == "forge_presentation_deck":
            deck_calls += 1
            return ForgeLLMResult(text=_sample_ppt_deck(), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_presentation_visual_svg":
            svg_calls += 1
            svg_started.set()
            if svg_calls == 1:
                await asyncio.sleep(5.0)
            return ForgeLLMResult(
                text='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340"><rect width="120" height="60"/></svg>',
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            start = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={
                    "kind": "presentation",
                    "payload": {"source_ids": [sid], "length_preset": "custom", "slide_count": 4, "svg_visual_mode": "auto"},
                },
            )
            assert start.status_code == 200
            job_id = start.json()["id"]
            assert svg_started.wait(5.0)

            cancelled = client.post(f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/cancel", headers=WRITE_HEADERS)
            assert cancelled.status_code == 200
            cancelled_job = cancelled.json()
            assert cancelled_job["state"] == "cancelled"
            saved_pres_id = cancelled_job["result_id"]
            assert saved_pres_id

            before_deck = client.get(f"/api/v1/notebooks/{nb_id}/forge/presentations/{saved_pres_id}").json()
            assert before_deck["slides"][1]["visual_status"] == "placeholder"

            retried = client.post(f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/retry", headers=WRITE_HEADERS)
            assert retried.status_code == 200, retried.text
            done = _poll_job(client, nb_id, retried.json()["id"])
            assert done["state"] == "completed"
            assert done["result_id"] == saved_pres_id

            decks = client.get(f"/api/v1/notebooks/{nb_id}/forge/presentations").json()
            assert len(decks) == 1
            assert deck_calls == 1
            assert svg_calls == 2
            after_deck = client.get(f"/api/v1/notebooks/{nb_id}/forge/presentations/{saved_pres_id}").json()
            assert after_deck["slides"][1]["visual_status"] == "ready"
            assert "<svg" in after_deck["slides"][1]["visual_code"]
            assert [s["title"] for s in after_deck["slides"]] == [s["title"] for s in before_deck["slides"]]


def test_j03_book_widget_cancel_retry_only_completes_widget_without_rewriting_chapter(isolated_forge_env) -> None:
    _, nb_id, sid = isolated_forge_env
    chapter_calls = 0
    widget_calls = 0
    widget_started = threading.Event()

    async def fake_llm(target, *, schema_name=None, **kw):
        nonlocal chapter_calls, widget_calls
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(text=_sample_book_outline(), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_book_chapter_compile":
            chapter_calls += 1
            return ForgeLLMResult(
                text=_sample_book_chapter(f"第 {chapter_calls} 次主稿正文：归并排序复杂度 $O(n\\log n)$。"),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        if schema_name == "forge_book_widget":
            widget_calls += 1
            widget_started.set()
            if widget_calls == 1:
                await asyncio.sleep(5.0)
            return ForgeLLMResult(
                text='<div id="merge-widget">归并排序互动组件演示面板</div>',
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            book = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/books/outline",
                headers=WRITE_HEADERS,
                json={"source_ids": [sid], "depth_preset": "deep"},
            ).json()
            book_id = book["id"]
            ch_id = book["chapters"][0]["id"]

            start = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={"kind": "study_book_compile_chapter", "payload": {"book_id": book_id, "chapter_id": ch_id, "force": True}},
            )
            assert start.status_code == 200
            job_id = start.json()["id"]
            assert widget_started.wait(5.0)

            assert client.post(f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/cancel", headers=WRITE_HEADERS).status_code == 200
            time.sleep(0.05)

            mid_book = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            mid_concept = next(b for b in mid_book["chapters"][0]["blocks"] if b["block_type"] == "concept")
            orig_block_id = mid_concept["id"]
            orig_markdown = mid_concept["content"]["markdown"]
            assert mid_concept["content"]["widgets"][0]["status"] == "placeholder"

            retried = client.post(f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/retry", headers=WRITE_HEADERS)
            assert retried.status_code == 200, retried.text
            done = _poll_job(client, nb_id, retried.json()["id"])
            assert done["state"] == "completed"

            after_book = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            after_concept = next(b for b in after_book["chapters"][0]["blocks"] if b["block_type"] == "concept")
            assert chapter_calls == 1
            assert widget_calls == 2
            assert after_concept["id"] == orig_block_id
            assert after_concept["content"]["markdown"] == orig_markdown
            assert after_concept["content"]["widgets"][0]["status"] == "ready"
            assert "merge-widget" in after_concept["content"]["widgets"][0]["html"]


# ---------------------------------------------------------------------------
# J04: Deleting target mid-visual/mid-widget MUST abort job & never report completed
# ---------------------------------------------------------------------------


def test_j04_delete_ppt_during_svg_aborts_job_without_resurrection(isolated_forge_env) -> None:
    _, nb_id, sid = isolated_forge_env
    svg_started = threading.Event()
    svg_release = threading.Event()

    async def fake_llm(target, *, schema_name=None, **kw):
        if schema_name == "forge_presentation_deck":
            return ForgeLLMResult(text=_sample_ppt_deck("待删课件"), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_presentation_visual_svg":
            svg_started.set()
            while not svg_release.is_set():
                await asyncio.sleep(0.02)
            return ForgeLLMResult(
                text='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340"><circle cx="24" cy="24" r="12"/></svg>',
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            start = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={
                    "kind": "presentation",
                    "payload": {"source_ids": [sid], "length_preset": "custom", "slide_count": 4, "svg_visual_mode": "auto"},
                },
            )
            assert start.status_code == 200
            job_id = start.json()["id"]
            assert svg_started.wait(5.0)

            decks = client.get(f"/api/v1/notebooks/{nb_id}/forge/presentations").json()
            assert len(decks) == 1
            pres_id = decks[0]["id"]
            assert (
                client.delete(
                    f"/api/v1/notebooks/{nb_id}/forge/presentations/{pres_id}",
                    params={
                        "base_revision": decks[0]["revision"],
                        "base_updated_at": decks[0]["updated_at"],
                    },
                    headers=WRITE_HEADERS,
                ).status_code
                == 200
            )
            svg_release.set()

            settled = _poll_job(client, nb_id, job_id)
            assert settled["state"] == "cancelled"
            assert "删除" in settled["stage_label"]
            assert client.get(f"/api/v1/notebooks/{nb_id}/forge/presentations").json() == []
            # Deleted target must not be retryable
            retry_resp = client.post(f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/retry", headers=WRITE_HEADERS)
            assert retry_resp.status_code == 409


def test_j04_delete_book_or_block_during_widget_aborts_job_without_resurrection(isolated_forge_env) -> None:
    _, nb_id, sid = isolated_forge_env
    widget_started = threading.Event()
    widget_release = threading.Event()

    async def fake_llm(target, *, schema_name=None, **kw):
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(text=_sample_book_outline("待删教材"), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_book_chapter_compile":
            return ForgeLLMResult(text=_sample_book_chapter(), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_book_widget":
            widget_started.set()
            while not widget_release.is_set():
                await asyncio.sleep(0.02)
            return ForgeLLMResult(
                text='<div id="merge-widget">归并排序互动组件演示面板</div>',
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            book = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/books/outline",
                headers=WRITE_HEADERS,
                json={"source_ids": [sid], "depth_preset": "deep"},
            ).json()
            book_id = book["id"]
            ch_id = book["chapters"][0]["id"]

            start = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={"kind": "study_book_compile_chapter", "payload": {"book_id": book_id, "chapter_id": ch_id, "force": True}},
            )
            assert start.status_code == 200
            job_id = start.json()["id"]
            assert widget_started.wait(5.0)

            assert client.delete(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}", headers=WRITE_HEADERS).status_code == 200
            widget_release.set()

            settled = _poll_job(client, nb_id, job_id)
            assert settled["state"] == "cancelled"
            assert "删除" in settled["stage_label"]
            assert client.get(f"/api/v1/notebooks/{nb_id}/forge/books").json() == []


def test_j03_book_compile_all_cancel_during_widget_retry_skips_saved_chapter_manuscript(isolated_forge_env) -> None:
    _, nb_id, sid = isolated_forge_env
    chapter_calls = 0
    widget_calls = 0
    ch1_widget_started = threading.Event()

    async def fake_llm(target, *, schema_name=None, **kw):
        nonlocal chapter_calls, widget_calls
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(text=_sample_book_outline("双章精讲", chapter_count=2), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_book_chapter_compile":
            chapter_calls += 1
            return ForgeLLMResult(
                text=_sample_book_chapter(f"第 {chapter_calls} 次章节编译正文"),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        if schema_name == "forge_book_widget":
            widget_calls += 1
            if widget_calls == 1:
                ch1_widget_started.set()
                await asyncio.sleep(5.0)
            return ForgeLLMResult(
                text=f'<div id="merge-widget-{widget_calls}">归并排序互动组件演示面板</div>',
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            book = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/books/outline",
                headers=WRITE_HEADERS,
                json={"source_ids": [sid], "depth_preset": "deep"},
            ).json()
            book_id = book["id"]
            ch1_id, ch2_id = book["chapters"][0]["id"], book["chapters"][1]["id"]

            start = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={"kind": "study_book_compile_all", "payload": {"book_id": book_id, "chapter_ids": [ch1_id, ch2_id], "force_compiled": True}},
            )
            assert start.status_code == 200
            job_id = start.json()["id"]
            assert ch1_widget_started.wait(5.0)

            assert client.post(f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/cancel", headers=WRITE_HEADERS).status_code == 200
            time.sleep(0.05)

            mid = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            ch1_mid_concept = next(b for b in mid["chapters"][0]["blocks"] if b["block_type"] == "concept")
            assert mid["chapters"][0]["status"] == "ready"
            assert mid["chapters"][1]["status"] == "pending"

            retried = client.post(f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/retry", headers=WRITE_HEADERS)
            assert retried.status_code == 200, retried.text
            done = _poll_job(client, nb_id, retried.json()["id"])
            assert done["state"] == "completed"

            after = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            assert chapter_calls == 2  # Ch1 compiled once, Ch2 compiled once; Ch1 manuscript NOT rewritten!
            ch1_after_concept = next(b for b in after["chapters"][0]["blocks"] if b["block_type"] == "concept")
            assert ch1_after_concept["id"] == ch1_mid_concept["id"]
            assert ch1_after_concept["content"]["widgets"][0]["status"] == "ready"
            assert after["chapters"][1]["status"] == "ready"
            ch2_after_concept = next(b for b in after["chapters"][1]["blocks"] if b["block_type"] == "concept")
            assert ch2_after_concept["content"]["widgets"][0]["status"] == "ready"


def test_j04_direct_visual_and_widget_endpoints_reject_deleted_slide_or_block(isolated_forge_env) -> None:
    ws, nb_id, sid = isolated_forge_env
    wid_started = threading.Event()
    wid_release = threading.Event()

    async def fake_llm(target, *, schema_name=None, **kw):
        if schema_name == "forge_book_outline":
            return ForgeLLMResult(text=_sample_book_outline("删块教材"), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_book_chapter_compile":
            return ForgeLLMResult(text=_sample_book_chapter(), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if schema_name == "forge_book_widget":
            wid_started.set()
            while not wid_release.is_set():
                await asyncio.sleep(0.02)
            return ForgeLLMResult(
                text='<div id="w">归并排序互动组件演示面板</div>',
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            book = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/books/outline",
                headers=WRITE_HEADERS,
                json={"source_ids": [sid], "depth_preset": "standard"},
            ).json()
            bid, cid = book["id"], book["chapters"][0]["id"]
            comp = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/books/{bid}/chapters/{cid}/compile",
                headers=WRITE_HEADERS,
                json={"force": True},
            ).json()
            concept = next(b for b in comp["chapters"][0]["blocks"] if b["block_type"] == "concept")
            blk_id = concept["id"]

            def delete_block_once_started() -> None:
                assert wid_started.wait(5.0)
                with ws.lease() as store, store.transaction(write=True) as conn:
                    conn.execute("DELETE FROM forge_book_blocks WHERE id = ?", (blk_id,))
                wid_release.set()

            t = threading.Thread(target=delete_block_once_started, daemon=True)
            t.start()
            res = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/books/{bid}/chapters/{cid}/blocks/{blk_id}/widgets/w-merge/generate",
                headers=WRITE_HEADERS,
                json={},
            )
            t.join(timeout=5.0)
            assert res.status_code == 404
            after = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{bid}").json()
            assert not any(b["id"] == blk_id for b in after["chapters"][0]["blocks"])


# ---------------------------------------------------------------------------
# J05: Report saved but HTTP receipt dropped -> retry MUST NOT duplicate
# ---------------------------------------------------------------------------


def test_j05_report_sync_idempotency_reuses_saved_report_across_retries_and_restart(isolated_forge_env) -> None:
    _, nb_id, sid = isolated_forge_env
    calls = 0

    async def fake_llm(target, **kw):
        nonlocal calls
        calls += 1
        return ForgeLLMResult(
            text=f"# 归并排序精讲报告（第 {calls} 次）\n\n时间复杂度 $O(n\\log n)$。",
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-flash",
        )

    with patch.object(content_service, "call_forge_llm_with_runtime", side_effect=fake_llm):
        # 1. Sync endpoint with Idempotency-Key header (simulating dropped HTTP receipt + resend)
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            r1 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/reports",
                headers={**WRITE_HEADERS, "Idempotency-Key": "rep-op-001"},
                json={"title": "归并报告", "preset": "core_keypoints", "source_ids": [sid]},
            )
            assert r1.status_code == 200, r1.text
            r2 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/reports",
                headers={**WRITE_HEADERS, "Idempotency-Key": "rep-op-001"},
                json={"title": "归并报告", "preset": "core_keypoints", "source_ids": [sid]},
            )
            assert r2.status_code == 200, r2.text
            assert r1.json()["id"] == r2.json()["id"]
            assert calls == 1

        # 2. Even after a full app restart (new TestClient lifespan), body client_request_id still deduplicates!
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            r3 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/reports",
                headers=WRITE_HEADERS,
                json={"title": "归并报告", "preset": "core_keypoints", "source_ids": [sid], "client_request_id": "rep-op-001"},
            )
            assert r3.status_code == 200
            assert r3.json()["id"] == r1.json()["id"]
            assert calls == 1

            # 3. Distinct client_request_id intentionally creates a second report
            r4 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/reports",
                headers=WRITE_HEADERS,
                json={"title": "归并报告二", "preset": "core_keypoints", "source_ids": [sid], "client_request_id": "rep-op-002"},
            )
            assert r4.status_code == 200
            assert r4.json()["id"] != r1.json()["id"]
            assert calls == 2
            reports = client.get(f"/api/v1/notebooks/{nb_id}/forge/reports").json()
            assert len(reports) == 2


def test_j05_report_async_job_idempotency_and_failure_retry(isolated_forge_env) -> None:
    _, nb_id, sid = isolated_forge_env
    calls = 0

    async def fake_llm(target, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient upstream drop")
        return ForgeLLMResult(
            text="# 异步报告正文\n\n稳定排序。",
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-flash",
        )

    with patch.object(content_service, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            # First attempt fails -> nothing persisted -> same key can retry cleanly
            j1 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={
                    "kind": "report",
                    "client_request_id": "job-rep-001",
                    "payload": {"title": "异步报告", "preset": "core_keypoints", "source_ids": [sid]},
                },
            ).json()
            settled1 = _poll_job(client, nb_id, j1["id"])
            assert settled1["state"] == "failed"

            # Retry with same key now succeeds
            j2 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={
                    "kind": "report",
                    "client_request_id": "job-rep-001",
                    "payload": {"title": "异步报告", "preset": "core_keypoints", "source_ids": [sid]},
                },
            ).json()
            settled2 = _poll_job(client, nb_id, j2["id"])
            assert settled2["state"] == "completed"
            saved_id = settled2["result_id"]
            assert saved_id
            assert calls == 2

            # Resubmitting the same key after completion returns existing job/result without calling LLM again
            j3 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={
                    "kind": "report",
                    "client_request_id": "job-rep-001",
                    "payload": {"title": "异步报告", "preset": "core_keypoints", "source_ids": [sid]},
                },
            ).json()
            assert j3["state"] == "completed"
            assert j3["result_id"] == saved_id
            assert calls == 2

        # Even after restart (in-memory ForgeJobManager cleared), submitting same key reuses DB report!
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            j4 = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={
                    "kind": "report",
                    "payload": {"title": "异步报告", "preset": "core_keypoints", "source_ids": [sid], "client_request_id": "job-rep-001"},
                },
            ).json()
            assert j4["state"] == "completed"
            assert j4["result_id"] == saved_id
            assert calls == 2
            assert len(client.get(f"/api/v1/notebooks/{nb_id}/forge/reports").json()) == 1


# ---------------------------------------------------------------------------
# J06: StudyBook crash mid-compile -> never stuck compiling, never false completed
# ---------------------------------------------------------------------------


def test_j06_study_book_crash_mid_compile_recovers_chapter_and_resumes_to_completion(isolated_forge_env) -> None:
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    book_id = "book-j06-crash"
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json,
                source_ids_json, conversation_ids_json, revision, created_at, updated_at
            ) VALUES (?, ?, '算法精讲全书', '', 'standard', 'compiling', '{"widget_mode":"off"}', ?, ?, '[]', 1, ?, ?)
            """,
            (book_id, nb_id, json.dumps({"source_versions": {sid: 1}}), json.dumps([sid]), now, now),
        )
        for idx, st in [(1, "ready"), (2, "ready"), (3, "compiling"), (4, "pending"), (5, "pending")]:
            cid = f"j06-ch-{idx}"
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag,
                    estimated_minutes, key_concepts_json, error_message, compiled_model, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '掌握核心原理', ?, 'normal', 10, '["归并排序"]', '', '', 1, ?, ?)
                """,
                (cid, book_id, nb_id, idx, f"第 {idx} 章 归并排序", st, now, now),
            )
            if st == "ready":
                conn.execute(
                    """
                    INSERT INTO forge_book_blocks (
                        id, chapter_id, book_id, notebook_id, block_index, block_type, title,
                        content_json, source_refs_json, revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 1, 'concept', '既有正文', '{"markdown":"已编正文"}', '[]', 1, ?, ?)
                    """,
                    (f"j06-blk-{idx}", cid, book_id, nb_id, now, now),
                )

        # Also seed a corrupted book marked 'completed' while Ch2 is still 'pending'
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json,
                source_ids_json, conversation_ids_json, revision, created_at, updated_at
            ) VALUES ('book-j06-missing', ?, '缺章校验书', '', 'standard', 'completed', '{}', '{}', ?, '[]', 1, ?, ?)
            """,
            (nb_id, json.dumps([sid]), now, now),
        )
        for idx, st in [(1, "ready"), (2, "pending")]:
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag,
                    estimated_minutes, key_concepts_json, error_message, compiled_model, revision, created_at, updated_at
                ) VALUES (?, 'book-j06-missing', ?, ?, ?, '目标', ?, 'normal', 10, '[]', '', '', 1, ?, ?)
                """,
                (f"j06-mch-{idx}", nb_id, idx, f"第{idx}章", st, now, now),
            )

    compiled_calls = 0

    async def fake_llm(target, *, schema_name=None, **kw):
        nonlocal compiled_calls
        if schema_name == "forge_book_chapter_compile":
            compiled_calls += 1
            return ForgeLLMResult(
                text=_sample_book_chapter(f"续编第 {compiled_calls} 次产出正文"),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    # Simulate process restart via fresh TestClient lifespan
    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            recovered = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            assert recovered["status"] == "paused_error"
            assert "服务重启中断" in (recovered["meta"].get("pause_reason") or "")
            assert [c["status"] for c in recovered["chapters"]] == ["ready", "ready", "failed", "pending", "pending"]
            assert "服务重启中断" in recovered["chapters"][2]["error_message"]

            missing_book = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/book-j06-missing").json()
            assert missing_book["status"] == "active"

            # One-click resume compiles ONLY the 3 remaining chapters (Ch3, Ch4, Ch5), skipping Ch1 & Ch2
            job = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={"kind": "study_book_compile_all", "payload": {"book_id": book_id}},
            )
            assert job.status_code == 200, job.text
            settled = _poll_job(client, nb_id, job.json()["id"])
            assert settled["state"] == "completed"
            assert compiled_calls == 3

            finished = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            assert finished["status"] == "completed"
            assert [c["status"] for c in finished["chapters"]] == ["ready"] * 5
            # Ch1 & Ch2 existing manuscripts preserved untouched
            assert finished["chapters"][0]["blocks"][0]["id"] == "j06-blk-1"
            assert finished["chapters"][1]["blocks"][0]["id"] == "j06-blk-2"


def test_j07_study_book_compiling_chapter_with_persisted_blocks_restores_ready_without_regen(isolated_forge_env) -> None:
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    book_id = "book-j07-blocks"
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json,
                source_ids_json, conversation_ids_json, revision, created_at, updated_at
            ) VALUES (?, ?, '已落库章恢复测试', '', 'standard', 'compiling', '{"widget_mode":"off"}', ?, ?, '[]', 1, ?, ?)
            """,
            (book_id, nb_id, json.dumps({"source_versions": {sid: 1}}), json.dumps([sid]), now, now),
        )
        # Ch1 was 'compiling' when crash happened, but already has persisted blocks; Ch2 is still 'pending'
        conn.execute(
            """
            INSERT INTO forge_book_chapters (
                id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag,
                estimated_minutes, key_concepts_json, error_message, compiled_model, revision, created_at, updated_at
            ) VALUES ('j07-bch-1', ?, ?, 1, '第 1 章 归并排序', '目标', 'compiling', 'normal', 10, '["归并排序"]', '', '', 1, ?, ?)
            """,
            (book_id, nb_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_book_blocks (
                id, chapter_id, book_id, notebook_id, block_index, block_type, title,
                content_json, source_refs_json, revision, created_at, updated_at
            ) VALUES ('j07-bblk-1', 'j07-bch-1', ?, ?, 1, 'concept', '已存正文', '{"markdown":"既有稿件"}', '[]', 1, ?, ?)
            """,
            (book_id, nb_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_book_chapters (
                id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag,
                estimated_minutes, key_concepts_json, error_message, compiled_model, revision, created_at, updated_at
            ) VALUES ('j07-bch-2', ?, ?, 2, '第 2 章 快速排序', '目标', 'pending', 'normal', 10, '["快速排序"]', '', '', 1, ?, ?)
            """,
            (book_id, nb_id, now, now),
        )

    calls = 0

    async def fake_llm(target, *, schema_name=None, **kw):
        nonlocal calls
        if schema_name == "forge_book_chapter_compile":
            calls += 1
            return ForgeLLMResult(text=_sample_book_chapter("第 2 章新编正文"), generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        raise AssertionError(schema_name)

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            recovered = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            assert recovered["status"] == "paused_error"
            assert [c["status"] for c in recovered["chapters"]] == ["ready", "pending"]

            job = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={"kind": "study_book_compile_all", "payload": {"book_id": book_id}},
            )
            assert job.status_code == 200
            settled = _poll_job(client, nb_id, job.json()["id"])
            assert settled["state"] == "completed"
            assert calls == 1  # Ch1 already ready with persisted blocks; ONLY Ch2 compiled!
            done_book = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/{book_id}").json()
            assert done_book["status"] == "completed"
            assert done_book["chapters"][0]["blocks"][0]["id"] == "j07-bblk-1"


# ---------------------------------------------------------------------------
# J07: Persisted batch artifact before queue update -> reconcile & skip on resume
# ---------------------------------------------------------------------------


def _poll_batch(client: TestClient, nb_id: str, batch_id: str, *, timeout: float = 8.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        b = client.get(f"/api/v1/notebooks/{nb_id}/forge/batches/{batch_id}").json()
        if b["status"] in ("completed", "partial_failed", "paused_error", "cancelled"):
            return b
        time.sleep(0.03)
    raise TimeoutError(f"Batch {batch_id} did not settle within {timeout}s")


@pytest.mark.parametrize("kind", ["report", "exam_paper", "quiz"])
def test_j07_batch_item_committed_before_queue_update_reconciles_without_duplicate(isolated_forge_env, kind: str) -> None:
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    batch_id = f"fbatch_j07_{kind}"
    item0_id = f"fbitem_j07_{kind}_0"
    item1_id = f"fbitem_j07_{kind}_1"
    persisted_id = f"persisted_{kind}_0"

    if kind == "report":
        p0 = {"title": "范围0报告", "preset": "core_keypoints", "source_ids": [sid], "conversation_ids": [], "allow_free_generation": False}
        p1 = {"title": "范围1报告", "preset": "core_keypoints", "source_ids": [sid], "conversation_ids": [], "allow_free_generation": False}
    elif kind == "exam_paper":
        p0 = {"title": "范围0试卷", "paper_count": 1, "source_ids": [sid], "conversation_ids": [], "allow_free_generation": False}
        p1 = {"title": "范围1试卷", "paper_count": 1, "source_ids": [sid], "conversation_ids": [], "allow_free_generation": False}
    else:
        p0 = {"title": "范围0测验", "mode": "instant", "counts": {"single_choice": 1}, "source_ids": [sid], "conversation_ids": [], "allow_free_generation": False}
        p1 = {"title": "范围1测验", "mode": "instant", "counts": {"single_choice": 1}, "source_ids": [sid], "conversation_ids": [], "allow_free_generation": False}

    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO forge_batch_jobs (
                id, notebook_id, kind, title, split_mode, shared_payload_json,
                status, total_items, completed_items, failed_items, concurrency,
                error_message, created_at, updated_at, finished_at
            ) VALUES (?, ?, ?, 'J07崩溃批次', 'per_scope', '{"scope_validated":true,"allow_free_generation":false}',
                      'running', 2, 0, 0, 1, '', ?, ?, NULL)
            """,
            (batch_id, nb_id, kind, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES (?, ?, 0, '范围0', ?, 'running', NULL, NULL, NULL, NULL, '', 1, ?, ?)
            """,
            (item0_id, batch_id, json.dumps(p0, ensure_ascii=False), now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES (?, ?, 1, '范围1', ?, 'queued', NULL, NULL, NULL, NULL, '', 0, ?, ?)
            """,
            (item1_id, batch_id, json.dumps(p1, ensure_ascii=False), now, now),
        )
        # Simulate item 0 ALREADY committed into its business table right before crash!
        if kind in ("report", "exam_paper"):
            conn.execute(
                """
                INSERT INTO forge_assets (
                    id, notebook_id, kind, title, difficulty, generation_mode,
                    config_json, content_markdown, meta_json, source_ids_json, conversation_ids_json,
                    parent_asset_id, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'default', 'llm', '{}', '# 已持久化正文', ?, ?, '[]', NULL, 1, ?, ?)
                """,
                (
                    persisted_id,
                    nb_id,
                    kind,
                    p0["title"],
                    json.dumps({"batch_id": batch_id, "batch_item_id": item0_id}, ensure_ascii=False),
                    json.dumps([sid]),
                    now,
                    now,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO forge_quiz_sessions (
                    id, notebook_id, title, mode, difficulty, generation_mode,
                    config_json, questions_json, answers_json, score, total_count, correct_count,
                    status, source_ids_json, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, 'instant', 'default', 'llm', ?, '[]', '{}', NULL, 3, 0, 'in_progress', ?, ?, ?, NULL)
                """,
                (
                    persisted_id,
                    nb_id,
                    p0["title"],
                    json.dumps({"batch_id": batch_id, "batch_item_id": item0_id}, ensure_ascii=False),
                    json.dumps([sid]),
                    now,
                    now,
                ),
            )

    llm_calls: list[str] = []

    async def fake_llm(target, **kw):
        llm_calls.append("called")
        if kind == "report":
            return ForgeLLMResult(text="# 范围1新生成报告\n\n归并排序稳定。", generation_mode="llm", provider_name="Mock", model="deepseek-flash")
        if kind == "exam_paper":
            return ForgeLLMResult(
                text="# 范围1试卷\n\n## 一、简答题（共1题，每题10分）\n\n1. 说明归并排序的时间复杂度。\n\n## 参考答案\n\n1. $O(n\\log n)$。",
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        return ForgeLLMResult(
            text=json.dumps(
                {
                    "title": "范围1测验",
                    "questions": [
                        {
                            "type": "single_choice",
                            "stem": "归并排序的时间复杂度是？",
                            "options": ["A. O(n)", "B. O(n log n)", "C. O(n^2)", "D. O(log n)"],
                            "answer": "B",
                            "explanation": "分治递归深度 log n，每层合并 O(n)。",
                            "knowledge_point": "归并排序",
                            "source_citation": "[S1]",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-flash",
        )

    # Restart triggers recovery: item 0 MUST be reconciled to completed; resuming MUST ONLY generate item 1!
    with (
        patch.object(content_service, "call_forge_llm_with_runtime", side_effect=fake_llm),
        patch.object(exam_service, "call_forge_llm_with_runtime", side_effect=fake_llm),
        patch.object(quiz_service, "call_forge_llm_with_runtime", side_effect=fake_llm),
        patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm),
    ):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            recovered = client.get(f"/api/v1/notebooks/{nb_id}/forge/batches/{batch_id}").json()
            assert recovered["status"] == "paused_error"
            assert recovered["completed_items"] == 1
            assert recovered["failed_items"] == 0
            assert recovered["items"][0]["status"] == "completed"
            assert recovered["items"][0]["result_id"] == persisted_id
            assert recovered["items"][1]["status"] == "queued"

            retry_resp = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/batches/{batch_id}/retry",
                headers=WRITE_HEADERS,
                json={},
            )
            assert retry_resp.status_code == 200, retry_resp.text
            settled = _poll_batch(client, nb_id, batch_id)
            assert settled["status"] == "completed"
            assert settled["completed_items"] == 2
            assert settled["items"][0]["result_id"] == persisted_id
            assert settled["items"][1]["result_id"] and settled["items"][1]["result_id"] != persisted_id
            assert len(llm_calls) == 1  # Item 0 skipped; ONLY item 1 called LLM!

            # Verify exactly 2 persisted artifacts total (zero duplicates for item 0)
            if kind == "report":
                assert len(client.get(f"/api/v1/notebooks/{nb_id}/forge/reports").json()) == 2
            elif kind == "exam_paper":
                assert len(client.get(f"/api/v1/notebooks/{nb_id}/forge/exams").json()) == 2
            else:
                assert len(client.get(f"/api/v1/notebooks/{nb_id}/forge/quizzes").json()) == 2


# ---------------------------------------------------------------------------
# J08: All items completed before finalize -> auto-complete on restart
# ---------------------------------------------------------------------------


def test_j08_batch_and_study_book_all_items_done_before_finalize_auto_completes(isolated_forge_env) -> None:
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    with ws.lease() as store, store.transaction(write=True) as conn:
        # Case A: Batch with all items already 'completed', crashed while job row still 'running'
        conn.execute(
            """
            INSERT INTO forge_batch_jobs (
                id, notebook_id, kind, title, split_mode, shared_payload_json,
                status, total_items, completed_items, failed_items, concurrency,
                error_message, created_at, updated_at, finished_at
            ) VALUES ('fbatch_j08_a', ?, 'report', 'J08收尾批次A', 'per_scope',
                      '{"scope_validated":true,"allow_free_generation":false}', 'running', 2, 2, 0, 1, '', ?, ?, NULL)
            """,
            (nb_id, now, now),
        )
        for idx in range(2):
            conn.execute(
                """
                INSERT INTO forge_batch_items (
                    id, batch_id, item_index, label, payload_json, status,
                    result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
                ) VALUES (?, 'fbatch_j08_a', ?, ?, '{"source_ids":["s"],"allow_free_generation":false}',
                          'completed', ?, 'report', '完成报告', 1, '', 1, ?, ?)
                """,
                (f"j08a-it-{idx}", idx, f"范围{idx}", f"rep-a-{idx}", now, now),
            )

        # Case B: Last item committed to DB while still 'running' (J07 + J08 combined)
        conn.execute(
            """
            INSERT INTO forge_batch_jobs (
                id, notebook_id, kind, title, split_mode, shared_payload_json,
                status, total_items, completed_items, failed_items, concurrency,
                error_message, created_at, updated_at, finished_at
            ) VALUES ('fbatch_j08_b', ?, 'report', 'J08收尾批次B', 'per_scope',
                      '{"scope_validated":true,"allow_free_generation":false}', 'running', 2, 1, 0, 1, '', ?, ?, NULL)
            """,
            (nb_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES ('j08b-it-0', 'fbatch_j08_b', 0, '范围0', '{"source_ids":["s"],"allow_free_generation":false}',
                      'completed', 'rep-b-0', 'report', '报告0', 1, '', 1, ?, ?)
            """,
            (now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES ('j08b-it-1', 'fbatch_j08_b', 1, '范围1', '{"source_ids":["s"],"allow_free_generation":false}',
                      'running', NULL, NULL, NULL, NULL, '', 1, ?, ?)
            """,
            (now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_assets (
                id, notebook_id, kind, title, difficulty, generation_mode,
                config_json, content_markdown, meta_json, source_ids_json, conversation_ids_json,
                parent_asset_id, revision, created_at, updated_at
            ) VALUES ('rep-b-1', ?, 'report', '报告1', 'default', 'llm', '{}', '# 尾项已落库',
                      '{"batch_id":"fbatch_j08_b","batch_item_id":"j08b-it-1"}', ?, '[]', NULL, 1, ?, ?)
            """,
            (nb_id, json.dumps([sid]), now, now),
        )

        # Case C: Pre-existing stuck 'paused_error' batch where all items are already completed
        conn.execute(
            """
            INSERT INTO forge_batch_jobs (
                id, notebook_id, kind, title, split_mode, shared_payload_json,
                status, total_items, completed_items, failed_items, concurrency,
                error_message, created_at, updated_at, finished_at
            ) VALUES ('fbatch_j08_c', ?, 'report', 'J08旧暂停批次C', 'per_scope',
                      '{"scope_validated":true,"allow_free_generation":false}', 'paused_error', 1, 1, 0, 1,
                      '服务重启中断，可点击继续/重试剩余项', ?, ?, NULL)
            """,
            (nb_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES ('j08c-it-0', 'fbatch_j08_c', 0, '范围0', '{"source_ids":["s"],"allow_free_generation":false}',
                      'completed', 'rep-c-0', 'report', '报告C', 1, '', 1, ?, ?)
            """,
            (now, now),
        )

        # Case D: StudyBook where all chapters are 'ready' but book row still 'compiling'
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json,
                source_ids_json, conversation_ids_json, revision, created_at, updated_at
            ) VALUES ('book-j08', ?, 'J08尾章教材', '', 'standard', 'compiling', '{}', '{}', ?, '[]', 1, ?, ?)
            """,
            (nb_id, json.dumps([sid]), now, now),
        )
        for idx in (1, 2):
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag,
                    estimated_minutes, key_concepts_json, error_message, compiled_model, revision, created_at, updated_at
                ) VALUES (?, 'book-j08', ?, ?, ?, '目标', 'ready', 'normal', 10, '[]', '', 'Mock', 1, ?, ?)
                """,
                (f"j08-ch-{idx}", nb_id, idx, f"第{idx}章", now, now),
            )

    with TestClient(app, base_url="http://127.0.0.1:8198") as client:
        ba = client.get(f"/api/v1/notebooks/{nb_id}/forge/batches/fbatch_j08_a").json()
        assert ba["status"] == "completed"
        assert ba["completed_items"] == 2
        assert ba["failed_items"] == 0
        assert ba["error_message"] == ""
        assert ba["finished_at"] is not None

        bb = client.get(f"/api/v1/notebooks/{nb_id}/forge/batches/fbatch_j08_b").json()
        assert bb["status"] == "completed"
        assert bb["completed_items"] == 2
        assert bb["items"][1]["status"] == "completed"
        assert bb["items"][1]["result_id"] == "rep-b-1"

        bc = client.get(f"/api/v1/notebooks/{nb_id}/forge/batches/fbatch_j08_c").json()
        assert bc["status"] == "completed"
        assert bc["error_message"] == ""
        # Idempotent retry on already-completed batch settles cleanly without 409 error
        retry_c = client.post(
            f"/api/v1/notebooks/{nb_id}/forge/batches/fbatch_j08_c/retry",
            headers=WRITE_HEADERS,
            json={},
        )
        assert retry_c.status_code == 200
        assert retry_c.json()["status"] == "completed"

        book = client.get(f"/api/v1/notebooks/{nb_id}/forge/books/book-j08").json()
        assert book["status"] == "completed"


# ---------------------------------------------------------------------------
# Audit Remediation Regressions (P1-1, P1-2, P2-1, P2-2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fail_llm", [False, True])
def test_j04_p1_1_delete_middle_svg_slide_shift_rejects_writeback_and_preserves_plain_slide(
    isolated_forge_env, fail_llm: bool
) -> None:
    """Deleting slide 2 (SVG) while generating shifts plain text slide 3 into index 2;
    writeback MUST raise 404 forge_slide_not_found and NEVER corrupt the plain text slide.
    """
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    pres_id = f"pres-p1-1-{'fail' if fail_llm else 'ok'}"
    slides = [
        {
            "index": 1,
            "layout": "cover",
            "title": "封面页",
            "subtitle": "导言",
            "bullets": [],
            "visual_kind": "none",
            "visual_id": "",
            "visual_code": "",
            "visual_status": "none",
            "speaker_notes": "开场",
            "source_refs": [],
        },
        {
            "index": 2,
            "layout": "diagram_focus",
            "title": "待删 SVG 图示页",
            "subtitle": "分治树",
            "bullets": ["拆解"],
            "visual_kind": "svg",
            "visual_id": "vis-s2",
            "visual_brief": "归并递归树",
            "visual_code": "",
            "visual_status": "placeholder",
            "speaker_notes": "图示",
            "source_refs": [],
        },
        {
            "index": 3,
            "layout": "content_bullets",
            "title": "纯文本总结页",
            "subtitle": "收尾要点",
            "bullets": ["保持纯文本，严禁被 SVG 篡改"],
            "visual_kind": "none",
            "visual_id": "",
            "visual_code": "",
            "visual_status": "none",
            "speaker_notes": "总结",
            "source_refs": [],
        },
    ]
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO forge_presentations (
                id, notebook_id, title, theme, difficulty, config_json, slides_json,
                slide_count, meta_json, source_ids_json, conversation_ids_json,
                revision, created_at, updated_at
            ) VALUES (?, ?, '移位校验PPT', 'academic_blue', 'default', '{}', ?, 3, '{}', ?, '[]', 1, ?, ?)
            """,
            (pres_id, nb_id, json.dumps(slides, ensure_ascii=False), json.dumps([sid]), now, now),
        )

    svg_started = threading.Event()
    svg_release = threading.Event()

    async def fake_llm(target, *, schema_name=None, **kw):
        assert schema_name == "forge_presentation_visual_svg"
        svg_started.set()
        while not svg_release.is_set():
            await asyncio.sleep(0.02)
        if fail_llm:
            raise WorkspaceError(502, "mock_svg_fail", "模拟 SVG 绘制失败")
        return ForgeLLMResult(
            text='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340"><rect width="80" height="40"/></svg>',
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-flash",
        )

    def delete_slide_2_mid_flight() -> None:
        assert svg_started.wait(5.0)
        shifted = [slides[0], {**slides[2], "index": 2}]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE forge_presentations SET slides_json = ?, slide_count = 2, updated_at = ? WHERE id = ? AND notebook_id = ?",
                (json.dumps(shifted, ensure_ascii=False), utc_now(), pres_id, nb_id),
            )
        svg_release.set()

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        t = threading.Thread(target=delete_slide_2_mid_flight, daemon=True)
        t.start()
        with ws.lease() as store:
            with pytest.raises(WorkspaceError) as exc_info:
                asyncio.run(
                    ppt_service.generate_presentation_slide_visual(
                        store, nb_id, pres_id, 2, fail_soft=True
                    )
                )
        t.join(timeout=5.0)

    assert exc_info.value.status == 404
    assert exc_info.value.code == "forge_slide_not_found"

    with ws.lease() as store, store.transaction(write=False) as conn:
        latest = ppt_service.get_presentation(conn, nb_id, pres_id)
    assert len(latest.slides) == 2
    plain = latest.slides[1]
    assert plain.title == "纯文本总结页"
    assert plain.visual_kind == "none"
    assert plain.visual_id == ""
    assert plain.visual_code == ""
    assert plain.visual_status == "none"


def test_j06_p1_2_direct_cold_start_compile_all_without_get_recovers_compiling_chapter(isolated_forge_env) -> None:
    """Cold-starting a brand new WorkspaceManager + ForgeJobManager and directly launching
    study_book_compile_all WITHOUT calling GET /forge/books MUST still recover orphaned
    'compiling' chapter 3 and compile ch3..ch5 so the book reaches 'completed'.
    """
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    book_id = "book-p1-2-direct"
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status, config_json, meta_json,
                source_ids_json, conversation_ids_json, revision, created_at, updated_at
            ) VALUES (?, ?, '冷启直编教材', '', 'standard', 'compiling', '{"widget_mode":"off"}', ?, ?, '[]', 1, ?, ?)
            """,
            (book_id, nb_id, json.dumps({"source_versions": {sid: 1}}), json.dumps([sid]), now, now),
        )
        for idx, st in [(1, "ready"), (2, "ready"), (3, "compiling"), (4, "pending"), (5, "pending")]:
            cid = f"p12-ch-{idx}"
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status, priority_flag,
                    estimated_minutes, key_concepts_json, error_message, compiled_model, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '掌握原理', ?, 'normal', 10, '["归并排序"]', '', '', 1, ?, ?)
                """,
                (cid, book_id, nb_id, idx, f"第 {idx} 章 归并排序", st, now, now),
            )
            if st == "ready":
                conn.execute(
                    """
                    INSERT INTO forge_book_blocks (
                        id, chapter_id, book_id, notebook_id, block_index, block_type, title,
                        content_json, source_refs_json, revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 1, 'concept', '既有正文', '{"markdown":"已编正文"}', '[]', 1, ?, ?)
                    """,
                    (f"p12-blk-{idx}", cid, book_id, nb_id, now, now),
                )

    compiled_calls = 0

    async def fake_llm(target, *, schema_name=None, **kw):
        nonlocal compiled_calls
        if schema_name == "forge_book_chapter_compile":
            compiled_calls += 1
            return ForgeLLMResult(
                text=_sample_book_chapter(f"冷启补编第 {compiled_calls} 次产出"),
                generation_mode="llm",
                provider_name="Mock",
                model="deepseek-flash",
            )
        raise AssertionError(f"Unexpected schema_name={schema_name}")

    async def run_direct_cold_job() -> dict[str, Any]:
        cold_ws = WorkspaceManager()
        cold_jobs = forge_jobs_mod.ForgeJobManager()
        try:
            started = cold_jobs.start_job(
                cold_ws,
                nb_id,
                ForgeJobCreateRequest(kind="study_book_compile_all", payload={"book_id": book_id}),
            )
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                cur = cold_jobs.get_job(nb_id, started.id)
                if cur.state in ("completed", "failed", "cancelled"):
                    return cur.model_dump()
                await asyncio.sleep(0.02)
            raise TimeoutError("Direct cold-start study_book_compile_all job did not finish")
        finally:
            await cold_jobs.aclose()
            cold_ws.close()

    with patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_llm):
        settled = asyncio.run(run_direct_cold_job())

    assert settled["state"] == "completed", settled
    assert compiled_calls == 3  # ch3 (recovered from compiling) + ch4 + ch5
    with ws.lease() as store, store.transaction(write=False) as conn:
        final_book = book_service.get_book_detail(conn, nb_id, book_id)
    assert final_book.status == "completed"
    assert [c.status for c in final_book.chapters] == ["ready"] * 5
    assert final_book.chapters[0].blocks[0].id == "p12-blk-1"
    assert final_book.chapters[1].blocks[0].id == "p12-blk-2"


def test_j04_p2_1_delete_html_artifact_during_refine_cancels_job_and_clears_retry(isolated_forge_env) -> None:
    """Deleting target interactive HTML artifact while interactive_html_refine is running
    MUST transition the ForgeJob to state='cancelled' (target deleted) and clear retry_request.
    """
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    art_id = "html-p2-1-victim"
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO forge_html_artifacts (
                id, notebook_id, title, page_type, depth, prompt,
                source_ids_json, conversation_ids_json, config_json,
                current_revision, current_html, meta_json, verification_json,
                created_at, updated_at
            ) VALUES (?, ?, '待删交互页', 'explainer', 'detailed', '讲解归并排序',
                      ?, '[]', '{"auto_verify":false}', 1, '<div>原网页</div>', '{}', '{}', ?, ?)
            """,
            (art_id, nb_id, json.dumps([sid]), now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_html_versions (
                id, artifact_id, notebook_id, revision, instruction, html_content,
                provider, model, verification_json, created_at
            ) VALUES ('hver-p2-1', ?, ?, 1, '初始版本', '<div>原网页</div>', 'Mock', 'deepseek-flash', '{}', ?)
            """,
            (art_id, nb_id, now),
        )

    refine_started = threading.Event()
    refine_release = threading.Event()

    async def fake_html_llm(target, **kw):
        refine_started.set()
        while not refine_release.is_set():
            await asyncio.sleep(0.02)
        return ForgeLLMResult(
            text=(
                "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><title>归并排序交互页</title></head>"
                "<body><main id='app'><h1>归并排序分治演示</h1><p>修订后交互网页内容，支持步进播放归并拆分与合并过程。</p>"
                "<button id='step-btn'>下一步</button></main></body></html>"
            ),
            generation_mode="llm",
            provider_name="Mock",
            model="deepseek-flash",
        )

    with (
        patch.object(html_service, "call_forge_llm_with_runtime", side_effect=fake_html_llm),
        patch.object(llm_bridge, "call_forge_llm_with_runtime", side_effect=fake_html_llm),
    ):
        with TestClient(app, base_url="http://127.0.0.1:8198") as client:
            start = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs",
                headers=WRITE_HEADERS,
                json={
                    "kind": "interactive_html_refine",
                    "payload": {
                        "asset_id": art_id,
                        "base_revision": 1,
                        "instruction": "增加动画按钮",
                        "auto_verify": False,
                    },
                },
            )
            assert start.status_code == 200, start.text
            job_id = start.json()["id"]
            assert refine_started.wait(5.0)

            del_res = client.delete(
                f"/api/v1/notebooks/{nb_id}/forge/html-artifacts/{art_id}",
                headers=WRITE_HEADERS,
            )
            assert del_res.status_code == 200
            refine_release.set()

            settled = _poll_job(client, nb_id, job_id)
            assert settled["state"] == "cancelled"
            assert "删除" in settled["stage_label"]
            retry_resp = client.post(
                f"/api/v1/notebooks/{nb_id}/forge/jobs/{job_id}/retry",
                headers=WRITE_HEADERS,
            )
            assert retry_resp.status_code == 409

    with ws.lease() as store, store.transaction(write=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM forge_html_artifacts WHERE id = ?", (art_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM forge_html_versions WHERE artifact_id = ?", (art_id,)).fetchone()[0] == 0


def test_j07_p2_2_queued_item_with_persisted_artifact_reconciles_immediately_on_cold_start(isolated_forge_env) -> None:
    """When a persisted artifact already exists for a batch item still in 'queued' status,
    cold-start recover_interrupted_forge_batches MUST reconcile it immediately and auto-complete
    the batch if all items are done.
    """
    ws, nb_id, sid = isolated_forge_env
    now = utc_now()
    batch_single = "fbatch_p2_2_single"
    batch_partial = "fbatch_p2_2_partial"

    with ws.lease() as store, store.transaction(write=True) as conn:
        # Batch A (1 item, queued + artifact persisted) -> cold start immediately finalizes to 'completed'
        conn.execute(
            """
            INSERT INTO forge_batch_jobs (
                id, notebook_id, kind, title, split_mode, shared_payload_json,
                status, total_items, completed_items, failed_items, concurrency,
                error_message, created_at, updated_at, finished_at
            ) VALUES (?, ?, 'report', 'P2-2单子项冷启对账', 'per_scope',
                      '{"scope_validated":true,"allow_free_generation":false}', 'queued', 1, 0, 0, 1, '', ?, ?, NULL)
            """,
            (batch_single, nb_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES ('p22-s-0', ?, 0, '范围A', '{"title":"范围A报告","preset":"core_keypoints","source_ids":["s"],"allow_free_generation":false}',
                      'queued', NULL, NULL, NULL, NULL, '', 0, ?, ?)
            """,
            (batch_single, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_assets (
                id, notebook_id, kind, title, difficulty, generation_mode,
                config_json, content_markdown, meta_json, source_ids_json, conversation_ids_json,
                parent_asset_id, revision, created_at, updated_at
            ) VALUES ('rep-p22-s0', ?, 'report', '范围A报告', 'default', 'llm', '{}', '# 已落库A',
                      '{"batch_id":"fbatch_p2_2_single","batch_item_id":"p22-s-0"}', ?, '[]', NULL, 1, ?, ?)
            """,
            (nb_id, json.dumps([sid]), now, now),
        )

        # Batch B (2 items, paused_error, item0 queued + artifact persisted, item1 queued not persisted)
        conn.execute(
            """
            INSERT INTO forge_batch_jobs (
                id, notebook_id, kind, title, split_mode, shared_payload_json,
                status, total_items, completed_items, failed_items, concurrency,
                error_message, created_at, updated_at, finished_at
            ) VALUES (?, ?, 'report', 'P2-2部分对账', 'per_scope',
                      '{"scope_validated":true,"allow_free_generation":false}', 'paused_error', 2, 0, 0, 1,
                      '服务重启中断，可点击继续/重试剩余项', ?, ?, NULL)
            """,
            (batch_partial, nb_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES ('p22-p-0', ?, 0, '范围B0', '{"title":"范围B0报告","preset":"core_keypoints","source_ids":["s"],"allow_free_generation":false}',
                      'queued', NULL, NULL, NULL, NULL, '', 0, ?, ?)
            """,
            (batch_partial, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_batch_items (
                id, batch_id, item_index, label, payload_json, status,
                result_id, result_kind, result_title, result_count, error_message, attempts, created_at, updated_at
            ) VALUES ('p22-p-1', ?, 1, '范围B1', '{"title":"范围B1报告","preset":"core_keypoints","source_ids":["s"],"allow_free_generation":false}',
                      'queued', NULL, NULL, NULL, NULL, '', 0, ?, ?)
            """,
            (batch_partial, now, now),
        )
        conn.execute(
            """
            INSERT INTO forge_assets (
                id, notebook_id, kind, title, difficulty, generation_mode,
                config_json, content_markdown, meta_json, source_ids_json, conversation_ids_json,
                parent_asset_id, revision, created_at, updated_at
            ) VALUES ('rep-p22-p0', ?, 'report', '范围B0报告', 'default', 'llm', '{}', '# 已落库B0',
                      '{"batch_id":"fbatch_p2_2_partial","batch_item_id":"p22-p-0"}', ?, '[]', NULL, 1, ?, ?)
            """,
            (nb_id, json.dumps([sid]), now, now),
        )

    with TestClient(app, base_url="http://127.0.0.1:8198") as client:
        bs = client.get(f"/api/v1/notebooks/{nb_id}/forge/batches/{batch_single}").json()
        assert bs["status"] == "completed"
        assert bs["completed_items"] == 1
        assert bs["items"][0]["status"] == "completed"
        assert bs["items"][0]["result_id"] == "rep-p22-s0"
        assert bs["finished_at"] is not None

        bp = client.get(f"/api/v1/notebooks/{nb_id}/forge/batches/{batch_partial}").json()
        assert bp["status"] == "paused_error"
        assert bp["completed_items"] == 1
        assert bp["items"][0]["status"] == "completed"
        assert bp["items"][0]["result_id"] == "rep-p22-p0"
        assert bp["items"][1]["status"] == "queued"




