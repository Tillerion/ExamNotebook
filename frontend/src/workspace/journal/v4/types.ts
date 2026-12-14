import type { Spec } from "@json-render/core"
import type {
  AnswerUsage,
  CitationSnapshot,
  ProviderName,
  RetrievalMode,
  TurnMode,
} from "../types"

export type V4SandboxLib = "katex" | "echarts" | "three"

export interface V4WidgetMeta {
  title?: string
  height?: number
  libs: V4SandboxLib[]
  caption?: string
}

export interface V4MarkdownPart {
  id: string
  kind: "markdown"
  content: string
  streaming: boolean
  startLine?: number
  endLine?: number
}

export interface V4SpecPart {
  id: string
  kind: "spec"
  raw: string
  rawLines: string[]
  spec: Spec | null
  streaming: boolean
  skippedLineCount: number
  patchesApplied: number
}

export type V4WidgetStage = "buffering" | "preview" | "ready"

export interface V4WidgetPart {
  id: string
  kind: "widget"
  raw: string
  meta: V4WidgetMeta
  style: string
  html: string
  script: string
  stage: V4WidgetStage
  streaming: boolean
}

export type V4MessagePart = V4MarkdownPart | V4SpecPart | V4WidgetPart

export type V4TurnIntent =
  | "auto"
  | "diagnose"
  | "scaffold"
  | "cram"
  | "general"
  | "diagnose_error"
  | "guided_step"
  | "exam_sprint"

export interface V4RetrievalTrace {
  strategy?: string
  selected_source_count?: number
  pinned_source_ids?: string[]
  read_sources?: Array<{
    source_id: string
    filename: string
    sections?: string[]
    hit_count?: number
  }>
  unread_sources?: Array<{
    source_id: string
    filename: string
    reason?: string
  }>
  second_hop_triggered?: boolean
  second_hop_queries?: string[]
  notes?: string[]
}

export interface V4TimingBreakdown {
  prepare_ms?: number
  history_ms?: number
  retrieval_ms?: number
  upstream_ttfb_ms?: number
  upstream_first_text_ms?: number
  backend_first_delta_ms?: number
  sse_first_delta_ms?: number
  upstream_to_sse_overhead_ms?: number
  browser_first_token_ms?: number
  persist_ms?: number
  total_ms?: number
}

export interface AnswerContentV4 {
  schema_version: 4
  mode: TurnMode
  provider: ProviderName
  raw_text: string
  parts?: Array<{
    id?: string
    kind: "markdown" | "spec" | "widget"
    content?: string
    spec?: Spec | null
    raw?: string
    meta?: V4WidgetMeta
    style?: string
    html?: string
    script?: string
  }>
  web_citations?: import("../WebSearch").WebCitation[]
  citations: CitationSnapshot[]
  model?: string | null
  reasoning_effort?: string | null
  usage?: AnswerUsage | null
  retrieval_mode?: RetrievalMode | null
  retrieval_trace?: V4RetrievalTrace | null
  timing?: V4TimingBreakdown | null
  turn_intent?: V4TurnIntent | null
  pedagogy_meta?: Record<string, unknown> | null
  suggested_followup?: string | null
  failover_notice?: string | null
  vision_relay_notice?: string | null
  truncated?: boolean
  finish_reason?: string | null
  ui_state?: Record<string, unknown> | null
}
