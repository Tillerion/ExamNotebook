import { expect, test, type Locator, type Page } from "@playwright/test"
import { readFileSync } from "node:fs"

test("卷面阅读的小幅滚轮立即缩放，试卷工具栏保持原尺寸", async ({ page, request, baseURL }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "卷面缩放回归"
  const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
  const { id } = await created.json()
  const exam = {
    id: "zoom-exam", kind: "exam_paper", notebook_id: id, title: "多段公式样卷", revision: 1,
    config: { exam_style: "standard", answer_mode: "blank_plus_key" }, meta: {},
    content_markdown: "# 多段公式样卷\n\n## 一、计算题\n\n" +
      Array.from({ length: 24 }, (_, n) => `${n + 1}. 结合资料计算 $x^2+1$。\n\n`).join(""),
  }
  await page.route(`**/api/v1/notebooks/${id}/forge/feed`, (route) => route.fulfill({ json: [exam] }))
  await page.route(`**/api/v1/notebooks/${id}/forge/library?*`, (route) => route.fulfill({
    json: { items: [{ ...exam, subtitle: "模拟试卷", updated_at: "2026-12-05T00:00:00Z" }], total: 1, groups: [], folders: [] },
  }))
  await page.route(`**/api/v1/notebooks/${id}/forge/exams`, (route) => route.fulfill({ json: [exam] }))
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
  await page.locator('[data-forge-feed-id="zoom-exam"]').click()
  const sheet = page.getByTestId("exam-paper-sheet")
  await expect(sheet).toBeVisible()

  const toolbar = page.getByTestId("exam-view-pdf-btn")
  const toolbarWidth = (await toolbar.boundingBox())!.width
  const wheel = (deltaY: number) => sheet.evaluate(async (element, delta) => {
    const { left, top } = element.getBoundingClientRect()
    const before = Number(getComputedStyle(element).zoom)
    element.dispatchEvent(new WheelEvent("wheel", {
      bubbles: true, cancelable: true, ctrlKey: true, deltaY: delta,
      clientX: left + 180, clientY: top + 100,
    }))
    await new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
    return { before, after: Number(getComputedStyle(element).zoom) }
  }, deltaY)

  const forward = await wheel(-24)
  expect(forward.after).toBeGreaterThan(forward.before)
  expect(forward.after).toBeLessThan(1.1)
  await expect(sheet.getByText("结合资料计算", { exact: false }).first()).toBeVisible()
  const backward = await wheel(24)
  expect(backward.after).toBeCloseTo(1, 3)
  expect((await toolbar.boundingBox())!.width).toBe(toolbarWidth)
})

async function dragTab(page: Page, title: Locator, x: number, y: number) {
  const tab = await title.boundingBox()
  if (!tab) throw new Error("Tab title is not visible")
  await page.mouse.move(tab.x + tab.width / 2, tab.y + tab.height / 2)
  await page.mouse.down()
  await page.mouse.move(x, y, { steps: 18 })
  await page.mouse.up()
}

