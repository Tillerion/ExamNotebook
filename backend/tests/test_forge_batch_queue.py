"""Offline regression & security tests for Forge P2 persistent serial batch queue."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app import app
from backend.cloud.routes import permitted
from backend.workspace.common import WorkspaceError
from backend.workspace.db import MIGRATIONS, WorkspaceStore, utc_now
from backend.workspace.forge import batch_service, jobs
from backend.workspace.forge.flashcard_service import create_flashcard
from backend.workspace.forge.llm_bridge import ForgeRuntimeTarget
from backend.workspace.forge.models import (
    FlashcardCreateRequest,
    FlashcardResponse,
    ForgeAssetResponse,
    ForgeEvidenceCoverageRequest,
    QuizSessionResponse,
)
from backend.workspace.providers.registry import ProviderModelEntry, ProviderRuntimeConfig


ACTION_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


def _fake_runtime(
    *,
    provider_id: str = "prov-mock-batch",
    model_id: str = "mock-flash-lite",
) -> ForgeRuntimeTarget:
    cfg = ProviderRuntimeConfig(
        id=provider_id,
        preset_id="deepseek",
        name="Mock Batch Provider",
        protocol="openai_compat",
        base_url="https://mock.invalid/v1",
        api_key="sk-secret-never-store-1234567890",
        enabled=True,
        models=[ProviderModelEntry(id=model_id, display_name="Mock Flash Lite", enabled=True)],
    )
    return ForgeRuntimeTarget(
        kind="hub",
        cfg=cfg,
        model_id=model_id,
        reasoning_effort="medium",
        display_label="Mock Flash Lite",
    )


def _seed_notebook(store: WorkspaceStore, notebook_id: str, title: str) -> None:
    now = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
            "VALUES (?, ?, '', 0, ?, ?)",
            (notebook_id, title, now, now),
        )


def _seed_ready_source(
    store: WorkspaceStore,
    notebook_id: str,
    source_id: str,
    filename: str,
    *,
    index_status: str = "ready",
    outline: list[dict[str, Any]] | None = None,
) -> None:
    now = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO sources (
                id, notebook_id, filename, kind, mime, size, sha256, storage_key, version,
                index_status, created_at
            ) VALUES (?, ?, ?, 'pdf', 'application/pdf', 1200, ?, ?, 1, ?, ?)
            """,
            (
                source_id,
                notebook_id,
                filename,
                f"sha-{source_id}",
                f"{notebook_id}/{source_id}_{filename}",
                index_status,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO source_chunks (
                id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text
            ) VALUES (?, ?, ?, 1, 1, 1, '{"page": 1}', ?)
            """,
            (f"chk-{source_id}-1", notebook_id, source_id, f"{filename} 核心知识点正文"),
        )
        if outline is not None:
            conn.execute(
                """
                INSERT INTO source_outlines (
                    source_id, notebook_id, source_version, index_version, outline_json, updated_at
                ) VALUES (?, ?, 1, 1, ?, ?)
                """,
                (source_id, notebook_id, json.dumps(outline, ensure_ascii=False), now),
            )


def _seed_study_book(
    store: WorkspaceStore,
    notebook_id: str,
    book_id: str,
    title: str,
    chapters: list[tuple[str, str]],
) -> None:
    now = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            """
            INSERT INTO forge_books (
                id, notebook_id, title, subtitle, depth_preset, status,
                config_json, meta_json, source_ids_json, conversation_ids_json,
                revision, created_at, updated_at
            ) VALUES (?, ?, ?, '', 'standard', 'active', '{}', '{}', '[]', '[]', 1, ?, ?)
            """,
            (book_id, notebook_id, title, now, now),
        )
        for idx, (ch_title, ch_status) in enumerate(chapters, start=1):
            conn.execute(
                """
                INSERT INTO forge_book_chapters (
                    id, book_id, notebook_id, chapter_index, title, goal, status,
                    priority_flag, estimated_minutes, key_concepts_json,
                    error_message, compiled_model, revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '', ?, 'normal', 10, '[]', '', '', 1, ?, ?)
                """,
                (f"{book_id}-ch-{idx}", book_id, notebook_id, idx, ch_title, ch_status, now, now),
            )


def _poll_batch_until_settled(
    client: TestClient,
    notebook_id: str,
    batch_id: str,
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/notebooks/{notebook_id}/forge/batches/{batch_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last["status"] not in ("queued", "running"):
            return last
        time.sleep(0.02)
    raise AssertionError(f"Batch {batch_id} did not settle in time; last={last}")


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    local_dir = tmp_path / "localappdata"
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(local_dir))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        ws = app.state.workspace
        assert ws is not None
        actual_path = Path(ws.settings()["path"]).resolve()
        assert str(actual_path).startswith(str(tmp_path.resolve()))
        with ws.lease() as store:
            _seed_notebook(store, "nb-a", "数据库系统")
            _seed_notebook(store, "nb-b", "操作系统")
            for idx in range(1, 4):
                _seed_ready_source(store, "nb-a", f"src-a-{idx}", f"训练卷{idx}.pdf")
            _seed_ready_source(store, "nb-b", "src-b-1", "操作系统真题.pdf")
        yield client, ws


@pytest.mark.parametrize("kind", ["quiz", "exam_paper", "flashcards", "report"])
@pytest.mark.parametrize("flag", ["true", 1, "false", 0, None])
def test_batch_rejects_non_boolean_before_scope_expansion(isolated_client, kind, flag):
    client, ws = isolated_client
    with (
        patch.object(batch_service, "ready_forge_sources", wraps=batch_service.ready_forge_sources) as sources,
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()) as runtime,
        patch.object(batch_service.ForgeBatchManager, "_spawn_batch_runner") as spawn,
    ):
        for selection in ({}, {"source_ids": []}, {"source_ids": ["src-a-1"]},
                          {"split_mode": "per_source", "source_ids": ["src-a-1"]}):
            response = client.post("/api/v1/notebooks/nb-a/forge/batches", headers=ACTION_HEADERS, json={
                "kind": kind, "split_mode": "per_scope", "scopes": ["第一章"], **selection,
                "shared_config": {"allow_free_generation": flag},
            })
            assert response.status_code == 422, response.text
            assert "allow_free_generation" in response.text
        sources.assert_not_called()
        runtime.assert_not_called()
        spawn.assert_not_called()
        with ws.lease() as store, store.transaction() as conn:
            for table in ("forge_batch_jobs", "forge_batch_items"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("route, body", [
    ("batches", {"kind": "report", "split_mode": "per_scope", "scopes": ["第一章"]}),
    ("jobs", {"kind": "report"}), ("reports", {}), ("evidence-coverage", {}),
])
def test_scope_suggestion_query_is_not_a_generation_selection(isolated_client, route, body):
    client, _ = isolated_client
    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service.ForgeBatchManager, "_spawn_batch_runner") as spawn,
    ):
        result = client.post(f"/api/v1/notebooks/nb-a/forge/{route}?source_ids=src-a-1",
                             headers=ACTION_HEADERS, json=body)
        assert result.status_code == 422 and "source_ids" in result.text
        spawn.assert_not_called()


@pytest.mark.parametrize("kind", ["report", "quiz", "flashcards", "exam_paper"])
def test_misplaced_scope_never_defaults_to_whole_course(isolated_client, kind):
    client, ws = isolated_client
    forge = "/api/v1/notebooks/nb-a/forge"
    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service.ForgeBatchManager, "_spawn_batch_runner") as spawn,
        patch.object(batch_service, "ready_forge_sources", wraps=batch_service.ready_forge_sources) as sources,
        patch.object(jobs.ForgeJobManager, "start_job") as start,
    ):
        for misplaced in (
            {"payload": {"source_ids": []}}, {"payload": {"source_ids": ["src-a-1"]}},
            {"allow_free_generation": True}, {"shared_config": {"source_ids": []}},
            {"conversation_ids": []}, {"shared_config": {"conversation_ids": ["chat"]}},
            {"payload": {"allow_free_generation": True}}, {"selected_source_ids": []}, {"pin_source_ids": []},
            {"source_ids": ["src-a-1"], "payload": {"source_ids": ["src-a-2"]}},
            {"source_ids": ["src-a-1"], "shared_config": {"payload": {"source_ids": []}}},
        ):
            result = client.post(f"{forge}/batches", headers=ACTION_HEADERS, json={
                "kind": kind, "split_mode": "per_scope", "scopes": ["第一章"], **misplaced,
            })
            assert result.status_code == 422
        spawn.assert_not_called()
        sources.assert_not_called()
        for misplaced in (
            {"allow_free_generation": True}, {"source_ids": []}, {"shared_config": {"source_ids": []}},
            {"payload": {"shared_config": {"source_ids": ["src-a-1"]}}},
            {"payload": {"source_ids": ["src-a-1"], "payload": {"conversation_ids": []}}},
        ):
            result = client.post(f"{forge}/jobs", headers=ACTION_HEADERS, json={"kind": kind, **misplaced})
            assert result.status_code == 422
        start.assert_not_called()
        with ws.lease() as store, store.transaction() as conn:
            for table in ("forge_batch_jobs", "forge_batch_items", "forge_assets"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("kind", [
    "report", "quiz", "flashcards", "exam_paper", "interactive_html", "mindmap",
    "presentation", "audio_overview", "study_book_outline",
])
def test_single_and_saved_job_reject_misplaced_scope_only(kind):
    options = {"payload": {"client_version": 2}, "shared_config": {"extra": True}}
    request = jobs._parse_job_payload(kind, options)
    assert "source_ids" not in request.model_fields_set
    for key, value in (("source_ids", []), ("conversation_ids", ["chat"]), ("allow_free_generation", True)):
        for envelope in ("payload", "shared_config"):
            wrong = {envelope: {key: value}, "source_ids": ["src-a-1"]}
            with pytest.raises(WorkspaceError) as exc:
                jobs._parse_job_payload(kind, wrong)
            assert exc.value.status == 422 and key in exc.value.message
            with pytest.raises(ValidationError, match=key):
                ForgeEvidenceCoverageRequest.model_validate(wrong)


@pytest.mark.parametrize("kind", [
    "quiz", "exam_paper", "flashcards", "report", "mindmap", "interactive_html",
    "presentation", "audio_overview", "study_book_outline",
])
def test_forge_job_payload_requires_real_boolean(kind):
    for flag in (True, False):
        req = jobs._parse_job_payload(kind, {"allow_free_generation": flag})
        assert req.allow_free_generation is flag
    for flag in ("true", 1, "false", 0, None):
        with pytest.raises(WorkspaceError) as exc:
            jobs._parse_job_payload(kind, {"allow_free_generation": flag})
        assert exc.value.status == 422
        assert "allow_free_generation" in exc.value.message


def test_coverage_requires_real_boolean():
    for flag in (True, False):
        assert ForgeEvidenceCoverageRequest(allow_free_generation=flag).allow_free_generation is flag
    for flag in ("true", 1, "false", 0, None):
        with pytest.raises(ValidationError):
            ForgeEvidenceCoverageRequest(allow_free_generation=flag)


@pytest.mark.parametrize("kind", ["quiz", "exam_paper", "flashcards", "report"])
def test_batch_scope_preserves_omitted_empty_and_explicit_selection(isolated_client, kind):
    client, ws = isolated_client
    url = "/api/v1/notebooks/nb-a/forge/batches"

    def submit(**options):
        return client.post(url, headers=ACTION_HEADERS, json={
            "kind": kind, "split_mode": "per_scope", "scopes": ["第一章"], **options,
        })

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service.ForgeBatchManager, "_spawn_batch_runner") as spawn,
    ):
        assert submit(source_ids=[]).status_code == 422
        assert submit(source_ids=[" "]).status_code == 422
        assert submit(source_ids=[], shared_config={"allow_free_generation": "false"}).status_code == 422
        for mode in ("per_source", "per_scope"):
            assert submit(split_mode=mode, source_ids=["src-a-1", "src-b-1"]).status_code == 422
            assert submit(split_mode=mode, source_ids=["src-b-1"],
                          shared_config={"allow_free_generation": True}).status_code == 422
        spawn.assert_not_called()
        all_ids = ["src-a-1", "src-a-2", "src-a-3"]
        for options, expected in (
            ({}, all_ids), ({"source_ids": all_ids}, all_ids), ({"source_ids": ["src-a-2"]}, ["src-a-2"]),
            ({"source_ids": [], "shared_config": {"allow_free_generation": True}}, []),
            ({"shared_config": {"allow_free_generation": True}}, []),
            ({"shared_config": {"allow_free_generation": False}}, all_ids),
            ({"source_ids": ["src-a-2"], "shared_config": {"allow_free_generation": True}}, ["src-a-2"]),
        ):
            result = submit(**options)
            assert result.status_code == 201, result.text
            assert sorted(result.json()["items"][0]["source_ids"]) == expected
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE source_chunks SET index_version = 999 WHERE source_id = 'src-a-2'")
        assert submit(source_ids=all_ids).status_code == 422
        assert submit(source_ids=all_ids, shared_config={"allow_free_generation": True}).status_code == 422
        assert spawn.call_count == 7


# Capture the real signature before patching the class method. AsyncMock
# records the explicit arguments without the bound manager instance.
_EXECUTE_ITEM = inspect.signature(batch_service.ForgeBatchManager._execute_single_item)


def _execution_args(call):
    return _EXECUTE_ITEM.bind(None, *call.args, **call.kwargs).arguments


@pytest.mark.parametrize("single", [True, False])
@pytest.mark.parametrize("free", [True, False])
def test_batch_retry_checks_saved_scope_before_requeue(isolated_client, single, free):
    client, ws = isolated_client
    url = "/api/v1/notebooks/nb-a/forge/batches"
    runner = batch_service.ForgeBatchManager
    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(runner, "_execute_single_item", side_effect=WorkspaceError(502, "mock", "保留失败")) as run,
    ):
        created = client.post(url, headers=ACTION_HEADERS, json={
            "kind": "report", "split_mode": "per_scope", "scopes": ["第一章"],
            "shared_config": {"allow_free_generation": free},
        }).json()
        bid = created["id"]
        item = _poll_batch_until_settled(client, "nb-a", bid)["items"][0]
        assert item["status"] == "failed"
        body = {"item_id": item["id"]} if single else {}
        with ws.lease() as store, store.transaction() as conn:
            shared = json.loads(conn.execute("SELECT shared_payload_json FROM forge_batch_jobs WHERE id=?", (bid,)).fetchone()[0])
            payload = json.loads(conn.execute("SELECT payload_json FROM forge_batch_items WHERE batch_id=?", (bid,)).fetchone()[0])
        assert payload["allow_free_generation"] is shared["allow_free_generation"] is free
        assert sorted(payload["source_ids"]) == ([] if free else ["src-a-1", "src-a-2", "src-a-3"])

        def save(config, child):
            with ws.lease() as store, store.transaction(write=True) as conn:
                conn.execute("UPDATE forge_batch_jobs SET shared_payload_json=? WHERE id=?", (json.dumps(config), bid))
                conn.execute("UPDATE forge_batch_items SET payload_json=? WHERE batch_id=?", (json.dumps(child), bid))

        with patch.object(runner, "_spawn_batch_runner") as spawn:
            for override in ({"source_ids": []}, {"shared_config": {"allow_free_generation": True}},
                             {"payload": {"source_ids": []}}):
                response = client.post(f"{url}/{bid}/retry", headers=ACTION_HEADERS, json={**body, **override})
                assert response.status_code == 422
            for flag in ("true", 1):
                # Older builds persisted the raw flag alongside a coerced, auto-expanded child.
                save({**shared, "allow_free_generation": flag},
                     {**payload, "allow_free_generation": True, "source_ids": ["src-a-1", "src-a-2"]})
                assert client.post(f"{url}/{bid}/retry", headers=ACTION_HEADERS, json=body).status_code == 422
            for invalid in ({"allow_free_generation": 1}, {"allow_free_generation": not free}, {"source_ids": None},
                            {"payload": {"source_ids": []}}, {"shared_config": {"conversation_ids": ["chat"]}}):
                save(shared, {**payload, **invalid})
                assert client.post(f"{url}/{bid}/retry", headers=ACTION_HEADERS, json=body).status_code == 422
            for invalid in ({"source_ids": []}, {"conversation_ids": []}, {"payload": {"source_ids": []}}):
                save({**shared, **invalid}, payload)
                assert client.post(f"{url}/{bid}/retry", headers=ACTION_HEADERS, json=body).status_code == 422
            spawn.assert_not_called()
            save(shared, payload)
            assert client.get(f"{url}/{bid}").json()["items"][0] == item
        run.side_effect = None
        run.return_value = ("report-1", "report", "第一章", 1)
        assert client.post(f"{url}/{bid}/retry", headers=ACTION_HEADERS, json=body).status_code == 200
        assert _poll_batch_until_settled(client, "nb-a", bid)["status"] == "completed"
        assert run.await_count == 2
        assert _execution_args(run.await_args)["payload_dict"] == payload


@pytest.mark.parametrize("kind", ["report", "quiz", "flashcards", "exam_paper"])
@pytest.mark.parametrize("single", [True, False])
def test_legacy_retry_confirms_saved_targets_before_requeue(isolated_client, kind, single):
    client, ws = isolated_client
    url = "/api/v1/notebooks/nb-a/forge/batches"
    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service.ForgeBatchManager, "_execute_single_item",
                     side_effect=WorkspaceError(502, "mock", "模拟失败")) as run,
    ):
        created = client.post(url, headers=ACTION_HEADERS, json={
            "kind": kind, "split_mode": "per_scope", "scopes": ["甲", "乙", "丙"],
            "source_ids": ["src-a-2", "src-a-1"],
        }).json()
        bid = created["id"]
        detail = f"{url}/{bid}"
        settled = _poll_batch_until_settled(client, "nb-a", bid)
        assert not settled.get("needs_retry_confirmation")
        first, second, third = settled["items"]
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute("UPDATE forge_batch_jobs SET shared_payload_json='{}' WHERE id=?", (bid,))
            conn.execute("UPDATE forge_batch_items SET status='completed' WHERE id=?", (first["id"],))
            conn.execute("UPDATE forge_batch_items SET status='queued' WHERE id=?", (third["id"],))
        before = client.get(detail).json()
        target = {"item_id": second["id"]} if single else {}
        params = {"preview_retry": True, **target}
        with patch.object(batch_service.ForgeBatchManager, "_spawn_batch_runner") as spawn:
            assert client.post(detail + "/retry", headers=ACTION_HEADERS, json=target).status_code == 409
            assert before["needs_retry_confirmation"]
            preview = client.get(detail, params=params).json()["retry_preview"]
            assert [i["label"] for i in preview["items"]] == (["乙"] if single else ["乙", "丙"])
            for item in preview["items"]:
                assert item["filenames"] == ["训练卷2.pdf", "训练卷1.pdf"]
            assert client.get(detail).json() == before
            other = {} if single else {"item_id": second["id"]}
            confirmed = {"confirmation": preview["confirmation"]}
            assert client.post(detail + "/retry", headers=ACTION_HEADERS, json={**other, **confirmed}).status_code == 409
            with ws.lease() as store, store.transaction(write=True) as conn:
                conn.execute("UPDATE sources SET filename='新名称.pdf' WHERE id='src-a-1'")
            assert client.post(detail + "/retry", headers=ACTION_HEADERS, json={**target, **confirmed}).status_code == 409
            preview = client.get(detail, params=params).json()["retry_preview"]
            with ws.lease() as store, store.transaction(write=True) as conn:
                conn.execute("UPDATE sources SET index_status='failed' WHERE id='src-a-2'")
            body = {**target, "confirmation": preview["confirmation"]}
            assert client.post(detail + "/retry", headers=ACTION_HEADERS, json=body).status_code == 422
            assert client.get(detail, params=params).status_code == 422
            assert client.get(detail).json() == before
            spawn.assert_not_called()
        with ws.lease() as store:
            with store.transaction(write=True) as conn:
                conn.execute("UPDATE sources SET index_status='ready' WHERE id='src-a-2'")
            _seed_ready_source(store, "nb-a", "later", "后来新增.pdf")
        run.reset_mock()
        run.side_effect = None
        run.return_value = ("result", kind, "结果", 1)
        assert client.post(detail + "/retry", headers=ACTION_HEADERS, json=body).status_code == 200
        _poll_batch_until_settled(client, "nb-a", bid)
        assert run.await_count == (1 if single else 2)
        for call in run.await_args_list:
            args = _execution_args(call)
            assert args["payload_dict"]["source_ids"] == ["src-a-2", "src-a-1"]
            assert args["payload_dict"]["conversation_ids"] == []
            assert args["confirmed_sources"] == {
                "src-a-2": ("训练卷2.pdf", 1), "src-a-1": ("新名称.pdf", 1),
            }


@pytest.mark.parametrize("kind, entry", [
    ("report", "create_report"), ("quiz", "create_quiz_session"),
    ("flashcards", "generate_flashcards_batch"), ("exam_paper", "create_exam_paper"),
])
@pytest.mark.parametrize("single", [True, False])
def test_legacy_retry_rechecks_version_at_evidence_read(isolated_client, kind, entry, single):
    client, ws = isolated_client
    url = "/api/v1/notebooks/nb-a/forge/batches"
    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service.ForgeBatchManager, "_execute_single_item",
                     side_effect=WorkspaceError(502, "mock", "模拟失败")),
    ):
        bid = client.post(url, headers=ACTION_HEADERS, json={
            "kind": kind, "split_mode": "per_scope", "scopes": ["甲", "乙"], "source_ids": ["src-a-1"],
        }).json()["id"]
        first, second = _poll_batch_until_settled(client, "nb-a", bid)["items"]
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_batch_jobs SET shared_payload_json='{}' WHERE id=?", (bid,))
        conn.execute("UPDATE forge_batch_items SET status='completed' WHERE id=?", (first["id"],))
    detail = f"{url}/{bid}"
    target = {"item_id": second["id"]} if single else {}
    params = {"preview_retry": True, **target}
    preview = client.get(detail, params=params).json()["retry_preview"]
    body = {**target, "confirmation": preview["confirmation"]}
    generate = getattr(batch_service, entry)

    async def replace_before_read(store, *args, **kwargs):
        # Even a scheduler-side check just before calling the service is too early.
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE sources SET version=2 WHERE id='src-a-1'")
            conn.execute("UPDATE source_chunks SET source_version=2, text='未经确认的新稿' WHERE source_id='src-a-1'")
        return await generate(store, *args, **kwargs)

    with patch.object(batch_service, entry, side_effect=replace_before_read):
        assert client.post(detail + "/retry", headers=ACTION_HEADERS, json=body).status_code == 200
        done, failed = _poll_batch_until_settled(client, "nb-a", bid)["items"]
    assert done["status"] == "completed" and done["attempts"] == first["attempts"]
    assert failed["status"] == "failed" and "重新预览并确认" in failed["error_message"]
    assert client.post(detail + "/retry", headers=ACTION_HEADERS, json=body).status_code == 409
    renewed = client.get(detail, params=params).json()["retry_preview"]
    assert renewed["confirmation"] != preview["confirmation"]
    assert [x["id"] for x in renewed["items"]] == [second["id"]]
    assert renewed["items"][0]["versions"] == [2]


def test_legacy_retry_reads_only_confirmed_scope_in_one_snapshot(isolated_client):
    from backend.workspace.forge import grounding

    _, ws = isolated_client
    confirmed = {"src-a-1": ("训练卷1.pdf", 1)}
    ready = grounding.ready_forge_sources
    with ws.lease() as store, store.transaction() as conn:
        def replace_after_check(*args, **kwargs):
            rows = ready(*args, **kwargs)
            with store.transaction(write=True) as writer:
                writer.execute("UPDATE sources SET version=2 WHERE id='src-a-1'")
                writer.execute("UPDATE source_chunks SET source_version=2, text='新稿' WHERE source_id='src-a-1'")
            return rows

        with patch.object(grounding, "ready_forge_sources", side_effect=replace_after_check):
            bundle = grounding.collect_course_evidence(
                conn, "nb-a", source_ids=["src-a-1"], confirmed_sources=confirmed,
            )
        assert [chunk.text for chunk in bundle.chunks] == ["训练卷1.pdf 核心知识点正文"]
        for ids, chats in [(None, []), (["src-a-2"], []), (["src-a-1"], ["other"])]:
            with pytest.raises(WorkspaceError, match="重新预览并确认"):
                grounding.collect_course_evidence(
                    conn, "nb-a", source_ids=ids, conversation_ids=chats, confirmed_sources=confirmed,
                )


def test_legacy_queued_retry_cannot_replay_after_restart(isolated_client):
    from backend.workspace.forge.models import ForgeBatchCreateRequest

    _, ws = isolated_client
    with (
        ws.lease() as store,
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service.ForgeBatchManager, "_spawn_batch_runner"),
    ):
        mgr = batch_service.ForgeBatchManager()
        bid = mgr.create_batch(ws, "nb-a", ForgeBatchCreateRequest(
            kind="report", split_mode="per_scope", scopes=["甲"], source_ids=["src-a-1"],
        )).id
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE forge_batch_jobs SET shared_payload_json='{}' WHERE id=?", (bid,))
        # Simulate two shutdowns before the first attempt starts. The child stays queued.
        resumed = batch_service.ForgeBatchManager()
        old = resumed.get_batch(store, "nb-a", bid, preview_retry=True).retry_preview
        resumed.retry_batch(ws, "nb-a", bid, confirmation=old.confirmation)
        restarted = batch_service.ForgeBatchManager()
        fresh = restarted.get_batch(store, "nb-a", bid, preview_retry=True).retry_preview
        assert fresh.confirmation != old.confirmation
        with pytest.raises(WorkspaceError, match="重新核对"):
            restarted.retry_batch(ws, "nb-a", bid, confirmation=old.confirmation)
        # A preview left open across a clean restart must expire even if no row changed.
        reopened = batch_service.ForgeBatchManager()
        with pytest.raises(WorkspaceError, match="重新核对"):
            reopened.retry_batch(ws, "nb-a", bid, confirmation=fresh.confirmation)
        current = reopened.get_batch(store, "nb-a", bid, preview_retry=True).retry_preview
        reopened.retry_batch(ws, "nb-a", bid, confirmation=current.confirmation)


def test_schema_migration_adds_batch_tables_and_preserves_existing(tmp_path: Path) -> None:
    assert MIGRATIONS[-1][0] >= 38
    store = WorkspaceStore(tmp_path / "ws-schema")
    store.initialize()
    with store.transaction(write=False) as conn:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "forge_batch_jobs" in tables
        assert "forge_batch_items" in tables
        cols_jobs = {r[1] for r in conn.execute("PRAGMA table_info(forge_batch_jobs)").fetchall()}
        cols_items = {r[1] for r in conn.execute("PRAGMA table_info(forge_batch_items)").fetchall()}
        assert {
            "id", "notebook_id", "kind", "title", "split_mode", "shared_payload_json",
            "status", "total_items", "completed_items", "failed_items", "concurrency",
            "error_message", "created_at", "updated_at", "finished_at",
        }.issubset(cols_jobs)
        assert {
            "id", "batch_id", "item_index", "label", "payload_json", "status",
            "result_id", "result_kind", "result_title", "result_count",
            "error_message", "attempts", "created_at", "updated_at",
        }.issubset(cols_items)


def test_per_source_all_four_kinds_and_exam_forces_single_paper(isolated_client) -> None:
    client, ws = isolated_client
    captured_quiz_reqs: list[Any] = []
    captured_fc_reqs: list[Any] = []
    captured_report_reqs: list[Any] = []
    captured_exam_reqs: list[Any] = []

    async def fake_quiz(store, notebook_id, req, **_kw):
        captured_quiz_reqs.append(req)
        now = utc_now()
        qid = f"quiz-{len(captured_quiz_reqs)}"
        return QuizSessionResponse(
            id=qid,
            notebook_id=notebook_id,
            title=req.title or f"Quiz {len(captured_quiz_reqs)}",
            mode=req.mode,
            difficulty="default",
            generation_mode="llm",
            config={},
            questions=[],
            answers={},
            score=None,
            total_count=12,
            correct_count=0,
            status="in_progress",
            source_ids=list(req.source_ids or []),
            created_at=now,
            updated_at=now,
        )

    async def fake_flashcards(store, notebook_id, req, **_kw):
        from backend.workspace.forge.flashcard_service import _card_front_digest

        captured_fc_reqs.append(req)
        idx = len(captured_fc_reqs)
        with store.transaction(write=True) as conn:
            card = create_flashcard(
                conn,
                notebook_id,
                FlashcardCreateRequest(
                    card_type="qa",
                    front=f"Q-{idx}",
                    back="A",
                    tags=["原有标签"],
                ),
            )
            _kw["on_batch_write"](conn, [card], frozenset({_card_front_digest(card.front)}), True)
        return [card]

    async def fake_report(store, notebook_id, req, **_kw):
        captured_report_reqs.append(req)
        now = utc_now()
        return ForgeAssetResponse(
            id=f"rep-{len(captured_report_reqs)}",
            notebook_id=notebook_id,
            kind="report",
            title=req.title or "报告",
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# 报告",
            meta={},
            source_ids=list(req.source_ids or []),
            conversation_ids=[],
            revision=1,
            created_at=now,
            updated_at=now,
        )

    async def fake_exam(store, notebook_id, req, **_kw):
        captured_exam_reqs.append(req)
        now = utc_now()
        return ForgeAssetResponse(
            id=f"exam-{len(captured_exam_reqs)}",
            notebook_id=notebook_id,
            kind="exam_paper",
            title=req.title or "模拟卷",
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# 试卷",
            meta={},
            source_ids=list(req.source_ids or []),
            conversation_ids=[],
            revision=1,
            created_at=now,
            updated_at=now,
        )

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_quiz_session", side_effect=fake_quiz),
        patch.object(batch_service, "generate_flashcards_batch", side_effect=fake_flashcards),
        patch.object(batch_service, "create_report", side_effect=fake_report),
        patch.object(batch_service, "create_exam_paper", side_effect=fake_exam),
    ):
        # 1. Quiz per_source with count_mode=auto
        r_quiz = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "quiz",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2", "src-a-3"],
                "title_template": "{{来源名}} · 原卷测验",
                "shared_config": {
                    "mode": "instant",
                    "count_mode": "auto",
                    "auto_strategy": "follow_source",
                    "max_total_count": 50,
                    "creativity_level": 1,
                },
            },
        )
        assert r_quiz.status_code == 201
        done_quiz = _poll_batch_until_settled(client, "nb-a", r_quiz.json()["id"])
        assert done_quiz["status"] == "completed"
        assert done_quiz["completed_items"] == 3
        assert len(captured_quiz_reqs) == 3
        assert [r.source_ids for r in captured_quiz_reqs] == [["src-a-1"], ["src-a-2"], ["src-a-3"]]
        assert all(r.count_mode == "auto" and r.auto_strategy == "follow_source" for r in captured_quiz_reqs)
        assert [r.title for r in captured_quiz_reqs] == [
            "训练卷1 · 原卷测验",
            "训练卷2 · 原卷测验",
            "训练卷3 · 原卷测验",
        ]

        # 2. Flashcards per_source (auto tag label)
        r_fc = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "flashcards",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2"],
                "shared_config": {"count_mode": "auto", "focus_tags": ["core_keypoints"]},
            },
        )
        assert r_fc.status_code == 201
        done_fc = _poll_batch_until_settled(client, "nb-a", r_fc.json()["id"])
        assert done_fc["status"] == "completed"
        assert "训练卷1" in captured_fc_reqs[0].focus_tags
        first_card_id = done_fc["items"][0]["result_id"]
        with ws.lease() as store:
            with store.transaction(write=False) as conn:
                tags = json.loads(
                    conn.execute(
                        "SELECT tags_json FROM forge_flashcards WHERE id = ?",
                        (first_card_id,),
                    ).fetchone()[0]
                )
        assert "训练卷1" in tags

        # 3. Report per_source
        r_rep = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2"],
                "shared_config": {"preset": "formula_cheatsheet"},
            },
        )
        assert r_rep.status_code == 201
        done_rep = _poll_batch_until_settled(client, "nb-a", r_rep.json()["id"])
        assert done_rep["status"] == "completed"
        assert len(captured_report_reqs) == 2

        # 4. ExamPaper per_source: forces paper_count=1 even if caller attempts paper_count=8
        r_exam = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "exam_paper",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2"],
                "shared_config": {"paper_count": 8, "exam_style": "standard"},
            },
        )
        assert r_exam.status_code == 201
        done_exam = _poll_batch_until_settled(client, "nb-a", r_exam.json()["id"])
        assert done_exam["status"] == "completed"
        assert len(captured_exam_reqs) == 2
        assert all(req.paper_count == 1 for req in captured_exam_reqs)


def test_per_scope_prompt_injection_and_auto_prefix(isolated_client) -> None:
    client, _ = isolated_client
    captured_with_var: list[Any] = []
    captured_without_var: list[Any] = []

    async def fake_report(store, notebook_id, req, **_kw):
        if "自定义模板" in req.extra_prompt:
            captured_with_var.append(req)
        else:
            captured_without_var.append(req)
        now = utc_now()
        return ForgeAssetResponse(
            id=f"rep-scope-{len(captured_with_var) + len(captured_without_var)}",
            notebook_id=notebook_id,
            kind="report",
            title=req.title,
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# ok",
            meta={},
            source_ids=list(req.source_ids or []),
            conversation_ids=[],
            revision=1,
            created_at=now,
            updated_at=now,
        )

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=fake_report),
    ):
        # With {{范围}} placeholder
        r1 = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_scope",
                "source_ids": ["src-a-1", "src-a-2"],
                "scopes": ["第1-3章 SQL基础", "第4-5章 关系规范化"],
                "prompt_template": "自定义模板：紧扣【{{范围}}】梳理必考结论",
                "shared_config": {"preset": "core_keypoints"},
            },
        )
        assert r1.status_code == 201
        assert _poll_batch_until_settled(client, "nb-a", r1.json()["id"])["status"] == "completed"
        assert captured_with_var[0].extra_prompt == "自定义模板：紧扣【第1-3章 SQL基础】梳理必考结论"
        assert captured_with_var[1].extra_prompt == "自定义模板：紧扣【第4-5章 关系规范化】梳理必考结论"
        assert captured_with_var[0].source_ids == ["src-a-1", "src-a-2"]

        # Without {{范围}} placeholder -> auto prefix 【范围限制：仅覆盖 ...】
        r2 = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_scope",
                "source_ids": ["src-a-1"],
                "scopes": ["第6-8章 事务管理"],
                "prompt_template": "附带典型反例分析",
                "shared_config": {"preset": "pitfalls_guide"},
            },
        )
        assert r2.status_code == 201
        assert _poll_batch_until_settled(client, "nb-a", r2.json()["id"])["status"] == "completed"
        assert captured_without_var[0].extra_prompt.startswith("【范围限制：仅覆盖 第6-8章 事务管理】")
        assert "附带典型反例分析" in captured_without_var[0].extra_prompt


def test_strict_serial_concurrency_is_one(isolated_client) -> None:
    client, _ = isolated_client
    in_flight = 0
    max_concurrent = 0
    executed_order: list[str] = []

    async def fake_report(store, notebook_id, req, **_kw):
        nonlocal in_flight, max_concurrent
        in_flight += 1
        max_concurrent = max(max_concurrent, in_flight)
        executed_order.append(req.title)
        try:
            await asyncio.sleep(0.03)
        finally:
            in_flight -= 1
        now = utc_now()
        return ForgeAssetResponse(
            id=f"rep-serial-{len(executed_order)}",
            notebook_id=notebook_id,
            kind="report",
            title=req.title,
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# ok",
            meta={},
            source_ids=list(req.source_ids or []),
            conversation_ids=[],
            revision=1,
            created_at=now,
            updated_at=now,
        )

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=fake_report),
    ):
        # Launch two batches targeting the same provider channel simultaneously
        b1 = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2", "src-a-3"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()["id"]
        b2 = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_scope",
                "source_ids": ["src-a-1"],
                "scopes": ["第1章", "第2章"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()["id"]

        assert _poll_batch_until_settled(client, "nb-a", b1)["status"] == "completed"
        assert _poll_batch_until_settled(client, "nb-a", b2)["status"] == "completed"
        assert max_concurrent == 1
        assert len(executed_order) == 5


def test_single_item_failure_isolation_and_retry_recovery(isolated_client) -> None:
    client, _ = isolated_client
    attempts_by_src: dict[str, int] = {}

    async def flaky_report(store, notebook_id, req, **_kw):
        sid = (req.source_ids or ["unknown"])[0]
        attempts_by_src[sid] = attempts_by_src.get(sid, 0) + 1
        if sid == "src-a-2" and attempts_by_src[sid] == 1:
            raise WorkspaceError(502, "forge_invalid_model_output", "单次输出格式异常")
        now = utc_now()
        return ForgeAssetResponse(
            id=f"rep-{sid}-{attempts_by_src[sid]}",
            notebook_id=notebook_id,
            kind="report",
            title=req.title,
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# ok",
            meta={},
            source_ids=[sid],
            conversation_ids=[],
            revision=1,
            created_at=now,
            updated_at=now,
        )

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=flaky_report),
    ):
        created = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2", "src-a-3"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()
        batch_id = created["id"]
        settled = _poll_batch_until_settled(client, "nb-a", batch_id)
        assert settled["status"] == "partial_failed"
        assert settled["completed_items"] == 2
        assert settled["failed_items"] == 1
        statuses = [i["status"] for i in settled["items"]]
        assert statuses == ["completed", "failed", "completed"]

        # Retry just the failed item
        failed_item_id = settled["items"][1]["id"]
        retry_resp = client.post(
            f"/api/v1/notebooks/nb-a/forge/batches/{batch_id}/retry",
            headers=ACTION_HEADERS,
            json={"item_id": failed_item_id},
        )
        assert retry_resp.status_code == 200
        completed = _poll_batch_until_settled(client, "nb-a", batch_id)
        assert completed["status"] == "completed"
        assert completed["completed_items"] == 3
        assert completed["failed_items"] == 0
        assert completed["items"][1]["attempts"] == 2


def test_circuit_breakers_fatal_401_and_consecutive_failures(isolated_client) -> None:
    client, _ = isolated_client
    fatal_calls = 0

    async def fail_401(*_a, **_kw):
        nonlocal fatal_calls
        fatal_calls += 1
        raise WorkspaceError(401, "provider_authorization_required", "授权已过期")

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=fail_401),
    ):
        b1 = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2", "src-a-3"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()["id"]
        s1 = _poll_batch_until_settled(client, "nb-a", b1)
        assert s1["status"] == "paused_error"
        assert fatal_calls == 1
        assert [i["status"] for i in s1["items"]] == ["failed", "queued", "queued"]

    consec_calls = 0

    async def fail_502(*_a, **_kw):
        nonlocal consec_calls
        consec_calls += 1
        raise WorkspaceError(502, "forge_invalid_model_output", "JSON 校验失败")

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=fail_502),
    ):
        b2 = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2", "src-a-3"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()["id"]
        s2 = _poll_batch_until_settled(client, "nb-a", b2)
        assert s2["status"] == "paused_error"
        assert consec_calls == 2
        assert [i["status"] for i in s2["items"]] == ["failed", "failed", "queued"]


def test_cancel_preserves_completed_items_and_artifacts(isolated_client) -> None:
    client, ws = isolated_client
    call_num = 0
    item2_started = asyncio.Event()
    item2_block = asyncio.Event()

    async def slow_second_item(store, notebook_id, req, **_kw):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            now = utc_now()
            asset_id = "rep-keep-1"
            with store.transaction(write=True) as conn:
                conn.execute(
                    """
                    INSERT INTO forge_assets (
                        id, notebook_id, kind, title, difficulty, generation_mode,
                        config_json, content_markdown, meta_json, source_ids_json,
                        conversation_ids_json, parent_asset_id, revision, created_at, updated_at
                    ) VALUES (?, ?, 'report', ?, 'default', 'llm', '{}', '# 已保留报告', '{}', '[]', '[]', NULL, 1, ?, ?)
                    """,
                    (asset_id, notebook_id, req.title, now, now),
                )
            return ForgeAssetResponse(
                id=asset_id,
                notebook_id=notebook_id,
                kind="report",
                title=req.title,
                difficulty="default",
                generation_mode="llm",
                config={},
                content_markdown="# 已保留报告",
                meta={},
                source_ids=list(req.source_ids or []),
                conversation_ids=[],
                revision=1,
                created_at=now,
                updated_at=now,
            )
        item2_started.set()
        await item2_block.wait()
        raise AssertionError("Should have been cancelled")

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=slow_second_item),
    ):
        batch_id = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2", "src-a-3"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()["id"]

        # Wait until item 1 is completed and item 2 is running
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = client.get(f"/api/v1/notebooks/nb-a/forge/batches/{batch_id}").json()
            if cur["completed_items"] == 1 and cur["items"][1]["status"] == "running":
                break
            time.sleep(0.02)

        cancel_resp = client.post(
            f"/api/v1/notebooks/nb-a/forge/batches/{batch_id}/cancel",
            headers=ACTION_HEADERS,
            json={},
        )
        assert cancel_resp.status_code == 200
        settled = _poll_batch_until_settled(client, "nb-a", batch_id)
        assert settled["status"] == "cancelled"
        assert settled["completed_items"] == 1
        assert [i["status"] for i in settled["items"]] == ["completed", "cancelled", "cancelled"]
        # Completed artifact MUST still exist in DB and remain readable!
        with ws.lease() as store:
            with store.transaction(write=False) as conn:
                kept = conn.execute(
                    "SELECT id, content_markdown FROM forge_assets WHERE id = 'rep-keep-1'"
                ).fetchone()
        assert kept is not None
        assert kept["content_markdown"] == "# 已保留报告"


def test_restart_recovery_transitions_orphaned_running_batch_and_allows_resume(isolated_client) -> None:
    client, ws = isolated_client
    now = utc_now()
    batch_id = "fbatch_orphaned_restart"
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO forge_batch_jobs (
                    id, notebook_id, kind, title, split_mode, shared_payload_json,
                    status, total_items, completed_items, failed_items, concurrency,
                    error_message, created_at, updated_at, finished_at
                ) VALUES (?, 'nb-a', 'report', '模拟崩溃批次', 'per_source', '{"model_label":"Mock"}',
                          'running', 2, 0, 0, 1, '', ?, ?, NULL)
                """,
                (batch_id, now, now),
            )
            for idx, (iid, st, sid) in enumerate(
                [("fbitem_r1", "running", "src-a-1"), ("fbitem_r2", "queued", "src-a-2")]
            ):
                payload = json.dumps(
                    {"title": f"报告{idx + 1}", "preset": "core_keypoints", "source_ids": [sid], "conversation_ids": []},
                    ensure_ascii=False,
                )
                conn.execute(
                    """
                    INSERT INTO forge_batch_items (
                        id, batch_id, item_index, label, payload_json,
                        status, error_message, attempts, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '', 1, ?, ?)
                    """,
                    (iid, batch_id, idx, f"训练卷{idx + 1}", payload, st, now, now),
                )

    # Reading list triggers recovery automatically
    listed = client.get("/api/v1/notebooks/nb-a/forge/batches")
    assert listed.status_code == 200
    found = next(b for b in listed.json() if b["id"] == batch_id)
    assert found["status"] == "paused_error"
    assert "服务重启中断" in found["error_message"]
    assert found["items"][0]["status"] == "failed"
    assert "服务重启中断" in found["items"][0]["error_message"]
    assert found["items"][1]["status"] == "queued"

    async def ok_report(store, notebook_id, req, **_kw):
        n = utc_now()
        return ForgeAssetResponse(
            id=f"rep-resumed-{req.source_ids[0]}",
            notebook_id=notebook_id,
            kind="report",
            title=req.title,
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# resumed",
            meta={},
            source_ids=list(req.source_ids or []),
            conversation_ids=[],
            revision=1,
            created_at=n,
            updated_at=n,
        )

    with patch.object(batch_service, "create_report", side_effect=ok_report):
        resumed = client.post(
            f"/api/v1/notebooks/nb-a/forge/batches/{batch_id}/retry",
            headers=ACTION_HEADERS,
            json={},
        )
        assert resumed.status_code == 200
        settled = _poll_batch_until_settled(client, "nb-a", batch_id)
        assert settled["status"] == "completed"
        assert settled["completed_items"] == 2
        assert settled["failed_items"] == 0


