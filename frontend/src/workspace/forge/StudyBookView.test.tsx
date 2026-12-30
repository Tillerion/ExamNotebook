// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import * as cloud from "../../cloud/client"
import type { BookDetailItem, BookSummaryItem } from "./forgeApi"

vi.mock("./forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./forgeApi")>()
  return {
    ...actual,
    listStudyBooks: vi.fn(),
    getStudyBook: vi.fn(),
    patchStudyBookReaderState: vi.fn(),
    updateStudyBookConfig: vi.fn(),
    switchStudyBookChapterStyle: vi.fn(),
    compileStudyBookChapter: vi.fn(),
    updateStudyBookOutline: vi.fn(),
    suggestStudyBookChapterGoals: vi.fn(),
    previewBookBudget: vi.fn().mockResolvedValue({ book_tokens: 400000, chapter_count: 2, chapter_tokens: 100000 }),
    previewChapter: vi.fn().mockResolvedValue({
      title: "索引", sources: [], gaps: [], max_chunks: 120, max_chars: 31000,
      budget: { book_tokens: 200000, chapter_count: 2, chapter_tokens: 50000, used_tokens: 125 },
    }),
    rewriteStudyBookBlock: vi.fn(),
    updateStudyBookBlockManual: vi.fn(),
    generateStudyBookWidget: vi.fn(),
    askStudyBookCompanion: vi.fn(),
    createBookmark: vi.fn(),
  }
})

vi.mock("./ForgeModelPicker", () => ({
  ForgeModelPicker: ({ onChange }: { onChange?: (sel: Record<string, unknown>, meta: { available: boolean; label: string }) => void }) => {
    void onChange
    return <div data-testid="mock-model-picker" />
  },
}))

vi.mock("./PublishForgeSourceButton", () => ({
  PublishForgeSourceButton: () => <button type="button">加入课程来源</button>,
}))

import { BookBudgetPreview } from "./ChapterMaterialPreview"
import * as forgeApi from "./forgeApi"
import { StudyBookView, clearStudyBookCaches } from "./StudyBookView"

const mockSummary: BookSummaryItem = {
  id: "book-1",
  notebook_id: "nb-1",
  title: "数据库系统核心精讲",
  subtitle: "事务与索引",
  depth_preset: "standard",
  status: "active",
  total_chapters: 2,
  ready_chapters: 1,
  skipped_chapters: 0,
  failed_chapters: 0,
  revision: 1,
  meta: { editorial_version: 2 },
  created_at: "2026-12-09T00:00:00Z",
  updated_at: "2026-12-09T00:00:00Z",
}

const mockDetail: BookDetailItem = {
  id: "book-1",
  notebook_id: "nb-1",
  title: "数据库系统核心精讲",
  subtitle: "事务与索引",
  depth_preset: "standard",
  status: "active",
  config: { depth_preset: "standard", writing_style: "beginner_vivid" },
  meta: { editorial_version: 2, chapter_styles: { "ch-1": "beginner_vivid" } },
  source_ids: [],
  conversation_ids: [],
  revision: 1,
  chapters: [
    {
      id: "ch-1",
      book_id: "book-1",
      chapter_index: 1,
      title: "ACID 与事务隔离级别",
      goal: "理解四种隔离级别",
      status: "ready",
      priority_flag: "focus",
      estimated_minutes: 8,
      key_concepts: ["ACID", "脏读"],
      error_message: "",
      compiled_model: "Mock · fast",
      revision: 1,
      created_at: "2026-12-09T00:00:00Z",
      updated_at: "2026-12-09T00:00:00Z",
      blocks: [
        {
          id: "blk-intro",
          chapter_id: "ch-1",
          book_id: "book-1",
          block_index: 1,
          block_type: "intro",
          title: "导语",
          content: {
            summary_markdown: "事务像共享账本里的交通规则。",
            learning_goals: ["脏读是读到未提交草稿", "不可重复读是同行值变化", "幻读是范围行数变化"],
            prerequisite_hint: "",
          },
          source_refs: ["讲义1.md"],
          revision: 1,
          created_at: "2026-12-09T00:00:00Z",
          updated_at: "2026-12-09T00:00:00Z",
        },
        {
          id: "blk-sec-1",
          chapter_id: "ch-1",
          book_id: "book-1",
          block_index: 2,
          block_type: "concept",
          title: "1.1 并发读写为何互相踩脚",
          content: {
            markdown: "纯文本段落：==无公式段落里的重点高亮==。\n\n含公式与代码段落：==脏读是读到未提交草稿==，而代码 `a == b` 与公式 $x == y$ 保持原样。",
            key_takeaway: "",
            visual_kind: "none",
            visual_code: "",
          },
          source_refs: ["讲义1.md"],
          revision: 1,
          created_at: "2026-12-09T00:00:00Z",
          updated_at: "2026-12-09T00:00:00Z",
        },
        {
          id: "blk-legacy-ll",
          chapter_id: "ch-1",
          book_id: "book-1",
          block_index: 3,
          block_type: "looseleaf_ref",
          title: "旧版活页PPT",
          content: { asset_kind: "presentation", asset_id: "ppt-1", asset_title: "旧版活页PPT", note: "" },
          source_refs: [],
          revision: 1,
          created_at: "2026-12-09T00:00:00Z",
          updated_at: "2026-12-09T00:00:00Z",
        },
        {
          id: "blk-quiz",
          chapter_id: "ch-1",
          book_id: "book-1",
          block_index: 4,
          block_type: "checkpoint_quiz",
          title: "本章轻测",
          content: {
            questions: [
              {
                id: "q-1",
                question_type: "single_choice",
                stem: "多出新行属于哪种异常？",
                options: ["A. 脏读", "B. 不可重复读", "C. 幻读", "D. 丢失更新"],
                answer: "C",
                explanation: "范围查询增删行是幻读。",
                knowledge_point: "幻读",
              },
              {
                id: "q-2",
                question_type: "single_choice",
                stem: "以下关于两级映像与数据独立性的表述哪项最准确？",
                options: [
                  "A. 外模式/模式映像保证逻辑独立性，修改全局逻辑结构时应用程序无需大改",
                  "B. 模式/内模式映像保证逻辑独立性，修改物理存储结构时外模式必然重写",
                  "C. 外模式/内模式映像直接把用户视图绑定到磁盘块编号以减少索引开销",
                  "D. 两级映像仅在分布式数据库生效，单机关系型数据库不使用三层模式",
                ],
                answer: "A",
                explanation: "外逻内物。",
                knowledge_point: "三级模式",
              },
              {
                id: "q-3", question_type: "single_choice", stem: "合计数据？",
                options: ["送检 40 件、合格 36 件", "送检 50 件、合格 40 件", "送检 50 件、合格 44 件"],
                answer: "B", explanation: "两组合计", knowledge_point: "合计",
              },
            ],
          },
          source_refs: [],
          revision: 1,
          created_at: "2026-12-09T00:00:00Z",
          updated_at: "2026-12-09T00:00:00Z",
        },
        {
          id: "blk-fc",
          chapter_id: "ch-1",
          book_id: "book-1",
          block_index: 5,
          block_type: "flashcards",
          title: "重点记忆卡",
          content: {
            cards: [
              {
                id: "fc-1",
                card_type: "qa",
                front: "Undo Log 保障哪项性质？",
                back: "原子性（A）与 MVCC。",
                hint: "",
              },
            ],
          },
          source_refs: [],
          revision: 1,
          created_at: "2026-12-09T00:00:00Z",
          updated_at: "2026-12-09T00:00:00Z",
        },
      ],
    },
  ],
  reader_state: {
    last_chapter_id: "ch-1",
    completed_chapters: [],
    quiz_answers: {},
    block_notes: {},
    saved_mistakes: [],
    saved_flashcards: [],
    updated_at: "2026-12-09T00:00:00Z",
  },
  created_at: "2026-12-09T00:00:00Z",
  updated_at: "2026-12-09T00:00:00Z",
}

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  window.localStorage.clear()
  clearStudyBookCaches()
  vi.clearAllMocks()
  vi.mocked(forgeApi.listStudyBooks).mockResolvedValue([mockSummary])
  vi.mocked(forgeApi.getStudyBook).mockResolvedValue(mockDetail)
  vi.mocked(forgeApi.patchStudyBookReaderState).mockResolvedValue(mockDetail.reader_state)

  container = document.createElement("div")
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => {
    root.unmount()
  })
  container.remove()
})

