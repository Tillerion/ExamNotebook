"""Notebook CRUD, archive, restore, and AI course overview generation routes."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictStr,
    field_validator,
    model_validator,
)

from .common import WorkspaceError, get_workspace, utc_now, verify_workspace_action
from .db import WorkspaceStore
from .skills import ensure_notebook_skill_binding
from .sources import OBSIDIAN_SOURCE_VISIBLE_SQL

MAX_TITLE_LENGTH = 120
MAX_DESCRIPTION_LENGTH = 2000
MAX_SUBJECT_CATEGORY_LENGTH = 40
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_NOTEBOOK_SELECT_COLS = (
    "id, title, description, subject_category, exam_date, archived, created_at, updated_at"
)

router = APIRouter(tags=["notebooks"])


def _validate_title(value: str) -> str:
    if "\x00" in value:
        raise ValueError("课程标题包含非法空字符。")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("课程标题不能为空。")
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise ValueError(f"课程标题长度不能超过 {MAX_TITLE_LENGTH} 个字符。")
    return cleaned


def _validate_description(value: str) -> str:
    if "\x00" in value:
        raise ValueError("课程描述包含非法空字符。")
    if len(value) > MAX_DESCRIPTION_LENGTH:
        raise ValueError(f"课程描述长度不能超过 {MAX_DESCRIPTION_LENGTH} 个字符。")
    return value


def _validate_subject_category(value: str) -> str:
    if "\x00" in value:
        raise ValueError("学科分类包含非法空字符。")
    cleaned = value.strip()
    if len(cleaned) > MAX_SUBJECT_CATEGORY_LENGTH:
        raise ValueError(f"学科分类不能超过 {MAX_SUBJECT_CATEGORY_LENGTH} 个字符。")
    return cleaned


def _validate_exam_date(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        return ""
    if not _DATE_RE.match(cleaned):
        raise ValueError("考试日期格式应为 YYYY-MM-DD。")
    return cleaned


class NotebookResponse(BaseModel):
    """Serialized notebook resource."""

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    description: str
    subject_category: str = ""
    exam_date: str = ""
    archived: bool
    created_at: str
    updated_at: str


class NotebookCreate(BaseModel):
    """Payload for creating a new notebook."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: StrictStr
    description: StrictStr = ""
    subject_category: StrictStr = ""
    exam_date: StrictStr = ""

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return _validate_title(value)

    @field_validator("description")
    @classmethod
    def check_description(cls, value: str) -> str:
        return _validate_description(value)

    @field_validator("subject_category")
    @classmethod
    def check_subject_category(cls, value: str) -> str:
        return _validate_subject_category(value)

    @field_validator("exam_date")
    @classmethod
    def check_exam_date(cls, value: str) -> str:
        return _validate_exam_date(value)


