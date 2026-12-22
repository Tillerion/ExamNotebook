import { expect, test, type Page } from "@playwright/test"
import { readFileSync } from "node:fs"
import { join } from "node:path"

test.use({ serviceWorkers: "block", viewport: {width:1440,height:900}, launchOptions:{args:[
  "--disable-background-networking", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
]}})
const button = (page:Page,name:string) => page.getByRole("button",{name,exact:true})
const shot = (page:Page,name:string) => page.screenshot({
  path:join(process.env.READER_EVIDENCE || test.info().outputDir,name+".png"),animations:"disabled",
})

test("受管桌面同步目录，失败重试并即时替换预热的对话和 Forge 选项",async({page,baseURL,request})=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:"目录测试"}})).json()
  await request.post("/api/v1/notebooks/"+id+"/conversations",{headers,data:{title:"同步前"}})
  await page.addInitScript(()=>{
    const sent:string[]=[]
    Object.assign(window,{
      sent,__examHost:{id:"c".repeat(32),online:true,url:location.origin+"/",codex:true},
      chrome:{...Reflect.get(window,"chrome"),webview:{postMessage:(s:string)=>sent.push(s.slice(33))}},
    })
  })
  let fresh=false
  const reads:string[]=[]
  await page.route("**/*",async route=>{
    const url=new URL(route.request().url()), path=url.pathname
    if(url.origin!==baseURL)return route.abort()
    if(path==="/")return route.fulfill({contentType:"text/html",body:readFileSync("dist/index.html","utf8")
      .replace("<head>",'<head><meta name="exam-cloud" content="1"><meta name="exam-profile" content="personal">')})
    if(path==="/api/v1/auth/refresh")return route.fulfill({json:{access_token:"fixture",expires_in:3600}})
    if(path==="/auth/me")return route.fulfill({json:{name:"owner",profile:"personal",capabilities:["learning","forge","models"]}})
    if(path.endsWith("/knowledge/provider"))return route.fulfill({json:{responses_available:true,default_provider:"responses"}})
    if(path.endsWith("/models")){
      reads.push(path+url.search)
      const models=["fixture-old",...(fresh?["fixture-new"]:[])].map(slug=>({
        slug,key:"codex_siwc:"+slug,model_id:slug,display_name:slug,provider_kind:"codex_siwc",
        provider_name:"Codex",reasoning_efforts:[],is_default:slug==="fixture-old",
      }))
      return route.fulfill({json:{available:true,status:"ready",codex_status:"ready",models,
        default_model:models[0].slug,default_key:models[0].key}})
    }
    if(path.startsWith("/api/") && !path.includes("check-update")){
      const response=await request.fetch(url.href,{headers,method:route.request().method(),
        data:route.request().postData()??undefined,maxRedirects:0})
      return route.fulfill({response})
    }
    return route.continue()
  })
  await page.goto("/")
  await button(page,"切换课程").click()
  await page.getByRole("button",{name:/目录测试/}).click()
  await page.getByRole("tab",{name:/^对话/}).click()
  await page.getByTestId("left-conversations-drawer").getByRole("button",{name:/同步前/}).click()
  const chat=page.getByTestId("composer-model-trigger")
  await expect(chat).toContainText("fixture-old")
  const exam=page.locator('[data-studio-item-id="exam-paper"]')
  await exam.click()
  const forge=page.getByTestId("forge-model-trigger")
  await expect(forge).toContainText("fixture-old")
  await button(page,"设置").click()
  await page.getByRole("tab",{name:"帮助与版本"}).click()
  await button(page,"打开工作区与账号").click()
  const answer=async(index:number,action:string,result:string)=>{
    await expect.poll(()=>page.evaluate(()=>Reflect.get(window,"sent").length)).toBe(index+1)
    const command=await page.evaluate(i=>Reflect.get(window,"sent")[i],index)
    expect(command.split(":")[0]).toBe(action)
    await page.evaluate(detail=>window.dispatchEvent(new CustomEvent("exam-directory",{detail})),command+":"+result)
    return command.split(":")[1]
  }
  await button(page,"同步 Codex 模型").click()
  await expect(button(page,"正在同步 Codex 模型…")).toBeDisabled()
  await answer(0,"catalog","error")
  await button(page,"重试同步 Codex 模型").click()
  fresh=true
  reads.length=0
  const stale=await answer(1,"catalog","ok")
  expect(await answer(2,"verify","error")).toBe(stale)
  await expect(page.getByText("已更新对话和 Forge 的模型列表。")).toHaveCount(0)
  await button(page,"重试同步 Codex 模型").click()
  reads.length=0
  const ticket=await answer(3,"catalog","ok")
  expect(ticket).not.toBe(stale)
  expect(await answer(4,"verify","ok")).toBe(ticket)
  await expect(page.getByText("已更新对话和 Forge 的模型列表。")).toBeVisible()
  expect(reads.sort()).toEqual(["/api/v1/forge/models","/api/v1/knowledge/models"])
  await shot(page,"catalog-success")
  await button(page,"关闭设置").click()
  await forge.click()
  await expect(page.getByTestId("forge-model-popover")).toContainText("fixture-new")
  await page.keyboard.press("Escape")
  await page.getByRole("tab",{name:/^对话/}).first().click()
  await page.getByTestId("left-conversations-drawer").getByRole("button",{name:/同步前/}).click()
  await chat.click()
  const subscription=page.getByRole("combobox",{name:"选择订阅模型"})
  await expect(subscription).toContainText("fixture-old")
  await subscription.click()
  await expect(page.getByRole("option",{name:/fixture-new/})).toBeVisible()
  await shot(page,"chat-options")
  expect(reads.every(p=>!p.includes("?"))).toBeTruthy()
})

