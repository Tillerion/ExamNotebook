import { expect, test, type Locator, type Page } from "@playwright/test"
import { randomUUID } from "node:crypto"
import { mkdirSync } from "node:fs"
import { join } from "node:path"
import { seedRows } from "./seed-rows"

function makeWideTable(tag: string, rows = 26, cols = 12): string {
  const header = `| 编号 | ${Array.from({ length: cols }, (_, i) => `${tag}列${i + 1}`).join(" | ")} |`
  const sep = `| --- | ${Array.from({ length: cols }, () => "---").join(" | ")} |`
  const body = Array.from(
    { length: rows },
    (_, r) =>
      `| ${tag}-${r + 1} | ${Array.from({ length: cols }, (_, c) => `值${r + 1}_${c + 1}_较长单元格`).join(" | ")} |`,
  ).join("\n")
  return `${header}\n${sep}\n${body}`
}

const SAMPLE_CHART = JSON.stringify({
  title: "各章节得分对比",
  chartType: "bar",
  height: 460,
  categories: Array.from({ length: 16 }, (_, i) => `第${i + 1}周`),
  series: [
    { name: "实验组", values: Array.from({ length: 16 }, (_, i) => 60 + ((i * 7) % 35)) },
    { name: "对照组", values: Array.from({ length: 16 }, (_, i) => 52 + ((i * 5) % 30)) },
  ],
})

const SAMPLE_SVG = [
  `<svg viewBox="0 0 1100 320" xmlns="http://www.w3.org/2000/svg">`,
  `<rect x="0" y="0" width="1100" height="320" rx="16" fill="#1d6f63" opacity="0.16"/>`,
  `<rect x="40" y="60" width="240" height="200" rx="12" fill="#1d6f63"/>`,
  `<rect x="420" y="60" width="240" height="200" rx="12" fill="#2d8a7e"/>`,
  `<rect x="800" y="60" width="240" height="200" rx="12" fill="#3fa396"/>`,
  `<text x="160" y="168" fill="#ffffff" font-size="24" text-anchor="middle">阶段一</text>`,
  `<text x="540" y="168" fill="#ffffff" font-size="24" text-anchor="middle">阶段二</text>`,
  `<text x="920" y="168" fill="#ffffff" font-size="24" text-anchor="middle">阶段三</text>`,
  `</svg>`,
].join("")

const SAMPLE_MERMAID = [
  "flowchart LR",
  "A[原始需求输入] --> B[模型结构拆解] --> C[宽表与图表排版] --> D[全屏交互校验] --> E[阅读位置精准恢复]",
].join("\n")

const SAMPLE_CODE = Array.from(
  { length: 42 },
  (_, i) =>
    `export function computeStep_${i + 1}(input: number, factor = ${i + 2}): number { return Math.round((input * factor + ${i}) * 100) / 100 }`,
).join("\n")

function buildRichChapterMarkdown(): string {
  const prose =
    "本节系统分析多个宽表、数据图表、矢量流程图与长代码在连续翻阅场景下的排版稳定性。\n\n".repeat(4)
  return [
    "### 一、核心对比总表（甲）",
    prose,
    makeWideTable("甲", 28, 12),
    prose,
    "### 二、多期统计图表",
    `~~~chart\n${SAMPLE_CHART}\n~~~`,
    prose,
    "### 三、关键流程图（Mermaid + SVG）",
    `~~~mermaid\n${SAMPLE_MERMAID}\n~~~`,
    "",
    `~~~svg\n${SAMPLE_SVG}\n~~~`,
    prose,
    "### 四、核心对比总表（乙）",
    makeWideTable("乙", 26, 12),
    prose,
    "### 五、参考实现代码",
    `~~~ts\n${SAMPLE_CODE}\n~~~`,
    prose,
  ].join("\n\n")
}

interface ScrollStabilitySample {
  scrollerMinH: number
  scrollerMaxH: number
  surfaceMinH: number
  surfaceMaxH: number
  dockNodesSeen: number
  externalFullscreenButtonsSeen: number
}

