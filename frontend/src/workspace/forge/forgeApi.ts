import { remote } from "../../cloud/client"
import { fetchWithMessage as fetch } from "../networkError"
import type { ForgeCourseSummary } from "../CourseStartHub"
import type { ForgeDifficulty } from "../settings/learningPersonalizationApi"
import type { SourceItem } from "../sources/types"

export type ForgeSourceSelection =
  | { kind: "report" | "exam_paper" | "mindmap" | "interactive_html" | "study_book"; asset_id: string; revision: number; exam_mode?: "student" | "teacher" }
  | { kind: "flashcards"; card_ids: string[] }

export function publishForgeSource(notebookId: string, selection: ForgeSourceSelection) {
  return requestJson<SourceItem>(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/sources`, {
    method: "POST",
    body: JSON.stringify(selection),
  })
}

export type ExamStyle = "training" | "standard"

export function reportExportUrl(notebookId: string, reportId: string, revision: number, format: "md" | "pdf") {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/reports/${encodeURIComponent(reportId)}/export?format=${format}&revision=${revision}`
}

export function renameForgeArtifact(notebookId: string, item: Pick<ForgeFeedItem, "kind" | "id">, title: string) {
  return requestJson<{ title: string }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/artifacts/${item.kind}/${encodeURIComponent(item.id)}/title`,
    { method: "PATCH", body: JSON.stringify({ title }) },
  )
}
export type ExamAnswerMode = "blank_plus_key" | "teacher_annotated"
export type ExamSmartWhitespace = "off" | "standard" | "roomy"
export type ExamStructureMode = "mimic_past_exam" | "custom"
export type ExamQuestionType =
  | "single_choice"
  | "multiple_choice"
  | "fill_blank"
  | "calculation"
  | "short_answer"
  | "custom"

export interface ExamSectionSpec {
  type: ExamQuestionType
  label: string
  count: number
  points_each: number
}

export type ForgeProviderKind = "hub" | "codex_siwc"
export type QualityMode = "fast" | "standard" | "deep"
export type BlueprintVerifyKind = "none" | "math" | "python" | "sql"
export type BlueprintDifficultyTag = "基础" | "中等" | "压轴"

export interface BlueprintSection {
  label: string
  question_type: string
  count: number
  points_each: number
}

export interface BlueprintItem {
  number: number
  section_label: string
  question_type: string
  points: number
  knowledge_point: string
  difficulty_tag: BlueprintDifficultyTag
  verify_kind: BlueprintVerifyKind
  design_note: string
}

export interface PropositionBlueprint {
  target_kind: "exam_paper" | "quiz"
  title: string
  total_score: number
  sections: BlueprintSection[]
  items: BlueprintItem[]
  discipline_hint: string
  notes: string
}

export const FORGE_QUALITY_OPTIONS: readonly {
  mode: QualityMode
  label: string
  shortLabel: string
  hint: string
}[] = [
  {
    mode: "fast",
    label: "极速直出",
    shortLabel: "极速直出",
    hint: "单步直接生成，速度最快，适合日常快速出题与练手",
  },
  {
    mode: "standard",
    label: "标准严审",
    shortLabel: "标准严审",
    hint: "先规划蓝图再出题，自动运行本地数学(SymPy)/代码/SQL 沙箱验算并局部纠偏",
  },
  {
    mode: "deep",
    label: "深度盲解",
    shortLabel: "深度盲解",
    hint: "在标准严审基础上追加独立无答案盲解审题与冲突修复，最高准确度",
  },
]

export interface ForgeModelSelection {
  provider_kind?: ForgeProviderKind
  provider_id?: string
  recipient_revision?: string
  model?: string
  reasoning_effort?: string
}

export interface ForgeVerificationSelection {
  quality_mode?: QualityMode
  blueprint?: PropositionBlueprint | null
  critic_provider_kind?: ForgeProviderKind
  critic_provider_id?: string
  critic_recipient_revision?: string
  critic_model?: string
  critic_reasoning_effort?: string
}

export interface ForgeModelOption {
  supports_outline_routing?: boolean
  outline_routing_unsupported_reason?: string | null
  key: string
  provider_kind: ForgeProviderKind
  provider_id: string | null
  recipient_revision?: string | null
  provider_name: string
  preset_id?: string
  provider_category?: "agent_or_plan" | "api"
  model_id: string
  display_name: string
  vendor?: string
  input_modalities?: ("text" | "image" | "audio" | "video" | "pdf")[]
  output_modalities?: ("text" | "image" | "audio")[]
  supports_vision?: boolean
  supports_reasoning?: boolean
  supports_tools?: boolean
  supports_web_search?: boolean
  web_search_mode?: "none" | "optional" | "native"
  is_free?: boolean
  reasoning_efforts: string[]
  default_reasoning_effort: string | null
  is_default: boolean
}

export type ForgeCodexStatus = "ready" | "stale" | "unauthorized" | "disabled" | "error"

export interface ForgeModelsResponse {
  available: boolean
  default_key: string | null
  critic_slot_key?: string | null
  critic_slot_label?: string | null
  models: ForgeModelOption[]
  notice: string | null
  codex_status: ForgeCodexStatus
  codex_notice: string | null
}

export type ForgeFeedKind =
  | "exam_paper"
  | "quiz"
  | "report"
  | "mindmap"
  | "flashcards"
  | "interactive_html"
  | "presentation"
  | "audio_overview"
  | "study_book"

export interface ForgeFeedItem {
  id: string
  kind: ForgeFeedKind
  title: string
  subtitle: string
  badge: string
  model: string
  revision?: number | null
  created_at?: string | null
  updated_at: string
  quiz_mode?: QuizMode | null
}

export type ForgeLibraryMode = "all" | "types" | "folders"

export interface ForgeLibraryPage {
  items: ForgeFeedItem[]
  total: number
  groups: Array<ForgeFolder & { kind: ForgeFeedKind }>
  folders: ForgeFolder[]
}

export function browseForgeLibrary(
  notebookId: string,
  options: { category?: string; folder_id?: string; search: string; offset: number; limit: number },
  signal?: AbortSignal,
) {
  const params = new URLSearchParams({
    category: options.category ?? "", folder_id: options.folder_id ?? "",
    search: options.search, offset: String(options.offset), limit: String(options.limit),
  })
  return requestJson<ForgeLibraryPage>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/library?${params}`, { signal },
  )
}

export type ForgeJobKind =
  | "exam_paper"
  | "quiz"
  | "flashcards"
  | "report"
  | "mindmap"
  | "interactive_html"
  | "presentation"
  | "audio_overview"
  | "study_book_outline"
  | "study_book_compile_chapter"
  | "study_book_compile_all"
  | "exam_refine"
  | "mindmap_refine"
  | "interactive_html_refine"
  | "presentation_refine"
export type ForgeJobState =
  | "queued"
  | "collecting"
  | "generating"
  | "saving"
  | "completed"
  | "failed"
  | "cancelled"

export interface ForgeJob {
  id: string
  notebook_id: string
  kind: ForgeJobKind
  target_asset_id?: string | null
  title: string
  state: ForgeJobState
  stage_label: string
  progress_pct: number
  model_label: string
  result_id: string | null
  result_kind: string | null
  result_title: string | null
  result_count: number | null
  error_message: string | null
  evidence_coverage?: ForgeEvidenceCoverageResponse | null
  created_at: string
  updated_at: string
  finished_at: string | null
}

export interface SourceCoverageItem {
  scope_excluded?: boolean
  source_id: string
  title: string
  total_chars: number
  included_chars: number
  total_chunks: number
  included_chunks: number
  coverage_ratio: number
  truncated: boolean
}

export type QuizBudgetTier = "standard" | "extended"

export interface ForgeEvidenceCoverageRequest extends ForgeModelSelection {
  budget_tier?: QuizBudgetTier
  tool_kind?: ForgeFeedKind
  source_ids?: string[]
  conversation_ids?: string[]
  allow_free_generation?: boolean
  follow_source?: boolean
  query_hint?: string
  ranking_hint?: string
}

export interface ForgeEvidenceCoverageResponse {
  routing_mode_used?: "local_scope" | "llm_outline"
  routing_llm_calls?: number
  routing_latency_ms?: number
  selected_node_ids?: string[]
  routing_reason?: string
  budget_tier?: QuizBudgetTier | null
  budget_tokens?: number | null
  budget_note?: string
  scope_mode?: string
  scope_available_chars?: number | null
  scope_source_count?: number | null
  scope_note?: string
  parse_warnings?: string[]
  estimated_evidence_tokens?: number | null
  model_warning?: string
  chapter_gaps?: string[]
  source_count: number
  total_available_chars: number
  included_chars: number
  total_available_chunks: number
  included_chunks: number
  budget_chars: number
  budget_chunks: number
  model_context_window: number | null
  model_label: string
  coverage_ratio: number
  truncated: boolean
  pairing_active: boolean
  per_source_coverage: SourceCoverageItem[]
}

