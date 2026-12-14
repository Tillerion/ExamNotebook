"""Standalone CLI learning analytics script sharing the exact Pandas core with the Web UI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.workspace.db import WorkspaceManager  # noqa: E402
from backend.workspace.forge.analytics import compute_course_analytics  # noqa: E402


def _format_markdown(report: dict) -> str:
    ov = report["overview"]
    acc_str = (
        f"{ov['quiz_accuracy_7d'] * 100:.1f}%"
        if ov["quiz_accuracy_7d"] is not None
        else "暂无数据"
    )
    lines = [
        f"# 学习数据分析报告 · {report['notebook_title'] or report['notebook_id']}",
        "",
        f"- 统计窗口：近 {report['window_days']} 天",
        f"- 已索引资料：{ov['indexed_sources']} 份",
        f"- 累计刷题作答：{ov['total_attempts']} 题（近 7 天正确率：{acc_str}）",
        f"- 待攻克错题：{ov['active_mistakes']} 题",
        f"- 闪卡进度：共 {ov['total_flashcards']} 张（待复习 {ov['due_flashcards']} 张，窗口期复习 {ov['total_reviews']} 次）",
        f"- 连续学习天数：{ov['study_streak_days']} 天",
        "",
        "## 薄弱知识点排行",
        "",
    ]
    if report["weak_points"]:
        lines.append("| 知识点 | 错题本留存 | 留存题错次 | 本期错次 | 本期正确率 |")
        lines.append("| :--- | :---: | :---: | :---: | :---: |")
        for wp in report["weak_points"]:
            accuracy = f"{wp['accuracy'] * 100:.0f}%" if wp["attempts"] else "本期未作答"
            lines.append(
                f"| {wp['knowledge_point']} | {wp['active_mistakes']} | {wp['active_wrong_count']} | "
                f"{wp['window_wrong_count']} | {accuracy} |"
            )
    else:
        lines.append("当前暂无显著薄弱知识点。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze ExamNotebook course learning data with Pandas.")
    parser.add_argument("--db", type=Path, default=None, help="Explicit path to workspace SQLite DB")
    parser.add_argument("--notebook-id", type=str, default=None, help="Target notebook ID (defaults to latest active)")
    parser.add_argument("--days", type=int, default=14, help="Analytics lookback window in days")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args(argv)

    def _run_on_conn(conn: sqlite3.Connection) -> dict:
        nb_id = args.notebook_id
        safe_days = max(1, min(90, int(args.days)))
        if not nb_id:
            row = conn.execute(
                "SELECT id FROM notebooks WHERE archived = 0 ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if row is None:
                raise SystemExit("未找到活跃课程。")
            nb_id = str(row["id"])
        else:
            row = conn.execute("SELECT id FROM notebooks WHERE id = ?", (nb_id,)).fetchone()
            if row is None:
                raise SystemExit(f"未找到指定课程：{nb_id}")
        return compute_course_analytics(conn, nb_id, days=safe_days)

    if args.db is not None:
        conn = sqlite3.connect(str(args.db))
        conn.row_factory = sqlite3.Row
        try:
            report = _run_on_conn(conn)
        finally:
            conn.close()
    else:
        manager = WorkspaceManager()
        with manager.lease() as store:
            with store.transaction(write=False) as conn:
                report = _run_on_conn(conn)

    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