def test_security_limits_isolation_sanitization_and_cloud_routes(isolated_client) -> None:
    client, ws = isolated_client

    # 1. >20 items rejected with 422 (per_source & per_scope)
    r_over_src = client.post(
        "/api/v1/notebooks/nb-a/forge/batches",
        headers=ACTION_HEADERS,
        json={
            "kind": "report",
            "split_mode": "per_source",
            "source_ids": [f"src-{i}" for i in range(21)],
            "shared_config": {},
        },
    )
    assert r_over_src.status_code == 422

    r_over_scope = client.post(
        "/api/v1/notebooks/nb-a/forge/batches",
        headers=ACTION_HEADERS,
        json={
            "kind": "report",
            "split_mode": "per_scope",
            "source_ids": ["src-a-1"],
            "scopes": [f"第{i}章" for i in range(21)],
            "shared_config": {},
        },
    )
    assert r_over_scope.status_code == 422

    # 2. Disallowed kinds (study_book, audio_overview, interactive_html) rejected with 422
    for forbidden_kind in ("study_book", "audio_overview", "interactive_html", "mindmap", "presentation"):
        r_bad = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": forbidden_kind,
                "split_mode": "per_source",
                "source_ids": ["src-a-1"],
                "shared_config": {},
            },
        )
        assert r_bad.status_code == 422

    # 3. Cross-course source_ids filtered / rejected + zero secret or path leakage
    async def fail_with_sensitive_error(*_a, **_kw):
        raise WorkspaceError(
            502,
            "provider_unavailable",
            r"Failed reading C:\Users\example\secret\key.json with Bearer sk-live-999988887777",
        )

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=fail_with_sensitive_error),
    ):
        # Only foreign source -> 422
        r_only_foreign = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-b-1"],
                "shared_config": {},
            },
        )
        assert r_only_foreign.status_code == 422

        # Exercise secret stripping on a valid local selection. Mixed courses are rejected above.
        r_mixed = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1"],
                "shared_config": {
                    "preset": "core_keypoints",
                    "api_key": "sk-injected-secret-999999",
                    "access_token": "tok-super-secret",
                    "local_disk_path": r"F:\Private\Vault\secrets.db",
                },
            },
        )
        assert r_mixed.status_code == 201
        batch_id = r_mixed.json()["id"]
        settled = _poll_batch_until_settled(client, "nb-a", batch_id)

        assert settled["total_items"] == 1
        assert settled["items"][0]["source_ids"] == ["src-a-1"]

        # Verify zero secrets or disk paths in API response and SQLite rows
        serialized_resp = json.dumps(settled, ensure_ascii=False)
        for leaked in ("sk-injected-secret", "tok-super-secret", "sk-live-9999", r"C:\Users", r"F:\Private"):
            assert leaked not in serialized_resp

        with ws.lease() as store:
            with store.transaction(write=False) as conn:
                job_row = conn.execute(
                    "SELECT shared_payload_json, error_message FROM forge_batch_jobs WHERE id = ?",
                    (batch_id,),
                ).fetchone()
                item_row = conn.execute(
                    "SELECT payload_json, error_message FROM forge_batch_items WHERE batch_id = ?",
                    (batch_id,),
                ).fetchone()
        db_blob = " ".join(
            [
                str(job_row["shared_payload_json"]),
                str(job_row["error_message"]),
                str(item_row["payload_json"]),
                str(item_row["error_message"]),
            ]
        )
        for leaked in ("sk-injected-secret", "tok-super-secret", "sk-live-9999", r"C:\Users", r"F:\Private", "sk-secret-never-store"):
            assert leaked not in db_blob

        # 4. Cross-course batch_id access MUST return 404
        assert client.get(f"/api/v1/notebooks/nb-b/forge/batches/{batch_id}").status_code == 404
        assert (
            client.post(
                f"/api/v1/notebooks/nb-b/forge/batches/{batch_id}/cancel",
                headers=ACTION_HEADERS,
                json={},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/v1/notebooks/nb-b/forge/batches/{batch_id}/retry",
                headers=ACTION_HEADERS,
                json={},
            ).status_code
            == 404
        )

    # 5. Personal vs Strict route allowlist verification
    batch_routes = [
        ("POST", "/api/v1/notebooks/nb-a/forge/batches"),
        ("GET", "/api/v1/notebooks/nb-a/forge/batches"),
        ("GET", "/api/v1/notebooks/nb-a/forge/batches/fbatch_123"),
        ("POST", "/api/v1/notebooks/nb-a/forge/batches/fbatch_123/cancel"),
        ("POST", "/api/v1/notebooks/nb-a/forge/batches/fbatch_123/retry"),
        ("GET", "/api/v1/notebooks/nb-a/forge/batch-scope-suggestions"),
    ]
    for method, path in batch_routes:
        assert permitted(method, path, personal=True), f"Personal mode must allow {method} {path}"
        assert not permitted(method, path, personal=False), f"Strict mode must deny {method} {path}"


