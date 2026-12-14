import { applySpecPatch, parseSpecStreamLine, type Spec } from "@json-render/core"
import type {
  V4MessagePart,
  V4SandboxLib,
  V4SpecPart,
  V4WidgetMeta,
  V4WidgetPart,
  V4WidgetStage,
} from "./types"

const OPEN_V4_FENCE_RE =
  /^ {0,3}(`{3,}|~{3,})[ \t]*(spec|widget|mermaid|chart|echarts|vis-chart)(?:[ \t]+(.*))?[ \t]*$/i
const OPEN_MD_FENCE_RE = /^ {0,3}(`{3,}|~{3,})([^\n]*)$/
const TENTATIVE_V4_FENCE_RE =
  /^ {0,3}(?:`{1,2}|~{1,2}|(?:`{3,}|~{3,})[ \t]*(?:s|sp|spe|spec|w|wi|wid|widg|widge|widget|m|me|mer|merm|merma|mermai|mermaid|c|ch|cha|char|chart|e|ec|ech|echa|echar|echart|echarts|v|vi|vis|vis-|vis-c|vis-ch|vis-cha|vis-char|vis-chart)?)[ \t]*$/i
const TENTATIVE_CLOSING_FENCE_RE = /^ {0,3}(`{1,}|~{1,})[ \t]*$/
const ALLOWED_SANDBOX_LIBS = new Set<V4SandboxLib>(["katex", "echarts", "three"])
const FORBIDDEN_PATCH_SEGMENTS = new Set(["__proto__", "constructor", "prototype"])

function isClosingFence(line: string, fenceChar: string, fenceLen: number): boolean {
  const m = /^ {0,3}(`{3,}|~{3,})[ \t]*$/.exec(line)
  if (!m) return false
  const marker = m[1]
  return marker[0] === fenceChar && marker.length >= fenceLen
}

function isSafePatchPath(path: unknown): path is string {
  if (typeof path !== "string" || !path.startsWith("/")) return false
  const segments = path.slice(1).split("/")
  return !segments.some((seg) => FORBIDDEN_PATCH_SEGMENTS.has(seg))
}

function repairSpecJsonText(raw: string): string {
  const fixed = raw
    .replace(/\\(?!["\\/bfnrtu]|u[0-9a-fA-F]{4})/g, "\\\\")
    .replace(/,\s*([}\]])/g, "$1")
  const out: string[] = []
  const stack: string[] = []
  let inStr = false
  let escaped = false
  for (let i = 0; i < fixed.length; i += 1) {
    const ch = fixed[i]
    if (inStr) {
      out.push(ch)
      if (escaped) escaped = false
      else if (ch === "\\") escaped = true
      else if (ch === '"') inStr = false
      continue
    }
    if (ch === '"') {
      inStr = true
      out.push(ch)
    } else if (ch === "{") {
      stack.push("}")
      out.push(ch)
    } else if (ch === "[") {
      stack.push("]")
      out.push(ch)
    } else if (ch === "}" || ch === "]") {
      if (stack.length > 0 && stack[stack.length - 1] === ch) {
        stack.pop()
        out.push(ch)
      } else if (stack.includes(ch)) {
        while (stack.length > 0 && stack[stack.length - 1] !== ch) {
          out.push(stack.pop()!)
        }
        if (stack.length > 0) {
          stack.pop()
          out.push(ch)
        }
      }
    } else {
      out.push(ch)
    }
  }
  while (stack.length > 0) {
    out.push(stack.pop()!)
  }
  return out.join("")
}

function parseJsonLenient(raw: string): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null
  } catch {
    try {
      const parsed = JSON.parse(repairSpecJsonText(raw))
      return parsed && typeof parsed === "object" && !Array.isArray(parsed)
        ? (parsed as Record<string, unknown>)
        : null
    } catch {
      return null
    }
  }
}

