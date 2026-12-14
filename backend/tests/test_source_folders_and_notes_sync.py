"""Backend tests for source folders, batch move, folder-scoped upload, and notes<->sources sync."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app import app

WRITE_HEADERS = {
    "Origin": "http://127.0.0.1",
    "X-ExamNotebook-Action": "workspace",
}


@pytest.fixture
def client_env(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data))
    monkeypatch.delenv("EXAMNOTEBOOK_MAX_UPLOAD_MIB", raising=False)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _create_nb(client: TestClient, title: str) -> dict:
    res = client.post("/api/v1/notebooks", json={"title": title}, headers=WRITE_HEADERS)
    assert res.status_code == 201
    return res.json()


@pytest.mark.parametrize("outcome", ["before_commit", "after_commit", "changed"])
def test_restart_recovers_only_marked_uncommitted_source_copies(tmp_path, monkeypatch, outcome):
    import os
    from pathlib import Path
    import subprocess
    import sys

    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        nb_id = _create_nb(client, "合成恢复")["id"]
        resp = client.post(f"/api/v1/notebooks/{nb_id}/sources", headers=WRITE_HEADERS,
                           files={"file": ("fixture.md", b"saved", "text/markdown")})
        assert resp.status_code == 201
        source_id = resp.json()["id"]
        with app.state.workspace.lease() as store, store.transaction() as conn:
            original = store.originals / conn.execute("SELECT storage_key FROM sources WHERE id=?", (source_id,)).fetchone()[0]
            unrelated = original.with_name(f"{source_id}-{uuid.uuid4().hex}.md")
            unrelated.write_bytes(b"unmarked")

    script = """
import os, sys
from pathlib import Path
from backend.workspace.db import WorkspaceStore
from backend.workspace.sources import _write_managed_source_copy, source_file_transaction
root, nb, src, outcome = sys.argv[1:]
store = WorkspaceStore(Path(root))
with source_file_transaction(store) as (conn, files):
    key, path = _write_managed_source_copy(
        store, files, notebook_id=nb, source_id=src, suffix='.md', raw=b'candidate',
    )
    conn.execute('UPDATE sources SET storage_key=?, version=2 WHERE id=?', (key, src))
    (store.root / 'locator.txt').write_text(key, encoding='ascii')
    if outcome == 'after_commit':
        conn.commit()
    os._exit(47)
"""
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", script, str(store.root), nb_id, source_id, outcome],
        cwd=Path(__file__).resolve().parents[2], timeout=25,
        env={k: v for k, v in os.environ.items() if k in {
            "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "PATH", "EXAMNOTEBOOK_CONFIG_DIR", "EXAMNOTEBOOK_DATA_DIR",
        }},
    )
    assert child.returncode == 47
    candidate = store.originals / (store.root / "locator.txt").read_text(encoding="ascii")
    assert candidate.read_bytes() == b"candidate"
    if outcome == "changed":
        candidate.write_bytes(b"changed")
    for _ in range(2):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            saved = client.get(f"/api/v1/notebooks/{nb_id}/sources/{source_id}/file")
            assert saved.content == (b"candidate" if outcome == "after_commit" else b"saved")
            assert original.read_bytes() == b"saved"
            assert unrelated.read_bytes() == b"unmarked"
            recovered = list(store.staging.glob("recovered-source-*.md"))
            if outcome == "before_commit":
                assert not candidate.exists()
                assert [p.read_bytes() for p in recovered] == [b"candidate"]
            else:
                assert candidate.read_bytes() == (b"changed" if outcome == "changed" else b"candidate")
                assert not recovered
            assert len(list(store.staging.glob("source-*.pending"))) == int(outcome == "changed")


@pytest.mark.parametrize("outcome", ["before_commit", "after_commit", "changed"])
def test_restart_recovers_only_uncommitted_uploads(tmp_path, monkeypatch, outcome):
    import os
    from pathlib import Path
    import subprocess
    import sys

    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        nb = _create_nb(client, "上传中断")["id"]
        with app.state.workspace.lease() as store:
            directory = store.originals / nb
            directory.mkdir(exist_ok=True)
            unrelated = directory / f"{uuid.uuid4()}.csv"
            unrelated.write_bytes(b"unmarked")

    script = r"""
