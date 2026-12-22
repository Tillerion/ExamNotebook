import {GraphicPreview} from "../../WideViewer"
import { useId, useMemo, useRef } from "react"
import {
  buildMonotoneCubicPath,
  computeNiceAxis,
  deriveShortCurveLabel,
  estimateTextWidthPx,
  formatNiceTick,
  placeAnnotationsWithoutOverlap,
  placeCurveShortLabels,
  SVG_CJK_FONT_FAMILY,
  SVG_LATEX_MATH_FONT_FAMILY,
  SVG_LATEX_ROMAN_FONT_FAMILY,
  tokenizeSvgMathText,
  wrapFlowText,
  type RectBox,
  type SvgFontKind,
} from "./svgLayout"
import type { DiagramRichBlock } from "./types"

const CURVE_COLORS = {
  primary: "var(--sn-diagram-primary, #1b5e91)",
  secondary: "var(--sn-diagram-secondary, #c05232)",
  tertiary: "var(--sn-diagram-tertiary, #2a7b67)",
} as const

const REGION_FILLS = {
  accent: "rgba(38, 128, 108, 0.11)",
  warm: "rgba(196, 86, 54, 0.11)",
  muted: "rgba(100, 118, 134, 0.09)",
} as const

function originLabel(origin: DiagramRichBlock["data_origin"]): string {
  if (origin === "course") return "资料原文"
  if (origin === "derived") return "基于资料计算"
  return "教学示例"
}

export function svgFontStyleFor(kind: SvgFontKind): {
  fontFamily: string
  fontStyle: "normal" | "italic"
} {
  if (kind === "math_var") {
    return { fontFamily: SVG_LATEX_MATH_FONT_FAMILY, fontStyle: "italic" }
  }
  if (kind === "math_roman") {
    return { fontFamily: SVG_LATEX_ROMAN_FONT_FAMILY, fontStyle: "normal" }
  }
  return { fontFamily: SVG_CJK_FONT_FAMILY, fontStyle: "normal" }
}

export function MathTspans({ text }: { text: string }) {
  const runs = tokenizeSvgMathText(text)
  return (
    <>
      {runs.map((run, idx) => {
        const typo = svgFontStyleFor(run.fontKind)
        if (run.script === "sub") {
          return (
            <tspan
              key={idx}
              dy="3"
              fontSize="76%"
              fontFamily={typo.fontFamily}
              fontStyle={typo.fontStyle}
            >
              {run.text}
              <tspan dy="-3" fontSize="131%">
                {"\u200B"}
              </tspan>
            </tspan>
          )
        }
        if (run.script === "sup") {
          return (
            <tspan
              key={idx}
              dy="-4"
              fontSize="76%"
              fontFamily={typo.fontFamily}
              fontStyle={typo.fontStyle}
            >
              {run.text}
              <tspan dy="4" fontSize="131%">
                {"\u200B"}
              </tspan>
            </tspan>
          )
        }
        return (
          <tspan key={idx} fontFamily={typo.fontFamily} fontStyle={typo.fontStyle}>
            {run.text}
          </tspan>
        )
      })}
    </>
  )
}

export interface RichDiagramBlockProps {
  block: DiagramRichBlock
  citationsSlot?: React.ReactNode
  onFollowUp?: (summary: string) => void
}

