import { afterEach, describe, expect, test, vi } from "vitest"
import {
  buildPdfPreviewHeaders,
  formatPdfPreviewError,
  hasPdfHeaderSignature,
  openPdfPreviewSource,
  parseContentRange,
  PDF_PREVIEW_HEADER_NAME,
  PDF_PREVIEW_HEADER_VALUE,
  PDF_PREVIEW_MIME,
  PdfPreviewTransportError,
  type PdfLoadProgress,
} from "./pdfTransport"
import { sourcePreviewPdfUrl, sourcePreviewStreamUrl } from "./sourcesApi"

function makeFakePdfBytes(totalLength: number): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(new ArrayBuffer(totalLength))
  const header = new TextEncoder().encode("%PDF-1.7\n")
  const footer = new TextEncoder().encode("\n%%EOF\n")
  bytes.set(header, 0)
  for (let i = header.length; i < totalLength - footer.length; i += 1) {
    bytes[i] = 0x41 + (i % 26)
  }
  bytes.set(footer, Math.max(header.length, totalLength - footer.length))
  return bytes
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("pdfTransport header negotiation, range streaming, progress, and errors", () => {
  test("parses Content-Range, validates %PDF- signature, and builds preview URLs", () => {
    expect(parseContentRange("bytes 0-65535/200000")).toEqual({
      start: 0,
      end: 65535,
      total: 200000,
    })
    expect(parseContentRange("bytes */0")).toBeNull()
    expect(parseContentRange("bytes 50-10/100")).toBeNull()
    expect(parseContentRange(null)).toBeNull()

    expect(hasPdfHeaderSignature(makeFakePdfBytes(128))).toBe(true)
    expect(
      hasPdfHeaderSignature(new TextEncoder().encode("<html>intercepted</html>")),
    ).toBe(false)
    expect(hasPdfHeaderSignature(new Uint8Array(0))).toBe(false)

    expect(buildPdfPreviewHeaders({ start: 0, endInclusive: 1023 })).toEqual({
      [PDF_PREVIEW_HEADER_NAME]: PDF_PREVIEW_HEADER_VALUE,
      Accept: PDF_PREVIEW_MIME,
      Range: "bytes=0-1023",
    })
    expect(PDF_PREVIEW_MIME.toLowerCase()).not.toContain("pdf")

    expect(sourcePreviewPdfUrl("nb-1", "src-1")).toBe(
      "/api/v1/notebooks/nb-1/sources/src-1/preview.pdf",
    )
    expect(sourcePreviewStreamUrl("nb-1", "src-1")).toBe(
      "/api/v1/notebooks/nb-1/sources/src-1/preview",
    )
  })

  test("loads small PDF in one 206 round-trip with canvas header and reports 100% progress", async () => {
    const pdf = makeFakePdfBytes(2048)
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(pdf, {
        status: 206,
        headers: {
          "Content-Type": PDF_PREVIEW_MIME,
          "Content-Range": `bytes 0-${pdf.byteLength - 1}/${pdf.byteLength}`,
          "Content-Length": String(pdf.byteLength),
          "Accept-Ranges": "bytes",
        },
      }),
    )
    vi.stubGlobal("fetch", fetchMock)

    const progressEvents: PdfLoadProgress[] = []
    const opened = await openPdfPreviewSource({
      url: "/api/v1/notebooks/nb-1/sources/src-1/file",
      onProgress: (p) => progressEvents.push(p),
    })

    expect(opened.mode).toBe("inline")
    if (opened.mode === "inline") {
      expect(opened.totalBytes).toBe(2048)
      expect(opened.data.byteLength).toBe(2048)
    }
    expect(progressEvents.at(-1)).toEqual({
      loaded: 2048,
      total: 2048,
      percent: 100,
    })

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    const sentHeaders = init.headers as Record<string, string>
    expect(sentHeaders[PDF_PREVIEW_HEADER_NAME]).toBe(PDF_PREVIEW_HEADER_VALUE)
    expect(sentHeaders.Range).toBe("bytes=0-65535")
  })

  test("opens large PDF in range mode and streams subsequent ranges with merged progress", async () => {
    const total = 48 * 1024
    const chunkSize = 16 * 1024
    const fullPdf = makeFakePdfBytes(total)

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (_url, init) => {
      const headers = init?.headers as Record<string, string>
      expect(headers[PDF_PREVIEW_HEADER_NAME]).toBe(PDF_PREVIEW_HEADER_VALUE)
      const rangeHeader = headers.Range ?? ""
      const match = /^bytes=(\d+)-(\d+)$/.exec(rangeHeader)
      expect(match).toBeTruthy()
      const start = Number.parseInt(match![1], 10)
      const end = Math.min(Number.parseInt(match![2], 10), total - 1)
      const slice = fullPdf.slice(start, end + 1)
      return new Response(slice, {
        status: 206,
        headers: {
          "Content-Type": PDF_PREVIEW_MIME,
          "Content-Range": `bytes ${start}-${end}/${total}`,
          "Content-Length": String(slice.byteLength),
        },
      })
    })
    vi.stubGlobal("fetch", fetchMock)

    const progressEvents: PdfLoadProgress[] = []
    const opened = await openPdfPreviewSource({
      url: "/api/v1/notebooks/nb-1/sources/src-1/preview",
      chunkSize,
      onProgress: (p) => progressEvents.push(p),
    })

    expect(opened.mode).toBe("range")
    if (opened.mode !== "range") return
    expect(opened.length).toBe(total)
    expect(opened.rangeChunkSize).toBe(chunkSize)

    const delivered: Array<{ begin: number; size: number }> = []
    opened.transport.transportReady((msg: { type: string; begin: number; chunk: Uint8Array }) => {
      if (msg.type === "range") {
        delivered.push({ begin: msg.begin, size: msg.chunk.byteLength })
      }
    })

    // Request tail chunk as PDF.js does for xref/trailer
    opened.transport.requestDataRange(32 * 1024, 48 * 1024)
    await vi.waitFor(() => expect(delivered).toHaveLength(1))
    expect(delivered[0]).toEqual({ begin: 32 * 1024, size: 16 * 1024 })
    expect(progressEvents.at(-1)?.loaded).toBe(32 * 1024)
    expect(progressEvents.at(-1)?.total).toBe(total)
    expect(progressEvents.at(-1)?.percent).toBe(67)
    opened.transport.abort()
  })

  test.each([
    [200, null, 32 * 1024],
    [206, "bytes 0-16383/32768", 16 * 1024],
    [206, "bytes 16384-32767/32768", 32],
  ])("rejects inconsistent PDF follow-up range (HTTP %i, %s)", async (status, range, size) => {
    const chunkSize = 16 * 1024
    const pdf = makeFakePdfBytes(32 * 1024)
    const fetchMock = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(pdf.slice(0, chunkSize), {
        status: 206,
        headers: { "Content-Type": PDF_PREVIEW_MIME, "Content-Range": "bytes 0-16383/32768" },
      }))
      .mockResolvedValueOnce(new Response(pdf.slice(0, size), {
        status,
        headers: range ? { "Content-Range": range } : undefined,
      }))
    vi.stubGlobal("fetch", fetchMock)
    const onFatalRangeError = vi.fn()
    const opened = await openPdfPreviewSource({ url: "/preview", chunkSize, onFatalRangeError })
    if (opened.mode !== "range") throw new Error("Expected a ranged document")
    const onRange = vi.fn()
    opened.transport.transportReady(onRange)
    opened.transport.requestDataRange(chunkSize, 2 * chunkSize)
    await vi.waitFor(() => expect(onFatalRangeError).toHaveBeenCalledOnce(), { timeout: 250 })
    expect(onRange).not.toHaveBeenCalled()
  })

  test("falls back cleanly when server returns 200 full stream and reports incremental progress", async () => {
    const fullPdf = makeFakePdfBytes(1024)
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(fullPdf.slice(0, 512))
        controller.enqueue(fullPdf.slice(512))
        controller.close()
      },
    })
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValueOnce(
        new Response(stream, {
          status: 200,
          headers: {
            "Content-Type": PDF_PREVIEW_MIME,
            "Content-Length": String(fullPdf.byteLength),
          },
        }),
      ),
    )

    const progressEvents: PdfLoadProgress[] = []
    const opened = await openPdfPreviewSource({
      url: "/api/v1/notebooks/nb-1/sources/src-1/file",
      onProgress: (p) => progressEvents.push(p),
    })
    expect(opened.mode).toBe("inline")
    expect(progressEvents).toEqual([
      { loaded: 512, total: 1024, percent: 50 },
      { loaded: 1024, total: 1024, percent: 100 },
    ])
  })

  test("detects 204/empty/HTML interception, backend JSON HTTP errors, and mid-range failures", async () => {
    // 1. 204 No Content (download manager interception symptom)
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValueOnce(new Response(null, { status: 204 })),
    )
    await expect(
      openPdfPreviewSource({ url: "/api/v1/notebooks/nb-1/sources/s1/file" }),
    ).rejects.toMatchObject({ kind: "intercepted", status: 204 })

    // 2. 200 HTML page instead of PDF
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValueOnce(
        new Response("<html><body>Intercepted</body></html>", {
          status: 200,
          headers: { "Content-Type": "text/html" },
        }),
      ),
    )
    await expect(
      openPdfPreviewSource({ url: "/api/v1/notebooks/nb-1/sources/s1/file" }),
    ).rejects.toMatchObject({ kind: "intercepted" })

    // 3. Structured 503 JSON error from backend Office preview
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: {
              code: "converter_unavailable",
              message: "本机未找到可用的 LibreOffice 预览转换程序，原件仍可下载。",
            },
          }),
          { status: 503, headers: { "Content-Type": "application/json" } },
        ),
      ),
    )
    const err503 = await openPdfPreviewSource({
      url: "/api/v1/notebooks/nb-1/sources/s1/preview",
    }).catch((e) => e)
    expect(err503).toBeInstanceOf(PdfPreviewTransportError)
    expect(formatPdfPreviewError(err503, true)).toContain("LibreOffice")

    // 4. Mid-range failure triggers onFatalRangeError instead of hanging
    const total = 48 * 1024
    const chunkSize = 16 * 1024
    const firstSlice = makeFakePdfBytes(total).slice(0, chunkSize)
    vi.stubGlobal(
      "fetch",
      vi
        .fn<typeof fetch>()
        .mockResolvedValueOnce(
          new Response(firstSlice, {
            status: 206,
            headers: {
              "Content-Type": PDF_PREVIEW_MIME,
              "Content-Range": `bytes 0-${chunkSize - 1}/${total}`,
              "Content-Length": String(chunkSize),
            },
          }),
        )
        .mockResolvedValueOnce(new Response(null, { status: 204 })),
    )

    const fatalSpy = vi.fn()
    const opened = await openPdfPreviewSource({
      url: "/api/v1/notebooks/nb-1/sources/s1/file",
      chunkSize,
      onFatalRangeError: fatalSpy,
    })
    expect(opened.mode).toBe("range")
    if (opened.mode === "range") {
      opened.transport.transportReady(() => {})
      opened.transport.requestDataRange(chunkSize, chunkSize * 2)
      await vi.waitFor(() => expect(fatalSpy).toHaveBeenCalledTimes(1))
      expect(fatalSpy.mock.calls[0]?.[0]).toMatchObject({
        kind: "intercepted",
        status: 204,
      })
      expect(formatPdfPreviewError(fatalSpy.mock.calls[0]?.[0], false)).toContain(
        "下载原件",
      )
    }

    // 5. Stalled preview fetch times out cleanly with recoverable timeout error instead of hanging
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>().mockImplementation(
        (_url, init) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("Aborted", "AbortError"))
            })
          }),
      ),
    )
    const timeoutErr = await openPdfPreviewSource({
      url: "/api/v1/notebooks/nb-1/sources/s1/file",
      timeoutMs: 25,
    }).catch((e) => e)
    expect(timeoutErr).toMatchObject({ kind: "timeout" })
    expect(formatPdfPreviewError(timeoutErr, false)).toContain("超时")
  })

  test("automatically retries transient 503 preview_busy when maxRetries > 0", async () => {
    const pdf = makeFakePdfBytes(2048)
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: { code: "preview_busy", message: "本地预览转换队列繁忙，请稍后重试。" },
          }),
          { status: 503, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(pdf, {
          status: 206,
          headers: {
            "Content-Type": PDF_PREVIEW_MIME,
            "Content-Range": `bytes 0-${pdf.byteLength - 1}/${pdf.byteLength}`,
            "Content-Length": String(pdf.byteLength),
          },
        }),
      )
    vi.stubGlobal("fetch", fetchMock)

    const opened = await openPdfPreviewSource({
      url: "/api/v1/notebooks/nb-1/sources/s1/preview",
      maxRetries: 1,
    })
    expect(opened.mode).toBe("inline")
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
