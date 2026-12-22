import { remote, apiFetch as fetch } from "../../cloud/client"
import { parseWebCitations } from "./WebSearch"
import type { Spec } from "@json-render/core"
import { parseLearningBlocks } from "./learning/parseLearningBlocks"
import { isAnswerContentV3Shape, parseAnswerContentV3 } from "./rich/parseRichReply"
import { parseV4StreamIncremental } from "./v4/streamSegmenter"
import type {
  AnswerContentV4,
  V4MessagePart,
  V4RetrievalTrace,
  V4SandboxLib,
  V4TimingBreakdown,
  V4TurnIntent,
  V4WidgetMeta,
} from "./v4/types"
import type {
  AnswerContentV2,
  AnswerContentV3,
  AnswerOrigin,
  AnswerPart,
  CitationLocator,
  CitationSnapshot,
  HistoryMessage,
  ProviderName,
  RegenerateTurnInput,
  TurnInput,
  TurnIntent,
  TurnMode,
  TurnStatusStage,
  TurnStreamEvent,
} from "./types"

const VALID_MODES = new Set<TurnMode>(["sources_only", "mixed", "free"])
const VALID_PROVIDERS = new Set<ProviderName>(["offline", "responses", "hub"])
const VALID_ORIGINS = new Set<AnswerOrigin>([
  "course",
  "general",
  "demo",
  "insufficient",
])
const VALID_STAGES = new Set<TurnStatusStage>([
  "retrieving",
  "answering",
  "saving",
])

export class TurnTransportError extends Error {
  readonly code: string
  readonly retryable: boolean
  readonly status?: number

  constructor(
    code: string,
    message: string,
    retryable: boolean,
    status?: number,
  ) {
    super(message)
    this.name = "TurnTransportError"
    this.code = code
    this.retryable = retryable
    this.status = status
  }
}

export function isAbortLike(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted) return true
  if (error instanceof DOMException && error.name === "AbortError") return true
  if (error instanceof Error && error.name === "AbortError") return true
  return false
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

const VALID_SLIDE_OBJECTS = new Set(["text", "table", "chart", "image"])
const VALID_DOCX_OBJECTS = new Set(["paragraph", "table", "image", "chart"])
const ASSET_ID_RE = /^[a-z0-9_-]{4,64}$/

function parseOptionalLabel(value: unknown): string | null | undefined {
  if (value === undefined) return undefined
  if (value === null) return null
  if (typeof value === "string" && value.trim().length > 0 && value.length <= 160) {
    return value
  }
  return undefined
}

function parseOptionalAssetId(value: unknown): string | null | undefined {
  if (value === undefined) return undefined
  if (value === null) return null
  if (typeof value === "string" && ASSET_ID_RE.test(value)) {
    return value
  }
  return undefined
}

