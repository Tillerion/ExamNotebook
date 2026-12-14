import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { flushSync } from "react-dom"
import {
  computeGhostPosition,
  computeStripAutoScrollDelta,
  evaluateTabDrag,
  hasCrossedDragThreshold,
  isPointInStripZone,
  pointInRect,
  type DragEvaluation,
  type DragPoint,
  type DragRect,
  type SnapHit,
  type SplitPaneMetric,
  type TabRowMetric,
} from "./tabDragGeometry"
import type { WorkspaceTabDragLayerProps } from "./tabInteractionContracts"
import "./workspace-tab-drag.css"

const STRIP_SELECTOR = "[data-workspace-tab-strip]"
const ROW_SELECTOR = "[data-workspace-tab-row]"
const DRAG_SELECTOR = "[data-workspace-tab-drag]"
const CONTENT_SELECTOR = "[data-workspace-tab-content]"
const PANE_SELECTOR = "[data-workspace-tab-pane]"

const SNAP_PREVIEW_INSET_PX = 6
const FALLBACK_GHOST_BASE_WIDTH_PX = 200
const FALLBACK_GHOST_BASE_HEIGHT_PX = 30
const TRAILING_CLICK_WINDOW_MS = 180
const AWAITING_UP_FALLBACK_MS = 10000
const TAB_SETTLE_DURATION_MS = 150

interface DragSession {
  phase: "pending" | "active"
  pointerId: number
  tabId: string
  notebookId: string
  title: string
  start: DragPoint
  current: DragPoint
  dragEl: HTMLElement
  draggedRowEl: HTMLElement
  startScrollLeft: number
  columnGap: number
  shiftedRows: Map<HTMLElement, number>
}

interface ClickSuppressionState {
  tabId: string
  dragEl: HTMLElement
  awaitingPointerUpId: number | null
  timerId: number | null
}

interface DragOverlayState {
  title: string
  point: DragPoint
  snap: SnapHit | null
}

function toDragRect(rect: DOMRectReadOnly): DragRect {
  return {
    left: rect.left,
    top: rect.top,
    right: rect.right,
    bottom: rect.bottom,
    width: rect.width,
    height: rect.height,
  }
}

function readVisibleRect(el: HTMLElement | null): DragRect | null {
  if (!el || !el.isConnected || el.hidden || el.closest("[hidden]")) {
    return null
  }
  if (el.getAttribute("aria-hidden") === "true") {
    return null
  }
  if (el.hasAttribute("inert") || el.closest("[inert]")) {
    return null
  }
  const rect = toDragRect(el.getBoundingClientRect())
  if (rect.width <= 0 || rect.height <= 0) {
    return null
  }
  if (window.getComputedStyle(el).visibility === "hidden") {
    return null
  }
  return rect
}

function extractTabTitle(dragEl: HTMLElement, fallbackTabId: string): string {
  const explicitTitle = dragEl
    .querySelector<HTMLElement>(".sn-browser-tab-title")
    ?.textContent?.trim()
  if (explicitTitle) {
    return explicitTitle
  }

  const dataTitle = dragEl.getAttribute("data-workspace-tab-title")?.trim()
  if (dataTitle) {
    return dataTitle
  }

  const textParts: string[] = []
  for (const node of Array.from(dragEl.childNodes)) {
    if (node.nodeType === Node.TEXT_NODE) {
      const text = node.textContent?.trim()
      if (text) textParts.push(text)
    } else if (node instanceof HTMLElement) {
      if (node.getAttribute("aria-hidden") === "true") continue
      const text = node.textContent?.trim()
      if (text) textParts.push(text)
    }
  }

  const collected = textParts.join(" ").trim()
  if (collected) {
    return collected
  }

  return dragEl.textContent?.trim() || fallbackTabId
}

/**
 * Reads only tab rows overlapping the visible horizontal strip window,
 * avoiding layout reads for rows scrolled off-strip while preserving each
 * row's true DOM orderIndex for adjacent no-op detection.
 */
