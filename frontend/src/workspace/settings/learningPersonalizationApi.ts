import { GLOBAL_COMPOSER_PREF_KEY } from "../modelPreferences"
import { apiFetch as fetch, storage as scopedStorage } from "../../cloud/client"
import type { QuizQuestionType } from "../forge/forgeApi"

export type ContextTier = "balanced" | "aggressive" | "extreme"
export type TeachingStyle =
  | "pragmatic"
  | "mentor"
  | "cram"
  | "socratic"
  | "feynman"
  | "academic"
export type AnswerStructure =
  | "conclusion_first"
  | "derivation_first"
  | "table_framework"
  | "bullet_notes"
export type CalcDepth = "standard" | "step_by_step" | "key_equations"
export type PitfallReminders = "moderate" | "proactive" | "off"
export type MathStyle = "balanced" | "formal" | "intuitive"
export type VisualPreference = "auto" | "proactive" | "text_first"
export type GuidanceMode = "step_by_step" | "direct" | "socratic"
export type BoundaryRemind = "moderate" | "proactive" | "off"
export type UiPreference = "auto" | "proactive" | "text_first"
export type ComponentScheduleMode = "auto" | "proactive" | "manual" | "off"
export type LayoutDensity = "standard" | "high_density" | "narrative"
export type ClosingFollowup = "none" | "one_question"
export type ForgeDifficulty = "default" | "L1" | "L2" | "L3" | "L4" | "L5"
export type QuizQuestionCounts = Record<Exclude<QuizQuestionType, "short_answer">, number> & { short_answer?: number }
export type ForgeQuizDefaults = Record<"instant" | "mock", QuizQuestionCounts>
export const QUIZ_QUESTION_TYPE_LABELS: Record<QuizQuestionType, string> = {
  single_choice: "单选题", multiple_choice: "多选题", true_false: "判断题", fill_blank: "填空题", short_answer: "简答题",
}
export const QUIZ_COUNT_LIMITS = { instant: 100, mock: 20 } as const
export const BUILTIN_QUIZ_COUNTS: QuizQuestionCounts = {
  single_choice: 4, multiple_choice: 2, true_false: 2, fill_blank: 2,
}
export const BUILTIN_QUIZ_DEFAULTS: ForgeQuizDefaults = {
  instant: BUILTIN_QUIZ_COUNTS, mock: BUILTIN_QUIZ_COUNTS,
}
export type NewConversationSourcePolicy = "last_selected" | "all_ready" | "none"
export type GenerationPreset = "balanced" | "precise" | "creative" | "custom"

export interface GenerationParams {
  preset: GenerationPreset
  temperature?: number | null
  top_p?: number | null
  top_k?: number | null
  max_tokens?: number | null
}

export const DEFAULT_GENERATION_PARAMS: GenerationParams = {
  preset: "balanced",
  temperature: null,
  top_p: null,
  top_k: null,
  max_tokens: null,
}

export type Explanation = "default"|"intuitive"|"exam_sprint"|"rigorous"|"guided"
export interface GlobalLearningSettings {
  explanation_style?: Explanation
  derivation?: "less"|"default"|"more"
  examples?: "less"|"default"|"more"
  traps?: "less"|"default"|"more"
  teaching_style: TeachingStyle
  answer_structure: AnswerStructure
  calc_depth: CalcDepth
  pitfall_reminders: PitfallReminders
  guidance_mode?: GuidanceMode
  boundary_remind?: BoundaryRemind
  ui_preference?: UiPreference
  math_style: MathStyle
  visual_preference: VisualPreference
  interactive_preference: ComponentScheduleMode
  flashcards_preference: ComponentScheduleMode
  quiz_preference: ComponentScheduleMode
  layout_density: LayoutDensity
  closing_followup: ClosingFollowup
  custom_instruction: string
  context_tier: ContextTier
  auto_compact_enabled: boolean
  auto_compact_threshold: number
  memory_enabled: boolean
  memory_auto_extract_enabled?: boolean
  deliberate_memory_guidance?: boolean
  global_background_notes?: string
  restore_last_session: boolean
  followup_suggestion_enabled: boolean
  forge_default_difficulty?: ForgeDifficulty
  forge_quiz_defaults?: ForgeQuizDefaults
  flashcard_daily_new_limit?: number
  default_provider: "offline" | "responses" | "hub"
  default_provider_id?: string
  default_model: string
  default_reasoning_effort: string
  generation_params?: GenerationParams
  new_conversation_source_policy: NewConversationSourcePolicy
}