from contextlib import contextmanager
import os, sys
os.environ.update(HOME=os.environ["EXAMNOTEBOOK_CONFIG_DIR"], USERPROFILE=os.environ["EXAMNOTEBOOK_CONFIG_DIR"],
                  EXAMNOTEBOOK_DISABLE_EMBEDDINGS="1", HF_HUB_OFFLINE="1")
from fastapi.testclient import TestClient
from backend.app import app
from backend.workspace.db import WorkspaceStore

nb, outcome = sys.argv[1:]
transaction = WorkspaceStore.transaction

@contextmanager
def exit_on_publish(self, *, write=False):
    with transaction(self, write=write) as conn:
        yield conn
        if write:
            row = conn.execute("SELECT storage_key FROM sources WHERE notebook_id=?", (nb,)).fetchone()
            if row and (self.originals / row[0]).is_file():
                if outcome == "after_commit":
                    conn.commit()
                os._exit(47)

with TestClient(app, base_url="http://127.0.0.1") as client:
    WorkspaceStore.transaction = exit_on_publish
    client.post(f"/api/v1/notebooks/{nb}/sources",
                headers={"Origin": "http://127.0.0.1", "X-ExamNotebook-Action": "workspace"},
                files={"file": ("sample.csv", b"a,b\n1,2\n", "text/csv")})
