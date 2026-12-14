import { type CSSProperties, type RefObject, useLayoutEffect, useState } from "react"

/**
 * Measures the active element inside a segmented bar / tab strip so a
 * sliding pill indicator can smoothly glide to it using GPU-composited transforms.
 */
export function useSlidingIndicator(
  containerRef: RefObject<HTMLElement | null>,
  activeKey: string | number | null | undefined,
  selector = '[aria-selected="true"], [aria-pressed="true"], .is-active',
): { style: CSSProperties | undefined; visible: boolean } {
  const [geom, setGeom] = useState<{ x: number; w: number } | null>(null)

  useLayoutEffect(() => {
    const container = containerRef.current
    if (!container) return

    const measure = () => {
      const activeEl = container.querySelector<HTMLElement>(selector)
      if (!activeEl) {
        setGeom(null)
        return
      }
      const nextX = activeEl.offsetLeft
      const nextW = activeEl.offsetWidth
      if (nextW <= 0) {
        setGeom(null)
        return
      }
      setGeom((prev) =>
        prev && Math.abs(prev.x - nextX) < 0.5 && Math.abs(prev.w - nextW) < 0.5
          ? prev
          : { x: nextX, w: nextW },
      )
    }

    measure()
    if (typeof ResizeObserver === "undefined") return
    const ro = new ResizeObserver(measure)
    ro.observe(container)
    return () => ro.disconnect()
  }, [containerRef, activeKey, selector])

  if (!geom) {
    return { style: undefined, visible: false }
  }
  return {
    visible: true,
    style: {
      transform: `translateX(${geom.x}px)`,
      width: `${geom.w}px`,
    },
  }
}
