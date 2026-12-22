// This reader has no network client. The only executable blobs are the
// digest-checked, bundled PDF.js modules. Study data is always text or bytes.
async function openReader(){
  const owner=currentBinding()
  if(!owner || !navigator.locks || !globalThis.caches)return
  let view=0, dispose=()=>{}
  const valid=id=>id===view && currentBinding()===owner && root.dataset.activePack!=="true"
  function reset(){
    view++
    dispose()
    dispose=()=>{}
    root.replaceChildren()
    window.scrollTo(0,0)
    return view
  }
  window.addEventListener("storage",e=>{
    if(!e.key || e.key===readerBinding || e.key==="exam.reader.clear"){
      if(root.dataset.activePack==="true")return
      reset()
      add("p","只读缓存已锁定，请重新打开。")
    }
  })
  const rows=await readerRows(owner)
  if(!rows.length || root.dataset.activePack==="true")return
  const style=document.createElement("style")
  style.textContent=':root{color-scheme:light dark}body{margin:0;background:#eff4f2;color:#18342f}main{background:white;border-radius:18px;box-sizing:border-box;width:min(100%,54em);max-width:54em!important;padding:clamp(16px,4vw,36px)!important}main button,main input{color:inherit;background:transparent;border-color:#8baca3;cursor:pointer}main button:disabled{opacity:.6}main button:hover,main button:focus-visible{background:#147462;color:white}article,details{border-block-start:1px solid #8baca355;padding:1em 0}summary{cursor:pointer;font-weight:600}h3{margin:.35em 0}canvas{max-width:100%;height:auto}a{color:#12675c}.branch{border:0;padding:.25em 0 .25em .8em;border-left:2px solid #71aa9b;margin:.4em 0 .4em .5em}.branch>summary,.leaf{background:#71aa9b22;border-radius:8px;padding:.5em .7em}.leaf{margin:.45em 0 .45em 1em;border-left:2px solid #71aa9b}@media(prefers-color-scheme:dark){body{background:#11201e;color:#e4f0ec}main{background:#1c2d2a}h1,h2,a{color:#90d7c7}}@media(max-width:600px){main{margin:0!important;border-radius:0;min-height:100dvh}}'
  document.head.append(style)
  add("h2","整课离线只读缓存 · "+rows.length+" 门")
  if(rows.some(r=>r.auth==="keystore"))add("p","若本机课程是通过手机锁屏一键下载的，请点击顶部「离线阅读」按钮进行锁屏解锁。")
  const input=add("input","")
  input.type="password"
  input.placeholder="课程缓存口令"
  input.autocomplete="off"
  const unlock=add("button","解锁只读课程")
  add("p","忘记共享口令？联网后回课程首页或课程列表 → 离线下载 → 清空本机全部离线缓存并重设，再从电脑同步。仅清理一门课不能重设其他课程的口令。电脑原资料和暂存包不受影响。")
  const error=add("p","")
  unlock.onclick=async()=>{
    const id=view
    unlock.disabled=true
    try{
      const password=input.value
      input.value=""
      const key=await readerSecret(password,owner)
      const catalogs=await Promise.all(rows.map(row=>readCatalog(row,key)))
      function home(){
        if(currentBinding()!==owner)return
        root.dataset.activeReader="true"
        reset()
        add("button","锁定").onclick=lock
        add("h1","只读课程")
        rows.forEach((row,i)=>{
          add("h2",catalogs[i].title)
          add("p",new Date(row.saved).toLocaleString()+" · "+Math.ceil(row.bytes/1024)+" KiB · 只读快照")
          for(const item of catalogs[i].items){
            add("button",item.title).onclick=async()=>{
              const token=reset()
              add("button","‹ 课程目录").onclick=home
              add("button","锁定").onclick=lock
              add("h2",item.title)
              const status=add("p","正在打开…")
              try{
                const data=await navigator.locks.request(readerLock,async()=>{
                  const active=(await readerRows(owner)).find(r=>r.version===row.version)
                  if(!active)throw Error()
                  const bytes=await readBody(row,row.resources.find(r=>r.url===item.url),key)
                  assertBinding(owner)
                  await indexAction(s=>s.put({...active,accessed:Date.now()},row.course)).catch(()=>{})
                  return bytes
                })
                if(!valid(token))return
                if(item.url.startsWith("sources/"))await drawPdf(row,data,token)
                else {
                  const stage=add("div","")
                  stage.style.cssText="overflow:auto;max-height:70dvh;touch-action:pan-x pan-y;overflow-anchor:none"
                  const layer=document.createElement("div")
                  stage.append(layer)
                  for(const page of JSON.parse(new TextDecoder().decode(data))){
                    renderStudyPage(page)
                    layer.append(root.lastElementChild)
                  }
                  documentPinch(stage)
                }
                status.remove()
              } catch { status.textContent="无法打开，缓存可能已更新或被系统清理。请重新打开或联网更新。" }
            }
          }
        })
      }
      if(valid(id))home()
    }catch{error.textContent="无法解锁，请检查课程缓存口令。"}
    finally{unlock.disabled=false}
  }
  async function drawPdf(row,data,token){
    const bundle=await caches.match(row.engine,{cacheName:readerPrefix+owner})
    const bytes=await bundle.arrayBuffer()
    const digest=await readerHash(bytes)
    if(row.engine!==location.origin+"/__study__/reader-"+digest || digest!=="__PINNED_PDF__" || !valid(token))throw Error()
    const files=JSON.parse(new TextDecoder().decode(bytes))
    const decode=name=>Uint8Array.from(atob(files[name]),c=>c.charCodeAt(0))
    const moduleUrl=name=>URL.createObjectURL(new Blob([decode(name)],{type:"text/javascript"}))
    const url=moduleUrl("pdf.min.mjs"),worker=moduleUrl("pdf.worker.min.mjs")
    let task
    dispose=()=>{task?.destroy();URL.revokeObjectURL(worker);URL.revokeObjectURL(url)}
    const pdfjs=await import(url)
    if(!valid(token))return
    pdfjs.GlobalWorkerOptions.workerSrc=worker
    task=pdfjs.getDocument({data,useWorkerFetch:false,isEvalSupported:false,
      BinaryDataFactory:class {async fetch({filename}){return decode(filename)}}})
    const pdf=await task.promise
    if(!valid(token))return
    const prev=add("button","上一页"),next=add("button","下一页"),label=add("span","")
    const stage=add("div","")
    stage.style.cssText="overflow:auto;max-height:70dvh;touch-action:pan-x pan-y;overflow-anchor:none"
    const canvas=document.createElement("canvas")
    stage.append(canvas)
    documentPinch(stage)
    let number=1
    async function paint(){
      prev.disabled=next.disabled=true
      const page=await pdf.getPage(number)
      if(!valid(token))return
      const size=page.getViewport({scale:1})
      const viewport=page.getViewport({scale:Math.min(1800/size.width,2400/size.height)})
      canvas.width=viewport.width
      canvas.height=viewport.height
      await page.render({canvas,viewport}).promise
      label.textContent=" "+number+" / "+pdf.numPages
      prev.disabled=number===1
      next.disabled=number===pdf.numPages
    }
    prev.onclick=()=>{number--;paint().catch(()=>label.textContent="读取失败")}
    next.onclick=()=>{number++;paint().catch(()=>label.textContent="读取失败")}
    await paint()
  }
}
function renderStudyPage(page){
  const article=add("article","")
  function child(tag,label,parent=article){
    const el=document.createElement(tag)
    el.textContent=label
    parent.append(el)
    return el
  }
  if(!page.map)child("h3",page.heading)
  if(page.map){
    function branch(node,parent){
      if(!node.children.length){
        child("div",node.label,parent).className="leaf"
        return
      }
      const group=child("details","",parent)
      group.className="branch"
      group.open=true
      child("summary",node.label,group)
      for(const sub of node.children)branch(sub,group)
    }
    if(!drawReaderMap(article,page.map))branch(page.map,article)
  }else child("div",page.text)
  if(page.answer){
    const details=child("details","")
    child("summary","查看答案",details)
    child("div",page.answer,details)
  }
}
openReader().catch(()=>{})