function parseLocator(raw: unknown): CitationLocator | null {
  if (!isPlainRecord(raw)) return null
  if (raw.kind === "parsed" && (raw.parser_id === "mineru" || raw.parser_id === "builtin")) {
    if (raw.page == null) return { kind: "parsed", parser_id: raw.parser_id }
    if (typeof raw.page === "number" && Number.isSafeInteger(raw.page) && raw.page > 0) {
      return { kind: "parsed", parser_id: raw.parser_id, page: raw.page }
    }
    return null
  }
  if (raw.kind === "image") {
    const label = parseOptionalLabel(raw.label)
    const parserId = parseOptionalLabel(raw.parser_id)
    return {
      kind: "image",
      ...(label !== undefined ? { label } : {}),
      ...(parserId !== undefined && (parserId === null || parserId.length <= 64)
        ? { parser_id: parserId }
        : {}),
    }
  }
  if (raw.kind === "spreadsheet") {
    const sheet = parseOptionalLabel(raw.sheet)
    const rowStart = raw.row_start
    const rowEnd = raw.row_end
    const sheetIndex = raw.sheet_index ?? 0
    const colStart = raw.col_start ?? 1
    const colEnd = raw.col_end ?? colStart
    if (
      !sheet ||
      typeof rowStart !== "number" || !Number.isSafeInteger(rowStart) || rowStart < 1 ||
      typeof rowEnd !== "number" || !Number.isSafeInteger(rowEnd) || rowEnd < rowStart ||
      typeof sheetIndex !== "number" || !Number.isSafeInteger(sheetIndex) || sheetIndex < 0 ||
      typeof colStart !== "number" || !Number.isSafeInteger(colStart) || colStart < 1 ||
      typeof colEnd !== "number" || !Number.isSafeInteger(colEnd) || colEnd < colStart
    ) {
      return null
    }
    return {
      kind: "spreadsheet", sheet, sheet_index: sheetIndex,
      row_start: rowStart, row_end: rowEnd, col_start: colStart, col_end: colEnd,
    }
  }
  if (raw.kind === "pdf") {
    if (typeof raw.page === "number" && Number.isSafeInteger(raw.page) && raw.page >= 1) {
      return { kind: "pdf", page: raw.page }
    }
    return null
  }
  if (raw.kind === "text") {
    if (
      typeof raw.line_start === "number" &&
      Number.isSafeInteger(raw.line_start) &&
      raw.line_start >= 1 &&
      typeof raw.line_end === "number" &&
      Number.isSafeInteger(raw.line_end) &&
      raw.line_end >= raw.line_start
    ) {
      return {
        kind: "text",
        line_start: raw.line_start,
        line_end: raw.line_end,
      }
    }
    return null
  }
  if (raw.kind === "slide") {
    const objectKind =
      typeof raw.object_kind === "string" ? raw.object_kind : "text"
    if (
      typeof raw.slide === "number" &&
      Number.isSafeInteger(raw.slide) &&
      raw.slide >= 1 &&
      VALID_SLIDE_OBJECTS.has(objectKind)
    ) {
      const assetId = parseOptionalAssetId(raw.asset_id)
      if (raw.asset_id !== undefined && raw.asset_id !== null && assetId === undefined) {
        return null
      }
      if (assetId && objectKind !== "image") {
        return null
      }
      return {
        kind: "slide",
        slide: raw.slide,
        object_kind: objectKind as "text" | "table" | "chart" | "image",
        object_label: parseOptionalLabel(raw.object_label) ?? null,
        asset_id: assetId ?? null,
      }
    }
    return null
  }
  if (raw.kind === "docx") {
    const objectKind =
      typeof raw.object_kind === "string" ? raw.object_kind : "paragraph"
    if (
      typeof raw.block_index === "number" &&
      Number.isSafeInteger(raw.block_index) &&
      raw.block_index >= 1 &&
      VALID_DOCX_OBJECTS.has(objectKind)
    ) {
      const assetId = parseOptionalAssetId(raw.asset_id)
      if (raw.asset_id !== undefined && raw.asset_id !== null && assetId === undefined) {
        return null
      }
      if (assetId && objectKind !== "image") {
        return null
      }
      return {
        kind: "docx",
        block_index: raw.block_index,
        object_kind: objectKind as "paragraph" | "table" | "image" | "chart",
        object_label: parseOptionalLabel(raw.object_label) ?? null,
        asset_id: assetId ?? null,
      }
    }
    return null
  }
  return null
}

function parseCitationSnapshot(raw: unknown): CitationSnapshot | null {
  if (!isPlainRecord(raw)) return null
  const locator = parseLocator(raw.locator)
  if (!locator) return null
  if (
    typeof raw.citation_id !== "string" ||
    typeof raw.source_id !== "string" ||
    typeof raw.source_version !== "number" ||
    !Number.isSafeInteger(raw.source_version) ||
    raw.source_version < 1 ||
    typeof raw.index_version !== "number" ||
    !Number.isSafeInteger(raw.index_version) ||
    raw.index_version < 1 ||
    typeof raw.filename !== "string" ||
    typeof raw.excerpt !== "string"
  ) {
    return null
  }
  return {
    citation_id: raw.citation_id,
    source_id: raw.source_id,
    source_version: raw.source_version,
    index_version: raw.index_version,
    filename: raw.filename,
    locator,
    excerpt: raw.excerpt,
    origin: "course",
  }
}

