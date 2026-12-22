import { expect, test } from "@playwright/test"
import { mkdirSync } from "node:fs"
import { join } from "node:path"

const SHOT_DIR = process.env.UI_MOMENTS_SHOT_DIR || ""

async function maybeShot(page: import("@playwright/test").Page, name: string) {
  if (!SHOT_DIR) return
  mkdirSync(SHOT_DIR, { recursive: true })
  await page.screenshot({ path: join(SHOT_DIR, name), fullPage: false })
}

test("UI Moments motion components work across light, dark, narrow viewports and reduced motion", async ({
  page,
  request,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = `动效验收-${Date.now()}`
  const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(created.status()).toBe(201)
  const nb = (await created.json()) as { id: string }

  for (const [name, content] of [
    ["第一章_导数.md", "# 导数\n\n导数描述函数瞬时变化率。"],
    ["第二章_积分.md", "# 积分\n\n定积分与原函数由牛顿-莱布尼茨公式联系。"],
  ]) {
    const up = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: { file: { name, mimeType: "text/markdown", buffer: Buffer.from(content, "utf-8") } },
    })
    expect(up.status()).toBe(201)
  }
  await expect
    .poll(async () => {
      const response = await request.get(`/api/v1/notebooks/${nb.id}/sources`)
      const items: { index_status: string }[] = await response.json()
      return items.filter((item) => item.index_status === "ready").length
    })
    .toBe(2)

  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: title }).click()

  // 1. Left rail sliding segmented indicator (来源 | 对话)
  const railSeg = page.getByRole("tablist", { name: "左侧栏模块" })
  const railIndicator = railSeg.locator(".sn-sliding-seg-indicator")
  await expect(railIndicator).toBeVisible()
  const t1 = await railIndicator.evaluate((el) => getComputedStyle(el).transform)
  await railSeg.getByRole("tab", { name: /对话/ }).click()
  await page.waitForTimeout(260)
  const t2 = await railIndicator.evaluate((el) => getComputedStyle(el).transform)
  expect(t2).not.toBe(t1)
  await railSeg.getByRole("tab", { name: /来源/ }).click()

  // 2. ExamPaperView: difficulty segments, NotchSlider (creativity, whitespace) + NumberStepper + StrokeCheckbox
  await page.locator('[data-studio-item-id="exam-paper"]').click()
  const exam = page.getByTestId("forge-exam-view")
  await expect(exam).toBeVisible()

  const diffSlider = exam.getByTestId("exam-difficulty-select")
  await expect(diffSlider).toBeVisible()
  await diffSlider.getByRole("button", { name: "L3", exact: true }).click()
  await expect(diffSlider.getByRole("button", { name:"L3", exact:true })).toHaveAttribute("aria-pressed", "true")
  await expect(exam.locator(".sn-plan-model > summary")).toHaveText("自定义高级选项")
  await exam.locator(".sn-custom-options > summary").click()

  const creativitySlider = exam.getByTestId("exam-creativity-select")
  await creativitySlider.getByRole("button", { name: "拓展迁移", exact: true }).click()
  await expect(creativitySlider.locator(".sn-notch-hint")).toContainText("灵活题型")

  const wsSlider = exam.getByTestId("exam-create-whitespace-select")
  await wsSlider.getByRole("button", { name: "充裕", exact: true }).click()
  await expect(wsSlider.locator('input[type="range"]')).toHaveAttribute("aria-valuetext", /充裕/)

  await page.waitForTimeout(280)
  await maybeShot(page, "01-exam-notch-sliders-light.png")

  await page.getByText("工具与成果",{exact:true}).click()
  // 3. FlashcardDeckView: NotchSlider + TagPicker focus tags
  await page.locator('[data-studio-item-id="flashcards"]').click()
  await page.locator(".sn-custom-options > summary:visible").click()
  const fcPicker = page.getByRole("combobox", { name: "制卡侧重点" })
  await expect(fcPicker).toBeVisible()
  await fcPicker.click()
  await fcPicker.fill("高频压轴")
  await fcPicker.press("Enter")
  await expect(page.locator('.sn-tag-chip[data-tag-value="高频压轴"]')).toBeVisible()
  await page.waitForTimeout(220)
  await maybeShot(page, "02-flashcard-tagpicker-light.png")

  // Remove custom tag via Backspace
  await fcPicker.press("Backspace")
  await expect(page.locator('.sn-tag-chip[data-tag-value="高频压轴"]')).toHaveCount(0)

  // 4. MistakeBookView: TagPicker PowerSearch filter bar
  await page.getByRole("button", { name:/^错题本/ }).first().click()
  const mistakeFilterCombo = page.getByRole("combobox", { name: "快捷筛选条件" })
  await expect(mistakeFilterCombo).toBeVisible()
  await mistakeFilterCombo.click()
  await page.getByRole("option", { name: "做错过" }).dispatchEvent("mousedown")
  await expect(page.locator('.sn-tag-chip[data-tag-value="origins::wrong"]')).toBeVisible()
  await maybeShot(page, "03-mistakes-tagpicker-light.png")

  // 5. Settings Drawer: Appearance (HueOrbitPicker + Dark theme) & Personalization & Providers
  await page.getByRole("button", { name: "设置" }).click()
  const hueWheel = page.getByRole("slider", { name: "环形色相选择器" })
  await expect(hueWheel).toBeVisible()
  await hueWheel.focus()
  const beforeHue = await hueWheel.getAttribute("aria-valuenow")
  await hueWheel.press("ArrowRight")
  const afterHue = await hueWheel.getAttribute("aria-valuenow")
  expect(afterHue).not.toBe(beforeHue)
  await page.waitForTimeout(260)
  await maybeShot(page, "04-settings-appearance-hue-orbit-light.png")

  // Personalization panel: sliding scope bar + Forge difficulty selector
  await page.getByRole("tab", { name: /个性化/ }).click()
  await expect(page.getByRole("combobox", { name: "默认难度" })).toBeVisible()
  await page.waitForTimeout(240)
  await maybeShot(page, "05-settings-personalization-light.png")

  // Switch to Dark theme and capture Dark screenshots
  await page.getByRole("tab", { name: /外观/ }).click()
  await page.getByRole("button", { name: /深色/ }).click()
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark")
  await page.waitForTimeout(260)
  await maybeShot(page, "06-settings-appearance-hue-orbit-dark.png")

  // Close settings drawer and check ExamPaper in Dark theme
  await page.keyboard.press("Escape")
  await page.locator('[data-studio-item-id="exam-paper"]').click()
  await page.waitForTimeout(260)
  await maybeShot(page, "07-exam-notch-sliders-dark.png")

  // 6. Narrow mobile viewport (390x844): verify zero horizontal overflow
  await page.setViewportSize({ width: 390, height: 844 })
  await page.waitForTimeout(260)
  const overflowX = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  )
  expect(overflowX).toBeLessThanOrEqual(2)
  await maybeShot(page, "08-mobile-narrow-exam-dark.png")

  // 7. Reduced motion verification
  await page.emulateMedia({ reducedMotion: "reduce" })
  const reducedDur = await page
    .locator(".sn-notch-thumb")
    .first()
    .evaluate((el) => parseFloat(getComputedStyle(el).transitionDuration || "0"))
  expect(reducedDur).toBeLessThanOrEqual(0.01)
})
