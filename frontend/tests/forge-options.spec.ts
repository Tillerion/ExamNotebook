import {test,expect} from "@playwright/test"
import fs from "node:fs"

for(const width of [390,412])for(const [kind,button] of Object.entries({
  "study-book":"book-generate-outline-btn","exam-paper":"exam-generate-btn",quiz:"quiz-generate-btn",
  flashcards:"flashcard-generate-btn",mindmap:"mindmap-generate-btn",report:"report-generate-btn",
  slides:"ppt-generate-btn",audio:"audio-generate-btn","interactive-html":"html-create-submit"
}))test("生成配置 "+kind+" "+width,async({page,request,baseURL},info)=>{
  page.setDefaultTimeout(3200)
  const title="学习规划 "+kind+" "+width
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const path="/api/v1/notebooks/"+id
  const file=await (await request.post(path+"/sources",{headers,multipart:{file:{name:"高数.md",mimeType:"text/markdown",buffer:Buffer.from("# 高数\n极限与连续、导数与微分。")}}})).json()
  const model={key:"fixture",provider_kind:"hub",provider_id:"fixture",provider_name:"模拟",model_id:"fixture",display_name:"本机",reasoning_efforts:[]}
  await page.route("**/api/v1/forge/models*",r=>r.fulfill({json:{available:true,default_key:"fixture",models:[model]}}))
  await page.route("**/api/v1/forge/tts/options*",r=>r.fulfill({json:{default_key:"voice",models:[{...model,key:"voice",engine:"openai_compat",speed_min:.5,speed_max:2,voices:[{id:"a",label:"甲"},{id:"b",label:"乙"}]}]}}))
  const bodies:unknown[]=[]
  await page.route("**"+path+"/forge/**",r=>{
    if(r.request().method()!=="POST")return r.continue()
    bodies.push(JSON.parse(JSON.stringify(r.request().postDataJSON()).replaceAll(title,"学习规划 "+kind).replaceAll(file.id,"source").replaceAll(id,"course")))
    return r.fulfill({status:422,json:{detail:"请检查补充要求"}})
  })
  await page.setViewportSize({width,height:844})
  await page.addInitScript(()=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode:"system"})))
  await page.goto("/?preview=fusion")
  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  await page.getByRole("button",{name:title,exact:true}).click()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).click()
  await page.locator(".fusion-add:visible").first().click()
  const names:Record<string,string>={"study-book":"精讲教材","exam-paper":"模拟试卷",flashcards:"记忆卡",quiz:"随堂测验",mindmap:"思维导图",report:"精选报告",slides:"教学 PPT",audio:"音频概览","interactive-html":"交互网页"}
  await page.getByRole("dialog",{name:"新建 Forge"}).getByRole("button",{name:names[kind]}).click()
  const form=page.locator(".sn-plan-form:visible").first()
  const submit=form.getByTestId(button)
  await expect(submit).toBeEnabled({timeout:3500})
  const more=form.locator(".sn-custom-options")
  await expect(more).toHaveJSProperty("open",false)
  await expect(more.locator("summary span")).toHaveCount(0)
  expect(await form.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  for(const colorScheme of ["light","dark"] as const){
    await page.emulateMedia({colorScheme})
    await expect(page.locator("html")).toHaveAttribute("data-theme",colorScheme)
    await page.screenshot({path:info.outputPath(kind+"-"+colorScheme+".png"),animations:"disabled"})
  }
  await submit.click()
  const source=form.getByRole("checkbox",{name:"高数.md"})
  await expect(source).toBeVisible()
  expect(bodies.length).toBe(0)
  await source.check()
  for(const i of [0,1]){
    if(i){
      const prompt=more.locator("textarea").last()
      await prompt.fill("强化极限")
      await more.locator("summary").click()
      await expect(more).toHaveJSProperty("open",false)
      await expect(more.locator("summary span").first()).toBeVisible()
      await expect(prompt).toHaveValue("强化极限")
    }
    await submit.click()
    await expect.poll(()=>bodies.length,{timeout:1700}).toBe(i+1)
    await expect(more).toHaveJSProperty("open",true)
    await expect(more.locator("textarea").last()).toBeFocused()
    await page.screenshot({path:info.outputPath("error-"+i+".png")})
  }
  fs.writeFileSync(info.outputPath(kind+".json"),JSON.stringify(bodies,null,2))
  const baseline=JSON.parse(fs.readFileSync(new URL("./forge-baseline.json",import.meta.url),"utf8"))
  expect(bodies).toEqual(baseline[kind])
})
