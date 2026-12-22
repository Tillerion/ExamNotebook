import {expect,test} from "@playwright/test"
import {aligned} from "./alignment"
import {gesture} from "./reader-touch"
import {randomUUID} from "node:crypto"
import {seedRows} from "./seed-rows"

test("B 预览临界与旋转",async({page,request,baseURL})=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="分栏测试"
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  await request.post("/api/v1/notebooks/"+id+"/sources",{headers,multipart:{file:{name:"分栏.md",mimeType:"text/markdown",buffer:Buffer.from("# 供给与需求")}}})
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  const root=page.locator(".sn-workspace")
  await expect(root).toHaveAttribute("data-fusion","desktop")
  await page.goto("/?preview=fusion")
  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  await page.getByRole("button",{name:title,exact:true}).click()
  await page.reload()
  for(const width of [1279,1280,1281,768,1024,1180]){
    await page.setViewportSize({width,height:width===768?1024:768})
    await expect(root).toHaveAttribute("data-fusion",width===768?"portrait":"tablet")
    if(width!==768)await expect(page.getByRole("button",{name:"左侧全屏"})).toBeVisible()
  }
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).click()
  await page.goBack()
  await expect(page).toHaveURL(/preview=fusion/)
  await page.goForward()
  await expect(page).toHaveURL(/preview=fusion/)
})

test("B 窄桌面保留独立标签缩放",async({page,request,baseURL},info)=>{
  const title="窄窗讨论"
  await request.post("/api/v1/notebooks",{headers:{Origin:baseURL!,"X-ExamNotebook-Action":"workspace"},data:{title}})
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion","desktop")
  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  await page.getByRole("button",{name:title,exact:true}).click()
  await page.getByRole("button",{name:"新建会话",exact:true}).first().click()
  const input=page.locator(".sn-journal-composer-input:visible").first()
  await input.fill("桌面草稿")
  const chat=page.locator(".sn-journal-thread-only:visible").first()
  await chat.hover()
  const measure=()=>chat.evaluate(el=>{
    const boundary=el.closest(".sn-tab-zoom-boundary")!
    return {zoom:Number(boundary.getAttribute("data-tab-zoom")),gap:boundary.getBoundingClientRect().bottom-el.querySelector(".sn-journal-composer")!.getBoundingClientRect().bottom}
  })
  const before=await measure()
  await page.keyboard.down("Control")
  try{await page.mouse.wheel(0,360)}finally{await page.keyboard.up("Control")}
  await expect.poll(async()=>(await measure()).zoom).toBeLessThan(before.zoom)
  console.log("NARROW",before,await measure())
  await page.screenshot({path:info.outputPath("desktop-zoom.png"),animations:"disabled"})
  await expect(input).toHaveValue("桌面草稿")
})

