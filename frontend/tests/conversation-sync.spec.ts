import {expect,type Page} from "@playwright/test"
import {randomUUID} from "node:crypto"
import {testWithMockChat} from "./mock-openai-sse"

const test=testWithMockChat("双端离线",Array(46).fill("同库回答。\n\n"))
const btn=(p:Page,name:string)=>p.getByRole("button",{name,exact:true}).first()
const input=(p:Page)=>p.locator(".sn-journal-composer-input:visible").first()
const box=(p:Page)=>p.locator(".sn-journal-messages-wrap:visible").first()
const drawer=(p:Page)=>p.getByTestId("left-conversations-drawer")
async function enter(p:Page,title:string){
  await btn(p,"切换课程").click()
  await btn(p,title).click()
}
async function ask(p:Page,q:string){
  await input(p).fill(q)
  await p.locator(".sn-composer-send-btn:visible").click()
  await expect(input(p)).toHaveValue("",{timeout:12000})
  await expect(box(p)).toContainText(q)
}

test("同库手机续问，电脑恢复、历史与手动同步保留阅读位置和草稿",async({page:a,browser,baseURL,request,upstream})=>{
  test.setTimeout(60000)
  const title="同步"+randomUUID().slice(0,6)
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const list="/api/v1/notebooks/"+id+"/conversations"
  await request.post(list,{headers,data:{title:"原有对话"}})
  await a.setViewportSize({width:1440,height:900})
  await a.goto("/")
  await enter(a,title)
  await a.getByRole("tab",{name:/^对话/}).first().click()
  await drawer(a).getByRole("button",{name:/原有对话/}).click()
  await input(a).fill("未发草稿")
  const b=await browser.newPage({viewport:{width:390,height:844},hasTouch:true,baseURL})
  try{
    await b.goto("/?preview=fusion")
    await enter(b,title)
    await expect(input(b)).toBeVisible()
    // The previous tab can stay interactive while the new conversation POST is pending.
    const created=b.waitForResponse(r=>r.url().endsWith(list) && r.request().method()==="POST")
    await btn(b,"新建对话").click()
    const thread=b.locator('[data-conversation-id="'+(await (await created).json()).id+'"]:visible')
    await thread.getByTestId("composer-sources-trigger").click()
    await b.getByRole("radio",{name:"自由问答"}).click()
    await btn(b,"关闭资料选择菜单").click()
    let rechecks=0
    const sending=ask(b,"手机第一问")
    await expect(b.getByTestId("turn-streaming-preview").first()).toBeVisible()
    b.on("request",r=>{if(r.url().endsWith("/messages"))rechecks++})
    await b.evaluate(()=>window.dispatchEvent(new Event("focus")))
    await b.waitForTimeout(180)
    expect(rechecks).toBe(0)
    await expect(input(b)).toBeDisabled()
    await sending
    await expect.poll(()=>rechecks).toBe(1)
    await expect.poll(async()=>JSON.stringify(await (await request.get(list)).json())).toContain("手机第一问")
    await a.evaluate(()=>window.dispatchEvent(new Event("focus")))
    await expect(drawer(a)).toContainText("手机第一问")
    await expect(input(a)).toHaveValue("未发草稿")
    await expect(box(a)).not.toContainText("手机第一问")
    await drawer(a).getByRole("button",{name:/手机第一问/}).click()
    await expect(box(a)).toContainText("同库回答")
    await input(a).fill("继续留着")
    await box(a).evaluate(el=>el.scrollTop=120)
    await expect(btn(a,"滚动到最新消息")).toBeVisible()
    await ask(b,"手机第二问")
    let count=0
    a.on("request",r=>{if(r.url().endsWith("/messages"))count++})
    await a.evaluate(()=>{
      document.dispatchEvent(new Event("visibilitychange"))
      window.dispatchEvent(new Event("online"))
      window.dispatchEvent(new Event("focus"))
    })
    await expect(box(a)).toContainText("手机第二问")
    expect(count).toBe(1)
    await expect(input(a)).toBeFocused()
    expect(await box(a).evaluate(el=>el.scrollTop)).toBe(120)
    await ask(b,"手机第三问")
    await a.route("**/messages",route=>route.abort(),{times:1})
    await Promise.all([a.waitForEvent("requestfailed",r=>r.url().endsWith("/messages")),btn(a,"刷新同步").click()])
    await expect(box(a)).toContainText("手机第二问")
    await btn(a,"刷新同步").click()
    await expect(box(a)).toContainText("手机第三问")
    for(const event of ["online","visibilitychange","history"]){
      const done=a.waitForResponse(r=>r.url().endsWith("/messages"))
      if(event==="history")await btn(a,"会话列表").click()
      else await a.evaluate(name=>(name==="online"?window:document).dispatchEvent(new Event(name)),event)
      await done
    }
    for(const q of ["手机第一问","手机第二问","手机第三问"])await expect(box(a).getByText(q,{exact:true})).toHaveCount(1)
    await expect(input(a)).toHaveValue("继续留着")
    // A stalled response must not win over a later read, in the same conversation.
    let release!:()=>void, ready!:()=>void
    const held=new Promise<void>(resolve=>release=resolve)
    const captured=new Promise<void>(resolve=>ready=resolve)
    let delivered!:()=>void
    const settled=new Promise<void>(resolve=>delivered=resolve)
    await a.route("**/messages",async route=>{
      const response=await route.fetch()
      const rows=await response.json()
      ready()
      await held
      await route.fulfill({response,json:[{...rows[0],content_json:{text:"迟到覆盖"}}]}).catch(()=>{})
      delivered()
    },{times:1})
    await btn(a,"刷新同步").click()
    await captured
    const next=a.waitForResponse(r=>r.url().endsWith("/messages"))
    await btn(a,"刷新同步").click()
    await next
    release()
    await settled
    await expect(box(a)).not.toContainText("迟到覆盖")
    expect(upstream.requests).toHaveLength(3)
    expect(await box(a).evaluate(el=>el.scrollTop)).toBe(120)
  }finally{await b.close()}
})
