import { expect, test } from "@playwright/test"
import { startMockOpenAISseServer, testWithMockChat } from "./mock-openai-sse"

test.describe("V2-4 Task 6c: Live Answer v4 Streaming, ui_state_json Persistence & Clarify", () => {
  test("streams Answer v4 mixed Markdown + StepScaffold/BoundaryCard + Widget, persists ui_state_json across reload", async ({
    page,
    request,
    baseURL,
  }) => {
    const v4Reply = [
      "### 题目与作答转写\n> 原题金额 **$100**，待求 $\\lim_{x\\to 0}\\frac{e^x-1}{x}$。\n\n",
      "我们先对齐**第一处断点**：等价无穷小只在乘除因子中适用。\n\n",
      "```spec\n",
      '{"op":"add","path":"/root","value":"root-stack"}\n',
      '{"op":"add","path":"/state","value":{"scaffold_diag":1}}\n',
      '{"op":"add","path":"/elements","value":{"root-stack":{"type":"Stack","props":{"gap":"md"},"children":["scaf","bnd"]},"scaf":{"type":"StepScaffold","props":{"title":"诊断分步引导","statePath":"/scaffold_diag","steps":[{"title":"第 1 步：核对适用前提","hint":"确认因子形态","content":"$\\frac{e^x-1}{x}$ 属于 $0/0$ 型。"},{"title":"第 2 步：完成计算","content":"直接极限结果为 $1$。"}]}},"bnd":{"type":"BoundaryCard","props":{"title":"等价无穷小边界","premises":["整体作为乘除因子出现"],"failureBoundaries":["加减项直接替换可能消去主部"]}}}}\n',
      "```\n\n",
      "```widget\n",
      '<!-- meta {"title":"本地沙箱演示","height":160,"libs":["katex"]} -->\n',
      "<div id='box'>Offline Sandbox Ready</div>\n",
      "<script>document.getElementById('box').setAttribute('data-loaded', String(Boolean(window.katex)));</script>\n",
      "```\n",
      "[推荐追问] 再来一道加减消去高阶项的例题？",
    ]

    const mockUpstream = await startMockOpenAISseServer(v4Reply)
    const headers = {
      Origin: baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }

    let createdProvId: string | null = null
    try {
      const provRes = await request.post("/api/v1/providers", {
        headers,
        data: {
          preset_id: "vllm",
          name: "E2E Mock V4",
          protocol: "openai_compat",
          base_url: `http://127.0.0.1:${mockUpstream.port}/v1`,
          api_key: "sk-e2e-mock",
          enabled: true,
          models: [{ id: "mock-v4-chat", display_name: "Mock V4 Chat" }],
        },
      })
      expect(provRes.status()).toBe(201)
      createdProvId = ((await provRes.json()) as { id: string }).id

      const slotRes = await request.put("/api/v1/providers/slots", {
        headers,
        data: {
          slots: [
            {
              slot: "chat",
              provider_id: createdProvId,
              model_id: "mock-v4-chat",
            },
          ],
        },
      })
      expect(slotRes.status()).toBe(200)

      const nb = await (
        await request.post("/api/v1/notebooks", {
          headers,
          data: { title: "微积分 V4 实时流验收课" },
        })
      ).json()
      const conv = await (
        await request.post(`/api/v1/notebooks/${nb.id}/conversations`, {
          headers,
          data: { title: "实机流式对话" },
        })
      ).json()

      const pageErrors: string[] = []
      page.on("pageerror", (err) => pageErrors.push(err.message))

      await page.setViewportSize({ width: 1280, height: 860 })
      await page.goto("/", { waitUntil: "domcontentloaded" })
      await page.getByRole("button", { name: "切换课程" }).click()
      await page.getByRole("button", { name: /微积分 V4 实时流验收课/ }).click()

      const convDrawerTab = page.getByRole("tab", { name: /^对话/ })
      await convDrawerTab.click()
      await page.locator(`[data-conversation-row-id="${conv.id}"]`).click()

      const activeThread = page.locator(`[data-conversation-id="${conv.id}"]`)
      await expect(activeThread).toBeVisible()

      // Switch per-turn intent in Tools toolbox & switch to free mode in Sources popover (Option A)
      await activeThread.getByTestId("composer-tools-trigger").click()
      await page.getByRole("radio", { name: /帮我查错/ }).click()
      await page.keyboard.press("Escape")

      await activeThread.getByTestId("composer-sources-trigger").click()
      await activeThread.getByRole("radio", { name: "自由问答" }).click()
      await page.keyboard.press("Escape")

      // Track outgoing /turns payload + PATCH ui-state request
      let outgoingTurnPayload: Record<string, unknown> | null = null
      page.on("request", (req) => {
        if (req.method() === "POST" && req.url().endsWith("/turns")) {
          try {
            outgoingTurnPayload = req.postDataJSON() as Record<string, unknown>
          } catch {
            // ignore
          }
        }
      })

      await activeThread.getByLabel("输入课程问题").fill("我这步 $e^x-1 \\sim x$ 算错了吗？")
      const turnResPromise = page.waitForResponse(
        (res) => res.request().method() === "POST" && res.url().endsWith("/turns"),
      )
      await activeThread.getByRole("button", { name: "发送", exact: true }).click()
      const turnRes = await turnResPromise
      expect(turnRes.status()).toBe(200)

      const v4Msg = activeThread.locator('li[data-role="assistant"][data-schema-version="4"]')
      const alertBox = activeThread.locator('[role="alert"]')
      await Promise.race([
        v4Msg.waitFor({ state: "visible", timeout: 15_000 }),
        alertBox.waitFor({ state: "visible", timeout: 15_000 }).then(async () => {
          const msg = await alertBox.textContent()
          const hist = await (
            await request.get(`/api/v1/notebooks/${nb.id}/conversations/${conv.id}/messages`)
          ).json()
          throw new Error(
            `Turn alerted: ${msg} | outgoing=${JSON.stringify(outgoingTurnPayload)} | mockReqs=${JSON.stringify(mockUpstream.requests)} | hist=${JSON.stringify(hist)}`,
          )
        }),
      ])
      await expect(v4Msg).toBeVisible({ timeout: 5_000 })

      expect(outgoingTurnPayload).toBeTruthy()
      expect(outgoingTurnPayload?.response_format).toBe("v4")
      expect(outgoingTurnPayload?.turn_intent).toBe("diagnose")

      // Upstream never forced response_format json_schema
      expect(mockUpstream.requests.length).toBe(1)
      expect(mockUpstream.requests[0].body.response_format).toBeUndefined()

      // Money $100 renders cleanly as plain text, not broken math
      await expect(v4Msg).toContainText("$100")
      await expect(v4Msg.locator('[data-v4-component="StepScaffold"]')).toBeVisible()
      await expect(v4Msg.locator('[data-v4-component="BoundaryCard"]')).toBeVisible()

      // Sandbox iframe renders cleanly without allow-same-origin
      const iframe = v4Msg.locator("iframe")
      await expect(iframe).toBeVisible()
      const sandboxAttr = await iframe.getAttribute("sandbox")
      expect(sandboxAttr).toBe("allow-scripts")

      // Click StepScaffold to advance step & verify debounced PATCH .../ui-state persists across reload
      const patchDone = page.waitForResponse(
        (res) => res.request().method() === "PATCH" && res.url().includes("/ui-state") && res.ok(),
      )
      await v4Msg.locator('[data-v4-component="StepScaffold"]').getByRole("button", { name: "全部展开" }).click()
      await patchDone

      // Reload whole page and confirm persisted StepScaffold state & schema_version=4 render cleanly
      await page.reload({ waitUntil: "domcontentloaded" })
      await page.getByRole("button", { name: "切换课程" }).click()
      await page.getByRole("button", { name: /微积分 V4 实时流验收课/ }).click()
      await page.getByRole("tab", { name: /^对话/ }).click()
      await page.locator(`[data-conversation-row-id="${conv.id}"]`).click()

      const reloadedMsg = page
        .locator(`[data-conversation-id="${conv.id}"]`)
        .locator('li[data-role="assistant"][data-schema-version="4"]')
      await expect(reloadedMsg).toBeVisible({ timeout: 15_000 })
      await expect(reloadedMsg.locator('[data-v4-component="StepScaffold"]')).toContainText("直接极限结果为")
      expect(pageErrors).toEqual([])
    } finally {
      if (createdProvId) {
        await request.delete(`/api/v1/providers/${createdProvId}`, { headers }).catch(() => {})
      }
      await mockUpstream.close()
    }
  })
})

