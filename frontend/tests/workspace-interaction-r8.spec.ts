import { testWithMockChat } from "./mock-openai-sse"
import { citationButton, citationForEvidence } from "./citation-test-utils"
import { expect, test, type Page } from "@playwright/test"

async function chooseCourse(page: Page, name: string) {
  await page.goto("/")
  await page.getByRole("button", { name: "切换课程", exact: true }).click()
  await page.getByRole("button", { name, exact: true }).click()
}

async function openNote(page: Page, course: string) {
  await chooseCourse(page, course)
  await page.getByRole("button", { name: "笔记", exact: true }).click()
  const editor = page.getByTestId("note-markdown-editor").locator(".cm-content")
  await expect(editor).toContainText("课堂记录")
  return editor
}

test("两个窗口编辑同一笔记，保留先保存的正文并允许另存草稿", async ({page, context, request, baseURL}, info) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "分窗口笔记"
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
  const notes = "/api/v1/notebooks/" + course.id + "/notes"
  const original = await (await request.post(notes, { headers, data: {title: "实验", markdown: "课堂记录"} })).json()
  const other = await context.newPage()
  const a = await openNote(page, title)
  const b = await openNote(other, title)
  await b.press("Control+End")
  await other.keyboard.insertText("草稿乙")
  await a.press("Control+End")
  await page.keyboard.insertText("已保存甲")
  await a.press("Control+s")
  await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  const read = async () => (await (await request.get(notes + "/" + original.id)).json()).markdown
  expect(await read()).toBe("课堂记录已保存甲")
  const response = other.waitForResponse(r => r.url().endsWith("/notes/" + original.id) && r.request().method() === "PATCH")
  await b.press("Control+s")
  const saved = await response
  expect(await read()).toBe("课堂记录已保存甲")
  expect(saved.status()).toBe(409)
  await expect(b).toContainText("草稿乙")
  await other.screenshot({path: info.outputPath("conflict.png")})
  await other.setViewportSize({width:390, height:844})
  await expect(other.getByRole("button", {name:"另存为新笔记"})).toBeInViewport()
  await expect(other.getByRole("alert").filter({hasText:"笔记已有更新"})).toBeInViewport()
  await other.getByRole("button", {name:"另存为新笔记"}).click({ trial: true })
  await other.screenshot({path: info.outputPath("conflict-narrow.png"), animations:"disabled"})
  await other.getByRole("button", {name:"另存为新笔记"}).click()
  await expect(other.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  await other.reload()
  const all = await (await request.get(notes)).json()
  expect(all).toHaveLength(2)
  expect(all.map((note: { markdown: string }) => note.markdown).sort()).toEqual(["课堂记录已保存甲","课堂记录草稿乙"].sort())
  expect(await read()).toBe("课堂记录已保存甲")
})

test("笔记冲突后刷新取最新读取另一窗口的第二次保存并按该版本续写", async ({page, context, request, baseURL}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "冲突后再次更新"
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
  const notes = "/api/v1/notebooks/" + course.id + "/notes"
  const note = await (await request.post(notes, { headers, data: { title: "实验", markdown: "课堂记录" } })).json()
  const other = await context.newPage()
  const a = await openNote(page, title)
  const b = await openNote(other, title)
  const append = async (target: Page, text: string, status: number) => {
    const editor = target === page ? a : b
    await editor.press("Control+End")
    await target.keyboard.insertText(text)
    const saved = target.waitForResponse(r => r.url().endsWith(notes + "/" + note.id) && r.request().method() === "PATCH")
    await editor.press("Control+s")
    const response = await saved
    expect(response.status()).toBe(status)
    return response
  }
  await append(other, "第一版", 200)
  const listing = page.waitForResponse(r => r.url().endsWith(notes) && r.request().method() === "GET")
  await append(page, "本地草稿", 409)
  expect((await (await listing).json())[0].markdown).toBe("课堂记录第一版")
  const refresh = page.getByRole("button", { name: "刷新取最新" })
  await expect(refresh).toBeEnabled()
  const latest = await (await append(other, "第二版", 200)).json()
  page.once("dialog", dialog => dialog.dismiss())
  await refresh.click()
  await expect(a).toHaveText("课堂记录本地草稿")

  await page.route("**" + notes + "/" + note.id, route => route.fulfill({ status: 503 }), { times: 1 })
  page.once("dialog", dialog => dialog.accept())
  await refresh.click()
  await expect(page.getByRole("alert").filter({ hasText: "读取最新笔记失败" })).toBeVisible()
  await expect(a).toHaveText("课堂记录本地草稿")

  page.once("dialog", dialog => dialog.accept())
  await refresh.click()
  await expect(a).toHaveText("课堂记录第一版第二版")
  const saved = await append(page, "续写", 200)
  expect(saved.request().postDataJSON().expected_updated_at).toBe(latest.updated_at)
  expect((await saved.json()).markdown).toBe("课堂记录第一版第二版续写")
})

const study = testWithMockChat("自主学习验证", [], (_attempt, body) => {
  const citation = citationForEvidence(body, "实验水深为七米")
  return { chunks: [citation ? `水深七米。[${citation}]` : "缺少实验资料"] }
})

