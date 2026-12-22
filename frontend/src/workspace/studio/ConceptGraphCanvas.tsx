import { ChatSheet } from "../journal/ChatSheet"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Download, Maximize2, Minus, Network, Plus, GitBranch, Grid3X3 } from "lucide-react"
import type {
  ConceptEdge,
  ConceptNode,
  EffectivePriorityTier,
  RadarState,
} from "./learningProfileApi"
import {
  buildChapterMindMapSvg,
  buildHeatmapSvg,
  buildPrerequisiteGraphSvg,
  downloadSvgAsPng,
  downloadSvgString,
  resolveExportTheme,
} from "./conceptGraphExport"

export const RADAR_STATE_META: Record<
  RadarState,
  {
    label: string
    shortLabel: string
    color: string
    softBg: string
    borderColor: string
    hint: string
  }
> = {
  untested: {
    label: "未检测",
    shortLabel: "未测",
    color: "#64748b",
    softBg: "rgba(100, 116, 139, 0.08)",
    borderColor: "rgba(100, 116, 139, 0.28)",
    hint: "尚未在本软件作答或自评，不代表不会——可随手点击下方自评快速排雷",
  },
  gap: {
    label: "暴露漏洞",
    shortLabel: "漏洞",
    color: "#dc2626",
    softBg: "rgba(220, 38, 38, 0.09)",
    borderColor: "rgba(220, 38, 38, 0.38)",
    hint: "有错题、提问卡壳疑点或自评不会，建议优先补齐",
  },
  fuzzy: {
    label: "模糊 / 待巩固",
    shortLabel: "待巩固",
    color: "#d97706",
    softBg: "rgba(217, 119, 6, 0.09)",
    borderColor: "rgba(217, 119, 6, 0.36)",
    hint: "做题样本尚少、久未复习或自评模糊，值得再巩固一轮",
  },
  self_known: {
    label: "自评已会",
    shortLabel: "已会",
    color: "#2563eb",
    softBg: "rgba(37, 99, 235, 0.09)",
    borderColor: "rgba(37, 99, 235, 0.34)",
    hint: "你已标为会了（已从急迫队列降噪），考前可按需抽查防假会",
  },
  verified: {
    label: "实测稳固",
    shortLabel: "稳固",
    color: "#16a34a",
    softBg: "rgba(22, 163, 74, 0.10)",
    borderColor: "rgba(22, 163, 74, 0.36)",
    hint: "经过多次独立作答检验且无未清零错题，表现稳健",
  },
}

export const RADAR_STATE_ORDER: RadarState[] = [
  "gap",
  "fuzzy",
  "untested",
  "self_known",
  "verified",
]

export const PRIORITY_TIER_META: Record<
  EffectivePriorityTier,
  {
    label: string
    shortLabel: string
    dotColor: string
    borderColor: string
    softBg: string
    quadrantTitle: string
    quadrantDesc: string
  }
> = {
  red: {
    label: "重要且紧急",
    shortLabel: "重要紧急",
    dotColor: "#dc2626",
    borderColor: "rgba(220, 38, 38, 0.45)",
    softBg: "rgba(220, 38, 38, 0.08)",
    quadrantTitle: "重要且紧急",
    quadrantDesc: "高权重 / 老师划重点且薄弱或临考，优先攻克",
  },
  yellow: {
    label: "重要不紧急",
    shortLabel: "重要不紧急",
    dotColor: "#d97706",
    borderColor: "rgba(217, 119, 6, 0.45)",
    softBg: "rgba(245, 158, 11, 0.08)",
    quadrantTitle: "重要不紧急",
    quadrantDesc: "核心大考点与关键先修基础，适合系统精学",
  },
  blue: {
    label: "紧急不重要",
    shortLabel: "紧急不重要",
    dotColor: "#2563eb",
    borderColor: "rgba(37, 99, 235, 0.42)",
    softBg: "rgba(37, 99, 235, 0.08)",
    quadrantTitle: "紧急不重要",
    quadrantDesc: "临考边角点或快到期的零碎记忆，快速过一遍",
  },
  green: {
    label: "不紧急不重要 / 已稳",
    shortLabel: "不紧急/已稳",
    dotColor: "#16a34a",
    borderColor: "rgba(22, 163, 74, 0.42)",
    softBg: "rgba(22, 163, 74, 0.08)",
    quadrantTitle: "不紧急不重要 / 已稳固",
    quadrantDesc: "已掌握稳健或低频内容，考前轻扫即可",
  },
  gray: {
    label: "未标注 / 其他",
    shortLabel: "未标注",
    dotColor: "#64748b",
    borderColor: "rgba(100, 116, 139, 0.38)",
    softBg: "rgba(100, 116, 139, 0.08)",
    quadrantTitle: "未标注 / 其他",
    quadrantDesc: "补充拓展、暂未分类或手动跳过的节点",
  },
}