"""
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", script, nb, outcome],
        cwd=Path(__file__).resolve().parents[2], timeout=30,
        env={k: v for k, v in os.environ.items() if k in {
            "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "PATH", "EXAMNOTEBOOK_CONFIG_DIR", "EXAMNOTEBOOK_DATA_DIR",
        }},
    )
    assert child.returncode == 47
    candidate, = set(directory.glob("*.csv")) - {unrelated}
    data = b"a,b\n1,2\n"
    assert candidate.read_bytes() == data
    if outcome == "changed":
        candidate.write_bytes(b"changed")
    for _ in range(2):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            with store.transaction() as conn:
                rows = conn.execute("SELECT id FROM sources WHERE notebook_id=?", (nb,)).fetchall()
                assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert unrelated.read_bytes() == b"unmarked"
            recovered = list(store.staging.glob("recovered-source-*.csv"))
            if outcome == "before_commit":
                assert not rows and not candidate.exists()
                assert [p.read_bytes() for p in recovered] == [data]
            elif outcome == "changed":
                assert not rows and not recovered and candidate.read_bytes() == b"changed"
            else:
                assert len(rows) == 1 and not recovered
                assert client.get(f"/api/v1/notebooks/{nb}/sources/{rows[0][0]}/file").content == data
            assert len(list(store.staging.glob("*.pending"))) == int(outcome == "changed")


def test_two_note_appends_keep_both_contributions_and_the_mirrored_source(client_env):
    client = client_env
    notebook = _create_nb(client, "并行保存笔记")
    base = f"/api/v1/notebooks/{notebook['id']}"
    note = client.post(f"{base}/notes", json={"title": "课堂记录", "markdown": "已有正文"}, headers=WRITE_HEADERS).json()
    url = f"{base}/notes/{note['id']}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda text: client.patch(url, json={"append_markdown": text}, headers=WRITE_HEADERS).status_code,
                                 ["追加甲", "追加乙"]))
    assert statuses == [200, 200]
    markdown = client.get(url).json()["markdown"]
    assert markdown.startswith("已有正文\n\n---\n\n")
    assert sorted(markdown.split("\n\n---\n\n")[1:]) == ["追加乙", "追加甲"]
    sources = client.get(f"{base}/sources").json()
    source = next(item for item in sources if item["note_id"] == note["id"])
    assert client.get(f"{base}/sources/{source['id']}/file").text == markdown


@pytest.mark.parametrize("action", ["create", "update"])
def test_note_and_source_copy_rollback_together(client_env, action: str):
    client = client_env
    notebook = _create_nb(client, "Synthetic note rollback")
    base = f"/api/v1/notebooks/{notebook['id']}"
    old = "Original synthetic note"
    new = "Proposed synthetic note"
    if action == "update":
        note = client.post(f"{base}/notes", json={"title": "Fixture", "markdown": old}, headers=WRITE_HEADERS).json()
        version_before = next(item for item in client.get(f"{base}/sources").json() if item["note_id"] == note["id"])
    event = "INSERT" if action == "create" else "UPDATE OF version"

    with app.state.workspace.lease() as store, store.transaction(write=True) as conn:
        conn.execute(
            "CREATE TABLE audit_note_guard (required_notebook TEXT "
            "REFERENCES notebooks(id) DEFERRABLE INITIALLY DEFERRED)"
        )
        conn.execute(
            f"CREATE TRIGGER audit_note_failure AFTER {event} ON sources "
            "WHEN NEW.note_id IS NOT NULL BEGIN "
            "INSERT INTO audit_note_guard VALUES ('synthetic-missing-notebook'); END"
        )

    safe_client = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    try:
        if action == "create":
            response = safe_client.post(f"{base}/notes", json={"title": "Fixture", "markdown": new}, headers=WRITE_HEADERS)
            assert safe_client.get(f"{base}/notes").json() == []
            assert safe_client.get(f"{base}/sources").json() == []
        else:
            response = safe_client.patch(f"{base}/notes/{note['id']}", json={"markdown": new}, headers=WRITE_HEADERS)
            assert safe_client.get(f"{base}/notes/{note['id']}").json()["markdown"] == old
            assert safe_client.get(f"{base}/sources/{version_before['id']}/file").text == old
            after = next(item for item in safe_client.get(f"{base}/sources").json() if item["id"] == version_before["id"])
            assert (after["version"], after["sha256"]) == (version_before["version"], version_before["sha256"])
        assert response.status_code == 503
    finally:
        safe_client.close()


def test_source_folder_crud_move_upload_and_isolation(client_env):
    client = client_env
    nb1 = _create_nb(client, "微观经济学")
    nb2 = _create_nb(client, "宏观经济学")

    # Create folders
    f1 = client.post(
        f"/api/v1/notebooks/{nb1['id']}/source-folders",
        json={"name": "课件讲义"},
        headers=WRITE_HEADERS,
    )
    assert f1.status_code == 201
    folder1 = f1.json()
    assert folder1["name"] == "课件讲义"
    assert folder1["system_kind"] is None

    # Duplicate folder name blocked (409)
    dup = client.post(
        f"/api/v1/notebooks/{nb1['id']}/source-folders",
        json={"name": "课件讲义"},
        headers=WRITE_HEADERS,
    )
    assert dup.status_code == 409

    # Upload directly into folder1 via query param
    up1 = client.post(
        f"/api/v1/notebooks/{nb1['id']}/sources?folder_id={folder1['id']}",
        files={"file": ("ch1.md", b"# Chapter 1\nDemand curve.\n", "text/markdown")},
        headers=WRITE_HEADERS,
    )
    assert up1.status_code == 201
    src1 = up1.json()
    assert src1["folder_id"] == folder1["id"]

    # Upload to root
    up2 = client.post(
        f"/api/v1/notebooks/{nb1['id']}/sources",
        files={"file": ("ch2.txt", b"Supply curve notes.\n", "text/plain")},
        headers=WRITE_HEADERS,
    )
    assert up2.status_code == 201
    src2 = up2.json()
    assert src2["folder_id"] is None

    # Cross-notebook folder move must fail (404)
    f2_nb2 = client.post(
        f"/api/v1/notebooks/{nb2['id']}/source-folders",
        json={"name": "外课文件夹"},
        headers=WRITE_HEADERS,
    ).json()
    cross = client.post(
        f"/api/v1/notebooks/{nb1['id']}/sources/move",
        json={"source_ids": [src2["id"]], "folder_id": f2_nb2["id"]},
        headers=WRITE_HEADERS,
    )
    assert cross.status_code == 404

    # Batch move src1 + src2 into folder1, then move src1 back to root
    moved = client.post(
        f"/api/v1/notebooks/{nb1['id']}/sources/move",
        json={"source_ids": [src1["id"], src2["id"]], "folder_id": folder1["id"]},
        headers=WRITE_HEADERS,
    )
    assert moved.status_code == 200
    assert moved.json()["moved_count"] == 2

    # Rename folder1
    renamed = client.patch(
        f"/api/v1/notebooks/{nb1['id']}/source-folders/{folder1['id']}",
        json={"name": "核心讲义"},
        headers=WRITE_HEADERS,
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "核心讲义"

    # Delete folder1 -> files safely return to root (folder_id = None), NOT deleted!
    del_res = client.delete(
        f"/api/v1/notebooks/{nb1['id']}/source-folders/{folder1['id']}",
        headers=WRITE_HEADERS,
    )
    assert del_res.status_code == 204
    listed = client.get(f"/api/v1/notebooks/{nb1['id']}/sources").json()
    assert len(listed) == 2
    assert all(item["folder_id"] is None for item in listed)


def test_notes_sync_to_special_notes_folder_index_and_cite(client_env):
    client = client_env
    nb = _create_nb(client, "笔记索引测试课")

    # Create two notes including an empty note (must NOT hit sha256 collision!)
    n1 = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes",
        json={
            "title": "消费者剩余笔记",
            "markdown": "# 消费者剩余\n\n消费者剩余等于最高愿意支付价格减去实际支付价格。\n",
        },
        headers=WRITE_HEADERS,
    )
    assert n1.status_code == 201
    note1 = n1.json()

    n2 = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes",
        json={"title": "空白草稿一", "markdown": ""},
        headers=WRITE_HEADERS,
    )
    assert n2.status_code == 201

    n3 = client.post(
        f"/api/v1/notebooks/{nb['id']}/notes",
        json={"title": "空白草稿二", "markdown": ""},
        headers=WRITE_HEADERS,
    )
    assert n3.status_code == 201

    # Verify special '笔记' folder exists with system_kind='notes' and cannot be deleted
    folders = client.get(f"/api/v1/notebooks/{nb['id']}/source-folders").json()
    notes_folders = [f for f in folders if f["system_kind"] == "notes"]
    assert len(notes_folders) == 1
    assert notes_folders[0]["name"] == "笔记"
    notes_folder_id = notes_folders[0]["id"]

    cannot_del = client.delete(
        f"/api/v1/notebooks/{nb['id']}/source-folders/{notes_folder_id}",
        headers=WRITE_HEADERS,
    )
    assert cannot_del.status_code == 409

    # Verify all 3 notes are mirrored as markdown sources in '笔记' folder
    sources = client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
    assert len(sources) == 3
    note1_src = next(s for s in sources if s["note_id"] == note1["id"])
    assert note1_src["folder_id"] == notes_folder_id
    assert note1_src["filename"] == "消费者剩余笔记.md"
    assert note1_src["kind"] == "markdown"

    # Edit note1 -> bumps version & updates markdown content
    upd = client.patch(
        f"/api/v1/notebooks/{nb['id']}/notes/{note1['id']}",
        json={
            "title": "消费者剩余整理",
            "markdown": "# 消费者剩余\n\n消费者剩余衡量买方净福利，等于愿意支付价格减去市场价格。\n",
        },
        headers=WRITE_HEADERS,
    )
    assert upd.status_code == 200
    sources_after = client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
    note1_src_v2 = next(s for s in sources_after if s["note_id"] == note1["id"])
    assert note1_src_v2["filename"] == "消费者剩余整理.md"
    assert note1_src_v2["version"] == 2

    # Wait for automatic background indexing of updated note source to complete
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        cur = next(
            s
            for s in client.get(f"/api/v1/notebooks/{nb['id']}/sources").json()
            if s["id"] == note1_src_v2["id"]
        )
        if cur["index_status"] == "ready":
            break
        time.sleep(0.05)
    assert cur["index_status"] == "ready"

    conv = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations",
        json={"title": "引用笔记问答"},
        headers=WRITE_HEADERS,
    ).json()
    turn_res = client.post(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/turns",
        json={
            "run_id": str(uuid.uuid4()),
            "question": "什么是消费者剩余？",
            "mode": "sources_only",
            "selected_source_ids": [note1_src_v2["id"]],
            "provider": "offline",
        },
        headers=WRITE_HEADERS,
    )
    assert turn_res.status_code == 200
    assert "event: completed" in turn_res.text
    msgs = client.get(
        f"/api/v1/notebooks/{nb['id']}/conversations/{conv['id']}/messages"
    ).json()
    assistant = next(m for m in msgs if m["role"] == "assistant")
    citations = assistant["content_json"]["citations"]
    assert len(citations) >= 1
    assert citations[0]["source_id"] == note1_src_v2["id"]
    assert citations[0]["filename"] == "消费者剩余整理.md"

    # Deleting the note-backed source also deletes the note record
    del_src = client.delete(
        f"/api/v1/notebooks/{nb['id']}/sources/{note1_src_v2['id']}",
        headers=WRITE_HEADERS,
    )
    assert del_src.status_code == 204
    note_get = client.get(f"/api/v1/notebooks/{nb['id']}/notes/{note1['id']}")
    assert note_get.status_code == 404


def test_source_edit_checks_revision_and_keeps_note_in_sync(client_env):
    client = client_env
    nb = _create_nb(client, "交叉修改")
    path = f"/api/v1/notebooks/{nb['id']}"
    note = client.post(path + "/notes", headers=WRITE_HEADERS, json={"title": "测量", "markdown": "原文"}).json()
    note_url = path + "/notes/" + note["id"]
    [source] = client.get(path + "/sources").json()
    url = path + "/sources/" + source["id"]

    def save(version, text):
        return client.put(url + "/content", headers=WRITE_HEADERS, json={
            "content": text, "expected_version": version,
        })

    for invalid in [True, "1", 0, 1.5]:
        assert save(invalid, "无效版本").status_code == 422
    updated = save(source["version"], "新版")
    assert updated.status_code == 200
    assert updated.json()["version"] == source["version"] + 1
    latest = client.get(note_url).json()
    assert latest["markdown"] == "新版"
    conflict = save(source["version"], "过期来源")
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "source_conflict"
    stale = client.patch(note_url, headers=WRITE_HEADERS, json={
        "markdown": "过期笔记", "expected_updated_at": note["updated_at"],
    })
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "note_conflict"
    assert client.get(note_url).json() == latest
    assert client.get(url + "/file?download=1").content == "新版".encode("utf-8")
    assert save(updated.json()["version"], "继续修改").status_code == 200
    assert client.get(note_url).json()["markdown"] == "继续修改"


def test_note_creation_replay_is_scoped_to_request_and_course(client_env):
    client = client_env
    nb = _create_nb(client, "丢包重试")
    other = _create_nb(client, "另一课程")
    path = f"/api/v1/notebooks/{nb['id']}"
    body = {"title": "草稿", "markdown": "相同正文", "request_id": str(uuid.uuid4())}

    def create():
        return client.post(path + "/notes", headers=WRITE_HEADERS, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: create(), range(2)))
    assert [r.status_code for r in responses] == [201, 201]
    first = responses[0].json()
    assert first == responses[1].json()
    assert client.get(path + "/notes").json() == [first]
    [mirror] = client.get(path + "/sources").json()
    assert mirror["note_id"] == first["id"] and mirror["version"] == 1
    second = client.post(f"/api/v1/notebooks/{other['id']}/notes", headers=WRITE_HEADERS, json=body)
    assert second.status_code == 201 and second.json()["id"] != first["id"]
    url = path + "/notes/" + first["id"]
    assert client.patch(url, headers=WRITE_HEADERS, json={"markdown": "新内容"}).status_code == 200
    assert create().status_code == 409
    assert client.get(url).json()["markdown"] == "新内容"
    body["request_id"] = str(uuid.uuid4())
    assert create().json()["id"] != first["id"]


def test_note_source_edit_keeps_independent_identity_for_identical_material(client_env):
    client = client_env
    nb = _create_nb(client, "来源副本与原件")
    path = f"/api/v1/notebooks/{nb['id']}"
    original = client.post(path + "/sources", headers=WRITE_HEADERS,
                           files={"file": ("document.md", b"same", "text/markdown")})
    assert original.status_code == 201
    note = client.post(path + "/notes", headers=WRITE_HEADERS, json={"title": "原稿", "markdown": "before"}).json()
    mirror = next(s for s in client.get(path + "/sources").json() if s["note_id"] == note["id"])
    url = path + "/sources/" + mirror["id"]
    saved = client.put(url + "/content", headers=WRITE_HEADERS, json={"content": "same", "expected_version": 1})
    assert saved.status_code == 200
    assert saved.json()["sha256"] != original.json()["sha256"]
    assert client.get(path + "/notes/" + note["id"]).json()["markdown"] == "same"
    assert client.delete(url, headers=WRITE_HEADERS).status_code == 204
    assert client.get(path + "/sources/" + original.json()["id"] + "/file").content == b"same"
