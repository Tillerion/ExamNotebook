import { storage as scopedStorage } from "../../cloud/client"
import katex from "katex"

export type MindMapLayoutId =
  | "mindMap"
  | "logicalStructure"
  | "organizationStructure"
  | "catalogOrganization"
  | "timeline"
  | "fishbone"

export type MindMapStyleMode = "card" | "line"

export interface MindMapPreferences {
  layout: MindMapLayoutId
  styleMode: MindMapStyleMode
}

export const MINDMAP_LAYOUT_OPTIONS: readonly {
  id: MindMapLayoutId
  label: string
  hint: string
}[] = [
  { id: "mindMap", label: "思维导图", hint: "中心发散式总览，适合全课/整章知识体系梳理" },
  { id: "logicalStructure", label: "逻辑图", hint: "从左到右演绎推导，适合定理证明与因果链条" },
  { id: "organizationStructure", label: "组织结构图", hint: "自顶向下分级拆解，适合概念分类与制度架构" },
  { id: "catalogOrganization", label: "树形图", hint: "大纲目录式展开，适合章节要点与考点清单" },
  { id: "timeline", label: "时间轴", hint: "按时间/阶段顺序演进，适合历史脉络与流程步骤" },
  { id: "fishbone", label: "鱼骨图", hint: "归因分析结构，适合问题成因、对比维度与病灶拆解" },
]

export const MINDMAP_STYLE_OPTIONS: readonly {
  id: MindMapStyleMode
  label: string
}[] = [
  { id: "card", label: "卡片式" },
  { id: "line", label: "线式" },
]

export const XMIND_BRANCH_PALETTE = [
  {
    solid: "#c3dcff",
    solidDark: "#1d3a5f",
    solidBorder: "#7fb1f8",
    soft: "#c9eee7",
    softDark: "#16443d",
    softBorder: "#56c7b4",
    leaf: "#e9f6ff",
    leafDark: "#182b40",
    leafBorder: "#9bc6f7",
    text: "#0f172a",
    line: "#5b9bf5",
  },
  {
    solid: "#ffe2e2",
    solidDark: "#5b232b",
    solidBorder: "#f49797",
    soft: "#ffe8dc",
    softDark: "#4a2a23",
    softBorder: "#f3b08e",
    leaf: "#fff4f2",
    leafDark: "#361e24",
    leafBorder: "#f5b5b5",
    text: "#0f172a",
    line: "#f26d6d",
  },
  {
    solid: "#ffe1bd",
    solidDark: "#573618",
    solidBorder: "#f3b165",
    soft: "#fff0d6",
    softDark: "#463119",
    softBorder: "#eec074",
    leaf: "#fff9ec",
    leafDark: "#342718",
    leafBorder: "#f2cb8a",
    text: "#0f172a",
    line: "#f0943e",
  },
  {
    solid: "#c2f0d9",
    solidDark: "#174632",
    solidBorder: "#66cc9b",
    soft: "#daf7ea",
    softDark: "#193a2d",
    softBorder: "#82d4ae",
    leaf: "#eefcf5",
    leafDark: "#162d24",
    leafBorder: "#9cdcbd",
    text: "#0f172a",
    line: "#42b883",
  },
  {
    solid: "#e2d4ff",
    solidDark: "#3a2561",
    solidBorder: "#b292f5",
    soft: "#efe7ff",
    softDark: "#2e224d",
    softBorder: "#c4aaf5",
    leaf: "#f7f3ff",
    leafDark: "#251e3b",
    leafBorder: "#d2bff7",
    text: "#0f172a",
    line: "#976cf0",
  },
  {
    solid: "#bfeef2",
    solidDark: "#16434c",
    solidBorder: "#5ec7d1",
    soft: "#daf6f8",
    softDark: "#17373e",
    softBorder: "#7ad3dc",
    leaf: "#eefbfc",
    leafDark: "#162c31",
    leafBorder: "#98dde4",
    text: "#0f172a",
    line: "#33b4c2",
  },
] as const

export const XMIND_RAINBOW_COLORS = XMIND_BRANCH_PALETTE.map((c) => c.line)

const PREFS_STORAGE_KEY = "examnotebook.forge.mindmapPref.v1"
const VALID_LAYOUTS = new Set<MindMapLayoutId>(MINDMAP_LAYOUT_OPTIONS.map((o) => o.id))

