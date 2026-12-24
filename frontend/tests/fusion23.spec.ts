import {test,expect} from "@playwright/test"
import {seedRows} from "./seed-rows"
import {gesture} from "./reader-touch"
import {randomUUID} from "node:crypto"
test.use({hasTouch:true,viewport:{width:360,height:800}})
for(const mode of ["instant","mock","mistake_retry"]){
 test("选项起滑 "+mode,async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="回看"+mode
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  seedRows(info,`INSERT INTO forge_quiz_sessions
    (id, notebook_id, title, mode, config_json, questions_json, total_count, created_at, updated_at)
    VALUES (?, ?, ?, ?, '{}', ?, 3, datetime('now'), datetime('now'))`,
    [randomUUID(),id,title,mode,JSON.stringify([0,1,2].map(index=>({
      index,type:"single_choice",stem:"样例"+index,options:["A. 透明","B. 隐藏","C. 涨价","D. 限定"],
      answer:"A",explanation:"比较公开价格。",hint:"",knowledge_point:"信息"})))])
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:title,exact:true}).tap()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).tap()
  await page.locator('[data-forge-feed-kind="quiz"]:visible').first().tap()
  const option=page.locator(".sn-study-option").first()
  const stem=page.locator(".sn-study-stem").first()
  await expect(option).toBeVisible()
  if(mode==="instant"){
    const box=(await option.boundingBox())!
    const cdp=await page.context().newCDPSession(page)
    for(const kind of ["cancel","edge","multi","vertical"]){
      for(let i=0;i<6;i++){
        const x=kind==="edge"?12+i*18:240-i*22
        const y=box.y+box.height/2+(kind==="vertical"?i*28:0)
        const touchPoints=[{x,y,id:1}]
        if(kind==="multi")touchPoints.push({x:x+50,y,id:2})
        await cdp.send("Input.dispatchTouchEvent",{type:i?"touchMove":"touchStart",touchPoints})
        if(kind==="cancel" && i===4)await page.screenshot({path:info.outputPath("drag.png")})
      }
      await cdp.send("Input.dispatchTouchEvent",{type:kind==="cancel"?"touchCancel":"touchEnd",touchPoints:[]})
      await expect(stem).toContainText("样例0")
      await expect(option).toHaveAttribute("aria-pressed","false")
    }
    await cdp.detach()
  }
  await gesture(page,option,"swipe")
  await expect(stem).toContainText("样例1")
  await page.getByRole("button",{name:"上一题"}).tap()
  await expect(option).toHaveAttribute("aria-pressed","false")
  await option.tap()
  if(mode==="mock"){
    await page.getByTestId("quiz-mock-submit-btn").tap()
    await page.getByRole("button",{name:"确认交卷"}).tap()
    await expect(page.locator(".sn-study-stem")).toHaveCount(3)
    await page.getByText("逐题回看",{exact:true}).tap()
    await expect(page.locator(".sn-study-stem")).toHaveCount(1)
  }
  await expect(option).toBeDisabled()
  await page.screenshot({path:info.outputPath("graded.png")})
  await gesture(page,option,"swipe")
  await expect(stem).toContainText("样例1")
  if(mode==="mock"){
    await gesture(page,page.locator(".sn-study-why").first(),"swipe")
    await expect(stem).toContainText("样例2")
    await page.locator(".fusion-answers").tap()
    const sheet=page.getByRole("dialog",{name:"答题卡"})
    await sheet.getByRole("button",{name:/第 1 题/}).tap()
    await expect(stem).toContainText("样例0")
  }
 })
}

