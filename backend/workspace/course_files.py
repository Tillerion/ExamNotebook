"""Materialize readable course files from a consistent workspace snapshot."""

from datetime import datetime, timezone
import json
from hashlib import blake2b
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote
from uuid import UUID, uuid4

from .common import WorkspaceError


def safe_name(value: str, fallback: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", value).strip(" .")[:54].rstrip(" .")
    if not cleaned or re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", cleaned):
        return fallback
    return cleaned


def _id_suffix(value: str) -> str:
    return blake2b(value.encode("utf-8"), digest_size=8).hexdigest()


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _export_conversation(conn, conversation, directory: Path) -> None:
    title = conversation["title"]
    folder = directory / f'{safe_name(title, "会话")}--{_id_suffix(conversation["id"])}'
    transcript = [f"# {title}"]
    structured = []
    messages = conn.execute(
        "SELECT id, role, content_json FROM messages WHERE conversation_id = ? ORDER BY position",
        (conversation["id"],),
    )
    for message in messages:
        content = json.loads(message["content_json"])
        transcript.append("## 我" if message["role"] == "user" else "## AI")
        if content.get("text"):
            transcript.append(content["text"])
        if content.get("exam_context"):
            transcript.extend(["### 随提问附带的试题", content["exam_context"]])
        rendered_part = False
        for part in content.get("parts", []) + content.get("blocks", []):
            if not isinstance(part, dict):
                continue
            if part.get("markdown"):
                transcript.append(str(part["markdown"]))
                rendered_part = True
            elif part.get("kind") == "markdown" and part.get("content"):
                transcript.append(str(part["content"]))
                rendered_part = True
            elif part.get("kind") == "spec" and isinstance(part.get("spec"), dict):
                title_hint = ""
                elements = part["spec"].get("elements")
                if isinstance(elements, dict):
                    for el in elements.values():
                        if isinstance(el, dict) and isinstance(el.get("props"), dict):
                            t = el["props"].get("title")
                            if isinstance(t, str) and t.strip():
                                title_hint = t.strip()
                                break
                transcript.append(f"> [交互学习卡片{('：' + title_hint) if title_hint else ''}]")
                rendered_part = True
            elif part.get("kind") == "widget":
                meta = part.get("meta") if isinstance(part.get("meta"), dict) else {}
                wtitle = str(meta.get("title") or "交互实验室")
                transcript.append(f"> 🧪 [交互微件：{wtitle}]")
                rendered_part = True
        if not rendered_part and content.get("raw_text"):
            transcript.append(str(content["raw_text"]))
        attachments = []
        for image in conn.execute(
            "SELECT position, mime, content FROM conversation_question_images WHERE message_id = ? ORDER BY position",
            (message["id"],),
        ):
            extension = "jpg" if image["mime"] == "image/jpeg" else "png"
            name = f'{_id_suffix(message["id"])}-{image["position"]}.{extension}'
            file = folder / "题目截图" / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(image["content"])
            relative = f"题目截图/{name}"
            attachments.append(relative)
            transcript.append(f"![题目截图]({quote(relative)})")
        for att in conn.execute(
            "SELECT id, kind, filename, mime, content_blob FROM chat_attachments WHERE message_id = ? ORDER BY created_at",
            (message["id"],),
        ):
            if att["kind"] == "image" and att["content_blob"]:
                ext = Path(str(att["filename"] or "")).suffix.lower() or (".jpg" if "jpeg" in str(att["mime"] or "") else ".png")
                name = f'{_id_suffix(att["id"])}{ext}'
                file = folder / "附件" / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(bytes(att["content_blob"]))
                relative = f"附件/{name}"
                attachments.append(relative)
                transcript.append(f"![{att['filename'] or '图片'}]({quote(relative)})")
        structured.append({"role": message["role"], "content": content, "attachments": attachments})
    _write(folder / "会话.md", "\n\n".join(transcript) + "\n")
    _write(folder / "会话.json", json.dumps(structured, ensure_ascii=False, indent=2))


def _export_course(conn, notebook, bundle: Path) -> None:
    notebook_id = notebook["id"]
    title = notebook["title"]
    directory = bundle / f'{safe_name(title, "课程")}--{_id_suffix(notebook_id)}'
    links = [f"# {title}", "## 来源原件"]
    for source in conn.execute("SELECT filename, storage_key FROM sources WHERE notebook_id = ? ORDER BY filename", (notebook_id,)):
        key = source["storage_key"].replace("\\", "/")
        label = source["filename"].replace("[", r"\[").replace("]", r"\]")
        links.append(f'- [{label}](../../../originals/{quote(key)})')
    links.extend(["", "> 课程文件为导出时的副本，完整状态和引用保存在工作区数据库。"])
    _write(directory / "课程.md", "\n".join(links) + "\n")
    for note in conn.execute("SELECT id, title, markdown FROM notes WHERE notebook_id = ?", (notebook_id,)):
        name = f'{safe_name(note["title"], "笔记")}--{_id_suffix(note["id"])}.md'
        _write(directory / "笔记" / name, note["markdown"])
    for conversation in conn.execute("SELECT id, title FROM conversations WHERE notebook_id = ?", (notebook_id,)):
        _export_conversation(conn, conversation, directory / "对话")
    forge = directory / "Forge"
    kinds = {"exam_paper": "试卷", "report": "报告", "mindmap": "思维导图"}
    for asset in conn.execute("SELECT id, title, kind, revision, content_markdown FROM forge_assets WHERE notebook_id = ?", (notebook_id,)):
        name = f'{safe_name(asset["title"], "成果")}--{_id_suffix(asset["id"])}-v{asset["revision"]}.md'
        _write(forge / kinds[asset["kind"]] / name, asset["content_markdown"])
    tables = {
        "forge_quiz_sessions": "交互测验", "forge_quiz_attempts": "测验记录",
        "forge_mistakes": "错题本", "forge_flashcards": "闪卡",
        "forge_flashcard_reviews": "闪卡复习记录", "forge_bookmarks": "收藏",
    }
    for table, label in tables.items():
        rows = conn.execute(f"SELECT * FROM {table} WHERE notebook_id = ?", (notebook_id,))
        items = [
            {key.removesuffix("_json"): json.loads(value) if key.endswith("_json") and value is not None else value
             for key, value in dict(row).items()}
            for row in rows
        ]
        if items:
            _write(forge / f"{label}.json", json.dumps(items, ensure_ascii=False, indent=2))
    pdf_location = f'../../../pdfs/{quote(notebook_id)}'
    _write(forge / "已导出的PDF.md", f"[已保存的 PDF]({pdf_location})\n")


def _managed_directory(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    if path.resolve() != path:
        raise WorkspaceError(403, "course_files_redirected", "课程文件目录已重定向，请使用工作区内部目录。")
    path.mkdir(parents=True, exist_ok=True)
    return path


def export_course_files(store) -> Path:
    try:
        destination = _managed_directory(store.root, "course-files")
        staging = _managed_directory(store.root, "staging")
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M%S")
        target = destination / f"{date}-{uuid4().hex[:8]}"
        with tempfile.TemporaryDirectory(dir=staging, prefix="course-files-") as temp:
            bundle = Path(temp) / "bundle"
            bundle.mkdir()
            with store.transaction(write=False) as conn:
                for notebook in conn.execute("SELECT id, title FROM notebooks ORDER BY title, id"):
                    _export_course(conn, notebook, bundle)
            bundle.rename(target)
        return target
    except (OSError, ValueError) as exc:
        raise WorkspaceError(500, "course_files_failed", "无法生成课程文件，请检查工作区权限和可用空间。") from exc


def archive_forge_pdf(store, asset, variant: str, data: bytes) -> None:
    notebook_id = str(UUID(asset.notebook_id))
    directory = _managed_directory(store.root, "course-files", "pdfs", notebook_id)
    filename = f'{safe_name(asset.title, "成果")}--{_id_suffix(asset.id)}-v{asset.revision}-{variant}.pdf'
    with tempfile.TemporaryDirectory(dir=directory, prefix=".pdf-") as temp:
        pending = Path(temp) / "document.pdf"
        pending.write_bytes(data)
        os.replace(pending, directory / filename)
