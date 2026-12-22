import { expect, test } from "@playwright/test"

test("Forge titles, metadata, and action menu follow overall workbench scale", async ({ page, request, baseURL }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const course = await request.post("/api/v1/notebooks", { headers, data: { title: "视觉层级回归" } })
  const { id } = await course.json()
  const seed = await request.post(`/api/v1/notebooks/${id}/forge/flashcards`, {
    headers, data: { front: "显示与缩放", back: "字号和控件响应整体比例" },
  })
  expect(seed.ok()).toBeTruthy()
  await page.setViewportSize({ width: 1440, height: 940 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "视觉层级回归", exact: true }).click()
  const card = page.locator('[data-forge-feed-kind="flashcards"]')
  const title = card.locator(".sn-forge-feed-title")
  const meta = card.locator(".sn-forge-feed-sub")
  const fontSize = (locator: typeof title) => locator.evaluate((element) => parseFloat(getComputedStyle(element).fontSize))
  const baseTitle = await fontSize(title)
  const baseMeta = await fontSize(meta)
  expect(baseTitle).toBeGreaterThan(baseMeta)
  for (const scale of [125, 90]) {
    await page.getByRole("button", { name: "设置", exact: true }).click()
    const input = page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true })
    await input.fill(String(scale))
    await input.press("Enter")
    await page.getByRole("button", { name: "关闭设置" }).click()
    expect(await fontSize(title)).toBeCloseTo(baseTitle * scale / 100, 1)
    expect(await fontSize(meta)).toBeCloseTo(baseMeta * scale / 100, 1)
    await card.click({ button: "right" })
    const menu = page.getByRole("menu", { name: "成果操作" })
    await expect(menu).toBeVisible()
    expect(await fontSize(menu.getByRole("menuitem", { name: "打开", exact: true }))).toBeCloseTo(12.5 * scale / 100, 1)
    const box = await menu.boundingBox()
    expect(box!.x + box!.width).toBeLessThan(1440)
    await page.keyboard.press("Escape")
  }
})