async function runRapidScrollAudit(
  scroller: Locator,
  surfaceSelector: string,
  stopAtMaxRatio = 1,
): Promise<ScrollStabilitySample> {
  return scroller.evaluate(
    async (el, { surfaceSel, maxRatio }) => {
      const surface = document.querySelector<HTMLElement>(surfaceSel)
      if (!surface) {
        throw new Error(`Missing surface (${surfaceSel})`)
      }

      let scrollerMinH = el.clientHeight
      let scrollerMaxH = el.clientHeight
      let surfaceMinH = Math.round(surface.getBoundingClientRect().height)
      let surfaceMaxH = surfaceMinH
      let dockNodesSeen = 0
      let externalFullscreenButtonsSeen = 0

      const sample = () => {
        const sh = el.clientHeight
        if (sh < scrollerMinH) scrollerMinH = sh
        if (sh > scrollerMaxH) scrollerMaxH = sh
        const bh = Math.round(surface.getBoundingClientRect().height)
        if (bh < surfaceMinH) surfaceMinH = bh
        if (bh > surfaceMaxH) surfaceMaxH = bh

        const docks = document.querySelectorAll(".sn-wide-dock,.sn-reading-actions")
        if (docks.length > dockNodesSeen) dockNodesSeen = docks.length

        // Check that no dynamic fullscreen button exists outside inline static .sn-wide-tools
        const strayButtons = Array.from(document.querySelectorAll<HTMLButtonElement>("button")).filter(
          (btn) => {
            if (btn.closest(".sn-wide-tools,dialog")) return false
            const label = `${btn.getAttribute("aria-label") || ""} ${btn.textContent || ""}`.trim()
            return /全屏查看表格|全屏显示表格|全屏读图|全屏查看图示|全屏查看代码/.test(label)
          },
        )
        if (strayButtons.length > externalFullscreenButtonsSeen) {
          externalFullscreenButtonsSeen = strayButtons.length
        }
      }

      let running = true
      const loop = () => {
        sample()
        if (running) requestAnimationFrame(loop)
      }
      requestAnimationFrame(loop)

      const maxScroll = Math.max(0, Math.round((el.scrollHeight - el.clientHeight) * maxRatio))
      const steps = 28
      for (let i = 1; i <= steps; i++) {
        el.scrollTop = Math.round((maxScroll * i) / steps)
        sample()
        await new Promise((r) => setTimeout(r, 22))
      }
      for (let i = steps - 1; i >= 0; i--) {
        el.scrollTop = Math.round((maxScroll * i) / steps)
        sample()
        await new Promise((r) => setTimeout(r, 22))
      }

      running = false
      await new Promise((r) => requestAnimationFrame(r))
      sample()

      return {
        scrollerMinH,
        scrollerMaxH,
        surfaceMinH,
        surfaceMaxH,
        dockNodesSeen,
        externalFullscreenButtonsSeen,
      }
    },
    { surfaceSel: surfaceSelector, maxRatio: stopAtMaxRatio },
  )
}

async function selectNotebook(page: Page, title: string) {
  await page.getByRole("button", { name: "切换课程", exact: true }).first().click()
  await page.getByRole("button", { name: title, exact: true }).click()
}

function getEvidenceDir(): string | null {
  const dir = process.env.EXAMNOTEBOOK_EVIDENCE_DIR
  if (!dir) return null
  mkdirSync(dir, { recursive: true })
  return dir
}