export function estimateForgeEvidenceCoverage(
  notebookId: string,
  payload: ForgeEvidenceCoverageRequest,
  signal?: AbortSignal,
): Promise<ForgeEvidenceCoverageResponse> {
  return requestJson<ForgeEvidenceCoverageResponse>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/evidence-coverage`,
    { method: "POST", body: JSON.stringify(payload), signal },
  )
}

export type ForgeCreativityLevel = 1 | 2 | 3 | 4 | 5

export const FORGE_CREATIVITY_OPTIONS: readonly {
  level: ForgeCreativityLevel
  label: string
  shortLabel: string
  hint: string
}[] = [
  {
    level: 1,
    label: "1 · 严格原卷",
    shortLabel: "严格原卷",
    hint: "优先从原卷/题库中直接抽题或等价微调，不超纲",
  },
  {
    level: 2,
    label: "2 · 紧扣考点（默认）",
    shortLabel: "紧扣考点",
    hint: "严格遵守课程资料知识点与题型边界，命制原创变式",
  },
  {
    level: 3,
    label: "3 · 丰富情景",
    shortLabel: "丰富情景",
    hint: "遵循已有知识点，但自由构造全新应用案例与设问视角",
  },
  {
    level: 4,
    label: "4 · 拓展迁移",
    shortLabel: "拓展迁移",
    hint: "适度新增灵活题型（辨析/推导/对比）并延伸相邻考点",
  },
  {
    level: 5,
    label: "5 · 完全开放",
    shortLabel: "完全开放",
    hint: "围绕课程主题充分发散，融入高阶综合与跨模块迁移题",
  },
]

export const FLASHCARD_FOCUS_OPTIONS: readonly {
  id: string
  label: string
}[] = [
  { id: "core_keypoints", label: "核心高频考点" },
  { id: "concepts", label: "基础概念与定义" },
  { id: "formulas", label: "公式与定理推导" },
  { id: "pitfalls", label: "易错辨析与细节" },
]

export interface ExamPaperCreatePayload extends ForgeSelectionPayload, ForgeVerificationSelection {
  title?: string
  source_ids?: string[]
  conversation_ids?: string[]
  difficulty?: ForgeDifficulty
  creativity_level?: ForgeCreativityLevel
  paper_count?: number
  exam_style: ExamStyle
  answer_mode: ExamAnswerMode
  structure_mode: ExamStructureMode
  sections?: ExamSectionSpec[]
  duration_minutes?: number
  extra_prompt?: string
  allow_free_generation?: boolean
  focus_weak_points?: boolean
}

export interface ExamPaperRefinePayload extends ForgeModelSelection {
  instruction: string
  exam_style?: ExamStyle
  answer_mode?: ExamAnswerMode
  smart_whitespace?: ExamSmartWhitespace
  difficulty?: ForgeDifficulty
}

export interface ForgeAsset {
  id: string
  notebook_id: string
  kind: "exam_paper" | "report" | "mindmap"
  title: string
  difficulty: ForgeDifficulty
  generation_mode: "llm" | "grounded_offline"
  config: Record<string, unknown>
  content_markdown: string
  meta: Record<string, unknown>
  source_ids: string[]
  conversation_ids: string[]
  parent_asset_id: string | null
  revision: number
  created_at: string
  updated_at: string
}

export function forgeDifficultyLabel(value: string): string {
  return FORGE_DIFFICULTY_OPTIONS.find(option => option.value === value)?.shortLabel ?? value
}

export const FORGE_DIFFICULTY_OPTIONS: readonly {
  value: ForgeDifficulty
  label: string
  shortLabel: string
  hint: string
}[] = [
  { value: "default", label: "默认（贴合资料与真题）", shortLabel: "默认", hint: "贴合课程资料与历年真题难度分布" },
  { value: "L1", label: "L1 · 基础巩固", shortLabel: "L1", hint: "基础巩固：概念定义与直接应用为主" },
  { value: "L2", label: "L2 · 标准常规", shortLabel: "L2", hint: "标准常规：期末常考题型与中等综合" },
  { value: "L3", label: "L3 · 进阶提升", shortLabel: "L3", hint: "进阶提升：多知识点串联与易错辨析" },
  { value: "L4", label: "L4 · 拔高拓展", shortLabel: "L4", hint: "拔高拓展：高阶推导与跨章节综合" },
  { value: "L5", label: "L5 · 极难挑战", shortLabel: "L5", hint: "极难挑战：压轴难题与竞赛级深度" },
]

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase()
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string> | undefined) ?? {}),
  }
  if (method !== "GET" && method !== "HEAD") {
    headers["X-ExamNotebook-Action"] = "workspace"
  }
  const res = await fetch(url, {
    ...init,
    headers,
  })
  if (!res.ok) {
    let msg = `请求失败（HTTP ${res.status}）`
    let detail: unknown = undefined
    let code: string | undefined = undefined
    try {
      const body = (await res.json()) as {
        detail?: string | { code?: string; message?: string; [key: string]: unknown }
      }
      detail = body?.detail
      if (typeof body?.detail === "string") msg = body.detail
      else if (body?.detail && typeof body.detail === "object") {
        if (body.detail.message) msg = body.detail.message
        if (typeof body.detail.code === "string") code = body.detail.code
      }
    } catch {
      // ignore json parse error
    }
    throw Object.assign(new Error(msg), { status: res.status, code, detail })
  }
  return (await res.json()) as T
}

export function fetchForgeModels(
  { refresh = false, signal }: { refresh?: boolean; signal?: AbortSignal } = {},
): Promise<ForgeModelsResponse> {
  const url = refresh && !remote ? "/api/v1/forge/models?refresh=true" : "/api/v1/forge/models"
  return requestJson<ForgeModelsResponse>(url, { signal, cache: "no-store" })
}

export function fetchForgeFeed(
  notebookId: string,
  signal?: AbortSignal,
): Promise<ForgeFeedItem[]> {
  return requestJson<ForgeFeedItem[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/feed`,
    { signal },
  )
}

export function listForgeJobs(
  notebookId: string,
  signal?: AbortSignal,
): Promise<ForgeJob[]> {
  return requestJson<ForgeJob[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/jobs`,
    { signal },
  )
}

export function startForgeJob(
  notebookId: string,
  payload: { kind: ForgeJobKind; title?: string; payload: Record<string, unknown>; client_request_id?: string },
): Promise<ForgeJob> {
  return requestJson<ForgeJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/jobs`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function cancelForgeJob(notebookId: string, jobId: string): Promise<ForgeJob> {
  return requestJson<ForgeJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/jobs/${encodeURIComponent(jobId)}/cancel`,
    { method: "POST", body: JSON.stringify({}) },
  )
}

export function retryForgeJob(notebookId: string, jobId: string): Promise<ForgeJob> {
  return requestJson<ForgeJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/jobs/${encodeURIComponent(jobId)}/retry`,
    { method: "POST" },
  )
}

export function isActiveForgeJob(job: ForgeJob): boolean {
  return job.state === "queued" || job.state === "collecting" || job.state === "generating" || job.state === "saving"
}

export function dismissForgeJob(
  notebookId: string,
  jobId: string,
): Promise<{ dismissed: boolean }> {
  return requestJson<{ dismissed: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/jobs/${encodeURIComponent(jobId)}`,
    { method: "DELETE" },
  )
}

// ---------- Forge P2: Persistent Serial Batch Queue ----------

export type ForgeBatchKind = "quiz" | "flashcards" | "report" | "exam_paper"
export type ForgeBatchSplitMode = "per_source" | "per_scope"
export type ForgeBatchStatus =
  | "queued"
  | "running"
  | "completed"
  | "partial_failed"
  | "paused_error"
  | "cancelled"
export type ForgeBatchItemStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "cancelled"

export interface ForgeBatchItem {
  id: string
  batch_id: string
  item_index: number
  label: string
  title: string
  status: ForgeBatchItemStatus
  source_ids: string[]
  result_id: string | null
  result_kind: string | null
  result_title: string | null
  result_count: number | null
  error_message: string
  attempts: number
  created_at: string
  updated_at: string
}

export interface ForgeBatchRetryPreview {
  confirmation: string
  items: { id: string; label: string; filenames: string[]; versions?: number[] }[]
}

export interface ForgeBatchJob {
  id: string
  notebook_id: string
  kind: ForgeBatchKind
  title: string
  split_mode: ForgeBatchSplitMode
  status: ForgeBatchStatus
  total_items: number
  completed_items: number
  failed_items: number
  concurrency: number
  model_label: string
  error_message: string
  created_at: string
  updated_at: string
  finished_at: string | null
  items: ForgeBatchItem[]
  needs_retry_confirmation?: boolean
  retry_preview?: ForgeBatchRetryPreview | null
}

export interface ForgeBatchCreatePayload {
  kind: ForgeBatchKind
  split_mode: ForgeBatchSplitMode
  title?: string
  title_template?: string
  source_ids?: string[]
  scopes?: string[]
  prompt_template?: string
  shared_config: Record<string, unknown>
}

export interface ForgeBatchScopeGroup {
  id: string
  label: string
  scopes: string[]
}

export interface ForgeBatchScopeSuggestions {
  book_chapters: ForgeBatchScopeGroup[]
  source_outlines: ForgeBatchScopeGroup[]
}

export const FORGE_BATCHES_CHANGED_EVENT = "exam:forge-batches-changed"

export function notifyForgeBatchesChanged(notebookId: string): void {
  if (typeof window === "undefined") return
  window.dispatchEvent(
    new CustomEvent(FORGE_BATCHES_CHANGED_EVENT, { detail: { notebookId } }),
  )
}

export function isActiveForgeBatch(batch: ForgeBatchJob): boolean {
  return batch.status === "queued" || batch.status === "running"
}

export function listForgeBatches(
  notebookId: string,
  signal?: AbortSignal,
): Promise<ForgeBatchJob[]> {
  return requestJson<ForgeBatchJob[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/batches`,
    { signal },
  )
}

export function getForgeBatch(
  notebookId: string,
  batchId: string,
  signal?: AbortSignal,
): Promise<ForgeBatchJob> {
  return requestJson<ForgeBatchJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/batches/${encodeURIComponent(batchId)}`,
    { signal },
  )
}

export function createForgeBatch(
  notebookId: string,
  payload: ForgeBatchCreatePayload,
): Promise<ForgeBatchJob> {
  return requestJson<ForgeBatchJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/batches`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function cancelForgeBatch(
  notebookId: string,
  batchId: string,
): Promise<ForgeBatchJob> {
  return requestJson<ForgeBatchJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/batches/${encodeURIComponent(batchId)}/cancel`,
    { method: "POST", body: JSON.stringify({}) },
  )
}

export async function previewForgeBatchRetry(
  notebookId: string,
  batchId: string,
  itemId?: string,
): Promise<ForgeBatchRetryPreview> {
  const params = new URLSearchParams({ preview_retry: "true" })
  if (itemId) params.set("item_id", itemId)
  const batch = await requestJson<ForgeBatchJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/batches/${encodeURIComponent(batchId)}?${params}`,
  )
  const preview = batch.retry_preview
  if (!preview?.confirmation || !preview.items.length) {
    throw new Error("无法核对重试范围，请刷新队列后再试。")
  }
  return preview
}

export function retryForgeBatch(
  notebookId: string,
  batchId: string,
  itemId?: string,
  confirmation?: string,
): Promise<ForgeBatchJob> {
  return requestJson<ForgeBatchJob>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/batches/${encodeURIComponent(batchId)}/retry`,
    {
      method: "POST",
      body: JSON.stringify({ item_id: itemId, confirmation }),
    },
  )
}

export function fetchForgeBatchScopeSuggestions(
  notebookId: string,
  sourceIds?: readonly string[],
  signal?: AbortSignal,
): Promise<ForgeBatchScopeSuggestions> {
  const params = new URLSearchParams()
  if (sourceIds !== undefined) {
    params.set("source_ids", sourceIds.join(","))
  }
  const qs = params.toString()
  return requestJson<ForgeBatchScopeSuggestions>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/batch-scope-suggestions${qs ? `?${qs}` : ""}`,
    { signal },
  )
}

export function fetchForgeSummary(
  notebookId: string,
  signal?: AbortSignal,
): Promise<ForgeCourseSummary> {
  return requestJson<ForgeCourseSummary>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/summary`,
    { signal },
  )
}

export function listExamPapers(
  notebookId: string,
  signal?: AbortSignal,
): Promise<ForgeAsset[]> {
  return requestJson<ForgeAsset[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams`,
    { signal },
  )
}

