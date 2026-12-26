import { test, expect, type Page, type Locator } from "@playwright/test"
import { execFileSync } from "node:child_process"
import { randomUUID } from "node:crypto"
import { seedRows } from "./seed-rows"

test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } })

async function touchDrag(
  page: Page,
  startX: number,
  startY: number,
  dx: number,
  dy: number,
  steps = 8,
  stepDelayMs = 18,
  cancel = false,
  onMidDrag?: () => Promise<void>,
) {
  const cdp = await page.context().newCDPSession(page)
  try {
    for (let i = 0; i <= steps; i += 1) {
      const ratio = i / steps
      await cdp.send("Input.dispatchTouchEvent", {
        type: i === 0 ? "touchStart" : "touchMove",
        touchPoints: [{ x: Math.round(startX + dx * ratio), y: Math.round(startY + dy * ratio), id: 1 }],
      })
      if (stepDelayMs > 0) await page.waitForTimeout(stepDelayMs)
    }
    if (onMidDrag) await onMidDrag()
    await cdp.send("Input.dispatchTouchEvent", {
      type: cancel ? "touchCancel" : "touchEnd",
      touchPoints: [],
    })
  } finally {
    await cdp.detach()
  }
  await page.waitForTimeout(260)
}

async function openCourseForge(page: Page, title: string) {
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).tap()
  await page.getByRole("button", { name: title, exact: true }).tap()
  await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge" }).tap()
}

