import { Minus, Plus, RotateCcw } from "lucide-react"
import { useEffect, useRef, type MouseEvent, type PointerEvent } from "react"
import { nudgeHorizontal, safeAnimate } from "../motion"

export interface NumberStepperProps {
  value: number
  onChange: (next: number) => void
  min?: number
  max?: number
  step?: number
  unit?: string
  defaultValue?: number
  allowResetZero?: boolean
  compact?: boolean
  disabled?: boolean
  ariaLabel?: string
  inputTestId?: string
  repeatOnHold?: boolean
}

function clampAndRound(val: number, min: number, max: number, step: number): number {
  const clamped = Math.max(min, Math.min(max, val))
  if (step >= 1) return Math.round(clamped)
  const precision = Math.max(1, Math.round(1 / step))
  return Math.round(clamped * precision) / precision
}

/**
 * Tactile horizontal stepper enhanced with UI Moments `odometer-stepper`
 * progressive hold acceleration, directional micro-roll, and boundary nudge (MIT License).
 */
export function NumberStepper({
  value,
  onChange,
  min = 0,
  max = 999,
  step = 1,
  unit,
  defaultValue,
  allowResetZero = false,
  compact = false,
  disabled = false,
  ariaLabel,
  inputTestId,
  repeatOnHold = true,
}: NumberStepperProps) {
  const canDec = !disabled && value > min
  const canInc = !disabled && value < max
  const showZeroBtn = !disabled && allowResetZero && min <= 0 && value !== 0
  const showDefaultBtn =
    !disabled &&
    typeof defaultValue === "number" &&
    value !== defaultValue &&
    !(showZeroBtn && defaultValue === 0)

  const latest = useRef({ value, disabled, min, max, step, onChange })
  latest.current = { value, disabled, min, max, step, onChange }
  const timer = useRef<number | undefined>(undefined)
  const repeated = useRef(false)
  const valWrapRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const rollAnimRef = useRef<Animation | null>(null)
  const nudgeAnimRef = useRef<Animation | null>(null)

  useEffect(() => {
    const stop = () => window.clearTimeout(timer.current)
    window.addEventListener("blur", stop)
    return () => {
      stop()
      window.removeEventListener("blur", stop)
    }
  }, [])

  const stopRepeating = () => window.clearTimeout(timer.current)

  const triggerRoll = (rising: boolean) => {
    rollAnimRef.current = safeAnimate(
      inputRef.current,
      [
        { transform: `translateY(${rising ? 5 : -5}px)`, opacity: 0.45 },
        { transform: "translateY(0px)", opacity: 1 },
      ],
      { duration: 200, easing: "cubic-bezier(0.25, 1.25, 0.45, 1)" },
      rollAnimRef.current,
    )
  }

  const handleStep = (delta: number) => {
    const { value: cur, disabled: dis, min: lo, max: hi, step: st, onChange: cb } = latest.current
    if (dis) return false
    const next = clampAndRound(cur + delta, lo, hi, st)
    if (next === cur) {
      nudgeAnimRef.current = nudgeHorizontal(valWrapRef.current, delta > 0 ? 3 : -3, nudgeAnimRef.current)
      return false
    }
    latest.current.value = next
    cb(next)
    triggerRoll(delta > 0)
    return next > lo && next < hi
  }

  const buttonHandlers = (delta: number) => {
    const onClick = (event: MouseEvent<HTMLButtonElement>) => {
      if (event.detail === 0 || !repeated.current) handleStep(delta)
    }
    if (!repeatOnHold) return { onClick }
    return {
      onClick,
      onPointerDown(event: PointerEvent<HTMLButtonElement>) {
        if (!event.isPrimary || event.button !== 0) return
        stopRepeating()
        repeated.current = false
        event.currentTarget.setPointerCapture?.(event.pointerId)
        let interval = 140
        const tick = () => {
          repeated.current = true
          if (handleStep(delta)) {
            interval = Math.max(45, Math.round(interval * 0.86))
            timer.current = window.setTimeout(tick, interval)
          }
        }
        timer.current = window.setTimeout(tick, 380)
      },
      onPointerUp: stopRepeating,
      onPointerCancel: stopRepeating,
      onLostPointerCapture: stopRepeating,
      onBlur: stopRepeating,
      style: { touchAction: "manipulation" as const },
    }
  }

  return (
    <div
      className={`sn-number-stepper${compact ? " is-compact" : ""}`}
      role="group"
      aria-label={ariaLabel}
    >
      <button
        type="button"
        className="sn-stepper-btn"
        disabled={!canDec}
        aria-label={ariaLabel ? `减少${ariaLabel}` : "减少"}
        {...buttonHandlers(-step)}
      >
        <Minus size={compact ? 12 : 14} />
      </button>

      <div ref={valWrapRef} className="sn-stepper-val-wrap">
        <input
          ref={inputRef}
          type="number"
          className="sn-stepper-input"
          min={min}
          max={max}
          step={step}
          disabled={disabled}
          value={value}
          aria-label={ariaLabel}
          aria-valuetext={unit ? `${value} ${unit}` : undefined}
          data-testid={inputTestId}
          onChange={(e) => {
            const raw = e.target.value
            if (raw === "") {
              onChange(min)
              return
            }
            const parsed = Number(raw)
            if (Number.isFinite(parsed)) {
              onChange(clampAndRound(parsed, min, max, step))
            }
          }}
        />
        {unit && <span className="sn-stepper-unit" aria-hidden="true">{unit}</span>}
      </div>

      <button
        type="button"
        className="sn-stepper-btn"
        disabled={!canInc}
        aria-label={ariaLabel ? `增加${ariaLabel}` : "增加"}
        {...buttonHandlers(step)}
      >
        <Plus size={compact ? 12 : 14} />
      </button>

      {showZeroBtn && (
        <button
          type="button"
          className="sn-stepper-quick"
          title="一键归零"
          onClick={() => {
            onChange(0)
            triggerRoll(false)
          }}
        >
          归零
        </button>
      )}
      {showDefaultBtn && (
        <button
          type="button"
          className="sn-stepper-quick"
          title={`恢复默认（${defaultValue}）`}
          onClick={() => {
            onChange(defaultValue)
            triggerRoll(defaultValue > value)
          }}
        >
          <RotateCcw size={11} />
          默认
        </button>
      )}
    </div>
  )
}
