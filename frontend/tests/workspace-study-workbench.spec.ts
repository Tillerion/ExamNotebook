import { confirmMigration } from "./storage-migration-check"
import { execFileSync } from "node:child_process"
import { randomUUID } from "node:crypto"
import { existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs"
import { basename, join } from "node:path"
import { fileURLToPath } from "node:url"
import { expect, test, type APIRequestContext, type Page, type TestInfo } from "@playwright/test"
import { testWithMockChat } from "./mock-openai-sse"

import {seedRows} from "./seed-rows"

function seedExam(info: TestInfo, notebookId: string) {
  const id = randomUUID()
  seedRows(info, `INSERT INTO forge_assets
    (id, notebook_id, kind, title, content_markdown, config_json, created_at, updated_at)
    VALUES (?, ?, 'exam_paper', '验收样卷', ?, ?, datetime('now'), datetime('now'))`,
  [id, notebookId, "# 验收样卷\n\n## 一、单项选择题\n\n**1.** 哪个值最大？\n\nA. 1\n\nB. 2\n\n## 参考答案\n\n**1.** 答案：B",
    JSON.stringify({ exam_style: "standard", answer_mode: "blank_plus_key", smart_whitespace: "standard" })])
  return id
}

function seedQuiz(info: TestInfo, notebookId: string, mode = "instant", allowHints = false) {
  const id = randomUUID()
  seedRows(info, `INSERT INTO forge_quiz_sessions
    (id, notebook_id, title, mode, config_json, questions_json, total_count, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, 1, datetime('now'), datetime('now'))`,
  [id, notebookId, mode === "instant" ? "即时验收测验" : "模拟验收测验", mode,
    JSON.stringify({ allow_mock_hints: allowHints }), JSON.stringify([{
      index: 0, type: "single_choice", stem: "哪种条件有助于买家比价？",
      options: ["A. 报价透明", "B. 屏蔽价格", "C. 连续涨价", "D. 限定交易"],
      answer: "A", explanation: "能够比较公开价格。", hint: "先想买家需要知道哪些信息。", knowledge_point: "信息",
    }])])
  return id
}

async function createCourse(request: APIRequestContext, baseURL: string, title: string) {
  const headers = { Origin: baseURL, "X-ExamNotebook-Action": "workspace" }
  const response = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(response.status()).toBe(201)
  const { id } = await response.json()
  return { headers, id, path: `/api/v1/notebooks/${id}` }
}

test("学情简报双窗口锁定不覆盖新版本，手改可保留", async ({ page, request, baseURL }) => {
  const title = "简报多窗口"
  const { path } = await createCourse(request, baseURL!, title)
  const other = await page.context().newPage()
  const section = (tab: typeof page) => tab.getByRole("region", { name: "L3 一页纸课程学情简报" })
  const editor = (tab: typeof page) => section(tab).getByRole("textbox")
  const save = async (tab: typeof page) => {
    const [response] = await Promise.all([
      tab.waitForResponse("**" + path + "/learning-profile/summary"),
      section(tab).getByRole("button", { name: "保存并锁定" }).click(),
    ])
    return response.status()
  }
  try {
    for (const tab of [page, other]) {
      await tab.goto("/")
      await tab.getByRole("button", { name: "切换课程", exact: true }).click()
      await tab.getByRole("button", { name: title, exact: true }).click()
      await tab.locator('[data-studio-item-id="course-memories"]').click()
      await section(tab).getByRole("button", { name: "编辑简报" }).click()
    }
    await editor(page).fill("甲窗口草稿")
    await editor(other).fill("乙窗口已经保存的重点")
    expect(await save(other)).toBe(200)
    await expect(section(other)).toContainText("已手动锁定")
    expect.soft(await save(page)).toBe(409)
    const profile = await (await request.get(path + "/learning-profile")).json()
    expect.soft(profile.summary.summary_markdown).toBe("乙窗口已经保存的重点")
    await expect(editor(page)).toHaveValue("甲窗口草稿")
    await expect(page.getByRole("alert")).toContainText("简报已更新")
    await section(page).getByRole("button", { name: "取消", exact: true }).click()
    await expect(section(page)).toContainText("乙窗口已经保存的重点")
    await section(page).getByRole("button", { name: "解除锁定并自动重算" }).click()
    await expect(section(page)).not.toContainText("已手动锁定")
    await page.reload()
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title, exact: true }).click()
    await page.locator('[data-studio-item-id="course-memories"]').click()
    await expect(section(page)).toBeVisible()
    await expect(section(page)).not.toContainText("已手动锁定")
    expect((await (await request.get(path + "/learning-profile")).json()).summary.user_locked).toBe(false)
  } finally {
    await other.close()
  }
})

async function studyFixture(page: Page, request: APIRequestContext, baseURL: string, info: TestInfo, title: string) {
  const { id, path, headers } = await createCourse(request, baseURL, title)
  const source = "供求理论.md"
  const text = "# 第二章　供求理论\n\n市场均衡（Equilibrium）是供求相等的状态。$Q_d=Q_s$。\n\n"
  const upload = await request.post(path + "/sources", { headers, multipart: {
    file: { name: source, mimeType: "text/markdown", buffer: Buffer.from(text.repeat(60)) },
  } })
  expect(upload.ok()).toBe(true)
  const pdfPage = await page.context().newPage()
  await pdfPage.setContent(Array.from({ length: 80 }, (_, index) =>
    `<section style="break-after:page"><h1>供需曲线 · ${index + 1}</h1><svg viewBox="0 0 1600 400">
    <path d="M0 390L1600 10 M0 10L1600 390" stroke="teal" stroke-width="5"/></svg>
    市场均衡价格为 20 元，最高限价 15 元下出现短缺。</section>`).join(""))
  const pdf = await pdfPage.pdf({ format: "A4" })
  await pdfPage.close()
  expect((await request.post(path + "/sources", { headers, multipart: {
    file: { name: "供需曲线.pdf", mimeType: "application/pdf", buffer: pdf },
  } })).ok()).toBe(true)
  const previous = seedQuiz(info, id)
  expect((await request.post(path + "/forge/quizzes/" + previous + "/answer", {
    headers, data: { question_index: 0, user_answer: "B" },
  })).ok()).toBe(true)
  const questions = [
    { type: "single_choice", stem: "某商品的需求函数为 $Q_d=100-2P$，供给函数为 $Q_s=20+2P$。若政府规定最高限价为 15 元，市场会出现什么情况？",
      options: ["A. 短缺 20 件", "B. 过剩 20 件", "C. 短缺 40 件", "D. 市场仍然均衡"], answer: "A",
      explanation: "先求均衡价格（Equilibrium Price）。令 $Q_d=Q_s$，可得\n\n$$P^*=\\frac{100-20}{2+2}=20$$\n\n最高限价 15 元低于均衡价格 20 元。将 $P=15$ 代入两函数，得到 $Q_d=70$，$Q_s=50$。" },
    { type: "true_false", stem: "均衡价格是 15 元。", options: [], answer: false, explanation: "均衡价格为 20 元。" },
    { type: "multiple_choice", stem: "在其他条件不变时，哪些变化会使咖啡的需求曲线向右移动？",
      options: ["A. 消费者更喜欢咖啡", "B. 咖啡自身价格下降", "C. 购买咖啡的消费者人数增加，且每位消费者的个人需求曲线保持不变", "D. 咖啡豆的采购成本下降"], answer: ["A", "C"], explanation: "偏好与人数均影响需求。" },
    { type: "fill_blank", stem: "均衡价格为多少元？", options: [], answer: "20", explanation: "令供给等于需求。" },
  ].map((q, index) => ({ ...q, index, source_citation: index ? source : "供需曲线.pdf · 第 12 页", knowledge_point: "供求理论" }))
  const quiz = randomUUID()
  seedRows(info, `INSERT INTO forge_quiz_sessions
    (id, notebook_id, title, mode, config_json, questions_json, total_count, created_at, updated_at)
    VALUES (?, ?, '供求理论 · 随堂测验', 'instant', '{}', ?, ?, datetime('now'), datetime('now'))`,
    [quiz, id, JSON.stringify(questions), questions.length])
  const mock = seedQuiz(info, id, "mock")
  const cards = path + "/forge/flashcards"
  const oldCard = await (await request.post(cards, { headers, data: { front: "价格上限", back: "最高限价" } })).json()
  expect((await request.post(cards + "/" + oldCard.id + "/review", {
    headers, data: { rating: 3, base_updated_at: oldCard.updated_at },
  })).ok()).toBe(true)
  for (const [front, back] of [
    ["什么是市场均衡？", "在某个价格下，消费者愿意购买的数量恰好等于生产者愿意供给的数量，即 $Q_d=Q_s$。"],
    ["什么是需求？", "消费者愿意且能够购买的数量。"],
    ["什么是供给？", "生产者愿意且能够供给的数量。"],
  ]) {
    expect((await request.post(cards, { headers, data: { front, back } })).ok()).toBe(true)
  }
  await page.setViewportSize({ width: 1440, height: 1024 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
  const open = (item: string) => page.locator(`[data-forge-feed-id="${item}"]`).click()
  const shot = async (name: string) => {
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({ path: info.outputPath(name + ".png"), animations: "disabled" })
  }
  const narrow = () => page.setViewportSize({ width: 390, height: 844 })
  const wide = () => page.setViewportSize({ width: 1440, height: 1024 })
  return { open, shot, narrow, wide, cards, quiz, mock, path }
}

test("C2.2 松青书页学习路径", async ({ page, request, baseURL }, info) => {
  const { open, shot, narrow, wide, quiz, mock, path } = await studyFixture(page, request, baseURL!, info, "微观经济学")
  const current = page.locator('[role="tabpanel"]:visible')
  const question = (i: number) => current.getByTestId("quiz-question-" + i)
  const button = (name: string) => current.getByRole("button", { name, exact: true })
  await open(quiz)
  const first = question(0)
  await expect(first.locator(".katex").first()).toBeVisible()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-accent", "green")
  await shot("quiz")
  await narrow()
  const mobileNav = page.getByRole("navigation", { name: "主导航" })
  await expect(mobileNav.getByRole("button", { name: "Forge", exact: true })).toHaveAttribute("aria-current", "page")
  await expect(mobileNav.getByRole("button", { name: "对话", exact: true })).not.toHaveAttribute("aria-current", "page")
  await expect(page.locator(".sn-pane-main .sn-tabbar")).toBeHidden()
  await expect(first).toHaveCSS("background-color", "rgb(255, 255, 255)")
  await shot("quiz-390")
  await first.getByRole("button", { name: "B. 过剩 20 件", exact: true }).click()
  await expect(first.getByText("已入错题本", { exact: true })).toBeVisible()
  const correct = first.locator(".sn-study-option[data-state=correct]")
  const wrong = first.locator(".sn-study-option[data-state=wrong]")
  await expect(correct).toHaveCSS("color", "rgb(24, 89, 54)")
  await expect(wrong).toHaveCSS("color", "rgb(145, 46, 63)")
  for (const selector of [".sn-study-stem p", ".sn-study-option p", ".sn-study-why p"]) {
    await expect(first.locator(selector).first()).toHaveCSS("font-family", /SNWenYuanSerifSC.*SimSun/)
  }
  await expect(first.locator(".katex .mathnormal").first()).toHaveCSS("font-family", /KaTeX/)
  const verdictColors = async () => Promise.all([correct, wrong].map(option => option.evaluate(async node => {
    await Promise.allSettled(node.getAnimations().map(animation=>animation.finished))
    const style = getComputedStyle(node)
    return [style.color,style.backgroundColor,style.borderTopColor,getComputedStyle(node.querySelector("svg")!).color]
  })))
  async function comparePhone(name:string) {
    const desktop = await verdictColors()
    await narrow()
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion","phone")
    await expect.poll(verdictColors).toEqual(desktop)
    const phone = await verdictColors()
    await shot(name+"-390")
    await page.setViewportSize({width:1180,height:820})
    await expect.poll(verdictColors).toEqual(desktop)
    writeFileSync(info.outputPath(name+".json"),JSON.stringify({desktop,phone,tablet:await verdictColors()}, null, 2))
    await shot(name+"-1180")
    await wide()
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion","desktop")
  }
  const phoneColors = await verdictColors()
  await shot("wrong-390")
  await wide()
  await shot("wrong")
  expect(await verdictColors()).toEqual(phoneColors)
  const settings = page.getByRole("button", { name: "设置", exact: true })
  const close = page.getByRole("button", { name: "关闭设置" })
  await settings.click()
  await page.getByRole("button", { name: "酒红", exact: true }).click()
  await page.getByRole("button", { name: "暖白", exact: true }).click()
  await page.getByRole("slider", { name: "内容字号" }).press("ArrowRight")
  await page.getByRole("slider", { name: "正文行距" }).press("ArrowRight")
  await page.getByRole("button", { name: "确认后判题", exact: true }).click()
  await shot("preferences")
  await close.click()
  await expect(wrong).toHaveCSS("color", "rgb(145, 46, 63)")
  await expect(first).toHaveCSS("background-color", "rgb(255, 251, 242)")
  await shot("wine")
  await comparePhone("wine")
  await settings.click()
  await page.getByLabel("自定义颜色代码").fill("#2057b6")
  await page.getByLabel("自定义颜色代码").press("Enter")
  await close.click()
  await expect(wrong).toHaveCSS("color","rgb(145, 46, 63)")
  await comparePhone("custom-blue")
  await settings.click()
  await page.getByRole("button",{name:"酒红",exact:true}).click()
  await close.click()
  await button("下一题").click()
  await button("正确").click()
  await expect(question(1).getByText("回答错误")).toHaveCount(0)
  await page.reload()
  await open(quiz)
  await expect(button("正确")).toHaveAttribute("aria-pressed", "true")
  await expect(button("确认后判题")).toBeVisible()
  await expect(question(1)).toHaveCSS("background-color", "rgb(255, 251, 242)")
  await button("错误").click()
  await button("确认答案").click()
  await expect(question(1).getByText("回答正确")).toBeVisible()
  await button("确认后判题").click()
  await button("下一题").click()
  await narrow()
  await button("A. 消费者更喜欢咖啡").click()
  await question(2).getByRole("button", { name: /购买咖啡/ }).click()
  await shot("multiple-390")
  await button("确认多选答案").click()
  await expect(question(2).getByText("回答正确")).toBeVisible()
  await button("下一题").click()
  await question(3).getByRole("textbox").fill("20")
  await button("提交判定").click()
  await expect(question(3).getByText("回答正确")).toBeVisible()
  await expect(current.getByText("正确率 75%（3/4）")).toBeVisible()
  await wide()
  await button("第 1 题，回答错误").click()
  await settings.click()
  await page.getByRole("button", { name: "深色", exact: true }).click()
  await close.click()
  await expect(correct).toHaveCSS("color", "rgb(169, 221, 188)")
  await expect(wrong).toHaveCSS("color", "rgb(245, 188, 198)")
  await comparePhone("dark-wine")
  await expect(current.getByTestId("quiz-new-toggle-btn").evaluate(el => {
    const css = getComputedStyle(el)
    return css.getPropertyValue("--primary").trim() === css.getPropertyValue("--sn-accent-fill").trim()
  })).resolves.toBe(true)
  await shot("dark")
  await button("错题本").click()
  const mistakes = async () => (await request.get(path + "/forge/mistakes")).json()
  const selected = (await mistakes()).find((m: { stem: string }) => m.stem.includes("最高限价"))
  const mistake = current.getByTestId("mistake-card-" + selected.id)
  await mistake.getByRole("button", { name: /查看原文/ }).click()
  await expect(page.getByLabel("供需曲线.pdf 第 12 页", { exact: true })).toBeVisible()
  await shot("source")
  await page.getByRole("button", { name: "返回错题本", exact: true }).click()
  await mistake.getByRole("button", { name: "再练此题" }).click()
  await expect(button("A. 短缺 20 件")).toBeVisible()
  await button("A. 短缺 20 件").click()
  await expect(first.getByText("回答正确")).toBeVisible()
  await expect.poll(async () => (await mistakes()).find((m: { id: string }) => m.id === selected.id))
    .toMatchObject({ retry_correct_count: 1, wrong_count: 1 })
  await shot("retry")
  await open(mock)
  await button("B. 屏蔽价格").click()
  await expect(current.getByText("能够比较公开价格。")).toHaveCount(0)
  await expect(current.getByTestId("quiz-explanation-0")).toHaveCount(0)
  await page.reload()
  await open(mock)
  await expect(button("B. 屏蔽价格")).toHaveAttribute("aria-pressed", "true")
  await button("A. 报价透明").click()
  await current.getByTestId("quiz-mock-submit-btn").click()
  await expect(current.getByText("能够比较公开价格。")).toBeVisible()
  await expect(first.getByText("回答正确")).toBeVisible()
})

test("C2.2 判断即时判题、单选确认与旧偏好兼容", async ({ page, request, baseURL }, info) => {
  await page.addInitScript(() => localStorage.setItem("examnotebook.workspace.prefs.v1",
    JSON.stringify({ themeMode: "dark", accentColor: "blue", readingWidth: "wide", uiScale: 1.15 })))
  const { open, quiz, narrow, shot } = await studyFixture(page, request, baseURL!, info, "微观经济学巩固")
  await open(quiz)
  const app = page.locator(".sn-workspace")
  await expect(app).toHaveAttribute("data-theme", "dark")
  await expect(app).toHaveAttribute("data-accent", "blue")
  await expect(app).toHaveAttribute("data-reading-width", "wide")
  await expect(app).toHaveAttribute("data-scale", "1.15")
  const panel = page.locator('[role="tabpanel"]:visible')
  const button = (name: string) => panel.getByRole("button", { name, exact: true })
  await button("下一题").click()
  await button("错误").click()
  await expect(panel.getByText("回答正确")).toBeVisible()
  await button("上一题").click()
  await button("点选即判").click()
  await button("B. 过剩 20 件").click()
  await expect(panel.getByText("回答错误")).toHaveCount(0)
  await button("A. 短缺 20 件").click()
  await button("确认答案").click()
  await expect(panel.getByText("回答正确")).toBeVisible()
  await narrow()
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", { name: "外观", exact: true }).click()
  await page.getByRole("button", { name: "跟随系统", exact: true }).click()
  await page.emulateMedia({ colorScheme: "light" })
  await expect(app).toHaveAttribute("data-theme", "light")
  await page.emulateMedia({ colorScheme: "dark" })
  await expect(app).toHaveAttribute("data-theme", "dark")
  await page.getByRole("slider", { name: "内容字号" }).press("End")
  await shot("preferences-390")
  await page.getByRole("button", { name: "关闭设置" }).click()
  await expect(page.getByRole("button", { name: "关闭设置" })).toBeHidden()
  await expect(page.locator(".sn-drawer-wide:visible")).toHaveCount(0)
  await shot("large-390")
  for (const width of [320, 360, 390, 430, 768, 1024, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 844 })
    await expect.poll(() => panel.locator(".sn-study-body").evaluate(el =>
      el.scrollWidth - el.clientWidth), { message: "测验横向溢出 " + width }).toBeLessThanOrEqual(1)
  }
})

test("C2.2 记忆卡翻转、三档评分和待巩固复习", async ({ page, request, baseURL }, info) => {
  const { open, shot, narrow, wide, cards } = await studyFixture(page, request, baseURL!, info, "微观经济学复习")
  await open("flashcard-deck")
  const card = page.getByTestId("flashcard-review-card")
  const leaf = card.locator("[data-flipped]")
  const front = card.locator(".sn-card-face:not(.is-back)")
  await expect(card).toBeVisible()
  await expect(leaf).toHaveCSS("transition-duration", "0.48s")
  await shot("card")
  await page.keyboard.press("Space")
  await expect(leaf).toHaveAttribute("data-flipped", "true")
  await page.keyboard.press("Space")
  await expect(leaf).toHaveAttribute("data-flipped", "false")
  await card.locator(".sn-card-stack").click()
  await expect(leaf).toHaveAttribute("data-flipped", "true")
  await shot("back")
  await page.keyboard.press("Space")
  await expect(leaf).toHaveAttribute("data-flipped", "false")
  await page.keyboard.press("ArrowRight")
  await expect(front).toContainText("02 /")
  await page.keyboard.press("ArrowLeft")
  await expect(front).toContainText("01")
  await narrow()
  await shot("card-390")
  const stack = await card.locator(".sn-card-stack").boundingBox()
  if (!stack) throw Error("没有可操作的闪卡")
  await page.mouse.move(stack.x + stack.width - 30, stack.y + 70)
  await page.mouse.down()
  await page.mouse.move(stack.x + 70, stack.y + 70, { steps: 8 })
  await page.mouse.up()
  await expect(front).toContainText("02 /")
  await expect(leaf).toHaveAttribute("data-flipped", "false")
  await page.keyboard.press("ArrowLeft")
  await expect(front).toContainText("01 /")
  await page.emulateMedia({ reducedMotion: "reduce" })
  await expect(leaf).toHaveCSS("transition-duration", "0s")
  await card.getByTestId("flashcard-reveal-btn").click()
  await expect(leaf).toHaveAttribute("data-flipped", "true")
  await expect(card.getByTestId("flashcard-rate-3")).toBeInViewport({ ratio: 1 })
  await shot("back-390")
  const ratingStyles = () => Promise.all([1,2,3].map(i=>card.getByTestId("flashcard-rate-"+i).evaluate(async el=>{
    await Promise.allSettled(el.getAnimations().map(a=>a.finished))
    const s=getComputedStyle(el)
    return [s.color,s.backgroundColor,s.borderTopColor,getComputedStyle(el.querySelector("svg")!).color]
  })))
  const phoneRatings=await ratingStyles()
  for (const width of [1180,1440]) {
    await page.setViewportSize({width,height:900})
    await expect.poll(ratingStyles).toEqual(phoneRatings)
    writeFileSync(info.outputPath("ratings-"+width+".json"),JSON.stringify({phoneRatings,[width]:await ratingStyles()},null,2))
    await shot("ratings-"+width)
  }
  await narrow()
  const review = async (rating: number) => {
    await expect(leaf).toHaveAttribute("data-flipped", "true")
    const [res] = await Promise.all([
      page.waitForResponse("**/flashcards/*/review"),
      card.getByTestId("flashcard-rate-" + rating).click(),
    ])
    expect(res.ok()).toBe(true)
    return (await res.json()).id
  }
  const first = await review(1)
  await expect(front).toContainText("02 /")
  await card.getByTestId("flashcard-prev-btn").click()
  await page.keyboard.press("Space")
  await expect(card.getByTestId("flashcard-rate-2")).toBeDisabled()
  await card.getByTestId("flashcard-next-btn").click()
  await page.keyboard.press("Space")
  const second = await review(2)
  await expect(front).toContainText("03 / 03")
  await page.keyboard.press("Space")
  const third = await review(3)
  await expect(page.getByText("完全掌握 1 张，待巩固 2 张。")).toBeVisible()
  await shot("finish-390")
  await page.getByRole("button", { name: "复习待巩固卡片" }).click()
  await expect(card).toContainText("已复习 0 / 2")
  await shot("weak-390")
  await wide()
  await page.keyboard.press("Space")
  expect(await review(3)).toBe(first)
  await expect(front).toContainText("02 /")
  await page.keyboard.press("Space")
  expect(await review(3)).toBe(second)
  await expect(page.getByText("完全掌握 2 张，待巩固 0 张。")).toBeVisible()
  await page.reload()
  await open("flashcard-deck")
  const deck = await (await request.get(cards)).json()
  expect(deck.due_count).toBe(0)
  for (const id of [first, second, third]) {
    const item = deck.cards.find((c: { id: string }) => c.id === id)
    expect(item.reps).toBe(id === third ? 1 : 2)
  }
  await expect(page.getByTestId("forge-flashcards-view")).toContainText("今日到期闪卡已全部复习完成")
})

test("手动盲区慢提交只新增一条，刷新失败后可恢复且隔离课程", async ({ page, request, baseURL }) => {
  const title = "盲区慢提交"
  const { path } = await createCourse(request, baseURL!, title)
  const other = await createCourse(request, baseURL!, "另一门空白课")
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
  await page.locator('[data-studio-item-id="course-memories"]').click()
  await page.getByTestId("v25-add-fact-btn").click()
  const topic = page.getByPlaceholder(/考点名称/)
  const description = page.getByPlaceholder(/写下具体卡点/)
  await topic.fill("绝对收敛")
  await description.fill("需要分清绝对收敛和条件收敛")
  const save = page.getByRole("button", { name: "保存并置顶强化" })
  const api = path + "/learning-profile"
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  let writes = 0
  await page.route("**" + api + "/facts", async route => {
    writes++
    await held
    await route.continue()
  })
  await page.route("**" + path + "/study-path", route =>
    route.fulfill({ status: 503, json: { detail: "合成延迟刷新失败" } }), { times: 1 })
  await save.click()
  await expect.poll(() => writes).toBe(1)
  if (await save.isEnabled()) await save.click()
  await expect.soft(save).toBeDisabled({ timeout: 1000 })
  await expect.soft(description).toBeDisabled({ timeout: 1000 })
  release()
  const alert = page.getByRole("alert")
  await expect(alert).toBeVisible()
  expect.soft(writes).toBe(1)
  const stored = await (await request.get(api)).json()
  expect.soft(stored.facts).toHaveLength(1)
  await expect(alert).toContainText("盲区已保存")
  await alert.getByRole("button", { name: "重新加载" }).click()
  await expect(page.getByText("需要分清绝对收敛和条件收敛", { exact: true }).first()).toBeVisible()
  expect(writes).toBe(1)
  expect((await (await request.get(other.path + "/learning-profile")).json()).facts).toEqual([])
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "另一门空白课", exact: true }).click()
  await page.locator('[data-studio-item-id="course-memories"]').click()
  await expect(page.getByTestId("v25-add-fact-btn")).toBeVisible()
  await expect(page.getByText(/需要分清绝对收敛/)).toHaveCount(0)
})

test("学情手动添加概念时先修失效保留草稿，重选后只保存一次", async ({ page, request, baseURL }) => {
  const title = "图谱先修失效"
  const { headers, path } = await createCourse(request, baseURL!, title)
  const graph = path + "/concept-graph"
  const create = async (name: string) => (await request.post(graph + "/nodes", { headers, data: { title: name } })).json()
  const first = await create("向量")
  const second = await create("矩阵")
  const current = async () => (await request.get(graph)).json()
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
  await page.locator('[data-studio-item-id="course-memories"]').click()
  await page.getByTestId("v25-tab-graph").click()
  await page.getByTestId("v25-add-node-btn").click()
  await page.getByTestId("v25-add-mode-manual").click()
  const field = page.getByTestId("v25-manual-node-title")
  const prereq = page.getByTestId("v25-add-node-drawer").locator("select").filter({
    has: page.locator("option").filter({ hasText: "先学「矩阵」" }),
  })
  const save = page.getByTestId("v25-manual-node-submit")
  await field.fill("特征向量")
  await prereq.selectOption(first.id)
  expect((await request.delete(graph + "/nodes/" + first.id, { headers })).ok()).toBe(true)
  const [stale] = await Promise.all([page.waitForResponse("**" + graph + "/nodes"), save.click()])
  expect.soft(stale.status()).toBe(409)
  await expect(page.getByRole("alert").filter({ hasText: "先修" })).toBeVisible()
  expect((await current()).nodes).toHaveLength(1)
  await expect(field).toHaveValue("特征向量")
  await prereq.selectOption(second.id)
  await save.click()
  await expect(field).toHaveCount(0)
  const saved = await current()
  expect(saved.nodes).toHaveLength(2)
  expect(saved.edges).toEqual([expect.objectContaining({
    from_node_id: saved.nodes.find((node: { title: string }) => node.title === "特征向量").id,
    to_node_id: second.id, relation: "depends_on",
  })])
  await page.getByTestId("v25-tab-path").click()
  await expect(page.getByText("特征向量", { exact: true }).first()).toBeVisible()
})

