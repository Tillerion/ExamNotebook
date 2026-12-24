import { expect, test, type CDPSession, type Locator, type Page } from "@playwright/test"
import { execFileSync } from "node:child_process"
import { randomUUID } from "node:crypto"
import { mkdirSync } from "node:fs"
import { join } from "node:path"
import { seedRows } from "./seed-rows"

interface FrameMetrics {
  sampleCount: number
  scrollerMinH: number
  scrollerMaxH: number
  flowChromeMinH: number
  flowChromeMaxH: number
  maxAnchorError: number
  chromeFlipCount: number
  scrollTravel: number
  historyDelta: number
}

const VIEWPORTS = [
  { width: 390, height: 844, tag: "390x844" },
  { width: 412, height: 915, tag: "412x915" },
] as const

function getEvidenceDir(): string | null {
  const dir = process.env.EXAMNOTEBOOK_EVIDENCE_DIR
  if (!dir) return null
  mkdirSync(dir, { recursive: true })
  return dir
}

async function saveShot(page: Page, info: { outputPath: (name: string) => string }, name: string) {
  const evidenceDir = getEvidenceDir()
  const path = evidenceDir ? join(evidenceDir, name) : info.outputPath(name)
  await page.screenshot({ path, animations: "disabled" })
}

async function dispatchTouchStroke(
  cdp: CDPSession,
  page: Page,
  startX: number,
  startY: number,
  deltaY: number,
  steps = 8,
  stepDelayMs = 14,
  holdBeforeEndMs = 0,
) {
  for (let i = 0; i <= steps; i++) {
    const y = Math.round(startY + (deltaY * i) / steps)
    await cdp.send("Input.dispatchTouchEvent", {
      type: i === 0 ? "touchStart" : "touchMove",
      touchPoints: [{ x: startX, y, id: 1 }],
    })
    await page.waitForTimeout(stepDelayMs)
  }
  if (holdBeforeEndMs > 0) await page.waitForTimeout(holdBeforeEndMs)
  await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] })
  await page.waitForTimeout(85)
}

/**
 * Starts a continuous rAF observer on `scroller` + visible `anchor`, runs real CDP touch
 * stress gestures (10 rounds bidirectional micro-flicks + near-bottom bounce), then
 * continues sampling for 400ms after gestures end.
 */
