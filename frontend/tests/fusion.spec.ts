import {gesture,measure,pinchPdf} from "./reader-touch"
import {testWithMockChat} from "./mock-openai-sse"
import {test,expect} from "@playwright/test"

import {aligned} from "./alignment"
test.use({hasTouch:true})
test("Fusion 六档布局、抽屉、草稿与九工具入口",async({page,request,baseURL},info)=>{
  const title="数据结构 Fusion"
  const response=await request.post("/api/v1/notebooks",{headers:{Origin:baseURL!,"X-ExamNotebook-Action":"workspace"},data:{title}})
  expect(response.ok()).toBeTruthy()
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  const root=page.locator(".sn-workspace")
  const nav=page.getByRole("navigation",{name:"主导航"})
  const text=page.locator(".sn-journal-composer-input:visible").first()
  await text.fill("解释二叉搜索树")
  const shot=async(name:string)=>{await page.screenshot({path:info.outputPath(name+".png"),animations:"disabled"})}
  for(const [width,height] of [[320,680],[390,844],[768,1024],[1024,768],[1180,820],[1440,900]]){
    await page.setViewportSize({width,height})
    await expect(root).toHaveAttribute("data-fusion",width<640?"phone":width<1024?"portrait":"tablet")
    await expect(nav.getByRole("button")).toHaveCount(width<1024?3:11)
    await expect(text).toHaveValue("解释二叉搜索树")
    await shot("chat"+width)
    await nav.getByRole("button",{name:"来源",exact:true}).tap()
    await expect(page.locator("#sn-sources-pane")).toBeVisible()
    await shot("sources"+width)
    await nav.getByRole("button",{name:"Forge",exact:true}).tap()
    await page.getByRole("button",{name:"＋ 新建",exact:true}).tap()
    const dialog=page.getByRole("dialog",{name:"新建 Forge"})
    await expect(dialog.locator("div>button")).toHaveCount(9)
    await expect(dialog).toContainText("0 份资料")
    await shot("grid"+width)
    await dialog.getByRole("button",{name:"取消"}).tap()
    await nav.getByRole("button",{name:"对话",exact:true}).tap()
  }
  await page.setViewportSize({width:390,height:844})
  await page.getByTestId("composer-attach-trigger").tap()
  await expect(page.getByRole("button",{name:"选择文件"})).toBeVisible()
  await expect(page.locator(".fusion-attach button svg")).toHaveCount(2)
  await page.screenshot({animations:"disabled",path:info.outputPath("attachment-menu.png")})
  await page.keyboard.press("Escape")
  await expect(text).toHaveValue("解释二叉搜索树")
})

test("Fusion 会话与原件显式带入，不反写，首页独立选材",async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="选材隔离 Fusion"
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const url="/api/v1/notebooks/"+id+"/sources"
  for (const name of ["函数.md","集合.md"]){
    const uploaded=await request.post(url,{headers,multipart:{file:{name,mimeType:"text/markdown",buffer:Buffer.from("# "+name+"\n\n集合与函数的关系")}}})
    expect(uploaded.ok()).toBeTruthy()
  }
  await expect.poll(async()=>(await (await request.get(url)).json()).filter((x:{index_status:string})=>x.index_status==="ready").length).toBe(2)
  await page.setViewportSize({width:1440,height:900})
  await page.goto("/")
  await expect(page.locator(".sn-journal-composer-input:visible").first()).toBeVisible()
  await page.locator(".sn-mobile-nav").getByRole("button",{name:"来源",exact:true}).tap()
  await page.getByRole("button",{name:"切换课程"}).click()
  await page.getByRole("button",{name:title,exact:true}).click()
  await page.setViewportSize({width:390,height:844})
  const nav=page.getByRole("navigation",{name:"主导航"})
  const destination=async(name:string)=>{
    const back=page.getByRole("button",{name:"返回列表",exact:true})
    if(await back.isVisible())await back.tap()
    await nav.getByRole("button",{name,exact:true}).tap()
  }
  await destination("对话")
  const trigger=page.locator('[data-testid="composer-sources-trigger"]:visible').first()
  await trigger.tap()
  const sources=page.getByRole("region",{name:"课程资料与回答依据"})
  await sources.getByLabel(/函数.md/).check()
  await sources.getByLabel(/集合.md/).uncheck()
  await sources.getByRole("button",{name:"关闭资料选择菜单"}).tap()
  await expect(trigger).toHaveAttribute("data-count","1")
  const dialog=page.getByRole("dialog",{name:"新建 Forge"})
  const exam=page.getByRole("region",{name:"命题依据来源"})
  await page.getByRole("button",{name:"带入当前资料新建 Forge"}).tap()
  await dialog.getByText("模拟试卷").tap()
  await expect(exam.getByRole("status")).toHaveText("已选 1 / 2")
  await exam.getByText("修改来源").tap()
  await expect(exam.getByLabel(/函数.md/)).toBeChecked()
  await exam.getByText("清空",{exact:true}).tap()
  await destination("对话")
  await expect(trigger).toHaveAttribute("data-count","1")
  await destination("来源")
  await page.locator(".sn-sources-row").filter({hasText:"集合.md"}).tap()
  await expect(page.locator(".sn-mobile-nav-btn").first()).toHaveAttribute("aria-current","page")
  await expect(page.locator(".sn-mobile-nav-btn").nth(1)).not.toHaveAttribute("aria-current","page")
  await expect(page.locator(".sn-mobile-quick-actions .sn-icon-btn:visible")).toHaveCount(0)
  await page.getByRole("button",{name:"阅读工具"}).tap()
  await page.getByRole("button",{name:"带入 Forge",exact:true}).tap()
  await dialog.getByText("模拟试卷").tap()
  await expect(page.locator(".sn-mobile-nav-btn").nth(2)).toHaveAttribute("aria-current","page")
  await expect(page.locator(".sn-mobile-nav-btn").nth(1)).not.toHaveAttribute("aria-current","page")
  await expect(page.locator(".sn-pane-main .sn-tabbar")).toBeHidden()
  await expect(exam.getByRole("status")).toHaveText("已选 1 / 2")
  if(!await exam.getByLabel(/集合.md/).isVisible())await exam.getByText("修改来源").tap()
  await expect(exam.getByLabel(/集合.md/)).toBeChecked()
  await page.screenshot({path:info.outputPath("source-copy.png")})
  await destination("Forge")
  await page.getByRole("button",{name:"＋ 新建",exact:true}).tap()
  await dialog.getByText("模拟试卷").tap()
  await expect(exam.getByRole("status")).toHaveText("已选 0 / 2")
  await destination("对话")
  await expect(trigger).toHaveAttribute("data-count","1")
  await page.setViewportSize({width:1180,height:768})
  await destination("来源")
  await page.locator(".sn-sources-row").filter({hasText:"函数.md"}).tap()
  const left=page.getByRole("button",{name:"左侧全屏"})
  await left.tap()
  await expect(page.locator(".sn-split-host")).toHaveAttribute("data-expanded","0")
  expect(await page.locator(".sn-split-host").evaluate(el=>getComputedStyle(el).getPropertyValue("--sn-chat-max-width").trim())).not.toBe("100%")
  await page.keyboard.press("Escape")
  await page.getByRole("button",{name:"右侧全屏"}).tap()
  await page.getByRole("button",{name:"还原分栏"}).tap()
  await expect(left).toBeVisible()
  const divider=page.getByRole("separator",{name:"调整分屏比例"})
  await divider.press("Enter")
  const original=await divider.getAttribute("aria-valuenow")
  await divider.press("ArrowLeft")
  await expect(divider).not.toHaveAttribute("aria-valuenow",original!)
  const changed=await divider.getAttribute("aria-valuenow")
  await page.setViewportSize({width:768,height:1180})
  await expect(divider).toHaveCount(0)
  await page.setViewportSize({width:1180,height:768})
  await expect(divider).toHaveAttribute("aria-valuenow",changed!)
  await page.screenshot({path:info.outputPath("split.png")})
  const switches=page.locator(".fusion-side-tabs")
  await switches.getByText("笔记").tap()
  await expect(page.locator('[data-workspace-tab-pane="1"] .sn-journal').first()).toBeVisible()
  await switches.getByText("AI").tap()
  await expect(trigger).toHaveAttribute("data-count","1")
  await switches.getByText("目录").tap()
  const outline=page.getByRole("dialog",{name:"左侧目录"})
  await expect(outline).toBeVisible()
  await outline.getByRole("button",{name:"关闭",exact:true}).tap()
})