test("首次配置、保存再测试、重试和可选入口",async({page,baseURL})=>{
  const log:string[]=[]
  const external:string[]=[]
  const marker="synthetic-only-do-not-echo"
  let ok=false
  await page.route("**/*",async route=>{
    const req=route.request(), url=new URL(req.url())
    if(url.origin!==baseURL){external.push(url.origin);return route.abort()}
    if(url.pathname==="/")return route.fulfill({contentType:"text/html; charset=utf-8",body:readFileSync("dist/index.html","utf8")})
    if(url.pathname==="/api/v1/providers"){
      if(req.method()==="POST"){
        log.push("create")
        return route.continue()
      }
      const res=await route.fetch()
      return route.fulfill({json:{...await res.json(),local_clis:[
        {preset_id:"claude_cli",name:"Ready CLI",detected:true},
        {preset_id:"gemini_cli",name:"Absent CLI",detected:false},
      ]}})
    }
    if(url.pathname.endsWith("/test")){
      log.push("probe")
      return route.fulfill({json:{ok,model_count:0,latency_ms:3,message:marker,models:[]}})
    }
    if(url.pathname.includes("/codex/"))return route.fulfill({json:{authorized:false,status:"idle"}})
    return route.continue()
  })
  await page.goto("/")
  await button(page,"开始引导").click()
  const guide=page.getByRole("dialog",{name:"欢迎向导"})
  await guide.getByText("开始设置",{exact:true}).click()
  await guide.getByText("下一步",{exact:true}).click()
  await expect(guide).toContainText("Ollama")
  await shot(page,"guide")
  await button(page,"填写 API Key").click()
  const form=page.getByTestId("add-provider-form")
  await expect(form.locator(".is-selected")).toContainText("DeepSeek")
  await form.locator('input[type=password]').fill(marker)
  await form.getByText("保存并测试连接").click()
  const result=page.locator(".sn-v2-test-res")
  await expect(result).toContainText("已保存。连接失败")
  await expect(result).toHaveClass(/is-err/)
  await expect(page.locator("body")).not.toContainText(marker)
  await shot(page,"failed-probe")
  ok=true
  await button(page,"测试连接").click()
  await expect(result).toContainText("连接成功")
  await expect(result).toHaveClass(/is-ok/)
  await shot(page,"retry")
  await page.getByTestId("add-api-provider-btn").click()
  await form.getByRole("button",{name:/Ollama/}).click()
  await form.getByText("保存并测试连接").click()
  await expect(result).toContainText("已保存。连接成功")
  expect(log).toEqual(["create","probe","probe","create","probe"])
  await button(page,"返回向导").click()
  await expect(guide).toContainText("对话默认 deepseek-chat")
  await shot(page,"bound")
  await button(page,"其他方式 · Codex 订阅与本机 CLI").click()
  await expect(page.getByText("Ready CLI")).toBeVisible()
  await expect(page.getByText("Absent CLI")).not.toBeVisible()
  await shot(page,"cli")
  await page.getByText(/未安装的 CLI/).click()
  await expect(page.getByText("Absent CLI")).toBeVisible()
  await button(page,"返回向导").click()
  await guide.getByText("可选 · 联网搜索").click()
  await button(page,"默认模型 → 联网搜索").click()
  await expect(page.locator('[data-slot="web_search"]')).toBeInViewport()
  await shot(page,"search")
  await button(page,"返回向导").click()
  await button(page,"关闭向导").click()
  await expect(page.getByText("默认对话 · deepseek-chat")).toBeVisible()
  await page.goto("about:blank")
  await page.unrouteAll({behavior:"wait"})
  expect(external).toEqual([])
})

