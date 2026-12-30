import { isTransportFailure, networkMessage } from "../networkError"
import { supports, remote, apiFetch as fetch } from "../../cloud/client"
import { formatLocatorLabel } from "../sources/formatters"
import type {
  ChatAttachmentMeta,
  CitationLocator,
  CitationSnapshot,
  CompactResponse,
  ContextUsageResponse,
  Conversation,
  CreateConversationInput,
  CreateNoteInput,
  HistoryMessage,
  KnowledgeProviderCapability,
  MessageVersionStyle,
  ModelCatalogResponse,
  Note,
  ProviderName,
  RegenerateStyle,
  RegenerateTurnInput,
  TurnCancelResponse,
  TurnInput,
  TurnMode,
  TurnStreamEvent,
  UpdateNoteInput,
  WorkspaceErrorDetail,
} from "./types"
import { runTurnWithReconnect } from "./turnStream"

export const MAX_TITLE_LENGTH = 120
export const MAX_NOTE_MARKDOWN_BYTES = 256 * 1024
export const MAX_QUESTION_CHARS = 2000
export const MAX_SELECTED_SOURCES = 50

const WORKSPACE_ACTION_HEADER = "workspace"
const API_PREFIX = "/api/v1"
const utf8Encoder = new TextEncoder()

export class JournalApiError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = "JournalApiError"
    this.status = status
    this.code = code
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  )
}

export function utf8ByteLength(text: string): number {
  return utf8Encoder.encode(text).length
}

export function validateTitle(rawTitle: string): {
  ok: true
  value: string
} | {
  ok: false
  message: string
} {
  const trimmed = rawTitle.trim()
  if (trimmed.length === 0) {
    return { ok: false, message: "标题不能为空。" }
  }
  if (trimmed.length > MAX_TITLE_LENGTH) {
    return { ok: false, message: `标题长度不能超过 ${MAX_TITLE_LENGTH} 个字符。` }
  }
  return { ok: true, value: trimmed }
}

export function validateOptionalTitle(rawTitle: string): {
  ok: true
  value: string | undefined
} | {
  ok: false
  message: string
} {
  const trimmed = rawTitle.trim()
  if (trimmed.length === 0) {
    return { ok: true, value: undefined }
  }
  if (trimmed.length > MAX_TITLE_LENGTH) {
    return { ok: false, message: `标题长度不能超过 ${MAX_TITLE_LENGTH} 个字符。` }
  }
  return { ok: true, value: trimmed }
}

export function validateNoteMarkdown(markdown: string): {
  ok: true
} | {
  ok: false
  message: string
} {
  if (utf8ByteLength(markdown) > MAX_NOTE_MARKDOWN_BYTES) {
    return { ok: false, message: "笔记正文超出 256 KiB 上限。" }
  }
  return { ok: true }
}

export function buildNotePatch(
  original: Pick<Note, "title" | "markdown">,
  draftTitle: string,
  draftMarkdown: string,
): UpdateNoteInput | null {
  const patch: UpdateNoteInput = {}
  const trimmedTitle = draftTitle.trim()
  if (trimmedTitle !== original.title) {
    patch.title = trimmedTitle
  }
  if (draftMarkdown !== original.markdown) {
    patch.markdown = draftMarkdown
  }
  if (patch.title === undefined && patch.markdown === undefined) {
    return null
  }
  return patch
}

export function sortByUpdatedDesc<T extends { updated_at: string; id: string }>(
  items: readonly T[],
): T[] {
  return [...items].sort((a, b) => {
    const timeDiff = b.updated_at.localeCompare(a.updated_at)
    if (timeDiff !== 0) return timeDiff
    return b.id.localeCompare(a.id)
  })
}

export function sortMessagesByPosition(
  items: readonly HistoryMessage[],
): HistoryMessage[] {
  return [...items].sort((a, b) => {
    if (a.position !== b.position) return a.position - b.position
    return a.id.localeCompare(b.id)
  })
}

