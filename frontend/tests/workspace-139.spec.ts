import { expect, test, type Page, type TestInfo } from "@playwright/test"

async function enter(page: Page, title: string) {
  await page.setViewportSize({width: 1440, height: 940})
  await page.goto("/")
  await page.getByRole("button", {name: "切换课程", exact: true}).click()
  await page.getByRole("button", {name: title, exact: true}).click()
}

async function capture(page: Page, info: TestInfo, name: string) {
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme", name.endsWith("dark") ? "dark" : "light")
  await page.evaluate(() => document.fonts.ready)
  const overflow = await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - innerWidth,
    ...Array.from(document.querySelectorAll("dialog[open], .sn-study-doc, .sn-evidence-summary"))
      .map(el => el.scrollWidth - el.clientWidth)))
  expect(overflow).toBe(0)
  await page.screenshot({path: info.outputPath(name + ".png"), animations: "disabled"})
}

async function compactTheme(page: Page, theme: "dark" | "light") {
  const workspace = page.locator(".sn-workspace")
  await expect(workspace).toHaveAttribute("data-layout", "compact")
  await expect(workspace).not.toHaveAttribute("data-study-layer", "settings")
  if (await workspace.getAttribute("data-theme") !== theme) await page.keyboard.press("Alt+Shift+d")
  await expect(workspace).toHaveAttribute("data-theme", theme)
}

async function dark(page: Page) {
  await page.getByRole("button", {name:"设置", exact:true}).click()
  await page.getByRole("button", {name:"深色", exact:true}).click()
  await page.getByRole("button", {name:"关闭设置", exact:true}).click()
  await expect(page.locator(".sn-workspace")).toHaveAttribute("data-theme","dark")
}

