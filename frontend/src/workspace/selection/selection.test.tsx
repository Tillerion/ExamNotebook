// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useRef } from "react"
import {
  computeFloatingAnchor,
  PassageSelectionBar,
  SelectionActionBar,
  useTextSelection,
} from "./index"
import { BookSelectionBar } from "../forge/BookSelectionBar"
import { ReaderSelectionToolbar } from "../forge/ReaderSelectionToolbar"

;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true

vi.mock("../forge/forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../forge/forgeApi")>()
  return {
    ...actual,
    createBookmark: vi.fn().mockResolvedValue({ id: "bm-1" }),
    createFlashcard: vi.fn().mockResolvedValue({ id: "fc-1" }),
  }
})

function mockRect(top = 240, left = 200, width = 140, height = 22): DOMRect {
  return {
    x: left,
    y: top,
    top,
    left,
    width,
    height,
    right: left + width,
    bottom: top + height,
    toJSON: () => ({}),
  } as DOMRect
}

function selectNode(node: Node, rect: DOMRect = mockRect()): Range {
  const range = document.createRange()
  range.selectNodeContents(node)
  range.getBoundingClientRect = () => rect
  range.getClientRects = () => [rect] as unknown as DOMRectList
  const origClone = range.cloneRange.bind(range)
  range.cloneRange = () => {
    const cloned = origClone()
    cloned.getBoundingClientRect = () => rect
    cloned.getClientRects = () => [rect] as unknown as DOMRectList
    return cloned
  }

  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  return range
}

function makeVisible(el: HTMLElement, rect: DOMRect = mockRect(0, 0, 800, 600)) {
  el.getClientRects = () => [rect] as unknown as DOMRectList
  el.getBoundingClientRect = () => rect
}