for (const cfg of [
  { width: 1440, height: 900, theme: "light" as const, tag: "desktop-light" },
  { width: 1440, height: 900, theme: "dark" as const, tag: "desktop-dark" },
  { width: 390, height: 844, theme: "light" as const, tag: "mobile-light" },
  { width: 390, height: 844, theme: "dark" as const, tag: "mobile-dark" },
]) {
  test(`精讲教材快速翻动无底栏全屏提示且零抽搐 (${cfg.tag})`, async ({
    page,
    request,
    baseURL,
  }, info) => {
    const title = `教材防抽搐-${cfg.tag}`
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const { id: notebookId } = await (
      await request.post("/api/v1/notebooks", { headers, data: { title } })
    ).json()

    const bookId = randomUUID()
    const chapterId = randomUUID()
    const blockId = randomUUID()
    const chapterMd = buildRichChapterMarkdown()

    seedRows(
      info,
      `INSERT INTO forge_books (id,notebook_id,title,subtitle,depth_preset,status,config_json,meta_json,source_ids_json,conversation_ids_json,revision,created_at,updated_at)
       VALUES (?,?,?,?, 'standard', 'completed', '{}', '{}', '[]', '[]', 1, datetime('now'), datetime('now'))`,
      [bookId, notebookId, "精讲教材防抽搐专测", "宽表与可视化稳定阅读"],
    )
    seedRows(
      info,
      `INSERT INTO forge_book_chapters (id,book_id,notebook_id,chapter_index,title,goal,status,priority_flag,estimated_minutes,key_concepts_json,error_message,compiled_model,revision,created_at,updated_at)
       VALUES (?,?,?,1,'第一章 宽表与可视化组件稳定性','验证移除动态底栏提示后零高度抖动','ready','normal',12,'["宽表","图表","SVG"]','','mock',1,datetime('now'),datetime('now'))`,
      [chapterId, bookId, notebookId],
    )
    seedRows(
      info,
      `INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,title,content_json,source_refs_json,revision,created_at,updated_at)
       VALUES (?,?,?,?,1,'concept','核心组件全量排版',?,'[]',1,datetime('now'),datetime('now'))`,
      [blockId, chapterId, bookId, notebookId, JSON.stringify({ markdown: chapterMd })],
    )

    await page.addInitScript(
      ({ themeMode }) => {
        localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ themeMode }))
        localStorage.setItem(
          "examnotebook.studyBook.readerPrefs.v1",
          JSON.stringify({ layout: "scroll", effect: "slide", speed: "standard" }),
        )
      },
      { themeMode: cfg.theme },
    )

    await page.setViewportSize({ width: cfg.width, height: cfg.height })
    await page.goto(cfg.width < 768 ? "/?preview=fusion" : "/")
    await selectNotebook(page, title)

    if (cfg.width < 768) {
      await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).click()
    }
    await page.locator('[data-forge-feed-kind="study_book"]:visible').first().click()

    const stage = page.getByTestId("book-scroll-stage")
    await expect(stage).toBeVisible()
    await expect(stage.locator(".sn-markdown-table-scroll").first()).toBeVisible()
    await expect(stage.locator(".sn-chart-scroll canvas").first()).toBeVisible()
    await expect(stage.locator(".sn-svg-preview-stage svg").first()).toBeVisible()

    await stage.evaluate((el) => {
      el.scrollTop = 0
    })
    await page.waitForTimeout(150)

    const surfaceSel = '.sn-tab-zoom-boundary:has([data-testid="book-scroll-stage"]) > .sn-tab-zoom-surface'
    const audit = await runRapidScrollAudit(stage, surfaceSel)
    console.log("STUDYBOOK_AUDIT", cfg.tag, audit)

    // Core invariants:
    expect(audit.scrollerMaxH - audit.scrollerMinH).toBe(0)
    expect(audit.surfaceMaxH - audit.surfaceMinH).toBe(0)
    expect(audit.dockNodesSeen).toBe(0)
    expect(audit.externalFullscreenButtonsSeen).toBe(0)

    // Scroll into middle of wide table -> bottom bar stays completely clean (0 dynamic buttons, 0px shift)
    const beforeHeight = await stage.evaluate((el) => el.clientHeight)
    const table = stage.locator(".sn-markdown-table-scroll").first()
    await table.evaluate((el) => {
      const scroller = el.closest('[data-testid="book-scroll-stage"]')!
      scroller.scrollTop += el.getBoundingClientRect().top - scroller.getBoundingClientRect().top + 180
      el.scrollLeft = 90
    })
    await page.waitForTimeout(200)
    await expect(page.locator(".sn-wide-dock")).toHaveCount(0)
    expect(await stage.evaluate((el) => el.clientHeight)).toBe(beforeHeight)

    const evidenceDir = getEvidenceDir()
    const shotPath = evidenceDir
      ? join(evidenceDir, `studybook-${cfg.tag}-clean-bottom.png`)
      : info.outputPath(`studybook-${cfg.tag}-clean-bottom.png`)
    await page.screenshot({ path: shotPath, animations: "disabled" })

    // Inline static top toolbar button above table still works 100% and restores scroll & focus
    const inlineTableBtn = table.locator("..").getByRole("button", { name: "全屏查看表格" }).first()
    await inlineTableBtn.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await expect(inlineTableBtn).toBeInViewport({ ratio: 1 })
    const tablePos = () =>
      table.evaluate((el) => [
        el.scrollLeft,
        el.closest('[data-testid="book-scroll-stage"]')!.scrollTop,
      ])
    const savedTablePos = await tablePos()
    expect(savedTablePos[0]).toBeGreaterThan(0)
    await inlineTableBtn.click()
    const tableDialog = page.getByRole("dialog", { name: "查看表格" })
    await expect(tableDialog).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(tableDialog).toBeHidden()
    await expect(inlineTableBtn).toBeFocused()
    await expect.poll(tablePos).toEqual(savedTablePos)

    // Inline static top toolbar button above chart still works 100%
    const chartBox = stage.locator(".sn-chart-scroll").first()
    const inlineChartBtn = chartBox.locator("..").getByRole("button", { name: "全屏读图" }).first()
    await inlineChartBtn.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await expect(inlineChartBtn).toBeInViewport({ ratio: 1 })
    expect(await stage.evaluate((el) => el.clientHeight)).toBe(beforeHeight)
    await inlineChartBtn.click()
    await expect(page.getByRole("dialog", { name: "全屏读图" }).locator("canvas")).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(inlineChartBtn).toBeFocused()

    // On desktop light, also verify StudyBook paginated mode has 0px stage jitter & 0 dynamic dock nodes
    if (cfg.tag === "desktop-light") {
      await page.getByTestId("book-layout-toggle-btn").click()
      await page.getByRole("radio", { name: /单页/ }).click()
      const sheet = page.getByTestId("book-chapter-sheet")
      await expect(sheet).toHaveClass(/is-paginated/)
      await page.waitForTimeout(250)

      const stageBody = page.locator(".sn-book-stage-body")
      const initialH = Math.round((await stageBody.boundingBox())!.height)
      const initialTotal = await sheet.getAttribute("data-total-pages")
      const nextBtn = page.getByTestId("book-page-next-btn")
      const prevBtn = page.getByTestId("book-page-prev-btn")

      for (let i = 0; i < 4 && (await nextBtn.isEnabled()); i++) {
        await nextBtn.click()
        await page.waitForTimeout(80)
        expect(Math.round((await stageBody.boundingBox())!.height)).toBe(initialH)
        await expect(page.locator(".sn-wide-dock")).toHaveCount(0)
      }
      for (let i = 0; i < 4 && (await prevBtn.isEnabled()); i++) {
        await prevBtn.click()
        await page.waitForTimeout(80)
        expect(Math.round((await stageBody.boundingBox())!.height)).toBe(initialH)
        await expect(page.locator(".sn-wide-dock")).toHaveCount(0)
      }
      expect(await sheet.getAttribute("data-total-pages")).toBe(initialTotal)
    }
  })
}

