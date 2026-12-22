import { test, expect, type Locator, type Page } from "@playwright/test"
import { readFileSync } from "node:fs"

function bridgeScript(baseURL: string) {
  return readFileSync("../mobile-web/src/main/assets/export.js","utf8")
    .replace("__ORIGIN__", JSON.stringify(baseURL)).replace("__TOKEN__",'"isolated"')
}

test.use({viewport:{width:1440,height:900}, serviceWorkers:"block",launchOptions:{args:["--disable-background-networking","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]}})
test.describe("Android 设置入口",()=>{
  test.use({hasTouch:true,isMobile:true})
  for(const width of [390,412])test("受信顶层只请求原生确认 "+width,async({page,context,baseURL},info)=>{
    await page.setViewportSize({width,height:width===390?844:915})
    const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
    expect((await page.request.post("/api/v1/notebooks",{headers,data:{title:"切址"+width}})).ok()).toBeTruthy()
    await page.route("**/*",r=>new URL(r.request().url()).origin===baseURL?r.continue():r.abort())
    await page.goto("/")
    await page.getByRole("button",{name:"设置",exact:true}).first().tap()
    await page.getByText("工作区与账号",{exact:true}).first().tap()
    await expect(page.getByText("本机工作区",{exact:true}).first()).toBeVisible()
    const change=page.getByRole("button",{name:"切换电脑地址",exact:true})
    await expect(change).toHaveCount(0)
    await page.screenshot({path:info.outputPath("browser.png"),animations:"disabled"})
    expect(await page.evaluate(bridgeScript("https://foreign.invalid"))).toBe(false)
    expect(await page.evaluate(bridgeScript(baseURL!))).toBe(true)
    const messages:string[]=[]
    await page.exposeFunction("recordControl",(data:string)=>messages.push(data))
    await page.evaluate(()=>{
      const {port1,port2}=new MessageChannel()
      port1.onmessage=({data})=>Reflect.get(window,"recordControl")(data)
      Reflect.set(window,"host",port1)
      window.postMessage("isolated",location.origin,[port2])
    })
    await expect.poll(()=>messages[0]).toBe("!workspace")
    await expect(change).toHaveCount(0)
    await page.evaluate(()=>Reflect.get(window,"host").postMessage("!bound"))
    await expect(change).toBeVisible()
    await expect.poll(()=>messages.includes("!ready")).toBe(true)
    await page.screenshot({path:info.outputPath("android.png"),animations:"disabled"})
    await change.evaluate((b:HTMLButtonElement)=>b.click())
    await change.tap()
    await expect.poll(()=>messages.filter(m=>m==="!switch")).toEqual(["!switch"])
    // Simulate the gap between the user's export click and a delayed file download.
    await page.evaluate(()=>{
      const button=document.createElement("button")
      button.dataset.examExport="pdf"
      button.textContent="准备导出测试"
      document.querySelector("[data-android-switch]")!.after(button)
    })
    await page.getByRole("button",{name:"准备导出测试"}).tap()
    await expect.poll(()=>messages.includes("!preparing")).toBe(true)
    await change.tap()
    await context.setOffline(true)
    await expect(change).toHaveCount(0)
    await expect.poll(()=>messages.includes("!recovery")).toBe(true)
    await context.setOffline(false)
    await page.evaluate(()=>Reflect.get(window,"host").postMessage("!bound"))
    await expect(change).toBeVisible()
    await page.evaluate(()=>window.dispatchEvent(new Event("pagehide")))
    await expect(change).toHaveCount(0)
    await page.evaluate(()=>Reflect.get(window,"host").postMessage("!bound"))
    await expect(change).toHaveCount(0)
    expect(messages.filter(m=>m==="!switch")).toEqual(["!switch"])
    expect(messages.every(m=>["!workspace","!ready","!switch","!recovery","!preparing"].includes(m))).toBe(true)
    await page.evaluate(()=>history.replaceState(null,"","/?offline=study"))
    expect(await page.evaluate(bridgeScript(baseURL!))).toBe(false)
  })
})

test("安卓导出脚本限顶层主动点击，分块交付并拒绝跨源和重定向", async ({page,baseURL,context})=>{
  const files:string[][] = []
  let leaked=false
  await context.addCookies([{url:baseURL!,name:"marker",value:"fixture"}])
  await page.route("**/*",async route=>{
    const req=route.request(), url=new URL(req.url())
    if (url.origin!==baseURL) { leaked=true; return route.abort() }
    if(url.pathname==="/")return route.fulfill({contentType:"text/html; charset=utf-8",body:'<button>保存</button><button>普通</button><iframe srcdoc="<button>子页</button>"></iframe>'})
    if(req.headers().authorization || req.headers().cookie) leaked=true
    if(url.pathname==="/redirect")return route.fulfill({status:302,headers:{location:"https://foreign.invalid/"}})
    return route.fulfill({contentType:"text/markdown; charset=utf-8",body:"# 直连"})
  })
  await page.goto("/")
  await page.exposeFunction("result",(values:string[])=>files.push(values))
  const asset = bridgeScript(baseURL!)
  expect(await page.evaluate(asset)).toBe(true)
  const frame=page.frames()[1]
  expect(await frame.evaluate(asset)).toBe(false)
  await page.evaluate(async()=>{
    const {port1,port2}=new MessageChannel()
    let values:string[]=[]
    port1.onmessage=e=>{
      if(e.data.startsWith("!"))return
      values.push(e.data)
      if(["done","cancel"].includes(e.data)) {
        Reflect.get(window,"result")(values)
        values=[]
      }
      if(e.data!=="cancel")port1.postMessage("ok")
    }
    window.postMessage("isolated",location.origin,[port2])
    document.querySelector("button")!.onclick=()=>{
      const {name,type,source,content}=Reflect.get(window,"sample")
      const a=document.createElement("a")
      a.href=source || URL.createObjectURL(new Blob([content],{type}))
      a.download=name
      document.body.append(a)
      a.click()
      a.remove()
      if(!source)URL.revokeObjectURL(a.href)
    }
  })
  const md={name:"笔记.md",type:"text/markdown;charset=utf-8",content:"# 笔记\n".repeat(8000)}
  await page.evaluate(value=>{
    Reflect.set(window,"sample",value)
    document.querySelector("button")!.click()
  },md)
  await page.getByText("普通").click()
  await page.evaluate(()=>document.querySelector("button")!.click())
  await frame.getByText("子页").click()
  expect(files).toHaveLength(0)
  const png=await page.evaluate(()=>document.createElement("canvas").toDataURL())
  const svg='<svg xmlns="http://www.w3.org/2000/svg"><title>图</title></svg>'
  const cases=[
    md,{name:"对话.md",type:"text/markdown",content:"# 对话"},
    {name:"卷.pdf",type:"application/pdf",content:"%PDF-1.7\n%%EOF"},
    {name:"导图.svg",source:"data:image/svg+xml;base64,"+Buffer.from(svg).toString("base64"),content:svg},
    {name:"导图.png",source:png,content:Buffer.from(png.split(",")[1],"base64")},
    {name:"同源.md",source:"/note",content:"# 直连"},
    ...["/redirect","blob:https://foreign.invalid/id","https://foreign.invalid/path","data:text/html,test"].map(source=>({name:"拒绝.md",source,content:null}))
  ]
  for (const [i,item] of cases.entries()) {
    await page.evaluate(value=>{
      Reflect.set(window,"sample",value)
      document.querySelector("button")!.dataset.examExport=value.name.split(".").pop()
    },item)
    await page.getByText("保存").click()
    await expect.poll(()=>files.length).toBe(i+1)
    const [header,...chunks]=files[i]
    if(item.content===null){expect(header).toBe("cancel");continue}
    expect(JSON.parse(header).name).toBe(item.name)
    expect(chunks.pop()).toBe("done")
    expect(Buffer.concat(chunks.map(v=>Buffer.from(v,"base64")))).toEqual(Buffer.from(item.content))
  }
  expect(leaked).toBe(false)
})

// Run the production UI and unmodified WebView asset. Only the native port
// and the gateway responses are fixtures. A MIME rejection gets no file bytes.
async function capture(page: Page, origin: string) {
  const files: string[][] = []
  await page.exposeFunction("result", (values: string[]) => files.push(values))
  expect(await page.evaluate(bridgeScript(origin))).toBe(true)
  await page.evaluate(() => {
    const { port1, port2 } = new MessageChannel()
    let messages: string[] = []
    port1.onmessage = ({ data }) => {
      if(data.startsWith("!"))return
      messages.push(data)
      if (data === "done" || data === "cancel") {
        Reflect.get(window, "result")(messages)
        messages = []
      }
      if (data !== "cancel") {
        const reject = messages.length === 1 && JSON.parse(data).mime === "application/octet-stream"
        port1.postMessage(reject ? "reject" : "ok")
      }
    }
    window.postMessage("isolated", location.origin, [port2])
  })
  return async (action: Locator, format: "pdf" | "md" | "svg" | "png", label: string, expected?: string | null) => {
    await expect(action).toHaveAttribute("data-exam-export", format)
    const index = files.length
    if (page.viewportSize()!.width < 640) await action.tap()
    else await action.click()
    await expect.poll(() => files.length, { message: label }).toBe(index + 1)
    const [first, ...chunks] = files[index]
    const header = JSON.parse(first)
    expect(header.name.endsWith("." + format)).toBe(true)
    expect(header.source.startsWith("blob:" + origin + "/")).toBe(true)
    await expect(page.locator('a[download][href^="blob:"]')).toHaveCount(0)
    if (expected === null) {
      expect(header.mime).toBe("application/octet-stream")
      expect(chunks).toEqual(["cancel"])
      console.log(label, "rejected before bytes")
      return
    }
    expect(header.mime).toBe({ pdf: "application/pdf", md: "text/markdown", svg: "image/svg+xml", png: "image/png" }[format])
    expect(chunks.pop()).toBe("done")
    const bytes = Buffer.concat(chunks.map(chunk => Buffer.from(chunk, "base64")))
    expect(bytes.length).toBe(header.size)
    if (format === "png") {
      expect(bytes.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a")
      expect(bytes.readUInt32BE(16)).toBeGreaterThan(100)
      expect(bytes.subarray(-8, -4).toString()).toBe("IEND")
    } else if (format === "svg") {
      expect(bytes.toString()).toMatch(/^\s*(?:<\?xml[^>]*>\s*)?<svg[\s>]/)
      expect(bytes.toString()).toContain(expected)
    } else expect(bytes.toString()).toBe(expected)
    console.log(label, header.mime, bytes.length, "bytes")
  }
}

async function course(page: Page, origin: string, title: string) {
  const headers = { Origin: origin, "X-ExamNotebook-Action": "workspace" }
  const post = async (path: string, title: string) => {
    const response = await page.request.post(path, { headers, data: { title } })
    expect(response.ok()).toBe(true)
    return response.json()
  }
  const { id } = await post("/api/v1/notebooks", title)
  const path = "/api/v1/notebooks/" + id
  await page.route("**/*", route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
  const open = async () => {
    await page.goto("/")
    await page.getByRole("button", { name: "切换课程", exact: true }).click()
    await page.getByRole("button", { name: title, exact: true }).click()
    return capture(page, origin)
  }
  return { id, path, post, open }
}

async function forge(page: Page, baseURL: string, title: string) {
  const { id, path, open } = await course(page, baseURL, title)
  const common = {
    notebook_id: id, revision: 1, config: {}, meta: {}, difficulty: "default",
    created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    source_ids: [], conversation_ids: [], subtitle: "", model: "", badge: "",
  }
  const report = { ...common, kind: "report", id: "report", title: "精编报告", content_markdown: "# 报告" }
  const slide = { index: 1, layout: "cover", title: "第一讲", subtitle: "", bullets: [], metrics: [],
    formula_latex: "", visual_kind: "none", visual_code: "", speaker_notes: "" }
  const deck = { ...common, kind: "presentation", id: "deck", title: "课堂演示", slides: [slide], slide_count: 1, theme: "academic" }
  const outline = { ...deck, id: "outline", title: "演示大纲", output_mode: "outline_only", outline_markdown: "# 第一讲" }
  const book = { ...common, kind: "study_book", id: "book", title: "学习书", depth_preset: "standard", status: "active",
    total_chapters: 1, ready_chapters: 1, skipped_chapters: 0, failed_chapters: 0,
    chapters: [{ ...common, id: "ch", chapter_index: 1, title: "核心", goal: "理解", key_concepts: [], status: "ready",
      blocks: [{ id: "b", title: "讲解", block_type: "section", content: { markdown: "复习笔记" } }] }],
    reader_state: { last_chapter_id: "ch", completed_chapters: [], quiz_answers: {}, block_notes: {}, saved_mistakes: [], saved_flashcards: [] },
  }
  const exam = { ...common, kind: "exam_paper", id: "exam", title: "模拟卷" }
  const map = { ...common, kind: "mindmap", id: "map", title: "课程导图", content_markdown: "# 学习\n## 光合作用\n- 光合反应" }
  const feed = [report, deck, outline, book, exam, map]
  const data: Record<string, unknown> = {
    feed, library: { items: feed, total: feed.length, groups: [], folders: [] },
    mindmaps: [map], reports: [report], presentations: [deck, outline], books: [book], "books/book": book,
  }
  const body = (key: string, fmt: string) => fmt === "pdf"
    ? "%PDF-1.7\n% " + key + "\n" + "1 0 obj\n<< >>\nendobj\n%%EOF"
    : "# " + key + "\n\n" + "合成课程导出内容\n".repeat(2000)
  let invalid = ""
  await page.route(baseURL + "/", async route => {
    const response = await route.fetch()
    return route.fulfill({ response, body: (await response.text()).replace("<head>", '<head><meta name="exam-cloud" content="1">') })
  })
  await page.route(baseURL + "/api/v1/auth/refresh", route => route.fulfill({ json: { access_token: "fixture", expires_in: 3600 } }))
  await page.route(baseURL + "/auth/me", route => route.fulfill({ json: {
    name: "owner", profile: "personal", allow_web_search: 0, capabilities: ["learning", "forge", "models"],
  } }))
  await page.route(baseURL + path + "/forge/**", route => {
    const url = new URL(route.request().url())
    const name = url.pathname.split("/forge/")[1]
    if (name in data) return route.fulfill({ json: data[name] })
    if (!name.endsWith("/export") && name !== "exams/exam/pdf") return route.fallback()
    expect(route.request().headers().authorization).toBe("Bearer fixture")
    const fmt = url.searchParams.get("format") ?? "pdf"
    const key = name.split("/")[1]
    return route.fulfill({
      headers: { "content-disposition": "attachment; filename*=UTF-8''" + key + "." + fmt },
      contentType: invalid || (fmt === "md" ? "text/markdown; charset=UTF-8" : "application/pdf"),
      body: invalid ? "<script>throw Error()</script>" : body(key, fmt),
    })
  })
  const save = await open()
  return { save, body, setInvalid: (mime: string) => { invalid = mime } }
}

test("导图插件的两种图片都通过同源 Blob 送入安卓保存桥", async ({page, baseURL}) => {
  const { save } = await forge(page, baseURL!, "课程导图保存")
  await page.locator('[data-forge-feed-id="map"]:visible').first().click()
  for (const fmt of ["svg", "png"] as const) {
    await page.getByTestId("mindmap-export-menu-btn").click()
    await save(page.getByTestId("mindmap-export-" + fmt + "-btn"), fmt, "课程导图 " + fmt, "光合反应")
  }
})

test("成果列表、报告拆分按钮、演示与讲义通过真实下载链路交付文件", async ({ page, baseURL }) => {
  const { save, body, setInvalid } = await forge(page, baseURL!, "导出课程")
  const row = (key: string) => page.locator('[data-forge-feed-id="' + key + '"]:visible').first()
  const item = (name: string) => page.getByRole("menuitem", { name, exact: true })
  const button = (name: string) => page.getByRole("button", { name, exact: true })
  for (const [key, label, fmt] of [
    ["deck", "导出 Markdown 大纲 (.md)", "md"], ["deck", "导出高清 PDF", "pdf"],
    ["book", "导出全书 Markdown (.md)", "md"], ["book", "导出全书 PDF (.pdf)", "pdf"],
    ["report", "下载 Markdown", "md"], ["report", "下载 PDF", "pdf"], ["exam", "下载学生卷 PDF", "pdf"],
  ] as const) {
    await row(key).click({ button: "right" })
    await expect(item("属性")).not.toHaveAttribute("data-exam-export")
    await save(item(label), fmt, "列表 " + label, body(key, fmt))
  }
  await row("report").click()
  const primary = page.locator(".sn-split-btn-primary:visible")
  await save(primary, "pdf", "报告主按钮", body("report", "pdf"))
  for (const fmt of ["md", "pdf"] as const) {
    const caret = button("选择报告导出格式")
    await expect(caret).not.toHaveAttribute("data-exam-export")
    await caret.click()
    await save(item(fmt === "pdf" ? "下载出版级 PDF" : "下载 Markdown 源码"), fmt, "报告菜单 " + fmt, body("report", fmt))
  }
  for (const invalid of ["text/html; charset=utf-8", "application/x-unknown"]) {
    setInvalid(invalid)
    await save(primary, "pdf", "伪装 PDF " + invalid, null)
  }
  setInvalid("")
  await row("book").click()
  await page.getByTestId("book-tools-toggle-btn").click()
  await save(page.getByTestId("book-export-md-btn"), "md", "学习书", body("book", "md"))
  await page.getByTestId("book-export-pdf-btn").click()
  const dialog = page.getByRole("dialog", { name: "导出讲义" })
  await expect(dialog.getByText("预览排版")).not.toHaveAttribute("data-exam-export")
  await save(dialog.getByRole("button", { name: "下载 PDF" }), "pdf", "讲义", body("book", "pdf"))
  await button("关闭讲义").click()
  await row("outline").click()
  await save(page.getByTestId("ppt-outline-export-md-btn"), "md", "演示大纲", body("outline", "md"))
  await row("deck").click()
  await expect(primary).not.toHaveAttribute("data-exam-export")
  for (const fmt of ["pdf", "md"] as const) {
    await button("选择 PPT 导出格式").click()
    await expect(item("一键复制完整 Markdown 大纲")).not.toHaveAttribute("data-exam-export")
    await save(page.getByRole("menuitem", { name: fmt === "pdf" ? /高清 16:9 PDF/ : /导出深度 Markdown/ }),
      fmt, "演示菜单 " + fmt, body("deck", fmt))
  }
})

test.describe("手机触控", () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } })
  test("阅读工具内嵌的报告导出菜单", async ({ page, baseURL }, info) => {
    const { save, body } = await forge(page, baseURL!, "窄屏导出课程")
    await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "Forge", exact: true }).tap()
    await page.locator('[data-forge-feed-id="report"]:visible').first().tap()
    await page.getByRole("button", { name: "阅读工具", exact: true }).tap()
    await page.getByRole("button", { name: "选择报告导出格式" }).tap()
    const dialog = page.getByRole("dialog", { name: "选择报告导出格式" })
    await expect(dialog).toBeVisible()
    await page.screenshot({ path: info.outputPath("phone-menu.png"), animations: "disabled" })
    await save(dialog.getByRole("menuitem", { name: "下载 Markdown 源码" }), "md", "窄屏报告菜单", body("report", "md"))
  })
})

