import {test,expect} from "@playwright/test"

test("混合标签批关保留笔记、答题和进行中的任务",async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const nb=await (await request.post("/api/v1/notebooks",{headers,data:{title:"批量保护验证"}})).json()
  const upload=async(name:string)=>(await request.post("/api/v1/notebooks/"+nb.id+"/sources",{headers,multipart:{
    file:{name,mimeType:"text/markdown",buffer:Buffer.from("# "+name+"\n课程讲义")}
  }})).json()
  const s1=await upload("讲义甲.md")
  const s2=await upload("真题丙.md")
  let jobState="generating"
  await page.setViewportSize({width:1440,height:900})
    await page.route("**/api/v1/forge/models*", (r) => r.fulfill({
      json: { available: true, default_key: "f", models: [{ key: "f", provider_kind: "hub", provider_id: "f", provider_name: "模拟", model_id: "m", display_name: "测试模型", reasoning_efforts: ["low", "high"] }] },
    }))
    await page.route(`**/api/v1/notebooks/${nb.id}/forge/jobs`, (r) => {
      if (r.request().method() === "GET") {
        return r.fulfill({
          json: [{
            id: "mock-job-1", notebook_id: nb.id, kind: "exam_paper", title: "生成中的试卷",
            state: jobState, stage_label: "正在生成...", progress_pct: 50,
            result_id: null, result_count: 0, error: null,
            created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
          }],
        })
      }
      return r.continue()
    })
    const mockQuizObj = {
      id: "mock-quiz-1", notebook_id: nb.id, title: "未交卷的模拟小测",
      mode: "mock", status: "in_progress", difficulty: "default",
      total_count: 2, correct_count: 0,
      questions: [
        { index: 0, type: "single_choice", stem: "1+1等于几？", options: ["A. 1", "B. 2"], answer: "B", explanation: "2" },
        { index: 1, type: "true_false", stem: "2大于1吗？", options: ["正确", "错误"], answer: true, explanation: "yes" },
      ],
      answers: {}, pending_short: {}, source_ids: [s1.id], config: {},
      created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    }
    await page.route(`**/api/v1/notebooks/${nb.id}/forge/quizzes**`, (r) => {
      if (r.request().method() === "GET") {
        if (r.request().url().endsWith("/mock-quiz-1")) return r.fulfill({ json: mockQuizObj })
        return r.fulfill({ json: [mockQuizObj] })
      }
      return r.continue()
    })


  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).click()
  await page.getByRole("button",{name:nb.title,exact:true}).click()
  const tabs=page.locator('[data-workspace-tab-strip="true"] [role="tab"]')
  const tab=(name:string)=>tabs.filter({hasText:name}).first()
  const row=(name:string)=>page.locator(".sn-sources-row").filter({hasText:name}).first()
  await row(s2.filename).dblclick()
  await row(s1.filename).click()
  const btn=(name:string)=>page.getByRole("button",{name,exact:true}).first()
  await btn("笔记").click()
  await btn("新建笔记").click()
  await page.getByLabel("标题",{exact:true}).fill("未保存草稿标题")
  await page.getByLabel("正文",{exact:true}).fill("保留未保存草稿")
  const tool=async(id:string)=>{
    for(const name of ["展开 Forge 栏","工具与成果"]){
      if(await btn(name).isVisible())await btn(name).click()
    }
    await page.locator('[data-studio-item-id="'+id+'"]:visible').first().click()
  }
  await tool("quiz")
  const segments=page.locator(".sn-quiz-mode-segments")
  const mode=page.getByRole("combobox",{name:"刷题模式"})
  await expect(segments).toBeVisible()
  await expect(mode).toBeHidden()
  await page.screenshot({animations:"disabled",path:info.outputPath("wide.png")})
  await page.setViewportSize({width:390,height:820})
  await expect(segments).toBeHidden()
  await expect(mode).toBeVisible()
  await mode.click()
  await page.getByRole("option",{name:/模拟小测/}).click()
  await expect(mode).toContainText("模拟小测")
  await page.screenshot({animations:"disabled",path:info.outputPath("narrow.png")})
  await page.setViewportSize({width:1440,height:900})
  await expect(page.getByTestId("quiz-mode-mock")).toHaveAttribute("aria-pressed","true")
  await page.getByTestId("quiz-mode-instant").click()
  await page.getByTestId("quiz-mode-mock").click()
  await page.getByRole("button",{name:/未交卷的模拟小测/}).first().click()
  await page.locator(".sn-study-option:visible").nth(1).click()
  const key="examnotebook.quiz.v1:"+nb.id+":mock-quiz-1"
  await expect.poll(()=>page.evaluate(k=>JSON.parse(sessionStorage.getItem(k)??"{}").drafts?.[0],key)).toBe("B")
  await tool("exam-paper")
  await expect(tab("模拟试卷")).toBeVisible()
  const open=btn("已打开标签")
  await open.click()
  const dialog=page.locator("dialog.fusion-open-tabs")
  const search=dialog.getByRole("searchbox")
  await expect(search).toBeFocused()
  const checkPosition=async()=>{
    const r=(await dialog.boundingBox())!,v=page.viewportSize()!
    expect(Math.abs(r.x+r.width/2-v.width/2)).toBeLessThan(2)
    expect(Math.abs(r.y+r.height/2-v.height/2)).toBeLessThan(2)
    expect((await search.boundingBox())!.x-r.x).toBeGreaterThanOrEqual(12)
    const widths=await dialog.locator(".tab-batch button").evaluateAll(nodes=>nodes.map(n=>n.clientWidth))
    expect(Math.max(...widths)-Math.min(...widths)).toBeLessThanOrEqual(1)
    console.log("窗口与弹窗",v,r,widths)
  }
  await checkPosition()
  await page.screenshot({animations:"disabled",path:info.outputPath("tabs.png")})
  await search.fill("小测")
  await expect(dialog.locator(".tab-result")).toHaveCount(1)
  await page.keyboard.press("Escape")
  await expect(dialog).toBeHidden()
  await btn("切换明暗").click()
  await open.click()
  await page.setViewportSize({width:390,height:402})
  await checkPosition()
  const results=dialog.locator(".tab-results")
  expect(await results.evaluate(n=>n.scrollHeight-n.clientHeight)).toBeGreaterThan(0)
  await results.locator("button").last().focus()
  await expect.poll(()=>results.evaluate(n=>n.scrollTop)).toBeGreaterThan(0)
  await page.screenshot({animations:"disabled",path:info.outputPath("tabs-dark.png")})
  await page.keyboard.press("Escape")
  await page.setViewportSize({width:1440,height:900})
  await btn("标签菜单 未交卷的模拟小测").click()
  await page.getByRole("menuitem",{name:"左右分屏",exact:true}).click()
  await page.getByRole("dialog",{name:/左右分屏/}).getByRole("button",{name:/笔记.*可编辑/}).click()
  const host=page.locator(".sn-split-host")
  await expect(host).toHaveAttribute("data-split-mode","horizontal")
  await open.click()
  const batch=dialog.getByRole("button",{name:"关闭未固定"})
  page.once("dialog",d=>d.dismiss())
  await batch.click()
  await expect(tab("讲义甲")).toBeVisible()
  if(!await dialog.isVisible())await open.click()
  let message=""
  page.once("dialog",async d=>{message=d.message();await d.accept()})
  await batch.click()
  await expect(tab("讲义甲")).toHaveCount(0)
  await expect(host).toHaveAttribute("data-split-mode","horizontal")
  await expect(page.locator(".sn-study-option:visible").nth(1)).toHaveAttribute("aria-pressed","true")
  await page.screenshot({animations:"disabled",path:info.outputPath("after.png")})
  console.log("批关结果",message,await tabs.allTextContents())
  expect(message).toContain("关闭 1 个标签")
  for(const name of ["真题丙","笔记","未交卷的模拟小测","模拟试卷"])await expect(tab(name)).toBeVisible()
  await tab("交互测验").click()
  await expect(page.getByTestId("quiz-mode-mock")).toHaveAttribute("aria-pressed","true")
  await tab("笔记").click()
  await expect(page.getByLabel("正文",{exact:true})).toContainText("保留未保存草稿")
  await tab("未交卷的模拟小测").click()
  await expect(page.locator(".sn-study-option:visible").nth(1)).toHaveAttribute("aria-pressed","true")
  const finished=page.waitForResponse(r=>r.url().endsWith("/forge/jobs") && r.request().method()==="GET")
  jobState="completed"
  await finished
  await open.click()
  page.once("dialog",d=>d.accept())
  await dialog.getByRole("button",{name:"关闭右侧"}).click()
  await expect(tab("模拟试卷")).toHaveCount(0)
  await expect(tab("未交卷的模拟小测")).toBeVisible()
  await row(s1.filename).click()
  await tab("笔记").click()
  await open.click()
  page.once("dialog",d=>d.accept())
  await dialog.getByRole("button",{name:"关闭其他"}).click()
  await expect(tab("讲义甲")).toHaveCount(0)
  await tab("未交卷的模拟小测").click()
  await expect(page.locator(".sn-study-option:visible").nth(1)).toHaveAttribute("aria-pressed","true")
  await page.screenshot({animations:"disabled",path:info.outputPath("retained.png")})
})