def test_scope_suggestions_returns_book_chapters_and_outlines_scoped_to_notebook(isolated_client) -> None:
    client, ws = isolated_client
    with ws.lease() as store:
        _seed_study_book(
            store,
            "nb-a",
            "book-a-1",
            "数据库系统精讲",
            [("第1章 关系模型", "ready"), ("第2章 SQL 查询", "pending"), ("已跳过附录", "skipped")],
        )
        _seed_study_book(
            store,
            "nb-b",
            "book-b-1",
            "操作系统精讲",
            [("第1章 进程调度", "ready")],
        )
        _seed_ready_source(
            store,
            "nb-a",
            "src-a-outline",
            "数据库教材.pdf",
            outline=[
                {"title": "第1章 绪论", "level": 1},
                {"title": "1.1 子节", "level": 2},
                {"title": "第2章 关系代数", "level": 1},
                {"title": "123", "level": 1},
            ],
        )

    resp = client.get("/api/v1/notebooks/nb-a/forge/batch-scope-suggestions?source_ids=src-a-outline")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["book_chapters"]) == 1
    assert data["book_chapters"][0]["scopes"] == ["第1章 关系模型", "第2章 SQL 查询"]
    assert len(data["source_outlines"]) == 1
    assert data["source_outlines"][0]["scopes"] == ["第1章 绪论", "第2章 关系代数"]
    path = "/api/v1/notebooks/nb-a/forge/batch-scope-suggestions"
    assert client.get(path).json()["source_outlines"] == data["source_outlines"]
    assert client.get(path + "?source_ids=").json()["source_outlines"] == []


