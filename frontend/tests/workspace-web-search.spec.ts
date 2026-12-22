import http from "node:http"
import { expect, test as browserTest } from "@playwright/test"
import { testWithMockChat } from "./mock-openai-sse"

browserTest.use({
  actionTimeout: 6000,
  serviceWorkers: "block",
  launchOptions: { args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"] },
})
browserTest.beforeEach(async ({ context, baseURL }) => {
  const blocked: string[] = []
  await context.route("**/*", route => {
    const url = new URL(route.request().url())
    if (url.origin === baseURL) return route.continue()
    blocked.push(url.origin)
    return route.abort()
  })
  await context.routeWebSocket("**/*", socket => { blocked.push(socket.url()); socket.close() })
  context.on("close", () => console.log("Blocked", blocked.length, blocked))
})

browserTest("原厂联网被拒后保留草稿附件，同模型重试仅显示实际引文", async ({ page, request, baseURL }, testInfo) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  await page.setViewportSize({ width: 1440, height: 900 })
  const queries: string[] = []
  const bodies: Record<string, unknown>[] = []
  const url = "https://citation.test/doc"
  const server = http.createServer(async (req, res) => {
    if (req.url?.startsWith("/search")) {
      queries.push(new URL(req.url, "http://localhost").searchParams.get("q")!)
      res.writeHead(200, { "Content-Type": "application/json" })
      res.end(JSON.stringify({ results: [{ url: "https://edu.test/", title: "外部资料", content: "合成摘录" }] }))
      return
    }
    const chunks: Buffer[] = []
    for await (const chunk of req) chunks.push(chunk)
    bodies.push(JSON.parse(Buffer.concat(chunks).toString()))
    if (bodies.length === 1) {
      res.writeHead(403, { "Content-Type": "application/json" })
      res.end(JSON.stringify({ error: { message: "deepseek_web_search denied synthetic-secret" } }))
      return
    }
    res.writeHead(200, { "Content-Type": "text/event-stream" })
    const delta = bodies.length === 3 ? { content: "仅正文 https://text.test/" } : {
      content: "合成回答",
      server_tool_calls: [{ calls: [{ sources: [{ url: "https://unused.test/" }, { url, snippet: "已引用摘录" }] }] }],
      annotations: [{ url_citation: { url, title: "实际引文" } }],
    }
    res.end("data: " + JSON.stringify({ choices: [{ delta, finish_reason: "stop" }] }) + "\n\ndata: [DONE]\n\n")
  })
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve))
  const addr = server.address()
  if (!addr || typeof addr === "string") throw Error("替身启动失败")
  let revision: string | undefined
  let providerId: string | undefined
  try {
    const search = await request.put("/api/v1/providers/web-search/config", { headers, data: {
      preset: "searxng", endpoint: "http://127.0.0.1:" + addr.port + "/search", revision: "",
    } })
    expect(search.ok()).toBeTruthy()
    revision = (await search.json()).revision
    const provider = await request.post("/api/v1/providers", { headers, data: {
      preset_id: "deepseek", name: "直连替身", api_key: "synthetic-secret",
      base_url: "http://127.0.0.1:" + addr.port + "/v1",
    } })
    expect(provider.ok()).toBeTruthy()
    providerId = (await provider.json()).id
    const slots = await request.put("/api/v1/providers/slots", { headers, data: {
      slots: [{ slot: "chat", provider_id: providerId, model_id: "deepseek-flash" }],
    } })
    expect(slots.ok()).toBeTruthy()
    const course = await (await request.post("/api/v1/notebooks", { headers, data: { title: "原厂联网课" } })).json()
    const path = "/api/v1/notebooks/" + course.id + "/conversations"
    const chat = await (await request.post(path, { headers, data: { title: "原厂合成" } })).json()
    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: course.title, exact: true }).click()
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator('[data-conversation-row-id="' + chat.id + '"]').click()
    const active = page.getByRole("region", { name: /^会话：/ })
    await active.getByTestId("composer-sources-trigger").click()
    const picker = page.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "自由问答" }).click()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    const input = active.getByLabel("输入课程问题")
    await input.fill("合成查询")
    await active.getByTestId("composer-temp-attach-input").setInputFiles({
      name: "pending.txt", mimeType: "text/plain", buffer: Buffer.from("test"),
    })
    const pending = active.getByTestId("composer-pending-attachments")
    await expect(pending).toContainText("pending.txt")
    const toggle = active.getByTestId("composer-web-trigger")
    const menu = active.getByRole("region", { name: "联网搜索" })
    await expect(toggle).toHaveAccessibleName("联网 · 关闭")
    await toggle.press("Enter")
    await expect(menu.getByRole("button", { name: /模型自带/ })).toHaveAttribute("aria-pressed", "true")
    await menu.getByRole("button", { name: "仅本轮" }).click()
    const summary = menu.locator(".sn-web-summary")
    const notice = menu.locator(".sn-web-notice")
    await expect(summary).toHaveText("模型自带联网，不切换备用")
    await expect(notice).toHaveCount(0)
    const summaryMetrics = await summary.evaluate(el => {
      const cs = getComputedStyle(el)
      return { height: el.getBoundingClientRect().height, lineHeight: parseFloat(cs.lineHeight), whiteSpace: cs.whiteSpace }
    })
    expect(summaryMetrics.whiteSpace).toBe("nowrap")
    expect(summaryMetrics.height).toBeLessThanOrEqual(summaryMetrics.lineHeight * 1.35)
    const detailBtn = menu.getByRole("button", { name: "详情", exact: true })
    await expect(detailBtn).toHaveAttribute("aria-expanded", "false")
    await page.screenshot({ path: testInfo.outputPath("dual.png") })
    await detailBtn.click()
    const collapseBtn = menu.getByRole("button", { name: "收起", exact: true })
    await expect(collapseBtn).toHaveAttribute("aria-expanded", "true")
    await expect(menu).toBeVisible()
    await expect(notice).toContainText("模型可从问题、历史、资料和附件生成查询并转交搜索服务，不切换备用模型。")
    await page.screenshot({ path: testInfo.outputPath("dual-expanded.png") })
    await collapseBtn.click()
    await expect(detailBtn).toHaveAttribute("aria-expanded", "false")
    await expect(notice).toHaveCount(0)
    await page.keyboard.press("Escape")
    await expect(toggle).toBeFocused()
    expect(bodies).toHaveLength(0)
    await active.getByRole("button", { name: "发送", exact: true }).click()
    await expect(active).toContainText("关闭联网")
    await expect(active).not.toContainText("synthetic-secret")
    await expect(input).toHaveValue("合成查询")
    await expect(pending).toContainText("pending.txt")
    expect(bodies).toHaveLength(1)
    expect(await (await request.get(path + "/" + chat.id + "/messages")).json()).toEqual([])
    await active.getByRole("button", { name: "联网重试" }).click()
    await active.getByRole("button", { name: /已搜索 1 个网站/ }).click()
    await expect(active.getByRole("button", { name: /W1\] 实际引文/ })).toHaveAttribute("title", "打开 " + url)
    await expect(active).toContainText("已引用摘录")
    await expect(active).not.toContainText("unused.test")
    await expect(pending).toHaveCount(0)
    await expect(input).toHaveValue("")
    expect(bodies).toHaveLength(2)
    for (const body of bodies) {
      expect(body.model).toBe("deepseek-flash")
      expect(body.tools).toEqual([{ type: "deepseek_web_search", name: "deepseek_web_search" }])
      expect(body).not.toHaveProperty("web_search_options")
    }
    await page.screenshot({ path: testInfo.outputPath("direct-search.png") })
    await expect(toggle).toHaveAccessibleName("联网 · 关闭")
    await input.fill("缺少结构化来源")
    await toggle.click()
    await menu.getByRole("button", { name: "仅本轮" }).click()
    await active.getByRole("button", { name: "发送", exact: true }).click()
    await expect(active).toContainText("模型未返回可核验的网页来源")
    await expect(active.getByRole("region", { name: "网页参考" })).toHaveCount(1)
    expect(bodies).toHaveLength(3)
    expect(queries).toEqual([])
    await toggle.click()
    await menu.getByRole("button", { name: /外部搜索 API/ }).click()
    await menu.getByRole("button", { name: "常驻开启" }).click()
    for (const text of ["第一次外查", "第二次外查"]) {
      await input.fill(text)
      await input.press("Enter")
      await expect(input).toHaveValue("")
      await expect(toggle).toHaveAccessibleName(/常驻开启 · 外部/)
    }
    expect(queries).toEqual(["第一次外查", "第二次外查"])
    expect(bodies).toHaveLength(5)
    for (const body of bodies.slice(3)) expect(body).not.toHaveProperty("tools")
    await toggle.click()
    await menu.getByRole("button", { name: "关闭" }).click()
    await input.fill("普通提问")
    await input.press("Enter")
    await expect(input).toHaveValue("")
    expect(bodies).toHaveLength(6)
    expect(bodies[5]).not.toHaveProperty("tools")
    expect(queries).toHaveLength(2)

    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("button", { name: "深色", exact: true }).click()
    const hex = page.getByLabel("自定义颜色代码", { exact: true })
    await hex.fill("#8253b9")
    await hex.blur()
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-accent", "custom")
    const scale = page.getByRole("spinbutton", { name: "界面缩放百分比" })
    await scale.fill("175")
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-scale", "1.75")
    await page.getByRole("button", { name: "关闭设置" }).click()
    for (const width of [1440, 390]) {
      if (width === 390) {
        await page.setViewportSize({ width, height: 844 })
        await expect(toggle).toBeVisible()
      }
      await toggle.click()
      await menu.getByRole("button", { name: "常驻开启" }).click()
      await expect(summary).toHaveText("仅发查询词给 SearXNG")
      await expect(notice).toHaveCount(0)
      const zoomSummary = await summary.evaluate(el => {
        const cs = getComputedStyle(el)
        return { height: el.getBoundingClientRect().height, lineHeight: parseFloat(cs.lineHeight), whiteSpace: cs.whiteSpace }
      })
      expect(zoomSummary.whiteSpace).toBe("nowrap")
      expect(zoomSummary.height).toBeLessThanOrEqual(zoomSummary.lineHeight * 1.35)
      await expect(detailBtn).toHaveAttribute("aria-expanded", "false")
      await page.screenshot({ path: testInfo.outputPath("zoom-" + width + ".png") })
      await detailBtn.click()
      await expect(collapseBtn).toHaveAttribute("aria-expanded", "true")
      await expect(menu).toBeVisible()
      await expect(notice).toContainText("http://127.0.0.1:" + addr.port + "/search")
      await expect(notice).toContainText("仅接收本轮问题的查询词（最多 160 字）")
      await expect(notice).toContainText("直连替身 · deepseek-flash")
      await expect(notice).toContainText("不切换备用模型")
      await page.screenshot({ path: testInfo.outputPath("zoom-" + width + "-expanded.png") })
      await collapseBtn.click()
      await expect(detailBtn).toHaveAttribute("aria-expanded", "false")
      await expect(notice).toHaveCount(0)
      const positions = await active.locator(".sn-composer-bar button:visible").evaluateAll(buttons =>
        buttons.filter(b => !b.closest(".sn-web-menu")).map(b => {
          const r = b.getBoundingClientRect()
          return [r.left, r.right, r.y + r.height / 2, r.width, r.height]
        }))
      expect(positions.length).toBeGreaterThanOrEqual(6)
      for (const [i, [left, right, center, w, h]] of positions.entries()) {
        expect(Math.abs(center - positions[0][2])).toBeLessThan(2)
        expect(left).toBeGreaterThanOrEqual(i ? positions[i-1][1] - 1 : 0)
        expect(right).toBeLessThanOrEqual(width)
        if (width === 390) expect(Math.min(w, h)).toBeGreaterThanOrEqual(43)
      }
      await page.keyboard.press("Escape")
    }
  } finally {
    if (revision) await request.delete("/api/v1/providers/web-search/config?revision=" + revision, { headers })
    server.close()
    if (providerId) await request.delete("/api/v1/providers/" + providerId, { headers })
  }
})

