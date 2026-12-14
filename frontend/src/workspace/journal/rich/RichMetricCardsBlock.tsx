import type { MetricCardsRichBlock } from "./types"

function originLabel(origin: MetricCardsRichBlock["data_origin"]): string {
  if (origin === "course") return "资料原文"
  if (origin === "derived") return "基于资料计算"
  return "教学示例"
}

export interface RichMetricCardsBlockProps {
  block: MetricCardsRichBlock
  citationsSlot?: React.ReactNode
  onFollowUp?: (summary: string) => void
}

export function RichMetricCardsBlock({
  block,
  citationsSlot,
  onFollowUp,
}: RichMetricCardsBlockProps) {
  return (
    <section
      className="sn-learning-block sn-rich-metrics"
      data-rich-kind="metric_cards"
      aria-label={block.title ? `数据卡：${block.title}` : "关键指标数据卡"}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          {block.title && <h4 className="sn-learning-title">{block.title}</h4>}
          <span
            className={`sn-learning-origin-tag is-${
              block.data_origin === "example" ? "example" : "course"
            }`}
          >
            {originLabel(block.data_origin)}
          </span>
          {block.linked_chart_title && (
            <span className="sn-learning-type-tag">关联图表：{block.linked_chart_title}</span>
          )}
        </div>
        {onFollowUp && (
          <button
            type="button"
            className="sn-rich-action-btn"
            onClick={() =>
              onFollowUp(
                `关于数据指标「${block.title || block.cards.map((c) => c.label).join("、")}」：`,
              )
            }
          >
            追问指标
          </button>
        )}
      </div>

      <div className="sn-rich-metrics-grid">
        {block.cards.map((card, idx) => (
          <div key={`${card.label}-${idx}`} className="sn-rich-metric-card">
            <span className="sn-rich-metric-label">{card.label}</span>
            <div className="sn-rich-metric-val-row sn-mono">
              <strong className="sn-rich-metric-value">{card.value}</strong>
              {card.unit && <span className="sn-rich-metric-unit">{card.unit}</span>}
              {card.delta && (
                <span className={`sn-rich-metric-delta is-${card.trend}`}>
                  {card.trend === "up" ? "↑ " : card.trend === "down" ? "↓ " : ""}
                  {card.delta}
                </span>
              )}
            </div>
            {card.note && <span className="sn-rich-metric-note">{card.note}</span>}
          </div>
        ))}
      </div>

      {block.caption && <p className="sn-learning-caption">{block.caption}</p>}
      {citationsSlot}
    </section>
  )
}
