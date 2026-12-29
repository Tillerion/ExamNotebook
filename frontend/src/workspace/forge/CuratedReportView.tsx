import {documentPinch} from "../documentPinch"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { CustomOptions } from "./CustomOptions"
import { LayoutTemplate } from "lucide-react"
import { HotPreview } from "../HotPreview"
import {ReaderDelete, ReaderSlot} from "../ReaderBar"
import { ReaderSelectionToolbar } from "./ReaderSelectionToolbar"
import { SelectDropdown, SettingSwitch } from "../components"
import { download } from "../../cloud/Media"
import { remote } from "../../cloud/client"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { Download, FileBarChart2, Layers, Plus, RefreshCw, Send, Sparkles, Trash2 } from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { RichMarkdownDocument } from "../journal/v4/RichMarkdownDocument"
import type { ForgeDifficulty } from "../settings/learningPersonalizationApi"
import { ForgeBatchModal } from "./ForgeBatchModal"
import { ForgeHandoffBanner, type ForgeLaunchIntent } from "./forgeLaunchIntent"
import { ForgeModelPicker } from "./ForgeModelPicker"
import { DraftCardSkeleton, NotchSlider, SplitActionButton } from "../motion"
import { PublishForgeSourceButton } from "./PublishForgeSourceButton"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { EvidenceCoverageNotice } from "./EvidenceCoverageNotice"
import { useForgeContentZoom } from "./useForgeContentZoom"
import {
  createReport,
  deleteReport,
  FORGE_DIFFICULTY_OPTIONS,
  forgeDifficultyLabel,
  listReports,
  refineReport,
  reportExportUrl,
  type ForgeAsset,
  type ForgeJobKind,
  type ForgeModelSelection,
  type ReportPreset,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const reportsMemoryCache = new Map<string, ForgeAsset[]>()

const REPORT_PRESETS: readonly { value: ReportPreset; label: string }[] = [
  { value: "core_keypoints", label: "核心考点精讲报告" },
  { value: "formula_cheatsheet", label: "公式与定理速查手册" },
  { value: "pitfalls_guide", label: "易错点与避坑指南" },
  { value: "topic_comparison", label: "专题对比梳理表" },
  { value: "custom", label: "自定义研习报告" },
]

export interface CuratedReportViewProps {
  notebookId: string
  notebookTitle: string
  defaultDifficulty?: ForgeDifficulty
  refreshNonce?: number
  focusMode?: "create" | "view"
  focusAssetId?: string | null
  focusNonce?: number
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onOpenItemInTab?: (assetId: string, title?: string) => void
  onForgeDataChanged?: () => void
  onAskTutor?:(prompt:string)=>void
  onOpenSource?: (sourceId: string) => void
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onBackToPath?: () => void
}

export function CuratedReportView({
  notebookId,
  notebookTitle,
  defaultDifficulty = "default",
  refreshNonce = 0,
  focusMode = "view",
  focusAssetId = null,
  focusNonce = 0,
  onTargetTitle,
  onOpenCreate,
  onOpenItemInTab,
  onForgeDataChanged,
  onAskTutor,onOpenSource,
  onStartForgeJob,
  launchIntent = null,
  onClearLaunchIntent,
  onBackToPath,
}: CuratedReportViewProps) {
  const cachedInit = reportsMemoryCache.get(notebookId)
  const reportRef=useRef<HTMLElement>(null)
  const attachReport=useCallback((stage:HTMLElement|null)=>{
    reportRef.current=stage
    const release=documentPinch(stage)
    return ()=>{release?.();reportRef.current=null}
  },[])
  const { contentZoomStyle } = useForgeContentZoom()
  const [reports, setReports] = useState<ForgeAsset[]>(() => cachedInit ?? [])
  const [activeId, setActiveId] = useState<string | null>(() => {
    if (focusAssetId && cachedInit?.some((r) => r.id === focusAssetId)) return focusAssetId
    return cachedInit?.[0]?.id ?? null
  })
  const [creatingMode, setCreatingMode] = useState(() => focusMode === "create")
  const [loading, setLoading] = useState(() => !cachedInit)
  const [busy, setBusy] = useState(false)
  const [refining, setRefining] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelAvailable, setModelAvailable] = useState(false)
  const [modelLabel, setModelLabel] = useState("")
  const [batchModalOpen, setBatchModalOpen] = useState(false)
  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: { available: boolean; label: string }) => {
      setModelSelection(sel)
      setModelAvailable(meta.available)
      setModelLabel(meta.label)
    },
    [],
  )

  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const selectedReadySources = sources.filter((source) => selectedSourceIds.includes(source.id))

  const [title, setTitle] = useState("")
  const [preset, setPreset] = useState<ReportPreset>("core_keypoints")
  const [difficulty, setDifficulty] = useState<ForgeDifficulty>(defaultDifficulty)
  const [extraPrompt, setExtraPrompt] = useState("")
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [refineText, setRefineText] = useState("")
  const pendingRequestRef = useRef<{ fingerprint: string; key: string } | null>(null)

  useEffect(() => {
    pendingRequestRef.current = null
  }, [notebookId])

  const lastConsumedIntentNonce = useRef<number>(0)
  useEffect(() => {
    if (!launchIntent || launchIntent.target !== "report") return
    if (focusAssetId || focusMode === "view") return
    if (lastConsumedIntentNonce.current === launchIntent.nonce) return
    lastConsumedIntentNonce.current = launchIntent.nonce
    setTitle(`${launchIntent.topic} · 精讲报告`)
    setPreset("core_keypoints")
    setExtraPrompt(launchIntent.extraPrompt)
    setCreatingMode(true)
  }, [launchIntent, focusAssetId, focusMode])

  useEffect(() => {
    setDifficulty(defaultDifficulty)
  }, [defaultDifficulty, notebookId])

  const loadSeqRef = useRef(0)
  const lastRefreshNonceRef = useRef(refreshNonce)
  const activeNotebookIdRef = useRef(notebookId)
  activeNotebookIdRef.current = notebookId

  const load = useCallback(async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
    const seq = ++loadSeqRef.current
    const targetNb = notebookId
    const cached = reportsMemoryCache.get(targetNb)
    if (!opts?.silent) {
      if (cached) {
        setReports(cached)
        setLoading(false)
      } else {
        setReports([])
        setLoading(true)
      }
    }
    setError(null)
    try {
      const list = await listReports(targetNb)
      reportsMemoryCache.set(targetNb, list)
      if (seq !== loadSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setReports(list)
      if (list.length > 0) {
        const targetId = opts?.preferId
        if (opts?.forceCreate) {
          setActiveId((prev) => (prev && list.some((r) => r.id === prev) ? prev : list[0].id))
          setCreatingMode(true)
        } else if (targetId && list.some((r) => r.id === targetId)) {
          setActiveId(targetId)
          setCreatingMode(false)
        } else {
          setActiveId((prev) => (prev && list.some((r) => r.id === prev) ? prev : list[0].id))
          if (!opts?.silent) setCreatingMode(false)
        }
      } else {
        setActiveId(null)
        setCreatingMode(true)
      }
    } catch (err) {
      if (seq !== loadSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setError(err instanceof Error ? err.message : "加载报告失败")
    } finally {
      if (seq === loadSeqRef.current && activeNotebookIdRef.current === targetNb) {
        setLoading(false)
      }
    }
  }, [notebookId])

  useEffect(() => {
    void load({
      silent: reportsMemoryCache.has(notebookId),
      preferId: focusMode === "view" ? focusAssetId : null,
      forceCreate: focusMode === "create",
    })
    return () => {
      loadSeqRef.current += 1
    }
  }, [load, notebookId])

  useEffect(() => {
    if (refreshNonce > 0 && refreshNonce !== lastRefreshNonceRef.current) {
      lastRefreshNonceRef.current = refreshNonce
      void load({ silent: true, preferId: focusMode === "view" ? focusAssetId : null })
    }
  }, [refreshNonce, focusMode, focusAssetId, load])

  useEffect(() => {
    if (!focusNonce) return
    if (focusMode === "create") {
      setCreatingMode(true)
    } else if (focusMode === "view" && focusAssetId) {
      setActiveId(focusAssetId)
      setCreatingMode(false)
    }
  }, [focusMode, focusNonce, focusAssetId])

  const active = useMemo(
    () => reports.find((r) => r.id === (focusAssetId ?? activeId)) ?? null,
    [reports, activeId, focusAssetId],
  )
  useEffect(() => {
    if (focusAssetId && active) onTargetTitle?.(active.title)
  }, [focusAssetId, active, onTargetTitle])

  const handleGenerate = async () => {
    setBusy(true)
    setError(null)
    setNotice(null)
    const basePayload = {
      title: title.trim() || undefined,
      preset,
      difficulty,
      source_ids: selectedSourceIds,
      extra_prompt: extraPrompt.trim(),
      allow_free_generation: allowFreeGen,
      ...modelSelection,
    }
    const fingerprint = JSON.stringify({ notebookId, ...basePayload })
    let clientRequestId = pendingRequestRef.current?.fingerprint === fingerprint
      ? pendingRequestRef.current.key
      : ""
    if (!clientRequestId) {
      clientRequestId =
        typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
          ? `rep_${crypto.randomUUID()}`
          : `rep_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
      pendingRequestRef.current = { fingerprint, key: clientRequestId }
    }
    const payload = {
      ...basePayload,
      client_request_id: clientRequestId,
    }
    try {
      if (onStartForgeJob) {
        const presetLabel = REPORT_PRESETS.find((p) => p.value === preset)?.label ?? "精选报告"
        await onStartForgeJob(
          "report",
          title.trim() || `${notebookTitle} · ${presetLabel}`,
          payload as unknown as Record<string, unknown>,
        )
        pendingRequestRef.current = null
        setTitle("")
        onClearLaunchIntent?.()
        setNotice("已提交至后台制作，可在右侧 Forge 进度栏查看实时进度，完成后自动弹窗提醒。")
      } else {
        const targetNb = notebookId
        const created = await createReport(targetNb, payload)
        pendingRequestRef.current = null
        const cached = reportsMemoryCache.get(targetNb)
        if (cached) reportsMemoryCache.set(targetNb, [created, ...cached.filter((r) => r.id !== created.id)])
        if (activeNotebookIdRef.current !== targetNb) return
        setReports((prev) => {
          const next = [created, ...prev.filter((r) => r.id !== created.id)]
          reportsMemoryCache.set(targetNb, next)
          return next
        })
        setActiveId(created.id)
        onClearLaunchIntent?.()
        setCreatingMode(false)
        setTitle("")
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成报告失败")
    } finally {
      setBusy(false)
    }
  }

  const handleRefine = async () => {
    if (!active || refining || !modelAvailable || !refineText.trim()) return
    const targetNb = notebookId
    const submittedText = refineText
    setRefining(true)
    setError(null)
    try {
      const updated = await refineReport(targetNb, active.id, {
        instruction: submittedText.trim(),
        base_revision: active.revision,
        ...modelSelection,
      })
      const cached = reportsMemoryCache.get(targetNb)
      if (cached) reportsMemoryCache.set(targetNb, cached.map((r) => (r.id === updated.id ? updated : r)))
      if (activeNotebookIdRef.current !== targetNb) return
      setReports((prev) => {
        const next = prev.map((r) => (r.id === updated.id ? updated : r))
        reportsMemoryCache.set(targetNb, next)
        return next
      })
      setRefineText((draft) => (draft === submittedText ? "" : draft))
      onForgeDataChanged?.()
    } catch (err) {
      if (activeNotebookIdRef.current !== targetNb) return
      setError(err instanceof Error ? err.message : "修订报告失败")
    } finally {
      setRefining(false)
    }
  }

  const handleDelete = async (id: string) => {
    const targetNb = notebookId
    try {
      await deleteReport(targetNb, id)
      const cached = reportsMemoryCache.get(targetNb)
      if (cached) reportsMemoryCache.set(targetNb, cached.filter((r) => r.id !== id))
      if (activeNotebookIdRef.current !== targetNb) return
      setReports((prev) => {
        const next = prev.filter((r) => r.id !== id)
        reportsMemoryCache.set(targetNb, next)
        if (activeId === id) {
          setActiveId(next[0]?.id ?? null)
          if (next.length === 0) setCreatingMode(true)
        }
        return next
      })
      onForgeDataChanged?.()
    } catch (err) {
      if (activeNotebookIdRef.current !== targetNb) return
      setError(err instanceof Error ? err.message : "删除失败")
    }
  }

  return (
    <div className="sn-forge-view" data-testid="forge-report-view">
      <ReaderSlot group="manage"><header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-report">
            <FileBarChart2 size={16} />
          </span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>精选报告</h2>
        </div>
        <div className="sn-forge-header-actions">
          {!focusAssetId && reports.length > 0 && (
            <div className="sn-forge-asset-pills">
              {reports.slice(0, 4).map((r) => (
                <button
                  key={r.id}
                  type="button"
                  className={`sn-forge-pill${!creatingMode && activeId === r.id ? " is-active" : ""}`}
                  onClick={() => {
                    if (onOpenItemInTab) {
                      onOpenItemInTab(r.id, r.title)
                      return
                    }
                    setActiveId(r.id)
                    setCreatingMode(false)
                  }}
                >
                  <span>{r.title}</span>
                  <span className="sn-mono sn-forge-pill-rev">v{r.revision}</span>
                </button>
              ))}
            </div>
          )}
          <ReaderSlot group="new"><Button data-new-only={!active || undefined}
            type="button"
            size="sm"
            variant={creatingMode ? "secondary" : "default"}
            onClick={() => focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v)}
          >
            <Plus size={13} />
            <span>{creatingMode && active ? "返回报告" : "新建报告"}</span>
          </Button></ReaderSlot>
        </div>
      </header></ReaderSlot>

      <ForgeNoticeStack>
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            onDismiss={() => setError(null)}
          />
        )}
        {notice && (
          <ForgeNoticeBanner
            tone="info"
            message={notice}
            onDismiss={() => setNotice(null)}
          />
        )}
      </ForgeNoticeStack>

      {loading ? (
        <HotPreview course={notebookId} resource="forge/reports"><div className="sn-forge-body">
          <DraftCardSkeleton rows={2} label="正在加载研习报告…" />
        </div></HotPreview>
      ) : focusAssetId && !active ? (
        <div className="sn-forge-empty" role="status">此成果已移除或暂不可用。</div>
      ) : creatingMode || !active ? (
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card" style={contentZoomStyle}>
            <CreationPlan kind="report" title={title || notebookTitle} summary={REPORT_PRESETS.find(p => p.value === preset)?.label ?? "报告大纲"}>
              <ol>{({core_keypoints:["重点概览","知识点详解","复习建议"], formula_cheatsheet:["符号说明","公式与前提","推导要点"], pitfalls_guide:["易错情境","原因辨析","纠错方法"], topic_comparison:["对比维度","异同与联系","典型应用"], custom:["研究问题",extraPrompt || "自定义内容","小结"]})[preset].map((text,i) => <li key={i}>{text}</li>)}</ol>
            </CreationPlan>
            <ForgeModelPicker disabled={busy} onChange={handleModelChange} />
            <ForgeSourcePicker compact
              notebookId={notebookId}
                label="报告依据来源"
              sources={sources}
              selectedSourceIds={selectedSourceIds}
              onChange={setSelectedSourceIds}
            />
            {selectedReadySources.length === selectedSourceIds.length && (
              <EvidenceCoverageNotice
                key={selectedReadySources.map(({ id, version }) => `${id}:${version}`).join(",")}
                notebookId={notebookId}
                toolKind="report"
                sourceIds={selectedSourceIds}
                allowFreeGeneration={allowFreeGen}
                queryHint={[title.trim(), extraPrompt.trim()].filter(Boolean).join(" ")}
                modelSelection={modelSelection}
              />
            )}
            <ForgeHandoffBanner
              intent={launchIntent}
              target="report"
              description="已自动填入精讲报告主题与考点提示"
              onBackToPath={onBackToPath}
              onClear={() => {
                setTitle("")
                setExtraPrompt("")
                onClearLaunchIntent?.()
              }}
            />
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>报告设置</h3>
              <div className="sn-forge-form-grid">
                <div className="sn-forge-field">
                  <span>报告模板</span>
                  <SelectDropdown<ReportPreset>
                    ariaLabel="报告模板"
                    width="full"
                    options={REPORT_PRESETS.map((p) => ({
                      value: p.value,
                      label: p.label,
                    }))}
                    value={preset}
                    onChange={(val) => setPreset(val)}
                  />
                </div>

                <div className="sn-forge-field">
                  <span>深度与难度</span>
                  <NotchSlider
                    showHint
                    mode="track"
                    ariaLabel="深度与难度"
                    value={difficulty}
                    options={FORGE_DIFFICULTY_OPTIONS}
                    onChange={(next) => setDifficulty(next)}
                  />
                </div>
              </div>
            </section>
            <CustomOptions error={error} tags={[!!title && "标题",allowFreeGen && "自由撰写",!!extraPrompt && "补充要求"]}>
              <label className="sn-forge-field" style={{ gridColumn: "1 / -1" }}>
                <span>报告标题（可选）</span>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={2}
                  allowNewlines={false}
                  placeholder={`${notebookTitle} · 核心考点精讲`}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </label>
            <label className="sn-forge-switch-row" data-testid="report-free-gen-toggle">
              <span className="sn-forge-switch-copy">
                <strong>自由撰写（不限课程资料）</strong>
                <small>无资料时按标题和提示词生成</small>
              </span>
              <SettingSwitch
                checked={allowFreeGen}
                onChange={(e) => {
                  const next = e.target.checked
                  setAllowFreeGen(next)
                  if (next) setSelectedSourceIds([])
                }}
              />
            </label>

            <label className="sn-forge-field">
              <span>补充提示词（可选）</span>
              <textarea
                rows={3}
                className="sn-forge-textarea"
                placeholder="例如：用对比表格总结 IIR 与 FIR 滤波器的设计方法与适用场景…"
                value={extraPrompt}
                onChange={(e) => setExtraPrompt(e.target.value)}
              />
            </label>

            </CustomOptions>
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={allowFreeGen} available={modelAvailable}>{REPORT_PRESETS.find(p => p.value === preset)?.label ?? "报告大纲"}</PlanSummary>
              <div className="sn-forge-form-footer-actions">
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy || !modelAvailable}
                  onClick={() => setBatchModalOpen(true)}
                  data-allow-without-source="true"
                  data-testid="report-batch-open-btn"
                >
                  <Layers size={14} />
                  <span>批量生成</span>
                </Button>
                <Button
                  type="button"
                  variant="default"
                  disabled={busy || !modelAvailable}
                  onClick={() => void handleGenerate()}
                  data-testid="report-generate-btn"
                >
                  <Sparkles size={14} />
                  <span>{busy ? "正在提交任务…" : "生成精选报告"}</span>
                </Button>
              </div>
            </div>
          </div>
          <ForgeBatchModal
            open={batchModalOpen}
            onClose={() => setBatchModalOpen(false)}
            notebookId={notebookId}
            notebookTitle={notebookTitle}
            kind="report"
            sources={sources}
            initialSourceIds={selectedSourceIds}
            sharedConfig={{
              preset,
              difficulty,
              allow_free_generation: allowFreeGen,
              ...modelSelection,
            }}
            initialPrompt={extraPrompt}
            modelLabel={modelLabel}
            modelAvailable={modelAvailable}
            summaryTags={[
              REPORT_PRESETS.find((p) => p.value === preset)?.label ?? "精讲报告",
              FORGE_DIFFICULTY_OPTIONS.find((d) => d.value === difficulty)?.shortLabel ?? difficulty,
            ]}
            onCreated={(batch) => {
              setNotice(`已创建批量报告队列「${batch.title}」（共 ${batch.total_items} 项），可在右侧 Forge 批量队列查看进度。`)
              onForgeDataChanged?.()
            }}
          />
        </div>
      ) : (
        <div className="sn-forge-body">
          <ReaderSlot group="manage"><div className="sn-forge-paper-meta">
            <div className="sn-forge-paper-badges">
              <Badge variant="accent">{active.title}</Badge>
              <Badge variant="outline" className="sn-mono">
                {forgeDifficultyLabel(active.difficulty)} · v{active.revision}
              </Badge>
              {typeof active.meta.model === "string" && active.meta.model && (
                <Badge variant="outline">{active.meta.model}</Badge>
              )}
            </div>
            <div className="sn-forge-paper-ops">
              <PublishForgeSourceButton key={`${active.id}:${active.revision}`} notebookId={notebookId}
                selection={{ kind: "report", asset_id: active.id, revision: active.revision }} onPublished={setNotice} onOpenSource={onOpenSource} />
              <SplitActionButton
                variant="outline"
                size="sm"
                label="下载 PDF"
                exportFormat="pdf"
                doneLabel="已发起保存"
                icon={<Download size={13} />}
                menuAriaLabel="选择报告导出格式"
                onPrimaryClick={() => {
                  const a = document.createElement("a")
                  if (remote) return void download(reportExportUrl(notebookId, active.id, active.revision, "pdf"))
                  a.href = reportExportUrl(notebookId, active.id, active.revision, "pdf")
                  a.download = ""
                  document.body.appendChild(a)
                  a.click()
                  a.remove()
                }}
                menuItems={[
                  {
                    id: "export-pdf",
                    exportFormat: "pdf",
                    label: "下载出版级 PDF",
                    icon: <Download size={13} />,
                    onSelect: () => {
                      const a = document.createElement("a")
                      if (remote) return void download(reportExportUrl(notebookId, active.id, active.revision, "pdf"))
                      a.href = reportExportUrl(notebookId, active.id, active.revision, "pdf")
                      a.download = ""
                      document.body.appendChild(a)
                      a.click()
                      a.remove()
                    },
                  },
                  {
                    id: "export-md",
                    exportFormat: "md",
                    label: "下载 Markdown 源码",
                    icon: <Download size={13} />,
                    onSelect: () => {
                      const a = document.createElement("a")
                      if (remote) return void download(reportExportUrl(notebookId, active.id, active.revision, "md"))
                      a.href = reportExportUrl(notebookId, active.id, active.revision, "md")
                      a.download = ""
                      document.body.appendChild(a)
                      a.click()
                      a.remove()
                    },
                  },
                ]}
              />
              <ReaderDelete key={active.id} title={active.title} remove={() => void handleDelete(active.id)}>{request=>(
<button type="button" aria-label="删除报告" className="sn-forge-icon-btn is-danger"
                onClick={request}>
                <Trash2 size={14} />
              </button>
)}</ReaderDelete>
            </div>
          </div></ReaderSlot>
          <article
            className="sn-forge-paper-sheet"
            ref={attachReport}
            data-testid="report-content-sheet"
            style={contentZoomStyle}
          >
            <RichMarkdownDocument content={active.content_markdown} onOpenSourceLink={onOpenSource} />
          </article>
          {onAskTutor && <ReaderSelectionToolbar containerRef={reportRef} notebookId={notebookId} sourceTitle={active.title} onAskTutor={onAskTutor} onForgeDataChanged={onForgeDataChanged}/>}
          <ReaderSlot group="edit"><div className="sn-forge-refine-bar">
            <ForgeModelPicker compact disabled={refining} onChange={handleModelChange} />
            <div className="sn-forge-refine-input-row">
              <AutoGrowTextarea
                className="sn-forge-input"
                minRows={1}
                maxRows={4}
                submitOnEnter
                onSubmit={() => {
                  if (!refining && modelAvailable && refineText.trim()) {
                    void handleRefine()
                  }
                }}
                placeholder="输入微调指令（例如：补充一节高频公式速查表）…"
                value={refineText}
                onChange={(e) => setRefineText(e.target.value)}
              />
              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={refining || !modelAvailable || !refineText.trim()}
                onClick={() => void handleRefine()}
              >
                {refining ? <RefreshCw size={13} /> : <Send size={13} />}
                <span>{refining ? "修订中…" : "微调报告"}</span>
              </Button>
            </div>
          </div></ReaderSlot>
        </div>
      )}
    </div>
  )
}
