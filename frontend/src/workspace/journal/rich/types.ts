import type {
  AnswerOrigin,
  ChartSeries,
  CitationSnapshot,
  ProviderName,
  QuizOption,
  QuizOptionId,
  RetrievalMode,
  TurnMode,
} from "../types"
import type { Parameters as SupplyDemandParams } from "../../../market"

export type DataOriginV3 = "course" | "derived" | "example"
export type MarkdownBasisV3 =
  | "course_excerpt"
  | "course_derived"
  | "teaching_example"
export type ExtendedChartType = "line" | "bar" | "stacked_bar"

export interface AnswerUsage {
  input_tokens: number | null
  output_tokens: number | null
}

export interface MarkdownRichBlock {
  kind: "markdown"
  origin: AnswerOrigin
  basis?: MarkdownBasisV3 | null
  markdown: string
  citation_ids: string[]
}

export interface FlowchartNode {
  id: string
  label: string
  sublabel: string
  tone: "neutral" | "accent" | "highlight"
}

export interface FlowchartEdge {
  from_id: string
  to_id: string
  label: string
  style: "solid" | "dashed"
}

export interface CoordinatePoint {
  x: number
  y: number
}

export interface CoordinateCurve {
  name: string
  short_label?: string
  points: CoordinatePoint[]
  style: "solid" | "dashed"
  tone: "primary" | "secondary" | "tertiary"
}

export interface CoordinateShadedRegion {
  label: string
  polygon: CoordinatePoint[]
  tone: "accent" | "warm" | "muted"
}

export interface CoordinateAnnotation {
  x: number
  y: number
  label: string
  marker: boolean
}

export interface DiagramRichBlock {
  kind: "diagram"
  diagram_type: "flowchart" | "coordinate"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  caption: string
  direction: "LR" | "TD"
  nodes: FlowchartNode[]
  edges: FlowchartEdge[]
  x_label: string
  y_label: string
  x_min?: number | null
  x_max?: number | null
  y_min?: number | null
  y_max?: number | null
  curves: CoordinateCurve[]
  shaded_regions: CoordinateShadedRegion[]
  annotations: CoordinateAnnotation[]
}

export interface ChartAnnotation {
  category_index: number
  value: number
  label: string
}

export interface ExtendedChartRichBlock {
  kind: "chart"
  chart_type: ExtendedChartType
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  x_label: string
  y_label: string
  y_unit: string
  categories: string[]
  series: ChartSeries[]
  annotations: ChartAnnotation[]
  caption: string
}

export interface MetricCardItem {
  label: string
  value: string
  unit: string
  delta: string
  trend: "up" | "down" | "flat"
  note: string
}

export interface MetricCardsRichBlock {
  kind: "metric_cards"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  cards: MetricCardItem[]
  linked_chart_title: string
  caption: string
}

export interface SourceImageRichBlock {
  kind: "source_image"
  title: string
  citation_id: string
  caption: string
}

export interface QuizRichBlock {
  kind: "quiz"
  title: string
  prompt: string
  options: QuizOption[]
  correct_option_id: QuizOptionId
  explanation: string
  citation_ids: string[]
}

export interface SupplyDemandRichBlock {
  kind: "supply_demand"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  params: SupplyDemandParams
  caption: string
}

export interface InteractiveControl {
  id: string
  label: string
  control_type: "slider" | "number" | "toggle"
  min_value: number
  max_value: number
  step: number
  default_value: number
  unit: string
}

export interface InteractiveCurve {
  name: string
  short_label: string
  expr: string
  x_from_expr: string
  x_to_expr: string
  style: "solid" | "dashed"
  tone: "primary" | "secondary" | "tertiary"
}

export interface InteractiveShadedRegion {
  label: string
  top_expr: string
  bottom_expr: string
  x_from_expr: string
  x_to_expr: string
  tone: "accent" | "warm" | "muted"
}

export interface InteractivePoint {
  label: string
  x_expr: string
  y_expr: string
  marker: boolean
}

export interface InteractiveMetric {
  label: string
  expr: string
  unit: string
  precision: number
  note: string
}