function parseAnswerPart(raw: unknown): AnswerPart | null {
  if (!isPlainRecord(raw)) return null
  if (
    typeof raw.origin !== "string" ||
    !VALID_ORIGINS.has(raw.origin as AnswerOrigin) ||
    typeof raw.markdown !== "string" ||
    !Array.isArray(raw.citation_ids) ||
    !raw.citation_ids.every((id) => typeof id === "string")
  ) {
    return null
  }
  return {
    origin: raw.origin as AnswerOrigin,
    markdown: raw.markdown,
    citation_ids: raw.citation_ids as string[],
  }
}

export function isAnswerContentV2(raw: unknown): raw is AnswerContentV2 {
  if (!isPlainRecord(raw)) return false
  if (raw.schema_version !== 2) return false
  if (
    typeof raw.mode !== "string" ||
    !VALID_MODES.has(raw.mode as TurnMode) ||
    typeof raw.provider !== "string" ||
    !VALID_PROVIDERS.has(raw.provider as ProviderName)
  ) {
    return false
  }
  if (!Array.isArray(raw.parts) || raw.parts.length === 0) return false
  if (!Array.isArray(raw.citations)) return false
  return true
}

export function isAnswerContentV4Shape(raw: unknown): raw is AnswerContentV4 {
  if (!isPlainRecord(raw)) return false
  if (raw.schema_version !== 4) return false
  if (
    typeof raw.mode !== "string" ||
    !VALID_MODES.has(raw.mode as TurnMode) ||
    typeof raw.provider !== "string" ||
    !VALID_PROVIDERS.has(raw.provider as ProviderName)
  ) {
    return false
  }
  return typeof raw.raw_text === "string"
}

const LEGACY_TRUNCATION_NOTICE =
  "> ⚠️ **本轮回复因达到模型最大输出长度上限而被截断**，后半部分可能不完整。你可以点击下方「重试」、发送「请继续接着上面未完的部分」，或在模型参数中调高最大输出上限。"

function withoutLegacyTruncationNotice(text: string): string {
  const trimmed = text.trimEnd()
  return trimmed.endsWith(LEGACY_TRUNCATION_NOTICE)
    ? trimmed.slice(0, -LEGACY_TRUNCATION_NOTICE.length).trimEnd()
    : text
}

function normalizePersistedV4Parts(
  rawParts: unknown,
  rawText: string,
): V4MessagePart[] {
  if (!Array.isArray(rawParts) || rawParts.length === 0) {
    return parseV4StreamIncremental(rawText, false)
  }
  const normalized: V4MessagePart[] = []
  rawParts.forEach((item, idx) => {
    if (!isPlainRecord(item) || typeof item.kind !== "string") return
    const id = typeof item.id === "string" && item.id ? item.id : `v4-part-${idx}`
    if (item.kind === "markdown" && typeof item.content === "string") {
      normalized.push({
        id,
        kind: "markdown",
        content: item.content,
        streaming: false,
      })
    } else if (item.kind === "spec") {
      const specObj = isPlainRecord(item.spec) ? (item.spec as unknown as Spec) : null
      normalized.push({
        id,
        kind: "spec",
        raw: typeof item.raw === "string" ? item.raw : "",
        rawLines: [],
        spec: specObj,
        streaming: false,
        skippedLineCount: 0,
        patchesApplied: specObj ? 1 : 0,
      })
    } else if (item.kind === "widget") {
      const rawMeta = isPlainRecord(item.meta) ? item.meta : {}
      const rawLibs = Array.isArray(rawMeta.libs) ? rawMeta.libs : []
      const libs = rawLibs.filter(
        (lib): lib is V4SandboxLib => lib === "katex" || lib === "echarts" || lib === "three",
      )
      const meta: V4WidgetMeta = {
        libs,
        ...(typeof rawMeta.title === "string" ? { title: rawMeta.title } : {}),
        ...(typeof rawMeta.height === "number" ? { height: rawMeta.height } : {}),
        ...(typeof rawMeta.caption === "string" ? { caption: rawMeta.caption } : {}),
      }
      normalized.push({
        id,
        kind: "widget",
        raw: typeof item.raw === "string" ? item.raw : "",
        meta,
        style: typeof item.style === "string" ? item.style : "",
        html: typeof item.html === "string" ? item.html : "",
        script: typeof item.script === "string" ? item.script : "",
        stage: "ready",
        streaming: false,
      })
    }
  })
  return normalized.length > 0 ? normalized : parseV4StreamIncremental(rawText, false)
}

