import { expect, test, type Locator, type Page } from "@playwright/test"
import { randomUUID } from "node:crypto"
import { mkdirSync } from "node:fs"
import { join } from "node:path"
import { seedRows } from "./seed-rows"

function getShotDir(): string | null {
  const dir = process.env.EXAMNOTEBOOK_EVIDENCE_DIR
  if (!dir) return null
  mkdirSync(dir, { recursive: true })
  return dir
}

async function saveShot(page: Page, info: { outputPath: (name: string) => string }, name: string) {
  const dir = getShotDir()
  const target = dir ? join(dir, name) : info.outputPath(name)
  await page.screenshot({ path: target, animations: "disabled" })
}

async function selectCourse(page: Page, title: string) {
  const trigger = page.locator(".sn-switcher-trigger").first()
  await expect(trigger).toBeVisible()
  if ((await trigger.textContent())?.includes(title)) return
  await trigger.click()
  const item = page.locator(".sn-switcher-item").filter({ hasText: title }).first()
  await expect(item).toBeVisible()
  await item.click()
  await expect(trigger).toContainText(title)
}

async function assertBannerClearOfTopbarAndClickable(
  page: Page,
  banner: Locator,
  label: string,
  options?: { expectTouchTarget?: boolean },
) {
  await expect(banner, `${label}: banner visible`).toBeVisible()
  const topbar = page.locator(".sn-workspace > .sn-topbar")
  const topbarBox = await topbar.boundingBox()
  const bannerBox = await banner.boundingBox()
  expect(topbarBox, `${label}: topbar box`).not.toBeNull()
  expect(bannerBox, `${label}: banner box`).not.toBeNull()
  expect(
    bannerBox!.y,
    `${label}: banner top (${bannerBox!.y}) >= topbar bottom (${topbarBox!.y + topbarBox!.height}) + 4`,
  ).toBeGreaterThanOrEqual(topbarBox!.y + topbarBox!.height + 4)

  const closeBtn = banner.getByTestId("forge-notice-dismiss")
  await expect(closeBtn, `${label}: close button visible`).toBeVisible()
  const closeBox = await closeBtn.boundingBox()
  expect(closeBox, `${label}: close button box`).not.toBeNull()
  if (options?.expectTouchTarget) {
    expect(closeBox!.width, `${label}: close button width >= 44`).toBeGreaterThanOrEqual(44)
    expect(closeBox!.height, `${label}: close button height >= 44`).toBeGreaterThanOrEqual(44)
  }

  const hit = await closeBtn.evaluate((el) => {
    const r = el.getBoundingClientRect()
    const cx = r.left + r.width / 2
    const cy = r.top + r.height / 2
    const topEl = document.elementFromPoint(cx, cy)
    return {
      hitSelf: Boolean(topEl && (topEl === el || el.contains(topEl))),
      topTag: topEl?.tagName ?? null,
      topClass: topEl instanceof HTMLElement ? topEl.className : null,
      cx,
      cy,
    }
  })
  expect(
    hit.hitSelf,
    `${label}: elementFromPoint(${hit.cx}, ${hit.cy}) must hit close button, got ${hit.topTag}.${hit.topClass}`,
  ).toBe(true)
  return closeBtn
}

