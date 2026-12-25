import { useCallback, useEffect, useRef, useState } from "react"

function touchDistance(touches: TouchList): number {
  const a = touches[0]
  const b = touches[1]
  if (!a || !b) return 0
  return Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY)
}

export interface PlotPinchBinding {
  ref: (node: HTMLElement | null) => void
  "data-plot-pinch"?: "true"
}

/**
 * Single fingers still pan native scroll containers. Keep two-finger zoom local
 * via native non-passive touch listeners so e.preventDefault() reliably prevents
 * browser page pinch-zoom on iOS Safari and Android Chrome.
 */
export function usePlotPinch(
  scale: number,
  change: (value: number) => void,
  enabled = true,
): PlotPinchBinding {
  const [host, setHost] = useState<HTMLElement | null>(null)
  const scaleRef = useRef(scale)
  scaleRef.current = scale
  const changeRef = useRef(change)
  changeRef.current = change
  const anchorRef = useRef(0)

  const ref = useCallback((node: HTMLElement | null) => {
    setHost(node)
  }, [])

  useEffect(() => {
    if (!host || !enabled) {
      anchorRef.current = 0
      return
    }

    const handleTouchStart = (e: TouchEvent) => {
      if (e.touches.length === 2) {
        const dist = touchDistance(e.touches)
        anchorRef.current = dist > 0 && scaleRef.current > 0 ? dist / scaleRef.current : 0
        if (e.cancelable) e.preventDefault()
      } else {
        anchorRef.current = 0
      }
    }

    const handleTouchMove = (e: TouchEvent) => {
      if (anchorRef.current > 0 && e.touches.length === 2) {
        if (e.cancelable) e.preventDefault()
        e.stopPropagation()
        const dist = touchDistance(e.touches)
        if (dist > 0) {
          changeRef.current(dist / anchorRef.current)
        }
      } else if (e.touches.length !== 2) {
        anchorRef.current = 0
      }
    }

    const handleTouchEndOrCancel = (e: TouchEvent) => {
      if (e.touches.length < 2) {
        anchorRef.current = 0
      }
    }

    host.addEventListener("touchstart", handleTouchStart, { passive: false })
    host.addEventListener("touchmove", handleTouchMove, { passive: false })
    host.addEventListener("touchend", handleTouchEndOrCancel, { passive: true })
    host.addEventListener("touchcancel", handleTouchEndOrCancel, { passive: true })

    return () => {
      anchorRef.current = 0
      host.removeEventListener("touchstart", handleTouchStart)
      host.removeEventListener("touchmove", handleTouchMove)
      host.removeEventListener("touchend", handleTouchEndOrCancel)
      host.removeEventListener("touchcancel", handleTouchEndOrCancel)
    }
  }, [host, enabled])

  return enabled ? { ref, "data-plot-pinch": "true" } : { ref }
}