export type ParsedMessageContent =
  | { kind: "v1"; text: string }
  | { kind: "v2"; answer: AnswerContentV2 }
  | { kind: "v3"; answer: AnswerContentV3 }
  | { kind: "v4"; answer: AnswerContentV4; parts: V4MessagePart[] }

export const OFFLINE_PRIMARY_EVIDENCE_LIMIT = 3

const MARKDOWN_FILENAME_RE = /\.(?:md|markdown)$/i

export function isMarkdownSourceFilename(filename: string): boolean {
  return MARKDOWN_FILENAME_RE.test(filename.trim())
}

/**
 * Decide whether an unwrapped offline literal excerpt came exclusively from Markdown
 * source(s) based on its exact matching citation filenames.
 */
export function shouldRenderOfflineExcerptAsMarkdown(
  citations: readonly CitationSnapshot[],
): boolean {
  return (
    citations.length > 0 &&
    citations.every((snap) => isMarkdownSourceFilename(snap.filename))
  )
}

export interface IndexedAnswerPart {
  part: AnswerPart
  index: number
}

export interface PartitionedAnswerParts {
  primary: IndexedAnswerPart[]
  collapsedCourse: IndexedAnswerPart[]
  trailing: IndexedAnswerPart[]
}

/**
 * For offline answers, keep at most `maxOpen` (default 3) standalone course evidence
 * parts expanded on first paint and group any additional course parts behind `更多出处`,
 * preserving non-course parts (such as `demo` notes) in their natural trailing position.
 */
export function partitionOfflineAnswerParts(
  parts: readonly AnswerPart[],
  provider: ProviderName,
  maxOpen = OFFLINE_PRIMARY_EVIDENCE_LIMIT,
): PartitionedAnswerParts {
  const indexed = parts.map((part, index) => ({ part, index }))
  if (provider !== "offline" || maxOpen < 1) {
    return { primary: indexed, collapsedCourse: [], trailing: [] }
  }

  const courseCount = indexed.filter((entry) => entry.part.origin === "course").length
  if (courseCount <= maxOpen) {
    return { primary: indexed, collapsedCourse: [], trailing: [] }
  }

  const primary: IndexedAnswerPart[] = []
  const collapsedCourse: IndexedAnswerPart[] = []
  const trailing: IndexedAnswerPart[] = []
  let seenCourse = 0

  for (const entry of indexed) {
    if (entry.part.origin === "course") {
      seenCourse += 1
      if (seenCourse <= maxOpen) {
        primary.push(entry)
      } else {
        collapsedCourse.push(entry)
      }
    } else if (collapsedCourse.length > 0) {
      trailing.push(entry)
    } else {
      primary.push(entry)
    }
  }

  return { primary, collapsedCourse, trailing }
}

const OFFLINE_LITERAL_OPEN_RE = /^(`{3,})text\n/

/**
 * Unwrap a single literal ``text`` fenced excerpt produced by the offline provider
 * so trusted offline course excerpts render in the workspace body font while keeping
 * literal characters and line breaks intact. Returns ``null`` for anything else.
 */
export function extractOfflineLiteralExcerpt(markdown: string): string | null {
  const normalized = markdown.replace(/\r\n/g, "\n").replace(/\r/g, "\n")
  const openMatch = OFFLINE_LITERAL_OPEN_RE.exec(normalized)
  if (!openMatch) return null
  const fence = openMatch[1]
  const suffix = `\n${fence}`
  if (!normalized.endsWith(suffix)) return null
  const body = normalized.slice(
    openMatch[0].length,
    normalized.length - suffix.length,
  )
  if (body.length === 0) return null
  const fenceRunPattern = new RegExp("`{" + String(fence.length) + ",}")
  if (fenceRunPattern.test(body)) return null
  return body
}

