import { test, expect, type Page } from "@playwright/test"
import { spawn } from "node:child_process"
import { createInterface } from "node:readline"
import { fileURLToPath } from "node:url"
import { join } from "node:path"
import { once } from "node:events"

test.use({viewport:{width:1440,height:900},launchOptions:{args:[
  "--disable-background-networking","--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"
]}})
const button=(p:Page,name:string)=>p.getByRole("button",{name,exact:true}).first()
const pass="course test passphrase"
async function inventory(page:Page){
  return page.evaluate(async()=>{
    const db=await new Promise<IDBDatabase>((resolve,reject)=>{
      const req=indexedDB.open("exam-reader-v1")
      req.onsuccess=()=>resolve(req.result)
      req.onerror=()=>reject(req.error)
    })
    const rows=await new Promise<any[]>(resolve=>{
      const req=db.transaction("index").objectStore("index").getAll()
      req.onsuccess=()=>resolve(req.result)
    })
    db.close()
    const keys=[]
    for(const name of await caches.keys())if(name.startsWith("exam-reader-v1-")){
      const cache=await caches.open(name)
      for(const req of await cache.keys()){
        if([...req.headers.keys()].length || new URL(req.url).search)throw Error("unexpected stored headers or URL")
        keys.push(req.url)
      }
    }
    return {versions:rows.map(r=>r.version),keys:keys.sort()}
  })
}

