import type {
  IndexStatus,
  SourceIndexDisplayStatus,
  SourceItem,
  SourceKind,
  SourceLocator,
} from "./types"

export const DEFAULT_ROW_PAGE_SIZE = 100
export const DEFAULT_COL_PAGE_SIZE = 20
export const MAX_ROW_PAGE_SIZE = 200
export const MAX_COL_PAGE_SIZE = 50

export const ZOOM_LEVELS = [0.5, 0.75, 1, 1.25, 1.5, 2, 2.5] as const

export const ACCEPTED_SOURCE_EXTENSIONS =
  ".pdf,.md,.markdown,.txt,.html,.htm,.png,.jpg,.jpeg,.webp,.bmp,.gif,.jp2,.doc,.docx,.odt,.rtf,.epub,.ppt,.pptx,.pps,.ppsx,.odp,.xls,.xlsx,.ods,.csv,.tsv"

export const INDEXABLE_SOURCE_KINDS: ReadonlySet<SourceKind> = new Set([
  "pdf",
  "markdown",
  "text",
  "image",
  "spreadsheet",
])

const DOCX_MIME =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
const PPTX_MIME =
  "application/vnd.openxmlformats-officedocument.presentationml.presentation"
const INDEXABLE_DOCUMENT_EXTENSIONS = new Set([".docx", ".doc", ".odt", ".rtf", ".epub"])
const INDEXABLE_PRESENTATION_EXTENSIONS = new Set([".pptx", ".ppt", ".pps", ".ppsx", ".odp"])
const INDEXABLE_DOCUMENT_MIMES = new Set([
  DOCX_MIME,
  "application/msword",
  "application/vnd.oasis.opendocument.text",
  "application/rtf",
  "application/epub+zip",
])
const INDEXABLE_PRESENTATION_MIMES = new Set([
  PPTX_MIME,
  "application/vnd.ms-powerpoint",
  "application/vnd.openxmlformats-officedocument.presentationml.slideshow",
  "application/vnd.oasis.opendocument.presentation",
])
const ASSET_ID_RE = /^[a-z0-9_-]{4,64}$/

const KIND_LABELS: Record<SourceKind, string> = {
  pdf: "PDF",
  markdown: "Markdown",
  text: "文本",
  image: "图片",
  document: "文档",
  presentation: "演示",
  spreadsheet: "表格",
}

const INDEX_STATUS_LABELS: Record<SourceIndexDisplayStatus, string> = {
  not_indexed: "未索引",
  indexing: "索引中",
  ready: "可检索",
  no_text: "无文本",
  unsupported: "不支持",
  failed: "失败",
}

export function isIndexableSourceKind(kind: SourceKind): boolean {
  return INDEXABLE_SOURCE_KINDS.has(kind)
}

export function isIndexableSource(
  source: Pick<SourceItem, "kind" | "filename"> & { mime?: string },
): boolean {
  if (INDEXABLE_SOURCE_KINDS.has(source.kind)) {
    return true
  }
  const lowerName = (source.filename ?? "").toLowerCase()
  const dotIdx = lowerName.lastIndexOf(".")
  const ext = dotIdx >= 0 ? lowerName.slice(dotIdx) : ""
  if (source.kind === "document") {
    if (ext) return INDEXABLE_DOCUMENT_EXTENSIONS.has(ext)
    return Boolean(source.mime && INDEXABLE_DOCUMENT_MIMES.has(source.mime))
  }
  if (source.kind === "presentation") {
    if (ext) return INDEXABLE_PRESENTATION_EXTENSIONS.has(ext)
    return Boolean(source.mime && INDEXABLE_PRESENTATION_MIMES.has(source.mime))
  }
  return false
}

export function isUnsupportedLegacyOfficeSource(
  source: Pick<SourceItem, "kind" | "filename"> & { mime?: string },
): boolean {
  return (
    (source.kind === "document" || source.kind === "presentation") &&
    !isIndexableSource(source)
  )
}

export function normalizeIndexStatus(
  status: string | undefined,
  kind: SourceKind,
  filename?: string,
): IndexStatus {
  const indexable =
    filename !== undefined
      ? isIndexableSource({ kind, filename })
      : isIndexableSourceKind(kind)
  if (!indexable) {
    return "unsupported"
  }
  switch (status) {
    case "ready":
    case "indexed":
      return "ready"
    case "indexing":
    case "queued":
      return "indexing"
    case "no_text":
      return "no_text"
    case "unsupported":
      return "unsupported"
    case "failed":
      return "failed"
    case "not_indexed":
    default:
      return "not_indexed"
  }
}

