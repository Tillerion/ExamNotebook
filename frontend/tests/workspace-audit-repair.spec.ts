import { configureMockChat, startMockOpenAISseServer, testWithMockChat } from "./mock-openai-sse"
import { expect, test, type Page } from "@playwright/test"
import { readFileSync } from "node:fs"

async function chooseCourse(page: Page, title: string) {
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: new RegExp(title) }).click()
}

async function openConversation(page: Page, title: string) {
  const input = page.getByRole("textbox", { name: "输入课程问题" })
  if (await input.isVisible()) return input
  const desktop = page.getByRole("tab", { name: /^对话/ })
  if (await desktop.isVisible()) await desktop.click()
  else await page.getByRole("button", { name: "打开会话列表" }).click()
  await page.getByTestId("left-conversations-drawer")
    .getByRole("button", { name: new RegExp(title) }).click()
  return input
}

test("选择云端向量前可看到资料外发提示，设置切换后持续可查", async ({ page, request, baseURL }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const created = await request.post("/api/v1/notebooks", { headers, data: { title: "云端向量合成验收" } })
  expect(created.status()).toBe(201)
  await page.goto("/")
  await chooseCourse(page, "云端向量合成验收")
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", { name: "解析与检索" }).click()
  const embedding = page.getByTestId("embedding-backend-select")
  await expect(embedding).toHaveValue("local_onnx")
  await expect(embedding).toHaveAccessibleDescription(/导入或重索引.*资料文本.*检索问题.*向量厂商/)
  await expect(embedding.locator('option[value="provider_slot"]')).toBeDisabled()
  const rejected = await request.put("/api/v1/knowledge/parsers/settings", {headers, data:{embedding_backend:"provider_slot"}})
  expect(rejected.status()).toBe(422)
  const provider = await request.post("/api/v1/providers", { headers, data: {
    name:"合成向量测试", preset_id:"vllm", protocol:"openai_compat", api_key:"synthetic-fixture",
    base_url:"http://127.0.0.1:1/v1", enabled:true, models:[{id:"mock-vector",display_name:"向量",slots:["embedding"]}],
  } })
  expect(provider.status()).toBe(201)
  const providerId = (await provider.json()).id
  const bound = await request.put("/api/v1/providers/slots", {headers,data:{slots:[
    {slot:"embedding",provider_id:providerId,model_id:"mock-vector"},
  ]}})
  expect(bound.ok()).toBeTruthy()
  await page.getByRole("tab",{name:"外观",exact:true}).click()
  await page.getByRole("tab",{name:"解析与检索"}).click()
  page.once("dialog", dialog => dialog.dismiss())
  await embedding.selectOption("provider_slot")
  await expect(embedding).toHaveValue("local_onnx")
  page.once("dialog", dialog => dialog.accept())
  const saved = page.waitForResponse(res => res.url().endsWith("/knowledge/parsers/settings")
    && res.request().method() === "PUT" && res.ok())
  await embedding.selectOption("provider_slot")
  await saved
  await expect(embedding).toHaveAccessibleDescription(/资料文本.*检索问题/)
  const settings = await request.get("/api/v1/knowledge/parsers")
  expect(settings.ok()).toBeTruthy()
  expect((await settings.json()).settings.embedding_backend).toBe("provider_slot")
  const reset = await request.put("/api/v1/knowledge/parsers/settings", {
    headers, data: { embedding_backend: "local_onnx" },
  })
  expect(reset.ok()).toBeTruthy()
  await request.delete("/api/v1/providers/" + providerId, {headers})
})

test("刷新另一标签不会删除空会话，草稿可在原标签恢复", async ({ page, context, request, baseURL }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const courseA = await (await request.post("/api/v1/notebooks", { headers, data: { title: "并发复核甲" } })).json()
  const courseB = await (await request.post("/api/v1/notebooks", { headers, data: { title: "并发复核乙" } })).json()
  const path = `/api/v1/notebooks/${courseB.id}/conversations`
  const conversation = await (await request.post(path, { headers, data: { title: "保留草稿" } })).json()
  const second = await context.newPage()
  await page.goto("/")
  await chooseCourse(page, courseA.title)
  await second.goto("/")
  await chooseCourse(second, courseB.title)
  const input = await openConversation(second, conversation.title)
  await input.fill("尚未发送的课程问题")
  await page.reload()
  await expect(page.getByRole("button", { name: "切换课程" })).toBeVisible()
  expect((await request.get(`${path}/${conversation.id}/messages`)).status()).toBe(200)
  await second.reload()
  await chooseCourse(second, courseB.title)
  await expect(await openConversation(second, conversation.title)).toHaveValue("尚未发送的课程问题")
})

const testWithToggle = testWithMockChat("跨窗口合成平台", ["这是一条本地测试回复。"])

