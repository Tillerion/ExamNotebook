import { expect, test, type Page } from "@playwright/test"
import { mkdirSync } from "node:fs"
import { join } from "node:path"

const SHOTS_DIR = process.env.CAPTURE_TYPOGRAPHY_SHOTS_DIR || ""

async function maybeShot(page: Page, filename: string) {
  if (!SHOTS_DIR) return
  mkdirSync(SHOTS_DIR, { recursive: true })
  await page.screenshot({
    path: join(SHOTS_DIR, filename),
    animations: "disabled",
  })
}

async function setReadingTypography(page: Page, sizePx: number, spacing?: number) {
  await page.locator(".sn-workspace").evaluate(
    (el, payload) => {
      const node = el as HTMLElement
      node.style.setProperty("--sn-study-size", `${payload.sizePx}px`)
      if (payload.spacing !== undefined) {
        node.style.setProperty("--sn-study-leading", String(payload.spacing))
      }
    },
    { sizePx, spacing },
  )
}

function assertMonotonicHierarchy(
  label: string,
  metrics: {
    body: number
    h1: number
    h2: number
    h3: number
    h4: number
    h5: number
    h6: number
  },
  expectedBody: number,
) {
  expect(metrics.body, `${label}: body should match ${expectedBody}px`).toBeCloseTo(expectedBody, 1)
  expect(metrics.h1, `${label}: H1 > H2`).toBeGreaterThan(metrics.h2)
  expect(metrics.h2, `${label}: H2 > H3`).toBeGreaterThan(metrics.h3)
  expect(metrics.h3, `${label}: H3 > H4`).toBeGreaterThan(metrics.h4)
  expect(metrics.h4, `${label}: H4 >= H5`).toBeGreaterThanOrEqual(metrics.h5)
  expect(metrics.h5, `${label}: H5 >= H6`).toBeGreaterThanOrEqual(metrics.h6)
  expect(metrics.h6, `${label}: H6 >= body`).toBeGreaterThanOrEqual(metrics.body - 0.05)
}

