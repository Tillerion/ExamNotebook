import { useCallback, useEffect, useRef, useState } from "react"
import { HoldConfirmButton, NotchSlider, useSlidingIndicator } from "../motion"
import { NumberStepper } from "../forge/NumberStepper"
import type { QuizQuestionType } from "../forge/forgeApi"
import {
  BUILTIN_QUIZ_DEFAULTS,
  CONTEXT_TIER_LABELS,
  QUIZ_COUNT_LIMITS,
  QUIZ_QUESTION_TYPE_LABELS,
  clearCourseMemories,
  deleteCourseMemory,
  fetchCourseMemories,
  fetchGlobalLearningSettings,
  fetchNotebookLearningSettings,
  resetNotebookLearningSettings,
  updateGlobalLearningSettings,
  updateCourseSharing,
  updateNotebookLearningSettings,
  type ComponentScheduleMode,
  type ContextTier,
  type CourseMemoryItem,
  type ForgeDifficulty,
  type ForgeQuizDefaults,
  type GlobalLearningSettings,
  type NewConversationSourcePolicy,
  type NotebookLearningOverride,
  type VisualPreference,
} from "./learningPersonalizationApi"

const FORGE_DIFFICULTY_LABELS: Record<ForgeDifficulty, string> = {
  default: "默认（贴合资料与真题）",
  L1: "L1 · 基础巩固",
  L2: "L2 · 标准常规",
  L3: "L3 · 进阶提升",
  L4: "L4 · 拔高拓展",
  L5: "L5 · 极难挑战",
}

export interface LearningPersonalizationPanelProps {
  initialCourse?: boolean
  activeNotebookId: string | null
  activeNotebookTitle: string | null
  onQuizDefaultsSaved?: (defaults: ForgeQuizDefaults | undefined) => void
}

function ScopeBarSliding({
  scope,
  activeNotebookId,
  activeNotebookTitle,
  overrideEnabled,
  onChange,
}: {
  scope: "global" | "course"
  activeNotebookId: string | null
  activeNotebookTitle: string | null
  overrideEnabled: boolean
  onChange: (next: "global" | "course") => void
}) {
  const barRef = useRef<HTMLDivElement>(null)
  const indicator = useSlidingIndicator(barRef, scope)
  return (
    <div
      ref={barRef}
      className="sn-personalize-scope-bar sn-sliding-seg"
      role="tablist"
      aria-label="个性化作用域"
    >
      {indicator.visible && (
        <span className="sn-sliding-seg-indicator" style={indicator.style} aria-hidden="true" />
      )}
      <button
        type="button"
        role="tab"
        aria-selected={scope === "global"}
        className={`sn-personalize-scope-tab${scope === "global" ? " is-active" : ""}`}
        onClick={() => onChange("global")}
      >
        🌐 全局默认
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={scope === "course"}
        disabled={!activeNotebookId}
        className={`sn-personalize-scope-tab${scope === "course" ? " is-active" : ""}`}
        onClick={() => onChange("course")}
        title={
          activeNotebookId
            ? `针对「${activeNotebookTitle ?? "当前课程"}」独立微调`
            : "请先在左侧选择一门课程"
        }
      >
        📚 当前课程微调
        {overrideEnabled && <span className="sn-personalize-dot" aria-label="已启用单课微调" />}
      </button>
    </div>
  )
}

type StyleFieldKey =
  | "teaching_style"
  | "answer_structure"
  | "calc_depth"
  | "pitfall_reminders"
  | "math_style"
  | "layout_density"
  | "closing_followup"

interface SelectFieldSpec<T extends string> {
  key: StyleFieldKey
  emoji: string
  label: string
  description: string
  options: readonly { value: T; label: string }[]
}

const TEACHING_FIELDS: readonly SelectFieldSpec<string>[] = [
  {
    key: "calc_depth",
    emoji: "🧭",
    label: "引导模式",
    description: "控制步骤拆解细度与分步脚手架深度",
    options: [
      { value: "standard", label: "默认分步引导（推荐）" },
      { value: "step_by_step", label: "逐层详尽推演" },
      { value: "key_equations", label: "直给结论 + 核心骨架" },
    ],
  },
  {
    key: "teaching_style",
    emoji: "🎓",
    label: "讲解语气",
    description: "整体讲解节奏与助教风格",
    options: [
      { value: "pragmatic", label: "高效务实" },
      { value: "mentor", label: "名师精讲" },
      { value: "cram", label: "考前冲刺" },
      { value: "socratic", label: "启发提问" },
      { value: "feynman", label: "通俗类比" },
      { value: "academic", label: "严谨学术" },
    ],
  },
  {
    key: "pitfall_reminders",
    emoji: "⚠️",
    label: "易错边界提醒",
    description: "主动标注定理适用前提与常见陷阱",
    options: [
      { value: "moderate", label: "适度（默认）" },
      { value: "proactive", label: "积极预警" },
      { value: "off", label: "关闭" },
    ],
  },
  {
    key: "answer_structure",
    emoji: "📑",
    label: "行文顺序",
    description: "结论与分析过程的组织顺序",
    options: [
      { value: "conclusion_first", label: "结论先行" },
      { value: "derivation_first", label: "推导先行" },
      { value: "table_framework", label: "表格框架" },
      { value: "bullet_notes", label: "考点清单" },
    ],
  },
]

const PRESENTATION_FIELDS: readonly SelectFieldSpec<string>[] = [
  {
    key: "math_style",
    emoji: "🔤",
    label: "术语与公式风格",
    description: "直觉表达与规范公式符号的平衡",
    options: [
      { value: "balanced", label: "平衡（默认）" },
      { value: "formal", label: "严谨公式与定义" },
      { value: "intuitive", label: "通俗直觉少术语" },
    ],
  },
  {
    key: "layout_density",
    emoji: "🗂️",
    label: "排版密度",
    description: "标题层级与列表紧凑度",
    options: [
      { value: "standard", label: "标准" },
      { value: "high_density", label: "高密度速览" },
      { value: "narrative", label: "连贯段落" },
    ],
  },
  {
    key: "closing_followup",
    emoji: "💬",
    label: "收尾追问",
    description: "回答末尾是否附带自测提问",
    options: [
      { value: "none", label: "关闭" },
      { value: "one_question", label: "附 1 道延伸确认题" },
    ],
  },
]

const ALL_SELECT_FIELDS: readonly SelectFieldSpec<string>[] = [
  ...TEACHING_FIELDS,
  ...PRESENTATION_FIELDS,
]

type UiRichnessMode = "auto" | "proactive" | "text_first"

const UI_RICHNESS_LABELS: Record<UiRichnessMode, string> = {
  auto: "自然混排（默认，按需配图与交互）",
  proactive: "积极配图与交互组件",
  text_first: "纯文本与公式优先",
}

function resolveUiRichnessFromSettings(
  visual: VisualPreference | null | undefined,
  interactive: ComponentScheduleMode | null | undefined,
): UiRichnessMode | null {
  if (visual === null || visual === undefined) return null
  if (visual === "text_first" || interactive === "off") return "text_first"
  if (visual === "proactive" || interactive === "proactive") return "proactive"
  return "auto"
}

