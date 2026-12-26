import { useCallback, useEffect, useRef, useState, type RefObject } from "react"

export const SWIPE_TOUCH_SLOP = 10
export const SWIPE_AXIS_RATIO = 1.25
export const SWIPE_FLICK_VELOCITY = 0.45 // px / ms
export const SWIPE_FLICK_MIN_DX = 24
export const SWIPE_CLICK_SUPPRESS_MS = 450
export const SWIPE_VELOCITY_WINDOW_MS = 100
export const SWIPE_SPRING_TRANSITION = "220ms cubic-bezier(0.22, 1, 0.36, 1)"

const pendingSpringCleanups = new WeakMap<HTMLElement, () => void>()

export function cancelSpringTransitionCleanup(target: HTMLElement | null | undefined): void {
  if (!target) return
  const cancel = pendingSpringCleanups.get(target)
  if (cancel) {
    pendingSpringCleanups.delete(target)
    cancel()
  }
}

export function scheduleSpringTransitionCleanup(
  target: HTMLElement | null | undefined,
  onDone?: () => void,
  timeoutMs = 260,
): void {
  if (!target) return
  cancelSpringTransitionCleanup(target)
  let finished = false
  const finish = () => {
    if (finished) return
    finished = true
    pendingSpringCleanups.delete(target)
    target.removeEventListener("transitionend", onTransitionEnd)
    window.clearTimeout(timer)
    if (target.getAttribute("data-swipe-dragging") !== "true") {
      target.style.transition = ""
      onDone?.()
    }
  }
  const onTransitionEnd = (ev: Event) => {
    if (ev.target !== target) return
    finish()
  }
  const timer = window.setTimeout(finish, timeoutMs)
  target.addEventListener("transitionend", onTransitionEnd)
  pendingSpringCleanups.set(target, () => {
    if (finished) return
    finished = true
    target.removeEventListener("transitionend", onTransitionEnd)
    window.clearTimeout(timer)
  })
}

const ALWAYS_IGNORE_SELECTOR =
  'input, textarea, select, [contenteditable="true"], [contenteditable=""], canvas, iframe, .sn-sel-action-bar, [data-no-swipe]'

const DEFAULT_INTERACTIVE_SELECTOR = 'button, a, summary, [role="button"]'

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches
}

export function hasActiveTextSelection(): boolean {
  if (typeof window === "undefined") return false
  const sel = window.getSelection?.()
  return Boolean(sel && !sel.isCollapsed && sel.toString().trim().length > 0)
}

export function isInsideScaledDocument(el: Element | null, container?: Element | null): boolean {
  if (el?.closest('[data-document-scale]:not([data-document-scale="1"])')) return true
  if (container?.closest('[data-document-scale]:not([data-document-scale="1"])')) return true
  if (container?.querySelector('[data-document-scale]:not([data-document-scale="1"])')) return true
  return false
}

export function computeEdgeRubberBand(dx: number): number {
  return (dx * 0.22) / (1 + Math.abs(dx) / 280)
}

export function computeCommitThreshold(containerWidth: number): number {
  const safeWidth = Number.isFinite(containerWidth) && containerWidth > 0 ? containerWidth : 360
  return Math.min(88, Math.max(52, safeWidth * 0.24))
}

export function hasHorizontalScrollRoom(
  startEl: Element | null,
  boundary: Element,
  dx: number,
): boolean {
  if (dx === 0) return false
  let node: Element | null = startEl
  while (node && node !== boundary) {
    if (node instanceof HTMLElement && node.scrollWidth > node.clientWidth + 2) {
      const overflowX = getComputedStyle(node).overflowX
      if (overflowX === "auto" || overflowX === "scroll") {
        // Finger moves left (dx < 0) -> content scrolls right (scrollLeft increases)
        if (dx < 0 && node.scrollLeft + node.clientWidth < node.scrollWidth - 1) return true
        // Finger moves right (dx > 0) -> content scrolls left (scrollLeft decreases)
        if (dx > 0 && node.scrollLeft > 1) return true
      }
    }
    node = node.parentElement
  }
  return false
}

