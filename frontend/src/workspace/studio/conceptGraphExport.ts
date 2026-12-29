import type { ConceptEdge, ConceptNode, EffectivePriorityTier, RadarState } from "./learningProfileApi"

export interface ExportThemeColors {
  bg: string
  cardBg: string
  cardBorder: string
  text: string
  muted: string
  accent: string
  accentSoft: string
  chipBg: string
  contrastStroke: string
}

export interface ExportGraphItem {
  node: ConceptNode
  x: number
  y: number
  col: number
}

export interface ExportMindMapChapter {
  key: string
  label: string
  x: number
  y: number
  w: number
  h: number
  leaves: Array<{ node: ConceptNode; x: number; y: number; w: number; h: number }>
}

export interface ExportHeatmapChapter {
  order: number
  label: string
  nodes: ConceptNode[]
}

export interface ExportRadarMeta {
  label: string
  shortLabel: string
  color: string
  softBg: string
  borderColor: string
}

export interface ExportPriorityMeta {
  label: string
  shortLabel: string
  dotColor: string
}

const FONT_STACK =
  "'Segoe UI', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', system-ui, sans-serif"

function escXml(input: string): string {
  return String(input || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;")
}

function truncateText(text: string, maxChars: number): string {
  const s = String(text || "").trim()
  if (s.length <= maxChars) return s
  return `${s.slice(0, Math.max(1, maxChars - 1))}…`
}

export function resolveExportTheme(el: HTMLElement | null): ExportThemeColors {
  const fallbackLight: ExportThemeColors = {
    bg: "#f8fafc",
    cardBg: "#ffffff",
    cardBorder: "#cbd5e1",
    text: "#0f172a",
    muted: "#64748b",
    accent: "#2563eb",
    accentSoft: "#eff6ff",
    chipBg: "#f1f5f9",
    contrastStroke: "#d97706",
  }
  if (!el || typeof window === "undefined") return fallbackLight
  const isDark =
    document.documentElement.dataset.theme === "dark" ||
    Boolean(el.closest('[data-theme="dark"]'))
  const cs = window.getComputedStyle(el)
  const pick = (prop: string, fb: string) => cs.getPropertyValue(prop).trim() || fb
  if (isDark) {
    return {
      bg: pick("--sn-surface", "#1f1f1f"),
      cardBg: pick("--sn-surface-elevated", "#252526"),
      cardBorder: pick("--sn-border-strong", "#3e3e42"),
      text: pick("--sn-text", "#e6e6e6"),
      muted: pick("--sn-text-muted", "#9e9e9e"),
      accent: pick("--sn-accent", "#83d6bb"),
      accentSoft: pick("--sn-accent-soft", "rgba(86, 203, 184, 0.16)"),
      chipBg: "rgba(255, 255, 255, 0.08)",
      contrastStroke: "#f59e0b",
    }
  }
  return {
    bg: pick("--sn-surface", fallbackLight.bg),
    cardBg: pick("--sn-surface-elevated", fallbackLight.cardBg),
    cardBorder: pick("--sn-border-strong", fallbackLight.cardBorder),
    text: pick("--sn-text", fallbackLight.text),
    muted: pick("--sn-text-muted", fallbackLight.muted),
    accent: pick("--sn-accent", fallbackLight.accent),
    accentSoft: fallbackLight.accentSoft,
    chipBg: fallbackLight.chipBg,
    contrastStroke: fallbackLight.contrastStroke,
  }
}

export function buildPrerequisiteGraphSvg(params: {
  notebookTitle: string
  items: readonly ExportGraphItem[]
  byId: ReadonlyMap<string, ExportGraphItem>
  edges: readonly ConceptEdge[]
  width: number
  height: number
  colCount: number
  nodeW: number
  nodeH: number
  padX: number
  colGap: number
  nodeTypeShort: Record<ConceptNode["node_type"], string>
  radarMeta: Record<RadarState, ExportRadarMeta>
  priorityMeta: Record<EffectivePriorityTier, ExportPriorityMeta>
  theme: ExportThemeColors
}): string {
  const {
    notebookTitle,
    items,
    byId,
    edges,
    width,
    height,
    colCount,
    nodeW,
    nodeH,
    padX,
    colGap,
    nodeTypeShort,
    radarMeta,
    priorityMeta,
    theme,
  } = params
  const headerH = 54
  const pad = 20
  const svgW = Math.ceil(width + pad * 2)
  const svgH = Math.ceil(height + headerH + pad * 2)

  const parts: string[] = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${svgW}" height="${svgH}" viewBox="0 0 ${svgW} ${svgH}">`,
    `<defs>`,
    `<marker id="kg-arrow" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">`,
    `<path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="${escXml(theme.accent)}" />`,
    `</marker>`,
    `</defs>`,
    `<rect x="0" y="0" width="${svgW}" height="${svgH}" fill="${escXml(theme.bg)}" />`,
    // Header bar
    `<text x="${pad}" y="30" font-family="${escXml(FONT_STACK)}" font-size="16" font-weight="700" fill="${escXml(theme.text)}">${escXml(`${notebookTitle} · 先修关系图谱`)}</text>`,
    `<text x="${pad}" y="48" font-family="${escXml(FONT_STACK)}" font-size="11.5" fill="${escXml(theme.muted)}">${escXml(`共 ${items.length} 个核心知识点 · ${edges.length} 条先修/关联边`)}</text>`,
    `<line x1="${pad}" y1="${headerH}" x2="${svgW - pad}" y2="${headerH}" stroke="${escXml(theme.cardBorder)}" stroke-width="1" />`,
    `<g transform="translate(${pad}, ${headerH + pad})">`,
  ]

  // Column stage headers
  for (let idx = 0; idx < colCount; idx += 1) {
    const label =
      idx === 0 ? "基础先修" : idx === colCount - 1 ? "核心应用" : `进阶层级 ${idx + 1}`
    const cx = padX + idx * colGap + nodeW / 2
    parts.push(
      `<text x="${cx}" y="18" text-anchor="middle" font-family="${escXml(FONT_STACK)}" font-size="11" font-weight="700" fill="${escXml(theme.muted)}">${escXml(label)}</text>`,
    )
  }

  // Edges
  for (const edge of edges) {
    const srcPos =
      edge.relation === "depends_on"
        ? byId.get(edge.to_node_id)
        : byId.get(edge.from_node_id)
    const dstPos =
      edge.relation === "depends_on"
        ? byId.get(edge.from_node_id)
        : byId.get(edge.to_node_id)
    if (!srcPos || !dstPos) continue

    const sameCol = srcPos.col === dstPos.col
    let d: string
    if (sameCol) {
      const x1 = srcPos.x + nodeW
      const y1 = srcPos.y + nodeH / 2
      const x2 = dstPos.x + nodeW
      const y2 = dstPos.y + nodeH / 2
      const bulge = 46
      d = `M ${x1} ${y1} C ${x1 + bulge} ${y1}, ${x2 + bulge} ${y2}, ${x2} ${y2}`
    } else {
      const leftToRight = srcPos.x <= dstPos.x
      const x1 = leftToRight ? srcPos.x + nodeW : srcPos.x
      const y1 = srcPos.y + nodeH / 2
      const x2 = leftToRight ? dstPos.x : dstPos.x + nodeW
      const y2 = dstPos.y + nodeH / 2
      const cx = (x1 + x2) / 2
      d = `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`
    }

    const isContrast = edge.relation === "contrasts_with"
    const stroke = isContrast ? theme.contrastStroke : theme.accent
    const dash = isContrast ? ' stroke-dasharray="5 4"' : ""
    const marker = isContrast ? "" : ' marker-end="url(#kg-arrow)"'
    parts.push(
      `<path d="${d}" fill="none" stroke="${escXml(stroke)}" stroke-width="1.9" opacity="0.85"${dash}${marker} />`,
    )
  }

  // Nodes
  for (const { node, x, y } of items) {
    const tier = priorityMeta[node.effective_priority_tier] ?? priorityMeta.gray
    const rMeta = radarMeta[node.radar_state ?? "untested"]
    const typeLabel = nodeTypeShort[node.node_type] ?? "概念"
    const chLabel = truncateText(node.chapter_label, 12)
    const statusText = truncateText(node.radar_evidence || rMeta.label, 14)

    parts.push(
      `<g transform="translate(${x}, ${y})">`,
      `<rect x="0" y="0" width="${nodeW}" height="${nodeH}" rx="10" fill="${escXml(theme.cardBg)}" stroke="${escXml(theme.cardBorder)}" stroke-width="1" />`,
      `<rect x="0" y="0" width="4" height="${nodeH}" rx="2" fill="${escXml(tier.dotColor)}" />`,
      `<circle cx="15" cy="18" r="4" fill="${escXml(tier.dotColor)}" />`,
      `<text x="25" y="22" font-family="${escXml(FONT_STACK)}" font-size="12.5" font-weight="600" fill="${escXml(theme.text)}">${escXml(truncateText(node.title, 12))}</text>`,
      `<rect x="12" y="31" width="32" height="16" rx="4" fill="${escXml(theme.chipBg)}" />`,
      `<text x="28" y="42.5" text-anchor="middle" font-family="${escXml(FONT_STACK)}" font-size="10" fill="${escXml(theme.muted)}">${escXml(typeLabel)}</text>`,
    )
    if (chLabel) {
      parts.push(
        `<text x="50" y="42.5" font-family="${escXml(FONT_STACK)}" font-size="10" fill="${escXml(theme.muted)}">${escXml(chLabel)}</text>`,
      )
    }
    parts.push(
      `<rect x="12" y="53" width="${nodeW - 24}" height="18" rx="9" fill="${escXml(rMeta.softBg)}" stroke="${escXml(rMeta.borderColor)}" stroke-width="0.8" />`,
      `<circle cx="22" cy="62" r="3" fill="${escXml(rMeta.color)}" />`,
      `<text x="30" y="65.5" font-family="${escXml(FONT_STACK)}" font-size="10" font-weight="600" fill="${escXml(rMeta.color)}">${escXml(statusText)}</text>`,
      `</g>`,
    )
  }

  parts.push(`</g></svg>`)
  return parts.join("")
}

