import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, test, vi } from "vitest"
import {
  beginSourcesListFetch,
  clearAllSourceCache,
  notifyVaultChange,
  notifyCourseMountChange,
  findCachedSource,
  getCachedSources,
  setCachedSources,
  subscribeSourcesCache,
  upsertCachedSource,
} from "./sourceCache"
import {
  columnIndexToName,
  formatFileSize,
  stripUtf8Bom,
} from "./formatters"
import { MarkdownViewer } from "./MarkdownViewer"
import { SourceReader, SourcesPanel } from "./index"
import {
  WorkspaceRequestError,
  fetchSourceCells,
  fetchSourceSheets,
  fetchSourceText,
  listSources,
  sourceCellsUrl,
  sourceFileUrl,
  sourcePreviewPdfUrl,
  uploadSource,
} from "./sourcesApi"
import type { SourceItem } from "./types"

function makeSource(overrides: Partial<SourceItem> = {}): SourceItem {
  return {
    id: "src-1",
    notebook_id: "nb-1",
    filename: "lecture.pdf",
    mime: "application/pdf",
    size: 2048,
    sha256: "abc",
    created_at: "2026-11-24T10:00:00Z",
    version: 1,
    index_status: "not_indexed",
    kind: "pdf",
    ...overrides,
  }
}

afterEach(() => {
  clearAllSourceCache()
  vi.unstubAllGlobals()
})

test("detaching one vault preserves other sources and rejects a late pre-detach list", () => {
  const link = { vault_name: "合成", rel_path: "a.md", obsidian_uri: "", vault_id: "v1" }
  const detached = makeSource({ obsidian_link: link })
  const kept = makeSource({ id: "kept", obsidian_link: { ...link, vault_id: "v2" } })
  setCachedSources("nb-1", [detached, kept])
  const snapshotVersion = beginSourcesListFetch()
  const uploaded = makeSource({ id: "upload" })
  upsertCachedSource("nb-1", uploaded)
  notifyVaultChange("v1")
  expect(findCachedSource("nb-1", detached.id)).toBeUndefined()
  setCachedSources("nb-1", [detached, kept], { snapshotVersion })
  expect(getCachedSources("nb-1")?.map((item) => item.id).sort()).toEqual(["kept", "upload"])
})

test("a course switching vaults only drops that course's old readers and stale responses", () => {
  const link = { vault_name: "合成", rel_path: "a.md", obsidian_uri: "", vault_id: "v1" }
  const detached = makeSource({ obsidian_link: link })
  const other = makeSource({ notebook_id: "nb-2", obsidian_link: link })
  const local = makeSource({ id: "local" })
  setCachedSources("nb-1", [detached, local])
  setCachedSources("nb-2", [other])
  const oldRequest = beginSourcesListFetch()
  notifyCourseMountChange("nb-1", "v1")
  setCachedSources("nb-1", [detached], { snapshotVersion: oldRequest })
  expect(getCachedSources("nb-1")).toEqual([local])
  expect(getCachedSources("nb-2")).toEqual([other])
})

describe("formatters", () => {
  test("columnIndexToName converts 0-based indices to spreadsheet letters", () => {
    expect(columnIndexToName(0)).toBe("A")
    expect(columnIndexToName(25)).toBe("Z")
    expect(columnIndexToName(26)).toBe("AA")
    expect(columnIndexToName(51)).toBe("AZ")
  })

  test("formatFileSize and stripUtf8Bom handle edge cases", () => {
    expect(formatFileSize(0)).toBe("0 B")
    expect(formatFileSize(1536)).toBe("1.5 KB")
    expect(formatFileSize(2 * 1024 * 1024)).toBe("2.0 MB")
    expect(stripUtf8Bom("\uFEFF第一行")).toBe("第一行")
    expect(stripUtf8Bom("plain")).toBe("plain")
  })
})

describe("sourceCache isolation and ordering", () => {
  test("scopes items by notebook_id and orders by created_at desc, id desc", () => {
    const listener = vi.fn()
    const unsubscribe = subscribeSourcesCache("nb-1", listener)

    setCachedSources("nb-1", [
      makeSource({ id: "a", created_at: "2026-11-24T09:00:00Z" }),
      makeSource({ id: "b", created_at: "2026-11-24T09:00:00Z" }),
      makeSource({ id: "c", created_at: "2026-11-24T11:00:00Z" }),
      makeSource({ id: "other", notebook_id: "nb-2" }),
    ])

    expect(listener).toHaveBeenCalledTimes(1)
    expect(getCachedSources("nb-1")?.map((s) => s.id)).toEqual(["c", "b", "a"])
    expect(findCachedSource("nb-1", "other")).toBeUndefined()
    expect(findCachedSource("nb-2", "c")).toBeUndefined()

    upsertCachedSource(
      "nb-1",
      makeSource({ id: "d", created_at: "2026-11-24T12:00:00Z" }),
    )
    expect(getCachedSources("nb-1")?.map((s) => s.id)).toEqual([
      "d",
      "c",
      "b",
      "a",
    ])
    unsubscribe()
  })
})

