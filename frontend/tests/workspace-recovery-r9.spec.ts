import { join } from "node:path"
import { expect, test, type Page } from "@playwright/test"

async function setup(page: Page, baseURL: string, title: string) {
  const headers = { Origin: baseURL, "X-ExamNotebook-Action": "workspace" }
  const create = async (name: string) => {
    const res = await page.request.post("/api/v1/notebooks", {headers, data:{title:name}})
    expect(res.status()).toBe(201)
    return (await res.json()).id as string
  }
  const second = "另一课" + title
  await create(second)
  const id = await create(title)
  const path = "/api/v1/notebooks/" + id
  for (const name of ["初稿", "对照"]) {
    const note = await page.request.post(path + "/notes", {headers, data:{title:name, markdown:name+"内容"}})
    expect(note.status()).toBe(201)
  }
  const button = (name: string) => page.getByRole("button", {name, exact:true})
  const choose = async (name: string) => {
    await button("切换课程").click()
    await button(name).click()
  }
  await page.goto("/")
  await choose(title)
  const open = (name: string) => page.getByRole("button", {name:new RegExp("Markdown文件.*" + name + "\\.md")}).click()
  await open("初稿")
  await page.getByTestId("source-edit-toggle-btn").click()
  const editor = page.getByTestId("source-markdown-editor").locator(".cm-content")
  await expect(editor).toContainText("初稿内容")
  await editor.press("Control+End")
  await page.keyboard.insertText("手写内容")
  await expect(editor).toContainText("手写内容")
  return {button, choose, second, path, editor, open}
}

for (const action of ["关标签", "切课", "切换资料", "归档", "删除来源", "新建课程"]) {
  test("未保存的来源草稿保护 " + action, async ({page, baseURL}) => {
    const {button, choose, second, path, editor, open} = await setup(page, baseURL!, "验证" + action)
    const warnings: string[] = []
    page.on("dialog", async dialog => {
      warnings.push(dialog.message())
      await dialog.dismiss()
    })
    if (action === "关标签") await button("关闭 初稿.md").click()
    if (action === "切课") await choose(second)
    if (action === "归档") {
      await button("切换课程").click()
      await button("归档").click()
      await button("确认归档").click()
    }
    if (action === "删除来源") {
      await button("删除 初稿.md").click()
      await button("确认删除").click()
    }
    if (action === "新建课程") {
      await button("切换课程").click()
      await button("新建课程").click()
      await page.getByLabel(/课程名称/).fill("取消新建")
      await button("创建课程").click()
    }
    if (action === "切换资料") {
      await open("对照")
      await expect(page.getByRole("tab", {name:"对照.md"})).toBeVisible()
      await expect(page.getByRole("tab", {name:"初稿.md"})).toHaveCount(1, {timeout:1500})
      await page.getByRole("tab", {name:"初稿.md"}).click()
      expect(warnings).toEqual([])
    } else {
      await expect.poll(() => warnings.length, {timeout:1500}).toBe(1)
      expect(warnings[0]).toContain("未保存")
      if (await button("取消").count()) await button("取消").click()
    }
    await expect(editor).toContainText("手写内容")
    expect((await page.request.get(path + "/notes")).status()).toBe(200)
    const saved = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith("/content"))
    await page.getByTestId("source-edit-save-btn").click()
    expect((await saved).status()).toBe(200)
    const notes = await (await page.request.get(path + "/notes")).json()
    expect(notes).toHaveLength(2)
    expect(notes).toContainEqual(expect.objectContaining({title:"初稿", markdown:"初稿内容手写内容"}))
    await button("关闭 初稿.md").click()
    await expect(editor).toHaveCount(0)
    expect(warnings.length).toBe(action === "切换资料" ? 0 : 1)
  })
}

test("迁移前取消放弃草稿时不发送迁移请求", async ({page, baseURL}, info) => {
  const {button} = await setup(page, baseURL!, "迁移保护")
  const current = async () => (await (await page.request.get("/api/v1/settings/storage")).json()).path
  const original = await current()
  let requests = 0
  page.on("request", r => {
    if (r.method() === "PUT" && r.url().endsWith("/settings/storage")) requests++
  })
  await button("设置").click()
  await page.getByRole("tab", {name:"存储", exact:true}).click()
  await page.getByLabel("目标数据目录").fill(join(info.config.metadata.storageSandbox as string, "cancelled"))
  await button("迁移数据目录").click()
  const messages: string[] = []
  page.on("dialog", async d => { messages.push(d.message()); await d.dismiss() })
  await button("确认并开始迁移").click()
  await expect.poll(() => messages.length, {timeout:2000}).toBe(1)
  expect(messages[0]).toContain("未保存")
  expect(requests).toBe(0)
  expect(await current()).toBe(original)
  await expect(page.getByTestId("source-markdown-editor")).toContainText("手写内容")
})

