import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Button } from "../../components/ui/button"
import { ForgeActionDialog } from "./ForgeActionDialog"
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  ExternalLink,
  Layers,
  Loader2,
  PauseCircle,
  RotateCcw,
  XCircle,
} from "lucide-react"
import {
  cancelForgeBatch,
  FORGE_BATCHES_CHANGED_EVENT,
  isActiveForgeBatch,
  listForgeBatches,
  previewForgeBatchRetry,
  retryForgeBatch,
  type ForgeBatchItem,
  type ForgeBatchItemStatus,
  type ForgeBatchJob,
  type ForgeBatchKind,
  type ForgeBatchRetryPreview,
  type ForgeBatchStatus,
} from "./forgeApi"

const KIND_LABELS: Record<ForgeBatchKind, string> = {
  quiz: "随堂测验",
  flashcards: "记忆闪卡",
  report: "精讲报告",
  exam_paper: "模拟试卷",
}

const BATCH_STATUS_META: Record<
  ForgeBatchStatus,
  { label: string; tone: "active" | "done" | "warn" | "error" | "muted" }
> = {
  queued: { label: "排队中", tone: "active" },
  running: { label: "运行中", tone: "active" },
  completed: { label: "已完成", tone: "done" },
  partial_failed: { label: "部分失败", tone: "warn" },
  paused_error: { label: "已暂停", tone: "error" },
  cancelled: { label: "已取消", tone: "muted" },
}

const ITEM_STATUS_LABELS: Record<ForgeBatchItemStatus, string> = {
  queued: "排队中",
  running: "生成中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
}

const POLL_INTERVAL_MS = 2800

export interface ForgeBatchProgressPanelProps {
  notebookId: string
  onOpenResult?: (resultKind: string, resultId: string | null, title?: string) => void
  onForgeDataChanged?: () => void
  initialBatches?: readonly ForgeBatchJob[]
}