test("学习分析快速换时间范围及读取失败时不混用统计", async ({ page, request, baseURL }, info) => {
  const title = "学习分析时间窗口"
  const { id, path } = await createCourse(request, baseURL!, title)
  for (const daysAgo of [1, 10, 20]) {
    const session = seedQuiz(info, id)
    seedRows(info, `INSERT INTO forge_quiz_attempts
      (id, session_id, notebook_id, question_index, question_type, knowledge_point, is_correct, created_at)
      VALUES (?, ?, ?, 0, 'single_choice', ?, ?, ?)`,
    [randomUUID(), session, id, "复习主题" + daysAgo, daysAgo === 1 ? 1 : 0, new Date(Date.now() - daysAgo * 86400000).toISOString()])
  }
  for (const point of ["复习主题1", "无本期作答"]) {
    seedRows(info, `INSERT INTO forge_mistakes
      (id, notebook_id, question_fingerprint, question_type, stem, knowledge_point, wrong_count, created_at, updated_at)
      VALUES (?, ?, ?, 'single_choice', '合成历史题', ?, 3, datetime('now', '-45 days'), datetime('now', '-45 days'))`,
    [randomUUID(), id, randomUUID(), point])
  }
  const api = path + "/forge/analytics?days="
  for (const [days, count] of [[7, 1], [14, 2], [30, 3]]) {
    const response = await request.get(api + days)
    expect(response.status()).toBe(200)
    expect(await response.json()).toMatchObject({
      notebook_id: id, window_days: days, overview: { total_attempts: count, quiz_accuracy_7d: 1 },
    })
  }
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
  await page.locator('[data-studio-item-id="analytics"]').click()
  const view = page.getByTestId("forge-analytics-view")
  const count = view.locator(".sn-forge-kpi-card").filter({ hasText: "天作答题数" }).locator(".sn-forge-kpi-val")
  const windowButton = (days: number) => view.getByRole("button", { name: "近 " + days + " 天", exact: true })
  await expect(count).toHaveText("2")
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  const slow = "**" + api + "7"
  await page.route(slow, async route => {
    const response = await route.fetch()
    await held
    await route.fulfill({ response })
  })
  const slowResponse = page.waitForResponse(slow)
  await Promise.all([page.waitForRequest(slow), windowButton(7).click()])
  await windowButton(30).click()
  await expect(count).toHaveText("3")
  release()
  await slowResponse
  await page.unroute(slow)
  await page.route("**" + api + "14", route => route.fulfill({ status: 503, json: { detail: "合成分析读取失败" } }), { times: 1 })
  await expect(view.getByText("复习主题20", { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath("analytics-30.png"), animations: "disabled" })
  await expect.soft(count).toHaveText("3", { timeout: 1300 })
  await windowButton(14).click()
  await expect(view.getByRole("alert")).toBeVisible()
  await expect.soft(count).toHaveCount(0, { timeout: 1200 })
  await view.getByRole("button", { name: "重试", exact: true }).click({ timeout: 2000 })
  await expect(count).toHaveText("2")
  await expect(view.getByRole("alert")).toHaveCount(0)
  await expect(view.getByText("复习主题20", { exact: true })).toHaveCount(0)
  await windowButton(7).click()
  await expect(count).toHaveText("1")
  await expect(view.getByText("本期未作答", { exact: true })).toHaveCount(1)
  await expect(view.getByText("本期正确率 100%", { exact: true })).toHaveCount(1)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole("button", { name: "工作区", exact: true }).click()
  await view.getByText("本期未作答", { exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath("analytics-7-mobile.png"), animations: "disabled" })
  await expect(view.getByText("复习主题10", { exact: true })).toHaveCount(0)
})

test("关联试卷和不同测验各用自己的标签并保留错题本", async ({ page, request, baseURL }, info) => {
  const { id, path, headers } = await createCourse(request, baseURL!, "标签身份验收")
  const first = seedQuiz(info, id)
  const second = seedQuiz(info, id)
  seedRows(info, "UPDATE forge_quiz_sessions SET title = ?, questions_json = replace(questions_json, ?, ?) WHERE id = ?",
    ["第二份测验", "哪种条件有助于买家比价？", "第二份测验的独立题干", second])
  const exam = seedExam(info, id)
  const imported = await request.post(`${path}/forge/mistakes/import-exam`, {
    headers, data: { asset_id: exam, revision: 1, question_ids: ["q1-1"] },
  })
  expect(imported.ok()).toBeTruthy()
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "标签身份验收", exact: true }).click()
  await page.getByRole("button", { name: "错题本", exact: true }).click()
  await page.getByRole("button", { name: /验收样卷 · 第 1 题/ }).click()
  await expect(page.getByRole("tab", { name: "错题本", exact: true })).toBeVisible()
  await expect(page.getByRole("tab", { name: "验收样卷", exact: true })).toBeVisible()
  await page.getByRole("button", { name: "关闭 验收样卷", exact: true }).click()
  await expect(page.getByTestId("forge-mistakes-view")).toBeVisible()
  seedRows(info, "UPDATE forge_assets SET revision = 2 WHERE id = ?", [exam])
  await page.getByRole("button", { name: /验收样卷 · 第 1 题/ }).click()
  await expect(page.getByRole("alert")).toContainText("本题卡保留的是第 1 版")
  await expect(page.getByRole("tab", { name: "验收样卷", exact: true })).toHaveCount(0)
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("checkbox", { name: "已生成内容用新标签页打开" }).check()
  await page.getByRole("button", { name: "关闭设置" }).click()
  await page.locator(`[data-forge-feed-id="${first}"]`).click()
  await expect(page.getByRole("tab", { name: "即时验收测验", exact: true })).toBeVisible()
  await page.locator(`[data-forge-feed-id="${second}"]`).click()
  await expect(page.getByRole("tab", { name: "第二份测验", exact: true })).toBeVisible()
  await expect(page.getByRole("tabpanel").getByText("第二份测验的独立题干")).toBeVisible()
  const firstTab = page.getByRole("tab", { name: "即时验收测验", exact: true })
  await firstTab.click()
  await expect(page.getByRole("tabpanel").getByText("哪种条件有助于买家比价？")).toBeVisible()
  await firstTab.dblclick()
  await page.reload()
  await expect(page.getByRole("tab", { name: "即时验收测验", exact: true })).toBeVisible()
  await expect(page.getByRole("tabpanel").getByText("哪种条件有助于买家比价？")).toBeVisible()
  await expect(page.getByRole("tab", { name: "第二份测验", exact: true })).toHaveCount(0)
})

test("刷新配音列表后原厂商失效，需要手动选择替代语音", async ({ page, request, baseURL }) => {
  await createCourse(request, baseURL!, "配音厂商隔离")
  const models = ["原语音", "替代语音"].map(name => ({
    key: name, provider_id: randomUUID(), provider_name: name + "厂商", engine: "openai_compat",
    model_id: "fixture-tts", display_name: name, speed_min: 0.5, speed_max: 2,
    voices: [{ id: "fixture", label: "合成音色" }],
  }))
  await page.route("**/api/v1/forge/tts/options*", route => {
    const current = route.request().url().includes("refresh=") ? models.slice(1) : models
    return route.fulfill({ json: { default_key: current[0].key, models: current } })
  })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "配音厂商隔离", exact: true }).click()
  await page.locator(".sn-home-tools summary").click()
  await page.locator('[data-studio-item-id="audio"]').click()
  const panel = page.getByTestId("audio-tts-panel")
  const trigger = panel.getByTestId("audio-tts-model-select")
  await expect(trigger).toContainText("原语音")
  await trigger.click()
  await panel.getByRole("button", { name: "刷新可用语音模型列表" }).click()
  await expect(trigger).toContainText("重新选择")
  await page.locator(".sn-custom-options > summary:visible").click()
  await expect(page.getByTestId("audio-preview-host-btn")).toBeDisabled()
  if (await trigger.getAttribute("aria-expanded") !== "true") await trigger.click()
  await panel.getByRole("option", { name: /替代语音/ }).click()
  await expect(trigger).toContainText("替代语音")
  await expect(page.getByTestId("audio-preview-host-btn")).toBeEnabled()
})

for (const kind of ["quiz", "exam"] as const) {
  test(`深度审题任务锁定提交时显示的接收方 · ${kind}`, async ({ page, request, baseURL }) => {
    const title = `审题接收方 ${kind}`
    const { path } = await createCourse(request, baseURL!, title)
    const models = ["命题", "审题"].map(name => {
      const id = randomUUID()
      return {
        key: `hub:${id}:fixture`, provider_kind: "hub", provider_id: id, provider_name: name + "厂商",
        model_id: "fixture", display_name: name + "模型", reasoning_efforts: [],
      }
    })
    const useSlot = kind === "quiz"
    const expected = models[useSlot ? 1 : 0]
    await page.route("**/api/v1/forge/models*", route => route.fulfill({ json: {
      available: true, default_key: models[0].key, models,
      critic_slot_key: useSlot ? models[1].key : null,
      critic_slot_label: useSlot ? "审题厂商 · 审题模型" : null,
    } }))
    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title, exact: true }).click()
    await page.locator(`[data-studio-item-id="${kind === "quiz" ? "quiz" : "exam-paper"}"]`).click()
    const view = page.getByTestId(`forge-${kind}-view`)
    await expect(view.getByTestId("forge-model-trigger")).toContainText("命题厂商")
    await view.locator(".sn-custom-options > summary").click()
    await view.getByTestId(`${kind}-free-gen-toggle`).getByRole("checkbox").check()
    await view.getByTestId(`${kind}-quality-deep`).click()
    await expect(view.getByTestId(`${kind}-critic-model-select`))
      .toContainText(useSlot ? "审题厂商" : "复用当前命题模型")
    const [submission] = await Promise.all([
      page.waitForRequest(r => r.method() === "POST" && r.url().endsWith(`${path}/forge/jobs`)),
      view.getByTestId(`${kind}-generate-btn`).click(),
    ])
    expect(submission.postDataJSON().payload).toMatchObject({
      quality_mode: "deep", provider_id: models[0].provider_id,
      critic_provider_kind: "hub", critic_provider_id: expected.provider_id, critic_model: "fixture",
    })
  })
}

test("教材原厂商失效时不能自动改用同名模型，手动改选后才提交新厂商", async ({ page, request, baseURL }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "教材模型隔离")
  const bookId = randomUUID()
  const previous = { provider_kind: "hub", provider_id: randomUUID(), model: "same-name" }
  const next = { ...previous, provider_id: randomUUID() }
  seedRows(info, `INSERT INTO forge_books (id, notebook_id, title, config_json, created_at, updated_at)
    VALUES (?, ?, '合成教材', ?, datetime('now'), datetime('now'))`, [bookId, id, JSON.stringify(previous)])
  seedRows(info, `INSERT INTO forge_book_chapters
    (id, book_id, notebook_id, chapter_index, title, created_at, updated_at)
    VALUES (?, ?, ?, 1, '第一章', datetime('now'), datetime('now'))`, [randomUUID(), bookId, id])
  // Only the catalogue is synthetic. Neither provider exists in the sandbox, so both attempts must fail locally.
  await page.route("**/api/v1/forge/models*", route => route.fulfill({ json: {
    available: true, default_key: "replacement", models: [{
      key: "replacement", provider_kind: next.provider_kind, provider_id: next.provider_id,
      provider_name: "替代厂商", model_id: next.model, display_name: "同名模型", reasoning_efforts: [],
    }],
  } }))
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "教材模型隔离", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${bookId}"]`).click()
  const trigger = page.getByTestId("forge-model-trigger").filter({ visible: true })
  await expect(trigger).toBeVisible()
  const suggest = async (expected: typeof previous) => {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`${path}/forge/books/${bookId}/outline/suggest-chapters`)),
      page.getByTestId("book-outline-suggest-row-0").click(),
    ])
    expect(response.request().postDataJSON()).toMatchObject(expected)
    expect(response.status()).toBe(503)
  }
  await suggest(previous)
  await expect(trigger).toContainText("重新选择")
  await trigger.click()
  await page.getByRole("option", { name: /同名模型/ }).click()
  await expect(trigger).toContainText("替代厂商")
  await suggest(next)
})

const withRefineModel = testWithMockChat("本机微调回归", ["合成响应，仅验证任务提交。"])

withRefineModel("从成果重新打开交互网页后，微调沿用各自的自动体检设置", async ({ page, request, baseURL, upstream }, info) => {
  expect(upstream.requests).toHaveLength(0)
  const { id, path } = await createCourse(request, baseURL!, "交互网页体检设置")
  const cases = [
    { title: "关闭体检", config: { auto_verify: false }, expected: false },
    { title: "开启体检", config: { auto_verify: true }, expected: true },
    { title: "旧版网页", config: {}, expected: true },
  ].map(item => ({ ...item, assetId: randomUUID() }))
  for (const item of cases) {
    const html = `<!doctype html><html><body><h1>${item.title}</h1></body></html>`
    seedRows(info, `INSERT INTO forge_html_artifacts
      (id, notebook_id, title, page_type, depth, prompt, source_ids_json, conversation_ids_json,
       config_json, current_revision, current_html, meta_json, verification_json, created_at, updated_at)
      VALUES (?, ?, ?, 'auto', 'detailed', '', '[]', '[]', ?, 1, ?, '{}', '{}', datetime('now'), datetime('now'))`,
    [item.assetId, id, item.title, JSON.stringify(item.config), html])
    seedRows(info, `INSERT INTO forge_html_versions
      (id, artifact_id, notebook_id, revision, instruction, html_content, provider, model, verification_json, created_at)
      VALUES (?, ?, ?, 1, '初始生成', ?, 'Test', 'fixture', '{}', datetime('now'))`,
    [randomUUID(), item.assetId, id, html])
  }
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "交互网页体检设置", exact: true }).click()
  for (const item of cases) {
    await page.locator(`[data-forge-feed-id="${item.assetId}"]`).click()
    const reader = page.getByTestId("interactive-html-view").filter({ visible: true })
    await expect(reader.frameLocator("iframe").getByRole("heading")).toHaveText(item.title)
    await reader.getByTestId("html-refine-input").fill("调整标题")
    const [attempt] = await Promise.all([
      page.waitForRequest(req => req.method() === "POST" && req.url().endsWith(`${path}/forge/jobs`)),
      reader.getByTestId("html-refine-submit").click(),
    ])
    expect(attempt.postDataJSON()).toMatchObject({
      kind: "interactive_html_refine", payload: { asset_id: item.assetId, auto_verify: item.expected, model: "mock-v4-chat", provider_id: expect.any(String) },
    })
  }
})

test("个性化分别保存两种测验的默认题量并在新建和恢复默认时应用", async ({ page, request, baseURL }, info) => {
  const { headers } = await createCourse(request, baseURL!, "默认题量验收")
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "默认题量验收", exact: true }).click()
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", { name: "个性化", exact: true }).click()
  const instantDefault = page.getByRole("spinbutton", { name: "即时刷题默认单选题", exact: true })
  const mockDefault = page.getByRole("spinbutton", { name: "模拟小测默认单选题", exact: true })
  await expect(instantDefault).toHaveValue("4")
  await expect(instantDefault).toHaveAttribute("max", "100")
  await expect(mockDefault).toHaveAttribute("max", "20")
  await instantDefault.fill("8")
  await mockDefault.fill("6")
  await page.getByRole("button",{name:"保存学习偏好"}).click()
  await expect(page.locator(".sn-learning [role=status]")).toHaveText("已保存")
  await page.locator(".sn-learning").screenshot({path:info.outputPath("quiz-defaults-settings.png")})
  expect((await instantDefault.boundingBox())?.y).toBeLessThan((await mockDefault.boundingBox())!.y)
  await page.getByRole("button", { name: "关闭设置" }).click()
  const openBuilder = () => page.locator('[data-studio-item-id="quiz"]').click()
  await openBuilder()
  const view = page.getByTestId("forge-quiz-view")
  const singleChoice = view.getByRole("spinbutton", { name: "单选题", exact: true })
  await expect(singleChoice).toHaveValue("8")
  await view.getByRole("button", { name: "全部归零", exact: true }).click()
  await expect(singleChoice).toHaveValue("0")
  await view.getByRole("button", { name: "模拟小测", exact: true }).click()
  await expect(singleChoice).toHaveValue("6")
  await singleChoice.fill("3")
  await view.getByRole("button", { name: "恢复默认", exact: true }).click()
  await expect(singleChoice).toHaveValue("6")
  await view.getByRole("button", { name: /即时刷题/ }).click()
  await expect(singleChoice).toHaveValue("0")
  await view.getByRole("button", { name: "恢复默认", exact: true }).click()
  await expect(singleChoice).toHaveValue("8")
  await page.reload()
  await openBuilder()
  await expect(singleChoice).toHaveValue("8")

  const settings = await (await request.get("/api/v1/settings/learning")).json()
  expect(settings.forge_quiz_defaults).toMatchObject({ instant: { single_choice: 8 }, mock: { single_choice: 6 } })
  const invalid = await request.put("/api/v1/settings/learning", {
    headers, data: { ...settings, forge_quiz_defaults: { ...settings.forge_quiz_defaults, mock: { single_choice: 21 } } },
  })
  expect(invalid.status()).toBe(422)
})

test("保存笔记弹窗只由关闭按钮退出并且同一次确认只写入一次", async ({ page, request, baseURL }) => {
  const { headers, path } = await createCourse(request, baseURL!, "笔记保存验收")
  const conversation = await request.post(`${path}/conversations`, {
    headers, data: { title: "对话笔记验收" },
  })
  expect(conversation.status()).toBe(201)
  const { id } = await conversation.json()
  await page.route(`**${path}/conversations/${id}/messages`, (route) => route.fulfill({
    json: [{
      id: "test-reply", conversation_id: id, position: 1, role: "assistant",
      content_json: { text: "验收用的答复正文" }, created_at: new Date().toISOString(), status: "complete",
    }],
  }))
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "笔记保存验收", exact: true }).click()
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.getByTestId("left-conversations-drawer").getByRole("button", { name: /^对话笔记验收/ }).click()
  const launch = page.getByRole("button", { name: "保存到笔记" })
  await launch.click()
  const dialog = page.getByRole("dialog", { name: "保存到本课程笔记" })
  const title = dialog.getByRole("textbox")
  await title.fill("从对话保存")
  await page.mouse.click(1, 1)
  await expect(dialog).toBeVisible()
  await title.press("Escape")
  await title.press("Enter")
  await expect(title).toHaveValue("从对话保存")
  expect(await (await request.get(`${path}/notes`)).json()).toHaveLength(0)
  await dialog.getByRole("button", { name: "确认保存" }).click()
  await expect(dialog.getByRole("status")).toHaveText("已保存")
  await expect(dialog.getByRole("button", { name: "确认保存" })).toBeDisabled()
  await dialog.getByRole("button", { name: "关闭对话框" }).press("Enter")
  await expect(dialog).toBeHidden()
  await expect(launch).toBeFocused()
  await launch.click()
  await dialog.getByRole("radio", { name: "追加到已有笔记" }).click()
  await dialog.getByRole("button", { name: "确认保存" }).click()
  await expect(dialog.getByRole("status")).toHaveText("已保存")
  const notes = await (await request.get(`${path}/notes`)).json()
  expect(notes).toHaveLength(1)
  expect(notes[0].markdown).toBe("验收用的答复正文\n\n---\n\n验收用的答复正文")
})

test("错题草稿清空后切换页面仍可撤销，服务器只在保存时清空", async ({ page, request, baseURL }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "错题草稿验收")
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, user_note, created_at, updated_at)
    VALUES (?, ?, ?, 'fill_blank', '计算验收题', '已经保存的笔记', datetime('now'), datetime('now'))`,
  ["a4247627-c710-45f6-9365-809e807582c1", id, "draft-fixture"])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "错题草稿验收", exact: true }).click()
  const entry = page.getByRole("button", { name: "错题本", exact: true })
  await entry.click()
  const note = page.getByPlaceholder("补充你的错因笔记或易错提醒…")
  await expect(note).toHaveValue("已经保存的笔记")
  await note.press("Control+a")
  await note.press("Backspace")
  await expect(page.getByText("未保存", { exact: true })).toBeVisible()
  expect((await (await request.get(`${path}/forge/mistakes`)).json())[0].user_note).toBe("已经保存的笔记")
  await page.getByRole("button", { name: "关闭 错题本", exact: true }).click()
  await entry.click()
  await expect(note).toHaveValue("")
  await page.getByRole("button", { name: "撤销改动" }).click()
  await expect(note).toHaveValue("已经保存的笔记")
  await note.fill("")
  page.once("dialog", (dialog) => dialog.accept())
  await page.getByRole("button", { name: "保存", exact: true }).click()
  await expect.poll(async () => (await (await request.get(`${path}/forge/mistakes`)).json())[0].user_note).toBe("")
  await page.reload()
  await entry.click()
  await expect(note).toHaveValue("")
})

test("错题选项用浅底和状态文字区分正确、曾选错与普通选项", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "选项配色验收")
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, options_json, answer_json, wrong_count,
    wrong_option_counts_json, created_at, updated_at)
    VALUES (?, ?, 'color-fixture', 'single_choice', '选项配色样题', ?, '"B"', 2, '{"0":2}', datetime('now'), datetime('now'))`,
  ["27376e6e-84a3-44c8-8d92-c93786917a9b", id, JSON.stringify(["A. 偏大", "B. 合适", "C. 偏小"])])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "选项配色验收", exact: true }).click()
  await page.getByRole("button", { name: "错题本", exact: true }).click()
  const card = page.locator("[data-testid^=mistake-card-]")
  await expect(card.locator(".is-correct").getByText("正确答案", { exact: true })).toBeVisible()
  await expect(card.locator(".is-wrong").getByText("曾选错", { exact: true })).toBeVisible()
  await expect(card.locator(".is-wrong [aria-label='误选 2 次']")).toHaveText("2")
  await expect(card.locator(".sn-mistake-option.is-correct")).toHaveCSS("border-top-color", "rgb(198, 225, 206)")
  await expect(card.locator(".sn-mistake-option.is-wrong")).toHaveCSS("background-color", "rgb(252, 243, 244)")
  await page.screenshot({ path: info.outputPath("options-light.png"), animations: "disabled" })
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("button", { name: "深色", exact: true }).click()
  await page.getByRole("button", { name: "关闭设置" }).click()
  await expect(card.locator(".sn-mistake-option.is-correct")).toHaveCSS("background-color", "rgb(27, 53, 44)")
  await page.screenshot({ path: info.outputPath("options-dark.png"), animations: "disabled" })
})

test("试卷主操作和测验模式在可用宽度内成组排版", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "工具条验收")
  const examId = seedExam(info, id)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "工具条验收", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${examId}"]`).click()
  const row = page.locator(".sn-forge-paper-ops")
  const ops = [page.getByTestId("exam-view-mode-toggle"), page.getByTestId("exam-pdf-mode-select"),
    page.getByTestId("exam-preview-whitespace-select"), page.getByTestId("exam-download-pdf-btn"),
    row.getByText("更多", { exact: true })]
  const centers = await Promise.all(ops.map(async (op) => {
    const bbox = (await op.boundingBox())!
    return bbox.y + bbox.height / 2
  }))
  await page.screenshot({ path: info.outputPath("exam-1440.png"), animations: "disabled" })
  expect(Math.max(...centers) - Math.min(...centers)).toBeLessThan(3)
  await row.getByText("更多", { exact: true }).click()
  await expect(row.getByTestId("exam-print-pdf-btn")).toBeVisible()
  await expect(row.getByRole("button", { name: "加入来源", exact: true })).toBeVisible()
  page.once("dialog", (dialog) => dialog.dismiss())
  await row.getByRole("button", { name: "删除试卷" }).click()
  await expect(page.getByTestId("exam-download-pdf-btn")).toBeVisible()
  await row.getByText("更多", { exact: true }).press("Escape")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  const zoom = page.getByRole("spinbutton", { name: "界面缩放百分比", exact: true })
  await zoom.fill("125")
  await zoom.press("Enter")
  await page.getByRole("button", { name: "关闭设置" }).click()
  await page.setViewportSize({ width: 1024, height: 900 })
  expect(await row.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThan(3)
  await page.screenshot({ path: info.outputPath("exam-1024-125.png"), animations: "disabled" })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("button", { name: "重置 100%", exact: true }).click()
  await page.getByRole("button", { name: "关闭设置" }).click()
  await page.locator('[data-studio-item-id="quiz"]').click()
  const segments = page.locator(".sn-quiz-mode-segments button")
  await expect(segments).toHaveCount(3)
  await expect(segments.first()).toBeVisible()
  const positions = await segments.evaluateAll((buttons) => buttons.map((button) => button.getBoundingClientRect().top))
  expect(positions).toHaveLength(3)
  expect(new Set(positions).size).toBe(1)
  await page.setViewportSize({ width: 390, height: 820 })
  const mode = page.getByRole("combobox", { name: "刷题模式" })
  await expect(mode).toBeVisible()
  await mode.click()
  await page.getByRole("option", { name: /模拟小测/ }).click()
  await expect(mode).toContainText("模拟小测")
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await page.screenshot({ path: info.outputPath("quiz-390.png"), animations: "disabled" })
})

test("PDF 选题入口默认有主题底，开启后显示选题数量", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "PDF 选题入口验收")
  const examId = seedExam(info, id)
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "PDF 选题入口验收", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${examId}"]`).click()
  await page.getByTestId("exam-view-pdf-btn").click()
  const select = page.getByTestId("exam-pdf-select-questions")
  await expect(select).toBeVisible()
  await expect(select).toHaveAttribute("aria-pressed", "false")
  await expect(select).toHaveClass(/sn-exam-pdf-select-button/)
  await select.press("Enter")
  const selection = page.getByRole("region", { name: "PDF 选题" })
  await selection.getByText("按题号勾选").click()
  await selection.getByRole("checkbox", { name: /^勾选第 1 题/ }).check({ timeout: 12_000 })
  await expect(select).toHaveText("选择题目 · 1")
  await expect(select).toHaveAttribute("aria-pressed", "true")
  await select.click()
  await expect(selection).toBeHidden()
})

test("课程检查反映实际来源和模型状态并跳到模型设置", async ({ page, request, baseURL }) => {
  await createCourse(request, baseURL!, "课程检查验收")
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "课程检查验收", exact: true }).click()
  await page.getByRole("button", { name: "课程检查", exact: true }).click()
  const check = page.getByRole("article", { name: "课程检查" })
  await expect(check.getByText("还没有课程来源")).toBeVisible()
  await expect(check.getByText("尚未配置对话模型")).toBeVisible()
  await check.getByRole("button", { name: "检查模型设置" }).click()
  await expect(page.getByRole("tab", { name: "模型与厂商", exact: true })).toHaveAttribute("aria-selected", "true")
})

test("笔记实时排版与来源编辑器一致并能通过快捷键保存 Markdown", async ({ page, request, baseURL }, info) => {
  const { headers, path } = await createCourse(request, baseURL!, "共享笔记编辑验收")
  const markdown = "# 期末复习\n\n**重要**与公式 $x^2$。\n\n| 项目 | 数值 |\n|---|---|\n| 合计 | 20 |\n\n正文末尾"
  expect((await request.post(`${path}/notes`, { headers, data: { title: "Markdown 笔记", markdown } })).status()).toBe(201)
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "共享笔记编辑验收", exact: true }).click()
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  const editor = page.getByTestId("note-markdown-editor")
  const text = editor.locator(".cm-content")
  await expect(editor.locator(".sn-cm-rendered-formula .katex")).toHaveCount(1)
  await expect(editor.locator(".sn-cm-rendered-block table")).toBeVisible()
  await page.screenshot({ path: info.outputPath("notes-live.png"), animations: "disabled" })
  await text.press("Control+End")
  await page.keyboard.insertText("与中文")
  await editor.getByRole("button", { name: "Markdown 源码", exact: true }).click()
  await expect(text).toContainText("**重要**")
  await editor.getByRole("button", { name: "实时排版", exact: true }).click()
  await text.press("Control+z")
  await expect(text).not.toContainText("与中文")
  await text.press("Control+y")
  await text.press("Control+s")
  await expect.poll(async () => (await (await request.get(`${path}/notes`)).json())[0].markdown).toBe(markdown + "与中文")
  await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  await text.press("Control+End")
  await page.keyboard.insertText("未保存")
  await expect(text).toContainText("未保存")
  page.once("dialog", (dialog) => dialog.dismiss())
  await page.getByRole("button", { name: "关闭 笔记", exact: true }).click()
  await expect(text).toBeVisible()
  await expect(text).toContainText("未保存")
})

