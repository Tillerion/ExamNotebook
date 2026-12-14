import { useEffect, useRef, useState } from "react"

/**
 * Animated copy button adapted from UI Moments `copy-morph`
 * (https://github.com/guanmo-ai/ui-moments, MIT License).
 */
export interface CopyMorphButtonProps {
  text?: string
  onCopy?: () => Promise<boolean | void> | boolean | void
  copied?: boolean
  label?: string
  copiedLabel?: string
  className?: string
  title?: string
  ariaLabel?: string
  disabled?: boolean
  showIcon?: boolean
  resetMs?: number
  testId?: string
}

export function CopyMorphButton({
  text,
  onCopy,
  copied: controlledCopied,
  label = "复制",
  copiedLabel = "已复制",
  className,
  title,
  ariaLabel,
  disabled = false,
  showIcon = true,
  resetMs = 1600,
  testId,
}: CopyMorphButtonProps) {
  const [internalCopied, setInternalCopied] = useState(false)
  const timerRef = useRef<number | undefined>(undefined)

  const isControlled = controlledCopied !== undefined
  const isCopied = isControlled ? controlledCopied : internalCopied

  useEffect(() => {
    return () => {
      if (timerRef.current !== undefined) window.clearTimeout(timerRef.current)
    }
  }, [])

  const handleClick = async () => {
    if (disabled) return
    let ok = true
    try {
      if (onCopy) {
        const res = await onCopy()
        if (res === false) ok = false
      } else if (text !== undefined && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
      }
    } catch {
      ok = false
    }
    if (!ok || isControlled) return
    setInternalCopied(true)
    if (timerRef.current !== undefined) window.clearTimeout(timerRef.current)
    timerRef.current = window.setTimeout(() => {
      setInternalCopied(false)
      timerRef.current = undefined
    }, resetMs)
  }

  return (
    <button
      type="button"
      className={`sn-copy-morph${className ? ` ${className}` : ""}`}
      data-copied={isCopied ? "true" : undefined}
      data-testid={testId}
      disabled={disabled}
      title={title ?? (isCopied ? copiedLabel : label)}
      aria-label={ariaLabel ?? (isCopied ? copiedLabel : label)}
      onClick={() => void handleClick()}
    >
      {showIcon && (
        <span className="sn-copy-morph-icon" aria-hidden="true">
          <svg className="sn-copy-clip" viewBox="0 0 20 20">
            <rect x="6.5" y="6.5" width="10" height="10" rx="2.5" />
            <path d="M13.5 6.5V5a1.5 1.5 0 0 0-1.5-1.5H5A1.5 1.5 0 0 0 3.5 5v7A1.5 1.5 0 0 0 5 13.5h1.5" />
          </svg>
          <svg className="sn-copy-check" viewBox="0 0 20 20">
            <path d="M4.5 10.5l3.5 3.5 7.5-8" />
          </svg>
        </span>
      )}
      <span className="sn-copy-morph-swap">
        <span>{label}</span>
        <span aria-hidden="true">{copiedLabel}</span>
      </span>
    </button>
  )
}
