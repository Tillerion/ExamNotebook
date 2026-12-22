// Invoked only by the isolated pytest fixture. Nothing is read from the user's browser.
import {chromium, expect} from "@playwright/test"
import {readFileSync} from "node:fs"
const {gateway,local,pw,artifacts,phase,source,title,composer} = JSON.parse(readFileSync(0,"utf8"))
const browser = await chromium.launch()
const context = await browser.newContext({viewport:{width:1360,height:860}})
context.setDefaultTimeout(5500)
const page = await context.newPage()
const button=(p,name)=>p.getByRole("button",{name,exact:true})
const shot=(name,p=page)=>p.screenshot({path:artifacts+"/"+name+".png"})
let writes = 0, cross = 0
await context.route("**/*",route=>{
  const r=route.request(), url=new URL(r.url())
  if (url.origin!==gateway && r.headers().authorization) cross++
  if (url.origin===local && url.pathname.startsWith("/api/") && !["GET","HEAD","OPTIONS"].includes(r.method())) writes++
  if (![local,gateway].includes(url.origin)) return route.abort()
  return route.continue()
})
async function login(p,user) {
  if(phase.startsWith("personal") && new URL(p.url()).origin===gateway) await expect(p.getByLabel("账号",{exact:true})).toHaveCount(0)
  else await p.getByLabel("账号",{exact:true}).fill(user)
  await p.getByLabel("密码",{exact:true}).fill(pw[user])
  await button(p,"登录").click()
  await button(p,"设置").waitFor()
}
async function settings(p){
  await button(p,"设置").click()
  await p.getByText("工作区与账号",{exact:true}).first().click()
  await p.getByLabel("网关地址").waitFor()
  await expect(p.locator(".sn-host-card")).toHaveCount(0)
}
async function notes(p) {
  await button(p,"笔记").click()
  return p.getByLabel("标题",{exact:true})
}
async function pdfCheck() {
  const errors=[]
  page.on("console",m=>{if (/module script|failed to fetch dynamically|fake worker/i.test(m.text())) errors.push(m.type())})
  page.on("pageerror",()=>errors.push("pageerror"))
  await page.goto(gateway)
  await login(page,"alice")
  await page.getByText("lesson.pdf",{exact:true}).first().click()
  const canvas=page.locator('[data-pdf-page="1"][data-rendered="true"] canvas')
  await canvas.waitFor()
  expect(await canvas.evaluate(el=>{
    const ctx=el.getContext("2d")
    const {data}=ctx.getImageData(0,0,el.width,el.height)
    let green=0, white=0
    for(let i=0;i<data.length;i+=4) {
      if(data[i+3] && data[i+1]-data[i]>30) green++
      if(data[i]>240 && data[i+1]>240 && data[i+2]>240) white++
    }
    return green>1000 && white>1000
  })).toBe(true)
  await shot("pdf")
  expect(errors).toEqual([])
}

