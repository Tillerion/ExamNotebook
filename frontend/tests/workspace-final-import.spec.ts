import { expect, test } from "@playwright/test"

test("单文件导入打开临时标签、单文件失败重试与批量混杂导入/去重/单独重试不切换阅读器", async ({
  page,
  request,
  browser,
}, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  const courseRes = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: `Phase1终版批量导入验收-${testInfo.repeatEachIndex}` },
  })
  expect(courseRes.status()).toBe(201)
  const course = await courseRes.json()
  const sourcesApiPath = `/api/v1/notebooks/${course.id}/sources`

  // Create synthetic PNG fixture via Chromium
  const fixturePage = await browser.newPage({
    viewport: { width: 320, height: 200 },
  })
  await fixturePage.setContent(
    `<div style="padding:16px;background:#ffffff"><h1>Synthetic Diagram</h1></div>`,
  )
  const pngBuffer = await fixturePage.screenshot()
  await fixturePage.close()

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: course.title, exact: true }).click()

  // Empty course state is distinct before any upload
  await expect(page.locator('[data-empty-kind="empty-course"]')).toBeVisible()

  const fileInput = page.getByLabel("选择要导入的资料文件")
  const initialMdContent = Buffer.from(
    "# 基线阅读文档\n\nsecret-content-only-phrase\n",
  )

  // 1. Ordinary single-file import opens a temporary tab in the reader
  await fileInput.setInputFiles({
    name: "Baseline_Reader.md",
    mimeType: "text/markdown",
    buffer: initialMdContent,
  })
  await expect(
    page.getByRole("heading", { name: "基线阅读文档" }),
  ).toBeVisible()
  await expect(
    page
      .locator('.sn-browser-tab[data-tab-kind="source"]')
      .filter({ hasText: "Baseline_Reader.md" }),
  ).toHaveAttribute("data-pinned", "false")

  // 2. Single-file failure preserves single-file error + retry, and retry opens temporary tab
  let failSingleOnce = true
  await page.route(`**${sourcesApiPath}`, async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue()
      return
    }
    const postBody = route.request().postDataBuffer()?.toString("utf8") ?? ""
    if (failSingleOnce && postBody.includes("single-retry.txt")) {
      failSingleOnce = false
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({
          detail: { code: "transient_error", message: "模拟单文件临时中断" },
        }),
      })
      return
    }
    await route.continue()
  })

  await fileInput.setInputFiles({
    name: "single-retry.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("单文件重试成功正文"),
  })
  await expect(page.getByText("模拟单文件临时中断")).toBeVisible()
  // Reader still shows Baseline_Reader.md while single-retry.txt failed
  await expect(
    page.getByRole("heading", { name: "基线阅读文档" }),
  ).toBeVisible()
  await page
    .locator(".sn-sources-error")
    .getByRole("button", { name: "重试", exact: true })
    .click()
  await expect(page.getByText("单文件重试成功正文", { exact: true })).toBeVisible()
  await expect(
    page
      .locator('.sn-browser-tab[data-tab-kind="source"]')
      .filter({ hasText: "single-retry.txt" }),
  ).toHaveAttribute("data-pinned", "false")

  // Switch reader back to Baseline_Reader.md and verify batch leaves it completely untouched
  await page
    .getByRole("list", { name: "来源文件列表" })
    .getByRole("button", { name: /Baseline_Reader\.md/ })
    .click()
  await expect(
    page.getByRole("heading", { name: "基线阅读文档" }),
  ).toBeVisible()

  // 3. Multi-file picker batch:
  //    - 2 valid files (Batch_Note.md, 表格数据_Week2.csv)
  //    - 1 real duplicate_source (identical content to Baseline_Reader.md)
  //    - 1 real backend 415 invalid file (corrupt.pdf)
  //    - 1 simulated non-duplicate 409 (insufficient_space) -> MUST map to failed, NOT duplicate!
  //    - 1 simulated transient 500 -> retryable individually without navigation
  let activeUploads = 0
  let maxUploadConcurrency = 0
  let failSpaceOnce = true
  let failTransientOnce = true

  await page.unroute(`**${sourcesApiPath}`)
  await page.route(`**${sourcesApiPath}`, async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue()
      return
    }
    activeUploads += 1
    maxUploadConcurrency = Math.max(maxUploadConcurrency, activeUploads)
    const bodyText = route.request().postDataBuffer()?.toString("utf8") ?? ""
    try {
      if (failSpaceOnce && bodyText.includes("space-409-retry.txt")) {
        failSpaceOnce = false
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({
            detail: {
              code: "insufficient_space",
              message: "工作区磁盘剩余空间不足，无法导入该文件。",
            },
          }),
        })
        return
      }
      if (failTransientOnce && bodyText.includes("transient-retry.txt")) {
        failTransientOnce = false
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({
            detail: { code: "temp_io", message: "模拟批量单项临时失败" },
          }),
        })
        return
      }
      await route.continue()
    } finally {
      activeUploads -= 1
    }
  })

  await fileInput.setInputFiles([
    {
      name: "Batch_Note.md",
      mimeType: "text/markdown",
      buffer: Buffer.from("# 批量导入讲义\n\n第一份有效批量文件。\n"),
    },
    {
      name: "表格数据_Week2.csv",
      mimeType: "text/csv",
      buffer: Buffer.from("项目,数值\nA,10\nB,20\n"),
    },
    {
      name: "dup-copy.md",
      mimeType: "text/markdown",
      buffer: initialMdContent,
    },
    {
      name: "corrupt.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.from("NOT A REAL PDF HEADER"),
    },
    {
      name: "space-409-retry.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("非重复409重试后成功"),
    },
    {
      name: "transient-retry.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("批量单项重试成功"),
    },
  ])

  // Concise counts: 2 imported, 1 duplicate (ONLY duplicate_source), 3 failed (415 + non-dup 409 + 500)
  await expect(page.getByTestId("sources-batch-counts")).toHaveText(
    "已导入 2 · 重复 1 · 失败 3",
  )
  expect(maxUploadConcurrency).toBe(1)

  // Current reader MUST remain untouched (still Baseline_Reader.md!)
  await expect(
    page.getByRole("heading", { name: "基线阅读文档" }),
  ).toBeVisible()
  await expect(
    page.getByRole("tab", { name: "Baseline_Reader.md", exact: true }),
  ).toHaveAttribute("aria-selected", "true")

  // Failed list contains corrupt.pdf, space-409-retry.txt, transient-retry.txt (NOT dup-copy.md)
  const failedList = page.getByRole("list", { name: "导入失败文件列表" })
  await expect(failedList.locator("li")).toHaveCount(3)
  await expect(failedList).not.toContainText("dup-copy.md")

  // Individual retry of space-409-retry.txt succeeds WITHOUT navigating away from Baseline_Reader.md
  await page.getByRole("button", { name: "重试导入 space-409-retry.txt" }).click()
  await expect(page.getByTestId("sources-batch-counts")).toHaveText(
    "已导入 3 · 重复 1 · 失败 2",
  )
  await expect(
    page.getByRole("heading", { name: "基线阅读文档" }),
  ).toBeVisible()

  // Individual retry of transient-retry.txt succeeds WITHOUT navigating away
  await page.getByRole("button", { name: "重试导入 transient-retry.txt" }).click()
  await expect(page.getByTestId("sources-batch-counts")).toHaveText(
    "已导入 4 · 重复 1 · 失败 1",
  )
  await expect(
    page.getByRole("heading", { name: "基线阅读文档" }),
  ).toBeVisible()
  await expect(failedList.locator("li")).toHaveCount(1)
  await expect(failedList).toContainText("corrupt.pdf")

  await page.unroute(`**${sourcesApiPath}`)

  // 4. OS multi-file drag-and-drop onto SourcesPanel (1 new PNG + 1 duplicate MD)
  await page.locator(".sn-sources-panel").evaluate(
    (panel, { pngBytes, dupText }) => {
      const dt = new DataTransfer()
      dt.items.add(
        new File([new Uint8Array(pngBytes)], "Dropped_Chart.png", {
          type: "image/png",
        }),
      )
      dt.items.add(
        new File([dupText], "dropped-dup.md", { type: "text/markdown" }),
      )
      panel.dispatchEvent(
        new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt }),
      )
      panel.dispatchEvent(
        new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }),
      )
    },
    {
      pngBytes: Array.from(pngBuffer),
      dupText: initialMdContent.toString("utf8"),
    },
  )

  await expect(page.getByTestId("sources-batch-counts")).toHaveText(
    "已导入 1 · 重复 1 · 失败 0",
  )
  // Current reader STILL untouched after multi-file drop
  await expect(
    page.getByRole("heading", { name: "基线阅读文档" }),
  ).toBeVisible()

  // Verify real backend persistence has all 7 unique imported sources
  const persistedRes = await request.get(sourcesApiPath)
  expect(persistedRes.ok()).toBeTruthy()
  const persisted = (await persistedRes.json()) as Array<{ filename: string }>
  expect(persisted.map((s) => s.filename).sort()).toEqual(
    [
      "Baseline_Reader.md",
      "Batch_Note.md",
      "Dropped_Chart.png",
      "single-retry.txt",
      "space-409-retry.txt",
      "transient-retry.txt",
      "表格数据_Week2.csv",
    ].sort(),
  )

  // Uploads trigger legitimate background GETs until indexing settles. Measure
  // only the filter interactions, with every persisted row already displayed.
  const sourceList = page.getByRole("list", { name: "来源文件列表" })
  await expect(sourceList.locator("li")).toHaveCount(7)
  await expect(sourceList.locator('[data-index-status="indexing"]')).toHaveCount(0, { timeout: 30000 })

  // 5. Immediate case-insensitive filename filter, independent of cache, no content indexing
  let listGetCount = 0
  await page.route(`**${sourcesApiPath}`, async (route) => {
    if (route.request().method() === "GET") {
      listGetCount += 1
    }
    await route.continue()
  })

  const filterBox = page.getByRole("searchbox", { name: "按文件名筛选来源" })
  await expect(sourceList.locator("li")).toHaveCount(7)

  await filterBox.fill("week2")
  await expect(sourceList.locator("li")).toHaveCount(1)
  await expect(sourceList).toContainText("表格数据_Week2.csv")

  await filterBox.fill("DROPPED")
  await expect(sourceList.locator("li")).toHaveCount(1)
  await expect(sourceList).toContainText("Dropped_Chart.png")

  // Searching text that exists ONLY in file content must yield distinct no-results state
  await filterBox.fill("secret-content-only-phrase")
  await expect(page.locator('[data-empty-kind="no-matches"]')).toBeVisible()
  await expect(page.locator('[data-empty-kind="empty-course"]')).toHaveCount(0)

  // Clear restores full cached list with zero extra GET requests
  await page.locator('[data-empty-kind="no-matches"]').getByRole("button", { name: "清除筛选" }).click()
  await expect(sourceList.locator("li")).toHaveCount(7)
  expect(listGetCount).toBe(0)
  await page.unroute(`**${sourcesApiPath}`)
})

