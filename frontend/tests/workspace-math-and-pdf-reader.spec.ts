import { citationButton } from "./citation-test-utils"
import { expect, test, type Browser, type Page } from "@playwright/test"

async function buildLargeMultipagePdf(
  browser: Browser,
  title: string,
  pageCount: number,
  largeRanges = false,
): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 640, height: 480 } })
  // Keep page count and text stable. The range test also needs more than the
  // viewer's current 512 KiB first chunk, even after Chromium compresses the PDF.
  const sections = Array.from({ length: pageCount }, (_, idx) => {
    const pageNum = idx + 1
    const style = idx === 0 ? "" : ' style="break-before: page"'
    const lines = Array.from(
      { length: 45 },
      (__, row) =>
        `<p style="margin:2px 0;font-size:11px">Page ${pageNum} Row ${row + 1}: Synthetic economics note ${pageNum * 1000 + row} — demand and supply equilibrium analysis.</p>`,
    ).join("")
    const rects = Array.from({ length: 420 }, (__, r) => {
      const x = (r * 19 + pageNum * 7) % 520
      const y = (r * 11 + pageNum * 13) % 140
      const shade = (r * 37 + pageNum * 53) % 200
      return `<rect x="${x}" y="${y}" width="8" height="8" fill="rgb(${shade},${(shade + 40) % 220},${(shade + 90) % 220})" />`
    }).join("")
    return `<section${style}><h1>${title} · Page ${pageNum}</h1><svg width="540" height="150">${rects}</svg>${lines}</section>`
  }).join("")
  await fixture.setContent(sections)
  if (largeRanges) {
    await fixture.evaluate(() => {
      let seed = 7
      for (const svg of document.querySelectorAll("section svg")) {
        const canvas = document.createElement("canvas")
        canvas.width = 720
        canvas.height = 200
        canvas.style.cssText = "width:540px;height:150px"
        const ctx = canvas.getContext("2d")!
        const pixels = ctx.createImageData(canvas.width, canvas.height)
        for (let i = 0; i < pixels.data.length; i++) {
          seed = (Math.imul(1664525, seed) + 1013904223) >>> 0
          pixels.data[i] = i % 4 === 3 ? 255 : seed >>> 24
        }
        ctx.putImageData(pixels, 0, 0)
        svg.replaceWith(canvas)
      }
    })
  }
  const pdf = await fixture.pdf({ format: "A4", printBackground: true })
  await fixture.close()
  return pdf
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

