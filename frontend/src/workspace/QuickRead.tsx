import {documentPinch} from "./documentPinch"
import {lazy, Suspense, useEffect, useState, type ReactNode} from "react"
import { ReaderMap } from "./ReaderMapView"
import { cacheCourse } from "./cacheDownload"
import { readerSession } from "./readerSession"
import { type Catalog } from "./readerStore"
import { type Page } from "./readerContent"
import { SafeMarkdownContent } from "./markdown/SafeMarkdownContent"

const Pdf=lazy(()=>import("./sources/PdfCanvasViewer"))
function tree(node:NonNullable<Page["map"]>,i:number):ReactNode{
  return node.children.length?<details open key={i}><summary>{node.label}</summary>{node.children.map(tree)}</details>
    :<p key={i}>{node.label}</p>
}
function InlinePdf({file,title}:{file:Blob;title:string}){
  const [url,setUrl]=useState("")
  useEffect(()=>{
    const link=URL.createObjectURL(file)
    setUrl(link)
    return ()=>URL.revokeObjectURL(link)
  },[file])
  return <div className="sn-cache-pdf">{url && <Suspense fallback="打开 PDF…">
    <Pdf url={url} previewBlob={file} filename={title} downloadUrl={url} initiallyFitWidth/>
  </Suspense>}</div>
}

export type Unlocked={catalog:Catalog;secret:CryptoKey}
export function QuickRead({course,unlocked,close}:{course:string;unlocked:Unlocked;close:()=>void}){
  const [item,select]=useState<Catalog["items"][number]>()
  const [body,setBody]=useState<Page[]|Blob>()
  const [hint,setHint]=useState("")
  useEffect(()=>{
    if(!item)return
    const controller=new AbortController()
    const {signal}=controller
    setHint("正在校验版本…")
    const show=(data:ArrayBuffer)=>{
      if(!signal.aborted && readerSession())setBody(item.url.startsWith("sources/")?
        new Blob([data],{type:"application/pdf"}):JSON.parse(new TextDecoder().decode(data)))
    }
    void cacheCourse(course,unlocked.catalog.title,unlocked.secret,signal,()=>{},{url:item.url,show})
      .then(()=>{if(!signal.aborted)setHint("已是最新版本")})
      .catch(error=>{
        if(signal.aborted)return
        if(!readerSession() || /读取失败（4/.test(error.message)){setBody(undefined);setHint("该内容已不可用");return}
        setHint("未能完成校验，当前仅可查看已保存的快照。")
      })
    return ()=>controller.abort()
  },[item,course,unlocked])
  return <>
    <header>
      {item?<button className="sn-btn" onClick={()=>{setBody(undefined);select(undefined)}}>‹ 课程目录</button>:<strong>{unlocked.catalog.title}</strong>}
      <button className="sn-btn" onClick={close}>锁定</button>
    </header>
    {!item?<div>{unlocked.catalog.items.map(i=><button className="sn-btn" key={i.url} onClick={()=>select(i)}>{i.title}</button>)}</div>:<>
      <p role="status">{hint}</p>
      {body instanceof Blob?<InlinePdf file={body} title={item.title}/>:<div ref={documentPinch} className="sn-cache-study"><div>{body?.map((p,i)=><article key={i}>
        {p.map?<ReaderMap node={p.map} fallback={tree(p.map,i)}/>:<><h3>{p.heading}</h3><SafeMarkdownContent content={p.text}/></>}
        {p.answer && <details><summary>查看答案</summary><SafeMarkdownContent content={p.answer}/></details>}
      </article>)}</div></div>}
      {Array.isArray(body)&&!body.length&&<p>暂无内容</p>}
    </>}
  </>
}