describe("sourcesApi contract", () => {
  test("builds bounded cell query URLs and download URLs", () => {
    expect(sourceFileUrl("nb 1", "src/1", false)).toBe(
      "/api/v1/notebooks/nb%201/sources/src%2F1/file",
    )
    expect(sourceFileUrl("nb-1", "src-1", true)).toBe(
      "/api/v1/notebooks/nb-1/sources/src-1/file?download=1",
    )
    expect(sourcePreviewPdfUrl("nb-1", "src-1")).toBe(
      "/api/v1/notebooks/nb-1/sources/src-1/preview.pdf",
    )
    expect(
      sourceCellsUrl("nb-1", "src-1", {
        sheet: -2,
        row: -1,
        column: 3,
        rows: 999,
        columns: 200,
      }),
    ).toBe(
      "/api/v1/notebooks/nb-1/sources/src-1/cells?sheet=0&row=0&column=3&rows=200&columns=50",
    )
  })

  test("uploadSource sends workspace header and surfaces backend JSON error", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: { code: "duplicate", message: "本课程已存在相同文件" },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      ),
    )
    vi.stubGlobal("fetch", fetchMock)

    const file = new File(["hello"], "notes.txt", { type: "text/plain" })
    await expect(uploadSource("nb-1", file)).rejects.toMatchObject({
      name: "WorkspaceRequestError",
      status: 409,
      code: "duplicate",
      message: "本课程已存在相同文件",
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe("/api/v1/notebooks/nb-1/sources")
    expect(init.method).toBe("POST")
    expect(init.headers).toEqual({ "X-ExamNotebook-Action": "workspace" })
    expect(init.body).toBeInstanceOf(FormData)
    expect((init.body as FormData).get("file")).toBe(file)
  })

  test("listSources, fetchSourceText, fetchSourceSheets, fetchSourceCells follow contract", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify([
            makeSource({ id: "s1", notebook_id: "nb-1" }),
            makeSource({ id: "s2", notebook_id: "nb-other" }),
          ]),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(new Response("\uFEFF# 标题\n正文", { status: 200 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ sheets: [{ name: "数据" }] }), {
          status: 200,
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            rows: [["指标", 42, true, null]],
            has_more_rows: true,
            has_more_columns: false,
          }),
          { status: 200 },
        ),
      )
    vi.stubGlobal("fetch", fetchMock)

    const listed = await listSources("nb-1")
    expect(listed.map((i) => i.id)).toEqual(["s1"])

    const text = await fetchSourceText("nb-1", "s1")
    expect(text).toBe("# 标题\n正文")

    const sheets = await fetchSourceSheets("nb-1", "s1")
    expect(sheets).toEqual({ sheets: [{ name: "数据" }] })

    const cells = await fetchSourceCells("nb-1", "s1", {
      sheet: 0,
      row: 0,
      column: 0,
    })
    expect(cells.has_more_rows).toBe(true)
    expect(cells.rows[0]).toEqual(["指标", 42, true, null])
  })

  test("handles 503 error payload via WorkspaceRequestError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            detail: { code: "preview_unavailable", message: "未检测到 LibreOffice" },
          }),
          { status: 503 },
        ),
      ),
    )

    await expect(fetchSourceSheets("nb-1", "s1")).rejects.toBeInstanceOf(
      WorkspaceRequestError,
    )
  })
})