test("从 Forge 成果菜单重命名试卷并保留版本与下载", async ({ page, request, baseURL }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "Forge 改名验收")
  const examId = seedExam(info, id)
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "Forge 改名验收", exact: true }).click()
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("checkbox", { name: "已生成内容用新标签页打开" }).check()
  await page.getByRole("button", { name: "关闭设置" }).click()
  const entry = page.locator(`[data-forge-feed-id="${examId}"]`)
  await entry.click()
  await entry.press("Shift+F10")
  await page.getByRole("menuitem", { name: "重命名" }).click()
  const rename = page.getByRole("dialog", { name: "重命名成果" })
  await expect(rename.getByRole("textbox")).toHaveValue("验收样卷")
  await rename.getByRole("textbox").fill("新复习卷")
  await rename.getByRole("button", { name: "保存", exact: true }).click()
  await expect(entry).toContainText("新复习卷")
  await expect(page.getByRole("tab", { name: "新复习卷", exact: true })).toBeVisible()
  const assets = await (await request.get(`${path}/forge/exams`)).json()
  expect(assets.find((asset: { id: string }) => asset.id === examId)).toMatchObject({ title: "新复习卷", revision: 1 })
  const downloadPromise = page.waitForEvent("download")
  await page.getByTestId("exam-download-pdf-btn").click()
  expect((await downloadPromise).suggestedFilename()).toContain("新复习卷")
})

const withIncompleteExam = testWithMockChat("试卷完整性验收", [], attempt => ({
  chunks: [attempt === 2
    ? "# 练习\n\n## 一、简答题\n\n1. 什么是供给？\n\n## 参考答案\n\n1. 答案：在一定价格下愿意并能够出售的数量。"
    : "# 练习\n\n## 一、简答题\n\n1. 未完成的题目"],
  finishReason: "stop",
}))

withIncompleteExam("缺答案试卷不入库，重试后微调失败保留原卷", async ({ page, request, baseURL, upstream }) => {
  const { path } = await createCourse(request, baseURL!, "试卷完整性验收")
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "试卷完整性验收", exact: true }).click()
  await page.locator('[data-studio-item-id="exam-paper"]').click()
  const view = page.getByTestId("forge-exam-view")
  await view.locator(".sn-custom-options > summary").click()
  await view.getByTestId("exam-free-gen-toggle").getByRole("checkbox").check()
  await view.getByTestId("exam-quality-fast").click()
  await view.getByTestId("exam-generate-btn").click()
  const tools = page.getByRole("button", { name: "工具与成果", exact: true })
  if (await tools.isVisible()) await tools.click()
  const failed = page.locator(".sn-forge-job-card.is-failed")
  await expect(failed).toContainText("参考答案")
  const papers = async () => (await request.get(path + "/forge/exams")).json()
  expect(await papers()).toEqual([])
  await failed.getByRole("button", { name: "重试" }).click()
  await expect.poll(async () => (await papers()).length).toBe(1)
  const [paper] = await papers()
  await page.locator('[data-forge-feed-id="' + paper.id + '"]').click()
  await expect(page.getByTestId("exam-paper-sheet")).toContainText("什么是供给")
  await page.getByTestId("exam-refine-input").fill("为这份卷子换一个例子")
  await page.getByTestId("exam-refine-btn").click()
  await expect(failed).toContainText("参考答案")
  expect(upstream.requests).toHaveLength(3)
  expect(await papers()).toEqual([paper])
})

const withSlowExam = testWithMockChat("合成慢速试卷", [], attempt => ({
  chunks: attempt === 2 ? Array(400).fill("慢") : ["# 模拟试卷\n\n## 一、简答题\n\n1. 合成题目\n\n## 参考答案\n\n1. 合成答案"],
  finishReason: "stop",
}))

withSlowExam("批量试卷生成中首套已显示，取消后可从第二套继续", async ({ page, request, baseURL, upstream }) => {
  const { path } = await createCourse(request, baseURL!, "套卷取消验收")
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "套卷取消验收", exact: true }).click()
  await page.locator('[data-studio-item-id="exam-paper"]').click()
  const view = page.getByTestId("forge-exam-view")
  await view.locator(".sn-custom-options > summary").click()
  await view.getByTestId("exam-free-gen-toggle").getByRole("checkbox").check()
  await view.getByTestId("exam-quality-fast").click()
  const count = view.getByTestId("exam-paper-count-input")
  await count.fill("2")
  await count.press("Tab")
  await view.getByTestId("exam-generate-btn").click()
  const tools = page.getByRole("button", { name: "工具与成果", exact: true })
  if (await tools.isVisible()) await tools.click()
  await expect.poll(() => upstream.requests.length).toBe(2)
  const papers = async () => (await request.get(path + "/forge/exams")).json()
  const [first] = await papers()
  await expect(page.locator(`[data-forge-feed-id="${first.id}"]`)).toBeVisible()
  const job = page.locator(".sn-forge-job-card")
  await job.getByRole("button", { name: "取消" }).click()
  await expect(job).toContainText("已保存 1 套")
  await job.getByRole("button", { name: "重试" }).click()
  await expect.poll(async () => (await papers()).length).toBe(2)
  expect(upstream.requests).toHaveLength(3)
  expect((await papers()).map((p: { id: string }) => p.id)).toContain(first.id)
})

const withInterruptedExam = testWithMockChat("合成批量试卷", [], attempt => ({
  chunks: attempt === 2
    ? ["中断的第二套"]
    : [`# 练习\n\n## 一、单项选择题\n\n1. 第 ${attempt} 题，哪个值最大？\n\nA. 1\n\nB. 2\n\n## 参考答案\n\n1. 答案：B`],
  finishReason: attempt === 2 ? "length" : "stop",
}))

withInterruptedExam("批量试卷第二套中断后可见首套，重试只补第二套", async ({ page, request, baseURL, upstream }, info) => {
  const { path } = await createCourse(request, baseURL!, "套卷重试验收")
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "套卷重试验收", exact: true }).click()
  await page.locator('[data-studio-item-id="exam-paper"]').click()
  const view = page.getByTestId("forge-exam-view")
  await view.locator(".sn-custom-options > summary").click()
  await view.getByTestId("exam-free-gen-toggle").getByRole("checkbox").check()
  await view.getByTestId("exam-quality-fast").click()
  const count = view.getByTestId("exam-paper-count-input")
  await count.fill("2")
  await count.press("Tab")
  await view.getByTestId("exam-generate-btn").click()
  const tools = page.getByRole("button", { name: "工具与成果", exact: true })
  if (await tools.isVisible()) await tools.click()
  const failed = page.locator(".sn-forge-job-card").filter({ hasText: "已保存 1 套" })
  await expect(failed).toBeVisible({ timeout: 10000 })
  const papers = async () => (await request.get(path + "/forge/exams")).json()
  const [first] = await papers()
  expect(first.config.batch_index).toBe(1)
  await expect(page.locator(`[data-forge-feed-id="${first.id}"]`)).toBeVisible()
  await page.screenshot({ path: info.outputPath("exam-partial.png"), animations: "disabled" })
  await failed.getByRole("button", { name: "重试" }).click()
  await expect.poll(async () => (await papers()).length).toBe(2)
  const saved = await papers()
  expect(saved.map((p: { config: { batch_index: number } }) => p.config.batch_index).sort()).toEqual([1, 2])
  expect(saved.find((p: { id: string }) => p.id === first.id).content_markdown).toBe(first.content_markdown)
  expect(upstream.requests).toHaveLength(3)
  const second = saved.find((p: { id: string }) => p.id !== first.id)
  await page.locator(`[data-forge-feed-id="${second.id}"]`).click()
  await expect(page.getByTestId("exam-paper-sheet")).toContainText("第 3 题")
})

function seedRefineAsset(info: TestInfo, id: string, kind: string) {
  const asset = kind === "试卷" ? seedExam(info, id) : randomUUID()
  if (kind === "报告" || kind === "导图") {
    seedRows(info, `INSERT INTO forge_assets
      (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
      VALUES (?, ?, ?, '合成成果', ?, datetime('now'), datetime('now'))`,
    [asset, id, kind === "报告" ? "report" : "mindmap", "# 主题\n## 例题\n- 讲解"])
  } else if (kind === "交互网页") {
    const html = "<!doctype html><html><body><h1>标题</h1></body></html>"
    seedRows(info, `INSERT INTO forge_html_artifacts
      (id, notebook_id, title, page_type, depth, prompt, source_ids_json, conversation_ids_json,
       config_json, current_revision, current_html, meta_json, verification_json, created_at, updated_at)
      VALUES (?, ?, '网页', 'auto', 'detailed', '', '[]', '[]', '{"auto_verify":false}', 1, ?, '{}', '{}', datetime('now'), datetime('now'))`,
    [asset, id, html])
    seedRows(info, `INSERT INTO forge_html_versions
      (id, artifact_id, notebook_id, revision, instruction, html_content, provider, model, verification_json, created_at)
      VALUES (?, ?, ?, 1, '初始生成', ?, 'Test', 'fixture', '{}', datetime('now'))`,
    [randomUUID(), asset, id, html])
  } else if (kind !== "试卷") {
    const slides = [1, 2, 3, 4].map(index => ({ index, title: "第" + index + "页", layout: "content_bullets" }))
    seedRows(info, `INSERT INTO forge_presentations
      (id, notebook_id, title, config_json, slides_json, slide_count, created_at, updated_at)
      VALUES (?, ?, '合成课件', ?, ?, 4, datetime('now'), datetime('now'))`,
    [asset, id, JSON.stringify(kind === "大纲" ? { output_mode: "outline_only" } : {}), JSON.stringify(slides)])
  }
  return asset
}

for (const kind of ["试卷", "大纲", "幻灯片", "交互网页", "报告", "导图"]) {
  withRefineModel(`${kind}微调缺少模型时回车不提交，恢复后能重选`, async ({ page, request, baseURL, upstream }, info) => {
    const title = kind + "模型不可用验收"
    const { id, path } = await createCourse(request, baseURL!, title)
    const asset = seedRefineAsset(info, id, kind)
    await page.route("**/api/v1/forge/models*", route => route.fulfill({ status: 503, json: { detail: "合成目录故障" } }))
    const submissions: string[] = []
    await page.route("**" + path + "/forge/**", route => {
      if (route.request().method() !== "POST") return route.continue()
      submissions.push(route.request().url())
      return route.fulfill({ status: 409, json: { detail: "意外提交" } })
    })
    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title, exact: true }).click()
    await page.locator(`[data-forge-feed-id="${asset}"]`).click()
    const input = page.locator(".sn-forge-refine-input-row input:visible, [data-testid=html-refine-input]:visible")
    const submit = input.locator("..").getByRole("button")
    await input.fill("保留这条微调指令")
    await input.press("Enter")
    await expect.soft(submit).toBeDisabled({ timeout: 1200 })
    if (kind === "大纲") await expect.soft(page.getByTestId("ppt-outline-convert-btn")).toBeDisabled({ timeout: 1200 })
    expect(submissions).toHaveLength(0)
    await expect(input).toHaveValue("保留这条微调指令")
    await page.unroute("**/api/v1/forge/models*")
    await page.getByRole("button", { name: "刷新", exact: true }).and(page.getByTitle("重新检测模型列表")).click()
    const trigger = page.getByTestId("forge-model-trigger").filter({ visible: true })
    await expect(trigger).toContainText("本机微调回归")
    await trigger.click()
    const option = page.getByRole("option", { name: /本机微调回归/ })
    await expect(option).toBeInViewport({ ratio: 0.9 })
    if (kind === "交互网页" || kind === "导图") {
      await page.screenshot({ path: info.outputPath("picker.png") })
      await page.setViewportSize({ width: 390, height: 844 })
      await expect(option).toBeInViewport({ ratio: 0.9 })
      await option.click({ trial: true })
      await page.screenshot({ path: info.outputPath("picker-narrow.png"), animations: "disabled" })
    }
    await option.click()
    await expect(submit).toBeEnabled()
    await expect(input).toHaveValue("保留这条微调指令")
    expect(submissions).toHaveLength(0)
    expect(upstream.requests).toHaveLength(0)
  })
}

for (const kind of ["试卷", "大纲", "幻灯片", "交互网页"]) {
  withRefineModel(`${kind}微调时选字不提交，先前请求不清空下一条指令`, async ({ page, request, baseURL, upstream }, info) => {
    const title = kind + "微调输入验收"
    const { id, path } = await createCourse(request, baseURL!, title)
    const asset = seedRefineAsset(info, id, kind)
    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title, exact: true }).click()
    await page.locator(`[data-forge-feed-id="${asset}"]`).click()
    const input = page.locator(".sn-forge-refine-input-row input:visible, [data-testid=html-refine-input]:visible")
    await expect(input).toBeVisible()
    const endpoint = path + "/forge/jobs"
    const submissions: unknown[] = []
    let release!: () => void
    const gate = new Promise<void>(resolve => { release = resolve })
    await page.route("**" + endpoint, async route => {
      if (route.request().method() !== "POST") return route.continue()
      submissions.push(route.request().postDataJSON())
      await gate
      await route.continue()
    })
    const response = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(endpoint))
    try {
      await input.fill("选字中")
      const defaultAllowed = await input.evaluate(node => node.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true }),
      ))
      expect.soft(defaultAllowed).toBe(true)
      await input.fill("精简第一段")
      await input.press("Enter")
      await expect.poll(() => submissions.length).toBe(1)
      await input.fill("保留这条新指令")
      await input.press("Enter")
      expect(upstream.requests).toHaveLength(0)
    } finally {
      release()
    }
    const accepted = await response
    expect(accepted.ok(), await accepted.text()).toBeTruthy()
    const submit = input.locator("..").getByRole("button")
    await expect.poll(async () => await submit.isEnabled() || (await input.inputValue()) === "").toBe(true)
    expect(await input.inputValue()).toBe("保留这条新指令")
    await expect(submit).toBeEnabled()
    expect(submissions).toEqual([expect.objectContaining({
      payload: expect.objectContaining({ asset_id: asset, instruction: "精简第一段", base_revision: 1 }),
    })])
  })
}

for (const audio of [true, false]) {
  const kind = audio ? "音频" : "PPT"
  withRefineModel(kind + "草稿预览迟到不能覆盖手改，目录故障与恢复保留草稿", async ({ page, request, baseURL, upstream }) => {
    const title = kind + "草稿边界"
    const { path } = await createCourse(request, baseURL!, title)
    const endpoint = path + (audio ? "/forge/audio-overviews/script" : "/forge/presentations/outline")
    if (audio) {
      await page.route("**/api/v1/forge/tts/options*", route => route.fulfill({ json: {
        default_key: "local", models: [{
          key: "local", engine: "openai", provider_id: "local", provider_name: "合成配音",
          model_id: "speech-test", display_name: "本机测试", is_default: true, speed_min: 0.5, speed_max: 2,
          voices: [{ id: "v", label: "合成音色", gender: "female", lang: "zh" }],
        }],
      } }))
    }
    let previews = 0
    const unexpected: string[] = []
    let release!: () => void
    const pending = () => new Promise<void>(resolve => { release = resolve })
    await page.route("**" + path + "/forge/**", async route => {
      if (route.request().method() !== "POST") return route.continue()
      if (new URL(route.request().url()).pathname !== endpoint) {
        unexpected.push(route.request().url())
        return route.fulfill({ status: 409, json: { detail: "意外提交" } })
      }
      const n = ++previews
      await pending()
      const rows = Array.from({ length: 5 }, (_, i) => ({
        index: i + 1, title: "第" + n + "版", visual_kind: "none",
        speaker: "host", speaker_name: "主持人", text: "第" + n + "版",
      }))
      await route.fulfill({ json: { title: "自动标题", [audio ? "turns" : "slides"]: rows } })
    })
    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title, exact: true }).click()
    await page.locator(".sn-home-tools summary").click()
    await page.locator(audio ? '[data-studio-item-id="audio"]' : '[data-studio-item-id="slides"]').click()
    const view = page.getByTestId(audio ? "forge-audio-view" : "forge-ppt-view").filter({ visible: true })
    await view.locator(".sn-custom-options > summary").click()
    const toggle = view.getByTestId(audio ? "audio-review-script-toggle" : "ppt-outline-first-toggle").getByRole("checkbox")
    const submit = view.getByTestId(audio ? "audio-generate-btn" : "ppt-generate-btn")
    const draft = view.getByTestId(audio ? "audio-script-draft" : "ppt-outline-draft")
    const revise = draft.getByRole("button", { name: audio ? "重新写稿" : "重新规划" })
    const field = draft.getByRole("textbox").first()
    const name = view.getByLabel(audio ? /播客标题/ : /演示标题/)
    await view.getByRole("checkbox", { name: audio ? /自由串讲/ : /自由制作/ }).check()
    await toggle.check()
    await submit.click()
    await expect.poll(() => previews).toBe(1)
    await name.fill("手写标题")
    release()
    await expect(field).toHaveValue("第1版")
    await expect.soft(name).toHaveValue("手写标题", { timeout: 1000 })

    await page.route("**/api/v1/forge/models*", route => route.fulfill({ status: 503, json: { detail: "合成目录故障" } }))
    await field.fill("保留我的草稿")
    await expect(view.getByTestId("forge-model-trigger")).toBeVisible()
    await view.getByTestId("forge-model-trigger").click()
    await page.getByRole("button", { name: "刷新可用模型列表" }).click()
    const refresh = view.getByTitle("重新检测模型列表")
    await expect(refresh).toBeVisible()
    await expect(revise).toBeDisabled()
    if (audio) await expect(submit).toBeEnabled()
    else await expect(submit).toBeDisabled()
    await expect(field).toHaveValue("保留我的草稿")
    expect(previews).toBe(1)
    await page.unroute("**/api/v1/forge/models*")
    await refresh.click()
    await expect(revise).toBeEnabled()
    await expect(field).toHaveValue("保留我的草稿")
    await revise.click()
    await expect.poll(() => previews).toBe(2)
    await field.fill("请求期间的手改")
    release()
    await expect(revise).toBeEnabled()
    await expect.soft(field).toHaveValue("请求期间的手改", { timeout: 1000 })

    await revise.click()
    await expect.poll(() => previews).toBe(3)
    await toggle.uncheck()
    release()
    await expect(submit).toBeEnabled()
    await toggle.check()
    await expect.soft(draft).toHaveCount(0, { timeout: 1000 })
    await submit.click()
    await expect.poll(() => previews).toBe(4)
    release()
    await expect(field).toHaveValue("第4版")
    await revise.click()
    await expect.poll(() => previews).toBe(5)
    release()
    await expect(field).toHaveValue("第5版")
    await expect(name).toHaveValue("手写标题")
    expect(upstream.requests).toHaveLength(0)
    expect(unexpected).toEqual([])
  })
}

withRefineModel("PPT 手改大纲自动保存后转换失败，重试使用已保存版本", async ({ page, request, baseURL, upstream }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "大纲自动保存")
  const deckId = randomUUID()
  const slides = [1, 2, 3, 4].map(index => ({ index, title: "课堂第" + index + "页", layout: "content_bullets" }))
  seedRows(info, `INSERT INTO forge_presentations
    (id, notebook_id, title, config_json, slides_json, slide_count, created_at, updated_at)
    VALUES (?, ?, '手改课件', ?, ?, 4, datetime('now'), datetime('now'))`,
  [deckId, id, JSON.stringify({ output_mode: "outline_only" }), JSON.stringify(slides)])
  const deck = path + "/forge/presentations/" + deckId
  const versions: number[] = []
  await page.route("**" + deck + "/convert", async route => {
    versions.push(route.request().postDataJSON().base_revision)
    await route.fulfill({ status: 502, json: { detail: "合成缺页错误" } })
  })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "大纲自动保存", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${deckId}"]`).click()
  const view = page.getByTestId("forge-ppt-view").filter({ visible: true })
  await view.getByTestId("ppt-outline-tab-edit").click()
  const editor = view.getByTestId("ppt-outline-textarea")
  const text = (await editor.inputValue()).trim() + "\n\n最后修改"
  await editor.fill(text)
  await view.getByPlaceholder(/输入大纲修订指令/).fill("精简大纲")
  await expect(view.getByRole("button", { name: "AI 精修大纲" })).toBeDisabled()
  for (const n of [1, 2]) {
    await view.getByTestId("ppt-outline-convert-btn").click()
    await page.getByTestId("ppt-convert-confirm-btn").click()
    await expect.poll(() => versions.length).toBe(n)
    await expect(view.getByTestId("ppt-outline-convert-btn")).toBeEnabled()
    await expect(view.getByTestId("ppt-outline-save-btn")).toBeDisabled()
    await expect(editor).toHaveValue(text)
  }
  expect(upstream.requests).toHaveLength(0)
  expect(versions).toEqual([2, 2])
  expect(await (await request.get(deck)).json()).toMatchObject({ revision: 2, outline_markdown: text })
})

test("闪卡旧窗口评分不重复记账并刷新卡组", async ({ page, request, baseURL }) => {
  const { path, headers } = await createCourse(request, baseURL!, "闪卡双窗口")
  const url = path + "/forge/flashcards"
  const res = await request.post(url, { headers, data: { front: "课程术语", back: "术语解释" } })
  expect(res.ok()).toBeTruthy()
  const card = await res.json()
  const other = await page.context().newPage()
  try {
    for (const tab of [page, other]) {
      await tab.goto("/")
      await tab.getByRole("button", { name: "切换课程", exact: true }).click()
      await tab.getByRole("button", { name: "闪卡双窗口", exact: true }).click()
      await tab.locator('[data-forge-feed-id="flashcard-deck"]').click()
      await tab.getByTestId("flashcard-reveal-btn").click()
      await expect(tab.getByTestId("flashcard-review-card")).toContainText("术语解释")
    }
    for (const [tab, status] of [[page, 200], [other, 409]] as const) {
      const [rating] = await Promise.all([
        tab.waitForResponse(r => r.url().endsWith(url + "/" + card.id + "/review")),
        tab.getByTestId("flashcard-rate-3").click(),
      ])
      expect(rating.status()).toBe(status)
      expect(rating.request().postDataJSON().base_updated_at).toBe(card.updated_at)
    }
    await expect(other.getByTestId("forge-flashcards-view")).toContainText("闪卡已更新")
    await expect(other.locator('[data-forge-feed-id="flashcard-deck"]')).toContainText("待复习 0 张")
    const deck = await (await request.get(url)).json()
    expect(deck.reviewed_today).toBe(1)
    expect(deck.cards[0].reps).toBe(1)
    expect(deck.due_queue).toEqual([])
  } finally {
    await other.close()
  }
})

test("导图底栏明暗主题完整显示默认推理档位", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "信号与系统")
  const mapId = randomUUID()
  seedRows(info, `INSERT INTO forge_assets
    (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
    VALUES (?, ?, 'mindmap', '信号分类', ?, datetime('now'), datetime('now'))`,
  [mapId, id, "# 信号分类\n## 时间域\n- 连续信号\n- 离散信号\n## 周期性\n- 周期信号\n- 非周期信号"])
  await page.route("**/api/v1/forge/models*", route => route.fulfill({ json: {
    available: true, default_key: "fixture", models: [{
      key: "fixture", provider_kind: "hub", provider_id: "fixture",
      provider_name: "模拟 API", model_id: "o4-mini", display_name: "o4-mini", reasoning_efforts: ["low", "medium", "high"],
    }],
  } }))
  await page.setViewportSize({ width: 1360, height: 860 })
  for (const themeMode of ["light", "dark"]) {
    await page.goto("/")
    await page.evaluate(mode => localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({themeMode: mode})), themeMode)
    await page.reload()
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: "信号与系统", exact: true }).click()
    await page.locator(`[data-forge-feed-id="${mapId}"]`).click()
    const view = page.getByTestId("forge-mindmap-view").filter({ visible: true })
    await expect(view.getByTestId("mindmap-canvas").getByText("周期性", { exact: true }).first()).toBeVisible()
    const labels = view.locator(".sn-notch-label-btn")
    await expect(labels).toHaveText(["默认", "低", "中", "高"])
    const model = await view.getByTestId("forge-model-trigger").boundingBox()
    const boxes = await labels.evaluateAll(nodes => nodes.map(n => ({
      text: n.textContent, width: n.clientWidth, required: n.scrollWidth, left: n.getBoundingClientRect().left,
    })))
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", themeMode)
    if (process.env.EXAM_BROWSER_OUTPUT) await page.screenshot({
      path: join(process.env.EXAM_BROWSER_OUTPUT, themeMode === "dark" ? "02_mindmap_slider_default_full.png" : "map-light.png"),
      animations: "disabled",
    })
    expect(boxes[0].left).toBeGreaterThan(model!.x + model!.width)
    for (const box of boxes) expect(box.width).toBeGreaterThanOrEqual(box.required)
  }
})

test("导图选中节点后导出不裁切，制卡失败可重试", async ({ page, request, baseURL }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "导图导出")
  const mapId = randomUUID()
  seedRows(info, `INSERT INTO forge_assets
    (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
    VALUES (?, ?, 'mindmap', '练习图谱', ?, datetime('now'), datetime('now'))`,
  [mapId, id, "# 信号\n## 分支\n- 例题\n- 结论"])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "导图导出", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${mapId}"]`).click()
  const view = page.getByTestId("forge-mindmap-view").filter({ visible: true })
  await view.getByTestId("mindmap-canvas").getByText("分支", { exact: true }).first().click()
  await expect(view.getByTestId("mindmap-selected-node-banner")).toContainText("分支")
  await view.getByTestId("mindmap-export-menu-btn").click()
  const [download] = await Promise.all([
    page.waitForEvent("download"), view.getByTestId("mindmap-export-svg-btn").click(),
  ])
  const svgPage = await page.context().newPage()
  try {
    await svgPage.setContent(readFileSync(await download.path(), "utf8"))
    const bounds = await svgPage.locator("svg").first().evaluate((svg) => {
      const frame = svg.getBoundingClientRect()
      const content = svg.querySelector(".smm-container")!.getBoundingClientRect()
      return [content.top - frame.top, content.left - frame.left, frame.right - content.right, frame.bottom - content.bottom]
    })
    expect(Math.min(...bounds)).toBeGreaterThanOrEqual(-1)
    for (const label of ["信号", "分支", "例题", "结论"]) await expect(svgPage.locator("body")).toContainText(label)
  } finally {
    await svgPage.close()
  }
  const card = view.getByRole("button", { name: "制闪卡", exact: true })
  await page.route("**" + path + "/forge/flashcards", route => route.fulfill({
    status: 503, json: { detail: { code: "fixture", message: "合成写入失败" } },
  }), { times: 1 })
  await card.click()
  await expect(view).toContainText("合成写入失败")
  await card.click()
  await expect(view).toContainText("加入 FSRS 闪卡盒")
  const { cards } = await (await request.get(path + "/forge/flashcards")).json()
  expect(cards).toHaveLength(1)
  expect(cards[0].front).toBe("思维导图考点：分支")
})

withRefineModel("旧窗口微调报告时保留另一窗口已保存的正文和本次输入", async ({ page, request, baseURL, upstream }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "报告版本冲突")
  const reportId = randomUUID()
  seedRows(info, `INSERT INTO forge_assets
    (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
    VALUES (?, ?, 'report', '隔离报告', '# 初始正文', datetime('now'), datetime('now'))`, [reportId, id])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "报告版本冲突", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${reportId}"]`).click()
  const view = page.getByTestId("forge-report-view").filter({ visible: true })
  await expect(view.getByTestId("report-content-sheet")).toContainText("初始正文")
  const instruction = view.getByPlaceholder(/输入微调指令/)
  await instruction.fill("补一段总结")
  seedRows(info, "UPDATE forge_assets SET content_markdown = '# 另一窗口正文', revision = 2 WHERE id = ?", [reportId])
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith(`${path}/forge/reports/${reportId}/refine`)),
    view.getByRole("button", { name: "微调报告" }).click(),
  ])
  expect(response.request().postDataJSON().base_revision).toBe(1)
  expect(response.status()).toBe(409)
  expect(upstream.requests).toHaveLength(0)
  await expect(view).toContainText("报告已有更新")
  await expect(instruction).toHaveValue("补一段总结")
  const [latest] = await (await request.get(`${path}/forge/reports`)).json()
  expect(latest).toMatchObject({ revision: 2, content_markdown: "# 另一窗口正文" })
})