function readVisibleStripRows(
  stripEl: HTMLElement,
  stripRect: DragRect,
  draggedTabId: string,
) {
  const candidates: Array<{ el: HTMLElement; tabId: string }> = []
  let draggedOrderIndex = -1

  for (const rowEl of Array.from(stripEl.querySelectorAll<HTMLElement>(ROW_SELECTOR))) {
    if (rowEl.hidden) continue
    const tabId = rowEl.getAttribute("data-workspace-tab-row")?.trim()
    if (!tabId) continue
    const orderIndex = candidates.length
    if (tabId === draggedTabId) {
      draggedOrderIndex = orderIndex
    }
    candidates.push({ el: rowEl, tabId })
  }

  const count = candidates.length
  if (count === 0) {
    return { rows: [], candidates, draggedOrderIndex }
  }

  // offsetLeft is relative to the strip and ignores preview transforms.
  const originX = stripRect.left - stripEl.scrollLeft
  let startIndex = 0
  if (stripEl.scrollLeft > 0 && count > 4) {
    // Binary search for the first row whose right edge enters stripRect.left.
    let lo = 0
    let hi = count - 1
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      const row = candidates[mid].el
      if (originX + row.offsetLeft + row.offsetWidth <= stripRect.left) {
        lo = mid + 1
      } else {
        hi = mid
      }
    }
    startIndex = Math.max(0, lo - 1)
  }

  const rows: TabRowMetric[] = []
  for (let i = startIndex; i < count; i += 1) {
    const candidate = candidates[i]
    const width = candidate.el.offsetWidth
    if (width <= 0) continue
    const left = originX + candidate.el.offsetLeft
    const right = left + width
    if (right <= stripRect.left) continue
    if (left >= stripRect.right) break
    rows.push({
      tabId: candidate.tabId,
      rect: { ...stripRect, left, right, width },
      orderIndex: i,
    })
  }

  return { rows, candidates, draggedOrderIndex }
}

function clearStripPreview(session: DragSession) {
  for (const row of session.shiftedRows.keys()) {
    row.style.removeProperty("--sn-tab-drag-x")
  }
  session.shiftedRows.clear()
  session.draggedRowEl.removeAttribute("data-workspace-tab-sorting")
}

function updateStripPreview(
  session: DragSession,
  stripEl: HTMLElement,
  candidates: ReadonlyArray<{ el: HTMLElement; tabId: string }>,
  draggedIndex: number,
  reorder: DragEvaluation["reorder"],
) {
  if (draggedIndex < 0) {
    clearStripPreview(session)
    return
  }
  const dragged = session.draggedRowEl
  dragged.setAttribute("data-workspace-tab-sorting", "true")

  const first = candidates[0].el
  const last = candidates[candidates.length - 1].el
  const draggedLeft = dragged.offsetLeft
  const draggedWidth = dragged.offsetWidth
  const pointerDelta = session.current.x - session.start.x + stripEl.scrollLeft - session.startScrollLeft
  const minDelta = first.offsetLeft - draggedLeft
  const maxDelta = last.offsetLeft + last.offsetWidth - draggedWidth - draggedLeft
  const draggedOffset = Math.max(minDelta, Math.min(maxDelta, pointerDelta))

  const targetIndex = reorder ? candidates.findIndex((row) => row.tabId === reorder.targetTabId) : -1
  const insertionIndex = targetIndex < 0
    ? draggedIndex
    : targetIndex + (reorder?.placement === "after" ? 1 : 0)
  const destination = insertionIndex > draggedIndex ? insertionIndex - 1 : insertionIndex
  const displacement = draggedWidth + session.columnGap

  for (const [index, { el }] of candidates.entries()) {
    let offset = 0
    if (index === draggedIndex) offset = draggedOffset
    else if (index > draggedIndex && index <= destination) offset = -displacement
    else if (index >= destination && index < draggedIndex) offset = displacement
    if (offset === (session.shiftedRows.get(el) ?? 0)) continue
    if (offset === 0) {
      el.style.removeProperty("--sn-tab-drag-x")
      session.shiftedRows.delete(el)
    } else {
      el.style.setProperty("--sn-tab-drag-x", `${offset}px`)
      session.shiftedRows.set(el, offset)
    }
  }
}

