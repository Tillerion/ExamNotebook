import { describe, expect, test } from "vitest"
import {
  computeGhostPosition,
  computeStripAutoScrollDelta,
  DRAG_ACTIVATION_THRESHOLD_PX,
  evaluateReorderHit,
  evaluateSnapHit,
  evaluateTabDrag,
  hasCrossedDragThreshold,
  type DragRect,
  type SplitPaneMetric,
  type TabRowMetric,
} from "./tabDragGeometry"

function makeRect(left: number, top: number, width: number, height: number): DragRect {
  return {
    left,
    top,
    right: left + width,
    bottom: top + height,
    width,
    height,
  }
}

describe("tabDragGeometry threshold and reorder hit-testing", () => {
  const stripRect = makeRect(250, 48, 700, 40)
  const rows: TabRowMetric[] = [
    { tabId: "source:a", rect: makeRect(258, 55, 120, 33) },
    { tabId: "notes", rect: makeRect(382, 55, 100, 33) },
    { tabId: "conv:1", rect: makeRect(486, 55, 120, 33) },
  ]

  test("enforces activation threshold so small click jitter stays pending", () => {
    expect(DRAG_ACTIVATION_THRESHOLD_PX).toBeGreaterThanOrEqual(5)
    expect(hasCrossedDragThreshold({ x: 100, y: 60 }, { x: 103, y: 62 })).toBe(false)
    expect(hasCrossedDragThreshold({ x: 100, y: 60 }, { x: 106, y: 60 })).toBe(true)
    expect(hasCrossedDragThreshold({ x: 100, y: 60 }, { x: 100, y: 67 })).toBe(true)
  })

  test("resolves left half as before and right half as after on non-adjacent target tabs", () => {
    // Dragging source:a onto conv:1 left half -> before conv:1
    const beforeConv = evaluateReorderHit({ x: 510, y: 70 }, "source:a", stripRect, rows)
    expect(beforeConv).toEqual({
      targetTabId: "conv:1",
      placement: "before",
    })

    // Dragging source:a onto conv:1 right half -> after conv:1
    const afterConv = evaluateReorderHit({ x: 580, y: 70 }, "source:a", stripRect, rows)
    expect(afterConv).toEqual({
      targetTabId: "conv:1",
      placement: "after",
    })

    // Dragging conv:1 onto source:a left half -> before source:a
    const beforeFirst = evaluateReorderHit({ x: 280, y: 70 }, "conv:1", stripRect, rows)
    expect(beforeFirst?.targetTabId).toBe("source:a")
    expect(beforeFirst?.placement).toBe("before")

    // Dragging conv:1 onto source:a right half -> after source:a
    const afterFirst = evaluateReorderHit({ x: 350, y: 70 }, "conv:1", stripRect, rows)
    expect(afterFirst?.targetTabId).toBe("source:a")
    expect(afterFirst?.placement).toBe("after")
  })

  test("treats dropping on self or adjacent no-op slot as cancel (null)", () => {
    // Dropping source:a onto itself
    expect(evaluateReorderHit({ x: 290, y: 70 }, "source:a", stripRect, rows)).toBeNull()
    expect(evaluateReorderHit({ x: 360, y: 70 }, "source:a", stripRect, rows)).toBeNull()

    // Dropping source:a onto notes left half leaves order unchanged
    expect(evaluateReorderHit({ x: 400, y: 70 }, "source:a", stripRect, rows)).toBeNull()

    // Dropping source:a onto notes right half actually moves it after notes
    const afterNotes = evaluateReorderHit({ x: 460, y: 70 }, "source:a", stripRect, rows)
    expect(afterNotes?.targetTabId).toBe("notes")
    expect(afterNotes?.placement).toBe("after")

    // Dropping conv:1 onto notes right half leaves order unchanged
    expect(evaluateReorderHit({ x: 460, y: 70 }, "conv:1", stripRect, rows)).toBeNull()

    // Dropping conv:1 onto blank trailing strip space leaves it last -> null
    expect(evaluateReorderHit({ x: 750, y: 70 }, "conv:1", stripRect, rows)).toBeNull()

    // Dragging source:a onto blank trailing strip space moves it after conv:1
    const trailingEnd = evaluateReorderHit({ x: 750, y: 70 }, "source:a", stripRect, rows)
    expect(trailingEnd?.targetTabId).toBe("conv:1")
    expect(trailingEnd?.placement).toBe("after")
  })
})

