import { useCallback, useMemo, useRef, useState, type CSSProperties } from "react"
import {
  useRegisterTabNativeZoom,
  type TabNativeZoomController,
} from "../tabs/tabZoomContext"
import { wheelZoomFactor } from "../tabs/tabZoomModel"

export const FORGE_ZOOM_MIN = 0.6
export const FORGE_ZOOM_MAX = 2.2
export const FORGE_ZOOM_STEP = 0.1

export function clampForgeZoom(scale: number): number {
  if (!Number.isFinite(scale)) return 1
  const rounded = Math.round(scale * 100) / 100
  return Math.min(FORGE_ZOOM_MAX, Math.max(FORGE_ZOOM_MIN, rounded))
}

export interface ForgeContentZoomDelegate {
  isActive: () => boolean
  zoomIn: () => void
  zoomOut: () => void
  reset: () => void
  getScale: () => number
  setScale?: (targetScale: number) => void
}

export interface UseForgeContentZoomResult {
  scale: number
  isZoomed: boolean
  zoomIn: () => void
  zoomOut: () => void
  reset: () => void
  setScale: (targetScale: number) => void
  contentZoomStyle: CSSProperties | undefined
}

/**
 * Registers content-only zoom with the enclosing TabZoomBoundary so Ctrl+Wheel,
 * pinch gestures, and tab zoom commands scale ONLY the Forge content body
 * (exam sheet, PDF pages, quiz cards, flashcard stage, report, or mindmap canvas)
 * without blowing up headers, paper tabs, or toolbars.
 */
export function useForgeContentZoom(
  delegate?: ForgeContentZoomDelegate,
  { enabled = true, continuousWheel = false }: { enabled?: boolean; continuousWheel?: boolean } = {},
): UseForgeContentZoomResult {
  const [scale, setScaleState] = useState(1)
  const scaleRef = useRef(1)
  const delegateRef = useRef(delegate)
  delegateRef.current = delegate

  const applyLocalScale = useCallback((nextRaw: number) => {
    const next = clampForgeZoom(nextRaw)
    scaleRef.current = next
    setScaleState(next)
  }, [])

  const zoomIn = useCallback(() => {
    const d = delegateRef.current
    if (d && d.isActive()) {
      d.zoomIn()
      scaleRef.current = clampForgeZoom(d.getScale())
      setScaleState(scaleRef.current)
      return
    }
    applyLocalScale(scaleRef.current + FORGE_ZOOM_STEP)
  }, [applyLocalScale])

  const zoomOut = useCallback(() => {
    const d = delegateRef.current
    if (d && d.isActive()) {
      d.zoomOut()
      scaleRef.current = clampForgeZoom(d.getScale())
      setScaleState(scaleRef.current)
      return
    }
    applyLocalScale(scaleRef.current - FORGE_ZOOM_STEP)
  }, [applyLocalScale])

  const reset = useCallback(() => {
    const d = delegateRef.current
    if (d && d.isActive()) {
      d.reset()
      scaleRef.current = clampForgeZoom(d.getScale())
      setScaleState(scaleRef.current)
      return
    }
    applyLocalScale(1)
  }, [applyLocalScale])

  const setScale = useCallback(
    (targetScale: number) => {
      const clamped = clampForgeZoom(targetScale)
      const d = delegateRef.current
      if (d && d.isActive()) {
        if (d.setScale) {
          d.setScale(clamped)
        } else if (clamped > d.getScale() + 0.04) {
          d.zoomIn()
        } else if (clamped < d.getScale() - 0.04) {
          d.zoomOut()
        }
        scaleRef.current = clampForgeZoom(d.getScale())
        setScaleState(scaleRef.current)
        return
      }
      applyLocalScale(clamped)
    },
    [applyLocalScale],
  )

  const controller = useMemo<TabNativeZoomController>(
    () => ({
      kind: "content",
      zoomIn,
      zoomOut,
      reset,
      getScale: () => {
        const d = delegateRef.current
        if (d && d.isActive()) {
          return clampForgeZoom(d.getScale())
        }
        return scaleRef.current
      },
      setScale,
      wheelZoom: continuousWheel ? (deltaPx) => {
        const target = scaleRef.current * wheelZoomFactor(deltaPx)
        const bounded = Math.min(FORGE_ZOOM_MAX, Math.max(FORGE_ZOOM_MIN, target))
        scaleRef.current = bounded
        setScaleState(Math.round(bounded * 10000) / 10000)
      } : undefined,
      getStatus: () => "ready",
      getReportedZoom: () => {
        const d = delegateRef.current
        const val = d && d.isActive() ? clampForgeZoom(d.getScale()) : scaleRef.current
        return String(val)
      },
    }),
    [continuousWheel, zoomIn, zoomOut, reset, setScale],
  )

  useRegisterTabNativeZoom(controller, String(scale), "ready", enabled)

  const contentZoomStyle = useMemo<CSSProperties | undefined>(() => {
    if (scale === 1) return undefined
    return { zoom: String(scale) } as CSSProperties
  }, [scale])

  return {
    scale,
    isZoomed: scale !== 1,
    zoomIn,
    zoomOut,
    reset,
    setScale,
    contentZoomStyle,
  }
}
