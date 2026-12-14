"""Tests for V2-2 UX Overhaul: AI-only Forge (zero offline fallback), model catalog, unified feed & async jobs."""

from __future__ import annotations

from pathlib import Path
import time
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace.db import WorkspaceManager, utc_now

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def raw_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "0")
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        yield client, app.state.workspace


def _seed_source(ws: WorkspaceManager, notebook_id: str) -> str:
    sid = str(uuid.uuid4())
    now = utc_now()
    text = (
        "边际效用递减规律指出，在其他商品消费量不变时，随着某种商品消费量增加，其边际效用递减。\n"
        "消费者均衡条件为每单位货币支出在各商品上获得的边际效用相等：MU_x / P_x = MU_y / P_y。"
    )
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, '微观经济学讲义.md', ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (sid, notebook_id, f"test/{sid}.md", len(text.encode("utf-8")), uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":2}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_ai_only_blocks_generation_when_no_model_configured(raw_client) -> None:
    client, ws = raw_client
    nb = client.post("/api/v1/notebooks", json={"title": "微观经济学"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])

    models_resp = client.get("/api/v1/forge/models")
    assert models_resp.status_code == 200
    assert models_resp.json()["available"] is False
    assert models_resp.json()["models"] == []

    # Every Forge generation route MUST return 503 forge_model_required (zero offline fallback)
    for path, body in (
        (f"/api/v1/notebooks/{nb['id']}/forge/exams", {"source_ids": [src_id]}),
        (f"/api/v1/notebooks/{nb['id']}/forge/quizzes", {"source_ids": [src_id]}),
        (f"/api/v1/notebooks/{nb['id']}/forge/flashcards/generate", {"source_ids": [src_id]}),
        (f"/api/v1/notebooks/{nb['id']}/forge/reports", {"source_ids": [src_id]}),
        (f"/api/v1/notebooks/{nb['id']}/forge/mindmaps", {"source_ids": [src_id]}),
        (
            f"/api/v1/notebooks/{nb['id']}/forge/jobs",
            {"kind": "exam_paper", "payload": {"source_ids": [src_id]}},
        ),
    ):
        resp = client.post(path, json=body, headers=WRITE)
        assert resp.status_code == 503, f"{path} -> {resp.status_code}: {resp.text}"
        assert resp.json()["detail"]["code"] == "forge_model_required"


def test_forge_models_catalog_lists_enabled_hub_provider(raw_client) -> None:
    client, _ = raw_client
    created = client.post(
        "/api/v1/providers",
        json={
            "preset_id": "deepseek",
            "name": "DeepSeek 测试",
            "protocol": "openai_compat",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-test-key",
            "models": [
                {"id": "deepseek-chat", "display_name": "DeepSeek Chat"},
                {"id": "deepseek-reasoner", "display_name": "DeepSeek Reasoner"},
            ],
            "enabled": True,
        },
        headers=WRITE,
    )
    assert created.status_code in (200, 201), created.text
    provider_id = created.json()["id"]

    res = client.get("/api/v1/forge/models")
    assert res.status_code == 200
    body = res.json()
    assert body["available"] is True
    assert body["default_key"] == f"hub:{provider_id}:deepseek-chat"
    ids = [m["model_id"] for m in body["models"]]
    assert ids == ["deepseek-chat", "deepseek-reasoner"]


def test_forge_async_jobs_feed_and_explicit_model_forwarding(
    raw_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, ws = raw_client
    calls = install_forge_llm_stub(monkeypatch)
    nb = client.post("/api/v1/notebooks", json={"title": "微观经济学"}, headers=WRITE).json()
    src_id = _seed_source(ws, nb["id"])

    started = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/jobs",
        json={
            "kind": "exam_paper",
            "title": "微观期末模拟卷",
            "payload": {
                "title": "微观期末模拟卷",
                "source_ids": [src_id],
                "exam_style": "standard",
                "provider_kind": "hub",
                "provider_id": "prov_custom",
                "model": "gpt-test-custom",
                "reasoning_effort": "high",
            },
        },
        headers=WRITE,
    )
    assert started.status_code == 200, started.text
    job_id = started.json()["id"]

    # Poll briefly until background asyncio task finishes
    final_job = started.json()
    for _ in range(40):
        jobs_list = client.get(f"/api/v1/notebooks/{nb['id']}/forge/jobs").json()
        matched = next((j for j in jobs_list if j["id"] == job_id), None)
        assert matched is not None
        final_job = matched
        if matched["state"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.05)

    assert final_job["state"] == "completed", final_job
    assert final_job["progress_pct"] == 100
    assert final_job["result_id"] is not None
    assert final_job["result_kind"] == "exam_paper"
    assert calls and calls[-1]["model"] == "gpt-test-custom"
    assert calls[-1]["reasoning_effort"] == "high"

    # Unified feed immediately surfaces the generated exam paper
    feed = client.get(f"/api/v1/notebooks/{nb['id']}/forge/feed").json()
    assert len(feed) == 1
    assert feed[0]["id"] == final_job["result_id"]
    assert feed[0]["kind"] == "exam_paper"
    assert feed[0]["model"] == "gpt-test-custom"

    # Dismissing the job cleans it from the active list
    dismiss = client.delete(
        f"/api/v1/notebooks/{nb['id']}/forge/jobs/{job_id}",
        headers=WRITE,
    )
    assert dismiss.status_code == 200
    assert client.get(f"/api/v1/notebooks/{nb['id']}/forge/jobs").json() == []


def test_p1_1_codex_siwc_model_catalog_uses_slug_field(
    raw_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.workspace.forge import llm_bridge
    from backend.workspace.knowledge.contracts import ModelCatalogItem, ModelCatalogResponse

    client, _ = raw_client

    async def fake_catalog(force_refresh: bool = False) -> ModelCatalogResponse:
        return ModelCatalogResponse(
            status="ready",
            available=True,
            default_model="gpt-6.2-sol",
            models=[
                ModelCatalogItem(
                    slug="gpt-6.2-sol",
                    display_name="GPT-6.2-Sol",
                    reasoning_efforts=["low", "medium", "high"],
                    default_reasoning_effort="medium",
                    supports_vision=True,
                    supports_structured_outputs=True,
                    context_window=200000,
                )
            ],
        )

    monkeypatch.setattr(llm_bridge, "is_responses_available", lambda: True)
    monkeypatch.setattr(llm_bridge, "get_model_catalog_response", fake_catalog)

    res = client.get("/api/v1/forge/models")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["available"] is True
    assert body["default_key"] == "codex_siwc::gpt-6.2-sol"
    assert len(body["models"]) == 1
    assert body["models"][0]["model_id"] == "gpt-6.2-sol"
    assert body["models"][0]["reasoning_efforts"] == ["low", "medium", "high"]


def test_p1_3_fill_blank_equivalent_math_grading_and_counterexample() -> None:
    from backend.workspace.forge.models import QuizQuestion
    from backend.workspace.forge.quiz_service import grade_answer

    conv_q = QuizQuestion(
        index=0,
        type="fill_blank",
        stem="LTI 系统输出 y(t) 与输入 x(t)、冲激响应 h(t) 的关系为 y = ______。",
        answer="$x*h$",
    )
    assert grade_answer(conv_q, "x ∗ h") is True
    assert grade_answer(conv_q, r"x \ast h") is True
    assert grade_answer(conv_q, "x * h") is True
    assert grade_answer(conv_q, "$x * h$") is True
    assert grade_answer(conv_q, "xh") is False

    nyq_q = QuizQuestion(
        index=1,
        type="fill_blank",
        stem="无混叠采样条件为 ______。",
        answer=r"$f_s \ge 2 f_m$",
    )
    assert grade_answer(nyq_q, "f_s >= 2f_m") is True
    assert grade_answer(nyq_q, "f_s ≥ 2 f_m") is True
    assert grade_answer(nyq_q, "f_s < 2f_m") is False


def test_p2_1_sanitize_exam_markdown_converts_raw_html_h1() -> None:
    from backend.workspace.forge.exam_service import _sanitize_exam_markdown

    raw = '<h1 align="center">信号与系统<br>全真模拟卷</h1>\n\n## 一、单项选择题\n1. 题干'
    cleaned = _sanitize_exam_markdown(raw, "信号与系统 · 全真模拟卷")
    assert cleaned.startswith("# 信号与系统 · 全真模拟卷")
    assert "<h1" not in cleaned
    assert "<br" not in cleaned


def test_codex_catalog_timeout_preserves_snapshot_and_api_models(raw_client, monkeypatch, tmp_path):
    from backend import subscription
    from backend.workspace.forge import llm_bridge
    from backend.workspace.knowledge.contracts import ModelCatalogItem, ModelCatalogResponse

    client, _ = raw_client
    account = {
        "sub": "test-subject",
        "client_id": "test-client",
        "access_token": "test-secret-token",
        "refresh_token": "test-secret-refresh",
        "expires_at": time.time() + 600,
    }
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    monkeypatch.setattr(subscription, "grant", lambda: account)

    live_catalog = ModelCatalogResponse(
        available=True,
        status="ready",
        models=[ModelCatalogItem(slug="codex-test", display_name="Codex Test")],
        default_model="codex-test",
    )
    refresh_flags = []
    timeout = False

    async def catalog(*, force_refresh=False):
        refresh_flags.append(force_refresh)
        if timeout:
            raise TimeoutError("private transport details")
        return live_catalog

    monkeypatch.setattr(llm_bridge, "get_model_catalog_response", catalog)
    api_provider = client.post(
        "/api/v1/providers",
        headers=WRITE,
        json={
            "preset_id": "deepseek",
            "name": "API test",
            "api_key": "test-api-key",
            "enabled": True,
            "models": [{"id": "deepseek-chat", "display_name": "DeepSeek Chat"}],
        },
    )
    assert api_provider.status_code == 201, api_provider.text
    ready = client.get("/api/v1/forge/models").json()
    assert ready["codex_status"] == "ready"
    assert llm_bridge._CODEX_CATALOG_FETCH_TIMEOUT_SECONDS == 12.0
    snapshot, = (tmp_path / "config").glob("forge-codex-catalog*.json")
    raw = snapshot.read_text(encoding="utf-8")
    assert "codex-test" in raw
    assert all(str(account[key]) not in raw for key in ("sub", "client_id", "access_token", "refresh_token"))

    timeout = True
    stale = client.get("/api/v1/forge/models?refresh=true").json()
    assert {m["provider_category"] for m in stale["models"]} == {"api", "agent_or_plan"}
    assert stale["codex_status"] == "stale"
    assert "快照" in stale["codex_notice"]
    assert stale["notice"] is None
    assert "private transport details" not in str(stale)
    assert refresh_flags == [False, True]

    account["sub"] = "another-subject"
    failed = client.get("/api/v1/forge/models?refresh=true").json()
    assert failed["available"] is True
    assert [m["provider_category"] for m in failed["models"]] == ["api"]
    assert failed["codex_status"] == "error"
    assert failed["codex_notice"]

    live_catalog = live_catalog.model_copy(
        update={"available": False, "status": "unauthorized", "models": []},
    )
    timeout = False
    account["sub"] = "test-subject"
    denied = client.get("/api/v1/forge/models?refresh=true").json()
    assert denied["codex_status"] == "unauthorized"
    assert [m["provider_category"] for m in denied["models"]] == ["api"]


@pytest.mark.parametrize("invalid", ["disabled", "removed", "audio-only"])
def test_forge_stale_default_and_critic_slots_match_visible_catalog(raw_client, invalid):
    from backend.workspace.forge import llm_bridge

    client, manager = raw_client
    def add(name, models):
        result = client.post("/api/v1/providers", headers=WRITE, json={
            "preset_id": "custom_openai", "name": name, "protocol": "openai_compat",
            "base_url": "https://fixture.test/v1", "api_key": "fixture", "enabled": True, "models": models,
        })
        assert result.status_code == 201, result.text
        return result.json()["id"]

    primary_id = add("Primary", [{"id": "visible", "display_name": "Visible"}])
    other_id = add("Other", [
        {"id": "disabled", "display_name": "Disabled", "enabled": False},
        {"id": "audio-only", "display_name": "Voice", "slots": ["tts"], "output_modalities": ["audio"]},
    ])
    saved = client.put("/api/v1/providers/slots", headers=WRITE, json={"slots": [
        {"slot": "reasoning", "provider_id": other_id, "model_id": invalid},
        {"slot": "critic", "provider_id": other_id, "model_id": invalid},
        {"slot": "chat", "provider_id": primary_id, "model_id": "visible"},
    ]})
    assert saved.status_code == 200, saved.text
    catalog = client.get("/api/v1/forge/models?refresh=true").json()
    assert catalog["critic_slot_key"] is None
    assert catalog["default_key"] == f"hub:{primary_id}:visible"
    with manager.lease() as store, store.transaction(write=False) as conn:
        primary = llm_bridge.resolve_forge_provider_runtime(conn, provider_id=primary_id, model="visible")
        critic = llm_bridge.resolve_critic_provider_runtime(conn, primary_target=primary)
        default = llm_bridge.resolve_forge_provider_runtime(conn)
        assert (critic.cfg.id, critic.model_id, default.cfg.id, default.model_id) == (
            primary_id, "visible", primary_id, "visible",
        )


def test_codex_default_slot_survives_reload_and_selects_forge_runtime(raw_client, monkeypatch):
    from backend.workspace.forge import llm_bridge

    client, manager = raw_client
    monkeypatch.setattr(llm_bridge, "is_responses_available", lambda: True)
    provider = client.post(
        "/api/v1/providers", headers=WRITE, json={
            "preset_id": "deepseek",
            "name": "Default API",
            "api_key": "test-api-key",
            "enabled": True,
            "models": [{"id": "deepseek-chat", "display_name": "DeepSeek Chat"}],
        },
    )
    assert provider.status_code == 201
    provider_id = provider.json()["id"]
    saved = client.put(
        "/api/v1/providers/slots",
        headers=WRITE,
        json={"slots": [
            {"slot": "reasoning", "provider_kind": "codex_siwc", "provider_id": None, "model_id": ""},
            {"slot": "chat", "provider_id": provider_id, "model_id": "deepseek-chat"},
        ]},
    )
    assert saved.status_code == 200, saved.text
    response = client.get("/api/v1/providers/slots").json()
    slot = next(s for s in response["slots"] if s["slot"] == "reasoning")
    assert slot["provider_kind"] == "codex_siwc"
    assert slot["provider_name"] == "Codex 官方订阅"
    with manager.lease() as store, store.transaction(write=False) as conn:
        assert llm_bridge.resolve_forge_provider_runtime(conn).kind == "codex_siwc"

    reset = client.put(
        "/api/v1/providers/slots",
        headers=WRITE,
        json={"slots": [{"slot": "reasoning", "provider_id": None, "model_id": ""}]},
    )
    assert reset.status_code == 200, reset.text
    assert next(s for s in reset.json()["slots"] if s["slot"] == "reasoning")["provider_kind"] is None
    with manager.lease() as store, store.transaction(write=False) as conn:
        runtime = llm_bridge.resolve_forge_provider_runtime(conn)
        assert runtime.kind == "hub"
        assert runtime.model_id == "deepseek-chat"


def test_forge_coding_plan_uses_declared_chat_modality_without_api_heuristics(raw_client):
    client, _ = raw_client
    for preset in ("deepseek", "zhipu_coding"):
        created = client.post(
            "/api/v1/providers",
            headers=WRITE,
            json={
                "preset_id": preset,
                "name": preset,
                "api_key": "test-secret",
                "enabled": True,
                "models": [
                    {"id": "coding-tts-test", "display_name": "Coding", "slots": ["chat"],
                     "output_modalities": ["text"]},
                    {"id": "actual-audio", "display_name": "Audio", "slots": ["tts"],
                     "output_modalities": ["audio"]},
                ],
            },
        )
        assert created.status_code == 201, created.text

    models = client.get("/api/v1/forge/models").json()["models"]
    assert [(option["preset_id"], option["model_id"]) for option in models] == [
        ("zhipu_coding", "coding-tts-test"),
    ]


def test_forge_catalog_next_load_retries_after_failed_manual_refresh(raw_client, monkeypatch):
    import httpx

    from backend import subscription

    client, _ = raw_client
    monkeypatch.setenv("EXAMNOTEBOOK_WORKSPACE_RESPONSES", "1")
    monkeypatch.setattr(subscription, "_CATALOG_CACHE", {})
    monkeypatch.setattr(subscription, "grant", lambda: {
        "sub": "isolated-subject",
        "client_id": "isolated-client",
        "access_token": "synthetic",
        "expires_at": time.time() + 600,
    })
    original_client = httpx.AsyncClient
    unavailable = False
    calls = []

    def upstream(request):
        calls.append(request.url.path)
        if unavailable:
            return httpx.Response(503)
        return httpx.Response(200, json={"models": [{"slug": "codex-test", "visibility": "list"}]})

    def client_with_mock_transport(**kwargs):
        return original_client(transport=httpx.MockTransport(upstream), **kwargs)

    monkeypatch.setattr(subscription.httpx, "AsyncClient", client_with_mock_transport)
    assert client.get("/api/v1/forge/models").json()["codex_status"] == "ready"
    unavailable = True
    assert client.get("/api/v1/forge/models?refresh=true").json()["codex_status"] == "stale"
    assert client.get("/api/v1/forge/models").json()["codex_status"] == "stale"
    assert calls == ["/v1/models"] * 3