testWithToggle("跨窗口停用和恢复平台时对话和命题同步更新，保留草稿", async ({
  page, request, baseURL, context, upstream,
}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "跨窗口平台开关验收"
  const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(created.status()).toBe(201)
  const { id } = await created.json()
  const conv = await request.post(`/api/v1/notebooks/${id}/conversations`, { headers, data: { title: "合成对话" } })
  expect(conv.status()).toBe(201)
  const settings = await context.newPage()
  const exam = await context.newPage()
  for (const tab of [page, exam, settings]) {
    await tab.goto("/")
    await chooseCourse(tab, title)
  }
  const input = await openConversation(page, "合成对话")
  await input.fill("窗口中的未发送问题")
  await page.getByTestId("composer-model-trigger").click()
  const hub = page.getByRole("radio", { name: "模型厂商", exact: true })
  await expect(hub).toBeEnabled()
  await exam.locator('[data-studio-item-id="exam-paper"]').click()
  const view = exam.getByTestId("forge-exam-view")
  await view.locator(".sn-custom-options > summary").click()
  await view.getByTestId("exam-quality-deep").click()
  const picker = view.getByTestId("forge-model-trigger")
  const critic = view.getByTestId("exam-critic-model-select")
  const submit = view.getByTestId("exam-generate-btn")
  await expect(picker).toContainText("跨窗口合成平台")
  async function checkCritic(visible:boolean){
    await critic.click()
    await expect(exam.getByRole("option",{name:/自动 ·/})).toBeVisible()
    const platform=exam.getByRole("option",{name:/跨窗口合成平台/})
    if(visible)await expect(platform.first()).toBeVisible()
    else await expect(platform).toHaveCount(0)
    await exam.keyboard.press("Escape")
  }
  await checkCritic(true)
  await expect(submit).toBeEnabled()

  await settings.getByRole("button", { name: "设置", exact: true }).click()
  await settings.getByRole("tab", { name: "模型与厂商" }).click()
  await settings.getByRole("button", { name: /跨窗口合成平台/ }).click()
  const toggle = settings.getByRole("switch", { name: /用该平台/ })
  await expect(toggle).toHaveAttribute("aria-checked", "true")
  await toggle.click()
  await expect(toggle).toHaveAttribute("aria-checked", "false")
  await expect.soft(hub).toBeDisabled()
  await expect.soft(submit).toBeDisabled()
  await expect.soft(picker).toHaveCount(0)
  await checkCritic(false)
  await expect(input).toHaveValue("窗口中的未发送问题")
  await toggle.click()
  await expect(toggle).toHaveAttribute("aria-checked", "true")
  await expect(hub).toBeEnabled()
  await expect(picker).toContainText("跨窗口合成平台")
  await checkCritic(true)
  await expect(submit).toBeEnabled()
  await expect(input).toHaveValue("窗口中的未发送问题")
  expect(upstream.requests).toHaveLength(0)
})

for (const change of ["刷新页面", "停用原平台", "另一窗口改选", "平台目录读取失败"] as const) {
  testWithToggle(`同名模型在${change}后不把草稿交给另一平台`, async ({
    page, request, baseURL, context, upstream,
  }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = "同名模型验收" + change
    const defaults = await request.get("/api/v1/settings/learning")
    expect(defaults.ok()).toBeTruthy()
    const originalDefaults = await defaults.json()
    const second = await startMockOpenAISseServer(["第二平台合成回复"])
    let secondId: string | undefined
    try {
      secondId = await configureMockChat(request, headers, "第二合成平台", second.port)
      const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
      expect(created.status()).toBe(201)
      const { id } = await created.json()
      const conv = await request.post(`/api/v1/notebooks/${id}/conversations`, { headers, data: { title: "同名模型对话" } })
      expect(conv.status()).toBe(201)
      await page.goto("/")
      await chooseCourse(page, title)
      const input = await openConversation(page, "同名模型对话")
      await page.getByTestId("composer-sources-trigger").click()
      const picker = page.getByRole("region", { name: "课程资料与回答依据" })
      await picker.getByRole("radio", { name: "自由问答" }).click()
      await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
      const trigger = page.getByTestId("composer-model-trigger")
      const choose = async (name: string, target = page) => {
        const button = target.getByTestId("composer-model-trigger")
        await button.click()
        const platforms = target.getByRole("listbox", { name: "选择模型厂商" })
        const saved = target.waitForResponse(r => r.url().endsWith("/settings/learning") && r.request().method() === "PUT")
        await platforms.getByRole("option", { name: new RegExp(name) }).click()
        expect((await saved).ok()).toBeTruthy()
        await target.keyboard.press("Escape")
        await expect(button).toContainText(name)
      }
      await choose("跨窗口合成平台")
      const question = "同名模型的合成草稿"
      await input.fill(question)
      if (change === "另一窗口改选") {
        const other = await context.newPage()
        await other.goto("/")
        const otherInput = other.getByRole("textbox", { name: "输入课程问题" })
        await expect(otherInput).toHaveValue("")
        await otherInput.fill("另一窗口的独立草稿")
        await choose("第二合成平台", other)
        await other.reload()
        await expect(otherInput).toHaveValue("另一窗口的独立草稿")
        await expect(other.getByTestId("composer-model-trigger")).toContainText("第二合成平台")
      }
      if (change === "平台目录读取失败") {
        await page.route("**/api/v1/providers", route => route.fulfill({ status: 503, json: { detail: "合成暂时不可用" } }))
        await page.reload()
        await expect(input).toHaveValue(question)
        await expect(trigger).toContainText("读取失败")
        await input.press("Enter")
        await expect(page.getByText("模型平台列表读取失败，请刷新页面后重试。", { exact: true })).toBeVisible()
        await expect(input).toHaveValue(question)
        expect(upstream.requests).toHaveLength(0)
        expect(second.requests).toHaveLength(0)
        await page.unroute("**/api/v1/providers")
      }
      if (change !== "停用原平台") {
        await page.reload()
        await expect(input).toHaveValue(question)
        await expect.soft(trigger).toContainText("跨窗口合成平台", { timeout: 2500 })
        await input.press("Enter")
        await expect.poll(() => upstream.requests.length + second.requests.length).toBeGreaterThan(0)
        expect(second.requests).toHaveLength(0)
        expect(upstream.requests[0].body.model).toBe("mock-v4-chat")
        expect(JSON.stringify(upstream.requests[0].body.messages)).toContain(question)
        await expect(page.getByText("这是一条本地测试回复。", { exact: true })).toBeVisible()
      } else {
        const settings = await context.newPage()
        await settings.goto("/")
        await settings.getByRole("button", { name: "设置", exact: true }).click()
        await settings.getByRole("tab", { name: "模型与厂商" }).click()
        await settings.getByRole("button", { name: /跨窗口合成平台/ }).click()
        await settings.getByRole("switch", { name: /用该平台/ }).click()
        await expect(trigger).not.toContainText("跨窗口合成平台")
        await input.press("Enter")
        await expect.soft(trigger).toContainText("重新选择", { timeout: 2000 })
        await expect.soft(input).toHaveValue(question, { timeout: 1000 })
        expect(second.requests).toHaveLength(0)
        await choose("第二合成平台")
        await input.press("Enter")
        await expect(page.getByText("第二平台合成回复", { exact: true })).toBeVisible()
        expect(second.requests).toHaveLength(1)
        expect(upstream.requests).toHaveLength(0)
      }
    } finally {
      if (secondId) await request.delete(`/api/v1/providers/${secondId}`, { headers })
      await second.close()
      const restored = await request.put("/api/v1/settings/learning", { headers, data: originalDefaults })
      expect(restored.ok()).toBeTruthy()
    }
  })
}

