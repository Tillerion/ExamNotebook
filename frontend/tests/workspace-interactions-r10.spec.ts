import { expect, test, type Locator, type Page } from "@playwright/test"
import { configureMockChat, startMockOpenAISseServer, testWithMockChat } from "./mock-openai-sse"

async function prepare(page: Page, baseURL: string, title: string, legacy = false) {
  const headers = { Origin: baseURL, "X-ExamNotebook-Action": "workspace" }
  async function post(url: string, data: object) {
    const response = await page.request.post(url, { headers, data })
    expect(response.status()).toBe(201)
    return response.json()
  }
  const nb = await post("/api/v1/notebooks", { title })
  const path = "/api/v1/notebooks/" + nb.id
  const note = await post(path + "/notes", {title:"实验记录", markdown:"第一节"})
  const conv = await post(path + "/conversations", { title:"问答记录" })
  if (legacy) {
    await page.route("**" + path + "/conversations/" + conv.id + "/messages", route => route.fulfill({
      json:[{id:"old", conversation_id:conv.id, position:1, role:"assistant", status:"complete",
        content_json:{text:"旧版记录"}, created_at:new Date().toISOString()}],
    }))
  }
  const enter = async (p:Page) => {
    await p.goto("/")
    await p.getByRole("button",{name:"切换课程",exact:true}).click()
    await p.getByRole("button",{name:title,exact:true}).click()
  }
  await enter(page)
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.locator('[data-conversation-row-id="' + conv.id + '"]').click()
  const thread = page.locator('[data-conversation-id="' + conv.id + '"]')
  const launch = thread.getByRole("button",{name:"保存到笔记"})
  const dialog = page.getByRole("dialog",{name:"保存到本课程笔记"})
  const append = dialog.getByRole("radio",{name:"追加到已有笔记"})
  const save = dialog.getByRole("button",{name:"确认保存"})
  const close = dialog.getByRole("button",{name:"关闭对话框"})
  const read = async () => (await page.request.get(path + "/notes")).json()
  return { path, note, thread, launch, dialog, append, save, close, read, enter }
}

const study = testWithMockChat("第十轮回执", [], () => ({ chunks:["实验结果约为三米。"] }))

for (const legacy of [false, true]) {
  study("保存回执丢失后重试只追加一次 " + (legacy ? "旧版" : "流式问答"), async ({page, baseURL, upstream}) => {
    const {path, note, thread, launch, dialog, append, save, close, read} =
      await prepare(page, baseURL!, legacy ? "旧问答" : "新问答", legacy)
    if (!legacy) {
      await thread.getByLabel("输入课程问题").fill("实验结果如何？")
      await thread.getByRole("button",{name:"发送",exact:true}).click()
      await expect.poll(() => upstream.requests.length).toBe(1)
    }
    await launch.click()
    await append.click()
    const routePath = path + "/notes/" + (legacy ? note.id : "from-chat-turn")
    await page.route("**" + routePath, async route => {
      const result = await route.fetch()
      expect(result.ok()).toBeTruthy()
      await route.abort("connectionreset")
    }, {times:1})
    await save.click()
    await expect(dialog.getByRole("alert")).toBeVisible()
    const first = await read()
    expect(first[0].markdown).toContain(legacy ? "旧版记录" : "实验结果约为三米")
    await save.click()
    await expect(dialog.getByRole("status")).toHaveText("已保存")
    expect(await read()).toEqual(first)
    await close.click()
    await expect(launch).toBeFocused()
    await launch.click()
    await append.click()
    await save.click()
    await expect(dialog.getByRole("status")).toHaveText("已保存")
    expect((await read())[0].markdown.split(legacy ? "旧版记录" : "实验结果约为三米")).toHaveLength(3)
  })
}

