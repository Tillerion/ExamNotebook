// @vitest-environment jsdom
import { act, useEffect } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { PresentationView } from "./PresentationView"
import { ForgeFeedActions } from "./ForgeFeedActions"
import { ForgeFeedList } from "./ForgeFeedList"
import type { ForgeFeedItem, PresentationItem } from "./forgeApi"

vi.mock("./ForgeModelPicker", () => ({
  ForgeModelPicker: ({
    onChange,
  }: {
    onChange?: (sel: Record<string, unknown>, meta: { available: boolean; label: string }) => void
  }) => {
    useEffect(() => {
      onChange?.(
        {
          provider_kind: "hub",
          provider_id: "prov-1",
          model: "demo-ppt-model",
          reasoning_effort: "medium",
        },
        { available: true, label: "Demo API · Demo PPT Model" },
      )
    }, [onChange])
    return <div data-testid="mock-model-picker">Demo API · Demo PPT Model</div>
  },
}))

vi.mock("./ForgeSourcePicker", () => ({
  ForgeSourcePicker: ({ label }: { label?: string }) => (
    <div data-testid="mock-source-picker">{label}</div>
  ),
  useForgeSourceSelection: () => ({
    sources: [],
    selectedSourceIds: [],
    setSelectedSourceIds: vi.fn(),
  }),
}))

vi.mock("../markdown", () => ({
  RichMarkdownDocument: ({ content }: { content: string }) => <div data-testid="mock-rich-md">{content}</div>,
  SafeMarkdownContent: ({ content }: { content: string }) => <div data-testid="mock-safe-md">{content}</div>,
}))

vi.mock("../tabs/tabProtection", () => ({
  useTabWork: () => {},
}))

vi.mock("./paneActive", () => ({
  usePaneActive: () => true,
}))

vi.mock("../ReaderBar", () => ({
  ReaderSlot: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  ReaderSubpage: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  useTouchWorkspace: () => false,
}))

const mockListPresentations = vi.fn<(...args: unknown[]) => Promise<PresentationItem[]>>()
const mockDeletePresentation = vi.fn()
const mockGenerateVisual = vi.fn()
const mockUpdateTheme = vi.fn()
const mockDownloadForgeFileBlob = vi.fn()

vi.mock("./forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./forgeApi")>()
  return {
    ...actual,
    listPresentations: (...args: unknown[]) => mockListPresentations(...args),
    deletePresentation: (...args: unknown[]) => mockDeletePresentation(...args),
    generatePresentationSlideVisual: (...args: unknown[]) => mockGenerateVisual(...args),
    updatePresentationTheme: (...args: unknown[]) => mockUpdateTheme(...args),
    downloadForgeFileBlob: (...args: unknown[]) => mockDownloadForgeFileBlob(...args),
  }
})

function makeDeck(overrides: Partial<PresentationItem> = {}): PresentationItem {
  return {
    id: "pres-1",
    notebook_id: "nb-ppt",
    title: "信号与系统复习",
    theme: "academic_blue",
    output_mode: "full_deck",
    difficulty: "default",
    config: {},
    slides: [
      {
        index: 5,
        layout: "diagram_focus",
        section_tag: "01",
        title: "采样定理示意",
        subtitle: "避免频谱混叠",
        bullets: ["采样频率大于两倍最高频率"],
        cards: [],
        steps: [],
        metrics: [],
        visual_kind: "svg",
        visual_code: "",
        visual_id: "fig-3",
        visual_brief: "绘制采样频谱示意图",
        visual_status: "placeholder",
        visual_error: "",
        formula_latex: "",
        speaker_notes: "",
      },
    ],
    slide_count: 1,
    outline_markdown: "",
    meta: {},
    source_ids: [],
    conversation_ids: [],
    revision: 2,
    created_at: "2026-12-28T01:00:00Z",
    updated_at: "2026-12-28T02:00:00Z",
    ...overrides,
  }
}

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  if (typeof HTMLDialogElement !== "undefined") {
    HTMLDialogElement.prototype.showModal = function () {
      this.setAttribute("open", "")
    }
    HTMLDialogElement.prototype.close = function () {
      this.removeAttribute("open")
    }
  }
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
  vi.clearAllMocks()
})

