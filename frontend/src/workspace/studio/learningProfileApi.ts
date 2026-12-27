import { apiFetch as fetch } from "../../cloud/client"
import { WORKSPACE_ACTION_HEADER } from "../settings/storageApi"

export type FactKind = "blind_spot" | "misconception" | "boundary_gap" | "strength"
export type FactStatus = "pinned" | "active" | "resolved"
export type RefKind = "conversation" | "message" | "mistake" | "quiz" | "flashcard" | "manual"
export type RadarState = "untested" | "gap" | "fuzzy" | "self_known" | "verified"
export type SelfAssessment = "unknown" | "weak" | "fuzzy" | "confident"

export interface MemoryFactRef {
  kind: RefKind
  id: string
  label: string
}

export interface CourseMemoryFact {
  id: string
  notebook_id: string
  topic: string
  fact_text: string
  fact_kind: FactKind
  status: FactStatus
  confidence: number
  evidence_count: number
  refs: MemoryFactRef[]
  concept_node_id: string | null
  user_edited: boolean
  days_ago: number
  last_reinforced_at: string | null
  created_at: string
  updated_at: string
}

export interface TopicMasteryItem {
  topic: string
  mastery_score: number
  attempt_count: number
  correct_count: number
  mistake_count: number
  due_flashcard_count: number
  top_reasons: string[]
  days_ago: number | null
  concept_node_id: string | null
  is_capped: boolean
  radar_state: RadarState
  radar_evidence: string
}

export interface CourseProfileSummary {
  notebook_id: string
  summary_markdown: string
  user_locked: boolean
  last_extracted_at: string | null
  last_extracted_turn_count: number
  updated_at: string | null
}

export interface ChapterProgressItem {
  chapter_label: string
  chapter_order: number
  total_nodes: number
  mastered_nodes: number
  avg_mastery: number
  red_count: number
  untested_count: number
  gap_count: number
  fuzzy_count: number
  self_known_count: number
  verified_count: number
}

export interface CourseLearningProfile {
  notebook_id: string
  notebook_title: string
  exam_date: string
  days_until_exam: number | null
  summary: CourseProfileSummary
  facts: CourseMemoryFact[]
  topic_masteries: TopicMasteryItem[]
  chapter_progress: ChapterProgressItem[]
  pending_new_turns: number
  auto_extract_eligible: boolean
  auto_extract_skip_reason: string
  deliberate_memory_guidance: boolean
  memory_enabled: boolean
  memory_auto_extract_enabled: boolean
  global_background_notes: string
}

export interface ExtractLearningProfileResponse {
  extracted_count: number
  merged_count: number
  resolved_count: number
  skipped_reason: string
  used_model: string
  profile: CourseLearningProfile
}

export type ConceptNodeType = "memory" | "concept" | "procedure" | "design"
export type ConceptNodeStatus = "active" | "mastered" | "skipped"
export type ConceptEdgeRelation = "depends_on" | "contrasts_with" | "extends"
export type PriorityTier = "auto" | "red" | "yellow" | "blue" | "green" | "gray"
export type EffectivePriorityTier = "red" | "yellow" | "blue" | "green" | "gray"

export interface ConceptNode {
  id: string
  notebook_id: string
  title: string
  node_type: ConceptNodeType
  summary: string
  applicability_notes: string
  chapter_label: string
  chapter_order: number
  priority_tier: PriorityTier
  effective_priority_tier: EffectivePriorityTier
  exam_weight: number
  aliases: string[]
  source_refs: string[]
  sort_order: number
  status: ConceptNodeStatus
  self_assessment: SelfAssessment
  radar_state: RadarState
  radar_evidence: string
  mastery_score: number
  attempt_count: number
  mistake_count: number
  due_flashcard_count: number
  active_blind_spots: CourseMemoryFact[]
  is_capped: boolean
  prerequisite_ids: string[]
  contrast_ids: string[]
  extends_ids: string[]
  created_at: string
  updated_at: string
}

export interface ConceptEdge {
  id: string
  notebook_id: string
  from_node_id: string
  to_node_id: string
  relation: ConceptEdgeRelation
  note: string
  created_at: string
}

export interface ConceptGraphData {
  notebook_id: string
  notebook_title: string
  nodes: ConceptNode[]
  edges: ConceptEdge[]
  ready_source_count: number
}