function compileSpecLines(
  lines: readonly string[],
  partStreaming: boolean,
  hasIncompleteTrailingLine: boolean,
): Pick<V4SpecPart, "rawLines" | "spec" | "skippedLineCount" | "patchesApplied"> {
  const effectiveLines =
    partStreaming && hasIncompleteTrailingLine && lines.length > 0
      ? lines.slice(0, -1)
      : lines

  const spec: Spec = { root: "", elements: {} }
  let patchesApplied = 0
  let skippedLineCount = 0

  for (const rawLine of effectiveLines) {
    const trimmed = rawLine.trim()
    if (!trimmed) continue
    const patch = parseSpecStreamLine(trimmed)
    if (
      !patch ||
      !isSafePatchPath(patch.path) ||
      (patch.from !== undefined && !isSafePatchPath(patch.from))
    ) {
      skippedLineCount += 1
      continue
    }
    try {
      applySpecPatch(spec, patch)
      patchesApplied += 1
    } catch {
      skippedLineCount += 1
    }
  }

  // Fallback for a complete non-JSONL single Spec JSON object (or shorthand {"type":"Chart","props":{...}})
  if (patchesApplied === 0 && !partStreaming) {
    const joined = effectiveLines.join("\n").trim()
    if (joined.startsWith("{") && (joined.endsWith("}") || joined.endsWith("]"))) {
      const obj = parseJsonLenient(joined)
      if (obj) {
        if (
          typeof obj.root === "string" &&
          obj.elements &&
          typeof obj.elements === "object" &&
          !Array.isArray(obj.elements)
        ) {
          return {
            rawLines: [...effectiveLines],
            spec: {
              root: obj.root,
              elements: obj.elements as Spec["elements"],
              ...(obj.state && typeof obj.state === "object" && !Array.isArray(obj.state)
                ? { state: obj.state as Record<string, unknown> }
                : {}),
            },
            skippedLineCount: 0,
            patchesApplied: 1,
          }
        }
        if (typeof obj.type === "string") {
          const props =
            obj.props && typeof obj.props === "object" && !Array.isArray(obj.props)
              ? (obj.props as Record<string, unknown>)
              : Object.fromEntries(Object.entries(obj).filter(([k]) => k !== "type"))
          return {
            rawLines: [...effectiveLines],
            spec: {
              root: "root",
              elements: {
                root: {
                  type: obj.type,
                  props,
                },
              },
            },
            skippedLineCount: 0,
            patchesApplied: 1,
          }
        }
      }
    }
  }

  const hasContent =
    patchesApplied > 0 &&
    (Boolean(spec.root) || Object.keys(spec.elements ?? {}).length > 0)

  return {
    rawLines: [...effectiveLines],
    spec: hasContent ? spec : null,
    skippedLineCount,
    patchesApplied,
  }
}

function clampHeight(value: unknown): number | undefined {
  if (typeof value !== "number" || !Number.isFinite(value)) return undefined
  return Math.max(80, Math.min(3200, Math.round(value)))
}

function parseWidgetMeta(raw: string): V4WidgetMeta {
  const libs: V4SandboxLib[] = []
  const metaMatch = /<!--\s*meta\s*(\{[\s\S]*?\})\s*-->/i.exec(raw)
  if (!metaMatch) return { libs }
  try {
    const parsed = JSON.parse(metaMatch[1]) as Record<string, unknown>
    if (!parsed || typeof parsed !== "object") return { libs }
    const rawLibs = Array.isArray(parsed.libs) ? parsed.libs : []
    for (const item of rawLibs) {
      if (typeof item === "string") {
        const lower = item.trim().toLowerCase() as V4SandboxLib
        if (ALLOWED_SANDBOX_LIBS.has(lower) && !libs.includes(lower)) {
          libs.push(lower)
        }
      }
    }
    const meta: V4WidgetMeta = { libs }
    if (typeof parsed.title === "string" && parsed.title.trim()) {
      meta.title = parsed.title.trim()
    }
    const height = clampHeight(parsed.height)
    if (height !== undefined) {
      meta.height = height
    }
    if (typeof parsed.caption === "string" && parsed.caption.trim()) {
      meta.caption = parsed.caption.trim()
    }
    return meta
  } catch {
    return { libs }
  }
}