test("窄屏慢保存和失败后键盘焦点仍留在弹窗", async ({page, baseURL}, info) => {
  const {path, launch, dialog, save, close, read} = await prepare(page, baseURL!, "键盘复核", true)
  await launch.click()
  await page.setViewportSize({width:390,height:690})
  const title = dialog.getByRole("textbox")
  await title.fill("测试键盘")
  await close.press("Shift+Tab")
  await expect(save).toBeFocused()
  await page.keyboard.press("Tab")
  await expect(close).toBeFocused()
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route("**" + path + "/notes", async route => {
    await gate
    await route.fulfill({status:503,json:{detail:{code:"temporarily_busy", message:"暂时忙，请重试"}}})
  }, {times:1})
  await save.click()
  try {
    await expect(dialog.getByRole("button", {name:"保存中…"})).toBeDisabled()
    await page.keyboard.press("Tab")
    await page.screenshot({path:info.outputPath("busy.png"), animations:"disabled"})
    expect(await dialog.evaluate(el => el.contains(document.activeElement))).toBe(true)
  } finally {
    release()
  }
  await expect(dialog.getByRole("alert")).toBeVisible()
  await expect(save).toBeFocused()
  await expect(title).toHaveValue("测试键盘")
  await page.keyboard.press("Enter")
  await expect(dialog.getByRole("status")).toHaveText("已保存")
  await expect(close).toBeFocused()
  await expect(close).toBeInViewport()
  expect(await read()).toHaveLength(2)
  await close.press("Enter")
  await expect(launch).toBeFocused()
})

test("另一窗口删除追加目标时刷新选择并保留答复", async ({page, context, baseURL}) => {
  const {launch, dialog, append, save, read, enter} = await prepare(page, baseURL!, "跨窗删除", true)
  await launch.click()
  await append.click()
  await expect(dialog.getByRole("combobox")).toContainText("实验记录")
  const other = await context.newPage()
  await enter(other)
  await other.getByRole("button",{name:"删除 实验记录.md",exact:true}).click()
  await other.getByRole("button",{name:"确认删除",exact:true}).click()
  await expect.poll(read).toHaveLength(0)
  await save.click()
  await expect(dialog.getByRole("alert")).toBeVisible()
  await expect(dialog.getByRole("option", {name:"实验记录"})).toHaveCount(0)
  await expect(dialog.getByRole("textbox")).toBeVisible()
  await expect(dialog).toContainText("旧版记录")
  await save.click()
  await expect(dialog.getByRole("status")).toHaveText("已保存")
  expect(await read()).toMatchObject([{markdown:"旧版记录"}])
})

const longChat = testWithMockChat("长文复核", [], () => ({
  chunks: Array.from({length:145}, (_,i) => "第" + (i+1) + "段，完整阅读材料与笔记记录。\n\n"),
}))

longChat("输入合成、换行、撤销和流式长文上翻，再返回底部", async ({page, baseURL, upstream}, info) => {
  test.setTimeout(40000)
  const {thread, launch} = await prepare(page, baseURL!, "长对话")
  const input = thread.getByLabel("输入课程问题")
  await input.fill("阅读提问")
  await expect(thread.getByRole("button", {name:"发送",exact:true})).toBeEnabled()
  await input.dispatchEvent("keydown", {key:"Enter", code:"Enter", isComposing:true, bubbles:true})
  await expect(input).toHaveValue("阅读提问")
  await input.press("Control+End")
  await input.press("Shift+Enter")
  await page.keyboard.insertText("测试中文")
  await expect(input).toHaveValue("阅读提问\n测试中文")
  await input.press("Control+z")
  await expect(input).not.toHaveValue("阅读提问\n测试中文")
  await input.press("Control+y")
  await expect(input).toHaveValue("阅读提问\n测试中文")
  expect(upstream.requests).toHaveLength(0)
  await input.press("Enter")
  const box = thread.locator(".sn-journal-messages-wrap")
  const gap = () => box.evaluate(el => Math.round(el.scrollHeight - el.clientHeight - el.scrollTop))
  await expect(box).toContainText("第42段")
  await box.hover()
  await page.mouse.wheel(0, -6000)
  const pill = thread.getByRole("button", {name:/滚动到底部|滚动到最新消息/})
  await expect(pill).toBeVisible()
  await expect(box).toContainText("第75段")
  expect(await gap()).toBeGreaterThan(200)
  await page.screenshot({path:info.outputPath("scroll.png"), animations:"disabled"})
  await pill.click({timeout:4000})
  await expect(launch).toBeVisible()
  await expect(box).toContainText("第145段")
  await expect.poll(gap, {timeout:3000}).toBeLessThan(65)
  expect(upstream.requests).toHaveLength(1)
})