const testWithPlanner = testWithMockChat("跨窗口合成平台", [JSON.stringify({
  title: "合成蓝图", items: [{ number: 1, knowledge_point: "双平台规划测试", question_type: "single_choice" }],
})])
for (const { kind, preview } of [
  { kind: "exam", preview: false }, { kind: "quiz", preview: false },
  { kind: "exam", preview: true }, { kind: "quiz", preview: true },
]) {
  testWithPlanner(`命题时停用已选${kind === "exam" ? "主模型" : "审题模型"}须重选才能提交 · ${preview ? "确认蓝图" : "直接生成"}`, async ({
    page, context, request, baseURL, upstream,
  }) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = "双厂商命题验收 " + kind + (preview ? "蓝图" : "直接")
    const secondId = await configureMockChat(request, headers, "第二合成平台", upstream.port)
    try {
      const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
      expect(created.status()).toBe(201)
      const { id } = await created.json()
      const jobs: Record<string, unknown>[] = []
      await page.route(`**/notebooks/${id}/forge/jobs`, route => {
        if (route.request().method() !== "POST") return route.continue()
        jobs.push(route.request().postDataJSON().payload)
        return route.fulfill({ status: 409, json: { detail: "合成测试只核对提交内容" } })
      })
      await page.goto("/")
      await chooseCourse(page, title)
      await page.locator(`[data-studio-item-id="${kind === "exam" ? "exam-paper" : "quiz"}"]`).click()
      const view = page.getByTestId(`forge-${kind}-view`)
      const trigger = view.getByTestId("forge-model-trigger")
      const chooseModel = async (name: string) => {
        await trigger.click()
        await view.getByTestId("forge-model-popover").getByRole("option", { name: new RegExp(name) }).click()
        await expect(trigger).toContainText(name)
      }
      await chooseModel(kind === "exam" ? "跨窗口合成平台" : "第二合成平台")
      await view.locator(".sn-custom-options > summary").click()
      await view.getByTestId(`${kind}-free-gen-toggle`).getByRole("checkbox").check()
      await view.getByTestId(`${kind}-quality-deep`).click()
      const critic = view.getByTestId(`${kind}-critic-model-select`)
      const primary = kind === "exam"
      const criticName = primary ? "第二合成平台" : "跨窗口合成平台"
      const chooseCritic = async (name: string) => {
        await critic.click()
        await page.getByRole("option",{name:new RegExp(name)}).last().click()
        await expect(critic).toContainText(name)
      }
      await chooseCritic(criticName)
      const submit = view.getByTestId(`${kind}-generate-btn`)
      await expect(submit).toBeEnabled()
      const confirm = view.getByTestId(`${kind}-confirm-blueprint-btn`)
      const topic = view.getByRole("textbox", { name: "第 1 题考点", exact: true })
      if (preview) {
        await view.getByTestId(`${kind}-blueprint-first-toggle`).getByRole("checkbox").check()
        await submit.click()
        await expect(topic).toHaveValue("双平台规划测试")
        const planRoute = "**/notebooks/" + id + "/forge/" + (primary ? "exams" : "quizzes") + "/blueprint"
        let release!: () => void
        const held = new Promise<void>(resolve => { release = resolve })
        await page.route(planRoute, async route => {
          await held
          await route.fulfill({ json: {
            title: "重新规划", items: [{ number: 1, knowledge_point: "迟到的考点", question_type: "single_choice" }],
          } })
        })
        const replan = view.getByRole("button", { name: "重新规划" })
        await Promise.all([page.waitForRequest(planRoute), replan.click()])
        await topic.fill("用户手动确认的考点")
        release()
        await expect(replan).toBeEnabled()
        await expect(topic).toHaveValue("用户手动确认的考点", { timeout: 1500 })
        await page.unroute(planRoute)
        await expect(confirm).toBeEnabled()
        expect(upstream.requests).toHaveLength(1)
      }
      const settings = await context.newPage()
      await settings.goto("/")
      await settings.getByRole("button", { name: "设置", exact: true }).click()
      await settings.getByRole("tab", { name: "模型与厂商" }).click()
      await settings.getByRole("button", { name: /跨窗口合成平台/ }).click()
      await settings.getByRole("switch", { name: /用该平台/ }).click()
      await expect(critic.locator("option").filter({ hasText: "跨窗口合成平台" })).toHaveCount(0)
      await expect.soft(primary ? trigger : critic).toContainText("重新选择", { timeout: 2000 })
      await expect(submit).toBeDisabled({ timeout: 2000 })
      if (preview) {
        await expect(confirm).toBeDisabled()
        await expect(view.getByRole("button", { name: "重新规划" })).toBeDisabled()
        await expect(topic).toHaveValue("用户手动确认的考点")
      }
      expect(jobs).toEqual([])
      expect(jobs).toHaveLength(0)
      if (primary) await chooseModel("第二合成平台")
      else await chooseCritic("第二合成平台")
      await expect(submit).toBeEnabled()
      await (preview ? confirm : submit).click()
      await expect.poll(() => jobs).toEqual([expect.objectContaining({
        provider_id: secondId, critic_provider_id: secondId, model: "mock-v4-chat", critic_model: "mock-v4-chat",
      })])
      if (preview) expect(jobs[0].blueprint).toMatchObject({ items: [{ knowledge_point: "用户手动确认的考点" }] })
      expect(upstream.requests).toHaveLength(preview ? 1 : 0)
    } finally {
      await request.delete(`/api/v1/providers/${secondId}`, { headers })
    }
  })
}

