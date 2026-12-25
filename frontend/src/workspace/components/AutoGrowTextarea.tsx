import {
  forwardRef,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  type ChangeEvent,
  type CompositionEvent,
  type KeyboardEvent,
  type TextareaHTMLAttributes,
} from "react"
import "./AutoGrowTextarea.css"

const useIsomorphicLayoutEffect =
  typeof window !== "undefined" ? useLayoutEffect : useEffect

export interface AutoGrowTextareaProps
  extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "rows" | "onSubmit"> {
  minRows?: number
  maxRows?: number
  /**
   * When false, keeps the field logically single-line (strips newlines on input/paste
   * and blocks Enter from inserting a newline) while still visually wrapping long text.
   */
  allowNewlines?: boolean
  /**
   * When true, pressing Enter (without Shift/modifiers and outside IME composition)
   * invokes `onSubmit` instead of inserting a newline. Shift+Enter still inserts a
   * newline when `allowNewlines` is true.
   */
  submitOnEnter?: boolean
  onSubmit?: () => void
}

function stripNewlines(text: string): string {
  return text.replace(/\r?\n+/g, " ")
}

function measureAndResize(
  el: HTMLTextAreaElement,
  minRows: number,
  maxRows: number,
): void {
  if (typeof window === "undefined") return
  const style = window.getComputedStyle(el)
  const fontSize = parseFloat(style.fontSize) || 14
  const parsedLineHeight = parseFloat(style.lineHeight)
  const lineHeight =
    Number.isFinite(parsedLineHeight) && parsedLineHeight > 0
      ? parsedLineHeight
      : Math.round(fontSize * 1.45)

  const paddingY =
    (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0)
  const borderY =
    (parseFloat(style.borderTopWidth) || 0) +
    (parseFloat(style.borderBottomWidth) || 0)
  const isBorderBox = style.boxSizing === "border-box"
  const chromeY = isBorderBox ? paddingY + borderY : paddingY

  const safeMinRows = Math.max(1, minRows)
  const safeMaxRows = Math.max(safeMinRows, maxRows)
  const minHeight = Math.ceil(safeMinRows * lineHeight + chromeY)
  const maxHeight = Math.ceil(safeMaxRows * lineHeight + chromeY)

  el.style.height = "auto"
  const rawScrollHeight = el.scrollHeight
  const contentHeight = isBorderBox ? rawScrollHeight + borderY : rawScrollHeight
  const clampedHeight = Math.min(maxHeight, Math.max(minHeight, contentHeight))

  el.style.height = `${clampedHeight}px`
  el.style.overflowY = contentHeight > maxHeight + 1 ? "auto" : "hidden"
}

export const AutoGrowTextarea = forwardRef<
  HTMLTextAreaElement,
  AutoGrowTextareaProps
>(function AutoGrowTextarea(
  {
    minRows = 1,
    maxRows = 4,
    allowNewlines = true,
    submitOnEnter = false,
    onSubmit,
    className,
    value,
    defaultValue,
    onChange,
    onKeyDown,
    onCompositionStart,
    onCompositionEnd,
    ...rest
  },
  forwardedRef,
) {
  const innerRef = useRef<HTMLTextAreaElement | null>(null)
  const composingRef = useRef(false)

  const setRefs = useCallback(
    (node: HTMLTextAreaElement | null) => {
      innerRef.current = node
      if (typeof forwardedRef === "function") {
        forwardedRef(node)
      } else if (forwardedRef) {
        forwardedRef.current = node
      }
    },
    [forwardedRef],
  )

  const recalc = useCallback(() => {
    const el = innerRef.current
    if (!el) return
    measureAndResize(el, minRows, maxRows)
  }, [minRows, maxRows])

  useIsomorphicLayoutEffect(() => {
    recalc()
  }, [recalc, value, defaultValue])

  useEffect(() => {
    const el = innerRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    let lastWidth = el.clientWidth
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0]
      const nextWidth = entry ? Math.round(entry.contentRect.width) : el.clientWidth
      if (nextWidth !== lastWidth) {
        lastWidth = nextWidth
        recalc()
      }
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [recalc])

  const handleCompositionStart = useCallback(
    (e: CompositionEvent<HTMLTextAreaElement>) => {
      composingRef.current = true
      onCompositionStart?.(e)
    },
    [onCompositionStart],
  )

  const handleCompositionEnd = useCallback(
    (e: CompositionEvent<HTMLTextAreaElement>) => {
      composingRef.current = false
      onCompositionEnd?.(e)
      recalc()
    },
    [onCompositionEnd, recalc],
  )

  const handleChange = useCallback(
    (e: ChangeEvent<HTMLTextAreaElement>) => {
      if (!allowNewlines && /[\r\n]/.test(e.target.value)) {
        const cleaned = stripNewlines(e.target.value)
        const start = e.target.selectionStart
        e.target.value = cleaned
        if (typeof start === "number") {
          const pos = Math.min(start, cleaned.length)
          try {
            e.target.setSelectionRange(pos, pos)
          } catch {
            // ignore in environments without selection support
          }
        }
      }
      onChange?.(e)
      recalc()
    },
    [allowNewlines, onChange, recalc],
  )

  const handleKeyDown = useCallback(
    (e: KeyboardEvent<HTMLTextAreaElement>) => {
      onKeyDown?.(e)
      if (e.defaultPrevented) return

      const isIme =
        composingRef.current ||
        e.nativeEvent.isComposing ||
        e.keyCode === 229

      if (e.key !== "Enter") return
      if (isIme) return

      if (submitOnEnter) {
        if (!e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
          e.preventDefault()
          onSubmit?.()
          return
        }
        if (!allowNewlines) {
          e.preventDefault()
        }
        return
      }

      if (!allowNewlines) {
        e.preventDefault()
      }
    },
    [allowNewlines, onKeyDown, onSubmit, submitOnEnter],
  )

  const mergedClassName = className
    ? `sn-autogrow-textarea ${className}`
    : "sn-autogrow-textarea"

  return (
    <textarea
      {...rest}
      ref={setRefs}
      rows={minRows}
      value={value}
      defaultValue={defaultValue}
      className={mergedClassName}
      onChange={handleChange}
      onKeyDown={handleKeyDown}
      onCompositionStart={handleCompositionStart}
      onCompositionEnd={handleCompositionEnd}
    />
  )
})

export default AutoGrowTextarea
