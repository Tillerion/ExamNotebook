import { Layers, Pin, RotateCcw, Sparkles } from "lucide-react"
import type { V4RetrievalTrace } from "./types"

export interface RetrievalTracePillProps {
  trace?: V4RetrievalTrace | null
  canRetry?: boolean
  isRetrying?: boolean
  pinnedSourceIds?: readonly string[]
  onPinRetry?: (sourceId: string, filename: string) => void
}

function formatStrategyLabel(strategy?: string): string {
  if (strategy === "v2_direct_read") return "全量直读"
  if (strategy === "v2_two_hop") return "多路融合 + 二跳"
  if (strategy === "v2_five_layer") return "五层多路融合"
  return "课程检索"
}

export function RetrievalTracePill({
  trace,
  canRetry = false,
  isRetrying = false,
  pinnedSourceIds = [],
  onPinRetry,
}: RetrievalTracePillProps) {
  if (!trace) return null
  const readSources = trace.read_sources ?? []
  const unreadSources = trace.unread_sources ?? []
  const totalCount =
    trace.selected_source_count ?? readSources.length + unreadSources.length
  if (totalCount === 0 && readSources.length === 0 && unreadSources.length === 0) {
    return null
  }

  const pinnedSet = new Set([
    ...(trace.pinned_source_ids ?? []),
    ...pinnedSourceIds,
  ])

  return (
    <details
      className="sn-v4-trace-pill"
      data-testid="retrieval-trace-pill"
    >
      <summary className="sn-v4-trace-summary">
        <span className="sn-v4-trace-title">
          <Layers size={13} aria-hidden="true" />
          <span>{formatStrategyLabel(trace.strategy)}</span>
        </span>
        <span className="sn-v4-trace-meta">
          已读取 {readSources.length} / {totalCount} 份资料
        </span>
        {pinnedSet.size > 0 && (
          <span className="sn-v4-trace-badge">
            <Pin size={11} aria-hidden="true" />
            保底直读 {pinnedSet.size} 份
          </span>
        )}
        {trace.second_hop_triggered && (
          <span className="sn-v4-trace-badge is-accent">
            <Sparkles size={11} aria-hidden="true" />
            已自动二跳
          </span>
        )}
        {unreadSources.length > 0 && (
          <span className="sn-v4-trace-unread-hint">
            {unreadSources.length} 份未展开
          </span>
        )}
      </summary>

      <div className="sn-v4-trace-body">
        {trace.second_hop_triggered &&
          trace.second_hop_queries &&
          trace.second_hop_queries.length > 0 && (
            <div className="sn-v4-trace-hop2">
              <span className="sn-v4-trace-label">二跳追查词：</span>
              <div className="sn-v4-trace-chips">
                {trace.second_hop_queries.map((q) => (
                  <span key={q} className="sn-v4-trace-query-chip">
                    {q}
                  </span>
                ))}
              </div>
            </div>
          )}

        {readSources.length > 0 && (
          <div className="sn-v4-trace-section">
            <div className="sn-v4-trace-section-title">
              已读取来源（{readSources.length}）
            </div>
            <ul className="sn-v4-trace-list">
              {readSources.map((src) => {
                const isPinned = pinnedSet.has(src.source_id)
                const secText =
                  src.sections && src.sections.length > 0
                    ? src.sections.slice(0, 3).join(" · ")
                    : ""
                return (
                  <li key={src.source_id} className="sn-v4-trace-row">
                    <div className="sn-v4-trace-row-main">
                      <span className="sn-v4-trace-filename" title={src.filename}>
                        {src.filename}
                      </span>
                      {typeof src.hit_count === "number" && (
                        <span className="sn-v4-trace-stat">{src.hit_count} 处</span>
                      )}
                      {isPinned && (
                        <span className="sn-v4-trace-badge">直读/置顶</span>
                      )}
                      {secText && (
                        <span className="sn-v4-trace-sections" title={secText}>
                          {secText}
                        </span>
                      )}
                    </div>
                    {canRetry && onPinRetry && !isPinned && (
                      <button
                        type="button"
                        className="sn-v4-trace-pin-btn is-subtle"
                        disabled={isRetrying}
                        onClick={() => onPinRetry(src.source_id, src.filename)}
                      >
                        <RotateCcw size={11} aria-hidden="true" />
                        <span>重点重答</span>
                      </button>
                    )}
                  </li>
                )
              })}
            </ul>
          </div>
        )}

        {unreadSources.length > 0 && (
          <div className="sn-v4-trace-section">
            <div className="sn-v4-trace-section-title">
              未展开的已选资料（{unreadSources.length}）
            </div>
            <ul className="sn-v4-trace-list">
              {unreadSources.map((src) => (
                <li key={src.source_id} className="sn-v4-trace-row is-unread">
                  <div className="sn-v4-trace-row-main">
                    <span className="sn-v4-trace-filename" title={src.filename}>
                      {src.filename}
                    </span>
                    {src.reason && (
                      <span className="sn-v4-trace-sections">{src.reason}</span>
                    )}
                  </div>
                  {canRetry && onPinRetry && (
                    <button
                      type="button"
                      className="sn-v4-trace-pin-btn"
                      data-testid={`pin-retry-btn-${src.source_id}`}
                      disabled={isRetrying}
                      onClick={() => onPinRetry(src.source_id, src.filename)}
                    >
                      <Pin size={11} aria-hidden="true" />
                      <span>置顶此文件重答</span>
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        {trace.notes && trace.notes.length > 0 && (
          <div className="sn-v4-trace-notes">
            {trace.notes.map((note) => (
              <span key={note}>{note}</span>
            ))}
          </div>
        )}
      </div>
    </details>
  )
}