for (const mode of ["local","light","dark"]) test("个人联网引导与本地二维码 "+mode,async({page,baseURL})=>{
  // Resolve every synthetic HTTPS request in Playwright. No DNS, TLS exception,
  // real tailnet, credentials or connection to the desktop gateway are needed.
  const online=mode!=="local"
  const origin=online?"https://laptop.fixture.ts.net:8443":baseURL!
  const outside:string[]=[]
  await page.addInitScript(({online,mode})=>{
    Object.assign(window,{
      __examHost:{id:"b".repeat(32),online,url:online?location.origin+"/":"",tray:true},
      chrome:{...Reflect.get(window,"chrome"),webview:{postMessage:()=>{}}},
    })
    if(online)localStorage.setItem("exam:"+JSON.stringify([location.origin,"owner"])+":examnotebook.workspace.prefs.v1",
      JSON.stringify({themeMode:mode}))
  },{online,mode})
  await page.route("**/*",async route=>{
    const url=new URL(route.request().url())
    if(url.origin!==origin){outside.push(url.origin);return route.abort()}
    const path=url.pathname
    if(path==="/"){
      const html=readFileSync("dist/index.html","utf8")
      return route.fulfill({contentType:"text/html; charset=utf-8",body:online?html.replace("<head>",
        '<head><meta name="exam-cloud" content="1"><meta name="exam-profile" content="personal">'):html})
    }
    if(path==="/api/v1/auth/refresh")return route.fulfill({json:{access_token:"fixture",expires_in:3600}})
    if(path==="/auth/me")return route.fulfill({json:{name:"owner",profile:"personal",capabilities:["learning","forge"]}})
    if(path.startsWith("/assets/")||path.startsWith("/fonts/")||path.startsWith("/icons/"))
      return route.fulfill({path:"dist"+path})
    if(path.startsWith("/api/v1/") && route.request().method()==="GET" && !path.includes("check-update")){
      const response=await page.request.get(baseURL+path+url.search,{maxRedirects:0})
      return route.fulfill({response})
    }
    return route.fulfill({status:404})
  })
  await page.goto(origin)
  await button(page,"设置").click()
  await page.getByRole("tab",{name:"帮助与版本"}).click()
  await button(page,"打开工作区与账号").click()
  const card=page.locator(".sn-host-card")
  const qr=card.getByRole("img",{name:"手机连接二维码"})
  await expect(card.getByText(/四步设置与排错/)).toBeVisible()
  if(!online){
    await card.locator("summary").click()
    await expect(card.locator("li")).toHaveCount(4)
    await expect(qr).toHaveCount(0)
    await shot(page,"preflight")
  }else{
    await expect(page.locator("html")).toHaveAttribute("data-theme",mode)
    await expect(qr).toBeVisible()
    await expect(card).toContainText(origin+"/")
    await qr.scrollIntoViewIfNeeded()
    await shot(page,"host-"+mode)
    await qr.screenshot({path:join(process.env.READER_EVIDENCE||test.info().outputDir,"qr-"+mode+".png")})
  }
  await page.goto("about:blank")
  await page.unrouteAll({behavior:"wait"})
  expect(outside).toEqual([])
})