test("浏览、标签、乱序与显式打卡，资料覆盖率键盘展开", async ({page, request, baseURL}, info) => {
  const title = "电路分析与测量"
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action":"workspace" }
  const {id} = await (await request.post("/api/v1/notebooks", {headers, data:{title}})).json()
  const path = "/api/v1/notebooks/" + id
  const cards = path + "/forge/flashcards"
  for (const [front, back, tag] of [
    ["串联电路中各处电流有什么关系？","电流处处相等。","电路"],
    ["欧姆定律如何表示？","在温度不变时，$U=IR$。","电路"],
    ["电压的国际单位是什么？","伏特（V）。","单位"],
  ]) {
    const card = await (await request.post(cards, {headers, data:{front, back, tags:[tag]}})).json()
    expect((await request.post(cards + "/" + card.id + "/review", {headers, data:{rating:3, base_updated_at:card.updated_at}})).ok()).toBeTruthy()
  }
  const name = "第 3 章　直流电路的基本规律与电阻测量方法（教学修订版）.md"
  expect((await request.post(path+"/sources", {headers,multipart:{file:{name,mimeType:"text/markdown",
    buffer:Buffer.from("# 电路分析\n\n电阻串联与并联的计算。".repeat(40))}}})).ok()).toBeTruthy()
  await enter(page,title)
  const row = page.locator(".sn-sources-item-wrap[data-source-id]").first()
  await row.hover()
  await capture(page,info,"sources-light")
  await page.locator(".sn-sources-index-slot[data-source-id] .sn-sources-index-btn").first().click()
  await expect(page.getByRole("dialog",{name:"重新索引"})).toBeVisible()
  await page.keyboard.press("Escape")
  await page.locator('[data-forge-feed-id="flashcard-deck"]').click()
  const view = page.getByTestId("forge-flashcards-view")
  await expect(view).toContainText("今日计划 (0)")
  let writes = 0
  page.on("request", r => { if (r.url().endsWith("/review")) writes++ })
  await page.getByTestId("deck-browse").click()
  await page.keyboard.press("ArrowRight")
  await expect(view).toContainText("浏览 2 / 3")
  await page.keyboard.press("ArrowLeft")
  await expect(view).toContainText("浏览 1 / 3")
  await page.getByLabel("按标签筛选").selectOption("电路")
  await expect(view).toContainText("浏览 1 / 2")
  const face = view.locator(".sn-card-face").first()
  const before = await face.textContent()
  await view.getByRole("button",{name:"乱序"}).click()
  expect(await face.textContent()).not.toBe(before)
  await page.keyboard.press("Space")
  await expect(page.getByTestId("browse-score")).toBeVisible()
  await expect(page.getByTestId("flashcard-mastery-bar")).toHaveCount(0)
  await capture(page,info,"browse-light")
  await page.setViewportSize({width:390,height:844})
  await page.getByLabel("按标签筛选").selectOption({label:"全部标签"})
  await expect(view).toContainText("浏览 1 / 3")
  await capture(page,info,"browse-phone-light")
  await page.keyboard.press("Space")
  await expect(page.getByTestId("browse-score")).toBeVisible()
  await page.setViewportSize({width:1440,height:940})
  await dark(page)
  await row.hover()
  await capture(page,info,"browse-dark")
  await page.setViewportSize({width:390,height:844})
  await compactTheme(page,"dark")
  await capture(page,info,"browse-phone-dark")
  await page.getByRole("button",{name:"今日加练 +20 张"}).scrollIntoViewIfNeeded()
  await capture(page,info,"browse-phone-controls-dark")
  expect(writes).toBe(0)
  expect((await (await request.get(cards)).json()).reviewed_today).toBe(3)
  await page.getByTestId("browse-score").click()
  await page.getByTestId("flashcard-rate-3").dblclick()
  await expect.poll(async () => (await (await request.get(cards)).json()).reviewed_today).toBe(4)
  expect(writes).toBe(1)
  await page.getByLabel("每日新卡上限（所有课程）").selectOption("10")
  await expect(page.getByLabel("每日新卡上限（所有课程）")).toHaveValue("10")
  await page.getByRole("button",{name:"今日加练 +20 张"}).click()
  await expect(view).toContainText("本课今日额外 +20 张")
  await page.context().setOffline(true)
  await expect(view.getByRole("button",{name:"今日加练 +20 张"})).toBeDisabled()
  await page.context().setOffline(false)
  await expect(view.getByRole("button",{name:"今日加练 +20 张"})).toBeEnabled()
  await page.setViewportSize({width:1440,height:940})
  await page.route("**/forge/evidence-coverage", route => route.fulfill({json:{
    budget_note:"未确认百万窗口，标准与扩展均限 14,000 字。",
    source_count:1,total_available_chars:10000,included_chars:4500,truncated:true,coverage_ratio:.45,
    estimated_evidence_tokens:3200,model_context_window:32000,per_source_coverage:[
      {source_id:"fixture",title:name,total_chars:10000,included_chars:4500,coverage_ratio:.45,truncated:true}]
  }}))
  await page.getByTestId("flashcard-ask-ai-btn").click()
  await expect(page.getByRole("textbox",{name:"输入课程问题"})).not.toHaveValue("")
  await page.locator('[data-studio-item-id="quiz"]').click()
  const toggle = page.getByTestId("evidence-coverage-toggle")
  await expect(toggle).toHaveAttribute("aria-expanded","false")
  await toggle.press("Enter")
  await expect(toggle).toHaveAttribute("aria-expanded","true")
  const tier = page.getByLabel("资料预算",{exact:true})
  await expect(tier.getByRole("button",{name:/标准/})).toHaveAttribute("aria-pressed","true")
  const extended = page.waitForRequest(r => r.url().endsWith("/forge/evidence-coverage") && r.postDataJSON().budget_tier === "extended")
  await tier.getByRole("button",{name:/扩展/}).press("Space")
  await extended
  await expect(toggle).toHaveAttribute("aria-expanded","true")
  await capture(page,info,"coverage-dark")
  await toggle.press("Space")
  await expect(toggle).toHaveAttribute("aria-expanded","false")
  await page.setViewportSize({width:390,height:844})
  await capture(page,info,"coverage-phone-dark")
  await page.setViewportSize({width:1440,height:940})
  await page.getByRole("button",{name:"设置", exact:true}).click()
  await page.getByRole("button",{name:"浅色", exact:true}).click()
  await page.getByRole("button",{name:"关闭设置", exact:true}).click()
  await expect(page.locator(".sn-workspace")).not.toHaveAttribute("data-study-layer", "settings")
  await toggle.press("Enter")
  await capture(page,info,"coverage-light")
  await page.setViewportSize({width:390,height:844})
  await compactTheme(page,"light")
  await capture(page,info,"coverage-phone-light")
  await page.setViewportSize({width:1440,height:940})
  await page.reload()
  await page.locator('[data-forge-feed-id="flashcard-deck"]').click()
  await expect(view).toContainText("本课今日额外 +20 张")
  await expect(view.getByLabel("每日新卡上限（所有课程）")).toHaveValue("10")
  await expect(page.getByTestId("deck-browse")).toHaveAttribute("aria-pressed","false")
})