for(const webview of [false,true]) test.describe(webview?"Android wv 仿真":"手机浏览器",()=>{
  test.use({hasTouch:true,isMobile:true,viewport:{width:390,height:844},
    ...(webview?{userAgent:"Mozilla/5.0 (Linux; Android 14; wv) AppleWebKit/537.36 Version/4.0 Chrome/131 Mobile Safari/537.36"}:{})})
  test("B 对话捏合和键盘",async({page,request,baseURL},info)=>{
    await request.post("/api/v1/notebooks",{headers:{Origin:baseURL!,"X-ExamNotebook-Action":"workspace"},data:{title:"会话"+webview}})
    await page.addInitScript(()=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({readingSize:23})))
    await page.goto("/")
    const input=page.locator(".sn-journal-composer-input:visible").first()
    await input.fill("对话草稿")
    const chat=page.locator(".sn-journal-thread-only:visible").first()
    const area=chat.locator(".sn-journal-messages-wrap")
    const report=()=>chat.evaluate(el=>({
      zoom:el.closest(".sn-tab-zoom-boundary")?.getAttribute("data-tab-zoom"),
      composerGap:document.querySelector(".sn-mobile-nav")!.getBoundingClientRect().top-el.querySelector(".sn-journal-composer")!.getBoundingClientRect().bottom,
      outerScroll:el.closest(".sn-tab-zoom-boundary")!.scrollTop,
      scale:visualViewport!.scale, gap:document.querySelector(".sn-mobile-nav")!.getBoundingClientRect().top-el.getBoundingClientRect().bottom,
      body:document.documentElement.scrollHeight-innerHeight
    }))
    const before=await report()
    await gesture(page,area,"shrink")
    const shrunk=await report()
    expect(shrunk).toEqual(before)
    await gesture(page,area,"pinch")
    const after=await report()
    console.log("PINCH",before,shrunk,after)
    await page.screenshot({path:info.outputPath("pinch.png")})
    expect(after.zoom).toBe(before.zoom)
    expect(after.scale).toBeCloseTo(before.scale)
    expect(Math.abs(after.gap)).toBeLessThan(8)
    expect(Math.abs(after.composerGap)).toBeLessThan(8)
    expect(after.outerScroll).toBe(0)
    expect(after.body).toBeLessThanOrEqual(1)
    await input.focus()
    await page.evaluate(()=>{
      Object.defineProperty(visualViewport,"height",{value:480,configurable:true})
      visualViewport!.dispatchEvent(new Event("resize"))
    })
    const root=page.locator(".sn-workspace")
    await expect(root).toHaveCSS("--sn-study-size","23px")
    await expect(root).toHaveAttribute("data-keyboard-open","")
    await expect.poll(()=>input.evaluate(el=>el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(480)
    await page.evaluate(()=>{
      Reflect.deleteProperty(visualViewport!,"height")
      visualViewport!.dispatchEvent(new Event("resize"))
    })
    await expect(root).not.toHaveAttribute("data-keyboard-open","")
    await page.setViewportSize({width:844,height:390})
    await page.setViewportSize({width:390,height:844})
    await expect(input).toHaveValue("对话草稿")
    await expect.poll(async()=>Math.abs((await report()).gap)).toBeLessThan(8)
  })
})

test.describe("B 图形阅读",()=>{
  test.use({hasTouch:true,isMobile:true,viewport:{width:390,height:844}})
  test("图表和 Mermaid 适配、单指阅读、全屏缩放与返回",async({page,request,baseURL},info)=>{
    const title="图形阅读"
    const {id}=await (await request.post("/api/v1/notebooks",{headers:{Origin:baseURL!,"X-ExamNotebook-Action":"workspace"},data:{title}})).json()
    const cid=randomUUID()
    seedRows(info,"INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",[cid,id,"图表讨论"])
    const chart={title:"价格变化",chartType:"bar",categories:["一月","二月","三月","四月","五月","六月"],series:[{name:"价格",values:[5,6,8,7,11,13]}]}
    const text="分析影响。\n\n".repeat(25)+"~~~mermaid\nflowchart LR\nA[收入增加] --> B[需求曲线右移] --> C[均衡价格提高] --> D[调整市场价格并观察需求]\n~~~\n\n~~~chart\n"+JSON.stringify(chart)+"\n~~~\n\n"+"本月记录。\n\n".repeat(12)
    seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",[randomUUID(),cid,JSON.stringify({text})])
    await page.goto("/")
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await page.getByRole("button",{name:title,exact:true}).tap()
    if(!await page.getByText("分析影响。",{exact:true}).count()){
      await page.getByRole("button",{name:"会话列表",exact:true}).first().tap()
      await page.getByText("图表讨论",{exact:true}).last().tap()
    }
    const input=page.locator(".sn-journal-composer-input:visible").first()
    await input.fill("阅读中")
    await input.blur()
    const thread=page.locator(".sn-journal-messages-wrap:visible").first()
    const top=()=>thread.evaluate(el=>el.scrollTop)
    const cdp=await page.context().newCDPSession(page)
    await thread.evaluate(el=>el.scrollTop=0)
    for(let i=0;i<9;i++){
      await cdp.send("Input.dispatchTouchEvent",{type:i?"touchMove":"touchStart",touchPoints:[{x:180,y:430-i*20,id:1}]})
      await page.waitForTimeout(32)
    }
    await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]})
    await cdp.detach()
    await expect.poll(top).toBeGreaterThan(60)
    await page.waitForTimeout(500)
    for(const diagram of [true,false]){
      const block=thread.locator(diagram?".sn-v4-mermaid":".sn-v4-chart").first()
      await block.evaluate(el=>el.scrollIntoView({block:"center"}))
      const stage=block.locator(diagram?".sn-v4-mermaid-stage":".sn-chart-scroll").first()
      await expect(stage.locator(diagram?"svg":"canvas").first()).toBeVisible()
      await expect.poll(()=>stage.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
      await block.evaluate(el=>el.scrollIntoView({block:"center"}))
      const pos=await top()
      await page.screenshot({path:info.outputPath(diagram?"mermaid.png":"chart.png")})
      await block.getByRole("button",{name:diagram?"放大":"全屏读图",exact:true}).tap()
      const view=page.locator(diagram?".sn-v4-mermaid-lightbox-stage":"dialog.fusion-chart .sn-chart-scroll")
      const picture=view.locator(diagram?".sn-v4-mermaid-lightbox-canvas":"canvas").first()
      await expect(picture).toBeVisible()
      const width=(await picture.boundingBox())!.width
      await gesture(page,view,"pinch")
      await expect.poll(async()=>(await picture.boundingBox())!.width).toBeGreaterThan(width)
      await page.goBack()
      await expect(view).toBeHidden()
      await expect.poll(top).toBe(pos)
      await expect(input).toHaveValue("阅读中")
    }
  })
})