describe("Unified selection kernel & integrated toolbars", () => {
  let host: HTMLDivElement
  let root: Root | null = null

  beforeEach(() => {
    vi.useFakeTimers()
    host = document.createElement("div")
    host.className = "sn-workspace"
    host.setAttribute("data-fusion", "desktop")
    document.body.appendChild(host)
    Object.defineProperty(window, "innerWidth", { value: 1280, configurable: true })
    Object.defineProperty(window, "innerHeight", { value: 800, configurable: true })
  })

  afterEach(() => {
    if (root) {
      act(() => {
        root!.unmount()
      })
      root = null
    }
    window.getSelection()?.removeAllRanges()
    document.body.innerHTML = ""
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  function mount(node: React.ReactNode) {
    root = createRoot(host)
    act(() => {
      root!.render(node)
    })
  }

  it("debounces selectionchange, ignores Ctrl/Ctrl+C, dismisses on Escape, and excludes editable zones", () => {
    function Harness() {
      const ref = useRef<HTMLDivElement>(null)
      const { selection, dismiss } = useTextSelection({ containerRef: ref, debounceMs: 120 })
      return (
        <div ref={ref} data-testid="harness">
          <p data-testid="prose">这是可读正文内容用于划词测试。</p>
          <input data-testid="editable-input" defaultValue="输入框内容" />
          <textarea data-testid="editable-textarea" defaultValue="文本域内容" />
          <div data-testid="editable-div" contentEditable suppressContentEditableWarning>
            可编辑富文本
          </div>
          <div className="cm-editor">
            <div className="cm-content" data-testid="cm-content">
              CodeMirror 笔记内容
            </div>
          </div>
          <SelectionActionBar
            selection={selection}
            actions={[{ id: "ask", label: "问 AI", primary: true, onSelect: () => {} }]}
            onDismiss={dismiss}
          />
        </div>
      )
    }

    mount(<Harness />)
    const container = host.querySelector<HTMLElement>('[data-testid="harness"]')!
    makeVisible(container)

    // 1. Trigger via selectionchange (debounced 120ms)
    const prose = host.querySelector<HTMLElement>('[data-testid="prose"]')!
    act(() => {
      selectNode(prose.firstChild!)
      document.dispatchEvent(new Event("selectionchange"))
    })
    expect(host.querySelector('[data-testid="selection-action-bar"]')).toBeNull()

    act(() => {
      vi.advanceTimersByTime(125)
    })
    const bar = host.querySelector<HTMLElement>('[data-testid="selection-action-bar"]')
    expect(bar).not.toBeNull()
    expect(bar?.dataset.mode).toBe("floating")

    // 2. Pressing Control or Ctrl+C must NOT dismiss the toolbar!
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Control", ctrlKey: true }))
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "c", ctrlKey: true }))
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift", shiftKey: true }))
    })
    expect(host.querySelector('[data-testid="selection-action-bar"]')).not.toBeNull()

    // 3. Pressing Escape MUST dismiss it.
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }))
    })
    expect(host.querySelector('[data-testid="selection-action-bar"]')).toBeNull()

    // 4. Selections inside editable / CodeMirror controls are strictly excluded.
    for (const selector of ['[data-testid="editable-div"]', '[data-testid="cm-content"]']) {
      const target = host.querySelector<HTMLElement>(selector)!
      act(() => {
        selectNode(target.firstChild!)
        document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }))
        vi.advanceTimersByTime(150)
      })
      expect(host.querySelector('[data-testid="selection-action-bar"]')).toBeNull()
    }
  })

  it("switches to mobile bottom dock with close button on 390px / non-desktop fusion", () => {
    host.setAttribute("data-fusion", "phone")
    Object.defineProperty(window, "innerWidth", { value: 390, configurable: true })

    function MobileHarness() {
      const ref = useRef<HTMLDivElement>(null)
      const { selection, dismiss } = useTextSelection({ containerRef: ref })
      return (
        <div ref={ref} data-testid="mobile-harness">
          <p data-testid="mobile-prose">移动端长按选词测试内容</p>
          <SelectionActionBar
            selection={selection}
            actions={[{ id: "ask", label: "问 AI", primary: true, onSelect: () => {} }]}
            onDismiss={dismiss}
          />
        </div>
      )
    }

    mount(<MobileHarness />)
    const container = host.querySelector<HTMLElement>('[data-testid="mobile-harness"]')!
    makeVisible(container)
    const prose = host.querySelector<HTMLElement>('[data-testid="mobile-prose"]')!

    act(() => {
      selectNode(prose.firstChild!)
      document.dispatchEvent(new Event("selectionchange"))
      vi.advanceTimersByTime(130)
    })

    const bar = host.querySelector<HTMLElement>('[data-testid="selection-action-bar"]')
    expect(bar).not.toBeNull()
    expect(bar?.dataset.mode).toBe("dock")
    const closeBtn = host.querySelector<HTMLButtonElement>('[data-testid="selection-dock-close-btn"]')
    expect(closeBtn).not.toBeNull()

    act(() => {
      closeBtn!.click()
    })
    expect(host.querySelector('[data-testid="selection-action-bar"]')).toBeNull()
  })

  it("BookSelectionBar includes formula-faithful Copy first and works via selectionchange", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    })
    const onAsk = vi.fn()
    const onSaveNote = vi.fn()
    const onRewrite = vi.fn()

    function BookHarness() {
      const ref = useRef<HTMLDivElement>(null)
      return (
        <div ref={ref} data-testid="book-container">
          <section data-book-block-id="blk-1">
            <p
              data-testid="book-p"
              dangerouslySetInnerHTML={{
                __html:
                  '效用函数 <span class="katex"><span class="katex-mathml"><math><semantics><mrow>U=xy</mrow><annotation encoding="application/x-tex">U = xy</annotation></semantics></math></span><span class="katex-html">U=xy</span></span> 递增',
              }}
            />
          </section>
          <BookSelectionBar
            containerRef={ref}
            notebookId="nb-1"
            bookTitle="微观经济学"
            chapterIndex={1}
            chapterTitle="消费者选择"
            getBlockInfo={() => ({ title: "效用函数", markdown: "md" })}
            onAskCompanion={onAsk}
            onSaveToNote={onSaveNote}
            onRewriteSection={onRewrite}
          />
        </div>
      )
    }

    mount(<BookHarness />)
    const container = host.querySelector<HTMLElement>('[data-testid="book-container"]')!
    makeVisible(container)
    const p = host.querySelector<HTMLElement>('[data-testid="book-p"]')!

    act(() => {
      selectNode(p)
      document.dispatchEvent(new Event("selectionchange"))
      vi.advanceTimersByTime(130)
    })

    const bar = host.querySelector<HTMLElement>('[data-testid="book-selection-toolbar"]')
    expect(bar).not.toBeNull()
    const labels = Array.from(bar!.querySelectorAll("button")).map((b) => b.textContent?.trim())
    expect(labels).toEqual(["复制", "问 AI", "存为笔记", "加入收藏", "改写本节"])

    const copyBtn = host.querySelector<HTMLButtonElement>('[data-testid="book-sel-copy-btn"]')!
    await act(async () => {
      copyBtn.click()
      await Promise.resolve()
    })
    expect(writeText).toHaveBeenCalledWith("效用函数 $U = xy$ 递增")
    expect(copyBtn.textContent?.trim()).toBe("已复制")

    act(() => {
      vi.advanceTimersByTime(1250)
    })
    expect(copyBtn.textContent?.trim()).toBe("复制")
  })

  it("ReaderSelectionToolbar shows 收藏 & 制闪卡 even without sourceId and keeps bar open on Ctrl+C", () => {
    const onAskTutor = vi.fn()

    function ReaderHarness() {
      const ref = useRef<HTMLDivElement>(null)
      return (
        <div ref={ref} data-testid="reader-container">
          <article data-testid="report-article">精讲报告中的关键考点推导过程</article>
          <ReaderSelectionToolbar
            containerRef={ref}
            notebookId="nb-1"
            sourceTitle="核心考点精讲报告"
            onAskTutor={onAskTutor}
          />
        </div>
      )
    }

    mount(<ReaderHarness />)
    const container = host.querySelector<HTMLElement>('[data-testid="reader-container"]')!
    makeVisible(container)
    const article = host.querySelector<HTMLElement>('[data-testid="report-article"]')!

    act(() => {
      selectNode(article.firstChild!)
      document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }))
    })

    const bar = host.querySelector<HTMLElement>('[data-testid="reader-selection-toolbar"]')
    expect(bar).not.toBeNull()
    const labels = Array.from(bar!.querySelectorAll("button")).map((b) => b.textContent?.trim())
    expect(labels).toEqual(["复制", "问导师", "存为笔记", "加入收藏", "解释公式", "制闪卡"])

    // Ctrl+C must NOT close ReaderSelectionToolbar
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Control", ctrlKey: true }))
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "c", ctrlKey: true }))
    })
    expect(host.querySelector('[data-testid="reader-selection-toolbar"]')).not.toBeNull()
  })

  it("flips floating bar below selection when near top chrome and clamps horizontally", () => {
    host.style.setProperty("--sn-chrome-top-offset", "56px")
    const nearTop = computeFloatingAnchor(mockRect(30, 10, 60, 20))
    expect(nearTop.placement).toBe("below")
    expect(nearTop.y).toBeGreaterThanOrEqual(60)
    expect(nearTop.x).toBeGreaterThanOrEqual(182)

    const middle = computeFloatingAnchor(mockRect(320, 500, 120, 22))
    expect(middle.placement).toBe("above")
    expect(middle.y).toBeLessThan(320)
  })

  it("PassageSelectionBar serves MistakeBook/Bookmarks/Flashcards with Copy, Ask AI, Save Note, Bookmark", () => {
    const onAskTutor = vi.fn()

    function PassageHarness() {
      const ref = useRef<HTMLDivElement>(null)
      return (
        <div ref={ref} data-testid="passage-container">
          <div data-testid="mistake-stem">边际替代率递减导致无差异曲线凸向原点。</div>
          <PassageSelectionBar
            containerRef={ref}
            notebookId="nb-1"
            contextTitle="微观经济学 · 错题本"
            onAskTutor={onAskTutor}
            testId="mistakes-selection-toolbar"
          />
        </div>
      )
    }

    mount(<PassageHarness />)
    const container = host.querySelector<HTMLElement>('[data-testid="passage-container"]')!
    makeVisible(container)
    const stem = host.querySelector<HTMLElement>('[data-testid="mistake-stem"]')!

    act(() => {
      selectNode(stem.firstChild!)
      document.dispatchEvent(new Event("touchend", { bubbles: true }))
    })

    const bar = host.querySelector<HTMLElement>('[data-testid="mistakes-selection-toolbar"]')
    expect(bar).not.toBeNull()
    const labels = Array.from(bar!.querySelectorAll("button")).map((b) => b.textContent?.trim())
    expect(labels).toEqual(["复制", "问 AI", "存为笔记", "加入收藏"])
  })
})
