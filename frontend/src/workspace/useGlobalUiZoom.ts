import { useCallback, useEffect, useRef, useState } from "react"
import {
  DEFAULT_UI_SCALE,
  percentToUiScale,
  type UiScale,
  uiScaleToPercent,
} from "./preferences"
import { wheelDeltaToPixels } from "./tabs/tabZoomModel"

export const UI_SCALE_WHEEL_STEP_PERCENT = 5
export const UI_SCALE_KEY_STEP_PERCENT = 10
export const UI_SCALE_WHEEL_ACCUM_THRESHOLD = 45
export const UI_SCALE_WHEEL_IDLE_MS = 240
export const UI_SCALE_HUD_DURATION_MS = 1200

export type GlobalUiZoomAction = "in" | "out" | "reset"

/**
 * Surfaces that own local Ctrl+wheel / trackpad zoom (including active center
 * TabZoomBoundary panels and dedicated content canvases). Global uiScale must
 * yield to these so local zooming never mutates the Settings UI scale.
 */
export const LOCAL_WHEEL_ZOOM_SELECTOR = [
  '[data-tab-zoom-boundary][data-tab-zoom-enabled="true"]',
  '.sn-tab-zoom-boundary[data-tab-zoom-enabled="true"]',
  "[data-document-pinch]",
  "[data-plot-pinch]",
  ".sn-forge-mindmap-host",
  ".sn-kg-viewport",
  ".sn-v4-mermaid-lightbox-stage",
  ".sn-v4-mermaid-lightbox",
  ".wide-viewer",
  ".sn-reader-canvas-stage",
  ".photo-studio",
  ".sn-photo-studio",
].join(",")

/**
 * Legitimate local content canvases allowed to handle two-finger pinch gestures
 * on touch devices. Everywhere else on the shell blocks browser page pinch-zoom.
 */
export const LOCAL_PINCH_CANVAS_SELECTOR = [
  "[data-document-pinch]",
  "[data-plot-pinch]",
  ".sn-forge-mindmap-host",
  ".sn-kg-viewport",
  ".sn-v4-mermaid-lightbox-stage",
  ".sn-v4-mermaid-lightbox",
  ".wide-viewer",
  ".sn-reader-canvas-stage",
  ".photo-studio",
  ".sn-photo-studio",
  ".sn-v4-widget.is-fullscreen",
  ".sn-html-reader.is-fullscreen",
  ".sn-html-view.is-fullscreen",
].join(",")

export function resolveEventElement(target: EventTarget | null): Element | null {
  if (!target) return null
  if (typeof Element !== "undefined" && target instanceof Element) return target
  if (typeof Node !== "undefined" && target instanceof Node) {
    return target.parentElement
  }
  return null
}

export function isInsideLocalWheelZoomSurface(
  target: EventTarget | null,
): boolean {
  const element = resolveEventElement(target)
  return Boolean(element?.closest(LOCAL_WHEEL_ZOOM_SELECTOR))
}

export function isInsideLocalPinchCanvas(target: EventTarget | null): boolean {
  const element = resolveEventElement(target)
  return Boolean(element?.closest(LOCAL_PINCH_CANVAS_SELECTOR))
}

export interface RootPinchTouchCheckInput {
  touches: ArrayLike<{ target?: EventTarget | null }>
  target: EventTarget | null
  cancelable: boolean
  defaultPrevented: boolean
}

/**
 * Decide whether a root touchmove event should be prevented to stop browser
 * page pinch-zoom. Never blocks single-finger touches or legitimate canvases.
 */
export function shouldBlockRootPinchTouchEvent(
  event: RootPinchTouchCheckInput,
): boolean {
  if (!event.cancelable || event.defaultPrevented) return false
  if (event.touches.length < 2) return false

  const touchElements: Element[] = []
  for (let i = 0; i < event.touches.length; i += 1) {
    const el = resolveEventElement(event.touches[i]?.target ?? null)
    if (el) touchElements.push(el)
  }
  if (touchElements.length > 0) {
    return !touchElements.every((el) => isInsideLocalPinchCanvas(el))
  }
  return !isInsideLocalPinchCanvas(event.target)
}