test("切换工作区不会放弃未保存的来源", async ({page, baseURL}) => {
  const {button, editor} = await setup(page, baseURL!, "工作区切换保护")
  const current = (await (await page.request.get("/api/v1/settings/storage")).json()).path
  let submitted = false
  await page.route("**/storage/existing/preview", route => route.fulfill({json:{
    source:"旧库", path:"旧库", current_path:current, confirmation:"0".repeat(64),
    courses:1, version:36, providers:0, keys_readable:0, keys_locked:0,
  }}))
  await page.route("**/storage/existing", route => { submitted = true; return route.abort() })
  await button("设置").click()
  await page.getByRole("tab", {name:"存储", exact:true}).click()
  await button("打开已有工作区").click()
  await page.getByLabel("已有工作区目录").fill("旧库")
  await button("检查工作区").click()
  await button("确认重启后打开").click()
  await expect(page.getByRole("alert")).toContainText("请先保存笔记和资料")
  expect(submitted).toBe(false)
  await button("关闭设置").click()
  await expect(editor).toContainText("手写内容")
})

for (const action of ["归档", "新建"]) {
  test("笔记草稿取消" + action + "后可继续编辑", async ({page, baseURL}) => {
    const {button, path} = await setup(page, baseURL!, "笔记取消" + action)
    await button("放弃").click()
    await button("笔记").click()
    const editor = page.getByTestId("note-markdown-editor").locator(".cm-content")
    await editor.press("Control+End")
    await page.keyboard.insertText("笔记改动")
    await expect.poll(() => page.evaluate(() => Reflect.get(window, "__examNotebookDrafts"))).toBe(1)
    const messages: string[] = []
    page.on("dialog", async d => { messages.push(d.message()); await d.dismiss() })
    if (action === "归档") {
      await button("切换课程").click()
      await button("归档").click()
      await button("确认归档").click()
    } else {
      await button("切换课程").click()
      await button("新建课程").click()
      await page.getByLabel(/课程名称/).fill("笔记取消创建")
      await button("创建课程").click()
    }
    await expect.poll(() => messages.length, {timeout:1500}).toBe(1)
    expect(messages[0]).toContain("未保存")
    await page.keyboard.press("Escape")
    await expect(editor).toContainText("笔记改动")
    await editor.press("Control+s")
    await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
    expect(await (await page.request.get(path + "/notes")).json()).toContainEqual(
      expect.objectContaining({markdown:expect.stringContaining("笔记改动")}))
  })
}

test("新笔记已入库但响应丢失，重试只生成一篇及一个来源", async ({page, baseURL}) => {
  const {button, path} = await setup(page, baseURL!, "新笔记丢包")
  await button("放弃").click()
  await button("笔记").click()
  await page.getByRole("complementary", {name:"笔记列表"}).getByRole("button", {name:"新建笔记"}).click()
  await page.getByLabel("标题", {exact:true}).fill("消费记录")
  await page.getByLabel("正文", {exact:true}).fill("一份内容")
  let firstId = ""
  await page.route("**" + path + "/notes", async route => {
    if (route.request().method() !== "POST" || firstId) return route.continue()
    const response = await route.fetch()
    expect(response.status()).toBe(201)
    firstId = (await response.json()).id
    await route.abort("connectionreset")
  })
  await button("创建笔记").click()
  await expect(page.locator(".sn-notes-panel").getByRole("alert")).toBeVisible()
  expect(firstId).toBeTruthy()
  await button("创建笔记").click()
  const read = async (suffix: string) => (await page.request.get(path + suffix)).json()
  await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  const notes = (await read("/notes")).filter((note: {title:string}) => note.title === "消费记录")
  expect(notes).toMatchObject([{id:firstId, markdown:"一份内容"}])
  expect((await read("/sources")).filter((s: {filename:string}) => s.filename === "消费记录.md"))
    .toMatchObject([{note_id:firstId}])
})