test("Item 118 随堂测验：含公式/宽表选项35°斜滑翻题不误选、已作答可滑翻、宽表未滚到底不翻题", async ({
  page,
  request,
  baseURL,
}, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "手势测验" + randomUUID().slice(0, 6)
  const { id } = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()

  const wideTableMd = [
    "| 指标名称 | 样本组甲均值 | 样本组乙均值 | 标准差汇总 | 置信区间下限 | 置信区间上限 | 备注说明 |",
    "| --- | --- | --- | --- | --- | --- | --- |",
    "| 核心观测项 | 12.4567 | 13.8901 | 0.9123 | 11.2345 | 14.5678 | 用于验证宽表横向滚动优先让行 |",
  ].join("\n")

  const questions = [
    {
      index: 0,
      type: "single_choice",
      stem: `第 1 题：含块级公式与宽表。\n\n$$\\int_0^1 x^2 \\, dx = \\frac{1}{3}$$\n\n${wideTableMd}`,
      options: [
        "A. 选项甲：满足收敛条件 $\\sum_{n=1}^{\\infty} \\frac{1}{n^2}$",
        "B. 选项乙：仅在有限区间成立",
        "C. 选项丙：与边界无关",
        "D. 选项丁：以上都不对",
      ],
      answer: "A",
      explanation: "基本微积分与收敛判别。",
      hint: "",
      knowledge_point: "微积分",
    },
    {
      index: 1,
      type: "single_choice",
      stem: "第 2 题：验证翻题与已作答选项滑动。",
      options: ["A. 正确答案", "B. 干扰项一", "C. 干扰项二", "D. 干扰项三"],
      answer: "A",
      explanation: "解析说明。",
      hint: "",
      knowledge_point: "微积分",
    },
    {
      index: 2,
      type: "single_choice",
      stem: "第 3 题：末题验证。",
      options: ["A. 选项一", "B. 选项二", "C. 选项三", "D. 选项四"],
      answer: "B",
      explanation: "解析说明。",
      hint: "",
      knowledge_point: "微积分",
    },
  ]

  seedRows(
    info,
    `INSERT INTO forge_quiz_sessions
      (id, notebook_id, title, mode, config_json, questions_json, total_count, created_at, updated_at)
      VALUES (?, ?, ?, 'instant', '{}', ?, 3, datetime('now'), datetime('now'))`,
    [randomUUID(), id, title, JSON.stringify(questions)],
  )

  await openCourseForge(page, title)
  await page.locator('[data-forge-feed-kind="quiz"]:visible').first().tap()

  const studyBody = page.locator(".sn-study-body").first()
  const stem = page.locator(".sn-study-stem").first()
  const firstOption = page.locator(".sn-study-option").first()
  await expect(firstOption).toBeVisible()

  // Verify reader.css:333 fix: .sn-study-body stays touch-action: pan-y (no pan-x override, no pinch-zoom)
  const bodyTouchAction = await studyBody.evaluate((el) => getComputedStyle(el).touchAction)
  expect(bodyTouchAction).toBe("pan-y")
  expect(bodyTouchAction).not.toContain("pinch-zoom")

  // 1. Wide table inside Q1: dragging left while table still has horizontal scroll room must NOT turn question
  const tableWrap = page.locator(".sn-markdown-table-scroll").first()
  await expect(tableWrap).toBeVisible()
  const tableBox = (await tableWrap.boundingBox())!
  const tableScrollable = await tableWrap.evaluate((el) => el.scrollWidth > el.clientWidth + 4)
  if (tableScrollable) {
    await touchDrag(page, tableBox.x + tableBox.width - 36, tableBox.y + tableBox.height / 2, -130, 0)
    await expect(stem).toContainText("第 1 题")
  }

  // 2. 55deg vertical drag on option must NOT turn question or select option
  await firstOption.scrollIntoViewIfNeeded()
  const optBox = (await firstOption.boundingBox())!
  await touchDrag(page, optBox.x + optBox.width * 0.65, optBox.y + optBox.height / 2, -45, 72)
  await expect(stem).toContainText("第 1 题")
  await expect(firstOption).toHaveAttribute("aria-pressed", "false")

  // 3. 35deg diagonal swipe starting directly on .sn-study-option -> advances to Q2 & leaves Q1 option unselected!
  const optBox2 = (await firstOption.boundingBox())!
  await touchDrag(page, optBox2.x + optBox2.width * 0.78, optBox2.y + optBox2.height / 2, -150, 96)
  await expect(stem).toContainText("第 2 题")

  // P1-1 regression: after Q2's enter animation finishes, computed transform MUST follow live drag (not frozen by fill-mode: both)
  await page.waitForTimeout(260)
  const q2Card = page.locator(".sn-study-question").first()
  const q2Box = (await page.locator(".sn-study-option").first().boundingBox())!
  let midDragTx = 0
  await touchDrag(
    page,
    q2Box.x + q2Box.width * 0.25,
    q2Box.y + q2Box.height / 2,
    150,
    12,
    8,
    18,
    false,
    async () => {
      midDragTx = await q2Card.evaluate((el) => {
        const t = getComputedStyle(el).transform
        return t && t !== "none" ? new DOMMatrix(t).m41 : 0
      })
    },
  )
  expect(midDragTx).toBeGreaterThan(30)
  await expect(stem).toContainText("第 1 题")
  await expect(page.locator(".sn-study-option").first()).toHaveAttribute("aria-pressed", "false")

  // 4. Answer Q1 -> wait until graded explanation renders & option is disabled -> swiping on graded option advances smoothly to Q2
  await page.locator(".sn-study-option").first().tap()
  await expect(page.getByTestId("quiz-explanation-0")).toBeVisible()
  await expect(page.locator(".sn-study-option").first()).toBeDisabled()
  const gradedBox = (await page.locator(".sn-study-option").first().boundingBox())!
  await touchDrag(page, gradedBox.x + gradedBox.width * 0.78, gradedBox.y + gradedBox.height / 2, -150, 40)
  await expect(stem).toContainText("第 2 题")
})

