import { BookOpen, Eye, EyeOff, Pin, RotateCcw, Sparkles } from "lucide-react"
import { highlightEvidenceText } from "../markdown/evidenceHighlights"
import { buildCitationLocatorKey, formatCitationLocator } from "./api"
import { SafeMarkdownContent, SafePlainMathContent } from "./SafeMarkdownContent"
import { isMarkdownSourceFilename } from "./turnStream"
import type { CitationSnapshot } from "./types"
import type { V4RetrievalTrace } from "./v4/types"

const panelId = (messageId: string) => `answer-citations-${messageId}`
const citationId = (messageId: string, id: string) => `${panelId(messageId)}-${id}`

function formatStrategyLabel(strategy?: string): string {
  if (strategy === "v2_direct_read") return "全量直读"
  if (strategy === "v2_two_hop") return "多路融合 + 二跳"
  if (strategy === "v2_five_layer") return "五层多路融合"
  return "课程检索"
}

export function CitationMarkers({
  messageId, ids, citations,
}: { messageId: string; ids: readonly string[]; citations: ReadonlyMap<string, CitationSnapshot> }) {
  const visible = [...new Set(ids)].filter((id) => citations.has(id))
  if (!visible.length) return null
  return (
    <button
      type="button"
      className="sn-citation-marker"
      aria-label={`查看本段的 ${visible.length} 处引用`}
      aria-controls={panelId(messageId)}
      onClick={() => {
        const panel = document.getElementById(panelId(messageId))
        if (panel instanceof HTMLDetailsElement) panel.open = true
        const first = document.getElementById(citationId(messageId, visible[0]))
        first?.focus({ preventScroll: true })
        first?.scrollIntoView({ block: "nearest" })
      }}
    >
      [{visible.slice(0, 3).join(", ")}{visible.length > 3 ? ` +${visible.length - 3}` : ""}]
    </button>
  )
}

export interface UnreadSourceHint {
  source_id: string
  filename: string
  reason?: string
}