const testBranch = testWithMockChat("分支上下文平台", [], attempt => ({
  chunks: [`分支样本第${attempt}轮回答。`],
}))

testBranch("从较早回答创建分支，仅延续分叉点以前的已完成对话", async ({ page, request, baseURL, upstream }) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const course = await (await request.post("/api/v1/notebooks", {
    headers, data: { title: "分叉点实验课" },
  })).json()
  const path = `/api/v1/notebooks/${course.id}/conversations`
  const original = await (await request.post(path, { headers, data: { title: "原对话样本" } })).json()
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name: course.title, exact: true }).click()
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.getByTestId("left-conversations-drawer").getByRole("button", { name: /原对话样本/ }).click()

  const send = async (question: string, turn: number) => {
    const input = page.getByRole("textbox", { name: "输入课程问题" })
    const active = page.getByRole("region", { name: /^会话：/ })
    await expect(active.getByTestId("composer-model-trigger")).toContainText("分支上下文平台")
    await active.getByTestId("composer-sources-trigger").click()
    const picker = page.getByRole("region", { name: "课程资料与回答依据" })
    await picker.getByRole("radio", { name: "智能混合" }).click()
    await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
    await input.fill(question)
    await page.getByRole("button", { name: "发送", exact: true }).click()
    await expect(active.getByText(`分支样本第${turn}轮回答。`, { exact: true })).toBeVisible()
    expect(upstream.requests).toHaveLength(turn)
  }
  await send("定义第一种颜色为湖蓝", 1)
  await send("后来改成了葡萄紫", 2)
  const first = page.locator('li[data-role="assistant"][data-message-id]').first()
  const fork = page.waitForResponse(r => r.url().endsWith(`/${original.id}/branch`))
  await first.hover()
  await first.getByRole("button", { name: "创建分支" }).click()
  const result = await fork
  expect(result.status()).toBe(201)
  const branch = await result.json()
  expect(branch.message_count).toBe(2)
  await expect(page.getByRole("tab", { name: branch.title, exact: true })).toHaveAttribute("aria-selected", "true")
  await expect(page.getByRole("tabpanel", { name: branch.title }).getByText("定义第一种颜色为湖蓝", { exact: true })).toBeVisible()
  const removed = await request.delete(`${path}/${original.id}`, { headers })
  expect(removed.ok()).toBeTruthy()
  await send("第一种颜色是什么", 3)
  const prompt = JSON.stringify(upstream.requests[2].body)
  expect(prompt).toContain("湖蓝")
  expect(prompt).toContain("分支样本第1轮回答")
  expect(prompt).not.toContain("葡萄紫")
  expect(prompt).not.toContain("分支样本第2轮回答")
})

