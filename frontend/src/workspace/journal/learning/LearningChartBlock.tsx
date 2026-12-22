import {GraphicPreview} from "../../WideViewer"
import { useMemo, useState } from "react"
import type { ChartLearningBlock, ChartSeries } from "./types"

const SVG_WIDTH = 560
const SVG_HEIGHT = 236
const PAD_LEFT = 56
const PAD_RIGHT = 18
const PAD_TOP = 26
const PAD_BOTTOM = 46

const SERIES_STROKES = [
  "var(--journal-accent, #145c52)",
  "var(--sn-learning-series-2, #b75437)",
  "var(--sn-learning-series-3, #3c63a8)",
] as const

const SERIES_DASHES = ["", "6 4", "2 3"] as const

export interface ChartYDomain {
  min: number
  max: number
  ticks: number[]
}

function niceStep(rawStep: number): number {
  if (!Number.isFinite(rawStep) || rawStep <= 0) return 1
  const exp = Math.floor(Math.log10(rawStep))
  const mag = Math.pow(10, exp)
  const norm = rawStep / mag
  if (norm <= 1) return 1 * mag
  if (norm <= 2) return 2 * mag
  if (norm <= 2.5) return 2.5 * mag
  if (norm <= 5) return 5 * mag
  return 10 * mag
}

export function computeChartYDomain(
  series: readonly ChartSeries[],
  chartType: "line" | "bar",
): ChartYDomain {
  const allValues: number[] = []
  for (const s of series) {
    for (const v of s.values) {
      if (Number.isFinite(v)) allValues.push(v)
    }
  }
  if (allValues.length === 0) {
    return { min: 0, max: 1, ticks: [0, 0.5, 1] }
  }

  let minVal = Math.min(...allValues)
  let maxVal = Math.max(...allValues)

  if (chartType === "bar") {
    minVal = Math.min(0, minVal)
    maxVal = Math.max(0, maxVal)
  } else if (minVal > 0 && minVal <= maxVal * 0.45) {
    minVal = 0
  }

  if (minVal === maxVal) {
    const pad = Math.abs(minVal) > 0 ? Math.abs(minVal) * 0.2 : 1
    minVal = chartType === "bar" && minVal >= 0 ? 0 : minVal - pad
    maxVal = maxVal + pad
  }

  const rawRange = maxVal - minVal
  const step = niceStep(rawRange / 4)
  const niceMin = Math.floor(minVal / step) * step
  const niceMax = Math.ceil(maxVal / step) * step
  const ticks: number[] = []
  const count = Math.min(8, Math.max(2, Math.round((niceMax - niceMin) / step)))
  for (let i = 0; i <= count; i += 1) {
    const tick = niceMin + i * step
    ticks.push(Math.abs(tick) < 1e-10 ? 0 : Number(tick.toPrecision(10)))
  }
  return { min: niceMin, max: niceMax, ticks }
}

export function formatChartValue(value: number): string {
  if (!Number.isFinite(value)) return "0"
  const abs = Math.abs(value)
  if (abs >= 1_000_000) {
    return `${Number((value / 1_000_000).toFixed(2))}M`
  }
  if (abs >= 10_000) {
    return `${Number((value / 1_000).toFixed(1))}k`
  }
  return Number(value.toFixed(2)).toString()
}

function truncateLabel(label: string, maxChars: number): string {
  const chars = Array.from(label)
  if (chars.length <= maxChars) return label
  return `${chars.slice(0, Math.max(1, maxChars - 1)).join("")}…`
}

export interface LearningChartBlockProps {
  block: ChartLearningBlock
  citationsSlot?: React.ReactNode
}

