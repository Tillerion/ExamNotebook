import {GraphicPreview} from "../../WideViewer"
import { AutoGrowTextarea } from "../../components/AutoGrowTextarea"
import {useTouchWorkspace} from "../../ReaderBar"
import { ReadingTable } from "../../ReadingTable"
import { usePlotPinch } from "./usePlotPinch"
import { hasActiveTextSelection, useSwipePager } from "../../useSwipePager"
import { WideTools } from "../../WideTools"
import { usePaneActive } from "../../forge/paneActive"
import { ChatSheet } from "../ChatSheet"
import { Choice } from "./../../Choice"
import { WorkspaceImage } from "../../../cloud/Media"
import { useReadingPalette } from "../../readingPalette"
import {
  defineRegistry,
  useBoundProp,
  useStateStore,
  type ComponentRenderProps,
} from "@json-render/react"
import * as echarts from "echarts"
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  HelpCircle,
  Info,
  KeyRound,
  Lightbulb,
  Minus,
  RotateCcw,
  ShieldAlert,
  Sparkles,
} from "lucide-react"
import {
  Component,
  createContext,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ErrorInfo,
  type ReactNode,
} from "react"
import { formatCitationLocator } from "../api"
import {
  SafeMarkdownContent,
  SafePlainMathContent,
  KatexMath,
  type CitationDisplayMode,
} from "../SafeMarkdownContent"
import { MathTspans } from "../rich/RichDiagramBlock"
import { evaluateSafeExpr } from "../rich/safeExpr"
import {
  buildMonotoneCubicPath,
  computeNiceAxis,
  deriveShortCurveLabel,
  estimateTextWidthPx,
  formatNiceTick,
  placeAnnotationsWithoutOverlap,
  placeCurveShortLabels,
  SVG_LATEX_ROMAN_FONT_FAMILY,
  type Point2D,
} from "../rich/svgLayout"
import type { CitationSnapshot } from "../types"
import {
  gradeV4QuizQuestion,
  normalizeV4QuizQuestion,
  studyCatalog,
  type V4QuizQuestion,
} from "./catalog"
import { MermaidDiagramView } from "./MermaidDiagramView"

export interface V4EnvContextValue {
  notebookId?: string
  citations?: ReadonlyMap<string, CitationSnapshot>
  citationDisplay?: CitationDisplayMode
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  onAskFollowUp?: (prompt: string) => void
  onSelectClarify?: (payload: { optionId?: string; label: string; prompt: string }) => void
}

export const V4EnvContext = createContext<V4EnvContextValue>({})

const TabsContext = createContext<{
  activeTab: string
  setActiveTab: (id: string) => void
  registerDefault: (id: string) => void
} | null>(null)

interface BoundaryState {
  hasError: boolean
  message: string
}

export class V4ComponentBoundary extends Component<
  { componentType: string; resetKey?: string; children: ReactNode },
  BoundaryState
> {
  constructor(props: { componentType: string; resetKey?: string; children: ReactNode }) {
    super(props)
    this.state = { hasError: false, message: "" }
  }

  static getDerivedStateFromError(error: Error): BoundaryState {
    return {
      hasError: true,
      message: error?.message || "组件渲染异常",
    }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.warn(`[v4] Component <${this.props.componentType}> degraded:`, error, info.componentStack)
  }

  componentDidUpdate(prevProps: { resetKey?: string }) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, message: "" })
    }
  }

  render() {
    if (this.state.hasError) {
      return (
        <div
          className="sn-v4-degraded"
          role="note"
          data-v4-degraded={this.props.componentType}
        >
          <p className="sn-v4-degraded-title">
            组件 {this.props.componentType} 已局部降级
          </p>
          <p className="sn-v4-degraded-msg">{this.state.message}</p>
        </div>
      )
    }
    return this.props.children
  }
}

function withBoundary<P extends Record<string, unknown>>(
  typeName: string,
  RenderFn: (ctx: {
    props: P
    children?: ReactNode
    emit: (event: string) => void
    bindings?: Record<string, string>
    loading?: boolean
  }) => ReactNode,
) {
  return function WrappedV4Component(ctx: {
    props: P
    children?: ReactNode
    emit: (event: string) => void
    bindings?: Record<string, string>
    loading?: boolean
  }) {
    return (
      <V4ComponentBoundary componentType={typeName} resetKey={JSON.stringify(ctx.props)}>
        <RenderFn {...ctx} />
      </V4ComponentBoundary>
    )
  }
}

const GAP_MAP = { sm: "8px", md: "12px", lg: "18px" } as const
const ECHARTS_PALETTE_LIGHT = ["#145c52", "#1d57b8", "#b75437", "#8c5a18", "#623eb8"]
const ECHARTS_PALETTE_DARK = ["#56cbb8", "#7cb0ff", "#f19875", "#f0b36c", "#baa2ff"]

function parseChartNumber(val: unknown): number | null {
  if (typeof val === "number" && Number.isFinite(val)) return val
  if (typeof val === "string") {
    const cleaned = val.trim().replace(/,/g, "")
    const direct = Number(cleaned)
    if (cleaned && Number.isFinite(direct)) return direct
    const match = /-?\d+(?:\.\d+)?/.exec(cleaned)
    if (match) {
      const parsed = Number(match[0])
      if (Number.isFinite(parsed)) return parsed
    }
  }
  if (val && typeof val === "object" && "value" in (val as Record<string, unknown>)) {
    return parseChartNumber((val as Record<string, unknown>).value)
  }
  return null
}

function normalizeChartProps(rawProps: Record<string, unknown>): {
  title: string
  chartType: "line" | "bar" | "stacked_bar" | "area" | "scatter" | "pie"
  categories: string[]
  series: Array<{ name: string; values: number[]; type?: string; color?: string }>
  xLabel?: string
  yLabel?: string
  yUnit?: string
  height?: number
  caption?: string
  dataOrigin?: "course" | "derived" | "example"
} {
  const title = typeof rawProps.title === "string" && rawProps.title.trim() ? rawProps.title.trim() : "统计图表"
  const rawType = String(rawProps.chartType ?? rawProps.type ?? "bar").toLowerCase().trim()
  const validTypes = new Set(["line", "bar", "stacked_bar", "area", "scatter", "pie"])
  const chartType = (
    rawType === "column"
      ? "bar"
      : validTypes.has(rawType)
        ? rawType
        : "bar"
  ) as "line" | "bar" | "stacked_bar" | "area" | "scatter" | "pie"

  const rawCategories =
    rawProps.categories ??
    rawProps.labels ??
    (rawProps.xAxis && typeof rawProps.xAxis === "object" && !Array.isArray(rawProps.xAxis)
      ? (rawProps.xAxis as Record<string, unknown>).data
      : rawProps.xAxis)
  let categories: string[] = Array.isArray(rawCategories)
    ? rawCategories.map((c) => String(c ?? ""))
    : []

  const rawSeries = Array.isArray(rawProps.series) ? rawProps.series : []
  let series: Array<{ name: string; values: number[]; type?: string; color?: string }> = []

  for (let idx = 0; idx < rawSeries.length; idx += 1) {
    const item = rawSeries[idx]
    if (!item || typeof item !== "object") continue
    const rec = item as Record<string, unknown>
    const arr = Array.isArray(rec.values)
      ? rec.values
      : Array.isArray(rec.data)
        ? rec.data
        : Array.isArray(rec.points)
          ? rec.points
          : []
    const nums = arr.map((v) => parseChartNumber(v) ?? 0)
    // Support pie/bar series where data is [{ name: "单选", value: 10 }, ...]
    if (categories.length === 0 && arr.length > 0 && arr.every((v) => v && typeof v === "object" && "name" in (v as Record<string, unknown>))) {
      categories = arr.map((v) => String((v as Record<string, unknown>).name ?? ""))
    }
    series.push({
      name: typeof rec.name === "string" && rec.name.trim() ? rec.name.trim() : `系列 ${idx + 1}`,
      values: nums,
      type: typeof rec.type === "string" ? rec.type : undefined,
      color: typeof rec.color === "string" ? rec.color : undefined,
    })
  }

  // Fallback: top-level shorthand `data: [{ label/name/category, value }, ...]`
  if (series.length === 0 && Array.isArray(rawProps.data)) {
    const dataArr = rawProps.data as unknown[]
    if (dataArr.length > 0 && typeof dataArr[0] === "object" && dataArr[0] !== null) {
      const derivedCats: string[] = []
      const derivedVals: number[] = []
      for (const entry of dataArr) {
        if (!entry || typeof entry !== "object") continue
        const rec = entry as Record<string, unknown>
        const label = String(rec.name ?? rec.label ?? rec.category ?? rec.x ?? rec.time ?? "")
        const num = parseChartNumber(rec.value ?? rec.y ?? rec.score ?? rec.count ?? 0) ?? 0
        derivedCats.push(label)
        derivedVals.push(num)
      }
      if (derivedVals.length > 0) {
        if (categories.length === 0) categories = derivedCats
        series = [{ name: title, values: derivedVals }]
      }
    } else if (dataArr.length > 0) {
      const derivedVals = dataArr.map((v) => parseChartNumber(v) ?? 0)
      series = [{ name: title, values: derivedVals }]
    }
  }

  // Ensure categories length covers series values if categories was omitted
  if (categories.length === 0 && series.length > 0 && series[0].values.length > 0) {
    categories = series[0].values.map((_, i) => `#${i + 1}`)
  }

  return {
    title,
    chartType,
    categories,
    series,
    xLabel: typeof rawProps.xLabel === "string" ? rawProps.xLabel : undefined,
    yLabel: typeof rawProps.yLabel === "string" ? rawProps.yLabel : undefined,
    yUnit: typeof rawProps.yUnit === "string" ? rawProps.yUnit : undefined,
    height: typeof rawProps.height === "number" ? rawProps.height : undefined,
    caption: typeof rawProps.caption === "string" ? rawProps.caption : undefined,
    dataOrigin:
      rawProps.dataOrigin === "course" || rawProps.dataOrigin === "derived" || rawProps.dataOrigin === "example"
        ? rawProps.dataOrigin
        : undefined,
  }
}