for(const count of [9,109,300])test("全图导图 "+count,async({page,request,baseURL},info)=>{
  test.setTimeout(180000)
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="导图"+count
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  for(let j=0;j<3;j++)seedRows(info,`INSERT INTO forge_assets
    (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
    VALUES (?,?,'mindmap',?,?,'{}',datetime('now'),datetime('now'))`,
    [randomUUID(),id,title+j,"# 根节点"+j+"\n"+Array.from({length:count-1},(_,i)=>(i%12===0?"## 分支":"- 要点")+i).join("\n")])
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:title,exact:true}).tap()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).tap()
  const entries=page.locator('[data-forge-feed-kind="mindmap"]:visible')
  const entry=entries.first()
  await expect(entry).toBeVisible()
  const cdp=await page.context().newCDPSession(page)
  await page.evaluate(()=>{
    const w=window as any
    w.tasks=[]
    new PerformanceObserver(l=>w.tasks.push(...l.getEntries())).observe({entryTypes:["longtask"]})
    document.addEventListener("click",()=>{w.start=performance.now()},true)
  })
  for(const run of ["cold","warm","network","cpu"]){
    if(run==="network")await cdp.send("Network.emulateNetworkConditions",{offline:false,latency:180,downloadThroughput:150000,uploadThroughput:100000})
    if(run==="cpu"){
      await cdp.send("Network.emulateNetworkConditions",{offline:false,latency:0,downloadThroughput:-1,uploadThroughput:-1})
      await cdp.send("Emulation.setCPUThrottlingRate",{rate:4})
    }
    await page.evaluate(()=>{
      const w=window as any
      w.start=0;w.result={}
      const frame=()=>{
        if(w.start){
          const elapsed=performance.now()-w.start
          if(document.querySelector(".reader-bar"))w.result.feedback??=elapsed
          if(document.querySelector(".map-opening,.map-wait,.map-loading [aria-busy=true]"))w.result.spinner??=elapsed
          if(document.querySelector(".smm-node-container")?.childElementCount){
            w.result.first??=elapsed
            if(!document.querySelector(".map-loading")){w.result.ready=elapsed;return}
          }
        }
        requestAnimationFrame(frame)
      }
      requestAnimationFrame(frame)
    })
    await entries.nth(run==="network"?1:0).tap()
    await page.waitForFunction(()=>!!(window as any).result.ready)
    const result=await page.evaluate(()=>{
      const w=window as any
      const data=performance.getEntriesByType("resource").filter(e=>e.startTime>w.start && e.name.includes("/mindmaps")) as PerformanceResourceTiming[]
      return {...w.result,nodes:document.querySelector(".smm-node-container")?.childElementCount,
        data:data.map(e=>[e.responseStart-w.start,e.responseEnd-w.start,e.decodedBodySize]),
        longest:Math.max(0,...w.tasks.filter((e:any)=>e.startTime>w.start).map((e:any)=>e.duration))}
    })
    expect(result.nodes).toBe(count)
    if(count>9){
      expect(result.spinner).toBeLessThan(result.ready)
      const bounds=await page.locator(".smm-node-container").first().evaluate(el=>{
        const box=el.closest(".sn-forge-mindmap-host")!.getBoundingClientRect(),tree=el.getBoundingClientRect()
        return [tree.left-box.left,tree.top-box.top,box.right-tree.right,box.bottom-tree.bottom]
      })
      expect(Math.min(...bounds)).toBeGreaterThanOrEqual(-1)
    }
    if(run==="network")expect(result.data.length).toBeGreaterThan(0)
    if(run==="cold")await page.screenshot({path:info.outputPath("map.png")})
    if(count===109 && run==="warm"){
      await expect(page.locator(".map-branches")).toHaveCount(0)
      await expect(page.locator(".smm-node-container")).toContainText("要点1")
      await page.getByRole("button",{name:"阅读工具"}).tap()
      await page.getByTestId("mindmap-export-menu-btn").tap()
      await page.screenshot({path:info.outputPath("export.png")})
      const download=page.waitForEvent("download")
      await page.getByTestId("mindmap-export-svg-btn").tap()
      const file=await download
      const svg=await (await import("node:fs/promises")).readFile(await file.path(),"utf8")
      expect(svg).toContain("要点107")
      await expect(page.locator(".smm-node-container > *")).toHaveCount(count)
      await expect(page.locator(".smm-node-container").first()).toContainText("分支96")
      await expect(page.getByRole("button",{name:"阅读工具"})).toHaveAttribute("aria-expanded","false")
    }
    await page.getByRole("button",{name:"返回列表",exact:true}).tap()
    await expect(entry).toBeVisible()
    const exit=await page.evaluate(()=>performance.now()-(window as any).start)
    console.log("PROFILE",count,run,JSON.stringify({...result,exit}))
  }
})

