import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, test, vi } from "vitest"
import {
  formatLocatorLabel,
  getIndexActionLabel,
  getIndexStatusLabel,
  isIndexableSource,
  isIndexableSourceKind,
  isUnsupportedLegacyOfficeSource,
  normalizeIndexStatus,
  splitPhysicalLines,
  validateAssetCitationTarget,
  validateDocxCitationTarget,
  validatePdfCitationTarget,
  validateTextCitationTarget,
} from "./formatters"
import { SourceReader, SourcesPanel } from "./index"
import {
  beginSourcesListFetch,
  clearAllSourceCache,
  getCachedSources,
  removeCachedSource,
  setCachedSources,
  subscribeSourcesCache,
} from "./sourceCache"
import {
  deleteSource,
  indexSource,
  sourceAssetUrl,
  sourceIndexUrl,
  sourceUrl,
  WorkspaceRequestError,
} from "./sourcesApi"
import type { SourceItem } from "./types"

function makeSource(overrides: Partial<SourceItem> = {}): SourceItem {
  return {
    id: "src-1",
    notebook_id: "nb-1",
    filename: "数据清洗.pdf",
    mime: "application/pdf",
    size: 4096,
    sha256: "abc123",
    created_at: "2026-11-25T10:00:00Z",
    version: 1,
    index_status: "not_indexed",
    kind: "pdf",
    ...overrides,
  }
}

afterEach(() => {
  clearAllSourceCache()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("source indexing helpers and API", () => {
  test("classifies indexable kinds, status labels, and action labels", () => {
    expect(isIndexableSourceKind("pdf")).toBe(true)
    expect(isIndexableSourceKind("markdown")).toBe(true)
    expect(isIndexableSourceKind("text")).toBe(true)
    expect(isIndexableSourceKind("image")).toBe(true)
    expect(isIndexableSourceKind("spreadsheet")).toBe(true)
    expect(isIndexableSourceKind("document")).toBe(false)
    expect(isIndexableSourceKind("presentation")).toBe(false)

    expect(normalizeIndexStatus("ready", "pdf")).toBe("ready")
    expect(normalizeIndexStatus("indexing", "pdf")).toBe("indexing")
    expect(normalizeIndexStatus("queued", "text")).toBe("indexing")
    expect(normalizeIndexStatus("no_text", "pdf")).toBe("no_text")
    expect(normalizeIndexStatus("failed", "text")).toBe("failed")
    expect(normalizeIndexStatus("ready", "image")).toBe("ready")
    expect(normalizeIndexStatus("ready", "document", "legacy.doc")).toBe("ready")
    expect(normalizeIndexStatus("ready", "document", "unknown.bin")).toBe("unsupported")

    expect(getIndexStatusLabel("not_indexed")).toBe("未索引")
    expect(getIndexStatusLabel("indexing")).toBe("索引中")
    expect(getIndexStatusLabel("ready")).toBe("可检索")
    expect(getIndexStatusLabel("no_text")).toBe("无文本")
    expect(getIndexStatusLabel("failed")).toBe("失败")

    expect(getIndexActionLabel("not_indexed")).toBe("索引")
    expect(getIndexActionLabel("ready")).toBe("重索引")
    expect(getIndexActionLabel("no_text")).toBe("重索引")
    expect(getIndexActionLabel("failed")).toBe("重试")
    expect(getIndexActionLabel("indexing")).toBe("索引中")
  })

  test("indexSource posts with workspace header, empty body, and parses structured errors", async () => {
    const readySource = makeSource({ index_status: "ready" })
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(readySource), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: { code: "index_busy", message: "当前索引任务较多，请稍后重试。" },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify(makeSource({ notebook_id: "nb-other", index_status: "ready" })),
          { status: 200 },
        ),
      )
    vi.stubGlobal("fetch", fetchMock)

    expect(sourceIndexUrl("nb 1", "src/1")).toBe(
      "/api/v1/notebooks/nb%201/sources/src%2F1/index",
    )

    const result = await indexSource("nb-1", "src-1")
    expect(result).toEqual(readySource)
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/notebooks/nb-1/sources/src-1/index",
      expect.objectContaining({
        method: "POST",
        headers: { "X-ExamNotebook-Action": "workspace" },
        credentials: "same-origin",
      }),
    )
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit
    expect(init.body).toBeUndefined()

    await expect(indexSource("nb-1", "src-1")).rejects.toMatchObject({
      status: 409,
      code: "index_busy",
      message: "当前索引任务较多，请稍后重试。",
    })

    await expect(indexSource("nb-1", "src-1")).rejects.toBeInstanceOf(
      WorkspaceRequestError,
    )
  })

  test("deleteSource sends DELETE with workspace header and removeCachedSource prevents stale resurrection", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: { code: "source_in_use", message: "资料文件正被占用，请稍后重试删除。" },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      )
    vi.stubGlobal("fetch", fetchMock)

    expect(sourceUrl("nb 1", "src/1")).toBe(
      "/api/v1/notebooks/nb%201/sources/src%2F1",
    )

    await expect(deleteSource("nb-1", "src-1")).resolves.toBeUndefined()
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/notebooks/nb-1/sources/src-1",
      expect.objectContaining({
        method: "DELETE",
        headers: { "X-ExamNotebook-Action": "workspace" },
        credentials: "same-origin",
      }),
    )

    await expect(deleteSource("nb-1", "src-1")).rejects.toMatchObject({
      status: 409,
      code: "source_in_use",
    })

    const listener = vi.fn()
    const unsub = subscribeSourcesCache("nb-1", listener)
    const srcA = makeSource({ id: "a", filename: "a.pdf" })
    const srcB = makeSource({ id: "b", filename: "b.txt", kind: "text" })
    setCachedSources("nb-1", [srcA, srcB])
    const staleSnapshot = beginSourcesListFetch()
    const afterRemove = removeCachedSource("nb-1", "a")
    expect(afterRemove.map((s) => s.id)).toEqual(["b"])
    // Stale snapshot started before deletion must not resurrect deleted item
    setCachedSources("nb-1", [srcA, srcB], { snapshotVersion: staleSnapshot })
    expect(getCachedSources("nb-1")?.map((s) => s.id)).toEqual(["b"])
    expect(listener).toHaveBeenCalledTimes(2)
    unsub()
  })
})