export function parseHistoryMessageContent(raw: unknown): ParsedMessageContent {
  if (isAnswerContentV4Shape(raw)) {
    const rawRec = raw as unknown as Record<string, unknown>
    const citations = Array.isArray(raw.citations)
      ? (raw.citations as unknown[])
          .map(parseCitationSnapshot)
          .filter((item): item is CitationSnapshot => item !== null)
      : []
    const storedText = raw.raw_text
    const rawText = rawRec.truncated === true ? withoutLegacyTruncationNotice(storedText) : storedText
    const parts = normalizePersistedV4Parts(rawRec.parts, rawText)
    const lastPart = parts[parts.length - 1]
    if (rawText !== storedText && lastPart?.kind === "markdown") {
      const content = withoutLegacyTruncationNotice(lastPart.content)
      if (content) parts[parts.length - 1] = { ...lastPart, content }
      else parts.pop()
    }
    return {
      kind: "v4",
      parts,
      answer: {
        schema_version: 4,
        mode: raw.mode,
        provider: raw.provider,
        raw_text: rawText,
        ...(rawRec.web_citations ? { web_citations: parseWebCitations(rawRec.web_citations) } : {}),
        citations,
        ...(typeof rawRec.model === "string" ? { model: rawRec.model } : {}),
        ...(typeof rawRec.reasoning_effort === "string"
          ? { reasoning_effort: rawRec.reasoning_effort }
          : {}),
        ...(isPlainRecord(rawRec.usage)
          ? { usage: rawRec.usage as unknown as AnswerContentV4["usage"] }
          : {}),
        ...(rawRec.retrieval_mode === "direct_read" ||
        rawRec.retrieval_mode === "hybrid" ||
        rawRec.retrieval_mode === "pageindex" ||
        rawRec.retrieval_mode === "lexical"
          ? { retrieval_mode: rawRec.retrieval_mode }
          : {}),
        ...(isPlainRecord(rawRec.retrieval_trace)
          ? { retrieval_trace: rawRec.retrieval_trace as unknown as V4RetrievalTrace }
          : {}),
        ...(isPlainRecord(rawRec.timing)
          ? { timing: rawRec.timing as unknown as V4TimingBreakdown }
          : {}),
        ...(typeof rawRec.turn_intent === "string"
          ? { turn_intent: rawRec.turn_intent as V4TurnIntent }
          : {}),
        ...(isPlainRecord(rawRec.pedagogy_meta)
          ? { pedagogy_meta: rawRec.pedagogy_meta }
          : {}),
        ...(typeof rawRec.suggested_followup === "string" &&
        rawRec.suggested_followup.trim().length > 0
          ? { suggested_followup: rawRec.suggested_followup.trim() }
          : {}),
        ...(typeof rawRec.failover_notice === "string" &&
        rawRec.failover_notice.trim().length > 0
          ? { failover_notice: rawRec.failover_notice.trim() }
          : {}),
        ...(typeof rawRec.vision_relay_notice === "string" &&
        rawRec.vision_relay_notice.trim().length > 0
          ? { vision_relay_notice: rawRec.vision_relay_notice.trim() }
          : {}),
        ...(rawRec.truncated === true ? { truncated: true } : {}),
        ...(typeof rawRec.finish_reason === "string" &&
        rawRec.finish_reason.trim().length > 0
          ? { finish_reason: rawRec.finish_reason.trim() }
          : {}),
      },
    }
  }
  if (isAnswerContentV3Shape(raw)) {
    const citations = (raw.citations as unknown[])
      .map(parseCitationSnapshot)
      .filter((item): item is CitationSnapshot => item !== null)
    const answerV3 = parseAnswerContentV3(raw, citations)
    if (answerV3 && answerV3.blocks.length > 0) {
      answerV3.web_citations = parseWebCitations((raw as Record<string, unknown>).web_citations)
      return { kind: "v3", answer: answerV3 }
    }
  }
  if (isAnswerContentV2(raw)) {
    const parts = raw.parts
      .map(parseAnswerPart)
      .filter((item): item is AnswerPart => item !== null)
    const citations = raw.citations
      .map(parseCitationSnapshot)
      .filter((item): item is CitationSnapshot => item !== null)
    if (parts.length > 0) {
      const learningBlocks = parseLearningBlocks(raw.learning_blocks)
      const rawRec = raw as unknown as Record<string, unknown>
      return {
        kind: "v2",
        answer: {
          schema_version: 2,
          mode: raw.mode,
          provider: raw.provider,
          parts,
          citations,
          ...(rawRec.web_citations ? { web_citations: parseWebCitations(rawRec.web_citations) } : {}),
          ...(learningBlocks ? { learning_blocks: learningBlocks } : {}),
          ...(typeof rawRec.model === "string" ? { model: rawRec.model } : {}),
          ...(typeof rawRec.reasoning_effort === "string"
            ? { reasoning_effort: rawRec.reasoning_effort }
            : {}),
          ...(rawRec.retrieval_mode === "direct_read" ||
          rawRec.retrieval_mode === "hybrid" ||
          rawRec.retrieval_mode === "pageindex" ||
          rawRec.retrieval_mode === "lexical"
            ? { retrieval_mode: rawRec.retrieval_mode }
            : {}),
          ...(typeof rawRec.suggested_followup === "string" &&
          rawRec.suggested_followup.trim().length > 0
            ? { suggested_followup: rawRec.suggested_followup.trim() }
            : {}),
        },
      }
    }
  }
  if (isPlainRecord(raw) && typeof raw.text === "string") {
    return { kind: "v1", text: raw.text }
  }
  return { kind: "v1", text: "" }
}

