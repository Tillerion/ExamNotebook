import { afterEach, describe, expect, test, vi } from "vitest"
import {
  beginSourcesListFetch,
  clearAllSourceCache,
  getCachedSources,
  invalidateCachedSources,
  setCachedSources,
  upsertCachedSource,
} from "./sourceCache"
import {
  applyBatchRetryOutcome,
  filterSourcesByFilename,
  formatBatchCounts,
  isDuplicateSourceError,
  runSequentialSourceImport,
  type BatchImportSummary,
} from "./sourceImportQueue"
import { WorkspaceRequestError } from "./sourcesApi"
import type { SourceItem } from "./types"

function makeSource(overrides: Partial<SourceItem> = {}): SourceItem {
  return {
    id: "src-1",
    notebook_id: "nb-1",
    filename: "lecture.pdf",
    mime: "application/pdf",
    size: 1024,
    sha256: "deadbeef",
    created_at: "2026-11-25T10:00:00Z",
    version: 1,
    index_status: "not_indexed",
    kind: "pdf",
    ...overrides,
  }
}

afterEach(() => {
  clearAllSourceCache()
  vi.unstubAllGlobals()
})

describe("sourceImportQueue error classification and sequential execution", () => {
  test("maps ONLY duplicate_source code to duplicate, never other 409s or errors", () => {
    expect(
      isDuplicateSourceError(
        new WorkspaceRequestError(409, "duplicate_source", "已存在相同内容"),
      ),
    ).toBe(true)

    expect(
      isDuplicateSourceError(
        new WorkspaceRequestError(409, "insufficient_space", "磁盘空间不足"),
      ),
    ).toBe(false)
    expect(
      isDuplicateSourceError(
        new WorkspaceRequestError(409, "http_409", "冲突"),
      ),
    ).toBe(false)
    expect(
      isDuplicateSourceError(
        new WorkspaceRequestError(409, "duplicate", "旧错误码"),
      ),
    ).toBe(false)
    expect(
      isDuplicateSourceError(
        new WorkspaceRequestError(415, "unsupported_media_type", "不支持类型"),
      ),
    ).toBe(false)
    expect(isDuplicateSourceError(new Error("duplicate_source"))).toBe(false)
  })

  test("uploads strictly sequentially, counts imported/duplicate/failed accurately, and never confuses non-duplicate 409", async () => {
    const f1 = new File(["one"], "first.md", { type: "text/markdown" })
    const f2 = new File(["dup"], "dup.md", { type: "text/markdown" })
    const f3 = new File(["space"], "big.txt", { type: "text/plain" })
    const f4 = new File(["bad"], "bad.exe", { type: "application/octet-stream" })
    const f5 = new File(["two"], "second.txt", { type: "text/plain" })

    let inFlight = 0
    let maxConcurrency = 0
    const callOrder: string[] = []
    const importedIds: string[] = []

    const controller = new AbortController()
    const result = await runSequentialSourceImport({
      notebookId: "nb-course-a",
      files: [f1, f2, f3, f4, f5],
      signal: controller.signal,
      onImported: (item) => {
        importedIds.push(item.id)
      },
      upload: async (nbId, file) => {
        expect(nbId).toBe("nb-course-a")
        inFlight += 1
        maxConcurrency = Math.max(maxConcurrency, inFlight)
        callOrder.push(file.name)
        await Promise.resolve()
        inFlight -= 1

        if (file.name === "first.md") {
          return makeSource({
            id: "s-1",
            notebook_id: nbId,
            filename: file.name,
            kind: "markdown",
          })
        }
        if (file.name === "dup.md") {
          throw new WorkspaceRequestError(
            409,
            "duplicate_source",
            "当前课程已存在相同内容的资料。",
          )
        }
        if (file.name === "big.txt") {
          throw new WorkspaceRequestError(
            409,
            "insufficient_space",
            "工作区磁盘剩余空间不足。",
          )
        }
        if (file.name === "bad.exe") {
          throw new WorkspaceRequestError(
            415,
            "unsupported_media_type",
            "不支持的文件类型。",
          )
        }
        return makeSource({
          id: "s-2",
          notebook_id: nbId,
          filename: file.name,
          kind: "text",
        })
      },
    })

    expect(maxConcurrency).toBe(1)
    expect(callOrder).toEqual([
      "first.md",
      "dup.md",
      "big.txt",
      "bad.exe",
      "second.txt",
    ])
    expect(result.aborted).toBe(false)
    expect(importedIds).toEqual(["s-1", "s-2"])
    expect(result.summary.imported).toBe(2)
    expect(result.summary.duplicate).toBe(1)
    expect(result.summary.failedItems.map((i) => i.file.name)).toEqual([
      "big.txt",
      "bad.exe",
    ])
    expect(formatBatchCounts(result.summary)).toBe("已导入 2 · 重复 1 · 失败 2")
  })

  test("aborts pending files on course switch and never posts to another notebook", async () => {
    const f1 = new File(["1"], "one.txt", { type: "text/plain" })
    const f2 = new File(["2"], "two.txt", { type: "text/plain" })
    const f3 = new File(["3"], "three.txt", { type: "text/plain" })

    const controller = new AbortController()
    let currentNotebook = "nb-A"
    const postedTargets: Array<{ notebookId: string; filename: string }> = []
    const imported: SourceItem[] = []

    const result = await runSequentialSourceImport({
      notebookId: currentNotebook,
      files: [f1, f2, f3],
      signal: controller.signal,
      isActive: () => currentNotebook === "nb-A",
      onImported: (item) => imported.push(item),
      upload: async (nbId, file, signal) => {
        postedTargets.push({ notebookId: nbId, filename: file.name })
        if (file.name === "one.txt") {
          currentNotebook = "nb-B"
          controller.abort()
          return makeSource({
            id: "late-1",
            notebook_id: nbId,
            filename: file.name,
            kind: "text",
          })
        }
        expect(signal.aborted).toBe(false)
        return makeSource({ id: "should-not-run", notebook_id: nbId })
      },
    })

    expect(result.aborted).toBe(true)
    expect(postedTargets).toEqual([{ notebookId: "nb-A", filename: "one.txt" }])
    expect(imported).toEqual([])
  })
})