test("连续界面缩放 50%-200%：滑块键盘/拖拽、数字精确输入、100% 独立重置与持久化", async ({
  page,
  request,
}, testInfo) => {
  const headers = {
    Origin: testInfo.project.use.baseURL!,
    "X-ExamNotebook-Action": "workspace",
  }
  await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "连续缩放测试课程" },
  })

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")

  const workspace = page.locator(".sn-workspace")
  const baseFontPx = await workspace.evaluate((el) =>
    Number.parseFloat(getComputedStyle(el).fontSize),
  )
  expect(baseFontPx).toBeCloseTo(14, 1)

  await page.getByRole("button", { name: "设置", exact: true }).click()

  const slider = page.getByRole("slider", { name: "界面缩放", exact: true })
  const numberInput = page.getByRole("spinbutton", {
    name: "界面缩放百分比",
    exact: true,
  })
  const resetBtn = page.getByRole("button", { name: "重置 100%", exact: true })

  await expect(slider).toHaveAttribute("min", "50")
  await expect(slider).toHaveAttribute("max", "200")
  await expect(slider).toHaveAttribute("step", "1")
  await expect(slider).toHaveValue("100")
  await expect(numberInput).toHaveValue("100")
  await expect(resetBtn).toBeDisabled()

  // Native accessible keyboard stepping (1% linear steps, live preview)
  await slider.focus()
  await slider.press("ArrowRight")
  await expect(slider).toHaveValue("101")
  await expect(numberInput).toHaveValue("101")
  await expect(workspace).toHaveAttribute("data-scale", "1.01")

  await slider.press("ArrowLeft")
  await slider.press("ArrowLeft")
  await expect(slider).toHaveValue("99")
  await expect(numberInput).toHaveValue("99")
  await expect(workspace).toHaveAttribute("data-scale", "0.99")

  await slider.press("Home")
  await expect(slider).toHaveValue("50")
  await expect(workspace).toHaveAttribute("data-scale", "0.5")
  const fontAt50 = await workspace.evaluate((el) =>
    Number.parseFloat(getComputedStyle(el).fontSize),
  )
  expect(fontAt50).toBeCloseTo(baseFontPx * 0.5, 1)

  await slider.press("End")
  await expect(slider).toHaveValue("200")
  await expect(workspace).toHaveAttribute("data-scale", "2")
  const fontAt200 = await workspace.evaluate((el) =>
    Number.parseFloat(getComputedStyle(el).fontSize),
  )
  expect(fontAt200).toBeCloseTo(baseFontPx * 2, 1)

  // Real pointer drag across the slider rail stays steady and live-updates
  const sliderBox = await slider.boundingBox()
  expect(sliderBox).toBeTruthy()
  const startX = sliderBox!.x + sliderBox!.width * 0.96
  const midX = sliderBox!.x + sliderBox!.width * 0.5
  const centerY = sliderBox!.y + sliderBox!.height / 2
  await page.mouse.move(startX, centerY)
  await page.mouse.down()
  await page.mouse.move(midX, centerY, { steps: 10 })
  await page.mouse.up()

  const draggedScale = Number(await workspace.getAttribute("data-scale"))
  expect(draggedScale).toBeGreaterThanOrEqual(1.15)
  expect(draggedScale).toBeLessThanOrEqual(1.35)

  // Number input: intermediate prefix typing does not prematurely clamp, valid range live-previews
  await numberInput.click()
  await numberInput.fill("")
  await numberInput.type("7", { delay: 20 })
  expect(await workspace.getAttribute("data-scale")).toBe(String(draggedScale))
  await numberInput.type("5", { delay: 20 })
  await expect(workspace).toHaveAttribute("data-scale", "0.75")
  await expect(slider).toHaveValue("75")

  // Out-of-range numbers clamp on Enter/blur; empty reverts to previous valid value
  await numberInput.fill("30")
  await numberInput.press("Enter")
  await expect(numberInput).toHaveValue("50")
  await expect(workspace).toHaveAttribute("data-scale", "0.5")

  await numberInput.fill("260")
  await numberInput.blur()
  await expect(numberInput).toHaveValue("200")
  await expect(workspace).toHaveAttribute("data-scale", "2")

  await numberInput.fill("")
  await numberInput.blur()
  await expect(numberInput).toHaveValue("200")
  await expect(workspace).toHaveAttribute("data-scale", "2")

  // Dedicated 100% reset resets ONLY scale without wiping theme/accent
  await page.getByRole("button", { name: "深色" }).click()
  await page.getByRole("button", { name: "钴海蓝" }).click()
  await numberInput.fill("168")
  await expect(workspace).toHaveAttribute("data-scale", "1.68")
  await expect(resetBtn).toBeEnabled()
  await resetBtn.click()
  await expect(workspace).toHaveAttribute("data-scale", "1")
  await expect(slider).toHaveValue("100")
  await expect(numberInput).toHaveValue("100")
  await expect(resetBtn).toBeDisabled()
  await expect(workspace).toHaveAttribute("data-theme", "dark")
  await expect(workspace).toHaveAttribute("data-accent", "blue")

  // Continuous non-preset multiplier (147% -> 1.47) persists across reload in same schema
  await numberInput.fill("147")
  await expect(workspace).toHaveAttribute("data-scale", "1.47")
  const storedBeforeReload = await page.evaluate(() =>
    JSON.parse(
      window.localStorage.getItem("examnotebook.workspace.prefs.v1") ?? "{}",
    ),
  )
  expect(storedBeforeReload.uiScale).toBe(1.47)

  await page.reload()
  await expect(workspace).toHaveAttribute("data-scale", "1.47")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await expect(
    page.getByRole("slider", { name: "界面缩放", exact: true }),
  ).toHaveValue("147")
  await expect(
    page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true }),
  ).toHaveValue("147")

  // Pre-existing Round 2 persisted multiplier (0.85) continues to hydrate cleanly
  await page.evaluate(() => {
    const raw = window.localStorage.getItem("examnotebook.workspace.prefs.v1")
    const parsed = raw ? JSON.parse(raw) : {}
    parsed.uiScale = 0.85
    window.localStorage.setItem(
      "examnotebook.workspace.prefs.v1",
      JSON.stringify(parsed),
    )
  })
  await page.reload()
  await expect(workspace).toHaveAttribute("data-scale", "0.85")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await expect(
    page.getByRole("slider", { name: "界面缩放", exact: true }),
  ).toHaveValue("85")
})