for(const extra of [true,false])test(extra?"双课隔离、更新与触控阅读":"普通阅读自动缓存",async({page,context},info)=>{
  test.setTimeout(160000)
  context.setDefaultTimeout(7000)
  const server=spawn(process.env.EXAMNOTEBOOK_TEST_PYTHON || fileURLToPath(new URL("../../.venv/Scripts/python.exe",import.meta.url)),
    ["-u","-m","backend.tests.reader_gateway","--hot"],{cwd:fileURLToPath(new URL("../../",import.meta.url)),stdio:["pipe","pipe","inherit"]})
  const lines=createInterface({input:server.stdout})[Symbol.asyncIterator]()
  const read=async(prefix:string)=>{
    while(true){
      const {value,done}=await lines.next()
      if(done)throw Error("isolated fixture stopped")
      if(value.startsWith(prefix))return value.slice(prefix.length)
    }
  }
  const command=async(value:string)=>{server.stdin.write(value+"\n");await read("done")}
  const out=process.env.READER_EVIDENCE || info.outputDir
  const shot=(tab:Page,name:string)=>tab.screenshot({path:join(out,name+".png"),animations:"disabled"})
  try{
    const [origin,pw,notebook]=JSON.parse(await read("ready "))
    const errors:string[]=[]
    context.on("page",tab=>tab.on("pageerror",error=>errors.push(error.name)))
    page.on("pageerror",error=>errors.push(error.name))
    const disableHttp=async(tab:Page)=>{
      const cdp=await context.newCDPSession(tab)
      await cdp.send("Network.enable")
      await cdp.send("Network.setCacheDisabled",{cacheDisabled:true})
    }
    await disableHttp(page)
    let delay=false
    const records:{name:string;mode:string;status:number;size:number;time:number}[]=[]
    await context.route("**/*",async route=>{
      const req=route.request()
      if(new URL(req.url()).origin!==origin)return route.abort()
      if(delay && req.headers()["x-exam-hot"]==="read")await new Promise(r=>setTimeout(r,1600))
      await route.continue()
    })
    context.on("response",res=>{
      const mode=res.request().headers()["x-exam-hot"]
      if(!mode)return
      const name=new URL(res.url()).pathname.split("/").pop()!
      const row={name,mode,status:res.status(),size:Number(res.headers()["content-length"]||0),time:Date.now()}
      records.push(row)
      console.log("read",name,mode,row.status,row.size)
    })
    await page.goto(origin)
    await expect(page.getByLabel("账号",{exact:true})).toHaveCount(0)
    await page.getByLabel("密码",{exact:true}).fill(pw)
    await button(page,"登录").click()
    await expect(button(page,"切换课程")).toBeVisible()
    await page.waitForLoadState("networkidle")
    await button(page,"切换课程").click()
    await page.getByRole("button",{name:"Biology",exact:true}).first().click()
    await page.waitForLoadState("networkidle")
    if(extra){
      await expect(page.locator(".sn-sources-row").filter({hasText:"biology.pdf"})).toBeVisible()
      const openPdf=async(tab:Page)=>tab.locator(".sn-sources-row").filter({hasText:"biology.pdf"}).first().click()
      await openPdf(page)
      await expect(page.locator('[data-pdf-page="1"][data-rendered="true"] canvas').first()).toBeVisible()
      await page.waitForLoadState("networkidle")
      await page.close()
      delay=true
      for(const width of [390,1180]){
        const tab=await context.newPage()
        await disableHttp(tab)
        await (await context.newCDPSession(tab)).send("Emulation.setTouchEmulationEnabled",{enabled:true})
        await tab.setViewportSize({width,height:844})
        records.length=0
        await tab.goto(origin)
        await expect(tab.locator(".sn-workspace")).toHaveAttribute("data-fusion",width===390?"phone":"tablet")
        const nav=tab.getByRole("navigation",{name:"主导航"})
        if(width===390){
          await tab.waitForLoadState("networkidle")
          await nav.getByRole("button",{name:"来源",exact:true}).click()
          await openPdf(tab)
        }
        await expect(tab.locator('.sn-hot-preview canvas[data-ready="true"]').first()).toBeVisible()
        await shot(tab,"touch-"+width)
        await expect.poll(()=>records.some(r=>r.name==="file"&&r.status===304)).toBe(true)
        await tab.close()
      }
      delay=false
      const second=await context.newPage()
      await disableHttp(second)
      await second.goto(origin)
      await expect(button(second,"切换课程")).toContainText("Biology")
      await second.waitForLoadState("networkidle")
      const before=await inventory(second)
      records.length=0
      await command("change")
      await second.reload()
      await expect.poll(()=>records.some(r=>r.name==="notes"&&r.size===231)).toBe(true)
      await second.waitForLoadState("networkidle")
      const after=await inventory(second)
      expect(after.keys.filter(k=>!before.keys.includes(k))).toHaveLength(1)
      expect(before.keys.filter(k=>!after.keys.includes(k))).toHaveLength(1)
      delay=true
      await second.getByRole("tab",{name:"笔记列表"}).click()
      await expect(second.locator(".sn-hot-preview:visible").first()).toContainText("光合作用笔记修订")
      await shot(second,"changed")
      await second.waitForLoadState("networkidle")
      delay=false
      const manage=async()=>{
        if(!await button(second,"离线下载").isVisible())await second.getByRole("tab",{name:"课程首页",exact:true}).click()
        await button(second,"离线下载").click()
      }
      const save=async()=>{
        await manage()
        await second.getByLabel("课程缓存口令").fill(pass)
        await button(second,"下载本课").click()
        await expect(second.getByRole("dialog",{name:"离线下载"}).getByRole("status")).toContainText("已加密保存",{timeout:16000})
        await button(second,"关闭").click()
      }
      const choose=async(name:string)=>{
        await button(second,"切换课程").click()
        await button(second,name).click()
        await expect(button(second,"切换课程")).toContainText(name)
        await second.waitForLoadState("networkidle")
      }
      await save()
      await choose("Physics")
      await save()
      await choose("Biology")
      await manage()
      await shot(second,"both")
      second.on("dialog",d=>d.accept())
      await button(second,"清理本课").click()
      await expect(second.getByRole("dialog",{name:"离线下载"}).getByRole("status")).toContainText("已清除")
      const remaining=await inventory(second)
      expect(remaining.keys.filter(k=>k.includes("/reader-"))).toHaveLength(1)
      expect(remaining.keys.some(k=>after.keys.includes(k)&&k.includes("/hot/")&&k.includes("/"+notebook+"/"))).toBe(false)
      await context.setOffline(true)
      const cold=await context.newPage()
      await cold.goto(origin)
      await cold.reload()
      await cold.getByPlaceholder("课程缓存口令").fill(pass)
      await button(cold,"解锁只读课程").click()
      await expect(button(cold,"physics.pdf")).toBeVisible()
      await expect(button(cold,"biology.pdf")).toHaveCount(0)
      await button(cold,"physics.pdf").click()
      await expect(cold.locator("canvas")).toBeVisible()
      await expect(cold.locator("main")).toContainText("1 / 1")
      await shot(cold,"surviving-pdf")
      await context.setOffline(false)
      await button(second,"清空本机全部离线缓存并重设").click()
      await expect.poll(()=>inventory(second)).toEqual({keys:[],versions:[]})
      console.log("verified touch, atomic note replacement, retained shared PDF engine after single-course deletion")
      expect(errors).toEqual([])
      return
    }
    const cases=[
      ["mindmap","mindmaps","叶绿体"],["flashcards","flashcards","Photosynthesis"],
      ["quiz","quizzes","光合作用的产物"],["report","reports","光照强度影响光合速率"],
      ["错题本","browse","植物呼吸"],["收藏夹","bookmarks","碳循环"],
      ["biology.pdf","file",""],["plants.docx","preview",""],
      ["对话","messages","叶片中的气孔"],["笔记列表","notes","光合作用笔记"]
    ]
    const walk=async(tab:Page)=>{
      for(const [kind,name,text] of cases){
        const start=Date.now()
        const startIndex=records.length
        console.log("visit",kind)
        if(kind.includes(".")){
          await tab.getByRole("tab",{name:/^来源/}).click()
          await tab.locator(".sn-sources-row").filter({hasText:kind}).first().click()
        }else if(kind==="对话" || kind==="笔记列表"){
          await tab.getByRole("tab",{name:new RegExp("^"+kind)}).first().click()
          if(kind==="对话")await button(tab,"Biology chat").click()
        }else if(["错题本","收藏夹"].includes(kind))await button(tab,kind).click()
        else await tab.locator('[data-forge-feed-kind="'+kind+'"]').first().click()
        if(delay){
          const local=tab.locator(".sn-hot-preview:visible").first()
          if(text)await expect(local).toContainText(text)
          else {
            const canvas=local.locator('canvas[data-ready="true"]')
            await expect(canvas).toBeVisible()
            expect(await canvas.evaluate((c:HTMLCanvasElement)=>c.getContext("2d")!.getImageData(
              0,0,c.width,c.height).data.some((v,i)=>i%4===0&&v<120))).toBe(true)
          }
          const painted=Date.now()
          const matches=()=>records.slice(startIndex).filter(r=>r.name===name)
          const grant=matches().find(r=>r.mode==="unlock")
          expect(grant?.status).toBe(204)
          expect(matches().some(r=>r.mode==="read")).toBe(false)
          await shot(tab,"hot-"+name)
          await expect.poll(()=>matches().some(r=>r.mode==="read")).toBe(true)
          const validation=matches().find(r=>r.mode==="read")!
          expect(validation.status).toBe(name==="browse"?204:304)
          expect(validation.time).toBeGreaterThan(painted)
          console.log("timing",name,grant!.time-start,painted-start,validation.time-start,validation.size)
          await expect(local).toHaveCount(0)
        }else{
          await expect.poll(()=>records.some(r=>r.name===name&&r.size>2)).toBe(true)
          await tab.waitForLoadState("networkidle")
          await shot(tab,"open-"+kind)
        }
      }
    }
    await walk(page)
    for(const [,name] of cases){
      const first=records.filter(r=>r.name===name&&r.size>2)
      expect(first.length).toBeGreaterThan(0)
      console.log("first",name,first.length,first.reduce((n,r)=>n+r.size,0))
    }
    expect((await inventory(page)).keys.every(k=>k.includes("/__study__/hot/"))).toBe(true)
    await page.close()
    records.length=0
    delay=true
    const second=await context.newPage()
    await disableHttp(second)
    await second.goto(origin)
    await expect(button(second,"切换课程")).toBeVisible()
    await second.waitForLoadState("networkidle")
    if((await button(second,"切换课程").innerText()).includes("Physics")){
      await button(second,"切换课程").click()
      await button(second,"Biology").click()
    }
    await walk(second)
    for(const [,name] of cases){
      const reopened=records.filter(r=>r.name===name)
      expect(reopened.every(r=>r.size===0)).toBe(true)
      console.log("reopen",name,reopened.length,0)
    }
    // Hold a genuinely authorized changed response in another tab until
    // logout has revoked this browser binding and purged both stores.
    delay=false
    await command("change")
    const peer=await context.newPage()
    let held=false
    let resume!:()=>void
    const release=new Promise<void>(resolve=>{resume=resolve})
    let delivered=false
    await peer.route("**/notes",async route=>{
      if(route.request().headers()["x-exam-hot"]!=="read")return route.fallback()
      const response=await route.fetch({maxRedirects:0})
      expect(response.status()).toBe(200)
      held=true
      await release
      await route.fulfill({response}).catch(()=>{})
      delivered=true
    })
    try{
      await peer.goto(origin)
      await expect.poll(()=>held).toBe(true)
      await button(second,"设置").click()
      await second.getByText("工作区与账号",{exact:true}).first().click()
      await button(second,"退出登录并撤销会话").click()
      await expect(button(second,"登录")).toBeVisible()
      await expect.poll(()=>inventory(second)).toEqual({keys:[],versions:[]})
    }finally{resume()}
    await expect.poll(()=>delivered).toBe(true)
    await peer.waitForLoadState("networkidle")
    await expect.poll(()=>inventory(second)).toEqual({keys:[],versions:[]})
    console.log("hot late response after logout did not revive either store")
    expect(errors).toEqual([])
  }catch(e){
    const last=context.pages().at(-1)
    if(last)await shot(last,"hot-failure").catch(()=>{})
    throw e
  }
  finally{
    if(server.exitCode===null){
      const exited=once(server,"exit")
      server.stdin.end("stop\n")
      await exited
    }
  }
})
