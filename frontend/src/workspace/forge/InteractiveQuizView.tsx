import { CustomOptions } from "./CustomOptions"
import { LayoutTemplate, Settings2 } from "lucide-react"
import { HotPreview } from "../HotPreview"
import {ReaderSlot} from "../ReaderBar"
import { useTabWork } from "../tabs/tabProtection"
import { SelectDropdown, SettingSwitch } from "../components"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { usePreviewDraft } from "./usePreviewDraft"
import { FileCheck2, Layers, ListChecks, Plus, Sparkles } from "lucide-react"
import { Button } from "../../components/ui/button"
import { useForgeSelection } from "./ForgeSelection"
import { ForgeBatchModal } from "./ForgeBatchModal"
import { QuizReader, quizAccuracy } from "./QuizReader"
import type { ForgeTutorAttachment } from "./forgeApi"
import {
  BUILTIN_QUIZ_DEFAULTS, QUIZ_COUNT_LIMITS, QUIZ_QUESTION_TYPE_LABELS as QTYPE_LABELS,
  type ForgeDifficulty, type ForgeQuizDefaults, type QuizQuestionCounts,
} from "../settings/learningPersonalizationApi"
import {
  ForgeHandoffBanner,
  resolveIntentQuizCounts,
  type ForgeLaunchIntent,
} from "./forgeLaunchIntent"
import { ForgeModelPicker, type ForgeModelPickerMeta } from "./ForgeModelPicker"
import { NotchSlider } from "../motion"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { NumberStepper } from "./NumberStepper"
import {
  buildCriticSelectionPayload,
  isCriticReady,
  useCriticCatalog,
  PropositionQualityPanel,
  type CriticModelOverride,
} from "./PropositionQualityPanel"
import { useForgeContentZoom } from "./useForgeContentZoom"
import {
  answerQuizQuestion, revealQuizReference,
  collectQuizQuestion,
  createQuizSession,
  deleteQuizSession,
  FORGE_CREATIVITY_OPTIONS,
  FORGE_DIFFICULTY_OPTIONS,
  listQuizSessions,
  previewQuizBlueprint,
  submitMockQuiz,
  type ForgeCreativityLevel,
  type ForgeJobKind,
  type ForgeModelSelection,
  type PropositionBlueprint,
  type QualityMode,
  type QuizAutoStrategy,
  type QuizCountMode,
  type QuizCreatePayload,
  type QuizMode,
  type QuizQuestionType,
  type QuizSession,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const quizSessionsMemoryCache = new Map<string, QuizSession[]>()

const MODE_LABELS: Record<QuizMode, string> = {
  instant: "即时刷题",
  mock: "模拟小测",
  mistake_retry: "错题重刷",
}

export interface InteractiveQuizViewProps {
  notebookId: string
  notebookTitle: string
  defaultDifficulty?: ForgeDifficulty
  quizDefaults?: ForgeQuizDefaults
  initialExtraPrompt?: string
  refreshNonce?: number
  focusMode?: "create" | "view"
  focusSessionId?: string | null
  focusNonce?: number
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onOpenItemInTab?: (sessionId: string, title?: string) => void
  onForgeDataChanged?: () => void
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
  onOpenMistakes?: () => void
  onOpenSource?: (sourceId: string, page?: number) => void
  onAskTutor?: (prompt: string, selection?: ForgeTutorAttachment) => void
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onBackToPath?: () => void
}

export function InteractiveQuizView({
  notebookId,
  notebookTitle,
  defaultDifficulty = "default",
  quizDefaults = BUILTIN_QUIZ_DEFAULTS,
  initialExtraPrompt = "",
  refreshNonce = 0,
  focusMode = "view",
  focusSessionId = null,
  focusNonce = 0,
  onTargetTitle,
  onOpenCreate,
  onOpenItemInTab,
  onForgeDataChanged,
  onStartForgeJob,
  onOpenMistakes,
  onOpenSource,
  onAskTutor,
  launchIntent = null,
  onClearLaunchIntent,
  onBackToPath,
}: InteractiveQuizViewProps) {
  const { contentZoomStyle } = useForgeContentZoom()
  const cachedInit = quizSessionsMemoryCache.get(notebookId)
  const [sessions, setSessions] = useState<QuizSession[]>(() => cachedInit ?? [])
  const [activeId, setActiveId] = useState<string | null>(() => {
    if (focusSessionId && cachedInit?.some((s) => s.id === focusSessionId)) return focusSessionId
    return cachedInit?.[0]?.id ?? null
  })
  const [creatingMode, setCreatingMode] = useState(
    () => focusMode === "create" || Boolean(initialExtraPrompt.trim()),
  )
  const [loading, setLoading] = useState(() => !cachedInit)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [dismissedL3SessionId, setDismissedL3SessionId] = useState<string | null>(null)
  const [collectingKey, setCollectingKey] = useState<string | null>(null)
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelMeta, setModelMeta] = useState<ForgeModelPickerMeta>({ available: false, label: "" })
  const { available: modelAvailable, label: modelLabel } = modelMeta
  const [batchModalOpen, setBatchModalOpen] = useState(false)
  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: ForgeModelPickerMeta) => {
      setModelSelection(sel)
      setModelMeta(meta)
    },
    [],
  )

  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const selectedReadySources = sources.filter((source) => selectedSourceIds.includes(source.id))
  const pendingRemediationRef = useRef(focusMode === "create" || Boolean(initialExtraPrompt.trim()))
  const sessionLoadSequence = useRef(0)
  const lastRefreshNonceRef = useRef(refreshNonce)

  // Builder state
  const [mode, setMode] = useState<QuizMode>("instant")
  const [countMode, setCountMode] = useState<QuizCountMode>("fixed")
  const [autoStrategy, setAutoStrategy] = useState<QuizAutoStrategy>("follow_source")
  const [maxTotalCount, setMaxTotalCount] = useState(60)
  const [allowMockHints, setAllowMockHints] = useState(false)
  const [difficulty, setDifficulty] = useState<ForgeDifficulty>(defaultDifficulty)
  const [creativityLevel, setCreativityLevel] = useState<ForgeCreativityLevel>(3)
  const [instantDraft, setInstantDraft] = useState<QuizQuestionCounts | null>(null)
  const [mockDraft, setMockDraft] = useState<QuizQuestionCounts | null>(null)
  const defaultCounts = quizDefaults[mode === "mock" ? "mock" : "instant"]
  const counts = (mode === "mock" ? mockDraft : instantDraft) ?? defaultCounts
  const activeIntentCountSourceRef = useRef<Pick<ForgeLaunchIntent, "quizTotalCount" | "quizCounts"> | null>(null)
  const setCounts: React.Dispatch<React.SetStateAction<QuizQuestionCounts | null>> = (next) => {
    if (mode !== "mock") {
      activeIntentCountSourceRef.current = null
      setInstantDraft(next)
    } else {
      setMockDraft(next)
    }
  }
  const requestedTotal = Object.values(counts).reduce((sum, count) => sum + count, 0)
  const [extraPrompt, setExtraPrompt] = useState(initialExtraPrompt)
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [focusWeakPoints, setFocusWeakPoints] = useState(false)
  const isImportPaperPresetActive =
    mode === "instant" &&
    countMode === "auto" &&
    autoStrategy === "follow_source" &&
    creativityLevel === 1 &&
    !allowFreeGen
  const applyImportPaperPreset = () => {
    setMode("instant")
    setCountMode("auto")
    setAutoStrategy("follow_source")
    setCreativityLevel(1)
    setAllowFreeGen(false)
  }
  const [qualityMode, setQualityMode] = useState<QualityMode>("fast")
  const [confirmBlueprintFirst, setConfirmBlueprintFirst] = useState(false)
  const criticCatalog = useCriticCatalog(qualityMode)
  const [criticOverride, setCriticOverride] = useState<CriticModelOverride>({})
  const modelsReady = mode === "mistake_retry" || (modelAvailable && isCriticReady(qualityMode, criticCatalog, criticOverride))
  const [budgetTier, setBudgetTier] = useState<"standard" | "extended">("standard")
  const [blueprintDraft, setBlueprintDraft, beginPreview] = usePreviewDraft<PropositionBlueprint>()
  const [loadingBlueprint, setLoadingBlueprint] = useState(false)
  useTabWork(loadingBlueprint || !!blueprintDraft)

  useEffect(() => {
    setDifficulty(defaultDifficulty)
  }, [defaultDifficulty, notebookId])

  const quizDefaultsSignature = JSON.stringify(quizDefaults)
  const prevQuizDefaultsSigRef = useRef(quizDefaultsSignature)
  useEffect(() => {
    if (prevQuizDefaultsSigRef.current !== quizDefaultsSignature) {
      prevQuizDefaultsSigRef.current = quizDefaultsSignature
      if (activeIntentCountSourceRef.current) {
        const rescaled = resolveIntentQuizCounts(quizDefaults.instant, activeIntentCountSourceRef.current)
        setInstantDraft(rescaled)
      } else {
        setInstantDraft(null)
      }
      setMockDraft(null)
    }
  }, [quizDefaultsSignature, quizDefaults.instant])

  const lastConsumedIntentNonce = useRef<number>(0)
  useEffect(() => {
    if (!launchIntent || launchIntent.target !== "quiz") return
    if (focusSessionId || focusMode === "view") return
    if (lastConsumedIntentNonce.current === launchIntent.nonce) return
    lastConsumedIntentNonce.current = launchIntent.nonce
    pendingRemediationRef.current = true
    setMode("instant")
    setExtraPrompt(launchIntent.extraPrompt)
    setFocusWeakPoints(Boolean(launchIntent.focusWeakPoints))
    const resolvedCounts = resolveIntentQuizCounts(quizDefaults.instant, launchIntent)
    if (resolvedCounts) {
      activeIntentCountSourceRef.current = {
        quizTotalCount: launchIntent.quizTotalCount,
        quizCounts: launchIntent.quizCounts,
      }
      setInstantDraft(resolvedCounts)
    } else {
      activeIntentCountSourceRef.current = null
      setInstantDraft(null)
    }
    setCreatingMode(true)
  }, [launchIntent, focusSessionId, focusMode, quizDefaults.instant])

  useEffect(() => {
    if (focusSessionId || focusMode === "view") return
    if (initialExtraPrompt.trim()) {
      pendingRemediationRef.current = true
      setExtraPrompt(initialExtraPrompt)
      setMode("instant")
      setCreatingMode(true)
    }
  }, [initialExtraPrompt, focusSessionId, focusMode])

  const loadSessions = useCallback(async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
    const sequence = ++sessionLoadSequence.current
    if (!opts?.silent && !quizSessionsMemoryCache.has(notebookId)) setLoading(true)
    setError(null)
    try {
      const list = await listQuizSessions(notebookId, focusSessionId ?? undefined)
      if (sequence !== sessionLoadSequence.current) return
      quizSessionsMemoryCache.set(notebookId, list)
      setSessions(list)
      if (list.length > 0) {
        const targetId = opts?.preferId
        if (opts?.forceCreate || pendingRemediationRef.current) {
          setActiveId((prev) => (prev && list.some((s) => s.id === prev) ? prev : list[0].id))
          setCreatingMode(true)
        } else if (targetId && list.some((s) => s.id === targetId)) {
          setActiveId(targetId)
          setCreatingMode(false)
        } else {
          setActiveId((prev) => (prev && list.some((s) => s.id === prev) ? prev : list[0].id))
          if (!opts?.silent) {
            setCreatingMode(false)
          }
        }
      } else {
        setActiveId(null)
        setCreatingMode(true)
      }
    } catch (err) {
      if (sequence === sessionLoadSequence.current) setError(err instanceof Error ? err.message : "加载测验记录失败")
    } finally {
      if (sequence === sessionLoadSequence.current) setLoading(false)
    }
  }, [notebookId, focusSessionId])

  useEffect(() => {
    void loadSessions({
      silent: quizSessionsMemoryCache.has(notebookId),
      preferId: focusMode === "view" ? focusSessionId : null,
      forceCreate: focusMode === "create",
    })
  }, [loadSessions, notebookId])

  useEffect(() => {
    if (refreshNonce > 0 && refreshNonce !== lastRefreshNonceRef.current) {
      lastRefreshNonceRef.current = refreshNonce
      void loadSessions({ silent: true, preferId: focusMode === "view" ? focusSessionId : null })
    }
  }, [refreshNonce, focusMode, focusSessionId, loadSessions])

  useEffect(() => {
    if (!focusNonce) return
    if (focusMode === "create") {
      pendingRemediationRef.current = true
      setMode("instant")
      setCreatingMode(true)
    } else if (focusMode === "view" && focusSessionId) {
      pendingRemediationRef.current = false
      setActiveId(focusSessionId)
      setCreatingMode(false)
    }
  }, [focusMode, focusNonce, focusSessionId])

  const activeSession = useMemo(
    () => sessions.find((s) => s.id === (focusSessionId ?? activeId)) ?? null,
    [sessions, activeId, focusSessionId],
  )
  const routingReason = (activeSession?.config.evidence_coverage as { routing_reason?: string })?.routing_reason
  const fallbackMessage: Record<string, string> = {
    timeout: "选材请求超时，可能已计费。本次已使用本地匹配。",
    invalid_response: "选材返回格式无效，本次已使用本地匹配。",
    unstructured_source_fallback: "目标或必读资料包含无目录资料，本次已使用本地匹配。",
    incomplete_catalog_gap_fallback: "目录不完整，选材未找到依据。本次已使用本地匹配。",
  }
  const verificationSummary = activeSession?.config.verification_summary as { l3_status?: string } | undefined
  useEffect(() => {
    if (focusSessionId && activeSession) onTargetTitle?.(activeSession.title)
  }, [focusSessionId, activeSession, onTargetTitle])

  const buildQuizPayload = (confirmedBlueprint?: PropositionBlueprint | null): QuizCreatePayload => ({
    mode,
    budget_tier: mode === "mistake_retry" ? undefined : budgetTier,
    count_mode: mode === "mistake_retry" ? undefined : countMode,
    auto_strategy: mode === "mistake_retry" || countMode !== "auto" ? undefined : autoStrategy,
    max_total_count: mode === "mistake_retry" || countMode !== "auto" ? undefined : maxTotalCount,
    allow_mock_hints: mode === "mock" && allowMockHints,
    difficulty,
    creativity_level: mode === "mistake_retry" ? undefined : creativityLevel,
    source_ids: selectedSourceIds,
    counts: mode === "mistake_retry" ? undefined : countMode === "auto" ? {} : counts,
    extra_prompt: extraPrompt.trim(),
    allow_free_generation: mode === "mistake_retry" ? false : allowFreeGen,
    focus_weak_points: mode === "mistake_retry" ? false : focusWeakPoints,
    quality_mode: mode === "mistake_retry" ? "fast" : qualityMode,
    blueprint: mode === "mistake_retry" ? undefined : (confirmedBlueprint ?? undefined),
    ...(mode !== "mistake_retry" && qualityMode === "deep"
      ? buildCriticSelectionPayload(criticOverride, criticCatalog, modelSelection)
      : {}),
    ...(mode === "mistake_retry" ? {} : modelSelection),
  })

  const needsBlueprint = confirmBlueprintFirst && qualityMode !== "fast" && !blueprintDraft
  const selection = useForgeSelection({
    kind: "quiz", notebookId, modelMeta, modelSelection, modelsReady, creatingMode,
    selectedReadySources, selectedSourceIds, extraPrompt, busy, setError, setNotice,
    budgetTier, setBudgetTier: tier => { setBudgetTier(tier); setBlueprintDraft(null) },
    allowFreeGen, followSource: countMode === "auto" && autoStrategy === "follow_source",
    payload: buildQuizPayload(blueprintDraft), disabled: mode === "mistake_retry",
    qualityMode, needsBlueprint, loadingBlueprint,
  })
  const { separate, canSubmit } = selection
  const submitting = useRef(false)

  const handlePreviewBlueprint = async () => {
    if (!modelsReady) return
    const applyPreview = beginPreview()
    setLoadingBlueprint(true)
    setError(null)
    setNotice(null)
    try {
      const bp = await previewQuizBlueprint(notebookId, buildQuizPayload(null))
      if (!applyPreview(bp)) {
        setNotice("你已修改或取消草稿，本次生成结果未应用。")
        return
      }
      setNotice("测验蓝图草案已生成，可调整逐题考点与难度后点击「确认蓝图并开始测验」。")
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成测验蓝图失败")
    } finally {
      setLoadingBlueprint(false)
    }
  }

  const handleCreate = async (confirmedBlueprint?: PropositionBlueprint | null) => {
    if (!modelsReady || !canSubmit || submitting.current) return
    submitting.current = true
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const payload = separate ? await selection.authorize() : buildQuizPayload(confirmedBlueprint)
      if (!payload) return
      if (mode !== "mistake_retry" && onStartForgeJob) {
        const total = requestedTotal
        const modeTag = mode === "mock" ? "模拟小测" : "即时刷题"
        const jobTitle =
          countMode === "auto"
            ? `${notebookTitle} · ${modeTag}（跟随参考资料）`
            : `${notebookTitle} · ${modeTag} (${total} 题)`
        await onStartForgeJob(
          "quiz",
          jobTitle,
          payload as unknown as Record<string, unknown>,
        )
        setBlueprintDraft(null)
        pendingRemediationRef.current = false
        onClearLaunchIntent?.()
        setNotice("已提交至后台组题，可在右侧 Forge 进度栏查看实时进度，完成后自动弹窗提醒。")
      } else {
        const created = await createQuizSession(notebookId, payload)
        setSessions((prev) => [created, ...prev])
        setActiveId(created.id)
        setBlueprintDraft(null)
        pendingRemediationRef.current = false
        onClearLaunchIntent?.()
        setCreatingMode(false)
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建测验失败")
    } finally {
      submitting.current = false
      setBusy(false)
    }
  }

  const handleReference = async (index: number, text: string) => {
    if (!activeSession || busy || activeSession.mode === "mock") return
    setBusy(true)
    setError(null)
    try {
      const updated = await revealQuizReference(notebookId, activeSession.id, index, text)
      setSessions(prev => prev.map(s => s.id === updated.id ? updated : s))
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交简答失败，请重试")
    } finally {
      setBusy(false)
    }
  }

  const handleInstantGrade = async (qIndex: number, answer: unknown, self_correct?: boolean, give_up?: boolean) => {
    if (!activeSession || busy || activeSession.mode === "mock" || activeSession.answers[qIndex]) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const res = await answerQuizQuestion(notebookId, activeSession.id, {
        question_index: qIndex,
        user_answer: answer,
        self_correct,
        ...(give_up ? { give_up: true } : {}),
      })
      setSessions((prev) => prev.map((s) => (s.id === res.session.id ? res.session : s)))
      if (res.is_correct && res.retry_correct_count !== null) {
        setNotice(`重刷答对！该错题已累计重刷答对 ${res.retry_correct_count} 次，可在错题本手动移出。`)
      }
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交作答失败")
    } finally {
      setBusy(false)
    }
  }

  async function handleCollect(sessionId: string, index: number) {
    if (collectingKey) return
    setCollectingKey(`${sessionId}:${index}`)
    setError(null)
    try {
      await collectQuizQuestion(notebookId, sessionId, index)
      await loadSessions({ silent: true })
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "加入错题本失败")
    } finally {
      setCollectingKey(null)
    }
  }

  const handleMockSubmit = async (draftAnswers: Record<number, unknown>) => {
    if (!activeSession) return
    setBusy(true)
    setError(null)
    try {
      const payloadAnswers: Record<string, unknown> = {}
      for (const q of activeSession.questions) {
        payloadAnswers[String(q.index)] = draftAnswers[q.index] ?? ""
      }
      const updated = await submitMockQuiz(notebookId, activeSession.id, {
        answers: payloadAnswers,
      })
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)))
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "交卷失败")
    } finally {
      setBusy(false)
    }
  }

  const handleDelete = async (sid: string) => {
    try {
      await deleteQuizSession(notebookId, sid)
      setSessions((prev) => {
        const next = prev.filter((s) => s.id !== sid)
        if (activeId === sid) {
          setActiveId(next[0]?.id ?? null)
          if (next.length === 0) setCreatingMode(true)
        }
        return next
      })
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败")
    }
  }

  return (
    <div className={`sn-forge-view${!creatingMode && activeSession ? " sn-study-view" : ""}`} data-testid="forge-quiz-view">
      <ReaderSlot group="manage"><header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-quiz">
            <ListChecks size={17} />
          </span>
          <h2 className="sn-forge-header-title">{!creatingMode && activeSession ? activeSession.mode === "instant" ? "随堂测验" : MODE_LABELS[activeSession.mode] : `交互测验 · ${notebookTitle}`}</h2>
        </div>
        <div className="sn-forge-header-actions">
          {!focusSessionId && sessions.length > 0 && (
            <div className="sn-forge-asset-pills">
              {sessions.slice(0, 4).map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className={`sn-forge-pill${!creatingMode && activeId === s.id ? " is-active" : ""}`}
                  onClick={() => {
                    if (onOpenItemInTab) {
                      onOpenItemInTab(s.id, s.title)
                      return
                    }
                    setActiveId(s.id)
                    setCreatingMode(false)
                  }}
                >
                  <span>{s.title}</span>
                  {s.status === "completed" && s.total_count > 0 && (
                    <span className="sn-mono sn-forge-pill-rev">正确率 {quizAccuracy(s)?.percent}%</span>
                  )}
                </button>
              ))}
            </div>
          )}
          {onOpenMistakes && (
            <Button type="button" size="sm" variant="outline" onClick={onOpenMistakes}>
              错题本
            </Button>
          )}
          <ReaderSlot group="new"><Button data-new-only={!activeSession || undefined}
            type="button"
            size="sm"
            variant={creatingMode ? "secondary" : "default"}
            onClick={() => focusSessionId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v)}
            data-testid="quiz-new-toggle-btn"
          >
            <Plus size={13} />
            <span>{creatingMode && activeSession ? "返回当前测验" : "新建测验"}</span>
          </Button></ReaderSlot>
        </div>
      </header></ReaderSlot>

      <ForgeNoticeStack>
        {!creatingMode && routingReason && fallbackMessage[routingReason] &&
          <ForgeNoticeBanner tone="info" autoDismissMs={0} message={fallbackMessage[routingReason]} />}
        {!creatingMode &&
          verificationSummary?.l3_status === "incomplete" &&
          dismissedL3SessionId !== (activeSession?.id ?? "__none__") && (
            <ForgeNoticeBanner
              tone="info"
              autoDismissMs={0}
              message="深度审题未完成。请核对参考答案后再使用。"
              onDismiss={() => setDismissedL3SessionId(activeSession?.id ?? "__none__")}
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
        <HotPreview course={notebookId} resource="forge/quizzes"><div className="sn-forge-empty">正在加载测验记录…</div></HotPreview>
      ) : focusSessionId && !activeSession ? (
        <div className="sn-forge-empty" role="status">此成果已移除或暂不可用。</div>
      ) : creatingMode || !activeSession ? (
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card sn-quiz-create-form" style={contentZoomStyle}>
            <CreationPlan
              kind="quiz"
              title={notebookTitle}
              summary={
                MODE_LABELS[mode] +
                (mode === "mistake_retry"
                  ? ""
                  : countMode === "auto"
                    ? " · 跟随参考资料"
                    : " · " + requestedTotal + " 题")
              }
            >
              {mode === "mistake_retry" ? (
                <p>从本课错题重练</p>
              ) : countMode === "auto" ? (
                <p>
                  {autoStrategy === "follow_source"
                    ? `原卷导入 · 自动识别全部题目与题型（上限 ${maxTotalCount} 题）`
                    : `智能覆盖 · 按资料密度自主定题（上限 ${maxTotalCount} 题）`}
                </p>
              ) : (
                <ol>{(Object.keys(counts) as QuizQuestionType[]).filter(q => counts[q]).map(q => <li key={q}>{QTYPE_LABELS[q]} · {counts[q]} 题</li>)}</ol>
              )}
              <small>{mode === "instant" ? "逐题作答，及时反馈" : "完成后对照解析"}</small>
            </CreationPlan>
            <ForgeModelPicker preferFastEffort disabled={busy} onChange={handleModelChange} />
            {mode !== "mistake_retry" && <>
                  <ForgeSourcePicker compact
                    notebookId={notebookId}
                label="出题依据来源"
                    sources={sources}
                    selectedSourceIds={selectedSourceIds}
                    onChange={setSelectedSourceIds}
                  />
                  {selection.budget}
            </>}
            <ForgeHandoffBanner
              intent={launchIntent}
              target="quiz"
              description={
                launchIntent?.quizTotalCount
                  ? `已自动设为 ${launchIntent.quizTotalCount} 题、填入考点提示并勾选强化薄弱点，可微调后开始`
                  : "已自动填入考点提示并勾选强化薄弱点，可微调题量或模型后开始"
              }
              onBackToPath={onBackToPath}
              onClear={() => {
                activeIntentCountSourceRef.current = null
                setInstantDraft(null)
                setExtraPrompt("")
                setFocusWeakPoints(false)
                onClearLaunchIntent?.()
              }}
            />
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>测验模式</h3>
              <div className="sn-forge-form-grid sn-quiz-mode-grid">
                <div className="sn-forge-field">
                  <span>刷题模式</span>
                  <div className="sn-forge-seg sn-quiz-mode-segments">
                    {(["instant", "mock", "mistake_retry"] as QuizMode[]).map((m) => (
                      <button
                        key={m}
                        type="button"
                        className={mode === m ? "is-active" : ""}
                        aria-pressed={mode === m}
                        onClick={() => setMode(m)}
                        data-testid={`quiz-mode-${m}`}
                      >
                        {MODE_LABELS[m]}
                      </button>
                    ))}
                  </div>
                  <SelectDropdown<QuizMode>
                    ariaLabel="刷题模式"
                    size="compact"
                    width="full"
                    className="sn-quiz-mode-select"
                    options={(Object.entries(MODE_LABELS) as [QuizMode, string][]).map(([value, label]) => ({
                      value,
                      label,
                    }))}
                    value={mode}
                    onChange={(next) => setMode(next)}
                  />
                </div>

                <div className="sn-forge-field">
                  <span>题目难度</span>
                  <NotchSlider
                    showHint
                    mode="track"
                    ariaLabel="题目难度"
                    value={difficulty}
                    options={FORGE_DIFFICULTY_OPTIONS}
                    onChange={(next) => setDifficulty(next)}
                  />
                </div>

            </div>
            </section>
            {mode !== "mistake_retry" && <>
            <section className="sn-core-option secondary">
            <h3><Settings2 size={17} aria-hidden="true"/>题型与题数</h3>
                  <div className="sn-quiz-count-mode-bar">
                    <div className="sn-forge-seg sn-quiz-count-mode-seg" role="group" aria-label="题量模式">
                      <button
                        type="button"
                        className={countMode === "fixed" ? "is-active" : ""}
                        aria-pressed={countMode === "fixed"}
                        onClick={() => setCountMode("fixed")}
                        data-testid="quiz-count-mode-fixed"
                      >
                        固定题量
                      </button>
                      <button
                        type="button"
                        className={countMode === "auto" ? "is-active" : ""}
                        aria-pressed={countMode === "auto"}
                        onClick={() => setCountMode("auto")}
                        data-testid="quiz-count-mode-auto"
                      >
                        跟随参考（自动）
                      </button>
                    </div>
                    <button
                      type="button"
                      className={`sn-quiz-preset-chip${isImportPaperPresetActive ? " is-active" : ""}`}
                      aria-pressed={isImportPaperPresetActive}
                      onClick={applyImportPaperPreset}
                      data-testid="quiz-preset-import-paper"
                    >
                      <FileCheck2 size={14} aria-hidden="true" />
                      <span>原卷导入</span>
                    </button>
                  </div>

                  {countMode === "auto" ? (
                    <div className="sn-quiz-auto-panel" data-testid="quiz-auto-mode-panel">
                      <p className="sn-quiz-auto-hint">
                        {autoStrategy === "follow_source"
                          ? "自动识别原卷全部题目与题型，无需手猜题数（严格按原卷题号顺序还原，配合题号锚点对齐答案解析）。"
                          : "按课程资料的知识密度与考点覆盖智能决定题量，宁精勿凑。"}
                      </p>
                      <div className="sn-forge-form-grid">
                        <div className="sn-forge-field">
                          <span>提取策略</span>
                          <div className="sn-forge-seg" role="group" aria-label="自动提取策略">
                            <button
                              type="button"
                              className={autoStrategy === "follow_source" ? "is-active" : ""}
                              aria-pressed={autoStrategy === "follow_source"}
                              onClick={() => setAutoStrategy("follow_source")}
                              data-testid="quiz-auto-strategy-follow"
                            >
                              按原卷完整提取
                            </button>
                            <button
                              type="button"
                              className={autoStrategy === "coverage" ? "is-active" : ""}
                              aria-pressed={autoStrategy === "coverage"}
                              onClick={() => setAutoStrategy("coverage")}
                              data-testid="quiz-auto-strategy-coverage"
                            >
                              按考点密度覆盖
                            </button>
                          </div>
                        </div>
                        <div className="sn-forge-field">
                          <span>最多提取上限</span>
                          <NumberStepper
                            value={maxTotalCount}
                            onChange={(next) => setMaxTotalCount(next)}
                            min={5}
                            max={120}
                            step={5}
                            unit="题"
                            defaultValue={60}
                            ariaLabel="最多提取上限"
                          />
                        </div>
                      </div>
                    </div>
                  ) : (
                    <>
                      <div className="sn-forge-group-head">
                        <div className="sn-forge-group-head-row">
                          <div>

                            <p className="sn-forge-group-desc">
                              当前合计 {requestedTotal} 题{mode === "instant" && "，每种最多 100 题，分批生成"}
                            </p>
                          </div>
                          <div className="sn-forge-sources-ops">
                            <button
                              type="button"
                              className="sn-forge-link-btn"
                              onClick={() =>
                                setCounts({
                                  single_choice: 0,
                                  multiple_choice: 0,
                                  true_false: 0,
                                  fill_blank: 0,
                                })
                              }
                            >
                              全部归零
                            </button>
                            <button
                              type="button"
                              className="sn-forge-link-btn"
                              onClick={() => setCounts(null)}
                            >
                              恢复默认
                            </button>
                          </div>
                        </div>
                      </div>
                      <div className="sn-forge-form-grid">
                        {(Object.keys(QTYPE_LABELS) as QuizQuestionType[]).filter(qt => mode === "instant" || qt !== "short_answer").map((qt) => (
                          <div key={qt} className="sn-forge-field">
                            <span>{QTYPE_LABELS[qt]}</span>
                            <NumberStepper
                              value={counts[qt] ?? 0}
                              onChange={(next) =>
                                setCounts((prev) => ({
                                  ...(prev ?? defaultCounts),
                                  [qt]: next,
                                }))
                              }
                              min={0}
                              max={QUIZ_COUNT_LIMITS[mode]}
                              step={1}
                              unit="题"
                              allowResetZero
                              defaultValue={defaultCounts[qt] ?? 0}
                              ariaLabel={QTYPE_LABELS[qt]}
                              repeatOnHold={mode === "instant"}
                            />
                          </div>
                        ))}
                      </div>
                    </>
                  )}
            </section>
            <CustomOptions error={error} preview={blueprintDraft} tags={[allowFreeGen && "自由出题",allowMockHints && "提示",qualityMode!=="fast" && "命题质量",confirmBlueprintFirst && "先看蓝图",!!extraPrompt && "补充要求",creativityLevel!==3 && "发散度",focusWeakPoints && "薄弱点"]}>
                  <label className="sn-forge-switch-row" data-testid="quiz-free-gen-toggle">
                    <span className="sn-forge-switch-copy">
                      <strong>自由出题（不限课程资料）</strong>
                      <small>无需课程资料，按补充要求自由出题</small>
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
              {mode === "mock" && (
                <label className="sn-forge-switch-row">
                  <span className="sn-forge-switch-copy">
                    <strong>允许查看提示</strong>
                    <small>模拟小测中允许按题展开思路提示</small>
                  </span>
                  <SettingSwitch
                    checked={allowMockHints}
                    onChange={(event) => setAllowMockHints(event.target.checked)}
                  />
                </label>
              )}
                  <div className="sn-forge-field" style={{ gridColumn: "1 / -1" }}>
                    <span>思维发散度</span>
                    <NotchSlider
                      showHint
                      mode="track"
                      ariaLabel="思维发散度"
                      testId="quiz-creativity-select"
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
                <div className="sn-forge-form-group">
                  <div className="sn-forge-group-head">
                    <h3 className="sn-forge-group-title">命题与补充要求</h3>
                  </div>



                  <PropositionQualityPanel
                    targetKind="quiz"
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
                    onConfirmAndGenerate={() => void handleCreate(blueprintDraft)}
                    modelsReady={modelsReady && (!blueprintDraft || canSubmit)}
                    loadingBlueprint={loadingBlueprint}
                    disabled={busy}
                    testIdPrefix="quiz"
                  />

                  <label className="sn-forge-field">
                    <span>补充提示词（可选：指定章节、易错考点或薄弱点）</span>
                    <textarea
                      rows={2}
                      className="sn-forge-textarea"
                      placeholder="例如：重点出傅里叶变换性质与采样定理辨析题…"
                      value={extraPrompt}
                      onChange={(e) => setExtraPrompt(e.target.value)}
                    />
                  </label>
                </div>
              {selection.controls}
              <label className="sn-forge-switch-row" data-testid="quiz-focus-weak-toggle">
                <span className="sn-forge-switch-copy">
                  <strong>优先强化本课薄弱考点与对话盲区</strong>
                  <small>提高置顶盲区与高频失分点权重，练对后自动降权</small>
                </span>
                <SettingSwitch
                  checked={focusWeakPoints}
                  onChange={(e) => setFocusWeakPoints(e.target.checked)}
                />
              </label>
            </CustomOptions>
            </>}
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={mode === "mistake_retry" ? undefined : selectedSourceIds.length} free={allowFreeGen} available={modelsReady}>
                {MODE_LABELS[mode] +
                  (mode === "mistake_retry"
                    ? ""
                    : countMode === "auto"
                      ? " · 跟随参考资料"
                      : " · " + requestedTotal + " 题")}
              </PlanSummary>
              <div className="sn-forge-form-footer-actions">
                {mode !== "mistake_retry" && (
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy || separate || loadingBlueprint || !modelsReady || (countMode === "fixed" && requestedTotal === 0)}
                    onClick={() => setBatchModalOpen(true)}
                    data-allow-without-source="true"
                    data-testid="quiz-batch-open-btn"
                  >
                    <Layers size={14} />
                    <span>批量生成</span>
                  </Button>
                )}
                <Button
                  type="button"
                  variant="default"
                  disabled={
                    busy ||
                    loadingBlueprint || (!canSubmit && !needsBlueprint) ||
                    (mode !== "mistake_retry" &&
                      (!modelsReady || (countMode === "fixed" && requestedTotal === 0)))
                  }
                  onClick={() => {
                    if (mode !== "mistake_retry" && confirmBlueprintFirst && qualityMode !== "fast" && !blueprintDraft) {
                      void handlePreviewBlueprint()
                    } else {
                      void handleCreate(blueprintDraft)
                    }
                  }}
                  data-testid="quiz-generate-btn"
                >
                  <Sparkles size={14} />
                  <span>
                    {loadingBlueprint
                      ? "正在规划测验蓝图…"
                      : busy
                        ? "正在提交任务…"
                        : mode === "mistake_retry"
                          ? "立即开始错题重刷"
                          : confirmBlueprintFirst && qualityMode !== "fast" && !blueprintDraft
                            ? "先规划测验蓝图"
                            : blueprintDraft
                              ? "确认蓝图并开始测验"
                              : "开始交互测验"}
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
            kind="quiz"
            sources={sources}
            initialSourceIds={selectedSourceIds}
            sharedConfig={{
              budget_tier: budgetTier,
              mode: mode === "mock" ? "mock" : "instant",
              count_mode: countMode,
              auto_strategy: autoStrategy,
              max_total_count: maxTotalCount,
              counts: countMode === "auto" ? {} : counts,
              difficulty,
              creativity_level: creativityLevel,
              allow_free_generation: allowFreeGen,
              allow_mock_hints: mode === "mock" && allowMockHints,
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
              MODE_LABELS[mode === "mock" ? "mock" : "instant"],
              countMode === "auto"
                ? autoStrategy === "follow_source"
                  ? "跟随原卷（自动题量）"
                  : "智能覆盖（自动题量）"
                : `固定 ${requestedTotal} 题`,
              FORGE_DIFFICULTY_OPTIONS.find((d) => d.value === difficulty)?.shortLabel ?? difficulty,
            ]}
            onCreated={(batch) => {
              setNotice(`已创建批量测验队列「${batch.title}」（共 ${batch.total_items} 项），可在右侧 Forge 批量队列查看进度。`)
              onForgeDataChanged?.()
            }}
          />
        </div>
      ) : (
        <QuizReader key={activeSession.id} session={activeSession} sources={sources} zoom={contentZoomStyle}
          busy={busy} collecting={collectingKey !== null} onGrade={handleInstantGrade} onReference={handleReference} onCollect={handleCollect}
          onSubmit={handleMockSubmit} onDelete={handleDelete} onOpenSource={onOpenSource} onAskTutor={onAskTutor} />
      )}
    </div>
  )
}
