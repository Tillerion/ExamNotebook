import {execFileSync} from "node:child_process"
import {test,expect,type Locator} from "@playwright/test"
import {gesture} from "./reader-touch"

// The table's own box stays correct even when sticky cells detach from its grid.
async function checkGrid(table:Locator,phase:string,kind:"sheet"|"wide"){
  const measured=await table.evaluate((node:HTMLTableElement,kind)=>{
    const headers=Array.from(node.querySelectorAll("thead th"))
    const rows=Array.from(node.querySelectorAll<HTMLTableRowElement>("tbody tr"))
    if(headers.length<2 || !rows.length)throw Error("Expected column headings and populated rows")
    const firstRowTop=rows[0].getBoundingClientRect().top
    const headerBottom=Math.max(...headers.map(cell=>cell.getBoundingClientRect().bottom))
    const pairs=rows.map(row=>{
      const first=kind==="sheet"?row.querySelector(".sn-reader-row-num"):row.cells[0]
      const next=kind==="sheet"?row.querySelector("td"):row.cells[1]
      if(!first || !next || first.nextElementSibling!==next)throw Error("Missing adjacent cells")
      return [first,next]
    })
    pairs.push([headers[0],headers[1]])
    const offsets=pairs.map(([a,b])=>{
      const left=a.getBoundingClientRect(),right=b.getBoundingClientRect()
      if(!left.width || !left.height || !right.width || !right.height)throw Error("Hidden cells")
      return left.right-right.left
    })
    const pinned=kind==="sheet"?[...headers,...pairs.map(p=>p[0])]:pairs.map(p=>p[0])
    const wrap=node.parentElement!
    const stage=node.closest<HTMLElement>("[data-document-pinch]")!
    return {columns:headers.length,rows:rows.length,headerBottom,firstRowTop,
      dy:headerBottom-firstRowTop,dx:Math.max(...offsets),
      positions:[...new Set(pinned.map(cell=>getComputedStyle(cell).position))],
      scale:node.getBoundingClientRect().width/node.offsetWidth,
      x:wrap.scrollLeft,y:stage.scrollTop,outerX:stage.scrollLeft}
  },kind)
  console.log("GRID",test.info().title,phase,JSON.stringify(measured))
  if(phase==="before" || phase==="reset"){
    expect(measured.positions).toEqual(["sticky"])
    expect(measured.scale).toBeCloseTo(1,2)
  }else{
    expect(measured.scale).toBeGreaterThan(1.8)
    // Keep sampling after the first failure so both phases leave evidence.
    expect.soft(measured.dy,phase+" header overlap").toBeLessThanOrEqual(1)
    expect.soft(measured.dx,phase+" leading column overlap").toBeLessThanOrEqual(1)
  }
  return measured
}

