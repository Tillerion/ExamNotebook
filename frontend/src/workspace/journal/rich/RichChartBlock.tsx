import {GraphicPreview} from "../../WideViewer"
import { useMemo, useState } from "react"
import { computeChartYDomain, formatChartValue } from "../learning/LearningChartBlock"
import type { ExtendedChartRichBlock, ExtendedChartType } from "./types"

const SVG_WIDTH = 560
const SVG_HEIGHT = 248
const PAD_LEFT = 56
const PAD_RIGHT = 20
const PAD_TOP = 28
const PAD_BOTTOM = 46

const SERIES_COLORS = [
  "var(--journal-accent, #145c52)",
  "#b75437",
  "#3c63a8",
  "#8c5a18",
  "#6e47a8",
] as const

const SERIES_DASHES = ["", "6 4", "2 3", "8 3 2 3", "4 4"] as const

function originLabel(origin: ExtendedChartRichBlock["data_origin"]): string {
  if (origin === "course") return "资料原文"
  if (origin === "derived") return "基于资料计算"
  return "教学示例"
}

export interface RichChartBlockProps {
  block: ExtendedChartRichBlock
  citationsSlot?: React.ReactNode
  onFollowUp?: (summary: string) => void
}

export function RichChartBlock({
  block,
  citationsSlot,
  onFollowUp,
}: RichChartBlockProps) {
  const [viewType, setViewType] = useState<ExtendedChartType>(block.chart_type)
  const [activeIndex, setActiveIndex] = useState<number | null>(null)

  const canStack =
    block.series.length > 1 &&
    block.series.every((s) => s.values.every((v) => v >= 0))

  const effectiveView: ExtendedChartType =
    viewType === "stacked_bar" && !canStack ? "bar" : viewType

  const domain = useMemo(() => {
    if (effectiveView === "stacked_bar") {
      const totals = block.categories.map((_, idx) =>
        block.series.reduce((sum, s) => sum + Math.max(0, s.values[idx] ?? 0), 0),
      )
      return computeChartYDomain([{ name: "_total", values: totals }], "bar")
    }
    return computeChartYDomain(
      block.series,
      effectiveView === "line" ? "line" : "bar",
    )
  }, [block.categories, block.series, effectiveView])

  const plotW = SVG_WIDTH - PAD_LEFT - PAD_RIGHT
  const plotH = SVG_HEIGHT - PAD_TOP - PAD_BOTTOM
  const count = block.categories.length
  const ySpan = domain.max - domain.min || 1
  const toY = (val: number) => PAD_TOP + ((domain.max - val) / ySpan) * plotH
  const zeroY = toY(Math.min(domain.max, Math.max(domain.min, 0)))
  const slotW = plotW / count

  const xCenter = (idx: number) => {
    if (effectiveView === "line" && count > 1) {
      const margin = Math.min(28, plotW / (count * 2))
      const usable = Math.max(1, plotW - margin * 2)
      return PAD_LEFT + margin + (idx / (count - 1)) * usable
    }
    return PAD_LEFT + slotW * (idx + 0.5)
  }

  const safeActive =
    activeIndex !== null && activeIndex >= 0 && activeIndex < count ? activeIndex : null
  const yHeader = [block.y_label, block.y_unit ? `(${block.y_unit})` : ""]
    .filter(Boolean)
    .join(" ")

  return (
    <section
      className="sn-learning-block sn-learning-chart"
      data-rich-kind="chart"
      data-chart-view={effectiveView}
      aria-label={`统计图：${block.title}`}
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
        </div>

        <div className="sn-rich-head-tools">
          <div className="sn-rich-view-switch" role="group" aria-label="切换图表视图">
            {(
              [
                { id: "bar", label: "柱状" },
                ...(canStack ? [{ id: "stacked_bar", label: "堆叠" }] : []),
                { id: "line", label: "折线" },
              ] as { id: ExtendedChartType; label: string }[]
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`sn-rich-switch-btn${effectiveView === opt.id ? " is-active" : ""}`}
                aria-pressed={effectiveView === opt.id}
                onClick={() => setViewType(opt.id)}
              >
                {opt.label}
              </button>
            ))}
          </div>
          {onFollowUp && (
            <button
              type="button"
              className="sn-rich-action-btn"
              onClick={() => onFollowUp(`关于图表「${block.title}」：`)}
            >
              追问此图
            </button>
          )}
        </div>
      </div>

      <div className="sn-learning-legend" aria-label="图例">
        {block.series.map((s, sIdx) => (
          <span key={s.name} className="sn-learning-legend-item">
            <span
              className="sn-learning-legend-swatch"
              style={{ backgroundColor: SERIES_COLORS[sIdx % SERIES_COLORS.length] }}
              aria-hidden="true"
            />
            <span>{s.name}</span>
          </span>
        ))}
      </div>

      <GraphicPreview className="sn-learning-svg-wrap">
        <svg
          className="sn-learning-svg"
          viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
          role="img"
          aria-label={`${block.title}，共 ${count} 项分类、${block.series.length} 组系列`}
        >
          {yHeader && (
            <text x={PAD_LEFT} y={15} className="sn-learning-axis-title" textAnchor="start">
              {yHeader}
            </text>
          )}

          {domain.ticks.map((tick) => {
            const y = toY(tick)
            return (
              <g key={`t-${tick}`}>
                <line
                  x1={PAD_LEFT}
                  y1={y}
                  x2={SVG_WIDTH - PAD_RIGHT}
                  y2={y}
                  className={tick === 0 ? "sn-learning-axis-line" : "sn-learning-grid-line"}
                />
                <text x={PAD_LEFT - 8} y={y + 4} textAnchor="end" className="sn-learning-axis-tick">
                  {formatChartValue(tick)}
                </text>
              </g>
            )
          })}

          <line
            x1={PAD_LEFT}
            y1={PAD_TOP}
            x2={PAD_LEFT}
            y2={PAD_TOP + plotH}
            className="sn-learning-axis-line"
          />

          {safeActive !== null && (
            <line
              x1={xCenter(safeActive)}
              y1={PAD_TOP}
              x2={xCenter(safeActive)}
              y2={PAD_TOP + plotH}
              className="sn-learning-active-guide"
            />
          )}

          {effectiveView === "stacked_bar" ? (
            <g>
              {block.categories.map((cat, cIdx) => {
                const barW = Math.min(slotW * 0.62, 48)
                const x = xCenter(cIdx) - barW / 2
                let acc = 0
                return (
                  <g key={`stack-${cIdx}-${cat}`}>
                    {block.series.map((s, sIdx) => {
                      const val = Math.max(0, s.values[cIdx] ?? 0)
                      const yBottom = toY(acc)
                      acc += val
                      const yTop = toY(acc)
                      return (
                        <rect
                          key={`${s.name}-${cIdx}`}
                          x={x}
                          y={yTop}
                          width={barW}
                          height={Math.max(1.5, yBottom - yTop)}
                          fill={SERIES_COLORS[sIdx % SERIES_COLORS.length]}
                          fillOpacity={safeActive === null || safeActive === cIdx ? 0.92 : 0.55}
                        />
                      )
                    })}
                  </g>
                )
              })}
            </g>
          ) : effectiveView === "bar" ? (
            <g>
              {block.categories.map((cat, cIdx) => {
                const groupW = Math.min(slotW * 0.74, 72)
                const gap = block.series.length > 1 ? 3 : 0
                const barW = Math.max(
                  5,
                  (groupW - gap * (block.series.length - 1)) / block.series.length,
                )
                const startX = xCenter(cIdx) - groupW / 2
                return (
                  <g key={`bar-${cIdx}-${cat}`}>
                    {block.series.map((s, sIdx) => {
                      const val = s.values[cIdx] ?? 0
                      const valY = toY(val)
                      return (
                        <rect
                          key={`${s.name}-${cIdx}`}
                          x={startX + sIdx * (barW + gap)}
                          y={Math.min(valY, zeroY)}
                          width={barW}
                          height={Math.max(1.5, Math.abs(zeroY - valY))}
                          rx="2"
                          fill={SERIES_COLORS[sIdx % SERIES_COLORS.length]}
                          fillOpacity={safeActive === null || safeActive === cIdx ? 0.92 : 0.55}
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
                const stroke = SERIES_COLORS[sIdx % SERIES_COLORS.length]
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
                      strokeDasharray={dash || undefined}
                    />
                    {s.values.map((val, cIdx) => (
                      <circle
                        key={`${s.name}-pt-${cIdx}`}
                        cx={xCenter(cIdx)}
                        cy={toY(val)}
                        r={safeActive === cIdx ? 5 : 3.5}
                        fill={stroke}
                        stroke="var(--journal-surface-elevated, #ffffff)"
                        strokeWidth="1.6"
                      />
                    ))}
                  </g>
                )
              })}
            </g>
          )}

          {/* Key-point / intersection annotations */}
          {block.annotations.map((ann, idx) => {
            const ax = xCenter(ann.category_index)
            const ay = toY(ann.value)
            return (
              <g key={`cann-${idx}`}>
                <circle
                  cx={ax}
                  cy={ay}
                  r="5"
                  fill="var(--journal-accent, #145c52)"
                  stroke="#ffffff"
                  strokeWidth="1.8"
                />
                <text x={ax} y={Math.max(PAD_TOP + 10, ay - 9)} textAnchor="middle" className="sn-rich-annotation-label">
                  {ann.label}
                </text>
              </g>
            )
          })}

          {block.categories.map((cat, cIdx) => (
            <text
              key={`x-${cIdx}-${cat}`}
              x={xCenter(cIdx)}
              y={PAD_TOP + plotH + 17}
              textAnchor="middle"
              className={`sn-learning-axis-tick${safeActive === cIdx ? " is-active" : ""}`}
            >
              {cat}
            </text>
          ))}

          {block.x_label && (
            <text
              x={PAD_LEFT + plotW / 2}
              y={SVG_HEIGHT - 6}
              textAnchor="middle"
              className="sn-learning-axis-title"
            >
              {block.x_label}
            </text>
          )}

          {block.categories.map((cat, cIdx) => (
            <rect
              key={`hit-${cIdx}-${cat}`}
              x={PAD_LEFT + slotW * cIdx}
              y={PAD_TOP}
              width={slotW}
              height={plotH + 22}
              fill="transparent"
              className="sn-learning-chart-hit"
              onMouseEnter={() => setActiveIndex(cIdx)}
              onMouseLeave={() => setActiveIndex(null)}
              onClick={() => setActiveIndex((prev) => (prev === cIdx ? null : cIdx))}
            />
          ))}
        </svg>
      </GraphicPreview>

      <div className="sn-learning-chart-readout" aria-live="polite">
        <div className="sn-learning-chart-pills" role="group" aria-label="查看数据点">
          {block.categories.map((cat, cIdx) => (
            <button
              key={`pill-${cIdx}-${cat}`}
              type="button"
              className={`sn-learning-cat-btn${safeActive === cIdx ? " is-active" : ""}`}
              aria-pressed={safeActive === cIdx}
              onClick={() => setActiveIndex((prev) => (prev === cIdx ? null : cIdx))}
            >
              {cat}
            </button>
          ))}
        </div>
        {safeActive !== null && (
          <div className="sn-learning-point-values sn-mono">
            <strong>{block.categories[safeActive]}</strong>
            {block.series.map((s) => (
              <span key={s.name}>
                {s.name}: {formatChartValue(s.values[safeActive] ?? 0)}
                {block.y_unit ? ` ${block.y_unit}` : ""}
              </span>
            ))}
          </div>
        )}
      </div>

      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}
      {citationsSlot}
    </section>
  )
}