test("双草稿反复切换及刷新取消，保存一份后另一份仍有保护", async ({page, baseURL}, info) => {
  test.setTimeout(60000)
  const {button, open, choose, path, second} = await setup(page, baseURL!, "切换稳定性")
  const draftFlags = () => page.evaluate(() => Reflect.get(window, "__examNotebookDrafts"))
  await expect.poll(draftFlags).toBe(2)
  await open("对照")
  const pane = page.locator('[role="tabpanel"]:not([hidden])')
  await pane.getByTestId("source-edit-toggle-btn").click({timeout:5000})
  const editor = pane.getByTestId("source-markdown-editor").locator(".cm-content")
  await expect(editor).toContainText("对照内容")
  await editor.press("Control+End")
  await page.keyboard.insertText("新增批注")
  const dialogs: string[] = []
  page.on("dialog", async d => {
    dialogs.push(d.type())
    if (dialogs.length === 3) await d.accept()
    else await d.dismiss()
  })
  for (let i = 0; i < 24; i++) {
    const first = i % 2 === 0
    await page.getByRole("tab", {name:first ? "初稿.md" : "对照.md"}).click()
    await expect(editor).toContainText(first ? "初稿内容手写内容" : "对照内容新增批注")
  }
  // A cancelled reload never fires "load". Wait for the browser warning itself.
  const warning = page.waitForEvent("dialog", {timeout:4000})
  await page.evaluate(() => window.location.reload())
  expect((await warning).type()).toBe("beforeunload")
  expect(dialogs).toEqual(["beforeunload"])
  await expect(editor).toContainText("对照内容新增批注")
  await page.screenshot({path:info.outputPath("two-drafts.png"), animations:"disabled"})
  const saved = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith("/content"))
  await pane.getByTestId("source-edit-save-btn").click()
  expect((await saved).status()).toBe(200)
  await expect(pane.getByTestId("source-edit-toggle-btn")).toHaveAttribute("aria-pressed", "false")
  await choose(second)
  expect(dialogs).toEqual(["beforeunload", "confirm"])
  await expect.poll(draftFlags).toBe(2)
  await page.getByRole("tab", {name:"初稿.md"}).click()
  await expect(editor).toContainText("手写内容")
  await button("关闭 初稿.md").click()
  await expect(page.getByRole("tab", {name:"初稿.md"})).toHaveCount(0)
  await choose(second)
  await expect(page.getByRole("heading", {name:second, exact:true})).toBeVisible()
  expect(dialogs).toEqual(["beforeunload", "confirm", "confirm"])
  await expect.poll(draftFlags).toBe(0)
  const notes = await (await page.request.get(path + "/notes")).json()
  expect(notes).toContainEqual(expect.objectContaining({title:"初稿", markdown:"初稿内容"}))
  expect(notes).toContainEqual(expect.objectContaining({title:"对照", markdown:"对照内容新增批注"}))
})

test("来源保存连接中断保留草稿，重试连按保存只发布一个版本", async ({page, baseURL}) => {
  const {path, editor} = await setup(page, baseURL!, "断网保存")
  let calls = 0
  const list = async () => (await page.request.get(path + "/sources")).json()
  const before = (await list()).find((s:{filename:string}) => s.filename === "初稿.md")
  let release!: () => void
  const pause = new Promise<void>(resolve => { release = resolve })
  await page.route("**/sources/" + before.id + "/content", async route => {
    calls++
    if (calls === 1) return route.abort("connectionreset")
    await pause
    await route.continue()
  })
  await editor.press("Control+s")
  await expect(page.locator(".sn-reader-edit-banner.is-error")).toBeVisible()
  await expect(editor).toContainText("手写内容")
  expect(await list()).toContainEqual(expect.objectContaining({id:before.id, version:before.version}))
  const saved = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith("/content"))
  await editor.press("Control+s")
  try {
    await expect(page.getByTestId("source-edit-save-btn")).toBeDisabled()
    await page.keyboard.press("Control+s")
    await page.keyboard.press("Control+s")
  } finally {
    release()
  }
  expect((await saved).status()).toBe(200)
  await expect(page.getByTestId("source-edit-toggle-btn")).toHaveAttribute("aria-pressed", "false")
  expect(calls).toBe(2)
  expect(await list()).toContainEqual(expect.objectContaining({id:before.id, version:before.version + 1}))
  const file = await page.request.get(path + "/sources/" + before.id + "/file")
  expect(await file.text()).toBe("初稿内容手写内容")
})

test("笔记来源可与导入原件正文相同，改名和删除不影响原件", async ({page, baseURL}) => {
  const {button, path, editor, choose} = await setup(page, baseURL!, "同文独立")
  const uploaded = await page.request.post(path + "/sources", {
    headers: {Origin:baseURL!, "X-ExamNotebook-Action":"workspace"},
    multipart: {file:{name:"原件.md", mimeType:"text/markdown", buffer:Buffer.from("同文草稿")}},
  })
  expect(uploaded.status()).toBe(201)
  const original = await uploaded.json()
  await editor.fill("同文草稿")
  const save = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith("/content"))
  await page.getByTestId("source-edit-save-btn").click()
  const saved = await save
  expect(saved.status()).toBe(200)
  const mirror = await saved.json()
  expect(mirror.id).not.toBe(original.id)
  await button("笔记").click()
  await page.getByRole("tab",{name:/^来源/}).first().click()
  await button("编辑笔记 初稿.md").click()
  await expect(page.getByTestId("note-markdown-editor")).toContainText("同文草稿")
  await page.getByLabel("标题", {exact:true}).fill("整理版")
  await page.locator(".sn-notes-panel").getByRole("button", {name:"保存", exact:true}).click()
  await expect(page.getByText("已保存并同步至来源「笔记」文件夹")).toBeVisible()
  await page.getByRole("tab",{name:/^来源/}).first().click()
  await button("删除 整理版.md").click()
  await button("确认删除").click()
  const file = (id: string) => page.request.get(path + "/sources/" + id + "/file")
  await expect.poll(async () => (await file(mirror.id)).status()).toBe(404)
  await page.reload()
  await choose("同文独立")
  await page.getByRole("button", {name:/Markdown文件.*原件\.md/}).click()
  await expect(page.getByRole("region", {name:"阅读：原件.md"})).toContainText("同文草稿")
  expect(await (await file(original.id)).text()).toBe("同文草稿")
})