for(const themeMode of ["light","dark"])for(const [width,height] of [[390,844],[1024,768],[1180,800],[1440,900]]){
  test.describe("B "+width+" "+themeMode,()=>{
    test.use({hasTouch:width<1440,viewport:{width,height},reducedMotion:themeMode==="dark"?"reduce":"no-preference"})
    test("导航与工具对齐",async({page,request,baseURL},info)=>{
      const title="经济学 "+width+themeMode
      const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
      const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
      await request.post("/api/v1/notebooks/"+id+"/sources",{headers,multipart:{file:{name:"经济学导论.md",mimeType:"text/markdown",buffer:Buffer.from("# 预算线\n\n价格变化与边际替代率")}}})
      seedRows(info,`INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
        VALUES (?,?,'mindmap',?,?,'{"model":"mock-flash-lite"}',datetime('now'),datetime('now'))`,
        [randomUUID(),id,"消费者选择","# 消费者选择\n## 无差异曲线\n- $MRS_{12}=-\\frac{dQ_2}{dQ_1}=\\frac{MU_1}{MU_2}$\n## 预算约束\n- 价格变化\n- 收入变化"])
      await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),themeMode)
      await page.goto("/")
      const btn=(name:string)=>page.getByRole("button",{name,exact:true}).first()
      const shot=(name:string)=>page.screenshot({path:info.outputPath(name+".png"),animations:"disabled"})
      await btn("切换课程").click()
      await btn(title).click()
      await expect(page.locator("html")).toHaveAttribute("data-theme",themeMode)
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion",width===390?"phone":width===1440?"desktop":"tablet")
      if(width===1440){
        await page.locator('[data-forge-feed-kind="mindmap"]:visible').first().click()
        await expect(page.locator(".smm-node math").first()).toBeVisible()
        await shot("desktop")
        return
      }
      const nav=page.getByRole("navigation",{name:"主导航"})
      if(width!==390){
        await expect(btn("左侧全屏")).toBeVisible()
        await shot("split")
      }else{
        await expect(page.locator(".sn-journal-composer-input:visible").first()).toBeVisible()
        await aligned(page,"底栏",".sn-mobile-nav-btn svg")
        await aligned(page,"对话顶栏",".sn-topbar [aria-label=会话列表],.sn-topbar [aria-label=新建对话]")
        await shot("chat")
      }
      await nav.getByRole("button",{name:"来源",exact:true}).click()
      await expect(page.locator(".sn-sources-row").filter({hasText:"经济学导论.md"})).toBeVisible()
      await aligned(page,"来源",".sn-sources-action-row h2,.sn-sources-upload-btn")
      await nav.getByRole("button",{name:"Forge",exact:true}).click()
      await expect(page.locator(".fusion-title")).toBeVisible()
      await aligned(page,"Forge",".fusion-title h2,.fusion-title button svg,.fusion-title .fusion-add")
      await shot("forge")
      await btn("筛选成果").click()
      await expect(page.locator(".choice-rows button svg:visible")).toHaveCount(2)
      await shot("filter")
      await page.getByRole("dialog",{name:"筛选成果"}).getByText("返回").click()
      await page.locator('[data-forge-feed-kind="mindmap"]:visible').first().click()
      await expect(page.locator(".smm-node math").first()).toBeVisible()
      await aligned(page,"导图阅读栏",".reader-bar > *")
      await expect.poll(()=>page.locator(".smm-node-container").first().evaluate(el=>{
        const box=el.closest(".sn-forge-mindmap-host")!.getBoundingClientRect(),tree=el.getBoundingClientRect()
        return tree.width>0 && tree.left>=box.left-1 && tree.right<=box.right+1 && tree.top>=box.top-1 && tree.bottom<=box.bottom+1
      })).toBe(true)
      await shot("map")
      await btn("阅读工具").click()
      const sheet=page.getByRole("dialog",{name:"阅读操作"})
      await expect(sheet).toBeVisible()
      if(themeMode==="dark")await expect(sheet).toHaveCSS("animation-name","none")
      await shot("sheet")
      expect((await sheet.boundingBox())!.height).toBeLessThan(height*.95)
      if(width===390){
        await page.evaluate(()=>{
          Object.defineProperty(visualViewport,"height",{value:420,configurable:true})
          visualViewport!.dispatchEvent(new Event("resize"))
        })
        await expect.poll(()=>sheet.evaluate(el=>el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(420)
        expect(await sheet.evaluate(el=>el.scrollHeight>el.clientHeight)).toBe(true)
      }
      await page.keyboard.press("Escape")
      await expect(sheet).toBeHidden()
      await expect(page.locator("dialog[open]")).toHaveCount(0)
    })
  })
}

