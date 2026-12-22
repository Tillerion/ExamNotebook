import {useRef,type TouchEvent,type MouseEvent} from "react"

export function canSwipe(el:Element,x:number,root?:Element,quiz=false){
  if(x<24 || x>innerWidth-24 || el.closest("input,textarea,select,a,canvas,iframe,dialog,[contenteditable=true]"))return false
  if(el.closest("button,svg") && !(quiz && el.closest(".sn-study-option")))return false
  for(let node:Element|null=el;node && node!==root;node=node.parentElement){
    if(node.scrollWidth>node.clientWidth+2 && /scroll|auto/.test(getComputedStyle(node).overflowX))return false
  }
  return !window.getSelection()?.toString().trim()
}

export function usePageSwipe(turn:(delta:number)=>void,quiz=false,enabled=true){
  const start=useRef<React.Touch|null>(null)
  const blocked=useRef(0)
  const target=useRef<HTMLElement|null>(null)
  function reset(){
    start.current=null
    if(target.current){
      target.current.style.transition="translate 160ms ease-out"
      target.current.style.translate=""
      target.current=null
    }
  }
  return {
    onTouchStart(e:TouchEvent){
      reset()
      blocked.current=0
      const t=e.touches[0]
      if(enabled && e.touches.length===1 && canSwipe(e.target as Element,t.clientX,e.currentTarget,quiz))start.current=t
    },
    onTouchMove(e:TouchEvent){
      const a=start.current,b=e.touches[0]
      if(!enabled || !a || e.touches.length!==1 || a.identifier!==b.identifier || window.getSelection()?.toString().trim())return reset()
      const dx=b.clientX-a.clientX, dy=Math.abs(b.clientY-a.clientY)
      if(dy>10 && dy>=Math.abs(dx))return reset()
      if(Math.abs(dx)<Math.max(10,dy*1.7))return
      blocked.current=performance.now()+500
      const doc=quiz && e.currentTarget.querySelector<HTMLElement>(".sn-study-doc")
      if(doc){
        target.current=doc
        doc.style.transition="none"
        doc.style.translate=Math.max(-84,Math.min(84,dx*.65))+"px"
      }
    },
    onClickCapture(e:MouseEvent){
      if(e.detail && performance.now()<blocked.current){e.preventDefault();e.stopPropagation()}
    },
    onTouchCancel:reset,
    onTouchEnd(e:TouchEvent){
      const a=start.current,b=e.changedTouches[0]
      reset()
      if(!enabled || !a || !b || e.touches.length || a.identifier!==b.identifier || window.getSelection()?.toString().trim())return
      const dx=a.clientX-b.clientX
      if(Math.abs(dx)>Math.max(50,Math.abs(a.clientY-b.clientY)*1.7)){
        blocked.current=performance.now()+400
        turn(dx>0?1:-1)
      }
    }
  }
}