test("报告、导图、测验和闪卡盒改名后仍打开原成果", async ({ page, request, baseURL }, info) => {
  const { headers, id, path } = await createCourse(request, baseURL!, "多类成果改名验收")
  const reportId = randomUUID()
  const mapId = randomUUID()
  seedRows(info, `INSERT INTO forge_assets
    (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
    VALUES (?, ?, 'report', '报告原名', '# 报告正文', datetime('now'), datetime('now')),
      (?, ?, 'mindmap', '导图原名', '# 根节点\n\n## 子节点', datetime('now'), datetime('now'))`,
  [reportId, id, mapId, id])
  const quizId = seedQuiz(info, id)
  const flashcard = await request.post(`${path}/forge/flashcards`, {
    headers, data: { front: "复习卡片", back: "验收答案" },
  })
  expect(flashcard.ok()).toBe(true)
  const cardId = (await flashcard.json()).id
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "多类成果改名验收", exact: true }).click()
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("checkbox", { name: "已生成内容用新标签页打开" }).check()
  await page.getByRole("button", { name: "关闭设置" }).click()
  const assets = [
    { itemId: reportId, title: "章节报告" },
    { itemId: mapId, title: "章节导图" },
    { itemId: quizId, title: "章节测验" },
    { itemId: "flashcard-deck", title: "章节闪卡" },
  ]
  for (const { itemId, title } of assets) {
    const entry = page.locator(`[data-forge-feed-id="${itemId}"]`)
    await entry.click({ button: "right" })
    await page.getByRole("menuitem", { name: "重命名" }).click()
    const rename = page.getByRole("dialog", { name: "重命名成果" })
    await rename.getByRole("textbox").fill(title)
    await rename.getByRole("button", { name: "保存", exact: true }).click()
    await expect(entry).toContainText(title)
    await entry.click()
    await expect(page.getByRole("tab", { name: title, exact: true })).toBeVisible()
  }
  const [report] = await (await request.get(`${path}/forge/reports`)).json()
  const [mindmap] = await (await request.get(`${path}/forge/mindmaps`)).json()
  const [quiz] = await (await request.get(`${path}/forge/quizzes`)).json()
  const deck = await (await request.get(`${path}/forge/flashcards`)).json()
  expect(report).toMatchObject({ id: reportId, title: "章节报告", revision: 1, content_markdown: "# 报告正文" })
  expect(mindmap).toMatchObject({ id: mapId, title: "章节导图", revision: 1 })
  expect(quiz).toMatchObject({ id: quizId, title: "章节测验", total_count: 1 })
  expect(deck).toMatchObject({ title: "章节闪卡", cards: [{ id: cardId }] })
})

test("错因、自由提醒与 Enter 标签各自保存并恢复刷新前草稿", async ({ page, request, baseURL }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "错因标签验收")
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, tags_json, created_at, updated_at)
    VALUES (?, ?, 'taxonomy-fixture', 'fill_blank', '税收验收题', '["历史分类"]', datetime('now'), datetime('now'))`,
  [randomUUID(), id])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "错因标签验收", exact: true }).click()
  const entry = page.getByRole("button", { name: "错题本", exact: true })
  await entry.click()
  await page.getByRole("combobox", { name: "错因", exact: true }).click()
  await page.getByRole("option", { name: "计算错误", exact: true }).click()
  const label = page.getByLabel("添加标签", { exact: true })
  await label.fill("期末, 重点")
  await label.press("Enter")
  const note = page.getByPlaceholder("补充你的错因笔记或易错提醒…")
  await note.fill("先检查量纲")
  await page.reload()
  await entry.click()
  await expect(note).toHaveValue("")
  await page.getByRole("button", { name: "恢复未保存改动" }).click()
  await expect(note).toHaveValue("先检查量纲")
  await page.getByRole("button", { name: "保存", exact: true }).click()
  await expect.poll(async () => (await (await request.get(`${path}/forge/mistakes`)).json())[0]).toMatchObject({
    user_note: "先检查量纲", reasons: ["计算错误"], tags: ["历史分类", "期末, 重点"],
  })
})

test("测验与闪卡提示在判分或翻面之前可读，模拟小测默认关闭", async ({ page, request, baseURL }, info) => {
  const { headers, id, path } = await createCourse(request, baseURL!, "学习提示验收")
  const instant = seedQuiz(info, id)
  const mock = seedQuiz(info, id, "mock")
  const practice = seedQuiz(info, id, "mock", true)
  const created = await request.post(`${path}/forge/flashcards`, {
    headers, data: { front: "需求变化和需求量变化如何区分？", back: "价格变化沿需求曲线移动。", hint: "看看横轴上的变量。" },
  })
  expect(created.ok()).toBe(true)
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "学习提示验收", exact: true }).click()
  const openQuiz = (quizId: string) => page.locator(`[data-forge-feed-id="${quizId}"]`).click()
  const question = page.locator('[role="tabpanel"]:not([hidden])').getByTestId("quiz-question-0")
  const hint = question.getByRole("button", { name: "提示", exact: true })
  await openQuiz(mock)
  await expect(question).toBeVisible()
  await expect(hint).toHaveCount(0)
  await openQuiz(practice)
  await hint.click()
  await expect(question.getByText("先想买家需要知道哪些信息。")).toBeVisible()
  await expect(question.getByText("能够比较公开价格。")).toHaveCount(0)
  await openQuiz(instant)
  await expect(hint).toHaveAttribute("aria-expanded", "false")
  await hint.click()
  await expect(question.getByText("先想买家需要知道哪些信息。")).toBeVisible()
  await question.getByRole("button", { name: "A. 报价透明", exact: true }).click()
  await expect(question.getByText("回答正确", { exact: true })).toBeVisible()
  await expect(hint).toHaveCount(0)
  await page.locator('[data-forge-feed-id="flashcard-deck"]').click()
  const review = page.getByTestId("flashcard-review-card")
  await review.getByRole("button", { name: "提示", exact: true }).click()
  await expect(review.getByText("看看横轴上的变量。")).toBeVisible()
  await expect(review.locator("[data-flipped]")).toHaveAttribute("data-flipped", "false")
  await page.screenshot({ path: info.outputPath("flashcard-hint.png"), animations: "disabled" })
  await review.getByTestId("flashcard-reveal-btn").click()
  await expect(review.getByRole("button", { name: "提示", exact: true })).toHaveCount(0)
})

test("答对后收录好题保留零错次且重练答错时合并记录", async ({ page, request, baseURL }, info) => {
  const { headers, id, path } = await createCourse(request, baseURL!, "好题收录验收")
  const quizId = seedQuiz(info, id)
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "好题收录验收", exact: true }).click()
  const entry = page.locator(`[data-forge-feed-id="${quizId}"]`)
  await entry.click()
  const question = page.getByTestId("quiz-question-0")
  await question.getByRole("button", { name: "A. 报价透明", exact: true }).click()
  await question.getByRole("button", { name: "收录好题" }).click()
  await expect(question.getByText("已收录", { exact: true })).toBeVisible()
  const endpoint = `${path}/forge/quizzes/${quizId}/collect`
  expect((await request.post(endpoint, { headers, data: { question_index: 0 } })).ok()).toBe(true)
  const fetchMistakes = async () => (await request.get(`${path}/forge/mistakes`)).json()
  let items = await fetchMistakes()
  expect(items).toHaveLength(1)
  expect(items[0]).toMatchObject({ saved_as_good: true, wrong_count: 0 })
  const retry = await request.post(`${path}/forge/quizzes`, { headers, data: { mode: "mistake_retry", mistake_ids: [items[0].id] } })
  expect(retry.ok()).toBe(true)
  const { id: retryId } = await retry.json()
  await page.reload()
  await page.locator(`[data-forge-feed-id="${retryId}"]`).click()
  await question.getByRole("button", { name: "B. 屏蔽价格", exact: true }).click()
  await expect(question.getByText(/回答错误/)).toBeVisible()
  items = await fetchMistakes()
  expect(items).toHaveLength(1)
  expect(items[0]).toMatchObject({ saved_as_good: true, wrong_count: 1 })
  await page.reload()
  await entry.click()
  await expect(question.getByText("已收录", { exact: true })).toBeVisible()
})

test("测验判分与错题收录状态独立，重新收录恢复同一条记录", async ({ page, request, baseURL }, info) => {
  const { headers, id, path } = await createCourse(request, baseURL!, "错题状态联动验收")
  const quizId = seedQuiz(info, id)
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "错题状态联动验收", exact: true }).click()
  const entry = page.locator(`[data-forge-feed-id="${quizId}"]`)
  await entry.click()
  const question = page.getByTestId("quiz-question-0")
  await question.getByRole("button", { name: "B. 屏蔽价格", exact: true }).click()
  await expect(question.getByText("已入错题本", { exact: true })).toBeVisible()
  const getMistakes = async () => (await request.get(`${path}/forge/mistakes`)).json()
  const [first] = await getMistakes()
  expect((await request.patch(`${path}/forge/mistakes/${first.id}`, {
    headers, data: { tags: ["需求曲线"], reasons: ["概念不清"], user_note: "复习原定义" },
  })).ok()).toBeTruthy()
  await page.getByTestId("forge-quiz-view").getByRole("button", { name: "错题本", exact: true }).click()
  await page.getByTestId(`mistake-card-${first.id}`).locator("summary").filter({ hasText: "更多" }).click()
  await page.getByRole("button", { name: "手动移出错题本", exact: true }).click()
  await expect.poll(getMistakes).toHaveLength(0)
  await entry.click()
  await expect(question.getByText("回答错误", { exact: true })).toBeVisible()
  await expect(question.getByText("已入错题本", { exact: true })).toHaveCount(0)
  await question.getByRole("button", { name: "加入错题本", exact: true }).click()
  await expect(question.getByText("已入错题本", { exact: true })).toBeVisible()
  const again = await request.post(`${path}/forge/quizzes/${quizId}/collect`, { headers, data: { question_index: 0 } })
  expect(again.ok()).toBeTruthy()
  expect(await getMistakes()).toMatchObject([{
    id: first.id, wrong_count: 1, wrong_option_counts: first.wrong_option_counts,
    tags: ["需求曲线"], reasons: ["概念不清"], user_note: "复习原定义",
  }])
  await page.reload()
  await entry.click()
  await expect(question.getByText("已入错题本", { exact: true })).toBeVisible()
})

test("错题本顶栏可撤回最近一次移出，关闭标签后撤回入口消失", async ({ page, request, baseURL }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "移出撤回验收")
  const ids = [randomUUID(), randomUUID()]
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, wrong_count, tags_json, user_note, created_at, updated_at)
    VALUES (?, ?, 'undo-first', 'fill_blank', '先移出的试题', 2, '[]', '', datetime('now'), datetime('now')),
           (?, ?, 'undo-last', 'fill_blank', '后移出的试题', 3, '["复习"]', '保留笔记', datetime('now'), datetime('now'))`,
  [ids[0], id, ids[1], id])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "移出撤回验收", exact: true }).click()
  const openBook = () => page.locator('[data-studio-item-id="mistakes"]').click()
  const remove = async (id: string) => {
    const card = page.getByTestId(`mistake-card-${id}`)
    await card.locator("summary").filter({ hasText: "更多" }).click()
    await card.getByTestId(`mistake-remove-${id}`).click()
    await expect(card).toHaveCount(0)
  }
  await openBook()
  await remove(ids[0])
  await remove(ids[1])
  const view = page.getByTestId("forge-mistakes-view")
  const undo = view.getByRole("button", { name: "撤回", exact: true })
  await expect(undo).toBeVisible()
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.locator('[data-studio-item-id="course-overview"]').click()
  await page.getByRole("tab", { name: "错题本", exact: true }).click()
  await expect(undo).toBeVisible()
  await view.locator("header").screenshot({ path: info.outputPath("mistake-undo.png"), animations: "disabled" })
  await undo.click()
  await expect(page.getByTestId(`mistake-card-${ids[1]}`)).toBeVisible()
  await expect(undo).toHaveCount(0)
  const saved = await (await request.get(`${path}/forge/mistakes`)).json()
  expect(saved).toMatchObject([{ id: ids[1], wrong_count: 3, tags: ["复习"], user_note: "保留笔记" }])
  await remove(ids[1])
  await expect(undo).toBeVisible()
  await page.getByRole("button", { name: "关闭 错题本", exact: true }).click()
  await openBook()
  await expect(view).toBeVisible()
  await expect(undo).toHaveCount(0)
  await expect(page.getByTestId(`mistake-card-${ids[1]}`)).toHaveCount(0)
})

test("错题筛选覆盖完整课程并且只对可判分的命中题提供重练", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "错题筛选验收")
  seedRows(info, `WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i < 55)
    INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, knowledge_point, tags_json, reasons_json, created_at, updated_at)
    SELECT printf('9ee96057-679d-4f1e-9cfc-%012d',i), ?, 'list-' || i,
      CASE WHEN i = 1 THEN 'fill_blank' ELSE 'review_only' END, '边际成本练习 ' || i,
      CASE WHEN i < 3 THEN '成本' ELSE '市场' END,
      CASE WHEN i < 3 THEN '["期末"]' ELSE '[]' END,
      CASE WHEN i < 3 THEN '["公式或定理误用"]' ELSE '[]' END,
      datetime('now'), datetime('now', '-' || (56-i) || ' days') FROM seq`, [id])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "错题筛选验收", exact: true }).click()
  await page.getByRole("button", { name: "错题本", exact: true }).click()
  const book = page.getByTestId("forge-mistakes-view")
  await expect(book.getByText("共 55 题", { exact: true })).toBeVisible()
  await book.getByRole("button", { name: "分类浏览", exact: true }).click()
  const filterPanel = book.getByRole("region", { name: "筛选条件" })
  await filterPanel.getByRole("button", { name: "错因", exact: true }).click()
  await page.screenshot({ path: info.outputPath("mistake-filters.png"), animations: "disabled" })
  await book.getByRole("checkbox", { name: "公式或定理误用", exact: true }).check()
  await expect(book.getByText("共 2 题", { exact: true })).toBeVisible()
  await expect(book.getByRole("button", { name: "重练筛选后的 1 道", exact: true })).toBeVisible()
  await book.getByRole("searchbox").fill("找不到")
  await expect(book.getByText(/没有符合/)).toBeVisible()
  await book.getByRole("button", { name: "清空条件", exact: true }).click()
  await expect(book.getByText("共 55 题", { exact: true })).toBeVisible()
})

test("错题和好题批量移入同一文件夹，删除文件夹时回到未分类", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "题目文件夹验收")
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, saved_as_good, wrong_count_offset, created_at, updated_at)
    VALUES (?, ?, 'wrong-folder', 'fill_blank', '复习错题', 0, 0, datetime('now'), datetime('now')),
           (?, ?, 'good-folder', 'fill_blank', '复习好题', 1, 1, datetime('now'), datetime('now'))`,
  [randomUUID(), id, randomUUID(), id])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "题目文件夹验收", exact: true }).click()
  await page.getByRole("button", { name: "错题本", exact: true }).click()
  const view = page.getByTestId("forge-mistakes-view")
  await view.getByRole("button", { name: "文件夹", exact: true }).click()
  await view.getByRole("button", { name: "新建文件夹", exact: true }).click()
  const create = page.getByRole("dialog", { name: "新建文件夹" })
  await create.getByRole("textbox").fill("期末成本专题")
  await create.getByRole("button", { name: "创建", exact: true }).click()
  await view.getByRole("button", { name: "全部题目", exact: true }).click()
  await view.getByRole("button", { name: "批量整理", exact: true }).click()
  const choices = view.getByRole("checkbox", { name: /选择题目/ })
  await expect(choices).toHaveCount(2)
  for (const box of await choices.all()) await box.check()
  await view.getByRole("button", { name: "移动 2 道", exact: true }).click()
  const move = page.getByRole("dialog", { name: "移动题目" })
  await move.getByRole("combobox").selectOption({ label: "期末成本专题" })
  await move.getByRole("button", { name: "移动", exact: true }).click()
  await view.getByRole("button", { name: "文件夹", exact: true }).click()
  await view.getByRole("button", { name: /期末成本专题/ }).click()
  await expect(view.getByText("共 2 题", { exact: true })).toBeVisible()
  await view.getByRole("button", { name: "删除文件夹", exact: true }).click()
  const remove = page.getByRole("dialog", { name: "删除文件夹" })
  await expect(remove).toContainText("2 道")
  await remove.getByRole("button", { name: "确认删除", exact: true }).click()
  await view.getByRole("button", { name: /未分类/ }).click()
  await expect(view.getByText("共 2 题", { exact: true })).toBeVisible()
})

test("Forge 按类型统计完整课程且同一自定义文件夹可混放多种成果", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "成果分类验收")
  const examId = seedExam(info, id)
  const quizId = seedQuiz(info, id)
  seedRows(info, `WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i < 65)
    INSERT INTO forge_assets
      (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
      SELECT printf('c484cef1-a85a-4577-84a9-%012d',i), ?, 'exam_paper',
      '旧卷 ' || i, '# 样卷', datetime('now'), datetime('now', '-2 days') FROM seq`, [id])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "成果分类验收", exact: true }).click()
  await expect(page.locator("#sn-studio-pane").locator('[aria-label="共 67 项"]')).toBeVisible()
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("checkbox", { name: "已生成内容用新标签页打开" }).uncheck()
  await page.getByRole("button", { name: "关闭设置" }).click()
  const tabsBefore = await page.getByRole("tab").count()
  await page.locator("#sn-studio-pane").getByRole("button", { name: "按类型", exact: true }).click()
  const library = page.locator("#sn-studio-pane").getByTestId("forge-library-view")
  await expect(library).toBeVisible()
  await expect(page.getByRole("tab")).toHaveCount(tabsBefore)
  await library.getByRole("button", { name: /成果分类验收 · 模拟试卷.*66 项/ }).click()
  await expect(library.getByText("共 66 项", { exact: true })).toBeVisible()
  await library.getByRole("button", { name: "下一页", exact: true }).click()
  await expect(library.getByText("2 / 3", { exact: true })).toBeVisible()
  await library.getByRole("button", { name: "我的文件夹", exact: true }).click()
  await library.getByRole("button", { name: "新建文件夹", exact: true }).click()
  const create = page.getByRole("dialog", { name: "新建文件夹" })
  await create.getByRole("textbox").fill("混合复习")
  await create.getByRole("button", { name: "创建", exact: true }).click()
  await expect(library.getByRole("button", { name: /混合复习/ })).toBeVisible()
  await library.getByRole("button", { name: "全部", exact: true }).click()
  for (const item of [examId, quizId]) {
    await library.locator(`[data-forge-feed-id="${item}"]`).press("Shift+F10")
    await page.getByRole("menuitem", { name: "管理文件夹" }).click()
    const manage = page.getByRole("dialog", { name: "管理成果文件夹" })
    await manage.getByRole("checkbox", { name: "混合复习" }).check()
    await manage.getByRole("button", { name: "保存", exact: true }).click()
    await expect(manage).toBeHidden()
  }
  await library.getByRole("button", { name: "我的文件夹", exact: true }).click()
  await library.getByRole("button", { name: /混合复习.*2 项/ }).click()
  await expect(library.getByText("验收样卷", { exact: true })).toBeVisible()
  await expect(library.getByText("即时验收测验", { exact: true })).toBeVisible()
  await library.locator(`[data-forge-feed-id="${examId}"]`).click()
  await expect(page.getByTestId("forge-inline-reader").getByTestId("exam-paper-sheet")).toBeVisible()
  await expect(page.getByRole("tab")).toHaveCount(tabsBefore)
  await page.getByRole("button", { name: "关闭成果预览" }).click()
  await expect(library.getByText("验收样卷", { exact: true })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 850 })
  await page.getByRole("button", { name: "Forge", exact: true }).click()
  expect(await library.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThan(3)
  await page.screenshot({ path: info.outputPath("library-390.png"), animations: "disabled" })
  await library.getByRole("button", { name: "删除文件夹", exact: true }).click()
  await page.getByRole("button", { name: "确认删除", exact: true }).click()
  await library.getByRole("button", { name: "全部", exact: true }).click()
  await expect(library.getByText("共 67 项", { exact: true })).toBeVisible()
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("checkbox", { name: "已生成内容用新标签页打开" }).check()
  await page.getByRole("button", { name: "关闭设置" }).click()
  await page.locator("#sn-studio-pane").getByRole("button", { name: "按类型", exact: true }).click()
  await expect(page.getByRole("tabpanel").getByTestId("forge-library-view")).toBeVisible()
})


test("long notes scroll by mouse wheel while editing and previewing", async ({ page, request, baseURL }) => {
  const { path, headers } = await createCourse(request, baseURL!, "Long notes");
  const markdown = Array.from({ length: 100 }, (_, i) => `Line ${i + 1} with **formatting**.`).join("\n\n");
  expect((await request.post(`${path}/notes`, { headers, data: { title: "Wheel test note", markdown } })).status()).toBe(201);
  await page.goto("/");
  await page.getByRole("button", { name: "切换课程" }).click();
  await page.getByRole("button", { name: "Long notes", exact: true }).click();
  await page.getByRole("button", { name: "笔记", exact: true }).click();
  await page.getByRole("button", { name: /^Wheel test note/ }).click();
  const editor = page.getByTestId("note-markdown-editor");
  const scroll = editor.locator(".cm-scroller");
  for (const mode of ["实时排版", "Markdown 源码"]) {
    await editor.getByRole("button", { name: mode }).click();
    await scroll.hover({ position: { x: 100, y: 200 } });
    await page.mouse.wheel(0, 700);
    await expect.poll(() => scroll.evaluate((el) => el.scrollTop)).toBeGreaterThan(100);
    await page.mouse.wheel(0, -6000);
    await expect.poll(() => scroll.evaluate((el) => el.scrollTop)).toBe(0);
  }
  await page.getByRole("button", { name: "预览", exact: true }).click();
  const preview = page.getByLabel("笔记正文预览");
  await preview.hover();
  await page.mouse.wheel(0, 700);
  await expect.poll(() => preview.evaluate((el) => el.scrollTop)).toBeGreaterThan(100);
});

test("卷面中的根号伸缩图形不受几何插图尺寸限制", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "根号验收")
  const examId = seedExam(info, id)
  const math = String.raw`**1.** 计算 $\sqrt{x}$、$\sqrt[3]{\frac{a+b}{c+d}}$ 和 $\sqrt{1+\sqrt{x}}$。`
  seedRows(info, "UPDATE forge_assets SET content_markdown = ? WHERE id = ?", [`# 根号样卷\n\n${math}`, examId])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "根号验收", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${examId}"]`).click()
  const sheet = page.getByTestId("exam-paper-sheet")
  await expect(sheet.locator(".katex .sqrt")).toHaveCount(4)
  for (const radical of await sheet.locator(".katex .sqrt svg").all()) {
    await expect(radical).toHaveCSS("max-width", "none")
  }
  await page.screenshot({ path: info.outputPath("radicals.png"), animations: "disabled" })
})

test("卷面与 PDF 预览共享选题并可直接收录", async ({ page, request, baseURL }, info) => {
  const { id, path } = await createCourse(request, baseURL!, "卷面选题验收")
  const examId = seedExam(info, id)
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "卷面选题验收", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${examId}"]`).click()
  await expect(page.getByTestId("exam-paper-sheet")).toBeVisible()
  await page.getByRole("button", { name: "选择题目", exact: true }).click()
  const question = page.getByTestId("exam-paper-sheet").getByRole("checkbox", { name: /卷面第 1 题/ })
  await question.check()
  await page.getByTestId("exam-view-pdf-btn").click()
  const select = page.getByTestId("exam-pdf-select-questions")
  await expect(select).toHaveText("选择题目 · 1")
  await page.getByTestId("exam-view-sheet-btn").click()
  await expect(question).toBeChecked()
  await page.getByRole("button", { name: "加入错题本" }).click()
  await expect(page.getByText(/已加入 1 题/)).toBeVisible()
  const records = await (await request.get(`${path}/forge/mistakes`)).json()
  expect(records).toHaveLength(1)
  expect(records[0].stem).toContain("哪个值最大")
})

test("错题标签下拉显示最近 25 项并可点选全部历史", async ({ page, request, baseURL }, info) => {
  const { id, path, headers } = await createCourse(request, baseURL!, "标签历史验收")
  const target = randomUUID()
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, created_at, updated_at)
    VALUES (?, ?, 'target', 'fill_blank', '标签整理题', datetime('now'), datetime('now'))`, [target, id])
  for (let group = 0; group < 6; group++) {
    const fixture = randomUUID()
    seedRows(info, `INSERT INTO forge_mistakes
      (id, notebook_id, question_fingerprint, question_type, stem, created_at, updated_at)
      VALUES (?, ?, ?, 'fill_blank', '标签来源题', datetime('now'), datetime('now'))`, [fixture, id, fixture])
    const tags = Array.from({ length: 11 }, (_, n) => `历史 ${group * 11 + n + 1}`)
    expect((await request.patch(`${path}/forge/mistakes/${fixture}`, { headers, data: { tags } })).ok()).toBeTruthy()
  }
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "标签历史验收", exact: true }).click()
  await page.getByRole("button", { name: "错题本", exact: true }).click()
  const card = page.getByTestId(`mistake-card-${target}`)
  await card.getByRole("combobox", { name: "添加标签" }).click()
  const picker = card.getByRole("listbox", { name: "添加标签候选项" })
  const choices = picker.getByRole("option", { name: /^历史 / })
  await expect(choices).toHaveCount(25)
  await expect(picker.getByRole("option", { name: "历史 66", exact: true })).toHaveCount(1)
  await expect(picker.getByRole("option", { name: "历史 1", exact: true })).toHaveCount(0)
  await picker.getByRole("button", { name: "展开更多历史标签" }).click()
  await expect(choices).toHaveCount(60)
  await picker.getByRole("button", { name: "下一页" }).click()
  await expect(choices).toHaveCount(6)
  await picker.getByRole("button", { name: "上一页" }).click()
  await expect(choices).toHaveCount(60)
  await card.getByRole("combobox", { name: "添加标签" }).fill("历史 1")
  await expect(choices).toHaveCount(11)
  await picker.getByRole("option", { name: "历史 1", exact: true }).click()
  await expect(card.getByRole("button", { name: "移除 历史 1" })).toBeVisible()
  await card.getByRole("combobox", { name: "添加标签" }).press("Escape")
  await card.getByRole("button", { name: "保存", exact: true }).click()
  await expect.poll(async () => (await (await request.get(`${path}/forge/mistakes`)).json()).find((row: { id: string }) => row.id === target).tags).toEqual(["历史 1"])
})

test("错题本独立控制显示项并持续显示题头已保存的错因和标签", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "错题精简验收")
  const target = randomUUID()
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, options_json, answer_json, explanation,
     reasons_json, tags_json, wrong_count, retry_correct_count, created_at, updated_at)
    VALUES (?, ?, 'compact', 'single_choice', '原题验收', '["A. Alpha","B. Beta"]', '"A"', '解析验收', '["概念不清"]',
      '["测验标签"]', 8, 3, datetime('now'), datetime('now'))`, [target, id])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "错题精简验收", exact: true }).click()
  await page.getByRole("button", { name: "错题本", exact: true }).click()
  const card = page.getByTestId(`mistake-card-${target}`)
  await expect(card.getByLabel("重做答对 3 次，累计答错 8 次")).toBeVisible()
  await expect(card.locator(".sn-mistake-score > span").first()).toHaveCSS("background-color", "rgb(224, 240, 229)")
  await expect(card.locator(".sn-mistake-score > span").last()).toHaveCSS("background-color", "rgb(252, 243, 244)")
  await expect(card.getByLabel("已保存错因与标签").getByText("测验标签")).toBeVisible()
  await page.screenshot({ path: info.outputPath("mistake-layout.png"), animations: "disabled" })
  await page.getByText("显示内容", { exact: true }).click()
  await page.getByRole("checkbox", { name: "显示答案", exact: true }).uncheck()
  const editor = card.getByPlaceholder("补充你的错因笔记或易错提醒…")
  const showEditor = page.getByRole("checkbox", { name: "显示错因与标签编辑区", exact: true })
  await expect(editor).toBeVisible()
  await showEditor.uncheck()
  await expect(editor).toHaveCount(0)
  await expect(card.getByLabel("已保存错因与标签").getByText("测验标签")).toBeVisible()
  await expect(card.locator(".is-correct")).toHaveCount(0)
  await expect(card.getByText("解析验收", { exact: true })).toBeVisible()
  await page.getByRole("button", { name: "批量整理", exact: true }).click()
  await expect(card.getByText("原题验收", { exact: true })).toBeVisible()
  await expect(card.getByRole("checkbox", { name: /^选择题目/ })).toBeVisible()
  await expect(card.getByText("解析验收", { exact: true })).toBeHidden()
  await expect(card.getByLabel("已保存错因与标签")).toBeVisible()
  await expect(editor).toHaveCount(0)
  await page.getByRole("button", { name: "完成整理", exact: true }).click()
  await expect(card.getByText("解析验收", { exact: true })).toBeVisible()
  await expect(card.locator(".is-correct")).toHaveCount(0)
})

