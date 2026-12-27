// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { SourceItem } from "../sources/types"
import { ForgeBatchModal, MAX_FORGE_BATCH_ITEMS } from "./ForgeBatchModal"
import { ForgeBatchProgressPanel } from "./ForgeBatchProgressPanel"
import type { ForgeBatchJob, ForgeBatchScopeSuggestions } from "./forgeApi"

const mockCreateForgeBatch = vi.fn()
const mockFetchSuggestions = vi.fn()
const mockListForgeBatches = vi.fn()
const mockCancelForgeBatch = vi.fn()
const mockRetryForgeBatch = vi.fn()
const mockPreviewRetry = vi.fn()

vi.mock("./forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./forgeApi")>()
  return {
    ...actual,
    createForgeBatch: (...args: unknown[]) => mockCreateForgeBatch(...args),
    fetchForgeBatchScopeSuggestions: (...args: unknown[]) => mockFetchSuggestions(...args),
    listForgeBatches: (...args: unknown[]) => mockListForgeBatches(...args),
    cancelForgeBatch: (...args: unknown[]) => mockCancelForgeBatch(...args),
    retryForgeBatch: (...args: unknown[]) => mockRetryForgeBatch(...args),
    previewForgeBatchRetry: (...args: unknown[]) => mockPreviewRetry(...args),
  }
})

function makeSources(count: number): SourceItem[] {
  return Array.from({ length: count }, (_, idx) => ({
    id: `src-${idx + 1}`,
    notebook_id: "nb-batch-1",
    filename: `第${idx + 1}章训练卷.pdf`,
    kind: "pdf",
    mime: "application/pdf",
    size: 4096,
    sha256: `sha-src-${idx + 1}`,
    version: 1,
    index_status: "ready",
    created_at: "2026-12-25T00:00:00Z",
    updated_at: "2026-12-25T00:00:00Z",
  })) as unknown as SourceItem[]
}

function makeSampleBatch(overrides: Partial<ForgeBatchJob> = {}): ForgeBatchJob {
  return {
    id: "fbatch_demo1",
    notebook_id: "nb-batch-1",
    kind: "quiz",
    title: "数据库系统 · 批量随堂测验（3 项）",
    split_mode: "per_source",
    status: "partial_failed",
    total_items: 3,
    completed_items: 2,
    failed_items: 1,
    concurrency: 1,
    model_label: "DeepSeek Chat (medium)",
    error_message: "已完成 2/3 项，1 项失败，可单条或一键重试。",
    created_at: "2026-12-25T07:00:00Z",
    updated_at: "2026-12-25T07:02:00Z",
    finished_at: "2026-12-25T07:02:00Z",
    items: [
      {
        id: "fbitem_1",
        batch_id: "fbatch_demo1",
        item_index: 0,
        label: "第1章训练卷",
        title: "第1章训练卷 · 随堂测验",
        status: "completed",
        source_ids: ["src-1"],
        result_id: "quiz-101",
        result_kind: "quiz",
        result_title: "第1章训练卷 · 随堂测验",
        result_count: 15,
        error_message: "",
        attempts: 1,
        created_at: "2026-12-25T07:00:00Z",
        updated_at: "2026-12-25T07:01:00Z",
      },
      {
        id: "fbitem_2",
        batch_id: "fbatch_demo1",
        item_index: 1,
        label: "第2章训练卷",
        title: "第2章训练卷 · 随堂测验",
        status: "failed",
        source_ids: ["src-2"],
        result_id: null,
        result_kind: null,
        result_title: null,
        result_count: null,
        error_message: "模型输出 JSON 校验失败",
        attempts: 1,
        created_at: "2026-12-25T07:00:00Z",
        updated_at: "2026-12-25T07:01:30Z",
      },
      {
        id: "fbitem_3",
        batch_id: "fbatch_demo1",
        item_index: 2,
        label: "第3章训练卷",
        title: "第3章训练卷 · 随堂测验",
        status: "completed",
        source_ids: ["src-3"],
        result_id: "quiz-103",
        result_kind: "quiz",
        result_title: "第3章训练卷 · 随堂测验",
        result_count: 20,
        error_message: "",
        attempts: 1,
        created_at: "2026-12-25T07:00:00Z",
        updated_at: "2026-12-25T07:02:00Z",
      },
    ],
    ...overrides,
  }
}

