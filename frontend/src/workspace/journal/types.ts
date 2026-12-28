import type { GenerationParams } from "../settings/learningPersonalizationApi"
import type { ExamQuestionSelection, StudyQuestionSelection } from "../forge/forgeApi"
import type { LearningAidRequest, LearningBlock } from "./learning/types"
import type { AnswerContentV3, AnswerUsage } from "./rich/types"
import type {
  AnswerContentV4,
  V4RetrievalTrace,
  V4TimingBreakdown,
  V4TurnIntent,
} from "./v4/types"

export type {
  AnswerContentV4,
  V4RetrievalTrace,
  V4TimingBreakdown,
  V4TurnIntent,
} from "./v4/types"

export type {
  ChartLearningBlock,
  ChartSeries,
  LearningAidKind,
  LearningAidMode,
  LearningAidPreferences,
  LearningAidRequest,
  LearningBlock,
  LearningDataOrigin,
  QuizLearningBlock,
  QuizOption,
  QuizOptionId,
  SupplyDemandLearningBlock,
} from "./learning/types"

export type {
  AnswerBlockV3,
  AnswerContentV3,
  AnswerUsage,
  CompactResponse,
  CompactionRecord,
  ContextUsageResponse,
  DiagramRichBlock,
  ExtendedChartRichBlock,
  MetricCardsRichBlock,
  ModelCatalogItem,
  ModelCatalogResponse,
  SourceImageRichBlock,
} from "./rich/types"

export interface Note {
  id: string
  notebook_id: string
  title: string
  markdown: string
  created_at: string
  updated_at: string
}

export interface Conversation {
  id: string
  notebook_id: string
  title: string
  created_at: string
  updated_at: string
  default_model?: string | null
  default_reasoning_effort?: string | null
  is_primary?: boolean
  pinned?: boolean
  parent_conversation_id?: string | null
  branched_from_message_id?: string | null
  message_count?: number
  last_message_preview?: string | null
}

export type TurnIntent = "auto" | "diagnose" | "scaffold" | "cram"
export type RegenerateStyle = "retry" | "shorter" | "detailed" | "simpler" | "rigorous"
export type MessageVersionStyle = "original" | RegenerateStyle
export type TurnMode = "sources_only" | "mixed" | "free"
export type ProviderName = "offline" | "responses" | "hub"
export type RetrievalMode = "direct_read" | "hybrid" | "lexical" | "pageindex"
export type RetrievalStrategy = "auto" | "hybrid" | "pageindex"
export type AnswerOrigin = "course" | "general" | "demo" | "insufficient"
export type TurnStatusStage = "retrieving" | "answering" | "saving"

export type CitationLocator =
  | {
      kind: "parsed"
      parser_id: "mineru" | "builtin"
      page?: number | null
    }
  | {
      kind: "pdf"
      page: number
    }
  | {
      kind: "text"
      line_start: number
      line_end: number
    }
  | {
      kind: "slide"
      slide: number
      object_kind: "text" | "table" | "chart" | "image"
      object_label?: string | null
      asset_id?: string | null
    }
  | {
      kind: "docx"
      block_index: number
      object_kind: "paragraph" | "table" | "image" | "chart"
      object_label?: string | null
      asset_id?: string | null
    }
  | {
      kind: "image"
      label?: string | null
      parser_id?: string | null
    }
  | {
      kind: "spreadsheet"
      sheet: string
      sheet_index?: number
      row_start: number
      row_end: number
      col_start?: number
      col_end?: number
    }

export interface AnswerPart {
  origin: AnswerOrigin
  markdown: string
  citation_ids: string[]
}

export interface CitationSnapshot {
  citation_id: string
  source_id: string
  source_version: number
  index_version: number
  filename: string
  locator: CitationLocator
  excerpt: string
  origin: "course"
}

export interface AnswerContentV2 {
  schema_version: 2
  mode: TurnMode
  provider: ProviderName
  parts: AnswerPart[]
  web_citations?: import("./WebSearch").WebCitation[]
  citations: CitationSnapshot[]
  learning_blocks?: LearningBlock[]
  model?: string | null
  reasoning_effort?: string | null
  usage?: AnswerUsage | null
  retrieval_mode?: RetrievalMode | null
  suggested_followup?: string | null
}

export interface HistoryMessageContentV1 {
  text: string
  exam_context?: string
  exam_image_count?: number
}

export type HistoryMessageContent =
  | HistoryMessageContentV1
  | AnswerContentV2
  | AnswerContentV3
  | AnswerContentV4

export interface ChatAttachmentMeta {
  id: string
  notebook_id: string
  kind: "image" | "document"
  filename: string
  mime: string
  byte_size: number
  width?: number | null
  height?: number | null
  preview_url?: string | null
  extracted_chars?: number
  large_document_hint?: boolean
  saved_source_id?: string | null
  created_at: string
}

export interface MessageVersionSnapshot {
  version_index: number
  style: MessageVersionStyle
  content_json: HistoryMessageContent
  ui_state_json?: Record<string, unknown> | null
  created_at: string
}

export interface HistoryMessage {
  id: string
  conversation_id: string
  position: number
  role: "user" | "assistant"
  content_json: HistoryMessageContent
  ui_state_json?: Record<string, unknown> | null
  attachments?: ChatAttachmentMeta[]
  active_version_index?: number
  versions?: MessageVersionSnapshot[]
  created_at: string
  status: string
}