function mapUiRichnessToLegacyPatch(mode: UiRichnessMode): {
  ui_preference: UiRichnessMode
  visual_preference: VisualPreference
  interactive_preference: ComponentScheduleMode
  flashcards_preference: ComponentScheduleMode
  quiz_preference: ComponentScheduleMode
} {
  if (mode === "proactive") {
    return {
      ui_preference: "proactive",
      visual_preference: "proactive",
      interactive_preference: "proactive",
      flashcards_preference: "proactive",
      quiz_preference: "proactive",
    }
  }
  if (mode === "text_first") {
    return {
      ui_preference: "text_first",
      visual_preference: "text_first",
      interactive_preference: "off",
      flashcards_preference: "manual",
      quiz_preference: "manual",
    }
  }
  return {
    ui_preference: "auto",
    visual_preference: "auto",
    interactive_preference: "auto",
    flashcards_preference: "auto",
    quiz_preference: "auto",
  }
}

interface LearningPreset {
  id: string
  emoji: string
  label: string
  hint: string
  patch: Partial<GlobalLearningSettings>
}

const LEARNING_PRESETS: readonly LearningPreset[] = [
  {
    id: "cram",
    emoji: "🔥",
    label: "考前冲刺",
    hint: "结论先行 + 高频陷阱提醒 + 随堂自测",
    patch: {
      teaching_style: "cram",
      answer_structure: "conclusion_first",
      calc_depth: "standard",
      pitfall_reminders: "proactive",
      layout_density: "high_density",
      quiz_preference: "proactive",
    },
  },
  {
    id: "concept",
    emoji: "🧩",
    label: "概念精讲",
    hint: "直觉类比 + 积极配图 + 闪卡巩固",
    patch: {
      teaching_style: "mentor",
      answer_structure: "conclusion_first",
      calc_depth: "standard",
      math_style: "balanced",
      visual_preference: "proactive",
      interactive_preference: "proactive",
      flashcards_preference: "proactive",
    },
  },
  {
    id: "problem",
    emoji: "📝",
    label: "题目实战",
    hint: "审题拆解 + 逐层剖析 + 陷阱预警",
    patch: {
      teaching_style: "pragmatic",
      answer_structure: "conclusion_first",
      calc_depth: "step_by_step",
      pitfall_reminders: "proactive",
      quiz_preference: "proactive",
      visual_preference: "auto",
    },
  },
  {
    id: "framework",
    emoji: "🏛️",
    label: "体系框架",
    hint: "对比表格 + 脉络图解 + 闪卡梳理",
    patch: {
      teaching_style: "mentor",
      answer_structure: "table_framework",
      layout_density: "high_density",
      visual_preference: "proactive",
      flashcards_preference: "proactive",
    },
  },
  {
    id: "deep",
    emoji: "🔬",
    label: "严谨深研",
    hint: "完整推导/论证 + 正式术语与公式",
    patch: {
      teaching_style: "academic",
      answer_structure: "derivation_first",
      calc_depth: "step_by_step",
      math_style: "formal",
      visual_preference: "proactive",
      interactive_preference: "proactive",
    },
  },
  {
    id: "quick",
    emoji: "⚡",
    label: "极简速查",
    hint: "要点清单 + 零废话 + 纯文字优先",
    patch: {
      teaching_style: "pragmatic",
      answer_structure: "bullet_notes",
      calc_depth: "key_equations",
      pitfall_reminders: "off",
      visual_preference: "text_first",
      interactive_preference: "manual",
      flashcards_preference: "manual",
      quiz_preference: "manual",
      layout_density: "high_density",
    },
  },
]

