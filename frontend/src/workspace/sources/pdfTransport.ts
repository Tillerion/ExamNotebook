import { apiFetch as fetch } from "../../cloud/client"
import * as pdfjsLib from "pdfjs-dist"

export const PDF_PREVIEW_HEADER_NAME = "X-ExamNotebook-Preview"
export const PDF_PREVIEW_HEADER_VALUE = "canvas"
export const PDF_PREVIEW_MIME = "application/vnd.examnotebook.canvas-stream"
export const DEFAULT_PDF_RANGE_CHUNK_SIZE = 65536
export const FAST_PDF_RANGE_CHUNK_SIZE = 524288
export const DEFAULT_NATIVE_PDF_TIMEOUT_MS = 30000
export const DEFAULT_OFFICE_PREVIEW_TIMEOUT_MS = 90000

function isRetryablePreviewError(error: PdfPreviewTransportError): boolean {
  if (error.kind === "timeout" || error.kind === "network") return true
  if (error.kind === "http") {
    if (error.code === "preview_busy" || error.code === "preview_timeout") return true
    if (error.status === 504 || error.status === 502) return true
    if (error.status === 503 && error.code !== "converter_unavailable") return true
  }
  return false
}

function waitWithSignal(ms: number, signal?: AbortSignal): Promise<void> {
  if (ms <= 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"))
      return
    }
    const onAbort = () => {
      clearTimeout(timer)
      reject(new DOMException("Aborted", "AbortError"))
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort)
      resolve()
    }, ms)
    signal?.addEventListener("abort", onAbort, { once: true })
  })
}

export type PdfPreviewErrorKind =
  | "http"
  | "intercepted"
  | "timeout"
  | "network"
  | "invalid_pdf"
  | "aborted"

export interface PdfLoadProgress {
  loaded: number
  total: number | null
  percent: number | null
}

export class PdfPreviewTransportError extends Error {
  readonly kind: PdfPreviewErrorKind
  readonly status?: number
  readonly code?: string
  readonly serverMessage?: string

  constructor(
    kind: PdfPreviewErrorKind,
    message: string,
    options?: {
      status?: number
      code?: string
      serverMessage?: string
    },
  ) {
    super(message)
    this.name = "PdfPreviewTransportError"
    this.kind = kind
    this.status = options?.status
    this.code = options?.code
    this.serverMessage = options?.serverMessage
  }
}

export function buildPdfPreviewHeaders(
  range?: { start: number; endInclusive: number },
): Record<string, string> {
  const headers: Record<string, string> = {
    [PDF_PREVIEW_HEADER_NAME]: PDF_PREVIEW_HEADER_VALUE,
    Accept: PDF_PREVIEW_MIME,
  }
  if (range) {
    headers.Range = `bytes=${range.start}-${range.endInclusive}`
  }
  return headers
}

export function parseContentRange(
  header: string | null,
): { start: number; end: number; total: number } | null {
  if (!header) return null
  const match = /^bytes\s+(\d+)-(\d+)\/(\d+)$/i.exec(header.trim())
  if (!match) return null
  const start = Number.parseInt(match[1], 10)
  const end = Number.parseInt(match[2], 10)
  const total = Number.parseInt(match[3], 10)
  if (
    !Number.isSafeInteger(start) ||
    !Number.isSafeInteger(end) ||
    !Number.isSafeInteger(total) ||
    start < 0 ||
    end < start ||
    total <= end
  ) {
    return null
  }
  return { start, end, total }
}

/**
 * Per ISO 32000-1, the `%PDF-` header signature must appear within the first 1024 bytes.
 */
export function hasPdfHeaderSignature(bytes: Uint8Array): boolean {
  const limit = Math.min(bytes.byteLength, 1024)
  if (limit < 5) return false
  for (let i = 0; i <= limit - 5; i += 1) {
    if (
      bytes[i] === 0x25 && // %
      bytes[i + 1] === 0x50 && // P
      bytes[i + 2] === 0x44 && // D
      bytes[i + 3] === 0x46 && // F
      bytes[i + 4] === 0x2d // -
    ) {
      return true
    }
  }
  return false
}

function isAbortError(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted) return true
  if (error instanceof DOMException && error.name === "AbortError") return true
  if (error instanceof Error && error.name === "AbortError") return true
  return false
}

