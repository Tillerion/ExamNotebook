import { useEffect, useMemo, useState, type CSSProperties } from "react"
import { CopyMorphButton } from "../motion"
import { FUNCTIONAL_LANGUAGES } from "./codePaletteCatalog"
import { useCodePalette } from "./codePaletteContext"
import {
  getCachedShikiResult,
  highlightCodeWithPalette,
  resolveShikiLanguage,
  type ShikiHighlightResult,
} from "./shikiHighlighter"

import {WideViewer} from "../WideViewer"
import {WideTools} from "../WideTools"

export interface CodeBlockViewProps {
  code: string
  language?: string
  themeIdOverride?: string
  blockBackgroundOverride?: boolean
}

interface HighlightToken {
  type: "plain" | "keyword" | "string" | "comment" | "number" | "func"
  text: string
}

const KEYWORD_SETS: Record<string, ReadonlySet<string>> = {
  python: new Set([
    "def", "class", "return", "if", "elif", "else", "for", "while", "in", "not",
    "and", "or", "import", "from", "as", "try", "except", "finally", "with",
    "lambda", "yield", "async", "await", "True", "False", "None", "pass", "break", "continue",
  ]),
  js: new Set([
    "function", "const", "let", "var", "return", "if", "else", "for", "while",
    "import", "export", "from", "default", "class", "new", "try", "catch", "finally",
    "async", "await", "true", "false", "null", "undefined", "type", "interface", "extends",
  ]),
  c_like: new Set([
    "int", "long", "double", "float", "char", "void", "bool", "boolean", "auto", "const",
    "static", "struct", "class", "public", "private", "protected", "return", "if", "else",
    "for", "while", "switch", "case", "break", "continue", "namespace", "using", "template",
    "include", "define", "nullptr", "true", "false", "new", "delete", "virtual", "override",
  ]),
  sql: new Set([
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "ON", "GROUP",
    "BY", "ORDER", "ASC", "DESC", "LIMIT", "INSERT", "INTO", "VALUES", "UPDATE",
    "SET", "DELETE", "CREATE", "TABLE", "AS", "AND", "OR", "NOT", "NULL", "COUNT", "SUM", "AVG",
  ]),
  bash: new Set([
    "if", "then", "else", "fi", "for", "do", "done", "echo", "cd", "export", "set", "return",
  ]),
}

function normalizeLanguage(raw?: string): { key: string; label: string; shikiLang: string | null } {
  const cleaned = (raw ?? "").trim().toLowerCase()
  const resolved = resolveShikiLanguage(raw)
  if (!cleaned) return { key: "plain", label: "代码", shikiLang: null }
  if (cleaned === "py" || cleaned === "python") {
    return { key: "python", label: "Python", shikiLang: "python" }
  }
  if (["ts", "tsx", "typescript"].includes(cleaned)) {
    return { key: "js", label: resolved.label, shikiLang: resolved.shikiLang }
  }
  if (["js", "jsx", "javascript"].includes(cleaned)) {
    return { key: "js", label: resolved.label, shikiLang: resolved.shikiLang }
  }
  if (["c", "h", "cpp", "c++", "cc", "cxx", "hpp", "java", "go", "rust", "rs"].includes(cleaned)) {
    return { key: "c_like", label: resolved.label, shikiLang: resolved.shikiLang }
  }
  if (["sql", "sqlite", "mysql", "postgres"].includes(cleaned)) {
    return { key: "sql", label: "SQL", shikiLang: "sql" }
  }
  if (cleaned === "json" || cleaned === "jsonc") {
    return { key: "json", label: "JSON", shikiLang: "json" }
  }
  if (["sh", "bash", "zsh", "shell", "powershell", "ps1"].includes(cleaned)) {
    return { key: "bash", label: resolved.label, shikiLang: "bash" }
  }
  if (cleaned === "tex" || cleaned === "latex") {
    return { key: "plain", label: "LaTeX", shikiLang: "latex" }
  }
  return { key: resolved.shikiLang ?? "plain", label: resolved.label, shikiLang: resolved.shikiLang }
}

