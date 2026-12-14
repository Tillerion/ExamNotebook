import { CitationMarkers } from "../AnswerCitations"
import type { CitationSnapshot } from "../types"
import { LearningChartBlock } from "./LearningChartBlock"
import { LearningQuizBlock } from "./LearningQuizBlock"
import { LearningSupplyDemandBlock } from "./LearningSupplyDemandBlock"
import type { LearningBlock } from "./types"
import "./learning.css"

export interface LearningBlocksViewProps {
  messageId: string
  blocks: readonly LearningBlock[]
  citationsById: ReadonlyMap<string, CitationSnapshot>
}

export function LearningBlocksView({
  messageId,
  blocks,
  citationsById,
}: LearningBlocksViewProps) {
  if (blocks.length === 0) return null

  return (
    <div className="sn-learning-blocks" aria-label="学习辅助内容">
      {blocks.map((block, idx) => {
        const blockKey = `${block.kind}-${idx}`
        const citationsSlot =
          block.citation_ids.length > 0 ? (
            <CitationMarkers messageId={messageId} ids={block.citation_ids} citations={citationsById} />
          ) : null

        if (block.kind === "chart") {
          return (
            <LearningChartBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
            />
          )
        }
        if (block.kind === "supply_demand") {
          return (
            <LearningSupplyDemandBlock
              key={`${messageId}-${blockKey}`}
              block={block}
              citationsSlot={citationsSlot}
            />
          )
        }
        return (
          <LearningQuizBlock
            key={`${messageId}-${blockKey}`}
            block={block}
            citationsSlot={citationsSlot}
          />
        )
      })}
    </div>
  )
}
