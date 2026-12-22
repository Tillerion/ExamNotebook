// Memory only. Cancellation also fences work already waiting for Web Locks,
// network, or Web Crypto. Keys are non-extractable and purpose-specific.
type Purpose = "course" | "pack"
const keys = new Map<Purpose,{owner:string,key:CryptoKey}>()
const gates = {course:new AbortController(),pack:new AbortController()}
export const offlineSignal = (purpose:Purpose) => gates[purpose].signal
export function recall(purpose:Purpose,owner:string) {
  const entry=keys.get(purpose)
  if (entry?.owner===owner) return entry.key
}
export function remember(purpose:Purpose,owner:string,key:CryptoKey,signal:AbortSignal) {
  signal.throwIfAborted()
  if(!key.extractable) keys.set(purpose,{owner,key})
}
export function lockOffline(purpose?:Purpose) {
  for(const kind of ["course","pack"] as const){
    if(purpose && purpose!==kind)continue
    keys.delete(kind)
    const previous=gates[kind]
    gates[kind]=new AbortController()
    previous.abort()
    if(typeof window!=="undefined")window.dispatchEvent?.(new Event("exam:lock-"+kind))
  }
}
if(typeof window!=="undefined" && window.addEventListener){
  window.addEventListener("pagehide",()=>lockOffline())
  window.addEventListener("storage",event=>{
    if(!event.key || ["exam.reader.v1","exam.reader.epoch"].includes(event.key))lockOffline()
    else if(event.key==="exam.reader.clear")lockOffline("course")
    else if(event.key==="exam.offline.binding.v1")lockOffline("pack")
  })
}
