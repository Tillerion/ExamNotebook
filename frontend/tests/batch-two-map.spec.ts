import {expect,test} from "@playwright/test"
import {randomUUID} from "node:crypto"
import {writeFile} from "node:fs/promises"
import {seedRows} from "./seed-rows"

for(const width of [310,390,1440])test("旧图拖动与边界 "+width,async({page,request,baseURL},info)=>{
  const desktop=width===1440
  await page.setViewportSize({width,height:desktop?900:width===310?670:844})
  await page.emulateMedia({reducedMotion:width===390?"reduce":"no-preference"})
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="导图"+width
  const {id}=await(await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  seedRows(info,"INSERT INTO forge_assets (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at) VALUES (?,?,'mindmap',?,?,'{}',datetime('now'),datetime('now'))",
    [randomUUID(),id,title,"# 大数据分析语言Python 全书知识体系导图\n"+Array.from({length:108},(_,i)=>i===2?"- $\\sum_{i=1}^{100} x_i + a+b+c+d+e+f+g+h+i+j+k+l+m+n+o=p$":(i%12===0?"## 分支":"- 要点")+i).join("\n")])
  await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),width===390?"dark":"light")
  const button=(name:string)=>page.getByRole("button",{name,exact:true}).first()
  await page.goto(desktop?"/":"/?preview=fusion")
  await button("切换课程").click()
  await button(title).click()
  if(!desktop)await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).click()
  await page.evaluate(()=>{
    const frames:unknown[]=[]
    const sample=()=>{
      const p=document.querySelector(".smm-node foreignObject p")
      const s=getSelection()
      frames.push({time:performance.now(),raw:!!document.querySelector(".map-loading pre"),
        text:s?.toString().length,rects:s?.rangeCount?s.getRangeAt(0).getClientRects().length:0,
        color:p&&getComputedStyle(p,"::selection").backgroundColor,bg:p&&getComputedStyle(p).backgroundColor})
      if(frames.length<900) requestAnimationFrame(sample)
    }
    Object.assign(window,{framesB2:frames})
    sample()
  })
  await page.locator('[data-forge-feed-kind="mindmap"]:visible').first().click()
  const host=page.locator(".sn-forge-mindmap-host:visible").first()
  await expect(host.locator(".smm-node foreignObject")).toHaveCount(109)
  await expect(page.locator(".map-loading")).toHaveCount(0)
  await expect(host.locator(".sn-mm-math").first()).toBeAttached()
  await page.screenshot({path:info.outputPath("fit.png")})
  if(!desktop)await page.locator(".map-controls").getByText("复位").click()
  await page.waitForTimeout(250)
  await page.screenshot({path:info.outputPath("initial.png")})
  const root=host.locator(".smm-node foreignObject p").first()
  const r=await root.boundingBox()
  const b=(await host.boundingBox())!
  await page.mouse.move(r!.x+3,r!.y+r!.height/2)
  await page.mouse.down()
  await page.mouse.move(r!.x+r!.width-4,r!.y+r!.height-5,{steps:16})
  await page.screenshot({path:info.outputPath("drag.png")})
  await page.mouse.up()
  await page.waitForTimeout(150)
  const beforeControl=await page.evaluate(()=>(window as any).framesB2.length)
  const control=await root.evaluate(el=>{
    const range=document.createRange()
    range.selectNodeContents(el)
    getSelection()?.removeAllRanges()
    getSelection()?.addRange(range)
    return Array.from(range.getClientRects(),rect=>rect.toJSON())
  })
  await page.screenshot({path:info.outputPath("selection-control.png")})
  const afterControl=await page.evaluate(()=>{
    getSelection()?.removeAllRanges()
    return (window as any).framesB2.length
  })
  const cdp=await page.context().newCDPSession(page)
  const box=(await host.boundingBox())!
  if(!desktop)expect(box.y+box.height).toBeLessThanOrEqual(page.viewportSize()!.height+1)
  const x=Math.round(box.x+box.width/2)
  await cdp.send("Emulation.setTouchEmulationEnabled",{enabled:true})
  const position=()=>root.evaluate(el=>el.getBoundingClientRect().x)
  const start=await position()
  Object.assign(b,box)
  for(let i=0;i<5;i++){
    await cdp.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[{x,y:Math.round(b.y+40)}]})
    for(let j=1;j<=5;j++)await cdp.send("Input.dispatchTouchEvent",{type:"touchMove",
      touchPoints:[{x:Math.round(x+b.width*.09*j),y:Math.round(b.y+40+(b.height-80)*j/5)}]})
    await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]})
  }
  await page.waitForTimeout(180)
  await page.screenshot({path:info.outputPath("edge.png")})
  const frames=await page.evaluate(()=>(window as any).framesB2)
  await writeFile(info.outputPath("frames.json"),JSON.stringify({beforeControl,control,afterControl,frames}))
  const result=await host.evaluate(h=>{
    const view=h.getBoundingClientRect()
    const nodes=Array.from(h.querySelectorAll(".smm-node foreignObject"))
    return {visible:nodes.filter(node=>{
      const r=node.getBoundingClientRect()
      return Math.min(view.right,r.right)-Math.max(view.left,r.left)>1&&Math.min(view.bottom,r.bottom)-Math.max(view.top,r.top)>1
    }).length,overflow:nodes.filter(node=>{
      const el=node.firstElementChild!
      return el.scrollWidth>el.clientWidth+1||el.scrollHeight>el.clientHeight+1
    }).length}
  })
  console.log(width,result,r,frames.filter((f:any)=>f.text).length,frames.at(-1))
  expect(frames.slice(0,beforeControl).some((f:any)=>f.text)).toBe(false)
  expect(frames.slice(afterControl).some((f:any)=>f.text)).toBe(false)
  console.log("anchor",await host.evaluate(h=>Array.from(h.querySelectorAll(".smm-node foreignObject")).flatMap(el=>{
    const a=el.getBoundingClientRect(),v=h.getBoundingClientRect()
    return a.left<v.right&&a.right>v.left&&a.top<v.bottom&&a.bottom>v.top?
      [[el.textContent?.slice(0,15),a.x,a.y,a.width,a.height,getComputedStyle(el).visibility,el.parentElement?.getAttribute("transform")]]:[]
  }).slice(0,2)))
  expect(await position()).not.toBeCloseTo(start,0)
  expect(result.visible).toBeGreaterThan(0)
  expect(result.overflow).toBe(0)
  expect(frames.at(-1).text).toBe(0)
  if(!desktop){
    const controls=page.locator(".map-controls")
    const full=controls.locator(".map-interact")
    await full.click()
    await expect(full).toHaveText("退出全屏")
    const toolbar=(await controls.boundingBox())!
    expect((await host.boundingBox())!.y).toBeGreaterThanOrEqual(toolbar.y+toolbar.height-1)
    await full.click()
    await page.setViewportSize({width:670,height:390})
    await page.waitForTimeout(400)
    await expect(host.locator(".smm-node foreignObject")).toHaveCount(109)
    await page.screenshot({path:info.outputPath("rotate.png")})
  }
  expect(frames.some((f:any)=>f.raw)).toBe(false)
  if(!desktop){
    expect(r!.width).toBeGreaterThan(165)
    expect((await page.locator(".map-controls").boundingBox())!.y+44).toBeLessThanOrEqual(b.y)
  }
})
