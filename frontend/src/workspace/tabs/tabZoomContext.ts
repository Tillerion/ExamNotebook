import { createContext, useContext, useEffect, useLayoutEffect, useRef } from "react"

export type TabNativeZoomKind = "pdf" | "image" | "content"
export type TabNativeZoomStatus = "ready" | "loading" | "unavailable"
export type ZoomPoint = { clientX: number; clientY: number }

export interface TabNativeZoomController {
  kind: TabNativeZoomKind
  zoomIn: () => void
  zoomOut: () => void
  reset: () => void
  getScale: () => number
  setScale: (targetScale: number) => void
  wheelZoom?: (deltaPx: number, point: ZoomPoint) => void
  getStatus: () => TabNativeZoomStatus
  getReportedZoom?: () => string
}

export interface TabZoomContextValue {
  registerNativeController: (controller: TabNativeZoomController) => () => void
  claimNativeMode: () => () => void
  notifyNativeStateChanged: (
    reportedZoom: string,
    status: TabNativeZoomStatus,
  ) => void
}

export const TabZoomContext = createContext<TabZoomContextValue | null>(null)

export const useIsomorphicLayoutEffect =
  typeof window !== "undefined" ? useLayoutEffect : useEffect

/**
 * Registers a native reader zoom controller (PDF/Office/Image) with the enclosing TabZoomBoundary.
 * Safe no-op when rendered standalone outside a TabZoomBoundary.
 */
export function useRegisterTabNativeZoom(
  controller: TabNativeZoomController,
  reportedZoom: string,
  status: TabNativeZoomStatus,
  enabled = true,
): void {
  const ctx = useContext(TabZoomContext)
  const controllerRef = useRef(controller)
  controllerRef.current = controller

  useIsomorphicLayoutEffect(() => {
    if (!ctx || !enabled) return
    const stableAdapter: TabNativeZoomController = {
      get kind() {
        return controllerRef.current.kind
      },
      zoomIn: () => controllerRef.current.zoomIn(),
      zoomOut: () => controllerRef.current.zoomOut(),
      reset: () => controllerRef.current.reset(),
      getScale: () => controllerRef.current.getScale(),
      setScale: (targetScale: number) => controllerRef.current.setScale(targetScale),
      get wheelZoom() { return controllerRef.current.wheelZoom },
      getStatus: () => controllerRef.current.getStatus(),
      getReportedZoom: () =>
        controllerRef.current.getReportedZoom
          ? controllerRef.current.getReportedZoom()
          : String(controllerRef.current.getScale()),
    }
    return ctx.registerNativeController(stableAdapter)
  }, [ctx, enabled])

  useIsomorphicLayoutEffect(() => {
    if (!ctx || !enabled) return
    ctx.notifyNativeStateChanged(reportedZoom, status)
  }, [ctx, enabled, reportedZoom, status])
}

/**
 * Claims native zoom ownership before child lazy viewers finish mounting (e.g. during Suspense),
 * preventing any transient CSS zoom on native canvases.
 */
export function useClaimTabNativeZoom(claimed: boolean): void {
  const ctx = useContext(TabZoomContext)

  useIsomorphicLayoutEffect(() => {
    if (!ctx || !claimed) return
    return ctx.claimNativeMode()
  }, [ctx, claimed])
}
