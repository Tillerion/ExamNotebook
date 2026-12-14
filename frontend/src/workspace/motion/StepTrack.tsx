import { type CSSProperties } from "react"

/**
 * Smooth horizontal step progress track adapted from UI Moments `step-track`
 * (https://github.com/guanmo-ai/ui-moments, MIT License).
 */
export interface StepTrackProps {
  total: number
  current: number // 0-based active index or completed count
  completedCount?: number
  ariaLabel?: string
  maxNodes?: number
}

export function StepTrack({
  total,
  current,
  completedCount,
  ariaLabel = "学习进度",
  maxNodes = 12,
}: StepTrackProps) {
  if (total <= 0) return null
  const safeCurrent = Math.max(0, Math.min(total - 1, current))
  const done = completedCount ?? safeCurrent
  const progressRatio = total <= 1 ? (done >= 1 ? 1 : 0) : Math.min(1, Math.max(0, done / (total - 1)))

  // For long quizzes/decks (> maxNodes), sample evenly spaced milestone dots so the track stays crisp.
  const nodeCount = Math.min(total, maxNodes)
  const activeNodeIdx =
    total <= maxNodes
      ? safeCurrent
      : Math.min(nodeCount - 1, Math.round((safeCurrent / Math.max(1, total - 1)) * (nodeCount - 1)))
  const doneNodeThreshold =
    total <= maxNodes
      ? done
      : Math.round((done / Math.max(1, total - 1)) * (nodeCount - 1))

  return (
    <div
      className="sn-step-track"
      role="progressbar"
      aria-label={ariaLabel}
      aria-valuemin={1}
      aria-valuemax={total}
      aria-valuenow={Math.min(total, safeCurrent + 1)}
      style={{ "--sn-step-progress": progressRatio } as CSSProperties}
    >
      <span className="sn-step-track-rail" aria-hidden="true" />
      <span className="sn-step-track-fill" aria-hidden="true" />
      {Array.from({ length: nodeCount }, (_, idx) => (
        <i
          key={idx}
          className="sn-step-track-node"
          data-done={idx < doneNodeThreshold ? "true" : undefined}
          data-current={idx === activeNodeIdx ? "true" : undefined}
          aria-hidden="true"
        />
      ))}
    </div>
  )
}