export function fetchExamPaper(notebookId: string, assetId: string): Promise<ForgeAsset> {
  return requestJson<ForgeAsset>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/${encodeURIComponent(assetId)}`,
  )
}

export function checkExamReferences(notebookId: string) {
  return requestJson<string[]>('/api/v1/notebooks/' + encodeURIComponent(notebookId) + '/forge/exam-references')
}

export function previewExamBlueprint(
  notebookId: string,
  payload: ExamPaperCreatePayload,
): Promise<PropositionBlueprint> {
  return requestJson<PropositionBlueprint>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/blueprint`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  )
}

export function createExamPaper(
  notebookId: string,
  payload: ExamPaperCreatePayload,
): Promise<ForgeAsset> {
  return requestJson<ForgeAsset>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  )
}

export function refineExamPaper(
  notebookId: string,
  assetId: string,
  payload: ExamPaperRefinePayload,
): Promise<ForgeAsset> {
  return requestJson<ForgeAsset>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/${encodeURIComponent(assetId)}/refine`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  )
}

export function deleteExamPaper(
  notebookId: string,
  assetId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/${encodeURIComponent(assetId)}`,
    { method: "DELETE" },
  )
}

export type ExamPdfExportMode = "auto" | "student" | "teacher"

export interface ExamQuestionSelection {
  asset_id: string
  revision: number
  question_ids: string[]
  mode: ExamPdfExportMode
  smart_whitespace?: ExamSmartWhitespace
  include_answers?: boolean
  screenshots?: boolean
}

export interface StudyQuestionSelection {
  kind: "quiz" | "mistake"
  item_id: string
  question_index?: number
  include_answers: boolean
  screenshots: boolean
}

export type ForgeTutorAttachment = ExamQuestionSelection | (StudyQuestionSelection & { previewMarkdown: string })

export interface ExamPdfQuestion {
  id: string
  number: number
  section: string
  preview: string
  retryable: boolean
  has_answer: boolean
  start: { page: number; y: number } | null
  sheet_span?: { start: number; end: number } | null
}

export function listExamPdfQuestions(
  notebookId: string, assetId: string, revision: number, mode: ExamPdfExportMode,
  smartWhitespace?: ExamSmartWhitespace, signal?: AbortSignal, sheet = false,
): Promise<ExamPdfQuestion[]> {
  const query = new URLSearchParams({ revision: String(revision), mode })
  if (sheet) query.set("sheet", "true")
  if (smartWhitespace) query.set("smart_whitespace", smartWhitespace)
  return requestJson(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/${encodeURIComponent(assetId)}/questions?${query}`, { signal })
}

export function importExamMistakes(notebookId: string, selection: ExamQuestionSelection): Promise<{ added: number; existing: number; retryable: number }> {
  return requestJson(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/import-exam`, {
    method: "POST", body: JSON.stringify(selection),
  })
}

export function fetchExamStudentContent(
  notebookId: string,
  assetId: string,
  revision: number,
  signal?: AbortSignal,
): Promise<{ content_markdown: string }> {
  return requestJson<{ content_markdown: string }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/${encodeURIComponent(assetId)}/student-content?revision=${revision}`,
    { signal },
  )
}

export function getExamPaperPdfUrl(
  notebookId: string,
  assetId: string,
  opts?: { mode?: ExamPdfExportMode; download?: boolean; smartWhitespace?: ExamSmartWhitespace },
): string {
  const mode = opts?.mode ?? "auto"
  const download = opts?.download ?? true
  const whitespace = opts?.smartWhitespace ? `&smart_whitespace=${opts.smartWhitespace}` : ""
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/${encodeURIComponent(assetId)}/pdf?mode=${encodeURIComponent(mode)}&download=${download ? "1" : "0"}${whitespace}`
}

export function getExamPaperPreviewStreamUrl(
  notebookId: string,
  assetId: string,
  opts?: { mode?: ExamPdfExportMode; revision?: number; smartWhitespace?: ExamSmartWhitespace },
): string {
  const mode = opts?.mode ?? "auto"
  const rev = opts?.revision ?? 1
  const whitespace = opts?.smartWhitespace ? `&smart_whitespace=${opts.smartWhitespace}` : ""
  const revision = opts?.revision ? `&revision=${opts.revision}` : ""
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/exams/${encodeURIComponent(assetId)}/preview-stream?mode=${encodeURIComponent(mode)}&v=${encodeURIComponent(String(rev))}${revision}${whitespace}`
}

export async function fetchExamPaperPdfBlob(
  notebookId: string,
  assetId: string,
  mode: ExamPdfExportMode = "auto",
  signal?: AbortSignal,
  smartWhitespace?: ExamSmartWhitespace,
): Promise<{ blob: Blob; filename: string; fallback: string }> {
  const url = getExamPaperPdfUrl(notebookId, assetId, { mode, download: true, smartWhitespace })
  const resp = await fetch(url, { method: "GET", signal })
  if (!resp.ok) {
    let msg = `PDF 编译导出失败（HTTP ${resp.status}）`
    try {
      const data = (await resp.json()) as { error?: { message?: string } }
      if (data?.error?.message) msg = data.error.message
    } catch {
      // ignore non-json error body
    }
    throw new Error(msg)
  }
  const cd = resp.headers.get("Content-Disposition") ?? ""
  const utf8Match = cd.match(/filename\*=UTF-8''([^;]+)/i)
  const fallbackMatch = cd.match(/filename="([^"]+)"/i)
  const filename = utf8Match
    ? decodeURIComponent(utf8Match[1])
    : fallbackMatch
      ? fallbackMatch[1]
      : "exam_paper.pdf"
  const fallback = resp.headers.get("X-Forge-Pdf-Fallback") ?? "none"
  const blob = await resp.blob()
  return { blob, filename, fallback }
}

// ---------- Stage 2: Quiz, Mistakes & Flashcards ----------

export type QuizMode = "instant" | "mock" | "mistake_retry"
export type QuizQuestionType = "single_choice" | "multiple_choice" | "true_false" | "fill_blank" | "short_answer"

export interface QuizQuestion {
  index: number
  type: QuizQuestionType
  stem: string
  options: string[]
  answer: unknown
  explanation: string
  hint?: string
  knowledge_point: string
  source_citation: string
  mistake_id?: string | null
  source_key_conflict?: boolean
  source_key_conflict_reason?: string
  source_key_evidence?: string
}

export interface QuizSession {
  id: string
  notebook_id: string
  title: string
  mode: QuizMode
  difficulty: ForgeDifficulty
  generation_mode: "llm" | "grounded_offline"
  config: Record<string, unknown>
  pending_short?: Record<string, string>
  questions: QuizQuestion[]
  answers: Record<
    string,
    {
      user_answer: unknown
      is_correct: boolean | null
      answered_at: string
      give_up?: boolean
      conflict_excluded?: boolean
      conflict_reason?: string
    }
  >
  collected_indices?: number[]
  in_mistake_book_indices?: number[]
  score: number | null
  total_count: number
  correct_count: number
  status: "in_progress" | "completed"
  source_ids: string[]
  created_at: string
  updated_at: string
  completed_at: string | null
}

export interface QuizGradeResult {
  session: QuizSession
  question_index: number
  is_correct: boolean
  expected_answer: unknown
  explanation: string
  mistake_recorded: boolean
  retry_correct_count: number | null
}

export interface MistakeImageMeta {
  id: string
  filename: string
  mime: string
  width?: number | null
  height?: number | null
  url: string
}

export interface MistakeItem {
  id: string
  notebook_id: string
  source_session_id: string | null
  question_type: QuizQuestionType | "review_only"
  exam_origin?: { asset_id: string; revision: number; question_id: string; number: number; title: string; answer_markdown: string } | null
  stem: string
  options: string[]
  answer: unknown
  explanation: string
  knowledge_point: string
  source_citation: string
  difficulty: ForgeDifficulty
  retry_correct_count: number
  wrong_count: number
  correct_option_indices?: number[]
  wrong_option_counts?: Record<string, number>
  user_note: string
  tags: string[]
  reasons?: string[]
  saved_as_good?: boolean
  folder_id?: string | null
  hint?: string
  images?: MistakeImageMeta[]
  answer_disputed?: boolean
  dispute_reason?: string
  corrected_answer?: unknown
  original_answer?: unknown
  is_removed: boolean
  created_at: string
  updated_at: string
}

export interface MistakeEditableFields {
  user_note: string
  tags: string[]
  reasons: string[]
}

export type MistakeFilterGroup = "reasons" | "tags" | "types" | "topics" | "exams" | "origins"
export type MistakeFilters = Partial<Record<MistakeFilterGroup, string[]>> & {
  search?: string
  retryable?: boolean
  practised?: boolean
  sort?: "recent" | "wrong"
  folder_id?: string
}

export interface MistakeOption { value: string; label: string }

export interface MistakePage {
  items: MistakeItem[]
  total: number
  retry_ids: string[]
  default_retryable: number
  facets: Partial<Record<MistakeFilterGroup, MistakeOption[]>>
}

export type FlashcardType = "qa" | "cloze"

export interface FlashcardItem {
  id: string
  notebook_id: string
  card_type: FlashcardType
  front: string
  back: string
  hint?: string
  source_citation: string
  source_id: string | null
  tags: string[]
  difficulty: ForgeDifficulty
  due_at: string
  reps: number
  lapses: number
  state: number
  is_due: boolean
  next_intervals: Record<string, string>
  created_at: string
  updated_at: string
}

export interface FlashcardDeck {
  title?: string
  cards: FlashcardItem[]
  due_queue: FlashcardItem[]
  study_day?: string
  extra_today?: number
  daily_new_limit: number
  reviewed_today: number
  due_count: number
  new_count: number
}

export function listQuizSessions(notebookId: string, targetId?: string): Promise<QuizSession[]> {
  return requestJson<QuizSession[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes${targetId ? `?target_id=${encodeURIComponent(targetId)}` : ""}`,
  )
}