test.describe("Phase 2 Round 3 A · 统一安全数学渲染、离线展示与 PDF 预览传输", () => {
  test("来源 Markdown、笔记编辑预览、分屏只读笔记与离线多出处摘录统一渲染公式并保留原文锚点", async ({
    page,
    request,
  }, testInfo) => {
    const origin = testInfo.project.use.baseURL!
    const headers = {
      Origin: origin,
      "X-ExamNotebook-Action": "workspace",
    }

    const consoleErrors: string[] = []
    const pageErrors: string[] = []
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text())
    })
    page.on("pageerror", (err) => pageErrors.push(err.message))

    // Enforce zero untrusted remote requests from rendered content (blocks any accidental remote image/script fetch)
    const untrustedRequests: string[] = []
    await page.route("**/*", (route) => {
      const reqUrl = route.request().url()
      const url = new URL(reqUrl)
      if (url.origin !== origin) {
        if (url.hostname === "local.adguard.org") {
          return route.fulfill({ status: 200, contentType: "text/plain", body: "" })
        }
        untrustedRequests.push(reqUrl)
        return route.abort()
      }
      return route.continue()
    })

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "统一数学与离线摘录验收课" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    const convRes = await request.post(`/api/v1/notebooks/${nb.id}/conversations`, {
      headers,
      data: { title: "公式与离线多出处会话" },
    })
    expect(convRes.status()).toBe(201)
    const conv = await convRes.json()

    const mathMarkdownLines = [
      "# 市场均衡公式讲义",
      "",
      "需求函数 $Q_d = 100 - 2P$，边际替代率 \\(MRS_{xy} = \\frac{MU_x}{MU_y}\\)。",
      "价格从 $10 上涨到 $20，不构成公式；行内代码 `$Q_d = Q_s$` 保持原样。",
      "",
      "$$P^* = \\frac{a - c}{b + d}$$",
      "",
      "\\[",
      "\\begin{aligned}",
      "Q_d &= 100 - 2P \\\\",
      "Q_s &= 20 + 2P",
      "\\end{aligned}",
      "\\]",
      "",
      "\\begin{align*}",
      "P_x x + P_y y &= I \\\\",
      "\\text{效用} &= U(x, y)",
      "\\end{align*}",
      "",
      "```latex",
      "$$E = mc^2$$",
      "```",
      "",
      "错误公式回退：$\\frac{1}{$",
      "![远程图片](https://example.invalid/evil.png)",
      "<script>window.__mathXss = 1</script>",
      "",
      "| 变量 | 值 |",
      "| --- | --- |",
      "| 样本 | 7 |",
    ]
    const mathMarkdown = mathMarkdownLines.join("\r\n") + "\r\n"

    const uploadMd = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "formula-notes.md",
          mimeType: "text/markdown",
          buffer: Buffer.from(mathMarkdown, "utf-8"),
        },
      },
    })
    expect(uploadMd.status()).toBe(201)
    const mdSource = await uploadMd.json()

    // Seed an offline conversation message with 5 course parts (3 Markdown + 2 extra collapsed)
    const offlineHistory = [
      {
        id: "u-offline-5",
        conversation_id: conv.id,
        position: 1,
        role: "user",
        content_json: { text: "展示均衡公式与全部出处" },
        created_at: "2026-11-27T08:00:00Z",
        status: "complete",
      },
      {
        id: "a-offline-5",
        conversation_id: conv.id,
        position: 2,
        role: "assistant",
        content_json: {
          schema_version: 2,
          mode: "mixed",
          provider: "offline",
          parts: [
            {
              origin: "course",
              markdown:
                "```text\n## 均衡定义\n需求函数 $Q_d = 100 - 2P$，价格 $10 到 $20。\n![remote](https://example.invalid/pic.png)\n<script>window.__xss1 = 1</script>\n```",
              citation_ids: ["S1", "S6", "S7"],
            },
            {
              origin: "course",
              markdown:
                "```text\n\\[\n\\begin{aligned}\nQ_d &= 100 - 2P \\\\\nQ_s &= 20 + 2P\n\\end{aligned}\n\\]\n```",
              citation_ids: ["S2"],
            },
            {
              origin: "course",
              markdown:
                "```text\n边际替代率 \\(MRS_{xy} = \\frac{MU_x}{MU_y}\\)，代码 `$x+y$` 不变。\n```",
              citation_ids: ["S3"],
            },
            {
              origin: "course",
              markdown:
                "```text\n# 非标题原文行\n<script>alert(1)</script>\n第四条补充出处：均衡价格 $P^* = 20$，成本 $10 到 $20。\n```",
              citation_ids: ["S4"],
            },
            {
              origin: "course",
              markdown:
                "```text\n第五条补充出处：供给曲线右移使 $P^*$ 下降。\n```",
              citation_ids: ["S5"],
            },
            {
              origin: "demo",
              markdown: "离线演示说明：以上仅展示命中的课程原文摘录。",
              citation_ids: [],
            },
          ],
          citations: [
            {
              citation_id: "S1",
              source_id: mdSource.id,
              source_version: 1,
              index_version: 1,
              filename: "formula-notes.md",
              locator: { kind: "text", line_start: 3, line_end: 4 },
              excerpt: "需求函数 $Q_d = 100 - 2P$，价格 $10 到 $20。",
              origin: "course",
            },
            {
              citation_id: "S2",
              source_id: mdSource.id,
              source_version: 1,
              index_version: 1,
              filename: "formula-notes.md",
              locator: { kind: "text", line_start: 8, line_end: 13 },
              excerpt: "\\[\n\\begin{aligned}\nQ_d &= 100 - 2P \\\\\nQ_s &= 20 + 2P\n\\end{aligned}\n\\]",
              origin: "course",
            },
            {
              citation_id: "S3",
              source_id: mdSource.id,
              source_version: 1,
              index_version: 1,
              filename: "formula-notes.md",
              locator: { kind: "text", line_start: 3, line_end: 3 },
              excerpt: "边际替代率 \\(MRS_{xy} = \\frac{MU_x}{MU_y}\\)。",
              origin: "course",
            },
            {
              citation_id: "S4",
              source_id: "pdf-synthetic-id",
              source_version: 1,
              index_version: 1,
              filename: "textbook.pdf",
              locator: { kind: "pdf", page: 4 },
              excerpt: "# 非标题原文行\n第四条补充出处：均衡价格 $P^* = 20$。",
              origin: "course",
            },
            {
              citation_id: "S5",
              source_id: "txt-synthetic-id",
              source_version: 1,
              index_version: 1,
              filename: "handout.txt",
              locator: { kind: "text", line_start: 1, line_end: 1 },
              excerpt: "第五条补充出处：供给曲线右移使 $P^*$ 下降。",
              origin: "course",
            },
            {
              citation_id: "S6",
              source_id: mdSource.id,
              source_version: 1,
              index_version: 1,
              filename: "formula-notes.md",
              locator: { kind: "text", line_start: 20, line_end: 22 },
              excerpt: "```latex\n$$E = mc^2$$\n```",
              origin: "course",
            },
            {
              citation_id: "S7",
              source_id: mdSource.id,
              source_version: 1,
              index_version: 1,
              filename: "formula-notes.md",
              locator: {
                kind: "text",
                line_start: mathMarkdownLines.length - 2,
                line_end: mathMarkdownLines.length,
              },
              excerpt: "| 变量 | 值 |\n| --- | --- |\n| 样本 | 7 |",
              origin: "course",
            },
          ],
        },
        created_at: "2026-11-27T08:00:01Z",
        status: "complete",
      },
    ]

    await page.route(
      `**/api/v1/notebooks/${nb.id}/conversations/${conv.id}/messages`,
      async (route) => {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(offlineHistory),
        })
      },
    )

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "统一数学与离线摘录验收课")

    // 1. Source Markdown reader: KaTeX renders all syntax variants, preserves currency/code, raw fallback, blocks HTML/img
    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    await sourceList.getByRole("button", { name: /formula-notes\.md/ }).click()
    const mdReader = page.getByLabel("阅读：formula-notes.md", { exact: true })
    await expect(mdReader.getByRole("heading", { name: "市场均衡公式讲义" })).toBeVisible()

    const mdStats = await mdReader.locator(".sn-reader-markdown").evaluate((root) => ({
      katexCount: root.querySelectorAll(".katex").length,
      katexDisplayCount: root.querySelectorAll(".katex-display").length,
      rawFallbackText:
        root.querySelector('[data-math-fallback="raw"]')?.textContent ?? "",
      inlineCodeText: root.querySelector("p code")?.textContent ?? "",
      codeBlockText: root.querySelector("pre code")?.textContent ?? "",
      codeKatexCount: root.querySelectorAll("code .katex, pre .katex").length,
      imgCount: root.querySelectorAll("img").length,
      scriptCount: root.querySelectorAll("script").length,
      emCount: root.querySelectorAll("em").length,
      text: root.textContent ?? "",
    }))
    expect(mdStats.katexCount).toBeGreaterThanOrEqual(5)
    expect(mdStats.katexDisplayCount).toBeGreaterThanOrEqual(3)
    expect(mdStats.rawFallbackText).toBe("$\\frac{1}{$")
    expect(mdStats.inlineCodeText).toBe("$Q_d = Q_s$")
    expect(mdStats.codeBlockText).toContain("$$E = mc^2$$")
    expect(mdStats.codeKatexCount).toBe(0)
    expect(mdStats.imgCount).toBe(0)
    expect(mdStats.scriptCount).toBe(0)
    expect(mdStats.emCount).toBe(0)
    expect(mdStats.text).toContain("价格从 $10 上涨到 $20")

    // Toggle to 原文行 -> exact verbatim source lines remain intact
    await mdReader.getByRole("button", { name: "原文行", exact: true }).click()
    const linesList = mdReader.getByRole("list", { name: "原文行视图" })
    await expect(linesList.locator('[data-line-number="3"]')).toContainText(
      "$Q_d = 100 - 2P$",
    )
    await expect(linesList.locator('[data-line-number="6"]')).toContainText(
      "$$P^* = \\frac{a - c}{b + d}$$",
    )

    // 2. Editable Note Preview & Split Read-Only Note Reader
    const noteBody = [
      "## 消费者均衡笔记",
      "",
      "预算约束：$P_x x + P_y y = I$，均衡条件 \\(MRS_{xy} = \\frac{P_x}{P_y}\\)。",
      "门票 $15，餐费 $25；代码 `$x_1 + x_2$` 不转换。",
      "",
      "\\[",
      "\\begin{aligned}",
      "\\mathcal{L} &= U(x, y) + \\lambda(I - P_x x - P_y y)",
      "\\end{aligned}",
      "\\]",
      "",
      "![blocked](https://example.invalid/note.png)",
      "<script>window.__noteXss = 1</script>",
    ].join("\n")

    await page.getByRole("button", { name: "笔记", exact: true }).click()
    await page
      .getByRole("complementary", { name: "笔记列表" })
      .getByRole("button", { name: "新建笔记", exact: true })
      .click()
    await page.getByLabel("标题", { exact: true }).fill("消费者均衡公式笔记")
    await page.getByLabel("正文", { exact: true }).fill(noteBody)

    // Preview while editing
    await page.getByRole("button", { name: "预览", exact: true }).click()
    const notePreview = page.getByLabel("笔记正文预览")
    await expect(notePreview.locator(".katex").first()).toBeVisible()
    const notePreviewStats = await notePreview.evaluate((root) => ({
      katexCount: root.querySelectorAll(".katex").length,
      katexDisplayCount: root.querySelectorAll(".katex-display").length,
      codeKatexCount: root.querySelectorAll("code .katex").length,
      imgCount: root.querySelectorAll("img").length,
      scriptCount: root.querySelectorAll("script").length,
      text: root.textContent ?? "",
    }))
    expect(notePreviewStats.katexCount).toBeGreaterThanOrEqual(3)
    expect(notePreviewStats.katexDisplayCount).toBeGreaterThanOrEqual(1)
    expect(notePreviewStats.codeKatexCount).toBe(0)
    expect(notePreviewStats.imgCount).toBe(0)
    expect(notePreviewStats.scriptCount).toBe(0)
    expect(notePreviewStats.text).toContain("门票 $15，餐费 $25")

    // Save note and confirm the Markdown editor preserves the original text.
    await page.getByRole("button", { name: "创建笔记", exact: true }).click()
    await expect(page.locator(".sn-journal-status").filter({hasText:"已保存"})).toBeVisible()
    await page
      .getByRole("group", { name: "笔记视图" })
      .getByRole("button", { name: "编辑", exact: true })
      .click()
    const liveEditor = page.getByTestId("note-markdown-editor")
    await liveEditor.getByRole("button", { name: "Markdown 源码", exact: true }).click()
    expect(await liveEditor.locator(".cm-line").evaluateAll((lines) => lines.map((line) => line.textContent).join("\n"))).toBe(noteBody)

    // Open saved note in Split Read-Only Note Reader (只读对照)
    await page.getByRole("button", { name: "标签菜单 笔记", exact: true }).click()
    await page.getByRole("menuitem", { name: "左右分屏", exact: true }).click()
    const picker = page.getByRole("dialog", { name: /左右分屏/ })
    await picker.getByRole("button", { name: /消费者均衡公式笔记.*只读/ }).click()
    const splitNote = page.getByLabel("只读笔记：消费者均衡公式笔记", { exact: true })
    await expect(splitNote.locator(".katex").first()).toBeVisible()
    expect(await splitNote.locator(".katex-display").count()).toBeGreaterThanOrEqual(1)
    expect(await splitNote.locator("img, script").count()).toBe(0)
    await expect(splitNote).toContainText("门票 $15，餐费 $25")

    // Exit split view before conversation checks
    await page.getByRole("button", { name: "退出分屏" }).first().click()

    // 3. Conversation offline display: max 3 open course parts, 更多出处 collapse, Markdown vs PDF/TXT excerpts
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page
      .getByTestId("left-conversations-drawer")
      .getByRole("button", { name: /公式与离线多出处会话/ })
      .click()
    const thread = page.locator(`[data-conversation-id="${conv.id}"]`)
    await expect(thread).toBeVisible()
    const citations = thread.locator("details.sn-answer-citations")
    await expect(citations).toHaveJSProperty("open", false)
    await expect(citations.locator(":scope > summary")).toContainText("7 处")

    // Only 3 standalone course parts initially open; 4th & 5th collapsed behind 更多出处
    await expect(thread.locator('.sn-journal-answer-part[data-origin="course"]')).toHaveCount(3)
    await expect(thread.locator(".sn-journal-part-origin").first()).toContainText(
      "课程依据 · 原文摘录",
    )
    const moreBtn = thread.getByRole("button", { name: /更多出处（其余 2 条）/ })
    await expect(moreBtn).toBeVisible()
    await expect(moreBtn).toHaveAttribute("aria-expanded", "false")
    await expect(thread).toContainText("离线演示说明")

    // Markdown offline excerpts render safe Markdown + KaTeX with zero img/script and raw toggle works
    const mdExcerpts = thread.locator('[data-excerpt-display="markdown"]')
    await expect(mdExcerpts).toHaveCount(3)
    expect(await mdExcerpts.nth(0).locator(".katex").count()).toBeGreaterThanOrEqual(1)
    expect(await mdExcerpts.nth(0).locator("img, script").count()).toBe(0)
    expect(await mdExcerpts.nth(1).locator(".katex-display").count()).toBeGreaterThanOrEqual(1)

    // Toggle first Markdown excerpt to raw exact quote and back
    const firstRawBtn = thread.getByRole("button", { name: "查看原文", exact: true }).first()
    await firstRawBtn.click()
    await expect(thread.locator('[data-excerpt-display="raw"]').first()).toContainText(
      "## 均衡定义",
    )
    await thread.getByRole("button", { name: "排版显示", exact: true }).first().click()
    await expect(mdExcerpts).toHaveCount(3)

    // Expand 更多出处 -> parts 4 & 5 appear with PDF/TXT staying literal plain + KaTeX
    await moreBtn.click()
    const collapseMoreBtn = thread.getByRole("button", { name: /收起更多出处（2 条）/ })
    await expect(collapseMoreBtn).toBeVisible()
    await expect(collapseMoreBtn).toHaveAttribute("aria-expanded", "true")
    await expect(thread.locator('.sn-journal-answer-part[data-origin="course"]')).toHaveCount(5)
    const plainExcerpts = thread.locator('[data-excerpt-display="plain"]')
    await expect(plainExcerpts).toHaveCount(2)
    await expect(plainExcerpts.nth(0)).toContainText("# 非标题原文行")
    await expect(plainExcerpts.nth(0)).toContainText("<script>alert(1)</script>")
    expect(await plainExcerpts.nth(0).locator("h1, script").count()).toBe(0)
    expect(await plainExcerpts.nth(0).locator(".katex").count()).toBeGreaterThanOrEqual(1)

    // Clicking S1 jumps to exact line 3-4 anchor in formula-notes.md
    await (await citationButton(thread, /定位引用 S1：formula-notes\.md 第 3–4 行/))
      .click()
    await expect(mdReader.getByTestId("reader-citation-located")).toContainText("定位第 3–4 行")
    await expect(mdReader.locator(".sn-reader-markdown [data-markdown-citation]").first()).toBeVisible()
    await mdReader.getByRole("button", { name: "原文行", exact: true }).click()
    await expect(
      mdReader.getByRole("list", { name: "原文行视图" }).locator('[data-line-number="3"]'),
    ).toHaveAttribute("data-highlighted", "true")
    for (const [reference, selector] of [
      [/定位引用 S6：formula-notes\.md/, "[data-markdown-citation] pre code"],
      [/定位引用 S7：formula-notes\.md/, "table[data-markdown-citation]"],
    ] as const) {
      await page.getByRole("tab", { name: "公式与离线多出处会话", exact: true }).click()
      await (await citationButton(thread, reference)).click()
      await expect(mdReader.locator(selector)).toBeVisible()
    }

    // Narrow mobile viewport (390px) has zero horizontal overflow with display math
    await page.setViewportSize({ width: 390, height: 844 })
    await mdReader.getByRole("button", { name: "排版", exact: true }).click()
    await expect
      .poll(() =>
        page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
      )
      .toBe(true)

    expect(untrustedRequests).toEqual([])
    expect(pageErrors).toEqual([])
    expect(consoleErrors).toEqual([])
  })

  test("原生大 PDF 与 Office 预览使用 canvas 协商分段加载、可恢复拦截错误、区分索引状态并保留显式下载", async ({
    page,
    request,
    browser,
  }, testInfo) => {
    test.setTimeout(60_000)
    const origin = testInfo.project.use.baseURL!
    const headers = {
      Origin: origin,
      "X-ExamNotebook-Action": "workspace",
    }

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "PDF 预览传输与容错验收课" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    // Synthetic >512 KiB 4-page PDF to genuinely trigger multi-range 206 requests
    const largePdf = await buildLargeMultipagePdf(browser, "Synthetic Large Textbook", 4, true)
    expect(largePdf.byteLength).toBeGreaterThan(524288)

    const upPdf = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "large-textbook.pdf",
          mimeType: "application/pdf",
          buffer: largePdf,
        },
      },
    })
    expect(upPdf.status()).toBe(201)
    const pdfSource = await upPdf.json()

    // Wait for background indexing to reach ready so we can verify independent index status
    await expect
      .poll(async () => {
        const listRes = await request.get(`/api/v1/notebooks/${nb.id}/sources`)
        const items = (await listRes.json()) as Array<{ id: string; index_status: string }>
        return items.find((i) => i.id === pdfSource.id)?.index_status
      })
      .toBe("ready")

    const observedPdfResponses: Array<{
      status: number
      previewHeader: string | undefined
      rangeHeader: string | undefined
      contentType: string
      contentDisposition: string | undefined
      vary: string | undefined
    }> = []

    page.on("response", (res) => {
      const url = res.url()
      if (url.endsWith(`/sources/${pdfSource.id}/file`)) {
        observedPdfResponses.push({
          status: res.status(),
          previewHeader: res.request().headers()["x-examnotebook-preview"],
          rangeHeader: res.request().headers()["range"],
          contentType: res.headers()["content-type"] ?? "",
          contentDisposition: res.headers()["content-disposition"],
          vary: res.headers()["vary"],
        })
      }
    })

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "PDF 预览传输与容错验收课")

    // 1. Open large PDF -> verifies canvas-negotiated multi-range 206 responses without Content-Disposition
    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    await expect(sourceList.getByRole("button", { name: /large-textbook\.pdf/ })).toContainText(
      "可检索",
    )
    await sourceList.getByRole("button", { name: /large-textbook\.pdf/ }).click()

    const pdfReader = page.getByLabel("阅读：large-textbook.pdf", { exact: true })
    await expect(pdfReader.getByLabel("当前页码")).toBeEnabled({ timeout: 15000 })
    await expect(pdfReader.getByText("/ 4 页")).toBeVisible()
    await expect(pdfReader.getByLabel("large-textbook.pdf 第 1 页")).toBeVisible()

    // Flip to page 3 to verify on-demand range fetching works across pages
    await pdfReader.getByLabel("当前页码").fill("3")
    await pdfReader.getByLabel("当前页码").press("Enter")
    await expect(pdfReader.getByLabel("large-textbook.pdf 第 3 页")).toBeVisible()

    expect(observedPdfResponses.length).toBeGreaterThanOrEqual(2)
    expect(new Set(observedPdfResponses.map(entry => entry.rangeHeader)).size).toBeGreaterThanOrEqual(2)
    for (const entry of observedPdfResponses) {
      expect(entry.status).toBe(206)
      expect(entry.previewHeader).toBe("canvas")
      expect(entry.rangeHeader).toMatch(/^bytes=\d+-\d+$/)
      expect(entry.contentType).toBe("application/vnd.examnotebook.canvas-stream")
      expect(entry.contentDisposition).toBeUndefined()
      expect(entry.vary).toBe("X-ExamNotebook-Preview")
    }

    // 2. Verify explicit download link keeps ?download=1 -> 200 application/pdf + attachment + exact bytes
    const downloadLink = pdfReader.getByRole("link", { name: "下载原件" })
    const downloadHref = await downloadLink.getAttribute("href")
    expect(downloadHref).toContain("/file?download=1")
    const dlResp = await request.get(downloadHref!)
    expect(dlResp.status()).toBe(200)
    expect(dlResp.headers()["content-type"]).toBe("application/pdf")
    expect(dlResp.headers()["content-disposition"]).toMatch(/^attachment;/)
    expect(await dlResp.body()).toEqual(largePdf)

    // 3. Simulate preview interception (204 No Content) while source remains 可检索 -> recoverable error + distinct index note -> retry recovers!
    let interceptOnce = true
    await page.route(
      `**/api/v1/notebooks/${nb.id}/sources/${pdfSource.id}/file`,
      async (route) => {
        if (interceptOnce) {
          interceptOnce = false
          await route.fulfill({ status: 204, body: "" })
          return
        }
        await route.continue()
      },
    )

    await page.reload()
    await selectCourse(page, "PDF 预览传输与容错验收课")
    await sourceList.getByRole("button", { name: /large-textbook\.pdf/ }).click()

    await expect(pdfReader.getByRole("alert")).toBeVisible()
    await expect(pdfReader.getByTestId("pdf-preview-error-message")).toContainText(
      "页面内预览数据为空或被中断",
    )
    await expect(pdfReader.getByTestId("pdf-preview-index-note")).toContainText(
      "与页面内预览相互独立",
    )
    await expect(
      pdfReader.getByRole("alert").getByRole("link", { name: "下载原件" }),
    ).toBeVisible()

    // Click Retry -> recovers and restores saved page 3!
    await pdfReader.getByRole("button", { name: "重试", exact: true }).click()
    await expect(pdfReader.getByLabel("当前页码")).toBeEnabled({ timeout: 15000 })
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("3")
    await expect(pdfReader.getByLabel("large-textbook.pdf 第 3 页")).toBeVisible()
    await page.unroute(`**/api/v1/notebooks/${nb.id}/sources/${pdfSource.id}/file`)

    // 4. Shared Office-to-PDF preview via extensionless /preview + canvas header (when LibreOffice is present)
    const rtfBody = Buffer.from(
      "{\\rtf1\\ansi\\deff0 Office Canvas Page 1\\par\\page Office Canvas Page 2\\par}",
      "ascii",
    )
    const upRtf = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "canvas-office.rtf",
          mimeType: "application/rtf",
          buffer: rtfBody,
        },
      },
    })
    expect(upRtf.status()).toBe(201)
    const rtfSource = await upRtf.json()

    const officeProbe = await request.get(
      `/api/v1/notebooks/${nb.id}/sources/${rtfSource.id}/preview`,
      { headers: { "X-ExamNotebook-Preview": "canvas" } },
    )
    if (officeProbe.status() !== 503) {
      expect(officeProbe.status()).toBe(200)
      expect(officeProbe.headers()["content-type"]).toBe(
        "application/vnd.examnotebook.canvas-stream",
      )
      expect(officeProbe.headers()["content-disposition"]).toBeUndefined()

      const officeObserved: string[] = []
      page.on("response", (res) => {
        if (res.url().endsWith(`/sources/${rtfSource.id}/preview`)) {
          officeObserved.push(res.headers()["content-type"] ?? "")
        }
      })

      await page.reload()
      await selectCourse(page, "PDF 预览传输与容错验收课")
      await sourceList.getByRole("button", { name: /canvas-office\.rtf/ }).click()
      const officeReader = page.getByLabel("阅读：canvas-office.rtf", { exact: true })
      await expect(officeReader.getByLabel("当前页码")).toBeEnabled({ timeout: 20000 })
      await expect(officeReader.getByText("/ 2 页")).toBeVisible()
      await officeReader.getByRole("button", { name: "下一页", exact: true }).click()
      await expect(officeReader.getByLabel("当前页码")).toHaveValue("2")
      expect(officeObserved.length).toBeGreaterThanOrEqual(1)
      expect(officeObserved[0]).toBe("application/vnd.examnotebook.canvas-stream")
    }
  })

  test("4 空格与 8 空格嵌套列表中的行内 $$ 分式、单美元下标与多公式正常渲染，同时保留真实代码块与原文行锚点", async ({
    page,
    request,
  }, testInfo) => {
    const origin = testInfo.project.use.baseURL!
    const headers = {
      Origin: origin,
      "X-ExamNotebook-Action": "workspace",
    }

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "嵌套列表公式回归验收课" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    const nestedMarkdown = [
      "# 消费者理论嵌套公式笔记",
      "",
      "- 一级条目：效用函数 $U(x_1, x_2)$ 与预算线 $P_1 x_1 + P_2 x_2 = I$",
      "    - 四空格子项：点弹性 $$E_d = \\frac{dQ_d}{dP} \\cdot \\frac{P}{Q_d}$$ 与弧弹性 $$E_{arc} = \\frac{\\Delta Q}{\\Delta P} \\cdot \\frac{P_1 + P_2}{Q_1 + Q_2}$$，其中 $Q_d$ 为需求量。",
      "        - 八空格孙项：交叉弹性 $$E_{xy} = \\frac{\\Delta Q_x / Q_x}{\\Delta P_y / P_y}$$，若 $E_{xy} > 0$ 则 $x_1$ 与 $x_2$ 互为替代品。",
      "        - 八空格多公式：均衡条件 $$MRS_{12} = \\frac{MU_1}{MU_2} = \\frac{P_1}{P_2}$$，行内代码 `$Q_1 = Q_2$` 保持原样。",
      "",
      "        ```python",
      '        nested_fence = "$not_math$"',
      "        ```",
      "",
      "普通说明段落后的真实缩进代码块：",
      "",
      "    real_indented_code = $$not_rendered$$",
    ].join("\n")

    const upRes = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "nested-bullets-math.md",
          mimeType: "text/markdown",
          buffer: Buffer.from(nestedMarkdown, "utf-8"),
        },
      },
    })
    expect(upRes.status()).toBe(201)

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "嵌套列表公式回归验收课")

    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    await sourceList.getByRole("button", { name: /nested-bullets-math\.md/ }).click()
    const mdReader = page.getByLabel("阅读：nested-bullets-math.md", { exact: true })
    await expect(mdReader.getByRole("heading", { name: "消费者理论嵌套公式笔记" })).toBeVisible()

    const stats = await mdReader.locator(".sn-reader-markdown").evaluate((root) => {
      const uls = root.querySelectorAll("ul")
      const nestedLis = root.querySelectorAll("ul ul li")
      const deepLis = root.querySelectorAll("ul ul ul li")
      return {
        ulCount: uls.length,
        nestedLiCount: nestedLis.length,
        deepLiCount: deepLis.length,
        katexCount: root.querySelectorAll(".katex").length,
        katexDisplayCount: root.querySelectorAll(".katex-display").length,
        emCount: root.querySelectorAll("em").length,
        codeKatexCount: root.querySelectorAll("code .katex, pre .katex").length,
        inlineCodeText: Array.from(root.querySelectorAll("li code")).map((el) => el.textContent),
        preBlocks: Array.from(root.querySelectorAll("pre code")).map((el) => el.textContent ?? ""),
      }
    })

    expect(stats.ulCount).toBeGreaterThanOrEqual(3)
    expect(stats.nestedLiCount).toBeGreaterThanOrEqual(2)
    expect(stats.deepLiCount).toBeGreaterThanOrEqual(2)
    expect(stats.katexCount).toBe(10)
    expect(stats.katexDisplayCount).toBe(4)
    expect(stats.emCount).toBe(0)
    expect(stats.codeKatexCount).toBe(0)
    expect(stats.inlineCodeText).toContain("$Q_1 = Q_2$")
    expect(stats.preBlocks.some((b) => b.includes('nested_fence = "$not_math$"'))).toBe(true)
    expect(stats.preBlocks.some((b) => b.includes("real_indented_code = $$not_rendered$$"))).toBe(true)

    // Source line anchors remain intact on exact physical lines
    await mdReader.getByRole("button", { name: "原文行", exact: true }).click()
    const linesList = mdReader.getByRole("list", { name: "原文行视图" })
    await expect(linesList.locator('[data-line-number="4"]')).toContainText("E_{arc}")
    await expect(linesList.locator('[data-line-number="5"]')).toContainText("E_{xy}")
    await expect(linesList.locator('[data-line-number="14"]')).toContainText("real_indented_code")
  })

  test("PdfCanvasViewer 默认连续多页滚动、页码跟随、仅渲染视口附近页、缩放/适应宽度、快速跳页清理与重开恢复", async ({
    page,
    request,
    browser,
  }, testInfo) => {
    const origin = testInfo.project.use.baseURL!
    const headers = {
      Origin: origin,
      "X-ExamNotebook-Action": "workspace",
    }

    const consoleErrors: string[] = []
    const pageErrors: string[] = []
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text())
    })
    page.on("pageerror", (err) => pageErrors.push(err.message))

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "PDF 连续滚动验收课" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    // 8-page PDF to verify continuous scroll, near-viewport virtualization, and rapid jump cleanup
    const eightPagePdf = await buildLargeMultipagePdf(browser, "Continuous Scroll Book", 8)
    const upPdf = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "continuous-book.pdf",
          mimeType: "application/pdf",
          buffer: eightPagePdf,
        },
      },
    })
    expect(upPdf.status()).toBe(201)

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "PDF 连续滚动验收课")

    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    await sourceList.getByRole("button", { name: /continuous-book\.pdf/ }).click()

    const pdfReader = page.getByLabel("阅读：continuous-book.pdf", { exact: true })
    const pageInput = pdfReader.getByLabel("当前页码")
    await expect(pageInput).toBeEnabled({ timeout: 15000 })
    await expect(pdfReader.getByText("/ 8 页")).toBeVisible()
    await expect(pageInput).toHaveValue("1")

    const stage = pdfReader.locator(".sn-reader-canvas-stage")
    await expect(stage).toHaveAttribute("data-pdf-scroll-mode", "continuous")
    await expect(pdfReader.locator(".sn-reader-page-slot")).toHaveCount(8)
    const pageHasPixels = (pageNumber: number) =>
      pdfReader.locator(`[data-pdf-page="${pageNumber}"] canvas`).evaluate((element) => {
        const canvas = element as HTMLCanvasElement
        return canvas.width > 1 && canvas.height > 1 &&
          (canvas.getContext("2d")?.getImageData(1, 1, 1, 1).data[3] ?? 0) > 0
      })

    // Near-viewport virtualization: page 1 rendered, distant page 8 is unmounted placeholder
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="1"]'),
    ).toHaveAttribute("data-rendered", "true", { timeout: 10000 })
    await expect.poll(() => pageHasPixels(1)).toBe(true)
    const firstCanvas = pdfReader.locator('[data-pdf-page="1"] canvas')
    const gesture = await firstCanvas.evaluate(async (node) => {
      const canvas = node as HTMLCanvasElement
      const before = { width: canvas.getBoundingClientRect().width, raster: canvas.width }
      const bounds = canvas.getBoundingClientRect()
      const start = performance.now()
      canvas.dispatchEvent(new WheelEvent("wheel", {
        bubbles: true, cancelable: true, ctrlKey: true, deltaY: -24,
        clientX: bounds.left + 160, clientY: bounds.top + 200,
      }))
      await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
      return {
        before, width: canvas.getBoundingClientRect().width, raster: canvas.width,
        hasPixels: Boolean(canvas.getContext("2d")?.getImageData(1, 1, 1, 1).data[3]),
        elapsed: performance.now() - start,
      }
    })
    expect(gesture.width).toBeGreaterThan(gesture.before.width)
    expect(gesture.raster).toBe(gesture.before.raster)
    expect(gesture.hasPixels).toBe(true)
    await expect.poll(() => firstCanvas.evaluate((node) => (node as HTMLCanvasElement).width)).toBeGreaterThan(gesture.raster)
    const zoomSelect = pdfReader.getByRole("combobox", { name: "缩放比例", exact: true })
    await zoomSelect.click()
    await page.getByRole("option", { name: "100%", exact: true }).click()
    await expect(zoomSelect).toHaveText("100%")
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="8"]'),
    ).toHaveAttribute("data-in-render-window", "false")
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="8"] canvas'),
    ).toHaveCount(0)

    // Genuine continuous wheel scrolling across page 1 -> page 2 -> page 3
    const stageBox = (await stage.boundingBox())!
    await page.mouse.move(stageBox.x + stageBox.width / 2, stageBox.y + stageBox.height / 2)
    // Scroll down across page boundary with mouse wheel
    for (let i = 0; i < 6; i += 1) {
      await page.mouse.wheel(0, 320)
    }
    await expect
      .poll(async () => Number(await pageInput.inputValue()), { timeout: 10000 })
      .toBeGreaterThanOrEqual(2)
    const scrolledPage = Number(await pageInput.inputValue())
    await expect(
      pdfReader.locator(`.sn-reader-page-slot[data-pdf-page="${scrolledPage}"]`),
    ).toHaveAttribute("data-rendered", "true", { timeout: 10000 })
    await expect.poll(() => pageHasPixels(scrolledPage)).toBe(true)

    // Verify adjacent pages are genuinely stacked vertically in the same scroll container
    const adjacentGapOk = await pdfReader.evaluate((root) => {
      const s1 = root.querySelector('.sn-reader-page-slot[data-pdf-page="1"]')
      const s2 = root.querySelector('.sn-reader-page-slot[data-pdf-page="2"]')
      if (!s1 || !s2) return false
      const r1 = s1.getBoundingClientRect()
      const r2 = s2.getBoundingClientRect()
      return r2.top > r1.bottom && r2.top - r1.bottom < 40
    })
    expect(adjacentGapOk).toBe(true)

    // Keyboard navigation (PageDown / ArrowRight) & direct page input jump to page 7
    await stage.focus()
    await page.keyboard.press("PageDown")
    await expect(pageInput).toHaveValue(String(scrolledPage + 1))

    // Normal vertical scroll (touchpad / touch / scrollbar) updates page control to visible page
    await stage.evaluate((el) => {
      const slot5 = el.querySelector<HTMLElement>('.sn-reader-page-slot[data-pdf-page="5"]')
      if (slot5) el.scrollTop = slot5.offsetTop
    })
    await expect(pageInput).toHaveValue("5")
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="5"]'),
    ).toHaveAttribute("data-rendered", "true", { timeout: 10000 })

    // Rapid jumps across distant pages -> cleans up old pages and renders target page cleanly
    await pageInput.fill("2")
    await pageInput.press("Enter")
    await pageInput.fill("7")
    await pageInput.press("Enter")
    await expect(pageInput).toHaveValue("7")
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="7"]'),
    ).toHaveAttribute("data-rendered", "true", { timeout: 10000 })
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="1"]'),
    ).toHaveAttribute("data-in-render-window", "false")
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="1"] canvas'),
    ).toHaveCount(0)

    // Fit-width zoom preserves current page 7 and adapts width to stage
    const widthAt100 = (
      await pdfReader.locator('.sn-reader-page-slot[data-pdf-page="7"]').boundingBox()
    )!.width
    await zoomSelect.click()
    await page.getByRole("option", { name: "适应宽度", exact: true }).click()
    await expect(pdfReader.getByRole("button", { name: "重置缩放" })).toBeVisible()
    await expect(pageInput).toHaveValue("7")
    await expect
      .poll(
        async () =>
          Math.abs(
            ((await pdfReader.locator('.sn-reader-page-slot[data-pdf-page="7"]').boundingBox())?.width ?? 0) -
              widthAt100,
          ),
      )
      .toBeGreaterThan(20)
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="7"]'),
    ).toHaveAttribute("data-rendered", "true", { timeout: 10000 })

    // Reload and reopen -> restores page 7 and scrolls stage directly to page 7
    await page.reload()
    await selectCourse(page, "PDF 连续滚动验收课")
    await sourceList.getByRole("button", { name: /continuous-book\.pdf/ }).click()
    await expect(pageInput).toBeEnabled({ timeout: 15000 })
    await expect(pageInput).toHaveValue("7")
    await expect(
      pdfReader.locator('.sn-reader-page-slot[data-pdf-page="7"]'),
    ).toHaveAttribute("data-rendered", "true", { timeout: 10000 })
    const reopenedScrollTop = await stage.evaluate((el) => el.scrollTop)
    expect(reopenedScrollTop).toBeGreaterThan(1000)

    expect(pageErrors).toEqual([])
    expect(consoleErrors).toEqual([])
  })
})
