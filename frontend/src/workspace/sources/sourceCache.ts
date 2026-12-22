import { storageKey, storage as scopedStorage } from "../../cloud/client"
import { sortSources } from "./formatters"
import type { SourceFolder, SourceItem } from "./types"

export const SOURCES_UPDATED_EVENT = "examnotebook:sources-updated"

const notebookCache = new Map<string, SourceItem[]>()
const folderCache = new Map<string, SourceFolder[]>()
const listeners = new Map<string, Set<() => void>>()
const folderListeners = new Map<string, Set<() => void>>()
const latestUploadVersion = new Map<string, number>()
const appliedSnapshotVersion = new Map<string, number>()
let versionCounter = 0
let globalFloorVersion = 0

function nextVersion(): number {
  versionCounter += 1
  return versionCounter
}

export function beginSourcesListFetch(): number {
  return nextVersion()
}

function notify(notebookId: string): void {
  const set = listeners.get(notebookId)
  if (!set) return
  for (const listener of set) {
    listener()
  }
}

export function getCachedSources(notebookId: string): SourceItem[] | undefined {
  return notebookCache.get(notebookId)
}

export function findCachedSource(
  notebookId: string,
  sourceId: string | null,
): SourceItem | undefined {
  if (!notebookId || !sourceId) return undefined
  const list = notebookCache.get(notebookId)
  if (!list) return undefined
  return list.find(
    (item) => item.id === sourceId && item.notebook_id === notebookId,
  )
}

export function setCachedSources(
  notebookId: string,
  items: readonly SourceItem[],
  options?: { snapshotVersion?: number },
): SourceItem[] {
  const snapshotVersion = options?.snapshotVersion
  const minAccepted = Math.max(
    globalFloorVersion,
    appliedSnapshotVersion.get(notebookId) ?? 0,
  )

  if (snapshotVersion !== undefined && snapshotVersion < minAccepted) {
    return notebookCache.get(notebookId) ?? []
  }

  const mergedById = new Map<string, SourceItem>()
  const uploadVersion = latestUploadVersion.get(notebookId) ?? 0
  const shouldPreserveUploadedRows =
    uploadVersion > 0 &&
    (snapshotVersion === undefined || snapshotVersion < uploadVersion)

  if (shouldPreserveUploadedRows) {
    for (const existing of notebookCache.get(notebookId) ?? []) {
      if (existing.notebook_id === notebookId) {
        mergedById.set(existing.id, existing)
      }
    }
  }

  for (const item of items) {
    if (item.notebook_id === notebookId) {
      mergedById.set(item.id, item)
    }
  }

  const appliedVersion =
    snapshotVersion !== undefined ? snapshotVersion : nextVersion()
  appliedSnapshotVersion.set(
    notebookId,
    Math.max(appliedSnapshotVersion.get(notebookId) ?? 0, appliedVersion),
  )

  const scoped = sortSources([...mergedById.values()])
  notebookCache.set(notebookId, scoped)
  notify(notebookId)
  return scoped
}

export function upsertCachedSource(
  notebookId: string,
  item: SourceItem,
): SourceItem[] {
  if (item.notebook_id !== notebookId) {
    return notebookCache.get(notebookId) ?? []
  }
  latestUploadVersion.set(notebookId, nextVersion())
  const existing = notebookCache.get(notebookId) ?? []
  const next = sortSources([
    item,
    ...existing.filter((entry) => entry.id !== item.id),
  ])
  notebookCache.set(notebookId, next)
  notify(notebookId)
  return next
}

export function removeCachedSource(
  notebookId: string,
  sourceId: string,
): SourceItem[] {
  appliedSnapshotVersion.set(notebookId, nextVersion())
  const existing = notebookCache.get(notebookId)
  if (!existing) {
    notify(notebookId)
    return []
  }
  const next = existing.filter(
    (entry) => entry.id !== sourceId && entry.notebook_id === notebookId,
  )
  notebookCache.set(notebookId, next)
  notify(notebookId)
  return next
}

export function invalidateCachedSources(notebookId: string): void {
  appliedSnapshotVersion.set(notebookId, nextVersion())
  latestUploadVersion.delete(notebookId)
  notebookCache.delete(notebookId)
  notify(notebookId)
}

export function clearAllSourceCache(): void {
  globalFloorVersion = nextVersion()
  latestUploadVersion.clear()
  appliedSnapshotVersion.clear()
  const keys = [...notebookCache.keys()]
  notebookCache.clear()
  const folderKeys = [...folderCache.keys()]
  folderCache.clear()
  for (const key of keys) {
    notify(key)
  }
  for (const key of folderKeys) {
    notifyFolders(key)
  }
}

