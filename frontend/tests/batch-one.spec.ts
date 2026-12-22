import {test,expect,type Page} from "@playwright/test"
import {randomUUID} from "node:crypto"
import {seedRows} from "./seed-rows"
import {testWithMockChat} from "./mock-openai-sse"

const btn=(page:Page,name:string)=>page.getByRole("button",{name,exact:true}).first()
async function select(page:Page,title:string){
  await btn(page,"切换课程").click()
  await btn(page,title).click()
}

const table="|"+Array.from({length:9},(_,i)=>"数据字段"+i).join("|")+"|\n"+"|---".repeat(9)+"|\n"+
 Array.from({length:60},(_,i)=>"|索引"+i+"|"+("1234567890|").repeat(8)).join("\n")
const code="~~~js\n"+("const amount = '"+ "横向".repeat(60)+"'\n").repeat(50)+"~~~"
const history="回归样本\n\n"+table+"\n\n"+code+"\n\n"+("候选码与最小依赖。\n\n").repeat(80)

for(const [width,height,fusion] of [[310,670,"phone"],[390,844,"phone"],[1180,800,"tablet"],[390,844,"desktop"],[1440,900,"desktop"]] as const)
for(const long of [true,false]){
 test("对话 "+fusion+width+(long?" 长":" 短"),async({page,request,baseURL,browser},info)=>{
  test.setTimeout(60000)
  const title="课程"+randomUUID().slice(0,6)
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const cid=randomUUID()
  seedRows(info,"INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",[cid,id,"回顾"])
  seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",[randomUUID(),cid,JSON.stringify({text:long?history:"回归样本"})])
  if(fusion==="tablet"){
    const temp=await browser.newPage()
    await temp.setContent("<p>Batch One</p><p style='break-before:page'>2</p>")
    const pdf=await temp.pdf()
    await temp.close()
    await request.post("/api/v1/notebooks/"+id+"/sources",{headers,multipart:{file:{name:"讲义.pdf",mimeType:"application/pdf",buffer:pdf}}})
  }
  const desktop=fusion==="desktop"
  await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),long?"light":"dark")
  await page.setViewportSize({width:desktop?1440:width,height})
  await page.goto(desktop?"/":"/?preview=fusion")
  if(fusion==="tablet"){
    const other="对照"+title
    await request.post("/api/v1/notebooks",{headers,data:{title:other}})
    await page.reload()
    await select(page,other)
    await expect(page.locator(".sn-journal-composer-input:visible").first()).toBeVisible()
  }
  await btn(page,"切换课程").click()
  const start=Date.now()
  page.on("response",res=>{
    const path = new URL(res.url()).pathname
    if(path.includes(id) && /\/(conversations|messages|sources)$/.test(path))
      console.log("HTTP",width,path.split("/").pop(),Date.now()-start,res.status())
  })
  await btn(page,title).click()
  if(desktop){
    await page.getByRole("tab",{name:/^对话/}).first().click()
    await page.getByTestId("left-conversations-drawer").getByRole("button",{name:/回顾/}).click()
    await page.setViewportSize({width,height})
  }
  const box=page.locator(".sn-journal-messages-wrap:visible").first()
  const pdf=page.locator("canvas.sn-reader-page-canvas:visible").first()
  await Promise.all([
    expect(box).toContainText("回归样本",{timeout:10000}).then(()=>console.log("THREAD",width,Date.now()-start)),
    fusion==="tablet" && page.waitForFunction(()=>{
      const canvas=document.querySelector<HTMLCanvasElement>("canvas.sn-reader-page-canvas")
      if(!canvas || canvas.width<=300)return false
      const ctx=canvas.getContext("2d")
      return ctx && ctx.getImageData(0,0,canvas.width,Math.min(canvas.height,240)).data
        .some((v,i,pixels)=>i%4===0 && v<100 && pixels[i+3]>200)
    }).then(()=>console.log("PDF painted",width,Date.now()-start)),
  ])
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion",fusion)
  const shot=(n:string)=>page.screenshot({path:info.outputPath(n+".png"),animations:"disabled"})
  const input=page.locator(".sn-journal-composer-input:visible").first()
  await input.fill("保留草稿")
  await input.blur()
  const measure=()=>box.evaluate(el=>{
    const outer=el.closest(".sn-tab-zoom-boundary")!
    const composer=outer.querySelector(".sn-journal-composer")!
    const ancestors=[]
    for(let p=el.parentElement;p;p=p.parentElement){
      ancestors.push([p.className,p.scrollHeight-p.clientHeight,p.scrollTop])
      if(p===outer)break
    }
    return {zoom:Number(outer.getAttribute("data-tab-zoom")),viewport:visualViewport?.scale,
      font:getComputedStyle(el.firstElementChild!).fontSize,content:getComputedStyle(el.firstElementChild!).zoom,
      surface:getComputedStyle(outer.firstElementChild!).zoom,
      gap:outer.getBoundingClientRect().bottom-composer.getBoundingClientRect().bottom,
      height:composer.getBoundingClientRect().height,ancestors,top:el.scrollTop,range:el.scrollHeight-el.clientHeight}
  })
  const initial=await measure()
  for(const pct of [64,71,100,122,116]){
    await box.evaluate(el=>el.scrollTop=el.scrollHeight)
    await page.waitForTimeout(90)
    const pos=(await box.boundingBox())!
    await page.mouse.move(pos.x+pos.width/2,pos.y+pos.height/2)
    await page.keyboard.down("Control")
    await page.mouse.wheel(0,Math.round(((await measure()).zoom-pct/100)*1000))
    await page.keyboard.up("Control")
    await expect.poll(async()=>(await measure()).zoom).toBe(pct/100)
    await page.waitForTimeout(110)
    const before=await measure()
    await page.mouse.wheel(0,-240)
    await page.waitForTimeout(110)
    const after=await measure()
    console.log("ZOOM",pct,JSON.stringify(before),"dy",after.top-before.top)
    await shot("zoom-"+pct)
    expect.soft(Math.abs(before.gap)).toBeLessThanOrEqual(2)
    expect.soft(before.height).toBeCloseTo(initial.height,0)
    expect.soft(before.surface).toBe("1")
    expect.soft(Number(before.content)).toBe(pct/100)
    expect.soft(before.viewport).toBe(1)
    expect.soft(before.font).toBe(initial.font)
    expect.soft(before.range-before.top).toBeLessThanOrEqual(2)
    for(const [,range,top] of after.ancestors){
      expect.soft(Number(range)).toBeLessThanOrEqual(2)
      expect.soft(top).toBe(0)
    }
    expect.soft(after.top<before.top).toBe(long)
    await expect(input).toHaveValue("保留草稿")
  }
  if(!long){
    if(!desktop && width===390){
      const session=await page.context().newCDPSession(page)
      try{
        await session.send("Emulation.setPageScaleFactor",{pageScaleFactor:1.25})
        await expect.poll(async()=>(await measure()).viewport).toBe(1.25)
        expect((await measure()).zoom).toBe(1.16)
        await shot("viewport-125")
      }finally{
        await session.send("Emulation.setPageScaleFactor",{pageScaleFactor:1})
        await session.detach()
      }
    }
    return
  }
  if(width===390 && !desktop){
    const paragraph=box.locator("p").filter({hasText:"候选码与最小依赖"}).nth(20)
    await paragraph.evaluate(el=>el.scrollIntoView({block:"start"}))
    await page.waitForTimeout(150)
    const y=(await paragraph.boundingBox())!.y
    await box.hover()
    await page.keyboard.down("Control")
    await page.mouse.wheel(0,450)
    await page.keyboard.up("Control")
    await expect.poll(async()=>(await measure()).zoom).toBe(.71)
    const drift=Math.abs((await paragraph.boundingBox())!.y-y)
    console.log("READING ANCHOR",drift)
    expect(drift).toBeLessThan(4)
    await page.keyboard.down("Control")
    await page.mouse.wheel(0,-450)
    await page.keyboard.up("Control")
    await expect.poll(async()=>(await measure()).zoom).toBe(1.16)
  }
  for (const kind of ["表格","代码"]){
    const scroll=box.locator(kind==="表格"?".sn-markdown-table-scroll":".sn-code-block-pre").first()
    if(kind==="代码") {
      await box.getByRole("button",{name:/展开全部.*行/}).first().click()
    }
    await scroll.evaluate(el=>{el.scrollIntoView({block:"center"});el.scrollLeft=0})
    const inline=box.getByRole("button",{name:"全屏查看"+kind}).first()
    const open=box.locator("..").locator(".sn-wide-dock").getByRole("button",{name:"全屏查看"+kind})
    const hint=inline.locator("..").locator(".sn-wide-edges")
    await expect(hint).toHaveAttribute("data-edges","2")
    if (kind==="表格" && fusion==="tablet") {
      const divider=page.locator(".sn-split-resizer:visible").first()
      const rect=(await divider.boundingBox())!
      const before=await scroll.evaluate(el=>el.clientWidth)
      await page.mouse.move(rect.x+rect.width/2,rect.y+80)
      await page.mouse.down()
      await page.mouse.move(rect.x-85,rect.y+80,{steps:8})
      await page.mouse.up()
      await expect.poll(()=>scroll.evaluate(el=>el.clientWidth)).not.toBe(before)
      await scroll.evaluate(el=>el.scrollIntoView({block:"center"}))
      await page.waitForTimeout(350)
    }
    await scroll.evaluate(el=>el.scrollLeft=el.scrollWidth)
    await expect(hint).toHaveAttribute("data-edges","1")
    await scroll.evaluate(el=>el.scrollLeft=(el.scrollWidth-el.clientWidth)/2)
    await expect(hint).toHaveAttribute("data-edges","3")
    for(const fraction of [.25,.5]){
      const geometry=await scroll.evaluate((el,f)=>{
        const head=el.querySelector("thead") ?? el.firstElementChild!
        const pane=el.closest(".sn-journal-messages-wrap")!
        const rail=el.previousElementSibling!
        pane.scrollTop+=(el.getBoundingClientRect().top-pane.getBoundingClientRect().top)+el.getBoundingClientRect().height*f
        const body=el.getBoundingClientRect(), tools=rail.getBoundingClientRect()
        return {position:getComputedStyle(rail).position,clear:tools.bottom<=body.top+1 && tools.bottom<=head.getBoundingClientRect().top+1,
          gone:tools.bottom<=pane.getBoundingClientRect().top+1}
      },fraction)
      expect(geometry).toEqual({position:"static",clear:true,gone:true})
    }
    await expect(open).toBeVisible()
    const position=()=>scroll.evaluate(el=>[el.scrollLeft,el.closest(".sn-journal-messages-wrap")!.scrollTop])
    const saved=await position()
    const pdfState=()=>pdf.evaluate(el=>[el.width,el.height,el.getBoundingClientRect().top,
      el.closest(".sn-tab-zoom-boundary")?.getAttribute("data-tab-zoom")])
    const original= fusion==="tablet"?await pdfState():null
    await shot(kind+"-mid")
    await expect(open).toBeInViewport({ratio:.98})
    const point=await open.evaluate(el=>{
      const r=el.getBoundingClientRect(), box=el.closest(".sn-reading-actions")!.previousElementSibling!.getBoundingClientRect()
      const x=r.x+r.width/2,y=r.y+r.height/2
      return {x,y,inside:box.bottom<=r.top+1 && r.bottom<=innerHeight && el.contains(document.elementFromPoint(x,y))}
    })
    expect(point.inside).toBe(true)
    await page.mouse.click(point.x,point.y)
    const dialog=page.getByRole("dialog",{name:"查看"+kind})
    await expect(dialog).toBeVisible()
    await dialog.getByRole("button",{name:"放大"}).click()
    await shot(kind+"-full")
    expect(Math.abs((await dialog.boundingBox())!.height-height)).toBeLessThan(2)
    await page.keyboard.press("Escape")
    await expect(dialog).toBeHidden()
    await expect(open).toBeFocused()
    await expect.poll(position).toEqual(saved)
    await expect(input).toHaveValue("保留草稿")
    if(original)expect(await pdfState()).toEqual(original)
  }
  if(!desktop){
    await input.fill("")
    await input.blur()
    const card=page.locator(".sn-composer-card:visible").first()
    // Measure after the previous composer layout has settled.
    const gap=async(n:number)=>{
      await box.evaluate((el,n)=>{el.scrollTop=el.scrollHeight-el.clientHeight-n},n)
      await page.waitForTimeout(120)
    }
    await gap(10)
    await gap(179)
    await expect(card).not.toHaveAttribute("data-reading","true")
    await gap(181)
    await expect(card).toHaveAttribute("data-reading","true")
    await expect(input).toHaveAttribute("placeholder","继续提问…")
    const plus=card.getByTestId("composer-attach-trigger")
    await expect(plus).toBeVisible()
    await shot("collapsed")
    await plus.click()
    await expect(page.locator(".fusion-attach:visible").first()).toBeVisible()
    await page.keyboard.press("Escape")
    await plus.blur()
    // Removing the back-to-bottom button itself grows the viewport by 48px.
    await gap(110)
    await gap(41)
    await expect(card).toHaveAttribute("data-reading","true")
    await gap(39)
    await expect(card).not.toHaveAttribute("data-reading","true")
    await gap(450)
    await card.click({position:{x:(await card.boundingBox())!.width-13,y:25}})
    await expect(input).toBeFocused()
    await expect.poll(async()=>(await card.boundingBox())!.height).toBeGreaterThan(55)
    await page.keyboard.type("draft")
    await input.blur()
    await expect(card).not.toHaveAttribute("data-reading","true")
    await input.fill("")
    await input.blur()
    await btn(page,"滚动到最新消息").click()
    await expect(card).not.toHaveAttribute("data-reading","true")
    await expect.poll(async()=>{const a=await measure();return a.range-a.top}).toBeLessThan(2)
    await shot("restored")
  }
 })
}