def test_p0_1_and_p2_1_live_cross_notebook_cancel_retry_and_archived_notebook(isolated_client) -> None:
    """P0-1 & P2-1: cross-course cancel/retry on a live running batch MUST return 404 without killing victim; archived notebook retry MUST return 404."""
    client, ws = isolated_client
    started = asyncio.Event()
    release = asyncio.Event()

    async def gated_report(store, notebook_id, req, **_kw):
        started.set()
        await release.wait()
        n = utc_now()
        return ForgeAssetResponse(
            id=f"rep-live-{req.source_ids[0]}",
            notebook_id=notebook_id,
            kind="report",
            title=req.title,
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# intact",
            meta={},
            source_ids=list(req.source_ids or []),
            conversation_ids=[],
            revision=1,
            created_at=n,
            updated_at=n,
        )

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=gated_report),
    ):
        batch_id = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1", "src-a-2"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()["id"]

        # Wait until item 0 is running
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            cur = client.get(f"/api/v1/notebooks/nb-a/forge/batches/{batch_id}").json()
            if cur["status"] == "running" and cur["items"][0]["status"] == "running":
                break
            time.sleep(0.02)

        # Cross-notebook cancel while RUNNING -> 404 and MUST NOT cancel nb-a's task!
        r_cross_cancel = client.post(
            f"/api/v1/notebooks/nb-b/forge/batches/{batch_id}/cancel",
            headers=ACTION_HEADERS,
            json={},
        )
        assert r_cross_cancel.status_code == 404

        # Cross-notebook retry while RUNNING -> 404 (NOT 409 existence leak!)
        r_cross_retry = client.post(
            f"/api/v1/notebooks/nb-b/forge/batches/{batch_id}/retry",
            headers=ACTION_HEADERS,
            json={},
        )
        assert r_cross_retry.status_code == 404

        # Release the victim task and confirm it finishes completely unaffected!
        release.set()
        settled = _poll_batch_until_settled(client, "nb-a", batch_id)
        assert settled["status"] == "completed"
        assert settled["completed_items"] == 2
        assert [i["status"] for i in settled["items"]] == ["completed", "completed"]

    # Archived notebook retry MUST return 404 (P2-1)
    now = utc_now()
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES ('nb-arch', '已归档课程', '', 1, ?, ?)",
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO forge_batch_jobs (
                    id, notebook_id, kind, title, split_mode, shared_payload_json,
                    status, total_items, completed_items, failed_items, concurrency,
                    error_message, created_at, updated_at, finished_at
                ) VALUES ('fbatch_arch', 'nb-arch', 'report', '归档批次', 'per_source', '{}',
                          'paused_error', 1, 0, 1, 1, 'err', ?, ?, NULL)
                """,
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO forge_batch_items (
                    id, batch_id, item_index, label, payload_json,
                    status, error_message, attempts, created_at, updated_at
                ) VALUES ('fbitem_arch_1', 'fbatch_arch', 0, '资料1', '{}', 'failed', 'err', 1, ?, ?)
                """,
                (now, now),
            )
    r_arch_retry = client.post(
        "/api/v1/notebooks/nb-arch/forge/batches/fbatch_arch/retry",
        headers=ACTION_HEADERS,
        json={},
    )
    assert r_arch_retry.status_code == 404