async function parseHttpErrorDetail(
  response: Response,
): Promise<{ code?: string; message?: string }> {
  const contentType = response.headers.get("content-type") ?? ""
  if (!contentType.toLowerCase().includes("application/json")) {
    return {}
  }
  try {
    const body = (await response.json()) as {
      detail?: { code?: unknown; message?: unknown } | string
    }
    const detail = body?.detail
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      return {
        code: typeof detail.code === "string" ? detail.code : undefined,
        message: typeof detail.message === "string" ? detail.message : undefined,
      }
    }
    if (typeof detail === "string" && detail.trim()) {
      return { message: detail.trim() }
    }
  } catch {
    // Ignore malformed JSON error bodies
  }
  return {}
}

function concatChunks(chunks: Uint8Array[], totalBytes: number): Uint8Array {
  const out = new Uint8Array(totalBytes)
  let offset = 0
  for (const chunk of chunks) {
    out.set(chunk, offset)
    offset += chunk.byteLength
  }
  return out
}

async function readResponseWithProgress(
  response: Response,
  totalHint: number | null,
  onProgress?: (progress: PdfLoadProgress) => void,
  signal?: AbortSignal,
): Promise<Uint8Array> {
  if (response.body && typeof response.body.getReader === "function") {
    const reader = response.body.getReader()
    const chunks: Uint8Array[] = []
    let loaded = 0
    try {
      while (true) {
        if (signal?.aborted) {
          throw new DOMException("Aborted", "AbortError")
        }
        const { done, value } = await reader.read()
        if (done) break
        if (value && value.byteLength > 0) {
          chunks.push(value)
          loaded += value.byteLength
          const percent =
            totalHint && totalHint > 0
              ? Math.min(100, Math.round((loaded / totalHint) * 100))
              : null
          onProgress?.({ loaded, total: totalHint, percent })
        }
      }
    } finally {
      reader.releaseLock()
    }
    return concatChunks(chunks, loaded)
  }

  const buffer = await response.arrayBuffer()
  const bytes = new Uint8Array(buffer)
  const total = totalHint ?? bytes.byteLength
  onProgress?.({
    loaded: bytes.byteLength,
    total,
    percent: total > 0 ? Math.min(100, Math.round((bytes.byteLength / total) * 100)) : 100,
  })
  return bytes
}

export class ExamNotebookPdfRangeTransport extends pdfjsLib.PDFDataRangeTransport {
  private readonly url: string
  private readonly timeoutMs: number
  private readonly maxRetries: number
  private readonly onProgress?: (progress: PdfLoadProgress) => void
  private readonly onFatalError?: (error: PdfPreviewTransportError) => void
  private readonly parentSignal?: AbortSignal
  private readonly activeControllers = new Set<AbortController>()
  private readonly loadedIntervals: Array<[number, number]> = []
  private aborted = false
  private fatalReported = false

  constructor(
    length: number,
    initialData: Uint8Array,
    options: {
      url: string
      timeoutMs?: number
      maxRetries?: number
      signal?: AbortSignal
      onProgress?: (progress: PdfLoadProgress) => void
      onFatalError?: (error: PdfPreviewTransportError) => void
    },
  ) {
    super(length, initialData, false)
    this.url = options.url
    this.timeoutMs = options.timeoutMs ?? DEFAULT_NATIVE_PDF_TIMEOUT_MS
    this.maxRetries = Math.max(0, options.maxRetries ?? 0)
    this.parentSignal = options.signal
    this.onProgress = options.onProgress
    this.onFatalError = options.onFatalError
    if (initialData.byteLength > 0) {
      this.recordLoadedRange(0, initialData.byteLength)
    }
  }

  private recordLoadedRange(begin: number, end: number): void {
    const clampedBegin = Math.max(0, Math.min(begin, this.length))
    const clampedEnd = Math.max(clampedBegin, Math.min(end, this.length))
    if (clampedEnd <= clampedBegin) return

    this.loadedIntervals.push([clampedBegin, clampedEnd])
    this.loadedIntervals.sort((a, b) => a[0] - b[0])
    const merged: Array<[number, number]> = []
    for (const [s, e] of this.loadedIntervals) {
      const prev = merged[merged.length - 1]
      if (!prev || s > prev[1]) {
        merged.push([s, e])
      } else if (e > prev[1]) {
        prev[1] = e
      }
    }
    this.loadedIntervals.length = 0
    this.loadedIntervals.push(...merged)

    let loaded = 0
    for (const [s, e] of merged) {
      loaded += e - s
    }
    const percent =
      this.length > 0 ? Math.min(100, Math.round((loaded / this.length) * 100)) : 100
    this.onProgress?.({ loaded, total: this.length, percent })
  }

