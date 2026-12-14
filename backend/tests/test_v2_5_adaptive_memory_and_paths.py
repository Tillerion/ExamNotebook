"""V2-5 regression suite: three-tier course learning profile (L1/L2/L3), concept prerequisite graph, and adaptive study path."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.workspace.common import utc_now
from backend.workspace.db import WorkspaceManager
from backend.workspace.forge.llm_bridge import ForgeLLMResult, ForgeRuntimeTarget
from backend.workspace.learning_profile import (
    MemoryFactRef,
    _apply_extracted_facts,
    build_course_memory_prompt_context,
    build_forge_weakness_focus_prompt,
    compute_mastery,
    sanitize_fact_text,
)

ACTION_HEADERS = {
    "X-ExamNotebook-Action": "workspace",
    "Origin": "http://127.0.0.1",
}


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EXAMNOTEBOOK_DISABLE_EMBEDDINGS", "1")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, app.state.workspace


def test_summary_unlock_survives_reload_and_allows_automatic_updates(isolated_client):
    client, _ = isolated_client
    course = client.post("/api/v1/notebooks", json={"title": "解锁简报"}, headers=ACTION_HEADERS).json()
    profile = f"/api/v1/notebooks/{course['id']}/learning-profile"
    locked = client.put(profile + "/summary", json={
        "summary_markdown": "我的手写重点", "user_locked": True,
    }, headers=ACTION_HEADERS)
    assert locked.json()["user_locked"] is True
    result = client.put(profile + "/summary", json={
        "summary_markdown": "", "user_locked": False,
    }, headers=ACTION_HEADERS)
    assert result.json()["user_locked"] is False
    assert client.get(profile).json()["summary"]["user_locked"] is False
    fact = client.post(profile + "/facts", json={
        "topic": "条件期望", "fact_text": "检查条件期望的定义", "status": "pinned",
    }, headers=ACTION_HEADERS)
    assert fact.status_code == 200
    assert "条件期望" in client.get(profile).json()["summary"]["summary_markdown"]


def test_summary_rejects_stale_lock_or_unlock_including_empty_baseline(isolated_client):
    client, _ = isolated_client
    course = client.post("/api/v1/notebooks", json={"title": "简报版本"}, headers=ACTION_HEADERS).json()
    profile = f"/api/v1/notebooks/{course['id']}/learning-profile"
    save = {"summary_markdown": "初版", "base_updated_at": None}
    first = client.put(profile + "/summary", json=save, headers=ACTION_HEADERS)
    assert first.status_code == 200
    assert client.put(profile + "/summary", json=save, headers=ACTION_HEADERS).status_code == 409
    save.update(summary_markdown="新版", base_updated_at=first.json()["updated_at"])
    assert client.put(profile + "/summary", json=save, headers=ACTION_HEADERS).status_code == 200
    save.update(summary_markdown="", user_locked=False)
    assert client.put(profile + "/summary", json=save, headers=ACTION_HEADERS).status_code == 409
    summary = client.get(profile).json()["summary"]
    assert summary["user_locked"] and summary["summary_markdown"] == "新版"


def test_manual_node_and_prerequisite_are_saved_together(isolated_client):
    client, _ = isolated_client

    def create_graph(title):
        course = client.post("/api/v1/notebooks", json={"title": title}, headers=ACTION_HEADERS).json()
        return f"/api/v1/notebooks/{course['id']}/concept-graph"

    path = create_graph("本课先修")
    other = create_graph("另一门课程")
    first = client.post(path + "/nodes", json={"title": "基础"}, headers=ACTION_HEADERS).json()
    payload = {"title": "进阶", "prerequisite_id": first["id"]}
    created = client.post(path + "/nodes", json=payload, headers=ACTION_HEADERS)
    assert created.status_code == 200
    graph = client.get(path).json()
    assert len(graph["nodes"]) == 2
    edge, = graph["edges"]
    assert edge["from_node_id"] == created.json()["id"]
    assert edge["to_node_id"] == first["id"]
    assert edge["relation"] == "depends_on"
    assert client.post(other + "/nodes", json=payload, headers=ACTION_HEADERS).status_code == 409
    assert client.get(other).json()["nodes"] == []
    client.delete(path + "/nodes/" + first["id"], headers=ACTION_HEADERS)
    assert client.post(path + "/nodes", json=payload, headers=ACTION_HEADERS).status_code == 409
    assert len(client.get(path).json()["nodes"]) == 1


def test_compute_mastery_low_sample_cap_and_recency():
    # 1 observation -> capped at 0.50
    score1, cap1 = compute_mastery([True])
    assert score1 == 0.5
    assert cap1 is True

    # 2 observations -> capped at 0.80
    score2, cap2 = compute_mastery([True, True])
    assert score2 == 0.8
    assert cap2 is True

    # 3+ observations -> full 1.0 when all correct
    score3, cap3 = compute_mastery([True, True, True])
    assert score3 == 1.0
    assert cap3 is False

    # Recency weighting: failing recently scores lower than failing early then recovering
    recent_fail, _ = compute_mastery([True, True, False])
    recent_recover, _ = compute_mastery([False, True, True])
    assert recent_recover > recent_fail


def test_anti_hallucination_guardrails_and_idempotent_merge(isolated_client):
    client, manager = isolated_client
    assert isinstance(manager, WorkspaceManager)

    # Create a real discipline course
    resp = client.post("/api/v1/notebooks", json={"title": "线性代数（工）"}, headers=ACTION_HEADERS)
    assert resp.status_code == 201
    nb_id = resp.json()["id"]

    # Absolutist wording is softened and bounded <= 240 chars
    cleaned = sanitize_fact_text("学生总是搞错，彻底掌握了概念，从不检查边界条件。" + "测" * 260)
    assert "总是" not in cleaned
    assert "彻底掌握" not in cleaned
    assert "从不" not in cleaned
    assert len(cleaned) <= 240

    store = manager._store  # test helper: access active store directly
    assert store is not None
    valid_refs = {
        "msg:m1": MemoryFactRef(kind="conversation", id="conv-1", label="相似对角化提问"),
        "mistake:k1": MemoryFactRef(kind="mistake", id="k1", label="特征值错题"),
    }
    raw_batch = [
        # Hallucinated ref -> MUST be rejected!
        {
            "topic": "虚构考点",
            "fact_text": "没有出处的胡编乱造",
            "fact_kind": "blind_spot",
            "confidence": 0.9,
            "ref_ids": ["msg:does-not-exist"],
        },
        # Valid fact with absolutist word -> kept & softened
        {
            "topic": "相似对角化",
            "fact_text": "推导时总是忽略实对称矩阵以外矩阵的可对角化充要条件",
            "fact_kind": "boundary_gap",
            "confidence": 0.78,
            "ref_ids": ["msg:m1"],
        },
    ]
    with store.transaction(write=True) as conn:
        ext1, mrg1, res1 = _apply_extracted_facts(
            conn,
            nb_id,
            raw_batch,
            [],
            valid_refs,
            latest_assistant_ts=utc_now(),
            processed_turn_count=2,
        )
        assert (ext1, mrg1, res1) == (1, 0, 0)

        # Running the same topic again merges idempotently instead of duplicating
        ext2, mrg2, _ = _apply_extracted_facts(
            conn,
            nb_id,
            [
                {
                    "topic": "相似对角化",
                    "fact_text": "推导时容易忽略可对角化充要条件与线性无关特征向量个数",
                    "fact_kind": "boundary_gap",
                    "confidence": 0.85,
                    "ref_ids": ["mistake:k1"],
                }
            ],
            [],
            valid_refs,
            latest_assistant_ts=utc_now(),
            processed_turn_count=1,
        )
        assert (ext2, mrg2) == (0, 1)

        rows = conn.execute(
            "SELECT topic, fact_text, evidence_count, refs_json FROM course_memory_facts WHERE notebook_id = ?",
            (nb_id,),
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["topic"] == "相似对角化"
        assert "总是" not in rows[0]["fact_text"]
        assert rows[0]["evidence_count"] == 2
        assert len(json.loads(rows[0]["refs_json"])) == 2


def test_q08_auto_extract_guard_memory_slot_and_global_background(isolated_client):
    client, _ = isolated_client

    # Real course vs test/water course
    nb_fin = client.post("/api/v1/notebooks", json={"title": "金融工程（双语）"}, headers=ACTION_HEADERS).json()
    nb_test = client.post("/api/v1/notebooks", json={"title": "test测试库"}, headers=ACTION_HEADERS).json()
    nb_pe = client.post("/api/v1/notebooks", json={"title": "公共体育（1）(B1500010)"}, headers=ACTION_HEADERS).json()

    prof_fin = client.get(f"/api/v1/notebooks/{nb_fin['id']}/learning-profile").json()
    prof_test = client.get(f"/api/v1/notebooks/{nb_test['id']}/learning-profile").json()
    prof_pe = client.get(f"/api/v1/notebooks/{nb_pe['id']}/learning-profile").json()

    assert prof_fin["auto_extract_eligible"] is True
    assert prof_test["auto_extract_eligible"] is False
    assert prof_pe["auto_extract_eligible"] is False

    # Verify `memory` capability slot exists in provider hub overview
    prov_overview = client.get("/api/v1/providers").json()
    slot_names = {s["slot"] for s in prov_overview["slots"]}
    assert "memory" in slot_names

    # Verify global_background_notes & memory_auto_extract_enabled persist cleanly
    g_settings = client.get("/api/v1/settings/learning").json()
    g_settings["global_background_notes"] = "微积分和线代基础较扎实，讲定理时先给几何直觉再看符号证明。"
    g_settings["memory_auto_extract_enabled"] = False
    saved = client.put("/api/v1/settings/learning", json=g_settings, headers=ACTION_HEADERS)
    assert saved.status_code == 200
    assert saved.json()["global_background_notes"].startswith("微积分")
    assert saved.json()["memory_auto_extract_enabled"] is False

    # Once global auto-extract is OFF, even finance course skips auto extraction
    prof_fin_after = client.get(f"/api/v1/notebooks/{nb_fin['id']}/learning-profile").json()
    assert prof_fin_after["auto_extract_eligible"] is False


def test_prompt_reinforcement_lifecycle_and_cross_course_isolation(isolated_client):
    client, manager = isolated_client
    nb_a = client.post("/api/v1/notebooks", json={"title": "概率论与数理统计"}, headers=ACTION_HEADERS).json()
    nb_b = client.post("/api/v1/notebooks", json={"title": "微观经济学"}, headers=ACTION_HEADERS).json()

    # Add a pinned L2 blind spot in Course A
    created = client.post(
        f"/api/v1/notebooks/{nb_a['id']}/learning-profile/facts",
        json={
            "topic": "条件期望与独立性",
            "fact_text": "计算条件期望时容易误把不相关当作独立",
            "fact_kind": "misconception",
            "status": "pinned",
        },
        headers=ACTION_HEADERS,
    )
    assert created.status_code == 200
    fact_id = created.json()["id"]

    # Course B cannot see or mutate Course A's fact
    prof_b = client.get(f"/api/v1/notebooks/{nb_b['id']}/learning-profile").json()
    assert prof_b["facts"] == []
    cross_patch = client.patch(
        f"/api/v1/notebooks/{nb_b['id']}/learning-profile/facts/{fact_id}",
        json={"status": "resolved"},
        headers=ACTION_HEADERS,
    )
    assert cross_patch.status_code == 404

    store = manager._store  # test helper: access active store directly
    assert store is not None
    with store.transaction(write=False) as conn:
        # Gentle mode (Q-09 default) vs deliberate mode
        gentle_prompt, gentle_ids = build_course_memory_prompt_context(
            conn, nb_a["id"], query="如何区分不相关与独立？", deliberate_guidance=False
        )
        assert "温和关联提醒" in gentle_prompt
        assert "条件期望与独立性" in gentle_prompt
        assert fact_id in gentle_ids

        deliberate_prompt, _ = build_course_memory_prompt_context(
            conn, nb_a["id"], query="如何区分不相关与独立？", deliberate_guidance=True
        )
        assert "主动巩固模式已开启" in deliberate_prompt

        # Forge weakness weighting block includes the pinned blind spot
        forge_weak = build_forge_weakness_focus_prompt(conn, nb_a["id"])
        assert "条件期望与独立性" in forge_weak

        # Course B prompt is completely clean
        b_prompt, b_ids = build_course_memory_prompt_context(
            conn, nb_b["id"], query="条件期望", deliberate_guidance=True
        )
        assert b_prompt == ""
        assert b_ids == []

    # Mark fact resolved ("我已彻底搞懂") -> disappears from future chat reminders!
    res_patch = client.patch(
        f"/api/v1/notebooks/{nb_a['id']}/learning-profile/facts/{fact_id}",
        json={"status": "resolved"},
        headers=ACTION_HEADERS,
    )
    assert res_patch.status_code == 200
    with store.transaction(write=False) as conn:
        after_prompt, after_ids = build_course_memory_prompt_context(
            conn, nb_a["id"], query="条件期望与独立性", deliberate_guidance=True
        )
        assert "条件期望与独立性" not in after_prompt
        assert after_ids == []


def test_concept_graph_cycle_guard_prerequisite_backtrack_and_live_mastery(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    client, manager = isolated_client
    nb = client.post(
        "/api/v1/notebooks",
        json={"title": "金融工程（双语）", "exam_date": "2026-12-20"},
        headers=ACTION_HEADERS,
    ).json()
    nb_id = nb["id"]

    # Create 3 concept nodes: Brownian Motion -> Ito Lemma -> Black-Scholes PDE
    n1 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={"title": "布朗运动", "node_type": "concept", "exam_weight": 1.2, "aliases": ["维纳过程"]},
        headers=ACTION_HEADERS,
    ).json()
    n2 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={"title": "伊藤引理", "node_type": "procedure", "exam_weight": 2.0},
        headers=ACTION_HEADERS,
    ).json()
    n3 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={"title": "Black-Scholes 定价方程", "node_type": "design", "exam_weight": 2.5},
        headers=ACTION_HEADERS,
    ).json()

    # Add depends_on edges: n2 depends_on n1, n3 depends_on n2
    e1 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/edges",
        json={"from_node_id": n2["id"], "to_node_id": n1["id"], "relation": "depends_on"},
        headers=ACTION_HEADERS,
    )
    assert e1.status_code == 200
    e2 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/edges",
        json={"from_node_id": n3["id"], "to_node_id": n2["id"], "relation": "depends_on"},
        headers=ACTION_HEADERS,
    )
    assert e2.status_code == 200

    # Adding n1 depends_on n3 must fail with 422 cycle_detected!
    cyc = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/edges",
        json={"from_node_id": n1["id"], "to_node_id": n3["id"], "relation": "depends_on"},
        headers=ACTION_HEADERS,
    )
    assert cyc.status_code == 422

    # Seed mistakes on n3 (BS PDE) and weak attempts on n2 (Ito Lemma) -> triggers prerequisite backtracking!
    store = manager._store  # test helper: access active store directly
    assert store is not None
    now_iso = utc_now()
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO forge_mistakes "
            "  (id, notebook_id, question_fingerprint, question_type, stem, knowledge_point, wrong_count, reasons_json, created_at, updated_at) "
            "VALUES (?, ?, ?, 'single_choice', '推导 BS 方程时对冲组合系数如何选取？', 'Black-Scholes 定价方程', 2, '[\"推导漏项\"]', ?, ?)",
            (str(uuid4()), nb_id, "fp-bs-1", now_iso, now_iso),
        )
        sess_id = str(uuid4())
        conn.execute(
            "INSERT INTO forge_quiz_sessions (id, notebook_id, title, mode, questions_json, created_at, updated_at) "
            "VALUES (?, ?, '微测验', 'instant', '[]', ?, ?)",
            (sess_id, nb_id, now_iso, now_iso),
        )
        # Ito Lemma: 0/2 correct -> mastery 0.0
        for idx in range(2):
            conn.execute(
                "INSERT INTO forge_quiz_attempts "
                "  (id, session_id, notebook_id, question_index, question_type, knowledge_point, is_correct, created_at) "
                "VALUES (?, ?, ?, ?, 'single_choice', '伊藤引理', 0, ?)",
                (str(uuid4()), sess_id, nb_id, idx, now_iso),
            )

    path = client.get(f"/api/v1/notebooks/{nb_id}/study-path").json()
    assert path["mode"] == "sprint"
    assert len(path["prerequisite_alerts"]) >= 1
    assert any(
        a["node_title"] == "Black-Scholes 定价方程" and a["prerequisite_title"] == "伊藤引理"
        for a in path["prerequisite_alerts"]
    )
    # In sprint mode, weak prerequisite (伊藤引理) is boosted ahead of blocked dependent (BS PDE)
    titles_order = [s["title"] for s in path["steps"]]
    assert titles_order.index("伊藤引理") < titles_order.index("Black-Scholes 定价方程")

    # Switching to mastery mode orders strictly by topological dependency: 布朗运动 -> 伊藤引理 -> BS PDE
    mastery_path = client.put(
        f"/api/v1/notebooks/{nb_id}/study-path",
        json={"mode": "mastery", "pace": "probe_first"},
        headers=ACTION_HEADERS,
    ).json()
    assert [s["title"] for s in mastery_path["steps"]] == [
        "布朗运动",
        "伊藤引理",
        "Black-Scholes 定价方程",
    ]
    # Concept node in probe_first pace recommends Feynman self-check first
    assert mastery_path["steps"][0]["actions"][0]["kind"] == "feynman_chat"

    # Mocked on-demand AI graph generation endpoint works end-to-end
    async def _fake_llm(*_args, **_kwargs):
        return ForgeLLMResult(
            text=json.dumps(
                {
                    "nodes": [
                        {
                            "key": "k_delta",
                            "title": "Delta 对冲",
                            "node_type": "procedure",
                            "summary": "利用标的资产动态消除一阶价格风险",
                            "applicability_notes": "忽略交易成本与连续调仓假设",
                            "exam_weight": 2.2,
                            "aliases": ["Delta中性"],
                        }
                    ],
                    "edges": [],
                },
                ensure_ascii=False,
            ),
            generation_mode="llm",
            provider_name="Mock",
            model="mock-small",
        )

    monkeypatch.setattr(
        "backend.workspace.concept_graph.resolve_memory_llm_target",
        lambda _conn: ForgeRuntimeTarget(
            kind="hub", cfg=None, model_id="mock-small", reasoning_effort="low", display_label="Mock"
        ),
    )
    monkeypatch.setattr("backend.workspace.concept_graph.call_forge_llm_with_runtime", _fake_llm)

    gen_res = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/generate",
        json={"replace_existing": False, "max_nodes": 12},
        headers=ACTION_HEADERS,
    )
    assert gen_res.status_code == 200
    assert gen_res.json()["created_nodes"] == 1
    assert any(n["title"] == "Delta 对冲" for n in gen_res.json()["graph"]["nodes"])


def test_v2_5_1_five_color_quadrants_chapter_mode_user_prompt_and_ai_enrich(
    isolated_client, monkeypatch: pytest.MonkeyPatch
):
    from backend.workspace.concept_graph import resolve_effective_priority_tier

    # Unit checks for 5-color Eisenhower rules + manual override + fresh-course gradient
    assert resolve_effective_priority_tier(explicit_tier="red", status="active", exam_weight=0.5, mastery_score=0.95, attempt_count=3, mistake_count=0, due_flashcard_count=0, active_blind_spots=[], dependent_count=0, days_until_exam=30) == "red"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="skipped", exam_weight=2.0, mastery_score=0.2, attempt_count=1, mistake_count=1, due_flashcard_count=0, active_blind_spots=[], dependent_count=0, days_until_exam=5) == "gray"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="mastered", exam_weight=2.0, mastery_score=0.9, attempt_count=3, mistake_count=0, due_flashcard_count=0, active_blind_spots=[], dependent_count=0, days_until_exam=5) == "green"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="active", exam_weight=1.8, mastery_score=0.3, attempt_count=2, mistake_count=1, due_flashcard_count=0, active_blind_spots=[], dependent_count=0, days_until_exam=10) == "red"
    # Fresh course (0 attempts, no exam date) distributes cleanly across red / yellow / blue / green / gray
    assert resolve_effective_priority_tier(explicit_tier="auto", status="active", exam_weight=2.5, mastery_score=0.0, attempt_count=0, mistake_count=0, due_flashcard_count=0, active_blind_spots=[], dependent_count=2, days_until_exam=None) == "red"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="active", exam_weight=1.8, mastery_score=0.0, attempt_count=0, mistake_count=0, due_flashcard_count=0, active_blind_spots=[], dependent_count=1, days_until_exam=40) == "yellow"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="active", exam_weight=1.1, mastery_score=0.0, attempt_count=0, mistake_count=0, due_flashcard_count=0, active_blind_spots=[], dependent_count=0, days_until_exam=None, node_type="memory") == "blue"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="active", exam_weight=1.0, mastery_score=0.0, attempt_count=0, mistake_count=0, due_flashcard_count=0, active_blind_spots=[], dependent_count=0, days_until_exam=None, node_type="concept") == "green"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="active", exam_weight=0.9, mastery_score=0.4, attempt_count=1, mistake_count=0, due_flashcard_count=2, active_blind_spots=[], dependent_count=0, days_until_exam=10) == "blue"
    assert resolve_effective_priority_tier(explicit_tier="auto", status="active", exam_weight=0.8, mastery_score=0.0, attempt_count=0, mistake_count=0, due_flashcard_count=0, active_blind_spots=[], dependent_count=0, days_until_exam=40) == "gray"

    client, _ = isolated_client
    nb = client.post(
        "/api/v1/notebooks",
        json={"title": "金融计量经济学", "exam_date": "2026-12-25"},
        headers=ACTION_HEADERS,
    ).json()
    nb_id = nb["id"]

    # Create nodes across chapters with explicit & auto priority tiers
    c1 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={
            "title": "平稳时间序列",
            "node_type": "concept",
            "chapter_label": "第 1 章 时间序列基础",
            "chapter_order": 1,
            "priority_tier": "yellow",
            "exam_weight": 1.6,
        },
        headers=ACTION_HEADERS,
    ).json()
    c2 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={
            "title": "协整与误差修正模型",
            "node_type": "procedure",
            "chapter_label": "第 3 章 协整分析",
            "chapter_order": 3,
            "priority_tier": "red",
            "exam_weight": 2.4,
        },
        headers=ACTION_HEADERS,
    ).json()
    c3 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={
            "title": "ADF 单位根检验",
            "node_type": "procedure",
            "chapter_label": "第 2 章 单位根检验",
            "chapter_order": 2,
            "priority_tier": "blue",
            "exam_weight": 1.2,
        },
        headers=ACTION_HEADERS,
    ).json()
    assert c1["effective_priority_tier"] == "yellow"
    assert c2["effective_priority_tier"] == "red"
    assert c3["effective_priority_tier"] == "blue"

    # Chapter mode orders strictly by chapter_order (1 -> 2 -> 3) & persists view_layout="quadrant"
    path_res = client.put(
        f"/api/v1/notebooks/{nb_id}/study-path",
        json={"mode": "chapter", "view_layout": "quadrant"},
        headers=ACTION_HEADERS,
    )
    assert path_res.status_code == 200
    pdata = path_res.json()
    assert pdata["mode"] == "chapter"
    assert pdata["view_layout"] == "quadrant"
    assert [s["title"] for s in pdata["steps"]] == [
        "平稳时间序列",
        "ADF 单位根检验",
        "协整与误差修正模型",
    ]
    assert [s["effective_priority_tier"] for s in pdata["steps"]] == ["yellow", "blue", "red"]

    # Manual priority color update via PATCH reflects immediately
    patched = client.patch(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes/{c3['id']}",
        json={"priority_tier": "green"},
        headers=ACTION_HEADERS,
    )
    assert patched.status_code == 200
    assert patched.json()["effective_priority_tier"] == "green"

    # Learning profile exposes chapter_progress sorted by chapter_order
    prof = client.get(f"/api/v1/notebooks/{nb_id}/learning-profile").json()
    assert len(prof["chapter_progress"]) == 3
    assert [ch["chapter_label"] for ch in prof["chapter_progress"]] == [
        "第 1 章 时间序列基础",
        "第 2 章 单位根检验",
        "第 3 章 协整分析",
    ]
    assert prof["chapter_progress"][2]["red_count"] == 1

    # Verify user_prompt & explicit model/effort are forwarded in /generate AND /enrich-nodes works
    captured_prompts: list[str] = []

    async def _fake_enrich_llm(_target, *, system_instructions, user_prompt, **_kwargs):
        captured_prompts.append(user_prompt)
        if "requested_concept_titles" in user_prompt:
            return ForgeLLMResult(
                text=json.dumps(
                    {
                        "nodes": [
                            {
                                "key": "garch",
                                "title": "GARCH 波动率模型",
                                "node_type": "procedure",
                                "summary": "刻画金融收益率的条件异方差与波动率聚集现象。",
                                "applicability_notes": "需先检验残差 ARCH 效应，且参数满足非负与平稳约束 α+β<1。",
                                "chapter_label": "第 4 章 波动率建模",
                                "chapter_order": 4,
                                "priority_tier": "red",
                                "exam_weight": 2.3,
                                "aliases": ["广义自回归条件异方差"],
                            }
                        ],
                        "edges": [
                            {
                                "from_key": "garch",
                                "to_key": "平稳时间序列",
                                "relation": "depends_on",
                                "note": "GARCH 平稳性条件建立在弱平稳时间序列概念之上",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                generation_mode="llm",
                provider_name="MockGLM",
                model="glm-5",
            )
        return ForgeLLMResult(
            text=json.dumps(
                {
                    "nodes": [
                        {
                            "key": "var_model",
                            "title": "VAR 向量自回归模型",
                            "node_type": "design",
                            "summary": "多变量时间序列动态系统建模方法。",
                            "applicability_notes": "要求各变量平稳或经差分/协整处理，滞后阶数由 AIC/BIC 选择。",
                            "chapter_label": "第 3 章 协整分析",
                            "chapter_order": 3,
                            "priority_tier": "red",
                            "exam_weight": 2.5,
                            "aliases": ["向量自回归"],
                        }
                    ],
                    "edges": [],
                },
                ensure_ascii=False,
            ),
            generation_mode="llm",
            provider_name="MockGLM",
            model="glm-5",
        )

    monkeypatch.setattr(
        "backend.workspace.concept_graph._resolve_graph_llm_target",
        lambda _conn, **_kw: ForgeRuntimeTarget(
            kind="hub", cfg=None, model_id="glm-5", reasoning_effort="high", display_label="MockGLM"
        ),
    )
    monkeypatch.setattr("backend.workspace.concept_graph.call_forge_llm_with_runtime", _fake_enrich_llm)

    gen2 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/generate",
        json={
            "replace_existing": False,
            "max_nodes": 10,
            "user_prompt": "老师划重点：第 3 章 VAR 模型必考大题",
            "model": "glm-5",
            "reasoning_effort": "high",
        },
        headers=ACTION_HEADERS,
    )
    assert gen2.status_code == 200
    assert any("老师划重点：第 3 章 VAR 模型必考大题" in p for p in captured_prompts)
    assert any(
        n["title"] == "VAR 向量自回归模型" and n["effective_priority_tier"] == "red"
        for n in gen2.json()["graph"]["nodes"]
    )

    enrich_res = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/enrich-nodes",
        json={
            "titles": ["GARCH 波动率模型"],
            "user_prompt": "期末重点考条件异方差参数约束",
            "priority_tier": "auto",
            "model": "glm-5",
            "reasoning_effort": "medium",
        },
        headers=ACTION_HEADERS,
    )
    assert enrich_res.status_code == 200
    edata = enrich_res.json()
    assert edata["created_nodes"] == 1
    assert edata["created_edges"] == 1
    garch_node = next(n for n in edata["graph"]["nodes"] if n["title"] == "GARCH 波动率模型")
    assert garch_node["chapter_label"] == "第 4 章 波动率建模"
    assert garch_node["effective_priority_tier"] == "red"
    assert c1["id"] in garch_node["prerequisite_ids"]


def test_v2_5_3_five_state_radar_and_chat_question_gap_tagging(isolated_client):
    from backend.workspace.learning_profile import detect_and_record_chat_question_gaps

    client, manager = isolated_client
    nb = client.post(
        "/api/v1/notebooks",
        json={"title": "数据库系统概论"},
        headers=ACTION_HEADERS,
    ).json()
    nb_id = nb["id"]
    nb_other = client.post(
        "/api/v1/notebooks",
        json={"title": "操作系统"},
        headers=ACTION_HEADERS,
    ).json()

    # 1. Fresh nodes start as 'untested' (never falsely labeled as 0% gap)
    n1 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={
            "title": "函数依赖与码",
            "node_type": "concept",
            "chapter_label": "第 6 章 关系数据理论",
            "chapter_order": 6,
            "exam_weight": 2.0,
        },
        headers=ACTION_HEADERS,
    ).json()
    n2 = client.post(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes",
        json={
            "title": "BCNF 分解",
            "node_type": "procedure",
            "chapter_label": "第 6 章 关系数据理论",
            "chapter_order": 6,
            "exam_weight": 2.4,
            "aliases": ["范式与模式分解", "3NF与BCNF"],
        },
        headers=ACTION_HEADERS,
    ).json()
    assert n1["radar_state"] == "untested"
    assert n1["radar_evidence"] == "未检测"
    assert n2["radar_state"] == "untested"

    # 2. Quick self-assessment: confident -> self_known (demoted to green/completed)
    p_conf = client.patch(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes/{n2['id']}",
        json={"self_assessment": "confident"},
        headers=ACTION_HEADERS,
    )
    assert p_conf.status_code == 200
    assert p_conf.json()["radar_state"] == "self_known"
    assert p_conf.json()["radar_evidence"] == "自评已会"
    assert p_conf.json()["effective_priority_tier"] == "green"

    path_conf = client.get(f"/api/v1/notebooks/{nb_id}/study-path").json()
    step_n2 = next(s for s in path_conf["steps"] if s["node_id"] == n2["id"])
    assert step_n2["stage"] == "completed"
    assert step_n2["radar_state"] == "self_known"

    # Fuzzy & weak transitions
    p_fuzzy = client.patch(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes/{n1['id']}",
        json={"self_assessment": "fuzzy"},
        headers=ACTION_HEADERS,
    ).json()
    assert p_fuzzy["radar_state"] == "fuzzy"
    assert p_fuzzy["radar_evidence"] == "自评模糊"

    p_weak = client.patch(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes/{n1['id']}",
        json={"self_assessment": "weak"},
        headers=ACTION_HEADERS,
    ).json()
    assert p_weak["radar_state"] == "gap"
    assert p_weak["radar_evidence"] == "自评不会"
    assert p_weak["effective_priority_tier"] == "red"

    # Reset back to untested
    p_reset = client.patch(
        f"/api/v1/notebooks/{nb_id}/concept-graph/nodes/{n1['id']}",
        json={"self_assessment": "unknown"},
        headers=ACTION_HEADERS,
    ).json()
    assert p_reset["radar_state"] == "untested"

    # 3. Chat question auto-gap tagging
    store = manager._store
    assert store is not None
    with store.transaction(write=True) as conn:
        # Greetings & internal launcher prompts must NOT falsely tag gaps
        assert detect_and_record_chat_question_gaps(
            conn, nb_id, conversation_id="c1", assistant_message_id="m0", question="你好"
        ) == []
        assert detect_and_record_chat_question_gaps(
            conn,
            nb_id,
            conversation_id="c1",
            assistant_message_id="m1",
            question="请对我进行「BCNF 分解」的费曼复述快检：先让我用自己的话解释",
        ) == []

        # Real homework/exam confusion question auto-tags n2 (even though it was self_known!)
        tagged = detect_and_record_chat_question_gaps(
            conn,
            nb_id,
            conversation_id="c1",
            assistant_message_id="m2",
            question="这道往年真题里为什么这里要做 BCNF 分解而不是 3NF？我老搞混区别",
            answer_text="因为存在非超码决定因素，所以需要做 BCNF 分解。",
        )
        assert tagged == [n2["id"]]

        # Asking a second time reinforces idempotently without duplicating fact rows
        tagged2 = detect_and_record_chat_question_gaps(
            conn,
            nb_id,
            conversation_id="c1",
            assistant_message_id="m3",
            question="BCNF 分解的时候保持函数依赖怎么判断？还是算不对",
        )
        assert tagged2 == [n2["id"]]

        # Cross-course isolation: asking in nb_other cannot tag nb_id
        assert detect_and_record_chat_question_gaps(
            conn,
            nb_other["id"],
            conversation_id="c2",
            assistant_message_id="m4",
            question="为什么 BCNF 分解算不对？",
        ) == []

        facts_n2 = conn.execute(
            "SELECT id, fact_kind, status, evidence_count FROM course_memory_facts WHERE notebook_id = ? AND concept_node_id = ?",
            (nb_id, n2["id"]),
        ).fetchall()
        assert len(facts_n2) == 1
        assert facts_n2[0]["evidence_count"] == 2
        assert facts_n2[0]["status"] == "active"

    # Now n2 must flip from self_known -> gap and re-enter active study path!
    g_after = client.get(f"/api/v1/notebooks/{nb_id}/concept-graph").json()
    n2_after = next(n for n in g_after["nodes"] if n["id"] == n2["id"])
    assert n2_after["radar_state"] == "gap"
    assert "提问疑点" in n2_after["radar_evidence"]

    path_after = client.get(f"/api/v1/notebooks/{nb_id}/study-path").json()
    step_n2_after = next(s for s in path_after["steps"] if s["node_id"] == n2["id"])
    assert step_n2_after["stage"] != "completed"
    assert step_n2_after["radar_state"] == "gap"

    # 4. Empirical quiz attempts: 1 correct -> fuzzy, 3 correct -> verified
    now_iso = utc_now()
    sess_id = str(uuid4())
    with store.transaction(write=True) as conn:
        conn.execute(
            "INSERT INTO forge_quiz_sessions (id, notebook_id, title, mode, questions_json, created_at, updated_at) "
            "VALUES (?, ?, '快测', 'instant', '[]', ?, ?)",
            (sess_id, nb_id, now_iso, now_iso),
        )
        conn.execute(
            "INSERT INTO forge_quiz_attempts "
            "  (id, session_id, notebook_id, question_index, question_type, knowledge_point, is_correct, created_at) "
            "VALUES (?, ?, ?, 0, 'single_choice', '函数依赖与码', 1, ?)",
            (str(uuid4()), sess_id, nb_id, now_iso),
        )
    g_1 = client.get(f"/api/v1/notebooks/{nb_id}/concept-graph").json()
    n1_1 = next(n for n in g_1["nodes"] if n["id"] == n1["id"])
    assert n1_1["radar_state"] == "fuzzy"
    assert "已测 1 次" in n1_1["radar_evidence"]

    with store.transaction(write=True) as conn:
        for idx in (1, 2):
            conn.execute(
                "INSERT INTO forge_quiz_attempts "
                "  (id, session_id, notebook_id, question_index, question_type, knowledge_point, is_correct, created_at) "
                "VALUES (?, ?, ?, ?, 'single_choice', '函数依赖与码', 1, ?)",
                (str(uuid4()), sess_id, nb_id, idx, now_iso),
            )
    g_3 = client.get(f"/api/v1/notebooks/{nb_id}/concept-graph").json()
    n1_3 = next(n for n in g_3["nodes"] if n["id"] == n1["id"])
    assert n1_3["radar_state"] == "verified"
    assert "实测 3 次稳固" in n1_3["radar_evidence"]

    # 5. Chapter progress exposes honest 5-state counts
    prof = client.get(f"/api/v1/notebooks/{nb_id}/learning-profile").json()
    assert len(prof["chapter_progress"]) == 1
    ch = prof["chapter_progress"][0]
    assert ch["verified_count"] == 1
    assert ch["gap_count"] == 1
    assert ch["untested_count"] == 0


def test_v25_concept_graph_reads_real_outlines_toc_fallback_and_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Regression: concept_graph must read real source_outlines.outline_json & source_chunks.text (not swallowed OperationalError)."""
    from backend.workspace.concept_graph import _collect_course_curriculum_evidence

    monkeypatch.setenv("EXAMNOTEBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMNOTEBOOK_CONFIG_DIR", str(tmp_path / "cfg"))
    mgr = WorkspaceManager()
    with mgr.lease() as store:
        nb_id = str(uuid4())
        pdf_id = str(uuid4())
        md_id = str(uuid4())
        now = utc_now()
        md_key = f"{nb_id}/{md_id}.md"
        md_disk = store.originals / md_key
        md_disk.parent.mkdir(parents=True, exist_ok=True)
        md_disk.write_text("# 期末大纲\n重点考查第3章序列、第14章pandas与第15章matplotlib。\n", encoding="utf-8")
        with store.transaction(write=True) as conn:
            conn.execute(
                "INSERT INTO notebooks (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (nb_id, "大数据分析语言Python", now, now),
            )
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, created_at, version, index_status, kind) "
                "VALUES (?, ?, 'python教材.pdf', 'x/py.pdf', 'application/pdf', 900000, 'sha-py', ?, 1, 'ready', 'pdf')",
                (pdf_id, nb_id, now),
            )
            conn.execute(
                "INSERT INTO sources (id, notebook_id, filename, storage_key, mime, size, sha256, created_at, version, index_status, kind) "
                "VALUES (?, ?, '期末大纲.md', ?, 'text/markdown', 120, 'sha-md', ?, 1, 'not_indexed', 'markdown')",
                (md_id, nb_id, md_key, now),
            )
            # Numeric-only PDF bookmarks (like real scanned books) -> must fall back to TOC chunk headings!
            conn.execute(
                "INSERT INTO source_outlines (source_id, notebook_id, source_version, index_version, outline_json, updated_at) "
                "VALUES (?, ?, 1, 1, ?, ?)",
                (pdf_id, nb_id, json.dumps([{"title": "封面", "level": 1}, {"title": "1", "level": 1}, {"title": "2", "level": 1}]), now),
            )
            chunks = [
                "目 录\n第1章 Python 概述……1\n第3章 Python 序列结构……30\n第14章 Python 数据分析与处理……202\n第15章 数据可视化……227",
                "第1章 Python 是解释型面向对象编程语言，支持 Anaconda3。",
                "第3章 列表推导式、切片与字典集合是序列结构核心。",
                "第14章 pandas 的 DataFrame 支持 groupby 分组聚合、dropna 缺失值清洗。",
                "第15章 matplotlib 支持折线图、散点图与中文标题配置。",
            ]
            for idx, txt in enumerate(chunks, start=1):
                conn.execute(
                    "INSERT INTO source_chunks (id, notebook_id, source_id, source_version, index_version, ordinal, locator_json, text) "
                    "VALUES (?, ?, ?, 1, 1, ?, ?, ?)",
                    (str(uuid4()), nb_id, pdf_id, idx, json.dumps({"kind": "pdf", "page": idx}), txt),
                )

            ev = _collect_course_curriculum_evidence(conn, nb_id)
            assert any("第14章 Python 数据分析与处理" in o for o in ev["outline_samples"]), ev["outline_samples"]
            assert any("第15章 数据可视化" in o for o in ev["outline_samples"]), ev["outline_samples"]
            assert not any(o.endswith(": 1") or o.endswith(": 封面") for o in ev["outline_samples"])
            assert any("期末大纲.md" in s and "pandas" in s for s in ev["chunk_snippets"]), ev["chunk_snippets"]
            assert any("groupby" in s for s in ev["chunk_snippets"]), ev["chunk_snippets"]

            ev_q = _collect_course_curriculum_evidence(conn, nb_id, query_titles=["pandas 分组聚合"])
            assert any("groupby" in s for s in ev_q["chunk_snippets"]), ev_q["chunk_snippets"]