def test_p1_1_concurrent_list_between_create_commit_and_spawn_does_not_kill_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1: calling list_batches after DB commit and before _spawn_batch_runner MUST NOT mark the new batch paused_error."""
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from backend.workspace.db import WorkspaceManager
    from backend.workspace.forge.batch_service import ForgeBatchManager
    from backend.workspace.forge.models import ForgeBatchCreateRequest

    ws = WorkspaceManager(serving=False)
    try:
        with ws.lease() as store:
            _seed_notebook(store, "nb-race", "竞态测试课")
            _seed_ready_source(store, "nb-race", "src-r1", "卷1.pdf")

        mgr = ForgeBatchManager()
        observed_during_spawn: list[str] = []
        orig_spawn = mgr._spawn_batch_runner

        def intercept_spawn(manager, notebook_id, batch_id, *, channel_key, retry_targets=None):
            with manager.lease() as st:
                listed = mgr.list_batches(st, notebook_id)
                observed_during_spawn.extend(b.status for b in listed if b.id == batch_id)
            return orig_spawn(
                manager,
                notebook_id,
                batch_id,
                channel_key=channel_key,
                retry_targets=retry_targets,
            )

        async def ok_report(store, notebook_id, req, **_kw):
            n = utc_now()
            return ForgeAssetResponse(
                id="rep-race-1",
                notebook_id=notebook_id,
                kind="report",
                title=req.title,
                difficulty="default",
                generation_mode="llm",
                config={},
                content_markdown="# ok",
                meta={},
                source_ids=list(req.source_ids or []),
                conversation_ids=[],
                revision=1,
                created_at=n,
                updated_at=n,
            )

        async def _run():
            with (
                patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
                patch.object(batch_service, "create_report", side_effect=ok_report),
                patch.object(mgr, "_spawn_batch_runner", side_effect=intercept_spawn),
            ):
                created = mgr.create_batch(
                    ws,
                    "nb-race",
                    ForgeBatchCreateRequest(
                        kind="report",
                        split_mode="per_source",
                        source_ids=["src-r1"],
                        shared_config={"preset": "core_keypoints"},
                    ),
                )
                assert observed_during_spawn == ["queued"]
                for _ in range(100):
                    with ws.lease() as st:
                        cur = mgr.get_batch(st, "nb-race", created.id)
                    if cur.status not in ("queued", "running"):
                        break
                    await asyncio.sleep(0.01)
                assert cur.status == "completed"
                await mgr.aclose()

        asyncio.run(_run())
    finally:
        ws.close()


def test_p1_2_same_tick_create_and_cancel_cleans_up_active_set_and_allows_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-2: cancelling a batch in the same event-loop tick as create_batch MUST clean up _active_batch_ids so retry succeeds."""
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from backend.workspace.db import WorkspaceManager
    from backend.workspace.forge.batch_service import ForgeBatchManager
    from backend.workspace.forge.models import ForgeBatchCreateRequest

    ws = WorkspaceManager(serving=False)
    try:
        with ws.lease() as store:
            _seed_notebook(store, "nb-tick", "早取消课")
            _seed_ready_source(store, "nb-tick", "src-t1", "卷1.pdf")

        mgr = ForgeBatchManager()

        async def ok_report(store, notebook_id, req, **_kw):
            n = utc_now()
            return ForgeAssetResponse(
                id="rep-tick-1",
                notebook_id=notebook_id,
                kind="report",
                title=req.title,
                difficulty="default",
                generation_mode="llm",
                config={},
                content_markdown="# ok",
                meta={},
                source_ids=list(req.source_ids or []),
                conversation_ids=[],
                revision=1,
                created_at=n,
                updated_at=n,
            )

        async def _run():
            with (
                patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
                patch.object(batch_service, "create_report", side_effect=ok_report),
            ):
                created = mgr.create_batch(
                    ws,
                    "nb-tick",
                    ForgeBatchCreateRequest(
                        kind="report",
                        split_mode="per_source",
                        source_ids=["src-t1"],
                        shared_config={"preset": "core_keypoints"},
                    ),
                )
                # Cancel immediately in the SAME tick before _run_batch has entered try/finally
                with ws.lease() as st:
                    cancelled = mgr.cancel_batch(st, "nb-tick", created.id)
                assert cancelled.status == "cancelled"

                # Yield to event loop so cancelled task settles and done_callback runs
                await asyncio.sleep(0.05)
                assert created.id not in mgr.active_batch_ids()

                # Retry MUST succeed (not permanently 409)
                retried = mgr.retry_batch(ws, "nb-tick", created.id)
                assert retried.status == "queued"
                for _ in range(100):
                    with ws.lease() as st:
                        cur = mgr.get_batch(st, "nb-tick", created.id)
                    if cur.status not in ("queued", "running"):
                        break
                    await asyncio.sleep(0.01)
                assert cur.status == "completed"
                await mgr.aclose()

        asyncio.run(_run())
    finally:
        ws.close()


