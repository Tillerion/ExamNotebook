import { useLayoutEffect, useRef, type ComponentPropsWithoutRef } from "react"

// React removes the dialog synchronously. Fade only the surfaces behind the
// controls, without delaying focus restoration or retaining any live content.
function fadeSurface(dialog:HTMLDialogElement){
  if (!dialog.closest("[data-fusion]:not([data-fusion=desktop])") ||
    !dialog.open || !dialog.getClientRects().length ||
    !matchMedia("(prefers-reduced-motion: no-preference)").matches) return
  const box=dialog.getBoundingClientRect()
  const style=getComputedStyle(dialog)
  const shade=document.createElement("div")
  shade.inert=true
  shade.style.cssText="position:fixed;inset:0;z-index:9999;pointer-events:none;overflow:hidden"
  shade.style.backgroundColor=getComputedStyle(dialog,"::backdrop").backgroundColor
  const surface=document.createElement("div")
  Object.assign(surface.style,{position:"absolute",left:box.x+"px",top:box.y+"px",
    width:box.width+"px",height:box.height+"px",borderRadius:style.borderRadius,backgroundColor:style.backgroundColor})
  shade.append(surface)
  document.body.append(shade)
  const fade=shade.animate([{opacity:.65},{opacity:0}],{duration:110,easing:"ease-out"})
  fade.onfinish=fade.oncancel=()=>shade.remove()
}

// Keep the real controls in their thread (including split view and tab zoom).
// The browser top layer escapes clipping and handles focus restoration.
export function ChatSheet({ dismiss, ...props }: ComponentPropsWithoutRef<"dialog"> & { dismiss: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    const detach=bindSheetScroll(dialog)
    const viewport=window.visualViewport
    const size=()=>{
      if(!viewport || Math.abs(viewport.scale-1)>.01)return
      dialog.style.setProperty("--sheet-height",viewport.height+"px")
      dialog.style.setProperty("--sheet-bottom",Math.max(0,innerHeight-viewport.height-viewport.offsetTop)+"px")
    }
    size()
    viewport?.addEventListener("resize",size)
    viewport?.addEventListener("scroll",size)
    return () => {
      viewport?.removeEventListener("resize",size)
      viewport?.removeEventListener("scroll",size)
      detach()
      fadeSurface(dialog)
      dialog.close()
    }
  }, [])
  return <dialog {...props} ref={ref} onCancel={event => { event.stopPropagation(); event.preventDefault(); dismiss() }}
    onKeyDown={event => {
      if(event.key==="Escape" && !event.currentTarget.querySelector(":popover-open")){
        event.stopPropagation()
        event.preventDefault()
        dismiss()
        return
      }
      if (event.key === "Enter" && event.target instanceof HTMLInputElement) event.preventDefault()
    }}
    onClick={event => {
      if (event.target !== event.currentTarget) return
      const rect = event.currentTarget.getBoundingClientRect()
      if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dismiss()
    }}>
      <SheetGrip/>
      {props.children}
    </dialog>
}

export function SheetGrip(){
  const drag=useRef<{id:number,y:number,h:number,dy:number,frame:number}|null>(null)
  const moved=useRef(false)
  function clear(el:HTMLElement){
    if(drag.current)cancelAnimationFrame(drag.current.frame)
    drag.current=null
    el.style.translate=""
  }
  return <button type="button" className="fusion-grip" aria-label="切换抽屉高度"
    onPointerDown={e=>{
      if(drag.current)return
      moved.current=false
      drag.current={id:e.pointerId,y:e.clientY,h:e.currentTarget.parentElement!.offsetHeight,dy:0,frame:0}
      e.currentTarget.setPointerCapture(e.pointerId)
    }}
    onPointerMove={e=>{
      const d=drag.current,host=e.currentTarget.parentElement!
      if(!d || e.pointerId!==d.id)return
      d.dy=Math.max(d.h-innerHeight*.92,e.clientY-d.y)
      if(Math.abs(d.dy)>5)moved.current=true
      if(!d.frame)d.frame=requestAnimationFrame(()=>{host.style.translate="0 "+d.dy+"px";d.frame=0})
    }}
    onLostPointerCapture={e=>{if(drag.current?.id===e.pointerId)clear(e.currentTarget.parentElement!)}}
    onPointerCancel={e=>clear(e.currentTarget.parentElement!)}
    onPointerUp={e=>{
      const d=drag.current,host=e.currentTarget.parentElement!
      if(!d || d.id!==e.pointerId)return
      clear(host)
      if(!moved.current)return
      if(d.dy>d.h*.48 && host instanceof HTMLDialogElement)host.dispatchEvent(new Event("cancel",{cancelable:true}))
      else host.style.height=Math.min(92,Math.max(35,(d.h-d.dy)*100/innerHeight))+"dvh"
    }}
    onClick={e=>{
      const host=e.currentTarget.parentElement!
      if(!e.detail || !moved.current)host.style.height=host.offsetHeight>innerHeight*.65?"45dvh":"90dvh"
    }}/>
}

// Own vertical motion only on long phone sheets. Native scroll cannot hand
// a gesture back after the browser has dispatched pointercancel.
function bindSheetScroll(sheet:HTMLDialogElement){
  let start:Touch|undefined, top=0, distance=0, blockUntil=0
  function reset(){
    start=undefined
    distance=0
    sheet.style.translate=""
  }
  function begin(e:TouchEvent){
    reset()
    blockUntil=0
    const target=e.target as HTMLElement
    if(e.touches.length!==1 || !sheet.closest("[data-fusion=phone]") ||
      target.closest("dialog")!==sheet || sheet.scrollHeight<=sheet.clientHeight+2 ||
      target.closest(".fusion-grip,textarea,input,select,[contenteditable=true],.sn-choice-list") ||
      !window.getSelection()?.isCollapsed)return
    for(let el=target;el!==sheet&&el;el=el.parentElement!){
      if(el.scrollHeight>el.clientHeight+2 && /auto|scroll/.test(getComputedStyle(el).overflowY))return
    }
    top=sheet.scrollTop
    start=e.touches[0]
  }
  function move(e:TouchEvent){
    if(!start)return
    if(e.touches.length!==1 || !e.cancelable)return reset()
    const dy=e.touches[0].clientY-start.clientY
    if(Math.abs(dy)<6 && !distance)return
    if(Math.abs(e.touches[0].clientX-start.clientX)>Math.abs(dy))return reset()
    e.preventDefault()
    blockUntil=performance.now()+350
    sheet.scrollTop=Math.max(0,top-dy)
    distance=Math.max(0,dy-top)
    sheet.style.translate="0 "+distance+"px"
  }
  function end(){
    const close=distance>sheet.offsetHeight*.42
    reset()
    if(close)sheet.dispatchEvent(new Event("cancel",{cancelable:true}))
  }
  const block=(e:MouseEvent)=>{
    if(e.detail&&performance.now()<blockUntil){e.preventDefault();e.stopPropagation()}
  }
  const c=new AbortController(),signal=c.signal
  sheet.addEventListener("touchstart",begin,{signal,passive:true})
  sheet.addEventListener("touchmove",move,{signal,passive:false})
  sheet.addEventListener("touchend",end,{signal})
  sheet.addEventListener("touchcancel",reset,{signal})
  sheet.addEventListener("click",block,{signal,capture:true})
  return ()=>c.abort()
}