export function mergeHistoryMessages(
  existing: readonly HistoryMessage[],
  incoming: readonly HistoryMessage[],
  conversationId: string,
): HistoryMessage[] {
  const byId = new Map<string, HistoryMessage>()
  for (const item of existing) {
    if (item.conversation_id === conversationId) {
      byId.set(item.id, item)
    }
  }
  for (const item of incoming) {
    if (item.conversation_id === conversationId) {
      byId.set(item.id, item)
    }
  }
  return sortMessagesByPosition([...byId.values()])
}

export function unicodeLength(text: string): number {
  return Array.from(text).length
}

export function validateQuestionText(rawQuestion: string):
  | { ok: true; value: string }
  | { ok: false; message: string } {
  const trimmed = rawQuestion.trim()
  if (trimmed.length === 0) {
    return { ok: false, message: "请输入问题内容。" }
  }
  if (trimmed.includes("\u0000")) {
    return { ok: false, message: "问题内容包含无效控制字符。" }
  }
  if (unicodeLength(trimmed) > MAX_QUESTION_CHARS) {
    return {
      ok: false,
      message: `问题长度不能超过 ${MAX_QUESTION_CHARS} 个字符。`,
    }
  }
  return { ok: true, value: trimmed }
}

export function formatCitationLocator(locator: CitationLocator): string {
  if (locator.kind === "parsed") {
    return formatLocatorLabel(locator)
  }
  if (locator.kind === "pdf") {
    return `第 ${locator.page} 页`
  }
  if (locator.kind === "text") {
    return locator.line_start === locator.line_end
      ? `第 ${locator.line_start} 行`
      : `第 ${locator.line_start}–${locator.line_end} 行`
  }
  if (locator.kind === "slide") {
    const suffix =
      locator.object_kind === "chart"
        ? " · 图表"
        : locator.object_kind === "table"
          ? " · 表格"
          : locator.object_kind === "image"
            ? " · 图片"
            : ""
    return `第 ${locator.slide} 页幻灯片${suffix}`
  }
  if (locator.kind === "image") {
    return locator.label ? `图片 · ${locator.label}` : "图片原件"
  }
  if (locator.kind === "spreadsheet") {
    const rowsLabel =
      locator.row_start === locator.row_end
        ? `第 ${locator.row_start} 行`
        : `第 ${locator.row_start}–${locator.row_end} 行`
    return `工作表「${locator.sheet}」${rowsLabel}`
  }
  if (locator.object_kind === "image") {
    return `文档第 ${locator.block_index} 处 · 图片`
  }
  if (locator.object_kind === "table") {
    return `文档第 ${locator.block_index} 处 · 表格`
  }
  if (locator.object_kind === "chart") {
    return `文档第 ${locator.block_index} 处 · 图表`
  }
  return `文档第 ${locator.block_index} 段`
}

export function buildCitationLocatorKey(
  snapshot: Pick<CitationSnapshot, "source_id" | "source_version" | "locator">,
): string {
  let loc: string
  if (snapshot.locator.kind === "pdf") {
    loc = `pdf:${snapshot.locator.page}`
  } else if (snapshot.locator.kind === "text") {
    loc = `text:${snapshot.locator.line_start}-${snapshot.locator.line_end}`
  } else if (snapshot.locator.kind === "slide") {
    loc = `slide:${snapshot.locator.slide}:${snapshot.locator.object_kind}:${snapshot.locator.asset_id ?? ""}`
  } else if (snapshot.locator.kind === "image") {
    loc = `image:${snapshot.locator.label ?? ""}`
  } else if (snapshot.locator.kind === "spreadsheet") {
    loc = `sheet:${snapshot.locator.sheet}:${snapshot.locator.row_start}-${snapshot.locator.row_end}`
  } else if (snapshot.locator.kind === "parsed") {
    loc = `parsed:${snapshot.locator.parser_id}:${snapshot.locator.page ?? ""}`
  } else {
    loc = `docx:${snapshot.locator.block_index}:${snapshot.locator.object_kind}:${snapshot.locator.asset_id ?? ""}`
  }
  return `${snapshot.source_id}:v${snapshot.source_version}:${loc}`
}