def test_p1_3_scope_suggestions_rejects_over_200_source_ids(isolated_client) -> None:
    """P1-3: GET /batch-scope-suggestions with >200 source_ids MUST return 422 instead of SQLite 500."""
    client, _ = isolated_client
    over_ids = ",".join(f"src-{i}" for i in range(201))
    resp = client.get(f"/api/v1/notebooks/nb-a/forge/batch-scope-suggestions?source_ids={over_ids}")
    assert resp.status_code == 422


def test_p1_4_cancel_completed_batch_is_idempotent_and_does_not_leak(isolated_client) -> None:
    """P1-4: cancelling an already completed batch MUST preserve 'completed' and not leak _cancelled_batches."""
    client, _ = isolated_client

    async def ok_report(store, notebook_id, req, **_kw):
        n = utc_now()
        return ForgeAssetResponse(
            id="rep-done-1",
            notebook_id=notebook_id,
            kind="report",
            title=req.title,
            difficulty="default",
            generation_mode="llm",
            config={},
            content_markdown="# done",
            meta={},
            source_ids=list(req.source_ids or []),
            conversation_ids=[],
            revision=1,
            created_at=n,
            updated_at=n,
        )

    with (
        patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
        patch.object(batch_service, "create_report", side_effect=ok_report),
    ):
        batch_id = client.post(
            "/api/v1/notebooks/nb-a/forge/batches",
            headers=ACTION_HEADERS,
            json={
                "kind": "report",
                "split_mode": "per_source",
                "source_ids": ["src-a-1"],
                "shared_config": {"preset": "core_keypoints"},
            },
        ).json()["id"]
        settled = _poll_batch_until_settled(client, "nb-a", batch_id)
        assert settled["status"] == "completed"

        after = client.post(
            f"/api/v1/notebooks/nb-a/forge/batches/{batch_id}/cancel",
            headers=ACTION_HEADERS,
            json={},
        )
        assert after.status_code == 200
        assert after.json()["status"] == "completed"
        mgr = app.state.forge_batches
        assert batch_id not in mgr._cancelled_batches