async function runRealTouchStabilityAudit(
  page: Page,
  cdp: CDPSession,
  scroller: Locator,
  anchorSelector: string,
  options?: { nearBottomBounce?: boolean; rounds?: number },
): Promise<FrameMetrics> {
  const rounds = options?.rounds ?? 10
  const nearBottomBounce = options?.nearBottomBounce ?? true
  const box = (await scroller.boundingBox())!
  const x = Math.round(box.x + box.width * 0.5)
  const midY = Math.round(box.y + box.height * 0.52)

  // Start rAF collector inside page
  await scroller.evaluate(
    (el, sel) => {
      const w = window as unknown as Record<string, unknown>
      const chromeSelectors = [
        ".sn-workspace > .sn-topbar",
        ".sn-workspace > .sn-show-header",
        ".sn-workspace > .sn-mobile-nav",
        ".sn-pane-main > .sn-tabbar",
        ".sn-reader-toolbar",
        ".sn-scroll-bottom-wrap",
        ".sn-journal-composer",
      ]

      const measureFlowChrome = () => {
        let total = 0
        for (const s of chromeSelectors) {
          for (const node of Array.from(document.querySelectorAll<HTMLElement>(s))) {
            const cs = getComputedStyle(node)
            if (cs.display === "none" || cs.visibility === "hidden") continue
            if (cs.position === "fixed" || cs.position === "absolute") continue
            const rect = node.getBoundingClientRect()
            if (rect.width > 0 && rect.height > 0) total += rect.height
          }
        }
        return Math.round(total)
      }

      const readChromeSignature = () => {
        const ws = document.querySelector<HTMLElement>(".sn-workspace")
        const topbar = document.querySelector<HTMLElement>(".sn-workspace > .sn-topbar")
        const showHdr = document.querySelector(".sn-workspace > .sn-show-header")
        const toolbar = document.querySelector<HTMLElement>(".sn-reader-toolbar")
        const tabbar = document.querySelector<HTMLElement>(".sn-pane-main > .sn-tabbar")
        const composer = document.querySelector<HTMLElement>(".sn-composer-card")
        return JSON.stringify([
          ws?.getAttribute("data-immersive") ?? "",
          topbar ? getComputedStyle(topbar).transform : "",
          Boolean(showHdr),
          toolbar ? `${getComputedStyle(toolbar).display}|${getComputedStyle(toolbar).transform}` : "",
          tabbar ? `${getComputedStyle(tabbar).display}|${getComputedStyle(tabbar).transform}` : "",
          composer?.getAttribute("data-reading") ?? "",
        ])
      }

      const pickAnchor = (): HTMLElement | null => {
        const candidates = Array.from(el.querySelectorAll<HTMLElement>(sel))
        const scRect = el.getBoundingClientRect()
        return (
          candidates.find((c) => {
            const r = c.getBoundingClientRect()
            return r.height > 4 && r.bottom > scRect.top + 80 && r.top < scRect.bottom - 80
          }) ??
          candidates[0] ??
          null
        )
      }

      const anchor = pickAnchor()
      const initClientH = el.clientHeight
      const initFlowH = measureFlowChrome()
      let prevSig = readChromeSignature()
      let prevAnchorSum = anchor ? anchor.getBoundingClientRect().top + el.scrollTop : null
      let prevScrollTop = el.scrollTop

      const state = {
        running: true,
        sampleCount: 0,
        scrollerMinH: initClientH,
        scrollerMaxH: initClientH,
        flowChromeMinH: initFlowH,
        flowChromeMaxH: initFlowH,
        maxAnchorError: 0,
        chromeFlipCount: 0,
        scrollTravel: 0,
        historyBefore: window.history.length,
        historyDelta: 0,
      }

      const tick = () => {
        state.sampleCount++
        const ch = el.clientHeight
        if (ch < state.scrollerMinH) state.scrollerMinH = ch
        if (ch > state.scrollerMaxH) state.scrollerMaxH = ch

        const fh = measureFlowChrome()
        if (fh < state.flowChromeMinH) state.flowChromeMinH = fh
        if (fh > state.flowChromeMaxH) state.flowChromeMaxH = fh

        const sig = readChromeSignature()
        if (sig !== prevSig) {
          state.chromeFlipCount++
          prevSig = sig
        }

        const st = el.scrollTop
        state.scrollTravel += Math.abs(st - prevScrollTop)
        prevScrollTop = st

        if (anchor && anchor.isConnected) {
          const rect = anchor.getBoundingClientRect()
          if (rect.height > 0) {
            const curSum = rect.top + st
            if (prevAnchorSum !== null) {
              const err = Math.abs(curSum - prevAnchorSum)
              if (err > state.maxAnchorError) state.maxAnchorError = err
            }
            prevAnchorSum = curSum
          }
        }

        if (state.running) requestAnimationFrame(tick)
      }

      w.__snScrollStability = state
      requestAnimationFrame(tick)
    },
    anchorSelector,
  )

  // 1) 10 rounds of rapid bidirectional micro-flicks: ↓80 -> ↑60 -> ↓120 -> ↑90
  for (let r = 0; r < rounds; r++) {
    const seq = r % 2 === 0 ? [-80, 60, -120, 90] : [-120, 90, -80, 60]
    for (const dy of seq) {
      await dispatchTouchStroke(cdp, page, x, midY, dy, 6, 10)
    }
  }

  // 2) Near-bottom bounce crossing 40 / 80 / 140 / 160 / 180px thresholds
  if (nearBottomBounce) {
    // Scroll down near the bottom with real touch strokes (and clamp near bottom if very long)
    await scroller.evaluate((el) => {
      el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight - 20)
    })
    await page.waitForTimeout(100)
    const bounceDeltas = [195, -170, 155, -135, 190, -180, 110, -95]
    for (let i = 0; i < bounceDeltas.length; i++) {
      await dispatchTouchStroke(
        cdp,
        page,
        x,
        midY,
        bounceDeltas[i],
        7,
        12,
        i === bounceDeltas.length - 1 ? 110 : 0,
      )
    }
  }

  // Keep sampling for 400ms after gestures settle
  await page.waitForTimeout(420)

  const metrics = await scroller.evaluate(async () => {
    const w = window as unknown as Record<string, any>
    const state = w.__snScrollStability
    state.running = false
    await new Promise((r) => requestAnimationFrame(r))
    state.historyDelta = Math.abs(window.history.length - state.historyBefore)
    return {
      sampleCount: state.sampleCount,
      scrollerMinH: state.scrollerMinH,
      scrollerMaxH: state.scrollerMaxH,
      flowChromeMinH: state.flowChromeMinH,
      flowChromeMaxH: state.flowChromeMaxH,
      maxAnchorError: Number(state.maxAnchorError.toFixed(3)),
      chromeFlipCount: state.chromeFlipCount,
      scrollTravel: Math.round(state.scrollTravel),
      historyDelta: state.historyDelta,
    } as FrameMetrics
  })

  return metrics
}

function assertZeroJitter(label: string, m: FrameMetrics, minTravel = 120) {
  console.log("SCROLL_STABILITY", label, JSON.stringify(m))
  expect(m.sampleCount, `${label}: rAF samples`).toBeGreaterThan(20)
  expect(m.scrollTravel, `${label}: real touch scroll travel`).toBeGreaterThan(minTravel)
  expect(m.scrollerMaxH - m.scrollerMinH, `${label}: scroller clientHeight jitter`).toBe(0)
  expect(m.flowChromeMaxH - m.flowChromeMinH, `${label}: in-flow chrome height jitter`).toBe(0)
  expect(m.maxAnchorError, `${label}: anchor motion error <= 1.5px`).toBeLessThanOrEqual(1.5)
  expect(m.chromeFlipCount, `${label}: chrome flip count === 0`).toBe(0)
  expect(m.historyDelta, `${label}: window.history.length unchanged`).toBe(0)
}

async function waitScrollIdle(scroller: Locator, page: Page) {
  let prev = await scroller.evaluate((el) => el.scrollTop)
  for (let i = 0; i < 12; i++) {
    await page.waitForTimeout(60)
    const cur = await scroller.evaluate((el) => el.scrollTop)
    if (Math.abs(cur - prev) < 0.5) break
    prev = cur
  }
}