describe("applyBatchRetryOutcome", () => {
  test("updates counts for imported, duplicate, and repeated failure without mutating previous summary", () => {
    const fA = new File(["a"], "a.txt")
    const fB = new File(["b"], "b.txt")
    const initial: BatchImportSummary = {
      imported: 1,
      duplicate: 1,
      failedItems: [
        { id: "0:a.txt:1", file: fA, message: "临时错误" },
        { id: "1:b.txt:1", file: fB, message: "空间不足" },
      ],
    }

    const afterRetryFail = applyBatchRetryOutcome(initial, "0:a.txt:1", {
      kind: "failed",
      message: "仍然失败",
    })
    expect(afterRetryFail.imported).toBe(1)
    expect(afterRetryFail.failedItems).toHaveLength(2)
    expect(afterRetryFail.failedItems[0].message).toBe("仍然失败")

    const afterImported = applyBatchRetryOutcome(afterRetryFail, "0:a.txt:1", {
      kind: "imported",
    })
    expect(afterImported.imported).toBe(2)
    expect(afterImported.duplicate).toBe(1)
    expect(afterImported.failedItems.map((i) => i.id)).toEqual(["1:b.txt:1"])

    const afterDuplicate = applyBatchRetryOutcome(afterImported, "1:b.txt:1", {
      kind: "duplicate",
    })
    expect(afterDuplicate.imported).toBe(2)
    expect(afterDuplicate.duplicate).toBe(2)
    expect(afterDuplicate.failedItems).toEqual([])
    expect(formatBatchCounts(afterDuplicate)).toBe("已导入 2 · 重复 2 · 失败 0")
  })
})

describe("filename filter", () => {
  test("matches case-insensitively on filename only and never mutates input or cache", () => {
    const items = [
      makeSource({
        id: "s1",
        filename: "Macro_Lecture_01.PDF",
        mime: "application/pdf",
        sha256: "uniquecontenthash",
        kind: "pdf",
      }),
      makeSource({
        id: "s2",
        filename: "宏观经济学_Week2.md",
        mime: "text/markdown",
        kind: "markdown",
      }),
      makeSource({
        id: "s3",
        filename: "notes.txt",
        mime: "text/plain",
        kind: "text",
      }),
    ]
    setCachedSources("nb-1", items)

    expect(filterSourcesByFilename(items, "").map((s) => s.id)).toEqual([
      "s1",
      "s2",
      "s3",
    ])
    expect(filterSourcesByFilename(items, "   ").map((s) => s.id)).toEqual([
      "s1",
      "s2",
      "s3",
    ])
    expect(filterSourcesByFilename(items, "MACRO").map((s) => s.id)).toEqual([
      "s1",
    ])
    expect(filterSourcesByFilename(items, "week2").map((s) => s.id)).toEqual([
      "s2",
    ])
    expect(filterSourcesByFilename(items, "宏观").map((s) => s.id)).toEqual([
      "s2",
    ])
    expect(filterSourcesByFilename(items, "uniquecontenthash")).toEqual([])
    expect(filterSourcesByFilename(items, "markdown")).toEqual([])
    expect(getCachedSources("nb-1")).toHaveLength(3)
  })
})

