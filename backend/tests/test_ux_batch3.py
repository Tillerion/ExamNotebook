from __future__ import annotations

from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace import sources
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.knowledge.memory import collect_deliberate_weak_memory_guidance


WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(config_dir))
    install_forge_llm_stub(monkeypatch)
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        yield client, app.state.workspace


def test_markdown_source_in_place_edit_bumps_version_and_rejects_pdf(isolated_client):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "算法导论"}, headers=WRITE).json()

    upload_md = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        files={"file": ("algo.md", b"# QuickSort\n```cpp\nint x = 1;\n```\n", "text/markdown")},
        headers=WRITE,
    )
    assert upload_md.status_code == 201
    src = upload_md.json()
    assert src["version"] == 1

    edit_res = client.put(
        f"/api/v1/notebooks/{nb['id']}/sources/{src['id']}/content",
        json={"content": "# QuickSort Revised\n```cpp\nint x = 42;\n```\n"},
        headers=WRITE,
    )
    assert edit_res.status_code == 200
    updated = edit_res.json()
    assert updated["version"] == 2
    assert updated["sha256"] != src["sha256"]

    fetched = client.get(f"/api/v1/notebooks/{nb['id']}/sources/{src['id']}/file")
    assert fetched.status_code == 200
    assert "QuickSort Revised" in fetched.text
    assert "int x = 42;" in fetched.text

    # Non-text/markdown (e.g. PDF) must be rejected with 415
    pdf_id = str(uuid.uuid4())
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, 'sample.pdf', ?, 'application/pdf', 128, ?, ?, 1, 'ready', 'pdf')
                """,
                (pdf_id, nb["id"], f"test/{pdf_id}/sample.pdf", uuid.uuid4().hex, utc_now()),
            )
    reject = client.put(
        f"/api/v1/notebooks/{nb['id']}/sources/{pdf_id}/content",
        json={"content": "not allowed"},
        headers=WRITE,
    )
    assert reject.status_code == 415


@pytest.mark.parametrize("failure", ["duplicate", "commit"])
def test_failed_markdown_edit_preserves_original_and_version(isolated_client, failure: str):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "Synthetic rollback"}, headers=WRITE).json()
    base = f"/api/v1/notebooks/{nb['id']}/sources"
    before = b"# Original bytes"
    after = b"# Proposed bytes"

    def upload(name: str, body: bytes):
        response = client.post(base, files={"file": (name, body, "text/markdown")}, headers=WRITE)
        assert response.status_code == 201, response.text
        return response.json()

    source = upload("first.md", before)
    if failure == "duplicate":
        upload("second.md", after)
    else:
        # Deferred validation fails on commit after both file staging and SQL updates succeed.
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute(
                "CREATE TABLE audit_edit_guard (required_notebook TEXT "
                "REFERENCES notebooks(id) DEFERRABLE INITIALLY DEFERRED)"
            )
            conn.execute(
                f"CREATE TRIGGER audit_deferred_failure AFTER UPDATE OF version ON sources "
                f"WHEN NEW.id = '{source['id']}' BEGIN "
                "INSERT INTO audit_edit_guard VALUES ('synthetic-missing-notebook'); END"
            )

    safe_client = TestClient(app, base_url="http://127.0.0.1:8146", raise_server_exceptions=False)
    try:
        result = safe_client.put(
            f"{base}/{source['id']}/content", json={"content": after.decode()}, headers=WRITE,
        )
        assert safe_client.get(f"{base}/{source['id']}/file").content == before
        stored = next(row for row in safe_client.get(base).json() if row["id"] == source["id"])
        assert stored["version"] == source["version"]
        assert stored["sha256"] == source["sha256"]
        assert result.status_code == (409 if failure == "duplicate" else 503)
    finally:
        safe_client.close()


def test_superseded_markdown_copy_can_be_cleaned_after_restart(isolated_client, monkeypatch: pytest.MonkeyPatch):
    client, workspace = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "Synthetic cleanup"}, headers=WRITE).json()
    base = f"/api/v1/notebooks/{nb['id']}/sources"
    upload = client.post(base, files={"file": ("training.md", b"# Old draft", "text/markdown")}, headers=WRITE)
    assert upload.status_code == 201
    source_id = upload.json()["id"]
    with workspace.lease() as store, store.transaction(write=False) as conn:
        old = conn.execute("SELECT storage_key FROM sources WHERE id = ?", (source_id,)).fetchone()
        old_path = sources.source_path(store, old)
        root = store.root

    with monkeypatch.context() as patch:
        patch.setattr(sources, "_remove_file_with_retry", lambda *args, **kwargs: False)
        result = client.put(f"{base}/{source_id}/content", json={"content": "# New draft"}, headers=WRITE)
        assert result.status_code == 200
        with workspace.lease() as store, store.transaction(write=False) as conn:
            assert conn.execute("SELECT storage_key FROM superseded_source_files").fetchone()[0] == old["storage_key"]
            current = conn.execute("SELECT storage_key FROM sources WHERE id = ?", (source_id,)).fetchone()
            current_path = sources.source_path(store, current)
        assert old_path.read_bytes() == b"# Old draft"
        assert current_path.read_bytes() == b"# New draft"

    restarted = WorkspaceManager(config_root=workspace.config_root, data_root=root)
    sources.run_pending_source_cleanups(restarted)
    assert not old_path.exists()
    assert current_path.read_bytes() == b"# New draft"


def test_multisource_memories_and_deliberate_guidance_default_off(isolated_client):
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "宏观经济学"}, headers=WRITE).json()
    nb_id = nb["id"]

    # Verify deliberate_memory_guidance defaults to False globally & per course
    global_cfg = client.get("/api/v1/settings/learning").json()
    assert global_cfg["deliberate_memory_guidance"] is False
    course_cfg = client.get(f"/api/v1/notebooks/{nb_id}/learning-settings").json()
    assert course_cfg["effective"]["deliberate_memory_guidance"] is False

    # Seed one active mistake and one struggling flashcard directly
    now = utc_now()
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO forge_mistakes (
                    id, notebook_id, question_fingerprint, question_type, stem, options_json, answer_json,
                    explanation, knowledge_point, source_citation, wrong_count,
                    retry_correct_count, is_removed, user_note, tags_json, created_at, updated_at
                ) VALUES (?, ?, 'fp-liquidity-trap', 'single_choice', 'IS-LM 模型中流动性陷阱表现为？', '[]', '"A"',
                    '利率极低时货币政策失效。', '流动性陷阱', 'macro.pdf', 3, 0, 0, '', '[]', ?, ?)
                """,
                (str(uuid.uuid4()), nb_id, now, now),
            )
            conn.execute(
                """
                INSERT INTO forge_flashcards (
                    id, notebook_id, card_type, front, back, source_citation,
                    due_at, fsrs_state_json, reps, lapses, state, created_at, updated_at
                ) VALUES (?, ?, 'qa', '什么是菲利普斯曲线？', '反映失业率与通胀率短期权衡。', 'macro.pdf',
                    ?, '{}', 2, 2, 3, ?, ?)
                """,
                (str(uuid.uuid4()), nb_id, now, now, now),
            )

        with store.transaction(write=False) as conn:
            guidance = collect_deliberate_weak_memory_guidance(
                conn,
                notebook_id=nb_id,
                question="请讲一下流动性陷阱和货币政策失效",
            )
            assert guidance is not None
            assert "高频错题" in guidance
            assert "流动性陷阱" in guidance

    memories = client.get(f"/api/v1/notebooks/{nb_id}/memories").json()
    categories = {m["category"] for m in memories}
    assert "mistake" in categories
    assert "flashcard" in categories


