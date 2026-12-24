import {expect,test} from "@playwright/test"
import {randomUUID} from "node:crypto"
import legacy from "../../backend/tests/fixtures/batch_c_reply.json" with {type:"json"}
import {seedRows} from "./seed-rows"

const text="普通短表\n\n|固定一个 A，最多对应几个 B？|固定一个 B，最多对应几个 A？|\n|---|---|\n|一个|多个|\n\n|关系|解释|示例|\n|---|---|---|\n|1 : n|班级对应多名学生|学生和课程|\n\n"+"阅读段落。\n\n".repeat(50)
const columns=["对应关系类别","固定一个 A，最多对应几个 B？","固定一个 B，最多对应几个 A？"].map(label=>({label}))
const rows=[["一对多","多个","一个"],["多对多","多个","多个"]]
const visual=[
  ["DataTable",{title:"排序关系表",columns,rows}],
  ["CoordinatePlot",{title:"函数比较",xMin:-1,xMax:1,yMin:-1,yMax:2,curves:[{name:"线性",expr:"x"},{name:"抛物线",expr:"x*x"}]}],
  ["Callout",{title:"阅读提示",content:"复习重点"}],
  ["Separator",{label:"对照"}],
  ["Slider",{label:"进度",value:3,min:1,max:10}],
  ["NumberInput",{label:"数量",value:2}],
  ["Select",{label:"选项",value:"a",options:[{value:"a",label:"示例"}]}],
  ["Toggle",{label:"显示步骤",value:true}],
  ["Button",{label:"复习"}],
  ["Formula",{expression:"x^2+y^2=1"}],
  ["Quiz",{title:"测试",questions:[{question:"第二范式？",options:[{id:"a",label:"1NF"},{id:"b",label:"2NF"}],answer:"b"}]}],
  ["Flashcards",{title:"记忆",cards:[{front:"正面",back:"背面"}]}],
  ["SourceFigure",{title:"缺失图片",citationId:"S1"}],
  ["StepScaffold",{title:"求极值",steps:[{title:"定义域",content:"列出条件"}]}],
  ["BoundaryCard",{title:"对比卡",premises:["分式"],failureBoundaries:["分母为零"]}],
  ["ClarifyCard",{question:"下一步？",options:[{id:"a",label:"复习",prompt:"请复习"}]}],
  ["Accordion",{items:[{title:"展开",content:"内容"}]}],
  ["MetricRow",{title:"指标对比",items:[{label:"平均成绩",value:"95"},{label:"完成率",value:"98%"}]}],
  ["Timeline",{title:"进度",items:[{title:"阅读第一章",detail:"记录重点"},{title:"复习第二章",detail:"整理练习"}]}],
  ...["bar","line","pie","stacked_bar","scatter","area"].map(chartType=>["Chart",{title:"月度 "+chartType,chartType,
    categories:["一月","二月","三月"],series:[{name:"成绩",values:[10,20,15]}]}]),
]
const parts=visual.map(([type,props],i)=>({id:"spec-"+i,kind:"spec",raw:"{}",spec:{root:"r",elements:{r:{type,props}}}}))
const layout={id:"layout",kind:"spec",raw:"{}",spec:{root:"s",elements:{
  s:{type:"Stack",props:{},children:["tabs"]},
  tabs:{type:"Tabs",props:{tabs:[{id:"a",label:"阅读"}]},children:["a"]},
  a:{type:"TabPanel",props:{id:"a"},children:["g"]},
  g:{type:"Grid",props:{columns:2},children:["b","c"]},
  b:{type:"Button",props:{label:"第一组"}},c:{type:"Button",props:{label:"第二组"}},
}}}
const v2={schema_version:2,mode:"mixed",provider:"responses",parts:[{origin:"general",markdown:"旧版学习图",citation_ids:[]}],citations:[],learning_blocks:[
  {kind:"chart",chart_type:"bar",title:"各阶段产出",data_origin:"example",citation_ids:[],x_label:"阶段",y_label:"产出",y_unit:"",categories:["一期","二期","三期"],series:[{name:"示例值",values:[12,24,18]}],caption:"柱状比较"},
  {kind:"supply_demand",title:"供需均衡",data_origin:"example",citation_ids:[],params:{demand_intercept:100,demand_slope:2,supply_intercept:20,supply_slope:2},caption:"交点"},
]}
const v3={schema_version:3,mode:"mixed",provider:"responses",citations:[],blocks:[
  ...legacy.blocks.filter(block=>block.kind==="interactive_lab" || block.kind==="diagram")
    .map(block=>({...block,data_origin:"example",citation_ids:[]})),
  {kind:"markdown",origin:"general",basis:"teaching_example",markdown:"供需示例",citation_ids:[]},
  {kind:"data_table",data_origin:"example",title:"旧版排序",columns,rows},
  {kind:"diagram",data_origin:"example",title:"传导",diagram_type:"flowchart",direction:"LR",
    nodes:[{id:"a",label:"需求增加"},{id:"b",label:"均衡上升"}],edges:[{from_id:"a",to_id:"b",label:"传导"}]},
  {kind:"chart",data_origin:"example",title:"对照",chart_type:"stacked_bar",categories:["期初","期末"],
    series:[{name:"供给",values:[10,20]},{name:"需求",values:[20,15]}]},
]}
const shapes="~~~svg\n<svg viewBox=\"0 0 1100 180\" xmlns=\"http://www.w3.org/2000/svg\"><rect width=\"1100\" height=\"180\" fill=\"#258471\"/></svg>\n~~~\n\n~~~mermaid\nflowchart LR\nA[需求增加] --> B[均衡上升] --> C[观察市场反应]\n~~~\n\n$$\n"+("a_1 + ".repeat(36))+"z\n$$"
for(const width of [310,390,412])test("普通表与工具行 "+width,async({page,request,baseURL},info)=>{
  const title="适配"+width
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const cid=randomUUID()
  seedRows(info,"INSERT INTO conversations (id,notebook_id,title,created_at,updated_at) VALUES (?,?,?,datetime('now'),datetime('now'))",[cid,id,"表格"])
  seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",[randomUUID(),cid,JSON.stringify({text})])
  for(const [i,msg] of [v2,v3,{schema_version:4,mode:"free",provider:"hub",raw_text:"可视化阅读",parts:[layout,...parts],citations:[]},{text:shapes}].entries())
    seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,?,'assistant',?,datetime('now'))",[randomUUID(),cid,i+2,JSON.stringify(msg)])
  await page.addInitScript(themeMode=>localStorage.setItem("examnotebook.workspace.prefs.v1",JSON.stringify({themeMode})),width===390?"dark":"light")
  await page.setViewportSize({width,height:844})
  await page.goto("/?preview=fusion")
  await page.getByRole("button",{name:"切换课程",exact:true}).first().click()
  await page.getByRole("button",{name:title,exact:true}).click()
  const box=page.locator(".sn-journal-messages-wrap:visible").first()
  await expect(box).toContainText("普通短表")
  const frames=await box.evaluate(async el=>{
    el.scrollTop=0
    const samples=[]
    for(let i=0;i<16;i++){
      await new Promise(requestAnimationFrame)
      const pill=el.parentElement!.querySelector<HTMLElement>(".sn-scroll-bottom-btn")!
      if(!pill.offsetWidth)continue
      let opacity=1
      for(let p:HTMLElement|null=pill;p;p=p.parentElement)opacity*=Number(getComputedStyle(p).opacity)
      samples.push({opacity,color:getComputedStyle(pill).backgroundColor,
        bottomGap:el.getBoundingClientRect().bottom-pill.getBoundingClientRect().bottom,
        position:getComputedStyle(pill.parentElement!).position,
        wrapper:getComputedStyle(pill.parentElement!).backgroundColor,transition:getComputedStyle(pill).transitionProperty})
    }
    return samples
  })
  console.log("PILL",width,frames[0],frames.at(-1))
  expect(frames.length).toBeGreaterThan(2)
  expect.soft(frames.every(f=>f.opacity===1 && !f.transition.includes("opacity") && f.color.startsWith("rgb(") &&
    f.wrapper==="rgba(0, 0, 0, 0)" && f.position==="absolute" && f.bottomGap>=6 && f.bottomGap<=24)).toBe(true)
  await page.screenshot({path:info.outputPath("pill-"+width+".png")})
  const tables=box.locator(".sn-markdown-table-scroll,.sn-rich-table-scroll")
  await expect(tables).toHaveCount(4)
  await expect(box.locator(".sn-chart-scroll canvas")).toHaveCount(6)
  await expect(box.locator(".sn-v4-mermaid-stage svg")).toBeVisible()
  await expect(box.locator(".sn-svg-preview-stage svg")).toBeVisible()
  const rendered=await box.locator("[data-v4-component]").evaluateAll(nodes=>[...new Set(nodes.map(el=>el.getAttribute("data-v4-component")))])
  console.log("REGISTERED",width,rendered)
  expect.soft(rendered).toEqual(expect.arrayContaining([...visual.map(([name])=>name),"Stack","Grid","Tabs","TabPanel","MermaidDiagram"]))
  let baseline:number[]=[]
  for(const [factor,font] of [[1,17.5],[1,21],[1.2,17.5]]){
    await page.locator(".sn-workspace").evaluate((el,size)=>el.style.setProperty("--sn-study-size",size+"px"),font)
    await box.locator(".sn-journal-messages").evaluate((el,n)=>el.style.setProperty("--sn-message-scale",String(n)),factor)
    await page.waitForTimeout(200)
    const actual=await tables.evaluateAll(els=>els.map(el=>parseFloat(getComputedStyle(el.querySelector("th button,th:not(:has(button))")!).fontSize)))
    console.log("FONTS",width,factor,font,actual)
    if(font===17.5)baseline=actual
    else actual.forEach((px,i)=>expect.soft(px/baseline[i]).toBeCloseTo(1.2,2))
    const sizes=await tables.evaluateAll(els=>els.map(el=>[el.scrollWidth,el.clientWidth]))
    console.log("TABLE",width,factor,font,sizes)
    for(const [scroll,client] of sizes)expect.soft(scroll).toBe(client)
    const deltas=await tables.evaluateAll(els=>els.map(el=>Math.abs(el.querySelector("table")!.offsetWidth-el.clientWidth)))
    expect(Math.max(...deltas)).toBeLessThanOrEqual(1)
    for(const pos of await box.locator(".sn-wide-tools:visible").evaluateAll(els=>els.map(el=>getComputedStyle(el).position)))expect.soft(pos).toBe("static")
    const blocks="[data-v4-component],.sn-chart-scroll,.sn-rich-metrics-grid,.sn-v4-timeline,.sn-svg-preview-stage,.sn-v4-mermaid-stage,.sn-learning-svg-wrap,.sn-rich-svg-scroll,.sn-learning-market-host,.sn-graphic-stage"
    const measured=await box.locator(blocks).evaluateAll(els=>els.map(el=>[el.className,el.scrollWidth,el.clientWidth]))
    console.log("BLOCKS",width,factor,font,JSON.stringify(measured))
    for(const [name,scroll,client] of measured){
      expect.soft(client,String(name)).toBeGreaterThan(0)
      expect.soft(scroll,String(name)).toBe(client)
    }
    await expect(box.locator(".sn-rich-svg-scroll .sn-rich-diagram-svg")).toHaveCount(5)
    await expect(box.locator(".sn-learning-svg-wrap .sn-learning-svg")).toHaveCount(2)
    await expect(box.locator(".sn-learning-market-host svg").first()).toBeVisible()
    await expect(box.locator(".sn-v4-timeline,.sn-rich-metrics-grid")).toHaveCount(2)
    expect.soft(await box.evaluate(el=>el.scrollWidth-el.clientWidth)).toBe(0)
    for(const [i,el] of (await tables.all()).entries()){
      await el.evaluate(node=>node.scrollIntoView({block:"center"}))
      if(i>=2){
        await el.locator("th button").first().click()
        await page.screenshot({path:info.outputPath("sort-"+i+"-"+factor+"-"+font+".png")})
      }
      expect.soft(await el.evaluate(node=>node.scrollWidth-node.clientWidth)).toBe(0)
    }
  }
  const coordinate=box.locator(".sn-v4-coordinate")
  await coordinate.evaluate(el=>el.scrollIntoView({block:"center"}))
  await page.screenshot({path:info.outputPath("coordinate.png")})
  if(width===390){
    const legend=coordinate.locator(".sn-rich-legend-label").first()
    expect(await legend.evaluate(el=>getComputedStyle(el).fill)).not.toBe("rgb(0, 0, 0)")
  }
  if(width!==310){
    for(const [i,chart] of (await box.locator(".sn-chart-scroll").all()).entries()){
      await chart.evaluate(el=>el.scrollIntoView({block:"center"}))
      const overlap=await chart.evaluate(el=>{
        const rail=el.previousElementSibling!
        const top=rail.getBoundingClientRect().top
        const parent=el.closest(".sn-journal-messages-wrap")!
        parent.scrollTop+=top-parent.getBoundingClientRect().top-6
        return [0,24,85,130].map(y=>{
          parent.scrollTop+=y
          const rect=rail.getBoundingClientRect()
          return Math.round(rect.bottom-el.getBoundingClientRect().top)
        })
      })
      expect(Math.max(...overlap)).toBeLessThanOrEqual(0)
      await chart.evaluate(el=>el.closest(".sn-v4-chart")!.scrollIntoView({block:"center"}))
      await page.waitForTimeout(180)
      await page.screenshot({path:info.outputPath("chart-"+i+".png")})
    }
    const plot=box.locator(".sn-chart-scroll").first()
    const plotOpen=plot.locator("..").getByRole("button",{name:"全屏读图"}).first()
    await plot.evaluate(el=>{
      const pane=el.closest(".sn-journal-messages-wrap")!
      pane.scrollTop+=el.getBoundingClientRect().top-pane.getBoundingClientRect().top+85
    })
    await expect(page.locator(".sn-wide-dock")).toHaveCount(0)
    await plotOpen.evaluate(el=>el.scrollIntoView({block:"center"}))
    await expect(plotOpen).toBeInViewport({ratio:1})
    const position=()=>plot.evaluate(el=>[el.scrollLeft,el.closest(".sn-journal-messages-wrap")!.scrollTop])
    const saved=await position()
    await plotOpen.click()
    await expect(page.getByRole("dialog",{name:"全屏读图"}).locator("canvas")).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(plotOpen).toBeFocused()
    await expect.poll(position).toEqual(saved)
    await expect(box.locator(".sn-chart-legend")).toContainText("44.44%")
    const graphic=box.locator(".sn-svg-preview")
    await graphic.getByRole("button",{name:"全屏查看图示"}).click()
    const dialog=page.getByRole("dialog",{name:"查看图示"})
    await expect(dialog.locator(".sn-svg-preview-stage svg")).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(graphic.getByRole("button",{name:"全屏查看图示"})).toBeFocused()
  }
})