  private reportFatal(error: PdfPreviewTransportError): void {
    if (this.aborted || this.fatalReported) return
    this.fatalReported = true
    this.abort()
    this.onFatalError?.(error)
  }

  override requestDataRange(begin: number, end: number): void {
    this.requestDataRangeWithRetry(begin, end, 0)
  }

  private requestDataRangeWithRetry(begin: number, end: number, retryAttempt: number): void {
    if (this.aborted || this.parentSignal?.aborted) return
    const clampedEnd = Math.min(end, this.length)
    if (clampedEnd <= begin) {
      this.onDataRange(begin, new Uint8Array(0))
      return
    }

    const controller = new AbortController()
    this.activeControllers.add(controller)
    const onParentAbort = () => controller.abort()
    this.parentSignal?.addEventListener("abort", onParentAbort, { once: true })
    let timedOut = false
    const timer =
      this.timeoutMs > 0
        ? setTimeout(() => {
            timedOut = true
            controller.abort()
          }, this.timeoutMs)
        : null

    void fetch(this.url, {
      method: "GET",
      headers: buildPdfPreviewHeaders({
        start: begin,
        endInclusive: clampedEnd - 1,
      }),
      cache: "no-store",
      credentials: "same-origin",
      signal: controller.signal,
    })
      .then(async (response) => {
        if (this.aborted || controller.signal.aborted) return
        if (response.status === 204 || response.status === 205) {
          throw new PdfPreviewTransportError(
            "intercepted",
            "分段预览请求返回空内容，可能受浏览器下载工具接管或网络中断影响。",
            { status: response.status },
          )
        }
        if (!response.ok) {
          const detail = await parseHttpErrorDetail(response)
          throw new PdfPreviewTransportError(
            "http",
            detail.message ?? `读取 PDF 分段失败（HTTP ${response.status}）。`,
            {
              status: response.status,
              code: detail.code,
              serverMessage: detail.message,
            },
          )
        }
        const contentType = (response.headers.get("content-type") ?? "").toLowerCase()
        if (contentType.includes("text/html")) {
          throw new PdfPreviewTransportError(
            "intercepted",
            "分段预览返回了非 PDF 页面响应，可能受浏览器扩展接管。",
            { status: response.status },
          )
        }

        const range = parseContentRange(response.headers.get("content-range"))
        if (
          response.status !== 206 ||
          range?.start !== begin ||
          range.end !== clampedEnd - 1 ||
          range.total !== this.length
        ) {
          void response.body?.cancel().catch(() => {})
          throw new PdfPreviewTransportError(
            "invalid_pdf",
            "PDF 分段响应与请求不一致，请重试或下载原件查看。",
            { status: response.status },
          )
        }
        const chunk = new Uint8Array(await response.arrayBuffer())
        if (this.aborted || controller.signal.aborted) return
        if (chunk.byteLength !== clampedEnd - begin) {
          throw new PdfPreviewTransportError(
            "invalid_pdf",
            "PDF 分段数据不完整，请重试或下载原件查看。",
            { status: response.status },
          )
        }
        this.recordLoadedRange(begin, begin + chunk.byteLength)
        this.onDataRange(begin, chunk)
      })
      .catch((err: unknown) => {
        const mapped =
          timedOut && !this.aborted && !this.parentSignal?.aborted
            ? new PdfPreviewTransportError(
                "timeout",
                "分段读取预览数据超时（可能受浏览器下载接管或连接阻塞影响）。可点击重试，或下载原件查看。",
              )
            : this.aborted || isAbortError(err, controller.signal) || this.parentSignal?.aborted
              ? null
              : err instanceof PdfPreviewTransportError
                ? err
                : new PdfPreviewTransportError(
                    "network",
                    "分段读取 PDF 时网络连接中断，请重试或下载原件查看。",
                  )
        if (!mapped) return
        if (retryAttempt < this.maxRetries && isRetryablePreviewError(mapped)) {
          void waitWithSignal(400 * (retryAttempt + 1), this.parentSignal)
            .then(() => {
              if (!this.aborted && !this.parentSignal?.aborted) {
                this.requestDataRangeWithRetry(begin, end, retryAttempt + 1)
              }
            })
            .catch(() => {})
          return
        }
        this.reportFatal(mapped)
      })
      .finally(() => {
        if (timer !== null) clearTimeout(timer)
        this.activeControllers.delete(controller)
        this.parentSignal?.removeEventListener("abort", onParentAbort)
      })
  }