export function buildChapterMindMapSvg(params: {
  notebookTitle: string
  root: { x: number; y: number; w: number; h: number }
  chapters: readonly ExportMindMapChapter[]
  width: number
  height: number
  radarMeta: Record<RadarState, ExportRadarMeta>
  priorityMeta: Record<EffectivePriorityTier, ExportPriorityMeta>
  theme: ExportThemeColors
}): string {
  const { notebookTitle, root, chapters, width, height, radarMeta, priorityMeta, theme } = params
  const headerH = 54
  const pad = 20
  const svgW = Math.ceil(width + pad * 2)
  const svgH = Math.ceil(height + headerH + pad * 2)

  const parts: string[] = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${svgW}" height="${svgH}" viewBox="0 0 ${svgW} ${svgH}">`,
    `<rect x="0" y="0" width="${svgW}" height="${svgH}" fill="${escXml(theme.bg)}" />`,
    `<text x="${pad}" y="30" font-family="${escXml(FONT_STACK)}" font-size="16" font-weight="700" fill="${escXml(theme.text)}">${escXml(`${notebookTitle} · 章节思维导图`)}</text>`,
    `<text x="${pad}" y="48" font-family="${escXml(FONT_STACK)}" font-size="11.5" fill="${escXml(theme.muted)}">${escXml(`共 ${chapters.length} 个章节分组`)}</text>`,
    `<line x1="${pad}" y1="${headerH}" x2="${svgW - pad}" y2="${headerH}" stroke="${escXml(theme.cardBorder)}" stroke-width="1" />`,
    `<g transform="translate(${pad}, ${headerH + pad})">`,
  ]

  // Curves
  for (const ch of chapters) {
    const rx = root.x + root.w
    const ry = root.y + root.h / 2
    const cx = ch.x
    const cy = ch.y + ch.h / 2
    const mid1 = (rx + cx) / 2
    parts.push(
      `<path d="M ${rx} ${ry} C ${mid1} ${ry}, ${mid1} ${cy}, ${cx} ${cy}" fill="none" stroke="${escXml(theme.accent)}" stroke-width="2" opacity="0.88" />`,
    )
    for (const leaf of ch.leaves) {
      const sx = ch.x + ch.w
      const sy = ch.y + ch.h / 2
      const lx = leaf.x
      const ly = leaf.y + leaf.h / 2
      const mid2 = (sx + lx) / 2
      parts.push(
        `<path d="M ${sx} ${sy} C ${mid2} ${sy}, ${mid2} ${ly}, ${lx} ${ly}" fill="none" stroke="${escXml(theme.muted)}" stroke-width="1.6" opacity="0.65" />`,
      )
    }
  }

  // Root box
  parts.push(
    `<rect x="${root.x}" y="${root.y}" width="${root.w}" height="${root.h}" rx="12" fill="${escXml(theme.accent)}" />`,
    `<text x="${root.x + root.w / 2}" y="${root.y + root.h / 2 + 4.5}" text-anchor="middle" font-family="${escXml(FONT_STACK)}" font-size="13" font-weight="700" fill="#ffffff">${escXml(truncateText(notebookTitle, 10))}</text>`,
  )

  // Chapters & leaves
  for (const ch of chapters) {
    parts.push(
      `<rect x="${ch.x}" y="${ch.y}" width="${ch.w}" height="${ch.h}" rx="10" fill="${escXml(theme.accentSoft)}" stroke="${escXml(theme.accent)}" stroke-width="1.2" />`,
      `<text x="${ch.x + ch.w / 2}" y="${ch.y + ch.h / 2 + 4}" text-anchor="middle" font-family="${escXml(FONT_STACK)}" font-size="12" font-weight="600" fill="${escXml(theme.text)}">${escXml(truncateText(ch.label, 12))}</text>`,
    )
    for (const leaf of ch.leaves) {
      const tier = priorityMeta[leaf.node.effective_priority_tier] ?? priorityMeta.gray
      const rMeta = radarMeta[leaf.node.radar_state ?? "untested"]
      parts.push(
        `<g transform="translate(${leaf.x}, ${leaf.y})">`,
        `<rect x="0" y="0" width="${leaf.w}" height="${leaf.h}" rx="9" fill="${escXml(theme.cardBg)}" stroke="${escXml(theme.cardBorder)}" stroke-width="1" />`,
        `<rect x="0" y="0" width="4" height="${leaf.h}" rx="2" fill="${escXml(tier.dotColor)}" />`,
        `<circle cx="15" cy="${leaf.h / 2}" r="4" fill="${escXml(tier.dotColor)}" />`,
        `<text x="25" y="${leaf.h / 2 + 4}" font-family="${escXml(FONT_STACK)}" font-size="12" font-weight="600" fill="${escXml(theme.text)}">${escXml(truncateText(leaf.node.title, 10))}</text>`,
        `<rect x="${leaf.w - 46}" y="${(leaf.h - 20) / 2}" width="38" height="20" rx="6" fill="${escXml(rMeta.softBg)}" />`,
        `<text x="${leaf.w - 27}" y="${leaf.h / 2 + 3.5}" text-anchor="middle" font-family="${escXml(FONT_STACK)}" font-size="10" font-weight="600" fill="${escXml(rMeta.color)}">${escXml(rMeta.shortLabel)}</text>`,
        `</g>`,
      )
    }
  }

  parts.push(`</g></svg>`)
  return parts.join("")
}

