import { CustomOptions } from "./CustomOptions"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { LayoutTemplate, Settings2 } from "lucide-react"
import {ReaderSlot} from "../ReaderBar"
import {ActionPanel} from "../TouchOptions"
import {useTouchWorkspace} from "../ReaderBar"
import { useTabWork } from "../tabs/tabProtection"
import { SelectDropdown, SettingSwitch } from "../components"
import { checkExamReferences } from "./forgeApi"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react"
import { usePreviewDraft } from "./usePreviewDraft"
import {
  ClipboardList, SlidersHorizontal,
  Download,
  Ellipsis,
  FileText,
  Layers,
  Plus,
  Printer,
  RefreshCw,
  Send,
  Share2,
  Sparkles,
  Trash2,
} from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import type { ForgeDifficulty } from "../settings/learningPersonalizationApi"
import { ForgeHandoffBanner, type ForgeLaunchIntent } from "./forgeLaunchIntent"
import { ForgeBatchModal } from "./ForgeBatchModal"
import { ForgeModelPicker, type ForgeModelPickerMeta } from "./ForgeModelPicker"
import { DraftCardSkeleton, HoldConfirmButton, NotchSlider, SplitActionButton } from "../motion"
import { ReaderSelectionToolbar } from "./ReaderSelectionToolbar"
import { PublishForgeSourceButton } from "./PublishForgeSourceButton"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { useForgeSelection } from "./ForgeSelection"
import type { QuizBudgetTier } from "./forgeApi"
import { NumberStepper } from "./NumberStepper"
import { ExamPaperWebSheet } from "./ExamPaperWebSheet"
import { ExamQuestionSelector } from "./ExamQuestionSelector"
import {
  buildCriticSelectionPayload,
  isCriticReady,
  useCriticCatalog,
  PropositionQualityPanel,
  type CriticModelOverride,
} from "./PropositionQualityPanel"
import { useForgeContentZoom } from "./useForgeContentZoom"
import {
  createExamPaper,
  deleteExamPaper,
  fetchExamPaperPdfBlob,
  FORGE_CREATIVITY_OPTIONS,
  FORGE_DIFFICULTY_OPTIONS,
  forgeDifficultyLabel,
  listExamPapers,
  previewExamBlueprint,
  refineExamPaper,
  isActiveForgeJob,
  type ForgeJob,
  type ExamQuestionSelection,
  type ExamAnswerMode,
  type ExamPdfExportMode,
  type ExamQuestionType,
  type ExamSectionSpec,
  type ExamSmartWhitespace,
  type ExamStyle,
  type ExamStructureMode,
  type ForgeAsset,
  type ForgeCreativityLevel,
  type ForgeJobKind,
  type ForgeModelSelection,
  type PropositionBlueprint,
  type QualityMode,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const LazyTypstPdfPreview = lazy(() =>
  import("./TypstPdfPreview").then((m) => ({ default: m.TypstPdfPreview })),
)

const examPapersMemoryCache = new Map<string, ForgeAsset[]>()

const WHITESPACE_OPTIONS = [
  { value: "off", label: "关闭（紧凑）", shortLabel: "紧凑", hint: "紧凑排布，尽量减少空行，适合电子屏幕速览。" },
  { value: "standard", label: "标准留白", shortLabel: "标准", hint: "每页约 2–3 道大题，按分值和子问数量留出书写区。" },
  { value: "roomy", label: "充裕留白", shortLabel: "充裕", hint: "每页约 1–2 道大题，适合书写较长的解题过程。" },
] as const

const QUESTION_TYPE_PRESETS: readonly { type: ExamQuestionType; defaultLabel: string }[] = [
  { type: "single_choice", defaultLabel: "单项选择题" },
  { type: "multiple_choice", defaultLabel: "多项选择题" },
  { type: "fill_blank", defaultLabel: "填空题" },
  { type: "calculation", defaultLabel: "计算题" },
  { type: "short_answer", defaultLabel: "简答题" },
  { type: "custom", defaultLabel: "综合拓展题（可改：翻译/作文/论述）" },
]

const INITIAL_SECTIONS: ExamSectionSpec[] = [
  { type: "single_choice", label: "单项选择题", count: 5, points_each: 4 },
  { type: "multiple_choice", label: "多项选择题", count: 3, points_each: 6 },
  { type: "fill_blank", label: "填空题", count: 4, points_each: 4 },
  { type: "calculation", label: "计算题", count: 2, points_each: 13 },
  { type: "short_answer", label: "简答题", count: 2, points_each: 10 },
]

export interface ExamPaperViewProps {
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
  onOpenSource?: (sourceId: string) => void
  onAskTutor?: (prompt: string, selection?: ExamQuestionSelection) => void
  forgeJobs?: readonly ForgeJob[]
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onBackToPath?: () => void
}

export function ExamPaperView({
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
  onOpenSource,
  onAskTutor,
  onStartForgeJob,
  forgeJobs,
  launchIntent = null,
  onClearLaunchIntent,
  onBackToPath,
}: ExamPaperViewProps) {
  const touchActions=useTouchWorkspace()
  const [moreActions,setMoreActions]=useState(false)
  const initialCached = examPapersMemoryCache.get(notebookId)
  const [papers, setPapers] = useState<ForgeAsset[]>(() => initialCached ?? [])
  const [loading, setLoading] = useState(() => !initialCached)
  const [activePaperId, setActivePaperId] = useState<string | null>(
    () => (focusAssetId && initialCached?.some((p) => p.id === focusAssetId) ? focusAssetId : initialCached?.[0]?.id ?? null),
  )
  const [creatingMode, setCreatingMode] = useState(() =>
    focusMode === "create" ? true : initialCached ? initialCached.length === 0 : false,
  )
  const [busy, setBusy] = useState(false)
  const [submittingRefine, setRefining] = useState(false)
  const [downloadingPdf, setDownloadingPdf] = useState(false)
  const [viewMode, setViewMode] = useState<"sheet" | "pdf">("sheet")
  const { contentZoomStyle } = useForgeContentZoom(undefined, {
    enabled: viewMode !== "pdf" || creatingMode || !activePaperId,
    continuousWheel: viewMode === "sheet" && !creatingMode && Boolean(activePaperId),
  })
  const [pdfExportMode, setPdfExportMode] = useState<ExamPdfExportMode>("auto")
  const [previewWhitespace, setPreviewWhitespace] = useState<Record<string, ExamSmartWhitespace>>({})
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [dismissedL3PaperId, setDismissedL3PaperId] = useState<string | null>(null)
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [batchModalOpen, setBatchModalOpen] = useState(false)
  const [budgetTier, setBudgetTier] = useState<QuizBudgetTier>("standard")
  const [modelMeta, setModelMeta] = useState<ForgeModelPickerMeta>({ available: false, label: "" })
  const { available: modelAvailable, label: modelLabel } = modelMeta
  const handleModelChange = useCallback((sel: ForgeModelSelection, meta: ForgeModelPickerMeta) => {
    setModelSelection(sel)
    setModelMeta(meta)
  }, [])

  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const selectedReadySources = sources.filter((source) => selectedSourceIds.includes(source.id))

  // Builder form state
  const [title, setTitle] = useState("")
  const [examStyle, setExamStyle] = useState<ExamStyle>("training")
  const [answerMode, setAnswerMode] = useState<ExamAnswerMode>("blank_plus_key")
  const [smartWhitespace, setSmartWhitespace] = useState<ExamSmartWhitespace>("standard")
  const [examCheck, setExamCheck] = useState<{ key: string; ids?: string[]; failed?: boolean }>()
  const referenceKey = JSON.stringify([notebookId, sources.map(s => [s.id, s.version])])
  const check = examCheck?.key === referenceKey ? examCheck : undefined
  const references = sources.filter(s => selectedSourceIds.includes(s.id) && check?.ids?.includes(s.id))
  const [structureMode, setStructureMode] = useState<ExamStructureMode>("mimic_past_exam")
  const [difficulty, setDifficulty] = useState<ForgeDifficulty>(defaultDifficulty)
  const [creativityLevel, setCreativityLevel] = useState<ForgeCreativityLevel>(2)
  const [paperCount, setPaperCount] = useState(1)
  const [durationMinutes, setDurationMinutes] = useState(120)
  const [sections, setSections] = useState<ExamSectionSpec[]>(INITIAL_SECTIONS)
  const [extraPrompt, setExtraPrompt] = useState("")
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [focusWeakPoints, setFocusWeakPoints] = useState(false)
  const [qualityMode, setQualityMode] = useState<QualityMode>("standard")
  const [confirmBlueprintFirst, setConfirmBlueprintFirst] = useState(false)
  const criticCatalog = useCriticCatalog(qualityMode)
  const [criticOverride, setCriticOverride] = useState<CriticModelOverride>({})
  const modelsReady = (modelAvailable && isCriticReady(qualityMode, criticCatalog, criticOverride))
  const [blueprintDraft, setBlueprintDraft, beginPreview] = usePreviewDraft<PropositionBlueprint>()
  const [loadingBlueprint, setLoadingBlueprint] = useState(false)
  useTabWork(loadingBlueprint || !!blueprintDraft)

  // Refine bar state
  const [refineText, setRefineText] = useState("")
  const [refineStyle, setRefineStyle] = useState<ExamStyle>("training")
  const [refineAnswerMode, setRefineAnswerMode] = useState<ExamAnswerMode>("blank_plus_key")

  const paperRef=useRef<HTMLDivElement>(null)
  const lastConsumedIntentNonce = useRef<number>(0)
  useEffect(() => {
    if (!launchIntent || launchIntent.target !== "exam-paper") return
    if (focusAssetId || focusMode === "view") return
    if (lastConsumedIntentNonce.current === launchIntent.nonce) return
    lastConsumedIntentNonce.current = launchIntent.nonce
    setTitle(`${launchIntent.topic} · 专题训练卷`)
    setExtraPrompt(launchIntent.extraPrompt)
    setFocusWeakPoints(Boolean(launchIntent.focusWeakPoints))
    setCreatingMode(true)
  }, [launchIntent, focusAssetId, focusMode])

  useEffect(() => {
    setDifficulty(defaultDifficulty)
  }, [defaultDifficulty, notebookId])

  const loadPapersSeqRef = useRef(0)
  const lastRefreshNonceRef = useRef(refreshNonce)
  const activeNotebookIdRef = useRef(notebookId)
  activeNotebookIdRef.current = notebookId

  const loadPapers = useCallback(async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
    const seq = ++loadPapersSeqRef.current
    const targetNb = notebookId
    const cached = examPapersMemoryCache.get(targetNb)
    if (!opts?.silent) {
      if (cached) {
        setPapers(cached)
        setLoading(false)
      } else {
        setPapers([])
        setLoading(true)
      }
    }
    setError(null)
    try {
      const list = await listExamPapers(targetNb)
      examPapersMemoryCache.set(targetNb, list)
      if (seq !== loadPapersSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setPapers(list)
      if (list.length > 0) {
        const targetId = opts?.preferId
        if (opts?.forceCreate) {
          setActivePaperId((prev) =>
            prev && list.some((p) => p.id === prev) ? prev : list[0].id,
          )
          setCreatingMode(true)
        } else if (targetId && list.some((p) => p.id === targetId)) {
          setActivePaperId(targetId)
          setCreatingMode(false)
        } else {
          setActivePaperId((prev) =>
            prev && list.some((p) => p.id === prev) ? prev : list[0].id,
          )
          if (!opts?.silent && focusMode !== "create") setCreatingMode(false)
        }
      } else {
        setActivePaperId(null)
        setCreatingMode(true)
      }
    } catch (err) {
      if (seq !== loadPapersSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setError(err instanceof Error ? err.message : "加载试卷失败")
    } finally {
      if (seq === loadPapersSeqRef.current && activeNotebookIdRef.current === targetNb) {
        setLoading(false)
      }
    }
  }, [notebookId, focusMode])

  useEffect(() => {
    void loadPapers({ preferId: focusAssetId, forceCreate: focusMode === "create" })
    return () => {
      loadPapersSeqRef.current += 1
    }
  }, [loadPapers])

  useEffect(() => {
    if (refreshNonce > 0 && refreshNonce !== lastRefreshNonceRef.current) {
      lastRefreshNonceRef.current = refreshNonce
      void loadPapers({ silent: true, preferId: focusMode === "view" ? focusAssetId : null })
    }
  }, [refreshNonce, focusAssetId, focusMode, loadPapers])

  useEffect(() => {
    if (!focusNonce) return
    if (focusMode === "create") {
      setCreatingMode(true)
    } else if (focusMode === "view" && focusAssetId) {
      setActivePaperId(focusAssetId)
      setCreatingMode(false)
    }
  }, [focusMode, focusNonce, focusAssetId])

  const activePaper = useMemo(
    () => papers.find((p) => p.id === (focusAssetId ?? activePaperId)) ?? null,
    [papers, activePaperId, focusAssetId],
  )
  const verificationSummary = activePaper?.meta.verification_summary as { l3_status?: string } | undefined
  useEffect(() => {
    if (focusAssetId && activePaper) onTargetTitle?.(activePaper.title)
  }, [focusAssetId, activePaper, onTargetTitle])
  const refineJob = forgeJobs?.find((job) => job.target_asset_id === activePaper?.id && isActiveForgeJob(job))
  const refining = submittingRefine || Boolean(refineJob)

  const savedWhitespace = activePaper?.config.smart_whitespace
  const activeWhitespace = (activePaper && previewWhitespace[activePaper.id])
    || (savedWhitespace === "off" || savedWhitespace === "roomy" ? savedWhitespace : "standard")
  const canUseWhitespace = pdfExportMode === "student"
    || (pdfExportMode === "auto" && activePaper?.config.answer_mode !== "teacher_annotated")

  useEffect(() => {
    if (activePaper) {
      const cfg = activePaper.config as {
        exam_style?: ExamStyle
        answer_mode?: ExamAnswerMode
      }
      setRefineStyle(cfg.exam_style ?? "training")
      setRefineAnswerMode(cfg.answer_mode ?? "blank_plus_key")
    }
  }, [activePaper])

  const customTotalScore = useMemo(
    () => sections.reduce((sum, s) => sum + s.count * s.points_each, 0),
    [sections],
  )

  const buildExamPayload = (confirmedBlueprint?: PropositionBlueprint | null) => ({
    title: title.trim() || undefined,
    source_ids: selectedSourceIds,
    budget_tier: budgetTier,
    difficulty,
    creativity_level: creativityLevel,
    paper_count: paperCount,
    exam_style: examStyle,
    answer_mode: answerMode,
    smart_whitespace: smartWhitespace,
    structure_mode: structureMode,
    sections: structureMode === "custom" ? sections : undefined,
    duration_minutes: durationMinutes,
    extra_prompt: extraPrompt.trim(),
    allow_free_generation: allowFreeGen,
    focus_weak_points: focusWeakPoints,
    quality_mode: qualityMode,
    blueprint: confirmedBlueprint ?? undefined,
    ...(qualityMode === "deep" ? buildCriticSelectionPayload(criticOverride, criticCatalog, modelSelection) : {}),
    ...modelSelection,
  })

  const needsBlueprint = confirmBlueprintFirst && qualityMode !== "fast" && !blueprintDraft
  const selection = useForgeSelection({
    kind: "exam_paper", notebookId, modelMeta, modelSelection, modelsReady, creatingMode,
    selectedReadySources, selectedSourceIds, extraPrompt, rankingHint: title.trim(),
    busy, setError, setNotice, budgetTier, setBudgetTier, allowFreeGen,
    followSource: structureMode === "mimic_past_exam" && creativityLevel === 1,
    payload: buildExamPayload(blueprintDraft), qualityMode, needsBlueprint, loadingBlueprint,
  })
  const canPlan = !selection.separate || !!selection.draftSelector
  const draftScope = JSON.stringify([notebookId, referenceKey, confirmBlueprintFirst, buildExamPayload()])
  useEffect(() => { setBlueprintDraft(null) }, [draftScope, setBlueprintDraft])
  const submitting = useRef(false)
  const handlePreviewBlueprint = async () => {
    if (!modelsReady || !canPlan) return
    const applyPreview = beginPreview()
    setLoadingBlueprint(true)
    setError(null)
    setNotice(null)
    try {
      const bp = await previewExamBlueprint(notebookId, {
        ...buildExamPayload(null), outline_selector: selection.draftSelector,
      })
      if (!applyPreview(bp)) {
        setNotice("你已修改或取消草稿，本次生成结果未应用。")
        return
      }
      setNotice("命题蓝图草案已生成，可调整逐题考点与难度后点击「确认蓝图并开始出卷」。")
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成命题蓝图失败")
    } finally {
      setLoadingBlueprint(false)
    }
  }

  const handleGenerate = async (confirmedBlueprint?: PropositionBlueprint | null) => {
    if (!modelsReady || submitting.current || !selection.canSubmit || needsBlueprint) return
    submitting.current = true
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const payload = selection.separate ? await selection.authorize() : buildExamPayload(confirmedBlueprint)
      if (!payload) return
      if (onStartForgeJob) {
        const displayTitle =
          title.trim() ||
          `${notebookTitle} · ${examStyle === "standard" ? "全真模拟卷" : "模拟训练卷"}${paperCount > 1 ? ` × ${paperCount} 套` : ""}`
        await onStartForgeJob("exam_paper", displayTitle, payload as unknown as Record<string, unknown>)
        setTitle("")
        setBlueprintDraft(null)
        onClearLaunchIntent?.()
        setNotice(
          paperCount > 1
            ? `已提交批量制卷任务（共 ${paperCount} 套平行卷），每完成 1 套即刻出现在右侧「已生成内容」中。`
            : "已提交至后台制作，可在右侧 Forge 进度栏查看实时状态，完成后自动弹窗提醒。",
        )
      } else {
        const created = await createExamPaper(notebookId, payload)
        setPapers((prev) => [created, ...prev])
        setActivePaperId(created.id)
        setBlueprintDraft(null)
        onClearLaunchIntent?.()
        setCreatingMode(false)
        setTitle("")
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成试卷失败")
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }

  const handleRefine = async () => {
    if (!activePaper || refining || !modelAvailable || !refineText.trim()) return
    setRefining(true)
    setError(null)
    try {
      const payload = {
        instruction: refineText.trim(),
        exam_style: refineStyle,
        answer_mode: refineAnswerMode,
        ...modelSelection,
      }
      if (onStartForgeJob) {
        await onStartForgeJob("exam_refine", "", { ...payload, asset_id: activePaper.id, base_revision: activePaper.revision })
        setRefineText((draft) => (draft === refineText ? "" : draft))
        return
      }
      const updated = await refineExamPaper(notebookId, activePaper.id, payload)
      setPapers((prev) => {
        const next = prev.map((p) => (p.id === updated.id ? updated : p))
        examPapersMemoryCache.set(notebookId, next)
        return next
      })
      setRefineText((draft) => (draft === refineText ? "" : draft))
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "微调试卷失败")
    } finally {
      setRefining(false)
    }
  }

  const handleDownloadPdf = async (overrideMode?: ExamPdfExportMode) => {
    if (!activePaper) return
    setDownloadingPdf(true)
    setError(null)
    try {
      const modeToExport = overrideMode ?? pdfExportMode
      const { blob, filename, fallback } = await fetchExamPaperPdfBlob(
        notebookId, activePaper.id, modeToExport, undefined, activeWhitespace,
      )
      const url = URL.createObjectURL(blob)
      const a = document.createElement("a")
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      if (fallback === "no-svg") {
        setNotice(`已发起保存 PDF 「${filename}」（部分插图语法异常已自动跳过）。`)
      } else if (fallback === "plain-math") {
        setNotice(`已发起保存 PDF 「${filename}」（部分复杂公式已自动降级为纯文本排版）。`)
      } else {
        setNotice(`已发起保存出版级 PDF 「${filename}」。`)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "PDF 导出失败")
    } finally {
      setDownloadingPdf(false)
    }
  }

  const handleSharePaper = () => {
    setNotice("云端分享链接将在 V2-4a 多端同步阶段开放；当前可点击「下载 PDF」直接发送高清试卷给同学。")
  }

  const handleDelete = async (assetId: string) => {
    try {
      await deleteExamPaper(notebookId, assetId)
      setPapers((prev) => {
        const next = prev.filter((p) => p.id !== assetId)
        examPapersMemoryCache.set(notebookId, next)
        if (activePaperId === assetId) {
          setActivePaperId(next[0]?.id ?? null)
          if (next.length === 0) setCreatingMode(true)
        }
        return next
      })
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除试卷失败")
    }
  }

  const updateSection = (idx: number, patch: Partial<ExamSectionSpec>) => {
    setSections((prev) => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }

  const addSection = (type: ExamQuestionType) => {
    const preset = QUESTION_TYPE_PRESETS.find((p) => p.type === type)
    setSections((prev) => [
      ...prev,
      {
        type,
        label: type === "custom" ? "论述 / 翻译题" : (preset?.defaultLabel ?? "综合题"),
        count: 2,
        points_each: 10,
      },
    ])
  }

  const removeSection = (idx: number) => {
    setSections((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== idx) : prev))
  }

  const publishPaper = activePaper && (
    <PublishForgeSourceButton key={`${activePaper.id}:${activePaper.revision}`}
      notebookId={notebookId}
      label="加入来源"
      selection={{
        kind: "exam_paper", asset_id: activePaper.id, revision: activePaper.revision,
        exam_mode: "student",
      }}
      onPublished={setNotice}
      onOpenSource={onOpenSource}
    />
  )

  return (
    <div className="sn-forge-view" data-testid="forge-exam-view">
      {/* Top Bar */}
      <ReaderSlot group="manage"><header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-exam">
            <ClipboardList size={16} />
          </span>
          <div>
            <h2 className="sn-forge-header-title" title={notebookTitle}>模拟试卷</h2>
          </div>
        </div>
        <div className="sn-forge-header-actions">
          {!focusAssetId && papers.length > 0 && (
            <div className="sn-forge-asset-pills">
              {papers.slice(0, 5).map((paper) => (
                <button
                  key={paper.id}
                  type="button"
                  className={`sn-forge-pill${!creatingMode && activePaperId === paper.id ? " is-active" : ""}`}
                  onClick={() => {
                    if (onOpenItemInTab) {
                      onOpenItemInTab(paper.id, paper.title)
                      return
                    }
                    setActivePaperId(paper.id)
                    setCreatingMode(false)
                  }}
                >
                  <span>{paper.title}</span>
                  <span className="sn-mono sn-forge-pill-rev">v{paper.revision}</span>
                </button>
              ))}
            </div>
          )}
          <ReaderSlot group="new"><Button data-new-only={!activePaper || undefined}
            type="button"
            size="sm"
            variant={creatingMode ? "secondary" : "default"}
            onClick={() => focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v)}
            data-testid="exam-new-toggle-btn"
          >
            <Plus size={13} />
            <span>{creatingMode && activePaper ? "返回当前试卷" : "新建试卷"}</span>
          </Button></ReaderSlot>
        </div>
      </header></ReaderSlot>

      <ForgeNoticeStack>
        {!creatingMode &&
          verificationSummary?.l3_status === "incomplete" &&
          dismissedL3PaperId !== (activePaper?.id ?? "__none__") && (
            <ForgeNoticeBanner
              tone="info"
              autoDismissMs={0}
              message="深度审题未完成。请核对参考答案后再使用。"
              onDismiss={() => setDismissedL3PaperId(activePaper?.id ?? "__none__")}
            />
          )}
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
        <div className="sn-forge-body">
          <DraftCardSkeleton rows={3} label="正在加载本课试卷…" />
        </div>
      ) : focusAssetId && !activePaper ? (
        <div className="sn-forge-empty" role="status">此成果已移除或暂不可用。</div>
      ) : creatingMode || !activePaper ? (
        /* Exam Builder Form */
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card sn-exam-plan" style={contentZoomStyle}>
            <CreationPlan kind="exam" parameters={{
              题型结构: structureMode === "custom" ? "自定义" : "参照真题",
              难度: forgeDifficultyLabel(difficulty), 时长: durationMinutes + " 分钟",
              版式: examStyle === "training" ? "模拟训练" : "全真标准卷",
              答案: answerMode === "teacher_annotated" ? "教师解析版" : "卷后附答案", 套数: paperCount + " 套",
            }} title={title || notebookTitle} summary={durationMinutes + " 分钟 · " + paperCount + " 套"}>
              <p>{examStyle === "training" ? "模拟训练" : "全真试卷"} · {answerMode === "teacher_annotated" ? "教师解析版" : "空白卷与答案"}</p>
              {structureMode === "custom" ? <>
                <ol>{sections.map((s,i) => <li key={i}>{s.label}　{s.count} × {s.points_each} 分</li>)}</ol>
                <strong>合计 {customTotalScore} 分</strong>
              </> : <>
                <p className="sn-plan-pending">题型与分值待识别</p>
                <small>{references.length ? "已找到参考线索，生成时提取结构。" : "按所选真题规划，未发现线索时采用默认结构。"}</small>
              </>}
              {paperCount > 1 && <p>跨套防重 · {paperCount} 套平行卷</p>}
            </CreationPlan>
            <ForgeModelPicker disabled={busy} onChange={handleModelChange} />
            <ForgeSourcePicker compact
                notebookId={notebookId}
                label="命题依据来源"
                sources={sources}
                selectedSourceIds={selectedSourceIds}
                onChange={setSelectedSourceIds}
              />
            {selection.budget}

            <ForgeHandoffBanner
              intent={launchIntent}
              target="exam-paper"
              description="已预填专题标题、命题提示并勾选强化薄弱点"
              onBackToPath={onBackToPath}
              onClear={() => {
                setTitle("")
                setExtraPrompt("")
                setFocusWeakPoints(false)
                onClearLaunchIntent?.()
              }}
            />
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>试卷结构</h3>
              <div className="sn-forge-field">

                <div className="sn-forge-seg sn-plan-choice">
                  <button
                    type="button"
                    className={structureMode === "mimic_past_exam" ? "is-active" : ""}
                    onClick={() => setStructureMode("mimic_past_exam")}
                  >
                    <FileText size={20}/><span><span>参考已有试卷</span><small aria-hidden="true">沿用真题题型与分值</small></span>
                  </button>
                  <button
                    type="button"
                    className={structureMode === "custom" ? "is-active" : ""}
                    onClick={() => setStructureMode("custom")}
                  >
                    <SlidersHorizontal size={20}/><span><span>自定义题型与分值</span><small aria-hidden="true">逐项设定题量和分数</small></span>
                  </button>
                </div>
              </div>

              {structureMode === "custom" && (
                <div className="sn-forge-sections-box">
                  <div className="sn-forge-sections-head">
                    <strong>
                      自定义大题结构（当前合计{" "}
                      <span className="sn-mono">{customTotalScore}</span> 分）
                    </strong>
                    <div className="sn-forge-sections-add">
                      <button
                        type="button"
                        className="sn-forge-link-btn"
                        onClick={() => setSections([...INITIAL_SECTIONS])}
                      >
                        恢复默认
                      </button>
                      {QUESTION_TYPE_PRESETS.map((p) => (
                        <button
                          key={p.type}
                          type="button"
                          className="sn-forge-mini-btn"
                          onClick={() => addSection(p.type)}
                        >
                          + {p.type === "custom" ? "其他自定义" : p.defaultLabel.replace("项", "")}
                        </button>
                      ))}
                    </div>
                  </div>
                  <div className="sn-forge-sections-list">
                    {sections.map((sec, idx) => (
                      <div key={`${sec.type}-${idx}`} className="sn-forge-section-row">
                        <SelectDropdown<ExamQuestionType>
                          ariaLabel="题型类别"
                          size="compact"
                          width="auto"
                          className="sn-forge-select-sm"
                          options={QUESTION_TYPE_PRESETS.map((p) => ({
                            value: p.type,
                            label: p.defaultLabel,
                          }))}
                          value={sec.type}
                          onChange={(t) => {
                            const found = QUESTION_TYPE_PRESETS.find((p) => p.type === t)
                            updateSection(idx, {
                              type: t,
                              label:
                                t === "custom"
                                  ? "翻译 / 作文 / 论述题"
                                  : (found?.defaultLabel ?? sec.label),
                            })
                          }}
                        />
                        <input
                          type="text"
                          className="sn-forge-input"
                          value={sec.label}
                          placeholder="大题名称（如：翻译题、论述题）"
                          onChange={(e) => updateSection(idx, { label: e.target.value })}
                        />
                        <div className="sn-forge-inline-num sn-forge-section-count">
                          <span>题数</span>
                          <NumberStepper
                            compact
                            value={sec.count}
                            onChange={(next) => updateSection(idx, { count: next })}
                            min={1}
                            max={50}
                            step={1}
                            ariaLabel={`${sec.label}题数`}
                          />
                        </div>
                        <div className="sn-forge-inline-num sn-forge-section-points">
                          <span>每题</span>
                          <NumberStepper
                            compact
                            value={sec.points_each}
                            onChange={(next) => updateSection(idx, { points_each: next })}
                            min={0.5}
                            max={100}
                            step={0.5}
                            unit="分"
                            ariaLabel={`${sec.label}每题分值`}
                          />
                        </div>
                        <button
                          type="button"
                          className="sn-forge-icon-btn sn-forge-section-del"
                          aria-label="删除此大题"
                          onClick={() => removeSection(idx)}
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {structureMode === "mimic_past_exam" && <div className="sn-plan-warning" role="status">
                <button className="sn-forge-link-btn" disabled={!selectedSourceIds.length || (!!check && !check.failed && !check.ids)}
                  onClick={async () => {
                    setExamCheck({key: referenceKey})
                    try { setExamCheck({key: referenceKey, ids: await checkExamReferences(notebookId)}) }
                    catch { setExamCheck({key: referenceKey, failed: true}) }
                  }}>本地检查真题线索</button>{" "}
                {check?.failed ? "检查失败，请重试。" : check?.ids && selectedSourceIds.length ?
                  references.length ? "可能含真题或考纲：" + references.map(s => s.filename).join("、") :
                    "未发现明确线索。可改选资料或自定义题型。" :
                !selectedSourceIds.length ? "未选参考真题，无法沿用原卷题型。可选已索引真题或自定义题型。" :
                  "已选 " + selectedSourceIds.length + " 份可检索资料。生成时检查真题与分值，未识别时按默认结构出卷。"}
              </div>}
            </section>
            <section className="sn-core-option secondary">
            <h3><Settings2 size={17} aria-hidden="true"/>难度与时长</h3>
              <div className="sn-forge-form-grid">
                <div className="sn-forge-field" style={{gridColumn:"1 / -1"}}>
                  <span>整体难度 · {forgeDifficultyLabel(difficulty)}</span>
                  <NotchSlider
                    showHint
                    mode="track"
                    ariaLabel="整体难度档位"
                    testId="exam-difficulty-select"
                    value={difficulty}
                    options={FORGE_DIFFICULTY_OPTIONS}
                    onChange={(next) => setDifficulty(next)}
                  />
                </div>
                <div className="sn-forge-field">
                  <span>建议考试时长</span>
                  <NumberStepper
                    value={durationMinutes}
                    onChange={setDurationMinutes}
                    min={15}
                    max={300}
                    step={15}
                    unit="分钟"
                    defaultValue={120}
                    ariaLabel="建议考试时长"
                  />
                </div>
            </div>
            </section>
            <CustomOptions error={error} preview={blueprintDraft} tags={[allowFreeGen && "自由命题",!!title && "标题",paperCount!==1 && "平行卷",examStyle!=="training" && "全真卷",answerMode!=="blank_plus_key" && "教师版",smartWhitespace!=="standard" && "留白",qualityMode!=="standard" && "命题质量",confirmBlueprintFirst && "先看蓝图",!!extraPrompt && "补充要求",creativityLevel!==2 && "发散度",focusWeakPoints && "薄弱点"]}>
              <label className="sn-forge-switch-row" data-testid="exam-free-gen-toggle">
                <span className="sn-forge-switch-copy">
                  <strong>自由命题（不限课程资料）</strong>
                  <small>无需课程资料，按主题与补充要求直接出卷</small>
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
                <label className="sn-forge-field" style={{gridColumn:"1 / -1"}}>
                  <span>试卷标题（可选）</span>
                  <AutoGrowTextarea
                    className="sn-forge-input"
                    minRows={1}
                    maxRows={2}
                    allowNewlines={false}
                    placeholder={`${notebookTitle} · 期末全真模拟卷`}
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                  />
                </label>
                <div className="sn-forge-field">
                  <span>生成套数（1–10 套平行卷）</span>
                  <NumberStepper
                    value={paperCount}
                    onChange={setPaperCount}
                    min={1}
                    max={10}
                    step={1}
                    unit="套"
                    defaultValue={1}
                    ariaLabel="生成套数"
                    inputTestId="exam-paper-count-input"
                  />
                </div>
            <div className="sn-forge-form-group">
              <div className="sn-forge-group-head">
                <h3 className="sn-forge-group-title">卷面与答案</h3>
                <p className="sn-forge-group-desc">平行卷跨套去重</p>
              </div>
              <div className="sn-forge-form-grid">
                <div className="sn-forge-field">
                  <span>试卷外观风格</span>
                  <div className="sn-forge-seg">
                    <button
                      type="button"
                      className={examStyle === "training" ? "is-active" : ""}
                      onClick={() => setExamStyle("training")}
                    >
                      模拟训练卷
                    </button>
                    <button
                      type="button"
                      className={examStyle === "standard" ? "is-active" : ""}
                      onClick={() => setExamStyle("standard")}
                    >
                      全真标准卷
                    </button>
                  </div>
                </div>

                <div className="sn-forge-field">
                  <span>答题卷形式</span>
                  <div className="sn-forge-seg">
                    <button
                      type="button"
                      className={answerMode === "blank_plus_key" ? "is-active" : ""}
                      onClick={() => setAnswerMode("blank_plus_key")}
                    >
                      空白卷 + 文末答案
                    </button>
                    <button
                      type="button"
                      className={answerMode === "teacher_annotated" ? "is-active" : ""}
                      onClick={() => setAnswerMode("teacher_annotated")}
                    >
                      教师解析版
                    </button>
                  </div>
                </div>

                <div className="sn-forge-field">
                  <span>智能留白</span>
                  <NotchSlider
                    compact
                    mode="track"
                    ariaLabel="智能留白"
                    testId="exam-create-whitespace-select"
                    disabled={answerMode === "teacher_annotated"}
                    value={answerMode === "blank_plus_key" ? smartWhitespace : "off"}
                    options={WHITESPACE_OPTIONS}
                    onChange={(next) => setSmartWhitespace(next)}
                  />
                  <span className="sn-forge-field-hint">
                    {answerMode === "teacher_annotated"
                      ? "教师解析版使用紧凑排版，空白答题卷可另选留白。"
                      : WHITESPACE_OPTIONS.find((option) => option.value === smartWhitespace)?.hint}
                  </span>
                </div>
              </div>
            </div>

            <div className="sn-forge-form-group">
              <PropositionQualityPanel
                targetKind="exam_paper"
                qualityMode={qualityMode}
                onQualityModeChange={setQualityMode}
                confirmBlueprintFirst={confirmBlueprintFirst}
                onConfirmBlueprintFirstChange={setConfirmBlueprintFirst}
                criticCatalog={criticCatalog}
                criticOverride={criticOverride}
                onCriticOverrideChange={setCriticOverride}
                blueprintDraft={blueprintDraft}
                onBlueprintDraftChange={setBlueprintDraft}
                onRequestBlueprintPreview={() => void handlePreviewBlueprint()}
                onConfirmAndGenerate={() => void handleGenerate(blueprintDraft)}
                modelsReady={modelsReady && (needsBlueprint ? canPlan : selection.canSubmit)}
                loadingBlueprint={loadingBlueprint}
                disabled={busy}
                testIdPrefix="exam"
              />

              <label className="sn-forge-field">
                <span>补充命题要求（可选）</span>
                <textarea
                  rows={3}
                  className="sn-forge-textarea"
                  placeholder="例如：重点考察第 3–5 章的公式推导与典型应用，计算题包含一道多步综合题…"
                  value={extraPrompt}
                  onChange={(e) => setExtraPrompt(e.target.value)}
                  data-testid="exam-extra-prompt"
                />
              </label>
            </div>

            <div className="sn-forge-field" style={{ gridColumn: "1 / -1" }}>
              <span>思维发散度</span>
              <NotchSlider
                showHint
                mode="track"
                ariaLabel="思维发散度"
                testId="exam-creativity-select"
                value={creativityLevel}
                options={FORGE_CREATIVITY_OPTIONS.map((opt) => ({
                  value: opt.level,
                  label: opt.label,
                  shortLabel: opt.shortLabel,
                  hint: opt.hint,
                }))}
                onChange={(next) => setCreativityLevel(next)}
              />
            </div>
              <label className="sn-forge-switch-row" data-testid="exam-focus-weak-toggle">
                <span className="sn-forge-switch-copy">
                  <strong>优先强化本课薄弱考点与对话盲区</strong>
                  <small>自动提高置顶盲区与高频错题考点的出题覆盖权重</small>
                </span>
                <SettingSwitch
                  checked={focusWeakPoints}
                  onChange={(e) => setFocusWeakPoints(e.target.checked)}
                />
              </label>
            </CustomOptions>
            {selection.controls}
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={allowFreeGen} available={modelsReady}>{durationMinutes + " 分钟 · " + paperCount + " 套"}</PlanSummary>
              <div className="sn-forge-form-footer-actions">
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy || loadingBlueprint || !modelsReady || selection.separate}
                  onClick={() => setBatchModalOpen(true)}
                  data-allow-without-source="true"
                  data-testid="exam-batch-open-btn"
                >
                  <Layers size={14} />
                  <span>批量生成</span>
                </Button>
                <Button
                  type="button"
                  variant="default"
                  disabled={busy || loadingBlueprint || !modelsReady || !(needsBlueprint ? canPlan : selection.canSubmit)}
                  onClick={() => {
                    if (confirmBlueprintFirst && qualityMode !== "fast" && !blueprintDraft) {
                      void handlePreviewBlueprint()
                    } else {
                      void handleGenerate(blueprintDraft)
                    }
                  }}
                  data-testid="exam-generate-btn"
                >
                  <Sparkles size={14} />
                  <span>
                    {loadingBlueprint
                      ? "正在规划命题蓝图…"
                      : busy
                        ? "正在提交任务…"
                        : confirmBlueprintFirst && qualityMode !== "fast" && !blueprintDraft
                          ? "先规划命题蓝图"
                          : blueprintDraft
                            ? "确认蓝图并生成模拟试卷"
                            : "生成模拟试卷"}
                  </span>
                </Button>
              </div>
            </div>
          </div>
          <ForgeBatchModal
            open={batchModalOpen}
            onClose={() => setBatchModalOpen(false)}
            notebookId={notebookId}
            notebookTitle={notebookTitle}
            kind="exam_paper"
            sources={sources}
            initialSourceIds={selectedSourceIds}
            sharedConfig={{
              budget_tier: budgetTier,
              difficulty,
              creativity_level: creativityLevel,
              exam_style: examStyle,
              answer_mode: answerMode,
              smart_whitespace: answerMode === "blank_plus_key" ? smartWhitespace : "off",
              structure_mode: structureMode,
              sections: structureMode === "custom" ? sections : [],
              duration_minutes: durationMinutes,
              allow_free_generation: allowFreeGen,
              focus_weak_points: focusWeakPoints,
              quality_mode: qualityMode,
              ...(qualityMode === "deep"
                ? buildCriticSelectionPayload(criticOverride, criticCatalog, modelSelection)
                : {}),
              ...modelSelection,
            }}
            initialPrompt={extraPrompt}
            modelLabel={modelLabel}
            modelAvailable={modelsReady}
            summaryTags={[
              examStyle === "standard" ? "全真标准卷" : "模拟训练卷",
              structureMode === "mimic_past_exam" ? "仿照真题结构" : "自定义大题结构",
              `${durationMinutes} 分钟`,
              forgeDifficultyLabel(difficulty),
            ]}
            onCreated={(batch) => {
              setNotice(`已创建批量试卷队列「${batch.title}」（共 ${batch.total_items} 项），可在右侧 Forge 批量队列查看进度。`)
              onForgeDataChanged?.()
            }}
          />
        </div>
      ) : (
        /* Rendered Exam Paper + Multi-turn Refinement */
        <div ref={paperRef} className="sn-forge-body sn-forge-exam-reading">
          {onAskTutor && <ReaderSelectionToolbar key={activePaper.id+viewMode} containerRef={paperRef}
            notebookId={notebookId} sourceTitle={activePaper.title} onAskTutor={onAskTutor} onForgeDataChanged={onForgeDataChanged}/>}
          <ExamQuestionSelector key={`${notebookId}:${activePaper.id}:${activePaper.revision}`}
            notebookId={notebookId} assetId={activePaper.id} revision={activePaper.revision}
            view={viewMode} mode={pdfExportMode} smartWhitespace={activeWhitespace}
            onAskTutor={onAskTutor} onForgeDataChanged={onForgeDataChanged}>
            {(controls) => (
              <>
                <ReaderSlot group="read"><div className="sn-forge-paper-meta">
                  <div className="sn-forge-paper-badges">
                    <Badge variant="accent">
                      {activePaper.config.exam_style === "standard" ? "全真标准卷" : "模拟训练卷"}
                    </Badge>
                    <Badge variant="secondary">
                      {activePaper.config.answer_mode === "teacher_annotated"
                        ? "教师解析版"
                        : "空白卷 + 参考答案"}
                    </Badge>
                    <Badge variant="outline" className="sn-mono">
                      {forgeDifficultyLabel(activePaper.difficulty)} · v{activePaper.revision}
                    </Badge>
                    {typeof activePaper.meta.model === "string" && activePaper.meta.model && (
                      <Badge variant="outline">{activePaper.meta.model}</Badge>
                    )}
                  </div>
                  <div className="sn-forge-paper-ops">
                    <div
                      className="sn-forge-seg sn-mindmap-seg"
                      role="group"
                      aria-label="试卷浏览模式"
                      data-testid="exam-view-mode-toggle"
                    >
                <button
                  type="button"
                  className={viewMode === "sheet" ? "is-active" : ""}
                  data-testid="exam-view-sheet-btn"
                  onClick={() => setViewMode("sheet")}
                >
                  卷面阅读
                </button>
                <button
                  type="button"
                  className={viewMode === "pdf" ? "is-active" : ""}
                  data-testid="exam-view-pdf-btn"
                  onClick={() => setViewMode("pdf")}
                >
                  PDF 预览
                </button>
              </div>
              <SelectDropdown<ExamPdfExportMode>
                ariaLabel="试卷版本"
                triggerTestId="exam-pdf-mode-select"
                size="compact"
                width="auto"
                className="sn-exam-pdf-mode-select"
                options={[
                  {
                    value: "auto",
                    label:
                      activePaper.config.answer_mode === "teacher_annotated"
                        ? "完整解析版"
                        : "完整版",
                  },
                  { value: "student", label: "空白答题卷" },
                ]}
                value={pdfExportMode}
                onChange={(val) => setPdfExportMode(val)}
              />
              <SelectDropdown<ExamSmartWhitespace>
                ariaLabel="智能留白"
                triggerTestId="exam-preview-whitespace-select"
                size="compact"
                width="auto"
                className="sn-exam-pdf-mode-select"
                disabled={!canUseWhitespace}
                options={WHITESPACE_OPTIONS.map((option) => ({
                  value: option.value,
                  label: option.label,
                }))}
                value={canUseWhitespace ? activeWhitespace : "off"}
                onChange={(value) => {
                  setPreviewWhitespace((prev) => ({ ...prev, [activePaper.id]: value }))
                }}
              />
              <ReaderSlot group="manage"><SplitActionButton
                variant="default"
                size="sm"
                label="下载 PDF"
                busyLabel="编译中…"
                doneLabel="已发起保存"
                icon={<Download size={13} />}
                busy={downloadingPdf}
                primaryTestId="exam-download-pdf-btn"
                exportFormat="pdf"
                menuAriaLabel="更多试卷导出与打印选项"
                onPrimaryClick={() => handleDownloadPdf()}
                menuItems={[
                  {
                    id: "pdf-student",
                    label: "导出空白答题卷 PDF",
                    icon: <Download size={13} />,
                    onSelect: () => handleDownloadPdf("student"),
                  },
                  {
                    id: "pdf-teacher",
                    label: "导出完整教师解析卷 PDF",
                    icon: <Download size={13} />,
                    onSelect: () => handleDownloadPdf("teacher"),
                  },
                  {
                    id: "print",
                    label: "打印当前卷面",
                    icon: <Printer size={13} />,
                    onSelect: () => window.print(),
                  },
                ]}
              /></ReaderSlot>
              {viewMode === "sheet" && controls.button}
              <span className="sn-exam-publish-direct">{publishPaper}</span>
              {touchActions ? <>
                <button type="button" className="sn-btn" onClick={()=>setMoreActions(true)}>更多</button>
                {moreActions && <ActionPanel label="试卷操作" dismiss={()=>setMoreActions(false)}>
                  <div className="sn-exam-more-actions" onClick={e=>{if((e.target as Element).closest("button:not(.sn-exam-delete)"))setMoreActions(false)}}>
                  <span className="sn-exam-publish-menu">{publishPaper}</span>
                  <Button type="button" size="sm" variant="ghost" onClick={() => window.print()} data-testid="exam-print-pdf-btn">
                    <Printer size={13} /> 打印
                  </Button>
                  <Button type="button" size="sm" variant="ghost" onClick={handleSharePaper} data-testid="exam-share-btn">
                    <Share2 size={13} /> 分享
                  </Button>
                  <HoldConfirmButton
                    className="sn-exam-delete"
                    label="删除试卷"
                    holdingLabel="继续按住删除…"
                    doneLabel="已删除"
                    hintText="长按以永久删除这份试卷"
                    icon={<Trash2 size={13} />}
                    onConfirm={() => handleDelete(activePaper.id)}
                  />
                </div>
              </ActionPanel>}
              </> : <details className="sn-exam-more" onKeyDown={(event) => {
                if (event.key !== "Escape" || !event.currentTarget.open) return
                event.stopPropagation()
                event.currentTarget.open = false
                event.currentTarget.querySelector("summary")?.focus()
              }}>
                <summary><Ellipsis size={15} /> 更多</summary>
                <div className="sn-exam-more-actions">
                  <span className="sn-exam-publish-menu">{publishPaper}</span>
                  <Button type="button" size="sm" variant="ghost" onClick={() => window.print()} data-testid="exam-print-pdf-btn">
                    <Printer size={13} /> 打印
                  </Button>
                  <Button type="button" size="sm" variant="ghost" onClick={handleSharePaper} data-testid="exam-share-btn">
                    <Share2 size={13} /> 分享
                  </Button>
                  <HoldConfirmButton
                    className="sn-exam-delete"
                    label="删除试卷"
                    holdingLabel="继续按住删除…"
                    doneLabel="已删除"
                    hintText="长按以永久删除这份试卷"
                    icon={<Trash2 size={13} />}
                    onConfirm={() => handleDelete(activePaper.id)}
                  />
                </div>
              </details>}
                  </div>
                </div></ReaderSlot>

                {viewMode === "pdf" ? (
                  <Suspense fallback={
                    <div className="sn-typst-pdf-status" role="status">
                      <FileText size={14} /> 正在初始化 Typst PDF 预览组件…
                    </div>
                  }>
                    <LazyTypstPdfPreview
                      title={activePaper.title}
                      onOpenSource={onOpenSource}
                      notebookId={notebookId}
                      assetId={activePaper.id}
                      revision={activePaper.revision}
                      mode={pdfExportMode}
                      smartWhitespace={activeWhitespace}
                      controls={controls}
                    />
                  </Suspense>
                ) : (
                  <>
                    <ExamPaperWebSheet
                      key={pdfExportMode}
                      notebookId={notebookId}
                      paper={activePaper}
                      studentOnly={pdfExportMode === "student"}
                      smartWhitespace={canUseWhitespace ? activeWhitespace : "off"}
                      style={contentZoomStyle}
                      controls={controls}
                    />
                    {controls.panel && <div className="sn-exam-sheet-selection-bar">{controls.panel}</div>}
                  </>
                )}
              </>
            )}
          </ExamQuestionSelector>

          <ReaderSlot group="edit"><div className="sn-forge-refine-bar">
            {refineJob && <div role="status" className="sn-forge-form-caption">
              {refineJob.stage_label} 可在工作台的制作进度中查看。
            </div>}
            <ForgeModelPicker compact disabled={refining} onChange={handleModelChange} />
            <div className="sn-forge-refine-toggles">
              <SelectDropdown<ExamStyle>
                ariaLabel="切换试卷外观"
                size="compact"
                width="auto"
                options={[
                  { value: "training", label: "模拟训练卷" },
                  { value: "standard", label: "全真标准卷" },
                ]}
                value={refineStyle}
                onChange={(val) => setRefineStyle(val)}
              />
              <SelectDropdown<ExamAnswerMode>
                ariaLabel="切换答题卷形式"
                size="compact"
                width="auto"
                options={[
                  { value: "blank_plus_key", label: "空白卷 + 文末答案" },
                  { value: "teacher_annotated", label: "教师解析版" },
                ]}
                value={refineAnswerMode}
                onChange={(val) => setRefineAnswerMode(val)}
              />
            </div>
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
                placeholder="输入微调要求（例如：把第 2 道计算题换成更难的证明题，或改成教师解析版）…"
                value={refineText}
                onChange={(e) => setRefineText(e.target.value)}
                data-testid="exam-refine-input"
              />
              <Button
                type="button"
                variant="default"
                size="sm"
                disabled={refining || !modelAvailable || !refineText.trim()}
                onClick={() => void handleRefine()}
                data-testid="exam-refine-btn"
              >
                {refining ? <RefreshCw size={13} /> : <Send size={13} />}
                <span>{refining ? "微调中…" : "微调试卷"}</span>
              </Button>
            </div>
          </div></ReaderSlot>
        </div>
      )}
    </div>
  )
}