export function loadMindMapPrefs(): MindMapPreferences {
  try {
    const raw = scopedStorage("localStorage").getItem(PREFS_STORAGE_KEY)
    if (!raw) return { layout: "mindMap", styleMode: "card" }
    const parsed = JSON.parse(raw) as Partial<MindMapPreferences>
    const layout =
      parsed.layout && VALID_LAYOUTS.has(parsed.layout) ? parsed.layout : "mindMap"
    const styleMode: MindMapStyleMode =
      parsed.styleMode === "line" ? "line" : "card"
    return { layout, styleMode }
  } catch {
    return { layout: "mindMap", styleMode: "card" }
  }
}

export function saveMindMapPrefs(prefs: MindMapPreferences): void {
  try {
    scopedStorage("localStorage").setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs))
  } catch {
    // Ignore storage quota errors
  }
}

export interface SimpleMindMapNodeData {
  text: string
  plainText: string
  richText?: boolean
  fillColor?: string
  color?: string
  borderColor?: string
  borderWidth?: number
  borderRadius?: number
  fontWeight?: string | number
  fontSize?: number
  lineColor?: string
}

export interface SimpleMindMapNode {
  data: SimpleMindMapNodeData
  children: SimpleMindMapNode[]
}

const INLINE_MATH_RE = /\$\$([^$]+)\$\$|\$([^$\n]+)\$/g

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;")
}

function cleanMarkdownLabel(raw: string): string {
  return raw
    .trim()
    .replace(/^\*\*([^*]+)\*\*$/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\s+/g, " ")
    .trim()
}

function formatNodeTextWithLocalKatex(plainText: string): {
  text: string
  richText: boolean
} {
  if (!plainText.includes("$")) {
    return { text: plainText, richText: false }
  }
  let matched = false
  let lastIndex = 0
  let html = ""
  INLINE_MATH_RE.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = INLINE_MATH_RE.exec(plainText)) !== null) {
    const expr = (m[1] ?? m[2] ?? "").trim()
    if (!expr) continue
    html += escapeHtml(plainText.slice(lastIndex, m.index))
    try {
      const rendered = katex
        .renderToString(expr, {
          displayMode: false,
          output: "mathml",
          throwOnError: false,
          strict: false,
        })
        .replace(
          "<math ",
          '<math style="font-family:\'KaTeX_Main\',\'New Computer Modern Math\',\'Latin Modern Math\',\'Times New Roman\',serif;text-transform:none;" ',
        )
      html += `<span class="sn-mm-math">${rendered}</span>`
      matched = true
    } catch {
      html += escapeHtml(m[0])
    }
    lastIndex = m.index + m[0].length
  }
  if (!matched) {
    return { text: plainText, richText: false }
  }
  html += escapeHtml(plainText.slice(lastIndex))
  const hasTallMath = /\\(?:frac|dfrac|tfrac|cfrac|sum|prod|int|iint|oint|sqrt|binom|lim)\b/.test(
    plainText,
  )
  const lineHeight = hasTallMath ? "1.85" : "1.55"
  const padY = hasTallMath ? "5px" : "2px"
  return {
    text: `<p class="sn-mm-richtext-p" style="margin:0;padding:${padY} 2px;line-height:${lineHeight};">${html}</p>`,
    richText: true,
  }
}

interface RawOutlineNode {
  label: string
  depth: number
  children: RawOutlineNode[]
}