for (const width of [1440, 390]) {
  test(`精选报告与来源 Markdown 快速滚动无底栏提示且零抖动 (${width}px)`, async ({
    page,
    request,
    baseURL,
  }, info) => {
    const title = `多入口防抖-${width}`
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const { id: notebookId } = await (
      await request.post("/api/v1/notebooks", { headers, data: { title } })
    ).json()

    const richMd = buildRichChapterMarkdown()
    seedRows(
      info,
      `INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
       VALUES (?,?,'report',?,?,'{}',datetime('now'),datetime('now'))`,
      [randomUUID(), notebookId, "多组件防抽搐报告", richMd],
    )
    await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
      headers,
      multipart: {
        file: {
          name: "多表格讲义.md",
          mimeType: "text/markdown",
          buffer: Buffer.from(`# 多表格讲义\n\n${richMd}`),
        },
      },
    })

    await page.setViewportSize({ width, height: 844 })
    await page.goto(width < 768 ? "/?preview=fusion" : "/")
    await selectNotebook(page, title)

    // 1) CuratedReport rapid scroll check
    if (width < 768) {
      await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).click()
    }
    await page.locator('[data-forge-feed-kind="report"]:visible').first().click()
    const reportSheet = page.getByTestId("report-content-sheet")
    await expect(reportSheet).toBeVisible()
    await expect(reportSheet.locator(".sn-markdown-table-scroll").first()).toBeVisible()

    const reportScrollerSel = await reportSheet.evaluate((el) => {
      let cur: HTMLElement | null = el as HTMLElement
      while (cur) {
        const oy = getComputedStyle(cur).overflowY
        if ((oy === "auto" || oy === "scroll") && cur.scrollHeight > cur.clientHeight + 20) {
          cur.setAttribute("data-jitter-test-scroller", "report")
          return '[data-jitter-test-scroller="report"]'
        }
        cur = cur.parentElement
      }
      return ""
    })
    expect(reportScrollerSel).not.toBe("")
    const reportScroller = page.locator(reportScrollerSel)
    const reportSurfaceSel =
      '.sn-tab-zoom-boundary:has([data-testid="report-content-sheet"]) > .sn-tab-zoom-surface'

    const reportAudit = await runRapidScrollAudit(reportScroller, reportSurfaceSel)
    console.log("REPORT_AUDIT", width, reportAudit)
    expect(reportAudit.scrollerMaxH - reportAudit.scrollerMinH).toBe(0)
    expect(reportAudit.surfaceMaxH - reportAudit.surfaceMinH).toBe(0)
    expect(reportAudit.dockNodesSeen).toBe(0)
    expect(reportAudit.externalFullscreenButtonsSeen).toBe(0)

    // Inline static table button in CuratedReport works
    const reportInlineBtn = reportSheet.getByRole("button", { name: "全屏查看表格" }).first()
    await reportInlineBtn.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await reportInlineBtn.click()
    await expect(page.getByRole("dialog", { name: "查看表格" })).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(reportInlineBtn).toBeFocused()

    // 2) Source Markdown reader rapid scroll check
    if (width < 768) {
      await page.getByRole("button", { name: "返回列表" }).click()
      await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "来源" }).click()
    }
    await page.getByText("多表格讲义.md", { exact: true }).first().click()
    const sourceMd = page.locator(".sn-reader-markdown-root:visible").first()
    await expect(sourceMd).toBeVisible()
    await expect(sourceMd.locator(".sn-markdown-table-scroll").first()).toBeVisible()

    const srcScrollerSel = await sourceMd.evaluate((el) => {
      let cur: HTMLElement | null = el as HTMLElement
      while (cur) {
        const oy = getComputedStyle(cur).overflowY
        if ((oy === "auto" || oy === "scroll") && cur.scrollHeight > cur.clientHeight + 20) {
          cur.setAttribute("data-jitter-test-scroller", "source")
          return '[data-jitter-test-scroller="source"]'
        }
        cur = cur.parentElement
      }
      return ""
    })
    expect(srcScrollerSel).not.toBe("")
    const srcScroller = page.locator(srcScrollerSel)
    const srcSurfaceSel =
      '.sn-tab-zoom-boundary:has([data-jitter-test-scroller="source"]) > .sn-tab-zoom-surface'

    const srcAudit = await runRapidScrollAudit(srcScroller, srcSurfaceSel)
    console.log("SOURCE_AUDIT", width, srcAudit)
    expect(srcAudit.scrollerMaxH - srcAudit.scrollerMinH).toBe(0)
    expect(srcAudit.surfaceMaxH - srcAudit.surfaceMinH).toBe(0)
    expect(srcAudit.dockNodesSeen).toBe(0)
    expect(srcAudit.externalFullscreenButtonsSeen).toBe(0)
  })
}