export function getKindLabel(kind: SourceKind): string {
  return KIND_LABELS[kind] ?? kind
}

export function getIndexStatusLabel(status: string): string {
  if (status === "indexed") return INDEX_STATUS_LABELS.ready
  return (
    INDEX_STATUS_LABELS[status as SourceIndexDisplayStatus] ??
    INDEX_STATUS_LABELS.not_indexed
  )
}

export function getIndexStatusDescription(
  status: SourceIndexDisplayStatus,
): string {
  switch (status) {
    case "ready":
      return "已建立索引，可在会话中检索引用（与页面内预览独立）"
    case "indexing":
      return "正在提取并建立索引（与页面内预览独立）"
    case "no_text":
      return "未检测到可提取文字或可识别图像文字"
    case "failed":
      return "索引失败，可重试（不影响原件预览或下载）"
    case "unsupported":
      return "当前格式仅支持预览或下载，暂不支持索引"
    case "not_indexed":
    default:
      return "尚未建立索引，点击可建立索引"
  }
}

export function getIndexActionLabel(status: SourceIndexDisplayStatus): string {
  switch (status) {
    case "indexing":
      return "索引中"
    case "ready":
    case "no_text":
      return "重索引"
    case "failed":
      return "重试"
    case "not_indexed":
    default:
      return "索引"
  }
}

export function splitPhysicalLines(raw: string): string[] {
  const normalized = stripUtf8Bom(raw)
  if (normalized.length === 0) return []
  const parts = normalized.split(/\r\n|\r|\n/)
  if (
    parts.length > 0 &&
    parts[parts.length - 1] === "" &&
    (normalized.endsWith("\n") || normalized.endsWith("\r"))
  ) {
    parts.pop()
  }
  return parts
}