test("连续打开关闭弹窗，短屏可操作与渲染节点回收", async ({page, baseURL}, info) => {
  test.setTimeout(45000)
  const {launch, dialog, save, close} = await prepare(page, baseURL!, "连续操作", true)
  await page.setViewportSize({width:680, height:330})
  const counts:number[] = []
  const elapsed:number[] = []
  for (let n=0; n<15; n++) {
    const t = Date.now()
    await launch.click()
    await expect(dialog.getByRole("textbox")).toBeFocused()
    elapsed.push(Date.now()-t)
    if (n===0) {
      await page.screenshot({path:info.outputPath("short.png"), animations:"disabled"})
      await close.press("Shift+Tab")
      await expect(save).toBeFocused()
      await expect(save).toBeInViewport()
      await page.keyboard.press("Tab")
      await expect(close).toBeInViewport()
    }
    await close.click()
    await expect(dialog).toHaveCount(0)
    await expect(launch).toBeFocused()
    counts.push(await page.locator("body *").count())
  }
  console.log("15 dialogs (ms and DOM nodes)", JSON.stringify({elapsed,counts}))
  expect(counts.at(-1)!).toBeLessThanOrEqual(counts[0]+5)
})

async function pasteImage(input: Locator) {
  await input.evaluate(async el => {
    const canvas = document.createElement("canvas")
    canvas.width=160
    canvas.height=90
    const ctx = canvas.getContext("2d")!
    ctx.fillStyle="#2288bb"
    ctx.fillRect(0,0,160,90)
    const blob = await new Promise<Blob>(done => canvas.toBlob(b => done(b!), "image/png"))
    const data = new DataTransfer()
    data.items.add(new File([blob],"测量图.png",{type:"image/png"}))
    el.dispatchEvent(new ClipboardEvent("paste", {bubbles:true, cancelable:true, clipboardData:data}))
  })
}

test("粘贴图片、预览和移除不影响未发送文字", async ({page,baseURL}, info) => {
  const {thread, path} = await prepare(page, baseURL!, "粘贴图片", true)
  const input = thread.getByLabel("输入课程问题")
  await input.fill("保留文字")
  const upload = page.waitForResponse(r => r.request().method()==="POST" && r.url().endsWith(path + "/chat-attachments"))
  await pasteImage(input)
  const response = await upload
  expect(response.status()).toBe(201)
  const [img] = await response.json()
  const tray = thread.getByTestId("composer-pending-attachments")
  const thumb = tray.getByRole("img", {name:"测量图.png"})
  await expect.poll(() => thumb.evaluate((el:HTMLImageElement) => el.naturalWidth)).toBe(160)
  await thumb.click()
  const zoom = page.getByRole("dialog")
  await expect(zoom).toBeVisible()
  await page.screenshot({path:info.outputPath("zoom.png"), animations:"disabled"})
  await expect(zoom.getByRole("button", {name:"关闭大图"})).toBeFocused()
  await page.keyboard.press("Escape")
  await expect(zoom).toBeHidden()
  await expect(tray.getByRole("button", {name:"测量图.png", exact:true})).toBeFocused()
  const deleted = page.waitForResponse(r => r.request().method()==="DELETE" && r.url().endsWith("/chat-attachments/" + img.id))
  await tray.getByRole("button", {name:"移除图片 测量图.png"}).click()
  expect((await deleted).ok()).toBeTruthy()
  await expect(tray).toBeHidden()
  await expect(input).toHaveValue("保留文字")
})