async function verifyManualImmersiveZeroReflow(
  page: Page,
  scroller: Locator,
  label: string,
  info: { outputPath: (name: string) => string },
  shotName?: string,
) {
  await waitScrollIdle(scroller, page)
  const beforeH = await scroller.evaluate((el) => el.clientHeight)
  const enterBtn = page.getByRole("button", { name: "沉浸阅读" })
  await expect(enterBtn).toBeVisible()
  await enterBtn.tap()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-immersive", "true")
  const revealBtn = page.getByRole("button", { name: "显示阅读栏" })
  await expect(revealBtn).toBeVisible()
  await page.waitForTimeout(240)
  const revealStyle = await revealBtn.evaluate((el) => {
    const cs = getComputedStyle(el)
    return { bg: cs.backgroundColor, borderTopWidth: cs.borderTopWidth }
  })
  expect(revealStyle.bg, `${label}: .reader-reveal non-transparent background`).not.toBe("rgba(0, 0, 0, 0)")
  expect(revealStyle.borderTopWidth, `${label}: .reader-reveal 1px border`).toBe("1px")
  expect(await scroller.evaluate((el) => el.clientHeight), `${label}: immersive enter zero reflow`).toBe(beforeH)
  if (shotName) await saveShot(page, info, shotName)
  await revealBtn.tap()
  await expect(page.locator(".sn-workspace")).not.toHaveAttribute("data-immersive", "true")
  await expect(revealBtn).toHaveCount(0)
  await page.waitForTimeout(240)
  expect(await scroller.evaluate((el) => el.clientHeight), `${label}: immersive exit zero reflow`).toBe(beforeH)

  // Also verify Back button exits manual immersive cleanly
  await enterBtn.tap()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-immersive", "true")
  await page.goBack()
  await expect(page.locator(".sn-workspace")).not.toHaveAttribute("data-immersive", "true")
  await expect(revealBtn).toHaveCount(0)
}

async function captureLightAndDark(
  page: Page,
  info: { outputPath: (name: string) => string },
  prefix: string,
) {
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme })
    await expect(page.locator("html")).toHaveAttribute("data-theme", colorScheme)
    await saveShot(page, info, `${prefix}-${colorScheme}.png`)
  }
  await page.emulateMedia({ colorScheme: "light" })
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light")
}

function buildLongMarkdown(heading: string, count = 48): string {
  return [
    `# ${heading}`,
    ...Array.from(
      { length: count },
      (_, i) =>
        `## 第 ${i + 1} 节 稳定排版验证\n\n这是第 ${i + 1} 段用于验证移动端真触控反复上下滑屏时阅读栏、工具条与正文基准锚点绝对零抽搐的示例段落。关键定理指出：保持滚动容器高度恒定即可彻底消除滚底钳制反馈环。`,
    ),
  ].join("\n\n")
}

async function selectCourse(page: Page, title: string) {
  await page.getByRole("button", { name: "切换课程", exact: true }).first().tap()
  await page.getByRole("button", { name: title, exact: true }).tap()
}