test.describe("Topbar notification occlusion & dismissible banner regression", () => {
  test("phone 390x844: StudyBook, ExamPaper (incl. immersive), CourseOverview & CourseMemories banners stay clear of ReaderBar and dismiss cleanly", async ({
    browser,
    request,
    baseURL,
  }, info) => {
    test.setTimeout(90000)
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = "顶栏通知回归-Phone"
    const { id: notebookId } = await (
      await request.post("/api/v1/notebooks", { headers, data: { title } })
    ).json()

    // Upload a tiny source so CourseOverview "AI 生成简介" button is enabled
    await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
      headers,
      multipart: {
        file: {
          name: "limits.md",
          mimeType: "text/markdown",
          buffer: Buffer.from("# 极限与连续\n\n函数极限的 ε-δ 定义与闭区间连续函数性质。\n", "utf8"),
        },
      },
    })

    // Seed StudyBook with 1 pending chapter so user can trigger real chapter compile notice
    const bookId = randomUUID()
    const chapterId = randomUUID()
    seedRows(
      info,
      `INSERT INTO forge_books (id,notebook_id,title,subtitle,depth_preset,status,config_json,meta_json,source_ids_json,conversation_ids_json,revision,created_at,updated_at)
       VALUES (?,?,?,?, 'standard', 'completed', '{}', '{}', '[]', '[]', 1, datetime('now'), datetime('now'))`,
      [bookId, notebookId, "微积分精讲教材", "顶部通知避让回归"],
    )
    seedRows(
      info,
      `INSERT INTO forge_book_chapters (id,book_id,notebook_id,chapter_index,title,goal,status,priority_flag,estimated_minutes,key_concepts_json,error_message,compiled_model,revision,created_at,updated_at)
       VALUES (?,?,?,1,'第一章 函数极限','验证提交编排后的顶部通知避让与关闭','pending','normal',15,'["极限"]','','',1,datetime('now'),datetime('now'))`,
      [chapterId, bookId, notebookId],
    )

    // Seed ExamPaper with l3_status='incomplete' so persistent ForgeNoticeBanner renders immediately
    const examId = randomUUID()
    seedRows(
      info,
      `INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,meta_json,created_at,updated_at)
       VALUES (?,?,'exam_paper','高数模拟卷','# 高数模拟卷\n\n1. 求极限 $\\lim_{x \\to 0} \\frac{\\sin x}{x}$。\n','{}','{"verification_summary":{"l3_status":"incomplete"}}',datetime('now'),datetime('now'))`,
      [examId, notebookId],
    )

    const context = await browser.newContext({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 2,
    })
    const page = await context.newPage()
    let releaseExtract: (() => void) | null = null

    try {
      await page.addInitScript(() => {
        localStorage.setItem("examnotebook.workspace.prefs.v1:mobile", JSON.stringify({ themeMode: "system" }))
        localStorage.setItem(
          "examnotebook.studyBook.readerPrefs.v1",
          JSON.stringify({ layout: "scroll", effect: "slide", speed: "standard" }),
        )
      })
      await page.emulateMedia({ colorScheme: "light" })

      // Intercept POST /forge/jobs to return a realistic async job -> StudyBookView sets top info notice banner
      await page.route(`**/api/v1/notebooks/${notebookId}/forge/jobs`, async (route) => {
        if (route.request().method() !== "POST") {
          await route.continue()
          return
        }
        const now = new Date().toISOString()
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            id: "job-book-compile-test",
            notebook_id: notebookId,
            kind: "study_book_compile_chapter",
            state: "generating",
            progress_pct: 15,
            stage_label: "正在编排第 1 章…",
            title: "微积分精讲教材",
            created_at: now,
            updated_at: now,
          }),
        })
      })

      // Intercept CourseOverview generate to return error -> triggers persistent error ForgeNoticeBanner
      await page.route(`**/api/v1/notebooks/${notebookId}/overview/generate`, async (route) => {
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "模拟模型服务暂时不可用，请稍后重试。" }),
        })
      })

      // Intercept CourseMemories extract and hold it open to verify busyMessage minimize
      await page.route(`**/api/v1/notebooks/${notebookId}/learning-profile/extract/preview`, route =>
        route.fulfill({ json: { recipient: "本地模拟模型", revision: "a".repeat(64) } }))
      await page.route(`**/api/v1/notebooks/${notebookId}/learning-profile/extract*`, async (route) => {
        await new Promise<void>((resolve) => {
          releaseExtract = resolve
        })
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ extracted_facts: 0, message: "已完成" }),
        })
      })

      await page.goto("/?preview=fusion")
      await selectCourse(page, title)

      // ===== 1. StudyBookView: submit chapter compile -> notice below ReaderBar, clickable X, light & dark =====
      await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).tap()
      await page.locator('[data-forge-feed-kind="study_book"]:visible').first().tap()
      const compileBtn = page.getByRole("button", { name: /立即编排第 1 章正文|编排本章/ }).first()
      await expect(compileBtn).toBeVisible()
      await compileBtn.tap()

      const bookNotice = page.locator('[data-testid="forge-notice-info"]').first()
      const bookClose = await assertBannerClearOfTopbarAndClickable(page, bookNotice, "StudyBookView-light", {
        expectTouchTarget: true,
      })
      await saveShot(page, info, "forge-notice-phone-390x844-light.png")

      // Switch to dark mode and capture
      await page.emulateMedia({ colorScheme: "dark" })
      await expect(page.locator("html")).toHaveAttribute("data-theme", "dark")
      await saveShot(page, info, "forge-notice-phone-390x844-dark.png")
      await page.emulateMedia({ colorScheme: "light" })

      // Click close button -> banner disappears immediately
      await bookClose.tap()
      await expect(bookNotice).toHaveCount(0)

      // Return to Forge list
      await page.locator(".reader-bar button").first().tap()

      // ===== 2. ExamPaperView: persistent L3 notice + immersive shift + no overlap with .reader-reveal + dismiss =====
      await page.locator('[data-forge-feed-kind="exam_paper"]:visible').first().tap()
      const examNotice = page.locator('[data-testid="forge-notice-info"]').first()
      const examClose = await assertBannerClearOfTopbarAndClickable(page, examNotice, "ExamPaperView", {
        expectTouchTarget: true,
      })

      // Enter manual immersive mode: banner must slide up without 44px dead space and clear .reader-reveal
      await page.getByRole("button", { name: "沉浸阅读" }).tap()
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-immersive", "true")
      const revealBtn = page.getByRole("button", { name: "显示阅读栏" })
      await expect(revealBtn).toBeVisible()
      await page.waitForTimeout(220)

      const immBannerBox = (await examNotice.boundingBox())!
      const revealBox = (await revealBtn.boundingBox())!
      expect(immBannerBox.y, "Immersive banner moves to top without 44px dead gap").toBeLessThanOrEqual(20)
      expect(
        immBannerBox.x + immBannerBox.width,
        "Immersive banner clears .reader-reveal on the right",
      ).toBeLessThanOrEqual(revealBox.x - 2)

      // Exit immersive -> returns cleanly below ReaderBar
      await revealBtn.tap()
      await expect(page.locator(".sn-workspace")).not.toHaveAttribute("data-immersive", "true")
      await page.waitForTimeout(220)
      await assertBannerClearOfTopbarAndClickable(page, examNotice, "ExamPaperView-post-immersive", {
        expectTouchTarget: true,
      })

      // Dismiss exam notice
      await examClose.tap()
      await expect(examNotice).toHaveCount(0)

      // Return to Forge list
      await page.locator(".reader-bar button").first().tap()

      // ===== 3. CourseOverviewView: header below ReaderBar + error banner dismiss =====
      await page.locator(".sn-switcher-trigger").first().tap()
      const overviewMenuBtn = page.locator('[data-studio-item-id="course-overview"]').first()
      await expect(overviewMenuBtn).toBeVisible()
      await overviewMenuBtn.tap()

      const overviewHead = page.locator('[data-testid="course-overview-view"] .sn-studio-view-head')
      await expect(overviewHead).toBeVisible()
      const topbarBoxOv = (await page.locator(".sn-workspace > .sn-topbar").boundingBox())!
      const ovHeadBox = (await overviewHead.boundingBox())!
      expect(ovHeadBox.y, "CourseOverviewView header clears ReaderBar").toBeGreaterThanOrEqual(
        topbarBoxOv.y + topbarBoxOv.height + 4,
      )

      await page.getByTestId("course-overview-ai-generate-btn").tap()
      const ovError = page.locator('[data-testid="course-overview-view"] [data-testid="forge-notice-error"]')
      const ovClose = await assertBannerClearOfTopbarAndClickable(page, ovError, "CourseOverviewView-error", {
        expectTouchTarget: true,
      })
      await ovClose.tap()
      await expect(ovError).toHaveCount(0)

      // ===== 4. CourseMemoriesView: header below ReaderBar + busyMessage collapsible =====
      await page.getByTestId("course-overview-open-learning-path").tap()
      const lpHeader = page.locator('[data-testid="course-memories-view"] .sn-lp-header')
      await expect(lpHeader).toBeVisible()
      const topbarBoxLp = (await page.locator(".sn-workspace > .sn-topbar").boundingBox())!
      const lpHeadBox = (await lpHeader.boundingBox())!
      expect(lpHeadBox.y, "CourseMemoriesView header clears ReaderBar").toBeGreaterThanOrEqual(
        topbarBoxLp.y + topbarBoxLp.height + 4,
      )

      await page.getByTestId("v25-extract-now-btn").tap()
      await expect(page.getByText(/将本课历史发送给 本地模拟模型/)).toBeVisible()
      await page.getByRole("button", { name: "确认发送并整理" }).tap()
      const busyBanner = page.getByTestId("v25-busy-banner")
      await assertBannerClearOfTopbarAndClickable(page, busyBanner, "CourseMemoriesView-busy", {
        expectTouchTarget: true,
      })
      await page.getByTestId("v25-busy-minimize-btn").tap()
      await expect(busyBanner).toHaveCount(0)
      await expect(page.getByTestId("v25-busy-minimized-pill")).toBeVisible()
    } finally {
      releaseExtract?.()
      await context.close()
    }
  })

  test("global .sn-cloud-notice docks below topbar (+8px) on desktop, phone home, and phone reading pane", async ({
    browser,
    request,
    baseURL,
  }, info) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = "云端通知定位回归"
    const { id: notebookId } = await (
      await request.post("/api/v1/notebooks", { headers, data: { title } })
    ).json()
    seedRows(
      info,
      `INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
       VALUES (?,?,'report','云端通知测试报告','# 报告正文\n\n测试云端通知在阅读页的偏移同步。','{}',datetime('now'),datetime('now'))`,
      [randomUUID(), notebookId],
    )

    // 1) Desktop 1280x800
    const deskCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } })
    const deskPage = await deskCtx.newPage()
    try {
      await deskPage.addInitScript(() => {
        sessionStorage.setItem("exam.notice", "连接中断，草稿保留在本标签页。")
      })
      await deskPage.goto("/")
      const notice = deskPage.locator(".sn-cloud-notice")
      await expect(notice).toBeVisible()
      const topbarBox = (await deskPage.locator(".sn-workspace > .sn-topbar").boundingBox())!
      const noticeBox = (await notice.boundingBox())!
      expect(noticeBox.y, "Desktop cloud notice docks below topbar").toBeGreaterThanOrEqual(
        topbarBox.y + topbarBox.height + 6,
      )
      await notice.click()
      await expect(notice).toHaveCount(0)
    } finally {
      await deskCtx.close()
    }

    // 2) Phone 390x844 (first-level page -> reading pane)
    const phoneCtx = await browser.newContext({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 2,
    })
    const phonePage = await phoneCtx.newPage()
    try {
      await phonePage.addInitScript(() => {
        localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ themeMode: "light" }))
        sessionStorage.setItem("exam.notice", "连接中断，草稿保留在本标签页。")
      })
      await phonePage.goto("/?preview=fusion")
      await selectCourse(phonePage, title)

      const notice = phonePage.locator(".sn-cloud-notice")
      await expect(notice).toBeVisible()
      const homeTopbar = (await phonePage.locator(".sn-workspace > .sn-topbar").boundingBox())!
      const homeNotice = (await notice.boundingBox())!
      expect(homeNotice.y, "Phone home cloud notice docks below 59px topbar").toBeGreaterThanOrEqual(
        homeTopbar.y + homeTopbar.height + 6,
      )
      await saveShot(phonePage, info, "cloud-notice-phone-390x844.png")

      // Navigate into reading pane (report) while cloud notice stays visible
      await phonePage.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).tap()
      await phonePage.locator('[data-forge-feed-kind="report"]:visible').first().tap()
      await expect(phonePage.locator(".sn-workspace")).toHaveAttribute("data-reading-pane", /./)
      await phonePage.waitForTimeout(120)

      const readTopbar = (await phonePage.locator(".sn-workspace > .sn-topbar").boundingBox())!
      const readNotice = (await notice.boundingBox())!
      expect(readNotice.y, "Phone reading cloud notice docks below 44px ReaderBar").toBeGreaterThanOrEqual(
        readTopbar.y + readTopbar.height + 6,
      )
      expect(readNotice.y, "Phone reading cloud notice dynamically tracks 44px ReaderBar").toBeLessThan(64)

      const hitCloud = await notice.evaluate((el) => {
        const r = el.getBoundingClientRect()
        const topEl = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
        return Boolean(topEl && (topEl === el || el.contains(topEl)))
      })
      expect(hitCloud, "Phone reading cloud notice is directly clickable").toBe(true)
      await notice.tap()
      await expect(notice).toHaveCount(0)
    } finally {
      await phoneCtx.close()
    }
  })

  test("portrait 768x1024: .sn-forge-toast-stack clears bottom .sn-mobile-nav without overlap", async ({
    browser,
    request,
    baseURL,
  }, info) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = "竖屏平板Toast避让回归"
    const { id: notebookId } = await (
      await request.post("/api/v1/notebooks", { headers, data: { title } })
    ).json()

    const context = await browser.newContext({
      viewport: { width: 768, height: 1024 },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 2,
    })
    const page = await context.newPage()
    try {
      await page.addInitScript(() => {
        localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ themeMode: "light" }))
      })

      let pollCount = 0
      const fakeJobId = `job-portrait-toast-${randomUUID().slice(0, 8)}`
      await page.route(`**/api/v1/notebooks/${notebookId}/forge/jobs`, async (route) => {
        if (route.request().method() !== "GET") {
          await route.continue()
          return
        }
        pollCount++
        const now = new Date().toISOString()
        const state = pollCount <= 1 ? "generating" : "completed"
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([
            {
              id: fakeJobId,
              notebook_id: notebookId,
              kind: "report",
              state,
              progress_pct: state === "completed" ? 100 : 40,
              stage_label: state === "completed" ? "制作完成" : "正在生成报告…",
              title: "竖屏平板避让验证报告",
              result_id: "res-portrait-1",
              created_at: now,
              updated_at: now,
            },
          ]),
        })
      })

      await page.goto("/?preview=fusion")
      await selectCourse(page, title)
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-layout", "compact")
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion", "portrait")

      const toastStack = page.locator(".sn-forge-toast-stack")
      const toastCard = toastStack.locator(".sn-forge-toast").first()
      await expect(toastCard).toBeVisible({ timeout: 10000 })

      const nav = page.locator(".sn-workspace > .sn-mobile-nav")
      await expect(nav).toBeVisible()
      const toastBox = (await toastCard.boundingBox())!
      const navBox = (await nav.boundingBox())!

      expect(
        toastBox.y + toastBox.height,
        `Portrait Forge toast bottom (${toastBox.y + toastBox.height}) <= bottom nav top (${navBox.y}) - 8`,
      ).toBeLessThanOrEqual(navBox.y - 8)

      await saveShot(page, info, "portrait-toast-768x1024.png")

      await toastCard.locator(".sn-forge-toast-close").tap()
      await expect(toastCard).toHaveCount(0)
    } finally {
      await context.close()
    }
  })
})