const test = testWithMockChat("联网本机替身", ["外部信息 [W1]。"])

test("联网授权不跨会话、刷新或模型，强制联网不能用于仅限资料", async ({ page, request, baseURL, upstream }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const providers = await (await request.get("/api/v1/providers")).json()
  const mock = providers.providers.find((p: { name: string }) => p.name === "联网本机替身")
  const result = await request.patch("/api/v1/providers/" + mock.id, { headers, data: { models: [
    { id: "mock-v4-chat", display_name: "自带搜索", web_search_mode: "optional" },
    { id: "mandatory", display_name: "固定搜索", web_search_mode: "native" },
    { id: "no-search", display_name: "普通回答", web_search_mode: "none" },
  ] } })
  expect(result.ok()).toBeTruthy()
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title: "联网隔离课" } })).json()
  const path = "/api/v1/notebooks/" + course.id + "/conversations"
  const create = async (title: string) => (await request.post(path, { headers, data: { title } })).json()
  const first = await create("会话甲")
  const other = await create("会话乙")
  async function enter() {
    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: course.title, exact: true }).click()
    await page.getByRole("tab", { name: /^对话/ }).click()
    await page.locator('[data-conversation-row-id="' + first.id + '"]').click()
  }
  await enter()
  const active = page.getByRole("region", { name: /^会话：/ })
  const input = active.getByLabel("输入课程问题")
  const toggle = active.getByTestId("composer-web-trigger")
  const setMode = async (name: string) => {
    await active.getByTestId("composer-sources-trigger").click()
    await page.getByRole("radio", { name, exact: true }).click()
    await page.getByRole("button", { name: "关闭资料选择菜单" }).click()
  }
  const model = async (name: string) => {
    await active.getByTestId("composer-model-trigger").click()
    const saved = page.waitForResponse(r => r.url().endsWith("/settings/learning") && r.request().method() === "PUT")
    await page.getByRole("option", { name: new RegExp(name) }).click()
    expect((await saved).ok()).toBeTruthy()
  }
  const always = async () => {
    await toggle.click()
    await active.getByRole("button", { name: "常驻开启", exact:true }).click()
    await page.keyboard.press("Escape")
    await expect(toggle).toHaveAccessibleName(/常驻开启/)
  }
  await setMode("自由问答")
  await always()
  await input.fill("草稿只在会话甲")
  await page.locator('[data-conversation-row-id="' + other.id + '"]').click()
  await expect(input).toHaveValue("")
  await expect(toggle).toHaveAccessibleName(/^联网 · 关闭/)
  await enter()
  await expect(input).toHaveValue("草稿只在会话甲")
  await expect(toggle).toHaveAccessibleName(/^联网 · 关闭/)
  await setMode("自由问答")
  await always()
  const settings = "/api/v1/settings/learning"
  const original = await (await request.get(settings)).json()
  try {
    await model("普通回答")
    await expect(toggle).toHaveAccessibleName(/^联网 · 关闭/)
    await model("固定搜索")
    await expect(toggle).toHaveAccessibleName(/原生联网，无法关闭/)
    await setMode("仅限资料")
    await input.press("Enter")
    await expect(active.getByRole("alert")).toContainText("仅限资料时不可联网")
    await expect(input).toHaveValue("草稿只在会话甲")
    expect(upstream.requests).toHaveLength(0)
  } finally {
    expect((await request.put(settings, { headers, data: original })).ok()).toBeTruthy()
  }
})

