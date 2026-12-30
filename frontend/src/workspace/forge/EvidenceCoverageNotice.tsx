import { account } from "../../cloud/client"
import { useLayoutEffect, useEffect, useId, useMemo, useState } from "react"
import { AlertOctagon, AlertTriangle, CheckCircle2, ChevronDown, Link2 } from "lucide-react"
import {
  estimateForgeEvidenceCoverage,
  type ForgeEvidenceCoverageResponse,
  type ForgeFeedKind,
  type ForgeModelSelection,
  type QuizBudgetTier,
} from "./forgeApi"

export interface EvidenceCoverageNoticeProps {
  notebookId: string
  toolKind: ForgeFeedKind
  sourceIds: string[]
  allowFreeGeneration?: boolean
  followSource?: boolean
  onVerifiedWindow?: (confirmed: boolean) => void
  budgetTier?: QuizBudgetTier
  queryHint?: string
  rankingHint?: string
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

function percentage(part: number, total: number): string {
  if (total <= 0) return "未知"
  const pct = part * 100 / total
  if (pct > 0 && pct < 1) return "<1%"
  if (pct < 100 && pct > 99) return ">99%"
  return Math.round(pct) + "%"
}

export function EvidenceCoverageNotice({
  notebookId,
  toolKind,
  sourceIds,
  allowFreeGeneration = false,
  followSource = false,
  queryHint = "",
  rankingHint,
  budgetTier,
  onVerifiedWindow,
  modelSelection,
  coverageOverride,
  className,
}: EvidenceCoverageNoticeProps) {
  const [fetched, setFetched] = useState<{
    scope: string, hint: string, value?: ForgeEvidenceCoverageResponse, error?: string
  } | null>(null)
  const [detailsOpen, setDetailsOpen] = useState(false)
  const detailsId = useId()
  const sourceIdsKey = useMemo(() => JSON.stringify(sourceIds), [sourceIds])
  const modelKey = JSON.stringify([modelSelection?.provider_kind, modelSelection?.provider_id,
    modelSelection?.recipient_revision, modelSelection?.model, modelSelection?.reasoning_effort])

  const identity = account()
  const scope = JSON.stringify([identity?.workspace_id, identity?.account_generation, notebookId, toolKind,
    sourceIdsKey, modelKey, rankingHint, allowFreeGeneration, followSource, budgetTier])
  useEffect(() => {
    setDetailsOpen(false)
  }, [notebookId, toolKind])

  useEffect(() => {
    if (coverageOverride !== undefined) return
    setFetched(prev => prev?.scope === scope ? prev : null)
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
          ...(budgetTier && {budget_tier: budgetTier}),
          query_hint: queryHint.trim(),
          ...(rankingHint && { ranking_hint: (rankingHint + " " + queryHint.trim()).trim().slice(0, 2000) }),
          ...(modelSelection ?? {}),
        },
        controller.signal,
      )
        .then((res) => {
          if (!controller.signal.aborted) setFetched({scope, hint: queryHint, value: res})
        })
        .catch((error: unknown) => {
          if (!controller.signal.aborted) {
            setFetched({scope, hint: queryHint, error: error instanceof Error ? error.message : "暂时无法核对资料范围，请稍后重试。"})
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
    rankingHint,
    modelKey,
    scope,
    budgetTier,
  ])

  const current = fetched?.scope === scope ? fetched : null
  const updating = coverageOverride === undefined && current && current.hint !== queryHint
  const verified = !!current?.value?.budget_tokens && (current.value.model_context_window ?? 0) >= 1_000_000
  useLayoutEffect(() => {
    onVerifiedWindow?.(verified)
    return () => onVerifiedWindow?.(false)
  }, [verified, onVerifiedWindow])
  const issue = current?.error
  if (coverageOverride === undefined && issue) {
    return <p className="sn-forge-field-hint" role="alert">{issue}{updating && " · 更新中"}</p>
  }
  const coverage = coverageOverride !== undefined ? coverageOverride : current?.value
  if (!coverage) return null

  const scoped = coverage.scope_available_chars != null && coverage.scope_source_count != null
  const total = coverage.scope_available_chars ?? coverage.total_available_chars
  const included = coverage.included_chars
  const windowSize = coverage.model_context_window
  const tokens = coverage.estimated_evidence_tokens
  const known = windowSize != null && windowSize > 0 && tokens != null && tokens >= 0
  const ctxTag = formatContextWindowTag(windowSize)
  const items = (coverage.per_source_coverage ?? []).filter(item => !item.scope_excluded)
  const zero = items.filter(item => item.included_chars <= 0)
  const details = items.filter(item => item.included_chars > 0 && (!coverage.truncated || item.truncated))
  const gaps = coverage.chapter_gaps ?? []
  const blocking = included <= 0 || zero.length > 0 || !!coverage.model_warning || gaps.length > 0
  const state = blocking ? "blocking" : coverage.truncated ? "truncated" : "full"
  const Icon = blocking ? AlertOctagon : coverage.truncated ? AlertTriangle : CheckCircle2
  const showToggle = !blocking || details.length > 0
  const expanded = !showToggle || detailsOpen
  const toggleLabel = detailsOpen ? "收起明细"
    : zero.length ? `查看其余截断 (${details.length})` : details.length ? `查看明细 (${details.length})` : "查看估算依据"
  function fileRow(item: (typeof items)[number]) {
    return <li key={item.source_id} className={`sn-evidence-coverage-file-row${item.included_chars ? "" : " is-zero"}`}>
      <span className="sn-evidence-coverage-file-name" title={item.title}>{item.title}</span>
      <span className="sn-evidence-coverage-file-stat">
        <strong>{percentage(item.included_chars, item.total_chars)}</strong>（{formatChineseCharCount(item.included_chars)} / {formatChineseCharCount(item.total_chars)}）
      </span>
    </li>
  }

  return (
    <div className={`sn-evidence-coverage is-${state}${className ? ` ${className}` : ""}`}
      role={blocking ? "alert" : "status"} data-testid="evidence-coverage-notice" data-state={state}>
      <div className="sn-evidence-summary">
        <Icon size={14} className="sn-evidence-coverage-icon" aria-hidden="true" />
        <span>{scoped ? "范围内预计送入" : "资料预计送入"} {percentage(included, total)}</span>
        <span>{known ? "预计窗口占用 " + percentage(tokens, windowSize) : "窗口占用未知"}</span>
        {showToggle && <button type="button" className="sn-evidence-coverage-toggle"
          aria-expanded={detailsOpen} aria-controls={detailsId} aria-label={toggleLabel}
          data-testid="evidence-coverage-toggle" onClick={() => setDetailsOpen(prev => !prev)}>
          <span className="sn-sr-only">{toggleLabel}</span>
          <ChevronDown size={15} className={detailsOpen ? "is-open" : undefined} aria-hidden="true" />
        </button>}
      </div>
      {updating && <span>上次估算 · 更新中</span>}
      {scoped && <div>已聚焦 {coverage.scope_source_count}/{coverage.source_count} 份</div>}
      {budgetTier && <div data-testid="quiz-budget-effective">
        {budgetTier === "extended" ? "扩展" : "标准"} · {coverage.budget_note ||
          (coverage.budget_tokens ? "实际原文上限 " + coverage.budget_tokens.toLocaleString() + " tokens"
            : coverage.budget_chars ? "当前上限 " + coverage.budget_chars.toLocaleString() + " 字" : "当前上限未知")}
      </div>}
      {!budgetTier && coverage.budget_note && <div>{coverage.budget_note}</div>}
      {coverage.scope_note && <div>{coverage.scope_note}</div>}
      {coverage.parse_warnings?.map((message, index) => <strong key={index}>{message}</strong>)}
      {coverage.model_warning && <strong>{coverage.model_warning}</strong>}
      {!!gaps.length && <strong>{coverage.scope_mode && coverage.scope_mode !== "balanced" ? "范围缺口" : "缺少必读内容"}：{gaps.join("、")}</strong>}
      {(included <= 0 || zero.length > 0) && <strong>部分或全部资料预计送入 0 字，请检查索引与资料范围。</strong>}
      {!!zero.length && <ul className="sn-evidence-coverage-list is-breakdown is-blocking-list"
        data-testid="evidence-coverage-blocking-list">{zero.map(fileRow)}</ul>}
      <div id={detailsId} hidden={!expanded}>
        {expanded && <>
          <div>生成前估算 · 已选 {coverage.source_count} 份资料共 {formatChineseCharCount(coverage.total_available_chars)}</div>
          <div>预计送入 / {scoped ? "范围内可用正文" : "可用正文"}：{included.toLocaleString()} / {total.toLocaleString()} 字</div>
          <div>资料上下文 / 模型窗口：{tokens?.toLocaleString() ?? "未知"} / {windowSize?.toLocaleString() || "未知"} tokens
            {ctxTag && `（${ctxTag}）`}</div>
          <div>窗口按模型配置或能力估值，仅估资料上下文，未计其他提示和输出。实际送入与整次请求占用未知。</div>
          {!!details.length && <ul className="sn-evidence-coverage-list is-breakdown is-scrollable"
            data-testid="evidence-coverage-details">{details.map(fileRow)}</ul>}
          {coverage.pairing_active && <div className="sn-evidence-coverage-pairing">
            <Link2 size={13} aria-hidden="true" />已启用原卷题号锚点配对，优先保留对应题号的答案解析。
          </div>}
          {coverage.truncated && <p className="sn-evidence-coverage-advice" data-testid="evidence-coverage-advice">
            建议切换更大上下文模型、精简资料或按章节拆卷
          </p>}
        </>}
      </div>
    </div>
  )
}
