import {useLayoutEffect, useRef, useState, type ReactNode} from "react"

// Inline block tools stay statically attached above their table/chart/diagram/code
// block and scroll naturally with content. No dynamic bottom-bar dock is mounted on scroll.
export function WideTools({children, always=false, className=""}:{
  children: ReactNode
  always?: boolean
  className?: string
}) {
  const rail = useRef<HTMLDivElement>(null)
  const [edges, setEdges] = useState(0)
  const [tall,setTall]=useState(false)
  const visible=always || !!edges || tall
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
  return <div ref={rail} className={"sn-wide-tools "+className} hidden={!visible}>
    {children}
    {!!edges && <span className="sn-wide-edges" data-edges={edges}
      aria-label={["","左侧还有内容","右侧还有内容","两侧还有内容"][edges]}>
      {["","←","→","↔"][edges]}
    </span>}
  </div>
}