export function collectQuizQuestion(notebookId: string, quizId: string, index: number): Promise<MistakeItem> {
  return requestJson<MistakeItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes/${encodeURIComponent(quizId)}/collect`,
    { method: "POST", body: JSON.stringify({ question_index: index }) },
  )
}

export type QuizCountMode = "fixed" | "auto"
export type QuizAutoStrategy = "follow_source" | "coverage"

export type SelectionTool = "presentation" | "audio_overview" | "interactive_html" | "exam_paper" | "quiz" | "report" | "mindmap" | "flashcards"
const selectionPaths = { presentation: "presentations", audio_overview: "audio-overviews", interactive_html: "html-artifacts", exam_paper: "exams", quiz: "quizzes", report: "reports", mindmap: "mindmaps", flashcards: "flashcards" }

export interface ForgeSelectionPayload extends ForgeModelSelection {
  budget_tier?: QuizBudgetTier
  grounding_strategy?: "budget_only" | "local_scope" | "llm_outline"
  outline_selector?: { provider_id: string; recipient_revision: string; model: string; query: string }
  outline_confirmation?: string
  required_source_ids?: string[]
}

export type QuizCreatePayload = ForgeSelectionPayload &
  ForgeVerificationSelection & {
    title?: string
    mode: QuizMode
    count_mode?: QuizCountMode
    auto_strategy?: QuizAutoStrategy
    max_total_count?: number
    allow_mock_hints?: boolean
    difficulty?: ForgeDifficulty
    creativity_level?: ForgeCreativityLevel
    source_ids?: string[]
    counts?: Partial<Record<QuizQuestionType, number>>
    mistake_ids?: string[]
    extra_prompt?: string
    allow_free_generation?: boolean
    focus_weak_points?: boolean
  }

export type QuizOutlinePreview = { request_body: null; reason: string; skipped_source_count?: number } | {
  skipped_source_count?: number
  request_body: string
  preview_id: string
  digest: string
  expires_in: number
  recipients: { generation: string; selection: string; critic?: string }
  incomplete: boolean
  estimated_tokens: number
}

export function previewQuizOutline(notebookId: string, payload: ForgeSelectionPayload, kind: SelectionTool = "quiz") {
  return requestJson<QuizOutlinePreview>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/${selectionPaths[kind]}/outline-preview`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function confirmQuizOutline(notebookId: string, preview: Extract<QuizOutlinePreview, { request_body: string }>, kind: SelectionTool = "quiz") {
  return requestJson<{ confirmation: string }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/${selectionPaths[kind]}/outline-confirm`,
    { method: "POST", body: JSON.stringify({ preview_id: preview.preview_id, digest: preview.digest, confirmed: true }) },
  )
}

export function previewQuizBlueprint(
  notebookId: string,
  payload: QuizCreatePayload,
): Promise<PropositionBlueprint> {
  return requestJson<PropositionBlueprint>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes/blueprint`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function createQuizSession(
  notebookId: string,
  payload: QuizCreatePayload,
): Promise<QuizSession> {
  return requestJson<QuizSession>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function revealQuizReference(
  notebookId: string, sessionId: string, question_index: number, user_answer: string,
): Promise<QuizSession> {
  return requestJson<QuizSession>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes/${encodeURIComponent(sessionId)}/reference`,
    { method: "POST", body: JSON.stringify({ question_index, user_answer }) },
  )
}

export function answerQuizQuestion(
  notebookId: string,
  sessionId: string,
  payload: { question_index: number; user_answer?: unknown; self_correct?: boolean; give_up?: boolean; elapsed_ms?: number },
): Promise<QuizGradeResult> {
  return requestJson<QuizGradeResult>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes/${encodeURIComponent(sessionId)}/answer`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function submitMockQuiz(
  notebookId: string,
  sessionId: string,
  payload: { answers: Record<string, unknown>; elapsed_ms?: number },
): Promise<QuizSession> {
  return requestJson<QuizSession>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes/${encodeURIComponent(sessionId)}/submit`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function deleteQuizSession(
  notebookId: string,
  sessionId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/quizzes/${encodeURIComponent(sessionId)}`,
    { method: "DELETE" },
  )
}

export function listMistakes(notebookId: string): Promise<MistakeItem[]> {
  return requestJson<MistakeItem[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes`,
  )
}

export function listMistakeTagHistory(notebookId: string, limit: number, search: string, offset: number, signal: AbortSignal) {
  const query = new URLSearchParams({ search, limit: String(limit), offset: String(offset) })
  return requestJson<{ tags: string[]; has_more: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/tag-history?${query}`, { signal },
  )
}

export function browseMistakes(notebookId: string, filters: MistakeFilters & { offset: number; limit: number }, signal?: AbortSignal) {
  return requestJson<MistakePage>(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/browse`,
    { method: "POST", body: JSON.stringify(filters), signal })
}

export type ForgeFolderScope = "artifacts" | "mistakes"
export interface ForgeFolder { id: string; name: string; count: number }
export interface ForgeFolders { folders: ForgeFolder[]; unfiled: number }

function forgeFoldersUrl(notebookId: string, scope: ForgeFolderScope) {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/folders/${scope}`
}

export function listForgeFolders(notebookId: string, scope: ForgeFolderScope, signal?: AbortSignal) {
  return requestJson<ForgeFolders>(forgeFoldersUrl(notebookId, scope), { signal })
}

export function saveForgeFolder(notebookId: string, scope: ForgeFolderScope, name: string, id?: string) {
  return requestJson<ForgeFolder>(forgeFoldersUrl(notebookId, scope) + (id ? `/${encodeURIComponent(id)}` : ""), {
    method: id ? "PATCH" : "POST", body: JSON.stringify({ name }),
  })
}

export function deleteForgeFolder(notebookId: string, scope: ForgeFolderScope, id: string) {
  return requestJson<{ deleted: boolean }>(`${forgeFoldersUrl(notebookId, scope)}/${encodeURIComponent(id)}`, { method: "DELETE" })
}

export function moveMistakesToFolder(notebookId: string, ids: string[], folderId: string | null) {
  return requestJson<{ moved: number }>(`/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/move`, {
    method: "POST", body: JSON.stringify({ mistake_ids: ids, folder_id: folderId }),
  })
}

function artifactFoldersUrl(notebookId: string, item: Pick<ForgeFeedItem, "kind" | "id">) {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/artifacts/${item.kind}/${encodeURIComponent(item.id)}/folders`
}

export const getArtifactFolders = (notebookId: string, item: Pick<ForgeFeedItem, "kind" | "id">, signal?: AbortSignal) =>
  requestJson<string[]>(artifactFoldersUrl(notebookId, item), { signal })

export const saveArtifactFolders = (notebookId: string, item: Pick<ForgeFeedItem, "kind" | "id">, add: string[], remove: string[]) =>
  requestJson<string[]>(artifactFoldersUrl(notebookId, item), { method: "PATCH", body: JSON.stringify({ add, remove }) })

export function extractConflictMistake(err: unknown): MistakeItem | null {
  if (!err || typeof err !== "object") return null
  const detail = (err as { detail?: unknown }).detail
  if (!detail || typeof detail !== "object") return null
  const latest = (detail as { latest?: unknown }).latest
  if (!latest || typeof latest !== "object") return null
  const candidate = latest as Partial<MistakeItem>
  if (typeof candidate.id !== "string" || typeof candidate.updated_at !== "string") return null
  return candidate as MistakeItem
}

export function updateMistake(
  notebookId: string,
  mistakeId: string,
  payload: Partial<MistakeEditableFields> & {
    expected?: MistakeEditableFields
    base_updated_at?: string
    expected_updated_at?: string
    expected_knowledge_point?: string
    knowledge_point?: string
    answer_disputed?: boolean
    dispute_reason?: string
    corrected_answer?: unknown
  },
): Promise<MistakeItem> {
  return requestJson<MistakeItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/${encodeURIComponent(mistakeId)}`,
    { method: "PATCH", body: JSON.stringify(payload) },
  )
}

export function removeMistake(
  notebookId: string,
  mistakeId: string,
): Promise<MistakeItem> {
  return requestJson<MistakeItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/${encodeURIComponent(mistakeId)}/remove`,
    { method: "POST", body: JSON.stringify({}) },
  )
}

export function restoreMistake(notebookId: string, mistakeId: string, removedAt: string): Promise<MistakeItem> {
  return requestJson<MistakeItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/${encodeURIComponent(mistakeId)}/restore`,
    { method: "POST", body: JSON.stringify({ expected_removed_at: removedAt }) },
  )
}

export function fetchFlashcardDeck(notebookId: string, offline?: {signal:AbortSignal; workspace?:string}): Promise<FlashcardDeck> {
  return requestJson<FlashcardDeck>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/flashcards`,
    offline && { signal:offline.signal, cache:"no-store",
      headers:offline.workspace ? {"x-exam-reader":offline.workspace} : undefined },
  )
}

export function updateFlashcardPlan(notebookId: string, deck: FlashcardDeck, choice: number | "extra") {
  return requestJson<FlashcardDeck>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/flashcards/plan`,
    { method: "POST", body: JSON.stringify({
      day: deck.study_day, base_limit: deck.daily_new_limit, base_extra: deck.extra_today, choice,
    }) },
  )
}

export function createFlashcard(
  notebookId: string,
  payload: {
    card_type?: FlashcardType
    front: string
    back: string
    hint?: string
    source_citation?: string
    source_id?: string | null
    tags?: string[]
    difficulty?: ForgeDifficulty
  },
): Promise<FlashcardItem> {
  return requestJson<FlashcardItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/flashcards`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export type FlashcardCountMode = "fixed" | "auto"

export function generateFlashcards(
  notebookId: string,
  payload: ForgeSelectionPayload & {
    count: number
    count_mode?: FlashcardCountMode
    focus_tags?: string[]
    card_types: FlashcardType[]
    source_ids?: string[]
    difficulty?: ForgeDifficulty
    extra_prompt?: string
  },
): Promise<FlashcardItem[]> {
  return requestJson<FlashcardItem[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/flashcards/generate`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function updateFlashcard(
  notebookId: string,
  cardId: string,
  payload: Partial<{
    base_updated_at: string
    card_type: FlashcardType
    front: string
    back: string
    hint: string
    source_citation: string
    tags: string[]
    difficulty: ForgeDifficulty
  }>,
): Promise<FlashcardItem> {
  return requestJson<FlashcardItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/flashcards/${encodeURIComponent(cardId)}`,
    { method: "PATCH", body: JSON.stringify(payload) },
  )
}

export function reviewFlashcard(
  notebookId: string,
  cardId: string,
  payload: { rating: 1 | 2 | 3 | 4; elapsed_ms?: number; base_updated_at?: string; request_id?:string },
  offline?: {signal:AbortSignal; workspace?:string},
): Promise<FlashcardItem> {
  return requestJson<FlashcardItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/flashcards/${encodeURIComponent(cardId)}/review`,
    { method: "POST", body: JSON.stringify(payload), signal:offline?.signal,
      headers:offline?.workspace ? {"x-exam-reader":offline.workspace} : undefined },
  )
}

// Only skip an individual failed review. Abort, authorization and server
// failures must stop the queue; a missing response never clears the item.
export async function syncQueuedReview(
  course:string, id:string, rating:1|2|3, version:string, requestId:string,
  offline?: {signal:AbortSignal; workspace?:string},
):Promise<string | undefined> {
  try {
    const result = await reviewFlashcard(course,id,{
      rating, base_updated_at:version, request_id:requestId,
    },offline)
    if(result.id!==id || result.notebook_id!==course || !result.updated_at) throw Error("无法核对评分回执")
  } catch(error) {
    offline?.signal.throwIfAborted()
    if(error instanceof TypeError && navigator.onLine) return "未收到评分确认，请重试。"
    if(error instanceof Error && "status" in error && (error.status===409 || error.status===404)) return error.message
    throw error
  }
}

export function deleteFlashcard(
  notebookId: string,
  cardId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/flashcards/${encodeURIComponent(cardId)}`,
    { method: "DELETE" },
  )
}

// ---------- Stage 3: Reports, Mind Maps & Bookmarks ----------

export type ReportPreset =
  | "core_keypoints"
  | "formula_cheatsheet"
  | "pitfalls_guide"
  | "topic_comparison"
  | "custom"

export interface BookmarkItem {
  id: string
  notebook_id: string
  title: string
  excerpt: string
  source_id: string | null
  source_title: string
  page_number: number | null
  conversation_id: string | null
  message_id: string | null
  note: string
  tags: string[]
  created_at: string
}

export function listReports(notebookId: string): Promise<ForgeAsset[]> {
  return requestJson<ForgeAsset[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/reports`,
  )
}

