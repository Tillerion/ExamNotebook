export const SUPPORTED_MATH_ENVIRONMENTS: ReadonlySet<string> = new Set([
  "aligned",
  "align",
  "align*",
  "alignedat",
  "alignedat*",
  "gather",
  "gather*",
  "gathered",
  "equation",
  "equation*",
  "cases",
  "dcases",
  "rcases",
  "matrix",
  "pmatrix",
  "bmatrix",
  "Bmatrix",
  "vmatrix",
  "Vmatrix",
  "smallmatrix",
  "array",
  "split",
  "eqnarray",
  "eqnarray*",
  "CD",
  "subarray",
  "multlined",
])

export type MarkdownMathSegment =
  | { kind: "markdown"; value: string }
  | { kind: "display-math"; expression: string; raw: string }

export interface InlineMathToken {
  id: string
  expression: string
  raw: string
  displayMode: boolean
}

export type PlainMathSegment =
  | { kind: "text"; value: string }
  | { kind: "math"; expression: string; raw: string; displayMode: boolean }

const QUOTE_PREFIX_RE = /^(?: {0,3}>[ \t]?)+/
const ATX_HEADING_RE = /^#{1,6}(?:[ \t]|$)/
const LIST_MARKER_RE = /^([-+*]|\d{1,9}[.)])(?:([ \t]+)|$)/
const MAX_MATH_CHARS = 8192
const BEGIN_ENV_RE = /^\\begin\{([a-zA-Z]+\*?)\}/
const EXPLICIT_CURRENCY_ONLY_RE =
  /^\d[\d,]*(?:\.\d+)?\s*(?:万|亿|千|百|元|美元|人民币|USD|CNY|RMB|EUR|GBP)$/i
const COMMA_GROUPED_NUMBER_RE = /^\d{1,3}(?:,\d{3})+(?:\.\d+)?$/
const BARE_NUMERIC_RE = /^[+-]?\d+(?:\.\d+)?$/
const PRECEDING_CURRENCY_CUE_RE =
  /(?:单价|售价|价格|成本|预算|支出|毛利|利润|报价|金额|美元|美金|人民币|费用|收入|总价|价值|price|cost|usd|budget|revenue|worth)\s*[:：=]?\s*$/i
const CURRENCY_LEADING_PROSE_RE =
  /^\d[\d,]*(?:\.\d+)?(?:\s*(?:万|亿|千|百|元|美元|人民币|USD|CNY|RMB|EUR|GBP|dollars?|cents?|per|to|and|or|each|of|in|for))?(?:[\s,，。；;：:、（）()—–-]|[\u4e00-\u9fff])/i
