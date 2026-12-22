import { storage as scopedStorage } from "../../../cloud/client"
import { serializeV3ToMarkdown } from "./RichReplyV3View"
import type { ChatAttachmentMeta, CitationSnapshot, HistoryMessage } from "../types"
import { parseHistoryMessageContent } from "../turnStream"
import type { V4MessagePart, V4SandboxLib, V4WidgetPart } from "../v4/types"
import {
  buildInteractiveSandboxHtml,
  loadOfflineSandboxLibs,
  readSandboxThemeSnapshot,
} from "../v4/WidgetSandboxFrame"

type ParsedHistoryMessage = ReturnType<typeof parseHistoryMessageContent>

export type ExportFlavor = "obsidian" | "standard"
export type DistillTarget = "note" | ExportFlavor

export interface ExportCapturedAssetPayload {
  token: string
  kind: "image" | "svg" | "widget_html"
  filename_hint: string
  mime: string
  data_base64: string
  alt: string
}

export interface ConversationExportTurn {
  turnIndex: number
  userMessageId: string | null
  assistantMessageId: string
  userQuestion: string
  attachments: ChatAttachmentMeta[]
  citations: CitationSnapshot[]
  parsed: ParsedHistoryMessage
  summaryTitle: string
  hasVisuals: boolean
  hasWidgets: boolean
}

export interface DistilledTurnResult {
  answerMarkdown: string
  capturedAssets: ExportCapturedAssetPayload[]
  widgetCount: number
  chartCount: number
  svgCount: number
}

const STORAGE_FOLDER_KEY = "examnotebook:export-attachment-folder"
const STORAGE_FLAVOR_KEY = "examnotebook:export-flavor"
const STORAGE_WIDGET_HTML_KEY = "examnotebook:export-include-widget-html"

export function loadSavedExportPrefs(): {
  attachmentFolder: string
  flavor: ExportFlavor
  includeWidgetHtml: boolean
} {
  if (typeof window === "undefined") {
    return { attachmentFolder: "附件", flavor: "obsidian", includeWidgetHtml: true }
  }
  try {
    const folder = (scopedStorage("localStorage").getItem(STORAGE_FOLDER_KEY) || "附件").trim() || "附件"
    const rawFlavor = scopedStorage("localStorage").getItem(STORAGE_FLAVOR_KEY)
    const flavor: ExportFlavor = rawFlavor === "standard" ? "standard" : "obsidian"
    const rawWidget = scopedStorage("localStorage").getItem(STORAGE_WIDGET_HTML_KEY)
    const includeWidgetHtml = rawWidget === null ? true : rawWidget !== "0"
    return { attachmentFolder: folder, flavor, includeWidgetHtml }
  } catch {
    return { attachmentFolder: "附件", flavor: "obsidian", includeWidgetHtml: true }
  }
}

export function saveExportPrefs(prefs: {
  attachmentFolder?: string
  flavor?: ExportFlavor
  includeWidgetHtml?: boolean
}): void {
  if (typeof window === "undefined") return
  try {
    if (prefs.attachmentFolder !== undefined) {
      scopedStorage("localStorage").setItem(STORAGE_FOLDER_KEY, prefs.attachmentFolder.trim() || "附件")
    }
    if (prefs.flavor !== undefined) {
      scopedStorage("localStorage").setItem(STORAGE_FLAVOR_KEY, prefs.flavor)
    }
    if (prefs.includeWidgetHtml !== undefined) {
      scopedStorage("localStorage").setItem(STORAGE_WIDGET_HTML_KEY, prefs.includeWidgetHtml ? "1" : "0")
    }
  } catch {
    // Ignore storage quota / privacy mode errors.
  }
}

