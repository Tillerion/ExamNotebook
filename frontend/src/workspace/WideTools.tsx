import {useLayoutEffect, useRef, useState, type ReactNode} from "react"
import {createPortal} from "react-dom"

// The inline tools always scroll with their block. Only when they leave the
// reader do we offer the same action outside that reader's scrollport.
function useReadingAction(rail:React.RefObject<HTMLDivElement|null>, enabled:boolean){
  const [dock,setDock]=useState<Element|null>(null)
  useLayoutEffect(()=>{
    const tools=rail.current, block=tools?.nextElementSibling
    if(!enabled || !tools || !block || typeof IntersectionObserver==="undefined"){
      setDock(null)
      return
    }
    const thread=tools.closest(".sn-journal-messages-wrap")
    const host=thread?.parentElement ?? tools.closest(".sn-tab-zoom-boundary")
    const target=host?.querySelector(":scope > .sn-reading-actions > .sn-wide-dock, :scope > .sn-wide-dock")
    if(!host || !target)return
    let viewport=tools.parentElement
    while(viewport && viewport!==host && (viewport.matches(".sn-graphic-preview") || !/auto|scroll/.test(getComputedStyle(viewport).overflowY))){
      viewport=viewport.parentElement
    }
    const reader=thread ?? viewport ?? host
    const measure=()=>{
      const top=Math.max(0,reader.getBoundingClientRect().top,host.getBoundingClientRect().top)
      const rect=block.getBoundingClientRect()
      setDock(tools.getBoundingClientRect().top<top-1 && rect.bottom>top+40 ? target : null)
    }
    const observer=new IntersectionObserver(([entry])=>{
      host.removeEventListener("scroll",measure,true)
      if(entry.isIntersecting){
        host.addEventListener("scroll",measure,{capture:true,passive:true})
        measure()
      }else setDock(null)
    })
    observer.observe(block)
    const size=new ResizeObserver(measure)
    size.observe(reader)
    size.observe(block)
    return ()=>{
      observer.disconnect()
      size.disconnect()
      host.removeEventListener("scroll",measure,true)
    }
  },[rail,enabled])
  return dock
}

export function WideTools({children, always=false, className=""}:{
  children: ReactNode
  always?: boolean
  className?: string
}) {
  const rail = useRef<HTMLDivElement>(null)
  const [edges, setEdges] = useState(0)
  const [tall,setTall]=useState(false)
  const visible=always || !!edges || tall
  const dock=useReadingAction(rail,visible)
  useLayoutEffect(() => {
    const box = rail.current?.nextElementSibling
    if (!box) return
    function measure() {
      if (!box?.clientWidth) return
      setTall(box.clientHeight>400)
      const left = Math.abs(box.scrollLeft)
      setEdges((left > 1 ? 1 : 0) | (box.scrollWidth - box.clientWidth - left > 1 ? 2 : 0))
    }
    const size = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null
    size?.observe(box)
    if (box.firstElementChild) size?.observe(box.firstElementChild)
    const content = new MutationObserver(measure)
    content.observe(box, {childList:true, characterData:true, subtree:true})
    box.addEventListener("scroll", measure, {passive:true})
    measure()
    return () => {
      size?.disconnect()
      content.disconnect()
      box.removeEventListener("scroll", measure)
    }
  }, [])
  return <><div ref={rail} className={"sn-wide-tools "+className} hidden={!visible}>
    {children}
    {!!edges && <span className="sn-wide-edges" data-edges={edges}
      aria-label={["","左侧还有内容","右侧还有内容","两侧还有内容"][edges]}>
      {["","←","→","↔"][edges]}
    </span>}
  </div>
    {dock && createPortal(<button type="button" className="sn-btn" onClick={event=>{
      event.currentTarget.focus({preventScroll:true})
      rail.current?.querySelector<HTMLButtonElement>("button")?.click()
    }}>{rail.current?.querySelector("button")?.getAttribute("aria-label") || "完整查看"}</button>,dock)}
  </>
}