class NotebookUpdate(BaseModel):
    """Partial update payload for editing, archiving, or restoring a notebook."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: StrictStr | None = None
    description: StrictStr | None = None
    subject_category: StrictStr | None = None
    exam_date: StrictStr | None = None
    archived: StrictBool | None = None

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_title(value)

    @field_validator("description")
    @classmethod
    def check_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_description(value)

    @field_validator("subject_category")
    @classmethod
    def check_subject_category(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_subject_category(value)

    @field_validator("exam_date")
    @classmethod
    def check_exam_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_exam_date(value)

    @model_validator(mode="after")
    def check_non_empty_and_non_null(self) -> NotebookUpdate:
        if not self.model_fields_set:
            raise ValueError("至少需要提供一个要更新的字段。")
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"字段 {field_name} 不能为 null。")
        return self


def _row_to_notebook(row: sqlite3.Row) -> NotebookResponse:
    keys = row.keys()
    return NotebookResponse(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        subject_category=str(row["subject_category"]) if "subject_category" in keys else "",
        exam_date=str(row["exam_date"]) if "exam_date" in keys else "",
        archived=bool(row["archived"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.get("/notebooks", response_model=list[NotebookResponse])
def list_notebooks(
    archived: bool = False,
    store: WorkspaceStore = Depends(get_workspace),
) -> list[NotebookResponse]:
    with store.transaction(write=False) as conn:
        rows = conn.execute(
            f"SELECT {_NOTEBOOK_SELECT_COLS} "
            "FROM notebooks WHERE archived = ? ORDER BY updated_at DESC, id ASC",
            (1 if archived else 0,),
        ).fetchall()
    return [_row_to_notebook(row) for row in rows]


@router.post(
    "/notebooks",
    response_model=NotebookResponse,
    status_code=201,
    dependencies=[Depends(verify_workspace_action)],
)
def create_notebook(
    payload: NotebookCreate,
    store: WorkspaceStore = Depends(get_workspace),
) -> NotebookResponse:
    notebook_id = str(uuid.uuid4())
    with store.transaction(write=True) as conn:
        now = utc_now()
        conn.execute(
            "INSERT INTO notebooks "
            "(id, title, description, subject_category, exam_date, archived, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            (
                notebook_id,
                payload.title,
                payload.description,
                payload.subject_category,
                payload.exam_date,
                now,
                now,
            ),
        )
        ensure_notebook_skill_binding(
            conn,
            notebook_id,
            title=payload.title,
            description=payload.description,
        )
        row = conn.execute(
            f"SELECT {_NOTEBOOK_SELECT_COLS} FROM notebooks WHERE id = ?",
            (notebook_id,),
        ).fetchone()
    return _row_to_notebook(row)


@router.get("/notebooks/{notebook_id}", response_model=NotebookResponse)
def get_notebook(
    notebook_id: UUID,
    store: WorkspaceStore = Depends(get_workspace),
) -> NotebookResponse:
    nb_id = str(notebook_id)
    with store.transaction(write=False) as conn:
        row = conn.execute(
            f"SELECT {_NOTEBOOK_SELECT_COLS} FROM notebooks WHERE id = ?",
            (nb_id,),
        ).fetchone()
    if row is None:
        raise WorkspaceError(404, "not_found", "课程不存在。")
    return _row_to_notebook(row)


@router.patch(
    "/notebooks/{notebook_id}",
    response_model=NotebookResponse,
    dependencies=[Depends(verify_workspace_action)],
)
def update_notebook(
    notebook_id: UUID,
    payload: NotebookUpdate,
    store: WorkspaceStore = Depends(get_workspace),
) -> NotebookResponse:
    nb_id = str(notebook_id)
    with store.transaction(write=True) as conn:
        now = utc_now()
        existing = conn.execute(
            f"SELECT {_NOTEBOOK_SELECT_COLS} FROM notebooks WHERE id = ?",
            (nb_id,),
        ).fetchone()
        if existing is None:
            raise WorkspaceError(404, "not_found", "课程不存在。")

        assignments: list[str] = []
        params: list[object] = []
        if "title" in payload.model_fields_set:
            assignments.append("title = ?")
            params.append(payload.title)
        if "description" in payload.model_fields_set:
            assignments.append("description = ?")
            params.append(payload.description)
        if "subject_category" in payload.model_fields_set:
            assignments.append("subject_category = ?")
            params.append(payload.subject_category)
        if "exam_date" in payload.model_fields_set:
            assignments.append("exam_date = ?")
            params.append(payload.exam_date)
        if "archived" in payload.model_fields_set:
            assignments.append("archived = ?")
            params.append(1 if payload.archived else 0)
        assignments.append("updated_at = ?")
        params.append(now)
        params.append(nb_id)

        conn.execute(
            f"UPDATE notebooks SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
        updated = conn.execute(
            f"SELECT {_NOTEBOOK_SELECT_COLS} FROM notebooks WHERE id = ?",
            (nb_id,),
        ).fetchone()
        if "title" in payload.model_fields_set or "description" in payload.model_fields_set:
            binding_row = conn.execute(
                "SELECT user_overridden FROM notebook_skill_bindings WHERE notebook_id = ?",
                (nb_id,),
            ).fetchone()
            if binding_row is None or not bool(binding_row["user_overridden"]):
                ensure_notebook_skill_binding(
                    conn,
                    nb_id,
                    title=str(updated["title"] or ""),
                    description=str(updated["description"] or ""),
                    force_auto=True,
                )
    return _row_to_notebook(updated)


def _infer_subject_fallback(title: str, filenames: list[str], snippet: str) -> str:
    corpus = f"{title} {' '.join(filenames)} {snippet}".lower()
    rules = (
        ("经济学", ("经济", "宏观", "微观", "金融", "计量", "货币", "弹性", "供给", "需求", "市场失灵")),
        ("计算机", ("算法", "数据结构", "操作系统", "计算机", "网络", "数据库", "python", "c++", "java", "编译", "深度学习", "机器学习")),
        ("数学", ("微积分", "线性代数", "概率", "数理统计", "离散数学", "矩阵", "微分方程", "高数")),
        ("物理与工程", ("力学", "电磁", "热力学", "量子", "信号与系统", "电路", "自动控制", "傅里叶")),
        ("法学", ("民法", "刑法", "宪法", "行政法", "法理", "合同法", "诉讼")),
        ("医学与生物", ("解剖", "生理", "病理", "药理", "分子生物", "细胞", "临床")),
        ("语言与人文", ("英语", "日语", "文学", "历史", "哲学", "政治", "考研英语", "雅思", "托福")),
    )
    for label, keywords in rules:
        if any(kw in corpus for kw in keywords):
            return label
    return "综合学科"


def _parse_overview_json(text: str) -> dict[str, object]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


@router.post(
    "/notebooks/{notebook_id}/overview/generate",
    response_model=NotebookResponse,
    dependencies=[Depends(verify_workspace_action)],
)
async def generate_notebook_overview(
    notebook_id: UUID,
    response: Response,
    store: WorkspaceStore = Depends(get_workspace),
) -> NotebookResponse:
    """Auto-generate concise course description & inferred subject category from uploaded sources."""
    from .. import subscription as _sub
    from .forge.llm_bridge import (
        call_forge_llm_with_runtime,
        is_fatal_auth_error,
        require_commit_login,
        resolve_forge_provider_runtime,
        verify_subscription_commit_login,
    )

    nb_id = str(notebook_id)
    with store.transaction(write=False) as conn:
        nb = conn.execute(
            f"SELECT {_NOTEBOOK_SELECT_COLS} FROM notebooks WHERE id = ?",
            (nb_id,),
        ).fetchone()
        if nb is None:
            raise WorkspaceError(404, "not_found", "课程不存在。")

        source_rows = conn.execute(
            "SELECT id, filename, kind, index_status "
            f"FROM sources AS s WHERE s.notebook_id = ? AND {OBSIDIAN_SOURCE_VISIBLE_SQL} "
            "ORDER BY s.created_at DESC LIMIT 30",
            (nb_id,),
        ).fetchall()
        chunk_rows = conn.execute(
            "SELECT s.filename, c.text "
            "FROM source_chunks c "
            "JOIN sources s ON s.id = c.source_id AND s.notebook_id = c.notebook_id "
            f"WHERE c.notebook_id = ? AND c.ordinal <= 3 AND {OBSIDIAN_SOURCE_VISIBLE_SQL} "
            "ORDER BY s.created_at DESC, c.ordinal ASC LIMIT 16",
            (nb_id,),
        ).fetchall()

        runtime = None
        try:
            runtime = resolve_forge_provider_runtime(conn)
        except Exception:
            runtime = None

    title = str(nb["title"])
    filenames = [str(r["filename"]) for r in source_rows]
    if not filenames:
        raise WorkspaceError(
            400,
            "no_sources_for_overview",
            "当前课程尚未上传任何学习资料，请先导入教材、讲义或笔记后再自动生成简介。",
        )

    excerpt_parts: list[str] = []
    used = 0
    for ch in chunk_rows:
        piece = f"【{ch['filename']}】{str(ch['text']).strip()[:320]}"
        if used + len(piece) > 3600:
            break
        excerpt_parts.append(piece)
        used += len(piece)
    joined_excerpt = "\n".join(excerpt_parts)

    generated_desc = ""
    generated_cat = ""
    overview_source = "fallback"
    llm_res = None
    expected_sub_login = None

    if runtime is not None:
        if runtime.kind == "codex_siwc":
            try:
                expected_sub_login = _sub.current_request_login()
            except _sub.AuthorizationRequired as exc:
                raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
        schema = {
            "type": "object",
            "properties": {
                "description": {"type": "string"},
                "subject_category": {"type": "string"},
            },
            "required": ["description", "subject_category"],
            "additionalProperties": False,
        }
        sys_prompt = (
            "你是课程知识整理助手。根据提供的课程名称与资料清单/正文节选，"
            "生成一段 2~3 句、约 80~160 字的精炼中文课程简介（涵盖核心知识范围、主要参考资料与备考重点），"
            "并给出一个简短的学科分类标签（如：经济学、计算机、数学、物理与工程、法学、医学与生物、语言与人文、管理学等，不超过 10 字）。"
            "严格输出 JSON，不要虚构未出现在资料中的内容。"
        )
        user_prompt = (
            f"课程名称：{title}\n"
            f"已上传资料（共 {len(filenames)} 份）：{', '.join(filenames[:15])}\n\n"
            f"资料节选：\n{joined_excerpt or '（暂无索引正文，请依据课程名称与资料文件名概括）'}"
        )
        try:
            llm_res = await call_forge_llm_with_runtime(
                runtime,
                system_instructions=sys_prompt,
                user_prompt=user_prompt,
                json_schema=schema,
                schema_name="course_overview_summary",
                timeout_seconds=90.0,
            )
            parsed = _parse_overview_json(llm_res.text)
            generated_desc = str(parsed.get("description") or "").strip()[:MAX_DESCRIPTION_LENGTH]
            generated_cat = str(parsed.get("subject_category") or "").strip()[:MAX_SUBJECT_CATEGORY_LENGTH]
            if generated_desc:
                overview_source = "ai"
        except _sub.AuthorizationRequired as exc:
            raise WorkspaceError(401, "provider_authorization_required", str(exc)) from exc
        except Exception as exc:
            if is_fatal_auth_error(exc):
                raise
            if expected_sub_login is not None:
                verify_subscription_commit_login(expected_sub_login)
            generated_desc = ""

    if not generated_desc:
        generated_cat = generated_cat or _infer_subject_fallback(title, filenames, joined_excerpt)
        top_files = "、".join(filenames[:4])
        more_hint = f"等 {len(filenames)} 份课程资料" if len(filenames) > 4 else f"（共 {len(filenames)} 份资料）"
        generated_desc = (
            f"本课程围绕「{title}」展开，归属{generated_cat}方向，已汇集 {top_files}{more_hint}，"
            "支持结合原件进行溯源问答、模拟命题、交互测验、FSRS 闪卡与思维导图复习。"
        )
    if not generated_cat:
        generated_cat = _infer_subject_fallback(title, filenames, joined_excerpt)

    response.headers["X-Overview-Source"] = overview_source

    now = utc_now()
    with store.transaction(write=True) as conn:
        require_commit_login(llm_res)
        if expected_sub_login is not None:
            verify_subscription_commit_login(expected_sub_login)
        conn.execute(
            "UPDATE notebooks "
            "SET description = ?, subject_category = ?, updated_at = ? "
            "WHERE id = ?",
            (generated_desc, generated_cat, now, nb_id),
        )
        updated = conn.execute(
            f"SELECT {_NOTEBOOK_SELECT_COLS} FROM notebooks WHERE id = ?",
            (nb_id,),
        ).fetchone()
    return _row_to_notebook(updated)