export interface NotebookLearningOverride {
  explanation_style?: Explanation|null
  exam_standard?: string
  share_across_providers?: boolean
  enabled: boolean
  teaching_style: TeachingStyle | null
  answer_structure: AnswerStructure | null
  calc_depth: CalcDepth | null
  pitfall_reminders: PitfallReminders | null
  guidance_mode?: GuidanceMode | null
  boundary_remind?: BoundaryRemind | null
  ui_preference?: UiPreference | null
  math_style: MathStyle | null
  visual_preference: VisualPreference | null
  interactive_preference: ComponentScheduleMode | null
  flashcards_preference: ComponentScheduleMode | null
  quiz_preference: ComponentScheduleMode | null
  layout_density: LayoutDensity | null
  closing_followup: ClosingFollowup | null
  forge_default_difficulty?: ForgeDifficulty | null
  context_tier: ContextTier | null
  auto_compact_enabled: boolean | null
  memory_enabled: boolean | null
  deliberate_memory_guidance?: boolean | null
  course_instruction: string
}

export interface NotebookComposerDefaults {
  source_ids: string[]
  select_all_ready: boolean
  source_selection_customized?: boolean
  mode: "sources_only" | "mixed" | "free"
  provider: "offline" | "responses" | "hub" | null
  provider_id?: string
  model: string
  reasoning_effort: string
}

export interface EffectiveLearningProfile extends GlobalLearningSettings {
  share_across_providers?: boolean
  course_instruction: string
  using_course_override: boolean
}

export interface NotebookLearningSettingsResponse {
  notebook_id: string
  global_settings: GlobalLearningSettings
  override: NotebookLearningOverride
  effective: EffectiveLearningProfile
}

export interface CourseMemoryItem {
  id: string
  notebook_id: string
  conversation_id: string | null
  category?: "chat" | "mistake" | "flashcard"
  badge_text?: string
  question: string
  topic_summary: string
  key_takeaway: string
  cited_filenames: string[]
  ask_count: number
  created_at: string
  updated_at: string
}

export const LEARNING_SETTINGS_CHANGED_EVENT =
  "examnotebook:learning-settings-changed"

export const CONTEXT_TIER_LABELS: Record<
  ContextTier,
  { label: string; detail: string }
> = {
  balanced: { label: "均衡", detail: "16 轮 · 3.2 万字" },
  aggressive: { label: "激进", detail: "28 轮 · 6.4 万字" },
  extreme: { label: "极限", detail: "48 轮 · 12.8 万字" },
}

const WRITE_HEADERS = {
  "Content-Type": "application/json",
  "X-ExamNotebook-Action": "workspace",
}

async function parseJsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let message = `请求失败 (${response.status})`
    try {
      const payload = (await response.json()) as {
        detail?: { message?: string } | string
      }
      if (typeof payload.detail === "string" && payload.detail) {
        message = payload.detail
      } else if (
        payload.detail &&
        typeof payload.detail === "object" &&
        typeof payload.detail.message === "string"
      ) {
        message = payload.detail.message
      }
    } catch {
      // keep default message
    }
    throw new Error(message)
  }
  return (await response.json()) as T
}

export function notifyLearningSettingsChanged(notebookId?: string | null) {
  if (typeof window === "undefined") return
  window.dispatchEvent(
    new CustomEvent(LEARNING_SETTINGS_CHANGED_EVENT, {
      detail: { notebookId: notebookId ?? null },
    }),
  )
}

export async function fetchGlobalLearningSettings(
  signal?: AbortSignal,
): Promise<GlobalLearningSettings> {
  const res = await fetch("/api/v1/settings/learning", { signal })
  return parseJsonOrThrow<GlobalLearningSettings>(res)
}

