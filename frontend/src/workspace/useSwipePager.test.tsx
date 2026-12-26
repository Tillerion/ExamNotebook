// @vitest-environment jsdom
import { act, useRef, useState } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  computeCommitThreshold,
  computeEdgeRubberBand,
  useSwipePager,
  type SwipeCommitMeta,
  type SwipeDragState,
} from "./useSwipePager"
import { RichFlashcardsBlock } from "./journal/rich/RichFlashcardsBlock"

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  host = document.createElement("div")
  document.body.appendChild(host)
  root = createRoot(host)
  Object.defineProperty(window, "innerWidth", { value: 390, configurable: true, writable: true })
  window.getSelection()?.removeAllRanges()
})

afterEach(() => {
  vi.restoreAllMocks()
  act(() => {
    root.unmount()
  })
  host.remove()
  window.getSelection()?.removeAllRanges()
})

function mockRect(el: Element, rect: Partial<DOMRect>) {
  const full = {
    x: rect.left ?? 0,
    y: rect.top ?? 0,
    left: rect.left ?? 0,
    top: rect.top ?? 0,
    right: rect.right ?? (rect.left ?? 0) + (rect.width ?? 390),
    bottom: rect.bottom ?? (rect.top ?? 0) + (rect.height ?? 600),
    width: rect.width ?? 390,
    height: rect.height ?? 600,
    toJSON: () => ({}),
  } as DOMRect
  vi.spyOn(el, "getBoundingClientRect").mockReturnValue(full)
  return full
}

function makeTouchEvent(
  type: "touchstart" | "touchmove" | "touchend" | "touchcancel",
  target: EventTarget,
  touches: Array<{ id?: number; x: number; y: number }>,
  changedTouches?: Array<{ id?: number; x: number; y: number }>,
): Event {
  const ev = new Event(type, { bubbles: true, cancelable: true })
  const toList = (items: Array<{ id?: number; x: number; y: number }>) =>
    items.map((p, idx) => ({
      identifier: p.id ?? idx + 1,
      clientX: p.x,
      clientY: p.y,
      target,
    }))
  Object.defineProperty(ev, "touches", { value: toList(touches) })
  Object.defineProperty(ev, "changedTouches", {
    value: toList(changedTouches ?? touches),
  })
  return ev
}

function makePointerEvent(
  type: "pointerdown" | "pointermove" | "pointerup" | "pointercancel",
  init: { pointerId?: number; pointerType?: string; isPrimary?: boolean; clientX: number; clientY: number },
): Event {
  const ev = new Event(type, { bubbles: true, cancelable: true })
  Object.defineProperty(ev, "pointerId", { value: init.pointerId ?? 1 })
  Object.defineProperty(ev, "pointerType", { value: init.pointerType ?? "touch" })
  Object.defineProperty(ev, "isPrimary", { value: init.isPrimary ?? true })
  Object.defineProperty(ev, "clientX", { value: init.clientX })
  Object.defineProperty(ev, "clientY", { value: init.clientY })
  return ev
}

interface HarnessProps {
  canPrev?: boolean
  canNext?: boolean
  enabled?: boolean
  allowMouseDrag?: boolean
  allowInteractiveSelector?: string
  zoomScale?: number
  onTurn: (delta: 1 | -1, meta: SwipeCommitMeta) => void
  onDragMove?: (state: SwipeDragState) => void
  onOptionClick?: () => void
  scaled?: boolean
}

function SwipeHarness({
  canPrev = true,
  canNext = true,
  enabled = true,
  allowMouseDrag = false,
  allowInteractiveSelector = ".sn-study-option",
  zoomScale,
  onTurn,
  onDragMove,
  onOptionClick,
  scaled = false,
}: HarnessProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const [clicks, setClicks] = useState(0)
  useSwipePager({
    containerRef,
    enabled,
    canPrev,
    canNext,
    allowMouseDrag,
    allowInteractiveSelector,
    zoomScale,
    getDragTarget: (el) => el.querySelector<HTMLElement>("[data-testid='drag-card']"),
    onDragMove: onDragMove ? (state) => onDragMove(state) : undefined,
    onTurn,
  })
  return (
    <div
      ref={containerRef}
      data-testid="swipe-container"
      data-document-scale={scaled ? "2" : "1"}
    >
      <article data-testid="drag-card">
        <button
          type="button"
          className="sn-study-option"
          data-testid="quiz-option"
          onClick={() => {
            setClicks((c) => c + 1)
            onOptionClick?.()
          }}
        >
          Option A ({clicks})
        </button>
        <div
          data-testid="wide-table"
          style={{ overflowX: "auto" }}
        >
          <span data-testid="wide-table-cell">Wide Table Cell</span>
        </div>
        <div data-testid="no-swipe-area" data-no-swipe="">
          Blocked
        </div>
      </article>
    </div>
  )
}