function notifyFolders(notebookId: string): void {
  const set = folderListeners.get(notebookId)
  if (!set) return
  for (const listener of set) {
    listener()
  }
}

export function getCachedSourceFolders(
  notebookId: string,
): SourceFolder[] | undefined {
  return folderCache.get(notebookId)
}

export function setCachedSourceFolders(
  notebookId: string,
  folders: readonly SourceFolder[],
): SourceFolder[] {
  const scoped = folders.filter((f) => f && f.notebook_id === notebookId)
  folderCache.set(notebookId, scoped)
  notifyFolders(notebookId)
  return scoped
}

export function subscribeSourceFoldersCache(
  notebookId: string,
  listener: () => void,
): () => void {
  let set = folderListeners.get(notebookId)
  if (!set) {
    set = new Set()
    folderListeners.set(notebookId, set)
  }
  set.add(listener)
  return () => {
    const current = folderListeners.get(notebookId)
    if (!current) return
    current.delete(listener)
    if (current.size === 0) {
      folderListeners.delete(notebookId)
    }
  }
}

const VAULT_CHANGE = "examnotebook:obsidian-vault-change"

function refreshVaultSources(removedVaultId?: string): void {
  if (removedVaultId) {
    // Prune open readers before requesting a fresh list. A failed GET must
    // not leave a detached mirror on screen or remove unrelated uploads.
    globalFloorVersion = nextVersion()
    for (const [notebookId, items] of notebookCache) {
      const kept = items.filter((item) => item.obsidian_link?.vault_id !== removedVaultId)
      if (kept.length !== items.length) {
        setCachedSources(notebookId, kept, { snapshotVersion: nextVersion() })
      }
    }
  } else {
    clearAllSourceCache()
  }
  dispatchSourcesUpdated()
}

export function notifyVaultChange(removedVaultId?: string): void {
  refreshVaultSources(removedVaultId)
  try {
    // Only an opaque ID or a refresh signal, never a path, title or document.
    scopedStorage("localStorage").setItem(VAULT_CHANGE, removedVaultId ?? "refresh")
    scopedStorage("localStorage").removeItem(VAULT_CHANGE)
  } catch {
    // Local updates still work when browser storage is unavailable.
  }
}

const COURSE_MOUNT_CHANGE = "examnotebook:obsidian-course-mount"

function refreshCourseMount(notebookId: string, removedVaultId: string): void {
  const version = nextVersion()
  appliedSnapshotVersion.set(notebookId, version)
  const rows = notebookCache.get(notebookId)
  if (rows && removedVaultId) {
    setCachedSources(notebookId, rows.filter((row) => row.obsidian_link?.vault_id !== removedVaultId), {
      snapshotVersion: version,
    })
  }
  dispatchSourcesUpdated(notebookId)
}

export function notifyCourseMountChange(notebookId: string, removedVaultId = ""): void {
  refreshCourseMount(notebookId, removedVaultId)
  try {
    scopedStorage("localStorage").setItem(COURSE_MOUNT_CHANGE, JSON.stringify([notebookId, removedVaultId]))
    scopedStorage("localStorage").removeItem(COURSE_MOUNT_CHANGE)
  } catch {
    // Current-window readers have already been refreshed.
  }
}

export function listenForVaultChanges(): () => void {
  const onStorage = (event: StorageEvent) => {
    if (event.key === storageKey(COURSE_MOUNT_CHANGE) && event.newValue) {
      let ids: unknown
      try {
        ids = JSON.parse(event.newValue)
      } catch {
        return
      }
      if (Array.isArray(ids) && typeof ids[0] === "string" && typeof ids[1] === "string") {
        refreshCourseMount(ids[0], ids[1])
      }
    }
    if (event.key === storageKey(VAULT_CHANGE) && event.newValue) {
      refreshVaultSources(event.newValue === "refresh" ? undefined : event.newValue)
    }
  }
  window.addEventListener("storage", onStorage)
  return () => window.removeEventListener("storage", onStorage)
}

export function dispatchSourcesUpdated(notebookId?: string): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(
      new CustomEvent(SOURCES_UPDATED_EVENT, { detail: { notebookId } }),
    )
  }
}

export function subscribeSourcesCache(
  notebookId: string,
  listener: () => void,
): () => void {
  let set = listeners.get(notebookId)
  if (!set) {
    set = new Set()
    listeners.set(notebookId, set)
  }
  set.add(listener)
  return () => {
    const current = listeners.get(notebookId)
    if (!current) return
    current.delete(listener)
    if (current.size === 0) {
      listeners.delete(notebookId)
    }
  }
}