export interface RegenerateStyleOption {
  id: RegenerateStyle
  label: string
  description: string
  shortTag: string
}

export const REGENERATE_STYLE_OPTIONS: readonly RegenerateStyleOption[] = [
  {
    id: "retry",
    label: "直接重试",
    description: "按原要求重新作答",
    shortTag: "重试",
  },
  {
    id: "shorter",
    label: "更简短",
    description: "提炼核心结论与关键步骤，减少冗余",
    shortTag: "更简短",
  },
  {
    id: "detailed",
    label: "更详尽",
    description: "补全完整推导、边界条件与典型例题",
    shortTag: "更详尽",
  },
  {
    id: "simpler",
    label: "更直白",
    description: "换用大白话与直观类比讲透抽象概念",
    shortTag: "更直白",
  },
  {
    id: "rigorous",
    label: "更严谨",
    description: "按教材与考试大题的标准规范学术表述",
    shortTag: "更严谨",
  },
] as const

export function formatVersionStyleTag(style: MessageVersionStyle | undefined): string | null {
  if (!style || style === "original") return "原版"
  const found = REGENERATE_STYLE_OPTIONS.find((item) => item.id === style)
  return found?.shortTag ?? null
}

export function getTurnModeLabel(mode: TurnMode): string {
  switch (mode) {
    case "sources_only":
      return "仅限资料"
    case "mixed":
      return "智能混合"
    case "free":
      return "自由问答"
  }
}

export function getProviderLabel(provider: ProviderName): string {
  if (provider === "hub") return "模型厂商"
  return provider === "responses" ? "订阅回答" : "离线演示"
}

export function formatTimestamp(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return iso
  }
  const pad = (value: number) => String(value).padStart(2, "0")
  const year = date.getFullYear()
  const month = pad(date.getMonth() + 1)
  const day = pad(date.getDate())
  const hours = pad(date.getHours())
  const minutes = pad(date.getMinutes())
  return `${year}-${month}-${day} ${hours}:${minutes}`
}

function isWorkspaceErrorDetail(value: unknown): value is WorkspaceErrorDetail {
  if (typeof value !== "object" || value === null) return false
  const record = value as Record<string, unknown>
  return typeof record.code === "string" && typeof record.message === "string"
}

function defaultErrorMessage(status: number): string {
  if (status === 404) return "未找到目标课程或记录。"
  if (status === 409) return "请求与当前状态冲突。"
  if (status === 413) return "内容过大，无法保存。"
  if (status === 422) return "输入格式不符合要求。"
  if (status >= 500) return "服务暂时不可用，请重试。"
  return "请求失败，请重试。"
}

export function formatErrorMessage(error: unknown, fallback = "请求失败，请重试。"): string {
  if (error instanceof JournalApiError && error.message.trim().length > 0) {
    return error.message
  }
  if (isTransportFailure(error)) return networkMessage
  if (error instanceof Error && error.message.trim().length > 0) {
    return error.message
  }
  return fallback
}

async function parseErrorResponse(response: Response): Promise<JournalApiError> {
  try {
    const body: unknown = await response.json()
    if (typeof body === "object" && body !== null && "detail" in body) {
      const detail = (body as { detail: unknown }).detail
      if (isWorkspaceErrorDetail(detail)) {
        return new JournalApiError(response.status, detail.code, detail.message)
      }
      if (typeof detail === "string" && detail.trim().length > 0) {
        return new JournalApiError(response.status, "request_failed", detail)
      }
    }
  } catch {
    // Non-JSON error body; fall through to status-based message.
  }
  return new JournalApiError(
    response.status,
    "request_failed",
    defaultErrorMessage(response.status),
  )
}