describe("PresentationView & ForgeFeedActions J09 version protection", () => {
  it("confirms snapshot version before deleting, rejects stale 409 without dropping deck, and fills SVG by 1-based page position with right-panel sync", async () => {
    const deck = makeDeck()
    const onForgeDataChanged = vi.fn()
    mockListPresentations.mockResolvedValue([deck])
    mockDeletePresentation.mockRejectedValueOnce(
      Object.assign(new Error("演示文稿已更新，未删除。请刷新后重新确认。"), { status: 409 }),
    )
    const filledDeck = makeDeck({
      revision: 3,
      updated_at: "2026-12-28T02:05:00Z",
      slides: [
        {
          ...deck.slides[0],
          visual_code: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><rect width="100" height="50"/></svg>',
          visual_status: "ready",
        },
      ],
    })
    mockGenerateVisual.mockResolvedValueOnce(filledDeck)
    const themedDeck = makeDeck({
      revision: 3,
      theme: "dark_tech",
      updated_at: "2026-12-28T02:06:00Z",
      slides: filledDeck.slides,
    })
    mockUpdateTheme.mockResolvedValueOnce(themedDeck)

    await act(async () => {
      root.render(
        <PresentationView
          notebookId="nb-ppt"
          notebookTitle="信号与系统"
          onForgeDataChanged={onForgeDataChanged}
        />,
      )
    })

    // Item 133 SelectDropdown theme switcher must remain intact
    const themeTrigger = container.querySelector<HTMLButtonElement>('[aria-label="切换 PPT 配色主题"]')
    expect(themeTrigger).not.toBeNull()

    // Click delete -> opens explicit version confirmation dialog
    const deleteBtn = container.querySelector<HTMLButtonElement>('button[aria-label="删除 PPT"]')!
    expect(deleteBtn).not.toBeNull()
    act(() => {
      deleteBtn.click()
    })
    expect(document.body.textContent).toContain("确定删除《信号与系统复习》v2？")

    const confirmBtn = Array.from(document.body.querySelectorAll<HTMLButtonElement>("button")).find(
      (b) => b.textContent?.trim() === "确认删除",
    )!
    await act(async () => {
      confirmBtn.click()
    })

    expect(mockDeletePresentation).toHaveBeenCalledWith("nb-ppt", deck)
    expect(container.textContent).toContain("演示文稿已更新，未删除。请刷新后重新确认。")
    // Deck must remain visible after 409 rejection
    expect(container.textContent).toContain("信号与系统复习")

    // Click fill SVG -> must pass 1-based position (1, NOT stale slide.index=5) + intent="fill" + version guards
    const genBtn = container.querySelector<HTMLButtonElement>('[data-testid="ppt-svg-generate-5"]')!
    expect(genBtn).not.toBeNull()
    await act(async () => {
      genBtn.click()
    })

    expect(mockGenerateVisual).toHaveBeenCalledWith(
      "nb-ppt",
      "pres-1",
      1,
      expect.objectContaining({
        intent: "fill",
        base_revision: 2,
        visual_id: "fig-3",
        expected_status: "placeholder",
      }),
    )
    expect(onForgeDataChanged).toHaveBeenCalledTimes(1)

    // Switch theme via Item 133 SelectDropdown -> must also notify right panel
    act(() => {
      themeTrigger!.click()
    })
    const darkOption = Array.from(document.body.querySelectorAll<HTMLElement>('[role="option"]')).find((el) =>
      el.textContent?.includes("深空科技"),
    )!
    expect(darkOption).toBeDefined()
    await act(async () => {
      darkOption.click()
    })
    expect(mockUpdateTheme).toHaveBeenCalledWith("nb-ppt", "pres-1", "dark_tech")
    expect(onForgeDataChanged).toHaveBeenCalledTimes(2)
  })

  it("ForgeFeedActions deletes presentation using confirmed entry snapshot and refreshes feed on 409 conflict", async () => {
    const entry: ForgeFeedItem = {
      kind: "presentation",
      id: "pres-9",
      title: "离散数学总复习",
      subtitle: "8 页",
      badge: "教学 PPT",
      model: "demo-model",
      revision: 4,
      updated_at: "2026-12-28T03:00:00Z",
    }
    const trigger = document.createElement("button")
    container.appendChild(trigger)
    const onChanged = vi.fn()
    const onDismiss = vi.fn()
    mockDeletePresentation.mockRejectedValueOnce(
      Object.assign(new Error("演示文稿已更新，未删除。请刷新后重新确认。"), { status: 409 }),
    )

    act(() => {
      root.render(
        <ForgeFeedActions
          notebookId="nb-ppt"
          target={{ entry, trigger, left: 20, top: 20 }}
          onDismiss={onDismiss}
          onOpen={vi.fn()}
          onOpenSource={vi.fn()}
          onChanged={onChanged}
        />,
      )
    })

    const deleteMenuItem = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).find(
      (b) => b.textContent?.trim() === "删除",
    )!
    act(() => {
      deleteMenuItem.click()
    })

    expect(document.body.textContent).toContain("离散数学总复习 · v4")
    const confirmBtn = Array.from(document.body.querySelectorAll<HTMLButtonElement>("button")).find(
      (b) => b.textContent?.trim() === "确认删除",
    )!
    await act(async () => {
      confirmBtn.click()
    })

    expect(mockDeletePresentation).toHaveBeenCalledWith("nb-ppt", entry)
    expect(onChanged).toHaveBeenCalledTimes(1)
    expect(onDismiss).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain("演示文稿已更新，未删除。请刷新后重新确认。")
  })

  it("J10: PresentationView and ForgeFeedList surface missing-visual export warnings instead of silent success", async () => {
    const deck = makeDeck()
    mockListPresentations.mockResolvedValue([deck])
    mockDownloadForgeFileBlob.mockResolvedValueOnce(
      "已发起保存，但第 2、4 页缺少配图。请检查这些页面的图示后重新导出。",
    )

    await act(async () => {
      root.render(
        <PresentationView notebookId="nb-ppt" notebookTitle="信号与系统" />,
      )
    })

    // Click primary PPTX export button in PresentationView
    const pptxBtn = Array.from(container.querySelectorAll<HTMLButtonElement>("button")).find((b) =>
      b.textContent?.includes("导出 .pptx"),
    )!
    expect(pptxBtn).toBeDefined()
    await act(async () => {
      pptxBtn.click()
    })
    expect(container.textContent).toContain("第 2、4 页缺少配图")
    expect(container.textContent).not.toContain("已发起保存可编辑 PowerPoint")

    // Verify ForgeFeedList -> ForgeFeedActions also surfaces missing-visual notice banner
    mockDownloadForgeFileBlob.mockResolvedValueOnce(
      "已发起保存，但第 3 页缺少配图。请检查这些页面的图示后重新导出。",
    )
    const feedEntry: ForgeFeedItem = {
      kind: "presentation",
      id: "pres-2",
      title: "数字电路精讲",
      subtitle: "6 页",
      badge: "教学 PPT",
      model: "demo-model",
      revision: 1,
      updated_at: "2026-12-28T03:00:00Z",
    }
    act(() => {
      root.render(
        <ForgeFeedList
          notebookId="nb-ppt"
          entries={[feedEntry]}
          onOpen={vi.fn()}
          onOpenSource={vi.fn()}
          onChanged={vi.fn()}
        />,
      )
    })
    const moreBtn = container.querySelector<HTMLButtonElement>('button[aria-label="数字电路精讲的操作"]')!
    act(() => {
      moreBtn.click()
    })
    const pdfMenuItem = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).find((b) =>
      b.textContent?.includes("导出高清 PDF"),
    )!
    await act(async () => {
      pdfMenuItem.click()
    })
    expect(container.textContent).toContain("数字电路精讲 · 已发起保存，但第 3 页缺少配图")
  })
})
