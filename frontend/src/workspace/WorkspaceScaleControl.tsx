import {
  type ChangeEvent,
  type CSSProperties,
  type KeyboardEvent,
  useEffect,
  useId,
  useRef,
  useState,
} from "react"
import {
  DEFAULT_UI_SCALE,
  MAX_UI_SCALE_PERCENT,
  MIN_UI_SCALE_PERCENT,
  percentToUiScale,
  type UiScale,
  uiScaleToPercent,
} from "./preferences"

export interface WorkspaceScaleControlProps {
  value: UiScale
  onChange: (nextScale: UiScale) => void
}

/**
 * Continuous 50%–200% (1% step) workspace UI scale control with live preview,
 * accessible native range drag/keyboard, precise number input, and 100% reset.
 */
export function WorkspaceScaleControl({
  value,
  onChange,
}: WorkspaceScaleControlProps) {
  const rangeId = useId()
  const numberInputRef = useRef<HTMLInputElement>(null)
  const lastTypedPercentRef = useRef<number | null>(null)
  const scalePercent = uiScaleToPercent(value)
  const [draftPercent, setDraftPercent] = useState<string>(() =>
    String(scalePercent),
  )

  useEffect(() => {
    const lastTyped = lastTypedPercentRef.current
    lastTypedPercentRef.current = null
    if (lastTyped === scalePercent) {
      return
    }
    // Always sync when value changes externally (e.g. Ctrl+wheel, Ctrl++/Ctrl+-/Ctrl+0,
    // slider drag, or reset), even if the number input currently holds focus.
    setDraftPercent(String(scalePercent))
  }, [scalePercent])

  const commitPercent = (rawValue: string) => {
    const trimmed = rawValue.trim()
    if (!trimmed) {
      setDraftPercent(String(scalePercent))
      return
    }
    const parsed = Number(trimmed)
    if (!Number.isFinite(parsed)) {
      setDraftPercent(String(scalePercent))
      return
    }
    const nextScale = percentToUiScale(parsed)
    const nextPercent = uiScaleToPercent(nextScale)
    setDraftPercent(String(nextPercent))
    if (nextScale !== value) {
      onChange(nextScale)
    }
  }

  const handleRangeChange = (event: ChangeEvent<HTMLInputElement>) => {
    const parsed = Number(event.target.value)
    if (!Number.isFinite(parsed)) return
    const nextScale = percentToUiScale(parsed)
    setDraftPercent(String(uiScaleToPercent(nextScale)))
    if (nextScale !== value) {
      onChange(nextScale)
    }
  }

  const handleNumberChange = (event: ChangeEvent<HTMLInputElement>) => {
    const raw = event.target.value
    setDraftPercent(raw)
    const trimmed = raw.trim()
    if (!trimmed) return
    const parsed = Number(trimmed)
    if (!Number.isFinite(parsed)) return
    // Live-preview immediately once typed digits fall inside [50, 200] without
    // prematurely clamping intermediate prefixes such as "1" or "15" toward "150".
    if (parsed >= MIN_UI_SCALE_PERCENT && parsed <= MAX_UI_SCALE_PERCENT) {
      const nextScale = percentToUiScale(parsed)
      if (nextScale !== value) {
        lastTypedPercentRef.current = uiScaleToPercent(nextScale)
        onChange(nextScale)
      }
    }
  }

  const handleNumberKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") {
      event.preventDefault()
      commitPercent(draftPercent)
    } else if (event.key === "Escape") {
      setDraftPercent(String(scalePercent))
    }
  }

  const handleReset = () => {
    setDraftPercent("100")
    if (value !== DEFAULT_UI_SCALE) {
      onChange(DEFAULT_UI_SCALE)
    }
  }

  const progressRatio =
    ((scalePercent - MIN_UI_SCALE_PERCENT) /
      (MAX_UI_SCALE_PERCENT - MIN_UI_SCALE_PERCENT)) *
    100

  return (
    <div className="sn-appearance-row sn-appearance-row-stack">
      <div className="sn-appearance-row-head">
        <label htmlFor={rangeId} className="sn-appearance-label">
          界面缩放
        </label>
        <div className="sn-scale-controls-meta">
          <div className="sn-scale-number-wrap">
            <input
              ref={numberInputRef}
              type="number"
              className="sn-input sn-scale-number-input sn-mono"
              min={MIN_UI_SCALE_PERCENT}
              max={MAX_UI_SCALE_PERCENT}
              step={1}
              inputMode="numeric"
              aria-label="界面缩放百分比"
              value={draftPercent}
              onChange={handleNumberChange}
              onKeyDown={handleNumberKeyDown}
              onBlur={() => commitPercent(draftPercent)}
            />
            <span className="sn-scale-unit sn-mono" aria-hidden="true">
              %
            </span>
          </div>
          <button
            type="button"
            className="sn-btn sn-btn-ghost sn-btn-xs"
            disabled={scalePercent === 100}
            onClick={handleReset}
          >
            重置 100%
          </button>
        </div>
      </div>

      <div className="sn-scale-slider-row">
        <input
          id={rangeId}
          type="range"
          className="sn-scale-range"
          min={MIN_UI_SCALE_PERCENT}
          max={MAX_UI_SCALE_PERCENT}
          step={1}
          value={scalePercent}
          aria-valuetext={`${scalePercent}%`}
          style={
            {
              "--sn-scale-progress": `${progressRatio}%`,
            } as CSSProperties
          }
          onChange={handleRangeChange}
        />
      </div>
    </div>
  )
}