study("附件上传中按回车不能提前发送裸问题", async ({page,baseURL,upstream}) => {
  const {thread, path} = await prepare(page, baseURL!, "慢上传")
  const input = thread.getByLabel("输入课程问题")
  await expect(thread.getByRole("button",{name:"发送",exact:true})).toBeEnabled()
  await input.fill("这张图是什么颜色？")
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route("**"+path+"/chat-attachments", async route => {
    await gate
    await route.continue()
  })
  const started = page.waitForRequest("**"+path+"/chat-attachments")
  await pasteImage(input)
  await started
  const send = thread.getByRole("button", {name:"发送",exact:true})
  try {
    await input.press("Enter")
    await expect(input).toHaveValue("这张图是什么颜色？", {timeout:1500})
    await expect(send).toBeDisabled({timeout:1000})
    expect(upstream.requests).toHaveLength(0)
  } finally {
    release()
  }
  await expect(thread.getByTestId("composer-pending-attachments")).toBeVisible()
  await expect(send).toBeEnabled()
  await expect(input).toHaveValue("这张图是什么颜色？")
  expect(upstream.requests).toHaveLength(0)
})

test("移除附件失败保留重试入口，重试后服务端不再返回原图", async ({page,baseURL}) => {
  const {thread, path} = await prepare(page, baseURL!, "移除失败", true)
  const input = thread.getByLabel("输入课程问题")
  await input.fill("保留文字")
  const upload = page.waitForResponse("**"+path+"/chat-attachments")
  await pasteImage(input)
  const [img] = await (await upload).json()
  const url = path+"/chat-attachments/"+img.id
  const remove = thread.getByRole("button", {name:"移除图片 测量图.png"})
  await page.route("**"+url, route => route.fulfill({status:503}), {times:1})
  await remove.click()
  await expect(thread.getByText(/移除失败，请重试/)).toBeVisible({timeout:2000})
  await expect(thread.getByRole("button",{name:"发送",exact:true})).toBeDisabled()
  expect((await page.request.get(url+"/content")).status()).toBe(200)
  await remove.click()
  await expect(remove).toHaveCount(0)
  expect((await page.request.get(url+"/content")).status()).toBe(404)
  await expect(thread.getByRole("button",{name:"发送",exact:true})).toBeEnabled()
  await expect(input).toHaveValue("保留文字")
})

test("旧版回答新建笔记丢失回执后重试只创建一份", async ({page,baseURL}) => {
  const {path,launch,dialog,save,read} = await prepare(page,baseURL!,"旧版另存",true)
  await launch.click()
  await page.route("**"+path+"/notes", async route => {
    if (route.request().method() !== "POST") return route.continue()
    expect((await route.fetch()).status()).toBe(201)
    await route.abort("connectionreset")
  })
  await save.click()
  await expect(dialog.getByRole("alert")).toBeVisible()
  await page.unroute("**"+path+"/notes")
  const first = await read()
  expect(first).toHaveLength(2)
  await save.click()
  await expect(dialog.getByRole("status")).toHaveText("已保存")
  expect(await read()).toEqual(first)
})

