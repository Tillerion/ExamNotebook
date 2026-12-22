import {test,expect} from "@playwright/test"
import {measure,pinchPdf,gesture} from "./reader-touch"
import {aligned} from "./alignment"
test.use({hasTouch:true,viewport:{width:360,height:648}})
test("来源 PDF 触控、文字与批注隔离",async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:"批注回归"}})).json()
  await page.setContent("<h1>Selectable page</h1>"+Array.from({length:18},(_,i)=>'<p style="break-before:page">Read page '+i+'</p>').join(""))
  const buffer=await page.pdf({format:"A4"})
  const response=await request.post("/api/v1/notebooks/"+id+"/sources",{headers,multipart:{file:{name:"原件.pdf",mimeType:"application/pdf",buffer}}})
  expect(response.ok()).toBeTruthy()
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:"批注回归",exact:true}).tap()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"来源",exact:true}).tap()
  await page.locator(".sn-sources-row").filter({hasText:"原件.pdf"}).tap()
  const stage=page.locator(".sn-reader-canvas-stage:visible")
  await expect(stage.locator(".pdf-selectable").first()).toContainText("Selectable")
  await aligned(page,"PDF 阅读栏")
  await aligned(page,"PDF 页码",'.sn-reader-toolbar-group :is([aria-label=上一页],[aria-label=下一页],.sn-reader-page-input)')
  expect((await page.locator(".sn-reader-page-input:visible").first().boundingBox())!.width).toBeLessThanOrEqual(44)
  await page.screenshot({path:info.outputPath("source.png")})
  await measure(page,stage,"source")
  await pinchPdf(page,stage)
  expect(await stage.locator("canvas").count()).toBeLessThan(19)
  await expect(page.getByTestId("reader-selection-toolbar")).toHaveCount(0)
  await page.getByTestId("pdf-annotation-toggle-btn").tap()
  await page.screenshot({path:info.outputPath("annotate.png")})
  await measure(page,stage,"annotation")
  await gesture(page,stage,"pinch")
  const undo=page.getByRole("button",{name:"撤销",exact:true})
  await expect(undo).toBeDisabled()
  await gesture(page,stage,"pan")
  await expect(undo).toBeEnabled()
  await undo.tap()
  await page.screenshot({animations:"disabled",path:info.outputPath("undo.png")})
  await expect(undo).toBeDisabled()
  await page.getByRole("button",{name:"完成",exact:true}).tap()
  await expect(page.getByTestId("pdf-annotation-toolbar")).toHaveCount(0)
  await page.setViewportSize({width:320,height:648})
  await stage.dblclick({position:{x:40,y:110}})
  const text=stage.locator(".pdf-selectable span").first()
  await expect(text).toContainText("Selectable")
  await expect.poll(()=>text.evaluate(el=>el.getBoundingClientRect().width)).toBeGreaterThan(5)
  const selectText=()=>text.evaluate(node=>{
    const range=document.createRange()
    range.selectNodeContents(node.firstChild!)
    window.getSelection()!.removeAllRanges()
    window.getSelection()!.addRange(range)
  })
  await selectText()
  const tools=page.getByTestId("reader-selection-toolbar")
  await expect(tools.getByText("高亮")).toBeVisible()
  await page.screenshot({animations:"disabled",path:info.outputPath("select320.png")})
  for(const button of await tools.getByRole("button").all())await expect(button).toBeInViewport({ratio:1})
  await tools.getByText("高亮").tap()
  await expect(tools).toHaveCount(0)
  const highlight=stage.getByTestId("pdf-annotation-layer-1").locator("svg path").first()
  await expect(highlight).toBeAttached()
  async function alignment(){
    await expect(text).toContainText("Selectable")
    const span=(await text.boundingBox())!, ink=(await highlight.boundingBox())!
    const error=Math.hypot(span.x+span.width/2-ink.x-ink.width/2,span.y+span.height/2-ink.y-ink.height/2)
    console.log("HIGHLIGHT",JSON.stringify({span,ink,error}))
    expect(error).toBeLessThan(3)
  }
  await alignment()
  await gesture(page,stage,"pinch")
  await alignment()
  await stage.dblclick({position:{x:40,y:110}})
  await alignment()
  await page.getByTestId("pdf-annotation-toggle-btn").tap()
  await expect(undo).toBeEnabled()
  await undo.tap()
  await page.getByRole("button",{name:"完成",exact:true}).tap()
  await selectText()
  await expect(tools).toBeVisible()
  await page.getByTestId("pdf-annotation-toggle-btn").tap()
  await expect(tools).toHaveCount(0)
  await page.getByRole("button",{name:"完成",exact:true}).tap()
  await selectText()
  const saved=page.waitForResponse(res=>res.url().endsWith("/annotations/1") && res.request().method()==="PUT" &&
    res.request().postDataJSON().items.length>0,{timeout:4500})
  await tools.getByText("高亮").tap()
  await page.getByRole("button",{name:"返回列表"}).tap()
  expect((await saved).ok()).toBeTruthy()
  await page.setViewportSize({width:1180,height:820})
  await page.locator(".sn-sources-row").filter({hasText:"原件.pdf"}).tap()
  await expect(page.getByTestId("pdf-annotation-toggle-btn").first()).toContainText("(1)")
  await page.getByTestId("pdf-annotation-toggle-btn").first().tap()
  await expect(page.getByTestId("pdf-annotation-toolbar").first()).toBeVisible()
  await page.screenshot({path:info.outputPath("tablet-annotation.png")})
})