function readVisiblePanes(contentEl: HTMLElement): SplitPaneMetric[] {
  const visiblePanes: SplitPaneMetric[] = []
  for (const paneEl of Array.from(contentEl.querySelectorAll<HTMLElement>(PANE_SELECTOR))) {
    const rawIndex = paneEl.getAttribute("data-workspace-tab-pane")?.trim()
    if (rawIndex !== "0" && rawIndex !== "1") continue
    const rect = readVisibleRect(paneEl)
    if (!rect) continue
    visiblePanes.push({
      paneIndex: rawIndex === "0" ? 0 : 1,
      rect,
    })
  }
  return visiblePanes
}

function isKeyboardSyntheticClick(event: MouseEvent): boolean {
  if (event.detail !== 0) {
    return false
  }
  const pointerType =
    "pointerType" in event ? String((event as PointerEvent).pointerType ?? "") : ""
  return pointerType === ""
}

function snapEquals(a: SnapHit | null, b: SnapHit | null): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return (
    a.edge === b.edge &&
    a.targetPane === b.targetPane &&
    a.previewRect.left === b.previewRect.left &&
    a.previewRect.top === b.previewRect.top &&
    a.previewRect.width === b.previewRect.width &&
    a.previewRect.height === b.previewRect.height
  )
}