describe("StudyBookView editorial redesign & entry-bug regressions", () => {
  it.each([
    { personal: true, forge: true },
    { personal: true, forge: false },
    { personal: false, forge: true },
    { personal: false, forge: false },
  ])("keeps source selection and gates chapter preview by Forge access $personal/$forge", async ({ personal, forge }) => {
    const profile = vi.spyOn(cloud, "isPersonalCloud").mockReturnValue(personal)
    const access = vi.spyOn(cloud, "supports").mockImplementation(feature => feature === "forge" && forge)
    try {
      vi.mocked(forgeApi.getStudyBook).mockResolvedValue({ ...mockDetail, source_ids: ["source-1"] })
      await act(async () => {
        root.render(<StudyBookView notebookId="nb-1" notebookTitle="数据库原理"
          focusMode="view" focusAssetId="book-1" focusNonce={1} />)
      })
      expect(container.textContent).toContain("本章取材")
      expect(container.textContent).toContain("核对全书资料与版本")
      if (forge) {
        await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="本章选材预览"] button')!.click())
        expect(container.textContent).toContain("本章预计使用 125")
        expect(container.querySelector(".sn-quiz-selector")).toBeNull()
      }
      expect(container.querySelector('[aria-label="本章选材预览"]') !== null).toBe(forge)
    } finally {
      access.mockRestore()
      profile.mockRestore()
    }
  })

  it("refreshes jobs when a manual save discovers a compile started in another window", async () => {
    const refresh = vi.fn()
    vi.mocked(forgeApi.updateStudyBookBlockManual).mockResolvedValue({
      ...mockDetail,
      chapters: [{ ...mockDetail.chapters[0], status: "compiling" }],
    })
    await act(async () => {
      root.render(
        <StudyBookView notebookId="nb-1" notebookTitle="数据库原理" focusMode="view"
          focusAssetId="book-1" focusNonce={1} onForgeDataChanged={refresh} />,
      )
    })
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-section-menu-toggle-blk-sec-1"]')!.click()
    })
    for (const label of ["手动编辑", "保存修改"]) {
      await act(async () => {
        Array.from(container.querySelectorAll("button")).find((b) => b.textContent === label)!.click()
      })
    }
    expect(forgeApi.updateStudyBookBlockManual).toHaveBeenCalledOnce()
    const original = mockDetail.chapters[0].blocks[1]
    expect(vi.mocked(forgeApi.updateStudyBookBlockManual).mock.calls[0][4]).toEqual({
      title: original.title, content: { markdown: original.content.markdown },
      base_revision: original.revision, base_title: original.title, base_markdown: original.content.markdown,
    })
    expect(refresh).toHaveBeenCalledOnce()
  })

  it("keeps the draft and its original revision when a newer block arrives while editing", async () => {
    const original = mockDetail.chapters[0].blocks[1]
    const renderBook = (refreshNonce: number) => root.render(
      <StudyBookView notebookId="nb-1" notebookTitle="数据库原理" focusMode="view"
        focusAssetId="book-1" focusNonce={1} refreshNonce={refreshNonce} />,
    )
    await act(async () => { renderBook(1) })
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-section-menu-toggle-blk-sec-1"]')!.click()
    })
    const click = async (label: string) => act(async () => {
      Array.from(container.querySelectorAll("button")).find((b) => b.textContent === label)!.click()
    })
    await click("手动编辑")
    const newer = { ...original, title: "另一窗口", revision: 2, content: { markdown: "新手稿" } }
    vi.mocked(forgeApi.getStudyBook).mockResolvedValue({
      ...mockDetail, chapters: [{ ...mockDetail.chapters[0], blocks: [newer] }],
    })
    await act(async () => { renderBook(2) })
    vi.mocked(forgeApi.updateStudyBookBlockManual).mockRejectedValueOnce(
      Object.assign(new Error("本节已有新版本，本次未保存。"), { status: 409 }),
    )
    await click("保存修改")
    expect(vi.mocked(forgeApi.updateStudyBookBlockManual).mock.calls[0][4]).toMatchObject({
      base_revision: 1, base_title: original.title, base_markdown: original.content.markdown,
    })
    expect(container.querySelector<HTMLTextAreaElement>("textarea.sn-mono")?.value).toBe(original.content.markdown)
    expect(container.textContent).toContain("本次未保存")
    expect(container.textContent).not.toContain("已保存你的手动修改")
  })

  it("never falls back to Create form while detail is loading after summary cache is populated", async () => {
    // Step 1: Prime summary cache by mounting once in create mode (simulates user clicking Studio tile first)
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="create"
          focusNonce={1}
        />,
      )
    })
    expect(container.querySelector('[data-testid="book-create-title"]')).not.toBeNull()

    // Step 2: Now hold getStudyBook pending and open book-1 in view mode
    let resolveDetail!: (d: BookDetailItem) => void
    vi.mocked(forgeApi.getStudyBook).mockImplementationOnce(
      () => new Promise<BookDetailItem>((resolve) => { resolveDetail = resolve }),
    )

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId="book-1"
          focusNonce={2}
        />,
      )
    })

    // Must show loading skeleton — NEVER the Create form!
    expect(container.querySelector('[data-testid="book-loading-skeleton"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="book-create-title"]')).toBeNull()

    // Resolve detail -> renders Direction C paper sheet cleanly
    await act(async () => {
      resolveDetail(mockDetail)
    })
    expect(container.querySelector('[data-testid="book-chapter-sheet"]')).not.toBeNull()
  })

  it("stays inside an opened book when refreshNonce ticks even if tab originally had focusMode=create", async () => {
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="create"
          focusNonce={10}
          refreshNonce={0}
        />,
      )
    })

    // User clicks existing book pill in header to open book-1
    const pill = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("数据库系统核心精讲"),
    )
    expect(pill).toBeTruthy()
    await act(async () => {
      pill!.click()
    })
    expect(container.querySelector('[data-testid="book-chapter-sheet"]')).not.toBeNull()

    // Background refreshNonce ticks (e.g. job update / forge refresh) — must NOT boot user back to Create form!
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="create"
          focusNonce={10}
          refreshNonce={1}
        />,
      )
    })
    expect(container.querySelector('[data-testid="book-chapter-sheet"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="book-create-title"]')).toBeNull()
  })

  it("renders Direction C paper sheet with hideable tools, click-toggled triangle section menu, tucked flashcards, no looseleaf, and safe ==highlights==", async () => {
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId="book-1"
          focusNonce={1}
        />,
      )
    })

    // 1. Top action bar hidden by default, opens via triangle toggle
    expect(container.querySelector('[data-testid="book-tools-drawer"]')).toBeNull()
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-tools-toggle-btn"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-tools-drawer"]')).not.toBeNull()

    // 2. Legacy looseleaf_ref block & attach button are completely absent
    expect(container.textContent).not.toContain("旧版活页PPT")
    expect(container.textContent).not.toContain("夹入本课已有成果")

    // 3. Click-toggled triangle section menu reveals rewrite + notes (not visible before click)
    expect(container.querySelector('[data-testid="book-section-menu-blk-sec-1"]')).toBeNull()
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-section-menu-toggle-blk-sec-1"]')?.click()
    })
    const secMenu = container.querySelector('[data-testid="book-section-menu-blk-sec-1"]')
    expect(secMenu).not.toBeNull()
    expect(secMenu!.textContent).toContain("通俗改写本节")
    expect(secMenu!.textContent).toContain("批注")

    // 4. Both chapter-end Quiz AND Flashcards are collapsed by default in the unified dock
    expect(container.querySelector('[data-testid="book-block-checkpoint_quiz"]')).toBeNull()
    expect(container.querySelector('[data-testid="book-flashcards-drawer"]')).toBeNull()

    // Open Quiz tab -> short 4-option question uses 2-col grid (2x2, never 3+1); long 4-option uses 1-col stack
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-quiz-toggle-btn"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-block-checkpoint_quiz"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="book-quiz-opts-q-1"]')?.className).toContain("is-two-col")
    expect(container.querySelector('[data-testid="book-quiz-opts-q-2"]')?.className).toContain("is-one-col")

    const choice = container.querySelectorAll<HTMLButtonElement>('[data-testid="book-quiz-opts-q-3"] button')[1]
    const entry = { selected: "送检 50 件、合格 40 件", is_correct: true, revealed: true }
    vi.mocked(forgeApi.patchStudyBookReaderState).mockResolvedValueOnce({
      ...mockDetail.reader_state, quiz_answers: { "blk-quiz:q-3": entry },
    })
    await act(async () => { choice.click() })
    expect(forgeApi.patchStudyBookReaderState).toHaveBeenCalledWith("nb-1", "book-1", {
      quiz_answers: { "blk-quiz:q-3": entry },
    })
    expect(choice.classList.contains("is-right")).toBe(true)

    // Switch to Flashcards tab -> renders drawer + batch save button
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-flashcards-toggle-btn"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-flashcards-drawer"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="book-save-all-cards-btn"]')).not.toBeNull()
    expect(container.textContent).toContain("Undo Log 保障哪项性质")

    // 4b. Chapter footer Read & Doubt toggles update reader state cleanly
    vi.mocked(forgeApi.patchStudyBookReaderState).mockResolvedValueOnce({
      ...mockDetail.reader_state,
      chapter_doubts: { "ch-1": "" },
    })
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-footer-doubt-btn"]')?.click()
    })
    expect(forgeApi.patchStudyBookReaderState).toHaveBeenCalledWith("nb-1", "book-1", {
      chapter_doubts: { "ch-1": "" },
    })
    expect(container.querySelector('[data-testid="book-doubt-memo-bar"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="book-toc-filter-doubt-btn"]')?.textContent).toContain("仅看存疑 (1)")

    // 5. ==highlight== becomes <mark class="sn-book-hl"> even in plain paragraphs without math, while code/math == stay untouched
    const marks = Array.from(container.querySelectorAll("mark.sn-book-hl")).map((m) => m.textContent)
    expect(marks).toContain("无公式段落里的重点高亮")
    expect(marks).toContain("脏读是读到未提交草稿")
    expect(marks.some((t) => t?.includes("a == b") || t?.includes("x == y"))).toBe(false)
  })

  it("supports 9 concise styles with cached chapter variant instant-switch, explicit AI confirm for ungenerated styles, and per-section restyle chips", async () => {
    const multiVariantDetail: BookDetailItem = {
      ...mockDetail,
      meta: {
        ...mockDetail.meta,
        chapter_styles: { "ch-1": "follow_personalization" },
        chapter_available_styles: {
          "ch-1": [
            { style: "follow_personalization", compiled_model: "Mock", updated_at: "2026-12-09T00:00:00Z" },
            { style: "beginner_vivid", compiled_model: "Mock", updated_at: "2026-12-09T00:05:00Z" },
          ],
        },
      },
    }
    const switchedToVividDetail: BookDetailItem = {
      ...multiVariantDetail,
      meta: {
        ...multiVariantDetail.meta,
        chapter_styles: { "ch-1": "beginner_vivid" },
      },
      chapters: [
        {
          ...multiVariantDetail.chapters[0],
          blocks: multiVariantDetail.chapters[0].blocks.map((b) =>
            b.id === "blk-sec-1"
              ? { ...b, title: "费曼通俗版 · 事务隔离直觉" }
              : b,
          ),
        },
      ],
    }
    vi.mocked(forgeApi.getStudyBook).mockResolvedValueOnce(multiVariantDetail)
    vi.mocked(forgeApi.switchStudyBookChapterStyle).mockResolvedValueOnce(switchedToVividDetail)

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId="book-1"
          focusNonce={1}
        />,
      )
    })

    // Running header shows current style + 2-version badge
    const styleBtn = container.querySelector<HTMLButtonElement>('[data-testid="book-style-toggle-btn"]')
    expect(styleBtn?.textContent).toContain("跟随设置")
    expect(container.querySelector('[data-testid="book-style-variant-count"]')?.textContent).toBe("2版")

    // Open style versions popover -> displays all 9 concise style chips
    await act(async () => {
      styleBtn?.click()
    })
    const popover = container.querySelector('[data-testid="book-style-popover"]')
    expect(popover).not.toBeNull()
    for (const label of ["跟随设置", "费曼通俗", "演进故事", "苏格拉底", "循循善诱", "严谨学术", "案例实战", "做题大师", "极简讲义"]) {
      expect(popover!.textContent).toContain(label)
    }

    // Clicking an ungenerated style ("做题大师") MUST NOT silently call updateStudyBookConfig; it shows explicit AI generate confirm!
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-chapter-style-opt-exam_master"]')?.click()
    })
    expect(forgeApi.updateStudyBookConfig).not.toHaveBeenCalled()
    expect(container.querySelector('[data-testid="book-style-generate-confirm"]')?.textContent).toContain("生成本章「做题大师」版")

    // Clicking an already-generated style ("费曼通俗") immediately switches chapter content via switchStudyBookChapterStyle!
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-chapter-style-opt-beginner_vivid"]')?.click()
    })
    expect(forgeApi.switchStudyBookChapterStyle).toHaveBeenCalledWith("nb-1", "book-1", "ch-1", {
      writing_style: "beginner_vivid",
    })
    expect(container.textContent).toContain("费曼通俗版 · 事务隔离直觉")

    // Per-section triangle menu -> "换风格重写" expands all 9 concise style chips
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-section-menu-toggle-blk-sec-1"]')?.click()
    })
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-block-restyle-toggle-blk-sec-1"]')?.click()
    })
    const restyleBar = container.querySelector('[data-testid="book-block-restyle-bar-blk-sec-1"]')
    expect(restyleBar).not.toBeNull()
    expect(restyleBar!.textContent).toContain("演进故事")
    expect(restyleBar!.textContent).toContain("苏格拉底")
    expect(restyleBar!.textContent).toContain("极简讲义")
  })

  it("defaults to single-page paginated mode, switches layouts/effects/speeds via click popover, persists prefs, and auto-downgrades spread below 980px", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1440 })
    Object.defineProperty(window, "innerHeight", { configurable: true, value: 900 })

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId="book-1"
          focusNonce={1}
        />,
      )
    })

    // Default mode: single-page paginated, cover effect, standard speed
    const stage = container.querySelector('[data-testid="book-paginated-stage"]')
    expect(stage).not.toBeNull()
    expect(stage?.getAttribute("data-effective-layout")).toBe("single")
    expect(stage?.getAttribute("data-turn-effect")).toBe("cover")
    expect(stage?.getAttribute("data-turn-speed")).toBe("standard")
    expect(container.querySelector('[data-testid="book-page-indicator"]')?.textContent).toContain("第 1 /")

    // Popover closed by default (click-toggled, never hover)
    expect(container.querySelector('[data-testid="book-layout-popover"]')).toBeNull()
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-layout-toggle-btn"]')?.click()
    })
    const popover = container.querySelector('[data-testid="book-layout-popover"]')
    expect(popover).not.toBeNull()

    // Switch to double-page spread on wide stage (1440px >= 980px) -> shows hardcover spine
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-layout-opt-spread"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-paginated-stage"]')?.getAttribute("data-effective-layout")).toBe("spread")
    expect(container.querySelector('[data-testid="book-spread-spine"]')).not.toBeNull()

    // Test all 5 effects & 3 speeds
    for (const eff of ["flip3d", "slide", "fade", "none", "cover"] as const) {
      await act(async () => {
        container.querySelector<HTMLButtonElement>(`[data-testid="book-effect-opt-${eff}"]`)?.click()
      })
      expect(container.querySelector('[data-testid="book-paginated-stage"]')?.getAttribute("data-turn-effect")).toBe(eff)
    }
    for (const spd of ["fast", "slow", "standard"] as const) {
      await act(async () => {
        container.querySelector<HTMLButtonElement>(`[data-testid="book-speed-opt-${spd}"]`)?.click()
      })
      expect(container.querySelector('[data-testid="book-paginated-stage"]')?.getAttribute("data-turn-speed")).toBe(spd)
    }

    // Switch to flip3d + fast, then switch to scroll and back to spread -> preferences persist
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-effect-opt-flip3d"]')?.click()
      container.querySelector<HTMLButtonElement>('[data-testid="book-speed-opt-fast"]')?.click()
    })
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-layout-opt-scroll"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-scroll-stage"]')).not.toBeNull()
    expect(container.querySelector('[data-testid="book-paginated-stage"]')).toBeNull()

    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-layout-opt-spread"]')?.click()
    })

    // Unmount and remount on a narrow window (< 980px): spread preference persists and auto-downgrades to single page!
    await act(async () => {
      root.unmount()
    })
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 820 })
    root = createRoot(container)
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId="book-1"
          focusNonce={2}
        />,
      )
    })

    const narrowStage = container.querySelector('[data-testid="book-paginated-stage"]')
    expect(narrowStage?.getAttribute("data-effective-layout")).toBe("single")
    expect(narrowStage?.getAttribute("data-turn-effect")).toBe("flip3d")
    expect(narrowStage?.getAttribute("data-turn-speed")).toBe("fast")
    expect(container.querySelector('[data-testid="book-spread-spine"]')).toBeNull()

    // Open layout popover on narrow screen -> shows explicit auto-downgrade notice
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-layout-toggle-btn"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-spread-downgrade-hint"]')).not.toBeNull()
  })

  it("turns pages via keyboard and edge click without interfering with center prose selection or inputs, and crosses chapter boundaries", async () => {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 1440 })
    Object.defineProperty(window, "innerHeight", { configurable: true, value: 900 })

    const twoChapterDetail: BookDetailItem = {
      ...mockDetail,
      chapters: [
        mockDetail.chapters[0],
        {
          id: "ch-2",
          book_id: "book-1",
          chapter_index: 2,
          title: "B+ 树索引与查询优化",
          goal: "掌握聚簇索引",
          status: "pending",
          priority_flag: "normal",
          estimated_minutes: 10,
          key_concepts: ["B+树"],
          error_message: "",
          compiled_model: "",
          revision: 1,
          created_at: "2026-12-09T00:00:00Z",
          updated_at: "2026-12-09T00:00:00Z",
          blocks: [],
        },
      ],
    }
    vi.mocked(forgeApi.getStudyBook).mockResolvedValueOnce(twoChapterDetail)

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId="book-1"
          focusNonce={1}
        />,
      )
    })

    // Simulate a 3-page chapter via scrollWidth on the column flow
    const flowEl = container.querySelector<HTMLElement>('[data-testid="book-col-flow"]')!
    Object.defineProperty(flowEl, "scrollWidth", { configurable: true, value: 2150 })
    // Trigger re-measure by toggling layout speed or dispatching resize-like state update via effect
    await act(async () => {
      // Append a benign comment to trigger MutationObserver re-measure
      flowEl.appendChild(document.createComment("measure"))
      await new Promise((r) => setTimeout(r, 90))
    })

    expect(container.querySelector('[data-testid="book-page-indicator"]')?.textContent).toContain("/ 3 页")

    // Clicking center prose NEVER turns the page
    const proseEl = container.querySelector<HTMLElement>(".sn-book-paper-prose")!
    await act(async () => {
      proseEl.click()
    })
    expect(container.querySelector('[data-testid="book-page-indicator"]')?.textContent).toContain("第 1 / 3 页")

    // Outer right edge click advances to page 2
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-edge-next-btn"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-page-indicator"]')?.textContent).toContain("第 2 / 3 页")

    // Active text selection blocks edge click so dragging to select text near edges never accidentally turns pages
    const origGetSelection = window.getSelection
    window.getSelection = (() => ({
      isCollapsed: false,
      toString: () => "选中的核心概念",
      removeAllRanges: () => {},
    })) as unknown as typeof window.getSelection
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-edge-next-btn"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-page-indicator"]')?.textContent).toContain("第 2 / 3 页")
    window.getSelection = origGetSelection

    // Keyboard ArrowRight advances to page 3, then ArrowRight again seamlessly jumps to Chapter 2!
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }))
    })
    expect(container.querySelector('[data-testid="book-page-indicator"]')?.textContent).toContain("第 3 / 3 页")

    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }))
    })
    // Now on Chapter 2 (uncompiled pending prompt)
    expect(container.textContent).toContain("B+ 树索引与查询优化")
    expect(container.querySelector('[data-testid="book-chapter-pending-card"]')).not.toBeNull()

    // Keyboard ArrowLeft from Chapter 2 page 1 jumps back to Chapter 1!
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }))
    })
    expect(container.textContent).toContain("ACID 与事务隔离级别")
  })

  it("supports AI chapter goal fill, selective outline chapter compile via ForgeJob with book model/effort, and batch compile modal", async () => {
    const draftBook: BookDetailItem = {
      ...mockDetail,
      id: "book-draft",
      status: "outline_draft",
      config: {
        depth_preset: "standard",
        writing_style: "beginner_vivid",
        provider_kind: "hub",
        provider_id: "prov-b",
        recipient_revision: "rev-b",
        model: "custom-pro-b",
        reasoning_effort: "high",
      },
      chapters: [
        { ...mockDetail.chapters[0], id: "d-ch-1", chapter_index: 1, title: "关系模型", goal: "掌握关系代数", status: "pending", blocks: [] },
        { ...mockDetail.chapters[0], id: "d-ch-2", chapter_index: 2, title: "规范化理论", goal: "掌握 BCNF", status: "pending", blocks: [] },
        { ...mockDetail.chapters[0], id: "d-ch-3", chapter_index: 3, title: "故障恢复（待补）", goal: "", status: "pending", blocks: [] },
      ],
    }
    vi.mocked(forgeApi.listStudyBooks).mockResolvedValue([
      { ...mockSummary, id: "book-draft", status: "outline_draft", total_chapters: 3, ready_chapters: 0 },
    ])
    vi.mocked(forgeApi.getStudyBook).mockResolvedValue(draftBook)
    vi.mocked(forgeApi.suggestStudyBookChapterGoals).mockResolvedValue({
      items: [
        {
          index: 3,
          title: "故障恢复（待补）",
          goal: "掌握 ARIES 日志三阶段与检查点机制。",
          key_concepts: ["ARIES", "WAL"],
          estimated_minutes: 14,
        },
      ],
      model: "custom-pro-b",
      provider_name: "Custom B",
    })
    vi.mocked(forgeApi.updateStudyBookOutline).mockImplementation(async (_nb, _bid, payload) => ({
      ...draftBook,
      chapters: draftBook.chapters.map((c, i) => ({
        ...c,
        title: payload.chapters[i]?.title ?? c.title,
        goal: payload.chapters[i]?.goal ?? c.goal,
      })),
    }))
    const startJobMock = vi.fn().mockResolvedValue({
      id: "fjob_123",
      notebook_id: "nb-1",
      kind: "study_book_compile_all",
      title: "批量编排 2 章",
      state: "queued",
      stage_label: "已加入队列",
      progress_pct: 5,
      model_label: "Custom B · custom-pro-b (high)",
      target_asset_id: "book-draft",
      result_id: "book-draft",
      result_kind: "study_book",
      result_title: draftBook.title,
      result_count: null,
      error_message: null,
      created_at: "2026-12-10T00:00:00Z",
      updated_at: "2026-12-10T00:00:00Z",
      finished_at: null,
    })

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId="book-draft"
          focusNonce={1}
          onStartForgeJob={startJobMock}
        />,
      )
    })

    // 1. Click AI 补目标 on Chapter 3 (empty goal) -> fills goal automatically!
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-outline-suggest-row-2"]')?.click()
    })
    expect(forgeApi.suggestStudyBookChapterGoals).toHaveBeenCalledTimes(1)
    const goalInputs = container.querySelectorAll<HTMLInputElement>(".sn-book-outline-goal-input")
    expect(goalInputs[2]?.value).toContain("ARIES")

    // 2. Check custom mode -> select Chapter 1 and Chapter 2 ONLY (leave Chapter 3 placeholder uncompiled!)
    // Also move Chapter 2 down and back up to verify checkbox selection moves WITH the chapter!
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-compile-mode-custom"]')?.click()
    })
    await act(async () => {
      container.querySelector<HTMLInputElement>('[data-testid="book-outline-check-1"]')?.click()
    })
    const downBtns = container.querySelectorAll<HTMLButtonElement>('button[aria-label="下移章节"]')
    await act(async () => {
      downBtns[1]?.click()
    })
    expect(container.querySelector<HTMLInputElement>('[data-testid="book-outline-check-2"]')?.checked).toBe(true)
    expect(container.querySelector<HTMLInputElement>('[data-testid="book-outline-check-1"]')?.checked).toBe(false)
    const upBtns = container.querySelectorAll<HTMLButtonElement>('button[aria-label="上移章节"]')
    await act(async () => {
      upBtns[2]?.click()
    })
    expect(container.querySelector<HTMLInputElement>('[data-testid="book-outline-check-1"]')?.checked).toBe(true)
    expect(container.querySelector<HTMLInputElement>('[data-testid="book-outline-check-2"]')?.checked).toBe(false)
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-confirm-outline-btn"]')?.click()
    })

    expect(startJobMock).toHaveBeenCalledTimes(1)
    const [jobKind, _jobTitle, jobPayload] = startJobMock.mock.calls[0]
    expect(jobKind).toBe("study_book_compile_all")
    expect(jobPayload.book_id).toBe("book-draft")
    expect(jobPayload.chapter_ids).toEqual(["d-ch-1", "d-ch-2"])
    expect(jobPayload.confirm_outline).toBe(true)
    expect(jobPayload.provider_id).toBe("prov-b")
    expect(jobPayload.model).toBe("custom-pro-b")
    expect(jobPayload.reasoning_effort).toBe("high")

    // 3. In reading mode, clicking 批量编排章节 opens modal allowing custom subset compile
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-compile-all-btn"]')?.click()
    })
    expect(container.querySelector('[data-testid="book-batch-compile-modal"]')).not.toBeNull()
    expect(container.textContent).toContain("全书上限 400,000")
  })

  it("clears all failure banners during and after recompiling a previously failed chapter (including right-side retry & job dismiss)", async () => {
    const failedBook: BookDetailItem = {
      ...mockDetail,
      id: "book-failed-retry",
      status: "paused_error",
      meta: {
        ...mockDetail.meta,
        pause_reason: "连续 2 章编译失败，已触发保护熔断并保留已完成章节，可稍后一键续编。",
        consecutive_failures: 2,
      },
      reader_state: {
        ...mockDetail.reader_state,
        last_chapter_id: "ch-2",
      },
      chapters: [
        mockDetail.chapters[0],
        {
          ...mockDetail.chapters[0],
          id: "ch-2",
          book_id: "book-failed-retry",
          chapter_index: 2,
          title: "锁协议与死锁处理",
          goal: "理解两阶段锁与死锁检测",
          status: "failed",
          error_message: "上次上游模型超时 (504)",
          compiled_model: "",
          blocks: [],
        },
      ],
    }

    const recoveredBook: BookDetailItem = {
      ...failedBook,
      status: "completed",
      meta: {
        ...mockDetail.meta,
        consecutive_failures: 0,
      },
      chapters: [
        failedBook.chapters[0],
        {
          ...failedBook.chapters[1],
          status: "ready",
          error_message: "",
          compiled_model: "Mock · fast",
          blocks: [
            {
              id: "blk-ch2-intro",
              chapter_id: "ch-2",
              book_id: failedBook.id,
              block_index: 1,
              block_type: "intro",
              title: "导语",
              content: { summary_markdown: "第 2 章已成功重新编排！", learning_goals: ["理解并发控制"] },
              source_refs: [],
              revision: 1,
              created_at: "2026-12-10T00:05:00Z",
              updated_at: "2026-12-10T00:05:00Z",
            },
          ],
        },
      ],
    }

    let currentBookState: BookDetailItem = failedBook
    vi.mocked(forgeApi.listStudyBooks).mockResolvedValue([
      {
        ...mockSummary,
        id: failedBook.id,
        status: "paused_error",
        total_chapters: 2,
        ready_chapters: 1,
        failed_chapters: 1,
        meta: failedBook.meta,
      },
    ])
    vi.mocked(forgeApi.getStudyBook).mockImplementation(async () => currentBookState)

    const runningJob: forgeApi.ForgeJob = {
      id: "fjob_retry_2",
      notebook_id: "nb-1",
      kind: "study_book_compile_chapter",
      title: "编排第 2 章",
      state: "generating",
      stage_label: "正在重新编排第 2 章…",
      progress_pct: 45,
      model_label: "Mock · fast",
      target_asset_id: failedBook.id,
      result_id: failedBook.id,
      result_kind: "study_book",
      result_title: failedBook.title,
      result_count: null,
      error_message: null,
      created_at: "2026-12-10T00:02:00Z",
      updated_at: "2026-12-10T00:02:05Z",
      finished_at: null,
    }
    const failedJob1: forgeApi.ForgeJob = {
      ...runningJob,
      id: "fjob_fail_1",
      state: "failed",
      stage_label: "生成失败",
      error_message: "上次上游模型超时 (504)",
      created_at: "2026-12-10T00:01:00Z",
      updated_at: "2026-12-10T00:01:10Z",
      finished_at: "2026-12-10T00:01:10Z",
    }

    const startJobMock = vi.fn().mockResolvedValue(runningJob)

    // Mount while job1 is running, then transition job1 -> failed so top-level error banner appears too
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[{ ...failedJob1, state: "generating", error_message: null }]}
          onStartForgeJob={startJobMock}
        />,
      )
    })
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[failedJob1]}
          onStartForgeJob={startJobMock}
        />,
      )
    })

    // Confirm initial failure prompts are visible before recompile
    expect(container.querySelector('[data-testid="book-chapter-failed-alert"]')?.textContent).toContain(
      "上次上游模型超时",
    )
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("上次上游模型超时")
    expect(container.querySelector(".sn-book-pause-banner")).not.toBeNull()
    expect(container.querySelector('[data-testid="book-toc-ch-2"]')?.textContent).toContain("编译失败")

    // Case A: User clicks 立即编排第 2 章正文 -> ALL failure prompts vanish IMMEDIATELY during compilation!
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="book-compile-chapter-btn"]')?.click()
    })
    expect(startJobMock).toHaveBeenCalledTimes(1)
    expect(container.querySelector('[data-testid="book-chapter-failed-alert"]')).toBeNull()
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(container.querySelector(".sn-book-pause-banner")).toBeNull()
    expect(container.querySelector('[data-testid="book-toc-ch-2"]')?.textContent).toContain("正在编排中")
    expect(container.querySelector('[data-testid="book-toc-ch-2"]')?.textContent).not.toContain("编译失败")

    // Case B: New job runs & completes -> chapter body renders and ZERO error alerts remain
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[runningJob]}
          onStartForgeJob={startJobMock}
        />,
      )
    })
    currentBookState = recoveredBook
    const completedJob: forgeApi.ForgeJob = {
      ...runningJob,
      state: "completed",
      stage_label: "编排完成",
      progress_pct: 100,
      result_count: 2,
      finished_at: "2026-12-10T00:02:30Z",
    }
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[completedJob]}
          onStartForgeJob={startJobMock}
        />,
      )
    })

    expect(container.textContent).toContain("第 2 章已成功重新编排")
    expect(container.querySelector('[data-testid="book-chapter-failed-alert"]')).toBeNull()
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(container.querySelector(".sn-book-pause-banner")).toBeNull()

    // Case C: Even if the completed job card is later dismissed and an older failed job remained in the list,
    // the top-level error alert MUST NOT resurrect!
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[failedJob1]}
          onStartForgeJob={startJobMock}
        />,
      )
    })
    expect(container.querySelector('[role="alert"]')).toBeNull()
  })

  it("clears top and card failure alerts when retried externally via right-side Studio progress panel", async () => {
    const failedBook: BookDetailItem = {
      ...mockDetail,
      id: "book-ext-retry",
      status: "active",
      reader_state: { ...mockDetail.reader_state, last_chapter_id: "ch-2" },
      chapters: [
        mockDetail.chapters[0],
        {
          ...mockDetail.chapters[0],
          id: "ch-2",
          book_id: "book-ext-retry",
          chapter_index: 2,
          title: "日志与故障恢复",
          goal: "理解 WAL 与 ARIES",
          status: "failed",
          error_message: "网络波动中断",
          compiled_model: "",
          blocks: [],
        },
      ],
    }
    const recoveredBook: BookDetailItem = {
      ...failedBook,
      status: "completed",
      chapters: [
        failedBook.chapters[0],
        {
          ...failedBook.chapters[1],
          status: "ready",
          error_message: "",
          compiled_model: "Mock · fast",
          blocks: [
            {
              id: "blk-ext-ok",
              chapter_id: "ch-2",
              book_id: failedBook.id,
              block_index: 1,
              block_type: "intro",
              title: "导语",
              content: { summary_markdown: "右侧重试后已成功编排！", learning_goals: ["目标一"] },
              source_refs: [],
              revision: 1,
              created_at: "2026-12-10T01:05:00Z",
              updated_at: "2026-12-10T01:05:00Z",
            },
          ],
        },
      ],
    }

    let currentBookState: BookDetailItem = failedBook
    vi.mocked(forgeApi.listStudyBooks).mockResolvedValue([
      {
        ...mockSummary,
        id: failedBook.id,
        status: "active",
        total_chapters: 2,
        ready_chapters: 1,
        failed_chapters: 1,
        meta: failedBook.meta,
      },
    ])
    vi.mocked(forgeApi.getStudyBook).mockImplementation(async () => currentBookState)

    const job1Running: forgeApi.ForgeJob = {
      id: "fjob_ext_1",
      notebook_id: "nb-1",
      kind: "study_book_compile_chapter",
      title: "编排第 2 章",
      state: "generating",
      stage_label: "编排中",
      progress_pct: 40,
      model_label: "Mock · fast",
      target_asset_id: failedBook.id,
      result_id: failedBook.id,
      result_kind: "study_book",
      result_title: failedBook.title,
      result_count: null,
      error_message: null,
      created_at: "2026-12-10T01:00:00Z",
      updated_at: "2026-12-10T01:00:05Z",
      finished_at: null,
    }
    const job1Failed: forgeApi.ForgeJob = {
      ...job1Running,
      state: "failed",
      stage_label: "生成失败",
      error_message: "网络波动中断",
      finished_at: "2026-12-10T01:00:10Z",
    }
    const job2Retry: forgeApi.ForgeJob = {
      ...job1Running,
      id: "fjob_ext_2",
      state: "generating",
      created_at: "2026-12-10T01:01:00Z",
      updated_at: "2026-12-10T01:01:05Z",
    }

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[job1Running]}
        />,
      )
    })
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[job1Failed]}
        />,
      )
    })
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("网络波动中断")
    expect(container.querySelector('[data-testid="book-chapter-failed-alert"]')).not.toBeNull()

    // User clicks 重试 on the right-side Studio panel (external retry — no click inside StudyBookView!)
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[job2Retry]}
        />,
      )
    })
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(container.querySelector('[data-testid="book-chapter-failed-alert"]')).toBeNull()

    currentBookState = recoveredBook
    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="数据库原理"
          focusMode="view"
          focusAssetId={failedBook.id}
          focusNonce={1}
          forgeJobs={[
            {
              ...job2Retry,
              state: "completed",
              progress_pct: 100,
              result_count: 2,
              finished_at: "2026-12-10T01:01:20Z",
            },
          ]}
        />,
      )
    })
    expect(container.textContent).toContain("右侧重试后已成功编排")
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(container.querySelector('[data-testid="book-chapter-failed-alert"]')).toBeNull()
  })

  it("renders decoupled widget placeholder with one-click generation and independent widget_mode control", async () => {
    const placeholderBook: BookDetailItem = {
      ...mockDetail,
      id: "book-p1-widget",
      chapters: [
        {
          ...mockDetail.chapters[0],
          blocks: [
            mockDetail.chapters[0].blocks[0],
            {
              ...mockDetail.chapters[0].blocks[1],
              id: "blk-p1-concept",
              content: {
                markdown: "归并排序时间复杂度为 $O(n \\log n)$。",
                key_takeaway: "稳定排序",
                visual_kind: "none",
                visual_code: "",
                widgets: [
                  {
                    widget_id: "w-merge",
                    title: "归并排序分治步进器",
                    goal: "点击观察分治合并过程",
                    status: "placeholder",
                    html: "",
                    revision: 1,
                  },
                ],
              },
            },
          ],
        },
      ],
    }
    const readyBook: BookDetailItem = {
      ...placeholderBook,
      chapters: [
        {
          ...placeholderBook.chapters[0],
          blocks: [
            placeholderBook.chapters[0].blocks[0],
            {
              ...placeholderBook.chapters[0].blocks[1],
              revision: 2,
              content: {
                ...placeholderBook.chapters[0].blocks[1].content,
                widgets: [
                  {
                    widget_id: "w-merge",
                    title: "归并排序分治步进器",
                    goal: "点击观察分治合并过程",
                    status: "ready",
                    html: "<div id=\"ok\">merge-ready</div>",
                    revision: 2,
                  },
                ],
              },
            },
          ],
        },
      ],
    }

    vi.mocked(forgeApi.listStudyBooks).mockResolvedValueOnce([
      { ...mockSummary, id: "book-p1-widget" },
    ])
    vi.mocked(forgeApi.getStudyBook).mockResolvedValueOnce(placeholderBook)
    vi.mocked(forgeApi.generateStudyBookWidget).mockResolvedValueOnce(readyBook)

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-1"
          notebookTitle="算法分析"
          focusMode="view"
          focusAssetId="book-p1-widget"
          focusNonce={1}
        />,
      )
    })

    const placeholder = container.querySelector('[data-testid="book-widget-placeholder-w-merge"]')
    expect(placeholder).not.toBeNull()
    expect(placeholder?.textContent).toContain("归并排序分治步进器")

    const genBtn = container.querySelector('[data-testid="book-widget-generate-w-merge"]') as HTMLButtonElement | null
    expect(genBtn).not.toBeNull()
    await act(async () => {
      genBtn?.click()
    })

    expect(forgeApi.generateStudyBookWidget).toHaveBeenCalledWith(
      "nb-1",
      "book-p1-widget",
      "ch-1",
      "blk-p1-concept",
      "w-merge",
      expect.any(Object),
    )
    expect(container.querySelector('[data-testid="book-widget-ready-w-merge"]')).not.toBeNull()
  })

  it("collapses outline chapters by default on narrow mobile screens and supports single-row & expand-all toggles", async () => {
    const origInnerWidth = window.innerWidth
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 390 })
    try {
      const draftBook: BookDetailItem = {
        ...mockDetail,
        id: "book-mobile-outline",
        status: "outline_draft",
        subtitle: "专为期末总复习打造的系统化长篇教材导览说明文字",
        chapters: [
          {
            ...mockDetail.chapters[0],
            id: "m-ch-1",
            chapter_index: 1,
            title: "关系代数与查询优化核心原理",
            goal: "掌握选择、投影、连接算子的等价变换与代价估算方法",
            priority_flag: "focus",
            status: "pending",
            blocks: [],
          },
          {
            ...mockDetail.chapters[0],
            id: "m-ch-2",
            chapter_index: 2,
            title: "事务隔离级别与并发控制协议",
            goal: "辨析脏读、不可重复读、幻读与 MVCC 实现",
            priority_flag: "normal",
            status: "pending",
            blocks: [],
          },
        ],
      }
      vi.mocked(forgeApi.listStudyBooks).mockResolvedValueOnce([
        { ...mockSummary, id: draftBook.id, status: "outline_draft" },
      ])
      vi.mocked(forgeApi.getStudyBook).mockResolvedValueOnce(draftBook)

      await act(async () => {
        root.render(
          <StudyBookView
            notebookId="nb-1"
            notebookTitle="数据库原理"
            focusMode="view"
            focusAssetId={draftBook.id}
            focusNonce={1}
          />,
        )
      })

      // Outer outline card uses .sn-plan-form and sticky submit bar uses .sn-plan-submit
      expect(container.querySelector(".sn-plan-form.sn-book-outline-card")).not.toBeNull()
      expect(container.querySelector('[data-testid="book-outline-submit-bar"].sn-plan-submit')).not.toBeNull()

      // Both chapters start collapsed on 390px mobile
      expect(container.querySelector('[data-testid="book-outline-row-0"]')?.getAttribute("data-expanded")).toBe("false")
      expect(container.querySelector('[data-testid="book-outline-row-1"]')?.getAttribute("data-expanded")).toBe("false")
      expect(container.querySelector('[data-testid="book-outline-row-goal-0"]')).toBeNull()

      // Tap chapter 1 toggle -> expands chapter 1 with AutoGrowTextarea goal & AI 补目标 button
      await act(async () => {
        container.querySelector<HTMLButtonElement>('[data-testid="book-outline-toggle-0"]')?.click()
      })
      expect(container.querySelector('[data-testid="book-outline-row-0"]')?.getAttribute("data-expanded")).toBe("true")
      expect(container.querySelector('[data-testid="book-outline-row-1"]')?.getAttribute("data-expanded")).toBe("false")
      const goalArea = container.querySelector<HTMLTextAreaElement>('[data-testid="book-outline-row-goal-0"]')
      expect(goalArea?.tagName).toBe("TEXTAREA")
      expect(container.querySelector('[data-testid="book-outline-suggest-row-0"]')).not.toBeNull()

      // Click 展开全部 -> expands all chapters; click again -> 收起全部
      const expandAllBtn = container.querySelector<HTMLButtonElement>('[data-testid="book-outline-expand-all-btn"]')
      expect(expandAllBtn?.textContent).toBe("展开全部")
      await act(async () => {
        expandAllBtn?.click()
      })
      expect(container.querySelector('[data-testid="book-outline-row-0"]')?.getAttribute("data-expanded")).toBe("true")
      expect(container.querySelector('[data-testid="book-outline-row-1"]')?.getAttribute("data-expanded")).toBe("true")
      expect(expandAllBtn?.textContent).toBe("收起全部")

      await act(async () => {
        expandAllBtn?.click()
      })
      expect(container.querySelector('[data-testid="book-outline-row-0"]')?.getAttribute("data-expanded")).toBe("false")
      expect(container.querySelector('[data-testid="book-outline-row-1"]')?.getAttribute("data-expanded")).toBe("false")
    } finally {
      Object.defineProperty(window, "innerWidth", { configurable: true, value: origInnerWidth })
    }
  })
})