test.describe("Typography range, keyboard editing, and monotonic heading scale", () => {
  test("supports expanded bounds, custom keyboard numeric input, and ArrowLeft/ArrowRight micro-adjust", async ({
    page,
    request,
    baseURL,
  }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    expect(
      (await request.post("/api/v1/notebooks", { headers, data: { title: "排版测试课程" } })).ok(),
    ).toBe(true)

    await page.setViewportSize({ width: 1440, height: 920 })
    await page.goto("/")

    // Open Appearance & Reading settings
    await page.locator(".sn-settings-trigger").click()
    await page.locator(".sn-settings-nav-btn").filter({ hasText: "外观与阅读" }).click()

    const sizeRange = page.getByLabel("内容字号", { exact: true })
    const sizeInput = page.getByLabel("内容字号数值", { exact: true })
    const spacingRange = page.getByLabel("正文行距", { exact: true })
    const spacingInput = page.getByLabel("正文行距数值", { exact: true })

    await expect(sizeRange).toHaveAttribute("min", "10")
    await expect(sizeRange).toHaveAttribute("max", "36")
    await expect(sizeInput).toHaveValue("17.5")
    await expect(spacingRange).toHaveAttribute("min", "1.1")
    await expect(spacingRange).toHaveAttribute("max", "3")
    await expect(spacingInput).toHaveValue("1.80")

    await maybeShot(page, "01-settings-light-default.png")

    // Clicking numeric input selects all -> ArrowRight / ArrowLeft step continuously
    await sizeInput.click()
    await sizeInput.press("ArrowRight")
    await expect(sizeInput).toHaveValue("18.0")
    await sizeInput.press("ArrowRight")
    await expect(sizeInput).toHaveValue("18.5")
    await sizeInput.press("Shift+ArrowRight")
    await expect(sizeInput).toHaveValue("20.5")
    await sizeInput.press("ArrowLeft")
    await expect(sizeInput).toHaveValue("20.0")

    // Custom keyboard numeric input with out-of-range clamping & invalid recovery
    await sizeInput.fill("99")
    await sizeInput.press("Enter")
    await expect(sizeInput).toHaveValue("36.0")
    await expect(page.locator(".sn-workspace")).toHaveCSS("--sn-study-size", "36px")

    await sizeInput.fill("4")
    await sizeInput.press("Enter")
    await expect(sizeInput).toHaveValue("10.0")
    await expect(page.locator(".sn-workspace")).toHaveCSS("--sn-study-size", "10px")

    await sizeInput.fill("abc")
    await sizeInput.press("Enter")
    await expect(sizeInput).toHaveValue("10.0")

    // Escape cancels uncommitted draft (including live preview)
    await sizeInput.fill("24")
    await expect(page.locator(".sn-workspace")).toHaveCSS("--sn-study-size", "24px")
    await sizeInput.press("Escape")
    await expect(sizeInput).toHaveValue("10.0")
    await expect(page.locator(".sn-workspace")).toHaveCSS("--sn-study-size", "10px")

    // Collapsed caret inside text lets ArrowLeft move cursor without altering value
    await sizeInput.fill("248")
    await sizeInput.evaluate((el) => (el as HTMLInputElement).setSelectionRange(2, 2))
    await sizeInput.press("ArrowLeft")
    await expect(sizeInput).toHaveValue("248")
    await sizeInput.press("Delete")
    await sizeInput.press("Enter")
    await expect(sizeInput).toHaveValue("28.0")

    // Line-height range slider & numeric input keyboard micro-adjust + bounds
    await spacingRange.focus()
    await spacingRange.press("ArrowLeft")
    await spacingRange.press("ArrowLeft")
    await expect(spacingInput).toHaveValue("1.70")

    await spacingInput.click()
    await spacingInput.press("Shift+ArrowRight")
    await expect(spacingInput).toHaveValue("1.80")
    await spacingInput.fill("2.2")
    await spacingInput.press("Enter")
    await expect(spacingInput).toHaveValue("2.20")
    await expect(page.locator(".sn-workspace")).toHaveCSS("--sn-study-leading", "2.2")

    // Dark theme visual check at large font & airy line-height
    await page.getByRole("button", { name: /深色/ }).click()
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", "dark")
    await maybeShot(page, "02-settings-dark-28px.png")

    // Mobile 390px responsive settings layout check (zero horizontal overflow)
    await page.getByRole("button", { name: /浅色/ }).click()
    await page.setViewportSize({ width: 390, height: 844 })
    await page.locator(".sn-study-slider").first().scrollIntoViewIfNeeded()
    const mobileOverflow = await page.locator(".sn-settings-body").evaluate((el) => el.scrollWidth - el.clientWidth)
    expect(mobileOverflow).toBeLessThan(3)
    await maybeShot(page, "06-mobile-settings-390px.png")
  })

  test("maintains strict monotonic heading hierarchy across StudyBook, SourceReader, Notes, ExamPaper, and Chat without inflating UI chrome", async ({
    page,
    request,
    baseURL,
  }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const nb = await (
      await request.post("/api/v1/notebooks", { headers, data: { title: "宏观经济学精讲" } })
    ).json()
    const nbId: string = nb.id

    // Upload a real Markdown source and a real TXT source
    const sampleMarkdown = [
      "# 第一章 宏观经济均衡总览",
      "这是来源 Markdown 的正文段落，用于验证内容字号与行距联动是否自然流畅。",
      "## 1.1 总需求与总供给",
      "### 1.1.1 均衡价格决定",
      "#### 关键假设条件",
      "##### 补充说明一",
      "###### 附注标签层级",
      "正文末尾段落：无论字号调小至 12px 还是放大至 32px，各级标题始终严格递增且不倒挂。",
    ].join("\n\n")

    const mdUpload = await request.post(`/api/v1/notebooks/${nbId}/sources`, {
      headers,
      multipart: {
        file: {
          name: "宏观讲义.md",
          mimeType: "text/markdown",
          buffer: Buffer.from(sampleMarkdown, "utf-8"),
        },
      },
    })
    expect(mdUpload.ok()).toBe(true)

    const txtUpload = await request.post(`/api/v1/notebooks/${nbId}/sources`, {
      headers,
      multipart: {
        file: {
          name: "原始讲义摘录.txt",
          mimeType: "text/plain",
          buffer: Buffer.from("第一行：国民收入恒等式 Y = C + I + G + NX\n第二行：检验 TXT 来源行阅读区随内容字号联动。", "utf-8"),
        },
      },
    })
    expect(txtUpload.ok()).toBe(true)

    // Create a real Note with H1-H6
    const noteRes = await request.post(`/api/v1/notebooks/${nbId}/notes`, {
      headers,
      data: { title: "课堂复习笔记", markdown: sampleMarkdown },
    })
    expect(noteRes.status()).toBe(201)

    // Mock StudyBook API so StudyBookView renders a full editorial chapter with H1, H2, H3-H6, callout & body
    const mockBookSummary = {
      id: "book-typo-1",
      notebook_id: nbId,
      title: "宏观经济学交互教材",
      subtitle: "总需求与均衡分析",
      depth_preset: "standard",
      status: "active",
      total_chapters: 1,
      ready_chapters: 1,
      skipped_chapters: 0,
      failed_chapters: 0,
      revision: 1,
      meta: { editorial_version: 2 },
      created_at: "2026-12-25T00:00:00Z",
      updated_at: "2026-12-25T00:00:00Z",
    }
    const mockBookDetail = {
      ...mockBookSummary,
      config: { depth_preset: "standard", writing_style: "beginner_vivid" },
      meta: { editorial_version: 2, chapter_styles: { "ch-1": "beginner_vivid" } },
      source_ids: [],
      conversation_ids: [],
      chapters: [
        {
          id: "ch-1",
          book_id: "book-typo-1",
          chapter_index: 1,
          title: "国民收入核算与短期均衡",
          goal: "从直觉与公式双重视角理解总支出、乘数效应与市场出清条件。",
          status: "ready",
          priority_flag: "focus",
          estimated_minutes: 10,
          key_concepts: ["GDP", "乘数效应"],
          error_message: "",
          compiled_model: "Typography Check",
          revision: 1,
          created_at: "2026-12-25T00:00:00Z",
          updated_at: "2026-12-25T00:00:00Z",
          blocks: [
            {
              id: "blk-sec-1",
              chapter_id: "ch-1",
              book_id: "book-typo-1",
              block_index: 1,
              block_type: "concept",
              title: "1.3 (续) 乘数效应与总支出曲线",
              content: {
                markdown: [
                  "### 1.3.1 边际消费倾向的作用机制",
                  "当自发投资增加一单位时，收入通过消费链条逐轮放大，最终形成乘数效应。",
                  "#### 核心推导步骤",
                  "##### 边际约束说明",
                  "###### 补充注释级别",
                  "在大字号（如 28px / 32px）下，章节标题、节标题与正文内各级小标题依然层次分明，绝不倒挂。",
                ].join("\n\n"),
                key_takeaway: "乘数大小取决于边际消费倾向，且任何字号下提示框标题都不应弱于正文。",
                visual_kind: "none",
                visual_code: "",
              },
              source_refs: ["宏观讲义.md"],
              revision: 1,
              created_at: "2026-12-25T00:00:00Z",
              updated_at: "2026-12-25T00:00:00Z",
            },
          ],
        },
      ],
      reader_state: {
        last_chapter_id: "ch-1",
        completed_chapters: [],
        quiz_answers: {},
        block_notes: {},
        saved_mistakes: [],
        saved_flashcards: [],
        updated_at: "2026-12-25T00:00:00Z",
      },
    }

    const feedItems = [
      {
        id: mockBookSummary.id,
        kind: "study_book",
        title: mockBookSummary.title,
        subtitle: mockBookSummary.subtitle,
        badge: "1/1 章",
        model: "Typography Check",
        revision: 1,
        created_at: mockBookSummary.created_at,
        updated_at: mockBookSummary.updated_at,
      },
    ]

    await page.route(`**/api/v1/notebooks/${nbId}/forge/feed**`, async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({ json: feedItems })
      } else {
        await route.continue()
      }
    })
    await page.route(`**/api/v1/notebooks/${nbId}/forge/library**`, async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({ json: { items: feedItems, total: feedItems.length, groups: [], folders: [] } })
      } else {
        await route.continue()
      }
    })
    await page.route(`**/api/v1/notebooks/${nbId}/forge/books`, async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({ json: [mockBookSummary] })
      } else {
        await route.continue()
      }
    })
    await page.route(`**/api/v1/notebooks/${nbId}/forge/books/book-typo-1`, async (route) => {
      await route.fulfill({ json: mockBookDetail })
    })
    await page.route(`**/api/v1/notebooks/${nbId}/forge/books/book-typo-1/reader-state`, async (route) => {
      await route.fulfill({ json: mockBookDetail.reader_state })
    })

    await page.addInitScript(() => {
      localStorage.setItem(
        "examnotebook.book.reader.prefs.v1",
        JSON.stringify({ readingLayout: "scroll", turnEffect: "none", turnSpeed: "normal" }),
      )
    })

    await page.setViewportSize({ width: 1440, height: 920 })
    await page.goto("/")

    // Select the notebook
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: nb.title, exact: true }).click()

    // Open StudyBook from Studio feed
    await page.locator(".sn-forge-zone-feed").getByRole("button", { name: /宏观经济学交互教材/ }).first().click()

    await expect(page.locator(".sn-book-paper-h1")).toBeVisible({ timeout: 10000 })
    await expect(page.locator(".sn-book-paper-h2")).toBeVisible()

    // Record baseline UI chrome font size (topbar settings button)
    const baselineChromeSize = await page
      .locator(".sn-topbar button")
      .first()
      .evaluate((el) => parseFloat(getComputedStyle(el).fontSize))

    // Verify StudyBook computed heading hierarchy across 12px, 16px, 28px, 32px
    for (const size of [12, 16, 28, 32]) {
      await setReadingTypography(page, size, 1.8)
      const measured = await page.evaluate(() => {
        const px = (sel: string) => {
          const el = document.querySelector(sel)
          if (!el) throw new Error(`Missing selector: ${sel}`)
          return parseFloat(getComputedStyle(el).fontSize)
        }
        const paper = document.querySelector(".sn-book-paper") as HTMLElement
        return {
          chrome: px(".sn-topbar button"),
          h1: px(".sn-book-paper-h1"),
          h2: px(".sn-book-paper-h2"),
          h3: px(".sn-book-paper-prose h3"),
          h4: px(".sn-book-paper-prose h4"),
          h5: px(".sn-book-paper-prose h5"),
          h6: px(".sn-book-paper-prose h6"),
          body: px(".sn-book-paper-prose p"),
          calloutTag: px(".sn-book-callout-tag"),
          overflowX: paper.scrollWidth - paper.clientWidth,
        }
      })

      expect(measured.chrome, `UI chrome must stay fixed at ${size}px`).toBeCloseTo(baselineChromeSize, 1)
      assertMonotonicHierarchy(`StudyBook @${size}px`, measured, size)
      expect(measured.calloutTag, `StudyBook callout tag >= body @${size}px`).toBeGreaterThanOrEqual(
        measured.body - 0.05,
      )
      expect(measured.overflowX, `StudyBook horizontal overflow @${size}px`).toBeLessThan(3)

      if (size === 12) await maybeShot(page, "03-studybook-12px.png")
      if (size === 28) await maybeShot(page, "04-studybook-28px.png")
    }

    // Open real Markdown source in SourceReader and verify dynamic sync + heading hierarchy
    await page.getByText("宏观讲义.md").first().click()
    await expect(page.locator(".sn-reader-markdown h1")).toBeVisible({ timeout: 10000 })

    for (const size of [12, 16, 28, 32]) {
      await setReadingTypography(page, size, 1.8)
      const measured = await page.evaluate(() => {
        const px = (sel: string) => {
          const el = document.querySelector(sel)
          if (!el) throw new Error(`Missing selector: ${sel}`)
          return parseFloat(getComputedStyle(el).fontSize)
        }
        return {
          chrome: px(".sn-topbar button"),
          h1: px(".sn-reader-markdown h1"),
          h2: px(".sn-reader-markdown h2"),
          h3: px(".sn-reader-markdown h3"),
          h4: px(".sn-reader-markdown h4"),
          h5: px(".sn-reader-markdown h5"),
          h6: px(".sn-reader-markdown h6"),
          body: px(".sn-reader-markdown p"),
        }
      })
      expect(measured.chrome).toBeCloseTo(baselineChromeSize, 1)
      assertMonotonicHierarchy(`SourceReader Markdown @${size}px`, measured, size)
      if (size === 28) await maybeShot(page, "05-source-markdown-28px.png")
    }

    // Open real TXT source and verify both plain-text & line views follow --sn-study-font
    await page.getByText("原始讲义摘录.txt").first().click()
    const txtView = page.locator(".sn-reader-plain-text, .sn-reader-lines").first()
    await expect(txtView).toBeVisible({ timeout: 10000 })
    for (const size of [12, 28]) {
      await setReadingTypography(page, size, 1.8)
      const txtSize = await txtView.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))
      expect(txtSize).toBeCloseTo(size, 1)
    }

    // Verify ExamPaper (default & Gaokao .is-standard) & Conversation V4 heading rules via live DOM CSS computation
    for (const size of [12, 16, 28, 32]) {
      await setReadingTypography(page, size, 1.8)
      const surfaceMetrics = await page.evaluate(() => {
        const ws = document.querySelector(".sn-workspace")!
        const probe = document.createElement("div")
        probe.style.cssText = "position:fixed;left:-9999px;top:0;width:720px;visibility:hidden;pointer-events:none"
        probe.innerHTML = `
          <div class="sn-forge-exam-sheet" id="probe-exam">
            <div class="sn-rich-markdown">
              <h1>试卷主标题</h1><h2>一、选择题</h2><h3>第 1 题</h3><h4>子题</h4><h5>说明</h5><h6>附注</h6><p>试卷正文</p>
            </div>
          </div>
          <div class="sn-forge-exam-sheet is-standard" id="probe-exam-std">
            <div class="sn-rich-markdown">
              <h1>高考标准卷</h1><h2>一、选择题</h2><h3>第 1 题</h3><h4>子题</h4><h5>说明</h5><h6>附注</h6><p>标准卷正文</p>
            </div>
          </div>
          <div class="sn-journal-answer-v4 sn-v4-message" id="probe-chat">
            <div class="sn-rich-markdown sn-journal-message-markdown">
              <h1>回答主标题</h1><h2>核心结论</h2><h3>要点展开</h3><h4>四级标题</h4><h5>五级标题</h5><h6>六级标题</h6><p>对话正文</p>
            </div>
          </div>
          <div class="sn-split-readonly-article" id="probe-note">
            <h2 class="sn-split-readonly-title">只读笔记标题</h2>
            <div class="sn-journal-note-markdown sn-rich-markdown">
              <h1>一级</h1><h2>二级</h2><h3>三级</h3><h4>四级</h4><h5>五级</h5><h6>六级</h6><p>笔记正文</p>
            </div>
          </div>
        `
        ws.appendChild(probe)
        const measure = (rootSel: string) => {
          const px = (tag: string) => parseFloat(getComputedStyle(probe.querySelector(`${rootSel} ${tag}`)!).fontSize)
          return {
            h1: px("h1"),
            h2: px("h2"),
            h3: px("h3"),
            h4: px("h4"),
            h5: px("h5"),
            h6: px("h6"),
            body: px("p"),
          }
        }
        const result = {
          exam: measure("#probe-exam"),
          examStd: measure("#probe-exam-std"),
          chat: measure("#probe-chat"),
          note: measure("#probe-note .sn-journal-note-markdown"),
          noteTitle: parseFloat(getComputedStyle(probe.querySelector("#probe-note .sn-split-readonly-title")!).fontSize),
        }
        probe.remove()
        return result
      })

      assertMonotonicHierarchy(`ExamPaper @${size}px`, surfaceMetrics.exam, size)
      assertMonotonicHierarchy(`ExamPaper Standard @${size}px`, surfaceMetrics.examStd, size)
      assertMonotonicHierarchy(`Conversation V4 @${size}px`, surfaceMetrics.chat, size)
      assertMonotonicHierarchy(`SplitReadOnlyNote @${size}px`, surfaceMetrics.note, size)
      expect(surfaceMetrics.noteTitle).toBeGreaterThan(surfaceMetrics.note.h2)
    }
  })
})