test.use({hasTouch:true,isMobile:true})
for(const width of [390,412])for(const ext of ["pdf","png","md","txt","html","csv","tsv","docx","pptx","xlsx","epub"]){
  test("正文双指 "+width+" "+ext,async({page,request,baseURL},info)=>{
    await page.setViewportSize({width,height:width===390?844:915})
    const name="课程"+width+ext,filename="样本."+ext
    const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
    const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title:name}})).json()
    const rows=Array.from({length:80},(_,i)=>[i,"归一化","概率密度","积分","均值","方差"].join(ext==="tsv"?"\t":","))
    const html="<html><body><h1>分布函数</h1>"+rows.map(r=>"<p>"+r+"</p>").join("")+"</body></html>"
    await page.setContent(html)
    const preview=["pdf","docx","pptx"].includes(ext)
    const pdf=preview?await page.pdf({format:"A4"}):Buffer.alloc(0)
    if(preview && ext!=="pdf")await page.route("**/sources/*/preview*",route=>route.fulfill({contentType:"application/pdf",body:pdf}))
    const buffer=ext==="epub"?execFileSync(process.env.EXAMNOTEBOOK_TEST_PYTHON||"python",["-B","-c",[
      "import sys,io,zipfile;sys.path.insert(0,'..')",
      "from backend.tests.test_large_files_and_mineru_formats import _make_sample_epub",
      "src=zipfile.ZipFile(io.BytesIO(_make_sample_epub()));out=io.BytesIO()",
      "with zipfile.ZipFile(out,'w') as book:",
      " for name in src.namelist():",
      "  data=src.read(name)",
      "  if name.endswith('ch1.xhtml'):data=data.replace(b'</body>',b'<p>Read this chapter</p>'*100+b'</body>')",
      "  book.writestr(name,data)",
      "sys.stdout.buffer.write(out.getvalue())",
    ].join("\n")]):["docx","pptx","xlsx"].includes(ext)?execFileSync(process.env.EXAMNOTEBOOK_TEST_PYTHON||"python",["-B","-c",
      "import sys;sys.path.insert(0,'..');from backend.tests.test_workspace_sources import _make_"+ext+
      ";sys.stdout.buffer.write(_make_"+ext+"("+(ext==="xlsx"?"rows=80":"")+"))"]):
      preview?pdf:ext==="png"?await page.screenshot():Buffer.from(ext==="html"?html:rows.join("\n"))
    const response=await request.post("/api/v1/notebooks/"+id+"/sources",{headers,multipart:{file:{name:filename,mimeType:"application/octet-stream",buffer}}})
    expect(response.ok(),await response.text()).toBeTruthy()
    await page.goto("/")
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await page.getByRole("button",{name,exact:true}).tap()
    await page.getByRole("navigation",{name:"主导航"}).getByRole("button",{name:"来源",exact:true}).tap()
    await page.locator(".sn-sources-row").filter({hasText:filename}).tap()
    const stage=page.locator("[data-document-pinch]:visible").first()
    const layer=stage.locator(preview?"[data-pdf-page]":":scope > *").first()
    await expect(layer).toBeVisible()
    if(preview)await expect(layer).toHaveAttribute("data-rendered","true")
    await page.waitForTimeout(500)
    const rect=async()=>(await layer.boundingBox())!
    const bars=()=>page.locator(".reader-bar:visible,.reader-bar button:visible,.sn-topbar:visible,.sn-mobile-nav:visible,.sn-reader-toolbar button:visible").evaluateAll(nodes=>nodes.map(n=>{
      const {width,height}=n.getBoundingClientRect()
      return [width,height]
    }))
    const shot=(step:string)=>page.screenshot({path:info.outputPath(ext+"-"+width+"-"+step+".png")})
    const before=await rect(),fixed=await bars()
    expect(fixed.length).toBeGreaterThan(0)
    const sheet=["csv","tsv","xlsx"].includes(ext)
    if(sheet)await checkGrid(layer,"before","sheet")
    const area=(await stage.boundingBox())!
    const x=Math.round(area.x+area.width/2),y=Math.round(area.y+area.height*.43)
    await shot("before")
    await stage.evaluate(el=>{
      const timings:number[]=[],renders:string[]=[]
      const frames:number[]=[]
      Object.assign(window,{timings,renders,frames})
      function sample(t:number){
        frames.push(t)
        if(frames.length<240)requestAnimationFrame(sample)
      }
      requestAnimationFrame(sample)
      new MutationObserver(ms=>{
        for(const m of ms){
          const n=m.target as HTMLElement
          if(m.attributeName==="data-raster-scale"&&n.dataset.rasterScale)renders.push(n.closest("[data-pdf-page]")!.getAttribute("data-pdf-page")!)
          if(m.attributeName==="style"&&n.style.transform.startsWith("translate"))timings.push(performance.now())
        }
      }).observe(el,{subtree:true,attributes:true,attributeFilter:["style","data-raster-scale"]})
    })
    const cdp=await page.context().newCDPSession(page)
    for(let i=0;i<=10;i++){
      const d=42+4*i
      await cdp.send("Input.dispatchTouchEvent",{type:i?"touchMove":"touchStart",touchPoints:[{x:x-d+i,y:y+i,id:1},{x:x+d+i,y:y+i,id:2}]})
      await page.waitForTimeout(20)
    }
    const raf=await page.evaluate(()=>{
      const frames:number[]=(window as any).frames
      return frames.slice(1).map((t,i)=>Math.round(t-frames[i]))
    })
    const mid=await rect()
    await shot("moving")
    expect(await bars()).toEqual(fixed)
    expect(await page.evaluate(()=>(window as any).renders)).toEqual([])
    await cdp.send("Input.dispatchTouchEvent",{type:width===412?"touchCancel":"touchEnd",touchPoints:[]})
    await page.waitForTimeout(750)
    const end=await rect()
    await shot("after")
    const stats=await page.evaluate(()=>{
      const t:number[]=(window as any).timings
      return {ms:t.slice(1).map((n,i)=>Math.round(n-t[i])),renders:(window as any).renders as string[],viewport:visualViewport!.scale}
    })
    const drift=[mid,end].map(b=>Math.hypot(b.x+(x-before.x)*b.width/before.width-x-10,b.y+(y-before.y)*b.height/before.height-y-10))
    console.log("PINCH",width,ext,JSON.stringify({before,mid,end,fixed,drift,raf,...stats}))
    expect(await bars()).toEqual(fixed)
    expect(stats.viewport).toBe(1)
    expect(mid.width/before.width).toBeGreaterThan(1.8)
    expect(Math.max(...drift)).toBeLessThan(2)
    if(preview){
      expect(stats.renders.filter(n=>n==="1")).toHaveLength(1)
      expect(new Set(stats.renders).size).toBe(stats.renders.length)
    }
    const pos=()=>stage.evaluate(el=>[el.scrollLeft,el.scrollTop])
    const initial=await pos()
    if(sheet){
      expect(initial[0]).toBeGreaterThan(0)
      expect(initial[1]).toBeGreaterThan(0)
      await checkGrid(layer,"after","sheet")
    }
    for(let i=0;i<=8;i++){
      await cdp.send("Input.dispatchTouchEvent",{type:i?"touchMove":"touchStart",touchPoints:[{x:x-9*i,y:y-10*i,id:1}]})
      await page.waitForTimeout(35)
    }
    await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]})
    await cdp.detach()
    await page.waitForTimeout(500)
    const final=await pos()
    expect(final[0]).toBeGreaterThan(initial[0])
    expect(final[1]).toBeGreaterThan(initial[1])
    if(sheet){
      await shot("pan")
      await checkGrid(layer,"pan","sheet")
    }
    await stage.dblclick({position:{x:90,y:150}})
    await expect.poll(async()=>Math.abs((await rect()).width-before.width)).toBeLessThan(1)
    if(sheet)await checkGrid(layer,"reset","sheet")
  })
}

