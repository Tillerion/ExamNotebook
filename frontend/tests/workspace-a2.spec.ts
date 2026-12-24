import {test,expect,type Page} from "@playwright/test"
import {randomUUID} from "node:crypto"
import {readFile} from "node:fs/promises"
import {seedRows} from "./seed-rows"

async function select(page:Page,title:string){
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  await page.getByRole("button",{name:title,exact:true}).click()
}

const outline=[
  "# 消费者选择","## 无差异曲线","### 边际替代率",
  "- $MRS_{12}=-\\frac{dQ_2}{dQ_1}=\\frac{MU_1}{MU_2}$",
  "- 当消费者的效用水平保持不变时，增加一单位第一种商品所需要放弃的第二种商品数量",
  "- $P_1Q_1+P_2Q_2+P_3Q_3+P_4Q_4+P_5Q_5+P_6Q_6=M$",
  "### 偏好","### 凸性","## 预算约束","### 价格变化","### 收入变化","### 斜率","## 最优选择","### 相切条件","### 角点解","### 效用最大化",
].join("\n")

test("A2 导图公式与分支",async({page,request,baseURL},info)=>{
  await page.setViewportSize({width:1680,height:1000})
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="经济学导图"
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  for(const label of ["消费者选择","西方经济学基础知识即时测验（单选）","市场供需与价格弹性"])
    seedRows(info,`INSERT INTO forge_assets
      (id,notebook_id,kind,title,content_markdown,config_json,created_at,updated_at)
      VALUES (?,?,'mindmap',?,?,'{"model":"mock-flash-lite"}',datetime('now'),datetime('now'))`,
      [randomUUID(),id,label,outline])
  await select(page,title)
  const item=page.locator('[data-forge-feed-kind="mindmap"]:visible').first()
  await expect(item).toBeVisible()
  await page.waitForTimeout(350)
  await expect(item.locator(".sn-forge-feed-model")).toHaveText("mock-flash-lite")
  await item.locator("xpath=ancestor::ul[1]").screenshot({path:info.outputPath("forge.png")})
  await item.click()
  const host=page.locator(".sn-forge-mindmap-host:visible").first()
  const labels=host.locator(".smm-node foreignObject")
  const check=async()=>{
    await expect(labels).toHaveCount(16)
    await expect(host.locator(".smm-node math")).toHaveCount(2)
    expect(await labels.evaluateAll(nodes=>nodes.filter(node=>{
      const box=node.getBoundingClientRect()
      const inner=node.firstElementChild!
      return inner.scrollHeight>inner.clientHeight+1 || inner.scrollWidth>inner.clientWidth+1 ||
        Array.from(node.querySelectorAll("math")).some(m=>{
          const r=m.getBoundingClientRect()
          return r.left<box.left+6 || r.right>box.right-6 || r.top<box.top+1 || r.bottom>box.bottom-1
        })
    }).map(n=>n.textContent))).toEqual([])
  }
  await check()
  await host.screenshot({path:info.outputPath("light.png")})
  await page.getByRole("button",{name:"切换明暗",exact:true}).click()
  await expect(page.locator("html")).toHaveAttribute("data-theme","dark")
  await check()
  await host.screenshot({path:info.outputPath("dark.png")})
  await item.locator("xpath=ancestor::ul[1]").screenshot({path:info.outputPath("forge-dark.png")})
  const zoom=page.getByRole("group",{name:"画布缩放"})
  for(const name of ["放大","缩小"]){
    await zoom.getByRole("button",{name,exact:true}).click()
    await check()
  }
  const branch=host.locator(".smm-node").filter({hasText:"边际替代率"}).first()
  const toggle=branch.locator(":scope > g").last()
  const center=async()=>branch.locator(".smm-node-shape").evaluate(el=>el.getBoundingClientRect().y)
  // Compare every path endpoint with the same node at rest. Parent endpoints
  // may sit on the expand button, a fixed offset beyond the shape border.
  const motion=async(name:string)=>{
    const frames=await host.evaluate(async root=>{
      const sample=()=>{
        const shapes=Array.from(root.querySelectorAll<SVGGraphicsElement>(".smm-node-shape"),shape=>{
          const {left,right,top,bottom}=shape.getBoundingClientRect()
          return {left,right,y:(top+bottom)/2}
        })
        const points=Array.from(root.querySelectorAll<SVGPathElement>(".smm-line-container path")).flatMap(path=>
          [0,path.getTotalLength()].map(t=>{
            const {x,y}=path.getPointAtLength(t).matrixTransform(path.getScreenCTM()!)
            return {x,y}
          }))
        const anchor=Array.from(root.querySelectorAll(".smm-node")).find(n=>n.textContent?.includes("边际替代率"))!
        const {x,y}=anchor.querySelector(".smm-node-shape")!.getBoundingClientRect()
        return {shapes,points,x,y}
      }
      const frames=[sample()]
      const until=performance.now()+280
      while(performance.now()<until){
        await new Promise<void>(resolve=>requestAnimationFrame(()=>resolve()))
        frames.push(sample())
      }
      return frames
    })
    const end=frames.at(-1)!
    expect(end.points.length).toBe(2*(end.shapes.length-1))
    const offsets=end.points.map(p=>{
      const edges=end.shapes.flatMap((shape,index)=>
        (["left","right"] as const).map(side=>({index,side,x:p.x-shape[side],y:p.y-shape.y})))
      return edges.sort((a,b)=>Math.hypot(a.x,a.y)-Math.hypot(b.x,b.y))[0]
    })
    const gaps=frames.map(frame=>Math.max(...frame.points.map((point,i)=>{
      const {index,side,x,y}=offsets[i]
      const shape=frame.shapes[index]
      return Math.hypot(point.x-shape[side]-x,point.y-shape.y-y)
    })))
    console.log(name,"endpoint errors (CSS px)",gaps.map(n=>n.toFixed(2)).join(","))
    expect.soft(Math.max(...gaps)).toBeLessThan(1)
    expect(Math.max(...frames.map(f=>Math.hypot(f.x-end.x,f.y-end.y)))).toBeLessThan(1)
    const travel=frames.map(frame=>Math.max(...frame.shapes.map((shape,i)=>Math.abs(shape.y-end.shapes[i].y))))
    expect(travel.filter(n=>n>1).length).toBeGreaterThan(1)
  }
  const y=await center()
  await toggle.click()
  await expect(labels).toHaveCount(13)
  await Promise.all([motion("collapse"),page.screenshot({path:info.outputPath("collapse.png")})])
  expect(Math.abs(await center()-y)).toBeLessThan(2)
  await toggle.click()
  await expect(labels).toHaveCount(16)
  await Promise.all([motion("expand"),page.screenshot({path:info.outputPath("expand.png")})])
  await check()
  // Interrupt an in-flight collapse with another click, before its 210 ms
  // transition ends. Measure the restarted branch on each animation frame.
  await toggle.click()
  await expect(labels).toHaveCount(13)
  await toggle.evaluate(el=>el.dispatchEvent(new MouseEvent("click",{bubbles:true})))
  await expect(labels).toHaveCount(16)
  await motion("rapid re-open")
  await check()
  await page.emulateMedia({reducedMotion:"reduce"})
  await toggle.click()
  await expect(labels).toHaveCount(13)
  expect(await host.evaluate(el=>el.getAnimations({subtree:true}).filter(a=>a.effect?.getTiming().duration===210).length)).toBe(0)
  await toggle.click()
  await check()
  await page.getByTestId("mindmap-export-menu-btn").click()
  const download=page.waitForEvent("download")
  await page.getByTestId("mindmap-export-svg-btn").click()
  const svg=await readFile(await (await download).path(),"utf8")
  expect(svg).toContain("MRS")
  expect(svg).toContain("角点解")
})

