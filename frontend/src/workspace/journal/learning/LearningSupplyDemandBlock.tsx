import { lazy, Suspense } from "react"
import { number } from "../../../market"
import type { SupplyDemandLearningBlock } from "./types"

const Market = lazy(() =>
  import("../../../MarketChart").then((m) => ({ default: m.Market })),
)

export interface LearningSupplyDemandBlockProps {
  block: SupplyDemandLearningBlock
  citationsSlot?: React.ReactNode
}

export function LearningSupplyDemandBlock({
  block,
  citationsSlot,
}: LearningSupplyDemandBlockProps) {
  const { params } = block

  return (
    <section
      className="sn-learning-block sn-learning-supply-demand"
      data-learning-kind="supply_demand"
      data-data-origin={block.data_origin}
      aria-label={`供需演示：${block.title}`}
    >
      <div className="sn-learning-head">
        <div className="sn-learning-title-row">
          <h4 className="sn-learning-title">{block.title}</h4>
          <span
            className={`sn-learning-origin-tag is-${block.data_origin}`}
            data-origin-badge={block.data_origin}
          >
            {block.data_origin === "course" ? "课程参数" : "示例参数"}
          </span>
        </div>
        <span className="sn-learning-equation sn-mono">
          Q<sub>d</sub> = {params.demand_intercept} −{" "}
          {number(params.demand_slope)}P · Q<sub>s</sub> ={" "}
          {params.supply_intercept} + {number(params.supply_slope)}P
        </span>
      </div>

      <div className="sn-learning-market-host">
        <Suspense
          fallback={
            <div className="sn-learning-market-fallback" role="status">
              正在加载供需图…
            </div>
          }
        >
          <Market initial={params} variant="workspace" hideHeading />
        </Suspense>
      </div>

      {(block.caption || block.data_origin === "example") && (
        <p className="sn-learning-caption">
          {block.data_origin === "example" && (
            <span className="sn-learning-example-prefix">
              示例参数（非课程原值）：
            </span>
          )}
          {block.caption || "拖动滑块本地观察均衡点移动。"}
        </p>
      )}

      {citationsSlot}
    </section>
  )
}