const TOKEN_RE =
  /(#[^\n]*|\/\/[^\n]*|--[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g

export function tokenizeCodeLine(line: string, langKey: string): HighlightToken[] {
  if (langKey === "plain" || !line) {
    return [{ type: "plain", text: line }]
  }
  const keywords = KEYWORD_SETS[langKey]
  const tokens: HighlightToken[] = []
  let lastIdx = 0
  TOKEN_RE.lastIndex = 0
  let match: RegExpExecArray | null

  while ((match = TOKEN_RE.exec(line)) !== null) {
    const val = match[0]
    if (match.index > lastIdx) {
      tokens.push({ type: "plain", text: line.slice(lastIdx, match.index) })
    }
    if (
      (val.startsWith("#") && (langKey === "python" || langKey === "bash")) ||
      (val.startsWith("//") && (langKey === "js" || langKey === "c_like")) ||
      (val.startsWith("--") && langKey === "sql")
    ) {
      tokens.push({ type: "comment", text: val })
    } else if (val.startsWith('"') || val.startsWith("'")) {
      tokens.push({ type: "string", text: val })
    } else if (/^\d/.test(val)) {
      tokens.push({ type: "number", text: val })
    } else if (langKey === "sql" && keywords?.has(val.toUpperCase())) {
      tokens.push({ type: "keyword", text: val })
    } else if (keywords?.has(val)) {
      tokens.push({ type: "keyword", text: val })
    } else if (
      line[match.index + val.length] === "(" &&
      (langKey === "python" || langKey === "js" || langKey === "c_like")
    ) {
      tokens.push({ type: "func", text: val })
    } else {
      tokens.push({ type: "plain", text: val })
    }
    lastIdx = match.index + val.length
  }

  if (lastIdx < line.length) {
    tokens.push({ type: "plain", text: line.slice(lastIdx) })
  }
  return tokens
}

function readWorkspaceDarkMode(): boolean {
  if (typeof document === "undefined") return false
  if (document.documentElement.getAttribute("data-theme") === "dark") return true
  const ws = document.querySelector(".sn-workspace")
  return ws?.getAttribute("data-theme") === "dark"
}

function useDocumentDarkMode(): boolean {
  const [isDark, setIsDark] = useState<boolean>(() => readWorkspaceDarkMode())

  useEffect(() => {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return
    const sync = () => setIsDark(readWorkspaceDarkMode())
    sync()
    const observer = new MutationObserver(sync)
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    })
    const ws = document.querySelector(".sn-workspace")
    if (ws) {
      observer.observe(ws, { attributes: true, attributeFilter: ["data-theme"] })
    }
    return () => observer.disconnect()
  }, [])

  return isDark
}

const COLLAPSE_THRESHOLD_LINES = 18
const PREVIEW_COLLAPSED_LINES = 10