it("checks the source version again before jumping from chapter evidence", async () => {
  const open = vi.fn()
  const item = { id: "source-a", filename: "讲义.pdf", version: 1, page: 7, location: "第 7 页", excerpt: "隔离机制" }
  const sources = { ...item, notebook_id: "nb-1", index_status: "ready" }
  const meta = { ...mockDetail.meta, chapter_evidence: { "ch-1": { sources: [item], gaps: ["缺少实验条件"] } } }
  vi.mocked(forgeApi.getStudyBook).mockResolvedValue({ ...mockDetail, meta })
  await act(async () => {
    root.render(<StudyBookView notebookId="nb-1" notebookTitle="数据库原理" focusMode="view"
      focusAssetId="book-1" focusNonce={1} onOpenSource={open} />)
  })
  const button = Array.from(container.querySelectorAll("button")).find(b => b.textContent?.includes("讲义.pdf v1"))!
  expect(container.textContent).toContain("缺少实验条件")
  const fetchMock = vi.spyOn(globalThis, "fetch")
  try {
    for (const version of [1, 2]) {
      fetchMock.mockResolvedValueOnce(new Response(JSON.stringify([{ ...sources, version }])))
      await act(async () => { button.click() })
    }
    expect(open).toHaveBeenCalledTimes(1)
    expect(open).toHaveBeenCalledWith("source-a", 7)
    expect(container.textContent).toContain("已换版或不可用")
  } finally {
    fetchMock.mockRestore()
  }
})


