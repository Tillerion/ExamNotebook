import {
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react"
import { X } from "lucide-react"
import { nudgeHorizontal } from "./motion"

/**
 * Searchable multi-select TagPicker combining Fluent UI TagPicker,
 * Astryx Tokenizer/PowerSearch, and UI Moments chip-input (all MIT License).
 */
export interface TagPickerOption {
  value: string
  label: string
  group?: string
  meta?: string
}

export interface TagPickerProps {
  selected: readonly string[]
  options: readonly TagPickerOption[]
  onChange: (next: string[]) => void
  placeholder?: string
  ariaLabel?: string
  allowCustom?: boolean
  maxItems?: number
  maxTagLength?: number
  disabled?: boolean
  emptyText?: string
  showAllOnFocus?: boolean
  testId?: string
  inputTestId?: string
  className?: string
  onQueryChange?: (query: string) => void
  renderSelectedLabel?: (value: string) => { group?: string; label: string }
  footer?: ReactNode
}

export function TagPicker({
  selected,
  options,
  onChange,
  placeholder = "输入或选择标签…",
  ariaLabel = "标签选择",
  allowCustom = false,
  maxItems,
  maxTagLength = 30,
  disabled = false,
  emptyText = "没有匹配选项",
  showAllOnFocus = true,
  testId,
  inputTestId,
  className,
  onQueryChange,
  renderSelectedLabel,
  footer,
}: TagPickerProps) {
  const [query, setQuery] = useState("")
  const [open, setOpen] = useState(false)
  const [highlightIdx, setHighlightIdx] = useState(0)
  const rootRef = useRef<HTMLDivElement>(null)
  const controlRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const nudgeAnimRef = useRef<Animation | null>(null)
  const listboxId = useId()

  const selectedSet = useMemo(() => new Set(selected), [selected])
  const optionMap = useMemo(() => {
    const map = new Map<string, TagPickerOption>()
    for (const opt of options) {
      map.set(opt.value, opt)
    }
    return map
  }, [options])

  const filteredOptions = useMemo(() => {
    const q = query.trim().toLowerCase()
    return options.filter((opt) => {
      if (selectedSet.has(opt.value)) return false
      if (!q) return true
      return (
        opt.label.toLowerCase().includes(q) ||
        opt.value.toLowerCase().includes(q) ||
        (opt.group ? opt.group.toLowerCase().includes(q) : false)
      )
    })
  }, [options, query, selectedSet])

  const groupedOptions = useMemo(() => {
    const groups: Array<{ name: string; items: Array<{ option: TagPickerOption; flatIndex: number }> }> = []
    const byName = new Map<string, Array<{ option: TagPickerOption; flatIndex: number }>>()
    filteredOptions.forEach((option, flatIndex) => {
      const name = option.group ?? ""
      let list = byName.get(name)
      if (!list) {
        list = []
        byName.set(name, list)
        groups.push({ name, items: list })
      }
      list.push({ option, flatIndex })
    })
    return groups
  }, [filteredOptions])

  useEffect(() => {
    if (highlightIdx >= filteredOptions.length) {
      setHighlightIdx(Math.max(0, filteredOptions.length - 1))
    }
  }, [filteredOptions.length, highlightIdx])

  useEffect(() => {
    if (!open) return
    const handlePointerDown = (event: MouseEvent) => {
      // A choice or pagination button can unmount during this same mousedown.
      if (rootRef.current && !event.composedPath().includes(rootRef.current)) {
        setOpen(false)
      }
    }
    document.addEventListener("mousedown", handlePointerDown)
    return () => document.removeEventListener("mousedown", handlePointerDown)
  }, [open])

  const triggerNudge = () => {
    nudgeAnimRef.current = nudgeHorizontal(controlRef.current, 4, nudgeAnimRef.current)
  }

  const updateQuery = (next: string) => {
    setQuery(next)
    onQueryChange?.(next)
  }

  const commitValue = (rawVal: string) => {
    const cleaned = rawVal.trim()
    if (!cleaned) {
      triggerNudge()
      return
    }
    if (selectedSet.has(cleaned)) {
      triggerNudge()
      updateQuery("")
      return
    }
    if (maxItems !== undefined && selected.length >= maxItems) {
      triggerNudge()
      return
    }
    onChange([...selected, cleaned])
    updateQuery("")
    setHighlightIdx(0)
  }

  const removeValue = (val: string) => {
    if (disabled) return
    onChange(selected.filter((item) => item !== val))
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return

    if (event.key === "ArrowDown") {
      event.preventDefault()
      if (!open) {
        setOpen(true)
        setHighlightIdx(0)
        return
      }
      if (filteredOptions.length > 0) {
        setHighlightIdx((prev) => (prev + 1) % filteredOptions.length)
      }
      return
    }

    if (event.key === "ArrowUp") {
      event.preventDefault()
      if (open && filteredOptions.length > 0) {
        setHighlightIdx((prev) => (prev - 1 + filteredOptions.length) % filteredOptions.length)
      }
      return
    }

    if (event.key === "Escape") {
      if (open) {
        event.preventDefault()
        setOpen(false)
      }
      return
    }

    if (event.key === "Enter" || (allowCustom && (event.key === "," || event.key === "，"))) {
      const trimmed = query.trim()
      if (open && filteredOptions.length > 0 && (!allowCustom || !trimmed)) {
        event.preventDefault()
        commitValue(filteredOptions[highlightIdx]?.value ?? filteredOptions[0].value)
        return
      }
      if (trimmed) {
        event.preventDefault()
        const exact = filteredOptions.find(
          (opt) => opt.label.toLowerCase() === trimmed.toLowerCase() || opt.value.toLowerCase() === trimmed.toLowerCase(),
        )
        if (exact) {
          commitValue(exact.value)
        } else if (allowCustom) {
          commitValue(trimmed)
        } else if (filteredOptions.length > 0) {
          commitValue(filteredOptions[highlightIdx]?.value ?? filteredOptions[0].value)
        } else {
          triggerNudge()
        }
      }
      return
    }

    if (event.key === "Backspace" && !query && selected.length > 0) {
      event.preventDefault()
      removeValue(selected[selected.length - 1])
    }
  }

  const reachedLimit = maxItems !== undefined && selected.length >= maxItems
  const shouldShowDropdown =
    open && !disabled && !reachedLimit && (showAllOnFocus || query.trim().length > 0)

  return (
    <div
      ref={rootRef}
      className={`sn-tag-picker${disabled ? " is-disabled" : ""}${className ? ` ${className}` : ""}`}
      data-testid={testId}
    >
      <div
        ref={controlRef}
        className="sn-tag-picker-control"
        onMouseDown={(event) => {
          if (disabled) return
          if (event.target === controlRef.current) {
            event.preventDefault()
            inputRef.current?.focus()
          }
        }}
      >
        {selected.map((val) => {
          const customRendered = renderSelectedLabel?.(val)
          const opt = optionMap.get(val)
          const groupText = customRendered?.group ?? opt?.group
          const labelText = customRendered?.label ?? opt?.label ?? val
          return (
            <span
              key={val}
              className="sn-tag-chip"
              data-tag-value={val}
              title={groupText ? `${groupText} · ${labelText}` : labelText}
            >
              <span className="sn-tag-chip-label">
                {groupText ? <span className="sn-tag-chip-group">{groupText} · </span> : null}
                {labelText}
              </span>
              <button
                type="button"
                className="sn-tag-chip-remove"
                disabled={disabled}
                aria-label={`移除 ${labelText}`}
                onClick={(event) => {
                  event.stopPropagation()
                  removeValue(val)
                  inputRef.current?.focus()
                }}
              >
                <X size={11} aria-hidden="true" />
              </button>
            </span>
          )
        })}

        <input
          ref={inputRef}
          type="text"
          role="combobox"
          className="sn-tag-picker-input"
          aria-label={ariaLabel}
          aria-expanded={shouldShowDropdown}
          aria-controls={listboxId}
          aria-autocomplete="list"
          data-testid={inputTestId}
          disabled={disabled || reachedLimit}
          maxLength={maxTagLength}
          value={query}
          placeholder={reachedLimit ? `已达上限（${maxItems}）` : selected.length > 0 ? "继续添加…" : placeholder}
          onFocus={() => {
            if (!disabled && !reachedLimit) setOpen(true)
          }}
          onChange={(event) => {
            updateQuery(event.target.value)
            if (!open) setOpen(true)
            setHighlightIdx(0)
          }}
          onKeyDown={handleKeyDown}
        />
      </div>

      {shouldShowDropdown && (
        <div id={listboxId} className="sn-tag-picker-listbox" role="listbox" aria-label={`${ariaLabel}候选项`}>
          {groupedOptions.length > 0 ? (
            groupedOptions.map((grp) => (
              <div key={grp.name || "__default__"} role="group" aria-label={grp.name || undefined}>
                {grp.name && <div className="sn-tag-picker-group-label">{grp.name}</div>}
                {grp.items.map(({ option, flatIndex }) => (
                  <button
                    key={option.value}
                    type="button"
                    role="option"
                    aria-selected={flatIndex === highlightIdx}
                    className={`sn-tag-picker-option${flatIndex === highlightIdx ? " is-highlighted" : ""}`}
                    onMouseEnter={() => setHighlightIdx(flatIndex)}
                    onMouseDown={(event) => {
                      event.preventDefault()
                      commitValue(option.value)
                    }}
                  >
                    <span>{option.label}</span>
                    {option.meta && <span className="sn-tag-picker-option-meta">{option.meta}</span>}
                  </button>
                ))}
              </div>
            ))
          ) : allowCustom && query.trim() ? (
            <button
              type="button"
              role="option"
              aria-selected={true}
              className="sn-tag-picker-option is-highlighted"
              onMouseDown={(event) => {
                event.preventDefault()
                commitValue(query.trim())
              }}
            >
              <span>添加「{query.trim()}」</span>
              <span className="sn-tag-picker-option-meta">Enter</span>
            </button>
          ) : (
            <div className="sn-tag-picker-empty">{emptyText}</div>
          )}
          {footer}
        </div>
      )}
    </div>
  )
}