test("模型滑轨只在确认后保存并使用实际档名发送",async({page, request, baseURL},info)=>{
  const title="信号与系统"
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const path="/api/v1/notebooks/"+id
  await request.post(path+"/conversations",{headers,data:{title:"卷积复习"}})
  const model="mock-chat"
  const provider=await request.post("/api/v1/providers",{headers,data:{
    preset_id:"vllm", name:"课堂示例",protocol:"openai_compat",base_url:"http://127.0.0.1:1/v1",
    api_key:"synthetic-fixture",enabled:true,models:[{id:model,display_name:"课堂模型",supports_reasoning:true}]
  }})
  expect(provider.ok()).toBeTruthy()
  const provider_id=(await provider.json()).id
  await request.put("/api/v1/providers/slots",{headers,data:{slots:[{slot:"chat",provider_id,model_id:model}]}})
  await page.route("**/api/v1/providers",async route=>{
    const response=await route.fetch()
    const data=await response.json()
    data.providers.find((p:{id:string})=>p.id===provider_id).models[0].reasoning_efforts=["low","medium","high"]
    await route.fulfill({response,json:data})
  })
  let sent
  await page.route("**/turns", route=>{
    sent=route.request().postDataJSON()
    return route.fulfill({status:422,json:{detail:{message:"本地拦截"}}})
  })
  await enter(page,title)
  await page.getByRole("tab",{name:/^对话/}).click()
  await page.getByTestId("left-conversations-drawer").getByRole("button",{name:/卷积复习/}).click()
  const trigger=page.getByTestId("composer-model-trigger")
  await expect(trigger).toContainText("课堂")
  const group=page.getByTestId("hub-reasoning-effort-group")
  const track=group.getByRole("slider")
  await trigger.click()
  await expect(track).toHaveAttribute("aria-valuetext","自动")
  let saves=0
  page.on("request",r=>{if(r.url().endsWith("/settings/learning") && r.method()==="PUT") saves++})
  await track.press("End")
  await expect(track).toHaveAttribute("aria-valuetext","高")
  await track.press("Home")
  await track.press("ArrowRight")
  await expect(track).toHaveAttribute("aria-valuetext","低")
  await track.press("Escape")
  await expect(trigger).toBeFocused()
  expect(saves).toBe(0)
  await trigger.click()
  await expect(track).toHaveAttribute("aria-valuetext","自动")
  const box=(await track.boundingBox())!
  await page.mouse.move(box.x+10,box.y+10)
  await page.mouse.down()
  await page.mouse.move(box.x+box.width-10,box.y+10,{steps:8})
  await expect(group).toHaveAttribute("data-value","auto")
  await expect(track).toHaveAttribute("aria-valuetext","高")
  await page.mouse.up()
  await expect(group).toHaveAttribute("data-value","high")
  expect(saves).toBe(0)
  await capture(page,info,"model-light")
  const confirm = page.getByTestId("model-confirm")
  await confirm.focus()
  await page.keyboard.press("Tab")
  await expect(page.getByRole("button",{name:"关闭模型菜单"})).toBeFocused()
  await page.keyboard.press("Shift+Tab")
  await expect(confirm).toBeFocused()
  await page.getByTestId("model-confirm").click()
  await expect(trigger).toBeFocused()
  await expect.poll(()=>saves).toBe(1)
  await dark(page)
  await page.setViewportSize({width:390,height:844})
  await compactTheme(page,"dark")
  await trigger.click()
  await expect(track).toHaveAttribute("aria-valuetext","高")
  await capture(page,info,"model-phone-dark")
  const rect = (await track.boundingBox())!
  const cdp = await page.context().newCDPSession(page)
  await cdp.send("Emulation.setTouchEmulationEnabled",{enabled:true})
  for (const dy of [0,-18,-54,-90]) {
    await cdp.send("Input.dispatchTouchEvent",{type:dy ? "touchMove":"touchStart",
      touchPoints:[{x:rect.x+8,y:rect.y+8+dy}]})
  }
  await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]})
  await expect(group).toHaveAttribute("data-value","high")
  await cdp.detach()
  await track.press("Home")
  await page.getByRole("button",{name:"取消",exact:true}).click()
  await expect(trigger).toBeFocused()
  expect(saves).toBe(1)
  await page.setViewportSize({width:1440,height:940})
  await page.getByTestId("composer-sources-trigger").click()
  await page.getByRole("radio",{name:"自由问答"}).click()
  await page.getByRole("button",{name:"关闭资料选择菜单"}).click()
  await page.getByRole("textbox",{name:"输入课程问题"}).fill("如何理解卷积？")
  await page.getByRole("button",{name:"发送",exact:true}).click()
  await expect.poll(()=>sent).toMatchObject({provider:"hub",provider_id,model,reasoning_effort:"high"})
})

