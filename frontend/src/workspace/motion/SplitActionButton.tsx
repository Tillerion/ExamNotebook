import {ActionPanel} from "../TouchOptions"
import { type ReactNode, useEffect, useRef, useState } from "react"
import { ChevronDown } from "lucide-react"
import { Button } from "../../components/ui/button"

/**
 * Split action button with integrated DownloadRing loading/complete feedback,
 * combining Fluent UI `SplitButton` and UI Moments `download-ring` (MIT License).
 */
export interface SplitActionMenuItem {
  id: string
  label: string
  icon?: ReactNode
  disabled?: boolean
  exportFormat?: string
  onSelect: () => void | Promise<void>
}

export interface SplitActionButtonProps {
  label: string
  busyLabel?: string
  doneLabel?: string
  icon?: ReactNode
  busy?: boolean
  disabled?: boolean
  variant?: "default" | "secondary" | "outline" | "ghost"
  size?: "sm" | "default" | "lg"
  menuAriaLabel?: string
  primaryTestId?: string
  exportFormat?: string
  onPrimaryClick: () => void | Promise<void>
  menuItems: readonly SplitActionMenuItem[]
}

export function SplitActionButton({
  label,
  busyLabel = "导出中…",
  doneLabel = "已发起保存",
  icon,
  busy = false,
  disabled = false,
  variant = "outline",
  size = "sm",
  menuAriaLabel = "更多导出选项",
  primaryTestId,
  exportFormat,
  onPrimaryClick,
  menuItems,
}: SplitActionButtonProps) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [doneFlash, setDoneFlash] = useState(false)
  const prevBusyRef = useRef(busy)
  const rootRef = useRef<HTMLDivElement>(null)
  const timerRef = useRef<number | undefined>(undefined)

  useEffect(() => {
    if (prevBusyRef.current && !busy) {
      setDoneFlash(true)
      if (timerRef.current !== undefined) window.clearTimeout(timerRef.current)
      timerRef.current = window.setTimeout(() => {
        setDoneFlash(false)
        timerRef.current = undefined
      }, 1600)
    }
    prevBusyRef.current = busy
  }, [busy])

  useEffect(() => {
    return () => {
      if (timerRef.current !== undefined) window.clearTimeout(timerRef.current)
    }
  }, [])

  useEffect(() => {
    if (!menuOpen) return
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setMenuOpen(false)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMenuOpen(false)
    }
    document.addEventListener("mousedown", onPointerDown)
    document.addEventListener("keydown", onKeyDown)
    return () => {
      document.removeEventListener("mousedown", onPointerDown)
      document.removeEventListener("keydown", onKeyDown)
    }
  }, [menuOpen])

  const renderLeading = () => {
    if (busy) {
      return (
        <svg className="sn-dl-ring-icon" viewBox="0 0 20 20" aria-hidden="true">
          <circle
            cx="10"
            cy="10"
            r="7"
            fill="none"
            stroke="currentColor"
            strokeOpacity="0.22"
            strokeWidth="2.2"
          />
          <circle
            cx="10"
            cy="10"
            r="7"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.2"
            strokeLinecap="round"
            strokeDasharray="28 18"
          />
        </svg>
      )
    }
    if (doneFlash) {
      return (
        <svg className="sn-dl-done-check" viewBox="0 0 20 20" aria-hidden="true">
          <path d="M4.5 10.5l3.5 3.5 7.5-8" />
        </svg>
      )
    }
    return icon ?? null
  }

  return (
    <div ref={rootRef} className="sn-split-btn-group">
      <Button
        type="button"
        size={size}
        variant={variant}
        className="sn-split-btn-primary"
        disabled={disabled || busy}
        data-testid={primaryTestId}
        data-exam-export={exportFormat}
        onClick={() => void onPrimaryClick()}
      >
        {renderLeading()}
        <span>{busy ? busyLabel : doneFlash ? doneLabel : label}</span>
      </Button>
      <Button
        type="button"
        size={size}
        variant={variant}
        className="sn-split-btn-caret"
        disabled={disabled || busy}
        aria-label={menuAriaLabel}
        aria-haspopup="menu"
        aria-expanded={menuOpen}
        onClick={() => setMenuOpen((prev) => !prev)}
      >
        <ChevronDown
          size={13}
          aria-hidden="true"
          className="sn-chevron-rot"
          data-open={menuOpen ? "true" : "false"}
        />
      </Button>

      {menuOpen && (<ActionPanel label={menuAriaLabel} dismiss={()=>setMenuOpen(false)}>
        <div className="sn-split-btn-menu" role="menu" aria-label={menuAriaLabel}>
          {menuItems.map((item) => (
            <button
              key={item.id}
              type="button"
              role="menuitem"
              className="sn-split-btn-item"
              disabled={item.disabled}
              data-exam-export={item.id === "print" ? undefined : item.exportFormat ?? exportFormat}
              onClick={() => {
                setMenuOpen(false)
                void item.onSelect()
              }}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
        </div></ActionPanel>
      )}
    </div>
  )
}