describe("sourceCache concurrent snapshot ordering and race protection", () => {
  test("preserves uploaded rows when older list resolves after fresh list or unversioned read", () => {
    const olderSnapshot = beginSourcesListFetch()
    const existingOld = makeSource({
      id: "existing-1",
      notebook_id: "nb-1",
      filename: "old.md",
      created_at: "2026-11-25T09:00:00Z",
    })
    const uploaded = makeSource({
      id: "new-upload",
      notebook_id: "nb-1",
      filename: "fresh.txt",
      created_at: "2026-11-25T12:00:00Z",
    })

    // Upload completes while olderSnapshot is in flight
    upsertCachedSource("nb-1", uploaded)

    // A newer list request starts and resolves first with both rows
    const freshSnapshot = beginSourcesListFetch()
    setCachedSources("nb-1", [existingOld, uploaded], {
      snapshotVersion: freshSnapshot,
    })

    // Now the older list request resolves with pre-upload snapshot -> MUST NOT overwrite
    const afterStale = setCachedSources("nb-1", [existingOld], {
      snapshotVersion: olderSnapshot,
    })
    expect(afterStale.map((s) => s.id)).toEqual(["new-upload", "existing-1"])

    // Same protection when an unversioned read (e.g. SourceReader) resolves before an older list
    const staleBeforeUnversioned = beginSourcesListFetch()
    const uploaded2 = makeSource({
      id: "new-upload-2",
      notebook_id: "nb-1",
      filename: "fresh-2.txt",
      created_at: "2026-11-25T13:00:00Z",
    })
    upsertCachedSource("nb-1", uploaded2)
    setCachedSources("nb-1", [existingOld, uploaded])
    const afterOlder = setCachedSources("nb-1", [existingOld], {
      snapshotVersion: staleBeforeUnversioned,
    })
    expect(afterOlder.map((s) => s.id)).toEqual([
      "new-upload-2",
      "new-upload",
      "existing-1",
    ])
  })

  test("preserves invalidate, clear, and course isolation against pre-invalidation snapshots", () => {
    const preInvalidate = beginSourcesListFetch()
    const itemA = makeSource({
      id: "a1",
      notebook_id: "nb-A",
      filename: "a.txt",
    })
    const itemB = makeSource({
      id: "b1",
      notebook_id: "nb-B",
      filename: "b.txt",
    })
    upsertCachedSource("nb-A", itemA)
    upsertCachedSource("nb-B", itemB)

    // Invalidating nb-A clears nb-A, blocks preInvalidate for nb-A, leaves nb-B intact
    invalidateCachedSources("nb-A")
    expect(getCachedSources("nb-A")).toBeUndefined()
    expect(getCachedSources("nb-B")?.map((s) => s.id)).toEqual(["b1"])

    setCachedSources("nb-A", [itemA], { snapshotVersion: preInvalidate })
    expect(getCachedSources("nb-A")).toBeUndefined()

    // Post-invalidation snapshot succeeds cleanly
    const postInvalidate = beginSourcesListFetch()
    setCachedSources("nb-A", [itemA], { snapshotVersion: postInvalidate })
    expect(getCachedSources("nb-A")?.map((s) => s.id)).toEqual(["a1"])

    // clearAllSourceCache resets all courses and rejects earlier snapshots
    const preClear = beginSourcesListFetch()
    clearAllSourceCache()
    expect(getCachedSources("nb-A")).toBeUndefined()
    expect(getCachedSources("nb-B")).toBeUndefined()
    setCachedSources("nb-B", [itemB], { snapshotVersion: preClear })
    expect(getCachedSources("nb-B")).toBeUndefined()
  })
})
