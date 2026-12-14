"""Safe Obsidian Vault filesystem I/O, path containment, OFM parser, and scope scanners."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
from typing import Any, Callable, Literal
from urllib.parse import quote

from ..common import WorkspaceError

MAX_MOUNT_NOTES = 400
MAX_VAULT_SCAN_FILES = 5000

SKIP_DIR_NAMES = frozenset(
    {
        ".obsidian",
        ".trash",
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".DS_Store",
    }
)

_WINDOWS_RESERVED_RE = re.compile(
    r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)",
    re.IGNORECASE,
)

_FENCED_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_EMBED_RE = re.compile(r"!\[\[([^\[\]\n]+?)\]\]")
_WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\[\]\n]+?)\]\]")
_BODY_TAG_RE = re.compile(
    r"(?:^|(?<=[\s(\[（【，。；：、]))#([A-Za-z0-9_\-\u4e00-\u9fff][A-Za-z0-9_\-/\u4e00-\u9fff]{0,79})"
)
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


@dataclass(slots=True)
class ParsedObsidianNote:
    frontmatter: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    wikilinks: list[str] = field(default_factory=list)
    embeds: list[str] = field(default_factory=list)
    body: str = ""


@dataclass(slots=True)
class VaultFileInfo:
    rel_path: str
    abs_path: Path
    mtime_ns: int
    size: int
    text: str
    sha256: str
    parsed: ParsedObsidianNote
    had_encoding_warning: bool = False


def validate_vault_root(raw_path: str) -> Path:
    """Validate and resolve a local Obsidian Vault root directory."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise WorkspaceError(400, "invalid_vault_path", "Obsidian 笔记库路径不能为空或包含非法字符。")
    candidate = Path(raw_path.strip()).expanduser()
    if not candidate.is_absolute():
        raise WorkspaceError(400, "invalid_vault_path", "请提供本机绝对路径作为 Obsidian 笔记库根目录。")
    if not candidate.exists():
        raise WorkspaceError(400, "vault_not_found", f"找不到指定目录：{candidate}")
    if not candidate.is_dir():
        raise WorkspaceError(400, "invalid_vault_path", f"该路径不是有效文件夹：{candidate}")
    return candidate.resolve(strict=True)


def normalize_rel_path(rel_path: str, *, allow_empty: bool = False) -> str:
    """Normalize a Vault-relative POSIX path and block traversal / invalid segments."""
    if not isinstance(rel_path, str) or "\x00" in rel_path:
        raise WorkspaceError(400, "invalid_vault_rel_path", "笔记库内部相对路径包含非法字符。")
    cleaned = rel_path.replace("\\", "/").strip().strip("/")
    if not cleaned:
        if allow_empty:
            return ""
        raise WorkspaceError(400, "invalid_vault_rel_path", "笔记库内部路径不能为空。")
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise WorkspaceError(400, "vault_path_escape", "不允许使用绝对路径或跨盘符路径。")
    parts: list[str] = []
    for raw_part in cleaned.split("/"):
        part = raw_part.strip()
        if not part or part == ".":
            continue
        if part == "..":
            raise WorkspaceError(400, "vault_path_escape", "检测到非法路径越界片段（..），已拦截。")
        if any(ch in part for ch in '<>:"|?*') or any(ord(ch) < 32 for ch in part):
            raise WorkspaceError(400, "invalid_vault_rel_path", f"路径片段包含非法字符：{part}")
        if _WINDOWS_RESERVED_RE.match(part):
            raise WorkspaceError(400, "invalid_vault_rel_path", f"路径片段使用了系统保留名称：{part}")
        parts.append(part)
    if not parts:
        if allow_empty:
            return ""
        raise WorkspaceError(400, "invalid_vault_rel_path", "笔记库内部路径不能为空。")
    return "/".join(parts)


