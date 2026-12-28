import { HeaderFold } from "../HeaderFold"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { Choice } from "./../Choice"
import { storage as scopedStorage } from "../../cloud/client"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  BookOpen,
  ChevronDown,
  ChevronUp,
  GripVertical,
  Layers,
  LayoutGrid,
  List,
  Plus,
  Sparkles,
  Wand2,
} from "lucide-react"
import { SafeMarkdownContent } from "../markdown"
import { ForgeModelPicker } from "../forge/ForgeModelPicker"
import { ForgeNoticeBanner, ForgeNoticeStack } from "../forge/ForgeNoticeBanner"
import { ForgeSourcePicker, useForgeSourceSelection } from "../forge/ForgeSourcePicker"
import { SourceChip } from "../forge/SourceChip"
import type { ForgeModelSelection, ForgeTutorAttachment } from "../forge/forgeApi"
import type { ForgeLaunchIntent } from "../forge/forgeLaunchIntent"
import {
  clearCourseMemories,
  deleteCourseMemory,
  fetchCourseMemories,
  fetchNotebookLearningSettings,
  notifyLearningSettingsChanged,
  updateNotebookLearningSettings,
  type CourseMemoryItem,
  type NotebookLearningOverride,
} from "../settings/learningPersonalizationApi"
import {
  ConceptGraphCanvas,
  PRIORITY_TIER_META,
  RADAR_STATE_META,
  type CanvasMode,
} from "./ConceptGraphCanvas"
import { ForgeStudyLauncher } from "./ForgeStudyLauncher"
import {
  createConceptEdge,
  createConceptNode,
  createCourseMemoryFact,
  deleteConceptEdge,
  deleteConceptNode,
  deleteCourseMemoryFact,
  enrichCourseConceptNodes,
  extractCourseLearningProfile,
  previewMemoryExtraction,
  fetchCourseConceptGraph,
  fetchCourseLearningProfile,
  fetchCourseStudyPath,
  generateCourseConceptGraph,
  patchConceptNode,
  patchCourseMemoryFact,
  updateCourseProfileSummary,
  updateCourseStudyPath,
  type ConceptEdgeRelation,
  type ConceptGraphData,
  type ConceptNode,
  type ConceptNodeType,
  type CourseLearningProfile,
  type CourseMemoryFact,
  type EffectivePriorityTier,
  type FactKind,
  type PriorityTier,
  type SelfAssessment,
  type StudyPathData,
  type StudyPathMode,
  type StudyPathStep,
  type StudyPathViewLayout,
} from "./learningProfileApi"
import { formatStudioTimestamp } from "./studioModel"
import "./learning-profile.css"

type WorkbenchTab = "profile" | "graph" | "path"
type FactFilter = "all" | "pinned" | "active" | "resolved"
type AddNodeMode = "ai" | "manual"

const FACT_KIND_LABEL: Record<FactKind, string> = {
  blind_spot: "薄弱盲区",
  misconception: "概念易混",
  boundary_gap: "条件遗漏",
  strength: "表现较稳",
}

const NODE_TYPE_LABEL: Record<ConceptNodeType, string> = {
  memory: "记忆型",
  concept: "概念型",
  procedure: "解题型",
  design: "综合型",
}

const PRIORITY_CHOICES: Array<{ value: PriorityTier; label: string; dotColor?: string }> = [
  { value: "auto", label: "自动" },
  { value: "red", label: "重要紧急", dotColor: PRIORITY_TIER_META.red.dotColor },
  { value: "yellow", label: "重要不紧急", dotColor: PRIORITY_TIER_META.yellow.dotColor },
  { value: "blue", label: "紧急不重要", dotColor: PRIORITY_TIER_META.blue.dotColor },
  { value: "green", label: "不紧急/已稳", dotColor: PRIORITY_TIER_META.green.dotColor },
  { value: "gray", label: "未标注", dotColor: PRIORITY_TIER_META.gray.dotColor },
]

const QUADRANT_KEYS: EffectivePriorityTier[] = ["red", "yellow", "blue", "green"]

type PathCardDensity = "compact" | "detailed"
const PATH_DENSITY_STORAGE_KEY = "examnotebook:study-path-density:v1"
const DEFAULT_DENSITY_BY_LAYOUT: Record<StudyPathViewLayout, PathCardDensity> = {
  quadrant: "compact",
  chapter: "detailed",
  list: "detailed",
}

function loadSavedDensityMap(): Record<StudyPathViewLayout, PathCardDensity> {
  try {
    const raw = scopedStorage("localStorage").getItem(PATH_DENSITY_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_DENSITY_BY_LAYOUT }
    const parsed = JSON.parse(raw) as Partial<Record<StudyPathViewLayout, PathCardDensity>>
    return {
      quadrant: parsed.quadrant === "detailed" ? "detailed" : "compact",
      chapter: parsed.chapter === "compact" ? "compact" : "detailed",
      list: parsed.list === "compact" ? "compact" : "detailed",
    }
  } catch {
    return { ...DEFAULT_DENSITY_BY_LAYOUT }
  }
}

const SELF_ASSESS_CHOICES: Array<{
  value: Exclude<SelfAssessment, "unknown">
  label: string
  shortLabel: string
  color: string
  softBg: string
}> = [
  { value: "confident", label: "我会了", shortLabel: "会", color: "#2563eb", softBg: "rgba(37, 99, 235, 0.11)" },
  { value: "fuzzy", label: "模糊", shortLabel: "模糊", color: "#d97706", softBg: "rgba(217, 119, 6, 0.11)" },
  { value: "weak", label: "不会", shortLabel: "不会", color: "#dc2626", softBg: "rgba(220, 38, 38, 0.11)" },
]

function cleanMemoryTakeaway(raw: string): string {
  return raw
    .replace(/\[diagram:\s*[^\]]*\]/gi, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim()
}

export interface CourseMemoriesViewProps {
  notebookId: string
  notebookTitle: string
  onAskTutor?: (prompt: string, selection?: ForgeTutorAttachment) => void
  onOpenForgeModule?: (itemId: string) => void
  onPracticeWeakPoint?: (knowledgePoint: string) => void
  onLaunchForge?: (intent: Omit<ForgeLaunchIntent, "nonce">) => void
}

