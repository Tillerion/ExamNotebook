import { type CSSProperties, useId, useState } from "react"

/**
 * Discrete stepped slider adapted from UI Moments `notch-slider`
 * (https://github.com/guanmo-ai/ui-moments, MIT License).
 */
export interface NotchSliderOption<T extends string | number = string> {
  value: T
  label: string
  shortLabel?: string
  hint?: string
}

export interface NotchSliderProps<T extends string | number = string> {
  options: readonly NotchSliderOption<T>[]
  value: T
  onChange: (next: T) => void
  ariaLabel: string
  disabled?: boolean
  compact?: boolean
  showHint?: boolean
  testId?: string
  className?: string
}

export function NotchSlider<T extends string | number = string>({
  options,
  value,
  onChange,
  ariaLabel,
  disabled = false,
  compact = false,
  showHint = false,
  testId,
  className,
}: NotchSliderProps<T>) {
  const [dragging, setDragging] = useState(false)
  const rangeId = useId()

  if (options.length === 0) return null

  const rawIdx = options.findIndex((opt) => opt.value === value)
  const activeIdx = rawIdx >= 0 ? rawIdx : 0
  const maxIdx = Math.max(1, options.length - 1)
  const ratio = options.length <= 1 ? 0 : activeIdx / maxIdx
  const activeOption = options[activeIdx] ?? options[0]

  const selectIndex = (nextIdx: number) => {
    if (disabled) return
    const clamped = Math.max(0, Math.min(options.length - 1, Math.round(nextIdx)))
    const nextOpt = options[clamped]
    if (nextOpt && nextOpt.value !== value) {
      onChange(nextOpt.value)
    }
  }

  return (
    <div
      data-segments={options.length <= 6 ? options.length : undefined}
      className={`sn-notch-slider${compact ? " is-compact" : ""}${disabled ? " is-disabled" : ""}${className ? ` ${className}` : ""}`}
      data-testid={testId}
      data-dragging={dragging ? "true" : undefined}
      data-value={String(activeOption.value)}
      style={
        {
          "--sn-notch-steps": options.length,
          "--sn-notch-ratio": ratio,
          fontSize: "var(--sn-type-ui, 14px)",
        } as CSSProperties
      }
    >
      <div className="sn-notch-labels" role="group" aria-label={`${ariaLabel}快捷档位`}>
        {options.map((opt, idx) => {
          const isActive = idx === activeIdx
          return (
            <button
              key={String(opt.value)}
              type="button"
              className="sn-notch-label-btn"
              data-active={isActive ? "true" : undefined}
              aria-pressed={isActive}
              disabled={disabled}
              title={opt.hint ? `${opt.label}：${opt.hint}` : opt.label}
              onClick={() => selectIndex(idx)}
            >
              {opt.shortLabel ?? opt.label}
            </button>
          )
        })}
      </div>

      <div className="sn-notch-track-wrap">
        <input
          id={rangeId}
          type="range"
          className="sn-notch-range-input"
          min={0}
          max={Math.max(0, options.length - 1)}
          step={1}
          value={activeIdx}
          disabled={disabled}
          aria-label={ariaLabel}
          aria-valuetext={activeOption.label}
          onChange={(e) => selectIndex(Number(e.target.value))}
          onPointerDown={() => {
            if (!disabled) setDragging(true)
          }}
          onPointerUp={() => setDragging(false)}
          onPointerCancel={() => setDragging(false)}
          onBlur={() => setDragging(false)}
        />
        <div className="sn-notch-track-visual" aria-hidden="true">
          <span className="sn-notch-fill" />
          <div className="sn-notch-dots">
            {options.map((opt, idx) => (
              <i
                key={String(opt.value)}
                className="sn-notch-dot"
                data-passed={idx <= activeIdx ? "true" : undefined}
                style={
                  {
                    "--sn-dot-ratio": options.length <= 1 ? 0 : idx / maxIdx,
                  } as CSSProperties
                }
              />
            ))}
          </div>
          <span className="sn-notch-thumb" />
        </div>
      </div>

      {showHint && activeOption.hint && (
        <span className="sn-notch-hint">{activeOption.hint}</span>
      )}
    </div>
  )
}