const sharedTurnAnswer = "甲窗口正常完成"
const rejectedDraft = "乙窗口同时发送的草稿"
const testWithSharedTurn = testWithMockChat("合成双窗口模型", [
  sharedTurnAnswer,
  ...Array.from({ length: 160 }, () => " "),
  "。",
])

testWithSharedTurn("两个窗口同时提交时只保存一轮，切课后不会带入旧课内容", async ({
  page,
  context,
  request,
  baseURL,
  upstream,
}) => {
  if (!baseURL) throw new Error("Playwright workspace server URL is required")
  const origin = new URL(baseURL).origin
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }

  async function createConversation(courseTitle: string, conversationTitle: string) {
    const course = await request.post("/api/v1/notebooks", { headers, data: { title: courseTitle } })
    expect(course.status()).toBe(201)
    const { id: notebookId } = await course.json()
    const conversationsPath = `/api/v1/notebooks/${notebookId}/conversations`
    const conversation = await request.post(conversationsPath, {
      headers,
      data: { title: conversationTitle },
    })
    expect(conversation.status()).toBe(201)
    const { id } = await conversation.json()
    return { courseTitle, conversationTitle, id, path: `${conversationsPath}/${id}` }
  }

  const initial = await createConversation("合成双窗口提交课", "双窗口同时提交")
  const other = await createConversation("合成切课对照", "切课后空会话")
  await context.route("**/*", (route) => new URL(route.request().url()).origin === origin
    ? route.continue()
    : route.abort())
  const second = await context.newPage()

  async function openInitial(target: Page) {
    await target.goto("/")
    await chooseCourse(target, initial.courseTitle)
    const input = await openConversation(target, initial.conversationTitle)
    const thread = target.locator(`[data-conversation-id="${initial.id}"]`)
    await expect(input).toBeVisible()
    await thread.getByTestId("composer-sources-trigger").click()
    const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "自由问答" }).click()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    return { input, thread }
  }

  const firstChat = await openInitial(page)
  const secondChat = await openInitial(second)
  await firstChat.input.fill("甲窗口先发送的问题")
  await secondChat.input.fill(rejectedDraft)
  await firstChat.thread.getByRole("button", { name: "发送", exact: true }).click()
  await expect.poll(() => upstream.requests.length).toBe(1)

  const secondRequest = second.waitForResponse((response) =>
    response.url().endsWith(`${initial.path}/turns`) && response.request().method() === "POST")
  await secondChat.thread.getByRole("button", { name: "发送", exact: true }).click()
  const refused = await secondRequest
  expect(refused.status()).toBe(409)
  expect(await refused.json()).toMatchObject({ detail: { code: "turn_busy" } })
  await expect(secondChat.input).toHaveValue(rejectedDraft)

  await chooseCourse(second, other.courseTitle)
  await openConversation(second, other.conversationTitle)
  const newThread = second.locator(`[data-conversation-id="${other.id}"]`)
  await expect(newThread).toBeVisible()
  await expect(firstChat.thread.locator('li[data-role="assistant"]')).toContainText(sharedTurnAnswer)
  await expect(newThread).not.toContainText(sharedTurnAnswer)
  await expect(newThread).not.toContainText(rejectedDraft)
  expect(upstream.requests).toHaveLength(1)

  const saved = await request.get(`${initial.path}/messages`)
  expect(saved.status()).toBe(200)
  expect(await saved.json()).toMatchObject([
    { role: "user", content_json: { text: "甲窗口先发送的问题" } },
    { role: "assistant", content_json: { raw_text: expect.stringContaining(sharedTurnAnswer) } },
  ])
  const unchanged = await request.get(`${other.path}/messages`)
  expect(unchanged.status()).toBe(200)
  expect(await unchanged.json()).toEqual([])
})

test("MinerU 解析页引用打开原件并显示摘录，不猜测原件页码", async ({ page, request, baseURL }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title: "解析引用复核" } })).json()
  const path = `/api/v1/notebooks/${course.id}`
  const source = await (await request.post(`${path}/sources`, {
    headers,
    multipart: { file: {
      name: "原件.pdf",
      mimeType: "application/pdf",
      buffer: readFileSync(new URL("../../docs/fixtures/phase1-reading-sample.pdf", import.meta.url)),
    } },
  })).json()
  const conversation = await (await request.post(`${path}/conversations`, {
    headers, data: { title: "解析引用" },
  })).json()
  await page.route(`**${path}/conversations/${conversation.id}/messages`, (route) => route.fulfill({
    json: [{
      id: "assistant-fixture",
      conversation_id: conversation.id,
      role: "assistant",
      position: 1,
      created_at: "2026-11-28T00:00:00Z",
      status: "complete",
      content_json: {
        schema_version: 3,
        provider: "hub",
        mode: "sources_only",
        blocks: [{ kind: "markdown", origin: "course", markdown: "解析结果。", citation_ids: ["S1"] }],
        citations: [{
          citation_id: "S1", source_id: source.id, source_version: source.version, index_version: 1,
          filename: source.filename, locator: { kind: "parsed", parser_id: "mineru", page: 4 },
          excerpt: "未映射的解析摘录样本",
        }],
      },
    }],
  }))
  await page.goto("/")
  await chooseCourse(page, course.title)
  await openConversation(page, conversation.title)
  await page.getByText(/引用来源 · 1 份资料/).click()
  await page.getByRole("button", { name: /原件\.pdf.*MinerU 解析第 4 页/ }).click()
  const reader = page.getByLabel("阅读：原件.pdf", { exact: true })
  await expect(reader.getByTestId("reader-citation-unavailable")).toContainText("未映射的解析摘录样本")
  await expect(reader.getByLabel("当前页码")).toHaveValue("1")
  await page.getByRole("button", { name: "返回对话" }).click()
  await expect(page.locator(`[data-conversation-id="${conversation.id}"]`)).toBeVisible()
})

