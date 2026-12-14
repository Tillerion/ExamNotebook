"""Additive Obsidian Vault course sync engine with preview diff, .canvas, .base, and user-notes protection."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import logging
import re
import sqlite3
import threading
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Mapping
import uuid

from ..common import WorkspaceError, require_notebook, utc_now
from ..course_files import _id_suffix, safe_name
from ..db import WorkspaceManager, WorkspaceStore
from ..forge import book_service
from ..sources import _resolve_storage_path
from .mount_service import resolve_effective_sync_subdir
from .vault_fs import (
    resolve_vault_path,
    validate_vault_root,
    vault_file_digest,
    write_vault_bytes_atomic,
    write_vault_text_atomic,
)

logger = logging.getLogger(__name__)

USER_NOTES_START = "<!-- examnotebook:user-notes-start -->"
USER_NOTES_END = "<!-- examnotebook:user-notes-end -->"
DEFAULT_USER_NOTES_HINT = "<!-- 在此处补充你的手写思考、批注与 [[双链]]；ExamNotebook 增量同步时会完整保留本区内容 -->"

DEFAULT_SYNC_MODULES: dict[str, bool] = {
    "study_books": True,
    "reports": True,
    "mistakes": True,
    "exam_papers": True,
    "mindmaps": True,
    "concept_graph": True,
    "notes": True,
    "flashcards": True,
    "quizzes": False,
    "conversations": False,
    "learning_profile": False,
    "interactive_html": False,
}

SYNC_MODULE_LABELS: dict[str, str] = {
    "study_books": "精讲教材（MD + PDF）",
    "reports": "精选报告（MD + PDF）",
    "mistakes": "错题本与好题（MD + .base 视图）",
    "exam_papers": "模拟试卷（PDF + 索引卡）",
    "mindmaps": "思维导图（.canvas + 大纲）",
    "concept_graph": "概念图谱（.canvas + 摘要）",
    "notes": "课程笔记（含图片附件）",
    "flashcards": "FSRS 闪卡盒",
    "quizzes": "交互测验复盘",
    "conversations": "精选对话记录",
    "learning_profile": "课程学情复盘",
    "interactive_html": "交互网页（.html 离线附件）",
}

_NOTE_ASSET_URL_RE = re.compile(
    r"/api/v1/notebooks/[0-9a-f-]+/notes/[0-9a-f-]+/assets/([0-9a-f-]+)",
    re.IGNORECASE,
)

_SYNC_WRITE_LOCK = threading.Lock()
_MAX_SYNC_MARKDOWN_BYTES = 8 * 1024 * 1024

_AUTO_SYNC_LOCK = threading.Lock()
_AUTO_SYNC_TIMERS: dict[str, threading.Timer] = {}


@dataclass(slots=True)
class PlannedSyncFile:
    module_kind: str
    artifact_key: str
    rel_path: str
    content_kind: Literal["markdown", "text", "bytes"]
    text_body: str = ""
    raw_bytes: bytes = b""
    source_revision: int = 1
    supports_user_notes: bool = True
    managed_hash: str = ""

    def compute_hash(self) -> str:
        if self.managed_hash:
            return self.managed_hash
        if self.content_kind == "bytes":
            self.managed_hash = hashlib.sha256(self.raw_bytes).hexdigest()
        else:
            body = self.text_body
            if self.content_kind == "markdown" and self.supports_user_notes:
                body = body.replace("\r\n", "\n").rstrip() + "\n"
            self.managed_hash = hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()
        return self.managed_hash


def normalize_sync_modules(raw: Mapping[str, Any] | None) -> dict[str, bool]:
    merged = dict(DEFAULT_SYNC_MODULES)
    if isinstance(raw, Mapping):
        for key in DEFAULT_SYNC_MODULES:
            if key in raw:
                merged[key] = bool(raw[key])
    return merged


def _yaml_quote(value: Any) -> str:
    text = str(value if value is not None else "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{text}"'


def _build_frontmatter(fields: dict[str, Any]) -> str:
    lines = ["---"]
    for key, val in fields.items():
        if isinstance(val, bool):
            lines.append(f"{key}: {'true' if val else 'false'}")
        elif isinstance(val, (int, float)):
            lines.append(f"{key}: {val}")
        elif isinstance(val, list):
            if not val:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in val:
                    lines.append(f"  - {_yaml_quote(item)}")
        else:
            lines.append(f"{key}: {_yaml_quote(val)}")
    lines.append("---")
    return "\n".join(lines)


def _split_protected_notes(text: str) -> tuple[str, str, str] | None:
    body, start, tail = text.rpartition(USER_NOTES_START)
    newline = "\r\n" if body.endswith("\r\n\r\n") else "\n"
    ending = f"{USER_NOTES_END}{newline}"
    if not start or not body.endswith(newline * 2) or not tail.endswith(ending):
        return None
    # Earlier versions hashed the generated Markdown with one final newline.
    return body[:-len(newline)], tail[:-len(ending)], newline


def _merge_protected_notes(body: str, notes: str, newline: str = "\n") -> str:
    managed = body.rstrip().replace("\r\n", "\n").replace("\n", newline)
    return f"{managed}{newline}{newline}{USER_NOTES_START}{notes}{USER_NOTES_END}{newline}"


def ensure_sync_target_available(
    conn: sqlite3.Connection, notebook_id: str, vault_root: Path, target_subdir: str
) -> None:
    """Keep different courses out of each other's current and recorded output folders."""
    target = resolve_vault_path(vault_root, target_subdir, for_write=True)
    bindings = conn.execute(
        "SELECT b.notebook_id, b.sync_target_subdir, v.root_path, v.default_sync_subdir "
        "FROM obsidian_course_bindings b JOIN obsidian_vaults v ON v.id = b.vault_id "
        "WHERE b.notebook_id <> ?", (notebook_id,),
    )
    destinations = [
        (row["root_path"], resolve_effective_sync_subdir(
            row["default_sync_subdir"], row["sync_target_subdir"], row["notebook_id"]
        ))
        for row in bindings
    ]
    previous = conn.execute(
        "SELECT DISTINCT v.root_path, r.rel_path FROM obsidian_sync_records r "
        "JOIN obsidian_vaults v ON v.id = r.vault_id "
        "WHERE r.notebook_id <> ? AND r.artifact_key = 'course_overview_moc'", (notebook_id,),
    )
    destinations.extend((row["root_path"], str(PurePosixPath(row["rel_path"]).parent)) for row in previous)
    for root_path, subdir in destinations:
        other = Path(root_path) / subdir
        if target.is_relative_to(other) or other.is_relative_to(target):
            raise WorkspaceError(
                409, "obsidian_sync_target_conflict",
                "同步目录与另一门课程的目录重叠。请留空使用默认路径，或为本课另选目录。",
            )


def _find_archived_pdfs(store_root: Path, notebook_id: str, asset_id: str) -> list[tuple[str, Path]]:
    pdf_dir = store_root / "course-files" / "pdfs" / notebook_id
    if not pdf_dir.is_dir():
        return []
    suffix = f"--{_id_suffix(asset_id)}-"
    found: list[tuple[str, Path]] = []
    for p in sorted(pdf_dir.glob("*.pdf")):
        if suffix in p.name:
            found.append((p.name, p))
    return found