async function requestJson<T>(
  path: string,
  options: {
    method: "GET" | "POST" | "PATCH" | "DELETE"
    body?: unknown
    signal?: AbortSignal
    fresh?: boolean
    workspace?: string
  },
): Promise<T> {
  const headers: Record<string, string> = {}
  if(options.workspace) headers["x-exam-reader"]=options.workspace
  let serializedBody: string | undefined

  if (options.method !== "GET") {
    headers["X-ExamNotebook-Action"] = WORKSPACE_ACTION_HEADER
    if (options.method !== "DELETE" || options.body !== undefined) {
      headers["Content-Type"] = "application/json"
      serializedBody = JSON.stringify(options.body ?? {})
    }
  }

  const response = await fetch(`${API_PREFIX}${path}`, {
    method: options.method,
    headers,
    body: serializedBody,
    signal: options.signal,
    cache: options.fresh ? "reload" : options.method === "GET" ? "no-store" : undefined,
  })

  if (!response.ok) {
    throw await parseErrorResponse(response)
  }

  return (await response.json()) as T
}

function encodeSegment(segment: string): string {
  return encodeURIComponent(segment)
}

export function listNotes(
  notebookId: string,
  signal?: AbortSignal,
): Promise<Note[]> {
  return requestJson<Note[]>(
    `/notebooks/${encodeSegment(notebookId)}/notes`,
    { method: "GET", signal },
  )
}

export function getNote(
  notebookId: string,
  noteId: string,
  signal?: AbortSignal,
  workspace?: string,
): Promise<Note> {
  return requestJson<Note>(
    `/notebooks/${encodeSegment(notebookId)}/notes/${encodeSegment(noteId)}`,
    { method: "GET", signal, workspace },
  )
}

export function createNote(
  notebookId: string,
  input: CreateNoteInput,
  signal?: AbortSignal,
): Promise<Note> {
  const payload: CreateNoteInput = {
    ...(input.request_id ? { request_id: input.request_id } : {}),
    title: input.title,
    ...(input.markdown !== undefined ? { markdown: input.markdown } : {}),
  }
  return requestJson<Note>(
    `/notebooks/${encodeSegment(notebookId)}/notes`,
    { method: "POST", body: payload, signal },
  )
}

export interface SaveChatTurnToNoteInput {
  request_id?: string
  mode: "create" | "append"
  title?: string
  target_note_id?: string
  answer_markdown: string
  web_message_id?: string
  user_question?: string
  include_question?: boolean
  include_images?: boolean
  archive_long_docs?: boolean
  attachment_ids?: string[]
  citations?: Array<{
    source_id?: string
    filename: string
    locator?: Record<string, unknown>
  }>
}

export interface SaveChatTurnToNoteResponse {
  note: Note
  copied_images: number
  archived_sources: number
}

export function saveChatTurnToNote(
  notebookId: string,
  input: SaveChatTurnToNoteInput,
  signal?: AbortSignal,
): Promise<SaveChatTurnToNoteResponse> {
  return requestJson<SaveChatTurnToNoteResponse>(
    `/notebooks/${encodeSegment(notebookId)}/notes/from-chat-turn`,
    { method: "POST", body: input, signal },
  )
}

export interface SaveChatTurnsToNoteInput {
  request_id?: string
  mode: "create" | "append"
  title?: string
  target_note_id?: string
  include_question: boolean
  include_images: boolean
  archive_long_docs: boolean
  include_toc?: boolean
  turns: Array<{
    answer_markdown: string
    web_message_id?: string
    user_question?: string
    attachment_ids?: string[]
    citations?: Array<{
      source_id?: string | null
      filename: string
      locator?: Record<string, unknown> | null
    }>
    client_images?: Array<{
      placeholder: string
      filename: string
      mime: "image/png" | "image/jpeg" | "image/webp"
      data_base64: string
    }>
  }>
}

