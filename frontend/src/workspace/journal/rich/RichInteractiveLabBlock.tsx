import {GraphicPreview} from "../../WideViewer"
import { useId, useMemo, useState } from "react"
import { SafeMarkdownContent } from "../SafeMarkdownContent"
import { MathTspans } from "./RichDiagramBlock"
import { evaluateSafeExpr } from "./safeExpr"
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
} from "./svgLayout"
import type { InteractiveLabRichBlock } from "./types"

const LAB_COLORS = {
  primary: "var(--sn-diagram-primary, #1b5e91)",
  secondary: "var(--sn-diagram-secondary, #c05232)",
  tertiary: "var(--sn-diagram-tertiary, #2a7b67)",
} as const

const LAB_REGION_FILLS = {
  accent: "rgba(38, 128, 108, 0.14)",
  warm: "rgba(196, 86, 54, 0.16)",
  muted: "rgba(100, 118, 134, 0.12)",
} as const

function originLabel(origin: InteractiveLabRichBlock["data_origin"]): string {
  if (origin === "course") return "资料原文"
  if (origin === "derived") return "基于资料计算"
  return "教学示例"
}

export interface RichInteractiveLabBlockProps {
  block: InteractiveLabRichBlock
  citationsSlot?: React.ReactNode
  onFollowUp?: (summary: string) => void
}

