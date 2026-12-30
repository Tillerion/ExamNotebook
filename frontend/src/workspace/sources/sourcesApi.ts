import { isTransportFailure, networkMessage } from "../networkError"
import { account, apiFetch as fetch } from "../../cloud/client"
import {
  DEFAULT_COL_PAGE_SIZE,
  DEFAULT_ROW_PAGE_SIZE,
  MAX_COL_PAGE_SIZE,
  MAX_ROW_PAGE_SIZE,
  stripUtf8Bom,
} from "./formatters"
import type {
  CellsResponse,
  SheetsResponse,
  SourceFolder,
  SourceItem,
  SourcePropertiesResponse,
} from "./types"

export class WorkspaceRequestError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = "WorkspaceRequestError"
    this.status = status
    this.code = code
  }
}

export function defaultStatusMessage(status: number): string {
  switch (status) {
    case 403:
      return "请求来源校验未通过，请刷新页面后重试。"
    case 404:
      return "未找到对应课程或资料。"
    case 409:
      return "当前课程中已存在相同内容的资料。"
    case 413:
      return "文件体积超出允许上限。"
    case 415:
      return "不支持该文件类型或文件结构校验未通过。"
    case 422:
      return "输入参数或文件内容无效。"
    case 503:
      return "本地文档预览服务暂不可用，仍可下载原件查看。"
    default:
      return `请求失败（HTTP ${status}）。`
  }
}

async function parseErrorResponse(
  response: Response,
  fallback?: string,
): Promise<WorkspaceRequestError> {
  let code = `http_${response.status}`
  let message = fallback ?? defaultStatusMessage(response.status)
  try {
    const data = (await response.json()) as {
      detail?:
        | { code?: unknown; message?: unknown }
        | string
        | Array<{ msg?: unknown }>
    }
    const detail = data?.detail
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      if (typeof detail.code === "string" && detail.code) {
        code = detail.code
      }
      if (typeof detail.message === "string" && detail.message) {
        message = detail.message
      }
    } else if (typeof detail === "string" && detail) {
      message = detail
    } else if (Array.isArray(detail) && detail.length > 0) {
      const firstMsg = detail[0]?.msg
      if (typeof firstMsg === "string" && firstMsg) {
        message = firstMsg
      }
    }
  } catch {
    // Response may not be JSON; keep status fallback.
  }
  return new WorkspaceRequestError(response.status, code, message)
}

export function sourceFoldersUrl(notebookId: string): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/source-folders`
}

export function sourceFolderUrl(notebookId: string, folderId: string): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/source-folders/${encodeURIComponent(folderId)}`
}

export function sourcesMoveUrl(notebookId: string): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/move`
}

export function sourcesUrl(
  notebookId: string,
  folderId?: string | null,
  options?: { folderKind?: "supplementary"; dedupeReuse?: boolean },
): string {
  const base = `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources`
  const params = new URLSearchParams()
  if (folderId) {
    params.set("folder_id", folderId)
  } else if (options?.folderKind) {
    params.set("folder_kind", options.folderKind)
  }
  if (options?.dedupeReuse) {
    params.set("dedupe_reuse", "1")
  }
  const query = params.toString()
  return query ? `${base}?${query}` : base
}

export function sourceUrl(notebookId: string, sourceId: string): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}`
}

export interface SourceIndexOptions {
  parserId?: string
  imageMethod?: "auto" | "vision_llm" | "windows_ocr"
}

export function sourceIndexUrl(
  notebookId: string,
  sourceId: string,
  options?: SourceIndexOptions,
): string {
  const base = `${sourceUrl(notebookId, sourceId)}/index`
  const query = new URLSearchParams()
  if (options?.parserId) query.set("parser_id", options.parserId)
  if (options?.imageMethod) query.set("image_method", options.imageMethod)
  const serialized = query.toString()
  return serialized ? `${base}?${serialized}` : base
}

export interface EpubChapterPayload {
  index: number
  chapter_id: string
  title: string
  markdown: string
  char_count: number
}

export interface EpubBookResponse {
  source_id: string
  source_version: number
  filename: string
  title: string
  author: string | null
  chapter_count: number
  chapters: EpubChapterPayload[]
}

