import http from "node:http"
import { expect, test as browserTest } from "@playwright/test"
import { testWithMockChat } from "./mock-openai-sse"

browserTest("原厂联网被拒后保留草稿附件，同模型重试仅显示实际引文", async ({ page, request, baseURL }, testInfo) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const bodies: Record<string, unknown>[] = []
  const url = "https://citation.test/doc"
  const server = http.createServer(async (req, res) => {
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
  let providerId: string | undefined
  try {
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
    await active.getByLabel("本轮联网").check()
    await active.getByRole("button", { name: "发送", exact: true }).click()
    await expect(active).toContainText("关闭联网")
    await expect(active).not.toContainText("synthetic-secret")
    await expect(input).toHaveValue("合成查询")
    await expect(pending).toContainText("pending.txt")
    expect(bodies).toHaveLength(1)
    expect(await (await request.get(path + "/" + chat.id + "/messages")).json()).toEqual([])
    await active.getByRole("button", { name: "联网重试" }).click()
    await expect(active.getByRole("link", { name: /实际引文/ })).toHaveAttribute("href", url)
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
    await expect(active.getByLabel("本轮联网")).not.toBeChecked()
    await input.fill("缺少结构化来源")
    await active.getByLabel("本轮联网").check()
    await active.getByRole("button", { name: "发送", exact: true }).click()
    await expect(active).toContainText("模型未返回可核验的网页来源")
    await expect(active.getByRole("region", { name: "网页参考" })).toHaveCount(1)
    expect(bodies).toHaveLength(3)
  } finally {
    server.close()
    if (providerId) await request.delete("/api/v1/providers/" + providerId, { headers })
  }
})

const test = testWithMockChat("联网本机替身", ["外部信息 [W1]。"])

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
    await panel.getByLabel("搜索服务").selectOption("searxng")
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
    const toggle = active.getByLabel("本轮联网")
    await expect(toggle).not.toBeChecked()
    await active.getByTestId("composer-sources-trigger").click()
    const picker = page.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "仅限资料" }).click()
    await expect(toggle).toBeDisabled()
    await picker.getByRole("radio", { name: "自由问答" }).click()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    const input = active.getByLabel("输入课程问题")
    await input.fill("查询样本")
    await active.getByTestId("composer-temp-attach-input").setInputFiles({
      name: "private.txt", mimeType: "text/plain", buffer: Buffer.from("PRIVATE FILE CONTENT"),
    })
    const pending = active.getByTestId("composer-pending-attachments")
    await expect(pending).toContainText("private.txt")
    await toggle.check()
    await expect(active.locator(".sn-web-toggle")).toContainText(endpoint)
    await page.screenshot({ animations: "disabled", path: testInfo.outputPath("consent.png") })
    await active.getByRole("button", { name: "发送", exact: true }).click()
    await expect(active).toContainText("请求过多")
    await expect(input).toHaveValue("查询样本")
    await expect(pending).toContainText("private.txt")
    await expect(toggle).not.toBeChecked()
    expect(upstream.requests).toHaveLength(0)
    await active.getByRole("button", { name: "联网重试" }).click()
    const link = active.getByRole("link", { name: /合成资料/ })
    await expect(link).toHaveAttribute("href", "https://edu.test/page")
    await expect(pending).toHaveCount(0)
    await expect(input).toHaveValue("")
    expect(queries).toEqual(["ExamNotebook", "查询样本", "查询样本"])
    expect(upstream.requests).toHaveLength(1)
    expect(upstream.requests[0].body).not.toHaveProperty("web_search_options")
    expect(JSON.stringify(upstream.requests[0].body)).toContain("PRIVATE FILE CONTENT")
    await openChat()
    await expect(link).toBeVisible()
    await page.screenshot({ animations: "disabled", path: testInfo.outputPath("refs.png") })
    await page.setViewportSize({ width: 390, height: 844 })
    await page.getByRole("button", { name: "工作区", exact: true }).click()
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
    await page.getByRole("button", { name: "工作区", exact: true }).click()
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
  const select = page.locator('[data-slot="chat"] select')
  const original = await select.inputValue()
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
  await select.selectOption("")
  await snapshot
  try {
    await panel.getByRole("button", { name: "移除搜索配置" }).click()
    await expect(panel).toContainText("已移除")
  } finally {
    release()
  }
  await expect(select).toBeEnabled()
  await expect(panel.getByLabel(/搜索端点/)).toHaveValue("")
  await expect(panel.getByLabel("搜索服务")).toHaveValue("")
  await expect(panel.getByLabel(/搜索密钥/)).toHaveValue("")
  await expect(allow).toHaveValue("")
  await expect(panel.getByLabel("域名黑名单")).toHaveValue("")
  await expect(count).toHaveValue("5")
  await expect(panel.getByRole("button", { name: "保存搜索配置" })).toBeDisabled()
  const revision = await configure(6)
  await select.selectOption(original)
  await expect(count).toHaveValue("6")
  await expect(panel.getByLabel(/搜索端点/)).toHaveValue(endpoint)
  await expect(allow).toHaveValue("edu.test")
  await allow.fill("draft.test")
  const updated = await configure(2, revision)
  await select.selectOption("")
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
  await select.selectOption(original)
  await expect(panel).toContainText("配置已失效")
  await expect(panel.getByRole("button", { name: "测试连接" })).toBeDisabled()
  await request.delete("/api/v1/providers/web-search/config?revision=" + updated, { headers })
  await select.selectOption("")
  await expect(panel.getByLabel("搜索服务")).toHaveValue("")
  await expect(count).toHaveValue("5")
})