test("带图问答追加丢失回执，重试后正文和图均只有一份", async ({page,request,baseURL}) => {
  const headers = { Origin:baseURL!, "X-ExamNotebook-Action":"workspace" }
  const upstream = await startMockOpenAISseServer(["图中是蓝色矩形。"])
  let provider
  try {
    provider = await configureMockChat(request, headers, "本机图片测试", upstream.port, true)
    const {path,thread,launch,dialog,append,save,read} = await prepare(page,baseURL!,"带图追加")
    const input = thread.getByLabel("输入课程问题")
    await input.fill("图片是什么颜色？")
    await pasteImage(input)
    await expect(thread.getByTestId("composer-pending-attachments")).toBeVisible()
    await thread.getByRole("button",{name:"发送",exact:true}).click()
    await expect(launch).toBeVisible()
    expect(upstream.requests).toHaveLength(1)
    expect(JSON.stringify(upstream.requests[0].body)).toContain("data:image/")
    await launch.click()
    await expect(dialog.getByRole("checkbox",{name:/保留本轮图片/})).toBeChecked()
    await append.click()
    await page.route("**"+path+"/notes/from-chat-turn", async route => {
      const saved = await route.fetch()
      expect((await saved.json()).copied_images).toBe(1)
      await route.abort("connectionreset")
    }, {times:1})
    await save.click()
    await expect(dialog.getByRole("alert")).toBeVisible()
    const first = await read()
    const markdown = first[0].markdown
    expect(markdown).toContain("图中是蓝色矩形")
    const images = markdown.match(/\/api\/v1\/notebooks\/[^)]+\/note-assets\/[^)]+\/content/g)
    expect(images).toHaveLength(1)
    await save.click()
    await expect(dialog.getByRole("status")).toHaveText("已保存")
    expect(await read()).toEqual(first)
    const image = await request.get(images[0])
    expect(image.status()).toBe(200)
    expect(image.headers()["content-type"]).toMatch(/^image\//)
  } finally {
    if (provider) await request.delete("/api/v1/providers/"+provider,{headers})
    await upstream.close()
  }
})

test("错题本原图可以用 Esc 和关闭按钮返回原缩略图", async ({page,baseURL}) => {
  const {path,thread} = await prepare(page,baseURL!,"带图错题",true)
  const upload = page.waitForResponse("**"+path+"/chat-attachments")
  await pasteImage(thread.getByLabel("输入课程问题"))
  const [img] = await (await upload).json()
  const result = await page.request.post(path+"/forge/mistakes/save-from-chat", {
    headers: {Origin:baseURL!, "X-ExamNotebook-Action":"workspace"},
    data: {
      items:[{stem:"原图是什么颜色？",answer:"蓝色",keep_images:true}],
      source_attachment_ids:[img.id],
    },
  })
  expect(result.status()).toBe(201)
  const {items:[mistake]} = await result.json()
  await page.getByRole("button",{name:"错题本",exact:true}).click()
  const thumb = page.getByTestId("mistake-images-"+mistake.id).getByRole("button")
  const zoom = page.getByRole("dialog",{name:"测量图.png"})
  for (const esc of [true,false]) {
    await thumb.click()
    const close = zoom.getByRole("button",{name:"关闭大图"})
    await expect(close).toBeFocused()
    await expect.poll(() => zoom.getByRole("img").evaluate((el:HTMLImageElement) => el.naturalWidth)).toBe(160)
    if (esc) await page.keyboard.press("Escape")
    else await close.click()
    await expect(zoom).toHaveCount(0)
    await expect(thumb).toBeFocused()
  }
})

test("上传已落库但回执晚到，关对话标签后清理临时图", async ({page,baseURL}) => {
  const {thread,path} = await prepare(page,baseURL!,"晚到图片",true)
  let release!: () => void
  let contentUrl = ""
  const gate = new Promise<void>(resolve => {release = resolve})
  await page.route("**"+path+"/chat-attachments", async route => {
    const response = await route.fetch()
    expect(response.status()).toBe(201)
    const [img] = await response.json()
    contentUrl = path+"/chat-attachments/"+img.id+"/content"
    await gate
    await route.fulfill({response})
  })
  try {
    await pasteImage(thread.getByLabel("输入课程问题"))
    await expect.poll(() => contentUrl).not.toBe("")
    expect((await page.request.get(contentUrl)).status()).toBe(200)
    await page.getByRole("button",{name:"关闭 问答记录",exact:true}).click()
    await expect(thread).toHaveCount(0)
  } finally {
    release()
  }
  await expect.poll(async () => (await page.request.get(contentUrl)).status()).toBe(404)
})
