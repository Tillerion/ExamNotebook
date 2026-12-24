import { Children, useEffect, useRef, type ReactNode } from "react"
import { IconClose } from "../icons"

export type ForgeNoticeTone = "info" | "error" | "warn"

export interface ForgeNoticeStackProps {
  children?: ReactNode
  className?: string
}

/**
 * Unified top notice container for Forge / Studio views.
 * Returns null when empty so CSS :has(> .sn-forge-notice-stack) never false-triggers.
 */
export function ForgeNoticeStack({ children, className }: ForgeNoticeStackProps) {
  const items = Children.toArray(children)
  if (items.length === 0) return null
  return (
    <div
      className={className ? `sn-forge-notice-stack ${className}` : "sn-forge-notice-stack"}
      data-testid="forge-notice-stack"
    >
      {items}
    </div>
  )
}

export interface ForgeNoticeBannerProps {
  tone?: ForgeNoticeTone
  message: ReactNode
  /**
   * Auto-dismiss duration in milliseconds.
   * Defaults to 6000 for tone="info", and 0 (persistent until dismissed) for "error"/"warn".
   * Pass 0 explicitly to keep an info banner visible until manually closed.
   */
  autoDismissMs?: number
  onDismiss?: () => void
  dismissLabel?: string
  action?: ReactNode
  className?: string
  testId?: string
}

export function ForgeNoticeBanner({
  tone = "info",
  message,
  autoDismissMs,
  onDismiss,
  dismissLabel,
  action,
  className,
  testId,
}: ForgeNoticeBannerProps) {
  const effectiveAutoDismissMs = autoDismissMs ?? (tone === "info" ? 6000 : 0)
  const onDismissRef = useRef(onDismiss)
  onDismissRef.current = onDismiss
  const hasDismiss = Boolean(onDismiss)

  useEffect(() => {
    if (!hasDismiss || effectiveAutoDismissMs <= 0) return
    const timer = window.setTimeout(() => {
      onDismissRef.current?.()
    }, effectiveAutoDismissMs)
    return () => window.clearTimeout(timer)
  }, [message, effectiveAutoDismissMs, hasDismiss])

  const toneClass =
    tone === "error" ? "is-error" : tone === "warn" ? "is-warn" : "is-info"
  const classes = className
    ? `sn-forge-alert ${toneClass} ${className}`
    : `sn-forge-alert ${toneClass}`

  return (
    <div
      className={classes}
      role={tone === "error" ? "alert" : "status"}
      data-testid={testId ?? `forge-notice-${tone}`}
    >
      <span className="sn-forge-alert-text">{message}</span>
      {(action || onDismiss) && (
        <div className="sn-forge-alert-actions">
          {action}
          {onDismiss && (
            <button
              type="button"
              className="sn-forge-alert-dismiss"
              aria-label={dismissLabel ?? (tone === "error" ? "关闭错误提示" : "关闭提示")}
              onClick={onDismiss}
              data-testid="forge-notice-dismiss"
            >
              <IconClose size={14} />
            </button>
          )}
        </div>
      )}
    </div>
  )
}
