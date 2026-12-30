import { fetchWithMessage as fetch } from "../networkError"
import { parseStorageError, WORKSPACE_ACTION_HEADER } from "../settings/storageApi"

export interface ObsidianVaultItem {
  id: string
  name: string
  root_path: string
  default_sync_subdir: string
  enabled: boolean
  exists: boolean
  is_obsidian_vault: boolean
  note_count: number
  bound_courses_count: number
  created_at: string
  updated_at: string
}

export interface ObsidianVaultListResponse {
  vaults: ObsidianVaultItem[]
  default_sync_modules: Record<string, boolean>
  sync_module_labels: Record<string, string>
}

export interface ObsidianVaultStructure {
  vault_id: string
  vault_name: string
  total_notes: number
  folders: string[]
  tags: Array<{ tag: string; count: number }>
  notes: string[]
}

export type ObsidianMountMode = "folder" | "tag" | "moc"
export type ObsidianMistakeGranularity = "per_item" | "by_topic"

export interface ObsidianMountedNoteItem {
  source_id: string
  rel_path: string
  obsidian_uri: string
  updated_at: string
}

export interface ObsidianCourseBinding {
  notebook_id: string
  vault_id: string
  vault_name: string
  vault_root_path: string
  vault_enabled: boolean
  mount_mode: ObsidianMountMode
  mount_value: string
  mount_enabled: boolean
  sync_target_subdir: string
  effective_sync_subdir: string
  auto_sync: boolean
  copy_originals: boolean
  mistake_granularity: ObsidianMistakeGranularity
  sync_modules: Record<string, boolean>
  mounted_count: number
  mounted_notes: ObsidianMountedNoteItem[]
  last_mount_scan_at: string | null
  last_sync_at: string | null
  updated_at: string
}

export interface ObsidianMountScanResult {
  mount_enabled: boolean
  scan_complete?: boolean
  matched_count: number
  added: number
  updated: number
  unchanged: number
  removed: number
  warnings: string[]
  scanned_at: string
}

export interface ObsidianSyncPreviewItem {
  module_kind: string
  artifact_key: string
  rel_path: string
  status: "create" | "update" | "unchanged" | "conflict_unmanaged"
  preserves_user_notes: boolean
}

export interface ObsidianSyncPreviewResponse {
  vault_id: string
  vault_name: string
  target_subdir: string
  copy_originals: boolean
  mistake_granularity: ObsidianMistakeGranularity
  sync_modules: Record<string, boolean>
  counts: {
    create: number
    update: number
    unchanged: number
    conflict_unmanaged: number
  }
  preserved_user_notes_count: number
  total_items: number
  synced_at?: string
  items: ObsidianSyncPreviewItem[]
}

const WRITE_HEADERS: Record<string, string> = {
  "Content-Type": "application/json",
  "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
}

async function parseJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    throw await parseStorageError(res, `请求失败（HTTP ${res.status}）`)
  }
  return (await res.json()) as T
}

export async function listObsidianVaults(): Promise<ObsidianVaultListResponse> {
  const res = await fetch("/api/v1/obsidian/vaults", { credentials: "same-origin" })
  return parseJson<ObsidianVaultListResponse>(res)
}

export async function pickObsidianVaultDirectory(): Promise<string | null> {
  const res = await fetch("/api/v1/obsidian/vaults/pick-directory", {
    method: "POST",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
    body: "{}",
  })
  const data = await parseJson<{ path: string | null }>(res)
  return data.path
}

export async function createObsidianVault(payload: {
  name?: string
  root_path: string
  default_sync_subdir?: string
}): Promise<ObsidianVaultItem> {
  const res = await fetch("/api/v1/obsidian/vaults", {
    method: "POST",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
    body: JSON.stringify(payload),
  })
  return parseJson<ObsidianVaultItem>(res)
}

export async function patchObsidianVault(
  vaultId: string,
  payload: { name?: string; default_sync_subdir?: string; enabled?: boolean },
): Promise<ObsidianVaultItem> {
  const res = await fetch(`/api/v1/obsidian/vaults/${encodeURIComponent(vaultId)}`, {
    method: "PATCH",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
    body: JSON.stringify(payload),
  })
  return parseJson<ObsidianVaultItem>(res)
}

export async function deleteObsidianVault(
  vaultId: string,
): Promise<{ deleted: boolean; removed_live_sources: number }> {
  const res = await fetch(`/api/v1/obsidian/vaults/${encodeURIComponent(vaultId)}`, {
    method: "DELETE",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
  })
  return parseJson<{ deleted: boolean; removed_live_sources: number }>(res)
}

export async function getObsidianVaultStructure(vaultId: string): Promise<ObsidianVaultStructure> {
  const res = await fetch(`/api/v1/obsidian/vaults/${encodeURIComponent(vaultId)}/structure`, {
    credentials: "same-origin",
  })
  return parseJson<ObsidianVaultStructure>(res)
}

export async function getCourseObsidianBinding(notebookId: string): Promise<{
  binding: ObsidianCourseBinding | null
  default_sync_modules: Record<string, boolean>
  sync_module_labels: Record<string, string>
}> {
  const res = await fetch(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/obsidian/binding`, {
    credentials: "same-origin",
  })
  return parseJson(res)
}

export async function upsertCourseObsidianBinding(
  notebookId: string,
  payload: {
    vault_id: string
    mount_mode: ObsidianMountMode
    mount_value: string
    mount_enabled: boolean
    sync_target_subdir: string
    auto_sync: boolean
    copy_originals: boolean
    mistake_granularity: ObsidianMistakeGranularity
    sync_modules: Record<string, boolean>
    scan_now?: boolean
    base_updated_at?: string | null
  },
): Promise<{ binding: ObsidianCourseBinding; scan: ObsidianMountScanResult | null }> {
  const res = await fetch(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/obsidian/binding`, {
    method: "PUT",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
    body: JSON.stringify(payload),
  })
  return parseJson(res)
}

export async function deleteCourseObsidianBinding(
  notebookId: string,
): Promise<{ unbound: boolean; removed_live_sources: number }> {
  const res = await fetch(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/obsidian/binding`, {
    method: "DELETE",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
  })
  return parseJson(res)
}

export async function scanCourseObsidianMount(
  notebookId: string,
): Promise<{ scan: ObsidianMountScanResult; binding: ObsidianCourseBinding }> {
  const res = await fetch(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/obsidian/mount/scan`, {
    method: "POST",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
    body: "{}",
  })
  return parseJson(res)
}

export async function previewCourseObsidianSync(
  notebookId: string,
  overrides?: {
    vault_id?: string
    sync_target_subdir?: string
    copy_originals?: boolean
    mistake_granularity?: ObsidianMistakeGranularity
    sync_modules?: Record<string, boolean>
  },
): Promise<ObsidianSyncPreviewResponse> {
  const res = await fetch(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/obsidian/sync/preview`, {
    method: "POST",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
    body: JSON.stringify(overrides ?? {}),
  })
  return parseJson(res)
}

export async function runCourseObsidianSync(
  notebookId: string,
  overrides?: {
    vault_id?: string
    base_updated_at?: string
    sync_target_subdir?: string
    copy_originals?: boolean
    mistake_granularity?: ObsidianMistakeGranularity
    sync_modules?: Record<string, boolean>
  },
): Promise<{ sync: ObsidianSyncPreviewResponse; binding: ObsidianCourseBinding }> {
  const res = await fetch(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/obsidian/sync/run`, {
    method: "POST",
    credentials: "same-origin",
    headers: WRITE_HEADERS,
    body: JSON.stringify(overrides ?? {}),
  })
  return parseJson(res)
}