/**
 * Widget scripts are lifted out of the HTML and re-run later by the sandbox host, so the browser's
 * native `document.currentScript` no longer sits where the author wrote it. Authors routinely rely on
 * `document.currentScript.previousElementSibling` / `.closest('section')` / `.parentElement` to find
 * their own root, which then crashes with "Cannot read properties of null (reading 'querySelector')".
 * We keep a hidden slot element at each script's original position and, right before running that
 * script, point `document.currentScript` at the slot so those lookups resolve exactly as authored.
 */
const WIDGET_SCRIPT_SLOT_ATTR = "data-sn-script-slot"

function widgetScriptSlotMarkup(index: number): string {
  return `<i ${WIDGET_SCRIPT_SLOT_ATTR}="${index}" hidden aria-hidden="true" style="display:none !important"></i>`
}

function bindWidgetCurrentScript(index: number, code: string): string {
  const prelude =
    `(function(){var s=document.querySelector('[${WIDGET_SCRIPT_SLOT_ATTR}="${index}"]');` +
    `if(!s){s=document.createElement('i');s.hidden=true;(document.getElementById('sn-widget-root')||document.body).appendChild(s);}` +
    `window.__snCurrentScript=s;` +
    `try{Object.defineProperty(document,'currentScript',{configurable:true,get:function(){return window.__snCurrentScript||null;}});}catch(_e){}})();`
  return `${prelude}\n${code}`
}

function parseWidgetBody(
  lines: readonly string[],
  partStreaming: boolean,
): Omit<V4WidgetPart, "id" | "kind" | "streaming"> {
  const raw = lines.join("\n")
  const meta = parseWidgetMeta(raw)

  let working = raw.replace(/<!--\s*meta\s*\{[\s\S]*?\}\s*-->/gi, "")

  const styles: string[] = []
  let hasClosedStyle = false
  working = working.replace(/<style(?:\s[^>]*)?>([\s\S]*?)<\/style>/gi, (_m, css: string) => {
    hasClosedStyle = true
    if (css.trim()) styles.push(css.trim())
    return ""
  })

  const openStyleIdx = working.search(/<style(?:\s|>|$)/i)
  const hasUnclosedStyle = openStyleIdx !== -1
  if (hasUnclosedStyle) {
    if (!partStreaming) {
      const tailStyleMatch = /<style(?:\s[^>]*)?>([\s\S]*)$/i.exec(working.slice(openStyleIdx))
      const tailCss = tailStyleMatch?.[1] ?? ""
      if (
        tailCss.trim() &&
        !/<(?:div|section|main|article|canvas|svg|table|form|button|input|script)\b/i.test(tailCss)
      ) {
        styles.push(tailCss.trim())
        hasClosedStyle = true
      }
    }
    // Do not leak partial <style> content into HTML
    working = working.slice(0, openStyleIdx)
  }

  const scripts: string[] = []
  let hasClosedScript = false
  working = working.replace(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi, (_m, js: string) => {
    hasClosedScript = true
    if (!js.trim()) return ""
    const slotIndex = scripts.length
    scripts.push(bindWidgetCurrentScript(slotIndex, js.trim()))
    return widgetScriptSlotMarkup(slotIndex)
  })

  const openScriptIdx = working.search(/<script(?:\s|>|$)/i)
  const hasUnclosedScript = openScriptIdx !== -1
  if (hasUnclosedScript) {
    if (!partStreaming) {
      const tailScriptMatch = /<script(?:\s[^>]*)?>([\s\S]*)$/i.exec(working.slice(openScriptIdx))
      const tailJs = tailScriptMatch?.[1]?.trim() ?? ""
      if (tailJs) {
        scripts.push(bindWidgetCurrentScript(scripts.length, tailJs))
        hasClosedScript = true
      }
    }
    // Strip partial <script> tail so preview stage renders clean HTML/CSS
    working = working.slice(0, openScriptIdx)
  }

  // Strip unclosed trailing <!-- meta comment while streaming
  if (partStreaming) {
    const openCommentIdx = working.lastIndexOf("<!--")
    if (openCommentIdx !== -1 && !working.slice(openCommentIdx).includes("-->")) {
      working = working.slice(0, openCommentIdx)
    }
  }

  const html = working.trim()
  const style = styles.join("\n\n")
  const script = scripts.join("\n;\n")

  let stage: V4WidgetStage
  if (!partStreaming) {
    stage = "ready"
  } else if (hasUnclosedStyle) {
    stage = "buffering"
  } else if (!hasClosedStyle && !html && !hasUnclosedScript && !hasClosedScript) {
    stage = "buffering"
  } else if (!hasClosedScript || hasUnclosedScript) {
    stage = "preview"
  } else {
    stage = "ready"
  }

  return {
    raw,
    meta,
    style,
    html,
    script,
    stage,
  }
}

