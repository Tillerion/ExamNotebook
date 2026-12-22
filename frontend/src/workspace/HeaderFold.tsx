import {useLayoutEffect, useRef, useState} from "react"
import {ChevronsDown, ChevronsUp} from "lucide-react"

const surfaces = {
  notes: [".sn-notes-panel", ".sn-journal-rail-header,.sn-journal-list-wrap,.sn-journal-toolbar,.note-tools"],
  mistakes: ['[data-testid="forge-mistakes-view"]', ".sn-forge-header,.sn-collection-nav,.sn-mistake-filterbar"],
  library: [".sn-forge-library", ".sn-forge-header,.sn-collection-nav"],
  profile: [".sn-lp-shell", ".sn-lp-header,.sn-lp-tabs"],
  pdf: [".sn-reader-toolbar", ".sn-reader-file-meta,.sn-reader-toolbar-group"],
  map: [".sn-forge-view", ".sn-forge-header,.sn-mindmap-toolbar"],
  book: [".sn-book-running-bar", ".sn-book-running-left,.sn-book-running-right"],
}

// Measure line boxes, not an assumed toolbar height. A button with an icon and
// a label on the same line counts once; wrapped labels contribute both lines.
function countRows(groups: HTMLElement[], button: HTMLElement) {
  const rows: Array<{top:number;bottom:number}> = []
  const range=document.createRange()
  for(const group of groups){
    const clip=group.getBoundingClientRect()
    if(!clip.height) continue
    for(const el of group.querySelectorAll("button, summary, input, select, h2, p, a, .sn-journal-status, .sn-collection-count, .sn-book-running-crumb")){
      if(el===button || el.closest('[role="menu"],[role="dialog"],dialog,.sn-mistake-filter-options')) continue
      range.selectNodeContents(el)
      const rects=el.textContent?.trim() && !el.matches("select") ? Array.from(range.getClientRects()) : []
      for(const rect of rects.length ? rects : [el.getBoundingClientRect()]){
        const mid=(rect.top+rect.bottom)/2
        if(!rect.height || mid<clip.top || mid>clip.bottom) continue
        if(!rows.some(row=>mid>=row.top && mid<=row.bottom)) rows.push(rect)
        if(rows.length>3) return rows.length
      }
    }
  }
  return rows.length
}

export function HeaderFold({surface}:{surface:keyof typeof surfaces}){
  const ref=useRef<HTMLButtonElement>(null)
  const [folded,setFolded]=useState(false)
  useLayoutEffect(()=>{
    const button=ref.current!
    const [selector,parts]=surfaces[surface]
    const root=button.closest<HTMLElement>(selector)
    if(!root || typeof ResizeObserver==="undefined"){button.hidden=true;return}
    let frame=0
    const schedule=()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(measure)}
    const resize=new ResizeObserver(schedule)
    const observed=new Set<Element>()
    const measure=()=>{
      if(!root.clientWidth) {button.hidden=true;return}
      const groups=Array.from(root.querySelectorAll<HTMLElement>(parts))
      for(const el of [root,...groups]) if(!observed.has(el)){resize.observe(el);observed.add(el)}
      for(const el of observed) if(!root.contains(el)){resize.unobserve(el);observed.delete(el)}
      // Restore expanded geometry synchronously, without cloning live controls.
      root.removeAttribute("data-folded")
      button.style.position="absolute"
      const rail=root.querySelector(".sn-journal-rail")
      const stacked=!rail || rail.getBoundingClientRect().width>=root.getBoundingClientRect().width*.9
      const available=stacked && countRows(groups,button)>3
      button.style.position=""
      if(!available && button===document.activeElement){
        root.querySelector<HTMLElement>("button:not(.header-fold):enabled,input:enabled")?.focus({preventScroll:true})
      }
      button.hidden=!available
      if(available && folded) root.dataset.folded=surface
      if(!available && folded) setFolded(false)
    }
    const changes=new MutationObserver(records=>{
      if(records.some(record=>!button.contains(record.target) &&
        (record.target===root || (record.target as Element).parentElement?.closest(parts)))) schedule()
    })
    changes.observe(root,{childList:true,subtree:true,characterData:true})
    document.fonts?.addEventListener("loadingdone",schedule)
    window.addEventListener("resize",schedule)
    resize.observe(root)
    observed.add(root)
    measure()
    return ()=>{
      changes.disconnect()
      resize.disconnect()
      window.removeEventListener("resize",schedule)
      document.fonts?.removeEventListener("loadingdone",schedule)
      cancelAnimationFrame(frame)
      root.removeAttribute("data-folded")
    }
  },[surface,folded])
  const name=folded?"展开顶部工具":"收起顶部工具"
  return <button ref={ref} type="button" className="header-fold" aria-expanded={!folded}
    title={name} aria-label={name} onClick={e=>{e.currentTarget.focus();setFolded(!folded)}}>
    {folded?<ChevronsDown size={16}/>:<ChevronsUp size={16}/>}
  </button>
}