test("来源状态常驻、文件拖放与行内删除",async({page, request, baseURL},info)=>{
  const title = "信号实验"
  const headers = { Origin:baseURL!, "X-ExamNotebook-Action":"workspace" }
  const {id} = await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const path = "/api/v1/notebooks/" + id
  const folder = await (await request.post(path + "/source-folders",{headers,data:{name:"参考讲义"}})).json()
  for (const name of ["第六节　矩形脉冲的频谱与信号带宽.md","仿真实验.md","报告草稿.md"]) {
    expect((await request.post(path + "/sources",{headers,multipart:{
      file:{name,mimeType:"text/markdown",buffer:Buffer.from(name + " 信号的频谱与带宽")}
    }})).ok()).toBeTruthy()
  }
  await page.route("**/notebooks/"+id+"/sources",async route=>{
    const response = await route.fetch()
    const list = await response.json()
    for (const item of list) {
      if (item.filename==="报告草稿.md") item.index_status="failed"
      if (item.filename==="仿真实验.md") item.index_status="indexing"
    }
    await route.fulfill({response,json:list})
  })
  await enter(page,title)
  const rows = page.locator(".sn-sources-item-wrap[data-source-id]")
  for(const status of ["failed","indexing"]) {
    const row = rows.and(page.locator('[data-index-status="'+status+'"]'))
    await row.hover()
    const source = await row.getAttribute("data-source-id")
    const badge = (await row.locator(".sn-sources-index-state").boundingBox())!
    const actions = page.locator('.sn-sources-index-slot[data-source-id="'+source+'"]')
    expect(badge.x + badge.width).toBeLessThanOrEqual((await actions.locator("button").first().boundingBox())!.x)
  }
  await page.mouse.move(640,440)
  const alertSlot = page.locator(".sn-sources-index-slot[data-alert]:not(.is-selected)").first()
  await expect(alertSlot).toHaveCSS("--action-bg","transparent")
  await capture(page,info,"sources-status-light")
  await page.unrouteAll({behavior:"wait"})
  const ready = rows.filter({hasText:"矩形脉冲"})
  const file = ready.locator(".sn-sources-row")
  const sourceId = await ready.getAttribute("data-source-id")
  const controls = page.locator('.sn-sources-index-slot[data-source-id="'+sourceId+'"]')
  await expect(controls.locator("button").last()).toHaveCSS("pointer-events","none")
  await file.dragTo(page.locator(".sn-sources-folder-row").filter({hasText:"参考讲义"}))
  await expect(ready).toHaveAttribute("data-folder-member",folder.id)
  await file.click()
  await expect(file).toHaveAttribute("aria-current","true")
  await page.mouse.move(740,400)
  await expect(controls.locator("button").last()).toHaveCSS("pointer-events","none")
  await dark(page)
  await file.hover()
  await capture(page,info,"sources-selected-dark")
  await controls.locator(".sn-sources-delete-btn").click()
  await page.getByRole("button",{name:"确认删除",exact:true}).click()
  await expect(ready).toHaveCount(0)
})


