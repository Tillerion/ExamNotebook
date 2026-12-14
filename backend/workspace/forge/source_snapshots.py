"""Build the stable, course-scoped content rendition published from Forge."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..common import WorkspaceError, require_notebook
from .book_service import get_book_detail, render_book_markdown
from .exam_service import get_forge_asset
from .html_bundler import extract_searchable_markdown_from_html
from .html_service import get_interactive_html_artifact
from .typst_compiler import exam_student_markdown


class ForgeSourcePublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["report", "exam_paper", "mindmap", "flashcards", "interactive_html", "study_book"]
    asset_id: str | None = Field(default=None, max_length=120)
    revision: int | None = Field(default=None, ge=1)
    exam_mode: Literal["student", "teacher"] = "student"
    card_ids: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def validate_scope(self):
        if self.kind == "flashcards":
            if self.asset_id or self.revision or not self.card_ids:
                raise ValueError("请选择要加入来源的闪卡。")
        elif not self.asset_id or self.revision is None or self.card_ids:
            raise ValueError("需要指定成果和当前版本。")
        return self


@dataclass(frozen=True)
class ForgeSourceSnapshot:
    title: str
    markdown: str
    provenance: dict[str, Any]


def _asset_snapshot(conn: sqlite3.Connection, notebook_id: str, req: ForgeSourcePublishRequest) -> ForgeSourceSnapshot:
    asset = get_forge_asset(conn, notebook_id, req.asset_id or "")
    if asset.kind != req.kind:
        raise WorkspaceError(404, "forge_asset_not_found", "未找到所选的 Forge 成果。")
    if asset.revision != req.revision:
        raise WorkspaceError(409, "forge_revision_changed", "成果已更新，请刷新后按当前版本加入。")
    title = f"{asset.title} · v{asset.revision}"
    content = asset.content_markdown
    if req.kind == "exam_paper":
        if req.exam_mode == "student":
            content = exam_student_markdown(content, answer_mode=str(asset.config.get("answer_mode") or "blank_plus_key"))
        title += " · 学生卷" if req.exam_mode == "student" else " · 教师卷"
    provenance = {
        "schema_version": 1,
        "kind": req.kind,
        "asset_id": asset.id,
        "revision": asset.revision,
        "source_ids": asset.source_ids,
    }
    if req.kind == "exam_paper":
        provenance["scope"] = req.exam_mode
    if req.kind == "mindmap":
        provenance["scope"] = "node_hierarchy"
    return ForgeSourceSnapshot(title, content, provenance)


def _selected_cards(conn: sqlite3.Connection, notebook_id: str, req: ForgeSourcePublishRequest) -> ForgeSourceSnapshot:
    ids = sorted(set(req.card_ids))
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""SELECT id, card_type, front, back, source_citation FROM forge_flashcards
            WHERE notebook_id = ? AND id IN ({placeholders}) ORDER BY id""",
        (notebook_id, *ids),
    ).fetchall()
    if len(rows) != len(ids):
        raise WorkspaceError(404, "flashcard_not_found", "部分闪卡不存在或不属于当前课程。")
    lines = ["# 所选闪卡", ""]
    cards = []
    for index, row in enumerate(rows, start=1):
        lines.extend([f"## 卡片 {index}", "", "### 正面", "", row["front"], "", "### 背面", "", row["back"], ""])
        if row["source_citation"]:
            lines.extend([f"原出处：{row['source_citation']}", ""])
        cards.append(dict(row))
    revision = hashlib.sha256(json.dumps(cards, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return ForgeSourceSnapshot(
        f"所选闪卡（{len(ids)} 张）", "\n".join(lines),
        {"schema_version": 1, "kind": "flashcards", "scope": "selected_cards", "card_ids": ids, "content_revision": revision},
    )


def _interactive_html_snapshot(
    conn: sqlite3.Connection, notebook_id: str, req: ForgeSourcePublishRequest
) -> ForgeSourceSnapshot:
    art = get_interactive_html_artifact(
        conn,
        notebook_id,
        req.asset_id or "",
        revision=req.revision,
        include_preview=False,
    )
    markdown = extract_searchable_markdown_from_html(
        art.current_html,
        title=art.title,
        prompt=art.prompt,
        revision=art.current_revision,
    )
    title = f"{art.title} · v{art.current_revision} · 交互网页"
    provenance = {
        "schema_version": 1,
        "kind": "interactive_html",
        "asset_id": art.id,
        "revision": art.current_revision,
        "source_ids": art.source_ids,
        "scope": "interactive_html_text",
    }
    return ForgeSourceSnapshot(title, markdown, provenance)


def _study_book_snapshot(
    conn: sqlite3.Connection, notebook_id: str, req: ForgeSourcePublishRequest
) -> ForgeSourceSnapshot:
    book = get_book_detail(conn, notebook_id, req.asset_id or "")
    markdown = render_book_markdown(book)
    title = f"{book.title} · v{book.revision} · 精讲教材"
    provenance = {
        "schema_version": 1,
        "kind": "study_book",
        "asset_id": book.id,
        "revision": book.revision,
        "source_ids": book.source_ids,
        "scope": "study_book_markdown",
    }
    return ForgeSourceSnapshot(title, markdown, provenance)


_ADAPTERS: dict[str, Callable[[sqlite3.Connection, str, ForgeSourcePublishRequest], ForgeSourceSnapshot]] = {
    "report": _asset_snapshot,
    "exam_paper": _asset_snapshot,
    "mindmap": _asset_snapshot,
    "flashcards": _selected_cards,
    "interactive_html": _interactive_html_snapshot,
    "study_book": _study_book_snapshot,
}


def build_forge_source_snapshot(
    conn: sqlite3.Connection, notebook_id: str, req: ForgeSourcePublishRequest,
) -> ForgeSourceSnapshot:
    require_notebook(conn, notebook_id)
    snapshot = _ADAPTERS[req.kind](conn, notebook_id, req)
    if not snapshot.markdown.strip():
        raise WorkspaceError(422, "forge_source_empty", "这一版本没有可索引的内容。")
    return snapshot
