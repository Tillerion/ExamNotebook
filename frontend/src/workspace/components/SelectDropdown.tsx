import {
  Fragment,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
} from "react"
import { createPortal } from "react-dom"
import { Check, ChevronDown } from "lucide-react"

export interface SelectDropdownOption<T extends string = string> {
  value: T
  label: string
  tag?: string
  description?: string
  icon?: ReactNode
  group?: string
  disabled?: boolean
}

export interface SelectDropdownProps<T extends string = string> {
  options: readonly SelectDropdownOption<T>[]
  value: T
  onChange: (value: T) => void
  id?: string
  ariaLabel?: string
  ariaLabelledBy?: string
  ariaDescribedBy?: string
  disabled?: boolean
  size?: "default" | "compact"
  width?: "auto" | "default" | "wide" | "full"
  placeholder?: string
  className?: string
  testId?: string
  triggerTestId?: string
}

/**
 * Custom accessible dropdown backed by a fixed Portal listbox so menus never
 * clip inside overflow containers and never fall back to unstyled native OS
 * <select> popups.
 */
export function SelectDropdown<T extends string = string>({
  options,
  value,
  onChange,
  id,
  ariaLabel,
  ariaLabelledBy,
  ariaDescribedBy,
  disabled = false,
  size = "default",
  width = "default",
  placeholder = "请选择",
  className,
  testId,
  triggerTestId,
}: SelectDropdownProps<T>) {
  const listboxId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [highlightedIdx, setHighlightedIdx] = useState(-1)
  const [menuStyle, setMenuStyle] = useState<CSSProperties>({ visibility: "hidden" })

  const selectedIndex = options.findIndex((o) => o.value === value)
  const selectedOption = selectedIndex >= 0 ? options[selectedIndex] : undefined

  const findNextEnabled = useCallback(
    (start: number, step: 1 | -1) => {
      if (options.length === 0) return -1
      let idx = start
      for (let count = 0; count < options.length; count++) {
        idx += step
        if (idx < 0 || idx >= options.length) return -1
        if (!options[idx]?.disabled) return idx
      }
      return -1
    },
    [options],
  )

  const closeMenu = useCallback((restoreFocus = false) => {
    setOpen(false)
    if (restoreFocus) {
      triggerRef.current?.focus()
    }
  }, [])

  const openMenu = useCallback(() => {
    if (disabled || options.length === 0) return
    const initialIdx =
      selectedIndex >= 0 && !options[selectedIndex]?.disabled
        ? selectedIndex
        : findNextEnabled(-1, 1)
    setHighlightedIdx(initialIdx)
    setOpen(true)
  }, [disabled, findNextEnabled, options, selectedIndex])

  const selectOption = useCallback(
    (opt: SelectDropdownOption<T> | undefined) => {
      if (!opt || opt.disabled || disabled) return
      closeMenu(true)
      if (opt.value !== value) {
        onChange(opt.value)
      }
    },
    [closeMenu, disabled, onChange, value],
  )

  // Position fixed portal menu with automatic viewport flip and horizontal clamping
  useLayoutEffect(() => {
    if (!open || disabled) return
    const updatePosition = () => {
      const trigger = triggerRef.current
      const menu = menuRef.current
      if (!trigger || !menu) return

      const rect = trigger.getBoundingClientRect()
      const vw = window.innerWidth || 1024
      const vh = window.innerHeight || 768
      const margin = 10
      const gap = 5

      // Respect nearest modal/drawer bounds so menus never poke past a dialog's right edge
      const boundEl = trigger.closest(
        "dialog[open], .sn-settings-center, .sn-drawer, .sn-obs-modal, .sn-skill-submodal, .sn-forge-batch-modal",
      )
      const boundRect = boundEl?.getBoundingClientRect()
      const minLeft = boundRect ? Math.max(margin, boundRect.left + margin) : margin
      const maxRight = boundRect ? Math.min(vw - margin, boundRect.right - margin) : vw - margin
      const availableWidth = Math.max(160, maxRight - minLeft)

      const desiredMinWidth = Math.min(availableWidth, Math.max(rect.width, 200))
      const maxWidth = Math.min(440, availableWidth, Math.max(rect.width, vw - margin * 2))
      const naturalWidth = Math.min(maxWidth, Math.max(desiredMinWidth, menu.scrollWidth + 2))

      const spaceBelow = Math.max(0, vh - rect.bottom - margin - gap)
      const spaceAbove = Math.max(0, rect.top - margin - gap)
      const estimatedHeight = Math.min(menu.scrollHeight || 240, 320)
      const openUpward = spaceBelow < Math.min(estimatedHeight, 180) && spaceAbove > spaceBelow

      const maxHeight = Math.max(
        110,
        Math.min(320, openUpward ? spaceAbove : spaceBelow),
      )

      let left = rect.left
      if (left + naturalWidth > maxRight) {
        left = Math.max(minLeft, rect.right - naturalWidth)
      }
      if (left + naturalWidth > maxRight) {
        left = Math.max(minLeft, maxRight - naturalWidth)
      }
      if (left < minLeft) {
        left = minLeft
      }

      const actualHeight = Math.min(menu.scrollHeight || maxHeight, maxHeight)
      const top = openUpward
        ? Math.max(margin, rect.top - actualHeight - gap)
        : Math.min(vh - margin - actualHeight, rect.bottom + gap)

      setMenuStyle({
        position: "fixed",
        top: `${Math.round(top)}px`,
        left: `${Math.round(left)}px`,
        minWidth: `${Math.round(rect.width)}px`,
        width: `${Math.round(naturalWidth)}px`,
        maxWidth: `${Math.round(maxWidth)}px`,
        maxHeight: `${Math.round(maxHeight)}px`,
        visibility: "visible",
      })
    }

    updatePosition()
    window.addEventListener("resize", updatePosition)
    window.addEventListener("scroll", updatePosition, true)
    return () => {
      window.removeEventListener("resize", updatePosition)
      window.removeEventListener("scroll", updatePosition, true)
    }
  }, [open, disabled, options.length])

  // Close on outside click / touch or Escape
  useEffect(() => {
    if (!open) return
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) {
        return
      }
      closeMenu(false)
    }
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault()
        event.stopPropagation()
        closeMenu(true)
      }
    }
    document.addEventListener("pointerdown", handlePointerDown, true)
    document.addEventListener("keydown", handleKeyDown, true)
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown, true)
      document.removeEventListener("keydown", handleKeyDown, true)
    }
  }, [open, closeMenu])

  // Scroll highlighted option into view
  useLayoutEffect(() => {
    if (!open || highlightedIdx < 0) return
    const el = menuRef.current?.querySelector<HTMLElement>(
      `[data-option-index="${highlightedIdx}"]`,
    )
    el?.scrollIntoView?.({ block: "nearest" })
  }, [open, highlightedIdx])

  const handleTriggerKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return
    if (event.nativeEvent.isComposing) return

    if (event.key === "Escape" && open) {
      event.preventDefault()
      event.stopPropagation()
      closeMenu(true)
      return
    }
    if (event.key === "Tab" && open) {
      closeMenu(false)
      return
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End", "Enter", " "].includes(event.key)) {
      return
    }

    event.preventDefault()
    event.stopPropagation()

    if (!open) {
      openMenu()
      return
    }

    if (event.key === "Enter" || event.key === " ") {
      if (highlightedIdx >= 0) {
        selectOption(options[highlightedIdx])
      } else {
        closeMenu(true)
      }
      return
    }
    if (event.key === "Home") {
      const next = findNextEnabled(-1, 1)
      if (next >= 0) setHighlightedIdx(next)
      return
    }
    if (event.key === "End") {
      const next = findNextEnabled(options.length, -1)
      if (next >= 0) setHighlightedIdx(next)
      return
    }
    if (event.key === "ArrowDown") {
      const next = findNextEnabled(highlightedIdx, 1)
      if (next >= 0) setHighlightedIdx(next)
      return
    }
    if (event.key === "ArrowUp") {
      const next = findNextEnabled(highlightedIdx, -1)
      if (next >= 0) setHighlightedIdx(next)
    }
  }

  const portalHost =
    typeof document !== "undefined"
      ? triggerRef.current?.closest("dialog[open]") ??
        triggerRef.current?.closest(".sn-workspace") ??
        document.body
      : null

  const rootCls = [
    "sn-select-dropdown",
    size === "compact" ? "is-compact" : "",
    width !== "default" ? `is-width-${width}` : "",
    open ? "is-open" : "",
    className ?? "",
  ]
    .filter(Boolean)
    .join(" ")

  return (
    <div className={rootCls} data-testid={testId}>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        role="combobox"
        className="sn-select-trigger"
        disabled={disabled}
        aria-label={ariaLabel}
        aria-labelledby={ariaLabelledBy}
        aria-describedby={ariaDescribedBy}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        aria-activedescendant={
          open && highlightedIdx >= 0 ? `${listboxId}-opt-${highlightedIdx}` : undefined
        }
        data-testid={triggerTestId}
        data-value={value}
        onClick={() => (open ? closeMenu(false) : openMenu())}
        onKeyDown={handleTriggerKeyDown}
      >
        <span className="sn-select-trigger-label">
          {selectedOption?.icon && (
            <span className="sn-select-option-icon" aria-hidden="true">
              {selectedOption.icon}
            </span>
          )}
          {selectedOption?.tag && (
            <span className="sn-select-tag">{selectedOption.tag}</span>
          )}
          <span className="sn-select-trigger-text">
            {selectedOption?.label ?? placeholder}
          </span>
        </span>
        <ChevronDown className="sn-select-chevron" aria-hidden="true" />
      </button>

      {open &&
        portalHost &&
        createPortal(
          <div
            ref={menuRef}
            id={listboxId}
            role="listbox"
            aria-label={ariaLabel}
            className="sn-select-menu"
            style={menuStyle}
            onMouseDown={(e) => e.preventDefault()}
          >
            {options.map((opt, idx) => {
              const isSelected = opt.value === value
              const isHighlighted = idx === highlightedIdx
              const prevGroup = idx > 0 ? options[idx - 1]?.group : undefined
              const showGroup = Boolean(opt.group && opt.group !== prevGroup)
              return (
                <Fragment key={`${opt.group ?? ""}:${opt.value}:${idx}`}>
                  {showGroup && (
                    <div className="sn-select-group-label" role="presentation">
                      {opt.group}
                    </div>
                  )}
                  <button
                    id={`${listboxId}-opt-${idx}`}
                    type="button"
                    role="option"
                    tabIndex={-1}
                    data-option-index={idx}
                    data-option-value={opt.value}
                    data-highlighted={isHighlighted ? "true" : undefined}
                    aria-selected={isSelected}
                    aria-disabled={opt.disabled ? "true" : undefined}
                    className="sn-select-option"
                    onMouseEnter={() => {
                      if (!opt.disabled) setHighlightedIdx(idx)
                    }}
                    onClick={(e) => {
                      e.stopPropagation()
                      selectOption(opt)
                    }}
                  >
                    <span className="sn-select-option-copy">
                      <span className="sn-select-option-head">
                        {opt.icon && (
                          <span className="sn-select-option-icon" aria-hidden="true">
                            {opt.icon}
                          </span>
                        )}
                        <span className="sn-select-option-label">{opt.label}</span>
                        {opt.tag && <span className="sn-select-tag">{opt.tag}</span>}
                      </span>
                      {opt.description && (
                        <span className="sn-select-option-desc">{opt.description}</span>
                      )}
                    </span>
                    {isSelected && (
                      <Check className="sn-select-option-check" aria-hidden="true" />
                    )}
                  </button>
                </Fragment>
              )
            })}
          </div>,
          portalHost,
        )}
    </div>
  )
}