study("阅读两页讲义并追问，保存到仍有草稿的笔记时不覆盖问答", async ({
  page, baseURL, request, upstream,
}, info) => {
  test.setTimeout(60000)
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "水深实验课"
  const course = await (await request.post("/api/v1/notebooks", { headers, data: { title } })).json()
  const path = "/api/v1/notebooks/" + course.id
  const notes = path + "/notes"
  const note = await (await request.post(notes, { headers, data: {title: "水深笔记", markdown: "课堂记录"} })).json()
  const conv = await (await request.post(path + "/conversations", {headers, data: {title: "水位复习"}})).json()
  await page.setContent('<p>测量实验记录</p><p style="break-before:page">实验水深为七米，测量仪器为测深杆。</p>')
  const file = { name: "水位实验.pdf", mimeType: "application/pdf", buffer: await page.pdf({format:"A4"}) }
  expect((await request.post(path + "/sources", { headers, multipart: { file } })).status()).toBe(201)
  await expect.poll(async () => (await (await request.get(path + "/sources")).json())[0].index_status).toBe("ready")
  const editor = await openNote(page, title)
  await editor.press("Control+End")
  await page.keyboard.insertText("草稿水深")
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.locator(`[data-conversation-row-id="${conv.id}"]`).click()
  const thread = page.locator(`[data-conversation-id="${conv.id}"]`)
  await thread.getByTestId("composer-sources-trigger").click()
  const picker = thread.getByRole("region", { name: "课程资料与回答依据" })
  await picker.getByRole("radio", { name: "仅限资料" }).click()
  await picker.getByLabel(file.name).check()
  await picker.getByRole("button", { name: "关闭资料选择菜单" }).click()
  const input = thread.getByLabel("输入课程问题")
  await input.fill("实验水深是多少？")
  const send = thread.getByRole("button", { name: "发送", exact: true })
  await send.click()
  await expect.poll(() => upstream.requests.length).toBe(1)
  await expect(thread.locator('li[data-role="assistant"]')).toContainText("水深七米")
  const citation = await citationButton(thread, /定位引用 S\d：水位实验\.pdf 第 2 页/)
  await citation.click()
  await expect(page.getByLabel("水位实验.pdf 第 2 页", {exact:true})).toBeVisible()
  await page.screenshot({path:info.outputPath("located.png")})
  await page.getByRole("tab", { name: "水位复习", exact: true }).click()
  await input.fill("再确认一下实验水深")
  await send.click()
  await expect(thread.getByRole("button", {name:"保存到笔记"})).toHaveCount(2)
  expect(upstream.requests).toHaveLength(2)
  await thread.getByRole("button", {name:"保存到笔记"}).last().click()
  const dialog = page.getByRole("dialog", { name: "保存到本课程笔记" })
  await dialog.getByRole("radio", { name: "追加到已有笔记" }).click()
  const listed = page.waitForResponse(r => r.url().endsWith("/notes") && r.request().method() === "GET")
  await dialog.getByRole("button", {name:"确认保存"}).click()
  await expect(dialog.getByRole("status")).toHaveText("已保存")
  await listed
  await dialog.getByRole("button", { name: "关闭对话框" }).click()
  await page.getByRole("button", {name: "笔记",exact:true}).click()
  await expect(editor).toContainText("草稿水深")
  const read = async () => (await (await request.get(notes + "/" + note.id)).json()).markdown
  const latest = await read()
  expect(latest).toContain("水深七米")
  const saved = page.waitForResponse(r => r.url().endsWith("/notes/" + note.id) && r.request().method() === "PATCH")
  await editor.press("Control+s")
  const result = await saved
  expect(await read()).toBe(latest)
  expect(result.status()).toBe(409)
  await page.getByRole("button", {name: "另存为新笔记"}).click()
  await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  await page.getByRole("button", {name:/^水深笔记\s/}).click()
  await expect(editor).toContainText("水深七米")
  await page.reload()
  const all = await (await request.get(notes)).json()
  expect(all).toHaveLength(2)
  expect(all.find((n:{id:string})=>n.id !== note.id).markdown).toBe("课堂记录草稿水深")
  expect(await read()).toBe(latest)
})

for (const dirty of [false, true]) {
  test("移除笔记来源后" + (dirty ? "草稿可另存且不复活原笔记" : "清除打开的已删除正文"), async ({page, baseURL, request}) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = dirty ? "保留未提交笔记" : "清空已删笔记"
    const course = await (await request.post("/api/v1/notebooks", {headers, data:{title}})).json()
    const notes = "/api/v1/notebooks/" + course.id + "/notes"
    const note = await (await request.post(notes, {headers, data:{title:"测量", markdown:"课堂记录"}})).json()
    const editor = await openNote(page, title)
    if (dirty) {
      await editor.press("Control+End")
      await page.keyboard.insertText("草稿改动")
    }
    await page.getByRole("tab",{name:/^来源/}).first().click()
    await page.getByRole("button", {name: "删除 测量.md", exact:true}).click()
    await page.getByRole("button", {name: "确认删除", exact:true}).click()
    await expect.poll(async () => (await request.get(notes + "/" + note.id)).status()).toBe(404)
    if (dirty) {
      await expect(editor).toContainText("草稿改动")
      await expect(page.getByRole("alert").filter({hasText:"原笔记已删除"})).toBeVisible()
      await page.getByRole("button", {name:"另存为新笔记"}).click()
      await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
      expect(await (await request.get(notes)).json()).toMatchObject([{markdown:"课堂记录草稿改动"}])
      expect((await request.get(notes + "/" + note.id)).status()).toBe(404)
    } else {
      await expect(editor).toHaveCount(0)
      await expect(page.locator(".sn-journal-item-btn")).toHaveCount(0)
    }
  })
}

