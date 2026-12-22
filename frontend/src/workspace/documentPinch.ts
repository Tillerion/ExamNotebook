// Also embedded into the offline reader. No React or network imports.
type NativePinch = {
  begin:(x:number,y:number)=>{scale:number,min:number,max:number}
  commit:(scale:number,x:number,y:number)=>void
}
export function attachDocumentPinch(stage:HTMLElement, native?:NativePinch) {
  const events=new AbortController()
  const {signal}=events
  let scale=1,frame=0,previous:HTMLElement|undefined
  let active:ReturnType<typeof begin>|undefined
  const point=(a:Touch,b:Touch)=>({x:(a.clientX+b.clientX)/2,y:(a.clientY+b.clientY)/2,
    distance:Math.max(1,Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY))})
  function begin(layer:HTMLElement,a:Touch,b:Touch){
    const p=point(a,b)
    const rect=layer.getBoundingClientRect()
    const base=native?.begin(p.x,p.y)??{scale,min:1,max:4}
    // Geometry is sampled only here and once after the final layout.
    const start=native?1:scale
    const u=(p.x-rect.left)/start,v=(p.y-rect.top)/start
    layer.style.transformOrigin="0 0"
    layer.style.willChange="transform"
    return {layer,p,base,u,v,start,x:p.x,y:p.y,next:base.scale}
  }
  function paint(){
    frame=0
    if(!active)return
    const {layer,x,y,p,u,v,next,base,start}=active
    const z=start*next/base.scale
    layer.style.transform="translate("+ (x-p.x+u*(start-z)) +"px,"+(y-p.y+v*(start-z))+"px) scale("+z+")"
  }
  function settle(){
    if(!active)return
    const {layer,next,x,y,u,v}=active
    active=undefined
    cancelAnimationFrame(frame)
    frame=0
    layer.style.willChange=""
    layer.style.transform=""
    if(native){
      layer.style.transformOrigin=""
      native.commit(next,x,y)
      return
    }
    scale=next
    if(scale!==1)layer.style.transform="scale("+scale+")"
    stage.dataset.documentScale=String(scale)
    const r=layer.getBoundingClientRect()
    stage.scrollBy(r.left+u*scale-x,r.top+v*scale-y)
  }
  stage.dataset.documentPinch=""
  const start=(event:TouchEvent)=>{
    if(event.touches.length!==2){if(event.touches.length>2)settle();return}
    const [a,b]=Array.from(event.touches)
    if(![a,b].every(t=>t.target instanceof Element && t.target.closest("[data-document-pinch]")===stage))return
    if(!native && stage.closest("[data-fusion=desktop]"))return
    const layer=stage.querySelector<HTMLElement>(":scope > [data-document-layer],:scope > .sn-reader-pages-stack,:scope > .sn-reader-image")??stage.firstElementChild
    if(!(layer instanceof HTMLElement) || !layer.offsetWidth)return
    if(previous!==layer)scale=1
    previous=layer
    if(event.cancelable)event.preventDefault()
    active=begin(layer,a,b)
  }
  stage.addEventListener("touchstart",start,{signal,passive:false})
  stage.addEventListener("touchmove",event=>{
    if(!active || event.touches.length!==2)return
    if(event.cancelable)event.preventDefault()
    const {p,base}=active
    const current=point(event.touches[0],event.touches[1])
    active.next=Math.max(base.min,Math.min(base.max,base.scale*current.distance/p.distance))
    active.x=current.x
    active.y=current.y
    if(!frame)frame=requestAnimationFrame(paint)
  },{passive:false,signal})
  stage.addEventListener("touchend",settle,{signal})
  stage.addEventListener("touchcancel",settle,{signal})
  if(!native)stage.addEventListener("dblclick",event=>{
    if(!previous || scale===1 || (event.target as Element).closest("button,a,input,textarea,select"))return
    event.preventDefault()
    const r=previous.getBoundingClientRect()
    active={layer:previous,x:event.clientX,y:event.clientY,u:(event.clientX-r.left)/scale,
      v:(event.clientY-r.top)/scale,next:1,base:{scale,min:1,max:4},start:scale,p:{x:0,y:0,distance:1}}
    settle()
  },{signal})
  return ()=>{
    events.abort()
    cancelAnimationFrame(frame)
    if(previous){previous.style.transform="";previous.style.willChange="";previous.style.transformOrigin=""}
    delete stage.dataset.documentPinch
    delete stage.dataset.documentScale
  }
}

export function documentPinch(stage:HTMLElement|null){
  if(stage)return attachDocumentPinch(stage)
}