def resolve_vault_path(
    vault_root: Path,
    rel_path: str,
    *,
    allow_root: bool = False,
    for_write: bool = False,
) -> Path:
    """Safely resolve a Vault-relative path and guarantee strict containment inside vault_root."""
    root_resolved = vault_root.resolve(strict=False)
    norm = normalize_rel_path(rel_path, allow_empty=allow_root)
    if not norm:
        if allow_root:
            return root_resolved
        raise WorkspaceError(400, "invalid_vault_rel_path", "目标路径不能为空。")

    parts = PurePosixPath(norm).parts
    # Reject writing into Obsidian internal config/git/trash directories
    if for_write and parts and parts[0] in SKIP_DIR_NAMES:
        raise WorkspaceError(403, "vault_protected_dir", f"禁止向受保护目录写入文件：{parts[0]}")

    # Walk each existing prefix to ensure no symlink escapes the vault root
    cur = root_resolved
    for part in parts:
        cur = cur / part
        if for_write and (cur.is_symlink() or cur.is_junction()):
            raise WorkspaceError(403, "vault_link_write", "为保护原件，同步写入路径不能经过链接目录或文件。")
        if cur.is_symlink():
            target = cur.resolve(strict=False)
            if not target.is_relative_to(root_resolved):
                raise WorkspaceError(403, "vault_path_escape", "检测到指向笔记库外部的符号链接，已拦截。")

    resolved = (root_resolved / Path(*parts)).resolve(strict=False)
    if not resolved.is_relative_to(root_resolved):
        # Re-resolve root once for Windows 8.3 short-path normalization edge case
        root_resolved = vault_root.resolve(strict=False)
        resolved = (root_resolved / Path(*parts)).resolve(strict=False)
    if not resolved.is_relative_to(root_resolved) or (not allow_root and resolved == root_resolved):
        raise WorkspaceError(403, "vault_path_escape", "目标路径越出绑定的 Obsidian 笔记库边界，已拦截。")
    return resolved


def read_vault_markdown_tolerant(path: Path, max_bytes: int = 8 * 1024 * 1024) -> tuple[str, str, bool]:
    """Read a Vault markdown file tolerantly (never crashes whole scan on non-UTF-8 files).

    Returns (text, sha256_hex, had_encoding_warning).
    """
    raw = path.read_bytes()
    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    digest = hashlib.sha256(raw).hexdigest()
    try:
        return raw.decode("utf-8-sig"), digest, False
    except UnicodeDecodeError:
        for fallback in ("gb18030", "latin-1"):
            try:
                return raw.decode(fallback), digest, True
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace"), digest, True


def _validate_strict_utf8(text: str) -> bytes:
    """Strictly encode text to UTF-8 (rejects lone surrogates or invalid encoding)."""
    if not isinstance(text, str):
        raise WorkspaceError(400, "invalid_utf8_content", "写入 Obsidian 的内容必须为文本。")
    try:
        return text.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise WorkspaceError(
            400,
            "invalid_utf8_content",
            "待写入内容包含非法 UTF-8 字符，为保护笔记库原稿已中止写入。",
        ) from exc


def vault_file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def write_vault_text_atomic(
    vault_root: Path, rel_path: str, content: str, *, expected_digest: str | None = None
) -> Path:
    """Publish strict UTF-8, replacing only a file that matches the expected digest."""
    data = _validate_strict_utf8(content)
    return write_vault_bytes_atomic(vault_root, rel_path, data, expected_digest=expected_digest)