describe("safe rendering & component smoke", () => {
  test("MarkdownViewer blocks raw HTML, scripts, iframes, images and remote links", () => {
    const html = renderToStaticMarkup(
      createElement(MarkdownViewer, {
        content: [
          "# 宏观经济学",
          "",
          "正常段落，[外部链接](https://example.invalid/evil) 和裸链 https://example.invalid/raw 。",
          "",
          "![远程图片](https://example.invalid/pic.png)",
          "",
          "<iframe src='https://example.invalid'></iframe>",
          "<script>window.__xss = 1</script>",
          "",
          "| 变量 | 值 |",
          "| --- | --- |",
          "| Y | 100 |",
        ].join("\n"),
      }),
    )

    expect(html).toContain("宏观经济学")
    expect(html).toContain("外部链接")
    expect(html).toContain("<table>")
    expect(html).not.toContain("<iframe")
    expect(html).not.toContain("<script")
    expect(html).not.toContain("<img")
    expect(html).not.toContain("<a ")
    expect(html).not.toContain("href=")
  })

  test("SourcesPanel and SourceReader render empty and cached states cleanly", () => {
    const emptyReader = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: null }),
    )
    expect(emptyReader).toContain("选择一份资料开始阅读")

    setCachedSources("nb-1", [
      makeSource({
        id: "doc-1",
        notebook_id: "nb-1",
        filename: "讲义.md",
        kind: "markdown",
      }),
    ])
    const panelHtml = renderToStaticMarkup(
      createElement(SourcesPanel, {
        notebookId: "nb-1",
        selectedId: "doc-1",
        onSelect: () => {},
      }),
    )
    expect(panelHtml).toContain("讲义.md")
    expect(panelHtml).toContain("导入资料")

    const readerHtml = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "doc-1" }),
    )
    expect(readerHtml).toContain("讲义.md")
    expect(readerHtml).toContain("下载原件")
    expect(readerHtml).toContain("/api/v1/notebooks/nb-1/sources/doc-1/file?download=1")
  })

  test("Image reader renders zoom, fit-to-pane, and 100% controls", () => {
    setCachedSources("nb-1", [
      makeSource({
        id: "img-1",
        notebook_id: "nb-1",
        filename: "chart.webp",
        mime: "image/webp",
        kind: "image",
      }),
    ])
    const html = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "img-1" }),
    )
    expect(html).toContain('role="toolbar"')
    expect(html).toContain("缩小")
    expect(html).toContain("放大")
    expect(html).toContain("适应窗口")
    expect(html).toContain("100%")
    expect(html).toContain("/api/v1/notebooks/nb-1/sources/img-1/file")
  })

  test("TextContentViewer bounds Markdown (2 MiB) and TXT (8 MiB) preview without fetching", () => {
    const fetchSpy = vi.fn()
    vi.stubGlobal("fetch", fetchSpy)

    const twoMiB = 2 * 1024 * 1024
    const eightMiB = 8 * 1024 * 1024
    setCachedSources("nb-1", [
      makeSource({
        id: "md-over",
        notebook_id: "nb-1",
        filename: "huge.md",
        mime: "text/markdown",
        size: twoMiB + 1,
        kind: "markdown",
      }),
      makeSource({
        id: "txt-over",
        notebook_id: "nb-1",
        filename: "huge.txt",
        mime: "text/plain",
        size: eightMiB + 1,
        kind: "text",
      }),
      makeSource({
        id: "md-edge",
        notebook_id: "nb-1",
        filename: "edge.md",
        mime: "text/markdown",
        size: twoMiB,
        kind: "markdown",
      }),
      makeSource({
        id: "txt-edge",
        notebook_id: "nb-1",
        filename: "edge.txt",
        mime: "text/plain",
        size: eightMiB,
        kind: "text",
      }),
    ])

    const mdOverHtml = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "md-over" }),
    )
    expect(mdOverHtml).toContain("超出页面预览上限（2 MiB）")
    expect(mdOverHtml).toContain("下载原件")
    expect(mdOverHtml).toContain("/api/v1/notebooks/nb-1/sources/md-over/file?download=1")
    expect(mdOverHtml).not.toContain("正在读取文件内容")

    const txtOverHtml = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "txt-over" }),
    )
    expect(txtOverHtml).toContain("超出页面预览上限（8 MiB）")
    expect(txtOverHtml).toContain("下载原件")
    expect(txtOverHtml).not.toContain("正在读取文件内容")

    const mdEdgeHtml = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "md-edge" }),
    )
    expect(mdEdgeHtml).toContain("正在读取文件内容")

    const txtEdgeHtml = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "txt-edge" }),
    )
    expect(txtEdgeHtml).toContain("正在读取文件内容")

    expect(fetchSpy).not.toHaveBeenCalled()
  })

  test("Course switch does not reuse cached metadata from another notebook", () => {
    setCachedSources("nb-1", [
      makeSource({
        id: "shared-id",
        notebook_id: "nb-1",
        filename: "course-1-secret.txt",
        kind: "text",
      }),
    ])
    const nb1Html = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-1", sourceId: "shared-id" }),
    )
    expect(nb1Html).toContain("course-1-secret.txt")

    const nb2Html = renderToStaticMarkup(
      createElement(SourceReader, { notebookId: "nb-2", sourceId: "shared-id" }),
    )
    expect(nb2Html).not.toContain("course-1-secret.txt")
    expect(nb2Html).toContain("正在读取资料信息")
  })
})
