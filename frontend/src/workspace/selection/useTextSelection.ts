import { useCallback, useEffect, useRef, useState, type RefObject } from "react"
import { extractSelectedText } from "./extractSelectedText"

export const SELECTION_BAR_SELECTOR =
  ".sn-sel-action-bar, .sn-selection-toolbar, .sn-book-sel-bar"

export const DEFAULT_SELECTION_EXCLUDE_SELECTOR = [
  "input",
  "textarea",
  "[contenteditable='true']",
  "[contenteditable='']",
  ".cm-editor",
  ".cm-content",
  "button",
  "select",
  "[data-no-selection-bar='true']",
  ".sn-book-qa-float",
  ".sn-sel-action-bar",
  ".sn-selection-toolbar",
  ".sn-book-sel-bar",
].join(", ")

const ESTIMATED_BAR_HEIGHT = 44
const BAR_ANCHOR_GAP = 10
const VIEWPORT_MARGIN = 12
const ESTIMATED_HALF_WIDTH = 170

export interface ActiveTextSelection {
  text: string
  range: Range
  rect: DOMRect
  anchorElement: HTMLElement | null
  x: number
  y: number
  placement: "above" | "below"
}

export interface SelectionAcceptContext {
  selection: Selection
  range: Range
  text: string
  anchorElement: HTMLElement | null
  focusElement: HTMLElement | null
  container: HTMLElement
}

export interface UseTextSelectionOptions {
  containerRef: RefObject<HTMLElement | null>
  enabled?: boolean
  minLength?: number
  maxLength?: number
  debounceMs?: number
  excludeSelector?: string
  dismissKey?: string | number
  shouldAccept?: (ctx: SelectionAcceptContext) => boolean
}

export interface UseTextSelectionResult {
  selection: ActiveTextSelection | null
  dismiss: () => void
  clearSelection: () => void
}

function toElement(node: Node | null): HTMLElement | null {
  if (!node) return null
  if (node.nodeType === Node.ELEMENT_NODE) return node as HTMLElement
  return node.parentElement
}

function isEditableOrExcluded(el: HTMLElement | null, selector: string): boolean {
  if (!el) return false
  if (el.isContentEditable) return true
  if (el.closest(selector)) return true
  return false
}

function readTopChromeOffset(): number {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return VIEWPORT_MARGIN
  }
  const host = document.querySelector<HTMLElement>(".sn-workspace") ?? document.documentElement
  const raw = window.getComputedStyle(host).getPropertyValue("--sn-chrome-top-offset").trim()
  const parsed = Number.parseFloat(raw)
  if (Number.isFinite(parsed) && parsed > 0) {
    return Math.max(VIEWPORT_MARGIN, parsed + 8)
  }
  // If a visible topbar exists on desktop, keep clear of it.
  const topbar = document.querySelector<HTMLElement>(".sn-workspace > .sn-topbar")
  if (topbar) {
    const barRect = topbar.getBoundingClientRect()
    if (barRect.height > 0 && barRect.bottom > 0) {
      return Math.max(VIEWPORT_MARGIN, barRect.bottom + 8)
    }
  }
  return VIEWPORT_MARGIN
}

export function computeFloatingAnchor(rect: DOMRect): {
  x: number
  y: number
  placement: "above" | "below"
} {
  const viewportW = typeof window !== "undefined" ? window.innerWidth : 1280
  const viewportH = typeof window !== "undefined" ? window.innerHeight : 800
  const topSafe = readTopChromeOffset()

  const centerX = rect.left + rect.width / 2
  const minCenterX = Math.min(viewportW / 2, VIEWPORT_MARGIN + ESTIMATED_HALF_WIDTH)
  const maxCenterX = Math.max(viewportW / 2, viewportW - VIEWPORT_MARGIN - ESTIMATED_HALF_WIDTH)
  const x = Math.max(minCenterX, Math.min(maxCenterX, centerX))

  const aboveY = rect.top - ESTIMATED_BAR_HEIGHT - BAR_ANCHOR_GAP
  if (aboveY >= topSafe) {
    return { x, y: aboveY, placement: "above" }
  }

  const belowY = Math.min(
    viewportH - ESTIMATED_BAR_HEIGHT - VIEWPORT_MARGIN,
    rect.bottom + BAR_ANCHOR_GAP,
  )
  return {
    x,
    y: Math.max(topSafe, belowY),
    placement: "below",
  }
}