export function saveChatTurnsToNote(
  notebookId: string,
  input: SaveChatTurnsToNoteInput,
  signal?: AbortSignal,
): Promise<SaveChatTurnToNoteResponse> {
  return requestJson<SaveChatTurnToNoteResponse>(
    `/notebooks/${encodeSegment(notebookId)}/notes/from-chat-turns`,
    { method: "POST", body: input, signal },
  )
}

export interface ExportConversationMarkdownInput {
  flavor: "obsidian" | "standard"
  attachment_folder: string
  include_question: boolean
  include_images: boolean
  include_toc: boolean
  include_widget_html: boolean
  title?: string
  turns: Array<{
    user_question?: string
    answer_markdown: string
    attachment_ids?: string[]
    citations?: Array<{
      source_id?: string | null
      filename: string
      locator?: Record<string, unknown> | null
    }>
    captured_assets?: Array<{
      token: string
      kind: "image" | "svg" | "widget_html"
      filename_hint: string
      mime: string
      data_base64: string
      alt: string
    }>
  }>
}

export async function exportConversationMarkdown(
  notebookId: string,
  conversationId: string,
  input: ExportConversationMarkdownInput,
  signal?: AbortSignal,
): Promise<{
  blob: Blob
  filename: string
  kind: "markdown" | "zip"
  attachmentCount: number
}> {
  const response = await fetch(
    `/api/v1/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/export-markdown`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-ExamNotebook-Action": "workspace",
      },
      body: JSON.stringify(input),
      credentials: "same-origin",
      signal,
    },
  )
  if (!response.ok) {
    let detail = `导出对话失败（HTTP ${response.status}）。`
    try {
      const body = (await response.json()) as { detail?: string; error?: { message?: string } }
      if (typeof body?.error?.message === "string") detail = body.error.message
      else if (typeof body?.detail === "string") detail = body.detail
    } catch {
      // ignore
    }
    throw new Error(detail)
  }
  const blob = await response.blob()
  const rawName = response.headers.get("X-ExamNotebook-Export-Filename") || ""
  const kind = response.headers.get("X-ExamNotebook-Export-Kind") === "zip" ? "zip" : "markdown"
  const attachmentCount = Number(response.headers.get("X-ExamNotebook-Attachment-Count") || "0") || 0
  let filename = rawName ? decodeURIComponent(rawName) : kind === "zip" ? "课程对话导出.zip" : "课程对话导出.md"
  if (!filename) filename = kind === "zip" ? "课程对话导出.zip" : "课程对话导出.md"
  return { blob, filename, kind, attachmentCount }
}

export function updateNote(
  notebookId: string,
  noteId: string,
  input: UpdateNoteInput,
  signal?: AbortSignal,
  workspace?: string,
): Promise<Note & { attachment_rewrites?: { from: string; to: string }[] }> {
  const payload: UpdateNoteInput = {}
  if (input.title !== undefined) {
    payload.title = input.title
  }
  if (input.markdown !== undefined) {
    payload.markdown = input.markdown
  }
  if (input.expected_updated_at !== undefined) payload.expected_updated_at = input.expected_updated_at
  if (input.request_id !== undefined) payload.request_id = input.request_id
  if (input.append_markdown !== undefined) payload.append_markdown = input.append_markdown
  if (payload.title === undefined && payload.markdown === undefined && payload.append_markdown === undefined) {
    return Promise.reject(
      new JournalApiError(422, "empty_patch", "未检测到可保存的更改。"),
    )
  }
  return requestJson<Note>(
    `/notebooks/${encodeSegment(notebookId)}/notes/${encodeSegment(noteId)}`,
    { method: "PATCH", body: payload, signal, workspace },
  )
}