export function createReport(
  notebookId: string,
  payload: ForgeSelectionPayload & {
    title?: string
    preset: ReportPreset
    difficulty?: ForgeDifficulty
    source_ids?: string[]
    extra_prompt?: string
    allow_free_generation?: boolean
    client_request_id?: string
  },
): Promise<ForgeAsset> {
  return requestJson<ForgeAsset>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/reports`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function refineReport(
  notebookId: string,
  assetId: string,
  payload: ForgeModelSelection & { instruction: string; base_revision?: number; difficulty?: ForgeDifficulty },
): Promise<ForgeAsset> {
  return requestJson<ForgeAsset>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/reports/${encodeURIComponent(assetId)}/refine`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function deleteReport(
  notebookId: string,
  assetId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/reports/${encodeURIComponent(assetId)}`,
    { method: "DELETE" },
  )
}

export function listMindMaps(notebookId: string, assetId?: string | null, signal?: AbortSignal): Promise<ForgeAsset[]> {
  return requestJson<ForgeAsset[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mindmaps` + (assetId ? "?asset_id="+encodeURIComponent(assetId) : ""), { signal },
  )
}

export function createMindMap(
  notebookId: string,
  payload: ForgeSelectionPayload & {
    title?: string
    difficulty?: ForgeDifficulty
    layout?: string
    style_mode?: string
    source_ids?: string[]
    extra_prompt?: string
  },
): Promise<ForgeAsset> {
  return requestJson<ForgeAsset>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mindmaps`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function refineMindMap(
  notebookId: string,
  assetId: string,
  payload: ForgeModelSelection & { instruction: string; base_revision?: number },
): Promise<ForgeAsset> {
  return requestJson<ForgeAsset>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mindmaps/${encodeURIComponent(assetId)}/refine`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function deleteMindMap(
  notebookId: string,
  assetId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mindmaps/${encodeURIComponent(assetId)}`,
    { method: "DELETE" },
  )
}

// ---------- V2-6a Forge Interactive HTML ----------

export type InteractiveHtmlPageType =
  | "auto"
  | "explainer"
  | "simulator"
  | "data_report"
  | "interactive_quiz"

export type InteractiveHtmlDepth = "concise" | "detailed" | "deep"
export type InteractiveHtmlVisualStyle = "lab" | "editorial" | "studio"
export type InteractiveHtmlFeature = "math" | "interactive_charts" | "sliders" | "animation" | "quiz"

export interface InteractiveHtmlVerification {
  status?: "passed" | "failed" | "skipped" | "not_run" | string
  passed?: boolean
  checked_at?: string
  repair_rounds?: number
  page_errors?: string[]
  console_errors?: string[]
  blocked_requests?: string[]
  katex_errors?: number
  empty_visual_count?: number
  desktop_overflow_px?: number
  mobile_overflow_px?: number
  interactions_tested?: number
  interactions_changed?: number
  issues?: string[]
  summary?: string
}

export interface InteractiveHtmlVersion {
  id: string
  artifact_id: string
  revision: number
  instruction: string
  html_content: string
  provider: string
  model: string
  verification: InteractiveHtmlVerification
  created_at: string
}

export interface InteractiveHtmlArtifact {
  id: string
  notebook_id: string
  title: string
  page_type: InteractiveHtmlPageType
  depth: InteractiveHtmlDepth
  prompt: string
  source_ids: string[]
  conversation_ids: string[]
  config: Record<string, unknown>
  current_revision: number
  current_html: string
  preview_html: string
  libs_inlined: string[]
  security_warnings: string[]
  meta: Record<string, unknown>
  verification: InteractiveHtmlVerification
  versions: InteractiveHtmlVersion[]
  created_at: string
  updated_at: string
}

export function listInteractiveHtmlArtifacts(
  notebookId: string,
): Promise<InteractiveHtmlArtifact[]> {
  return requestJson<InteractiveHtmlArtifact[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts`,
  )
}

export function getInteractiveHtmlArtifact(
  notebookId: string,
  artifactId: string,
  opts?: { revision?: number | null; theme?: "light" | "dark" },
): Promise<InteractiveHtmlArtifact> {
  const params = new URLSearchParams()
  if (opts?.revision) params.set("revision", String(opts.revision))
  if (opts?.theme) params.set("theme", opts.theme)
  const qs = params.toString()
  return requestJson<InteractiveHtmlArtifact>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts/${encodeURIComponent(artifactId)}${qs ? `?${qs}` : ""}`,
  )
}

export function createInteractiveHtmlArtifact(
  notebookId: string,
  payload: ForgeModelSelection & {
    title?: string
    prompt?: string
    page_type?: InteractiveHtmlPageType
    depth?: InteractiveHtmlDepth
    visual_style?: InteractiveHtmlVisualStyle
    features?: InteractiveHtmlFeature[]
    source_ids?: string[]
    conversation_ids?: string[]
    allow_free_generation?: boolean
    auto_verify?: boolean
  },
): Promise<InteractiveHtmlArtifact> {
  return requestJson<InteractiveHtmlArtifact>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function refineInteractiveHtmlArtifact(
  notebookId: string,
  artifactId: string,
  payload: ForgeModelSelection & {
    instruction: string
    base_revision?: number
    auto_verify?: boolean
  },
): Promise<InteractiveHtmlArtifact> {
  return requestJson<InteractiveHtmlArtifact>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts/${encodeURIComponent(artifactId)}/refine`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function restoreInteractiveHtmlVersion(
  notebookId: string,
  artifactId: string,
  revision: number,
): Promise<InteractiveHtmlArtifact> {
  return requestJson<InteractiveHtmlArtifact>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts/${encodeURIComponent(artifactId)}/restore`,
    { method: "POST", body: JSON.stringify({ revision }) },
  )
}

export function reverifyInteractiveHtmlArtifact(
  notebookId: string,
  artifactId: string,
): Promise<InteractiveHtmlArtifact> {
  return requestJson<InteractiveHtmlArtifact>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts/${encodeURIComponent(artifactId)}/verify`,
    { method: "POST" },
  )
}

export function deleteInteractiveHtmlArtifact(
  notebookId: string,
  artifactId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts/${encodeURIComponent(artifactId)}`,
    { method: "DELETE" },
  )
}

export function getInteractiveHtmlPreviewUrl(
  notebookId: string,
  artifactId: string,
  opts?: { revision?: number | null; theme?: "light" | "dark"; reloadKey?: number },
): string {
  const params = new URLSearchParams()
  if (opts?.revision) params.set("revision", String(opts.revision))
  if (opts?.theme) params.set("theme", opts.theme)
  if (opts?.reloadKey) params.set("_r", String(opts.reloadKey))
  const qs = params.toString() ? `?${params.toString()}` : ""
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts/${encodeURIComponent(artifactId)}/preview${qs}`
}

export function getInteractiveHtmlExportUrl(
  notebookId: string,
  artifactId: string,
  revision?: number | null,
): string {
  const qs = revision ? `?revision=${encodeURIComponent(String(revision))}` : ""
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/html-artifacts/${encodeURIComponent(artifactId)}/export${qs}`
}

export function listBookmarks(notebookId: string): Promise<BookmarkItem[]> {
  return requestJson<BookmarkItem[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/bookmarks`,
  )
}

export function createBookmark(
  notebookId: string,
  payload: {
    title: string
    excerpt: string
    source_id?: string | null
    source_title?: string
    page_number?: number | null
    conversation_id?: string | null
    message_id?: string | null
    note?: string
    tags?: string[]
  },
): Promise<BookmarkItem> {
  return requestJson<BookmarkItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/bookmarks`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function deleteBookmark(
  notebookId: string,
  bookmarkId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/bookmarks/${encodeURIComponent(bookmarkId)}`,
    { method: "DELETE" },
  )
}

// ---------- Stage 4: Pandas Learning Analytics ----------

export interface CourseAnalyticsData {
  notebook_id: string
  notebook_title: string
  window_days: number
  overview: {
    indexed_sources: number
    total_attempts: number
    overall_accuracy: number | null
    quiz_accuracy_7d: number | null
    active_mistakes: number
    total_flashcards: number
    due_flashcards: number
    total_reviews: number
    study_streak_days: number
  }
  accuracy_trend: Array<{
    date: string
    attempts: number
    correct: number
    accuracy: number
  }>
  by_question_type: Array<{
    question_type: string
    attempts: number
    correct: number
    accuracy: number
  }>
  weak_points: Array<{
    knowledge_point: string
    attempts: number
    wrong_count: number
    active_wrong_count: number
    window_wrong_count: number
    active_mistakes: number
    accuracy: number
  }>
  flashcard_mastery: {
    new: number
    learning: number
    review: number
    relearning: number
  }
}