const testCitationSubject = testWithMockChat("引用断句复核", [], () => ({
  chunks: ["负责人姓名：资料未记载。[S1] 中该记录只给出批次 [S1]。"],
}))

testCitationSubject("隐藏句内角标保留句子主语，显示角标与刷新不改原文", async ({
  page, request, baseURL, upstream,
}, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title: "引用断句课程" } })).json()
  const path = `/api/v1/notebooks/${course.id}`
  const source = await (await request.post(`${path}/sources`, {
    headers, multipart: { file: { name: "批次.md", mimeType: "text/markdown", buffer: Buffer.from("本次实验只记录批次。") } },
  })).json()
  await expect.poll(async () => (await (await request.get(`${path}/sources`)).json())
    .find((s: { id: string }) => s.id === source.id)?.index_status).toBe("ready")
  const conv = await (await request.post(`${path}/conversations`, { headers, data: { title: "断句验证" } })).json()
  await page.goto("/")
  await chooseCourse(page, course.title)
  const input = await openConversation(page, conv.title)
  await expect(page.getByTestId("composer-model-trigger")).toContainText("引用断句复核")
  await page.getByTestId("composer-sources-trigger").click()
  const picker = page.getByRole("region", { name: "课程资料与回答依据" })
  await picker.getByRole("radio", { name: "仅限资料" }).click()
  await picker.getByLabel(/批次\.md/).check()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
  await input.fill("资料里是否给出负责人姓名？")
  await input.press("Enter")
  const answer = page.locator('li[data-role="assistant"][data-message-id]')
  const sentence = "资料未记载。资料中该记录只给出批次。"
  await expect(answer).toContainText(sentence)
  await answer.locator("details > summary").first().click()
  await answer.getByRole("switch", { name: "显示句内角标" }).click()
  await expect(answer.locator(".sn-v4-citation-chip")).toHaveCount(2)
  await expect(answer).not.toContainText("资料中该记录")
  await page.reload()
  await expect(answer).toContainText(sentence)
  await page.screenshot({ path: info.outputPath("citation-subject.png") })
  const history = await (await request.get(`${path}/conversations/${conv.id}/messages`)).json()
  expect(history[1].content_json.raw_text).toContain("资料未记载。[S1] 中该记录")
  expect(upstream.requests).toHaveLength(1)
})

const testMathCitations = testWithMockChat("公式尾注复核", [], () => ({
  chunks: ["旧值 13.25 米 [S1]，新值 19.65 米 [S2]。\n\n$$19.65 - 13.25 = 6.40 \\text{ 米} [S1, S2]$$"],
}))

testMathCitations("公式尾部的引用遵循角标开关且保留历史原文", async ({
  page, request, baseURL, upstream,
}, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title: "公式尾注课程" } })).json()
  const path = "/api/v1/notebooks/" + course.id
  for (const [name, value] of [["旧卷.md", "旧值 13.25 米"], ["新卷.md", "新值 19.65 米"]]) {
    const r = await request.post(path + "/sources", {
      headers, multipart: { file: { name, mimeType: "text/markdown", buffer: Buffer.from(value) } },
    })
    expect(r.status()).toBe(201)
  }
  await expect.poll(async () => (await (await request.get(path + "/sources")).json())
    .filter((s: { index_status: string }) => s.index_status === "ready").length).toBe(2)
  const conv = await (await request.post(path + "/conversations", { headers, data: { title: "水位变化" } })).json()
  await page.goto("/")
  await chooseCourse(page, course.title)
  const input = await openConversation(page, conv.title)
  await expect(page.getByTestId("composer-model-trigger")).toContainText("公式尾注复核")
  await page.getByTestId("composer-sources-trigger").click()
  const picker = page.getByRole("region", { name: "课程资料与回答依据" })
  await picker.getByRole("radio", { name: "仅限资料" }).click()
  await picker.getByLabel(/旧卷\.md/).check()
  await picker.getByLabel(/新卷\.md/).check()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
  await input.fill("水位变化量是多少？")
  await input.press("Enter")
  const answer = page.locator('li[data-role="assistant"][data-message-id]')
  const equation = answer.locator('[data-math-rendered="katex"]')
  await expect(equation).toContainText("6.40")
  await expect(equation).not.toContainText("S1")
  await expect(answer.locator(".sn-v4-citation-chip")).toHaveCount(0)
  await page.screenshot({ path: info.outputPath("hidden.png") })
  await answer.locator("details > summary").first().click()
  await answer.getByRole("switch", { name: "显示句内角标" }).click()
  await expect(answer.locator(".sn-v4-citation-chip")).toHaveCount(4)
  await expect(equation).not.toContainText("S2")
  await page.screenshot({ path: info.outputPath("inline.png") })
  await page.reload()
  await expect(equation).toContainText("6.40")
  await expect(equation).not.toContainText("S1")
  const history = await (await request.get(path + "/conversations/" + conv.id + "/messages")).json()
  expect(history[1].content_json.raw_text).toContain("[S1, S2]$$")
  expect(upstream.requests).toHaveLength(1)
})