for(const width of [390,412])for(const kind of ["markdown","report"]){
  test("固定首列宽表 "+width+" "+kind,async({page,request,baseURL},info)=>{
    await page.setViewportSize({width,height:width===390?844:915})
    const title="统计表"+width+kind
    const headers={Origin:baseURL!,"X-ExamNotebook-Action":"workspace"}
    const {id}=await (await request.post("/api/v1/notebooks",{headers,data:{title}})).json()
    const path="/api/v1/notebooks/"+id
    const content=["|组别|均值|标准差|样本量|分位数|方差|","|---|---|---|---|---|---|",
      ...Array.from({length:60},(_,i)=>`|甲${i}|均${i}|差${i}|量${i}|值${i}|方${i}|`)].join("\n")
    if(kind==="markdown"){
      const res=await request.post(path+"/sources",{headers,multipart:{file:{
        name:"统计.md",mimeType:"text/markdown",buffer:Buffer.from(content)}}})
      expect(res.ok()).toBeTruthy()
    }else{
      const report={id:"wide",notebook_id:id,kind:"report",revision:1,config:{},meta:{},
        title,content_markdown:content,updated_at:new Date().toISOString(),source_ids:[],conversation_ids:[]}
      const routes:Record<string,unknown>={feed:[report],reports:[report],
        library:{items:[report],total:1,groups:[],folders:[]}}
      await page.route(baseURL+path+"/forge/**",route=>{
        const key=new URL(route.request().url()).pathname.split("/forge/")[1]
        return key in routes?route.fulfill({json:routes[key]}):route.fallback()
      })
    }
    await page.goto("/")
    await page.getByRole("button",{name:"切换课程",exact:true}).tap()
    await page.getByRole("button",{name:title,exact:true}).tap()
    const nav=page.getByRole("navigation",{name:"主导航"})
    if(kind==="markdown"){
      await nav.getByRole("button",{name:"来源",exact:true}).tap()
      await page.locator(".sn-sources-row").filter({hasText:"统计.md"}).tap()
    }else{
      await nav.getByRole("button",{name:"Forge",exact:true}).tap()
      await page.locator('[data-forge-feed-id="wide"]:visible').first().tap()
    }
    const stage=page.locator(kind==="markdown"?".sn-reader-doc-scroll.is-markdown:visible":'[data-testid="report-content-sheet"]:visible')
    const wrap=stage.locator(".sn-markdown-table-scroll[data-pin]:not([data-rows])")
    const table=wrap.locator("table")
    await expect(table).toBeVisible()
    await stage.evaluate(el=>Promise.all(el.getAnimations().map(a=>a.finished)))
    // The enclosing pane can still be fading in when the table is already visible.
    const shot=(phase:string)=>page.screenshot({path:info.outputPath(phase+".png"),animations:"disabled"})
    async function pin(phase:string){
      await stage.evaluate(el=>el.scrollTo(0,0))
      await wrap.evaluate(el=>el.scrollTo(0,0))
      await checkGrid(table,phase,"wide")
      const delta=await wrap.evaluate(el=>{
        const first=el.querySelector("tbody td")!
        const start=first.getBoundingClientRect().left
        el.scrollLeft=60
        return {x:el.scrollLeft,shift:first.getBoundingClientRect().left-start}
      })
      expect(delta.x).toBeGreaterThan(40)
      expect(Math.abs(delta.shift)).toBeLessThan(1)
      console.log("PIN",info.title,phase,JSON.stringify(delta))
      await shot(phase)
    }
    await pin("before")
    await gesture(page,stage,"pinch")
    const after=await checkGrid(table,"after","wide")
    expect(after.x).toBeGreaterThan(40)
    expect(after.outerX).toBeGreaterThan(0)
    expect(after.y).toBeGreaterThan(0)
    await shot("after")
    await wrap.evaluate(el=>el.scrollBy(80,0))
    await stage.evaluate(el=>el.scrollBy(0,100))
    const pan=await checkGrid(table,"pan","wide")
    expect(pan.x).toBeGreaterThan(after.x+40)
    expect(pan.y).toBeGreaterThan(after.y+50)
    await shot("pan")
    // Bring the leading pair back into view while retaining a nonzero inner scroll.
    await stage.evaluate(el=>el.scrollTo(0,el.scrollTop))
    await wrap.evaluate(el=>el.scrollTo(12,0))
    const leading=await checkGrid(table,"leading","wide")
    expect(leading.x).toBe(12)
    expect(leading.outerX).toBe(0)
    await shot("leading")
    await stage.dblclick({position:{x:90,y:150}})
    await expect(stage).toHaveAttribute("data-document-scale","1")
    await pin("reset")
  })
}
