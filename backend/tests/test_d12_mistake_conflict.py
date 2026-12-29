"""D12 regression tests: concurrent mistake edits must not silently overwrite newer changes."""

from __future__ import annotations

from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.db import utc_now

WRITE = {"Origin": "http://127.0.0.1:8146", "X-ExamNotebook-Action": "workspace"}


@pytest.fixture()
def isolated_mistake_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXAMNOTEBOOK_TEST_MODE", "1")
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    with TestClient(app, base_url="http://127.0.0.1:8146") as client:
        assert Path(app.state.workspace.settings()["path"]).resolve() == (tmp_path / "data").resolve()
        nb = client.post("/api/v1/notebooks", json={"title": "D12 错题并发课"}, headers=WRITE).json()
        mid = str(uuid.uuid4())
        now = utc_now()
        with app.state.workspace.lease() as store, store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO forge_mistakes
                  (id, notebook_id, question_fingerprint, question_type, stem,
                   knowledge_point, wrong_count, tags_json, reasons_json, user_note,
                   created_at, updated_at)
                VALUES (?, ?, ?, 'single_choice', '极限存在准则判定题',
                        '初始板块', 2, '["极限"]', '["概念不清"]', '初始提醒', ?, ?)
                """,
                (mid, nb["id"], f"fp-{mid}", now, now),
            )
        mistake = client.get(f"/api/v1/notebooks/{nb['id']}/forge/mistakes").json()[0]
        yield client, nb["id"], mistake


def test_d12_stale_base_updated_at_cannot_overwrite_newer_edit_and_returns_latest(isolated_mistake_env):
    client, nb_id, initial = isolated_mistake_env
    url = f"/api/v1/notebooks/{nb_id}/forge/mistakes/{initial['id']}"

    # Window A saves new user_note & tags cleanly
    win_a = client.patch(
        url,
        json={
            "user_note": "窗口A的新解析笔记",
            "tags": ["极限", "夹逼准则"],
            "reasons": ["概念不清", "条件误读"],
            "base_updated_at": initial["updated_at"],
            "expected": {
                "user_note": initial["user_note"],
                "tags": initial["tags"],
                "reasons": initial["reasons"],
            },
        },
        headers=WRITE,
    )
    assert win_a.status_code == 200, win_a.text
    latest_a = win_a.json()
    assert latest_a["user_note"] == "窗口A的新解析笔记"
    assert latest_a["updated_at"] != initial["updated_at"]

    # Window B (stale page at initial.updated_at) submits knowledge_point update -> MUST 409 with latest
    win_b_topic = client.patch(
        url,
        json={
            "knowledge_point": "旧窗口过期板块",
            "base_updated_at": initial["updated_at"],
            "expected_knowledge_point": initial["knowledge_point"],
        },
        headers=WRITE,
    )
    assert win_b_topic.status_code == 409, win_b_topic.text
    detail_topic = win_b_topic.json()["detail"]
    assert detail_topic["code"] == "mistake_edit_conflict"
    assert detail_topic["latest"]["id"] == initial["id"]
    assert detail_topic["latest"]["user_note"] == "窗口A的新解析笔记"
    assert detail_topic["latest"]["updated_at"] == latest_a["updated_at"]

    # Window B (stale page at initial.updated_at) submits note update -> MUST 409 with latest
    win_b_note = client.patch(
        url,
        json={
            "user_note": "窗口B的旧草稿",
            "tags": ["旧标签"],
            "reasons": ["粗心大意"],
            "base_updated_at": initial["updated_at"],
            "expected": {
                "user_note": initial["user_note"],
                "tags": initial["tags"],
                "reasons": initial["reasons"],
            },
        },
        headers=WRITE,
    )
    assert win_b_note.status_code == 409, win_b_note.text
    detail_note = win_b_note.json()["detail"]
    assert detail_note["code"] == "mistake_edit_conflict"
    assert detail_note["latest"]["user_note"] == "窗口A的新解析笔记"
    assert detail_note["latest"]["tags"] == ["极限", "夹逼准则"]

    # Verify DB still holds Window A's saved changes intact
    current = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()[0]
    assert current["user_note"] == "窗口A的新解析笔记"
    assert current["knowledge_point"] == "初始板块"


def test_d12_cross_field_topic_then_stale_note_and_consecutive_saves(isolated_mistake_env):
    client, nb_id, initial = isolated_mistake_env
    url = f"/api/v1/notebooks/{nb_id}/forge/mistakes/{initial['id']}"

    # Window A changes ONLY knowledge_point (user_note/tags/reasons stay identical!)
    topic_res = client.patch(
        url,
        json={
            "knowledge_point": "微分中值定理",
            "base_updated_at": initial["updated_at"],
            "expected_knowledge_point": initial["knowledge_point"],
        },
        headers=WRITE,
    )
    assert topic_res.status_code == 200
    after_topic = topic_res.json()
    assert after_topic["knowledge_point"] == "微分中值定理"
    assert after_topic["updated_at"] != initial["updated_at"]

    # Window B holds stale updated_at but matching expected note/tags/reasons -> MUST still 409 via base_updated_at
    stale_note = client.patch(
        url,
        json={
            "user_note": "窗口B基于旧时间戳提交",
            "expected_updated_at": initial["updated_at"],
            "expected": {
                "user_note": initial["user_note"],
                "tags": initial["tags"],
                "reasons": initial["reasons"],
            },
        },
        headers=WRITE,
    )
    assert stale_note.status_code == 409, stale_note.text
    assert stale_note.json()["detail"]["latest"]["knowledge_point"] == "微分中值定理"

    # Normal consecutive saves with refreshed updated_at MUST succeed
    save1 = client.patch(
        url,
        json={
            "user_note": "合并后的第一次保存",
            "base_updated_at": after_topic["updated_at"],
        },
        headers=WRITE,
    )
    assert save1.status_code == 200
    v1 = save1.json()
    save2 = client.patch(
        url,
        json={
            "user_note": "连续第二次保存",
            "tags": ["微分", "高频"],
            "base_updated_at": v1["updated_at"],
        },
        headers=WRITE,
    )
    assert save2.status_code == 200
    v2 = save2.json()
    assert v2["user_note"] == "连续第二次保存"
    assert v2["tags"] == ["微分", "高频"]
    assert v2["knowledge_point"] == "微分中值定理"
    assert v2["updated_at"] != v1["updated_at"]


def test_d12_aba_edit_and_concurrent_threads_never_silently_overwrite(isolated_mistake_env):
    from concurrent.futures import ThreadPoolExecutor

    client, nb_id, initial = isolated_mistake_env
    url = f"/api/v1/notebooks/{nb_id}/forge/mistakes/{initial['id']}"

    # ABA edit: Window A edits user_note then reverts to original text
    step1 = client.patch(
        url,
        json={"user_note": "临时改动", "base_updated_at": initial["updated_at"]},
        headers=WRITE,
    )
    assert step1.status_code == 200
    step2 = client.patch(
        url,
        json={"user_note": initial["user_note"], "base_updated_at": step1.json()["updated_at"]},
        headers=WRITE,
    )
    assert step2.status_code == 200
    after_aba = step2.json()
    assert after_aba["updated_at"] != initial["updated_at"]

    # Window B still holds initial updated_at -> MUST get 409 even though fields match ABA
    stale_aba = client.patch(
        url,
        json={
            "user_note": "旧窗口ABA提交",
            "base_updated_at": initial["updated_at"],
            "expected": {
                "user_note": initial["user_note"],
                "tags": initial["tags"],
                "reasons": initial["reasons"],
            },
        },
        headers=WRITE,
    )
    assert stale_aba.status_code == 409
    assert stale_aba.json()["detail"]["latest"]["updated_at"] == after_aba["updated_at"]

    # Two concurrent clients submitting against after_aba simultaneously: exactly 1 succeeds, 1 gets 409
    def submit(note_text: str):
        return client.patch(
            url,
            json={"user_note": note_text, "base_updated_at": after_aba["updated_at"]},
            headers=WRITE,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(submit, "并发端一的修改")
        f2 = pool.submit(submit, "并发端二的修改")
        r1, r2 = f1.result(timeout=10), f2.result(timeout=10)

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 409], (r1.text, r2.text)
    winner = r1.json() if r1.status_code == 200 else r2.json()
    loser = r2.json() if r1.status_code == 200 else r1.json()
    assert loser["detail"]["code"] == "mistake_edit_conflict"
    assert loser["detail"]["latest"]["user_note"] == winner["user_note"]
    assert loser["detail"]["latest"]["updated_at"] == winner["updated_at"]
    final = client.get(f"/api/v1/notebooks/{nb_id}/forge/mistakes").json()[0]
    assert final["user_note"] == winner["user_note"]


def test_d12_legacy_omitted_version_compat_and_removed_returns_404(isolated_mistake_env):
    client, nb_id, initial = isolated_mistake_env
    url = f"/api/v1/notebooks/{nb_id}/forge/mistakes/{initial['id']}"

    # Explicit compatibility boundary: legacy callers omitting version fields still work
    compat = client.patch(url, json={"user_note": "兼容旧客户端写入"}, headers=WRITE)
    assert compat.status_code == 200
    assert compat.json()["user_note"] == "兼容旧客户端写入"

    # Removed mistake must return 404 even when stale version is sent
    assert client.post(f"{url}/remove", json={}, headers=WRITE).status_code == 200
    missing = client.patch(
        url,
        json={"user_note": "已移出后提交", "base_updated_at": initial["updated_at"]},
        headers=WRITE,
    )
    assert missing.status_code == 404

