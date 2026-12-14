import { expect, test, type Browser, type Page } from "@playwright/test"

const READING_KEY_PREFIX = "examnotebook.readingPosition.v1:"

function readingKey(notebookId: string, sourceId: string, version: number): string {
  return `${READING_KEY_PREFIX}${JSON.stringify([notebookId, sourceId, version])}`
}

async function buildMultipagePdf(
  browser: Browser,
  title: string,
  pageCount: number,
): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 480, height: 320 } })
  const sections = Array.from({ length: pageCount }, (_, idx) => {
    const pageNum = idx + 1
    const style = idx === 0 ? "" : ' style="break-before: page"'
    return `<section${style}><h1>${title}</h1><p>Page ${pageNum} of ${pageCount}</p></section>`
  }).join("")
  await fixture.setContent(sections)
  const pdf = await fixture.pdf({ format: "A4" })
  await fixture.close()
  return pdf
}

async function buildSamplePng(browser: Browser): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 240, height: 160 } })
  await fixture.setContent(
    `<div style="background:#eef5f2;padding:16px"><strong>Diagram Fixture</strong></div>`,
  )
  const png = await fixture.screenshot()
  await fixture.close()
  return png
}

async function selectCourse(page: Page, courseTitle: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: new RegExp(courseTitle) }).click()
}

function readerOf(page: Page, filename: string) {
  return page.getByLabel(`阅读：${filename}`, { exact: true })
}

