import { type KeyboardEvent, type ReactNode, useEffect, useRef, useState } from "react"
import { motionEnabled, safeAnimate, springValue } from "./motion"

/**
 * Press-and-hold destructive confirmation button adapted from UI Moments `hold-confirm`
 * (https://github.com/guanmo-ai/ui-moments, MIT License).
 */
export interface HoldConfirmButtonProps {
  label: string
  holdingLabel?: string
  doneLabel?: string
  hintText?: string
  icon?: ReactNode
  durationMs?: number
  disabled?: boolean
  className?: string
  title?: string
  ariaLabel?: string
  testId?: string
  onConfirm: () => void | Promise<void>
}

export function HoldConfirmButton({
  label,
  holdingLabel,
  doneLabel = "已确认",
  hintText = "长按按钮以确认操作",
  icon,
  durationMs = 900,
  disabled = false,
  className,
  title,
  ariaLabel,
  testId,
  onConfirm,
}: HoldConfirmButtonProps) {
  const [holding, setHolding] = useState(false)
  const [done, setDone] = useState(false)
  const [showHint, setShowHint] = useState(false)

  const fillRef = useRef<HTMLSpanElement>(null)
  const labelRef = useRef<HTMLSpanElement>(null)
  const progressAnimRef = useRef<Animation | null>(null)
  const trembleAnimRef = useRef<Animation | null>(null)
  const holdTimerRef = useRef<number | undefined>(undefined)
  const hintTimerRef = useRef<number | undefined>(undefined)
  const resetTimerRef = useRef<number | undefined>(undefined)
  const startedAtRef = useRef(0)
  const holdingRef = useRef(false)
  const springRef = useRef<ReturnType<typeof springValue> | null>(null)

  const getSpring = () => {
    if (!springRef.current) {
      springRef.current = springValue([0], ([val]) => {
        if (fillRef.current) {
          fillRef.current.style.scale = `${Math.max(0, Math.min(1, val))} 1`
        }
      })
    }
    return springRef.current
  }

  const cleanupAnimations = () => {
    progressAnimRef.current?.cancel()
    progressAnimRef.current = null
    trembleAnimRef.current?.cancel()
    trembleAnimRef.current = null
    if (holdTimerRef.current !== undefined) {
      window.clearTimeout(holdTimerRef.current)
      holdTimerRef.current = undefined
    }
  }

  const cancelHold = (showShortTapHint = false) => {
    if (!holdingRef.current) return
    holdingRef.current = false
    setHolding(false)
    let currentScale = 0
    if (fillRef.current && typeof window !== "undefined") {
      const parsed = parseFloat(window.getComputedStyle(fillRef.current).scale)
      if (Number.isFinite(parsed)) currentScale = parsed
    }
    cleanupAnimations()
    const spring = getSpring()
    spring.set([currentScale])
    spring.to([0])
    if (showShortTapHint && performance.now() - startedAtRef.current < 260) {
      setShowHint(true)
      if (hintTimerRef.current !== undefined) window.clearTimeout(hintTimerRef.current)
      hintTimerRef.current = window.setTimeout(() => setShowHint(false), 1600)
    }
  }

  useEffect(() => {
    const onBlur = () => cancelHold(false)
    const onVis = () => {
      if (document.hidden) cancelHold(false)
    }
    window.addEventListener("blur", onBlur)
    document.addEventListener("visibilitychange", onVis)
    return () => {
      window.removeEventListener("blur", onBlur)
      document.removeEventListener("visibilitychange", onVis)
      cleanupAnimations()
      springRef.current?.stop()
      if (hintTimerRef.current !== undefined) window.clearTimeout(hintTimerRef.current)
      if (resetTimerRef.current !== undefined) window.clearTimeout(resetTimerRef.current)
    }
  }, [])

  const startHold = () => {
    if (disabled || done || holdingRef.current) return
    holdingRef.current = true
    startedAtRef.current = performance.now()
    setHolding(true)
    setShowHint(false)
    const spring = getSpring()
    spring.stop()

    if (motionEnabled()) {
      progressAnimRef.current = safeAnimate(
        fillRef.current,
        [{ scale: fillRef.current?.style.scale || "0 1" }, { scale: "1 1" }],
        { duration: durationMs, easing: "cubic-bezier(0.45, 0, 0.6, 1)", fill: "forwards" },
        progressAnimRef.current,
      )
      trembleAnimRef.current = safeAnimate(
        labelRef.current,
        [{ translate: "0 0" }, { translate: "-0.6px 0" }, { translate: "0.6px 0" }, { translate: "0 0" }],
        { duration: 110, iterations: Infinity, delay: durationMs * 0.55 },
        trembleAnimRef.current,
      )
    } else {
      spring.set([1])
    }

    holdTimerRef.current = window.setTimeout(() => {
      if (!holdingRef.current) return
      holdingRef.current = false
      cleanupAnimations()
      getSpring().set([1])
      setHolding(false)
      setDone(true)
      void Promise.resolve(onConfirm()).finally(() => {
        if (resetTimerRef.current !== undefined) window.clearTimeout(resetTimerRef.current)
        resetTimerRef.current = window.setTimeout(() => {
          setDone(false)
          getSpring().to([0])
        }, 1200)
      })
    }, durationMs)
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key !== " " && event.key !== "Enter") return
    event.preventDefault()
    if (!event.repeat) startHold()
  }

  const handleKeyUp = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === " " || event.key === "Enter") {
      cancelHold(true)
    }
  }

  return (
    <span className="sn-hold-confirm-wrap">
      <button
        type="button"
        className={`sn-hold-confirm-btn${className ? ` ${className}` : ""}`}
        data-holding={holding ? "true" : undefined}
        data-done={done ? "true" : undefined}
        data-testid={testId}
        disabled={disabled}
        title={title ?? hintText}
        aria-label={ariaLabel ?? `${label}（${hintText}）`}
        onPointerDown={(event) => {
          if (event.button !== 0 || !event.isPrimary) return
          event.currentTarget.setPointerCapture?.(event.pointerId)
          startHold()
        }}
        onPointerUp={() => cancelHold(true)}
        onPointerCancel={() => cancelHold(false)}
        onLostPointerCapture={() => cancelHold(false)}
        onKeyDown={handleKeyDown}
        onKeyUp={handleKeyUp}
        onBlur={() => cancelHold(false)}
        onContextMenu={(event) => event.preventDefault()}
      >
        <span ref={fillRef} className="sn-hold-confirm-fill" aria-hidden="true" />
        <span ref={labelRef} className="sn-hold-confirm-label">
          {icon}
          <span>{done ? doneLabel : holding ? (holdingLabel ?? "继续按住…") : label}</span>
        </span>
      </button>
      {showHint && (
        <span className="sn-hold-confirm-hint" role="status" aria-live="polite">
          {hintText}
        </span>
      )}
    </span>
  )
}
