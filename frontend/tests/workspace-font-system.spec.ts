import { randomUUID } from "node:crypto"
import { mkdirSync } from "node:fs"
import { join } from "node:path"
import { expect, test, type APIRequestContext, type Page, type TestInfo } from "@playwright/test"
import { seedRows } from "./seed-rows"

async function createCourse(request: APIRequestContext, baseURL: string, title: string) {
  const headers = { Origin: baseURL, "X-ExamNotebook-Action": "workspace" }
  const response = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(response.status()).toBe(201)
  const { id } = await response.json()
  return { headers, id, path: `/api/v1/notebooks/${id}` }
}

function seedTypographyBook(info: TestInfo, notebookId: string) {
  const bookId = randomUUID()
  const chapterId = randomUUID()
  seedRows(
    info,
    `INSERT INTO forge_books (id, notebook_id, title, status, created_at, updated_at)
     VALUES (?, ?, '高等数学与经济学精讲 · 排版验收', 'completed', datetime('now'), datetime('now'))`,
    [bookId, notebookId],
  )
  seedRows(
    info,
    `INSERT INTO forge_book_chapters (id, book_id, notebook_id, chapter_index, title, status, created_at, updated_at)
     VALUES (?, ?, ?, 1, '第一章 供需均衡与微积分工具', 'ready', datetime('now'), datetime('now'))`,
    [chapterId, bookId, notebookId],
  )
  const markdown = [
    "# 市场均衡与导数灵敏度",
    "当需求函数 $Q_d(P) = 100 - 2P$ 与供给函数 $Q_s(P) = 20 + 2P$ 相等时，市场达到**稳定均衡（Stable Equilibrium）**。此时均衡价格 $P^* = 20$，均衡数量 $Q^* = 60$。",
    "## 2.1 瞬时变化率与弧弹性",
    "在连续模型中，价格变动引起的数量响应由导数刻画，即 **边际需求变化率** $Q_d'(P) = -2$；若采用中点法测算弧弹性：",
    "$$\\varepsilon = \\frac{\\Delta Q}{\\Delta P} \\cdot \\frac{P_1 + P_2}{Q_1 + Q_2}, \\qquad \\lim_{\\Delta x \\to 0} \\frac{f(x_0 + \\Delta x) - f(x_0)}{\\Delta x} = f'(x_0)$$",
    "### 2.1.1 关键对照表与边界条件",
    [
      "| 价格 P（元） | 需求量 Qd | 供给量 Qs | 市场状态 |",
      "|---|---:|---:|---|",
      "| 15 | 70 | 50 | **短缺 20** |",
      "| 20 | 60 | 60 | **出清均衡** |",
      "| 25 | 50 | 70 | 过剩 20 |",
    ].join("\n"),
    "> **重要结论**：当存在有效最高限价 $P_{\\max} < P^*$ 时，实际成交量取决于短边约束 $\\min(Q_d, Q_s)$。",
  ].join("\n\n")
  seedRows(
    info,
    `INSERT INTO forge_book_blocks (id, chapter_id, book_id, notebook_id, block_index, block_type, title, content_json, created_at, updated_at)
     VALUES (?, ?, ?, ?, 0, 'concept', '核心推导与对照', ?, datetime('now'), datetime('now'))`,
    [randomUUID(), chapterId, bookId, notebookId, JSON.stringify({ markdown })],
  )
  return bookId
}

async function openCourse(page: Page, title: string) {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
}

