import {useLayoutEffect,useState,type RefObject} from "react"

// Only a vertical finger movement accompanied by actual list travel counts.
// Restoration, follow-tail, zoom and horizontal pans do not drive the header.
export function useChatHeader(root:RefObject<HTMLElement|null>, thread:string|null){
  const [hidden,setHidden]=useState(false)
  useLayoutEffect(()=>{
    setHidden(false)
    const host=root.current
    if(!thread || !host)return
    const portrait=matchMedia("(orientation: portrait)")
    let finger:{list:Element,x:number,y:number,top:number}|undefined
    let travel=0
    const stop=()=>{finger=undefined}
    const show=()=>{stop();travel=0;setHidden(false)}
    const start=(event:TouchEvent)=>{
      stop()
      const target=event.target
      if(!portrait.matches || event.touches.length!==1 || !(target instanceof Element) ||
        host.hasAttribute("data-keyboard-open") || target.closest("dialog, input, textarea, [role=slider]"))return
      const list=target.closest(".sn-journal-messages-wrap")
      if(!list || list.closest<HTMLElement>("[data-conversation-id]")?.dataset.conversationId!==thread)return
      const {clientX:x,clientY:y}=event.touches[0]
      finger={list,x,y,top:list.scrollTop}
    }
    const move=(event:TouchEvent)=>{
      if(!finger || event.touches.length!==1)return stop()
      const {list,x,y,top}=finger
      const dx=x-event.touches[0].clientX, dy=y-event.touches[0].clientY
      if(Math.abs(dx)>8 && Math.abs(dx)>Math.abs(dy))return stop()
      const delta=list.scrollTop-top
      if(Math.abs(dy)<6 || dy*delta<=0 || Math.abs(dx)>Math.abs(dy)*.8)return
      finger={list,x:x-dx,y:y-dy,top:list.scrollTop}
      travel=(travel*delta<0?0:travel)+Math.sign(delta)*Math.min(Math.abs(dy),Math.abs(delta))
      if(travel<=-32 || list.scrollTop<=2)show()
      else if(travel>=58 && list.scrollTop>60 && list.scrollHeight-list.clientHeight-list.scrollTop>70){
        travel=0
        setHidden(true)
      }
    }
    const activate=(event:Event)=>{
      if(event.target instanceof Element && event.target.closest(".sn-journal-composer,.sn-scroll-bottom-btn,.sn-show-header"))show()
    }
    host.addEventListener("touchstart",start,{passive:true})
    host.addEventListener("touchmove",move,{passive:true})
    host.addEventListener("touchend",stop)
    host.addEventListener("touchcancel",stop)
    host.addEventListener("focusin",activate)
    host.addEventListener("click",activate,true)
    portrait.addEventListener("change",show)
    return ()=>{
      host.removeEventListener("touchstart",start)
      host.removeEventListener("touchmove",move)
      host.removeEventListener("touchend",stop)
      host.removeEventListener("touchcancel",stop)
      host.removeEventListener("focusin",activate)
      host.removeEventListener("click",activate,true)
      portrait.removeEventListener("change",show)
    }
  },[root,thread])
  return !!thread && hidden
}
