import { type CSSProperties, type PointerEvent as ReactPointerEvent, useId, useRef, useState } from "react"

/**
 * Discrete stepped slider adapted from UI Moments `notch-slider`
 * (https://github.com/guanmo-ai/ui-moments, MIT License).
 * Supports smooth pointer-capture dragging (mouse & touch), click-to-jump
 * notches, keyboard arrow/Home/End navigation, and reduced-motion.
 */
export interface NotchSliderOption<T extends string | number = string> {
  value: T
  label: string
  shortLabel?: string
  hint?: string
  disabled?: boolean
}

export interface NotchSliderProps<T extends string | number = string> {
  options: readonly NotchSliderOption<T>[]
  value: T
  onChange: (next: T) => void
  ariaLabel: string
  disabled?: boolean
  compact?: boolean
  /** "track" always shows the draggable notched slider track; "auto" keeps legacy segmented bar for <=6 options. */
  mode?: "auto" | "track"
  commitOnRelease?: boolean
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
  mode = "auto",
  commitOnRelease = false,
  showHint = false,
  testId,
  className,
}: NotchSliderProps<T>) {
  const [dragging, setDragging] = useState(false)
  const [dragRatio, setDragRatio] = useState<number | null>(null)
  const trackWrapRef = useRef<HTMLDivElement>(null)
  const activePointerIdRef = useRef<number | null>(null)
  const touchStart = useRef<{ x: number; y: number; vertical: boolean } | null>(null)
  const rangeId = useId()

  if (options.length === 0) return null

  const rawIdx = options.findIndex((opt) => opt.value === value)
  const activeIdx = rawIdx >= 0 ? rawIdx : 0
  const maxIdx = Math.max(1, options.length - 1)
  const snappedRatio = options.length <= 1 ? 0 : activeIdx / maxIdx
  const visualRatio = dragRatio ?? snappedRatio
  const previewIdx = commitOnRelease ? Math.round(visualRatio * (options.length - 1)) : activeIdx
  const activeOption = options[previewIdx] ?? options[0]

  const selectIndex = (nextIdx: number) => {
    if (disabled) return
    const clamped = Math.max(0, Math.min(options.length - 1, Math.round(nextIdx)))
    const nextOpt = options[clamped]
    if (nextOpt && !nextOpt.disabled && nextOpt.value !== value) {
      onChange(nextOpt.value)
    }
  }

  const clientXToRatio = (clientX: number): number => {
    const el = trackWrapRef.current
    if (!el) return snappedRatio
    const rect = el.getBoundingClientRect()
    if (rect.width <= 0) return snappedRatio
    const inset = compact ? 14 : 16
    const usable = Math.max(1, rect.width - inset * 2)
    return Math.max(0, Math.min(1, (clientX - rect.left - inset) / usable))
  }

  const handlePointerDown = (event: ReactPointerEvent<HTMLInputElement>) => {
    if (disabled || activePointerIdRef.current !== null || (event.pointerType === "mouse" && event.button !== 0)) return
    event.preventDefault()
    event.currentTarget.focus({ preventScroll: true })
    try {
      event.currentTarget.setPointerCapture(event.pointerId)
    } catch {
      /* synthetic events in jsdom may not register pointerId */
    }
    activePointerIdRef.current = event.pointerId
    touchStart.current = commitOnRelease && event.pointerType === "touch"
      ? { x: event.clientX, y: event.clientY, vertical: false } : null
    setDragging(true)
    const nextRatio = clientXToRatio(event.clientX)
    setDragRatio(nextRatio)
    if (!commitOnRelease && options.length > 1) {
      selectIndex(Math.round(nextRatio * (options.length - 1)))
    }
  }

  const handlePointerMove = (event: ReactPointerEvent<HTMLInputElement>) => {
    if (activePointerIdRef.current !== event.pointerId || disabled) return
    const start = touchStart.current
    if (start && (start.vertical || Math.abs(event.clientY - start.y) > Math.max(7, Math.abs(event.clientX - start.x)))) {
      start.vertical = true
      setDragRatio(null)
      return
    }
    const nextRatio = clientXToRatio(event.clientX)
    setDragRatio(nextRatio)
    if (!commitOnRelease && options.length > 1) {
      selectIndex(Math.round(nextRatio * (options.length - 1)))
    }
  }

  const finishDrag = (event: ReactPointerEvent<HTMLInputElement>) => {
    if (activePointerIdRef.current !== event.pointerId) return
    const start = touchStart.current
    if (commitOnRelease && event.type === "pointerup" && !start?.vertical &&
        (!start || Math.abs(event.clientY - start.y) <= Math.max(7, Math.abs(event.clientX - start.x)))) {
      selectIndex(clientXToRatio(event.clientX) * (options.length - 1))
    }
    try {
      if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId)
      }
    } catch {
      /* ignore release failure */
    }
    activePointerIdRef.current = null
    setDragging(false)
    setDragRatio(null)
  }

  return (
    <div
      data-segments={mode === "auto" && options.length <= 6 ? options.length : undefined}
      className={`sn-notch-slider${compact ? " is-compact" : ""}${disabled ? " is-disabled" : ""}${className ? ` ${className}` : ""}`}
      data-testid={testId}
      data-dragging={dragging ? "true" : undefined}
      data-value={String(options[activeIdx].value)}
      style={
        {
          "--sn-notch-steps": options.length,
          "--sn-notch-ratio": visualRatio,
          fontSize: "var(--sn-type-ui, 14px)",
        } as CSSProperties
      }
    >
      <div className="sn-notch-labels" role="group" aria-label={`${ariaLabel}快捷档位`}>
        {options.map((opt, idx) => {
          const isActive = idx === previewIdx
          const isOptDisabled = disabled || Boolean(opt.disabled)
          return (
            <button
              key={String(opt.value)}
              type="button"
              className="sn-notch-label-btn"
              data-active={isActive ? "true" : undefined}
              aria-pressed={isActive}
              disabled={isOptDisabled}
              title={opt.hint ? `${opt.label}：${opt.hint}` : opt.label}
              onClick={() => selectIndex(idx)}
            >
              {opt.shortLabel ?? opt.label}
            </button>
          )
        })}
      </div>

      <div ref={trackWrapRef} className="sn-notch-track-wrap">
        <input
          id={rangeId}
          type="range"
          className="sn-notch-range-input"
          min={0}
          max={Math.max(0, options.length - 1)}
          step={1}
          value={previewIdx}
          style={commitOnRelease ? { touchAction: "pan-y" } : undefined}
          disabled={disabled}
          aria-label={ariaLabel}
          aria-valuetext={activeOption.label}
          onChange={(e) => {
            if (!commitOnRelease || activePointerIdRef.current === null) selectIndex(Number(e.target.value))
          }}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={finishDrag}
          onPointerCancel={finishDrag}
          onLostPointerCapture={() => {
            activePointerIdRef.current = null
            setDragging(false)
            setDragRatio(null)
          }}
          onBlur={() => {
            if (activePointerIdRef.current === null) {
              setDragging(false)
              setDragRatio(null)
            }
          }}
        />
        <div className="sn-notch-track-visual" aria-hidden="true">
          <span className="sn-notch-fill" />
          <div className="sn-notch-dots">
            {options.map((opt, idx) => (
              <i
                key={String(opt.value)}
                className="sn-notch-dot"
                data-passed={idx <= previewIdx ? "true" : undefined}
                data-disabled={opt.disabled ? "true" : undefined}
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