test("50%/100%/200% 缩放保持原件缩放独立，且桌面与移动端布局无页级溢出并可打开设置", async ({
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
    data: { title: "缩放布局与原件验收" },
  })
  expect(nbRes.status()).toBe(201)

  const fixture = await browser.newPage({ viewport: { width: 320, height: 220 } })
  await fixture.setContent(`
    <div style="background:#ffffff;padding:16px">
      <h1>Original Document</h1>
      <p>Synthetic PDF and PNG fixture for zoom isolation.</p>
    </div>
    <section style="break-before:page;padding:16px">
      <h2>Second Page</h2>
    </section>
  `)
  const pdfBuffer = await fixture.pdf({ format: "A4" })
  await fixture.setContent(`
    <div style="background:#ffffff;padding:16px">
      <h1>Original Slide</h1>
      <p>Synthetic PNG fixture for zoom isolation.</p>
    </div>
  `)
  const imgBuffer = await fixture.screenshot()
  await fixture.close()

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")

  const upload = page.getByLabel("选择要导入的资料文件")
  const sourceList = page.getByRole("list", { name: "来源文件列表" })

  await upload.setInputFiles({
    name: "zoom-check.png",
    mimeType: "image/png",
    buffer: imgBuffer,
  })
  const previewImg = page.getByRole("img", { name: "zoom-check.png" })
  await expect
    .poll(() => previewImg.evaluate((el: HTMLImageElement) => el.naturalWidth))
    .toBe(320)
  await sourceList.getByRole("button", { name: /zoom-check\.png/ }).dblclick()
  await page.getByRole("button", { name: "原始大小 100%", exact: true }).click()
  expect(Math.round((await previewImg.boundingBox())!.width)).toBe(320)

  await upload.setInputFiles({
    name: "zoom-check.pdf",
    mimeType: "application/pdf",
    buffer: pdfBuffer,
  })
  await expect(page.getByLabel("zoom-check.pdf 第 1 页")).toBeVisible()
  await sourceList.getByRole("button", { name: /zoom-check\.pdf/ }).dblclick()
  await page.getByLabel("缩放比例", { exact: true }).selectOption("1.5")
  const pdfCanvas = page.locator("canvas.sn-reader-canvas")
  await expect
    .poll(async () => (await pdfCanvas.boundingBox())?.width ?? 0)
    .toBeGreaterThan(200)
  const pdfWidthAt100 = Math.round((await pdfCanvas.boundingBox())!.width)

  const csvData = Array.from({ length: 103 }, (_, i) => `项目 ${i},${i * 2}`).join("\n")
  await upload.setInputFiles({
    name: "rows.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(csvData),
  })
  await expect(page.getByRole("cell", { name: "项目 0", exact: true })).toBeVisible()
  await sourceList.getByRole("button", { name: /rows\.csv/ }).dblclick()

  const workspace = page.locator(".sn-workspace")
  const settingsBtn = page.getByRole("button", { name: "设置", exact: true })

  for (const pct of [50, 100, 200] as const) {
    // 1. Desktop 1440x900
    await page.setViewportSize({ width: 1440, height: 900 })
    await settingsBtn.click()
    const drawer = page.locator(".sn-drawer-wide")
    await expect(drawer).toBeVisible()
    const numberInput = page.getByRole("spinbutton", {
      name: "界面缩放百分比",
      exact: true,
    })
    await numberInput.fill(String(pct))
    await expect(workspace).toHaveAttribute(
      "data-scale",
      String(pct / 100),
    )

    // Verify no horizontal overflow inside settings drawer itself
    const drawerFitsDesktop = await drawer.evaluate(
      (el) => el.scrollWidth <= el.clientWidth + 1,
    )
    expect(drawerFitsDesktop).toBe(true)
    await page.getByRole("button", { name: "关闭设置", exact: true }).click()

    // Desktop layout mode matches compact breakpoint: 50% & 100% -> desktop, 200% -> compact on 1440px
    const expectedDesktopMode = pct === 200 ? "compact" : "desktop"
    await expect(workspace).toHaveAttribute("data-layout", expectedDesktopMode)

    const desktopNoOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    )
    expect(desktopNoOverflow).toBe(true)

    if (expectedDesktopMode === "compact") {
      await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源", exact: true }).click()
      await expect(page.locator("#sn-sources-pane")).toBeVisible()
      await page.getByRole("button", { name: "Forge", exact: true }).click()
      await expect(page.locator("#sn-studio-pane")).toBeVisible()
      await page.getByRole("button", { name: "工作区", exact: true }).click()
    }

    // Verify image 100% zoom and PDF 150% zoom stay independent of workspace scale
    await page.getByRole("tab", { name: "zoom-check.png", exact: true }).click()
    expect(Math.round((await previewImg.boundingBox())!.width)).toBe(320)
    await page.getByRole("tab", { name: "zoom-check.pdf", exact: true }).click()
    const pdfWidthNow = Math.round((await pdfCanvas.boundingBox())!.width)
    expect(Math.abs(pdfWidthNow - pdfWidthAt100)).toBeLessThanOrEqual(2)

    // 2. Mobile 390x844
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(workspace).toHaveAttribute("data-layout", "compact")
    await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源", exact: true }).click()
    await expect(page.locator("#sn-sources-pane")).toBeVisible()
    await page.getByRole("button", { name: "Forge", exact: true }).click()
    await expect(page.locator("#sn-studio-pane")).toBeVisible()
    await page.getByRole("button", { name: "工作区", exact: true }).click()

    await expect(settingsBtn).toBeVisible()
    await settingsBtn.click()
    await expect(drawer).toBeVisible()
    await expect(
      page.getByRole("slider", { name: "界面缩放", exact: true }),
    ).toBeVisible()
    await expect(
      page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true }),
    ).toBeVisible()
    const drawerFitsMobile = await drawer.evaluate(
      (el) => el.scrollWidth <= el.clientWidth + 1,
    )
    expect(drawerFitsMobile).toBe(true)
    const drawerRect = await drawer.boundingBox()
    expect(drawerRect!.x).toBeGreaterThanOrEqual(0)
    expect(drawerRect!.x + drawerRect!.width).toBeLessThanOrEqual(391)
    await page.getByRole("button", { name: "关闭设置", exact: true }).click()

    const mobileNoOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    )
    expect(mobileNoOverflow).toBe(true)

    if (pct === 100) {
      await page.getByRole("tab", { name: "zoom-check.png", exact: true }).click()
      await expect(page.getByRole("button", { name: "更多操作", exact: true })).toBeVisible()
      const imgToolbar100 = await page
        .getByRole("toolbar", { name: "图片预览工具栏" })
        .boundingBox()
      expect(imgToolbar100!.height).toBeLessThanOrEqual(48)
    }

    if (pct === 200) {
      await page.getByRole("button", { name: "切换课程", exact: true }).click()
      const courseMenu = page.getByRole("dialog", { name: "课程列表" })
      await expect(courseMenu).toBeVisible()
      const courseMenuBox = (await courseMenu.boundingBox())!
      expect(courseMenuBox.x).toBeGreaterThanOrEqual(0)
      expect(courseMenuBox.x + courseMenuBox.width).toBeLessThanOrEqual(390)
      await page.keyboard.press("Escape")

      // Image toolbar: title/icon visible without overlapping actions, popover anchored, 100% zoom intact
      await page.getByRole("tab", { name: "zoom-check.png", exact: true }).click()
      const imgMetaBox = await page
        .locator(".sn-tabpanel:not([hidden]) .sn-reader-file-meta")
        .boundingBox()
      const imgGroupBox = await page
        .locator(".sn-tabpanel:not([hidden]) .sn-reader-toolbar-group")
        .boundingBox()
      expect(imgMetaBox!.width).toBeGreaterThan(80)
      expect(
        imgMetaBox!.y + imgMetaBox!.height <= imgGroupBox!.y + 1 ||
          imgMetaBox!.x + imgMetaBox!.width <= imgGroupBox!.x + 1,
      ).toBe(true)
      expect(imgGroupBox!.x + imgGroupBox!.width).toBeLessThanOrEqual(390)
      await page.getByRole("button", { name: "更多操作", exact: true }).click()
      const imgMenuBox = await page
        .getByRole("menu", { name: "图片更多操作", exact: true })
        .boundingBox()
      expect(imgMenuBox!.x).toBeGreaterThanOrEqual(0)
      expect(imgMenuBox!.x + imgMenuBox!.width).toBeLessThanOrEqual(390)
      await page.keyboard.press("Escape")
      expect(Math.round((await previewImg.boundingBox())!.width)).toBe(320)

      // PDF toolbar: next page & More popover reachable and anchored within 390px reader
      await page.getByRole("tab", { name: "zoom-check.pdf", exact: true }).click()
      await page.getByRole("button", { name: "下一页", exact: true }).click()
      await expect(page.getByLabel("当前页码")).toHaveValue("2")
      await expect(page.getByLabel("zoom-check.pdf 第 2 页")).toBeVisible()
      await page.getByRole("button", { name: "更多阅读操作", exact: true }).click()
      const pdfMenuBox = await page
        .getByRole("menu", { name: "PDF 更多操作", exact: true })
        .boundingBox()
      expect(pdfMenuBox!.x).toBeGreaterThanOrEqual(0)
      expect(pdfMenuBox!.x + pdfMenuBox!.width).toBeLessThanOrEqual(390)
      await page.keyboard.press("Escape")

      // Spreadsheet toolbar: next rows & More popover reachable and anchored within 390px reader
      await page.getByRole("tab", { name: "rows.csv", exact: true }).click()
      await page.getByRole("button", { name: "下一页行", exact: true }).click()
      await expect(page.getByRole("cell", { name: "项目 100", exact: true })).toBeVisible()
      await page.getByRole("button", { name: "更多表格操作", exact: true }).click()
      const sheetMenuBox = await page
        .getByRole("menu", { name: "表格更多操作", exact: true })
        .boundingBox()
      expect(sheetMenuBox!.x).toBeGreaterThanOrEqual(0)
      expect(sheetMenuBox!.x + sheetMenuBox!.width).toBeLessThanOrEqual(390)
      await page.keyboard.press("Escape")
    }
  }
})