test("列表拉取与上传竞态不丢行、切换课程中止队列不串课、深浅主题与130%窄屏无溢出", async ({
  page,
  request,
}, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  const nbARes = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: `竞态与切课课程A-${testInfo.repeatEachIndex}` },
  })
  const nbA = await nbARes.json()
  const nbBRes = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: `竞态与切课课程B-${testInfo.repeatEachIndex}` },
  })
  const nbB = await nbBRes.json()

  // Seed 1 existing file in Course A via API so stale GET returns a non-empty snapshot
  const seedRes = await request.post(`/api/v1/notebooks/${nbA.id}/sources`, {
    headers,
    multipart: {
      file: {
        name: "seeded-old.txt",
        mimeType: "text/plain",
        buffer: Buffer.from("已存在的旧文件"),
      },
    },
  })
  expect(seedRes.status()).toBe(201)

  // 1. Race protection: hold initial GET /sources for Course A until AFTER an upload completes
  let releaseDelayedGet!: () => void
  const delayedGetGate = new Promise<void>((resolve) => {
    releaseDelayedGet = resolve
  })
  let interceptedFirstGet = false
  let firstGetResolved = false

  await page.route(`**/api/v1/notebooks/${nbA.id}/sources`, async (route) => {
    if (route.request().method() === "GET" && !interceptedFirstGet) {
      interceptedFirstGet = true
      const response = await route.fetch()
      const snapshotBody = await response.body()
      await delayedGetGate
      await route.fulfill({
        status: response.status(),
        headers: response.headers(),
        body: snapshotBody,
      })
      firstGetResolved = true
      return
    }
    await route.continue()
  })

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: nbA.title, exact: true }).click()

  // Wait until the initial GET is intercepted & paused before upload
  await expect.poll(() => interceptedFirstGet).toBe(true)

  // Upload a new file while the older GET is still in flight
  await page.getByLabel("选择要导入的资料文件").setInputFiles({
    name: "uploaded-during-get.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("拉取期间上传的新文件"),
  })
  await expect(page.getByText("拉取期间上传的新文件", { exact: true })).toBeVisible()

  // Now release the stale pre-upload GET snapshot
  releaseDelayedGet()
  await expect.poll(() => firstGetResolved).toBe(true)

  // Both the newly uploaded file AND the seeded file MUST remain visible (no lost row!)
  const sourceList = page.getByRole("list", { name: "来源文件列表" })
  await expect(sourceList).toContainText("uploaded-during-get.txt")
  await expect(sourceList).toContainText("seeded-old.txt")
  await expect(sourceList.locator("li")).toHaveCount(2)

  await page.unroute(`**/api/v1/notebooks/${nbA.id}/sources`)

  // 2. Course switch during batch upload aborts in-flight upload and NEVER sends pending files to Course B
  const postedFilesA: string[] = []
  const postedFilesB: string[] = []
  let firstBatchPostStarted = false

  await page.route(`**/api/v1/notebooks/${nbA.id}/sources`, async (route) => {
    if (route.request().method() === "POST") {
      const text = route.request().postDataBuffer()?.toString("utf8") ?? ""
      const match = text.match(/filename="([^"]+)"/)
      postedFilesA.push(match?.[1] ?? "unknown")
      firstBatchPostStarted = true
      // Hold long enough for the user to switch courses and trigger AbortController
      await new Promise((resolve) => setTimeout(resolve, 4000))
      await route.abort().catch(() => {})
      return
    }
    await route.continue()
  })

  await page.route(`**/api/v1/notebooks/${nbB.id}/sources`, async (route) => {
    if (route.request().method() === "POST") {
      const text = route.request().postDataBuffer()?.toString("utf8") ?? ""
      const match = text.match(/filename="([^"]+)"/)
      postedFilesB.push(match?.[1] ?? "unknown")
    }
    await route.continue()
  })

  await page.getByLabel("选择要导入的资料文件").setInputFiles([
    { name: "switch-1.txt", mimeType: "text/plain", buffer: Buffer.from("s1") },
    { name: "switch-2.txt", mimeType: "text/plain", buffer: Buffer.from("s2") },
    { name: "switch-3.txt", mimeType: "text/plain", buffer: Buffer.from("s3") },
  ])

  await expect.poll(() => firstBatchPostStarted).toBe(true)

  // Switch immediately to Course B while batch is in flight
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: nbB.title, exact: true }).click()
  await expect(page.locator('[data-empty-kind="empty-course"]')).toBeVisible()

  // Wait briefly to be certain no queued files fire after switch
  await page.waitForTimeout(400)
  expect(postedFilesA).toEqual(["switch-1.txt"])
  expect(postedFilesB).toEqual([])

  // Confirm Course B has zero sources in real backend
  const nbBSourcesRes = await request.get(`/api/v1/notebooks/${nbB.id}/sources`)
  expect(nbBSourcesRes.ok()).toBeTruthy()
  expect(await nbBSourcesRes.json()).toEqual([])

  await page.unroute(`**/api/v1/notebooks/${nbA.id}/sources`)
  await page.unroute(`**/api/v1/notebooks/${nbB.id}/sources`)

  // 3. Dark theme + 130% scale + narrow viewport 390x844 visual/overflow check
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("button", { name: "深色" }).click()
  await page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true }).fill("130")
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-scale", "1.3")
  await page.getByRole("button", { name: "关闭设置" }).click()

  await page.setViewportSize({ width: 390, height: 844 })
  await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源", exact: true }).click()
  await page.getByRole("tab", { name: /^来源/ }).click()
  await expect(
    page.getByRole("searchbox", { name: "按文件名筛选来源" }),
  ).toBeVisible()

  const noOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth,
  )
  expect(noOverflow).toBe(true)
})
