import {WideTools} from "./WideTools"
import {cloneElement,useState,type ReactElement,type ReactNode} from "react"
import {Maximize2,Minus,Plus,X} from "lucide-react"
import {ChatSheet} from "./journal/ChatSheet"
import {usePlotPinch} from "./journal/v4/usePlotPinch"

// Keep the inline scroller mounted so closing the viewer restores its position.
export function WideViewer({name,children}:{name:string,children:ReactNode}){
  const [open,setOpen]=useState(false)
  const [zoom,setZoom]=useState(1)
  const change=(n:number)=>setZoom(Math.min(4,Math.max(.5,Math.round(n*100)/100)))
  const pinch=usePlotPinch(zoom,change)

  return <>
    <button type="button" className="wide-open" aria-label={"全屏查看"+name}
      onClick={e=>{if(!document.activeElement?.closest(".sn-wide-dock"))e.currentTarget.focus({preventScroll:true});setZoom(1);setOpen(true)}}><Maximize2 size={15}/>完整查看</button>
    {open && <ChatSheet className="wide-viewer" aria-label={"查看"+name} dismiss={()=>setOpen(false)}>
      <header>
        <strong>{name}</strong>
        <button type="button" aria-label="缩小" disabled={zoom<=.5} onClick={()=>change(zoom-.25)}><Minus size={18}/></button>
        <button type="button" aria-label="复位" onClick={()=>setZoom(1)}>{Math.round(zoom*100)}%</button>
        <button type="button" aria-label="放大" disabled={zoom>=4} onClick={()=>change(zoom+.25)}><Plus size={18}/></button>
        <button type="button" aria-label="关闭" onClick={()=>setOpen(false)}><X size={18}/></button>
      </header>
      <section {...pinch}><div style={{zoom}}>{children}</div></section>
    </ChatSheet>}
  </>
}

// SVG previews scale to their column. The zoomable copy must not take over
// the original ref used by diagram export.
export function GraphicPreview({children,className=""}:{className?:string,children:ReactElement<{ref?:unknown}>}){
  return <div className={"sn-graphic-preview "+className}>
    <WideTools always>
      <WideViewer name="图示"><div className="sn-graphic-full">{cloneElement(children,{ref:null})}</div></WideViewer>
    </WideTools>
    <div className="sn-graphic-stage">{children}</div>
  </div>
}
