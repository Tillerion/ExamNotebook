"""Stage 1 tests: Migration 12, anti-hallucination grounding, Formal Exam Paper CRUD & refinement."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.tests.forge_llm_stub import install_forge_llm_stub
from backend.workspace.db import WorkspaceManager, utc_now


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


def _seed_indexed_source(ws: WorkspaceManager, notebook_id: str, filename: str, text: str) -> str:
    sid = str(uuid.uuid4())
    now = utc_now()
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, ?, ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (
                    sid,
                    notebook_id,
                    filename,
                    f"test/{sid}/{filename}",
                    len(text.encode("utf-8")),
                    uuid.uuid4().hex,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"pdf","page":12}', ?)
                """,
                (str(uuid.uuid4()), notebook_id, sid, text),
            )
    return sid


def test_migration_12_and_empty_course_blocks_hallucination(isolated_client) -> None:
    client, ws = isolated_client
    with ws.lease() as store:
        with store.transaction(write=False) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            for expected in (
                "forge_assets",
                "forge_quiz_sessions",
                "forge_quiz_attempts",
                "forge_mistakes",
                "forge_flashcards",
                "forge_flashcard_reviews",
                "forge_bookmarks",
            ):
                assert expected in tables

    nb = client.post("/api/v1/notebooks", json={"title": "空课程测试"}, headers=WRITE).json()
    resp = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/exams",
        json={"exam_style": "standard", "answer_mode": "blank_plus_key"},
        headers=WRITE,
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "forge_grounding_required"


def test_exam_paper_create_refine_isolation_and_delete(isolated_client) -> None:
    client, ws = isolated_client
    nb1 = client.post("/api/v1/notebooks", json={"title": "信号与系统"}, headers=WRITE).json()
    nb2 = client.post("/api/v1/notebooks", json={"title": "高等数学"}, headers=WRITE).json()

    src_id = _seed_indexed_source(
        ws,
        nb1["id"],
        "2025期末真题与傅里叶讲义.pdf",
        "傅里叶变换将时域信号映射到频域，连续时间傅里叶变换定义为积分形式。"
        "卷积定理指出时域卷积对应频域相乘，且频域卷积对应时域相乘乘以常数因子。"
        "采样定理要求采样频率必须严格大于信号最高频率的两倍以避免频谱混叠。"
        "离散傅里叶变换 DFT 在有限长序列上截断会引起频谱泄漏，常用汉宁窗或海明窗抑制旁瓣。",
    )

    # Create standard paper with custom sections (including custom non-MC type)
    res = client.post(
        f"/api/v1/notebooks/{nb1['id']}/forge/exams",
        json={
            "title": "信号与系统 · 全真模拟卷 A",
            "source_ids": [src_id],
            "difficulty": "L3",
            "exam_style": "standard",
            "answer_mode": "blank_plus_key",
            "structure_mode": "custom",
            "duration_minutes": 120,
            "extra_prompt": "重点考察采样定理与频谱泄漏",
            "sections": [
                {"type": "single_choice", "label": "单项选择题", "count": 2, "points_each": 5},
                {"type": "fill_blank", "label": "填空题", "count": 2, "points_each": 5},
                {"type": "calculation", "label": "计算题", "count": 1, "points_each": 40},
                {"type": "custom", "label": "综合论述题", "count": 1, "points_each": 40},
            ],
        },
        headers=WRITE,
    )
    assert res.status_code == 200, res.text
    paper = res.json()
    assert paper["kind"] == "exam_paper"
    assert paper["difficulty"] == "L3"
    assert paper["revision"] == 1
    assert "姓名：__" in paper["content_markdown"]
    assert "参考答案与评分解析" in paper["content_markdown"]
    assert "综合论述题" in paper["content_markdown"]
    from backend.workspace.forge.exam_selection import extract_exam_questions

    questions = extract_exam_questions(paper["content_markdown"])
    assert len(questions) == 6
    assert all(q.stem and q.answer for q in questions)
    assert "\\dfrac" in paper["content_markdown"]

    # Summary reflects the created exam paper
    summary = client.get(f"/api/v1/notebooks/{nb1['id']}/forge/summary").json()
    assert summary["indexed_sources"] == 1
    assert summary["exam_papers_count"] == 1

    # An earlier revision's verification cannot certify the revised answers.
    with ws.lease() as store, store.transaction(write=True) as conn:
        conn.execute("UPDATE forge_assets SET meta_json = ? WHERE id = ?",
                     (json.dumps({**paper["meta"], "verification_summary": {"passed": True}}), paper["id"]))

    # Refine to teacher_annotated mode
    ref = client.post(
        f"/api/v1/notebooks/{nb1['id']}/forge/exams/{paper['id']}/refine",
        json={
            "instruction": "改成教师解析版并强化卷积定理考点",
            "answer_mode": "teacher_annotated",
            "exam_style": "training",
            "difficulty": "L4",
        },
        headers=WRITE,
    )
    assert ref.status_code == 200, ref.text
    refined = ref.json()
    assert refined["revision"] == 2
    assert "verification_summary" not in refined["meta"]
    assert refined["difficulty"] == "L4"
    assert "【教师解析】" in refined["content_markdown"]
    revised = extract_exam_questions(refined["content_markdown"])
    assert len(revised) == 6
    assert all(q.stem and q.answer and q.explanation for q in revised)
    assert len(refined["meta"]["refine_history"]) == 1

    # Cross-course isolation
    assert client.get(f"/api/v1/notebooks/{nb2['id']}/forge/exams/{paper['id']}").status_code == 404
    assert (
        client.delete(f"/api/v1/notebooks/{nb2['id']}/forge/exams/{paper['id']}", headers=WRITE).status_code
        == 404
    )

    # Delete succeeds in owning course
    assert (
        client.delete(f"/api/v1/notebooks/{nb1['id']}/forge/exams/{paper['id']}", headers=WRITE).status_code
        == 200
    )
    assert client.get(f"/api/v1/notebooks/{nb1['id']}/forge/exams").json() == []


