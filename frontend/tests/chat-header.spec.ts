import {test,expect} from "@playwright/test"
import {randomUUID} from "node:crypto"
import {seedRows} from "./seed-rows"

for(const width of [390,412])test.describe("手机 "+width,()=>{
  test.use({hasTouch:true,isMobile:true,viewport:{width,height:844},reducedMotion:width===412?"reduce":"no-preference"})
  test("活动对话仅纵向滑动收起顶栏",async({page,request,baseURL},info)=>{
    const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
    const title="微积分 "+width
    const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
    const cid=randomUUID()
    seedRows(info,"INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",[cid,id,"求导"])
    const text="|函数".repeat(10)+"|\n"+"|---".repeat(10)+"|\n"+("|复合函数求导".repeat(10)+"|\n").repeat(7)+"\n"+"复合函数的导数等于外层导数乘内层导数。\n\n".repeat(70)
    seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",[randomUUID(),cid,JSON.stringify({text})])
    await page.addInitScript(()=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode:"system"})))
    const capture=async(state:string)=>{
      for(const colorScheme of ["light","dark"] as const){
        await page.emulateMedia({colorScheme})
        await expect(page.locator("html")).toHaveAttribute("data-theme",colorScheme)
        await page.screenshot({path:info.outputPath(state+"-"+colorScheme+".png"),animations:"disabled"})
      }
    }
    await page.goto("/?preview=fusion")
    await page.getByRole("button",{name:"切换课程",exact:true}).click()
    await page.getByRole("button",{name:title,exact:true}).click()
    const list=page.locator(".sn-journal-messages-wrap:visible").first()
    const input=page.locator(".sn-journal-composer-input:visible").first()
    const reveal=page.getByRole("button",{name:"显示对话顶栏"})
    const top=page.getByRole("button",{name:"切换课程",exact:true})
    await expect(list).toContainText("导数")
    await input.fill("草稿")
    await input.blur()
    const cdp=await page.context().newCDPSession(page)
    const swipe=async(dx:number,dy:number)=>{
      for(let n=0;n<=10;n++){
        await cdp.send("Input.dispatchTouchEvent",{type:n?"touchMove":"touchStart",touchPoints:[{x:210+dx*n/10,y:360+dy*n/10,id:1}]})
        await page.waitForTimeout(28)
      }
      await page.waitForTimeout(110)
      await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]})
      await page.waitForTimeout(320)
    }
    await list.evaluate(el=>el.scrollTop=0)
    await page.waitForTimeout(250)
    await swipe(-140,-8)
    await expect(top).toBeVisible()
    await list.evaluate(el=>el.scrollTop=900)
    await swipe(0,-22)
    await expect(top).toBeVisible()
    await swipe(0,-177)
    await expect(reveal).toBeVisible()
    await capture("hidden")
    await swipe(0,130)
    await expect(top).toBeVisible()
    await swipe(0,-155)
    const pos=()=>list.evaluate(el=>el.scrollTop)
    const y=await pos()
    await reveal.tap()
    await expect(top).toBeVisible()
    await page.waitForTimeout(280)
    expect(await pos()).toBe(y)
    await swipe(0,-155)
    await input.focus()
    await expect(top).toBeVisible()
    await page.setViewportSize({width,height:536})
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-keyboard-open","")
    await expect(input).toBeInViewport()
    await page.setViewportSize({width,height:844})
    await expect(page.locator(".sn-workspace")).not.toHaveAttribute("data-keyboard-open","")
    await input.blur()
    await swipe(0,-155)
    await expect(reveal).toBeVisible()
    await page.setViewportSize({width:844,height:width})
    await expect(top).toBeVisible()
    await page.setViewportSize({width,height:844})
    await swipe(0,-155)
    await page.getByRole("button",{name:"滚动到最新消息"}).tap()
    await expect(top).toBeVisible()
    await expect(input).toHaveValue("草稿")
    await capture("shown")
    await cdp.detach()
  })
})