def write_vault_bytes_atomic(
    vault_root: Path, rel_path: str, data: bytes, *, expected_digest: str | None = None
) -> Path:
    """Publish a new file exclusively, or replace a verified existing file."""
    target = resolve_vault_path(vault_root, rel_path, for_write=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if resolve_vault_path(vault_root, rel_path, for_write=True) != target:
        raise FileExistsError(target)
    fd, tmp_name = tempfile.mkstemp(prefix=".en-sync-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        if resolve_vault_path(vault_root, rel_path, for_write=True) != target:
            raise FileExistsError(target)
        if expected_digest is None:
            if os.name == "nt":
                # Windows rename fails when the destination already exists.
                os.rename(tmp_path, target)
            else:
                os.link(tmp_path, target)
        else:
            if not target.is_file() or vault_file_digest(target) != expected_digest:
                raise FileExistsError(target)
            os.replace(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)
    return target


def _parse_simple_yaml_frontmatter(raw_yaml: str) -> dict[str, Any]:
    """Safe, dependency-free YAML frontmatter subset parser for Obsidian notes."""
    result: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw_line in raw_yaml.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if current_list_key is not None and re.match(r"^\s*-\s+", line):
            item = re.sub(r"^\s*-\s+", "", line).strip().strip('"').strip("'")
            if item:
                result.setdefault(current_list_key, []).append(item)
            continue
        m = re.match(r"^([A-Za-z0-9_\-\u4e00-\u9fff]+)\s*:\s*(.*)$", stripped)
        if not m:
            current_list_key = None
            continue
        key, val = m.group(1), m.group(2).strip()
        if not val:
            result[key] = []
            current_list_key = key
            continue
        current_list_key = None
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            items = [
                part.strip().strip('"').strip("'")
                for part in inner.split(",")
                if part.strip().strip('"').strip("'")
            ]
            result[key] = items
        elif val.lower() in {"true", "false"}:
            result[key] = val.lower() == "true"
        elif re.fullmatch(r"-?\d+", val):
            result[key] = int(val)
        else:
            result[key] = val.strip('"').strip("'")
    return result


def _normalize_tag(raw_tag: str) -> str:
    cleaned = raw_tag.strip().lstrip("#").strip("/")
    return cleaned


def _extract_wikilink_target(raw_inner: str) -> str:
    """Normalize `Target|Alias` or `Target#Heading` to clean target stem/path."""
    no_alias = raw_inner.split("|", 1)[0].strip()
    no_heading = no_alias.split("#", 1)[0].strip()
    if no_heading.lower().endswith(".md"):
        no_heading = no_heading[:-3]
    return no_heading.replace("\\", "/").strip("/")


def parse_obsidian_markdown(text: str) -> ParsedObsidianNote:
    """Parse YAML frontmatter, tags, [[wikilinks]], and ![[embeds]] from OFM markdown."""
    frontmatter: dict[str, Any] = {}
    body = text
    fm_match = _FRONTMATTER_RE.match(text)
    if fm_match:
        frontmatter = _parse_simple_yaml_frontmatter(fm_match.group(1))
        body = text[fm_match.end() :]

    tags_seen: dict[str, None] = {}
    fm_tags = frontmatter.get("tags") or frontmatter.get("tag")
    if isinstance(fm_tags, str):
        for piece in re.split(r"[,\s]+", fm_tags):
            nt = _normalize_tag(piece)
            if nt:
                tags_seen[nt] = None
    elif isinstance(fm_tags, list):
        for item in fm_tags:
            nt = _normalize_tag(str(item))
            if nt:
                tags_seen[nt] = None

    # Strip fenced code and inline code before extracting body tags / links
    scrubbed = _FENCED_CODE_RE.sub(" ", body)
    scrubbed = _INLINE_CODE_RE.sub(" ", scrubbed)

    for tm in _BODY_TAG_RE.finditer(scrubbed):
        nt = _normalize_tag(tm.group(1))
        if nt:
            tags_seen[nt] = None

    embeds_seen: dict[str, None] = {}
    for em in _EMBED_RE.finditer(scrubbed):
        target = em.group(1).split("|", 1)[0].strip()
        if target:
            embeds_seen[target] = None

    links_seen: dict[str, None] = {}
    for wm in _WIKILINK_RE.finditer(scrubbed):
        target = _extract_wikilink_target(wm.group(1))
        if target:
            links_seen[target] = None

    return ParsedObsidianNote(
        frontmatter=frontmatter,
        tags=list(tags_seen.keys()),
        wikilinks=list(links_seen.keys()),
        embeds=list(embeds_seen.keys()),
        body=body,
    )


def iter_vault_markdown_paths(
    vault_root: Path,
    *,
    max_files: int = MAX_VAULT_SCAN_FILES,
    on_error: Callable[[OSError], None] | None = None,
) -> list[tuple[str, Path]]:
    """Walk vault_root safely, skipping hidden/system directories and symlink escapes."""
    root_resolved = vault_root.resolve(strict=True)
    collected: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root_resolved, onerror=on_error, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".")
        )
        cur_dir = Path(dirpath)
        for fname in sorted(filenames):
            if not fname.lower().endswith(".md") or fname.startswith("."):
                continue
            full_path = cur_dir / fname
            if full_path.is_symlink():
                if not full_path.resolve(strict=False).is_relative_to(root_resolved):
                    continue
            try:
                rel = full_path.relative_to(root_resolved).as_posix()
            except ValueError:
                continue
            collected.append((rel, full_path))
            if len(collected) >= max_files:
                return collected
    return collected