@pytest.mark.parametrize("mode", ["teacher_annotated", "blank_plus_key"])
@pytest.mark.parametrize("answer", ["E", "A、B"])
def test_printable_single_choice_requires_one_available_key(mode, answer):
    from backend.workspace.common import WorkspaceError
    from backend.workspace.forge.exam_service import _check_exam_content

    stem = "# 模拟卷\n\n## 一、单项选择题\n\n1. 合格率是多少？\nA. 60%\nB. 80%\nC. 50%\nD. 90%\n"
    key = "\n## 参考答案与解析\n\n1. 答案：" if mode == "blank_plus_key" else "\n答案："
    _check_exam_content(stem + key + "B", mode)
    _check_exam_content(stem.replace("B. 80%", "B. SQL") + key + "SQL", mode)
    with pytest.raises(WorkspaceError, match="选项") as exc:
        _check_exam_content(stem + key + answer, mode)
    assert exc.value.code == "forge_invalid_model_output"


def test_custom_paper_prompt_uses_global_ranges_and_duplicate_keys_still_fail():
    from backend.workspace.common import WorkspaceError
    from backend.workspace.forge.exam_service import _build_exam_user_prompt, _check_exam_content
    from backend.workspace.forge.grounding import CourseEvidenceBundle, GroundedChunk
    from backend.workspace.forge.models import ExamPaperCreateRequest, ExamSectionSpec

    chunk = GroundedChunk("s1", "统计.md", "第一节", "样本均值是所有观测值的算术平均数。")
    bundle = CourseEvidenceBundle("nb", "统计", "default", 10, ["s1"], ["统计.md"], [], [chunk], [], False, "")
    sections = [ExamSectionSpec(type="single_choice", count=3, points_each=10),
                ExamSectionSpec(type="calculation", count=1, points_each=70)]
    req = ExamPaperCreateRequest(structure_mode="custom", sections=sections, source_ids=["s1"])
    prompt = _build_exam_user_prompt(bundle, req, sections, "期末")
    assert "主问题号 1–3" in prompt and "主问题号 4，" in prompt
    with pytest.raises(WorkspaceError, match="题号"):
        _check_exam_content("## 一、选择题\n1. 选项\n## 二、计算题\n1. 计算\n"
                            "## 参考答案\n1. 答案：B\n1. 答案：10", "blank_plus_key")


