import { useEffect, useMemo, useState } from "react"
import { AlertOctagon, AlertTriangle, CheckCircle2, ChevronDown, Link2 } from "lucide-react"
import {
  estimateForgeEvidenceCoverage,
  type ForgeEvidenceCoverageResponse,
  type ForgeFeedKind,
  type ForgeModelSelection,
} from "./forgeApi"

export interface EvidenceCoverageNoticeProps {
  notebookId: string
  toolKind: ForgeFeedKind
  sourceIds: string[]
  allowFreeGeneration?: boolean
  followSource?: boolean
  queryHint?: string
  modelSelection?: ForgeModelSelection
  coverageOverride?: ForgeEvidenceCoverageResponse | null
  className?: string
}

export function formatChineseCharCount(chars: number): string {
  const safe = Math.max(0, Math.round(chars))
  if (safe >= 10_000) {
    return `${(safe / 10_000).toFixed(1)} 万字`
  }
  return `${safe.toLocaleString("zh-CN")} 字`
}

function formatContextWindowTag(ctx: number | null): string | null {
  if (!ctx || ctx <= 0) return null
  if (ctx >= 1_000_000) {
    const m = ctx / 1_000_000
    return `${Number.isInteger(m) ? m : m.toFixed(1)}M 上下文`
  }
  const k = ctx % 1000 === 0 ? ctx / 1000 : ctx % 1024 === 0 ? ctx / 1024 : Math.round(ctx / 1000)
  return `${k}K 上下文`
}

function useIsNarrowViewport(breakpointPx = 600): boolean {
  const [narrow, setNarrow] = useState<boolean>(() => {
    if (typeof window === "undefined") return false
    if (typeof window.matchMedia === "function") {
      return window.matchMedia(`(max-width: ${breakpointPx}px)`).matches
    }
    return window.innerWidth > 0 && window.innerWidth <= breakpointPx
  })

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return
    const mq = window.matchMedia(`(max-width: ${breakpointPx}px)`)
    const update = () => setNarrow(mq.matches)
    update()
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", update)
      return () => mq.removeEventListener("change", update)
    }
    mq.addListener?.(update)
    return () => mq.removeListener?.(update)
  }, [breakpointPx])

  return narrow
}