for(const count of [109,300])test("导图取消与重试 "+count,async({page,request,baseURL},info)=>{
  const title="中断导图"+count
  const {id}=await (await request.post("/api/v1/notebooks",{headers:{Origin:baseURL!,"X-ExamNotebook-Action":"workspace"},data:{title}})).json()
  seedRows(info,`INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
    VALUES (?,?,'mindmap',?,?,'{}',datetime('now'),datetime('now'))`,
    [randomUUID(),id,title,"# 旧图\n## 主分支\n"+Array.from({length:count-2},(_,i)=>"- 旧节点"+i).join("\n")])
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:title,exact:true}).tap()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).tap()
  let resumeEngine!:()=>void
  const engine=new Promise<void>(resolve=>resumeEngine=resolve)
  // Let Chromium own the delayed request so AbortController actually cancels
  // it. A paused Playwright Route is already handled when Chromium aborts it.
  const cdp=await page.context().newCDPSession(page)
  await cdp.send("Network.enable")
  const latency=(ms:number)=>cdp.send("Network.emulateNetworkConditions",{offline:false,latency:ms,downloadThroughput:-1,uploadThroughput:-1})
  await latency(1500)
  await page.route("**/simple-mind-map-*.js",async route=>{await engine;await route.continue()},{times:1})
  const nodes=page.locator(".smm-node-container > *")
  const start=Date.now()
  try{
    const aborted=page.waitForEvent("requestfailed",request=>request.url().includes("/forge/mindmaps?"))
    await page.locator('[data-forge-feed-kind="mindmap"]:visible').first().tap()
    await expect(page.locator(".map-wait[aria-busy=true]")).toBeVisible()
    const dataWait=Date.now()-start
    await page.getByText("取消加载",{exact:true}).tap({timeout:2500})
    expect((await aborted).failure()?.errorText).toContain("ABORTED")
    await latency(0)
    await expect(page.getByText("已取消加载",{exact:false})).toBeVisible()
    await page.getByText("重试",{exact:true}).tap()
    const cancel=page.getByText("取消绘制",{exact:true})
    await expect(cancel).toBeVisible()
    const t=Date.now()
    await cancel.tap()
    await expect(page.getByText("已取消绘制")).toBeVisible()
    console.log("CANCEL",count,{dataWait,cancel:Date.now()-t})
    resumeEngine()
    await page.waitForLoadState("networkidle")
    await expect(nodes).toHaveCount(0)
    await page.getByText("重新绘制",{exact:true}).tap()
    await expect(nodes).toHaveCount(count)
    await expect(page.locator(".map-loading")).toHaveCount(0)
  }finally{resumeEngine();await cdp.detach()}
})