export function CourseMemoriesView({
  notebookId,
  notebookTitle,
  onAskTutor,
  onLaunchForge,
}: CourseMemoriesViewProps) {
  const [activeTab, setActiveTab] = useState<WorkbenchTab>("profile")
  const [profile, setProfile] = useState<CourseLearningProfile | null>(null)
  const [graph, setGraph] = useState<ConceptGraphData | null>(null)
  const [studyPath, setStudyPath] = useState<StudyPathData | null>(null)
  const [rawMemories, setRawMemories] = useState<CourseMemoryItem[]>([])
  const [rawOpen, setRawOpen] = useState(false)
  const [rawQuery, setRawQuery] = useState("")
  const [confirmClearRaw, setConfirmClearRaw] = useState(false)
  const [preview, setPreview] = useState<{ recipient: string; revision: string } | null>(null)

  const [loading, setLoading] = useState(true)
  const [busyMessage, setBusyMessage] = useState<string | null>(null)
  const [busyMinimized, setBusyMinimized] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!busyMessage) setBusyMinimized(false)
  }, [busyMessage])

  // Override state for gentle vs deliberate reminder toggle
  const [overrideSnapshot, setOverrideSnapshot] = useState<NotebookLearningOverride | null>(null)
  const [guidanceEnabled, setGuidanceEnabled] = useState(false)
  const [togglingGuidance, setTogglingGuidance] = useState(false)

  // Summary editor state
  const [editingSummary, setEditingSummary] = useState(false)
  const [summaryDraft, setSummaryDraft] = useState("")
  const [summaryBase, setSummaryBase] = useState<string | null>(null)

  // Fact filter & manual add/edit
  const [factFilter, setFactFilter] = useState<FactFilter>("all")
  const [addingFact, setAddingFact] = useState(false)
  const [newFactTopic, setNewFactTopic] = useState("")
  const [newFactText, setNewFactText] = useState("")
  const [newFactKind, setNewFactKind] = useState<FactKind>("blind_spot")
  const [editingFactId, setEditingFactId] = useState<string | null>(null)
  const [editFactText, setEditFactText] = useState("")

  // V2-5.1 Graph generation & AI concept enricher config
  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelMeta, setModelMeta] = useState<{ available: boolean; label: string }>({
    available: true,
    label: "",
  })
  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: { available: boolean; label: string }) => {
      setModelSelection(sel)
      setModelMeta(meta)
    },
    [],
  )

  const [showGeneratePanel, setShowGeneratePanel] = useState(false)
  const [showSourcePicker, setShowSourcePicker] = useState(false)
  const [graphPrompt, setGraphPrompt] = useState("")
  const [maxNodes, setMaxNodes] = useState(16)

  const [showAddNodePanel, setShowAddNodePanel] = useState(false)
  const [addNodeMode, setAddNodeMode] = useState<AddNodeMode>("ai")
  const [aiTitlesInput, setAiTitlesInput] = useState("")
  const [aiEnrichHint, setAiEnrichHint] = useState("")
  const [aiPriorityPreset, setAiPriorityPreset] = useState<PriorityTier>("auto")

  // Manual node creation & editing
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [newNodeTitle, setNewNodeTitle] = useState("")
  const [newNodeType, setNewNodeType] = useState<ConceptNodeType>("concept")
  const [newNodeChapter, setNewNodeChapter] = useState("")
  const [newNodePriority, setNewNodePriority] = useState<PriorityTier>("auto")
  const [newNodePrereqId, setNewNodePrereqId] = useState("")
  const [newNodeSummary, setNewNodeSummary] = useState("")
  const [newNodeAppNotes, setNewNodeAppNotes] = useState("")

  // Drag-and-drop state inside 5-color Quadrant Matrix
  const [draggedNodeId, setDraggedNodeId] = useState<string | null>(null)
  const [dropTargetTier, setDropTargetTier] = useState<EffectivePriorityTier | null>(null)

  const [editingNodeId, setEditingNodeId] = useState<string | null>(null)
  const [editNodeTitle, setEditNodeTitle] = useState("")
  const [editNodeChapter, setEditNodeChapter] = useState("")
  const [editNodeSummary, setEditNodeSummary] = useState("")
  const [editNodeAppNotes, setEditNodeAppNotes] = useState("")

  // Advanced relation editor (inside collapsed accordion)
  const [newEdgeTargetId, setNewEdgeTargetId] = useState("")
  const [newEdgeRelation, setNewEdgeRelation] = useState<ConceptEdgeRelation>("depends_on")
  const [newEdgeNote, setNewEdgeNote] = useState("")

  // Inline 5-color picker popover inside Study Path step cards
  const [colorPickerStepId, setColorPickerStepId] = useState<string | null>(null)
  const [graphCanvasMode, setGraphCanvasMode] = useState<CanvasMode>("graph")
  const [densityByLayout, setDensityByLayout] = useState<
    Record<StudyPathViewLayout, PathCardDensity>
  >(() => loadSavedDensityMap())
  const [expandedStepIds, setExpandedStepIds] = useState<Record<string, boolean>>({})

  const currentLayout: StudyPathViewLayout = studyPath?.view_layout ?? "list"
  const currentDensity: PathCardDensity = densityByLayout[currentLayout] ?? "detailed"

  const handleSetDensity = (density: PathCardDensity) => {
    setDensityByLayout((prev) => {
      const next = { ...prev, [currentLayout]: density }
      try {
        scopedStorage("localStorage").setItem(PATH_DENSITY_STORAGE_KEY, JSON.stringify(next))
      } catch {
        // ignore storage errors
      }
      return next
    })
    if (density === "detailed") {
      setExpandedStepIds({})
    }
  }

  const loadSeqRef = useRef(0)
  const loadAll = useCallback(async () => {
    const seq = ++loadSeqRef.current
    setLoading(true)
    setError(null)
    try {
      const [pRes, gRes, pathRes, settingsRes] = await Promise.all([
        fetchCourseLearningProfile(notebookId),
        fetchCourseConceptGraph(notebookId),
        fetchCourseStudyPath(notebookId),
        fetchNotebookLearningSettings(notebookId).catch(() => null),
      ])
      if (seq !== loadSeqRef.current) return
      setProfile(pRes)
      setGraph(gRes)
      setStudyPath(pathRes)
      if (settingsRes) {
        setOverrideSnapshot(settingsRes.override)
        setGuidanceEnabled(Boolean(settingsRes.effective.deliberate_memory_guidance))
      } else {
        setGuidanceEnabled(Boolean(pRes.deliberate_memory_guidance))
      }
      if (gRes.nodes.length > 0) {
        setSelectedNodeId((prev) =>
          prev && gRes.nodes.some((n) => n.id === prev) ? prev : gRes.nodes[0].id,
        )
      } else {
        setSelectedNodeId(null)
        setShowGeneratePanel(true)
      }
    } catch (err) {
      if (seq !== loadSeqRef.current) return
      setError(err instanceof Error ? err.message : "加载课程学情与路径失败。")
    } finally {
      if (seq === loadSeqRef.current) setLoading(false)
    }
  }, [notebookId])

  useEffect(() => {
    setPreview(null)
    void loadAll()
  }, [loadAll])

  // Lazy-load raw L1 memories when drawer is opened or filtered
  useEffect(() => {
    if (!rawOpen) return
    const controller = new AbortController()
    void fetchCourseMemories(notebookId, rawQuery, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setRawMemories(res)
      })
      .catch(() => {})
    return () => controller.abort()
  }, [notebookId, rawOpen, rawQuery])

  const refreshGraphAndPath = useCallback(async () => {
    const [pRes, gRes, pathRes] = await Promise.all([
      fetchCourseLearningProfile(notebookId),
      fetchCourseConceptGraph(notebookId),
      fetchCourseStudyPath(notebookId),
    ])
    setProfile(pRes)
    setGraph(gRes)
    setStudyPath(pathRes)
    return { pRes, gRes, pathRes }
  }, [notebookId])

  const handleToggleGuidance = async () => {
    if (togglingGuidance) return
    const nextVal = !guidanceEnabled
    setTogglingGuidance(true)
    try {
      const base: NotebookLearningOverride = overrideSnapshot ?? {
        enabled: true,
        teaching_style: null,
        answer_structure: null,
        calc_depth: null,
        pitfall_reminders: null,
        math_style: null,
        visual_preference: null,
        interactive_preference: null,
        flashcards_preference: null,
        quiz_preference: null,
        layout_density: null,
        closing_followup: null,
        forge_default_difficulty: null,
        context_tier: null,
        auto_compact_enabled: null,
        memory_enabled: null,
        deliberate_memory_guidance: null,
        course_instruction: "",
      }
      const updated = await updateNotebookLearningSettings(notebookId, {
        ...base,
        enabled: true,
        deliberate_memory_guidance: nextVal,
      })
      setOverrideSnapshot(updated.override)
      setGuidanceEnabled(Boolean(updated.effective.deliberate_memory_guidance))
      notifyLearningSettingsChanged(notebookId)
      setNotice(
        nextVal
          ? "已切换为「主动巩固」：对话触及旧盲区时可顺手附 1 道 10 秒快检。"
          : "已切换为「温和关联提醒」：仅在相关考点自然提示易混边界，不打断节奏。",
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换提醒力度失败。")
    } finally {
      setTogglingGuidance(false)
    }
  }

  const handleExtractNow = async (revision?: string) => {
    const seq = loadSeqRef.current
    setPreview(null)
    setBusyMessage(revision ? "正在整理本课历史记录并刷新学情简报…" : "正在核对接收方…")
    setError(null)
    setNotice(null)
    try {
      if (!revision) {
        const next = await previewMemoryExtraction(notebookId)
        if (seq === loadSeqRef.current) setPreview(next)
        return
      }
      const res = await extractCourseLearningProfile(notebookId, revision)
      if (seq !== loadSeqRef.current) return
      setProfile(res.profile)
      const [gRes, pathRes] = await Promise.all([
        fetchCourseConceptGraph(notebookId),
        fetchCourseStudyPath(notebookId),
      ])
      if (seq !== loadSeqRef.current) return
      setGraph(gRes)
      setStudyPath(pathRes)
      if (res.skipped_reason) {
        setNotice(res.skipped_reason)
      } else {
        setNotice(
          `整理完成（${res.used_model || "规则汇总"}）：新增 ${res.extracted_count} 条、合并 ${res.merged_count} 条、自动归档 ${res.resolved_count} 条。`,
        )
      }
    } catch (err) {
      if (seq === loadSeqRef.current) setError(err instanceof Error ? err.message : "整理学情失败。")
    } finally {
      setBusyMessage(null)
    }
  }

  const handleSaveSummary = async (lock: boolean) => {
    if (busyMessage || !profile) return
    setNotice(null)
    setBusyMessage("正在保存学情简报…")
    setError(null)
    try {
      const updated = await updateCourseProfileSummary(notebookId, {
        summary_markdown: lock ? summaryDraft : "",
        user_locked: lock,
        base_updated_at: lock ? summaryBase : profile.summary.updated_at,
      })
      setProfile((prev) => (prev ? { ...prev, summary: updated } : prev))
      setEditingSummary(false)
      setNotice(lock ? "已保存并锁定你的学情简报。" : "已恢复自动汇总学情简报。")
    } catch (err) {
      if (err instanceof Error && "status" in err && err.status === 409) {
        try {
          const latest = await fetchCourseLearningProfile(notebookId)
          setProfile(latest)
          setError(lock
            ? "简报已更新，本次未覆盖。请先复制需要保留的草稿，再点取消查看最新版。"
            : "简报已更新，本次未解除锁定，请核对最新版。")
        } catch {
          setError("简报已更新，读取新版失败。本次未覆盖，请稍后重新加载。")
        }
      } else {
        setError(err instanceof Error ? err.message : "保存学情简报失败。")
      }
    } finally {
      setBusyMessage(null)
    }
  }

  const handleCreateFact = async () => {
    if (busyMessage || !newFactTopic.trim() || !newFactText.trim()) return
    setNotice(null)
    setBusyMessage("正在保存盲区记录…")
    setError(null)
    try {
      await createCourseMemoryFact(notebookId, {
        topic: newFactTopic.trim(),
        fact_text: newFactText.trim(),
        fact_kind: newFactKind,
        status: "pinned",
      })
      setNewFactTopic("")
      setNewFactText("")
      setAddingFact(false)
      try {
        await refreshGraphAndPath()
        setNotice("已添加到本课 L2 盲区台账并置顶强化。")
      } catch {
        setError("盲区已保存，学情刷新失败。请重新加载，无需重复添加。")
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加盲区失败。")
    } finally {
      setBusyMessage(null)
    }
  }

  const handlePatchFact = async (
    fact: CourseMemoryFact,
    patch: { status?: "pinned" | "active" | "resolved"; fact_text?: string },
  ) => {
    setError(null)
    try {
      await patchCourseMemoryFact(notebookId, fact.id, patch)
      setEditingFactId(null)
      await refreshGraphAndPath()
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新盲区状态失败。")
    }
  }

  const handleDeleteFact = async (factId: string) => {
    setError(null)
    try {
      await deleteCourseMemoryFact(notebookId, factId)
      await refreshGraphAndPath()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除盲区失败。")
    }
  }

  const handleGenerateGraph = async (replaceExisting: boolean) => {
    setBusyMessage(
      `正在用 ${modelMeta.label || "当前模型"} 根据本课资料${graphPrompt.trim() ? "与划重点要求" : ""}构建概念先修图谱…`,
    )
    setError(null)
    setNotice(null)
    try {
      const chosenSourceIds =
        sources.length > 0 && selectedSourceIds.length > 0 && selectedSourceIds.length < sources.length
          ? selectedSourceIds
          : null
      const res = await generateCourseConceptGraph(notebookId, {
        replace_existing: replaceExisting,
        max_nodes: maxNodes,
        user_prompt: graphPrompt.trim(),
        source_ids: chosenSourceIds,
        provider_kind: modelSelection.provider_kind ?? null,
        provider_id: modelSelection.provider_id ?? null,
        model: modelSelection.model ?? null,
        reasoning_effort: modelSelection.reasoning_effort ?? null,
      })
      setGraph(res.graph)
      const [pRes, pathRes] = await Promise.all([
        fetchCourseLearningProfile(notebookId),
        fetchCourseStudyPath(notebookId),
      ])
      setProfile(pRes)
      setStudyPath(pathRes)
      if (res.graph.nodes.length > 0) {
        setSelectedNodeId(res.graph.nodes[0].id)
      }
      setShowGeneratePanel(false)
      setNotice(
        `已生成概念图谱（${res.used_model || modelMeta.label || "AI"}）：新增 ${res.created_nodes} 个核心概念、${res.created_edges} 条关系边。`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成概念图谱失败。")
    } finally {
      setBusyMessage(null)
    }
  }

  const handleAiEnrichNodes = async () => {
    const rawLines = aiTitlesInput
      .split(/[\n\r,，、;；]+/)
      .map((s) => s.trim())
      .filter(Boolean)
    const uniqueTitles = Array.from(new Set(rawLines)).slice(0, 20)
    if (uniqueTitles.length === 0) return

    setBusyMessage(
      `正在调用 ${modelMeta.label || "AI"} 结合本课资料补全 ${uniqueTitles.length} 个概念并自动建立先修联系…`,
    )
    setError(null)
    setNotice(null)
    try {
      const chosenSourceIds =
        sources.length > 0 && selectedSourceIds.length > 0 && selectedSourceIds.length < sources.length
          ? selectedSourceIds
          : null
      const res = await enrichCourseConceptNodes(notebookId, {
        titles: uniqueTitles,
        user_prompt: aiEnrichHint.trim(),
        source_ids: chosenSourceIds,
        priority_tier: aiPriorityPreset,
        provider_kind: modelSelection.provider_kind ?? null,
        provider_id: modelSelection.provider_id ?? null,
        model: modelSelection.model ?? null,
        reasoning_effort: modelSelection.reasoning_effort ?? null,
      })
      setGraph(res.graph)
      const [pRes, pathRes] = await Promise.all([
        fetchCourseLearningProfile(notebookId),
        fetchCourseStudyPath(notebookId),
      ])
      setProfile(pRes)
      setStudyPath(pathRes)
      const newest = res.graph.nodes.find((n) =>
        uniqueTitles.some((t) => n.title.toLowerCase() === t.toLowerCase()),
      )
      if (newest) setSelectedNodeId(newest.id)
      setAiTitlesInput("")
      setAiEnrichHint("")
      setShowAddNodePanel(false)
      setNotice(
        `AI 已补全入图（${res.used_model || modelMeta.label || "AI"}）：新增 ${res.created_nodes} 个概念、建立 ${res.created_edges} 条先修/对比联系。`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "AI 自动补全概念失败。")
    } finally {
      setBusyMessage(null)
    }
  }

  const handleCreateNode = async () => {
    if (busyMessage || !newNodeTitle.trim()) return
    setNotice(null)
    setBusyMessage("正在添加概念节点…")
    setError(null)
    try {
      const created = await createConceptNode(notebookId, {
        title: newNodeTitle.trim(),
        prerequisite_id: newNodePrereqId || undefined,
        node_type: newNodeType,
        chapter_label: newNodeChapter.trim(),
        priority_tier: newNodePriority,
        summary: newNodeSummary.trim(),
        applicability_notes: newNodeAppNotes.trim(),
      })
      setNewNodeTitle("")
      setNewNodeChapter("")
      setNewNodePriority("auto")
      setNewNodePrereqId("")
      setNewNodeSummary("")
      setNewNodeAppNotes("")
      setShowAddNodePanel(false)
      try {
        await refreshGraphAndPath()
      } catch {
        setError("概念已保存，图谱刷新失败。请刷新页面查看，无需重复添加。")
        return
      }
      setSelectedNodeId(created.id)
      setNotice(`已添加概念「${created.title}」并同步至图谱与复习路径。`)
    } catch (err) {
      const detail = err instanceof Error ? err.message : "新建概念节点失败。"
      setError(detail)
      if (newNodePrereqId) {
        try {
          setGraph(await fetchCourseConceptGraph(notebookId))
        } catch {
          setError(detail + " 图谱刷新失败，请稍后重试。")
        }
      }
    } finally {
      setBusyMessage(null)
    }
  }

  const handleSaveNodeEdits = async (node: ConceptNode) => {
    if (!editNodeTitle.trim()) return
    setError(null)
    try {
      await patchConceptNode(notebookId, node.id, {
        title: editNodeTitle.trim(),
        chapter_label: editNodeChapter.trim(),
        summary: editNodeSummary.trim(),
        applicability_notes: editNodeAppNotes.trim(),
      })
      setEditingNodeId(null)
      await refreshGraphAndPath()
      setNotice(`已更新概念「${editNodeTitle.trim()}」。`)
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新概念内容失败。")
    }
  }

  const handleChangeNodePriority = async (nodeId: string, tier: PriorityTier) => {
    setError(null)
    setColorPickerStepId(null)
    try {
      await patchConceptNode(notebookId, nodeId, { priority_tier: tier })
      await refreshGraphAndPath()
    } catch (err) {
      setError(err instanceof Error ? err.message : "调整优先级色标失败。")
    }
  }

  const handleAddEdge = async (fromId: string) => {
    if (!newEdgeTargetId || newEdgeTargetId === fromId) return
    setError(null)
    try {
      await createConceptEdge(notebookId, {
        from_node_id: fromId,
        to_node_id: newEdgeTargetId,
        relation: newEdgeRelation,
        note: newEdgeNote.trim(),
      })
      setNewEdgeTargetId("")
      setNewEdgeNote("")
      await refreshGraphAndPath()
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加概念关系失败。")
    }
  }

  const handleDeleteEdge = async (edgeId: string) => {
    setError(null)
    try {
      await deleteConceptEdge(notebookId, edgeId)
      await refreshGraphAndPath()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除关系边失败。")
    }
  }

  const handleSelfAssess = async (
    nodeId: string,
    target: Exclude<SelfAssessment, "unknown">,
    current: SelfAssessment,
  ) => {
    setError(null)
    const nextVal: SelfAssessment = current === target ? "unknown" : target
    try {
      await patchConceptNode(notebookId, nodeId, { self_assessment: nextVal })
      await refreshGraphAndPath()
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新自评状态失败。")
    }
  }

  const handleDeleteNode = async (nodeId: string) => {
    setError(null)
    try {
      await deleteConceptNode(notebookId, nodeId)
      const { gRes } = await refreshGraphAndPath()
      if (selectedNodeId === nodeId) {
        setSelectedNodeId(gRes.nodes[0]?.id ?? null)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除概念节点失败。")
    }
  }

  const handlePathUpdate = async (
    patch: Parameters<typeof updateCourseStudyPath>[1],
  ) => {
    setError(null)
    try {
      const updated = await updateCourseStudyPath(notebookId, patch)
      setStudyPath(updated)
      const [pRes, gRes] = await Promise.all([
        fetchCourseLearningProfile(notebookId),
        fetchCourseConceptGraph(notebookId),
      ])
      setProfile(pRes)
      setGraph(gRes)
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新复习路径失败。")
    }
  }

  const jumpToChapterPath = async () => {
    setActiveTab("path")
    if (studyPath && (studyPath.mode !== "chapter" || studyPath.view_layout !== "chapter")) {
      await handlePathUpdate({ mode: "chapter", view_layout: "chapter" })
    }
  }

  const filteredFacts = useMemo(() => {
    const all = profile?.facts ?? []
    if (factFilter === "all") return all
    return all.filter((f) => f.status === factFilter)
  }, [profile?.facts, factFilter])

  const activeFactCount = useMemo(
    () => (profile?.facts ?? []).filter((f) => f.status !== "resolved").length,
    [profile?.facts],
  )

  const nodeById = useMemo(
    () => new Map((graph?.nodes ?? []).map((n) => [n.id, n])),
    [graph?.nodes],
  )

  const selectedNode = selectedNodeId ? nodeById.get(selectedNodeId) ?? null : null
  const selectedNodeEdges = useMemo(() => {
    if (!selectedNode || !graph) return []
    return graph.edges.filter(
      (e) => e.from_node_id === selectedNode.id || e.to_node_id === selectedNode.id,
    )
  }, [selectedNode, graph])

  const selectedNodeDownstreamIds = useMemo(() => {
    if (!selectedNode || !graph) return []
    const ids = new Set<string>()
    for (const e of graph.edges) {
      if ((e.relation === "depends_on" || e.relation === "extends") && e.to_node_id === selectedNode.id) {
        ids.add(e.from_node_id)
      }
    }
    return Array.from(ids)
  }, [selectedNode, graph])

  const selectedNodeContrastIds = useMemo(() => {
    if (!selectedNode || !graph) return []
    const ids = new Set<string>(selectedNode.contrast_ids)
    for (const e of graph.edges) {
      if (e.relation === "contrasts_with") {
        if (e.from_node_id === selectedNode.id) ids.add(e.to_node_id)
        if (e.to_node_id === selectedNode.id) ids.add(e.from_node_id)
      }
    }
    return Array.from(ids)
  }, [selectedNode, graph])

  const groupedStepsByChapter = useMemo(() => {
    const steps = studyPath?.steps ?? []
    const map = new Map<string, { order: number; label: string; steps: StudyPathStep[] }>()
    for (const s of steps) {
      const label = s.chapter_label.trim() || "综合核心考点"
      const order = s.chapter_label.trim() ? s.chapter_order : 999
      const key = `${order}::${label}`
      const group = map.get(key) ?? { order, label, steps: [] }
      group.steps.push(s)
      map.set(key, group)
    }
    return Array.from(map.values()).sort(
      (a, b) => a.order - b.order || a.label.localeCompare(b.label),
    )
  }, [studyPath?.steps])

  const stepsByQuadrant = useMemo(() => {
    const buckets: Record<EffectivePriorityTier, StudyPathStep[]> = {
      red: [],
      yellow: [],
      blue: [],
      green: [],
      gray: [],
    }
    for (const step of studyPath?.steps ?? []) {
      const tier = step.effective_priority_tier ?? "gray"
      buckets[tier].push(step)
    }
    return buckets
  }, [studyPath?.steps])

  const openGeneratorDrawer = () => {
    setShowAddNodePanel(false)
    setShowGeneratePanel((v) => !v)
  }

  const openAddNodeDrawer = () => {
    setShowGeneratePanel(false)
    setShowAddNodePanel((v) => !v)
  }

  const renderAddNodeDrawer = () => (
    <section className="sn-lp-config-drawer" data-testid="v25-add-node-drawer">
      <div className="sn-lp-card-head">
        <div className="sn-kg-mode-seg" role="group" aria-label="添加概念方式">
          <button
            type="button"
            className={`sn-kg-seg-btn${addNodeMode === "ai" ? " is-active" : ""}`}
            onClick={() => setAddNodeMode("ai")}
            data-testid="v25-add-mode-ai"
          >
            <Wand2 size={13} aria-hidden="true" />
            <span>AI 结合本课资料补全并归位（推荐）</span>
          </button>
          <button
            type="button"
            className={`sn-kg-seg-btn${addNodeMode === "manual" ? " is-active" : ""}`}
            onClick={() => setAddNodeMode("manual")}
            data-testid="v25-add-mode-manual"
          >
            <span>手写概念 / 任务卡片</span>
          </button>
        </div>
        <button
          type="button"
          className="sn-btn sn-btn-ghost sn-btn-sm"
          onClick={() => setShowAddNodePanel(false)}
        >
          收起
        </button>
      </div>

      {addNodeMode === "ai" ? (
        <>
          <ForgeModelPicker
            compact
            disabled={Boolean(busyMessage)}
            onChange={handleModelChange}
          />
          <div className="sn-lp-field-block">
            <label className="sn-lp-field-label" htmlFor="v25-ai-titles">
              只需输入概念名或考点名（支持换行/逗号批量粘贴，AI 会自动补全内容并挂入现有图谱对应章节与前后关系）
            </label>
            <textarea
              id="v25-ai-titles"
              className="sn-lp-textarea"
              placeholder={"例如：\n布莱克-斯科尔斯期权定价公式\n看涨看跌期权平价关系\nDelta 对冲"}
              value={aiTitlesInput}
              onChange={(e) => setAiTitlesInput(e.target.value)}
              data-testid="v25-ai-titles-input"
            />
          </div>
          <div className="sn-lp-form-row">
            <AutoGrowTextarea
              className="sn-lp-input"
              minRows={1}
              maxRows={4}
              placeholder="补充要求（可选，如：第 4 章必考大题，请重点写明前提假设）"
              value={aiEnrichHint}
              onChange={(e) => setAiEnrichHint(e.target.value)}
            />
            <Choice
              className="sn-lp-select"
              value={aiPriorityPreset}
              onChange={(e) => setAiPriorityPreset(e.target.value as PriorityTier)}
              aria-label="初始优先级色标"
            >
              <option value="auto">色标：AI 自动判断</option>
              <option value="red">🔴 标红（重要且紧急）</option>
              <option value="yellow">🟡 标黄（重要不紧急）</option>
              <option value="blue">🔵 标蓝（紧急不重要）</option>
              <option value="green">🟢 标绿（不紧急/已稳）</option>
              <option value="gray">⚪ 标灰（未标注/其他）</option>
            </Choice>
            <button
              type="button"
              className="sn-btn sn-btn-primary sn-btn-sm"
              disabled={!aiTitlesInput.trim() || Boolean(busyMessage) || !modelMeta.available}
              onClick={() => void handleAiEnrichNodes()}
              data-testid="v25-ai-enrich-submit"
            >
              <Wand2 size={13} aria-hidden="true" />
              <span>AI 补全并入图</span>
            </button>
          </div>
        </>
      ) : (
        <>
          <div className="sn-lp-form-row">
            <AutoGrowTextarea
              className="sn-lp-input"
              minRows={1}
              maxRows={2}
              allowNewlines={false}
              placeholder="概念或复习任务名称（如：相似对角化 / 期权平价公式）"
              disabled={Boolean(busyMessage)}
              value={newNodeTitle}
              onChange={(e) => setNewNodeTitle(e.target.value)}
              data-testid="v25-manual-node-title"
            />
            <input
              type="text"
              className="sn-lp-input"
              style={{ flex: "0 1 170px" }}
              placeholder="所属章节（如：第 3 章）"
              disabled={Boolean(busyMessage)}
              value={newNodeChapter}
              onChange={(e) => setNewNodeChapter(e.target.value)}
            />
            <Choice
              className="sn-lp-select"
              disabled={Boolean(busyMessage)}
              value={newNodeType}
              onChange={(e) => setNewNodeType(e.target.value as ConceptNodeType)}
            >
              <option value="concept">概念型</option>
              <option value="procedure">解题型</option>
              <option value="memory">记忆型</option>
              <option value="design">综合型</option>
            </Choice>
            <Choice
              className="sn-lp-select"
              disabled={Boolean(busyMessage)}
              value={newNodePriority}
              onChange={(e) => setNewNodePriority(e.target.value as PriorityTier)}
            >
              {PRIORITY_CHOICES.map((c) => (
                <option key={c.value} value={c.value}>
                  色标：{c.label}
                </option>
              ))}
            </Choice>
          </div>
          {graph && (graph.nodes.length > 0 || newNodePrereqId) && (
            <div className="sn-lp-form-row">
              <span className="sn-lp-subtitle">挂入图谱前置（可选）：</span>
              <Choice
                className="sn-lp-select"
                disabled={Boolean(busyMessage)}
                value={newNodePrereqId}
                onChange={(e) => setNewNodePrereqId(e.target.value)}
              >
                <option value="">暂不指定先修前置（独立节点）</option>
                {newNodePrereqId && !graph.nodes.some(n => n.id === newNodePrereqId) && (
                  <option disabled value={newNodePrereqId}>原先修已失效，请重新选择</option>
                )}
                {graph.nodes.map((n) => (
                  <option key={n.id} value={n.id}>
                    先学「{n.title}」再学此项
                  </option>
                ))}
              </Choice>
            </div>
          )}
          <AutoGrowTextarea
            className="sn-lp-input"
            minRows={2}
            maxRows={4}
            placeholder="核心说明（可选，支持 $LaTeX$ 公式）"
            disabled={Boolean(busyMessage)}
            value={newNodeSummary}
            onChange={(e) => setNewNodeSummary(e.target.value)}
          />
          <AutoGrowTextarea
            className="sn-lp-input"
            minRows={1}
            maxRows={4}
            placeholder="适用条件 / 易混边界（可选）"
            disabled={Boolean(busyMessage)}
            value={newNodeAppNotes}
            onChange={(e) => setNewNodeAppNotes(e.target.value)}
          />
          <div className="sn-lp-form-row">
            <button
              type="button"
              className="sn-btn sn-btn-primary sn-btn-sm"
              disabled={Boolean(busyMessage) || !newNodeTitle.trim() ||
                Boolean(newNodePrereqId && !graph?.nodes.some(n => n.id === newNodePrereqId))}
              onClick={() => void handleCreateNode()}
              data-testid="v25-manual-node-submit"
            >
              添加到图谱与路径
            </button>
          </div>
        </>
      )}
    </section>
  )

  const renderStepCard = (
    step: StudyPathStep,
    opts?: {
      compact?: boolean
      hideChapterPill?: boolean
      draggableInQuadrant?: boolean
    },
  ) => {
    const tier = PRIORITY_TIER_META[step.effective_priority_tier] ?? PRIORITY_TIER_META.gray
    const rState = step.radar_state ?? "untested"
    const rMeta = RADAR_STATE_META[rState]
    const pickerOpen = colorPickerStepId === step.node_id
    const isCompactDensity = currentDensity === "compact"
    const isIndividuallyExpanded = Boolean(expandedStepIds[step.node_id])
    const showCompactRow = isCompactDensity && !isIndividuallyExpanded

    const toggleExpand = () => {
      setExpandedStepIds((prev) => ({ ...prev, [step.node_id]: !prev[step.node_id] }))
    }

    const dragProps = opts?.draggableInQuadrant
      ? {
          draggable: true,
          onDragStart: (e: React.DragEvent<HTMLDivElement>) => {
            setDraggedNodeId(step.node_id)
            e.dataTransfer.effectAllowed = "move"
            e.dataTransfer.setData("text/plain", step.node_id)
          },
          onDragEnd: () => {
            setDraggedNodeId(null)
            setDropTargetTier(null)
          },
        }
      : {}

    if (showCompactRow) {
      const isQuadrantCompact = Boolean(opts?.draggableInQuadrant)
      return (
        <div
          key={step.node_id}
          {...dragProps}
          className={`sn-lp-step-card is-compact-row${isQuadrantCompact ? " is-quadrant-compact is-draggable" : ""}${step.stage === "completed" ? " is-completed" : ""}${draggedNodeId === step.node_id ? " is-dragging" : ""}`}
          style={{ borderLeftColor: tier.dotColor }}
          onClick={(e) => {
            if ((e.target as HTMLElement).closest("button, select, input, .sn-lp-launcher-wrap")) return
            toggleExpand()
          }}
          data-testid={`study-step-${step.node_id}`}
        >
          <div className="sn-lp-step-compact-bar">
            <div className="sn-lp-step-compact-left">
              {isQuadrantCompact && (
                <span
                  className="sn-lp-drag-handle"
                  title="可拖拽至其他象限快速修改优先级"
                  aria-hidden="true"
                >
                  <GripVertical size={13} />
                </span>
              )}
              {!isQuadrantCompact && (
                <button
                  type="button"
                  className="sn-lp-color-dot-btn"
                  style={{ background: tier.softBg, borderColor: tier.borderColor }}
                  onClick={() => setColorPickerStepId(pickerOpen ? null : step.node_id)}
                  title={`重要度：${tier.label}（点击切换颜色）`}
                  data-testid={`step-priority-btn-${step.node_id}`}
                >
                  <span className="sn-kg-priority-dot" style={{ background: tier.dotColor }} />
                  <ChevronDown size={10} style={{ color: tier.dotColor }} aria-hidden="true" />
                </button>
              )}
              <strong
                className={`sn-lp-step-title ${isQuadrantCompact ? "is-quadrant-title" : "is-truncate"}`}
                title={`${step.title}${step.chapter_label ? `（${step.chapter_label}）` : ""}`}
              >
                {step.title}
              </strong>
              {!isQuadrantCompact && !opts?.hideChapterPill && step.chapter_label && (
                <span className="sn-lp-pill is-compact-ch" title={step.chapter_label}>
                  {step.chapter_label}
                </span>
              )}
            </div>

            <div className="sn-lp-step-compact-right">
              <span
                className={`sn-radar-badge is-compact${isQuadrantCompact ? " is-quadrant-status" : ""}`}
                style={{
                  color: rMeta.color,
                  background: rMeta.softBg,
                  borderColor: rMeta.borderColor,
                }}
                title={`${rMeta.label} · ${step.radar_evidence}`}
              >
                <span className="sn-kg-radar-dot" style={{ background: rMeta.color }} />
                <span>{rMeta.shortLabel}</span>
              </span>
              {step.stage !== "skipped" && (
                <span className={isQuadrantCompact ? "sn-lp-compact-hover-study" : undefined}>
                  <ForgeStudyLauncher
                    notebookId={notebookId}
                    topic={step.title}
                    chapterLabel={step.chapter_label}
                    nodeType={step.node_type}
                    pace={studyPath?.pace ?? "probe_first"}
                    mistakeCount={step.mistake_count}
                    dueFlashcardCount={step.due_flashcard_count}
                    compactOnly
                    triggerLabel="研习"
                    onLaunchForge={onLaunchForge}
                    onAskTutor={onAskTutor}
                  />
                </span>
              )}
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm sn-lp-expand-btn"
                onClick={toggleExpand}
                title="展开详情与快速自评"
                aria-label="展开卡片详情"
                data-testid={`step-expand-btn-${step.node_id}`}
              >
                <ChevronDown size={13} />
              </button>
            </div>
          </div>

          {!isQuadrantCompact && pickerOpen && (
            <div className="sn-lp-color-dots" role="group" aria-label="切换四象限色标">
              <span className="sn-lp-subtitle">切换重要度：</span>
              {PRIORITY_CHOICES.map((ch) => (
                <button
                  key={ch.value}
                  type="button"
                  className={`sn-lp-color-chip${step.priority_tier === ch.value ? " is-active" : ""}`}
                  onClick={() => void handleChangeNodePriority(step.node_id, ch.value)}
                  data-testid={`step-priority-pick-${step.node_id}-${ch.value}`}
                >
                  {ch.dotColor && (
                    <span className="sn-kg-priority-dot" style={{ background: ch.dotColor }} />
                  )}
                  <span>{ch.label}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )
    }

    const stageLabel =
      step.stage === "today"
        ? "今日重点"
        : step.stage === "upcoming"
          ? "后续队列"
          : step.stage === "completed"
            ? rState === "verified"
              ? "实测稳固"
              : "已降噪"
            : step.stage === "deferred"
              ? "已延后"
              : "已跳过"

    return (
      <div
        key={step.node_id}
        {...dragProps}
        className={`sn-lp-step-card${opts?.compact ? " is-compact" : ""}${opts?.draggableInQuadrant ? " is-draggable" : ""}${step.stage === "completed" ? " is-completed" : ""}${draggedNodeId === step.node_id ? " is-dragging" : ""}`}
        style={{ borderLeftColor: tier.dotColor }}
        data-testid={`study-step-${step.node_id}`}
      >
        <div className="sn-lp-fact-top">
          <div className="sn-lp-fact-badges">
            {opts?.draggableInQuadrant && (
              <span
                className="sn-lp-drag-handle"
                title="可拖拽至其他象限快速修改优先级"
                aria-hidden="true"
              >
                <GripVertical size={13} />
              </span>
            )}
            <button
              type="button"
              className="sn-lp-color-badge"
              style={{
                background: tier.softBg,
                color: tier.dotColor,
                borderColor: tier.borderColor,
              }}
              onClick={() => setColorPickerStepId(pickerOpen ? null : step.node_id)}
              title={`重要度：${tier.label}（点击切换四象限颜色）`}
              data-testid={`step-priority-btn-${step.node_id}`}
            >
              <span className="sn-kg-priority-dot" style={{ background: tier.dotColor }} />
              <span>{tier.shortLabel}</span>
              <ChevronDown size={11} aria-hidden="true" />
            </button>
            <strong className="sn-lp-step-title">{step.title}</strong>
            {!opts?.hideChapterPill && step.chapter_label && (
              <span className="sn-lp-pill">{step.chapter_label}</span>
            )}
            <span className="sn-lp-pill">{NODE_TYPE_LABEL[step.node_type]}</span>
            {!opts?.compact && (
              <span className={`sn-lp-pill ${step.stage === "completed" ? "is-good" : ""}`}>
                {stageLabel}
              </span>
            )}
            <span
              className="sn-radar-badge"
              style={{
                color: rMeta.color,
                background: rMeta.softBg,
                borderColor: rMeta.borderColor,
              }}
              title={rMeta.hint}
            >
              <span className="sn-kg-radar-dot" style={{ background: rMeta.color }} />
              <span>{step.radar_evidence || rMeta.label}</span>
            </span>
          </div>

          <div className="sn-lp-fact-actions">
            <div className="sn-self-assess-bar is-inline" role="group" aria-label="快速自评">
              {SELF_ASSESS_CHOICES.map((ch) => {
                const active = step.self_assessment === ch.value
                return (
                  <button
                    key={ch.value}
                    type="button"
                    className={`sn-self-assess-btn${active ? " is-active" : ""}`}
                    style={
                      active
                        ? { color: ch.color, background: ch.softBg, borderColor: ch.color }
                        : undefined
                    }
                    onClick={() =>
                      void handleSelfAssess(step.node_id, ch.value, step.self_assessment)
                    }
                    title={active ? `再次点击清除「${ch.label}」自评` : `自评为「${ch.label}」`}
                    data-testid={`step-assess-${step.node_id}-${ch.value}`}
                  >
                    {ch.shortLabel}
                  </button>
                )
              })}
            </div>
            {step.stage === "today" && (
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm"
                onClick={() =>
                  void handlePathUpdate({ node_action: "defer", node_id: step.node_id })
                }
              >
                延后
              </button>
            )}
            {step.stage !== "skipped" ? (
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm"
                onClick={() =>
                  void handlePathUpdate({ node_action: "skip", node_id: step.node_id })
                }
              >
                跳过
              </button>
            ) : (
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm"
                onClick={() =>
                  void handlePathUpdate({ node_action: "reset", node_id: step.node_id })
                }
              >
                恢复
              </button>
            )}
            {isCompactDensity && (
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm sn-lp-expand-btn"
                onClick={toggleExpand}
                title="收起为精简行"
                aria-label="收起卡片"
              >
                <ChevronUp size={13} />
              </button>
            )}
          </div>
        </div>

        {pickerOpen && (
          <div className="sn-lp-color-dots" role="group" aria-label="切换四象限色标">
            <span className="sn-lp-subtitle">切换重要度：</span>
            {PRIORITY_CHOICES.map((ch) => (
              <button
                key={ch.value}
                type="button"
                className={`sn-lp-color-chip${step.priority_tier === ch.value ? " is-active" : ""}`}
                onClick={() => void handleChangeNodePriority(step.node_id, ch.value)}
                data-testid={`step-priority-pick-${step.node_id}-${ch.value}`}
              >
                {ch.dotColor && (
                  <span className="sn-kg-priority-dot" style={{ background: ch.dotColor }} />
                )}
                <span>{ch.label}</span>
              </button>
            ))}
          </div>
        )}

        <div className="sn-lp-subtitle">{step.reason}</div>

        {step.prerequisite_alert && (
          <div className="sn-lp-banner is-warn">
            <span>{step.prerequisite_alert.message}</span>
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-sm"
              onClick={() => {
                setSelectedNodeId(step.prerequisite_alert!.prerequisite_id)
                setActiveTab("graph")
              }}
            >
              看先修概念 →
            </button>
          </div>
        )}

        {step.stage !== "skipped" && (
          <div className="sn-lp-step-actions">
            <ForgeStudyLauncher
              notebookId={notebookId}
              topic={step.title}
              chapterLabel={step.chapter_label}
              nodeType={step.node_type}
              pace={studyPath?.pace ?? "probe_first"}
              mistakeCount={step.mistake_count}
              dueFlashcardCount={step.due_flashcard_count}
              onLaunchForge={onLaunchForge}
              onAskTutor={onAskTutor}
            />
          </div>
        )}
      </div>
    )
  }

  return (
    <article
      className="sn-studio-view"
      aria-label="课程学情与路径"
      data-testid="course-memories-view"
    >
      <div className="sn-lp-shell">
        <header className="sn-lp-header">
          <div className="sn-lp-title-wrap">
            <div className="sn-lp-title-row">
              <h2 className="sn-lp-title">{notebookTitle} · 学情与路径</h2>
              {profile?.days_until_exam != null && profile.days_until_exam >= 0 && (
                <span
                  className={`sn-lp-countdown-pill${profile.days_until_exam <= 14 ? " is-urgent" : ""}`}
                >
                  距离考试 {profile.days_until_exam} 天
                </span>
              )}
              {busyMessage && busyMinimized && (
                <button
                  type="button"
                  className="sn-lp-countdown-pill"
                  onClick={() => setBusyMinimized(false)}
                  title="展开后台任务提示"
                  data-testid="v25-busy-minimized-pill"
                >
                  后台运行中…
                </button>
              )}
            </div>
            <p className="sn-lp-subtitle">
              章节进度与盲区诊断 · 交互式概念图谱与思维导图 · 红黄蓝绿灰四象限与 Forge 联动研习
            </p>
          </div>
          <div className="sn-lp-header-actions">
            <HeaderFold surface="profile" />
            <button
              type="button"
              className={`sn-btn sn-btn-sm ${guidanceEnabled ? "sn-btn-primary" : "sn-btn-secondary"}`}
              disabled={togglingGuidance}
              onClick={() => void handleToggleGuidance()}
              data-testid="v25-guidance-mode-toggle"
              title="切换主对话遇到旧盲区时的默认提醒力度"
            >
              {guidanceEnabled ? "主动巩固（附 10 秒快检）" : "温和关联提醒（默认）"}
            </button>
            <button
              type="button"
              className="sn-btn sn-btn-primary sn-btn-sm"
              disabled={Boolean(busyMessage)}
              onClick={() => void handleExtractNow()}
              data-testid="v25-extract-now-btn"
            >
              立即整理本课学情
            </button>
          </div>
        </header>

        {preview && (
          <section className="sn-lp-banner is-warn" aria-label="确认整理本课历史" style={{ overflowWrap: "anywhere" }}>
            <strong>将本课历史发送给 {preview.recipient}？</strong>
            <span>本次从最近 40 条完整消息中选取最多 16 轮问答片段，另含最多 10 道错题（含错因和笔记）及 20 条活跃或置顶学情。可能包括关闭期间、其他模型平台和已整理过的记录。</span>
            <button type="button" className="sn-btn sn-btn-sm" onClick={() => setPreview(null)}>取消</button>
            <button type="button" className="sn-btn sn-btn-sm sn-btn-primary" disabled={Boolean(busyMessage)}
              onClick={() => void handleExtractNow(preview.revision)}>确认发送并整理</button>
          </section>
        )}
        <nav className="sn-lp-tabs" role="tablist" aria-label="学情与路径视图切换">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "profile"}
            className={`sn-lp-tab-btn${activeTab === "profile" ? " is-active" : ""}`}
            onClick={() => setActiveTab("profile")}
            data-testid="v25-tab-profile"
          >
            学情简报与盲区
            <span className="sn-lp-tab-badge">{activeFactCount}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "graph"}
            className={`sn-lp-tab-btn${activeTab === "graph" ? " is-active" : ""}`}
            onClick={() => setActiveTab("graph")}
            data-testid="v25-tab-graph"
          >
            概念先修图谱
            <span className="sn-lp-tab-badge">{graph?.nodes.length ?? 0}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "path"}
            className={`sn-lp-tab-btn${activeTab === "path" ? " is-active" : ""}`}
            onClick={() => setActiveTab("path")}
            data-testid="v25-tab-path"
          >
            冲刺与复习路径
            <span className="sn-lp-tab-badge">
              {studyPath?.steps.filter((s) => s.stage !== "completed" && s.stage !== "skipped").length ?? 0}
            </span>
          </button>
        </nav>

        <ForgeNoticeStack>
          {busyMessage && !busyMinimized && (
            <ForgeNoticeBanner
              tone="info"
              autoDismissMs={0}
              message={busyMessage}
              dismissLabel="收起，后台运行"
              action={
                <button
                  type="button"
                  className="sn-btn sn-btn-ghost sn-btn-sm"
                  onClick={() => setBusyMinimized(true)}
                  data-testid="v25-busy-minimize-btn"
                >
                  后台运行
                </button>
              }
              onDismiss={() => setBusyMinimized(true)}
              testId="v25-busy-banner"
            />
          )}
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
              action={
                <button
                  type="button"
                  className="sn-btn sn-btn-ghost sn-btn-sm"
                  disabled={loading || Boolean(busyMessage)}
                  onClick={() => void loadAll()}
                >
                  重新加载
                </button>
              }
              onDismiss={() => setError(null)}
            />
          )}
        </ForgeNoticeStack>

        {loading && !profile ? (
          <div className="sn-lp-empty">
            <p>正在加载课程学情与知识图谱…</p>
          </div>
        ) : null}

        {/* ==================== TAB 1: L3 SUMMARY + CHAPTER PROGRESS + MASTERY + L2 BLIND SPOTS ==================== */}
        {!loading && profile && activeTab === "profile" && (
          <>
            {!profile.auto_extract_eligible && profile.auto_extract_skip_reason && (
              <div className="sn-lp-banner is-warn">
                <span>自动提炼保护：{profile.auto_extract_skip_reason}</span>
              </div>
            )}

            {/* First-screen CTA when concept graph hasn't been created yet */}
            {graph && graph.nodes.length === 0 && (
              <section className="sn-lp-cta-banner" data-testid="v25-empty-graph-cta">
                <div>
                  <strong>还没建立本课概念图谱与复习路径</strong>
                  <p className="sn-lp-subtitle">
                    可指定 AI 模型与推理档位、粘贴老师划重点/考纲要求，一次性生成交互式先修图谱、按章节进度和四象限冲刺清单。
                  </p>
                </div>
                <button
                  type="button"
                  className="sn-btn sn-btn-primary sn-btn-sm"
                  onClick={() => {
                    setShowGeneratePanel(true)
                    setShowAddNodePanel(false)
                    setActiveTab("graph")
                  }}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  <span>去生成概念图谱 →</span>
                </button>
              </section>
            )}

            {/* NotebookLM-style Chapter Radar Progress Section */}
            {profile.chapter_progress && profile.chapter_progress.length > 0 && (
              <section className="sn-lp-card" aria-label="按章节排雷进度" data-testid="v25-chapter-progress">
                <div className="sn-lp-card-head">
                  <h3 className="sn-lp-card-title">
                    <BookOpen size={15} aria-hidden="true" />
                    <span>按章节排雷进度</span>
                  </h3>
                  <div className="sn-lp-fact-actions">
                    <button
                      type="button"
                      className="sn-btn sn-btn-ghost sn-btn-sm"
                      onClick={() => {
                        setGraphCanvasMode("heatmap")
                        setActiveTab("graph")
                      }}
                      data-testid="v25-open-heatmap-btn"
                    >
                      章节排雷热力表 →
                    </button>
                    <button
                      type="button"
                      className="sn-btn sn-btn-secondary sn-btn-sm"
                      onClick={() => void jumpToChapterPath()}
                    >
                      按章节顺推复习 →
                    </button>
                  </div>
                </div>
                <div className="sn-lp-chapter-progress-grid">
                  {profile.chapter_progress.map((ch) => {
                    const total = Math.max(1, ch.total_nodes)
                    const verifiedW = (ch.verified_count / total) * 100
                    const selfW = (ch.self_known_count / total) * 100
                    const fuzzyW = (ch.fuzzy_count / total) * 100
                    const gapW = (ch.gap_count / total) * 100
                    const untestedW = Math.max(0, 100 - verifiedW - selfW - fuzzyW - gapW)
                    const cleared = ch.verified_count + ch.self_known_count
                    const statusLabel =
                      ch.gap_count > 0
                        ? `${ch.gap_count} 漏洞`
                        : ch.untested_count === ch.total_nodes
                          ? "未排查"
                          : cleared === ch.total_nodes
                            ? "已清完"
                            : `已清 ${cleared}/${ch.total_nodes}`
                    const statusColor =
                      ch.gap_count > 0
                        ? RADAR_STATE_META.gap.color
                        : ch.untested_count === ch.total_nodes
                          ? RADAR_STATE_META.untested.color
                          : cleared === ch.total_nodes
                            ? RADAR_STATE_META.verified.color
                            : RADAR_STATE_META.self_known.color
                    return (
                      <div key={`${ch.chapter_order}-${ch.chapter_label}`} className="sn-lp-chapter-progress-item">
                        <div className="sn-lp-mastery-top">
                          <span className="sn-lp-mastery-topic">{ch.chapter_label}</span>
                          <span className="sn-lp-mastery-pct" style={{ color: statusColor }}>
                            {statusLabel}
                          </span>
                        </div>
                        <div
                          className="sn-lp-stacked-bar"
                          title={`实测稳固 ${ch.verified_count} · 自评已会 ${ch.self_known_count} · 模糊 ${ch.fuzzy_count} · 暴露漏洞 ${ch.gap_count} · 未检测 ${ch.untested_count}`}
                        >
                          {verifiedW > 0 && (
                            <span
                              className="sn-lp-seg"
                              style={{ width: `${verifiedW}%`, background: RADAR_STATE_META.verified.color }}
                            />
                          )}
                          {selfW > 0 && (
                            <span
                              className="sn-lp-seg"
                              style={{ width: `${selfW}%`, background: RADAR_STATE_META.self_known.color }}
                            />
                          )}
                          {fuzzyW > 0 && (
                            <span
                              className="sn-lp-seg"
                              style={{ width: `${fuzzyW}%`, background: RADAR_STATE_META.fuzzy.color }}
                            />
                          )}
                          {gapW > 0 && (
                            <span
                              className="sn-lp-seg"
                              style={{ width: `${gapW}%`, background: RADAR_STATE_META.gap.color }}
                            />
                          )}
                          {untestedW > 0 && (
                            <span
                              className="sn-lp-seg is-untested"
                              style={{ width: `${untestedW}%` }}
                            />
                          )}
                        </div>
                        <div className="sn-lp-mastery-meta">
                          <span>共 {ch.total_nodes} 考点</span>
                          {ch.verified_count > 0 && <span>· 稳固 {ch.verified_count}</span>}
                          {ch.self_known_count > 0 && <span>· 自评已会 {ch.self_known_count}</span>}
                          {ch.fuzzy_count > 0 && <span>· 模糊 {ch.fuzzy_count}</span>}
                          {ch.untested_count > 0 && <span>· 未测 {ch.untested_count}</span>}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </section>
            )}

            {/* L3 1-Page Brief */}
            <section className="sn-lp-card" aria-label="L3 一页纸课程学情简报">
              <div className="sn-lp-card-head">
                <h3 className="sn-lp-card-title">
                  一页纸课程学情简报（L3）
                  {profile.summary.user_locked && <span className="sn-lp-pill is-pinned">已手动锁定</span>}
                </h3>
                <div className="sn-lp-fact-actions">
                  {!editingSummary ? (
                    <>
                      <button
                        type="button"
                        className="sn-btn sn-btn-secondary sn-btn-sm"
                        onClick={() => {
                          setSummaryBase(profile.summary.updated_at)
                          setSummaryDraft(profile.summary.summary_markdown)
                          setEditingSummary(true)
                        }}
                      >
                        编辑简报
                      </button>
                      {profile.summary.user_locked && (
                        <button
                          type="button"
                          className="sn-btn sn-btn-ghost sn-btn-sm"
                          disabled={Boolean(busyMessage)}
                          onClick={() => void handleSaveSummary(false)}
                        >
                          解除锁定并自动重算
                        </button>
                      )}
                    </>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="sn-btn sn-btn-primary sn-btn-sm"
                        disabled={Boolean(busyMessage)}
                        onClick={() => void handleSaveSummary(true)}
                      >
                        保存并锁定
                      </button>
                      <button
                        type="button"
                        className="sn-btn sn-btn-ghost sn-btn-sm"
                        disabled={Boolean(busyMessage)}
                        onClick={() => { setEditingSummary(false); setError(null) }}
                      >
                        取消
                      </button>
                    </>
                  )}
                </div>
              </div>
              {editingSummary ? (
                <textarea
                  className="sn-lp-summary-editor"
                  disabled={Boolean(busyMessage)}
                  value={summaryDraft}
                  onChange={(e) => setSummaryDraft(e.target.value)}
                  placeholder="可直接修改本课学情简报（保存后将锁定，自动提炼不会覆盖你的措辞）"
                />
              ) : profile.summary.summary_markdown ? (
                <SafeMarkdownContent content={profile.summary.summary_markdown} />
              ) : (
                <p className="sn-lp-subtitle">
                  暂无学情简报。完成几次课程提问、测验或点击右上角「立即整理本课学情」后将自动生成。
                </p>
              )}
            </section>

            {/* Live Zero-Cost Empirical Evidence Summary */}
            <section className="sn-lp-card" aria-label="已测考点实证汇总">
              <div className="sn-lp-card-head">
                <h3 className="sn-lp-card-title">已测考点实证（L2 规则实时汇总 · 零额度）</h3>
                <span className="sn-lp-subtitle">
                  仅统计已有作答、错题或闪卡证据的考点，未测考点不计为 0%
                </span>
              </div>
              {profile.topic_masteries.length === 0 ? (
                <p className="sn-lp-subtitle">
                  还没有测验作答、错题或闪卡复习记录；平时问真题卡壳会自动标记漏洞，刷题或刷卡后这里会实时呈现各考点的硬证据。
                </p>
              ) : (
                <div className="sn-lp-mastery-grid">
                  {profile.topic_masteries.slice(0, 12).map((item) => {
                    const rMeta = RADAR_STATE_META[item.radar_state ?? "untested"]
                    return (
                      <div key={item.topic} className="sn-lp-mastery-item">
                        <div className="sn-lp-mastery-top">
                          <span className="sn-lp-mastery-topic">{item.topic}</span>
                          <span
                            className="sn-radar-badge is-compact"
                            style={{
                              color: rMeta.color,
                              background: rMeta.softBg,
                              borderColor: rMeta.borderColor,
                            }}
                          >
                            <span className="sn-kg-radar-dot" style={{ background: rMeta.color }} />
                            <span>{rMeta.label}</span>
                          </span>
                        </div>
                        <div className="sn-lp-mastery-meta">
                          <span>
                            作答 {item.attempt_count} 次（对 {item.correct_count}）
                          </span>
                          {item.mistake_count > 0 && (
                            <span style={{ color: RADAR_STATE_META.gap.color, fontWeight: 600 }}>
                              · {item.mistake_count} 错题
                            </span>
                          )}
                          {item.due_flashcard_count > 0 && (
                            <span>· {item.due_flashcard_count} 待刷卡</span>
                          )}
                          {item.top_reasons.length > 0 && (
                            <span>· {item.top_reasons.join("/")}</span>
                          )}
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </section>

            {/* L2 Blind Spots & Misconceptions Ledger */}
            <section className="sn-lp-card" aria-label="L2 盲区与迷思台账">
              <div className="sn-lp-card-head">
                <h3 className="sn-lp-card-title">对话与诊错盲区台账（L2）</h3>
                <div className="sn-lp-fact-actions">
                  {(["all", "pinned", "active", "resolved"] as FactFilter[]).map((key) => (
                    <button
                      key={key}
                      type="button"
                      className={`sn-btn sn-btn-sm ${factFilter === key ? "sn-btn-primary" : "sn-btn-ghost"}`}
                      onClick={() => setFactFilter(key)}
                    >
                      {key === "all"
                        ? "全部"
                        : key === "pinned"
                          ? "置顶强化"
                          : key === "active"
                            ? "关注中"
                            : "已攻克"}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="sn-btn sn-btn-secondary sn-btn-sm"
                    disabled={Boolean(busyMessage)}
                    onClick={() => setAddingFact((v) => !v)}
                    data-testid="v25-add-fact-btn"
                  >
                    + 手动记盲区
                  </button>
                </div>
              </div>

              {addingFact && (
                <div className="sn-lp-inline-form">
                  <div className="sn-lp-form-row">
                    <input
                      type="text"
                      className="sn-lp-input"
                      placeholder="考点名称（如：相似对角化 / 期权平价公式）"
                      disabled={Boolean(busyMessage)}
                      value={newFactTopic}
                      onChange={(e) => setNewFactTopic(e.target.value)}
                    />
                    <Choice
                      className="sn-lp-select"
                      disabled={Boolean(busyMessage)}
                      value={newFactKind}
                      onChange={(e) => setNewFactKind(e.target.value as FactKind)}
                    >
                      <option value="blind_spot">薄弱盲区</option>
                      <option value="misconception">概念易混</option>
                      <option value="boundary_gap">条件遗漏</option>
                      <option value="strength">表现较稳</option>
                    </Choice>
                  </div>
                  <textarea
                    className="sn-lp-textarea"
                    placeholder="写下具体卡点或易混边界（≤240 字，例如：容易把初等行变换和相似变换的特征值不变性搞混）"
                    disabled={Boolean(busyMessage)}
                    value={newFactText}
                    onChange={(e) => setNewFactText(e.target.value)}
                  />
                  <div className="sn-lp-form-row">
                    <button
                      type="button"
                      className="sn-btn sn-btn-primary sn-btn-sm"
                      disabled={Boolean(busyMessage) || !newFactTopic.trim() || !newFactText.trim()}
                      onClick={() => void handleCreateFact()}
                    >
                      保存并置顶强化
                    </button>
                    <button
                      type="button"
                      className="sn-btn sn-btn-ghost sn-btn-sm"
                      disabled={Boolean(busyMessage)}
                      onClick={() => setAddingFact(false)}
                    >
                      取消
                    </button>
                  </div>
                </div>
              )}

              {filteredFacts.length === 0 ? (
                <p className="sn-lp-subtitle">
                  当前筛选下暂无盲区条目。可手动添加。允许自动提炼的课程满 4 轮新问答后会尝试整理，手动整理历史需先确认接收方。
                </p>
              ) : (
                <div className="sn-lp-fact-list">
                  {filteredFacts.map((fact) => (
                    <div
                      key={fact.id}
                      className={`sn-lp-fact-card${fact.status === "pinned" ? " is-pinned" : ""}${fact.status === "resolved" ? " is-resolved" : ""}`}
                    >
                      <div className="sn-lp-fact-top">
                        <div className="sn-lp-fact-badges">
                          <strong>{fact.topic}</strong>
                          <span
                            className={`sn-lp-pill ${fact.fact_kind === "strength" ? "is-good" : fact.status === "pinned" ? "is-pinned" : "is-warn"}`}
                          >
                            {FACT_KIND_LABEL[fact.fact_kind]}
                          </span>
                          {fact.status === "pinned" && (
                            <span className="sn-lp-pill is-pinned">置顶强化</span>
                          )}
                          {fact.status === "resolved" && (
                            <span className="sn-lp-pill is-good">已彻底搞懂</span>
                          )}
                        </div>
                        <div className="sn-lp-fact-actions">
                          {fact.status !== "pinned" && fact.status !== "resolved" && (
                            <button
                              type="button"
                              className="sn-btn sn-btn-ghost sn-btn-sm"
                              onClick={() => void handlePatchFact(fact, { status: "pinned" })}
                            >
                              置顶强化
                            </button>
                          )}
                          {fact.status === "pinned" && (
                            <button
                              type="button"
                              className="sn-btn sn-btn-ghost sn-btn-sm"
                              onClick={() => void handlePatchFact(fact, { status: "active" })}
                            >
                              取消置顶
                            </button>
                          )}
                          {fact.status !== "resolved" ? (
                            <button
                              type="button"
                              className="sn-btn sn-btn-secondary sn-btn-sm"
                              onClick={() => void handlePatchFact(fact, { status: "resolved" })}
                            >
                              我已搞懂
                            </button>
                          ) : (
                            <button
                              type="button"
                              className="sn-btn sn-btn-ghost sn-btn-sm"
                              onClick={() => void handlePatchFact(fact, { status: "active" })}
                            >
                              重新关注
                            </button>
                          )}
                          <button
                            type="button"
                            className="sn-btn sn-btn-ghost sn-btn-sm"
                            onClick={() => {
                              setEditingFactId(fact.id)
                              setEditFactText(fact.fact_text)
                            }}
                          >
                            编辑
                          </button>
                          <button
                            type="button"
                            className="sn-btn sn-btn-ghost sn-btn-sm"
                            onClick={() => void handleDeleteFact(fact.id)}
                          >
                            删除
                          </button>
                        </div>
                      </div>

                      {editingFactId === fact.id ? (
                        <div className="sn-lp-inline-form">
                          <textarea
                            className="sn-lp-textarea"
                            value={editFactText}
                            onChange={(e) => setEditFactText(e.target.value)}
                          />
                          <div className="sn-lp-form-row">
                            <button
                              type="button"
                              className="sn-btn sn-btn-primary sn-btn-sm"
                              onClick={() =>
                                void handlePatchFact(fact, { fact_text: editFactText.trim() })
                              }
                            >
                              保存修改
                            </button>
                            <button
                              type="button"
                              className="sn-btn sn-btn-ghost sn-btn-sm"
                              onClick={() => setEditingFactId(null)}
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      ) : (
                        <p className="sn-lp-fact-text">{fact.fact_text}</p>
                      )}

                      <div className="sn-lp-fact-foot">
                        <span>
                          {fact.days_ago === 0 ? "今日更新" : `${fact.days_ago} 天前更新`} ·{" "}
                          {fact.evidence_count} 条证据
                          {fact.refs.length > 0 &&
                            ` · 出处：${fact.refs
                              .slice(0, 2)
                              .map((r) => r.label || r.kind)
                              .join(" / ")}`}
                        </span>
                        {fact.status !== "resolved" && (
                          <ForgeStudyLauncher
                            notebookId={notebookId}
                            topic={fact.topic}
                            compactOnly
                            triggerLabel="去攻克"
                            onLaunchForge={onLaunchForge}
                            onAskTutor={onAskTutor}
                          />
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            {/* Collapsible L1 Raw Memories Archive */}
            <details
              className="sn-lp-raw-details"
              open={rawOpen}
              onToggle={(e) => setRawOpen((e.currentTarget as HTMLDetailsElement).open)}
            >
              <summary>查看 L1 原始问答与证据记录（按需展开检索或清理）</summary>
              {rawOpen && (
                <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 10 }}>
                  <div className="sn-lp-form-row">
                    <input
                      type="search"
                      className="sn-lp-input"
                      placeholder="搜索历史问答记忆…"
                      value={rawQuery}
                      onChange={(e) => setRawQuery(e.target.value)}
                    />
                    {rawMemories.length > 0 && !confirmClearRaw && (
                      <button
                        type="button"
                        className="sn-btn sn-btn-ghost sn-btn-sm"
                        onClick={() => setConfirmClearRaw(true)}
                      >
                        清空原始问答
                      </button>
                    )}
                    {confirmClearRaw && (
                      <>
                        <button
                          type="button"
                          className="sn-btn sn-btn-primary sn-btn-sm"
                          onClick={async () => {
                            await clearCourseMemories(notebookId)
                            setRawMemories([])
                            setConfirmClearRaw(false)
                          }}
                        >
                          确认清空
                        </button>
                        <button
                          type="button"
                          className="sn-btn sn-btn-ghost sn-btn-sm"
                          onClick={() => setConfirmClearRaw(false)}
                        >
                          取消
                        </button>
                      </>
                    )}
                  </div>
                  {rawMemories.length === 0 ? (
                    <p className="sn-lp-subtitle">暂无匹配的原始证据记录。</p>
                  ) : (
                    rawMemories.slice(0, 20).map((item) => (
                      <div key={item.id} className="sn-lp-fact-card">
                        <div className="sn-lp-fact-top">
                          <strong>{item.topic_summary || item.question}</strong>
                          <div className="sn-lp-fact-actions">
                            <span className="sn-lp-subtitle">
                              {formatStudioTimestamp(item.updated_at)}
                            </span>
                            {item.category === "chat" && (
                              <button
                                type="button"
                                className="sn-btn sn-btn-ghost sn-btn-sm"
                                onClick={async () => {
                                  await deleteCourseMemory(notebookId, item.id)
                                  setRawMemories((prev) => prev.filter((x) => x.id !== item.id))
                                }}
                              >
                                删除
                              </button>
                            )}
                          </div>
                        </div>
                        <p className="sn-lp-fact-text">
                          {cleanMemoryTakeaway(item.key_takeaway).slice(0, 200)}
                        </p>
                        {item.cited_filenames.length > 0 && (
                          <div className="sn-lp-fact-badges">
                            {item.cited_filenames.slice(0, 3).map((fn) => (
                              <SourceChip key={fn} label={fn} />
                            ))}
                          </div>
                        )}
                      </div>
                    ))
                  )}
                </div>
              )}
            </details>
          </>
        )}

        {/* ==================== TAB 2: INTERACTIVE CONCEPT PREREQUISITE GRAPH ==================== */}
        {!loading && graph && activeTab === "graph" && (
          <>
            <div className="sn-lp-path-controls">
              <div>
                <strong>交互式课程概念图谱</strong>
                <p className="sn-lp-subtitle">
                  共 {graph.nodes.length} 个核心概念 · {graph.edges.length} 条关联 · 点击任意概念即可查看排雷状态、快速自评与直连 Forge 研习
                </p>
              </div>
              <div className="sn-lp-fact-actions">
                <button
                  type="button"
                  className={`sn-btn sn-btn-sm ${showGeneratePanel ? "sn-btn-primary" : "sn-btn-secondary"}`}
                  onClick={openGeneratorDrawer}
                  data-testid="v25-toggle-generate-panel"
                >
                  <Sparkles size={13} aria-hidden="true" />
                  <span>{graph.nodes.length > 0 ? "重绘 / 划重点生成" : "生成概念图谱"}</span>
                  {showGeneratePanel ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                </button>
                <button
                  type="button"
                  className={`sn-btn sn-btn-sm ${showAddNodePanel ? "sn-btn-primary" : "sn-btn-secondary"}`}
                  onClick={openAddNodeDrawer}
                  data-testid="v25-add-node-btn"
                >
                  <Plus size={13} aria-hidden="true" />
                  <span>添加概念（AI 补全）</span>
                </button>
              </div>
            </div>

            {/* Collapsible Graph Generator Config Drawer */}
            {showGeneratePanel && (
              <section className="sn-lp-config-drawer" data-testid="v25-generate-drawer">
                <div className="sn-lp-card-head">
                  <strong className="sn-lp-card-title">
                    <Sparkles size={14} aria-hidden="true" />
                    <span>生成课程概念图谱 · 模型、资料与划重点指令</span>
                  </strong>
                  {graph.nodes.length > 0 && (
                    <button
                      type="button"
                      className="sn-btn sn-btn-ghost sn-btn-sm"
                      onClick={() => setShowGeneratePanel(false)}
                    >
                      收起
                    </button>
                  )}
                </div>

                <ForgeModelPicker
                  disabled={Boolean(busyMessage)}
                  onChange={handleModelChange}
                />

                <div className="sn-lp-field-block">
                  <label className="sn-lp-field-label" htmlFor="v25-graph-prompt">
                    老师划重点 / 考纲指令（可选）
                  </label>
                  <textarea
                    id="v25-graph-prompt"
                    className="sn-lp-textarea"
                    placeholder="例如：期末重点考第 1-5 章；老师强调「最小二乘法假设检验」「CAPM 与 APT 对比」必考大题，请标红；第 7 章拓展内容不用考。"
                    value={graphPrompt}
                    onChange={(e) => setGraphPrompt(e.target.value)}
                    data-testid="v25-graph-prompt-input"
                  />
                </div>

                {sources.length > 0 && (
                  <div className="sn-lp-field-block">
                    <button
                      type="button"
                      className="sn-btn sn-btn-ghost sn-btn-sm"
                      style={{ alignSelf: "flex-start" }}
                      onClick={() => setShowSourcePicker((v) => !v)}
                    >
                      <Layers size={13} aria-hidden="true" />
                      <span>
                        参考资料范围（已选 {selectedSourceIds.length} / {sources.length} 份）
                      </span>
                      {showSourcePicker ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                    </button>
                    {showSourcePicker && (
                      <ForgeSourcePicker
                        notebookId={notebookId}
                        label="选择用于提取概念图谱的课件 / 教材"
                        sources={sources}
                        selectedSourceIds={selectedSourceIds}
                        onChange={setSelectedSourceIds}
                      />
                    )}
                  </div>
                )}

                <div className="sn-lp-form-row" style={{ justifyContent: "space-between" }}>
                  <div className="sn-lp-form-row">
                    <span className="sn-lp-subtitle">概念数量上限：</span>
                    <Choice
                      className="sn-lp-select"
                      value={maxNodes}
                      onChange={(e) => setMaxNodes(Number(e.target.value))}
                    >
                      <option value={10}>精简（约 10 个核心）</option>
                      <option value={16}>标准（约 16 个核心）</option>
                      <option value={24}>详尽（约 24 个核心）</option>
                      <option value={32}>全景（约 32 个核心）</option>
                    </Choice>
                  </div>
                  <div className="sn-lp-fact-actions">
                    {graph.nodes.length > 0 && (
                      <button
                        type="button"
                        className="sn-btn sn-btn-secondary sn-btn-sm"
                        disabled={Boolean(busyMessage) || !modelMeta.available}
                        onClick={() => void handleGenerateGraph(false)}
                        data-testid="v25-generate-graph-merge-btn"
                      >
                        增量补充新概念
                      </button>
                    )}
                    <button
                      type="button"
                      className="sn-btn sn-btn-primary sn-btn-sm"
                      disabled={Boolean(busyMessage) || !modelMeta.available}
                      onClick={() => void handleGenerateGraph(graph.nodes.length > 0)}
                      data-testid="v25-generate-graph-btn"
                    >
                      {graph.nodes.length > 0 ? "重新生成覆盖图谱" : "开始生成概念图谱"}
                    </button>
                  </div>
                </div>
              </section>
            )}

            {/* Add Concept Drawer (AI Auto-Enrich default + Manual fallback) */}
            {showAddNodePanel && renderAddNodeDrawer()}

            {graph.nodes.length === 0 ? (
              <div className="sn-lp-empty">
                <p>
                  本课程尚未建立概念图谱（当前已索引资料 {graph.ready_source_count} 份）。
                  在上方选好模型、填写老师划重点要求后点击「开始生成概念图谱」，或者点「添加概念（AI 补全）」直接粘贴考点名称。
                </p>
              </div>
            ) : (
              <div className="sn-lp-graph-layout is-visual">
                {/* Interactive Concept Graph / MindMap / Chapter Radar Heatmap Canvas */}
                <ConceptGraphCanvas
                  notebookTitle={notebookTitle}
                  nodes={graph.nodes}
                  edges={graph.edges}
                  selectedNodeId={selectedNodeId}
                  onSelectNode={setSelectedNodeId}
                  mode={graphCanvasMode}
                  onModeChange={setGraphCanvasMode}
                />

                {/* Structured Concept Inspector & Study Card */}
                <aside
                  className="sn-lp-card sn-kg-detail-card"
                  aria-label="概念学习详情卡"
                  data-testid="kg-detail-card"
                >
                  {selectedNode ? (() => {
                    const tierMeta =
                      PRIORITY_TIER_META[selectedNode.effective_priority_tier] ??
                      PRIORITY_TIER_META.gray
                    const rState = selectedNode.radar_state ?? "untested"
                    const rMeta = RADAR_STATE_META[rState]
                    return (
                      <>
                        {/* Top Identity & Study Action Header */}
                        <div className="sn-kg-detail-topbar">
                          <div className="sn-kg-detail-identity">
                            <Choice
                              className="sn-kg-priority-select"
                              aria-label="修改当前概念优先级象限"
                              value={selectedNode.priority_tier}
                              style={{
                                background: tierMeta.softBg,
                                color: tierMeta.dotColor,
                                borderColor: tierMeta.borderColor,
                              }}
                              onChange={(e) =>
                                void handleChangeNodePriority(
                                  selectedNode.id,
                                  e.target.value as PriorityTier,
                                )
                              }
                              data-testid="detail-priority-select"
                            >
                              <option value="auto">
                                自动（当前：{tierMeta.shortLabel}）
                              </option>
                              <option value="red">🔴 重要且紧急</option>
                              <option value="yellow">🟡 重要不紧急</option>
                              <option value="blue">🔵 紧急不重要</option>
                              <option value="green">🟢 不紧急/已稳</option>
                              <option value="gray">⚪ 未标注/其他</option>
                            </Choice>
                            <h3 className="sn-kg-detail-title">{selectedNode.title}</h3>
                            {selectedNode.chapter_label && (
                              <span className="sn-lp-pill">{selectedNode.chapter_label}</span>
                            )}
                            <span className="sn-lp-pill">
                              {NODE_TYPE_LABEL[selectedNode.node_type]}
                            </span>
                          </div>

                          <div className="sn-kg-detail-tools">
                            <ForgeStudyLauncher
                              notebookId={notebookId}
                              topic={selectedNode.title}
                              chapterLabel={selectedNode.chapter_label}
                              nodeType={selectedNode.node_type}
                              pace={studyPath?.pace ?? "probe_first"}
                              mistakeCount={selectedNode.mistake_count}
                              dueFlashcardCount={selectedNode.due_flashcard_count}
                              onLaunchForge={onLaunchForge}
                              onAskTutor={onAskTutor}
                            />
                            <div className="sn-kg-detail-util-group">
                              <button
                                type="button"
                                className="sn-btn sn-btn-ghost sn-btn-sm"
                                onClick={() => {
                                  setEditingNodeId(selectedNode.id)
                                  setEditNodeTitle(selectedNode.title)
                                  setEditNodeChapter(selectedNode.chapter_label)
                                  setEditNodeSummary(selectedNode.summary)
                                  setEditNodeAppNotes(selectedNode.applicability_notes)
                                }}
                              >
                                编辑
                              </button>
                              <button
                                type="button"
                                className="sn-btn sn-btn-ghost sn-btn-sm"
                                onClick={() => void handleDeleteNode(selectedNode.id)}
                              >
                                删除
                              </button>
                            </div>
                          </div>
                        </div>

                        {/* Logical 2-Column Body: Knowledge Content (Left) + Progress & Relations (Right) */}
                        <div className="sn-kg-detail-grid">
                          <div className="sn-kg-detail-knowledge">
                            {editingNodeId === selectedNode.id ? (
                              <div className="sn-lp-inline-form">
                                <input
                                  type="text"
                                  className="sn-lp-input"
                                  value={editNodeTitle}
                                  onChange={(e) => setEditNodeTitle(e.target.value)}
                                  placeholder="概念名称"
                                />
                                <input
                                  type="text"
                                  className="sn-lp-input"
                                  value={editNodeChapter}
                                  onChange={(e) => setEditNodeChapter(e.target.value)}
                                  placeholder="所属章节（如：第 2 章）"
                                />
                                <textarea
                                  className="sn-lp-textarea"
                                  value={editNodeSummary}
                                  onChange={(e) => setEditNodeSummary(e.target.value)}
                                  placeholder="核心内容（支持 $LaTeX$ 公式）"
                                />
                                <textarea
                                  className="sn-lp-textarea"
                                  style={{ minHeight: 52 }}
                                  value={editNodeAppNotes}
                                  onChange={(e) => setEditNodeAppNotes(e.target.value)}
                                  placeholder="适用条件 / 易混边界"
                                />
                                <div className="sn-lp-form-row">
                                  <button
                                    type="button"
                                    className="sn-btn sn-btn-primary sn-btn-sm"
                                    onClick={() => void handleSaveNodeEdits(selectedNode)}
                                  >
                                    保存修改
                                  </button>
                                  <button
                                    type="button"
                                    className="sn-btn sn-btn-ghost sn-btn-sm"
                                    onClick={() => setEditingNodeId(null)}
                                  >
                                    取消
                                  </button>
                                </div>
                              </div>
                            ) : (
                              <>
                                <div className="sn-kg-detail-section">
                                  <span className="sn-kg-detail-label">核心内容</span>
                                  {selectedNode.summary ? (
                                    <div className="sn-kg-detail-markdown">
                                      <SafeMarkdownContent content={selectedNode.summary} />
                                    </div>
                                  ) : (
                                    <p className="sn-lp-subtitle">
                                      暂无详细说明，点击右上角「编辑」即可补充。
                                    </p>
                                  )}
                                </div>

                                {selectedNode.applicability_notes && (
                                  <div className="sn-kg-callout">
                                    <span className="sn-kg-callout-label">适用条件与易混边界</span>
                                    <div className="sn-kg-detail-markdown">
                                      <SafeMarkdownContent
                                        content={selectedNode.applicability_notes}
                                      />
                                    </div>
                                  </div>
                                )}

                                {selectedNode.active_blind_spots.length > 0 && (
                                  <div className="sn-kg-detail-section">
                                    <span className="sn-kg-detail-label">关联薄弱盲区</span>
                                    <div className="sn-lp-edge-list">
                                      {selectedNode.active_blind_spots.map((b) => (
                                        <div key={b.id} className="sn-lp-edge-row">
                                          <span>{b.fact_text}</span>
                                        </div>
                                      ))}
                                    </div>
                                  </div>
                                )}
                              </>
                            )}
                          </div>

                          <div className="sn-kg-detail-context">
                            {/* Honest 5-State Radar & 1-Click Self-Assessment */}
                            <div className="sn-kg-context-box" data-testid="kg-detail-radar-box">
                              <div className="sn-lp-mastery-top">
                                <span className="sn-kg-detail-label">排雷状态</span>
                                <span
                                  className="sn-radar-badge"
                                  style={{
                                    color: rMeta.color,
                                    background: rMeta.softBg,
                                    borderColor: rMeta.borderColor,
                                  }}
                                  data-testid="detail-radar-badge"
                                >
                                  <span
                                    className="sn-kg-radar-dot"
                                    style={{ background: rMeta.color }}
                                  />
                                  <span>{rMeta.label}</span>
                                </span>
                              </div>
                              <p className="sn-kg-radar-evidence">
                                {selectedNode.radar_evidence && selectedNode.radar_evidence !== rMeta.label
                                  ? `依据：${selectedNode.radar_evidence}`
                                  : rMeta.hint}
                              </p>
                              <div className="sn-kg-self-assess-block">
                                <span className="sn-kg-detail-label">快速自评（点击可切换 / 清除）</span>
                                <div className="sn-self-assess-bar" role="group" aria-label="概念快速自评">
                                  {SELF_ASSESS_CHOICES.map((ch) => {
                                    const active = selectedNode.self_assessment === ch.value
                                    return (
                                      <button
                                        key={ch.value}
                                        type="button"
                                        className={`sn-self-assess-btn${active ? " is-active" : ""}`}
                                        style={
                                          active
                                            ? {
                                                color: ch.color,
                                                background: ch.softBg,
                                                borderColor: ch.color,
                                              }
                                            : undefined
                                        }
                                        onClick={() =>
                                          void handleSelfAssess(
                                            selectedNode.id,
                                            ch.value,
                                            selectedNode.self_assessment,
                                          )
                                        }
                                        data-testid={`detail-assess-${ch.value}`}
                                      >
                                        {ch.label}
                                      </button>
                                    )
                                  })}
                                </div>
                              </div>
                              <div className="sn-kg-kpi-strip">
                                <div className="sn-kg-kpi-cell">
                                  <strong>{selectedNode.attempt_count}</strong>
                                  <span>作答</span>
                                </div>
                                <div className="sn-kg-kpi-cell">
                                  <strong>{selectedNode.mistake_count}</strong>
                                  <span>错题</span>
                                </div>
                                <div className="sn-kg-kpi-cell">
                                  <strong>{selectedNode.active_blind_spots.length}</strong>
                                  <span>疑点盲区</span>
                                </div>
                              </div>
                            </div>

                            {/* Upstream / Downstream / Contrast Knowledge Context */}
                            {(selectedNode.prerequisite_ids.length > 0 ||
                              selectedNodeDownstreamIds.length > 0 ||
                              selectedNodeContrastIds.length > 0) && (
                              <div className="sn-kg-context-box">
                                {selectedNode.prerequisite_ids.length > 0 && (
                                  <div className="sn-kg-rel-group">
                                    <span className="sn-kg-detail-label">← 学前先修</span>
                                    <div className="sn-kg-rel-chips">
                                      {selectedNode.prerequisite_ids.map((pid) => {
                                        const target = nodeById.get(pid)
                                        if (!target) return null
                                        const tMeta = RADAR_STATE_META[target.radar_state ?? "untested"]
                                        return (
                                          <button
                                            key={pid}
                                            type="button"
                                            className="sn-kg-rel-chip"
                                            onClick={() => setSelectedNodeId(pid)}
                                          >
                                            <span
                                              className="sn-kg-radar-dot"
                                              style={{ background: tMeta.color }}
                                            />
                                            <span>{target.title}</span>
                                            <span
                                              className="sn-kg-rel-pct"
                                              style={{ color: tMeta.color }}
                                            >
                                              {tMeta.shortLabel}
                                            </span>
                                          </button>
                                        )
                                      })}
                                    </div>
                                  </div>
                                )}

                                {selectedNodeDownstreamIds.length > 0 && (
                                  <div className="sn-kg-rel-group">
                                    <span className="sn-kg-detail-label">→ 后续延伸</span>
                                    <div className="sn-kg-rel-chips">
                                      {selectedNodeDownstreamIds.map((did) => {
                                        const target = nodeById.get(did)
                                        if (!target) return null
                                        const tMeta = RADAR_STATE_META[target.radar_state ?? "untested"]
                                        return (
                                          <button
                                            key={did}
                                            type="button"
                                            className="sn-kg-rel-chip is-downstream"
                                            onClick={() => setSelectedNodeId(did)}
                                          >
                                            <span
                                              className="sn-kg-radar-dot"
                                              style={{ background: tMeta.color }}
                                            />
                                            <span>{target.title}</span>
                                            <span
                                              className="sn-kg-rel-pct"
                                              style={{ color: tMeta.color }}
                                            >
                                              {tMeta.shortLabel}
                                            </span>
                                          </button>
                                        )
                                      })}
                                    </div>
                                  </div>
                                )}

                                {selectedNodeContrastIds.length > 0 && (
                                  <div className="sn-kg-rel-group">
                                    <span className="sn-kg-detail-label">⇄ 易混对比</span>
                                    <div className="sn-kg-rel-chips">
                                      {selectedNodeContrastIds.map((cid) => {
                                        const target = nodeById.get(cid)
                                        if (!target) return null
                                        return (
                                          <button
                                            key={cid}
                                            type="button"
                                            className="sn-kg-rel-chip is-contrast"
                                            onClick={() => setSelectedNodeId(cid)}
                                          >
                                            {target.title}
                                          </button>
                                        )
                                      })}
                                    </div>
                                  </div>
                                )}
                              </div>
                            )}

                            {/* Collapsed Plain-Chinese Relation Editor (Advanced) */}
                            {graph.nodes.length > 1 && (
                              <details className="sn-lp-raw-details sn-kg-adv-details">
                                <summary>调整前后关系（高级）</summary>
                                <div
                                  style={{
                                    display: "flex",
                                    flexDirection: "column",
                                    gap: 8,
                                    marginTop: 8,
                                  }}
                                >
                                  {selectedNodeEdges.length > 0 && (
                                    <div className="sn-lp-edge-list">
                                      {selectedNodeEdges.map((edge) => {
                                        const fromTitle =
                                          nodeById.get(edge.from_node_id)?.title ?? "?"
                                        const toTitle = nodeById.get(edge.to_node_id)?.title ?? "?"
                                        const plainRel =
                                          edge.relation === "depends_on"
                                            ? "需要先懂"
                                            : edge.relation === "contrasts_with"
                                              ? "易混淆于"
                                              : "延伸自"
                                        return (
                                          <div key={edge.id} className="sn-lp-edge-row">
                                            <span>
                                              <strong>{fromTitle}</strong> {plainRel}{" "}
                                              <strong>{toTitle}</strong>
                                            </span>
                                            <button
                                              type="button"
                                              className="sn-btn sn-btn-ghost sn-btn-sm"
                                              onClick={() => void handleDeleteEdge(edge.id)}
                                            >
                                              移除
                                            </button>
                                          </div>
                                        )
                                      })}
                                    </div>
                                  )}

                                  <Choice
                                    className="sn-lp-select"
                                    value={newEdgeRelation}
                                    onChange={(e) =>
                                      setNewEdgeRelation(e.target.value as ConceptEdgeRelation)
                                    }
                                  >
                                    <option value="depends_on">学它之前要先懂谁（先修依赖）</option>
                                    <option value="contrasts_with">容易和谁搞混（易混对比）</option>
                                    <option value="extends">进阶延伸自哪个概念</option>
                                  </Choice>
                                  <Choice
                                    className="sn-lp-select"
                                    value={newEdgeTargetId}
                                    onChange={(e) => setNewEdgeTargetId(e.target.value)}
                                  >
                                    <option value="">选择另一个概念…</option>
                                    {graph.nodes
                                      .filter((n) => n.id !== selectedNode.id)
                                      .map((n) => (
                                        <option key={n.id} value={n.id}>
                                          {n.title}
                                        </option>
                                      ))}
                                  </Choice>
                                  <AutoGrowTextarea
                                    className="sn-lp-input"
                                    minRows={1}
                                    maxRows={3}
                                    allowNewlines={false}
                                    placeholder="简短说明（可选）"
                                    value={newEdgeNote}
                                    onChange={(e) => setNewEdgeNote(e.target.value)}
                                  />
                                  <button
                                    type="button"
                                    className="sn-btn sn-btn-secondary sn-btn-sm"
                                    disabled={!newEdgeTargetId}
                                    onClick={() => void handleAddEdge(selectedNode.id)}
                                  >
                                    保存这条关系
                                  </button>
                                </div>
                              </details>
                            )}
                          </div>
                        </div>
                      </>
                    )
                  })() : (
                    <p className="sn-lp-subtitle">
                      点击上方图谱上的任意概念节点，即可查看核心内容、前后关联与一键联动 Forge 研习。
                    </p>
                  )}
                </aside>
              </div>
            )}
          </>
        )}

        {/* ==================== TAB 3: ADAPTIVE STUDY PATH (CHAPTER / LIST / 5-COLOR QUADRANT) ==================== */}
        {!loading && studyPath && activeTab === "path" && (
          <>
            <div className="sn-lp-path-controls">
              <div className="sn-lp-fact-actions">
                <span className="sn-lp-subtitle">复习模式：</span>
                {(
                  [
                    { key: "chapter", label: "按章节顺序" },
                    { key: "sprint", label: "考前冲刺" },
                    { key: "mastery", label: "系统精通" },
                  ] as Array<{ key: StudyPathMode; label: string }>
                ).map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    className={`sn-btn sn-btn-sm ${studyPath.mode === item.key ? "sn-btn-primary" : "sn-btn-secondary"}`}
                    onClick={() =>
                      void handlePathUpdate({
                        mode: item.key,
                        ...(item.key === "chapter" && studyPath.view_layout === "list"
                          ? { view_layout: "chapter" }
                          : {}),
                      })
                    }
                    data-testid={`v25-path-mode-${item.key}`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>

              <div className="sn-lp-fact-actions">
                <div className="sn-kg-mode-seg" role="group" aria-label="视图排列方式">
                  {(
                    [
                      { key: "chapter", label: "按章节", Icon: BookOpen },
                      { key: "quadrant", label: "四象限", Icon: LayoutGrid },
                      { key: "list", label: "优先级列表", Icon: List },
                    ] as Array<{ key: StudyPathViewLayout; label: string; Icon: typeof List }>
                  ).map(({ key, label, Icon }) => (
                    <button
                      key={key}
                      type="button"
                      className={`sn-kg-seg-btn${studyPath.view_layout === key ? " is-active" : ""}`}
                      onClick={() => void handlePathUpdate({ view_layout: key })}
                      data-testid={`v25-path-layout-${key}`}
                    >
                      <Icon size={13} aria-hidden="true" />
                      <span>{label}</span>
                    </button>
                  ))}
                </div>

                <div className="sn-kg-mode-seg" role="group" aria-label="卡片展示密度">
                  <button
                    type="button"
                    className={`sn-kg-seg-btn${currentDensity === "compact" ? " is-active" : ""}`}
                    onClick={() => handleSetDensity("compact")}
                    data-testid="v25-density-compact"
                    title="单行紧凑分布视图（点击单条可展开详情）"
                  >
                    <span>精简</span>
                  </button>
                  <button
                    type="button"
                    className={`sn-kg-seg-btn${currentDensity === "detailed" ? " is-active" : ""}`}
                    onClick={() => handleSetDensity("detailed")}
                    data-testid="v25-density-detailed"
                    title="完整展示排程理由、自评与研习操作"
                  >
                    <span>详细</span>
                  </button>
                </div>

                <Choice
                  className="sn-lp-select"
                  value={studyPath.pace}
                  aria-label="学习节奏"
                  onChange={(e) =>
                    void handlePathUpdate({ pace: e.target.value as "probe_first" | "teach_first" })
                  }
                >
                  <option value="probe_first">先测再教</option>
                  <option value="teach_first">先教再测</option>
                </Choice>

                <span className="sn-lp-pill">
                  已清 {studyPath.mastered_nodes} / {studyPath.total_nodes}
                </span>

                <button
                  type="button"
                  className={`sn-btn sn-btn-sm ${showAddNodePanel ? "sn-btn-primary" : "sn-btn-secondary"}`}
                  onClick={openAddNodeDrawer}
                  data-testid="v25-path-add-node-btn"
                >
                  <Plus size={13} aria-hidden="true" />
                  <span>添加复习任务</span>
                </button>
              </div>
            </div>

            {showAddNodePanel && renderAddNodeDrawer()}

            {studyPath.prerequisite_alerts.length > 0 && (
              <div className="sn-lp-banner is-warn" data-testid="v25-prereq-alert">
                <div>
                  <strong>前置漏洞反查提醒：</strong>
                  {studyPath.prerequisite_alerts.slice(0, 2).map((alert) => (
                    <div key={`${alert.node_id}-${alert.prerequisite_id}`}>{alert.message}</div>
                  ))}
                </div>
              </div>
            )}

            {studyPath.steps.length === 0 ? (
              <div className="sn-lp-empty">
                <p>
                  尚未生成课程概念图谱，暂时无法排定复习路径。请先切到「概念先修图谱」配置模型与划重点并生成图谱。
                </p>
                <button
                  type="button"
                  className="sn-btn sn-btn-primary sn-btn-sm"
                  onClick={() => {
                    setShowGeneratePanel(true)
                    setActiveTab("graph")
                  }}
                >
                  前往生成概念图谱 →
                </button>
              </div>
            ) : studyPath.view_layout === "quadrant" ? (
              /* ---------- 5-Color Eisenhower Quadrant Matrix (with Drag-and-Drop) ---------- */
              <div className="sn-lp-quadrant-wrap" data-testid="v25-quadrant-view">
                <div className="sn-lp-quadrant-grid">
                  {QUADRANT_KEYS.map((tierKey) => {
                    const meta = PRIORITY_TIER_META[tierKey]
                    const list = stepsByQuadrant[tierKey]
                    const isDrop = dropTargetTier === tierKey
                    return (
                      <section
                        key={tierKey}
                        className={`sn-lp-quadrant-box${isDrop ? " is-drop-target" : ""}`}
                        style={{
                          ["--q-color" as string]: meta.dotColor,
                          ["--q-bg" as string]: meta.softBg,
                          ["--q-border" as string]: meta.borderColor,
                        }}
                        onDragOver={(e) => {
                          e.preventDefault()
                          e.dataTransfer.dropEffect = "move"
                          if (dropTargetTier !== tierKey) setDropTargetTier(tierKey)
                        }}
                        onDragLeave={(e) => {
                          if (!e.currentTarget.contains(e.relatedTarget as Node)) {
                            setDropTargetTier((cur) => (cur === tierKey ? null : cur))
                          }
                        }}
                        onDrop={(e) => {
                          e.preventDefault()
                          const id = draggedNodeId || e.dataTransfer.getData("text/plain")
                          setDropTargetTier(null)
                          setDraggedNodeId(null)
                          if (id) void handleChangeNodePriority(id, tierKey)
                        }}
                        data-testid={`v25-quadrant-${tierKey}`}
                      >
                        <header className="sn-lp-quadrant-head">
                          <div className="sn-lp-fact-badges">
                            <span
                              className="sn-kg-priority-dot"
                              style={{ background: meta.dotColor }}
                            />
                            <strong>{meta.quadrantTitle}</strong>
                            <span className="sn-lp-tab-badge">{list.length}</span>
                          </div>
                          <span className="sn-lp-quadrant-desc">{meta.quadrantDesc}</span>
                        </header>
                        <div className="sn-lp-quadrant-body">
                          {list.length === 0 ? (
                            <p className="sn-lp-quadrant-empty">
                              当前无「{meta.shortLabel}」考点，可拖动卡片至此或点卡片色标修改。
                            </p>
                          ) : (
                            list.map((step) =>
                              renderStepCard(step, { compact: true, draggableInQuadrant: true }),
                            )
                          )}
                        </div>
                      </section>
                    )
                  })}
                </div>

                {/* Bottom 5th Tray: Gray / Unclassified */}
                <section
                  className={`sn-lp-quadrant-box is-gray-tray${dropTargetTier === "gray" ? " is-drop-target" : ""}`}
                  style={{
                    ["--q-color" as string]: PRIORITY_TIER_META.gray.dotColor,
                    ["--q-bg" as string]: PRIORITY_TIER_META.gray.softBg,
                    ["--q-border" as string]: PRIORITY_TIER_META.gray.borderColor,
                  }}
                  onDragOver={(e) => {
                    e.preventDefault()
                    e.dataTransfer.dropEffect = "move"
                    if (dropTargetTier !== "gray") setDropTargetTier("gray")
                  }}
                  onDragLeave={(e) => {
                    if (!e.currentTarget.contains(e.relatedTarget as Node)) {
                      setDropTargetTier((cur) => (cur === "gray" ? null : cur))
                    }
                  }}
                  onDrop={(e) => {
                    e.preventDefault()
                    const id = draggedNodeId || e.dataTransfer.getData("text/plain")
                    setDropTargetTier(null)
                    setDraggedNodeId(null)
                    if (id) void handleChangeNodePriority(id, "gray")
                  }}
                  data-testid="v25-quadrant-gray"
                >
                  <header className="sn-lp-quadrant-head">
                    <div className="sn-lp-fact-badges">
                      <span
                        className="sn-kg-priority-dot"
                        style={{ background: PRIORITY_TIER_META.gray.dotColor }}
                      />
                      <strong>{PRIORITY_TIER_META.gray.quadrantTitle}</strong>
                      <span className="sn-lp-tab-badge">{stepsByQuadrant.gray.length}</span>
                    </div>
                    <span className="sn-lp-quadrant-desc">
                      {PRIORITY_TIER_META.gray.quadrantDesc}
                    </span>
                  </header>
                  {stepsByQuadrant.gray.length > 0 && (
                    <div className="sn-lp-quadrant-body is-gray-grid">
                      {stepsByQuadrant.gray.map((step) =>
                        renderStepCard(step, { compact: true, draggableInQuadrant: true }),
                      )}
                    </div>
                  )}
                </section>
              </div>
            ) : studyPath.view_layout === "chapter" ? (
              /* ---------- NotebookLM-style Chapter-by-Chapter View ---------- */
              <div className="sn-lp-chapter-list" data-testid="v25-chapter-view">
                {groupedStepsByChapter.map((group) => {
                  const total = Math.max(1, group.steps.length)
                  const verifiedCnt = group.steps.filter((s) => s.radar_state === "verified").length
                  const selfCnt = group.steps.filter((s) => s.radar_state === "self_known").length
                  const fuzzyCnt = group.steps.filter((s) => s.radar_state === "fuzzy").length
                  const gapCnt = group.steps.filter((s) => s.radar_state === "gap").length
                  const untestedCnt = group.steps.length - verifiedCnt - selfCnt - fuzzyCnt - gapCnt
                  const clearedCnt = verifiedCnt + selfCnt
                  return (
                    <section key={`${group.order}-${group.label}`} className="sn-lp-chapter-group">
                      <header className="sn-lp-chapter-head">
                        <div className="sn-lp-chapter-head-left">
                          <strong>{group.label}</strong>
                          <span className="sn-lp-pill">
                            已清 {clearedCnt} / {group.steps.length}
                          </span>
                          {gapCnt > 0 && (
                            <span
                              className="sn-lp-pill"
                              style={{
                                color: RADAR_STATE_META.gap.color,
                                background: RADAR_STATE_META.gap.softBg,
                              }}
                            >
                              {gapCnt} 漏洞
                            </span>
                          )}
                          <div className="sn-lp-stacked-bar is-mini">
                            {verifiedCnt > 0 && (
                              <span
                                className="sn-lp-seg"
                                style={{
                                  width: `${(verifiedCnt / total) * 100}%`,
                                  background: RADAR_STATE_META.verified.color,
                                }}
                              />
                            )}
                            {selfCnt > 0 && (
                              <span
                                className="sn-lp-seg"
                                style={{
                                  width: `${(selfCnt / total) * 100}%`,
                                  background: RADAR_STATE_META.self_known.color,
                                }}
                              />
                            )}
                            {fuzzyCnt > 0 && (
                              <span
                                className="sn-lp-seg"
                                style={{
                                  width: `${(fuzzyCnt / total) * 100}%`,
                                  background: RADAR_STATE_META.fuzzy.color,
                                }}
                              />
                            )}
                            {gapCnt > 0 && (
                              <span
                                className="sn-lp-seg"
                                style={{
                                  width: `${(gapCnt / total) * 100}%`,
                                  background: RADAR_STATE_META.gap.color,
                                }}
                              />
                            )}
                            {untestedCnt > 0 && (
                              <span
                                className="sn-lp-seg is-untested"
                                style={{ width: `${(untestedCnt / total) * 100}%` }}
                              />
                            )}
                          </div>
                          {untestedCnt > 0 && (
                            <span className="sn-lp-subtitle">{untestedCnt} 未测</span>
                          )}
                        </div>
                        <ForgeStudyLauncher
                          notebookId={notebookId}
                          topic={group.label}
                          chapterLabel={group.label}
                          compactOnly
                          triggerLabel="本章研习"
                          onLaunchForge={onLaunchForge}
                          onAskTutor={onAskTutor}
                        />
                      </header>
                      <div className="sn-lp-step-list">
                        {group.steps.map((step) =>
                          renderStepCard(step, { hideChapterPill: true }),
                        )}
                      </div>
                    </section>
                  )
                })}
              </div>
            ) : (
              /* ---------- Classic Priority List View (5-color left rail) ---------- */
              <div className="sn-lp-step-list" data-testid="v25-list-view">
                {studyPath.steps.map((step) => renderStepCard(step))}
              </div>
            )}
          </>
        )}
      </div>
    </article>
  )
}
