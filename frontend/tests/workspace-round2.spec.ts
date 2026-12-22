import { expect, test } from "@playwright/test"

test("单击三份不同格式仅一临时槽、双击与菜单固定、刷新仅保留固定标签与草稿保留", async ({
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
    data: { title: "第二轮标签回归一", description: "临时与固定标签回归" },
  })
  const nb1 = await nb1Res.json()
  const convRes = await request.post(`/api/v1/notebooks/${nb1.id}/conversations`, {
    headers,
    data: { title: "持久化测试会话" },
  })
  const conv = await convRes.json()

  const nb2Res = await request.post("/api/v1/notebooks", {
    headers,
    data: { title: "第二轮标签回归二", description: "跨课程隔离" },
  })
  const nb2 = await nb2Res.json()
  const otherConvRes = await request.post(`/api/v1/notebooks/${nb2.id}/conversations`, {
    headers,
    data: { title: "隔离会话" },
  })
  const otherConv = await otherConvRes.json()

  const fixture = await browser.newPage({ viewport: { width: 420, height: 280 } })
  await fixture.setContent(`<h1>Synthetic PDF Fixture</h1><p>Page 1</p><div style="break-before:page">Page 2</div>`)
  const pdfBuffer = await fixture.pdf({ format: "A4" })
  const pngBuffer = await fixture.screenshot()
  await fixture.close()

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: /第二轮标签回归一/ }).click()

  // Upload 3 different formats (.md, .pdf, .png)
  const upload = page.getByLabel("选择要导入的资料文件")
  await upload.setInputFiles({
    name: "讲义一.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# 第一章导论\n\n临时槽测试文本\n"),
  })
  await expect(page.getByRole("heading", { name: "第一章导论" })).toBeVisible()

  await upload.setInputFiles({
    name: "讲义二.pdf",
    mimeType: "application/pdf",
    buffer: pdfBuffer,
  })
  await expect(page.getByLabel("讲义二.pdf 第 1 页")).toBeVisible()

  await upload.setInputFiles({
    name: "图示三.png",
    mimeType: "image/png",
    buffer: pngBuffer,
  })
  await expect(page.getByRole("img", { name: "图示三.png" })).toBeVisible()

  // Single-clicking all 3 different formats left ONLY 1 ephemeral source tab
  const sourceList = page.getByRole("list", { name: "来源文件列表" })
  await sourceList.getByRole("button", { name: /讲义一\.md/ }).click()
  await sourceList.getByRole("button", { name: /讲义二\.pdf/ }).click()
  await sourceList.getByRole("button", { name: /图示三\.png/ }).click()
  await expect(page.locator('[data-tab-kind="source"]')).toHaveCount(1)
  await expect(page.locator('[data-tab-kind="source"]')).toHaveAttribute("data-pinned", "false")

  // Double-click 图示三.png in Sources list -> pins it without creating duplicate
  await sourceList.getByRole("button", { name: /图示三\.png/ }).dblclick()
  await expect(page.locator('[data-tab-kind="source"]')).toHaveCount(1)
  await expect(page.locator('[data-tab-kind="source"]')).toHaveAttribute("data-pinned", "true")

  // Single-click 讲义二.pdf -> opens in ephemeral source slot alongside pinned 图示三.png
  await sourceList.getByRole("button", { name: /讲义二\.pdf/ }).click()
  await expect(page.locator('[data-tab-kind="source"]')).toHaveCount(2)
  await expect(page.locator('.sn-browser-tab[data-pinned="false"]')).toHaveCount(1)

  // Clicking the pinned tab ONLY switches focus, does not replace ephemeral tab
  await page.getByRole("tab", { name: "图示三.png", exact: true }).click()
  await expect(page.locator('[data-tab-kind="source"]')).toHaveCount(2)
  await expect(page.getByRole("tab", { name: "讲义二.pdf", exact: true })).toHaveCount(1)

  // Pin 讲义一.md via accessible tab menu 「固定标签」
  await sourceList.getByRole("button", { name: /讲义一\.md/ }).click()
  await page.getByRole("button", { name: "标签菜单 讲义一.md", exact: true }).click()
  await page.getByRole("menuitem", { name: "固定标签", exact: true }).click()
  await expect(
    page.locator('.sn-browser-tab[data-pinned="true"]'),
  ).toHaveCount(2)

  // Unsaved Notes draft survives replacement in the single ephemeral feature slot
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  await page
    .getByRole("complementary", { name: "笔记列表" })
    .getByRole("button", { name: "新建笔记", exact: true })
    .click()
  await page.getByLabel("标题", { exact: true }).fill("未保存功能槽草稿")
  await page.getByLabel("正文", { exact: true }).fill("被会话和 Studio 临时替换后仍保留")

  // Conversation previews and regular Studio tabs both leave the Notes preview intact.
  await page.getByRole("button", { name: "会话", exact: true }).click()
  await expect(page.getByRole("tab", { name: "持久化测试会话", exact: true })).toHaveAttribute("aria-selected", "true")
  await expect(page.getByRole("tab", { name: "笔记", exact: true })).toHaveCount(1)
  await page.getByRole("button", { name: "关闭 持久化测试会话", exact: true }).click()

  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  const studioPane = page.getByRole("dialog",{name:"课程列表"})
  await studioPane.getByRole("button", { name: /课程概览/ }).dragTo(page.locator(".sn-main-viewport"))
  await page.keyboard.press("Escape")
  await expect(page.getByRole("tab", { name: "课程概览", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )

  await expect(page.getByRole("tab", { name: "笔记", exact: true })).toHaveCount(1)
  await page.getByRole("button", { name: "关闭 课程概览", exact: true }).click()

  // Clicking ＋ opens reusable 「新标签页」 start tab without creating empty conversations or stacking tabs
  await page.getByRole("button", { name: "打开新标签页", exact: true }).click()
  await page.getByRole("button", { name: "打开新标签页", exact: true }).click()
  await expect(page.getByRole("tab", { name: "新标签页", exact: true })).toHaveCount(1)
  // Dirty previews are promoted to ordinary tabs. Exercise explicit close and
  // recovery without treating the protected note as a second preview.
  await expect(page.getByRole("tab",{name:"笔记",exact:true})).toBeVisible()
  page.once("dialog",async dialog=>{
    expect(dialog.message()).toContain("未保存")
    await dialog.accept()
  })
  await page.getByRole("button",{name:"关闭 笔记",exact:true}).click()
  await expect(page.getByRole("tab", { name: "笔记", exact: true })).toHaveCount(0)
  await expect(page.locator('.sn-browser-tab[data-pinned="false"]')).toHaveCount(1)
  await page.getByTestId("course-start-hub").getByRole("button", { name: "新建会话", exact: true }).click()
  await expect(page.locator(".sn-browser-tab.is-active")).toHaveAttribute("data-tab-kind", "conversation")
  await expect(page.getByRole("tab", { name: "新标签页", exact: true })).toHaveCount(0)
  await expect(page.locator('.sn-browser-tab[data-pinned="false"]')).toHaveCount(1)

  // Reopen Notes -> unsaved draft title & body are completely preserved!
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  await expect(page.getByLabel("标题", { exact: true })).toHaveValue("未保存功能槽草稿")
  await expect(page.getByLabel("正文", { exact: true })).toHaveText(
    "被会话和 Studio 临时替换后仍保留",
  )

  // Open 持久化测试会话 and pin its tab, plus keep 讲义二.pdf ephemeral before reload
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.getByTestId("left-conversations-drawer").getByRole("button", { name: /持久化测试会话/ }).click()
  await page.getByRole("tab", { name: "持久化测试会话", exact: true }).dblclick()
  await expect(page.locator('.sn-browser-tab[data-pinned="true"]')).toHaveCount(3)
  await page.getByRole("tab", { name: /^来源/ }).click()
  await sourceList.getByRole("button", { name: /讲义二\.pdf/ }).click()

  // Inject tampered/cross-course/corrupt pinned refs into localStorage for nb1 to verify safe pruning
  await page.evaluate(
    ({ nb1Id, foreignConvId }) => {
      const raw = window.localStorage.getItem("examnotebook.workspace.pinnedTabs.v1")
      const parsed = raw ? JSON.parse(raw) : {}
      parsed[nb1Id] = [
        ...(parsed[nb1Id] ?? []),
        { kind: "source", sourceId: "non-existent-source-id" },
        { kind: "conversation", conversationId: foreignConvId },
        { kind: "studio", studioItemId: "fake-studio-id" },
      ]
      window.localStorage.setItem("examnotebook.workspace.pinnedTabs.v1", JSON.stringify(parsed))
    },
    { nb1Id: nb1.id, foreignConvId: otherConv.id },
  )

  // Reload: select nb1 and verify pinned tabs restore in order with real metadata; ephemeral 讲义二.pdf & tampered entries do NOT restore
  page.once("dialog", (dialog) => dialog.accept())
  await page.reload()
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: /第二轮标签回归一/ }).click()
  await expect(page.getByRole("tab", { name: "图示三.png", exact: true })).toBeVisible()
  await expect(page.getByRole("tab", { name: "讲义一.md", exact: true })).toBeVisible()
  await expect(page.getByRole("tab", { name: "持久化测试会话", exact: true })).toBeVisible()
  await expect(page.getByRole("tab", { name: "讲义二.pdf", exact: true })).toHaveCount(0)
  await expect(page.getByRole("tab", { name: /隔离会话/ })).toHaveCount(0)

  const orderedTabs = await page
    .locator(".sn-browser-tab")
    .evaluateAll((els) => els.map((el) => el.textContent ?? ""))
  expect(orderedTabs[0]).toContain("图示三.png")
  expect(orderedTabs[1]).toContain("讲义一.md")
  expect(orderedTabs[2]).toContain("持久化测试会话")

  // Cross-course isolation: switching to nb2 must not leak nb1's pinned tabs
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: /第二轮标签回归二/ }).click()
  await expect(page.getByRole("tab", { name: "图示三.png", exact: true })).toHaveCount(0)
  await expect(page.getByRole("tab", { name: "讲义一.md", exact: true })).toHaveCount(0)
  await expect(page.getByRole("tab", { name: "持久化测试会话", exact: true })).toHaveCount(0)
})

