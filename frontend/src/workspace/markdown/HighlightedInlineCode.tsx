import { memo, useEffect, useState, type CSSProperties, type ReactNode } from "react"
import { useCodePalette } from "./codePaletteContext"
import {
  getCachedShikiResult,
  highlightCodeWithPalette,
  type ShikiHighlightResult,
} from "./shikiHighlighter"

function readWorkspaceDarkMode(): boolean {
  if (typeof document === "undefined") return false
  if (document.documentElement.getAttribute("data-theme") === "dark") return true
  const ws = document.querySelector(".sn-workspace")
  return ws?.getAttribute("data-theme") === "dark"
}

export interface HighlightedInlineCodeProps {
  children?: ReactNode
  className?: string
  /** Optional explicit language override (e.g. from prose detector or preview). */
  languageOverride?: string | null
  /** Optional theme override (used by Settings live preview). */
  themeIdOverride?: string
  /** Optional inline background override (used by Settings live preview). */
  inlineBackgroundOverride?: "surface" | "theme"
  /** Mark prose-detected code span with a lighter visual treatment. */
  isProse?: boolean
}

function extractPlainText(children: ReactNode): string | null {
  if (typeof children === "string") return children
  if (typeof children === "number") return String(children)
  if (Array.isArray(children)) {
    let out = ""
    for (const part of children) {
      if (typeof part === "string" || typeof part === "number") {
        out += String(part)
      } else {
        return null
      }
    }
    return out
  }
  return null
}

export const HighlightedInlineCode = memo(function HighlightedInlineCode({
  children,
  className,
  languageOverride,
  themeIdOverride,
  inlineBackgroundOverride,
  isProse = false,
}: HighlightedInlineCodeProps) {
  const palette = useCodePalette()
  const rawText = extractPlainText(children)

  const effectiveLang =
    languageOverride !== undefined
      ? languageOverride
      : palette.inlineEnabled
        ? palette.courseLanguage
        : null
  const effectiveThemeId = themeIdOverride ?? palette.themeId
  const effectiveInlineBg = inlineBackgroundOverride ?? palette.inlineBackground

  const shouldRunShiki = Boolean(
    rawText &&
      rawText.trim().length > 0 &&
      rawText.length <= 240 &&
      (effectiveLang || (palette.enabled && palette.globalPaletteOnly && themeIdOverride === undefined)),
  )

  const cacheLang = effectiveLang ?? "text"
  const [result, setResult] = useState<ShikiHighlightResult | null>(() =>
    shouldRunShiki && rawText ? getCachedShikiResult(rawText, cacheLang, effectiveThemeId) : null,
  )

  useEffect(() => {
    if (!shouldRunShiki || !rawText) {
      setResult(null)
      return
    }
    const hit = getCachedShikiResult(rawText, cacheLang, effectiveThemeId)
    if (hit) {
      setResult(hit)
      return
    }
    let cancelled = false
    void highlightCodeWithPalette(rawText, effectiveLang, effectiveThemeId)
      .then((res) => {
        if (!cancelled) setResult(res)
      })
      .catch(() => {
        if (!cancelled) setResult(null)
      })
    return () => {
      cancelled = true
    }
  }, [shouldRunShiki, rawText, cacheLang, effectiveLang, effectiveThemeId])

  if (!result || !rawText) {
    return (
      <code className={[className, isProse ? "sn-inline-code-prose" : ""].filter(Boolean).join(" ") || undefined}>
        {children}
      </code>
    )
  }

  const workspaceDark = readWorkspaceDarkMode()
  const useThemeBg =
    effectiveInlineBg === "theme" || result.themeDark !== workspaceDark
  const style: CSSProperties | undefined = useThemeBg
    ? {
        backgroundColor: result.bg,
        color: result.fg,
        borderColor: result.themeDark
          ? "rgba(255, 255, 255, 0.14)"
          : "rgba(15, 23, 42, 0.12)",
      }
    : undefined

  const firstLine = result.lines[0] ?? []
  const mergedClass = [
    className,
    "sn-cp-inline-code",
    useThemeBg ? "is-theme-bg" : "is-surface-bg",
    isProse ? "sn-inline-code-prose" : "",
  ]
    .filter(Boolean)
    .join(" ")

  return (
    <code
      className={mergedClass}
      style={style}
      data-cp-lang={effectiveLang ?? "palette"}
      data-cp-theme={result.themeId}
    >
      {firstLine.map((tok, idx) => (
        <span
          key={idx}
          style={{
            color: tok.color,
            fontStyle: tok.fontStyle && tok.fontStyle & 1 ? "italic" : undefined,
            fontWeight: tok.fontStyle && tok.fontStyle & 2 ? 600 : undefined,
            textDecoration: tok.fontStyle && tok.fontStyle & 4 ? "underline" : undefined,
          }}
        >
          {tok.content}
        </span>
      ))}
    </code>
  )
})