def _parse_mindmap_to_canvas(title: str, content_markdown: str) -> str:
    """Convert a Markdown heading/bullet mindmap into a valid Obsidian JSON Canvas (.canvas)."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    root_id = "node-root"
    nodes.append(
        {
            "id": root_id,
            "type": "text",
            "x": 0,
            "y": 0,
            "width": 300,
            "height": 84,
            "color": "5",
            "text": f"# {title}",
        }
    )

    branch_items: list[tuple[str, list[str]]] = []
    current_branch: str | None = None
    current_leaves: list[str] = []

    for raw_line in (content_markdown or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        hm = re.match(r"^(#{1,4})\s+(.+)$", line)
        if hm:
            level = len(hm.group(1))
            heading = hm.group(2).strip()
            if level == 1 and not branch_items and current_branch is None:
                continue
            if level <= 2:
                if current_branch is not None:
                    branch_items.append((current_branch, current_leaves))
                current_branch = heading
                current_leaves = []
            else:
                if current_branch is None:
                    current_branch = heading
                    current_leaves = []
                else:
                    current_leaves.append(heading)
            continue
        bm = re.match(r"^[-*+]\s+(.+)$", line)
        if bm:
            item = bm.group(1).strip()
            if current_branch is None:
                current_branch = item
                current_leaves = []
            else:
                current_leaves.append(item)

    if current_branch is not None:
        branch_items.append((current_branch, current_leaves))

    if not branch_items:
        branch_items = [("核心要点", ["请结合课程资料与原导图展开复习"])]

    branch_y = -((len(branch_items) - 1) * 180) // 2
    for b_idx, (b_title, leaves) in enumerate(branch_items[:24]):
        bid = f"node-b-{b_idx}"
        by = branch_y + b_idx * 180
        nodes.append(
            {
                "id": bid,
                "type": "text",
                "x": 400,
                "y": by,
                "width": 260,
                "height": 74,
                "color": "4",
                "text": f"## {b_title}",
            }
        )
        edges.append(
            {
                "id": f"edge-r-{b_idx}",
                "fromNode": root_id,
                "fromSide": "right",
                "toNode": bid,
                "toSide": "left",
            }
        )
        if leaves:
            leaf_text = "\n".join(f"- {lv}" for lv in leaves[:12])
            lid = f"node-l-{b_idx}"
            nodes.append(
                {
                    "id": lid,
                    "type": "text",
                    "x": 740,
                    "y": by - 12,
                    "width": 320,
                    "height": max(96, min(260, 40 + len(leaves[:12]) * 24)),
                    "text": leaf_text,
                }
            )
            edges.append(
                {
                    "id": f"edge-b-{b_idx}",
                    "fromNode": bid,
                    "fromSide": "right",
                    "toNode": lid,
                    "toSide": "left",
                }
            )

    return json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=2) + "\n"


def _build_concept_graph_canvas(
    nodes_rows: list[dict[str, Any]],
    edges_rows: list[dict[str, Any]],
) -> str:
    """Convert V2-5 course_concept_nodes/edges into a valid Obsidian JSON Canvas (.canvas)."""
    color_by_tier = {
        "red": "1",
        "yellow": "2",
        "green": "4",
        "blue": "5",
        "gray": "6",
    }
    relation_label = {
        "depends_on": "先修依赖",
        "contrasts_with": "易混对比",
        "extends": "延伸拓展",
    }

    canvas_nodes: list[dict[str, Any]] = []
    valid_ids: set[str] = set()
    cols = 4
    for idx, row in enumerate(nodes_rows):
        nid = str(row["id"])
        valid_ids.add(nid)
        col = idx % cols
        row_idx = idx // cols
        tier = str(row.get("priority_tier") or "auto")
        status = str(row.get("status") or "active")
        color = "4" if status == "mastered" else color_by_tier.get(tier, "5")
        ch_label = str(row.get("chapter_label") or "").strip()
        summary = str(row.get("summary") or "").strip()
        text_lines = [f"### {row['title']}"]
        if ch_label:
            text_lines.append(f"*{ch_label}*")
        if summary:
            text_lines.append(summary[:180])
        canvas_nodes.append(
            {
                "id": nid,
                "type": "text",
                "x": col * 340,
                "y": row_idx * 200,
                "width": 290,
                "height": 148,
                "color": color,
                "text": "\n\n".join(text_lines),
            }
        )

    canvas_edges: list[dict[str, Any]] = []
    for e_idx, erow in enumerate(edges_rows):
        src = str(erow["from_node_id"])
        dst = str(erow["to_node_id"])
        if src not in valid_ids or dst not in valid_ids:
            continue
        rel = str(erow.get("relation") or "depends_on")
        canvas_edges.append(
            {
                "id": f"cg-edge-{e_idx}",
                "fromNode": src,
                "toNode": dst,
                "label": relation_label.get(rel, rel),
            }
        )

    return json.dumps({"nodes": canvas_nodes, "edges": canvas_edges}, ensure_ascii=False, indent=2) + "\n"


def _build_mistakes_base_yaml(course_title: str, mistakes_folder_rel: str) -> str:
    """Build a valid Obsidian Bases (.base) YAML view for course mistakes."""
    safe_folder = mistakes_folder_rel.replace('"', '\\"')
    safe_course = course_title.replace('"', '\\"')
    return (
        f"# ExamNotebook 自动生成的 Obsidian Bases 错题库视图 · {safe_course}\n"
        "filters:\n"
        "  and:\n"
        '    - file.inFolder("' + safe_folder + '")\n'
        '    - \'type == "mistake"\'\n'
        "properties:\n"
        "  knowledge_point:\n"
        '    displayName: "知识点"\n'
        "  error_reasons:\n"
        '    displayName: "错因"\n'
        "  wrong_count:\n"
        '    displayName: "累计错次"\n'
        "  retry_correct_count:\n"
        '    displayName: "重做答对"\n'
        "  saved_as_good:\n"
        '    displayName: "好题"\n'
        "  difficulty:\n"
        '    displayName: "难度"\n'
        "views:\n"
        "  - type: table\n"
        '    name: "全部错题与好题"\n'
        "    order:\n"
        "      - file.name\n"
        "      - knowledge_point\n"
        "      - error_reasons\n"
        "      - wrong_count\n"
        "      - retry_correct_count\n"
        "      - saved_as_good\n"
        "      - difficulty\n"
        "  - type: table\n"
        '    name: "高频易错优先"\n'
        "    filters:\n"
        "      and:\n"
        '        - "wrong_count >= 2"\n'
        "    order:\n"
        "      - file.name\n"
        "      - knowledge_point\n"
        "      - wrong_count\n"
        "      - error_reasons\n"
    )


def _format_answer_text(raw_json: str) -> str:
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        return str(raw_json or "")
    if isinstance(parsed, list):
        return "、".join(str(x) for x in parsed)
    if parsed is None:
        return ""
    return str(parsed)


def _render_conversation_markdown(conn: sqlite3.Connection, conv: dict[str, Any]) -> str:
    title = str(conv["title"] or "未命名对话")
    lines = [f"# {title}"]
    messages = conn.execute(
        "SELECT id, role, content_json FROM messages WHERE conversation_id = ? ORDER BY position",
        (conv["id"],),
    ).fetchall()
    for msg in messages:
        try:
            content = json.loads(str(msg["content_json"] or "{}"))
        except ValueError:
            content = {}
        role_head = "## 提问" if msg["role"] == "user" else "## 回答"
        lines.append(role_head)
        if content.get("text"):
            lines.append(str(content["text"]))
        # V4 messages store parts on top-level `parts`, falling back to `answer.parts` / `blocks`
        parts = content.get("parts")
        if not isinstance(parts, list):
            ans = content.get("answer")
            parts = ans.get("parts") if isinstance(ans, dict) and isinstance(ans.get("parts"), list) else []
        blocks = content.get("blocks") if isinstance(content.get("blocks"), list) else []
        rendered = False
        for part in [*parts, *blocks]:
            if not isinstance(part, dict):
                continue
            if part.get("markdown"):
                lines.append(str(part["markdown"]))
                rendered = True
            elif part.get("kind") == "markdown" and part.get("content"):
                lines.append(str(part["content"]))
                rendered = True
            elif part.get("kind") == "widget":
                meta = part.get("meta") if isinstance(part.get("meta"), dict) else {}
                lines.append(f"> [!note] 交互微件：{meta.get('title') or '交互演示'}")
                rendered = True
        if not rendered and content.get("raw_text"):
            lines.append(str(content["raw_text"]))
    return "\n\n".join(lines) + "\n"


@contextmanager
def _prepare_course_sync(
    manager: WorkspaceManager,
    notebook_id: str,
    *,
    overrides: Mapping[str, Any] | None = None,
    preview: bool = False,
) -> Iterator[tuple[WorkspaceStore, Path, str, dict[str, Any], list[PlannedSyncFile]]]:
    """Build deterministic list of files to sync for a course without writing anything."""
    with manager.lease() as store:
        store_root = store.root
        with store.transaction(write=False) as conn:
            nb_row = require_notebook(conn, notebook_id)
            nb_title = str(nb_row["title"])
            binding_row = conn.execute(
                "SELECT b.*, v.name AS vault_name, v.root_path AS vault_root_path, "
                "v.default_sync_subdir AS vault_default_sync_subdir, v.enabled AS vault_enabled "
                "FROM obsidian_course_bindings b "
                "JOIN obsidian_vaults v ON v.id = b.vault_id "
                "WHERE b.notebook_id = ?",
                (notebook_id,),
            ).fetchone()
            ov = overrides or {}
            requested = ov.get("vault_id")
            if preview and requested and (binding_row is None or requested != binding_row["vault_id"]):
                # Use draft defaults without saving a binding or retiring the existing live mount.
                binding_row = conn.execute(
                    "SELECT id AS vault_id, name AS vault_name, root_path AS vault_root_path, "
                    "default_sync_subdir AS vault_default_sync_subdir, enabled AS vault_enabled, "
                    "'' AS sync_target_subdir, 0 AS copy_originals, 'per_item' AS mistake_granularity, "
                    "'{}' AS sync_modules_json FROM obsidian_vaults WHERE id = ?",
                    (requested,),
                ).fetchone()
                if binding_row is None:
                    raise WorkspaceError(404, "vault_not_found", "所选 Obsidian 笔记库不存在。")
            if binding_row is None:
                raise WorkspaceError(404, "obsidian_not_bound", "当前课程尚未绑定 Obsidian 笔记库。")
            if not preview and (
                (requested and requested != binding_row["vault_id"])
                or ("base_updated_at" in ov and ov["base_updated_at"] != binding_row["updated_at"])
            ):
                raise WorkspaceError(409, "obsidian_binding_changed", "课程绑定已变更，请关闭并重新打开同步窗口。")
            if not int(binding_row["vault_enabled"]):
                raise WorkspaceError(409, "obsidian_vault_disabled", "绑定的 Obsidian 笔记库当前已停用。")

            vault_id = str(binding_row["vault_id"])
            vault_name = str(binding_row["vault_name"])
            vault_root = validate_vault_root(str(binding_row["vault_root_path"]))

            custom_subdir = str(
                ov.get("sync_target_subdir")
                if "sync_target_subdir" in ov
                else binding_row["sync_target_subdir"] or ""
            )
            target_subdir = resolve_effective_sync_subdir(
                str(binding_row["vault_default_sync_subdir"]),
                custom_subdir,
                notebook_id,
            )
            ensure_sync_target_available(conn, notebook_id, vault_root, target_subdir)
            copy_originals = bool(
                ov.get("copy_originals")
                if "copy_originals" in ov
                else int(binding_row["copy_originals"])
            )
            mistake_granularity = str(
                ov.get("mistake_granularity")
                if ov.get("mistake_granularity") in {"per_item", "by_topic"}
                else binding_row["mistake_granularity"] or "per_item"
            )
            try:
                saved_modules = json.loads(str(binding_row["sync_modules_json"] or "{}"))
            except ValueError:
                saved_modules = {}
            modules = normalize_sync_modules(
                ov.get("sync_modules") if isinstance(ov.get("sync_modules"), Mapping) else saved_modules
            )

            planned: list[PlannedSyncFile] = []
            now_date = utc_now()[:10]
            summary_links: list[str] = []

            # 1. Study Books (精讲教材)
            if modules["study_books"]:
                books = conn.execute(
                    "SELECT id, title, revision, updated_at FROM forge_books "
                    "WHERE notebook_id = ? ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for b in books:
                    bid = str(b["id"])
                    btitle = str(b["title"])
                    try:
                        book_detail = book_service.get_book_detail(conn, notebook_id, bid)
                        md_content = book_service.render_book_markdown(book_detail)
                    except Exception as exc:
                        logger.warning("Skipping study book %s in Obsidian sync: %s", bid, exc)
                        continue
                    fname = f"{safe_name(btitle, '精讲教材')}--{_id_suffix(bid)}.md"
                    rel = f"{target_subdir}/精讲教材/{fname}"
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "study_book",
                            "course": nb_title,
                            "source_id": bid,
                            "revision": int(b["revision"]),
                            "synced_date": now_date,
                        }
                    )
                    planned.append(
                        PlannedSyncFile(
                            module_kind="study_books",
                            artifact_key=f"study_book:{bid}",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n{md_content.strip()}\n",
                            source_revision=int(b["revision"]),
                        )
                    )
                    summary_links.append(f"- 精讲教材：[[{PurePosixPath(rel).stem}|{btitle}]]")

            # 2. Reports (精选报告)
            if modules["reports"]:
                reports = conn.execute(
                    "SELECT id, title, revision, content_markdown, updated_at FROM forge_assets "
                    "WHERE notebook_id = ? AND kind = 'report' ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for r in reports:
                    rid = str(r["id"])
                    rtitle = str(r["title"])
                    fname = f"{safe_name(rtitle, '精选报告')}--{_id_suffix(rid)}.md"
                    rel = f"{target_subdir}/精选报告/{fname}"
                    embeds_md = []
                    for pdf_name, pdf_path in _find_archived_pdfs(store_root, notebook_id, rid):
                        pdf_rel = f"{target_subdir}/精选报告/附件/{pdf_name}"
                        planned.append(
                            PlannedSyncFile(
                                module_kind="reports",
                                artifact_key=f"report_pdf:{rid}:{pdf_name}",
                                rel_path=pdf_rel,
                                content_kind="bytes",
                                raw_bytes=pdf_path.read_bytes(),
                                source_revision=int(r["revision"]),
                                supports_user_notes=False,
                            )
                        )
                        embeds_md.append(f"![[{pdf_name}]]")
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "report",
                            "course": nb_title,
                            "source_id": rid,
                            "revision": int(r["revision"]),
                            "synced_date": now_date,
                        }
                    )
                    embed_section = ("\n".join(embeds_md) + "\n\n") if embeds_md else ""
                    planned.append(
                        PlannedSyncFile(
                            module_kind="reports",
                            artifact_key=f"report:{rid}",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n{embed_section}{str(r['content_markdown'] or '').strip()}\n",
                            source_revision=int(r["revision"]),
                        )
                    )
                    summary_links.append(f"- 精选报告：[[{PurePosixPath(rel).stem}|{rtitle}]]")

            # 3. Exam Papers (模拟试卷)
            if modules["exam_papers"]:
                exams = conn.execute(
                    "SELECT id, title, revision, difficulty, content_markdown, updated_at FROM forge_assets "
                    "WHERE notebook_id = ? AND kind = 'exam_paper' ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for ex in exams:
                    eid = str(ex["id"])
                    etitle = str(ex["title"])
                    fname = f"{safe_name(etitle, '模拟试卷')}--{_id_suffix(eid)}.md"
                    rel = f"{target_subdir}/模拟试卷/{fname}"
                    embeds_md = []
                    for pdf_name, pdf_path in _find_archived_pdfs(store_root, notebook_id, eid):
                        pdf_rel = f"{target_subdir}/模拟试卷/附件/{pdf_name}"
                        planned.append(
                            PlannedSyncFile(
                                module_kind="exam_papers",
                                artifact_key=f"exam_pdf:{eid}:{pdf_name}",
                                rel_path=pdf_rel,
                                content_kind="bytes",
                                raw_bytes=pdf_path.read_bytes(),
                                source_revision=int(ex["revision"]),
                                supports_user_notes=False,
                            )
                        )
                        embeds_md.append(f"![[{pdf_name}]]")
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "exam_paper",
                            "course": nb_title,
                            "source_id": eid,
                            "difficulty": str(ex["difficulty"] or "default"),
                            "revision": int(ex["revision"]),
                            "synced_date": now_date,
                        }
                    )
                    embed_block = ("## 试卷 PDF 附件\n\n" + "\n".join(embeds_md) + "\n\n") if embeds_md else ""
                    planned.append(
                        PlannedSyncFile(
                            module_kind="exam_papers",
                            artifact_key=f"exam_paper:{eid}",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n# {etitle}\n\n{embed_block}{str(ex['content_markdown'] or '').strip()}\n",
                            source_revision=int(ex["revision"]),
                        )
                    )
                    summary_links.append(f"- 模拟试卷：[[{PurePosixPath(rel).stem}|{etitle}]]")

            # 4. Mistakes & Good Questions (错题本与好题 + .base 视图)
            if modules["mistakes"]:
                mistakes = conn.execute(
                    "SELECT id, question_type, stem, options_json, answer_json, explanation, "
                    "knowledge_point, source_citation, difficulty, retry_correct_count, wrong_count, "
                    "user_note, tags_json, reasons_json, hint, saved_as_good, updated_at "
                    "FROM forge_mistakes WHERE notebook_id = ? AND is_removed = 0 "
                    "ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                mistakes_dir = f"{target_subdir}/错题本"
                if mistakes:
                    # Auto-generate Obsidian Bases (.base) view
                    planned.append(
                        PlannedSyncFile(
                            module_kind="mistakes",
                            artifact_key="mistakes_base_view",
                            rel_path=f"{mistakes_dir}/错题库视图.base",
                            content_kind="text",
                            text_body=_build_mistakes_base_yaml(nb_title, mistakes_dir),
                            supports_user_notes=False,
                        )
                    )
                    summary_links.append(f"- 错题库数据库视图：[[错题库视图.base]]（共 {len(mistakes)} 题）")

                if mistake_granularity == "by_topic":
                    grouped: dict[str, list[dict[str, Any]]] = {}
                    for m in mistakes:
                        kp = str(m["knowledge_point"] or "").strip() or "综合错题"
                        grouped.setdefault(kp, []).append(dict(m))
                    for topic, rows_list in grouped.items():
                        tname = f"{safe_name(topic, '综合错题')}.md"
                        rel = f"{mistakes_dir}/{tname}"
                        fm = _build_frontmatter(
                            {
                                "examnotebook_managed": True,
                                "type": "mistake_group",
                                "course": nb_title,
                                "knowledge_point": topic,
                                "count": len(rows_list),
                                "synced_date": now_date,
                            }
                        )
                        sections = [f"# {topic} · 错题合集"]
                        for idx, m in enumerate(rows_list, start=1):
                            ans_text = _format_answer_text(str(m["answer_json"] or ""))
                            try:
                                opts = json.loads(str(m["options_json"] or "[]"))
                            except ValueError:
                                opts = []
                            try:
                                reasons = json.loads(str(m["reasons_json"] or "[]"))
                            except ValueError:
                                reasons = []
                            part_lines = [
                                f"## 第 {idx} 题（错 {m['wrong_count']} 次 / 重做对 {m['retry_correct_count']} 次）",
                                str(m["stem"] or "").strip(),
                            ]
                            if isinstance(opts, list) and opts:
                                part_lines.append("\n".join(f"- {o}" for o in opts))
                            if reasons:
                                part_lines.append(f"**错因**：{'、'.join(str(x) for x in reasons)}")
                            part_lines.append(
                                f"> [!tip]- 参考答案与解析\n"
                                f"> **答案**：{ans_text}\n"
                                f">\n"
                                f"> {str(m['explanation'] or '').replace(chr(10), chr(10) + '> ')}"
                            )
                            if str(m["user_note"] or "").strip():
                                part_lines.append(f"> [!note] 原工作台笔记\n> {m['user_note']}")
                            sections.append("\n\n".join(part_lines))
                        planned.append(
                            PlannedSyncFile(
                                module_kind="mistakes",
                                artifact_key=f"mistake_topic:{topic}",
                                rel_path=rel,
                                content_kind="markdown",
                                text_body=f"{fm}\n\n" + "\n\n---\n\n".join(sections) + "\n",
                            )
                        )
                else:
                    for m in mistakes:
                        mid = str(m["id"])
                        stem = str(m["stem"] or "").strip()
                        stem_short = re.sub(r"\s+", " ", stem)[:28] or "错题"
                        fname = f"{safe_name(stem_short, '错题')}--{_id_suffix(mid)}.md"
                        rel = f"{mistakes_dir}/{fname}"
                        try:
                            opts = json.loads(str(m["options_json"] or "[]"))
                        except ValueError:
                            opts = []
                        try:
                            reasons = [str(x) for x in json.loads(str(m["reasons_json"] or "[]")) if str(x).strip()]
                        except ValueError:
                            reasons = []
                        try:
                            tags_raw = [str(x) for x in json.loads(str(m["tags_json"] or "[]")) if str(x).strip()]
                        except ValueError:
                            tags_raw = []
                        ofm_tags = [f"错因/{r}" for r in reasons] + tags_raw
                        kp = str(m["knowledge_point"] or "").strip() or "未分类"
                        ans_text = _format_answer_text(str(m["answer_json"] or ""))
                        fm = _build_frontmatter(
                            {
                                "examnotebook_managed": True,
                                "type": "mistake",
                                "course": nb_title,
                                "source_id": mid,
                                "knowledge_point": kp,
                                "error_reasons": reasons,
                                "wrong_count": int(m["wrong_count"]),
                                "retry_correct_count": int(m["retry_correct_count"]),
                                "saved_as_good": bool(int(m["saved_as_good"])),
                                "difficulty": str(m["difficulty"] or "default"),
                                "tags": ofm_tags,
                                "synced_date": now_date,
                            }
                        )
                        body_lines = [f"# {stem_short}", "", stem]
                        if isinstance(opts, list) and opts:
                            body_lines.extend(["", "\n".join(f"- {o}" for o in opts)])
                        if str(m["hint"] or "").strip():
                            body_lines.extend(["", f"> [!abstract]- 思路提示\n> {m['hint']}"])
                        expl_quoted = str(m["explanation"] or "").replace("\n", "\n> ")
                        body_lines.extend(
                            [
                                "",
                                f"> [!tip]- 参考答案与解析\n> **参考答案**：{ans_text}\n>\n> {expl_quoted}",
                            ]
                        )
                        if str(m["user_note"] or "").strip():
                            body_lines.extend(["", f"> [!note] 工作台复盘笔记\n> {m['user_note']}"])
                        planned.append(
                            PlannedSyncFile(
                                module_kind="mistakes",
                                artifact_key=f"mistake:{mid}",
                                rel_path=rel,
                                content_kind="markdown",
                                text_body=f"{fm}\n\n" + "\n".join(body_lines).strip() + "\n",
                            )
                        )

            # 5. Mindmaps (思维导图 -> .canvas + .md)
            if modules["mindmaps"]:
                mindmaps = conn.execute(
                    "SELECT id, title, revision, content_markdown FROM forge_assets "
                    "WHERE notebook_id = ? AND kind = 'mindmap' ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for mm in mindmaps:
                    mmid = str(mm["id"])
                    mtitle = str(mm["title"])
                    base_name = f"{safe_name(mtitle, '思维导图')}--{_id_suffix(mmid)}"
                    canvas_rel = f"{target_subdir}/思维导图/{base_name}.canvas"
                    md_rel = f"{target_subdir}/思维导图/{base_name}.md"
                    planned.append(
                        PlannedSyncFile(
                            module_kind="mindmaps",
                            artifact_key=f"mindmap_canvas:{mmid}",
                            rel_path=canvas_rel,
                            content_kind="text",
                            text_body=_parse_mindmap_to_canvas(mtitle, str(mm["content_markdown"] or "")),
                            source_revision=int(mm["revision"]),
                            supports_user_notes=False,
                        )
                    )
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "mindmap",
                            "course": nb_title,
                            "source_id": mmid,
                            "revision": int(mm["revision"]),
                            "synced_date": now_date,
                        }
                    )
                    planned.append(
                        PlannedSyncFile(
                            module_kind="mindmaps",
                            artifact_key=f"mindmap_md:{mmid}",
                            rel_path=md_rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n# {mtitle}\n\n![[{base_name}.canvas]]\n\n{str(mm['content_markdown'] or '').strip()}\n",
                            source_revision=int(mm["revision"]),
                        )
                    )
                    summary_links.append(f"- 思维导图：[[{base_name}.canvas|{mtitle}]]")

            # 6. Concept Graph (概念先修图谱 -> .canvas + .md)
            if modules["concept_graph"]:
                cg_nodes = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, title, node_type, summary, chapter_label, priority_tier, status "
                        "FROM course_concept_nodes WHERE notebook_id = ? ORDER BY chapter_order, sort_order",
                        (notebook_id,),
                    ).fetchall()
                ]
                cg_edges = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT from_node_id, to_node_id, relation, note "
                        "FROM course_concept_edges WHERE notebook_id = ?",
                        (notebook_id,),
                    ).fetchall()
                ]
                if cg_nodes:
                    cg_canvas_rel = f"{target_subdir}/概念图谱/{safe_name(nb_title, '课程')}-概念先修图谱.canvas"
                    cg_md_rel = f"{target_subdir}/概念图谱/{safe_name(nb_title, '课程')}-概念清单.md"
                    planned.append(
                        PlannedSyncFile(
                            module_kind="concept_graph",
                            artifact_key="concept_graph_canvas",
                            rel_path=cg_canvas_rel,
                            content_kind="text",
                            text_body=_build_concept_graph_canvas(cg_nodes, cg_edges),
                            supports_user_notes=False,
                        )
                    )
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "concept_graph",
                            "course": nb_title,
                            "node_count": len(cg_nodes),
                            "edge_count": len(cg_edges),
                            "synced_date": now_date,
                        }
                    )
                    cg_lines = [
                        f"# {nb_title} · 概念先修图谱",
                        "",
                        f"![[{PurePosixPath(cg_canvas_rel).name}]]",
                        "",
                        "| 概念 | 章节 | 类型 | 状态 | 概要 |",
                        "| --- | --- | --- | --- | --- |",
                    ]
                    for n in cg_nodes:
                        summ = str(n.get("summary") or "").replace("\n", " ").replace("|", "\\|")[:100]
                        cg_lines.append(
                            f"| {n['title']} | {n.get('chapter_label') or '-'} | {n['node_type']} | {n['status']} | {summ} |"
                        )
                    planned.append(
                        PlannedSyncFile(
                            module_kind="concept_graph",
                            artifact_key="concept_graph_md",
                            rel_path=cg_md_rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n" + "\n".join(cg_lines) + "\n",
                        )
                    )
                    summary_links.append(f"- 概念先修图谱：[[{PurePosixPath(cg_canvas_rel).name}]]（{len(cg_nodes)} 个概念）")

            # 7. Notes (课程笔记 + 独立图片附件)
            if modules["notes"]:
                notes_rows = conn.execute(
                    "SELECT id, title, markdown, updated_at FROM notes "
                    "WHERE notebook_id = ? ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for nr in notes_rows:
                    nid = str(nr["id"])
                    ntitle = str(nr["title"] or "未命名笔记")
                    md_body = str(nr["markdown"] or "")
                    assets = conn.execute(
                        "SELECT id, filename, mime, content_blob FROM note_assets "
                        "WHERE notebook_id = ? AND note_id = ?",
                        (notebook_id, nid),
                    ).fetchall()
                    asset_name_map: dict[str, str] = {}
                    for a in assets:
                        aid = str(a["id"])
                        ext = Path(str(a["filename"] or "")).suffix.lower() or ".png"
                        aname = f"note-{_id_suffix(aid)}{ext}"
                        asset_name_map[aid] = aname
                        planned.append(
                            PlannedSyncFile(
                                module_kind="notes",
                                artifact_key=f"note_asset:{aid}",
                                rel_path=f"{target_subdir}/课程笔记/附件/{aname}",
                                content_kind="bytes",
                                raw_bytes=bytes(a["content_blob"]),
                                supports_user_notes=False,
                            )
                        )
                    if asset_name_map:
                        md_body = _NOTE_ASSET_URL_RE.sub(
                            lambda m: f"附件/{asset_name_map[m.group(1)]}"
                            if m.group(1) in asset_name_map
                            else m.group(0),
                            md_body,
                        )
                    fname = f"{safe_name(ntitle, '笔记')}--{_id_suffix(nid)}.md"
                    rel = f"{target_subdir}/课程笔记/{fname}"
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "note",
                            "course": nb_title,
                            "source_id": nid,
                            "synced_date": now_date,
                        }
                    )
                    planned.append(
                        PlannedSyncFile(
                            module_kind="notes",
                            artifact_key=f"note:{nid}",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n# {ntitle}\n\n{md_body.strip()}\n",
                        )
                    )
                    summary_links.append(f"- 课程笔记：[[{PurePosixPath(rel).stem}|{ntitle}]]")

            # 8. FSRS Flashcards (闪卡集 · 兼容 Spaced Repetition)
            if modules["flashcards"]:
                cards = conn.execute(
                    "SELECT id, card_type, front, back, tags_json, difficulty, reps "
                    "FROM forge_flashcards WHERE notebook_id = ? ORDER BY created_at ASC",
                    (notebook_id,),
                ).fetchall()
                if cards:
                    rel = f"{target_subdir}/闪卡/{safe_name(nb_title, '课程')}-FSRS闪卡集.md"
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "flashcards",
                            "course": nb_title,
                            "card_count": len(cards),
                            "tags": ["flashcards", f"flashcards/{safe_name(nb_title, 'course')}"],
                            "synced_date": now_date,
                        }
                    )
                    card_blocks = [f"# {nb_title} · FSRS 闪卡集", ""]
                    for c in cards:
                        front = str(c["front"] or "").strip()
                        back = str(c["back"] or "").strip()
                        if "\n" in front or "\n" in back:
                            card_blocks.append(f"{front}\n?\n{back}\n")
                        else:
                            card_blocks.append(f"{front} :: {back}\n")
                    planned.append(
                        PlannedSyncFile(
                            module_kind="flashcards",
                            artifact_key="flashcards_deck",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n" + "\n".join(card_blocks).strip() + "\n",
                        )
                    )
                    summary_links.append(f"- FSRS 闪卡集：[[{PurePosixPath(rel).stem}]]（{len(cards)} 张）")

            # 9. Interactive Quizzes (optional)
            if modules["quizzes"]:
                quizzes = conn.execute(
                    "SELECT id, title, mode, status, score, total_count, correct_count, questions_json, answers_json "
                    "FROM forge_quiz_sessions WHERE notebook_id = ? ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for qz in quizzes:
                    qid = str(qz["id"])
                    qtitle = str(qz["title"] or "交互测验")
                    rel = f"{target_subdir}/交互测验/{safe_name(qtitle, '测验')}--{_id_suffix(qid)}.md"
                    try:
                        questions = json.loads(str(qz["questions_json"] or "[]"))
                    except ValueError:
                        questions = []
                    pending_mock = qz["mode"] == "mock" and qz["status"] != "completed"
                    try:
                        answers = json.loads(qz["answers_json"] or "{}")
                    except ValueError:
                        answers = {}
                    if not isinstance(answers, dict):
                        answers = {}
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "quiz_session",
                            "course": nb_title,
                            "source_id": qid,
                            "mode": str(qz["mode"]),
                            "total_count": int(qz["total_count"]),
                            **({} if pending_mock else {"correct_count": int(qz["correct_count"])}),
                            "synced_date": now_date,
                        }
                    )
                    result = "待交卷" if pending_mock else f"正确：{qz['correct_count']}/{qz['total_count']}"
                    qlines = [f"# {qtitle}", f"- 模式：{qz['mode']} · {result}"]
                    for qi, item in enumerate(questions, start=1):
                        if not isinstance(item, dict):
                            continue
                        stem = str(item.get("stem") or "").strip()
                        if pending_mock or (item.get("type") == "short_answer" and str(item.get("index")) not in answers):
                            qlines.append(f"\n## 第 {qi} 题\n\n{stem}")
                            continue
                        ans = item.get("answer")
                        expl = str(item.get("explanation") or "").replace("\n", "\n> ")
                        qlines.append(
                            f"\n## 第 {qi} 题\n\n{stem}\n\n"
                            f"> [!tip]- 参考答案与解析\n> **答案**：{ans}\n>\n> {expl}"
                        )
                    planned.append(
                        PlannedSyncFile(
                            module_kind="quizzes",
                            artifact_key=f"quiz:{qid}",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n" + "\n".join(qlines).strip() + "\n",
                        )
                    )

            # 10. Conversations (optional)
            if modules["conversations"]:
                convs = conn.execute(
                    "SELECT id, title FROM conversations WHERE notebook_id = ? ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for cv in convs:
                    cid = str(cv["id"])
                    ctitle = str(cv["title"] or "对话")
                    rel = f"{target_subdir}/精选对话/{safe_name(ctitle, '对话')}--{_id_suffix(cid)}.md"
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "conversation",
                            "course": nb_title,
                            "source_id": cid,
                            "synced_date": now_date,
                        }
                    )
                    conv_md = _render_conversation_markdown(conn, dict(cv))
                    planned.append(
                        PlannedSyncFile(
                            module_kind="conversations",
                            artifact_key=f"conversation:{cid}",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n{conv_md.strip()}\n",
                        )
                    )

            # 11. Learning Profile L3 (optional)
            if modules["learning_profile"]:
                prof = conn.execute(
                    "SELECT summary_markdown FROM course_profile_summaries WHERE notebook_id = ?",
                    (notebook_id,),
                ).fetchone()
                facts = conn.execute(
                    "SELECT topic, fact_text, fact_kind, status FROM course_memory_facts "
                    "WHERE notebook_id = ? AND status != 'resolved' ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                if prof is not None or facts:
                    rel = f"{target_subdir}/学情复盘.md"
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "learning_profile",
                            "course": nb_title,
                            "synced_date": now_date,
                        }
                    )
                    plines = [f"# {nb_title} · 学情复盘"]
                    if prof and str(prof["summary_markdown"] or "").strip():
                        plines.extend(["", str(prof["summary_markdown"]).strip()])
                    if facts:
                        plines.extend(["", "## 当前薄弱点与易混迷思"])
                        for f in facts:
                            plines.append(f"- **[{f['topic']}]**（{f['fact_kind']}）：{f['fact_text']}")
                    planned.append(
                        PlannedSyncFile(
                            module_kind="learning_profile",
                            artifact_key="learning_profile_l3",
                            rel_path=rel,
                            content_kind="markdown",
                            text_body=f"{fm}\n\n" + "\n".join(plines).strip() + "\n",
                        )
                    )

            # 12. Interactive HTML (optional)
            if modules["interactive_html"]:
                htmls = conn.execute(
                    "SELECT id, title, page_type, current_revision, current_html FROM forge_html_artifacts "
                    "WHERE notebook_id = ? ORDER BY updated_at DESC",
                    (notebook_id,),
                ).fetchall()
                for ha in htmls:
                    hid = str(ha["id"])
                    htitle = str(ha["title"] or "交互网页")
                    base_name = f"{safe_name(htitle, '交互网页')}--{_id_suffix(hid)}"
                    html_rel = f"{target_subdir}/交互网页/{base_name}.html"
                    md_rel = f"{target_subdir}/交互网页/{base_name}.md"
                    planned.append(
                        PlannedSyncFile(
                            module_kind="interactive_html",
                            artifact_key=f"html_file:{hid}",
                            rel_path=html_rel,
                            content_kind="text",
                            text_body=str(ha["current_html"] or ""),
                            source_revision=int(ha["current_revision"]),
                            supports_user_notes=False,
                        )
                    )
                    fm = _build_frontmatter(
                        {
                            "examnotebook_managed": True,
                            "type": "interactive_html",
                            "course": nb_title,
                            "source_id": hid,
                            "page_type": str(ha["page_type"]),
                            "synced_date": now_date,
                        }
                    )
                    planned.append(
                        PlannedSyncFile(
                            module_kind="interactive_html",
                            artifact_key=f"html_card:{hid}",
                            rel_path=md_rel,
                            content_kind="markdown",
                            text_body=(
                                f"{fm}\n\n# {htitle}\n\n"
                                f"- 类型：{ha['page_type']} · 版本：v{ha['current_revision']}\n"
                                f"- 离线交互网页附件：[[{base_name}.html|打开交互演示]]\n"
                            ),
                            source_revision=int(ha["current_revision"]),
                        )
                    )

            # 13. Originals Manifest (links-only by default; copies originals only when copy_originals=True)
            live_source_ids = {
                str(r["source_id"])
                for r in conn.execute(
                    "SELECT source_id FROM obsidian_live_links WHERE notebook_id = ?",
                    (notebook_id,),
                ).fetchall()
            }
            sources_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, filename, storage_key, kind, size FROM sources "
                    "WHERE notebook_id = ? ORDER BY filename ASC",
                    (notebook_id,),
                ).fetchall()
                if str(r["id"]) not in live_source_ids
            ]
            if sources_rows:
                manifest_lines = [
                    f"# {nb_title} · 课程来源原件清单",
                    "",
                    "> 默认仅保留课程原件清单链接、不复制大文件进笔记库；如需整包归档可在同步选项中开启「一并复制原件」。",
                    "",
                ]
                for s in sources_rows:
                    sid = str(s["id"])
                    fname = str(s["filename"])
                    size_kb = max(1, int(s["size"]) // 1024)
                    if copy_originals:
                        try:
                            src_path = _resolve_storage_path(store, str(s["storage_key"]))
                            if src_path.is_file():
                                safe_orig = f"{safe_name(Path(fname).stem, '原件')}--{_id_suffix(sid)}{Path(fname).suffix}"
                                orig_rel = f"{target_subdir}/附件/原件/{safe_orig}"
                                planned.append(
                                    PlannedSyncFile(
                                        module_kind="originals",
                                        artifact_key=f"original:{sid}",
                                        rel_path=orig_rel,
                                        content_kind="bytes",
                                        raw_bytes=src_path.read_bytes(),
                                        supports_user_notes=False,
                                    )
                                )
                                manifest_lines.append(f"- ![[{safe_orig}]]（{fname} · {size_kb} KB）")
                                continue
                        except Exception as exc:
                            logger.warning("Failed to copy original %s: %s", sid, exc)
                    manifest_lines.append(f"- `{fname}`（{s['kind']} · {size_kb} KB · 保留在 ExamNotebook 工作区）")
                fm = _build_frontmatter(
                    {
                        "examnotebook_managed": True,
                        "type": "originals_manifest",
                        "course": nb_title,
                        "copy_originals": copy_originals,
                        "synced_date": now_date,
                    }
                )
                planned.append(
                    PlannedSyncFile(
                        module_kind="originals",
                        artifact_key="originals_manifest",
                        rel_path=f"{target_subdir}/来源原件清单.md",
                        content_kind="markdown",
                        text_body=f"{fm}\n\n" + "\n".join(manifest_lines).strip() + "\n",
                    )
                )

            # 14. Course Overview MOC (_课程总览.md)
            moc_fm = _build_frontmatter(
                {
                    "examnotebook_managed": True,
                    "type": "course_overview",
                    "course": nb_title,
                    "notebook_id": notebook_id,
                    "synced_date": now_date,
                }
            )
            moc_lines = [
                f"# {nb_title} · ExamNotebook 知识沉淀总览",
                "",
                f"> 本目录由 ExamNotebook 增量沉淀至 Obsidian 笔记库「{vault_name}」。文件底部的手写批注保护区在后续更新中将完整保留。",
                "",
                "## 已沉淀内容导航",
                "",
                *(summary_links or ["- 当前课程暂无可沉淀内容，生成教材、试卷、导图或错题后即可一键同步。"]),
            ]
            if sources_rows:
                moc_lines.append("- 课程原件清单：[[来源原件清单]]")
            planned.append(
                PlannedSyncFile(
                    module_kind="overview",
                    artifact_key="course_overview_moc",
                    rel_path=f"{target_subdir}/_课程总览.md",
                    content_kind="markdown",
                    text_body=f"{moc_fm}\n\n" + "\n".join(moc_lines).strip() + "\n",
                )
            )

        for pf in planned:
            pf.compute_hash()

        meta = {
            "vault_id": vault_id,
            "vault_name": vault_name,
            "target_subdir": target_subdir,
            "copy_originals": copy_originals,
            "mistake_granularity": mistake_granularity,
            "sync_modules": modules,
        }
        yield store, vault_root, vault_id, meta, planned


@dataclass(slots=True)
class EvaluatedSyncFile:
    planned: PlannedSyncFile
    status: Literal["create", "update", "unchanged", "conflict_unmanaged"]
    final_text: str = ""
    expected_digest: str | None = None
    has_user_notes: bool = False


def _evaluate_sync_file(
    vault_root: Path, pf: PlannedSyncFile, previous: sqlite3.Row | None
) -> EvaluatedSyncFile:
    target = resolve_vault_path(vault_root, pf.rel_path, for_write=True)
    has_protected_notes = pf.content_kind == "markdown" and pf.supports_user_notes
    if not target.exists():
        text = _merge_protected_notes(pf.text_body, f"\n{DEFAULT_USER_NOTES_HINT}\n") if has_protected_notes else pf.text_body
        return EvaluatedSyncFile(pf, "create", final_text=text)
    conflict = EvaluatedSyncFile(pf, "conflict_unmanaged")
    if previous is None or previous["rel_path"] != pf.rel_path or not target.is_file():
        return conflict

    notes = ""
    newline = "\n"
    try:
        if has_protected_notes:
            with target.open("rb") as handle:
                content = handle.read(_MAX_SYNC_MARKDOWN_BYTES + 1)
            if len(content) > _MAX_SYNC_MARKDOWN_BYTES:
                return conflict
            parts = _split_protected_notes(content.decode("utf-8"))
            if parts is None:
                return conflict
            managed_body, notes, newline = parts
            managed_digest = hashlib.sha256(managed_body.replace("\r\n", "\n").encode("utf-8")).hexdigest()
            legacy_digest = hashlib.sha256(managed_body.encode("utf-8")).hexdigest()
            disk_digest = hashlib.sha256(content).hexdigest()
        else:
            disk_digest = managed_digest = legacy_digest = vault_file_digest(target)
    except (OSError, UnicodeDecodeError):
        return conflict
    if previous["managed_hash"] not in {managed_digest, legacy_digest}:
        return conflict

    text = _merge_protected_notes(pf.text_body, notes, newline) if has_protected_notes else pf.text_body
    return EvaluatedSyncFile(
        pf, "unchanged" if managed_digest == pf.managed_hash else "update",
        final_text=text, expected_digest=disk_digest,
        has_user_notes=bool(notes.replace(DEFAULT_USER_NOTES_HINT, "").strip()),
    )


def _evaluate_plan_items(
    store: WorkspaceStore, notebook_id: str, vault_id: str, vault_root: Path, planned: list[PlannedSyncFile],
) -> list[EvaluatedSyncFile]:
    with store.transaction(write=False) as conn:
        records = {
            row["artifact_key"]: row for row in conn.execute(
                "SELECT artifact_key, rel_path, managed_hash FROM obsidian_sync_records "
                "WHERE notebook_id = ? AND vault_id = ?", (notebook_id, vault_id),
            )
        }
    return [_evaluate_sync_file(vault_root, pf, records.get(pf.artifact_key)) for pf in planned]


def _sync_result(meta: dict[str, Any], entries: list[EvaluatedSyncFile]) -> dict[str, Any]:
    counts = {"create": 0, "update": 0, "unchanged": 0, "conflict_unmanaged": 0}
    items = []
    for entry in entries:
        counts[entry.status] += 1
        items.append({
            "module_kind": entry.planned.module_kind,
            "artifact_key": entry.planned.artifact_key,
            "rel_path": entry.planned.rel_path,
            "status": entry.status,
            "preserves_user_notes": entry.has_user_notes,
        })
    return {
        **meta, "counts": counts, "items": items, "total_items": len(items),
        "preserved_user_notes_count": sum(entry.has_user_notes for entry in entries),
    }


def preview_course_obsidian_sync(
    manager: WorkspaceManager, notebook_id: str, *, overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Report planned file operations without modifying the Vault or its sync records."""
    with _prepare_course_sync(manager, notebook_id, overrides=overrides, preview=True) as plan:
        store, vault_root, vault_id, meta, planned = plan
        entries = _evaluate_plan_items(store, notebook_id, vault_id, vault_root, planned)
    return _sync_result(meta, entries)


