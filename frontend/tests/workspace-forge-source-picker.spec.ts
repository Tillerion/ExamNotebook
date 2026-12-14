import { expect, test } from "@playwright/test"

test("Forge result context menu publishes only the chosen flashcards and reopens the source", async ({
  page, request, baseURL,
}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "Forge 成果菜单验收"
  const created = await request.post("/api/v1/notebooks", { headers, data: { title } })
  const { id } = await created.json()
  const api = `/api/v1/notebooks/${id}`
  for (const front of ["应发布的卡片", "跳过的卡片"]) {
    const response = await request.post(`${api}/forge/flashcards`, { headers, data: { front, back: "内容可检索" } })
    expect(response.ok()).toBeTruthy()
  }
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: title, exact: true }).click()
  const card = page.locator('[data-forge-feed-kind="flashcards"]')
  await card.click({ button: "right" })
  await page.getByRole("menuitem", { name: "加入来源", exact: true }).click()
  const dialog = page.getByRole("dialog", { name: "加入来源" })
  await dialog.getByRole("checkbox", { name: "应发布的卡片" }).check()
  await dialog.getByRole("button", { name: "确认加入" }).click()
  await expect(dialog.getByRole("status")).toContainText("可引用", { timeout: 15000 })
  await dialog.getByRole("button", { name: "打开来源" }).click()
  await expect(page.locator("main").getByText("应发布的卡片", { exact: true })).toBeVisible()
  await expect(page.locator("main").getByText("跳过的卡片", { exact: true })).toHaveCount(0)

  await card.press("Shift+F10")
  await expect(page.getByRole("menuitem", { name: "查看已发布来源" })).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(card).toBeFocused()
  await page.getByRole("button", { name: `${title} · FSRS 闪卡盒的操作` }).click()
  await page.getByRole("menuitem", { name: "查看已发布来源" }).click()
  await expect(page.getByRole("dialog", { name: "已发布来源" })).toContainText("所选闪卡")
})

test("Forge folders support search, tri-state selection and explicit clearing", async ({
  page,
  request,
  baseURL,
}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "Forge 选源回归"
  const notebook = await request.post("/api/v1/notebooks", { headers, data: { title } })
  expect(notebook.status()).toBe(201)
  const { id } = await notebook.json()
  const endpoint = `/api/v1/notebooks/${id}`
  const folder = await request.post(`${endpoint}/source-folders`, {
    headers,
    data: { name: "数学讲义" },
  })
  expect(folder.status()).toBe(201)
  const { id: folderId } = await folder.json()
  const fileIds: string[] = []
  for (const [order, name] of ["导数.md", "极值.md", "复习.md"].entries()) {
    const upload = await request.post(`${endpoint}/sources`, {
      headers,
      multipart: {
        file: {
          name,
          mimeType: "text/markdown",
          buffer: Buffer.from(
            `# 第 ${order + 1} 章\n\n## 二级\n\n### 三级\n\n#### 四级\n\n##### 五级\n\n**加粗正文** 与公式 $x^2$。`,
          ),
        },
      },
    })
    expect(upload.status()).toBe(201)
    fileIds.push((await upload.json()).id)
  }
  const moved = await request.post(`${endpoint}/sources/move`, {
    headers,
    data: { source_ids: fileIds.slice(0, 2), folder_id: folderId },
  })
  expect(moved.ok()).toBeTruthy()
  await expect.poll(async () => {
    const response = await request.get(`${endpoint}/sources`)
    const items: { index_status: string }[] = await response.json()
    return items.filter((item) => item.index_status === "ready").length
  }).toBe(3)

  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: title }).click()
  await page.locator('[data-studio-item-id="exam-paper"]').click()
  const exam = page.getByTestId("forge-exam-view")
  await expect(exam.locator(".sn-forge-group-title").first()).toHaveCSS("font-size", "15px")
  await expect(exam.locator(".sn-forge-group-desc").first()).toHaveCSS("font-size", "12.5px")
  await expect(exam.getByRole("spinbutton", { name: "建议考试时长" })).toHaveCSS("font-size", "15px")
  await expect(exam.getByRole("spinbutton", { name: "建议考试时长" })).toHaveCSS("font-weight", "600")
  await expect(exam.getByRole("button", { name: "增加建议考试时长" })).toHaveCSS("height", "36px")
  await expect(exam.getByTestId("exam-difficulty-select")).toHaveCSS("font-size", "14px")
  const picker = page.getByRole("region", { name: "命题依据来源" })
  await picker.getByText("修改来源").click()
  const folderToggle = picker.getByRole("checkbox", { name: "选择文件夹：数学讲义" })
  const derivative = picker.getByRole("checkbox", { name: "导数.md" })
  const extrema = picker.getByRole("checkbox", { name: "极值.md" })
  const search = picker.getByRole("searchbox")
  await expect(picker.getByRole("status")).toHaveText("已选 3 / 3")
  await derivative.uncheck()
  await expect(folderToggle).toHaveJSProperty("indeterminate", true)
  await expect(picker.getByRole("status")).toHaveText("已选 2 / 3")
  await search.fill("极值")
  await expect(extrema).toBeVisible()
  await expect(derivative).toHaveCount(0)
  await folderToggle.click()
  await search.fill("数学讲义")
  await expect(derivative).toBeChecked()
  await expect(picker.getByRole("checkbox", { name: "复习.md" })).toHaveCount(0)
  await search.clear()
  await picker.getByRole("button", { name: "数学讲义" }).click()
  await expect(derivative).toHaveCount(0)
  await picker.getByRole("button", { name: "清空", exact: true }).click()
  await expect(picker.getByRole("status")).toHaveText("已选 0 / 3")
  await picker.getByRole("button", { name: "全选", exact: true }).click()
  await expect(picker.getByRole("status")).toHaveText("已选 3 / 3")

  await page.getByRole("button", { name: /Markdown文件.*导数\.md/ }).click()
  const markdown = page.locator(".sn-reader-markdown")
  await expect(markdown.getByRole("heading", { level: 5 })).toHaveText("五级")
  const typography = await markdown.evaluate((element) =>
    Array.from(element.querySelectorAll("h1, h2, h3, h4, h5, strong")).map((item) => {
      const style = getComputedStyle(item)
      return { size: parseFloat(style.fontSize), weight: Number(style.fontWeight) }
    }),
  )
  expect(typography).toHaveLength(6)
  for (const [index, heading] of typography.slice(0, 5).entries()) {
    expect(heading.size).toBeGreaterThan(typography[index + 1].size)
    expect(heading.weight).toBeGreaterThan(typography[5].weight)
  }
  await expect(markdown.locator(".katex")).toBeVisible()
})