export function EChartPanel(rawProps: Record<string, unknown>) {
  const {
    title,
    chartType,
    categories: safeCategories,
    series: safeSeries,
    xLabel,
    yLabel,
    yUnit,
    height,
    caption,
    dataOrigin,
  } = useMemo(() => normalizeChartProps(rawProps), [rawProps])
  const fullscreen = rawProps.fullscreen === true
  const overview = useTouchWorkspace() && !fullscreen
  const [zoom,setZoom]=useState(1)
  const changeZoom=(value:number)=>setZoom(Math.min(3,Math.max(1,Math.round(value*10)/10)))
  const pinch = usePlotPinch(zoom, changeZoom, fullscreen)
  const [expandedChart, setExpandedChart] = useState(false)
  const hostRef = useRef<HTMLDivElement>(null)
  const { dark: isDark, accent, ink, labelSize } = useReadingPalette()
  const [chartFailed, setChartFailed] = useState(false)

  const hasRenderableData =
    safeCategories.length > 0 &&
    safeSeries.length > 0 &&
    safeSeries.some((s) => s.values.length > 0)
  const palette = isDark
    ? ["#63d9b3","#84afff","#f5b05e","#e698d4",...ECHARTS_PALETTE_DARK,accent]
    : ["#168269","#365dc6","#bc630c","#b13984",...ECHARTS_PALETTE_LIGHT,accent]
  const [hiddenSeries, setHiddenSeries] = useState<string[]>([])
  const legends = chartType === "pie"
    ? safeCategories.map(name => ({ name, color: undefined }))
    : safeSeries
  const longest = safeCategories.reduce((max, s) => Math.max(max, s.length), 0)
  const [available,setAvailable]=useState(0)
  // Canvas edge labels can be truncated even when its element fits exactly.
  const compactPie=chartType==="pie" && available>0 && available<460
  const pieTotal=compactPie ? safeCategories.reduce((sum,name,index)=>
    hiddenSeries.includes(name) ? sum : sum + Number(safeSeries[0]?.values[index] ?? 0),0) : 0
  const [start,setStart]=useState(0)
  const groupWidth=Math.max(72,safeSeries.length*22,Math.min(10,longest)*labelSize+12)
  const capacity=Math.max(1,Math.floor((available-72)/groupWidth))
  const grouped=available>0 && chartType!=="pie" && (longest>5 || safeSeries.length>2 || safeCategories.length>4)
  const size=grouped?capacity:safeCategories.length
  const offset=grouped?Math.floor(Math.min(start,Math.max(0,safeCategories.length-1))/size)*size:0
  const fitColumns = overview || grouped || chartType !== "pie" && safeCategories.length <= 4 && longest <= 5 && safeSeries.length <= 2
  const [overflowing, setOverflowing] = useState(false)
  const [point, setPoint] = useState("")
  const chartWidth = fitColumns || (available && chartType==="pie") ? 0 : Math.min(5600, Math.max(340, chartType === "pie" ? 540 :
    120 + safeCategories.length * (Math.min(10, Math.max(4, longest)) * labelSize + 16)))
  const chartHeight = Math.max(250, Math.min(520, Number.isFinite(height) ? Number(height) : 280))
    + Math.min(8, Math.ceil(longest / 10)) * labelSize

  const paneActive=usePaneActive()
  const [parked,setParked]=useState(false)
  const [outside,setOutside]=useState(false)
  useEffect(()=>{
    const el=hostRef.current
    const list=el?.closest(".sn-journal-messages")
    if(!el || !list || list.children.length<24 || !window.IntersectionObserver)return
    const observer=new IntersectionObserver(([entry])=>setOutside(!entry.isIntersecting),{rootMargin:"900px"})
    observer.observe(el)
    return ()=>observer.disconnect()
  },[hasRenderableData])
  useEffect(()=>{
    const el=hostRef.current
    if(!el || typeof ResizeObserver==="undefined")return
    const observer=new ResizeObserver(()=>{
      const touch=el.closest("[data-fusion]:not([data-fusion=desktop])")
      setAvailable(chartType==="pie" || touch ? el.parentElement?.clientWidth || 0 : 0)
      setParked(!!touch && !el.getClientRects().length)
    })
    observer.observe(el)
    if(el.parentElement)observer.observe(el.parentElement)
    return ()=>observer.disconnect()
  },[hasRenderableData,chartType])
  useEffect(() => {
    const el = hostRef.current
    if (!paneActive || !el || !hasRenderableData || parked || outside || expandedChart) return
    let instance: echarts.ECharts | null = null
    let ro: ResizeObserver | null = null
    try {
      instance = echarts.init(el, undefined, { renderer: "canvas" })
      const textStyle = { fontFamily: '"Microsoft YaHei", "PingFang SC", system-ui, sans-serif', fontSize: labelSize, color: ink }
      const muted = isDark ? "#a1aeb8" : "#4a5954"
      const gridLine = isDark ? "#313940" : "#e3e8e5"

      // Keep native chart tooltips within the visible portion of a wide figure.
      const position: echarts.TooltipComponentOption["position"] = (point, _params, _el, _rect, size) => {
        const scroller = el.parentElement!
        const left = scroller.scrollLeft
        const right = left + scroller.clientWidth - size.contentSize[0]
        const x = point[0] + 12 > right ? point[0] - size.contentSize[0] - 12 : point[0] + 12
        return [Math.max(left, Math.min(x, right)), point[1] + 12]
      }
      const legend = { show: false, selected: Object.fromEntries(hiddenSeries.map(name => [name, false])) }
      const option: echarts.EChartsOption =
        chartType === "pie"
          ? {
              color: palette,
              textStyle,
              tooltip: { triggerOn:fullscreen || window.matchMedia("(pointer: coarse)").matches?"click":"mousemove|click|mousewheel", trigger: "item", confine: true, renderMode: "richText", position },
              legend,
              series: [
                {
                  name: safeSeries[0]?.name || title,
                  type: "pie",
                  radius: ["36%", "68%"],
                  label: { show: !compactPie, color: ink, formatter: "{d}%" },
                  data: safeCategories.map((cat, idx) => ({
                    name: cat,
                    value: Number(safeSeries[0]?.values?.[idx] ?? 0),
                  })),
                },
              ],
            }
          : {
              color: palette,
              textStyle,
              tooltip: { triggerOn:fullscreen || window.matchMedia("(pointer: coarse)").matches?"click":"mousemove|click|mousewheel", trigger: "axis", confine: true, renderMode: "richText", position },
              legend,
              grid: {
                left: fitColumns ? 8 : 44,
                right: 18,
                top: 28,
                bottom: 16,
                containLabel: true,
              },
              xAxis: {
                type: "category",
                data: overview ? safeCategories : safeCategories.slice(offset,offset+size),
                axisLabel: {
                  color: muted,
                  fontSize: labelSize,
                  interval: overview || chartWidth === 5600 ? "auto" : 0,
                  formatter: (label: string) => label.replace(/(.{10})(?=.)/gu, "$1\n"),
                },
                axisLine: { lineStyle: { color: gridLine } },
              },
              yAxis: {
                type: "value",
                axisLabel: { color: muted, fontSize: labelSize },
                splitLine: { lineStyle: { color: gridLine, type: "dashed" } },
              },
              series: safeSeries.map((s, sIdx) => {
                const effType =
                  s.type ||
                  (chartType === "area"
                    ? "line"
                    : chartType === "stacked_bar"
                      ? "bar"
                      : chartType)
                const isBar = effType === "bar"
                return {
                  name: s.name,
                  type: effType === "area" ? "line" : (effType as "line" | "bar" | "scatter"),
                  stack: chartType === "stacked_bar" ? "total" : undefined,
                  barMaxWidth: isBar ? 42 : undefined,
                  barCategoryGap: fitColumns ? "12%" : undefined,
                  barGap: fitColumns ? "30%" : undefined,
                  areaStyle: chartType === "area" || s.type === "area" ? { opacity: 0.18 } : undefined,
                  smooth: effType === "line" || chartType === "area",
                  label:
                    isBar && safeCategories.length <= 12 && safeSeries.length <= 2
                      ? {
                          show: true,
                          position: "top",
                          color: muted,
                          fontSize: 11,
                        }
                      : undefined,
                  itemStyle: {
                    color: s.color || palette[sIdx % palette.length],
                    ...(isBar ? { borderRadius: [4, 4, 0, 0] } : {}),
                  },
                  data: overview ? s.values : s.values.slice(offset,offset+size),
                }
              }),
            }
      instance.setOption({ ...option, animation: false })
      setPoint("")
      instance.on("click", (event) => {
        if (event.componentType === "series") setPoint([event.name, event.seriesName, String(event.value) + (yUnit || "")].join(" · "))
      })
      const checkOverflow = () => setOverflowing(el.clientWidth > (el.parentElement?.clientWidth ?? 0) + 1)
      checkOverflow()
      if (typeof ResizeObserver !== "undefined") {
        let lastW = Math.round(el.clientWidth)
        ro = new ResizeObserver(() => {
          checkOverflow()
          const nextW = Math.round(el.clientWidth)
          if (nextW <= 0 || Math.abs(nextW - lastW) < 2) return
          lastW = nextW
          instance?.resize({ width: nextW })
        })
        ro.observe(el)
        if (el.parentElement) ro.observe(el.parentElement)
      }
      setChartFailed(false)
    } catch {
      setChartFailed(true)
    }
    return () => {
      ro?.disconnect()
      instance?.dispose()
    }
  }, [compactPie,overview,offset,size,paneActive,outside,parked,expandedChart,fullscreen,title, chartType, safeCategories, safeSeries, hasRenderableData, xLabel, yLabel, yUnit, isDark, accent, ink, labelSize, chartHeight, chartWidth, hiddenSeries])

  const env = useContext(V4EnvContext)
  return (
    <section className="sn-v4-block sn-v4-chart" data-v4-component="Chart" aria-label={`图表：${title}`}>
      <div className="sn-v4-block-head">
        <div className="sn-v4-block-title-row">
          <h4 className="sn-v4-block-title">
            <SafePlainMathContent as="span" content={title} citationDisplay={env.citationDisplay} />
          </h4>
          {dataOrigin && (
            <span className="sn-v4-badge">
              {dataOrigin === "course"
                ? "资料原文"
                : dataOrigin === "derived"
                  ? "基于资料计算"
                  : "教学示例"}
            </span>
          )}
        </div>
      </div>

      {paneActive && expandedChart && <ChatSheet className="fusion-chart" aria-label="全屏读图" dismiss={()=>setExpandedChart(false)}>
        <button className="sn-btn" onClick={()=>setExpandedChart(false)}>关闭</button>
        <EChartPanel {...rawProps} fullscreen/>
        <details><summary>查看数据</summary>
          {safeCategories.map((category,index)=><p key={index}>{category} · {safeSeries.map(s=>s.name+" "+(s.values[index]??"—")).join("，")}</p>)}
        </details>
      </ChatSheet>}
      {chartFailed || !hasRenderableData ? (
        <div className="sn-v4-degraded" role="note">
          图表暂无可绘制的数值数据（{safeSeries.length} 组序列，{safeCategories.length} 项分类）。
        </div>
      ) : (
        <>
          {(yLabel || yUnit) && <div className="sn-chart-axis">{[yLabel, yUnit].filter(Boolean).join(" · ")}</div>}
          {(legends.length > 1 || compactPie) && (
            <div className="sn-chart-legend" role="group" aria-label="图例" style={{ fontSize: labelSize }}>
              {legends.map(({ name, color }, index) => (
                <button type="button" key={index} aria-pressed={!hiddenSeries.includes(name)}
                  onClick={() => setHiddenSeries(prev => prev.includes(name) ? prev.filter(n => n !== name) : [...prev, name])}>
                  <i aria-hidden="true" style={{ backgroundColor: color || palette[index % palette.length] }} />
                  {name}
                  {pieTotal>0 && !hiddenSeries.includes(name) &&
                    <span>{(100*Number(safeSeries[0]?.values[index] ?? 0)/pieTotal).toFixed(2)}%</span>}
                </button>
              ))}
            </div>
          )}
          {grouped && <div className="chart-pages">
            <button disabled={!offset} onClick={()=>{setPoint("");setStart(Math.max(0,offset-size))}}>上一组</button>
            <span>{overview && "明细 "}{offset+1}–{Math.min(offset+size,safeCategories.length)} / {safeCategories.length}</span>
            <button disabled={offset+size>=safeCategories.length} onClick={()=>{setPoint("");setStart(offset+size)}}>下一组</button>
          </div>}

          {fullscreen && <div className="plot-zoom">
            <button aria-label="缩小图表" onClick={()=>changeZoom(zoom-.25)}>−</button>
            <button aria-label="复位图表" onClick={()=>setZoom(1)}>{Math.round(zoom*100)}%</button>
            <button aria-label="放大图表" onClick={()=>changeZoom(zoom+.25)}>＋</button>
          </div>}
          {!fullscreen && <WideTools always>
            <button className="sn-btn fusion-chart-open" aria-label="全屏读图" onClick={()=>setExpandedChart(true)}>{overflowing?"完整查看":"全屏读图"}</button>
          </WideTools>}
          <div {...pinch} className="sn-chart-scroll" tabIndex={0} role="region" aria-label="图表绘图区">
            <div ref={hostRef} className="sn-v4-echarts-host"
              style={{width:zoom*100+"%",maxWidth:fullscreen?"none":undefined,minWidth:chartWidth*zoom,height:chartHeight*zoom}} />
          </div>
          {grouped && safeCategories.slice(offset,offset+size).map((name,i)=><p key={i}>{name} · {safeSeries.map(s=>s.name+" "+(s.values[offset+i]??"—")+(yUnit||"")).join("，")}</p>)}
          {point && <output className="sn-chart-point">{point}</output>}
          {xLabel && <div className="sn-chart-axis">{xLabel}</div>}
        </>
      )}
      {caption && (
        <p className="sn-v4-caption">
          <SafePlainMathContent as="span" content={caption} citationDisplay={env.citationDisplay} />
        </p>
      )}
    </section>
  )
}

