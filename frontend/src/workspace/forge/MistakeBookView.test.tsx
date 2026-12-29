// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { MistakeBookView } from "./MistakeBookView"
import type { MistakeItem, MistakePage } from "./forgeApi"

vi.mock("../markdown", () => ({
  SafeMarkdownContent: ({ content }: { content: string }) => <div>{content}</div>,
}))

vi.mock("../HotPreview", () => ({
  HotPreview: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

vi.mock("../HeaderFold", () => ({
  HeaderFold: () => null,
}))

vi.mock("../ReaderBar", () => ({
  ReaderPrimary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  ReaderSlot: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  useTouchWorkspace: () => false,
}))

vi.mock("../selection", () => ({
  PassageSelectionBar: () => null,
}))

vi.mock("./SourceChip", () => ({
  resolveSourceIdFromCitation: () => undefined,
  SourceChip: () => null,
  StudySourceLink: () => null,
  useForgeShowSources: () => [false],
  useNotebookSourcesForCitations: () => [],
}))

const mockBrowseMistakes = vi.fn<(...args: unknown[]) => Promise<MistakePage>>()
const mockUpdateMistake = vi.fn()
const mockListTagHistory = vi.fn().mockResolvedValue({ tags: [], has_more: false })

vi.mock("./forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./forgeApi")>()
  return {
    ...actual,
    browseMistakes: (...args: unknown[]) => mockBrowseMistakes(...args),
    updateMistake: (...args: unknown[]) => mockUpdateMistake(...args),
    listMistakeTagHistory: (...args: unknown[]) => mockListTagHistory(...args),
  }
})

function makeMistake(overrides: Partial<MistakeItem> = {}): MistakeItem {
  return {
    id: "m-1",
    notebook_id: "nb-d12",
    source_session_id: null,
    question_type: "single_choice",
    exam_origin: null,
    stem: "求函数极限并判断连续性",
    options: ["A. 存在", "B. 不存在"],
    answer: "A",
    explanation: "利用夹逼准则",
    knowledge_point: "初始板块",
    source_citation: "",
    difficulty: "default",
    retry_correct_count: 0,
    wrong_count: 2,
    correct_option_indices: [0],
    wrong_option_counts: { "1": 2 },
    user_note: "初始提醒",
    tags: ["极限"],
    reasons: ["概念不清"],
    saved_as_good: false,
    folder_id: null,
    hint: "",
    images: [],
    is_removed: false,
    created_at: "2026-12-28T01:00:00Z",
    updated_at: "2026-12-28T01:00:00.000000Z",
    ...overrides,
  }
}

function makePage(items: MistakeItem[]): MistakePage {
  return {
    items,
    total: items.length,
    default_retryable: items.length,
    retry_ids: items.map((i) => i.id),
    facets: {},
  }
}

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  window.localStorage.clear()
  container = document.createElement("div")
  container.className = "sn-workspace"
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => {
    root.unmount()
  })
  container.remove()
  window.localStorage.clear()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

function setTextareaValue(textarea: HTMLTextAreaElement, value: string) {
  const descriptor = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")
  descriptor?.set?.call(textarea, value)
  textarea.dispatchEvent(new Event("input", { bubbles: true }))
}

