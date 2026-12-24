import {useEffect,useRef,useSyncExternalStore,type ReactNode} from "react"
import {documentPinch} from "./documentPinch"
import {observeHot,previewFor} from "./readerHot"
import {ReaderMap} from "./ReaderMapView"
import {parseMarkdownOutline} from "./forge/simpleMindMapAdapter"

function FirstPage({blob}:{blob:Blob}){
  const ref=useRef<HTMLCanvasElement>(null)
  useEffect(()=>{
    let disposed=false
    let task:import("pdfjs-dist").PDFDocumentLoadingTask|undefined
    void (async()=>{
      const pdf=await import("pdfjs-dist")
      const data=await blob.arrayBuffer()
      if(disposed)return
      task=pdf.getDocument({data,useWasm:false,cMapUrl:"/pdf-resources/cmaps/",
        standardFontDataUrl:"/pdf-resources/standard_fonts/",cMapPacked:true})
      const page=await (await task.promise).getPage(1)
      const canvas=ref.current
      if(!canvas || disposed)return
      const size=page.getViewport({scale:1})
      const viewport=page.getViewport({scale:Math.min(1100/size.width,2400/size.height)})
      canvas.width=viewport.width
      canvas.height=viewport.height
      await page.render({canvas,viewport}).promise
      canvas.dataset.ready="true"
    })().catch(()=>{})
    return ()=>{disposed=true;void task?.destroy().catch(()=>{})}
  },[blob])
  return <canvas ref={ref} style={{width:"100%",height:"auto"}}/>
}

export function HotPreview({course,resource,path,children}:{course?:string|null;resource?:string;path?:string;children?:ReactNode}){
  const endpoint=path||"/api/v1/notebooks/"+course+"/"+resource
  const value=useSyncExternalStore(observeHot,()=>previewFor(endpoint),()=>undefined)
  if(!value)return <>{children}</>
  return <section ref={documentPinch} className="sn-hot-preview" data-reader={resource||"pdf"} style={{
    overflow:"auto",maxHeight:"100%",minWidth:0,width:"100%",boxSizing:"border-box",
    paddingTop:"calc(var(--sn-reader-overlay-top, 0px) + 12px)",paddingRight:"16px",paddingBottom:"12px",paddingLeft:"16px",
    textAlign:"left",lineHeight:1.65,overflowWrap:"anywhere",whiteSpace:"pre-wrap"}}>
    <small role="status">本地只读 · 正在校验版本…</small>
    <div data-document-layer>{value instanceof Blob?<FirstPage blob={value}/>:value.map((p,i)=><article key={i}>
      {resource==="forge/mindmaps"?<ReaderMap node={parseMarkdownOutline(p.text,p.heading)} fallback={p.text}/>:
        <><strong>{p.heading}</strong><div>{p.text}</div></>}
      {p.answer&&<details><summary>查看答案</summary>{p.answer}</details>}
    </article>)}</div>
  </section>
}