  override abort(): void {
    this.aborted = true
    for (const controller of this.activeControllers) {
      controller.abort()
    }
    this.activeControllers.clear()
  }
}

export type OpenedPdfPreviewSource =
  | {
      mode: "inline"
      data: Uint8Array
      totalBytes: number
    }
  | {
      mode: "range"
      transport: ExamNotebookPdfRangeTransport
      length: number
      rangeChunkSize: number
    }

/**
 * Open a native PDF or Office-converted PDF preview via canvas-negotiated fetch + HTTP Range.
 * Small PDFs complete in a single 206 round-trip; larger PDFs stream byte ranges on demand
 * via `PDFDataRangeTransport` without triggering browser PDF download heuristics.
 */
export async function openPdfPreviewSource(options: {
  url: string
  signal?: AbortSignal
  chunkSize?: number
  timeoutMs?: number
  rangeTimeoutMs?: number
  maxRetries?: number
  rangeMaxRetries?: number
  onProgress?: (progress: PdfLoadProgress) => void
  onFatalRangeError?: (error: PdfPreviewTransportError) => void
}): Promise<OpenedPdfPreviewSource> {
  const maxRetries = Math.max(0, options.maxRetries ?? 0)
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await _openPdfPreviewSourceOnce(options)
    } catch (err) {
      if (
        attempt < maxRetries &&
        err instanceof PdfPreviewTransportError &&
        isRetryablePreviewError(err) &&
        !options.signal?.aborted
      ) {
        try {
          await waitWithSignal(600 * (attempt + 1), options.signal)
          continue
        } catch {
          throw new PdfPreviewTransportError("aborted", "预览加载已取消。")
        }
      }
      throw err
    }
  }
}