for(const width of [390,320,768,1180]) test("Fusion 手机九种生成表单模型、选材与提交区 "+width,async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="移动九工具"+width
  if(width===320) await page.addInitScript(()=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode:"dark"})))
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const url="/api/v1/notebooks/"+id+"/sources"
  expect((await request.post(url,{headers,multipart:{file:{name:"课程.md",mimeType:"text/markdown",buffer:Buffer.from("数据库关系代数课程讲义")}}})).ok()).toBeTruthy()
  await expect.poll(async()=>(await (await request.get(url)).json())[0]?.index_status).toBe("ready")
  await page.route("**/api/v1/forge/models*",route=>route.fulfill({json:{available:true,default_key:"fixture",models:[
    {key:"fixture",provider_kind:"hub",provider_id:"fixture",provider_name:"模拟 API",model_id:"fixture",display_name:"测试模型",reasoning_efforts:["low","high"]}]}}))
  await page.setViewportSize({width,height:844})
  await page.goto("/")
  await expect(page.locator(".sn-journal-composer-input:visible").first()).toBeVisible()
  const nav=page.getByRole("navigation",{name:"主导航"})
  await nav.getByRole("button",{name:"来源",exact:true}).tap()
  await page.getByRole("button",{name:"切换课程"}).tap()
  await page.getByRole("button",{name:title,exact:true}).tap()
  for(let index=0;index<9;index++){
    const back=page.getByRole("button",{name:"返回列表",exact:true})
    if(await back.isVisible()) await back.tap()
    else await nav.getByRole("button",{name:"Forge",exact:true}).tap()
    await page.getByRole("button",{name:"＋ 新建",exact:true}).tap()
    const tile=page.locator(".fusion-create>div>button").nth(index)
    const name=await tile.innerText()
    await tile.tap()
    const form=page.locator(".sn-plan-form:visible")
    await expect(form,name).toHaveCount(1)
    await expect(form.locator(":scope > .sn-forge-model-picker"),name).toBeInViewport()
    if(width===1180){
      const divider=page.getByRole("separator",{name:"调整分屏比例"})
      await expect(divider).toBeVisible()
      await divider.press("Home")
      await expect(form).toBeVisible()
      expect((await form.boundingBox())!.width).toBeLessThan(300)
    }
    await expect(form.locator(".sn-plan-submit"),name).toBeInViewport()
    await expect(form.locator(".sn-forge-sources-ops [role=status]"),name).toHaveText("已选 0 / 1")
    for(const trigger of await form.locator(".sn-forge-model-trigger").all()){
      const bounds=await trigger.evaluate(el=>{
        const arrow=el.querySelector(".sn-forge-model-chevron")!.getBoundingClientRect()
        return [arrow.right-el.getBoundingClientRect().right,el.querySelector(".sn-forge-model-trigger-name")!.getBoundingClientRect().width]
      })
      expect(bounds[0]).toBeLessThanOrEqual(0)
      expect(bounds[1]).toBeGreaterThan(40)
    }
    await page.screenshot({path:info.outputPath("form-"+index+".png"),animations:"disabled"})
    if(width===320 && index===0 || width===1180 && index===1){
      await form.locator(".sn-forge-model-trigger").first().tap()
      const model=page.getByRole("dialog",{name:"选择模型"})
      await expect(model.getByText("测试模型").first()).toBeVisible()
      await page.screenshot({path:info.outputPath("model.png"),animations:"disabled"})
      await model.getByRole("button",{name:"关闭"}).tap()
    }
    if(width===390) await info.attach("form-"+index+"-text",{body:Buffer.from(await form.innerText()),contentType:"text/plain"})
    expect(await form.innerText()).not.toMatch(/原厂档位|完整教学 PPT 课件|指定固定张数|智能按需定数/)
    await expect(form.locator(".sn-forge-sources-head strong")).toHaveText("来源资料")
    await expect(page.getByText(/请先选择生成资料/)).toHaveCount(0)
    if(index===3){
      await form.locator(".sn-custom-options > summary").tap()
      await expect(form.locator(".sn-custom-options")).toHaveJSProperty("open",true)
      for(const n of [3,5,6]){
        const slider=form.locator('[data-segments="'+n+'"]').first()
        const buttons=slider.locator("button")
        await expect(buttons).toHaveCount(n)
        for(let i=0;i<n;i++){
          const b=buttons.nth(i)
          await b.evaluate(el=>el.scrollIntoView({block:"center"}))
          await b.tap({timeout:2500})
          await expect(b).toHaveAttribute("aria-pressed","true")
          expect(await b.evaluate(el=>{
            const text=document.createRange()
            text.selectNodeContents(el)
            const a=el.getBoundingClientRect(), t=text.getBoundingClientRect()
            return Math.abs(t.left+t.width/2-a.left-a.width/2)
          })).toBeLessThan(2)
        }
        const widths=await buttons.evaluateAll(xs=>xs.map(x=>x.getBoundingClientRect().width))
        expect(Math.max(...widths)-Math.min(...widths)).toBeLessThan(1)
        await page.screenshot({path:info.outputPath("segments-"+n+".png"),animations:"disabled"})
      }
    }
    const submit=form.locator(".sn-plan-submit button").last()
    const reachedEnd=await form.locator(".sn-plan-submit").evaluate(footer=>{
      let host=footer.parentElement
      while(host && !(host.scrollHeight>host.clientHeight && /auto|scroll/.test(getComputedStyle(host).overflowY)))host=host.parentElement
      if(host)host.scrollTop=host.scrollHeight
      const previous=footer.previousElementSibling?.getBoundingClientRect()
      return !previous || previous.bottom<=footer.getBoundingClientRect().top+1
    })
    expect(reachedEnd,name).toBe(true)
    const last=form.locator(".sn-plan-submit").last()
    await expect(last).toBeInViewport({ratio:0.95})
    await page.screenshot({path:info.outputPath("last-"+index+".png"),animations:"disabled"})
    await submit.tap({timeout:3000})
    await expect(form.locator("[data-edit-sources]")).toHaveAttribute("aria-expanded","true")
    await expect(form.getByText("请选择来源资料，或开启自由生成。")).toBeInViewport()
    await expect(submit).toBeInViewport()
    await page.screenshot({path:info.outputPath("validation-"+index+".png"),animations:"disabled"})
  }
})

test("Fusion 手机设置分组搜索、详情返回与平板主从", async ({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!, "X-ExamNotebook-Action":"workspace"}
  expect((await request.post("/api/v1/notebooks",{headers,data:{title:"权限设置课程"}})).ok()).toBe(true)
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  await page.getByRole("button",{name:"设置",exact:true}).first().tap()
  const search=page.getByRole("searchbox",{name:"搜索设置"})
  await expect(search).toBeVisible()
  await expect(page.getByRole("tab",{name:/Obsidian|存储/})).toHaveCount(0)
  for(const width of [320,390,1180]){
    await page.setViewportSize({width,height:820})
    await page.getByRole("tab",{name:/外观/}).first().tap()
    for(const [name,selector] of [["scale",".sn-scale-controls-meta"],["read",".sn-study-slider"],["switch",".sn-appearance-grid label:has(input[type=checkbox])"]]){
      await page.locator(selector).first().evaluate(el=>el.scrollIntoView({block:"center"}))
      await page.screenshot({path:info.outputPath(name+width+".png"),animations:"disabled"})
    }
    if(width<700)await page.getByRole("button",{name:"返回设置列表"}).tap()
    await page.getByRole("tab",{name:/学习偏好|个性化/}).first().tap()
    await expect(page.locator(".sn-learning .sn-three").first()).toBeVisible()
    await page.screenshot({path:info.outputPath("prefs"+width+".png"),animations:"disabled"})
    await page.locator(".sn-learning input[type=checkbox]").first().evaluate(el=>el.scrollIntoView({block:"center"}))
    await page.screenshot({path:info.outputPath("checks"+width+".png"),animations:"disabled"})
    await page.setViewportSize({width:390,height:844})
    const back=page.getByRole("button",{name:"返回设置列表"})
    if(await back.isVisible())await back.tap()
  }
  await search.fill("帮助")
  await page.getByRole("tab",{name:"帮助与版本"}).tap()
  await expect(page.getByText("安装、权限与直连")).toBeVisible()
  await expect(search).toBeHidden()
  await page.screenshot({path:info.outputPath("settings-phone.png"),animations:"disabled"})
  await page.getByRole("button",{name:"返回设置列表"}).tap()
  await search.fill("代码")
  await page.getByRole("tab",{name:"代码与排版"}).tap()
  await page.setViewportSize({width:1180,height:820})
  await expect(search).toBeVisible()
  await expect(page.getByRole("tabpanel",{name:"代码与排版"})).toBeVisible()
  await page.screenshot({path:info.outputPath("settings-tablet.png"),animations:"disabled"})
  await page.getByRole("button",{name:"关闭设置"}).tap()
  await expect(search).toHaveCount(0)
})

test("Fusion 浏览器返回逐层退出，保留对话草稿",async({page,request,baseURL})=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  expect((await request.post("/api/v1/notebooks",{headers,data:{title:"返回层级练习"}})).ok()).toBe(true)
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  const input=page.locator(".sn-journal-composer-input:visible").first()
  await input.fill("待补的思路")
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).tap()
  await page.getByRole("button",{name:"＋ 新建",exact:true}).tap()
  const dialog=page.getByRole("dialog",{name:"新建 Forge"})
  await expect(dialog).toBeVisible()
  await page.goBack()
  await expect(dialog).toHaveCount(0)
  await page.goBack()
  await expect(input).toHaveValue("待补的思路")
  await page.getByRole("button",{name:"设置",exact:true}).first().tap()
  await page.getByRole("tab",{name:"帮助与版本"}).tap()
  await page.goBack()
  await expect(page.getByRole("searchbox",{name:"搜索设置"})).toBeVisible()
  await page.goBack()
  await expect(input).toBeVisible()
})