describe("useSwipePager", () => {
  it("locks axis=x on 35deg diagonal swipe, prevents default, commits turn, and suppresses trailing click", () => {
    const onTurn = vi.fn()
    const onOptionClick = vi.fn()
    let now = 1000
    vi.spyOn(performance, "now").mockImplementation(() => now)

    act(() => {
      root.render(<SwipeHarness onTurn={onTurn} onOptionClick={onOptionClick} />)
    })
    const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
    const option = host.querySelector<HTMLButtonElement>("[data-testid='quiz-option']")!
    mockRect(container, { left: 0, width: 390 })

    // 35deg diagonal swipe: dx = -90, dy = 63 (tan 35° ≈ 0.70, |dx|/|dy| = 1.43 >= 1.25)
    act(() => {
      option.dispatchEvent(makeTouchEvent("touchstart", option, [{ x: 260, y: 200 }]))
    })
    now = 1040
    const moveEv = makeTouchEvent("touchmove", option, [{ x: 170, y: 263 }])
    act(() => {
      option.dispatchEvent(moveEv)
    })
    expect(moveEv.defaultPrevented).toBe(true)
    expect(container.hasAttribute("data-dragging")).toBe(true)

    now = 1120
    act(() => {
      option.dispatchEvent(makeTouchEvent("touchend", option, [], [{ x: 165, y: 266 }]))
    })
    expect(onTurn).toHaveBeenCalledTimes(1)
    expect(onTurn.mock.calls[0][0]).toBe(1)
    expect(container.hasAttribute("data-dragging")).toBe(false)

    // Trailing pointer/synthetic click within suppression window must be swallowed (including detail===0 WebView click)
    now = 1140
    const syntheticClick = new MouseEvent("click", { bubbles: true, cancelable: true, detail: 0 })
    act(() => {
      option.dispatchEvent(syntheticClick)
    })
    expect(syntheticClick.defaultPrevented).toBe(true)
    expect(onOptionClick).not.toHaveBeenCalled()

    // Keyboard Enter/Space followed by click (detail===0) must NOT be suppressed
    now = 1160
    act(() => {
      option.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))
      option.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, detail: 0 }))
    })
    expect(onOptionClick).toHaveBeenCalledTimes(1)
  })

  it("locks axis=y on 55deg vertical scroll and never triggers horizontal turn even if later moves drift sideways", () => {
    const onTurn = vi.fn()
    act(() => {
      root.render(<SwipeHarness onTurn={onTurn} />)
    })
    const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
    const option = host.querySelector<HTMLButtonElement>("[data-testid='quiz-option']")!
    mockRect(container, { left: 0, width: 390 })

    // 55deg vertical: dx = -14, dy = 20 (|dx|/|dy| = 0.7 < 1.25)
    act(() => {
      option.dispatchEvent(makeTouchEvent("touchstart", option, [{ x: 240, y: 200 }]))
    })
    const firstMove = makeTouchEvent("touchmove", option, [{ x: 226, y: 220 }])
    act(() => {
      option.dispatchEvent(firstMove)
    })
    expect(firstMove.defaultPrevented).toBe(false)
    expect(container.hasAttribute("data-dragging")).toBe(false)

    // Even if user drifts far horizontally later in the same gesture, axis stays locked to y
    const laterMove = makeTouchEvent("touchmove", option, [{ x: 80, y: 230 }])
    act(() => {
      option.dispatchEvent(laterMove)
      option.dispatchEvent(makeTouchEvent("touchend", option, [], [{ x: 80, y: 230 }]))
    })
    expect(laterMove.defaultPrevented).toBe(false)
    expect(onTurn).not.toHaveBeenCalled()
  })

  it("supports both slow-drag distance threshold and fast-flick velocity commit", () => {
    const onTurn = vi.fn()
    let now = 2000
    vi.spyOn(performance, "now").mockImplementation(() => now)

    act(() => {
      root.render(<SwipeHarness onTurn={onTurn} />)
    })
    const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
    const card = host.querySelector<HTMLElement>("[data-testid='drag-card']")!
    mockRect(container, { left: 0, width: 360 })

    // 1. Slow drag > 750ms over threshold (computeCommitThreshold(360) = 86.4px) -> commits
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 280, y: 200 }]))
    })
    now = 2400
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 220, y: 202 }]))
    })
    now = 2800
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 185, y: 203 }]))
      card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 185, y: 203 }]))
    })
    expect(onTurn).toHaveBeenCalledTimes(1)
    expect(onTurn.mock.calls[0][0]).toBe(1)
    expect(onTurn.mock.calls[0][1].flicked).toBe(false)

    // 2. Fast flick: 36px in 40ms (0.9 px/ms >= 0.45 && 36 >= 24) -> commits even below 86px threshold
    now = 3500
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 120, y: 200 }]))
    })
    now = 3520
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 138, y: 200 }]))
    })
    now = 3540
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 156, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 156, y: 200 }]))
    })
    expect(onTurn).toHaveBeenCalledTimes(2)
    expect(onTurn.mock.calls[1][0]).toBe(-1)
    expect(onTurn.mock.calls[1][1].flicked).toBe(true)

    // 3. Slow short drag: 36px over 300ms -> does NOT commit
    now = 4500
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 220, y: 200 }]))
    })
    now = 4700
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 195, y: 200 }]))
    })
    now = 4850
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 184, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 184, y: 200 }]))
    })
    expect(onTurn).toHaveBeenCalledTimes(2)
  })

  it("applies edge rubber-band damping when canPrev/canNext is false and does not commit", () => {
    const onTurn = vi.fn()
    const moves: SwipeDragState[] = []
    act(() => {
      root.render(<SwipeHarness canPrev={false} canNext={true} onTurn={onTurn} onDragMove={(s) => moves.push(s)} />)
    })
    const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
    const card = host.querySelector<HTMLElement>("[data-testid='drag-card']")!
    mockRect(container, { left: 0, width: 390 })

    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 100, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 240, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 240, y: 200 }]))
    })
    expect(moves).toHaveLength(1)
    expect(moves[0].atEdge).toBe(true)
    expect(moves[0].dx).toBeCloseTo(computeEdgeRubberBand(140), 4)
    expect(moves[0].dx).toBeLessThan(25)
    expect(onTurn).not.toHaveBeenCalled()
  })

  it("yields to inner horizontal scroll containers while room remains, and takes over at the boundary", () => {
    const onTurn = vi.fn()
    act(() => {
      root.render(<SwipeHarness onTurn={onTurn} />)
    })
    const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
    const wideTable = host.querySelector<HTMLElement>("[data-testid='wide-table']")!
    const cell = host.querySelector<HTMLElement>("[data-testid='wide-table-cell']")!
    mockRect(container, { left: 0, width: 390 })
    Object.defineProperty(wideTable, "clientWidth", { value: 300, configurable: true })
    Object.defineProperty(wideTable, "scrollWidth", { value: 600, configurable: true })
    let scrollLeft = 0
    Object.defineProperty(wideTable, "scrollLeft", {
      get: () => scrollLeft,
      set: (v: number) => {
        scrollLeft = v
      },
      configurable: true,
    })

    // Not at right edge yet (scrollLeft=0, clientWidth=300 < scrollWidth=600) -> swiping left yields to table
    act(() => {
      cell.dispatchEvent(makeTouchEvent("touchstart", cell, [{ x: 260, y: 200 }]))
      cell.dispatchEvent(makeTouchEvent("touchmove", cell, [{ x: 140, y: 200 }]))
      cell.dispatchEvent(makeTouchEvent("touchend", cell, [], [{ x: 140, y: 200 }]))
    })
    expect(onTurn).not.toHaveBeenCalled()

    // Now scrolled to the right edge (scrollLeft=300) -> swiping left hands over to page swipe!
    scrollLeft = 300
    act(() => {
      cell.dispatchEvent(makeTouchEvent("touchstart", cell, [{ x: 260, y: 200 }]))
      cell.dispatchEvent(makeTouchEvent("touchmove", cell, [{ x: 140, y: 200 }]))
      cell.dispatchEvent(makeTouchEvent("touchend", cell, [], [{ x: 140, y: 200 }]))
    })
    expect(onTurn).toHaveBeenCalledTimes(1)
    expect(onTurn.mock.calls[0][0]).toBe(1)
  })

  it("resets cleanly on touchcancel and ignores mouse drag, active text selection, and scaled documents", () => {
    const onTurn = vi.fn()
    act(() => {
      root.render(<SwipeHarness onTurn={onTurn} />)
    })
    const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
    const card = host.querySelector<HTMLElement>("[data-testid='drag-card']")!
    mockRect(container, { left: 0, width: 390 })

    // 1. touchcancel clears data-dragging & transform without committing
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 260, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 160, y: 200 }]))
    })
    expect(container.hasAttribute("data-dragging")).toBe(true)
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchcancel", card, []))
    })
    expect(container.hasAttribute("data-dragging")).toBe(false)
    expect(card.style.transform).toBe("")
    expect(onTurn).not.toHaveBeenCalled()

    // 2. Desktop mouse pointer drag is ignored by default (allowMouseDrag: false)
    act(() => {
      card.dispatchEvent(makePointerEvent("pointerdown", { pointerType: "mouse", clientX: 260, clientY: 200 }))
      card.dispatchEvent(makePointerEvent("pointermove", { pointerType: "mouse", clientX: 120, clientY: 200 }))
      card.dispatchEvent(makePointerEvent("pointerup", { pointerType: "mouse", clientX: 120, clientY: 200 }))
    })
    expect(onTurn).not.toHaveBeenCalled()

    // 3. Non-empty text selection blocks swipe
    const selSpy = vi.spyOn(window, "getSelection").mockReturnValue({
      isCollapsed: false,
      toString: () => "selected text",
      removeAllRanges: () => {},
    } as unknown as Selection)
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 260, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 120, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 120, y: 200 }]))
    })
    expect(onTurn).not.toHaveBeenCalled()
    selSpy.mockRestore()

    // 4. Scaled document ([data-document-scale="2"]) blocks swipe
    act(() => {
      root.render(<SwipeHarness onTurn={onTurn} scaled={true} />)
    })
    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 260, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 120, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 120, y: 200 }]))
    })
    expect(onTurn).not.toHaveBeenCalled()
  })

  it("uses container-relative screen edge guard and normalizes zoomScale", () => {
    const onTurn = vi.fn()
    const moves: SwipeDragState[] = []
    Object.defineProperty(window, "innerWidth", { value: 1024, configurable: true, writable: true })

    act(() => {
      root.render(<SwipeHarness onTurn={onTurn} onDragMove={(s) => moves.push(s)} zoomScale={2} />)
    })
    const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
    const card = host.querySelector<HTMLElement>("[data-testid='drag-card']")!
    // Right split pane starting at x=512 -> starting at x=520 (only 8px from container left, NOT screen left!) must work!
    mockRect(container, { left: 512, right: 1000, width: 488 })

    act(() => {
      card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 520, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 640, y: 200 }]))
      card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 640, y: 200 }]))
    })
    expect(moves).toHaveLength(1)
    // 120 screen px / zoomScale(2) = 60 visual px
    expect(moves[0].dx).toBeCloseTo(60, 2)
    expect(computeCommitThreshold(244)).toBeCloseTo(58.56, 2)
    expect(onTurn).toHaveBeenCalledTimes(1)
    expect(onTurn.mock.calls[0][0]).toBe(-1)
  })

  it("clears inline style.transition after uncommitted spring-back via transitionend and fallback timer (P1-3)", () => {
    vi.useFakeTimers()
    try {
      const onTurn = vi.fn()
      let now = 5000
      vi.spyOn(performance, "now").mockImplementation(() => now)

      act(() => {
        root.render(<SwipeHarness onTurn={onTurn} />)
      })
      const container = host.querySelector<HTMLElement>("[data-testid='swipe-container']")!
      const card = host.querySelector<HTMLElement>("[data-testid='drag-card']")!
      mockRect(container, { left: 0, width: 390 })

      // 1. Short slow drag (< threshold) -> spring-back sets transition, then transitionend clears it
      act(() => {
        card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 240, y: 200 }]))
      })
      now = 5250
      act(() => {
        card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 205, y: 200 }]))
      })
      expect(card.getAttribute("data-swipe-dragging")).toBe("true")
      now = 5400
      act(() => {
        card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 205, y: 200 }]))
      })
      expect(onTurn).not.toHaveBeenCalled()
      expect(card.getAttribute("data-swipe-dragging")).toBeNull()
      expect(card.style.transition).toContain("transform")

      act(() => {
        card.dispatchEvent(new Event("transitionend", { bubbles: true }))
      })
      expect(card.style.transition).toBe("")

      // 2. Second short drag without transitionend -> 260ms fallback timer clears inline style.transition
      now = 6000
      act(() => {
        card.dispatchEvent(makeTouchEvent("touchstart", card, [{ x: 240, y: 200 }]))
      })
      now = 6250
      act(() => {
        card.dispatchEvent(makeTouchEvent("touchmove", card, [{ x: 205, y: 200 }]))
      })
      now = 6400
      act(() => {
        card.dispatchEvent(makeTouchEvent("touchend", card, [], [{ x: 205, y: 200 }]))
      })
      expect(card.style.transition).toContain("transform")
      act(() => {
        vi.advanceTimersByTime(260)
      })
      expect(card.style.transition).toBe("")
    } finally {
      vi.useRealTimers()
    }
  })

  it("keeps inline RichFlashcardsBlock back face flipped during horizontal drag without flattening preserve-3d (P1-2)", () => {
    act(() => {
      root.render(
        <RichFlashcardsBlock
          block={{
            kind: "flashcards",
            title: "核心概念闪卡",
            caption: "",
            data_origin: "course",
            citation_ids: [],
            cards: [
              { front: "什么是候选码？", back: "能唯一标识元组的最小属性集。", hint: "", tag: "", citation_ids: [] },
              { front: "什么是外码？", back: "引用另一关系主码的属性集。", hint: "", tag: "", citation_ids: [] },
            ],
          }}
        />,
      )
    })

    const stage = host.querySelector<HTMLElement>(".sn-flashcard-stage")!
    const slide = host.querySelector<HTMLElement>(".sn-flashcard-slide")!
    const leaf = host.querySelector<HTMLElement>(".sn-flashcard-leaf")!
    mockRect(stage, { left: 0, width: 360 })

    // Flip to back face
    act(() => {
      stage.click()
    })
    expect(leaf.getAttribute("data-flipped")).toBe("true")

    // Drag 40px horizontally on the back face
    act(() => {
      stage.dispatchEvent(makeTouchEvent("touchstart", stage, [{ x: 220, y: 120 }]))
      stage.dispatchEvent(makeTouchEvent("touchmove", stage, [{ x: 180, y: 120 }]))
    })

    // Leaf must stay flipped with NO inline transform or opacity override; slide carries translate3d with no opacity flattening
    expect(leaf.getAttribute("data-flipped")).toBe("true")
    expect(leaf.style.transform).toBe("")
    expect(leaf.style.opacity).toBe("")
    expect(slide.style.transform).toMatch(/^translate3d\(-40(\.00)?px,\s*0(px)?,\s*0(px)?\)$/)
    expect(slide.style.opacity).toBe("")
    expect(slide.getAttribute("data-swipe-dragging")).toBe("true")

    // Cancel drag cleans up slide transform cleanly
    act(() => {
      stage.dispatchEvent(makeTouchEvent("touchcancel", stage, []))
    })
    expect(slide.style.transform).toBe("")
  })
})