for (const vp of VIEWPORTS) {
  test.describe(`方案 C 移动端全阅读场景真触控防抽搐 (${vp.tag})`, () => {
    test.use({
      hasTouch: true,
      isMobile: true,
      viewport: { width: vp.width, height: vp.height },
    })

    test("来源（长 PDF + 长 Markdown）与对话（空草稿 + 有草稿）真触控逐帧零抽搐", async ({
      page,
      request,
      baseURL,
    }, info) => {
      test.setTimeout(120000)
      const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
      const title = `方案C来源对话-${vp.tag}`
      const { id: notebookId } = await (
        await request.post("/api/v1/notebooks", { headers, data: { title } })
      ).json()

      // Seed long PDF (14 pages) + long Markdown source
      await page.setContent(
        "<h1>PDF 稳态测试封面</h1>" +
          Array.from(
            { length: 14 },
            (_, i) =>
              `<section style="break-before:page"><h2>第 ${i + 1} 页核心内容</h2><p>${"连续滑动不得导致阅读栏或工具条闪跳。".repeat(16)}</p></section>`,
          ).join(""),
      )
      const pdfBuf = await page.pdf({ format: "A4" })
      const pdfRes = await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
        headers,
        multipart: { file: { name: "高数长讲义.pdf", mimeType: "application/pdf", buffer: pdfBuf } },
      })
      expect(pdfRes.ok()).toBeTruthy()

      const mdRes = await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
        headers,
        multipart: {
          file: {
            name: "线代长笔记.md",
            mimeType: "text/markdown",
            buffer: Buffer.from(buildLongMarkdown("线性代数长笔记", 42)),
          },
        },
      })
      expect(mdRes.ok()).toBeTruthy()

      // Seed long Chat conversation
      const cid = randomUUID()
      seedRows(
        info,
        "INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",
        [cid, notebookId, "长对话防抖专测"],
      )
      for (let i = 1; i <= 14; i++) {
        seedRows(
          info,
          "INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,?,?,?,datetime('now'))",
          [
            randomUUID(),
            cid,
            i,
            i % 2 ? "user" : "assistant",
            JSON.stringify({
              text:
                i % 2
                  ? `第 ${Math.ceil(i / 2)} 轮提问：请推导中值定理并给出典型例题。`
                  : `### 第 ${i / 2} 轮详答\n\n` +
                    "拉格朗日中值定理建立了函数增量与导数之间的精确联系，是微积分中证明不等式与分析单调性的核心工具。\n\n".repeat(
                      5,
                    ),
            }),
          ],
        )
      }

      const cdp = await page.context().newCDPSession(page)
      try {
        await page.addInitScript(() =>
          localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ themeMode: "system" })),
        )
        await page.emulateMedia({ colorScheme: "light" })
        await page.goto("/?preview=fusion")
        await selectCourse(page, title)

        // ========== 1. Chat: EMPTY draft state (hits original M2 + M3 + M4) ==========
        const chatWrap = page.locator(".sn-journal-messages-wrap:visible").first()
        const chatInput = page.locator(".sn-journal-composer-input:visible").first()
        const composerCard = page.locator(".sn-composer-card:visible").first()
        await expect(chatWrap).toContainText("拉格朗日中值定理")
        await expect(chatInput).toHaveValue("")
        await expect(composerCard).not.toHaveAttribute("data-reading", "true")

        // Verify ScrollToBottomPill hysteresis + 0px layout shift
        const baseChatH = await chatWrap.evaluate((el) => el.clientHeight)
        const baseComposerH = Math.round((await composerCard.boundingBox())!.height)
        await chatWrap.evaluate((el) => {
          el.scrollTop = el.scrollHeight - el.clientHeight - 240
        })
        await page.waitForTimeout(120)
        const pillBtn = page.locator(".sn-scroll-bottom-btn:visible").first()
        await expect(pillBtn).toBeVisible()
        expect(await chatWrap.evaluate((el) => el.clientHeight)).toBe(baseChatH)
        expect(Math.round((await composerCard.boundingBox())!.height)).toBe(baseComposerH)

        // Capture light & dark visual inspection screenshots of Chat empty draft + floating pill
        await captureLightAndDark(page, info, `chat-empty-pill-${vp.tag}`)

        // Verify hysteresis band: 120px stays visible, 60px hides, 140px stays hidden, 180px shows
        await chatWrap.evaluate((el) => {
          el.scrollTop = el.scrollHeight - el.clientHeight - 120
        })
        await page.waitForTimeout(80)
        await expect(pillBtn).toBeVisible()
        await chatWrap.evaluate((el) => {
          el.scrollTop = el.scrollHeight - el.clientHeight - 60
        })
        await page.waitForTimeout(80)
        await expect(page.locator(".sn-scroll-bottom-btn:visible")).toHaveCount(0)
        await chatWrap.evaluate((el) => {
          el.scrollTop = el.scrollHeight - el.clientHeight - 140
        })
        await page.waitForTimeout(80)
        await expect(page.locator(".sn-scroll-bottom-btn:visible")).toHaveCount(0)
        expect(await chatWrap.evaluate((el) => el.clientHeight)).toBe(baseChatH)

        // Run real CDP touch stress audit on EMPTY-draft Chat
        await chatWrap.evaluate((el) => {
          el.scrollTop = 360
        })
        await page.waitForTimeout(100)
        const chatEmptyAudit = await runRealTouchStabilityAudit(
          page,
          cdp,
          chatWrap,
          ".sn-journal-message",
        )
        assertZeroJitter(`chat-empty-${vp.tag}`, chatEmptyAudit)
        await expect(page.locator(".sn-show-header")).toHaveCount(0)
        await expect(composerCard).not.toHaveAttribute("data-reading", "true")

        // ========== 2. Chat: NON-EMPTY draft state ==========
        await chatInput.fill("保留草稿继续浏览历史")
        await chatInput.blur()
        await chatWrap.evaluate((el) => {
          el.scrollTop = 300
        })
        await page.waitForTimeout(100)
        const chatDraftAudit = await runRealTouchStabilityAudit(
          page,
          cdp,
          chatWrap,
          ".sn-journal-message",
          { rounds: 6, nearBottomBounce: true },
        )
        assertZeroJitter(`chat-draft-${vp.tag}`, chatDraftAudit)
        await expect(chatInput).toHaveValue("保留草稿继续浏览历史")
        await chatInput.fill("")
        await chatInput.blur()

        // ========== 3. Source: Long PDF (with .sn-reader-toolbar) ==========
        await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "来源" }).tap()
        await page.locator(".sn-sources-row").filter({ hasText: "高数长讲义.pdf" }).tap()
        const pdfStage = page.locator(".sn-reader-canvas-stage:visible").first()
        await expect(pdfStage).toBeVisible()
        await expect(pdfStage.locator(".sn-reader-page-slot").first()).toHaveAttribute("data-rendered", "true", {
          timeout: 15000,
        })
        await expect(page.locator(".sn-mobile-nav")).toBeHidden()
        const pdfReaderBar = page.locator(".sn-workspace > .sn-topbar")
        expect(Math.round((await pdfReaderBar.boundingBox())!.height)).toBe(44)

        // Capture light & dark visual screenshots of PDF reading
        await captureLightAndDark(page, info, `source-pdf-${vp.tag}`)

        const pdfAudit = await runRealTouchStabilityAudit(
          page,
          cdp,
          pdfStage,
          ".sn-reader-page-slot",
        )
        assertZeroJitter(`source-pdf-${vp.tag}`, pdfAudit)
        await verifyManualImmersiveZeroReflow(
          page,
          pdfStage,
          `source-pdf-${vp.tag}`,
          info,
          `source-pdf-immersive-${vp.tag}-light.png`,
        )

        // ========== 4. Source: Long Markdown ==========
        await page.getByRole("button", { name: "返回列表" }).tap()
        await page.locator(".sn-sources-row").filter({ hasText: "线代长笔记.md" }).tap()
        const mdStage = page.locator(".sn-reader-doc-scroll:visible").first()
        await expect(mdStage).toBeVisible()
        await expect(mdStage).toContainText("线性代数长笔记")
        await expect(page.locator(".sn-mobile-nav")).toBeHidden()
        const mdAudit = await runRealTouchStabilityAudit(page, cdp, mdStage, "h2, p")
        assertZeroJitter(`source-md-${vp.tag}`, mdAudit)
        await verifyManualImmersiveZeroReflow(page, mdStage, `source-md-${vp.tag}`, info)
      } finally {
        await cdp.detach()
      }
    })

    test("Forge 全产出阅读（教材滚动&分页、报告、试卷、错题本）真触控逐帧零抽搐", async ({
      page,
      request,
      baseURL,
    }, info) => {
      test.setTimeout(120000)
      const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
      const title = `方案CForge-${vp.tag}`
      const { id: notebookId } = await (
        await request.post("/api/v1/notebooks", { headers, data: { title } })
      ).json()

      const longMd = buildLongMarkdown("方案 C Forge 稳态阅读", 42)
      const bookId = randomUUID()
      const chapterId = randomUUID()
      seedRows(
        info,
        `INSERT INTO forge_books (id,notebook_id,title,subtitle,depth_preset,status,config_json,meta_json,source_ids_json,conversation_ids_json,revision,created_at,updated_at)
         VALUES (?,?,?,?, 'standard', 'completed', '{}', '{}', '[]', '[]', 1, datetime('now'), datetime('now'))`,
        [bookId, notebookId, "高等数学精讲教材", "稳态阅读测试"],
      )
      seedRows(
        info,
        `INSERT INTO forge_book_chapters (id,book_id,notebook_id,chapter_index,title,goal,status,priority_flag,estimated_minutes,key_concepts_json,error_message,compiled_model,revision,created_at,updated_at)
         VALUES (?,?,?,1,'第一章 极限与连续','验证滚动与分页双模式零抽搐','ready','normal',15,'["极限","连续"]','','mock',1,datetime('now'),datetime('now'))`,
        [chapterId, bookId, notebookId],
      )
      seedRows(
        info,
        `INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,title,content_json,source_refs_json,revision,created_at,updated_at)
         VALUES (?,?,?,?,1,'concept','核心概念精讲',?,'[]',1,datetime('now'),datetime('now'))`,
        [randomUUID(), chapterId, bookId, notebookId, JSON.stringify({ markdown: longMd })],
      )

      // Curated report
      seedRows(
        info,
        `INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
         VALUES (?,?,'report','专题精选报告',?,'{}',datetime('now'),datetime('now'))`,
        [randomUUID(), notebookId, longMd],
      )

      // Exam paper (web mode)
      const examMd =
        "# 期中模拟试卷\n\n## 一、解答题\n\n" +
        Array.from(
          { length: 24 },
          (_, i) =>
            `${i + 1}. 请证明第 ${i + 1} 题函数在闭区间上的连续性与可微性，并给出完整推导步骤。`,
        ).join("\n\n") +
        "\n\n## 参考答案\n\n" +
        Array.from({ length: 24 }, (_, i) => `${i + 1}. 证明略：利用中值定理即可得证。`).join("\n\n")
      seedRows(
        info,
        `INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
         VALUES (?,?,'exam_paper','高数期中模拟卷',?,'{}',datetime('now'),datetime('now'))`,
        [randomUUID(), notebookId, examMd],
      )

      // Mistakes (18 items so list scrolls comfortably)
      for (let i = 0; i < 18; i++) {
        seedRows(
          info,
          `INSERT INTO forge_mistakes (id, notebook_id, question_fingerprint, question_type, stem, user_note, created_at, updated_at)
           VALUES (?, ?, ?, 'fill_blank', ?, '复盘要点：检查边界条件与收敛域', datetime('now'), datetime('now', ?))`,
          [
            randomUUID(),
            notebookId,
            `plan-c-mistake-${vp.tag}-${i}`,
            `第 ${i + 1} 道错题：判断级数收敛性并写出完整判别依据（检验滑动无抽搐）。`,
            `-${i} minutes`,
          ],
        )
      }

      const cdp = await page.context().newCDPSession(page)
      try {
        await page.addInitScript(() => {
          localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ themeMode: "system" }))
          localStorage.setItem(
            "examnotebook.studyBook.readerPrefs.v1",
            JSON.stringify({ layout: "scroll", effect: "slide", speed: "standard" }),
          )
        })
        await page.emulateMedia({ colorScheme: "light" })
        await page.goto("/?preview=fusion")
        await selectCourse(page, title)
        await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).tap()

        // ========== 1. StudyBook: Scroll Mode ==========
        await page.locator('[data-forge-feed-kind="study_book"]:visible').first().tap()
        const bookStage = page.getByTestId("book-scroll-stage")
        await expect(bookStage).toBeVisible()
        await expect(page.locator(".sn-mobile-nav")).toBeHidden()
        expect(Math.round((await page.locator(".sn-workspace > .sn-topbar").boundingBox())!.height)).toBe(44)

        await captureLightAndDark(page, info, `studybook-${vp.tag}`)

        const bookAudit = await runRealTouchStabilityAudit(page, cdp, bookStage, "h2, p")
        assertZeroJitter(`forge-book-scroll-${vp.tag}`, bookAudit)
        await verifyManualImmersiveZeroReflow(
          page,
          bookStage,
          `forge-book-scroll-${vp.tag}`,
          info,
          `studybook-immersive-${vp.tag}-light.png`,
        )

        // ========== 2. StudyBook: Paginated Mode ==========
        await page.getByRole("button", { name: "阅读工具" }).tap()
        const actionsDialog = page.locator("dialog.reader-actions[open]")
        await expect(actionsDialog).toBeVisible()
        await actionsDialog.getByTestId("book-layout-toggle-btn").tap()
        const layoutDialog = page.getByRole("dialog", { name: "版式与翻页", exact: true })
        await expect(layoutDialog).toBeVisible()
        await layoutDialog.getByRole("radio", { name: /单页/ }).tap()
        await layoutDialog.getByRole("button", { name: "关闭", exact: true }).tap()
        if (await actionsDialog.isVisible()) {
          await actionsDialog.getByRole("button", { name: "完成", exact: true }).tap()
        }
        const pagedStage = page.getByTestId("book-paginated-stage")
        await expect(pagedStage).toBeVisible()
        const pagedBaseH = await pagedStage.evaluate((el) => el.clientHeight)
        const totalBefore = await page.getByTestId("book-chapter-sheet").getAttribute("data-total-pages")
        // Manual immersive on paginated book must keep stageHeight & totalPages strictly invariant
        await verifyManualImmersiveZeroReflow(page, pagedStage, `forge-book-paged-${vp.tag}`, info)
        expect(await pagedStage.evaluate((el) => el.clientHeight)).toBe(pagedBaseH)
        expect(await page.getByTestId("book-chapter-sheet").getAttribute("data-total-pages")).toBe(totalBefore)

        await page.getByRole("button", { name: "返回列表" }).tap()

        // ========== 3. Curated Report ==========
        await page.locator('[data-forge-feed-kind="report"]:visible').first().tap()
        const reportSheet = page.getByTestId("report-content-sheet")
        await expect(reportSheet).toBeVisible()
        await expect(page.locator(".sn-mobile-nav")).toBeHidden()
        const reportAudit = await runRealTouchStabilityAudit(page, cdp, reportSheet, "h2, p")
        assertZeroJitter(`forge-report-${vp.tag}`, reportAudit)
        await verifyManualImmersiveZeroReflow(page, reportSheet, `forge-report-${vp.tag}`, info)
        await page.getByRole("button", { name: "返回列表" }).tap()

        // ========== 4. Exam Paper (Web Mode) ==========
        await page.locator('[data-forge-feed-kind="exam_paper"]:visible').first().tap()
        const examSheet = page.locator(".sn-forge-exam-sheet:visible").first()
        await expect(examSheet).toBeVisible()
        await expect(page.locator(".sn-mobile-nav")).toBeHidden()
        const examAudit = await runRealTouchStabilityAudit(page, cdp, examSheet, "p, h2")
        assertZeroJitter(`forge-exam-${vp.tag}`, examAudit)
        await verifyManualImmersiveZeroReflow(page, examSheet, `forge-exam-${vp.tag}`, info)
        await page.getByRole("button", { name: "返回列表" }).tap()

        // ========== 5. Mistake Book ==========
        await page.locator(".fusion-links").getByText("错题本", { exact: true }).tap()
        const mistakeBody = page.locator(".sn-forge-body:visible").first()
        await expect(mistakeBody).toBeVisible()
        await expect(page.locator("article[data-testid^=mistake-card-]")).toHaveCount(18)
        await expect(page.locator(".sn-mobile-nav")).toBeHidden()
        const mistakeAudit = await runRealTouchStabilityAudit(
          page,
          cdp,
          mistakeBody,
          "article[data-testid^=mistake-card-]",
        )
        assertZeroJitter(`forge-mistakes-${vp.tag}`, mistakeAudit)
      } finally {
        await cdp.detach()
      }
    })
  })
}