export function sourceEpubChaptersUrl(
  notebookId: string,
  sourceId: string,
): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/epub-chapters`
}

export async function fetchSourceEpubChapters(
  notebookId: string,
  sourceId: string,
  signal?: AbortSignal,
): Promise<EpubBookResponse> {
  const response = await fetch(sourceEpubChaptersUrl(notebookId, sourceId), {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response, "读取 EPUB 章节内容失败。")
  }
  return (await response.json()) as EpubBookResponse
}

export function sourcePropertiesUrl(notebookId: string, sourceId: string): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/properties`
}

export function sourceFileUrl(
  notebookId: string,
  sourceId: string,
  download = false,
): string {
  const base = `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/file`
  return download ? `${base}?download=1` : base
}

export function sourcePreviewPdfUrl(
  notebookId: string,
  sourceId: string,
): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/preview.pdf`
}

export function sourcePreviewStreamUrl(
  notebookId: string,
  sourceId: string,
  options?: { refresh?: boolean; nonce?: number },
): string {
  const base = `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/preview`
  const params = new URLSearchParams()
  if (options?.refresh) params.set("refresh", "1")
  if (options?.nonce) params.set("t", String(options.nonce))
  const qs = params.toString()
  return qs ? `${base}?${qs}` : base
}

export async function openSourceLocally(
  notebookId: string,
  sourceId: string,
): Promise<{ opened: boolean; filename: string }> {
  const response = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/open-local`,
    {
      method: "POST",
      headers: { "X-ExamNotebook-Action": "workspace" },
      credentials: "same-origin",
    },
  )
  if (!response.ok) {
    throw await parseErrorResponse(response, "无法用本机默认程序打开该资料。")
  }
  return (await response.json()) as { opened: boolean; filename: string }
}

export async function syncSourceLocalEdits(
  notebookId: string,
  sourceId: string,
): Promise<{
  source_id: string
  changed: boolean
  version: number
  size: number
  sha256: string
}> {
  const response = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/sync-local`,
    {
      method: "POST",
      headers: { "X-ExamNotebook-Action": "workspace" },
      credentials: "same-origin",
    },
  )
  if (!response.ok) {
    throw await parseErrorResponse(response, "同步本机修改失败。")
  }
  return (await response.json()) as {
    source_id: string
    changed: boolean
    version: number
    size: number
    sha256: string
  }
}

export interface StrokeAnnotation {
  id: string
  type: "pen" | "highlighter"
  color: string
  width: number
  opacity: number
  points: Array<[number, number]>
  straight?: boolean
}

export interface RectAnnotation {
  id: string
  type: "rect"
  color: string
  width: number
  x: number
  y: number
  w: number
  h: number
  dashed?: boolean
}

export interface LineAnnotation {
  id: string
  type: "line"
  color: string
  width: number
  x1: number
  y1: number
  x2: number
  y2: number
  dashed?: boolean
}

export interface EllipseAnnotation {
  id: string
  type: "ellipse"
  color: string
  width: number
  cx: number
  cy: number
  rx: number
  ry: number
  dashed?: boolean
}

export interface NoteAnnotation {
  id: string
  type: "note"
  color: string
  x: number
  y: number
  text: string
}

export type SourceAnnotationItem =
  | StrokeAnnotation
  | RectAnnotation
  | LineAnnotation
  | EllipseAnnotation
  | NoteAnnotation

export interface SourceAnnotationsResponse {
  source_id: string
  source_version: number
  pages: Record<string, SourceAnnotationItem[]>
}

export async function fetchSourceAnnotations(
  notebookId: string,
  sourceId: string,
  signal?: AbortSignal,
): Promise<SourceAnnotationsResponse> {
  const response = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/annotations`,
    {
      signal,
      cache: "no-store",
      credentials: "same-origin",
    },
  )
  if (!response.ok) {
    throw await parseErrorResponse(response, "加载页面批注失败。")
  }
  return (await response.json()) as SourceAnnotationsResponse
}

export async function saveSourcePageAnnotations(
  notebookId: string,
  sourceId: string,
  pageNumber: number,
  items: readonly SourceAnnotationItem[],
): Promise<SourceAnnotationsResponse> {
  const response = await fetch(
    `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/annotations/${encodeURIComponent(String(pageNumber))}`,
    {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
        "X-ExamNotebook-Action": "workspace",
      },
      body: JSON.stringify({ items }),
      credentials: "same-origin",
    },
  )
  if (!response.ok) {
    throw await parseErrorResponse(response, "保存页面批注失败。")
  }
  return (await response.json()) as SourceAnnotationsResponse
}

export function deletionScope() {
  const user = account()
  return JSON.stringify([user?.workspace_id, user?.account_id, user?.account_generation, user?.name])
}