export async function updateGlobalLearningSettings(
  payload: GlobalLearningSettings,
  memoryChanges: Partial<Pick<GlobalLearningSettings, "memory_enabled" | "memory_auto_extract_enabled">> = {},
): Promise<GlobalLearningSettings> {
  const res = await fetch("/api/v1/settings/learning", {
    method: "PUT",
    headers: WRITE_HEADERS,
    // Style and composer saves must not restore another tab’s stale consent or new-card limit.
    body: JSON.stringify({ ...payload, flashcard_daily_new_limit: undefined, memory_enabled: undefined, memory_auto_extract_enabled: undefined, ...memoryChanges }),
  })
  const saved = await parseJsonOrThrow<GlobalLearningSettings>(res)
  notifyLearningSettingsChanged(null)
  return saved
}

type GlobalComposerPatch = Partial<Pick<GlobalLearningSettings,
  "default_provider" | "default_provider_id" | "default_model" | "default_reasoning_effort"
>>

let globalComposerWrite: Promise<unknown> = Promise.resolve()

export function updateGlobalComposerDefaults(patch: GlobalComposerPatch): Promise<GlobalLearningSettings> {
  const write = globalComposerWrite.catch(() => undefined).then(async () =>
    updateGlobalLearningSettings({ ...await fetchGlobalLearningSettings(), ...patch }),
  )
  globalComposerWrite = write
  return write
}

export async function fetchNotebookLearningSettings(
  notebookId: string,
  signal?: AbortSignal,
): Promise<NotebookLearningSettingsResponse> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-settings`,
    { signal },
  )
  return parseJsonOrThrow<NotebookLearningSettingsResponse>(res)
}

export async function updateCourseSharing(
  notebookId: string,
  share: boolean,
): Promise<NotebookLearningSettingsResponse> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-settings/sharing`,
    {
      method: "PUT",
      headers: WRITE_HEADERS,
      body: JSON.stringify({ share_across_providers: share }),
    },
  )
  const saved = await parseJsonOrThrow<NotebookLearningSettingsResponse>(res)
  notifyLearningSettingsChanged(notebookId)
  return saved
}

export async function updateNotebookLearningSettings(
  notebookId: string,
  payload: NotebookLearningOverride,
  memoryChange?: boolean | null,
): Promise<NotebookLearningSettingsResponse> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-settings`,
    {
      method: "PUT",
      headers: WRITE_HEADERS,
      body: JSON.stringify({ ...payload, memory_enabled: memoryChange }),
    },
  )
  const saved = await parseJsonOrThrow<NotebookLearningSettingsResponse>(res)
  notifyLearningSettingsChanged(notebookId)
  return saved
}

export async function resetNotebookLearningSettings(
  notebookId: string,
): Promise<NotebookLearningSettingsResponse> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-settings`,
    {
      method: "DELETE",
      headers: { "X-ExamNotebook-Action": "workspace" },
    },
  )
  const saved = await parseJsonOrThrow<NotebookLearningSettingsResponse>(res)
  notifyLearningSettingsChanged(notebookId)
  return saved
}

export async function fetchCourseMemories(
  notebookId: string,
  query?: string,
  signal?: AbortSignal,
): Promise<CourseMemoryItem[]> {
  const qs = query && query.trim() ? `?q=${encodeURIComponent(query.trim())}` : ""
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/memories${qs}`,
    { signal },
  )
  return parseJsonOrThrow<CourseMemoryItem[]>(res)
}

export async function deleteCourseMemory(
  notebookId: string,
  memoryId: string,
): Promise<void> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/memories/${encodeURIComponent(memoryId)}`,
    {
      method: "DELETE",
      headers: { "X-ExamNotebook-Action": "workspace" },
    },
  )
  await parseJsonOrThrow<{ deleted: string }>(res)
}

