import { expect } from "@playwright/test"
import { citationButton, citationForEvidence } from "./citation-test-utils"
import { testWithMockChat } from "./mock-openai-sse"

const test = testWithMockChat("合成笔记问答模型", [], (_attempt, body) => {
  const citation = citationForEvidence(body, "系统合外力为零")
  return { chunks: [citation ? `系统所受合外力必须为零。[${citation}]` : "未找到笔记中的证据。"] }
})

const WRITE_HEADERS = { "X-ExamNotebook-Action": "workspace" }

test("composer focus, start tab, conversation rename, source folders & notes sync", async ({
  page,
  request,
  upstream,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const WRITE_HEADERS_WITH_ORIGIN = {
    ...WRITE_HEADERS,
    Origin: testInfo.project.use.baseURL!,
  }

  // Create isolated course via API
  const createNbRes = await request.post("/api/v1/notebooks", {
    headers: WRITE_HEADERS_WITH_ORIGIN,
    data: { title: "大学物理工作台回归", description: "验证文件夹、笔记合并与交互优化" },
  })
  expect(createNbRes.status()).toBe(201)
  const nb = (await createNbRes.json()) as { id: string; title: string }

  // Upload 3 sources via API
  const uploadText = async (name: string, content: string) => {
    const res = await request.post(`/api/v1/notebooks/${nb.id}/sources`, {
      headers: WRITE_HEADERS_WITH_ORIGIN,
      multipart: {
        file: {
          name,
          mimeType: "text/markdown",
          buffer: Buffer.from(content, "utf-8"),
        },
      },
    })
    expect(res.status()).toBe(201)
    return (await res.json()) as { id: string; filename: string }
  }

  const src1 = await uploadText(
    "lecture1.md",
    "# 牛顿第二定律\n\n物体的加速度与合外力成正比，与质量成反比：F = ma。\n",
  )
  const src2 = await uploadText(
    "lecture2.md",
    "# 动能定理\n\n合外力对物体所做的功等于物体动能的变化量。\n",
  )
  const src3 = await uploadText(
    "extra.md",
    "# 补充习题\n\n斜面滑块受力分析与摩擦力计算。\n",
  )

  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: new RegExp(nb.title) }).click()

  const sourcesPanel = page.getByRole("region", { name: "课程来源库" })
  const sourceList = sourcesPanel.getByRole("list", { name: "来源文件列表" })
  await expect(sourceList.getByRole("button", { name: /lecture1\.md/ })).toBeVisible()

  // 1. Sources folders CRUD, multi-select batch move, drag-and-drop, safe delete
  await sourcesPanel.getByRole("button", { name: "新建文件夹", exact: true }).click()
  await sourcesPanel.getByLabel("新建文件夹名称").fill("第一周讲义")
  await sourcesPanel.getByRole("button", { name: "创建", exact: true }).click()
  const folderBtn = sourceList.getByRole("button", { name: /第一周讲义/ })
  await expect(folderBtn).toBeVisible()

  // Drag extra.md into 第一周讲义
  await sourceList.getByRole("button", { name: /extra\.md/ }).dragTo(folderBtn)
  await expect(
    sourceList.locator(`[data-source-id="${src3.id}"]`),
  ).toHaveAttribute("data-folder-member", /.+/)

  // Ctrl+Click multi-select lecture1.md and lecture2.md -> batch move into 第一周讲义
  await sourceList
    .getByRole("button", { name: /lecture1\.md/ })
    .click({ modifiers: ["Control"] })
  await sourceList
    .getByRole("button", { name: /lecture2\.md/ })
    .click({ modifiers: ["Control"] })
  const batchBar = sourcesPanel.getByRole("region", { name: "批量操作栏" })
  await expect(batchBar).toContainText("已选 2 项")
  await batchBar.getByRole("combobox", { name: "批量移动到文件夹" }).click()
  await page.getByRole("option", { name: "第一周讲义", exact: true }).click()
  await expect(batchBar).toHaveCount(0)
  await expect(
    sourceList.locator(`[data-source-id="${src1.id}"]`),
  ).toHaveAttribute("data-folder-member", /.+/)
  await expect(
    sourceList.locator(`[data-source-id="${src2.id}"]`),
  ).toHaveAttribute("data-folder-member", /.+/)

  // Context menu on extra.md -> move back to root
  await sourceList.getByRole("button", { name: /extra\.md/ }).click({ button: "right" })
  const ctxMenu = page.getByRole("menu", { name: "来源操作菜单" })
  await expect(ctxMenu).toBeVisible()
  await ctxMenu.getByRole("menuitem", { name: "根目录（移出文件夹）" }).click()
  await expect(
    sourceList.locator(`[data-source-id="${src3.id}"]`),
  ).toHaveAttribute("data-folder-member", "")

  // Rename folder 第一周讲义 -> 力学讲义
  await sourcesPanel.getByRole("button", { name: "重命名文件夹 第一周讲义" }).click()
  const renameFolderInput = sourcesPanel.getByRole("textbox", { name: /重命名文件夹/ })
  await renameFolderInput.fill("力学讲义")
  await renameFolderInput.press("Enter")
  await expect(sourceList.getByRole("button", { name: /力学讲义/ })).toBeVisible()

  // Create a temporary folder and delete it -> files stay intact in root
  await sourcesPanel.getByRole("button", { name: "新建文件夹", exact: true }).click()
  await sourcesPanel.getByLabel("新建文件夹名称").fill("临时分组")
  await sourcesPanel.getByRole("button", { name: "创建", exact: true }).click()
  const tempFolderBtn = sourceList.getByRole("button", { name: /临时分组/ })
  await sourceList.getByRole("button", { name: /extra\.md/ }).dragTo(tempFolderBtn)
  await expect(
    sourceList.locator(`[data-source-id="${src3.id}"]`),
  ).toHaveAttribute("data-folder-member", /.+/)
  await sourcesPanel.getByRole("button", { name: "删除文件夹 临时分组" }).click()
  await page.getByRole("button", { name: "确认删除", exact: true }).click()
  await expect(sourceList.getByRole("button", { name: /临时分组/ })).toHaveCount(0)
  await expect(
    sourceList.locator(`[data-source-id="${src3.id}"]`),
  ).toHaveAttribute("data-folder-member", "")

  // 2. Notes merged into Sources (special 「笔记」 folder + auto-index)
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  await page
    .getByRole("complementary", { name: "笔记列表" })
    .getByRole("button", { name: "新建笔记", exact: true })
    .click()
  await page.getByLabel("标题", { exact: true }).fill("动量守恒复习笔记")
  await page.getByTestId("note-markdown-editor").locator(".cm-content").click()
  await page.keyboard.insertText("动量守恒定理要求系统合外力为零，碰撞前后总动量保持不变。")
  await page.getByRole("button", { name: "创建笔记", exact: true }).click()

  // Special 「笔记」 folder appears with system_kind="notes" and mirrored note source becomes ready
  await page.getByRole("tab",{name:/^来源/}).first().click()
  const notesFolderLi = sourceList.locator('[data-system-kind="notes"]')
  await expect(notesFolderLi).toBeVisible()
  await expect(notesFolderLi).toContainText("笔记")
  await expect(sourcesPanel.locator(".sn-sources-system-badge")).toHaveText("笔记库")

  const noteSourceRow = sourceList.locator('[data-note-id]')
  await expect(noteSourceRow).toBeVisible()
  await expect(noteSourceRow).toContainText("动量守恒复习笔记.md")
  await expect(noteSourceRow).toHaveAttribute("data-index-status", "ready", {
    timeout: 15_000,
  })

  // 3. Tab bar 「+」 opens reusable Start tab without creating empty conversations
  await page.getByRole("button", { name: "打开新标签页", exact: true }).click()
  await page.getByRole("button", { name: "打开新标签页", exact: true }).click()
  await expect(page.getByRole("tab", { name: "新标签页", exact: true })).toHaveCount(1)

  const convBeforeRes = await request.get(`/api/v1/notebooks/${nb.id}/conversations`)
  const convBefore = (await convBeforeRes.json()) as unknown[]
  expect(convBefore.length).toBe(0)

  // Choose 新建会话 from Start tab -> replaces 新标签页 in-place
  await page
    .getByTestId("course-start-hub")
    .getByRole("button", { name: "新建会话", exact: true })
    .click()
  await expect(page.getByRole("tab", { name: "新标签页", exact: true })).toHaveCount(0)
  await expect(page.getByRole("tab", { name: "新会话", exact: true })).toBeVisible()
  const convAfterRes = await request.get(`/api/v1/notebooks/${nb.id}/conversations`)
  expect(convAfterRes.ok()).toBeTruthy()
  expect(await convAfterRes.json()).toHaveLength(1)

  // 4. Composer focus has NO outer accent ring glow
  const composerInput = page.locator(".sn-journal-composer-input")
  await composerInput.focus()
  const composerFocusStyles = await page.locator(".sn-composer-card").evaluate((el) => {
    const cs = window.getComputedStyle(el)
    return { boxShadow: cs.boxShadow, outlineStyle: cs.outlineStyle }
  })
  expect(composerFocusStyles.boxShadow).not.toContain("0px 0px 0px 3px")

  // 5. Select note source from grouped 「+」 picker, send question -> auto-name + citation jumpback
  await page.getByTestId("composer-sources-trigger").click()
  const pickerPopover = page.getByRole("region", { name: "课程资料与回答依据" })
  await expect(pickerPopover.locator(".sn-journal-picker-group-name", { hasText: "笔记" })).toBeVisible()
  await pickerPopover.getByRole("radio", { name: "仅限资料" }).click()
  await pickerPopover.getByRole("checkbox", { name: /动量守恒复习笔记\.md/ }).check()
  await pickerPopover.getByRole("button", { name: "关闭资料选择菜单" }).click()

  await composerInput.fill("动量守恒定理的要求是什么？")
  await page.getByRole("button", { name: "发送", exact: true }).click()

  // Wait for assistant reply and auto-naming of 新会话
  await expect(page.locator('li[data-role="assistant"]')).toBeVisible({
    timeout: 15_000,
  })
  await expect(
    page.getByRole("tab", { name: /动量守恒定理的要求是什么/ }),
  ).toBeVisible({ timeout: 10_000 })

  // Manual rename via conversation header inline edit
  await page.locator(".sn-journal-title-btn").click()
  const headerRenameInput = page.getByLabel("重命名会话标题")
  await headerRenameInput.fill("物理动量答疑")
  await headerRenameInput.press("Enter")
  await expect(page.getByRole("tab", { name: "物理动量答疑", exact: true })).toBeVisible()

  // Capture desktop screenshot showing folders, special 笔记 folder, renamed tab, and clean rounded composer
  await page.screenshot({
    path: testInfo.outputPath("ux-folders-notes-desktop.png"),
    fullPage: false,
  })

  // Manual rename via tab ⋮ menu modal
  await page.getByRole("button", { name: "标签菜单 物理动量答疑", exact: true }).click()
  await page.getByRole("menuitem", { name: "重命名会话", exact: true }).click()
  await page.getByLabel("会话名称").fill("动量专题复习")
  await page.getByRole("button", { name: "保存", exact: true }).click()
  await expect(page.getByRole("tab", { name: "动量专题复习", exact: true })).toBeVisible()

  // Verify citation click jumps to mirrored note in Source Reader
  expect(JSON.stringify(upstream.requests[0]?.body)).toContain("系统合外力为零")
  await (await citationButton(page.locator('li[data-role="assistant"]'), /定位引用 S\d：动量守恒复习笔记\.md/)).click()
  await expect(page.getByRole("tab", { name: "动量守恒复习笔记.md", exact: true })).toBeVisible()

  // Verify narrow mobile viewport (390x844) layout without horizontal overflow
  await page.setViewportSize({ width: 390, height: 844 })
  await page.locator(".sn-mobile-nav").getByRole("button", { name: "来源", exact: true }).click()
  await page.getByRole("tab", { name: /^来源/ }).click()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-mobile-pane", "sources")
  await expect(sourceList.locator('[data-system-kind="notes"]')).toBeVisible()
  const mobileOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  )
  expect(mobileOverflow).toBe(false)
  await page.screenshot({
    path: testInfo.outputPath("ux-folders-notes-mobile.png"),
    fullPage: false,
  })
})