test("即时测验问 AI 可预览排版题卡且未答题时不能附答案", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "带题问 AI 验收")
  const quizId = seedQuiz(info, id)
  const mistakeId = randomUUID()
  seedRows(info, `INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, answer_json, explanation, created_at, updated_at)
    VALUES (?, ?, 'tutor', 'fill_blank', ?, '"2"', '复习题参考解析', datetime('now'), datetime('now'))`,
  [mistakeId, id, String.raw`计算 $\sqrt{4}$。`])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "带题问 AI 验收", exact: true }).click()
  await page.locator(`[data-forge-feed-id="${quizId}"]`).click()
  await page.getByTestId("quiz-ask-ai-0").click()
  const dialog = page.getByRole("dialog", { name: "带题问 AI" })
  await expect(dialog.getByRole("checkbox", { name: "附答案和解析" })).toBeDisabled()
  await expect(dialog.getByRole("checkbox", { name: "附题目截图" })).not.toBeChecked()
  await dialog.getByRole("checkbox", { name: "附题目截图" }).check()
  await dialog.getByRole("button", { name: "带入对话" }).click()
  const attachment = page.getByTestId("composer-exam-selection")
  await attachment.getByText("预览试题", { exact: true }).click()
  await expect(attachment.getByText("哪种条件有助于买家比价？")).toBeVisible()
  await expect(attachment.getByText("能够比较公开价格。")).toHaveCount(0)
  await attachment.getByRole("button", { name: /移除截图/ }).click()
  await expect(attachment.getByRole("button", { name: /移除截图/ })).toHaveCount(0)
  await attachment.getByRole("button", { name: "移除试题" }).click()
  await expect(attachment).toBeHidden()
  await page.getByRole("button", { name: "错题本", exact: true }).click()
  await page.getByTestId(`mistake-ask-ai-${mistakeId}`).click()
  await expect(dialog.getByText("复习题参考解析")).toBeHidden()
  await dialog.getByRole("checkbox", { name: "附答案和解析" }).check()
  await expect(dialog.getByText("复习题参考解析")).toBeVisible()
  await dialog.getByRole("button", { name: "带入对话" }).click()
  await attachment.getByText("预览试题", { exact: true }).click()
  await expect(attachment.getByText("复习题参考解析")).toBeVisible()
  await expect(attachment.locator(".katex").first()).toBeVisible()
})

test("存储设置可生成课程文件并随工作区迁移", async ({ page, request, baseURL }, info) => {
  const { id, path, headers } = await createCourse(request, baseURL!, "课程文件验收")
  const examId = seedExam(info, id)
  seedQuiz(info, id)
  const note = await request.post(`${path}/notes`, { headers, data: { title: "迁移笔记", markdown: "课程文件验收正文" } })
  expect(note.status()).toBe(201)
  const pdf = await request.get(`${path}/forge/exams/${examId}/pdf`, { headers })
  expect(pdf.ok()).toBeTruthy()
  await page.goto("/")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", { name: "存储", exact: true }).click()
  await expect(page.getByText("来源原件与附件", { exact: true })).toBeVisible()
  await page.getByRole("button", { name: "生成课程文件" }).click()
  const snapshot = page.getByTestId("storage-course-files-result")
  await expect(snapshot).toBeVisible()
  const oldSnapshot = await snapshot.innerText()
  const course = readdirSync(oldSnapshot).find((name) => name.startsWith("课程文件验收"))
  expect(course).toBeTruthy()
  const courseDir = join(oldSnapshot, course!)
  const notesDir = join(courseDir, "笔记")
  expect(readFileSync(join(notesDir, readdirSync(notesDir)[0]), "utf-8")).toContain("课程文件验收正文")
  expect(readdirSync(join(courseDir, "Forge", "试卷"))).toHaveLength(1)
  const target = join(info.config.metadata.storageSandbox as string, "migrated-course-files")
  await page.getByLabel("目标数据目录").fill(target)
  await confirmMigration(page, target, `${path}/sources`)
  await expect(page.getByTestId("storage-current-path")).toHaveText(target)
  expect(existsSync(join(target, "course-files", basename(oldSnapshot), course!, "笔记"))).toBeTruthy()
  const savedPdfDir = join(target, "course-files", "pdfs", id)
  const archived = readFileSync(join(savedPdfDir, readdirSync(savedPdfDir)[0]))
  expect(archived).toEqual(await pdf.body())
  expect(existsSync(courseDir)).toBeTruthy()
  expect((await request.get(`${path}/notes`)).ok()).toBeTruthy()
  await page.reload()
})

test("导图首次渲染前不放行导出，首次可用即能下载完整内容", async ({ page, request, baseURL }, info) => {
  const { id } = await createCourse(request, baseURL!, "初次打开导图")
  const mapId = randomUUID()
  seedRows(info, `INSERT INTO forge_assets
    (id, notebook_id, kind, title, content_markdown, created_at, updated_at)
    VALUES (?, ?, 'mindmap', '合成导图', ?, datetime('now'), datetime('now'))`,
  [mapId, id, "# 合格率\n## 初检\n- 样本总数\n## 复检\n- 相对增幅"])
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: "初次打开导图", exact: true }).click()
  const hidden = await page.addStyleTag({ content: ".sn-forge-mindmap-host {display:none!important}" })
  await page.locator(`[data-forge-feed-id="${mapId}"]`).click()
  const view = page.getByTestId("forge-mindmap-view").filter({ visible: true })
  await view.getByTestId("mindmap-export-menu-btn").click()
  const kinds = ["svg", "png", "xmind"]
  for (const kind of kinds) {
    await expect.soft(view.getByTestId(`mindmap-export-${kind}-btn`)).toBeDisabled({ timeout: 750 })
  }
  await hidden.evaluate(node => node.remove())
  for (const kind of kinds) {
    const menuBtn = view.getByTestId("mindmap-export-menu-btn")
    const button = view.getByTestId(`mindmap-export-${kind}-btn`)
    if (!(await button.isVisible())) {
      await menuBtn.click()
    }
    await expect(button).toBeEnabled()
    const [download] = await Promise.all([page.waitForEvent("download"), button.click()])
    const path = await download.path()
    const data = readFileSync(path)
    if (kind === "png") {
      expect(data.toString("ascii", 1, 4)).toBe("PNG")
      expect(data.readUInt32BE(16)).toBeGreaterThan(100)
      expect(data.readUInt32BE(20)).toBeGreaterThan(100)
    } else {
      const body = kind === "svg" ? data.toString("utf8") : execFileSync(
        process.env.EXAMNOTEBOOK_TEST_PYTHON || fileURLToPath(new URL("../../.venv/Scripts/python.exe", import.meta.url)),
        ["-X", "utf8", "-c", "import sys,zipfile,json; print(json.loads(zipfile.ZipFile(sys.argv[1]).read('content.json')))", path],
        { encoding: "utf8" },
      )
      for (const label of ["合格率", "样本总数", "相对增幅"]) expect(body).toContain(label)
    }
  }
})

async function desktopShot(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({ path: info.outputPath(name + ".png"), animations: "disabled" })
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
}

async function chooseDesktopCourse(page: Page, title: string) {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
}