test("长对话40轮与多组阅读",async({page,request,baseURL},info)=>{
  test.setTimeout(70000)
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="长对话"
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const cid=randomUUID()
  seedRows(info,"INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",[cid,id,"四十轮回顾"])
  const chart={title:"分组对照",chartType:"bar",categories:["第一组","第二组","第三组","第四组","第五组"],yUnit:"元",series:["甲","乙","丙","丁"].map((name,i)=>({name,values:[1,2,3,4,5].map(v=>v*10+i)}))}
  const wide="| 说明列包含很长很长很长的文字 | 第一列 | 第二列 | 第三列 | 第四列 |\n|---|---|---|---|---|\n| 关系模式详细说明 | 11 | 22 | 33 | 44 |"
  const payload=Array.from({length:80},(_,i)=>[randomUUID(),cid,i+1,i%2?"assistant":"user",
    JSON.stringify({text:"记录"+(i+1)+(i%2?"\n\n"+("**关系模式** 与候选码。\n\n").repeat(14):"")+(i===79?"~~~js\nconst message = '"+ "宽代码".repeat(60)+"'\n~~~\n\n"+wide+"\n\n~~~chart\n"+JSON.stringify(chart)+"\n~~~":"")})])
  seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES "+payload.map(()=>"(?,?,?,?,?,datetime('now'))").join(","),payload.flat())
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:title,exact:true}).tap()
  const messages=page.locator(".sn-journal-messages:visible").first()
  if(!await page.getByText("记录80",{exact:true}).count()){
    await page.getByRole("button",{name:"会话列表",exact:true}).first().tap()
    await page.getByText("四十轮回顾",{exact:true}).last().tap()
  }
  await expect(messages).toContainText("记录80",{timeout:15000})
  await expect(messages).toContainText("记录1")
  const deferred=messages.locator("[data-history-preview]")
  await expect.poll(()=>deferred.count()).toBeGreaterThan(0)
  console.log("CHAT40",await page.evaluate(()=>JSON.stringify({t:performance.now(),messages:document.querySelectorAll(".sn-journal-message").length,data:performance.getEntriesByType("resource").filter(e=>e.name.includes("/messages")).map(e=>[e.startTime,(e as PerformanceResourceTiming).responseEnd])})))
  const table=messages.locator("table").last()
  const input=page.locator(".sn-journal-composer-input:visible").first()
  await input.fill("保留草稿")
  await input.blur()
  for(const name of ["代码","表格"]){
    const open=messages.getByRole("button",{name:"全屏查看"+name}).last()
    await open.evaluate(el=>el.scrollIntoView({block:"center"}))
    const scroller=messages.locator(name==="代码"?".sn-code-block-pre":".sn-markdown-table-scroll").last()
    await expect.poll(()=>scroller.evaluate(el=>{el.scrollLeft=60;return el.scrollLeft})).toBeGreaterThan(0)
    const position=()=>scroller.evaluate(el=>[el.scrollLeft,el.closest(".sn-journal-messages-wrap")!.scrollTop])
    const before=await position()
    await open.tap()
    const dialog=page.getByRole("dialog",{name:"查看"+name})
    await expect(dialog).toBeVisible()
    await expect(dialog).toHaveCSS("height","800px")
    await dialog.getByRole("button",{name:"放大"}).tap()
    await expect(dialog.getByRole("button",{name:"复位"})).toHaveText("125%")
    await page.screenshot({path:info.outputPath(name+".png")})
    await page.goBack()
    await expect(dialog).toBeHidden()
    await expect(input).toHaveValue("保留草稿")
    await expect.poll(position).toEqual(before)
  }
  await table.scrollIntoViewIfNeeded()
  await expect(table.locator("th").first()).not.toHaveCSS("position","sticky")
  await messages.getByRole("button",{name:"全屏查看表格"}).last().tap()
  const viewer=page.getByRole("dialog",{name:"查看表格"})
  await viewer.getByRole("button",{name:"放大"}).tap()
  await expect(viewer.getByRole("button",{name:"复位"})).toHaveText("125%")
  await page.screenshot({path:info.outputPath("table.png")})
  await viewer.getByRole("button",{name:"关闭"}).tap()
  await messages.getByText("逐行查看").last().tap()
  await expect(table.locator("td").last()).toHaveAttribute("data-column","第四列")
  await page.screenshot({path:info.outputPath("rows.png")})
  await messages.getByText("查看原表").last().tap()
  const pager=messages.locator(".chart-pages").last()
  await pager.scrollIntoViewIfNeeded()
  for(let i=0;i<6 && await pager.getByText("下一组").isEnabled();i++)await pager.getByText("下一组").tap()
  await expect(messages.getByText(/第五组 · 甲 50元/).last()).toBeVisible()
  await pager.evaluate(el=>el.scrollIntoView({block:"center"}))
  await expect(pager).toBeInViewport()
  const jump=page.locator(".sn-scroll-bottom-btn:visible").first()
  await expect(jump).toBeVisible()
  const viewport=(await page.locator(".sn-journal-messages-wrap:visible").first().boundingBox())!
  const jumpBox=(await jump.boundingBox())!
  expect(jumpBox.y+jumpBox.height).toBeLessThanOrEqual(viewport.y+viewport.height+1)
  expect(jumpBox.y).toBeGreaterThanOrEqual(viewport.y+viewport.height-80)
  await page.screenshot({path:info.outputPath("group.png")})
  const item=deferred.first()
  const first=await item.evaluate(el=>{
    const li=el.closest("li")!
    li.setAttribute("data-history-test","target")
    return el.textContent!.split("\n")[0]
  })
  const target=messages.locator("[data-history-test=target]")
  await target.evaluate(el=>el.scrollIntoView({block:"center"}))
  await expect(target.locator("strong").first()).toContainText("关系模式")
  await expect(target).toContainText(first)
  await expect(target).toBeInViewport()
  await expect(messages).toContainText("记录80")
})