test("Item 118 教学 PPT：方向一致滑切过渡且双指放大态绝不误翻页", async ({
  page,
  request,
  baseURL,
}, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "手势PPT" + randomUUID().slice(0, 6)
  const { id } = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()

  const slides = [
    { index: 1, layout: "cover", title: "第一页封面", subtitle: "验证横滑方向", bullets: ["要点一"] },
    { index: 2, layout: "content_bullets", title: "第二页内容", subtitle: "验证放大防误翻", bullets: ["要点二"] },
    { index: 3, layout: "summary", title: "第三页总结", subtitle: "验证回滑", bullets: ["要点三"] },
  ]

  seedRows(
    info,
    `INSERT INTO forge_presentations
      (id, notebook_id, title, theme, difficulty, config_json, slides_json, slide_count, meta_json, source_ids_json, conversation_ids_json, revision, created_at, updated_at)
      VALUES (?, ?, ?, 'academic_blue', 'default', '{"output_mode":"slides"}', ?, 3, '{}', '[]', '[]', 1, datetime('now'), datetime('now'))`,
    [randomUUID(), id, title, JSON.stringify(slides)],
  )

  await openCourseForge(page, title)
  await page.locator('[data-forge-feed-kind="presentation"]:visible').first().tap()

  const frame: Locator = page.locator(".sn-ppt-slide-transition-frame").first()
  await expect(frame).toBeVisible()
  await expect(frame).toContainText("第一页封面")

  // Swipe left -> advances to slide 2 with data-slide-dir="next"
  const box = (await frame.boundingBox())!
  await touchDrag(page, box.x + box.width * 0.8, box.y + box.height / 2, -160, 10)
  await expect(frame).toContainText("第二页内容")
  await expect(frame).toHaveAttribute("data-slide-dir", "next")

  // P1-1 regression: after slide 2 enter animation finishes, live drag MUST move computed transform
  await page.waitForTimeout(260)
  const slide2Box = (await frame.boundingBox())!
  let pptMidTx = 0
  await touchDrag(
    page,
    slide2Box.x + slide2Box.width * 0.8,
    slide2Box.y + slide2Box.height / 2,
    -50,
    0,
    5,
    18,
    true,
    async () => {
      pptMidTx = await frame.evaluate((el) => {
        const t = getComputedStyle(el).transform
        return t && t !== "none" ? new DOMMatrix(t).m41 : 0
      })
    },
  )
  expect(pptMidTx).toBeLessThan(-20)
  // P1-3 regression: after spring-back finishes, inline style.transition must be cleared
  await page.waitForTimeout(300)
  expect(await frame.evaluate((el) => (el as HTMLElement).style.transition)).toBe("")

  // Simulate pinched/zoomed state (data-document-scale="2") -> swipe must NOT turn page!
  await frame.evaluate((el) => {
    el.setAttribute("data-document-scale", "2")
  })
  const zoomedBox = (await frame.boundingBox())!
  await touchDrag(page, zoomedBox.x + zoomedBox.width * 0.8, zoomedBox.y + zoomedBox.height / 2, -160, 0)
  await expect(frame).toContainText("第二页内容")

  // Reset scale to 1 -> swipe right retreats to slide 1 with data-slide-dir="prev"
  await frame.evaluate((el) => {
    el.setAttribute("data-document-scale", "1")
  })
  await touchDrag(page, zoomedBox.x + zoomedBox.width * 0.2, zoomedBox.y + zoomedBox.height / 2, 160, 0)
  await expect(frame).toContainText("第一页封面")
  await expect(frame).toHaveAttribute("data-slide-dir", "prev")
})

test("Item 118 闪卡长背面翻面不跳滚且 reduced-motion 无多余动画", async ({
  page,
  request,
  baseURL,
}, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "手势闪卡" + randomUUID().slice(0, 6)
  const { id } = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()

  const longBack = Array.from({ length: 18 }, (_, idx) => `${idx + 1}. 详细解析段落：保持卡片翻面平稳不跳滚。`).join("\n\n")
  for (let i = 0; i < 2; i += 1) {
    seedRows(
      info,
      `INSERT INTO forge_flashcards
        (id, notebook_id, card_type, front, back, difficulty, fsrs_state_json, due_at, reps, lapses, state, created_at, updated_at)
        VALUES (?, ?, 'qa', ?, ?, 'default', '{}', datetime('now', '-1 minute'), 0, 0, 0, datetime('now'), datetime('now'))`,
      [randomUUID(), id, `正面问题 ${i + 1}`, longBack],
    )
  }

  await openCourseForge(page, title)
  await page.locator('[data-forge-feed-id="flashcard-deck"]:visible').first().tap()

  const studyBody = page.locator(".sn-study-body").first()
  const stack = page.locator(".sn-card-stack").first()
  const leaf = page.locator(".sn-card-leaf").first()
  await expect(stack).toBeVisible()

  const scrollBefore = await studyBody.evaluate((el) => el.scrollTop)
  await stack.tap()
  await expect(leaf).toHaveAttribute("data-flipped", "true")
  await page.waitForTimeout(120)
  const scrollAfter = await studyBody.evaluate((el) => el.scrollTop)
  // Outer pane must not hard-jump scrollTop on flip
  expect(Math.abs(scrollAfter - scrollBefore)).toBeLessThanOrEqual(2)

  // Verify prefers-reduced-motion disables long flip transition & swipe enter animations
  await page.emulateMedia({ reducedMotion: "reduce" })
  const transitionDur = await leaf.evaluate((el) => getComputedStyle(el).transitionDuration)
  expect(transitionDur).toBe("0s")
  const box = (await stack.boundingBox())!
  await touchDrag(page, box.x + box.width * 0.8, box.y + box.height * 0.4, -160, 0)
  await expect(stack).toContainText("02")
})

