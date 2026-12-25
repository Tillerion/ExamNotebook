import { expect, test, type Page } from "@playwright/test"
import { mkdirSync } from "node:fs"
import { join } from "node:path"

const SHOTS_DIR = process.env.EXAMNOTEBOOK_SELECTION_SHOTS_DIR || ""

async function maybeShot(page: Page, filename: string) {
  if (!SHOTS_DIR) return
  mkdirSync(SHOTS_DIR, { recursive: true })
  await page.screenshot({ path: join(SHOTS_DIR, filename), animations: "disabled" })
}

function mockStudyBook(notebookId: string) {
  const summary = {
    id: "book-sel-1",
    notebook_id: notebookId,
    title: "微观经济学精讲教材",
    subtitle: "消费者选择与市场均衡",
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
  const detail = {
    ...summary,
    config: { depth_preset: "standard", writing_style: "beginner_vivid" },
    meta: { editorial_version: 2, chapter_styles: { "ch-sel-1": "beginner_vivid" } },
    source_ids: [],
    conversation_ids: [],
    chapters: [
      {
        id: "ch-sel-1",
        book_id: "book-sel-1",
        chapter_index: 1,
        title: "无差异曲线与边际替代率",
        goal: "掌握柯布-道格拉斯效用函数与最优消费束条件",
        status: "ready",
        priority_flag: "focus",
        estimated_minutes: 10,
        key_concepts: ["边际替代率", "预算约束", "效用最大化"],
        error_message: "",
        compiled_model: "Offline Fixture",
        revision: 1,
        created_at: "2026-12-25T00:00:00Z",
        updated_at: "2026-12-25T00:00:00Z",
        blocks: [
          {
            id: "blk-sel-1",
            chapter_id: "ch-sel-1",
            book_id: "book-sel-1",
            block_index: 1,
            block_type: "concept",
            title: "1.1 柯布-道格拉斯效用函数与最优切点",
            content: {
              markdown:
                "在预算线约束 $P_X X + P_Y Y = I$ 下，消费者选择使效用函数 $U(X,Y) = X^\\alpha Y^{1-\\alpha}$ 最大化的商品组合。\n\n当无差异曲线与预算线相切时，边际替代率等于相对价格比，即每花最后一元钱带来的边际效用完全相等。",
              key_takeaway: "切点条件：MRS 等于两商品价格之比。",
              visual_kind: "none",
              visual_code: "",
            },
            source_refs: ["讲义第一章.md"],
            revision: 1,
            created_at: "2026-12-25T00:00:00Z",
            updated_at: "2026-12-25T00:00:00Z",
          },
        ],
      },
    ],
    reader_state: {
      last_chapter_id: "ch-sel-1",
      completed_chapters: [],
      quiz_answers: {},
      block_notes: {},
      saved_mistakes: [],
      saved_flashcards: [],
      updated_at: "2026-12-25T00:00:00Z",
    },
  }
  return { summary, detail }
}

function mockCuratedReport(notebookId: string) {
  return {
    id: "rep-sel-1",
    notebook_id: notebookId,
    kind: "report",
    title: "微观经济学高频考点精讲报告",
    difficulty: "L3",
    generation_mode: "grounded_offline",
    config: { preset: "core_keypoints" },
    content_markdown:
      "## 一、消费者均衡核心定理\n\n当消费者的效用函数满足严格拟凹且预算约束为 $P_X X + P_Y Y = I$ 时，最优消费束满足拉格朗日一阶条件。\n\n$$\\frac{MU_X}{P_X} = \\frac{MU_Y}{P_Y}$$\n\n该条件表明：在均衡点处，单位货币支出在两种商品上获得的边际效用完全一致，任何微小的重新配置都无法提高总效用。",
    meta: { model: "Offline Fixture" },
    source_ids: [],
    conversation_ids: [],
    parent_asset_id: null,
    revision: 1,
    created_at: "2026-12-25T00:00:00Z",
    updated_at: "2026-12-25T00:00:00Z",
  }
}

async function seedNotebookAndRoutes(page: Page, request: Parameters<typeof test>[1] extends never ? never : any, baseURL: string, title: string) {
  const headers = { Origin: baseURL, "X-ExamNotebook-Action": "workspace" }
  const nb = await (
    await request.post("/api/v1/notebooks", { headers, data: { title } })
  ).json()
  const notebookId: string = nb.id

  const conv = await (
    await request.post(`/api/v1/notebooks/${notebookId}/conversations`, {
      headers,
      data: { title: "划词追问演示会话" },
    })
  ).json()
  const conversationId: string = conv.id

  const { summary, detail } = mockStudyBook(notebookId)
  const report = mockCuratedReport(notebookId)

  const feedItems = [
    {
      id: summary.id,
      kind: "study_book",
      title: summary.title,
      subtitle: summary.subtitle,
      badge: "1/1 章",
      model: "Offline Fixture",
      revision: 1,
      created_at: summary.created_at,
      updated_at: summary.updated_at,
    },
    {
      id: report.id,
      kind: "report",
      title: report.title,
      subtitle: "核心考点精讲报告",
      badge: "L3",
      model: "Offline Fixture",
      revision: 1,
      created_at: report.created_at,
      updated_at: report.updated_at,
    },
  ]
  await page.route(`**/api/v1/notebooks/${notebookId}/forge/feed**`, async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: feedItems })
      return
    }
    await route.continue()
  })
  await page.route(`**/api/v1/notebooks/${notebookId}/forge/library**`, async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        json: {
          items: feedItems,
          total: feedItems.length,
          groups: [],
          folders: [],
        },
      })
      return
    }
    await route.continue()
  })
  await page.route(`**/api/v1/notebooks/${notebookId}/forge/books`, async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: [summary] })
      return
    }
    await route.continue()
  })
  await page.route(`**/api/v1/notebooks/${notebookId}/forge/books/${summary.id}/reader-state`, async (route) => {
    await route.fulfill({ json: detail.reader_state })
  })
  await page.route(`**/api/v1/notebooks/${notebookId}/forge/books/${summary.id}`, async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: detail })
      return
    }
    await route.continue()
  })
  await page.route(`**/api/v1/notebooks/${notebookId}/forge/reports`, async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({ json: [report] })
      return
    }
    await route.continue()
  })
  await page.route(
    `**/api/v1/notebooks/${notebookId}/conversations/*/messages**`,
    async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({
          json: [
            {
              id: "msg-user-1",
              conversation_id: conversationId,
              position: 1,
              role: "user",
              content_json: { text: "请简要推导消费者最优选择的拉格朗日一阶条件。" },
              created_at: "2026-12-25T00:01:00Z",
              status: "completed",
            },
            {
              id: "msg-assistant-1",
              conversation_id: conversationId,
              position: 2,
              role: "assistant",
              content_json: {
                schema_version: 4,
                mode: "free",
                provider: "offline",
                model: "Offline Fixture",
                raw_text:
                  "构造拉格朗日函数 $\\mathcal{L} = U(X,Y) + \\lambda(I - P_X X - P_Y Y)$，分别对 $X$ 与 $Y$ 求偏导并令其为零，可得边际替代率等于价格比 $\\frac{MU_X}{MU_Y} = \\frac{P_X}{P_Y}$。",
                citations: [],
              },
              created_at: "2026-12-25T00:01:05Z",
              status: "completed",
            },
          ],
        })
        return
      }
      await route.continue()
    },
  )

  return { notebookId, conversationId, title }
}