export function listConversations(
  notebookId: string,
  signal?: AbortSignal,
  fresh = false,
): Promise<Conversation[]> {
  return requestJson<Conversation[]>(
    `/notebooks/${encodeSegment(notebookId)}/conversations`,
    { method: "GET", signal, fresh },
  )
}

export function createConversation(
  notebookId: string,
  input: CreateConversationInput = {},
  signal?: AbortSignal,
): Promise<Conversation> {
  const payload: CreateConversationInput =
    input.title !== undefined ? { title: input.title } : {}
  return requestJson<Conversation>(
    `/notebooks/${encodeSegment(notebookId)}/conversations`,
    { method: "POST", body: payload, signal },
  )
}

export function listConversationMessages(
  notebookId: string,
  conversationId: string,
  signal?: AbortSignal,
): Promise<HistoryMessage[]> {
  return requestJson<HistoryMessage[]>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/messages`,
    { method: "GET", signal },
  )
}

export function conversationTurnsUrl(
  notebookId: string,
  conversationId: string,
): string {
  return `${API_PREFIX}/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/turns`
}

export function conversationTurnCancelUrl(
  notebookId: string,
  conversationId: string,
  runId: string,
): string {
  return `${API_PREFIX}/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/turns/${encodeSegment(runId)}/cancel`
}

export function getKnowledgeProviderCapability(
  signal?: AbortSignal,
): Promise<KnowledgeProviderCapability> {
  return requestJson<KnowledgeProviderCapability>("/knowledge/provider", {
    method: "GET",
    signal,
  })
}

export function getKnowledgeModelCatalog(options?: {
  refresh?: boolean
  signal?: AbortSignal
}): Promise<ModelCatalogResponse> {
  if (!supports("models")) return Promise.resolve({
    available: false, status: "disabled", models: [], default_model: null,
    message: "远程工作区仅使用本人配置的模型。", fetched_at: null,
  })
  const qs = options?.refresh && !remote ? "?refresh=true" : ""
  return requestJson<ModelCatalogResponse>(`/knowledge/models${qs}`, {
    method: "GET",
    signal: options?.signal,
  })
}

export function updateConversation(
  notebookId: string,
  conversationId: string,
  patch: {
    title?: string
    pinned?: boolean
    default_model?: string | null
    default_reasoning_effort?: string | null
  },
  signal?: AbortSignal,
): Promise<Conversation> {
  return requestJson<Conversation>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}`,
    { method: "PATCH", body: patch, signal },
  )
}

export function deleteConversation(
  notebookId: string,
  conversationId: string,
  signal?: AbortSignal,
): Promise<{ deleted: string }> {
  return requestJson<{ deleted: string }>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}`,
    { method: "DELETE", signal },
  )
}

export function setPrimaryConversation(
  notebookId: string,
  conversationId: string,
  signal?: AbortSignal,
): Promise<Conversation> {
  return requestJson<Conversation>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/set-primary`,
    { method: "POST", body: {}, signal },
  )
}

export function branchConversation(
  notebookId: string,
  conversationId: string,
  messageId: string,
  signal?: AbortSignal,
): Promise<Conversation> {
  return requestJson<Conversation>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/branch`,
    { method: "POST", body: { message_id: messageId }, signal },
  )
}

export function getConversationContext(
  notebookId: string,
  conversationId: string,
  options?: {
    modelContextWindow?: number | null
    signal?: AbortSignal
  },
): Promise<ContextUsageResponse> {
  const qs =
    options?.modelContextWindow && options.modelContextWindow >= 1000
      ? `?model_context_window=${encodeURIComponent(String(options.modelContextWindow))}`
      : ""
  return requestJson<ContextUsageResponse>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/context${qs}`,
    { method: "GET", signal: options?.signal },
  )
}