function FlowchartSvg({
  block,
  svgRef,
}: {
  block: DiagramRichBlock
  svgRef: React.RefObject<SVGSVGElement | null>
}) {
  const markerId = useId()
  const isVertical = block.direction === "TD"
  const count = block.nodes.length
  const maxLabelW = Math.max(
    136,
    ...block.nodes.map((n) => Math.min(220, estimateTextWidthPx(n.label, 12.5) + 28)),
  )
  const nodeW = isVertical ? Math.max(210, Math.ceil(maxLabelW)) : Math.max(152, Math.ceil(maxLabelW))
  const nodeLines = block.nodes.map((node) => ({
    titles: wrapFlowText(node.label, nodeW - 22, 13),
    subtitles: wrapFlowText(node.sublabel, nodeW - 22, 11),
  }))
  const nodeH = Math.max(60, ...nodeLines.map(({ titles, subtitles }) =>
    titles.length * 16 + subtitles.length * 14 + 20,
  ))
  const gap = isVertical ? 46 : Math.max(
    48, ...block.edges.map((edge) => estimateTextWidthPx(edge.label, 11) + 24),
  )
  const pad = 24

  const layout = useMemo(() => {
    const positions = new Map<string, { x: number; y: number }>()
    block.nodes.forEach((node, idx) => {
      if (isVertical) {
        positions.set(node.id, { x: pad + 90, y: pad + idx * (nodeH + gap) })
      } else {
        positions.set(node.id, { x: pad + idx * (nodeW + gap), y: pad + 38 })
      }
    })
    const width = isVertical
      ? pad * 2 + 180 + nodeW
      : Math.max(400, pad * 2 + count * nodeW + Math.max(0, count - 1) * gap)
    const height = isVertical
      ? Math.max(200, pad * 2 + count * nodeH + Math.max(0, count - 1) * gap)
      : pad * 2 + nodeH + 78
    return { positions, width, height }
  }, [block.nodes, count, gap, isVertical, nodeH, nodeW])

  return (
    <GraphicPreview className="sn-rich-svg-scroll">
      <svg
        ref={svgRef}
        className="sn-rich-diagram-svg"
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        role="img"
        aria-label={`流程图：${block.title}`}
      >
        <defs>
          <marker
            id={markerId}
            markerWidth="8"
            markerHeight="8"
            refX="7"
            refY="4"
            orient="auto"
          >
            <path d="M0,1 L7,4 L0,7 Z" fill="var(--journal-accent, #145c52)" />
          </marker>
        </defs>

        {block.edges.map((edge, idx) => {
          const from = layout.positions.get(edge.from_id)
          const to = layout.positions.get(edge.to_id)
          if (!from || !to) return null
          const x1 = isVertical ? from.x + nodeW / 2 : from.x + nodeW
          const y1 = isVertical ? from.y + nodeH : from.y + nodeH / 2
          const x2 = isVertical ? to.x + nodeW / 2 : to.x
          const y2 = isVertical ? to.y : to.y + nodeH / 2
          const mx = (x1 + x2) / 2
          const my = (y1 + y2) / 2

          const isSkip =
            Math.abs(
              block.nodes.findIndex((n) => n.id === edge.from_id) -
                block.nodes.findIndex((n) => n.id === edge.to_id),
            ) > 1
          const d = isSkip
            ? isVertical
              ? `M${x1},${y1} Q${x1 - 74},${my} ${x2},${y2}`
              : `M${x1},${y1} Q${mx},${y1 - 48} ${x2},${y2}`
            : `M${x1},${y1} L${x2},${y2}`

          const labelX = isSkip && isVertical ? x1 - 46 : mx
          const labelY = isSkip && !isVertical ? y1 - 24 : isVertical ? my : my - 10
          const labelW = edge.label ? estimateTextWidthPx(edge.label, 11) + 12 : 0

          return (
            <g key={`edge-${idx}`}>
              <path
                d={d}
                fill="none"
                stroke="var(--journal-accent, #145c52)"
                strokeWidth="1.9"
                strokeLinecap="round"
                strokeDasharray={edge.style === "dashed" ? "5 4" : undefined}
                markerEnd={`url(#${markerId})`}
              />
              {edge.label && (
                <g>
                  <rect
                    x={labelX - labelW / 2}
                    y={labelY - 12}
                    width={labelW}
                    height={17}
                    rx="4"
                    fill="var(--journal-surface-elevated, #ffffff)"
                    fillOpacity="0.92"
                  />
                  <text
                    x={labelX}
                    y={labelY}
                    textAnchor="middle"
                    className="sn-rich-edge-label"
                  >
                    <MathTspans text={edge.label} />
                  </text>
                </g>
              )}
            </g>
          )
        })}

        {block.nodes.map((node, idx) => {
          const pos = layout.positions.get(node.id)
          if (!pos) return null
          const { titles, subtitles } = nodeLines[idx]
          const top = (nodeH - titles.length * 16 - subtitles.length * 14) / 2
          return (
            <g
              key={node.id}
              className={`sn-rich-flow-node is-${node.tone}`}
              transform={`translate(${pos.x}, ${pos.y})`}
            >
              <rect
                width={nodeW}
                height={nodeH}
                rx="8"
                className="sn-rich-flow-rect"
              />
              {titles.map((line, index) => (
                <text
                  key={index}
                  x={nodeW / 2}
                  y={top + 12 + index * 16}
                  textAnchor="middle"
                  className="sn-rich-flow-title"
                >
                  <MathTspans text={line} />
                </text>
              ))}
              {subtitles.map((line, index) => (
                <text
                  key={index}
                  x={nodeW / 2}
                  y={top + titles.length * 16 + 11 + index * 14}
                  textAnchor="middle"
                  className="sn-rich-flow-sub"
                >
                  <MathTspans text={line} />
                </text>
              ))}
            </g>
          )
        })}
      </svg>
    </GraphicPreview>
  )
}