it("waits for the picker to complete a legacy hub revision and ignores late budgets", async () => {
  const budget = vi.mocked(forgeApi.previewBookBudget)
  budget.mockClear()
  const hub = { provider_kind: "hub" as const, provider_id: "one", model: "demo" }
  await act(async () => root.render(<BookBudgetPreview notebook="nb" book="b" selection={hub} />))
  expect(budget).not.toHaveBeenCalled()
  let late!: () => void
  budget.mockImplementationOnce(() => new Promise((_resolve, reject) => { late = () => reject(Error("late")) }))
  await act(async () => root.render(<BookBudgetPreview notebook="nb" book="b" selection={{...hub, recipient_revision:"v1"}} />))
  expect(budget).toHaveBeenCalledTimes(1)
  await act(async () => root.render(<BookBudgetPreview notebook="nb" book="b" selection={{provider_kind:"codex_siwc"}} />))
  await act(async () => late())
  expect(budget).toHaveBeenCalledTimes(2)
  expect(container.textContent).toContain("全书上限")
})

it("exits the legacy budget waiting state if no hub recipient becomes available", async () => {
  vi.useFakeTimers()
  try {
    const budget = vi.mocked(forgeApi.previewBookBudget)
    budget.mockClear()
    await act(async () => root.render(<BookBudgetPreview notebook="nb" book="b"
      selection={{provider_kind:"hub", provider_id:"missing"}} />))
    await act(async () => { await vi.advanceTimersByTimeAsync(5001) })
    expect(budget).not.toHaveBeenCalled()
    expect(container.textContent).toContain("无法核对全书资料额度")
  } finally {
    vi.useRealTimers()
  }
})
