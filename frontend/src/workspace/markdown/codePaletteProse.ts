/**
 * Conservative unquoted exercise-code detector adapted from Tillerion/obsidian-code-palette (MIT License).
 * Only invoked when a programming course explicitly opts into prose exercise-code detection.
 */
import { canonicalCodeLanguage } from "./codePaletteCatalog"

export interface ProseCodeRange {
  from: number
  to: number
}

const CALL_LANGUAGES = new Set([
  "python",
  "c",
  "cpp",
  "java",
  "csharp",
  "javascript",
  "typescript",
  "tsx",
  "go",
  "rust",
  "kotlin",
  "swift",
  "php",
  "ruby",
])

const SQL_INLINE_RE =
  /\b(?:SELECT\s+(?!is\b|means\b)\S[^，。！？；\n]{2,120}|INSERT\s+INTO\s+\w+[^，。！？；\n]{0,100}|UPDATE\s+\w+\s+SET\s+\S[^，。！？；\n]{0,100}|DELETE\s+FROM\s+\w+[^，。！？；\n]{0,100}|CREATE\s+TABLE\s+\w+[^，。！？；\n]{0,100})/gi

function findFunctionCalls(text: string): ProseCodeRange[] {
  const found: ProseCodeRange[] = []
  const re = /(?<![A-Za-z0-9_])[A-Za-z_][\w]*(?:(?:\.|::|->)[A-Za-z_]\w*)*\s*\(/g
  for (const match of text.matchAll(re)) {
    const start = match.index ?? 0
    if (found.length && found[found.length - 1].to > start) continue
    // Avoid URLs or plain English parenthetical words preceded by spaces inside pure English prose
    const before = text.slice(Math.max(0, start - 8), start)
    if (/https?:\/\/|www\.$/i.test(before)) continue
    let depth = 0
    let quote = ""
    let escape = false
    for (let i = start + match[0].length - 1; i < Math.min(text.length, start + 240); i += 1) {
      const ch = text[i]
      if (quote) {
        if (escape) escape = false
        else if (ch === "\\") escape = true
        else if (ch === quote) quote = ""
      } else if (ch === '"' || ch === "'") {
        quote = ch
      } else if (ch === "(") {
        depth += 1
      } else if (ch === ")" && --depth === 0) {
        const snippet = text.slice(start, i + 1)
        // Require either a dot/method chain, keyword-like identifier, quote, bracket, or operator inside parens
        // so normal English phrases like "value (see below)" are never misdetected.
        const hasDot = /(?:\.|::|->)/.test(match[0])
        const inside = text.slice(start + match[0].length, i).trim()
        const looksCode =
          hasDot ||
          inside === "" ||
          /['"()\[\]{}=:+*/%,0-9]/.test(inside) ||
          /^[A-Za-z_]\w*$/.test(inside)
        if (looksCode && snippet.length >= 3) {
          found.push({ from: start, to: i + 1 })
        }
        break
      } else if (/[\u3400-\u9fff，。！？；]/.test(ch)) {
        break
      }
    }
  }
  return found
}

function findIndexOrSliceAccess(text: string): ProseCodeRange[] {
  const found: ProseCodeRange[] = []
  const re = /(?<![A-Za-z0-9_])[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\[[^\s\u3400-\u9fff\]]{1,48}\]/g
  for (const match of text.matchAll(re)) {
    const start = match.index ?? 0
    found.push({ from: start, to: start + match[0].length })
  }
  return found
}

/**
 * Detect conservative unquoted inline code ranges (function calls, slicing/indexing, SQL clauses)
 * inside plain prose for a course with an explicitly chosen programming language.
 */
export function detectInlineProseCodeRanges(text: string, language: string): ProseCodeRange[] {
  const lang = canonicalCodeLanguage(language)
  if (!lang || !text || text.length < 3 || text.length > 4000) return []
  if (/https?:\/\//i.test(text) && !/\s/.test(text)) return []

  const raw: ProseCodeRange[] = []
  if (lang === "sql") {
    for (const m of text.matchAll(SQL_INLINE_RE)) {
      const start = m.index ?? 0
      raw.push({ from: start, to: start + m[0].trimEnd().length })
    }
  } else if (CALL_LANGUAGES.has(lang)) {
    raw.push(...findFunctionCalls(text))
    raw.push(...findIndexOrSliceAccess(text))
  }

  if (raw.length === 0) return []
  raw.sort((a, b) => a.from - b.from || b.to - a.to)
  const merged: ProseCodeRange[] = []
  for (const item of raw) {
    const prev = merged[merged.length - 1]
    if (!prev || item.from >= prev.to) {
      merged.push(item)
    } else if (item.to > prev.to) {
      prev.to = item.to
    }
  }
  return merged
}