function isHistoryMessageShape(raw: unknown): raw is HistoryMessage {
  if (!isPlainRecord(raw)) return false
  return (
    typeof raw.id === "string" &&
    typeof raw.conversation_id === "string" &&
    typeof raw.position === "number" &&
    Number.isFinite(raw.position) &&
    (raw.role === "user" || raw.role === "assistant") &&
    isPlainRecord(raw.content_json) &&
    typeof raw.created_at === "string" &&
    typeof raw.status === "string"
  )
}

function parseSseFieldValue(line: string, prefix: string): string {
  const afterColon = line.slice(prefix.length)
  return afterColon.startsWith(" ") ? afterColon.slice(1) : afterColon
}

function parseValidatedTurnEvent(
  eventName: string,
  dataStr: string,
  expectedRunId: string,
): { event: TurnStreamEvent | null; stale: boolean } {
  let payload: unknown
  try {
    payload = JSON.parse(dataStr)
  } catch {
    throw new TurnTransportError(
      "invalid_transport",
      "服务端返回了无法解析的事件数据。",
      true,
    )
  }

  if (!isPlainRecord(payload) || typeof payload.run_id !== "string" || !payload.run_id) {
    throw new TurnTransportError(
      "invalid_transport",
      "服务端事件缺少有效的运行标识。",
      true,
    )
  }

  if (payload.run_id !== expectedRunId) {
    return { event: null, stale: true }
  }

  if (eventName === "status") {
    if (
      typeof payload.stage !== "string" ||
      !VALID_STAGES.has(payload.stage as TurnStatusStage)
    ) {
      throw new TurnTransportError(
        "invalid_transport",
        "服务端状态事件格式无效。",
        true,
      )
    }
    return {
      stale: false,
      event: {
        event: "status",
        data: {
          run_id: payload.run_id,
          stage: payload.stage as TurnStatusStage,
        },
      },
    }
  }

  if (eventName === "delta") {
    if (typeof payload.text !== "string") {
      throw new TurnTransportError(
        "invalid_transport",
        "服务端增量文本事件格式无效。",
        true,
      )
    }
    return {
      stale: false,
      event: {
        event: "delta",
        data: {
          run_id: payload.run_id,
          text: payload.text,
        },
      },
    }
  }

  if (eventName === "thinking") {
    if (typeof payload.text !== "string") {
      return { event: null, stale: false }
    }
    return {
      stale: false,
      event: {
        event: "thinking",
        data: {
          run_id: payload.run_id,
          text: payload.text,
        },
      },
    }
  }

  if (eventName === "completed") {
    if (
      !Array.isArray(payload.messages) ||
      payload.messages.length !== 2 ||
      !isHistoryMessageShape(payload.messages[0]) ||
      !isHistoryMessageShape(payload.messages[1])
    ) {
      throw new TurnTransportError(
        "invalid_transport",
        "服务端完成事件的消息格式无效。",
        true,
      )
    }
    return {
      stale: false,
      event: {
        event: "completed",
        data: {
          run_id: payload.run_id,
          messages: [payload.messages[0], payload.messages[1]],
        },
      },
    }
  }

  if (eventName === "error") {
    if (
      typeof payload.code !== "string" ||
      typeof payload.message !== "string" ||
      typeof payload.retryable !== "boolean"
    ) {
      throw new TurnTransportError(
        "invalid_transport",
        "服务端错误事件格式无效。",
        true,
      )
    }
    return {
      stale: false,
      event: {
        event: "error",
        data: {
          run_id: payload.run_id,
          code: payload.code,
          message: payload.message,
          retryable: payload.retryable,
        },
      },
    }
  }

  if (eventName === "cancelled") {
    return {
      stale: false,
      event: {
        event: "cancelled",
        data: {
          run_id: payload.run_id,
        },
      },
    }
  }

  return { event: null, stale: false }
}