def _tag_matches(note_tags: list[str], target_tag: str) -> bool:
    want = _normalize_tag(target_tag).lower()
    if not want:
        return False
    for raw in note_tags:
        cur = raw.lower()
        if cur == want or cur.startswith(f"{want}/"):
            return True
    return False


def _resolve_wikilink_to_rel_path(
    target: str,
    rel_to_path: dict[str, Path],
    stem_to_rels: dict[str, list[str]],
) -> str | None:
    if not target:
        return None
    direct_md = f"{target}.md"
    if direct_md in rel_to_path:
        return direct_md
    low_direct = direct_md.lower()
    for rel in rel_to_path:
        if rel.lower() == low_direct:
            return rel
    stem = PurePosixPath(target).name.lower()
    matches = stem_to_rels.get(stem, [])
    if matches:
        return matches[0]
    return None


def scan_vault_for_mount(
    vault_root: Path,
    mount_mode: Literal["folder", "tag", "moc"],
    mount_value: str,
    *,
    exclude_sync_subdir: str | None = None,
    max_notes: int = MAX_MOUNT_NOTES,
) -> tuple[list[VaultFileInfo], list[str], bool]:
    """Scan vault notes matching the course's mount scope (folder / tag / moc).

    Excludes ExamNotebook's own synced output folder to prevent feedback loops!
    Return matched files, warnings and whether the scan can confirm removals.
    """
    warnings: list[str] = []
    scan_complete = True

    def record_walk_error(_error: OSError) -> None:
        nonlocal scan_complete
        if scan_complete:
            warnings.append("无法读取笔记库中的部分目录。")
        scan_complete = False

    all_pairs = iter_vault_markdown_paths(
        vault_root, max_files=MAX_VAULT_SCAN_FILES + 1, on_error=record_walk_error,
    )
    if len(all_pairs) > MAX_VAULT_SCAN_FILES:
        warnings.append(f"笔记库超过单次扫描上限（{MAX_VAULT_SCAN_FILES} 篇）。")
        all_pairs = all_pairs[:MAX_VAULT_SCAN_FILES]
        scan_complete = False

    excluded_prefix: str | None = None
    if exclude_sync_subdir:
        norm_ex = normalize_rel_path(exclude_sync_subdir, allow_empty=True)
        if norm_ex:
            excluded_prefix = norm_ex.lower() + "/"

    filtered_pairs: list[tuple[str, Path]] = []
    for rel, path in all_pairs:
        if excluded_prefix and rel.lower().startswith(excluded_prefix):
            continue
        filtered_pairs.append((rel, path))

    rel_to_path = {rel: path for rel, path in filtered_pairs}
    stem_to_rels: dict[str, list[str]] = {}
    for rel, _ in filtered_pairs:
        stem = PurePosixPath(rel).stem.lower()
        stem_to_rels.setdefault(stem, []).append(rel)

    selected_rels: list[str] = []

    if mount_mode == "folder":
        folder_norm = normalize_rel_path(mount_value, allow_empty=True)
        prefix = f"{folder_norm.lower()}/" if folder_norm else ""
        for rel, _ in filtered_pairs:
            if not prefix or rel.lower().startswith(prefix):
                selected_rels.append(rel)
    elif mount_mode == "tag":
        want_tag = _normalize_tag(mount_value)
        if not want_tag:
            warnings.append("未指定筛选标签（#tag），本次未挂载笔记。")
            return [], warnings, False
        for rel, path in filtered_pairs:
            try:
                text, _sha, had_warn = read_vault_markdown_tolerant(path)
            except OSError:
                scan_complete = False
                warnings.append(f"无法读取笔记：{rel}")
                continue
            parsed = parse_obsidian_markdown(text)
            if _tag_matches(parsed.tags, want_tag):
                selected_rels.append(rel)
                if had_warn:
                    warnings.append(f"笔记存在非标准 UTF-8 字符，已容错读取：{rel}")
    elif mount_mode == "moc":
        moc_norm = normalize_rel_path(mount_value, allow_empty=True)
        if not moc_norm:
            warnings.append("未指定入口索引笔记（MOC），本次未挂载笔记。")
            return [], warnings, False
        if not moc_norm.lower().endswith(".md"):
            moc_norm = f"{moc_norm}.md"
        moc_rel = _resolve_wikilink_to_rel_path(moc_norm[:-3], rel_to_path, stem_to_rels)
        if not moc_rel:
            warnings.append(f"在笔记库中未找到指定的索引笔记（MOC）：{mount_value}")
            return [], warnings, False
        selected_set: dict[str, None] = {moc_rel: None}
        try:
            moc_text, _, _ = read_vault_markdown_tolerant(rel_to_path[moc_rel])
            moc_parsed = parse_obsidian_markdown(moc_text)
            for link in moc_parsed.wikilinks:
                target_rel = _resolve_wikilink_to_rel_path(link, rel_to_path, stem_to_rels)
                if target_rel and target_rel not in selected_set:
                    selected_set[target_rel] = None
        except OSError:
            scan_complete = False
            warnings.append(f"读取索引笔记失败：{moc_rel}")
        selected_rels = list(selected_set.keys())

    if len(selected_rels) > max_notes:
        scan_complete = False
        warnings.append(f"命中笔记超过单课上限（{max_notes} 篇），已按路径顺序截取前 {max_notes} 篇。")
        selected_rels = selected_rels[:max_notes]

    results: list[VaultFileInfo] = []
    for rel in selected_rels:
        abs_path = rel_to_path[rel]
        try:
            st = abs_path.stat()
            text, sha256_hex, had_warn = read_vault_markdown_tolerant(abs_path)
        except OSError:
            scan_complete = False
            warnings.append(f"跳过不可读文件：{rel}")
            continue
        if had_warn and mount_mode != "tag":
            warnings.append(f"笔记存在非标准 UTF-8 字符，已容错读取：{rel}")
        parsed = parse_obsidian_markdown(text)
        # Skip ExamNotebook-managed files even if placed outside default sync folder
        if parsed.frontmatter.get("examnotebook_managed") is True:
            continue
        results.append(
            VaultFileInfo(
                rel_path=rel,
                abs_path=abs_path,
                mtime_ns=st.st_mtime_ns,
                size=st.st_size,
                text=text,
                sha256=sha256_hex,
                parsed=parsed,
                had_encoding_warning=had_warn,
            )
        )
    return results, warnings, scan_complete