const testCompact = testWithMockChat("连续追问合成平台", [], attempt => ({
  chunks: [`合成解答第${attempt}轮，标记为橙色坐标。`],
}))

testCompact("连续追问传入前文，手动压缩重载后仍使用同范围摘要", async ({
  page, baseURL, request, upstream,
}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const course = await (await request.post("/api/v1/notebooks", {
    headers, data: { title: "上下文连续追问课程" },
  })).json()
  const path = `/api/v1/notebooks/${course.id}/conversations`
  const conversation = await (await request.post(path, { headers, data: { title: "手动压缩验证" } })).json()
  await page.goto("/")
  await chooseCourse(page, course.title)
  const input = await openConversation(page, conversation.title)
  await expect(page.getByTestId("composer-model-trigger")).toContainText("连续追问合成平台")
  await page.getByTestId("composer-sources-trigger").click()
  const picker = page.getByRole("region", { name: "课程资料与回答依据" })
  await picker.getByRole("radio", { name: "智能混合" }).click()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
  const ask = async (question: string, index: number) => {
    await input.fill(question)
    await expect(page.getByRole("button", { name: "发送", exact: true })).toBeEnabled()
    await input.press("Enter")
    await expect(page.locator('li[data-role="assistant"][data-schema-version="4"]')).toHaveCount(index)
    await expect(page.getByText(`合成解答第${index}轮`, { exact: false }).last()).toBeVisible()
    expect(upstream.requests).toHaveLength(index)
    return JSON.stringify(upstream.requests[index - 1].body)
  }
  await ask("把起点命名为蓝色风车", 1)
  const second = await ask("起点的名称是什么", 2)
  expect.soft(second).toContain("蓝色风车")
  expect.soft(second).toContain("合成解答第1轮")
  await input.fill("/compact 保留起点名称")
  await input.press("Enter")
  await expect(page.getByTestId("compaction-divider")).toContainText("以上 1 轮")
  expect(upstream.requests).toHaveLength(2)
  await page.reload()
  await expect(input).toBeVisible()
  await expect(page.getByTestId("compaction-divider")).toBeVisible()
  const third = await ask("从那里继续", 3)
  expect.soft(third).toContain("保留起点名称")
  expect.soft(third).toContain("蓝色风车")
  expect.soft(third).toContain("合成解答第2轮")
  await page.route("**/compact", route => route.fulfill({ status: 503, json: { detail: "合成压缩失败" } }))
  await input.fill("/compact 特别保留公式")
  await input.press("Enter")
  await expect(page.getByText(/合成压缩失败|压缩上下文失败|暂时无法/).first()).toBeVisible()
  await expect(input).toHaveValue("/compact 特别保留公式")
  await page.unroute("**/compact")
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  await page.route("**/compact", async route => {
    const response = await route.fetch()
    await held
    await route.fulfill({ response })
  })
  const started = page.waitForRequest(req => req.url().endsWith("/compact"))
  await input.press("Enter")
  await started
  try {
    await input.fill("等待压缩时写下的新问题")
  } finally {
    release()
  }
  await expect(page.getByTestId("compaction-divider")).toContainText("以上 2 轮")
  await expect(input).toHaveValue("等待压缩时写下的新问题")
  expect(upstream.requests).toHaveLength(3)
})

const followupText = "请举一个贴近考试的实例，并帮我梳理这一知识点的核心结论。"
const testWithFollowup = testWithMockChat("合成追问平台", [], attempt => ({
  chunks: attempt === 1
    ? ["需求量等于供给量时，市场达到均衡。\n\n", "[推荐追问] " + followupText]
    : ["当价格为十元时，供需量均为五十件。"],
}))