function readEffectiveZoom(el: HTMLElement | null): number {
  if (!el || typeof window === "undefined") return 1
  let zoom = 1
  let cur: HTMLElement | null = el
  while (cur) {
    const inlineZoom = (cur.style as CSSStyleDeclaration & { zoom?: string }).zoom
    const raw =
      inlineZoom ||
      (typeof window.getComputedStyle === "function"
        ? (window.getComputedStyle(cur) as CSSStyleDeclaration & { zoom?: string }).zoom
        : "")
    const parsed = raw ? parseFloat(raw) : NaN
    if (Number.isFinite(parsed) && parsed > 0 && Math.abs(parsed - 1) > 0.001) {
      zoom *= parsed
    }
    cur = cur.parentElement
  }
  return zoom > 0 ? zoom : 1
}

function isNearScreenSystemEdge(container: HTMLElement, clientX: number): boolean {
  if (typeof window === "undefined") return false
  const rect = container.getBoundingClientRect()
  const vw = window.innerWidth || 0
  if (vw <= 0) return false
  // Only yield to OS back-swipe when the container itself touches the screen edge.
  if (rect.left < 8 && clientX < 20) return true
  if (rect.right > vw - 8 && clientX > vw - 20) return true
  return false
}

export function shouldIgnoreSwipeStart(
  target: EventTarget | null,
  clientX: number,
  container: HTMLElement,
  options?: {
    allowInteractiveSelector?: string
    ignoreSelector?: string
  },
): boolean {
  if (!(target instanceof Element)) return true
  if (hasActiveTextSelection()) return true
  if (isInsideScaledDocument(target, container)) return true
  if (isNearScreenSystemEdge(container, clientX)) return true

  if (target.closest(ALWAYS_IGNORE_SELECTOR)) return true

  // Ignore dialogs nested inside the swipe container, without blocking swipe containers rendered inside a dialog.
  const nestedDialog = target.closest("dialog")
  if (nestedDialog && nestedDialog !== container && container.contains(nestedDialog)) return true

  if (options?.ignoreSelector && target.closest(options.ignoreSelector)) return true

  const interactive = target.closest(DEFAULT_INTERACTIVE_SELECTOR)
  if (interactive) {
    if (!options?.allowInteractiveSelector) return true
    const allowed = target.closest(options.allowInteractiveSelector)
    if (!allowed) return true
    // If an unallowed nested interactive element sits inside an allowed container (e.g. an action button inside a card face),
    // respect the closer interactive element unless the interactive element itself matches allowInteractiveSelector.
    if (interactive !== allowed && allowed.contains(interactive) && !interactive.matches(options.allowInteractiveSelector)) {
      return true
    }
  }

  return false
}

export interface SwipeDragState {
  /** Zoom-normalized & edge-damped visual horizontal offset in px */
  dx: number
  /** Zoom-normalized horizontal offset before edge damping in px */
  rawDx: number
  /** Normalized drag progress 0..1 relative to container width */
  progress: number
  /** 1 = swiping left (next), -1 = swiping right (prev) */
  direction: 1 | -1
  /** Whether pulling past the first or last boundary */
  atEdge: boolean
  /** Container width in px */
  width: number
  /** Instantaneous horizontal velocity in px/ms (zoom-normalized) */
  velocityX: number
}

export interface SwipeCommitMeta {
  dx: number
  rawDx: number
  velocityX: number
  width: number
  flicked: boolean
}

export interface SwipeDragEndResult {
  committed: boolean
  direction: 1 | -1 | 0
  dx: number
  rawDx: number
  velocityX: number
  cancelled: boolean
}