test("B 登录预览和侧栏隔离",async({page,request,baseURL},info)=>{
  await request.post("/api/v1/notebooks",{headers:{Origin:baseURL!,"X-ExamNotebook-Action":"workspace"},data:{title:"工具配置"}})
  let user="alice",loggedIn=false
  await page.addInitScript(()=>{
    const observer=new MutationObserver(()=>{
      if(!document.head)return
      observer.disconnect()
      const meta=document.createElement("meta")
      meta.name="exam-cloud";document.head.append(meta)
    })
    observer.observe(document,{childList:true,subtree:true})
  })
  const token=()=>({access_token:"synthetic-"+user,expires_in:3600})
  await page.route("**/auth/refresh",route=>loggedIn?route.fulfill({json:token()}):route.fulfill({status:204}))
  await page.route("**/auth/login",route=>{loggedIn=true;return route.fulfill({json:token()})})
  await page.route("**/auth/me",route=>route.fulfill({json:{name:user,profile:"personal",allow_web_search:0,capabilities:["learning","forge","models"]}}))
  await page.setViewportSize({width:1281,height:800})
  await page.goto("/?preview=fusion")
  await page.locator('[name="name"]').fill(user)
  await page.locator('[name="password"]').fill("synthetic-password")
  await page.getByRole("button",{name:"登录"}).click()
  const tools=page.locator("[data-rail-tool]")
  await expect(tools).toHaveCount(5)
  await expect(page).toHaveURL(/preview=fusion/)
  const edit=page.getByRole("button",{name:"自定义侧栏"})
  await edit.click()
  const sheet=page.getByRole("dialog",{name:"自定义侧栏"})
  await sheet.getByRole("button",{name:"上移错题本"}).click()
  await sheet.getByLabel("记忆卡",{exact:true}).uncheck()
  await sheet.getByLabel("思维导图",{exact:true}).check()
  await page.screenshot({path:info.outputPath("tools.png")})
  await sheet.getByText("保存",{exact:true}).click()
  await page.reload()
  await expect(tools.first()).toHaveAttribute("data-rail-tool","mistakes")
  await expect(tools.last()).toHaveAttribute("data-rail-tool","mindmap")
  user="bob";await page.reload()
  await expect(tools.first()).toHaveAttribute("data-rail-tool","notes")
  user="alice";await page.reload()
  await expect(tools.first()).toHaveAttribute("data-rail-tool","mistakes")
  await edit.click()
  await sheet.getByText("恢复默认").click()
  await sheet.getByText("保存",{exact:true}).click()
  await expect(tools.first()).toHaveAttribute("data-rail-tool","notes")
})
