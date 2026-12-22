import {useRef,type TouchEvent} from "react"

// Single fingers still pan native scroll containers. Keep two-finger zoom local.
export function usePlotPinch(scale:number,change:(value:number)=>void){
  const start=useRef(0)
  const distance=(e:TouchEvent)=>{
    const [a,b]=Array.from(e.touches)
    return Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY)
  }
  return {
    onTouchStart(e:TouchEvent){start.current=e.touches.length===2?distance(e)/scale:0},
    onTouchMove(e:TouchEvent){if(start.current && e.touches.length===2)change(distance(e)/start.current)},
    onTouchCancel(){start.current=0},
    onTouchEnd(){start.current=0}
  }
}