export interface UseSwipePagerOptions {
  /** Optional external container ref (alternative to attaching the returned `ref` callback). */
  containerRef?: RefObject<HTMLElement | null>
  /** Called when a swipe commits: delta = 1 (next, left swipe) or -1 (prev, right swipe). */
  onTurn: (delta: 1 | -1, meta: SwipeCommitMeta) => void
  /** Enable/disable swipe handling (default true). */
  enabled?: boolean
  /** Whether a previous item exists (controls right-swipe rubber-banding; default true). */
  canPrev?: boolean
  /** Whether a next item exists (controls left-swipe rubber-banding; default true). */
  canNext?: boolean
  /** Allow desktop mouse drag to swipe (default false to protect text selection). */
  allowMouseDrag?: boolean
  /** Selector for interactive elements allowed to initiate swipe (e.g. ".sn-study-option"). */
  allowInteractiveSelector?: string
  /** Additional selector for elements that must never start a swipe. */
  ignoreSelector?: string
  /** Optional explicit zoom scale override; auto-detected if omitted. */
  zoomScale?: number
  /** Optional element resolver for built-in translate3d follow & spring-back. */
  getDragTarget?: (container: HTMLElement) => HTMLElement | null
  /** Optional cap (px) for built-in drag target translation. */
  maxDragOffset?: number
  /** Optional opacity fade (0..1) applied at max drag on built-in drag target. */
  dragFade?: number
  /** Called once horizontal drag locks. */
  onDragStart?: (container: HTMLElement) => void
  /** Called on every horizontal drag move with normalized metrics. */
  onDragMove?: (state: SwipeDragState, container: HTMLElement) => void
  /** Called when a locked horizontal drag ends or cancels. */
  onDragEnd?: (result: SwipeDragEndResult, container: HTMLElement) => void
}

export interface UseSwipePagerHandle {
  /** Callback ref to attach to the swipe container (handles conditional mount/unmount automatically). */
  ref: (node: HTMLElement | null) => void
  /** Returns true while post-swipe click suppression is active. */
  isClickSuppressed: () => boolean
  /** Programmatically cancel any active drag and reset styles cleanly. */
  cancel: () => void
}

interface VelocitySample {
  t: number
  x: number
}

interface ActiveGesture {
  protocol: "touch" | "pointer"
  id: number
  startX: number
  startY: number
  lastX: number
  lastMoveTime: number
  startTarget: Element
  axis: "x" | "y" | null
  zoomScale: number
  width: number
  samples: VelocitySample[]
  lastDisplayDx: number
  lastRawDx: number
  capturedPointer: boolean
  dragTarget: HTMLElement | null
}

function computeInstantVelocity(samples: VelocitySample[], now: number, zoomScale: number): number {
  if (samples.length < 2) return 0
  const last = samples[samples.length - 1]
  // If the finger paused before lifting, velocity should decay to 0.
  if (now - last.t > 85) return 0
  const cutoff = last.t - SWIPE_VELOCITY_WINDOW_MS
  let first = samples[0]
  for (let i = samples.length - 2; i >= 0; i -= 1) {
    first = samples[i]
    if (first.t <= cutoff) break
  }
  const dt = last.t - first.t
  if (dt < 4) return 0
  return (last.x - first.x) / dt / (zoomScale || 1)
}