export function compactConversationContext(
  notebookId: string,
  conversationId: string,
  input?: {
    keep_recent_turns?: number
    custom_instruction?: string
  },
  signal?: AbortSignal,
): Promise<CompactResponse> {
  const body: Record<string, unknown> = {}
  if (input?.keep_recent_turns !== undefined) {
    body.keep_recent_turns = input.keep_recent_turns
  }
  if (input?.custom_instruction?.trim()) {
    body.custom_instruction = input.custom_instruction.trim()
  }
  return requestJson<CompactResponse>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/compact`,
    { method: "POST", body, signal },
  )
}

export function patchMessageUiState(
  notebookId: string,
  conversationId: string,
  messageId: string,
  uiState: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<{ message_id: string; ui_state_json: Record<string, unknown> }> {
  return requestJson<{ message_id: string; ui_state_json: Record<string, unknown> }>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/messages/${encodeSegment(messageId)}/ui-state`,
    { method: "PATCH", body: { ui_state: uiState }, signal },
  )
}

export function startConversationTurn(params: {
  notebookId: string
  conversationId: string
  input: TurnInput
  signal: AbortSignal
  onEvent: (event: TurnStreamEvent) => void
  onReconnecting?: () => void
}): Promise<{ outcome: "terminal" | "still_running" }> {
  const hasLearningAids =
    params.input.learning_aids !== undefined &&
    (params.input.learning_aids.requested.length > 0 ||
      params.input.learning_aids.auto.length > 0)
  const payload: TurnInput = {
    ...(params.input.recipients ? { recipients: params.input.recipients } : {}),
    run_id: params.input.run_id,
    question: params.input.question,
    ...(params.input.web_search === true
      ? { web_search: true, web_search_target: params.input.web_search_target } : {}),
    mode: params.input.mode,
    selected_source_ids:
      params.input.mode === "free" ? [] : [...params.input.selected_source_ids],
    ...(params.input.provider !== undefined
      ? { provider: params.input.provider }
      : {}),
    ...(params.input.provider_id ? { provider_id: params.input.provider_id } : {}),
    ...(params.input.retrieval_strategy ? { retrieval_strategy: params.input.retrieval_strategy } : {}),
    ...(hasLearningAids && params.input.learning_aids
      ? {
          learning_aids: {
            requested: [...params.input.learning_aids.requested],
            auto: [...params.input.learning_aids.auto],
          },
        }
      : {}),
    ...(params.input.visual_review === true ? { visual_review: true } : {}),
    ...(params.input.exam_selection ? { exam_selection: params.input.exam_selection } : {}),
    ...(params.input.model ? { model: params.input.model } : {}),
    ...(params.input.reasoning_effort
      ? { reasoning_effort: params.input.reasoning_effort }
      : {}),
    ...(params.input.response_format
      ? { response_format: params.input.response_format }
      : {}),
    ...(params.input.turn_intent && params.input.turn_intent !== "auto"
      ? { turn_intent: params.input.turn_intent }
      : {}),
    ...(params.input.pin_source_ids && params.input.pin_source_ids.length > 0 && params.input.mode !== "free"
      ? { pin_source_ids: [...params.input.pin_source_ids] }
      : {}),
    ...(params.input.attachment_ids && params.input.attachment_ids.length > 0
      ? { attachment_ids: [...params.input.attachment_ids] }
      : {}),
    ...(params.input.generation_params
      ? { generation_params: params.input.generation_params }
      : {}),
  }
  return runTurnWithReconnect({
    notebookId: params.notebookId,
    conversationId: params.conversationId,
    input: payload,
    turnIntent: params.input.turn_intent,
    signal: params.signal,
    parseHttpError: parseErrorResponse,
    onEvent: params.onEvent,
    onReconnecting: params.onReconnecting,
    turnsPath: conversationTurnsUrl(params.notebookId, params.conversationId),
  })
}

