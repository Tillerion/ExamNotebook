// Only attach to the isolated WebView started by smoke.py. Never open an external site.
import { createRequire } from "node:module"
import { join } from "node:path"
import { existsSync, readFileSync } from "node:fs"
import { setTimeout as delay } from "node:timers/promises"
const { chromium, expect } = createRequire(new URL("../../frontend/package.json", import.meta.url))("@playwright/test")
const [port, action, dir] = process.argv.slice(2)
const browser = await chromium.connectOverCDP("http://127.0.0.1:" + Number(port), { noDefaults: true })
const page = browser.contexts()[0].pages().find(p => p.url().startsWith("http://127.0.0.1:"))
page.setDefaultTimeout(10000)
const button = name => page.getByRole("button", { name, exact: true })
const flags = () => page.evaluate(() => window.__examNotebookDrafts)
const capture = name => page.screenshot({ path: join(dir, name + ".png") })

async function cancel(label) {
  console.log("cancel-" + label)
  await expect.poll(() => existsSync(join(dir, "cancel-" + label)), { timeout: 10000 }).toBe(true)
}

async function drafts() {
  const origin = new URL(page.url()).origin
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  const create = async (path, data) => {
    const res = await page.request.post(origin + path, { headers, data })
    expect(res.status()).toBe(201)
    return res.json()
  }
  const course = await create("/api/v1/notebooks", { title: "桌面验收" })
  const path = "/api/v1/notebooks/" + course.id + "/notes"
  await create(path, { title: "资料样本", markdown: "原文" })
  await page.reload()
  await button("切换课程").click()
  await button(course.title).click()
  await page.getByRole("button", { name: /Markdown文件.*资料样本\.md/ }).click()
  await page.getByTestId("source-edit-toggle-btn").click()
  const editor = page.getByTestId("source-markdown-editor").locator(".cm-content")
  await editor.press("Control+End")
  await page.keyboard.insertText("来源修改")
  await expect.poll(flags).toBe(2)
  await cancel("source")
  await expect(editor).toContainText("来源修改")
  await capture("source")
  await page.getByTestId("source-edit-save-btn").click()
  await expect.poll(flags).toBe(0)
  await button("笔记").click()
  await page.getByRole("complementary", {name:"笔记列表"}).getByRole("button", {name:"新建笔记"}).click()
  await page.getByLabel("标题", {exact:true}).fill("合成笔记")
  await page.getByLabel("正文", {exact:true}).fill("另一份草稿")
  await expect.poll(flags).toBe(1)
  await cancel("note")
  await expect(page.getByLabel("标题", {exact:true})).toHaveValue("合成笔记")
  await button("创建笔记").click()
  await expect.poll(flags).toBe(0)
  const notes = await (await page.request.get(origin + path)).json()
  expect(notes.map(n => n.markdown)).toEqual(expect.arrayContaining(["原文来源修改", "另一份草稿"]))
  await capture("saved")
  console.log("source + note persisted")
  await page.evaluate(() => {
    window.savedHook = Object.getOwnPropertyDescriptor(window, "__examNotebookDrafts")
    Reflect.deleteProperty(window, "__examNotebookDrafts")
  })
  await cancel("unknown")
  await page.evaluate(() => Object.defineProperty(window, "__examNotebookDrafts", window.savedHook))
  await expect.poll(flags).toBe(0)
}