test("折叠焦点恢复、reduced-motion 降级、130% 缩放、极端自定义色对比度与恢复默认", async ({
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
    data: { title: "第二轮缩放与颜色回归" },
  })

  const fixture = await browser.newPage({ viewport: { width: 320, height: 220 } })
  await fixture.setContent(`<div style="background:#f5f5f5;padding:12px"><h2>Original Slide</h2></div>`)
  const imgBuffer = await fixture.screenshot()
  await fixture.close()

  await page.emulateMedia({ reducedMotion: "no-preference" })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")

  const expandedWidth = await page.locator("#sn-sources-pane").evaluate((pane) => {
    const initialWidth = pane.getBoundingClientRect().width
    const collapse = pane.querySelector<HTMLButtonElement>('button[aria-label="折叠来源栏"]')!
    collapse.click()
    return new Promise<number>((resolve, reject) => {
      const deadline = performance.now() + 350
      const sample = () => {
        const width = pane.getBoundingClientRect().width
        if (width > 1 && width < initialWidth - 1) resolve(initialWidth)
        else if (performance.now() >= deadline) reject(new Error("侧栏折叠未经过中间宽度"))
        else requestAnimationFrame(sample)
      }
      requestAnimationFrame(sample)
    })
  })
  await page.getByRole("button", { name: "展开来源栏" }).click()
  await expect.poll(async () => Math.round((await page.locator("#sn-sources-pane").boundingBox())?.width ?? 0))
    .toBe(Math.round(expandedWidth))
  await page.emulateMedia({ reducedMotion: "reduce" })

  // Upload image so we can verify original preview remains independent of UI scale and theme color
  await page.getByLabel("选择要导入的资料文件").setInputFiles({
    name: "sample-slide.png",
    mimeType: "image/png",
    buffer: imgBuffer,
  })
  const previewImg = page.getByRole("img", { name: "sample-slide.png" })
  await expect
    .poll(() => previewImg.evaluate((el: HTMLImageElement) => el.naturalWidth))
    .toBeGreaterThan(0)

  // Reduced motion + keyboard collapse/expand focus recovery
  const collapseLeft = page.getByRole("button", { name: "折叠来源栏" })
  await collapseLeft.focus()
  await collapseLeft.press("Enter")
  await expect(page.locator("#sn-sources-pane")).toBeHidden()
  const restoreLeft = page.getByRole("button", { name: "展开来源栏" })
  await expect(restoreLeft).toBeFocused()
  await restoreLeft.press("Enter")
  await expect(page.locator("#sn-sources-pane")).toBeVisible()
  await expect(collapseLeft).toBeFocused()

  const transitionDur = await page
    .locator("#sn-sources-pane")
    .evaluate((el) => getComputedStyle(el).transitionDuration)
  expect(transitionDur).toBe("0s")

  // Settings defaults to 外观, scale 130% scales typography/controls while keeping image independent
  const baseFontPx = await page
    .locator(".sn-workspace")
    .evaluate((el) => Number.parseFloat(getComputedStyle(el).fontSize))
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await expect(page.getByRole("tab", { name: "外观", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )

  const scaleInput = page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true })
  await scaleInput.fill("130")
  await scaleInput.blur()
  const scaledFontPx = await page
    .locator(".sn-workspace")
    .evaluate((el) => Number.parseFloat(getComputedStyle(el).fontSize))
  expect(scaledFontPx).toBeGreaterThan(baseFontPx * 1.2)

  // Extreme bright custom color (#ffffff) in light mode -> still legible contrast & doesn't override errors
  const hexInput = page.getByLabel("自定义颜色代码", { exact: true })
  await hexInput.fill("#ffffff")
  await hexInput.blur()
  const lightAccentContrast = await page.locator(".sn-workspace").evaluate((el) => {
    const cs = getComputedStyle(el)
    return {
      accent: cs.getPropertyValue("--sn-accent").trim(),
      fill: cs.getPropertyValue("--sn-accent-fill").trim(),
      danger: cs.getPropertyValue("--sn-danger").trim(),
    }
  })
  expect(lightAccentContrast.accent).not.toBe("#ffffff")
  expect(lightAccentContrast.fill).not.toBe("#ffffff")
  expect(lightAccentContrast.danger).toBe("#b42318")

  // Invalid hex surfaces inline error without crashing or overwriting custom tokens
  await hexInput.fill("#zzzzzz")
  await hexInput.blur()
  await expect(page.getByRole("alert")).toContainText("合法的 6 位十六进制颜色")

  // Extreme dark custom color (#000000) in dark mode -> still legible contrast & preserves error/image
  await page.getByRole("button", { name: "深色" }).click()
  await hexInput.fill("#000000")
  await hexInput.blur()
  const darkAccentContrast = await page.locator(".sn-workspace").evaluate((el) => {
    const cs = getComputedStyle(el)
    return {
      accent: cs.getPropertyValue("--sn-accent").trim(),
      fill: cs.getPropertyValue("--sn-accent-fill").trim(),
      danger: cs.getPropertyValue("--sn-danger").trim(),
    }
  })
  expect(darkAccentContrast.accent).not.toBe("#000000")
  expect(darkAccentContrast.fill).not.toBe("#000000")
  expect(darkAccentContrast.danger).toBe("#f28b82")
  await page.getByRole("button", { name: "关闭设置" }).click()

  // Original image zoom remains independent (100% -> natural size, not 130% scaled)
  const imageTools = page.getByRole("toolbar", { name: "图片预览工具栏" })
  const originalSize = imageTools.getByRole("button", { name: "原始大小 100%", exact: true })
  if (await originalSize.isVisible()) {
    await originalSize.click()
  } else {
    await imageTools.getByRole("button", { name: "更多操作", exact: true }).click()
    await page.getByRole("menuitem", { name: "原始大小 100%", exact: true }).click()
  }
  const imgBox = await previewImg.boundingBox()
  expect(Math.round(imgBox!.width)).toBe(320)
  expect(await previewImg.evaluate((el) => getComputedStyle(el).filter)).toBe("none")

  // Reload persists 130% + dark + custom #000000
  await page.reload()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-scale", "1.3")
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", "dark")
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-accent", "custom")

  // Narrow viewport 390x844 at 130% scale: zero horizontal overflow and settings/nav reachable
  await page.setViewportSize({ width: 390, height: 844 })
  await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源", exact: true }).click()
  await expect(page.locator("#sn-sources-pane")).toBeVisible()
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await expect(page.getByRole("button", { name: "恢复默认", exact: true })).toBeVisible()
  const overflowAt130Mobile = await page.evaluate(
    () => document.documentElement.scrollWidth <= window.innerWidth,
  )
  expect(overflowAt130Mobile).toBe(true)

  // Reset appearance to defaults
  await page.getByRole("button", { name: "恢复默认", exact: true }).click()
  await page.getByRole("button", { name: "关闭设置" }).click()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", "light")
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-accent", "green")
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-scale", "1")
})