const subject="关系模式与第二范式"
const outline=["候选码","部分依赖","第二范式"].map(title=>({title,goal:"掌握"+title+"的定义及其对关系模式设计的影响",estimated_minutes:14,key_concepts:[title,"函数依赖"]}))
const slides=Array.from({length:12},(_,i)=>({
  index:i+1,title:subject+" "+(i+1),layout:i===0?"cover":"content",subtitle:"依赖分解",section_tag:"关系数据库",
  bullets:["学号决定姓名","学号和课号共同决定成绩"],speaker_notes:"逐个验证候选码并拆分学生表。",takeaway:"消除部分依赖",
}))
function reply(kind:string,attempt:number){
  switch(kind){
    case "exam_paper":return "# 练习\n\n## 一、简答题\n\n"+Array.from({length:24},(_,i)=>
      (i+1)+". 什么是候选码？结合学生选课关系说明属性闭包的求法，并说明第"+(i+1)+"组函数依赖中哪些属性不可删除。").join("\n\n")+
      "\n\n## 参考答案\n\n"+Array.from({length:24},(_,i)=>(i+1)+". 答案：最小的超码。").join("\n\n")
    case "study_book":return JSON.stringify(attempt===1?{title:subject,subtitle:"范式分解",chapters:outline}:{blocks:[
      {block_type:"intro",title:"导学",summary_markdown:"先确定候选码再判断函数依赖。",learning_goals:["掌握候选码"],prerequisite_hint:"理解属性",source_refs:["数据库.md"]},
      {block_type:"concept",title:"候选码",markdown:"候选码是最小的超码。",key_takeaway:"最小性",visual_kind:"none",visual_code:"",source_refs:["数据库.md"]},
    ]})
    case "flashcards":return JSON.stringify({cards:outline.map(o=>({card_type:"qa",front:"如何理解"+o.title+"？",back:o.goal,tags:["数据库"],source_citation:"数据库.md"})),has_more:false})
    case "quiz":return JSON.stringify({questions:["什么是候选码？","何为超码？"].map(stem=>({type:"short_answer",stem,answer:"最小的超码。",options:[],explanation:"不能移除任何属性。",knowledge_point:"关系模式",hint:"",source_citation:"数据库.md"}))})
    case "presentation":return JSON.stringify({title:subject,slides})
    case "audio_overview":return JSON.stringify({title:subject,turns:[{speaker:"host",text:"如何识别关系模式的候选码？"},{speaker:"guest",text:"它必须唯一确定元组，并且没有多余的属性。"}]})
    case "interactive_html":return '<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>候选码</title></head><body><h1>候选码</h1><p>选课表的组合码有哪些属性？</p><button id="answer">查看答案</button><output></output><script>document.querySelector("button").onclick=()=>document.querySelector("output").textContent="学号和课号"</script></body></html>'
    default:return "# "+subject+"\n\n## 候选码\n\n- 唯一性\n- 最小性\n\n## 部分依赖\n\n- 学号决定姓名\n- 学号和课号共同决定成绩\n\n## 第二范式\n\n- 分解为学生和选课关系"
  }
}
for(const [kind,label,submit] of [
  ["quiz","随堂测验","quiz-generate-btn"],["exam_paper","模拟试卷","exam-generate-btn"],
  ["flashcards","记忆卡","flashcard-generate-btn"],["mindmap","思维导图","mindmap-generate-btn"],
  ["report","精选报告","report-generate-btn"],["presentation","教学 PPT","ppt-generate-btn"],
  ["interactive_html","交互网页","html-create-submit"],["study_book","精讲教材","book-generate-outline-btn"],
  ["audio_overview","音频概览","audio-generate-btn"],
]){
  const mobile=testWithMockChat("课程回环",[],attempt=>({chunks:[reply(kind,attempt)],finishReason:"stop"}))
  mobile("手机制作与重开 "+label,async({page,request,baseURL,upstream},info)=>{
    const title="数据库实验 "+label
    const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
    let tts=""
    if(kind==="audio_overview"){
      const provider=await request.post("/api/v1/providers",{headers,data:{preset_id:"vllm",name:"本地配音",protocol:"openai_compat",
        base_url:"http://127.0.0.1:"+upstream.port+"/v1",api_key:"synthetic-fixture",enabled:true,
        models:[{id:"fixture-tts",display_name:"离线配音",slots:["tts"],output_modalities:["audio"]}]}})
      expect(provider.ok(),await provider.text()).toBeTruthy()
      tts=(await provider.json()).id
    }
    try{
      const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
      const path="/api/v1/notebooks/"+id
      expect((await request.post(path+"/sources",{headers,multipart:{file:{name:"数据库.md",mimeType:"text/markdown",buffer:Buffer.from("# "+subject+"\n学号和课号共同决定成绩。学号决定姓名。候选码必须具备唯一性和最小性。")}}})).ok()).toBeTruthy()
      await expect.poll(async()=>(await (await request.get(path+"/sources")).json())[0]?.index_status).toBe("ready")
      await page.setViewportSize({width:390,height:844})
      await page.goto("/")
      await page.getByRole("button",{name:"切换课程",exact:true}).tap()
      await page.getByRole("button",{name:title,exact:true}).tap()
      const forge=page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"Forge"}).or(page.getByRole("button",{name:"返回列表",exact:true})).filter({visible:true}).first()
      await forge.tap()
      await page.getByRole("button",{name:"＋ 新建"}).tap()
      await page.getByRole("dialog",{name:"新建 Forge"}).getByText(label,{exact:true}).tap()
      const form=page.locator(".sn-plan-form:visible")
      await form.locator("[data-edit-sources]").tap()
      await form.getByLabel("数据库.md",{exact:true}).check()
      await form.locator("[data-edit-sources]").tap()
      if(kind==="quiz"){
        await form.getByRole("button",{name:"全部归零"}).tap()
        await form.getByRole("spinbutton",{name:"简答题"}).fill("2")
      }
      if(kind==="exam_paper"){
        await form.locator(".sn-custom-options > summary").tap()
        await form.getByTestId("exam-quality-fast").tap()
      }
      if(tts){
        const picker=form.getByTestId("audio-tts-model-select")
        await picker.tap()
        await page.getByRole("option",{name:/离线配音/}).tap()
        await expect(picker).toContainText("离线配音")
        const payload=page.waitForRequest(req=>req.method()==="POST" && req.url().includes("/forge/"))
        await page.route("**/forge/**",route=>{
          const req=route.request()
          if(req.method()==="POST"){
            const body=req.postDataJSON()
            const voice=body?.payload?.tts
            if(body?.kind!=="audio_overview" || voice?.model_id!=="fixture-tts" ||
               voice.provider_id!==tts || voice.engine!=="openai_compat")return route.abort()
          }
          return route.continue()
        })
        await form.getByTestId(submit).tap()
        expect((await payload).postData()).toContain("fixture-tts")
      }else await form.getByTestId(submit).tap()
      await expect.poll(()=>upstream.requests.length,{timeout:5000}).toBeGreaterThan(0)
      if(kind==="study_book"){
        await page.getByRole("button",{name:/确认目录并编排/}).tap({timeout:6000})
        await expect.poll(()=>upstream.requests.length).toBeGreaterThan(1)
      }
      await forge.tap()
      const item=page.locator('[data-forge-feed-kind="'+kind+'"]:visible').first()
      await expect(item).toBeVisible({timeout:9500})
      const asset=await item.getAttribute("data-forge-feed-id")
      if(tts)expect(upstream.requests.some(req=>req.body.model==="fixture-tts")).toBe(true)
      await item.tap()
      await expect(page.locator(".sn-forge-view:visible").first()).toBeVisible()
      await forge.tap()
      await page.evaluate(()=>{
        document.addEventListener("click",()=>{
          const start=performance.now()
          const sample=()=>{
            const el=Array.from(document.querySelectorAll(".sn-forge-view")).find(el=>el.getClientRects().length)
            if(el)(window as any).warmView=performance.now()-start
            else if(performance.now()-start<5000)requestAnimationFrame(sample)
          }
          requestAnimationFrame(sample)
        },{capture:true,once:true})
      })
      await page.locator('[data-forge-feed-id="'+asset+'"]:visible').first().tap()
      await expect(page.locator(".sn-forge-view:visible").first()).toBeVisible()
      await page.waitForFunction(()=>typeof (window as any).warmView==="number")
      console.log("WARM",kind,await page.evaluate(()=>(window as any).warmView))
      const reader=page.locator(".sn-forge-view:visible").first()
      await aligned(page,label+"阅读栏")
      const expected:Record<string,string>={
        study_book:"先确定候选码",quiz:"什么是候选码",exam_paper:"什么是候选码",
        report:"最小性",audio_overview:"如何识别关系模式",flashcards:"如何理解",
        presentation:"本页要点",mindmap:"思维导图",interactive_html:"预览"
      }
      if(["mindmap","interactive_html"].includes(kind)){
        await page.getByRole("button",{name:"阅读工具"}).tap()
        await expect(page.locator(".reader-actions")).toContainText(expected[kind])
        await page.locator(".reader-actions > header button").tap()
      }else await expect(reader).toContainText(expected[kind])
      if(["study_book","report","exam_paper"].includes(kind)){
        const stage=reader.locator("[data-document-pinch]:visible").first()
        await expect(stage).toBeVisible()
        const fixed=await page.locator(".reader-bar:visible").boundingBox()
        const body=stage.locator(":scope > *").first()
        const baseline=(await body.boundingBox())!
        await gesture(page,stage,"pinch")
        await expect(stage).toHaveAttribute("data-document-scale",/^2/)
        expect((await body.boundingBox())!.width).toBeGreaterThan(baseline.width*2)
        expect(await page.locator(".reader-bar:visible").boundingBox()).toEqual(fixed)
        await page.screenshot({path:info.outputPath(kind+"-pinch.png")})
        await stage.dblclick({position:{x:45,y:60}})
        await expect(stage).toHaveAttribute("data-document-scale","1")
        expect(Math.abs((await body.boundingBox())!.width-baseline.width)).toBeLessThan(1)
      }
      if(kind==="interactive_html"){
        await reader.getByRole("button",{name:"全屏",exact:true}).tap()
        const document=reader.frameLocator("iframe").first()
        await document.getByText("查看答案").click()
        await expect(document.getByText("学号和课号")).toBeVisible()
        const body=document.locator("body")
        const frame=reader.locator("iframe").first()
        const fixed=await frame.boundingBox()
        await gesture(page,frame,"pinch")
        await expect(body).toHaveCSS("transform",/matrix/)
        expect(await frame.boundingBox()).toEqual(fixed)
        await document.locator("h1").dblclick()
        await expect(body).toHaveCSS("transform","none")
      }
      if(kind==="audio_overview"){
        const audio=reader.locator("audio")
        await reader.locator(".sn-audio-play-btn").tap()
        await expect.poll(()=>audio.evaluate(el=>el.paused)).toBe(false)
        await reader.locator(".sn-audio-turn-card").last().tap()
        await expect.poll(()=>audio.evaluate(el=>el.currentTime)).toBeGreaterThan(0)
      }
      if(kind==="presentation"){
        const stage=reader.locator(".sn-ppt-slide-transition-frame")
        const slide=stage.locator(".sn-ppt-scale-host")
        for(const width of [390,412]){
          await page.setViewportSize({width,height:width===390?844:915})
          await stage.evaluate(async el=>{await Promise.all(el.getAnimations().map(a=>a.finished))})
          await page.waitForTimeout(400)
          const box=(await stage.boundingBox())!
          const bars=()=>page.locator(".reader-bar:visible,.reader-bar button:visible").evaluateAll(nodes=>nodes.map(el=>{
            const r=el.getBoundingClientRect()
            return [r.width,r.height]
          }))
          const fixed=await bars()
          expect(fixed.length).toBeGreaterThan(0)
          const shot=async(step:string)=>{await page.screenshot({path:info.outputPath("slide-"+width+"-"+step+".png")})}
          await shot("before")
          const center=async()=>{
            const rect=(await slide.boundingBox())!
            return [rect.x+rect.width/2,rect.y+rect.height/2]
          }
          const start=await center()
          const check=async(step:string)=>{
            expect(await stage.boundingBox()).toEqual(box)
            expect(await bars()).toEqual(fixed)
            const current=await center()
            const drift=Math.hypot(current[0]-start[0],current[1]-start[1])
            console.log("SLIDE",width,step,JSON.stringify({fixed,box,drift}))
            expect(drift).toBeLessThan(2)
            await shot(step)
          }
          await gesture(page,stage,"pinch",()=>check("moving"))
          await expect(stage).toHaveAttribute("data-document-scale",/^2/)
          await check("after")
          await gesture(page,stage,"pan")
          await expect(stage).toHaveAttribute("data-document-scale",/^2/)
          expect(await bars()).toEqual(fixed)
          await stage.dblclick({position:{x:80,y:80}})
          await expect(stage).toHaveAttribute("data-document-scale","1")
        }
        await page.setViewportSize({width:844,height:390})
        await gesture(page,reader.locator(".sn-ppt-stage-main"),"swipe")
        await page.getByRole("button",{name:"阅读工具"}).tap()
        await page.locator(".reader-actions .reader-subpage").tap()
        await expect(page.locator(".reader-actions .sn-ppt-mini-thumb").nth(1)).toHaveClass(/is-active/)
        await page.keyboard.press("Escape")
        await page.locator(".reader-actions > header button").tap()
        await page.screenshot({path:info.outputPath("landscape.png")})
        await page.setViewportSize({width:390,height:844})
        await reader.getByText(/本页要点/).first().tap()
        await expect(reader.locator(".fusion-slide")).toHaveAttribute("open","")
      }
      for(const width of [360,390]){
        await page.setViewportSize(width===360?{width,height:648}:{width,height:844})
        if(kind==="mindmap"){
          const metrics=()=>reader.locator(".sn-forge-mindmap-host").evaluate(el=>{
            const rect=el.getBoundingClientRect()
            return Array.from(el.querySelectorAll(".smm-node")).map(node=>{
              const text=node.querySelector("text, p")??node
              const box=text.getBoundingClientRect()
              const svg=node as SVGGraphicsElement
              const size=parseFloat(getComputedStyle(text).fontSize)*(svg.getScreenCTM()?.a??1)
              return {title:node.textContent,h:box.height,size,left:box.left-rect.left,right:rect.right-box.right,inside:box.left>=rect.left && box.right<=rect.right}
            })
          })
          await reader.locator(".map-controls").getByText("适配").tap()
          await expect.poll(async()=>(await reader.locator(".sn-forge-mindmap-host").boundingBox())!.width).toBeLessThanOrEqual(width)
          await expect.poll(async()=>(await metrics()).filter(m=>m.inside).length).toBe(9)
          await reader.locator(".map-controls").getByText("复位").tap()
          console.log("MAP reset",width,JSON.stringify(await metrics()))
          await page.screenshot({path:info.outputPath("reset-"+width+".png")})
          await expect.poll(async()=>(await metrics()).filter(m=>m.inside && m.h>=12).length).toBeGreaterThanOrEqual(3)
          const visible=await metrics()
          expect(visible.find(m=>m.title?.includes("关系模式"))?.h).toBeGreaterThanOrEqual(15)
          expect(visible.find(m=>m.title?.includes("关系模式"))?.size).toBeGreaterThanOrEqual(15)
          console.log("MAP readable",width,JSON.stringify(visible))
        }
        await page.screenshot({path:info.outputPath(kind+width+".png"),animations:"disabled"})
        if(["quiz","exam_paper","flashcards","mindmap","report","study_book","audio_overview","presentation","interactive_html"].includes(kind)){
          const area=reader.locator(".sn-forge-body,.sn-book-paper-stage,.sn-html-reader-body").first()
          await measure(page,area,kind)
        }
        console.log("BOX",kind,width,await reader.evaluate(el=>JSON.stringify(Array.from(el.querySelectorAll(".sn-forge-body,.sn-forge-body > *,iframe,canvas")).filter(e=>e.clientHeight>40).slice(0,12).map(e=>[e.className,Math.round(e.getBoundingClientRect().top),e.clientHeight]))))
      }
      await page.setViewportSize({width:390,height:844})
      const tools=page.getByRole("button",{name:"阅读工具",exact:true})
      const panel=page.getByRole("dialog",{name:"阅读操作",exact:true})
      const body=reader.locator(".sn-forge-body,.sn-book-paper-stage,.sn-html-reader-body").first()
      const prior=await body.boundingBox()
      await tools.tap()
      await expect(panel).toBeVisible()
      expect(await body.boundingBox()).toEqual(prior)
      await expect(panel.getByRole("button").first()).toBeVisible()
      await page.screenshot({path:info.outputPath("actions-"+kind+".png"),animations:"disabled"})
      if(["exam_paper","mindmap","interactive_html","presentation","report"].includes(kind)){
        await panel.getByRole("button",{name:"修改",exact:true}).tap()
        await expect(panel.locator("[data-group=edit]")).toBeVisible()
        await page.screenshot({path:info.outputPath("edit-"+kind+".png"),animations:"disabled"})
        await panel.locator("[data-group=edit]").getByTestId("forge-model-trigger").tap()
        await expect(page.getByRole("dialog",{name:"选择模型"})).toBeVisible()
        const search=page.getByRole("textbox",{name:"搜索 Forge 模型"})
        expect((await search.boundingBox())!.width).toBeGreaterThan(145)
        await search.fill("课程")
        await page.screenshot({path:info.outputPath("model-"+kind+".png"),animations:"disabled"})
        await page.keyboard.press("Escape")
        await expect(panel.locator("[data-group=edit]")).toBeVisible()
        await panel.getByRole("button",{name:"工具",exact:true}).tap()
      }
      if(kind==="report" || kind==="presentation"){
        const label=kind==="report"?"选择报告导出格式":"选择 PPT 导出格式"
        await panel.getByRole("button",{name:label}).tap()
        await expect(page.getByRole("dialog",{name:label})).toBeVisible()
        await page.screenshot({path:info.outputPath("export-"+kind+".png"),animations:"disabled"})
        await page.keyboard.press("Escape")
      }
      if(["report","audio_overview","presentation","interactive_html"].includes(kind)){
        const remove=panel.locator('button[aria-label^="删除"],button[title^="删除"]').first()
        await remove.tap()
        const confirm=page.getByRole("dialog",{name:"确认删除",exact:true})
        await expect(confirm).toBeVisible()
        await page.screenshot({path:info.outputPath("confirm-"+kind+".png"),animations:"disabled"})
        await confirm.getByRole("button",{name:"取消"}).tap()
        await expect(panel).toBeVisible()
        await expect(body).toBeVisible()
      }
      if(kind==="study_book"){
        for(const [id,name] of [["layout","版式与翻页"],["style","本章风格"],["tools","教材工具"]]){
          await panel.getByTestId("book-"+id+"-toggle-btn").tap()
          const child=page.getByRole("dialog",{name,exact:true})
          await expect(child).toBeVisible()
          await page.screenshot({path:info.outputPath("book-"+id+".png"),animations:"disabled"})
          await child.getByRole("button",{name:"关闭",exact:true}).tap()
        }
      }
      if(kind==="flashcards"){
        await panel.getByText("离线刷卡/记笔记暂存包 ›").tap()
        await page.screenshot({path:info.outputPath("offline.png"),animations:"disabled"})
        await page.keyboard.press("Escape")
      }
      await panel.getByRole("button",{name:"完成",exact:true}).tap()
      if(kind==="exam_paper"){
        info.setTimeout(65000)
        await page.setViewportSize({width:1180,height:820})
        await tools.tap()
        await expect(panel).toBeVisible()
        await page.screenshot({path:info.outputPath("side.png"),animations:"disabled"})
        await panel.locator(":scope > header button").tap()
        for(const [width,height] of [[320,648],[360,648],[390,844],[844,390]]){
          await page.setViewportSize({width,height})
          const sheet=reader.locator(".sn-forge-exam-sheet")
          await measure(page,sheet,"sheet")
          await page.getByRole("button",{name:"沉浸阅读"}).tap()
          await measure(page,sheet,"immersive",.9)
          await page.getByRole("button",{name:"显示阅读栏"}).tap()
        }
        await page.setViewportSize({width:360,height:648})
        await page.getByRole("button",{name:"阅读工具"}).tap()
        await expect(page.getByLabel("阅读目录")).toBeVisible()
        const session=await page.context().newCDPSession(page)
        const start=await panel.evaluate(el=>{
          el.scrollTop=36
          return {overflow:el.scrollHeight-el.clientHeight,y:el.getBoundingClientRect().top+155}
        })
        expect(start.overflow).toBeGreaterThan(36)
        for(const dy of [0,20,60,100,140]){
          await session.send("Input.dispatchTouchEvent",{type:dy?"touchMove":"touchStart",touchPoints:[{x:112,y:start.y+dy}]})
        }
        expect(await panel.evaluate(el=>el.scrollTop)).toBe(0)
        expect(await panel.evaluate(el=>el.style.translate)).toContain("104px")
        await page.screenshot({path:info.outputPath("drag.png")})
        await session.send("Input.dispatchTouchEvent",{type:"touchCancel",touchPoints:[]})
        await expect.poll(()=>panel.evaluate(el=>el.style.translate)).toBe("")
        await expect(panel).toBeVisible()
        const version=panel.getByRole("combobox",{name:"试卷版本"})
        await version.tap()
        await page.screenshot({path:info.outputPath("version.png"),animations:"disabled"})
        await page.getByRole("option",{name:"空白答题卷"}).tap()
        await expect(version).toContainText("空白答题卷")
        await version.tap()
        await page.getByRole("option",{name:/完整/}).tap()
        for(const [trigger,label] of [["阅读目录","阅读目录"],["更多试卷导出与打印选项","更多试卷导出与打印选项"],["更多","试卷操作"]]){
          await page.getByRole("button",{name:trigger,exact:true}).last().tap()
          const layer=page.getByRole("dialog",{name:label,exact:true})
          await expect(layer).toBeVisible()
          await page.screenshot({path:info.outputPath(label+".png"),animations:"disabled"})
          await page.keyboard.press("Escape")
          await expect(layer).toHaveCount(0)
        }
        await page.getByRole("button",{name:"修改",exact:true}).tap()
        await expect(panel.getByTestId("exam-refine-input")).toBeVisible()
        await page.getByRole("button",{name:"工具",exact:true}).tap()
        await panel.getByTestId("exam-view-pdf-btn").tap()
        await page.screenshot({path:info.outputPath("after-pdf.png")})
        const stage=reader.locator(".sn-reader-canvas-stage")
        await expect(stage).toBeVisible({timeout:20000})
        await pinchPdf(page,stage,info.outputPath("paper-zoom.png"))
        expect(await stage.locator(".sn-reader-page-slot").count()).toBeGreaterThan(2)
        await page.screenshot({path:info.outputPath("paper-pdf.png")})
        await measure(page,stage,"exam-pdf")
        const copy=reader.getByRole("button",{name:"批注",exact:true})
        await expect(copy).toBeInViewport({ratio:1})
        await stage.locator(".pdf-selectable span").first().evaluate(el=>{
          const range=document.createRange()
          range.selectNodeContents(el.firstChild!)
          const selection=getSelection()!
          selection.removeAllRanges();selection.addRange(range)
        })
        await expect(reader.getByTestId("reader-selection-toolbar").getByText("笔记")).toBeVisible()
        await page.evaluate(()=>window.getSelection()?.removeAllRanges())
        await copy.tap()
        await page.getByRole("button",{name:"取消",exact:true}).last().tap()
        await copy.tap()
        await page.getByRole("button",{name:"存入来源并打开"}).tap()
        await expect(page.getByTestId("pdf-annotation-toggle-btn").first()).toBeVisible({timeout:6000})
        await page.getByTestId("pdf-annotation-toggle-btn").first().tap()
        await expect(page.getByTestId("pdf-annotation-toolbar").first()).toBeVisible()
        const annotated=page.locator(".sn-reader-canvas-stage:visible")
        await expect(annotated.locator(".sn-reader-page-slot").first()).toHaveAttribute("data-rendered","true")
        await measure(page,annotated,"paper-annotation")
        await gesture(page,annotated,"pan")
        await expect(page.getByRole("button",{name:"撤销",exact:true})).toBeEnabled()
        await page.screenshot({path:info.outputPath("paper-annotate.png")})
        await page.getByRole("button",{name:"完成",exact:true}).tap()
        await page.getByRole("button",{name:"返回学习",exact:true}).tap()
        await expect(reader).toBeVisible()
      }
      if(kind==="mindmap"){
        const host=reader.locator(".sn-forge-mindmap-host")
        await expect(host).toContainText("关系模式")
        const transform=()=>host.locator("svg > g").first().getAttribute("transform")
        const initial=await transform()
        await gesture(page,host,"pan")
        await expect.poll(transform).not.toBe(initial)
        const moved=await transform()
        await gesture(page,host,"pinch")
        await expect.poll(transform).not.toBe(moved)
        console.log("MAP gesture",initial,moved,await transform())
        const scale=(value:string|null)=>Number(value?.split("(")[1].split(/[ ,]/)[0])
        expect(scale(moved)).toBeCloseTo(scale(initial),1)
        expect(scale(await transform())/scale(moved)).toBeGreaterThan(1.4)
        expect(scale(await transform())/scale(moved)).toBeLessThan(2.8)
        await page.screenshot({path:info.outputPath("map-pinch.png")})
        await reader.locator(".map-controls").getByText("复位").tap()
        const reset=await transform()
        await reader.locator(".map-controls").getByText("适配").tap()
        await expect.poll(transform).not.toBe(reset)
        await expect.poll(()=>host.evaluate(el=>{
          const tree=el.querySelector(".smm-node-container")!.getBoundingClientRect()
          const rect=el.getBoundingClientRect()
          return tree.width>0 && tree.left>=rect.left-1 && tree.right<=rect.right+1 && tree.top>=rect.top-1 && tree.bottom<=rect.bottom+1
        })).toBe(true)
        console.log("MAP fit",await transform())
        await page.screenshot({path:info.outputPath("map-fit.png")})
      }
      if(kind==="quiz"){
        const first=reader.locator(".sn-study-stem")
        await reader.locator("textarea:visible").fill("保持回答")
        await reader.locator("textarea:visible").blur()
        await expect(reader.locator("textarea:visible")).toHaveValue("保持回答")
        await gesture(page,first,"swipe")
        await expect(first).toContainText("何为超码")
        await reader.getByRole("button",{name:"上一题"}).tap()
        await page.screenshot({animations:"disabled",path:info.outputPath("previous.png")})
        await expect(first).toContainText("什么是候选码")
        await expect(reader.locator("textarea:visible")).toHaveValue("保持回答")
      }
      if(kind==="flashcards"){
        const stack=reader.locator(".sn-card-stack")
        const drag=async (dx:number,dy:number,cancel=false,pointerType="touch")=>{
          const rect=(await stack.boundingBox())!
          const point={pointerId:9,pointerType,isPrimary:true,clientX:rect.x+rect.width/2,clientY:rect.y+100}
          await stack.dispatchEvent("pointerdown",point)
          const end={...point,clientX:point.clientX+dx,clientY:point.clientY+dy}
          await stack.dispatchEvent("pointermove",end)
          const offset=await stack.locator(".sn-card-slide").first().evaluate(el=>{
            const m=el.style.transform.match(/translate3d\(\s*([-\d.]+)px/)
            return m ? parseFloat(m[1]) : 0
          })
          await stack.dispatchEvent(cancel?"pointercancel":"pointerup",end)
          await expect(stack).not.toHaveAttribute("data-dragging","")
          return offset
        }
        expect(await drag(80,0)).toBeLessThan(25)
        expect(await drag(-80,140)).toBe(0)
        expect(await drag(-80,2,true)).toBeCloseTo(-80,0)
        // Desktop mouse drag must never accidentally turn cards
        expect(await drag(-120,0,false,"mouse")).toBe(0)
        await expect(stack).toContainText("01")
        // Rapid mid-flip double tap reverses cleanly without getting stuck
        await stack.tap()
        await expect(reader.locator(".sn-card-leaf")).toHaveAttribute("data-flipped","true")
        await stack.tap()
        await expect(reader.locator(".sn-card-leaf")).toHaveAttribute("data-flipped","false")
        await stack.tap()
        await expect(reader.locator(".sn-card-leaf")).toHaveAttribute("data-flipped","true")
        // Verify swipe-in / fly-out animations actually run on swipe commit
        await drag(-110,0)
        await expect(reader.locator(".sn-card-leaf")).toHaveAttribute("data-flipped","false")
        await expect(stack).toContainText("02")
        expect(await stack.locator(".sn-card-slide").first().evaluate(el=>el.getAnimations().length)).toBeGreaterThan(0)
        // Swiping right returns to card 01, and swiping from the front <Brain/> icon advances cleanly
        await drag(110,0)
        await expect(stack).toContainText("01")
        await gesture(page,stack.locator(".sn-study-seal").first(),"swipe")
        await expect(stack).toContainText("02")
        await drag(110,0)
        await expect(stack).toContainText("01")
        await stack.tap()
        const reviews:string[]=[]
        page.on("request",req=>{
          if(req.method()==="POST" && req.url().endsWith("/review"))reviews.push(req.url())
        })
        const rated=page.waitForResponse(res=>res.url().endsWith("/review") && res.request().method()==="POST")
        await reader.getByTestId("flashcard-rate-3").evaluate(button=>{button.click();button.click()})
        expect((await rated).ok()).toBe(true)
        await expect(stack).toContainText("02")
        expect(reviews).toHaveLength(1)
      }
      const heavy:Record<string,string>={mindmap:".sn-forge-mindmap-host > svg",interactive_html:".sn-html-reader-body iframe",presentation:".sn-ppt-slide-transition-frame"}
      if(heavy[kind]){
        info.setTimeout(150000)
        if(kind==="interactive_html")await reader.getByRole("button",{name:"退出全屏",exact:true}).tap()
        if(kind==="presentation"){
          await page.getByRole("button",{name:"阅读工具"}).tap()
          await panel.locator(".reader-subpage").tap()
          await page.screenshot({path:info.outputPath("slides.png"),animations:"disabled"})
          await panel.locator(".sn-ppt-mini-thumb").nth(1).tap()
          await expect(page.getByRole("button",{name:"阅读工具"})).toHaveAttribute("aria-expanded","false")
        }
        const cdp=await page.context().newCDPSession(page)
        const samples=[]
        for(let round=1;round<=30;round++){
          const layer=page.locator(heavy[kind])
          await expect(layer.first()).toBeVisible()
          if(kind==="presentation"){
            await tools.tap()
            await panel.locator(".reader-subpage").tap()
            await expect(panel.locator(".sn-ppt-mini-thumb").nth(1)).toHaveClass(/is-active/)
            await page.keyboard.press("Escape")
            await panel.locator(":scope > header button").tap()
          }
          if(kind==="interactive_html")await expect(reader.frameLocator("iframe").first().getByText("查看答案")).toBeVisible()
          if(kind==="mindmap")await expect(reader.locator(".sn-forge-mindmap-host")).toContainText("关系模式")
          const active=await layer.count()
          await forge.tap({timeout:3500})
          await expect(layer).toHaveCount(0)
          await cdp.send("HeapProfiler.collectGarbage")
          const heap=await cdp.send("Runtime.getHeapUsage")
          const dom=await cdp.send("Memory.getDOMCounters")
          samples.push({round,window:round<=5?"warm":"steady",active,hidden:await layer.count(),heap:heap.usedSize,...dom})
          await page.locator('[data-forge-feed-id="'+asset+'"]:visible').first().tap()
        }
        await expect(page.locator(heavy[kind]).first()).toBeVisible()
        await info.attach("memory-"+kind,{body:JSON.stringify(samples),contentType:"application/json"})
        console.log("MEMORY",kind,JSON.stringify(samples))
      }
    }finally{if(tts)await request.delete("/api/v1/providers/"+tts,{headers})}
  })
}