async function routes() {
  for (const [name, mime] of Object.entries({
    "exam.pdf": "application/pdf",
    "teaching.pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "audio.mp3": "audio/mpeg", "lesson.html": "text/html", "notes.md": "text/markdown"
  })) {
    const bytes = readFileSync(join(dir, "input", name))
    await page.evaluate(({name, mime, b64}) => {
      const url = URL.createObjectURL(new Blob([Uint8Array.from(atob(b64), c => c.charCodeAt(0))], {type: mime}))
      const a = document.createElement("a")
      a.download = name
      a.href = url
      document.body.appendChild(a)
      a.id = "export-test"
      a.textContent = name
      a.style = "position:fixed;left:100px;top:100px;z-index:2147483647;background:white"
      a.onclick = () => setTimeout(() => URL.revokeObjectURL(url), 1000)
    }, { name, mime, b64: bytes.toString("base64") })
    await page.locator("#export-test").click()
    await page.locator("#export-test").evaluate(el => el.remove())
    const dest = join(dir, name)
    await expect.poll(() => existsSync(dest) && bytes.equals(readFileSync(dest)), { timeout: 8000 }).toBe(true)
    console.log("bytes", name, bytes.length)
  }

  const url = page.url()
  for (const [href, target] of [["https://reader.example.org/a", "_blank"], ["http://example.org/b", "_self"],
      ["obsidian://open?vault=Demo&file=Notes/sample.md", "_self"],
      ["obsidian://open?vault=Demo&file=../unsafe", "_self"], ["data:text/html,blocked", "_blank"],
      ["file:///C:/blocked", "_self"], ["other:unknown", "_blank"],
      ["javascript:window.invalidAnchorRan=true", "_self"]]) {
    await page.evaluate(({href,target}) => {
      const a = document.createElement("a")
      a.id = "route-test"
      a.href = href
      a.target = target
      a.rel = "noopener noreferrer"
      a.textContent = "[W1] 网页参考"
      a.style = "position:fixed;left:100px;top:100px;z-index:2147483647;background:white"
      document.body.appendChild(a)
    }, {href,target})
    // A cancelled custom-scheme navigation has no matching Chromium load event.
    // Use a trusted pointer input without waiting for a document replacement.
    const point = await page.evaluate(() => {
      const el = document.querySelector("#route-test")
      const {left, top} = el.getBoundingClientRect()
      if (document.elementFromPoint(left + 3, top + 3) !== el) throw Error("link obscured")
      return {x: left + 3, y: top + 3}
    })
    await page.mouse.click(point.x, point.y)
    await page.evaluate(() => document.querySelector("#route-test").remove())
    expect(page.url()).toBe(url)
  }
  await delay(250)
  expect(await page.evaluate(() => window.invalidAnchorRan)).toBeUndefined()
  const seen = readFileSync(join(dir, "routes.txt"), "utf8").trim().split(/\r?\n/)
  expect(seen).toEqual(["https://reader.example.org/a", "http://example.org/b",
                        "obsidian://open?vault=Demo&file=Notes%2Fsample.md"])
  console.log("external handoffs", seen.length)

  // Dispatch native Chromium drag events into the isolated WebView (not Explorer).
  const origin = new URL(url).origin
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  const course = await (await page.request.post(origin + "/api/v1/notebooks", {
    headers, data: { title: "桌面拖放" },
  })).json()
  const path = origin + "/api/v1/notebooks/" + course.id
  const chat = await (await page.request.post(path + "/conversations", {
    headers, data: { title: "附件课程" },
  })).json()
  await page.reload()
  await button("切换课程").click()
  await button(course.title).click()
  await page.getByRole("tab", { name: /^对话/ }).click()
  await page.locator('[data-conversation-row-id="' + chat.id + '"]').click()
  const input = page.getByLabel("输入课程问题")
  await expect(input).toBeEditable()
  await expect(page.getByTestId("composer-attach-trigger")).toBeEnabled()
  const cdp = await page.context().newCDPSession(page)
  const files = ["notes.md", "teaching.pptx", "exam.pdf"].map(name => join(dir, "input", name))
  const transfer = async (x, y, type) => cdp.send("Input.dispatchDragEvent", {
    x, y, type, data: { items: [], files, dragOperationsMask: 1 },
  })
  let uploads = 0
  page.on("request", req => {
    if (req.method() === "POST" && req.url() === path + "/chat-attachments") uploads++
  })
  for (const type of ["dragEnter", "dragOver", "drop"]) await transfer(50, 28, type)
  expect(page.url()).toBe(url)
  expect(uploads).toBe(0)
  const rect = await input.boundingBox()
  const send = type => transfer(rect.x + 20, rect.y + 12, type)
  await send("dragEnter")
  await send("dragOver")
  await expect(page.locator(".sn-composer-drop-hint")).toBeVisible()
  await capture("desktop-drop")
  await send("drop")
  const tray = page.getByTestId("composer-pending-attachments")
  for (const name of ["notes.md", "teaching.pptx", "exam.pdf"]) await expect(tray).toContainText(name)
  await expect(page.locator(".sn-composer-drop-hint")).toHaveCount(0)
  expect(uploads).toBe(1)
  expect(page.url()).toBe(url)
  expect(readFileSync(join(dir, "routes.txt"), "utf8").trim().split(/\r?\n/)).toEqual(seen)
  await capture("desktop-attachments")
  console.log("WebView drag: one batch, no navigation or extra handoff")
}