export function useTextSelection({
  containerRef,
  enabled = true,
  minLength = 2,
  maxLength = 2000,
  debounceMs = 120,
  excludeSelector,
  dismissKey,
  shouldAccept,
}: UseTextSelectionOptions): UseTextSelectionResult {
  const [selection, setSelection] = useState<ActiveTextSelection | null>(null)
  const timerRef = useRef<number | null>(null)
  const shouldAcceptRef = useRef(shouldAccept)
  shouldAcceptRef.current = shouldAccept

  const cancelTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [])

  const dismiss = useCallback(() => {
    cancelTimer()
    setSelection(null)
  }, [cancelTimer])

  const clearSelection = useCallback(() => {
    cancelTimer()
    setSelection(null)
    try {
      window.getSelection?.()?.removeAllRanges()
    } catch {
      // ignore
    }
  }, [cancelTimer])

  useEffect(() => {
    cancelTimer()
    setSelection(null)
  }, [dismissKey, enabled, cancelTimer])

  useEffect(() => {
    if (!enabled) {
      cancelTimer()
      setSelection(null)
      return
    }

    const combinedExclude = excludeSelector
      ? `${DEFAULT_SELECTION_EXCLUDE_SELECTOR}, ${excludeSelector}`
      : DEFAULT_SELECTION_EXCLUDE_SELECTOR

    const evaluateSelection = () => {
      const container = containerRef.current
      if (!container || !container.isConnected) {
        setSelection(null)
        return
      }
      if (container.getClientRects().length === 0) {
        setSelection(null)
        return
      }

      const sel = window.getSelection?.() ?? null
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        setSelection(null)
        return
      }

      const anchorNode = sel.anchorNode
      const focusNode = sel.focusNode
      if (!anchorNode || !container.contains(anchorNode)) {
        setSelection(null)
        return
      }
      if (focusNode && !container.contains(focusNode)) {
        setSelection(null)
        return
      }

      const anchorEl = toElement(anchorNode)
      const focusEl = toElement(focusNode)
      if (
        isEditableOrExcluded(anchorEl, combinedExclude) ||
        isEditableOrExcluded(focusEl, combinedExclude)
      ) {
        setSelection(null)
        return
      }

      const activeEl = document.activeElement instanceof HTMLElement ? document.activeElement : null
      if (
        activeEl &&
        activeEl !== document.body &&
        (activeEl.matches("input, textarea, select") || activeEl.isContentEditable) &&
        activeEl.contains(anchorNode)
      ) {
        setSelection(null)
        return
      }

      const range = sel.getRangeAt(0)
      const commonEl = toElement(range.commonAncestorContainer)
      if (commonEl && isEditableOrExcluded(commonEl, combinedExclude)) {
        setSelection(null)
        return
      }

      const text = extractSelectedText(sel)
      if (text.length < minLength || text.length > maxLength) {
        setSelection(null)
        return
      }

      const rect = range.getBoundingClientRect()
      if (!rect || (rect.width === 0 && rect.height === 0)) {
        setSelection(null)
        return
      }

      if (
        shouldAcceptRef.current &&
        !shouldAcceptRef.current({
          selection: sel,
          range,
          text,
          anchorElement: anchorEl,
          focusElement: focusEl,
          container,
        })
      ) {
        setSelection(null)
        return
      }

      const anchorPos = computeFloatingAnchor(rect)
      setSelection({
        text,
        range: range.cloneRange(),
        rect,
        anchorElement: anchorEl,
        x: anchorPos.x,
        y: anchorPos.y,
        placement: anchorPos.placement,
      })
    }

    const scheduleEvaluate = (delay: number) => {
      cancelTimer()
      if (delay <= 0) {
        evaluateSelection()
        return
      }
      timerRef.current = window.setTimeout(() => {
        timerRef.current = null
        evaluateSelection()
      }, delay)
    }

    const handleSelectionChange = () => {
      const sel = window.getSelection?.() ?? null
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        cancelTimer()
        setSelection(null)
        return
      }
      scheduleEvaluate(debounceMs)
    }

    const handlePointerFinish = (event: Event) => {
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest(SELECTION_BAR_SELECTOR)) return
      cancelTimer()
      // Allow browser selection state to settle right after mouseup/touchend/pointerup.
      evaluateSelection()
    }

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest(SELECTION_BAR_SELECTOR)) return
      cancelTimer()
      setSelection(null)
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      // ONLY Escape dismisses the selection bar. Never dismiss on Ctrl / Ctrl+C / Shift!
      if (event.key === "Escape") {
        cancelTimer()
        setSelection(null)
      }
    }

    const handleScroll = (event: Event) => {
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest(SELECTION_BAR_SELECTOR)) return
      cancelTimer()
      setSelection(null)
    }

    const handleResize = () => {
      cancelTimer()
      setSelection(null)
    }

    document.addEventListener("selectionchange", handleSelectionChange)
    document.addEventListener("mouseup", handlePointerFinish)
    document.addEventListener("touchend", handlePointerFinish, { passive: true })
    document.addEventListener("pointerup", handlePointerFinish)
    document.addEventListener("pointerdown", handlePointerDown, true)
    document.addEventListener("keydown", handleKeyDown)
    window.addEventListener("resize", handleResize)
    window.addEventListener("scroll", handleScroll, { passive: true, capture: true })

    const scroller = containerRef.current
    scroller?.addEventListener("scroll", handleScroll, { passive: true })

    return () => {
      cancelTimer()
      document.removeEventListener("selectionchange", handleSelectionChange)
      document.removeEventListener("mouseup", handlePointerFinish)
      document.removeEventListener("touchend", handlePointerFinish)
      document.removeEventListener("pointerup", handlePointerFinish)
      document.removeEventListener("pointerdown", handlePointerDown, true)
      document.removeEventListener("keydown", handleKeyDown)
      window.removeEventListener("resize", handleResize)
      window.removeEventListener("scroll", handleScroll, true)
      scroller?.removeEventListener("scroll", handleScroll)
    }
  }, [containerRef, enabled, minLength, maxLength, debounceMs, excludeSelector, cancelTimer])

  return { selection, dismiss, clearSelection }
}