test("Fusion 全屏点按图表、Mermaid 与沙箱",async({page},info)=>{
  await page.setViewportSize({width:390,height:844})
  await page.goto("/playground/genui")
  await page.locator('[data-scenario-id="08-multi-spec-linked"]').tap()
  await page.getByRole("button",{name:"全屏读图"}).first().tap()
  const chart=page.getByRole("dialog",{name:"全屏读图"})
  await expect(chart.locator("canvas").first()).toBeVisible()
  await expect(chart).toHaveCSS("height","844px")
  const plot=chart.locator(".sn-chart-scroll")
  for(const width of [390,768,320,390]){
    await page.setViewportSize({width,height:844})
    await expect.poll(()=>plot.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
    const canvas=plot.locator("canvas").first()
    await expect.poll(()=>canvas.evaluate(el=>Math.abs(el.clientWidth-el.parentElement!.parentElement!.clientWidth))).toBeLessThan(2)
    const size=(await canvas.boundingBox())!
    await canvas.tap({position:{x:44+(size.width-62)*.084,y:230}})
    await expect(chart.locator("output.sn-chart-point")).toContainText("Q=5")
    const box=(await canvas.boundingBox())!
    await canvas.tap({position:{x:box.width-18-(box.width-64)*.068,y:90}})
    await expect(chart.locator("output.sn-chart-point")).toContainText("Q=20 · 可变成本 VC · 600元")
    if(width===320)await page.screenshot({path:info.outputPath("chart320.png")})
  }
  await gesture(page,plot,"pinch")
  await expect.poll(()=>plot.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeGreaterThan(50)
  await chart.getByRole("button",{name:"复位图表"}).tap()
  await expect.poll(()=>plot.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
  expect(await page.evaluate(()=>visualViewport!.scale)).toBe(1)
  await chart.getByText("查看数据").tap()
  await expect(chart.locator("details p").first()).toBeVisible()
  await page.screenshot({path:info.outputPath("chart.png")})
  await chart.getByRole("button",{name:"关闭",exact:true}).click()
  await page.locator('[data-scenario-id="11-mermaid-db"]').click()
  const diagram=page.locator('[data-v4-component="MermaidDiagram"]').first()
  await expect(diagram.locator(".sn-v4-mermaid-svg-wrap svg")).toBeVisible()
  await diagram.getByRole("button",{name:"放大",exact:true}).click()
  await expect(page.locator(".sn-v4-mermaid-lightbox")).toBeVisible()
  const graph=page.locator(".sn-v4-mermaid-lightbox-canvas")
  const initial=(await graph.boundingBox())!.width
  await gesture(page,page.locator(".sn-v4-mermaid-lightbox-stage"),"pinch")
  await expect.poll(async()=>(await graph.boundingBox())!.width).toBeGreaterThan(initial)
  await page.keyboard.press("Escape")
  await page.locator('[data-scenario-id="09-physics-oscilloscope"]').click()
  await page.getByRole("button",{name:"放大全屏",exact:true}).first().tap()
  const frame=page.locator(".sn-v4-widget.is-fullscreen iframe").first()
  await expect(frame).toHaveAttribute("sandbox",/allow-scripts/)
  expect(await frame.getAttribute("sandbox")).not.toContain("allow-same-origin")
  await expect(frame.contentFrame().locator("#plot canvas")).toBeVisible()
})

for(const next of ["bob","signed-out","same-name-new-workspace","strict"]) test("Fusion 离线包网关身份变化 "+next,async({page,request,baseURL},info)=>{
  // Only the gateway identity is simulated. Keep the actual browser client,
  // note reader, encryption and storage lifecycle.
  let user="alice"
  // The fixture below is a local (non-gateway) worker. Emulate the
  // gateway's reader identity on GETs only. Never forward substitute writes.
  const writes:string[]=[]
  await page.route("**/api/v1/notebooks/**",route=>{
    const request=route.request()
    const headers=request.headers()
    if(request.method()!=="GET"){
      if(request.method()==="PATCH" || request.url().endsWith("/review")){
        writes.push(request.url())
        return route.fulfill({status:403})
      }
      return route.continue()
    }
    if(headers["x-exam-reader"]){
      expect(headers["x-exam-reader"]).toBe((user==="alice"?"a":"b").repeat(64))
      delete headers["x-exam-reader"]
      delete headers["x-exam-hot"]
    }
    return route.continue({headers})
  })
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="离线归属 "+next
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  expect((await request.post("/api/v1/notebooks/"+id+"/notes",{headers,data:{title:"复习",markdown:"关系范式"}})).ok()).toBeTruthy()
  // The navigation service worker can bypass page.route on reload.
  await page.addInitScript(()=>{
    const observer=new MutationObserver(()=>{
      if(!document.head)return
      observer.disconnect()
      const meta=document.createElement("meta")
      meta.name="exam-cloud"
      document.head.append(meta)
    })
    observer.observe(document,{childList:true,subtree:true})
  })
  await page.route("**/api/v1/auth/refresh",route=>user==="signed-out" ? route.fulfill({status:204}) :
    route.fulfill({json:{access_token:"synthetic-"+user,expires_in:3600}}))
  await page.route("**/auth/me",route=>{
    const name=user==="bob"?"bob":"alice"
    return route.fulfill({json:{name,account_id:name,workspace_id:(user==="alice"?"a":"b").repeat(64),
      profile:user==="strict"?"strict":"personal",allow_web_search:0,capabilities:["learning","forge","models"]}})
  })
  await page.setViewportSize({width:1180,height:820})
  await page.goto("/")
  await expect(page.locator('meta[name="exam-cloud"]')).toHaveCount(1)
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:title,exact:true}).tap()
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"笔记",exact:true}).tap()
  await page.evaluate(async()=>{await navigator.serviceWorker.ready})
  if(next==="signed-out"){
    await page.setViewportSize({width:390,height:844})
    await page.locator(".sn-notes-panel .sn-journal-item-btn").first().click()
  }
  const editor=page.getByTestId("note-markdown-editor")
  await expect(editor).toBeVisible()
  const noteBox=await editor.boundingBox()
  await page.getByText("分享已保存的笔记").tap()
  await expect(page.getByRole("dialog",{name:"分享笔记"})).toBeVisible()
  expect(await editor.boundingBox()).toEqual(noteBox)
  await page.screenshot({path:info.outputPath("note-share.png"),animations:"disabled"})
  await page.keyboard.press("Escape")
  await page.locator(".sn-offline-pack:visible summary").first().click()
  expect(await editor.boundingBox()).toEqual(noteBox)
  await page.screenshot({path:info.outputPath("note-offline.png"),animations:"disabled"})
  await page.getByLabel("独立离线口令").fill("synthetic-long-test-pass")
  await page.getByRole("button",{name:"保存这篇笔记"}).click()
  await expect(page.getByText(/已加密保存/)).toBeVisible()
  const saved=()=>page.evaluate(()=>localStorage.getItem("exam.offline.pack.v1"))
  const binding=()=>page.evaluate(()=>localStorage.getItem("exam.offline.binding.v1"))
  if(next==="same-name-new-workspace"){
    const edit=await page.context().newPage()
    await edit.goto("/?offline=study")
    await edit.getByPlaceholder("独立离线口令").fill("synthetic-long-test-pass")
    await edit.getByText("解锁暂存包",{exact:true}).click()
    await edit.getByLabel("离线笔记正文").fill("待同步的原库修改")
    await edit.getByText("保存离线笔记").click()
    await expect(edit.getByText(/待同步 1 项/)).toBeVisible()
    await edit.close()
    await expect(page.getByText("待同步 1 条",{exact:true})).toBeVisible()
  }
  const beforePack=await saved()
  const beforeBinding=await binding()
  expect(beforePack).toBeTruthy()
  expect(beforeBinding).toBeTruthy()
  expect(beforePack).not.toMatch(/复习|关系范式|synthetic-alice/)
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toMatch(/synthetic-alice|synthetic-long-test-pass|待同步的原库修改/)
  user=next
  await page.reload()
  await expect.poll(binding).toBe("locked:"+beforeBinding)
  expect(await saved()).toBe(beforePack)
  expect(await page.evaluate(async()=>await caches.keys())).toEqual([])
  const check=await page.context().newPage()
  await check.goto("/?offline=study")
  await expect(check.getByPlaceholder("独立离线口令")).toHaveCount(0)
  await expect(check.getByText("关系范式")).toHaveCount(0)
  await check.close()
  if(next==="strict"){
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await expect(page.getByRole("button",{name:"离线下载",exact:true})).toHaveCount(0)
    await expect(page.locator(".sn-offline-pack")).toHaveCount(0)
  }
  if(next==="same-name-new-workspace"){
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await page.getByRole("button",{name:"离线下载",exact:true}).first().click()
    const dialog=page.getByRole("dialog",{name:"离线下载"})
    await dialog.getByLabel("独立离线口令").fill("synthetic-long-test-pass")
    await dialog.getByRole("button",{name:"同步回电脑"}).click()
    await expect(dialog).toContainText("已保留原包")
    expect(await saved()).toBe(beforePack)
    user="alice"
    await page.reload()
    await expect.poll(binding).toBe(beforeBinding)
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await page.getByRole("button",{name:"离线下载",exact:true}).first().click()
    await expect(dialog).toContainText("解锁后查看")
    await dialog.getByLabel("独立离线口令").fill("synthetic-long-test-pass")
    await dialog.getByRole("button",{name:"解锁暂存包"}).click()
    await expect(dialog).toContainText("待同步 1 条")
    expect(writes).toEqual([])
    // A rejected write must not consume the edit or ask for the key again.
    const sent=page.waitForRequest(r=>r.method()==="PATCH" && r.url().includes("/notes/"))
    await dialog.getByRole("button",{name:"同步回电脑"}).click()
    expect((await sent).headers()["x-exam-reader"]).toBe("a".repeat(64))
    await expect(dialog).toContainText("已停止")
    await expect(dialog).toContainText("待同步 1 条")
    expect(await saved()).toBe(beforePack)
    expect(writes).toHaveLength(1)
    return
  }
  expect(writes).toEqual([])
})

