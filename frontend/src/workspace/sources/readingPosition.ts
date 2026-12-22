import { storage as scopedStorage } from "../../cloud/client"
export const READING_POSITION_KEY_PREFIX = "examnotebook.readingPosition.v1:"

const POSITIVE_INT_PATTERN = /^[1-9]\d*$/

type StorageReader = Pick<Storage, "getItem">
type StorageWriter = Pick<Storage, "setItem">

function isSafeScopeId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value
}

function isValidPositiveInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1
}

/**
 * Stable per-(notebookId, sourceId, version) scopedStorage("localStorage") key using a JSON tuple,
 * independent of storage directory paths or request URLs.
 */
export function buildReadingPositionKey(
  notebookId?: string | null,
  sourceId?: string | null,
  version?: number | null,
): string | null {
  if (
    !isSafeScopeId(notebookId) ||
    !isSafeScopeId(sourceId) ||
    !isValidPositiveInt(version)
  ) {
    return null
  }
  return `${READING_POSITION_KEY_PREFIX}${JSON.stringify([notebookId, sourceId, version])}`
}

export function parseReadingPage(raw: string | null | undefined): number | null {
  if (typeof raw !== "string" || !POSITIVE_INT_PATTERN.test(raw)) {
    return null
  }
  const parsed = Number(raw)
  return isValidPositiveInt(parsed) ? parsed : null
}

export function clampReadingPage(page: number, numPages: number): number {
  if (!Number.isFinite(numPages)) return 1
  const maxPage = Math.floor(numPages)
  if (maxPage < 1) return 1
  if (!Number.isFinite(page)) return 1
  return Math.min(maxPage, Math.max(1, Math.floor(page)))
}

export function resolveInitialReadingPage(
  savedPage: number | null | undefined,
  numPages: number,
): number {
  if (!isValidPositiveInt(savedPage)) return 1
  return clampReadingPage(savedPage, numPages)
}

function getStorage<T>(storage?: T | null): T | null {
  if (storage !== undefined) {
    return storage
  }
  try {
    if (typeof window !== "undefined" && scopedStorage("localStorage")) {
      return scopedStorage("localStorage") as unknown as T
    }
  } catch {
    // Accessing localStorage may throw under restricted browser policies.
  }
  return null
}

export function loadReadingPosition(
  notebookId?: string | null,
  sourceId?: string | null,
  version?: number | null,
  storage?: StorageReader | null,
): number | null {
  const key = buildReadingPositionKey(notebookId, sourceId, version)
  if (!key) return null
  try {
    const store = getStorage(storage)
    if (!store) return null
    return parseReadingPage(store.getItem(key))
  } catch {
    return null
  }
}

export function saveReadingPosition(
  notebookId: string | null | undefined,
  sourceId: string | null | undefined,
  version: number | null | undefined,
  page: number,
  storage?: StorageWriter | null,
): boolean {
  const key = buildReadingPositionKey(notebookId, sourceId, version)
  if (!key || !isValidPositiveInt(page)) return false
  try {
    const store = getStorage(storage)
    if (!store) return false
    store.setItem(key, String(page))
    return true
  } catch {
    return false
  }
}