export function RichInteractiveLabBlock({
  block,
  citationsSlot,
  onFollowUp,
}: RichInteractiveLabBlockProps) {
  const arrowId = useId()
  const initialValues = useMemo(() => {
    const init: Record<string, number> = {}
    for (const ctrl of block.controls) {
      init[ctrl.id] = ctrl.default_value
    }
    return init
  }, [block.controls])

  const [values, setValues] = useState<Record<string, number>>(initialValues)

  const handleUpdateControl = (id: string, nextVal: number) => {
    if (!Number.isFinite(nextVal)) return
    setValues((prev) => ({ ...prev, [id]: nextVal }))
  }

  const handleReset = () => {
    setValues(initialValues)
  }

  const axes = useMemo(
    () => ({
      x: computeNiceAxis(block.x_min, block.x_max, 6),
      y: computeNiceAxis(block.y_min, block.y_max, 6),
    }),
    [block.x_min, block.x_max, block.y_min, block.y_max],
  )

  const width = 640
  const padL = 74
  const padR = 38
  const padB = 48
  const plotW = width - padL - padR

  let legendRow = 0
  let legendX = 0
  const legend = block.curves.map((curve) => {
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
  const padT = 32 + legendHeight
  const height = 344 + legendHeight
  const plotH = height - padT - padB

  const toX = (x: number) =>
    padL + ((x - axes.x.min) / (axes.x.max - axes.x.min)) * plotW
  const toY = (y: number) =>
    padT + ((axes.y.max - y) / (axes.y.max - axes.y.min)) * plotH

  // Evaluate curves, regions, key points, and derived metrics purely locally on every slider tick
  const evaluated = useMemo(() => {
    const SAMPLES = 48
    const sampledCurves = block.curves.map((curve) => {
      const rawLo = curve.x_from_expr.trim()
        ? evaluateSafeExpr(curve.x_from_expr, values)
        : axes.x.min
      const rawHi = curve.x_to_expr.trim()
        ? evaluateSafeExpr(curve.x_to_expr, values)
        : axes.x.max
      const segments: Point2D[][] = [[]]
      if (rawLo === null || rawHi === null) return { curve, segments: [] }
      const lo = Math.max(axes.x.min, Math.min(rawLo, rawHi))
      const hi = Math.min(axes.x.max, Math.max(rawLo, rawHi))
      if (hi > lo) {
        const step = (hi - lo) / SAMPLES
        for (let i = 0; i <= SAMPLES; i++) {
          const x = lo + i * step
          const y = evaluateSafeExpr(curve.expr, { ...values, x })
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
      return { curve, segments: segments.filter((points) => points.length >= 2) }
    })

    const evaluatedRegions = block.shaded_regions.map((region) => {
      const hidden = { region, polygon: "", cx: 0, cy: 0, valid: false }
      const rLo = evaluateSafeExpr(region.x_from_expr, values)
      const rHi = evaluateSafeExpr(region.x_to_expr, values)
      if (rLo === null || rHi === null || Math.abs(rHi - rLo) < 1e-6) {
        return hidden
      }
      const lo = Math.max(axes.x.min, Math.min(rLo, rHi))
      const hi = Math.min(axes.x.max, Math.max(rLo, rHi))
      if (hi <= lo) return hidden
      const topPts: Point2D[] = []
      const botPts: Point2D[] = []
      const steps = 28
      for (let i = 0; i <= steps; i++) {
        const x = lo + ((hi - lo) * i) / steps
        const yt = evaluateSafeExpr(region.top_expr, { ...values, x })
        const yb = evaluateSafeExpr(region.bottom_expr, { ...values, x })
        if (yt === null || yb === null) return hidden
        topPts.push({ x: toX(x), y: Math.max(padT, Math.min(height - padB, toY(yt))) })
        botPts.push({ x: toX(x), y: Math.max(padT, Math.min(height - padB, toY(yb))) })
      }
      const ring = [...topPts, ...botPts.reverse()]
      const cx = ring.reduce((s, p) => s + p.x, 0) / ring.length
      const cy = ring.reduce((s, p) => s + p.y, 0) / ring.length
      return {
        region,
        polygon: ring.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" "),
        cx,
        cy,
        valid: true,
      }
    })

    const evaluatedPoints = block.key_points
      .map((pt) => {
        const xv = evaluateSafeExpr(pt.x_expr, values)
        const yv = evaluateSafeExpr(pt.y_expr, values)
        if (xv === null || yv === null) return null
        if (xv < axes.x.min - 1e-6 || xv > axes.x.max + 1e-6) return null
        if (yv < axes.y.min - 1e-6 || yv > axes.y.max + 1e-6) return null
        return {
          x: toX(xv),
          y: toY(yv),
          label: pt.label,
          marker: pt.marker,
        }
      })
      .filter((p): p is NonNullable<typeof p> => p !== null)

    const placedPoints = placeAnnotationsWithoutOverlap(
      evaluatedPoints,
      { left: padL, right: width - padR, top: padT, bottom: height - padB },
    )

    const placedCurveLabels = placeCurveShortLabels(
      sampledCurves
        .map((sc, curveIndex) => {
          const lbl = deriveShortCurveLabel(sc.curve.name, sc.curve.short_label)
          return lbl && sc.segments.length
            ? { curveIndex, label: lbl, points: sc.segments.flat() }
            : null
        })
        .filter((item): item is NonNullable<typeof item> => item !== null),
      { left: padL, right: width - padR, top: padT, bottom: height - padB },
      placedPoints.map((p) => p.box),
    )

    const metrics = block.derived_metrics.map((m) => {
      const val = evaluateSafeExpr(m.expr, values)
      const formatted =
        val === null
          ? "—"
          : Number(val.toFixed(m.precision)).toString()
      return { ...m, formatted }
    })

    return {
      sampledCurves,
      evaluatedRegions,
      evaluatedPoints,
      placedPoints,
      placedCurveLabels,
      metrics,
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [block, values, axes, padT, height])

  const hasZeroY = axes.y.min < 0 && axes.y.max > 0
  const hasZeroX = axes.x.min < 0 && axes.x.max > 0

  return (
    <section
      className="sn-learning-block sn-rich-interactive-lab"
      data-rich-kind="interactive_lab"
      aria-label={`动态交互实验：${block.title}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">{block.title}</h4>
          <span
            className={`sn-learning-origin-tag is-${
              block.data_origin === "example" ? "example" : "course"
            }`}
          >
            {originLabel(block.data_origin)}
          </span>
          <span className="sn-learning-type-tag">动态参数模拟</span>
        </div>
        <div style={{ display: "inline-flex", gap: 6 }}>
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={handleReset}
          >
            重置参数
          </button>
          {onFollowUp && (
            <button
              type="button"
              className="sn-rich-action-btn"
              onClick={() => {
                const paramStr = block.controls
                  .map((c) => `${c.label}=${values[c.id]}${c.unit}`)
                  .join("，")
                onFollowUp(`关于动态图解「${block.title}」（当前参数：${paramStr}）：`)
              }}
            >
              追问此状态
            </button>
          )}
        </div>
      </div>

      {block.summary_formula && (
        <div className="sn-lab-formula-bar">
          <SafeMarkdownContent content={block.summary_formula} />
        </div>
      )}

      {/* Interactive parameter controls (sliders / numeric inputs / toggles) */}
      <div className="sn-lab-controls" role="group" aria-label="交互参数调节">
        {block.controls.map((ctrl) => {
          const curVal = values[ctrl.id] ?? ctrl.default_value
          if (ctrl.control_type === "toggle") {
            const checked = curVal > 0
            return (
              <label key={ctrl.id} className="sn-lab-control-item is-toggle">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => handleUpdateControl(ctrl.id, e.target.checked ? 1 : 0)}
                />
                <span className="sn-lab-control-label">{ctrl.label}</span>
              </label>
            )
          }
          return (
            <div key={ctrl.id} className="sn-lab-control-item">
              <div className="sn-lab-control-head">
                <label
                  htmlFor={`lab-${arrowId}-${ctrl.id}${ctrl.control_type === "number" ? "-num" : ""}`}
                  className="sn-lab-control-label"
                >
                  {ctrl.label}
                </label>
                <div className="sn-lab-control-numwrap">
                  <input
                    id={`lab-${arrowId}-${ctrl.id}-num`}
                    type="number"
                    className="sn-lab-number-input"
                    min={ctrl.min_value}
                    max={ctrl.max_value}
                    step={ctrl.step}
                    value={curVal}
                    aria-label={`${ctrl.label} 数值`}
                    onChange={(e) => {
                      const v = Number(e.target.value)
                      if (Number.isFinite(v)) {
                        handleUpdateControl(
                          ctrl.id,
                          Math.max(ctrl.min_value, Math.min(ctrl.max_value, v)),
                        )
                      }
                    }}
                  />
                  {ctrl.unit && <span className="sn-lab-control-unit">{ctrl.unit}</span>}
                </div>
              </div>
              {ctrl.control_type === "slider" && (
                <input
                  id={`lab-${arrowId}-${ctrl.id}`}
                  type="range"
                  className="sn-lab-slider"
                  min={ctrl.min_value}
                  max={ctrl.max_value}
                  step={ctrl.step}
                  value={curVal}
                  onChange={(e) => handleUpdateControl(ctrl.id, Number(e.target.value))}
                />
              )}
            </div>
          )
        })}
      </div>

      {/* Live derived metrics synced with sliders */}
      {evaluated.metrics.length > 0 && (
        <div className="sn-lab-metrics-grid" role="list" aria-label="实时联动指标">
          {evaluated.metrics.map((m, idx) => (
            <div key={`m-${idx}`} className="sn-lab-metric-card" role="listitem">
              <div className="sn-lab-metric-label">{m.label}</div>
              <div className="sn-lab-metric-value sn-mono">
                {m.formatted}
                {m.unit && <span className="sn-lab-metric-unit"> {m.unit}</span>}
              </div>
              {m.note && <div className="sn-lab-metric-note">{m.note}</div>}
            </div>
          ))}
        </div>
      )}

      {/* Dynamic SVG plot with KaTeX + Songti typography */}
      <GraphicPreview className="sn-rich-svg-scroll">
        <svg
          className="sn-rich-diagram-svg"
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label={`动态坐标图：${block.title}`}
        >
          <defs>
            <marker
              id={arrowId}
              markerWidth="7"
              markerHeight="7"
              refX="5.5"
              refY="3.5"
              orient="auto"
            >
              <path d="M0,1 L6,3.5 L0,6 Z" fill="var(--journal-text-muted, #4a5954)" />
            </marker>
          </defs>

          {legend.length > 0 && (
            <g transform={`translate(${padL}, 16)`} aria-label="图例">
              {legend.map(({ curve, x, y }, idx) => (
                <g key={`leg-${idx}`} transform={`translate(${x}, ${y})`}>
                  <line
                    x1="0"
                    y1="0"
                    x2="20"
                    y2="0"
                    stroke={LAB_COLORS[curve.tone]}
                    strokeWidth="2.4"
                    strokeLinecap="round"
                    strokeDasharray={curve.style === "dashed" ? "5 3" : undefined}
                  />
                  <text
                    x="25"
                    y="4"
                    fill="var(--journal-text, #16211e)"
                    className="sn-rich-legend-label"
                  >
                    <MathTspans text={curve.name} />
                  </text>
                </g>
              ))}
            </g>
          )}

          {evaluated.evaluatedRegions.map(
            (reg, idx) =>
              reg.valid && (
                <g key={`reg-${idx}`}>
                  <polygon
                    points={reg.polygon}
                    fill={LAB_REGION_FILLS[reg.region.tone]}
                    stroke="none"
                  />
                  {reg.region.label && (
                    <text
                      x={reg.cx}
                      y={reg.cy + 4}
                      textAnchor="middle"
                      className="sn-rich-region-label"
                    >
                      <MathTspans text={reg.region.label} />
                    </text>
                  )}
                </g>
              ),
          )}

          {axes.y.ticks.map((yt) => {
            const y = toY(yt)
            const isZero = yt === 0 && hasZeroY
            return (
              <g key={`yt-${yt}`}>
                <line
                  x1={padL}
                  y1={y}
                  x2={width - padR}
                  y2={y}
                  className={isZero ? "sn-rich-zero-axis" : "sn-learning-grid-line"}
                />
                <text
                  x={padL - 9}
                  y={y + 4}
                  textAnchor="end"
                  className="sn-learning-axis-tick"
                  fontFamily={SVG_LATEX_ROMAN_FONT_FAMILY}
                >
                  {formatNiceTick(yt)}
                </text>
              </g>
            )
          })}

          {axes.x.ticks.map((xt) => {
            const x = toX(xt)
            const isZero = xt === 0 && hasZeroX
            return (
              <g key={`xt-${xt}`}>
                <line
                  x1={x}
                  y1={padT}
                  x2={x}
                  y2={height - padB}
                  className={isZero ? "sn-rich-zero-axis" : "sn-learning-grid-line"}
                />
                <text
                  x={x}
                  y={height - padB + 17}
                  textAnchor="middle"
                  className="sn-learning-axis-tick"
                  fontFamily={SVG_LATEX_ROMAN_FONT_FAMILY}
                >
                  {formatNiceTick(xt)}
                </text>
              </g>
            )
          })}

          <line
            x1={padL}
            y1={height - padB}
            x2={padL}
            y2={padT - 8}
            className="sn-learning-axis-line"
            markerEnd={`url(#${arrowId})`}
          />
          <line
            x1={padL}
            y1={height - padB}
            x2={width - padR + 8}
            y2={height - padB}
            className="sn-learning-axis-line"
            markerEnd={`url(#${arrowId})`}
          />

          {block.y_label && (
            <text x={padL} y={padT - 14} textAnchor="start" className="sn-learning-axis-title">
              <MathTspans text={block.y_label} />
            </text>
          )}
          {block.x_label && (
            <text
              x={padL + plotW / 2}
              y={height - 8}
              textAnchor="middle"
              className="sn-learning-axis-title"
            >
              <MathTspans text={block.x_label} />
            </text>
          )}

          {evaluated.sampledCurves.map(({ curve, segments }, idx) => {
            if (!segments.length) return null
            const d = segments.map(buildMonotoneCubicPath).join(" ")
            return (
              <path
                key={`lc-${idx}`}
                d={d}
                fill="none"
                stroke={LAB_COLORS[curve.tone]}
                strokeWidth="2.4"
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeDasharray={curve.style === "dashed" ? "6 4" : undefined}
              />
            )
          })}

          {evaluated.placedCurveLabels.map((item) => {
            const curve = block.curves[item.curveIndex]
            if (!curve) return null
            const color = LAB_COLORS[curve.tone]
            return (
              <g key={`lcl-${item.curveIndex}`} className="sn-rich-curve-inline-badge">
                <rect
                  x={item.box.x}
                  y={item.box.y}
                  width={item.box.w}
                  height={item.box.h}
                  rx="4"
                  fill="var(--journal-surface-elevated, #ffffff)"
                  fillOpacity="0.88"
                  stroke={color}
                  strokeOpacity="0.32"
                  strokeWidth="0.8"
                />
                <text
                  x={item.textX}
                  y={item.textY}
                  fill={color}
                  className="sn-rich-curve-short-label"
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
                    stroke="var(--journal-text-muted, #62726d)"
                    strokeWidth="1"
                    strokeDasharray="2 2"
                  />
                )}
                {pt.marker && (
                  <circle
                    cx={anchorX}
                    cy={anchorY}
                    r="4.5"
                    fill={LAB_COLORS.primary}
                    stroke="var(--journal-surface-elevated, #ffffff)"
                    strokeWidth="1.8"
                  />
                )}
                <rect
                  x={box.x}
                  y={box.y}
                  width={box.w}
                  height={box.h}
                  rx="4"
                  fill="var(--journal-surface-elevated, #ffffff)"
                  fillOpacity="0.92"
                  stroke="var(--journal-border, #d7ddd9)"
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

      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}
      {citationsSlot}
    </section>
  )
}