async function normalFlow() {
  const start=Date.now(), pending=new Set(), counts={}, denied=[], errors=[]
  let peak=0, requests=0
  const business=r=>new URL(r.url()).pathname.startsWith("/api/v1/") && r.method()!=="OPTIONS"
  page.on("request",r=>{
    if(!business(r)) return
    const path=new URL(r.url()).pathname.slice(7).replace(/[a-f0-9-]{32,}/gi,":id")
    const key=r.method()+" "+path
    counts[key]=(counts[key]||0)+1
    if(/\/(skills|settings\/forge-tools|knowledge\/models)$/.test(path)) denied.push(path)
    pending.add(r)
    peak=Math.max(peak,pending.size)
    requests++
  })
  for (const event of ["requestfinished","requestfailed"]) page.on(event,r=>pending.delete(r))
  page.on("response",r=>{if(business(r.request()) && r.status()>=400) errors.push(r.status())})
  const step=async locator=>{await page.waitForTimeout(800);await locator.click()}
  const choose=async name=>{
    await step(button(page,"切换课程"))
    await step(button(page,name))
  }
  try {
    await page.goto(gateway)
    await login(page,"alice")
    await choose("alice")
    for(let i=1;i<=5;i++) {
      await step(page.getByRole("tab",{name:/^来源/}))
      await step(page.getByText("test.txt",{exact:true}).first())
      await expect(page.locator("body")).toContainText("独立检索内容 alice")
      await step(button(page,"笔记"))
      const title=page.getByLabel("标题",{exact:true})
      await expect(title).toHaveValue(i===1?"shared":"lesson "+(i-1))
      await page.waitForTimeout(800)
      await title.fill("lesson "+i)
      await step(button(page,"保存"))
      await page.getByText("已保存并同步至来源「笔记」文件夹").waitFor()
      await step(page.getByRole("tab",{name:/^对话/}))
      await step(page.locator("[data-conversation-row-id]").first())
      await expect(button(page,"联网检索已禁用")).toBeDisabled()
      if(i===1) {
        await expect(page.getByText("正在加载历史消息…")).toHaveCount(0)
        await expect(page.getByText(/远程工作区暂不支持 Forge/)).toBeVisible()
        await shot("disabled")
      }
      await choose("Biology")
      await expect(page.getByText("test.txt",{exact:true})).toHaveCount(0)
      await choose("alice")
    }
    await step(button(page,"笔记"))
    await expect(page.getByLabel("标题",{exact:true})).toHaveValue("lesson 5")
    expect(Date.now()-start).toBeGreaterThan(25000)
    expect(counts["PATCH /notebooks/:id/notes/:id"]).toBe(5)
    expect(denied).toEqual([])
    expect(errors).toEqual([])
  } finally {
    console.log("flow metrics",JSON.stringify({ms:Date.now()-start,requests,peak,disabled:denied.length,errors,counts}))
  }
}