for (const samePage of [true, false]) {
  test("来源编辑器不能覆盖" + (samePage ? "当前窗口" : "另一个窗口") + "已修改的课程笔记", async ({page, context, baseURL, request}) => {
    const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
    const title = samePage ? "同窗交叉编辑" : "交叉编辑"
    const course = await (await request.post("/api/v1/notebooks", {headers, data:{title}})).json()
    const path = "/api/v1/notebooks/" + course.id
    const note = await (await request.post(path + "/notes", {headers, data:{title:"测量", markdown:"课堂记录"}})).json()
    const other = samePage ? page : await context.newPage()
    const editor = await openNote(other, title)
    if (!samePage) await chooseCourse(page, title)
    else await page.getByRole("tab",{name:/^来源/}).first().click()
    await page.getByRole("button", {name:/Markdown文件.*测量\.md/}).click()
    await page.getByTestId("source-edit-toggle-btn").click()
    const source = page.getByTestId("source-markdown-editor").locator(".cm-content")
    await expect(source).toContainText("课堂记录")
    await source.press("Control+End")
    await page.keyboard.insertText("来源草稿")
    if (samePage) await other.getByRole("button", {name:"笔记",exact:true}).click()
    await editor.press("Control+End")
    await other.keyboard.insertText("新版记录")
    await editor.press("Control+s")
    await expect(other.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
    const latest = async () => (await (await request.get(path + "/notes/" + note.id)).json()).markdown
    expect(await latest()).toBe("课堂记录新版记录")
    if (samePage) {
      await page.getByRole("tab", {name:"测量.md", exact:true}).click()
      await expect(source).toContainText("来源草稿")
    }
    const before = await (await request.get(path + "/sources")).json()
    const saved = page.waitForResponse(r => r.url().endsWith("/content") && r.request().method() === "PUT")
    await page.getByTestId("source-edit-save-btn").click()
    const result = await saved
    expect(await latest()).toBe("课堂记录新版记录")
    expect(result.status()).toBe(409)
    await expect(page.getByText(/资料已有更新/)).toBeVisible()
    await expect(source).toContainText("来源草稿")
    const after = await (await request.get(path + "/sources")).json()
    expect(after).toMatchObject([{id:before[0].id, version:before[0].version, sha256:before[0].sha256}])
  })
}

test("连续保存来源时同步已打开的笔记，另一窗口删除后草稿能另存", async ({page, context, baseURL, request}) => {
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action": "workspace" }
  const title = "来源同步验收"
  const course = await (await request.post("/api/v1/notebooks", {headers, data:{title}})).json()
  const path = "/api/v1/notebooks/" + course.id
  const note = await (await request.post(path + "/notes", {headers, data:{title:"原稿", markdown:"课堂记录"}})).json()
  const editor = await openNote(page, title)
  await page.getByRole("tab",{name:/^来源/}).first().click()
  await page.getByRole("button", {name:/Markdown文件.*原稿\.md/}).click()
  const source = page.getByTestId("source-markdown-editor").locator(".cm-content")
  for (const text of ["课堂记录第一次", "课堂记录第二次"]) {
    await page.getByTestId("source-edit-toggle-btn").click()
    await source.fill(text)
    const saved = page.waitForResponse(r => r.url().endsWith("/content") && r.request().method() === "PUT")
    await page.getByTestId("source-edit-save-btn").click()
    expect((await saved).status()).toBe(200)
    await expect(editor).toContainText(text)
  }
  await page.getByRole("button", {name:"笔记",exact:true}).click()
  await editor.press("Control+End")
  await page.keyboard.insertText("待保存")
  const other = await context.newPage()
  await chooseCourse(other, title)
  await other.getByRole("button",{name:"删除 原稿.md", exact:true}).click()
  await other.getByRole("button",{name:"确认删除",exact:true}).click()
  const original = path + "/notes/" + note.id
  await expect.poll(async () => (await request.get(original)).status()).toBe(404)
  await editor.press("Control+s")
  await expect(page.getByRole("alert").filter({hasText:"原笔记已删除"})).toBeVisible()
  await page.getByRole("button",{name:"另存为新笔记"}).click()
  await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  expect(await (await request.get(path + "/notes")).json()).toMatchObject([{markdown:"课堂记录第二次待保存"}])
  expect((await request.get(original)).status()).toBe(404)
})