export function parseMarkdownOutline(markdown: string, fallbackTitle: string): RawOutlineNode {
  const lines = markdown.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n")
  const items: Array<{ depth: number; label: string }> = []
  let lastHeadingDepth = 0

  for (const rawLine of lines) {
    if (!rawLine.trim()) continue
    const headingMatch = rawLine.match(/^(#{1,6})\s+(.+)$/)
    if (headingMatch) {
      const level = headingMatch[1].length
      const label = cleanMarkdownLabel(headingMatch[2])
      if (label) {
        lastHeadingDepth = level
        items.push({ depth: level, label })
      }
      continue
    }
    const bulletMatch = rawLine.match(/^([ \t]*)(?:[-*+]|\d+[.)])\s+(.+)$/)
    if (bulletMatch) {
      const indent = bulletMatch[1].replace(/\t/g, "  ").length
      const indentLevel = Math.floor(indent / 2)
      const label = cleanMarkdownLabel(bulletMatch[2])
      if (label) {
        const baseDepth = Math.max(2, lastHeadingDepth + 1)
        items.push({ depth: baseDepth + indentLevel, label })
      }
      continue
    }
    // Plain non-empty line without bullet/heading: attach as child of current heading
    const plain = cleanMarkdownLabel(rawLine)
    if (plain && !plain.startsWith("```")) {
      const baseDepth = Math.max(2, lastHeadingDepth + 1)
      items.push({ depth: baseDepth, label: plain })
    }
  }

  if (items.length === 0) {
    return { label: cleanMarkdownLabel(fallbackTitle) || "知识思维导图", depth: 1, children: [] }
  }

  let root: RawOutlineNode
  let startIdx = 0
  if (items[0].depth === 1 && items.filter((it) => it.depth === 1).length === 1) {
    root = { label: items[0].label, depth: 1, children: [] }
    startIdx = 1
  } else {
    root = { label: cleanMarkdownLabel(fallbackTitle) || items[0].label, depth: 0, children: [] }
  }

  const stack: RawOutlineNode[] = [root]
  for (let i = startIdx; i < items.length; i += 1) {
    const item = items[i]
    const node: RawOutlineNode = { label: item.label, depth: item.depth, children: [] }
    while (stack.length > 1 && stack[stack.length - 1].depth >= item.depth) {
      stack.pop()
    }
    stack[stack.length - 1].children.push(node)
    stack.push(node)
  }

  return root
}

function buildStyledNode(
  raw: RawOutlineNode,
  level: number,
  branchIdx: number,
  styleMode: MindMapStyleMode,
  isDark: boolean,
): SimpleMindMapNode {
  const formatted = formatNodeTextWithLocalKatex(raw.label)
  const data: SimpleMindMapNodeData = {
    text: formatted.text,
    plainText: raw.label,
    ...(formatted.richText ? { richText: true } : {}),
  }

  if (level === 0) {
    // Center topic
    if (styleMode === "line") {
      data.fillColor = isDark ? "#1e293b" : "#ffffff"
      data.color = isDark ? "#f8fafc" : "#0f172a"
      data.borderColor = isDark ? "#cbd5e1" : "#0f172a"
      data.borderWidth = 2
      data.borderRadius = 10
      data.fontSize = 20
      data.fontWeight = "bold"
    } else {
      data.fillColor = isDark ? "#1e3a5f" : "#2563eb"
      data.color = "#ffffff"
      data.borderColor = isDark ? "#60a5fa" : "#1d4ed8"
      data.borderWidth = 1.5
      data.borderRadius = 12
      data.fontSize = 19
      data.fontWeight = "bold"
    }
  } else if (styleMode === "card") {
    const palette = XMIND_BRANCH_PALETTE[branchIdx % XMIND_BRANCH_PALETTE.length]
    if (level === 1) {
      data.fillColor = isDark ? palette.solidDark : palette.solid
      data.color = isDark ? "#f8fafc" : palette.text
      data.borderColor = palette.solidBorder
      data.borderWidth = 1
      data.borderRadius = 10
      data.fontSize = 15
      data.fontWeight = "bold"
    } else if (level === 2) {
      data.fillColor = isDark ? palette.softDark : palette.soft
      data.color = isDark ? "#f1f5f9" : "#0f172a"
      data.borderColor = palette.softBorder
      data.borderWidth = 1
      data.borderRadius = 9
      data.fontSize = 13.5
      data.fontWeight = 600
    } else {
      data.fillColor = isDark ? palette.leafDark : palette.leaf
      data.color = isDark ? "#e2e8f0" : "#1e293b"
      data.borderColor = palette.leafBorder
      data.borderWidth = 1
      data.borderRadius = 8
      data.fontSize = 13
      data.fontWeight = 500
    }
  } else {
    // Line style (XMind classic colored-branch underline look)
    if (level === 1) {
      data.fillColor = "transparent"
      data.color = isDark ? "#f8fafc" : "#0f172a"
      data.fontSize = 15
      data.fontWeight = "bold"
    } else {
      data.fillColor = "transparent"
      data.color = isDark ? "#e2e8f0" : "#1e293b"
      data.fontSize = 13.5
      data.fontWeight = 500
    }
  }

  return {
    data,
    children: raw.children.map((child, idx) =>
      buildStyledNode(
        child,
        level + 1,
        level === 0 ? idx : branchIdx,
        styleMode,
        isDark,
      ),
    ),
  }
}

export function markdownToSimpleMindMapTree(
  markdown: string,
  fallbackTitle: string,
  styleMode: MindMapStyleMode,
  isDark = false,
  palette?: { ink: string; accent: string; paper: string; labelSize: number },
): SimpleMindMapNode {
  const outline = parseMarkdownOutline(markdown, fallbackTitle)
  const tree = buildStyledNode(outline, 0, 0, styleMode, isDark)
  if (palette) {
    const scaleNode = (node: SimpleMindMapNode) => {
      node.data.fontSize = Math.round((node.data.fontSize ?? 14) * palette.labelSize / 13)
      node.children.forEach(scaleNode)
    }
    scaleNode(tree)
    Object.assign(tree.data, { fillColor: palette.paper, borderColor: palette.accent, color: palette.ink })
  }
  return tree
}

export interface XMindPlainNode {
  data: { text: string }
  children: XMindPlainNode[]
}

export function stripRichTextForXMind(node: SimpleMindMapNode): XMindPlainNode {
  return {
    data: { text: node.data.plainText || node.data.text },
    children: node.children.map((child) => stripRichTextForXMind(child)),
  }
}

export function buildSimpleMindMapThemeConfig(
  styleMode: MindMapStyleMode,
  layout: MindMapLayoutId,
  isDark = false,
): Record<string, unknown> {
  const fontFamily =
    '"Noto Sans SC", "Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", sans-serif'
  const lineStyleSupportedForUnderline =
    layout === "mindMap" ||
    layout === "logicalStructure" ||
    layout === "catalogOrganization" ||
    layout === "organizationStructure"

  const useLineStyle = styleMode === "line" && lineStyleSupportedForUnderline

  return {
    backgroundColor: isDark ? "#0f172a" : "#ffffff",
    paddingX: 18,
    paddingY: 11,
    lineWidth: useLineStyle ? 2.4 : 2,
    lineColor: isDark ? "#64748b" : "#94a3b8",
    lineStyle: "curve",
    rootLineKeepSameInCurve: true,
    rootLineStartPositionKeepSameInCurve: true,
    nodeUseLineStyle: useLineStyle,
    expandBtnStyle: {
      color: isDark ? "#e2e8f0" : "#1e3a5f",
      fill: isDark ? "#1e3a5f" : "#dbeafe",
      strokeColor: isDark ? "#60a5fa" : "#93c5fd",
    },
    root: {
      shape: "rectangle",
      fillColor: styleMode === "card" ? (isDark ? "#1e3a5f" : "#2563eb") : isDark ? "#1e293b" : "#ffffff",
      fontFamily,
      color: styleMode === "card" ? "#ffffff" : isDark ? "#f8fafc" : "#0f172a",
      fontSize: 19,
      fontWeight: "bold",
      borderColor:
        styleMode === "line"
          ? isDark
            ? "#cbd5e1"
            : "#0f172a"
          : isDark
            ? "#60a5fa"
            : "#1d4ed8",
      borderWidth: styleMode === "line" ? 2 : 1.5,
      borderRadius: 12,
      paddingX: 22,
      paddingY: 12,
    },
    second: {
      shape: "rectangle",
      marginX: 78,
      marginY: 32,
      fillColor: styleMode === "card" ? (isDark ? "#1d3a5f" : "#c3dcff") : "transparent",
      fontFamily,
      color: isDark ? "#f8fafc" : "#0f172a",
      fontSize: 15,
      fontWeight: "bold",
      borderColor: styleMode === "card" ? "#7fb1f8" : "transparent",
      borderWidth: styleMode === "card" ? 1 : 0,
      borderRadius: 10,
      paddingX: 17,
      paddingY: 11,
    },
    node: {
      shape: "rectangle",
      marginX: 54,
      marginY: 20,
      fillColor: styleMode === "card" ? (isDark ? "#182b40" : "#e9f6ff") : "transparent",
      fontFamily,
      color: isDark ? "#e2e8f0" : "#1e293b",
      fontSize: 13.5,
      fontWeight: 500,
      borderColor: styleMode === "card" ? "#9bc6f7" : "transparent",
      borderWidth: styleMode === "card" ? 1 : 0,
      borderRadius: 8,
      paddingX: 15,
      paddingY: 10,
    },
  }
}