export function fetchCourseAnalytics(
  notebookId: string,
  days = 14,
): Promise<CourseAnalyticsData> {
  return requestJson<CourseAnalyticsData>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/analytics?days=${days}`,
  )
}

export interface ExtractedMistakeDraft {
  question_type: QuizQuestionType | "review_only"
  stem: string
  options: string[]
  answer: unknown
  explanation: string
  hint: string
  knowledge_point: string
  difficulty: ForgeDifficulty
  tags: string[]
  reasons: string[]
  has_essential_figure: boolean
}

export interface ExtractMistakesFromTurnResponse {
  drafts: ExtractedMistakeDraft[]
  source_attachments: Array<{
    id: string
    notebook_id: string
    kind: "image" | "document"
    filename: string
    mime: string
    byte_size: number
    width?: number | null
    height?: number | null
    preview_url?: string | null
    created_at: string
  }>
  used_model: string
}

export function extractMistakesFromTurn(
  notebookId: string,
  payload: {
    conversation_id: string
    user_message_id: string
    assistant_message_id: string
    provider_id?: string | null
    model?: string | null
  },
): Promise<ExtractMistakesFromTurnResponse> {
  return requestJson<ExtractMistakesFromTurnResponse>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/extract-from-turn`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export interface SaveChatMistakeItemInput {
  question_type: QuizQuestionType | "review_only"
  stem: string
  options: string[]
  answer: unknown
  explanation: string
  hint: string
  knowledge_point: string
  difficulty: ForgeDifficulty
  tags: string[]
  reasons: string[]
  user_note: string
  keep_images: boolean
}

export function saveChatMistakes(
  notebookId: string,
  payload: {
    items: SaveChatMistakeItemInput[]
    save_as: "mistake" | "good"
    folder_id?: string | null
    source_attachment_ids: string[]
    source_citation?: string
  },
): Promise<{ added: number; existing: number; items: MistakeItem[] }> {
  return requestJson<{ added: number; existing: number; items: MistakeItem[] }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/mistakes/save-from-chat`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}


// ===========================================================================
// V2-6d: Teaching Presentations (PPT) & Audio Overviews / Podcasts
// ===========================================================================

export type PptTheme = "academic_blue" | "ink_minimal" | "warm_editorial" | "dark_tech"
export type SlideLayout =
  | "cover"
  | "agenda"
  | "section_divider"
  | "concept_cards"
  | "process_steps"
  | "content_bullets"
  | "two_column"
  | "metric_cards"
  | "diagram_focus"
  | "formula_spotlight"
  | "table_compare"
  | "quiz_check"
  | "summary"
export type SlideVisualKind = "none" | "mermaid" | "chart" | "svg"
export type SlideVisualStatus = "none" | "placeholder" | "ready" | "failed"
export type PptSvgVisualMode = "placeholder" | "auto"

export type PptOutputMode = "full_deck" | "outline_only"
export type PptPurpose = "lecture" | "exam_sprint" | "defense" | "self_study"
export type PptDensity = "concise" | "balanced" | "detailed"
export type PptLengthPreset = "auto" | "brief" | "standard" | "custom"

export const PPT_PURPOSE_OPTIONS: readonly {
  value: PptPurpose
  label: string
  hint: string
}[] = [
  { value: "lecture", label: "课堂精讲", hint: "概念拆解 + 图解 + 穿插随堂自测" },
  { value: "exam_sprint", label: "考前冲刺", hint: "高频考点 + 易错对比 + 秒杀口诀" },
  { value: "defense", label: "汇报答辩", hint: "问题背景 → 架构方案 → 结论展望" },
  { value: "self_study", label: "自学梳理", hint: "体系脉络 + 详尽拆解 + 复盘清单" },
]

export const PPT_DENSITY_OPTIONS: readonly {
  value: PptDensity
  label: string
  shortLabel: string
  hint: string
}[] = [
  { value: "concise", label: "精炼演讲", shortLabel: "精炼演讲", hint: "少字抓重点，展开细节留给口播备注，适合上台演讲" },
  { value: "balanced", label: "均衡课件", shortLabel: "均衡课件", hint: "推荐：结论标题 + 三段式紧凑卡片 + 考点锚条" },
  { value: "detailed", label: "详实讲义", shortLabel: "详实讲义", hint: "信息饱满、带公式推导与原件溯源，适合自学或交付 PPT Agent" },
]

export const PPT_LENGTH_OPTIONS: readonly {
  value: PptLengthPreset
  label: string
  rangeHint: string
}[] = [
  { value: "auto", label: "AI 自适应", rangeHint: "6–32 页" },
  { value: "brief", label: "精简速览", rangeHint: "6–10 页" },
  { value: "standard", label: "标准课件", rangeHint: "12–20 页" },
  { value: "custom", label: "自定义页数", rangeHint: "4–40 页" },
]

export const PPT_THEME_OPTIONS: readonly {
  value: PptTheme
  label: string
  swatchBg: string
  swatchAccent: string
}[] = [
  { value: "academic_blue", label: "学术藏青", swatchBg: "#0f294d", swatchAccent: "#2563eb" },
  { value: "ink_minimal", label: "极简墨韵", swatchBg: "#111827", swatchAccent: "#6b7280" },
  { value: "warm_editorial", label: "暖纸出版", swatchBg: "#431407", swatchAccent: "#c2410c" },
  { value: "dark_tech", label: "深空科技", swatchBg: "#020617", swatchAccent: "#38bdf8" },
]

export interface SlideCard {
  tag: string
  title: string
  body: string
  points?: string[]
  highlight?: string
}

export interface SlideStep {
  step_no: string
  title: string
  detail: string
  tag?: string
}

export interface SlideQuiz {
  question: string
  options: string[]
  answer: string
  explanation: string
}

export interface SlideColumn {
  heading: string
  points: string[]
}

export interface SlideMetric {
  label: string
  value: string
  detail: string
}

export interface SlideTable {
  headers: string[]
  rows: string[][]
}

export interface SlideItem {
  index: number
  layout: SlideLayout
  section_tag?: string
  title: string
  subtitle: string
  bullets: string[]
  cards?: SlideCard[]
  steps?: SlideStep[]
  left_column?: SlideColumn | null
  right_column?: SlideColumn | null
  metrics: SlideMetric[]
  table?: SlideTable | null
  quiz?: SlideQuiz | null
  formula_latex: string
  visual_kind: SlideVisualKind
  visual_code: string
  visual_brief?: string
  visual_id?: string
  visual_status?: SlideVisualStatus
  visual_error?: string
  source_refs?: string[]
  takeaway?: string
  speaker_notes: string
}

export interface PresentationOutlineItem {
  index: number
  layout: SlideLayout
  title: string
  goal: string
  visual_kind: SlideVisualKind
}

export interface PresentationOutlineResponse {
  title: string
  subtitle: string
  theme: PptTheme
  slides: PresentationOutlineItem[]
}

export interface PresentationCreatePayload extends ForgeModelSelection {
  title?: string
  source_ids?: string[]
  conversation_ids?: string[]
  difficulty?: ForgeDifficulty
  output_mode?: PptOutputMode
  purpose?: PptPurpose
  density?: PptDensity
  length_preset?: PptLengthPreset
  theme: PptTheme
  slide_count?: number | null
  slide_count_min?: number | null
  slide_count_max?: number | null
  audience?: string
  extra_prompt?: string
  allow_free_generation?: boolean
  focus_weak_points?: boolean
  svg_visual_mode?: PptSvgVisualMode
  outline?: PresentationOutlineItem[]
}

export interface PresentationItem {
  id: string
  notebook_id: string
  title: string
  theme: PptTheme
  output_mode?: PptOutputMode
  difficulty: ForgeDifficulty
  config: Record<string, unknown>
  slides: SlideItem[]
  slide_count: number
  outline_markdown?: string
  meta: Record<string, unknown>
  source_ids: string[]
  conversation_ids: string[]
  revision: number
  created_at: string
  updated_at: string
}

export function listPresentations(notebookId: string): Promise<PresentationItem[]> {
  return requestJson<PresentationItem[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations`,
  )
}

export function previewPresentationOutline(
  notebookId: string,
  payload: PresentationCreatePayload,
): Promise<PresentationOutlineResponse> {
  return requestJson<PresentationOutlineResponse>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/outline`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function createPresentation(
  notebookId: string,
  payload: PresentationCreatePayload,
): Promise<PresentationItem> {
  return requestJson<PresentationItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function refinePresentation(
  notebookId: string,
  presId: string,
  payload: ForgeModelSelection & {
    instruction: string
    base_revision?: number
    theme?: PptTheme
    target_slide_index?: number
  },
): Promise<PresentationItem> {
  return requestJson<PresentationItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/${encodeURIComponent(presId)}/refine`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function updatePresentationTheme(
  notebookId: string,
  presId: string,
  theme: PptTheme,
): Promise<PresentationItem> {
  return requestJson<PresentationItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/${encodeURIComponent(presId)}/theme`,
    { method: "PATCH", body: JSON.stringify({ theme }) },
  )
}

export function updatePresentationOutline(
  notebookId: string,
  presId: string,
  payload: {
    base_revision?: number
    title?: string
    custom_markdown?: string
    slides?: SlideItem[]
    output_mode?: PptOutputMode
  },
): Promise<PresentationItem> {
  return requestJson<PresentationItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/${encodeURIComponent(presId)}/outline`,
    { method: "PATCH", body: JSON.stringify(payload) },
  )
}