export async function consumeTurnSseStream(
  response: Response,
  options: {
    expectedRunId: string
    onEvent: (event: TurnStreamEvent) => void
    signal?: AbortSignal
  },
): Promise<"terminal" | "incomplete"> {
  const contentType = response.headers.get("content-type")
  if (
    contentType &&
    !contentType.toLowerCase().includes("text/event-stream")
  ) {
    throw new TurnTransportError(
      "invalid_transport",
      "服务端未返回有效的事件流响应。",
      true,
      response.status,
    )
  }

  let lineBuffer = ""
  let pendingCarriageReturn = false
  let currentEvent = "message"
  let dataLines: string[] = []
  let terminalSeen = false

  const dispatchFrame = (): boolean => {
    if (dataLines.length === 0) {
      currentEvent = "message"
      return false
    }
    const rawData = dataLines.join("\n")
    const eventName = currentEvent
    currentEvent = "message"
    dataLines = []

    const parsed = parseValidatedTurnEvent(
      eventName,
      rawData,
      options.expectedRunId,
    )
    if (parsed.stale || !parsed.event) {
      return false
    }
    options.onEvent(parsed.event)
    if (
      parsed.event.event === "completed" ||
      parsed.event.event === "error" ||
      parsed.event.event === "cancelled"
    ) {
      terminalSeen = true
      return true
    }
    return false
  }

  const processLine = (line: string): boolean => {
    if (line === "") {
      return dispatchFrame()
    }
    if (line.startsWith(":")) {
      return false
    }
    if (line.startsWith("event:")) {
      currentEvent = parseSseFieldValue(line, "event:").trim() || "message"
    } else if (line.startsWith("data:")) {
      dataLines.push(parseSseFieldValue(line, "data:"))
    }
    return false
  }

  const pushChunkText = (chunkText: string, flush = false): boolean => {
    let text = chunkText
    if (pendingCarriageReturn) {
      pendingCarriageReturn = false
      text = text.startsWith("\n") ? `\n${text.slice(1)}` : `\n${text}`
    }
    if (!flush && text.endsWith("\r")) {
      pendingCarriageReturn = true
      text = text.slice(0, -1)
    }
    const normalized = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n")
    lineBuffer += normalized

    let newlineIdx = lineBuffer.indexOf("\n")
    while (newlineIdx !== -1) {
      const line = lineBuffer.slice(0, newlineIdx)
      lineBuffer = lineBuffer.slice(newlineIdx + 1)
      if (processLine(line)) {
        return true
      }
      newlineIdx = lineBuffer.indexOf("\n")
    }

    if (flush) {
      if (pendingCarriageReturn) {
        pendingCarriageReturn = false
        if (processLine(lineBuffer)) return true
        lineBuffer = ""
      } else if (lineBuffer.length > 0) {
        if (processLine(lineBuffer)) return true
        lineBuffer = ""
      }
      if (dispatchFrame()) {
        return true
      }
    }
    return false
  }

  if (response.body && typeof response.body.getReader === "function") {
    const reader = response.body.getReader()
    const decoder = new TextDecoder("utf-8")
    try {
      while (!terminalSeen) {
        if (options.signal?.aborted) {
          throw new DOMException("Aborted", "AbortError")
        }
        const { value, done } = await reader.read()
        if (done) {
          const tail = decoder.decode()
          pushChunkText(tail, true)
          break
        }
        if (value && value.byteLength > 0) {
          const decoded = decoder.decode(value, { stream: true })
          if (pushChunkText(decoded, false)) {
            await reader.cancel().catch(() => {})
            break
          }
        }
      }
    } finally {
      reader.releaseLock()
    }
  } else {
    const text = await response.text()
    pushChunkText(text, true)
  }

  return terminalSeen ? "terminal" : "incomplete"
}