describe("tabDragGeometry content snap zones and split targetPane", () => {
  const contentRect = makeRect(250, 88, 800, 600)

  test("detects all four edges in single view with targetPane undefined", () => {
    const leftHit = evaluateSnapHit({ x: 280, y: 388 }, contentRect, [])
    expect(leftHit?.edge).toBe("left")
    expect(leftHit?.targetPane).toBeUndefined()
    expect(leftHit?.previewRect).toEqual(makeRect(250, 88, 400, 600))

    const rightHit = evaluateSnapHit({ x: 1020, y: 388 }, contentRect, [])
    expect(rightHit?.edge).toBe("right")
    expect(rightHit?.targetPane).toBeUndefined()
    expect(rightHit?.previewRect).toEqual(makeRect(650, 88, 400, 600))

    const topHit = evaluateSnapHit({ x: 650, y: 112 }, contentRect, [])
    expect(topHit?.edge).toBe("top")
    expect(topHit?.targetPane).toBeUndefined()
    expect(topHit?.previewRect).toEqual(makeRect(250, 88, 800, 300))

    const bottomHit = evaluateSnapHit({ x: 650, y: 660 }, contentRect, [])
    expect(bottomHit?.edge).toBe("bottom")
    expect(bottomHit?.targetPane).toBeUndefined()
    expect(bottomHit?.previewRect).toEqual(makeRect(250, 388, 800, 300))
  })

  test("returns null in center blank zone of content", () => {
    expect(evaluateSnapHit({ x: 650, y: 388 }, contentRect, [])).toBeNull()
  })

  test("resolves targetPane 0 or 1 for visible horizontal and vertical split panes", () => {
    const horizontalPanes: SplitPaneMetric[] = [
      { paneIndex: 0, rect: makeRect(250, 88, 396, 600) },
      { paneIndex: 1, rect: makeRect(654, 88, 396, 600) },
    ]

    const pane0Left = evaluateSnapHit({ x: 270, y: 388 }, contentRect, horizontalPanes)
    expect(pane0Left?.edge).toBe("left")
    expect(pane0Left?.targetPane).toBe(0)
    expect(pane0Left?.previewRect).toEqual(horizontalPanes[0].rect)

    const pane1Right = evaluateSnapHit({ x: 1030, y: 388 }, contentRect, horizontalPanes)
    expect(pane1Right?.edge).toBe("right")
    expect(pane1Right?.targetPane).toBe(1)
    expect(pane1Right?.previewRect).toEqual(horizontalPanes[1].rect)

    // Center of pane 1 is neutral (cancel)
    expect(evaluateSnapHit({ x: 852, y: 388 }, contentRect, horizontalPanes)).toBeNull()

    // Divider gap between panes returns null (never falls back to undefined during split)
    expect(evaluateSnapHit({ x: 650, y: 388 }, contentRect, horizontalPanes)).toBeNull()

    const verticalPanes: SplitPaneMetric[] = [
      { paneIndex: 0, rect: makeRect(250, 88, 800, 296) },
      { paneIndex: 1, rect: makeRect(250, 392, 800, 296) },
    ]
    const pane0Top = evaluateSnapHit({ x: 650, y: 108 }, contentRect, verticalPanes)
    expect(pane0Top?.edge).toBe("top")
    expect(pane0Top?.targetPane).toBe(0)

    const pane1Bottom = evaluateSnapHit({ x: 650, y: 668 }, contentRect, verticalPanes)
    expect(pane1Bottom?.edge).toBe("bottom")
    expect(pane1Bottom?.targetPane).toBe(1)
  })

  test("cancels cleanly outside strip and content while showing ghost inside content neutral zone", () => {
    const stripRect = makeRect(250, 48, 800, 40)
    const rows: TabRowMetric[] = [
      { tabId: "source:a", rect: makeRect(258, 55, 120, 33) },
      { tabId: "notes", rect: makeRect(382, 55, 120, 33) },
    ]

    // Outside left sidebar
    const outsideLeft = evaluateTabDrag({
      point: { x: 120, y: 300 },
      notebookId: "nb-1",
      tabId: "source:a",
      stripRect,
      contentRect,
      rows,
      visiblePanes: [],
    })
    expect(outsideLeft.zone).toBe("outside")
    expect(outsideLeft.showGhost).toBe(false)
    expect(outsideLeft.drop).toBeNull()

    // Above strip (topbar)
    const outsideTop = evaluateTabDrag({
      point: { x: 400, y: 20 },
      notebookId: "nb-1",
      tabId: "source:a",
      stripRect,
      contentRect,
      rows,
      visiblePanes: [],
    })
    expect(outsideTop.zone).toBe("outside")
    expect(outsideTop.drop).toBeNull()

    // Inside content neutral center: ghost follows pointer, drop is null
    const contentCenter = evaluateTabDrag({
      point: { x: 650, y: 388 },
      notebookId: "nb-1",
      tabId: "source:a",
      stripRect,
      contentRect,
      rows,
      visiblePanes: [],
    })
    expect(contentCenter.zone).toBe("content")
    expect(contentCenter.showGhost).toBe(true)
    expect(contentCenter.snap).toBeNull()
    expect(contentCenter.drop).toBeNull()

    // Inside content right edge: ghost + snap drop intent
    const contentRight = evaluateTabDrag({
      point: { x: 1020, y: 388 },
      notebookId: "nb-1",
      tabId: "source:a",
      stripRect,
      contentRect,
      rows,
      visiblePanes: [],
    })
    expect(contentRight.zone).toBe("content")
    expect(contentRight.showGhost).toBe(true)
    expect(contentRight.drop).toEqual({
      notebookId: "nb-1",
      kind: "snap",
      tabId: "source:a",
      edge: "right",
    })
  })
})