function CoordinatePlotView({
  title,
  xLabel = "x",
  yLabel = "y",
  xMin = 0,
  xMax = 100,
  yMin = 0,
  yMax = 100,
  params = {},
  curves = [],
  shadedRegions = [],
  keyPoints = [],
  summaryFormula,
  caption,
}: {
  title: string
  xLabel?: string
  yLabel?: string
  xMin?: number
  xMax?: number
  yMin?: number
  yMax?: number
  params?: Record<string, number>
  curves: Array<{
    name: string
    shortLabel?: string
    expr: string
    xFromExpr?: string
    xToExpr?: string
    style?: "solid" | "dashed"
    tone?: "primary" | "secondary" | "tertiary"
    color?: string
  }>
  shadedRegions?: Array<{
    label: string
    topExpr: string
    bottomExpr: string
    xFromExpr: string
    xToExpr: string
    tone?: "accent" | "warm" | "muted"
  }>
  keyPoints?: Array<{
    label: string
    xExpr: string
    yExpr: string
    marker?: boolean
  }>
  summaryFormula?: string
  caption?: string
}) {
  const arrowId = useId()
  const env = useContext(V4EnvContext)
  const safeParams = useMemo(() => {
    const out: Record<string, number> = {}
    for (const [k, v] of Object.entries(params ?? {})) {
      if (typeof v === "number" && Number.isFinite(v)) out[k] = v
      else if (typeof v === "string" && Number.isFinite(Number(v))) out[k] = Number(v)
    }
    return out
  }, [params])

  const axes = useMemo(
    () => ({
      x: computeNiceAxis(Number.isFinite(xMin) ? xMin : 0, Number.isFinite(xMax) ? xMax : 100, 6),
      y: computeNiceAxis(Number.isFinite(yMin) ? yMin : 0, Number.isFinite(yMax) ? yMax : 100, 6),
    }),
    [xMin, xMax, yMin, yMax],
  )

  const safeCurves = Array.isArray(curves) ? curves : []
  const safeRegions = Array.isArray(shadedRegions) ? shadedRegions : []
  const safePoints = Array.isArray(keyPoints) ? keyPoints : []

  const width = 620
  const padL = 68
  const padR = 34
  const padB = 46
  const plotW = width - padL - padR

  let legendRow = 0
  let legendX = 0
  const legend = safeCurves.map((curve) => {
    const itemWidth = 26 + estimateTextWidthPx(curve.name, 11.5) + 18
    if (legendX > 0 && legendX + itemWidth > plotW) {
      legendRow += 1
      legendX = 0
    }
    const item = { curve, x: legendX, y: legendRow * 20 }
    legendX += itemWidth
    return item
  })
  const legendHeight = legend.length ? 22 + legendRow * 20 : 0
  const padT = 30 + legendHeight
  const height = 326 + legendHeight
  const plotH = height - padT - padB

  const toX = (x: number) => padL + ((x - axes.x.min) / (axes.x.max - axes.x.min)) * plotW
  const toY = (y: number) => padT + ((axes.y.max - y) / (axes.y.max - axes.y.min)) * plotH

  const TONE_COLORS = {
    primary: "var(--sn-diagram-primary, #1d57b8)",
    secondary: "var(--sn-diagram-secondary, #d97706)",
    tertiary: "var(--sn-diagram-tertiary, #145c52)",
  } as const
  const CURVE_PALETTE = [
    "var(--sn-diagram-primary, #1d57b8)",
    "var(--sn-diagram-secondary, #d97706)",
    "var(--sn-diagram-tertiary, #145c52)",
    "var(--sn-diagram-quaternary, #7c3aed)",
    "var(--sn-diagram-quinary, #dc2626)",
  ] as const
  const resolveCurveColor = (
    curve: { color?: string; tone?: "primary" | "secondary" | "tertiary" },
    idx: number,
  ): string => {
    if (
      typeof curve.color === "string" &&
      /^(?:#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|hsla?\([^)]+\)|var\(--[a-zA-Z0-9_-]+(?:,\s*[^)]+)?\))$/.test(
        curve.color.trim(),
      )
    ) {
      return curve.color.trim()
    }
    if (curve.tone && curve.tone in TONE_COLORS) {
      return TONE_COLORS[curve.tone]
    }
    return CURVE_PALETTE[idx % CURVE_PALETTE.length]
  }
  const REGION_FILLS = {
    accent: "rgba(38, 128, 108, 0.14)",
    warm: "rgba(196, 86, 54, 0.16)",
    muted: "rgba(100, 118, 134, 0.12)",
  } as const

  const evaluated = useMemo(() => {
    const SAMPLES = 48
    const sampledCurves = safeCurves.map((curve) => {
      const rawLo = curve.xFromExpr?.trim()
        ? evaluateSafeExpr(curve.xFromExpr, safeParams)
        : axes.x.min
      const rawHi = curve.xToExpr?.trim()
        ? evaluateSafeExpr(curve.xToExpr, safeParams)
        : axes.x.max
      const segments: Point2D[][] = [[]]
      if (rawLo === null || rawHi === null) return { curve, segments: [] }
      const lo = Math.max(axes.x.min, Math.min(rawLo, rawHi))
      const hi = Math.min(axes.x.max, Math.max(rawLo, rawHi))
      if (hi > lo) {
        const step = (hi - lo) / SAMPLES
        for (let i = 0; i <= SAMPLES; i++) {
          const x = lo + i * step
          const y = evaluateSafeExpr(curve.expr, { ...safeParams, x })
          const segment = segments[segments.length - 1]
          const margin = (axes.y.max - axes.y.min) * 0.25
          if (y !== null && y >= axes.y.min - margin && y <= axes.y.max + margin) {
            segment.push({
              x: toX(x),
              y: Math.max(padT, Math.min(height - padB, toY(y))),
            })
          } else if (segment.length) {
            segments.push([])
          }
        }
      }
      return { curve, segments: segments.filter((pts) => pts.length >= 2) }
    })

    const evaluatedRegions = safeRegions.map((region) => {
      const hidden = { region, polygon: "", cx: 0, cy: 0, valid: false }
      const rLo = evaluateSafeExpr(region.xFromExpr, safeParams)
      const rHi = evaluateSafeExpr(region.xToExpr, safeParams)
      if (rLo === null || rHi === null || Math.abs(rHi - rLo) < 1e-6) return hidden
      const lo = Math.max(axes.x.min, Math.min(rLo, rHi))
      const hi = Math.min(axes.x.max, Math.max(rLo, rHi))
      if (hi <= lo) return hidden
      const topPts: Point2D[] = []
      const botPts: Point2D[] = []
      const steps = 28
      for (let i = 0; i <= steps; i++) {
        const x = lo + ((hi - lo) * i) / steps
        const yt = evaluateSafeExpr(region.topExpr, { ...safeParams, x })
        const yb = evaluateSafeExpr(region.bottomExpr, { ...safeParams, x })
        if (yt === null || yb === null) return hidden
        topPts.push({ x: toX(x), y: Math.max(padT, Math.min(height - padB, toY(yt))) })
        botPts.push({ x: toX(x), y: Math.max(padT, Math.min(height - padB, toY(yb))) })
      }
      const ring = [...topPts, ...botPts.reverse()]
      return {
        region,
        polygon: ring.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" "),
        cx: ring.reduce((s, p) => s + p.x, 0) / ring.length,
        cy: ring.reduce((s, p) => s + p.y, 0) / ring.length,
        valid: true,
      }
    })

    const evaluatedPoints = safePoints
      .map((pt) => {
        const xv = evaluateSafeExpr(pt.xExpr, safeParams)
        const yv = evaluateSafeExpr(pt.yExpr, safeParams)
        if (xv === null || yv === null) return null
        if (xv < axes.x.min - 1e-6 || xv > axes.x.max + 1e-6) return null
        if (yv < axes.y.min - 1e-6 || yv > axes.y.max + 1e-6) return null
        return { x: toX(xv), y: toY(yv), label: pt.label, marker: pt.marker !== false }
      })
      .filter((item): item is NonNullable<typeof item> => item !== null)

    const placedPoints = placeAnnotationsWithoutOverlap(
      evaluatedPoints,
      { left: padL + 4, right: width - padR - 4, top: padT + 4, bottom: height - padB - 4 },
    )
    const curveLabels = placeCurveShortLabels(
      sampledCurves
        .map(({ curve, segments }, curveIndex) => {
          const lbl = deriveShortCurveLabel(curve.name, curve.shortLabel)
          return lbl && segments.length > 0
            ? { curveIndex, label: lbl, points: segments.flat() }
            : null
        })
        .filter((item): item is NonNullable<typeof item> => item !== null),
      { left: padL + 4, right: width - padR - 4, top: padT + 4, bottom: height - padB - 4 },
      placedPoints.map((p) => p.box),
    )

    return { sampledCurves, evaluatedRegions, evaluatedPoints, placedPoints, curveLabels }
  }, [safeCurves, safeRegions, safePoints, safeParams, axes, padT, height, padB])

  const xAxisY = axes.y.min <= 0 && axes.y.max >= 0 ? toY(0) : height - padB
  const yAxisX = axes.x.min <= 0 && axes.x.max >= 0 ? toX(0) : padL

  return (
    <section
      className="sn-v4-block sn-v4-coordinate"
      data-v4-component="CoordinatePlot"
      aria-label={`交互坐标系：${title}`}
    >
      <div className="sn-v4-block-head">
        <div className="sn-v4-block-title-row">
          <h4 className="sn-v4-block-title">
            <SafePlainMathContent as="span" content={title} citationDisplay={env.citationDisplay} />
          </h4>
        </div>
      </div>

      {summaryFormula && (
        <div className="sn-v4-coordinate-formula">
          <SafeMarkdownContent
            content={summaryFormula}
            citations={env.citations}
            citationDisplay={env.citationDisplay}
            onOpenCitation={env.onOpenCitation}
          />
        </div>
      )}

      <GraphicPreview className="sn-rich-svg-scroll">
        <svg
          className="sn-rich-diagram-svg"
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={title}
        >
          <defs>
            <marker
              id={arrowId}
              viewBox="0 0 10 10"
              refX="8"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 9 5 L 0 9 z" fill="currentColor" />
            </marker>
          </defs>

          {legend.map(({ curve, x, y }, curveIdx) => {
            const color = resolveCurveColor(curve, curveIdx)
            return (
              <g key={`${curve.name}-${curveIdx}`} transform={`translate(${padL + x}, ${16 + y})`}>
                <line
                  x1={0}
                  y1={0}
                  x2={20}
                  y2={0}
                  stroke={color}
                  strokeWidth={2.5}
                  strokeDasharray={curve.style === "dashed" ? "5 4" : undefined}
                />
                <text x={25} y={4} fill="var(--journal-text, currentColor)" className="sn-rich-legend-label">
                  <MathTspans text={curve.name} />
                </text>
              </g>
            )
          })}

          {axes.x.ticks.map((tick) => {
            const tx = toX(tick)
            return (
              <g key={`xg-${tick}`}>
                <line x1={tx} y1={padT} x2={tx} y2={height - padB} className="sn-learning-grid-line" />
                <text
                  x={tx}
                  y={height - padB + 16}
                  textAnchor="middle"
                  className="sn-learning-axis-tick"
                  style={{ fontFamily: SVG_LATEX_ROMAN_FONT_FAMILY }}
                >
                  {formatNiceTick(tick)}
                </text>
              </g>
            )
          })}
          {axes.y.ticks.map((tick) => {
            const ty = toY(tick)
            return (
              <g key={`yg-${tick}`}>
                <line x1={padL} y1={ty} x2={width - padR} y2={ty} className="sn-learning-grid-line" />
                <text
                  x={padL - 8}
                  y={ty + 4}
                  textAnchor="end"
                  className="sn-learning-axis-tick"
                  style={{ fontFamily: SVG_LATEX_ROMAN_FONT_FAMILY }}
                >
                  {formatNiceTick(tick)}
                </text>
              </g>
            )
          })}

          <g className="sn-rich-axis-group">
            <line
              x1={padL}
              y1={xAxisY}
              x2={width - padR + 8}
              y2={xAxisY}
              className="sn-learning-axis-line"
              markerEnd={`url(#${arrowId})`}
            />
            <line
              x1={yAxisX}
              y1={height - padB}
              x2={yAxisX}
              y2={padT - 8}
              className="sn-learning-axis-line"
              markerEnd={`url(#${arrowId})`}
            />
          </g>

          <text x={(padL + width - padR) / 2} y={height - 10} textAnchor="middle" className="sn-learning-axis-title">
            <MathTspans text={xLabel} />
          </text>
          <text x={padL - 8} y={padT - 10} textAnchor="end" className="sn-learning-axis-title">
            <MathTspans text={yLabel} />
          </text>

          {evaluated.evaluatedRegions.map(
            (reg) =>
              reg.valid && (
                <g key={reg.region.label}>
                  <polygon
                    points={reg.polygon}
                    fill={REGION_FILLS[reg.region.tone ?? "accent"]}
                  />
                  <text x={reg.cx} y={reg.cy} textAnchor="middle" className="sn-rich-region-label">
                    <MathTspans text={reg.region.label} />
                  </text>
                </g>
              ),
          )}

          {evaluated.sampledCurves.map(({ curve, segments }, curveIdx) => {
            const color = resolveCurveColor(curve, curveIdx)
            return segments.map((pts, segIdx) => (
              <path
                key={`${curve.name}-${curveIdx}-${segIdx}`}
                d={buildMonotoneCubicPath(pts)}
                fill="none"
                stroke={color}
                strokeWidth={2.6}
                strokeDasharray={curve.style === "dashed" ? "6 4" : undefined}
              />
            ))
          })}

          {evaluated.curveLabels.map((item) => {
            const curve = safeCurves[item.curveIndex]
            if (!curve) return null
            const color = resolveCurveColor(curve, item.curveIndex)
            return (
              <g key={`cl-${item.curveIndex}`} className="sn-rich-curve-inline-badge">
                <rect
                  x={item.box.x}
                  y={item.box.y}
                  width={item.box.w}
                  height={item.box.h}
                  rx="4"
                  fill="var(--sn-surface-elevated, #ffffff)"
                  fillOpacity="0.88"
                  stroke={color}
                  strokeOpacity="0.32"
                  strokeWidth="0.8"
                />
                <text
                  x={item.textX}
                  y={item.textY}
                  fill={color}
                  className="sn-rich-curve-label"
                >
                  <MathTspans text={item.label} />
                </text>
              </g>
            )
          })}

          {evaluated.evaluatedPoints.map((pt, idx) => {
            const placed = evaluated.placedPoints[idx]
            if (!placed) return null
            const { anchorX, anchorY, box, textX, textY, needsLeader } = placed
            const nearestX = Math.max(box.x, Math.min(box.x + box.w, anchorX))
            const nearestY = Math.max(box.y, Math.min(box.y + box.h, anchorY))
            return (
              <g key={`kp-${idx}`}>
                {needsLeader && (
                  <line
                    x1={anchorX}
                    y1={anchorY}
                    x2={nearestX}
                    y2={nearestY}
                    stroke="var(--sn-ink-muted, #62726d)"
                    strokeWidth="1"
                    strokeDasharray="2 2"
                  />
                )}
                {pt.marker && (
                  <circle
                    cx={anchorX}
                    cy={anchorY}
                    r={4.5}
                    fill="var(--sn-surface-elevated, #ffffff)"
                    stroke={TONE_COLORS.primary}
                    strokeWidth={2}
                  />
                )}
                <rect
                  x={box.x}
                  y={box.y}
                  width={box.w}
                  height={box.h}
                  rx="4"
                  fill="var(--sn-surface-elevated, #ffffff)"
                  fillOpacity="0.92"
                  stroke="var(--sn-border, #d7ddd9)"
                  strokeWidth="0.9"
                />
                <text x={textX} y={textY} className="sn-rich-annotation-label">
                  <MathTspans text={pt.label} />
                </text>
              </g>
            )
          })}
        </svg>
      </GraphicPreview>

      {caption && (
        <p className="sn-v4-caption">
          <SafePlainMathContent as="span" content={caption} citationDisplay={env.citationDisplay} />
        </p>
      )}
    </section>
  )
}

