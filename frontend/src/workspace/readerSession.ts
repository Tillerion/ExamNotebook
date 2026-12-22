import { destroyAndroidKeystore } from "./androidKeystore"
import { recoverHot } from "./hotStorage"
import { lockOffline } from "./offlineKeys"
import { currentBinding, indexAction, readerBinding, readerHash, readerLock, readerPrefix, readerText, readerRows } from "./readerStore"

type ReaderIdentity = {name:string; account_id?:string; workspace_id?:string; profile?:string; capabilities?:string[]}
export const writer=readerLock+"-writer"
export async function sweep(owner:string){
  const active=await readerRows(owner)
  const keys=new Set(active.flatMap(row=>[row.engine,...row.resources.map(item=>item.key)]))
  const cache=await caches.open(readerPrefix+owner)
  for(const req of await cache.keys()) if(!keys.has(req.url)) await cache.delete(req)
  if(!active.length) await caches.delete(readerPrefix+owner)
  await indexAction(s=>s.delete("pending"))
}

// An interrupted staging operation may leave anonymous resources. Do not
// touch them while any tab owns the writer lock.
async function recover(owner:string){
  await navigator.locks.request(writer,{ifAvailable:true},async lock=>{
    if(!lock)return
    await navigator.locks.request(readerLock,async()=>{
      if(readerSession()?.owner===owner && globalThis.caches &&
        (await caches.has(readerPrefix+owner) || await indexAction(s=>s.get("pending"))))
        await sweep(owner)
      if(readerSession()?.owner===owner && globalThis.caches)await recoverHot(owner)
    })
  })
}

let retired=false
let session: {owner:string; workspace:string; controller:AbortController}|undefined

export function readerSession(){
  return session && session.owner===currentBinding() && !session.controller.signal.aborted ? session : undefined
}
function stopReader(){
  if(session)lockOffline()
  session?.controller.abort()
  session=undefined
}
export const readerEpoch="exam.reader.epoch"
export function epoch(){
  try{return localStorage.getItem(readerEpoch)}catch{return null}
}

async function erase(){
  const tasks:Promise<unknown>[]=[]
  if(globalThis.indexedDB) tasks.push(indexAction(store=>store.clear()))
  if(globalThis.caches) tasks.push(caches.keys().then(names=>Promise.all(
    names.filter(name=>name.startsWith(readerPrefix)).map(name=>caches.delete(name))
  )))
  const results=await Promise.allSettled(tasks)
  if(results.some(result=>result.status==="rejected"))throw Error("浏览器存储不可用")
}

// Close the gate synchronously, including for all other tabs. Writers never
// hold this lock over network I/O, and must check the binding inside the lock.
export function revokeReader(expected = session?.owner){
  retired=true
  stopReader()
  destroyAndroidKeystore()
  try {
    if(expected && currentBinding()!==expected) return Promise.resolve()
    localStorage.removeItem(readerBinding)
    try{localStorage.setItem(readerEpoch,crypto.randomUUID())}catch{ /* Storage may be full. */ }
    if(navigator.locks) return navigator.locks.request(readerLock,async()=>{
      if(!currentBinding()) await erase()
    }).catch(()=>{})
  }catch{ /* Unavailable storage never authorizes reads. */ }
  return Promise.resolve()
}

export async function bindReader(me:ReaderIdentity, before:string|null,initial=false){
  if(initial)retired=false
  if(retired)return
  try{
    if(!window.isSecureContext || !navigator.locks || !navigator.serviceWorker || !crypto.subtle) return
    if(before!==epoch()) return
    if(me.profile!=="personal" || !me.capabilities?.includes("forge") ||
      me.account_id!==me.name || !/^[a-f0-9]{64}$/.test(me.workspace_id||"")){
      if(currentBinding()) await revokeReader()
      return
    }
    const workspace=me.workspace_id!
    const id=await readerHash(readerText.encode(JSON.stringify([location.origin,me.account_id,workspace])).buffer)
    await navigator.locks.request(readerLock,async()=>{
      if(retired || before!==epoch()) return
      let owner=currentBinding()
      if(!owner.startsWith(id+".")){
        localStorage.removeItem(readerBinding)
        destroyAndroidKeystore()
        await erase()
        if(retired || before!==epoch()) return
        owner=id+"."+crypto.randomUUID()
        localStorage.setItem(readerBinding,owner)
      }
      if(readerSession()?.owner===owner)return
      stopReader()
      session={owner,workspace,controller:new AbortController()}
      void recover(owner).catch(()=>{})
    })
  }catch{ stopReader() }
}
if(typeof window!=="undefined" && window.addEventListener){
  window.addEventListener("storage",e=>{
    if(!e.key || e.key===readerBinding || e.key===readerEpoch){
      if(session && !readerSession()){retired=true;stopReader()}
    }
  })
  window.addEventListener("pagehide",()=>{retired=true;stopReader()})
}