const cameraTest=testWithMockChat("相机回环",["收到测试图片"])
cameraTest("Fusion 取景、裁切、追加、取消与确认",async({page,request,baseURL,upstream},info)=>{
  expect(upstream.requests).toHaveLength(0)
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:"图像几何"}})).json()
  const sources="/api/v1/notebooks/"+id+"/sources"
  await request.post(sources,{headers,multipart:{file:{name:"几何.md",mimeType:"text/markdown",buffer:Buffer.from("# 几何学\n圆和直线的关系")}}})
  await expect.poll(async()=>(await (await request.get(sources)).json())[0]?.index_status).toBe("ready")
  await page.addInitScript(()=>{
    Object.defineProperty(navigator.mediaDevices,"getUserMedia",{value:async()=>{
      const canvas=document.createElement("canvas")
      canvas.width=640;canvas.height=420
      const ctx=canvas.getContext("2d")!
      const stream=canvas.captureStream(4)
      ;((window as any).testTracks??=[]).push(...stream.getTracks())
      const paint=()=>{ctx.fillStyle="#365b64";ctx.fillRect(0,0,640,420);ctx.fillStyle="white";ctx.font="40px serif";ctx.fillText("x² + y² = 1",100,200)}
      paint()
      const timer=setInterval(()=>stream.active?paint():clearInterval(timer),200)
      return stream
    }})
  })
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  const submits:string[]=[]
  await page.exposeFunction("logSubmit",(id:string)=>submits.push(id))
  await page.evaluate(()=>document.addEventListener("submit",e=>(window as any).logSubmit(e.submitter?.textContent),true))
  let turns=0
  await page.route("**/turns*",route=>{
    if(route.request().method()!=="POST")return route.continue()
    turns++
    return route.fulfill({status:503,json:{detail:"测试拦截"}})
  })
  const draft=page.locator(".sn-journal-composer-input:visible").first()
  await page.getByRole("button",{name:"切换课程",exact:true}).tap()
  await page.getByRole("button",{name:"图像几何",exact:true}).tap()
  await page.getByTestId("composer-sources-trigger").first().tap()
  const sourcePanel=page.getByRole("region",{name:"课程资料与回答依据"})
  await sourcePanel.getByLabel(/几何.md/).check()
  await sourcePanel.getByRole("button",{name:"关闭资料选择菜单"}).tap()
  await draft.fill("拍照时绝不能发送的草稿")
  await expect(page.locator(".sn-composer-send-btn:visible").first()).toBeEnabled()
  let uploads=0
  page.on("request",r=>{if(r.method()==="POST" && r.url().endsWith("/chat-attachments"))uploads++})
  const btn=(name:string)=>page.getByRole("button",{name,exact:true})
  const capture=async()=>{
    await page.getByTestId("composer-attach-trigger").tap()
    await btn("拍照").tap()
    await page.screenshot({animations:"disabled",path:info.outputPath("camera.png")})
    await btn("切换镜头").tap()
    await expect(draft).toHaveValue("拍照时绝不能发送的草稿",{timeout:900})
    await expect(btn("拍摄")).toBeEnabled()
    console.log("相机按钮",submits,turns,await draft.inputValue())
    expect({turns,submits}).toEqual({turns:0,submits:[]})
    await btn("拍摄").tap()
    await expect(btn("旋转")).toBeEnabled()
  }
  await capture()
  await btn("重拍").tap()
  await expect(btn("拍摄")).toBeEnabled()
  await btn("切换镜头").focus()
  await page.keyboard.press("Enter")
  await btn("取消").tap()
  expect(await page.evaluate(()=>(window as any).testTracks.every((t:MediaStreamTrack)=>t.readyState==="ended"))).toBe(true)
  await expect(draft).toHaveValue("拍照时绝不能发送的草稿")
  await capture()
  await btn("旋转").tap()
  await expect(page.locator(".photo-image canvas")).toHaveAttribute("width","420")
  await btn("还原").tap()
  await expect(page.locator(".photo-image canvas")).toHaveAttribute("width","640")
  const box=(await page.locator(".photo-image canvas").boundingBox())!
  await page.mouse.move(box.x+32,box.y+32);await page.mouse.down()
  await page.mouse.move(box.x+box.width*.8,box.y+box.height*.8);await page.mouse.up()
  await expect.poll(()=>page.locator(".photo-image i").evaluate(el=>el.getBoundingClientRect().width)).toBeLessThan(box.width*.9)
  await page.screenshot({animations:"disabled",path:info.outputPath("crop.png")})
  await btn("继续拍").tap()
  await btn("拍摄").tap()
  await expect(btn("旋转")).toBeEnabled()
  expect(uploads).toBe(0)
  const batches:string[]=[]
  await page.route("**/chat-attachments",async route=>{
    if(route.request().method()!=="POST")return route.continue()
    const data=route.request().postDataBuffer()!.toString("latin1")
    batches.push(data.match(/name="upload_id"\r\n\r\n([^\r]+)/)![1])
    if(batches.length===1)return route.fulfill({status:500,json:{detail:"模拟失败"}})
    return route.continue()
  })
  await btn("确认附入 (2)").tap()
  await expect(btn("重试附入 (2)")).toBeVisible()
  await expect(page.locator(".photo-image canvas")).not.toHaveAttribute("width","640")
  await page.screenshot({path:info.outputPath("retry.png")})
  await btn("重试附入 (2)").tap()
  await expect(page.locator(".sn-composer-temp-img-card")).toHaveCount(2)
  expect(uploads).toBe(2)
  expect(batches[0]).toBe(batches[1])
  await capture()
  await btn("取消").tap()
  await expect(page.locator(".sn-composer-temp-img-card")).toHaveCount(2)
  await expect(draft).toHaveValue("拍照时绝不能发送的草稿")
  expect({turns,submits}).toEqual({turns:0,submits:[]})
  const png=await page.screenshot({path:info.outputPath("attached.png")})
  await page.getByTestId("composer-attach-trigger").tap()
  const picker=page.waitForEvent("filechooser")
  await btn("选择文件").tap()
  await (await picker).setFiles(["first.png","second.png"].map(name=>({name,mimeType:"image/png",buffer:png})))
  await expect(btn("旋转")).toBeEnabled()
  await btn("旋转").focus()
  await page.keyboard.press("Enter")
  await expect(page.locator(".photo-image canvas")).toHaveAttribute("width","844")
  await btn("还原").tap()
  await expect(page.locator(".photo-image canvas")).toHaveAttribute("width","390")
  await expect(btn("确认附入 (2)")).toBeEnabled()
  expect(uploads).toBe(2)
  // Simulate a partial acknowledgement using a real local attachment for the successful file.
  const requests:string[][]=[]
  await page.route("**/chat-attachments",async route=>{
    const data=route.request().postDataBuffer()!.toString("latin1")
    requests.push([...data.matchAll(/filename="([^"]+)"/g)].map(m=>m[1]))
    if(requests.length>1)return route.continue()
    const part=await request.post(route.request().url(),{headers,multipart:{
      files:{name:"first.png",mimeType:"image/png",buffer:png},
      conversation_id:data.match(/name="conversation_id"\r\n\r\n([^\r]+)/)![1],
      upload_id:data.match(/name="upload_id"\r\n\r\n([^\r]+)/)![1],
    }})
    await route.fulfill({response:part})
  })
  await btn("确认附入 (2)").tap()
  await expect(btn("重试附入 (1)")).toBeVisible()
  await btn("重试附入 (1)").tap()
  await expect(page.locator(".sn-composer-temp-img-card")).toHaveCount(4)
  expect(requests).toEqual([["first.png","second.png"],["second.png"]])
  console.log("部分回执重试",requests)
  await expect(draft).toHaveValue("拍照时绝不能发送的草稿")
  expect({turns,submits}).toEqual({turns:0,submits:[]})
  await page.screenshot({path:info.outputPath("partial.png")})
  await btn("发送").tap()
  await expect.poll(()=>turns).toBe(1)
  await expect(draft).toHaveValue("拍照时绝不能发送的草稿")
  await page.getByTestId("composer-attach-trigger").tap()
  await btn("拍照").tap()
  await expect(btn("拍摄")).toBeEnabled()
  await page.keyboard.press("Escape")
  await btn("新建对话").first().tap()
  await expect(draft).toHaveValue("")
  await expect(page.locator(".sn-composer-temp-img-card:visible")).toHaveCount(0)
  await expect(page.locator("dialog.photo-studio")).toHaveCount(0)
  expect(await page.evaluate(()=>(window as any).testTracks.every((t:MediaStreamTrack)=>t.readyState==="ended"))).toBe(true)
  expect(turns).toBe(1)
  console.log("明确发送后",turns,"附件请求",uploads,"同批重试",batches[0]===batches[1])
})