export interface GenerateConceptGraphResponse {
  created_nodes: number
  created_edges: number
  used_model: string
  graph: ConceptGraphData
}

export type StudyPathMode = "chapter" | "sprint" | "mastery"
export type StudyPathPace = "probe_first" | "teach_first"
export type StudyPathViewLayout = "list" | "quadrant" | "chapter"
export type RecommendedActionKind =
  | "flashcards"
  | "feynman_chat"
  | "explain_chat"
  | "mistake_retry"
  | "micro_quiz"

export interface PathActionRecommendation {
  kind: RecommendedActionKind
  label: string
  prompt_hint: string
  topic: string
}

export interface PrerequisiteAlert {
  node_id: string
  node_title: string
  prerequisite_id: string
  prerequisite_title: string
  prerequisite_mastery: number
  message: string
}

export interface StudyPathStep {
  node_id: string
  title: string
  node_type: ConceptNodeType
  summary: string
  applicability_notes: string
  chapter_label: string
  chapter_order: number
  priority_tier: PriorityTier
  effective_priority_tier: EffectivePriorityTier
  priority_score: number
  self_assessment: SelfAssessment
  radar_state: RadarState
  radar_evidence: string
  mastery_score: number
  attempt_count: number
  mistake_count: number
  due_flashcard_count: number
  blind_spot_count: number
  reason: string
  stage: "today" | "upcoming" | "completed" | "skipped" | "deferred"
  prerequisite_alert: PrerequisiteAlert | null
  actions: PathActionRecommendation[]
}

export interface StudyPathData {
  notebook_id: string
  notebook_title: string
  exam_date: string
  days_until_exam: number | null
  mode: StudyPathMode
  pace: StudyPathPace
  view_layout: StudyPathViewLayout
  daily_target_nodes: number
  total_nodes: number
  mastered_nodes: number
  prerequisite_alerts: PrerequisiteAlert[]
  steps: StudyPathStep[]
  updated_at: string | null
}

async function readErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as {
      detail?: { message?: string } | string
    }
    if (typeof body.detail === "string" && body.detail.trim()) return body.detail
    if (body.detail && typeof body.detail === "object" && body.detail.message) {
      return body.detail.message
    }
  } catch {
    // ignore
  }
  return `${fallback}（HTTP ${response.status}）`
}

async function requestJson<T>(url: string, init?: RequestInit, fallback = "请求失败"): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase()
  const isWrite = method !== "GET" && method !== "HEAD"
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...(isWrite ? { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER } : {}),
    ...(init?.body ? { "Content-Type": "application/json" } : {}),
    ...((init?.headers as Record<string, string> | undefined) ?? {}),
  }
  const res = await fetch(url, { credentials: "same-origin", ...init, headers })
  if (!res.ok) {
    throw Object.assign(new Error(await readErrorMessage(res, fallback)), { status: res.status })
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export function fetchCourseLearningProfile(
  notebookId: string,
  signal?: AbortSignal,
): Promise<CourseLearningProfile> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-profile`,
    { signal },
    "读取课程学情档案失败",
  )
}

export function previewMemoryExtraction(notebookId: string): Promise<{ recipient: string; revision: string }> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-profile/extract/preview`,
    { method: "POST" },
    "读取学情整理接收方失败",
  )
}

export function extractCourseLearningProfile(
  notebookId: string,
  revision: string,
): Promise<ExtractLearningProfileResponse> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-profile/extract?force=true`,
    { method: "POST", body: JSON.stringify({ revision }) },
    "整理本课学情失败",
  )
}

export function updateCourseProfileSummary(
  notebookId: string,
  payload: { summary_markdown: string; user_locked: boolean; base_updated_at: string | null },
): Promise<CourseProfileSummary> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-profile/summary`,
    { method: "PUT", body: JSON.stringify(payload) },
    "保存课程学情简报失败",
  )
}

export function createCourseMemoryFact(
  notebookId: string,
  payload: {
    topic: string
    fact_text: string
    fact_kind?: FactKind
    status?: FactStatus
    concept_node_id?: string | null
  },
): Promise<CourseMemoryFact> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-profile/facts`,
    { method: "POST", body: JSON.stringify(payload) },
    "添加盲区记录失败",
  )
}

export function patchCourseMemoryFact(
  notebookId: string,
  factId: string,
  payload: {
    topic?: string
    fact_text?: string
    fact_kind?: FactKind
    status?: FactStatus
    concept_node_id?: string | null
  },
): Promise<CourseMemoryFact> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-profile/facts/${encodeURIComponent(factId)}`,
    { method: "PATCH", body: JSON.stringify(payload) },
    "更新盲区记录失败",
  )
}