async function preferences() {
  const app = page.locator(".sn-workspace")
  const slider = name => page.getByRole("slider", { name, exact: true })
  const scale = page.getByRole("spinbutton", { name: "界面缩放百分比" })
  const hex = page.getByLabel("自定义颜色代码", { exact: true })
  const pressed = name => expect(button(name)).toHaveAttribute("aria-pressed", "true")
  const open = () => button("设置").click()
  if (action === "preferences-write") {
    await button("开始引导").click()
    await button("跳过引导").click()
    await open()
    await button("深色").click()
    await button("酒红").click()
    await button("暖白").click()
    await slider("内容字号").fill("20.5")
    await slider("正文行距").fill("2.1")
    await button("确认后判题").click()
    await button("舒展宽栏").click()
    await scale.fill("117")
    await expect(app).toHaveAttribute("data-scale", "1.17")
    await page.reload()
    await expect(app).toHaveAttribute("data-accent", "wine")
    await open()
    await pressed("暖白")
    await pressed("确认后判题")
    await page.getByLabel("已生成内容用新标签页打开").uncheck()
  } else if (action === "preferences-preset") {
    await expect(app).toHaveAttribute("data-accent", "wine")
    await expect(app).toHaveAttribute("data-theme", "dark")
    await open()
    await pressed("暖白")
    await pressed("确认后判题")
    await expect(page.getByLabel("已生成内容用新标签页打开")).not.toBeChecked()
    await capture("preferences-dark")
    await button("跟随系统").click()
    await hex.fill("#316abc")
    await hex.blur()
    await expect(app).toHaveAttribute("data-accent", "custom")
  } else if (action === "preferences-read") {
    await expect(app).toHaveAttribute("data-accent", "custom")
    await open()
    await pressed("跟随系统")
    await pressed("暖白")
    await pressed("确认后判题")
    await pressed("舒展宽栏")
    await expect(slider("内容字号")).toHaveValue("20.5")
    await expect(slider("正文行距")).toHaveValue("2.1")
    await expect(scale).toHaveValue("117")
    await expect(hex).toHaveValue("#316abc")
    await capture("preferences-restored")
    await button("恢复默认").click()
    await expect(app).toHaveAttribute("data-accent", "green")
  } else {
    await open()
    await expect(page.locator(".sn-save-status")).toContainText("偏好已保存到当前工作区")
    await pressed("浅色")
    await pressed("纯白")
    await pressed("点选即判")
    await pressed("标准阅读")
    await expect(slider("内容字号")).toHaveValue("17.5")
    await expect(slider("正文行距")).toHaveValue("1.8")
    await expect(scale).toHaveValue("100")
    await expect(hex).toHaveValue("#2643e6")
    await expect(page.getByLabel("已生成内容用新标签页打开")).toBeChecked()
    await expect(app).toHaveAttribute("data-accent", "green")
  }
  await expect(page.locator(".sn-save-status")).toContainText("偏好已保存到当前工作区")
  await capture(action)
  console.log(action, "OK")
}