def test_course_overview_subject_exam_date_and_ai_generate(isolated_client, monkeypatch):
    from backend.workspace.forge.llm_bridge import ForgeLLMResult

    client, _ws = isolated_client
    nb = client.post(
        "/api/v1/notebooks",
        json={"title": "微观经济学", "subject_category": "经济学", "exam_date": "2027-01-15"},
        headers=WRITE,
    ).json()
    assert nb["subject_category"] == "经济学"
    assert nb["exam_date"] == "2027-01-15"

    # Empty notebook overview generation returns 400 cleanly
    empty_gen = client.post(
        f"/api/v1/notebooks/{nb['id']}/overview/generate",
        headers=WRITE,
    )
    assert empty_gen.status_code == 400

    # Upload a source and generate overview via mocked LLM (must NOT silently fall back!)
    up = client.post(
        f"/api/v1/notebooks/{nb['id']}/sources",
        files={"file": ("micro_notes.md", b"# Micro\nConsumer theory & market equilibrium.", "text/markdown")},
        headers=WRITE,
    )
    assert up.status_code == 201

    seen_schema: dict[str, object] = {}

    async def _fake_overview_call(target, *, system_instructions, user_prompt, json_schema=None, schema_name=None, **kwargs):
        seen_schema["schema_name"] = schema_name
        seen_schema["has_json_schema"] = isinstance(json_schema, dict)
        return ForgeLLMResult(
            text='{"description":"本课系统梳理消费者行为、弹性分析与市场均衡模型，适合期中与期末综合复习。","subject_category":"微观经济学"}',
            generation_mode="llm",
            provider_name="Stub AI",
            model=target.model_id,
        )

    monkeypatch.setattr("backend.workspace.forge.llm_bridge.call_forge_llm_with_runtime", _fake_overview_call)

    gen = client.post(
        f"/api/v1/notebooks/{nb['id']}/overview/generate",
        headers=WRITE,
    )
    assert gen.status_code == 200
    assert gen.headers.get("X-Overview-Source") == "ai"
    assert seen_schema == {"schema_name": "course_overview_summary", "has_json_schema": True}
    body = gen.json()
    assert "消费者行为" in body["description"]
    assert body["subject_category"] == "微观经济学"

    # When LLM call fails, fallback must explicitly signal X-Overview-Source: fallback
    async def _boom(*args, **kwargs):
        raise RuntimeError("upstream unavailable")

    monkeypatch.setattr("backend.workspace.forge.llm_bridge.call_forge_llm_with_runtime", _boom)
    fb = client.post(f"/api/v1/notebooks/{nb['id']}/overview/generate", headers=WRITE)
    assert fb.status_code == 200
    assert fb.headers.get("X-Overview-Source") == "fallback"
    assert "微观经济学" in fb.json()["description"]
