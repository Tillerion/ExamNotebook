import type {
  WorkspaceSnapEdge,
  WorkspaceTabDrop,
} from "./tabInteractionContracts"

export interface DragRect {
  left: number
  top: number
  right: number
  bottom: number
  width: number
  height: number
}

export interface DragPoint {
  x: number
  y: number
}

export interface TabRowMetric {
  tabId: string
  rect: DragRect
  orderIndex?: number
}

export interface SplitPaneMetric {
  paneIndex: 0 | 1
  rect: DragRect
}

export interface ReorderHit {
  targetTabId: string
  placement: "before" | "after"
}

export interface SnapHit {
  edge: WorkspaceSnapEdge
  targetPane?: 0 | 1
  previewRect: DragRect
}

export interface DragEvaluation {
  zone: "strip" | "content" | "outside"
  showGhost: boolean
  reorder: ReorderHit | null
  snap: SnapHit | null
  drop: WorkspaceTabDrop | null
}

export interface EvaluateTabDragParams {
  point: DragPoint
  notebookId: string
  tabId: string
  stripRect: DragRect | null
  contentRect: DragRect | null
  rows: readonly TabRowMetric[]
  visiblePanes: readonly SplitPaneMetric[]
  draggedOrderIndex?: number
}

export const DRAG_ACTIVATION_THRESHOLD_PX = 6

const MIN_SNAP_BAND_PX = 40
const MAX_SNAP_BAND_X_PX = 220
const MAX_SNAP_BAND_Y_PX = 180
const SNAP_BAND_RATIO = 0.24
const MAX_SNAP_BAND_RATIO = 0.32
const STRIP_CONTENT_BRIDGE_PX = 4
const GHOST_OFFSET_X = 14
const GHOST_OFFSET_Y = 14
const GHOST_VIEWPORT_MARGIN = 8

function clamp(value: number, min: number, max: number): number {
  if (min > max) return min
  return Math.min(max, Math.max(min, value))
}

export function hasCrossedDragThreshold(
  start: DragPoint,
  current: DragPoint,
  thresholdPx: number = DRAG_ACTIVATION_THRESHOLD_PX,
): boolean {
  return Math.hypot(current.x - start.x, current.y - start.y) >= thresholdPx
}

export function pointInRect(point: DragPoint, rect: DragRect): boolean {
  if (rect.width <= 0 || rect.height <= 0) return false
  return (
    point.x >= rect.left &&
    point.x <= rect.right &&
    point.y >= rect.top &&
    point.y <= rect.bottom
  )
}

export function isPointInStripZone(
  point: DragPoint,
  stripRect: DragRect | null,
  contentRect: DragRect | null,
): boolean {
  if (!stripRect || stripRect.width <= 0 || stripRect.height <= 0) {
    return false
  }
  const stripBottom =
    contentRect &&
    contentRect.top > stripRect.bottom &&
    contentRect.top - stripRect.bottom <= STRIP_CONTENT_BRIDGE_PX
      ? contentRect.top
      : stripRect.bottom

  return (
    point.x >= stripRect.left &&
    point.x <= stripRect.right &&
    point.y >= stripRect.top &&
    point.y <= stripBottom
  )
}

export function evaluateReorderHit(
  point: DragPoint,
  draggedTabId: string,
  stripRect: DragRect,
  rows: readonly TabRowMetric[],
  draggedOrderIndex?: number,
): ReorderHit | null {
  if (stripRect.width <= 0 || stripRect.height <= 0) {
    return null
  }

  const ordered = rows
    .filter((row) => row.tabId.length > 0 && row.rect.width > 0 && row.rect.height > 0)
    .sort((a, b) => a.rect.left - b.rect.left)

  if (ordered.length === 0) {
    return null
  }
  if (ordered.length === 1 && ordered[0].tabId === draggedTabId) {
    return null
  }

  const draggedRow = ordered.find((row) => row.tabId === draggedTabId)
  const resolvedDraggedOrder =
    draggedOrderIndex !== undefined
      ? draggedOrderIndex
      : draggedRow !== undefined
        ? (draggedRow.orderIndex ?? ordered.indexOf(draggedRow))
        : -1

  let targetIndex = ordered.length - 1
  let placement: "before" | "after" = "after"

  const firstMid = (ordered[0].rect.left + ordered[0].rect.right) / 2
  const lastRow = ordered[ordered.length - 1]
  const lastMid = (lastRow.rect.left + lastRow.rect.right) / 2

  if (point.x < firstMid) {
    targetIndex = 0
    placement = "before"
  } else if (point.x >= lastMid) {
    targetIndex = ordered.length - 1
    placement = "after"
  } else {
    for (let i = 0; i < ordered.length; i += 1) {
      const row = ordered[i]
      const midX = (row.rect.left + row.rect.right) / 2
      if (point.x < midX) {
        targetIndex = i
        placement = "before"
        break
      }
      if (point.x <= row.rect.right) {
        targetIndex = i
        placement = "after"
        break
      }
      const next = ordered[i + 1]
      if (next && point.x < next.rect.left) {
        targetIndex = i
        placement = "after"
        break
      }
    }
  }

  const targetRow = ordered[targetIndex]
  const targetOrder = targetRow.orderIndex ?? targetIndex

  if (
    targetRow.tabId === draggedTabId ||
    (resolvedDraggedOrder !== -1 &&
      ((placement === "before" && targetOrder === resolvedDraggedOrder + 1) ||
        (placement === "after" && targetOrder === resolvedDraggedOrder - 1)))
  ) {
    return null
  }

  return {
    targetTabId: targetRow.tabId,
    placement,
  }
}