export interface GlobalUiZoomKeyInput {
  ctrlKey: boolean
  metaKey: boolean
  altKey: boolean
  shiftKey: boolean
  key: string
  code: string
  defaultPrevented: boolean
  isComposing?: boolean
  keyCode?: number
}

export function resolveGlobalUiZoomKeyAction(
  event: GlobalUiZoomKeyInput,
): GlobalUiZoomAction | null {
  if (event.defaultPrevented || event.isComposing || event.keyCode === 229) {
    return null
  }
  if (!(event.ctrlKey || event.metaKey) || event.altKey) {
    return null
  }
  if (
    event.key === "+" ||
    event.key === "=" ||
    event.code === "Equal" ||
    event.code === "NumpadAdd"
  ) {
    return "in"
  }
  if (
    (!event.shiftKey && (event.key === "-" || event.code === "Minus")) ||
    event.code === "NumpadSubtract"
  ) {
    return "out"
  }
  if (
    !event.shiftKey &&
    (event.key === "0" || event.code === "Digit0" || event.code === "Numpad0")
  ) {
    return "reset"
  }
  return null
}

export function computeSteppedUiScale(
  current: UiScale,
  action: GlobalUiZoomAction,
  stepPercent: number,
  steps = 1,
): UiScale {
  if (action === "reset") return DEFAULT_UI_SCALE
  const basePercent = uiScaleToPercent(current)
  const delta =
    (action === "in" ? 1 : -1) * stepPercent * Math.max(1, Math.round(steps))
  return percentToUiScale(basePercent + delta)
}

export interface UseGlobalUiZoomOptions {
  uiScale: UiScale
  onScaleChange: (nextScale: UiScale) => void
  enableGlobalZoom?: boolean
  enablePinchGuard?: boolean
}

export interface GlobalUiZoomHudState {
  hudPercent: number | null
  hudVisible: boolean
}

/**
 * Unifies desktop global Ctrl+wheel & Ctrl++/Ctrl+-/Ctrl+0 shortcuts onto the
 * single-source-of-truth workspace uiScale (yielding to active TabZoomBoundary
 * and local content canvases), while installing a root-level mobile anti-pinch
 * guard that preserves single-finger scroll and legitimate canvas pinch zoom.
 */