test("Fusion 来源添加与整理不露出桌面导航",async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  await request.post("/api/v1/notebooks",{headers,data:{title:"来源操作课"}})
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"来源",exact:true}).tap()
  const add=page.locator(".sn-sources-upload-btn:visible")
  await add.tap()
  const sheet=page.getByRole("dialog",{name:"添加来源"})
  await page.screenshot({animations:"disabled",path:info.outputPath("source-add.png")})
  await sheet.getByText("新建文件夹").tap()
  await page.locator(".sn-sources-folder-input").fill("算法")
  await page.locator(".sn-sources-folder-submit-btn").tap()
  await expect(page.locator(".sn-sources-folder-name").filter({hasText:"算法"})).toBeVisible()
  await add.tap()
  await expect(sheet.locator("select")).toHaveCount(0)
  await sheet.getByText("保存到",{exact:false}).tap()
  await sheet.getByRole("button",{name:"算法"}).tap()
  await page.screenshot({animations:"disabled",path:info.outputPath("folder.png")})
  await sheet.getByText("确认目录").tap()
  await expect(sheet.locator(".choice-trigger")).toContainText("算法")
  await sheet.getByText("粘贴文字").tap()
  await sheet.locator("textarea").fill("二叉树的中序遍历")
  await sheet.getByText("保存为资料").tap()
  await page.getByRole("button",{name:"返回列表",exact:true}).tap()
  await expect(page.locator(".sn-sources-row").filter({hasText:"笔记-"}).first()).toBeVisible()
  const folderIcon=page.locator(".sn-sources-folder-row").filter({hasText:"算法"}).locator(".sn-sources-row-icon")
  const memberIcon=page.locator(".is-in-folder .sn-sources-row").filter({hasText:"笔记-"}).locator(".sn-sources-row-icon").first()
  await expect(memberIcon).toBeVisible()
  expect((await memberIcon.boundingBox())!.x).toBeGreaterThan((await folderIcon.boundingBox())!.x+8)
  await page.screenshot({animations:"disabled",path:info.outputPath("source-tree.png")})
  await page.getByRole("button",{name:"管理来源"}).tap()
  await expect(page.locator(".sn-home-collections")).toBeHidden()
  const row=page.locator(".sn-sources-row").filter({hasText:"笔记-"}).first()
  const marker=()=>row.evaluate(n=>getComputedStyle(n,"::after").content)
  await expect.poll(marker).toContain("○")
  await page.screenshot({path:info.outputPath("unselected.png")})
  await row.tap()
  await expect.poll(marker).toContain("✓")
  await expect(page.getByRole("region",{name:"批量操作栏"})).toBeVisible()
  await aligned(page,"批量操作",".sn-sources-batch-select-actions > *")
  expect(await row.evaluate(el=>{
    const wrap=el.closest(".sn-sources-item-wrap")!
    const bounds=wrap.getBoundingClientRect(),list=wrap.closest(".sn-sources-list-scroll")!.getBoundingClientRect()
    return bounds.left>=list.left && bounds.right<=list.right && getComputedStyle(wrap).boxShadow.includes("inset")
  })).toBe(true)
  await page.screenshot({path:info.outputPath("organize.png")})
  await page.getByRole("button",{name:"管理来源"}).tap()
  await page.locator(".source-options[aria-label^='资料操作 笔记-']").first().tap()
  await page.getByRole("menuitem",{name:"重命名资料"}).tap()
  await page.getByRole("textbox",{name:"资料名",exact:true}).fill("树形结构.md")
  await page.getByRole("button",{name:"保存名称"}).tap()
  await expect(page.locator(".sn-sources-row").filter({hasText:"树形结构.md"})).toBeVisible()
})