function detectEdgeInRect(
  point: DragPoint,
  rect: DragRect,
): WorkspaceSnapEdge | null {
  if (!pointInRect(point, rect)) {
    return null
  }

  const edgeX = Math.min(
    rect.width * MAX_SNAP_BAND_RATIO,
    Math.min(MAX_SNAP_BAND_X_PX, Math.max(MIN_SNAP_BAND_PX, rect.width * SNAP_BAND_RATIO)),
  )
  const edgeY = Math.min(
    rect.height * MAX_SNAP_BAND_RATIO,
    Math.min(MAX_SNAP_BAND_Y_PX, Math.max(MIN_SNAP_BAND_PX, rect.height * SNAP_BAND_RATIO)),
  )

  const candidates: Array<{ edge: WorkspaceSnapEdge; score: number }> = []

  const distLeft = point.x - rect.left
  if (distLeft <= edgeX) {
    candidates.push({ edge: "left", score: edgeX > 0 ? distLeft / edgeX : 0 })
  }

  const distRight = rect.right - point.x
  if (distRight <= edgeX) {
    candidates.push({ edge: "right", score: edgeX > 0 ? distRight / edgeX : 0 })
  }

  const distTop = point.y - rect.top
  if (distTop <= edgeY) {
    candidates.push({ edge: "top", score: edgeY > 0 ? distTop / edgeY : 0 })
  }

  const distBottom = rect.bottom - point.y
  if (distBottom <= edgeY) {
    candidates.push({ edge: "bottom", score: edgeY > 0 ? distBottom / edgeY : 0 })
  }

  if (candidates.length === 0) {
    return null
  }

  let best = candidates[0]
  for (let i = 1; i < candidates.length; i += 1) {
    if (candidates[i].score < best.score) {
      best = candidates[i]
    }
  }
  return best.edge
}

function computeHalfRect(rect: DragRect, edge: WorkspaceSnapEdge): DragRect {
  const halfWidth = rect.width / 2
  const halfHeight = rect.height / 2
  switch (edge) {
    case "left":
      return {
        left: rect.left,
        top: rect.top,
        right: rect.left + halfWidth,
        bottom: rect.bottom,
        width: halfWidth,
        height: rect.height,
      }
    case "right":
      return {
        left: rect.left + halfWidth,
        top: rect.top,
        right: rect.right,
        bottom: rect.bottom,
        width: halfWidth,
        height: rect.height,
      }
    case "top":
      return {
        left: rect.left,
        top: rect.top,
        right: rect.right,
        bottom: rect.top + halfHeight,
        width: rect.width,
        height: halfHeight,
      }
    case "bottom":
      return {
        left: rect.left,
        top: rect.top + halfHeight,
        right: rect.right,
        bottom: rect.bottom,
        width: rect.width,
        height: halfHeight,
      }
  }
}