function absentFromList(notebookId: string, target: string) {
  return (rows: unknown) => Array.isArray(rows) && rows.every(row =>
    row?.notebook_id === notebookId && typeof row.id === "string" && row.id && row.id !== target)
}

// One deadline covers the original write, the single replay and reconciliation.
// Some WebViews ignore abort while disconnected, so also bound the UI wait.
async function deleteWithRecovery(
  url: string, missing: string, listUrl: string, absent: (data: unknown) => boolean,
  signal?: AbortSignal,
): Promise<void> {
  const scope = deletionScope()
  const controller = new AbortController()
  const stop = () => controller.abort(new DOMException("已停止等待，请刷新核对删除结果。", "AbortError"))
  const guard = () => {
    if (scope !== deletionScope()) stop()
    controller.signal.throwIfAborted()
  }
  let finishPause: (() => void) | undefined
  let pause: ReturnType<typeof setTimeout> | undefined
  const deadline = setTimeout(() => controller.abort(new Error("等待删除超时，请刷新核对结果。")), 18000)
  const cancelled = new Promise<never>((_, reject) => {
    controller.signal.addEventListener("abort", () => reject(controller.signal.reason), { once: true })
  })
  signal?.addEventListener("abort", stop, { once: true })
  if (signal?.aborted) stop()
  async function run() {
    const init: RequestInit = { credentials: "same-origin", signal: controller.signal, redirect: "error" }
    for (let attempt = 0; attempt < 2; attempt++) {
      guard()
      let response: Response
      try {
        response = await fetch(url, {
          ...init, method: "DELETE", headers: { "X-ExamNotebook-Action": "workspace" },
        })
      } catch (error) {
        guard()
        if (!isTransportFailure(error)) throw error
        if (attempt) break
        await new Promise<void>(resolve => {
          finishPause = resolve
          pause = setTimeout(resolve, 300)
        })
        continue
      }
      guard()
      if (response.status === 204 && !response.redirected) return
      const error = await parseErrorResponse(response, "删除失败，请刷新核对结果。")
      guard()
      if (error.status === 404 && error.code === "not_found" && error.message === missing) return
      throw error
    }
    // Only unfiltered full-list endpoints can prove absence. Bypass inflight GETs.
    guard()
    try {
      const list = await fetch(listUrl, { ...init, cache: "reload" })
      guard()
      const partial = ["content-range", "link", "x-next-page", "x-has-more", "x-page",
        "x-total-pages", "x-page-size", "x-total-count", "x-filtered"].some(key => list.headers.has(key))
      if (list.status === 200 && !list.redirected && !partial &&
          (!list.url || new URL(list.url).pathname + new URL(list.url).search === listUrl)) {
        const data = await list.json()
        guard()
        if (absent(data)) return
      }
    } catch (error) {
      guard()
      if (error instanceof Error && error.name === "AbortError") throw error
    }
    throw new Error(networkMessage)
  }
  try {
    await Promise.race([run(), cancelled])
    guard()
  } finally {
    clearTimeout(deadline)
    clearTimeout(pause)
    finishPause?.()
    signal?.removeEventListener("abort", stop)
  }
}

export async function deleteSourceAnnotations(
  notebookId: string,
  sourceId: string,
  pageNumber?: number,
  signal?: AbortSignal,
  expectedVersion?: number,
): Promise<void> {
  const base = `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/annotations`
  const url =
    pageNumber !== undefined
      ? `${base}?page_number=${encodeURIComponent(String(pageNumber))}`
      : base
  return deleteWithRecovery(url, "资料不存在或不属于当前课程。", base, data => {
    const result = data as SourceAnnotationsResponse | null
    if (!result || Object.keys(result).some(key => !["source_id", "source_version", "pages"].includes(key)) ||
        (expectedVersion !== undefined && result.source_version !== expectedVersion) ||
        result.source_id !== sourceId || !Number.isInteger(result.source_version) ||
        !result.pages || typeof result.pages !== "object" || Array.isArray(result.pages)) return false
    return Object.entries(result.pages).every(([page, items]) =>
      /^[1-9]\d*$/.test(page) && Array.isArray(items) &&
      ((pageNumber !== undefined && Number(page) !== pageNumber) || items.length === 0))
  }, signal)
}

