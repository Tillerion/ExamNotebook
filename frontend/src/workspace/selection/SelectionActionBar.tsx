import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react"
import { Check, Copy, X } from "lucide-react"
import { copyTextSafely } from "./extractSelectedText"
import type { ActiveTextSelection } from "./useTextSelection"
import "./selection.css"

export interface SelectionActionItem {
  id: string
  label: string
  icon?: ReactNode
  primary?: boolean
  testId?: string
  onSelect: (selection: ActiveTextSelection) => void | Promise<void>
}

export interface SelectionActionBarProps {
  selection: ActiveTextSelection | null
  actions: SelectionActionItem[]
  onDismiss: () => void
  ariaLabel?: string
  testId?: string
  className?: string
  feedback?: string | null
  showCopy?: boolean
  copyLabel?: string
  copiedLabel?: string
  copyTestId?: string
}

const VIEWPORT_EDGE_PAD = 12
const MOBILE_BREAKPOINT_PX = 768

function detectDockMode(): boolean {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return false
  }
  const workspace = document.querySelector<HTMLElement>(".sn-workspace")
  const fusion = workspace?.getAttribute("data-fusion")
  if (fusion && fusion !== "desktop") {
    return true
  }
  return window.innerWidth <= MOBILE_BREAKPOINT_PX
}

function useSelectionDockMode(): boolean {
  const [isDock, setIsDock] = useState<boolean>(() => detectDockMode())

  useEffect(() => {
    const sync = () => setIsDock(detectDockMode())
    sync()
    window.addEventListener("resize", sync)

    const workspace = document.querySelector<HTMLElement>(".sn-workspace")
    let observer: MutationObserver | null = null
    if (workspace && typeof MutationObserver !== "undefined") {
      observer = new MutationObserver(sync)
      observer.observe(workspace, { attributes: true, attributeFilter: ["data-fusion"] })
    }

    return () => {
      window.removeEventListener("resize", sync)
      observer?.disconnect()
    }
  }, [])

  return isDock
}

export function SelectionActionBar({
  selection,
  actions,
  onDismiss,
  ariaLabel = "划词学习操作条",
  testId = "selection-action-bar",
  className = "",
  feedback = null,
  showCopy = true,
  copyLabel = "复制",
  copiedLabel = "已复制",
  copyTestId = "selection-copy-btn",
}: SelectionActionBarProps) {
  const isDock = useSelectionDockMode()
  const barRef = useRef<HTMLDivElement | null>(null)
  const copyTimerRef = useRef<number | null>(null)
  const [copiedState, setCopiedState] = useState<"idle" | "copied" | "failed">("idle")
  const [clampedLeft, setClampedLeft] = useState<number | null>(null)

  useEffect(() => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current)
      copyTimerRef.current = null
    }
    setCopiedState("idle")
  }, [selection?.text])

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current)
      }
    }
  }, [])

  useLayoutEffect(() => {
    if (!selection || isDock) {
      setClampedLeft(null)
      return
    }
    const el = barRef.current
    if (!el) return
    const width = el.offsetWidth || el.getBoundingClientRect().width
    const viewportW = window.innerWidth
    if (width <= 0) {
      setClampedLeft(Math.max(VIEWPORT_EDGE_PAD, selection.x - 160))
      return
    }
    const desiredLeft = selection.x - width / 2
    const maxLeft = Math.max(VIEWPORT_EDGE_PAD, viewportW - width - VIEWPORT_EDGE_PAD)
    setClampedLeft(Math.max(VIEWPORT_EDGE_PAD, Math.min(maxLeft, desiredLeft)))
  }, [selection, isDock, actions.length, feedback, copiedState])

  if (!selection) return null

  const handleCopy = async () => {
    const ok = await copyTextSafely(selection.text)
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current)
    }
    setCopiedState(ok ? "copied" : "failed")
    copyTimerRef.current = window.setTimeout(() => {
      copyTimerRef.current = null
      setCopiedState("idle")
    }, 1200)
  }

  const floatingStyle: CSSProperties | undefined = isDock
    ? undefined
    : {
        left: `${clampedLeft ?? Math.max(VIEWPORT_EDGE_PAD, selection.x - 160)}px`,
        top: `${selection.y}px`,
      }

  const rootClasses = [
    "sn-sel-action-bar",
    isDock ? "is-dock" : "is-floating",
    className,
  ]
    .filter(Boolean)
    .join(" ")

  const statusText =
    feedback ?? (copiedState === "failed" ? "请使用系统复制" : null)

  return (
    <div
      ref={barRef}
      className={rootClasses}
      style={floatingStyle}
      role="toolbar"
      aria-label={ariaLabel}
      data-testid={testId}
      data-mode={isDock ? "dock" : "floating"}
      data-placement={isDock ? "bottom" : selection.placement}
      onMouseDown={(e) => e.preventDefault()}
      onPointerDown={(e) => e.preventDefault()}
    >
      {statusText ? (
        <span className="sn-sel-action-feedback" role="status">
          {statusText}
        </span>
      ) : (
        <div className={isDock ? "sn-sel-dock-scroll" : "sn-sel-capsule-row"}>
          {showCopy && (
            <button
              type="button"
              className={`sn-sel-action-btn${copiedState === "copied" ? " is-copied" : ""}`}
              onClick={() => void handleCopy()}
              data-testid={copyTestId}
            >
              {copiedState === "copied" ? <Check size={13} /> : <Copy size={13} />}
              <span>{copiedState === "copied" ? copiedLabel : copyLabel}</span>
            </button>
          )}
          {actions.map((action) => (
            <button
              key={action.id}
              type="button"
              className={`sn-sel-action-btn${action.primary ? " is-primary" : ""}`}
              onClick={() => void action.onSelect(selection)}
              data-testid={action.testId}
            >
              {action.icon}
              <span>{action.label}</span>
            </button>
          ))}
        </div>
      )}
      {isDock && (
        <button
          type="button"
          className="sn-sel-dock-close"
          aria-label="关闭划词操作条"
          data-testid="selection-dock-close-btn"
          onClick={onDismiss}
        >
          <X size={16} />
        </button>
      )}
    </div>
  )
}