function SmartFormulaView({
  text,
  displayMode = true,
  citationDisplay,
}: {
  text: string
  displayMode?: boolean
  citationDisplay?: CitationDisplayMode
}) {
  const trimmed = (typeof text === "string" ? text : "").trim()
  if (!trimmed) return null
  const wrappedDisplay = /^\$\$([\s\S]+)\$\$$/.exec(trimmed)
  if (wrappedDisplay && !wrappedDisplay[1].includes("$$")) {
    return <KatexMath expression={wrappedDisplay[1].trim()} raw={trimmed} displayMode={displayMode} />
  }
  const wrappedInline = /^\$([^$\n]+)\$$/.exec(trimmed)
  if (wrappedInline) {
    return <KatexMath expression={wrappedInline[1].trim()} raw={trimmed} displayMode={displayMode} />
  }
  if (trimmed.includes("$") || (/[\u4e00-\u9fff]/.test(trimmed) && !/\\[a-zA-Z]+/.test(trimmed))) {
    return <SafePlainMathContent content={trimmed} citationDisplay={citationDisplay} />
  }
  return <KatexMath expression={trimmed} raw={trimmed} displayMode={displayMode} />
}

export const { registry: studyRegistry, handlers: buildStudyActionHandlers } = defineRegistry(
  studyCatalog,
  {
    components: {
      Stack: withBoundary("Stack", ({ props, children }) => (
        <div
          className={`sn-v4-stack is-${props.direction ?? "vertical"}`}
          style={{
            gap: GAP_MAP[props.gap ?? "md"],
            alignItems: props.align ?? "stretch",
            flexWrap: props.wrap ? "wrap" : undefined,
          }}
          data-v4-component="Stack"
        >
          {children}
        </div>
      )),

      Grid: withBoundary("Grid", ({ props, children }) => {
        const minW = Number.isFinite(props.minItemWidth) ? Math.max(140, Number(props.minItemWidth)) : 220
        const cols =
          typeof props.columns === "number" && props.columns > 0
            ? `repeat(${Math.min(4, Math.trunc(props.columns))}, minmax(0, 1fr))`
            : `repeat(auto-fit, minmax(min(${minW}px, 100%), 1fr))`
        return (
          <div
            className="sn-v4-grid"
            style={{
              gridTemplateColumns: cols,
              gap: GAP_MAP[props.gap ?? "md"],
            }}
            data-v4-component="Grid"
          >
            {children}
          </div>
        )
      }),

      Tabs: withBoundary("Tabs", ({ props, children, bindings }) => {
        const tabs = Array.isArray(props.tabs) ? props.tabs : []
        const [boundValue, setBoundValue] = useBoundProp<string>(props.value, bindings?.value)
        const [localTab, setLocalTab] = useState<string>(
          () => props.defaultTab || tabs[0]?.id || "",
        )
        const activeTab = bindings?.value ? boundValue ?? props.defaultTab ?? tabs[0]?.id ?? "" : localTab
        const setActiveTab = (id: string) => {
          if (bindings?.value) setBoundValue(id)
          else setLocalTab(id)
        }
        const registerDefault = (id: string) => {
          if (!activeTab && id) setLocalTab(id)
        }

        return (
          <TabsContext.Provider value={{ activeTab, setActiveTab, registerDefault }}>
            <section className="sn-v4-block sn-v4-tabs" data-v4-component="Tabs">
              <div className="sn-v4-tablist" role="tablist">
                {tabs.map((tab) => {
                  const selected = activeTab === tab.id
                  return (
                    <button
                      key={tab.id}
                      type="button"
                      role="tab"
                      aria-selected={selected}
                      className={`sn-v4-tab-btn${selected ? " is-active" : ""}`}
                      onClick={() => setActiveTab(tab.id)}
                    >
                      <SafePlainMathContent as="span" content={tab.label} />
                    </button>
                  )
                })}
              </div>
              <div className="sn-v4-tabs-body">{children}</div>
            </section>
          </TabsContext.Provider>
        )
      }),

      TabPanel: withBoundary("TabPanel", ({ props, children }) => {
        const ctx = useContext(TabsContext)
        useEffect(() => {
          ctx?.registerDefault(props.id)
        }, [ctx, props.id])
        const active = !ctx || ctx.activeTab === props.id
        return (
          <div
            role="tabpanel"
            hidden={!active}
            className="sn-v4-tabpanel"
            data-v4-component="TabPanel"
          >
            {children}
          </div>
        )
      }),

      Accordion: withBoundary("Accordion", ({ props }) => {
        const items = Array.isArray(props.items) ? props.items : []
        const env = useContext(V4EnvContext)
        const [openSet, setOpenSet] = useState<Set<string>>(
          () => new Set(items.filter((i) => i.defaultOpen).map((i) => i.id)),
        )
        const toggle = (id: string) => {
          setOpenSet((prev) => {
            const next = new Set(props.allowMultiple ? prev : [])
            if (prev.has(id)) next.delete(id)
            else next.add(id)
            return next
          })
        }
        return (
          <div className="sn-v4-accordion" data-v4-component="Accordion">
            {items.map((item) => {
              const open = openSet.has(item.id)
              return (
                <div key={item.id} className={`sn-v4-acc-item${open ? " is-open" : ""}`}>
                  <button
                    type="button"
                    className="sn-v4-acc-trigger"
                    aria-expanded={open}
                    onClick={() => toggle(item.id)}
                  >
                    <span className="sn-v4-acc-icon" aria-hidden="true">
                      {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                    </span>
                    <span className="sn-v4-acc-title">
                      <SafePlainMathContent as="span" content={item.title} citationDisplay={env.citationDisplay} />
                    </span>
                  </button>
                  {open && (
                    <div className="sn-v4-acc-body">
                      <SafeMarkdownContent
                        content={item.content}
                        citations={env.citations}
                        citationDisplay={env.citationDisplay}
                        onOpenCitation={env.onOpenCitation}
                      />
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )
      }),

      Callout: withBoundary("Callout", ({ props }) => {
        const env = useContext(V4EnvContext)
        const tone = props.tone ?? "info"
        const Icon =
          tone === "tip"
            ? Lightbulb
            : tone === "warn"
              ? AlertTriangle
              : tone === "key"
                ? KeyRound
                : Info
        return (
          <aside className={`sn-v4-callout is-${tone}`} data-v4-component="Callout">
            <div className="sn-v4-callout-head">
              <Icon size={15} aria-hidden="true" className="sn-v4-callout-icon" />
              {props.title && (
                <strong className="sn-v4-callout-title">
                  <SafePlainMathContent as="span" content={props.title} citationDisplay={env.citationDisplay} />
                </strong>
              )}
            </div>
            <div className="sn-v4-callout-body">
              <SafeMarkdownContent
                content={props.content}
                citations={env.citations}
                citationDisplay={env.citationDisplay}
                onOpenCitation={env.onOpenCitation}
              />
            </div>
          </aside>
        )
      }),

      Timeline: withBoundary("Timeline", ({ props }) => {
        const items = Array.isArray(props.items) ? props.items : []
        const env = useContext(V4EnvContext)
        return (
          <section className="sn-v4-block sn-v4-timeline" data-v4-component="Timeline">
            {props.title && (
              <div className="sn-v4-block-head">
                <h4 className="sn-v4-block-title">
                  <SafePlainMathContent as="span" content={props.title} citationDisplay={env.citationDisplay} />
                </h4>
              </div>
            )}
            <ol className="sn-v4-timeline-list">
              {items.map((item, idx) => (
                <li
                  key={`${item.title}-${idx}`}
                  className={`sn-v4-timeline-item is-${item.status ?? "upcoming"}`}
                >
                  <span className="sn-v4-timeline-dot" aria-hidden="true">
                    {item.status === "done" ? <Check size={11} /> : idx + 1}
                  </span>
                  <div className="sn-v4-timeline-content">
                    <div className="sn-v4-timeline-row">
                      <strong>
                        <SafePlainMathContent as="span" content={item.title} citationDisplay={env.citationDisplay} />
                      </strong>
                      {item.badge && <span className="sn-v4-badge">{item.badge}</span>}
                    </div>
                    {item.detail && (
                      <div className="sn-v4-timeline-detail">
                        <SafeMarkdownContent
                          content={item.detail}
                          citations={env.citations}
                          citationDisplay={env.citationDisplay}
                          onOpenCitation={env.onOpenCitation}
                        />
                      </div>
                    )}
                  </div>
                </li>
              ))}
            </ol>
          </section>
        )
      }),

      Separator: withBoundary("Separator", ({ props }) => (
        <div className="sn-v4-separator" role="separator" data-v4-component="Separator">
          {props.label ? <span className="sn-v4-separator-label">{props.label}</span> : null}
        </div>
      )),

      Chart: withBoundary("Chart", ({ props }) => (
        <EChartPanel {...(props as unknown as Record<string, unknown>)} />
      )),

      DataTable: withBoundary("DataTable", ({ props }) => {
        const env = useContext(V4EnvContext)
        const cols = Array.isArray(props.columns)
          ? props.columns.map((c) =>
              typeof c === "string" ? { label: c } : c,
            )
          : []
        const rows = Array.isArray(props.rows) ? props.rows : []
        const [query, setQuery] = useState("")
        const [sortCol, setSortCol] = useState<number | null>(props.defaultSortCol ?? null)
        const [sortDir, setSortDir] = useState<"asc" | "desc">(props.defaultSortDir ?? "asc")

        const filteredAndSorted = useMemo(() => {
          const q = query.trim().toLowerCase()
          const filtered = q
            ? rows.filter((r) => r.some((cell) => String(cell ?? "").toLowerCase().includes(q)))
            : rows
          if (sortCol === null || sortCol < 0 || sortCol >= cols.length) return filtered
          const colMeta = cols[sortCol]
          return [...filtered].sort((a, b) => {
            const va = String(a[sortCol] ?? "")
            const vb = String(b[sortCol] ?? "")
            if (colMeta?.numeric) {
              const na = Number(va.replace(/[,，%\s]/g, ""))
              const nb = Number(vb.replace(/[,，%\s]/g, ""))
              if (Number.isFinite(na) && Number.isFinite(nb)) {
                return sortDir === "asc" ? na - nb : nb - na
              }
            }
            const cmp = va.localeCompare(vb, "zh-CN")
            return sortDir === "asc" ? cmp : -cmp
          })
        }, [rows, cols, query, sortCol, sortDir])

        const toggleSort = (idx: number) => {
          if (sortCol === idx) {
            setSortDir((d) => (d === "asc" ? "desc" : "asc"))
          } else {
            setSortCol(idx)
            setSortDir("asc")
          }
        }

        return (
          <section className="sn-v4-block sn-v4-table" data-v4-component="DataTable">
            <div className="sn-v4-block-head">
              {props.title && (
                <h4 className="sn-v4-block-title">
                  <SafePlainMathContent as="span" content={props.title} citationDisplay={env.citationDisplay} />
                </h4>
              )}
              {(props.searchable || rows.length > 6) && (
                <input
                  type="search"
                  className="sn-v4-search-input"
                  value={query}
                  placeholder="筛选表格…"
                  aria-label="筛选表格"
                  onChange={(e) => setQuery(e.target.value)}
                />
              )}
            </div>
            <ReadingTable><table>
                <thead>
                  <tr>
                    {cols.map((col, idx) => (
                      <th key={`${col.label}-${idx}`} scope="col" style={{ textAlign: col.align ?? "left" }}>
                        <button
                          type="button"
                          className="sn-v4-sort-btn"
                          onClick={() => toggleSort(idx)}
                        >
                          <span>
                            <SafePlainMathContent
                              as="span"
                              content={`${col.label}${col.unit ? ` (${col.unit})` : ""}`}
                              citationDisplay={env.citationDisplay}
                            />
                          </span>
                          {sortCol === idx && (
                            <span aria-hidden="true">{sortDir === "asc" ? " ↑" : " ↓"}</span>
                          )}
                        </button>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {filteredAndSorted.map((row, rIdx) => (
                    <tr key={rIdx}>
                      {cols.map((col, cIdx) => (
                        <td key={cIdx} style={{ textAlign: col.align ?? "left" }}>
                          <SafePlainMathContent
                            content={String(row[cIdx] ?? "")}
                            citationDisplay={env.citationDisplay}
                          />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </ReadingTable>
            {props.caption && (
              <p className="sn-v4-caption">
                <SafePlainMathContent as="span" content={props.caption} citationDisplay={env.citationDisplay} />
              </p>
            )}
          </section>
        )
      }),

      MetricRow: withBoundary("MetricRow", ({ props }) => {
        const env = useContext(V4EnvContext)
        const items = Array.isArray(props.items) ? props.items : []
        return (
          <section className="sn-v4-metrics-wrap" data-v4-component="MetricRow">
            {props.title && (
              <h4 className="sn-v4-block-title">
                <SafePlainMathContent as="span" content={props.title} citationDisplay={env.citationDisplay} />
              </h4>
            )}
            <div className="sn-rich-metrics-grid">
              {items.map((item, idx) => (
                <div key={`${item.label}-${idx}`} className="sn-rich-metric-card">
                  <span className="sn-rich-metric-label">
                    <SafePlainMathContent as="span" content={item.label} citationDisplay={env.citationDisplay} />
                  </span>
                  <div className="sn-rich-metric-val-row">
                    <span className="sn-rich-metric-value">
                      <SafePlainMathContent as="span" content={String(item.value ?? "—")} citationDisplay={env.citationDisplay} />
                    </span>
                    {item.unit && <span className="sn-rich-metric-unit">{item.unit}</span>}
                    {item.delta && (
                      <span className={`sn-v4-metric-delta is-${item.trend ?? "flat"}`}>
                        {item.trend === "up" ? (
                          <ArrowUp size={12} aria-hidden="true" />
                        ) : item.trend === "down" ? (
                          <ArrowDown size={12} aria-hidden="true" />
                        ) : (
                          <Minus size={12} aria-hidden="true" />
                        )}
                        {item.delta}
                      </span>
                    )}
                  </div>
                  {item.note && (
                    <span className="sn-v4-metric-note">
                      <SafePlainMathContent as="span" content={item.note} citationDisplay={env.citationDisplay} />
                    </span>
                  )}
                </div>
              ))}
            </div>
          </section>
        )
      }),

      CoordinatePlot: withBoundary("CoordinatePlot", ({ props }) => (
        <CoordinatePlotView {...props} />
      )),

      MermaidDiagram: withBoundary("MermaidDiagram", ({ props }) => (
        <MermaidDiagramView
          title={props.title}
          chart={props.chart}
          caption={props.caption}
        />
      )),

      Slider: withBoundary("Slider", ({ props, bindings }) => {
        const [boundValue, setBoundValue] = useBoundProp<number>(props.value, bindings?.value)
        const [localValue, setLocalValue] = useState<number>(() =>
          Number.isFinite(props.value) ? Number(props.value) : props.min,
        )
        const value = bindings?.value ? boundValue ?? props.min : localValue
        const setValue = (next: number) => {
          if (bindings?.value) setBoundValue(next)
          else setLocalValue(next)
        }
        return (
          <label className="sn-v4-control sn-v4-slider" data-v4-component="Slider">
            <span className="sn-v4-control-head">
              <span className="sn-v4-control-label">{props.label}</span>
              <span className="sn-v4-control-val">
                {value}
                {props.unit ? ` ${props.unit}` : ""}
              </span>
            </span>
            <input
              type="range"
              min={props.min}
              max={props.max}
              step={props.step ?? 1}
              value={value}
              aria-label={props.label}
              onChange={(e) => setValue(Number(e.target.value))}
            />
          </label>
        )
      }),

      NumberInput: withBoundary("NumberInput", ({ props, bindings }) => {
        const [boundValue, setBoundValue] = useBoundProp<number>(props.value, bindings?.value)
        const [localValue, setLocalValue] = useState<number>(() =>
          Number.isFinite(props.value) ? Number(props.value) : props.min ?? 0,
        )
        const value = bindings?.value ? boundValue ?? props.min ?? 0 : localValue
        const step = props.step ?? 1
        const clamp = (n: number) => {
          let v = n
          if (typeof props.min === "number") v = Math.max(props.min, v)
          if (typeof props.max === "number") v = Math.min(props.max, v)
          return v
        }
        const update = (n: number) => {
          if (!Number.isFinite(n)) return
          const c = clamp(n)
          if (bindings?.value) setBoundValue(c)
          else setLocalValue(c)
        }
        return (
          <div className="sn-v4-control sn-v4-number" data-v4-component="NumberInput">
            <span className="sn-v4-control-label">{props.label}</span>
            <div className="sn-v4-number-row">
              <button
                type="button"
                className="sn-v4-step-btn"
                aria-label={`减少 ${props.label}`}
                onClick={() => update(Number((value - step).toFixed(6)))}
              >
                -
              </button>
              <input
                type="number"
                min={props.min}
                max={props.max}
                step={step}
                value={value}
                aria-label={props.label}
                onChange={(e) => update(Number(e.target.value))}
              />
              <button
                type="button"
                className="sn-v4-step-btn"
                aria-label={`增加 ${props.label}`}
                onClick={() => update(Number((value + step).toFixed(6)))}
              >
                +
              </button>
              {props.unit && <span className="sn-v4-unit">{props.unit}</span>}
            </div>
          </div>
        )
      }),

      Select: withBoundary("Select", ({ props, bindings }) => {
        const options = Array.isArray(props.options) ? props.options : []
        const [boundValue, setBoundValue] = useBoundProp<string>(props.value, bindings?.value)
        const [localValue, setLocalValue] = useState<string>(
          () => props.value ?? options[0]?.value ?? "",
        )
        const value = bindings?.value ? boundValue ?? options[0]?.value ?? "" : localValue
        return (
          <label className="sn-v4-control sn-v4-select" data-v4-component="Select">
            <span className="sn-v4-control-label">{props.label}</span>
            <Choice
              value={value}
              aria-label={props.label}
              onChange={(e) => {
                if (bindings?.value) setBoundValue(e.target.value)
                else setLocalValue(e.target.value)
              }}
            >
              {options.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </Choice>
          </label>
        )
      }),

      Toggle: withBoundary("Toggle", ({ props, bindings }) => {
        const [boundChecked, setBoundChecked] = useBoundProp<boolean>(
          props.checked,
          bindings?.checked,
        )
        const [localChecked, setLocalChecked] = useState<boolean>(Boolean(props.checked))
        const checked = bindings?.checked ? Boolean(boundChecked) : localChecked
        const toggle = () => {
          if (bindings?.checked) setBoundChecked(!checked)
          else setLocalChecked(!checked)
        }
        return (
          <div className="sn-v4-control sn-v4-toggle" data-v4-component="Toggle">
            <div>
              <div className="sn-v4-control-label">{props.label}</div>
              {props.description && <div className="sn-v4-control-desc">{props.description}</div>}
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={checked}
              aria-label={props.label}
              className={`sn-v4-switch${checked ? " is-checked" : ""}`}
              onClick={toggle}
            >
              <span className="sn-v4-switch-thumb" />
            </button>
          </div>
        )
      }),

      Button: withBoundary("Button", ({ props, emit }) => (
        <button
          type="button"
          disabled={props.disabled}
          className={`sn-v4-action-btn is-${props.variant ?? "secondary"}`}
          data-v4-component="Button"
          onClick={() => emit("press")}
        >
          {props.label}
        </button>
      )),

      Formula: withBoundary("Formula", ({ props }) => {
        const env = useContext(V4EnvContext)
        return (
          <div className="sn-v4-formula" data-v4-component="Formula">
            {props.label && (
              <div className="sn-v4-formula-label">
                <SafePlainMathContent as="span" content={props.label} citationDisplay={env.citationDisplay} />
              </div>
            )}
            <SmartFormulaView
              text={props.expression}
              displayMode={props.displayMode ?? true}
              citationDisplay={env.citationDisplay}
            />
            {props.note && (
              <p className="sn-v4-caption">
                <SafePlainMathContent as="span" content={props.note} citationDisplay={env.citationDisplay} />
              </p>
            )}
          </div>
        )
      }),

      Quiz: withBoundary("Quiz", ({ props }) => {
        const questions = useMemo(
          () =>
            Array.isArray(props.questions)
              ? props.questions.map((rawQ, idx) => normalizeV4QuizQuestion(rawQ, idx))
              : [],
          [props.questions],
        )
        const { get, set } = useStateStore()
        const env = useContext(V4EnvContext)
        const fallbackId = useId()
        const statePath =
          props.statePath || `/__quiz/${(props.title || fallbackId).replace(/[^a-zA-Z0-9_-]/g, "_")}`
        const saved = (get(statePath) as {
          answers?: Record<string, string | string[]>
          submitted?: boolean
        } | null) ?? { answers: {}, submitted: false }
        const answers = saved.answers ?? {}
        const submitted = Boolean(saved.submitted)

        const updateSaved = (next: {
          answers: Record<string, string | string[]>
          submitted: boolean
        }) => {
          set(statePath, next)
        }

        const setAnswer = (qId: string, val: string | string[]) => {
          updateSaved({ answers: { ...answers, [qId]: val }, submitted })
        }

        const toggleMulti = (qId: string, optId: string) => {
          const prev = Array.isArray(answers[qId]) ? (answers[qId] as string[]) : []
          const next = prev.includes(optId)
            ? prev.filter((item) => item !== optId)
            : [...prev, optId]
          setAnswer(qId, next)
        }

        const summary = useMemo(() => {
          if (!submitted) return null
          let correct = 0
          const wrongItems: V4QuizQuestion[] = []
          for (const q of questions) {
            if (gradeV4QuizQuestion(q, answers[q.id])) correct += 1
            else wrongItems.push(q)
          }
          return {
            correct,
            total: questions.length,
            rate: Math.round((correct / Math.max(1, questions.length)) * 100),
            wrongItems,
          }
        }, [submitted, questions, answers])

        const answeredCount = questions.filter((q) => {
          const v = answers[q.id]
          return Array.isArray(v) ? v.length > 0 : Boolean(typeof v === "string" && v.trim())
        }).length

        return (
          <section
            className="sn-v4-block sn-v4-quiz"
            data-v4-component="Quiz"
            aria-label={props.title || "随堂测验"}
          >
            <div className="sn-v4-block-head">
              <div className="sn-v4-block-title-row">
                <h4 className="sn-v4-block-title">
                  <SafePlainMathContent as="span" content={props.title || "随堂测验"} citationDisplay={env.citationDisplay} />
                </h4>
                <span className="sn-v4-badge">{questions.length} 题</span>
              </div>
              {submitted && (
                <button
                  type="button"
                  className="sn-v4-ghost-btn"
                  onClick={() => updateSaved({ answers: {}, submitted: false })}
                >
                  <RotateCcw size={13} aria-hidden="true" />
                  重做
                </button>
              )}
            </div>

            <ol className="sn-quizset-list">
              {questions.map((q, idx) => {
                const userAns = answers[q.id]
                const isCorrect = submitted ? gradeV4QuizQuestion(q, userAns) : null
                const qType = q.questionType ?? "single"
                return (
                  <li
                    key={q.id}
                    className={`sn-quizset-item${
                      submitted ? (isCorrect ? " is-correct" : " is-wrong") : ""
                    }`}
                  >
                    <div className="sn-quizset-qhead">
                      <span className="sn-quizset-qnum">第 {idx + 1} 题</span>
                      <span className="sn-quizset-qtype">
                        {qType === "numeric"
                          ? "数值题"
                          : qType === "multiple"
                            ? "多选题"
                            : qType === "true_false"
                              ? "判断题"
                              : "单选题"}
                      </span>
                      {q.knowledgeTag && <span className="sn-quizset-ktag">{q.knowledgeTag}</span>}
                    </div>
                    <div className="sn-quizset-prompt">
                      <SafeMarkdownContent
                        content={q.prompt}
                        citations={env.citations}
                        citationDisplay={env.citationDisplay}
                        onOpenCitation={env.onOpenCitation}
                      />
                    </div>

                    {qType === "numeric" ? (
                      <div className="sn-quizset-numeric-row">
                        <input
                          type="text"
                          inputMode="decimal"
                          className="sn-quizset-numeric-input"
                          disabled={submitted}
                          value={typeof userAns === "string" ? userAns : ""}
                          placeholder={`输入数值${q.numericUnit ? `（${q.numericUnit}）` : ""}`}
                          aria-label={`第 ${idx + 1} 题数值作答`}
                          onChange={(e) => setAnswer(q.id, e.target.value)}
                        />
                        {q.numericUnit && (
                          <span className="sn-quizset-numeric-unit">{q.numericUnit}</span>
                        )}
                      </div>
                    ) : (
                      <div
                        className="sn-quizset-options"
                        role={qType === "multiple" ? "group" : "radiogroup"}
                      >
                        {(q.options ?? []).map((opt) => {
                          const selected =
                            qType === "multiple"
                              ? Array.isArray(userAns) && userAns.includes(opt.id)
                              : userAns === opt.id
                          const isExpected =
                            submitted &&
                            (qType === "multiple"
                              ? (q.correctOptionIds ?? []).includes(opt.id)
                              : Boolean(q.correctOptionId) &&
                                opt.id.toLowerCase() === (q.correctOptionId ?? "").toLowerCase())
                          const isWrongPick = submitted && selected && !isExpected
                          return (
                            <button
                              key={opt.id}
                              type="button"
                              disabled={submitted}
                              aria-pressed={selected}
                              className={`sn-quizset-opt${selected ? " is-selected" : ""}${
                                isExpected ? " is-answer is-correct" : ""
                              }${isWrongPick ? " is-wrong-pick is-wrong" : ""}`}
                              onClick={() =>
                                qType === "multiple"
                                  ? toggleMulti(q.id, opt.id)
                                  : setAnswer(q.id, opt.id)
                              }
                            >
                              <span
                                className={`sn-quizset-indicator${qType === "multiple" ? " is-check" : ""}${selected ? " is-checked" : ""}`}
                                aria-hidden="true"
                              />
                              <span className="sn-quizset-opt-id">{opt.id}</span>
                              <span className="sn-quizset-opt-text">
                                <SafeMarkdownContent
                                  content={opt.text}
                                  citations={env.citations}
                                  citationDisplay={env.citationDisplay}
                                  onOpenCitation={env.onOpenCitation}
                                />
                              </span>
                            </button>
                          )
                        })}
                      </div>
                    )}

                    {submitted && (
                      <div className={`sn-quizset-explain ${isCorrect ? "is-ok" : "is-bad"}`}>
                        <span className={`sn-quizset-status ${isCorrect ? "is-ok" : "is-bad"}`}>
                          {isCorrect
                            ? "回答正确。"
                            : q.correctOptionId
                              ? `再核对一下（参考答案：${q.correctOptionId}）。`
                              : "再核对一下。"}
                        </span>
                        {q.explanation && (
                          <SafeMarkdownContent
                            content={q.explanation}
                            citations={env.citations}
                            citationDisplay={env.citationDisplay}
                            onOpenCitation={env.onOpenCitation}
                          />
                        )}
                      </div>
                    )}
                  </li>
                )
              })}
            </ol>

            <div className="sn-v4-quiz-footer">
              {!submitted ? (
                <button
                  type="button"
                  className="sn-v4-action-btn is-primary"
                  disabled={answeredCount === 0}
                  onClick={() => updateSaved({ answers, submitted: true })}
                >
                  提交判分（已答 {answeredCount}/{questions.length}）
                </button>
              ) : (
                summary && (
                  <div className="sn-v4-quiz-summary">
                    <span>
                      得分 {summary.correct}/{summary.total}（{summary.rate}%）
                    </span>
                    {summary.wrongItems.length > 0 && env.onAskFollowUp && (
                      <button
                        type="button"
                        className="sn-v4-btn"
                        onClick={() =>
                          env.onAskFollowUp?.(
                            `针对刚才随堂测验答错的 ${summary.wrongItems.length} 题（${summary.wrongItems
                              .map((w) => w.knowledgeTag || w.prompt.slice(0, 24))
                              .join("、")}），请顺着我的易错点带我逐题复盘：`,
                          )
                        }
                      >
                        针对错题追问 AI
                      </button>
                    )}
                  </div>
                )
              )}
            </div>
          </section>
        )
      }),

      Flashcards: withBoundary("Flashcards", ({ props }) => {
        const cards = Array.isArray(props.cards) ? props.cards : []
        const { get, set } = useStateStore()
        const env = useContext(V4EnvContext)
        const fallbackId = useId()
        const statePath =
          props.statePath ||
          `/__flashcards/${(props.title || fallbackId).replace(/[^a-zA-Z0-9_-]/g, "_")}`
        const saved = (get(statePath) as {
          index?: number
          flipped?: boolean
          mastered?: number[]
        } | null) ?? { index: 0, flipped: false, mastered: [] }

        const total = cards.length
        const safeIndex = Math.max(0, Math.min(total - 1, saved.index ?? 0))
        const flipped = Boolean(saved.flipped)
        const masteredSet = new Set(Array.isArray(saved.mastered) ? saved.mastered : [])
        const [showHint, setShowHint] = useState(false)

        const patch = (next: Partial<typeof saved>) => {
          set(statePath, {
            index: safeIndex,
            flipped,
            mastered: [...masteredSet],
            ...next,
          })
        }

        const goTo = (nextIdx: number) => {
          if (total <= 0) return
          setShowHint(false)
          patch({ index: (nextIdx + total) % total, flipped: false })
        }

        const cardSwipe = useSwipePager({
          enabled: total > 1,
          canPrev: total > 1,
          canNext: total > 1,
          allowMouseDrag: false,
          allowInteractiveSelector: ".sn-flashcard-stage",
          getDragTarget: (el) => el.querySelector<HTMLElement>(".sn-flashcard-slide"),
          maxDragOffset: 90,
          dragFade: 0,
          onTurn: (delta) => goTo(safeIndex + delta),
        })

        const card = cards[safeIndex]
        if (!card) return null
        const isMastered = masteredSet.has(safeIndex)

        return (
          <section className="sn-v4-block sn-v4-flashcards" data-v4-component="Flashcards">
            <div className="sn-v4-block-head">
              <div className="sn-v4-block-title-row">
                <h4 className="sn-v4-block-title">
                  <SafePlainMathContent as="span" content={props.title || "记忆闪卡"} citationDisplay={env.citationDisplay} />
                </h4>
                <span className="sn-v4-badge">
                  {safeIndex + 1} / {total} · 已掌握 {masteredSet.size}
                </span>
              </div>
            </div>

            <div
              ref={cardSwipe.ref}
              className={`sn-flashcard-stage${flipped ? " is-flipped" : ""}${isMastered ? " is-mastered" : ""}`}
              role="button"
              tabIndex={0}
              aria-pressed={flipped}
              onClick={() => {
                if (cardSwipe.isClickSuppressed() || hasActiveTextSelection()) return
                patch({ flipped: !flipped })
              }}
              onKeyDown={(e) => {
                if (e.key === " " || e.key === "Enter") {
                  e.preventDefault()
                  patch({ flipped: !flipped })
                } else if (e.key === "ArrowLeft") {
                  e.preventDefault()
                  goTo(safeIndex - 1)
                } else if (e.key === "ArrowRight") {
                  e.preventDefault()
                  goTo(safeIndex + 1)
                }
              }}
            >
              <div className="sn-flashcard-slide">
                <div className="sn-flashcard-leaf" data-flipped={flipped}>
                  <div className="sn-flashcard-side is-front" aria-hidden={flipped} inert={flipped}>
                    <div className="sn-flashcard-meta">
                      <span className="sn-flashcard-side-badge">正面 · 主动回忆</span>
                      {card.tag && <span className="sn-flashcard-tag">{card.tag}</span>}
                    </div>
                    <div className="sn-flashcard-body">
                      <SafeMarkdownContent
                        content={card.front}
                        citations={env.citations}
                        citationDisplay={env.citationDisplay}
                        onOpenCitation={env.onOpenCitation}
                      />
                    </div>
                    {card.hint && showHint && (
                      <div className="sn-flashcard-hint" onClick={(e) => e.stopPropagation()}>
                        <span className="sn-flashcard-hint-label">提示：</span>
                        <SafeMarkdownContent
                          content={card.hint}
                          citations={env.citations}
                          citationDisplay={env.citationDisplay}
                          onOpenCitation={env.onOpenCitation}
                        />
                      </div>
                    )}
                  </div>
                  <div className="sn-flashcard-side is-back" aria-hidden={!flipped} inert={!flipped}>
                    <div className="sn-flashcard-meta">
                      <span className="sn-flashcard-side-badge">背面 · 要点解析</span>
                      {card.tag && <span className="sn-flashcard-tag">{card.tag}</span>}
                    </div>
                    <div className="sn-flashcard-body">
                      <SafeMarkdownContent
                        content={card.back}
                        citations={env.citations}
                        citationDisplay={env.citationDisplay}
                        onOpenCitation={env.onOpenCitation}
                      />
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div className="sn-flashcard-actions">
              <div className="sn-flashcard-nav">
                <button type="button" className="sn-v4-btn" onClick={() => goTo(safeIndex - 1)}>
                  上一张
                </button>
                <button type="button" className="sn-v4-btn" onClick={() => patch({ flipped: !flipped })}>
                  {flipped ? "看正面" : "翻面"}
                </button>
                <button type="button" className="sn-v4-btn" onClick={() => goTo(safeIndex + 1)}>
                  下一张
                </button>
              </div>
              <div className="sn-flashcard-nav">
                {!flipped && card.hint && (
                  <button
                    type="button"
                    className="sn-v4-btn"
                    onClick={() => setShowHint((v) => !v)}
                  >
                    {showHint ? "隐藏提示" : "提示"}
                  </button>
                )}
                <button
                  type="button"
                  className={`sn-v4-btn${isMastered ? " is-active" : ""}`}
                  onClick={() => {
                    const next = new Set(masteredSet)
                    if (next.has(safeIndex)) next.delete(safeIndex)
                    else next.add(safeIndex)
                    patch({ mastered: [...next] })
                  }}
                >
                  {isMastered ? "已掌握" : "标记已掌握"}
                </button>
              </div>
            </div>
          </section>
        )
      }),

      SourceFigure: withBoundary("SourceFigure", ({ props }) => {
        const env = useContext(V4EnvContext)
        const citation = env.citations?.get(props.citationId)
        const [zoomed, setZoomed] = useState(false)
        const [failed, setFailed] = useState(false)

        const assetId =
          citation &&
          (citation.locator.kind === "slide" || citation.locator.kind === "docx") &&
          citation.locator.object_kind === "image"
            ? citation.locator.asset_id
            : null

        if (!citation || !assetId || !env.notebookId) {
          return (
            <section className="sn-v4-block sn-v4-degraded" data-v4-component="SourceFigure">
              <div className="sn-v4-block-head">
                <div className="sn-v4-block-title-row">
                  <BookOpen size={15} aria-hidden="true" />
                  <h4 className="sn-v4-block-title">
                    {props.title || `课程原图（${props.citationId}）`}
                  </h4>
                </div>
                {citation && env.onOpenCitation && (
                  <button
                    type="button"
                    className="sn-v4-btn"
                    onClick={() => env.onOpenCitation?.(citation)}
                  >
                    定位 {citation.citation_id}
                  </button>
                )}
              </div>
              <p className="sn-v4-caption">
                {citation
                  ? `对应资料「${citation.filename}」当前未包含可直接嵌入的原图切片，可点击定位查看原文。`
                  : `关联课程原图（${props.citationId}）当前不可用。`}
              </p>
            </section>
          )
        }

        const imageUrl = `/api/v1/notebooks/${encodeURIComponent(env.notebookId)}/sources/${encodeURIComponent(
          citation.source_id,
        )}/assets/${encodeURIComponent(assetId)}?version=${encodeURIComponent(String(citation.source_version))}`
        const locLabel = formatCitationLocator(citation.locator)

        return (
          <section className="sn-v4-block sn-v4-source-figure" data-v4-component="SourceFigure">
            <div className="sn-v4-block-head">
              <div className="sn-v4-block-title-row">
                <h4 className="sn-v4-block-title">{props.title || `${citation.filename} · 原图`}</h4>
                <span className="sn-v4-badge">资料原文</span>
              </div>
              <div className="sn-v4-block-actions">
                {env.onOpenCitation && (
                  <button
                    type="button"
                    className="sn-v4-btn"
                    onClick={() => env.onOpenCitation?.(citation)}
                  >
                    定位 {citation.citation_id}（{locLabel}）
                  </button>
                )}
                {!failed && (
                  <button type="button" className="sn-v4-btn" onClick={() => setZoomed(true)}>
                    放大
                  </button>
                )}
              </div>
            </div>

            {failed ? (
              <p className="sn-v4-caption">原图加载失败，可点击上方按钮回到原件查看。</p>
            ) : (
              <button
                type="button"
                className="sn-rich-image-trigger"
                aria-label="放大查看课程原图"
                onClick={() => setZoomed(true)}
              >
                <WorkspaceImage
                  src={imageUrl}
                  alt={props.title || props.caption || `${citation.filename} ${locLabel}`}
                  className="sn-rich-image-img"
                  onError={() => setFailed(true)}
                />
              </button>
            )}
            {props.caption && <p className="sn-v4-caption">{props.caption}</p>}

            {zoomed && (
              <div
                className="sn-rich-lightbox"
                role="dialog"
                aria-modal="true"
                onClick={() => setZoomed(false)}
              >
                <div className="sn-rich-lightbox-inner" onClick={(e) => e.stopPropagation()}>
                  <div className="sn-rich-lightbox-head">
                    <span>
                      {props.title || citation.filename} · {locLabel}
                    </span>
                    <button type="button" className="sn-v4-btn" onClick={() => setZoomed(false)}>
                      关闭
                    </button>
                  </div>
                  <WorkspaceImage
                    src={imageUrl}
                    alt={props.title || citation.filename}
                    className="sn-rich-lightbox-img"
                  />
                </div>
              </div>
            )}
          </section>
        )
      }),

      StepScaffold: withBoundary("StepScaffold", ({ props }) => {
        const steps = Array.isArray(props.steps) ? props.steps : []
        const { get, set } = useStateStore()
        const env = useContext(V4EnvContext)
        const fallbackId = useId()
        const statePath =
          props.statePath ||
          `/__scaffold/${(props.title || fallbackId).replace(/[^a-zA-Z0-9_-]/g, "_")}`
        const rawCount = get(statePath)
        const revealedCount =
          typeof rawCount === "number" && Number.isFinite(rawCount)
            ? Math.max(1, Math.min(steps.length, Math.trunc(rawCount)))
            : Math.min(1, steps.length)

        const [openHints, setOpenHints] = useState<Set<number>>(() => new Set())
        const setRevealed = (count: number) => {
          set(statePath, Math.max(1, Math.min(steps.length, count)))
        }

        if (steps.length === 0) return null

        return (
          <section
            className="sn-v4-block sn-v4-scaffold"
            data-v4-component="StepScaffold"
            aria-label={props.title || "渐进分步脚手架"}
          >
            <div className="sn-v4-block-head">
              <div className="sn-v4-block-title-row">
                <Sparkles size={15} aria-hidden="true" className="sn-v4-title-icon" />
                <h4 className="sn-v4-block-title">
                  <SafePlainMathContent as="span" content={props.title || "分步思维脚手架"} citationDisplay={env.citationDisplay} />
                </h4>
                <span className="sn-v4-badge">
                  已展开 {revealedCount} / {steps.length} 步
                </span>
              </div>
              <div className="sn-v4-block-actions">
                {revealedCount < steps.length ? (
                  <button
                    type="button"
                    className="sn-v4-btn"
                    onClick={() => setRevealed(steps.length)}
                  >
                    全部展开
                  </button>
                ) : (
                  steps.length > 1 && (
                    <button type="button" className="sn-v4-btn" onClick={() => setRevealed(1)}>
                      收起至第 1 步
                    </button>
                  )
                )}
              </div>
            </div>

            {props.problemContext && (
              <div className="sn-v4-scaffold-context">
                <SafeMarkdownContent
                  content={props.problemContext}
                  citations={env.citations}
                  citationDisplay={env.citationDisplay}
                  onOpenCitation={env.onOpenCitation}
                />
              </div>
            )}

            <ol className="sn-v4-scaffold-list">
              {steps.slice(0, revealedCount).map((step, idx) => {
                const hintOpen = openHints.has(idx)
                return (
                  <li key={`${step.title}-${idx}`} className="sn-v4-scaffold-step">
                    <div className="sn-v4-scaffold-step-head">
                      <span className="sn-v4-step-num">第 {idx + 1} 步</span>
                      <strong className="sn-v4-step-title">
                        <SafePlainMathContent as="span" content={step.title} citationDisplay={env.citationDisplay} />
                      </strong>
                      {step.hint && (
                        <button
                          type="button"
                          className="sn-v4-btn"
                          onClick={() =>
                            setOpenHints((prev) => {
                              const next = new Set(prev)
                              if (next.has(idx)) next.delete(idx)
                              else next.add(idx)
                              return next
                            })
                          }
                        >
                          {hintOpen ? "隐藏提示" : "看思路提示"}
                        </button>
                      )}
                    </div>
                    {step.prompt && (
                      <div className="sn-v4-scaffold-prompt">
                        <SafePlainMathContent
                          as="span"
                          content={step.prompt}
                          citationDisplay={env.citationDisplay}
                        />
                      </div>
                    )}
                    {hintOpen && step.hint && (
                      <div className="sn-v4-scaffold-hint">
                        <SafeMarkdownContent
                          content={step.hint}
                          citations={env.citations}
                          citationDisplay={env.citationDisplay}
                          onOpenCitation={env.onOpenCitation}
                        />
                      </div>
                    )}
                    <div className="sn-v4-scaffold-content">
                      <SafeMarkdownContent
                        content={step.content}
                        citations={env.citations}
                        citationDisplay={env.citationDisplay}
                        onOpenCitation={env.onOpenCitation}
                      />
                    </div>
                    {step.formula && (
                      <div className="sn-v4-scaffold-formula">
                        <SmartFormulaView
                          text={step.formula}
                          displayMode
                          citationDisplay={env.citationDisplay}
                        />
                      </div>
                    )}
                    {env.onAskFollowUp && (
                      <div className="sn-v4-scaffold-step-foot">
                        <button
                          type="button"
                          className="sn-v4-btn"
                          onClick={() =>
                            env.onAskFollowUp?.(`关于第 ${idx + 1} 步「${step.title}」，这一步为什么可以这样推？`)
                          }
                        >
                          这步没懂，追问 AI
                        </button>
                      </div>
                    )}
                  </li>
                )
              })}
            </ol>

            {revealedCount < steps.length && (
              <div className="sn-v4-scaffold-next-row">
                <button
                  type="button"
                  className="sn-v4-action-btn is-primary"
                  onClick={() => setRevealed(revealedCount + 1)}
                >
                  展开下一步（第 {revealedCount + 1} 步：{steps[revealedCount]?.title}）
                </button>
              </div>
            )}
          </section>
        )
      }),

      BoundaryCard: withBoundary("BoundaryCard", ({ props }) => {
        const env = useContext(V4EnvContext)
        const taxonomy = Array.isArray(props.taxonomy) ? props.taxonomy : []
        const premises = Array.isArray(props.premises) ? props.premises : []
        const failureBoundaries = Array.isArray(props.failureBoundaries)
          ? props.failureBoundaries
          : []
        const workarounds = Array.isArray(props.workarounds) ? props.workarounds : []

        return (
          <section
            className={`sn-v4-block sn-v4-boundary${props.compact ? " is-compact" : ""}`}
            data-v4-component="BoundaryCard"
            aria-label={`原理与边界：${props.title}`}
          >
            <div className="sn-v4-block-head">
              <div className="sn-v4-block-title-row">
                <ShieldAlert size={15} aria-hidden="true" className="sn-v4-title-icon" />
                <h4 className="sn-v4-block-title">
                  <SafePlainMathContent as="span" content={props.title} citationDisplay={env.citationDisplay} />
                </h4>
                {props.concept && (
                  <span className="sn-v4-badge">
                    <SafePlainMathContent as="span" content={props.concept} citationDisplay={env.citationDisplay} />
                  </span>
                )}
              </div>
            </div>

            {taxonomy.length > 0 && (
              <div className="sn-v4-boundary-section">
                <h5 className="sn-v4-boundary-sub">全集分类定位</h5>
                <div className="sn-v4-taxonomy-grid">
                  {taxonomy.map((item, idx) => (
                    <div
                      key={`${item.category}-${idx}`}
                      className={`sn-v4-taxonomy-cell${item.highlight ? " is-highlight" : ""}`}
                    >
                      <div className="sn-v4-taxonomy-cat">
                        <SafePlainMathContent as="span" content={item.category} citationDisplay={env.citationDisplay} />
                      </div>
                      {item.criterion && (
                        <div className="sn-v4-taxonomy-meta">
                          划分标准：
                          <SafePlainMathContent as="span" content={item.criterion} citationDisplay={env.citationDisplay} />
                        </div>
                      )}
                      {item.whenToUse && (
                        <div className="sn-v4-taxonomy-use">
                          <SafePlainMathContent as="span" content={item.whenToUse} citationDisplay={env.citationDisplay} />
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="sn-v4-boundary-cols">
              {premises.length > 0 && (
                <div className="sn-v4-boundary-col is-premise">
                  <h5 className="sn-v4-boundary-sub">适用前提</h5>
                  <ul>
                    {premises.map((p, idx) => (
                      <li key={idx}>
                        <SafeMarkdownContent
                          content={p}
                          citations={env.citations}
                          citationDisplay={env.citationDisplay}
                          onOpenCitation={env.onOpenCitation}
                        />
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {failureBoundaries.length > 0 && (
                <div className="sn-v4-boundary-col is-failure">
                  <h5 className="sn-v4-boundary-sub">失效边界 / 常见翻车点</h5>
                  <ul>
                    {failureBoundaries.map((f, idx) => (
                      <li key={idx}>
                        <SafeMarkdownContent
                          content={f}
                          citations={env.citations}
                          citationDisplay={env.citationDisplay}
                          onOpenCitation={env.onOpenCitation}
                        />
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {workarounds.length > 0 && (
                <div className="sn-v4-boundary-col is-workaround">
                  <h5 className="sn-v4-boundary-sub">条件不满足时怎么变通</h5>
                  <ul>
                    {workarounds.map((w, idx) => (
                      <li key={idx}>
                        <SafeMarkdownContent
                          content={w}
                          citations={env.citations}
                          citationDisplay={env.citationDisplay}
                          onOpenCitation={env.onOpenCitation}
                        />
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </section>
        )
      }),

      ClarifyCard: withBoundary("ClarifyCard", ({ props }) => {
        const options = Array.isArray(props.options) ? props.options : []
        const { get, set } = useStateStore()
        const env = useContext(V4EnvContext)
        const fallbackId = useId()
        const statePath =
          props.statePath ||
          `/__clarify/${(props.title || fallbackId).replace(/[^a-zA-Z0-9_-]/g, "_")}`
        const saved = (get(statePath) as { selectedId?: string; customText?: string } | null) ?? {}
        const [draft, setDraft] = useState(saved.customText ?? "")

        const choose = (opt: { id: string; label: string; prompt?: string }) => {
          set(statePath, { ...saved, selectedId: opt.id })
          const promptText = opt.prompt?.trim() || opt.label
          if (env.onSelectClarify) {
            env.onSelectClarify({ optionId: opt.id, label: opt.label, prompt: promptText })
          } else {
            env.onAskFollowUp?.(promptText)
          }
        }

        const submitCustom = () => {
          const text = draft.trim()
          if (!text) return
          set(statePath, { selectedId: "__custom", customText: text })
          if (env.onSelectClarify) {
            env.onSelectClarify({ optionId: "__custom", label: text, prompt: text })
          } else {
            env.onAskFollowUp?.(text)
          }
        }

        return (
          <section
            className="sn-v4-block sn-v4-clarify"
            data-v4-component="ClarifyCard"
            aria-label={props.title || "需求澄清"}
          >
            <div className="sn-v4-block-head">
              <div className="sn-v4-block-title-row">
                <HelpCircle size={15} aria-hidden="true" className="sn-v4-title-icon" />
                <h4 className="sn-v4-block-title">
                  <SafePlainMathContent as="span" content={props.title || "帮我选一个你最想解决的方向"} citationDisplay={env.citationDisplay} />
                </h4>
              </div>
            </div>
            <p className="sn-v4-clarify-question">
              <SafePlainMathContent as="span" content={props.question} citationDisplay={env.citationDisplay} />
            </p>
            <div className="sn-v4-clarify-options" data-option-count={options.length}>
              {options.map((opt) => {
                const selected = saved.selectedId === opt.id
                return (
                  <button
                    key={opt.id}
                    type="button"
                    className={`sn-v4-clarify-opt${selected ? " is-selected" : ""}`}
                    aria-pressed={selected}
                    onClick={() => choose(opt)}
                  >
                    <span className="sn-v4-clarify-opt-label">
                      <SafePlainMathContent as="span" content={opt.label} citationDisplay={env.citationDisplay} />
                    </span>
                    {opt.description && (
                      <span className="sn-v4-clarify-opt-desc">
                        <SafePlainMathContent as="span" content={opt.description} citationDisplay={env.citationDisplay} />
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
            {props.allowCustomInput !== false && (
              <div className="sn-v4-clarify-custom">
                <AutoGrowTextarea
                  minRows={1}
                  maxRows={3}
                  submitOnEnter
                  onSubmit={submitCustom}
                  value={draft}
                  placeholder="或者补充你具体卡住的地方…"
                  aria-label="补充具体需求"
                  onChange={(e) => setDraft(e.target.value)}
                />
                <button
                  type="button"
                  className="sn-v4-btn"
                  disabled={!draft.trim()}
                  onClick={submitCustom}
                >
                  就按这个方向讲
                </button>
              </div>
            )}
          </section>
        )
      }),
    },
    actions: {
      setState: async (params, setState) => {
        if (!params?.statePath) return
        setState((prev) => {
          const next = { ...prev }
          const segments = params.statePath.replace(/^\//, "").split("/").filter(Boolean)
          if (segments.length === 0) return next
          let cursor: Record<string, unknown> = next
          for (let i = 0; i < segments.length - 1; i += 1) {
            const seg = segments[i]
            if (seg === "__proto__" || seg === "constructor" || seg === "prototype") return prev
            const existing = cursor[seg]
            const cloned =
              existing && typeof existing === "object" && !Array.isArray(existing)
                ? { ...(existing as Record<string, unknown>) }
                : {}
            cursor[seg] = cloned
            cursor = cloned
          }
          const leaf = segments[segments.length - 1]
          if (leaf === "__proto__" || leaf === "constructor" || leaf === "prototype") return prev
          cursor[leaf] = params.value
          return next
        })
      },
      askFollowUp: async () => {
        // Handled dynamically by V4MessageView action handlers
      },
      selectClarify: async () => {
        // Handled dynamically by V4MessageView action handlers
      },
      openCitation: async () => {
        // Handled dynamically by V4MessageView action handlers
      },
    },
  },
)

export function UnknownV4ElementFallback({ element }: ComponentRenderProps) {
  return (
    <div className="sn-v4-degraded" role="note" data-v4-unknown={element.type}>
      暂不支持的生成式组件：{element.type}
    </div>
  )
}