for (const width of [1440, 390]) {
  test(`对话区快速滚动无底栏全屏提示、零抽搐且顶部按钮正常 (${width}px)`, async ({
    page,
    request,
    baseURL,
  }, info) => {
    const title = `对话防抖-${width}`
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const { id: notebookId } = await (
      await request.post("/api/v1/notebooks", { headers, data: { title } })
    ).json()

    const cid = randomUUID()
    seedRows(
      info,
      "INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",
      [cid, notebookId, "长表格对话"],
    )
    seedRows(
      info,
      "INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",
      [randomUUID(), cid, JSON.stringify({ text: buildRichChapterMarkdown() })],
    )

    await page.setViewportSize({ width, height: 844 })
    await page.goto(width < 768 ? "/?preview=fusion" : "/")
    await selectNotebook(page, title)
    if (width >= 768) {
      await page.getByRole("tab", { name: /^对话/ }).first().click()
      await page.getByTestId("left-conversations-drawer").getByRole("button", { name: /长表格对话/ }).click()
    }

    const box = page.locator(".sn-journal-messages-wrap:visible").first()
    await expect(box.locator(".sn-markdown-table-scroll").first()).toBeVisible()
    const input = page.locator(".sn-journal-composer-input:visible").first()
    await input.fill("阅读教材防抽搐草稿")
    await input.blur()

    // Start scrolled up (where ScrollToBottomPill is steadily visible) and rapidly scroll across all tables/charts/SVGs.
    await box.evaluate((el) => {
      el.scrollTop = 0
    })
    await page.waitForTimeout(150)

    const chatAudit = await runRapidScrollAudit(box, ".sn-journal-thread-only .sn-scroll-bottom-wrap", 0.8)
    console.log("CHAT_AUDIT", width, chatAudit)
    expect(chatAudit.scrollerMaxH - chatAudit.scrollerMinH).toBe(0)
    expect(chatAudit.surfaceMaxH - chatAudit.surfaceMinH).toBe(0)
    expect(chatAudit.dockNodesSeen).toBe(0)
    expect(chatAudit.externalFullscreenButtonsSeen).toBe(0)

    const evidenceDir = getEvidenceDir()
    const table = box.locator(".sn-markdown-table-scroll").first()
    await table.evaluate((el) => {
      const pane = el.closest(".sn-journal-messages-wrap")!
      pane.scrollTop += el.getBoundingClientRect().top - pane.getBoundingClientRect().top + 180
      el.scrollLeft = 75
    })
    await page.waitForTimeout(180)
    await expect(page.locator(".sn-wide-dock")).toHaveCount(0)
    if (evidenceDir) {
      await page.screenshot({
        path: join(evidenceDir, `chat-${width}-clean-bottom.png`),
        animations: "disabled",
      })
    }

    // Inline static button at top of table still opens fullscreen and restores scroll, focus & draft
    const inlineBtn = table.locator("..").getByRole("button", { name: "全屏查看表格" }).first()
    await inlineBtn.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await expect(inlineBtn).toBeInViewport({ ratio: 1 })
    const pos = () =>
      table.evaluate((el) => [el.scrollLeft, el.closest(".sn-journal-messages-wrap")!.scrollTop])
    const saved = await pos()
    await inlineBtn.click()
    const dialog = page.getByRole("dialog", { name: "查看表格" })
    await expect(dialog).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(dialog).toBeHidden()
    await expect(inlineBtn).toBeFocused()
    await expect.poll(pos).toEqual(saved)
    await expect(input).toHaveValue("阅读教材防抽搐草稿")
  })
}