describe("physical line splitting and citation target validation", () => {
  test("splits LF, CRLF, and CR physical lines identically to Python splitlines", () => {
    expect(splitPhysicalLines("")).toEqual([])
    expect(splitPhysicalLines("\uFEFF第一行\r\n第二行\r第三行\n第四行\r\n")).toEqual([
      "第一行",
      "第二行",
      "第三行",
      "第四行",
    ])
    expect(splitPhysicalLines("首行\n\n第三行\n")).toEqual(["首行", "", "第三行"])
    expect(splitPhysicalLines("\n")).toEqual([""])
  })

  test("validates PDF and text citation version, kind, and bounds", () => {
    expect(formatLocatorLabel({ kind: "pdf", page: 2 })).toBe("第 2 页")
    expect(
      formatLocatorLabel({ kind: "text", line_start: 3, line_end: 3 }),
    ).toBe("第 3 行")
    expect(
      formatLocatorLabel({ kind: "text", line_start: 3, line_end: 5 }),
    ).toBe("第 3–5 行")

    expect(
      validatePdfCitationTarget({
        sourceVersion: 1,
        targetVersion: 1,
        locator: { kind: "pdf", page: 3 },
        numPages: 4,
      }),
    ).toEqual({ ok: true, page: 3 })

    expect(
      validatePdfCitationTarget({
        sourceVersion: 2,
        targetVersion: 1,
        locator: { kind: "pdf", page: 2 },
        numPages: 4,
      }).ok,
    ).toBe(false)

    expect(
      validatePdfCitationTarget({
        sourceVersion: 1,
        targetVersion: 1,
        locator: { kind: "pdf", page: 5 },
        numPages: 4,
      }).ok,
    ).toBe(false)

    expect(
      validateTextCitationTarget({
        sourceVersion: 1,
        targetVersion: 1,
        locator: { kind: "text", line_start: 2, line_end: 4 },
        totalLines: 10,
      }),
    ).toEqual({ ok: true, lineStart: 2, lineEnd: 4 })

    expect(
      validateTextCitationTarget({
        sourceVersion: 1,
        targetVersion: 1,
        locator: { kind: "text", line_start: 8, line_end: 12 },
        totalLines: 10,
      }).ok,
    ).toBe(false)

    expect(
      validateTextCitationTarget({
        sourceVersion: 1,
        targetVersion: 1,
        locator: { kind: "pdf", page: 1 },
        totalLines: 10,
      }).ok,
    ).toBe(false)
  })
})