export function WorkspaceTabDragLayer({
  rootRef,
  notebookId,
  enabled,
  splitEnabled,
  onDrop,
}: WorkspaceTabDragLayerProps) {
  const [overlay, setOverlay] = useState<DragOverlayState | null>(null)
  const ghostRef = useRef<HTMLDivElement>(null)
  const ghostSizeRef = useRef<{ width: number; height: number } | null>(null)

  const notebookIdRef = useRef<string | null>(notebookId)
  notebookIdRef.current = notebookId

  const enabledRef = useRef<boolean>(enabled)
  enabledRef.current = enabled
  const splitEnabledRef = useRef(splitEnabled)
  splitEnabledRef.current = splitEnabled

  const onDropRef = useRef(onDrop)
  onDropRef.current = onDrop

  const sessionRef = useRef<DragSession | null>(null)
  const clickSuppressionRef = useRef<ClickSuppressionState | null>(null)
  const frameRafRef = useRef<number | null>(null)
  const autoScrollLastTimeRef = useRef<number>(0)
  const autoScrollRemainderRef = useRef<number>(0)
  const settlingAnimationsRef = useRef<Animation[]>([])

  const clearClickSuppression = () => {
    const current = clickSuppressionRef.current
    if (!current) return
    if (current.timerId !== null) {
      window.clearTimeout(current.timerId)
    }
    clickSuppressionRef.current = null
  }

  const armClickSuppression = (
    tabId: string,
    dragEl: HTMLElement,
    awaitingPointerUpId: number | null,
  ) => {
    clearClickSuppression()
    const timeoutMs =
      awaitingPointerUpId !== null ? AWAITING_UP_FALLBACK_MS : TRAILING_CLICK_WINDOW_MS
    const timerId = window.setTimeout(() => {
      clickSuppressionRef.current = null
    }, timeoutMs)
    clickSuppressionRef.current = {
      tabId,
      dragEl,
      awaitingPointerUpId,
      timerId,
    }
  }

  const stopFrameLoop = () => {
    if (frameRafRef.current !== null) {
      window.cancelAnimationFrame(frameRafRef.current)
      frameRafRef.current = null
    }
    autoScrollLastTimeRef.current = 0
    autoScrollRemainderRef.current = 0
  }

  const cleanupDragVisuals = (session: DragSession | null) => {
    stopFrameLoop()
    const rootEl = rootRef.current
    if (rootEl) {
      rootEl.removeAttribute("data-workspace-tab-drag-active")
    }
    if (session) {
      clearStripPreview(session)
      session.draggedRowEl.removeAttribute("data-workspace-tab-dragging")
      try {
        if (session.dragEl.hasPointerCapture?.(session.pointerId)) {
          session.dragEl.releasePointerCapture(session.pointerId)
        }
      } catch {
        // Ignore if capture was already released.
      }
    }
    setOverlay(null)
  }

  const settleStrip = (session: DragSession, commitOrder?: () => void) => {
    const positions = new Map<HTMLElement, number>()
    if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      for (const row of session.shiftedRows.keys()) {
        positions.set(row, row.getBoundingClientRect().left)
      }
    }
    cleanupDragVisuals(session)
    // Measure the committed DOM order before the next paint, so the preview
    // carries through the reorder without flashing the old layout.
    if (commitOrder) flushSync(commitOrder)
    for (const [row, previousLeft] of positions) {
      if (!row.isConnected) continue
      const distance = previousLeft - row.getBoundingClientRect().left
      if (Math.abs(distance) < 1) continue
      settlingAnimationsRef.current.push(row.animate(
        [{ translate: `${distance}px` }, { translate: "0px" }],
        { duration: TAB_SETTLE_DURATION_MS, easing: "ease-out" },
      ))
    }
  }

  const cancelActiveSession = (options?: { awaitingPointerUp?: boolean }) => {
    const session = sessionRef.current
    if (!session) return
    sessionRef.current = null
    const wasActive = session.phase === "active"
    if (wasActive) settleStrip(session)
    else cleanupDragVisuals(session)
    if (wasActive) {
      armClickSuppression(
        session.tabId,
        session.dragEl,
        options?.awaitingPointerUp ? session.pointerId : null,
      )
    }
  }

  // Clamp the actual rendered ghost element box (including at 200% UI scale)
  // before paint so long titles never clip off the right or bottom viewport edge.
  useLayoutEffect(() => {
    if (!overlay || !splitEnabled) {
      ghostSizeRef.current = null
      return
    }
    const ghostEl = ghostRef.current
    if (!ghostEl) return
    const rect = ghostEl.getBoundingClientRect()
    if (rect.width > 0 && rect.height > 0) {
      ghostSizeRef.current = { width: rect.width, height: rect.height }
    }
    const pos = computeGhostPosition(
      overlay.point,
      window.innerWidth,
      window.innerHeight,
      rect.width,
      rect.height,
    )
    ghostEl.style.transform = `translate3d(${pos.left}px, ${pos.top}px, 0)`
  }, [overlay, splitEnabled])

  // Cancel any in-flight drag immediately when disabled or notebook switches.
  useEffect(() => {
    const session = sessionRef.current
    if (!session) return
    if (!enabled || !notebookId || session.notebookId !== notebookId) {
      cancelActiveSession({ awaitingPointerUp: true })
    }
  }, [enabled, notebookId])

  useEffect(() => {
    const rootEl = rootRef.current
    if (!rootEl) {
      return
    }

    const evaluateAtPoint = (
      session: DragSession,
      options?: { allowAutoScroll?: boolean; timestamp?: number },
    ): { evaluation: DragEvaluation; continueAutoScroll: boolean } => {
      const stripEl = rootEl.querySelector<HTMLElement>(STRIP_SELECTOR)
      const stripRect = readVisibleRect(stripEl)
      const contentEl = rootEl.querySelector<HTMLElement>(CONTENT_SELECTOR)
      const contentRect = readVisibleRect(contentEl)

      if (stripEl && stripRect && isPointInStripZone(session.current, stripRect, contentRect)) {
        let continueAutoScroll = false

        if (options?.allowAutoScroll) {
          const timestamp = options.timestamp ?? performance.now()
          const deltaMs =
            autoScrollLastTimeRef.current > 0
              ? timestamp - autoScrollLastTimeRef.current
              : 16
          const scrollDelta = computeStripAutoScrollDelta(
            session.current.x,
            stripRect,
            stripEl.scrollLeft,
            stripEl.scrollWidth,
            stripEl.clientWidth,
            deltaMs,
          )
          if (scrollDelta !== 0) {
            autoScrollLastTimeRef.current = timestamp
            const combined = autoScrollRemainderRef.current + scrollDelta
            const intStep = combined > 0 ? Math.floor(combined) : Math.ceil(combined)
            autoScrollRemainderRef.current = combined - intStep
            if (intStep !== 0) {
              const prevScrollLeft = stripEl.scrollLeft
              stripEl.scrollLeft = prevScrollLeft + intStep
              continueAutoScroll = stripEl.scrollLeft !== prevScrollLeft
            } else {
              continueAutoScroll = true
            }
          } else {
            autoScrollLastTimeRef.current = 0
            autoScrollRemainderRef.current = 0
          }
        }

        const { rows, candidates, draggedOrderIndex } = readVisibleStripRows(
          stripEl,
          stripRect,
          session.tabId,
        )
        const evaluation = evaluateTabDrag({
          point: session.current,
          notebookId: session.notebookId,
          tabId: session.tabId,
          stripRect,
          contentRect,
          rows,
          visiblePanes: [],
          draggedOrderIndex,
        })
        if (options?.allowAutoScroll) {
          updateStripPreview(session, stripEl, candidates, draggedOrderIndex, evaluation.reorder)
        }
        return { evaluation, continueAutoScroll }
      }

      if (options?.allowAutoScroll) clearStripPreview(session)
      autoScrollLastTimeRef.current = 0
      autoScrollRemainderRef.current = 0

      if (splitEnabledRef.current && contentEl && contentRect && pointInRect(session.current, contentRect)) {
        const visiblePanes = readVisiblePanes(contentEl)
        const evaluation = evaluateTabDrag({
          point: session.current,
          notebookId: session.notebookId,
          tabId: session.tabId,
          stripRect,
          contentRect,
          rows: [],
          visiblePanes,
        })
        return { evaluation, continueAutoScroll: false }
      }

      return {
        evaluation: {
          zone: "outside",
          showGhost: false,
          reorder: null,
          snap: null,
          drop: null,
        },
        continueAutoScroll: false,
      }
    }

    const syncOverlay = (session: DragSession, evaluation: DragEvaluation) => {
      if (!evaluation.showGhost) {
        setOverlay(null)
        return
      }
      const point = session.current
      setOverlay((prev) => {
        if (
          prev &&
          prev.title === session.title &&
          prev.point.x === point.x && prev.point.y === point.y &&
          snapEquals(prev.snap, evaluation.snap)
        ) {
          return prev
        }
        return {
          title: session.title,
          point,
          snap: evaluation.snap,
        }
      })
    }

    const runFrame = (timestamp: number) => {
      frameRafRef.current = null
      const session = sessionRef.current
      if (!session || session.phase !== "active") {
        autoScrollLastTimeRef.current = 0
        autoScrollRemainderRef.current = 0
        return
      }

      if (
        !enabledRef.current ||
        !notebookIdRef.current ||
        notebookIdRef.current !== session.notebookId ||
        !session.dragEl.isConnected
      ) {
        cancelActiveSession({ awaitingPointerUp: true })
        return
      }

      const { evaluation, continueAutoScroll } = evaluateAtPoint(session, {
        allowAutoScroll: true,
        timestamp,
      })
      syncOverlay(session, evaluation)

      if (continueAutoScroll) {
        frameRafRef.current = window.requestAnimationFrame(runFrame)
      }
    }

    const scheduleFrame = () => {
      if (frameRafRef.current === null) {
        frameRafRef.current = window.requestAnimationFrame(runFrame)
      }
    }

    const handleWindowPointerDownCapture = (event: PointerEvent) => {
      if (event.isPrimary) {
        clearClickSuppression()
      }
    }

    const handleRootPointerDown = (event: PointerEvent) => {
      if (!enabledRef.current) return
      const currentNotebookId = notebookIdRef.current
      if (!currentNotebookId) return
      if (!event.isPrimary || event.button !== 0) return
      if (sessionRef.current) return

      const target = event.target instanceof Element ? event.target : null
      if (!target) return

      const dragEl = target.closest<HTMLElement>(DRAG_SELECTOR)
      if (!dragEl || !rootEl.contains(dragEl)) return

      const interactiveInside = target.closest("button, a, input, select, textarea")
      if (interactiveInside && interactiveInside !== dragEl) return

      const tabId = dragEl.getAttribute("data-workspace-tab-drag")?.trim()
      if (!tabId) return

      const draggedRowEl = dragEl.closest<HTMLElement>(ROW_SELECTOR)
      const stripEl = dragEl.closest<HTMLElement>(STRIP_SELECTOR)
      if (!draggedRowEl || !stripEl) return
      for (const animation of settlingAnimationsRef.current) animation.cancel()
      settlingAnimationsRef.current = []
      const start: DragPoint = { x: event.clientX, y: event.clientY }

      sessionRef.current = {
        phase: "pending",
        pointerId: event.pointerId,
        tabId,
        notebookId: currentNotebookId,
        title: extractTabTitle(dragEl, tabId),
        start,
        current: start,
        dragEl,
        draggedRowEl,
        startScrollLeft: stripEl.scrollLeft,
        columnGap: parseFloat(window.getComputedStyle(stripEl).columnGap) || 0,
        shiftedRows: new Map(),
      }
    }

    const handleWindowPointerMove = (event: PointerEvent) => {
      const session = sessionRef.current
      if (!session || event.pointerId !== session.pointerId) return

      if (
        !enabledRef.current ||
        !notebookIdRef.current ||
        notebookIdRef.current !== session.notebookId ||
        !session.dragEl.isConnected
      ) {
        cancelActiveSession({ awaitingPointerUp: true })
        return
      }

      session.current = { x: event.clientX, y: event.clientY }

      if (session.phase === "pending") {
        if (!hasCrossedDragThreshold(session.start, session.current)) {
          return
        }
        session.phase = "active"
        rootEl.setAttribute("data-workspace-tab-drag-active", "true")
        session.draggedRowEl.setAttribute("data-workspace-tab-dragging", "true")
        window.getSelection?.()?.removeAllRanges()
        try {
          session.dragEl.setPointerCapture?.(session.pointerId)
        } catch {
          // Synthetic pointer events may not be capturable.
        }
      }

      scheduleFrame()
    }

    const handleWindowPointerUp = (event: PointerEvent) => {
      const suppression = clickSuppressionRef.current
      if (suppression && suppression.awaitingPointerUpId === event.pointerId) {
        armClickSuppression(suppression.tabId, suppression.dragEl, null)
      }

      const session = sessionRef.current
      if (!session || event.pointerId !== session.pointerId) return

      sessionRef.current = null
      session.current = { x: event.clientX, y: event.clientY }

      if (session.phase === "pending") {
        cleanupDragVisuals(session)
        return
      }

      stopFrameLoop()
      const { evaluation } = evaluateAtPoint(session, { allowAutoScroll: false })
      const currentNotebookId = notebookIdRef.current
      const canCommit =
        enabledRef.current &&
        currentNotebookId !== null &&
        currentNotebookId === session.notebookId &&
        session.dragEl.isConnected &&
        evaluation.drop !== null

      const drop = canCommit ? evaluation.drop : null
      settleStrip(session, drop?.kind === "reorder" ? () => onDropRef.current(drop) : undefined)
      armClickSuppression(session.tabId, session.dragEl, null)

      if (drop?.kind === "snap") onDropRef.current(drop)
    }

    const handleWindowPointerCancel = (event: PointerEvent) => {
      const suppression = clickSuppressionRef.current
      if (suppression && suppression.awaitingPointerUpId === event.pointerId) {
        armClickSuppression(suppression.tabId, suppression.dragEl, null)
      }

      const session = sessionRef.current
      if (!session || event.pointerId !== session.pointerId) return
      cancelActiveSession({ awaitingPointerUp: false })
    }

    const handleWindowKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return
      const session = sessionRef.current
      if (!session) return
      if (session.phase === "active") {
        event.preventDefault()
        event.stopPropagation()
      }
      cancelActiveSession({ awaitingPointerUp: true })
    }

    const handleWindowBlur = () => {
      if (sessionRef.current) {
        cancelActiveSession({ awaitingPointerUp: false })
      }
    }

    const handleWindowContextMenu = () => {
      if (sessionRef.current) {
        cancelActiveSession({ awaitingPointerUp: false })
      }
    }

    const handleVisibilityChange = () => {
      if (document.hidden && sessionRef.current) {
        cancelActiveSession({ awaitingPointerUp: false })
      }
    }

    const handleRootClickCapture = (event: MouseEvent) => {
      const suppression = clickSuppressionRef.current
      if (!suppression) return
      if (isKeyboardSyntheticClick(event)) return

      const target = event.target instanceof Element ? event.target : null
      if (!target) return

      const targetDragEl = target.closest<HTMLElement>(DRAG_SELECTOR)
      const matchesDraggedTitle =
        suppression.dragEl.contains(target) ||
        targetDragEl?.getAttribute("data-workspace-tab-drag")?.trim() ===
          suppression.tabId

      if (!matchesDraggedTitle) return

      event.preventDefault()
      event.stopPropagation()
      event.stopImmediatePropagation()
      clearClickSuppression()
    }

    const handleRootDragStart = (event: DragEvent) => {
      const session = sessionRef.current
      if (!session || session.phase !== "active") return
      const target = event.target
      if (target instanceof Node && session.dragEl.contains(target)) {
        event.preventDefault()
      }
    }

    rootEl.addEventListener("pointerdown", handleRootPointerDown)
    rootEl.addEventListener("click", handleRootClickCapture, true)
    rootEl.addEventListener("dragstart", handleRootDragStart)
    window.addEventListener("pointerdown", handleWindowPointerDownCapture, true)
    window.addEventListener("pointermove", handleWindowPointerMove)
    window.addEventListener("pointerup", handleWindowPointerUp)
    window.addEventListener("pointercancel", handleWindowPointerCancel)
    window.addEventListener("keydown", handleWindowKeyDown, true)
    window.addEventListener("blur", handleWindowBlur)
    window.addEventListener("contextmenu", handleWindowContextMenu, true)
    document.addEventListener("visibilitychange", handleVisibilityChange)

    return () => {
      rootEl.removeEventListener("pointerdown", handleRootPointerDown)
      rootEl.removeEventListener("click", handleRootClickCapture, true)
      rootEl.removeEventListener("dragstart", handleRootDragStart)
      window.removeEventListener("pointerdown", handleWindowPointerDownCapture, true)
      window.removeEventListener("pointermove", handleWindowPointerMove)
      window.removeEventListener("pointerup", handleWindowPointerUp)
      window.removeEventListener("pointercancel", handleWindowPointerCancel)
      window.removeEventListener("keydown", handleWindowKeyDown, true)
      window.removeEventListener("blur", handleWindowBlur)
      window.removeEventListener("contextmenu", handleWindowContextMenu, true)
      document.removeEventListener("visibilitychange", handleVisibilityChange)

      const active = sessionRef.current
      sessionRef.current = null
      cleanupDragVisuals(active)
      for (const animation of settlingAnimationsRef.current) animation.cancel()
      clearClickSuppression()
    }
  }, [rootRef])

  if (!splitEnabled || !overlay) {
    return null
  }

  const viewportWidth = typeof window !== "undefined" ? window.innerWidth : 1280
  const viewportHeight = typeof window !== "undefined" ? window.innerHeight : 800
  const ghostWidth = ghostSizeRef.current?.width ?? FALLBACK_GHOST_BASE_WIDTH_PX
  const ghostHeight = ghostSizeRef.current?.height ?? FALLBACK_GHOST_BASE_HEIGHT_PX

  const ghostPos = computeGhostPosition(
    overlay.point,
    viewportWidth,
    viewportHeight,
    ghostWidth,
    ghostHeight,
  )

  const snapInset = SNAP_PREVIEW_INSET_PX
  const snapRect = overlay.snap
    ? {
        left: overlay.snap.previewRect.left + snapInset,
        top: overlay.snap.previewRect.top + snapInset,
        width: Math.max(12, overlay.snap.previewRect.width - snapInset * 2),
        height: Math.max(12, overlay.snap.previewRect.height - snapInset * 2),
      }
    : null

  return (
    <div
      className="sn-tab-drag-layer"
      data-workspace-tab-drag-layer="active"
      aria-hidden="true"
    >
      {overlay.snap && snapRect && (
        <div
          className="sn-tab-drag-snap-preview"
          data-workspace-tab-drag-snap="true"
          data-snap-edge={overlay.snap.edge}
          data-snap-pane={
            overlay.snap.targetPane !== undefined
              ? String(overlay.snap.targetPane)
              : undefined
          }
          style={{
            left: `${snapRect.left}px`,
            top: `${snapRect.top}px`,
            width: `${snapRect.width}px`,
            height: `${snapRect.height}px`,
          }}
        />
      )}

      <div
        ref={ghostRef}
        className="sn-tab-drag-ghost"
        data-workspace-tab-drag-ghost="true"
        style={{
          transform: `translate3d(${ghostPos.left}px, ${ghostPos.top}px, 0)`,
        }}
      >
        <span className="sn-tab-drag-ghost-title">{overlay.title}</span>
      </div>
    </div>
  )
}