const HAS_MATH_SIGNAL_RE = /[=<>^_\\/*+{}[\]|]|\\|\b[a-zA-Z]\b/

interface MarkdownLineInfo {
  code: false | "indented" | "fenced"
  inList: boolean
}

function measureIndent(text: string): { columns: number; index: number } {
  let columns = 0
  let index = 0
  while (index < text.length) {
    const ch = text[index]
    if (ch === " ") {
      columns += 1
      index += 1
    } else if (ch === "\t") {
      columns += 4 - (columns % 4)
      index += 1
    } else {
      break
    }
  }
  return { columns, index }
}

function findThematicBreakSuffix(text: string) {
  let index = text.length - 1
  while (text[index] === " " || text[index] === "\t") index -= 1
  const marker = text[index]
  if (marker !== "-" && marker !== "*" && marker !== "_") return null
  let count = 0
  let lastStart = -1
  for (; index >= 0; index -= 1) {
    const ch = text[index]
    if (ch === marker) {
      count += 1
      if (count === 3) lastStart = index
    } else if (ch !== " " && ch !== "\t") {
      break
    }
  }
  return lastStart < 0 ? null : { marker, start: index + 1, lastStart }
}

function countPrecedingBackslashes(text: string, index: number): number {
  let count = 0
  for (let i = index - 1; i >= 0 && text[i] === "\\"; i -= 1) {
    count += 1
  }
  return count
}

function isEscaped(text: string, index: number): boolean {
  return countPrecedingBackslashes(text, index) % 2 === 1
}

function isClosingFence(
  line: string,
  fenceChar: string,
  fenceLen: number,
): boolean {
  const match = line.match(/^[ ]{0,3}(`{3,}|~{3,})[ \t]*$/)
  if (!match) return false
  const marker = match[1]
  return marker[0] === fenceChar && marker.length >= fenceLen
}

/**
 * Track CommonMark blockquote, list-item nesting, fenced code, and indented code
 * boundaries in a single linear pass so 4-space/8-space/tab nested list items are
 * never misclassified as indented code while real indented/fenced code stays intact.
 */
function classifyMarkdownLines(lines: readonly string[]): MarkdownLineInfo[] {
  let fence:
    | { marker: string; quote: number; containerIndent: number }
    | undefined
  let listStack: { contentIndent: number; quote: number }[] = []
  let inParagraph = false
  let prevQuote = 0

  return lines.map((line) => {
    const prefix = line.match(QUOTE_PREFIX_RE)?.[0] ?? ""
    const quote = prefix.replace(/[^>]/g, "").length
    const body = line.slice(prefix.length)

    if (quote < prevQuote) {
      listStack = listStack.filter((frame) => frame.quote <= quote)
      inParagraph = false
    } else if (quote > prevQuote) {
      inParagraph = false
    }
    prevQuote = quote

    if (fence && quote !== fence.quote) {
      fence = undefined
      inParagraph = false
    }

    const { columns: indentCols, index: contentStart } = measureIndent(body)
    const rest = body.slice(contentStart)

    if (fence) {
      if (
        indentCols <= fence.containerIndent + 3 &&
        isClosingFence(rest, fence.marker[0], fence.marker.length)
      ) {
        fence = undefined
      }
      inParagraph = false
      return {
        code: "fenced",
        inList: listStack.some((frame) => frame.quote === quote),
      }
    }

    if (rest.length === 0) {
      inParagraph = false
      return {
        code: false,
        inList: listStack.some((frame) => frame.quote === quote),
      }
    }

    while (listStack.length > 0) {
      const top = listStack[listStack.length - 1]
      if (top.quote !== quote) break
      if (indentCols < top.contentIndent) {
        listStack.pop()
      } else {
        break
      }
    }

    let containerIndent = 0
    if (
      listStack.length > 0 &&
      listStack[listStack.length - 1].quote === quote
    ) {
      containerIndent = listStack[listStack.length - 1].contentIndent
    }

    if (indentCols - containerIndent >= 4 && !inParagraph) {
      return {
        code: "indented",
        inList: listStack.some((frame) => frame.quote === quote),
      }
    }

    let cursorCol = indentCols
    let cursorIdx = contentStart
    const rule = findThematicBreakSuffix(body)
    const isThematicBreakAt = (index: number) =>
      rule && index >= rule.start && index <= rule.lastStart && body[index] === rule.marker

    while (cursorIdx < body.length) {
      const slice = body.slice(cursorIdx)
      if (isThematicBreakAt(cursorIdx)) {
        break
      }
      const markerMatch = slice.match(LIST_MARKER_RE)
      if (!markerMatch || cursorCol - containerIndent >= 4) {
        break
      }
      const marker = markerMatch[1]
      const ws = markerMatch[2] ?? ""
      const afterMarkerCol = cursorCol + marker.length
      let wsCols = 0
      let col = afterMarkerCol
      for (let k = 0; k < ws.length; k += 1) {
        if (ws[k] === "\t") {
          const advance = 4 - (col % 4)
          wsCols += advance
          col += advance
        } else {
          wsCols += 1
          col += 1
        }
      }
      const afterWsIdx = cursorIdx + marker.length + ws.length
      if (afterWsIdx >= body.length) {
        const nextIndent = afterMarkerCol + 1
        listStack.push({ contentIndent: nextIndent, quote })
        containerIndent = nextIndent
        cursorCol = nextIndent
        cursorIdx = body.length
        inParagraph = false
        break
      }
      if (wsCols >= 5) {
        const nextIndent = afterMarkerCol + 1
        listStack.push({ contentIndent: nextIndent, quote })
        inParagraph = false
        return { code: "indented", inList: true }
      }
      const nextIndent = afterMarkerCol + Math.max(1, wsCols)
      listStack.push({ contentIndent: nextIndent, quote })
      containerIndent = nextIndent
      cursorCol = nextIndent
      cursorIdx = afterWsIdx
      inParagraph = false
    }

    const finalRest = body.slice(cursorIdx)
    const inListNow = listStack.some((frame) => frame.quote === quote)

    if (finalRest.length === 0) {
      inParagraph = false
      return { code: false, inList: inListNow }
    }

    if (cursorCol - containerIndent <= 3) {
      const opening = finalRest.match(/^(`{3,}|~{3,})/)
      if (opening) {
        const marker = opening[1]
        if (
          !(marker[0] === "`" && finalRest.slice(marker.length).includes("`"))
        ) {
          fence = { marker, quote, containerIndent }
          inParagraph = false
          return { code: "fenced", inList: inListNow }
        }
      }
    }

    if (isThematicBreakAt(cursorIdx) || ATX_HEADING_RE.test(finalRest)) {
      inParagraph = false
      return { code: false, inList: inListNow }
    }

    inParagraph = true
    return { code: false, inList: inListNow }
  })
}

function countEnvTokens(line: string, envName: string): {
  opens: number
  closes: number
  lastCloseEnd: number
} {
  const escaped = envName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
  const tokenRe = new RegExp(`\\\\(begin|end)\\{${escaped}\\}`, "g")
  let opens = 0
  let closes = 0
  let lastCloseEnd = -1
  let match: RegExpExecArray | null
  while ((match = tokenRe.exec(line)) !== null) {
    if (isEscaped(line, match.index)) continue
    if (match[1] === "begin") {
      opens += 1
    } else {
      closes += 1
      lastCloseEnd = match.index + match[0].length
    }
  }
  return { opens, closes, lastCloseEnd }
}

function hasInternalUnescaped(text: string, delimiter: string): boolean {
  let idx = text.indexOf(delimiter)
  while (idx !== -1) {
    if (!isEscaped(text, idx)) return true
    idx = text.indexOf(delimiter, idx + delimiter.length)
  }
  return false
}

function endsWithUnescaped(text: string, delimiter: string): boolean {
  if (!text.endsWith(delimiter)) return false
  return !isEscaped(text, text.length - delimiter.length)
}

/**
 * Split Markdown (or text) into top-level markdown segments and standalone display-math
 * blocks while keeping fenced code blocks completely untouched.
 */
export function splitMarkdownMathSegments(source: string): MarkdownMathSegment[] {
  const normalized = source.replace(/\r\n/g, "\n").replace(/\r/g, "\n")
  const lines = normalized.split("\n")
  const lineInfos = classifyMarkdownLines(lines)
  const segments: MarkdownMathSegment[] = []
  let mdLines: string[] = []
  let lookahead = Math.max(MAX_MATH_CHARS, normalized.length * 4)

  const flushMd = () => {
    if (mdLines.length > 0) {
      segments.push({ kind: "markdown", value: mdLines.join("\n") })
      mdLines = []
    }
  }

  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()

    // Keep code lines and list-nested lines in the Markdown segment so nested list
    // indentation context is never split into orphaned indented blocks.
    if (lineInfos[i].code || lineInfos[i].inList) {
      mdLines.push(line)
      i += 1
      continue
    }

    // 1. Standalone $$ ... $$ block (single-line or multi-line)
    if (trimmed.length <= MAX_MATH_CHARS && trimmed.startsWith("$$")) {
      if (
        trimmed.length > 4 &&
        endsWithUnescaped(trimmed, "$$") &&
        !hasInternalUnescaped(trimmed.slice(2, -2), "$$")
      ) {
        const expr = trimmed.slice(2, -2).trim()
        if (expr.length > 0) {
          flushMd()
          segments.push({ kind: "display-math", expression: expr, raw: line })
          i += 1
          continue
        }
      } else if (trimmed === "$$" || !hasInternalUnescaped(trimmed.slice(2), "$$")) {
        const rawBlockLines: string[] = [line]
        const innerLines: string[] = []
        const firstInner = trimmed.slice(2)
        if (firstInner.trim().length > 0) {
          innerLines.push(firstInner)
        }
        let closedAt = -1
        let remaining = MAX_MATH_CHARS - line.length
        for (let j = i + 1; j < lines.length; j += 1) {
          const nextLine = lines[j]
          const cost = nextLine.length + 1
          if (lineInfos[j].code === "fenced" || cost > remaining || cost > lookahead) break
          remaining -= cost
          lookahead -= cost
          const nextTrimmed = nextLine.trim()
          rawBlockLines.push(nextLine)
          if (endsWithUnescaped(nextTrimmed, "$$")) {
            const beforeClose = nextTrimmed.slice(0, -2)
            if (beforeClose.trim().length > 0) {
              innerLines.push(beforeClose)
            }
            closedAt = j
            break
          }
          innerLines.push(nextLine)
        }
        if (closedAt !== -1) {
          const expr = innerLines.join("\n").trim()
          if (expr.length > 0) {
            flushMd()
            segments.push({
              kind: "display-math",
              expression: expr,
              raw: rawBlockLines.join("\n"),
            })
            i = closedAt + 1
            continue
          }
        }
      }
    }

    // 2. Standalone \[ ... \] block (single-line or multi-line)
    if (trimmed.length <= MAX_MATH_CHARS && trimmed.startsWith("\\[")) {
      if (
        trimmed.length > 4 &&
        endsWithUnescaped(trimmed, "\\]") &&
        !hasInternalUnescaped(trimmed.slice(2, -2), "\\]")
      ) {
        const expr = trimmed.slice(2, -2).trim()
        if (expr.length > 0) {
          flushMd()
          segments.push({ kind: "display-math", expression: expr, raw: line })
          i += 1
          continue
        }
      } else if (trimmed === "\\[" || !hasInternalUnescaped(trimmed.slice(2), "\\]")) {
        const rawBlockLines: string[] = [line]
        const innerLines: string[] = []
        const firstInner = trimmed.slice(2)
        if (firstInner.trim().length > 0) {
          innerLines.push(firstInner)
        }
        let closedAt = -1
        let remaining = MAX_MATH_CHARS - line.length
        for (let j = i + 1; j < lines.length; j += 1) {
          const nextLine = lines[j]
          const cost = nextLine.length + 1
          if (lineInfos[j].code === "fenced" || cost > remaining || cost > lookahead) break
          remaining -= cost
          lookahead -= cost
          const nextTrimmed = nextLine.trim()
          rawBlockLines.push(nextLine)
          if (endsWithUnescaped(nextTrimmed, "\\]")) {
            const beforeClose = nextTrimmed.slice(0, -2)
            if (beforeClose.trim().length > 0) {
              innerLines.push(beforeClose)
            }
            closedAt = j
            break
          }
          innerLines.push(nextLine)
        }
        if (closedAt !== -1) {
          const expr = innerLines.join("\n").trim()
          if (expr.length > 0) {
            flushMd()
            segments.push({
              kind: "display-math",
              expression: expr,
              raw: rawBlockLines.join("\n"),
            })
            i = closedAt + 1
            continue
          }
        }
      }
    }

    // 3. Standalone \begin{env} ... \end{env} math environment block
    const envMatch = trimmed.match(BEGIN_ENV_RE)
    if (envMatch && SUPPORTED_MATH_ENVIRONMENTS.has(envMatch[1])) {
      const envName = envMatch[1]
      let depth = 0
      const rawBlockLines: string[] = []
      let closedAt = -1
      let remaining = MAX_MATH_CHARS

      for (let j = i; j < lines.length; j += 1) {
        const candidateLine = lines[j]
        const cost = candidateLine.length + 1
        if (lineInfos[j].code === "fenced" || cost > remaining || cost > lookahead) break
        remaining -= cost
        lookahead -= cost
        const { opens, closes, lastCloseEnd } = countEnvTokens(
          candidateLine,
          envName,
        )
        depth += opens - closes
        rawBlockLines.push(candidateLine)
        if (depth === 0) {
          const trailing =
            lastCloseEnd >= 0 ? candidateLine.slice(lastCloseEnd).trim() : ""
          if (trailing.length === 0) {
            closedAt = j
          }
          break
        }
        if (depth < 0) {
          break
        }
      }

      if (closedAt !== -1) {
        const raw = rawBlockLines.join("\n")
        const expr = raw.trim()
        if (expr.length > 0) {
          flushMd()
          segments.push({ kind: "display-math", expression: expr, raw })
          i = closedAt + 1
          continue
        }
      }
    }

    mdLines.push(line)
    i += 1
  }

  flushMd()
  return segments
}

const RATIO_MATH_RE = /^\d+(?:\.\d+)?(?:\s*:\s*[a-zA-Z0-9]+)+$/
const COMPACT_NUMERIC_RANGE_RE = /^\d+(?:\.\d+)?\s*[-–]\s*[a-zA-Z0-9]+$/
// Comma-and-space separated numeric sample lists like "$6, 8, 4, 5, 12$" (never matches "$1,200$" which has no space).
const NUMERIC_LIST_MATH_RE = /^-?\d+(?:\.\d+)?(?:,\s+-?\d+(?:\.\d+)?)+$/

function isLikelyCurrencyExpression(expr: string, precedingContext = ""): boolean {
  const trimmed = expr.trim()
  if (!trimmed) return true
  // Genuine math ratios/cardinalities like "$1:1$", "$1:n$", "$2:3:5$" are never currency.
  if (RATIO_MATH_RE.test(trimmed)) {
    return false
  }
  if (NUMERIC_LIST_MATH_RE.test(trimmed) && !PRECEDING_CURRENCY_CUE_RE.test(precedingContext)) {
    return false
  }
  if (COMPACT_NUMERIC_RANGE_RE.test(trimmed) && !PRECEDING_CURRENCY_CUE_RE.test(precedingContext)) {
    return false
  }
  if (EXPLICIT_CURRENCY_ONLY_RE.test(trimmed) || COMMA_GROUPED_NUMBER_RE.test(trimmed)) {
    return true
  }
  if (BARE_NUMERIC_RE.test(trimmed)) {
    // Allow genuine inline numeric math like "$0.5$", "$-2$", "$1$" (e.g. elasticity values),
    // while keeping explicit currency phrases like "单价 $100$" literal.
    if (PRECEDING_CURRENCY_CUE_RE.test(precedingContext)) {
      return true
    }
    return false
  }

  // Distinguish currency prose like "$50，其中" or "$50 dollars and" from math like "$2P = 100$" or "$100 - 2P$".
  if (/^\d/.test(trimmed) && CURRENCY_LEADING_PROSE_RE.test(trimmed)) {
    // Allow genuine numeric math expressions like "$100 - 2P$", "$0 < x < 1$", "$3.14 \times r^2$", "$50\text{ 元}$".
    if (!HAS_MATH_SIGNAL_RE.test(trimmed)) {
      return true
    }
    // Even if there is a punctuation/letter later, reject leading currency prose like "$50，其中 y = 1"
    const firstNonNumeric = trimmed.replace(/^\d[\d,]*(?:\.\d+)?/, "")
    if (/^[ \t]*(?:万|亿|千|百|元|美元|人民币|USD|CNY|RMB|EUR|GBP)?[，。；;：:、]/.test(firstNonNumeric)) {
      return true
    }
    if (/^\s+(?:dollars?|cents?|USD|CNY|RMB|per|to|and|or|of|for|in|from|between)\b/i.test(firstNonNumeric)) {
      return true
    }
  }
  return false
}

type ScanBudget = { remaining: number }

function findInlineCodeSpanEnd(
  text: string, openStart: number, limit: number, budget: ScanBudget,
): number {
  let tickCount = 0
  while (
    openStart + tickCount < limit &&
    text[openStart + tickCount] === "`"
  ) {
    tickCount += 1
  }
  let pos = openStart + tickCount
  while (pos < limit && budget.remaining-- > 0) {
    if (text[pos] === "`") {
      let closeCount = 0
      while (
        pos + closeCount < limit &&
        text[pos + closeCount] === "`" &&
        budget.remaining-- > 0
      ) {
        closeCount += 1
      }
      if (closeCount === tickCount) {
        return pos + closeCount
      }
      pos += closeCount
      continue
    }
    pos += 1
  }
  return -1
}

function findUnescapedDelimiterWithinParagraph(
  text: string,
  fromIndex: number,
  delimiter: string,
  limit: number,
  budget: ScanBudget,
): number {
  let pos = fromIndex
  while (pos + delimiter.length <= limit && budget.remaining-- > 0) {
    // Stop at blank line (paragraph boundary) so unclosed delimiters never swallow the rest of the doc.
    if (text[pos] === "\n") {
      let probe = pos + 1
      while (
        probe < limit &&
        (text[probe] === " " || text[probe] === "\t") &&
        budget.remaining-- > 0
      ) {
        probe += 1
      }
      if (probe < text.length && text[probe] === "\n") {
        return -1
      }
    }
    if (text.startsWith(delimiter, pos) && !isEscaped(text, pos)) {
      return pos
    }
    pos += 1
  }
  return -1
}

function findInlineDollarClose(
  text: string, openIndex: number, limit: number, budget: ScanBudget,
): number {
  const afterOpen = text[openIndex + 1]
  if (!afterOpen || /\s/.test(afterOpen) || afterOpen === "$") {
    return -1
  }
  let pos = openIndex + 1
  while (pos < limit && budget.remaining-- > 0) {
    const ch = text[pos]
    if (ch === "\n") {
      return -1
    }
    if (ch === "$" && !isEscaped(text, pos)) {
      // Only consider the first unescaped `$` on the line as the closing delimiter.
      const beforeClose = text[pos - 1]
      const afterClose = text[pos + 1]
      if (!beforeClose || /\s/.test(beforeClose)) {
        return -1
      }
      if (afterClose && /[0-9]/.test(afterClose)) {
        return -1
      }
      const expr = text.slice(openIndex + 1, pos)
      const precedingContext = text.slice(Math.max(0, openIndex - 16), openIndex)
      if (expr.trim().length === 0 || isLikelyCurrencyExpression(expr, precedingContext)) {
        return -1
      }
      return pos
    }
    pos += 1
  }
  return -1
}

function findMathEnvEnd(
  text: string,
  openStart: number,
  envName: string,
  limit: number,
  budget: ScanBudget,
): number {
  const openToken = `\\begin{${envName}}`
  const closeToken = `\\end{${envName}}`
  let depth = 1
  let pos = openStart + openToken.length
  while (pos < limit && budget.remaining-- > 0) {
    if (text[pos] === "\n") {
      let probe = pos + 1
      while (
        probe < limit &&
        (text[probe] === " " || text[probe] === "\t") &&
        budget.remaining-- > 0
      ) {
        probe += 1
      }
      if (probe < text.length && text[probe] === "\n") {
        return -1
      }
    }
    if (text[pos] === "\\" && !isEscaped(text, pos)) {
      if (text.startsWith(openToken, pos)) {
        depth += 1
        pos += openToken.length
        continue
      }
      if (text.startsWith(closeToken, pos)) {
        depth -= 1
        pos += closeToken.length
        if (depth === 0) {
          return pos
        }
        continue
      }
    }
    pos += 1
  }
  return -1
}

function markdownCodeRanges(text: string) {
  const lines = text.split("\n")
  const lineInfos = classifyMarkdownLines(lines)
  const codeRanges: { start: number; end: number }[] = []
  let position = 0
  lines.forEach((line, index) => {
    const end = position + line.length + 1
    if (lineInfos[index].code) {
      const previous = codeRanges.at(-1)
      if (previous?.end === position) previous.end = end
      else codeRanges.push({ start: position, end })
    }
    position = end
  })
  return codeRanges
}

const CJK_CHAR = /\p{Script=Han}/u
const WORD_CHAR = /[\p{L}\p{N}]/u
const LEADING_LABEL_PUNCTUATION = /^[（(【《「『“‘]+/
const TRAILING_LABEL_PUNCTUATION = /[：:，、。？！；）)】》」』”’]+$/
const PAIRED_ASTERISKS = /(?<!\*)(\*{1,2})(?![\s*])([^*\r\n]{1,240}?)(?<!\s)\1(?!\*)/gu

/** Move boundary punctuation past paired emphasis delimiters only for display. */
export function normalizeCjkEmphasis(text: string): string {
  if (!text.includes("*") || !CJK_CHAR.test(text)) return text
  const repairProse = (start: number, end: number) => text.slice(start, end).replace(
    PAIRED_ASTERISKS,
    (raw, marker: string, body: string, offset: number) => {
      const opening = start + offset
      const afterClosing = opening + raw.length
      const previous = text[opening - 1] ?? ""
      const following = text[afterClosing] ?? ""
      if (
        (!CJK_CHAR.test(body) && !CJK_CHAR.test(previous + following)) ||
        isEscaped(text, opening) ||
        isEscaped(text, afterClosing - marker.length)
      ) {
        return raw
      }
      const before = WORD_CHAR.test(previous)
        ? body.match(LEADING_LABEL_PUNCTUATION)?.[0] ?? ""
        : ""
      const after = WORD_CHAR.test(following)
        ? body.match(TRAILING_LABEL_PUNCTUATION)?.[0] ?? ""
        : ""
      if (!before && !after) return raw
      const inner = body.slice(before.length, body.length - after.length)
      if (!inner || /^\s|\s$/.test(inner)) return raw
      return before + marker + inner + marker + after
    },
  )

  const code = markdownCodeRanges(text)
  const budget = { remaining: Math.max(MAX_MATH_CHARS, text.length * 4) }
  const parts: string[] = []
  let cursor = 0
  let tick = text.indexOf("`")
  for (const { start: blockStart, end: blockEnd } of [...code, { start: text.length, end: text.length }]) {
    while (tick >= 0 && tick < blockStart) {
      if (isEscaped(text, tick)) {
        tick = text.indexOf("`", tick + 1)
        continue
      }
      const end = findInlineCodeSpanEnd(text, tick, blockStart, budget)
      if (budget.remaining <= 0) return text
      if (end !== -1) {
        parts.push(repairProse(cursor, tick), text.slice(tick, end))
        cursor = end
        tick = text.indexOf("`", end)
      } else {
        do {
          tick += 1
        } while (text[tick] === "`")
        tick = text.indexOf("`", tick)
      }
    }
    parts.push(repairProse(cursor, blockStart), text.slice(blockStart, blockEnd))
    cursor = blockEnd
    if (tick >= 0 && tick < cursor) tick = text.indexOf("`", cursor)
  }
  return parts.join("")
}

export function scanInlineMath(
  text: string,
  onMath: (match: {
    start: number
    end: number
    expression: string
    raw: string
    displayMode: boolean
  }) => void,
): void {
  const codeRanges = markdownCodeRanges(text)

  const budget = { remaining: Math.max(MAX_MATH_CHARS, text.length * 4) }
  let rangeIndex = 0
  let i = 0
  while (i < text.length && budget.remaining > 0) {
    const code = codeRanges[rangeIndex]
    if (code && i === code.start) {
      i = code.end
      rangeIndex += 1
      continue
    }

    const ch = text[i]
    const limit = Math.min(code?.start ?? text.length, i + MAX_MATH_CHARS)

    // Skip inline code spans verbatim
    if (ch === "`" && !isEscaped(text, i)) {
      const codeEnd = findInlineCodeSpanEnd(text, i, code?.start ?? text.length, budget)
      if (codeEnd !== -1) {
        i = codeEnd
        continue
      }
      // Unclosed backtick run: advance past all consecutive backticks
      while (i < text.length && text[i] === "`") i += 1
      continue
    }

    // Inline or embedded \[ ... \], \( ... \), and \begin{env} ... \end{env}
    if (ch === "\\") {
      // Skip a run at once so a long sequence of escapes is scanned only once.
      let end = i + 1
      while (text[end] === "\\") end += 1
      if ((end - i) % 2 === 0) {
        i = end
        continue
      }
      i = end - 1
      const next = text[i + 1]
      if (next === "[") {
        const closeIdx = findUnescapedDelimiterWithinParagraph(text, i + 2, "\\]", limit, budget)
        if (closeIdx !== -1) {
          const expr = text.slice(i + 2, closeIdx).trim()
          if (expr.length > 0) {
            const end = closeIdx + 2
            onMath({
              start: i,
              end,
              expression: expr,
              raw: text.slice(i, end),
              displayMode: true,
            })
            i = end
            continue
          }
        }
      } else if (next === "(") {
        const closeIdx = findUnescapedDelimiterWithinParagraph(text, i + 2, "\\)", limit, budget)
        if (closeIdx !== -1) {
          const expr = text.slice(i + 2, closeIdx).trim()
          if (expr.length > 0) {
            const end = closeIdx + 2
            onMath({
              start: i,
              end,
              expression: expr,
              raw: text.slice(i, end),
              displayMode: false,
            })
            i = end
            continue
          }
        }
      } else if (next === "b" && text.startsWith("\\begin{", i)) {
        const envMatch = text
          .slice(i, Math.min(limit, i + 40))
          .match(BEGIN_ENV_RE)
        if (envMatch && SUPPORTED_MATH_ENVIRONMENTS.has(envMatch[1])) {
          const envEnd = findMathEnvEnd(text, i, envMatch[1], limit, budget)
          if (envEnd !== -1) {
            const raw = text.slice(i, envEnd)
            const expr = raw.trim()
            if (expr.length > 0) {
              onMath({
                start: i,
                end: envEnd,
                expression: expr,
                raw,
                displayMode: true,
              })
              i = envEnd
              continue
            }
          }
        }
      }
      i += 2
      continue
    }

    // Inline or embedded $$ ... $$ and $ ... $
    if (ch === "$" && !isEscaped(text, i)) {
      if (text[i + 1] === "$") {
        const closeIdx = findUnescapedDelimiterWithinParagraph(text, i + 2, "$$", limit, budget)
        if (closeIdx !== -1) {
          const expr = text.slice(i + 2, closeIdx).trim()
          if (expr.length > 0) {
            const end = closeIdx + 2
            onMath({
              start: i,
              end,
              expression: expr,
              raw: text.slice(i, end),
              displayMode: true,
            })
            i = end
            continue
          }
        }
        i += 2
        continue
      }

      const closeIdx = findInlineDollarClose(text, i, limit, budget)
      if (closeIdx !== -1) {
        const expr = text.slice(i + 1, closeIdx)
        const end = closeIdx + 1
        onMath({
          start: i,
          end,
          expression: expr,
          raw: text.slice(i, end),
          displayMode: false,
        })
        i = end
        continue
      }
    }

    i += 1
  }
}

function chooseSafeTokenPrefix(source: string): string | null {
  if (!source.includes("SNMATHTOK")) return "SNMATHTOK"
  for (let index = 0; index < 32; index += 1) {
    const prefix = `SNMATHTOK${index}Z`
    if (!source.includes(prefix)) return prefix
  }
  return null
}

/**
 * Extract inline/embedded math delimiters from a Markdown segment BEFORE CommonMark runs
 * so `_`, `*`, `\\`, `\(`, `\[`, and `|` inside formulas are never mangled by Markdown parsing.
 */
export function extractInlineMathPlaceholders(markdown: string): {
  text: string
  tokens: ReadonlyMap<string, InlineMathToken>
  tokenPattern: RegExp | null
} {
  if (!markdown.includes("$") && !markdown.includes("\\")) {
    return { text: markdown, tokens: new Map(), tokenPattern: null }
  }

  const matches: Array<{
    start: number
    end: number
    expression: string
    raw: string
    displayMode: boolean
  }> = []

  scanInlineMath(markdown, (m) => {
    matches.push(m)
  })

  if (matches.length === 0) {
    return { text: markdown, tokens: new Map(), tokenPattern: null }
  }

  const prefix = chooseSafeTokenPrefix(markdown)
  if (prefix === null) return { text: markdown, tokens: new Map(), tokenPattern: null }
  const tokens = new Map<string, InlineMathToken>()
  let out = ""
  let cursor = 0

  matches.forEach((m, idx) => {
    if (m.start > cursor) {
      out += markdown.slice(cursor, m.start)
    }
    const id = `${prefix}${idx}END`
    tokens.set(id, {
      id,
      expression: m.expression,
      raw: m.raw,
      displayMode: m.displayMode,
    })
    out += id
    cursor = m.end
  })

  if (cursor < markdown.length) {
    out += markdown.slice(cursor)
  }

  return {
    text: out,
    tokens,
    tokenPattern: new RegExp(`${prefix}\\d+END`, "g"),
  }
}

/**
 * Split plain literal text (e.g. PDF/TXT offline excerpts or citation snapshots) into
 * literal text runs and safe math spans without parsing Markdown or HTML.
 */
export function splitPlainTextMath(text: string): PlainMathSegment[] {
  if (!text) return []
  const normalized = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n")
  if (!normalized.includes("$") && !normalized.includes("\\")) {
    return [{ kind: "text", value: normalized }]
  }

  const blockSegments = splitMarkdownMathSegments(normalized)
  const result: PlainMathSegment[] = []

  const pushText = (value: string) => {
    if (!value) return
    const prev = result[result.length - 1]
    if (prev && prev.kind === "text") {
      prev.value += value
    } else {
      result.push({ kind: "text", value })
    }
  }

  blockSegments.forEach((seg, idx) => {
    const prevSeg = idx > 0 ? blockSegments[idx - 1] : null
    if (
      prevSeg &&
      prevSeg.kind !== "display-math" &&
      seg.kind !== "display-math"
    ) {
      pushText("\n")
    }
    if (seg.kind === "display-math") {
      result.push({
        kind: "math",
        expression: seg.expression,
        raw: seg.raw,
        displayMode: true,
      })
      return
    }

    const chunk = seg.value
    let cursor = 0
    scanInlineMath(chunk, (m) => {
      if (m.start > cursor) {
        pushText(chunk.slice(cursor, m.start))
      }
      result.push({
        kind: "math",
        expression: m.expression,
        raw: m.raw,
        displayMode: m.displayMode,
      })
      cursor = m.end
    })
    if (cursor < chunk.length) {
      pushText(chunk.slice(cursor))
    }
  })

  return result
}
