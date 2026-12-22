import {createContext,useCallback,useContext,useLayoutEffect,useMemo,useRef,useState} from "react"
import {account,serverBaseUrl} from "../../cloud/client"

function owner(){
  const user=account()
  return JSON.stringify([serverBaseUrl,user?.account_id,user?.workspace_id,user?.name,user?.profile])
}

export const ConversationSync=createContext({
  refresh:()=>{}, generation:0, listBusy:false, active:new Set<string>(),
})
export const useConversationRefresh=()=>useContext(ConversationSync)

export function useConversationSync(course:string, active:Set<string>, listBusy:boolean){
  const [generation,bump]=useState(0)
  const timer=useRef<number | undefined>(undefined)
  const refresh=useCallback(()=>{
    if(!course || timer.current!==undefined)return
    const identity=owner()
    timer.current=window.setTimeout(()=>{
      timer.current=undefined
      if(identity===owner())bump(n=>n+1)
    },80)
  },[course])

  useLayoutEffect(()=>{
    const visible=()=>{if(document.visibilityState==="visible")refresh()}
    window.addEventListener("focus",refresh)
    window.addEventListener("online",refresh)
    document.addEventListener("visibilitychange",visible)
    return ()=>{
      clearTimeout(timer.current)
      timer.current=undefined
      window.removeEventListener("focus",refresh)
      window.removeEventListener("online",refresh)
      document.removeEventListener("visibilitychange",visible)
    }
  },[refresh])
  return useMemo(()=>({refresh,generation,listBusy,active}),[refresh,generation,listBusy,active])
}

// Every scope change (including A → B → A) invalidates the previous read
// before paint. Writes have their own controllers and are never cancelled here.
export function useConversationRead(course:string, conversation:string, generation:number,
  attempt:number, busy:boolean, run:(signal:AbortSignal,current:()=>boolean)=>void){
  const latest=useRef(run)
  latest.current=run
  const sequence=useRef(0)
  useLayoutEffect(()=>{
    const request=++sequence.current
    if(busy || !course)return
    const identity=owner()
    const controller=new AbortController()
    const current=()=>request===sequence.current && !controller.signal.aborted && identity===owner()
    latest.current(controller.signal,current)
    return ()=>controller.abort()
  },[course,conversation,generation,attempt,busy])
}