for(const width of [390,1440])test("来源阅读长表静态全屏且无底栏抖动 "+width,async({page,request,baseURL},info)=>{
  const title="长表阅读"+width
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const md="# 关系讲义\n\n"+"|列名".repeat(16)+"|\n"+"|---".repeat(16)+"|\n"+Array.from({length:60},(_,i)=>"|编号"+i+"|"+("1234567890|").repeat(15)).join("\n")
  await request.post("/api/v1/notebooks/"+id+"/sources",{headers,multipart:{file:{name:"关系讲义.md",mimeType:"text/markdown",buffer:Buffer.from(md)}}})
  await page.setViewportSize({width,height:844})
  await page.goto(width===390?"/?preview=fusion":"/")
  await page.getByRole("button",{name:"切换课程",exact:true}).first().click()
  await page.getByRole("button",{name:title,exact:true}).click()
  if(width===390)await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"来源"}).click()
  await page.getByText("关系讲义.md",{exact:true}).first().click()
  const table=page.locator(".sn-markdown-table-scroll:visible").first()
  await expect(table).toBeVisible()
  const beforeH=await page.locator(".sn-tab-zoom-surface:visible").first().evaluate(el=>el.clientHeight)
  await table.evaluate(el=>{el.scrollIntoView({block:"center"});el.scrollLeft=80})
  await expect(page.locator(".sn-wide-dock")).toHaveCount(0)
  expect(await page.locator(".sn-tab-zoom-surface:visible").first().evaluate(el=>el.clientHeight)).toBe(beforeH)
  await page.screenshot({path:info.outputPath("source-mid.png")})
  const inlineOpen=table.locator("..").getByRole("button",{name:"全屏查看表格"}).first()
  await inlineOpen.evaluate(el=>el.scrollIntoView({block:"center"}))
  await expect(inlineOpen).toBeInViewport({ratio:1})
  const xy=()=>table.evaluate(el=>[el.scrollLeft,Math.round(el.getBoundingClientRect().top)])
  const before=await xy()
  expect(before[0]).toBeGreaterThan(0)
  await inlineOpen.click()
  await expect(page.getByRole("dialog",{name:"查看表格"})).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(inlineOpen).toBeFocused()
  await expect.poll(xy).toEqual(before)
})