describe("SourcesPanel and SourceReader Phase 2 SSR states", () => {
  test("renders useful index status and separate index action column for supported files only", () => {
    setCachedSources("nb-1", [
      makeSource({
        id: "pdf-1",
        filename: "数据清洗.pdf",
        kind: "pdf",
        index_status: "ready",
      }),
      makeSource({
        id: "md-1",
        filename: "表格处理.md",
        kind: "markdown",
        index_status: "failed",
      }),
      makeSource({
        id: "doc-1",
        filename: "unknown.bin",
        kind: "document",
        index_status: "unsupported",
      }),
    ])

    const html = renderToStaticMarkup(
      createElement(SourcesPanel, {
        notebookId: "nb-1",
        selectedId: "pdf-1",
        onSelect: () => {},
      }),
    )

    expect(html).toContain("可检索")
    expect(html).toContain("失败")
    expect(html).toContain('aria-label="数据清洗.pdf 索引操作"')
    expect(html).toContain('aria-label="表格处理.md 索引操作"')
    expect(html).toContain('title="重新索引 数据清洗.pdf')
    expect(html).toContain('title="重试索引 表格处理.md')
    expect(html).toContain('aria-label="删除 数据清洗.pdf"')
    expect(html).toContain('aria-label="删除 表格处理.md"')
    expect(html).toContain('aria-label="删除 unknown.bin"')
    expect(html).not.toContain("unknown.bin 索引操作")
    // Ensure index and delete buttons live in sn-sources-index-col outside <ul aria-label="来源文件列表">
    const ulMatch = html.match(/<ul[^>]*aria-label="来源文件列表"[^>]*>([\s\S]*?)<\/ul>/)
    expect(ulMatch).toBeTruthy()
    expect(ulMatch![1]).not.toContain("sn-sources-index-btn")
    expect(ulMatch![1]).not.toContain("sn-sources-delete-btn")
  })

  test("renders background indexing status with disabled action button", () => {
    setCachedSources("nb-1", [
      makeSource({
        id: "pdf-bg",
        filename: "自动索引讲义.pdf",
        kind: "pdf",
        index_status: "indexing",
      }),
    ])

    const html = renderToStaticMarkup(
      createElement(SourcesPanel, {
        notebookId: "nb-1",
        selectedId: "pdf-bg",
        onSelect: () => {},
      }),
    )

    expect(html).toContain('data-index-status="indexing"')
    expect(html).toContain("索引中")
    expect(html).toContain("disabled")
    expect(html).toContain('aria-label="删除 自动索引讲义.pdf"')
  })

  test("SourceReader preserves historical excerpt when citation source is unavailable or version mismatches", () => {
    setCachedSources("nb-1", [
      makeSource({
        id: "src-v2",
        filename: "讲义.pdf",
        kind: "pdf",
        version: 2,
      }),
    ])
    const missingHtml = renderToStaticMarkup(
      createElement(SourceReader, {
        notebookId: "nb-1",
        sourceId: "missing-src",
        citationNavigation: {
          sourceId: "missing-src",
          sourceVersion: 1,
          locator: { kind: "pdf", page: 2 },
          navigationId: 1,
          filename: "已删除讲义.pdf",
          excerpt: "均衡价格由需求曲线与供给曲线的交点决定。",
          citationId: "S1",
        },
      }),
    )
    expect(missingHtml).toContain("原文位置不可用")
    expect(missingHtml).toContain("已删除讲义.pdf")
    expect(missingHtml).toContain("第 2 页")
    expect(missingHtml).toContain("均衡价格由需求曲线与供给曲线的交点决定。")
  })

  test("supports full MinerU & Office indexable formats including .doc/.ppt/.epub and validates multimodal locators", () => {
    expect(isIndexableSource({ kind: "document", filename: "讲义.docx" })).toBe(true)
    expect(isIndexableSource({ kind: "presentation", filename: "课件.pptx" })).toBe(true)
    expect(isIndexableSource({ kind: "document", filename: "旧讲义.doc" })).toBe(true)
    expect(isIndexableSource({ kind: "presentation", filename: "旧课件.ppt" })).toBe(true)
    expect(isIndexableSource({ kind: "presentation", filename: "演示.ppsx" })).toBe(true)
    expect(isIndexableSource({ kind: "document", filename: "教材.epub" })).toBe(true)
    expect(isUnsupportedLegacyOfficeSource({ kind: "document", filename: "旧讲义.doc" })).toBe(false)
    expect(isUnsupportedLegacyOfficeSource({ kind: "presentation", filename: "旧课件.ppt" })).toBe(false)
    expect(isUnsupportedLegacyOfficeSource({ kind: "document", filename: "讲义.docx" })).toBe(false)

    expect(normalizeIndexStatus("ready", "document", "讲义.docx")).toBe("ready")
    expect(normalizeIndexStatus("not_indexed", "presentation", "课件.pptx")).toBe("not_indexed")
    expect(normalizeIndexStatus("ready", "document", "旧讲义.doc")).toBe("ready")
    expect(normalizeIndexStatus("ready", "presentation", "旧课件.ppt")).toBe("ready")

    expect(
      formatLocatorLabel({
        kind: "slide",
        slide: 2,
        object_kind: "chart",
        object_label: "季度营收",
      }),
    ).toBe("第 2 页幻灯片 · 图表")
    expect(
      formatLocatorLabel({
        kind: "docx",
        block_index: 4,
        object_kind: "image",
        object_label: "图 1",
        asset_id: "docx_b4_i1_abcdef012345",
      }),
    ).toBe("文档第 4 处 · 图片")

    expect(
      validatePdfCitationTarget({
        sourceVersion: 1,
        targetVersion: 1,
        sourceKind: "presentation",
        locator: { kind: "slide", slide: 2, object_kind: "chart" },
        numPages: 3,
      }),
    ).toEqual({ ok: true, page: 2 })

    expect(
      validateDocxCitationTarget({
        sourceVersion: 1,
        targetVersion: 1,
        locator: { kind: "docx", block_index: 3, object_kind: "paragraph", object_label: "第一章" },
      }),
    ).toEqual({
      ok: true,
      blockIndex: 3,
      objectKind: "paragraph",
      objectLabel: "第一章",
      assetId: null,
    })

    expect(
      validateAssetCitationTarget({
        sourceKind: "document",
        sourceVersion: 1,
        targetVersion: 1,
        locator: {
          kind: "docx",
          block_index: 4,
          object_kind: "image",
          object_label: "图 1：残差诊断",
          asset_id: "docx_b4_i1_abcdef012345",
        },
      }),
    ).toEqual({
      ok: true,
      assetId: "docx_b4_i1_abcdef012345",
      label: "图 1：残差诊断",
      slideNumber: null,
      blockIndex: 4,
    })

    expect(
      validateAssetCitationTarget({
        sourceKind: "document",
        sourceVersion: 2,
        targetVersion: 1,
        locator: {
          kind: "docx",
          block_index: 4,
          object_kind: "image",
          asset_id: "docx_b4_i1_abcdef012345",
        },
      }).ok,
    ).toBe(false)

    expect(sourceAssetUrl("nb 1", "src 1", "docx_b4_i1_abcdef012345", 2)).toBe(
      "/api/v1/notebooks/nb%201/sources/src%201/assets/docx_b4_i1_abcdef012345?version=2",
    )
  })

  test("SourcesPanel exposes index actions for both modern .docx/.pptx and legacy .doc/.ppt", () => {
    setCachedSources("nb-1", [
      makeSource({
        id: "docx-1",
        filename: "课程报告.docx",
        kind: "document",
        mime: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        index_status: "ready",
      }),
      makeSource({
        id: "pptx-1",
        filename: "实验课件.pptx",
        kind: "presentation",
        mime: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        index_status: "not_indexed",
      }),
      makeSource({
        id: "doc-old",
        filename: "历史讲义.doc",
        kind: "document",
        mime: "application/msword",
        index_status: "not_indexed",
      }),
      makeSource({
        id: "ppt-old",
        filename: "历史演示.ppt",
        kind: "presentation",
        mime: "application/vnd.ms-powerpoint",
        index_status: "not_indexed",
      }),
    ])

    const html = renderToStaticMarkup(
      createElement(SourcesPanel, {
        notebookId: "nb-1",
        selectedId: "docx-1",
        onSelect: () => {},
      }),
    )

    expect(html).toContain('aria-label="课程报告.docx 索引操作"')
    expect(html).toContain('aria-label="实验课件.pptx 索引操作"')
    expect(html).toContain('aria-label="历史讲义.doc 索引操作"')
    expect(html).toContain('aria-label="历史演示.ppt 索引操作"')
  })

  test("SourceReader renders protected embedded image evidence view for DOCX/PPTX citations and guards version mismatch", () => {
    setCachedSources("nb-1", [
      makeSource({
        id: "docx-1",
        filename: "课程报告.docx",
        kind: "document",
        mime: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        version: 1,
        index_status: "ready",
      }),
    ])

    const evidenceHtml = renderToStaticMarkup(
      createElement(SourceReader, {
        notebookId: "nb-1",
        sourceId: "docx-1",
        citationNavigation: {
          sourceId: "docx-1",
          sourceVersion: 1,
          locator: {
            kind: "docx",
            block_index: 4,
            object_kind: "image",
            object_label: "图 1：回归残差诊断",
            asset_id: "docx_b4_i1_abcdef012345",
          },
          navigationId: 7,
          filename: "课程报告.docx",
          excerpt: "[内嵌图片] 图 1：回归残差诊断\n样本量 360",
          citationId: "S1",
        },
      }),
    )

    expect(evidenceHtml).toContain('data-testid="reader-evidence-image"')
    expect(evidenceHtml).toContain(
      "/api/v1/notebooks/nb-1/sources/docx-1/assets/docx_b4_i1_abcdef012345?version=1",
    )
    expect(evidenceHtml).toContain("未猜测页码")
    expect(evidenceHtml).toContain("图 1：回归残差诊断")
    expect(evidenceHtml).toContain("文档预览")

    const mismatchHtml = renderToStaticMarkup(
      createElement(SourceReader, {
        notebookId: "nb-1",
        sourceId: "docx-1",
        citationNavigation: {
          sourceId: "docx-1",
          sourceVersion: 2,
          locator: {
            kind: "docx",
            block_index: 4,
            object_kind: "image",
            asset_id: "docx_b4_i1_abcdef012345",
          },
          navigationId: 8,
          filename: "课程报告.docx",
          excerpt: "旧版摘录内容",
          citationId: "S1",
        },
      }),
    )

    expect(mismatchHtml).toContain("原文位置不可用")
    expect(mismatchHtml).toContain("旧版摘录内容")
    expect(mismatchHtml).not.toContain('data-testid="reader-evidence-image"')
  })
})
