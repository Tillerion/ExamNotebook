import { apiFetch as fetch } from "../../cloud/client"
export interface StorageSettingsData {
  path: string
  default_path: string
  previous_path?: string | null
  pending_path?: string | null
  switch_error?: string | null
  max_upload_bytes: number | null
}

export interface PickDirectoryResult {
  path: string | null
}

export type StoragePreviewReason =
  | "direct_empty"
  | "direct_new"
  | "parent_non_empty"
  | "drive_root"
  | "explicit_subdirectory"

export interface StoragePreviewResult {
  path: string
  use_subdirectory: boolean
  current_path: string
  requested_path: string
  reason: StoragePreviewReason
}

export class StorageApiError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = "StorageApiError"
    this.status = status
    this.code = code
  }
}

export const WORKSPACE_ACTION_HEADER = "workspace"
export const STORAGE_ENDPOINT = "/api/v1/settings/storage"
export const STORAGE_PICK_DIRECTORY_ENDPOINT =
  "/api/v1/settings/storage/pick-directory"
export const STORAGE_PREVIEW_ENDPOINT = "/api/v1/settings/storage/preview"

export async function parseStorageError(
  response: Response,
  fallback: string,
): Promise<StorageApiError> {
  try {
    const payload: unknown = await response.json()
    if (payload && typeof payload === "object" && "detail" in payload) {
      const detail = (payload as { detail: unknown }).detail
      if (
        detail &&
        typeof detail === "object" &&
        "message" in detail &&
        typeof (detail as { message: unknown }).message === "string"
      ) {
        const code =
          "code" in detail &&
          typeof (detail as { code: unknown }).code === "string"
            ? (detail as { code: string }).code
            : "request_error"
        return new StorageApiError(
          response.status,
          code,
          (detail as { message: string }).message,
        )
      }
      if (typeof detail === "string" && detail.trim()) {
        return new StorageApiError(
          response.status,
          "request_error",
          detail.trim(),
        )
      }
    }
  } catch {
    // Response body is not valid JSON; fall back to status-based message.
  }
  return new StorageApiError(response.status, "request_error", fallback)
}

export async function fetchStorageSettings(
  signal?: AbortSignal,
): Promise<StorageSettingsData> {
  const response = await fetch(STORAGE_ENDPOINT, {
    method: "GET",
    cache: "no-store",
    signal,
  })
  if (!response.ok) {
    throw await parseStorageError(
      response,
      `读取存储设置失败（HTTP ${response.status}）`,
    )
  }
  return (await response.json()) as StorageSettingsData
}

export async function pickStorageDirectory(
  signal?: AbortSignal,
): Promise<PickDirectoryResult> {
  const response = await fetch(STORAGE_PICK_DIRECTORY_ENDPOINT, {
    method: "POST",
    headers: {
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    signal,
  })
  if (!response.ok) {
    throw await parseStorageError(
      response,
      `打开文件夹选择器失败（HTTP ${response.status}）`,
    )
  }
  return (await response.json()) as PickDirectoryResult
}

export async function runStorageDirectoryAction(action: "open" | "course-files"): Promise<{ path: string }> {
  const response = await fetch(`${STORAGE_ENDPOINT}/${action}`, {
    method: "POST",
    headers: { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER },
  })
  if (!response.ok) throw await parseStorageError(response, "存储操作未完成")
  return response.json()
}

export async function previewStorageMigration(
  request: { path: string; use_subdirectory?: boolean },
  signal?: AbortSignal,
): Promise<StoragePreviewResult> {
  const body: { path: string; use_subdirectory?: boolean } = {
    path: request.path,
  }
  if (typeof request.use_subdirectory === "boolean") {
    body.use_subdirectory = request.use_subdirectory
  }
  const response = await fetch(STORAGE_PREVIEW_ENDPOINT, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    body: JSON.stringify(body),
    signal,
  })
  if (!response.ok) {
    throw await parseStorageError(
      response,
      `目标目录预检失败（HTTP ${response.status}）`,
    )
  }
  return (await response.json()) as StoragePreviewResult
}

export async function migrateStorageDirectory(
  path: string,
  expectedCurrentPath?: string,
  signal?: AbortSignal,
): Promise<StorageSettingsData> {
  const payload: { path: string; expected_current_path?: string } = { path }
  if (typeof expectedCurrentPath === "string" && expectedCurrentPath.trim()) {
    payload.expected_current_path = expectedCurrentPath
  }
  const response = await fetch(STORAGE_ENDPOINT, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
    },
    body: JSON.stringify(payload),
    signal,
  })
  if (!response.ok) {
    throw await parseStorageError(
      response,
      `数据目录迁移失败（HTTP ${response.status}）`,
    )
  }
  return (await response.json()) as StorageSettingsData
}

export function formatByteLimit(bytes: number | null): string {
  if (bytes === null) return "无固定上限"
  const gib = 1024 ** 3
  const mib = 1024 ** 2
  const kib = 1024
  if (bytes >= gib) {
    const value = bytes / gib
    return `${Number.isInteger(value) ? value : value.toFixed(1)} GiB`
  }
  if (bytes >= mib) {
    const value = bytes / mib
    return `${Number.isInteger(value) ? value : value.toFixed(1)} MiB`
  }
  if (bytes >= kib) {
    return `${Math.round(bytes / kib)} KiB`
  }
  return `${bytes} B`
}

export function describePreviewSubdirectory(
  preview: Pick<StoragePreviewResult, "use_subdirectory" | "reason">,
): string | null {
  if (!preview.use_subdirectory) return null
  if (preview.reason === "drive_root") {
    return "磁盘根目录不能直接作为数据目录，将在其下新建 ExamNotebook 子目录。"
  }
  if (preview.reason === "parent_non_empty") {
    return "所选目录已有其他文件，将在其下新建 ExamNotebook 子目录，原有同级文件保持不变。"
  }
  return "将在所选目录下使用 ExamNotebook 子目录作为工作区数据目录。"
}

export type ExistingRequest = { action: "open" | "copy"; source: string; target: string | null }
export type ExistingPreview = {
  source: string; path: string; current_path: string; confirmation: string
  courses: number; version: number; providers: number; keys_readable: number; keys_locked: number
}

export function existingWorkspace(action: "preview", body: ExistingRequest, signal: AbortSignal): Promise<ExistingPreview>
export function existingWorkspace(action: "confirm", body: ExistingRequest & { confirmation: string }): Promise<StorageSettingsData>
export function existingWorkspace(action: "cancel", body: { path: string }): Promise<StorageSettingsData>
export async function existingWorkspace(action: "preview" | "confirm" | "cancel", body: object, signal?: AbortSignal) {
  const url = STORAGE_ENDPOINT + "/existing" + (action === "confirm" ? "" : "/" + action)
  const response = await fetch(url, {
    method: "POST", signal,
    headers: { "Content-Type": "application/json", "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER },
    body: JSON.stringify(body),
  })
  if (!response.ok) throw await parseStorageError(response, "工作区操作未完成，请刷新状态。")
  return response.json()
}