export function cancelConversationTurn(
  notebookId: string,
  conversationId: string,
  runId: string,
  signal?: AbortSignal,
): Promise<TurnCancelResponse> {
  return requestJson<TurnCancelResponse>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/turns/${encodeSegment(runId)}/cancel`,
    { method: "POST", body: {}, signal },
  )
}

export function regenerateConversationMessage(params: {
  notebookId: string
  conversationId: string
  messageId: string
  input: RegenerateTurnInput
  signal: AbortSignal
  onEvent: (event: TurnStreamEvent) => void
  onReconnecting?: () => void
}): Promise<{ outcome: "terminal" | "still_running" }> {
  const path = `${API_PREFIX}/notebooks/${encodeSegment(params.notebookId)}/conversations/${encodeSegment(params.conversationId)}/messages/${encodeSegment(params.messageId)}/regenerate`
  return runTurnWithReconnect({
    notebookId: params.notebookId,
    conversationId: params.conversationId,
    input: params.input,
    turnIntent: params.input.turn_intent,
    signal: params.signal,
    parseHttpError: parseErrorResponse,
    onEvent: params.onEvent,
    onReconnecting: params.onReconnecting,
    turnsPath: path,
  })
}

export function switchMessageActiveVersion(
  notebookId: string,
  conversationId: string,
  messageId: string,
  versionIndex: number,
  signal?: AbortSignal,
): Promise<HistoryMessage> {
  return requestJson<HistoryMessage>(
    `/notebooks/${encodeSegment(notebookId)}/conversations/${encodeSegment(conversationId)}/messages/${encodeSegment(messageId)}/active-version`,
    {
      method: "PATCH",
      body: { version_index: versionIndex },
      signal,
    },
  )
}

export function listPendingAttachments(
  notebookId: string, conversationId: string, ids: string[], signal: AbortSignal,
): Promise<ChatAttachmentMeta[]> {
  const query = new URLSearchParams()
  for (const id of ids) query.append("ids", id)
  return requestJson<ChatAttachmentMeta[]>(
    "/notebooks/" + encodeSegment(notebookId) + "/conversations/" + encodeSegment(conversationId) +
      "/pending-attachments?" + query,
    { method: "GET", signal },
  )
}

export async function uploadChatAttachments(
  notebookId: string,
  files: readonly File[],
  conversationId?: string | null,
  uploadId: string = crypto.randomUUID(),
): Promise<ChatAttachmentMeta[]> {
  const form = new FormData()
  for (const file of files) {
    form.append("files", file, file.name)
  }
  if (conversationId) {
    form.append("conversation_id", conversationId)
  }
  // One retry for a lost response. The local server recognizes the same batch.
  form.append("upload_id", uploadId)
  const upload = async () => {
    const response = await fetch(
      API_PREFIX + "/notebooks/" + encodeSegment(notebookId) + "/chat-attachments",
      {
        method: "POST",
        headers: { "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER },
        body: form,
      },
    )
    if (!response.ok) throw await parseErrorResponse(response)
    return (await response.json()) as ChatAttachmentMeta[]
  }
  try {
    return await upload()
  } catch (error) {
    if (!(error instanceof TypeError || error instanceof SyntaxError)) throw error
    return upload()
  }
}

export function deleteChatAttachment(
  notebookId: string,
  attachmentId: string,
): Promise<{ deleted: string }> {
  return requestJson<{ deleted: string }>(
    `/notebooks/${encodeSegment(notebookId)}/chat-attachments/${encodeSegment(attachmentId)}`,
    { method: "DELETE" },
  )
}

export function saveChatAttachmentToSources(
  notebookId: string,
  attachmentId: string,
): Promise<{
  attachment_id: string
  source_id: string
  filename?: string
  index_status?: string
  already_saved: boolean
}> {
  return requestJson(
    `/notebooks/${encodeSegment(notebookId)}/chat-attachments/${encodeSegment(attachmentId)}/save-to-sources`,
    { method: "POST", body: {} },
  )
}