export function buildHeatmapSvg(params: {
  notebookTitle: string
  chapters: readonly ExportHeatmapChapter[]
  counts: Record<RadarState, number>
  radarOrder: readonly RadarState[]
  radarMeta: Record<RadarState, ExportRadarMeta>
  priorityMeta: Record<EffectivePriorityTier, ExportPriorityMeta>
  theme: ExportThemeColors
}): string {
  const { notebookTitle, chapters, counts, radarOrder, radarMeta, priorityMeta, theme } = params
  const pad = 24
  const chColW = 190
  const tileW = 164
  const tileH = 54
  const tileGap = 10
  const cols = 4
  const contentW = chColW + cols * (tileW + tileGap)
  const svgW = contentW + pad * 2
  const headerH = 84

  const rowLayouts: Array<{ ch: ExportHeatmapChapter; y: number; h: number }> = []
  let cursorY = headerH + 14
  for (const ch of chapters) {
    const rowsNeeded = Math.max(1, Math.ceil(ch.nodes.length / cols))
    const rowH = Math.max(66, rowsNeeded * (tileH + tileGap) + 8)
    rowLayouts.push({ ch, y: cursorY, h: rowH })
    cursorY += rowH + 12
  }
  const svgH = Math.max(240, cursorY + pad)

  const parts: string[] = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${svgW}" height="${svgH}" viewBox="0 0 ${svgW} ${svgH}">`,
    `<rect x="0" y="0" width="${svgW}" height="${svgH}" fill="${escXml(theme.bg)}" />`,
    `<text x="${pad}" y="32" font-family="${escXml(FONT_STACK)}" font-size="16" font-weight="700" fill="${escXml(theme.text)}">${escXml(`${notebookTitle} · 章节排雷热力表`)}</text>`,
  ]

  // Legend row
  let lx = pad
  for (const rs of radarOrder) {
    const meta = radarMeta[rs]
    const label = `${meta.label} ${counts[rs] ?? 0}`
    const pillW = Math.max(82, label.length * 10 + 26)
    parts.push(
      `<rect x="${lx}" y="46" width="${pillW}" height="24" rx="12" fill="${escXml(meta.softBg)}" stroke="${escXml(meta.borderColor)}" stroke-width="1" />`,
      `<circle cx="${lx + 12}" cy="58" r="4" fill="${escXml(meta.color)}" />`,
      `<text x="${lx + 21}" y="62" font-family="${escXml(FONT_STACK)}" font-size="11" font-weight="600" fill="${escXml(meta.color)}">${escXml(label)}</text>`,
    )
    lx += pillW + 8
  }
  parts.push(
    `<line x1="${pad}" y1="${headerH}" x2="${svgW - pad}" y2="${headerH}" stroke="${escXml(theme.cardBorder)}" stroke-width="1" />`,
  )

  for (const { ch, y, h } of rowLayouts) {
    const cleared = ch.nodes.filter(
      (n) => n.radar_state === "verified" || n.radar_state === "self_known",
    ).length
    parts.push(
      `<rect x="${pad}" y="${y}" width="${contentW}" height="${h}" rx="10" fill="${escXml(theme.cardBg)}" stroke="${escXml(theme.cardBorder)}" stroke-width="0.9" />`,
      `<text x="${pad + 14}" y="${y + 26}" font-family="${escXml(FONT_STACK)}" font-size="12.5" font-weight="700" fill="${escXml(theme.text)}">${escXml(truncateText(ch.label, 12))}</text>`,
      `<text x="${pad + 14}" y="${y + 44}" font-family="${escXml(FONT_STACK)}" font-size="10.5" fill="${escXml(theme.muted)}">${escXml(`已清 ${cleared}/${ch.nodes.length}`)}</text>`,
    )
    ch.nodes.forEach((node, idx) => {
      const col = idx % cols
      const row = Math.floor(idx / cols)
      const tx = pad + chColW + col * (tileW + tileGap)
      const ty = y + 8 + row * (tileH + tileGap)
      const rMeta = radarMeta[node.radar_state ?? "untested"]
      const pMeta = priorityMeta[node.effective_priority_tier] ?? priorityMeta.gray
      parts.push(
        `<g transform="translate(${tx}, ${ty})">`,
        `<rect x="0" y="0" width="${tileW}" height="${tileH}" rx="8" fill="${escXml(rMeta.softBg)}" stroke="${escXml(rMeta.borderColor)}" stroke-width="1" />`,
        `<circle cx="12" cy="18" r="4" fill="${escXml(pMeta.dotColor)}" />`,
        `<text x="22" y="22" font-family="${escXml(FONT_STACK)}" font-size="11.5" font-weight="600" fill="${escXml(theme.text)}">${escXml(truncateText(node.title, 10))}</text>`,
        `<text x="12" y="42" font-family="${escXml(FONT_STACK)}" font-size="10" font-weight="600" fill="${escXml(rMeta.color)}">${escXml(truncateText(node.radar_evidence || rMeta.label, 14))}</text>`,
        `</g>`,
      )
    })
  }

  parts.push(`</svg>`)
  return parts.join("")
}