export function AnswerCitations({
  messageId,
  citations,
  onOpenCitation,
  unavailable,
  matchTerms,
  unreadSources,
  retrievalTrace,
  showInlineCitations,
  onToggleInlineCitations,
  canPinRetry,
  isRetrying,
  onPinRetry,
}: {
  messageId: string
  citations: ReadonlyMap<string, CitationSnapshot>
  onOpenCitation?: (snapshot: CitationSnapshot, matchTerms?: readonly string[]) => void
  unavailable?: ReadonlySet<string>
  matchTerms?: readonly string[]
  unreadSources?: readonly UnreadSourceHint[]
  retrievalTrace?: V4RetrievalTrace | null
  showInlineCitations?: boolean
  onToggleInlineCitations?: () => void
  canPinRetry?: boolean
  isRetrying?: boolean
  onPinRetry?: (sourceId: string, filename: string) => void
}) {
  const readSources = retrievalTrace?.read_sources ?? []
  const traceUnread = retrievalTrace?.unread_sources ?? []
  const unread = unreadSources && unreadSources.length > 0 ? unreadSources : traceUnread
  const totalSelected =
    retrievalTrace?.selected_source_count ?? readSources.length + traceUnread.length
  const hasTrace = Boolean(
    retrievalTrace && (totalSelected > 0 || readSources.length > 0 || traceUnread.length > 0),
  )

  if (!citations.size && unread.length === 0 && !hasTrace) return null

  const citedSourceCount = new Set([...citations.values()].map((snap) => snap.source_id)).size
  const groups = new Map<string, CitationSnapshot[]>()
  for (const snapshot of citations.values()) {
    const key = JSON.stringify([snapshot.source_id, snapshot.source_version, snapshot.index_version])
    const group = groups.get(key)
    if (group) group.push(snapshot)
    else groups.set(key, [snapshot])
  }

  const direct = citations.size===1 ? [...citations.values()][0] : undefined
  const pinnedSet = new Set(retrievalTrace?.pinned_source_ids ?? [])
  const isUnifiedPill = Boolean(retrievalTrace !== undefined)

  return (
    <details
      id={panelId(messageId)}
      className={`sn-answer-citations${isUnifiedPill ? " is-unified-pill" : ""}`}
      data-testid={hasTrace ? "retrieval-trace-pill" : undefined}
    >
      <summary className={isUnifiedPill ? "sn-source-pill-summary" : undefined}>
        {isUnifiedPill ? (
          <>
            <BookOpen size={13} className="sn-source-pill-icon" aria-hidden="true" />
            {direct && onOpenCitation && !unavailable?.has(buildCitationLocatorKey(direct)) &&
              <button type="button" className="fusion-single-citation" aria-label={"查看引用 "+direct.filename}
                onClick={event=>{event.preventDefault();event.stopPropagation();onOpenCitation(direct,matchTerms)}}>
                {direct.filename} ↗
              </button>}
            <span className="sn-source-pill-label">
              {citedSourceCount > 0
                ? `来源 · ${citedSourceCount} 份`
                : `已读 ${readSources.length}/${totalSelected} 份资料`}
            </span>
            {citedSourceCount > 0 && hasTrace && (
              <span className="sn-source-pill-sub">
                已读 {readSources.length}/{totalSelected}
              </span>
            )}
            {retrievalTrace?.second_hop_triggered && (
              <span className="sn-source-pill-hop" title="本轮已自动触发二跳追查">
                <Sparkles size={11} aria-hidden="true" />
                二跳
              </span>
            )}
          </>
        ) : (
          <>
            引用来源 · {citedSourceCount} 份资料 · {citations.size} 处
          </>
        )}
      </summary>

      <div className={isUnifiedPill ? "sn-source-pill-drawer" : undefined}>
        {isUnifiedPill && (citations.size > 0 || hasTrace) && (
          <div className="sn-source-drawer-bar">
            {hasTrace && (
              <div className="sn-source-drawer-meta">
                <span className="sn-source-drawer-strategy">
                  {formatStrategyLabel(retrievalTrace?.strategy)}
                </span>
                <span>
                  已读取 {readSources.length} / {totalSelected} 份资料
                </span>
                {pinnedSet.size > 0 && (
                  <span className="sn-v4-trace-badge">
                    <Pin size={10} aria-hidden="true" />
                    保底直读 {pinnedSet.size} 份
                  </span>
                )}
                {retrievalTrace?.second_hop_triggered && (
                  <span className="sn-v4-trace-badge is-accent">
                    <Sparkles size={10} aria-hidden="true" />
                    已自动二跳
                  </span>
                )}
              </div>
            )}
            {citations.size > 0 && onToggleInlineCitations && (
              <button
                type="button"
                role="switch"
                aria-checked={Boolean(showInlineCitations)}
                className={`sn-source-inline-toggle${showInlineCitations ? " is-active" : ""}`}
                data-testid={`toggle-inline-citations-${messageId}`}
                onClick={onToggleInlineCitations}
              >
                {showInlineCitations ? (
                  <Eye size={12} aria-hidden="true" />
                ) : (
                  <EyeOff size={12} aria-hidden="true" />
                )}
                <span>{showInlineCitations ? "隐藏句内角标" : "显示句内角标"}</span>
              </button>
            )}
          </div>
        )}

        {retrievalTrace?.second_hop_triggered &&
          retrievalTrace.second_hop_queries &&
          retrievalTrace.second_hop_queries.length > 0 && (
            <div className="sn-v4-trace-hop2">
              <span className="sn-v4-trace-label">二跳追查词：</span>
              <div className="sn-v4-trace-chips">
                {retrievalTrace.second_hop_queries.map((q) => (
                  <span key={q} className="sn-v4-trace-query-chip">
                    {q}
                  </span>
                ))}
              </div>
            </div>
          )}

        {[...groups].map(([key, snapshots]) => (
          <section className="sn-answer-citation-source" key={key}>
            <header>
              <strong>{snapshots[0].filename}</strong>
              <span>
                版本 {snapshots[0].source_version} · 索引 {snapshots[0].index_version}
              </span>
            </header>
            {snapshots.map((snap) => {
              const isUnavailable = unavailable?.has(buildCitationLocatorKey(snap)) ?? false
              const locator = formatCitationLocator(snap.locator)
              const isMarkdown = isMarkdownSourceFilename(snap.filename)
              return (
                <div className="sn-answer-citation-row" key={snap.citation_id}>
                  <button
                    type="button"
                    id={citationId(messageId, snap.citation_id)}
                    className={`sn-journal-citation-btn${isUnavailable ? " is-unavailable" : ""}`}
                    aria-label={`定位引用 ${snap.citation_id}：${snap.filename} ${locator}`}
                    onClick={() => onOpenCitation?.(snap, matchTerms)}
                  >
                    <span className="sn-journal-citation-id">{snap.citation_id}</span>
                    <span>{locator || "定位原文"}</span>
                  </button>
                  <details key={String(isUnavailable)} open={isUnavailable || undefined}>
                    <summary aria-label={`查看 ${snap.citation_id} 摘录`}>
                      {isUnavailable ? "历史摘录" : "摘录"}
                    </summary>
                    <div
                      className="sn-journal-excerpt-box"
                      data-unavailable={isUnavailable ? "true" : undefined}
                    >
                      {isUnavailable && (
                        <p className="sn-journal-excerpt-warn">
                          原文位置不可用，以下为当时保留的摘录：
                        </p>
                      )}
                      {isMarkdown ? (
                        <>
                          <SafeMarkdownContent content={snap.excerpt} matchTerms={matchTerms} />
                          <details>
                            <summary>查看原文</summary>
                            <blockquote className="sn-journal-excerpt-text">
                              {highlightEvidenceText(snap.excerpt, matchTerms)}
                            </blockquote>
                          </details>
                        </>
                      ) : (
                        <SafePlainMathContent
                          as="blockquote"
                          content={snap.excerpt}
                          matchTerms={matchTerms}
                          className="sn-journal-excerpt-text"
                        />
                      )}
                    </div>
                  </details>
                </div>
              )
            })}
          </section>
        ))}

        {isUnifiedPill && readSources.length > 0 && (
          <details className="sn-source-read-details">
            <summary className="sn-source-read-summary">
              已读取课程资料明细（{readSources.length} 份）
            </summary>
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
                      {isPinned && <span className="sn-v4-trace-badge">直读/置顶</span>}
                      {secText && (
                        <span className="sn-v4-trace-sections" title={secText}>
                          {secText}
                        </span>
                      )}
                    </div>
                    {canPinRetry && onPinRetry && !isPinned && (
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
          </details>
        )}

        {unread.length > 0 && (
          <section className="sn-answer-citation-source is-unread">
            <header>
              <strong>本轮未展开的已选资料</strong>
              <span>{unread.length} 份</span>
            </header>
            {unread.map((src) => (
              <div className="sn-answer-citation-row" key={src.source_id}>
                <span>{src.filename}</span>
                {src.reason && <span className="sn-v4-trace-sections">{src.reason}</span>}
                {canPinRetry && onPinRetry && (
                  <button
                    type="button"
                    className="sn-v4-trace-pin-btn"
                    data-testid={`citation-pin-retry-btn-${src.source_id}`}
                    disabled={isRetrying}
                    onClick={() => onPinRetry(src.source_id, src.filename)}
                  >
                    <Pin size={11} aria-hidden="true" />
                    <span>置顶此文件重答</span>
                  </button>
                )}
              </div>
            ))}
          </section>
        )}
      </div>
    </details>
  )
}
