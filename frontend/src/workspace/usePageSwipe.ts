import { useRef, type MouseEvent, type TouchEvent } from "react"
import {
  computeCommitThreshold,
  computeEdgeRubberBand,
  hasActiveTextSelection,
  hasHorizontalScrollRoom,
  isInsideScaledDocument,
  SWIPE_AXIS_RATIO,
  SWIPE_TOUCH_SLOP,
} from "./useSwipePager"

export function canSwipe(el: Element, x: number, root?: Element, quiz = false) {
  const rect = root?.getBoundingClientRect()
  const nearLeft = rect ? rect.left < 8 && x < 20 : x < 20
  const nearRight = rect ? rect.right > innerWidth - 8 && x > innerWidth - 20 : x > innerWidth - 20
  if (
    nearLeft ||
    nearRight ||
    isInsideScaledDocument(el, root) ||
    el.closest('input,textarea,select,a,canvas,iframe,dialog,[contenteditable="true"],[contenteditable=""],.sn-sel-action-bar,[data-no-swipe]')
  ) {
    return false
  }
  if (el.closest("button") && !(quiz && el.closest(".sn-study-option"))) return false
  return !hasActiveTextSelection()
}

export function usePageSwipe(turn: (delta: number) => void, quiz = false, enabled = true) {
  const start = useRef<{ id: number; x: number; y: number; target: Element; axis: "x" | "y" | null } | null>(null)
  const blocked = useRef(0)
  const target = useRef<HTMLElement | null>(null)
  function reset() {
    start.current = null
    if (target.current) {
      target.current.style.transition = "transform 220ms cubic-bezier(0.22, 1, 0.36, 1)"
      target.current.style.transform = ""
      target.current = null
    }
  }
  return {
    onTouchStart(e: TouchEvent) {
      reset()
      blocked.current = 0
      const t = e.touches[0]
      if (enabled && e.touches.length === 1 && canSwipe(e.target as Element, t.clientX, e.currentTarget, quiz)) {
        start.current = { id: t.identifier, x: t.clientX, y: t.clientY, target: e.target as Element, axis: null }
      }
    },
    onTouchMove(e: TouchEvent) {
      const a = start.current
      const b = e.touches[0]
      if (!enabled || !a || e.touches.length !== 1 || a.id !== b.identifier || hasActiveTextSelection()) return reset()
      const dx = b.clientX - a.x
      const dy = Math.abs(b.clientY - a.y)
      if (a.axis === null) {
        if (Math.hypot(dx, dy) < SWIPE_TOUCH_SLOP) return
        if (Math.abs(dx) < dy * SWIPE_AXIS_RATIO || hasHorizontalScrollRoom(a.target, e.currentTarget, dx)) {
          a.axis = "y"
          return
        }
        a.axis = "x"
      }
      if (a.axis !== "x") return
      blocked.current = performance.now() + 450
      const doc = quiz ? e.currentTarget.querySelector<HTMLElement>(".sn-study-question") : null
      if (doc) {
        target.current = doc
        doc.style.transition = "none"
        const capped = Math.max(-120, Math.min(120, dx))
        doc.style.transform = `translate3d(${capped}px, 0, 0)`
      }
    },
    onClickCapture(e: MouseEvent) {
      if (e.detail && performance.now() < blocked.current) {
        e.preventDefault()
        e.stopPropagation()
      }
    },
    onTouchCancel: reset,
    onTouchEnd(e: TouchEvent) {
      const a = start.current
      const b = e.changedTouches[0]
      reset()
      if (!enabled || !a || !b || e.touches.length || a.id !== b.identifier || a.axis !== "x" || hasActiveTextSelection()) {
        return
      }
      const dx = a.x - b.clientX
      const threshold = computeCommitThreshold(e.currentTarget.clientWidth || innerWidth)
      if (Math.abs(dx) >= threshold) {
        blocked.current = performance.now() + 450
        turn(dx > 0 ? 1 : -1)
      } else {
        void computeEdgeRubberBand
      }
    },
  }
}
