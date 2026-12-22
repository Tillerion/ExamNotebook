import { testWithMockChat } from "./mock-openai-sse"
import { citationButton, citationForEvidence } from "./citation-test-utils"
import { expect, test, type Browser, type Page, type Route } from "@playwright/test"

interface MockSourceOverride {
  index_status?: string
  version?: number
}

interface MockMessageRecord {
  id: string
  conversation_id: string
  position: number
  role: "user" | "assistant"
  content_json: Record<string, unknown>
  created_at: string
  status: string
}

async function buildSyntheticPdf(
  browser: Browser,
  title: string,
  pages: string[],
): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 520, height: 360 } })
  const html = pages
    .map((body, index) => {
      const pageBreak = index === 0 ? "" : ' style="break-before: page"'
      return `<section${pageBreak}><h1>${title} - 第 ${index + 1} 页</h1><p>${body}</p></section>`
    })
    .join("")
  await fixture.setContent(html)
  const buffer = await fixture.pdf({ format: "A4" })
  await fixture.close()
  return buffer
}

async function buildSyntheticPng(browser: Browser, label: string): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 280, height: 180 } })
  await fixture.setContent(
    `<div style="background:#ffffff;padding:16px;font-family:sans-serif"><strong>${label}</strong></div>`,
  )
  const png = await fixture.screenshot()
  await fixture.close()
  return png
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

function buildSseBytes(frames: Array<{ event: string; data: unknown }>, eol = "\n"): string {
  return frames
    .map((f) => `event: ${f.event}${eol}data: ${JSON.stringify(f.data)}${eol}${eol}`)
    .join("")
}

const testWithCourseEvidence = testWithMockChat("合成知识回归模型", [], (attempt, body) => {
  const excerpt = attempt === 1 ? "均衡价格由需求量等于供给量确定" : "分组中位数"
  const citation = citationForEvidence(body, excerpt)
  return { chunks: [citation ? `${excerpt}。[${citation}]` : "没有找到本次问题的证据。"] }
})

testWithCourseEvidence("正式接口从工作台索引资料、回答并定位原文", async ({
  page, request, browser, upstream,
}, testInfo) => {
  const origin = testInfo.project.use.baseURL!
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  const courseTitle = `知识问答实测-${testInfo.repeatEachIndex}`
  const conversationTitle = "合成课程问答"
  const pdfFilename = "均衡价格讲义.pdf"
  const textFilename = "数据清洗笔记.md"

  await page.route("**/*", (route) => {
    const url = new URL(route.request().url())
    return url.origin === origin ? route.continue() : route.abort()
  })

  const courseResponse = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: courseTitle },
  })
  expect(courseResponse.status()).toBe(201)
  const { id: notebookId } = await courseResponse.json()
  const conversationResponse = await request.post(`/api/v1/notebooks/${notebookId}/conversations`, {
    headers,
    data: { title: conversationTitle },
  })
  expect(conversationResponse.status()).toBe(201)
  const { id: conversationId } = await conversationResponse.json()

  const pdf = await buildSyntheticPdf(browser, "市场均衡", [
    "需求曲线描述商品价格与需求量之间的关系。",
    "供需平衡时，均衡价格由需求量等于供给量确定。",
  ])
  const markdown = Buffer.from(
    "# 数据清洗\r\n\r\n## 缺失值规则\r\n缺失值填补可先计算分组中位数，再用中位数填补空单元格。\r\n",
    "utf-8",
  )
  for (const file of [
    { name: pdfFilename, mimeType: "application/pdf", buffer: pdf },
    { name: textFilename, mimeType: "text/markdown", buffer: markdown },
  ]) {
    const upload = await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
      headers,
      multipart: { file },
    })
    expect(upload.status()).toBe(201)
  }

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await selectCourse(page, courseTitle)
  const sourceList = page.getByRole("list", { name: "来源文件列表" })
  for (const filename of [pdfFilename, textFilename]) {
    await expect(sourceList.getByRole("button", { name: new RegExp(filename) })).toContainText("可检索")
  }

  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.locator(`[data-conversation-row-id="${conversationId}"]`).click()
  const thread = page.locator(`[data-conversation-id="${conversationId}"]`)
  await thread.getByTestId("composer-sources-trigger").click()
  const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
  await picker.getByRole("radio", { name: "仅限资料" }).click()
  await picker.getByLabel(pdfFilename).check()
  await picker.getByLabel(textFilename).check()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()

  const input = thread.getByLabel("输入课程问题")
  const send = thread.getByRole("button", { name: "发送", exact: true })
  await input.fill("均衡价格由需求量等于供给量确定吗？")
  await send.click()
  await expect.poll(() => upstream.requests.length).toBe(1)
  expect(citationForEvidence(upstream.requests[0].body, "均衡价格由需求量等于供给量确定")).toBeTruthy()
  const pdfCitation = await citationButton(thread, /定位引用 S\d：均衡价格讲义\.pdf 第 2 页/)
  await expect(pdfCitation).toBeVisible()
  await pdfCitation.click()
  await expect(page.getByLabel("均衡价格讲义.pdf 第 2 页", { exact: true })).toBeVisible()

  await page.getByRole("tab", { name: conversationTitle, exact: true }).click()
  const question = "「分组中位数」怎么用来填补缺失值？"
  await input.fill(question)
  await send.click()
  await expect.poll(() => upstream.requests.length).toBe(2)
  expect(citationForEvidence(upstream.requests[1].body, "分组中位数")).toBeTruthy()
  const messagePath = `/api/v1/notebooks/${notebookId}/conversations/${conversationId}/messages`
  let savedMessages: MockMessageRecord[] = []
  await expect.poll(async () => {
    const response = await request.get(messagePath)
    expect(response.status()).toBe(200)
    savedMessages = await response.json()
    return savedMessages.length
  }).toBe(4)
  const lastReply = savedMessages.at(-1)
  expect(lastReply).toMatchObject({
    role: "assistant",
    content_json: { citations: [expect.objectContaining({
      filename: textFilename,
      locator: { kind: "text", line_start: 1, line_end: 4 },
      excerpt: expect.stringContaining("分组中位数"),
    })] },
  })
  const textCitation = await citationButton(thread, /定位引用 S\d：数据清洗笔记\.md 第 1–4 行/)
  await expect(textCitation).toBeVisible()
  const bubble = thread.locator('[data-role="user"] .sn-journal-message-text').filter({ hasText: question })
  const latestAnswer = thread.locator('li[data-role="assistant"]').last()
  const excerptToggle = latestAnswer.getByLabel(/查看 S\d+ 摘录/)
  await excerptToggle.click()
  const match = latestAnswer.locator(".sn-journal-excerpt-box mark.sn-evidence-match:visible")
    .filter({ hasText: /^分组中位数$/ })
  await expect(bubble).toHaveCount(1)
  await expect(match).toBeVisible()
  const lightBackground = await bubble.evaluate((element) => getComputedStyle(element).backgroundColor)
  expect(lightBackground).not.toBe("rgba(0, 0, 0, 0)")
  await page.screenshot({ path: testInfo.outputPath("knowledge-desktop.png"), animations: "disabled" })

  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("button", { name: "深色", exact: true }).click()
  await page.getByRole("button", { name: "关闭设置", exact: true }).click()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", "dark")
  await expect(bubble).toBeVisible()
  await expect(match).toBeVisible()
  expect(await bubble.evaluate((element) => getComputedStyle(element).backgroundColor)).not.toBe(lightBackground)
  await page.screenshot({ path: testInfo.outputPath("knowledge-chat-dark-mobile.png"), animations: "disabled" })
  await (await citationButton(thread, /定位引用 S\d：数据清洗笔记\.md 第 1–4 行/)).click()
  await expect(page.locator(".sn-reader-markdown [data-markdown-citation]").first()).toBeVisible()
  await page.getByRole("button", { name: "原文行", exact: true }).click()
  const originalLines = page.getByRole("list", { name: "原文行视图" })
  const located = page.getByTestId("reader-citation-located")
  await expect(originalLines.locator('[data-line-number="4"]')).toHaveAttribute("data-highlighted", "true")
  await expect(originalLines).toContainText("再用中位数填补空单元格")
  await expect(originalLines.locator('[data-line-number="4"] mark').filter({ hasText: /^分组中位数$/ })).toBeVisible()
  for (const [width, height] of [[390, 844], [320, 568]]) {
    await page.setViewportSize({ width, height })
    await expect(located).toHaveText("定位第 1–4 行")
    await expect.poll(() => located.evaluate((label) => {
      const bounds = label.getBoundingClientRect()
      return bounds.left >= 0 && bounds.right <= window.innerWidth
        && label.scrollWidth <= label.clientWidth
        && document.documentElement.scrollWidth <= window.innerWidth
    })).toBe(true)
    if (width === 390) {
      await page.screenshot({ path: testInfo.outputPath("knowledge-mobile.png"), animations: "disabled" })
    }
  }

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByRole("tab", { name: conversationTitle, exact: true }).click()
  await citationButton(latestAnswer, /定位引用 S\d：数据清洗笔记\.md 第 1–4 行/)
  await latestAnswer.getByRole("switch", { name: "显示句内角标" }).click()
  await latestAnswer.getByRole("button", { name: /查看引用 S\d：数据清洗笔记\.md/ }).click()
  const reader = page.getByRole("region", { name: `阅读：${textFilename}` })
  await reader.getByRole("button", { name: "原文行", exact: true }).click()
  await expect(reader.locator('[data-line-number="4"] mark').filter({ hasText: /^分组中位数$/ })).toBeVisible()
})

