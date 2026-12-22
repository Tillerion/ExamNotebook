import { randomUUID } from "node:crypto"
import { join } from "node:path"
import { expect, test } from "@playwright/test"
import { seedRows } from "./seed-rows"

test.use({
  serviceWorkers: "block",
  launchOptions: { args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] },
})

const domains = ["math.test", "graduate.test", "www.edu.test", "study.test", "math.test", "journal.test",
  "learn.test", "revision.test", "school.test", "research.test"]
const titles = ["考研数学试题分析", "历年试题与考纲", "高等数学复习建议", "数学一试卷结构",
  "数学二重点题型", "线性代数复习方法", "历年平均分解读", "如何练习综合题", "概率论常见问题", "复习计划"]
function sources(count: number) {
  return domains.slice(0, count).map((domain, i) => ({
    citation_id: "W" + (i + 1), title: titles[i], url: "https://" + domain + "/" + i, domain,
    snippet: "建议按题型整理近年的试题，先独立完成，再对照解答检查推导过程。把反复出错的步骤记下来，隔几天重新练习。",
  }))
}

for (const [width, height, uiScale] of [[1440,900,1], [1180,820,1], [390,844,1], [412,860,1],
  [390,844,1.2], [412,860,1.2]] as const) for (const themeMode of ["light","dark"]) {
  const label = [width, height, uiScale, themeMode].join("-")
  test("网页参考 " + label, async ({ page, request, baseURL, context }, info) => {
    const external: string[] = []
    const errors: string[] = []
    page.on("pageerror", error => errors.push(error.message))
    const title = "数学复习 " + randomUUID().slice(0, 5)
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const { id } = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
    const cid = randomUUID()
    seedRows(info, "INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",
      [cid, id, "试题分析"])
    const ids = [1,2,8,10].map((count, index) => {
      const mid = randomUUID()
      const answer = { schema_version: 4, mode: "mixed", provider: "hub", citations: [], web_search: true,
        raw_text: "建议先按章节复习 [W1]，再对照历年真题梳理易错点 [W" + count + "]。\n\n" +
          "练习时要写出完整的推导过程，尤其注意积分上下限和符号变化。",
        web_citations: sources(Math.min(count, 8)) }
      seedRows(info, "INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,?,'assistant',?,datetime('now'))",
        [mid, cid, index + 1, JSON.stringify(answer)])
      return mid
    })
    await context.route("**/*", async route => {
      const url = new URL(route.request().url())
      if (url.origin !== baseURL) {
        external.push(url.origin)
        return route.abort()
      }
      if (url.pathname.endsWith("/" + cid + "/messages")) {
        const response = await route.fetch({ maxRedirects: 0 })
        const json = await response.json()
        // Only extend the browser fixture. The server and SQLite stay within W1–W8.
        json.find((msg: { id: string }) => msg.id === ids[3]).content_json.web_citations = sources(10)
        delete json.find((msg: { id: string }) => msg.id === ids[0]).content_json.web_citations[0].snippet
        const pair = json.find((msg: { id: string }) => msg.id === ids[1]).content_json.web_citations
        const domain = "verylongdomain".repeat(4) + ".test"
        pair[1] = { ...pair[1], title: "长标题".repeat(50), domain, url: "https://" + domain, snippet: "A".repeat(500) }
        pair.push({ ...pair[0], citation_id: "W3", url: "javascript:alert(1)" })
        return route.fulfill({ response, json })
      }
      await route.continue()
    })
    await context.routeWebSocket("**/*", socket => { external.push(socket.url()); socket.close() })
    await page.addInitScript(prefs => {
      localStorage.setItem("examnotebook.workspace.prefs.v1", JSON.stringify(prefs))
      window.open = (...args) => { document.body.dataset.opened = JSON.stringify(args); return null }
    }, { themeMode, uiScale })
    await page.setViewportSize({ width, height })
    await page.emulateMedia({ reducedMotion: themeMode === "dark" ? "reduce" : "no-preference" })
    const button = (name: string) => page.getByRole("button", { name, exact: true }).first()
    await page.goto(width === 1440 ? "/" : "/?preview=fusion")
    // A local filter can inject scripts into the initial HTML. Block and count
    // these too, then require zero new requests from the conversation onwards.
    const injected = external.length
    expect(external.every(origin => new URL(origin).hostname === "local.adguard.org")).toBe(true)
    await button("切换课程").click()
    await button(title).click()
    if (width === 1440) {
      await page.getByRole("tab", { name: /^对话/ }).first().click()
      await page.getByTestId("left-conversations-drawer").getByRole("button", { name: /试题分析/ }).click()
    }
    const box = page.locator(".sn-journal-messages-wrap:visible").first()
    const answers = box.locator('[data-role="assistant"]')
    const panels = box.getByRole("region", { name: "网页参考" })
    await expect(panels).toHaveCount(4)
    await expect(page.locator("html")).toHaveAttribute("data-theme", themeMode)
    await expect(page.locator(".sn-workspace").first()).toHaveCSS("--sn-scale", String(uiScale))
    const input = page.locator(".sn-journal-composer-input:visible").first()
    await input.fill("待补充的草稿")
    const chips = ".sn-web-chip:not(.sn-web-more)"
    const toggle = ".sn-web-heading button"
    const details = "[data-web-id]"
    const panel = panels.last()
    const header = panel.locator(toggle)
    const shot = async (state: string) => {
      const file = label + "-" + state + ".png"
      await page.screenshot({ animations: "disabled",
        path: process.env.WEB_REF_REPORT ? join(process.env.WEB_REF_REPORT, file) : info.outputPath(file) })
    }
    const checkLayout = async () => {
      expect(await box.evaluate(el => [el, document.documentElement, ...el.querySelectorAll(".sn-web-refs, .sn-web-flow, .sn-web-details, [data-web-id]")]
        .filter(node => node.scrollWidth > node.clientWidth + 1 || (node !== el && node.scrollHeight > node.clientHeight + 2 &&
          getComputedStyle(node).overflowY === "auto")).map(node => node.className))).toEqual([])
    }
    await expect(panels.nth(0).locator(chips)).toHaveCount(1)
    await expect(panels.nth(1).locator(chips)).toHaveCount(2)
    await expect(panels.nth(2).locator(toggle)).toContainText("7 个网站 · 8 项")
    await expect(header).toHaveText("已搜索 9 个网站 · 10 项")
    await expect(panel.locator(details)).toHaveCount(0)
    await page.evaluate(() => document.fonts.ready)
    const visible = await panel.locator(chips).count()
    expect(width < 500 ? visible === 4 : [4,6,7].includes(visible)).toBeTruthy()
    if (width === 1440) expect(visible).toBeGreaterThanOrEqual(6)
    await expect(panel.locator(".sn-web-more")).toHaveText(/还有 \d+ 项/)
    await expect(panel.locator(".sn-web-more")).toContainText("还有 " + (10 - visible) + " 项")
    await expect(panels.nth(2).locator(".sn-web-more")).toContainText("还有 " + (8 - visible) + " 项")
    await box.evaluate(el => el.scrollTop = el.scrollHeight)
    await checkLayout()
    await shot("collapsed")
    await header.press("Enter")
    await expect(header).toHaveAttribute("aria-expanded", "true")
    await expect(panel.locator(details)).toHaveCount(10)
    await expect(panel.locator(details).first()).toBeInViewport()
    await header.evaluate(el => {
      const wrap = el.closest(".sn-journal-messages-wrap")!
      wrap.scrollBy({ top: el.getBoundingClientRect().top - wrap.getBoundingClientRect().top - 16, behavior: "instant" })
    })
    await checkLayout()
    await shot("expanded")
    await header.click()
    await panel.locator(".sn-web-more").click()
    const target = panel.locator(".is-target")
    await expect(target).toHaveAttribute("data-web-id", "W" + (visible + 1))
    await expect(target).toBeFocused()
    await expect(target).toBeInViewport()
    await page.keyboard.press("Escape")
    await expect(header).toBeFocused()
    await panel.locator(chips).nth(1).click()
    await expect(target).toHaveAttribute("data-web-id", "W2")
    await expect(target).toBeInViewport()
    await header.click()
    await answers.last().getByRole("button", { name: "[W10]", exact: true }).click()
    await expect(target).toHaveAttribute("data-web-id", "W10")
    await expect(target).toBeFocused()
    await expect(target).toBeInViewport({ ratio: .95 })
    await expect(target).toContainText("复习计划")
    await expect(target).toContainText("独立完成")
    if (themeMode === "dark") await shot("target")
    await expect(page.locator("body")).not.toHaveAttribute("data-opened")
    await target.getByRole("button").click()
    await expect(page.locator("body")).toHaveAttribute("data-opened", JSON.stringify(["https://research.test/9","_blank","noopener,noreferrer"]))
    await answers.nth(2).locator(".sn-web-inline").first().click()
    await expect(panels.nth(2).locator(".is-target")).toHaveAttribute("data-web-id", "W1")
    await expect(panels.nth(2).locator(".is-target")).toBeInViewport()
    await expect(target).toHaveAttribute("data-web-id", "W10")
    await panels.nth(1).locator(chips).last().click()
    await expect(panels.nth(1).locator(details)).toHaveCount(2)
    await expect(panels.nth(1).locator(".is-target")).toHaveAttribute("data-web-id", "W2")
    await panels.first().locator(chips).click()
    await expect(panels.first().locator(details)).toBeInViewport()
    await expect(panels.first().locator("p")).toHaveCount(0)
    await expect(input).toHaveValue("待补充的草稿")
    if (width === 1440) {
      const bounds = (await box.boundingBox())!
      await page.mouse.move(bounds.x + 80, bounds.y + 80)
      await page.keyboard.down("Control")
      await page.mouse.wheel(0, -200)
      await page.keyboard.up("Control")
      await expect.poll(() => box.evaluate(el => el.closest(".sn-tab-zoom-boundary")?.getAttribute("data-tab-zoom"))).toBe("1.2")
      await answers.last().locator(".sn-web-inline").last().click()
      await expect(target).toBeInViewport({ ratio: .95 })
      await expect(input).toHaveValue("待补充的草稿")
    }
    await checkLayout()
    console.log(label, { visible, external, errors })
    expect(errors).toEqual([])
    expect(external.slice(injected)).toEqual([])
  })
}