describe("tabDragGeometry strip auto-scroll and ghost positioning", () => {
  const stripRect = makeRect(200, 48, 400, 40)

  test("scrolls near left/right strip edges only when overflow remains", () => {
    // Near right edge with overflow available -> positive scroll delta
    const rightDelta = computeStripAutoScrollDelta(592, stripRect, 0, 900, 400, 16)
    expect(rightDelta).toBeGreaterThan(0)

    // Near left edge when scrollLeft > 0 -> negative scroll delta
    const leftDelta = computeStripAutoScrollDelta(208, stripRect, 150, 900, 400, 16)
    expect(leftDelta).toBeLessThan(0)

    // Near left edge when already at scrollLeft === 0 -> 0
    expect(computeStripAutoScrollDelta(208, stripRect, 0, 900, 400, 16)).toBe(0)

    // Near right edge when already at max scroll -> 0
    expect(computeStripAutoScrollDelta(592, stripRect, 500, 900, 400, 16)).toBe(0)

    // Middle of strip -> 0
    expect(computeStripAutoScrollDelta(400, stripRect, 100, 900, 400, 16)).toBe(0)

    // Non-overflowing strip -> 0
    expect(computeStripAutoScrollDelta(592, stripRect, 0, 400, 400, 16)).toBe(0)
  })

  test("clamps ghost chip position inside viewport including 200% scaled dimensions", () => {
    const clamped = computeGhostPosition({ x: 1270, y: 710 }, 1280, 720, 180, 32)
    expect(clamped.left).toBeLessThanOrEqual(1280 - 180 - 8)
    expect(clamped.top).toBeLessThanOrEqual(720 - 32 - 8)
    expect(clamped.left).toBeGreaterThanOrEqual(8)
    expect(clamped.top).toBeGreaterThanOrEqual(8)

    // 200% scale long title (400x60) near bottom-right corner
    const scaled = computeGhostPosition({ x: 1274, y: 794 }, 1280, 800, 400, 60)
    expect(scaled.left).toBe(1280 - 400 - 8)
    expect(scaled.top).toBe(800 - 60 - 8)
  })

  test("preserves adjacent no-op detection when only visible on-strip rows are evaluated", () => {
    const narrowStrip = makeRect(200, 48, 300, 40)
    // Tab 0 (source:a) is scrolled off-strip to the left; only tabs 1..3 are visible
    const visibleRows: TabRowMetric[] = [
      { tabId: "source:b", rect: makeRect(204, 55, 110, 33), orderIndex: 1 },
      { tabId: "source:c", rect: makeRect(318, 55, 110, 33), orderIndex: 2 },
    ]
    // Dropping scrolled-off tab 0 before tab 1 is still a no-op
    expect(evaluateReorderHit({ x: 220, y: 70 }, "source:a", narrowStrip, visibleRows, 0)).toBeNull()
    // Dropping scrolled-off tab 0 after tab 1 is a valid reorder
    const hit = evaluateReorderHit({ x: 295, y: 70 }, "source:a", narrowStrip, visibleRows, 0)
    expect(hit?.targetTabId).toBe("source:b")
    expect(hit?.placement).toBe("after")
  })
})
