import {
  type CSSProperties,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react"
import type {
  WorkspaceTabZoomBoundaryProps,
  WorkspaceTabZoomCommand,
} from "./tabInteractionContracts"
import {
  TabZoomContext,
  type TabNativeZoomController,
  type TabNativeZoomStatus,
  type TabZoomContextValue,
  useIsomorphicLayoutEffect,
} from "./tabZoomContext"
import {
  applyGenericZoomCommand,
  clampGenericZoom,
  clampRawGenericZoom,
  computeTouchDistance,
  evaluatePinchGestureMove,
  GENERIC_ZOOM_DEFAULT,
  getSameHostTwoTouchPair,
  type PinchGestureState,
  shouldInterceptCtrlWheel,
  shouldProcessZoomCommand,
  wheelDeltaToPixels,
} from "./tabZoomModel"
import "./tabZoomBoundary.css"

const NATIVE_WHEEL_ACCUM_THRESHOLD = 60
const WHEEL_ACCUM_IDLE_MS = 250

function executeNativeZoomAction(
  native: TabNativeZoomController,
  action: WorkspaceTabZoomCommand["action"],
): void {
  if (action === "in") native.zoomIn()
  else if (action === "out") native.zoomOut()
  else native.reset()
}

export function TabZoomBoundary({
  tabId,
  messagesOnly = false,
  enabled,
  command,
  children,
}: WorkspaceTabZoomBoundaryProps) {
  const hostRef = useRef<HTMLDivElement | null>(null)

  const [genericScale, setGenericScale] = useState<number>(GENERIC_ZOOM_DEFAULT)
  const rawGenericScaleRef = useRef<number>(GENERIC_ZOOM_DEFAULT)
  const lastHandledCommandIdRef = useRef<number | null>(null)
  const lastAttemptedUnavailableIdRef = useRef<number | null>(null)
  const deferredCommandRef = useRef<WorkspaceTabZoomCommand | null>(null)
  const [commandStatus, setCommandStatus] = useState<
    "idle" | "applied" | "deferred" | "unavailable"
  >("idle")

  const [nativeController, setNativeController] =
    useState<TabNativeZoomController | null>(null)
  const nativeControllerRef = useRef<TabNativeZoomController | null>(null)
  const [nativeClaimCount, setNativeClaimCount] = useState(0)
  const nativeClaimRefCount = useRef(0)
  const nativeClaimedRef = useRef(false)
  const [nativeStatus, setNativeStatus] =
    useState<TabNativeZoomStatus>("loading")
  const [nativeReportedZoom, setNativeReportedZoom] = useState<string>("1")

  const enabledRef = useRef(enabled)
  enabledRef.current = enabled

  const wheelAccumRef = useRef(0)
  const wheelIdleTimerRef = useRef<number | null>(null)
  const touchGestureRef = useRef<PinchGestureState | null>(null)
  const touchEventSeenInCycleRef = useRef(false)
  const pointerPointsRef = useRef<
    Map<number, { clientX: number; clientY: number }>
  >(new Map())
  const pointerGestureRef = useRef<PinchGestureState | null>(null)

  const clearGestureState = useCallback(() => {
    wheelAccumRef.current = 0
    if (wheelIdleTimerRef.current !== null && typeof window !== "undefined") {
      window.clearTimeout(wheelIdleTimerRef.current)
      wheelIdleTimerRef.current = null
    }
    touchGestureRef.current = null
    touchEventSeenInCycleRef.current = false
    pointerPointsRef.current.clear()
    pointerGestureRef.current = null
  }, [])

  const contextValue = useMemo<TabZoomContextValue>(
    () => ({
      registerNativeController: (controller) => {
        nativeControllerRef.current = controller
        setNativeController(controller)
        setNativeStatus(controller.getStatus())
        setNativeReportedZoom(
          controller.getReportedZoom
            ? controller.getReportedZoom()
            : String(controller.getScale()),
        )
        return () => {
          if (nativeControllerRef.current === controller) {
            nativeControllerRef.current = null
            setNativeController(null)
            setNativeStatus("loading")
            setNativeReportedZoom("1")
          }
        }
      },
      claimNativeMode: () => {
        nativeClaimRefCount.current += 1
        nativeClaimedRef.current = nativeClaimRefCount.current > 0
        setNativeClaimCount((count) => count + 1)
        return () => {
          nativeClaimRefCount.current = Math.max(
            0,
            nativeClaimRefCount.current - 1,
          )
          nativeClaimedRef.current = nativeClaimRefCount.current > 0
          setNativeClaimCount((count) => Math.max(0, count - 1))
        }
      },
      notifyNativeStateChanged: (reportedZoom, status) => {
        setNativeReportedZoom((prev) =>
          prev === reportedZoom ? prev : reportedZoom,
        )
        setNativeStatus((prev) => (prev === status ? prev : status))
      },
    }),
    [],
  )

  // Process unique increasing per-tab menu commands; defer during known native loading intervals.
  useIsomorphicLayoutEffect(() => {
    const highWaterId =
      lastHandledCommandIdRef.current !== null &&
      lastAttemptedUnavailableIdRef.current !== null
        ? Math.max(
            lastHandledCommandIdRef.current,
            lastAttemptedUnavailableIdRef.current,
          )
        : (lastHandledCommandIdRef.current ??
          lastAttemptedUnavailableIdRef.current)

    const incoming =
      shouldProcessZoomCommand(highWaterId, command) &&
      (deferredCommandRef.current === null ||
        command.id > deferredCommandRef.current.id)
        ? command
        : null

    if (incoming) {
      const native = nativeControllerRef.current
      if (native) {
        const status = native.getStatus()
        if (status === "ready") {
          deferredCommandRef.current = null
          executeNativeZoomAction(native, incoming.action)
          lastHandledCommandIdRef.current = incoming.id
          setCommandStatus("applied")
          return
        }
        if (status === "loading") {
          deferredCommandRef.current = incoming
          setCommandStatus("deferred")
          return
        }
        deferredCommandRef.current = null
        lastAttemptedUnavailableIdRef.current = incoming.id
        setCommandStatus("unavailable")
        return
      }

      if (nativeClaimedRef.current) {
        deferredCommandRef.current = incoming
        setCommandStatus("deferred")
        return
      }

      deferredCommandRef.current = null
      const next = applyGenericZoomCommand(
        rawGenericScaleRef.current,
        incoming.action,
      )
      rawGenericScaleRef.current = next
      setGenericScale(next)
      lastHandledCommandIdRef.current = incoming.id
      setCommandStatus("applied")
      return
    }

    const deferred = deferredCommandRef.current
    if (!deferred) return

    const native = nativeControllerRef.current
    if (!native) {
      if (!nativeClaimedRef.current) {
        deferredCommandRef.current = null
        lastAttemptedUnavailableIdRef.current = deferred.id
        setCommandStatus("unavailable")
      }
      return
    }

    const status = native.getStatus()
    if (status === "ready") {
      deferredCommandRef.current = null
      executeNativeZoomAction(native, deferred.action)
      lastHandledCommandIdRef.current = deferred.id
      setCommandStatus("applied")
    } else if (status === "unavailable") {
      deferredCommandRef.current = null
      lastAttemptedUnavailableIdRef.current = deferred.id
      setCommandStatus("unavailable")
    }
  }, [command, nativeController, nativeStatus, nativeClaimCount])

  // Local non-passive wheel/touch/pointer listeners strictly when enabled.
  useEffect(() => {
    const host = hostRef.current
    if (!host || !enabled) {
      clearGestureState()
      return
    }
    let wheelFrame: number | null = null
    let frameDelta = 0
    let wheelPoint = { clientX: 0, clientY: 0 }

    const scheduleWheelIdleReset = () => {
      if (wheelIdleTimerRef.current !== null) {
        window.clearTimeout(wheelIdleTimerRef.current)
      }
      wheelIdleTimerRef.current = window.setTimeout(() => {
        wheelAccumRef.current = 0
        wheelIdleTimerRef.current = null
      }, WHEEL_ACCUM_IDLE_MS)
    }

    const applyContinuousPinchScale = (targetScale: number) => {
      const native = nativeControllerRef.current
      if (native) {
        if (native.getStatus() === "ready") {
          native.setScale(targetScale)
        }
        return
      }
      if (nativeClaimedRef.current) {
        return
      }
      const clampedRaw = clampRawGenericZoom(targetScale)
      rawGenericScaleRef.current = clampedRaw
      setGenericScale(clampGenericZoom(clampedRaw))
    }

    const getGestureStartScale = (): number => {
      const native = nativeControllerRef.current
      if (native) {
        return native.getScale()
      }
      return rawGenericScaleRef.current
    }

    const handleWheel = (event: WheelEvent) => {
      if (!enabledRef.current) return
      if (!shouldInterceptCtrlWheel(event)) return

      event.preventDefault()
      event.stopPropagation()

      const px = wheelDeltaToPixels(event.deltaY, event.deltaMode)
      const native = nativeControllerRef.current
      if (native) {
        if (native.getStatus() !== "ready") {
          return
        }
        if (native.wheelZoom) {
          frameDelta += px
          wheelPoint = { clientX: event.clientX, clientY: event.clientY }
          if (wheelFrame === null) {
            wheelFrame = window.requestAnimationFrame(() => {
              wheelFrame = null
              const delta = frameDelta
              frameDelta = 0
              if (delta && nativeControllerRef.current === native && native.getStatus() === "ready") {
                native.wheelZoom?.(delta, wheelPoint)
              }
            })
          }
          return
        }
        if (Math.abs(px) >= 50) {
          wheelAccumRef.current = 0
          const steps = Math.min(3, Math.max(1, Math.round(Math.abs(px) / 120)))
          for (let i = 0; i < steps; i += 1) {
            if (px < 0) native.zoomIn()
            else native.zoomOut()
          }
        } else {
          wheelAccumRef.current += px
          scheduleWheelIdleReset()
          while (Math.abs(wheelAccumRef.current) >= NATIVE_WHEEL_ACCUM_THRESHOLD) {
            if (wheelAccumRef.current < 0) {
              native.zoomIn()
              wheelAccumRef.current += NATIVE_WHEEL_ACCUM_THRESHOLD
            } else {
              native.zoomOut()
              wheelAccumRef.current -= NATIVE_WHEEL_ACCUM_THRESHOLD
            }
          }
        }
        return
      }

      if (nativeClaimedRef.current) {
        return
      }

      const nextRaw = clampRawGenericZoom(rawGenericScaleRef.current - px * 0.001)
      rawGenericScaleRef.current = nextRaw
      setGenericScale(clampGenericZoom(nextRaw))
    }

    // A chat is a fixed-height scroller. Scaling the tab also scales its
    // composer, leaving unused space below it. Plots retain their own pinch.
    const insideTouchChat = (target: EventTarget | null) =>
      target instanceof Element && !!target.closest('[data-fusion]:not([data-fusion=desktop]) .sn-journal-thread-only,[data-fusion]:not([data-fusion=desktop]) [data-document-pinch],[data-fusion=phone] :is(.sn-source-reader,.sn-ppt-view,.sn-typst-pdf-preview,.sn-book-paper-stage,.sn-forge-paper-sheet)')

    const handleTouchStart = (event: TouchEvent) => {
      if (!enabledRef.current) return
      touchEventSeenInCycleRef.current = true
      pointerGestureRef.current = null

      if(insideTouchChat(event.target) || event.target instanceof Element && event.target.closest(".sn-reader-canvas-stage,.wide-viewer,.fusion-chart,.sn-v4-mermaid-lightbox")){
        touchGestureRef.current=null
        if(event.touches.length===2 && event.cancelable)event.preventDefault()
        return
      }
      const pair = getSameHostTwoTouchPair(event.touches, host)
      if (pair) {
        const [tA, tB] = pair
        touchGestureRef.current = {
          idA: tA.identifier,
          idB: tB.identifier,
          startDist: computeTouchDistance(tA, tB),
          startScale: getGestureStartScale(),
          activated: false,
        }
        if (event.cancelable) {
          event.preventDefault()
        }
        event.stopPropagation()
      } else {
        touchGestureRef.current = null
      }
    }

    const handleTouchMove = (event: TouchEvent) => {
      if (!enabledRef.current) return
      const gesture = touchGestureRef.current
      if (!gesture) return

      const pair = getSameHostTwoTouchPair(event.touches, host)
      if (!pair) {
        touchGestureRef.current = null
        return
      }

      const [tA, tB] = pair
      const samePair =
        (tA.identifier === gesture.idA && tB.identifier === gesture.idB) ||
        (tA.identifier === gesture.idB && tB.identifier === gesture.idA)
      if (!samePair) {
        touchGestureRef.current = null
        return
      }

      if (event.cancelable) {
        event.preventDefault()
      }
      event.stopPropagation()

      const targetScale = evaluatePinchGestureMove(gesture, tA, tB)
      if (targetScale !== null) {
        applyContinuousPinchScale(targetScale)
      }
    }

    const handleTouchEndOrCancel = (event: TouchEvent) => {
      if (!getSameHostTwoTouchPair(event.touches, host)) {
        touchGestureRef.current = null
      }
      if (event.touches.length === 0) {
        touchEventSeenInCycleRef.current = false
      }
    }

    const handlePointerDown = (event: PointerEvent) => {
      if (!enabledRef.current || event.pointerType !== "touch") return
      if (!(event.target instanceof Node) || !host.contains(event.target)) return
      if(insideTouchChat(event.target) || event.target instanceof Element && event.target.closest(".sn-forge-mindmap-host,.sn-reader-canvas-stage,.wide-viewer,.fusion-chart,.sn-v4-mermaid-lightbox")) return
      pointerPointsRef.current.set(event.pointerId, {
        clientX: event.clientX,
        clientY: event.clientY,
      })

      if (touchEventSeenInCycleRef.current) return

      if (pointerPointsRef.current.size === 2) {
        const [[idA, pA], [idB, pB]] = Array.from(
          pointerPointsRef.current.entries(),
        )
        pointerGestureRef.current = {
          idA,
          idB,
          startDist: computeTouchDistance(pA, pB),
          startScale: getGestureStartScale(),
          activated: false,
        }
      } else {
        pointerGestureRef.current = null
      }
    }

    const handlePointerMove = (event: PointerEvent) => {
      if (!enabledRef.current || event.pointerType !== "touch") return
      if (!pointerPointsRef.current.has(event.pointerId)) return
      pointerPointsRef.current.set(event.pointerId, {
        clientX: event.clientX,
        clientY: event.clientY,
      })

      if (touchEventSeenInCycleRef.current) return
      const gesture = pointerGestureRef.current
      if (!gesture || pointerPointsRef.current.size !== 2) {
        if (pointerPointsRef.current.size !== 2) {
          pointerGestureRef.current = null
        }
        return
      }

      const pA = pointerPointsRef.current.get(gesture.idA)
      const pB = pointerPointsRef.current.get(gesture.idB)
      if (!pA || !pB) {
        pointerGestureRef.current = null
        return
      }

      const targetScale = evaluatePinchGestureMove(gesture, pA, pB)
      if (targetScale !== null) {
        applyContinuousPinchScale(targetScale)
      }
    }

    const handlePointerUpOrCancel = (event: PointerEvent) => {
      if (event.pointerType !== "touch") return
      if (!pointerPointsRef.current.has(event.pointerId)) return
      pointerPointsRef.current.delete(event.pointerId)
      if (pointerPointsRef.current.size < 2) {
        pointerGestureRef.current = null
      }
    }

    host.addEventListener("wheel", handleWheel, { passive: false })
    host.addEventListener("touchstart", handleTouchStart, { passive: false })
    host.addEventListener("touchmove", handleTouchMove, { passive: false })
    host.addEventListener("touchend", handleTouchEndOrCancel, { passive: true })
    host.addEventListener("touchcancel", handleTouchEndOrCancel, {
      passive: true,
    })
    host.addEventListener("pointerdown", handlePointerDown)
    host.addEventListener("pointermove", handlePointerMove)
    window.addEventListener("pointerup", handlePointerUpOrCancel)
    window.addEventListener("pointercancel", handlePointerUpOrCancel)

    return () => {
      if (wheelFrame !== null) window.cancelAnimationFrame(wheelFrame)
      host.removeEventListener("wheel", handleWheel)
      host.removeEventListener("touchstart", handleTouchStart)
      host.removeEventListener("touchmove", handleTouchMove)
      host.removeEventListener("touchend", handleTouchEndOrCancel)
      host.removeEventListener("touchcancel", handleTouchEndOrCancel)
      host.removeEventListener("pointerdown", handlePointerDown)
      host.removeEventListener("pointermove", handlePointerMove)
      window.removeEventListener("pointerup", handlePointerUpOrCancel)
      window.removeEventListener("pointercancel", handlePointerUpOrCancel)
      clearGestureState()
    }
  }, [enabled, clearGestureState])

  const isNativeMode = nativeController !== null || nativeClaimCount > 0
  const appliedGenericZoom = isNativeMode ? GENERIC_ZOOM_DEFAULT : genericScale
  const isGenericScaled = !messagesOnly && !isNativeMode && appliedGenericZoom !== 1

  // Read the old layout before changing the inherited scale. Keep the line
  // under the reading edge stationary, or follow the tail if already there.
  useIsomorphicLayoutEffect(() => {
    const host = hostRef.current
    if (!messagesOnly || !host) return
    const box = host.querySelector<HTMLElement>(".sn-journal-messages-wrap")
    const bottom = box && box.scrollHeight - box.clientHeight - box.scrollTop <= 64
    const rect = box?.getBoundingClientRect()
    const rail = rect && document.elementFromPoint(rect.left + rect.width / 2, rect.top + 24)?.closest(".sn-wide-tools")
    const edge = rail ? rail.getBoundingClientRect().bottom + 4 : (rect?.top ?? 0) + 24
    const anchor = rect && !bottom && document.elementsFromPoint(rect.left + rect.width / 2, edge)
      .find(el => box?.contains(el) && el.matches("tr,p,.sn-code-line,li,h1,h2,h3,pre"))
    const top = anchor && anchor.getBoundingClientRect().top
    host.style.setProperty("--sn-message-scale", String(appliedGenericZoom))
    if (!box) return
    if (bottom) box.scrollTop = box.scrollHeight
    else if (anchor && typeof top === "number") box.scrollTop += anchor.getBoundingClientRect().top - top
  }, [messagesOnly, appliedGenericZoom])
  const reportedZoom = isNativeMode
    ? nativeController
      ? nativeReportedZoom
      : "1"
    : String(appliedGenericZoom)

  const surfaceStyle = useMemo<CSSProperties | undefined>(() => {
    if (!isGenericScaled) return undefined
    return {
      zoom: String(appliedGenericZoom),
      "--sn-tab-zoom": String(appliedGenericZoom),
    } as CSSProperties
  }, [isGenericScaled, appliedGenericZoom])

  return (
    <div
      ref={hostRef}
      className="sn-tab-zoom-boundary"
      data-tab-zoom-id={tabId}
      data-tab-zoom-enabled={enabled ? "true" : "false"}
      data-tab-zoom-mode={isNativeMode ? "native" : "generic"}
      data-tab-zoom-generic={isNativeMode ? "false" : "true"}
      data-tab-zoom-scaled={isGenericScaled ? "true" : "false"}
      data-tab-zoom={reportedZoom}
      data-tab-zoom-command-status={commandStatus}
    >
      <div
        className="sn-tab-zoom-surface"
        data-tab-zoom-generic={isNativeMode ? "false" : "true"}
        data-tab-zoom-scaled={isGenericScaled ? "true" : "false"}
        style={surfaceStyle}
      >
        <TabZoomContext.Provider value={contextValue}>
          {children}
        </TabZoomContext.Provider>
      </div>
      {!messagesOnly && <div className="sn-wide-dock"/>}
    </div>
  )
}
