import {ActionPanel} from "../TouchOptions"
import { useEffect, useRef } from "react"
import { BookOpen, Columns2, ScrollText } from "lucide-react"
import {
  BOOK_LAYOUT_OPTIONS,
  BOOK_SPREAD_MIN_WIDTH,
  BOOK_TURN_EFFECT_OPTIONS,
  BOOK_TURN_SPEED_OPTIONS,
  prefersReducedMotion,
  type BookReaderPreferences,
  type BookReadingLayout,
  type BookTurnEffect,
  type BookTurnSpeed,
  type EffectiveBookLayout,
} from "./bookPagination"

export interface BookLayoutPopoverProps {
  open: boolean
  onToggleOpen: () => void
  onClose: () => void
  prefs: BookReaderPreferences
  effectiveLayout: EffectiveBookLayout
  onChangeLayout: (layout: BookReadingLayout) => void
  onChangeEffect: (effect: BookTurnEffect) => void
  onChangeSpeed: (speed: BookTurnSpeed) => void
}

function layoutShortLabel(layout: BookReadingLayout): string {
  const found = BOOK_LAYOUT_OPTIONS.find((o) => o.value === layout)
  return found ? found.shortLabel : "单页"
}

function effectHint(effect: BookTurnEffect): string {
  const found = BOOK_TURN_EFFECT_OPTIONS.find((o) => o.value === effect)
  return found ? found.hint : ""
}

export function BookLayoutPopover({
  open,
  onToggleOpen,
  onClose,
  prefs,
  effectiveLayout,
  onChangeLayout,
  onChangeEffect,
  onChangeSpeed,
}: BookLayoutPopoverProps) {
  const wrapRef = useRef<HTMLDivElement>(null)
  const isDowngradedSpread = prefs.layout === "spread" && effectiveLayout === "single"
  const isScroll = prefs.layout === "scroll"
  const reducedMotion = prefersReducedMotion()

  useEffect(() => {
    if (!open) return
    const handlePointerDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        onClose()
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation()
        onClose()
      }
    }
    document.addEventListener("mousedown", handlePointerDown)
    document.addEventListener("keydown", handleKeyDown)
    return () => {
      document.removeEventListener("mousedown", handlePointerDown)
      document.removeEventListener("keydown", handleKeyDown)
    }
  }, [open, onClose])

  const LayoutIcon =
    effectiveLayout === "spread"
      ? Columns2
      : effectiveLayout === "scroll"
        ? ScrollText
        : BookOpen

  return (
    <div className="sn-book-layout-popover-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`sn-book-chrome-btn${open ? " is-active" : ""}`}
        onClick={onToggleOpen}
        aria-expanded={open}
        aria-haspopup="dialog"
        data-testid="book-layout-toggle-btn"
        title="切换单页、双页对开、上下滚动与翻页特效"
      >
        <LayoutIcon size={17} />
        <span className="sn-book-action-label">版式</span>
        <span className="sn-book-layout-mode-badge" data-testid="book-layout-mode-badge">
          {isDowngradedSpread ? "单页" : layoutShortLabel(prefs.layout)}
        </span>
      </button>

      {open && (
        <ActionPanel label="版式与翻页" dismiss={onClose}><div
          className="sn-book-layout-popover"
          role="dialog"
          aria-label="阅读版式与翻页设置"
          data-testid="book-layout-popover"
        >
          <div className="sn-book-layout-sec">
            <div className="sn-book-layout-sec-head">
              <strong>阅读版式</strong>
              <span>自动记住偏好</span>
            </div>
            <div className="sn-book-layout-seg" role="radiogroup" aria-label="阅读版式">
              {BOOK_LAYOUT_OPTIONS.map((opt) => {
                const active = prefs.layout === opt.value
                const Icon =
                  opt.value === "spread"
                    ? Columns2
                    : opt.value === "scroll"
                      ? ScrollText
                      : BookOpen
                return (
                  <button
                    key={opt.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`sn-book-layout-seg-btn${active ? " is-active" : ""}`}
                    onClick={() => onChangeLayout(opt.value)}
                    data-testid={`book-layout-opt-${opt.value}`}
                    title={opt.hint}
                  >
                    <Icon size={13.5} />
                    <span>{opt.label}</span>
                  </button>
                )
              })}
            </div>
            {isDowngradedSpread && (
              <p className="sn-book-layout-notice" data-testid="book-spread-downgrade-hint">
                当前阅读区宽于 {BOOK_SPREAD_MIN_WIDTH}px 时自动展开双页；目前栏宽较窄，已自动降级为单页翻阅。
              </p>
            )}
          </div>

          <div className={`sn-book-layout-sec${isScroll ? " is-dimmed" : ""}`}>
            <div className="sn-book-layout-sec-head">
              <strong>翻页特效</strong>
              <span>{isScroll ? "分页模式下生效" : effectHint(prefs.effect)}</span>
            </div>
            <div className="sn-book-layout-chips" role="radiogroup" aria-label="翻页特效">
              {BOOK_TURN_EFFECT_OPTIONS.map((opt) => {
                const active = prefs.effect === opt.value
                return (
                  <button
                    key={opt.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`sn-book-layout-chip${active ? " is-active" : ""}`}
                    onClick={() => onChangeEffect(opt.value)}
                    data-testid={`book-effect-opt-${opt.value}`}
                    title={opt.hint}
                  >
                    {opt.label}
                  </button>
                )
              })}
            </div>
          </div>

          <div className={`sn-book-layout-sec${isScroll || prefs.effect === "none" ? " is-dimmed" : ""}`}>
            <div className="sn-book-layout-sec-head">
              <strong>翻页速度</strong>
              <span>{BOOK_TURN_SPEED_OPTIONS.find((s) => s.value === prefs.speed)?.ms ?? 260}ms</span>
            </div>
            <div className="sn-book-layout-speed-seg" role="radiogroup" aria-label="翻页速度">
              {BOOK_TURN_SPEED_OPTIONS.map((opt) => {
                const active = prefs.speed === opt.value
                return (
                  <button
                    key={opt.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`sn-book-layout-speed-btn${active ? " is-active" : ""}`}
                    onClick={() => onChangeSpeed(opt.value)}
                    data-testid={`book-speed-opt-${opt.value}`}
                  >
                    <span>{opt.label}</span>
                    <small className="sn-mono">{opt.ms}ms</small>
                  </button>
                )
              })}
            </div>
            {reducedMotion && (
              <p className="sn-book-layout-notice">
                已检测到系统开启「减少动态效果」，翻页自动采用零延迟直切。
              </p>
            )}
          </div>
        </div></ActionPanel>
      )}
    </div>
  )
}