function utf8ToBase64(text: string): string {
  const bytes = new TextEncoder().encode(text)
  let binary = ""
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

function formatCallout(
  target: DistillTarget,
  type: "tip" | "warning" | "note" | "info" | "question",
  title: string,
  bodyLines: string[],
  folded = false,
): string {
  const cleanLines = bodyLines.filter((l) => l !== undefined && l !== null)
  if (target === "obsidian") {
    const foldSign = folded ? "-" : ""
    const header = `> [!${type}]${foldSign} ${title}`
    if (cleanLines.length === 0) return header
    return [header, ...cleanLines.map((l) => (l.trim() ? `> ${l}` : ">"))].join("\n")
  }
  const iconMap: Record<typeof type, string> = {
    tip: "💡",
    warning: "⚠️",
    note: "📝",
    info: "ℹ️",
    question: "❓",
  }
  const header = `> ${iconMap[type]} **${title}**`
  if (cleanLines.length === 0) return header
  return [header, ">", ...cleanLines.map((l) => (l.trim() ? `> ${l}` : ">"))].join("\n")
}

function escapeTableCell(val: unknown): string {
  return String(val ?? "")
    .replace(/\|/g, "\\|")
    .replace(/\r?\n/g, " ")
    .trim()
}

function distillSpecElement(
  el: Record<string, unknown>,
  target: DistillTarget,
  allElements: Record<string, Record<string, unknown>>,
  visited: Set<string>,
): string {
  const type = typeof el.type === "string" ? el.type : ""
  const props =
    el.props && typeof el.props === "object" ? (el.props as Record<string, unknown>) : {}

  // Layout containers: recursively distill children in order
  if (type === "Stack" || type === "Grid" || type === "Tabs" || type === "TabPanel") {
    const out: string[] = []
    if (type === "TabPanel" && typeof props.label === "string" && props.label.trim()) {
      out.push(`#### ${props.label.trim()}`)
    }
    const children = Array.isArray(el.children) ? el.children : []
    for (const cid of children) {
      if (typeof cid !== "string" || visited.has(cid)) continue
      const child = allElements[cid]
      if (!child) continue
      visited.add(cid)
      const rendered = distillSpecElement(child, target, allElements, visited)
      if (rendered.trim()) out.push(rendered)
    }
    return out.join("\n\n")
  }

  if (type === "Separator") return "---"

  if (type === "Formula") {
    const latex = typeof props.latex === "string" ? props.latex.trim() : ""
    const label = typeof props.label === "string" ? props.label.trim() : ""
    const note = typeof props.explanation === "string" ? props.explanation.trim() : ""
    const lines: string[] = []
    if (label) lines.push(`**${label}**`)
    if (latex) lines.push(`$$\n${latex}\n$$`)
    if (note) lines.push(note)
    return lines.join("\n\n")
  }

  if (type === "Callout") {
    const toneRaw = String(props.variant || props.tone || "note").toLowerCase()
    const calloutType =
      toneRaw.includes("warn") || toneRaw.includes("danger")
        ? "warning"
        : toneRaw.includes("tip") || toneRaw.includes("success")
          ? "tip"
          : "note"
    const title = String(props.title || "提示").trim()
    const content = String(props.content || props.body || "").trim()
    return formatCallout(target, calloutType, title, content ? content.split("\n") : [])
  }

  if (type === "BoundaryCard") {
    const title = String(props.title || "适用边界与易错提醒").trim()
    const body: string[] = []
    const addGroup = (label: string, arr: unknown) => {
      if (!Array.isArray(arr) || arr.length === 0) return
      body.push(`**${label}**：`)
      for (const item of arr) {
        if (typeof item === "string" && item.trim()) body.push(`- ${item.trim()}`)
      }
    }
    addGroup("适用前提", props.premises)
    addGroup("失效边界", props.failureBoundaries)
    addGroup("避坑与应对", props.workarounds)
    return formatCallout(target, "warning", title, body)
  }

  if (type === "ClarifyCard") {
    const title = String(props.title || "概念辨析").trim()
    const body: string[] = []
    if (typeof props.summary === "string" && props.summary.trim()) body.push(props.summary.trim())
    if (typeof props.misconception === "string" && props.misconception.trim()) {
      body.push(`- **常见误区**：${props.misconception.trim()}`)
    }
    if (typeof props.correction === "string" && props.correction.trim()) {
      body.push(`- **正确理解**：${props.correction.trim()}`)
    }
    return formatCallout(target, "info", title, body)
  }

  if (type === "StepScaffold") {
    const title = String(props.title || "分步推导").trim()
    const steps = Array.isArray(props.steps) ? props.steps : []
    const lines: string[] = [`#### ${title}`]
    steps.forEach((s, i) => {
      if (!s || typeof s !== "object") return
      const st = s as Record<string, unknown>
      const stTitle = String(st.title || `步骤 ${i + 1}`).trim()
      const stBody = String(st.content || st.detail || "").trim()
      lines.push(`${i + 1}. **${stTitle}**${stBody ? `：${stBody}` : ""}`)
      if (typeof st.hint === "string" && st.hint.trim()) {
        lines.push(`   - *提示*：${st.hint.trim()}`)
      }
    })
    return lines.join("\n")
  }

  if (type === "Quiz") {
    const stem = String(props.question || props.stem || "").trim()
    const options = Array.isArray(props.options) ? props.options : []
    const lines: string[] = []
    if (stem) lines.push(`**【随堂自测】** ${stem}`)
    options.forEach((opt, i) => {
      if (typeof opt === "string") {
        lines.push(`- ${String.fromCharCode(65 + i)}. ${opt}`)
      } else if (opt && typeof opt === "object") {
        const o = opt as Record<string, unknown>
        const label = String(o.label || String.fromCharCode(65 + i))
        const text = String(o.text || o.content || "")
        lines.push(`- ${label}. ${text}`)
      }
    })
    const ans = String(props.answer || props.correctAnswer || "").trim()
    const exp = String(props.explanation || "").trim()
    if (ans || exp) {
      const detail: string[] = []
      if (ans) detail.push(`**答案**：${ans}`)
      if (exp) detail.push(`**解析**：${exp}`)
      lines.push("")
      lines.push(formatCallout(target, "tip", "参考答案与解析", detail, true))
    }
    return lines.join("\n")
  }

  if (type === "Flashcards") {
    const cards = Array.isArray(props.cards) ? props.cards : []
    if (cards.length === 0) return ""
    const title = String(props.title || "记忆闪卡").trim()
    if (target === "obsidian") {
      const rows = cards
        .map((c) => {
          if (!c || typeof c !== "object") return ""
          const fc = c as Record<string, unknown>
          const front = String(fc.front || "").trim().replace(/\n+/g, " ")
          const back = String(fc.back || "").trim().replace(/\n+/g, " ")
          return front && back ? `${front} :: ${back}` : ""
        })
        .filter(Boolean)
      return `#### ${title}\n\n${rows.join("\n")}`
    }
    const lines = [`#### ${title}`, "", "| 正面（提问/概念） | 背面（答案/要点） |", "| --- | --- |"]
    for (const c of cards) {
      if (!c || typeof c !== "object") continue
      const fc = c as Record<string, unknown>
      lines.push(`| ${escapeTableCell(fc.front)} | ${escapeTableCell(fc.back)} |`)
    }
    return lines.join("\n")
  }

  if (type === "Accordion") {
    const items = Array.isArray(props.items) ? props.items : []
    return items
      .map((item) => {
        if (!item || typeof item !== "object") return ""
        const it = item as Record<string, unknown>
        const itTitle = String(it.title || "展开详情").trim()
        const itBody = String(it.content || "").trim()
        return formatCallout(target, "note", itTitle, itBody ? itBody.split("\n") : [], true)
      })
      .filter(Boolean)
      .join("\n\n")
  }

  if (type === "DataTable") {
    const title = String(props.title || "").trim()
    const cols = Array.isArray(props.columns) ? props.columns : []
    const rows = Array.isArray(props.rows) ? props.rows : []
    if (cols.length === 0) return ""
    const colKeys = cols.map((c) =>
      typeof c === "string"
        ? { key: c, label: c }
        : {
            key: String((c as Record<string, unknown>).key ?? (c as Record<string, unknown>).label ?? ""),
            label: String((c as Record<string, unknown>).label ?? (c as Record<string, unknown>).key ?? ""),
          },
    )
    const lines: string[] = []
    if (title) lines.push(`#### ${title}`, "")
    lines.push(`| ${colKeys.map((c) => escapeTableCell(c.label)).join(" | ")} |`)
    lines.push(`| ${colKeys.map(() => "---").join(" | ")} |`)
    for (const r of rows) {
      if (Array.isArray(r)) {
        lines.push(`| ${colKeys.map((_, idx) => escapeTableCell(r[idx])).join(" | ")} |`)
      } else if (r && typeof r === "object") {
        const ro = r as Record<string, unknown>
        lines.push(`| ${colKeys.map((c) => escapeTableCell(ro[c.key])).join(" | ")} |`)
      }
    }
    return lines.join("\n")
  }

  if (type === "MetricRow") {
    const items = Array.isArray(props.items) ? props.items : []
    if (items.length === 0) return ""
    const lines = ["| 指标 | 数值 | 说明 |", "| --- | --- | --- |"]
    for (const item of items) {
      if (!item || typeof item !== "object") continue
      const m = item as Record<string, unknown>
      lines.push(
        `| ${escapeTableCell(m.label)} | ${escapeTableCell(m.value)} | ${escapeTableCell(m.delta ?? m.note ?? "")} |`,
      )
    }
    return lines.join("\n")
  }

  if (type === "Timeline") {
    const title = String(props.title || "时间轴 / 演进脉络").trim()
    const events = Array.isArray(props.events) ? props.events : []
    const lines: string[] = [`#### ${title}`]
    for (const ev of events) {
      if (!ev || typeof ev !== "object") continue
      const e = ev as Record<string, unknown>
      const time = String(e.time || e.date || e.step || "").trim()
      const heading = String(e.title || "").trim()
      const desc = String(e.description || e.detail || "").trim()
      lines.push(`- ${time ? `**${time}** ` : ""}${heading}${desc ? `：${desc}` : ""}`)
    }
    return lines.join("\n")
  }

  if (type === "MermaidDiagram") {
    const code = String(props.code || props.definition || "").trim()
    if (!code) return ""
    const title = String(props.title || "").trim()
    return `${title ? `#### ${title}\n\n` : ""}\`\`\`mermaid\n${code}\n\`\`\``
  }

  if (type === "Chart" || type === "CoordinatePlot") {
    const title = String(props.title || (type === "CoordinatePlot" ? "函数与坐标图" : "数据图表")).trim()
    const summaryLines: string[] = []
    if (typeof props.subtitle === "string" && props.subtitle.trim()) {
      summaryLines.push(props.subtitle.trim())
    }
    if (Array.isArray(props.series)) {
      for (const s of props.series) {
        if (!s || typeof s !== "object") continue
        const sr = s as Record<string, unknown>
        const name = String(sr.name || "序列").trim()
        const vals = Array.isArray(sr.values) ? sr.values : Array.isArray(sr.data) ? sr.data : []
        const expr = typeof sr.expr === "string" ? sr.expr : ""
        if (expr) {
          summaryLines.push(`- ${name}：\`${expr}\``)
        } else if (vals.length > 0) {
          summaryLines.push(`- ${name}：${vals.slice(0, 12).map((v) => String(v)).join(", ")}${vals.length > 12 ? " …" : ""}`)
        }
      }
    }
    if (Array.isArray(props.curves)) {
      for (const c of props.curves) {
        if (!c || typeof c !== "object") continue
        const cr = c as Record<string, unknown>
        const label = String(cr.label || cr.name || "曲线").trim()
        const expr = String(cr.expr || cr.formula || "").trim()
        summaryLines.push(`- ${label}${expr ? `：\`${expr}\`` : ""}`)
      }
    }
    return formatCallout(
      target,
      "note",
      `图表数据摘要 · ${title}`,
      summaryLines.length > 0 ? summaryLines : ["（详见上方图表快照）"],
      true,
    )
  }

  if (type === "SourceFigure") {
    const caption = String(props.caption || props.title || "资料插图").trim()
    return `> 🖼️ **引用资料图示**：${caption}`
  }

  return ""
}

export function distillSpecToMarkdown(
  spec: Record<string, unknown> | null | undefined,
  target: DistillTarget,
): string {
  if (!spec || typeof spec !== "object") return ""
  const elements = spec.elements as Record<string, Record<string, unknown>> | undefined
  if (!elements || typeof elements !== "object") return ""
  const visited = new Set<string>()
  const out: string[] = []

  const rootKey = typeof spec.root === "string" ? spec.root : ""
  if (rootKey && elements[rootKey]) {
    visited.add(rootKey)
    const rendered = distillSpecElement(elements[rootKey], target, elements, visited)
    if (rendered.trim()) out.push(rendered)
  }

  for (const [key, el] of Object.entries(elements)) {
    if (visited.has(key) || !el || typeof el !== "object") continue
    visited.add(key)
    const rendered = distillSpecElement(el, target, elements, visited)
    if (rendered.trim()) out.push(rendered)
  }
  return out.join("\n\n")
}

function captureDomCanvasesForMessage(assistantMessageId: string): string[] {
  if (typeof document === "undefined") return []
  const host = document.querySelector(`[data-message-id="${CSS.escape(assistantMessageId)}"]`)
  if (!host) return []
  const canvases = Array.from(host.querySelectorAll("canvas"))
  const results: string[] = []
  for (const canvas of canvases) {
    if (canvas.width < 40 || canvas.height < 40) continue
    try {
      const dataUrl = canvas.toDataURL("image/png")
      if (dataUrl && dataUrl.startsWith("data:image/png;base64,") && dataUrl.length > 120) {
        results.push(dataUrl.slice("data:image/png;base64,".length))
      }
    } catch {
      // Ignore tainted canvas.
    }
  }
  return results
}

function extractInlineSvgFences(
  markdown: string,
  turnIndex: number,
  svgCounter: { n: number },
  capturedAssets: ExportCapturedAssetPayload[],
): string {
  const svgFenceRe = /```svg\s*\r?\n([\s\S]*?)```/gi
  return markdown.replace(svgFenceRe, (_match, body: string) => {
    const trimmed = (body || "").trim()
    if (!trimmed.toLowerCase().includes("<svg")) return _match
    svgCounter.n += 1
    const token = `t${turnIndex}_svg_${svgCounter.n}`
    capturedAssets.push({
      token,
      kind: "svg",
      filename_hint: `示意图-${turnIndex}-${svgCounter.n}.svg`,
      mime: "image/svg+xml",
      data_base64: utf8ToBase64(trimmed),
      alt: `示意图 ${svgCounter.n}`,
    })
    return `{{EXPORT_ASSET:${token}}}`
  })
}

async function buildStandaloneWidgetHtml(part: V4WidgetPart): Promise<string> {
  const libsNeeded: V4SandboxLib[] = Array.isArray(part.meta?.libs)
    ? (part.meta.libs as V4SandboxLib[])
    : []
  const libs = await loadOfflineSandboxLibs(libsNeeded)
  const theme = readSandboxThemeSnapshot()
  return buildInteractiveSandboxHtml({
    widgetId: part.id || "exported-widget",
    style: part.style || "",
    html: part.html || "",
    script: part.script || "",
    initialState: {},
    theme,
    libs,
  })
}

export async function distillTurnForTarget(
  turn: ConversationExportTurn,
  opts: {
    target: DistillTarget
    includeImages?: boolean
    includeWidgetHtml?: boolean
  },
): Promise<DistilledTurnResult> {
  const { target, includeImages = true, includeWidgetHtml = true } = opts
  const capturedAssets: ExportCapturedAssetPayload[] = []
  let widgetCount = 0
  let chartCount = 0
  const svgCounter = { n: 0 }

  if (turn.parsed.kind !== "v4") {
    const fallback =
      turn.parsed.kind === "v3"
        ? serializeV3ToMarkdown(turn.parsed.answer)
        : turn.parsed.kind === "v2"
          ? turn.parsed.answer.parts.map((p) => p.markdown).join("\n\n")
          : turn.parsed.text
    const md =
      target !== "note" && includeImages
        ? extractInlineSvgFences(fallback, turn.turnIndex, svgCounter, capturedAssets)
        : fallback
    return {
      answerMarkdown: md.trim(),
      capturedAssets,
      widgetCount: 0,
      chartCount: 0,
      svgCount: svgCounter.n,
    }
  }

  // When saving into ExamNotebook's own Notes, preserve V4 raw_text verbatim
  // whenever it contains rich v4 fences (mermaid/chart/svg/spec/widget), because
  // the Notes preview renderer natively supports them.
  if (target === "note") {
    const raw = (turn.parsed.answer.raw_text || "").trim()
    if (raw && /```(?:mermaid|chart|svg|spec|widget)\b/i.test(raw)) {
      return {
        answerMarkdown: raw,
        capturedAssets,
        widgetCount: (turn.parsed.parts || turn.parsed.answer.parts || []).filter(
          (p) => p.kind === "widget",
        ).length,
        chartCount: (raw.match(/```chart\b/gi) || []).length,
        svgCount: (raw.match(/```svg\b/gi) || []).length,
      }
    }
  }

  const domCanvases =
    target !== "note" && includeImages
      ? captureDomCanvasesForMessage(turn.assistantMessageId)
      : []
  let canvasCursor = 0

  const parts =
    (turn.parsed.parts && turn.parsed.parts.length > 0
      ? turn.parsed.parts
      : turn.parsed.answer.parts) || []
  const chunks: string[] = []

  for (const part of parts as V4MessagePart[]) {
    if (part.kind === "markdown" && part.content?.trim()) {
      let md = part.content.trim()
      if (target !== "note" && includeImages) {
        md = extractInlineSvgFences(md, turn.turnIndex, svgCounter, capturedAssets)
        // Replace fenced ```chart blocks with captured PNG + folded JSON/data summary for Obsidian/Standard Markdown
        md = md.replace(/```chart\s*\r?\n([\s\S]*?)```/gi, (_m, body: string) => {
          chartCount += 1
          const snapB64 = domCanvases[canvasCursor]
          canvasCursor += 1
          const blocks: string[] = []
          if (snapB64) {
            const token = `t${turn.turnIndex}_chart_${chartCount}`
            capturedAssets.push({
              token,
              kind: "image",
              filename_hint: `图表-${turn.turnIndex}-${chartCount}.png`,
              mime: "image/png",
              data_base64: snapB64,
              alt: `数据图表 ${chartCount}`,
            })
            blocks.push(`{{EXPORT_ASSET:${token}}}`)
          }
          let chartTitle = `数据图表 ${chartCount}`
          try {
            const parsedChart = JSON.parse(body) as Record<string, unknown>
            if (typeof parsedChart.title === "string" && parsedChart.title.trim()) {
              chartTitle = parsedChart.title.trim()
            }
          } catch {
            // Keep default title.
          }
          blocks.push(
            formatCallout(
              target,
              "note",
              `${chartTitle}（原始图表配置）`,
              ["```json", body.trim(), "```"],
              true,
            ),
          )
          return blocks.join("\n\n")
        })
      }
      chunks.push(md)
    } else if (part.kind === "spec" && part.spec) {
      const specObj = part.spec as unknown as Record<string, unknown>
      const elements = (specObj.elements || {}) as Record<string, Record<string, unknown>>
      const hasChartEl = Object.values(elements).some(
        (el) => el?.type === "Chart" || el?.type === "CoordinatePlot",
      )
      if (hasChartEl && target !== "note" && includeImages) {
        chartCount += 1
        const snapB64 = domCanvases[canvasCursor]
        canvasCursor += 1
        if (snapB64) {
          const token = `t${turn.turnIndex}_specchart_${chartCount}`
          capturedAssets.push({
            token,
            kind: "image",
            filename_hint: `坐标图表-${turn.turnIndex}-${chartCount}.png`,
            mime: "image/png",
            data_base64: snapB64,
            alt: `图表 ${chartCount}`,
          })
          chunks.push(`{{EXPORT_ASSET:${token}}}`)
        }
      }
      const distilled = distillSpecToMarkdown(specObj, target)
      if (distilled.trim()) chunks.push(distilled)
    } else if (part.kind === "widget") {
      widgetCount += 1
      const wtitle = String(part.meta?.title || `交互实验室 ${widgetCount}`).trim()
      const wdesc = String((part.meta as { description?: string } | undefined)?.description || "").trim()
      const widgetLines: string[] = []
      if (wdesc) widgetLines.push(wdesc)
      if (target === "note") {
        widgetLines.push("（交互实验室组件可在原课程对话中实时调节参数）")
        chunks.push(formatCallout("note", "info", `交互实验室 · ${wtitle}`, widgetLines))
      } else {
        if (includeWidgetHtml) {
          const htmlText = await buildStandaloneWidgetHtml(part)
          const token = `t${turn.turnIndex}_widget_${widgetCount}`
          capturedAssets.push({
            token,
            kind: "widget_html",
            filename_hint: `${wtitle}.html`,
            mime: "text/html; charset=utf-8",
            data_base64: utf8ToBase64(htmlText),
            alt: wtitle,
          })
          chunks.push(
            [
              formatCallout(
                target,
                "info",
                `交互实验室 · ${wtitle}`,
                wdesc ? [wdesc] : ["支持离线在浏览器中打开交互调节参数。"],
              ),
              `{{EXPORT_ASSET:${token}}}`,
            ].join("\n\n"),
          )
        } else {
          chunks.push(
            formatCallout(
              target,
              "info",
              `交互实验室 · ${wtitle}`,
              [
                ...(wdesc ? [wdesc] : []),
                "（已省略离线 .html 附件，可在 ExamNotebook 原对话中打开交互）",
              ],
            ),
          )
        }
      }
    }
  }

  const finalMd = chunks.filter((c) => c.trim()).join("\n\n").trim() || turn.parsed.answer.raw_text.trim()
  return {
    answerMarkdown: finalMd,
    capturedAssets,
    widgetCount,
    chartCount,
    svgCount: svgCounter.n,
  }
}

export function extractCompletedTurns(messages: readonly HistoryMessage[]): ConversationExportTurn[] {
  const turns: ConversationExportTurn[] = []
  let turnCounter = 0

  for (let i = 0; i < messages.length; i += 1) {
    const msg = messages[i]
    if (msg.role !== "assistant" || msg.status !== "complete") continue
    const parsed = parseHistoryMessageContent(msg.content_json)

    let userMsg: HistoryMessage | null = null
    for (let j = i - 1; j >= 0; j -= 1) {
      if (messages[j].role === "user") {
        userMsg = messages[j]
        break
      }
      if (messages[j].role === "assistant") break
    }

    const userContent = userMsg?.content_json as { text?: unknown } | undefined
    const userQuestion =
      typeof userContent?.text === "string" ? userContent.text.trim() : ""
    const attachments = userMsg?.attachments ? [...userMsg.attachments] : []
    const citations: CitationSnapshot[] =
      parsed.kind === "v4"
        ? parsed.answer.citations || []
        : parsed.kind === "v3"
          ? parsed.answer.citations || []
          : parsed.kind === "v2"
            ? parsed.answer.citations || []
            : []

    let hasWidgets = false
    let hasVisuals = attachments.some((a) => a.kind === "image")
    if (parsed.kind === "v4") {
      const v4Parts =
        (parsed.parts && parsed.parts.length > 0 ? parsed.parts : parsed.answer.parts) || []
      for (const p of v4Parts) {
        if (p.kind === "widget") {
          hasWidgets = true
          hasVisuals = true
        } else if (p.kind === "spec") {
          hasVisuals = true
        } else if (p.kind === "markdown" && p.content && /```(?:svg|chart|mermaid)/i.test(p.content)) {
          hasVisuals = true
        }
      }
    }

    turnCounter += 1
    const rawTitle = userQuestion.replace(/\s+/g, " ").trim()
    const summaryTitle = rawTitle ? rawTitle.slice(0, 46) + (rawTitle.length > 46 ? "…" : "") : `第 ${turnCounter} 轮回答`

    turns.push({
      turnIndex: turnCounter,
      userMessageId: userMsg?.id ?? null,
      assistantMessageId: msg.id,
      userQuestion,
      attachments,
      citations,
      parsed,
      summaryTitle,
      hasVisuals,
      hasWidgets,
    })
  }

  return turns
}