import {seedRows} from "./seed-rows"
import {randomUUID} from "node:crypto"

test("错题题干优先和筛选返回",async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  await page.addInitScript(()=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({readingSize:23})))
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:"错题回归"}})).json()
  for(const [index,question] of ["证明数据依赖的传递性","判断候选码的最小性","求属性闭包","分解关系模式"].entries()) seedRows(info,`INSERT INTO forge_mistakes
    (id, notebook_id, question_fingerprint, question_type, stem, user_note, created_at, updated_at)
    VALUES (?, ?, ?, 'fill_blank', ?, '补充笔记', datetime('now'), datetime('now', ?))`,
    [randomUUID(),id,"mobile-mistake"+index,question,"-"+index+" minutes"])
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:"错题回归",exact:true}).tap()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).tap()
  await page.locator(".fusion-links").getByText("错题本",{exact:true}).tap()
  const stem=page.getByText("证明数据依赖的传递性",{exact:true}).first()
  await expect(stem).toBeVisible()
  const cards=page.locator("article[data-testid^=mistake-card-]")
  await expect(cards).toHaveCount(4)
  await expect(cards.locator("textarea:visible")).toHaveCount(0)
  await expect(page.getByTestId("mistakes-start-retry-btn")).toBeInViewport()
  await expect(page.locator(".reader-bar").getByTestId("mistakes-start-retry-btn")).toBeVisible()
  await aligned(page,"错题阅读栏")
  for(const width of [360,320,390]){
    await page.setViewportSize({width,height:648})
    await aligned(page,"错题重刷 "+width,".reader-bar > :not(.reader-primary),.reader-primary button")
    await expect(page.getByTestId("mistakes-start-retry-btn")).toBeInViewport({ratio:1})
    expect(await page.getByTestId("mistakes-start-retry-btn").locator("span").evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
    await page.screenshot({animations:"disabled",path:info.outputPath("mistakes"+width+".png")})
    const top=(await stem.boundingBox())!.y
    console.log("STEM",width,top,await stem.evaluate(el=>getComputedStyle(el).fontSize))
    expect(top).toBeLessThan(648*.3)
  }
  await expect(cards.nth(1).locator(".sn-study-text").first()).toBeInViewport()
  await cards.first().locator(".mistake-details summary").tap()
  await expect(cards.first().locator(".mistake-details textarea").first()).toHaveValue("补充笔记")
  await cards.first().locator(".mistake-details summary").tap()
  await page.getByRole("button",{name:"阅读工具"}).tap()
  await expect(page.locator(".sn-mistake-filterbar")).toBeVisible()
  await page.goBack()
  await expect(stem).toBeInViewport()
  await expect(page.locator(".sn-mistake-filterbar")).toBeHidden()
})

