import { expect, test, type Browser, type Page } from "@playwright/test"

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

async function buildPng(browser: Browser, label: string): Promise<Buffer> {
  const fixture = await browser.newPage({ viewport: { width: 320, height: 220 } })
  await fixture.setContent(
    `<div style="background:#f5f7f6;padding:16px"><h2>${label}</h2></div>`,
  )
  const png = await fixture.screenshot()
  await fixture.close()
  return png
}

async function selectCourse(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

async function assertValidDomAndAria(page: Page): Promise<void> {
  const issues = await page.evaluate(() => {
    const errs: string[] = []
    const ids = new Map<string, number>()
    for (const el of document.querySelectorAll("[id]")) {
      const id = el.id
      ids.set(id, (ids.get(id) ?? 0) + 1)
    }
    for (const [id, count] of ids.entries()) {
      if (count > 1) errs.push(`duplicate id: ${id} (${count})`)
    }
    for (const tab of document.querySelectorAll<HTMLElement>('.sn-tabbar-scroll [role="tab"]')) {
      const controls = tab.getAttribute("aria-controls")
      if (!controls) {
        errs.push(`tab missing aria-controls: ${tab.textContent}`)
      } else {
        const panel = document.getElementById(controls)
        if (!panel) {
          errs.push(`aria-controls target missing: ${controls}`)
        } else if (panel.getAttribute("aria-labelledby") !== tab.id) {
          errs.push(`panel ${controls} aria-labelledby mismatch (${panel.getAttribute("aria-labelledby")} vs ${tab.id})`)
        }
      }
    }
    return errs
  })
  expect(issues).toEqual([])
}

test.describe("Phase 1 工作台：标签排序、双窗格分屏、只读笔记对照与降级", () => {
  test("菜单与键盘移动标签排序、混合固定/临时标签保持草稿与阅读状态并持久化固定顺序", async ({
    page,
    request,
    browser,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }
    await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "分屏排序课程甲" },
    })
    await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "分屏排序课程乙" },
    })

    const pdfBuf = await buildMultipagePdf(browser, "Reorder PDF", 3)
    const pngBuf = await buildPng(browser, "Diagram")

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "分屏排序课程甲")

    const upload = page.getByLabel("选择要导入的资料文件")
    await upload.setInputFiles({
      name: "alpha.md",
      mimeType: "text/markdown",
      buffer: Buffer.from("# Alpha\n\n第一份文档\n"),
    })
    await expect(page.getByRole("heading", { name: "Alpha", exact: true })).toBeVisible()

    // Pin alpha.md
    await page.getByRole("tab", { name: "alpha.md", exact: true }).dblclick()

    // Open editable Notes, pin it, write unsaved draft
    await page.getByRole("button", { name: "笔记", exact: true }).click()
    await page.getByRole("tab", { name: "笔记", exact: true }).dblclick()
    await page
      .getByRole("complementary", { name: "笔记列表" })
      .getByRole("button", { name: "新建笔记", exact: true })
      .click()
    await page.getByLabel("标题", { exact: true }).fill("重排草稿")
    await page.getByLabel("正文", { exact: true }).fill("移动标签顺序后仍保留")

    await page.getByRole("tab",{name:/^来源/}).first().click()
    // Open ephemeral PDF, advance to page 2 and zoom in
    await upload.setInputFiles({
      name: "beta.pdf",
      mimeType: "application/pdf",
      buffer: pdfBuf,
    })
    const pdfReader = page.getByLabel("阅读：beta.pdf", { exact: true })
    await expect(pdfReader.getByLabel("当前页码")).toBeEnabled()
    await pdfReader.getByRole("button", { name: "下一页", exact: true }).click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await pdfReader.getByRole("button", { name: "放大", exact: true }).click()
    await expect(pdfReader.getByRole("button", { name: "重置缩放" })).toBeVisible()

    // Pin a 3rd tab (studio or png) so we have mixed pinned + ephemeral tabs
    await upload.setInputFiles({
      name: "gamma.png",
      mimeType: "image/png",
      buffer: pngBuf,
    })
    // Wait: gamma.png replaced ephemeral beta.pdf! Let's pin gamma.png and reopen ephemeral beta.pdf.
    await page.getByRole("tab", { name: "gamma.png", exact: true }).dblclick()
    await page
      .getByRole("list", { name: "来源文件列表" })
      .getByRole("button", { name: /beta\.pdf/ })
      .click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await pdfReader.getByRole("button", { name: "放大", exact: true }).click()

    // Current tab order: [alpha.md (pinned), 笔记 (pinned), gamma.png (pinned), beta.pdf (ephemeral)]
    // Move gamma.png left via menu -> [alpha.md, gamma.png, 笔记, beta.pdf], keep beta.pdf selected!
    await page.getByRole("button", { name: "标签菜单 gamma.png", exact: true }).click()
    await page.getByRole("menuitem", { name: "左移", exact: true }).click()
    await expect(page.getByRole("tab", { name: "beta.pdf", exact: true })).toHaveAttribute(
      "aria-selected",
      "true",
    )

    // Move beta.pdf left via keyboard shortcut Ctrl+Shift+ArrowLeft -> [alpha.md, gamma.png, beta.pdf, 笔记]
    const betaTab = page.getByRole("tab", { name: "beta.pdf", exact: true })
    await betaTab.focus()
    await betaTab.press("Control+Shift+ArrowLeft")

    // Move 笔记 left to index 0 via keyboard -> [笔记, alpha.md, gamma.png, beta.pdf]
    const notesTab = page.getByRole("tab", { name: "笔记", exact: true })
    await notesTab.focus()
    await notesTab.press("Control+Shift+ArrowLeft")
    await notesTab.press("Control+Shift+ArrowLeft")
    await notesTab.press("Control+Shift+ArrowLeft")

    const orderBeforeReload = await page
      .locator(".sn-browser-tab .sn-browser-tab-title")
      .evaluateAll((els) => els.map((e) => e.textContent))
    expect(orderBeforeReload).toEqual(["笔记", "alpha.md", "gamma.png", "beta.pdf"])

    // Unsaved notes draft and beta.pdf page 2 + zoom remain intact
    await expect(page.getByLabel("标题", { exact: true })).toHaveValue("重排草稿")
    await expect(page.getByLabel("正文", { exact: true })).toHaveText("移动标签顺序后仍保留")
    await betaTab.click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await expect(pdfReader.getByRole("button", { name: "重置缩放" })).toBeVisible()

    // Reload: ephemeral beta.pdf does NOT restore, pinned tabs restore in persisted order [笔记, alpha.md, gamma.png] in single mode
    await page.reload()
    await selectCourse(page, "分屏排序课程甲")
    await expect(page.getByRole("tab", { name: "gamma.png", exact: true })).toBeVisible()
    const orderAfterReload = await page
      .locator(".sn-browser-tab .sn-browser-tab-title")
      .evaluateAll((els) => els.map((e) => e.textContent))
    expect(orderAfterReload).toEqual(["笔记", "alpha.md", "gamma.png"])
    await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "single")

    // Switch to Course 乙 -> Course 甲 tabs do not leak
    await expect(page.getByLabel("标题", {exact:true})).toHaveValue("重排草稿")
    page.once("dialog",async dialog=>{
      expect(dialog.message()).toContain("笔记有未保存的改动")
      await dialog.accept()
    })
    await selectCourse(page, "分屏排序课程乙")
    await expect(page.locator(".sn-browser-tab")).toHaveCount(0)
  })

  test("菜单分屏、只读笔记对照、互换保焦点与状态、缩放/拖宽、窄屏降级、单侧关闭与会话隔离", async ({
    page,
    request,
    browser,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }
    const nb1Res = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "分屏验收课程一" },
    })
    const nb1 = await nb1Res.json()
    await request.post(`/api/v1/notebooks/${nb1.id}/notes`, {
      headers,
      data: {
        title: "已保存参考笔记",
        markdown: "# 对照大纲\n\n这是来自后端保存笔记的只读对照内容。\n",
      },
    })
    await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "分屏验收课程二" },
    })

    const consoleIssues: string[] = []
    const pageErrors: string[] = []
    page.on("console", (msg) => {
      if (msg.type() === "error" || msg.type() === "warning") {
        consoleIssues.push(`[${msg.type()}] ${msg.text()}`)
      }
    })
    page.on("pageerror", (error) => {
      pageErrors.push(error.message)
    })

    const pdfBuf = await buildMultipagePdf(browser, "Split Lecture PDF", 3)
    const pngBuf = await buildPng(browser, "Split Diagram")

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "分屏验收课程一")

    const upload = page.getByLabel("选择要导入的资料文件")
    await upload.setInputFiles({
      name: "lecture.pdf",
      mimeType: "application/pdf",
      buffer: pdfBuf,
    })
    const pdfReader = page.getByLabel("阅读：lecture.pdf", { exact: true })
    await expect(pdfReader.getByLabel("当前页码")).toBeEnabled()
    await pdfReader.getByRole("button", { name: "下一页", exact: true }).click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await pdfReader.getByRole("button", { name: "放大", exact: true }).click()
    await expect(pdfReader.getByRole("button", { name: "重置缩放" })).toBeVisible()

    // Also upload a long scrollable markdown and png source
    const longParagraphs = Array.from(
      { length: 40 },
      (_, idx) => `## 段落 ${idx + 1}\n\n这是用于验证阅读滚动位置保持的长文本段落内容 ${idx + 1}。\n`,
    ).join("\n")
    await upload.setInputFiles({
      name: "reading-extra.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(`# 补充讲义\n\n同槽保护测试文本。\n\n${longParagraphs}`),
    })
    await expect(page.getByRole("heading", { name: "补充讲义", exact: true })).toBeVisible()

    await upload.setInputFiles({
      name: "diagram.png",
      mimeType: "image/png",
      buffer: pngBuf,
    })
    await expect(page.getByRole("img", { name: "diagram.png" })).toBeVisible()
    await page.getByRole("tab", { name: "diagram.png", exact: true }).dblclick()

    // Reopen lecture.pdf (ephemeral, restores page 2) and zoom in
    await page
      .getByRole("list", { name: "来源文件列表" })
      .getByRole("button", { name: /lecture\.pdf/ })
      .click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await pdfReader.getByRole("button", { name: "放大", exact: true }).click()
    await expect(pdfReader.getByRole("button", { name: "重置缩放" })).toBeVisible()

    // 1. Open 左右分屏 picker from lecture.pdf menu -> cancelling preserves single mode
    await page.getByRole("button", { name: "标签菜单 lecture.pdf", exact: true }).click()
    await page.getByRole("menuitem", { name: "左右分屏", exact: true }).click()
    const picker = page.getByRole("dialog", { name: /左右分屏/ })
    await expect(picker).toBeVisible()
    await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "single")
    await page.keyboard.press("Escape")
    await expect(picker).toBeHidden()
    await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "single")

    // 2. Enter 左右分屏 choosing editable 笔记 -> 50:50 horizontal split with lecture.pdf left, 笔记 right
    await page.getByRole("button", { name: "标签菜单 lecture.pdf", exact: true }).click()
    await page.getByRole("menuitem", { name: "左右分屏", exact: true }).click()
    await picker.getByRole("button", { name: /笔记.*可编辑/ }).click()

    const splitHost = page.locator(".sn-split-host")
    await expect(splitHost).toHaveAttribute("data-split-mode", "horizontal")
    await expect(splitHost).toHaveAttribute("data-split-active", "true")
    await expect(page.locator('[data-workspace-tab-strip="true"]')).toBeVisible()
    await expect(page.locator('[data-workspace-tab-content="true"]')).toBeVisible()
    await expect(page.locator('[data-workspace-tab-row][data-workspace-tab-drag]')).toHaveCount(0)
    await expect(page.locator('[data-workspace-tab-drag]').first()).toBeVisible()
    await expect(page.locator('[data-workspace-tab-pane="0"]')).toBeVisible()
    await expect(page.locator('[data-workspace-tab-pane="1"]')).toBeVisible()
    await expect(page.getByRole("separator", { name: "调整分屏比例" })).toHaveAttribute(
      "aria-valuenow",
      "50",
    )
    await assertValidDomAndAria(page)

    // lecture.pdf keeps page 2 + zoom (125% in compact pane toolbar); edit unsaved draft in 笔记 (pane 1)
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await pdfReader.getByRole("button", { name: "更多阅读操作", exact: true }).click()
    await expect(page.getByRole("menuitem", { name: "放大 (125%)" })).toBeVisible()
    await expect(page.getByRole("menuitem", { name: "重置缩放 100%" })).toBeEnabled()
    await page.keyboard.press("Escape")
    await page.getByRole("tab",{name:"笔记列表",exact:true}).click()
    await page
      .getByRole("complementary", { name: "笔记列表" })
      .getByRole("button", { name: "新建笔记", exact: true })
      .click()
    await page.getByLabel("标题", { exact: true }).fill("分屏实时草稿")
    await page.getByLabel("正文", { exact: true }).fill("互换后此草稿必须还在")

    // 3. Swap panes -> 笔记 moves to pane 0 and CARRIES FOCUS; lecture.pdf moves to pane 1 keeping page 2 & zoom
    await page.getByRole("button", { name: "右侧窗格操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "互换窗格", exact: true }).click()

    await expect(page.locator('.sn-split-pane-head[data-pane-index="0"]')).toHaveAttribute(
      "data-pane-active",
      "true",
    )
    await expect(page.locator('.sn-split-pane-head[data-pane-index="0"]')).toContainText("笔记")
    await expect(page.locator('.sn-split-pane-head[data-pane-index="1"]')).toContainText(
      "lecture.pdf",
    )
    await expect(page.getByLabel("标题", { exact: true })).toHaveValue("分屏实时草稿")
    await expect(page.getByLabel("正文", { exact: true })).toHaveText("互换后此草稿必须还在")
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")
    await pdfReader.getByRole("button", { name: "更多阅读操作", exact: true }).click()
    await expect(page.getByRole("menuitem", { name: "放大 (125%)" })).toBeVisible()
    await page.keyboard.press("Escape")
    await assertValidDomAndAria(page)

    // 4. Replace pane 1 with read-only saved note 「已保存参考笔记」 alongside editable 笔记!
    await page.getByRole("button", { name: "右侧窗格操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "替换内容…", exact: true }).click()
    const replaceDialog = page.getByRole("dialog", { name: "替换窗格内容" })
    await replaceDialog.getByRole("button", { name: /已保存参考笔记.*只读/ }).click()

    await expect(page.locator('.sn-split-pane-head[data-pane-index="1"]')).toContainText(
      "已保存参考笔记",
    )
    await expect(page.getByRole("heading", { name: "对照大纲" })).toBeVisible()
    await expect(page.getByText("这是来自后端保存笔记的只读对照内容。")).toBeVisible()
    // Editable 笔记 in pane 0 STILL has unsaved draft!
    await expect(page.getByLabel("标题", { exact: true })).toHaveValue("分屏实时草稿")

    // 5. Clicking tab already shown in other pane focuses that pane without replacing
    await page.getByRole("tab", { name: "笔记", exact: true }).click()
    await expect(page.locator('.sn-split-pane-head[data-pane-index="0"]')).toHaveAttribute(
      "data-pane-active",
      "true",
    )
    await expect(page.locator('.sn-split-pane-head[data-pane-index="1"]')).toContainText(
      "已保存参考笔记",
    )

    // 6. Focus pane 1, open pinned diagram.png and zoom 100%, swap -> zoom preserved
    await page.getByRole("tab", { name: "已保存参考笔记", exact: true }).click()
    await expect(page.locator('.sn-split-pane-head[data-pane-index="1"]')).toHaveAttribute(
      "data-pane-active",
      "true",
    )
    await page.getByRole("tab", { name: "diagram.png", exact: true }).click()
    const img = page.getByRole("img", { name: "diagram.png" })
    await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.naturalWidth)).toBe(320)
    const pane1 = page.locator('[data-workspace-tab-pane="1"]')
    const directReset = pane1.getByRole("button", { name: "原始大小 100%", exact: true })
    if (await directReset.isVisible()) {
      await directReset.click()
    } else {
      await pane1.getByRole("button", { name: "更多操作", exact: true }).click()
      await page.getByRole("menuitem", { name: "原始大小 100%", exact: true }).click()
    }
    expect(Math.round((await img.boundingBox())!.width)).toBe(320)

    await page.getByRole("button", { name: "右侧窗格操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "互换窗格", exact: true }).click()
    expect(Math.round((await img.boundingBox())!.width)).toBe(320)
    await expect(page.getByLabel("标题", { exact: true })).toHaveValue("分屏实时草稿")

    // 7. Ephemeral same-category protection in split + convergence after exit
    // Focus pane 0 (diagram.png, pinned) -> open ephemeral lecture.pdf in pane 0
    await page.getByRole("tab",{name:/^来源/}).first().click()
    await page.getByRole("list", { name: "来源文件列表" }).getByRole("button", { name: /lecture\.pdf/ }).click()
    // Focus pane 1 (笔记) -> open ephemeral reading-extra.md in pane 1 -> BOTH ephemeral sources coexist!
    await page.getByRole("tab", { name: "笔记", exact: true }).click()
    await page.getByRole("list", { name: "来源文件列表" }).getByRole("button", { name: /reading-extra\.md/ }).click()
    await expect(page.locator('.sn-split-pane-head[data-pane-index="0"]')).toContainText("lecture.pdf")
    await expect(page.locator('.sn-split-pane-head[data-pane-index="1"]')).toContainText("reading-extra.md")
    await expect(page.locator('.sn-browser-tab[data-tab-kind="source"][data-pinned="false"]')).toHaveCount(2)

    // Scroll reading-extra.md in pane 1, reorder tabs & swap panes -> scrollTop must stay preserved!
    const mdScroll = page.locator('[data-workspace-tab-pane="1"] .sn-reader-doc-scroll')
    const scrolledPos = await mdScroll.evaluate((el) => {
      el.scrollTop = 320
      return el.scrollTop
    })
    expect(scrolledPos).toBeGreaterThan(200)
    await page.getByRole("button", { name: "标签菜单 reading-extra.md", exact: true }).click()
    await page.getByRole("menuitem", { name: "左移", exact: true }).click()
    await page.getByRole("button", { name: "右侧窗格操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "互换窗格", exact: true }).click()
    const mdScrollAfterSwap = page.locator('[data-workspace-tab-pane="0"] .sn-reader-doc-scroll')
    expect(await mdScrollAfterSwap.evaluate((el) => el.scrollTop)).toBe(scrolledPos)
    // Swap back so pane 0 is lecture.pdf and pane 1 is reading-extra.md
    await page.getByRole("button", { name: "左侧窗格操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "互换窗格", exact: true }).click()

    // 8. Pointer + keyboard resize and direction toggle (horizontal <-> vertical)
    const splitter = page.getByRole("separator", { name: "调整分屏比例" })
    const splitterBoxBefore = (await splitter.boundingBox())!
    const pane0Before = (await page.locator('[data-workspace-tab-pane="0"]').boundingBox())!
    await page.mouse.move(
      splitterBoxBefore.x + splitterBoxBefore.width / 2,
      splitterBoxBefore.y + splitterBoxBefore.height / 2,
    )
    await page.mouse.down()
    await page.mouse.move(
      splitterBoxBefore.x + splitterBoxBefore.width / 2 + 80,
      splitterBoxBefore.y + splitterBoxBefore.height / 2,
    )
    await page.mouse.up()
    const pane0AfterDrag = (await page.locator('[data-workspace-tab-pane="0"]').boundingBox())!
    expect(pane0AfterDrag.width).toBeGreaterThan(pane0Before.width + 50)

    await splitter.focus()
    await splitter.press("0")
    await expect(splitter).toHaveAttribute("aria-valuenow", "50")

    // Toggle to vertical (上下分屏)
    await page.getByRole("button", { name: "右侧窗格操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "切换为上下分屏", exact: true }).click()
    await expect(splitHost).toHaveAttribute("data-split-mode", "vertical")
    const topPaneBox = (await page.locator('[data-workspace-tab-pane="0"]').boundingBox())!
    const bottomPaneBox = (await page.locator('[data-workspace-tab-pane="1"]').boundingBox())!
    expect(topPaneBox.y + topPaneBox.height).toBeLessThanOrEqual(bottomPaneBox.y + 4)

    // Toggle back to horizontal, then test the fallback in a compact landscape viewport.
    await page.getByRole("button", { name: "下侧窗格操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "切换为左右分屏", exact: true }).click()
    await expect(splitHost).toHaveAttribute("data-split-mode", "horizontal")

    // Cramped height + narrow width -> single-fallback switcher while preserving split state
    await page.setViewportSize({ width: 390, height: 360 })
    await expect(splitHost).toHaveAttribute("data-split-mode", "single-fallback")
    await expect(page.getByRole("toolbar", { name: "分屏窗格切换" })).toBeVisible()
    await page.getByRole("button", { name: "lecture.pdf", exact: true }).click()
    await expect(pdfReader.getByLabel("当前页码")).toHaveValue("2")

    // Restore 1440x900 -> automatically restores horizontal dual panes!
    await page.setViewportSize({ width: 1440, height: 900 })
    await expect(splitHost).toHaveAttribute("data-split-mode", "horizontal")
    await expect(page.locator('[data-workspace-tab-pane="0"]')).toBeVisible()
    await expect(page.locator('[data-workspace-tab-pane="1"]')).toBeVisible()

    // 9. Course switch preserves session split state for Course 1
    page.once("dialog", async (dialog) => {
      expect(dialog.message()).toContain("笔记有未保存的改动")
      await dialog.accept()
    })
    await selectCourse(page, "分屏验收课程二")
    await expect(page.locator(".sn-browser-tab")).toHaveCount(0)
    await selectCourse(page, "分屏验收课程一")
    await expect(splitHost).toHaveAttribute("data-split-mode", "horizontal")
    await expect(page.locator('.sn-split-pane-head[data-pane-index="0"]')).toContainText("lecture.pdf")
    await expect(page.locator('.sn-split-pane-head[data-pane-index="1"]')).toContainText("reading-extra.md")

    // 10. Explicit exit keeps both ephemeral source tabs; next single-mode source open converges them!
    await page.getByRole("button", { name: "退出分屏", exact: true }).click()
    await expect(splitHost).toHaveAttribute("data-split-mode", "single")
    await expect(page.getByRole("tab", { name: "lecture.pdf", exact: true })).toBeVisible()
    await expect(page.getByRole("tab", { name: "reading-extra.md", exact: true })).toBeVisible()

    // Upload a fresh source in single mode -> converges the two ephemeral source tabs into the new one!
    await upload.setInputFiles({
      name: "converged.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("收敛后的唯一临时来源"),
    })
    await expect(page.getByText("收敛后的唯一临时来源", { exact: true })).toBeVisible()
    await expect(page.locator('.sn-browser-tab[data-tab-kind="source"][data-pinned="false"]')).toHaveCount(1)

    // 11. Closing one side in split returns surviving pane to single mode while preserving other tabs
    await page.getByRole("button", { name: "标签菜单 converged.txt", exact: true }).click()
    await page.getByRole("menuitem", { name: "左右分屏", exact: true }).click()
    await picker.getByRole("button", { name: /diagram\.png/ }).click()
    await expect(splitHost).toHaveAttribute("data-split-mode", "horizontal")

    await page.getByRole("button", { name: "关闭 diagram.png", exact: true }).click()
    await expect(splitHost).toHaveAttribute("data-split-mode", "single")
    await expect(page.getByRole("tab", { name: "converged.txt", exact: true })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    await expect(page.getByRole("tab", { name: "笔记", exact: true })).toBeVisible()
    await assertValidDomAndAria(page)

    expect(pageErrors).toEqual([])
    expect(
      consoleIssues.filter((line) => /Cannot update a component|Warning:|\[error\]/i.test(line)),
    ).toEqual([])
  })

  test("归档课程关闭未提交选择器与分屏视图，恢复后状态安全一致", async ({
    page,
    request,
  }, testInfo) => {
    const headers = {
      Origin: testInfo.project.use.baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }
    await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "归档分屏测试课程" },
    })

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/")
    await selectCourse(page, "归档分屏测试课程")

    await page.getByRole("button", { name: "笔记", exact: true }).click()
    await page.getByRole("button", { name: "标签菜单 笔记", exact: true }).click()
    await page.getByRole("menuitem", { name: "左右分屏", exact: true }).click()
    await expect(page.getByRole("dialog", { name: /左右分屏/ })).toBeVisible()
    await page.keyboard.press("Escape")

    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: "归档", exact: true }).click()
    await page.getByRole("button", { name: "确认归档", exact: true }).click()
    await expect(page.getByRole("button", { name: "切换课程", exact: true })).toBeVisible()
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("tab", { name: /已归档/ }).click()
    await page.getByRole("button", { name: /归档分屏测试课程/ }).click()
    await expect(page.getByText("已归档课程", { exact: true })).toBeVisible()
    await expect(page.locator(".sn-split-host")).toHaveCount(0)

    await page.getByRole("button", { name: "恢复课程", exact: true }).click()
    await expect(page.getByRole("button", { name: "新建会话", exact: true })).toBeVisible()
    await expect(page.locator(".sn-split-host")).toHaveCount(0)
  })
})
