/**
 * Unified interaction & motion primitives for ExamNotebook.
 * Damped spring and rubber-band helpers adapted from UI Moments (MIT License, Copyright (c) 2026 guanmo-ai).
 * See THIRD_PARTY_NOTICES.md in this directory for full license notices.
 */

export const MOTION_EASE = {
  press: "cubic-bezier(0.2, 0.8, 0.2, 1)",
  return: "cubic-bezier(0.2, 0.9, 0.34, 1.16)",
  standard: "cubic-bezier(0.16, 1, 0.3, 1)",
  out: "cubic-bezier(0.22, 1, 0.36, 1)",
  spring: "cubic-bezier(0.25, 1.25, 0.45, 1)",
  exit: "cubic-bezier(0.4, 0, 1, 1)",
} as const

export const MOTION_DURATION = {
  press: 45,
  fast: 140,
  exit: 150,
  overlay: 180,
  panel: 200,
  base: 220,
  emphasis: 300,
} as const

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches
}

export function motionEnabled(): boolean {
  if (typeof document !== "undefined" && document.hidden) return false
  return !prefersReducedMotion()
}

export function clampValue(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value))
}

/**
 * Soft rubber-band resistance beyond [min, max].
 */
export function rubberBand(value: number, min: number, max: number, limit = 28): number {
  const edge = clampValue(value, min, max)
  const excess = (value - edge) * 0.35
  return edge + excess / (1 + Math.abs(excess) / limit)
}

/**
 * Safe Web Animations API wrapper that respects prefers-reduced-motion,
 * tolerates jsdom/test environments lacking Element.animate, and cancels
 * any previous animation tracked by the caller.
 */
export function safeAnimate(
  element: Element | null | undefined,
  keyframes: Keyframe[] | PropertyIndexedKeyframes,
  options: KeyframeAnimationOptions,
  previous?: Animation | null,
): Animation | null {
  try {
    previous?.cancel()
  } catch {
    // ignore cancelled animation errors
  }
  if (!element || !motionEnabled()) return null
  const fn = (element as HTMLElement).animate
  if (typeof fn !== "function") return null
  try {
    return fn.call(element, keyframes, options)
  } catch {
    return null
  }
}

/**
 * Restrained horizontal nudge for boundary hits, duplicate chips, or wrong quiz picks.
 */
export function nudgeHorizontal(
  element: Element | null | undefined,
  amplitudePx = 4,
  previous?: Animation | null,
): Animation | null {
  const a = amplitudePx
  return safeAnimate(
    element,
    [
      { translate: "0 0" },
      { translate: `${-a}px 0` },
      { translate: `${a * 0.85}px 0` },
      { translate: `${-a * 0.5}px 0` },
      { translate: "0 0" },
    ],
    { duration: 260, easing: "ease-out" },
    previous,
  )
}

export interface SpringController {
  readonly value: number[]
  set: (next: number[]) => void
  to: (target: number[], velocity?: number[]) => void
  stop: () => void
}

/**
 * Frame-rate independent damped spring (adapted from UI Moments interaction.mjs, MIT).
 * Keeps visual continuity when interrupted.
 */
export function springValue(
  initial: number[],
  paint: (values: number[]) => void,
  isEnabled: () => boolean = motionEnabled,
): SpringController {
  let value = [...initial]
  let frame = 0

  function stop() {
    if (frame && typeof window !== "undefined") {
      window.cancelAnimationFrame(frame)
    }
    frame = 0
  }

  function set(next: number[]) {
    stop()
    value = [...next]
    paint(value)
  }

  function to(target: number[], velocity: number[] = []) {
    stop()
    if (!isEnabled() || typeof window === "undefined") {
      set(target)
      return
    }
    const from = [...value]
    const start = performance.now()
    function tick(now: number) {
      const time = Math.max(0, now - start) / 1000
      if (!isEnabled() || time >= 0.45) {
        set(target)
        return
      }
      const decay = Math.exp(-15 * time)
      const cos = Math.cos(13 * time)
      const sin = Math.sin(13 * time)
      value = target.map((end, index) => {
        const distance = (from[index] ?? end) - end
        const speed = clampValue(velocity[index] ?? 0, -1100, 1100)
        return end + decay * (distance * cos + ((speed + 15 * distance) / 13) * sin)
      })
      paint(value)
      frame = window.requestAnimationFrame(tick)
    }
    frame = window.requestAnimationFrame(tick)
  }

  return {
    get value() {
      return value
    },
    set,
    to,
    stop,
  }
}
