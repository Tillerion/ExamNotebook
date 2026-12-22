import {randomUUID} from "node:crypto"
import {seedRows} from "./seed-rows"
import {test,expect,type Locator} from "@playwright/test"

async function centers(buttons:Locator){
  const metrics=await buttons.evaluateAll(els=>els.map(el=>{
    const range=new Range()
    range.selectNodeContents(el.querySelector("span:not([aria-hidden])")!)
    const r=el.getBoundingClientRect(),t=range.getBoundingClientRect()
    const check=el.querySelector("span[aria-hidden]")!.getBoundingClientRect()
    return {text:range.toString(),selected:el.getAttribute("aria-pressed")==="true",
      offset:Math.abs((t.left+t.right-r.left-r.right)/2),gap:check.left-t.right,overflow:el.scrollWidth-el.clientWidth}
  }))
  console.log(JSON.stringify(metrics))
  for(const state of [true,false])expect(metrics.some(m=>m.selected===state)).toBeTruthy()
  for(const m of metrics){
    expect(m.offset).toBeLessThanOrEqual(1)
    expect(m.gap).toBeGreaterThanOrEqual(0)
    expect(m.overflow).toBeLessThanOrEqual(1)
  }
}
for(const width of [310,390,1180,1440])test("选项中心 "+width,async({page,request,baseURL},info)=>{
  const title="选项"+width
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await(await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  seedRows(info,"INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at) VALUES (?,?,'mindmap',?,?,'{}',datetime('now'),datetime('now'))",[randomUUID(),id,title,"# 根节点"])
  await page.setViewportSize({width,height:width===1440?900:width===1180?800:844})
  await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),width===390||width===1180?"dark":"light")
  const btn=(name:string)=>page.getByRole("button",{name,exact:true}).first()
  await page.goto(width===1440?"/":"/?preview=fusion")
  await btn("切换课程").click()
  await btn(title).click()
  await btn("设置").click()
  await page.getByRole("tab",{name:/外观/}).first().click()
  const options=page.locator(".sn-appearance-grid .sn-segmented button[aria-pressed]:visible")
  await expect(page.getByRole("group",{name:"阅读背景"}).getByRole("button")).toHaveCount(4)
  await expect(page.getByRole("group",{name:"主题模式"}).getByRole("button")).toHaveCount(3)
  await page.waitForTimeout(350)
  await page.screenshot({path:info.outputPath("settings.png")})
  await centers(options)
  if(width!==1440){
    await btn("关闭设置").click()
    await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).click()
    await expect(page.locator(".sn-forge-feed-item:visible").first()).toBeVisible()
    await btn("筛选成果").click()
    const choices=page.locator("dialog .choice-rows button")
    await expect(choices.first()).toBeVisible()
    await page.waitForTimeout(250)
    await page.screenshot({path:info.outputPath("filter.png")})
    await centers(choices)
  }
})