test("桌面宽图静态顶部操作保持横向滚动、焦点和草稿且无底栏浮出",async({page,request,baseURL},info)=>{
  const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
  const title="宽图检查"
  const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
  const {id:cid}=await (await request.post("/api/v1/notebooks/"+id+"/conversations",{headers,data:{title:"年度图"}})).json()
  const values=Array.from({length:22},(_,i)=>i+3)
  const chart={title:"年度比较",chartType:"bar",height:510,categories:values.map(n=>"第"+n+"期"),series:[{name:"数量",values}]}
  const text="~~~chart\n"+JSON.stringify(chart)+"\n~~~\n\n"+"计算过程。\n\n".repeat(35)
  seedRows(info,"INSERT INTO messages (id,conversation_id,position,role,content_json,created_at) VALUES (?,?,1,'assistant',?,datetime('now'))",[randomUUID(),cid,JSON.stringify({text})])
  await page.setViewportSize({width:1440,height:800})
  await page.goto("/")
  await page.getByRole("button",{name:"切换课程",exact:true}).first().click()
  await page.getByRole("button",{name:title,exact:true}).click()
  await page.getByRole("tab",{name:/^对话/}).first().click()
  await page.getByTestId("left-conversations-drawer").getByRole("button",{name:/年度图/}).click()
  const box=page.locator(".sn-journal-messages-wrap:visible").first()
  const input=page.locator(".sn-journal-composer-input:visible").first()
  await input.fill("阅读中的草稿")
  const chartBox=box.locator(".sn-chart-scroll")
  await expect(chartBox.locator("canvas")).toBeVisible()
  await chartBox.evaluate(el=>{
    el.scrollLeft=(el.scrollWidth-el.clientWidth)/2
    const pane=el.closest(".sn-journal-messages-wrap")!
    pane.scrollTop=0
  })
  await page.waitForTimeout(120)
  const baseH=await box.evaluate(el=>el.clientHeight)
  await chartBox.evaluate(el=>{
    const pane=el.closest(".sn-journal-messages-wrap")!
    pane.scrollTop+=el.getBoundingClientRect().top-pane.getBoundingClientRect().top+150
  })
  await expect(page.locator(".sn-wide-dock")).toHaveCount(0)
  expect(await box.evaluate(el=>el.clientHeight)).toBe(baseH)
  const open=chartBox.locator("..").getByRole("button",{name:"全屏读图"}).first()
  await open.evaluate(el=>el.scrollIntoView({block:"center"}))
  await expect(open).toBeInViewport({ratio:1})
  const pos=()=>chartBox.evaluate(el=>[el.scrollLeft,el.closest(".sn-journal-messages-wrap")!.scrollTop])
  const before=await pos()
  expect(before[0]).toBeGreaterThan(30)
  await page.screenshot({path:info.outputPath("wide-chart.png")})
  await open.click()
  await expect(page.getByRole("dialog",{name:"全屏读图"}).locator("canvas")).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(open).toBeFocused()
  await expect.poll(pos).toEqual(before)
  await expect(input).toHaveValue("阅读中的草稿")
})
