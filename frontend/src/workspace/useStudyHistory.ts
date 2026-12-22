import { useEffect, useRef } from "react"

type Route = {
  course:string
  pane:string
  rail:string
  tab?:string
  layer:string
}

// Keep only a transient sequence in browser history. Neither drafts nor
// workspace identifiers should appear in the URL or persisted history state.
export function useStudyHistory(enabled:boolean, route:Route, restore:(target:Route)=>void) {
  const current = useRef({route,restore})
  current.current = {route,restore}
  useEffect(()=>{
    if (!enabled || !route.course) return
    const key = Date.now().toString(36)
    const routes = new Map<number,Route>()
    let sequence = 0
    let navigating = false
    let previous = ""
    let interacted = false
    const mark = ()=>{ interacted=true }
    const overlay = ()=>Array.from(document.querySelectorAll<HTMLElement>(
      ".sn-choice-list:popover-open,dialog[open],.sn-v4-mermaid-lightbox,.sn-v4-widget.is-fullscreen,.sn-html-view.is-fullscreen,.sn-ppt-view.is-fullscreen,.sn-forge-mindmap-canvas[data-interact],.sn-composer-popover"
    )).filter(node=>node.getClientRects().length)
    const record = ()=>{
      if (navigating) return
      const state = current.current.route
      const signature = JSON.stringify([state.pane,state.rail,state.tab,state.layer,overlay().length,document.querySelector("dialog[open] [data-study-layer]")?.getAttribute("data-study-layer")])
      if (signature===previous) return
      const push = !!previous && interacted
      previous = signature
      if (push) {
        sequence++
        routes.delete(sequence-100)
      }
      routes.set(sequence,state)
      history[push?"pushState":"replaceState"]({...history.state,study:key,step:sequence},"")
      interacted=false
    }
    const back = (event:PopStateEvent)=>{
      if (event.state?.study!==key) return
      const target=routes.get(event.state.step)
      if (!target || target.course!==current.current.route.course) return
      navigating=true
      sequence=event.state.step
      const top=overlay().at(-1)
      if(top?.matches(".sn-choice-list:popover-open"))top.hidePopover()
      else if (top instanceof HTMLDialogElement) {
        if (top.dispatchEvent(new Event("cancel",{cancelable:true}))) top.close()
      } else if (top) {
        document.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true}))
      } else current.current.restore(target)
      requestAnimationFrame(()=>{
        navigating=false
        interacted=false
        previous=""
        record()
      })
    }
    const observer=new MutationObserver(changes=>{
      // Ignore streamed text and ordinary content changes.
      if (changes.some(change=>change.type==="attributes" ||
        [...Array.from(change.addedNodes),...Array.from(change.removedNodes)].some(n=>
          n instanceof HTMLElement && n.matches("[data-study-layer],dialog,.sn-v4-mermaid-lightbox,.sn-composer-popover")))) record()
    })
    observer.observe(document.body,{subtree:true,childList:true,attributes:true,
      attributeFilter:["open","data-interact","data-study-layer","data-mobile-pane","data-rail-tab","data-active-study"]})
    document.addEventListener("pointerdown",mark,true)
    document.addEventListener("click",record)
    document.addEventListener("keydown",mark,true)
    window.addEventListener("popstate",back)
    record()
    return ()=>{
      observer.disconnect()
      document.removeEventListener("pointerdown",mark,true)
      document.removeEventListener("click",record)
      document.removeEventListener("keydown",mark,true)
      window.removeEventListener("popstate",back)
    }
  },[enabled,route.course])
}
