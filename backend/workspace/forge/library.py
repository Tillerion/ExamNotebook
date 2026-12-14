"""Browse the complete Forge collection while keeping the recent feed compact."""

from __future__ import annotations

import sqlite3
from collections import Counter

from pydantic import BaseModel

from .folders import ForgeFolder, list_folders, require_folder
from .jobs import list_forge_feed
from .models import ForgeFeedItem, ForgeFeedKind

_CATEGORY_LABELS: dict[str, tuple[str, ForgeFeedKind]] = {
    "exam_paper": ("模拟试卷", "exam_paper"),
    "quiz:instant": ("即时刷题", "quiz"),
    "quiz:mock": ("模拟小测", "quiz"),
    "quiz:mistake_retry": ("错题重刷", "quiz"),
    "report": ("精选报告", "report"),
    "mindmap": ("思维导图", "mindmap"),
    "interactive_html": ("交互式网页", "interactive_html"),
    "presentation": ("教学 PPT", "presentation"),
    "audio_overview": ("音频概览", "audio_overview"),
    "study_book": ("精讲教材", "study_book"),
    "flashcards": ("FSRS 闪卡", "flashcards"),
}


class ForgeLibraryGroup(ForgeFolder):
    kind: ForgeFeedKind


class ForgeLibraryPage(BaseModel):
    items: list[ForgeFeedItem]
    total: int
    groups: list[ForgeLibraryGroup]
    folders: list[ForgeFolder]


def _category(item: ForgeFeedItem) -> str:
    return f"quiz:{item.quiz_mode}" if item.kind == "quiz" else item.kind


def browse_library(
    conn: sqlite3.Connection, notebook_id: str, *, category: str, folder_id: str, search: str, offset: int, limit: int,
) -> ForgeLibraryPage:
    items = list_forge_feed(conn, notebook_id, limit=None)
    counts = Counter(_category(item) for item in items)
    groups = [ForgeLibraryGroup(id=key, name=label, kind=kind, count=counts[key])
              for key, (label, kind) in _CATEGORY_LABELS.items() if counts[key]]

    if folder_id:
        require_folder(conn, notebook_id, "artifacts", folder_id)
        members = {(row["artifact_kind"], row["artifact_id"]) for row in conn.execute(
            "SELECT artifact_kind, artifact_id FROM forge_folder_members WHERE folder_id = ?", (folder_id,),
        )}
        items = [item for item in items if (item.kind, item.id) in members]
    if category:
        items = [item for item in items if _category(item) == category]
    query = search.strip().casefold()
    if query:
        items = [item for item in items if query in f"{item.title} {item.badge} {item.subtitle}".casefold()]
    return ForgeLibraryPage(
        items=items[offset:offset + limit],
        total=len(items),
        groups=groups,
        folders=list_folders(conn, notebook_id, "artifacts").folders,
    )
