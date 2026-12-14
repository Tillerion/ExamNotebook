import { expect, test } from "@playwright/test"

test("工作台双侧栏折叠恢复、拖宽持久化与窄屏独立切换", async ({
  page,
  request,
}, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "工作台布局回归课程", description: "验证分栏与持久化" },
  })

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")

  const sourcesPane = page.locator("#sn-sources-pane")
  const studioPane = page.locator("#sn-studio-pane")
  await expect(sourcesPane).toBeVisible()
  await expect(studioPane).toBeVisible()

  const initialLeftBox = await sourcesPane.boundingBox()
  const initialRightBox = await studioPane.boundingBox()
  expect(initialLeftBox!.width).toBeCloseTo(271, 0)
  expect(initialRightBox!.width).toBeCloseTo(317, 0)

  // Drag left resizer wider and adjust right resizer via keyboard
  const leftResizer = page.getByRole("separator", { name: "调整来源栏宽度" })
  const leftResizerBox = await leftResizer.boundingBox()
  await page.mouse.move(
    leftResizerBox!.x + leftResizerBox!.width / 2,
    leftResizerBox!.y + 120,
  )
  await page.mouse.down()
  await page.mouse.move(
    leftResizerBox!.x + leftResizerBox!.width / 2 + 64,
    leftResizerBox!.y + 120,
  )
  await page.mouse.up()

  const rightResizer = page.getByRole("separator", { name: "调整 Forge 栏宽度" })
  await rightResizer.focus()
  await rightResizer.press("ArrowLeft")
  await rightResizer.press("ArrowLeft")

  const resizedLeftBox = await sourcesPane.boundingBox()
  const resizedRightBox = await studioPane.boundingBox()
  expect(resizedLeftBox!.width).toBeGreaterThan(initialLeftBox!.width + 40)
  expect(resizedRightBox!.width).toBeGreaterThan(initialRightBox!.width + 20)

  // Collapse both sidebars independently -> center expands, restore buttons appear
  await page.getByRole("button", { name: "折叠来源栏" }).click()
  await expect(sourcesPane).toBeHidden()
  await expect(page.getByRole("button", { name: "展开来源栏" })).toBeVisible()

  await page.getByRole("button", { name: "折叠 Forge 栏" }).click()
  await expect(studioPane).toBeHidden()
  await expect(page.getByRole("button", { name: "展开 Forge 栏" })).toBeVisible()

  // Reload restores collapsed state and saved widths
  await page.reload()
  await expect(sourcesPane).toBeHidden()
  await expect(studioPane).toBeHidden()

  // Switch to narrow mobile viewport while desktop panes are collapsed:
  // bottom navigation MUST still open 来源 and Forge cleanly.
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole("button", { name: "来源 / 对话", exact: true }).click()
  await expect(sourcesPane).toBeVisible()
  await page.getByRole("button", { name: "Forge", exact: true }).click()
  await expect(studioPane).toBeVisible()
  await page.getByRole("button", { name: "工作区", exact: true }).click()

  // Restore desktop viewport: desktop collapsed state stays, then reopen both and verify widths settle
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(sourcesPane).toBeHidden()
  await page.getByRole("button", { name: "展开来源栏" }).click()
  await page.getByRole("button", { name: "展开 Forge 栏" }).click()
  await expect(sourcesPane).toBeVisible()
  await expect(studioPane).toBeVisible()

  await expect
    .poll(async () => Math.abs((await sourcesPane.boundingBox())!.width - resizedLeftBox!.width))
    .toBeLessThanOrEqual(2)
  await expect
    .poll(async () => Math.abs((await studioPane.boundingBox())!.width - resizedRightBox!.width))
    .toBeLessThanOrEqual(2)

  // Reset resizers via keyboard '0'
  await page.getByRole("separator", { name: "调整来源栏宽度" }).focus()
  await page.keyboard.press("0")
  await expect
    .poll(async () => Math.abs((await sourcesPane.boundingBox())!.width - initialLeftBox!.width))
    .toBeLessThanOrEqual(2)
})

