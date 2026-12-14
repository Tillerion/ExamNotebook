import { useEffect, useState } from "react"

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches
}

/**
 * Keeps an overlay mounted briefly while exiting so CSS close transitions play,
 * and uses double-rAF (rAF -> rAF) on enter so the browser always paints the initial
 * `data-state="closed"` frame before transitioning to `data-state="open"`.
 * Rapid open -> close -> open cancels pending frames/timers cleanly.
 */
export function usePresence(
  open: boolean,
  exitMs = 180,
): { mounted: boolean; state: "open" | "closed" } {
  const [mounted, setMounted] = useState(open)
  const [state, setState] = useState<"open" | "closed">(() =>
    open && prefersReducedMotion() ? "open" : "closed",
  )

  useEffect(() => {
    if (open) {
      setMounted(true)
      if (prefersReducedMotion()) {
        setState("open")
        return
      }
      let raf2 = 0
      const raf1 = window.requestAnimationFrame(() => {
        raf2 = window.requestAnimationFrame(() => {
          setState("open")
        })
      })
      return () => {
        window.cancelAnimationFrame(raf1)
        if (raf2) window.cancelAnimationFrame(raf2)
      }
    }

    setState("closed")
    const delay = prefersReducedMotion() ? 0 : exitMs
    if (delay <= 0) {
      setMounted(false)
      return
    }
    const timer = window.setTimeout(() => {
      setMounted(false)
    }, delay)
    return () => window.clearTimeout(timer)
  }, [exitMs, open])

  return { mounted, state }
}
