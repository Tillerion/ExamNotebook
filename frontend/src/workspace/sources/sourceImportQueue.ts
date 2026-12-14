import { WorkspaceRequestError, describeError } from "./sourcesApi"
import type { SourceItem } from "./types"

export interface FailedBatchFile {
  id: string
  file: File
  message: string
}

export interface BatchImportSummary {
  imported: number
  duplicate: number
  failedItems: FailedBatchFile[]
}

export interface SourceUploadProgress {
  mode: "single" | "batch" | "retry"
  currentIndex: number
  total: number
  filename: string
}

export type SourceUploadFn = (
  notebookId: string,
  file: File,
  signal: AbortSignal,
) => Promise<SourceItem>

export interface SequentialImportResult {
  aborted: boolean
  summary: BatchImportSummary
}

export type BatchRetryOutcome =
  | { kind: "imported" }
  | { kind: "duplicate" }
  | { kind: "failed"; message: string }

export function isDuplicateSourceError(error: unknown): boolean {
  return (
    error instanceof WorkspaceRequestError && error.code === "duplicate_source"
  )
}

export function isAbortLikeError(
  error: unknown,
  signal?: AbortSignal,
): boolean {
  if (signal?.aborted) return true
  if (typeof DOMException !== "undefined" && error instanceof DOMException) {
    return error.name === "AbortError"
  }
  return error instanceof Error && error.name === "AbortError"
}

export function filterSourcesByFilename(
  items: readonly SourceItem[],
  query: string,
): SourceItem[] {
  const normalized = query.trim().toLowerCase()
  if (!normalized) {
    return [...items]
  }
  return items.filter((item) =>
    item.filename.toLowerCase().includes(normalized),
  )
}

export function formatBatchCounts(summary: BatchImportSummary): string {
  return `已导入 ${summary.imported} · 重复 ${summary.duplicate} · 失败 ${summary.failedItems.length}`
}

export function applyBatchRetryOutcome(
  summary: BatchImportSummary,
  failedId: string,
  outcome: BatchRetryOutcome,
): BatchImportSummary {
  if (!summary.failedItems.some((item) => item.id === failedId)) {
    return summary
  }

  if (outcome.kind === "imported") {
    return {
      ...summary,
      imported: summary.imported + 1,
      failedItems: summary.failedItems.filter((item) => item.id !== failedId),
    }
  }

  if (outcome.kind === "duplicate") {
    return {
      ...summary,
      duplicate: summary.duplicate + 1,
      failedItems: summary.failedItems.filter((item) => item.id !== failedId),
    }
  }

  return {
    ...summary,
    failedItems: summary.failedItems.map((item) =>
      item.id === failedId ? { ...item, message: outcome.message } : item,
    ),
  }
}

export async function runSequentialSourceImport(params: {
  notebookId: string
  files: readonly File[]
  signal: AbortSignal
  upload: SourceUploadFn
  isActive?: () => boolean
  onProgress?: (progress: SourceUploadProgress) => void
  onImported?: (item: SourceItem) => void
}): Promise<SequentialImportResult> {
  const targetNotebookId = params.notebookId
  const { files, signal, upload, isActive, onProgress, onImported } = params

  const failedItems: FailedBatchFile[] = []
  let imported = 0
  let duplicate = 0
  let aborted = false

  const stillActive = () => !signal.aborted && (!isActive || isActive())

  for (let i = 0; i < files.length; i += 1) {
    if (!stillActive()) {
      aborted = true
      break
    }

    const file = files[i]
    const failureId = `${i}:${file.name}:${file.size}`
    onProgress?.({
      mode: files.length === 1 ? "single" : "batch",
      currentIndex: i + 1,
      total: files.length,
      filename: file.name,
    })

    try {
      const created = await upload(targetNotebookId, file, signal)
      if (!stillActive()) {
        aborted = true
        break
      }
      if (created.notebook_id !== targetNotebookId) {
        failedItems.push({
          id: failureId,
          file,
          message: "返回的资料不属于当前课程。",
        })
        continue
      }
      imported += 1
      onImported?.(created)
    } catch (error: unknown) {
      if (isAbortLikeError(error, signal) || !stillActive()) {
        aborted = true
        break
      }
      if (isDuplicateSourceError(error)) {
        duplicate += 1
      } else {
        failedItems.push({
          id: failureId,
          file,
          message: describeError(error, "导入资料失败。"),
        })
      }
    }
  }

  return {
    aborted,
    summary: {
      imported,
      duplicate,
      failedItems,
    },
  }
}