function compileNativeChartBlock(
  lines: readonly string[],
  partStreaming: boolean,
): Pick<V4SpecPart, "rawLines" | "spec" | "skippedLineCount" | "patchesApplied"> {
  if (partStreaming) {
    return { rawLines: [...lines], spec: null, skippedLineCount: 0, patchesApplied: 0 }
  }
  const joined = lines.join("\n").trim()
  if (!joined) {
    return { rawLines: [], spec: null, skippedLineCount: 0, patchesApplied: 0 }
  }
  try {
    const parsed = JSON.parse(joined) as Record<string, unknown>
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      const props =
        parsed.type === "Chart" && parsed.props && typeof parsed.props === "object"
          ? (parsed.props as Record<string, unknown>)
          : parsed
      return {
        rawLines: [...lines],
        spec: {
          root: "chart",
          elements: {
            chart: {
              type: "Chart",
              props,
            },
          },
        },
        skippedLineCount: 0,
        patchesApplied: 1,
      }
    }
  } catch {
    // Also tolerate ultra-simple AntV-like key/bullet syntax:
    //   title: 各题型分值分布
    //   type: bar
    //   - 单选: 10
    let title = "统计图表"
    let chartType = "bar"
    const categories: string[] = []
    const values: number[] = []
    for (const rawLine of lines) {
      const t = rawLine.trim()
      if (!t) continue
      const titleM = /^(?:title|标题)\s*[:：]\s*(.+)$/i.exec(t)
      if (titleM) {
        title = titleM[1].trim()
        continue
      }
      const typeM = /^(?:type|chartType|类型)\s*[:：]\s*([a-z_]+)$/i.exec(t)
      if (typeM) {
        chartType = typeM[1].toLowerCase()
        continue
      }
      const itemM = /^[-*•]\s*(.+?)\s*[:：]\s*(-?\d+(?:\.\d+)?)/.exec(t)
      if (itemM) {
        categories.push(itemM[1].trim())
        values.push(Number(itemM[2]))
      }
    }
    if (categories.length > 0 && values.length > 0) {
      return {
        rawLines: [...lines],
        spec: {
          root: "chart",
          elements: {
            chart: {
              type: "Chart",
              props: {
                title,
                chartType,
                categories,
                series: [{ name: title, values }],
              },
            },
          },
        },
        skippedLineCount: 0,
        patchesApplied: 1,
      }
    }
  }
  return { rawLines: [...lines], spec: null, skippedLineCount: lines.length, patchesApplied: 0 }
}

