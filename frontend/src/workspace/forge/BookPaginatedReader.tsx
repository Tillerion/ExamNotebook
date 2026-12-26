import { documentPinch } from "../documentPinch"
import {
  cancelSpringTransitionCleanup,
  scheduleSpringTransitionCleanup,
  SWIPE_SPRING_TRANSITION,
  useSwipePager,
} from "../useSwipePager"
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
  type RefObject,
} from "react"
import { ChevronLeft, ChevronRight } from "lucide-react"
import {
  BOOK_TURN_SPEED_MS,
  computeBookPageMetrics,
  computePageCountFromScrollWidth,
  formatPageIndicator,
  loadBookChapterPageProgress,
  prefersReducedMotion,
  saveBookChapterPageProgress,
  snapPageToSpread,
  type BookPageMetrics,
  type BookTurnEffect,
  type BookTurnSpeed,
} from "./bookPagination"

export interface BookPaginatedReaderProps {
  bookId: string
  chapterId: string
  chapterIndex: number
  chapterTitle: string
  chapterStatus: string
  effectiveLayout: "single" | "spread"
  stageWidth: number
  stageHeight: number
  effect: BookTurnEffect
  speed: BookTurnSpeed
  hasPrevChapter: boolean
  hasNextChapter: boolean
  prevChapterLabel?: string
  nextChapterLabel?: string
  jumpToLastPageNonce?: number
  scrollToBlockRequest?: { blockId: string; nonce: number } | null
  ensureEndDockVisibleNonce?: number
  onGoPrevChapter: () => void
  onGoNextChapter: () => void
  onPageTurned?: () => void
  stageRef?: RefObject<HTMLDivElement | null>
  children: ReactNode
}

interface ActiveTurnAnim {
  token: number
  effect: Exclude<BookTurnEffect, "none">
  direction: "next" | "prev"
  durationMs: number
  isSpread: boolean
}

function isEditableOrModalActive(): boolean {
  if (typeof document === "undefined") return false
  const active = document.activeElement as HTMLElement | null
  if (active) {
    const tag = active.tagName
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || active.isContentEditable) {
      return true
    }
    if (active.closest(".sn-book-qa-float, .sn-v4-mermaid-lightbox, [role='dialog']")) {
      return true
    }
  }
  if (document.querySelector(".sn-v4-mermaid-lightbox, .sn-rich-lightbox")) {
    return true
  }
  return false
}

function hasActiveTextSelection(): boolean {
  if (typeof window === "undefined") return false
  const sel = window.getSelection?.()
  return Boolean(sel && !sel.isCollapsed && sel.toString().trim().length > 0)
}

function canNestedElementScroll(target: EventTarget | null, boundary: HTMLElement | null, deltaX: number, deltaY: number): boolean {
  if (!(target instanceof HTMLElement)) return false
  let cur: HTMLElement | null = target
  while (cur && cur !== boundary) {
    if (
      cur.classList.contains("sn-book-qa-float") ||
      cur.classList.contains("sn-sel-action-bar") ||
      cur.classList.contains("sn-book-style-popover") ||
      cur.classList.contains("sn-book-layout-popover") ||
      cur.classList.contains("sn-book-inline-editor")
    ) {
      return true
    }
    const style = window.getComputedStyle(cur)
    const overflowY = style.overflowY
    const overflowX = style.overflowX
    const scrollableY = (overflowY === "auto" || overflowY === "scroll") && cur.scrollHeight > cur.clientHeight + 2
    const scrollableX = (overflowX === "auto" || overflowX === "scroll") && cur.scrollWidth > cur.clientWidth + 2

    if (scrollableY && Math.abs(deltaY) >= Math.abs(deltaX)) {
      if (deltaY > 0 && cur.scrollTop + cur.clientHeight < cur.scrollHeight - 2) return true
      if (deltaY < 0 && cur.scrollTop > 2) return true
    }
    if (scrollableX && Math.abs(deltaX) > Math.abs(deltaY)) {
      if (deltaX > 0 && cur.scrollLeft + cur.clientWidth < cur.scrollWidth - 2) return true
      if (deltaX < 0 && cur.scrollLeft > 2) return true
    }
    cur = cur.parentElement
  }
  return false
}

let snapshotSerial = 0

