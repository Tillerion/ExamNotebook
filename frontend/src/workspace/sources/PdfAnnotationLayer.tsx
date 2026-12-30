import { HoldConfirmButton } from "../motion"
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react"
import {
  deleteSourceAnnotations,
  describeError,
  fetchSourceAnnotations,
  saveSourcePageAnnotations,
  type EllipseAnnotation,
  type LineAnnotation,
  type NoteAnnotation,
  type RectAnnotation,
  type SourceAnnotationItem,
  type StrokeAnnotation,
} from "./sourcesApi"

export type AnnotationTool =
  | "browse"
  | "highlighter"
  | "pen"
  | "line"
  | "dashed"
  | "rect"
  | "circle"
  | "note"
  | "eraser"

export type HighlighterDrawMode = "straight" | "free"

const PEN_COLORS = [
  { label: "朱红", value: "#dc2626" },
  { label: "深蓝", value: "#2563eb" },
  { label: "墨黑", value: "#111827" },
  { label: "松绿", value: "#16a34a" },
] as const

const HIGHLIGHTER_COLORS = [
  { label: "亮黄", value: "#facc15" },
  { label: "薄荷", value: "#4ade80" },
  { label: "浅粉", value: "#f472b6" },
  { label: "天蓝", value: "#60a5fa" },
] as const

const STROKE_WIDTHS = [
  { label: "细", value: 2.2 },
  { label: "中", value: 4.0 },
  { label: "粗", value: 6.5 },
] as const

const HIGHLIGHTER_WIDTHS = [
  { label: "细", value: 12 },
  { label: "标准", value: 18 },
  { label: "宽", value: 26 },
] as const

const HIGHLIGHTER_SNAP_DEG = 6

function makeId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID()
  }
  return `ann-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`
}

function clamp01(v: number): number {
  if (v < 0) return 0
  if (v > 1) return 1
  return Math.round(v * 10000) / 10000
}

function smoothPathD(points: ReadonlyArray<readonly [number, number]>): string {
  if (points.length === 0) return ""
  const sx = (p: readonly [number, number]) => (p[0] * 1000).toFixed(1)
  const sy = (p: readonly [number, number]) => (p[1] * 1000).toFixed(1)
  if (points.length === 1) {
    const x = sx(points[0])
    const y = sy(points[0])
    return `M ${x} ${y} L ${x} ${y}`
  }
  let d = `M ${sx(points[0])} ${sy(points[0])}`
  for (let i = 1; i < points.length - 1; i += 1) {
    const midX = (((points[i][0] + points[i + 1][0]) / 2) * 1000).toFixed(1)
    const midY = (((points[i][1] + points[i + 1][1]) / 2) * 1000).toFixed(1)
    d += ` Q ${sx(points[i])} ${sy(points[i])} ${midX} ${midY}`
  }
  const last = points[points.length - 1]
  d += ` L ${sx(last)} ${sy(last)}`
  return d
}

export function pointToSegmentDistance(
  px: number,
  py: number,
  x1: number,
  y1: number,
  x2: number,
  y2: number,
): number {
  const dx = x2 - x1
  const dy = y2 - y1
  const lenSq = dx * dx + dy * dy
  if (lenSq <= 1e-12) return Math.hypot(px - x1, py - y1)
  const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / lenSq))
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))
}

/**
 * Constrain a drag endpoint relative to origin using real container aspect ratio.
 * - `gentleHorizontalSnap`: snaps within ±6° of horizontal for smooth single-line highlighting.
 * - `shiftLock`: locks line angle to nearest 45° increment in visual pixel space.
 */
export function constrainLineEndpoint(
  origin: readonly [number, number],
  target: readonly [number, number],
  aspect: number,
  opts: { gentleHorizontalSnap?: boolean; shiftLock?: boolean } = {},
): [number, number] {
  const safeAspect = aspect > 0.05 ? aspect : 1
  const vx = (target[0] - origin[0]) * safeAspect
  const vy = target[1] - origin[1]
  const dist = Math.hypot(vx, vy)
  if (dist < 1e-6) return [clamp01(target[0]), clamp01(target[1])]

  if (opts.shiftLock) {
    const angle = Math.atan2(vy, vx)
    const snapped = Math.round(angle / (Math.PI / 4)) * (Math.PI / 4)
    const nx = origin[0] + (Math.cos(snapped) * dist) / safeAspect
    const ny = origin[1] + Math.sin(snapped) * dist
    return [clamp01(nx), clamp01(ny)]
  }

  if (opts.gentleHorizontalSnap) {
    const deg = (Math.atan2(Math.abs(vy), Math.abs(vx)) * 180) / Math.PI
    if (deg <= HIGHLIGHTER_SNAP_DEG) {
      return [clamp01(target[0]), clamp01(origin[1])]
    }
  }

  return [clamp01(target[0]), clamp01(target[1])]
}

/**
 * Compute normalized bounding box from origin to target; when `shiftLock` is true,
 * constrains width & height to match visually (true square / true circle) via aspect ratio.
 */
export function computeAspectBox(
  origin: readonly [number, number],
  target: readonly [number, number],
  aspect: number,
  shiftLock: boolean,
): { x: number; y: number; w: number; h: number } {
  const safeAspect = aspect > 0.05 ? aspect : 1
  let dx = target[0] - origin[0]
  let dy = target[1] - origin[1]
  if (shiftLock) {
    const visualSize = Math.max(Math.abs(dx) * safeAspect, Math.abs(dy))
    const signX = dx >= 0 ? 1 : -1
    const signY = dy >= 0 ? 1 : -1
    dx = (signX * visualSize) / safeAspect
    dy = signY * visualSize
  }
  const ex = clamp01(origin[0] + dx)
  const ey = clamp01(origin[1] + dy)
  return {
    x: Math.min(origin[0], ex),
    y: Math.min(origin[1], ey),
    w: Math.abs(ex - origin[0]),
    h: Math.abs(ey - origin[1]),
  }
}