export function convertPresentationOutline(
  notebookId: string,
  presId: string,
  payload: ForgeModelSelection & {
    base_revision?: number
    theme?: PptTheme
    regenerate_from_markdown?: boolean
  } = {},
): Promise<PresentationItem> {
  return requestJson<PresentationItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/${encodeURIComponent(presId)}/convert`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function generatePresentationSlideVisual(
  notebookId: string,
  presId: string,
  slideIndex: number,
  payload: ForgeModelSelection & {
    intent?: "fill" | "redraw"
    base_revision?: number
    base_updated_at?: string
    visual_id?: string
    expected_status?: SlideVisualStatus
    extra_instruction?: string
  } = {},
): Promise<PresentationItem> {
  return requestJson<PresentationItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/${encodeURIComponent(presId)}/slides/${slideIndex}/visual/generate`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export async function deletePresentation(
  notebookId: string,
  confirmed: Pick<ForgeFeedItem, "id" | "revision" | "updated_at">,
): Promise<{ deleted: boolean }> {
  if (!confirmed.revision || !confirmed.updated_at) throw new Error("无法确认要删除的版本，请刷新后重新确认。")
  const query = new URLSearchParams({
    base_revision: String(confirmed.revision),
    base_updated_at: confirmed.updated_at,
  })
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/${encodeURIComponent(confirmed.id)}?${query}`,
    { method: "DELETE" },
  )
}

export function presentationExportUrl(notebookId: string, presId: string, format: "pptx" | "pdf" | "md"): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/presentations/${encodeURIComponent(presId)}/export?format=${format}`
}

// ---------- TTS & Audio Overviews / Podcasts ----------

export type TtsEngineKind = "edge_tts" | "openrouter" | "minimax_native" | "openai_compat"
export type AudioFormatMode = "solo_lecture" | "duo_podcast"
export type AudioStyleTone = "conversational" | "exam_sprint" | "deep_story"

export interface TtsVoiceOption {
  id: string
  label: string
  gender: string
  lang: string
}

export interface TtsModelOption {
  key: string
  engine: TtsEngineKind
  provider_id: string | null
  provider_name: string
  preset_id?: string | null
  vendor?: string | null
  model_id: string
  display_name: string
  is_free: boolean
  is_default: boolean
  speed_min: number
  speed_max: number
  supports_instructions: boolean
  supports_minimax_tags: boolean
  voices: TtsVoiceOption[]
}

export interface TtsOptionsResponse {
  default_key: string
  models: TtsModelOption[]
  edge_disabled_reason?: string | null
}

export interface AudioScriptTurn {
  index: number
  speaker: "host" | "guest"
  speaker_name: string
  text: string
  start_sec: number
  duration_sec: number
}

export interface AudioScriptPreviewResponse {
  title: string
  format_mode: AudioFormatMode
  hooks: string[]
  turns: AudioScriptTurn[]
}

export interface AudioTtsConfig {
  engine: TtsEngineKind
  provider_id?: string | null
  model_id: string
  host_voice: string
  guest_voice: string
  speed: number
  instructions?: string
}

export interface AudioOverviewCreatePayload extends ForgeModelSelection {
  title?: string
  source_ids?: string[]
  conversation_ids?: string[]
  format_mode: AudioFormatMode
  style_tone: AudioStyleTone
  target_minutes: number
  extra_prompt?: string
  allow_free_generation?: boolean
  focus_weak_points?: boolean
  tts: AudioTtsConfig
  confirmed_turns?: AudioScriptTurn[]
}

export interface AudioOverviewItem {
  id: string
  notebook_id: string
  title: string
  format_mode: AudioFormatMode
  status: "script_draft" | "synthesizing" | "ready" | "failed"
  turns: AudioScriptTurn[]
  audio_url: string
  audio_mime: string
  duration_seconds: number
  tts_config: Record<string, unknown>
  config: Record<string, unknown>
  meta: Record<string, unknown>
  source_ids: string[]
  conversation_ids: string[]
  created_at: string
  updated_at: string
}

export function listTtsOptions(refresh = false): Promise<TtsOptionsResponse> {
  return requestJson<TtsOptionsResponse>(`/api/v1/forge/tts/options${refresh && !remote ? "?refresh=1" : ""}`)
}

export async function previewTtsVoiceBlob(payload: {
  engine: TtsEngineKind
  provider_id?: string | null
  model_id: string
  voice: string
  speed: number
  sample_text?: string
}): Promise<Blob> {
  const resp = await fetch("/api/v1/forge/tts/preview", {
    method: "POST",
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify(payload),
  })
  if (!resp.ok) {
    let msg = `语音试听失败（HTTP ${resp.status}）`
    try {
      const data = (await resp.json()) as { detail?: { message?: string }; error?: { message?: string } }
      msg = data?.detail?.message || data?.error?.message || msg
    } catch {
      // ignore
    }
    throw new Error(msg)
  }
  const buf = await resp.arrayBuffer()
  if (buf.byteLength < 64) {
    throw new Error("试听返回的音频内容为空，请重试或切换其他音色。")
  }
  const contentType = resp.headers.get("Content-Type")?.split(";")[0]?.trim() || "audio/mpeg"
  return new Blob([buf], { type: contentType.startsWith("audio/") ? contentType : "audio/mpeg" })
}

export async function fetchAudioOverviewBlob(audioUrl: string): Promise<Blob> {
  const resp = await fetch(audioUrl, { credentials: "same-origin" })
  if (!resp.ok) {
    let msg = `加载播客音频失败（HTTP ${resp.status}）`
    try {
      const data = (await resp.json()) as { detail?: { message?: string }; error?: { message?: string } }
      msg = data?.detail?.message || data?.error?.message || msg
    } catch {
      // ignore
    }
    throw new Error(msg)
  }
  const buf = await resp.arrayBuffer()
  if (buf.byteLength < 64) {
    throw new Error("播客音频文件损坏或为空，请尝试重新生成。")
  }
  const contentType = resp.headers.get("Content-Type")?.split(";")[0]?.trim() || "audio/mpeg"
  return new Blob([buf], { type: contentType.startsWith("audio/") ? contentType : "audio/mpeg" })
}

export async function downloadForgeFileBlob(
  url: string,
  fallbackFilename: string,
): Promise<string | null> {
  const resp = await fetch(url, { credentials: "same-origin" })
  if (!resp.ok) {
    let msg = `导出文件失败（HTTP ${resp.status}）`
    try {
      const data = (await resp.json()) as { detail?: { message?: string }; error?: { message?: string } }
      msg = data?.detail?.message || data?.error?.message || msg
    } catch {
      // ignore
    }
    throw new Error(msg)
  }
  const ct = (resp.headers.get("Content-Type") || "").toLowerCase()
  if (ct.includes("application/json") || ct.includes("text/html")) {
    throw new Error("导出响应格式异常，请稍后重试。")
  }
  const buf = await resp.arrayBuffer()
  if (buf.byteLength < 32) {
    throw new Error("导出的文件内容为空，请稍后重试。")
  }
  let filename = fallbackFilename
  const disp = resp.headers.get("Content-Disposition") || ""
  const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(disp)
  if (utf8Match?.[1]) {
    try {
      filename = decodeURIComponent(utf8Match[1].trim())
    } catch {
      // keep fallback
    }
  } else {
    const plainMatch = /filename="([^"]+)"/i.exec(disp)
    if (plainMatch?.[1]) filename = plainMatch[1].trim()
  }
  const blob = new Blob([buf], { type: ct.split(";")[0] || "application/octet-stream" })
  const objectUrl = URL.createObjectURL(blob)
  try {
    const a = document.createElement("a")
    a.href = objectUrl
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 15_000)
  }
  const missing = resp.headers.get("X-Missing-Visual-Pages")
  return missing
    ? `已发起保存，但第 ${missing.split(",").join("、")} 页缺少配图。请检查这些页面的图示后重新导出。`
    : null
}

export function listAudioOverviews(notebookId: string): Promise<AudioOverviewItem[]> {
  return requestJson<AudioOverviewItem[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/audio-overviews`,
  )
}

export function previewAudioScript(
  notebookId: string,
  payload: Omit<AudioOverviewCreatePayload, "tts">,
): Promise<AudioScriptPreviewResponse> {
  return requestJson<AudioScriptPreviewResponse>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/audio-overviews/script`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function createAudioOverview(
  notebookId: string,
  payload: AudioOverviewCreatePayload,
): Promise<AudioOverviewItem> {
  return requestJson<AudioOverviewItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/audio-overviews`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function deleteAudioOverview(notebookId: string, audioId: string): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/audio-overviews/${encodeURIComponent(audioId)}`,
    { method: "DELETE" },
  )
}

export function audioOverviewDownloadUrl(notebookId: string, audioId: string): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/audio-overviews/${encodeURIComponent(audioId)}/stream?download=1`
}

// ---------- V2-6b Interactive Study Books (交互式精讲教材) ----------

export type BookDepthPreset = "exam_sprint" | "standard" | "deep"
export type BookStatus = "outline_draft" | "active" | "compiling" | "paused_error" | "completed"
export type ChapterStatus = "pending" | "skipped" | "compiling" | "ready" | "failed"
export type ChapterPriority = "normal" | "focus"
export type BookBlockType =
  | "intro"
  | "concept"
  | "worked_example"
  | "checkpoint_quiz"
  | "flashcards"
  | "looseleaf_ref"
export type BlockRewritePreset = "simplify" | "condense" | "deepen" | "restyle" | "custom"

export type BookWritingStyleGroup = "intuitive" | "mastery" | "exam"

export type BookWritingStyle =
  | "follow_personalization"
  | "beginner_vivid"
  | "evolution_story"
  | "socratic_dialogue"
  | "patient_mentor"
  | "rigorous_academic"
  | "engineering_case"
  | "exam_master"
  | "dense_handout"

export const BOOK_WRITING_STYLE_GROUPS: readonly {
  key: BookWritingStyleGroup
  label: string
}[] = [
  { key: "intuitive", label: "入门直觉" },
  { key: "mastery", label: "吃透原理" },
  { key: "exam", label: "应试冲刺" },
]

export const BOOK_WRITING_STYLE_OPTIONS: readonly {
  value: BookWritingStyle
  group: BookWritingStyleGroup
  label: string
  shortLabel: string
  hint: string
}[] = [
  {
    value: "follow_personalization",
    group: "intuitive",
    label: "跟随设置",
    shortLabel: "跟随设置",
    hint: "同步学习个性化里的讲解风格、推导深度与背景设定",
  },
  {
    value: "beginner_vivid",
    group: "intuitive",
    label: "费曼通俗",
    shortLabel: "费曼通俗",
    hint: "先生活类比再引术语，零基础也能摸得着",
  },
  {
    value: "evolution_story",
    group: "intuitive",
    label: "演进故事",
    shortLabel: "演进故事",
    hint: "按「遇到痛点→前人探索→设计诞生」娓娓道来",
  },
  {
    value: "socratic_dialogue",
    group: "intuitive",
    label: "苏格拉底",
    shortLabel: "苏格拉底",
    hint: "师徒问答推进，替你问出最容易卡壳的关键追问",
  },
  {
    value: "patient_mentor",
    group: "mastery",
    label: "循循善诱",
    shortLabel: "循循善诱",
    hint: "先抛悬念顺着因果层层推导，彻底打通底层脉络",
  },
  {
    value: "rigorous_academic",
    group: "mastery",
    label: "严谨学术",
    shortLabel: "严谨学术",
    hint: "经典教材笔法，定义严密、前提与边界清晰",
  },
  {
    value: "engineering_case",
    group: "mastery",
    label: "案例实战",
    shortLabel: "案例实战",
    hint: "紧扣真实工程、代码故障或现实案例拆解应用",
  },
  {
    value: "exam_master",
    group: "exam",
    label: "做题大师",
    shortLabel: "做题大师",
    hint: "开门见山给结论、拿分公式、速判口诀与考场坑点",
  },
  {
    value: "dense_handout",
    group: "exam",
    label: "极简讲义",
    shortLabel: "极简讲义",
    hint: "高密度提炼核心定义、性质对比与易混辨析",
  },
]

export interface BookChapterStyleVariantSummary {
  style: BookWritingStyle
  compiled_model: string
  updated_at: string
}

export type BookWidgetMode = "off" | "placeholder" | "auto"

export interface BookBlockWidget {
  widget_id: string
  title: string
  goal: string
  status: "placeholder" | "ready" | "failed"
  html?: string
  revision?: number
  model?: string
  error?: string
}

export const BOOK_DEPTH_OPTIONS: readonly {
  value: BookDepthPreset
  label: string
  badge: string
  hint: string
  defaultWidgetMode: BookWidgetMode
}[] = [
  {
    value: "exam_sprint",
    label: "考前速通版",
    badge: "约 1.5–2.5 千字",
    hint: "直击高频考点、拿分公式与易错辨析，默认关闭互动微件以最快出稿",
    defaultWidgetMode: "off",
  },
  {
    value: "standard",
    label: "标准精讲版",
    badge: "推荐 · 约 3–5.5 千字",
    hint: "概念、配图与典型例题均衡展开，难点互动微件轻量占位、按需一键生成",
    defaultWidgetMode: "placeholder",
  },
  {
    value: "deep",
    label: "深度研读版",
    badge: "按推导分节展开",
    hint: "约 5–8.5 千字，系统呈现公式推导与边界辨析，可自动独立生成互动微件",
    defaultWidgetMode: "auto",
  },
]

export interface BookBlockItem {
  id: string
  chapter_id: string
  book_id: string
  block_index: number
  block_type: BookBlockType
  title: string
  content: Record<string, unknown>
  source_refs: string[]
  revision: number
  created_at: string
  updated_at: string
}

export interface BookChapterItem {
  id: string
  book_id: string
  chapter_index: number
  title: string
  goal: string
  status: ChapterStatus
  priority_flag: ChapterPriority
  estimated_minutes: number
  key_concepts: string[]
  error_message: string
  compiled_model: string
  revision: number
  blocks: BookBlockItem[]
  created_at: string
  updated_at: string
}

export interface BookBlockNote {
  id: string
  text: string
  created_at: string
  origin?: "user" | "ai_pinned"
}

export interface BookReaderState {
  last_chapter_id: string | null
  completed_chapters: string[]
  chapter_doubts?: Record<string, string>
  quiz_answers: Record<string, { selected: string; is_correct?: boolean; revealed?: boolean }>
  block_notes: Record<string, BookBlockNote[]>
  saved_mistakes: string[]
  saved_flashcards: string[]
  updated_at: string
}

export interface BookSummaryItem {
  id: string
  notebook_id: string
  title: string
  subtitle: string
  depth_preset: BookDepthPreset
  status: BookStatus
  total_chapters: number
  ready_chapters: number
  skipped_chapters: number
  failed_chapters: number
  revision: number
  meta: Record<string, unknown>
  created_at: string
  updated_at: string
}

export interface BookDetailItem {
  id: string
  notebook_id: string
  title: string
  subtitle: string
  depth_preset: BookDepthPreset
  status: BookStatus
  config: Record<string, unknown>
  meta: Record<string, unknown>
  source_ids: string[]
  conversation_ids: string[]
  revision: number
  chapters: BookChapterItem[]
  reader_state: BookReaderState
  created_at: string
  updated_at: string
}

export interface BookOutlineCreatePayload extends ForgeModelSelection {
  title?: string
  depth_preset?: BookDepthPreset
  writing_style?: BookWritingStyle
  custom_style_note?: string
  widget_mode?: BookWidgetMode
  chapter_count_hint?: number | null
  source_ids?: string[]
  source_versions?: Record<string, number>
  conversation_ids?: string[]
  extra_prompt?: string
  allow_free_generation?: boolean
  focus_weak_points?: boolean
}

export interface BookCompanionTurn {
  role: "user" | "assistant"
  text: string
}

export interface BookCompanionAskResponse {
  answer_markdown: string
  companion_conversation_id: string
  companion_conversation_title: string
  user_message_id: string
  assistant_message_id: string
  model: string
  provider_name: string
}

export function listStudyBooks(notebookId: string): Promise<BookSummaryItem[]> {
  return requestJson<BookSummaryItem[]>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books`,
  )
}