test.describe("Phase 1 终版：PDF 与 Office 分页阅读位置恢复", () => {
  test("多页 PDF 在临时替换、关闭重开、刷新恢复、跨课隔离及缩放与其它格式并存下准确恢复页码", async ({
    page,
    request,
    browser,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }

    const courseARes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "阅读位置课程甲" },
    })
    expect(courseARes.status()).toBe(201)

    const courseBRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "阅读位置课程乙" },
    })
    expect(courseBRes.status()).toBe(201)

    const pdfFourPages = await buildMultipagePdf(browser, "Course Handout A", 4)
    const pdfThreePages = await buildMultipagePdf(browser, "Course Handout B", 3)
    const samplePng = await buildSamplePng(browser)

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "阅读位置课程甲")

    const upload = page.getByLabel("选择要导入的资料文件")
    await upload.setInputFiles({
      name: "lecture-a.pdf",
      mimeType: "application/pdf",
      buffer: pdfFourPages,
    })
    const readerA = readerOf(page, "lecture-a.pdf")
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("1")

    // Navigate lecture-a.pdf to page 3 and verify zoom still works normally
    const nextBtn = readerA.getByRole("button", { name: "下一页", exact: true })
    await nextBtn.click()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("2")
    await nextBtn.click()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("3")
    await expect(readerA.getByLabel("lecture-a.pdf 第 3 页")).toBeVisible()

    await readerA.getByRole("button", { name: "放大", exact: true }).click()
    await expect(readerA.getByRole("button", { name: "重置缩放" })).toBeVisible()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("3")

    // Upload other formats + second PDF (replaces ephemeral source tab)
    await upload.setInputFiles({
      name: "summary.md",
      mimeType: "text/markdown",
      buffer: Buffer.from("# 课程摘要\n\nMarkdown 阅读保持正常。\n", "utf-8"),
    })
    await expect(page.getByRole("heading", { name: "课程摘要" })).toBeVisible()

    await upload.setInputFiles({
      name: "diagram.png",
      mimeType: "image/png",
      buffer: samplePng,
    })
    await expect(page.getByRole("img", { name: "diagram.png" })).toBeVisible()

    await upload.setInputFiles({
      name: "lecture-b.pdf",
      mimeType: "application/pdf",
      buffer: pdfThreePages,
    })
    const readerB = readerOf(page, "lecture-b.pdf")
    await expect(readerB.getByLabel("当前页码")).toBeEnabled()
    await readerB.getByRole("button", { name: "下一页", exact: true }).click()
    await expect(readerB.getByLabel("当前页码")).toHaveValue("2")
    await expect(readerB.getByLabel("lecture-b.pdf 第 2 页")).toBeVisible()

    // Reopen lecture-a.pdf after temporary tab replacement -> resumes page 3 with clean 100% zoom
    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    await sourceList.getByRole("button", { name: /lecture-a\.pdf/ }).click()
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("3")
    await expect(readerA.getByLabel("lecture-a.pdf 第 3 页")).toBeVisible()
    await expect(readerA.getByRole("button", { name: "重置缩放" })).toHaveCount(0)

    // Close tab and reopen -> still resumes page 3
    await page.getByRole("button", { name: "关闭 lecture-a.pdf", exact: true }).click()
    await expect(page.getByRole("tab", { name: "lecture-a.pdf", exact: true })).toHaveCount(0)
    await sourceList.getByRole("button", { name: /lecture-a\.pdf/ }).click()
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("3")

    // Pin lecture-a.pdf, reload browser -> pinned tab auto-restores page 3, ephemeral lecture-b.pdf restores page 2
    await sourceList.getByRole("button", { name: /lecture-a\.pdf/ }).dblclick()
    await expect(page.locator('.sn-browser-tab[data-pinned="true"]')).toHaveCount(1)

    await page.reload()
    await selectCourse(page, "阅读位置课程甲")
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("3")
    await expect(readerA.getByLabel("lecture-a.pdf 第 3 页")).toBeVisible()

    await sourceList.getByRole("button", { name: /lecture-b\.pdf/ }).click()
    await expect(readerB.getByLabel("当前页码")).toBeEnabled()
    await expect(readerB.getByLabel("当前页码")).toHaveValue("2")
    await expect(readerB.getByLabel("lecture-b.pdf 第 2 页")).toBeVisible()

    // Course isolation: same filename/bytes uploaded in Course B must start on page 1
    await selectCourse(page, "阅读位置课程乙")
    await upload.setInputFiles({
      name: "lecture-a.pdf",
      mimeType: "application/pdf",
      buffer: pdfFourPages,
    })
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("1")

    // Navigate Course B's lecture-a.pdf to page 4 via page input
    const pageInput = readerA.getByLabel("当前页码")
    await pageInput.fill("4")
    await pageInput.press("Enter")
    await expect(pageInput).toHaveValue("4")
    await expect(readerA.getByLabel("lecture-a.pdf 第 4 页")).toBeVisible()

    // Switch back to Course A -> Course A's lecture-a.pdf remains at page 3
    await selectCourse(page, "阅读位置课程甲")
    await page.getByRole("tab", { name: "lecture-a.pdf", exact: true }).click()
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("3")

    // Explicitly returning to page 1 in Course B persists page 1 across reload
    await selectCourse(page, "阅读位置课程乙")
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("4")
    await readerA.getByLabel("当前页码").fill("1")
    await readerA.getByLabel("当前页码").press("Enter")
    await expect(readerA.getByLabel("当前页码")).toHaveValue("1")

    await page.reload()
    await selectCourse(page, "阅读位置课程乙")
    await sourceList.getByRole("button", { name: /lecture-a\.pdf/ }).click()
    await expect(readerA.getByLabel("当前页码")).toBeEnabled()
    await expect(readerA.getByLabel("当前页码")).toHaveValue("1")
  })

  test("加载中断、报错重试、过期异步任务、越界钳制、畸形输入与版本隔离行为正确", async ({
    page,
    request,
    browser,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "阅读位置边界验证" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    const pdfThreePages = await buildMultipagePdf(browser, "Policy Doc", 3)
    const pdfTwoPages = await buildMultipagePdf(browser, "Fast Second Doc", 2)

    const uploadRes = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "policy.pdf",
          mimeType: "application/pdf",
          buffer: pdfThreePages,
        },
      },
    })
    expect(uploadRes.status()).toBe(201)
    const source = await uploadRes.json()

    const uploadFastRes = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "fast-second.pdf",
          mimeType: "application/pdf",
          buffer: pdfTwoPages,
        },
      },
    })
    expect(uploadFastRes.status()).toBe(201)

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "阅读位置边界验证")

    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    const policyReader = readerOf(page, "policy.pdf")
    const fastReader = readerOf(page, "fast-second.pdf")

    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByLabel("当前页码")).toBeEnabled()
    await policyReader.getByRole("button", { name: "下一页", exact: true }).click()
    await expect(policyReader.getByLabel("当前页码")).toHaveValue("2")

    // 1) Error must NOT overwrite saved page 2 with page 1; retry resumes page 2
    let previewUnavailable = true
    let rejectedPreviewRequests = 0
    await page.route(`**/api/v1/notebooks/${nb.id}/sources/${source.id}/file`, async (route) => {
      if (previewUnavailable) {
        rejectedPreviewRequests += 1
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            detail: { code: "temporary_error", message: "模拟暂时不可用" },
          }),
        })
        return
      }
      await route.continue()
    })

    await page.reload()
    await selectCourse(page, "阅读位置边界验证")
    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByRole("alert")).toBeVisible()
    expect(rejectedPreviewRequests).toBeGreaterThan(1)
    previewUnavailable = false
    await policyReader.getByRole("button", { name: "重试", exact: true }).click()
    await expect(policyReader.getByLabel("当前页码")).toBeEnabled()
    await expect(policyReader.getByLabel("当前页码")).toHaveValue("2")
    await page.unroute(`**/api/v1/notebooks/${nb.id}/sources/${source.id}/file`)

    // 2) Closing tab during loading + rapid switch ignores stale async load and preserves saved page 2
    let releaseSlowPdf: (() => void) | null = null
    await page.route(`**/api/v1/notebooks/${nb.id}/sources/${source.id}/file`, async (route) => {
      await new Promise<void>((resolve) => {
        releaseSlowPdf = resolve
      })
      await route.continue().catch(() => {})
    })

    await page.reload()
    await selectCourse(page, "阅读位置边界验证")
    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByText("正在读取 PDF 文档…")).toBeVisible()

    // Switch immediately to fast-second.pdf before policy.pdf finishes
    await sourceList.getByRole("button", { name: /fast-second\.pdf/ }).click()
    await expect(fastReader.getByLabel("当前页码")).toBeEnabled()
    await expect(fastReader.getByLabel("fast-second.pdf 第 1 页")).toBeVisible()
    await fastReader.getByRole("button", { name: "下一页", exact: true }).click()
    await expect(fastReader.getByLabel("当前页码")).toHaveValue("2")

    // Release slow response late -> ignored; both files retain their own positions
    releaseSlowPdf?.()
    await page.unroute(`**/api/v1/notebooks/${nb.id}/sources/${source.id}/file`)
    await expect(fastReader.getByLabel("fast-second.pdf 第 2 页")).toBeVisible()

    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByLabel("当前页码")).toBeEnabled()
    await expect(policyReader.getByLabel("当前页码")).toHaveValue("2")

    // 3) Out-of-range saved page (99 on 3-page PDF) clamps to page 3 after page count is learned
    const v1Key = readingKey(nb.id, source.id, 1)
    const v2Key = readingKey(nb.id, source.id, 2)
    await page.evaluate(([k]) => window.localStorage.setItem(k, "99"), [v1Key])

    await page.reload()
    await selectCourse(page, "阅读位置边界验证")
    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByLabel("当前页码")).toBeEnabled()
    await expect(policyReader.getByLabel("当前页码")).toHaveValue("3")
    await expect(policyReader.getByLabel("policy.pdf 第 3 页")).toBeVisible()

    // 4) Malformed saved entry is rejected and safely falls back to page 1
    await page.evaluate(([k]) => window.localStorage.setItem(k, "2.5"), [v1Key])
    await page.reload()
    await selectCourse(page, "阅读位置边界验证")
    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByLabel("当前页码")).toBeEnabled()
    await expect(policyReader.getByLabel("当前页码")).toHaveValue("1")

    // 5) Version scoping: v1 at page 2 and v2 at page 3 remain isolated
    await page.evaluate(
      ([k1, k2]) => {
        window.localStorage.setItem(k1, "2")
        window.localStorage.setItem(k2, "3")
      },
      [v1Key, v2Key],
    )

    await page.route(`**/api/v1/notebooks/${nb.id}/sources`, async (route) => {
      if (route.request().method() !== "GET") {
        await route.continue()
        return
      }
      const upstream = await route.fetch()
      const items = (await upstream.json()) as Array<Record<string, unknown>>
      const patched = items.map((item) =>
        item.id === source.id ? { ...item, version: 2 } : item,
      )
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(patched),
      })
    })

    await page.reload()
    await selectCourse(page, "阅读位置边界验证")
    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByLabel("当前页码")).toBeEnabled()
    await expect(policyReader.getByLabel("当前页码")).toHaveValue("3")
    await page.unroute(`**/api/v1/notebooks/${nb.id}/sources`)

    await page.reload()
    await selectCourse(page, "阅读位置边界验证")
    await sourceList.getByRole("button", { name: /policy\.pdf/ }).click()
    await expect(policyReader.getByLabel("当前页码")).toBeEnabled()
    await expect(policyReader.getByLabel("当前页码")).toHaveValue("2")
  })

  test("真实多页 Office 文档经本地 LibreOffice 分页预览后记住并恢复页码", async ({
    page,
    request,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "Office 分页阅读恢复" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    // Synthetic 3-page RTF document (kind="document") using explicit \page breaks
    const rtfBody = Buffer.from(
      "{\\rtf1\\ansi\\deff0 ExamNotebook Office Page 1\\par\\page ExamNotebook Office Page 2\\par\\page ExamNotebook Office Page 3\\par}",
      "ascii",
    )
    const uploadRes = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "handout-office.rtf",
          mimeType: "application/rtf",
          buffer: rtfBody,
        },
      },
    })
    expect(uploadRes.status()).toBe(201)
    const officeSource = await uploadRes.json()

    // Probe preview conversion; skip cleanly only if LibreOffice is unavailable on host
    const previewProbe = await request.get(
      `/api/v1/notebooks/${nb.id}/sources/${officeSource.id}/preview.pdf`,
    )
    if (previewProbe.status() === 503) {
      test.skip(true, "本机未检测到可用 LibreOffice，跳过真实 Office 分页恢复测试")
    }
    expect(previewProbe.status()).toBe(200)

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "Office 分页阅读恢复")

    const sourceList = page.getByRole("list", { name: "来源文件列表" })
    const officeReader = readerOf(page, "handout-office.rtf")
    await sourceList.getByRole("button", { name: /handout-office\.rtf/ }).click()
    await expect(officeReader.getByLabel("当前页码")).toBeEnabled({ timeout: 20000 })
    await expect(officeReader.getByText("/ 3 页")).toBeVisible()
    await expect(officeReader.getByLabel("当前页码")).toHaveValue("1")

    // Navigate to page 2
    await officeReader.getByRole("button", { name: "下一页", exact: true }).click()
    await expect(officeReader.getByLabel("当前页码")).toHaveValue("2")
    await expect(officeReader.getByLabel("handout-office.rtf 第 2 页")).toBeVisible()

    // Temporary tab replacement with another source, then reopen Office document -> resumes page 2
    await page.getByLabel("选择要导入的资料文件").setInputFiles({
      name: "placeholder.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("临时切换文本原件", "utf-8"),
    })
    await expect(page.getByText("临时切换文本原件", { exact: true })).toBeVisible()

    await sourceList.getByRole("button", { name: /handout-office\.rtf/ }).click()
    await expect(officeReader.getByLabel("当前页码")).toBeEnabled()
    await expect(officeReader.getByLabel("当前页码")).toHaveValue("2")
    await expect(officeReader.getByLabel("handout-office.rtf 第 2 页")).toBeVisible()

    // Navigate to page 3, reload browser, reopen -> resumes page 3
    await officeReader.getByRole("button", { name: "下一页", exact: true }).click()
    await expect(officeReader.getByLabel("当前页码")).toHaveValue("3")

    await page.reload()
    await selectCourse(page, "Office 分页阅读恢复")
    await sourceList.getByRole("button", { name: /handout-office\.rtf/ }).click()
    await expect(officeReader.getByLabel("当前页码")).toBeEnabled()
    await expect(officeReader.getByLabel("当前页码")).toHaveValue("3")
    await expect(officeReader.getByLabel("handout-office.rtf 第 3 页")).toBeVisible()
  })
})