function setTextareaValue(el: HTMLTextAreaElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set
  setter?.call(el, value)
  el.dispatchEvent(new Event("input", { bubbles: true }))
}

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  // JSDOM lacks the native dialog methods used by ForgeActionDialog.
  HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
  HTMLDialogElement.prototype.close ??= function () { this.open = false }
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  container = document.createElement("div")
  document.body.appendChild(container)
  root = createRoot(container)
  mockCreateForgeBatch.mockReset()
  mockFetchSuggestions.mockReset().mockResolvedValue({
    book_chapters: [
      {
        id: "book-1",
        label: "数据库系统精讲教材",
        scopes: ["第1章 关系模型", "第2章 SQL查询", "第3章 关系规范化"],
      },
    ],
    source_outlines: [
      {
        id: "src-1",
        label: "数据库教材",
        scopes: ["绪论", "事务与并发控制"],
      },
    ],
  } satisfies ForgeBatchScopeSuggestions)
  mockListForgeBatches.mockReset().mockResolvedValue([])
  mockCancelForgeBatch.mockReset()
  mockRetryForgeBatch.mockReset()
  mockPreviewRetry.mockReset()
})

afterEach(async () => {
  vi.useRealTimers()
  await act(async () => {
    root.unmount()
  })
  container.remove()
})

