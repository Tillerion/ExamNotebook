import { assertBinding, indexAction, readerHash, readerLock, readerPrefix, seal, unseal } from "./readerStore"

export type Hit={data:Blob;tag:string;status:number;headers:Record<string,string>}
type RecordInfo=Omit<Hit,"data">&{course:string;id:string;key:string;bytes:number;accessed:number}
type Index={owner:string;entries:RecordInfo[]}
const name=(owner:string)=>readerPrefix+"hot-"+owner
export const hotEpoch=()=>localStorage.getItem("exam.reader.clear")
export const hotId=(value:string)=>readerHash(new TextEncoder().encode(value).buffer)
export async function hotRows(owner:string):Promise<RecordInfo[]>{
  assertBinding(owner)
  const index:Index|undefined=await indexAction(s=>s.get("hot"))
  assertBinding(owner)
  return index?.owner===owner?index.entries:[]
}
async function commit(owner:string,entries:RecordInfo[]){
  assertBinding(owner)
  if(entries.length)await indexAction(s=>s.put({owner,entries},"hot"))
  else await indexAction(s=>s.delete("hot"))
}
async function sweep(owner:string,entries:RecordInfo[]){
  if(!entries.length){await caches.delete(name(owner));return}
  const cache=await caches.open(name(owner))
  const keep=new Set(entries.map(r=>r.key))
  for(const req of await cache.keys())if(!keep.has(req.url))await cache.delete(req)
}
// Called under readerLock, shared with session retirement and course cleanup.
export async function clearHot(owner:string,course?:string){
  const entries=course?(await hotRows(owner)).filter(r=>r.course!==course):[]
  await commit(owner,entries)
  await sweep(owner,entries)
}
export async function recoverHot(owner:string){
  if(await caches.has(name(owner)))await sweep(owner,await hotRows(owner))
}
async function secret(response:Response){
  const material=response.headers.get("x-exam-unseal")||""
  if(!/^[0-9a-f]{64}$/.test(material))throw Error("未授权的本地副本")
  const raw=Uint8Array.from(material.match(/../g)!,byte=>parseInt(byte,16))
  return crypto.subtle.importKey("raw",raw,"AES-GCM",false,["encrypt","decrypt"])
}
const aad=(owner:string,r:RecordInfo)=>JSON.stringify([owner,r.course,r.id,r.tag,r.status,r.headers])
export async function openHot(owner:string,row:RecordInfo,grant:Response):Promise<Hit>{
  assertBinding(owner)
  const result=await caches.match(row.key,{cacheName:name(owner)})
  if(!result)throw Error("缓存已被清理")
  const bytes=await unseal(await secret(grant),aad(owner,row),await result.arrayBuffer())
  assertBinding(owner)
  return {data:new Blob([bytes]),headers:row.headers,tag:row.tag,status:row.status}
}
export async function updateHot(owner:string,course:string,id:string,previous:string|undefined,
  check:()=>void,fresh?:{hit:Hit;response:Response}){
  let staged:{row:RecordInfo;encrypted:ArrayBuffer}|undefined
  if(fresh){
    const {hit,response}=fresh
    const key=location.origin+"/__study__/hot/"+owner+"/"+course+"/"+crypto.randomUUID()
    const row={id,course,key,bytes:0,accessed:Date.now(),headers:hit.headers,tag:hit.tag,status:hit.status}
    const encrypted=await seal(await secret(response),aad(owner,row),await hit.data.arrayBuffer())
    row.bytes=encrypted.byteLength
    staged={row,encrypted}
  }
  await navigator.locks.request(readerLock,async()=>{
    check()
    const entries=await hotRows(owner)
    const old=entries.find(r=>r.id===id)
    if(old?.key!==previous)return
    if(!staged){
      if(old){old.accessed=Date.now();check();await commit(owner,entries)}
      return
    }
    const {row,encrypted}=staged
    const cache=await caches.open(name(owner))
    try{
      check()
      await cache.put(new Request(row.key,{credentials:"omit",referrerPolicy:"no-referrer"}),new Response(encrypted))
      const stored=await cache.match(row.key)
      if(!stored || await readerHash(await stored.arrayBuffer())!==await readerHash(encrypted))throw Error("写入不完整")
      const next=entries.filter(r=>r.id!==id).sort((a,b)=>b.accessed-a.accessed)
      next.unshift(row)
      let total=next.reduce((n,r)=>n+r.bytes,0)
      while(next.length>256 || total>96*1024*1024)total-=next.pop()!.bytes
      check()
      await commit(owner,next)
      const keep=new Set(next.map(r=>r.key))
      for(const r of entries)if(!keep.has(r.key))await cache.delete(r.key).catch(()=>{})
    }catch(error){
      await cache.delete(row.key).catch(()=>{})
      throw error
    }
  })
}