test("自动打开时列表失败不误建",async({page,request,baseURL})=>{
 const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
 const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:"延迟列表"}})).json()
 let posts=0,gets=0
 await page.route("**/notebooks/"+id+"/conversations*",async route=>{
   if(route.request().method()==="GET"){
     gets++
     await new Promise(resolve=>setTimeout(resolve,250))
     await route.fulfill({status:503,json:{detail:"延迟失败"}})
   }else{posts++;await route.abort()}
 })
 await page.setViewportSize({width:390,height:844})
 await page.goto("/?preview=fusion")
 await select(page,"延迟列表")
 await expect.poll(()=>gets).toBeGreaterThan(0)
 await page.waitForTimeout(700)
 expect(posts).toBe(0)
 await expect(btn(page,"重试打开对话")).toBeVisible({timeout:1200})
 await btn(page,"重试打开对话").click()
 await expect(btn(page,"重试打开对话")).toBeVisible()
 expect(posts).toBe(0)
})

test("A→B→A 创建已提交但响应迟到",async({page,request,baseURL},info)=>{
 const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
 const make=async(title:string)=>(await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
 const a=await make("切课甲")
 const b=await make("切课乙")
 const c=await make("初挂")
 const path=(id:string)=>"/api/v1/notebooks/"+id+"/conversations"
 await request.post(path(b.id),{headers,data:{title:"乙原会话"}})
 await request.post(path(c.id),{headers,data:{title:"初始会话"}})
 let release!:()=>void,posts=0
 const gate=new Promise<void>(resolve=>release=resolve)
 await page.route("**"+path(a.id),async route=>{
   if(route.request().method()!=="POST")return route.continue()
   posts++
   const response=await route.fetch()
   await gate
   await route.fulfill({response})
 })
 await page.setViewportSize({width:390,height:844})
 await page.goto("/?preview=fusion")
 const input=page.locator(".sn-journal-composer-input:visible").first()
 await expect(input).toBeVisible()
 try{
   await select(page,"切课甲")
   await expect.poll(()=>posts).toBe(1)
   await expect(page.locator(".sn-opening-course")).toContainText("切课甲")
   await page.screenshot({path:info.outputPath("loading.png")})
   await select(page,"切课乙")
   await expect(input).toBeVisible()
   await select(page,"切课甲")
   await expect(page.locator(".sn-opening-course")).toContainText("切课甲")
   await expect(input).toHaveCount(0)
 }finally{release()}
 await expect(input).toBeVisible()
 await input.fill("甲草稿")
 await page.waitForTimeout(400)
 expect(posts).toBe(1)
 await expect(input).toHaveValue("甲草稿")
 await page.screenshot({path:info.outputPath("after.png")})
})

test("A→B→A 旧列表失败不得抢占第二次进入",async({page,request,baseURL},info)=>{
 const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
 const make=async(title:string)=>(await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
 const a=await make("慢甲")
 const b=await make("快乙")
 const path=(id:string)=>"/api/v1/notebooks/"+id+"/conversations"
 await request.post(path(a.id),{headers,data:{title:"甲原会话"}})
 await request.post(path(b.id),{headers,data:{title:"乙原会话"}})
 let release!:()=>void,posts=0,slow=true,gets=0
 const gate=new Promise<void>(resolve=>release=resolve)
 await page.route("**"+path(a.id),async route=>{
   if(route.request().method()==="POST")posts++
   if(!slow)return route.continue()
   gets++
   await gate
   await route.fulfill({status:503,json:{detail:"旧列表迟到"}})
 })
 await page.setViewportSize({width:390,height:844})
 await page.goto("/?preview=fusion")
 const input=page.locator(".sn-journal-composer-input:visible").first()
 try{
   await select(page,"慢甲")
   await expect.poll(()=>gets).toBeGreaterThan(0)
   await expect(page.locator(".sn-opening-course")).toContainText("慢甲")
   await select(page,"快乙")
   await expect(input).toBeVisible()
   slow=false
   await select(page,"慢甲")
   await expect(input).toBeVisible()
   await input.fill("二次进入的草稿")
 }finally{release()}
 await page.waitForTimeout(450)
 await expect(input).toHaveValue("二次进入的草稿")
 await expect(btn(page,"重试打开对话")).toHaveCount(0)
 expect(posts).toBe(0)
 await page.screenshot({path:info.outputPath("late-list.png")})
})

test("普通桌面窄栏宽图按实际余量提示并恢复焦点",async({page,request,baseURL},info)=>{
 const title="图示回顾"
 const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
 const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
 const {id:cid}=await (await request.post("/api/v1/notebooks/"+id+"/conversations",{headers,data:{title:"结构图"}})).json()
 const text="段落。\n\n".repeat(20)+"~~~mermaid\nflowchart LR\nA[收入增加] --> B[需求曲线右移] --> C[均衡价格提高] --> D[调整市场价格并观察需求] --> E[观察市场反应]\n~~~\n\n"+"小结。\n\n".repeat(20)
 seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",[randomUUID(),cid,JSON.stringify({text})])
 await page.setViewportSize({width:1440,height:900})
 await page.goto("/")
 await select(page,title)
 await page.getByRole("tab",{name:/^对话/}).first().click()
 await page.getByTestId("left-conversations-drawer").getByRole("button",{name:/结构图/}).click()
 await page.setViewportSize({width:390,height:844})
 const block=page.locator(".sn-v4-mermaid:visible").first()
 const stage=block.locator(".sn-v4-mermaid-stage")
 await expect(stage.locator("svg")).toBeVisible()
 await block.evaluate(el=>el.scrollIntoView({block:"center"}))
 const hint=block.locator(".sn-wide-edges")
 await expect(hint).toHaveAttribute("data-edges","2")
 await stage.evaluate(el=>el.scrollLeft=(el.scrollWidth-el.clientWidth)/2)
 await expect(hint).toHaveAttribute("data-edges","3")
 const pos=()=>stage.evaluate(el=>[el.scrollLeft,el.closest(".sn-journal-messages-wrap")!.scrollTop])
 const before=await pos()
 const open=block.getByRole("button",{name:"完整查看"})
 await expect(open).toBeInViewport({ratio:1})
 await page.screenshot({path:info.outputPath("diagram.png")})
 await open.click()
 const view=page.locator(".sn-v4-mermaid-lightbox")
 await expect(view).toBeVisible()
 await view.getByRole("button",{name:"关闭"}).click()
 await expect(open).toBeFocused()
 await expect.poll(pos).toEqual(before)
})

test("版本与脱敏诊断同源",async({page},info)=>{
 await page.setViewportSize({width:1440,height:900})
 await page.addInitScript(()=>{
   Object.defineProperty(navigator,"clipboard",{value:{writeText:async(text:string)=>{document.body.dataset.clip=text}}})
 })
 await page.goto("/")
 await btn(page,"设置").click()
 await page.getByRole("tab",{name:"帮助与版本"}).click()
 const title=page.getByRole("heading",{name:/版本与更新/})
 const label=(await title.innerText()).split("版本与更新 · ")[1]
 expect(label).toMatch(/^ExamNotebook v1\.0\.0 · 构建 ([0-9a-f]{8}|未知)(（本地修改）)?$/)
 await expect(page.locator("footer.sn-save-status")).toHaveText(label)
 const body=await page.getByRole("heading",{name:"反馈与诊断"}).locator("..").locator("p").first().innerText()
 expect(body.startsWith(label)).toBe(true)
 expect(body).not.toMatch(/[\\/]/)
 await title.scrollIntoViewIfNeeded()
 await btn(page,"复制脱敏诊断").click()
 expect(await page.locator("body").getAttribute("data-clip")).toBe(body)
 console.log("VERSION",body)
 await page.screenshot({path:info.outputPath("version.png")})
 let tag="v1.0.0"
 await page.route("**/api/v1/system/check-update",route=>route.fulfill({json:{tag}}))
 await btn(page,"检查更新").click()
 await expect(page.getByText("当前已是最新版本（v1.0.0）")).toBeVisible()
 tag="v1.0.1"
 await btn(page,"检查更新").click()
 await expect(page.getByText("发现新版本 v1.0.1")).toBeVisible()
})

const stream=testWithMockChat("批一流式替身", Array(260).fill("号段数据与区间分析。\n\n"))
stream("阅读态保留流式停止",async({page,request,baseURL,upstream},info)=>{
 const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
 await request.post("/api/v1/notebooks",{headers,data:{title:"流式阅读"}})
 await page.setViewportSize({width:390,height:844})
 await page.goto("/?preview=fusion")
 await select(page,"流式阅读")
 const input=page.locator(".sn-journal-composer-input:visible").first()
 await page.getByTestId("composer-sources-trigger").first().click()
 await page.getByRole("radio",{name:"自由问答"}).click()
 await btn(page,"关闭资料选择菜单").click()
 await input.fill("测试流式阅读")
 await page.locator(".sn-composer-send-btn:visible").click()
 await expect.poll(()=>upstream.requests.length).toBeGreaterThan(0)
 const box=page.locator(".sn-journal-messages-wrap:visible").first()
 await expect.poll(()=>box.evaluate(el=>el.scrollHeight-el.clientHeight)).toBeGreaterThan(750)
 await box.hover()
 await page.mouse.wheel(0,-600)
 // Submitted text remains in the disabled editor until the turn settles.
 await expect(input).toBeDisabled()
 await expect(input).toHaveValue("测试流式阅读")
 await expect(page.locator(".sn-composer-card[data-reading]")).toHaveCount(0)
 await expect(btn(page,"停止")).toBeVisible()
 await page.screenshot({path:info.outputPath("stream.png")})
 await btn(page,"停止").click()
 await expect(page.locator(".sn-composer-send-btn.is-stop")).toHaveCount(0)
})