test("独立搜索按轮授权、失败保留草稿附件、重试与笔记", async ({ page, request, baseURL, upstream }, testInfo) => {
  const queries: string[] = []
  const engine = http.createServer((req, res) => {
    queries.push(new URL(req.url!, "http://localhost").searchParams.get("q")!)
    res.writeHead(queries.length === 2 ? 429 : 200, { "Content-Type": "application/json" })
    res.end(JSON.stringify({ results: [
      { url: "javascript:alert(1)", title: "危险内容" },
      { url: "https://edu.test/page", title: "合成资料", content: "外部摘录样本" },
    ] }))
  })
  await new Promise<void>(resolve => engine.listen(0, "127.0.0.1", resolve))
  const addr = engine.address()
  if (!addr || typeof addr === "string") throw Error("本机搜索启动失败")
  const endpoint = "http://127.0.0.1:" + addr.port + "/search"
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const errors: string[] = []
  page.on("pageerror", e => errors.push(e.message))
  try {
    const course = await (await request.post("/api/v1/notebooks", { headers, data: { title: "网页实验课" } })).json()
    const path = "/api/v1/notebooks/" + course.id + "/conversations"
    const chat = await (await request.post(path, { headers, data: { title: "受控查询" } })).json()
    await page.goto("/")
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("tab", { name: "模型与厂商" }).click()
    await page.getByTestId("settings-tab-slots").click()
    const panel = page.locator('[data-slot="web_search"]')
    await panel.getByLabel("搜索服务").click()
    await page.getByRole("option",{name:/SearXNG/i}).click()
    await panel.getByLabel(/搜索端点/).fill(endpoint + "  ")
    await panel.getByLabel(/搜索密钥/).fill("synthetic-search")
    await panel.getByLabel("域名白名单").fill("Edu.Test，Docs.Example.Org")
    await panel.getByLabel("域名黑名单").fill("Bad.Test")
    await panel.getByLabel(/每轮结果数/).fill("3")
    await panel.getByRole("button", { name: "保存搜索配置" }).click()
    await expect(panel).toContainText("已保存")
    await expect(panel.getByLabel(/搜索端点/)).toHaveValue(endpoint)
    await expect(panel.getByLabel(/搜索密钥/)).toHaveValue("")
    await expect(panel.getByLabel("域名白名单")).toHaveValue("edu.test, docs.example.org")
    await expect(panel.getByLabel("域名黑名单")).toHaveValue("bad.test")
    await expect(panel.getByLabel(/每轮结果数/)).toHaveValue("3")
    await expect(panel.getByRole("button", { name: "保存搜索配置" })).toBeDisabled()
    await panel.getByRole("button", { name: "测试连接" }).click()
    await expect(panel).toContainText("连接正常")
    await panel.screenshot({ path: testInfo.outputPath("settings.png") })

    async function openChat() {
      await page.goto("/")
      await page.getByRole("button", { name: "切换课程", exact: true }).click()
      await page.getByRole("button", { name: course.title, exact: true }).click()
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator('[data-conversation-row-id="' + chat.id + '"]').click()
    }
    await openChat()
    const active = page.getByRole("region", { name: /^会话：/ })
    const toggle = active.getByTestId("composer-web-trigger")
    await expect(toggle).toHaveAccessibleName(/^联网 · 关闭/)
    await active.getByTestId("composer-sources-trigger").click()
    const picker = page.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "仅限资料" }).click()
    await expect(toggle).toHaveAccessibleName(/仅限资料时不可联网/)
    await picker.getByRole("radio", { name: "自由问答" }).click()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    const input = active.getByLabel("输入课程问题")
    await input.fill("查询样本")
    await active.getByTestId("composer-temp-attach-input").setInputFiles({
      name: "private.txt", mimeType: "text/plain", buffer: Buffer.from("PRIVATE FILE CONTENT"),
    })
    const pending = active.getByTestId("composer-pending-attachments")
    await expect(pending).toContainText("private.txt")
    await toggle.click()
    await active.getByRole("button", { name: "仅本轮" }).click()
    await expect(active.locator(".sn-web-summary")).toHaveText("仅发查询词给 SearXNG")
    await expect(active.locator(".sn-web-notice")).toHaveCount(0)
    await active.getByRole("button", { name: "详情", exact: true }).click()
    await expect(active.locator(".sn-web-notice")).toContainText(endpoint)
    await expect(active.locator(".sn-web-notice")).toContainText("最多 160 字")
    await expect(active.locator(".sn-web-notice")).toContainText("不切换备用模型")
    await page.screenshot({ animations: "disabled", path: testInfo.outputPath("consent.png") })
    await active.getByRole("button", { name: "收起", exact: true }).click()
    await expect(active.locator(".sn-web-notice")).toHaveCount(0)
    await active.getByRole("button", { name: "发送", exact: true }).click()
    await expect(active).toContainText("请求过多")
    await expect(input).toHaveValue("查询样本")
    await expect(pending).toContainText("private.txt")
    await expect(toggle).toHaveAccessibleName("联网 · 关闭")
    expect(upstream.requests).toHaveLength(0)
    await active.getByRole("button", { name: "联网重试" }).click()
    const link = active.getByRole("button", { name: /W1\] 合成资料/ })
    const showRef = async () => active.getByRole("button", { name: "已搜索 1 个网站", exact: true }).click()
    await showRef()
    await expect(link).toHaveAttribute("title", "打开 https://edu.test/page")
    await expect(pending).toHaveCount(0)
    await expect(input).toHaveValue("")
    expect(queries).toEqual(["ExamNotebook", "查询样本", "查询样本"])
    expect(upstream.requests).toHaveLength(1)
    expect(upstream.requests[0].body).not.toHaveProperty("web_search_options")
    expect(JSON.stringify(upstream.requests[0].body)).toContain("PRIVATE FILE CONTENT")
    await openChat()
    await showRef()
    await expect(link).toBeVisible()
    await page.screenshot({ animations: "disabled", path: testInfo.outputPath("refs.png") })
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(link).toBeInViewport()
    await page.screenshot({ animations: "disabled", path: testInfo.outputPath("phone-chat.png") })
    await page.setViewportSize({ width: 1280, height: 720 })
    await active.getByRole("button", { name: "保存到笔记", exact: true }).click()
    const receipt = page.waitForResponse(res => res.url().endsWith("/notes/from-chat-turn"))
    await page.getByRole("button", { name: "确认保存" }).click()
    expect((await (await receipt).json()).note.markdown).toContain("https://edu.test/page")
    await page.getByRole("dialog", { name: "保存到本课程笔记" }).getByLabel("关闭对话框").click()
    await page.getByRole("button", { name: "笔记", exact: true }).click()
    await page.getByRole("button", { name: /^查询样本/ }).first().click()
    await page.getByRole("button", { name: "预览", exact: true }).click()
    await expect(page.getByLabel("笔记正文预览").getByRole("link", { name: "W1 · edu.test" }))
      .toHaveAttribute("href", "https://edu.test/page")
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.getByLabel("笔记正文预览")).toBeVisible()
    await page.screenshot({ animations: "disabled", path: testInfo.outputPath("narrow.png") })
    expect(errors).toEqual([])
  } finally {
    const slots = await (await request.get("/api/v1/providers/slots")).json()
    const revision = slots.slots.find((s: { slot: string }) => s.slot === "web_search")?.config.revision
    if (revision) await request.delete("/api/v1/providers/web-search/config?revision=" + revision, { headers })
    engine.close()
  }
})