for (const mobile of [false, true]) {
  testWithFollowup(`建议追问与设置在${mobile ? "390×844" : "1440×900"}可操作`, async ({ browser, request, baseURL, upstream }, testInfo) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const course = await (await request.post("/api/v1/notebooks", {
      headers, data: { title: mobile ? "移动复核课" : "桌面复核课" },
    })).json()
    const path = `/api/v1/notebooks/${course.id}/conversations`
    const conversation = await (await request.post(path, { headers, data: { title: "建议追问复核" } })).json()
    const page = await browser.newPage({
      colorScheme: mobile ? "dark" : "light",
      viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 },
      hasTouch: mobile, isMobile: mobile,
    })
    try {
      // Check the low-CPU path with the same production build and local API.
      if (mobile) {
        const cdp = await page.context().newCDPSession(page)
        await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 })
      }
      await page.goto(baseURL!)
      await chooseCourse(page, course.title)
      if (mobile) {
        await page.getByRole("button", { name: "设置", exact: true }).click()
        await page.getByRole("tab", { name: "外观", exact: true }).click()
        await page.getByRole("button", { name: "深色", exact: true }).click()
        await page.getByRole("button", { name: "关闭设置" }).click()
      }
      const input = await openConversation(page, conversation.title)
      await expect(page.getByTestId("composer-model-trigger")).toContainText("合成追问平台")
      await page.getByTestId("composer-sources-trigger").click()
      const picker = page.getByRole("region", { name: "课程资料与回答依据" })
      await picker.getByRole("radio", { name: "智能混合" }).click()
      await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
      await input.fill("解释市场均衡")
      await input.press("Enter")
      const suggestion = page.getByRole("group", { name: "建议追问" })
      await expect(suggestion).toBeVisible()
      await page.screenshot({ path: testInfo.outputPath("chat.png") })
      if (!mobile) {
        const setSuggestion = async (value: "off" | "on") => {
          await page.getByRole("button", { name: "设置", exact: true }).click()
          await page.getByRole("tab", { name: "个性化" }).click()
          const saved = page.waitForResponse((response) =>
            response.url().endsWith("/api/v1/settings/learning") &&
            response.request().method() === "PUT" && response.ok())
          await page.getByTestId("followup-suggestion-select").selectOption(value)
          await saved
          await page.getByRole("button", { name: "关闭设置" }).click()
        }
        await setSuggestion("off")
        await expect(suggestion).toBeHidden()
        await setSuggestion("on")
        await expect(suggestion).toBeVisible()
      }
      await input.focus()
      await input.dispatchEvent("compositionstart")
      await expect(suggestion).toBeHidden()
      await input.dispatchEvent("keydown", { key: "Enter", isComposing: true })
      await input.dispatchEvent("keydown", { key: "Tab", isComposing: true })
      await input.dispatchEvent("compositionend")
      await expect(input).toHaveValue("")
      await expect(suggestion).toBeVisible()
      if (mobile) await suggestion.getByRole("button", { name: "补全建议追问" }).tap()
      else await input.press("Tab")
      await expect(input).toHaveValue(followupText)
      await expect(input).toBeFocused()
      await expect.poll(() => input.evaluate((el: HTMLTextAreaElement) => el.selectionStart)).toBe(followupText.length)
      expect(upstream.requests).toHaveLength(1)
      await expect(suggestion).toBeHidden()
      await input.press("Tab")
      await expect(input).not.toBeFocused()
      await input.fill("")
      await expect(suggestion).toBeVisible()
      await input.press("Escape")
      await expect(suggestion).toBeHidden()
      await input.press("Tab")
      await expect(input).not.toBeFocused()
      await input.fill(followupText)
      await input.press("Enter")
      await expect.poll(async () => {
        const messages = await (await request.get(`${path}/${conversation.id}/messages`)).json()
        return messages.length
      }).toBe(4)
      const history = await (await request.get(`${path}/${conversation.id}/messages`)).json()
      expect(history[2]).toMatchObject({ role: "user", content_json: { text: followupText } })
      expect(upstream.requests).toHaveLength(2)
      expect(JSON.stringify(upstream.requests[1].body.messages)).toContain(followupText)
      await expect(suggestion).toBeHidden()
      if (mobile) await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源" }).click()
      await page.getByRole("button", { name: "设置", exact: true }).click()
      await page.getByRole("tab", { name: "解析与检索" }).click()
      await expect(page.getByTestId("pdf-parser-select")).toBeVisible()
      await page.screenshot({ path: testInfo.outputPath("settings.png") })
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(mobile ? 390 : 1440)
    } finally {
      await page.close()
    }
  })
}

test("Hub 初始思考档位与实际发送一致，加载期间不误报未配置", async ({ page, request, baseURL }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const upstream = await startMockOpenAISseServer(["样本合格率为 73.82%。"])
  const initial = await (await request.get("/api/v1/settings/learning")).json()
  const model = "deepseek-flash"
  let providerId: string | undefined
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  try {
    const created = await request.post("/api/v1/providers", { headers, data: {
      preset_id: "deepseek", name: "合成闪电", base_url: `http://127.0.0.1:${upstream.port}/v1`,
      api_key: "synthetic-fixture", models: [{ id: model, display_name: "合成 Flash", supports_reasoning: true }],
    } })
    expect(created.status()).toBe(201)
    providerId = (await created.json()).id
    expect((await request.put("/api/v1/providers/slots", { headers, data: {
      slots: [{ slot: "chat", provider_id: providerId, model_id: model }],
    } })).ok()).toBeTruthy()
    const title = "推理档位回归"
    const nb = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
    const path = `/api/v1/notebooks/${nb.id}/conversations`
    expect((await request.post(path, { headers, data: { title: "思考档位提问" } })).status()).toBe(201)
    await page.route("**/api/v1/providers", async route => {
      await gate
      await route.continue()
    })
    await page.goto("/")
    await chooseCourse(page, title)
    const input = await openConversation(page, "思考档位提问")
    const trigger = page.getByTestId("composer-model-trigger")
    const send = page.getByRole("button", { name: "发送", exact: true })
    await expect(send).toBeDisabled()
    await expect.soft(trigger).toContainText("正在读取模型", { timeout: 1000 })
    release()
    await expect(trigger).toContainText("合成闪电")
    await trigger.click()
    const slider = page.getByTestId("hub-reasoning-effort-group")
    await expect(slider).toHaveAttribute("data-value", "auto")
    await expect.soft(trigger).toContainText("智能", { timeout: 1000 })
    await page.getByRole("button", { name: "关闭模型菜单" }).click()
    await page.getByTestId("composer-sources-trigger").click()
    const picker = page.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "自由问答" }).click()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    await input.fill("10000 个样本中 7382 个合格，合格率是多少？")
    await send.click()
    const responses = page.locator('li[data-role="assistant"][data-message-id]')
    await expect(responses).toHaveCount(1)
    await expect(responses.first()).toContainText("极速直答")
    expect(upstream.requests[0].body).toMatchObject({ model, thinking: { type: "disabled" } })
    await trigger.click()
    await slider.getByRole("button", { name: "深思" }).click()
    await expect(trigger).toContainText("开启思考")
    await page.getByRole("button", { name: "关闭模型菜单" }).click()
    await input.fill("再核对一次。")
    await send.click()
    await expect(responses).toHaveCount(2)
    expect(upstream.requests).toHaveLength(2)
    expect(upstream.requests[1].body).toMatchObject({ model, thinking: { type: "enabled" } })
    await page.reload()
    await expect(trigger).toContainText("开启思考")
  } finally {
    release()
    if (providerId) await request.delete(`/api/v1/providers/${providerId}`, { headers })
    await upstream.close()
    expect((await request.put("/api/v1/settings/learning", { headers, data: initial })).ok()).toBeTruthy()
  }
})