def execute_course_obsidian_sync(
    manager: WorkspaceManager, notebook_id: str, *, overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize sync runs and publish only newly created or verified owned files."""
    with _SYNC_WRITE_LOCK, _prepare_course_sync(manager, notebook_id, overrides=overrides) as plan:
        store, vault_root, vault_id, meta, planned = plan
        entries = _evaluate_plan_items(store, notebook_id, vault_id, vault_root, planned)
        now = utc_now()
        for entry in entries:
            if entry.status not in {"create", "update"}:
                continue
            pf = entry.planned
            try:
                if pf.content_kind == "bytes":
                    write_vault_bytes_atomic(vault_root, pf.rel_path, pf.raw_bytes, expected_digest=entry.expected_digest)
                else:
                    write_vault_text_atomic(vault_root, pf.rel_path, entry.final_text, expected_digest=entry.expected_digest)
            except (FileExistsError, FileNotFoundError, IsADirectoryError):
                entry.status = "conflict_unmanaged"
                entry.has_user_notes = False
                continue
            # Persist each successful publication so a later failure does not lose ownership of earlier files.
            with store.transaction(write=True) as conn:
                conn.execute(
                    "INSERT INTO obsidian_sync_records "
                    "(id, notebook_id, vault_id, module_kind, artifact_key, rel_path, "
                    "managed_hash, source_revision, synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(notebook_id, vault_id, artifact_key) DO UPDATE SET "
                    "rel_path = excluded.rel_path, managed_hash = excluded.managed_hash, "
                    "source_revision = excluded.source_revision, synced_at = excluded.synced_at",
                    (str(uuid.uuid4()), notebook_id, vault_id, pf.module_kind, pf.artifact_key,
                     pf.rel_path, pf.managed_hash, pf.source_revision, now),
                )
        with store.transaction(write=True) as conn:
            conn.execute(
                "UPDATE obsidian_course_bindings SET last_sync_at = ?, updated_at = ? "
                "WHERE notebook_id = ? AND vault_id = ?", (now, now, notebook_id, vault_id),
            )
    return {**_sync_result(meta, entries), "synced_at": now}


def schedule_obsidian_auto_sync_if_enabled(
    manager: WorkspaceManager,
    notebook_id: str,
    *,
    delay_seconds: float = 1.5,
) -> bool:
    """Schedule a debounced background incremental sync ONLY if course opted into auto_sync."""
    try:
        with manager.lease() as store:
            with store.transaction(write=False) as conn:
                row = conn.execute(
                    "SELECT b.auto_sync, v.enabled FROM obsidian_course_bindings b "
                    "JOIN obsidian_vaults v ON v.id = b.vault_id "
                    "WHERE b.notebook_id = ?",
                    (notebook_id,),
                ).fetchone()
    except Exception:
        return False
    if row is None or not int(row["auto_sync"]) or not int(row["enabled"]):
        return False

    def _run() -> None:
        try:
            execute_course_obsidian_sync(manager, notebook_id)
        except Exception as exc:
            logger.warning("Obsidian background auto-sync failed for %s: %s", notebook_id, exc)
        finally:
            with _AUTO_SYNC_LOCK:
                _AUTO_SYNC_TIMERS.pop(notebook_id, None)

    with _AUTO_SYNC_LOCK:
        prev = _AUTO_SYNC_TIMERS.pop(notebook_id, None)
        if prev is not None:
            prev.cancel()
        timer = threading.Timer(delay_seconds, _run)
        timer.daemon = True
        _AUTO_SYNC_TIMERS[notebook_id] = timer
        timer.start()
    return True
