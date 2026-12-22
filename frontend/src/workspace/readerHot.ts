import { readerSession, revokeReader } from "./readerSession"
import { assertBinding } from "./readerStore"
import { prepareStudy,studyPages } from "./hotContent"
import { type Hit,hotEpoch,hotId,hotRows,openHot,updateHot } from "./hotStorage"
import type { Page } from "./readerContent"

type Preview={path:string;body:Blob|Page[]}
const pending=new Set<Preview>()
const listeners=new Set<()=>void>()
function notify(){for(const fn of listeners)fn()}
export function observeHot(fn:()=>void){listeners.add(fn);return ()=>{listeners.delete(fn)}}
export function previewFor(path:string){
  return [...pending].reverse().find(v=>v.path===path)?.body
}

let generation=0
const memory=new Map<string,Hit>()
let bytes=0
export function resetHot(course?:string){
  generation++
  for(const [path,entry] of memory){
    if(!course || path.includes("/notebooks/"+course+"/")){
      memory.delete(path)
      bytes-=entry.data.size
    }
  }
  pending.clear()
  notify()
}
if(typeof window!=="undefined" && window.addEventListener){
  window.addEventListener("storage",e=>{if(!e.key || e.key==="exam.reader.clear")resetHot()})
}
let active=""
const routePattern=/^\/api\/v1\/notebooks\/([\w-]+)\/(notes(?:\/[\w-]+)?|conversations\/[\w-]+\/messages|forge\/(?:mindmaps(?:\?asset_id=[\w-]+)?|reports|flashcards|quizzes(?:\?target_id=[\w-]+)?|bookmarks|mistakes(?:\/browse)?)|sources\/[\w-]+\/(?:file|preview))$/
const previewType="application/x-exam-readonly"
function remember(id:string,entry:Hit){
  if(memory.has(id))bytes-=memory.get(id)!.data.size
  memory.delete(id)
  memory.set(id,entry)
  bytes+=entry.data.size
  while(bytes>48*1024*1024 || memory.size>128){
    const [old,item]=memory.entries().next().value!
    memory.delete(old)
    bytes-=item.data.size
  }
}
export async function hotRead(path:string,init:RequestInit,send:(init:RequestInit)=>Promise<Response>){
  const session=readerSession()
  const headers=new Headers(init.headers)
  const route=routePattern.exec(path)
  const browse=route?.[2]==="forge/mistakes/browse"
  if(!session || !route || headers.has("x-exam-reader") || headers.has("if-none-match") ||
    (browse ? init.method!=="POST" || typeof init.body!=="string" : (init.method??"GET")!=="GET" || !!init.body))return send(init)
  const [,course,url]=route
  const pdf=url.startsWith("sources/")
  if(pdf && headers.get("x-examnotebook-preview")!=="canvas")return send(init)
  if(active!==session.owner){
    resetHot()
    active=session.owner
    session.controller.signal.addEventListener("abort",()=>resetHot(),{once:true})
  }
  const {owner}=session
  const started=generation
  let epoch:string|null=null
  try{epoch=hotEpoch()}catch{return send(init)}
  const check=()=>{
    init.signal?.throwIfAborted()
    session.controller.signal.throwIfAborted()
    assertBinding(owner)
    if(started!==generation || epoch!==hotEpoch())throw new DOMException("缓存已清除","AbortError")
  }
  const identity=path+"#"+(headers.get("range")||"")+"#"+(browse?await hotId(String(init.body)):"")
  const id=await hotId(owner+identity)
  let row:Awaited<ReturnType<typeof hotRows>>[number]|undefined
  let disk=false
  try{
    if(globalThis.indexedDB && globalThis.caches){
      row=(await hotRows(owner)).find(x=>x.id===id && x.course===course)
      disk=true
    }
  }catch{ /* Continue online if storage is disabled. */ }
  check()
  let hit=disk?undefined:memory.get(identity)
  headers.set("x-exam-reader",session.workspace)
  const request=async(mode:string)=>{
    headers.set("x-exam-hot",mode)
    check()
    const res=await send({...init,headers:new Headers(headers)})
    check()
    if(res.status===403 || res.status===401)await revokeReader(owner)
    return res
  }
  let preview:Preview|undefined
  if(row){
    const grant=await request("unlock")
    if(!grant.ok)return grant
    if(grant.status!==204)return grant
    try{hit=await openHot(owner,row,grant)}catch{ /* Evicted or corrupt. Fetch again. */ }
    check()
    if(hit){
      const range=hit.headers["content-range"]
      const only=hit.headers["content-type"]===previewType
      if(pdf){
        if(!range || range==="bytes 0-"+(hit.data.size-1)+"/"+hit.data.size)
          preview={path,body:new Blob([hit.data],{type:"application/pdf"})}
      }else{
        const parsed=JSON.parse(await hit.data.text())
        const body=only?parsed:studyPages(url,parsed,course)
        if(body.length)preview={path:path.split("?")[0],body}
      }
      check()
      if(preview){pending.add(preview);notify()}
    }
  }
  try{
    if(hit && hit.headers["content-type"]!==previewType)headers.set("if-none-match",hit.tag)
    const response=await request("read")
    if(response.status===401 || response.status===403)return response
    const tag=response.headers.get("etag")
    if((response.status===304 || browse && response.status===204) && hit && tag===hit.tag && headers.has("if-none-match")){
      if(disk)await updateHot(owner,course,id,row?.key,check).catch(()=>{})
      check()
      return new Response(hit.data,{status:hit.status,headers:hit.headers})
    }
    const content=response.headers.get("content-type")||""
    if(!tag || !response.ok || Number(response.headers.get("content-length"))>24*1024*1024 ||
      (pdf ? !content.includes("canvas-stream") : !content.includes("application/json")))return response
    const raw=await response.blob()
    check()
    const live=new Response(raw,{status:response.status,headers:response.headers})
    live.headers.delete("x-exam-unseal")
    try{
      const projected=pdf?{data:raw,previewOnly:false}:prepareStudy(url,JSON.parse(await raw.text()),course)
      const kept:Record<string,string>={"content-type":projected.previewOnly?previewType:content,
        "content-length":String(projected.data.size)}
      for(const h of ["content-range","accept-ranges"])if(response.headers.has(h))kept[h]=response.headers.get(h)!
      const fresh={data:projected.data,tag,status:response.status,headers:kept}
      check()
      if(disk)await updateHot(owner,course,id,row?.key,check,{hit:fresh,response})
      else if(!projected.previewOnly && memory.get(identity)===hit)remember(identity,fresh)
    }catch{ /* Never fail a valid online read because a snapshot cannot be stored. */ }
    check()
    return live
  }finally{
    if(preview){pending.delete(preview);notify()}
  }
}