export async function runTurnWithReconnect(params: {
  notebookId: string
  conversationId: string
  input: TurnInput | RegenerateTurnInput
  turnIntent?: TurnIntent
  signal: AbortSignal
  parseHttpError: (response: Response) => Promise<Error & { status: number; code: string }>
  onEvent: (event: TurnStreamEvent) => void
  onReconnecting?: () => void
  turnsPath: string
}): Promise<{ outcome: "terminal" | "still_running" }> {
  const sendOnce = async () => {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      "Idempotency-Key": params.input.run_id,
      "X-ExamNotebook-Action": "workspace",
    }
    if (params.turnIntent && params.turnIntent !== "auto") {
      headers["X-ExamNotebook-Turn-Intent"] = params.turnIntent
    }
    const response = await fetch(params.turnsPath, {
      method: "POST",
      headers,
      body: JSON.stringify(params.input),
      signal: params.signal,
      credentials: "same-origin",
    })
    if (!response.ok) {
      throw await params.parseHttpError(response)
    }
    return consumeTurnSseStream(response, {
      expectedRunId: params.input.run_id,
      onEvent: params.onEvent,
      signal: params.signal,
    })
  }

  let firstAttemptError: unknown = null
  try {
    const result = await sendOnce()
    if (result === "terminal") {
      return { outcome: "terminal" }
    }
  } catch (error: unknown) {
    if (isAbortLike(error, params.signal)) {
      throw error
    }
    if (error instanceof TurnTransportError && error.code === "invalid_transport") {
      throw error
    }
    const errWithCode = error as { status?: number; code?: string }
    if (typeof errWithCode.status === "number" && errWithCode.status >= 400 && errWithCode.status < 500) {
      throw error
    }
    if (typeof errWithCode.status === "number" && errWithCode.status >= 500) {
      throw error
    }
    firstAttemptError = error
  }

  if (params.signal.aborted) {
    throw new DOMException("Aborted", "AbortError")
  }

  if (remote) {
    throw new TurnTransportError("transport_incomplete","连接中断，请核对历史。重试将使用原提问编号。",true)
  }
  // Transport outcome is ambiguous (premature EOF or network drop): reconnect ONCE with exact same run_id and payload.
  params.onReconnecting?.()

  try {
    const retryResult = await sendOnce()
    if (retryResult === "terminal") {
      return { outcome: "terminal" }
    }
    throw new TurnTransportError(
      "transport_incomplete",
      "连接中断且未能收到结束状态，请刷新历史或重试。",
      true,
    )
  } catch (retryError: unknown) {
    if (isAbortLike(retryError, params.signal)) {
      throw retryError
    }
    const errWithCode = retryError as { status?: number; code?: string }
    if (errWithCode.code === "turn_busy") {
      return { outcome: "still_running" }
    }
    if (typeof errWithCode.status === "number") {
      throw retryError
    }
    if (retryError instanceof TurnTransportError) {
      throw retryError
    }
    if (firstAttemptError instanceof TurnTransportError) {
      throw firstAttemptError
    }
    throw new TurnTransportError(
      "transport_failed",
      "网络连接中断，未能确认回答是否完成，请刷新历史或重试。",
      true,
    )
  }
}