async function _openPdfPreviewSourceOnce(options: {
  url: string
  signal?: AbortSignal
  chunkSize?: number
  timeoutMs?: number
  rangeTimeoutMs?: number
  rangeMaxRetries?: number
  onProgress?: (progress: PdfLoadProgress) => void
  onFatalRangeError?: (error: PdfPreviewTransportError) => void
}): Promise<OpenedPdfPreviewSource> {
  if (options.signal?.aborted) {
    throw new PdfPreviewTransportError("aborted", "预览加载已取消。")
  }
  const chunkSize = Math.max(
    16384,
    Math.floor(options.chunkSize ?? DEFAULT_PDF_RANGE_CHUNK_SIZE),
  )
  const initialTimeoutMs = options.timeoutMs ?? DEFAULT_NATIVE_PDF_TIMEOUT_MS
  const requestController = new AbortController()
  const onParentAbort = () => requestController.abort()
  options.signal?.addEventListener("abort", onParentAbort, { once: true })
  let timedOut = false
  const timer =
    initialTimeoutMs > 0
      ? setTimeout(() => {
          timedOut = true
          requestController.abort()
        }, initialTimeoutMs)
      : null

  try {
    let response: Response
    try {
      response = await fetch(options.url, {
        method: "GET",
        headers: buildPdfPreviewHeaders({ start: 0, endInclusive: chunkSize - 1 }),
        cache: "no-store",
        credentials: "same-origin",
        signal: requestController.signal,
      })
    } catch (err: unknown) {
      if (timedOut && !options.signal?.aborted) {
        throw new PdfPreviewTransportError(
          "timeout",
          "页面内预览等待超时（可能受浏览器下载接管或连接阻塞影响）。可点击重试，或下载原件查看。",
        )
      }
      if (isAbortError(err, options.signal)) {
        throw new PdfPreviewTransportError("aborted", "预览加载已取消。")
      }
      throw new PdfPreviewTransportError(
        "network",
        "读取预览数据时网络连接中断或被浏览器拦截，请重试或下载原件查看。",
      )
    }

    if (options.signal?.aborted) {
      throw new PdfPreviewTransportError("aborted", "预览加载已取消。")
    }

    if (response.status === 204 || response.status === 205) {
      throw new PdfPreviewTransportError(
        "intercepted",
        "预览请求返回空响应，可能受浏览器下载工具接管或中断影响。",
        { status: response.status },
      )
    }

    if (response.status === 416) {
      const contentRange = response.headers.get("content-range") ?? ""
      if (/bytes\s+\*\/0$/i.test(contentRange.trim())) {
        throw new PdfPreviewTransportError(
          "invalid_pdf",
          "PDF 文件为空或已损坏，仍可下载原件检查。",
          { status: 416 },
        )
      }
      const detail = await parseHttpErrorDetail(response)
      throw new PdfPreviewTransportError(
        "http",
        detail.message ?? "请求的 PDF 字节范围无效，请重试或下载原件查看。",
        { status: 416, code: detail.code, serverMessage: detail.message },
      )
    }

    if (!response.ok) {
      const detail = await parseHttpErrorDetail(response)
      throw new PdfPreviewTransportError(
        "http",
        detail.message ?? `读取 PDF 失败（HTTP ${response.status}）。`,
        {
          status: response.status,
          code: detail.code,
          serverMessage: detail.message,
        },
      )
    }

    const contentType = (response.headers.get("content-type") ?? "").toLowerCase()
    if (contentType.includes("text/html")) {
      throw new PdfPreviewTransportError(
        "intercepted",
        "预览请求返回了非 PDF 页面内容，可能受浏览器扩展接管。",
        { status: response.status },
      )
    }

    const contentRange =
      response.status === 206
        ? parseContentRange(response.headers.get("content-range"))
        : null
    if (
      response.status === 206 &&
      (contentRange?.start !== 0 ||
        contentRange.end !== Math.min(chunkSize, contentRange.total) - 1)
    ) {
      void response.body?.cancel().catch(() => {})
      throw new PdfPreviewTransportError(
        "invalid_pdf",
        "PDF 起始分段与请求不一致，请重试或下载原件查看。",
        { status: response.status },
      )
    }
    const rawContentLength = response.headers.get("content-length")
    const parsedLength =
      rawContentLength && /^\d+$/.test(rawContentLength.trim())
        ? Number.parseInt(rawContentLength.trim(), 10)
        : null
    const totalHint = contentRange ? contentRange.total : parsedLength

    let initialBytes: Uint8Array
    try {
      initialBytes = await readResponseWithProgress(
        response,
        totalHint,
        options.onProgress,
        requestController.signal,
      )
    } catch (err: unknown) {
      if (timedOut && !options.signal?.aborted) {
        throw new PdfPreviewTransportError(
          "timeout",
          "读取预览数据流超时（可能受浏览器下载接管或连接阻塞影响）。可点击重试，或下载原件查看。",
        )
      }
      if (isAbortError(err, options.signal)) {
        throw new PdfPreviewTransportError("aborted", "预览加载已取消。")
      }
      throw new PdfPreviewTransportError(
        "network",
        "读取预览数据流时连接中断，请重试或下载原件查看。",
      )
    }

    if (initialBytes.byteLength === 0) {
      throw new PdfPreviewTransportError(
        "intercepted",
        "预览响应未返回任何字节，可能受浏览器下载工具接管或网络中断影响。",
        { status: response.status },
      )
    }

    if (contentRange && initialBytes.byteLength !== contentRange.end + 1) {
      throw new PdfPreviewTransportError(
        "invalid_pdf",
        "PDF 起始分段数据不完整，请重试或下载原件查看。",
        { status: response.status },
      )
    }

    if (!hasPdfHeaderSignature(initialBytes)) {
      throw new PdfPreviewTransportError(
        "invalid_pdf",
        "预览响应不是有效的 PDF 文件内容，仍可下载原件检查。",
        { status: response.status },
      )
    }

    if (
      response.status === 206 &&
      contentRange &&
      contentRange.start === 0 &&
      contentRange.total > initialBytes.byteLength
    ) {
      const transport = new ExamNotebookPdfRangeTransport(
        contentRange.total,
        initialBytes,
        {
          url: options.url,
          timeoutMs: options.rangeTimeoutMs ?? DEFAULT_NATIVE_PDF_TIMEOUT_MS,
          maxRetries: options.rangeMaxRetries ?? 0,
          signal: options.signal,
          onProgress: options.onProgress,
          onFatalError: options.onFatalRangeError,
        },
      )
      return {
        mode: "range",
        transport,
        length: contentRange.total,
        rangeChunkSize: chunkSize,
      }
    }

    return {
      mode: "inline",
      data: initialBytes,
      totalBytes: initialBytes.byteLength,
    }
  } finally {
    if (timer !== null) clearTimeout(timer)
    options.signal?.removeEventListener("abort", onParentAbort)
  }
}