test("桌面偏好接续旧值，晚到的读取、保存失败和刷新不覆盖用户修改", async ({page, request}) => {
  const endpoint = "/api/v1/settings/desktop-preferences"
  const key = "examnotebook.workspace.prefs.v1"
  const button = (name: string) => page.getByRole("button", { name, exact: true })
  const app = page.locator(".sn-workspace")
  const saved = page.getByText("偏好已保存到当前工作区", { exact: true })
  const read = async () => (await (await request.get(endpoint)).json()).preferences
  await page.addInitScript(key => {
    Object.defineProperty(window, "__examNotebookDesktop", { value: true })
    if (!localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify({
      themeMode: "dark", instantGrade: false, accentColor: "sea", readingSize: 21, unknown: "ignored",
    }))
  }, key)
  await page.goto("/")
  await button("设置").click()
  await expect(saved).toBeVisible()
  const first = await read()
  expect(first).toMatchObject({themeMode:"dark", instantGrade:false, accentColor:"sea", readingSize:21})
  expect(first).not.toHaveProperty("unknown")
  expect(first).not.toHaveProperty("forgeTools")

  let release!: () => void
  const blocked = new Promise<void>(resolve => { release = resolve })
  let fail = true
  await page.route("**" + endpoint, async route => {
    if (route.request().method() === "GET") await blocked
    else if (fail) {
      fail = false
      return route.fulfill({ status: 503, body: "" })
    }
    await route.continue()
  })
  await page.evaluate(key => localStorage.setItem(key, JSON.stringify({themeMode:"light",readingSize:16})), key)
  await page.reload()
  await button("设置").click()
  await button("暖白").click()
  release()
  await expect(app).toHaveAttribute("data-theme", "dark")
  await expect(button("确认后判题")).toHaveAttribute("aria-pressed","true")
  await page.locator(".sn-save-status").getByRole("button", { name:"重试" }).click()
  await expect(saved).toBeVisible()
  expect(await read()).toEqual({...first, readingPaper:"warm"})

  // Hold the first write while a newer choice is made and the page reloads.
  let resume!: () => void
  const stalled = new Promise<void>(resolve => { resume = resolve })
  await page.route("**" + endpoint, async route => {
    if (route.request().method() === "PUT") await stalled
    await route.continue()
  }, {times:1})
  await button("浅色").click()
  await button("酒红").click()
  await page.reload()
  resume()
  await button("设置").click()
  await expect(saved).toBeVisible()
  await expect(app).toHaveAttribute("data-theme","light")
  await expect(app).toHaveAttribute("data-accent","wine")
  expect(await read()).toMatchObject({accentColor:"wine", themeMode:"light", readingPaper:"warm"})
  await button("恢复默认").click()
  await expect(saved).toBeVisible()
  expect(await read()).toMatchObject({themeMode:"light",readingPaper:"white",accentColor:"green",instantGrade:true})
})
