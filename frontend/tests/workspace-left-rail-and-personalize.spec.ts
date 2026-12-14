import { expect, test } from "@playwright/test"

test.describe("V2-4 Task 4: Left Rail Segmented Drawer, Anti-Tab-Explosion, Intent Switch & 4-Section Personalization", () => {
  test("verifies 来源|对话 switch & state preservation, ephemeral slot reuse, menu actions, intent switch, 4-section personalize UI, and 390px mobile", async ({
    page,
    request,
    baseURL,
  }) => {
    const headers = {
      Origin: baseURL!,
      "X-ExamNotebook-Action": "workspace",
    }

    const nbRes = await request.post("/api/v1/notebooks", {
      headers,
      data: { title: "高数左侧抽屉与个性化测试课", description: "Task 4 verification" },
    })
    expect(nbRes.status()).toBe(201)
    const nb = await nbRes.json()

    // Upload 1 note/source so Sources count > 0
    const srcUp = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers,
      multipart: {
        file: {
          name: "极限知识点.md",
          mimeType: "text/markdown",
          buffer: Buffer.from("# 洛必达法则\n\n注意使用前提。\n"),
        },
      },
    })
    expect(srcUp.status()).toBe(201)

    const convA = await (
      await request.post(`/api/v1/notebooks/${nb.id}/conversations`, {
        headers,
        data: { title: "第一场微积分答疑" },
      })
    ).json()
    const convB = await (
      await request.post(`/api/v1/notebooks/${nb.id}/conversations`, {
        headers,
        data: { title: "第二场泰勒公式梳理" },
      })
    ).json()

    const pageErrors: string[] = []
    page.on("pageerror", (err) => pageErrors.push(err.message))

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto("/", { waitUntil: "domcontentloaded" })

    await page.getByRole("button", { name: "切换课程" }).click()
    await page.getByRole("button", { name: /高数左侧抽屉与个性化测试课/ }).click()

    // 1. Left Rail segmented switcher shows live counts & Alt+1 / Alt+2 works with state preservation
    const sourcesTabBtn = page.getByRole("tab", { name: /^来源/ })
    const convsTabBtn = page.getByRole("tab", { name: /^对话/ })
    await expect(sourcesTabBtn).toHaveAttribute("aria-selected", "true")
    await expect(sourcesTabBtn).toContainText("1")
    await expect(convsTabBtn).toContainText("2")

    // Switch via Alt+2 to 对话, type search filter, switch via Alt+1 back to 来源, then Alt+2 back -> search preserved!
    await page.keyboard.press("Alt+2")
    await expect(convsTabBtn).toHaveAttribute("aria-selected", "true")
    const drawer = page.getByTestId("left-conversations-drawer")
    const searchInput = drawer.getByLabel("搜索课程对话")
    await searchInput.fill("泰勒")
    await expect(drawer.getByRole("button", { name: /第二场泰勒公式梳理/ })).toBeVisible()
    await expect(drawer.getByRole("button", { name: /第一场微积分答疑/ })).toHaveCount(0)

    await page.keyboard.press("Alt+1")
    await expect(sourcesTabBtn).toHaveAttribute("aria-selected", "true")
    await page.keyboard.press("Alt+2")
    await expect(searchInput).toHaveValue("泰勒")
    await searchInput.fill("")

    // 2. Topbar 「会话」 goes directly to a conversation instead of legacy standalone hub tab
    await page.getByRole("button", { name: "会话", exact: true }).click()
    await expect(page.locator('[data-tab-kind="conversations"]')).toHaveCount(0)
    await expect(page.locator('[data-tab-kind="conversation"]')).toHaveCount(1)

    // Open a source & notes ephemeral tab too, verify single-click conversation reuses ONLY conversation preview slot
    await page.getByRole("button", { name: "笔记", exact: true }).click()
    await expect(page.locator('[data-tab-kind="notes"]')).toHaveCount(1)

    await page.keyboard.press("Alt+1")
    await page.getByRole("list", { name: "来源文件列表" }).getByRole("button", { name: /极限知识点\.md/ }).click()
    await expect(page.locator('[data-tab-kind="source"]')).toHaveCount(1)

    await page.keyboard.press("Alt+2")
    await drawer.getByRole("button", { name: /第一场微积分答疑/ }).click()
    await expect(page.locator(`[data-conversation-id="${convA.id}"]`)).toBeVisible()
    await drawer.getByRole("button", { name: /第二场泰勒公式梳理/ }).click()
    await expect(page.locator(`[data-conversation-id="${convB.id}"]`)).toBeVisible()
    await expect(page.locator('[data-tab-kind="conversation"]')).toHaveCount(1)
    await expect(page.locator('[data-tab-kind="notes"]')).toHaveCount(1)
    await expect(page.locator('[data-tab-kind="source"]')).toHaveCount(1)

    // 3. Open Conv B regular via context menu, then click Conv A -> both coexist cleanly
    await drawer.locator(`[data-conversation-row-id="${convB.id}"]`).getByRole("button", { name: "更多会话操作" }).click()
    await page.getByRole("menuitem", { name: "在新标签打开" }).click()
    await drawer.getByRole("button", { name: /第一场微积分答疑/ }).click()
    await expect(page.locator('[data-tab-kind="conversation"]')).toHaveCount(2)

    // 4. Primary badge & inline rename & Markdown export & Split open
    await drawer.locator(`[data-conversation-row-id="${convA.id}"]`).getByRole("button", { name: "更多会话操作" }).click()
    await page.getByRole("menuitem", { name: "设为课程主对话" }).click()
    await expect(
      drawer.locator(`[data-conversation-row-id="${convA.id}"]`),
    ).toHaveAttribute("data-primary", "true")

    await drawer.locator(`[data-conversation-row-id="${convB.id}"]`).getByRole("button", { name: "更多会话操作" }).click()
    const downloadPromise = page.waitForEvent("download")
    await page.getByRole("menuitem", { name: "导出 Markdown" }).click()
    const download = await downloadPromise
    expect(download.suggestedFilename()).toContain(".md")

    await drawer.locator(`[data-conversation-row-id="${convB.id}"]`).getByRole("button", { name: "更多会话操作" }).click()
    await page.getByRole("menuitem", { name: "分屏打开" }).click()
    await expect(page.locator(".sn-split-host")).toHaveAttribute("data-split-mode", "horizontal")
    await page.getByRole("button", { name: "退出分屏", exact: true }).click()

    // Focus convA tab explicitly, collapse left rail, verify thread header 「会话列表」 expands & focuses left 对话 tab
    await page.getByRole("tab", { name: convA.title, exact: true }).click()
    await page.getByRole("button", { name: "折叠来源栏" }).click()
    await expect(page.getByRole("button", { name: "展开来源栏" })).toBeVisible()
    const activeThread = page.locator(`[data-conversation-id="${convA.id}"]`)
    await activeThread.getByRole("button", { name: "会话列表" }).click()
    await expect(convsTabBtn).toHaveAttribute("aria-selected", "true")

    // 6. Composer single-turn intent selector + header verification + Per-AI-reply 「创建分支」 button
    const mockMsgId = "00000000-0000-4000-8000-0000000000a1"
    await page.route(`**/api/v1/notebooks/${nb.id}/conversations/${convA.id}/messages`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([
          {
            id: "00000000-0000-4000-8000-0000000000a0",
            conversation_id: convA.id,
            position: 0,
            role: "user",
            content_json: { text: "测试提问" },
            created_at: "2026-12-06T01:00:00Z",
            status: "complete",
          },
          {
            id: mockMsgId,
            conversation_id: convA.id,
            position: 1,
            role: "assistant",
            content_json: { text: "测试回答内容" },
            created_at: "2026-12-06T01:00:05Z",
            status: "complete",
          },
        ]),
      })
    })
    await activeThread.getByRole("button", { name: "更多对话操作" }).click()
    await activeThread.getByRole("button", { name: "刷新" }).click()
    await expect(activeThread.getByTestId(`branch-msg-${mockMsgId}`)).toBeVisible()

    // Visual toolbox + teaching intent selector (Option A unified under Tools)
    const toolsBtn = activeThread.getByTestId("composer-tools-trigger")
    await toolsBtn.click()
    await page.getByRole("radio", { name: /帮我查错/ }).click()
    await expect(toolsBtn).toContainText("帮我查错")
    await page.getByRole("button", { name: "关闭工具箱" }).click()

    // Test branch click handles graceful pre-Task5 or real branch response cleanly
    const branchConv = {
      id: "00000000-0000-4000-8000-0000000000b1",
      notebook_id: nb.id,
      title: "分支 · 测试对话",
      created_at: "2026-12-06T01:05:00Z",
      updated_at: "2026-12-06T01:05:00Z",
      parent_conversation_id: convA.id,
      branched_from_message_id: mockMsgId,
    }
    await page.route(`**/api/v1/notebooks/${nb.id}/conversations/${convA.id}/branch`, async (route) => {
      await route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify(branchConv),
      })
    })
    await page.route(`**/api/v1/notebooks/${nb.id}/conversations`, async (route) => {
      if (route.request().method() === "GET") {
        const res = await route.fetch()
        const list = (await res.json()) as Array<Record<string, unknown>>
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([branchConv, ...list]),
        })
        return
      }
      await route.continue()
    })
    await activeThread.getByTestId(`branch-msg-${mockMsgId}`).click()
    await expect(page.getByRole("tab", { name: "分支 · 测试对话", exact: true })).toBeVisible()

    // 7. Personalization 4-section UI refactor
    await page.getByRole("button", { name: "设置", exact: true }).click()
    await page.getByRole("tab", { name: /个性化/ }).click()
    const personalize = page.getByTestId("learning-personalization-panel")
    await expect(personalize.locator('[data-personalize-section="guidance"]')).toBeVisible()
    await expect(personalize.locator('[data-personalize-section="presentation"]')).toBeVisible()
    await expect(personalize.locator('[data-personalize-section="memory"]')).toBeVisible()
    await expect(personalize.locator('[data-personalize-section="workbench"]')).toBeVisible()

    const uiRichness = personalize.getByTestId("ui-preference-select")
    await uiRichness.selectOption("proactive")
    await expect(personalize.getByRole("status")).toContainText("已保存全局设置")

    // Expand course memory entry manager right inside section 3
    await personalize.getByRole("button", { name: /查看 \/ 管理.*记忆/ }).click()
    await expect(personalize.getByTestId("personalize-memory-drawer")).toBeVisible()
    await page.getByRole("button", { name: "关闭设置" }).click()

    // 8. Dark mode & 390px narrow mobile nav shows 来源 / 对话 without horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.getByRole("button", { name: "来源 / 对话" })).toBeVisible()
    await page.getByRole("button", { name: "来源 / 对话" }).click()
    await expect(page.getByTestId("left-conversations-drawer")).toBeVisible()
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
    )
    expect(hasOverflow).toBe(false)
    expect(pageErrors).toEqual([])
  })
})