export function hitTestItem(
  item: SourceAnnotationItem,
  nx: number,
  ny: number,
  radius = 0.022,
): boolean {
  if (item.type === "note") {
    return Math.hypot(item.x - nx, item.y - ny) <= 0.032
  }
  if (item.type === "rect") {
    const nearLeft = Math.abs(nx - item.x) <= radius && ny >= item.y - radius && ny <= item.y + item.h + radius
    const nearRight = Math.abs(nx - (item.x + item.w)) <= radius && ny >= item.y - radius && ny <= item.y + item.h + radius
    const nearTop = Math.abs(ny - item.y) <= radius && nx >= item.x - radius && nx <= item.x + item.w + radius
    const nearBottom = Math.abs(ny - (item.y + item.h)) <= radius && nx >= item.x - radius && nx <= item.x + item.w + radius
    return nearLeft || nearRight || nearTop || nearBottom
  }
  if (item.type === "line") {
    return pointToSegmentDistance(nx, ny, item.x1, item.y1, item.x2, item.y2) <= radius
  }
  if (item.type === "ellipse") {
    const rx = Math.max(item.rx, 1e-4)
    const ry = Math.max(item.ry, 1e-4)
    const normR = Math.hypot((nx - item.cx) / rx, (ny - item.cy) / ry)
    const minAxis = Math.min(rx, ry)
    if (minAxis < radius) {
      return Math.hypot(nx - item.cx, ny - item.cy) <= Math.max(rx, ry) + radius
    }
    const approxBorderDist = Math.abs(normR - 1) * minAxis
    return approxBorderDist <= radius
  }
  const hitR = item.type === "highlighter" ? Math.max(radius, 0.03) : radius
  if (item.points.length === 1) {
    return Math.hypot(item.points[0][0] - nx, item.points[0][1] - ny) <= hitR
  }
  for (let i = 1; i < item.points.length; i += 1) {
    const [x1, y1] = item.points[i - 1]
    const [x2, y2] = item.points[i]
    if (pointToSegmentDistance(nx, ny, x1, y1, x2, y2) <= hitR) {
      return true
    }
  }
  return false
}

export interface PdfAnnotationsController {
  penOnly: boolean
  setPenOnly: (value:boolean)=>void
  toolbarOpen: boolean
  setToolbarOpen: (open: boolean | ((prev: boolean) => boolean)) => void
  tool: AnnotationTool
  setTool: (tool: AnnotationTool) => void
  highlighterMode: HighlighterDrawMode
  setHighlighterMode: (mode: HighlighterDrawMode) => void
  highlighterWidth: number
  setHighlighterWidth: (width: number) => void
  color: string
  setColor: (color: string) => void
  strokeWidth: number
  setStrokeWidth: (width: number) => void
  visible: boolean
  setVisible: (v: boolean | ((prev: boolean) => boolean)) => void
  pagesMap: Record<number, SourceAnnotationItem[]>
  totalCount: number
  saveState: "idle" | "saving" | "saved" | "error"
  canUndo: boolean
  canRedo: boolean
  undo: () => void
  redo: () => void
  updatePageItems: (pageNumber: number, items: SourceAnnotationItem[]) => void
  clearPage: (pageNumber: number) => void
  clearAll: () => void
  cancelClear?: () => void
  clearNotice?: string
}

interface HistoryEntry {
  pageNumber: number
  before: SourceAnnotationItem[]
  after: SourceAnnotationItem[]
}