test("文渊双区字体体系：按需懒加载、预设切换、度量校准与四张视觉验收图", async ({ page, request, baseURL }, info) => {
  test.setTimeout(90000)
  const shotDir = process.env.EXAMNOTEBOOK_FONT_SHOT_DIR || ""
  if (shotDir) mkdirSync(shotDir, { recursive: true })

  const fontRequests: { url: string; bytes: number }[] = []
  page.on("response", async (res) => {
    const url = res.url()
    if (!url.includes("/fonts/")) return
    let bytes = 0
    try {
      bytes = (await res.body()).byteLength
    } catch {
      bytes = 0
    }
    fontRequests.push({ url, bytes })
  })

  const title = "字体体系实测课程"
  const { id } = await createCourse(request, baseURL!, title)
  const bookId = seedTypographyBook(info, id)

  await page.addInitScript(() => {
    localStorage.setItem("examnotebook.studyBook.readerPrefs.v1", JSON.stringify({ layout: "scroll" }))
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await openCourse(page, title)
  await page.locator(`[data-forge-feed-id="${bookId}"]`).click()
  await expect(page.locator(".sn-book-paper-prose .katex").first()).toBeVisible()
  await page.evaluate(() => document.fonts.ready)

  // 1. Default lazy-loading check: WenYuan Serif & Sans loaded; WenYuan Rounded strictly 0 bytes!
  const serifHits = fontRequests.filter((r) => r.url.includes("/fonts/wenyuan-serif-sc/"))
  const sansHits = fontRequests.filter((r) => r.url.includes("/fonts/wenyuan-sans-sc/"))
  const roundedBytes = fontRequests
    .filter((r) => r.url.includes("/fonts/wenyuan-rounded-sc/"))
    .reduce((sum, r) => sum + r.bytes, 0)
  expect(serifHits.length).toBeGreaterThan(0)
  expect(sansHits.length).toBeGreaterThan(0)
  expect(roundedBytes).toBe(0)

  // 2. Verify StudyBook default WenYuan Serif styling, true weight synthesis=none, and KaTeX scale
  const bookMetrics = await page.evaluate(() => {
    const ws = document.querySelector(".sn-workspace") as HTMLElement
    const prose = document.querySelector(".sn-book-paper-prose") as HTMLElement
    const h1 = prose.querySelector("h1") as HTMLElement
    const h2 = prose.querySelector("h2") as HTMLElement
    const h3 = prose.querySelector("h3") as HTMLElement
    const p = prose.querySelector("p") as HTMLElement
    const topbar = document.querySelector(".sn-topbar") as HTMLElement
    return {
      wsKatexScale: getComputedStyle(ws).getPropertyValue("--sn-katex-scale").trim(),
      proseFont: getComputedStyle(prose).fontFamily,
      proseSynth: getComputedStyle(prose).fontSynthesisWeight,
      topbarFont: getComputedStyle(topbar).fontFamily,
      h1Size: parseFloat(getComputedStyle(h1).fontSize),
      h2Size: parseFloat(getComputedStyle(h2).fontSize),
      h3Size: parseFloat(getComputedStyle(h3).fontSize),
      pSize: parseFloat(getComputedStyle(p).fontSize),
      h1Weight: getComputedStyle(h1).fontWeight,
    }
  })
  expect(bookMetrics.wsKatexScale).toBe("1.07")
  expect(bookMetrics.proseFont).toContain("SNWenYuanSerifSC")
  expect(bookMetrics.proseSynth).toBe("none")
  expect(bookMetrics.topbarFont).toContain("SNWenYuanSansSC")
  expect(bookMetrics.h1Weight).toBe("700")
  expect(bookMetrics.h1Size).toBeGreaterThan(bookMetrics.h2Size)
  expect(bookMetrics.h2Size).toBeGreaterThan(bookMetrics.h3Size)
  expect(bookMetrics.h3Size).toBeGreaterThan(bookMetrics.pSize)

  if (shotDir) {
    await page.screenshot({
      path: join(shotDir, "03-studybook-wenyuan-serif-desktop.png"),
      animations: "disabled",
    })
  }

  // 3. Open Settings -> 外观与阅读 (Light mode)
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await expect(page.getByTestId("font-live-preview")).toBeVisible()
  await expect(page.getByTestId("font-preset-academic")).toHaveAttribute("aria-pressed", "true")
  await page.evaluate(() => {
    const preview = document.querySelector('[data-testid="font-live-preview"]')
    preview?.scrollIntoView({ block: "start" })
    return document.fonts.ready
  })

  if (shotDir) {
    await page.screenshot({
      path: join(shotDir, "01-settings-fonts-light.png"),
      animations: "disabled",
    })
  }

  // 4. Switch to Dark mode + Modern preset (WenYuan Sans + Outfit)
  await page.getByRole("button", { name: "深色", exact: true }).click()
  await page.getByTestId("font-preset-modern").click()
  await expect(page.getByTestId("font-preset-modern")).toHaveAttribute("aria-pressed", "true")
  await page.evaluate(() => {
    const preview = document.querySelector('[data-testid="font-live-preview"]')
    preview?.scrollIntoView({ block: "start" })
    return document.fonts.ready
  })

  const modernMetrics = await page.evaluate(() => {
    const ws = document.querySelector(".sn-workspace") as HTMLElement
    const previewBody = document.querySelector('[data-testid="font-preview-body"]') as HTMLElement
    const topbar = document.querySelector(".sn-topbar") as HTMLElement
    return {
      previewFont: getComputedStyle(previewBody).fontFamily,
      topbarFont: getComputedStyle(topbar).fontFamily,
      katexScale: getComputedStyle(ws).getPropertyValue("--sn-katex-scale").trim(),
      synth: getComputedStyle(previewBody).fontSynthesisWeight,
    }
  })
  expect(modernMetrics.previewFont).toContain("Outfit")
  expect(modernMetrics.previewFont).toContain("SNWenYuanSansSC")
  expect(modernMetrics.topbarFont).toContain("Outfit")
  expect(modernMetrics.katexScale).toBe("1.06")
  expect(modernMetrics.synth).toBe("none")

  if (shotDir) {
    await page.screenshot({
      path: join(shotDir, "02-settings-fonts-dark-modern.png"),
      animations: "disabled",
    })
  }

  // 5. Switch to KaiTi + verify +6% visual scale, synthesis=auto, katexScale=1.02, and monotonic heading scale at 12 / 17.5 / 28px
  const topbarFontSizeBefore = await page.evaluate(() =>
    parseFloat(getComputedStyle(document.querySelector(".sn-topbar")!).fontSize),
  )
  await page.getByTestId("font-reading-zh-select").click()
  await page.locator('[role="listbox"] [data-option-value="system-kaiti"]').click()
  await expect(page.getByTestId("font-preset-status")).toHaveText("自定义组合")

  const kaitiMetrics = await page.evaluate(() => {
    const ws = document.querySelector(".sn-workspace") as HTMLElement
    const previewBody = document.querySelector('[data-testid="font-preview-body"]') as HTMLElement
    const topbar = document.querySelector(".sn-topbar") as HTMLElement
    return {
      previewFont: getComputedStyle(previewBody).fontFamily,
      synth: getComputedStyle(previewBody).fontSynthesisWeight,
      katexScale: getComputedStyle(ws).getPropertyValue("--sn-katex-scale").trim(),
      readingScale: getComputedStyle(ws).getPropertyValue("--sn-reading-font-scale").trim(),
      topbarFontSize: parseFloat(getComputedStyle(topbar).fontSize),
    }
  })
  expect(kaitiMetrics.previewFont).toContain("KaiTi")
  expect(kaitiMetrics.synth).toBe("auto")
  expect(kaitiMetrics.katexScale).toBe("1.02")
  expect(kaitiMetrics.readingScale).toBe("1.06")
  expect(kaitiMetrics.topbarFontSize).toBeCloseTo(topbarFontSizeBefore, 1)

  const sizeInput = page.getByTestId("reading-size-input")
  for (const targetSize of [12, 17.5, 28]) {
    await sizeInput.fill(String(targetSize))
    await sizeInput.press("Enter")
    const scaleCheck = await page.evaluate(() => {
      const h1 = document.querySelector('[data-testid="font-preview-heading"]') as HTMLElement
      const h2 = document.querySelector('[data-testid="font-preview-subheading"]') as HTMLElement
      const body = document.querySelector('[data-testid="font-preview-body"]') as HTMLElement
      return {
        h1: parseFloat(getComputedStyle(h1).fontSize),
        h2: parseFloat(getComputedStyle(h2).fontSize),
        body: parseFloat(getComputedStyle(body).fontSize),
      }
    })
    expect(scaleCheck.body).toBeCloseTo(targetSize * 1.06, 0)
    expect(scaleCheck.h1).toBeGreaterThan(scaleCheck.h2)
    expect(scaleCheck.h2).toBeGreaterThan(scaleCheck.body)
  }

  // Restore 17.5px + Light + Soft preset (verifying WenYuan Rounded loads on demand!)
  await sizeInput.fill("17.5")
  await sizeInput.press("Enter")
  await page.getByRole("button", { name: "浅色", exact: true }).click()
  await page.getByTestId("font-preset-soft").click()
  await page.evaluate(() => document.fonts.ready)
  await expect
    .poll(() => fontRequests.filter((r) => r.url.includes("/fonts/wenyuan-rounded-sc/")).length)
    .toBeGreaterThan(0)

  // 6. 390x844 mobile viewport check (zero horizontal overflow + clean single-column layout)
  await page.getByTestId("font-preset-academic").click()
  await page.setViewportSize({ width: 390, height: 844 })
  const mobileAppearanceTab = page.locator(".sn-settings-nav-btn", { hasText: "外观与阅读" })
  if (await mobileAppearanceTab.isVisible()) {
    await mobileAppearanceTab.click()
  }
  await expect(page.getByTestId("font-live-preview")).toBeVisible()
  await page.evaluate(() => {
    const preview = document.querySelector('[data-testid="font-live-preview"]')
    preview?.scrollIntoView({ block: "start" })
    return document.fonts.ready
  })
  const mobileOverflow = await page.evaluate(() => {
    const body = document.querySelector(".sn-settings-body") as HTMLElement | null
    const target = body ?? document.documentElement
    return target.scrollWidth > target.clientWidth + 2
  })
  expect(mobileOverflow).toBe(false)

  if (shotDir) {
    await page.screenshot({
      path: join(shotDir, "04-mobile-390px-fonts.png"),
      animations: "disabled",
    })
  }
})