export interface RegenerateTurnInput {
  recipients?: TurnRecipients
  run_id: string
  style: RegenerateStyle
  mode?: TurnMode
  selected_source_ids?: string[]
  provider?: ProviderName
  provider_id?: string
  model?: string
  reasoning_effort?: string
  response_format?: "v2" | "v3" | "v4"
  visual_review?: boolean
  retrieval_strategy?: RetrievalStrategy
  turn_intent?: TurnIntent
  visual_style?: "text_first" | "auto" | "proactive"
  active_skill_ids?: string[]
  learning_aids?: LearningAidRequest
  generation_params?: GenerationParams
  web_search?: boolean
  web_search_target?: string
}

export interface TurnInput {
  recipients?: TurnRecipients
  web_search?: boolean
  web_search_target?: string
  run_id: string
  question: string
  exam_selection?: ExamQuestionSelection | StudyQuestionSelection
  mode: TurnMode
  selected_source_ids: string[]
  provider?: ProviderName
  provider_id?: string
  learning_aids?: LearningAidRequest
  visual_review?: boolean
  model?: string
  reasoning_effort?: string
  response_format?: "v2" | "v3" | "v4"
  retrieval_strategy?: RetrievalStrategy
  turn_intent?: TurnIntent
  visual_style?: "text_first" | "auto" | "proactive"
  active_skill_ids?: string[]
  pin_source_ids?: string[]
  attachment_ids?: string[]
  generation_params?: GenerationParams
}

export interface AttachmentModelRecipient {
  provider_name: string
  model: string
  revision: string
}

export interface TurnRecipients {
  primary: string
  vision: AttachmentModelRecipient | null
  backup: AttachmentModelRecipient | null
}

export interface KnowledgeProviderCapability {
  default_provider: "offline"
  responses_available: boolean
  visual_review_available?: boolean
  responses_visual_review_available?: boolean
  hub_available?: boolean
  hub_vision_available?: boolean
  attachment_vision_helper?: AttachmentModelRecipient | null
  attachment_chat_backup?: AttachmentModelRecipient | null
}

export type TurnStreamEvent =
  | {
      event: "status"
      data: {
        run_id: string
        stage: TurnStatusStage
      }
    }
  | {
      event: "delta"
      data: {
        run_id: string
        text: string
      }
    }
  | {
      event: "thinking"
      data: {
        run_id: string
        text: string
      }
    }
  | {
      event: "completed"
      data: {
        run_id: string
        messages: [HistoryMessage, HistoryMessage]
      }
    }
  | {
      event: "error"
      data: {
        run_id: string
        code: string
        message: string
        retryable: boolean
      }
    }
  | {
      event: "cancelled"
      data: {
        run_id: string
      }
    }

export interface TurnCancelResponse {
  run_id: string
  state: "cancelled" | "completed"
}

export interface CreateNoteInput {
  request_id?: string
  title: string
  markdown?: string
}

export interface UpdateNoteInput {
  request_id?: string
  expected_updated_at?: string
  title?: string
  markdown?: string
  append_markdown?: string
}

export interface CreateConversationInput {
  title?: string
}

export interface WorkspaceErrorDetail {
  code: string
  message: string
}

export interface NotesPanelProps {
  railHost?:HTMLElement|null
  phone?:boolean
  editing?:boolean
  onEditing?:(value:boolean)=>void
  onSelected?:()=>void
  notebookId: string
  hideRailTitle?: boolean
  selectedNoteId?: string | null
  onNoteSaved?: () => void
  onDirtyChange?: (dirty: boolean) => void
  onOpenSource?: (sourceId: string) => void
}

export interface ConversationsPanelProps {
  notebookId: string
  refreshVersion?: number
  openConversationIds?: ReadonlySet<string>
  activeConversationId?: string | null
  onOpenConversation?: (conversation: Conversation) => void
  onPinConversation?: (conversation: Conversation) => void
  onConversationsLoaded?: (conversations: Conversation[]) => void
  onConversationRenamed?: (conversation: Conversation) => void
}

export interface ThreadNavigation {
  referenceHost?: HTMLElement | null
  openSource: (id: string) => void
  mobile: boolean
  forge?: (ids: string[]) => void
  tabControl?: "show" | "hide" | "omit"
  showWorkspace: () => void
  create: () => void
  creating: boolean
  manageSearch?: () => void
  manageModels: () => void
}

export interface ConversationThreadViewProps {
  navigation?: ThreadNavigation
  notebookId: string
  conversationId: string
  conversationTitle: string
  updatedAt?: string
  onOpenHub?: () => void
  onConversationResolved?: (conv: Conversation) => void
  onConversationRenamed?: (conv: Conversation) => void
  onOpenCitation?: (snapshot: CitationSnapshot, matchTerms?: readonly string[]) => void
  onConversationUpdated?: () => void
  onActiveTurnPromoted?: () => void
  onBranchFromMessage?: (payload: {
    notebookId: string
    conversationId: string
    messageId: string
  }) => void | Promise<void>
  onConversationStreamingChange?: (conversationId: string, streaming: boolean) => void
  unavailableCitationKeys?: ReadonlySet<string>
}
