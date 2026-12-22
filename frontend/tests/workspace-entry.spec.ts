import { expect, test } from "@playwright/test"

test("工作台首页连接本机存储设置", async ({ page, request }) => {
  const storage = await request.get("/api/v1/settings/storage")
  expect(storage.ok()).toBeTruthy()
  const { path } = await storage.json()

  await page.goto("/")
  await expect(page).toHaveTitle(/ExamNotebook$/)
  await expect(page).not.toHaveTitle(/市场均衡/)
  const settings = page.getByRole("button", { name: "设置", exact: true })
  await expect(settings).toBeVisible()
  await settings.click()
  await page.getByRole("tab", { name: "存储", exact: true }).click()
  await expect(page.getByTestId("storage-current-path")).toHaveText(path)
})

test("课程笔记保存后可读，另一个课程无法读取", async ({ page, request }) => {
  const base = "/api/v1/notebooks"
  expect((await request.get(base)).ok()).toBeTruthy()
  const title = "测试课程甲"
  const markdown = "# 复习笔记\n\n保留换行。\n"
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("dialog", { name: "课程列表" })
    .getByRole("button", { name: "新建课程", exact: true }).click()
  await page.getByLabel("课程名称").fill(title)
  await page.getByRole("button", { name: "创建课程", exact: true }).click()
  await expect(page).toHaveTitle(`${title} · ExamNotebook`)
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  await page.getByRole("complementary", { name: "笔记列表" })
    .getByRole("button", { name: "新建笔记", exact: true }).click()
  await page.getByLabel("标题", { exact: true }).fill("原创测试笔记")
  const editor = page.getByTestId("note-markdown-editor")
  await editor.getByRole("button", { name: "Markdown 源码", exact: true }).click()
  const body = page.getByLabel("正文", { exact: true })
  await body.click()
  await page.keyboard.insertText(markdown)
  await page.getByRole("button", { name: "创建笔记", exact: true }).click()
  await expect(page.getByRole("status").filter({hasText:"已保存并同步至来源「笔记」文件夹"})).toBeVisible()

  await page.reload()
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  await editor.getByRole("button", { name: "Markdown 源码", exact: true }).click()
  await expect(body.locator(".cm-line")).toHaveText(markdown.split("\n"))

  const catalogue = await request.get(base)
  expect(catalogue.ok()).toBeTruthy()
  const original = (await catalogue.json()).find((item: { title: string }) => item.title === title)
  expect(original).toBeTruthy()
  const notes = await request.get(`${base}/${original.id}/notes`)
  expect(notes.ok()).toBeTruthy()
  const [note] = await notes.json()
  expect(note).toMatchObject({ title: "原创测试笔记", markdown })

  const second = await request.post(base, {
    headers: { Origin: new URL(page.url()).origin, "X-ExamNotebook-Action": "workspace" },
    data: { title: "测试课程乙" },
  })
  expect(second.status()).toBe(201)
  const { id } = await second.json()
  const unrelated = await request.get(`${base}/${id}/notes/${note.id}`)
  expect(unrelated.status()).toBe(404)
})