try {
  await expect.poll(flags, { timeout: 15000 }).toBe(0)
  await button("切换课程").waitFor()
  await capture("ready")
  if (action === "workspace-copy") {
    await button("开始引导").click()
    await button("使用已有数据").click()
    await page.getByLabel("已有工作区目录").fill(join(dir, "legacy"))
    await page.getByLabel("副本保存位置").fill(join(dir, "independent"))
    await button("检查工作区").click()
    await button("确认复制，重启后启用").click()
    await expect(page.getByText("已安排切换 · 重启后启用")).toBeVisible()
    await capture(action)
  }
  if (action === "workspace-back") {
    await expect(page.getByRole("heading", {name:"旧课程样本"})).toBeVisible()
    await button("设置").click()
    await page.getByRole("tab", {name:"存储", exact:true}).click()
    await button("打开已有工作区").click()
    await button("填入上次目录").click()
    await button("检查工作区").click()
    await button("确认重启后打开").click()
    await expect(page.getByText("已安排切换 · 重启后启用")).toBeVisible()
    await capture(action)
  }
  if (action === "workspace-original") {
    await expect(button("设置")).toBeVisible()
    await expect(page.getByRole("heading", {name:"旧课程样本"})).toHaveCount(0)
    await capture(action)
  }
  if (action === "native-save") {
    const text = "# 桌面导出\n"
    await page.evaluate(value => {
      const a = document.createElement("a")
      a.download = "exam-smoke.md"
      a.href = URL.createObjectURL(new Blob([value], {type:"text/markdown"}))
      document.body.appendChild(a)
      a.textContent = "导出 Markdown"
      a.style = "position:fixed;left:100px;top:100px;z-index:2147483647;background:white"
    }, text)
    console.log("native-save")
    await page.getByText("导出 Markdown", {exact:true}).click()
    const dest = join(dir, "exam-smoke.md")
    await expect.poll(() => existsSync(dest) && readFileSync(dest, "utf8"), {timeout:15000}).toBe(text)
    console.log("native save bytes OK")
  }
  if (action.startsWith("preferences-")) await preferences()
  if (action === "drafts") await drafts()
  if (action === "siwc") {
    const errors = []
    page.on("pageerror", () => errors.push(true))
    await button("开始引导").click()
    await button("开始设置").click()
    await button("下一步").click()
    await button("使用 Codex / ChatGPT 订阅").click()
    await button("重新打开授权页").waitFor()
    const handoffs = () => existsSync(join(dir, "routes.txt")) ?
      readFileSync(join(dir, "routes.txt"), "utf8").trim().split("\n") : []
    const endpoint = "https://auth.openai.com/api/accounts/authorize"
    await expect.poll(handoffs).toEqual([endpoint])
    await button("重新打开授权页").click()
    await expect.poll(handoffs).toEqual([endpoint, endpoint])
    await capture("siwc-native")
    await button("取消授权").click()
    await expect(button("使用 Codex / ChatGPT 订阅")).toBeVisible()
    expect(errors).toEqual([])
    console.log("SIWC handoff twice, cancel OK")
  }
  if (action.startsWith("map-")) {
    try {
      await page.reload()
      await button("切换课程").click()
      await button("导出验证").click()
      await page.locator('[data-forge-feed-kind="mindmap"]:visible').first().click()
      await page.locator(".sn-forge-mindmap-host .smm-node-container").first().waitFor()
      const before = page.url()
      expect(await page.evaluate(() => [true, false].map(download => {
        const a = document.createElement("a")
        a.href = "data:text/plain,blocked"
        if (download) a.download = "blocked.txt"
        document.body.append(a)
        const blocked = !a.dispatchEvent(new MouseEvent("click", {bubbles:true, cancelable:true}))
        a.remove()
        return blocked
      }))).toEqual([true,true])
      expect(page.url()).toBe(before)
      console.log("data blocked navigation + download")
      const log = join(dir, "local", "ExamNotebook-PersonalCloud", "logs", "downloads.log")
      const states = () => existsSync(log) ? readFileSync(log, "utf8").trim().split(/\r?\n/) : []
      for (const format of action === "map-native" ? ["png", "svg", "cancel"] : ["png", "svg"]) {
        const n = states().length
        await page.getByTestId("mindmap-export-menu-btn").click()
        const kind = format === "cancel" ? "png" : format
        await page.getByTestId("mindmap-export-" + kind + "-btn").click()
        await expect(page.getByText(/已发起保存高清/)).toBeVisible()
        if (action === "map-native") console.log("dialog-" + format)
        await expect.poll(() => states().length, {timeout:15000}).toBe(n+1)
        expect(states().at(-1)).toMatch(format === "cancel" ? / Cancelled$/ : /^blob image\/\S+ \d+ Completed \d+$/)
        console.log(states().at(-1))
        await capture(format)
      }
    } catch (error) {
      await capture("map-error")
      throw error
    }
  }
  if (action === "routes") await routes()
} finally {
  await browser.close()
}