export function useGlobalUiZoom({
  uiScale,
  onScaleChange,
  enableGlobalZoom = true,
  enablePinchGuard = true,
}: UseGlobalUiZoomOptions): GlobalUiZoomHudState {
  const scaleRef = useRef<UiScale>(uiScale)
  scaleRef.current = uiScale

  const onScaleChangeRef = useRef(onScaleChange)
  onScaleChangeRef.current = onScaleChange

  const wheelAccumRef = useRef(0)
  const wheelIdleTimerRef = useRef<number | null>(null)
  const hudTimerRef = useRef<number | null>(null)
  const [hudPercent, setHudPercent] = useState<number | null>(null)
  const [hudVisible, setHudVisible] = useState(false)

  const flashHud = useCallback((percent: number) => {
    setHudPercent(percent)
    setHudVisible(true)
    if (typeof window === "undefined") return
    if (hudTimerRef.current !== null) {
      window.clearTimeout(hudTimerRef.current)
    }
    hudTimerRef.current = window.setTimeout(() => {
      setHudVisible(false)
      hudTimerRef.current = null
    }, UI_SCALE_HUD_DURATION_MS)
  }, [])

  const applyAction = useCallback(
    (action: GlobalUiZoomAction, stepPercent: number, steps = 1) => {
      const current = scaleRef.current
      const next = computeSteppedUiScale(current, action, stepPercent, steps)
      scaleRef.current = next
      if (next !== current) {
        onScaleChangeRef.current(next)
      }
      flashHud(uiScaleToPercent(next))
    },
    [flashHud],
  )

  useEffect(() => {
    return () => {
      if (typeof window === "undefined") return
      if (hudTimerRef.current !== null) {
        window.clearTimeout(hudTimerRef.current)
        hudTimerRef.current = null
      }
      if (wheelIdleTimerRef.current !== null) {
        window.clearTimeout(wheelIdleTimerRef.current)
        wheelIdleTimerRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (!enableGlobalZoom || typeof window === "undefined") return

    const scheduleWheelIdleReset = () => {
      if (wheelIdleTimerRef.current !== null) {
        window.clearTimeout(wheelIdleTimerRef.current)
      }
      wheelIdleTimerRef.current = window.setTimeout(() => {
        wheelAccumRef.current = 0
        wheelIdleTimerRef.current = null
      }, UI_SCALE_WHEEL_IDLE_MS)
    }

    const handleWheel = (event: WheelEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return
      if (!event.cancelable || event.defaultPrevented) return
      if (isInsideLocalWheelZoomSurface(event.target)) return

      const px = wheelDeltaToPixels(event.deltaY, event.deltaMode)
      if (!Number.isFinite(px) || px === 0) return

      event.preventDefault()

      if (Math.abs(px) >= 50) {
        wheelAccumRef.current = 0
        const steps = Math.min(2, Math.max(1, Math.round(Math.abs(px) / 120)))
        applyAction(px < 0 ? "in" : "out", UI_SCALE_WHEEL_STEP_PERCENT, steps)
        return
      }

      // Accumulate small trackpad pinch / high-resolution wheel deltas.
      wheelAccumRef.current += px
      scheduleWheelIdleReset()
      let emitted = 0
      while (
        Math.abs(wheelAccumRef.current) >= UI_SCALE_WHEEL_ACCUM_THRESHOLD &&
        emitted < 2
      ) {
        if (wheelAccumRef.current < 0) {
          wheelAccumRef.current += UI_SCALE_WHEEL_ACCUM_THRESHOLD
          applyAction("in", UI_SCALE_WHEEL_STEP_PERCENT, 1)
        } else {
          wheelAccumRef.current -= UI_SCALE_WHEEL_ACCUM_THRESHOLD
          applyAction("out", UI_SCALE_WHEEL_STEP_PERCENT, 1)
        }
        emitted += 1
      }
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      const action = resolveGlobalUiZoomKeyAction(event)
      if (!action) return
      event.preventDefault()
      applyAction(action, UI_SCALE_KEY_STEP_PERCENT, 1)
    }

    window.addEventListener("wheel", handleWheel, { passive: false })
    window.addEventListener("keydown", handleKeyDown)
    return () => {
      window.removeEventListener("wheel", handleWheel)
      window.removeEventListener("keydown", handleKeyDown)
      wheelAccumRef.current = 0
      if (wheelIdleTimerRef.current !== null) {
        window.clearTimeout(wheelIdleTimerRef.current)
        wheelIdleTimerRef.current = null
      }
    }
  }, [enableGlobalZoom, applyAction])

  useEffect(() => {
    if (!enablePinchGuard || typeof window === "undefined") return

    const handleTouchMove = (event: TouchEvent) => {
      if (shouldBlockRootPinchTouchEvent(event)) {
        event.preventDefault()
      }
    }

    const handleGesture = (event: Event) => {
      if (!event.cancelable || event.defaultPrevented) return
      if (isInsideLocalPinchCanvas(event.target)) return
      event.preventDefault()
    }

    window.addEventListener("touchmove", handleTouchMove, { passive: false })
    window.addEventListener("gesturestart", handleGesture, { passive: false })
    window.addEventListener("gesturechange", handleGesture, { passive: false })
    return () => {
      window.removeEventListener("touchmove", handleTouchMove)
      window.removeEventListener("gesturestart", handleGesture)
      window.removeEventListener("gesturechange", handleGesture)
    }
  }, [enablePinchGuard])

  return { hudPercent, hudVisible }
}