function sanitizeFilename(name: string): string {
  return name.replace(/[\\/:*?"<>|]/g, "_").trim() || "concept-graph"
}

export function downloadSvgString(svgString: string, baseName: string): void {
  const blob = new Blob([svgString], { type: "image/svg+xml;charset=utf-8" })
  const url = URL.createObjectURL(blob)
  const a = document.createElement("a")
  a.href = url
  a.download = `${sanitizeFilename(baseName)}.svg`
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export async function downloadSvgAsPng(
  svgString: string,
  baseName: string,
  scale = 2,
): Promise<void> {
  const wMatch = /\bwidth="(\d+(?:\.\d+)?)"/.exec(svgString)
  const hMatch = /\bheight="(\d+(?:\.\d+)?)"/.exec(svgString)
  const width = Math.max(100, Math.ceil(Number(wMatch?.[1] ?? 960)))
  const height = Math.max(100, Math.ceil(Number(hMatch?.[1] ?? 600)))

  const dataUrl = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgString)}`
  await new Promise<void>((resolve, reject) => {
    const img = new Image()
    img.onload = () => {
      try {
        const canvas = document.createElement("canvas")
        canvas.width = Math.round(width * scale)
        canvas.height = Math.round(height * scale)
        const ctx = canvas.getContext("2d")
        if (!ctx) {
          reject(new Error("Canvas context unavailable"))
          return
        }
        ctx.scale(scale, scale)
        ctx.drawImage(img, 0, 0, width, height)
        canvas.toBlob((blob) => {
          if (!blob) {
            reject(new Error("PNG 导出失败"))
            return
          }
          const url = URL.createObjectURL(blob)
          const a = document.createElement("a")
          a.href = url
          a.download = `${sanitizeFilename(baseName)}.png`
          document.body.appendChild(a)
          a.click()
          a.remove()
          window.setTimeout(() => URL.revokeObjectURL(url), 1000)
          resolve()
        }, "image/png")
      } catch (err) {
        reject(err instanceof Error ? err : new Error("PNG 渲染失败"))
      }
    }
    img.onerror = () => reject(new Error("SVG 图像加载失败"))
    img.src = dataUrl
  })
}
