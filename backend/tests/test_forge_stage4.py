"""Stage 4 tests: Pandas learning analytics API and standalone CLI script parity."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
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
        yield client, app.state.workspace, data_dir


def test_retained_mistakes_do_not_invent_window_attempts(isolated_client):
    from scripts.analyze_learning import _format_markdown

    client, ws, _ = isolated_client
    course = client.post("/api/v1/notebooks", json={"title": "分析样本"}, headers=WRITE).json()["id"]
    with ws.lease() as store, store.transaction(write=True) as conn:
        for count, offset, removed in [(3, 1, 0), (3, 0, 0), (9, 0, 1)]:
            conn.execute(
                """INSERT INTO forge_mistakes (
                    id, notebook_id, question_fingerprint, question_type, stem, knowledge_point,
                    wrong_count, wrong_count_offset, is_removed, created_at, updated_at
                ) VALUES (?, ?, ?, 'single_choice', '例题', '行列式', ?, ?, ?, ?, ?)""",
                (str(uuid.uuid4()), course, uuid.uuid4().hex, count, offset, removed, utc_now(), utc_now()),
            )
    response = client.get(f"/api/v1/notebooks/{course}/forge/analytics?days=7")
    assert response.status_code == 200
    report = response.json()
    assert report["overview"]["total_attempts"] == 0
    assert report["overview"]["active_mistakes"] == 2
    point, = report["weak_points"]
    assert point["wrong_count"] == 5
    assert point["attempts"] == 0
    assert point["active_wrong_count"] == 5
    assert point["window_wrong_count"] == 0
    assert "| 行列式 | 2 | 5 | 0 | 本期未作答 |" in _format_markdown(report)


def test_pandas_analytics_api_and_cli_parity(isolated_client) -> None:
    client, ws, data_dir = isolated_client
    nb = client.post("/api/v1/notebooks", json={"title": "线性代数"}, headers=WRITE).json()

    # Seed an indexed source
    sid = str(uuid.uuid4())
    now = utc_now()
    text = (
        "矩阵的秩等于行秩也等于列秩，初等变换不改变矩阵的秩。"
        "对称矩阵的不同特征值对应的特征向量彼此正交，实对称矩阵必可正交对角化。"
    )
    with ws.lease() as store:
        with store.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO sources (
                    id, notebook_id, filename, storage_key, mime, size, sha256,
                    created_at, version, index_status, kind
                ) VALUES (?, ?, '线代核心.md', ?, 'text/markdown', ?, ?, ?, 1, 'ready', 'markdown')
                """,
                (sid, nb["id"], f"test/{sid}.md", len(text.encode("utf-8")), uuid.uuid4().hex, now),
            )
            conn.execute(
                """
                INSERT INTO source_chunks (
                    id, notebook_id, source_id, source_version, index_version, ordinal,
                    locator_json, text
                ) VALUES (?, ?, ?, 1, 1, 1, '{"kind":"text","line_start":1,"line_end":2}', ?)
                """,
                (str(uuid.uuid4()), nb["id"], sid, text),
            )

    # Run a quiz with 1 right + 1 wrong answer and 1 flashcard review
    quiz = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes",
        json={
            "mode": "instant",
            "counts": {"single_choice": 2, "multiple_choice": 0, "true_false": 0, "fill_blank": 0},
        },
        headers=WRITE,
    ).json()
    client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{quiz['id']}/answer",
        json={"question_index": 0, "user_answer": quiz["questions"][0]["answer"]},
        headers=WRITE,
    )
    client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/quizzes/{quiz['id']}/answer",
        json={"question_index": 1, "user_answer": "Z"},
        headers=WRITE,
    )
    fc = client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/flashcards",
        json={"card_type": "qa", "front": "实对称矩阵性质？", "back": "必可正交对角化"},
        headers=WRITE,
    ).json()
    client.post(
        f"/api/v1/notebooks/{nb['id']}/forge/flashcards/{fc['id']}/review",
        json={"rating": 3},
        headers=WRITE,
    )

    api_res = client.get(f"/api/v1/notebooks/{nb['id']}/forge/analytics?days=14")
    assert api_res.status_code == 200, api_res.text
    api_data = api_res.json()
    assert api_data["overview"]["total_attempts"] == 2
    assert api_data["overview"]["quiz_accuracy_7d"] == 0.5
    assert api_data["overview"]["active_mistakes"] == 1
    assert api_data["overview"]["total_flashcards"] == 1
    assert api_data["overview"]["total_reviews"] == 1
    assert api_data["overview"]["study_streak_days"] >= 1
    assert len(api_data["weak_points"]) >= 1

    # Run standalone CLI script against the exact SQLite DB and verify identical metrics!
    db_files = list(data_dir.rglob("*.db")) + list(data_dir.rglob("*.sqlite*"))
    assert db_files, f"No sqlite db found under {data_dir}"
    cli_proc = subprocess.run(
        [
            sys.executable,
            "scripts/analyze_learning.py",
            "--db",
            str(db_files[0]),
            "--notebook-id",
            nb["id"],
            "--days",
            "14",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    cli_data = json.loads(cli_proc.stdout)
    assert cli_data["overview"] == api_data["overview"]
    assert cli_data["weak_points"] == api_data["weak_points"]
    assert cli_data["flashcard_mastery"] == api_data["flashcard_mastery"]
def test_curated_report_pdf_preserves_mixed_content_at_readable_sizes():
    from io import BytesIO

    from pypdf import PdfReader

    from backend.workspace.forge.report_pdf import compile_report_pdf

    markdown = (
        "# 排版检查\n\nRhythm MARK 正文与 $x^2$，费用 $12 到 $20。\n\n"
        "```text\nCode MARK\n```\n\n"
        "| 编号 | Table MARK |\n|---|---|\n"
        + "\n".join(f"| ROW{i:03} | 课程证据与计算过程 |" for i in range(85))
        + "\n\n## 参考来源\n\nLecture MARK"
    )
    data, fallback = compile_report_pdf("排版检查", markdown)
    reader = PdfReader(BytesIO(data))
    sizes: dict[str, float] = {}
    pages = []
    for page in reader.pages:
        def capture(text, _ctm, _tm, _font, size):
            for label in ("Rhythm MARK", "Code MARK"):
                if label in text:
                    sizes[label] = size
        pages.append(page.extract_text(visitor_text=capture))

    assert not fallback
    assert sizes == {"Rhythm MARK": 12, "Code MARK": 10}
    assert sum("Table MARK" in text for text in pages) >= 2
    assert all(f"ROW{i:03}" in "\n".join(pages) for i in range(85))
    assert "$12" in pages[0] and "$20" in pages[0]
    assert "Lecture MARK" in pages[-1]


def test_report_pdf_separates_body_lines_paragraphs_and_headings():
    import pypdfium2

    from backend.workspace.forge.report_pdf import compile_report_pdf

    marks = ["正文重复一行", "正文重复二行", "正文重复三行", "第二段的示例", "章节标题", "章节第一句", "次级标题", "小节的第一句"]
    pdf, _ = compile_report_pdf(
        "排版测量",
        "# 排版测量\n\n正文重复一行。  \n正文重复二行。  \n正文重复三行。\n\n第二段的示例。\n\n"
        "## 章节标题\n\n章节第一句。\n\n### 次级标题\n\n小节的第一句。",
    )
    with pypdfium2.PdfDocument(pdf) as document:
        page = document[0]
        text = page.get_textpage()
        positions = [text.get_charbox(text.search(mark).get_next()[0])[1] for mark in marks]

    line_one, line_two, paragraph, major_above, major_below, minor_above, minor_below = (
        a - b for a, b in zip(positions, positions[1:])
    )
    assert min(line_one, line_two) >= 20
    assert paragraph >= max(line_one, line_two) + 3
    assert major_above > minor_above > max(line_one, line_two)
    assert min(major_below, minor_below) >= 17