try {
  if (phase==="strict-search") {
    await page.goto(gateway)
    await login(page,"alice")
    await button(page,"设置").click()
    await page.locator(".sn-settings-nav-btn").filter({hasText:"帮助与版本"}).click()
    await expect(button(page,"检查更新")).toBeDisabled()
    await page.getByLabel("关闭设置").click()
    await page.getByRole("tab",{name:/^对话/}).click()
    await page.locator("[data-conversation-row-id]").first().click()
    await page.getByTestId("composer-web-trigger").click()
    await expect(page.locator(".sn-web-modes button")).toHaveText(["关闭","仅本轮"])
  } else if (phase==="personal-search") {
    await page.goto(gateway)
    await login(page,"alice")
    await button(page,"设置").click()
    await page.locator(".sn-settings-nav-btn").filter({hasText:"帮助与版本"}).click()
    await button(page,"检查更新").click()
    await expect(page.getByText("当前已是最新版本（v1.0.0）")).toBeVisible()
    await shot("help")
    await page.getByLabel("关闭设置").click()
    const openChat=async()=>{
      await page.getByRole("tab",{name:/^对话/}).click()
      await page.locator("[data-conversation-row-id]").first().click()
    }
    let defaults
    page.on("response",res=>{
      if(res.url().endsWith("/composer-defaults") && res.request().method()==="PUT" && res.ok())
        defaults=res.request().postDataJSON()
    })
    await openChat()
    const chat=page.getByRole("region",{name:/^会话：/})
    await chat.getByTestId("composer-sources-trigger").click()
    await page.locator(".sn-composer-sources-popover").getByText("biology.txt",{exact:true}).first().click()
    await page.getByRole("radio",{name:"自由问答"}).click()
    await button(page,"关闭资料选择菜单").click()
    const web=chat.locator(".sn-web-pill")
    if(composer==="responses"){
      await expect(chat.getByTestId("composer-model-trigger")).toContainText("模型不可用")
      await expect.poll(()=>defaults).toMatchObject({mode:"free",provider:"responses"})
      await page.reload()
      await openChat()
      await expect(chat.getByTestId("composer-model-trigger")).toContainText("模型不可用")
      await chat.getByLabel("输入课程问题").fill("Keep subscription")
      await button(chat,"发送").click()
      await expect(chat.getByText("原模型不可用，请重新选择平台和模型后发送。")).toBeVisible()
    } else {
      await web.click()
      await button(page,"常驻开启").click()
      await expect(web).toContainText("常驻")
      await expect(chat.getByTestId("composer-model-trigger")).toHaveText("Gemini 3.5 Flash")
      await expect(chat.getByTestId("composer-model-trigger")).toHaveAttribute("title","Desktop API · fixture-flash")
      await expect.poll(()=>defaults).toMatchObject({mode:"free",provider:"hub"})
      const saved=await page.evaluate(()=>{
        const key=Object.keys(localStorage).find(k=>k.endsWith("examnotebook.convComposerState.v1"))
        return Object.values(JSON.parse(localStorage.getItem(key)||"{}"))
      })
      expect(saved).toContainEqual(expect.objectContaining({mode:"free",provider:"hub",providerId:expect.any(String)}))
      await shot("01_composer_clean_model_and_always_web")
      const restored=page.waitForResponse(r=>r.url().endsWith("/composer-defaults") && r.request().method()==="GET")
      await page.reload()
      await openChat()
      expect(await (await restored).json()).toMatchObject({mode:"free",provider:"hub"})
      await expect(web).toContainText("常驻")
      await expect(chat.getByTestId("composer-model-trigger")).toHaveText("Gemini 3.5 Flash")
      if(composer===null){
        // Pre-fix browsers stored the implicit subscription channel without a model.
        await page.evaluate(()=>{
          const key=Object.keys(localStorage).find(k=>k.endsWith("examnotebook.convComposerState.v1"))
          const states=JSON.parse(localStorage.getItem(key))
          Object.assign(Object.values(states)[0],{provider:"responses",providerId:null,model:null})
          localStorage.setItem(key,JSON.stringify(states))
        })
        await page.reload()
        await openChat()
        await expect(chat.getByTestId("composer-model-trigger")).toHaveText("Gemini 3.5 Flash")
        await expect(web).toContainText("常驻")
      }
      for(const round of [1,2,3]){
        if(round===3){
          await web.click()
          await button(page,"仅本轮").click()
          await page.keyboard.press("Escape")
        }
        await chat.getByLabel("输入课程问题").fill("Photosynthesis "+round)
        const stream=page.waitForResponse(r=>r.request().method()==="POST" && r.headers()["content-type"]?.includes("text/event-stream"))
        await button(chat,"发送").click()
        expect((await stream).ok()).toBeTruthy()
        await expect(chat.getByText("fixture alice",{exact:true})).toHaveCount(round)
        if(round===1 && composer===null) await shot("01_personal_reload_model_and_web_ok")
        if(round===3) await expect(web).not.toContainText("单轮")
      }
    }
  } else if (phase==="personal") {
    const phone = await browser.newPage({viewport:{width:390,height:844},hasTouch:true,isMobile:true})
    phone.setDefaultTimeout(6000)
    await phone.route("**/*", route=>new URL(route.request().url()).origin===gateway ? route.continue():route.abort())
    let puts=0
    const errors=[]
    for(const [client,origin] of [[page,local],[phone,gateway]]){
      client.on("response",r=>{
        const p=new URL(r.url()).pathname
        if (p.endsWith("/desktop-preferences") && r.request().method()==="PUT") puts++
        if(r.status()>=400) {errors.push([p,r.status()]); console.log(p,r.status())}
      })
      await client.goto(origin)
      await login(client,"alice")
      await expect(client.locator(".sn-workspace")).toHaveAttribute("data-theme","light")
      await shot(client===phone?"personal-phone":"personal-pc",client)
    }
    const readModels=client=>client.evaluate(server=>{
      const prefix="exam:"+JSON.stringify([server,"alice"])+":examnotebook."
      return ["globalComposerPref.v1","forge.modelPref.v1"].map(key=>JSON.parse(localStorage.getItem(prefix+key)))
    },gateway)
    // A personal client now keeps device preferences locally. The old cross-device
    // desktop revision/409 flow is intentionally unavailable over the gateway.
    const saveA=async()=>button(page,"切换明暗").click()
    await saveA()
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme","dark")
    await phone.reload()
    await expect(phone.locator(".sn-workspace")).toHaveAttribute("data-theme","light")
    await button(phone,"设置").first().click()
    await expect(phone.getByRole("tab",{name:"模型与厂商"})).toHaveCount(0)
    await phone.locator(".sn-settings-nav-btn").filter({hasText:"外观"}).click()
    await button(phone,"酒红").click()
    await expect(phone.locator(".sn-workspace")).toHaveAttribute("data-accent","wine")
    await expect(page.locator(".sn-workspace")).not.toHaveAttribute("data-accent","wine")
    await shot("personal-appearance",phone)
    await button(phone,"关闭设置").click()
    expect(puts).toBe(0)
    await shot("personal-resolved")
    // Tool ordering is independent from desktop preferences.
    await expect(page.locator(".sn-forge-tool-tile").first()).toContainText("思维导图")
    await phone.locator(".sn-mobile-nav").getByText("Forge",{exact:true}).click()
    for(const [writer,reader,first] of [[phone,page,"quiz"],[page,phone,"mindmap"]]){
      const saved=writer.waitForResponse(r=>r.url().endsWith("/settings/forge-tools") && r.request().method()==="PUT" && r.ok())
      await writer.getByTitle("自定义常用工具").click()
      const dialog=writer.getByRole("dialog",{name:"常用生成工具"})
      await dialog.locator("input:checked").nth(1).press("ArrowUp")
      await button(dialog,"完成").click()
      await saved
      await reader.bringToFront()
      await reader.evaluate(()=>window.dispatchEvent(new Event("focus")))
      await expect(reader.locator(".sn-forge-tool-tile:visible").first()).toHaveAttribute("data-studio-item-id",first)
    }
    await shot("personal-tools",phone)
    await page.getByText("biology.pdf",{exact:true}).first().click()
    await page.locator('[data-pdf-page="1"][data-rendered="true"] canvas').waitFor()
    await shot("personal-pdf")
    await page.getByRole("tab",{name:/^对话/}).click()
    await page.locator("[data-conversation-row-id]").first().click()
    const chat=page.getByRole("region",{name:/^会话：/})
    await expect(button(chat,"联网检索已禁用")).toBeDisabled()
    await chat.getByTestId("composer-sources-trigger").click()
    await page.getByRole("radio",{name:"自由问答"}).click()
    await button(page,"关闭资料选择菜单").click()
    const chooser=page.waitForEvent("filechooser")
    await chat.getByTestId("composer-attach-trigger").click()
    await (await chooser).setFiles({name:"sample.png",mimeType:"image/png",
      buffer:readFileSync(new URL("./public/icons/192.png",import.meta.url))})
    const remove=button(chat,"移除图片 sample.png")
    await remove.waitFor()
    for (const theme of ["dark","light"]) {
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme",theme)
      await expect(chat.locator(".sn-composer-attachment-egress,.sn-composer-temp-counter")).toHaveCount(0)
      await page.screenshot({path:artifacts+"/attachment-"+theme+".png",animations:"disabled"})
      await saveA(200)
    }
    await remove.click()
    await expect(remove).toHaveCount(0)
    const input=chat.getByLabel("输入课程问题")
    await input.fill("stream-fixture")
    await button(chat,"发送").click()
    await expect(chat).toContainText("first-piece")
    await expect(chat).not.toContainText("second-piece",{timeout:250})
    await expect(chat).toContainText("second-piece")
    await expect(input).toHaveValue("")

    await shot("personal-chat")
    await chat.getByTestId("composer-model-trigger").click()
    await page.getByRole("option",{name:/Fixture Second|fixture-second/}).click()
    await expect.poll(async()=>(await readModels(page))[0]?.model).toBe("fixture-second")
    expect((await readModels(phone))[0]?.model).not.toBe("fixture-second")
    await phone.locator(".sn-forge-tool-tile:visible").first().click()
    await phone.locator('[data-testid="forge-model-trigger"]:visible').first().click()
    await phone.getByRole("option",{name:/Fixture Second/}).click()
    await expect.poll(async()=>(await readModels(phone))[1]?.key).toMatch(/:fixture-second$/)
    await shot("personal-model-phone",phone)
    await phone.reload()
    await button(phone,"设置").first().waitFor()
    await expect.poll(async()=>(await readModels(phone))[1]?.key).toMatch(/:fixture-second$/)
    expect((await readModels(page))[1]?.key??"").not.toMatch(/:fixture-second$/)
    expect(puts).toBe(0)
    await button(page,"设置").click()
    await expect(page.getByRole("tab",{name:"模型与厂商"})).toHaveCount(0)
    await expect(page.getByTestId("settings-tab-agents")).toHaveCount(0)
    await shot("personal-search-disabled")
    await button(page,"关闭设置").click()
    await page.locator(".sn-forge-tool-tile").first().click()
    await page.getByTestId("forge-model-trigger").first().click()
    await page.getByRole("option",{name:/Fixture Second/}).click()
    await expect(page.getByTestId("forge-model-trigger").first()).toContainText("Fixture Second")
    await expect(button(page,"生成交互思维导图")).toBeVisible()
    await button(page,"生成交互思维导图").click()
    await button(page,"返回导图").click({timeout:15000})
    await button(page,"导出").click()
    const svg=page.waitForEvent("download")
    await page.getByText("导出 SVG",{exact:true}).click()
    expect(readFileSync(await (await svg).path(),"utf8")).toContain("<svg")
    await shot("personal-map")
    await page.locator(".sn-forge-tool-tile:visible").nth(1).click()
    await button(page,"开始交互测验").click()
    await button(page,"返回当前测验").click({timeout:15000})
    await page.getByText(/香农采样定理/).first().waitFor({timeout:15000})
    await shot("personal-quiz")
    expect(errors).toEqual([])
    expect(writes+cross).toBe(0)
  }
  else if (phase==="source") {
    await context.grantPermissions(["clipboard-read","clipboard-write"],{origin:gateway})
    await page.goto(gateway)
    await login(page,"alice")
    await page.getByText(title,{exact:true}).nth(1).click()
    await page.getByTestId("html-tab-source").click()
    const editor=page.locator(".sn-html-codemirror-wrap .cm-editor")
    await expect(editor.locator(".cm-content")).toHaveAttribute("contenteditable","false")
    await expect(editor).toContainText("Photosynthesis")
    await expect(page.locator("iframe")).toHaveCount(0)
    await button(page,"复制源码").click()
    expect((await page.evaluate(()=>navigator.clipboard.readText())).replace(/\r\n/g,"\n")).toBe(source)
    const download=page.waitForEvent("download")
    const exported=page.waitForResponse(r=>new URL(r.url()).pathname.endsWith("/export") && r.ok())
    await page.getByTestId("html-export-btn").click()
    const bytes=readFileSync(await (await download).path())
    expect(bytes.toString("utf8")).toContain("Photosynthesis produces oxygen.")
    expect(bytes.equals(await (await exported).body())).toBe(true)
    console.log("source clipboard and export matched",source.length,"characters",bytes.length,"bytes")
    for(const theme of ["dark","light"]){
      if(await page.locator(".sn-workspace").getAttribute("data-theme")!==theme) await button(page,"切换明暗").click()
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme",theme)
      await editor.locator(".cm-content").click()
      await shot("personal-source-"+theme)
      await editor.locator(".cm-line").first().evaluate(line=>{
        const selection=window.getSelection()
        selection.selectAllChildren(line)
        if(!selection.toString()) throw Error("Missing selected HTML text")
      })
      await shot("personal-selection-"+theme)
      const metrics=await editor.evaluate(root=>{
        const style=selector=>getComputedStyle(root.querySelector(selector))
        const luminance=rgb=>rgb.match(/\d+/g).slice(0,3).reduce((v,x,i)=>{
          const c=Number(x)/255
          return v+[0.2126,0.7152,0.0722][i]*(c<=.04045?c/12.92:((c+.055)/1.055)**2.4)
        },.05)
        const ratio=(a,b)=>Math.max(luminance(a)/luminance(b),luminance(b)/luminance(a))
        const ink=style(".cm-content").color, bg=getComputedStyle(root).backgroundColor
        const line=style(".cm-activeLine").backgroundColor
        const selection=getComputedStyle(root.querySelector(".cm-line"),"::selection").backgroundColor
        const colors=[...new Set([...root.querySelectorAll(".cm-line span")].map(node=>getComputedStyle(node).color))]
        const min=Math.min(...[ink,...colors].flatMap(c=>[bg,line,selection].map(b=>ratio(c,b))),
          ratio(style(".cm-lineNumbers").color,style(".cm-gutters").backgroundColor))
        return {ink,bg,line,selection,colors,min}
      })
      console.log("source contrast",theme,JSON.stringify(metrics))
      expect(metrics.min).toBeGreaterThanOrEqual(4.5)
      expect(metrics.colors.length).toBeGreaterThanOrEqual(2)
      expect(metrics.selection).toMatch(/^rgb\(/)
      expect(metrics.line).not.toBe(metrics.bg)
      expect(metrics.selection).not.toBe(metrics.line)
    }
  }
  else if (phase==="pdf") await pdfCheck()
  else if (phase==="flow") await normalFlow()
  else if (phase==="session") {
    await page.goto(gateway)
    const received=page.waitForResponse(r=>r.url().endsWith("/api/v1/auth/login"))
    await login(page,"alice")
    const result=await (await received).json()
    expect(result.access_token).toBeTruthy()
    expect(result.refresh_token).toBeUndefined()
    const cookies=async p=>(await p.context().cookies()).filter(c=>c.name==="__Secure-exam_refresh")
    const [cookie]=await cookies(page)
    expect(cookie).toMatchObject({httpOnly:true,secure:true,sameSite:"Strict",path:"/api/v1/auth"})
    expect(await page.evaluate(()=>[document.cookie,...Object.values(localStorage),...Object.values(sessionStorage)]
      .join(" "))).not.toContain(cookie.value)
    for(const item of ["manifest.webmanifest","icons/app.svg","icons/192.png","icons/512.png"]){
      const r=await context.request.get(gateway+"/"+item)
      expect(r.status()).toBe(200)
      expect(r.headers()["x-content-type-options"]).toBe("nosniff")
      expect(r.headers()["content-type"]).toContain(item.endsWith(".png")?"image/png":item.endsWith(".svg")?"image/svg+xml":"application/manifest+json")
      if(item.endsWith("manifest")) expect(await r.json()).toMatchObject({name:"ExamNotebook",display:"standalone"})
    }
    await context.addInitScript(()=>{
      new MutationObserver(()=>{if(document.querySelector('input[type="password"]'))window.loginShown=true})
        .observe(document,{childList:true,subtree:true})
    })
    const tab=await context.newPage()
    await Promise.all([tab.goto(gateway),page.reload()])
    for(const p of [page,tab]){
      await button(p,"设置").waitFor()
      expect(await p.evaluate(()=>!!window.loginShown)).toBe(false)
    }
    expect((await cookies(page))[0].value===cookie.value).toBe(false)
    await shot("cookie-restored")
    await tab.route("**/api/v1/auth/refresh",r=>r.abort(),{times:1})
    await tab.reload()
    await button(tab,"重试连接").click()
    await button(tab,"设置").waitFor()
    const other=await browser.newPage()
    await other.route("**/*",r=>new URL(r.request().url()).origin===gateway?r.continue():r.abort())
    await other.goto(gateway)
    await login(other,"alice")
    await settings(page)
    await shot("logout-all")
    await button(page,"退出所有设备").click()
    await page.getByLabel("账号",{exact:true}).waitFor()
    expect(await cookies(page)).toEqual([])
    for(const p of [tab,other]){
      await p.reload()
      await p.getByLabel("账号",{exact:true}).waitFor()
    }
    await shot("session-ended",other)
  }
  else if (phase==="edit") {
    await page.goto(gateway)
    await page.getByLabel("账号",{exact:true}).fill("alice")
    await page.getByLabel("密码",{exact:true}).fill("incorrect")
    await button(page,"登录").click()
    await page.getByText(/账号或密码错误/).waitFor()
    await page.reload()
    await page.getByLabel("账号",{exact:true}).waitFor()
    await shot("login")
    let refreshes=0
    page.on("request",req=>{ if(req.url()===gateway+"/api/v1/auth/refresh") refreshes++ })
    const race = "**/api/v1/notebooks*"
    let forced=0
    await page.route(race,async route=>{
      if(forced++<2) return route.fulfill({status:401,json:{}})
      return route.fallback()
    })
    await login(page,"alice")
    await button(page,"笔记").waitFor()
    await page.unroute(race)
    expect(refreshes).toBe(1)
    await shot("workspace")
    await page.getByText("test.txt",{exact:true}).first().click()
    const file=page.waitForEvent("download")
    await page.getByText("下载原件",{exact:true}).first().click()
    expect(readFileSync(await (await file).path(),"utf8")).toContain("独立检索内容 alice")
    await page.getByRole("tab",{name:/^对话/}).click()
    await page.locator("[data-conversation-row-id]").first().click()
    const chat=page.getByRole("region",{name:/^会话：/})
    await expect(button(chat,"联网检索已禁用")).toBeDisabled()
    await chat.getByTestId("composer-sources-trigger").click()
    await page.getByRole("radio",{name:"自由问答"}).click()
    await button(page,"关闭资料选择菜单").click()
    const input=chat.getByLabel("输入课程问题")
    await input.fill("stream-fixture")
    await button(chat,"发送").click()
    await expect(chat).toContainText("first-piece")
    await expect(chat).not.toContainText("second-piece",{timeout:250})
    await expect(chat).toContainText("second-piece")
    await expect(input).toHaveValue("")
    // Drop a committed response. After reopening, the same receipt must replay.
    let firstId, secondId
    await page.route("**/turns",async route=>{
      const id=route.request().headers()["idempotency-key"]
      if(!firstId) {
        firstId=id
        const result=await route.fetch()
        expect(await result.text()).toContain("completed")
        return route.abort()
      }
      secondId=id
      await route.fallback()
    })
    await input.fill("receipt-fixture")
    await button(chat,"发送").click()
    await chat.getByText(/连接中断/).first().waitFor()
    await page.reload()
    await button(page,"设置").waitFor()
    expect(refreshes).toBe(2)
    if (!await input.isVisible()) {
      await page.getByRole("tab",{name:/^对话/}).click()
      await page.locator("[data-conversation-row-id]").first().click()
    }
    await expect(input).toHaveValue("receipt-fixture")
    await chat.getByTestId("composer-sources-trigger").click()
    await page.getByRole("radio",{name:"自由问答"}).click()
    await button(page,"关闭资料选择菜单").click()
    page.once("dialog",d=>d.accept())
    await button(chat,"发送").click()
    await expect(input).toHaveValue("")
    expect(firstId).toBeTruthy()
    expect(secondId).toBe(firstId)
    await page.unroute("**/turns")
    await input.fill("slow-fixture")
    await button(chat,"发送").click()
    await button(chat,"停止").first().waitFor()
    await page.waitForTimeout(400)
    await button(chat,"停止").first().click()
    await expect(button(chat,"停止")).toHaveCount(0)
    await input.fill("")
    await page.getByRole("tab",{name:/^来源/}).click()
    const title=await notes(page)
    await expect(title).toHaveValue("shared")
    const second=await context.newPage()
    await second.goto(gateway)
    await button(second,"设置").waitFor()
    const other=await notes(second)
    await expect(other).toHaveValue("shared")
    for(const action of ["刷新取最新","覆盖最新版本","另存为新笔记"]) {
      if (action === "另存为新笔记") {
        await page.evaluate(()=>window.dispatchEvent(new Event("focus")))
        await expect(title).toHaveValue("B覆盖最新版本")
      }
      await title.fill("A"+action)
      await other.fill("B"+action)
      await button(page,"保存").click()
      await page.getByText("已保存并同步至来源「笔记」文件夹").waitFor()
      await button(second,"保存").click()
      await button(second,"刷新取最新").waitFor()
      await shot("conflict",second)
      if(action==="覆盖最新版本") second.once("dialog",d=>d.accept())
      await button(second,action).click()
      await expect(other).toHaveValue((action==="刷新取最新"?"A":"B")+action+(action==="另存为新笔记"?"（副本）":""))
      await expect(button(second,"保存")).toBeDisabled()
    }
    for(const p of [page,second]) {
      await p.getByText("test.txt",{exact:true}).first().click()
      await p.getByTestId("source-edit-toggle-btn").click()
      const editor=p.locator(".sn-reader-edit-pane .cm-content")
      await editor.press("Control+End")
      await p.keyboard.insertText(p===page?" new-A":" draft-B")
    }
    await page.getByTestId("source-edit-save-btn").click()
    await page.getByText(/已保存至课程副本/).waitFor()
    await second.getByTestId("source-edit-save-btn").click()
    await button(second,"另存副本").waitFor()
    await shot("source-conflict",second)
    await button(second,"另存副本").click()
    await second.getByText("副本-test.txt",{exact:true}).first().waitFor()
    await second.close()
    await settings(page)
    await shot("account")
    await button(page,"退出登录并撤销会话").click()
    await page.getByLabel("账号",{exact:true}).waitFor()
  } else {
    await page.goto(local)
    await settings(page)
    await page.getByLabel("网关地址").fill(gateway)
    await button(page,"切换至远程").click()
    await login(page,"alice")
    const mine=await notes(page)
    const secretsInBrowser=()=>page.evaluate(()=>[
      document.body.innerText, ...Object.values(localStorage), ...Object.values(sessionStorage)
    ].some(s=>/synthetic-(alice|bob)|"access_token"|"refresh_token"/.test(s)))
    expect(await secretsInBrowser()).toBe(false)
    const before = writes
    await mine.fill("Alice-only")
    await context.setOffline(true)
    await button(page,"保存").click()
    await button(page,"保存").waitFor()
    await expect(button(page,"保存")).toBeEnabled()
    await expect(mine).toHaveValue("Alice-only")
    await context.setOffline(false)
    expect(writes).toBe(before)
    await settings(page)
    await button(page,"退出登录并撤销会话").click()
    await button(page,"取消").click()
    await button(page,"退出登录并撤销会话").click()
    // Hold an authenticated response until the next document has mounted.
    let release, captured
    const hold = new Promise(resolve=>{release=resolve})
    const ready = new Promise(resolve=>{captured=resolve})
    await page.route("**/auth/me", async route=>{
      const response=await route.fetch()
      captured()
      await hold
      try { await route.fulfill({response}) } catch { /* the old document was torn down */ }
    },{times:1})
    await page.evaluate(()=>window.dispatchEvent(new Event("focus")))
    await Promise.race([ready, page.waitForTimeout(3000).then(()=>{throw Error("missing session check")})])
    await button(page,"保存草稿并继续").click()
    await login(page,"bob")
    release()
    await expect(await notes(page)).toHaveValue("bob-note")
    expect(await secretsInBrowser()).toBe(false)
    await expect(page.locator("body")).not.toContainText("Alice-only")
    await settings(page)
    await expect(page.getByText("远程 · bob")).toBeVisible()
    await button(page,"退出登录并撤销会话").click()
    await login(page,"alice")
    await expect(await notes(page)).toHaveValue("Alice-only")
    await settings(page)
    await button(page,"切换至本机").click()
    await button(page,"放弃草稿并继续").click()
    await button(page,"设置").waitFor()
    await expect(page.getByText("Local",{exact:true}).first()).toBeVisible()
    await settings(page)
    await page.getByLabel("网关地址").fill(gateway)
    await button(page,"切换至远程").click()
    await login(page,"bob")
    await settings(page)
    const oldSession=await context.newPage()
    await oldSession.goto(gateway)
    await login(oldSession,"bob")
    await page.locator('input[name="current"]').fill(pw.bob)
    await page.locator('input[name="next"]').fill(pw.bob+"-changed")
    await button(page,"修改密码并退出所有设备").click()
    await page.getByText(/密码已修改/).waitFor()
    await oldSession.evaluate(()=>window.dispatchEvent(new Event("focus")))
    await oldSession.getByLabel("账号",{exact:true}).waitFor()
    await oldSession.close()
    for(let i=0;i<9;i++) {
      await page.getByLabel("账号",{exact:true}).fill("unregistered")
      await page.getByLabel("密码",{exact:true}).fill("incorrect")
      const received=page.waitForResponse(r=>r.url().endsWith("/auth/login") && r.request().method()==="POST")
      await button(page,"登录").click()
      if((await received).status()===429) break
    }
    await page.getByText(/登录过于频繁/).waitFor()
  }
  expect(cross).toBe(0)
  console.log("browser checks passed")
} catch(e) {
  console.log((await page.locator("body").innerText()).slice(0,500))
  await shot("failure")
  throw e
} finally {await browser.close()}
