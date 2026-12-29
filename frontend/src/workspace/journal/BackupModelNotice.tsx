import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react"
import { createPortal } from "react-dom"

export const BACKUP_NOTICE_AUTO_DISMISS_MS = 3000

export interface UseBackupNoticeAutoDismissOptions {
  /** Whether any notice condition is active (pure backup or persistent attachment). */
  active: boolean
  /** True when pending image attachment helper or visual review consent is present. */
  persistent: boolean
  /** Changes whenever conversation, primary model, web toggle, or backup recipient changes. */
  triggerKey: string
  /** Countdown duration in milliseconds (default 3000ms). */
  durationMs?: number
}

export interface BackupNoticeAutoDismissState {
  visible: boolean
  dismissed: boolean
  paused: boolean
  /** Increments on each fresh countdown start (used to restart CSS progress bar). */
  runId: number
  dismiss: () => void
  pause: () => void
  resume: () => void
}

/**
 * Lifecycle-safe 3s auto-dismiss controller for the pure backup-model composer notice.
 * - Only runs a timer when `active && !persistent`.
 * - Cancels timer immediately and stays permanently visible whenever `persistent` is true.
 * - Pauses on hover/focus and resumes with exact remaining time on leave/blur.
 * - Cleans up timers on conversation switch, trigger change, or unmount.
 */
export function useBackupNoticeAutoDismiss({
  active,
  persistent,
  triggerKey,
  durationMs = BACKUP_NOTICE_AUTO_DISMISS_MS,
}: UseBackupNoticeAutoDismissOptions): BackupNoticeAutoDismissState {
  const [dismissed, setDismissed] = useState(false)
  const [paused, setPaused] = useState(false)
  const [runId, setRunId] = useState(0)

  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const remainingRef = useRef<number>(durationMs)
  const startedAtRef = useRef<number | null>(null)

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current)
      timerRef.current = null
    }
    startedAtRef.current = null
  }, [])

  // Reset state whenever active/persistent/triggerKey changes
  useEffect(() => {
    clearTimer()
    if (!active) {
      setDismissed(false)
      setPaused(false)
      remainingRef.current = durationMs
      return
    }
    if (persistent) {
      // Persistent attachment or visual review notice cancels any countdown & stays visible
      setDismissed(false)
      setPaused(false)
      remainingRef.current = durationMs
      return
    }
    // Pure backup notice: show fresh for durationMs
    setDismissed(false)
    setPaused(false)
    remainingRef.current = durationMs
    setRunId((n) => n + 1)
  }, [active, persistent, triggerKey, durationMs, clearTimer])

  // Drive timeout whenever running (active && !persistent && !dismissed && !paused)
  useEffect(() => {
    clearTimer()
    if (!active || persistent || dismissed || paused) return

    const waitMs = Math.max(0, remainingRef.current)
    if (waitMs <= 0) {
      setDismissed(true)
      return
    }

    startedAtRef.current = Date.now()
    timerRef.current = setTimeout(() => {
      timerRef.current = null
      startedAtRef.current = null
      remainingRef.current = 0
      setDismissed(true)
    }, waitMs)

    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current)
        timerRef.current = null
      }
      if (startedAtRef.current !== null) {
        const elapsed = Math.max(0, Date.now() - startedAtRef.current)
        remainingRef.current = Math.max(0, remainingRef.current - elapsed)
        startedAtRef.current = null
      }
    }
  }, [active, persistent, dismissed, paused, runId, clearTimer])

  // Ensure unmount cleans up any pending timer
  useEffect(() => clearTimer, [clearTimer])

  const dismiss = useCallback(() => {
    if (persistent) return
    clearTimer()
    remainingRef.current = 0
    setPaused(false)
    setDismissed(true)
  }, [clearTimer, persistent])

  const pause = useCallback(() => {
    if (!active || persistent || dismissed) return
    setPaused(true)
  }, [active, persistent, dismissed])

  const resume = useCallback(() => {
    if (!active || persistent || dismissed) return
    setPaused(false)
  }, [active, persistent, dismissed])

  const visible = active && (persistent || !dismissed)

  return {
    visible,
    dismissed: active && !persistent && dismissed,
    paused,
    runId,
    dismiss,
    pause,
    resume,
  }
}

export interface BackupNoticeSlotProps {
  visible: boolean
  persistent: boolean
  paused: boolean
  runId: number
  durationMs?: number
  onDismiss: () => void
  onPause: () => void
  onResume: () => void
  children: ReactNode
}