export async function clearCourseMemories(notebookId: string): Promise<number> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/memories`,
    {
      method: "DELETE",
      headers: { "X-ExamNotebook-Action": "workspace" },
    },
  )
  const data = await parseJsonOrThrow<{ deleted_count: number }>(res)
  return data.deleted_count
}

// --- Last Session Auto-Restore (localStorage) ---

const LAST_SESSION_KEY = "examnotebook.lastSession.v1"
const CONV_COMPOSER_STATE_KEY = "examnotebook.convComposerState.v1"

export interface LastSessionSnapshot {
  notebookId: string
  conversationId: string | null
  conversationTitle?: string
  updatedAt: number
}

export function loadLastSessionSnapshot(): LastSessionSnapshot | null {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return null
    const raw = scopedStorage("localStorage").getItem(LAST_SESSION_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (typeof parsed.notebookId !== "string" || !parsed.notebookId) return null
    return {
      notebookId: parsed.notebookId,
      conversationId:
        typeof parsed.conversationId === "string" && parsed.conversationId
          ? parsed.conversationId
          : null,
      conversationTitle:
        typeof parsed.conversationTitle === "string"
          ? parsed.conversationTitle
          : undefined,
      updatedAt:
        typeof parsed.updatedAt === "number" ? parsed.updatedAt : Date.now(),
    }
  } catch {
    return null
  }
}

export function saveLastSessionSnapshot(
  snapshot: Omit<LastSessionSnapshot, "updatedAt">,
): void {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return
    scopedStorage("localStorage").setItem(
      LAST_SESSION_KEY,
      JSON.stringify({ ...snapshot, updatedAt: Date.now() }),
    )
  } catch {
    // ignore storage quota / private mode
  }
}

export interface PersistedConversationComposer {
  mode: "sources_only" | "mixed" | "free"
  provider: "offline" | "responses" | "hub"
  providerId?: string | null
  sourceIds: string[]
  model?: string | null
  reasoningEffort?: string | null
}

const NOTEBOOK_SOURCES_PREF_KEY = "examnotebook.notebookSourcesPref.v1"

export interface GlobalComposerLocalPref {
  provider: "offline" | "responses" | "hub"
  providerId?: string | null
  model: string | null
  reasoningEffort: string | null
}

export function loadGlobalComposerLocalPref(): GlobalComposerLocalPref | null {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return null
    const raw = scopedStorage("localStorage").getItem(GLOBAL_COMPOSER_PREF_KEY)
    if (!raw) return null
    const rec = JSON.parse(raw) as Record<string, unknown>
    const provider =
      rec.provider === "responses" || rec.provider === "offline" || rec.provider === "hub"
        ? rec.provider
        : "responses"
    return {
      provider,
      providerId:
        typeof rec.providerId === "string" && rec.providerId.trim()
          ? rec.providerId.trim()
          : null,
      model: typeof rec.model === "string" && rec.model.trim() ? rec.model.trim() : null,
      reasoningEffort:
        typeof rec.reasoningEffort === "string" && rec.reasoningEffort.trim()
          ? rec.reasoningEffort.trim()
          : null,
    }
  } catch {
    return null
  }
}

export function saveGlobalComposerLocalPref(pref: GlobalComposerLocalPref): void {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return
    scopedStorage("localStorage").setItem(GLOBAL_COMPOSER_PREF_KEY, JSON.stringify(pref))
    window.dispatchEvent(new CustomEvent("exam:model-choice", {detail:"composerModel"}))
  } catch {
    // ignore
  }
}

export function loadNotebookSourcesLocalPref(notebookId: string): {
  sourceIds: string[]
  mode?: "sources_only" | "mixed" | "free"
} | null {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return null
    const raw = scopedStorage("localStorage").getItem(NOTEBOOK_SOURCES_PREF_KEY)
    if (!raw) return null
    const map = JSON.parse(raw) as Record<string, unknown>
    const item = map?.[notebookId]
    if (!item || typeof item !== "object") return null
    const rec = item as Record<string, unknown>
    const sourceIds = Array.isArray(rec.sourceIds)
      ? rec.sourceIds.filter((s): s is string => typeof s === "string").slice(0, 50)
      : []
    const mode =
      rec.mode === "sources_only" || rec.mode === "mixed" || rec.mode === "free"
        ? rec.mode
        : undefined
    return { sourceIds, mode }
  } catch {
    return null
  }
}

export function saveNotebookSourcesLocalPref(
  notebookId: string,
  pref: { sourceIds: string[]; mode: "sources_only" | "mixed" | "free" },
): void {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return
    const raw = scopedStorage("localStorage").getItem(NOTEBOOK_SOURCES_PREF_KEY)
    let map: Record<string, { sourceIds: string[]; mode: string }> = {}
    if (raw) {
      const parsed = JSON.parse(raw) as Record<string, { sourceIds: string[]; mode: string }>
      if (parsed && typeof parsed === "object") map = parsed
    }
    map[notebookId] = pref
    scopedStorage("localStorage").setItem(NOTEBOOK_SOURCES_PREF_KEY, JSON.stringify(map))
  } catch {
    // ignore
  }
}

export async function fetchNotebookComposerDefaults(
  notebookId: string,
  signal?: AbortSignal,
): Promise<NotebookComposerDefaults> {
  const res = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/composer-defaults`,
    { signal },
  )
  return parseJsonOrThrow<NotebookComposerDefaults>(res)
}