export function CodeBlockView({
  code,
  language,
  themeIdOverride,
  blockBackgroundOverride,
}: CodeBlockViewProps) {
  const palette = useCodePalette()
  const rawFenceLang = (language ?? "").trim().toLowerCase()
  const isFunctional = rawFenceLang ? FUNCTIONAL_LANGUAGES.has(rawFenceLang) : false
  const effectiveRawLang = useMemo(() => {
    if (isFunctional) return rawFenceLang
    if (palette.enabled && palette.courseLanguage) {
      if (!rawFenceLang) return palette.courseLanguage
      if (palette.existingCodePolicy === "replace") return palette.courseLanguage
    }
    return rawFenceLang
  }, [isFunctional, palette.courseLanguage, palette.enabled, palette.existingCodePolicy, rawFenceLang])

  const { key: langKey, label: langLabel, shikiLang } = useMemo(
    () => normalizeLanguage(effectiveRawLang),
    [effectiveRawLang],
  )
  const trimmedCode = useMemo(() => code.replace(/\n$/, ""), [code])
  const lines = useMemo(() => trimmedCode.split("\n"), [trimmedCode])
  const isLong = lines.length >= COLLAPSE_THRESHOLD_LINES
  const [collapsed, setCollapsed] = useState(isLong)
  const [copied, setCopied] = useState(false)
  const isDark = useDocumentDarkMode()
  const effectiveThemeId = themeIdOverride ?? (palette.enabled ? palette.themeId : isDark ? "github-dark" : "github-light")
  const useBlockBg = blockBackgroundOverride ?? (palette.enabled ? palette.blockBackground : false)
  const shouldUseShiki = Boolean(
    shikiLang || (palette.enabled && palette.globalPaletteOnly && !isFunctional),
  )
  const cacheLangKey = shikiLang ?? "text"
  const [shikiResult, setShikiResult] = useState<ShikiHighlightResult | null>(() =>
    shouldUseShiki ? getCachedShikiResult(trimmedCode, cacheLangKey, effectiveThemeId) : null,
  )

  useEffect(() => {
    if (!shouldUseShiki) {
      setShikiResult(null)
      return
    }
    const cached = getCachedShikiResult(trimmedCode, cacheLangKey, effectiveThemeId)
    if (cached) {
      setShikiResult(cached)
      return
    }
    let cancelled = false
    void highlightCodeWithPalette(trimmedCode, shikiLang, effectiveThemeId)
      .then((res) => {
        if (!cancelled) setShikiResult(res)
      })
      .catch(() => {
        if (!cancelled) setShikiResult(null)
      })
    return () => {
      cancelled = true
    }
  }, [trimmedCode, shouldUseShiki, shikiLang, cacheLangKey, effectiveThemeId])

  const visibleCount = collapsed ? PREVIEW_COLLAPSED_LINES : lines.length
  const visibleLines = lines.slice(0, visibleCount)
  const visibleShikiLines = shikiResult ? shikiResult.lines.slice(0, visibleCount) : null
  const applyThemeSurface = Boolean(
    shikiResult && (useBlockBg || shikiResult.themeDark !== isDark),
  )
  const preStyle: CSSProperties | undefined = applyThemeSurface
    ? {
        backgroundColor: shikiResult?.bg,
        color: shikiResult?.fg,
      }
    : undefined

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      // Ignore clipboard failures in restricted environments
    }
  }

  return (
    <div
      className="sn-code-block"
      data-code-lang={langKey}
      data-code-shiki={visibleShikiLines ? "ready" : "fallback"}
      data-code-collapsed={collapsed ? "true" : "false"}
    >
      <div className="sn-code-block-head">
        <span className="sn-code-block-lang sn-mono">
          {langLabel}
          {lines.length > 1 ? ` · ${lines.length} 行` : ""}
        </span>
        <div className="sn-code-block-actions">

          {lines.length >= 10 && (
            <button
              type="button"
              className="sn-code-action-btn"
              aria-expanded={!collapsed}
              onClick={() => setCollapsed((c) => !c)}
            >
              {collapsed ? `展开全部 (${lines.length} 行)` : "折叠代码"}
            </button>
          )}
          <CopyMorphButton
            className="sn-code-action-btn"
            label="复制代码"
            copiedLabel="已复制"
            copied={copied}
            onCopy={handleCopy}
          />
        </div>
      </div>

      <WideTools><WideViewer name="代码"><pre><code>{code}</code></pre></WideViewer></WideTools>
      <pre
        className={`sn-code-block-pre${applyThemeSurface ? " has-theme-surface" : ""}`}
        style={preStyle}
      >
        <code>
          {visibleShikiLines
            ? visibleShikiLines.map((lineTokens, lineIdx) => (
                <span key={lineIdx} className="sn-code-line">
                  {lineTokens.map((tok, tokIdx) => (
                    <span
                      key={tokIdx}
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
                  {lineIdx < visibleShikiLines.length - 1 ? "\n" : ""}
                </span>
              ))
            : visibleLines.map((line, lineIdx) => (
                <span key={lineIdx} className="sn-code-line">
                  {tokenizeCodeLine(line, langKey).map((tok, tokIdx) =>
                    tok.type === "plain" ? (
                      tok.text
                    ) : (
                      <span key={tokIdx} className={`sn-tok-${tok.type}`}>
                        {tok.text}
                      </span>
                    ),
                  )}
                  {lineIdx < visibleLines.length - 1 ? "\n" : ""}
                </span>
              ))}
        </code>
      </pre>

      {collapsed && (
        <button
          type="button"
          className="sn-code-expand-footer"
          onClick={() => setCollapsed(false)}
        >
          已折叠其余 {lines.length - PREVIEW_COLLAPSED_LINES} 行，点击展开
        </button>
      )}
    </div>
  )
}