for (const scenario of ["disconnect", "length"] as const) {
  test("recovers a " + scenario + " response without misrepresenting the saved history", async ({
    page, request, baseURL,
  }, testInfo) => {
    const firstReply = "首轮未完成的合成回答"
    const secondReply = "再次请求得到的完整合成回答"
    const upstream = await startMockOpenAISseServer([firstReply], (attempt) =>
      attempt > 1 ? { chunks: [secondReply] } : {
        chunks: [firstReply],
        finishReason: scenario === "length" ? "length" : undefined,
        sendDone: scenario === "length",
      },
    )
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    let providerId: string | undefined
    try {
      await page.context().route("**/*", (route) =>
        new URL(route.request().url()).origin === baseURL ? route.continue() : route.abort(),
      )
      const providerResult = await request.post("/api/v1/providers", {
        headers,
        data: {
          preset_id: "vllm",
          name: "本机恢复测试模型",
          protocol: "openai_compat",
          base_url: "http://127.0.0.1:" + upstream.port + "/v1",
          api_key: "synthetic-only",
          enabled: true,
          models: [{ id: "mock-v4-chat", display_name: "恢复测试模型" }],
        },
      })
      expect(providerResult.status()).toBe(201)
      const created = await providerResult.json()
      providerId = created.id
      const slot = await request.put("/api/v1/providers/slots", {
        headers, data: { slots: [{ slot: "chat", provider_id: providerId, model_id: "mock-v4-chat" }] },
      })
      expect(slot.status()).toBe(200)
      const notebookResult = await request.post("/api/v1/notebooks", {
        headers, data: { title: "断流回归 " + scenario },
      })
      expect(notebookResult.status()).toBe(201)
      const notebook = await notebookResult.json()
      const conversationResult = await request.post("/api/v1/notebooks/" + notebook.id + "/conversations", {
        headers, data: { title: "合成对话 " + scenario },
      })
      expect(conversationResult.status()).toBe(201)
      const conversation = await conversationResult.json()
      const thread = page.locator('[data-conversation-id="' + conversation.id + '"]')
      const composer = thread.getByLabel("输入课程问题")
      const send = thread.getByRole("button", { name: "发送", exact: true })
      const assistant = thread.locator('li[data-role="assistant"][data-message-id]')
      const question = "请只解释这条合成课程问题。"

      async function openConversation() {
        await page.getByRole("button", { name: "切换课程" }).click()
        await page.getByRole("button", { name: "断流回归 " + scenario, exact: true }).click()
        const row = page.locator('[data-conversation-row-id="' + conversation.id + '"]')
        if (!(await row.isVisible())) await page.getByRole("tab", { name: /^对话/ }).click()
        await row.click()
      }

      async function history() {
        const result = await request.get("/api/v1/notebooks/" + notebook.id + "/conversations/" + conversation.id + "/messages")
        expect(result.status()).toBe(200)
        return result.json()
      }

      let resume!: () => void
      const ready = new Promise<void>(resolve => { resume = resolve })
      if (scenario === "disconnect") {
        await page.route("**/api/v1/knowledge/provider", async route => {
          await ready
          await route.fallback()
        })
      }
      await page.emulateMedia({ reducedMotion: "reduce" })
      await page.goto("/")
      await openConversation()
      await thread.getByTestId("composer-sources-trigger").click()
      await thread.getByRole("radio", { name: "自由问答" }).click()
      await thread.getByRole("button", { name: "关闭资料选择菜单" }).click()
      await composer.fill(question)
      if (scenario === "disconnect") {
        try {
          await expect(send).toBeDisabled({ timeout: 1500 })
          await composer.press("Enter")
          await expect(thread).toContainText("正在读取可用模型配置")
          await expect(composer).toHaveValue(question)
          expect(upstream.requests).toHaveLength(0)
        } finally {
          resume()
        }
        await expect(send).toBeEnabled()
        await expect(thread).not.toContainText("正在读取可用模型配置")
        await expect(composer).toHaveValue(question)
      }
      await send.click()

      if (scenario === "disconnect") {
        const status = thread.getByTestId("turn-live-status")
        await expect(status).toHaveAttribute("role", "alert")
        await expect(status).toContainText("本次回答未保存")
        expect(await history()).toHaveLength(0)
        await expect(assistant).toHaveCount(0)
        await status.scrollIntoViewIfNeeded()
        await page.screenshot({ path: testInfo.outputPath("interrupted-before-retry.png") })
        await status.getByRole("button", { name: "重试", exact: true }).click()
      } else {
        await expect(assistant).toContainText(firstReply)
        expect(await history()).toHaveLength(2)
        await page.reload()
        await openConversation()
        const truncated = thread.getByTestId("turn-truncated-notice")
        await expect(truncated).toContainText("输出长度上限")
        const retry = truncated.getByRole("button", { name: "重试", exact: true })
        await expect(retry).toBeVisible()
        await truncated.scrollIntoViewIfNeeded()
        await page.screenshot({ path: testInfo.outputPath("truncated-retry.png") })
        const viewport = page.viewportSize()!
        await page.setViewportSize({ width: 390, height: 844 })
        await truncated.scrollIntoViewIfNeeded()
        await expect(retry).toBeInViewport()
        await page.screenshot({ path: testInfo.outputPath("truncated-retry-narrow.png"), animations: "disabled" })
        await composer.fill("应保留的另一条草稿")
        await retry.click()
        await expect(composer).toHaveValue("应保留的另一条草稿")
        await composer.fill("")
        await retry.click()
        await expect(composer).toHaveValue(question)
        await expect(composer).toBeFocused()
        await page.setViewportSize(viewport)
        expect(upstream.requests).toHaveLength(1)
        await send.click()
      }

      await expect(assistant.last()).toContainText(secondReply)
      expect(await history()).toHaveLength(scenario === "disconnect" ? 2 : 4)
      expect(upstream.requests).toHaveLength(2)
      await page.reload()
      await openConversation()
      await expect(assistant.last()).toContainText(secondReply)
      if (scenario === "disconnect") {
        await expect(assistant).toHaveCount(1)
        await expect(assistant.last()).not.toContainText(firstReply)
      } else {
        await expect(assistant.first()).toContainText(firstReply)
        await expect(assistant.first()).not.toContainText("点击下方「重试」")
      }
    } finally {
      if (providerId) {
        await request.delete("/api/v1/providers/" + providerId, { headers }).catch(() => {})
      }
      await upstream.close()
    }
  })
}