test("Item 118 EPUB 切章后跟手拖拽与双指捏合缩放均真实生效 (P1-1 & P1-3)", async ({
  page,
  request,
  baseURL,
}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "手势EPUB" + randomUUID().slice(0, 6)
  const { id } = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()

  const epubBuf = execFileSync(
    process.env.EXAMNOTEBOOK_TEST_PYTHON || "python",
    [
      "-B",
      "-c",
      [
        "import sys,io,zipfile;sys.path.insert(0,'..')",
        "from backend.tests.test_large_files_and_mineru_formats import _make_sample_epub",
        "sys.stdout.buffer.write(_make_sample_epub())",
      ].join("\n"),
    ],
  )
  const upload = await request.post(`/api/v1/notebooks/${id}/sources`, {
    headers,
    multipart: {
      file: { name: "sample.epub", mimeType: "application/epub+zip", buffer: epubBuf },
    },
  })
  expect(upload.ok(), await upload.text()).toBeTruthy()

  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).tap()
  await page.getByRole("button", { name: title, exact: true }).tap()
  await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "来源", exact: true }).tap()
  await page.locator(".sn-sources-row").filter({ hasText: "sample.epub" }).tap()

  const viewer = page.getByTestId("epub-chapter-viewer")
  const stage = viewer.locator("[data-document-pinch]:visible").first()
  const body = stage.locator(".sn-epub-chapter-body").first()
  await expect(body).toBeVisible()
  await expect(body).toContainText("第 1 /")

  // Swipe left to Chapter 2
  const b1 = (await stage.boundingBox())!
  await touchDrag(page, b1.x + b1.width * 0.8, b1.y + b1.height * 0.45, -160, 0)
  await expect(body).toContainText("第 2 /")
  await expect(body).toHaveAttribute("data-turn-dir", "next")

  // Wait for 180ms enter animation to finish -> verify live drag moves computed transform AND spring-back clears style.transition
  await page.waitForTimeout(260)
  let epubMidTx = 0
  await touchDrag(
    page,
    b1.x + b1.width * 0.25,
    b1.y + b1.height * 0.45,
    55,
    0,
    5,
    18,
    true,
    async () => {
      epubMidTx = await body.evaluate((el) => {
        const t = getComputedStyle(el).transform
        return t && t !== "none" ? new DOMMatrix(t).m41 : 0
      })
    },
  )
  expect(epubMidTx).toBeGreaterThan(20)
  await page.waitForTimeout(300)
  expect(await body.evaluate((el) => (el as HTMLElement).style.transition)).toBe("")

  // Verify real 2-finger pinch scale on Chapter 2 after chapter turn (P1-1 zero-regression!)
  const beforeWidth = (await body.boundingBox())!.width
  const cdp = await page.context().newCDPSession(page)
  const cx = Math.round(b1.x + b1.width / 2)
  const cy = Math.round(b1.y + b1.height * 0.45)
  try {
    for (let i = 0; i <= 10; i += 1) {
      const d = 40 + 4 * i
      await cdp.send("Input.dispatchTouchEvent", {
        type: i === 0 ? "touchStart" : "touchMove",
        touchPoints: [
          { x: cx - d, y: cy, id: 1 },
          { x: cx + d, y: cy, id: 2 },
        ],
      })
      await page.waitForTimeout(20)
    }
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] })
  } finally {
    await cdp.detach()
  }
  await expect(stage).toHaveAttribute("data-document-scale", /^2|1\.[89]/)
  const afterScale = await body.evaluate((el) => {
    const t = getComputedStyle(el).transform
    return t && t !== "none" ? new DOMMatrix(t).a : 1
  })
  expect(afterScale).toBeGreaterThan(1.8)
  expect((await body.boundingBox())!.width).toBeGreaterThan(beforeWidth * 1.7)
})