const EMPTY_OVERRIDE: NotebookLearningOverride = {
  enabled: false,
  teaching_style: null,
  answer_structure: null,
  calc_depth: null,
  pitfall_reminders: null,
  guidance_mode: null,
  boundary_remind: null,
  ui_preference: null,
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

function optionLabelFor(fieldKey: StyleFieldKey, value: string): string {
  const spec = ALL_SELECT_FIELDS.find((f) => f.key === fieldKey)
  return spec?.options.find((o) => o.value === value)?.label ?? value
}

export function LearningPersonalizationPanel({
  initialCourse,
  activeNotebookId,
  activeNotebookTitle,
  onQuizDefaultsSaved,
}: LearningPersonalizationPanelProps) {
  const [scope, setScope] = useState<"global" | "course">(initialCourse && activeNotebookId ? "course" : "global")
  const [globalCfg, setGlobalCfg] = useState<GlobalLearningSettings | null>(null)
  const [overrideCfg, setOverrideCfg] = useState<NotebookLearningOverride>(EMPTY_OVERRIDE)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [sharingError, setSharingError] = useState<string | null>(null)
  const currentCourse = useRef(activeNotebookId)
  currentCourse.current = activeNotebookId
  const [statusNote, setStatusNote] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [quizDefaultsDraft, setQuizDefaultsDraft] = useState<ForgeQuizDefaults | null>(null)

  const [globalInstrDraft, setGlobalInstrDraft] = useState("")
  const [globalBgDraft, setGlobalBgDraft] = useState("")
  const [courseInstrDraft, setCourseInstrDraft] = useState("")
  const [quizAutoSaveState, setQuizAutoSaveState] = useState<"idle" | "saving" | "saved">("idle")

  const latestGlobalRef = useRef<GlobalLearningSettings | null>(null)
  const latestOverrideRef = useRef<NotebookLearningOverride>(EMPTY_OVERRIDE)
  const pendingQuizDraftRef = useRef<ForgeQuizDefaults | null>(null)
  const quizSaveTimerRef = useRef<number | null>(null)
  const latestBgDraftRef = useRef("")
  const latestGlobalInstrRef = useRef("")
  const latestCourseInstrRef = useRef("")
  const onQuizDefaultsSavedRef = useRef(onQuizDefaultsSaved)
  onQuizDefaultsSavedRef.current = onQuizDefaultsSaved

  latestGlobalRef.current = globalCfg
  latestOverrideRef.current = overrideCfg
  pendingQuizDraftRef.current = quizDefaultsDraft
  latestBgDraftRef.current = globalBgDraft
  latestGlobalInstrRef.current = globalInstrDraft
  latestCourseInstrRef.current = courseInstrDraft

  // Expandable course memory preview/management inside Section 3
  const [memoryDrawerOpen, setMemoryDrawerOpen] = useState(false)
  const [memoryQuery, setMemoryQuery] = useState("")
  const [memories, setMemories] = useState<CourseMemoryItem[]>([])
  const [memoriesLoading, setMemoriesLoading] = useState(false)
  const [memoriesError, setMemoriesError] = useState<string | null>(null)

  useEffect(() => {
    if (!activeNotebookId && scope === "course") {
      setScope("global")
    }
    setMemoryDrawerOpen(false)
    setMemories([])
  }, [activeNotebookId, scope])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setSharingError(null)
    setErrorMsg(null)
    const loadPromise = activeNotebookId
      ? fetchNotebookLearningSettings(activeNotebookId, controller.signal).then((res) => {
          if (controller.signal.aborted) return
          setGlobalCfg(res.global_settings)
          setOverrideCfg(res.override)
          setGlobalInstrDraft(res.global_settings.custom_instruction)
          setGlobalBgDraft(res.global_settings.global_background_notes ?? "")
          setCourseInstrDraft(res.override.course_instruction)
        })
      : fetchGlobalLearningSettings(controller.signal).then((res) => {
          if (controller.signal.aborted) return
          setGlobalCfg(res)
          setOverrideCfg(EMPTY_OVERRIDE)
          setGlobalInstrDraft(res.custom_instruction)
          setGlobalBgDraft(res.global_background_notes ?? "")
          setCourseInstrDraft("")
        })
    loadPromise
      .then(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setErrorMsg(err instanceof Error ? err.message : "加载学习个性化设置失败。")
        setLoading(false)
      })
    return () => controller.abort()
  }, [activeNotebookId])

  useEffect(() => {
    if (!memoryDrawerOpen || !activeNotebookId) return
    const controller = new AbortController()
    setMemoriesLoading(true)
    setMemoriesError(null)
    void fetchCourseMemories(activeNotebookId, memoryQuery, controller.signal)
      .then((rows) => {
        if (controller.signal.aborted) return
        setMemories(rows)
        setMemoriesLoading(false)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setMemoriesError(err instanceof Error ? err.message : "读取课程记忆失败。")
        setMemoriesLoading(false)
      })
    return () => controller.abort()
  }, [activeNotebookId, memoryDrawerOpen, memoryQuery])

  const commitGlobal = useCallback(async (next: GlobalLearningSettings, note = "已保存全局设置") => {
    setSaving(true)
    setErrorMsg(null)
    setStatusNote(null)
    try {
      const pendingQuiz = pendingQuizDraftRef.current
      const pendingQuizValid =
        pendingQuiz !== null &&
        Object.values(pendingQuiz).every((counts) => Object.values(counts).some((c) => c > 0))
      const payloadToSave: GlobalLearningSettings =
        pendingQuizValid && next.forge_quiz_defaults === latestGlobalRef.current?.forge_quiz_defaults
          ? { ...next, forge_quiz_defaults: pendingQuiz }
          : next
      const saved = await updateGlobalLearningSettings(payloadToSave)
      latestGlobalRef.current = saved
      setGlobalCfg(saved)
      setGlobalInstrDraft(saved.custom_instruction)
      setGlobalBgDraft(saved.global_background_notes ?? "")
      if (saved.forge_quiz_defaults) {
        onQuizDefaultsSavedRef.current?.(saved.forge_quiz_defaults)
      }
      if (pendingQuizValid) {
        pendingQuizDraftRef.current = null
        setQuizDefaultsDraft(null)
        setQuizAutoSaveState("saved")
      }
      setStatusNote(note)
      return true
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "保存全局设置失败。")
      return false
    } finally {
      setSaving(false)
    }
  }, [])

  // Debounced auto-save for 默认测验题量 so edits persist even without clicking the manual button
  useEffect(() => {
    if (quizDefaultsDraft === null || !globalCfg) return
    const isValid = Object.values(quizDefaultsDraft).every((counts) =>
      Object.values(counts).some((count) => count > 0),
    )
    if (!isValid) return
    if (quizSaveTimerRef.current !== null) {
      window.clearTimeout(quizSaveTimerRef.current)
    }
    setQuizAutoSaveState("saving")
    const draftSnapshot = quizDefaultsDraft
    quizSaveTimerRef.current = window.setTimeout(() => {
      quizSaveTimerRef.current = null
      const base = latestGlobalRef.current
      if (!base) return
      void commitGlobal(
        { ...base, forge_quiz_defaults: draftSnapshot },
        "已自动保存默认测验题量",
      ).then((ok) => {
        if (ok) {
          setQuizDefaultsDraft((cur) => (cur === draftSnapshot ? null : cur))
          setQuizAutoSaveState("saved")
          onQuizDefaultsSavedRef.current?.(draftSnapshot)
        }
      })
    }, 320)
    return () => {
      if (quizSaveTimerRef.current !== null) {
        window.clearTimeout(quizSaveTimerRef.current)
        quizSaveTimerRef.current = null
      }
    }
  }, [quizDefaultsDraft, globalCfg, commitGlobal])

  // Flush any pending quiz defaults or dirty text drafts immediately on unmount (e.g. closing Settings quickly)
  useEffect(() => {
    return () => {
      if (quizSaveTimerRef.current !== null) {
        window.clearTimeout(quizSaveTimerRef.current)
        quizSaveTimerRef.current = null
      }
      const base = latestGlobalRef.current
      if (base) {
        const patch: Partial<GlobalLearningSettings> = {}
        const pq = pendingQuizDraftRef.current
        if (
          pq &&
          Object.values(pq).every((counts) => Object.values(counts).some((c) => c > 0))
        ) {
          patch.forge_quiz_defaults = pq
        }
        const bgTrim = latestBgDraftRef.current.trim()
        if (bgTrim !== (base.global_background_notes ?? "").trim()) {
          patch.global_background_notes = bgTrim
        }
        const instrVal = latestGlobalInstrRef.current
        if (instrVal !== base.custom_instruction) {
          patch.custom_instruction = instrVal
        }
        if (Object.keys(patch).length > 0) {
          if (patch.forge_quiz_defaults) {
            onQuizDefaultsSavedRef.current?.(patch.forge_quiz_defaults)
          }
          void updateGlobalLearningSettings({ ...base, ...patch }).catch(() => {})
        }
      }
      if (activeNotebookId) {
        const ov = latestOverrideRef.current
        if (latestCourseInstrRef.current !== ov.course_instruction && ov.enabled) {
          void updateNotebookLearningSettings(activeNotebookId, {
            ...ov,
            course_instruction: latestCourseInstrRef.current,
          }).catch(() => {})
        }
      }
    }
  }, [activeNotebookId])

  const commitSharing = async (share: boolean) => {
    if (!activeNotebookId || saving) return
    setSaving(true)
    setSharingError(null)
    setStatusNote(null)
    try {
      const saved = await updateCourseSharing(activeNotebookId, share)
      if (currentCourse.current !== activeNotebookId) return
      setOverrideCfg(prev => ({ ...prev, share_across_providers: saved.effective.share_across_providers }))
    } catch (err: unknown) {
      if (currentCourse.current === activeNotebookId) {
        setSharingError(err instanceof Error ? err.message : "共享设置保存失败，请重试。")
      }
    } finally {
      setSaving(false)
    }
  }

  const commitCourse = useCallback(
    async (next: NotebookLearningOverride, note = "已保存本课程微调") => {
      if (!activeNotebookId) return
      setSaving(true)
      setErrorMsg(null)
      setStatusNote(null)
      try {
        const res = await updateNotebookLearningSettings(activeNotebookId, next)
        setGlobalCfg(res.global_settings)
        setOverrideCfg(res.override)
        setCourseInstrDraft(res.override.course_instruction)
        setStatusNote(note)
      } catch (err: unknown) {
        setErrorMsg(err instanceof Error ? err.message : "保存课程微调失败。")
      } finally {
        setSaving(false)
      }
    },
    [activeNotebookId],
  )

  const handleResetCourseOverride = useCallback(async () => {
    if (!activeNotebookId) return
    setSaving(true)
    setErrorMsg(null)
    setStatusNote(null)
    try {
      const res = await resetNotebookLearningSettings(activeNotebookId)
      setGlobalCfg(res.global_settings)
      setOverrideCfg(res.override)
      setCourseInstrDraft("")
      setStatusNote("已重置为继承全局设置")
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "重置课程微调失败。")
    } finally {
      setSaving(false)
    }
  }, [activeNotebookId])

  const applyPreset = (preset: LearningPreset) => {
    if (!globalCfg || saving) return
    if (scope === "global") {
      void commitGlobal(
        { ...globalCfg, ...preset.patch },
        `已应用「${preset.emoji} ${preset.label}」预设`,
      )
    } else {
      const nextOverride: NotebookLearningOverride = {
        ...overrideCfg,
        enabled: true,
        ...(preset.patch.teaching_style !== undefined
          ? { teaching_style: preset.patch.teaching_style }
          : {}),
        ...(preset.patch.answer_structure !== undefined
          ? { answer_structure: preset.patch.answer_structure }
          : {}),
        ...(preset.patch.calc_depth !== undefined
          ? { calc_depth: preset.patch.calc_depth }
          : {}),
        ...(preset.patch.pitfall_reminders !== undefined
          ? { pitfall_reminders: preset.patch.pitfall_reminders }
          : {}),
        ...(preset.patch.math_style !== undefined
          ? { math_style: preset.patch.math_style }
          : {}),
        ...(preset.patch.visual_preference !== undefined
          ? { visual_preference: preset.patch.visual_preference }
          : {}),
        ...(preset.patch.interactive_preference !== undefined
          ? { interactive_preference: preset.patch.interactive_preference }
          : {}),
        ...(preset.patch.flashcards_preference !== undefined
          ? { flashcards_preference: preset.patch.flashcards_preference }
          : {}),
        ...(preset.patch.quiz_preference !== undefined
          ? { quiz_preference: preset.patch.quiz_preference }
          : {}),
        ...(preset.patch.layout_density !== undefined
          ? { layout_density: preset.patch.layout_density }
          : {}),
      }
      void commitCourse(
        nextOverride,
        `已为本课应用「${preset.emoji} ${preset.label}」预设`,
      )
    }
  }

  if (loading || !globalCfg) {
    return (
      <div className="sn-personalize-panel" data-testid="learning-personalization-panel">
        <p className="sn-settings-muted">正在加载学习个性化配置…</p>
      </div>
    )
  }

  const isCourseScope = scope === "course" && Boolean(activeNotebookId)
  const courseDisabled = isCourseScope && !overrideCfg.enabled
  const quizDefaults = quizDefaultsDraft ?? globalCfg.forge_quiz_defaults ?? BUILTIN_QUIZ_DEFAULTS
  const validQuizDefaults = Object.values(quizDefaults).every((counts) =>
    Object.values(counts).some((count) => count > 0),
  )

  const globalUiRichness =
    resolveUiRichnessFromSettings(globalCfg.visual_preference, globalCfg.interactive_preference) ??
    "auto"
  const courseUiRichness = resolveUiRichnessFromSettings(
    overrideCfg.visual_preference,
    overrideCfg.interactive_preference,
  )

  const renderSelectFieldRow = (field: SelectFieldSpec<string>) => {
    const globalVal = globalCfg[field.key]
    const courseVal = overrideCfg[field.key]
    const selectValue = isCourseScope ? (courseVal ?? "__inherit__") : globalVal
    return (
      <div key={field.key} className="sn-personalize-row">
        <div className="sn-personalize-row-info">
          <label
            htmlFor={`lp-${scope}-${field.key}`}
            className="sn-personalize-row-title"
            title={field.description}
          >
            <span className="sn-personalize-emoji" aria-hidden="true">
              {field.emoji}
            </span>
            <span>{field.label}</span>
          </label>
        </div>
        <select
          id={`lp-${scope}-${field.key}`}
          className="sn-personalize-select"
          disabled={saving || courseDisabled}
          value={selectValue}
            onChange={(e) => {
              const val = e.target.value
              const syncExtras: Record<string, unknown> = {}
              if (field.key === "pitfall_reminders") {
                syncExtras.boundary_remind = val === "__inherit__" ? null : val
              } else if (field.key === "calc_depth") {
                syncExtras.guidance_mode =
                  val === "__inherit__"
                    ? null
                    : val === "key_equations"
                      ? "direct"
                      : "step_by_step"
              }
              if (isCourseScope) {
                void commitCourse({
                  ...overrideCfg,
                  [field.key]: val === "__inherit__" ? null : val,
                  ...syncExtras,
                })
              } else {
                void commitGlobal({
                  ...globalCfg,
                  [field.key]: val,
                  ...syncExtras,
                })
              }
            }}
        >
          {isCourseScope && (
            <option value="__inherit__">
              继承全局（{optionLabelFor(field.key, globalVal)}）
            </option>
          )}
          {field.options.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      </div>
    )
  }

  return (
    <div className="sn-personalize-root" data-testid="learning-personalization-panel">
      {/* Scope Switcher: Global vs Per-Course Override */}
      <ScopeBarSliding scope={scope} activeNotebookId={activeNotebookId} activeNotebookTitle={activeNotebookTitle} overrideEnabled={overrideCfg.enabled} onChange={(next) => { setScope(next); setStatusNote(null) }} />

      {isCourseScope && (
        <div className="sn-personalize-course-banner">
          <label className="sn-personalize-switch-label">
            <input
              type="checkbox"
              checked={overrideCfg.enabled}
              disabled={saving}
              onChange={(e) =>
                void commitCourse(
                  { ...overrideCfg, enabled: e.target.checked },
                  e.target.checked ? "已开启本课独立微调" : "已关闭本课微调（恢复继承全局）",
                )
              }
            />
            <span>
              为「{activeNotebookTitle ?? "当前课程"}」开启独立配置（未单独修改的项自动继承全局）
            </span>
          </label>
          {overrideCfg.enabled && (
            <button
              type="button"
              className="sn-btn"
              disabled={saving}
              onClick={() => void handleResetCourseOverride()}
            >
              重置为全局
            </button>
          )}
        </div>
      )}

      {isCourseScope && (
        <div className="sn-personalize-section-card" data-testid="course-sharing">
          <div className="sn-personalize-row">
            <div className="sn-personalize-row-info">
              <label htmlFor="lp-course-sharing" className="sn-personalize-row-title">跨模型学习记忆</label>
              <div className="sn-personalize-row-desc" id="lp-sharing-description">
                {overrideCfg.share_across_providers === false
                  ? "按平台隔离对话和问答摘要。切换平台后，需要重新说明前文。"
                  : "切换模型时，本次对话的相关历史、课程记忆和学情可能发送给所选平台及已配置的备用平台。"}
                仅对本课程生效，与教学风格设置相互独立。
              </div>
            </div>
            <select
              id="lp-course-sharing"
              aria-describedby="lp-sharing-description"
              className="sn-personalize-select"
              disabled={saving || overrideCfg.share_across_providers == null}
              value={overrideCfg.share_across_providers === false ? "isolated" : "shared"}
              onChange={e => void commitSharing(e.target.value === "shared")}
            >
              <option value="shared">本课程内共享（推荐）</option>
              <option value="isolated">按模型平台隔离</option>
            </select>
          </div>
          {sharingError && <p role="alert">{sharingError}</p>}
        </div>
      )}

      {/* Quick Presets */}
      <div className="sn-personalize-section-card">
        <div className="sn-personalize-section-head">
          <span className="sn-personalize-section-title">🚀 快捷预设</span>
          <span className="sn-personalize-section-sub">一键切换适用当前学习场景的组合配置</span>
        </div>
        <div className="sn-personalize-preset-grid">
          {LEARNING_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              className="sn-personalize-preset-card"
              disabled={saving}
              title={preset.hint}
              onClick={() => applyPreset(preset)}
            >
              <span className="sn-personalize-preset-top">
                <span aria-hidden="true">{preset.emoji}</span>
                <strong>{preset.label}</strong>
              </span>
              <span className="sn-personalize-preset-hint">{preset.hint}</span>
            </button>
          ))}
        </div>
      </div>

      {/* Section 1: 教学与引导方式 */}
      <section
        className={`sn-personalize-section-card${courseDisabled ? " is-dimmed" : ""}`}
        aria-label="教学与引导方式"
        data-personalize-section="guidance"
      >
        <div className="sn-personalize-section-head">
          <span className="sn-personalize-section-title">🎯 教学与引导方式</span>
          <span className="sn-personalize-section-sub">默认标准分步 + 适度易错边界提醒</span>
        </div>
        <div className="sn-personalize-list">
          {TEACHING_FIELDS.map(renderSelectFieldRow)}
        </div>
      </section>

      {/* Section 2: 表达与可视化呈现 */}
      <section
        className={`sn-personalize-section-card${courseDisabled ? " is-dimmed" : ""}`}
        aria-label="表达与可视化呈现"
        data-personalize-section="presentation"
      >
        <div className="sn-personalize-section-head">
          <span className="sn-personalize-section-title">📐 表达与可视化呈现</span>
          <span className="sn-personalize-section-sub">自然混排文本、图表与交互组件风格</span>
        </div>
        <div className="sn-personalize-list">
          <div className="sn-personalize-row">
            <div className="sn-personalize-row-info">
              <label
                htmlFor={`lp-${scope}-ui_richness`}
                className="sn-personalize-row-title"
                title="合并控制流程图、统计图、可调参实验与随堂自测的自动触发倾向"
              >
                <span className="sn-personalize-emoji" aria-hidden="true">📊</span>
                <span>回答交互与图表偏好</span>
              </label>
            </div>
            <select
              id={`lp-${scope}-ui_richness`}
              data-testid="ui-preference-select"
              className="sn-personalize-select"
              disabled={saving || courseDisabled}
              value={isCourseScope ? (courseUiRichness ?? "__inherit__") : globalUiRichness}
              onChange={(e) => {
                const val = e.target.value
                if (isCourseScope) {
                  if (val === "__inherit__") {
                    void commitCourse({
                      ...overrideCfg,
                      ui_preference: null,
                      visual_preference: null,
                      interactive_preference: null,
                      flashcards_preference: null,
                      quiz_preference: null,
                    })
                  } else {
                    void commitCourse({
                      ...overrideCfg,
                      ...mapUiRichnessToLegacyPatch(val as UiRichnessMode),
                    })
                  }
                } else {
                  void commitGlobal({
                    ...globalCfg,
                    ...mapUiRichnessToLegacyPatch(val as UiRichnessMode),
                  })
                }
              }}
            >
              {isCourseScope && (
                <option value="__inherit__">
                  继承全局（{UI_RICHNESS_LABELS[globalUiRichness]}）
                </option>
              )}
              {(Object.keys(UI_RICHNESS_LABELS) as UiRichnessMode[]).map((mode) => (
                <option key={mode} value={mode}>
                  {UI_RICHNESS_LABELS[mode]}
                </option>
              ))}
            </select>
          </div>

          {PRESENTATION_FIELDS.map(renderSelectFieldRow)}

          {!isCourseScope && (
            <div className="sn-personalize-row">
              <div className="sn-personalize-row-info">
                <label
                  htmlFor="lp-global-followup"
                  className="sn-personalize-row-title"
                  title="回复后显示可编辑或直接发送的追问建议"
                >
                  <span className="sn-personalize-emoji" aria-hidden="true">💡</span>
                  <span>预测下一问</span>
                </label>
              </div>
              <select
                id="lp-global-followup"
                data-testid="followup-suggestion-select"
                className="sn-personalize-select"
                disabled={saving}
                value={globalCfg.followup_suggestion_enabled ? "on" : "off"}
                onChange={(e) =>
                  void commitGlobal({
                    ...globalCfg,
                    followup_suggestion_enabled: e.target.value === "on",
                  })
                }
              >
                <option value="on">开启</option>
                <option value="off">关闭</option>
              </select>
            </div>
          )}
        </div>
      </section>

      {/* Section 3: 学情画像与课程记忆入口 */}
      <section
        className={`sn-personalize-section-card${courseDisabled ? " is-dimmed" : ""}`}
        aria-label="学情画像与课程记忆入口"
        data-personalize-section="memory"
      >
        <div className="sn-personalize-section-head">
          <span className="sn-personalize-section-title">🧠 学情画像与课程记忆入口</span>
          <span className="sn-personalize-section-sub">按课程严格隔离，可随时检索与清理</span>
        </div>
        <div className="sn-personalize-list">
          <div className="sn-personalize-row">
            <div className="sn-personalize-row-info">
              <label
                htmlFor={`lp-${scope}-memory`}
                className="sn-personalize-row-title"
                title="跨会话衔接本课已问过的考点（按课程隔离）"
              >
                <span className="sn-personalize-emoji" aria-hidden="true">🧩</span>
                <span>课程记忆</span>
              </label>
            </div>
            <select
              id={`lp-${scope}-memory`}
              className="sn-personalize-select"
              disabled={saving || courseDisabled}
              value={
                isCourseScope
                  ? overrideCfg.memory_enabled === null
                    ? "__inherit__"
                    : overrideCfg.memory_enabled
                      ? "on"
                      : "off"
                  : globalCfg.memory_enabled
                    ? "on"
                    : "off"
              }
              onChange={(e) => {
                const val = e.target.value
                if (isCourseScope) {
                  void commitCourse({
                    ...overrideCfg,
                    memory_enabled: val === "__inherit__" ? null : val === "on",
                  })
                } else {
                  void commitGlobal({ ...globalCfg, memory_enabled: val === "on" })
                }
              }}
            >
              {isCourseScope && (
                <option value="__inherit__">
                  继承全局（{globalCfg.memory_enabled ? "开启" : "关闭"}）
                </option>
              )}
              <option value="on">开启</option>
              <option value="off">关闭</option>
            </select>
          </div>

          <div className="sn-personalize-row">
            <div className="sn-personalize-row-info">
              <label
                htmlFor={`lp-${scope}-deliberate-guidance`}
                className="sn-personalize-row-title"
                title="默认温和关联提醒；切换主动巩固后，对话触及旧盲区可顺手附 1 道 10 秒快速辨析"
              >
                <span className="sn-personalize-emoji" aria-hidden="true">🩺</span>
                <span>薄弱点提醒力度</span>
              </label>
            </div>
            <select
              id={`lp-${scope}-deliberate-guidance`}
              className="sn-personalize-select"
              disabled={saving || courseDisabled}
              data-testid="setting-deliberate-guidance-select"
              value={
                isCourseScope
                  ? overrideCfg.deliberate_memory_guidance == null
                    ? "__inherit__"
                    : overrideCfg.deliberate_memory_guidance
                      ? "on"
                      : "off"
                  : globalCfg.deliberate_memory_guidance
                    ? "on"
                    : "off"
              }
              onChange={(e) => {
                const val = e.target.value
                if (isCourseScope) {
                  void commitCourse({
                    ...overrideCfg,
                    deliberate_memory_guidance: val === "__inherit__" ? null : val === "on",
                  })
                } else {
                  void commitGlobal({
                    ...globalCfg,
                    deliberate_memory_guidance: val === "on",
                  })
                }
              }}
            >
              {isCourseScope && (
                <option value="__inherit__">
                  继承全局（{globalCfg.deliberate_memory_guidance ? "主动巩固" : "温和提醒"}）
                </option>
              )}
              <option value="off">温和关联提醒（默认）</option>
              <option value="on">主动巩固（附 10 秒小辨析）</option>
            </select>
          </div>

          {!isCourseScope && (
            <>
              <div className="sn-personalize-row">
                <div className="sn-personalize-row-info">
                  <label
                    htmlFor="lp-global-memory-auto-extract"
                    className="sn-personalize-row-title"
                    title="满 4 轮新问答后台轻量提炼盲区与更新学情简报；测试库与未启用学科的杂项课自动跳过"
                  >
                    <span className="sn-personalize-emoji" aria-hidden="true">🔄</span>
                    <span>对话盲区后台自动提炼</span>
                  </label>
                </div>
                <select
                  id="lp-global-memory-auto-extract"
                  className="sn-personalize-select"
                  disabled={saving}
                  data-testid="setting-memory-auto-extract-select"
                  value={globalCfg.memory_auto_extract_enabled === false ? "off" : "on"}
                  onChange={(e) =>
                    void commitGlobal({
                      ...globalCfg,
                      memory_auto_extract_enabled: e.target.value === "on",
                    })
                  }
                >
                  <option value="on">满 4 轮自动提炼（默认）</option>
                  <option value="off">仅手动点击整理</option>
                </select>
              </div>

              <div className="sn-personalize-instruction">
                <label htmlFor="lp-global-background-notes" className="sn-personalize-row-title">
                  <span>跨课程全局基础与思维偏好（仅手动维护，不做跨课自动归纳）</span>
                </label>
                <textarea
                  id="lp-global-background-notes"
                  className="sn-personalize-textarea"
                  rows={2}
                  maxLength={400}
                  disabled={saving}
                  placeholder="例如：微积分与线性代数基础较好；看推导时偏好先给直觉和几何含义，再展开严格符号证明。"
                  value={globalBgDraft}
                  onChange={(e) => setGlobalBgDraft(e.target.value)}
                  onBlur={() => {
                    const trimmed = globalBgDraft.trim()
                    if (trimmed !== (globalCfg.global_background_notes ?? "").trim()) {
                      void commitGlobal(
                        { ...globalCfg, global_background_notes: trimmed },
                        "已自动保存全局基础与思维偏好",
                      )
                    }
                  }}
                />
                <div className="sn-personalize-instruction-foot">
                  <span>{globalBgDraft.length} / 400 字</span>
                  <button
                    type="button"
                    className="sn-btn sn-btn-secondary sn-btn-sm"
                    disabled={saving || globalBgDraft === (globalCfg.global_background_notes ?? "")}
                    onClick={() =>
                      void commitGlobal(
                        { ...globalCfg, global_background_notes: globalBgDraft.trim() },
                        "已保存全局基础与思维偏好",
                      )
                    }
                  >
                    保存全局画像
                  </button>
                </div>
              </div>
            </>
          )}

          {activeNotebookId && (
            <div className="sn-personalize-memory-entry">
              <div className="sn-personalize-memory-entry-bar">
                <button
                  type="button"
                  className="sn-btn sn-btn-secondary sn-btn-sm"
                  aria-expanded={memoryDrawerOpen}
                  onClick={() => setMemoryDrawerOpen((open) => !open)}
                >
                  {memoryDrawerOpen
                    ? "收起本课记忆条目"
                    : `查看 / 管理「${activeNotebookTitle ?? "当前课程"}」记忆`}
                </button>
              </div>
              {memoryDrawerOpen && (
                <div className="sn-personalize-memory-drawer" data-testid="personalize-memory-drawer">
                  <div className="sn-personalize-memory-toolbar">
                    <input
                      type="search"
                      className="sn-personalize-memory-search"
                      aria-label="筛选课程记忆"
                      placeholder="按考点或问题关键词筛选…"
                      value={memoryQuery}
                      onChange={(e) => setMemoryQuery(e.target.value)}
                    />
                    {memories.length > 0 && (
                      <HoldConfirmButton
                        label="清空本课记忆"
                        holdingLabel="继续按住清空…"
                        doneLabel="已清空"
                        hintText="长按以清空当前课程全部记忆条目"
                        onConfirm={async () => {
                          if (!activeNotebookId) return
                          try {
                            await clearCourseMemories(activeNotebookId)
                            setMemories([])
                          } catch (err) {
                            setMemoriesError(
                              err instanceof Error ? err.message : "清空记忆失败。",
                            )
                          }
                        }}
                      />
                    )}
                  </div>
                  {memoriesLoading ? (
                    <p className="sn-personalize-muted">正在加载本课记忆…</p>
                  ) : memoriesError ? (
                    <p className="sn-personalize-error" role="alert">
                      {memoriesError}
                    </p>
                  ) : memories.length === 0 ? (
                    <p className="sn-personalize-muted">当前课程尚无已沉淀记忆条目。</p>
                  ) : (
                    <ul className="sn-personalize-memory-list">
                      {memories.map((mem) => (
                        <li key={mem.id} className="sn-personalize-memory-item">
                          <div className="sn-personalize-memory-item-text">
                            <strong>{mem.topic_summary || mem.question}</strong>
                            <span>{mem.key_takeaway}</span>
                          </div>
                          <button
                            type="button"
                            className="sn-btn sn-btn-sm sn-btn-secondary"
                            aria-label={`删除记忆 ${mem.topic_summary || mem.question}`}
                            onClick={() => {
                              if (!activeNotebookId) return
                              void deleteCourseMemory(activeNotebookId, mem.id)
                                .then(() =>
                                  setMemories((prev) => prev.filter((item) => item.id !== mem.id)),
                                )
                                .catch((err) =>
                                  setMemoriesError(
                                    err instanceof Error ? err.message : "删除记忆失败。",
                                  ),
                                )
                            }}
                          >
                            删除
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="sn-personalize-custom-block">
            <div className="sn-personalize-custom-head">
              <label htmlFor={`lp-${scope}-instr`} className="sn-personalize-row-title">
                <span aria-hidden="true">✍️</span>
                <span>{isCourseScope ? "本课补充指令" : "自定义指令"}</span>
              </label>
              <span className="sn-personalize-counter">
                {(isCourseScope ? courseInstrDraft : globalInstrDraft).length} / 1000
              </span>
            </div>
            <textarea
              id={`lp-${scope}-instr`}
              className="sn-personalize-textarea"
              rows={3}
              maxLength={1000}
              disabled={saving || courseDisabled}
              placeholder={
                isCourseScope
                  ? "输入仅对当前课程生效的额外要求…"
                  : "输入全局附加要求（如讲解偏好、重点方向）…"
              }
              value={isCourseScope ? courseInstrDraft : globalInstrDraft}
              onChange={(e) => {
                if (isCourseScope) setCourseInstrDraft(e.target.value)
                else setGlobalInstrDraft(e.target.value)
              }}
              onBlur={() => {
                if (isCourseScope) {
                  if (!courseDisabled && courseInstrDraft !== overrideCfg.course_instruction) {
                    void commitCourse(
                      { ...overrideCfg, course_instruction: courseInstrDraft },
                      "已自动保存本课专属指令",
                    )
                  }
                } else if (globalInstrDraft !== globalCfg.custom_instruction) {
                  void commitGlobal(
                    { ...globalCfg, custom_instruction: globalInstrDraft },
                    "已自动保存全局自定义指令",
                  )
                }
              }}
            />
            <div className="sn-personalize-custom-actions">
              <button
                type="button"
                className="sn-btn sn-btn-primary"
                disabled={saving || courseDisabled}
                onClick={() => {
                  if (isCourseScope) {
                    void commitCourse(
                      { ...overrideCfg, course_instruction: courseInstrDraft },
                      "已保存本课专属指令",
                    )
                  } else {
                    void commitGlobal(
                      { ...globalCfg, custom_instruction: globalInstrDraft },
                      "已保存全局自定义指令",
                    )
                  }
                }}
              >
                {saving ? "正在保存…" : "保存指令"}
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* Section 4: 工作台与练习默认参数 */}
      <section
        className={`sn-personalize-section-card${courseDisabled ? " is-dimmed" : ""}`}
        aria-label="工作台与练习默认参数"
        data-personalize-section="workbench"
      >
        <div className="sn-personalize-section-head">
          <span className="sn-personalize-section-title">⚡ 工作台与练习默认参数</span>
          <span className="sn-personalize-section-sub">Forge 出题难度、闪卡上限与上下文容量</span>
        </div>
        <div className="sn-personalize-list">
          <div className="sn-personalize-row sn-personalize-row-stack">
            <div className="sn-personalize-row-info">
              <span
                className="sn-personalize-row-title"
                title="控制模拟试卷、交互刷题与闪卡的默认难度"
              >
                <span className="sn-personalize-emoji" aria-hidden="true">🎚️</span>
                <span>Forge 默认难度</span>
              </span>
            </div>
            <NotchSlider
              compact
              showHint
              ariaLabel="Forge 默认难度"
              testId="forge-difficulty-select"
              disabled={saving || courseDisabled}
              value={
                isCourseScope
                  ? (overrideCfg.forge_default_difficulty ?? "__inherit__")
                  : (globalCfg.forge_default_difficulty ?? "default")
              }
              options={[
                ...(isCourseScope
                  ? [
                      {
                        value: "__inherit__",
                        label: `继承全局（${FORGE_DIFFICULTY_LABELS[globalCfg.forge_default_difficulty ?? "default"]}）`,
                        shortLabel: "继承",
                        hint: `跟随全局默认（${FORGE_DIFFICULTY_LABELS[globalCfg.forge_default_difficulty ?? "default"]}）`,
                      },
                    ]
                  : []),
                ...(Object.keys(FORGE_DIFFICULTY_LABELS) as ForgeDifficulty[]).map((lvl) => ({
                  value: lvl,
                  label: FORGE_DIFFICULTY_LABELS[lvl],
                  shortLabel: lvl === "default" ? "默认" : lvl,
                  hint: FORGE_DIFFICULTY_LABELS[lvl],
                })),
              ]}
              onChange={(val) => {
                if (isCourseScope) {
                  void commitCourse({
                    ...overrideCfg,
                    forge_default_difficulty:
                      val === "__inherit__" ? null : (val as ForgeDifficulty),
                  })
                } else {
                  void commitGlobal({
                    ...globalCfg,
                    forge_default_difficulty: val as ForgeDifficulty,
                  })
                }
              }}
            />
          </div>

          {!isCourseScope && (
            <div className="sn-personalize-quiz-defaults">
              <h3 className="sn-personalize-row-title">默认测验题量</h3>
              {(["instant", "mock"] as const).map((mode) => (
                <fieldset key={mode} className="sn-personalize-quiz-mode">
                  <legend>{mode === "instant" ? "即时刷题" : "模拟小测"}</legend>
                  <div className="sn-personalize-quiz-counts">
                    {(Object.keys(BUILTIN_QUIZ_DEFAULTS[mode]) as Exclude<QuizQuestionType, "short_answer">[]).map((type) => (
                      <div key={type} className="sn-forge-field">
                        <span>{QUIZ_QUESTION_TYPE_LABELS[type]}</span>
                        <NumberStepper
                          value={quizDefaults[mode][type]}
                          max={QUIZ_COUNT_LIMITS[mode]}
                          ariaLabel={`${mode === "instant" ? "即时刷题" : "模拟小测"}默认${QUIZ_QUESTION_TYPE_LABELS[type]}`}
                          unit="题"
                          compact
                          disabled={saving}
                          onChange={(count) =>
                            setQuizDefaultsDraft((prev) => {
                              const current = prev ?? quizDefaults
                              return { ...current, [mode]: { ...current[mode], [type]: count } }
                            })
                          }
                        />
                      </div>
                    ))}
                  </div>
                </fieldset>
              ))}
              <div className="sn-personalize-custom-actions">
                <button
                  type="button"
                  className="sn-personalize-preset-btn"
                  disabled={saving || !validQuizDefaults || quizDefaultsDraft === null}
                  onClick={async () => {
                    if (
                      await commitGlobal(
                        { ...globalCfg, forge_quiz_defaults: quizDefaults },
                        "已保存默认测验题量",
                      )
                    ) {
                      setQuizDefaultsDraft(null)
                      setQuizAutoSaveState("saved")
                      onQuizDefaultsSaved?.(quizDefaults)
                    }
                  }}
                >
                  保存默认题量
                </button>
                {!validQuizDefaults ? (
                  <span role="status">每种模式至少设置 1 题。</span>
                ) : quizAutoSaveState === "saving" ? (
                  <span className="sn-settings-muted" role="status">正在自动保存…</span>
                ) : quizAutoSaveState === "saved" ? (
                  <span className="sn-settings-muted" role="status">修改已自动保存</span>
                ) : (
                  <span className="sn-settings-muted">修改数值后将自动保存</span>
                )}
              </div>
            </div>
          )}

          {!isCourseScope && (
            <div className="sn-personalize-row">
              <div className="sn-personalize-row-info">
                <label
                  htmlFor="lp-global-flashcard-limit"
                  className="sn-personalize-row-title"
                  title="限制 FSRS 闪卡盒每日新推卡片数量"
                >
                  <span className="sn-personalize-emoji" aria-hidden="true">🃏</span>
                  <span>每日新卡上限</span>
                </label>
              </div>
              <select
                id="lp-global-flashcard-limit"
                data-testid="flashcard-limit-select"
                className="sn-personalize-select"
                disabled={saving}
                value={String(globalCfg.flashcard_daily_new_limit ?? 20)}
                onChange={(e) =>
                  void commitGlobal({
                    ...globalCfg,
                    flashcard_daily_new_limit: Number(e.target.value) || 20,
                  })
                }
              >
                <option value="10">10 张 / 天</option>
                <option value="20">20 张 / 天</option>
                <option value="30">30 张 / 天</option>
                <option value="50">50 张 / 天</option>
              </select>
            </div>
          )}

          <div className="sn-personalize-row">
            <div className="sn-personalize-row-info">
              <label
                htmlFor={`lp-${scope}-context_tier`}
                className="sn-personalize-row-title"
                title="多轮对话保留的历史字数与轮数上限"
              >
                <span className="sn-personalize-emoji" aria-hidden="true">🪟</span>
                <span>上下文容量</span>
              </label>
            </div>
            <select
              id={`lp-${scope}-context_tier`}
              className="sn-personalize-select"
              disabled={saving || courseDisabled}
              value={isCourseScope ? (overrideCfg.context_tier ?? "__inherit__") : globalCfg.context_tier}
              onChange={(e) => {
                const val = e.target.value
                if (isCourseScope) {
                  void commitCourse({
                    ...overrideCfg,
                    context_tier: val === "__inherit__" ? null : (val as ContextTier),
                  })
                } else {
                  void commitGlobal({ ...globalCfg, context_tier: val as ContextTier })
                }
              }}
            >
              {isCourseScope && (
                <option value="__inherit__">
                  继承全局（{CONTEXT_TIER_LABELS[globalCfg.context_tier].label}）
                </option>
              )}
              {(Object.keys(CONTEXT_TIER_LABELS) as ContextTier[]).map((tier) => (
                <option key={tier} value={tier}>
                  {CONTEXT_TIER_LABELS[tier].label}（{CONTEXT_TIER_LABELS[tier].detail}）
                </option>
              ))}
            </select>
          </div>

          <div className="sn-personalize-row">
            <div className="sn-personalize-row-info">
              <label
                htmlFor={`lp-${scope}-auto_compact`}
                className="sn-personalize-row-title"
                title="达到 85% 时本机自动压缩旧轮次"
              >
                <span className="sn-personalize-emoji" aria-hidden="true">🗜️</span>
                <span>自动压缩</span>
              </label>
            </div>
            <select
              id={`lp-${scope}-auto_compact`}
              className="sn-personalize-select"
              disabled={saving || courseDisabled}
              value={
                isCourseScope
                  ? overrideCfg.auto_compact_enabled === null
                    ? "__inherit__"
                    : overrideCfg.auto_compact_enabled
                      ? "on"
                      : "off"
                  : globalCfg.auto_compact_enabled
                    ? "on"
                    : "off"
              }
              onChange={(e) => {
                const val = e.target.value
                if (isCourseScope) {
                  void commitCourse({
                    ...overrideCfg,
                    auto_compact_enabled: val === "__inherit__" ? null : val === "on",
                  })
                } else {
                  void commitGlobal({ ...globalCfg, auto_compact_enabled: val === "on" })
                }
              }}
            >
              {isCourseScope && (
                <option value="__inherit__">
                  继承全局（{globalCfg.auto_compact_enabled ? "开启" : "关闭"}）
                </option>
              )}
              <option value="on">自动</option>
              <option value="off">仅手动</option>
            </select>
          </div>

          {!isCourseScope && (
            <>
              <div className="sn-personalize-row">
                <div className="sn-personalize-row-info">
                  <label
                    htmlFor="lp-global-restore"
                    className="sn-personalize-row-title"
                    title="重启时回到上次打开的课程与会话"
                  >
                    <span className="sn-personalize-emoji" aria-hidden="true">🔄</span>
                    <span>恢复上次会话</span>
                  </label>
                </div>
                <select
                  id="lp-global-restore"
                  className="sn-personalize-select"
                  disabled={saving}
                  value={globalCfg.restore_last_session ? "on" : "off"}
                  onChange={(e) =>
                    void commitGlobal({
                      ...globalCfg,
                      restore_last_session: e.target.value === "on",
                    })
                  }
                >
                  <option value="on">自动恢复</option>
                  <option value="off">从起始页开始</option>
                </select>
              </div>

              <div className="sn-personalize-row">
                <div className="sn-personalize-row-info">
                  <label
                    htmlFor="lp-global-src-policy"
                    className="sn-personalize-row-title"
                    title="新建会话时的默认资料勾选策略"
                  >
                    <span className="sn-personalize-emoji" aria-hidden="true">📎</span>
                    <span>新会话资料勾选</span>
                  </label>
                </div>
                <select
                  id="lp-global-src-policy"
                  className="sn-personalize-select"
                  disabled={saving}
                  value={globalCfg.new_conversation_source_policy}
                  onChange={(e) =>
                    void commitGlobal({
                      ...globalCfg,
                      new_conversation_source_policy: e.target
                        .value as NewConversationSourcePolicy,
                    })
                  }
                >
                  <option value="last_selected">沿用上次</option>
                  <option value="all_ready">自动全选</option>
                  <option value="none">手动勾选</option>
                </select>
              </div>
            </>
          )}
        </div>
      </section>

      {statusNote && (
        <p className="sn-personalize-status" role="status">
          {statusNote}
        </p>
      )}
      {errorMsg && (
        <p className="sn-form-error" role="alert">
          {errorMsg}
        </p>
      )}
    </div>
  )
}