function isVerticalReferenceCurve(pts: readonly { x: number; y: number }[]): boolean {
  if (pts.length < 2) return false
  const x0 = pts[0].x
  return pts.every((p) => Math.abs(p.x - x0) < 1e-6)
}

function CoordinateSvg({
  block,
  svgRef,
}: {
  block: DiagramRichBlock
  svgRef: React.RefObject<SVGSVGElement | null>
}) {
  const arrowId = useId()
  const legendCurves = useMemo(
    () => block.curves.filter((c) => !isVerticalReferenceCurve(c.points)),
    [block.curves],
  )
  const width = 640
  const padL = 74
  const padR = 38
  const padB = 48
  const plotW = width - padL - padR
  let legendRow = 0
  let legendX = 0
  const legend = legendCurves.map((curve) => {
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
  const height = 352 + legendHeight
  const plotH = height - padT - padB

  const axes = useMemo(() => {
    const xs: number[] = []
    const ys: number[] = []
    for (const c of block.curves) {
      for (const p of c.points) {
        xs.push(p.x)
        ys.push(p.y)
      }
    }
    for (const r of block.shaded_regions) {
      for (const p of r.polygon) {
        xs.push(p.x)
        ys.push(p.y)
      }
    }
    for (const a of block.annotations) {
      xs.push(a.x)
      ys.push(a.y)
    }
    const rawMinX = block.x_min ?? Math.min(0, ...xs)
    const rawMaxX = block.x_max ?? Math.max(10, ...xs)
    const rawMinY = block.y_min ?? Math.min(0, ...ys)
    const rawMaxY = block.y_max ?? Math.max(10, ...ys)
    return {
      x: computeNiceAxis(rawMinX, rawMaxX, 6),
      y: computeNiceAxis(rawMinY, rawMaxY, 6),
    }
  }, [block])

  const toX = (x: number) =>
    padL + ((x - axes.x.min) / (axes.x.max - axes.x.min)) * plotW
  const toY = (y: number) =>
    padT + ((axes.y.max - y) / (axes.y.max - axes.y.min)) * plotH

  // Compute region label positions (near top/bottom quiet zone inside each polygon)
  const regionLayouts = useMemo(() => {
    return block.shaded_regions.map((region) => {
      const screenPts = region.polygon.map((p) => ({ x: toX(p.x), y: toY(p.y) }))
      const minX = Math.min(...screenPts.map((p) => p.x))
      const maxX = Math.max(...screenPts.map((p) => p.x))
      const minY = Math.min(...screenPts.map((p) => p.y))
      const maxY = Math.max(...screenPts.map((p) => p.y))
      const cx = (minX + maxX) / 2
      // Place tall full-height phase bands neatly near the upper third so they rarely hit curves
      const isTallBand = maxY - minY > plotH * 0.65
      const cy = isTallBand ? minY + 38 : (minY + maxY) / 2
      const labelW = region.label ? estimateTextWidthPx(region.label, 12) + 12 : 0
      const box: RectBox = { x: cx - labelW / 2, y: cy - 12, w: labelW, h: 20 }
      return {
        region,
        pointsAttr: screenPts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" "),
        cx,
        cy,
        box,
      }
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [block.shaded_regions, axes])

  // Compute vertical reference line top badges (e.g. "I/II分界") cleanly above the dashed line
  const refCurves = useMemo(
    () => block.curves.filter((c) => isVerticalReferenceCurve(c.points)),
    [block.curves],
  )

  const refObstacles: RectBox[] = useMemo(() => {
    const obs: RectBox[] = regionLayouts
      .filter((r) => Boolean(r.region.label))
      .map((r) => r.box)
    for (const rc of refCurves) {
      if (!rc.name) continue
      const rx = toX(rc.points[0].x)
      const rw = estimateTextWidthPx(rc.name, 11) + 12
      obs.push({ x: rx - rw / 2, y: padT + 2, w: rw, h: 20 })
    }
    return obs
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [regionLayouts, refCurves, axes])

  const placedAnnotations = useMemo(
    () =>
      placeAnnotationsWithoutOverlap(
        block.annotations.map((ann) => ({
          x: toX(ann.x),
          y: toY(ann.y),
          label: ann.label,
          marker: ann.marker,
        })),
        { left: padL, right: width - padR, top: padT, bottom: height - padB },
        refObstacles,
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [block.annotations, axes, refObstacles],
  )

  const placedCurveLabels = useMemo(() => {
    const annObstacles = placedAnnotations.map((a) => a.box)
    const inputs = block.curves
      .map((curve, curveIndex) => {
        if (isVerticalReferenceCurve(curve.points)) return null
        const label = deriveShortCurveLabel(curve.name, curve.short_label)
        if (!label) return null
        return {
          curveIndex,
          label,
          points: curve.points.map((p) => ({ x: toX(p.x), y: toY(p.y) })),
        }
      })
      .filter((v): v is NonNullable<typeof v> => v !== null)
    return placeCurveShortLabels(
      inputs,
      { left: padL, right: width - padR, top: padT, bottom: height - padB },
      [...refObstacles, ...annObstacles],
    )
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [block.curves, axes, refObstacles, placedAnnotations])

  const hasZeroY = axes.y.min < 0 && axes.y.max > 0
  const hasZeroX = axes.x.min < 0 && axes.x.max > 0

  return (
    <GraphicPreview className="sn-rich-svg-scroll">
      <svg
        ref={svgRef}
        className="sn-rich-diagram-svg"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`坐标示意图：${block.title}`}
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

        {/* Clean top legend bar so curve names never collide on the right edge */}
        {legend.length > 0 && (
          <g transform={`translate(${padL}, 16)`} aria-label="图例">
            {legend.map(({ curve, x, y }, idx) => {
                const color = CURVE_COLORS[curve.tone]
                return (
                  <g key={`leg-${idx}`} transform={`translate(${x}, ${y})`}>
                    <line
                      x1="0"
                      y1="0"
                      x2="20"
                      y2="0"
                      stroke={color}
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
                )
            })}
          </g>
        )}

        {/* Shaded regions (under grid & curves for clean readability) */}
        {regionLayouts.map(({ region, pointsAttr, cx, cy, box }, idx) => (
          <g key={`reg-${idx}`}>
            <polygon points={pointsAttr} fill={REGION_FILLS[region.tone]} stroke="none" />
            {region.label && (
              <g>
                <rect
                  x={box.x}
                  y={box.y}
                  width={box.w}
                  height={box.h}
                  rx="4"
                  fill="var(--journal-surface-elevated, #ffffff)"
                  fillOpacity="0.72"
                />
                <text x={cx} y={cy + 3} textAnchor="middle" className="sn-rich-region-label">
                  <MathTspans text={region.label} />
                </text>
              </g>
            )}
          </g>
        ))}

        {/* Clean nice-tick grid lines */}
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

        {/* Crisp L-shaped textbook axes with subtle arrowheads */}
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
          <text x={padL + plotW / 2} y={height - 8} textAnchor="middle" className="sn-learning-axis-title">
            <MathTspans text={block.x_label} />
          </text>
        )}

        {/* Smooth monotone curves & clean reference lines */}
        {block.curves.map((curve, idx) => {
          const screenPts = curve.points.map((p) => ({ x: toX(p.x), y: toY(p.y) }))
          const isRef = isVerticalReferenceCurve(curve.points)
          const d = buildMonotoneCubicPath(screenPts)
          const color = CURVE_COLORS[curve.tone]
          const refX = screenPts[0]?.x ?? padL
          const refW = isRef && curve.name ? estimateTextWidthPx(curve.name, 11) + 12 : 0
          return (
            <g key={`curve-${idx}`}>
              <path
                d={d}
                fill="none"
                stroke={color}
                strokeWidth={isRef ? "1.6" : "2.4"}
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeOpacity={isRef ? "0.8" : "1"}
                strokeDasharray={curve.style === "dashed" ? "6 4" : undefined}
              />
              {isRef && curve.name && (
                <g>
                  <rect
                    x={Math.max(padL + 2, Math.min(width - padR - refW - 2, refX - refW / 2))}
                    y={padT + 3}
                    width={refW}
                    height={19}
                    rx="4"
                    fill="var(--journal-surface-elevated, #ffffff)"
                    fillOpacity="0.9"
                    stroke={color}
                    strokeOpacity="0.35"
                    strokeWidth="0.8"
                  />
                  <text
                    x={Math.max(
                      padL + 2 + refW / 2,
                      Math.min(width - padR - refW / 2 - 2, refX),
                    )}
                    y={padT + 16}
                    textAnchor="middle"
                    fill={color}
                    className="sn-rich-ref-label"
                  >
                    <MathTspans text={curve.name} />
                  </text>
                </g>
              )}
            </g>
          )
        })}

        {/* Direct on-curve short labels (e.g. AVC, SMC, AP_L) for instant visual reading */}
        {placedCurveLabels.map((item) => {
          const curve = block.curves[item.curveIndex]
          if (!curve) return null
          const color = CURVE_COLORS[curve.tone]
          return (
            <g key={`curvelbl-${item.curveIndex}`} className="sn-rich-curve-inline-badge">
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

        {/* Collision-avoided annotations with halo pills and optional leader lines */}
        {block.annotations.map((ann, idx) => {
          const placed = placedAnnotations[idx]
          if (!placed) return null
          const { anchorX, anchorY, box, textX, textY, needsLeader } = placed
          const nearestX = Math.max(box.x, Math.min(box.x + box.w, anchorX))
          const nearestY = Math.max(box.y, Math.min(box.y + box.h, anchorY))
          return (
            <g key={`ann-${idx}`}>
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
              {ann.marker && (
                <circle
                  cx={anchorX}
                  cy={anchorY}
                  r="4.5"
                  fill={CURVE_COLORS.primary}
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
                <MathTspans text={ann.label} />
              </text>
            </g>
          )
        })}
      </svg>
    </GraphicPreview>
  )
}

export function RichDiagramBlock({
  block,
  citationsSlot,
  onFollowUp,
}: RichDiagramBlockProps) {
  const svgRef = useRef<SVGSVGElement | null>(null)

  const handleDownloadSvg = () => {
    const svgEl = svgRef.current
    if (!svgEl) return
    const standalone = svgEl.cloneNode(true) as SVGSVGElement
    const properties = [
      "fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity",
      "stroke-dasharray", "stroke-linecap", "stroke-linejoin",
      "font-family", "font-size", "font-style", "font-weight", "text-anchor", "paint-order",
    ]
    const originals = svgEl.querySelectorAll("*")
    standalone.querySelectorAll<SVGElement>("*").forEach((element, index) => {
      const computed = window.getComputedStyle(originals[index])
      for (const property of properties) {
        const value = computed.getPropertyValue(property)
        if (value && !value.includes("url(")) element.style.setProperty(property, value)
      }
    })
    const background = document.createElementNS("http://www.w3.org/2000/svg", "rect")
    background.setAttribute("width", "100%")
    background.setAttribute("height", "100%")
    if (svgEl.parentElement) {
      background.setAttribute("fill", window.getComputedStyle(svgEl.parentElement).backgroundColor)
    }
    standalone.prepend(background)
    standalone.setAttribute("width", String(svgEl.viewBox.baseVal.width))
    standalone.setAttribute("height", String(svgEl.viewBox.baseVal.height))
    const source = new XMLSerializer().serializeToString(standalone)
    const blob = new Blob([source], { type: "image/svg+xml;charset=utf-8" })
    const url = URL.createObjectURL(blob)
    const link = document.createElement("a")
    link.href = url
    link.download = `${block.title.replace(/[\\/:*?"<>|]/g, "_") || "diagram"}.svg`
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  return (
    <section
      className="sn-learning-block sn-rich-diagram"
      data-rich-kind="diagram"
      data-diagram-type={block.diagram_type}
      aria-label={`图解：${block.title}`}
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
          <span className="sn-learning-type-tag">
            {block.diagram_type === "flowchart" ? "关系流程图" : "坐标图解"}
          </span>
        </div>
        <div style={{ display: "inline-flex", gap: 6 }}>
          <button
            type="button"
            className="sn-rich-action-btn"
            data-exam-export="svg"
            onClick={handleDownloadSvg}
          >
            导出 SVG
          </button>
          {onFollowUp && (
            <button
              type="button"
              className="sn-rich-action-btn"
              onClick={() => onFollowUp(`关于图解「${block.title}」：`)}
            >
              追问此图
            </button>
          )}
        </div>
      </div>

      {block.diagram_type === "flowchart" ? (
        <FlowchartSvg block={block} svgRef={svgRef} />
      ) : (
        <CoordinateSvg block={block} svgRef={svgRef} />
      )}

      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}
      {citationsSlot}
    </section>
  )
}