export function evaluateSnapHit(
  point: DragPoint,
  contentRect: DragRect,
  visiblePanes: readonly SplitPaneMetric[],
): SnapHit | null {
  if (!pointInRect(point, contentRect)) {
    return null
  }

  const validPanes = visiblePanes.filter(
    (pane) => pane.rect.width > 0 && pane.rect.height > 0,
  )

  if (validPanes.length > 0) {
    const hitPane = validPanes.find((pane) => pointInRect(point, pane.rect))
    if (!hitPane) {
      return null
    }
    const edge = detectEdgeInRect(point, hitPane.rect)
    if (!edge) {
      return null
    }
    return {
      edge,
      targetPane: hitPane.paneIndex,
      previewRect: hitPane.rect,
    }
  }

  const edge = detectEdgeInRect(point, contentRect)
  if (!edge) {
    return null
  }

  return {
    edge,
    previewRect: computeHalfRect(contentRect, edge),
  }
}

export function evaluateTabDrag(params: EvaluateTabDragParams): DragEvaluation {
  const {
    point,
    notebookId,
    tabId,
    stripRect,
    contentRect,
    rows,
    visiblePanes,
    draggedOrderIndex,
  } = params

  if (stripRect && isPointInStripZone(point, stripRect, contentRect)) {
    const reorder = evaluateReorderHit(point, tabId, stripRect, rows, draggedOrderIndex)
    const drop: WorkspaceTabDrop | null = reorder
      ? {
          notebookId,
          kind: "reorder",
          tabId,
          targetTabId: reorder.targetTabId,
          placement: reorder.placement,
        }
      : null
    return {
      zone: "strip",
      showGhost: false,
      reorder,
      snap: null,
      drop,
    }
  }

  if (contentRect && pointInRect(point, contentRect)) {
    const snap = evaluateSnapHit(point, contentRect, visiblePanes)
    const drop: WorkspaceTabDrop | null = snap
      ? snap.targetPane !== undefined
        ? {
            notebookId,
            kind: "snap",
            tabId,
            edge: snap.edge,
            targetPane: snap.targetPane,
          }
        : {
            notebookId,
            kind: "snap",
            tabId,
            edge: snap.edge,
          }
      : null
    return {
      zone: "content",
      showGhost: true,
      reorder: null,
      snap,
      drop,
    }
  }

  return {
    zone: "outside",
    showGhost: false,
    reorder: null,
    snap: null,
    drop: null,
  }
}

export function computeStripAutoScrollDelta(
  pointerX: number,
  stripRect: DragRect,
  scrollLeft: number,
  scrollWidth: number,
  clientWidth: number,
  deltaMs: number,
): number {
  const maxScroll = Math.max(0, scrollWidth - clientWidth)
  if (maxScroll <= 0 || stripRect.width <= 0 || deltaMs <= 0) {
    return 0
  }

  const edgeWidth = Math.min(44, Math.max(20, stripRect.width * 0.14))
  const frameFactor = clamp(deltaMs, 4, 48) / 16.67

  const distFromLeft = pointerX - stripRect.left
  if (distFromLeft >= 0 && distFromLeft < edgeWidth && scrollLeft > 0) {
    const intensity = 1 - distFromLeft / edgeWidth
    const step = (4 + intensity * 10) * frameFactor
    return -Math.min(scrollLeft, step)
  }

  const distFromRight = stripRect.right - pointerX
  if (distFromRight >= 0 && distFromRight < edgeWidth && scrollLeft < maxScroll) {
    const intensity = 1 - distFromRight / edgeWidth
    const step = (4 + intensity * 10) * frameFactor
    return Math.min(maxScroll - scrollLeft, step)
  }

  return 0
}

export function computeGhostPosition(
  point: DragPoint,
  viewportWidth: number,
  viewportHeight: number,
  ghostWidth: number,
  ghostHeight: number,
): { left: number; top: number } {
  const boundedWidth = Math.max(0, Math.min(ghostWidth, viewportWidth - GHOST_VIEWPORT_MARGIN * 2))
  const boundedHeight = Math.max(
    0,
    Math.min(ghostHeight, viewportHeight - GHOST_VIEWPORT_MARGIN * 2),
  )
  const maxLeft = Math.max(
    GHOST_VIEWPORT_MARGIN,
    viewportWidth - boundedWidth - GHOST_VIEWPORT_MARGIN,
  )
  const maxTop = Math.max(
    GHOST_VIEWPORT_MARGIN,
    viewportHeight - boundedHeight - GHOST_VIEWPORT_MARGIN,
  )
  return {
    left: clamp(point.x + GHOST_OFFSET_X, GHOST_VIEWPORT_MARGIN, maxLeft),
    top: clamp(point.y + GHOST_OFFSET_Y, GHOST_VIEWPORT_MARGIN, maxTop),
  }
}