def test_unresolved_answer_conflict_cannot_publish_an_exam(isolated_client, monkeypatch):
    from backend.workspace.forge import exam_service
    from backend.workspace.forge.verifier_service import VerificationOutcome

    async def conflicting(markdown, **kwargs):
        return markdown, VerificationOutcome(
            quality_mode="standard", passed=False,
            remaining_issues=[{"layer": "L2_sandbox", "question_number": 1, "summary": "计数冲突"}],
        )

    monkeypatch.setattr(exam_service, "verify_and_repair_exam_paper", conflicting)
    client, ws = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "复核"}, headers=WRITE).json()["id"]
    source = _seed_indexed_source(ws, nb, "计数.md", "SQL COUNT(x) 排除空值。")
    path = f"/api/v1/notebooks/{nb}/forge"
    response = client.post(path + "/exams", headers=WRITE, json={
        "source_ids": [source], "quality_mode": "standard",
        "blueprint": {"items": [{"number": 1, "knowledge_point": "计数"}]},
    })
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "forge_verification_conflict"
    assert client.get(path + "/summary").json()["exam_papers_count"] == 0


@pytest.mark.parametrize("review", ["uncertain", "explanation", "ok"])
def test_open_question_verdict_controls_publication(isolated_client, monkeypatch, review):
    from backend.workspace.forge import exam_service, llm_bridge

    paper = "# 开放题\n## 一、简答题\n1. 任选一个季节说明理由。\n## 参考答案\n1. 答案：春天\n解析：气候温和。"
    calls = []

    async def respond(*args, schema_name="generate", user_prompt, **kw):
        calls.append(schema_name)
        if schema_name == "generate":
            text = paper
        elif schema_name == "forge_l3_blind_solve":
            assert "春天" not in user_prompt
            text = '{"solved":[{"question_number":1,"blind_answer":"秋天","stem_flaw":"有多种观点"}]}'
        elif schema_name == "forge_l3_reconcile":
            text = json.dumps({"reviews":[{"question_number":1, "verdict":review,
                                          "reason":"模拟解析异议" if review == "explanation" else ""}]})
        else:
            assert schema_name == "forge_exam_local_repair"
            text = paper.replace("春天", "秋天")
        return llm_bridge.ForgeLLMResult(text=text, generation_mode="llm", provider_name="Isolated", model="other")

    for mod in (exam_service, llm_bridge):
        monkeypatch.setattr(mod, "call_forge_llm_with_runtime", respond)
    client, _ = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title":"写作"}, headers=WRITE).json()["id"]
    path = f"/api/v1/notebooks/{nb}/forge/exams"
    response = client.post(path, headers=WRITE, json={
        "title":"开放题", "allow_free_generation":True, "quality_mode":"deep",
        "blueprint":{"items":[{"number":1, "knowledge_point":"写作"}]},
    })
    assert calls[:3] == ["generate", "forge_l3_blind_solve", "forge_l3_reconcile"]
    if review == "explanation":
        assert calls[3:] == ["forge_exam_local_repair"]
        assert response.status_code == 502 and response.json()["detail"]["code"] == "forge_verification_conflict"
        assert client.get(path).json() == []
        return
    assert len(calls) == 3 and response.is_success
    saved = client.get(path + "/" + response.json()["id"]).json()
    assert "春天" in saved["content_markdown"] and "秋天" not in saved["content_markdown"]
    summary = saved["meta"]["verification_summary"]
    assert summary["passed"] is (review == "ok")
    assert summary["l3_status"] == ("completed" if review == "ok" else "incomplete")