for(const network of ["cold","slow","failure"]){
  test("导图首次停留与重入 "+network,async({page,request,baseURL},info)=>{
    const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
    const title="导图"+network
    const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
    seedRows(info,`INSERT INTO forge_assets
      (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
      VALUES (?,?,'mindmap','复习导图',?,'{}',datetime('now'),datetime('now'))`,
      [randomUUID(),id,"# 关系模式\n\n## 约束\n- 候选码\n- 主键\n## 范式\n- 第一范式\n- 第二范式"])
    if(network!=="cold")await page.route("**/simple-mind-map-*.js",async route=>{
      if(network==="failure")return route.abort()
      await new Promise(resolve=>setTimeout(resolve,1800))
      await route.continue()
    },{times:1})
    await page.goto("/")
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await page.getByRole("button",{name:title,exact:true}).tap()
    await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).tap()
    const entry=page.locator('[data-forge-feed-kind="mindmap"]:visible').first()
    const back=page.getByRole("button",{name:"返回列表",exact:true})
    const graph=page.locator(".sn-forge-mindmap-host .smm-node-container")
    await expect(entry).toBeVisible()
    await page.evaluate(()=>{
      const w=window as any
      document.addEventListener("click",()=>{w.clicked=performance.now()},true)
      const observer=new MutationObserver(()=>{
        if(!w.clicked)return
        if(document.querySelector(".reader-bar") && !w.feedback)w.feedback=performance.now()-w.clicked
        if(document.querySelector(".smm-node-container")?.childElementCount && !w.rendered)w.rendered=performance.now()-w.clicked
      })
      observer.observe(document.body,{childList:true,subtree:true})
    })
    for(const run of ["first","warm"]){
      await page.evaluate(()=>{(window as any).feedback=(window as any).rendered=0})
      await entry.tap()
      if(network==="slow" && run==="first"){
        await expect(page.locator(".map-loading")).toBeVisible()
        await expect(page.locator(".map-loading")).not.toContainText("候选码")
        await page.screenshot({animations:"disabled",path:info.outputPath("loading.png")})
        await back.tap()
        await entry.tap()
      }
      if(network==="failure" && run==="first"){
        await expect(page.locator(".map-loading")).toBeVisible()
        await expect(page.locator(".map-loading")).not.toContainText("候选码")
        await page.getByText("重新绘制",{exact:true}).tap()
      }
      await expect(graph).toContainText("候选码",{timeout:8000})
      console.log("MAP",network,run,await page.evaluate(()=>JSON.stringify({feedback:(window as any).feedback,rendered:(window as any).rendered,
        scripts:performance.getEntriesByType("resource").filter(e=>/simple-mind-map-|TouchEvent-|ExportXMind-/.test(e.name)).map(e=>[e.name.split("/").at(-1),e.duration])})))
      await page.screenshot({animations:"disabled",path:info.outputPath("map-"+run+".png")})
      await back.tap()
      await expect(graph).toHaveCount(0)
    }
  })
}

test.describe("桌面窗口",()=>{
  test.use({hasTouch:false})
  test("窄窗固定桌面与显式预览",async({page},info)=>{
    await page.goto("/")
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion","desktop")
    await page.screenshot({path:info.outputPath("desktop-narrow.png")})
    await page.goto("/?preview=fusion")
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-fusion","phone")
  })
})