test.describe("方案 C 叠层几何与样式专项回归 (390x844)", () => {
  test.use({
    hasTouch: true,
    isMobile: true,
    viewport: { width: 390, height: 844 },
  })

  test("P1-1~P1-5 全部叠层边界：表格表头、暗色沉浸钮、Markdown 编辑、EPUB 单行工具栏与目录、错题撤回条", async ({
    page,
    request,
    baseURL,
  }, info) => {
    test.setTimeout(90000)
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = "方案C-P1几何回归"
    const { id: notebookId } = await (
      await request.post("/api/v1/notebooks", { headers, data: { title } })
    ).json()

    // Seed CSV spreadsheet (36 rows)
    const csvBody = [
      "编号,指标,数值,备注",
      ...Array.from({ length: 36 }, (_, i) => `${i + 1},样本${i + 1},${(i + 1) * 10},验证表头不遮挡`),
    ].join("\n")
    expect(
      (
        await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
          headers,
          multipart: { file: { name: "数据表.csv", mimeType: "text/csv", buffer: Buffer.from(csvBody) } },
        })
      ).ok(),
    ).toBeTruthy()

    // Seed Markdown source for Edit mode check
    expect(
      (
        await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
          headers,
          multipart: {
            file: {
              name: "编辑验证.md",
              mimeType: "text/markdown",
              buffer: Buffer.from("# 编辑态标题\n\n确认编辑器提示与顶栏不被遮挡。\n"),
            },
          },
        })
      ).ok(),
    ).toBeTruthy()

    // Seed real EPUB source
    const epubBuf = execFileSync(process.env.EXAMNOTEBOOK_TEST_PYTHON || "python", [
      "-B",
      "-c",
      [
        "import sys; sys.path.insert(0, '..')",
        "from backend.tests.test_large_files_and_mineru_formats import _make_sample_epub",
        "sys.stdout.buffer.write(_make_sample_epub())",
      ].join("\n"),
    ])
    expect(
      (
        await request.post(`/api/v1/notebooks/${notebookId}/sources`, {
          headers,
          multipart: { file: { name: "章节读本.epub", mimeType: "application/epub+zip", buffer: epubBuf } },
        })
      ).ok(),
    ).toBeTruthy()

    // Seed StudyBook for dark immersive check + Mistakes for undo bar check
    const bookId = randomUUID()
    const chapterId = randomUUID()
    seedRows(
      info,
      `INSERT INTO forge_books (id,notebook_id,title,subtitle,depth_preset,status,config_json,meta_json,source_ids_json,conversation_ids_json,revision,created_at,updated_at)
       VALUES (?,?,?,?, 'standard', 'completed', '{}', '{}', '[]', '[]', 1, datetime('now'), datetime('now'))`,
      [bookId, notebookId, "暗色沉浸验证教材", "退出钮样式检查"],
    )
    seedRows(
      info,
      `INSERT INTO forge_book_chapters (id,book_id,notebook_id,chapter_index,title,goal,status,priority_flag,estimated_minutes,key_concepts_json,error_message,compiled_model,revision,created_at,updated_at)
       VALUES (?,?,?,1,'第一章 暗色沉浸','验证退出钮背景与边框','ready','normal',8,'["沉浸"]','','mock',1,datetime('now'),datetime('now'))`,
      [chapterId, bookId, notebookId],
    )
    seedRows(
      info,
      `INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,title,content_json,source_refs_json,revision,created_at,updated_at)
       VALUES (?,?,?,?,1,'concept','正文',?,'[]',1,datetime('now'),datetime('now'))`,
      [randomUUID(), chapterId, bookId, notebookId, JSON.stringify({ markdown: buildLongMarkdown("暗色沉浸", 12) })],
    )
    for (let i = 0; i < 3; i++) {
      seedRows(
        info,
        `INSERT INTO forge_mistakes (id, notebook_id, question_fingerprint, question_type, stem, user_note, created_at, updated_at)
         VALUES (?, ?, ?, 'fill_blank', ?, '错因笔记', datetime('now'), datetime('now', ?))`,
        [randomUUID(), notebookId, `p1-undo-mistake-${i}`, `错题撤回验证 ${i + 1}`, `-${i} minutes`],
      )
    }

    await page.addInitScript(() =>
      localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ themeMode: "system" })),
    )
    await page.emulateMedia({ colorScheme: "light" })
    await page.goto("/?preview=fusion")
    await selectCourse(page, title)
    await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "来源" }).tap()

    // ========== P1-1: CSV table thead sticky alignment (top, scrolled, immersive) ==========
    await page.locator(".sn-sources-row").filter({ hasText: "数据表.csv" }).tap()
    const tableWrap = page.locator(".sn-reader-table-wrap:visible").first()
    await expect(tableWrap).toBeVisible()
    await expect(tableWrap.locator("tbody tr").first()).toBeVisible()

    const measureTable = () =>
      page.evaluate(() => {
        const toolbar = document.querySelector<HTMLElement>(".sn-reader-sheet > .sn-reader-toolbar")!
        const wrap = document.querySelector<HTMLElement>(".sn-reader-table-wrap")!
        const th = wrap.querySelector<HTMLElement>("thead th")!
        const firstRow = wrap.querySelector<HTMLElement>("tbody tr")!
        return {
          toolbarBottom: Math.round(toolbar.getBoundingClientRect().bottom),
          theadTop: Math.round(th.getBoundingClientRect().top),
          theadBottom: Math.round(th.getBoundingClientRect().bottom),
          firstRowTop: Math.round(firstRow.getBoundingClientRect().top),
          wrapClientH: wrap.clientHeight,
        }
      })

    const topSample = await measureTable()
    console.log("P1_1_TABLE_TOP", JSON.stringify(topSample))
    expect(topSample.theadTop).toBeGreaterThanOrEqual(topSample.toolbarBottom - 1)
    expect(topSample.theadTop).toBeLessThanOrEqual(topSample.toolbarBottom + 2)
    expect(topSample.theadBottom).toBeLessThanOrEqual(topSample.firstRowTop + 1)
    await saveShot(page, info, "table-csv-390x844-top.png")

    await tableWrap.evaluate((el) => {
      el.scrollTop = 200
    })
    await page.waitForTimeout(100)
    const scrolledSample = await measureTable()
    console.log("P1_1_TABLE_SCROLLED", JSON.stringify(scrolledSample))
    expect(scrolledSample.theadTop).toBeGreaterThanOrEqual(scrolledSample.toolbarBottom - 1)
    expect(scrolledSample.theadTop).toBeLessThanOrEqual(scrolledSample.toolbarBottom + 2)
    expect(scrolledSample.wrapClientH).toBe(topSample.wrapClientH)
    await saveShot(page, info, "table-csv-390x844-scrolled.png")

    await page.getByRole("button", { name: "沉浸阅读" }).tap()
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-immersive", "true")
    await page.waitForTimeout(220)
    const immersiveSample = await measureTable()
    console.log("P1_1_TABLE_IMMERSIVE", JSON.stringify(immersiveSample))
    expect(immersiveSample.wrapClientH).toBe(topSample.wrapClientH)
    expect(immersiveSample.theadTop).toBeGreaterThanOrEqual(-1)
    expect(immersiveSample.theadTop).toBeLessThanOrEqual(2)
    await page.getByRole("button", { name: "显示阅读栏" }).tap()
    await expect(page.locator(".sn-workspace")).not.toHaveAttribute("data-immersive", "true")

    // ========== P1-3: Markdown edit mode top hint & editor bar unoccluded ==========
    await page.getByRole("button", { name: "返回列表" }).tap()
    await page.locator(".sn-sources-row").filter({ hasText: "编辑验证.md" }).tap()
    await expect(page.locator(".sn-reader-doc-scroll:visible")).toBeVisible()
    await page.getByRole("button", { name: "编辑", exact: true }).tap()
    const editHint = page.locator(".sn-reader-edit-hint:visible").first()
    await expect(editHint).toBeVisible()
    await expect(page.locator(".sn-reader-edit-pane .cm-editor:visible").first()).toBeVisible({ timeout: 15000 })
    const editGeom = await page.evaluate(() => {
      const toolbar = document.querySelector<HTMLElement>(".sn-reader-doc-view > .sn-reader-toolbar")!
      const hint = document.querySelector<HTMLElement>(".sn-reader-edit-hint")!
      const editor = document.querySelector<HTMLElement>(".sn-reader-edit-pane .cm-editor")!
      return {
        toolbarBottom: Math.round(toolbar.getBoundingClientRect().bottom),
        hintTop: Math.round(hint.getBoundingClientRect().top),
        hintBottom: Math.round(hint.getBoundingClientRect().bottom),
        editorTop: Math.round(editor.getBoundingClientRect().top),
      }
    })
    console.log("P1_3_MD_EDIT", JSON.stringify(editGeom))
    expect(editGeom.hintTop).toBeGreaterThanOrEqual(editGeom.toolbarBottom - 1)
    expect(editGeom.editorTop).toBeGreaterThanOrEqual(editGeom.hintBottom - 1)
    await saveShot(page, info, "source-md-edit-390x844-light.png")

    // ========== P1-4: EPUB single-row 44px toolbar + TOC aside unoccluded ==========
    await page.getByRole("button", { name: "返回列表" }).tap()
    await page.locator(".sn-sources-row").filter({ hasText: "章节读本.epub" }).tap()
    const epubView = page.getByTestId("epub-chapter-viewer")
    await expect(epubView).toBeVisible()
    await expect(epubView.locator(".sn-reader-scroll")).toBeVisible()
    const epubToolbarBox = (await epubView.locator("> .sn-reader-toolbar").boundingBox())!
    console.log("P1_4_EPUB_TOOLBAR", JSON.stringify(epubToolbarBox))
    expect(epubToolbarBox.height).toBeLessThanOrEqual(46)

    const tocAside = epubView.locator('aside[aria-label="EPUB 章节目录"]')
    if ((await tocAside.count()) === 0) {
      await epubView.getByRole("button", { name: "目录", exact: true }).tap()
    }
    await expect(tocAside).toBeVisible()
    const epubGeom = await page.evaluate(() => {
      const toolbar = document.querySelector<HTMLElement>('[data-testid="epub-chapter-viewer"] > .sn-reader-toolbar')!
      const aside = document.querySelector<HTMLElement>('[data-testid="epub-chapter-viewer"] aside[aria-label="EPUB 章节目录"]')!
      const heading = aside.querySelector<HTMLElement>("div")!
      const firstBtn = aside.querySelector<HTMLElement>("ul button")!
      return {
        toolbarBottom: Math.round(toolbar.getBoundingClientRect().bottom),
        headingTop: Math.round(heading.getBoundingClientRect().top),
        firstBtnTop: Math.round(firstBtn.getBoundingClientRect().top),
      }
    })
    console.log("P1_4_EPUB_TOC", JSON.stringify(epubGeom))
    expect(epubGeom.headingTop).toBeGreaterThanOrEqual(epubGeom.toolbarBottom - 1)
    expect(epubGeom.firstBtnTop).toBeGreaterThanOrEqual(epubGeom.toolbarBottom - 1)
    await saveShot(page, info, "source-epub-toc-390x844-light.png")

    // ========== P1-2: Dark-mode immersive .reader-reveal background & border ==========
    await page.getByRole("button", { name: "返回列表" }).tap()
    await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).tap()
    await page.locator('[data-forge-feed-kind="study_book"]:visible').first().tap()
    await expect(page.getByTestId("book-scroll-stage")).toBeVisible()
    await page.emulateMedia({ colorScheme: "dark" })
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark")
    await page.getByRole("button", { name: "沉浸阅读" }).tap()
    const darkReveal = page.getByRole("button", { name: "显示阅读栏" })
    await expect(darkReveal).toBeVisible()
    await page.waitForTimeout(240)
    const darkRevealStyle = await darkReveal.evaluate((el) => {
      const cs = getComputedStyle(el)
      return { bg: cs.backgroundColor, borderTopWidth: cs.borderTopWidth, borderTopColor: cs.borderTopColor }
    })
    console.log("P1_2_DARK_REVEAL", JSON.stringify(darkRevealStyle))
    expect(darkRevealStyle.bg).not.toBe("rgba(0, 0, 0, 0)")
    expect(darkRevealStyle.borderTopWidth).toBe("1px")
    await saveShot(page, info, "studybook-immersive-390x844-dark.png")
    await darkReveal.tap()
    await page.emulateMedia({ colorScheme: "light" })
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light")

    // ========== P1-5: Mistake book remove -> undo bar visible below ReaderBar & clickable ==========
    await page.getByRole("button", { name: "返回列表" }).tap()
    await page.locator(".fusion-links").getByText("错题本", { exact: true }).tap()
    const mistakeCards = page.locator("article[data-testid^=mistake-card-]")
    await expect(mistakeCards).toHaveCount(3)
    const firstCard = mistakeCards.first()
    const moreSummary = firstCard.locator("details summary").first()
    await moreSummary.tap()
    await firstCard.locator('[data-testid^="mistake-remove-"]').tap()
    await expect(mistakeCards).toHaveCount(2)
    const undoWrap = page.locator(".sn-mistake-undo:visible").first()
    await expect(undoWrap).toBeVisible()
    const undoGeom = await page.evaluate(() => {
      const topbar = document.querySelector<HTMLElement>(".sn-workspace > .sn-topbar")!
      const undo = document.querySelector<HTMLElement>(".sn-mistake-undo")!
      return {
        topbarBottom: Math.round(topbar.getBoundingClientRect().bottom),
        undoTop: Math.round(undo.getBoundingClientRect().top),
        undoBottom: Math.round(undo.getBoundingClientRect().bottom),
      }
    })
    console.log("P1_5_MISTAKE_UNDO", JSON.stringify(undoGeom))
    expect(undoGeom.undoTop).toBeGreaterThanOrEqual(undoGeom.topbarBottom - 1)
    await saveShot(page, info, "mistakes-undo-390x844-light.png")
    await undoWrap.getByRole("button", { name: "撤回", exact: true }).tap()
    await expect(mistakeCards).toHaveCount(3)
  })
})