export function usePdfAnnotations(
  notebookId: string | undefined,
  sourceId: string | undefined,
  sourceVersion: number | undefined,
  enabled: boolean,
): PdfAnnotationsController {
  const [penOnly,setPenOnly]=useState(false)
  const [toolbarOpen, setToolbarOpen] = useState(false)
  const [tool, setToolState] = useState<AnnotationTool>("browse")
  const [highlighterMode, setHighlighterMode] = useState<HighlighterDrawMode>("straight")
  const [highlighterWidth, setHighlighterWidth] = useState<number>(HIGHLIGHTER_WIDTHS[1].value)
  const [penColor, setPenColor] = useState<string>(PEN_COLORS[0].value)
  const [highlighterColor, setHighlighterColor] = useState<string>(
    HIGHLIGHTER_COLORS[0].value,
  )
  const [strokeWidth, setStrokeWidth] = useState<number>(STROKE_WIDTHS[1].value)
  const [visible, setVisible] = useState(true)
  const [pagesMap, setPagesMap] = useState<Record<number, SourceAnnotationItem[]>>({})
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "error">("idle")
  const [undoStack, setUndoStack] = useState<HistoryEntry[]>([])
  const [redoStack, setRedoStack] = useState<HistoryEntry[]>([])

  const clearRef = useRef<AbortController | null>(null)
  const editVersion = useRef(0)
  const [clearing, setClearing] = useState(false)
  const [clearNotice, setClearNotice] = useState("")
  const cancelClear = useCallback(() => {
    if (!clearRef.current) return
    clearRef.current.abort()
    clearRef.current = null
    setClearing(false)
    setSaveState("idle")
    setClearNotice("已停止等待，批注可能已清空，请刷新核对。")
  }, [])
  const pagesMapRef = useRef(pagesMap)
  pagesMapRef.current = pagesMap
  const timersRef = useRef(new Map<number, {tid:number; flush:()=>void}>())

  useEffect(() => {
    const version = ++editVersion.current
    setClearNotice("")
    setClearing(false)
    setPagesMap({})
    setUndoStack([])
    setRedoStack([])
    setSaveState("idle")
    setToolState("browse")
    setToolbarOpen(false)

    if (!enabled || !notebookId || !sourceId) return
    const controller = new AbortController()
    fetchSourceAnnotations(notebookId, sourceId, controller.signal)
      .then((res) => {
        const next: Record<number, SourceAnnotationItem[]> = {}
        for (const [k, items] of Object.entries(res.pages || {})) {
          const num = Number(k)
          if (Number.isInteger(num) && num >= 1 && Array.isArray(items)) {
            next[num] = items
          }
        }
        if (!controller.signal.aborted && version === editVersion.current) setPagesMap(next)
      })
      .catch(() => {
        // Non-blocking: annotations fail gracefully without hindering reading.
      })
    return () => {
      controller.abort()
      editVersion.current++
      clearRef.current?.abort()
      clearRef.current = null
      // A hidden PDF pane may unmount before the debounce expires. Flush
      // against the original notebook/source captured when the edit was made.
      for (const {tid,flush} of timersRef.current.values()) {
        window.clearTimeout(tid)
        flush()
      }
      timersRef.current.clear()
    }
  }, [enabled, notebookId, sourceId, sourceVersion])

  const persistPage = useCallback(
    (pageNumber: number, items: SourceAnnotationItem[]) => {
      if (!notebookId || !sourceId) return
      cancelClear()
      const version = ++editVersion.current
      const existing = timersRef.current.get(pageNumber)
      if (existing !== undefined) {
        window.clearTimeout(existing.tid)
      }
      setSaveState("saving")
      const persist = (report:boolean) => {
        timersRef.current.delete(pageNumber)
        saveSourcePageAnnotations(notebookId, sourceId, pageNumber, items)
          .then(() => {if(report && version === editVersion.current)setSaveState("saved")})
          .catch(() => {if(report && version === editVersion.current)setSaveState("error")})
      }
      const tid=window.setTimeout(()=>persist(true),450)
      timersRef.current.set(pageNumber, {tid,flush:()=>persist(false)})
    },
    [notebookId, sourceId, cancelClear],
  )

  const updatePageItems = useCallback(
    (pageNumber: number, nextItems: SourceAnnotationItem[]) => {
      const prevItems = pagesMapRef.current[pageNumber] ?? []
      setPagesMap((prev) => {
        const copy = { ...prev }
        if (nextItems.length === 0) {
          delete copy[pageNumber]
        } else {
          copy[pageNumber] = nextItems
        }
        return copy
      })
      setUndoStack((prev) => [
        ...prev.slice(-49),
        { pageNumber, before: prevItems, after: nextItems },
      ])
      setRedoStack([])
      persistPage(pageNumber, nextItems)
    },
    [persistPage],
  )

  const undo = useCallback(() => {
    setUndoStack((prev) => {
      if (prev.length === 0) return prev
      const entry = prev[prev.length - 1]
      setPagesMap((pm) => {
        const copy = { ...pm }
        if (entry.before.length === 0) {
          delete copy[entry.pageNumber]
        } else {
          copy[entry.pageNumber] = entry.before
        }
        return copy
      })
      setRedoStack((r) => [...r.slice(-49), entry])
      persistPage(entry.pageNumber, entry.before)
      return prev.slice(0, -1)
    })
  }, [persistPage])

  const redo = useCallback(() => {
    setRedoStack((prev) => {
      if (prev.length === 0) return prev
      const entry = prev[prev.length - 1]
      setPagesMap((pm) => {
        const copy = { ...pm }
        if (entry.after.length === 0) {
          delete copy[entry.pageNumber]
        } else {
          copy[entry.pageNumber] = entry.after
        }
        return copy
      })
      setUndoStack((u) => [...u.slice(-49), entry])
      persistPage(entry.pageNumber, entry.after)
      return prev.slice(0, -1)
    })
  }, [persistPage])

  const clearPage = useCallback(
    (pageNumber: number) => {
      const current = pagesMapRef.current[pageNumber]
      if (!current || current.length === 0) return
      updatePageItems(pageNumber, [])
    },
    [updatePageItems],
  )

  const clearAll = useCallback(() => {
    if (!notebookId || !sourceId || clearRef.current) return
    const controller = new AbortController()
    clearRef.current = controller
    editVersion.current++
    setClearNotice("")
    setClearing(true)
    setSaveState("saving")
    for (const { tid } of timersRef.current.values()) window.clearTimeout(tid)
    timersRef.current.clear()
    deleteSourceAnnotations(notebookId, sourceId, undefined, controller.signal, sourceVersion)
      .then(() => {
        if (clearRef.current !== controller) return
        setPagesMap({})
        setUndoStack([])
        setRedoStack([])
        setSaveState("saved")
      })
      .catch(error => {
        if (clearRef.current !== controller) return
        setClearNotice(describeError(error, "清空结果未知，请刷新核对。"))
        setSaveState("error")
      })
      .finally(() => {
        if (clearRef.current !== controller) return
        clearRef.current = null
        setClearing(false)
      })
  }, [notebookId, sourceId, sourceVersion])

  const setTool = useCallback((nextTool: AnnotationTool) => {
    setToolState(nextTool)
    if (nextTool !== "browse") {
      setVisible(true)
    }
  }, [])

  const activeColor = tool === "highlighter" ? highlighterColor : penColor
  const setActiveColor = useCallback(
    (nextColor: string) => {
      if (tool === "highlighter") {
        setHighlighterColor(nextColor)
      } else {
        setPenColor(nextColor)
      }
    },
    [tool],
  )

  const totalCount = useMemo(
    () =>
      Object.values(pagesMap).reduce((sum, items) => sum + items.length, 0),
    [pagesMap],
  )

  return {
    toolbarOpen,
    setToolbarOpen,
    penOnly,setPenOnly,
    tool,
    setTool,
    highlighterMode,
    setHighlighterMode,
    highlighterWidth,
    setHighlighterWidth,
    color: activeColor,
    setColor: setActiveColor,
    strokeWidth,
    setStrokeWidth,
    visible,
    setVisible,
    pagesMap,
    totalCount,
    saveState,
    canUndo: undoStack.length > 0,
    canRedo: redoStack.length > 0,
    undo,
    redo,
    updatePageItems,
    clearPage,
    clearAll,
    cancelClear: clearing ? cancelClear : undefined,
    clearNotice,
  }
}