async function interceptSourcesOverlay<T extends { id: string }>(
  page: Page,
  urlPattern: string,
  mapItems: (items: T[]) => T[],
): Promise<void> {
  await page.route(urlPattern, async (route: Route) => {
    if (route.request().method() !== "GET") {
      await route.continue().catch(() => {})
      return
    }
    try {
      const response = await route.fetch()
      const list = (await response.json()) as T[]
      await route.fulfill({
        status: response.status(),
        headers: response.headers(),
        body: JSON.stringify(mapItems(list)),
      })
    } catch {
      await route.abort().catch(() => {})
    }
  })
}

const testWithCitationProvider = testWithMockChat("合成分屏引用模型", ["合成模型备用响应。"])

test.describe("Phase 2 工作台：知识索引、流式问答与引用定位", () => {
  testWithCitationProvider("单文件索引状态与失败回刷、选源模式控制、SSE 问答、PDF/CRLF 行定位、重复跳转及续读保留", async ({
    page,
    request,
    browser,
    upstream,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }

    const consoleErrors: string[] = []
    const pageErrors: string[] = []
    page.on("console", (msg) => {
      if (msg.type() === "error" || msg.type() === "warning") {
        consoleErrors.push(`[${msg.type()}] ${msg.text()}`)
      }
    })
    page.on("pageerror", (err) => pageErrors.push(err.message))

    // Synthetic Courses
    const courseARes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "Python 数据分析", description: "合成课程 A" },
    })
    expect(courseARes.status()).toBe(201)
    const courseA = await courseARes.json()

    const courseBRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "经济学基础", description: "合成课程 B" },
    })
    expect(courseBRes.status()).toBe(201)
    const courseB = await courseBRes.json()

    const convARes = await request.post(
      `/api/v1/notebooks/${courseA.id}/conversations`,
      { headers, data: { title: "数据清洗问答" } },
    )
    expect(convARes.status()).toBe(201)
    const convA = await convARes.json()

    // Synthetic Files uploaded to real backend
    const pdfA = await buildSyntheticPdf(browser, "数据清洗讲义", [
      "缺失值填补可使用 fillna() 函数，常用均值或中位数。",
      "当整行缺失比例过高时，使用 dropna() 删除缺失行。",
      "重复数据可以通过 drop_duplicates() 去除。",
      "按区间缩放数值特征可使用 MinMaxScaler。",
    ])
    const scanPdf = await buildSyntheticPdf(browser, "纯扫描讲义", ["扫描图像占位"])
    const pngImg = await buildSyntheticPng(browser, "架构图")

    const mdLines = [
      "# 表格处理笔记",
      "",
      "groupby 用于按关键列分组统计均值或计数。",
      "聚合后可通过 reset_index() 整理索引。",
      "",
      "## 合并方法",
      "使用 pd.concat([df1, df2], axis=1) 可按列横向合并表格。",
      "合并前建议检查索引对齐情况。",
      "若合并后有重复列名，可通过 suffixes 参数或重命名区分。",
      "也可以使用 merge 指定 on 键进行连接。",
    ]
    const mdBuffer = Buffer.from(mdLines.join("\r\n") + "\r\n", "utf-8")

    const pdfB = await buildSyntheticPdf(browser, "市场均衡讲义", [
      "需求曲线反映价格与需求量之间的反向关系。",
      "均衡价格满足需求量等于供给量。",
      "供给曲线向右移动会导致均衡价格下降。",
    ])

    const uploadTo = async (
      notebookId: string,
      name: string,
      mimeType: string,
      buffer: Buffer,
    ) => {
      const res = await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
        headers,
        multipart: { file: { name, mimeType, buffer } },
      })
      expect(res.status()).toBe(201)
      return res.json()
    }

    const srcPdfA = await uploadTo(courseA.id, "数据清洗.pdf", "application/pdf", pdfA)
    const srcMdA = await uploadTo(courseA.id, "表格处理.md", "text/markdown", mdBuffer)
    const srcScanA = await uploadTo(courseA.id, "扫描课件.pdf", "application/pdf", scanPdf)
    const srcImgA = await uploadTo(courseA.id, "流程图.png", "image/png", pngImg)
    const srcPdfB = await uploadTo(courseB.id, "市场均衡.pdf", "application/pdf", pdfB)

    // The mocked index lifecycle owns these rows even if auto-indexing finishes in the real service.
    const sourceOverrides = new Map<string, MockSourceOverride>([
      [srcPdfA.id, { index_status: "not_indexed" }],
      [srcScanA.id, { index_status: "not_indexed" }],
      [srcMdA.id, { index_status: "not_indexed" }],
      [srcImgA.id, { index_status: "no_text" }],
      [srcPdfB.id, { index_status: "ready" }],
    ])
    let mdFailOnce = true
    const indexRequests: Array<{ sourceId: string; hasActionHeader: boolean; body: string | null }> = []
    const turnRequests: Array<{ run_id: string; question: string; mode: string; selected_source_ids: string[] }> = []

    const messagesByConv = new Map<string, MockMessageRecord[]>([
      [
        convA.id,
        [
          {
            id: "legacy-u-1",
            conversation_id: convA.id,
            position: 1,
            role: "user",
            content_json: { text: "旧版提问：课程涵盖哪些主题？" },
            created_at: "2026-11-24T09:00:00Z",
            status: "complete",
          },
          {
            id: "legacy-a-1",
            conversation_id: convA.id,
            position: 2,
            role: "assistant",
            content_json: { text: "旧版答复：包括**数据清洗**与表格聚合。" },
            created_at: "2026-11-24T09:00:05Z",
            status: "complete",
          },
        ],
      ],
    ])

    await interceptSourcesOverlay<{ id: string; index_status: string; version: number }>(
      page,
      "**/api/v1/notebooks/*/sources",
      (list) =>
        list.map((item) => {
          const ov = sourceOverrides.get(item.id)
          return ov ? { ...item, ...ov } : item
        }),
    )

    await page.route("**/api/v1/notebooks/*/sources/*/index", async (route: Route) => {
      const url = route.request().url()
      const match = url.match(/\/notebooks\/([^/]+)\/sources\/([^/]+)\/index$/)
      const nbId = match?.[1] ?? ""
      const srcId = match?.[2] ?? ""
      indexRequests.push({
        sourceId: srcId,
        hasActionHeader: route.request().headers()["x-examnotebook-action"] === "workspace",
        body: route.request().postData(),
      })

      if (srcId === srcMdA.id && mdFailOnce) {
        mdFailOnce = false
        sourceOverrides.set(srcId, { index_status: "failed" })
        await route.fulfill({
          status: 504,
          contentType: "application/json",
          body: JSON.stringify({
            detail: { code: "index_timeout", message: "解析超时，请重试。" },
          }),
        })
        return
      }

      const nextStatus = srcId === srcScanA.id ? "no_text" : "ready"
      sourceOverrides.set(srcId, { index_status: nextStatus })

      const listRes = await request.get(`/api/v1/notebooks/${nbId}/sources`)
      const list = (await listRes.json()) as Array<{ id: string }>
      const base = list.find((item) => item.id === srcId)
      await new Promise((r) => setTimeout(r, 80))
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ...base, index_status: nextStatus }),
      })
    })

    await page.route("**/api/v1/notebooks/*/conversations/*/messages", async (route: Route) => {
      const match = route.request().url().match(/\/conversations\/([^/]+)\/messages$/)
      const cId = match?.[1] ?? ""
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(messagesByConv.get(cId) ?? []),
      })
    })

    await page.route("**/api/v1/notebooks/*/conversations/*/turns", async (route: Route) => {
      const match = route.request().url().match(/\/conversations\/([^/]+)\/turns$/)
      const cId = match?.[1] ?? ""
      const body = route.request().postDataJSON() as {
        run_id: string
        question: string
        mode: "sources_only" | "mixed" | "free"
        selected_source_ids: string[]
      }
      turnRequests.push(body)

      const existing = messagesByConv.get(cId) ?? []
      const basePos = existing.length + 1
      const userMsg: MockMessageRecord = {
        id: `u-${body.run_id}`,
        conversation_id: cId,
        position: basePos,
        role: "user",
        content_json: { text: body.question },
        created_at: "2026-11-25T10:10:00Z",
        status: "complete",
      }

      let assistantContent: Record<string, unknown>
      if (body.mode === "sources_only" && body.question.includes("卷积")) {
        assistantContent = {
          schema_version: 2,
          mode: "sources_only",
          provider: "offline",
          parts: [
            {
              origin: "insufficient",
              markdown: "当前所选资料中没有找到足够依据",
              citation_ids: [],
            },
          ],
          citations: [],
        }
      } else if (body.mode === "mixed") {
        assistantContent = {
          schema_version: 2,
          mode: "mixed",
          provider: "offline",
          parts: [
            {
              origin: "course",
              markdown: "删除缺失行通常采用 `dropna()`。",
              citation_ids: ["S1"],
            },
            {
              origin: "demo",
              markdown: "离线演示提示：可结合业务样本量判断阈值。",
              citation_ids: [],
            },
          ],
          citations: [
            {
              citation_id: "S1",
              source_id: srcPdfA.id,
              source_version: 1,
              index_version: 1,
              filename: "数据清洗.pdf",
              locator: { kind: "pdf", page: 2 },
              excerpt: "当整行缺失比例过高时，使用 dropna() 删除缺失行。",
              origin: "course",
            },
          ],
        }
      } else if (body.mode === "free") {
        assistantContent = {
          schema_version: 2,
          mode: "free",
          provider: "offline",
          parts: [
            {
              origin: "demo",
              markdown: "自由问答离线演示：当前未附带课程资料，公式如下：\n\n$$P^* = \\frac{a-c}{b+d}$$",
              citation_ids: [],
            },
          ],
          citations: [],
        }
      } else {
        assistantContent = {
          schema_version: 2,
          mode: "sources_only",
          provider: "offline",
          parts: [
            {
              origin: "course",
              markdown: "删除缺失行请使用 `dropna()`，并关注均衡公式 $P^* = \\frac{a-c}{b+d}$。",
              citation_ids: ["S1"],
            },
            {
              origin: "course",
              markdown: "按列横向合并使用 `pd.concat([df1, df2], axis=1)`。",
              citation_ids: ["S2"],
            },
          ],
          citations: [
            {
              citation_id: "S1",
              source_id: srcPdfA.id,
              source_version: 1,
              index_version: 1,
              filename: "数据清洗.pdf",
              locator: { kind: "pdf", page: 2 },
              excerpt: "当整行缺失比例过高时，使用 dropna() 删除缺失行。",
              origin: "course",
            },
            {
              citation_id: "S2",
              source_id: srcMdA.id,
              source_version: 1,
              index_version: 1,
              filename: "表格处理.md",
              locator: { kind: "text", line_start: 7, line_end: 8 },
              excerpt: "使用 pd.concat([df1, df2], axis=1) 可按列横向合并表格。\n合并前建议检查索引对齐情况。",
              origin: "course",
            },
          ],
        }
      }

      const assistantMsg: MockMessageRecord = {
        id: `a-${body.run_id}`,
        conversation_id: cId,
        position: basePos + 1,
        role: "assistant",
        content_json: assistantContent,
        created_at: "2026-11-25T10:10:02Z",
        status: "complete",
      }
      messagesByConv.set(cId, [...existing, userMsg, assistantMsg])

      const sseBody = buildSseBytes([
        { event: "status", data: { run_id: body.run_id, stage: "retrieving" } },
        { event: "status", data: { run_id: body.run_id, stage: "answering" } },
        { event: "status", data: { run_id: body.run_id, stage: "saving" } },
        {
          event: "completed",
          data: { run_id: body.run_id, messages: [userMsg, assistantMsg] },
        },
      ])
      await route.fulfill({
        status: 200,
        headers: { "Content-Type": "text/event-stream; charset=utf-8" },
        body: sseBody,
      })
    })

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "Python 数据分析")

    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    await expect(sourceList.getByRole("button", { name: /数据清洗\.pdf/ })).toBeVisible()
    // Images support explicit re-indexing, even when this fixture has no text to select.
    await expect(sourceList.getByRole("button")).toHaveCount(4)
    await expect(page.getByRole("group", { name: "流程图.png 索引操作" })).toHaveCount(1)

    // 1. Index PDF -> ready
    await page
      .getByRole("group", { name: "数据清洗.pdf 索引操作", exact: true })
      .getByRole("button")
      .click()
    await expect(
      sourceList.getByRole("button", { name: /数据清洗\.pdf/ }),
    ).toContainText("可检索")
    expect(indexRequests[0]).toEqual({
      sourceId: srcPdfA.id,
      hasActionHeader: true,
      body: null,
    })

    // 2. Index scan PDF -> no_text
    await page
      .getByRole("group", { name: "扫描课件.pdf 索引操作", exact: true })
      .getByRole("button")
      .click()
    await expect(
      sourceList.getByRole("button", { name: /扫描课件\.pdf/ }),
    ).toContainText("无文本")

    // 3. Index Markdown fails once -> refreshes source list -> shows 失败 -> retry succeeds to 可检索
    await page
      .getByRole("group", { name: "表格处理.md 索引操作", exact: true })
      .getByRole("button")
      .click()
    await expect(page.getByTestId("sources-index-error")).toContainText("解析超时")
    await expect(
      sourceList.getByRole("button", { name: /表格处理\.md/ }),
    ).toContainText("失败")
    await page
      .getByRole("group", { name: "表格处理.md 索引操作", exact: true })
      .getByRole("button", { name: "重试", exact: true })
      .click()
    await page.getByRole("dialog", { name: "重新索引" }).getByRole("button", { name: "开始索引" }).click()
    await expect(
      sourceList.getByRole("button", { name: /表格处理\.md/ }),
    ).toContainText("可检索")

    // 4. Normal PDF reading sets saved reading position to page 4
    await sourceList.getByRole("button", { name: /数据清洗\.pdf/ }).click()
    const pdfReader = page.getByLabel("阅读：数据清洗.pdf", { exact: true })
    await expect(pdfReader.getByLabel("当前页码")).toBeEnabled()
    const pageInput = pdfReader.getByLabel("当前页码")
    await pageInput.fill("4")
    await pageInput.press("Enter")
    await expect(pdfReader.getByLabel("数据清洗.pdf 第 4 页")).toBeVisible()
    await page.getByRole("button", { name: "关闭 数据清洗.pdf", exact: true }).click()

    // 5. Open conversation -> renders legacy V1 messages, default mode, empty initial selection, course-scoped sources
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator(`[data-conversation-row-id="${convA.id}"]`).click()

    const thread = page.locator(`[data-conversation-id="${convA.id}"]`)
    await expect(thread).toBeVisible()
    await expect(thread).toContainText("旧版提问：课程涵盖哪些主题？")
    await expect(thread).toContainText("旧版答复：包括数据清洗与表格聚合。")

    const pickerTrigger = thread.getByTestId("composer-sources-trigger")
    const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
    const closePicker = picker.getByRole("button", { name: "关闭资料选择菜单" })
    await pickerTrigger.click()
    await expect(picker.getByRole("radio", { name: "仅限资料" })).toHaveAttribute("aria-checked", "true")
    const clearSources = picker.getByRole("button", { name: "清空", exact: true })
    if (await clearSources.isVisible()) await clearSources.click()
    await closePicker.click()
    await expect(pickerTrigger).toBeVisible()

    // Empty source selection validation in sources_only mode
    await thread.getByLabel("输入课程问题").fill("缺失值怎么处理")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread.getByRole("alert")).toContainText("资料已就绪，尚未勾选")
    await expect(thread.getByRole("button", {name:"选入已就绪资料"})).toBeEnabled()
    await expect(thread.getByLabel("输入课程问题")).toHaveValue("缺失值怎么处理")
    expect(turnRequests).toHaveLength(0)

    // Open source picker: only active-course ready sources (no 扫描课件.pdf, no 流程图.png, no Course B 市场均衡.pdf!)
    await pickerTrigger.click()
    await expect(picker).toContainText("数据清洗.pdf")
    await expect(picker).toContainText("表格处理.md")
    await expect(picker).not.toContainText("扫描课件.pdf")
    await expect(picker).not.toContainText("流程图.png")
    await expect(picker).not.toContainText("市场均衡.pdf")

    await picker.getByLabel(/数据清洗\.pdf/).check()
    await picker.getByLabel(/表格处理\.md/).check()
    await closePicker.click()
    await expect(thread.getByLabel("本次选中的资料")).toContainText("数据清洗.pdf")
    await expect(thread.getByLabel("本次选中的资料")).toContainText("表格处理.md")

    // 6. Ask question -> renders V2 answer with course parts and Tab-reachable citation buttons
    await thread.getByLabel("输入课程问题").fill("删除缺失行和按列合并怎么写？")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread).toContainText("删除缺失行请使用")
    await expect(thread).toContainText("按列横向合并使用")

    const s1Btn = await citationButton(thread, /定位引用 S1：数据清洗\.pdf 第 2 页/)
    const s2Btn = await citationButton(thread, /定位引用 S2：表格处理\.md 第 7–8 行/)
    await expect(s1Btn).toBeVisible()
    await expect(s2Btn).toBeVisible()

    // Verify Tab keyboard access to citation button
    await s1Btn.focus()
    await expect(s1Btn).toBeFocused()

    // 7. Click S1 -> jumps PDF to page 2 (overrides normal resume page 4 for this citation jump)
    await (await citationButton(thread, /定位引用 S1：数据清洗\.pdf 第 2 页/)).click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await expect(pdfReader.getByLabel("数据清洗.pdf 第 2 页")).toBeVisible()
    await expect(pdfReader.getByTestId("reader-citation-located")).toContainText("引用第 2 页")

    // Flip PDF manually to page 4, go back to conversation, click S1 AGAIN -> repeated navigation returns to page 2!
    await pdfReader.getByLabel("当前页码").fill("4")
    await pdfReader.getByLabel("当前页码").press("Enter")
    await expect(pdfReader.getByLabel("数据清洗.pdf 第 4 页")).toBeVisible()
    await page.getByRole("tab", { name: "数据清洗问答" }).click()
    await (await citationButton(thread, /定位引用 S1：数据清洗\.pdf 第 2 页/)).click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await expect(pdfReader.getByLabel("数据清洗.pdf 第 2 页")).toBeVisible()

    // Normal reopen after flipping back to page 4 must use normal reading resume (page 4)
    await pdfReader.getByLabel("当前页码").fill("4")
    await pdfReader.getByLabel("当前页码").press("Enter")
    await page.getByRole("button", { name: "关闭 数据清洗.pdf", exact: true }).click()
    await page.getByRole("tab", { name: /^来源/ }).click()
    await sourceList.getByRole("button", { name: /数据清洗\.pdf/ }).click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("4")

    // 8. Jump to formatted Markdown, then verify the exact CRLF source lines.
    await page.getByRole("tab", { name: "数据清洗问答" }).click()
    await (await citationButton(thread, /定位引用 S2：表格处理\.md 第 7–8 行/)).click()
    const mdReader = page.getByLabel("阅读：表格处理.md", { exact: true })
    await expect(mdReader.getByTestId("reader-citation-located")).toContainText("定位第 7–8 行")
    await expect(mdReader.locator(".sn-reader-markdown [data-markdown-citation]").first()).toBeVisible()
    await mdReader.getByRole("button", { name: "原文行", exact: true }).click()
    const linesList = mdReader.getByRole("list", { name: "原文行视图" })
    await expect(linesList).toBeVisible()
    await expect(linesList.locator('[data-highlighted="true"]')).toHaveCount(2)
    await expect(
      linesList.locator('[data-line-number="7"]'),
    ).toHaveAttribute("data-highlighted", "true")
    await expect(
      linesList.locator('[data-line-number="8"]'),
    ).toHaveAttribute("data-highlighted", "true")

    // Repeated navigation resets the reader to highlighted formatted Markdown.
    await mdReader.getByRole("button", { name: "排版", exact: true }).click()
    await expect(mdReader.getByRole("heading", { name: "表格处理笔记" })).toBeVisible()
    await page.getByRole("tab", { name: "数据清洗问答" }).click()
    await (await citationButton(thread, /定位引用 S2：表格处理\.md 第 7–8 行/)).click()
    await expect(mdReader.locator(".sn-reader-markdown [data-markdown-citation]").first()).toBeVisible()

    // Verify Markdown citation toolbar stays fully readable and interactive at 390px and 320px portrait
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 })
      const mdToolbar = mdReader.getByRole("toolbar", { name: "文档工具栏" })
      const mdPill = mdReader.getByTestId("reader-citation-located")
      await expect(mdToolbar).toHaveClass(/has-citation/)
      await expect(mdPill).toBeVisible()
      await expect(mdPill).toHaveText("定位第 7–8 行")

      const metrics = await mdReader.evaluate((root) => {
        const toolbar = root.querySelector(".sn-reader-toolbar") as HTMLElement
        const meta = root.querySelector(".sn-reader-file-meta") as HTMLElement
        const filenameEl = root.querySelector(".sn-reader-filename") as HTMLElement
        const sizeEl = root.querySelector(".sn-reader-size") as HTMLElement
        const pill = root.querySelector('[data-testid="reader-citation-located"]') as HTMLElement
        const switchRendered = Array.from(root.querySelectorAll("button")).find(
          (b) => b.textContent?.trim() === "排版",
        ) as HTMLElement
        const switchLines = Array.from(root.querySelectorAll("button")).find(
          (b) => b.textContent?.trim() === "原文行",
        ) as HTMLElement
        const downloadLink = root.querySelector("a.sn-reader-link-btn") as HTMLElement
        return {
          docOverflow: document.documentElement.scrollWidth > window.innerWidth,
          toolbarRight: toolbar.getBoundingClientRect().right,
          metaBox: meta.getBoundingClientRect(),
          filenameWidth: filenameEl.getBoundingClientRect().width,
          sizeWidth: sizeEl.getBoundingClientRect().width,
          pillBox: pill.getBoundingClientRect(),
          pillOverflow: pill.scrollWidth > pill.clientWidth + 1,
          switchRenderedBox: switchRendered.getBoundingClientRect(),
          switchLinesBox: switchLines.getBoundingClientRect(),
          downloadBox: downloadLink.getBoundingClientRect(),
        }
      })
      expect(metrics.docOverflow).toBe(false)
      expect(metrics.toolbarRight).toBeLessThanOrEqual(width + 1)
      expect(metrics.filenameWidth).toBeGreaterThan(24)
      expect(metrics.sizeWidth).toBeGreaterThan(20)
      expect(metrics.pillOverflow).toBe(false)
      expect(metrics.pillBox.x).toBeGreaterThanOrEqual(metrics.metaBox.x - 1)
      expect(metrics.pillBox.right).toBeLessThanOrEqual(metrics.metaBox.right + 1)
      expect(metrics.pillBox.right).toBeLessThanOrEqual(width)
      expect(metrics.switchRenderedBox.right).toBeLessThanOrEqual(width)
      expect(metrics.switchLinesBox.right).toBeLessThanOrEqual(width)
      expect(metrics.downloadBox.right).toBeLessThanOrEqual(width)

      await mdReader.getByRole("button", { name: "排版", exact: true }).click()
      await expect(mdReader.getByRole("heading", { name: "表格处理笔记" })).toBeVisible()
      await mdReader.getByRole("button", { name: "原文行", exact: true }).click()
      await expect(mdPill).toBeVisible()
      await expect(mdReader.getByRole("link", { name: "下载原件" })).toBeVisible()
    }
    await page.setViewportSize({ width: 1440, height: 900 })

    // 9. Test insufficient evidence in sources_only, mixed mode, and free mode (empty selected_source_ids)
    await page.getByRole("tab", { name: "数据清洗问答" }).click()
    await thread.getByLabel("输入课程问题").fill("如何用卷积训练图片分类")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread).toContainText("当前所选资料中没有找到足够依据")

    await pickerTrigger.click()
    await picker.getByRole("radio", { name: "智能混合" }).click()
    await closePicker.click()
    await thread.getByLabel("输入课程问题").fill("结合资料和常识说明缺失值")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread).toContainText("离线演示提示：可结合业务样本量判断阈值。")

    await pickerTrigger.click()
    await picker.getByRole("radio", { name: "自由问答" }).click()
    await expect(picker).toContainText("不检索课程资料库")
    await closePicker.click()
    await thread.getByLabel("输入课程问题").fill("自由推导均衡价格")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread).toContainText("自由问答离线演示")
    const lastTurn = turnRequests[turnRequests.length - 1]
    expect(lastTurn.mode).toBe("free")
    expect(lastTurn.selected_source_ids).toEqual([])

    // 10. Pin conversation, reload browser -> V1 and V2 messages both restore cleanly
    await page.getByRole("tab", { name: "数据清洗问答" }).dblclick()
    await page.reload()
    await selectCourse(page, "Python 数据分析")
    await expect(thread).toContainText("旧版答复：包括数据清洗与表格聚合。")
    await expect(thread).toContainText("按列横向合并使用")
    await expect(thread).toContainText("自由问答离线演示")

    expect(upstream.requests).toHaveLength(0)
    expect(pageErrors).toEqual([])
    expect(
      consoleErrors.filter(
        (line) =>
          /Cannot update|Warning:|\[error\]/i.test(line) &&
          !/504 \(Gateway Timeout\)/i.test(line),
      ),
    ).toEqual([])
  })

  testWithCitationProvider("SSE 分帧/CRLF/过期事件隔离、无效传输重试、断流同ID重连与turn_busy、停止后新ID重试与来源失效更新", async ({
    page,
    request,
    upstream,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }
    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "传输容错回归课程" },
    })
    const nb = await nbRes.json()
    const convRes = await request.post(`/api/v1/notebooks/${nb.id}/conversations`, {
      headers,
      data: { title: "SSE 容错会话" },
    })
    const conv = await convRes.json()

    const srcRes = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "transport.txt",
          mimeType: "text/plain",
          buffer: Buffer.from("第一行\r\n第二行：测试传输\r\n", "utf-8"),
        },
      },
    })
    const src = await srcRes.json()

    let sourceVersion = 1
    let sourceStatus = "ready"
    await interceptSourcesOverlay<{ id: string }>(
      page,
      `**/api/v1/notebooks/${nb.id}/sources`,
      (list) =>
        list.map((i) =>
          i.id === src.id
            ? { ...i, index_status: sourceStatus, version: sourceVersion }
            : i,
        ),
    )

    const savedMessages: MockMessageRecord[] = []
    await page.route(
      `**/api/v1/notebooks/${nb.id}/conversations/${conv.id}/messages`,
      async (route) => {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(savedMessages),
        })
      },
    )

    const observedTurns: Array<{ run_id: string; question: string }> = []
    let scenario:
      | "invalid-once-then-split-crlf"
      | "drop-once-then-replay"
      | "drop-then-busy"
      | "cancellable" = "invalid-once-then-split-crlf"
    let attemptInScenario = 0
    const cancelCalls: string[] = []

    await page.route(
      `**/api/v1/notebooks/${nb.id}/conversations/${conv.id}/turns/*/cancel`,
      async (route) => {
        const match = route.request().url().match(/\/turns\/([^/]+)\/cancel$/)
        if (match?.[1]) cancelCalls.push(match[1])
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ run_id: match?.[1] ?? "", state: "cancelled" }),
        })
      },
    )

    await page.route(
      `**/api/v1/notebooks/${nb.id}/conversations/${conv.id}/turns`,
      async (route) => {
        const body = route.request().postDataJSON() as {
          run_id: string
          question: string
        }
        observedTurns.push(body)
        attemptInScenario += 1

        if (scenario === "invalid-once-then-split-crlf") {
          if (attemptInScenario === 1) {
            await route.fulfill({
              status: 200,
              contentType: "application/json",
              body: JSON.stringify({ unexpected: true }),
            })
            return
          }
          const uMsg: MockMessageRecord = {
            id: `u-${body.run_id}`,
            conversation_id: conv.id,
            position: savedMessages.length + 1,
            role: "user",
            content_json: { text: body.question },
            created_at: "2026-11-25T10:20:00Z",
            status: "complete",
          }
          const aMsg: MockMessageRecord = {
            id: `a-${body.run_id}`,
            conversation_id: conv.id,
            position: savedMessages.length + 2,
            role: "assistant",
            content_json: {
              schema_version: 2,
              mode: "sources_only",
              provider: "offline",
              parts: [
                {
                  origin: "course",
                  markdown: "CRLF 分帧测试成功。",
                  citation_ids: ["S1"],
                },
              ],
              citations: [
                {
                  citation_id: "S1",
                  source_id: src.id,
                  source_version: 1,
                  index_version: 1,
                  filename: "transport.txt",
                  locator: { kind: "text", line_start: 2, line_end: 2 },
                  excerpt: "第二行：测试传输",
                  origin: "course",
                },
              ],
            },
            created_at: "2026-11-25T10:20:02Z",
            status: "complete",
          }
          savedMessages.push(uMsg, aMsg)
          const sse = buildSseBytes(
            [
              {
                event: "error",
                data: {
                  run_id: "00000000-0000-4000-8000-000000000000",
                  code: "stale",
                  message: "STALE_EVENT_MUST_IGNORE",
                  retryable: false,
                },
              },
              { event: "status", data: { run_id: body.run_id, stage: "retrieving" } },
              {
                event: "completed",
                data: { run_id: body.run_id, messages: [uMsg, aMsg] },
              },
            ],
            "\r\n",
          )
          await route.fulfill({
            status: 200,
            headers: { "Content-Type": "text/event-stream" },
            body: sse,
          })
          return
        }

        if (scenario === "drop-once-then-replay") {
          if (attemptInScenario === 1) {
            await route.fulfill({
              status: 200,
              headers: { "Content-Type": "text/event-stream" },
              body: buildSseBytes([
                { event: "status", data: { run_id: body.run_id, stage: "answering" } },
              ]),
            })
            return
          }
          const uMsg: MockMessageRecord = {
            id: `u-${body.run_id}`,
            conversation_id: conv.id,
            position: savedMessages.length + 1,
            role: "user",
            content_json: { text: body.question },
            created_at: "2026-11-25T10:21:00Z",
            status: "complete",
          }
          const aMsg: MockMessageRecord = {
            id: `a-${body.run_id}`,
            conversation_id: conv.id,
            position: savedMessages.length + 2,
            role: "assistant",
            content_json: {
              schema_version: 2,
              mode: "sources_only",
              provider: "offline",
              parts: [
                { origin: "course", markdown: "同 ID 重连回放成功。", citation_ids: ["S1"] },
              ],
              citations: [
                {
                  citation_id: "S1",
                  source_id: src.id,
                  source_version: 1,
                  index_version: 1,
                  filename: "transport.txt",
                  locator: { kind: "text", line_start: 1, line_end: 2 },
                  excerpt: "第一行\n第二行：测试传输",
                  origin: "course",
                },
              ],
            },
            created_at: "2026-11-25T10:21:02Z",
            status: "complete",
          }
          savedMessages.push(uMsg, aMsg)
          await route.fulfill({
            status: 200,
            headers: { "Content-Type": "text/event-stream" },
            body: buildSseBytes([
              {
                event: "completed",
                data: { run_id: body.run_id, messages: [uMsg, aMsg] },
              },
            ]),
          })
          return
        }

        if (scenario === "drop-then-busy") {
          if (attemptInScenario === 1) {
            await route.fulfill({
              status: 200,
              headers: { "Content-Type": "text/event-stream" },
              body: buildSseBytes([
                { event: "status", data: { run_id: body.run_id, stage: "retrieving" } },
              ]),
            })
            return
          }
          await route.fulfill({
            status: 409,
            contentType: "application/json",
            body: JSON.stringify({
              detail: { code: "turn_busy", message: "当前会话有提问正在进行。" },
            }),
          })
          return
        }

        // Cancellable turn: stay open on status event until cancelled or aborted
        if (attemptInScenario === 1) {
          await route.fulfill({
            status: 200,
            headers: { "Content-Type": "text/event-stream" },
            body: buildSseBytes([
              { event: "status", data: { run_id: body.run_id, stage: "answering" } },
            ]),
          })
          return
        }
        // After reconnect or on retry with new run_id -> succeed
        const uMsg: MockMessageRecord = {
          id: `u-${body.run_id}`,
          conversation_id: conv.id,
          position: savedMessages.length + 1,
          role: "user",
          content_json: { text: body.question },
          created_at: "2026-11-25T10:22:00Z",
          status: "complete",
        }
        const aMsg: MockMessageRecord = {
          id: `a-${body.run_id}`,
          conversation_id: conv.id,
          position: savedMessages.length + 2,
          role: "assistant",
          content_json: {
            schema_version: 2,
            mode: "sources_only",
            provider: "offline",
            parts: [{ origin: "course", markdown: "取消后新 ID 重试成功。", citation_ids: ["S1"] }],
            citations: [
              {
                citation_id: "S1",
                source_id: src.id,
                source_version: 1,
                index_version: 1,
                filename: "transport.txt",
                locator: { kind: "text", line_start: 1, line_end: 1 },
                excerpt: "第一行",
                origin: "course",
              },
            ],
          },
          created_at: "2026-11-25T10:22:02Z",
          status: "complete",
        }
        savedMessages.push(uMsg, aMsg)
        await route.fulfill({
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
          body: buildSseBytes([
            {
              event: "completed",
              data: { run_id: body.run_id, messages: [uMsg, aMsg] },
            },
          ]),
        })
      },
    )

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator(`[data-conversation-row-id="${conv.id}"]`).click()

    const thread = page.locator(`[data-conversation-id="${conv.id}"]`)
    await thread.getByTestId("composer-sources-trigger").click()
    const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "仅限资料" }).click()
    await picker.getByLabel(/transport\.txt/).check()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()

    // 1. Invalid transport -> preserves input -> Retry uses NEW run_id -> CRLF + stale event ignored -> succeeds
    await thread.getByLabel("输入课程问题").fill("测试无效传输与重连")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread.getByTestId("turn-live-status")).toContainText("有效的事件流")
    await expect(thread.getByLabel("输入课程问题")).toHaveValue("测试无效传输与重连")

    await thread.getByTestId("turn-live-status").getByRole("button", { name: "重试", exact: true }).click()
    await expect(thread).toContainText("CRLF 分帧测试成功。")
    await expect(thread).not.toContainText("STALE_EVENT_MUST_IGNORE")
    expect(observedTurns).toHaveLength(2)
    expect(observedTurns[1].run_id).not.toBe(observedTurns[0].run_id)

    // 2. Ambiguous drop -> single auto-reconnect with EXACT SAME run_id
    scenario = "drop-once-then-replay"
    attemptInScenario = 0
    await thread.getByLabel("输入课程问题").fill("测试断流同 ID 重连")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread).toContainText("同 ID 重连回放成功。")
    expect(observedTurns).toHaveLength(4)
    expect(observedTurns[2].run_id).toBe(observedTurns[3].run_id)

    // 3. Reconnect hits 409 turn_busy -> prompts wait/refresh
    scenario = "drop-then-busy"
    attemptInScenario = 0
    await thread.getByLabel("输入课程问题").fill("测试重连遇忙")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread.getByTestId("turn-live-status")).toContainText("后台处理中")
    await expect(
      thread.getByTestId("turn-live-status").getByRole("button", { name: "刷新历史" }),
    ).toBeVisible()

    // 4. Stop/Cancel and explicit retry with new run_id (simulate slow stream via delayed fulfill)
    await page.unroute(`**/api/v1/notebooks/${nb.id}/conversations/${conv.id}/turns`)
    const slowRuns: string[] = []
    await page.route(
      `**/api/v1/notebooks/${nb.id}/conversations/${conv.id}/turns`,
      async (route) => {
        const body = route.request().postDataJSON() as { run_id: string; question: string }
        slowRuns.push(body.run_id)
        if (slowRuns.length === 1) {
          // Hold response long enough for user to click 停止
          await new Promise((r) => setTimeout(r, 4000))
          await route.abort().catch(() => {})
          return
        }
        const uMsg: MockMessageRecord = {
          id: `u-${body.run_id}`,
          conversation_id: conv.id,
          position: savedMessages.length + 1,
          role: "user",
          content_json: { text: body.question },
          created_at: "2026-11-25T10:25:00Z",
          status: "complete",
        }
        const aMsg: MockMessageRecord = {
          id: `a-${body.run_id}`,
          conversation_id: conv.id,
          position: savedMessages.length + 2,
          role: "assistant",
          content_json: {
            schema_version: 2,
            mode: "sources_only",
            provider: "offline",
            parts: [{ origin: "course", markdown: "停止后新 ID 重试成功。", citation_ids: ["S1"] }],
            citations: [
              {
                citation_id: "S1",
                source_id: src.id,
                source_version: 1,
                index_version: 1,
                filename: "transport.txt",
                locator: { kind: "text", line_start: 1, line_end: 1 },
                excerpt: "第一行",
                origin: "course",
              },
            ],
          },
          created_at: "2026-11-25T10:25:02Z",
          status: "complete",
        }
        await route.fulfill({
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
          body: buildSseBytes([
            { event: "completed", data: { run_id: body.run_id, messages: [uMsg, aMsg] } },
          ]),
        })
      },
    )

    await thread.getByLabel("输入课程问题").fill("测试主动停止与新 ID 重试")
    await thread.getByRole("button", { name: "发送", exact: true }).click()
    await expect(thread.getByTestId("turn-live-status")).toBeVisible()
    await thread
      .getByTestId("turn-live-status")
      .getByRole("button", { name: "停止", exact: true })
      .click()
    await expect(thread.getByTestId("turn-live-status")).toContainText("已停止本次回答")
    expect(cancelCalls).toContain(slowRuns[0])
    await expect(thread.getByLabel("输入课程问题")).toHaveValue("测试主动停止与新 ID 重试")

    await thread
      .getByTestId("turn-live-status")
      .getByRole("button", { name: "重试", exact: true })
      .click()
    await expect(thread).toContainText("停止后新 ID 重试成功。")
    expect(slowRuns).toHaveLength(2)
    expect(slowRuns[1]).not.toBe(slowRuns[0])

    // 5. Source version/status invalidation updates selection and alerts user
    sourceVersion = 2
    await page.getByRole("tab", { name: /^来源/ }).click()
    // Reindex through the actual confirmation dialog so the refreshed version reaches the open conversation.
    await page.route(`**/api/v1/notebooks/${nb.id}/sources/${src.id}/index`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ...src, index_status: "ready", version: 2 }),
      })
    })
    await page
      .getByRole("group", { name: "transport.txt 索引操作", exact: true })
      .getByRole("button")
      .click()
    await page.getByRole("dialog", { name: "重新索引" }).getByRole("button", { name: "开始索引" }).click()
    await expect(thread).toContainText("已移除状态或版本失效的资料：transport.txt")
    await expect(thread.getByLabel("本次选中的资料")).toHaveCount(0)
    expect(upstream.requests).toHaveLength(0)
  })

  testWithCitationProvider("分屏引用导航、不可用引用摘录保留（缺源/版本冲突/越界）、切课过期隔离与手机竖屏布局", async ({
    page,
    request,
    browser,
    upstream,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }

    const nb1Res = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "引用与分屏课程一" },
    })
    const nb1 = await nb1Res.json()
    const nb2Res = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "引用与分屏课程二" },
    })
    const nb2 = await nb2Res.json()

    const conv1Res = await request.post(`/api/v1/notebooks/${nb1.id}/conversations`, {
      headers,
      data: { title: "引用诊断会话" },
    })
    const conv1 = await conv1Res.json()
    const conv2Res = await request.post(`/api/v1/notebooks/${nb2.id}/conversations`, {
      headers,
      data: { title: "课程二会话" },
    })
    const conv2 = await conv2Res.json()

    const pdf = await buildSyntheticPdf(browser, "分屏样本 PDF", [
      "第一页定义。",
      "第二页推导过程。",
    ])
    const upload = async (nbId: string, name: string, mime: string, buf: Buffer) => {
      const res = await request.post(`/api/v1/notebooks/${nbId}/sources`, {
        headers,
        multipart: { file: { name, mimeType: mime, buffer: buf } },
      })
      return res.json()
    }
    const srcPdf = await upload(nb1.id, "split-doc.pdf", "application/pdf", pdf)
    const srcTxt = await upload(
      nb1.id,
      "split-notes.txt",
      "text/plain",
      Buffer.from("第一行文本\n第二行目标文本\n第三行结尾\n", "utf-8"),
    )

    // Mock GET /sources so split-doc.pdf has version 1 initially, then we test version mismatch against v0/v2
    await interceptSourcesOverlay<{ id: string }>(
      page,
      `**/api/v1/notebooks/${nb1.id}/sources`,
      (list) => list.map((item) => ({ ...item, index_status: "ready" })),
    )

    const diagnosticMessages: MockMessageRecord[] = [
      {
        id: "diag-u-1",
        conversation_id: conv1.id,
        position: 1,
        role: "user",
        content_json: { text: "检查各类引用定位与不可用情况" },
        created_at: "2026-11-25T11:00:00Z",
        status: "complete",
      },
      {
        id: "diag-a-1",
        conversation_id: conv1.id,
        position: 2,
        role: "assistant",
        content_json: {
          schema_version: 2,
          mode: "sources_only",
          provider: "offline",
          parts: [
            {
              origin: "course",
              markdown: "可定位引用与四类不可用场景如下。",
              citation_ids: ["S1", "S2", "S3", "S4", "S5"],
            },
          ],
          citations: [
            {
              citation_id: "S1",
              source_id: srcPdf.id,
              source_version: 1,
              index_version: 1,
              filename: "split-doc.pdf",
              locator: { kind: "pdf", page: 2 },
              excerpt: "第二页推导过程。",
              origin: "course",
            },
            {
              citation_id: "S2",
              source_id: srcPdf.id,
              source_version: 1,
              index_version: 1,
              filename: "split-doc.pdf",
              locator: { kind: "pdf", page: 99 },
              excerpt: "越界页码历史摘录：第 99 页。",
              origin: "course",
            },
            {
              citation_id: "S3",
              source_id: srcTxt.id,
              source_version: 1,
              index_version: 1,
              filename: "split-notes.txt",
              locator: { kind: "text", line_start: 50, line_end: 52 },
              excerpt: "越界行号历史摘录：第 50–52 行。",
              origin: "course",
            },
            {
              citation_id: "S4",
              source_id: srcTxt.id,
              source_version: 2,
              index_version: 1,
              filename: "split-notes.txt",
              locator: { kind: "text", line_start: 2, line_end: 2 },
              excerpt: "版本不一致历史摘录：第二行目标文本。",
              origin: "course",
            },
            {
              citation_id: "S5",
              source_id: "00000000-0000-4000-8000-000000000099",
              source_version: 1,
              index_version: 1,
              filename: "已移除讲义.pdf",
              locator: { kind: "pdf", page: 1 },
              excerpt: "缺失资料保留摘录：核心定义。",
              origin: "course",
            },
          ],
        },
        created_at: "2026-11-25T11:00:02Z",
        status: "complete",
      },
    ]

    await page.route("**/api/v1/notebooks/*/conversations/*/messages", async (route) => {
      const match = route.request().url().match(/\/conversations\/([^/]+)\/messages$/)
      const cId = match?.[1] ?? ""
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(cId === conv1.id ? diagnosticMessages : []),
      })
    })

    // Hold the Course 1 request until Course 2 is visible.
    let slowTurnStarted = false
    let slowTurnSettled = false
    let finishSlowTurn!: () => void
    const releaseSlowTurn = new Promise<void>((resolve) => { finishSlowTurn = resolve })
    const staleAnswer = "来自旧课程的延迟请求错误"
    await page.route(
      `**/api/v1/notebooks/${nb1.id}/conversations/${conv1.id}/turns`,
      async (route) => {
        slowTurnStarted = true
        await releaseSlowTurn
        try {
          await route.fulfill({
            status: 503,
            json: { error: { code: "provider_unavailable", message: staleAnswer } },
          })
        } catch {
          // Switching courses may cancel the intercepted browser request before fulfillment.
        } finally {
          slowTurnSettled = true
        }
      },
    )

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "引用与分屏课程一")

    // Open split-notes.txt first, then open 引用诊断会话 and enter horizontal split
    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    await sourceList.getByRole("button", { name: /split-notes\.txt/ }).dblclick()
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator(`[data-conversation-row-id="${conv1.id}"]`).click()
    await page.getByRole("button", { name: "标签菜单 引用诊断会话", exact: true }).click()
    await page.getByRole("menuitem", { name: "左右分屏", exact: true }).click()
    await page.getByRole("dialog", { name: /左右分屏/ }).getByRole("button", { name: /split-notes\.txt/ }).click()

    const pane0 = page.locator('[data-workspace-tab-pane="0"]')
    const pane1 = page.locator('[data-workspace-tab-pane="1"]')
    await expect(pane0.locator(`[data-conversation-id="${conv1.id}"]`)).toBeVisible()
    await expect(pane1.getByText("第二行目标文本")).toBeVisible()

    // Click S1 in left conversation pane -> opens split-doc.pdf at page 2 in right pane while keeping conversation visible on left!
    await (await citationButton(pane0, /定位引用 S1：split-doc\.pdf 第 2 页/)).click()
    await expect(pane0.locator(`[data-conversation-id="${conv1.id}"]`)).toBeVisible()
    await expect(pane1.getByLabel("split-doc.pdf 第 2 页")).toBeVisible()

    // Unavailable Case 1: Out-of-bounds PDF page -> 原文位置不可用 + retained excerpt
    await (await citationButton(pane0, /定位引用 S2：split-doc\.pdf 第 99 页/)).click()
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("原文位置不可用")
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("越界页码历史摘录：第 99 页。")

    // Unavailable Case 2: Out-of-bounds text line -> 原文位置不可用 + retained excerpt
    await (await citationButton(pane0, /定位引用 S3：split-notes\.txt 第 50–52 行/)).click()
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("原文位置不可用")
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("越界行号历史摘录：第 50–52 行。")

    // Unavailable Case 3: Version mismatch -> 原文位置不可用 + retained excerpt
    await (await citationButton(pane0, /定位引用 S4：split-notes\.txt 第 2 行/)).click()
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("原文位置不可用")
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("版本不一致历史摘录：第二行目标文本。")

    // Unavailable Case 4: Missing source -> tab stays open showing 原文位置不可用 + retained excerpt
    await (await citationButton(pane0, /定位引用 S5：已移除讲义\.pdf 第 1 页/)).click()
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("原文位置不可用")
    await expect(pane1.getByTestId("reader-citation-unavailable")).toContainText("缺失资料保留摘录：核心定义。")

    // Stale scope check: start slow turn in Course 1, immediately switch to Course 2
    await pane0.getByTestId("composer-sources-trigger").click()
    await pane0.getByRole("radio", { name: "自由问答" }).click()
    await pane0.getByRole("button", { name: "关闭资料选择菜单" }).click()
    await pane0.getByLabel("输入课程问题").fill("切课前发出的慢请求")
    await pane0.getByRole("button", { name: "发送", exact: true }).click()
    const thread2 = page.locator(`[data-conversation-id="${conv2.id}"]`)
    try {
      await expect.poll(() => slowTurnStarted).toBe(true)
      await selectCourse(page, "引用与分屏课程二")
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator(`[data-conversation-row-id="${conv2.id}"]`).click()
      await expect(thread2).toBeVisible()
    } finally {
      finishSlowTurn()
    }
    await expect.poll(() => slowTurnSettled).toBe(true)
    await expect(thread2).not.toContainText("切课前发出的慢请求")
    await expect(thread2).not.toContainText("已移除讲义")
    await expect(thread2).not.toContainText(staleAnswer)
    expect(upstream.requests).toHaveLength(0)

    // Switch back to Course 1 and verify Portrait mobile layout (390x844)
    await selectCourse(page, "引用与分屏课程一")
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "single")

    // Check Sources pane on mobile portrait (no horizontal overflow)
    const mobileNavigation = page.getByRole("navigation", { name: "主导航" })
    await mobileNavigation.getByRole("button", { name: "来源", exact: true }).click()
    await page.getByRole("tab", { name: /^来源/ }).click()
    await expect(page.locator("#sn-sources-pane")).toBeVisible()
    await expect(
      page.getByRole("group", { name: "split-doc.pdf 索引操作", exact: true }).getByRole("button"),
    ).toBeVisible()
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true)

    // Check Workspace conversation Q&A + input font size >= 16px + citation jump on portrait mobile
    await mobileNavigation.getByRole("button", { name: "工作区", exact: true }).click()
    await page.getByRole("tab", { name: "引用诊断会话" }).click()
    const mobileThread = page.locator(`[data-conversation-id="${conv1.id}"]`)
    await expect(mobileThread.getByLabel("输入课程问题")).toBeVisible()
    const textareaFontSize = await mobileThread
      .getByLabel("输入课程问题")
      .evaluate((el) => Number.parseFloat(getComputedStyle(el).fontSize))
    expect(textareaFontSize).toBeGreaterThanOrEqual(16)
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true)

    // Clicking S1 on mobile portrait switches to split-doc.pdf page 2 cleanly without overflow
    await (await citationButton(mobileThread, /定位引用 S1：split-doc\.pdf 第 2 页/)).click()
    await expect(page.getByLabel("split-doc.pdf 第 2 页", { exact: true })).toBeVisible()
    const mobilePdfPill = page
      .getByLabel("阅读：split-doc.pdf", { exact: true })
      .getByTestId("reader-citation-located")
    await expect(mobilePdfPill).toHaveText("引用第 2 页")
    expect(
      await mobilePdfPill.evaluate((el) => ({
        clipped: el.scrollWidth > el.clientWidth + 1,
        right: el.getBoundingClientRect().right,
      })),
    ).toEqual({
      clipped: false,
      right: expect.any(Number),
    })
    expect((await mobilePdfPill.boundingBox())!.x).toBeGreaterThanOrEqual(0)
    expect((await mobilePdfPill.boundingBox())!.x + (await mobilePdfPill.boundingBox())!.width).toBeLessThanOrEqual(390)
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true)
  })
})