for (const theme of ["light","dark"]) test.describe("A2 "+theme,()=>{
  test.beforeEach(async({page})=>{
    await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),theme)
  })
  test("A2 笔记和错题收展",async({page,request,baseURL},info)=>{
    const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
    const title="复习笔记"+theme
    const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
    for(const note of ["供需关系","市场均衡","需求曲线","弹性分析"]) {
      const res=await request.post("/api/v1/notebooks/"+id+"/notes",{headers,data:{title:note,markdown:"市场供给与需求"}})
      expect(res.ok()).toBeTruthy()
    }
    seedRows(info,`INSERT INTO forge_mistakes
      (id, notebook_id, question_fingerprint, question_type, stem, user_note, created_at, updated_at)
      VALUES (?, ?, ?, 'fill_blank', ?, '补充笔记', datetime('now'), datetime('now'))`,
      [randomUUID(),id,"review","写出需求价格弹性公式"])
    await page.setViewportSize({width:1440,height:900})
    await select(page,title)
    await expect(page.locator("html")).toHaveAttribute("data-theme",theme)
    await page.getByRole("button",{name:"笔记",exact:true}).click()
    await page.getByRole("button",{name:/供需关系/}).filter({has:page.locator(".sn-journal-item-title")}).first().click()
    await page.getByRole("tab",{name:/^来源/}).first().click()
    const folder=page.locator(".sn-sources-folder-row").filter({hasText:"笔记"}).first()
    const source=page.locator(".sn-sources-item-wrap.is-in-folder .sn-sources-row").first()
    if(!await source.isVisible()) await folder.click()
    await expect(source).toBeVisible()
    await page.screenshot({path:info.outputPath("sources.png")})
    const icon=async(el:typeof folder)=>(await el.locator(".sn-sources-row-icon").first().boundingBox())!.x
    expect(await icon(source)).toBeGreaterThan(await icon(folder)+8)
    for(const name of ["notes","mistakes"]){
      if(name==="mistakes"){
        await page.setViewportSize({width:1440,height:900})
        await page.locator('[data-studio-item-id="mistakes"]:visible').first().click()
        await expect(page.getByTestId("forge-mistakes-view")).toBeVisible()
      }
      await page.setViewportSize({width:420,height:880})
      const button=page.getByRole("button",{name:"收起顶部工具"}).first()
      await page.waitForTimeout(400)
      await page.screenshot({path:info.outputPath(name+"-open.png")})
      await expect(button).toBeVisible()
      const draft=page.getByLabel("标题",{exact:true})
      if(name==="notes") await draft.fill("编辑中的标题")
      await button.focus()
      await button.press("Enter")
      await expect(page.getByRole("button",{name:"展开顶部工具"})).toBeFocused()
      await expect(name==="notes"?page.getByRole("button",{name:"保存",exact:true}).first():page.getByTestId("mistakes-start-retry-btn")).toBeVisible()
      if(name==="notes") await expect(draft).toHaveValue("编辑中的标题")
      await page.screenshot({path:info.outputPath(name+"-closed.png")})
      await page.getByRole("button",{name:"展开顶部工具"}).press("Space")
      await expect(button).toBeVisible()
      if(name==="notes") {
        await expect(draft).toHaveValue("编辑中的标题")
        await draft.fill("供需关系")
      }
      await page.setViewportSize({width:1680,height:960})
      await expect(button).toBeHidden()
    }
  })

  test.describe("A2 对话",()=>{
    test.use({hasTouch:true,viewport:{width:390,height:844}})
    test("长公式与回底",async({page,request,baseURL},info)=>{
      const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
      const title="微观经济学讨论"+theme
      const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
      const cid=randomUUID()
      seedRows(info,"INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",[cid,id,"消费者选择讨论"])
      const sample="$$\nMRS_{12}=-\\frac{dQ_2}{dQ_1}=\\frac{MU_1}{MU_2}\n$$"
      const long="$$\n\\text{"+ "ABCDEFGHIJKLMN".repeat(6) +"}\n$$"
      const payload=Array.from({length:12},(_,i)=>[randomUUID(),cid,i+1,i%2?"assistant":"user",
        JSON.stringify({text:i%2?"边际替代率与效用\n\n"+sample+"\n\n预算约束的长式示例\n\n"+long+"\n\n效用不变时的替代关系。":"请说明消费者选择的条件。"})])
      seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES "+payload.map(()=>"(?,?,?,?,?,datetime('now'))").join(","),payload.flat())
      await select(page,title)
      await expect(page.locator("html")).toHaveAttribute("data-theme",theme)
      const wrap=page.locator(".sn-journal-messages-wrap:visible").first()
      if(!await page.getByText(/边际替代率与效用/).count()){
        await page.getByRole("button",{name:"会话列表",exact:true}).first().tap()
        await page.getByText("消费者选择讨论",{exact:true}).last().tap()
      }
      const eq=wrap.locator(".sn-math-block")
      await expect(eq.last()).toBeVisible()
      await eq.nth(4).evaluate(el=>el.scrollIntoView({block:"center"}))
      const jump=page.locator(".sn-scroll-bottom-btn:visible").first()
      await expect(jump).toBeVisible()
      await expect(wrap.getByRole("button",{name:/复制 LaTeX/})).toHaveCount(0)
      const viewport=(await wrap.boundingBox())!
      const jumpBox=(await jump.boundingBox())!
      expect(jumpBox.y+jumpBox.height).toBeLessThanOrEqual(viewport.y+viewport.height+1)
      expect(jumpBox.y).toBeGreaterThanOrEqual(viewport.y+viewport.height-80)
      await page.waitForTimeout(400)
      await page.screenshot({path:info.outputPath("chat.png")})
      const overflow=await eq.evaluateAll(els=>els.map(el=>{
        el.scrollLeft=el.scrollWidth
        return [el.scrollLeft,el.scrollHeight-el.clientHeight,getComputedStyle(el).scrollbarWidth]
      }))
      console.log("FORMULAS",JSON.stringify(overflow))
      expect(overflow.some(([x])=>Number(x)>50)).toBeTruthy()
      expect(overflow.every(([,y,b])=>Number(y)<=1 && b==="none")).toBeTruthy()
      const longBlock=wrap.locator('.sn-math-block[aria-haspopup="dialog"]').nth(2)
      await longBlock.evaluate(el=>el.scrollIntoView({block:"center"}))
      const position=()=>wrap.evaluate(el=>el.scrollTop)
      const before=await position()
      await longBlock.tap()
      const viewer=page.getByRole("dialog",{name:"查看公式"})
      await expect(viewer).toBeVisible()
      await viewer.getByRole("slider").press("End")
      await expect(viewer.getByRole("slider")).toHaveValue("300")
      await page.screenshot({path:info.outputPath("formula-full.png"),animations:"disabled"})
      await page.goBack()
      await expect(viewer).toBeHidden()
      await expect.poll(position).toBe(before)
      await jump.tap()
      await expect.poll(()=>wrap.evaluate(el=>el.scrollHeight-el.clientHeight-el.scrollTop)).toBeLessThan(3)
      await page.screenshot({path:info.outputPath("bottom.png")})
    })
  })
})