const NODE_TYPE_SHORT: Record<ConceptNode["node_type"], string> = {
  memory: "记忆",
  concept: "概念",
  procedure: "解题",
  design: "综合",
}

const NODE_W = 196
const NODE_H = 78
const COL_GAP = 248
const ROW_GAP = 94
const PAD_X = 28
const PAD_Y = 36

export type CanvasMode = "graph" | "mindmap" | "heatmap"

interface PositionedNode {
  node: ConceptNode
  x: number
  y: number
  col: number
}

function computeTopologicalColumns(nodes: ConceptNode[]): Map<string, number> {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const memo = new Map<string, number>()
  const visiting = new Set<string>()
  const depthOf = (id: string): number => {
    const cached = memo.get(id)
    if (cached !== undefined) return cached
    if (visiting.has(id)) return 0
    visiting.add(id)
    const n = byId.get(id)
    if (!n || n.prerequisite_ids.length === 0) {
      visiting.delete(id)
      memo.set(id, 0)
      return 0
    }
    let maxP = -1
    for (const pid of n.prerequisite_ids) {
      if (byId.has(pid) && pid !== id) {
        maxP = Math.max(maxP, depthOf(pid))
      }
    }
    visiting.delete(id)
    const d = maxP + 1
    memo.set(id, d)
    return d
  }
  for (const n of nodes) depthOf(n.id)
  return memo
}

export interface ConceptGraphCanvasProps {
  notebookTitle: string
  nodes: ConceptNode[]
  edges: ConceptEdge[]
  selectedNodeId: string | null
  onSelectNode: (nodeId: string) => void
  mode?: CanvasMode
  onModeChange?: (mode: CanvasMode) => void
}