const notebookComposerWrites = new Map<string, Promise<NotebookComposerDefaults>>()

export function updateNotebookComposerDefaults(
  notebookId: string,
  payload: NotebookComposerDefaults,
): Promise<NotebookComposerDefaults> {
  const previous = notebookComposerWrites.get(notebookId) ?? Promise.resolve()
  const write = previous.catch(() => undefined).then(async () => {
    const res = await fetch(
      `/api/v1/notebooks/${encodeURIComponent(notebookId)}/composer-defaults`,
      { method: "PUT", headers: WRITE_HEADERS, body: JSON.stringify(payload) },
    )
    return parseJsonOrThrow<NotebookComposerDefaults>(res)
  })
  notebookComposerWrites.set(notebookId, write)
  return write.finally(() => {
    if (notebookComposerWrites.get(notebookId) === write) notebookComposerWrites.delete(notebookId)
  })
}

export function loadConversationComposerState(
  conversationId: string,
): PersistedConversationComposer | null {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return null
    const raw = scopedStorage("localStorage").getItem(CONV_COMPOSER_STATE_KEY)
    if (!raw) return null
    const map = JSON.parse(raw) as Record<string, unknown>
    const item = map?.[conversationId]
    if (!item || typeof item !== "object") return null
    const rec = item as Record<string, unknown>
    const mode =
      rec.mode === "sources_only" || rec.mode === "mixed" || rec.mode === "free"
        ? rec.mode
        : "sources_only"
    const provider =
      rec.provider === "offline" || rec.provider === "responses" || rec.provider === "hub"
        ? rec.provider
        : "offline"
    const sourceIds = Array.isArray(rec.sourceIds)
      ? rec.sourceIds.filter((s): s is string => typeof s === "string").slice(0, 50)
      : []
    return {
      mode,
      provider,
      providerId:
        typeof rec.providerId === "string" && rec.providerId.trim()
          ? rec.providerId.trim()
          : null,
      sourceIds,
      model: typeof rec.model === "string" && rec.model.trim() ? rec.model.trim() : null,
      reasoningEffort:
        typeof rec.reasoningEffort === "string" && rec.reasoningEffort.trim()
          ? rec.reasoningEffort.trim()
          : null,
    }
  } catch {
    return null
  }
}

export function saveConversationComposerState(
  conversationId: string,
  state: PersistedConversationComposer,
): void {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return
    const raw = scopedStorage("localStorage").getItem(CONV_COMPOSER_STATE_KEY)
    let map: Record<string, PersistedConversationComposer> = {}
    if (raw) {
      const parsed = JSON.parse(raw) as Record<string, PersistedConversationComposer>
      if (parsed && typeof parsed === "object") {
        map = parsed
      }
    }
    map[conversationId] = state
    // Keep only the most recent 40 conversations in localStorage.
    const keys = Object.keys(map)
    if (keys.length > 40) {
      for (const oldKey of keys.slice(0, keys.length - 40)) {
        delete map[oldKey]
      }
    }
    scopedStorage("localStorage").setItem(CONV_COMPOSER_STATE_KEY, JSON.stringify(map))
  } catch {
    // ignore
  }
}