describe("D12 MistakeBookView concurrent edit conflict handling", () => {
  it("preserves unsaved draft on 409 conflict, shows server latest vs draft, allows copy/rebase/resave, and supports consecutive saves", async () => {
    const initial = makeMistake()
    const serverLatest = makeMistake({
      user_note: "另一端已保存的新解析",
      tags: ["极限", "夹逼准则"],
      reasons: ["概念不清", "条件误读"],
      knowledge_point: "夹逼准则专题",
      updated_at: "2026-12-28T01:05:00.000000Z",
    })
    const rebasedSaved = makeMistake({
      user_note: "我的未保存本地草稿",
      tags: ["极限"],
      reasons: ["概念不清"],
      knowledge_point: "夹逼准则专题",
      updated_at: "2026-12-28T01:06:00.000000Z",
    })
    const consecutiveSaved = makeMistake({
      ...rebasedSaved,
      user_note: "连续第二次保存成功",
      updated_at: "2026-12-28T01:07:00.000000Z",
    })

    const clipboardWrite = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: clipboardWrite },
      configurable: true,
    })

    mockBrowseMistakes
      .mockResolvedValueOnce(makePage([initial]))
      .mockResolvedValueOnce(makePage([rebasedSaved]))
      .mockResolvedValueOnce(makePage([consecutiveSaved]))

    mockUpdateMistake
      .mockRejectedValueOnce(
        Object.assign(new Error("这道题的资料已在其他窗口更新，未覆盖最新内容。"), {
          status: 409,
          code: "mistake_edit_conflict",
          detail: {
            code: "mistake_edit_conflict",
            message: "这道题的资料已在其他窗口更新，未覆盖最新内容。",
            latest: serverLatest,
          },
        }),
      )
      .mockResolvedValueOnce(rebasedSaved)
      .mockResolvedValueOnce(consecutiveSaved)

    await act(async () => {
      root.render(<MistakeBookView notebookId="nb-d12" notebookTitle="高等数学" />)
    })

    const textarea = container.querySelector<HTMLTextAreaElement>('textarea[placeholder*="错因笔记"]')!
    expect(textarea.value).toBe("初始提醒")

    // Edit note locally in stale window
    act(() => {
      setTextareaValue(textarea, "我的未保存本地草稿")
    })
    expect(textarea.value).toBe("我的未保存本地草稿")

    // Click Save -> sends base_updated_at + expected, receives 409 with latest
    const saveBtn = () =>
      Array.from(container.querySelectorAll<HTMLButtonElement>("button")).find(
        (b) => b.textContent?.trim() === "保存",
      )!
    await act(async () => {
      saveBtn().click()
    })

    expect(mockUpdateMistake).toHaveBeenNthCalledWith(
      1,
      "nb-d12",
      "m-1",
      expect.objectContaining({
        user_note: "我的未保存本地草稿",
        base_updated_at: initial.updated_at,
        expected: {
          user_note: "初始提醒",
          tags: ["极限"],
          reasons: ["概念不清"],
        },
      }),
    )

    // User's unsaved draft MUST remain intact in the textarea!
    expect(textarea.value).toBe("我的未保存本地草稿")

    // Conflict alert MUST immediately show both server latest and user's unsaved draft
    const conflictBox = container.querySelector<HTMLElement>('[data-testid="mistake-conflict-m-1"]')!
    expect(conflictBox).not.toBeNull()
    expect(conflictBox.textContent).toContain("另一端已保存的新解析")
    expect(conflictBox.textContent).toContain("夹逼准则专题")
    expect(conflictBox.textContent).toContain("我的未保存本地草稿")
    // Save button MUST be disabled while conflict is unresolved
    expect(saveBtn().disabled).toBe(true)

    // Copy draft works
    const copyBtn = Array.from(conflictBox.querySelectorAll<HTMLButtonElement>("button")).find((b) =>
      b.textContent?.includes("复制我的草稿"),
    )!
    await act(async () => {
      copyBtn.click()
    })
    expect(clipboardWrite).toHaveBeenCalledWith(expect.stringContaining("我的未保存本地草稿"))

    // Rebase draft onto latest ("保留当前草稿") unlocks Save and submits with latest updated_at
    const keepDraftBtn = Array.from(conflictBox.querySelectorAll<HTMLButtonElement>("button")).find((b) =>
      b.textContent?.includes("保留当前草稿"),
    )!
    act(() => {
      keepDraftBtn.click()
    })
    expect(saveBtn().disabled).toBe(false)

    await act(async () => {
      saveBtn().click()
    })
    expect(mockUpdateMistake).toHaveBeenNthCalledWith(
      2,
      "nb-d12",
      "m-1",
      expect.objectContaining({
        user_note: "我的未保存本地草稿",
        base_updated_at: serverLatest.updated_at,
        expected: {
          user_note: serverLatest.user_note,
          tags: serverLatest.tags,
          reasons: serverLatest.reasons,
        },
      }),
    )

    // Consecutive normal save succeeds with updated timestamp
    const freshTextarea = container.querySelector<HTMLTextAreaElement>('textarea[placeholder*="错因笔记"]')!
    act(() => {
      setTextareaValue(freshTextarea, "连续第二次保存成功")
    })
    await act(async () => {
      saveBtn().click()
    })
    expect(mockUpdateMistake).toHaveBeenNthCalledWith(
      3,
      "nb-d12",
      "m-1",
      expect.objectContaining({
        user_note: "连续第二次保存成功",
        base_updated_at: rebasedSaved.updated_at,
      }),
    )
  })

  it("blocks stale knowledge_point overwrite on 409 and preserves user's attempted topic alongside server latest", async () => {
    const initial = makeMistake({ id: "m-2", notebook_id: "nb-d12-topic" })
    const serverLatest = makeMistake({
      id: "m-2",
      notebook_id: "nb-d12-topic",
      knowledge_point: "另一端已保存的新板块",
      updated_at: "2026-12-28T02:00:00.000000Z",
    })

    mockBrowseMistakes.mockResolvedValueOnce(makePage([initial]))
    mockUpdateMistake.mockRejectedValueOnce(
      Object.assign(new Error("这道题的资料已在其他窗口更新，未覆盖最新内容。"), {
        status: 409,
        code: "mistake_edit_conflict",
        detail: {
          code: "mistake_edit_conflict",
          message: "这道题的资料已在其他窗口更新，未覆盖最新内容。",
          latest: serverLatest,
        },
      }),
    )
    vi.spyOn(window, "prompt").mockReturnValue("本地刚改的板块")

    await act(async () => {
      root.render(<MistakeBookView notebookId="nb-d12-topic" notebookTitle="高等数学" />)
    })

    const topicBtn = container.querySelector<HTMLButtonElement>('button[aria-label="编辑知识板块 初始板块"]')!
    await act(async () => {
      topicBtn.click()
    })

    expect(mockUpdateMistake).toHaveBeenCalledWith(
      "nb-d12-topic",
      "m-2",
      expect.objectContaining({
        knowledge_point: "本地刚改的板块",
        base_updated_at: initial.updated_at,
        expected_knowledge_point: "初始板块",
      }),
    )

    const topicConflictBox = container.querySelector<HTMLElement>('[data-testid="mistake-topic-conflict-m-2"]')!
    expect(topicConflictBox).not.toBeNull()
    expect(topicConflictBox.textContent).toContain("另一端已保存的新板块")
    expect(topicConflictBox.textContent).toContain("本地刚改的板块")

    // Clicking "采用最新板块" dismisses conflict and keeps server latest
    const adoptBtn = Array.from(topicConflictBox.querySelectorAll<HTMLButtonElement>("button")).find((b) =>
      b.textContent?.includes("采用最新板块"),
    )!
    act(() => {
      adoptBtn.click()
    })
    expect(container.querySelector('[data-testid="mistake-topic-conflict-m-2"]')).toBeNull()
    expect(container.textContent).toContain("另一端已保存的新板块")
  })
})