export function formatPdfPreviewError(
  error: unknown,
  isOfficePreview: boolean,
): string {
  if (error instanceof PdfPreviewTransportError) {
    if (error.kind === "http") {
      if (error.serverMessage) {
        return error.serverMessage
      }
      if (error.status === 404) {
        return "未找到该资料或所属课程已归档。"
      }
      if (error.status === 409) {
        return "工作区数据正在迁移或暂不可用，请稍后重试。"
      }
      if (error.status === 413) {
        return isOfficePreview
          ? "文档体积超出本地预览转换限制，请直接下载原件查看。"
          : "文件体积超出预览限制，请下载原件查看。"
      }
      if (error.status === 415) {
        return "不支持预览此文件格式，请下载原件查看。"
      }
      if (error.status === 422) {
        return isOfficePreview
          ? "文档无法转换为预览 PDF，请下载原件查看。"
          : "PDF 文件校验失败，请下载原件查看。"
      }
      if (error.status === 503) {
        return "本地办公文档预览服务暂不可用，请下载原件查看。"
      }
      if (error.status === 504) {
        return isOfficePreview
          ? "办公文档转换预览超时，请重试或下载原件查看。"
          : "读取 PDF 超时，请重试或下载原件查看。"
      }
      if (error.status && error.status >= 400) {
        return isOfficePreview
          ? `生成预览失败（HTTP ${error.status}），仍可下载原件。`
          : `读取 PDF 失败（HTTP ${error.status}）。`
      }
    }
    if (error.kind === "intercepted") {
      return "页面内预览数据为空或被中断（可能受浏览器下载接管或连接中断影响）。可点击重试，或下载原件查看。"
    }
    if (error.kind === "timeout") {
      return isOfficePreview
        ? "办公文档预览响应超时，请点击重试或下载原件查看。"
        : "页面内预览等待超时（可能受浏览器下载接管或连接阻塞影响）。可点击重试，或下载原件查看。"
    }
    if (error.kind === "network") {
      return "读取预览数据时网络连接中断，请点击重试或下载原件查看。"
    }
    if (error.kind === "invalid_pdf") {
      return "PDF 文件损坏或格式无效，仍可下载原件检查。"
    }
  }

  const err = error as { name?: string; status?: number; message?: string }
  const status = typeof err?.status === "number" ? err.status : undefined
  if (status === 404) {
    return "未找到该资料或所属课程已归档。"
  }
  if (status === 503) {
    return "本地办公文档预览服务暂不可用，请下载原件查看。"
  }
  if (status === 415) {
    return "不支持预览此文件格式，请下载原件查看。"
  }
  if (status === 422) {
    return isOfficePreview
      ? "文档无法转换为预览 PDF，请下载原件查看。"
      : "PDF 文件校验失败，请下载原件查看。"
  }
  if (status && status >= 400) {
    return isOfficePreview
      ? `生成预览失败（HTTP ${status}），仍可下载原件。`
      : `读取 PDF 失败（HTTP ${status}）。`
  }
  if (err?.name === "PasswordException") {
    return "此 PDF 受密码保护，暂不支持在页面内解密，请下载原件查看。"
  }
  if (err?.name === "InvalidPDFException") {
    return "PDF 文件损坏或格式无效，仍可下载原件检查。"
  }
  return isOfficePreview
    ? "无法加载办公文档预览，请重试或下载原件。"
    : "无法加载 PDF 文档，请重试或下载原件。"
}
