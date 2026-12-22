import {test,expect} from "@playwright/test"
import {randomUUID} from "node:crypto"
import {seedRows} from "./seed-rows"

for(const width of [310,390,1180,1440])test("成果行高与时间基线 "+width,async({page,request,baseURL},info)=>{
  const title="成果"+width
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await(await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  for(const model of ["","mock-lite","mock-model-name-long-long"]){
    seedRows(info,"INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at) VALUES (?,?,'mindmap',?,?,?,datetime('now'),datetime('now'))",
      [randomUUID(),id,model?"经济学概论与消费者行为分析".repeat(4):"市场调研","# 研究",JSON.stringify({model})])
  }
  await page.setViewportSize({width,height:width===1440?900:width===1180?800:844})
  await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode,uiScale:1.25})),width===390||width===1180?"dark":"light")
  await page.goto(width===1440?"/":"/?preview=fusion")
  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  await page.getByRole("button",{name:title,exact:true}).click()
  if(width!==1440)await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).click()
  const cards=page.locator('[data-forge-feed-kind="mindmap"]:visible')
  await expect(cards).toHaveCount(3)
  await expect(cards.locator(".sn-forge-feed-model")).toHaveCount(2)
  await page.evaluate(()=>document.fonts.ready)
  await cards.first().scrollIntoViewIfNeeded()
  await page.screenshot({path:info.outputPath("feed.png")})
  const metrics=await cards.evaluateAll(els=>els.map(el=>{
    const r=el.getBoundingClientRect()
    const time=el.querySelector(".sn-forge-feed-time")!
    const marker=document.createElement("span")
    marker.style.display="inline-block"
    time.append(marker)
    const baseline=marker.getBoundingClientRect().bottom-r.top
    marker.remove()
    return {height:r.height,baseline,overflow:el.scrollWidth-el.clientWidth,font:getComputedStyle(time).fontSize}
  }))
  console.log(width,metrics)
  for(const row of metrics){
    expect(Math.abs(row.height-metrics[0].height)).toBeLessThan(1)
    expect(Math.abs(row.baseline-metrics[0].baseline)).toBeLessThan(1)
    expect(row.overflow).toBeLessThanOrEqual(1)
  }
})