for(const width of ["standard","wide","full"])test("平板展开实宽 "+width,async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="展开"+width
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  await request.post("/api/v1/notebooks/"+id+"/sources",{headers,multipart:{file:{name:"阅读.md",mimeType:"text/markdown",buffer:Buffer.from("# 关系模型\n\n"+"关系模式与范式。".repeat(80))}}})
  await page.addInitScript(width=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({readingWidth:width})),width)
  await page.setViewportSize({width:1440,height:900})
  await page.goto("/")
  const btn=(name:string)=>page.getByRole("button",{name,exact:true}).first()
  await btn("切换课程").tap()
  await btn(title).tap()
  await page.locator(".sn-mobile-nav").getByRole("button",{name:"来源",exact:true}).tap()
  await page.locator(".sn-sources-row").filter({hasText:"阅读.md"}).tap()
  await btn("左侧全屏").tap()
  const source=page.locator(".sn-reader-markdown:visible").first()
  await expect(source).toBeVisible()
  await page.screenshot({path:info.outputPath("source.png")})
  const md=(await source.boundingBox())!.width
  await btn("还原分栏").tap()
  await btn("右侧全屏").tap()
  const composer=page.locator(".sn-composer-shell:visible").first()
  await expect(composer).toBeVisible()
  const chat=(await composer.boundingBox())!.width
  console.log("WIDTH",width,md,chat)
  await page.screenshot({path:info.outputPath("chat.png")})
  expect(md).toBeGreaterThan(width==="full"?1120:width==="wide"?820:420)
  expect(chat).toBeGreaterThan(width==="full"?1080:width==="wide"?780:420)
  expect(md).toBeLessThanOrEqual(width==="standard"?820:width==="wide"?1120:1440)
  expect(chat).toBeLessThanOrEqual(width==="standard"?780:width==="wide"?1080:1440)
  if(width==="standard"){
    await btn("还原分栏").tap()
    await btn("设置").tap()
    await page.getByRole("tab",{name:/外观/}).first().tap()
    await btn("单内容全屏").tap()
    await btn("关闭设置").tap()
    await expect(btn("左侧全屏")).toHaveCount(0)
    await btn("设置").tap()
    await page.getByRole("tab",{name:/外观/}).first().tap()
    await btn("优先双栏").tap()
    await expect(btn("优先双栏")).toHaveAttribute("aria-pressed","true")
    expect((await btn("优先双栏").boundingBox())!.height).toBeGreaterThanOrEqual(52)
    await page.screenshot({path:info.outputPath("layout.png")})
    await btn("关闭设置").tap()
    await page.setViewportSize({width:960,height:1200})
    await expect(btn("左侧全屏")).toBeVisible()
    await page.setViewportSize({width:639,height:1200})
    await expect(btn("左侧全屏")).toHaveCount(0)
    expect(await page.evaluate(()=>localStorage.getItem("fusion-tablet-layout"))).toBe("dual")
  }
})