test("多标签会话打开关闭重开、笔记草稿保留、Studio 拖放与课程隔离", async ({
  page,
  request,
}, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  const nb1Res = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "宏观经济学", description: "课程一简介" },
  })
  const nb1 = await nb1Res.json()
  const convARes = await request.post(`/api/v1/notebooks/${nb1.id}/conversations`, {
    headers,
    data: { title: "会话甲" },
  })
  const convA = await convARes.json()
  const convBRes = await request.post(`/api/v1/notebooks/${nb1.id}/conversations`, {
    headers,
    data: { title: "会话乙" },
  })
  const convB = await convBRes.json()

  const nb2Res = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "数据结构", description: "课程二简介" },
  })
  const nb2 = await nb2Res.json()
  await request.post(`/api/v1/notebooks/${nb2.id}/conversations`, {
    headers,
    data: { title: "课程二专属会话" },
  })

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")

  // Select 宏观经济学 explicitly
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: /宏观经济学/ }).click()

  // Open Notes tab, pin it via tab menu, and type an unsaved draft
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  await page.getByRole("button", { name: "标签菜单 笔记", exact: true }).click()
  await page.getByRole("menuitem", { name: "固定标签", exact: true }).click()
  await expect(page.locator('[data-tab-kind="notes"]')).toHaveAttribute("data-pinned", "true")
  await page
    .getByRole("complementary", { name: "笔记列表" })
    .getByRole("button", { name: "新建笔记", exact: true })
    .click()
  await page.getByLabel("标题", { exact: true }).fill("未保存草稿标题")
  await page.getByLabel("正文", { exact: true }).fill("切标签不应丢失此草稿")

  // Switch left rail to 对话 drawer, open 会话甲 (pinned via double-click) and 会话乙 (ephemeral)
  await page.getByRole("tab", { name: /^对话/ }).click()
  const convDrawer = page.getByTestId("left-conversations-drawer")
  await convDrawer.getByRole("button", { name: /会话甲/ }).click()
  await page.getByRole("tab", { name: "会话甲", exact: true }).dblclick()
  await expect(page.getByRole("tab", { name: "会话甲", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )
  await expect(page.locator(`[data-conversation-id="${convA.id}"]`)).toBeVisible()

  await convDrawer.getByRole("button", { name: /会话乙/ }).click()
  await expect(page.getByRole("tab", { name: "会话乙", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )
  await expect(page.locator(`[data-conversation-id="${convB.id}"]`)).toBeVisible()

  // Re-opening pinned 会话甲 from drawer focuses existing tab without duplicating or replacing 会话乙
  await convDrawer.getByRole("button", { name: /会话甲/ }).click()
  await expect(page.getByRole("tab", { name: "会话甲", exact: true })).toHaveCount(1)

  // Close 会话甲 tab -> 会话乙 remains, history is NOT deleted, reopenable from drawer
  await page.getByRole("button", { name: "关闭 会话甲", exact: true }).click()
  await expect(page.getByRole("tab", { name: "会话甲", exact: true })).toHaveCount(0)
  await expect(convDrawer.getByRole("button", { name: /会话甲/ })).toBeVisible()
  await convDrawer.getByRole("button", { name: /会话甲/ }).click()
  await expect(page.getByRole("tab", { name: "会话甲", exact: true })).toHaveCount(1)

  // Pin multiple quick conversations via ＋ start tab -> 新建会话 so pinned tabbar overflows horizontally without viewport overflow
  for (let i = 0; i < 8; i += 1) {
    const beforePinned = await page.locator('.sn-browser-tab[data-pinned="true"]').count()
    await page.getByRole("button", { name: "打开新标签页", exact: true }).click()
    await page.getByTestId("course-start-hub").getByRole("button", { name: "新建会话", exact: true }).click()
    await expect(page.locator(".sn-browser-tab.is-active")).toHaveAttribute("data-tab-kind", "conversation")
    await expect(page.locator(".sn-browser-tab.is-active")).toHaveAttribute("data-pinned", "false")
    await page.locator(".sn-browser-tab.is-active .sn-browser-tab-trigger").dblclick()
    await expect(page.locator('.sn-browser-tab[data-pinned="true"]')).toHaveCount(beforePinned + 1)
  }
  const scrollMetrics = await page.evaluate(() => {
    const tabScroll = document.querySelector(".sn-tabbar-scroll")
    return {
      tabScrollWidth: tabScroll?.scrollWidth ?? 0,
      tabClientWidth: tabScroll?.clientWidth ?? 0,
      docOverflow: document.documentElement.scrollWidth > window.innerWidth,
    }
  })
  expect(scrollMetrics.docOverflow).toBe(false)
  expect(scrollMetrics.tabScrollWidth).toBeGreaterThan(scrollMetrics.tabClientWidth)

  // Switch back to pinned Notes tab -> unsaved draft is intact
  await page.getByRole("tab", { name: "笔记", exact: true }).click()
  await expect(page.getByLabel("标题", { exact: true })).toHaveValue("未保存草稿标题")
  await expect(page.getByLabel("正文", { exact: true })).toHaveText(
    "切标签不应丢失此草稿",
  )

  // Studio: click opens 课程检查 (ephemeral), drag opens 课程概览
  const studioPane = page.locator("#sn-studio-pane")
  await studioPane.getByRole("button", { name: /课程检查/ }).click()
  await expect(
    page.getByRole("tab", { name: "课程检查", exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await expect(studioPane.getByRole("button", { name: /课程检查/ })).toBeVisible()

  await studioPane
    .getByRole("button", { name: /课程概览/ })
    .dragTo(page.locator(".sn-main-viewport"))
  await expect(
    page.getByRole("tab", { name: "课程概览", exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await expect(page.getByRole("heading", { name: "宏观经济学" })).toBeVisible()
  await expect(studioPane.getByRole("button", { name: /课程概览/ })).toBeVisible()
  // Both Forge tabs remain open as regular tabs
  await expect(page.getByRole("tab", { name: "课程检查", exact: true })).toHaveCount(1)

  // External / wrong-course drop payload must not create a tab
  const tabCountBeforeDrop = await page.getByRole("tab").count()
  await page.locator(".sn-main-viewport").evaluate((el) => {
    const dt = new DataTransfer()
    dt.setData(
      "application/x-examnotebook-studio-item",
      JSON.stringify({ notebookId: "wrong-course", itemId: "course-overview" }),
    )
    el.dispatchEvent(
      new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }),
    )
  })
  expect(await page.getByRole("tab").count()).toBe(tabCountBeforeDrop)

  // Switch to Course 2 -> Course 1 tabs and conversations must not leak
  await page.getByRole("button", { name: "切换课程" }).click()
  page.once("dialog", (dialog) => dialog.accept())
  await page.getByRole("button", { name: /数据结构/ }).click()
  await expect(page.getByRole("tab", { name: "会话甲", exact: true })).toHaveCount(0)
  await page.getByRole("tab", { name: /^对话/ }).click()
  await expect(page.getByTestId("left-conversations-drawer").getByRole("button", { name: /课程二专属会话/ })).toBeVisible()
  await expect(page.getByTestId("left-conversations-drawer").getByRole("button", { name: /会话甲/ })).toHaveCount(0)
})

test("主题与强调色持久化、深色保留原件色彩与图片单行工具栏自适应", async ({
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
    data: { title: "视觉与原件回归" },
  })

  const fixture = await browser.newPage({ viewport: { width: 420, height: 280 } })
  await fixture.setContent(`
    <div style="background:#fff;padding:16px;font-family:sans-serif">
      <h1>字符总览</h1>
      <p>0123456789 ABC abc 《晨间简报》</p>
    </div>
  `)
  const pngBuffer = await fixture.screenshot()
  await fixture.close()

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")

  // Upload image and verify flat source row (no type badge text, single-row toolbar, single 适应窗口)
  await page.getByLabel("选择要导入的资料文件").setInputFiles({
    name: "01-字符总览.png",
    mimeType: "image/png",
    buffer: pngBuffer,
  })
  const image = page.getByRole("img", { name: "01-字符总览.png" })
  await expect
    .poll(() => image.evaluate((el: HTMLImageElement) => el.naturalWidth))
    .toBeGreaterThan(0)

  await expect(page.getByText("适应窗口", { exact: true })).toHaveCount(1)
  const toolbarBox = await page
    .getByRole("toolbar", { name: "图片预览工具栏" })
    .boundingBox()
  expect(toolbarBox!.height).toBeLessThanOrEqual(48)

  // Switch to Dark + Purple in Appearance section (default) and verify persistence across reload
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await expect(page.getByRole("tab", { name: "外观", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )
  await page.getByRole("button", { name: "深色" }).click()
  await page.getByRole("button", { name: "星紫" }).click()
  await page.getByRole("button", { name: "关闭设置" }).click()

  const root = page.locator(".sn-workspace")
  await expect(root).toHaveAttribute("data-theme", "dark")
  await expect(root).toHaveAttribute("data-accent", "purple")

  // Original image retains natural color rendering without CSS invert filter
  const imgFilter = await image.evaluate((el) => getComputedStyle(el).filter)
  expect(imgFilter).toBe("none")

  await page.reload()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", "dark")
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-accent", "purple")

  // Reopen image at 390px narrow screen: toolbar stays single row, secondary actions move to 更多
  await page.locator("button.sn-sources-row").filter({ hasText: "01-字符总览.png" }).click()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.getByRole("button", { name: "更多操作" })).toBeVisible()
  const narrowToolbar = await page
    .getByRole("toolbar", { name: "图片预览工具栏" })
    .boundingBox()
  expect(narrowToolbar!.height).toBeLessThanOrEqual(48)
  await page.getByRole("button", { name: "更多操作" }).click()
  await expect(page.getByRole("menuitem", { name: "原始大小 100%" })).toBeVisible()
  await expect(page.getByRole("menuitem", { name: "下载原件" })).toBeVisible()

  const noHorizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth,
  )
  expect(noHorizontalOverflow).toBe(true)
})

test("已挂载会话列表同步标签栏快捷新建与表单新建，关闭后可重开且课程隔离", async ({
  page,
  request,
}, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  const nb1Res = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "会话同步回归课程一", description: "验证已挂载会话列表刷新" },
  })
  const nb1 = await nb1Res.json()

  const nb2Res = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "会话同步回归课程二", description: "验证课程隔离" },
  })
  const nb2 = await nb2Res.json()
  await request.post(`/api/v1/notebooks/${nb2.id}/conversations`, {
    headers,
    data: { title: "课程二既有会话" },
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

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")

  // Select 课程一 explicitly
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: /会话同步回归课程一/ }).click()

  // 1. Switch left rail to 对话 drawer (replaces deprecated standalone center hub)
  await page.getByRole("tab", { name: /^对话/ }).click()
  const convDrawer = page.getByTestId("left-conversations-drawer")
  await expect(convDrawer.getByText(/暂无对话/)).toBeVisible()

  // 2. Click CourseStartHub 「新建会话」 to confirm SQLite POST + GET + Left Drawer & Tabbar sync
  const quickPostPromise = page.waitForResponse(
    (res) =>
      res.url().endsWith(`/api/v1/notebooks/${nb1.id}/conversations`) &&
      res.request().method() === "POST" &&
      res.status() === 201,
  )
  const drawerRefreshGetPromise = page.waitForResponse(
    (res) =>
      res.url().endsWith(`/api/v1/notebooks/${nb1.id}/conversations`) &&
      res.request().method() === "GET" &&
      res.status() === 200,
  )
  await page.getByTestId("course-start-hub").getByRole("button", { name: "新建会话", exact: true }).click()
  const quickConv = await (await quickPostPromise).json()
  const refreshedList = await (await drawerRefreshGetPromise).json()
  expect(refreshedList.some((item: { id: string }) => item.id === quickConv.id)).toBe(
    true,
  )

  await expect(
    page.getByRole("tab", { name: quickConv.title, exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await expect(
    page.locator(`[data-conversation-id="${quickConv.id}"]`),
  ).toBeVisible()

  // Now tabbar is visible: click 「打开新标签页」 opens 新标签页 Start hub cleanly
  await page.getByRole("button", { name: "打开新标签页", exact: true }).click()
  await expect(page.getByRole("tab", { name: "新标签页", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )

  // 3. Close the newly created 「新会话」 tab, then reopen from Left Conversations Drawer
  await page.getByRole("button", { name: `关闭 ${quickConv.title}`, exact: true }).click()
  await expect(
    page.getByRole("tab", { name: quickConv.title, exact: true }),
  ).toHaveCount(0)

  const quickRowBtn = convDrawer.getByRole("button", { name: new RegExp(quickConv.title) })
  await expect(quickRowBtn).toBeVisible()
  await quickRowBtn.click()
  await expect(
    page.getByRole("tab", { name: quickConv.title, exact: true }),
  ).toHaveAttribute("aria-selected", "true")
  await expect(
    page.locator(`[data-conversation-id="${quickConv.id}"]`),
  ).toBeVisible()

  // 4. Create a new conversation from Left Drawer 「新建专题会话」, rename, close, and reopen from drawer
  const drawerPostPromise = page.waitForResponse(
    (res) =>
      res.url().endsWith(`/api/v1/notebooks/${nb1.id}/conversations`) &&
      res.request().method() === "POST" &&
      res.status() === 201,
  )
  await convDrawer.getByRole("button", { name: "新建专题会话" }).click()
  const createdConv = await (await drawerPostPromise).json()
  await expect(
    page.locator(`[data-conversation-id="${createdConv.id}"]`),
  ).toBeVisible()

  await page.getByRole("button", { name: `关闭 ${createdConv.title}`, exact: true }).first().click()
  await convDrawer.getByRole("button", { name: new RegExp(createdConv.title) }).first().click()
  await expect(
    page.locator(`[data-conversation-id="${createdConv.id}"]`),
  ).toBeVisible()

  // 5. Switch to 课程二 -> 课程一 conversations must not leak
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: /会话同步回归课程二/ }).click()
  await expect(page.getByTestId("left-conversations-drawer").getByRole("button", { name: /课程二既有会话/ })).toBeVisible()
  await expect(page.getByTestId("left-conversations-drawer").getByRole("button", { name: new RegExp(quickConv.title) })).toHaveCount(0)

  expect(pageErrors).toEqual([])
  expect(
    consoleIssues.filter((line) => /Cannot update a component|Warning:|\[error\]/i.test(line)),
  ).toEqual([])
})