test("移除清空搜索表单，槽位刷新同步空闲表单并保留未保存草稿", async ({ page, request, baseURL, upstream }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const endpoint = "http://127.0.0.1:" + upstream.port + "/search"
  async function configure(count: number, revision = "") {
    const response = await request.put("/api/v1/providers/web-search/config", {
      headers, data: { preset: "searxng", endpoint, allow: ["edu.test"], deny: ["bad.test"], count, revision },
    })
    expect(response.ok()).toBeTruthy()
    return (await response.json()).revision
  }
  await configure(7)
  await page.goto("/")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", { name: "模型与厂商" }).click()
  await page.getByTestId("settings-tab-slots").click()
  const panel = page.locator('[data-slot="web_search"]')
  const select = page.locator('[data-slot="chat"] .sn-choice')
  const original = await select.locator(".sn-choice-text").innerText()
  const change = async (name?: string) => {
    await select.click()
    const options = page.locator(".sn-choice-list:popover-open [role=option]")
    await (name ? options.filter({hasText:name}).first() : options.first()).click()
  }
  const count = panel.getByLabel(/每轮结果数/)
  const allow = panel.getByLabel("域名白名单")
  await expect(count).toHaveValue("7")
  await panel.getByLabel(/搜索密钥/).fill("unsaved-key")
  // 其他槽位的旧回执可能晚于移除操作抵达。
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let ready!: () => void
  const snapshot = new Promise<void>(resolve => { ready = resolve })
  await page.route("**/api/v1/providers/slots", async route => {
    const response = await route.fetch()
    ready()
    await gate
    await route.fulfill({ response })
  }, { times: 1 })
  await change()
  await snapshot
  try {
    await panel.getByRole("button", { name: "移除搜索配置" }).click()
    await expect(panel).toContainText("已移除")
  } finally {
    release()
  }
  await expect(select).toBeEnabled()
  await expect(panel.getByLabel(/搜索端点/)).toHaveValue("")
  await expect(panel.getByLabel("搜索服务")).toHaveText("请选择搜索服务")
  await expect(panel.getByLabel(/搜索密钥/)).toHaveValue("")
  await expect(allow).toHaveValue("")
  await expect(panel.getByLabel("域名黑名单")).toHaveValue("")
  await expect(count).toHaveValue("5")
  await expect(panel.getByRole("button", { name: "保存搜索配置" })).toBeDisabled()
  const revision = await configure(6)
  await change(original)
  await expect(count).toHaveValue("6")
  await expect(panel.getByLabel(/搜索端点/)).toHaveValue(endpoint)
  await expect(allow).toHaveValue("edu.test")
  await allow.fill("draft.test")
  const updated = await configure(2, revision)
  await change()
  await expect(panel).toContainText("配置已在别处更新")
  await expect(allow).toHaveValue("draft.test")
  await expect(count).toHaveValue("6")
  await expect(panel.getByRole("button", { name: "保存搜索配置" })).toBeDisabled()
  await panel.getByRole("button", { name: "放弃草稿并载入最新配置" }).click()
  await expect(count).toHaveValue("2")
  await expect(allow).toHaveValue("edu.test")
  await page.route("**/api/v1/providers/slots", async route => {
    const response = await route.fetch()
    const json = await response.json()
    json.slots.find((s: { slot: string }) => s.slot === "web_search").config = { invalid: true }
    await route.fulfill({ response, json })
  }, { times: 1 })
  await change(original)
  await expect(panel).toContainText("配置已失效")
  await expect(panel.getByRole("button", { name: "测试连接" })).toBeDisabled()
  await request.delete("/api/v1/providers/web-search/config?revision=" + updated, { headers })
  await change()
  await expect(panel.getByLabel("搜索服务")).toHaveText("请选择搜索服务")
  await expect(count).toHaveValue("5")
})