test("单一大分支冷弱网、排版退出与全图导出",async({page,request,baseURL},info)=>{
  test.setTimeout(120000)
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="大分支复验"
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  seedRows(info,`INSERT INTO forge_assets
    (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
    VALUES (?,?,'mindmap',?,?,'{}',datetime('now'),datetime('now'))`,
    [randomUUID(),id,title,"# 根节点\n## 单一分支\n"+Array.from({length:298},(_,i)=>"- 单项"+i).join("\n")])
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:title,exact:true}).tap()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).tap()
  const entry=page.locator('[data-forge-feed-kind="mindmap"]:visible').first()
  await expect(entry).toBeVisible()
  const cdp=await page.context().newCDPSession(page)
  await cdp.send("Network.enable")
  await cdp.send("Network.setCacheDisabled",{cacheDisabled:true})
  await cdp.send("Network.emulateNetworkConditions",{offline:false,latency:180,downloadThroughput:450000,uploadThroughput:100000})
  const start=await page.evaluate(()=>performance.now())
  await entry.tap()
  const nodes=page.locator(".smm-node-container").first()
  await expect(nodes).toContainText("单一分支",{timeout:40000})
  const timing=await page.evaluate(start=>({all:performance.now()-start,requests:(performance.getEntriesByType("resource") as PerformanceResourceTiming[]).filter(e=>e.startTime>start&&/mindmaps|simple-mind-map/.test(e.name)).map(e=>[e.name.includes("mindmaps")?"data":"engine",e.responseStart-start,e.responseEnd-start,e.transferSize])}),start)
  console.log("SINGLE",JSON.stringify(timing))
  expect(timing.requests.some(e=>e[0]==="data"&&Number(e[3])>0)).toBe(true)
  await cdp.send("Network.emulateNetworkConditions",{offline:false,latency:0,downloadThroughput:-1,uploadThroughput:-1})
  await page.screenshot({path:info.outputPath("single.png")})
  await expect(nodes.locator(":scope > *")).toHaveCount(300)
  await expect(nodes).toContainText("单项29")
  await expect(nodes).toContainText("单项297")
  await page.getByRole("button",{name:"阅读工具"}).tap()
  await page.getByTestId("mindmap-export-menu-btn").tap()
  const download=page.waitForEvent("download",{timeout:60000})
  await page.getByTestId("mindmap-export-svg-btn").tap()
  const file=await download
  const svg=await (await import("node:fs/promises")).readFile(await file.path(),"utf8")
  expect(svg).toContain("单项297")
  await expect(nodes).toContainText("单项29")
  await expect(nodes).toContainText("单项297")
  await page.getByRole("button",{name:"返回列表",exact:true}).tap()
  await expect(entry).toBeVisible()
  const exit=await entry.evaluate(el=>new Promise<number>((resolve,reject)=>{
    ;(el as HTMLElement).click()
    requestAnimationFrame(()=>{
      if(!document.querySelector(".map-loading"))return reject(Error("没有处于排版阶段"))
      const t=performance.now()
      document.querySelector<HTMLButtonElement>('[aria-label="返回列表"]')!.click()
      const check=()=>{
        if(!document.querySelector(".reader-bar"))resolve(performance.now()-t)
        else requestAnimationFrame(check)
      }
      check()
    })
  }))
  await expect(entry).toBeVisible()
  console.log("EXIT DURING LAYOUT",exit)
})