describe("ForgeBatchModal", () => {
  it("switches between per_source and per_scope, imports chapters/outlines, and submits payload", async () => {
    const onCreated = vi.fn()
    const onClose = vi.fn()
    mockCreateForgeBatch.mockResolvedValueOnce(makeSampleBatch({ status: "queued" }))

    await act(async () => {
      root.render(
        <ForgeBatchModal
          open
          onClose={onClose}
          notebookId="nb-batch-1"
          notebookTitle="数据库系统"
          kind="quiz"
          sources={makeSources(3)}
          initialSourceIds={["src-1", "src-2", "src-3"]}
          sharedConfig={{ mode: "instant", count_mode: "auto", auto_strategy: "follow_source" }}
          modelLabel="DeepSeek Chat (medium)"
          modelAvailable
          summaryTags={["即时刷题", "跟随原卷（自动题量）"]}
          onCreated={onCreated}
        />,
      )
    })

    // Default in per_source mode with 3 ready sources
    expect(document.body.querySelector('[data-testid="forge-batch-per-source-panel"]')).not.toBeNull()
    expect(document.body.querySelector('[data-testid="forge-batch-footer-summary"]')?.textContent).toContain(
      "共 3 项 · 使用 DeepSeek Chat (medium) · 后台串行逐项生成",
    )

    // Switch to per_scope mode
    const scopeTab = document.body.querySelector('[data-testid="forge-batch-mode-per-scope"]') as HTMLButtonElement
    await act(async () => {
      scopeTab.click()
    })
    expect(document.body.querySelector('[data-testid="forge-batch-per-scope-panel"]')).not.toBeNull()

    // One-click import StudyBook chapters
    const importBookBtn = document.body.querySelector(
      '[data-testid="forge-batch-import-book-chapters"]',
    ) as HTMLButtonElement
    expect(importBookBtn).not.toBeNull()
    await act(async () => {
      importBookBtn.click()
    })

    const scopesInput = document.body.querySelector('[data-testid="forge-batch-scopes-input"]') as HTMLTextAreaElement
    expect(scopesInput.value).toBe("第1章 关系模型\n第2章 SQL查询\n第3章 关系规范化")
    expect(document.body.querySelector('[data-testid="forge-batch-prompt-preview"]')?.textContent).toContain(
      "【范围限制：仅覆盖 第1章 关系模型】",
    )

    // Click insert {{范围}} variable
    const insertVarBtn = document.body.querySelector('[data-testid="forge-batch-insert-scope-var"]') as HTMLButtonElement
    await act(async () => {
      insertVarBtn.click()
    })
    const promptInput = document.body.querySelector('[data-testid="forge-batch-prompt-template"]') as HTMLTextAreaElement
    expect(promptInput.value).toContain("{{范围}}")

    // Submit batch
    const submitBtn = document.body.querySelector('[data-testid="forge-batch-submit-btn"]') as HTMLButtonElement
    expect(submitBtn.disabled).toBe(false)
    await act(async () => {
      submitBtn.click()
    })

    expect(mockCreateForgeBatch).toHaveBeenCalledTimes(1)
    expect(mockCreateForgeBatch).toHaveBeenCalledWith(
      "nb-batch-1",
      expect.objectContaining({
        kind: "quiz",
        split_mode: "per_scope",
        scopes: ["第1章 关系模型", "第2章 SQL查询", "第3章 关系规范化"],
        source_ids: ["src-1", "src-2", "src-3"],
      }),
    )
    expect(onCreated).toHaveBeenCalledTimes(1)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it.each([false, true])("preserves cleared shared sources with free generation %s", async (free) => {
    await act(async () => {
      root.render(
        <ForgeBatchModal open onClose={vi.fn()} notebookId="nb-batch-1" notebookTitle="数据库系统"
          kind="report" sources={makeSources(1)} initialSourceIds={[]}
          sharedConfig={{ allow_free_generation: free }} modelLabel="Mock Model" modelAvailable />,
      )
    })
    const input = document.body.querySelector('[data-testid="forge-batch-scopes-input"]') as HTMLTextAreaElement
    await act(async () => setTextareaValue(input, "第一章"))
    const submit = document.body.querySelector('[data-testid="forge-batch-submit-btn"]') as HTMLButtonElement
    const checkbox = document.body.querySelector('.sn-forge-batch-shared-sources input') as HTMLInputElement
    expect(checkbox.checked).toBe(false)
    expect(submit.disabled).toBe(!free)
    await act(async () => checkbox.click())
    expect(submit.disabled).toBe(false)
    await act(async () => checkbox.click())
    expect(submit.disabled).toBe(!free)
  })

  it("requires confirmation before dropping an unavailable selection", async () => {
    await act(async () => {
      root.render(
        <ForgeBatchModal open onClose={vi.fn()} notebookId="nb-batch-1" notebookTitle="数据库系统"
          kind="report" sources={makeSources(1)} initialSourceIds={["src-1", "missing"]}
          sharedConfig={{}} modelLabel="Mock Model" modelAvailable />,
      )
    })
    const input = document.body.querySelector('[data-testid="forge-batch-scopes-input"]') as HTMLTextAreaElement
    await act(async () => setTextareaValue(input, "第一章"))
    const submit = document.body.querySelector('[data-testid="forge-batch-submit-btn"]') as HTMLButtonElement
    expect(submit.disabled).toBe(true)
    expect(document.body.textContent).toContain("可用 1/2")
    const remove = document.body.querySelector(".sn-forge-batch-alert button") as HTMLButtonElement
    await act(async () => remove.click())
    expect(submit.disabled).toBe(false)
    expect(document.body.textContent).not.toContain("可用 1/2")
  })

  it("enforces the 20-item hard cap in per_scope mode", async () => {
    await act(async () => {
      root.render(
        <ForgeBatchModal
          open
          onClose={vi.fn()}
          notebookId="nb-batch-1"
          notebookTitle="数据库系统"
          kind="report"
          sources={makeSources(1)}
          initialSourceIds={["src-1"]}
          sharedConfig={{ preset: "core_keypoints" }}
          modelLabel="Mock Model"
          modelAvailable
        />,
      )
    })

    // With 1 source, modal defaults to per_scope
    const scopesInput = document.body.querySelector('[data-testid="forge-batch-scopes-input"]') as HTMLTextAreaElement
    const lines = Array.from({ length: MAX_FORGE_BATCH_ITEMS + 1 }, (_, i) => `专题 ${i + 1}`).join("\n")
    await act(async () => {
      setTextareaValue(scopesInput, lines)
    })

    const err = document.body.querySelector('[data-testid="forge-batch-validation-error"]')
    expect(err?.textContent).toContain("单批最多支持 20 项")
    const submitBtn = document.body.querySelector('[data-testid="forge-batch-submit-btn"]') as HTMLButtonElement
    expect(submitBtn.disabled).toBe(true)
  })
})

describe("ForgeBatchProgressPanel", () => {
  it("keeps the preview on same-course parent renders and clears it on course switch", async () => {
    const batch = { ...makeSampleBatch({ split_mode: "per_scope" }), needs_retry_confirmation: true }
    const initialBatches = [batch]
    mockPreviewRetry.mockResolvedValue({
      confirmation: "scope-check",
      items: [{ id: "fbitem_2", label: "第二章", filenames: ["讲义.md"], versions: [2] }],
    })
    const render = (id: string) => root.render(
      <ForgeBatchProgressPanel notebookId={id} initialBatches={initialBatches} onForgeDataChanged={() => {}} />,
    )
    await act(async () => render(batch.notebook_id))
    await act(async () => container.querySelector<HTMLButtonElement>('[data-testid="forge-batch-retry-all-btn"]')!.click())
    const dialog = document.querySelector("dialog")!
    expect(dialog).not.toBeNull()
    await act(async () => render(batch.notebook_id))
    expect(document.querySelector("dialog")).toBe(dialog)
    expect(dialog.textContent).toContain("第 2 版")
    await act(async () => render("other"))
    expect(document.querySelector("dialog")).toBeNull()
    expect(mockRetryForgeBatch).not.toHaveBeenCalled()
  })

  it("does not retry if a saved file is unavailable", async () => {
    const batch = { ...makeSampleBatch({ split_mode: "per_scope" }), needs_retry_confirmation: true }
    mockPreviewRetry.mockRejectedValueOnce(new Error("资料已移除"))
    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId={batch.notebook_id} initialBatches={[batch]} />)
    })
    await act(async () => container.querySelector<HTMLButtonElement>('[data-testid="forge-batch-retry-all-btn"]')!.click())
    expect(mockRetryForgeBatch).not.toHaveBeenCalled()
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("资料已移除")
    expect(document.querySelector("dialog")).toBeNull()
  })

  it.each([true, false])("confirms only the saved retry scope, single=%s", async (single) => {
    const batch = { ...makeSampleBatch({ split_mode: "per_scope" }), needs_retry_confirmation: true }
    const itemId = single ? "fbitem_2" : undefined
    mockPreviewRetry.mockResolvedValue({
      confirmation: "scope-check",
      items: [{ id: "fbitem_2", label: "第二章", filenames: ["选中.pdf", "旧讲义.md"] }],
    })
    mockRetryForgeBatch.mockResolvedValue(batch)
    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId={batch.notebook_id} initialBatches={[batch]} />)
    })
    const retry = container.querySelector<HTMLButtonElement>(single
      ? '[data-testid="forge-batch-retry-item-fbitem_2"]' : '[data-testid="forge-batch-retry-all-btn"]')!
    await act(async () => retry.click())
    expect(mockRetryForgeBatch).not.toHaveBeenCalled()
    expect(mockPreviewRetry).toHaveBeenCalledWith(batch.notebook_id, batch.id, itemId)
    const dialog = document.querySelector("dialog")!
    expect(dialog.textContent).toContain("选中.pdf")
    expect(dialog.textContent).toContain("旧讲义.md")
    expect(dialog.textContent).toContain("不含对话")
    await act(async () => dialog.querySelector<HTMLButtonElement>('[data-testid="retry-scope-cancel"]')!.click())
    expect(mockRetryForgeBatch).not.toHaveBeenCalled()
    expect(document.querySelector("dialog")).toBeNull()
    await act(async () => retry.click())
    await act(async () => document.querySelector<HTMLButtonElement>('[data-testid="retry-scope-confirm"]')!.click())
    expect(mockRetryForgeBatch).toHaveBeenCalledExactlyOnceWith(batch.notebook_id, batch.id, itemId, "scope-check")
  })

  it("hides completely when there are no batches", async () => {
    mockListForgeBatches.mockResolvedValueOnce([])
    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId="nb-batch-1" />)
    })
    expect(container.querySelector('[data-testid="forge-batch-progress-panel"]')).toBeNull()
  })

  it("renders partial_failed batch, opens completed item, and triggers single-item retry", async () => {
    const batch = makeSampleBatch()
    mockListForgeBatches.mockResolvedValueOnce([batch])
    mockRetryForgeBatch.mockResolvedValueOnce({ ...batch, status: "running" })
    const onOpenResult = vi.fn()

    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId="nb-batch-1" onOpenResult={onOpenResult} />)
    })

    expect(container.querySelector('[data-testid="forge-batch-progress-panel"]')).not.toBeNull()
    expect(container.textContent).toContain("已完成 2 / 3")

    // Open completed item 1
    const openBtn = container.querySelector('[data-testid="forge-batch-open-item-fbitem_1"]') as HTMLButtonElement
    expect(openBtn).not.toBeNull()
    await act(async () => {
      openBtn.click()
    })
    expect(onOpenResult).toHaveBeenCalledWith("quiz", "quiz-101", "第1章训练卷 · 随堂测验")

    // Retry single failed item 2
    const retryItemBtn = container.querySelector('[data-testid="forge-batch-retry-item-fbitem_2"]') as HTMLButtonElement
    expect(retryItemBtn).not.toBeNull()
    await act(async () => {
      retryItemBtn.click()
    })
    expect(mockRetryForgeBatch).toHaveBeenCalledWith("nb-batch-1", "fbatch_demo1", "fbitem_2")
  })

  it("cancels running batch and stops polling once all batches reach terminal state", async () => {
    vi.useFakeTimers()
    const runningBatch = makeSampleBatch({
      status: "running",
      completed_items: 1,
      failed_items: 0,
      error_message: "",
      finished_at: null,
      items: [
        { ...makeSampleBatch().items[0], status: "completed" },
        { ...makeSampleBatch().items[1], status: "running", error_message: "" },
        { ...makeSampleBatch().items[2], status: "queued", result_id: null },
      ],
    })
    const completedBatch = makeSampleBatch({
      status: "completed",
      completed_items: 3,
      failed_items: 0,
      error_message: "",
      items: makeSampleBatch().items.map((i) => ({ ...i, status: "completed", error_message: "" })),
    })
    mockListForgeBatches
      .mockResolvedValueOnce([runningBatch])
      .mockResolvedValueOnce([completedBatch])
    mockCancelForgeBatch.mockResolvedValueOnce({ ...runningBatch, status: "cancelled" })

    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId="nb-batch-1" />)
    })
    expect(mockListForgeBatches).toHaveBeenCalledTimes(1)
    expect(container.querySelector('[data-testid="forge-batch-cancel-btn"]')).not.toBeNull()

    // One polling interval fires while running -> returns completed
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2900)
    })
    expect(mockListForgeBatches).toHaveBeenCalledTimes(2)

    // After reaching terminal state ('completed'), polling MUST stop (zero idle polls)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    expect(mockListForgeBatches).toHaveBeenCalledTimes(2)
  })

  it("triggers cancelForgeBatch when clicking cancel remaining on an active batch", async () => {
    const runningBatch = makeSampleBatch({
      status: "running",
      completed_items: 1,
      failed_items: 0,
      error_message: "",
      finished_at: null,
      items: [
        { ...makeSampleBatch().items[0], status: "completed" },
        { ...makeSampleBatch().items[1], status: "running", error_message: "" },
        { ...makeSampleBatch().items[2], status: "queued", result_id: null },
      ],
    })
    mockListForgeBatches.mockResolvedValueOnce([runningBatch])
    mockCancelForgeBatch.mockResolvedValueOnce({
      ...runningBatch,
      status: "cancelled",
      error_message: "已取消剩余任务（已保留 1 项已完成成果）",
    })

    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId="nb-batch-1" />)
    })

    const cancelBtn = container.querySelector('[data-testid="forge-batch-cancel-btn"]') as HTMLButtonElement
    expect(cancelBtn).not.toBeNull()
    await act(async () => {
      cancelBtn.click()
    })
    expect(mockCancelForgeBatch).toHaveBeenCalledWith("nb-batch-1", "fbatch_demo1")
    expect(container.textContent).toContain("已取消")
  })

  it("clears previous course batches immediately and ignores late stale responses after switching courses", async () => {
    let resolveCourseA!: (value: ForgeBatchJob[]) => void
    const courseAPromise = new Promise<ForgeBatchJob[]>((resolve) => {
      resolveCourseA = resolve
    })
    const courseBBatch = makeSampleBatch({
      id: "fbatch_course_b",
      notebook_id: "nb-course-b",
      title: "操作系统 · 批量报告（2 项）",
    })
    const courseABatch = makeSampleBatch({
      id: "fbatch_course_a",
      notebook_id: "nb-course-a",
      title: "数据库系统 · 慢响应旧批次",
    })

    mockListForgeBatches.mockImplementation((nbId: string) => {
      if (nbId === "nb-course-a") return courseAPromise
      return Promise.resolve([courseBBatch])
    })

    // Mount on course A (slow in-flight request)
    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId="nb-course-a" />)
    })

    // Immediately switch to course B before course A resolves
    await act(async () => {
      root.render(<ForgeBatchProgressPanel notebookId="nb-course-b" />)
    })
    expect(container.textContent).toContain("操作系统 · 批量报告（2 项）")

    // Now the stale course A request resolves late -> MUST NOT overwrite course B!
    await act(async () => {
      resolveCourseA([courseABatch])
      await Promise.resolve()
    })
    expect(container.textContent).toContain("操作系统 · 批量报告（2 项）")
    expect(container.textContent).not.toContain("数据库系统 · 慢响应旧批次")
  })
})