export function LearningChartBlock({
  block,
  citationsSlot,
}: LearningChartBlockProps) {
  const [activeIndex, setActiveIndex] = useState<number | null>(null)

  const domain = useMemo(
    () => computeChartYDomain(block.series, block.chart_type),
    [block.series, block.chart_type],
  )

  const plotWidth = SVG_WIDTH - PAD_LEFT - PAD_RIGHT
  const plotHeight = SVG_HEIGHT - PAD_TOP - PAD_BOTTOM
  const count = block.categories.length
  const ySpan = domain.max - domain.min || 1

  const toY = (val: number) =>
    PAD_TOP + ((domain.max - val) / ySpan) * plotHeight

  const zeroY = toY(Math.min(domain.max, Math.max(domain.min, 0)))

  const slotWidth = plotWidth / count
  const xCenter = (index: number) => {
    if (block.chart_type === "line" && count > 1) {
      const margin = Math.min(28, plotWidth / (count * 2))
      const usable = Math.max(1, plotWidth - margin * 2)
      return PAD_LEFT + margin + (index / (count - 1)) * usable
    }
    return PAD_LEFT + slotWidth * (index + 0.5)
  }

  const maxCatChars = count > 8 ? 5 : count > 5 ? 7 : 10
  const yHeader = [block.y_label, block.y_unit ? `(${block.y_unit})` : ""]
    .filter(Boolean)
    .join(" ")

  const safeActiveIndex =
    activeIndex !== null && activeIndex >= 0 && activeIndex < count
      ? activeIndex
      : null

  const ariaSummary = `${block.title}，${
    block.chart_type === "line" ? "折线图" : "柱状图"
  }，共 ${count} 项分类、${block.series.length} 组数据，${
    block.data_origin === "course" ? "课程数据" : "示例数据"
  }`

  return (
    <section
      className="sn-learning-block sn-learning-chart"
      data-learning-kind="chart"
      data-data-origin={block.data_origin}
      aria-label={`图表：${block.title}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">{block.title}</h4>
          <span
            className={`sn-learning-origin-tag is-${block.data_origin}`}
            data-origin-badge={block.data_origin}
          >
            {block.data_origin === "course" ? "课程数据" : "示例数据"}
          </span>
          <span className="sn-learning-type-tag">
            {block.chart_type === "line" ? "折线图" : "柱状图"}
          </span>
        </div>

        <div className="sn-learning-legend" aria-label="图例">
          {block.series.map((s, sIdx) => {
            const color = SERIES_STROKES[sIdx % SERIES_STROKES.length]
            const dash = SERIES_DASHES[sIdx % SERIES_DASHES.length]
            return (
              <span key={s.name} className="sn-learning-legend-item">
                {block.chart_type === "line" ? (
                  <svg
                    width="18"
                    height="10"
                    viewBox="0 0 18 10"
                    aria-hidden="true"
                  >
                    <line
                      x1="1"
                      y1="5"
                      x2="17"
                      y2="5"
                      stroke={color}
                      strokeWidth="2.4"
                      strokeDasharray={dash || undefined}
                    />
                  </svg>
                ) : (
                  <span
                    className="sn-learning-legend-swatch"
                    style={{ backgroundColor: color }}
                    aria-hidden="true"
                  />
                )}
                <span>{s.name}</span>
              </span>
            )
          })}
        </div>
      </div>

      <GraphicPreview className="sn-learning-svg-wrap">
        <svg
          className="sn-learning-svg"
          viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
          role="img"
          aria-label={ariaSummary}
        >
          {yHeader && (
            <text
              x={PAD_LEFT}
              y={14}
              className="sn-learning-axis-title"
              textAnchor="start"
            >
              {yHeader}
            </text>
          )}

          {domain.ticks.map((tick) => {
            const y = toY(tick)
            const isZero = tick === 0
            return (
              <g key={`tick-${tick}`}>
                <line
                  x1={PAD_LEFT}
                  y1={y}
                  x2={SVG_WIDTH - PAD_RIGHT}
                  y2={y}
                  className={
                    isZero ? "sn-learning-axis-line" : "sn-learning-grid-line"
                  }
                />
                <text
                  x={PAD_LEFT - 8}
                  y={y + 4}
                  textAnchor="end"
                  className="sn-learning-axis-tick"
                >
                  {formatChartValue(tick)}
                </text>
              </g>
            )
          })}

          {/* Y axis rule */}
          <line
            x1={PAD_LEFT}
            y1={PAD_TOP}
            x2={PAD_LEFT}
            y2={PAD_TOP + plotHeight}
            className="sn-learning-axis-line"
          />

          {/* Active column guide */}
          {safeActiveIndex !== null && (
            <line
              x1={xCenter(safeActiveIndex)}
              y1={PAD_TOP}
              x2={xCenter(safeActiveIndex)}
              y2={PAD_TOP + plotHeight}
              className="sn-learning-active-guide"
            />
          )}

          {/* Data geometry */}
          {block.chart_type === "bar" ? (
            <g>
              {block.categories.map((cat, cIdx) => {
                const groupWidth = Math.min(slotWidth * 0.72, 64)
                const gap = block.series.length > 1 ? 3 : 0
                const barWidth = Math.max(
                  6,
                  (groupWidth - gap * (block.series.length - 1)) /
                    block.series.length,
                )
                const groupStart = xCenter(cIdx) - groupWidth / 2
                const isActive = safeActiveIndex === cIdx

                return (
                  <g
                    key={`bar-col-${cIdx}-${cat}`}
                    className={isActive ? "is-active-col" : undefined}
                  >
                    {block.series.map((s, sIdx) => {
                      const val = s.values[cIdx] ?? 0
                      const valY = toY(val)
                      const rectY = Math.min(valY, zeroY)
                      const rectH = Math.max(1.5, Math.abs(zeroY - valY))
                      const rectX = groupStart + sIdx * (barWidth + gap)
                      const fill = SERIES_STROKES[sIdx % SERIES_STROKES.length]
                      return (
                        <rect
                          key={`${s.name}-${cIdx}`}
                          x={rectX}
                          y={rectY}
                          width={barWidth}
                          height={rectH}
                          rx="2"
                          fill={fill}
                          fillOpacity={
                            safeActiveIndex === null || isActive ? 0.92 : 0.55
                          }
                        />
                      )
                    })}
                  </g>
                )
              })}
            </g>
          ) : (
            <g>
              {block.series.map((s, sIdx) => {
                const stroke = SERIES_STROKES[sIdx % SERIES_STROKES.length]
                const dash = SERIES_DASHES[sIdx % SERIES_DASHES.length]
                const pathData = s.values
                  .map(
                    (val, cIdx) =>
                      `${cIdx === 0 ? "M" : "L"}${xCenter(cIdx).toFixed(1)},${toY(val).toFixed(1)}`,
                  )
                  .join(" ")
                return (
                  <g key={s.name}>
                    <path
                      d={pathData}
                      fill="none"
                      stroke={stroke}
                      strokeWidth="2.4"
                      strokeLinejoin="round"
                      strokeLinecap="round"
                      strokeDasharray={dash || undefined}
                    />
                    {s.values.map((val, cIdx) => {
                      const isActive = safeActiveIndex === cIdx
                      return (
                        <circle
                          key={`${s.name}-pt-${cIdx}`}
                          cx={xCenter(cIdx)}
                          cy={toY(val)}
                          r={isActive ? 5 : 3.5}
                          fill={stroke}
                          stroke="var(--journal-surface-elevated, #ffffff)"
                          strokeWidth="1.6"
                        />
                      )
                    })}
                  </g>
                )
              })}
            </g>
          )}

          {/* X axis category ticks */}
          {block.categories.map((cat, cIdx) => (
            <text
              key={`x-${cIdx}-${cat}`}
              x={xCenter(cIdx)}
              y={PAD_TOP + plotHeight + 17}
              textAnchor="middle"
              className={`sn-learning-axis-tick${
                safeActiveIndex === cIdx ? " is-active" : ""
              }`}
            >
              {truncateLabel(cat, maxCatChars)}
            </text>
          ))}

          {block.x_label && (
            <text
              x={PAD_LEFT + plotWidth / 2}
              y={SVG_HEIGHT - 6}
              textAnchor="middle"
              className="sn-learning-axis-title"
            >
              {block.x_label}
            </text>
          )}

          {/* Transparent interactive columns for pointer hover/click inspection */}
          {block.categories.map((cat, cIdx) => (
            <rect
              key={`hit-${cIdx}-${cat}`}
              x={PAD_LEFT + slotWidth * cIdx}
              y={PAD_TOP}
              width={slotWidth}
              height={plotHeight + 22}
              fill="transparent"
              className="sn-learning-chart-hit"
              onMouseEnter={() => setActiveIndex(cIdx)}
              onMouseLeave={() => setActiveIndex(null)}
              onClick={() =>
                setActiveIndex((prev) => (prev === cIdx ? null : cIdx))
              }
            />
          ))}
        </svg>
      </GraphicPreview>

      {/* Compact local category selector & value readout (keyboard accessible, zero API calls) */}
      <div className="sn-learning-chart-readout" aria-live="polite">
        <div
          className="sn-learning-chart-pills"
          role="group"
          aria-label="查看数据点数值"
        >
          {block.categories.map((cat, cIdx) => {
            const selected = safeActiveIndex === cIdx
            return (
              <button
                key={`pill-${cIdx}-${cat}`}
                type="button"
                className={`sn-learning-cat-btn${selected ? " is-active" : ""}`}
                aria-pressed={selected}
                onClick={() =>
                  setActiveIndex((prev) => (prev === cIdx ? null : cIdx))
                }
              >
                {cat}
              </button>
            )
          })}
        </div>
        {safeActiveIndex !== null && (
          <div className="sn-learning-point-values sn-mono">
            <strong>{block.categories[safeActiveIndex]}</strong>
            {block.series.map((s) => (
              <span key={s.name}>
                {s.name}: {formatChartValue(s.values[safeActiveIndex] ?? 0)}
                {block.y_unit ? ` ${block.y_unit}` : ""}
              </span>
            ))}
          </div>
        )}
      </div>

      {(block.caption || block.data_origin === "example") && (
        <p className="sn-learning-caption">
          {block.data_origin === "example" && (
            <span className="sn-learning-example-prefix">
              示例数据（非课程原值）：
            </span>
          )}
          {block.caption || "用于辅助理解变化趋势。"}
        </p>
      )}

      {citationsSlot}
    </section>
  )
}