const V4_RICH_FENCE_DETECT_RE =
  /(?:^|\n) {0,3}(?:`{3,}|~{3,})[ \t]*(?:spec|widget|chart|echarts|vis-chart)(?:[ \t]+[^\n]*)?[ \t]*(?:\r?\n|$)/i
const V4_HTML_WIDGET_DETECT_RE =
  /(?:^|\n) {0,3}(?:`{3,}|~{3,})[ \t]*html[ \t]*\r?\n(?:[ \t]*\r?\n){0,3}[ \t]*<!--\s*meta\s*\{/i

export function hasV4RichBlocks(text: string): boolean {
  if (!text) return false
  return V4_RICH_FENCE_DETECT_RE.test(text) || V4_HTML_WIDGET_DETECT_RE.test(text)
}

export function parseV4StreamIncremental(raw: string, streaming: boolean): V4MessagePart[] {
  if (!raw) return []

  const normalized = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n")
  const endsWithNewline = normalized.endsWith("\n")
  const rawLines = normalized.split("\n")
  if (endsWithNewline && rawLines.length > 0 && rawLines[rawLines.length - 1] === "") {
    rawLines.pop()
  }

  const parts: V4MessagePart[] = []
  let activeMode: "markdown" | "spec" | "widget" | "mermaid" | "chart" = "markdown"
  let mdLines: string[] = []
  let mdStartIdx = -1
  let mdFence: { char: string; len: number } | null = null
  let blockFence: { char: string; len: number } | null = null
  let blockLines: string[] = []

  const flushMarkdown = (partStreaming: boolean) => {
    let leadTrim = 0
    while (leadTrim < mdLines.length && mdLines[leadTrim] === "") leadTrim += 1
    let tailTrim = mdLines.length
    while (tailTrim > leadTrim && mdLines[tailTrim - 1] === "") tailTrim -= 1
    const trimmedLines = mdLines.slice(leadTrim, tailTrim)
    const startLine = mdStartIdx >= 0 ? mdStartIdx + leadTrim + 1 : undefined
    const endLine =
      startLine !== undefined && trimmedLines.length > 0
        ? startLine + trimmedLines.length - 1
        : undefined
    mdLines = []
    mdStartIdx = -1
    if (trimmedLines.length === 0) return
    parts.push({
      id: `markdown-${parts.length}`,
      kind: "markdown",
      content: trimmedLines.join("\n"),
      streaming: partStreaming,
      startLine,
      endLine,
    })
  }

  const flushSpec = (partStreaming: boolean, hasIncompleteTrailing: boolean) => {
    const compiled = compileSpecLines(blockLines, partStreaming, hasIncompleteTrailing)
    const rawBlock = blockLines.join("\n")
    blockLines = []
    parts.push({
      id: `spec-${parts.length}`,
      kind: "spec",
      raw: rawBlock,
      rawLines: compiled.rawLines,
      spec: compiled.spec,
      streaming: partStreaming,
      skippedLineCount: compiled.skippedLineCount,
      patchesApplied: compiled.patchesApplied,
    })
  }

  const flushMermaid = (partStreaming: boolean) => {
    const rawBlock = blockLines.join("\n").trim()
    const rawLinesCopy = [...blockLines]
    blockLines = []
    parts.push({
      id: `spec-${parts.length}`,
      kind: "spec",
      raw: rawBlock,
      rawLines: rawLinesCopy,
      spec:
        !partStreaming && rawBlock
          ? {
              root: "mermaid",
              elements: {
                mermaid: {
                  type: "MermaidDiagram",
                  props: { chart: rawBlock },
                },
              },
            }
          : null,
      streaming: partStreaming,
      skippedLineCount: 0,
      patchesApplied: !partStreaming && rawBlock ? 1 : 0,
    })
  }

  const flushChart = (partStreaming: boolean) => {
    const compiled = compileNativeChartBlock(blockLines, partStreaming)
    const rawBlock = blockLines.join("\n")
    blockLines = []
    parts.push({
      id: `spec-${parts.length}`,
      kind: "spec",
      raw: rawBlock,
      rawLines: compiled.rawLines,
      spec: compiled.spec,
      streaming: partStreaming,
      skippedLineCount: compiled.skippedLineCount,
      patchesApplied: compiled.patchesApplied,
    })
  }

  const flushWidget = (partStreaming: boolean) => {
    const parsed = parseWidgetBody(blockLines, partStreaming)
    blockLines = []
    parts.push({
      id: `widget-${parts.length}`,
      kind: "widget",
      ...parsed,
      streaming: partStreaming,
    })
  }

  for (let i = 0; i < rawLines.length; i += 1) {
    const line = rawLines[i] ?? ""
    const isLastIncompleteLine = streaming && !endsWithNewline && i === rawLines.length - 1

    if (activeMode === "markdown") {
      if (mdFence) {
        if (mdStartIdx < 0) mdStartIdx = i
        mdLines.push(line)
        if (isClosingFence(line, mdFence.char, mdFence.len)) {
          mdFence = null
        }
        continue
      }

      if (isLastIncompleteLine && TENTATIVE_V4_FENCE_RE.test(line)) {
        // Hold back incomplete ```spec / ```widget / ```mermaid / ```chart prefix while streaming to avoid flicker
        continue
      }

      const v4Match = OPEN_V4_FENCE_RE.exec(line)
      if (v4Match) {
        flushMarkdown(false)
        const tag = v4Match[2].toLowerCase()
        activeMode =
          tag === "widget"
            ? "widget"
            : tag === "mermaid"
              ? "mermaid"
              : tag === "chart" || tag === "echarts" || tag === "vis-chart"
                ? "chart"
                : "spec"
        blockFence = { char: v4Match[1][0], len: v4Match[1].length }
        blockLines = []
        continue
      }

      const mdOpenMatch = OPEN_MD_FENCE_RE.exec(line)
      if (mdOpenMatch) {
        const marker = mdOpenMatch[1]
        const info = mdOpenMatch[2]
        if (!(marker[0] === "`" && info.includes("`"))) {
          if (info.trim().toLowerCase() === "html") {
            let nextNonEmpty = ""
            for (let k = i + 1; k < Math.min(rawLines.length, i + 5); k += 1) {
              if ((rawLines[k] ?? "").trim()) {
                nextNonEmpty = rawLines[k] ?? ""
                break
              }
            }
            if (/^\s*<!--\s*meta\s*\{/i.test(nextNonEmpty)) {
              flushMarkdown(false)
              activeMode = "widget"
              blockFence = { char: marker[0], len: marker.length }
              blockLines = []
              continue
            }
          }
          mdFence = { char: marker[0], len: marker.length }
        }
      }
      if (mdStartIdx < 0) mdStartIdx = i
      mdLines.push(line)
      continue
    }

    // Inside spec / widget / mermaid / chart fence
    if (blockFence && isClosingFence(line, blockFence.char, blockFence.len)) {
      if (isLastIncompleteLine) {
        // Wait for newline or stream completion before finalizing fence
        continue
      }
      if (activeMode === "spec") {
        flushSpec(false, false)
      } else if (activeMode === "mermaid") {
        flushMermaid(false)
      } else if (activeMode === "chart") {
        flushChart(false)
      } else {
        flushWidget(false)
      }
      activeMode = "markdown"
      blockFence = null
      continue
    }

    if (isLastIncompleteLine && TENTATIVE_CLOSING_FENCE_RE.test(line)) {
      continue
    }

    blockLines.push(line)
  }

  const trailingIncomplete = streaming && !endsWithNewline
  if (activeMode === "markdown") {
    flushMarkdown(streaming)
  } else if (activeMode === "spec") {
    flushSpec(streaming, trailingIncomplete)
  } else if (activeMode === "mermaid") {
    flushMermaid(streaming)
  } else if (activeMode === "chart") {
    flushChart(streaming)
  } else {
    flushWidget(streaming)
  }

  return parts
}