export function ConceptGraphCanvas({
  notebookTitle,
  nodes,
  edges,
  selectedNodeId,
  onSelectNode,
  mode,
  onModeChange,
}: ConceptGraphCanvasProps) {
  const [outlineOpen,setOutlineOpen]=useState(false)
  const [internalMode, setInternalMode] = useState<CanvasMode>("graph")
  const canvasMode = mode ?? internalMode
  const setCanvasMode = useCallback(
    (next: CanvasMode) => {
      setInternalMode(next)
      onModeChange?.(next)
    },
    [onModeChange],
  )
  const [heatmapFilter, setHeatmapFilter] = useState<RadarState | "all">("all")
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null)
  const [zoom, setZoom] = useState(0.92)
  const [pan, setPan] = useState({ x: 16, y: 12 })
  const [exportMenuOpen, setExportMenuOpen] = useState(false)
  const [exportBusy, setExportBusy] = useState(false)
  const shellRef = useRef<HTMLDivElement | null>(null)
  const viewportRef = useRef<HTMLDivElement | null>(null)
  const exportMenuRef = useRef<HTMLDivElement | null>(null)
  const zoomRef = useRef(zoom)
  const panRef = useRef(pan)
  zoomRef.current = zoom
  panRef.current = pan
  const dragRef = useRef<{
    active: boolean
    startX: number
    startY: number
    origX: number
    origY: number
    moved: boolean
  }>({ active: false, startX: 0, startY: 0, origX: 0, origY: 0, moved: false })

  // Layout for Interactive Directed Graph (prerequisite columns left -> right)
  const graphLayout = useMemo(() => {
    if (nodes.length === 0) {
      return { items: [] as PositionedNode[], byId: new Map<string, PositionedNode>(), width: 640, height: 360, colCount: 0 }
    }
    const cols = computeTopologicalColumns(nodes)
    const grouped = new Map<number, ConceptNode[]>()
    for (const n of nodes) {
      const c = cols.get(n.id) ?? 0
      const arr = grouped.get(c) ?? []
      arr.push(n)
      grouped.set(c, arr)
    }
    const sortedCols = Array.from(grouped.keys()).sort((a, b) => a - b)
    let maxRows = 1
    for (const list of grouped.values()) {
      list.sort((a, b) => a.chapter_order - b.chapter_order || a.sort_order - b.sort_order)
      if (list.length > maxRows) maxRows = list.length
    }
    const totalHeight = Math.max(360, PAD_Y * 2 + maxRows * ROW_GAP)
    const items: PositionedNode[] = []
    const byId = new Map<string, PositionedNode>()
    sortedCols.forEach((colKey, colIdx) => {
      const list = grouped.get(colKey) ?? []
      const colHeight = list.length * ROW_GAP - (ROW_GAP - NODE_H)
      const startY = Math.max(PAD_Y, (totalHeight - colHeight) / 2)
      list.forEach((node, rowIdx) => {
        const pos: PositionedNode = {
          node,
          x: PAD_X + colIdx * COL_GAP,
          y: startY + rowIdx * ROW_GAP,
          col: colIdx,
        }
        items.push(pos)
        byId.set(node.id, pos)
      })
    })
    const totalWidth = Math.max(660, PAD_X * 2 + sortedCols.length * COL_GAP - (COL_GAP - NODE_W))
    return { items, byId, width: totalWidth, height: totalHeight, colCount: sortedCols.length }
  }, [nodes])

  // Layout for MindMap Tree Overview (Root -> Chapters -> Concepts)
  const mindMapLayout = useMemo(() => {
    const groups = new Map<string, { order: number; label: string; nodes: ConceptNode[] }>()
    for (const n of nodes) {
      const label = n.chapter_label.trim() || "核心概念"
      const order = n.chapter_label.trim() ? n.chapter_order : 999
      const key = `${order}::${label}`
      const cur = groups.get(key) ?? { order, label, nodes: [] }
      cur.nodes.push(n)
      groups.set(key, cur)
    }
    const orderedChapters = Array.from(groups.values()).sort(
      (a, b) => a.order - b.order || a.label.localeCompare(b.label),
    )

    const rootW = 152
    const rootH = 44
    const chapW = 166
    const chapH = 38
    const leafW = 208
    const leafH = 44
    const leafGap = 52
    const chapGap = 18
    const rootX = 24
    const chapX = rootX + rootW + 58
    const leafX = chapX + chapW + 58

    const chapters: Array<{
      key: string
      label: string
      x: number
      y: number
      w: number
      h: number
      leaves: Array<{ node: ConceptNode; x: number; y: number; w: number; h: number }>
    }> = []

    let cursorY = 22
    for (const ch of orderedChapters) {
      const startY = cursorY
      const leaves: Array<{ node: ConceptNode; x: number; y: number; w: number; h: number }> = []
      for (const node of ch.nodes) {
        leaves.push({ node, x: leafX, y: cursorY, w: leafW, h: leafH })
        cursorY += leafGap
      }
      const endY = Math.max(startY + leafH, cursorY - (leafGap - leafH))
      const chY = startY + (endY - startY - chapH) / 2
      chapters.push({
        key: `${ch.order}-${ch.label}`,
        label: ch.label,
        x: chapX,
        y: chY,
        w: chapW,
        h: chapH,
        leaves,
      })
      cursorY += chapGap
    }
    const totalH = Math.max(300, cursorY + 18)
    const rootY = Math.max(24, totalH / 2 - rootH / 2)
    const totalW = leafX + leafW + 32
    return {
      root: { x: rootX, y: rootY, w: rootW, h: rootH },
      chapters,
      width: totalW,
      height: totalH,
    }
  }, [nodes])

  const heatmapData = useMemo(() => {
    const groups = new Map<string, { order: number; label: string; nodes: ConceptNode[] }>()
    const counts: Record<RadarState, number> = {
      untested: 0,
      gap: 0,
      fuzzy: 0,
      self_known: 0,
      verified: 0,
    }
    for (const n of nodes) {
      const rs = n.radar_state ?? "untested"
      counts[rs] = (counts[rs] ?? 0) + 1
      const label = n.chapter_label.trim() || "综合核心概念"
      const order = n.chapter_label.trim() ? n.chapter_order : 999
      const key = `${order}::${label}`
      const cur = groups.get(key) ?? { order, label, nodes: [] }
      cur.nodes.push(n)
      groups.set(key, cur)
    }
    const chapters = Array.from(groups.values()).sort(
      (a, b) => a.order - b.order || a.label.localeCompare(b.label),
    )
    return { chapters, counts }
  }, [nodes])

  const fitToView = useCallback(() => {
    if (canvasMode === "heatmap") return
    const vp = viewportRef.current
    if (!vp) return
    const targetW = canvasMode === "graph" ? graphLayout.width : mindMapLayout.width
    const targetH = canvasMode === "graph" ? graphLayout.height : mindMapLayout.height
    const availW = Math.max(320, vp.clientWidth - 24)
    const availH = Math.max(260, vp.clientHeight - 20)
    const nextZoom = Math.max(0.55, Math.min(1.0, Math.min(availW / targetW, availH / targetH)))
    const nextX = Math.max(14, (vp.clientWidth - targetW * nextZoom) / 2)
    const rawY = (vp.clientHeight - targetH * nextZoom) / 2
    const nextY = Math.max(12, Math.min(28, rawY))
    setZoom(Number(nextZoom.toFixed(2)))
    setPan({ x: Math.round(nextX), y: Math.round(nextY) })
  }, [canvasMode, graphLayout.width, graphLayout.height, mindMapLayout.width, mindMapLayout.height])

  useEffect(() => {
    fitToView()
  }, [fitToView, nodes.length])

  const focusId = hoveredNodeId ?? selectedNodeId
  const highlightedIds = useMemo(() => {
    if (!focusId) return null
    const set = new Set<string>([focusId])
    for (const e of edges) {
      if (e.from_node_id === focusId) set.add(e.to_node_id)
      if (e.to_node_id === focusId) set.add(e.from_node_id)
    }
    return set
  }, [focusId, edges])

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest("button")) return
    dragRef.current = {
      active: true,
      startX: e.clientX,
      startY: e.clientY,
      origX: pan.x,
      origY: pan.y,
      moved: false,
    }
    e.currentTarget.setPointerCapture(e.pointerId)
  }

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragRef.current.active) return
    const dx = e.clientX - dragRef.current.startX
    const dy = e.clientY - dragRef.current.startY
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) dragRef.current.moved = true
    setPan({ x: dragRef.current.origX + dx, y: dragRef.current.origY + dy })
  }

  const handlePointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragRef.current.active) return
    dragRef.current.active = false
    try {
      e.currentTarget.releasePointerCapture(e.pointerId)
    } catch {
      // ignore
    }
  }

  const zoomAroundPoint = useCallback((nextZoomRaw: number, cx: number, cy: number) => {
    const curZoom = zoomRef.current
    const curPan = panRef.current
    const nextZoom = Math.max(0.35, Math.min(2.2, Number(nextZoomRaw.toFixed(3))))
    if (Math.abs(nextZoom - curZoom) < 0.001) return
    const ratio = nextZoom / curZoom
    const nextPanX = Math.round(cx - (cx - curPan.x) * ratio)
    const nextPanY = Math.round(cy - (cy - curPan.y) * ratio)
    zoomRef.current = nextZoom
    panRef.current = { x: nextPanX, y: nextPanY }
    setZoom(nextZoom)
    setPan({ x: nextPanX, y: nextPanY })
  }, [])

  const zoomByStep = useCallback(
    (delta: number) => {
      const vp = viewportRef.current
      const cx = vp ? vp.clientWidth / 2 : 300
      const cy = vp ? vp.clientHeight / 2 : 220
      zoomAroundPoint(zoomRef.current + delta, cx, cy)
    },
    [zoomAroundPoint],
  )

  useEffect(() => {
    if (canvasMode === "heatmap") return
    const vp = viewportRef.current
    if (!vp) return
    const onNativeWheel = (e: WheelEvent) => {
      e.preventDefault()
      e.stopPropagation()
      const rect = vp.getBoundingClientRect()
      const mx = e.clientX - rect.left
      const my = e.clientY - rect.top
      const clampedDy = Math.max(-180, Math.min(180, e.deltaY))
      const factor = Math.exp(-clampedDy * 0.0018)
      zoomAroundPoint(zoomRef.current * factor, mx, my)
    }
    vp.addEventListener("wheel", onNativeWheel, { passive: false })
    return () => vp.removeEventListener("wheel", onNativeWheel)
  }, [canvasMode, zoomAroundPoint])

  useEffect(() => {
    if (!exportMenuOpen) return
    const onDown = (e: MouseEvent) => {
      if (exportMenuRef.current && !exportMenuRef.current.contains(e.target as Node)) {
        setExportMenuOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setExportMenuOpen(false)
    }
    document.addEventListener("mousedown", onDown)
    window.addEventListener("keydown", onKey)
    return () => {
      document.removeEventListener("mousedown", onDown)
      window.removeEventListener("keydown", onKey)
    }
  }, [exportMenuOpen])

  const handleExportImage = useCallback(
    async (format: "png" | "svg") => {
      setExportMenuOpen(false)
      setExportBusy(true)
      try {
        const theme = resolveExportTheme(shellRef.current)
        let svg = ""
        let modeSuffix = "先修关系图谱"
        if (canvasMode === "graph") {
          svg = buildPrerequisiteGraphSvg({
            notebookTitle,
            items: graphLayout.items,
            byId: graphLayout.byId,
            edges,
            width: graphLayout.width,
            height: graphLayout.height,
            colCount: graphLayout.colCount,
            nodeW: NODE_W,
            nodeH: NODE_H,
            padX: PAD_X,
            colGap: COL_GAP,
            nodeTypeShort: NODE_TYPE_SHORT,
            radarMeta: RADAR_STATE_META,
            priorityMeta: PRIORITY_TIER_META,
            theme,
          })
          modeSuffix = "先修关系图谱"
        } else if (canvasMode === "mindmap") {
          svg = buildChapterMindMapSvg({
            notebookTitle,
            root: mindMapLayout.root,
            chapters: mindMapLayout.chapters,
            width: mindMapLayout.width,
            height: mindMapLayout.height,
            radarMeta: RADAR_STATE_META,
            priorityMeta: PRIORITY_TIER_META,
            theme,
          })
          modeSuffix = "章节思维导图"
        } else {
          svg = buildHeatmapSvg({
            notebookTitle,
            chapters: heatmapData.chapters,
            counts: heatmapData.counts,
            radarOrder: RADAR_STATE_ORDER,
            radarMeta: RADAR_STATE_META,
            priorityMeta: PRIORITY_TIER_META,
            theme,
          })
          modeSuffix = "章节排雷热力表"
        }
        const baseName = `${notebookTitle}_${modeSuffix}`
        if (format === "svg") {
          downloadSvgString(svg, baseName)
        } else {
          await downloadSvgAsPng(svg, baseName, 2)
        }
      } finally {
        setExportBusy(false)
      }
    },
    [canvasMode, edges, graphLayout, heatmapData, mindMapLayout, notebookTitle],
  )

  return (
    <div ref={shellRef} className="sn-kg-canvas-shell" data-testid="concept-graph-canvas">
      <div className="sn-kg-toolbar">
        <button className="sn-btn fusion-outline" onClick={()=>setOutlineOpen(true)}>大纲</button>
        {outlineOpen && <ChatSheet className="fusion-create" aria-label="图谱大纲" dismiss={()=>setOutlineOpen(false)}>
          <h3>{notebookTitle}</h3>
          <ol>{nodes.map(node=><li key={node.id}><button onClick={()=>{onSelectNode(node.id);setOutlineOpen(false)}}>{node.title}</button></li>)}</ol>
          <button onClick={()=>setOutlineOpen(false)}>返回画布</button>
        </ChatSheet>}
        <div className="sn-kg-mode-seg" role="group" aria-label="图谱展示形态">
          <button
            type="button"
            className={`sn-kg-seg-btn${canvasMode === "graph" ? " is-active" : ""}`}
            onClick={() => setCanvasMode("graph")}
            data-testid="kg-mode-graph"
          >
            <Network size={13} aria-hidden="true" />
            <span>先修关系图谱</span>
          </button>
          <button
            type="button"
            className={`sn-kg-seg-btn${canvasMode === "mindmap" ? " is-active" : ""}`}
            onClick={() => setCanvasMode("mindmap")}
            data-testid="kg-mode-mindmap"
          >
            <GitBranch size={13} aria-hidden="true" />
            <span>章节思维导图</span>
          </button>
          <button
            type="button"
            className={`sn-kg-seg-btn${canvasMode === "heatmap" ? " is-active" : ""}`}
            onClick={() => setCanvasMode("heatmap")}
            data-testid="kg-mode-heatmap"
          >
            <Grid3X3 size={13} aria-hidden="true" />
            <span>章节排雷热力表</span>
          </button>
        </div>

        {canvasMode === "heatmap" ? (
          <div className="sn-kg-legend">
            <span className="sn-kg-legend-item">方块底色 = 排雷状态 · 左上圆点 = 考试重要度</span>
          </div>
        ) : (
          <div className="sn-kg-legend">
            <span className="sn-kg-legend-item">
              <span className="sn-kg-line-sample is-dep" /> 先修流向
            </span>
            <span className="sn-kg-legend-item">
              <span className="sn-kg-line-sample is-contrast" /> 易混对比
            </span>
          </div>
        )}

        <div className="sn-kg-toolbar-right">
          {canvasMode !== "heatmap" && (
            <div className="sn-kg-zoom-controls">
              <button
                type="button"
                className="sn-kg-icon-btn"
                aria-label="缩小图谱"
                title="缩小图谱（也可在画布内直接滚轮缩放）"
                onClick={() => zoomByStep(-0.15)}
              >
                <Minus size={13} />
              </button>
              <span className="sn-kg-zoom-label" data-testid="kg-zoom-label">
                {Math.round(zoom * 100)}%
              </span>
              <button
                type="button"
                className="sn-kg-icon-btn"
                aria-label="放大图谱"
                title="放大图谱（也可在画布内直接滚轮缩放）"
                onClick={() => zoomByStep(0.15)}
              >
                <Plus size={13} />
              </button>
              <button
                type="button"
                className="sn-kg-icon-btn"
                aria-label="适应画布"
                title="适应画布"
                onClick={fitToView}
              >
                <Maximize2 size={13} />
              </button>
            </div>
          )}

          <div ref={exportMenuRef} className="sn-kg-export-wrap">
            <button
              type="button"
              className="sn-kg-export-btn"
              disabled={exportBusy || nodes.length === 0}
              onClick={() => setExportMenuOpen((v) => !v)}
              aria-haspopup="menu"
              aria-expanded={exportMenuOpen}
              data-testid="kg-export-btn"
              title="导出当前图谱为高清图片或矢量图"
            >
              <Download size={13} aria-hidden="true" />
              <span>{exportBusy ? "导出中…" : "导出图片"}</span>
            </button>
            {exportMenuOpen && (
              <div className="sn-kg-export-menu" role="menu" data-testid="kg-export-menu">
                <button
                  type="button"
                  role="menuitem"
                  className="sn-kg-export-item"
                  onClick={() => void handleExportImage("png")}
                  data-exam-export="png"
                  data-testid="kg-export-png"
                >
                  导出高清 PNG（2×）
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="sn-kg-export-item"
                  onClick={() => void handleExportImage("svg")}
                  data-exam-export="svg"
                  data-testid="kg-export-svg"
                >
                  导出矢量 SVG
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {canvasMode === "heatmap" ? (
        <div className="sn-kg-heatmap-wrap" data-testid="kg-heatmap-view">
          <div className="sn-kg-heatmap-summary" role="group" aria-label="按排雷状态筛选">
            <button
              type="button"
              className={`sn-kg-hm-filter-chip${heatmapFilter === "all" ? " is-active" : ""}`}
              onClick={() => setHeatmapFilter("all")}
            >
              <span>全部</span>
              <strong>{nodes.length}</strong>
            </button>
            {RADAR_STATE_ORDER.map((rs) => {
              const meta = RADAR_STATE_META[rs]
              return (
                <button
                  key={rs}
                  type="button"
                  className={`sn-kg-hm-filter-chip${heatmapFilter === rs ? " is-active" : ""}`}
                  style={{
                    ["--hm-color" as string]: meta.color,
                    ["--hm-bg" as string]: meta.softBg,
                    ["--hm-border" as string]: meta.borderColor,
                  }}
                  onClick={() => setHeatmapFilter((cur) => (cur === rs ? "all" : rs))}
                  data-testid={`kg-hm-filter-${rs}`}
                >
                  <span className="sn-kg-priority-dot" style={{ background: meta.color }} />
                  <span>{meta.label}</span>
                  <strong>{heatmapData.counts[rs]}</strong>
                </button>
              )
            })}
          </div>

          <div className="sn-kg-heatmap-rows">
            {heatmapData.chapters.map((ch) => {
              const gapCnt = ch.nodes.filter((n) => n.radar_state === "gap").length
              const clearedCnt = ch.nodes.filter(
                (n) => n.radar_state === "verified" || n.radar_state === "self_known",
              ).length
              return (
                <div key={`${ch.order}-${ch.label}`} className="sn-kg-heatmap-row">
                  <div className="sn-kg-heatmap-ch-col">
                    <strong className="sn-kg-heatmap-ch-title" title={ch.label}>
                      {ch.label}
                    </strong>
                    <span className="sn-kg-heatmap-ch-meta">
                      {gapCnt > 0 ? (
                        <span style={{ color: RADAR_STATE_META.gap.color, fontWeight: 600 }}>
                          {gapCnt} 漏洞 ·{" "}
                        </span>
                      ) : null}
                      已清 {clearedCnt}/{ch.nodes.length}
                    </span>
                  </div>
                  <div className="sn-kg-heatmap-tiles">
                    {ch.nodes.map((node) => {
                      const rs = node.radar_state ?? "untested"
                      const rMeta = RADAR_STATE_META[rs]
                      const pMeta =
                        PRIORITY_TIER_META[node.effective_priority_tier] ?? PRIORITY_TIER_META.gray
                      const isSelected = selectedNodeId === node.id
                      const isDim = heatmapFilter !== "all" && rs !== heatmapFilter
                      return (
                        <button
                          key={node.id}
                          type="button"
                          className={`sn-kg-heatmap-tile${isSelected ? " is-selected" : ""}${isDim ? " is-dim" : ""}`}
                          style={{
                            ["--hm-color" as string]: rMeta.color,
                            ["--hm-bg" as string]: rMeta.softBg,
                            ["--hm-border" as string]: rMeta.borderColor,
                          }}
                          onClick={() => onSelectNode(node.id)}
                          title={`${node.title} · ${rMeta.label}（${node.radar_evidence}）· 重要度：${pMeta.shortLabel}`}
                          data-testid={`kg-hm-tile-${node.id}`}
                        >
                          <div className="sn-kg-heatmap-tile-top">
                            <span
                              className="sn-kg-priority-dot"
                              style={{ background: pMeta.dotColor }}
                              title={`重要度：${pMeta.label}`}
                            />
                            <span className="sn-kg-heatmap-tile-title">{node.title}</span>
                          </div>
                          <span className="sn-kg-heatmap-tile-state" style={{ color: rMeta.color }}>
                            {node.radar_evidence || rMeta.label}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      ) : (
      <div
        ref={viewportRef}
        className="sn-kg-viewport"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
      >
        {canvasMode === "graph" ? (
          <div
            className="sn-kg-stage"
            style={{
              width: graphLayout.width,
              height: graphLayout.height,
              transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
            }}
          >
            {/* Subtle column stage headers */}
            {Array.from({ length: graphLayout.colCount }).map((_, idx) => (
              <div
                key={`col-${idx}`}
                className="sn-kg-col-hint"
                style={{ left: PAD_X + idx * COL_GAP, top: 10, width: NODE_W }}
              >
                {idx === 0 ? "基础先修" : idx === graphLayout.colCount - 1 ? "核心应用" : `进阶层级 ${idx + 1}`}
              </div>
            ))}

            {/* SVG Bezier Edges */}
            <svg
              className="sn-kg-edges-svg"
              width={graphLayout.width}
              height={graphLayout.height}
              aria-hidden="true"
            >
              <defs>
                <marker
                  id="sn-kg-arrow"
                  viewBox="0 0 10 10"
                  refX="8.5"
                  refY="5"
                  markerWidth="6"
                  markerHeight="6"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="currentColor" />
                </marker>
              </defs>
              {edges.map((edge) => {
                // depends_on: from_node depends on to_node -> visual arrow flows from prerequisite (to_node) -> dependent (from_node)
                const srcPos =
                  edge.relation === "depends_on"
                    ? graphLayout.byId.get(edge.to_node_id)
                    : graphLayout.byId.get(edge.from_node_id)
                const dstPos =
                  edge.relation === "depends_on"
                    ? graphLayout.byId.get(edge.from_node_id)
                    : graphLayout.byId.get(edge.to_node_id)
                if (!srcPos || !dstPos) return null

                const isHighlighted =
                  !focusId ||
                  edge.from_node_id === focusId ||
                  edge.to_node_id === focusId

                const sameCol = srcPos.col === dstPos.col
                let d: string
                if (sameCol) {
                  const x1 = srcPos.x + NODE_W
                  const y1 = srcPos.y + NODE_H / 2
                  const x2 = dstPos.x + NODE_W
                  const y2 = dstPos.y + NODE_H / 2
                  const bulge = 46
                  d = `M ${x1} ${y1} C ${x1 + bulge} ${y1}, ${x2 + bulge} ${y2}, ${x2} ${y2}`
                } else {
                  const leftToRight = srcPos.x <= dstPos.x
                  const x1 = leftToRight ? srcPos.x + NODE_W : srcPos.x
                  const y1 = srcPos.y + NODE_H / 2
                  const x2 = leftToRight ? dstPos.x : dstPos.x + NODE_W
                  const y2 = dstPos.y + NODE_H / 2
                  const cx = (x1 + x2) / 2
                  d = `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`
                }

                const strokeClass =
                  edge.relation === "contrasts_with"
                    ? "is-contrast"
                    : edge.relation === "extends"
                      ? "is-extends"
                      : "is-dep"

                return (
                  <path
                    key={edge.id}
                    d={d}
                    className={`sn-kg-edge-path ${strokeClass}${isHighlighted ? " is-active" : " is-dim"}`}
                    markerEnd={edge.relation === "contrasts_with" ? undefined : "url(#sn-kg-arrow)"}
                  />
                )
              })}
            </svg>

            {/* Interactive Concept Nodes */}
            {graphLayout.items.map(({ node, x, y }) => {
              const tier = PRIORITY_TIER_META[node.effective_priority_tier] ?? PRIORITY_TIER_META.gray
              const rMeta = RADAR_STATE_META[node.radar_state ?? "untested"]
              const isSelected = selectedNodeId === node.id
              const isDim = Boolean(highlightedIds && !highlightedIds.has(node.id))
              return (
                <button
                  key={node.id}
                  type="button"
                  className={`sn-kg-node${isSelected ? " is-selected" : ""}${isDim ? " is-dim" : ""}`}
                  style={{
                    left: x,
                    top: y,
                    width: NODE_W,
                    minHeight: NODE_H,
                    ["--kg-tier-color" as string]: tier.dotColor,
                    ["--kg-tier-bg" as string]: tier.softBg,
                  }}
                  onMouseEnter={() => setHoveredNodeId(node.id)}
                  onMouseLeave={() => setHoveredNodeId(null)}
                  onClick={() => onSelectNode(node.id)}
                  data-testid={`kg-node-${node.id}`}
                >
                  <div className="sn-kg-node-head">
                    <span
                      className="sn-kg-priority-dot"
                      style={{ background: tier.dotColor }}
                      title={tier.label}
                    />
                    <span className="sn-kg-node-title" title={node.title}>
                      {node.title}
                    </span>
                  </div>
                  <div className="sn-kg-node-meta">
                    <span className="sn-kg-mini-chip">{NODE_TYPE_SHORT[node.node_type]}</span>
                    {node.chapter_label && (
                      <span className="sn-kg-mini-chip is-ch" title={node.chapter_label}>
                        {node.chapter_label}
                      </span>
                    )}
                  </div>
                  <div className="sn-kg-node-radar-row">
                    <span
                      className="sn-kg-node-radar-pill"
                      style={{
                        color: rMeta.color,
                        background: rMeta.softBg,
                        borderColor: rMeta.borderColor,
                      }}
                    >
                      <span className="sn-kg-radar-dot" style={{ background: rMeta.color }} />
                      <span>{node.radar_evidence || rMeta.label}</span>
                    </span>
                  </div>
                </button>
              )
            })}
          </div>
        ) : (
          /* Interactive Chapter MindMap Tree Overview */
          <div
            className="sn-kg-stage"
            style={{
              width: mindMapLayout.width,
              height: mindMapLayout.height,
              transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
            }}
          >
            <svg
              className="sn-kg-edges-svg"
              width={mindMapLayout.width}
              height={mindMapLayout.height}
              aria-hidden="true"
            >
              {mindMapLayout.chapters.map((ch) => {
                const rx = mindMapLayout.root.x + mindMapLayout.root.w
                const ry = mindMapLayout.root.y + mindMapLayout.root.h / 2
                const cx = ch.x
                const cy = ch.y + ch.h / 2
                const mid1 = (rx + cx) / 2
                return (
                  <g key={`mm-g-${ch.key}`}>
                    <path
                      d={`M ${rx} ${ry} C ${mid1} ${ry}, ${mid1} ${cy}, ${cx} ${cy}`}
                      className="sn-kg-edge-path is-dep is-active"
                    />
                    {ch.leaves.map((leaf) => {
                      const sx = ch.x + ch.w
                      const sy = ch.y + ch.h / 2
                      const lx = leaf.x
                      const ly = leaf.y + leaf.h / 2
                      const mid2 = (sx + lx) / 2
                      return (
                        <path
                          key={`mm-e-${leaf.node.id}`}
                          d={`M ${sx} ${sy} C ${mid2} ${sy}, ${mid2} ${ly}, ${lx} ${ly}`}
                          className="sn-kg-edge-path is-extends is-active"
                        />
                      )
                    })}
                  </g>
                )
              })}
            </svg>

            <div
              className="sn-kg-mm-root"
              style={{
                left: mindMapLayout.root.x,
                top: mindMapLayout.root.y,
                width: mindMapLayout.root.w,
                height: mindMapLayout.root.h,
              }}
              title={notebookTitle}
            >
              {notebookTitle}
            </div>

            {mindMapLayout.chapters.map((ch) => (
              <div key={`mm-ch-${ch.key}`}>
                <div
                  className="sn-kg-mm-chapter"
                  style={{ left: ch.x, top: ch.y, width: ch.w, height: ch.h }}
                  title={ch.label}
                >
                  {ch.label}
                </div>
                {ch.leaves.map((leaf) => {
                  const tier =
                    PRIORITY_TIER_META[leaf.node.effective_priority_tier] ?? PRIORITY_TIER_META.gray
                  const rMeta = RADAR_STATE_META[leaf.node.radar_state ?? "untested"]
                  const isSelected = selectedNodeId === leaf.node.id
                  return (
                    <button
                      key={`mm-leaf-${leaf.node.id}`}
                      type="button"
                      className={`sn-kg-node is-compact${isSelected ? " is-selected" : ""}`}
                      style={{
                        left: leaf.x,
                        top: leaf.y,
                        width: leaf.w,
                        minHeight: leaf.h,
                        ["--kg-tier-color" as string]: tier.dotColor,
                        ["--kg-tier-bg" as string]: tier.softBg,
                      }}
                      onClick={() => onSelectNode(leaf.node.id)}
                    >
                      <div className="sn-kg-node-head">
                        <span
                          className="sn-kg-priority-dot"
                          style={{ background: tier.dotColor }}
                          title={tier.label}
                        />
                        <span className="sn-kg-node-title" title={leaf.node.title}>
                          {leaf.node.title}
                        </span>
                        <span
                          className="sn-kg-mm-radar-tag"
                          style={{ color: rMeta.color, background: rMeta.softBg }}
                        >
                          {rMeta.shortLabel}
                        </span>
                      </div>
                    </button>
                  )
                })}
              </div>
            ))}
          </div>
        )}
      </div>
      )}
    </div>
  )
}