def test_p2_2_and_p2_3_graceful_shutdown_marks_paused_error_and_windows_space_path_sanitization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-2: aclose() marks running batch as paused_error (not cancelled). P2-3: sanitize_batch_text hides Windows paths with spaces."""
    # P2-3 check
    sanitized = batch_service.sanitize_batch_text(
        r"Failed opening D:\Sample\My Project\DemoApp\workspace.sqlite3 and C:\Program Files\My App\secret.key"
    )
    assert "My Project" not in sanitized
    assert "DemoApp" not in sanitized
    assert "workspace.sqlite3" not in sanitized
    assert "Program Files" not in sanitized
    assert "secret.key" not in sanitized
    assert sanitized.count("[路径已隐藏]") == 2

    # P2-2 check
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    from backend.workspace.db import WorkspaceManager
    from backend.workspace.forge.batch_service import ForgeBatchManager
    from backend.workspace.forge.models import ForgeBatchCreateRequest

    ws = WorkspaceManager(serving=False)
    try:
        with ws.lease() as store:
            _seed_notebook(store, "nb-shut", "优雅停服课")
            _seed_ready_source(store, "nb-shut", "src-s1", "卷1.pdf")
            _seed_ready_source(store, "nb-shut", "src-s2", "卷2.pdf")

        mgr = ForgeBatchManager()
        item_started = asyncio.Event()
        never_finish = asyncio.Event()

        async def blocking_report(*_a, **_kw):
            item_started.set()
            await never_finish.wait()

        async def _run():
            with (
                patch.object(batch_service, "resolve_forge_provider_runtime", return_value=_fake_runtime()),
                patch.object(batch_service, "create_report", side_effect=blocking_report),
            ):
                created = mgr.create_batch(
                    ws,
                    "nb-shut",
                    ForgeBatchCreateRequest(
                        kind="report",
                        split_mode="per_source",
                        source_ids=["src-s1", "src-s2"],
                        shared_config={"preset": "core_keypoints"},
                    ),
                )
                await asyncio.wait_for(item_started.wait(), timeout=3.0)
                await mgr.aclose()

                with ws.lease() as st:
                    after = mgr.get_batch(st, "nb-shut", created.id)
                assert after.status == "paused_error"
                assert "服务重启中断" in after.error_message
                assert after.items[0].status == "failed"
                assert after.items[1].status == "queued"

        asyncio.run(_run())
    finally:
        ws.close()


@pytest.fixture()
def card_queue(isolated_client, monkeypatch):
    from backend.workspace.forge import flashcard_service
    from backend.workspace.forge.llm_bridge import ForgeLLMResult

    client, ws = isolated_client
    calls = []
    actions = {}
    waiting = threading.Event()

    async def generate(target, *, user_prompt, **kwargs):
        sources = re.findall(r"训练卷(\d)\.pdf 核心知识点正文", user_prompt)
        scope = re.search(r"专题标签：范围(\d)", user_prompt)
        if scope:
            assert sorted(sources) == ["1", "2"]
            source = scope[1]
        else:
            source, = sources
        count = int(re.search(r"(?:请生成|本批最多输出) (\d+) 张", user_prompt)[1])
        calls.append((source, count))
        action = actions.get(len(calls))
        if action == "hold":
            waiting.set()
            await asyncio.sleep(60)
        if action == "fail":
            raise WorkspaceError(502, "fixture", "模拟中断")
        start = 0 if count == 25 or action == "duplicate" else 25
        cards = [{"card_type": "qa", "front": f"{source}-{i}", "back": "答案"}
                 for i in range(start, start + count)]
        return ForgeLLMResult(text=json.dumps({"cards": cards}), generation_mode="llm",
                              provider_name="Test", model=target.model_id)

    for module in (batch_service, flashcard_service):
        monkeypatch.setattr(module, "resolve_forge_provider_runtime", lambda *a, **kw: _fake_runtime())
    monkeypatch.setattr(flashcard_service, "call_forge_llm_with_runtime", generate)
    base = "/api/v1/notebooks/nb-a/forge"

    def start(**config):
        response = client.post(base + "/batches", headers=ACTION_HEADERS, json={
            "kind": "flashcards", "split_mode": "per_source",
            "source_ids": ["src-a-1", "src-a-2"], "shared_config": {"count": 30, **config},
        })
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return client, ws, base, calls, actions, waiting, start


@pytest.mark.parametrize("interrupt", ["hold", "fail"])
def test_flashcard_queue_resumes_committed_chunks(card_queue, interrupt):
    client, _, base, calls, actions, waiting, start = card_queue
    actions[2] = interrupt
    batch = start()
    url = f"{base}/batches/{batch}"
    if interrupt == "hold":
        assert waiting.wait(3), calls
        assert client.post(url + "/cancel", headers=ACTION_HEADERS).is_success
    stopped = _poll_batch_until_settled(client, "nb-a", batch)
    assert stopped["status"] == ("cancelled" if interrupt == "hold" else "partial_failed"), stopped
    before = client.get(base + "/flashcards").json()["cards"]
    assert stopped["items"][0]["result_count"] == 25
    assert len(before) == (25 if interrupt == "hold" else 55), (calls, stopped)
    assert client.post(url + "/retry", headers=ACTION_HEADERS, json={}).is_success
    done = _poll_batch_until_settled(client, "nb-a", batch)
    cards = client.get(base + "/flashcards").json()["cards"]
    assert len(cards) == 60, (len(cards), calls, done)
    assert done["status"] == "completed"
    assert [i["id"] for i in done["items"]] == [i["id"] for i in stopped["items"]]
    assert [i["result_count"] for i in done["items"]] == [30, 30]
    assert {c["id"] for c in before} <= {c["id"] for c in cards}
    assert len({c["front"] for c in cards}) == 60
    assert all(c["source_id"] == "src-a-" + c["front"][0] for c in cards)
    assert all("训练卷" + c["front"][0] in c["tags"] for c in cards)
    assert [n for source, n in calls if source == "1"] == [25, 5, 5]
    assert [n for source, n in calls if source == "2"] == [25, 5]


def test_confirmed_flashcard_retry_resumes_only_unsaved_cards(card_queue):
    client, ws, base, calls, actions, _, _ = card_queue
    actions[2] = "fail"
    response = client.post(base + "/batches", headers=ACTION_HEADERS, json={
        "kind": "flashcards", "split_mode": "per_scope", "scopes": ["范围1", "范围2"],
        "source_ids": ["src-a-1", "src-a-2"], "shared_config": {"count": 30},
    })
    assert response.status_code == 201
    batch = response.json()["id"]
    url = f"{base}/batches/{batch}"
    stopped = _poll_batch_until_settled(client, "nb-a", batch)
    assert [item["result_count"] for item in stopped["items"]] == [25, 30]
    # A saved checkpoint can coexist with a batch requiring explicit source confirmation.
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_batch_jobs SET shared_payload_json='{}' WHERE id=?", (batch,))
    assert client.post(url + "/retry", headers=ACTION_HEADERS, json={}).status_code == 409
    preview = client.get(url, params={"preview_retry": True}).json()["retry_preview"]
    assert [item["id"] for item in preview["items"]] == [stopped["items"][0]["id"]]
    before = len(calls)
    assert client.post(url + "/retry", headers=ACTION_HEADERS,
                       json={"confirmation": preview["confirmation"]}).is_success
    done = _poll_batch_until_settled(client, "nb-a", batch)
    assert done["status"] == "completed"
    assert calls[before:] == [("1", 5)]
    assert len(client.get(base + "/flashcards").json()["cards"]) == 60


def test_flashcard_item_retry_preserves_review_deletion_and_order(card_queue):
    client, ws, base, calls, actions, waiting, start = card_queue
    actions.update({2: "hold", 3: "hold", 4: "duplicate"})
    batch = start()
    url = f"{base}/batches/{batch}"
    deck = base + "/flashcards"
    assert waiting.wait(3)
    waiting.clear()
    stopped = client.post(url + "/cancel", headers=ACTION_HEADERS).json()
    item = stopped["items"][0]["id"]

    def retry():
        return client.post(url + "/retry", headers=ACTION_HEADERS, json={"item_id": item})

    cards = client.get(deck).json()["cards"]
    remove, rate = cards[:2]
    assert client.delete(f"{deck}/{remove['id']}", headers=ACTION_HEADERS).is_success
    assert client.post(f"{deck}/{rate['id']}/review", headers=ACTION_HEADERS,
                       json={"base_updated_at": rate["updated_at"], "rating": 3}).is_success
    before = client.get(deck).json()
    with ws.lease() as store:
        _seed_ready_source(store, "nb-a", "src-a-4", "训练卷4.pdf")

    assert retry().is_success
    assert waiting.wait(3)
    assert retry().status_code == 409
    assert client.post(url + "/cancel", headers=ACTION_HEADERS).is_success
    assert retry().is_success
    failed = _poll_batch_until_settled(client, "nb-a", batch)
    assert failed["items"][0]["status"] == "failed"
    assert failed["items"][0]["result_count"] == 25
    assert client.get(deck).json()["cards"] == before["cards"]
    assert retry().is_success
    done = _poll_batch_until_settled(client, "nb-a", batch)
    first, other = done["items"]
    assert first["status"] == "completed" and first["result_count"] == 30
    assert other["attempts"] == 0
    assert retry().status_code == 409
    assert calls == [("1", 25)] + [("1", 5)] * 4
    after = client.get(deck).json()
    live = {card["id"]: card for card in after["cards"]}
    assert len(live) == 29 and first["result_id"] in live
    assert remove["front"] not in {card["front"] for card in live.values()}
    assert all(live[card["id"]] == card for card in before["cards"])
    assert after["reviewed_today"] == before["reviewed_today"] == 1
    assert [c["id"] for c in after["due_queue"]] == [c["id"] for c in before["due_queue"]]


@pytest.mark.parametrize("damage", ["legacy", "wrong_item", "changed_source"])
def test_flashcard_retry_stops_on_unknown_ownership(card_queue, damage):
    client, ws, base, calls, actions, _, start = card_queue
    actions[2] = "fail"
    batch = start()
    first, second = _poll_batch_until_settled(client, "nb-a", batch)["items"]
    assert first["status"] == "failed"
    with ws.lease() as store, store.transaction(write=True) as conn:
        child = first if damage != "wrong_item" else second
        payload = json.loads(conn.execute(
            "SELECT payload_json FROM forge_batch_items WHERE id = ?", (child["id"],)
        ).fetchone()[0])
        if damage == "legacy":
            del payload[batch_service._CARD_PROGRESS]
        if damage == "changed_source":
            payload["source_ids"] = ["src-a-3"]
        conn.execute("UPDATE forge_batch_items SET payload_json = ?, result_count = ? WHERE id = ?",
                     (json.dumps(payload), None if damage == "legacy" else child["result_count"], first["id"]))
    before = client.get(base + "/flashcards").json()["cards"]
    assert client.post(f"{base}/batches/{batch}/retry", headers=ACTION_HEADERS, json={}).is_success
    failed = _poll_batch_until_settled(client, "nb-a", batch)["items"][0]
    assert failed["status"] == "failed" and "无法确认" in failed["error_message"]
    assert len(calls) == 4
    assert client.get(base + "/flashcards").json()["cards"] == before


def test_flashcard_auto_resume_after_final_commit_before_status(card_queue):
    client, ws, base, calls, _, _, start = card_queue
    batch = start(count_mode="auto")
    completed = _poll_batch_until_settled(client, "nb-a", batch)
    assert completed["status"] == "completed"
    first = completed["items"][0]
    with ws.lease() as store:
        # Simulate a restart between the last card commit and the queue status update.
        with store.transaction(write=True) as conn:
            conn.execute("UPDATE forge_batch_items SET status='running', result_id=NULL WHERE id=?",
                         (first["id"],))
            conn.execute("UPDATE forge_batch_jobs SET status='running' WHERE id=?", (batch,))
        assert batch_service.recover_interrupted_forge_batches(store) == 1
    assert client.post(f"{base}/batches/{batch}/retry", headers=ACTION_HEADERS, json={}).is_success
    done = _poll_batch_until_settled(client, "nb-a", batch)
    assert done["status"] == "completed"
    assert done["items"][0]["result_id"] == first["result_id"]
    assert calls == [("1", 25), ("2", 25)]
    assert len(client.get(base + "/flashcards").json()["cards"]) == 50


def test_flashcard_scope_retry_with_shared_sources(card_queue):
    client, _, base, calls, actions, _, _ = card_queue
    actions[2] = "fail"
    res = client.post(base + "/batches", headers=ACTION_HEADERS, json={
        "kind": "flashcards", "split_mode": "per_scope", "scopes": ["范围1", "范围2"],
        "source_ids": ["src-a-1", "src-a-2"], "shared_config": {"count": 28},
    })
    assert res.status_code == 201
    batch = res.json()["id"]
    assert _poll_batch_until_settled(client, "nb-a", batch)["status"] == "partial_failed"
    assert client.post(f"{base}/batches/{batch}/retry", headers=ACTION_HEADERS, json={}).is_success
    assert _poll_batch_until_settled(client, "nb-a", batch)["status"] == "completed"
    cards = client.get(base + "/flashcards").json()["cards"]
    assert len(cards) == len({c["front"] for c in cards}) == 56
    assert all(c["source_id"] is None and "范围" + c["front"][0] in c["tags"] for c in cards)
    assert calls == [("1", 25), ("1", 3), ("2", 25), ("2", 3), ("1", 3)]


def test_flashcard_progress_and_cards_roll_back_together(card_queue):
    client, ws, base, calls, _, _, start = card_queue
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("""CREATE TRIGGER fail_progress BEFORE UPDATE OF result_count ON forge_batch_items
                        WHEN NEW.item_index = 0 AND NEW.result_count = 25
                        BEGIN SELECT RAISE(ABORT, 'checkpoint failed'); END""")
    batch = start()
    failed = _poll_batch_until_settled(client, "nb-a", batch)
    assert failed["status"] == "partial_failed"
    assert not failed["items"][0]["result_count"]
    assert len(client.get(base + "/flashcards").json()["cards"]) == 30
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("DROP TRIGGER fail_progress")
    assert client.post(f"{base}/batches/{batch}/retry", headers=ACTION_HEADERS, json={}).is_success
    assert _poll_batch_until_settled(client, "nb-a", batch)["status"] == "completed"
    cards = client.get(base + "/flashcards").json()["cards"]
    assert len(cards) == len({c["front"] for c in cards}) == 60
    assert calls == [("1", 25), ("2", 25), ("2", 5), ("1", 25), ("1", 5)]