async function openCourseSharing(page: Page) {
  await page.getByRole("button", { name: "设置", exact: true }).click()
  await page.getByRole("tab", { name: "个性化", exact: true }).click()
  await page.getByRole("tab", { name: /当前课程微调/ }).click()
  return page.getByLabel("跨模型学习记忆", { exact: true })
}

test("跨模型学习记忆独立于课程微调，窄屏保存失败保持原值", async ({ page, request, baseURL }, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "记忆开关验收"
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
  await page.goto("/")
  await chooseCourse(page, title)
  const policy = await openCourseSharing(page)
  await expect(policy).toHaveValue("shared")
  await expect(page.getByTestId("course-sharing")).toContainText("备用平台")
  await page.screenshot({ path: info.outputPath("course-desktop.png") })
  await policy.selectOption("isolated")
  await expect(policy).toHaveValue("isolated")
  await expect(policy).toBeEnabled()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await openCourseSharing(page)
  await expect(policy).toHaveValue("isolated")
  await policy.scrollIntoViewIfNeeded()
  await page.screenshot({ path: info.outputPath("course-narrow.png") })
  const box = await policy.boundingBox()
  expect(box!.x).toBeGreaterThanOrEqual(0)
  expect(box!.x + box!.width).toBeLessThanOrEqual(390)
  await page.route("**/learning-settings/sharing", route => route.fulfill({ status: 503 }), { times: 1 })
  await policy.selectOption("shared")
  await expect(page.getByTestId("course-sharing").getByRole("alert")).toContainText("503")
  await expect(policy).toHaveValue("isolated")
  await policy.selectOption("shared")
  await expect(policy).toHaveValue("shared")
  const saved = await (await request.get(`/api/v1/notebooks/${course.id}/learning-settings`)).json()
  expect(saved.override.enabled).toBe(false)
  expect(saved.effective.share_across_providers).toBe(true)
})

const testCourseSharing = testWithMockChat("甲复习平台", ["甲回复：起点为蓝色风车，下一步核对坐标和方向。"])
testCourseSharing("跨模型学习记忆在换平台、压缩和刷新后按课程设置传递", async ({
  page, baseURL, request, upstream,
}) => {
  test.setTimeout(60000)
  page.setDefaultTimeout(9000)
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const prior = await (await request.get("/api/v1/settings/learning")).json()
  const second = await startMockOpenAISseServer(["乙回复：继续核对坐标，口令为滨海灯塔。"])
  let secondId: string | undefined
  try {
    secondId = await configureMockChat(request, headers, "乙复习平台", second.port)
    const title = "换平台继续本课"
    const course = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
    const path = `/api/v1/notebooks/${course.id}/conversations`
    const conv = await (await request.post(path, { headers, data: { title: "记忆继承验证" } })).json()
    await page.goto("/")
    await chooseCourse(page, title)
    const input = await openConversation(page, conv.title)
    await page.getByTestId("composer-sources-trigger").click()
    const picker = page.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "自由问答" }).click()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    const choose = async (name: string) => {
      const trigger = page.getByTestId("composer-model-trigger")
      await trigger.click()
      const platform = page.getByRole("listbox", { name: "选择模型厂商" })
      const save = page.waitForResponse(r => r.url().endsWith("/settings/learning") && r.request().method() === "PUT")
      await platform.getByRole("option", { name: new RegExp(name) }).click()
      expect((await save).ok()).toBeTruthy()
      await page.keyboard.press("Escape")
      await expect(trigger).toContainText(name)
    }
    const ask = async (question: string, count: number) => {
      await input.fill(question)
      await input.press("Enter")
      await expect.poll(async () => (await (await request.get(`${path}/${conv.id}/messages`)).json()).length)
        .toBe(count * 2)
      await expect(page.locator('li[data-role="assistant"][data-schema-version="4"]')).toHaveCount(count)
    }
    await choose("甲复习平台")
    await ask("把起点命名为蓝色风车", 1)
    await choose("乙复习平台")
    await ask("请继续核对", 2)
    expect(JSON.stringify(second.requests[0].body)).toContain("甲回复")
    await input.fill("/compact 保留起点名称")
    await input.press("Enter")
    await expect(page.getByTestId("compaction-divider")).toContainText("以上 1 轮")
    await page.reload()
    await expect(input).toBeVisible()
    await expect(page.getByTestId("compaction-divider")).toBeVisible()
    await choose("甲复习平台")
    await ask("从那里继续", 3)
    const shared = JSON.stringify(upstream.requests[1].body)
    expect(shared).toContain("蓝色风车")
    expect(shared).toContain("保留起点名称")
    expect(shared).toContain("滨海灯塔")
    const policy = await openCourseSharing(page)
    await policy.selectOption("isolated")
    await expect(policy).toHaveValue("isolated")
    await page.getByRole("button", { name: "关闭设置" }).click()
    await choose("乙复习平台")
    await ask("继续核对起点名称", 4)
    expect(JSON.stringify(second.requests[1].body)).not.toMatch(/蓝色风车|保留起点名称|甲回复/)
    expect(upstream.requests).toHaveLength(2)
    expect(second.requests).toHaveLength(2)
  } finally {
    await request.put("/api/v1/settings/learning", { headers, data: prior })
    if (secondId) await request.delete(`/api/v1/providers/${secondId}`, { headers })
    await second.close()
  }
})