test("对话图解 SVG 和概念图谱 PNG/SVG 从实际画布导出", async ({ page, baseURL }) => {
  const { path, post, open } = await course(page, baseURL!, "图谱课程")
  await post(path + "/concept-graph/nodes", "光合反应")
  const chat = await post(path + "/conversations", "图解会话")
  await page.route(baseURL + path + "/conversations/" + chat.id + "/messages", route => route.fulfill({
    json: [{ id: "diagram", conversation_id: chat.id, position: 1, role: "assistant", status: "complete",
      created_at: new Date().toISOString(), content_json: {
        schema_version: 3, mode: "mixed", provider: "responses", citations: [],
        blocks: [{ kind: "diagram", diagram_type: "flowchart", title: "图解", data_origin: "course", direction: "LR",
          nodes: [{ id: "a", label: "光照" }, { id: "b", label: "合成" }], edges: [{ from_id: "a", to_id: "b" }] }],
      } }],
  }))
  const save = await open()
  await page.getByRole("tab", { name: /^对话/ }).first().click()
  await page.locator('[data-conversation-row-id="' + chat.id + '"]').click()
  await save(page.getByRole("button", { name: "导出 SVG" }), "svg", "对话图解", "光照")
  await page.locator('[data-studio-item-id="course-memories"]').click()
  await page.getByTestId("v25-tab-graph").click()
  for (const fmt of ["svg", "png"] as const) {
    await page.getByTestId("kg-export-btn").click()
    await save(page.getByTestId("kg-export-" + fmt), fmt, "概念图谱 " + fmt, "光合反应")
  }
})
