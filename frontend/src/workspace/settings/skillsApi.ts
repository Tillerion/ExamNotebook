import { supports, apiFetch as fetch } from "../../cloud/client"
export type SkillCategory = "discipline" | "style" | "task"
export type SkillScope = "chat" | "exam" | "quiz" | "report" | "html"
export type SkillSourceKind = "builtin" | "custom" | "imported" | "forked"

export interface SkillItem {
  id: string
  slug: string
  name: string
  category: SkillCategory
  icon: string
  description: string
  markdown: string
  aliases: string[]
  scopes: SkillScope[]
  source_kind: SkillSourceKind
  source_ref: string | null
  base_builtin_id: string | null
  warnings: string[]
  char_count: number
  enabled_global: boolean
  created_at: string
  updated_at: string
}

export interface NotebookSkillBinding {
  notebook_id: string
  discipline_enabled: boolean
  primary_skill_id: string | null
  secondary_skill_id: string | null
  extra_skill_ids: string[]
  user_overridden: boolean
  auto_matched_reason: string
  updated_at: string
}

export interface SkillImportPreview {
  content_sha256: string
  saved: boolean
  skill: SkillItem | null
  preview: {
    name: string
    category: SkillCategory
    description: string
    scopes: SkillScope[]
    char_count: number
    markdown: string
  }
  warnings: string[]
}

export const SKILLS_CHANGED_EVENT = "examnotebook:skills-changed"

export function notifySkillsChanged(notebookId?: string) {
  if (typeof window !== "undefined") {
    window.dispatchEvent(
      new CustomEvent(SKILLS_CHANGED_EVENT, { detail: { notebookId } }),
    )
  }
}

async function parseErr(response: Response, fallback: string): Promise<Error> {
  try {
    const body = (await response.json()) as {
      detail?: string | { message?: string }
      error?: { message?: string }
    }
    if (typeof body?.error?.message === "string" && body.error.message.trim()) {
      return new Error(body.error.message)
    }
    const detail = typeof body?.detail === "string" ? body.detail : body?.detail?.message
    if (typeof detail === "string" && detail.trim()) {
      return new Error(detail)
    }
  } catch {
    // ignore
  }
  return new Error(`${fallback}（HTTP ${response.status}）`)
}

export async function listSkills(signal?: AbortSignal): Promise<SkillItem[]> {
  if (!supports("skills")) return []
  const res = await fetch("/api/v1/skills", {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!res.ok) throw await parseErr(res, "加载技能库失败")
  return (await res.json()) as SkillItem[]
}

export async function createSkill(input: {
  name?: string
  category?: SkillCategory
  description?: string
  markdown: string
  aliases?: string[]
  scopes?: SkillScope[]
  base_builtin_id?: string | null
  enabled_global?: boolean
}): Promise<SkillItem> {
  const res = await fetch("/api/v1/skills", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify(input),
    credentials: "same-origin",
  })
  if (!res.ok) throw await parseErr(res, "创建 Skill 失败")
  const item = (await res.json()) as SkillItem
  notifySkillsChanged()
  return item
}

export async function updateSkill(
  skillId: string,
  patch: {
    name?: string
    category?: SkillCategory
    description?: string
    markdown?: string
    aliases?: string[]
    scopes?: SkillScope[]
    enabled_global?: boolean
  },
): Promise<SkillItem> {
  const res = await fetch(`/api/v1/skills/${encodeURIComponent(skillId)}`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify(patch),
    credentials: "same-origin",
  })
  if (!res.ok) throw await parseErr(res, "更新 Skill 失败")
  const item = (await res.json()) as SkillItem
  notifySkillsChanged()
  return item
}

export async function deleteSkill(skillId: string): Promise<void> {
  const res = await fetch(`/api/v1/skills/${encodeURIComponent(skillId)}`, {
    method: "DELETE",
    headers: { "X-ExamNotebook-Action": "workspace" },
    credentials: "same-origin",
  })
  if (!res.ok) throw await parseErr(res, "删除 Skill 失败")
  notifySkillsChanged()
}

export async function importSkillUpload(
  file: File,
  confirm: boolean,
  expectedSha256?: string,
): Promise<SkillImportPreview> {
  const form = new FormData()
  form.append("file", file)
  form.append("confirm", confirm ? "true" : "false")
  if (expectedSha256) form.append("expected_sha256", expectedSha256)
  const res = await fetch("/api/v1/skills/import-upload", {
    method: "POST",
    headers: { "X-ExamNotebook-Action": "workspace" },
    body: form,
    credentials: "same-origin",
  })
  if (!res.ok) throw await parseErr(res, "上传解析 Skill 失败")
  const data = (await res.json()) as SkillImportPreview
  if (data.saved) notifySkillsChanged()
  return data
}

export async function importSkillUrl(
  url: string,
  confirm: boolean,
  expectedSha256?: string,
): Promise<SkillImportPreview> {
  const res = await fetch("/api/v1/skills/import-url", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify({ url, confirm, expected_sha256: expectedSha256 }),
    credentials: "same-origin",
  })
  if (!res.ok) throw await parseErr(res, "从链接拉取 Skill 失败")
  const data = (await res.json()) as SkillImportPreview
  if (data.saved) notifySkillsChanged()
  return data
}

export async function getNotebookSkills(
  notebookId: string,
  signal?: AbortSignal,
): Promise<NotebookSkillBinding> {
  if (!supports("skills")) return {
    notebook_id: notebookId, discipline_enabled: false, primary_skill_id: null,
    secondary_skill_id: null, extra_skill_ids: [], user_overridden: false,
    auto_matched_reason: "", updated_at: "",
  }
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/skills`,
    {
      signal,
      cache: "no-store",
      credentials: "same-origin",
    },
  )
  if (!res.ok) throw await parseErr(res, "读取课程技能绑定失败")
  return (await res.json()) as NotebookSkillBinding
}

export async function updateNotebookSkills(
  notebookId: string,
  patch: {
    discipline_enabled?: boolean
    primary_skill_id?: string | null
    secondary_skill_id?: string | null
    extra_skill_ids?: string[]
    reset_auto?: boolean
  },
): Promise<NotebookSkillBinding> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/skills`,
    {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
        "X-ExamNotebook-Action": "workspace",
      },
      body: JSON.stringify(patch),
      credentials: "same-origin",
    },
  )
  if (!res.ok) throw await parseErr(res, "更新课程技能绑定失败")
  const data = (await res.json()) as NotebookSkillBinding
  notifySkillsChanged(notebookId)
  return data
}
