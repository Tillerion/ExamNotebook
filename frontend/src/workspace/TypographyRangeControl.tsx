import {
  type ChangeEvent,
  type CSSProperties,
  type FocusEvent,
  type KeyboardEvent,
  type MouseEvent,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react"

const STRICT_NUMBER_RE = /^[+-]?(?:\d+\.?\d*|\.\d+)$/

export interface TypographyRangeControlProps {
  label: string
  value: number
  defaultValue?: number
  min: number
  max: number
  sliderStep: number
  keyboardStep: number
  largeStep: number
  decimals: number
  unit: string
  hint?: string
  variant?: "panel" | "inline"
  rangeAriaLabel?: string
  inputAriaLabel?: string
  testIdPrefix?: string
  onChange: (nextValue: number) => void
}

function parseStrictFiniteNumber(raw: string): number | null {
  const trimmed = raw.trim()
  if (!trimmed || !STRICT_NUMBER_RE.test(trimmed)) return null
  const parsed = Number(trimmed)
  return Number.isFinite(parsed) ? parsed : null
}

/**
 * Accessible range + editable numeric input control for typography settings.
 * - Typing supports empty and intermediate decimal inputs (e.g. "", "1.", "2") without premature clamping.
 * - Enter / blur commits and clamps to [min, max]; Escape reverts to the value before editing.
 * - Clicking or tabbing into the numeric input selects all text; while fully selected, ArrowLeft/ArrowRight
 *   micro-adjust continuously (with Shift for large steps), while collapsed/partial caret preserves normal text editing.
 * - ArrowUp/ArrowDown and range slider Arrow keys always micro-adjust deterministically.
 */
export function TypographyRangeControl({
  label,
  value,
  defaultValue,
  min,
  max,
  sliderStep,
  keyboardStep,
  largeStep,
  decimals,
  unit,
  hint = "可输入数值，←/→ 微调",
  variant = "panel",
  rangeAriaLabel,
  inputAriaLabel,
  testIdPrefix,
  onChange,
}: TypographyRangeControlProps) {
  const rangeId = useId()
  const numberInputRef = useRef<HTMLInputElement>(null)
  const latestValueRef = useRef<number>(value)
  const initialValueRef = useRef<number>(value)
  const isDirtyRef = useRef(false)
  const justFocusedByMouseRef = useRef(false)
  const pendingSelectAllRef = useRef(false)

  const normalize = (raw: number): number => {
    if (!Number.isFinite(raw)) return latestValueRef.current
    const clamped = Math.min(max, Math.max(min, raw))
    return Number(clamped.toFixed(decimals))
  }

  const format = (num: number): string => normalize(num).toFixed(decimals)
  const formatBound = (num: number): string => {
    if (decimals === 0) return String(Math.round(num))
    if (decimals >= 2) {
      const fixed = num.toFixed(decimals)
      return fixed.endsWith("0") ? num.toFixed(1) : fixed
    }
    return Number.isInteger(num) ? String(num) : num.toFixed(decimals)
  }

  const [draft, setDraft] = useState<string>(() => format(value))

  useEffect(() => {
    latestValueRef.current = value
    const input = numberInputRef.current
    if (!input || document.activeElement !== input) {
      setDraft(format(value))
      initialValueRef.current = value
      isDirtyRef.current = false
    }
  }, [value, decimals, min, max])

  useLayoutEffect(() => {
    if (!pendingSelectAllRef.current) return
    pendingSelectAllRef.current = false
    const input = numberInputRef.current
    if (input && document.activeElement === input) {
      input.select()
    }
  }, [draft])

  const applyCommitted = (nextValue: number, selectInput: boolean) => {
    const prevValue = latestValueRef.current
    const normalized = normalize(nextValue)
    const formatted = format(normalized)
    latestValueRef.current = normalized
    initialValueRef.current = normalized
    isDirtyRef.current = false
    if (selectInput) {
      if (formatted === draft) {
        numberInputRef.current?.select()
      } else {
        pendingSelectAllRef.current = true
      }
    }
    setDraft(formatted)
    if (normalized !== prevValue) {
      onChange(normalized)
    }
  }

  const stepFromCurrent = (delta: number, selectInput: boolean) => {
    const input = numberInputRef.current
    let base = latestValueRef.current
    if (input && document.activeElement === input && isDirtyRef.current) {
      const parsed = parseStrictFiniteNumber(draft)
      if (parsed !== null) {
        base = normalize(parsed)
      }
    }
    applyCommitted(base + delta, selectInput)
  }

  const commitDraft = (selectInput: boolean) => {
    const parsed = parseStrictFiniteNumber(draft)
    if (parsed === null) {
      applyCommitted(latestValueRef.current, selectInput)
      return
    }
    applyCommitted(parsed, selectInput)
  }

  const handleRangeChange = (event: ChangeEvent<HTMLInputElement>) => {
    const parsed = event.currentTarget.valueAsNumber
    if (!Number.isFinite(parsed)) return
    applyCommitted(parsed, false)
  }

  const handleRangeKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    const step = event.shiftKey ? largeStep : keyboardStep
    if (event.key === "ArrowLeft" || event.key === "ArrowDown") {
      event.preventDefault()
      applyCommitted(latestValueRef.current - step, false)
    } else if (event.key === "ArrowRight" || event.key === "ArrowUp") {
      event.preventDefault()
      applyCommitted(latestValueRef.current + step, false)
    } else if (event.key === "PageDown") {
      event.preventDefault()
      applyCommitted(latestValueRef.current - largeStep, false)
    } else if (event.key === "PageUp") {
      event.preventDefault()
      applyCommitted(latestValueRef.current + largeStep, false)
    } else if (event.key === "Home") {
      event.preventDefault()
      applyCommitted(min, false)
    } else if (event.key === "End") {
      event.preventDefault()
      applyCommitted(max, false)
    }
  }

  const handleInputMouseDown = (event: MouseEvent<HTMLInputElement>) => {
    if (document.activeElement !== event.currentTarget) {
      justFocusedByMouseRef.current = true
    }
  }

  const handleInputFocus = (event: FocusEvent<HTMLInputElement>) => {
    initialValueRef.current = latestValueRef.current
    isDirtyRef.current = false
    event.currentTarget.select()
  }

  const handleInputMouseUp = (event: MouseEvent<HTMLInputElement>) => {
    if (justFocusedByMouseRef.current) {
      event.preventDefault()
      justFocusedByMouseRef.current = false
      event.currentTarget.select()
    }
  }

  const handleInputChange = (event: ChangeEvent<HTMLInputElement>) => {
    const raw = event.currentTarget.value
    setDraft(raw)
    isDirtyRef.current = true
    const trimmed = raw.trim()
    if (!trimmed || trimmed.endsWith(".") || trimmed === "-" || trimmed === "+") {
      return
    }
    const parsed = parseStrictFiniteNumber(trimmed)
    if (parsed === null) return
    if (parsed >= min && parsed <= max) {
      const normalized = normalize(parsed)
      if (normalized !== latestValueRef.current) {
        latestValueRef.current = normalized
        onChange(normalized)
      }
    }
  }

  const handleInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    const el = event.currentTarget
    const isAllSelected =
      draft.length > 0 &&
      el.selectionStart === 0 &&
      el.selectionEnd === draft.length

    if (event.key === "Enter") {
      event.preventDefault()
      commitDraft(true)
      return
    }

    if (event.key === "Escape") {
      const baseline = normalize(initialValueRef.current)
      const baselineText = format(baseline)
      if (isDirtyRef.current || draft !== baselineText || latestValueRef.current !== baseline) {
        event.preventDefault()
        event.stopPropagation()
        applyCommitted(baseline, true)
      }
      return
    }

    if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault()
      const step = event.shiftKey ? largeStep : keyboardStep
      stepFromCurrent(event.key === "ArrowUp" ? step : -step, true)
      return
    }

    if (event.key === "PageUp" || event.key === "PageDown") {
      event.preventDefault()
      stepFromCurrent(event.key === "PageUp" ? largeStep : -largeStep, true)
      return
    }

    if (isAllSelected && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
      event.preventDefault()
      const step = event.shiftKey ? largeStep : keyboardStep
      stepFromCurrent(event.key === "ArrowRight" ? step : -step, true)
      return
    }

    if (isAllSelected && (event.key === "Home" || event.key === "End")) {
      event.preventDefault()
      applyCommitted(event.key === "Home" ? min : max, true)
    }
  }

  const handleReset = () => {
    if (defaultValue === undefined) return
    applyCommitted(defaultValue, false)
  }

  const progressRatio =
    max > min ? Math.min(100, Math.max(0, ((value - min) / (max - min)) * 100)) : 0
  const formattedValue = format(value)
  const resolvedRangeLabel = rangeAriaLabel ?? label
  const resolvedInputLabel = inputAriaLabel ?? `${label}数值`
  const valueText = `${formattedValue} ${unit}`

  const numericBox = (
    <div className="sn-scale-number-wrap sn-typography-number-wrap">
      <input
        ref={numberInputRef}
        type="text"
        role="spinbutton"
        className="sn-input sn-scale-number-input sn-typography-number-input sn-mono"
        inputMode={decimals === 0 ? "numeric" : "decimal"}
        spellCheck={false}
        autoComplete="off"
        aria-label={resolvedInputLabel}
        aria-valuemin={min}
        aria-valuemax={max}
        aria-valuenow={normalize(value)}
        aria-valuetext={valueText}
        title={`${label}（${formatBound(min)}–${formatBound(max)} ${unit}，可输入数值或用 ←/→ 微调）`}
        data-testid={testIdPrefix ? `${testIdPrefix}-input` : undefined}
        value={draft}
        onMouseDown={handleInputMouseDown}
        onFocus={handleInputFocus}
        onMouseUp={handleInputMouseUp}
        onChange={handleInputChange}
        onKeyDown={handleInputKeyDown}
        onBlur={() => commitDraft(false)}
      />
      <span className="sn-scale-unit sn-mono" aria-hidden="true">
        {unit}
      </span>
    </div>
  )

  const rangeSlider = (
    <input
      id={rangeId}
      type="range"
      className={variant === "inline" ? "sn-typography-inline-range" : "sn-scale-range"}
      aria-label={resolvedRangeLabel}
      aria-valuetext={valueText}
      min={min}
      max={max}
      step={sliderStep}
      data-testid={testIdPrefix ? `${testIdPrefix}-range` : undefined}
      value={normalize(value)}
      style={
        variant === "panel"
          ? ({ "--sn-scale-progress": `${progressRatio}%` } as CSSProperties)
          : undefined
      }
      onChange={handleRangeChange}
      onKeyDown={handleRangeKeyDown}
    />
  )

  if (variant === "inline") {
    return (
      <div className="sn-typography-inline" data-testid={testIdPrefix}>
        <label htmlFor={rangeId} className="sn-typography-inline-label">
          {label}
        </label>
        {rangeSlider}
        {numericBox}
      </div>
    )
  }

  const isDefault = defaultValue !== undefined && normalize(value) === normalize(defaultValue)

  return (
    <div
      className="sn-appearance-row sn-appearance-row-stack sn-study-slider"
      data-testid={testIdPrefix}
    >
      <div className="sn-appearance-row-head">
        <label htmlFor={rangeId} className="sn-appearance-label">
          {label}
        </label>
        <div className="sn-scale-controls-meta sn-typography-controls-meta">
          {numericBox}
          {defaultValue !== undefined && (
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-xs"
              disabled={isDefault}
              data-testid={testIdPrefix ? `${testIdPrefix}-reset` : undefined}
              onClick={handleReset}
            >
              重置 {format(defaultValue)}
            </button>
          )}
        </div>
      </div>

      <div className="sn-scale-slider-row">{rangeSlider}</div>

      <div className="sn-typography-slider-foot">
        <span className="sn-mono">
          {formatBound(min)} {unit}
        </span>
        {hint && <span className="sn-typography-key-hint">{hint}</span>}
        <span className="sn-mono">
          {formatBound(max)} {unit}
        </span>
      </div>
    </div>
  )
}
