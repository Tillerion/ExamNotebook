import {execFileSync} from "node:child_process"
import {existsSync,readFileSync} from "node:fs"
import {randomUUID} from "node:crypto"
import {fileURLToPath} from "node:url"
import {expect,test,type TestInfo} from "@playwright/test"
import {join} from "node:path"

test("工作台导航、设置、偏好和用户主动更新",async ({page,request,baseURL},info)=>{
 test.setTimeout(process.env.EXAM_FIX_OUTPUT ? 125000 : 60000)
 page.setDefaultTimeout(4500)
 const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
 const post=async(path:string,data:object)=>{
   const res=await request.post("/api/v1/"+path,{headers,data})
   expect(res.ok(),await res.text()).toBeTruthy()
   return res.json()
 }
 const provider=await post("providers",{preset_id:"deepseek",name:"课程助手 · 本地模拟",api_key:"synthetic",base_url:"http://127.0.0.1:1/v1"})
 expect((await request.put("/api/v1/providers/slots",{headers,data:{slots:[{slot:"chat",provider_id:provider.id,model_id:"deepseek-flash"}]}})).ok()).toBeTruthy()
 const nb=await post("notebooks",{title:"微观经济学 · 单元复习"})
 const exam=seedExam(info,nb.id)
 for(const title of ["供需精讲","市场结构"]){
   const book=randomUUID(),chapter=randomUUID()
   seedRows(info,"INSERT INTO forge_books (id,notebook_id,title,status,created_at,updated_at) VALUES (?,?,?,'completed',datetime('now'),datetime('now'))",[book,nb.id,title])
   seedRows(info,"INSERT INTO forge_book_chapters (id,book_id,notebook_id,chapter_index,title,status,created_at,updated_at) VALUES (?,?,?,1,?,'ready',datetime('now'),datetime('now'))",[chapter,book,nb.id,title+"概述"])
   seedRows(info,"INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,content_json,created_at,updated_at) VALUES (?,?,?,?,0,'intro',?,datetime('now'),datetime('now'))",[randomUUID(),chapter,book,nb.id,JSON.stringify({summary_markdown:"需求曲线反映在各个价格下的购买意愿。"})])
   seedRows(info,"INSERT INTO forge_book_blocks (id,chapter_id,book_id,notebook_id,block_index,block_type,content_json,created_at,updated_at) VALUES (?,?,?,?,1,'concept',?,datetime('now'),datetime('now'))",[randomUUID(),chapter,book,nb.id,JSON.stringify({markdown:"~~~mermaid\nflowchart LR\n A[市场价格上升] --> B[需求量下降] --> C[总收益变化]\n B --> D[价格弹性]\n~~~\n\n~~~chart\n"+JSON.stringify({type:"line",title:"需求量变化",categories:["低价","高价"],series:[{name:"销量",values:[30,10]}]})+"\n~~~\n\n"+"价格弹性衡量需求量对价格变动的敏感程度。需求富有弹性时，价格上升会使总收益下降。\n\n".repeat(48)})])
 }
 const path="notebooks/"+nb.id+"/conversations"
 const chat=await post(path,{title:"需求弹性与均衡价格"})
 const output=process.env.EXAM_POLISH_OUTPUT
 const shot=async(name:string)=>{
   if(output){
    await page.evaluate(()=>document.fonts.ready)
    await page.waitForTimeout(380)
    await page.screenshot({path:join(output,name+".png"),animations:"disabled"})
   }
 }
 const click=(text:string)=>page.getByText(text,{exact:true}).filter({visible:true}).first().click()
 const nav=(name:string)=>page.locator(".sn-settings-nav-btn").filter({hasText:name}).click()
 const close=()=>page.getByLabel("关闭设置").click()
 const settings=()=>page.locator(".sn-settings-trigger").click()
 await page.setViewportSize({width:1550,height:1020})
 await page.route("**/api/v1/system/check-update",r=>r.fulfill({json:{tag:"v1.0.4",name:"新版",body:"模拟更新说明"}}))
 page.on("pageerror",e=>console.log(e.message))
 // Exercise the desktop preferences transport without exposing a native host bridge.
 await page.addInitScript(()=>Object.defineProperty(window,"__examNotebookDesktop",{value:true}))
 await page.goto("/")
 await page.getByRole("button",{name:"切换课程",exact:true}).click()
 await page.getByRole("button",{name:nb.title,exact:true}).click()
 await page.getByRole("tab",{name:/^对话/}).click()
 await page.locator('[data-conversation-row-id="'+chat.id+'"]').click()
 const input=page.getByLabel("输入课程问题")
 await input.fill("价格上升时，为什么总收益有时反而下降？")
 await settings()
 await expect(page.getByTestId("composer-model-trigger")).not.toContainText(provider.name)
 await click("钴海蓝")
 const evidence=process.env.EXAM_FIX_OUTPUT
 if(evidence){
   for(const theme of ["浅色","深色"]){
     await nav("外观与阅读")
     await click(theme)
     await close()
     const capture=async(name:string)=>{
       await page.waitForTimeout(900)
       await page.screenshot({path:join(evidence,theme+name+".png")})
     }
     await capture("home")
     await settings()
     for(const [i,item] of (await page.locator(".sn-settings-nav-btn").all()).entries()){
       await item.click()
       if(i===2)await page.locator(".sn-learning-save").scrollIntoViewIfNeeded()
       if(i===6 && theme==="深色")await expect(page.locator(".sn-skills-tabs")).toHaveCSS("background-color","rgb(23, 32, 32)")
       if(i===7){
         const toggle=page.getByRole("switch",{name:"启用代码配色"})
         await expect(toggle).toHaveCSS("width","40px")
         await toggle.click()
         await expect(toggle).not.toBeChecked()
         await toggle.click()
       }
       await capture(String(i))
       expect(await page.locator(".sn-settings-body").evaluate(e=>e.scrollWidth-e.clientWidth)).toBeLessThan(3)
     }
     await nav("学习偏好")
     await page.setViewportSize({width:390,height:844})
     await expect(page.locator(".sn-counts input")).toHaveCount(8)
     expect(await page.locator(".sn-counts").evaluate(e=>e.getBoundingClientRect().right)).toBeLessThanOrEqual(390)
     await page.setViewportSize({width:1550,height:1020})
     await nav("外观与阅读")
   }
 }
 await page.getByLabel("内容字号",{exact:true}).press("ArrowRight")
 await page.getByLabel("正文行距",{exact:true}).press("ArrowLeft")
 await page.getByLabel("内容字号",{exact:true}).press("ArrowLeft")
 for(let i=0;i<9;i++)await page.getByLabel("正文行距",{exact:true}).press("ArrowLeft")
 await expect(page.locator(".sn-study-slider output").last()).toHaveText("1.70 倍")
 await page.getByLabel("正文行距",{exact:true}).blur()
 await page.locator(".sn-settings-body").evaluate(el=>{el.scrollTop=0})
 await expect(page.locator(".sn-preference-head")).toBeInViewport({ratio:0.95})
 await shot("5b")
 await nav("快捷键")
 await page.getByLabel("录制新建对话").click()
 await page.keyboard.press("Alt+1")
 await expect(page.locator(".sn-keys [aria-invalid=true]")).toHaveCount(2)
 await page.getByLabel("录制新建对话").click()
 await page.keyboard.press("Alt+p")
 await shot("5a")
 await nav("工作区与账号")
 await shot("4a")
 await nav("帮助与版本")
 await shot("4b")
 await click("检查更新")
 await expect(page.getByText("模拟更新说明")).toBeVisible()
 await expect(page.getByText("前往 GitHub 下载")).toHaveAttribute("href","https://github.com/Tillerion/ExamNotebook/releases/tag/v1.0.4")
 await nav("学习偏好")
 await page.locator(".sn-learning .sn-choice").first().click()
 await click("直觉精讲")
 await page.getByLabel("举例与图示",{exact:true}).press("ArrowRight")
 await page.locator(".sn-learning textarea").fill("先用日常消费场景解释，再用公式检查结论。")
 await click("保存学习偏好")
 await expect(page.locator(".sn-learning [role=status]")).toHaveText("已保存")
 await shot("3a")
 await nav("课程规则")
 await page.locator(".sn-learning input").fill("使用教材中的点弹性公式，计算过程保留两位小数。")
 await page.locator(".sn-learning textarea").fill("每章复习结束时给一道自测题。")
 await click("保存课程规则")
 await expect(page.locator(".sn-learning [role=status]")).toHaveText("已保存")
 await shot("3b")
 const courseUrl="/api/v1/notebooks/"+nb.id+"/learning-settings"
 const readCourse=async()=> (await (await request.get(courseUrl)).json()).effective
 expect(await readCourse()).toMatchObject({explanation_style:"intuitive",examples:"more"})
 await page.locator(".sn-learning .sn-choice").press("Enter")
 await page.keyboard.press("ArrowDown")
 await page.keyboard.press("Enter")
 const savedCourse=page.waitForResponse(r=>r.url().endsWith(courseUrl)&&r.request().method()==="PUT")
 await click("保存课程规则")
 expect((await savedCourse).ok()).toBeTruthy()
 expect(await readCourse()).toMatchObject({explanation_style:"default",examples:"more"})
 await nav("模型与厂商")
 await page.locator(".sn-mhub-switch").first().waitFor()
 await shot("2a")
 await click("默认模型")
 await page.locator('[data-slot=chat] .sn-choice').click()
 await expect(page.locator(".sn-choice-list:popover-open")).toBeVisible()
 await shot("2b")
 await page.keyboard.press("Escape")
 await close()
 await page.getByTestId("composer-sources-trigger").click()
 await page.getByRole("radio",{name:"自由问答"}).click()
 await page.getByRole("button",{name:"关闭资料选择菜单"}).click()
 await expect(page.locator(".sn-home-collections button")).toHaveCount(4)
 await shot("1a")
 await page.locator(".sn-library-tabs").getByText("按类型").click()
 await expect(page.getByTestId("forge-library-view")).toBeVisible()
 await page.locator(".sn-library-tabs").getByText("我的文件夹").click()
 await expect(input).toHaveValue(/价格上升/)
 await click("新建文件夹")
 await page.getByLabel("文件夹名称").fill("期末重点")
 await click("创建")
 await page.getByText("期末重点").first().waitFor()
 const root="/api/v1/notebooks/"+nb.id+"/forge/"
 const folder=(await (await request.get(root+"folders/artifacts")).json()).folders[0]
 const assign=await request.patch(root+"artifacts/exam_paper/"+exam+"/folders",{headers,data:{add:[folder.id],remove:[]}})
 expect(assign.ok(),await assign.text()).toBeTruthy()
 await page.locator(".sn-library-tabs").getByText("全部").click()
 await page.locator(".sn-library-tabs").getByText("我的文件夹").click()
 await shot("1b")
 await click("期末重点")
 await expect(page.getByText("返回我的文件夹")).toBeVisible()
 await page.locator('[data-forge-feed-id="'+exam+'"]').click()
 await expect(page.getByTestId("exam-paper-sheet").filter({visible:true})).toBeVisible()
 await click("返回我的文件夹")
 await page.locator(".sn-quick-nav").getByText("教材").click()
 const books=page.getByRole("combobox",{name:"切换本课教材"}).filter({visible:true}).first()
 if(evidence){
   for(const theme of ["深色","浅色"]){
     if(theme==="浅色"){await settings();await nav("外观与阅读");await click(theme);await close()}
     await page.locator(".sn-book-col-flow canvas").first().waitFor({state:"attached"})
     await page.waitForTimeout(1600)
     await page.screenshot({path:join(evidence,theme+"before.png")})
     const next=page.getByTestId("book-page-next-btn").filter({visible:true}).first()
     await page.evaluate(()=>{
       document.addEventListener("animationstart",function record(event){
         if(event.animationName!=="snBookCoverInNext")return
         document.removeEventListener("animationstart",record)
         const animations=document.getAnimations().filter(a=>a instanceof CSSAnimation && a.animationName.startsWith("snBookCover"))
         const sample=()=>{
           if(Number(animations[0]?.currentTime)<32)return requestAnimationFrame(sample)
           for(const animation of animations)animation.pause()
         }
         sample()
       })
     })
     await next.click()
     await page.waitForSelector(".sn-book-turn-sheet svg[id^=sn-snap-]",{state:"attached",timeout:500})
     await page.waitForFunction(()=>document.getAnimations().some(a=>a instanceof CSSAnimation && a.animationName==="snBookCoverInNext" && a.playState==="paused"),undefined,{timeout:500})
     const metrics=await page.evaluate(()=>{
       const svg=document.querySelector(".sn-book-turn-sheet svg[id^=sn-snap-]")!
       const node=svg.querySelector(".node rect")!
       const anim=document.getAnimations().find(a=>a instanceof CSSAnimation && a.animationName==="snBookCoverInNext")!
       const canvas=document.querySelector<HTMLCanvasElement>(".sn-book-turn-sheet canvas")!
       const original=Array.from(document.querySelectorAll<HTMLCanvasElement>(".sn-book-col-flow canvas")).find(el=>!el.closest(".sn-book-turn-sheet"))!
       return {pixels:canvas.toDataURL()===original.toDataURL(),bytes:canvas.toDataURL().length,time:anim.currentTime,duration:anim.effect?.getTiming().duration,root:svg.id,
         stroke:getComputedStyle(node).stroke,fill:getComputedStyle(node).fill,
         paper:getComputedStyle(svg).getPropertyValue("--sn-book-paper-subtle")}
     })
     console.log(theme,JSON.stringify(metrics))
     expect(metrics.pixels).toBe(true)
     expect(metrics.bytes).toBeGreaterThan(2000)
     expect(metrics.duration).toBe(260)
     expect(metrics.stroke).not.toBe("rgb(0, 0, 0)")
     await page.screenshot({path:join(evidence,theme+"mid.png")})
     await expect(page.locator(".sn-book-turn-sheet")).toHaveCount(1,{timeout:100})
     await page.waitForTimeout(400)
     await page.getByTestId("book-page-prev-btn").filter({visible:true}).first().click()
     await page.waitForTimeout(400)
   }
 }
 await books.click()
 await shot("1c")
 const choices=page.locator(".sn-choice-list:popover-open [role=option]")
 await expect(choices).toHaveCount(2)
 const next=page.locator('.sn-choice-list:popover-open [aria-selected=false]').first()
 const wanted=(await next.innerText()).split(" · ")[0]
 await next.click()
 await expect(books).toContainText(wanted)
 await page.keyboard.press("Alt+p")
 await expect(page.getByLabel("输入课程问题").filter({visible:true})).toHaveValue("")
 await expect.poll(async()=> (await (await request.get("/api/v1/"+path)).json()).length).toBe(2)
 await expect.poll(async()=> (await (await request.get("/api/v1/settings/desktop-preferences")).json()).preferences?.shortcuts?.chat).toBe("Alt+P")
 await page.getByLabel("输入课程问题").filter({visible:true}).blur()
 await page.keyboard.press("Alt+4")
 await expect.poll(async()=> (await (await request.get("/api/v1/"+path)).json()).length,{timeout:5000}).toBe(1)
 expect((await (await request.get("/api/v1/"+path)).json())[0].id).toBe(chat.id)
 await page.reload()
 await page.locator(".sn-quick-nav").getByText("教材").click()
 await expect(books).toContainText(wanted)
 await page.keyboard.press("Alt+Shift+d")
 await page.setViewportSize({width:390,height:844})
 await shot("mobile")
})
function seedRows(info: TestInfo, sql: string, parameters: unknown[]) {
  const sandbox = info.config.metadata.storageSandbox as string
  const configRoot = join(sandbox, "workspace-config")
  const location = join(configRoot, "workspace-location.json")
  const root = existsSync(location) ? JSON.parse(readFileSync(location, "utf-8")).path : join(configRoot, "workspace")
  const database = join(root, "workspace.sqlite3")
  execFileSync(fileURLToPath(new URL("../../.venv/Scripts/python.exe", import.meta.url)), [
    "-c", "import json,sqlite3,sys; data=json.load(sys.stdin); db=sqlite3.connect(sys.argv[1]); db.execute(data[0],data[1]); db.commit()",
    database,
  ], { input: JSON.stringify([sql, parameters]), env: { ...process.env, PYTHONUTF8: "1" } })
}

function seedExam(info: TestInfo, notebookId: string) {
  const id = randomUUID()
  seedRows(info, `INSERT INTO forge_assets
    (id, notebook_id, kind, title, content_markdown, config_json, created_at, updated_at)
    VALUES (?, ?, 'exam_paper', '验收样卷', ?, ?, datetime('now'), datetime('now'))`,
  [id, notebookId, "# 验收样卷\n\n## 一、单项选择题\n\n**1.** 哪个值最大？\n\nA. 1\n\nB. 2\n\n## 参考答案\n\n**1.** 答案：B",
    JSON.stringify({ exam_style: "standard", answer_mode: "blank_plus_key", smart_whitespace: "standard" })])
  return id
}