export function BackupNoticeSlot({
  visible,
  persistent,
  paused,
  runId,
  durationMs = BACKUP_NOTICE_AUTO_DISMISS_MS,
  onDismiss,
  onPause,
  onResume,
  children,
}: BackupNoticeSlotProps) {
  return (
    <div
      className={`sn-backup-notice-slot${visible ? " is-open" : ""}${persistent ? " is-persistent" : ""}`}
      data-testid="composer-backup-notice-slot"
      data-state={visible ? "open" : "closed"}
      data-persistent={persistent ? "true" : "false"}
      aria-hidden={!visible || undefined}
    >
      <div className="sn-backup-notice-inner">
        <div
          className={`sn-journal-visual-consent sn-backup-notice-pill${persistent ? " is-persistent" : ""}${paused ? " is-paused" : ""}`}
          role={visible ? "status" : undefined}
          aria-live={visible ? "polite" : undefined}
          data-testid="composer-backup-notice"
          tabIndex={visible && !persistent ? 0 : -1}
          onMouseEnter={!persistent ? onPause : undefined}
          onMouseLeave={!persistent ? onResume : undefined}
          onFocus={!persistent ? onPause : undefined}
          onBlur={
            !persistent
              ? (event) => {
                  if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                    onResume()
                  }
                }
              : undefined
          }
        >
          <span className="sn-backup-notice-copy">{children}</span>
          {!persistent && (
            <button
              type="button"
              className="sn-backup-notice-close"
              tabIndex={visible ? 0 : -1}
              aria-label="收起备用模型提醒"
              data-testid="composer-backup-notice-close"
              onMouseDown={(event) => event.preventDefault()}
              onClick={onDismiss}
            >
              ✕
            </button>
          )}
          {!persistent && visible && (
            <span
              key={runId}
              className="sn-backup-notice-progress"
              style={
                {
                  "--sn-backup-duration": `${durationMs}ms`,
                  animationPlayState: paused ? "paused" : "running",
                } as CSSProperties
              }
              aria-hidden="true"
            />
          )}
        </div>
      </div>
    </div>
  )
}

export interface BackupModelPeekButtonProps {
  providerName: string
  modelName: string
  noticeText: string
  disabled?: boolean
}

/**
 * Compact clickable & keyboard-focusable "备" button shown next to the model pill
 * after the pure backup notice auto-collapses. Works on mobile touch, mouse, and keyboard.
 */
export function BackupModelPeekButton({
  providerName,
  modelName,
  noticeText,
  disabled = false,
}: BackupModelPeekButtonProps) {
  const popoverId = useId()
  const buttonRef = useRef<HTMLButtonElement>(null)
  const popoverRef = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [style, setStyle] = useState<CSSProperties>({ visibility: "hidden" })

  const close = useCallback((restoreFocus = false) => {
    setOpen(false)
    if (restoreFocus) {
      buttonRef.current?.focus()
    }
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    const place = () => {
      const btn = buttonRef.current
      const pop = popoverRef.current
      if (!btn || !pop) return
      const rect = btn.getBoundingClientRect()
      const barEl =
        btn.closest(".sn-composer-bar, .sn-journal-composer-actions, .sn-journal-composer-toolbar, .fusion-model") ??
        btn.parentElement
      const barRect = barEl?.getBoundingClientRect()
      const anchorTop = barRect ? Math.min(rect.top, barRect.top) : rect.top
      const anchorBottom = barRect ? Math.max(rect.bottom, barRect.bottom) : rect.bottom
      const vw = window.innerWidth || 1024
      const vh = window.innerHeight || 768
      const margin = 10
      const gap = 12
      const width = Math.min(280, vw - margin * 2)

      let left = rect.right - width
      if (left < margin) left = margin
      if (left + width > vw - margin) left = Math.max(margin, vw - margin - width)

      const spaceAbove = Math.max(0, anchorTop - gap - margin)
      const spaceBelow = Math.max(0, vh - anchorBottom - gap - margin)
      const placeAbove = spaceAbove >= 96 || spaceAbove >= spaceBelow

      if (placeAbove) {
        setStyle({
          position: "fixed",
          bottom: `${Math.round(vh - anchorTop + gap)}px`,
          left: `${Math.round(left)}px`,
          width: `${Math.round(width)}px`,
          maxHeight: `${Math.round(Math.max(80, spaceAbove))}px`,
          overflowY: "auto",
          visibility: "visible",
        })
      } else {
        setStyle({
          position: "fixed",
          top: `${Math.round(anchorBottom + gap)}px`,
          left: `${Math.round(left)}px`,
          width: `${Math.round(width)}px`,
          maxHeight: `${Math.round(Math.max(80, spaceBelow))}px`,
          overflowY: "auto",
          visibility: "visible",
        })
      }
    }
    place()
    window.addEventListener("resize", place)
    window.addEventListener("scroll", place, true)
    return () => {
      window.removeEventListener("resize", place)
      window.removeEventListener("scroll", place, true)
    }
  }, [open])

  useEffect(() => {
    if (!open) return
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (buttonRef.current?.contains(target) || popoverRef.current?.contains(target)) {
        return
      }
      close(false)
    }
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault()
        event.stopPropagation()
        close(true)
      }
    }
    document.addEventListener("pointerdown", handlePointerDown, true)
    document.addEventListener("keydown", handleKeyDown, true)
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown, true)
      document.removeEventListener("keydown", handleKeyDown, true)
    }
  }, [open, close])

  const portalHost =
    typeof document !== "undefined"
      ? buttonRef.current?.closest(".sn-workspace") ?? document.body
      : null

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        disabled={disabled}
        className="sn-composer-backup-peek"
        data-testid="composer-backup-peek"
        aria-label={`查看备用模型策略（${providerName} · ${modelName}）`}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={open ? popoverId : undefined}
        title={`备用模型：${providerName} · ${modelName}`}
        onClick={() => setOpen((prev) => !prev)}
      >
        备
      </button>
      {open &&
        portalHost &&
        createPortal(
          <div
            ref={popoverRef}
            id={popoverId}
            role="dialog"
            aria-label="备用模型策略说明"
            data-testid="composer-backup-popover"
            className="sn-composer-backup-popover"
            style={style}
          >
            <strong className="sn-composer-backup-popover-title">备用模型兜底已启用</strong>
            <p className="sn-composer-backup-popover-body">
              {noticeText}开启联网搜索时不会转交备用模型。
            </p>
          </div>,
          portalHost,
        )}
    </>
  )
}