test("移动工具实际描边、独立联网与自定义主题",async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:"工具颜色"}})).json()
  const provider=await request.post("/api/v1/providers",{headers,data:{
    preset_id:"deepseek",name:"颜色替身",api_key:"synthetic",base_url:baseURL+"/fixture/v1"
  }})
  expect(provider.ok()).toBeTruthy()
  const providerId=(await provider.json()).id
  try{
    expect((await request.put("/api/v1/providers/slots",{headers,data:{slots:[
      {slot:"chat",provider_id:providerId,model_id:"deepseek-flash"}
    ]}})).ok()).toBeTruthy()
    await page.addInitScript(()=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({accentColor:"purple"})))
    await page.setViewportSize({width:320,height:648})
    await page.goto("/")
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await page.getByRole("button",{name:"工具颜色",exact:true}).tap()
    const tools=["sources","web","tools"].map(k=>page.locator('[data-testid="composer-'+k+'-trigger"]:visible').first())
    await expect(tools[0]).toBeVisible()
    const check=async(mask:string)=>{
      const values=[]
      for(const [i,button] of tools.entries()){
        const expected=mask[i]==="1"?"--sn-accent":"--sn-text-muted"
        const metrics=await button.evaluate(async(el,token)=>{
          await Promise.allSettled(el.getAnimations({subtree:true}).filter(a=>a instanceof CSSTransition).map(a=>a.finished))
          const sample=document.createElement("i")
          sample.style.color="var("+token+")"
          el.appendChild(sample)
          const color=getComputedStyle(sample).color
          sample.remove()
          const svg=getComputedStyle(el.querySelector("svg")!)
          const rect=el.getBoundingClientRect()
          return {color,stroke:svg.stroke,actual:svg.color,bg:getComputedStyle(el).backgroundColor,
            width:rect.width,height:rect.height,count:getComputedStyle(el,"::after").content}
        },expected)
        values.push(metrics)
      }
      console.log("COLORS",mask,JSON.stringify(values))
      await page.screenshot({path:info.outputPath("icons-"+mask+".png"),animations:"disabled"})
      for(const [i,m] of values.entries()){
        expect(m.actual).toBe(m.color)
        expect(m.stroke).toBe(m.color)
        expect(m.bg).toBe("rgba(0, 0, 0, 0)")
        expect(Math.min(m.width,m.height)).toBeGreaterThanOrEqual(44)
        if(mask[i]==="1")expect(m.count).toContain("1")
      }
    }
    await expect(page.locator(".sn-workspace")).toHaveAttribute("data-accent","purple")
    await tools[0].tap()
    await page.getByRole("radio",{name:"自由问答"}).tap()
    await page.getByRole("button",{name:"关闭资料选择菜单"}).tap()
    await check("000")
    await tools[1].tap()
    await page.getByRole("button",{name:"仅本轮",exact:true}).tap()
    await page.keyboard.press("Escape")
    await expect(tools[1]).toHaveAttribute("data-count","1")
    await check("010")
    const url="/api/v1/notebooks/"+id+"/sources"
    expect((await request.post(url,{headers,multipart:{file:{name:"示例.md",mimeType:"text/markdown",buffer:Buffer.from("示例内容")}}})).ok()).toBeTruthy()
    await expect.poll(async()=>(await (await request.get(url)).json())[0]?.index_status).toBe("ready")
    await page.reload()
    await tools[0].tap()
    const picker=page.getByRole("region",{name:"课程资料与回答依据"})
    await picker.getByRole("radio",{name:"智能混合"}).tap()
    await picker.getByLabel(/示例.md/).check()
    await picker.getByRole("button",{name:"关闭资料选择菜单"}).tap()
    await tools[2].tap()
    await page.locator('[data-testid^="toolbox-aid-"]:visible').first().tap()
    if(await page.getByLabel("关闭工具箱").isVisible())await page.getByLabel("关闭工具箱").tap()
    await expect(tools[0]).toHaveAttribute("data-count","1")
    await expect(tools[2]).toHaveAttribute("data-count","1")
    await check(await tools[1].getAttribute("data-count")?"111":"101")
  }finally{await request.delete("/api/v1/providers/"+providerId,{headers})}
})
