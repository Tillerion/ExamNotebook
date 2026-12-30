import { useLayoutEffect, useRef, type ComponentPropsWithoutRef } from "react"
import { prefersReducedMotion } from "../useSwipePager"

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
      if (event.key === "Tab" && event.currentTarget.querySelector(".sn-model-foot") &&
          !event.currentTarget.querySelector(":popover-open")) {
        const stops = [...event.currentTarget.querySelectorAll<HTMLElement>(
          'button, input, select, textarea, summary, a[href], [tabindex]',
        )].filter(el => el.tabIndex >= 0 && !el.matches(":disabled") && el.getClientRects().length && !el.closest("[inert]"))
        const first = stops[0], last = stops[stops.length - 1]
        if (first && last && event.target === (event.shiftKey ? first : last)) {
          event.preventDefault()
          ;(event.shiftKey ? last : first).focus()
        }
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

function springResetSheet(el: HTMLElement, animate: boolean) {
  if (animate && !prefersReducedMotion()) {
    el.style.transition = "translate 180ms cubic-bezier(0.22, 1, 0.36, 1)"
    el.style.translate = ""
    const cleanup = () => {
      el.style.transition = ""
      el.removeEventListener("transitionend", cleanup)
    }
    el.addEventListener("transitionend", cleanup, { once: true })
    window.setTimeout(cleanup, 220)
  } else {
    el.style.transition = ""
    el.style.translate = ""
  }
}

export function SheetGrip(){
  const drag=useRef<{id:number,y:number,h:number,dy:number,lastY:number,lastT:number,vy:number,frame:number}|null>(null)
  const moved=useRef(false)
  function clear(el:HTMLElement, animate=false){
    if(drag.current)cancelAnimationFrame(drag.current.frame)
    drag.current=null
    springResetSheet(el, animate)
  }
  return <button type="button" className="fusion-grip" aria-label="切换抽屉高度"
    onPointerDown={e=>{
      if(drag.current)return
      moved.current=false
      const host=e.currentTarget.parentElement!
      host.style.transition="none"
      drag.current={id:e.pointerId,y:e.clientY,h:host.offsetHeight,dy:0,lastY:e.clientY,lastT:performance.now(),vy:0,frame:0}
      try{e.currentTarget.setPointerCapture(e.pointerId)}catch{}
    }}
    onPointerMove={e=>{
      const d=drag.current,host=e.currentTarget.parentElement!
      if(!d || e.pointerId!==d.id)return
      const now=performance.now()
      const dt=now-d.lastT
      if(dt>=4){
        d.vy=(e.clientY-d.lastY)/dt
        d.lastY=e.clientY
        d.lastT=now
      }
      d.dy=Math.max(d.h-innerHeight*.92,e.clientY-d.y)
      if(Math.abs(d.dy)>5)moved.current=true
      if(!d.frame)d.frame=requestAnimationFrame(()=>{host.style.translate="0 "+d.dy+"px";d.frame=0})
    }}
    onLostPointerCapture={e=>{if(drag.current?.id===e.pointerId)clear(e.currentTarget.parentElement!, true)}}
    onPointerCancel={e=>clear(e.currentTarget.parentElement!, true)}
    onPointerUp={e=>{
      const d=drag.current,host=e.currentTarget.parentElement!
      if(!d || d.id!==e.pointerId)return
      const stale = performance.now() - d.lastT > 85
      const vy = stale ? 0 : d.vy
      const shouldClose = moved.current && (d.dy > d.h * .48 || (vy > 0.5 && d.dy > 48))
      if(!moved.current){
        clear(host, false)
        return
      }
      if(shouldClose && host instanceof HTMLDialogElement){
        clear(host, false)
        host.dispatchEvent(new Event("cancel",{cancelable:true}))
      } else {
        clear(host, true)
        host.style.height=Math.min(92,Math.max(35,(d.h-d.dy)*100/innerHeight))+"dvh"
      }
    }}
    onClick={e=>{
      const host=e.currentTarget.parentElement!
      if(!e.detail || !moved.current)host.style.height=host.offsetHeight>innerHeight*.65?"45dvh":"90dvh"
    }}/>
}

// Own vertical motion only on long phone sheets. Native scroll cannot hand
// a gesture back after the browser has dispatched pointercancel.
function bindSheetScroll(sheet:HTMLDialogElement){
  let start:Touch|undefined, top=0, distance=0, blockUntil=0, lastY=0, lastT=0, vy=0
  function reset(animate=false){
    start=undefined
    distance=0
    vy=0
    springResetSheet(sheet, animate)
  }
  function begin(e:TouchEvent){
    reset(false)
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
    lastY=start.clientY
    lastT=performance.now()
    vy=0
  }
  function move(e:TouchEvent){
    if(!start)return
    if(e.touches.length!==1 || !e.cancelable)return reset(true)
    const curY=e.touches[0].clientY
    const dy=curY-start.clientY
    if(Math.abs(dy)<6 && !distance)return
    if(Math.abs(e.touches[0].clientX-start.clientX)>Math.abs(dy))return reset(true)
    e.preventDefault()
    const now=performance.now()
    const dt=now-lastT
    if(dt>=4){
      vy=(curY-lastY)/dt
      lastY=curY
      lastT=now
    }
    blockUntil=now+350
    sheet.scrollTop=Math.max(0,top-dy)
    distance=Math.max(0,dy-top)
    sheet.style.transition="none"
    sheet.style.translate="0 "+distance+"px"
  }
  function end(){
    const stale=performance.now()-lastT>85
    const close=distance>sheet.offsetHeight*.42 || (!stale && vy>0.5 && distance>48)
    reset(!close && distance>0)
    if(close)sheet.dispatchEvent(new Event("cancel",{cancelable:true}))
  }
  const block=(e:MouseEvent)=>{
    if(e.detail&&performance.now()<blockUntil){e.preventDefault();e.stopPropagation()}
  }
  const c=new AbortController(),signal=c.signal
  sheet.addEventListener("touchstart",begin,{signal,passive:true})
  sheet.addEventListener("touchmove",move,{signal,passive:false})
  sheet.addEventListener("touchend",end,{signal})
  sheet.addEventListener("touchcancel",()=>reset(true),{signal})
  sheet.addEventListener("click",block,{signal,capture:true})
  return ()=>c.abort()
}