const longReply=Array.from({length:30},(_,i)=>"段落 "+i+" 这里是实际渲染的长回复，阅读时向上滚动查看矩阵与方程组的解释。").join("\n\n")
const historyTest=testWithMockChat("阅读回环",[longReply+'\n\n~~~chart\n'+JSON.stringify({
  title:"边际产出对比",chartType:"bar",categories:["Q=5","Q=10","Q=15","Q=20"],yUnit:"元",
  series:[{name:"固定成本",values:[200,200,200,200]},{name:"可变成本",values:[150,300,450,600]}]
})+'\n~~~\n\n回复完毕'])
historyTest("Fusion 长答阅读与底栏释放图表",async({page,request,baseURL,upstream},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:"滚动几何"}})).json()
  const sources="/api/v1/notebooks/"+id+"/sources"
  await request.post(sources,{headers,multipart:{file:{name:"几何.md",mimeType:"text/markdown",buffer:Buffer.from("# 几何学\n圆和直线的关系")}}})
  await expect.poll(async()=>(await (await request.get(sources)).json())[0]?.index_status).toBe("ready")
  await page.setViewportSize({width:390,height:844})
  await page.goto("/")
  const btn=(name:string)=>page.getByRole("button",{name,exact:true})
  await btn("切换课程").tap()
  await btn("滚动几何").tap()
  await page.getByTestId("composer-sources-trigger").first().tap()
  const panel=page.getByRole("region",{name:"课程资料与回答依据"})
  await panel.getByLabel(/几何.md/).check()
  await panel.getByRole("button",{name:"关闭资料选择菜单"}).tap()
  const input=page.locator(".sn-journal-composer-input:visible").first()
  await input.fill("解释圆和直线的关系")
  await page.locator(".sn-composer-send-btn:visible").first().tap()
  await expect(page.getByText("回复完毕").first()).toBeVisible()
  expect(upstream.requests.length).toBeGreaterThan(0)
  const scroll=page.locator(".sn-journal-messages-wrap:visible").first()
  const card=page.locator(".sn-composer-card:visible").first()
  const chart=page.locator(".sn-journal-messages-wrap .sn-chart-scroll canvas")
  const nav=(name:string)=>page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name,exact:true})
  await expect(chart.first()).toBeVisible()
  for(const name of ["Forge","来源"]){
    await nav(name).tap()
    await expect(chart).toHaveCount(0)
    await nav("对话").tap()
    await expect(chart.first()).toBeVisible()
    console.log(name,"隐藏时画布 0，返回后",await chart.count())
  }
  for(const width of [390,1180]){
    await page.setViewportSize({width,height:844})
    await input.tap()
    await input.blur()
    await scroll.hover()
    await page.mouse.wheel(0,8000)
    await expect.poll(()=>scroll.evaluate(n=>n.scrollHeight-n.clientHeight-n.scrollTop)).toBeLessThan(40)
    const expanded=(await card.boundingBox())!
    const baseClientH=await scroll.evaluate(n=>n.clientHeight)
    expect(expanded.height).toBeGreaterThanOrEqual(104)
    expect(expanded.height).toBeLessThanOrEqual(120)
    console.log("输入",width,expanded)
    await page.screenshot({path:info.outputPath("typing"+width+".png")})
    await page.mouse.wheel(0,-450)
    await expect(card).not.toHaveAttribute("data-reading","true")
    const rect=(await card.boundingBox())!
    console.log("阅读",width,rect,(await input.boundingBox())!)
    expect(Math.abs(rect.height-expanded.height)).toBeLessThanOrEqual(1)
    expect(await scroll.evaluate(n=>n.clientHeight)).toBe(baseClientH)
    await expect(card.getByTestId("composer-attach-trigger")).toBeVisible()
    expect(await card.evaluate(n=>n.scrollWidth-n.clientWidth)).toBeLessThanOrEqual(1)
    await page.screenshot({path:info.outputPath("reading"+width+".png")})
    const y=await scroll.evaluate(n=>n.scrollTop)
    await input.tap()
    expect(Math.abs(await scroll.evaluate(n=>n.scrollTop)-y)).toBeLessThan(3)
    await input.fill("草稿不强制收起")
    await input.blur()
    await expect(card).not.toHaveAttribute("data-reading","true")
    await input.fill("")
  }
  await nav("来源").tap()
  await page.locator(".sn-sources-row:visible").filter({hasText:"几何.md"}).first().tap()
  await expect(chart.first()).toBeVisible()
  await chart.first().scrollIntoViewIfNeeded()
  const png=await page.screenshot({animations:"disabled",path:info.outputPath("split-chart.png")})
  await page.getByTestId("composer-temp-attach-input").first().setInputFiles({name:"图表.png",mimeType:"image/png",buffer:png})
  await btn("确认附入 (1)").tap()
  await expect(page.locator(".sn-composer-temp-img-card")).toHaveCount(1)
  await input.blur()
  await scroll.hover()
  await page.mouse.wheel(0,-600)
  await expect.poll(()=>scroll.evaluate(n=>n.scrollHeight-n.clientHeight-n.scrollTop)).toBeGreaterThan(180)
  await expect(card).not.toHaveAttribute("data-reading","true")
  await expect(input).toHaveValue("")
  await page.screenshot({animations:"disabled",path:info.outputPath("reading-attachment.png")})
})