export function getStudyBook(notebookId: string, bookId: string): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}`,
  )
}

export function createStudyBookOutline(
  notebookId: string,
  payload: BookOutlineCreatePayload,
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/outline`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function updateStudyBookOutline(
  notebookId: string,
  bookId: string,
  payload: {
    title?: string
    subtitle?: string
    depth_preset?: BookDepthPreset
    writing_style?: BookWritingStyle
    custom_style_note?: string
    source_ids?: string[]
    source_versions?: Record<string, number>
    chapters: Array<{
      id?: string
      title: string
      goal: string
      priority_flag: ChapterPriority
      skipped: boolean
      estimated_minutes: number
      key_concepts: string[]
    }>
  },
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/outline`,
    { method: "PATCH", body: JSON.stringify(payload) },
  )
}

export interface BookChapterGoalSuggestResponse {
  items: Array<{
    index: number
    title: string
    goal: string
    key_concepts: string[]
    estimated_minutes: number
  }>
  model: string
  provider_name: string
}

export function suggestStudyBookChapterGoals(
  notebookId: string,
  bookId: string,
  payload: ForgeModelSelection & {
    book_title?: string
    outline_titles?: string[]
    chapters: Array<{ index: number; title: string; hint?: string }>
  },
): Promise<BookChapterGoalSuggestResponse> {
  return requestJson<BookChapterGoalSuggestResponse>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/outline/suggest-chapters`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function updateStudyBookConfig(
  notebookId: string,
  bookId: string,
  payload: {
    writing_style?: BookWritingStyle
    custom_style_note?: string
    depth_preset?: BookDepthPreset
    widget_mode?: BookWidgetMode
  },
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/config`,
    { method: "PATCH", body: JSON.stringify(payload) },
  )
}

export function generateStudyBookWidget(
  notebookId: string,
  bookId: string,
  chapterId: string,
  blockId: string,
  widgetId: string,
  payload: ForgeModelSelection & { extra_instruction?: string } = {},
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/blocks/${encodeURIComponent(blockId)}/widgets/${encodeURIComponent(widgetId)}/generate`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function switchStudyBookChapterStyle(
  notebookId: string,
  bookId: string,
  chapterId: string,
  payload: {
    writing_style: BookWritingStyle
  },
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/style-version`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function askStudyBookCompanion(
  notebookId: string,
  bookId: string,
  chapterId: string,
  payload: ForgeModelSelection & {
    selected_text: string
    question?: string
    section_title?: string
    section_markdown?: string
    round_history?: BookCompanionTurn[]
  },
): Promise<BookCompanionAskResponse> {
  return requestJson<BookCompanionAskResponse>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/ask`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function confirmStudyBookOutline(
  notebookId: string,
  bookId: string,
  payload: ForgeModelSelection & { compile_first_chapter?: boolean; chapter_ids?: string[] } = {},
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/confirm`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function compileStudyBookChapter(
  notebookId: string,
  bookId: string,
  chapterId: string,
  payload: ForgeModelSelection & {
    force?: boolean
    source_ids?: string[]
    extra_instruction?: string
    writing_style?: BookWritingStyle
    custom_style_note?: string
    save_as_book_default?: boolean
  } = {},
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/compile`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function compileAllStudyBookChapters(
  notebookId: string,
  bookId: string,
  payload: ForgeModelSelection & {
    chapter_ids?: string[]
    confirm_outline?: boolean
    force_compiled?: boolean
    retry_failed?: boolean
    writing_style?: BookWritingStyle
  } = {},
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/compile-all`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function rewriteStudyBookBlock(
  notebookId: string,
  bookId: string,
  chapterId: string,
  blockId: string,
  payload: ForgeModelSelection & {
    preset: BlockRewritePreset
    instruction?: string
    writing_style?: BookWritingStyle
    custom_style_note?: string
  },
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/blocks/${encodeURIComponent(blockId)}/rewrite`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function updateStudyBookBlockManual(
  notebookId: string,
  bookId: string,
  chapterId: string,
  blockId: string,
  payload: {
    title?: string
    content: Record<string, unknown>
    base_revision: number
    base_title: string
    base_markdown: string
  },
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/blocks/${encodeURIComponent(blockId)}`,
    { method: "PATCH", body: JSON.stringify(payload) },
  )
}

export function addStudyBookLooseleaf(
  notebookId: string,
  bookId: string,
  chapterId: string,
  payload: {
    asset_kind: "exam_paper" | "report" | "mindmap" | "interactive_html" | "presentation" | "audio_overview" | "quiz"
    asset_id: string
    asset_title: string
    note?: string
    after_block_id?: string
  },
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/looseleaf`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function deleteStudyBookBlock(
  notebookId: string,
  bookId: string,
  chapterId: string,
  blockId: string,
): Promise<BookDetailItem> {
  return requestJson<BookDetailItem>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/chapters/${encodeURIComponent(chapterId)}/blocks/${encodeURIComponent(blockId)}`,
    { method: "DELETE" },
  )
}

export function patchStudyBookReaderState(
  notebookId: string,
  bookId: string,
  payload: {
    last_chapter_id?: string | null
    completed_chapters?: string[]
    chapter_doubts?: Record<string, string | null>
    quiz_answers?: Record<string, unknown>
    block_notes?: Record<string, BookBlockNote[]>
  },
): Promise<BookReaderState> {
  return requestJson<BookReaderState>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/reader-state`,
    { method: "PATCH", body: JSON.stringify(payload) },
  )
}

export function saveStudyBookMistake(
  notebookId: string,
  bookId: string,
  blockId: string,
  payload: {
    question_id: string
    user_answer?: string
    is_correct?: boolean
    save_as?: "mistake" | "good"
  },
): Promise<{ saved: boolean; added: boolean; as_good?: boolean; key: string; saved_mistakes: string[] }> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/blocks/${encodeURIComponent(blockId)}/save-mistake`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function saveStudyBookFlashcard(
  notebookId: string,
  bookId: string,
  blockId: string,
  payload: { card_id: string },
): Promise<{ saved: boolean; added: boolean; key: string; saved_flashcards: string[] }> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/blocks/${encodeURIComponent(blockId)}/save-flashcard`,
    { method: "POST", body: JSON.stringify(payload) },
  )
}

export function studyBookExportUrl(
  notebookId: string,
  bookId: string,
  format: "md" | "pdf",
  chapterId?: string | null,
): string {
  const qs = new URLSearchParams({ format })
  if (chapterId) qs.set("chapter_id", chapterId)
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}/export?${qs}`
}

export function deleteStudyBook(notebookId: string, bookId: string): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/forge/books/${encodeURIComponent(bookId)}`,
    { method: "DELETE" },
  )
}

export interface PreviewPassage {
  id: string
  filename: string
  location: string
  version: number
  excerpt: string
  length?: number
  fixed?: boolean
}

export interface BookMaterialBudget {
  book_tokens: number
  chapter_tokens: number
  chapter_count: number
  used_tokens?: number
  million_window: boolean
}

export function previewBookBudget(notebook: string, book: string, selection: ForgeModelSelection) {
  return requestJson<BookMaterialBudget>(
    `/api/v1/notebooks/${encodeURIComponent(notebook)}/forge/books/${encodeURIComponent(book)}/material-budget`,
    { method: "POST", body: JSON.stringify(selection) },
  )
}

export interface ChapterPreview {
  budget?: BookMaterialBudget
  title: string
  sources: PreviewPassage[]
  can_expand?: boolean
  extra?: PreviewPassage[]
  comparison?: { selected: number[]; gained: number[]; lost: number[] }
  cancelled?: boolean
  gaps: string[]
  max_chars: number
  max_chunks: number
  recipient?: { url: string; model: string }
  ticket?: string
  order?: number[]
  warning?: string
}

export function previewChapter(notebook: string, book: string, chapter: string,
  selection: ForgeModelSelection & { source_ids?: string[] }, ticket?: string, confirmed = false, expanded = false) {
  return requestJson<ChapterPreview>(
    `/api/v1/notebooks/${encodeURIComponent(notebook)}/forge/books/${encodeURIComponent(book)}/chapters/${encodeURIComponent(chapter)}/preview`,
    { method: "POST", body: JSON.stringify({ selection, ticket, confirmed, expanded }) },
  )
}
