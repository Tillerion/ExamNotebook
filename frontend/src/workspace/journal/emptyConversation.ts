import {apiFetch,storage} from "../../cloud/client"
import {listConversations} from "./api"

// Only this browser's positively verified empty threads are eligible. An old
// browser, an unhydrated thread or an unknown session never authorizes a sweep.
const prefix="sn.cleanable:"
export function trackEmpty(nb:string,id:string,empty:boolean){
 try{
   const store=storage("localStorage"),key=prefix+nb+":"+id
   if(empty)store.setItem(key,"1")
   else store.removeItem(key)
 }catch{/* Storage unavailable: fail closed. */}
}
export function holdConversation(id:string){
 let release!:()=>void
 const held=new Promise<void>(resolve=>{release=resolve})
 void navigator.locks?.request(prefix+id,{mode:"shared"},()=>held).catch(()=>{})
 return release
}
export async function sweepEmpty(nb:string,open:Set<string>,signal:AbortSignal):Promise<string[]>{
 const store=storage("localStorage"),drafts=storage("sessionStorage")
 const key=prefix+nb+":"
 if(!Array.from({length:store.length},(_,i)=>store.key(i)).some(k=>k?.startsWith(key)))return []
 const rows=await listConversations(nb,signal)
 if(signal.aborted)return []
 const locks=await navigator.locks?.query()
 if(signal.aborted||!locks)return []
 for(const lock of locks.held??[])if(lock.name?.startsWith(prefix))open=new Set([...open,lock.name.slice(prefix.length)])
 const candidates=Object.fromEntries(rows.filter(row=>{
   const suffix=nb+":"+row.id
   return row.notebook_id===nb&&!row.message_count&&!open.has(row.id)&&store.getItem(key+row.id)==="1"
     &&!drafts.getItem("sn.draft:"+suffix)&&!drafts.getItem("sn.pending:"+suffix)
 }).slice(0,100).map(row=>[row.id,row.updated_at]))
 if(!Object.keys(candidates).length)return []
 const res=await apiFetch("/api/v1/conversations/cleanup-empty",{method:"POST",signal,
   headers:{"Content-Type":"application/json","X-ExamNotebook-Action":"workspace"},
   body:JSON.stringify({notebook_id:nb,candidates,exclude_ids:[...open]})})
 if(!res.ok)return []
 const ids:string[]=(await res.json()).deleted_ids??[]
 ids.forEach(id=>store.removeItem(key+id))
 return ids
}