export function PdfAnnotationToolbar({
  controller,
}: {
  controller: PdfAnnotationsController
}) {
  const [brush,showBrush]=useState(false)
  if (!controller.toolbarOpen) return null
  const palette =
    controller.tool === "highlighter" ? HIGHLIGHTER_COLORS : PEN_COLORS

  const toolItems: Array<{ id: AnnotationTool; label: string; title?: string }> = [
    { id: "browse", label: "浏览", title: "正常阅读与划选文字" },
    { id: "highlighter", label: "荧光笔", title: "荧光笔高亮（默认直线微吸附，可切自由）" },
    { id: "pen", label: "画笔", title: "自由手绘笔迹" },
    { id: "line", label: "直线", title: "实线直线（按住 Shift 锁定 0°/45°/90°）" },
    { id: "dashed", label: "虚线", title: "虚线直线（按住 Shift 锁定 0°/45°/90°）" },
    { id: "rect", label: "矩形", title: "矩形框选（按住 Shift 画正方形）" },
    { id: "circle", label: "圆圈", title: "圆/椭圆圈注（按住 Shift 画正圆）" },
    { id: "note", label: "便签", title: "放置文字便签" },
    { id: "eraser", label: "橡皮擦", title: "点按或拖过任意批注即可擦除" },
  ]

  const showsColorPalette =
    controller.tool === "pen" ||
    controller.tool === "highlighter" ||
    controller.tool === "line" ||
    controller.tool === "dashed" ||
    controller.tool === "rect" ||
    controller.tool === "circle" ||
    controller.tool === "note"

  const showsStrokeWidth =
    controller.tool === "pen" ||
    controller.tool === "line" ||
    controller.tool === "dashed" ||
    controller.tool === "rect" ||
    controller.tool === "circle"

  return (
    <div
      data-testid="pdf-annotation-toolbar"
      data-brush={brush||undefined}
      role="toolbar"
      aria-label="非破坏性批注工具栏"
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: 6,
        padding: "6px 12px",
        borderBottom: "1px solid var(--sn-border, #e5e7eb)",
        background: "var(--sn-surface-subtle, #f8fafc)",
        fontSize: 12,
        flexShrink: 0,
      }}
    >
      <div className="sn-reader-view-switch" role="group" aria-label="批注工具">
        <button type="button" className="sn-reader-btn fusion-pen" aria-pressed={controller.penOnly}
          onClick={()=>controller.setPenOnly(!controller.penOnly)}>手指滚动</button>
        {toolItems.map((t) => (
          <button
            key={t.id}
            type="button"
            title={t.title}
            data-testid={`annotation-tool-${t.id}`}
            className={`sn-reader-btn${controller.tool === t.id ? " is-active" : ""}`}
            aria-pressed={controller.tool === t.id}
            onClick={() => controller.setTool(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <button className="reader-phone-only sn-reader-btn" aria-expanded={brush} onClick={()=>showBrush(!brush)}>笔刷</button>
      <button className="reader-phone-only sn-reader-btn" disabled={!controller.canUndo} onClick={controller.undo}>撤销</button>
      <button className="reader-phone-only sn-reader-btn" onClick={()=>{showBrush(false);controller.setTool("browse");controller.setToolbarOpen(false)}}>完成</button>
      {controller.tool === "highlighter" && (
        <>
          <div className="sn-reader-view-switch" role="group" aria-label="荧光笔绘制方式">
            <button
              type="button"
              data-testid="annotation-highlighter-straight"
              className={`sn-reader-btn${controller.highlighterMode === "straight" ? " is-active" : ""}`}
              aria-pressed={controller.highlighterMode === "straight"}
              title="拖拽绘制水平直荧光线（靠近水平自动轻吸附，方便整行勾画）"
              onClick={() => controller.setHighlighterMode("straight")}
            >
              直线
            </button>
            <button
              type="button"
              data-testid="annotation-highlighter-free"
              className={`sn-reader-btn${controller.highlighterMode === "free" ? " is-active" : ""}`}
              aria-pressed={controller.highlighterMode === "free"}
              title="自由手绘荧光笔（按住 Shift 也可临时拉直线）"
              onClick={() => controller.setHighlighterMode("free")}
            >
              自由
            </button>
          </div>
          <div className="sn-reader-view-switch" role="group" aria-label="荧光笔宽度">
            {HIGHLIGHTER_WIDTHS.map((w) => (
              <button
                key={w.label}
                type="button"
                className={`sn-reader-btn${controller.highlighterWidth === w.value ? " is-active" : ""}`}
                onClick={() => controller.setHighlighterWidth(w.value)}
              >
                {w.label}
              </button>
            ))}
          </div>
        </>
      )}

      {showsColorPalette && (
        <div
          style={{ display: "inline-flex", alignItems: "center", gap: 4, marginLeft: 4 }}
          aria-label="批注颜色"
        >
          {palette.map((c) => {
            const active = controller.color === c.value
            return (
              <button
                key={c.value}
                type="button"
                title={c.label}
                aria-label={`颜色：${c.label}`}
                aria-pressed={active}
                onClick={() => controller.setColor(c.value)}
                style={{
                  width: 18,
                  height: 18,
                  borderRadius: "50%",
                  border: active ? "2px solid #111827" : "1px solid rgba(0,0,0,0.22)",
                  background: c.value,
                  cursor: "pointer",
                  padding: 0,
                  boxSizing: "border-box",
                }}
              />
            )
          })}
        </div>
      )}

      {showsStrokeWidth && (
        <div className="sn-reader-view-switch" role="group" aria-label="线条粗细">
          {STROKE_WIDTHS.map((w) => (
            <button
              key={w.label}
              type="button"
              className={`sn-reader-btn${controller.strokeWidth === w.value ? " is-active" : ""}`}
              onClick={() => controller.setStrokeWidth(w.value)}
            >
              {w.label}
            </button>
          ))}
        </div>
      )}

      <div style={{ display: "inline-flex", alignItems: "center", gap: 4, marginLeft: "auto" }}>
        <button
          type="button"
          className="sn-reader-btn"
          disabled={!controller.canUndo}
          onClick={controller.undo}
          title="撤销上一步批注"
        >
          撤销
        </button>
        <button
          type="button"
          className="sn-reader-btn"
          disabled={!controller.canRedo}
          onClick={controller.redo}
          title="重做批注"
        >
          重做
        </button>
        <button
          type="button"
          className={`sn-reader-btn${!controller.visible ? " is-active" : ""}`}
          onClick={() => controller.setVisible((v) => !v)}
          data-testid="annotation-toggle-visibility"
        >
          {controller.visible ? "隐藏批注" : "显示批注"}
        </button>
        {controller.cancelClear ? (
          <button type="button" onClick={controller.cancelClear}>停止等待</button>
        ) : controller.totalCount > 0 && (
          <HoldConfirmButton
            label="清空全部"
            holdingLabel="松手取消…"
            doneLabel="正在清空…"
            hintText="长按以清空当前文档全部叠加批注"
            onConfirm={() => controller.clearAll()}
          />
        )}
        <span
          style={{
            color:
              controller.saveState === "error"
                ? "#dc2626"
                : "var(--sn-text-muted, #64748b)",
            fontSize: 11,
            marginLeft: 4,
          }}
          data-testid="annotation-save-status"
        >
          {controller.clearNotice || (controller.saveState === "saving"
            ? "保存中…"
            : controller.saveState === "saved"
              ? "已保存（不影响原件）"
              : controller.saveState === "error"
                ? "保存失败"
                : "叠加批注层 · 不修改原件")}
        </span>
      </div>
    </div>
  )
}

export function PdfPageAnnotationOverlay({
  pageNumber,
  controller,
}: {
  pageNumber: number
  controller: PdfAnnotationsController
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const items = controller.pagesMap[pageNumber] ?? []

  const [draftStroke, setDraftStroke] = useState<StrokeAnnotation | null>(null)
  const [draftRect, setDraftRect] = useState<RectAnnotation | null>(null)
  const [draftLine, setDraftLine] = useState<LineAnnotation | null>(null)
  const [draftEllipse, setDraftEllipse] = useState<EllipseAnnotation | null>(null)
  const [openNoteId, setOpenNoteId] = useState<string | null>(null)
  const dragOriginRef = useRef<[number, number] | null>(null)
  const erasingRef = useRef(false)
  const cancelled=useRef(false)
  const erased=useRef(new Set<string>())
  useEffect(()=>{
    const host=containerRef.current?.closest<HTMLElement>("[data-pdf-page]")
    if(!host)return
    function highlight(event:Event){
      const ranges=(event as CustomEvent<DOMRect[]>).detail
      const rect=host!.getBoundingClientRect()
      const strokes=ranges.filter(r=>r.width>1 && r.height>1).slice(0,80).map((r):StrokeAnnotation=>{
        const y=clamp01((r.top+r.height/2-rect.top)/rect.height)
        return {id:makeId(),type:"highlighter",color:"#facc15",width:18,opacity:.36,straight:true,
          points:[[clamp01((r.left-rect.left)/rect.width),y],[clamp01((r.right-rect.left)/rect.width),y]]}
      })
      if(strokes.length)controller.updatePageItems(pageNumber,[...items,...strokes])
    }
    host.addEventListener("reader-highlight",highlight)
    return ()=>host.removeEventListener("reader-highlight",highlight)
  },[items,controller,pageNumber])
  function cancelStroke(){
    cancelled.current=true
    erased.current.clear()
    dragOriginRef.current=null
    erasingRef.current=false
    setDraftStroke(null);setDraftLine(null);setDraftRect(null);setDraftEllipse(null)
  }
  useEffect(()=>{
    if(controller.tool==="browse")return
    const second=(e:PointerEvent)=>{if(e.pointerType==="touch" && !e.isPrimary)cancelStroke()}
    document.addEventListener("pointerdown",second,true)
    return ()=>document.removeEventListener("pointerdown",second,true)
  },[controller.tool])

  const getAspect = useCallback((): number => {
    const el = containerRef.current
    if (!el) return 1
    const rect = el.getBoundingClientRect()
    return rect.height > 0 ? rect.width / rect.height : 1
  }, [])

  const toNormalized = useCallback(
    (e: ReactPointerEvent): [number, number] | null => {
      const el = containerRef.current
      if (!el) return null
      const rect = el.getBoundingClientRect()
      if (rect.width <= 0 || rect.height <= 0) return null
      return [
        clamp01((e.clientX - rect.left) / rect.width),
        clamp01((e.clientY - rect.top) / rect.height),
      ]
    },
    [],
  )

  const handlePointerDown = useCallback(
    (e: ReactPointerEvent<SVGSVGElement>) => {
      if (controller.tool === "browse" || e.button !== 0) return
      const pt = toNormalized(e)
      if (!pt) return
      e.preventDefault()
      e.stopPropagation()

      if (controller.tool === "note") {
        const newNote: NoteAnnotation = {
          id: makeId(),
          type: "note",
          color: controller.color,
          x: pt[0],
          y: pt[1],
          text: "",
        }
        controller.updatePageItems(pageNumber, [...items, newNote])
        setOpenNoteId(newNote.id)
        return
      }

      if (controller.tool === "eraser") {
        erasingRef.current = true
        e.currentTarget.setPointerCapture(e.pointerId)
        if(e.pointerType==="touch"){
          for(const it of items)if(hitTestItem(it,pt[0],pt[1]))erased.current.add(it.id)
          return
        }
        const remaining = items.filter((it) => !hitTestItem(it, pt[0], pt[1]))
        if (remaining.length !== items.length) {
          controller.updatePageItems(pageNumber, remaining)
        }
        return
      }

      e.currentTarget.setPointerCapture(e.pointerId)
      dragOriginRef.current = pt

      if (controller.tool === "rect") {
        setDraftRect({
          id: makeId(),
          type: "rect",
          color: controller.color,
          width: controller.strokeWidth,
          x: pt[0],
          y: pt[1],
          w: 0,
          h: 0,
        })
        return
      }

      if (controller.tool === "line" || controller.tool === "dashed") {
        setDraftLine({
          id: makeId(),
          type: "line",
          color: controller.color,
          width: controller.strokeWidth,
          x1: pt[0],
          y1: pt[1],
          x2: pt[0],
          y2: pt[1],
          dashed: controller.tool === "dashed",
        })
        return
      }

      if (controller.tool === "circle") {
        setDraftEllipse({
          id: makeId(),
          type: "ellipse",
          color: controller.color,
          width: controller.strokeWidth,
          cx: pt[0],
          cy: pt[1],
          rx: 0,
          ry: 0,
        })
        return
      }

      const isHighlighter = controller.tool === "highlighter"
      const isStraightHighlight =
        isHighlighter && (controller.highlighterMode === "straight" || e.shiftKey)
      setDraftStroke({
        id: makeId(),
        type: isHighlighter ? "highlighter" : "pen",
        color: controller.color,
        width: isHighlighter ? controller.highlighterWidth : controller.strokeWidth,
        opacity: isHighlighter ? 0.36 : 0.94,
        points: isStraightHighlight ? [pt, pt] : [pt],
        ...(isStraightHighlight ? { straight: true } : {}),
      })
    },
    [controller, items, pageNumber, toNormalized],
  )

  const handlePointerMove = useCallback(
    (e: ReactPointerEvent<SVGSVGElement>) => {
      if (controller.tool === "browse") return
      const pt = toNormalized(e)
      if (!pt) return

      if (controller.tool === "eraser" && erasingRef.current) {
        if(e.pointerType==="touch"){
          for(const it of items)if(hitTestItem(it,pt[0],pt[1]))erased.current.add(it.id)
          return
        }
        const remaining = items.filter((it) => !hitTestItem(it, pt[0], pt[1]))
        if (remaining.length !== items.length) {
          controller.updatePageItems(pageNumber, remaining)
        }
        return
      }

      if (draftStroke) {
        const origin = dragOriginRef.current ?? draftStroke.points[0]
        const useStraight =
          draftStroke.type === "highlighter" &&
          (draftStroke.straight || e.shiftKey)
        if (useStraight && origin) {
          const endPt = constrainLineEndpoint(origin, pt, getAspect(), {
            gentleHorizontalSnap: !e.shiftKey,
            shiftLock: e.shiftKey,
          })
          setDraftStroke((prev) =>
            prev ? { ...prev, straight: true, points: [origin, endPt] } : null,
          )
          return
        }
        setDraftStroke((prev) => {
          if (!prev) return null
          const last = prev.points[prev.points.length - 1]
          if (last && Math.hypot(last[0] - pt[0], last[1] - pt[1]) < 0.0025) {
            return prev
          }
          return { ...prev, points: [...prev.points, pt] }
        })
        return
      }

      if (draftLine && dragOriginRef.current) {
        const origin = dragOriginRef.current
        const endPt = constrainLineEndpoint(origin, pt, getAspect(), {
          shiftLock: e.shiftKey,
        })
        setDraftLine((prev) =>
          prev ? { ...prev, x2: endPt[0], y2: endPt[1] } : null,
        )
        return
      }

      if (draftRect && dragOriginRef.current) {
        const box = computeAspectBox(dragOriginRef.current, pt, getAspect(), e.shiftKey)
        setDraftRect((prev) => (prev ? { ...prev, ...box } : null))
        return
      }

      if (draftEllipse && dragOriginRef.current) {
        const box = computeAspectBox(dragOriginRef.current, pt, getAspect(), e.shiftKey)
        setDraftEllipse((prev) =>
          prev
            ? {
                ...prev,
                cx: box.x + box.w / 2,
                cy: box.y + box.h / 2,
                rx: box.w / 2,
                ry: box.h / 2,
              }
            : null,
        )
      }
    },
    [
      controller,
      draftEllipse,
      draftLine,
      draftRect,
      draftStroke,
      getAspect,
      items,
      pageNumber,
      toNormalized,
    ],
  )

  const finishDrawing = useCallback(() => {
    erasingRef.current = false
    dragOriginRef.current = null
    if (draftStroke) {
      const committed = draftStroke
      setDraftStroke(null)
      if (committed.straight) {
        const [a, b] = committed.points
        if (a && b && Math.hypot(b[0] - a[0], b[1] - a[1]) >= 0.004) {
          controller.updatePageItems(pageNumber, [...items, committed])
        }
      } else if (committed.points.length >= 1) {
        controller.updatePageItems(pageNumber, [...items, committed])
      }
    }
    if (draftLine) {
      const committed = draftLine
      setDraftLine(null)
      if (Math.hypot(committed.x2 - committed.x1, committed.y2 - committed.y1) >= 0.005) {
        controller.updatePageItems(pageNumber, [...items, committed])
      }
    }
    if (draftRect) {
      const committed = draftRect
      setDraftRect(null)
      if (committed.w >= 0.006 || committed.h >= 0.006) {
        controller.updatePageItems(pageNumber, [...items, committed])
      }
    }
    if (draftEllipse) {
      const committed = draftEllipse
      setDraftEllipse(null)
      if (committed.rx >= 0.004 || committed.ry >= 0.004) {
        controller.updatePageItems(pageNumber, [...items, committed])
      }
    }
  }, [controller, draftEllipse, draftLine, draftRect, draftStroke, items, pageNumber])

  const activeDrawing = controller.tool !== "browse"
  const noteItems = useMemo(
    () =>
      items.filter((it): it is NoteAnnotation => it.type === "note"),
    [items],
  )

  if (!controller.visible && !activeDrawing) {
    return null
  }

  return (
    <div
      ref={containerRef}
      data-testid={`pdf-annotation-layer-${pageNumber}`}
      style={{
        position: "absolute",
        inset: 0,
        pointerEvents: "none",
        zIndex: 5,
      }}
    >
      <svg
        viewBox="0 0 1000 1000"
        preserveAspectRatio="none"
        onPointerDown={e=>{
          if(e.pointerType==="touch" && (controller.penOnly || !e.isPrimary))return
          cancelled.current=false
          if(controller.tool!=="note" || e.pointerType!=="touch")handlePointerDown(e)
        }}
        onPointerMove={e=>{if(!cancelled.current && (!controller.penOnly || e.pointerType!=="touch"))handlePointerMove(e)}}
        onPointerUp={e=>{
          if(cancelled.current || (e.pointerType==="touch" && (controller.penOnly || !e.isPrimary)))return
          if(controller.tool==="note" && e.pointerType==="touch")handlePointerDown(e)
          if(erased.current.size){
            controller.updatePageItems(pageNumber,items.filter(it=>!erased.current.has(it.id)))
            erased.current.clear()
          }
          finishDrawing()
        }}
        onPointerCancel={cancelStroke}
        style={{
          position: "absolute",
          inset: 0,
          width: "100%",
          height: "100%",
          pointerEvents: activeDrawing ? "auto" : "none",
          touchAction: activeDrawing && !controller.penOnly ? "none" : "pan-x pan-y",
          cursor:
            controller.tool === "eraser"
              ? "cell"
              : controller.tool === "note"
                ? "copy"
                : activeDrawing
                  ? "crosshair"
                  : "default",
        }}
      >
        {controller.visible &&
          items.map((item) => {
            if (item.type === "pen" || item.type === "highlighter") {
              return (
                <path
                  key={item.id}
                  d={smoothPathD(item.points)}
                  fill="none"
                  stroke={item.color}
                  strokeWidth={item.width}
                  strokeOpacity={item.opacity}
                  strokeLinecap={item.straight ? "butt" : "round"}
                  strokeLinejoin="round"
                  vectorEffect="non-scaling-stroke"
                  style={
                    item.type === "highlighter"
                      ? { mixBlendMode: "multiply" }
                      : undefined
                  }
                />
              )
            }
            if (item.type === "line") {
              return (
                <line
                  key={item.id}
                  x1={item.x1 * 1000}
                  y1={item.y1 * 1000}
                  x2={item.x2 * 1000}
                  y2={item.y2 * 1000}
                  stroke={item.color}
                  strokeWidth={item.width}
                  strokeLinecap="round"
                  strokeDasharray={item.dashed ? "8 6" : undefined}
                  vectorEffect="non-scaling-stroke"
                />
              )
            }
            if (item.type === "rect") {
              return (
                <rect
                  key={item.id}
                  x={item.x * 1000}
                  y={item.y * 1000}
                  width={item.w * 1000}
                  height={item.h * 1000}
                  fill={item.color}
                  fillOpacity={0.08}
                  stroke={item.color}
                  strokeWidth={item.width}
                  strokeDasharray={item.dashed ? "8 6" : undefined}
                  vectorEffect="non-scaling-stroke"
                  rx={4}
                />
              )
            }
            if (item.type === "ellipse") {
              return (
                <ellipse
                  key={item.id}
                  cx={item.cx * 1000}
                  cy={item.cy * 1000}
                  rx={item.rx * 1000}
                  ry={item.ry * 1000}
                  fill={item.color}
                  fillOpacity={0.07}
                  stroke={item.color}
                  strokeWidth={item.width}
                  strokeDasharray={item.dashed ? "8 6" : undefined}
                  vectorEffect="non-scaling-stroke"
                />
              )
            }
            return null
          })}

        {draftStroke && (
          <path
            d={smoothPathD(draftStroke.points)}
            fill="none"
            stroke={draftStroke.color}
            strokeWidth={draftStroke.width}
            strokeOpacity={draftStroke.opacity}
            strokeLinecap={draftStroke.straight ? "butt" : "round"}
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
            style={
              draftStroke.type === "highlighter"
                ? { mixBlendMode: "multiply" }
                : undefined
            }
          />
        )}

        {draftLine && (
          <line
            x1={draftLine.x1 * 1000}
            y1={draftLine.y1 * 1000}
            x2={draftLine.x2 * 1000}
            y2={draftLine.y2 * 1000}
            stroke={draftLine.color}
            strokeWidth={draftLine.width}
            strokeLinecap="round"
            strokeDasharray={draftLine.dashed ? "8 6" : undefined}
            strokeOpacity={0.85}
            vectorEffect="non-scaling-stroke"
          />
        )}

        {draftRect && (
          <rect
            x={draftRect.x * 1000}
            y={draftRect.y * 1000}
            width={draftRect.w * 1000}
            height={draftRect.h * 1000}
            fill={draftRect.color}
            fillOpacity={0.1}
            stroke={draftRect.color}
            strokeWidth={draftRect.width}
            strokeDasharray="6 4"
            vectorEffect="non-scaling-stroke"
            rx={4}
          />
        )}

        {draftEllipse && (
          <ellipse
            cx={draftEllipse.cx * 1000}
            cy={draftEllipse.cy * 1000}
            rx={draftEllipse.rx * 1000}
            ry={draftEllipse.ry * 1000}
            fill={draftEllipse.color}
            fillOpacity={0.1}
            stroke={draftEllipse.color}
            strokeWidth={draftEllipse.width}
            strokeDasharray="6 4"
            vectorEffect="non-scaling-stroke"
          />
        )}
      </svg>

      {controller.visible &&
        noteItems.map((note, idx) => {
          const isOpen = openNoteId === note.id
          return (
            <div
              key={note.id}
              style={{
                position: "absolute",
                left: `${note.x * 100}%`,
                top: `${note.y * 100}%`,
                transform: "translate(-50%, -50%)",
                pointerEvents: "auto",
                zIndex: isOpen ? 12 : 8,
              }}
            >
              <button
                type="button"
                data-testid={`annotation-note-pin-${note.id}`}
                title={note.text || "点击填写便签批注"}
                onClick={(e) => {
                  e.stopPropagation()
                  if (controller.tool === "eraser") {
                    controller.updatePageItems(
                      pageNumber,
                      items.filter((it) => it.id !== note.id),
                    )
                    return
                  }
                  setOpenNoteId(isOpen ? null : note.id)
                }}
                style={{
                  width: 24,
                  height: 24,
                  borderRadius: "50%",
                  border: "2px solid #ffffff",
                  background: note.color || "#f59e0b",
                  color: "#ffffff",
                  fontSize: 11,
                  fontWeight: 700,
                  boxShadow: "0 2px 6px rgba(15,23,42,0.28)",
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  padding: 0,
                }}
              >
                {idx + 1}
              </button>
              {isOpen && (
                <div
                  onClick={(e) => e.stopPropagation()}
                  style={{
                    position: "absolute",
                    top: 28,
                    left: note.x > 0.65 ? "auto" : 0,
                    right: note.x > 0.65 ? 0 : "auto",
                    width: 220,
                    background: "#fffbeb",
                    border: "1px solid #f59e0b",
                    borderRadius: 8,
                    padding: 8,
                    boxShadow: "0 8px 20px rgba(15,23,42,0.18)",
                  }}
                >
                  <textarea
                    autoFocus
                    rows={3}
                    placeholder="写下这一处的批注笔记…"
                    value={note.text}
                    onChange={(e) => {
                      const val = e.target.value
                      controller.updatePageItems(
                        pageNumber,
                        items.map((it) =>
                          it.id === note.id && it.type === "note"
                            ? { ...it, text: val }
                            : it,
                        ),
                      )
                    }}
                    style={{
                      width: "100%",
                      resize: "vertical",
                      border: "1px solid #fde68a",
                      borderRadius: 4,
                      padding: 6,
                      fontSize: 12,
                      background: "#ffffff",
                      color: "#1f2937",
                      boxSizing: "border-box",
                    }}
                  />
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      marginTop: 6,
                      gap: 6,
                    }}
                  >
                    <button
                      type="button"
                      className="sn-reader-btn"
                      style={{ color: "#dc2626" }}
                      onClick={() => {
                        setOpenNoteId(null)
                        controller.updatePageItems(
                          pageNumber,
                          items.filter((it) => it.id !== note.id),
                        )
                      }}
                    >
                      删除
                    </button>
                    <button
                      type="button"
                      className="sn-reader-btn is-active"
                      onClick={() => setOpenNoteId(null)}
                    >
                      完成
                    </button>
                  </div>
                </div>
              )}
            </div>
          )
        })}
    </div>
  )
}