export function formatLocatorLabel(locator: SourceLocator): string {
  if (locator.kind === "parsed") {
    const parser = locator.parser_id === "builtin" ? "内置" : "MinerU "
    return locator.page ? `${parser}解析第 ${locator.page} 页` : `${parser}解析摘录`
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
  const docxSuffix =
    locator.object_kind === "image"
      ? `文档第 ${locator.block_index} 处 · 图片`
      : locator.object_kind === "table"
        ? `文档第 ${locator.block_index} 处 · 表格`
        : locator.object_kind === "chart"
          ? `文档第 ${locator.block_index} 处 · 图表`
          : `文档第 ${locator.block_index} 段`
  return docxSuffix
}

export function validatePdfCitationTarget(params: {
  sourceVersion: number
  targetVersion: number
  locator: SourceLocator
  numPages: number
  sourceKind?: SourceKind
}): { ok: true; page: number } | { ok: false; reason: string } {
  if (params.sourceVersion !== params.targetVersion) {
    return {
      ok: false,
      reason: `当前资料版本（v${params.sourceVersion}）与引用版本（v${params.targetVersion}）不一致。`,
    }
  }
  const expectedKind = params.sourceKind === "presentation" ? "slide" : "pdf"
  if (params.locator.kind !== expectedKind) {
    return {
      ok: false,
      reason:
        expectedKind === "slide"
          ? "引用定位类型与演示文稿不匹配。"
          : "引用定位类型与 PDF 文档不匹配。",
    }
  }
  const page =
    params.locator.kind === "slide" ? params.locator.slide : params.locator.page
  if (!Number.isSafeInteger(page) || page < 1 || page > params.numPages) {
    return {
      ok: false,
      reason:
        expectedKind === "slide"
          ? `引用幻灯片页码（第 ${page} 页）超出当前演示页数（共 ${params.numPages} 页）。`
          : `引用页码（第 ${page} 页）超出当前文档页数（共 ${params.numPages} 页）。`,
    }
  }
  return { ok: true, page }
}

export function validateDocxCitationTarget(params: {
  sourceVersion: number
  targetVersion: number
  locator: SourceLocator
}):
  | {
      ok: true
      blockIndex: number
      objectKind: "paragraph" | "table" | "image" | "chart"
      objectLabel: string | null
      assetId: string | null
    }
  | { ok: false; reason: string } {
  if (params.sourceVersion !== params.targetVersion) {
    return {
      ok: false,
      reason: `当前资料版本（v${params.sourceVersion}）与引用版本（v${params.targetVersion}）不一致。`,
    }
  }
  if (params.locator.kind !== "docx") {
    return { ok: false, reason: "引用定位类型与 Word 文档不匹配。" }
  }
  if (!Number.isSafeInteger(params.locator.block_index) || params.locator.block_index < 1) {
    return { ok: false, reason: "Word 文档引用位置无效。" }
  }
  return {
    ok: true,
    blockIndex: params.locator.block_index,
    objectKind: params.locator.object_kind,
    objectLabel: params.locator.object_label ?? null,
    assetId: params.locator.asset_id ?? null,
  }
}

export function validateAssetCitationTarget(params: {
  sourceKind: SourceKind
  sourceVersion: number
  targetVersion: number
  locator: SourceLocator
}):
  | {
      ok: true
      assetId: string
      label: string | null
      slideNumber: number | null
      blockIndex: number | null
    }
  | { ok: false; reason: string } {
  if (params.sourceVersion !== params.targetVersion) {
    return {
      ok: false,
      reason: `当前资料版本（v${params.sourceVersion}）与引用版本（v${params.targetVersion}）不一致。`,
    }
  }
  if (params.sourceKind === "presentation" && params.locator.kind === "slide") {
    if (
      params.locator.object_kind !== "image" ||
      !params.locator.asset_id ||
      !ASSET_ID_RE.test(params.locator.asset_id)
    ) {
      return { ok: false, reason: "该幻灯片引用不包含有效的内嵌图像标识。" }
    }
    return {
      ok: true,
      assetId: params.locator.asset_id,
      label: params.locator.object_label ?? null,
      slideNumber: params.locator.slide,
      blockIndex: null,
    }
  }
  if (params.sourceKind === "document" && params.locator.kind === "docx") {
    if (
      params.locator.object_kind !== "image" ||
      !params.locator.asset_id ||
      !ASSET_ID_RE.test(params.locator.asset_id)
    ) {
      return { ok: false, reason: "该 Word 引用不包含有效的内嵌图像标识。" }
    }
    return {
      ok: true,
      assetId: params.locator.asset_id,
      label: params.locator.object_label ?? null,
      slideNumber: null,
      blockIndex: params.locator.block_index,
    }
  }
  return { ok: false, reason: "引用图像定位与当前资料类型不匹配。" }
}

export function validateTextCitationTarget(params: {
  sourceVersion: number
  targetVersion: number
  locator: SourceLocator
  totalLines: number
}):
  | { ok: true; lineStart: number; lineEnd: number }
  | { ok: false; reason: string } {
  if (params.sourceVersion !== params.targetVersion) {
    return {
      ok: false,
      reason: `当前资料版本（v${params.sourceVersion}）与引用版本（v${params.targetVersion}）不一致。`,
    }
  }
  if (params.locator.kind !== "text") {
    return { ok: false, reason: "引用定位类型与文本文档不匹配。" }
  }
  const { line_start: start, line_end: end } = params.locator
  if (
    !Number.isSafeInteger(start) ||
    !Number.isSafeInteger(end) ||
    start < 1 ||
    end < start ||
    end > params.totalLines
  ) {
    return {
      ok: false,
      reason: `引用行号（${formatLocatorLabel(params.locator)}）超出当前文件行数（共 ${params.totalLines} 行）。`,
    }
  }
  return { ok: true, lineStart: start, lineEnd: end }
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B"
  if (bytes < 1024) return `${bytes} B`
  const kb = bytes / 1024
  if (kb < 1024) return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`
  const mb = kb / 1024
  if (mb < 1024) return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`
  const gb = mb / 1024
  return `${gb.toFixed(2)} GB`
}

export function formatTimestamp(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
}

export function stripUtf8Bom(text: string): string {
  return text.charCodeAt(0) === 0xfeff ? text.slice(1) : text
}

export function columnIndexToName(zeroBasedIndex: number): string {
  if (!Number.isFinite(zeroBasedIndex) || zeroBasedIndex < 0) return "A"
  let n = Math.floor(zeroBasedIndex)
  let name = ""
  while (n >= 0) {
    name = String.fromCharCode((n % 26) + 65) + name
    n = Math.floor(n / 26) - 1
  }
  return name
}

export function sortSources(items: readonly SourceItem[]): SourceItem[] {
  return [...items].sort((a, b) => {
    if (a.created_at !== b.created_at) {
      return a.created_at < b.created_at ? 1 : -1
    }
    if (a.id !== b.id) {
      return a.id < b.id ? 1 : -1
    }
    return 0
  })
}