export function ForgeBatchProgressPanel({
  notebookId,
  onOpenResult,
  onForgeDataChanged,
  initialBatches,
}: ForgeBatchProgressPanelProps) {
  const [batches, setBatches] = useState<ForgeBatchJob[]>(() =>
    initialBatches ? [...initialBatches] : [],
  )
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => {
    const init = new Set<string>()
    for (const b of initialBatches ?? []) {
      if (b.status === "running" || b.status === "queued" || b.status === "partial_failed" || b.status === "paused_error") {
        init.add(b.id)
      }
    }
    return init
  })
  const [panelCollapsed, setPanelCollapsed] = useState(false)
  const [busyBatchId, setBusyBatchId] = useState<string | null>(null)
  const [pendingRetry, setPendingRetry] = useState<{
    batch: ForgeBatchJob
    itemId?: string
    preview: ForgeBatchRetryPreview
  } | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const prevCompletedByBatchRef = useRef<Map<string, number>>(new Map())
  const initializedRef = useRef(Boolean(initialBatches))
  const activeNotebookIdRef = useRef(notebookId)
  // Workspace passes an inline callback. A new identity must not reset a pending preview.
  const onForgeDataChangedRef = useRef(onForgeDataChanged)
  onForgeDataChangedRef.current = onForgeDataChanged
  const requestSeqRef = useRef(0)
  const inFlightControllerRef = useRef<AbortController | null>(null)
  activeNotebookIdRef.current = notebookId

  const applyBatches = useCallback(
    (next: ForgeBatchJob[], targetNotebookId: string) => {
      if (activeNotebookIdRef.current !== targetNotebookId) return
      let anyProgress = false
      for (const b of next) {
        const prevDone = prevCompletedByBatchRef.current.get(b.id)
        if (prevDone !== undefined && b.completed_items > prevDone) {
          anyProgress = true
        }
        prevCompletedByBatchRef.current.set(b.id, b.completed_items)
      }
      setBatches(next)
      setExpandedIds((prev) => {
        if (initializedRef.current && prev.size > 0) return prev
        const auto = new Set(prev)
        for (const b of next) {
          if (
            b.status === "running" ||
            b.status === "queued" ||
            b.status === "partial_failed" ||
            b.status === "paused_error"
          ) {
            auto.add(b.id)
          }
        }
        initializedRef.current = true
        return auto
      })
      if (anyProgress) {
        onForgeDataChangedRef.current?.()
      }
    },
    [],
  )

  const refreshNow = useCallback(
    (targetNotebookId: string) => {
      if (!targetNotebookId) return
      inFlightControllerRef.current?.abort()
      const controller = new AbortController()
      inFlightControllerRef.current = controller
      const seq = ++requestSeqRef.current
      void listForgeBatches(targetNotebookId, controller.signal)
        .then((list) => {
          if (
            controller.signal.aborted ||
            activeNotebookIdRef.current !== targetNotebookId ||
            requestSeqRef.current !== seq
          ) {
            return
          }
          applyBatches(list, targetNotebookId)
        })
        .catch(() => {
          // Non-fatal background fetch error
        })
    },
    [applyBatches],
  )

  // Initial load on mount or notebook switch + refresh on batch creation event
  useEffect(() => {
    requestSeqRef.current += 1
    inFlightControllerRef.current?.abort()
    inFlightControllerRef.current = null
    prevCompletedByBatchRef.current.clear()
    setActionError(null)
    setBusyBatchId(null)
    setPendingRetry(null)
    initializedRef.current = Boolean(initialBatches)
    if (initialBatches) {
      for (const b of initialBatches) {
        prevCompletedByBatchRef.current.set(b.id, b.completed_items)
      }
      setBatches([...initialBatches])
      return
    }
    setBatches([])
    setExpandedIds(new Set())
    refreshNow(notebookId)

    const onChanged = (event: Event) => {
      const detail = (event as CustomEvent<{ notebookId?: string }>).detail
      if (!detail?.notebookId || detail.notebookId === notebookId) {
        setPanelCollapsed(false)
        refreshNow(notebookId)
      }
    }
    window.addEventListener(FORGE_BATCHES_CHANGED_EVENT, onChanged)
    return () => {
      requestSeqRef.current += 1
      inFlightControllerRef.current?.abort()
      inFlightControllerRef.current = null
      window.removeEventListener(FORGE_BATCHES_CHANGED_EVENT, onChanged)
    }
  }, [notebookId, initialBatches, refreshNow])

  const hasActiveBatches = useMemo(
    () => batches.some((b) => b.notebook_id === notebookId && isActiveForgeBatch(b)),
    [batches, notebookId],
  )

  // Zero-idle-polling: ONLY poll while at least one batch is queued or running
  useEffect(() => {
    if (!hasActiveBatches || !notebookId || initialBatches) return
    const timer = window.setInterval(() => {
      refreshNow(notebookId)
    }, POLL_INTERVAL_MS)
    return () => {
      window.clearInterval(timer)
    }
  }, [hasActiveBatches, notebookId, initialBatches, refreshNow])

  const visibleBatches = useMemo(
    () => batches.filter((b) => !notebookId || b.notebook_id === notebookId),
    [batches, notebookId],
  )

  if (visibleBatches.length === 0) return null

  const toggleExpand = (batchId: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev)
      if (next.has(batchId)) next.delete(batchId)
      else next.add(batchId)
      return next
    })
  }

  const handleCancel = async (batchId: string) => {
    if (busyBatchId) return
    const targetNb = notebookId
    setBusyBatchId(batchId)
    setActionError(null)
    try {
      const updated = await cancelForgeBatch(targetNb, batchId)
      if (activeNotebookIdRef.current !== targetNb) return
      setBatches((prev) => prev.map((b) => (b.id === updated.id ? updated : b)))
    } catch (err) {
      if (activeNotebookIdRef.current !== targetNb) return
      setActionError(err instanceof Error ? err.message : "取消批量任务失败")
    } finally {
      if (activeNotebookIdRef.current === targetNb) setBusyBatchId(null)
    }
  }

  const handleRetry = async (batch: ForgeBatchJob, itemId?: string, confirmation?: string) => {
    if (busyBatchId || batch.notebook_id !== notebookId) return
    const batchId = batch.id
    const targetNb = notebookId
    setBusyBatchId(batchId)
    setActionError(null)
    try {
      if (batch.needs_retry_confirmation && !confirmation) {
        const preview = await previewForgeBatchRetry(targetNb, batchId, itemId)
        if (activeNotebookIdRef.current === targetNb) setPendingRetry({ batch, itemId, preview })
        return
      }
      setPendingRetry(null)
      const updated = confirmation
        ? await retryForgeBatch(targetNb, batchId, itemId, confirmation)
        : await retryForgeBatch(targetNb, batchId, itemId)
      if (activeNotebookIdRef.current !== targetNb) return
      setBatches((prev) => prev.map((b) => (b.id === updated.id ? updated : b)))
      setExpandedIds((prev) => new Set(prev).add(batchId))
    } catch (err) {
      if (activeNotebookIdRef.current !== targetNb) return
      setActionError(err instanceof Error ? err.message : "重试批量任务失败")
    } finally {
      if (activeNotebookIdRef.current === targetNb) setBusyBatchId(null)
    }
  }

  const renderItemStatusIcon = (status: ForgeBatchItemStatus) => {
    switch (status) {
      case "running":
        return <Loader2 size={12} className="sn-spin sn-batch-ico-active" />
      case "completed":
        return <CheckCircle2 size={12} className="sn-batch-ico-done" />
      case "failed":
        return <AlertCircle size={12} className="sn-batch-ico-error" />
      case "cancelled":
        return <XCircle size={12} className="sn-batch-ico-muted" />
      default:
        return <Clock size={12} className="sn-batch-ico-muted" />
    }
  }

  const canOpenItem = (item: ForgeBatchItem) =>
    item.status === "completed" && Boolean(item.result_kind) && Boolean(onOpenResult)

  const activeCount = visibleBatches.filter(isActiveForgeBatch).length

  return (
    <section
      className="sn-forge-batch-panel"
      aria-label="批量生成队列"
      data-testid="forge-batch-progress-panel"
    >
      <div className="sn-forge-batch-panel-head">
        <button
          type="button"
          className="sn-forge-batch-panel-toggle"
          aria-expanded={!panelCollapsed}
          onClick={() => setPanelCollapsed((v) => !v)}
        >
          {panelCollapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
          <Layers size={13} />
          <span>批量生成队列</span>
          <span className="sn-forge-batch-panel-count">
            {activeCount > 0 ? `${activeCount} 运行中` : `${visibleBatches.length} 条记录`}
          </span>
        </button>
      </div>

      {actionError && (
        <div className="sn-forge-batch-panel-error" role="alert">
          <AlertCircle size={12} />
          <span>{actionError}</span>
        </div>
      )}

      {pendingRetry && pendingRetry.batch.notebook_id === notebookId && (
        <ForgeActionDialog title="核对重试范围" onClose={() => setPendingRetry(null)}>
          <p className="sn-retry-scope-note">
            旧批次保存的资料可能与最初选择不同。确认后将向模型发送下列文件的内容，不含对话或后来新增的资料。
          </p>
          <div className="sn-forge-action-sources sn-retry-scope-list" tabIndex={0}>
            {pendingRetry.preview.items.map((item) => (
              <section key={item.id}>
                <strong>{item.label} · {item.filenames.length} 份文件</strong>
                <ul>{item.filenames.map((name, index) => (
                  <li key={index}>
                    {name}
                    {item.versions?.[index] != null && <small>第 {item.versions[index]} 版</small>}
                  </li>
                ))}</ul>
              </section>
            ))}
          </div>
          <p className="sn-retry-scope-note">如需更改资料，请取消并重新创建批次。</p>
          <div className="sn-forge-action-buttons">
            <Button type="button" variant="outline" data-testid="retry-scope-cancel"
              onClick={() => setPendingRetry(null)}>取消</Button>
            <Button type="button" data-testid="retry-scope-confirm" disabled={Boolean(busyBatchId)}
              onClick={() => void handleRetry(pendingRetry.batch, pendingRetry.itemId, pendingRetry.preview.confirmation)}>
              确认重试 {pendingRetry.preview.items.length} 项
            </Button>
          </div>
        </ForgeActionDialog>
      )}

      {!panelCollapsed && (
        <div className="sn-forge-batch-list">
          {visibleBatches.slice(0, 8).map((batch) => {
            const active = isActiveForgeBatch(batch)
            const statusMeta = BATCH_STATUS_META[batch.status]
            const expanded = expandedIds.has(batch.id)
            const pct =
              batch.total_items > 0
                ? Math.round((batch.completed_items / batch.total_items) * 100)
                : 0
            const hasRetryableOrQueued = batch.items.some(
              (item) =>
                item.status === "failed" ||
                item.status === "cancelled" ||
                item.status === "queued",
            )
            const canRetryBatch = !active && hasRetryableOrQueued

            return (
              <article
                key={batch.id}
                className={`sn-forge-batch-card is-tone-${statusMeta.tone}`}
                data-testid={`forge-batch-card-${batch.id}`}
              >
                <div className="sn-forge-batch-card-head">
                  <button
                    type="button"
                    className="sn-forge-batch-card-title-btn"
                    aria-expanded={expanded}
                    onClick={() => toggleExpand(batch.id)}
                  >
                    {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    <span className="sn-forge-batch-card-title" title={batch.title}>
                      {batch.title}
                    </span>
                  </button>
                  <span className={`sn-forge-batch-status-badge is-${statusMeta.tone}`}>
                    {active && <Loader2 size={11} className="sn-spin" />}
                    {batch.status === "paused_error" && <PauseCircle size={11} />}
                    <span>{statusMeta.label}</span>
                  </span>
                </div>

                <div className="sn-forge-batch-progress-row">
                  <div className="sn-forge-batch-bar-track" aria-hidden="true">
                    <div
                      className={`sn-forge-batch-bar-fill is-${statusMeta.tone}`}
                      style={{ width: `${Math.max(active ? 6 : 0, Math.min(100, pct))}%` }}
                    />
                  </div>
                  <span className="sn-forge-batch-progress-text">
                    已完成 {batch.completed_items} / {batch.total_items}
                    {batch.failed_items > 0 ? ` · ${batch.failed_items} 失败` : ""}
                  </span>
                </div>

                <div className="sn-forge-batch-card-meta">
                  <span className="sn-forge-batch-kind-pill">{KIND_LABELS[batch.kind]}</span>
                  {batch.model_label && (
                    <span className="sn-forge-batch-model-label" title={batch.model_label}>
                      {batch.model_label}
                    </span>
                  )}
                  <div className="sn-forge-batch-card-actions">
                    {active && (
                      <button
                        type="button"
                        className="sn-forge-job-cancel"
                        disabled={busyBatchId === batch.id}
                        data-testid="forge-batch-cancel-btn"
                        onClick={() => void handleCancel(batch.id)}
                      >
                        取消剩余
                      </button>
                    )}
                    {canRetryBatch && (
                      <button
                        type="button"
                        className="sn-forge-job-action"
                        disabled={busyBatchId === batch.id}
                        data-testid="forge-batch-retry-all-btn"
                        onClick={() => void handleRetry(batch)}
                      >
                        <RotateCcw size={11} />
                        <span>
                          {batch.status === "paused_error" ? "继续 / 重试剩余" : "重试失败项"}
                        </span>
                      </button>
                    )}
                  </div>
                </div>

                {batch.error_message && (
                  <p className="sn-forge-batch-error-note" title={batch.error_message}>
                    {batch.error_message}
                  </p>
                )}

                {expanded && batch.items.length > 0 && (
                  <ul className="sn-forge-batch-items" data-testid={`forge-batch-items-${batch.id}`}>
                    {batch.items.map((item) => (
                      <li
                        key={item.id}
                        className={`sn-forge-batch-item is-status-${item.status}`}
                        data-testid={`forge-batch-item-${item.id}`}
                      >
                        <div className="sn-forge-batch-item-main">
                          {renderItemStatusIcon(item.status)}
                          <span className="sn-forge-batch-item-label" title={item.result_title || item.title || item.label}>
                            {item.item_index + 1}. {item.label}
                          </span>
                          <span className="sn-forge-batch-item-status">
                            {ITEM_STATUS_LABELS[item.status]}
                          </span>
                          <div className="sn-forge-batch-item-ops">
                            {canOpenItem(item) && (
                              <button
                                type="button"
                                className="sn-forge-batch-item-btn is-open"
                                data-testid={`forge-batch-open-item-${item.id}`}
                                onClick={() =>
                                  onOpenResult?.(
                                    item.result_kind || batch.kind,
                                    item.result_id,
                                    item.result_title || item.title || item.label,
                                  )
                                }
                              >
                                <ExternalLink size={11} />
                                <span>打开</span>
                              </button>
                            )}
                            {!active && (item.status === "failed" || item.status === "cancelled") && (
                              <button
                                type="button"
                                className="sn-forge-batch-item-btn is-retry"
                                disabled={busyBatchId === batch.id}
                                data-testid={`forge-batch-retry-item-${item.id}`}
                                onClick={() => void handleRetry(batch, item.id)}
                              >
                                <RotateCcw size={11} />
                                <span>重试</span>
                              </button>
                            )}
                          </div>
                        </div>
                        {item.error_message && (
                          <p className="sn-forge-batch-item-err" title={item.error_message}>
                            {item.error_message}
                          </p>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </article>
            )
          })}
        </div>
      )}
    </section>
  )
}
