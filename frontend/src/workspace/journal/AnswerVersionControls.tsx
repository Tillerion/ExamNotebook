import { useEffect, useId, useRef, useState } from "react"
import { ChevronLeft, ChevronRight, RotateCcw } from "lucide-react"
import { formatVersionStyleTag, REGENERATE_STYLE_OPTIONS } from "./api"
import type { MessageVersionSnapshot, RegenerateStyle } from "./types"

export interface AnswerVersionSwitcherProps {
  messageId: string
  versions?: readonly MessageVersionSnapshot[]
  activeVersionIndex?: number
  disabled?: boolean
  switching?: boolean
  onSelectVersion: (messageId: string, nextIndex: number) => void
}

export function AnswerVersionSwitcher({
  messageId,
  versions,
  activeVersionIndex = 0,
  disabled = false,
  switching = false,
  onSelectVersion,
}: AnswerVersionSwitcherProps) {
  if (!versions || versions.length < 2) {
    return null
  }
  const safeIndex =
    activeVersionIndex >= 0 && activeVersionIndex < versions.length
      ? activeVersionIndex
      : versions.length - 1
  const current = versions[safeIndex]
  const styleTag = formatVersionStyleTag(current?.style)
  const canPrev = safeIndex > 0 && !disabled && !switching
  const canNext = safeIndex < versions.length - 1 && !disabled && !switching

  return (
    <div
      className="sn-answer-version-switcher"
      role="group"
      aria-label="回答版本切换"
      data-testid={`version-switcher-${messageId}`}
    >
      <button
        type="button"
        className="sn-version-nav-btn"
        aria-label="上一版本"
        title="切换到上一版本"
        disabled={!canPrev}
        onClick={() => onSelectVersion(messageId, safeIndex - 1)}
      >
        <ChevronLeft size={13} aria-hidden="true" />
      </button>
      <span
        className="sn-version-counter sn-mono"
        data-testid={`version-counter-${messageId}`}
        aria-live="polite"
      >
        {safeIndex + 1} / {versions.length}
      </span>
      <button
        type="button"
        className="sn-version-nav-btn"
        aria-label="下一版本"
        title="切换到下一版本"
        disabled={!canNext}
        onClick={() => onSelectVersion(messageId, safeIndex + 1)}
      >
        <ChevronRight size={13} aria-hidden="true" />
      </button>
      {styleTag && (
        <span
          className="sn-version-style-tag"
          data-version-style={current?.style ?? "original"}
        >
          {styleTag}
        </span>
      )}
    </div>
  )
}

export interface AnswerRegenerateMenuProps {
  messageId: string
  disabled?: boolean
  triggerClassName?: string
  showLabel?: boolean
  onSelectStyle: (messageId: string, style: RegenerateStyle) => void
}

export function AnswerRegenerateMenu({
  messageId,
  disabled = false,
  triggerClassName = "sn-v4-ghost-action",
  showLabel = false,
  onSelectStyle,
}: AnswerRegenerateMenuProps) {
  const [open, setOpen] = useState(false)
  const anchorRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuId = useId()

  useEffect(() => {
    if (!open) return
    const handlePointerDown = (event: MouseEvent | TouchEvent) => {
      const target = event.target as Node | null
      if (target && anchorRef.current?.contains(target)) return
      setOpen(false)
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault()
        setOpen(false)
        triggerRef.current?.focus()
      }
    }
    document.addEventListener("mousedown", handlePointerDown)
    document.addEventListener("touchstart", handlePointerDown)
    document.addEventListener("keydown", handleKeyDown)
    return () => {
      document.removeEventListener("mousedown", handlePointerDown)
      document.removeEventListener("touchstart", handlePointerDown)
      document.removeEventListener("keydown", handleKeyDown)
    }
  }, [open])

  return (
    <div ref={anchorRef} className="sn-regen-anchor">
      <button
        ref={triggerRef}
        type="button"
        className={`${triggerClassName}${open ? " is-menu-open" : ""}`}
        disabled={disabled}
        aria-label="重新生成"
        title="重新生成回答"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        data-testid={`regen-trigger-${messageId}`}
        onClick={() => setOpen((prev) => !prev)}
      >
        <RotateCcw size={14} aria-hidden="true" />
        {showLabel && <span>重新生成</span>}
      </button>

      {open && (
        <div
          id={menuId}
          className="sn-regen-menu"
          role="menu"
          aria-label="选择重新生成风格"
          data-testid={`regen-menu-${messageId}`}
        >
          <div className="sn-regen-menu-title">重新生成</div>
          {REGENERATE_STYLE_OPTIONS.map((option) => (
            <button
              key={option.id}
              type="button"
              role="menuitem"
              className="sn-regen-option"
              data-regen-style={option.id}
              data-testid={`regen-option-${option.id}`}
              onClick={() => {
                setOpen(false)
                onSelectStyle(messageId, option.id)
              }}
            >
              <span className="sn-regen-option-label">{option.label}</span>
              <span className="sn-regen-option-desc">{option.description}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
