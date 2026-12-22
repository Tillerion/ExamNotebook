import { test, expect, type Page } from "@playwright/test"
import { spawn } from "node:child_process"
import { createInterface } from "node:readline"
import { fileURLToPath } from "node:url"
import { join } from "node:path"
import { once } from "node:events"
import { gesture } from "./reader-touch"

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

test("个人网关只读缓存、冷开、差量与清理",async({page,context},info)=>{
  test.setTimeout(185000)
  page.setDefaultTimeout(7000)
  const server=spawn(process.env.EXAMNOTEBOOK_TEST_PYTHON || fileURLToPath(new URL("../../.venv/Scripts/python.exe",import.meta.url)),
    ["-u","-m","backend.tests.reader_gateway"],{cwd:fileURLToPath(new URL("../../",import.meta.url)),stdio:["pipe","pipe","inherit"]})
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
    const [origin,pw]=JSON.parse(await read("ready "))
    let offline=false,fail="",delayed=false
    const responses:{name:string;size:number;status:number}[]=[]
    context.on("response",res=>{
      if(!res.request().headers()["x-exam-reader"] || res.request().headers()["x-exam-hot"])return
      const name=new URL(res.url()).pathname.split("/").pop()!
      responses.push({name,size:Number(res.headers()["content-length"]||0),status:res.status()})
    })
    const errors:string[]=[]
    const onError=(e:Error)=>errors.push(e.message.slice(0,120))
    context.on("page",p=>p.on("pageerror",onError))
    page.on("pageerror",onError)
    await context.route("**/*",async route=>{
      const url=new URL(route.request().url())
      if(offline || url.origin!==origin)return route.abort("internetdisconnected")
      if(fail && url.pathname.endsWith("/forge/mindmaps")){
        if(fail==="network")return route.abort()
        if(fail==="delay"){delayed=true;await new Promise(r=>setTimeout(r,1800))}
      }
      return route.continue()
    })
    const login=async()=>{
      await expect(page.getByLabel("账号",{exact:true})).toHaveCount(0)
      await page.getByLabel("密码",{exact:true}).fill(pw)
      await button(page,"登录").click()
      await expect(button(page,"切换课程")).toBeVisible()
      await page.waitForFunction(async()=>(await navigator.serviceWorker.ready).active?.state==="activated")
    }
    await page.goto(origin)
    await login()
    await page.waitForLoadState("networkidle")
    const manage=async()=>{
      if(!await button(page,"离线下载").isVisible())await button(page,"课程首页").click()
      await button(page,"离线下载").click()
    }
    // Save a real note under a separate passphrase before caching the course.
    const pack = page.locator(".sn-offline-pack:visible").first()
    await page.getByRole("tab",{name:"笔记列表"}).first().click()
    await page.locator(".sn-notes-panel .sn-journal-item-btn").first().click()
    await pack.locator(":scope > summary").click()
    await expect(pack.getByText("离线下载",{exact:true})).toHaveCount(0)
    await pack.getByLabel("独立离线口令").fill("separate pack passphrase")
    await pack.getByRole("button",{name:"保存这篇笔记"}).click()
    await expect(pack.getByRole("status")).toContainText("已加密保存")
    const snapshot=()=>page.evaluate(()=>localStorage.getItem("exam.offline.pack.v1"))
    const savedPack=await snapshot()
    expect(savedPack).toBeTruthy()
    await page.getByRole("tab",{name:"课程首页",exact:true}).click()
    await expect(page.locator(".sn-offline-actions:visible")).toContainText("离线下载")
    await shot(page,"parallel")
    await manage()
    const modal=page.getByRole("dialog",{name:"离线下载"})
    const status=modal.getByRole("status")
    await expect(modal.getByText("待同步 0 条",{exact:true})).toBeVisible()
    await modal.getByRole("button",{name:"同步回电脑"}).click()
    await expect(modal.getByText("已同步 0 项")).toBeVisible()
    const save=async()=>{
      const field=modal.getByLabel("课程缓存口令")
      if(!(await field.getAttribute("placeholder"))?.includes("本页已解锁"))await field.fill(pass)
      await modal.getByRole("button",{name:/^(更新缓存|下载本课|重试)$/}).click()
    }
    const update=async()=>{
      responses.length=0
      await save()
      await expect(status).toContainText("已加密保存",{timeout:12000})
      const start=responses.findIndex(x=>x.name==="sources")
      const body=responses.slice(start+1).filter(x=>!["sources","conversations"].includes(x.name))
      console.log("PDF + map",body.filter(r=>r.name==="file"||r.name==="mindmaps"))
      console.log("study requests",body.length,"bytes",body.reduce((n,r)=>n+r.size,0),"changed",body.filter(x=>x.status===200).map(r=>r.name))
      return body.filter(x=>x.status===200)
    }
    expect((await update()).length).toBeGreaterThanOrEqual(9)
    await button(page,"关闭").click()
    await manage()
    await expect(modal.getByLabel("课程缓存口令")).toHaveAttribute("placeholder",/本页已解锁/)
    expect(await update()).toHaveLength(0)
    await modal.getByLabel("课程缓存口令").fill("wrong password!")
    await button(page,"快速阅读").click()
    await expect(status).toContainText("清空本机全部离线缓存并重设")
    await shot(page,"desktop")
    await modal.getByLabel("课程缓存口令").fill(pass)
    await button(page,"快速阅读").click()
    for(const name of ["思维导图","biology.pdf","思维导图","biology.pdf"]){
      responses.length=0
      fail=name==="思维导图"?"delay":""
      await modal.getByRole("button",{name,exact:true}).click()
      if(fail){
        await expect(modal).toContainText("叶绿体")
        await expect(status).toContainText("正在校验版本")
      }else{
        await expect(modal.locator('[data-pdf-page="1"][data-rendered="true"] canvas')).toBeVisible()
      }
      await expect(status).toContainText("已是最新版本")
      const hits=responses.filter(r=>r.name===(fail?"mindmaps":"file"))
      expect(hits.map(r=>r.status)).toEqual([304])
      console.log("quick",name,hits.length,hits[0].size)
      await shot(page,fail?"quick-map":"quick-pdf")
      await modal.getByText("‹ 课程目录").click()
    }
    delayed=false
    await modal.getByText("锁定").click()
    const device=await context.newCDPSession(page)
    for(const [width,height,uiScale] of [[390,844,1],[412,860,1],[390,844,1.2],[412,860,1.2],[1180,820,1],[1440,900,1]]){
      for(const themeMode of ["light","dark"]){
        await page.evaluate(({themeMode,uiScale})=>{
          const key="exam:"+JSON.stringify([location.origin,"alice"])+":examnotebook.workspace.prefs.v1"
          localStorage.setItem(key,JSON.stringify({themeMode,uiScale}))
        },{themeMode,uiScale})
        await device.send("Emulation.setTouchEmulationEnabled",{enabled:width<1400})
        await page.setViewportSize({width,height})
        await page.reload()
        await expect(page.locator(".sn-workspace")).toHaveCSS("--sn-scale",String(uiScale))
        await expect(page.locator("html")).toHaveAttribute("data-theme",themeMode)
        await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion",width===1440?"desktop":width===1180?"tablet":"phone")
        if(width<1400){
          await button(page,"切换课程").click()
          const menu=page.getByRole("dialog",{name:"课程列表"})
          const cache=menu.getByRole("button",{name:"离线下载"})
          if(width===390 && themeMode==="light" && uiScale===1){
            await expect(cache).toBeVisible()
            // The course list opens at scale(0.985). Measure after the transition.
            await expect.poll(()=>cache.evaluate(el=>el.getBoundingClientRect().height)).toBeGreaterThanOrEqual(44)
            await shot(page,"phone-menu")
            await cache.click()
            await expect(modal.getByRole("button",{name:"同步回电脑"})).toBeVisible()
            await expect(modal.getByText("解锁后查看待同步条数")).toBeVisible()
            await expect(modal.getByLabel("课程缓存口令")).not.toHaveAttribute("placeholder",/本页已解锁/)
            await modal.getByLabel("独立离线口令").scrollIntoViewIfNeeded()
            await shot(page,"phone-pack")
            await modal.getByRole("button",{name:"关闭",exact:true}).click()
            if (!await menu.isVisible()) await button(page,"切换课程").click()
          }
          await cache.click()
        }else await manage()
        await expect(modal.getByText("更新缓存")).toBeVisible()
        expect(await modal.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
        await page.waitForLoadState("networkidle")
        await shot(page,"online-"+width+"-"+uiScale+"-"+themeMode)
      }
    }
    // Evict exactly one object and leave an orphan, as after an interrupted tab.
    await page.evaluate(async()=>{
      const name=(await caches.keys()).find(n=>n.startsWith("exam-reader-v1-")&&!n.startsWith("exam-reader-v1-hot-"))!
      const store=await caches.open(name)
      const victim=(await store.keys()).find(req=>!req.url.includes("/reader-"))!
      await store.delete(victim)
      await store.put("/__study__/orphan",new Response("test"))
    })
    expect(await update()).toHaveLength(1)
    const before=await inventory(page)
    expect(before.keys.some(url=>url.endsWith("orphan"))).toBe(false)
    expect(before.keys.filter(k=>!k.includes("/__study__/hot/"))).toHaveLength(10)
    await command("change")
    for(const scenario of ["network","delay","quota"]){
      fail=scenario
      if(scenario==="quota")await page.evaluate(()=>{
        const put=Cache.prototype.put
        Cache.prototype.put=async function(){Cache.prototype.put=put;throw new DOMException("full","QuotaExceededError")}
      })
      await save()
      if(scenario==="delay"){
        await expect.poll(()=>delayed).toBe(true)
        await button(page,"取消缓存").click()
      }
      await expect(status).toContainText("未替换旧版")
      expect(await inventory(page)).toEqual(before)
    }
    fail=""
    expect((await update()).map(r=>r.name)).toEqual(["notes"])
    offline=true
    await context.setOffline(true)
    const cold=await context.newPage()
    cold.setDefaultTimeout(6000)
    await cold.goto(origin)
    await cold.reload()
    await expect(cold.locator("main")).toContainText("离线下载 → 清空本机全部离线缓存并重设")
    await expect(cold.locator("main")).toContainText("离线下载 → 清除本机暂存包并重设")
    await expect(cold.locator("main")).toContainText("电脑原资料和暂存包不受影响")
    await expect(cold.locator("main")).toContainText("未同步的评分和笔记修改会丢失，电脑原资料和整课只读缓存不受影响")
    await expect(button(cold,"解锁暂存包")).toBeVisible()
    await shot(cold,"rescue")
    await cold.getByPlaceholder("课程缓存口令").fill("incorrect password")
    await button(cold,"解锁只读课程").click()
    await expect(cold.locator("main")).toContainText("无法解锁")
    await expect(button(cold,"biology.pdf")).toHaveCount(0)
    const unlock=async(tab:Page)=>{
      await tab.getByPlaceholder("课程缓存口令").fill(pass)
      await button(tab,"解锁只读课程").click()
      await expect(button(tab,"biology.pdf")).toBeVisible()
    }
    await unlock(cold)
    for(const [width,height] of [[390,844],[412,860],[1180,820],[1440,900]]){
      await cold.setViewportSize({width,height})
      for(const colorScheme of ["light","dark"] as const){
        await cold.emulateMedia({colorScheme})
        await shot(cold,"cold-"+width+"-"+colorScheme)
      }
    }
    await cold.setViewportSize({width:390,height:844})
    for(const [name,text] of [["biology.pdf","1 / 1"],["思维导图","叶绿体"],["闪卡","Photosynthesis"],
      ["已保存笔记","光合作用笔记修订"],["随堂测验","光合作用的产物"],["错题","植物呼吸"],["精讲报告","光照强度影响光合速率"],
      ["收藏","碳循环"],["Biology chat","叶片中的气孔"]]){
      await button(cold,name).click()
      await expect(cold.locator("main")).toContainText(text)
      if(name==="biology.pdf")expect(await cold.locator("canvas").evaluate(el=>{
        const canvas=el as HTMLCanvasElement
        return canvas.getContext("2d")!.getImageData(0,0,canvas.width,canvas.height).data.some((v,i)=>i%4===0&&v<120)
      })).toBe(true)
      if(name==="思维导图"){
        await expect(cold.locator("article svg path")).toHaveCount(5)
        await expect(cold.locator("article svg rect")).toHaveCount(6)
      }
      if(name==="biology.pdf" || name==="已保存笔记"){
        const stage=cold.locator("[data-document-pinch]")
        const control=button(cold,"‹ 课程目录")
        const box=await control.boundingBox()
        await gesture(cold,stage,"pinch")
        await expect(stage).toHaveAttribute("data-document-scale",/^2/)
        expect(await control.boundingBox()).toEqual(box)
        await shot(cold,"zoom-"+name)
        await stage.dblclick({position:{x:45,y:30}})
        await expect(stage).toHaveAttribute("data-document-scale","1")
      }
      if(name==="闪卡"){
        await cold.locator("summary").click()
        await expect(cold.locator("main")).toContainText("Light")
      }
      await shot(cold,"read-"+name)
      await button(cold,"‹ 课程目录").click()
    }
    offline=false
    await context.setOffline(false)
    let confirmClear=false
    const confirmations:string[]=[]
    page.on("dialog",dialog=>{
      confirmations.push(dialog.message())
      return confirmClear ? dialog.accept() : dialog.dismiss()
    })
    const beforeClear=await inventory(page)
    await button(page,"清空本机全部离线缓存并重设").click()
    expect(confirmations.at(-1)).toContain("暂存包不受影响")
    expect(await inventory(page)).toEqual(beforeClear)
    confirmClear=true
    const empty=async()=>expect.poll(()=>inventory(page)).toEqual({versions:[],keys:[]})
    for(const name of ["清理本课","清空本机全部离线缓存并重设"]){
      await button(page,name).click()
      await expect(status).toContainText("已清除")
      await empty()
      expect(await snapshot()).toBe(savedPack)
      await update()
    }
    await expect(cold.locator("main")).toContainText("已锁定")
    await button(page,"关闭").click()
    const prior=await inventory(page)
    await manage()
    const homePack=modal.locator(".sn-offline-pack")
    const clearPack=homePack.getByRole("button",{name:"清除本机暂存包并重设"})
    confirmClear=false
    await clearPack.click()
    await expect.poll(()=>confirmations.at(-1)).toContain("未同步的评分和笔记修改将永久丢失")
    await expect(clearPack).toBeEnabled()
    expect(await snapshot()).toBe(savedPack)
    expect(await inventory(page)).toEqual(prior)
    confirmClear=true
    await clearPack.click()
    await expect.poll(snapshot).toBeNull()
    expect(await inventory(page)).toEqual(prior)
    // Stage a changed note in another tab before this tab signs out.
    const peer=await context.newPage()
    await peer.goto(origin)
    await expect(button(peer,"切换课程")).toBeVisible()
    if(!await button(peer,"离线下载").isVisible())await button(peer,"课程首页").click()
    await button(peer,"离线下载").click()
    await peer.getByLabel("课程缓存口令").fill(pass)
    await command("change")
    fail="delay"
    delayed=false
    await button(peer,"更新缓存").click()
    await expect.poll(()=>delayed).toBe(true)
    await button(page,"关闭").click()
    await button(page,"设置").click()
    await page.getByText("工作区与账号",{exact:true}).first().click()
    await button(page,"退出登录并撤销会话").click()
    await expect(button(page,"登录")).toBeVisible()
    await empty()
    await expect(peer.getByRole("dialog",{name:"离线下载"})).toHaveCount(0)
    await peer.close()
    fail=""
    await login()
    await manage()
    await update()
    // This single-account stress run opens many pages and repeats whole-course
    // refreshes. Let the real gateway's one-minute business quota roll over
    // before the identity cases, without changing its production limits.
    await new Promise(resolve=>setTimeout(resolve,61000))
    // The personal gateway has one owner. Only replace /auth/me to exercise
    // browser identity transitions. Never serve a business response to the substitute.
    for(const change of ["workspace","account"]){
      const other=await context.newPage()
      await other.route("**/api/v1/notebooks**",route=>route.abort())
      await other.route("**/auth/me",async route=>{
        const response=await route.fetch({maxRedirects:0})
        const identity=await response.json()
        if(change==="workspace")identity.workspace_id="b".repeat(64)
        else identity.account_id=identity.name="bob"
        await route.fulfill({json:identity})
      })
      const previous=await page.evaluate(()=>localStorage.getItem("exam.reader.v1"))
      await other.goto(origin)
      await expect.poll(()=>page.evaluate(()=>localStorage.getItem("exam.reader.v1"))).not.toEqual(previous)
      await empty()
      await other.close()
      await page.reload()
      await expect(button(page,"切换课程")).toBeVisible()
      await manage()
      await update()
    }
    // Denied validation cannot fall back to saved content.
    await page.route("**/forge/mindmaps",route=>route.fulfill({status:403}),{times:1})
    await save()
    await empty()
    await page.reload()
    await expect(button(page,"切换课程")).toBeVisible()
    await manage()
    await update()
    await command("revoke")
    await save()
    await expect(button(page,"登录")).toBeVisible()
    await empty()
    expect(errors).toEqual([])
    console.log("verified conditional hits, eviction, cancel, network and quota, 9 offline resources, clear, logout during staging, account/workspace transition, 403 and revoked session")
  }catch(e){await shot(page,"failure").catch(()=>{});throw e}
  finally{
    if(server.exitCode===null){
      const exited=once(server,"exit")
      server.stdin.end("stop\n")
      await exited
    }
  }
})