function scopeSnapshotSvg(svg: SVGSVGElement) {
  const prefix = "sn-snap-" + ++snapshotSerial + "-"
  const nodes = [svg, ...Array.from(svg.querySelectorAll("*")).filter(
    node => node instanceof SVGElement && node.closest("svg") === svg)]
  const ids = new Map<string,string>()
  for (const node of nodes) {
    if (!node.id) continue
    ids.set(node.id, prefix + node.id)
    node.id = prefix + node.id
  }
  const urls = (value: string) => value.replace(/url\(\s*(["']?)#([^"')\s]+)\1\s*\)/gi,
    (all, _quote, id) => ids.has(id) ? all.replace("#"+id, "#"+ids.get(id)) : all)
  for (const node of nodes) {
    for (const attr of Array.from(node.attributes)) {
      const value = attr.value
      if (attr.localName === "href" || attr.name === "xlink:href") {
        if (value.startsWith("#") && ids.has(value.slice(1))) attr.value = "#" + ids.get(value.slice(1))
      } else if (["aria-labelledby","aria-describedby"].includes(attr.name)) {
        attr.value = value.replace(/\S+/g, id => ids.get(id) ?? id)
      } else if (value.includes("#")) attr.value = urls(value)
    }
    if (node.localName === "style") {
      // Only selector lists before an opening brace can contain ID selectors.
      node.textContent = urls(node.textContent ?? "").replace(/[^{}]+(?=\{)/g,
        selectors => selectors.replace(/#[\w-]+/g, token =>
          ids.has(token.slice(1)) ? "#" + ids.get(token.slice(1)) : token))
    }
  }
}

export function cloneFlowVisualNode<T extends HTMLElement | SVGSVGElement>(flowEl: T): T {
  const clone = flowEl.cloneNode(true) as T
  const nodes = [clone, ...Array.from(clone.querySelectorAll("*"))]
  for (const node of nodes) {
    node.removeAttribute("data-testid")
    if (!(node instanceof SVGElement)) node.removeAttribute("id")
  }
  for (const node of nodes) {
    if (node instanceof SVGSVGElement) scopeSnapshotSvg(node)
  }
  // Replace iframes with calm surface placeholders to avoid reloading sandboxes
  const origIframes = flowEl.querySelectorAll("iframe")
  const cloneIframes = clone.querySelectorAll("iframe")
  cloneIframes.forEach((iframeEl, idx) => {
    const srcIframe = origIframes[idx]
    const rect = srcIframe?.getBoundingClientRect()
    const stub = document.createElement("div")
    stub.className = "sn-book-clone-iframe-stub"
    stub.style.width = rect && rect.width > 0 ? `${Math.round(rect.width)}px` : "100%"
    stub.style.height = rect && rect.height > 0 ? `${Math.round(rect.height)}px` : "220px"
    iframeEl.replaceWith(stub)
  })
  // Copy canvas pixels (ECharts) onto cloned canvases
  const origCanvases = flowEl.querySelectorAll("canvas")
  const cloneCanvases = clone.querySelectorAll("canvas")
  cloneCanvases.forEach((cCanvas, idx) => {
    const srcCanvas = origCanvases[idx]
    if (!srcCanvas || srcCanvas.width === 0 || srcCanvas.height === 0) return
    cCanvas.width = srcCanvas.width
    cCanvas.height = srcCanvas.height
    try {
      const ctx = cCanvas.getContext("2d")
      ctx?.drawImage(srcCanvas, 0, 0)
    } catch {
      // ignore tainted canvas
    }
  })
  return clone
}

function buildSnapshotSheetElement(
  flowEl: HTMLElement,
  metrics: BookPageMetrics,
  offsetPx: number,
  extraClass = "",
): HTMLDivElement {
  const sheet = document.createElement("div")
  sheet.className = `sn-book-turn-sheet${extraClass ? ` ${extraClass}` : ""}`
  sheet.style.padding = `${metrics.padTop}px ${metrics.padX}px ${metrics.padBottom}px`

  const viewport = document.createElement("div")
  viewport.className = "sn-book-col-viewport"
  viewport.style.width = `${metrics.viewportWidth}px`
  viewport.style.height = `${metrics.viewportHeight}px`

  const clonedFlow = cloneFlowVisualNode(flowEl)
  clonedFlow.style.left = `${-offsetPx}px`
  clonedFlow.style.width = `${metrics.viewportWidth}px`
  clonedFlow.style.height = `${metrics.viewportHeight}px`
  clonedFlow.style.columnWidth = `${metrics.columnWidth}px`
  clonedFlow.style.columnGap = `${metrics.columnGap}px`

  viewport.appendChild(clonedFlow)
  sheet.appendChild(viewport)
  return sheet
}

export function BookPaginatedReader({
  bookId,
  chapterId,
  chapterIndex,
  chapterTitle,
  chapterStatus,
  effectiveLayout,
  stageWidth,
  stageHeight,
  effect,
  speed,
  hasPrevChapter,
  hasNextChapter,
  prevChapterLabel,
  nextChapterLabel,
  jumpToLastPageNonce = 0,
  scrollToBlockRequest = null,
  ensureEndDockVisibleNonce = 0,
  onGoPrevChapter,
  onGoNextChapter,
  onPageTurned,
  stageRef,
  children,
}: BookPaginatedReaderProps) {
  const internalStageRef = useRef<HTMLDivElement>(null)
  const resolvedStageRef = stageRef ?? internalStageRef
  const flowRef = useRef<HTMLDivElement>(null)
  const endSentinelRef = useRef<HTMLSpanElement>(null)
  const overlayHostRef = useRef<HTMLDivElement>(null)

  const metrics = useMemo(
    () => computeBookPageMetrics(effectiveLayout, stageWidth, stageHeight),
    [effectiveLayout, stageWidth, stageHeight],
  )

  const [totalPages, setTotalPages] = useState(1)
  const [currentPage, setCurrentPage] = useState(0)
  const [activeTurn, setActiveTurn] = useState<ActiveTurnAnim | null>(null)

  const currentPageRef = useRef(0)
  const totalPagesRef = useRef(1)
  const metricsRef = useRef(metrics)
  metricsRef.current = metrics

  const lastChapterKeyRef = useRef("")
  const pendingRestoreRatioRef = useRef<number | null>(null)
  const pendingJumpToLastRef = useRef(false)
  const lastJumpNonceRef = useRef(jumpToLastPageNonce)
  const prevLayoutRef = useRef(effectiveLayout)
  const turnTokenRef = useRef(0)
  const turnTimerRef = useRef<number | null>(null)
  const liveSurfaceRef = useRef<HTMLDivElement | null>(null)
  const wheelStateRef = useRef<{ lastTurnAt: number; lastEventAt: number; peakDelta: number; lastSign: number; locked: boolean }>({
    lastTurnAt: 0,
    lastEventAt: 0,
    peakDelta: 0,
    lastSign: 0,
    locked: false,
  })

  const clearTurnOverlay = useCallback(() => {
    if (turnTimerRef.current !== null) {
      window.clearTimeout(turnTimerRef.current)
      turnTimerRef.current = null
    }
    if (overlayHostRef.current) {
      overlayHostRef.current.innerHTML = ""
    }
    setActiveTurn(null)
  }, [])

  // Cleanup on unmount
  useEffect(() => clearTurnOverlay, [clearTurnOverlay])

  // Track pending jump-to-last-page requests (from previous chapter edge turn)
  useEffect(() => {
    if (jumpToLastPageNonce > lastJumpNonceRef.current) {
      lastJumpNonceRef.current = jumpToLastPageNonce
      pendingJumpToLastRef.current = true
    }
  }, [jumpToLastPageNonce])

  // When chapter changes, initialize target restore ratio or jump-to-last-page
  useLayoutEffect(() => {
    const key = `${bookId}:${chapterId}:${chapterStatus}`
    if (lastChapterKeyRef.current === key) return
    lastChapterKeyRef.current = key
    clearTurnOverlay()

    if (pendingJumpToLastRef.current) {
      pendingRestoreRatioRef.current = null
      currentPageRef.current = 0
      setCurrentPage(0)
      return
    }
    const saved = loadBookChapterPageProgress(bookId, chapterId)
    if (saved && saved.ratio > 0) {
      pendingRestoreRatioRef.current = saved.ratio
    } else {
      pendingRestoreRatioRef.current = null
      currentPageRef.current = 0
      setCurrentPage(0)
    }
  }, [bookId, chapterId, chapterStatus, clearTurnOverlay])

  // Preserve reading ratio when toggling single <-> spread
  useLayoutEffect(() => {
    if (prevLayoutRef.current !== effectiveLayout) {
      prevLayoutRef.current = effectiveLayout
      clearTurnOverlay()
      const maxPrev = Math.max(1, totalPagesRef.current - 1)
      if (currentPageRef.current > 0) {
        pendingRestoreRatioRef.current = currentPageRef.current / maxPrev
      }
    }
  }, [effectiveLayout, clearTurnOverlay])

  const measureAndSyncPages = useCallback(() => {
    const flowEl = flowRef.current
    if (!flowEl) return
    const m = metricsRef.current
    const scrollW = flowEl.scrollWidth
    let sentinelRightRelative: number | undefined
    if (m.pagesPerView === 2 && endSentinelRef.current) {
      const flowRect = flowEl.getBoundingClientRect()
      const sRect = endSentinelRef.current.getBoundingClientRect()
      if (flowRect.width > 0) {
        sentinelRightRelative = sRect.right - flowRect.left
      }
    }
    const measured = computePageCountFromScrollWidth(
      scrollW,
      m.columnWidth,
      m.columnGap,
      m.pagesPerView,
      sentinelRightRelative,
    )
    totalPagesRef.current = measured
    setTotalPages(measured)

    let nextIdx = currentPageRef.current
    if (pendingJumpToLastRef.current) {
      nextIdx = snapPageToSpread(measured - 1, measured, m.pagesPerView)
      if (measured > 1 || chapterStatus !== "ready") {
        pendingJumpToLastRef.current = false
      }
    } else if (pendingRestoreRatioRef.current !== null) {
      const target = Math.round(pendingRestoreRatioRef.current * Math.max(0, measured - 1))
      nextIdx = snapPageToSpread(target, measured, m.pagesPerView)
      if (measured > 1) {
        pendingRestoreRatioRef.current = null
      }
    } else {
      nextIdx = snapPageToSpread(currentPageRef.current, measured, m.pagesPerView)
    }

    if (nextIdx !== currentPageRef.current) {
      currentPageRef.current = nextIdx
      setCurrentPage(nextIdx)
    }
  }, [chapterStatus])

  // Re-measure whenever geometry or chapter content changes
  useLayoutEffect(() => {
    measureAndSyncPages()
    const rafId = window.requestAnimationFrame(() => measureAndSyncPages())
    return () => window.cancelAnimationFrame(rafId)
  }, [
    measureAndSyncPages,
    bookId,
    chapterId,
    chapterStatus,
    metrics.viewportWidth,
    metrics.viewportHeight,
    metrics.columnWidth,
    metrics.columnGap,
    metrics.pagesPerView,
  ])

  // Observe dynamic DOM mutations (Mermaid async render, quiz/notes toggle, font load)
  useEffect(() => {
    const flowEl = flowRef.current
    if (!flowEl) return
    let timer: number | null = null
    const scheduleMeasure = () => {
      if (timer !== null) window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        timer = null
        measureAndSyncPages()
      }, 48)
    }

    const ro =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(() => scheduleMeasure())
        : null
    ro?.observe(flowEl)

    const mo =
      typeof MutationObserver !== "undefined"
        ? new MutationObserver(() => scheduleMeasure())
        : null
    mo?.observe(flowEl, { childList: true, subtree: true, attributes: false })

    let cancelled = false
    if (typeof document !== "undefined" && document.fonts?.ready) {
      void document.fonts.ready.then(() => {
        if (!cancelled) measureAndSyncPages()
      })
    }

    return () => {
      cancelled = true
      if (timer !== null) window.clearTimeout(timer)
      ro?.disconnect()
      mo?.disconnect()
    }
  }, [measureAndSyncPages, chapterId])

  // Persist chapter reading page progress
  useEffect(() => {
    if (chapterStatus !== "ready") return
    saveBookChapterPageProgress(bookId, chapterId, currentPage, totalPages)
  }, [bookId, chapterId, chapterStatus, currentPage, totalPages])

  // Jump to specific block when requested (e.g., "改写本节" from selection bar)
  useEffect(() => {
    if (!scrollToBlockRequest?.blockId || !flowRef.current) return
    const flowEl = flowRef.current
    const targetEl = flowEl.querySelector<HTMLElement>(
      `[data-book-block-id="${scrollToBlockRequest.blockId}"]`,
    )
    if (!targetEl) return
    const flowRect = flowEl.getBoundingClientRect()
    const tRect = targetEl.getBoundingClientRect()
    const relX = Math.max(0, tRect.left - flowRect.left)
    const m = metricsRef.current
    const colIdx = Math.floor(relX / m.colStep)
    const snapped = snapPageToSpread(colIdx, totalPagesRef.current, m.pagesPerView)
    currentPageRef.current = snapped
    setCurrentPage(snapped)
  }, [scrollToBlockRequest])

  // When user expands chapter-end Quiz / Flashcards, ensure the newly revealed panel is visible on screen
  useEffect(() => {
    if (ensureEndDockVisibleNonce <= 0) return
    const timer = window.setTimeout(() => {
      measureAndSyncPages()
      const flowEl = flowRef.current
      if (!flowEl) return
      const endBody = flowEl.querySelector<HTMLElement>(".sn-book-end-body")
      if (!endBody) return
      const flowRect = flowEl.getBoundingClientRect()
      const bodyRect = endBody.getBoundingClientRect()
      const m = metricsRef.current
      const colIdx = Math.floor(Math.max(0, bodyRect.left - flowRect.left) / m.colStep)
      const visibleStart = currentPageRef.current
      const visibleEnd = visibleStart + m.pagesPerView - 1
      if (colIdx < visibleStart || colIdx > visibleEnd) {
        const snapped = snapPageToSpread(colIdx, totalPagesRef.current, m.pagesPerView)
        currentPageRef.current = snapped
        setCurrentPage(snapped)
      }
    }, 64)
    return () => window.clearTimeout(timer)
  }, [ensureEndDockVisibleNonce, measureAndSyncPages])

  const triggerPageTurn = useCallback(
    (nextPageIndex: number, direction: "next" | "prev") => {
      const m = metricsRef.current
      const snappedNext = snapPageToSpread(nextPageIndex, totalPagesRef.current, m.pagesPerView)
      const prevIdx = currentPageRef.current
      if (snappedNext === prevIdx) return

      pendingJumpToLastRef.current = false
      pendingRestoreRatioRef.current = null

      const durationMs = BOOK_TURN_SPEED_MS[speed] ?? 260
      const resolvedEffect: BookTurnEffect =
        effect === "none" || prefersReducedMotion() ? "none" : effect

      clearTurnOverlay()

      const flowEl = flowRef.current
      const hostEl = overlayHostRef.current
      if (resolvedEffect !== "none" && flowEl && hostEl) {
        const prevOffset = prevIdx * m.colStep
        const nextOffset = snappedNext * m.colStep
        const token = ++turnTokenRef.current
        const isSpread = m.pagesPerView === 2

        hostEl.innerHTML = ""

        if (resolvedEffect === "flip3d" && isSpread) {
          // True hardcover spine-hinged 3D spread flip!
          const halfMask = document.createElement("div")
          halfMask.className = `sn-book-turn-half-mask is-${direction}`
          halfMask.appendChild(buildSnapshotSheetElement(flowEl, m, prevOffset))
          hostEl.appendChild(halfMask)

          const leaf = document.createElement("div")
          leaf.className = `sn-book-turn-leaf-3d is-${direction}`

          const frontFace = document.createElement("div")
          frontFace.className = `sn-book-turn-leaf-face is-front is-${direction}`
          frontFace.appendChild(buildSnapshotSheetElement(flowEl, m, prevOffset))

          const backFace = document.createElement("div")
          backFace.className = `sn-book-turn-leaf-face is-back is-${direction}`
          backFace.appendChild(buildSnapshotSheetElement(flowEl, m, nextOffset))

          leaf.appendChild(frontFace)
          leaf.appendChild(backFace)
          hostEl.appendChild(leaf)
        } else {
          // Single-page cover / slide / fade / flip3d OR spread cover / slide / fade
          const snapshotLayer = buildSnapshotSheetElement(
            flowEl,
            m,
            prevOffset,
            `is-outgoing is-effect-${resolvedEffect} is-${direction}`,
          )
          hostEl.appendChild(snapshotLayer)
        }

        setActiveTurn({
          token,
          effect: resolvedEffect,
          direction,
          durationMs,
          isSpread,
        })

        turnTimerRef.current = window.setTimeout(() => {
          if (turnTokenRef.current === token) {
            clearTurnOverlay()
          }
        }, durationMs + 32)
      }

      currentPageRef.current = snappedNext
      setCurrentPage(snappedNext)
      onPageTurned?.()
    },
    [clearTurnOverlay, effect, onPageTurned, speed],
  )

  const goNext = useCallback(() => {
    const m = metricsRef.current
    const maxStart = snapPageToSpread(totalPagesRef.current - 1, totalPagesRef.current, m.pagesPerView)
    if (currentPageRef.current < maxStart) {
      triggerPageTurn(currentPageRef.current + m.pagesPerView, "next")
      return
    }
    if (hasNextChapter) {
      clearTurnOverlay()
      onPageTurned?.()
      onGoNextChapter()
    }
  }, [clearTurnOverlay, hasNextChapter, onGoNextChapter, onPageTurned, triggerPageTurn])

  const goPrev = useCallback(() => {
    const m = metricsRef.current
    if (currentPageRef.current > 0) {
      triggerPageTurn(Math.max(0, currentPageRef.current - m.pagesPerView), "prev")
      return
    }
    if (hasPrevChapter) {
      clearTurnOverlay()
      onPageTurned?.()
      onGoPrevChapter()
    }
  }, [clearTurnOverlay, hasPrevChapter, onGoPrevChapter, onPageTurned, triggerPageTurn])

  // Keyboard navigation: ArrowLeft/Right, PageUp/PageDown, Space (non-input focus only)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.ctrlKey || e.metaKey || e.altKey) return
      if (isEditableOrModalActive()) return
      const activeTag = (document.activeElement as HTMLElement | null)?.tagName
      if (e.key === " " && (activeTag === "BUTTON" || activeTag === "A" || hasActiveTextSelection())) {
        return
      }
      if (e.key === "ArrowRight" || e.key === "PageDown" || (e.key === " " && !e.shiftKey)) {
        e.preventDefault()
        goNext()
      } else if (e.key === "ArrowLeft" || e.key === "PageUp" || (e.key === " " && e.shiftKey)) {
        e.preventDefault()
        goPrev()
      }
    }
    window.addEventListener("keydown", handleKeyDown)
    return () => window.removeEventListener("keydown", handleKeyDown)
  }, [goNext, goPrev])

  // Inertial-aware mouse wheel & trackpad navigation via native non-passive listener
  useEffect(() => {
    const stageEl = resolvedStageRef.current
    if (!stageEl) return
    const onNativeWheel = (e: WheelEvent) => {
      if (e.ctrlKey || e.metaKey) return
      if (canNestedElementScroll(e.target, stageEl, e.deltaX, e.deltaY)) {
        return
      }
      const primaryDelta = Math.abs(e.deltaY) >= Math.abs(e.deltaX) ? e.deltaY : e.deltaX
      const absDelta = Math.abs(primaryDelta)
      if (absDelta < 12) return
      e.preventDefault()
      const now = Date.now()
      const sign = primaryDelta > 0 ? 1 : -1
      const st = wheelStateRef.current
      if (now - st.lastEventAt > 160 || (st.lastSign !== 0 && sign !== st.lastSign)) {
        st.locked = false
        st.peakDelta = 0
      }
      st.lastEventAt = now
      st.lastSign = sign
      if (st.locked) {
        // Track decaying trackpad inertia; only re-trigger on a fresh deliberate flick
        if (absDelta > st.peakDelta * 1.45 && absDelta >= 28 && now - st.lastTurnAt >= 260) {
          st.locked = false
        } else {
          st.peakDelta = Math.min(st.peakDelta, absDelta)
          return
        }
      }
      if (now - st.lastTurnAt < 240) return
      st.lastTurnAt = now
      st.peakDelta = absDelta
      st.locked = true
      if (sign > 0) {
        goNext()
      } else {
        goPrev()
      }
    }
    stageEl.addEventListener("wheel", onNativeWheel, { passive: false })
    return () => stageEl.removeEventListener("wheel", onNativeWheel)
  }, [goNext, goPrev, resolvedStageRef])

  const indicator = formatPageIndicator(currentPage, totalPages, metrics.pagesPerView)
  const maxStart = snapPageToSpread(totalPages - 1, totalPages, metrics.pagesPerView)
  const isAtFirstPage = currentPage <= 0
  const isAtLastPage = currentPage >= maxStart
  const canGoPrev = !isAtFirstPage || hasPrevChapter
  const canGoNext = !isAtLastPage || hasNextChapter

  const bindLiveSurface = useCallback((node: HTMLDivElement | null) => {
    liveSurfaceRef.current = node
    const cleanPinch = documentPinch(node)
    return () => {
      cancelSpringTransitionCleanup(node)
      liveSurfaceRef.current = null
      cleanPinch?.()
    }
  }, [])

  useSwipePager({
    containerRef: resolvedStageRef,
    enabled: true,
    canPrev: canGoPrev,
    canNext: canGoNext,
    allowMouseDrag: false,
    ignoreSelector: ".sn-v4-widget, .sn-v4-mermaid-stage, .sn-v4-chart, .sn-book-qa-float, .sn-book-edge-zone",
    onDragMove: (state) => {
      const surface = liveSurfaceRef.current
      if (!surface) return
      cancelSpringTransitionCleanup(surface)
      surface.setAttribute("data-swipe-dragging", "true")
      surface.style.transition = "none"
      if (effect === "flip3d" && !prefersReducedMotion()) {
        const tilt = Math.max(-14, Math.min(14, state.dx / 22))
        const shift = Math.max(-24, Math.min(24, state.dx * 0.14))
        surface.style.transformOrigin = state.dx < 0 ? "left center" : "right center"
        surface.style.transform = `perspective(1400px) translate3d(${shift.toFixed(2)}px, 0, 0) rotateY(${tilt.toFixed(2)}deg)`
      } else {
        const capped = Math.max(-120, Math.min(120, state.dx))
        surface.style.transformOrigin = ""
        surface.style.transform = `translate3d(${capped.toFixed(2)}px, 0, 0)`
        if (effect === "fade") {
          surface.style.opacity = String(Math.max(0.65, 1 - state.progress * 0.25))
        }
      }
    },
    onDragEnd: (result) => {
      const surface = liveSurfaceRef.current
      if (!surface) return
      cancelSpringTransitionCleanup(surface)
      surface.removeAttribute("data-swipe-dragging")
      if (result.committed || prefersReducedMotion()) {
        surface.style.transition = "none"
        surface.style.transform = ""
        surface.style.transformOrigin = ""
        surface.style.opacity = ""
        requestAnimationFrame(() => {
          if (surface.style.transition === "none") surface.style.transition = ""
        })
      } else {
        surface.style.transition = `transform ${SWIPE_SPRING_TRANSITION}, opacity 180ms ease-out`
        surface.style.transform = ""
        surface.style.opacity = ""
        scheduleSpringTransitionCleanup(surface, () => {
          surface.style.transformOrigin = ""
        })
      }
    },
    onTurn: (delta) => {
      if (delta > 0) goNext()
      else goPrev()
    },
  })

  const handleEdgeClick = useCallback(
    (dir: "prev" | "next") => {
      if (hasActiveTextSelection()) return
      if (dir === "next") goNext()
      else goPrev()
    },
    [goNext, goPrev],
  )

  const sheetAnimClass = activeTurn
    ? `is-turning is-turn-${activeTurn.effect} is-dir-${activeTurn.direction}${activeTurn.isSpread ? " is-spread-turn" : ""}`
    : ""

  const sheetStyle: CSSProperties = {
    width: `${metrics.sheetWidth}px`,
    height: `${metrics.sheetHeight}px`,
    padding: 0,
    ["--sn-book-page-h" as string]: `${metrics.viewportHeight}px`,
    ["--sn-book-turn-ms" as string]: `${activeTurn?.durationMs ?? BOOK_TURN_SPEED_MS[speed]}ms`,
  }

  const liveSurfaceStyle: CSSProperties = {
    padding: `${metrics.padTop}px ${metrics.padX}px ${metrics.padBottom}px`,
  }

  const flowStyle: CSSProperties = {
    width: `${metrics.viewportWidth}px`,
    height: `${metrics.viewportHeight}px`,
    columnWidth: `${metrics.columnWidth}px`,
    columnGap: `${metrics.columnGap}px`,
    left: `${-(currentPage * metrics.colStep)}px`,
  }

  return (
    <main
      className={`sn-book-paper-stage is-paginated is-layout-${metrics.effectiveLayout}`}
      ref={resolvedStageRef}
      data-testid="book-paginated-stage"
      data-effective-layout={metrics.effectiveLayout}
      data-turn-effect={effect}
      data-turn-speed={speed}
    >
      <div className="sn-book-paginated-main">
        {/* Left outer-margin click hotzone (~10.5% edge only — NEVER covers center text!) */}
        <button
          type="button"
          className="sn-book-edge-zone is-prev"
          disabled={!canGoPrev}
          onClick={() => handleEdgeClick("prev")}
          aria-label={
            isAtFirstPage && hasPrevChapter
              ? `回到上一章${prevChapterLabel ? `（${prevChapterLabel}）` : ""}末页`
              : "上一页"
          }
          title={
            isAtFirstPage && hasPrevChapter
              ? `回到上一章末页`
              : "上一页（← / PageUp）"
          }
          data-testid="book-edge-prev-btn"
        >
          <span className="sn-book-edge-chevron" aria-hidden="true">
            <ChevronLeft size={20} />
          </span>
        </button>

        {/* Physical Paper Sheet Container */}
        <article
          className={`sn-book-paper is-paginated is-layout-${metrics.effectiveLayout} ${sheetAnimClass}`}
          style={sheetStyle}
          data-testid="book-chapter-sheet"
          data-current-page={indicator.startPage}
          data-total-pages={indicator.totalPages}
        >
          {/* Live Interactive Layer (NEVER unmounts on turn so widgets/state stay alive!) */}
          <div ref={bindLiveSurface} className="sn-book-live-surface" style={liveSurfaceStyle}>
            <div
              className="sn-book-col-viewport"
              style={{
                width: `${metrics.viewportWidth}px`,
                height: `${metrics.viewportHeight}px`,
              }}
              data-testid="book-col-viewport"
            >
              <div
                ref={flowRef}
                className="sn-book-col-flow"
                style={flowStyle}
                data-testid="book-col-flow"
              >
                {children}
                <span
                  ref={endSentinelRef}
                  className="sn-book-end-sentinel"
                  aria-hidden="true"
                />
              </div>
            </div>
          </div>

          {/* Non-interactive Snapshot Transition Overlay Layer */}
          <div
            ref={overlayHostRef}
            className="sn-book-turn-overlay-host"
            aria-hidden="true"
          />

          {/* Subtle Hardcover Center Spine Shadow in Double-Page Spread Mode */}
          {metrics.effectiveLayout === "spread" && (
            <div
              className="sn-book-spread-spine"
              aria-hidden="true"
              data-testid="book-spread-spine"
            />
          )}
        </article>

        {/* Right outer-margin click hotzone (~10.5% edge only — NEVER covers center text!) */}
        <button
          type="button"
          className="sn-book-edge-zone is-next"
          disabled={!canGoNext}
          onClick={() => handleEdgeClick("next")}
          aria-label={
            isAtLastPage && hasNextChapter
              ? `进入下一章${nextChapterLabel ? `（${nextChapterLabel}）` : ""}`
              : "下一页"
          }
          title={
            isAtLastPage && hasNextChapter
              ? `进入下一章第 1 页`
              : "下一页（→ / PageDown / Space）"
          }
          data-testid="book-edge-next-btn"
        >
          <span className="sn-book-edge-chevron" aria-hidden="true">
            <ChevronRight size={20} />
          </span>
        </button>
      </div>

      {/* Restrained Folio Footer Bar: Prev + Page Counter & Progress + Next */}
      <div
        className="sn-book-page-footer"
        style={{ width: `${metrics.sheetWidth}px` }}
        data-testid="book-page-footer"
      >
        <button
          type="button"
          className="sn-book-page-nav-btn"
          disabled={!canGoPrev}
          onClick={goPrev}
          data-testid="book-page-prev-btn"
        >
          <ChevronLeft size={14} />
          <span>{isAtFirstPage && hasPrevChapter ? "上一章" : "上一页"}</span>
        </button>

        <div className="sn-book-page-folio">
          <span className="sn-book-page-folio-text sn-mono" data-testid="book-page-indicator">
            {indicator.label}
          </span>
          <div
            className="sn-book-page-progress"
            role="progressbar"
            aria-label={`第 ${chapterIndex} 章《${chapterTitle}》阅读进度`}
            aria-valuenow={indicator.percent}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div
              className="sn-book-page-progress-fill"
              style={{ width: `${indicator.percent}%` }}
            />
          </div>
        </div>

        <button
          type="button"
          className="sn-book-page-nav-btn"
          disabled={!canGoNext}
          onClick={goNext}
          data-testid="book-page-next-btn"
        >
          <span>{isAtLastPage && hasNextChapter ? "下一章" : "下一页"}</span>
          <ChevronRight size={14} />
        </button>
      </div>
    </main>
  )
}