export interface InteractiveLabRichBlock {
  kind: "interactive_lab"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  summary_formula: string
  x_label: string
  y_label: string
  x_min: number
  x_max: number
  y_min: number
  y_max: number
  controls: InteractiveControl[]
  curves: InteractiveCurve[]
  shaded_regions: InteractiveShadedRegion[]
  key_points: InteractivePoint[]
  derived_metrics: InteractiveMetric[]
  caption: string
}

export interface DataTableColumn {
  label: string
  unit: string
  align: "left" | "right" | "center"
  numeric: boolean
}

export interface DataTableRichBlock {
  kind: "data_table"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  columns: DataTableColumn[]
  rows: string[][]
  default_sort_col?: number | null
  default_sort_dir: "asc" | "desc"
  caption: string
}

export interface GlossaryTerm {
  term: string
  short_def: string
  detail: string
  formula: string
  citation_ids: string[]
}

export interface GlossaryRichBlock {
  kind: "glossary"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  terms: GlossaryTerm[]
}

export interface FlashcardItem {
  front: string
  back: string
  hint: string
  tag: string
  citation_ids: string[]
}

export interface FlashcardsRichBlock {
  kind: "flashcards"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  cards: FlashcardItem[]
  caption: string
}

export interface QuizSetQuestion {
  id: string
  question_type: "single_choice" | "true_false" | "numeric"
  prompt: string
  options: QuizOption[]
  correct_option_id?: QuizOptionId | null
  numeric_answer?: number | null
  numeric_tolerance: number
  numeric_unit: string
  explanation: string
  knowledge_tag: string
  citation_ids: string[]
}

export interface QuizSetRichBlock {
  kind: "quiz_set"
  title: string
  data_origin: DataOriginV3
  citation_ids: string[]
  questions: QuizSetQuestion[]
  caption: string
}

export interface DegradedRichBlock {
  kind: "degraded"
  originalKind: string
  reason: string
}

export type AnswerBlockV3 =
  | MarkdownRichBlock
  | DiagramRichBlock
  | ExtendedChartRichBlock
  | MetricCardsRichBlock
  | SourceImageRichBlock
  | QuizRichBlock
  | SupplyDemandRichBlock
  | InteractiveLabRichBlock
  | DataTableRichBlock
  | GlossaryRichBlock
  | FlashcardsRichBlock
  | QuizSetRichBlock
  | DegradedRichBlock

export interface AnswerContentV3 {
  schema_version: 3
  mode: TurnMode
  provider: ProviderName
  model?: string | null
  reasoning_effort?: string | null
  usage?: AnswerUsage | null
  retrieval_mode?: RetrievalMode | null
  blocks: AnswerBlockV3[]
  web_citations?: import("../WebSearch").WebCitation[]
  citations: CitationSnapshot[]
  suggested_followup?: string | null
}

export interface ModelCatalogItem {
  slug: string
  display_name: string
  reasoning_efforts: string[]
  default_reasoning_effort: string | null
  supports_vision: boolean
  supports_structured_outputs: boolean
  context_window: number | null
}

export interface ModelCatalogResponse {
  available: boolean
  status: "ready" | "disabled" | "unauthorized" | "error"
  message: string | null
  models: ModelCatalogItem[]
  default_model: string | null
  fetched_at: string | null
}

export interface CompactionRecord {
  id: string
  conversation_id: string
  up_to_position: number
  summary_text: string
  compacted_turn_count: number
  source_chars: number
  summary_chars: number
  scope_hash: string
  created_at: string
}

export interface LastTurnUsage {
  input_tokens: number | null
  output_tokens: number | null
  model: string | null
  reasoning_effort: string | null
}

export interface ContextUsageResponse {
  conversation_id: string
  total_turns: number
  active_turns: number
  compacted_turns: number
  context_chars: number
  context_budget_chars: number
  estimated_tokens: number
  estimated_budget_tokens: number
  usage_ratio: number
  model_context_window: number | null
  has_compaction: boolean
  latest_compaction: CompactionRecord | null
  last_usage: LastTurnUsage | null
  can_compact: boolean
  context_tier?: "balanced" | "aggressive" | "extreme"
  auto_compact_enabled?: boolean
  auto_compact_threshold?: number
  max_turns?: number
}

export interface CompactResponse {
  compaction: CompactionRecord
  context: ContextUsageResponse
}