export function useSwipePager(options: UseSwipePagerOptions): UseSwipePagerHandle {
  const [callbackNode, setCallbackNode] = useState<HTMLElement | null>(null)
  const optsRef = useRef(options)
  optsRef.current = options

  const activeRef = useRef<ActiveGesture | null>(null)
  const suppressClickUntilRef = useRef(0)
  const lastInputWasPointerRef = useRef(true)
  const cancelFnRef = useRef<() => void>(() => {})

  const ref = useCallback((node: HTMLElement | null) => {
    setCallbackNode(node)
  }, [])

  const isClickSuppressed = useCallback(() => {
    return performance.now() < suppressClickUntilRef.current
  }, [])

  const cancel = useCallback(() => {
    cancelFnRef.current()
  }, [])

  const externalRef = options.containerRef
  const enabled = options.enabled ?? true

  useEffect(() => {
    const container = callbackNode ?? externalRef?.current ?? null
    if (!container) return

    const controller = new AbortController()
    const { signal } = controller
    let lastDragTarget: HTMLElement | null = null

    function releaseCaptureIfNeeded(g: ActiveGesture) {
      if (!g.capturedPointer) return
      g.capturedPointer = false
      try {
        if (container && typeof container.releasePointerCapture === "function") {
          container.releasePointerCapture(g.id)
        }
      } catch {
        // Synthetic or already-released pointers safely ignored.
      }
    }

    function resetDragTarget(target: HTMLElement | null, animate: boolean) {
      if (!target) return
      cancelSpringTransitionCleanup(target)
      target.removeAttribute("data-swipe-dragging")
      if (animate && !prefersReducedMotion()) {
        target.style.transition = `transform ${SWIPE_SPRING_TRANSITION}, opacity 180ms ease-out`
        target.style.transform = ""
        target.style.opacity = ""
        scheduleSpringTransitionCleanup(target)
      } else {
        target.style.transition = "none"
        target.style.transform = ""
        target.style.opacity = ""
        requestAnimationFrame(() => {
          if (target.style.transition === "none") target.style.transition = ""
        })
      }
    }

    function clearGesture(cancelled: boolean, committed = false, direction: 1 | -1 | 0 = 0, velocityX = 0) {
      const g = activeRef.current
      if (!g) return
      activeRef.current = null
      releaseCaptureIfNeeded(g)
      const wasDraggingX = g.axis === "x"
      if (wasDraggingX) {
        container!.removeAttribute("data-dragging")
        const opts = optsRef.current
        if (opts.onDragEnd) {
          opts.onDragEnd(
            {
              committed,
              direction,
              dx: g.lastDisplayDx,
              rawDx: g.lastRawDx,
              velocityX,
              cancelled,
            },
            container!,
          )
        } else {
          resetDragTarget(g.dragTarget, !committed)
        }
      }
    }

    cancelFnRef.current = () => {
      clearGesture(true, false, 0, 0)
    }

    function beginGesture(
      protocol: "touch" | "pointer",
      id: number,
      clientX: number,
      clientY: number,
      target: EventTarget | null,
    ) {
      const opts = optsRef.current
      if (opts.enabled === false) return
      if (shouldIgnoreSwipeStart(target, clientX, container!, {
        allowInteractiveSelector: opts.allowInteractiveSelector,
        ignoreSelector: opts.ignoreSelector,
      })) {
        return
      }
      const dragTarget = opts.getDragTarget ? opts.getDragTarget(container!) : null
      const zoomScale =
        typeof opts.zoomScale === "number" && opts.zoomScale > 0
          ? opts.zoomScale
          : readEffectiveZoom(dragTarget ?? container!)
      const rect = container!.getBoundingClientRect()
      const width = (rect.width || container!.clientWidth || window.innerWidth || 360) / (zoomScale || 1)
      const now = performance.now()
      activeRef.current = {
        protocol,
        id,
        startX: clientX,
        startY: clientY,
        lastX: clientX,
        lastMoveTime: now,
        startTarget: target as Element,
        axis: null,
        zoomScale,
        width,
        samples: [{ t: now, x: clientX }],
        lastDisplayDx: 0,
        lastRawDx: 0,
        capturedPointer: false,
        dragTarget,
      }
    }

    function updateGesture(clientX: number, clientY: number, preventNative?: () => void) {
      const g = activeRef.current
      if (!g) return
      const opts = optsRef.current
      if (opts.enabled === false || hasActiveTextSelection() || isInsideScaledDocument(g.startTarget, container)) {
        clearGesture(true)
        return
      }
      if (g.axis === "y") return

      const rawScreenDx = clientX - g.startX
      const rawScreenDy = clientY - g.startY

      if (g.axis === null) {
        if (Math.hypot(rawScreenDx, rawScreenDy) < SWIPE_TOUCH_SLOP) return
        if (Math.abs(rawScreenDx) < Math.abs(rawScreenDy) * SWIPE_AXIS_RATIO) {
          g.axis = "y"
          return
        }
        if (hasHorizontalScrollRoom(g.startTarget, container!, rawScreenDx)) {
          g.axis = "y"
          return
        }
        g.axis = "x"
        container!.setAttribute("data-dragging", "")
        if (g.protocol === "pointer" && typeof container!.setPointerCapture === "function") {
          try {
            container!.setPointerCapture(g.id)
            g.capturedPointer = true
          } catch {
            // Synthetic PointerEvent without active browser pointer.
          }
        }
        opts.onDragStart?.(container!)
      }

      // Locked horizontal drag
      preventNative?.()
      const now = performance.now()
      suppressClickUntilRef.current = now + SWIPE_CLICK_SUPPRESS_MS
      g.lastX = clientX
      g.lastMoveTime = now
      g.samples.push({ t: now, x: clientX })
      if (g.samples.length > 16) {
        g.samples.splice(0, g.samples.length - 12)
      }

      const rawVisualDx = rawScreenDx / (g.zoomScale || 1)
      const canPrev = opts.canPrev ?? true
      const canNext = opts.canNext ?? true
      const atEdge = (rawVisualDx > 0 && !canPrev) || (rawVisualDx < 0 && !canNext)
      let displayDx = atEdge ? computeEdgeRubberBand(rawVisualDx) : rawVisualDx
      if (typeof opts.maxDragOffset === "number" && opts.maxDragOffset > 0) {
        displayDx = Math.max(-opts.maxDragOffset, Math.min(opts.maxDragOffset, displayDx))
      }

      g.lastRawDx = rawVisualDx
      g.lastDisplayDx = displayDx
      const velocityX = computeInstantVelocity(g.samples, now, g.zoomScale)
      const direction: 1 | -1 = rawVisualDx < 0 ? 1 : -1
      const progress = Math.min(1, Math.abs(displayDx) / Math.max(1, g.width * 0.5))

      if (opts.onDragMove) {
        opts.onDragMove(
          {
            dx: displayDx,
            rawDx: rawVisualDx,
            progress,
            direction,
            atEdge,
            width: g.width,
            velocityX,
          },
          container!,
        )
      } else if (g.dragTarget) {
        lastDragTarget = g.dragTarget
        cancelSpringTransitionCleanup(g.dragTarget)
        g.dragTarget.setAttribute("data-swipe-dragging", "true")
        g.dragTarget.style.transition = "none"
        g.dragTarget.style.transform = `translate3d(${displayDx.toFixed(2)}px, 0, 0)`
        if (typeof opts.dragFade === "number" && opts.dragFade > 0) {
          g.dragTarget.style.opacity = String(Math.max(0.55, 1 - progress * opts.dragFade))
        }
      }
    }

    function finishGesture(clientX: number, clientY: number) {
      const g = activeRef.current
      if (!g) return
      const opts = optsRef.current
      if (opts.enabled === false || g.axis !== "x" || hasActiveTextSelection()) {
        clearGesture(false)
        return
      }
      const now = performance.now()
      // Include final point if it moved slightly since last move event
      if (clientX !== g.lastX) {
        g.samples.push({ t: now, x: clientX })
      }
      const rawVisualDx = (clientX - g.startX) / (g.zoomScale || 1)
      const absDx = Math.abs(rawVisualDx)
      const direction: 1 | -1 = rawVisualDx < 0 ? 1 : -1
      const canPrev = opts.canPrev ?? true
      const canNext = opts.canNext ?? true
      const canTurn = direction === 1 ? canNext : canPrev
      const velocityX = computeInstantVelocity(g.samples, now, g.zoomScale)
      const threshold = computeCommitThreshold(g.width)
      const flicked =
        Math.abs(velocityX) >= SWIPE_FLICK_VELOCITY &&
        absDx >= SWIPE_FLICK_MIN_DX &&
        Math.sign(velocityX) === Math.sign(rawVisualDx)
      const committed = canTurn && (absDx >= threshold || flicked)

      // Update final displayDx in case touchend coordinates shifted slightly
      const atEdge = !canTurn
      let displayDx = atEdge ? computeEdgeRubberBand(rawVisualDx) : rawVisualDx
      if (typeof opts.maxDragOffset === "number" && opts.maxDragOffset > 0) {
        displayDx = Math.max(-opts.maxDragOffset, Math.min(opts.maxDragOffset, displayDx))
      }
      g.lastRawDx = rawVisualDx
      g.lastDisplayDx = displayDx
      const width = g.width

      suppressClickUntilRef.current = now + SWIPE_CLICK_SUPPRESS_MS
      clearGesture(false, committed, committed ? direction : 0, velocityX)

      if (committed) {
        opts.onTurn(direction, {
          dx: displayDx,
          rawDx: rawVisualDx,
          velocityX,
          width,
          flicked,
        })
      }
      void clientY
    }

    // --- Touch events (non-passive touchmove to reliably block vertical scroll / overscroll once locked) ---
    const onTouchStart = (e: TouchEvent) => {
      lastInputWasPointerRef.current = true
      suppressClickUntilRef.current = 0
      if (e.touches.length !== 1) {
        clearGesture(true)
        return
      }
      const t = e.touches[0]
      const g = activeRef.current
      if (g && g.protocol === "pointer") {
        // Upgrade pointer gesture initiated milliseconds earlier by the same browser touch to touch protocol.
        g.protocol = "touch"
        g.id = t.identifier
        return
      }
      if (!g) {
        beginGesture("touch", t.identifier, t.clientX, t.clientY, e.target)
      }
    }

    const onTouchMove = (e: TouchEvent) => {
      const g = activeRef.current
      if (!g || g.protocol !== "touch") return
      if (e.touches.length !== 1) {
        clearGesture(true)
        return
      }
      const t = Array.from(e.touches).find((item) => item.identifier === g.id)
      if (!t) {
        clearGesture(true)
        return
      }
      updateGesture(t.clientX, t.clientY, () => {
        if (e.cancelable) e.preventDefault()
      })
    }

    const onTouchEnd = (e: TouchEvent) => {
      const g = activeRef.current
      if (!g || g.protocol !== "touch") return
      if (e.touches.length > 0) {
        clearGesture(true)
        return
      }
      const t = Array.from(e.changedTouches).find((item) => item.identifier === g.id)
      if (!t) {
        clearGesture(true)
        return
      }
      finishGesture(t.clientX, t.clientY)
    }

    const onTouchCancel = () => {
      if (activeRef.current?.protocol === "touch") {
        clearGesture(true)
      }
    }

    // --- Pointer events (handles pen/touch-pointer synthesis & optional mouse drag, yields to touch if upgraded) ---
    const onPointerDown = (e: PointerEvent) => {
      lastInputWasPointerRef.current = true
      suppressClickUntilRef.current = 0
      if (e.pointerType === "mouse" && !optsRef.current.allowMouseDrag) return
      if (!e.isPrimary) {
        clearGesture(true)
        return
      }
      if (activeRef.current) return
      beginGesture("pointer", e.pointerId, e.clientX, e.clientY, e.target)
    }

    const onPointerMove = (e: PointerEvent) => {
      const g = activeRef.current
      if (!g || g.protocol !== "pointer" || g.id !== e.pointerId) return
      if (e.pointerType === "mouse" && !optsRef.current.allowMouseDrag) {
        clearGesture(true)
        return
      }
      updateGesture(e.clientX, e.clientY)
    }

    const onPointerUp = (e: PointerEvent) => {
      const g = activeRef.current
      if (!g || g.protocol !== "pointer" || g.id !== e.pointerId) return
      if (e.pointerType === "mouse" && !optsRef.current.allowMouseDrag) {
        clearGesture(true)
        return
      }
      finishGesture(e.clientX, e.clientY)
    }

    const onPointerCancel = (e: PointerEvent) => {
      const g = activeRef.current
      if (!g || g.protocol !== "pointer" || g.id !== e.pointerId) return
      clearGesture(true)
    }

    // --- Keyboard / Click capture suppression (never blocks keyboard Enter/Space) ---
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Enter" || e.key === " " || e.code === "Space") {
        lastInputWasPointerRef.current = false
      }
    }

    const onClickCapture = (e: MouseEvent) => {
      if (performance.now() < suppressClickUntilRef.current && (e.detail > 0 || lastInputWasPointerRef.current)) {
        e.preventDefault()
        e.stopPropagation()
      }
    }

    const onVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        clearGesture(true)
      }
    }

    container.addEventListener("touchstart", onTouchStart, { signal, passive: true })
    container.addEventListener("touchmove", onTouchMove, { signal, passive: false })
    container.addEventListener("touchend", onTouchEnd, { signal, passive: true })
    container.addEventListener("touchcancel", onTouchCancel, { signal, passive: true })
    container.addEventListener("pointerdown", onPointerDown, { signal })
    container.addEventListener("pointermove", onPointerMove, { signal })
    container.addEventListener("pointerup", onPointerUp, { signal })
    container.addEventListener("pointercancel", onPointerCancel, { signal })
    container.addEventListener("lostpointercapture", onPointerCancel, { signal })
    container.addEventListener("keydown", onKeyDown, { signal, capture: true })
    container.addEventListener("click", onClickCapture, { signal, capture: true })
    document.addEventListener("visibilitychange", onVisibilityChange, { signal })

    return () => {
      clearGesture(true)
      cancelSpringTransitionCleanup(lastDragTarget)
      lastDragTarget = null
      controller.abort()
    }
  }, [callbackNode, externalRef, enabled])

  return { ref, isClickSuppressed, cancel }
}