test.describe("Plan B unified selection menu (desktop + mobile)", () => {
  test("desktop StudyBook capsule and Report ReaderSelectionToolbar (copy, formula fidelity, Ctrl+C preserved)", async ({
    page,
    request,
    baseURL,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 })
    const { title } = await seedNotebookAndRoutes(page, request, baseURL!, "划词桌面验收课")
    await page.addInitScript(() => {
      ;(window as unknown as { __copiedTexts: string[] }).__copiedTexts = []
      Object.defineProperty(navigator, "clipboard", {
        value: {
          writeText: async (text: string) => {
            ;(window as unknown as { __copiedTexts: string[] }).__copiedTexts.push(text)
          },
        },
        configurable: true,
      })
    })

    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title, exact: true }).click()

    // 1. Open StudyBook from Studio feed
    await page.locator(".sn-forge-zone-feed").getByRole("button", { name: /微观经济学精讲教材/ }).first().click()
    const prose = page.locator(".sn-book-paper-stage p").filter({ hasText: "消费者选择使效用函数" }).first()
    await expect(prose).toBeVisible({ timeout: 10000 })

    // Select prose containing KaTeX formula
    await prose.evaluate((el) => {
      const range = document.createRange()
      range.selectNodeContents(el)
      const sel = window.getSelection()!
      sel.removeAllRanges()
      sel.addRange(range)
      document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }))
    })

    const bookBar = page.getByTestId("book-selection-toolbar")
    await expect(bookBar).toBeVisible()
    await expect(bookBar).toHaveAttribute("data-mode", "floating")
    await expect(bookBar.getByTestId("book-sel-copy-btn")).toBeVisible()
    await expect(bookBar.getByTestId("book-sel-ask-btn")).toBeVisible()
    await expect(bookBar.getByTestId("book-sel-note-btn")).toBeVisible()
    await expect(bookBar.getByTestId("book-sel-bookmark-btn")).toBeVisible()

    // Ensure floating bar stays within viewport bounds
    const bookBox = (await bookBar.boundingBox())!
    expect(bookBox.x).toBeGreaterThanOrEqual(8)
    expect(bookBox.x + bookBox.width).toBeLessThanOrEqual(1272)

    await maybeShot(page, "01-desktop-studybook-capsule.png")

    // Click Copy and confirm formula-faithful LaTeX was copied & feedback shown
    await bookBar.getByTestId("book-sel-copy-btn").click()
    await expect(bookBar.getByTestId("book-sel-copy-btn")).toContainText("已复制")
    const copied = await page.evaluate(() => (window as unknown as { __copiedTexts: string[] }).__copiedTexts)
    expect(copied[copied.length - 1]).toContain("$P_X X + P_Y Y = I$")
    expect(copied[copied.length - 1]).toContain("$U(X,Y) = X^\\alpha Y^{1-\\alpha}$")

    // Pressing Control / Ctrl+C must NOT close the toolbar; Escape MUST close it
    await page.keyboard.press("Control")
    await page.keyboard.press("Control+c")
    await expect(bookBar).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(bookBar).toHaveCount(0)

    // 2. Open Curated Report and verify ReaderSelectionToolbar has 收藏 + 制闪卡 + 复制 + Ctrl doesn't close
    await page.locator(".sn-forge-zone-feed").getByRole("button", { name: /微观经济学高频考点精讲报告/ }).first().click()
    const reportPara = page.locator("[data-testid='report-content-sheet'] p").filter({ hasText: "严格拟凹" }).first()
    await expect(reportPara).toBeVisible({ timeout: 10000 })

    await reportPara.evaluate((el) => {
      const range = document.createRange()
      range.selectNodeContents(el)
      const sel = window.getSelection()!
      sel.removeAllRanges()
      sel.addRange(range)
      document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }))
    })

    const readerBar = page.getByTestId("reader-selection-toolbar")
    await expect(readerBar).toBeVisible()
    await expect(readerBar).toHaveAttribute("data-mode", "floating")
    await expect(readerBar.getByTestId("reader-sel-copy-btn")).toBeVisible()
    await expect(readerBar.getByTestId("reader-sel-ask-btn")).toBeVisible()
    await expect(readerBar.getByTestId("reader-sel-note-btn")).toBeVisible()
    await expect(readerBar.getByTestId("reader-sel-bookmark-btn")).toBeVisible()
    await expect(readerBar.getByTestId("reader-sel-formula-btn")).toBeVisible()
    await expect(readerBar.getByTestId("reader-sel-flashcard-btn")).toBeVisible()

    // Pressing Control must NOT close ReaderSelectionToolbar
    await page.keyboard.press("Control")
    await expect(readerBar).toBeVisible()

    await maybeShot(page, "04-desktop-report-capsule.png")
  })

  test("mobile 390x844 StudyBook bottom selection dock and Conversation selection follow-up bar", async ({
    browser,
    request,
    baseURL,
  }) => {
    const context = await browser.newContext({
      hasTouch: true,
      viewport: { width: 390, height: 844 },
      baseURL,
    })
    const page = await context.newPage()
    try {
      const { title } = await seedNotebookAndRoutes(page, request, baseURL!, "划词移动验收课")
      await page.addInitScript(() => {
        ;(window as unknown as { __copiedTexts: string[] }).__copiedTexts = []
        Object.defineProperty(navigator, "clipboard", {
          value: {
            writeText: async (text: string) => {
              ;(window as unknown as { __copiedTexts: string[] }).__copiedTexts.push(text)
            },
          },
          configurable: true,
        })
      })

      await page.goto("/")
      await page.getByRole("button", { name: "切换课程", exact: true }).tap()
      await page.getByRole("button", { name: title, exact: true }).tap()

      // 1. Mobile StudyBook via selectionchange (no mouseup!)
      await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).tap()
      await page.locator(".sn-forge-zone-feed").getByRole("button", { name: /微观经济学精讲教材/ }).first().tap()
      const prose = page.locator(".sn-book-paper-stage p").filter({ hasText: "消费者选择使效用函数" }).first()
      await expect(prose).toBeVisible({ timeout: 10000 })

      await prose.evaluate((el) => {
        const range = document.createRange()
        range.selectNodeContents(el)
        const sel = window.getSelection()!
        sel.removeAllRanges()
        sel.addRange(range)
        document.dispatchEvent(new Event("selectionchange"))
      })

      const dock = page.getByTestId("book-selection-toolbar")
      await expect(dock).toBeVisible({ timeout: 5000 })
      await expect(dock).toHaveAttribute("data-mode", "dock")

      const dockBox = (await dock.boundingBox())!
      // Anchored near bottom, well below top chrome, inside 390x844 viewport
      expect(dockBox.y).toBeGreaterThan(600)
      expect(dockBox.y + dockBox.height).toBeLessThanOrEqual(844)
      expect(dockBox.x).toBeGreaterThanOrEqual(8)
      expect(dockBox.x + dockBox.width).toBeLessThanOrEqual(382)

      // Touch buttons >= 44px height
      const copyBtnBox = (await dock.getByTestId("book-sel-copy-btn").boundingBox())!
      expect(copyBtnBox.height).toBeGreaterThanOrEqual(44)
      await expect(dock.getByTestId("selection-dock-close-btn")).toBeVisible()

      await maybeShot(page, "02-mobile-studybook-dock.png")

      // Close dock via × button
      await dock.getByTestId("selection-dock-close-btn").tap()
      await expect(dock).toHaveCount(0)

      // 2. Mobile Conversation selection follow-up bar via selectionchange
      await page
        .getByRole("button", { name: "返回列表", exact: true })
        .or(page.getByRole("button", { name: "返回学习", exact: true }))
        .first()
        .tap()
      await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "对话" }).tap()
      const threadItem = page.getByRole("button", { name: /划词追问演示会话/ }).first()
      if (await threadItem.isVisible({ timeout: 1500 }).catch(() => false)) {
        await threadItem.tap()
      }
      const assistantPara = page
        .locator('[data-role="assistant"] p')
        .filter({ hasText: "拉格朗日函数" })
        .first()
      await expect(assistantPara).toBeVisible({ timeout: 10000 })

      await assistantPara.evaluate((el) => {
        const range = document.createRange()
        range.selectNodeContents(el)
        const sel = window.getSelection()!
        sel.removeAllRanges()
        sel.addRange(range)
        document.dispatchEvent(new Event("selectionchange"))
      })

      const followupBar = page.getByTestId("conversation-selection-followup-bar")
      await expect(followupBar).toBeVisible({ timeout: 5000 })
      await expect(followupBar.getByTestId("conversation-selection-copy-btn")).toBeVisible()
      await expect(followupBar.getByTestId("conversation-selection-ask-btn")).toBeVisible()

      const fBox = (await followupBar.boundingBox())!
      expect(fBox.x).toBeGreaterThanOrEqual(0)
      expect(fBox.x + fBox.width).toBeLessThanOrEqual(390)

      await maybeShot(page, "03-mobile-conversation-followup.png")

      await followupBar.getByTestId("conversation-selection-copy-btn").tap()
      await expect(followupBar.getByTestId("conversation-selection-copy-btn")).toContainText("已复制")
      const copied = await page.evaluate(() => (window as unknown as { __copiedTexts: string[] }).__copiedTexts)
      expect(copied[copied.length - 1]).toContain("$\\mathcal{L} = U(X,Y) + \\lambda(I - P_X X - P_Y Y)$")
    } finally {
      await context.close()
    }
  })
})