test("重排固定标签后拖放分屏，两侧保持独立阅读", async ({ page, request }, testInfo) => {
  await page.setViewportSize({ width: 1680, height: 900 })
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  const setup = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "分屏联测 · 资料对照" },
  })
  expect(setup.status()).toBe(201)
  const { id } = await setup.json()
  const sources = `/api/v1/notebooks/${id}/sources`
  const pdf = readFileSync(new URL("../../docs/fixtures/phase1-reading-sample.pdf", import.meta.url))
  for (const file of [
    { name: "split-handout.pdf", mimeType: "application/pdf", buffer: pdf },
    { name: "split-review.md", mimeType: "text/markdown", buffer: Buffer.from("# 分屏复习提纲\n\n供给与需求在均衡点相交。") },
  ]) {
    const uploaded = await request.post(sources, { headers, multipart: { file } })
    expect(uploaded.status()).toBe(201)
  }

  await page.goto("/")
  const sourceList = page.getByRole("list", { name: "来源文件列表" })
  const pdfTab = page.getByRole("tab", { name: "split-handout.pdf", exact: true })
  const reviewTab = page.getByRole("tab", { name: "split-review.md", exact: true })
  await sourceList.getByRole("button", { name: /split-handout\.pdf/ }).dblclick()
  await expect(pdfTab).toBeVisible()
  await sourceList.getByRole("button", { name: /split-review\.md/ }).dblclick()
  await expect(reviewTab).toBeVisible()

  const tabStrip = page.getByRole("tablist", { name: "工作区标签页" })
  // The course home now coexists with pinned readers. Check the order of both document tabs.
  const orderedTabs = tabStrip.getByRole("tab").filter({hasNotText:"课程首页"})
  await expect(orderedTabs).toHaveText([/split-handout\.pdf/, /split-review\.md/])
  const reviewRow = reviewTab.locator("..")
  const to = (await reviewRow.boundingBox())!
  const from = (await pdfTab.boundingBox())!
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  // Let the browser report the actual transition on the displaced tab.
  await reviewRow.evaluate((row) => {
    row.addEventListener("transitionrun", (event) => {
      if (event.propertyName === "translate") row.setAttribute("data-test-tab-sliding", "true")
    })
  })
  await page.mouse.move(to.x + to.width - 4, to.y + to.height / 2, { steps: 12 })
  await expect.poll(async () => (await reviewRow.boundingBox())!.x).toBeLessThan(to.x - 16)
  await expect(reviewRow).toHaveAttribute("data-test-tab-sliding", "true")
  await expect(orderedTabs).toHaveText([/split-handout\.pdf/, /split-review\.md/])
  await page.mouse.up()
  await expect(orderedTabs).toHaveText([/split-review\.md/, /split-handout\.pdf/])
  await expect(reviewTab).toHaveAttribute("aria-selected", "true")
  await page.reload()
  await expect(orderedTabs).toHaveText([/split-review\.md/, /split-handout\.pdf/])

  await reviewTab.click()
  const content = page.locator("[data-workspace-tab-content]")
  const dock = (await content.boundingBox())!
  await dragTab(page, pdfTab, dock.x + 7, dock.y + dock.height / 2)

  const leftPane = content.locator('[data-workspace-tab-pane="0"]')
  const rightPane = content.locator('[data-workspace-tab-pane="1"]')
  const pdfPage = leftPane.getByLabel("split-handout.pdf 第 1 页")
  const reviewHeading = rightPane.getByRole("heading", { name: "分屏复习提纲" })
  await expect(pdfPage).toBeVisible()
  await expect(reviewHeading).toBeVisible()
  const widthBeforeZoom = (await pdfPage.boundingBox())!.width
  expect(widthBeforeZoom).toBeGreaterThan(100)
  const headingBeforeZoom = (await reviewHeading.boundingBox())!.height
  const viewportBeforeZoom = await page.evaluate(() => window.innerWidth)

  await leftPane.getByRole("region", { name: /split-handout\.pdf PDF 预览画布/ }).hover()
  await page.keyboard.down("Control")
  await page.mouse.wheel(0, -120)
  await page.keyboard.up("Control")
  await expect.poll(async () => (await pdfPage.boundingBox())?.width ?? 0).toBeGreaterThan(widthBeforeZoom)
  expect((await reviewHeading.boundingBox())!.height).toBeCloseTo(headingBeforeZoom, 1)
  expect(await page.evaluate(() => window.innerWidth)).toBe(viewportBeforeZoom)

  await leftPane.getByRole("button", { name: "下一页", exact: true }).click()
  await expect(leftPane.getByLabel("split-handout.pdf 第 2 页")).toBeVisible()
  await expect(reviewHeading).toBeVisible()

  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "single")
  await expect(content.locator("[data-workspace-tab-pane]")).toHaveCount(0)
  await expect(content.getByLabel("split-handout.pdf 第 2 页")).toBeVisible()
  await expect(orderedTabs).toHaveCount(2)
  await page.getByRole("button", { name: "标签菜单 split-handout.pdf", exact: true }).click()
  await expect(page.getByRole("menuitem", { name: /分屏/ })).toHaveCount(0)
  await expect(page.getByRole("menu").getByRole("separator")).toHaveCount(2)
  await page.keyboard.press("Escape")
  const mobileContent = (await content.boundingBox())!
  await pdfTab.scrollIntoViewIfNeeded()
  const mobileTab = (await pdfTab.boundingBox())!
  await page.mouse.move(mobileTab.x + mobileTab.width / 2, mobileTab.y + mobileTab.height / 2)
  await page.mouse.down()
  await page.mouse.move(mobileContent.x + 7, mobileContent.y + mobileContent.height / 2, { steps: 12 })
  await expect(page.locator('[data-workspace-tab-drag-active="true"]')).toHaveCount(1)
  await expect(page.locator("[data-workspace-tab-drag-snap]")).toHaveCount(0)
  await page.mouse.up()
  await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "single")
  await expect(page.getByRole("dialog")).toHaveCount(0)

  await reviewTab.click()
  const reviewZoom = content.locator('[data-tab-zoom-id]:visible')
  const box = (await reviewZoom.boundingBox())!
  const x = box.x + box.width / 2
  const y = box.y + box.height / 2
  const touch = await page.context().newCDPSession(page)
  await touch.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 2 })
  try {
    await touch.send("Input.dispatchTouchEvent", {
      type: "touchStart",
      touchPoints: [{ x: x - 25, y, id: 1 }, { x: x + 25, y, id: 2 }],
    })
    await touch.send("Input.dispatchTouchEvent", {
      type: "touchMove",
      touchPoints: [{ x: x - 42, y, id: 1 }, { x: x + 42, y, id: 2 }],
    })
    await touch.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] })
    await expect.poll(async () => Number(await reviewZoom.getAttribute("data-tab-zoom"))).toBeGreaterThan(1)
  } finally {
    await touch.detach()
  }
  await page.setViewportSize({ width: 844, height: 390 })
  // Fusion keeps the two readers in the model while portrait shows one pane.
  await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "horizontal")
  await expect(leftPane.getByLabel("split-handout.pdf 第 2 页")).toBeVisible()
  await expect(reviewHeading).toBeVisible()
  await page.getByRole("button", { name: "标签菜单 split-review.md", exact: true }).click()
  await page.getByRole("menuitem", { name: "退出分屏", exact: true }).click()
  await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "single")
  await page.getByRole("button", { name: "标签菜单 split-review.md", exact: true }).click()
  await expect(page.getByRole("menuitem", { name: "左右分屏", exact: true })).toBeVisible()
})

test("笔记标签的菜单缩放在切课和关闭后不会重放", async ({ page, request }, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  const courseTitles = ["缩放隔离甲", "缩放隔离乙"]
  for (const title of courseTitles) {
    const response = await request.post("/api/v1/notebooks", { headers, data: { title } })
    expect(response.status()).toBe(201)
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  for (const [index, title] of courseTitles.entries()) {
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title }).click()
    const notes = page.getByRole("button", { name: "笔记", exact: true })
    const notesZoom = page.locator('[data-tab-zoom-id="notes"]')
    const notesMenu = page.getByRole("button", { name: "标签菜单 笔记", exact: true })
    await notes.click()
    await expect(notesZoom).toHaveAttribute("data-tab-zoom", "1")
    await notesMenu.click()
    await page.getByRole("menuitem", { name: "放大", exact: true }).click()
    await expect(notesZoom).toHaveAttribute("data-tab-zoom", "1.1")
    if (index === 1) {
      await notesMenu.click()
      await page.getByRole("menuitem", { name: "关闭标签", exact: true }).click()
      await notes.click()
      await expect(notesZoom).toHaveAttribute("data-tab-zoom", "1")
    }
  }
})