export function EvidenceCoverageNotice({
  notebookId,
  toolKind,
  sourceIds,
  allowFreeGeneration = false,
  followSource = false,
  queryHint = "",
  modelSelection,
  coverageOverride,
  className,
}: EvidenceCoverageNoticeProps) {
  const [fetched, setFetched] = useState<ForgeEvidenceCoverageResponse | null>(null)
  const [issue, setIssue] = useState<string | null>(null)
  const [detailsOpen, setDetailsOpen] = useState(false)
  const isNarrow = useIsNarrowViewport(600)
  const sourceIdsKey = useMemo(() => [...sourceIds].sort().join(","), [sourceIds])
  const modelKey = useMemo(
    () =>
      [
        modelSelection?.provider_kind ?? "",
        modelSelection?.provider_id ?? "",
        modelSelection?.model ?? "",
        modelSelection?.reasoning_effort ?? "",
      ].join("|"),
    [
      modelSelection?.provider_kind,
      modelSelection?.provider_id,
      modelSelection?.model,
      modelSelection?.reasoning_effort,
    ],
  )

  useEffect(() => {
    setDetailsOpen(false)
  }, [sourceIdsKey, modelKey])

  useEffect(() => {
    if (coverageOverride !== undefined) return
    setIssue(null)
    setFetched(null)
    if (!notebookId || sourceIds.length === 0) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void estimateForgeEvidenceCoverage(
        notebookId,
        {
          tool_kind: toolKind,
          source_ids: sourceIds,
          allow_free_generation: allowFreeGeneration,
          follow_source: followSource,
          query_hint: queryHint.trim(),
          ...(modelSelection ?? {}),
        },
        controller.signal,
      )
        .then((res) => {
          if (!controller.signal.aborted) setFetched(res)
        })
        .catch((error: unknown) => {
          if (!controller.signal.aborted) {
            setIssue(error instanceof Error ? error.message : "暂时无法核对资料范围，请稍后重试。")
          }
        })
    }, 180)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [
    coverageOverride,
    notebookId,
    toolKind,
    sourceIdsKey,
    allowFreeGeneration,
    followSource,
    queryHint,
    modelKey,
  ])

  if (coverageOverride === undefined && issue) {
    return <p className="sn-forge-field-hint" role="alert">{issue}</p>
  }
  const coverage = coverageOverride !== undefined ? coverageOverride : fetched
  if (!coverage || coverage.total_available_chars <= 0) {
    return null
  }

  const ctxTag = formatContextWindowTag(coverage.model_context_window)
  const allItems = coverage.per_source_coverage ?? []
  const truncatedItems = allItems.filter((item) => item.truncated)
  const zeroIncludedItems = allItems.filter((item) => item.total_chars > 0 && item.included_chars <= 0)
  const overallPct = Math.max(0, Math.min(100, Math.round(coverage.coverage_ratio * 100)))
  const isBlocking = overallPct === 0 || coverage.included_chars <= 0 || zeroIncludedItems.length > 0

  // Normal full-coverage state: compact single-line summary bar, per-file breakdown collapsed by default
  if (!coverage.truncated && !isBlocking) {
    return (
      <div
        className={`sn-evidence-coverage is-full${className ? ` ${className}` : ""}`}
        role="status"
        data-testid="evidence-coverage-notice"
        data-state="full"
      >
        <div className="sn-evidence-coverage-bar">
          <CheckCircle2 size={15} className="sn-evidence-coverage-icon" aria-hidden="true" />
          <span className="sn-evidence-coverage-text">
            已选 {coverage.source_count} 份资料共 {formatChineseCharCount(coverage.total_available_chars)} →{" "}
            <strong>预计完整送入（100%）</strong>
          </span>
          <div className="sn-evidence-coverage-right">
            {ctxTag && <span className="sn-evidence-coverage-badge">{ctxTag}</span>}
            {allItems.length > 0 && (
              <button
                type="button"
                className="sn-evidence-coverage-toggle"
                aria-expanded={detailsOpen}
                data-testid="evidence-coverage-toggle"
                onClick={() => setDetailsOpen((prev) => !prev)}
              >
                <span>{detailsOpen ? "收起明细" : "查看明细"}</span>
                <ChevronDown size={12} className={detailsOpen ? "is-open" : undefined} aria-hidden="true" />
              </button>
            )}
          </div>
        </div>
        {detailsOpen && allItems.length > 0 && (
          <ul className="sn-evidence-coverage-list is-breakdown" data-testid="evidence-coverage-details">
            {allItems.map((item) => {
              const pct = Math.max(0, Math.min(100, Math.round(item.coverage_ratio * 100)))
              return (
                <li key={item.source_id} className="sn-evidence-coverage-file-row">
                  <span className="sn-evidence-coverage-file-name" title={item.title}>{item.title}</span>
                  <span className="sn-evidence-coverage-file-stat">
                    {pct}%（{formatChineseCharCount(item.included_chars)} / {formatChineseCharCount(item.total_chars)}）
                  </span>
                </li>
              )
            })}
          </ul>
        )}
      </div>
    )
  }

  // Blocking (0% or zero-included file) or partial truncation:
  // - Blocking 0% files are ALWAYS pinned and directly visible (never hidden).
  // - Non-0% truncated files use compact two-column rows with mobile-first folding & 220px scroll cap.
  const blockingItems = isBlocking
    ? zeroIncludedItems.length > 0
      ? zeroIncludedItems
      : allItems.length > 0
        ? allItems
        : truncatedItems
    : []
  const blockingIds = new Set(blockingItems.map((item) => item.source_id))
  const foldableItems = isBlocking
    ? truncatedItems.filter((item) => !blockingIds.has(item.source_id))
    : truncatedItems
  const defaultVisibleFoldable = isBlocking || isNarrow ? 0 : 2
  const canFoldExtra = foldableItems.length > defaultVisibleFoldable
  const visibleFoldableItems = canFoldExtra && !detailsOpen
    ? foldableItems.slice(0, defaultVisibleFoldable)
    : foldableItems
  const toggleLabel = isBlocking
    ? detailsOpen
      ? "收起其余截断"
      : `查看其余截断 (${foldableItems.length})`
    : isNarrow
      ? detailsOpen
        ? "收起明细"
        : `查看明细 (${foldableItems.length})`
      : detailsOpen
        ? "收起全部"
        : `展开全部 (${foldableItems.length})`

  const renderCompactRow = (item: (typeof allItems)[number], keyPrefix: string, isZeroRow = false) => {
    const pct = isZeroRow
      ? 0
      : Math.max(0, Math.min(99, Math.round(item.coverage_ratio * 100)))
    return (
      <li
        key={`${keyPrefix}-${item.source_id}`}
        className={`sn-evidence-coverage-file-row${isZeroRow ? " is-zero" : ""}`}
      >
        <span className="sn-evidence-coverage-file-name" title={item.title}>{item.title}</span>
        <span className="sn-evidence-coverage-file-stat">
          <strong>{pct}%</strong>（{formatChineseCharCount(item.included_chars)} / {formatChineseCharCount(item.total_chars)}）
        </span>
      </li>
    )
  }

  return (
    <div
      className={`sn-evidence-coverage ${isBlocking ? "is-blocking" : "is-truncated"}${className ? ` ${className}` : ""}`}
      role={isBlocking ? "alert" : "status"}
      data-testid="evidence-coverage-notice"
      data-state={isBlocking ? "blocking" : "truncated"}
    >
      <div className="sn-evidence-coverage-head">
        {isBlocking ? (
          <AlertOctagon size={15} className="sn-evidence-coverage-icon" aria-hidden="true" />
        ) : (
          <AlertTriangle size={15} className="sn-evidence-coverage-icon" aria-hidden="true" />
        )}
        <span className="sn-evidence-coverage-title">
          {isBlocking
            ? `高风险提示：存在 0% 送入资料（整体预计送入 ${overallPct}%），请更换更大上下文模型或精简资料`
            : `部分资料超出当前模型单次输入预算（整体预计送入 ${overallPct}%）`}
        </span>
        <div className="sn-evidence-coverage-right">
          {ctxTag && <span className="sn-evidence-coverage-badge">{ctxTag}</span>}
          {canFoldExtra && (
            <button
              type="button"
              className="sn-evidence-coverage-toggle"
              aria-expanded={detailsOpen}
              data-testid="evidence-coverage-toggle"
              onClick={() => setDetailsOpen((prev) => !prev)}
            >
              <span>{toggleLabel}</span>
              <ChevronDown size={12} className={detailsOpen ? "is-open" : undefined} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
      {blockingItems.length > 0 && (
        <ul
          className="sn-evidence-coverage-list is-breakdown is-blocking-list"
          data-testid="evidence-coverage-blocking-list"
        >
          {blockingItems.map((item) => renderCompactRow(item, "zero", true))}
        </ul>
      )}
      {visibleFoldableItems.length > 0 && (
        <ul
          className={`sn-evidence-coverage-list is-breakdown${detailsOpen ? " is-scrollable" : ""}`}
          data-testid="evidence-coverage-details"
        >
          {visibleFoldableItems.map((item) => renderCompactRow(item, "trunc", false))}
        </ul>
      )}
      {coverage.pairing_active && (
        <div className="sn-evidence-coverage-pairing">
          <Link2 size={13} aria-hidden="true" />
          <span>已启用原卷题号锚点配对：完整保留短原卷，并优先提取对应题号的连续答案解析。</span>
        </div>
      )}
      {!isBlocking && (
        <p className="sn-evidence-coverage-advice" data-testid="evidence-coverage-advice">
          建议切换更大上下文模型、精简资料或按章节拆卷
        </p>
      )}
    </div>
  )
}