test("真实覆盖预估按范围计数并说明预算回退", async ({page, request, baseURL}, info) => {
  test.setTimeout(75000)
  const title = "海岸动力学"
  const headers = { Origin: baseURL!, "X-ExamNotebook-Action":"workspace" }
  const {id} = await (await request.post("/api/v1/notebooks", {headers, data:{title}})).json()
  const path = "/api/v1/notebooks/" + id
  const provider = await request.post("/api/v1/providers", { headers, data: {
    preset_id:"openai", name:"本机测试", base_url:"http://127.0.0.1:1/v1",
    api_key:"synthetic", enabled:true, models:[
      {id:"gpt-4.1", display_name:"海岸大窗口", context_window:1000000},
      {id:"small-test", display_name:"海岸小窗口", context_window:32000},
    ],
  }})
  expect(provider.ok()).toBeTruthy()
  for (let i=0;i<18;i++) {
    const name = (["第八章 海岸地貌（上）","第8讲 海岸地貌（下）","第九章 潮汐"] [i] ?? ("第"+(20+i)+"章 海洋调查"))+".md"
    const text = i===2 ? "涨落潮与潮差。" : i<2 ? "海岸地貌包括岬角、沙洲与海湾。" : "调查技术及演示。"
    expect((await request.post(path+"/sources", {headers,multipart:{file:{name,mimeType:"text/markdown",
      buffer:Buffer.from(name+"\n"+text.repeat(10))}}})).ok()).toBeTruthy()
  }
  await expect.poll(async () => (await (await request.get(path+"/sources")).json())
    .filter((s:{index_status:string})=>s.index_status==="ready").length).toBe(18)
  await enter(page,title)
  await page.locator('[data-studio-item-id="quiz"]').click()
  const picker=page.getByLabel("选择 Forge 生成模型")
  const choose=async (name:string)=>{
    await picker.click()
    await page.getByRole("option",{name:new RegExp(name)}).click()
  }
  const tiers=page.getByRole("group",{name:"资料预算"})
  const notice=page.getByTestId("evidence-coverage-notice")
  const effective=page.getByTestId("quiz-budget-effective")
  const hint=page.getByPlaceholder(/重点出傅里叶/)
  const update=async (text:string)=>{
    if (!await hint.isVisible()) await page.locator(".sn-plan-form:visible .sn-custom-options > summary").first().click()
    await hint.fill(text)
    await expect(notice).not.toContainText("更新中")
    await tiers.scrollIntoViewIfNeeded()
  }
  const topic="仅基于第八、九章"
  for (const theme of ["light","dark"] as const) {
    if(theme==="dark") await dark(page)
    const shots=async (key:string)=>{
      await tiers.scrollIntoViewIfNeeded()
      expect(await tiers.getByRole("button").evaluateAll(buttons =>
        buttons.every(button => button.clientHeight < 46 && button.scrollWidth <= button.clientWidth)
      )).toBeTruthy()
      await capture(page,info,key+"-desktop-"+theme)
      await page.setViewportSize({width:390,height:844})
      await compactTheme(page,theme)
      await notice.scrollIntoViewIfNeeded()
      expect(await tiers.evaluate(el=>el.scrollWidth-el.clientWidth)).toBe(0)
      if (key === "focused-1m") {
        const touch = await page.context().newCDPSession(page)
        await touch.send("Emulation.setTouchEmulationEnabled", {enabled:true})
        for (const [label, limit] of [["标准","200,000"],["扩展","400,000"]]) {
          const box = (await tiers.getByRole("button",{name:new RegExp(label)}).boundingBox())!
          const point = {x:box.x+box.width/2, y:box.y+box.height/2}
          await touch.send("Input.dispatchTouchEvent", {type:"touchStart", touchPoints:[point]})
          await touch.send("Input.dispatchTouchEvent", {type:"touchEnd", touchPoints:[]})
          await expect(effective).toContainText(limit + " tokens")
        }
        await touch.send("Emulation.setTouchEmulationEnabled", {enabled:false})
        await touch.detach()
      }
      await capture(page,info,key+"-phone-"+theme)
      await page.setViewportSize({width:1440,height:940})
      await expect(page.locator(".sn-workspace")).toHaveAttribute("data-layout","desktop")
    }
    await choose("海岸大窗口")
    await tiers.getByRole("button",{name:/标准/}).press("Enter")
    await expect(effective).toContainText("200,000 tokens")
    await update(topic)
    await expect(notice).toContainText("已聚焦 3/18 份")
    await expect(notice).toHaveAttribute("role","status")
    await tiers.getByRole("button",{name:/扩展/}).press("Space")
    await expect(effective).toContainText("400,000 tokens")
    await expect(notice).toContainText("范围内预计送入 100%")
    await shots("focused-1m")
    await update("只根据第七十章")
    await expect(notice).toHaveAttribute("role","alert")
    await expect(notice).toContainText("范围缺口")
    await shots("gap")
    await update(topic)
    await choose("海岸小窗口")
    await expect(effective).toContainText("均限")
    await expect(effective).not.toContainText("400,000 tokens")
    await shots("low")
  }
})