def list_vault_structure(vault_root: Path, *, max_notes: int = 2000) -> dict[str, Any]:
    """Inspect a Vault to populate folder, #tag, and MOC note pickers in the UI."""
    root_resolved = validate_vault_root(str(vault_root))
    folders: set[str] = set()
    for dirpath, dirnames, _filenames in os.walk(root_resolved, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".")
        )
        cur = Path(dirpath)
        if cur != root_resolved:
            rel_dir = cur.relative_to(root_resolved).as_posix()
            folders.add(rel_dir)

    all_pairs = iter_vault_markdown_paths(root_resolved, max_files=max_notes)
    tag_counts: dict[str, int] = {}
    notes_list: list[str] = []
    for rel, path in all_pairs:
        notes_list.append(rel)
        try:
            text, _, _ = read_vault_markdown_tolerant(path, max_bytes=256 * 1024)
            parsed = parse_obsidian_markdown(text)
            for t in parsed.tags:
                tag_counts[t] = tag_counts.get(t, 0) + 1
        except OSError:
            continue

    top_tags = [
        {"tag": tag, "count": count}
        for tag, count in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:80]
    ]
    return {
        "total_notes": len(all_pairs),
        "folders": sorted(folders)[:300],
        "tags": top_tags,
        "notes": notes_list[:400],
    }


def build_obsidian_open_uri(vault_name: str, rel_path: str) -> str:
    """Build a valid `obsidian://open?vault=...&file=...` URI."""
    norm = normalize_rel_path(rel_path)
    return f"obsidian://open?vault={quote(vault_name, safe='')}&file={quote(norm, safe='/')}"
