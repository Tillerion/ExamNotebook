"""Pluggable SKILL.md registry, zero-latency discipline matcher, safety auditor, and section-level prompt resolver."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import sqlite3
import uuid
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator

from .common import (
    WorkspaceError,
    get_workspace,
    require_notebook,
    utc_now,
    verify_workspace_action,
)
from .db import WorkspaceStore
from .providers.public_network import PublicAsyncTransport, check_domain

router = APIRouter(tags=["skills"])

BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "skills_builtin"
GLOBAL_ENABLED_SETTING_KEY = "skills_global_enabled_ids"

SkillCategory = Literal["discipline", "style", "task"]
SkillScope = Literal["chat", "exam", "quiz", "report", "html"]
VALID_SCOPES: tuple[SkillScope, ...] = ("chat", "exam", "quiz", "report", "html")

MAX_SKILL_MARKDOWN_CHARS = 24_000
MAX_SKILL_IMPORT_BYTES = 512 * 1024
MAX_SKILL_IMPORT_REDIRECTS = 5
SKILL_PREVIEW_HASH_PATTERN = r"^[0-9a-f]{64}$"
MAX_RESOLVED_SKILL_PROMPT_CHARS = 1_800
PRIMARY_DISCIPLINE_CHAR_CAP = 520
SECONDARY_DISCIPLINE_CHAR_CAP = 260
EXTRA_SKILL_CHAR_CAP = 420
MAX_EXTRA_SKILLS_PER_TURN = 2

_BLOCKED_SCRIPT_EXTS = {
    ".py",
    ".sh",
    ".bash",
    ".zsh",
    ".bat",
    ".cmd",
    ".ps1",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".wasm",
    ".vbs",
}

_INJECTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"ignore\s+(all\s+)?(previous|prior|system)\s+instructions", re.IGNORECASE),
        "检测到疑似提示词越权指令（ignore previous instructions），系统核心安全与引用协议将保持优先。",
    ),
    (
        re.compile(r"(disregard|override|bypass)\s+(system|safety|security)\s+(prompt|rules|policy)", re.IGNORECASE),
        "检测到试图覆盖系统规则的表述，已由系统内核硬契约自动隔离。",
    ),
)

_CODING_AGENT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b(npm\s+install|pip\s+install|rm\s+-rf|sudo\s+|git\s+push|run_command|bash\s+-c)\b", re.IGNORECASE),
        "检测到编程命令行指令（如 npm/pip/bash/rm），ExamNotebook 仅以纯文本教学规范注入，不会执行任何终端命令。",
    ),
)

_NON_COURSE_GUARD_RE = re.compile(
    r"(?:"
    r"(?:^|[\s_\-/（(])(?:test|demo|sandbox|tmp|temp)(?:$|[\s_\-/）)\d])"
    r"|(?<!软件)测试|样例|示例|验收|临时|草稿|杂项|备忘|随笔|未分类|合集|试玩|随便看看"
    r"|体育|军训|军事理论|形势与政策|心理健康|社会实践|毕业实习|专业实习|生产实习"
    r"|思想道德|毛概|毛泽东思想|马克思主义|习近平新时代|近现代史|思想政治"
    r")",
    re.IGNORECASE,
)

# Clean course-code / edition noise before matching while preserving meaningful parenthetical hints
_COURSE_NOISE_RE = re.compile(
    r"(?:[（(]\s*(?:[A-Z]{1,3}\d{5,9}|\d+|双语|实验|双语、实验|必修|选修|工|经管|理|文|上|下|一|二|I{1,3})\s*[）)])",
    re.IGNORECASE,
)

# High-precision cross-discipline primary + secondary rules checked before generic alias scoring
_CROSS_DISCIPLINE_RULES: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (re.compile(r"金融工程"), "builtin:discipline-finance", "builtin:discipline-math", "命中交叉课程「金融工程」（主：金融与投资 + 辅：数学与数值计算）"),
    (re.compile(r"金融计量"), "builtin:discipline-finance", "builtin:discipline-statistics", "命中交叉课程「金融计量」（主：金融与投资 + 辅：统计学与计量分析）"),
    (re.compile(r"金融风险"), "builtin:discipline-finance", "builtin:discipline-statistics", "命中交叉课程「金融风险管理」（主：金融与投资 + 辅：统计学与计量分析）"),
    (re.compile(r"大数据金融|金融大数据|量化金融"), "builtin:discipline-ai-bigdata", "builtin:discipline-finance", "命中交叉课程「大数据/量化金融」（主：人工智能与大数据 + 辅：金融与投资）"),
    (re.compile(r"数值计算.*金融|金融仿真"), "builtin:discipline-math", "builtin:discipline-finance", "命中交叉课程「数值计算与金融仿真」（主：数学与数值计算 + 辅：金融与投资）"),
    (re.compile(r"离散数学"), "builtin:discipline-math", "builtin:discipline-cs", "命中交叉课程「离散数学」（主：数学与数值计算 + 辅：计算机与软件工程）"),
    (re.compile(r"大数据统计|统计与计量"), "builtin:discipline-statistics", "builtin:discipline-ai-bigdata", "命中交叉课程「大数据统计与计量」（主：统计学与计量分析 + 辅：人工智能与大数据）"),
    (re.compile(r"大数据管理|管理信息系统"), "builtin:discipline-management-or", "builtin:discipline-ai-bigdata", "命中交叉课程「管理信息系统/大数据管理」（主：管理科学与运筹学 + 辅：人工智能与大数据）"),
    (re.compile(r"大数据营销|大数据战略|大数据交易"), "builtin:discipline-business", "builtin:discipline-ai-bigdata", "命中交叉课程「大数据商业分析」（主：工商管理与商业分析 + 辅：人工智能与大数据）"),
)

_BUILTIN_ORDER: tuple[str, ...] = (
    "discipline-math",
    "discipline-statistics",
    "discipline-cs",
    "discipline-ai-bigdata",
    "discipline-finance",
    "discipline-management-or",
    "discipline-economics",
    "discipline-accounting",
    "discipline-business",
    "discipline-law",
    "discipline-foreign-lang",
    "discipline-electronics",
    "discipline-physics",
    "discipline-chemistry",
    "discipline-medicine",
    "style-humanizer",
    "style-academic-paper",
    "style-exam-cram",
    "task-workbench-core",
)


@dataclass(frozen=True)
class SkillRecord:
    id: str
    slug: str
    name: str
    category: SkillCategory
    icon: str
    description: str
    markdown: str
    aliases: tuple[str, ...]
    scopes: tuple[SkillScope, ...]
    source_kind: Literal["builtin", "custom", "imported", "forked"]
    source_ref: str | None
    base_builtin_id: str | None
    warnings: tuple[str, ...]
    char_count: int
    enabled_global: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class AutoMatchResult:
    discipline_enabled: bool
    primary_skill_id: str | None
    secondary_skill_id: str | None
    reason: str


@dataclass(frozen=True)
class ResolvedSkillItem:
    id: str
    name: str
    category: SkillCategory
    role: Literal["primary", "secondary", "extra", "global"]
    chars: int


@dataclass(frozen=True)
class ResolvedSkillBundle:
    prompt_block: str
    active_skills: tuple[ResolvedSkillItem, ...]
    total_chars: int


def parse_skill_markdown(text: str, fallback_slug: str = "custom-skill") -> dict[str, Any]:
    """Parse standard SKILL.md YAML frontmatter + Markdown body without external YAML dependency."""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    meta: dict[str, Any] = {}
    body = normalized

    if normalized.startswith("---\n"):
        end_idx = normalized.find("\n---", 4)
        if end_idx != -1:
            fm_raw = normalized[4:end_idx]
            body = normalized[end_idx + 4 :].lstrip("\n")
            current_list_key: str | None = None
            for raw_line in fm_raw.splitlines():
                line = raw_line.rstrip()
                if not line.strip() or line.strip().startswith("#"):
                    continue
                if current_list_key and re.match(r"^\s*-\s+", line):
                    val = re.sub(r"^\s*-\s+", "", line).strip().strip('"').strip("'")
                    if val:
                        meta.setdefault(current_list_key, []).append(val)
                    continue
                current_list_key = None
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                key = key.strip().lower()
                val = rest.strip()
                if not val:
                    meta[key] = []
                    current_list_key = key
                elif val.startswith("[") and val.endswith("]"):
                    inner = val[1:-1].strip()
                    items = [
                        it.strip().strip('"').strip("'")
                        for it in inner.split(",")
                        if it.strip().strip('"').strip("'")
                    ]
                    meta[key] = items
                else:
                    meta[key] = val.strip('"').strip("'")

    # Derive title fallback from first # heading if frontmatter lacks name
    name = str(meta.get("name") or "").strip()
    if not name:
        m = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        name = m.group(1).strip() if m else fallback_slug
    name = name[:80]

    raw_cat = str(meta.get("category") or "style").strip().lower()
    category: SkillCategory = raw_cat if raw_cat in ("discipline", "style", "task") else "style"

    raw_scopes = meta.get("scopes")
    scopes: list[SkillScope] = []
    if isinstance(raw_scopes, list):
        for s in raw_scopes:
            sv = str(s).strip().lower()
            if sv in VALID_SCOPES and sv not in scopes:
                scopes.append(sv)  # type: ignore[arg-type]
    if not scopes:
        scopes = ["chat", "exam", "quiz", "report"]

    raw_aliases = meta.get("aliases")
    aliases: list[str] = []
    if isinstance(raw_aliases, list):
        aliases = [str(a).strip() for a in raw_aliases if str(a).strip()][:60]
    elif isinstance(raw_aliases, str) and raw_aliases.strip():
        aliases = [a.strip() for a in raw_aliases.split(",") if a.strip()][:60]

    return {
        "id": str(meta.get("id") or "").strip() or None,
        "name": name,
        "category": category,
        "icon": str(meta.get("icon") or "✦").strip()[:6] or "✦",
        "description": str(meta.get("description") or "").strip()[:280],
        "scopes": tuple(scopes),
        "aliases": tuple(aliases),
        "body": body.strip(),
        "markdown": normalized,
    }


def extract_markdown_sections(body: str) -> dict[str, str]:
    """Split Markdown body by level-2 (##) headings for section-level progressive injection."""
    sections: dict[str, str] = {}
    current_heading = "_intro"
    buf: list[str] = []
    for line in (body or "").splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            content = "\n".join(buf).strip()
            if content:
                sections[current_heading] = content
            current_heading = m.group(1).strip()
            buf = []
        else:
            buf.append(line)
    tail = "\n".join(buf).strip()
    if tail:
        sections[current_heading] = tail
    return sections


def slice_skill_for_scope(markdown: str, scope: SkillScope, max_chars: int) -> str:
    """Extract ONLY the relevant sections of a SKILL.md for the active runtime scope."""
    parsed = parse_skill_markdown(markdown)
    body = str(parsed["body"] or "").strip()
    if not body:
        return ""
    sections = extract_markdown_sections(body)

    discipline = str(parsed.get("id", "")).startswith("builtin:discipline-")
    # Built-in discipline Forge sections are exam/quiz rubrics, not report instructions.
    if discipline and scope == "report":
        sections.pop("Forge 命题与报告", None)

    # Identify structured ExamNotebook sections if present
    selected_blocks: list[str] = []
    if scope == "chat":
        wanted_keywords = ("核心思维", "排版", "聊天", "讲解", "诊错", "可视化", "组件")
        excluded_keywords = ("forge", "命题", "出卷", "测验")
    elif scope in ("exam", "quiz", "report"):
        wanted_keywords = ("核心思维", "排版", "forge", "命题", "出卷", "报告", "测验", "质量")
        excluded_keywords = ("聊天讲解", "可视化与组件")
    else:  # html
        wanted_keywords = ("核心思维", "可视化", "组件", "html", "审美", "交互")
        excluded_keywords = ("forge 命题",)

    has_named_h2 = any(k != "_intro" for k in sections)
    if has_named_h2:
        for heading, content in sections.items():
            if heading == "_intro":
                continue
            low = heading.lower()
            if any(ex in low for ex in excluded_keywords):
                continue
            if any(w in low for w in wanted_keywords):
                selected_blocks.append(f"[{heading}]\n{content}")
        if not selected_blocks:
            # Custom/imported third-party SKILL.md without our 4 Chinese headings: keep non-excluded body
            for heading, content in sections.items():
                low = heading.lower()
                if heading != "_intro" and any(ex in low for ex in excluded_keywords):
                    continue
                prefix = f"[{heading}]\n" if heading != "_intro" else ""
                selected_blocks.append(f"{prefix}{content}")
    else:
        selected_blocks.append(body)

    joined = "\n".join(selected_blocks).strip()
    # Collapse excessive blank lines to save tokens cleanly
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    if len(joined) > max_chars:
        if discipline:
            # One built-in rule per line. Never send half a formula or a dangling heading.
            lines = joined[:max_chars + 1].split("\n")[:-1]
            while lines and (lines[-1].startswith("[") or lines[-1].endswith("：")):
                lines.pop()
            return "\n".join(lines)
        joined = joined[: max_chars - 1].rstrip() + "…"
    return joined


def audit_skill_content(
    markdown: str,
    *,
    zip_entries: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Run static safety & compatibility audit on user/imported SKILL.md content."""
    if "\x00" in markdown:
        raise WorkspaceError(422, "invalid_skill", "Skill 文件包含非法空字节，已拒绝导入。")
    cleaned = markdown.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        raise WorkspaceError(422, "invalid_skill", "Skill 内容不能为空。")
    if len(cleaned) > MAX_SKILL_MARKDOWN_CHARS:
        raise WorkspaceError(
            422,
            "skill_too_large",
            f"单个 Skill 正文不能超过 {MAX_SKILL_MARKDOWN_CHARS} 字符（当前 {len(cleaned)} 字符），请精简后导入。",
        )

    warnings: list[str] = []
    if zip_entries:
        blocked = [
            name
            for name in zip_entries
            if Path(name).suffix.lower() in _BLOCKED_SCRIPT_EXTS
        ]
        if blocked:
            sample = ", ".join(blocked[:4]) + (" 等" if len(blocked) > 4 else "")
            warnings.append(
                f"压缩包内包含 {len(blocked)} 个可执行脚本文件（{sample}），出于安全边界已自动丢弃，仅保留纯文本 Markdown 规范。"
            )

    for pattern, msg in _INJECTION_PATTERNS:
        if pattern.search(cleaned):
            warnings.append(msg)
    for pattern, msg in _CODING_AGENT_PATTERNS:
        if pattern.search(cleaned):
            warnings.append(msg)
    if len(cleaned) > 4500:
        warnings.append(
            f"当前 Skill 较长（{len(cleaned)} 字），运行时将按当前场景自动切片并受单轮 1800 字预算上限保护。"
        )
    return cleaned, warnings


@lru_cache(maxsize=1)
def load_builtin_skills() -> tuple[SkillRecord, ...]:
    """Load and cache all built-in SKILL.md files from backend/workspace/skills_builtin."""
    records_by_slug: dict[str, SkillRecord] = {}
    if not BUILTIN_SKILLS_DIR.is_dir():
        return ()
    for skill_file in sorted(BUILTIN_SKILLS_DIR.glob("*/SKILL.md")):
        slug = skill_file.parent.name
        raw = skill_file.read_text(encoding="utf-8")
        parsed = parse_skill_markdown(raw, fallback_slug=slug)
        skill_id = str(parsed["id"] or f"builtin:{slug}")
        records_by_slug[slug] = SkillRecord(
            id=skill_id,
            slug=slug,
            name=parsed["name"],
            category=parsed["category"],
            icon=parsed["icon"],
            description=parsed["description"],
            markdown=parsed["markdown"],
            aliases=parsed["aliases"],
            scopes=parsed["scopes"],
            source_kind="builtin",
            source_ref=f"skills_builtin/{slug}/SKILL.md",
            base_builtin_id=None,
            warnings=(),
            char_count=len(parsed["body"]),
            enabled_global=False,
            created_at="2026-12-07T00:00:00Z",
            updated_at="2026-12-07T00:00:00Z",
        )

    ordered: list[SkillRecord] = []
    for slug in _BUILTIN_ORDER:
        if slug in records_by_slug:
            ordered.append(records_by_slug.pop(slug))
    ordered.extend(records_by_slug.values())
    return tuple(ordered)


def _get_global_enabled_builtin_ids(conn: sqlite3.Connection) -> set[str]:
    row = conn.execute(
        "SELECT value_json FROM workspace_settings WHERE key = ?",
        (GLOBAL_ENABLED_SETTING_KEY,),
    ).fetchone()
    if not row or not row["value_json"]:
        return set()
    try:
        parsed = json.loads(str(row["value_json"]))
        if isinstance(parsed, list):
            return {str(x) for x in parsed if isinstance(x, str)}
    except (ValueError, TypeError):
        pass
    return set()


def _set_global_enabled_builtin_ids(conn: sqlite3.Connection, ids: set[str]) -> None:
    now = utc_now()
    conn.execute(
        "INSERT INTO workspace_settings (key, value_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
        (GLOBAL_ENABLED_SETTING_KEY, json.dumps(sorted(ids), ensure_ascii=False), now),
    )


def list_all_skills(conn: sqlite3.Connection) -> list[SkillRecord]:
    """Return built-in + custom/imported skills with accurate global enabled flags."""
    global_builtin_ids = _get_global_enabled_builtin_ids(conn)
    out: list[SkillRecord] = []
    for b in load_builtin_skills():
        out.append(
            SkillRecord(
                id=b.id,
                slug=b.slug,
                name=b.name,
                category=b.category,
                icon=b.icon,
                description=b.description,
                markdown=b.markdown,
                aliases=b.aliases,
                scopes=b.scopes,
                source_kind="builtin",
                source_ref=b.source_ref,
                base_builtin_id=None,
                warnings=(),
                char_count=b.char_count,
                enabled_global=(b.id in global_builtin_ids),
                created_at=b.created_at,
                updated_at=b.updated_at,
            )
        )

    rows = conn.execute(
        "SELECT id, slug, name, category, description, markdown, aliases_json, scopes_json, "
        "source_kind, source_ref, base_builtin_id, warnings_json, char_count, enabled_global, "
        "created_at, updated_at FROM workspace_skills ORDER BY updated_at DESC"
    ).fetchall()
    for r in rows:
        parsed = parse_skill_markdown(str(r["markdown"]), fallback_slug=str(r["slug"]))
        try:
            aliases = tuple(str(a) for a in json.loads(str(r["aliases_json"])) if str(a).strip())
        except (ValueError, TypeError):
            aliases = ()
        try:
            scopes = tuple(
                s for s in json.loads(str(r["scopes_json"])) if s in VALID_SCOPES
            ) or ("chat", "exam", "quiz", "report")
        except (ValueError, TypeError):
            scopes = ("chat", "exam", "quiz", "report")
        try:
            warnings = tuple(str(w) for w in json.loads(str(r["warnings_json"])) if str(w).strip())
        except (ValueError, TypeError):
            warnings = ()
        out.append(
            SkillRecord(
                id=str(r["id"]),
                slug=str(r["slug"]),
                name=str(r["name"]),
                category=str(r["category"]),  # type: ignore[arg-type]
                icon=parsed["icon"],
                description=str(r["description"] or ""),
                markdown=str(r["markdown"]),
                aliases=aliases,
                scopes=scopes,  # type: ignore[arg-type]
                source_kind=str(r["source_kind"]),  # type: ignore[arg-type]
                source_ref=str(r["source_ref"]) if r["source_ref"] else None,
                base_builtin_id=str(r["base_builtin_id"]) if r["base_builtin_id"] else None,
                warnings=warnings,
                char_count=int(r["char_count"] or len(parsed["body"])),
                enabled_global=bool(r["enabled_global"]),
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
        )
    return out


def auto_match_notebook_discipline(
    title: str,
    description: str = "",
) -> AutoMatchResult:
    """Zero-latency discipline matcher with strict test/misc/water-course default-off guard."""
    raw_title = (title or "").strip()
    if not raw_title:
        return AutoMatchResult(False, None, None, "课程名为空，默认关闭学科 Skill")

    # 1. Strict guard: test / demo / misc / water / PE / ideology courses default OFF
    if _NON_COURSE_GUARD_RE.search(raw_title):
        return AutoMatchResult(
            False,
            None,
            None,
            "检测到测试库、杂项或通识实践/水课名称，默认关闭学科 Skill（可随时手动开启）",
        )

    cleaned = _COURSE_NOISE_RE.sub(" ", raw_title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    combined = f"{cleaned} {(description or '').strip()}".strip()

    # Paper-writing / thesis courses are not single-discipline courses; leave discipline OFF by default
    if re.search(r"(?:论文写作|学年论文|毕业论文)", cleaned):
        return AutoMatchResult(
            False,
            None,
            None,
            "论文写作类课程不默认绑定单一学科 Skill，建议按需在课程设置中开启「学术论文写作与双语润色」",
        )

    # 2. High-precision cross-discipline combinations first
    for pattern, pri, sec, reason in _CROSS_DISCIPLINE_RULES:
        if pattern.search(cleaned):
            return AutoMatchResult(True, pri, sec, reason)

    # 3. Generic alias scoring across all built-in discipline skills
    disciplines = [s for s in load_builtin_skills() if s.category == "discipline"]
    scored: list[tuple[int, SkillRecord, str]] = []
    low_title = cleaned.lower()
    low_combined = combined.lower()

    for skill in disciplines:
        best_score = 0
        matched_alias = ""
        for alias in skill.aliases:
            al = alias.lower().strip()
            if not al or len(al) < 2:
                continue
            # Require word boundaries for short ASCII aliases like "AI" / "law"
            if al in ("电子", "计算机"):
                # Ignore a prefix inside another discipline's name, but keep separate mentions.
                excluded = "商务" if al == "电子" else "视觉"
                pat = re.compile(rf"{al}(?!{excluded})")
                in_title = bool(pat.search(low_title))
                in_desc = bool(pat.search(low_combined))
            elif al.isascii() and len(al) <= 4:
                pat = re.compile(rf"(?<![a-z0-9]){re.escape(al)}(?![a-z0-9])", re.IGNORECASE)
                in_title = bool(pat.search(low_title))
                in_desc = bool(pat.search(low_combined))
            else:
                in_title = al in low_title
                in_desc = al in low_combined
            if in_title:
                pts = 20 + min(len(al), 12) * 2
                if pts > best_score:
                    best_score = pts
                    matched_alias = alias
            elif in_desc:
                pts = 8 + min(len(al), 8)
                if pts > best_score:
                    best_score = pts
                    matched_alias = alias
        if best_score > 0:
            scored.append((best_score, skill, matched_alias))

    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored or scored[0][0] < 20:
        return AutoMatchResult(
            False,
            None,
            None,
            "课程名未命中明确学科体系，默认关闭学科 Skill（可随时手动指定）",
        )

    primary = scored[0][1]
    primary_alias = scored[0][2]
    secondary: SkillRecord | None = None
    if len(scored) >= 2 and scored[1][0] >= 24 and scored[1][1].id != primary.id:
        secondary = scored[1][1]
        reason = f"按课程名匹配「{primary_alias}」（主：{primary.name} + 辅：{secondary.name}）"
    else:
        reason = f"按课程名「{primary_alias}」自动匹配学科：{primary.name}"

    return AutoMatchResult(
        True,
        primary.id,
        secondary.id if secondary else None,
        reason,
    )


def ensure_notebook_skill_binding(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    title: str | None = None,
    description: str | None = None,
    force_auto: bool = False,
) -> dict[str, Any]:
    """Read or auto-initialize the skill binding row for a notebook."""
    row = conn.execute(
        "SELECT notebook_id, discipline_enabled, primary_skill_id, secondary_skill_id, "
        "extra_skill_ids_json, user_overridden, auto_matched_reason, updated_at "
        "FROM notebook_skill_bindings WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchone()
    if row is not None and not force_auto:
        try:
            extras = [str(x) for x in json.loads(str(row["extra_skill_ids_json"])) if isinstance(x, str)]
        except (ValueError, TypeError):
            extras = []
        return {
            "notebook_id": str(row["notebook_id"]),
            "discipline_enabled": bool(row["discipline_enabled"]),
            "primary_skill_id": str(row["primary_skill_id"]) if row["primary_skill_id"] else None,
            "secondary_skill_id": str(row["secondary_skill_id"]) if row["secondary_skill_id"] else None,
            "extra_skill_ids": extras,
            "user_overridden": bool(row["user_overridden"]),
            "auto_matched_reason": str(row["auto_matched_reason"] or ""),
            "updated_at": str(row["updated_at"]),
        }

    if title is None:
        nb = require_notebook(conn, notebook_id)
        title = str(nb["title"] or "")
        description = str(nb["description"] or "")
    match = auto_match_notebook_discipline(title, description or "")
    now = utc_now()
    existing_extras: list[str] = []
    if row is not None:
        try:
            existing_extras = [str(x) for x in json.loads(str(row["extra_skill_ids_json"])) if isinstance(x, str)]
        except (ValueError, TypeError):
            existing_extras = []

    conn.execute(
        "INSERT INTO notebook_skill_bindings "
        "(notebook_id, discipline_enabled, primary_skill_id, secondary_skill_id, "
        "extra_skill_ids_json, user_overridden, auto_matched_reason, updated_at) "
        "VALUES (?, ?, ?, ?, ?, 0, ?, ?) "
        "ON CONFLICT(notebook_id) DO UPDATE SET "
        "  discipline_enabled = excluded.discipline_enabled, "
        "  primary_skill_id = excluded.primary_skill_id, "
        "  secondary_skill_id = excluded.secondary_skill_id, "
        "  user_overridden = 0, "
        "  auto_matched_reason = excluded.auto_matched_reason, "
        "  updated_at = excluded.updated_at",
        (
            notebook_id,
            1 if match.discipline_enabled else 0,
            match.primary_skill_id,
            match.secondary_skill_id,
            json.dumps(existing_extras, ensure_ascii=False),
            match.reason,
            now,
        ),
    )
    return {
        "notebook_id": notebook_id,
        "discipline_enabled": match.discipline_enabled,
        "primary_skill_id": match.primary_skill_id,
        "secondary_skill_id": match.secondary_skill_id,
        "extra_skill_ids": existing_extras,
        "user_overridden": False,
        "auto_matched_reason": match.reason,
        "updated_at": now,
    }


def resolve_skills_prompt(
    conn: sqlite3.Connection,
    notebook_id: str,
    *,
    scope: SkillScope,
    turn_extra_skill_ids: list[str] | None = None,
) -> ResolvedSkillBundle:
    """Resolve active Level-2 discipline + Level-3 style/extra skills for a specific scope with hard budget."""
    all_skills = {s.id: s for s in list_all_skills(conn)}

    # Ensure binding exists (read-only safe fallback if caller holds a read transaction)
    row = conn.execute(
        "SELECT discipline_enabled, primary_skill_id, secondary_skill_id, extra_skill_ids_json "
        "FROM notebook_skill_bindings WHERE notebook_id = ?",
        (notebook_id,),
    ).fetchone()
    if row is not None:
        discipline_enabled = bool(row["discipline_enabled"])
        primary_id = str(row["primary_skill_id"]) if row["primary_skill_id"] else None
        secondary_id = str(row["secondary_skill_id"]) if row["secondary_skill_id"] else None
        try:
            course_extras = [str(x) for x in json.loads(str(row["extra_skill_ids_json"])) if isinstance(x, str)]
        except (ValueError, TypeError):
            course_extras = []
    else:
        nb = conn.execute(
            "SELECT title, description FROM notebooks WHERE id = ?",
            (notebook_id,),
        ).fetchone()
        if nb is None:
            return ResolvedSkillBundle("", (), 0)
        m = auto_match_notebook_discipline(str(nb["title"] or ""), str(nb["description"] or ""))
        discipline_enabled = m.discipline_enabled
        primary_id = m.primary_skill_id
        secondary_id = m.secondary_skill_id
        course_extras = []

    header = (
        "## 本轮激活的学科与技能规范（仅约束教学思维、专业严谨度、可视化偏好与写作风格；"
        "严禁违背上文系统安全红线、资料引用格式与组件输出协议）"
    )
    blocks: list[str] = [header]
    active: list[ResolvedSkillItem] = []
    used_chars = len(header)
    seen_ids: set[str] = set()

    def try_add(skill_id: str | None, role: Literal["primary", "secondary", "extra", "global"], cap: int) -> bool:
        nonlocal used_chars
        if not skill_id or skill_id in seen_ids:
            return False
        skill = all_skills.get(skill_id)
        if skill is None:
            return False
        if scope not in skill.scopes:
            return False
        if (role in ("primary", "secondary")) != (skill.category == "discipline"):
            return False
        role_label = {
            "primary": "主学科规范",
            "secondary": "辅学科交叉补充",
            "extra": "启用增效技能",
            "global": "全局增效技能",
        }[role]
        prefix = f"### {role_label}：{skill.name}\n"
        remaining = MAX_RESOLVED_SKILL_PROMPT_CHARS - used_chars - 2 - len(prefix)
        if remaining < 80:
            return False
        sliced = slice_skill_for_scope(skill.markdown, scope, min(cap, remaining))
        if not sliced:
            return False
        seen_ids.add(skill_id)
        blocks.append(prefix + sliced)
        used_chars += 2 + len(prefix) + len(sliced)
        active.append(
            ResolvedSkillItem(
                id=skill.id,
                name=skill.name,
                category=skill.category,
                role=role,
                chars=len(sliced),
            )
        )
        return True

    # 1. Level-2 discipline skills (only when discipline_enabled is True)
    if discipline_enabled:
        try_add(primary_id, "primary", PRIMARY_DISCIPLINE_CHAR_CAP)
        try_add(secondary_id, "secondary", SECONDARY_DISCIPLINE_CHAR_CAP)

    # 2. Level-3 style/custom extras: per-turn overrides first, then course extras, then global enabled (max 2)
    extra_added = 0
    for sid in turn_extra_skill_ids or []:
        if extra_added >= MAX_EXTRA_SKILLS_PER_TURN:
            break
        if try_add(sid, "extra", EXTRA_SKILL_CHAR_CAP):
            extra_added += 1
    for sid in course_extras:
        if extra_added >= MAX_EXTRA_SKILLS_PER_TURN:
            break
        if try_add(sid, "extra", EXTRA_SKILL_CHAR_CAP):
            extra_added += 1
    for skill in all_skills.values():
        if extra_added >= MAX_EXTRA_SKILLS_PER_TURN:
            break
        if skill.enabled_global and skill.category != "discipline":
            if try_add(skill.id, "global", EXTRA_SKILL_CHAR_CAP):
                extra_added += 1

    if not active:
        return ResolvedSkillBundle("", (), 0)
    prompt_block = "\n\n".join(blocks)
    return ResolvedSkillBundle(
        prompt_block=prompt_block,
        active_skills=tuple(active),
        total_chars=used_chars,
    )


# ---------------------------------------------------------------------------
# Pydantic Schemas & REST Endpoints
# ---------------------------------------------------------------------------

class SkillResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    slug: str
    name: str
    category: SkillCategory
    icon: str
    description: str
    markdown: str
    aliases: list[str]
    scopes: list[SkillScope]
    source_kind: Literal["builtin", "custom", "imported", "forked"]
    source_ref: str | None = None
    base_builtin_id: str | None = None
    warnings: list[str] = Field(default_factory=list)
    char_count: int
    enabled_global: bool
    created_at: str
    updated_at: str


def _record_to_response(rec: SkillRecord) -> SkillResponse:
    return SkillResponse(
        id=rec.id,
        slug=rec.slug,
        name=rec.name,
        category=rec.category,
        icon=rec.icon,
        description=rec.description,
        markdown=rec.markdown,
        aliases=list(rec.aliases),
        scopes=list(rec.scopes),
        source_kind=rec.source_kind,
        source_ref=rec.source_ref,
        base_builtin_id=rec.base_builtin_id,
        warnings=list(rec.warnings),
        char_count=rec.char_count,
        enabled_global=rec.enabled_global,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


class CreateSkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: StrictStr | None = None
    category: SkillCategory | None = None
    description: StrictStr | None = None
    markdown: StrictStr
    aliases: list[StrictStr] | None = None
    scopes: list[SkillScope] | None = None
    base_builtin_id: StrictStr | None = None
    enabled_global: StrictBool = False


class UpdateSkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: StrictStr | None = None
    category: SkillCategory | None = None
    description: StrictStr | None = None
    markdown: StrictStr | None = None
    aliases: list[StrictStr] | None = None
    scopes: list[SkillScope] | None = None
    enabled_global: StrictBool | None = None


class ImportUrlSkillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: StrictStr = Field(min_length=8, max_length=600)
    confirm: StrictBool = False
    expected_sha256: StrictStr | None = Field(default=None, pattern=SKILL_PREVIEW_HASH_PATTERN)

    @field_validator("url")
    @classmethod
    def check_url(cls, value: str) -> str:
        return value.strip()


class ImportPreviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    saved: bool
    skill: SkillResponse | None = None
    preview: dict[str, Any]
    content_sha256: str
    warnings: list[str] = Field(default_factory=list)


class NotebookSkillBindingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notebook_id: str
    discipline_enabled: bool
    primary_skill_id: str | None = None
    secondary_skill_id: str | None = None
    extra_skill_ids: list[str] = Field(default_factory=list)
    user_overridden: bool = False
    auto_matched_reason: str = ""
    updated_at: str


class UpdateNotebookSkillBindingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    discipline_enabled: StrictBool | None = None
    primary_skill_id: StrictStr | None = None
    secondary_skill_id: StrictStr | None = None
    extra_skill_ids: list[StrictStr] | None = None
    reset_auto: StrictBool = False


def _make_unique_slug(conn: sqlite3.Connection, base: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "-", (base or "").strip()).strip("-").lower()[:40]
    if not clean:
        clean = "skill"
    suffix = uuid.uuid4().hex[:6]
    candidate = f"custom-{clean}-{suffix}"
    while conn.execute("SELECT 1 FROM workspace_skills WHERE slug = ?", (candidate,)).fetchone():
        candidate = f"custom-{clean}-{uuid.uuid4().hex[:6]}"
    return candidate


def _insert_custom_skill(
    conn: sqlite3.Connection,
    *,
    markdown: str,
    name: str | None = None,
    category: SkillCategory | None = None,
    description: str | None = None,
    aliases: list[str] | None = None,
    scopes: list[SkillScope] | None = None,
    source_kind: Literal["custom", "imported", "forked"] = "custom",
    source_ref: str | None = None,
    base_builtin_id: str | None = None,
    warnings: list[str] | None = None,
    enabled_global: bool = False,
) -> SkillRecord:
    cleaned_md, audit_warnings = audit_skill_content(markdown)
    merged_warnings = list(dict.fromkeys([*(warnings or []), *audit_warnings]))
    parsed = parse_skill_markdown(cleaned_md)
    final_name = (name or parsed["name"]).strip()[:80] or "自定义 Skill"
    final_cat: SkillCategory = category or parsed["category"]
    final_desc = (description if description is not None else parsed["description"]).strip()[:280]
    final_aliases = aliases if aliases is not None else list(parsed["aliases"])
    final_scopes = list(scopes) if scopes is not None else list(parsed["scopes"])
    if not final_scopes:
        final_scopes = ["chat", "exam", "quiz", "report"]

    skill_id = f"custom:{uuid.uuid4()}"
    slug = _make_unique_slug(conn, final_name)
    now = utc_now()
    char_count = len(parsed["body"])

    conn.execute(
        "INSERT INTO workspace_skills "
        "(id, slug, name, category, description, markdown, aliases_json, scopes_json, "
        "source_kind, source_ref, base_builtin_id, warnings_json, char_count, enabled_global, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            skill_id,
            slug,
            final_name,
            final_cat,
            final_desc,
            cleaned_md,
            json.dumps(final_aliases, ensure_ascii=False),
            json.dumps(final_scopes, ensure_ascii=False),
            source_kind,
            source_ref,
            base_builtin_id,
            json.dumps(merged_warnings, ensure_ascii=False),
            char_count,
            1 if enabled_global else 0,
            now,
            now,
        ),
    )
    return SkillRecord(
        id=skill_id,
        slug=slug,
        name=final_name,
        category=final_cat,
        icon=parsed["icon"],
        description=final_desc,
        markdown=cleaned_md,
        aliases=tuple(final_aliases),
        scopes=tuple(final_scopes),  # type: ignore[arg-type]
        source_kind=source_kind,
        source_ref=source_ref,
        base_builtin_id=base_builtin_id,
        warnings=tuple(merged_warnings),
        char_count=char_count,
        enabled_global=enabled_global,
        created_at=now,
        updated_at=now,
    )


@router.get("/skills", response_model=list[SkillResponse])
def api_list_skills(store: WorkspaceStore = Depends(get_workspace)) -> list[SkillResponse]:
    with store.transaction(write=False) as conn:
        return [_record_to_response(s) for s in list_all_skills(conn)]


@router.post(
    "/skills",
    response_model=SkillResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
def api_create_skill(
    payload: CreateSkillRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> SkillResponse:
    source_kind: Literal["custom", "forked"] = "forked" if payload.base_builtin_id else "custom"
    with store.transaction(write=True) as conn:
        rec = _insert_custom_skill(
            conn,
            markdown=payload.markdown,
            name=payload.name,
            category=payload.category,
            description=payload.description,
            aliases=payload.aliases,
            scopes=payload.scopes,
            source_kind=source_kind,
            base_builtin_id=payload.base_builtin_id,
            enabled_global=payload.enabled_global,
        )
    return _record_to_response(rec)


@router.patch(
    "/skills/{skill_id:path}",
    response_model=SkillResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_skill(
    skill_id: str,
    payload: UpdateSkillRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> SkillResponse:
    # Allow toggling global enabled state for built-in style/task skills (content stays read-only)
    builtin_map = {b.id: b for b in load_builtin_skills()}
    if skill_id in builtin_map:
        if any(
            getattr(payload, f) is not None
            for f in ("name", "category", "description", "markdown", "aliases", "scopes")
        ):
            raise WorkspaceError(403, "builtin_readonly", "内置 Skill 原文为只读，请点击「复制并自定义」生成可编辑副本。")
        with store.transaction(write=True) as conn:
            enabled_ids = _get_global_enabled_builtin_ids(conn)
            if payload.enabled_global is True:
                enabled_ids.add(skill_id)
            elif payload.enabled_global is False:
                enabled_ids.discard(skill_id)
            _set_global_enabled_builtin_ids(conn, enabled_ids)
            refreshed = next(s for s in list_all_skills(conn) if s.id == skill_id)
        return _record_to_response(refreshed)

    with store.transaction(write=True) as conn:
        existing = conn.execute(
            "SELECT id, slug, name, category, description, markdown, aliases_json, scopes_json, "
            "warnings_json, enabled_global FROM workspace_skills WHERE id = ?",
            (skill_id,),
        ).fetchone()
        if existing is None:
            raise WorkspaceError(404, "not_found", "未找到指定 Skill。")

        new_md = str(existing["markdown"])
        warnings_json = str(existing["warnings_json"])
        char_count = len(parse_skill_markdown(new_md)["body"])
        if payload.markdown is not None:
            new_md, audit_warnings = audit_skill_content(payload.markdown)
            warnings_json = json.dumps(audit_warnings, ensure_ascii=False)
            char_count = len(parse_skill_markdown(new_md)["body"])

        new_name = (payload.name.strip()[:80] if payload.name is not None else str(existing["name"])) or str(existing["name"])
        new_cat = payload.category if payload.category is not None else str(existing["category"])
        new_desc = payload.description.strip()[:280] if payload.description is not None else str(existing["description"])
        new_aliases = (
            json.dumps(payload.aliases, ensure_ascii=False)
            if payload.aliases is not None
            else str(existing["aliases_json"])
        )
        new_scopes = (
            json.dumps(payload.scopes or ["chat", "exam", "quiz", "report"], ensure_ascii=False)
            if payload.scopes is not None
            else str(existing["scopes_json"])
        )
        new_global = (
            1 if payload.enabled_global else 0
            if payload.enabled_global is not None
            else int(existing["enabled_global"])
        )
        now = utc_now()
        conn.execute(
            "UPDATE workspace_skills SET name = ?, category = ?, description = ?, markdown = ?, "
            "aliases_json = ?, scopes_json = ?, warnings_json = ?, char_count = ?, enabled_global = ?, updated_at = ? "
            "WHERE id = ?",
            (
                new_name,
                new_cat,
                new_desc,
                new_md,
                new_aliases,
                new_scopes,
                warnings_json,
                char_count,
                new_global,
                now,
                skill_id,
            ),
        )
        refreshed = next(s for s in list_all_skills(conn) if s.id == skill_id)
    return _record_to_response(refreshed)


@router.delete(
    "/skills/{skill_id:path}",
    status_code=204,
    dependencies=[Depends(verify_workspace_action)],
)
def api_delete_skill(
    skill_id: str,
    store: WorkspaceStore = Depends(get_workspace),
) -> None:
    if skill_id.startswith("builtin:"):
        raise WorkspaceError(403, "builtin_readonly", "内置 Skill 不可删除。")
    with store.transaction(write=True) as conn:
        res = conn.execute("DELETE FROM workspace_skills WHERE id = ?", (skill_id,))
        if res.rowcount == 0:
            raise WorkspaceError(404, "not_found", "未找到指定 Skill。")
        # Clean up any dangling references in notebook_skill_bindings
        conn.execute(
            "UPDATE notebook_skill_bindings SET primary_skill_id = NULL WHERE primary_skill_id = ?",
            (skill_id,),
        )
        conn.execute(
            "UPDATE notebook_skill_bindings SET secondary_skill_id = NULL WHERE secondary_skill_id = ?",
            (skill_id,),
        )


def _skill_preview_required() -> WorkspaceError:
    return WorkspaceError(409, "skill_preview_changed", "文件与已预览的内容不一致或尚未预览，请重新预览后确认导入。")


def _skill_import_fingerprint(
    source_ref: str, raw_bytes: bytes, *, confirm: bool, expected_sha256: str | None,
) -> str:
    digest = hashlib.sha256(source_ref.encode("utf-8") + b"\x00")
    digest.update(raw_bytes)
    actual = digest.hexdigest()
    if confirm and actual != expected_sha256:
        raise _skill_preview_required()
    return actual


@router.post(
    "/skills/import-upload",
    response_model=ImportPreviewResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_import_skill_upload(
    file: UploadFile = File(...),
    confirm: bool = Form(default=False),
    expected_sha256: str | None = Form(default=None, pattern=SKILL_PREVIEW_HASH_PATTERN),
    store: WorkspaceStore = Depends(get_workspace),
) -> ImportPreviewResponse:
    if confirm and expected_sha256 is None:
        raise _skill_preview_required()
    raw_bytes = await file.read(MAX_SKILL_IMPORT_BYTES + 1)
    if len(raw_bytes) > MAX_SKILL_IMPORT_BYTES:
        raise WorkspaceError(413, "payload_too_large", "Skill 文件不能超过 512 KiB。")
    filename = file.filename or "SKILL.md"
    source_ref = f"upload:{filename}"
    content_sha256 = _skill_import_fingerprint(
        source_ref, raw_bytes, confirm=confirm, expected_sha256=expected_sha256,
    )
    suffix = Path(filename).suffix.lower()

    zip_entries: list[str] | None = None
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                zip_entries = zf.namelist()
                md_candidates = [
                    n for n in zip_entries if Path(n).name.lower() == "skill.md" and not n.startswith("__MACOSX")
                ]
                if not md_candidates:
                    md_candidates = [
                        n for n in zip_entries if n.lower().endswith(".md") and not n.startswith("__MACOSX")
                    ]
                if not md_candidates:
                    raise WorkspaceError(422, "invalid_skill", "压缩包中未找到 SKILL.md 或 Markdown 文件。")
                entry = zf.getinfo(md_candidates[0])
                if entry.file_size > MAX_SKILL_IMPORT_BYTES:
                    raise WorkspaceError(413, "payload_too_large", "压缩包内的 Skill 文件不能超过 512 KiB。")
                with zf.open(entry) as member:
                    markdown_bytes = member.read(MAX_SKILL_IMPORT_BYTES + 1)
                if len(markdown_bytes) > MAX_SKILL_IMPORT_BYTES:
                    raise WorkspaceError(413, "payload_too_large", "压缩包内的 Skill 文件不能超过 512 KiB。")
                md_text = markdown_bytes.decode("utf-8")
        except (zipfile.BadZipFile, RuntimeError) as exc:
            raise WorkspaceError(422, "invalid_skill", "无法解析 ZIP 压缩包。") from exc
        except UnicodeDecodeError as exc:
            raise WorkspaceError(422, "invalid_skill", "SKILL.md 不是合法的 UTF-8 编码。") from exc
    elif suffix in (".md", ".markdown", ".txt", ""):
        try:
            md_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError(422, "invalid_skill", "上传的 Skill 文件不是合法的 UTF-8 文本。") from exc
    else:
        raise WorkspaceError(422, "invalid_skill", "仅支持上传 .md 或包含 SKILL.md 的 .zip 压缩包。")

    cleaned, warnings = audit_skill_content(md_text, zip_entries=zip_entries)
    parsed = parse_skill_markdown(cleaned, fallback_slug=Path(filename).stem)
    preview = {
        "name": parsed["name"],
        "category": parsed["category"],
        "description": parsed["description"],
        "scopes": list(parsed["scopes"]),
        "char_count": len(parsed["body"]),
        "markdown": cleaned,
    }
    if not confirm:
        return ImportPreviewResponse(saved=False, preview=preview, content_sha256=content_sha256, warnings=warnings)

    with store.transaction(write=True) as conn:
        rec = _insert_custom_skill(
            conn,
            markdown=cleaned,
            source_kind="imported",
            source_ref=source_ref,
            warnings=warnings,
            enabled_global=False,
        )
    return ImportPreviewResponse(
        saved=True,
        skill=_record_to_response(rec),
        preview=preview,
        content_sha256=content_sha256,
        warnings=list(rec.warnings),
    )


def _validate_skill_url(url: httpx.URL) -> httpx.URL:
    if url.scheme != "https" or not url.host or url.userinfo:
        raise WorkspaceError(422, "invalid_url", "仅支持不含登录信息的公网 HTTPS 链接导入 Skill。")
    try:
        check_domain(url)
    except WorkspaceError as exc:
        raise WorkspaceError(422, "invalid_url", "仅支持不含登录信息的公网 HTTPS 链接导入 Skill。") from exc
    return url


def _resolve_skill_import_url(raw_url: str) -> httpx.URL:
    url = _validate_skill_url(httpx.URL(raw_url))
    if url.host == "github.com":
        # Standard GitHub repository and blob links resolve to a raw Markdown file.
        parts = [part for part in url.path.split("/") if part]
        if len(parts) >= 5 and parts[2] == "blob":
            raw_path = "/" + "/".join([*parts[:2], *parts[3:]])
            return httpx.URL("https://raw.githubusercontent.com").copy_with(path=raw_path)
        if len(parts) == 2:
            return httpx.URL(f"https://raw.githubusercontent.com/{parts[0]}/{parts[1]}/main/SKILL.md")
    return url


async def _download_skill_markdown(raw_url: str) -> bytes:
    try:
        target = _resolve_skill_import_url(raw_url)
        async with (
            asyncio.timeout(20),
            httpx.AsyncClient(
                timeout=12.0,
                transport=PublicAsyncTransport(),
                trust_env=False,
                follow_redirects=False,
                headers={"Accept": "text/plain, text/markdown;q=0.9", "Accept-Encoding": "identity"},
            ) as client,
        ):
            for _ in range(MAX_SKILL_IMPORT_REDIRECTS + 1):
                async with client.stream("GET", target) as response:
                    if response.next_request is not None:
                        target = _validate_skill_url(response.next_request.url)
                        continue
                    if response.status_code != 200:
                        raise WorkspaceError(
                            502, "fetch_failed",
                            f"远端返回 HTTP {response.status_code}，请确认链接指向有效的 SKILL.md 文件。",
                        )
                    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                        raise WorkspaceError(502, "fetch_failed", "远端 Skill 必须以未压缩的 Markdown 文本返回。")
                    data = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(data) + len(chunk) > MAX_SKILL_IMPORT_BYTES:
                            raise WorkspaceError(413, "payload_too_large", "远端 Skill 文件超过 512 KiB 上限。")
                        data.extend(chunk)
                    return bytes(data)
            raise WorkspaceError(502, "fetch_failed", "远端 Skill 链接跳转次数过多。")
    except httpx.InvalidURL:
        raise WorkspaceError(422, "invalid_url", "远端 Skill 链接格式无效。") from None
    except (httpx.HTTPError, TimeoutError):
        raise WorkspaceError(502, "fetch_failed", "无法从远端下载 Skill，请检查链接和网络连接。") from None


@router.post(
    "/skills/import-url",
    response_model=ImportPreviewResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def api_import_skill_url(
    payload: ImportUrlSkillRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> ImportPreviewResponse:
    if payload.confirm and payload.expected_sha256 is None:
        raise _skill_preview_required()
    raw_bytes = await _download_skill_markdown(payload.url)
    content_sha256 = _skill_import_fingerprint(
        f"url:{payload.url}", raw_bytes, confirm=payload.confirm, expected_sha256=payload.expected_sha256,
    )
    try:
        md_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorkspaceError(422, "invalid_skill", "远端内容不是有效的 UTF-8 Markdown 文本。") from exc

    cleaned, warnings = audit_skill_content(md_text)
    parsed = parse_skill_markdown(cleaned)
    preview = {
        "name": parsed["name"],
        "category": parsed["category"],
        "description": parsed["description"],
        "scopes": list(parsed["scopes"]),
        "char_count": len(parsed["body"]),
        "markdown": cleaned,
    }
    if not payload.confirm:
        return ImportPreviewResponse(saved=False, preview=preview, content_sha256=content_sha256, warnings=warnings)

    with store.transaction(write=True) as conn:
        rec = _insert_custom_skill(
            conn,
            markdown=cleaned,
            source_kind="imported",
            source_ref=payload.url,
            warnings=warnings,
            enabled_global=False,
        )
    return ImportPreviewResponse(
        saved=True,
        skill=_record_to_response(rec),
        preview=preview,
        content_sha256=content_sha256,
        warnings=list(rec.warnings),
    )


@router.get(
    "/notebooks/{notebook_id}/skills",
    response_model=NotebookSkillBindingResponse,
)
def api_get_notebook_skills(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> NotebookSkillBindingResponse:
    nb_id = str(notebook_id)
    with store.transaction(write=True) as conn:
        require_notebook(conn, nb_id)
        binding = ensure_notebook_skill_binding(conn, nb_id)
    return NotebookSkillBindingResponse(**binding)


@router.put(
    "/notebooks/{notebook_id}/skills",
    response_model=NotebookSkillBindingResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def api_update_notebook_skills(
    notebook_id: UUID,
    payload: UpdateNotebookSkillBindingRequest,
    store: WorkspaceStore = Depends(get_workspace),
) -> NotebookSkillBindingResponse:
    nb_id = str(notebook_id)
    with store.transaction(write=True) as conn:
        nb = require_notebook(conn, nb_id)
        if payload.reset_auto:
            binding = ensure_notebook_skill_binding(
                conn,
                nb_id,
                title=str(nb["title"] or ""),
                description=str(nb["description"] or ""),
                force_auto=True,
            )
            return NotebookSkillBindingResponse(**binding)

        current = ensure_notebook_skill_binding(conn, nb_id)
        categories_by_id = {s.id: s.category for s in list_all_skills(conn)}

        discipline_enabled = (
            payload.discipline_enabled
            if payload.discipline_enabled is not None
            else current["discipline_enabled"]
        )
        primary_id = (
            payload.primary_skill_id
            if "primary_skill_id" in payload.model_fields_set
            else current["primary_skill_id"]
        )
        secondary_id = (
            payload.secondary_skill_id
            if "secondary_skill_id" in payload.model_fields_set
            else current["secondary_skill_id"]
        )
        extra_ids = (
            list(dict.fromkeys([x for x in payload.extra_skill_ids if x in categories_by_id]))[:4]
            if payload.extra_skill_ids is not None
            else current["extra_skill_ids"]
        )

        if any(categories_by_id.get(sid) == "discipline" for sid in extra_ids):
            raise WorkspaceError(422, "invalid_skill", "学科指导不能作为增效技能使用。")
        if primary_id and categories_by_id.get(primary_id) != "discipline":
            raise WorkspaceError(422, "invalid_skill", "请选择有效的主学科指导。")
        if secondary_id and categories_by_id.get(secondary_id) != "discipline":
            raise WorkspaceError(422, "invalid_skill", "请选择有效的辅学科指导。")
        if secondary_id and secondary_id == primary_id:
            secondary_id = None

        now = utc_now()
        conn.execute(
            "UPDATE notebook_skill_bindings SET "
            "discipline_enabled = ?, primary_skill_id = ?, secondary_skill_id = ?, "
            "extra_skill_ids_json = ?, user_overridden = 1, updated_at = ? "
            "WHERE notebook_id = ?",
            (
                1 if discipline_enabled else 0,
                primary_id,
                secondary_id,
                json.dumps(extra_ids, ensure_ascii=False),
                now,
                nb_id,
            ),
        )
        updated = ensure_notebook_skill_binding(conn, nb_id)
    return NotebookSkillBindingResponse(**updated)
