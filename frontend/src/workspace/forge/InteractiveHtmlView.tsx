import { documentPinch } from "../documentPinch"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { CustomOptions } from "./CustomOptions"
import { LayoutTemplate, Settings2 } from "lucide-react"
import {ReaderDelete, ReaderSlot, useTouchWorkspace} from "../ReaderBar"
import { usePaneActive } from "./paneActive"
import { SelectDropdown, SettingSwitch } from "../components"
import { WorkspaceLink } from "../../cloud/Media"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import CodeMirror from "@uiw/react-codemirror"
import { EditorView } from "@codemirror/view"
import { html } from "@codemirror/lang-html"
import { syntaxHighlighting } from "@codemirror/language"
import { classHighlighter } from "@lezer/highlight"
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Code2,
  Copy,
  Download,
  Eye,
  Globe,
  History,
  Loader2,
  Maximize2,
  Minimize2,
  Plus,
  RotateCcw,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
} from "lucide-react"
import { Button } from "../../components/ui/button"
import { useForgeSelection } from "./ForgeSelection"
import { ForgeModelPicker, type ForgeModelPickerMeta } from "./ForgeModelPicker"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { ForgeHandoffBanner, type ForgeLaunchIntent } from "./forgeLaunchIntent"
import { HtmlSandboxFrame } from "./HtmlSandboxFrame"
import { PublishForgeSourceButton } from "./PublishForgeSourceButton"
import {
  createInteractiveHtmlArtifact,
  deleteInteractiveHtmlArtifact,
  getInteractiveHtmlArtifact,
  getInteractiveHtmlExportUrl,
  getInteractiveHtmlPreviewUrl,
  listInteractiveHtmlArtifacts,
  refineInteractiveHtmlArtifact,
  restoreInteractiveHtmlVersion,
  reverifyInteractiveHtmlArtifact,
  type ForgeJob,
  type ForgeJobKind,
  type ForgeModelSelection,
  type InteractiveHtmlArtifact,
  type InteractiveHtmlDepth,
  type InteractiveHtmlFeature,
  type InteractiveHtmlPageType,
  type InteractiveHtmlVisualStyle,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const PAGE_TYPE_OPTIONS: Array<{
  value: InteractiveHtmlPageType
  label: string
  hint: string
}> = [
  { value: "auto", label: "自动选择", hint: "按主题自动匹配最合适形态" },
  { value: "explainer", label: "交互式学习讲义", hint: "公式推导 + 分步演示 + 自检" },
  { value: "simulator", label: "知识模拟与实验", hint: "滑块调参 + 实时画布联动" },
  { value: "data_report", label: "数据分析报告", hint: "ECharts 交互图表 + 筛选对比" },
  { value: "interactive_quiz", label: "交互式习题", hint: "本地实时判分 + 逐题解析" },
]

const DEPTH_OPTIONS: Array<{ value: InteractiveHtmlDepth; label: string }> = [
  { value: "concise", label: "简明概览" },
  { value: "detailed", label: "详细讲解" },
  { value: "deep", label: "深入探索" },
]

const VISUAL_STYLE_OPTIONS: Array<{ value: InteractiveHtmlVisualStyle; label: string; hint: string }> = [
  { value: "lab", label: "清朗实验台", hint: "蓝绿琥珀多色分工" },
  { value: "editorial", label: "暖纸编辑风", hint: "温润纸感与衬线标题" },
  { value: "studio", label: "深色极客台", hint: "深邃高对比点阵舞台" },
]

const FEATURE_OPTIONS: Array<{ value: InteractiveHtmlFeature; label: string }> = [
  { value: "math", label: "数学公式 (KaTeX)" },
  { value: "interactive_charts", label: "交互图表 (ECharts/SVG)" },
  { value: "sliders", label: "动态参数滑块" },
  { value: "animation", label: "分步动画演示" },
  { value: "quiz", label: "随堂自检测验" },
]

export interface InteractiveHtmlViewProps {
  notebookId: string
  notebookTitle: string
  refreshNonce?: number
  focusMode?: "create" | "view"
  focusAssetId?: string | null
  focusRevision?: number | null
  focusNonce?: number
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onOpenItemInTab?: (assetId: string, title?: string) => void
  onForgeDataChanged?: () => void
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
  forgeJobs?: readonly ForgeJob[]
  onOpenSource?: (sourceId: string) => void
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onBackToPath?: () => void
}

type ReaderTab = "preview" | "source" | "history"

function formatRevTime(iso: string): string {
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")} ${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`
}

export function InteractiveHtmlView({
  notebookId,
  notebookTitle,
  refreshNonce = 0,
  focusMode = "view",
  focusAssetId = null,
  focusRevision = null,
  focusNonce = 0,
  onTargetTitle,
  onOpenCreate,
  onOpenItemInTab,
  onForgeDataChanged,
  onStartForgeJob,
  onOpenSource,
  launchIntent = null,
  onClearLaunchIntent,
  onBackToPath,
}: InteractiveHtmlViewProps) {
  const [artifacts, setArtifacts] = useState<InteractiveHtmlArtifact[]>([])
  const paneActive = usePaneActive()
  const [activeArtifact, setActiveArtifact] = useState<InteractiveHtmlArtifact | null>(null)
  const [viewingRevision, setViewingRevision] = useState<number | null>(focusRevision)
  const [creatingMode, setCreatingMode] = useState(
    focusMode === "create" && !focusAssetId,
  )
  const [loading, setLoading] = useState(true)
  const [busyMsg, setBusyMsg] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  // Create form state
  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const selectedReadySources = sources.filter(source => selectedSourceIds.includes(source.id))
  const [titleDraft, setTitleDraft] = useState("")
  const [promptDraft, setPromptDraft] = useState("")
  const [pageType, setPageType] = useState<InteractiveHtmlPageType>("auto")
  const [depth, setDepth] = useState<InteractiveHtmlDepth>("detailed")
  const [visualStyle, setVisualStyle] = useState<InteractiveHtmlVisualStyle>("lab")
  const [features, setFeatures] = useState<InteractiveHtmlFeature[]>([
    "interactive_charts",
    "sliders",
    "quiz",
  ])
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [autoVerify, setAutoVerify] = useState(true)
  const [budgetTier, setBudgetTier] = useState<"standard" | "extended">("standard")
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelMeta, setModelMeta] = useState<ForgeModelPickerMeta>({
    available: true,
    label: "",
  })

  // Reader state
  const [readerTab, setReaderTab] = useState<ReaderTab>("preview")
  const [reloadKey, setReloadKey] = useState(1)
  const touchReader=useTouchWorkspace()
  const [fullscreen, setFullscreen] = useState(false)
  const [showVerifDetails, setShowVerifDetails] = useState(false)
  const [copiedSource, setCopiedSource] = useState(false)
  const [refineText, setRefineText] = useState("")
  const readerRef = useRef<HTMLDivElement | null>(null)
  const refreshSeqRef = useRef(0)
  const detailSeqRef = useRef(0)
  const activeNotebookIdRef = useRef(notebookId)
  const activeArtifactIdRef = useRef<string | null>(null)
  activeNotebookIdRef.current = notebookId

  useEffect(() => {
    activeArtifactIdRef.current = activeArtifact?.id ?? null
  }, [activeArtifact?.id])

  useEffect(() => {
    activeNotebookIdRef.current = notebookId
    setFullscreen(false)
    setShowVerifDetails(false)
    setViewingRevision(null)
    return () => {
      refreshSeqRef.current += 1
      detailSeqRef.current += 1
    }
  }, [notebookId])

  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: ForgeModelPickerMeta) => {
      setModelSelection(sel)
      setModelMeta(meta)
    },
    [],
  )

  // V2-5.2 strict view/create isolation: only apply launchIntent when NOT viewing a specific artifact
  useEffect(() => {
    if (focusAssetId || focusMode === "view") return
    if (!launchIntent || launchIntent.target !== "interactive-html") return
    setCreatingMode(true)
    setTitleDraft(launchIntent.topic ? `${launchIntent.topic} · 交互演示` : "")
    setPromptDraft(launchIntent.extraPrompt || "")
  }, [launchIntent, focusAssetId, focusMode])

  const loadArtifactDetail = useCallback(
    async (artifactId: string, revision?: number | null) => {
      const seq = ++detailSeqRef.current
      const targetNb = notebookId
      const theme =
        document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light"
      try {
        const detail = await getInteractiveHtmlArtifact(targetNb, artifactId, {
          revision: revision ?? null,
          theme,
        })
        if (seq !== detailSeqRef.current || activeNotebookIdRef.current !== targetNb) {
          return null
        }
        setActiveArtifact(detail)
        setViewingRevision(revision ?? null)
        onTargetTitle?.(detail.title)
        return detail
      } catch (err) {
        if (seq !== detailSeqRef.current || activeNotebookIdRef.current !== targetNb) {
          return null
        }
        throw err
      }
    },
    [notebookId, onTargetTitle],
  )

  const refreshList = useCallback(async () => {
    const seq = ++refreshSeqRef.current
    const targetNb = notebookId
    setLoading(true)
    setError(null)
    try {
      const list = await listInteractiveHtmlArtifacts(targetNb)
      if (seq !== refreshSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setArtifacts(list)
      if (focusAssetId) {
        setCreatingMode(false)
        await loadArtifactDetail(focusAssetId, focusRevision)
      } else if (focusMode === "create") {
        detailSeqRef.current += 1
        setCreatingMode(true)
      } else if (list.length > 0) {
        setCreatingMode(false)
        const currentId = activeArtifactIdRef.current
        const targetId = currentId && list.some((x) => x.id === currentId)
          ? currentId
          : list[0].id
        await loadArtifactDetail(targetId, null)
      } else {
        detailSeqRef.current += 1
        setActiveArtifact(null)
        setCreatingMode(true)
      }
    } catch (err) {
      if (seq !== refreshSeqRef.current || activeNotebookIdRef.current !== targetNb) return
      setError(err instanceof Error ? err.message : "加载交互式网页列表失败。")
    } finally {
      if (seq === refreshSeqRef.current && activeNotebookIdRef.current === targetNb) {
        setLoading(false)
      }
    }
  }, [notebookId, focusAssetId, focusRevision, focusMode, loadArtifactDetail])

  useEffect(() => {
    void refreshList()
  }, [notebookId, refreshNonce, focusAssetId, focusRevision, focusMode, focusNonce])

  // Keyboard shortcut: F toggles fullscreen inside preview reader (when not focused in input/textarea)
  useEffect(() => {
    if (!paneActive || creatingMode || !activeArtifact) return
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return
      if (e.key === "Escape" && fullscreen) {
        e.preventDefault()
        setFullscreen(false)
        return
      }
      if (e.key.toLowerCase() !== "f" || e.ctrlKey || e.metaKey || e.altKey) return
      const targetEl = e.target as HTMLElement | null
      const tag = targetEl?.tagName?.toLowerCase()
      if (
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        targetEl?.isContentEditable ||
        targetEl?.closest(
          'input, textarea, select, [contenteditable], [role="textbox"], dialog, [role="dialog"]',
        )
      ) {
        return
      }
      if (
        document.querySelector('dialog[open], [role="dialog"]:not([hidden]):not([aria-hidden="true"])')
      ) {
        return
      }
      // Only trigger when focus is inside the reader or on body/document root (never hijack other split panes)
      if (
        readerRef.current &&
        targetEl &&
        targetEl !== document.body &&
        targetEl !== document.documentElement &&
        !readerRef.current.contains(targetEl)
      ) {
        return
      }
      e.preventDefault()
      setFullscreen((v) => !v)
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [paneActive, creatingMode, activeArtifact, fullscreen])

  const toggleFeature = (feat: InteractiveHtmlFeature) => {
    setFeatures((prev) =>
      prev.includes(feat) ? prev.filter((x) => x !== feat) : [...prev, feat],
    )
  }

  const basePayload = {
    budget_tier: budgetTier,
    title: titleDraft.trim() || undefined,
    prompt: promptDraft.trim(),
    page_type: pageType,
    depth,
    visual_style: visualStyle,
    features,
    source_ids: selectedSourceIds,
    allow_free_generation: allowFreeGen,
    auto_verify: autoVerify,
    provider_kind: modelSelection.provider_kind ?? undefined,
    provider_id: modelSelection.provider_id ?? undefined,
    recipient_revision: modelSelection.recipient_revision,
    model: modelSelection.model ?? undefined,
    reasoning_effort: modelSelection.reasoning_effort ?? undefined,
  }
  const selection = useForgeSelection({
    kind: "interactive_html", notebookId, modelMeta, modelSelection, modelsReady: modelMeta.available,
    selectedReadySources, selectedSourceIds, creatingMode, extraPrompt: promptDraft, allowFreeGen,
    rankingHint: [titleDraft.trim(), promptDraft.trim()].filter(Boolean).join(" "),
    busy: Boolean(busyMsg), setError, setNotice, budgetTier, setBudgetTier, payload: basePayload,
  })

  const handleSubmitCreate = async () => {
    if (!modelMeta.available) return
    setError(null)
    setNotice(null)
    let payload
    try {
      payload = selection.separate ? await selection.authorize() : basePayload
      if (!payload) return
    } catch (err) {
      setError(err instanceof Error ? err.message : "选材确认失败")
      return
    }
    onClearLaunchIntent?.()
    if (onStartForgeJob) {
      try {
        setBusyMsg("已提交交互式网页后台制作任务…")
        await onStartForgeJob(
          "interactive_html",
          titleDraft.trim() || `${notebookTitle} · 交互式网页`,
          payload,
        )
        setNotice("已提交后台制作任务（完成后将自动出现在右侧「已生成内容」，可先继续阅读或提问）。")
      } catch (err) {
        setError(err instanceof Error ? err.message : "提交交互式网页任务失败。")
      } finally {
        setBusyMsg(null)
      }
      return
    }

    setBusyMsg("正在生成交互式网页并执行浏览器体检…")
    try {
      const created = await createInteractiveHtmlArtifact(notebookId, payload)
      setActiveArtifact(created)
      setViewingRevision(null)
      setCreatingMode(false)
      setReaderTab("preview")
      onForgeDataChanged?.()
      onTargetTitle?.(created.title)
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成交互式网页失败。")
    } finally {
      setBusyMsg(null)
    }
  }

  const handleSubmitRefine = async () => {
    if (!activeArtifact || busyMsg || !modelMeta.available || !refineText.trim()) return
    const instruction = refineText.trim()
    setError(null)
    setNotice(null)
    const baseRev = activeArtifact.versions[0]?.revision ?? activeArtifact.current_revision
    const payload = {
      asset_id: activeArtifact.id,
      instruction,
      base_revision: baseRev,
      auto_verify: activeArtifact.config.auto_verify !== false,
      provider_kind: modelSelection.provider_kind ?? undefined,
      provider_id: modelSelection.provider_id ?? undefined,
      recipient_revision: modelSelection.recipient_revision,
      model: modelSelection.model ?? undefined,
      reasoning_effort: modelSelection.reasoning_effort ?? undefined,
    }
    if (onStartForgeJob) {
      try {
        setBusyMsg("正在提交迭代修改任务…")
        await onStartForgeJob("interactive_html_refine", activeArtifact.title, payload)
        setRefineText((draft) => (draft === refineText ? "" : draft))
        setNotice("已提交 AI 迭代修改任务（完成后自动生成新版本并保留历史快照）。")
      } catch (err) {
        setError(err instanceof Error ? err.message : "提交迭代修改失败。")
      } finally {
        setBusyMsg(null)
      }
      return
    }

    setBusyMsg("正在由 AI 迭代修改网页…")
    try {
      const updated = await refineInteractiveHtmlArtifact(notebookId, activeArtifact.id, payload)
      detailSeqRef.current += 1
      setActiveArtifact(updated)
      setViewingRevision(null)
      setRefineText((draft) => (draft === refineText ? "" : draft))
      setReloadKey((k) => k + 1)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "AI 修改网页失败。")
    } finally {
      setBusyMsg(null)
    }
  }

  const handleRestoreVersion = async (rev: number) => {
    if (!activeArtifact) return
    setBusyMsg(`正在恢复至 v${rev}…`)
    setError(null)
    try {
      const restored = await restoreInteractiveHtmlVersion(notebookId, activeArtifact.id, rev)
      detailSeqRef.current += 1
      setActiveArtifact(restored)
      setViewingRevision(null)
      setReaderTab("preview")
      setReloadKey((k) => k + 1)
      onForgeDataChanged?.()
      setNotice(`已无损恢复 v${rev} 的内容为最新 v${restored.current_revision}。`)
    } catch (err) {
      setError(err instanceof Error ? err.message : "恢复历史版本失败。")
    } finally {
      setBusyMsg(null)
    }
  }

  const handleReverify = async () => {
    if (!activeArtifact) return
    setBusyMsg("正在使用无头浏览器重新体检当前网页…")
    setError(null)
    try {
      const updated = await reverifyInteractiveHtmlArtifact(notebookId, activeArtifact.id)
      detailSeqRef.current += 1
      setActiveArtifact(updated)
      setShowVerifDetails(true)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "重新体检失败。")
    } finally {
      setBusyMsg(null)
    }
  }

  const handleDelete = async () => {
    if (!activeArtifact) return
    setBusyMsg("正在删除交互式网页…")
    setError(null)
    try {
      await deleteInteractiveHtmlArtifact(notebookId, activeArtifact.id)
      detailSeqRef.current += 1
      setFullscreen(false)
      setActiveArtifact(null)
      onForgeDataChanged?.()
      await refreshList()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败。")
    } finally {
      setBusyMsg(null)
    }
  }

  const handleCopySource = async () => {
    if (!activeArtifact?.current_html) return
    try {
      await navigator.clipboard.writeText(activeArtifact.current_html)
      setCopiedSource(true)
      window.setTimeout(() => setCopiedSource(false), 1800)
    } catch {
      // ignore
    }
  }

  const latestRevision = useMemo(() => {
    if (!activeArtifact) return 1
    return activeArtifact.versions[0]?.revision ?? activeArtifact.current_revision
  }, [activeArtifact])

  const isInspectingOldRev =
    activeArtifact != null &&
    viewingRevision != null &&
    viewingRevision !== latestRevision

  const verif = activeArtifact?.verification ?? {}
  const verifStatus = String(verif.status || "not_run")
  const codeExtensions = useMemo(() => [
    EditorView.lineWrapping, html(), syntaxHighlighting(classHighlighter),
  ], [])

  if (loading && !activeArtifact && !creatingMode) {
    return (
      <div className="sn-forge-view sn-html-view" data-testid="interactive-html-view">
        <div className="sn-forge-empty">
          <Loader2 size={18} className="sn-spin" /> 正在加载交互式网页工作台…
        </div>
      </div>
    )
  }

  /* ==================== CREATE MODE ==================== */
  if (creatingMode || !activeArtifact) {
    return (
      <div className="sn-forge-view sn-html-view" data-testid="interactive-html-view">
        <div className="sn-forge-create-shell sn-html-create-shell">
          {artifacts.length > 0 && (
            <header className="sn-forge-create-header">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setCreatingMode(false)
                  if (!activeArtifact && artifacts[0]) {
                    void loadArtifactDetail(artifacts[0].id, null).catch((err) => {
                      setError(err instanceof Error ? err.message : "加载交互式网页详情失败。")
                    })
                  }
                }}
              >
                返回已有网页（{artifacts.length}）
              </Button>
            </header>
          )}

          <ForgeHandoffBanner
            intent={launchIntent}
            target="interactive-html"
            description="已根据学情路径预填考点主题，可自由挑选模型、交互特性后开始制作。"
            onClear={onClearLaunchIntent}
            onBackToPath={onBackToPath}
          />

          <ForgeNoticeStack>
            {notice && (
              <ForgeNoticeBanner
                tone="info"
                message={notice}
                onDismiss={() => setNotice(null)}
              />
            )}
            {error && (
              <ForgeNoticeBanner
                tone="error"
                message={error}
                onDismiss={() => setError(null)}
              />
            )}
          </ForgeNoticeStack>

          <section className="sn-plan-form sn-html-form-card">
            <CreationPlan kind="html" title={titleDraft || notebookTitle} summary={PAGE_TYPE_OPTIONS.find(p => p.value === pageType)?.label ?? "交互网页"}>
              <p>{promptDraft || PAGE_TYPE_OPTIONS.find(p => p.value === pageType)?.hint}</p>
              <small>{VISUAL_STYLE_OPTIONS.find(o => o.value === visualStyle)?.label} · {DEPTH_OPTIONS.find(o => o.value === depth)?.label}</small>
              <ol>{FEATURE_OPTIONS.filter(o => features.includes(o.value)).map(o => <li key={o.value}>{o.label}</li>)}</ol>
            </CreationPlan>
            <ForgeModelPicker preferFastEffort disabled={Boolean(busyMsg)} onChange={handleModelChange} />
            <ForgeSourcePicker compact
              notebookId={notebookId}
              label="绑定课程资料（可选，开启自由命题时可不选资料）"
              sources={sources}
              selectedSourceIds={selectedSourceIds}
              onChange={setSelectedSourceIds}
            />
            {selection.budget}
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>网页类型</h3>
              <div className="sn-html-type-strip" role="radiogroup" aria-label="网页类型">
                {PAGE_TYPE_OPTIONS.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    role="radio"
                    aria-checked={pageType === opt.value}
                    className={`sn-html-type-pill${pageType === opt.value ? " is-active" : ""}`}
                    onClick={() => setPageType(opt.value)}
                    data-testid={`html-type-${opt.value}`}
                  >
                    <strong>{opt.label}</strong>
                  </button>
                ))}
              </div>
              <p className="sn-book-depth-hint">
                {PAGE_TYPE_OPTIONS.find((opt) => opt.value === pageType)?.hint}
              </p>
            </section>
            <section className="sn-core-option secondary">
            <h3><Settings2 size={17} aria-hidden="true"/>内容深度</h3>
                <div className="sn-html-seg">
                  {DEPTH_OPTIONS.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      className={`sn-html-seg-btn${depth === opt.value ? " is-active" : ""}`}
                      onClick={() => setDepth(opt.value)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
            </section>
            <CustomOptions error={error} tags={[!!titleDraft && "标题",!!promptDraft && "要求",visualStyle!=="lab" && "风格",features.join()!=="interactive_charts,sliders,quiz" && "交互",!autoVerify && "免检查",allowFreeGen && "自由命题"]}>
            <div className="sn-html-field">
              <label className="sn-html-label" htmlFor="forge-html-title">
                网页标题（留空自动生成）
              </label>
              <AutoGrowTextarea
                id="forge-html-title"
                className="sn-forge-input"
                minRows={1}
                maxRows={2}
                allowNewlines={false}
                placeholder="例如：微观经济学供求均衡与从量税模拟器 / 2×2 矩阵几何变换"
                value={titleDraft}
                onChange={(e) => setTitleDraft(e.target.value)}
                data-testid="html-create-title"
              />
            </div>

            <div className="sn-html-field">
              <label className="sn-html-label" htmlFor="forge-html-prompt">
                要求与知识点
              </label>
              <textarea
                id="forge-html-prompt"
                className="sn-forge-textarea"
                rows={4}
                placeholder="描述你想让网页演示或讲透什么内容，例如：用滑块调节需求/供给截距与从量税 t，实时计算均衡价格、产量、税收归宿与无谓损失，并附 2 道随堂判断。"
                value={promptDraft}
                onChange={(e) => setPromptDraft(e.target.value)}
                data-testid="html-create-prompt"
              />
            </div>

              <div className="sn-html-field">
                <span className="sn-html-label">视觉风格</span>
                <div className="sn-html-seg" role="radiogroup" aria-label="视觉风格">
                  {VISUAL_STYLE_OPTIONS.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      title={opt.hint}
                      className={`sn-html-seg-btn${visualStyle === opt.value ? " is-active" : ""}`}
                      onClick={() => setVisualStyle(opt.value)}
                      data-testid={`html-style-${opt.value}`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
            <div className="sn-html-field">
              <span className="sn-html-label">交互与可视化特性</span>
              <div className="sn-html-feature-chips">
                {FEATURE_OPTIONS.map((feat) => {
                  const active = features.includes(feat.value)
                  return (
                    <button
                      key={feat.value}
                      type="button"
                      className={`sn-html-chip${active ? " is-active" : ""}`}
                      onClick={() => toggleFeature(feat.value)}
                    >
                      {active && <Check size={12} aria-hidden="true" />}
                      <span>{feat.label}</span>
                    </button>
                  )
                })}
              </div>
            </div>


            <div className="sn-html-toggles-stack">
              <label className="sn-forge-switch-row">
                <span className="sn-forge-switch-copy">
                  <strong>允许自由命题（不限课程资料）</strong>
                  <small>无需课程资料，按主题与要求直接生成交互网页</small>
                </span>
                <SettingSwitch
                  checked={allowFreeGen}
                  onChange={(e) => {
                    setAllowFreeGen(e.target.checked)
                    if (e.target.checked) setSelectedSourceIds([])
                  }}
                />
              </label>

              <label className="sn-forge-switch-row">
                <span className="sn-forge-switch-copy">
                  <strong>生成后离线检查</strong>
                  <small>自动检测并仅修复阻断性运行错误</small>
                </span>
                <SettingSwitch
                  checked={autoVerify}
                  onChange={(e) => setAutoVerify(e.target.checked)}
                  testId="html-auto-verify-toggle"
                />
              </label>
            </div>


            </CustomOptions>
            {selection.controls}
            <div className="sn-plan-submit sn-html-submit-bar">
              <PlanSummary count={selectedSourceIds.length} free={allowFreeGen} available={modelMeta.available}>{PAGE_TYPE_OPTIONS.find(p => p.value === pageType)?.label ?? "交互网页"}</PlanSummary>
              <Button
                variant="default"
                disabled={!selection.canSubmit || Boolean(busyMsg) || !modelMeta.available || (!allowFreeGen && !selectedSourceIds.length)}
                onClick={() => void handleSubmitCreate()}
                data-testid="html-create-submit"
              >
                {busyMsg ? (
                  <>
                    <Loader2 size={14} className="sn-spin" />
                    <span>{busyMsg}</span>
                  </>
                ) : (
                  <>
                    <Sparkles size={14} />
                    <span>开始制作交互式网页</span>
                  </>
                )}
              </Button>
            </div>
          </section>
        </div>
      </div>
    )
  }

  /* ==================== READER MODE ==================== */
  const readerNode = (
    <div
      ref={readerRef}
      className={`sn-forge-view sn-html-view sn-html-reader${fullscreen ? " is-fullscreen" : ""}`}
      data-testid="interactive-html-view"
    >
      <header className="sn-html-reader-topbar">
        <ReaderSlot group="read"><div className="sn-html-reader-title-group">
          <Globe size={16} className="sn-html-accent-icon" aria-hidden="true" />
          <h2 className="sn-html-reader-title" title={activeArtifact.title}>
            {activeArtifact.title}
          </h2>

          {activeArtifact.versions.length > 0 && (
            <SelectDropdown<string>
              ariaLabel="切换网页版本"
              triggerTestId="html-version-select"
              size="compact"
              width="auto"
              className="sn-html-rev-select"
              options={activeArtifact.versions.map((v) => ({
                value: String(v.revision),
                label: `v${v.revision}${v.revision === latestRevision ? "（最新）" : ""}`,
              }))}
              value={String(activeArtifact.current_revision)}
              onChange={(raw) => {
                const rev = Number(raw)
                void loadArtifactDetail(
                  activeArtifact.id,
                  rev === latestRevision ? null : rev,
                ).catch((err) => {
                  setError(err instanceof Error ? err.message : "加载交互式网页详情失败。")
                })
              }}
            />
          )}

          {isInspectingOldRev && (
            <Button
              variant="secondary"
              size="sm"
              disabled={Boolean(busyMsg)}
              onClick={() => void handleRestoreVersion(activeArtifact.current_revision)}
              data-testid="html-restore-version-btn"
            >
              <RotateCcw size={13} />
              <span>恢复此版本</span>
            </Button>
          )}

          <button
            type="button"
            className={`sn-html-verif-badge is-${verifStatus}`}
            onClick={() => setShowVerifDetails((v) => !v)}
            title="点击查看 Playwright 离线体检报告"
            data-testid="html-verif-badge"
          >
            {verifStatus === "passed" ? (
              <ShieldCheck size={13} />
            ) : verifStatus === "failed" ? (
              <AlertTriangle size={13} />
            ) : (
              <CheckCircle2 size={13} />
            )}
            <span>
              {verifStatus === "passed"
                ? `已体检通过${verif.repair_rounds ? `（自修 ${verif.repair_rounds} 轮）` : ""}`
                : verifStatus === "failed"
                  ? `体检发现 ${verif.issues?.length ?? 1} 项问题`
                  : "未执行体检"}
            </span>
          </button>
        </div></ReaderSlot>

        <div className="sn-html-reader-actions">
          <ReaderSlot group="read"><div className="sn-html-seg" role="tablist" aria-label="网页视图模式">
            <button
              type="button"
              role="tab"
              aria-selected={readerTab === "preview"}
              className={`sn-html-seg-btn${readerTab === "preview" ? " is-active" : ""}`}
              onClick={() => setReaderTab("preview")}
              data-testid="html-tab-preview"
            >
              <Eye size={13} />
              <span>预览</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={readerTab === "source"}
              className={`sn-html-seg-btn${readerTab === "source" ? " is-active" : ""}`}
              onClick={() => setReaderTab("source")}
              data-testid="html-tab-source"
            >
              <Code2 size={13} />
              <span>源码</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={readerTab === "history"}
              className={`sn-html-seg-btn${readerTab === "history" ? " is-active" : ""}`}
              onClick={() => setReaderTab("history")}
              data-testid="html-tab-history"
            >
              <History size={13} />
              <span>版本 ({activeArtifact.versions.length})</span>
            </button>
          </div></ReaderSlot>

          <ReaderSlot group="manage"><Button
            variant="ghost"
            size="sm"
            onClick={event => {if(!event.currentTarget.closest("[data-fusion]:not([data-fusion=desktop])") || window.confirm("重新加载将重置本页的交互进度，继续吗？"))setReloadKey(k=>k+1)}}
            title="重新运行沙箱页面"
          >
            <RotateCcw size={13} />
            <span>重跑</span>
          </Button></ReaderSlot>

          <Button
            variant="ghost"
            size="sm"
            onClick={() => setFullscreen((v) => !v)}
            aria-label={fullscreen?"退出全屏":"全屏"} title={fullscreen?"退出全屏":"进入全屏交互（快捷键 F）"}
            data-testid="html-fullscreen-btn"
          >
            {fullscreen ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
            <span>{fullscreen ? "退出全屏" : "全屏"}</span>
          </Button>

          <ReaderSlot group="manage"><PublishForgeSourceButton
            notebookId={notebookId}
            selection={{
              kind: "interactive_html",
              asset_id: activeArtifact.id,
              revision: activeArtifact.current_revision,
            }}
            onOpenSource={onOpenSource}
            onPublished={(msg) => setNotice(msg)}
          /></ReaderSlot>

          <ReaderSlot group="manage"><WorkspaceLink
            className="sn-btn sn-btn-secondary sn-btn-sm"
            href={getInteractiveHtmlExportUrl(
              notebookId,
              activeArtifact.id,
              activeArtifact.current_revision,
            )}
            download
            data-testid="html-export-btn"
          >
            <Download size={13} />
            <span>导出 HTML</span>
          </WorkspaceLink></ReaderSlot>

          <ReaderSlot group="new"><Button
            variant="ghost"
            size="sm"
            onClick={() => {
              if (onOpenCreate) {
                onOpenCreate()
              } else {
                setCreatingMode(true)
              }
            }}
            title="新建交互式网页"
          >
            <Plus size={13} />
          </Button></ReaderSlot>

          <ReaderSlot group="manage"><ReaderDelete key={activeArtifact.id} title={activeArtifact.title} remove={() => void handleDelete()}>{request=>(
<Button
            variant="ghost"
            size="sm"
            disabled={Boolean(busyMsg)}
            onClick={request}
            title="删除此交互式网页"
          >
            <Trash2 size={13} />
          </Button>
)}</ReaderDelete></ReaderSlot>
        </div>
      </header>

      {/* Optional collapsible Playwright verification report drawer */}
      {showVerifDetails && (
        <div className="sn-html-verif-panel" data-testid="html-verif-panel">
          <div className="sn-html-verif-head">
            <strong>Playwright 离线沙箱体检报告</strong>
            <div style={{ display: "inline-flex", gap: 6 }}>
              <Button
                variant="secondary"
                size="sm"
                disabled={Boolean(busyMsg)}
                onClick={() => void handleReverify()}
              >
                重新体检
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setShowVerifDetails(false)}>
                收起
              </Button>
            </div>
          </div>
          <p className="sn-html-verif-summary">
            {verif.summary || "尚未执行自动浏览器体检。"}
          </p>
          <div className="sn-html-verif-metrics">
            <span>交互测试：{verif.interactions_tested ?? 0} 处（响应 {verif.interactions_changed ?? 0} 处）</span>
            <span>公式错误：{verif.katex_errors ?? 0}</span>
            <span>桌面溢出：{verif.desktop_overflow_px ?? 0}px</span>
            <span>窄屏溢出：{verif.mobile_overflow_px ?? 0}px</span>
            {activeArtifact.libs_inlined.length > 0 && (
              <span>离线内联库：{activeArtifact.libs_inlined.join(" + ")}</span>
            )}
          </div>
          {verif.issues && verif.issues.length > 0 && (
            <ul className="sn-html-verif-issues">
              {verif.issues.map((iss, i) => (
                <li key={i}>{iss}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <ForgeNoticeStack>
        {notice && (
          <ForgeNoticeBanner
            tone="info"
            message={notice}
            onDismiss={() => setNotice(null)}
          />
        )}
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            onDismiss={() => setError(null)}
          />
        )}
      </ForgeNoticeStack>

      <div className="sn-html-reader-body">
        {paneActive && readerTab === "preview" && (
          <HtmlSandboxFrame
            srcUrl={getInteractiveHtmlPreviewUrl(notebookId, activeArtifact.id, {
              revision: activeArtifact.current_revision,
              reloadKey,
            })}
            title={activeArtifact.title}
            reloadKey={reloadKey}
          />
        )}

        {readerTab === "source" && (
          <div className="sn-html-source-pane" data-testid="html-source-pane">
            <div className="sn-html-source-bar">
              <span>
                干净源码（v{activeArtifact.current_revision} · {activeArtifact.current_html.length.toLocaleString()} 字符，不含 Base64 字体噪声）
              </span>
              <Button variant="secondary" size="sm" onClick={() => void handleCopySource()}>
                {copiedSource ? <Check size={13} /> : <Copy size={13} />}
                <span>{copiedSource ? "已复制源码" : "复制源码"}</span>
              </Button>
            </div>
            <div ref={documentPinch} className="sn-html-codemirror-wrap">
              <CodeMirror
                value={activeArtifact.current_html}
                editable={false}
                readOnly
                theme="none"
                extensions={codeExtensions}
                basicSetup={{ lineNumbers: true, foldGutter: true, drawSelection: false }}
                height="100%"
              />
            </div>
          </div>
        )}

        {readerTab === "history" && (
          <div className="sn-html-history-pane" data-testid="html-history-pane">
            {activeArtifact.versions.map((ver) => {
              const isCurrent = ver.revision === activeArtifact.current_revision
              const vStatus = String(ver.verification?.status || "not_run")
              return (
                <div
                  key={ver.id}
                  className={`sn-html-version-card${isCurrent ? " is-current" : ""}`}
                >
                  <div className="sn-html-version-top">
                    <div className="sn-html-version-meta">
                      <strong>v{ver.revision}</strong>
                      {ver.revision === latestRevision && (
                        <span className="sn-forge-badge">最新</span>
                      )}
                      {ver.model && <span className="sn-forge-badge">{ver.model}</span>}
                      <span className={`sn-html-verif-badge is-${vStatus}`}>
                        {vStatus === "passed" ? "已体检" : vStatus === "failed" ? "有告警" : "未体检"}
                      </span>
                    </div>
                    <span className="sn-html-version-time">{formatRevTime(ver.created_at)}</span>
                  </div>
                  <p className="sn-html-version-inst">{ver.instruction || "初始生成"}</p>
                  <div className="sn-html-version-actions">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => {
                        void loadArtifactDetail(
                          activeArtifact.id,
                          ver.revision === latestRevision ? null : ver.revision,
                        ).catch((err) => {
                          setError(err instanceof Error ? err.message : "加载交互式网页详情失败。")
                        })
                        setReaderTab("preview")
                      }}
                    >
                      查看此版本
                    </Button>
                    {ver.revision !== latestRevision && (
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={Boolean(busyMsg)}
                        onClick={() => void handleRestoreVersion(ver.revision)}
                      >
                        <RotateCcw size={12} />
                        <span>恢复为最新</span>
                      </Button>
                    )}
                  </div>
                </div>
              )
            })}
            {artifacts.length > 1 && (
              <div className="sn-html-other-list">
                <h4>本课其他交互式网页</h4>
                <div className="sn-html-other-chips">
                  {artifacts
                    .filter((a) => a.id !== activeArtifact.id)
                    .map((other) => (
                      <button
                        key={other.id}
                        type="button"
                        className="sn-html-chip"
                        onClick={() => {
                          if (onOpenItemInTab) {
                            onOpenItemInTab(other.id, other.title)
                          } else {
                            void loadArtifactDetail(other.id, null).catch((err) => {
                              setError(err instanceof Error ? err.message : "加载交互式网页详情失败。")
                            })
                            setReaderTab("preview")
                          }
                        }}
                      >
                        {other.title} · v{other.current_revision}
                      </button>
                    ))}
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Bottom AI Iterative Refinement Bar */}
      {(!fullscreen || touchReader) && (
        <ReaderSlot group="edit"><footer className="sn-html-refine-bar">
          <ForgeModelPicker preferFastEffort compact disabled={Boolean(busyMsg)} onChange={handleModelChange} />
          <div className="sn-forge-refine-input-row">
            <AutoGrowTextarea
              className="sn-forge-input sn-html-refine-input"
              minRows={1}
              maxRows={4}
              submitOnEnter
              onSubmit={() => {
                if (modelMeta.available && refineText.trim() && !busyMsg) {
                  void handleSubmitRefine()
                }
              }}
              placeholder="输入持续修改指令（如：把滑块步长改为 0.5、增加一组预设案例、补充无谓损失公式推导）…"
              value={refineText}
              onChange={(e) => setRefineText(e.target.value)}
              data-testid="html-refine-input"
            />
            <Button
              variant="default"
              size="sm"
              disabled={!modelMeta.available || !refineText.trim() || Boolean(busyMsg)}
              onClick={() => void handleSubmitRefine()}
              data-testid="html-refine-submit"
            >
              {busyMsg ? <Loader2 size={13} className="sn-spin" /> : <Send size={13} />}
              <span>迭代修改</span>
            </Button>
          </div>
        </footer></ReaderSlot>
      )}
    </div>
  )

  // Keep readerNode in the same React tree position so toggling fullscreen
  // NEVER unmounts/reloads the sandbox iframe (preserving live slider/quiz state).
  // Workspace CSS elevates `.sn-pane-main` via `:has(.sn-html-view.is-fullscreen)`.
  return readerNode
}
