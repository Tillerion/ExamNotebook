import { expect, test } from "@playwright/test"

test("Markdown source renders in place and saves the original Markdown after composing and undoing", async ({
  page, request, baseURL,
}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const notebook = await request.post("/api/v1/notebooks", { headers, data: { title: "Markdown 实时编辑验收" } })
  expect(notebook.ok()).toBeTruthy()
  const { id } = await notebook.json()
  const path = `/api/v1/notebooks/${id}/sources`
  const fixture = [
    "# 实时编辑验收", "", "**要点** 与公式 $f_s>2f_m$，价格 $10 到 $20。", "",
    "| 阶段 | 条件 |", "|---|---|", "| A | 42 |", "",
    "~~~js", "const x = 1", "~~~", "",
  ].join("\n")
  const uploaded = await request.post(path, {
    headers,
    multipart: { file: { name: "live-editor.md", mimeType: "text/markdown", buffer: Buffer.from(fixture) } },
  })
  expect(uploaded.status()).toBe(201)
  const source = await uploaded.json()
  await page.setViewportSize({ width: 1300, height: 880 })
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程" }).click()
  await page.getByRole("button", { name: "Markdown 实时编辑验收", exact: true }).click()
  await page.getByRole("button", { name: /Markdown文件.*live-editor\.md/ }).click()
  await page.getByTestId("source-edit-toggle-btn").click()
  const editor = page.getByTestId("source-markdown-editor")
  const active = editor.locator(".cm-content")
  const table = editor.locator(".sn-cm-rendered-block table")
  await expect(table).toBeVisible()
  await expect(editor.locator(".sn-cm-rendered-formula .katex")).toHaveCount(1)
  await expect(active).toContainText("$10 到 $20")
  await table.getByText("阶段").click()
  await expect(active).toContainText("| 阶段 | 条件 |")
  await active.press("Control+End")

  const cdp = await page.context().newCDPSession(page)
  await cdp.send("Input.imeSetComposition", { text: "中文", selectionStart: 2, selectionEnd: 2 })
  await cdp.send("Input.insertText", { text: "中文输入" })
  await page.keyboard.insertText("与粘贴")
  const suffix = "中文输入与粘贴"
  await expect(active).toContainText(suffix)
  await editor.getByRole("button", { name: "Markdown 源码", exact: true }).click()
  await expect(active).toContainText("**要点**")
  await editor.getByRole("button", { name: "实时排版", exact: true }).click()
  await active.press("Control+z")
  await expect(active).not.toContainText(suffix)
  await active.press("Control+y")
  await expect(active).toContainText(suffix)

  await page.getByTestId("source-edit-save-btn").click()
  await expect(page.getByTestId("source-edit-toggle-btn")).toHaveAttribute("aria-pressed", "false")
  const saved = await request.get(`${path}/${source.id}/file`)
  expect((await saved.text()).replace(/\r\n/g, "\n")).toBe(fixture + suffix)
  await page.getByTestId("source-edit-toggle-btn").click()
  await expect(table).toBeVisible()
})