export function deleteCourseMemoryFact(notebookId: string, factId: string): Promise<void> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/learning-profile/facts/${encodeURIComponent(factId)}`,
    { method: "DELETE" },
    "删除盲区记录失败",
  )
}

export function fetchCourseConceptGraph(
  notebookId: string,
  signal?: AbortSignal,
): Promise<ConceptGraphData> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph`,
    { signal },
    "读取课程概念图谱失败",
  )
}

export function generateCourseConceptGraph(
  notebookId: string,
  payload: {
    replace_existing?: boolean
    max_nodes?: number
    user_prompt?: string
    source_ids?: string[] | null
    provider_kind?: "codex_siwc" | "hub" | null
    provider_id?: string | null
    model?: string | null
    reasoning_effort?: string | null
  } = {},
): Promise<GenerateConceptGraphResponse> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph/generate`,
    { method: "POST", body: JSON.stringify(payload) },
    "生成课程概念图谱失败",
  )
}

export function enrichCourseConceptNodes(
  notebookId: string,
  payload: {
    titles: string[]
    user_prompt?: string
    source_ids?: string[] | null
    priority_tier?: PriorityTier
    provider_kind?: "codex_siwc" | "hub" | null
    provider_id?: string | null
    model?: string | null
    reasoning_effort?: string | null
  },
): Promise<GenerateConceptGraphResponse> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph/enrich-nodes`,
    { method: "POST", body: JSON.stringify(payload) },
    "AI 自动补全概念失败",
  )
}

export function createConceptNode(
  notebookId: string,
  payload: {
    prerequisite_id?: string
    title: string
    node_type?: ConceptNodeType
    summary?: string
    applicability_notes?: string
    chapter_label?: string
    chapter_order?: number
    priority_tier?: PriorityTier
    exam_weight?: number
    aliases?: string[]
    self_assessment?: SelfAssessment
  },
): Promise<ConceptNode> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph/nodes`,
    { method: "POST", body: JSON.stringify(payload) },
    "新建概念节点失败",
  )
}

export function patchConceptNode(
  notebookId: string,
  nodeId: string,
  payload: {
    title?: string
    node_type?: ConceptNodeType
    summary?: string
    applicability_notes?: string
    chapter_label?: string
    chapter_order?: number
    priority_tier?: PriorityTier
    exam_weight?: number
    aliases?: string[]
    status?: ConceptNodeStatus
    self_assessment?: SelfAssessment
  },
): Promise<ConceptNode> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph/nodes/${encodeURIComponent(nodeId)}`,
    { method: "PATCH", body: JSON.stringify(payload) },
    "更新概念节点失败",
  )
}

export function deleteConceptNode(notebookId: string, nodeId: string): Promise<void> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph/nodes/${encodeURIComponent(nodeId)}`,
    { method: "DELETE" },
    "删除概念节点失败",
  )
}

export function createConceptEdge(
  notebookId: string,
  payload: {
    from_node_id: string
    to_node_id: string
    relation: ConceptEdgeRelation
    note?: string
  },
): Promise<ConceptEdge> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph/edges`,
    { method: "POST", body: JSON.stringify(payload) },
    "添加概念关系失败",
  )
}

export function deleteConceptEdge(notebookId: string, edgeId: string): Promise<void> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/concept-graph/edges/${encodeURIComponent(edgeId)}`,
    { method: "DELETE" },
    "删除概念关系失败",
  )
}

export function fetchCourseStudyPath(
  notebookId: string,
  signal?: AbortSignal,
): Promise<StudyPathData> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/study-path`,
    { signal },
    "读取自适应复习路径失败",
  )
}

export function updateCourseStudyPath(
  notebookId: string,
  payload: {
    mode?: StudyPathMode
    pace?: StudyPathPace
    view_layout?: StudyPathViewLayout
    daily_target_nodes?: number
    node_action?: "complete" | "skip" | "defer" | "reset"
    node_id?: string
  },
): Promise<StudyPathData> {
  return requestJson(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/study-path`,
    { method: "PUT", body: JSON.stringify(payload) },
    "更新复习路径失败",
  )
}
