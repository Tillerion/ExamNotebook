import {test,expect} from "@playwright/test"

for(const width of [390,1440])test("卡片方向与评分 "+width,async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="闪卡方向"+width
  const {id}=await(await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  for(let i=0;i<3;i++)expect((await request.post("/api/v1/notebooks/"+id+"/forge/flashcards",
    {headers,data:{front:"需求规律 "+i,back:"价格变化如何影响需求量"}})).ok()).toBe(true)
  await page.setViewportSize({width,height:width===390?844:900})
  await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),width===390?"dark":"light")
  await page.goto(width===390?"/?preview=fusion":"/")
  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  await page.getByRole("button",{name:title,exact:true}).click()
  if(width===390)await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).click()
  await page.locator('[data-forge-feed-kind="flashcards"]:visible').first().click()
  const slide=page.locator(".sn-card-slide:visible")
  const leaf=slide.locator(".sn-card-leaf")
  const prev=page.getByTestId("flashcard-prev-btn")
  const next=page.getByTestId("flashcard-next-btn")
  await expect(prev).toBeDisabled()
  const frame=async(name:string,direction:number)=>{
    const offset=await slide.evaluate(el=>{
      const animation=el.getAnimations()[0]
      if(!animation)throw Error("No slide")
      animation.pause()
      animation.currentTime=55
      return new DOMMatrix(getComputedStyle(el).transform).m41
    })
    console.log(name,offset)
    expect(offset*direction).toBeGreaterThan(1)
    await page.screenshot({path:info.outputPath(name+".png")})
    await slide.evaluate(el=>el.getAnimations()[0].finish())
  }
  await next.click()
  await frame("next",1)
  await prev.click()
  await frame("prev",-1)
  await page.keyboard.press("ArrowRight")
  await frame("right",1)
  await page.keyboard.press("ArrowLeft")
  await frame("left",-1)
  await page.keyboard.press("ArrowLeft")
  await expect(prev).toBeDisabled()
  await page.evaluate(()=>{
    const editor=document.createElement("input")
    document.body.append(editor)
    editor.focus()
  })
  await page.keyboard.press("ArrowRight")
  await expect(prev).toBeDisabled()
  await page.evaluate(()=>document.activeElement?.remove())
  await page.emulateMedia({reducedMotion:"reduce"})
  await next.click()
  await page.keyboard.press("ArrowRight")
  await page.keyboard.press("ArrowRight")
  await expect(next).toBeDisabled()
  expect(await slide.evaluate(el=>el.getAnimations().length)).toBe(0)
  await prev.click()
  await expect(leaf).toHaveAttribute("data-flipped","false")
  await leaf.click()
  await expect(leaf).toHaveAttribute("data-flipped","true")
  let posts=0
  page.on("request",r=>{if(r.method()==="POST"&&r.url().endsWith("/review"))posts++})
  const result=page.waitForResponse(r=>r.url().endsWith("/review"))
  await page.getByTestId("flashcard-rate-3").evaluate(el=>{el.click();el.click()})
  expect((await result).ok()).toBe(true)
  await expect(leaf).toHaveAttribute("data-flipped","false")
  await page.waitForTimeout(200)
  console.log("review POST",posts)
  expect(posts).toBe(1)
})