test("D2 简答锁定、持久自评、错题重做及模拟交卷", async ({ page, request, baseURL }, info) => {
  const title = "简答自评演练"
  const { id, path } = await createCourse(request, baseURL!, title)
  const quizId = randomUUID()
  const mockId = randomUUID()
  const questions = [
    { index: 0, type: "single_choice", stem: "限价低于均衡价会怎样？", options: ["A. 短缺", "B. 过剩"], answer: "A", explanation: "供不应求。" },
    { index: 1, type: "true_false", stem: "均衡时供需相等。", options: [], answer: true, explanation: "供给量等于需求量。" },
  ]
  for (const [key, mode, entries] of [
    [quizId, "instant", [{ index: 0, type: "short_answer", stem: "简述最高限价如何影响市场均衡。", options: [],
      answer: "有效限价使需求量大于供给量。", explanation: "比较限价与均衡价格，再看供求缺口。" }]],
    [mockId, "mock", questions],
  ] as const) {
    seedRows(info, `INSERT INTO forge_quiz_sessions
      (id, notebook_id, title, mode, config_json, questions_json, total_count, created_at, updated_at)
      VALUES (?, ?, ?, ?, '{}', ?, ?, datetime('now'), datetime('now'))`,
      [key, id, mode === "mock" ? "统一交卷测试" : "限价简答练习", mode, JSON.stringify(entries), entries.length])
  }
  const active = page.locator('[role="tabpanel"]:visible')
  const btn = (name: string) => active.getByRole("button", { name, exact: true })
  const open = (target: string) => page.locator('[data-forge-feed-id="' + target + '"]').click()
  await page.setViewportSize({ width: 1440, height: 1024 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  await page.locator('[data-studio-item-id="quiz"]').click()
  await active.getByRole("spinbutton", { name: "简答题" }).fill("2")
  await expect(active.getByRole("spinbutton", { name: "简答题" })).toHaveValue("2")
  await desktopShot(page, info, "builder")
  await btn("模拟小测").click()
  await expect(active.getByRole("spinbutton", { name: "简答题" })).toHaveCount(0)
  await page.getByRole("button", { name: "工具与成果", exact: true }).click()
  await open(quizId)
  const input = active.getByRole("textbox", { name: "我的答案" })
  const reveal = btn("提交并查看参考答案")
  await input.fill("    ")
  await expect(reveal).toBeDisabled()
  await input.fill("生产者供给量增加。")
  await expect(active.getByText("有效限价使需求量大于供给量。")).toHaveCount(0)
  await page.route("**/quizzes/*/reference", async route => {
    await route.fetch()
    await route.abort("connectionreset")
  }, { times: 1 })
  await reveal.click()
  await expect(reveal).toBeEnabled()
  await reveal.click()
  await expect(active.getByText("等待自评 · 尚未计分")).toBeVisible()
  await expect(page.locator('[data-forge-feed-id="' + quizId + '"]')).toContainText("1 题待自评")
  await desktopShot(page, info, "reference")
  await page.reload()
  await open(quizId)
  await expect(input).toHaveValue("生产者供给量增加。")
  await expect(input).not.toBeEditable()
  await page.setViewportSize({ width: 390, height: 844 })
  await desktopShot(page, info, "reference-390")
  await btn("未答对").click()
  await expect(active.getByText("已入错题本")).toBeVisible()
  await btn("错题本").click()
  await expect(btn("再练此题")).toBeVisible()
  await desktopShot(page, info, "mistakes-390")
  await btn("再练此题").click()
  await input.fill("需求增加而供给减少，形成短缺。")
  await reveal.click()
  await btn("我答对了").click()
  await expect(active.getByText("正确率 100%（1/1）")).toBeVisible()
  const mistakes = await (await request.get(path + "/forge/mistakes")).json()
  expect(mistakes).toMatchObject([{ retry_correct_count: 1, wrong_count: 1 }])
  await page.setViewportSize({ width: 1440, height: 1024 })
  await open(mockId)
  await btn("B. 过剩").click()
  await btn("下一题").click()
  await btn("正确").click()
  await btn("上一题").click()
  await expect(btn("B. 过剩")).toHaveAttribute("aria-pressed", "true")
  await btn("A. 短缺").click()
  await expect(active.locator(".sn-study-answer")).toHaveCount(0)
  await expect(active.getByText("供不应求。")).toHaveCount(0)
  await expect(page.locator('[data-forge-feed-id="' + mockId + '"]')).toContainText("共 2 题 · 待交卷")
  await desktopShot(page, info, "mock")
  await active.getByTestId("quiz-mock-submit-btn").click()
  await expect(active.getByText("正确率 100%（2/2）")).toBeVisible()
  await expect(active.getByText("供不应求。")).toBeVisible()
  await desktopShot(page, info, "mock-graded")
})

test("D2 课程首页、搜索与专注还原、笔记及对话草稿隔离", async ({ page, request, baseURL }, info) => {
  const title = "市场经济学导论 · 需求与供给的动态变化"
  const second = "独立的第二课程"
  const { id, headers, path } = await createCourse(request, baseURL!, title)
  const other = await createCourse(request, baseURL!, second)
  for (const root of [path, other.path]) {
    expect((await request.post(root + "/conversations", { headers, data: { title: "讨论市场均衡" } })).ok()).toBe(true)
  }
  const quiz = seedQuiz(info, id)
  await request.post(path + "/sources", { headers, multipart: {
    file: { name: "经济学期末重点与复习大纲.md", mimeType: "text/markdown", buffer: Buffer.from("# 均衡价格\n供给与需求") },
  } })
  await page.setViewportSize({ width: 1440, height: 1024 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  await expect(page.locator(".sn-start-hub-resume")).toBeVisible()
  await expect(page.locator('[data-forge-feed-id="' + quiz + '"]')).toBeVisible()
  await desktopShot(page, info, "home")
  const btn = (name: string) => page.getByRole("button", { name, exact: true })
  const search = page.getByRole("dialog", { name: "搜索课程内容" })
  await page.keyboard.press("Control+k")
  await expect(search.getByRole("textbox")).toBeFocused()
  await expect(search.getByText("即时验收测验")).toBeVisible()
  await desktopShot(page, info, "search")
  await search.getByRole("textbox").fill("期末重点")
  await page.keyboard.press("Enter")
  await expect(page.getByRole("tab", { name: /经济学期末/ })).toBeVisible()
  await btn("专注阅读").click()
  await expect(page.locator("#sn-studio-pane")).toBeHidden()
  await page.keyboard.press("Escape")
  await expect(page.locator("#sn-studio-pane")).toBeVisible()
  await btn("笔记").click()
  await page.getByRole("complementary", { name: "笔记列表" }).getByRole("button", { name: "新建笔记" }).click()
  await page.getByLabel("标题", { exact: true }).fill("价格上限课堂记录")
  await page.getByLabel("正文", { exact: true }).fill("市场均衡（Equilibrium）在供给量与需求量相等时出现。")
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  await page.route("**" + path + "/notes", async route => {
    if (route.request().method() !== "POST") return route.continue()
    const saved = await route.fetch()
    await held
    await route.fulfill({ response: saved })
  })
  await btn("创建笔记").click()
  try {
    await expect(page.getByText("保存中…", { exact: true })).toBeVisible()
    await expect(btn("创建笔记")).toBeDisabled()
  } finally {
    release()
  }
  await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  await desktopShot(page, info, "notes")
  const chat = page.getByRole("textbox", { name: "输入课程问题" })
  const openChat = async () => {
    await btn("搜索课程内容").click()
    await search.getByText("讨论市场均衡").click()
    await expect(chat).toBeVisible()
  }
  await openChat()
  await chat.fill("保留这一条问题草稿")
  await desktopShot(page, info, "draft")
  await chooseDesktopCourse(page, second)
  await openChat()
  await expect(chat).toHaveValue("")
  await chooseDesktopCourse(page, title)
  await page.reload()
  await chooseDesktopCourse(page, title)
  await openChat()
  await expect(chat).toHaveValue("保留这一条问题草稿")
  await btn("切换明暗").click()
  await btn("课程首页").click()
  await expect(page.locator(".sn-start-hub:visible")).toBeVisible()
  await desktopShot(page, info, "dark-home")
  await page.setViewportSize({ width: 390, height: 844 })
  await btn("搜索课程内容").click()
  await search.getByRole("textbox").fill("Equilibrium")
  await expect(search.getByText("价格上限课堂记录")).toBeVisible()
  await desktopShot(page, info, "search-390")
  await page.keyboard.press("Escape")
  await expect(btn("搜索课程内容")).toBeFocused()
  await desktopShot(page, info, "home-390")
  await page.route("**" + path + "/notes", route => route.fulfill({ status: 503 }), { times: 1 })
  await btn("搜索课程内容").click()
  await expect(search.getByRole("alert")).toContainText("暂时无法读取笔记")
  await search.getByRole("textbox").fill("期末重点")
  await expect(search.getByText("经济学期末重点与复习大纲.md")).toBeVisible()
  await desktopShot(page, info, "search-failure-390")
  await page.keyboard.press("Escape")
  await btn("搜索课程内容").click()
  await search.getByRole("textbox").fill("Equilibrium")
  await expect(search.getByText("价格上限课堂记录")).toBeVisible()
  await expect(search.getByRole("alert")).toHaveCount(0)
  await search.getByRole("textbox").fill("无匹配资料0203")
  await expect(search.getByRole("status")).toHaveText("当前课程没有匹配内容")
  await page.keyboard.press("Escape")
})

function seedDesktopBook(info: TestInfo, id: string) {
  const book = randomUUID()
  const chapter = randomUUID()
  seedRows(info, `INSERT INTO forge_books (id,notebook_id,title,status,created_at,updated_at)
    VALUES (?,?,'供需精讲','completed',datetime('now'),datetime('now'))`, [book, id])
  seedRows(info, `INSERT INTO forge_book_chapters (id,book_id,notebook_id,chapter_index,title,status,created_at,updated_at)
    VALUES (?,?,?,1,'供需均衡','ready',datetime('now'),datetime('now'))`, [chapter, book, id])
  for (const [index, type, content] of [
    [0, "intro", { summary_markdown: "需求曲线反映在各个价格下的购买意愿。" }],
    [1, "checkpoint_quiz", { questions: [{ id: "eq", question_type: "single_choice", stem: "均衡意味着什么？",
      options: ["A. 供求相等", "B. 永远短缺"], answer: "A", explanation: "比较供给量和需求量。" },
      { id: "essay", question_type: "short_answer", stem: "简述短缺。", options: [],
        answer: "需求量超过供给量。", explanation: "比较同一价格下的供需。" }] }],
    [2, "flashcards", { cards: [{ id: "def", card_type: "qa", front: "什么是均衡？", back: "供给与需求相等。" },
      { id: "price", card_type: "qa", front: "什么是价格上限？", back: "最高允许交易价格。" }] }],
  ]) {
    seedRows(info, `INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,content_json,created_at,updated_at)
      VALUES (?,?,?,?,?,?,?,datetime('now'),datetime('now'))`, [randomUUID(), chapter, book, id, index, type, JSON.stringify(content)])
  }
  return { book, chapter }
}

test("D2 教材确认判题与内嵌记忆卡键盘", async ({ page, request, baseURL }, info) => {
  const title = "供给与需求教材练习"
  const { id } = await createCourse(request, baseURL!, title)
  const { book } = seedDesktopBook(info, id)
  await page.addInitScript(() => {
    localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ instantGrade: false, accentColor: "sea" }))
    localStorage.setItem("examnotebook.studyBook.readerPrefs.v1", JSON.stringify({ layout: "scroll" }))
  })
  await page.setViewportSize({ width: 1440, height: 1024 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  await page.locator('[data-forge-feed-id="' + book + '"]').click()
  await page.getByTestId("book-quiz-toggle-btn").click()
  const opts = page.getByTestId("book-quiz-opts-eq")
  await opts.getByText("B. 永远短缺").click()
  await expect(page.locator(".sn-book-quiz-result")).toHaveCount(0)
  await opts.getByText("A. 供求相等").click()
  await page.getByRole("button", { name: "确认答案" }).click()
  await expect(page.locator(".sn-book-quiz-result")).toContainText("回答正确")
  const reveal = page.getByRole("button", { name: "核对参考答案" })
  await expect(reveal).toBeDisabled()
  await page.getByRole("textbox", { name: "我的答案" }).fill("市场供不应求")
  await expect(page.getByText("需求量超过供给量。")).toHaveCount(0)
  await page.route("**/books/" + book + "/reader-state", route =>
    route.request().postDataJSON()?.quiz_answers
      ? route.fulfill({ status: 503 })
      : route.continue(), { times: 1 })
  await reveal.click()
  await expect(page.getByText("练习作答未保存，请重新提交。")).toBeVisible()
  await expect(page.getByRole("textbox", { name: "我的答案" })).toHaveValue("市场供不应求")
  await reveal.click()
  await expect(page.getByText("需求量超过供给量。")).toBeVisible()
  await page.getByRole("button", { name: "我答对了" }).click()
  await expect(page.getByText("自评 · ✓ 回答正确")).toBeVisible()
  await desktopShot(page, info, "book-quiz")
  await page.getByTestId("book-flashcards-toggle-btn").click()
  const cards = page.locator(".sn-book-fc-face")
  await cards.first().press("Space")
  await expect(cards.first()).toContainText("供给与需求相等")
  await page.keyboard.press("ArrowRight")
  await expect(cards.nth(1)).toBeFocused()
  await desktopShot(page, info, "book-cards")
  await page.reload()
  await chooseDesktopCourse(page, title)
  await page.locator('[data-forge-feed-id="' + book + '"]').click()
  await page.getByTestId("book-quiz-toggle-btn").click()
  await expect(page.locator(".sn-book-quiz-result")).toContainText(["回答正确", "自评 · ✓ 回答正确"])
  await expect(page.getByRole("textbox", { name: "我的答案" })).toHaveValue("市场供不应求")
})

const syntheticDesktop = testWithMockChat("D2 本地模拟", [], (_, body) => ({
  chunks: JSON.stringify(body).includes("short_answer") ? [JSON.stringify({ questions: [{
    type: "short_answer", stem: "如何看待有效限价？", options: [], answer: "会导致短缺。",
    explanation: "实际成交价格受限。", knowledge_point: "价格干预", hint: "", source_citation: "",
  }] })] : ["价格与数量（Price and Quantity）共同决定市场均衡。\n\n", "设均衡时 $Q_d=Q_s$，则需求量恰好等于供给量。"],
  finishReason: "stop",
}))

syntheticDesktop("D2 模拟上游生成简答、任务与长回答排版", async ({ page, request, baseURL, upstream }, info) => {
  const title = "课程工作台生成验证"
  const { path, headers } = await createCourse(request, baseURL!, title)
  await request.post(path + "/conversations", { headers, data: { title: "供需问答" } })
  await page.setViewportSize({ width: 1440, height: 1024 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  await page.locator('[data-studio-item-id="quiz"]').click()
  const view = page.getByTestId("forge-quiz-view")
  await view.locator(".sn-custom-options > summary").click()
  await view.getByTestId("quiz-free-gen-toggle").getByRole("checkbox").check()
  await view.getByRole("button", { name: "全部归零" }).click()
  await view.getByRole("spinbutton", { name: "简答题" }).fill("1")
  await view.getByTestId("quiz-generate-btn").click()
  await expect.poll(() => upstream.requests.length).toBeGreaterThan(0)
  await desktopShot(page, info, "job")
  const quizzes = async () => (await request.get(path + "/forge/quizzes")).json()
  await expect.poll(async () => (await quizzes()).length, { timeout: 10000 }).toBe(1)
  const [quiz] = await quizzes()
  expect(quiz.questions[0]).toMatchObject({ type: "short_answer", answer: null, explanation: "" })
  const tools=page.getByRole("button",{name:"工具与成果",exact:true})
  if(await tools.isVisible()) await tools.click()
  await page.locator('[data-forge-feed-id="' + quiz.id + '"]').click()
  await expect(page.getByText("如何看待有效限价？").first()).toBeVisible()
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.getByTestId("left-conversations-drawer").getByRole("button", { name: /供需问答/ }).click()
  await page.getByTestId("composer-sources-trigger").click()
  await page.getByRole("radio", { name: "自由问答" }).click()
  await page.getByRole("button", { name: "关闭资料选择菜单" }).click()
  await page.getByRole("textbox", { name: "输入课程问题" }).fill("如何理解均衡？")
  await page.getByRole("button", { name: "发送", exact: true }).click()
  const reply = page.locator('[aria-label="助手回答"]').last()
  await expect(reply).toContainText("共同决定市场均衡")
  await expect(reply.locator("p").first()).toHaveCSS("font-family", /SNWenYuanSerifSC.*SimSun/)
  await expect(reply.locator(".katex .mathnormal").first()).toHaveCSS("font-family", /KaTeX/)
  await desktopShot(page, info, "chat")
  await page.setViewportSize({ width: 390, height: 844 })
  await desktopShot(page, info, "chat-390")
})

for (const width of [1440, 390, 1280]) test("D3 教材简答与工具栏 " + width, async ({ page, request, baseURL }, info) => {
  const title = "分页与失败恢复 " + width
  const { id } = await createCourse(request, baseURL!, title)
  const { book } = seedDesktopBook(info, id)
  await page.setViewportSize({ width, height: width === 390 ? 844 : 900 })
  if (width === 1280) await page.addInitScript(() => localStorage.setItem("examnotebook.studyBook.readerPrefs.v1",
    JSON.stringify({ layout: "scroll" })))
  if (width !== 1440) await page.addInitScript(() => localStorage.setItem("examnotebook.workspace.prefs.v1",
    JSON.stringify({ readingSize: 23, readingSpacing: 2.1, accentColor: "wine" })))
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  if (width === 390) await page.getByRole("button", { name: "Forge", exact: true }).click()
  await page.locator('[data-forge-feed-id="' + book + '"]').click()
  const layout = page.getByTestId("book-layout-toggle-btn")
  const toc = page.getByTestId("book-toc-toggle-btn")
  await expect(toc).toBeVisible()
  await expect(layout).toContainText(width === 1280 ? "滚动" : "单页")
  await desktopShot(page, info, "toolbar-" + width)
  const t = (await toc.boundingBox())!, l = (await layout.boundingBox())!
  expect(t.x + t.width <= l.x || t.y + t.height <= l.y).toBe(true)
  await layout.click()
  await expect(page.getByTestId("book-layout-popover")).toBeInViewport()
  await layout.click()
  await page.getByTestId("book-quiz-toggle-btn").click()
  const input = page.getByRole("textbox", { name: "我的答案" })
  await input.fill("保留输入")
  const retry = page.getByRole("button", { name: "核对参考答案" })
  await page.route("**/books/" + book + "/reader-state", route =>
    route.request().postDataJSON()?.quiz_answers ? route.fulfill({ status: 503 }) : route.continue(), { times: 1 })
  await retry.click({ timeout: 4500 })
  const error = page.getByText("练习作答未保存，请重新提交。")
  await expect(error).toBeInViewport({ ratio: 0.95 })
  await expect(input).toHaveValue("保留输入")
  await desktopShot(page, info, "failed-" + width)
  await expect(retry).toBeInViewport({ ratio: 0.95, timeout: 2500 })
  await expect(input).toBeInViewport({ ratio: 0.6 })
  await expect(retry).toBeFocused()
  await retry.press("Enter")
  await expect(error).toBeHidden()
  await page.getByRole("button", { name: "我答对了" }).click({ timeout: 4500 })
  await expect(page.getByText("自评 · ✓ 回答正确")).toBeInViewport()
  await desktopShot(page, info, "recovered-" + width)
})

function seedPublication(info: TestInfo, id: string) {
  const book = randomUUID()
  seedRows(info, `INSERT INTO forge_books (id,notebook_id,title,status,created_at,updated_at)
    VALUES (?,?,'微观经济学 · 供求理论','completed',datetime('now'),datetime('now'))`, [book, id])
  const figure = JSON.stringify({
    title: "不同价格下的供求量", type: "line", categories: ["10 元", "15 元", "20 元", "25 元", "30 元"],
    series: [{ name: "需求 Demand", values: [80, 70, 60, 50, 40] }, { name: "供给 Supply", values: [40, 50, 60, 70, 80] }],
  })
  const content = [
    ["市场均衡与价格变动", [
      ["均衡点的确定", [
        "均衡价格使需求量等于供给量。供给或需求变化时，均衡点随之移动。",
        "设需求函数为 $Q_d=100-2P$，供给函数为 $Q_s=20+2P$。联立可得均衡价格 $P=20$，均衡数量 $Q=60$。",
        "| 价格 Price | 需求量 Demand | 供给量 Supply | 市场状态 |\n|---|---|---|---|\n| 15 | 70 | 50 | 短缺 |\n| 20 | 60 | 60 | 均衡 |\n| 25 | 50 | 70 | 过剩 |",
        "```chart\n" + figure + "\n```",
        "图 1　供需曲线的交点对应均衡价格。价格低于均衡值时，需求量高于供给量，市场出现短缺。",
      ]],
      ["需求曲线的移动", [
        "若需求变为 $Q_d=120-2P$，则新的均衡价格为 25，均衡数量为 70。",
        "从比较静态的角度看，供给曲线保持不变。新旧两点之间的差异反映了需求外移的影响。",
        "```mermaid\nflowchart LR\nA[收入增加] --> B[需求曲线右移] --> C[均衡价格提高]\nB --> D[均衡数量增加]\n```",
        "图 2　正常品需求变化引发的连锁反应。箭头表示因果方向，并不意味着价格与数量之间存在简单的正比关系。",
      ]],
    ]],
    ["价格管制与弹性", [
      ["最高限价的约束条件", [
        "当最高限价低于市场均衡价格时，生产者愿意出售的数量下降，而消费者希望购买的数量增加。",
        "若最高限价为 15 元，代入第一章的供需方程，得到短缺量 $70-50=20$。",
        "短缺并不等于实际成交量。若不存在配给损耗，市场至多能成交 50 件。",
        "观察限价政策时需要区分实际成交价格、排队时间与其他非货币成本。",
      ]],
      ["弧弹性的计算", [
        "采用中点法时，用平均价格和平均数量分别作为分母。这样可以消除计算方向不同带来的差异。",
        "$$\\varepsilon=\\frac{\\Delta Q}{\\Delta P}\\cdot\\frac{P_1+P_2}{Q_1+Q_2}$$",
        "以需求曲线为例，价格从 15 上升到 20，需求量从 70 下降至 60。代入中点公式即可比较价格与数量变化的相对幅度。",
        "复习时，先在图上标出两个端点，再说明变动发生在同一条曲线上还是两条曲线之间。",
      ]],
    ]],
  ] as const
  for (const [i, [title, blocks]] of content.entries()) {
    const chapter = randomUUID()
    seedRows(info, `INSERT INTO forge_book_chapters (id,book_id,notebook_id,chapter_index,title,status,created_at,updated_at)
      VALUES (?,?,?,?,?,'ready',datetime('now'),datetime('now'))`, [chapter, book, id, i + 1, title])
    for (const [j, [name, paragraphs]] of blocks.entries()) {
      seedRows(info, `INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,title,content_json,created_at,updated_at)
        VALUES (?,?,?,?,?,'concept',?,?,datetime('now'),datetime('now'))`,
      [randomUUID(), chapter, book, id, j, name, JSON.stringify({ markdown: paragraphs.join("\n\n") })])
    }
  }
  return book
}

test("D3 三种讲义真实预览下载及试卷隔离", async ({ page, request, baseURL }, info) => {
  test.setTimeout(100000)
  const title = "讲义与出版"
  const { id, path } = await createCourse(request, baseURL!, title)
  const book = seedPublication(info, id)
  await page.addInitScript(() => {
    localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ readingPaper: "warm", accentColor: "sea" }))
    localStorage.setItem("examnotebook.studyBook.readerPrefs.v1", JSON.stringify({ layout: "scroll" }))
  })
  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  await page.locator('[data-forge-feed-id="' + book + '"]').click()
  await expect(page.locator(".sn-book-paper-prose .katex").first()).toBeVisible()
  await expect(page.locator(".sn-book-paper-prose table")).toBeVisible()
  await expect(page.locator(".sn-v4-echarts-host canvas").first()).toBeVisible()
  await desktopShot(page, info, "reading")
  await page.getByTestId("book-tools-toggle-btn").click()
  await page.getByTestId("book-export-pdf-btn").click()
  const dialog = page.getByRole("dialog", { name: "导出讲义" })
  const button = (name: string) => dialog.getByRole("button", { name, exact: true })
  await page.route("**/books/" + book + "/export?format=pdf**", route => route.fulfill({ status: 503 }), { times: 1 })
  await button("预览排版").click()
  await expect(dialog.getByText("讲义排版失败，请重试。")).toBeVisible()
  await desktopShot(page, info, "preview-retry")
  for (const [mode, label] of [["standard", "标准出版"], ["theme", "跟随主题"], ["mono", "简约黑白"]]) {
    await dialog.getByRole("button", { name: new RegExp(label) }).click()
    await desktopShot(page, info, "settings-" + mode)
    const [resp] = await Promise.all([
      page.waitForResponse(r => r.url().includes("/export?format=pdf") && r.url().includes("style=" + mode)),
      button("预览排版").click(),
    ])
    expect(resp.status()).toBe(200)
    expect(resp.headers()["x-forge-pdf-fallback"]).toBe("none")
    await expect(dialog.getByLabel("当前页码")).toBeEnabled({ timeout: 12000 }).catch(async e => {
      await desktopShot(page, info, "error-" + mode)
      throw e
    })
    await expect(dialog.locator("canvas").first()).toBeVisible()
    await desktopShot(page, info, "preview-" + mode)
    const [download] = await Promise.all([page.waitForEvent("download"), button("下载 PDF").click()])
    const file = info.outputPath(mode + ".pdf")
    await download.saveAs(file)
    expect(readFileSync(file).equals(await resp.body())).toBe(true)
    await button("导出设置").click()
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await dialog.getByLabel("仅导出当前章").check()
  await desktopShot(page, info, "settings-390")
  await button("预览排版").click()
  await expect(dialog.getByLabel("当前页码")).toBeEnabled({ timeout: 12000 })
  await desktopShot(page, info, "preview-390")
  const [chapter] = await Promise.all([page.waitForEvent("download"), button("下载 PDF").click()])
  await chapter.saveAs(info.outputPath("chapter.pdf"))
  await button("关闭讲义").click()

  const exam = seedExam(info, id)
  const diagram = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 125"><path d="M35 10 V110 H390 M45 15 L350 105 M45 100 L350 15" stroke="black" fill="none" stroke-width="2"/><text x="356" y="22">S</text><text x="356" y="107">D</text></svg>'
  const questions = Array.from({ length: 14 }, (_, i) =>
    "**" + (i + 1) + ".** 若需求函数 $Q_d=" + (100 + 2*i) + "-2P$，供给函数 $Q_s=20+2P$，求均衡价格和数量，并说明推导步骤。")
  questions.splice(1, 0, "```svg\n" + diagram + "\n```")
  const keys = Array.from({ length: 14 }, (_, i) => "**" + (i + 1) + ".** 解析专用标记 · 令供求相等，解得 $P=" + (20 + i / 2) + "$。")
  seedRows(info, "UPDATE forge_assets SET content_markdown=? WHERE id=? AND notebook_id=?",
    [["# 微观经济学模拟试卷", "## 一、计算题", ...questions, "## 参考答案与解析", ...keys].join("\n\n"), exam, id])
  for (const mode of ["student", "teacher"]) {
    const resp = await request.get(path + "/forge/exams/" + exam + "/pdf?mode=" + mode)
    expect(resp.ok()).toBe(true)
    const out = info.outputPath(mode + ".pdf")
    writeFileSync(out, await resp.body())
    const text = execFileSync(process.env.EXAMNOTEBOOK_TEST_PYTHON || fileURLToPath(new URL("../../.venv/Scripts/python.exe", import.meta.url)), [
      "-X", "utf8", "-c", "from pypdf import PdfReader;import sys;print(''.join(p.extract_text() for p in PdfReader(sys.argv[1]).pages))", out,
    ], { encoding: "utf8", env: { ...process.env, PYTHONIOENCODING: "utf-8" } }).replace(/\s/g, "")
    expect(text.includes("解析专用标记")).toBe(mode === "teacher")
  }
})

test("D3 大字号图表分栏重排、暗色交互与导图", async ({ page, request, baseURL }, info) => {
  const title = "可视化课堂"
  const { id } = await createCourse(request, baseURL!, title)
  const book = seedPublication(info, id)
  const map = randomUUID()
  seedRows(info, "INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,created_at,updated_at) VALUES (?,?,'mindmap','学习图谱',?,datetime('now'),datetime('now'))",
    [map, id, "# 市场均衡 Equilibrium\n## 供给 Supply\n- 成本下降\n- 生产者增加\n## 需求 Demand\n- 收入提高导致正常品需求曲线右移"])
  const values = [80, 70, 60, 50, 40, 30, 20, 10]
  const data = JSON.stringify({
    type: "line", title: "需求量变化趋势", categories: values.map(v => "收入水平变化后的预计需求量 " + v),
    series: [{ name: "预计需求量 Demand", values }, { name: "供给量 Supply", values: [...values].reverse() }],
  })
  const markdown = [
    "~~~chart\n" + data + "\n~~~",
    '~~~widget\n<!-- meta {"title":"市场模型","height":280,"libs":["echarts"]} -->',
    '<div id="plot" style="height:200px;width:100%"></div><button id="more">切换</button>',
    '<script>const c=echarts.init(document.getElementById("plot")); c.setOption({tooltip:{},xAxis:{type:"category",data:["供给","需求"]},yAxis:{},series:[{type:"bar",data:[12,23]}]});',
    'document.getElementById("more").onclick=function(){c.setOption({series:[{data:[23,12]}]});this.textContent="已切换"}</script>\n~~~',
  ].join("\n\n").replaceAll("~~~", "\x60\x60\x60")
  seedRows(info, "INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,title,content_json,created_at,updated_at) SELECT ?,id,book_id,notebook_id,2,'concept','图表实验',?,datetime('now'),datetime('now') FROM forge_book_chapters WHERE book_id=? AND chapter_index=1",
    [randomUUID(), JSON.stringify({ markdown }), book])
  await page.addInitScript(() => {
    localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify({ readingSize: 23, accentColor: "wine", readingPaper: "warm" }))
    localStorage.setItem("examnotebook.studyBook.readerPrefs.v1", JSON.stringify({ layout: "scroll" }))
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  const feed = (key: string) => page.locator('[data-forge-feed-id="' + key + '"]')
  await feed(book).click()
  const theme = page.getByRole("button", { name: "切换明暗", exact: true })
  const resize = page.getByLabel("调整来源栏宽度", { exact: true })
  await expect(page.locator(".sn-book-paper-prose .katex .mathnormal").first()).toHaveCSS("font-family", /KaTeX/)
  await expect(page.locator(".sn-book-paper-prose th").first()).toHaveCSS("font-family", /"SNTimesNative", "SNTimesCompat", "Times New Roman", Times, Georgia, "SNWenYuanSerifSC"/)
  const bookThFont = await page.locator(".sn-book-paper-prose th").first().evaluate(el => getComputedStyle(el).fontFamily)
  expect(bookThFont.indexOf("SNTimesNative")).toBeGreaterThanOrEqual(0)
  expect(bookThFont.indexOf("SNTimesNative")).toBeLessThan(bookThFont.indexOf("SNTimesCompat"))
  expect(bookThFont.indexOf("SNTimesCompat")).toBeLessThan(bookThFont.indexOf("Times New Roman"))
  const latinFontsCss = readFileSync(fileURLToPath(new URL("../src/workspace/fonts/latin-fonts.css", import.meta.url)), "utf8")
  expect(latinFontsCss).toContain('local("TimesNewRomanPSMT")')
  expect(latinFontsCss).toContain("/fonts/tex-gyre-termes/termes-400.woff2")
  expect(latinFontsCss).not.toContain('local("Times New Roman")')
  await resize.press("ArrowRight")
  const mermaid = page.locator(".sn-v4-mermaid")
  await expect(mermaid.locator("svg").first()).toBeVisible()
  await mermaid.getByRole("button", { name: /放大/ }).click()
  await page.locator(".sn-v4-mermaid-lightbox").getByLabel("放大", { exact: true }).click()
  await desktopShot(page, info, "diagram")
  await page.keyboard.press("Escape")
  const chart = page.locator(".sn-chart-scroll").last()
  await chart.scrollIntoViewIfNeeded()
  await expect(chart.locator("canvas").first()).toBeVisible()
  const legend = page.getByRole("button", { name: "预计需求量 Demand" })
  await legend.click()
  await expect(legend).toHaveAttribute("aria-pressed", "false")
  await legend.click()
  await chart.press("ArrowRight")
  await expect.poll(() => chart.evaluate(el => el.scrollLeft)).toBeGreaterThan(0)
  await desktopShot(page, info, "chart")
  const widget = page.frameLocator(".sn-v4-widget iframe")
  await widget.getByRole("button", { name: "切换" }).click({ timeout: 8000 })
  await theme.click()
  await expect(widget.locator("html")).toHaveAttribute("data-theme", "dark")
  await expect(widget.locator("#more")).toHaveText("已切换")
  await page.setViewportSize({ width: 390, height: 844 })
  await page.locator(".sn-v4-widget iframe").scrollIntoViewIfNeeded()
  await expect(widget.locator("canvas").first()).toBeVisible()
  await expect.poll(() => widget.locator("#plot").evaluate(el =>
    Math.abs(el.clientWidth - el.querySelector("canvas")!.clientWidth))).toBeLessThan(2)
  await desktopShot(page, info, "widget-390")
  await chart.scrollIntoViewIfNeeded()
  await chart.evaluate(el => { el.scrollLeft = el.scrollWidth })
  await desktopShot(page, info, "chart-390")
  const table = page.getByRole("region", { name: "表格", exact: true })
  await table.scrollIntoViewIfNeeded()
  await table.press("ArrowRight")
  await expect.poll(() => table.evaluate(el => el.scrollLeft)).toBeGreaterThan(0)
  await desktopShot(page, info, "table-390")
  await page.setViewportSize({ width: 1440, height: 900 })
  await feed(map).click()
  const node = page.getByTestId("mindmap-canvas").getByText("供给 Supply", { exact: true }).first()
  await expect(node).toBeVisible()
  await resize.press("ArrowLeft")
  await desktopShot(page, info, "map-dark")
  await theme.click()
  await expect(node).toBeVisible()
  await desktopShot(page, info, "map-light")
})

const chatDesk = testWithMockChat("本地模拟", [
  "**需求增加时，均衡价格和均衡数量都会上升。**\n\n",
  "以校园咖啡店为例。期末复习期间，同样的价格能吸引更多人购买，需求曲线向右移动。\n\n",
  "| 市场状态 | 均衡价格 | 每天售出 |\n| --- | --- | --- |\n| 平时 | 12 元 | 80 杯 |\n| 复习周 | 14 元 | 100 杯 |\n\n",
  "新的均衡仍满足 $Q_d(P)=Q_s(P)$。表中的变化以供给曲线保持不变为前提。",
])

chatDesk("C3.1 首页、等高工具、真实会话与窄屏导航", async ({ page, request, baseURL, upstream }, info) => {
  const title = "微观经济学会话"
  const { id, path, headers } = await createCourse(request, baseURL!, title)
  const {book}=seedDesktopBook(info,id)
  seedQuiz(info, id)
  const filename = "第三章 市场需求、供给与均衡价格的决定及其在现实中的应用.md"
  expect((await request.post(path + "/sources", { headers, multipart: {
    file: { name: filename, mimeType: "text/markdown", buffer: Buffer.from("# 市场均衡\n均衡时，供给与需求相等。") },
  } })).ok()).toBeTruthy()
  const topic = "需求增加对均衡的影响"
  expect((await request.post(path + "/conversations", { headers, data: { title: topic } })).ok()).toBeTruthy()
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  const home = page.getByTestId("course-start-hub")
  const tiles = page.locator(".sn-forge-tool-tile:visible")
  await expect(tiles).toHaveCount(4)
  await page.locator(".sn-home-tools summary").click()
  await expect(tiles).toHaveCount(9)
  expect(new Set(await tiles.evaluateAll(nodes => nodes.map(n => n.clientHeight))).size).toBe(1)
  await page.locator(".sn-home-tools summary").click()
  await expect(home.locator(".sn-course-art")).toBeVisible()
  await home.getByTitle("隐藏课程插画").click()
  await expect(home.locator(".sn-course-art")).toHaveCount(0)
  await home.getByTitle("显示课程插画").click()
  await expect(page.locator(".sn-sources-filename").filter({ hasText: filename })).toBeVisible()
  await expect(page.getByLabel("教材已读章节")).toBeVisible()
  await expect(page.getByRole("button", { name: "错题本", exact: true })).toBeVisible()
  await expect(page.getByRole("button", { name: "收藏夹", exact: true })).toBeVisible()
  const expectedBlue = await home.locator(".sn-home-recent button", { hasText: topic }).locator("svg").evaluate(el => getComputedStyle(el).stroke)
  await page.getByRole("button", { name: "搜索课程内容" }).click()
  const searchDialog = page.getByRole("dialog", { name: "搜索课程内容" })
  await expect(searchDialog.locator(".sn-search-list button", { hasText: topic }).locator("svg")).toHaveCSS("stroke", expectedBlue)
  await page.keyboard.press("Escape")
  await desktopShot(page, info, "home")
  await home.locator(".sn-home-recent").getByText(topic).click()
  await page.getByTestId("composer-sources-trigger").click()
  await page.getByRole("radio", { name: "自由问答" }).click()
  await page.getByRole("button", { name: "关闭资料选择菜单" }).click()
  const input = page.getByRole("textbox", { name: "输入课程问题" })
  await input.fill("需求增加会怎样改变市场均衡？请举例说明。")
  await page.getByRole("button", { name: "发送", exact: true }).click()
  await expect(page.locator('[aria-label="助手回答"] table')).toContainText("复习周")
  await expect(page.locator('[aria-label="助手回答"] .katex').first()).toBeVisible()
  expect(upstream.requests.at(-1)?.body.model).toBe("mock-v4-chat")
  await desktopShot(page, info, "chat")
  const footerActions = page.locator('[aria-label="助手回答"] .sn-v4-footer-actions')
  for (const label of ["复制", "重新生成", "保存到笔记", "创建分支", "更多回答操作"]) {
    const btn = footerActions.getByRole("button", { name: label, exact: true })
    await expect(btn).toBeVisible()
    expect(await btn.getAttribute("title")).toBeTruthy()
  }
  const moreAnswerBtn = footerActions.getByRole("button", { name: "更多回答操作", exact: true })
  await moreAnswerBtn.click()
  const answerMenu = page.getByRole("dialog", { name: "更多回答操作" })
  await expect(answerMenu.getByRole("button", { name: "存为闪卡", exact: true })).toBeVisible()
  await expect(answerMenu.getByRole("button", { name: "收入错题本", exact: true })).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(answerMenu).toHaveCount(0)
  await expect(moreAnswerBtn).toBeFocused()
  const model = page.getByTestId("composer-model-trigger")
  await model.click()
  const search = page.getByRole("searchbox", { name: "搜索模型或厂商" })
  await search.fill("不存在的平台")
  await expect(page.getByText("没有匹配的已启用模型")).toBeVisible()
  await search.fill("本地")
  await expect(page.locator(".sn-hub-model-opt")).toHaveCount(1)
  await desktopShot(page, info, "model")
  await page.keyboard.press("Escape")
  await expect(search).toBeHidden()
  await page.getByTitle("全屏阅读回答").click()
  await expect(page.getByTitle("退出全屏")).toBeVisible()
  await page.getByTitle("退出全屏").click()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(input).toBeInViewport()
  await expect(page.locator(".fusion-model").getByTestId("composer-model-trigger")).toBeVisible()
  await expect(page.locator(".sn-topbar")).toBeVisible()
  await desktopShot(page, info, "phone")
  const mobileFooterBoxes = await footerActions.locator("button").evaluateAll(nodes =>
    nodes.map(n => n.getBoundingClientRect()).map(r => ({ x: r.x, y: r.y, w: r.width, h: r.height })),
  )
  expect(mobileFooterBoxes).toHaveLength(5)
  expect(new Set(mobileFooterBoxes.map(b => Math.round(b.y))).size).toBe(1)
  for (const box of mobileFooterBoxes) {
    expect(box.w).toBeGreaterThanOrEqual(44)
    expect(box.h).toBeGreaterThanOrEqual(44)
    expect(box.x).toBeGreaterThanOrEqual(0)
    expect(box.x + box.w).toBeLessThanOrEqual(390)
  }
  await page.getByTestId("composer-tools-trigger").click()
  await expect(page.getByRole("dialog", { name: "可视化与学习工具箱" })).toBeInViewport()
  await page.keyboard.press("Escape")
  await page.getByTestId("composer-sources-trigger").click()
  await expect(page.getByRole("region", { name: "课程资料与回答依据" })).toBeInViewport()
  await desktopShot(page, info, "sources")
  await page.keyboard.press("Escape")
  await page.locator(".sn-context-pill").click()
  await expect(page.getByRole("dialog", {name: "上下文窗口用量与压缩"})).toBeInViewport()
  await page.keyboard.press("Escape")
  await input.fill("供给减少呢？")
  await page.setViewportSize({ width: 390, height: 552 })
  await expect(page.locator(".sn-mobile-nav")).toBeHidden()
  await expect(input).toBeInViewport()
  await expect(page.getByRole("button", { name: "发送", exact: true })).toBeInViewport()
  await desktopShot(page, info, "short")
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.locator(".sn-mobile-nav")).toBeVisible()
  await page.reload()
  await expect(input).toHaveValue("供给减少呢？")
  await expect(page.locator('[aria-label="助手回答"] table')).toContainText("复习周")
  await page.getByRole("button", { name: "更多对话操作" }).click()
  await page.getByText("显示或收起工作区标签").click()
  await expect(page.locator(".sn-topbar")).toBeVisible()
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByRole("tab", { name: /^对话/ }).click()
  await expect(page.locator(".sn-conv-drawer-row.is-active")).toContainText("草稿")
  await input.fill("")
  await expect(page.locator(".sn-conv-drawer-row.is-active")).not.toContainText("草稿")
  await page.getByRole("tab", { name: /^来源/ }).click()
  await page.locator('[data-forge-feed-id="'+book+'"]').click()
  await expect(page.getByText("需求曲线反映在各个价格下的购买意愿。").first()).toBeVisible()
})

test("C3.1 常用工具偏好与紧凑工作台恢复", async ({ page, request, baseURL }, info) => {
  const title = "计算机组成原理"
  const {id} = await createCourse(request, baseURL!, title)
  seedDesktopBook(info, id)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  const configure = page.getByTitle("自定义常用工具")
  const tools = page.locator(".sn-forge-tool-tile:visible")
  await configure.click()
  const dialog = page.getByRole("dialog", { name: "常用生成工具" })
  const action = (name: string) => dialog.getByRole("button", { name, exact: true }).click()
  await action("全部显示")
  await expect(tools).toHaveCount(9)
  await action("全部收起")
  await expect(tools).toHaveCount(0)
  const options = dialog.getByRole("checkbox")
  await options.first().check()
  await options.last().check()
  const last = await tools.last().getAttribute("data-studio-item-id")
  await dialog.locator("input:checked").last().press("ArrowUp")
  await action("完成")
  // A new desktop process uses a new origin, with no previous local preferences.
  await page.evaluate(() => localStorage.removeItem("examnotebook.workspace.prefs.v1"))
  await page.reload()
  await expect(tools).toHaveCount(2)
  await expect(tools.first()).toHaveAttribute("data-studio-item-id", last!)
  await configure.click()
  await action("恢复默认")
  await action("完成")
  await expect(tools).toHaveCount(4)
  await page.setViewportSize({ width: 768, height: 1024 })
  await expect(page.locator(".sn-mobile-nav")).toBeVisible()
  await expect(page.locator("#sn-studio-pane")).toBeHidden()
  await desktopShot(page, info, "tablet")
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(page.locator("#sn-studio-pane")).toBeVisible()
  await expect(page.locator("#sn-sources-pane")).toBeVisible()
})

test("C3.1 九项本地结构预览、切页与试卷草稿", async ({ page, request, baseURL }, info) => {
  const title = "数据库系统设计"
  const { headers, path } = await createCourse(request, baseURL!, title)
  for (const name of ["第三章 SQL 查询讲义.md", "期末真题及评分标准.md"]) {
    expect((await request.post(path + "/sources", { headers, multipart: {
      file: { name, mimeType: "text/markdown", buffer: Buffer.from(name + "\n# SQL 查询\n选择题 10 题，每题 2 分。") },
    } })).ok()).toBeTruthy()
  }
  await page.setViewportSize({width:1440,height:900})
  await page.route("**/api/v1/forge/models*", route => route.fulfill({ json: {
    available: true, default_key: "fixture", models: [{
      key: "fixture", provider_kind: "hub", provider_id: "fixture",
      provider_name: "模拟 API", model_id: "o4-mini", display_name: "o4-mini", reasoning_efforts: ["low", "medium", "high"],
    }],
  } }))
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  const sent: string[] = []
  page.on("request", req => {
    if (req.method() === "POST" && req.url().includes("/forge/")) sent.push(req.url())
  })
  const rail = page.locator("#sn-studio-pane")
  const open = async (id: string) => {
    const btn = rail.locator('[data-studio-item-id="' + id + '"]')
    if (await rail.getByText("工具与成果").isVisible()) await rail.getByText("工具与成果").click()
    if (!await btn.isVisible()) await rail.locator(".sn-home-tools summary").click()
    await btn.click()
  }
  for (const [id,kind] of Object.entries({"exam-paper":"exam","study-book":"book",quiz:"quiz",
    flashcards:"cards", report:"report",mindmap:"map",slides:"slides",audio:"audio","interactive-html":"html"})) {
    await open(id)
    const preview = rail.locator('.sn-plan[data-kind="' + kind + '"]')
    await expect(preview).toBeVisible()
    const form = page.locator(".sn-plan-form:visible")
    await expect(form.locator(".sn-forge-model-picker")).toHaveCount(kind === "audio" ? 2 : 1)
    await expect(form.locator(":scope > .sn-forge-model-picker")).toBeInViewport()
    await expect(form.locator("details.sn-plan-model:not(:has(input[type=checkbox]))")).toHaveCount(0)
    if (kind === "audio") await expect(form.getByTestId("audio-tts-model-picker")).toBeInViewport()
    await expect(form.getByTestId("forge-model-trigger")).toBeInViewport()
    if (process.env.MODEL_TOP_OUTPUT && (kind === "exam" || kind === "book")) {
      const dark = kind === "book"
      if (dark) await page.getByRole("button", { name: "切换明暗", exact: true }).click()
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", dark ? "dark" : "light")
      await page.screenshot({ path: join(process.env.MODEL_TOP_OUTPUT,
        dark ? "02_forge_model_top_dark.png" : "01_forge_model_top_light.png"), animations: "disabled" })
    }
    await expect(form.locator(".sn-plan-submit")).toBeInViewport()
    if (kind === "exam") {
      await form.getByText("本地检查真题线索").click()
      await expect(form.getByRole("status").filter({hasText:"可能含真题或考纲"})).toContainText("期末真题")
      await desktopShot(page, info, "exam")
      await form.getByText("自定义题型与分值", {exact:true}).click()
      await expect(preview).toContainText("合计")
      await form.locator(".sn-custom-options > summary").click()
      await form.getByTestId("exam-extra-prompt").fill("优先考察子查询")
    }
    if (kind === "slides") await desktopShot(page, info, "slides")
  }
  await page.getByRole("tab", {name:/模拟试卷/}).first().click()
  await expect(page.locator(".sn-plan-form:visible").getByTestId("exam-extra-prompt")).toHaveValue("优先考察子查询")
  expect(sent).toEqual([])
})

test("C3.1 设置搜索、配色失败重试与手机返回", async ({ page, request, baseURL }, info) => {
  const title = "数据库 SQL"
  await createCourse(request, baseURL!, title)
  await page.setViewportSize({width:1440,height:900})
  await page.goto("/")
  await chooseDesktopCourse(page, title)
  await page.getByRole("button", {name:"设置",exact:true}).click()
  const search = page.getByRole("searchbox",{name:"搜索设置"})
  await search.fill("sql")
  await search.press("Enter")
  const code = page.getByTestId("code-palette-settings")
  await expect(code.getByTestId("code-palette-preview")).toBeVisible()
  await search.clear()
  await desktopShot(page,info,"settings")
  await page.route("**/api/v1/settings/code-palette", route => route.request().method() === "PUT"
    ? route.fulfill({ status:503, json:{detail:"合成故障"} }) : route.continue())
  await code.getByLabel("启用代码配色").uncheck()
  await expect(code.getByRole("alert")).toContainText("未保存")
  await page.unroute("**/api/v1/settings/code-palette")
  await code.getByText("重试保存").click()
  await expect(code.getByRole("alert")).toHaveCount(0)
  await page.setViewportSize({width:390,height:844})
  await page.getByRole("button",{name:"返回设置列表"}).click()
  await page.getByRole("tab",{name:"存储",exact:true}).click()
  await expect(page.getByTestId("storage-current-path")).toBeVisible()
  await page.getByRole("button",{name:"返回设置列表"}).click()
  await desktopShot(page,info,"settings-phone")
})

test("C31 教材关系图边标、阅读工具与重排", async ({page, request, baseURL}, info) => {
  const title = "数据库系统"
  const {id, path, headers} = await createCourse(request,baseURL!,title)
  const response = await request.post(path + "/sources", {headers, multipart:{
    file:{name:"运动会数据库.md", mimeType:"text/markdown", buffer:Buffer.from("# 运动会数据库\n运动员号与项目号共同标识一次报名。")},
  }})
  expect(response.status()).toBe(201)
  const source = await response.json()
  const book = seedPublication(info,id)
  seedRows(info,"UPDATE forge_books SET title='数据库系统精讲' WHERE id=?", [book])
  seedRows(info,"UPDATE forge_book_chapters SET title='关系模型与关系代数' WHERE book_id=? AND chapter_index=1", [book])
  const markdown = [
    "参加表中的「运动员号」指向运动员表的主键，「项目号」指向比赛项目表的主键。这两个字段分别是参加表的外键，组合起来还能唯一标识一次报名。",
    "```mermaid\nflowchart TD\nA[参加表] -->|运动员号| B[运动员表]\nA -->|项目号| C[比赛项目表]\nB -->|班级号| D[班级表]\n```",
    "如果用 $R(A,B)$ 表示参加表，那么在不允许重复报名时，联合主键为 $\\{A,B\\}$。",
    `[查看运动会数据库原文](sn-source://${source.id})`,
    "```mermaid\nflowchart LR\nA[Enrollment] -->|运动员编号 Athlete registration identifier 运动员号| B[运动员表]\n```",
  ].join("\n\n")
  seedRows(info, "UPDATE forge_book_blocks SET title='从一张报名表说起',content_json=?,source_refs_json=? WHERE book_id=? AND block_index=0",
    [JSON.stringify({markdown}), JSON.stringify(["运动会数据库.md", "无法确定的书名"]), book])
  await page.addInitScript(() => {
    localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({readingSize:19,readingPaper:"warm",accentColor:"wine"}))
    localStorage.setItem("examnotebook.studyBook.readerPrefs.v1",JSON.stringify({layout:"scroll"}))
  })
  await page.setViewportSize({width:1440,height:900})
  await page.goto("/")
  await chooseDesktopCourse(page,title)
  await page.locator('[data-forge-feed-id="'+book+'"]').click()
  const graph = page.locator(".sn-v4-mermaid").first()
  await expect(graph.locator(".sn-v4-mermaid-svg-wrap > svg")).toBeVisible()
  await page.evaluate(()=>document.fonts.ready)
  await desktopShot(page,info,"book")
  await graph.scrollIntoViewIfNeeded()
  await graph.screenshot({path:info.outputPath("graph.png")})
  const checkLabels = async (root: typeof graph, count = 3) => {
    const labels = root.locator("g.edgeLabel foreignObject")
    await expect(labels).toHaveCount(count)
    const sizes = await labels.evaluateAll(nodes => nodes.map(el => {
      const p = el.querySelector("p")!, rect = el.getBoundingClientRect(), range = new Range()
      range.selectNodeContents(p)
      const r = range.getBoundingClientRect()
      return { name: p.textContent, background: getComputedStyle(p).backgroundColor,
        clearance: Math.min(r.left-rect.left, rect.right-r.right, r.top-rect.top, rect.bottom-r.bottom) }
    }))
    for (const size of sizes) {
      expect(size.clearance, size.name!).toBeGreaterThanOrEqual(-.25)
      expect(size.background).toMatch(/^rgb\(/)
    }
    if (count === 3) expect(sizes.map(s => s.name)).toEqual(["运动员号","项目号","班级号"])
  }
  await checkLabels(graph)
  // Check painted strokes in both halves of each final 号, not just the DOM string.
  for (const label of await graph.locator("g.edgeLabel foreignObject").all()) {
    const cells = (await label.textContent())!.length
    const png = (await label.screenshot()).toString("base64")
    const halves = await page.evaluate(async ({png, cells}) => {
      const img = new Image()
      img.src = "data:image/png;base64," + png
      await img.decode()
      const canvas = document.createElement("canvas")
      const w = canvas.width = img.width, h = canvas.height = img.height
      const ctx = canvas.getContext("2d")!
      ctx.drawImage(img,0,0)
      const pixels = ctx.getImageData(0,0,w,h).data
      const counts = [0,0]
      for (let x = Math.ceil(w-w/cells); x < w-1; x++) {
        for (let y = 2; y < h-2; y++) {
          if (Math.abs(pixels[4*(y*w+x)] - pixels[4*(w+1)]) > 80) counts[Number(x >= w-w/cells/2)]++
        }
      }
      return counts
    }, {png, cells})
    expect(Math.min(...halves)).toBeGreaterThan(8)
  }
  const mixed = page.locator(".sn-v4-mermaid").nth(1)
  await checkLabels(mixed, 1)
  await mixed.screenshot({path:info.outputPath("mixed.png")})
  await graph.getByRole("button",{name:"增加图示比例"}).click()
  await checkLabels(graph)
  await graph.getByRole("button",{name:"放大",exact:true}).click()
  const dialog = page.locator(".sn-v4-mermaid-lightbox")
  await checkLabels(dialog)
  await desktopShot(page,info,"fullscreen")
  await page.keyboard.press("Escape")
  await graph.getByRole("button",{name:"恢复图示比例"}).click()
  const svg = graph.locator(".sn-v4-mermaid-svg-wrap > svg")
  const light = await svg.getAttribute("id")
  await page.getByRole("button",{name:"切换明暗",exact:true}).click()
  await expect(svg).not.toHaveAttribute("id",light!)
  await checkLabels(graph)
  await page.locator(".sn-book-paper-stage").evaluate(el => {el.scrollTop = 0})
  await desktopShot(page,info,"book-dark")
  const dark = await svg.getAttribute("id")
  await page.locator(".sn-workspace").evaluate(el => (el as HTMLElement).style.setProperty("--sn-study-size","23px"))
  await expect(svg).not.toHaveAttribute("id",dark!)
  await page.setViewportSize({width:390,height:844})
  await checkLabels(graph)
  await graph.scrollIntoViewIfNeeded()
  const stage = graph.locator(".sn-v4-mermaid-stage")
  await expect.poll(() => stage.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await expect(stage.locator("g.node > rect").first()).toHaveCSS("filter","none")
  await expect(stage.locator("g.node > rect").first()).toHaveCSS("rx","7px")
  await graph.getByRole("button",{name:"增加图示比例"}).click()
  await graph.getByRole("button",{name:"增加图示比例"}).click()
  await expect(graph.locator(".sn-v4-mermaid-hint")).toBeVisible()
  await checkLabels(graph)
  await desktopShot(page, info, "overflow-390")
  await graph.getByRole("button",{name:"恢复图示比例"}).click()
  await graph.scrollIntoViewIfNeeded()
  await desktopShot(page,info,"narrow")
  await checkLabels(mixed, 1)
  await page.setViewportSize({width:1440,height:900})
  await page.getByRole("button",{name:"教材专注"}).click()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-focus","true")
  await page.keyboard.press("Escape")
  await page.getByRole("button",{name:"收藏本章摘要"}).click()
  await expect(page.getByText("已将本章摘要加入本课收藏夹。")).toBeVisible()
  await page.locator(".sn-book-tri-btn").first().click()
  await page.getByRole("button", {name:"批注",exact:true}).first().click()
  const notes = page.locator(".sn-book-notes-strip").first()
  await notes.getByRole("textbox").fill("组合键能唯一标识报名")
  await notes.getByRole("button",{name:"保存批注"}).click()
  await expect(notes.getByText("组合键能唯一标识报名")).toBeVisible()
  await notes.getByRole("button",{name:"收起"}).click()
  await expect(notes).toBeHidden()
  await page.locator(".sn-book-note-pill").first().click()
  await expect(notes.getByText("组合键能唯一标识报名")).toBeVisible()
  await page.getByRole("button", {name:"查看运动会数据库原文"}).click()
  await expect(page.getByLabel("阅读：运动会数据库.md", {exact:true})).toBeVisible()
  await page.getByRole("button", {name:"返回教材"}).click()
  await expect(notes.getByText("组合键能唯一标识报名")).toBeVisible()
  await page.locator(".sn-book-source-pill").click()
  const refs = page.locator(".sn-book-source-list")
  await expect(refs).toContainText("无法确定的书名")
  await expect(refs.getByRole("button")).toHaveCount(1)
  await refs.getByRole("button",{name:"查看原文"}).click()
  await page.getByRole("button", {name:"返回教材"}).click()
  await page.getByRole("button", {name:"收藏夹", exact:true}).click()
  await expect(page.getByTestId("forge-bookmarks-view")).toContainText("关系模型与关系代数")
  await desktopShot(page,info,"bookmarks")
})

test("R11 隐藏导图切窄屏无 rbox 异常且重新可见尺寸正常", async ({ page, request, baseURL }, info) => {
  const pageErrors: string[] = []
  page.on("pageerror", (err) => {
    pageErrors.push(`${err.name}: ${err.message}\n${err.stack ?? ""}`)
  })

  const title = "导图隐藏缩放验收"
  const { id, path } = await createCourse(request, baseURL!, title)
  const book = seedPublication(info, id)
  const map = randomUUID()
  seedRows(
    info,
    "INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,created_at,updated_at) VALUES (?,?,'mindmap','学习图谱与市场均衡专题',?,datetime('now'),datetime('now'))",
    [map, id, "# 市场均衡 Equilibrium\n## 供给 Supply\n- 成本下降\n- 生产者增加\n## 需求 Demand\n- 收入提高导致曲线右移\n## 数学 $E=mc^2$\n- 公式 $\\frac{a}{b}$"],
  )

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto("/")
  await chooseDesktopCourse(page, title)

  const feed = (key: string) => page.locator(`[data-forge-feed-id="${key}"]`)
  const mapView = page.getByTestId("forge-mindmap-view").filter({ visible: true })
  const canvas = mapView.getByTestId("mindmap-canvas")

  const readMindMapMetrics = async () => {
    return await canvas.locator("svg").first().evaluate((svg) => {
      const svgBox = svg.getBoundingClientRect()
      const draw = svg.querySelector<SVGGElement>(".smm-container")
      if (!draw) return null
      const transform = draw.getAttribute("transform") ?? ""
      const ctm = draw.getCTM()
      const drawBox = draw.getBoundingClientRect()
      const rootNode = Array.from(svg.querySelectorAll<SVGGElement>(".smm-node")).find((n) =>
        (n.textContent ?? "").includes("市场均衡 Equilibrium"),
      )
      const rootBox = rootNode?.getBoundingClientRect() ?? null
      return {
        svgWidth: svgBox.width,
        svgHeight: svgBox.height,
        drawLeft: drawBox.left,
        drawRight: drawBox.right,
        drawWidth: drawBox.width,
        drawHeight: drawBox.height,
        svgLeft: svgBox.left,
        svgRight: svgBox.right,
        hasNaN: transform.includes("NaN"),
        scale: ctm ? ctm.a : null,
        inView: drawBox.right > svgBox.left && drawBox.left < svgBox.right && drawBox.bottom > svgBox.top && drawBox.top < svgBox.bottom,
        rootVisible: Boolean(rootBox && rootBox.width > 10 && rootBox.height > 10),
        rootCenterOffsetX: rootBox ? Math.abs(rootBox.left + rootBox.width / 2 - (svgBox.left + svgBox.width / 2)) : null,
        rootCenterOffsetY: rootBox ? Math.abs(rootBox.top + rootBox.height / 2 - (svgBox.top + svgBox.height / 2)) : null,
      }
    })
  }

  const assertMindMapWideHealthy = async () => {
    await expect(canvas.getByText("供给 Supply", { exact: true }).first()).toBeVisible()
    await expect(canvas.getByText("市场均衡 Equilibrium", { exact: true }).first()).toBeVisible()
    await expect.poll(() => readMindMapMetrics()).toMatchObject({
      hasNaN: false,
      inView: true,
      rootVisible: true,
    })
    const svgBox = await canvas.locator("svg").first().boundingBox()
    expect(svgBox).not.toBeNull()
    expect(svgBox!.width).toBeGreaterThan(100)
    expect(svgBox!.height).toBeGreaterThan(100)
  }

  const assertMindMapNarrowReadable = async () => {
    await expect(canvas.getByText("市场均衡 Equilibrium", { exact: true }).first()).toBeVisible()
    await expect(mapView.getByTestId("mindmap-narrow-hint")).toBeVisible()
    await expect(mapView.getByTestId("mindmap-narrow-hint")).toContainText("可拖动查看")
    await expect.poll(async () => {
      const m = await readMindMapMetrics()
      return m && !m.hasNaN && m.inView && m.rootVisible ? m : null
    }).not.toBeNull()
    const metrics = (await readMindMapMetrics())!
    expect(metrics.svgWidth).toBeGreaterThan(100)
    expect(metrics.svgHeight).toBeGreaterThan(100)
    expect(metrics.scale!).toBeGreaterThanOrEqual(0.78)
    expect(metrics.rootCenterOffsetX!).toBeLessThanOrEqual(40)
    expect(metrics.rootCenterOffsetY!).toBeLessThanOrEqual(40)
  }

  const assertToolbarNoOrphanRows = async (viewportWidth: number, maxRows: number) => {
    const rects = await mapView.locator(".sn-mindmap-toolbar").evaluate((toolbar) => {
      const selectors = [
        ".sn-mindmap-title-badge",
        ".sn-mindmap-seg",
        ".sn-mindmap-layout-select",
        ".sn-mindmap-zoom-group button",
        '[data-testid="mindmap-export-menu-btn"]',
        '[data-testid="mindmap-more-menu-btn"]',
      ]
      const boxes: Array<{ left: number; right: number; top: number; bottom: number; label: string }> = []
      for (const el of toolbar.querySelectorAll<HTMLElement>(selectors.join(", "))) {
        const r = el.getBoundingClientRect()
        if (r.width > 0 && r.height > 0) {
          boxes.push({
            left: r.left,
            right: r.right,
            top: r.top,
            bottom: r.bottom,
            label: (el.textContent ?? el.getAttribute("aria-label") ?? el.getAttribute("title") ?? "").trim(),
          })
        }
      }
      return boxes
    })
    expect(rects.length).toBe(8)
    for (const box of rects) {
      expect(box.left).toBeGreaterThanOrEqual(0)
      expect(box.right).toBeLessThanOrEqual(viewportWidth)
    }
    const rows: Array<typeof rects> = []
    for (const box of [...rects].sort((a, b) => a.top - b.top)) {
      const row = rows.find((r) => Math.min(r[0].bottom, box.bottom) - Math.max(r[0].top, box.top) > 4)
      if (row) row.push(box)
      else rows.push([box])
    }
    expect(rows.length).toBeLessThanOrEqual(maxRows)
    for (const row of rows) {
      expect(row.length).toBeGreaterThanOrEqual(2)
    }
  }

  // 1. Mount mindmap at 1440x900 (verify compact 1-row toolbar + rapid theme toggle)
  await feed(map).click()
  await expect(canvas).toBeVisible()
  await page.getByRole("button", { name: "切换明暗", exact: true }).click()
  await assertMindMapWideHealthy()
  await assertToolbarNoOrphanRows(1440, 2)
  await desktopShot(page, info, "r11-wide")

  // Verify export & more menus on 1440x900 including Escape focus restore
  const exportMenuBtn = mapView.getByTestId("mindmap-export-menu-btn")
  await exportMenuBtn.click()
  await expect(mapView.getByTestId("mindmap-export-svg-btn")).toBeEnabled()
  await expect(mapView.getByTestId("mindmap-export-png-btn")).toBeEnabled()
  await expect(mapView.getByTestId("mindmap-export-xmind-btn")).toBeEnabled()
  await page.keyboard.press("Escape")
  await expect(mapView.getByTestId("mindmap-export-svg-btn")).toHaveCount(0)
  await expect(exportMenuBtn).toBeFocused()

  // 2. Switch to book tab (tabpanel hidden), toggle theme while hidden, resize 768->390x844->390x552
  await feed(book).click()
  await expect(page.locator(".sn-book-paper-prose").filter({ visible: true }).first()).toBeVisible()
  await page.getByRole("button", { name: "切换明暗", exact: true }).click()
  for (const vp of [
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
    { width: 390, height: 552 },
  ]) {
    await page.setViewportSize(vp)
    await page.waitForTimeout(120)
  }

  // 3. Reveal mindmap at 390x844 (readable >=0.78 zoom + centered root + hint + no orphan toolbar rows), then click "适配" for full overview
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole("tab", { name: /学习图谱与市场均衡专题/ }).click()
  await assertMindMapNarrowReadable()
  await assertToolbarNoOrphanRows(390, 3)
  await desktopShot(page, info, "r11-narrow-readable")

  await mapView.getByTestId("mindmap-fit-btn").click()
  await expect(mapView.getByTestId("mindmap-narrow-hint")).toHaveCount(0)
  await expect(canvas.getByText("供给 Supply", { exact: true }).first()).toBeVisible()
  const fittedMetrics = (await readMindMapMetrics())!
  expect(fittedMetrics.scale!).toBeLessThan(0.72)

  // Verify Export & More menus inside 390x844 bounds (no left/right clipping)
  await exportMenuBtn.click()
  const exportMenuBox = await mapView.locator(".sn-mindmap-menu").boundingBox()
  expect(exportMenuBox).not.toBeNull()
  expect(exportMenuBox!.x).toBeGreaterThanOrEqual(0)
  expect(exportMenuBox!.x + exportMenuBox!.width).toBeLessThanOrEqual(390)
  await page.keyboard.press("Escape")
  await expect(exportMenuBtn).toBeFocused()

  const moreMenuBtn = mapView.getByTestId("mindmap-more-menu-btn")
  await moreMenuBtn.click()
  await desktopShot(page, info, "r11-narrow-menu")
  const moreMenuBox = await mapView.locator(".sn-mindmap-menu").boundingBox()
  expect(moreMenuBox).not.toBeNull()
  expect(moreMenuBox!.x).toBeGreaterThanOrEqual(0)
  expect(moreMenuBox!.x + moreMenuBox!.width).toBeLessThanOrEqual(390)
  await expect(mapView.getByTestId("mindmap-publish-source-btn")).toBeVisible()
  await expect(mapView.getByTestId("mindmap-ask-ai-btn")).toBeVisible()
  await mapView.getByTestId("mindmap-delete-btn").click()
  await expect(mapView.getByTestId("mindmap-delete-confirm-btn")).toBeVisible()
  await mapView.getByTestId("mindmap-delete-cancel-btn").click()
  await expect(mapView.getByTestId("mindmap-delete-btn")).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(moreMenuBtn).toBeFocused()

  await moreMenuBtn.click()
  await mapView.getByTestId("mindmap-publish-source-btn").click()
  await expect(page.getByRole("dialog", { name: "加入来源" })).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(page.getByRole("dialog", { name: "加入来源" })).toHaveCount(0)

  await page.setViewportSize({ width: 1440, height: 900 })
  await assertMindMapWideHealthy()

  // 4. Hide existing live instance WITHOUT theme change, resize through compact breakpoints, reveal at 390x844
  await feed(book).click()
  await expect(page.locator(".sn-book-paper-prose").filter({ visible: true }).first()).toBeVisible()
  for (const vp of [
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
    { width: 390, height: 552 },
  ]) {
    await page.setViewportSize(vp)
    await page.waitForTimeout(120)
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole("tab", { name: /学习图谱与市场均衡专题/ }).click()
  await assertMindMapNarrowReadable()

  // 5. Hide via compact mobile pane switch (visibility: hidden), resize to 390x552, reveal at 390x844 then 1440x900
  await page.getByRole("button", { name: "Forge", exact: true }).click()
  await page.setViewportSize({ width: 390, height: 552 })
  await page.waitForTimeout(120)
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(canvas).toBeHidden()
  await feed(map).filter({visible:true}).first().click()
  await assertMindMapNarrowReadable()

  await page.setViewportSize({ width: 1440, height: 900 })
  await assertMindMapWideHealthy()

  // 6. Hide & re-reveal at 1440x900 after offscreen compact excursion (same width reveal refit)
  await page.getByRole("tab", { name: /微观经济学/ }).click()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.waitForTimeout(100)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByRole("tab", { name: /学习图谱与市场均衡专题/ }).click()
  await assertMindMapWideHealthy()

  // 7. Test "问 AI" handoff & confirmed deletion from "更多" menu
  await moreMenuBtn.click()
  await mapView.getByTestId("mindmap-ask-ai-btn").click()
  await expect(page.getByRole("textbox", { name: "输入课程问题" })).toHaveValue(/学习图谱与市场均衡专题/)
  await page.getByRole("tab", { name: /学习图谱与市场均衡专题/ }).click()
  await assertMindMapWideHealthy()

  await moreMenuBtn.click()
  await mapView.getByTestId("mindmap-delete-btn").click()
  const [delResp] = await Promise.all([
    page.waitForResponse((r) => r.url().includes(`${path}/forge/mindmaps/${map}`) && r.request().method() === "DELETE"),
    mapView.getByTestId("mindmap-delete-confirm-btn").click(),
  ])
  expect(delResp.status()).toBe(200)
  await expect(mapView.getByRole("status")).toContainText("此成果已移除或暂不可用")
  await expect(feed(map)).toHaveCount(0)

  expect(pageErrors).toEqual([])
})

test("Fusion 离线闪卡评分只同步一次且缓存不含学习请求",async({page,request,baseURL,context},info)=>{
  const {open,narrow,shot}=await studyFixture(page,request,baseURL!,info,"离线复习")
  await open("flashcard-deck")
  await narrow()
  const card=page.getByTestId("flashcard-review-card")
  await expect(card).toBeVisible()
  await page.evaluate(async()=>{await navigator.serviceWorker.ready})
  let writes=0
  page.on("request",req=>{if(req.method()==="POST" && req.url().endsWith("/review")) writes++})
  await context.setOffline(true)
  await expect(page.getByText(/离线复习 · 请保持/)).toBeVisible()
  await card.locator(".sn-card-stack").click()
  await page.getByTestId("flashcard-rate-2").click()
  await expect(page.getByText(/待同步 1 张/)).toBeVisible()
  await shot("offline-390")
  expect(writes).toBe(0)
  await context.setOffline(false)
  const sync=page.getByRole("button",{name:"同步评分",exact:true})
  await sync.click()
  await expect(sync).toHaveCount(0)
  expect(writes).toBe(1)
  const paths=await page.evaluate(async()=>Promise.all((await caches.keys()).map(async name=>
    (await (await caches.open(name)).keys()).map(req=>new URL(req.url).pathname))))
  expect(paths.flat()).toEqual([])
  await context.setOffline(true)
  // Chromium can leave the worker network online when only pages are emulated offline.
  await context.route(baseURL!,route=>route.abort("internetdisconnected"))
  const offline=await context.newPage()
  await offline.goto(baseURL!)
  await expect(offline.getByRole("heading")).toHaveText("暂时无法连接工作区")
})

test("Fusion 离线编辑笔记后恢复连接手动同步",async({page,request,baseURL,context})=>{
  const title="离线笔记课程"
  const {headers,path}=await createCourse(request,baseURL!,title)
  const note=await (await request.post(path+"/notes",{headers,data:{title:"复习清单",markdown:"第一节"}})).json()
  await page.setViewportSize({width:1440,height:900})
  await page.goto("/")
  await chooseDesktopCourse(page,title)
  await page.getByRole("button",{name:"笔记",exact:true}).click()
  await expect(page.getByTestId("note-markdown-editor")).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  await page.getByText("分享已保存的笔记").click()
  const download = page.waitForEvent("download")
  await page.getByRole("button",{name:"下载 Markdown",exact:true}).click()
  expect((await download).suggestedFilename()).toBe("note.md")
  await page.getByText("分享已保存的笔记").click()
  await context.setOffline(true)
  await page.getByPlaceholder("笔记标题").fill("离线更新清单")
  await expect(page.getByText(/笔记尚未同步/)).toBeVisible()
  const save=page.getByRole("button",{name:"保存",exact:true})
  await expect(save).toBeDisabled()
  await context.setOffline(false)
  await save.click()
  await expect.poll(async()=> (await (await request.get(path+"/notes")).json()).find((x:{id:string})=>x.id===note.id)?.title).toBe("离线更新清单")
})

test("Fusion 同一张卡在另一端已评分时保留待同步项且不覆盖", async ({ page, request, baseURL, context }, info) => {
  const { open, narrow, cards } = await studyFixture(page, request, baseURL!, info, "离线冲突")
  await open("flashcard-deck")
  await narrow()
  const card = page.getByTestId("flashcard-review-card")
  await expect(card).toBeVisible()
  await context.setOffline(true)
  await expect(page.getByText(/离线复习 · 请保持/)).toBeVisible()
  await card.locator(".sn-card-stack").click()
  await page.getByTestId("flashcard-rate-2").click()
  const waiting = page.getByText(/待同步 1 张/)
  await expect(waiting).toBeVisible()
  await card.locator(".sn-card-stack").click()
  await page.getByTestId("flashcard-rate-2").click()
  await expect(page.getByText(/待同步 2 张/)).toBeVisible()
  const pending = await page.evaluate(() => {
    const key = Object.keys(sessionStorage).find(k => k.startsWith("edit:fsrs:"))!
    return JSON.parse(sessionStorage.getItem(key)!)[0]
  })
  await context.setOffline(false)
  const url = cards + "/" + pending.id + "/review"
  const other = await request.post(url, {
    headers: { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" },
    data: { rating: 3, base_updated_at: pending.version },
  })
  expect(other.ok()).toBe(true)
  const reviewed = async () => (await (await request.get(cards)).json()).reviewed_today
  const before = await reviewed()
  const response = page.waitForResponse(r => r.url().endsWith(url) && r.request().method() === "POST")
  await page.getByRole("button", { name: "同步评分", exact: true }).click()
  expect((await response).status()).toBe(409)
  await expect(page.getByText(/已停止同步/)).toBeVisible()
  await expect(waiting).toBeVisible()
  expect(await reviewed()).toBe(before + 1)
  expect(await page.evaluate(() => {
    const key = Object.keys(sessionStorage).find(k => k.startsWith("edit:fsrs:"))!
    return JSON.parse(sessionStorage.getItem(key)!)[0].id
  })).toBe(pending.id)
})

async function loseOneReceipt(page:Page, suffix:string) {
  await page.evaluate(suffix=>{
    const send=window.fetch.bind(window)
    window.fetch=async (...args)=>{
      const request=new Request(...args)
      const response=await send(...args)
      if(response.status===200 && request.method!=="GET" && new URL(request.url).pathname.endsWith(suffix)){
        window.fetch=send
        throw new TypeError("Lost response after commit")
      }
      return response
    }
  },suffix)
}

for (const mode of ["未发送","丢回执","恢复焦点","一次缺工作区","一次缺三字段","持续缺三字段","一次缺失后换代","持续缺失后换代"]) {
  test("临时评分队列同账号换库隔离（"+mode+"），回原库只提交该库评分",async({page,request,baseURL,context})=>{
    const sent=mode==="丢回执"
    const incomplete=mode.includes("缺")
    const changed=mode.endsWith("换代")
    const persistent=mode.startsWith("持续")
    let generation="one"
    let missing=0
    const title="切库评分"+mode
    const {headers,path}=await createCourse(request,baseURL!,title)
    const cards=path+"/forge/flashcards"
    const card=await (await request.post(cards,{headers,data:{front:"问题",back:"答案"}})).json()
    const snapshot=await (await request.get(cards)).json()
    const a="a".repeat(64), b="b".repeat(64)
    let workspace=a
    const writes:{owner:string;payload:unknown}[]=[]
    await page.addInitScript(()=>{
      const observer=new MutationObserver(()=>{
        if(!document.head)return
        observer.disconnect()
        const meta=document.createElement("meta")
        meta.name="exam-cloud"
        document.head.append(meta)
      })
      observer.observe(document,{childList:true,subtree:true})
    })
    await page.route("**/api/v1/auth/refresh",route=>route.fulfill({json:{access_token:"synthetic",expires_in:3600}}))
    await page.route("**/auth/me",route=>{
      const user={name:"alice",profile:"personal",allow_web_search:0,capabilities:["learning","forge","models"]}
      const account={account_id:"alice",account_generation:incomplete?generation:undefined}
      if(missing>0){
        missing--
        return route.fulfill({json:mode==="一次缺工作区"?{...user,...account}:user})
      }
      return route.fulfill({json:{...user,...account,workspace_id:workspace}})
    })
    // Both workspaces expose the same card ID and revision. Observe the actual
    // queue requests without forwarding a simulated gateway to a local account.
    await page.route("**"+path+"/**",async route=>{
      const req=route.request()
      if(req.method()!=="GET" || !req.headers()["x-exam-reader"]) return route.continue()
      if(req.headers()["x-exam-reader"]!==workspace) return route.fulfill({status:403})
      const url=new URL(req.url())
      if(url.pathname===cards) return route.fulfill({json:snapshot})
      // The test server has no gateway reader ID. Serve other read-only
      // resources from the same synthetic course through the mock gateway.
      return route.fulfill({response:await request.get(url.pathname+url.search)})
    })
    await page.route("**"+cards+"/*/review",async route=>{
      const req=route.request()
      writes.push({owner:req.headers()["x-exam-reader"],payload:req.postDataJSON()})
      if(sent && writes.length===1) return route.abort("connectionreset")
      return route.fulfill({json:{...card,reps:1,updated_at:"saved"}})
    })
    const open=async(navigate=true)=>{
      if(navigate) await page.goto("/")
      await chooseDesktopCourse(page,title)
      await page.locator('[data-forge-feed-id="flashcard-deck"]').click()
      await expect(page.getByTestId("flashcard-review-card")).toBeVisible()
    }
    const sync=page.getByRole("button",{name:"同步评分",exact:true})
    await open()
    await context.setOffline(true)
    await expect(page.getByText(/离线复习 · 请保持/)).toBeVisible()
    await page.getByTestId("flashcard-review-card").locator(".sn-card-stack").click()
    await page.getByTestId("flashcard-rate-2").click()
    await expect(page.getByText(/待同步 1 张/)).toBeVisible()
    await context.setOffline(false)
    if(sent){
      await sync.click()
      await expect(page.getByText(/已停止同步/)).toBeVisible()
    }
    const focus=async()=>{
      const reloaded=page.waitForEvent("framenavigated",frame=>frame===page.mainFrame())
      await page.evaluate(()=>window.dispatchEvent(new Event("focus")))
      await reloaded
      await open(false)
    }
    const queues=()=>page.evaluate(()=>Object.entries(sessionStorage).filter(([key])=>key.includes("edit:fsrs:")))
    const before=await queues()
    expect(before).toHaveLength(1)
    const [key,value]=before[0]
    if(persistent){
      const legacyKey=key.split("edit:fsrs:")[0]+"edit:fsrs:"+path.split("/").pop()
      const legacy=JSON.stringify([{id:randomUUID(),rating:3,version:"old"}])
      await page.evaluate(([k,v])=>sessionStorage.setItem(k,v),[legacyKey,legacy])
    }
    const saved=await queues()
    if(changed) generation="two"
    if(incomplete) missing=persistent?Infinity:1
    else workspace=b
    if(incomplete || mode==="恢复焦点") await focus()
    else await open()
    if(!changed || persistent) expect(new Map(await queues())).toEqual(new Map(saved))
    if(!incomplete || missing){
      await expect(sync).toHaveCount(0)
      await expect(page.getByText(/待同步 1 张/)).toHaveCount(0)
    }
    expect(writes).toHaveLength(Number(sent))
    workspace=a
    if(missing){
      await open()
      expect(new Map(await queues())).toEqual(new Map(saved))
      await expect(sync).toHaveCount(0)
      missing=0
      await focus()
    }else if(!incomplete) await open()
    if(changed){
      expect(await queues()).toEqual([])
      await open()
      await expect(sync).toHaveCount(0)
      expect(await queues()).toEqual([])
      expect(writes).toEqual([])
      await page.unrouteAll({behavior:"wait"})
      return
    }
    await expect(page.getByText(/待同步 1 张/)).toBeVisible()
    if(mode==="持续缺三字段") await expect(page.getByText(/旧版评分无法确认所属工作区/)).toBeVisible()
    await sync.click()
    await expect(sync).toHaveCount(0)
    expect(writes).toHaveLength(Number(sent)+1)
    expect(writes[0].owner).toBe(a)
    expect(writes[0].payload).toMatchObject({request_id:JSON.parse(value)[0].request_id})
    expect(await queues()).toEqual(saved.filter(([k])=>k!==key))
    if(sent) expect(writes[1]).toEqual(writes[0])
    await page.unrouteAll({behavior:"wait"})
  })
}

test("临时评分队列保留无归属旧项，独立新评分可同步",async({page,request,baseURL,context},info)=>{
  const {open,cards,path}=await studyFixture(page,request,baseURL!,info,"旧评分")
  const legacyKey="edit:fsrs:"+path.split("/").pop()
  const legacy=JSON.stringify([{id:randomUUID(),rating:2,version:"old",request_id:randomUUID()},
    {id:randomUUID(),rating:3,version:"older"}])
  await page.evaluate(([key,value])=>sessionStorage.setItem(key,value),[legacyKey,legacy])
  await open("flashcard-deck")
  await expect(page.getByTestId("flashcard-review-card")).toBeVisible()
  const sync=page.getByRole("button",{name:"同步评分",exact:true})
  await expect(sync).toHaveCount(0)
  await expect(page.getByText(/旧版评分无法确认所属工作区/)).toBeVisible()
  await context.setOffline(true)
  await expect(page.getByText(/离线复习 · 请保持/)).toBeVisible()
  await page.getByTestId("flashcard-review-card").locator(".sn-card-stack").click()
  await page.getByTestId("flashcard-rate-2").click()
  await expect(page.getByText(/待同步 1 张/)).toBeVisible()
  await context.setOffline(false)
  const writes:string[]=[]
  page.on("request",req=>{if(req.url().endsWith("/review")) writes.push(req.url())})
  await sync.click()
  await expect(sync).toHaveCount(0)
  expect(writes).toHaveLength(1)
  expect(writes[0]).toContain(cards)
  expect(await page.evaluate(key=>sessionStorage.getItem(key),legacyKey)).toBe(legacy)
})

test("临时评分队列丢失一次成功回执，重试不重复计分",async({page,request,baseURL,context},info)=>{
  const {open,narrow,cards}=await studyFixture(page,request,baseURL!,info,"评分回执")
  const reviewed=async()=> (await (await request.get(cards)).json()).reviewed_today
  const before=await reviewed()
  await open("flashcard-deck")
  await narrow()
  await expect(page.getByTestId("flashcard-review-card")).toBeVisible()
  await context.setOffline(true)
  await expect(page.getByText(/离线复习 · 请保持/)).toBeVisible()
  await page.getByTestId("flashcard-review-card").locator(".sn-card-stack").click()
  await page.getByTestId("flashcard-rate-2").click()
  await expect(page.getByText(/待同步 1 张/)).toBeVisible()
  await context.setOffline(false)
  await loseOneReceipt(page,"/review")
  const sync=page.getByRole("button",{name:"同步评分",exact:true})
  await sync.click()
  await expect(page.getByText(/未收到评分确认/)).toBeVisible()
  expect(await reviewed()).toBe(before+1)
  await sync.click()
  await expect(sync).toHaveCount(0)
  expect(await reviewed()).toBe(before+1)
})

for(const kind of ["评分","笔记"]){
  test("暂存包丢失一次"+kind+"成功回执，重开只确认未决操作",async({page,request,baseURL,context})=>{
    const title="回执重试"+kind
    const {headers,path}=await createCourse(request,baseURL!,title)
    const cards=path+"/forge/flashcards"
    const card=await (await request.post(cards,{headers,data:{front:"一圈",back:"360 度"}})).json()
    const note=await (await request.post(path+"/notes",{headers,data:{title:"登记",markdown:"原文"}})).json()
    const password="test-receipt-passphrase"
    const open=async (tab:Page)=>{
      await tab.setViewportSize({width:1440,height:980})
      await tab.goto("/")
      await chooseDesktopCourse(tab,title)
      await tab.locator('[data-forge-feed-id="flashcard-deck"]').click()
      await tab.evaluate(async()=>{await navigator.serviceWorker.ready})
    }
    const act=async(tab:Page,name:string)=>{
      const pack=tab.locator(".sn-offline-pack:visible").first()
      if(!await pack.locator("input").isVisible()) await pack.locator(":scope > summary").click()
      await pack.getByLabel("独立离线口令").fill(password)
      await pack.getByRole("button",{name,exact:true}).click()
      return pack
    }
    await open(page)
    await expect(await act(page,"保存待练卡")).toContainText("已加密保存")
    await page.getByRole("button",{name:"笔记",exact:true}).click()
    await expect(page.getByTestId("note-markdown-editor")).toBeVisible()
    await expect(await act(page,"保存这篇笔记")).toContainText("1 篇笔记")
    const offline=await context.newPage()
    await offline.goto("/?offline=study")
    await offline.getByPlaceholder("独立离线口令").fill(password)
    await offline.getByText("解锁暂存包").click()
    await offline.getByText("翻面查看答案").click()
    await offline.getByText(/完全掌握/).click()
    await expect(offline.getByText(/待同步 1 项/)).toBeVisible()
    await offline.getByLabel("离线笔记正文").fill("离线稿")
    await offline.getByText("保存离线笔记").click()
    await expect(offline.getByText(/待同步 2 项/)).toBeVisible()
    await offline.close()

    const suffix=kind==="评分"?"/"+card.id+"/review":"/notes/"+note.id
    await loseOneReceipt(page,suffix)
    const first=await act(page,"同步回电脑")
    await expect(first).toContainText("已保留")
    await expect(first).toContainText("待同步 1 条")
    const getNote=async()=> (await request.get(path+"/notes/"+note.id)).json()
    const saved=await getNote()
    expect(saved.markdown).toBe("离线稿")
    await page.close()
    const retry=await context.newPage()
    await open(retry)
    const writes:string[]=[]
    retry.on("request",r=>{
      if(r.method()!=="GET" && (r.url().endsWith("/review") || r.url().endsWith("/notes/"+note.id))) writes.push(r.url())
    })
    const done=await act(retry,"同步回电脑")
    await expect(done).toContainText("已同步 1 项")
    await expect(done).toContainText("待同步 0 条")
    await expect(await act(retry,"同步回电脑")).toContainText("已同步 0 项")
    expect(writes).toHaveLength(1)
    expect(writes[0].endsWith(suffix)).toBe(true)
    expect((await getNote()).updated_at).toBe(saved.updated_at)
    expect((await (await request.get(cards)).json()).reviewed_today).toBe(1)
  })
}

test("Fusion 断网关页重开复习包，评分笔记跨页保留并只同步一次", async ({ page, request, baseURL, context }, info) => {
  const title = "重开复习包"
  const {open,path} = await studyFixture(page,request,baseURL!,info,title)
  const headers = {Origin:baseURL!, "X-ExamNotebook-Action":"workspace"}
  const note = await (await request.post(path+"/notes",{headers,data:{title:"包内笔记",markdown:"原笔记"}})).json()
  await open("flashcard-deck")
  await page.evaluate(async()=>{await navigator.serviceWorker.ready})
  const password = "test-passphrase-904"
  async function usePack(tab:Page, action:string) {
    const pack = tab.locator(".sn-offline-pack:visible").first()
    if (!await pack.getAttribute("open") && !await pack.locator("input").isVisible()) await pack.locator(":scope > summary").click()
    await pack.getByLabel("独立离线口令").fill(password)
    await pack.getByRole("button",{name:action}).click()
    return pack.getByRole("status")
  }
  await expect(await usePack(page,"保存待练卡")).toContainText("已加密保存")
  await page.getByRole("button",{name:"笔记",exact:true}).click()
  await expect(page.getByTestId("note-markdown-editor")).toBeVisible()
  await expect(await usePack(page,"保存这篇笔记")).toContainText("1 篇笔记")
  expect(await page.evaluate(()=>localStorage.getItem("exam.offline.pack.v1"))).not.toContain("原笔记")
  await page.close()
  await context.setOffline(true)
  await context.route(baseURL!, route=>route.abort("internetdisconnected"))
  async function reopen() {
    const tab = await context.newPage()
    await tab.setViewportSize({width:390,height:844})
    await tab.goto(baseURL!)
    await expect(tab.getByText("包内笔记")).toHaveCount(0)
    await expect(tab.locator("main")).toContainText("清除本机暂存包并重设")
    await tab.getByPlaceholder("独立离线口令").fill(password)
    await tab.getByText("解锁暂存包").click()
    return tab
  }
  const offline = await reopen()
  await offline.getByText("翻面查看答案").click()
  await offline.getByText(/不熟悉/).click()
  await expect(offline.getByText(/待同步 1 项/)).toBeVisible()
  await offline.getByLabel("离线笔记正文").fill("重开后的修改")
  await offline.getByText("保存离线笔记").click()
  await expect(offline.getByText(/待同步 2 项/)).toBeVisible()
  await offline.close()
  const again = await reopen()
  await expect(again.getByLabel("离线笔记正文")).toHaveValue("重开后的修改")
  await expect(again.getByText(/待同步 2 项/)).toBeVisible()
  await again.screenshot({path:info.outputPath("offline-reopen.png")})
  await again.getByLabel("离线笔记正文").fill("同步期间仍在编辑")
  await context.unroute(baseURL!)
  await context.setOffline(false)
  const back = await context.newPage()
  let writes=0
  back.on("request", r=>{ if (r.method()!=="GET" && (r.url().endsWith("/review") || r.url().endsWith("/notes/"+note.id))) writes++ })
  await back.setViewportSize({width:1440,height:980})
  await back.goto("/")
  await chooseDesktopCourse(back,title)
  await back.getByRole("button",{name:"笔记",exact:true}).click()
  await expect(await usePack(back,"同步回电脑")).toHaveText("已同步 2 项")
  await expect(again.getByLabel("离线笔记正文")).toHaveValue("同步期间仍在编辑")
  await expect(again.getByLabel("离线笔记正文")).not.toBeEditable()
  await expect(again.getByText(/请先复制/)).toBeVisible()
  await expect(await usePack(back,"同步回电脑")).toHaveText("已同步 0 项")
  expect(writes).toBe(2)
  expect((await (await request.get(path+"/notes")).json()).find((n:{id:string})=>n.id===note.id).markdown).toBe("重开后的修改")

  const conflict = await context.newPage()
  await conflict.goto("/?offline=study")
  await conflict.getByPlaceholder("独立离线口令").fill(password+"wrong")
  await conflict.getByText("解锁暂存包").click()
  await expect(conflict.getByText(/无法解锁/)).toBeVisible()
  await expect(conflict.getByText("包内笔记")).toHaveCount(0)
  await conflict.getByPlaceholder("独立离线口令").fill(password)
  await conflict.getByText("解锁暂存包").click()
  await conflict.getByLabel("离线笔记正文").fill("冲突保留")
  await conflict.getByText("保存离线笔记").click()
  await expect(conflict.getByText(/待同步 1 项/)).toBeVisible()
  const other = await request.patch(path+"/notes/"+note.id,{headers,data:{markdown:"第二端"}})
  expect(other.ok()).toBe(true)
  await expect(await usePack(back,"同步回电脑")).toContainText("已停止")
  expect((await (await request.get(path+"/notes")).json()).find((n:{id:string})=>n.id===note.id).markdown).toBe("第二端")
  await conflict.reload()
  await conflict.getByPlaceholder("独立离线口令").fill(password)
  await conflict.getByText("解锁暂存包").click()
  await expect(conflict.getByLabel("离线笔记正文")).toHaveValue("冲突保留")
  back.once("dialog",dialog=>dialog.accept())
  await expect(await usePack(back,"清除本机暂存包并重设")).toHaveText("已清除")
  await expect(conflict.getByLabel("离线笔记正文")).toHaveCount(0)
  await expect(again.getByLabel("离线笔记正文")).toHaveCount(0)
})

test("Fusion 离线双页同开，一页刷卡时另一页未保存笔记不丢失且不覆写评分", async ({ page, request, baseURL, context }, info) => {
  const title = "离线双页保稿"
  const { open, path } = await studyFixture(page, request, baseURL!, info, title)
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const note = await (await request.post(path + "/notes", { headers, data: { title: "双页笔记", markdown: "原始笔记" } })).json()
  await open("flashcard-deck")
  await page.evaluate(async () => { await navigator.serviceWorker.ready })
  const password = "dual-tab-e2e-passphrase"
  async function usePack(tab: Page, action: string) {
    const pack = tab.locator(".sn-offline-pack:visible").first()
    if (!await pack.getAttribute("open") && !await pack.locator("input").isVisible()) await pack.locator(":scope > summary").click()
    await pack.getByLabel("独立离线口令").fill(password)
    await pack.getByRole("button", { name: action }).click()
    return pack.getByRole("status")
  }
  await expect(await usePack(page, "保存待练卡")).toContainText("已加密保存")
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  await expect(page.getByTestId("note-markdown-editor")).toBeVisible()
  await expect(await usePack(page, "保存这篇笔记")).toContainText("1 篇笔记")
  await page.close()

  await context.setOffline(true)
  await context.route(baseURL!, route => route.abort("internetdisconnected"))
  async function openOfflineTab() {
    const tab = await context.newPage()
    await tab.setViewportSize({ width: 390, height: 844 })
    await tab.goto(baseURL!)
    await tab.getByPlaceholder("独立离线口令").fill(password)
    await tab.getByText("解锁暂存包").click()
    await expect(tab.getByLabel("离线笔记正文")).toBeVisible()
    return tab
  }
  const cardTab = await openOfflineTab()
  const noteTab = await openOfflineTab()

  await noteTab.getByLabel("离线笔记正文").fill("原始笔记\n另一页刷卡期间正在写的未保存草稿")
  await cardTab.getByText("翻面查看答案").click()
  await cardTab.getByText(/完全掌握/).click()
  await expect(cardTab.getByText(/待同步 1 项/)).toBeVisible()

  await expect(noteTab.getByLabel("离线笔记正文")).toHaveValue("原始笔记\n另一页刷卡期间正在写的未保存草稿")
  await expect(noteTab.getByLabel("离线笔记正文")).not.toBeEditable()
  await expect(noteTab.getByText(/请先复制下方正文/)).toBeVisible()
  await cardTab.close()
  await noteTab.close()

  await context.unroute(baseURL!)
  await context.setOffline(false)
  const back = await context.newPage()
  await back.setViewportSize({ width: 1440, height: 980 })
  await back.goto("/")
  await chooseDesktopCourse(back, title)
  await back.locator('[data-forge-feed-id="flashcard-deck"]').click()
  const beforeReviewed = (await (await request.get(path + "/forge/flashcards")).json()).reviewed_today
  await expect(await usePack(back, "同步回电脑")).toHaveText("已同步 1 项")
  expect((await (await request.get(path + "/forge/flashcards")).json()).reviewed_today).toBe(beforeReviewed + 1)
  expect((await (await request.get(path + "/notes/" + note.id)).json()).markdown).toBe("原始笔记")
})

const fusionLesson = testWithMockChat("数据库课程回环",[
  "**关键在于，姓名只依赖学号。**\n\n在 SC 中，学号和课号共同决定成绩。但只要知道学号，就能确定姓名。姓名对组合码存在部分依赖。\n\n",
  "| 决定因素 | 依赖类型 | 属性 |\n| --- | --- | --- |\n| 学号 | 部分依赖 | 姓名 |\n| 学号和课号 | 完全依赖 | 成绩 |\n\n",
  "把姓名移到学生表 Student（学号，姓名），选课表只保留学号、课号和成绩。[S1]"
])
fusionLesson("Fusion 数据库课程同状态对照",async({page,request,baseURL,upstream},info)=>{
  const title="数据库系统"
  const {id,path,headers}=await createCourse(request,baseURL!,title)
  const content="# 数据库系统概论\n\n## 6.2　第二范式\n\n设选课关系 SC（学号，课号，姓名，成绩），每个学生可以选修多门课，每门课允许多名学生选修。\n\n若关系满足第一范式，且每个非主属性完全函数依赖于每一个候选码，则该关系满足第二范式。\n\n| 属性 | 决定因素 |\n|---|---|\n|姓名|学号|\n|成绩|学号和课号|\n\n在 SC 中，学号与课号共同决定成绩，但只需知道学号，就能确定姓名。姓名对组合码存在部分依赖。"
  const paper=await page.context().newPage()
  await paper.setContent(`<!doctype html><html lang="zh"><meta charset="utf-8">
    <style>@page{size:650px 605px;margin:48px}body{font:17px/1.8 SimSun,serif;color:#132834}h2{font-size:24px}small{color:#527082}</style>
    <small>数据库系统概论　　　/　　　126</small><h2>6.2　第二范式</h2>
    <p>设选课关系 SC（学号，课号，姓名，成绩），每个学生可以选修多门课，每门课允许多名学生选修。</p>
    <p>若关系满足第一范式，且每个非主属性完全函数依赖于每一个候选码，则该关系满足第二范式。</p>
    <svg width="486" height="125" style="background:#e8f1ef;border-radius:15px;margin:0 18px">
      <g fill="white" stroke="#145c52" stroke-width="1.5">${[14,390].map(x=>[14,74].map(y=>`<rect x="${x}" y="${y}" width="82" height="39" rx="9"/>`).join("")).join("")}
      <path d="M96 33H390M96 93H390M140 33V93"/></g>
      <text x="37" y="40">学号</text><text x="37" y="100">课号</text><text x="411" y="40">姓名</text><text x="411" y="100">成绩</text>
      <text x="212" y="26">部分依赖</text><text x="212" y="86">完全依赖</text></svg>
    <p>在 SC 中，学号与课号共同决定成绩，但只需知道学号，就能确定姓名。姓名对组合码存在部分依赖。</p></html>`)
  const pdf=await paper.pdf({preferCSSPageSize:true,printBackground:true})
  const illustration=await paper.locator("svg").screenshot()
  await paper.close()
  for(const name of ["我的笔记.txt","期中复习要求.txt","规范化复习提纲.md","依赖关系图.png","选课成绩.csv","关系模式设计.md","数据库系统概论.pdf"]){
    const res=await request.post(path+"/sources",{headers,multipart:{file:{name,mimeType:name.endsWith("pdf")?"application/pdf":name.endsWith("png")?"image/png":"text/plain",buffer:name.endsWith("pdf")?pdf:name.endsWith("png")?illustration:Buffer.from(name.endsWith("csv")?"学号,课号,成绩\n2,1,98":name+"\n"+content)}}})
    expect(res.ok(),await res.text()).toBeTruthy()
  }
  await expect.poll(async()=> (await (await request.get(path+"/sources")).json()).find((s:{filename:string})=>s.filename==="数据库系统概论.pdf")?.index_status).toBe("ready")
  seedDesktopBook(info,id)
  seedQuiz(info,id)
  seedExam(info,id)
  seedRows(info,"UPDATE forge_books SET title=? WHERE notebook_id=?",["从函数依赖到第二范式",id])
  seedRows(info,"UPDATE forge_quiz_sessions SET title=? WHERE notebook_id=?",["范式辨析 · 随手练",id])
  seedRows(info,"UPDATE forge_assets SET title=? WHERE notebook_id=?",["数据库期中自测",id])
  await request.post(path+"/conversations",{headers,data:{title:"第二范式"}})
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  await chooseDesktopCourse(page,title)
  const nav=page.getByRole("navigation",{name:"主导航"})
  const go=async(name:string)=>nav.getByRole("button",{name,exact:true}).click()
  const shot=async(name:string)=>{
    await page.evaluate(async()=>{await document.fonts.ready;await new Promise(r=>setTimeout(r,350))})
    await page.screenshot({path:info.outputPath(name+".png"),animations:"disabled"})
  }
  await go("来源")
  await expect(page.getByText("数据库系统概论.pdf").first()).toBeVisible()
  await shot("sources390")
  await go("Forge")
  await expect(page.locator("[data-forge-feed-id]").first()).toBeVisible()
  await shot("forge390")
  const search=page.getByRole("searchbox",{name:"搜索学习成果"})
  await search.fill("随手练")
  await expect(page.locator("[data-forge-feed-id]:visible")).toHaveCount(1)
  await search.fill("")
  const filter=page.getByRole("combobox",{name:"筛选成果"})
  await filter.selectOption("study_book")
  await expect(page.locator("[data-forge-feed-id]:visible")).toHaveCount(1)
  await filter.selectOption("")
  await page.getByRole("button",{name:"任务历史"}).click()
  await expect(page.getByText("暂无生成记录")).toBeVisible()
  await page.getByRole("button",{name:"任务历史"}).click()
  await page.getByRole("button",{name:"＋ 新建",exact:true}).click()
  await shot("grid390")
  await page.keyboard.press("Escape")
  await go("对话")
  const trigger=page.locator('[data-testid="composer-sources-trigger"]:visible').first()
  await trigger.click()
  const sources=page.getByRole("region",{name:"课程资料与回答依据"})
  const boxes=sources.getByRole("checkbox")
  for(const box of await boxes.all()) if(await box.isChecked())await box.uncheck()
  await sources.getByLabel(/数据库系统概论.pdf/).check()
  await page.getByRole("button",{name:"关闭资料选择菜单"}).click()
  await page.getByRole("textbox",{name:"输入课程问题"}).fill("为什么选课表不满足第二范式？")
  await page.getByRole("button",{name:"发送",exact:true}).click()
  await expect(page.locator('[aria-label="助手回答"]').first()).toContainText("选课表只保留")
  expect(upstream.requests.length).toBeGreaterThan(0)
  await page.locator(".sn-journal-messages-wrap:visible").first().evaluate(el=>el.scrollTop=0)
  await shot("chat390")
  const cite=page.getByRole("button",{name:/查看引用 数据库系统概论/})
  await cite.click()
  const citeDialog=page.getByRole("dialog",{name:"引用原文"})
  await expect(citeDialog).toBeVisible()
  const locateBtn=citeDialog.getByRole("button",{name:"定位原件",exact:true})
  const backBtn=citeDialog.getByRole("button",{name:"返回对话",exact:true})
  await expect(locateBtn).toBeVisible()
  await expect(backBtn).toBeVisible()
  const locateBox=await locateBtn.boundingBox()
  const backBox=await backBtn.boundingBox()
  expect(locateBox && locateBox.y>=0 && locateBox.y+locateBox.height<=844).toBe(true)
  expect(backBox && backBox.y>=0 && backBox.y+backBox.height<=844).toBe(true)
  await shot("ref390")
  await page.keyboard.press("Escape")
  await page.setViewportSize({width:1180,height:820})
  await go("来源")
  await shot("sources1180")
  await page.locator(".sn-sources-row").filter({hasText:"数据库系统概论.pdf"}).click()
  await expect(page.locator(".fusion-side-tabs")).toBeVisible()
  await expect(page.locator(".sn-reader-page-canvas:visible").first()).toBeVisible()
  await shot("chat1180")
  await cite.click()
  await expect(page.locator(".sn-reader-page-canvas:visible").first()).toBeVisible()
  await expect(page.locator(".fusion-pdf-match").first()).toBeVisible()
  await shot("ref1180")
  await go("Forge")
  await shot("forge1180")
  await page.getByRole("button",{name:"＋ 新建",exact:true}).click()
  await shot("grid1180")
})
