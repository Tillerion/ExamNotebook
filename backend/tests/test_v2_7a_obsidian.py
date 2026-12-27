"""V2-7a Regression tests: Local Obsidian Vault mount, wikilink retrieval, and additive sync."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
from threading import Event
import time
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.common import WorkspaceError
from backend.workspace.concept_graph import _collect_course_curriculum_evidence
from backend.workspace.db import WorkspaceManager, utc_now
from backend.workspace.forge import llm_bridge
from backend.workspace.forge.grounding import collect_course_evidence
from backend.workspace.knowledge.contracts import RankedChunk, StoredChunk, TextLocator
from backend.workspace.knowledge.index_store import load_current_chunks, load_source_outlines
from backend.workspace.knowledge.turns import _validate_selected_sources
from backend.workspace.obsidian import mount_service, vault_fs
from backend.workspace.obsidian.mount_service import (
    expand_obsidian_wikilink_neighbors,
    refresh_mounted_obsidian_files_fast,
    scan_and_sync_live_mount,
)
from backend.workspace.obsidian.sync_service import USER_NOTES_END, USER_NOTES_START
from backend.workspace.obsidian.vault_fs import (
    parse_obsidian_markdown,
    read_vault_markdown_tolerant,
    resolve_vault_path,
    write_vault_text_atomic,
)

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


def _build_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[TestClient, WorkspaceManager]:
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "config"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    ws = WorkspaceManager()
    app.state.workspace = ws
    return TestClient(app, base_url="http://127.0.0.1:8146"), ws


def _seed_rich_course(ws: WorkspaceManager) -> tuple[str, str]:
    nb_id = str(uuid.uuid4())
    now = utc_now()
    book_id = str(uuid.uuid4())
    ch_id = str(uuid.uuid4())
    note_id = str(uuid.uuid4())
    asset_id = str(uuid.uuid4())
    src_id = str(uuid.uuid4())
    node1 = str(uuid.uuid4())
    node2 = str(uuid.uuid4())
    conv_id = str(uuid.uuid4())
    msg_u = str(uuid.uuid4())
    msg_a = str(uuid.uuid4())

    with ws.lease() as store:
        orig_rel = f"{nb_id}/{src_id}.md"
        orig_path = store.originals / orig_rel
        orig_path.parent.mkdir(parents=True, exist_ok=True)
        orig_bytes = "# 课程讲义原件\n\n两阶段封锁协议保证冲突可串行化。\n".encode("utf-8")
        orig_path.write_bytes(orig_bytes)

        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO notebooks (id, title, description, archived, created_at, updated_at) "
                "VALUES (?, '数据库内核原理', '事务与索引', 0, ?, ?)",
                (nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, "
                "created_at, version, index_status, kind) "
                "VALUES (?, ?, '数据库讲义.md', ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')",
                (src_id, nb_id, orig_rel, len(orig_bytes), uuid.uuid4().hex, now),
            )
            # Study book
            conn.execute(
                "INSERT INTO forge_books (id, notebook_id, title, subtitle, depth_preset, status, "
                "config_json, meta_json, source_ids_json, conversation_ids_json, revision, created_at, updated_at) "
                "VALUES (?, ?, '数据库精讲教材', '事务篇', 'standard', 'active', '{}', '{}', '[]', '[]', 1, ?, ?)",
                (book_id, nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO forge_book_chapters (id, book_id, notebook_id, chapter_index, title, goal, status, "
                "priority_flag, estimated_minutes, key_concepts_json, error_message, compiled_model, revision, created_at, updated_at) "
                "VALUES (?, ?, ?, 1, 'ACID 与隔离级别', '掌握隔离级别', 'ready', 'focus', 10, '[]', '', 'Mock', 1, ?, ?)",
                (ch_id, book_id, nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO forge_book_blocks (id, chapter_id, book_id, notebook_id, block_index, block_type, title, "
                "content_json, source_refs_json, revision, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, 'concept', '1.1 事务核心', ?, '[]', 1, ?, ?)",
                (
                    str(uuid.uuid4()),
                    ch_id,
                    book_id,
                    nb_id,
                    json.dumps({"markdown": "==事务是不可分割逻辑单元==。"}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            # Report, Exam Paper, Mindmap
            conn.execute(
                "INSERT INTO forge_assets (id, notebook_id, kind, title, content_markdown, revision, created_at, updated_at) "
                "VALUES (?, ?, 'report', '事务隔离专题报告', '# 事务隔离\n\nMVCC 提升并发度。', 1, ?, ?)",
                (str(uuid.uuid4()), nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO forge_assets (id, notebook_id, kind, title, content_markdown, revision, created_at, updated_at) "
                "VALUES (?, ?, 'exam_paper', '期中模拟卷 A', '# 期中模拟卷 A\n\n1. 解释脏读。', 1, ?, ?)",
                (str(uuid.uuid4()), nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO forge_assets (id, notebook_id, kind, title, content_markdown, revision, created_at, updated_at) "
                "VALUES (?, ?, 'mindmap', '事务知识导图', '# 事务\n## 隔离级别\n- 脏读\n- 幻读\n## 恢复\n- WAL', 1, ?, ?)",
                (str(uuid.uuid4()), nb_id, now, now),
            )
            # Mistakes (2 items across 2 topics)
            for idx, (kp, stem, ans) in enumerate(
                [
                    ("隔离级别", "读取未提交数据属于哪种异常？", "脏读"),
                    ("崩溃恢复", "ARIES 恢复三阶段的正确顺序是？", "Analysis-Redo-Undo"),
                ],
                start=1,
            ):
                conn.execute(
                    "INSERT INTO forge_mistakes (id, notebook_id, question_fingerprint, question_type, stem, "
                    "options_json, answer_json, explanation, knowledge_point, difficulty, retry_correct_count, "
                    "wrong_count, user_note, tags_json, reasons_json, hint, saved_as_good, is_removed, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'single_choice', ?, '[\"A\",\"B\"]', ?, '详细解析', ?, 'default', 0, 2, '易混点', "
                    "'[\"期末高频\"]', '[\"概念混淆\"]', '看定义', ?, 0, ?, ?)",
                    (
                        str(uuid.uuid4()),
                        nb_id,
                        f"fp-{idx}",
                        stem,
                        json.dumps(ans, ensure_ascii=False),
                        kp,
                        1 if idx == 1 else 0,
                        now,
                        now,
                    ),
                )
            # Concept Graph
            conn.execute(
                "INSERT INTO course_concept_nodes (id, notebook_id, title, node_type, summary, chapter_label, priority_tier, status, created_at, updated_at) "
                "VALUES (?, ?, 'MVCC', 'concept', '多版本并发控制', '第1章', 'red', 'active', ?, ?)",
                (node1, nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO course_concept_nodes (id, notebook_id, title, node_type, summary, chapter_label, priority_tier, status, created_at, updated_at) "
                "VALUES (?, ?, 'ReadView', 'concept', '快照可见性视图', '第1章', 'yellow', 'active', ?, ?)",
                (node2, nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO course_concept_edges (id, notebook_id, from_node_id, to_node_id, relation, created_at) "
                "VALUES (?, ?, ?, ?, 'depends_on', ?)",
                (str(uuid.uuid4()), nb_id, node1, node2, now),
            )
            # Note + Note asset image
            conn.execute(
                "INSERT INTO notes (id, notebook_id, title, markdown, created_at, updated_at) "
                "VALUES (?, ?, '课堂随记', ?, ?, ?)",
                (
                    note_id,
                    nb_id,
                    f"核心结论如下：\n\n![图](/api/v1/notebooks/{nb_id}/notes/{note_id}/assets/{asset_id})\n",
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO note_assets (id, notebook_id, note_id, filename, mime, byte_size, sha256, content_blob, created_at) "
                "VALUES (?, ?, ?, 'diagram.png', 'image/png', 8, ?, ?, ?)",
                (asset_id, nb_id, note_id, uuid.uuid4().hex, b"\x89PNG\r\n\x1a\n", now),
            )
            # Flashcard
            conn.execute(
                "INSERT INTO forge_flashcards (id, notebook_id, card_type, front, back, due_at, created_at, updated_at) "
                "VALUES (?, ?, 'qa', 'WAL 全称是什么？', 'Write-Ahead Logging（预写日志）', ?, ?, ?)",
                (str(uuid.uuid4()), nb_id, now, now, now),
            )
            # Quiz
            conn.execute(
                "INSERT INTO forge_quiz_sessions (id, notebook_id, title, mode, questions_json, total_count, correct_count, status, created_at, updated_at) "
                "VALUES (?, ?, '第一章快测', 'instant', ?, 1, 1, 'completed', ?, ?)",
                (
                    str(uuid.uuid4()),
                    nb_id,
                    json.dumps([{"stem": "ACID 中 D 指？", "answer": "持久性", "explanation": "Durability"}], ensure_ascii=False),
                    now,
                    now,
                ),
            )
            for mode, kind in (("instant", "short_answer"), ("mock", "single_choice")):
                conn.execute(
                    "INSERT INTO forge_quiz_sessions (id,notebook_id,title,mode,questions_json,total_count,status,created_at,updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 1, 'in_progress', ?, ?)",
                    (str(uuid.uuid4()), nb_id, mode, mode, json.dumps([{
                        "index": 0, "type": kind, "stem": f"待提交 {mode}", "answer": "保密答案", "explanation": "保密解析",
                    }]), now, now),
                )
            # Conversation
            conn.execute(
                "INSERT INTO conversations (id, notebook_id, title, created_at, updated_at) "
                "VALUES (?, ?, 'MVCC 追问', ?, ?)",
                (conv_id, nb_id, now, now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, role, position, content_json, created_at) "
                "VALUES (?, ?, 'user', 1, ?, ?)",
                (msg_u, conv_id, json.dumps({"text": "RC 和 RR 差别？"}, ensure_ascii=False), now),
            )
            conn.execute(
                "INSERT INTO messages (id, conversation_id, role, position, content_json, created_at) "
                "VALUES (?, ?, 'assistant', 2, ?, ?)",
                (
                    msg_a,
                    conv_id,
                    json.dumps({"parts": [{"kind": "markdown", "markdown": "区别在 ReadView 生成时机。"}]}, ensure_ascii=False),
                    now,
                ),
            )
            # Learning Profile
            conn.execute(
                "INSERT INTO course_profile_summaries (notebook_id, summary_markdown, updated_at) "
                "VALUES (?, '总体掌握良好，重点巩固隔离级别边界。', ?)",
                (nb_id, now),
            )
            # Interactive HTML
            conn.execute(
                "INSERT INTO forge_html_artifacts (id, notebook_id, title, page_type, current_revision, current_html, created_at, updated_at) "
                "VALUES (?, ?, 'B+树模拟器', 'simulator', 1, '<!doctype html><html><body>OK</body></html>', ?, ?)",
                (str(uuid.uuid4()), nb_id, now, now),
            )
    return nb_id, note_id


def test_vault_security_path_containment_and_utf8_guards(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".obsidian").mkdir()

    # Path escape blocked
    with pytest.raises(WorkspaceError) as exc_escape:
        resolve_vault_path(vault, "../outside.md", for_write=True)
    assert exc_escape.value.code == "vault_path_escape"

    # Protected internal directory write blocked
    with pytest.raises(WorkspaceError) as exc_prot:
        resolve_vault_path(vault, ".obsidian/app.json", for_write=True)
    assert exc_prot.value.code == "vault_protected_dir"

    # Strict UTF-8 write rejects lone surrogate
    with pytest.raises(WorkspaceError) as exc_utf8:
        write_vault_text_atomic(vault, "bad.md", "invalid \ud800 surrogate")
    assert exc_utf8.value.code == "invalid_utf8_content"

    # Tolerant read handles GBK without crashing
    gbk_file = vault / "legacy_gbk.md"
    gbk_file.write_bytes("中文旧编码笔记".encode("gb18030"))
    text, _sha, had_warn = read_vault_markdown_tolerant(gbk_file)
    assert "中文旧编码笔记" in text
    assert had_warn is True

    # OFM parser skips code blocks & extracts frontmatter/tags/wikilinks/embeds
    parsed = parse_obsidian_markdown(
        "---\ntags:\n  - 数据库/事务\n---\n正文提到 [[MVCC|多版本]] 与 [[ReadView#创建]] 还有 ![[图1.png]] 和 #期末重点。\n"
        "```python\n#fake_tag [[FakeLink]]\n```\n"
    )
    assert "数据库/事务" in parsed.tags
    assert "期末重点" in parsed.tags
    assert "fake_tag" not in parsed.tags
    assert parsed.wikilinks == ["MVCC", "ReadView"]
    assert parsed.embeds == ["图1.png"]


@pytest.mark.parametrize("state", ["vault_disabled", "legacy_stale_binding"])
def test_inactive_obsidian_vault_hides_mirrors_and_keeps_cached_revision(monkeypatch, tmp_path, state):
    client, manager = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(manager)
    base = f"/api/v1/notebooks/{notebook_id}"
    vault_path = tmp_path / "DisablableVault"
    (vault_path / ".obsidian").mkdir(parents=True)
    original = vault_path / "deactivation-example.md"
    marker = "ISOLATED_OBSIDIAN_DISABLE_SENTINEL"
    original.write_text(f"# 可停用资料\n\n{marker}", encoding="utf-8")
    vault = client.post("/api/v1/obsidian/vaults", headers=WRITE, json={
        "name": "Disablable Vault", "root_path": str(vault_path),
    })
    assert vault.status_code == 200, vault.text
    vault_id = vault.json()["id"]
    binding = client.put(f"{base}/obsidian/binding", headers=WRITE, json={
        "vault_id": vault_id, "mount_mode": "folder", "mount_value": "",
        "mount_enabled": True, "scan_now": True,
    })
    assert binding.status_code == 200, binding.text
    source = next(row for row in client.get(f"{base}/sources").json() if row.get("obsidian_link"))
    assert source["index_status"] == "ready"
    overview_prompts = []

    async def capture_overview(_runtime, *, user_prompt, **_kwargs):
        overview_prompts.append(user_prompt)
        return SimpleNamespace(text='{"description": "合成课程简介", "subject_category": "计算机"}')

    monkeypatch.setattr(llm_bridge, "resolve_forge_provider_runtime", lambda _conn: object())
    monkeypatch.setattr(llm_bridge, "call_forge_llm_with_runtime", capture_overview)
    assert client.post(f"{base}/overview/generate", headers=WRITE).headers["X-Overview-Source"] == "ai"
    assert marker in overview_prompts[-1]

    vault_url = f"/api/v1/obsidian/vaults/{vault_id}"
    if state == "vault_disabled":
        assert client.patch(vault_url, headers=WRITE, json={"enabled": False}).status_code == 200
    else:
        replacement_path = tmp_path / "ReplacementVault"
        (replacement_path / ".obsidian").mkdir(parents=True)
        replacement = client.post("/api/v1/obsidian/vaults", headers=WRITE, json={
            "name": "Replacement Vault", "root_path": str(replacement_path),
        })
        assert replacement.status_code == 200, replacement.text
        # An old version updated the binding without retiring the former vault's mirrors.
        with manager.lease() as store, store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE obsidian_course_bindings SET vault_id = ? WHERE notebook_id = ?",
                (replacement.json()["id"], notebook_id),
            )

    assert source["id"] not in {row["id"] for row in client.get(f"{base}/sources").json()}
    assert client.get(f"{base}/obsidian/binding").json()["binding"]["mounted_notes"] == []
    assert client.get(f"{base}/sources/{source['id']}/file").status_code == 404
    assert client.post(f"{base}/overview/generate", headers=WRITE).headers["X-Overview-Source"] == "ai"
    assert len(overview_prompts) == 2
    assert source["filename"] not in overview_prompts[-1]
    assert marker not in overview_prompts[-1]

    with manager.lease() as store, store.transaction(write=False) as conn:
        assert conn.execute("SELECT 1 FROM sources WHERE id = ?", (source["id"],)).fetchone() is not None
        with pytest.raises(WorkspaceError, match="所选资料不存在"):
            _validate_selected_sources(conn, notebook_id, [source["id"]])
        with pytest.raises(WorkspaceError, match="所选资料不存在"):
            load_current_chunks(conn, notebook_id, [source["id"]])
        assert load_source_outlines(conn, notebook_id, [source["id"]]) == {}
        assert marker not in collect_course_evidence(conn, notebook_id).render_prompt_context()
        with pytest.raises(WorkspaceError) as exc:
            collect_course_evidence(conn, notebook_id, source_ids=[source["id"]], allow_empty_evidence=True)
        assert exc.value.code == "forge_sources_unavailable"

        for ids in (None, [source["id"]]):
            curriculum = _collect_course_curriculum_evidence(conn, notebook_id, source_ids=ids)
            assert source["filename"] not in curriculum["filenames"]
            assert marker not in str(curriculum["chunk_snippets"])

    if state == "vault_disabled":
        assert client.patch(vault_url, headers=WRITE, json={"enabled": True}).status_code == 200
    else:
        with manager.lease() as store, store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE obsidian_course_bindings SET vault_id = ? WHERE notebook_id = ?",
                (vault_id, notebook_id),
            )

    after = next(row for row in client.get(f"{base}/sources").json() if row["id"] == source["id"])
    assert after["version"] == source["version"]
    assert client.get(f"{base}/sources/{source['id']}/file").text.endswith(marker)
    assert original.read_text(encoding="utf-8").endswith(marker)


@pytest.mark.parametrize("partial_reason", ["unreadable_note", "course_limit"])
def test_incomplete_obsidian_scan_keeps_existing_mirrors(monkeypatch, tmp_path, partial_reason):
    client, manager = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(manager)
    base = f"/api/v1/notebooks/{notebook_id}"
    root = tmp_path / "PartialScanVault"
    (root / ".obsidian").mkdir(parents=True)
    original = root / "z-existing.md"
    original.write_text("# 已挂载的合成资料", encoding="utf-8")
    (root / "a-existing.md").write_text("# 另一份已挂载资料", encoding="utf-8")

    vault = client.post("/api/v1/obsidian/vaults", headers=WRITE, json={
        "name": "Partial Scan Vault", "root_path": str(root),
    })
    assert vault.status_code == 200, vault.text
    mounted = client.put(f"{base}/obsidian/binding", headers=WRITE, json={
        "vault_id": vault.json()["id"], "mount_enabled": True, "scan_now": True,
    })
    assert mounted.status_code == 200, mounted.text
    source = next(row for row in client.get(f"{base}/sources").json() if row["filename"] == original.name)
    assert source["index_status"] == "ready"

    with monkeypatch.context() as patch:
        if partial_reason == "unreadable_note":
            read = vault_fs.read_vault_markdown_tolerant

            def read_with_temporary_failure(path):
                if path == original:
                    raise PermissionError("Simulated temporary read failure")
                return read(path)

            patch.setattr(vault_fs, "read_vault_markdown_tolerant", read_with_temporary_failure)
        else:
            (root / "b-new.md").write_text("# 触发测试数量上限", encoding="utf-8")
            patch.setattr(mount_service, "MAX_MOUNT_NOTES", 2)

        result = client.post(f"{base}/obsidian/mount/scan", headers=WRITE)
        assert result.status_code == 200, result.text
        scan = result.json()["scan"]
        assert scan["warnings"]
        assert scan["removed"] == 0
        assert scan["added"] == 0
        assert scan["scan_complete"] is False
        current = next(row for row in client.get(f"{base}/sources").json() if row["id"] == source["id"])
        assert current["version"] == source["version"]
        assert current["index_status"] == "ready"
        assert client.get(f"{base}/sources/{source['id']}/file").text == original.read_text(encoding="utf-8")

    original.unlink()
    result = client.post(f"{base}/obsidian/mount/scan", headers=WRITE)
    assert result.status_code == 200, result.text
    assert result.json()["scan"]["scan_complete"] is True
    assert result.json()["scan"]["removed"] == 1
    assert client.get(f"{base}/sources/{source['id']}/file").status_code == 404


def test_partial_new_obsidian_scope_keeps_previous_binding(monkeypatch, tmp_path):
    client, manager = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(manager)
    base = f"/api/v1/notebooks/{notebook_id}"
    root = tmp_path / "ScopedVault"
    for name in (".obsidian", "Old", "New"):
        (root / name).mkdir(parents=True)
    old = root / "Old" / "prior-scope.md"
    old.write_text("# 原筛选范围", encoding="utf-8")
    new = root / "New" / "next-scope.md"
    new.write_text("# 新筛选范围", encoding="utf-8")
    vault = client.post("/api/v1/obsidian/vaults", headers=WRITE, json={
        "name": "Scoped Vault", "root_path": str(root),
    })
    assert vault.status_code == 200, vault.text
    payload = {
        "vault_id": vault.json()["id"], "mount_mode": "folder", "mount_enabled": True, "scan_now": True,
    }
    binding_path = f"{base}/obsidian/binding"
    assert client.put(binding_path, headers=WRITE, json={**payload, "mount_value": "Old"}).status_code == 200
    original = next(item for item in client.get(f"{base}/sources").json() if item.get("obsidian_link"))
    assert original["obsidian_link"]["rel_path"] == "Old/prior-scope.md"

    read = vault_fs.read_vault_markdown_tolerant

    def simulated_lock(path):
        if path == new:
            raise PermissionError("Simulated lock inside the new folder")
        return read(path)

    with monkeypatch.context() as patch:
        patch.setattr(vault_fs, "read_vault_markdown_tolerant", simulated_lock)
        rejected = client.put(binding_path, headers=WRITE, json={**payload, "mount_value": "New"})
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["code"] == "obsidian_scan_incomplete"

    current = client.get(binding_path).json()["binding"]
    assert current["mount_value"] == "Old"
    assert client.get(f"{base}/sources/{original['id']}/file").text == old.read_text(encoding="utf-8")

    rescanned = client.put(binding_path, headers=WRITE, json={**payload, "mount_value": "New"})
    assert rescanned.status_code == 200, rescanned.text
    assert rescanned.json()["scan"]["removed"] == 1
    active = [item for item in client.get(f"{base}/sources").json() if item.get("obsidian_link")]
    assert [item["obsidian_link"]["rel_path"] for item in active] == ["New/next-scope.md"]
    assert old.is_file() and new.is_file()


@pytest.mark.parametrize("newer_refresh", ["fast", "full"])
def test_delayed_obsidian_scan_does_not_overwrite_newer_version(monkeypatch, tmp_path, newer_refresh):
    client, manager = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(manager)
    base = f"/api/v1/notebooks/{notebook_id}"
    root = tmp_path / "ConcurrentScanVault"
    (root / ".obsidian").mkdir(parents=True)
    original = root / "race.md"
    last_mtime = 0

    def save_note(text: str):
        nonlocal last_mtime
        original.write_text(text, encoding="utf-8")
        last_mtime = max(original.stat().st_mtime_ns, last_mtime + 1_000_000_000)
        os.utime(original, ns=(last_mtime, last_mtime))

    save_note("# 已入库的初版")
    vault = client.post("/api/v1/obsidian/vaults", headers=WRITE, json={
        "name": "Concurrent Scan Vault", "root_path": str(root),
    })
    assert vault.status_code == 200, vault.text
    apply = client.put(f"{base}/obsidian/binding", headers=WRITE, json={
        "vault_id": vault.json()["id"], "mount_enabled": True, "scan_now": True,
    })
    assert apply.status_code == 200, apply.text
    source = next(row for row in client.get(f"{base}/sources").json() if row.get("obsidian_link"))
    file_url = f"{base}/sources/{source['id']}/file"

    save_note("# 较早读取的正文")
    previous_scan_read = Event()
    allow_previous_publish = Event()
    prepare = mount_service.prepare_live_mount_scan

    def wait_after_read(*args, **kwargs):
        result = prepare(*args, **kwargs)
        if result.files[0].text == "# 较早读取的正文":
            previous_scan_read.set()
            assert allow_previous_publish.wait(5), "Newer scan did not finish"
        return result

    monkeypatch.setattr(mount_service, "prepare_live_mount_scan", wait_after_read)
    with ThreadPoolExecutor(max_workers=1) as executor:
        previous = executor.submit(scan_and_sync_live_mount, manager, notebook_id)
        try:
            assert previous_scan_read.wait(5), "Earlier scan never read its snapshot"
            save_note("# 必须保留的最新版")
            if newer_refresh == "fast":
                assert refresh_mounted_obsidian_files_fast(manager, notebook_id) == 1
            else:
                assert scan_and_sync_live_mount(manager, notebook_id)["updated"] == 1
            assert client.get(file_url).text == "# 必须保留的最新版"
        finally:
            allow_previous_publish.set()
        rejected_code = None
        try:
            previous.result(timeout=5)
        except WorkspaceError as exc:
            rejected_code = exc.code

    assert client.get(file_url).text == "# 必须保留的最新版"
    assert rejected_code == "obsidian_scan_outdated"
    reloaded = next(row for row in client.get(f"{base}/sources").json() if row["id"] == source["id"])
    assert reloaded["version"] == source["version"] + 1
    assert reloaded["index_status"] == "ready"


@pytest.mark.parametrize("scan_now", [True, False])
def test_rebinding_retires_old_vault_sources_and_index(monkeypatch, tmp_path, scan_now):
    client, manager = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(manager)
    base = f"/api/v1/notebooks/{notebook_id}"

    def register_vault(name: str) -> tuple[str, Path]:
        vault = tmp_path / name
        (vault / ".obsidian").mkdir(parents=True)
        original = vault / f"{name}.md"
        original.write_text(f"# {name} synthetic content", encoding="utf-8")
        response = client.post("/api/v1/obsidian/vaults", headers=WRITE, json={
            "name": name, "root_path": str(vault), "default_sync_subdir": "ExamNotebook",
        })
        assert response.status_code == 200, response.text
        return response.json()["id"], original

    def bind(vault_id: str, scan: bool):
        return client.put(f"{base}/obsidian/binding", headers=WRITE, json={
            "vault_id": vault_id, "mount_mode": "folder", "mount_value": "",
            "mount_enabled": True, "scan_now": scan,
        })

    first_vault, first_original = register_vault("FirstVault")
    second_vault, second_original = register_vault("SecondVault")
    original_before = first_original.read_bytes()
    assert bind(first_vault, True).status_code == 200
    first_source = next(row for row in client.get(f"{base}/sources").json() if row.get("obsidian_link"))
    assert first_source["index_status"] == "ready"

    # A preview can target a different vault without committing any binding or dropping a mirror.
    before = client.get(f"{base}/obsidian/binding").json()["binding"]
    draft = {"vault_id": second_vault, "sync_target_subdir": "draft"}
    preview = client.post(f"{base}/obsidian/sync/preview", headers=WRITE, json=draft)
    assert preview.status_code == 200, preview.text
    assert preview.json()["vault_id"] == second_vault
    assert preview.json()["target_subdir"] == "draft"
    assert client.get(f"{base}/obsidian/binding").json()["binding"] == before
    assert client.get(f"{base}/sources/{first_source['id']}/file").status_code == 200
    assert not (second_original.parent / "draft").exists()
    for stale in (None, "obsolete"):
        rejected = client.put(f"{base}/obsidian/binding", headers=WRITE,
                              json={**draft, "base_updated_at": stale})
        assert rejected.status_code == 409, rejected.text
    assert client.get(f"{base}/obsidian/binding").json()["binding"] == before

    rebound = bind(second_vault, scan_now)
    assert rebound.status_code == 200, rebound.text
    for expected in ({"vault_id": first_vault}, {"base_updated_at": before["updated_at"]}):
        rejected = client.post(f"{base}/obsidian/sync/run", headers=WRITE,
                               json={**expected, "sync_target_subdir": "stale"})
        assert rejected.status_code == 409, rejected.text
    assert not (second_original.parent / "stale").exists()
    live = [row for row in client.get(f"{base}/sources").json() if row.get("obsidian_link")]
    assert {row["obsidian_link"]["vault_id"] for row in live} == ({second_vault} if scan_now else set())
    assert client.get(f"{base}/sources/{first_source['id']}/file").status_code == 404
    with manager.lease() as store, store.transaction(write=False) as conn:
        assert conn.execute("SELECT 1 FROM source_chunks WHERE source_id = ?", (first_source["id"],)).fetchone() is None
    assert first_original.read_bytes() == original_before
    assert second_original.is_file()


@pytest.mark.parametrize("refresh_mode", ["full", "fast"])
def test_obsidian_refresh_commit_failure_preserves_mirror(monkeypatch, tmp_path, refresh_mode):
    client, manager = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(manager)
    vault = tmp_path / "SyntheticVault"
    scoped = vault / "Study"
    scoped.mkdir(parents=True)
    (vault / ".obsidian").mkdir()
    material = scoped / "exercise.md"
    old = "# Original synthetic material"
    new = "# Updated synthetic material"
    material.write_text(old, encoding="utf-8")
    removed_material = scoped / "removed.md"
    if refresh_mode == "full":
        removed_material.write_text("# Synthetic material to remove from the fixture", encoding="utf-8")
    registration = client.post("/api/v1/obsidian/vaults", headers=WRITE, json={
        "name": "Synthetic Vault", "root_path": str(vault), "default_sync_subdir": "ExamNotebook",
    })
    assert registration.status_code == 200, registration.text
    base = f"/api/v1/notebooks/{notebook_id}"
    binding = client.put(f"{base}/obsidian/binding", headers=WRITE, json={
        "vault_id": registration.json()["id"], "mount_mode": "folder", "mount_value": "Study",
        "mount_enabled": True, "scan_now": True,
    })
    assert binding.status_code == 200, binding.text
    mounted = {row["filename"]: row for row in client.get(f"{base}/sources").json() if row.get("obsidian_link")}
    source = mounted["exercise.md"]
    if refresh_mode == "full":
        removed_material.unlink()
    with manager.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "CREATE TABLE audit_mount_guard (required_notebook TEXT "
            "REFERENCES notebooks(id) DEFERRABLE INITIALLY DEFERRED)"
        )
        conn.execute(
            f"CREATE TRIGGER audit_mount_failure AFTER UPDATE OF version ON sources "
            f"WHEN NEW.id = '{source['id']}' BEGIN "
            "INSERT INTO audit_mount_guard VALUES ('synthetic-missing-notebook'); END"
        )
    modified = material.stat().st_mtime + 2
    material.write_text(new, encoding="utf-8")
    os.utime(material, (modified, modified))
    refresh = scan_and_sync_live_mount if refresh_mode == "full" else refresh_mounted_obsidian_files_fast
    with pytest.raises(WorkspaceError) as rejected:
        refresh(manager, notebook_id)
    assert client.get(f"{base}/sources/{source['id']}/file").text == old
    assert isinstance(rejected.value.__cause__, sqlite3.IntegrityError)
    assert material.read_text(encoding="utf-8") == new
    if refresh_mode == "full":
        prior_source_id = mounted["removed.md"]["id"]
        assert client.get(f"{base}/sources/{prior_source_id}/file").status_code == 200
    with manager.lease() as store, store.transaction(write=True) as conn:
        conn.execute("DROP TRIGGER audit_mount_failure")
    refresh(manager, notebook_id)
    updated = next(row for row in client.get(f"{base}/sources").json() if row["id"] == source["id"])
    assert updated["version"] == source["version"] + 1
    assert updated["index_status"] == "ready"
    assert client.get(f"{base}/sources/{source['id']}/file").text == new
    if refresh_mode == "full":
        assert client.get(f"{base}/sources/{prior_source_id}/file").status_code == 404


def test_obsidian_mount_modes_readonly_guard_and_wikilink_expansion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, ws = _build_client(monkeypatch, tmp_path)
    nb_id, _ = _seed_rich_course(ws)

    vault = tmp_path / "MyVault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "数据库").mkdir()
    (vault / "私人日记").mkdir()

    note_a = vault / "数据库" / "事务隔离.md"
    note_b = vault / "数据库" / "MVCC原理.md"
    note_private = vault / "私人日记" / "2026日记.md"
    moc_file = vault / "数据库总览MOC.md"

    note_a.write_text("# 事务隔离\n\n#数据库/事务\n\n详见 [[MVCC原理]]。\n", encoding="utf-8")
    note_b.write_text("# MVCC原理\n\n#数据库/内核\n\nUndo Log 版本链实现快照读。\n", encoding="utf-8")
    note_private.write_text("# 私人日记\n\n今天去公园散步。\n", encoding="utf-8")
    moc_file.write_text("# 数据库 MOC\n\n- [[事务隔离]]\n- [[MVCC原理]]\n", encoding="utf-8")

    # 1. Bind Vault
    r_vault = client.post(
        "/api/v1/obsidian/vaults",
        headers=WRITE,
        json={"name": "MyVault", "root_path": str(vault), "default_sync_subdir": "ExamNotebook"},
    )
    assert r_vault.status_code == 200
    vault_id = r_vault.json()["id"]
    assert r_vault.json()["is_obsidian_vault"] is True
    assert r_vault.json()["note_count"] == 4

    # Structure inspection
    r_struct = client.get(f"/api/v1/obsidian/vaults/{vault_id}/structure")
    assert r_struct.status_code == 200
    assert "数据库" in r_struct.json()["folders"]

    # 2. Mount by folder ("数据库") — private diary MUST NOT be mounted!
    r_bind = client.put(
        f"/api/v1/notebooks/{nb_id}/obsidian/binding",
        headers=WRITE,
        json={
            "vault_id": vault_id,
            "mount_mode": "folder",
            "mount_value": "数据库",
            "mount_enabled": True,
            "sync_target_subdir": "",
            "auto_sync": False,
            "copy_originals": False,
            "mistake_granularity": "per_item",
            "sync_modules": {},
            "scan_now": True,
        },
    )
    assert r_bind.status_code == 200
    assert r_bind.json()["scan"]["matched_count"] == 2
    assert r_bind.json()["scan"]["added"] == 2

    # 3. Verify GET /sources exposes obsidian_link & PUT /content is blocked (Single Source of Truth)
    r_sources = client.get(f"/api/v1/notebooks/{nb_id}/sources")
    assert r_sources.status_code == 200
    obs_sources = [s for s in r_sources.json() if s.get("obsidian_link")]
    assert len(obs_sources) == 2
    assert all(s["index_status"] == "ready" for s in obs_sources)
    assert all("obsidian://open?vault=MyVault" in s["obsidian_link"]["obsidian_uri"] for s in obs_sources)

    src_a = next(s for s in obs_sources if s["filename"] == "事务隔离.md")
    src_b = next(s for s in obs_sources if s["filename"] == "MVCC原理.md")
    r_edit = client.put(
        f"/api/v1/notebooks/{nb_id}/sources/{src_a['id']}/content",
        headers=WRITE,
        json={"content": "试图覆写 Obsidian 活来源"},
    )
    assert r_edit.status_code == 409
    assert r_edit.json()["detail"]["code"] == "obsidian_source_readonly"

    # 4. Verify 1-hop [[wikilink]] neighbor expansion (hitting 事务隔离.md automatically pulls MVCC原理.md!)
    chunk_a = StoredChunk(
        id="c-a",
        notebook_id=nb_id,
        source_id=src_a["id"],
        filename="事务隔离.md",
        source_version=1,
        index_version=1,
        ordinal=1,
        locator=TextLocator(line_start=1, line_end=5),
        text="详见 [[MVCC原理]]。",
    )
    chunk_b = StoredChunk(
        id="c-b",
        notebook_id=nb_id,
        source_id=src_b["id"],
        filename="MVCC原理.md",
        source_version=1,
        index_version=1,
        ordinal=1,
        locator=TextLocator(line_start=1, line_end=5),
        text="Undo Log 版本链实现快照读。",
    )
    expanded, meta = expand_obsidian_wikilink_neighbors(
        ws,
        nb_id,
        [RankedChunk(chunk=chunk_a, score=1.0)],
        [chunk_a, chunk_b],
        max_neighbors=2,
    )
    assert len(expanded) == 2
    assert expanded[1].chunk.source_id == src_b["id"]
    assert meta[0]["to_rel_path"] == "数据库/MVCC原理.md"

    # 5. Modify file on disk -> fast mtime refresh detects change and bumps version
    time.sleep(0.02)
    note_a.write_text("# 事务隔离\n\n#数据库/事务\n\n补充了间隙锁说明。详见 [[MVCC原理]]。\n", encoding="utf-8")
    os.utime(note_a, (time.time() + 2, time.time() + 2))
    refreshed = refresh_mounted_obsidian_files_fast(ws, nb_id)
    assert refreshed == 1

    # 6. Mount by #tag ("数据库") & by MOC ("数据库总览MOC.md")
    r_tag = client.put(
        f"/api/v1/notebooks/{nb_id}/obsidian/binding",
        headers=WRITE,
        json={
            "vault_id": vault_id,
            "mount_mode": "tag",
            "mount_value": "#数据库",
            "mount_enabled": True,
            "sync_target_subdir": "",
            "auto_sync": False,
            "copy_originals": False,
            "mistake_granularity": "per_item",
            "sync_modules": {},
            "scan_now": True,
        },
    )
    assert r_tag.status_code == 200
    assert r_tag.json()["scan"]["matched_count"] == 2

    r_moc = client.put(
        f"/api/v1/notebooks/{nb_id}/obsidian/binding",
        headers=WRITE,
        json={
            "vault_id": vault_id,
            "mount_mode": "moc",
            "mount_value": "数据库总览MOC.md",
            "mount_enabled": True,
            "sync_target_subdir": "",
            "auto_sync": False,
            "copy_originals": False,
            "mistake_granularity": "per_item",
            "sync_modules": {},
            "scan_now": True,
        },
    )
    assert r_moc.status_code == 200
    assert r_moc.json()["scan"]["matched_count"] == 3


def test_obsidian_full_sync_canvas_base_and_protected_user_notes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, ws = _build_client(monkeypatch, tmp_path)
    nb_id, note_id = _seed_rich_course(ws)

    vault = tmp_path / "StudyVault"
    (vault / ".obsidian").mkdir(parents=True)

    r_vault = client.post(
        "/api/v1/obsidian/vaults",
        headers=WRITE,
        json={"name": "StudyVault", "root_path": str(vault), "default_sync_subdir": "ExamNotebook"},
    )
    vault_id = r_vault.json()["id"]

    # Bind course to Vault (default modules, per_item mistakes, copy_originals=False)
    r_bind = client.put(
        f"/api/v1/notebooks/{nb_id}/obsidian/binding",
        headers=WRITE,
        json={
            "vault_id": vault_id,
            "mount_mode": "folder",
            "mount_value": "",
            "mount_enabled": False,
            "sync_target_subdir": "",
            "auto_sync": False,
            "copy_originals": False,
            "mistake_granularity": "per_item",
            "sync_modules": {},
            "scan_now": False,
        },
    )
    assert r_bind.status_code == 200

    # 1. Dry-run preview must NOT write any files
    r_prev = client.post(f"/api/v1/notebooks/{nb_id}/obsidian/sync/preview", headers=WRITE, json={})
    assert r_prev.status_code == 200
    prev_data = r_prev.json()
    assert prev_data["counts"]["create"] >= 12
    assert not (vault / "ExamNotebook").exists()

    # 2. Execute additive sync
    r_run = client.post(f"/api/v1/notebooks/{nb_id}/obsidian/sync/run", headers=WRITE, json={})
    assert r_run.status_code == 200
    sync_root = vault / prev_data["target_subdir"]
    assert r_run.json()["sync"]["target_subdir"] == prev_data["target_subdir"]
    assert (sync_root / "_课程总览.md").is_file()
    assert (sync_root / "来源原件清单.md").is_file()
    # Originals NOT copied by default (copy_originals=False)
    assert not (sync_root / "附件" / "原件").exists()

    # Check StudyBook Markdown synced cleanly (no silent skip!)
    book_mds = list((sync_root / "精讲教材").glob("*.md"))
    assert len(book_mds) == 1
    assert "事务是不可分割逻辑单元" in book_mds[0].read_text(encoding="utf-8")

    # Check .base file & per-item mistakes
    base_file = sync_root / "错题本" / "错题库视图.base"
    assert base_file.is_file()
    assert 'type == "mistake"' in base_file.read_text(encoding="utf-8")
    mistake_mds = list((sync_root / "错题本").glob("*.md"))
    assert len(mistake_mds) == 2

    # Check valid JSON Canvas (.canvas) for both Mindmap & Concept Graph
    mm_canvases = list((sync_root / "思维导图").glob("*.canvas"))
    cg_canvases = list((sync_root / "概念图谱").glob("*.canvas"))
    assert len(mm_canvases) == 1
    assert len(cg_canvases) == 1
    mm_json = json.loads(mm_canvases[0].read_text(encoding="utf-8"))
    cg_json = json.loads(cg_canvases[0].read_text(encoding="utf-8"))
    assert len(mm_json["nodes"]) >= 3 and len(mm_json["edges"]) >= 2
    assert len(cg_json["nodes"]) == 2 and len(cg_json["edges"]) == 1

    # Check note image asset copied & rewritten cleanly
    assert len(list((sync_root / "课程笔记" / "附件").glob("*.png"))) == 1

    # 3. Protected User-Notes Block Preservation across updates!
    note_md_file = list((sync_root / "课程笔记").glob("*.md"))[0]
    original_synced = note_md_file.read_text(encoding="utf-8")
    assert USER_NOTES_START in original_synced and USER_NOTES_END in original_synced
    handwritten = "\n## 我的考前批注\n一定记住 [[MVCC]] 与间隙锁的区别！\n"
    edited_in_obsidian = original_synced.replace(
        f"{USER_NOTES_START}\n<!-- 在此处补充你的手写思考、批注与 [[双链]]；ExamNotebook 增量同步时会完整保留本区内容 -->\n{USER_NOTES_END}",
        f"{USER_NOTES_START}{handwritten}{USER_NOTES_END}",
    )
    note_md_file.write_text(edited_in_obsidian, encoding="utf-8")

    # Update the note inside ExamNotebook DB so sync MUST update the managed body
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE notes SET markdown = '更新后的课堂随记 v2！', updated_at = ? WHERE id = ?",
                (utc_now(), note_id),
            )

    r_prev2 = client.post(f"/api/v1/notebooks/{nb_id}/obsidian/sync/preview", headers=WRITE, json={})
    assert r_prev2.status_code == 200
    assert r_prev2.json()["preserved_user_notes_count"] == 1

    r_run2 = client.post(f"/api/v1/notebooks/{nb_id}/obsidian/sync/run", headers=WRITE, json={})
    assert r_run2.status_code == 200
    after_update = note_md_file.read_text(encoding="utf-8")
    assert "更新后的课堂随记 v2！" in after_update
    assert "一定记住 [[MVCC]] 与间隙锁的区别！" in after_update

    # 4. Unmanaged file conflict protection (never overwrite user's own handwritten file!)
    custom_dir = vault / "我的课程" / "数据库"
    custom_dir.mkdir(parents=True)
    user_own_file = custom_dir / "_课程总览.md"
    user_own_file.write_text("# 我自己手写的数据库总览\n不要覆盖我！", encoding="utf-8")
    r_custom = client.post(
        f"/api/v1/notebooks/{nb_id}/obsidian/sync/run",
        headers=WRITE,
        json={
            "sync_target_subdir": "我的课程/数据库",
            "copy_originals": True,
            "mistake_granularity": "by_topic",
            "sync_modules": {
                "mistakes": True,
                "quizzes": True,
                "conversations": True,
                "learning_profile": True,
                "interactive_html": True,
            },
        },
    )
    assert r_custom.status_code == 200
    assert r_custom.json()["sync"]["counts"]["conflict_unmanaged"] == 1
    assert "不要覆盖我！" in user_own_file.read_text(encoding="utf-8")
    # Originals copied when copy_originals=True, optional modules synced, by_topic mistakes created
    assert len(list((custom_dir / "附件" / "原件").glob("*.md"))) == 1
    assert (custom_dir / "错题本" / "隔离级别.md").is_file()
    assert (custom_dir / "学情复盘.md").is_file()
    assert len(list((custom_dir / "交互网页").glob("*.html"))) == 1

    synced = "\n".join(p.read_text("utf-8") for p in (custom_dir / "交互测验").glob("*.md"))
    assert "Durability" in synced and "待提交 instant" in synced and "待提交 mock" in synced
    assert "保密答案" not in synced and "保密解析" not in synced
    assert "模式：mock · 待交卷" in synced

    # 5. Unbind Vault NEVER deletes any files in Vault
    r_del = client.delete(f"/api/v1/obsidian/vaults/{vault_id}", headers=WRITE)
    assert r_del.status_code == 200
    assert (sync_root / "_课程总览.md").is_file()
    assert user_own_file.is_file()


def _bind_synthetic_sync(client, tmp_path, *notebook_ids):
    vault = tmp_path / 'SyntheticVault'
    (vault / '.obsidian').mkdir(parents=True)
    response = client.post('/api/v1/obsidian/vaults', headers=WRITE, json={
        'name': 'SyntheticVault', 'root_path': str(vault),
    })
    response.raise_for_status()
    vault_id = response.json()['id']
    for notebook_id in notebook_ids:
        response = client.put(f'/api/v1/notebooks/{notebook_id}/obsidian/binding',
                              headers=WRITE, json={'vault_id': vault_id, 'scan_now': False})
        response.raise_for_status()
    return vault, vault_id


def _sync(client, notebook_id, operation, **options):
    reply = client.post(f'/api/v1/notebooks/{notebook_id}/obsidian/sync/{operation}',
                        headers=WRITE, json=options)
    reply.raise_for_status()
    result = reply.json()
    return result.get('sync', result)


def _by_path(sync_result):
    return {item['rel_path']: item['status'] for item in sync_result['items']}


def test_obsidian_sync_skips_unowned_files_across_formats(monkeypatch, tmp_path):
    client, ws = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(ws)
    vault, _ = _bind_synthetic_sync(client, tmp_path, notebook_id)
    options = {'sync_modules': {'interactive_html': True}}
    initial = _sync(client, notebook_id, 'preview', **options)
    user_files = {}
    for suffix in ('.md', '.canvas', '.base', '.png', '.html'):
        path = next(path for path in _by_path(initial) if path.endswith(suffix))
        # Even a Markdown file containing the generic marker has no ownership record.
        content = (f'---\nexamnotebook_managed: true\n---\nLocal user draft {suffix}\n').encode()
        target = vault / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        user_files[path] = content

    preview = _by_path(_sync(client, notebook_id, 'preview', **options))
    actual = _by_path(_sync(client, notebook_id, 'run', **options))
    assert {path: (vault / path).read_bytes() for path in user_files} == user_files
    assert all(preview[path] == actual[path] == 'conflict_unmanaged' for path in user_files)
    assert 'create' in actual.values()


def test_obsidian_sync_protects_external_edits_to_previously_exported_files(monkeypatch, tmp_path):
    client, ws = _build_client(monkeypatch, tmp_path)
    notebook_id, note_id = _seed_rich_course(ws)
    vault, _ = _bind_synthetic_sync(client, tmp_path, notebook_id)
    first = _sync(client, notebook_id, 'run')
    repeat = _sync(client, notebook_id, 'run')
    assert repeat['counts']['unchanged'] == first['counts']['create']

    paths = _by_path(first)
    markdown = next(path for path in paths if '/课程笔记/' in path and path.endswith('.md'))
    canvas = next(path for path in paths if path.endswith('.canvas'))
    edited = {}
    for path in (markdown, canvas):
        target = vault / path
        edited[path] = target.read_bytes() + b'\nLocal user edits outside the protected block\n'
        target.write_bytes(edited[path])
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute('UPDATE notes SET markdown = ? WHERE id = ?', ('Updated course note', note_id))

    preview = _by_path(_sync(client, notebook_id, 'preview'))
    actual = _by_path(_sync(client, notebook_id, 'run'))
    assert {path: (vault / path).read_bytes() for path in edited} == edited
    assert all(preview[path] == actual[path] == 'conflict_unmanaged' for path in edited)


def test_obsidian_same_named_courses_have_stable_distinct_sync_directories(monkeypatch, tmp_path):
    client, ws = _build_client(monkeypatch, tmp_path)
    first, _ = _seed_rich_course(ws)
    second, _ = _seed_rich_course(ws)
    vault, _ = _bind_synthetic_sync(client, tmp_path, first, second)
    legacy_path = vault / 'ExamNotebook' / '数据库内核原理' / '_课程总览.md'
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_bytes(b'Synthetic legacy file')

    first_result = _sync(client, first, 'run')
    first_file = vault / first_result['target_subdir'] / '_课程总览.md'
    first_content = first_file.read_bytes()
    second_result = _sync(client, second, 'run')
    second_file = vault / second_result['target_subdir'] / '_课程总览.md'
    assert first_file != second_file
    assert first_file.read_bytes() == first_content
    assert first.encode() in first_content and second.encode() in second_file.read_bytes()
    assert legacy_path.read_bytes() == b'Synthetic legacy file'

    changed = client.patch(f'/api/v1/notebooks/{first}', headers=WRITE, json={'title': 'Renamed course'})
    changed.raise_for_status()
    assert _sync(client, first, 'run')['target_subdir'] == first_result['target_subdir']
    assert b'Renamed course' in first_file.read_bytes()


def test_obsidian_sync_refuses_a_directory_bound_to_another_course(monkeypatch, tmp_path):
    client, ws = _build_client(monkeypatch, tmp_path)
    first, _ = _seed_rich_course(ws)
    second, _ = _seed_rich_course(ws)
    vault, vault_id = _bind_synthetic_sync(client, tmp_path, first, second)
    binding = client.put(f'/api/v1/notebooks/{first}/obsidian/binding', headers=WRITE, json={
        'vault_id': vault_id, 'sync_target_subdir': 'Custom/First', 'scan_now': False,
    })
    binding.raise_for_status()
    _sync(client, first, 'run')
    original = (vault / 'Custom/First/_课程总览.md').read_bytes()
    for operation in ('preview', 'run'):
        response = client.post(f'/api/v1/notebooks/{second}/obsidian/sync/{operation}',
                               headers=WRITE, json={'sync_target_subdir': 'Custom/First'})
        assert response.status_code == 409
        assert response.json()['detail']['code'] == 'obsidian_sync_target_conflict'
    assert (vault / 'Custom/First/_课程总览.md').read_bytes() == original

@pytest.mark.parametrize('existing', [False, True], ids=['before-create', 'before-update'])
def test_obsidian_sync_skips_file_changed_during_publication(monkeypatch, tmp_path, existing):
    from backend.workspace.obsidian import vault_fs

    client, ws = _build_client(monkeypatch, tmp_path)
    notebook_id, note_id = _seed_rich_course(ws)
    vault, _ = _bind_synthetic_sync(client, tmp_path, notebook_id)
    planned = _sync(client, notebook_id, 'run' if existing else 'preview')
    path = next(path for path in _by_path(planned) if '/课程笔记/' in path and path.endswith('.md'))
    target = vault / path
    if existing:
        with ws.lease() as store, store.transaction(write=True) as conn:
            conn.execute('UPDATE notes SET markdown = ? WHERE id = ?', ('Updated course note', note_id))

    original_mkstemp = vault_fs.tempfile.mkstemp
    file_changed = False

    def create_temp_after_user_edit(*args, **kwargs):
        nonlocal file_changed
        if Path(kwargs.get('dir') or '.') == target.parent and not file_changed:
            target.write_bytes(b'User saved this file during sync')
            file_changed = True
        return original_mkstemp(*args, **kwargs)

    monkeypatch.setattr(vault_fs.tempfile, 'mkstemp', create_temp_after_user_edit)
    result = _sync(client, notebook_id, 'run')
    assert file_changed
    assert _by_path(result)[path] == 'conflict_unmanaged'
    assert target.read_bytes() == b'User saved this file during sync'


def test_obsidian_sync_retries_after_a_later_file_fails(monkeypatch, tmp_path):
    from backend.workspace.obsidian import sync_service

    client, ws = _build_client(monkeypatch, tmp_path)
    notebook_id, _ = _seed_rich_course(ws)
    vault, _ = _bind_synthetic_sync(client, tmp_path, notebook_id)
    preview = _sync(client, notebook_id, 'preview')
    first_path = preview['items'][0]['rel_path']
    assert first_path.endswith('.md')
    real_write = sync_service.write_vault_text_atomic
    published = []

    def write_first_then_fail(root, path, text, **kwargs):
        if published:
            raise PermissionError('Synthetic write failure')
        result = real_write(root, path, text, **kwargs)
        published.append(path)
        return result

    with monkeypatch.context() as failure:
        failure.setattr(sync_service, 'write_vault_text_atomic', write_first_then_fail)
        with pytest.raises(PermissionError, match='Synthetic write failure'):
            _sync(client, notebook_id, 'run')
    assert published == [first_path]
    first_bytes = (vault / first_path).read_bytes()
    completed = _sync(client, notebook_id, 'run')
    assert _by_path(completed)[first_path] == 'unchanged'
    assert completed['counts']['create'] == preview['total_items'] - 1
    assert (vault / first_path).read_bytes() == first_bytes