export function sourceAssetUrl(
  notebookId: string,
  sourceId: string,
  assetId: string,
  sourceVersion?: number,
): string {
  const base = `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/assets/${encodeURIComponent(assetId)}`
  if (typeof sourceVersion === "number" && Number.isSafeInteger(sourceVersion) && sourceVersion >= 1) {
    return `${base}?version=${encodeURIComponent(String(sourceVersion))}`
  }
  return base
}

export function sourceSheetsUrl(
  notebookId: string,
  sourceId: string,
): string {
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/sheets`
}

export function sourceCellsUrl(
  notebookId: string,
  sourceId: string,
  params: {
    sheet: number
    row: number
    column: number
    rows?: number
    columns?: number
  },
): string {
  const sheet = Math.max(0, Math.floor(params.sheet))
  const row = Math.max(0, Math.floor(params.row))
  const column = Math.max(0, Math.floor(params.column))
  const rows = Math.min(
    MAX_ROW_PAGE_SIZE,
    Math.max(1, Math.floor(params.rows ?? DEFAULT_ROW_PAGE_SIZE)),
  )
  const columns = Math.min(
    MAX_COL_PAGE_SIZE,
    Math.max(1, Math.floor(params.columns ?? DEFAULT_COL_PAGE_SIZE)),
  )
  const search = new URLSearchParams({
    sheet: String(sheet),
    row: String(row),
    column: String(column),
    rows: String(rows),
    columns: String(columns),
  })
  return `/api/v1/notebooks/${encodeURIComponent(notebookId)}/sources/${encodeURIComponent(sourceId)}/cells?${search.toString()}`
}

export async function listSources(
  notebookId: string,
  signal?: AbortSignal,
): Promise<SourceItem[]> {
  const response = await fetch(sourcesUrl(notebookId), {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response)
  }
  const data = (await response.json()) as unknown
  if (!Array.isArray(data)) {
    throw new WorkspaceRequestError(500, "invalid_response", "资料列表响应格式无效。")
  }
  return (data as SourceItem[]).filter(
    (item) => item && item.notebook_id === notebookId,
  )
}

export async function listSourceFolders(
  notebookId: string,
  signal?: AbortSignal,
): Promise<SourceFolder[]> {
  const response = await fetch(sourceFoldersUrl(notebookId), {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response, "读取文件夹列表失败。")
  }
  const data = (await response.json()) as unknown
  if (!Array.isArray(data)) {
    throw new WorkspaceRequestError(500, "invalid_response", "文件夹列表响应格式无效。")
  }
  return (data as SourceFolder[]).filter(
    (item) => item && item.notebook_id === notebookId,
  )
}

export async function createSourceFolder(
  notebookId: string,
  name: string,
  signal?: AbortSignal,
): Promise<SourceFolder> {
  const response = await fetch(sourceFoldersUrl(notebookId), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify({ name }),
    signal,
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response, "创建文件夹失败。")
  }
  return (await response.json()) as SourceFolder
}

export async function renameWorkspaceSource(notebookId:string, item:SourceItem, filename:string):Promise<SourceItem>{
  const response=await fetch(sourceUrl(notebookId,item.id),{
    method:"PATCH",headers:{"Content-Type":"application/json","X-ExamNotebook-Action":"workspace"},
    body:JSON.stringify({filename,expected_name:item.filename}),credentials:"same-origin",
  })
  if(!response.ok)throw await parseErrorResponse(response,"重命名失败")
  return response.json()
}

export async function renameSourceFolder(
  notebookId: string,
  folderId: string,
  name: string,
  signal?: AbortSignal,
): Promise<SourceFolder> {
  const response = await fetch(sourceFolderUrl(notebookId, folderId), {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify({ name }),
    signal,
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response, "重命名文件夹失败。")
  }
  return (await response.json()) as SourceFolder
}

export async function deleteSourceFolder(
  notebookId: string,
  folderId: string,
  signal?: AbortSignal,
): Promise<void> {
  return deleteWithRecovery(sourceFolderUrl(notebookId, folderId), "文件夹不存在或不属于当前课程。",
    sourceFoldersUrl(notebookId), absentFromList(notebookId, folderId), signal)
}

export async function moveSources(
  notebookId: string,
  sourceIds: readonly string[],
  folderId: string | null,
  signal?: AbortSignal,
): Promise<{ moved_count: number; folder_id: string | null }> {
  const response = await fetch(sourcesMoveUrl(notebookId), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify({ source_ids: [...sourceIds], folder_id: folderId }),
    signal,
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response, "移动资料失败。")
  }
  return (await response.json()) as { moved_count: number; folder_id: string | null }
}

export async function uploadSource(
  notebookId: string,
  file: File,
  signal?: AbortSignal,
  folderId?: string | null,
  options?: { folderKind?: "supplementary"; dedupeReuse?: boolean },
): Promise<SourceItem> {
  const formData = new FormData()
  formData.append("file", file)
  const response = await fetch(sourcesUrl(notebookId, folderId, options), {
    method: "POST",
    headers: {
      "X-ExamNotebook-Action": "workspace",
    },
    body: formData,
    signal,
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response)
  }
  const item = (await response.json()) as SourceItem
  if (!item || typeof item.id !== "string") {
    throw new WorkspaceRequestError(500, "invalid_response", "上传响应格式无效。")
  }
  return item
}

export async function indexSource(
  notebookId: string,
  sourceId: string,
  signal?: AbortSignal,
  options?: SourceIndexOptions,
): Promise<SourceItem> {
  const response = await fetch(sourceIndexUrl(notebookId, sourceId, options), {
    method: "POST",
    headers: {
      "X-ExamNotebook-Action": "workspace",
    },
    signal,
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response)
  }
  const item = (await response.json()) as SourceItem
  if (
    !item ||
    typeof item.id !== "string" ||
    item.id !== sourceId ||
    item.notebook_id !== notebookId
  ) {
    throw new WorkspaceRequestError(500, "invalid_response", "索引响应格式无效。")
  }
  return item
}

export async function deleteSource(
  notebookId: string,
  sourceId: string,
  signal?: AbortSignal,
): Promise<void> {
  return deleteWithRecovery(sourceUrl(notebookId, sourceId), "资料不存在或不属于当前课程。",
    sourcesUrl(notebookId), absentFromList(notebookId, sourceId), signal)
}

export async function fetchSourceText(
  notebookId: string,
  sourceId: string,
  signal?: AbortSignal,
): Promise<string> {
  const response = await fetch(sourceFileUrl(notebookId, sourceId, false), {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response)
  }
  const text = await response.text()
  return stripUtf8Bom(text)
}

export async function fetchSourceSheets(
  notebookId: string,
  sourceId: string,
  signal?: AbortSignal,
): Promise<SheetsResponse> {
  const response = await fetch(sourceSheetsUrl(notebookId, sourceId), {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response)
  }
  const data = (await response.json()) as SheetsResponse
  if (!data || !Array.isArray(data.sheets)) {
    throw new WorkspaceRequestError(500, "invalid_response", "工作表信息格式无效。")
  }
  return data
}

export async function fetchSourceCells(
  notebookId: string,
  sourceId: string,
  params: {
    sheet: number
    row: number
    column: number
    rows?: number
    columns?: number
  },
  signal?: AbortSignal,
): Promise<CellsResponse> {
  const response = await fetch(sourceCellsUrl(notebookId, sourceId, params), {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response)
  }
  const data = (await response.json()) as CellsResponse
  if (!data || !Array.isArray(data.rows)) {
    throw new WorkspaceRequestError(500, "invalid_response", "表格单元格响应格式无效。")
  }
  return data
}

export async function updateSourceContent(
  notebookId: string,
  sourceId: string,
  content: string,
  expectedVersion: number,
  signal?: AbortSignal,
): Promise<SourceItem> {
  const response = await fetch(
    `${sourceUrl(notebookId, sourceId)}/content`,
    {
      method: "PUT",
      signal,
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-ExamNotebook-Action": "workspace",
      },
      body: JSON.stringify({ content, expected_version: expectedVersion }),
    },
  )
  if (!response.ok) {
    throw await parseErrorResponse(response, "保存文档修改失败。")
  }
  return (await response.json()) as SourceItem
}

export async function fetchSourceProperties(
  notebookId: string,
  sourceId: string,
  signal?: AbortSignal,
): Promise<SourcePropertiesResponse> {
  const response = await fetch(sourcePropertiesUrl(notebookId, sourceId), {
    signal,
    cache: "no-store",
    credentials: "same-origin",
  })
  if (!response.ok) {
    throw await parseErrorResponse(response, "读取资料属性失败。")
  }
  return (await response.json()) as SourcePropertiesResponse
}

export function describeError(
  error: unknown,
  fallback = "操作失败，请稍后重试。",
): string {
  if (error instanceof WorkspaceRequestError) {
    return error.message
  }
  if (isTransportFailure(error)) return networkMessage
  if (error instanceof Error && error.message) {
    return error.message
  }
  return fallback
}
