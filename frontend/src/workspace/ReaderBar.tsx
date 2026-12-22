import {createPortal} from "react-dom"
import {ChatSheet} from "./journal/ChatSheet"
import type {ReactNode} from "react"
import {TouchChoice} from "./TouchOptions"
import { ArrowLeft, Ellipsis, Maximize2, Minimize2 } from "lucide-react"
import { createContext, useContext, useEffect, useState } from "react"

export const TouchWorkspace = createContext(false)
export const useTouchWorkspace = () => useContext(TouchWorkspace)

export function useReaderBar(key:string) {
  const [primary,setPrimary]=useState<HTMLSpanElement|null>(null)
  const [tools,setTools]=useState(false)
  const [modify,setModify]=useState(false)
  useEffect(()=>{if(!tools)setModify(false)},[tools])
  const [hidden,setHidden]=useState(false)
  useEffect(()=>{setTools(false);setHidden(false)},[key])
  useEffect(()=>{
    if (!key || tools) return
    let userScroll=0
    const intent=(event:Event)=>{
      // Panning an enlarged slide can emit a horizontal scroll event while
      // its scrollTop still reflects the pinch anchor, not a reading swipe.
      const panning=event.target instanceof Element &&
        event.target.closest("[data-document-scale]:not([data-document-scale='1'])")
      userScroll=panning || ("touches" in event && (event as TouchEvent).touches.length!==1)?0:performance.now()+550
    }
    document.addEventListener("wheel",intent,true)
    document.addEventListener("touchmove",intent,true)
    const last=new WeakMap<Element,number>()
    function scroll(event:Event) {
      if(performance.now()>userScroll)return
      const el=event.target
      if (!(el instanceof HTMLElement) || !el.closest(".sn-pane-main") ||
        el.closest("dialog,textarea,pre,.sn-mindmap-menu,.sn-forge-view:has(.sn-plan-form),.sn-studio-tab-scroll:has(.sn-plan-form)") || el.clientHeight<180) return
      const previous=last.get(el)??0
      if(!el.closest(".sn-forge-paper-sheet,.sn-book-paper-stage,.sn-reader-canvas-stage,.sn-study-body,.sn-forge-body,.fusion-pdf-text"))return
      if(Math.abs(el.scrollTop-previous)<20 && el.scrollTop>5)return
      last.set(el,el.scrollTop)
      setHidden(el.scrollTop>48 && el.scrollTop>previous)
    }
    document.addEventListener("scroll",scroll,true)
    return ()=>{
      document.removeEventListener("wheel",intent,true)
      document.removeEventListener("touchmove",intent,true)
      document.removeEventListener("scroll",scroll,true)
    }
  },[key,tools])
  return {tools,setTools,hidden,setHidden,modify,setModify,primary,setPrimary}
}

export function ReaderBar({bar,title,back,filter,kind}:{
  bar:ReturnType<typeof useReaderBar>,title:string,back:()=>void,filter:boolean,kind?:string|null
}) {
  const {tools,setTools,hidden,setHidden}=bar
  if(hidden)return <button className="reader-reveal" aria-label="显示阅读栏" onClick={()=>setHidden(false)}><Minimize2 size={17}/></button>
  return <div className="reader-bar">
    <button aria-label="返回列表" onClick={()=>bar.modify?bar.setModify(false):tools?setTools(false):back()}><ArrowLeft size={20}/></button>
    <strong>{title}</strong>
    {filter && <span className="reader-primary" ref={bar.setPrimary}/>}
    {!tools && <button aria-label="沉浸阅读" onClick={()=>setHidden(true)}><Maximize2 size={17}/></button>}
    <button aria-expanded={tools} aria-label="阅读工具" onClick={()=>setTools(!tools)}>
      {tools?"完成":filter?"筛选":<Ellipsis size={22}/>}
    </button>
  </div>
}

type Group="read"|"manage"|"new"|"edit"
const Host=createContext<HTMLElement|null|false>(false)
const Primary=createContext<HTMLElement|null|false>(false)

export function ReaderPrimary({children}:{children:ReactNode}){
  const target=useContext(Primary)
  if(target===false)return <>{children}</>
  return target?createPortal(children,target):null
}

// Keep controls bound to their original reader state. Only the command rows
// move to the dialog, never the canvas, editor, player or scrolling pane.
export function ReaderSlot({group,children}:{group:Group,children:ReactNode}){
  const host=useContext(Host)
  if(host===false)return <>{children}</>
  const target=host?.querySelector('[data-group="'+group+'"]')
  return target?createPortal(children,target):null
}

export function ReaderDeck({bar,kind,children}:{bar:ReturnType<typeof useReaderBar>|null,kind:string,children:ReactNode}){
  const [host,mount]=useState<HTMLDivElement|null>(null)
  const tools=!!bar?.tools
  const setTools=bar?.setTools??(()=>{})
  const [links,setLinks]=useState<HTMLElement[]>([])
  useEffect(()=>{
    if(!tools || !kind || !["exam-paper","report"].includes(kind)){setLinks([]);return}
    const content=Array.from(document.querySelectorAll<HTMLElement>(".sn-forge-paper-sheet")).find(el=>el.getClientRects().length)
    const targets=content?.querySelectorAll<HTMLElement>("h1,h2,h3,.sn-exam-writing-question,.sn-exam-answer-item")
    setLinks(Array.from(targets??[]))
  },[tools,kind])
  // React events follow portal ownership, so observe the physical command surface.
  useEffect(()=>{
    if(!host)return
    const closeAfterAction=(event:MouseEvent)=>{
        const button=(event.target as Element).closest("button")
        if(button?.matches('[data-testid=mindmap-export-svg-btn],[data-testid=mindmap-export-png-btn],[data-group=new] button,.sn-ppt-mini-thumb,[data-testid=ppt-fullscreen],[data-testid=exam-view-pdf-btn],[data-testid=exam-view-sheet-btn],.sn-book-chrome-btn:not([aria-expanded]),[data-testid=book-toc-toggle-btn],[data-testid=flashcard-tab-manage],.sn-forge-pill,[data-testid=html-fullscreen-btn]') ||
          (kind==="quiz" && button?.textContent==="错题本")){
          // Let the portal's React listener commit the selected command first.
          window.setTimeout(()=>{if(host.isConnected)setTools(false)},0)
        }
    }
    host.addEventListener("click",closeAfterAction)
    return ()=>host.removeEventListener("click",closeAfterAction)
  },[host,kind,setTools])
  return <Host.Provider value={bar?host:false}>
    <Primary.Provider value={bar?bar.primary:false}>{children}</Primary.Provider>
    {bar && tools && <ChatSheet className="fusion-create touch-options reader-actions" aria-label="阅读操作"
      dismiss={()=>bar.modify?bar.setModify(false):setTools(false)}>
      <header><strong>{bar.modify?"修改内容":"阅读操作"}</strong>
        <button onClick={()=>bar.modify?bar.setModify(false):setTools(false)}>{bar.modify?"工具":"完成"}</button>
      </header>
      <div ref={mount} data-edit={bar.modify}>
        <section data-group="read" aria-label="阅读">
    {tools && links.length>0 && <TouchChoice label="阅读目录" value=""
      options={links.map((node,i)=>[String(i),(node.matches(".sn-exam-answer-item")?"答案 ":"")+(node.textContent?.trim().slice(0,36)||String(i+1))])}
      onChange={value=>{
        const el=links[Number(value)]
        setTools(false)
        requestAnimationFrame(()=>el?.scrollIntoView({block:"start"}))
      }}/>}
        </section>
        <section data-group="manage" aria-label="管理与导出">
    {tools && kind && ["exam-paper","report","mindmap","slides","interactive-html"].includes(kind) &&
      <button aria-pressed={bar.modify} onClick={()=>bar.setModify(!bar.modify)}>{"修改"}</button>}
        </section>
        <section data-group="new" aria-label="新建"/>
        <section data-group="edit" aria-label="修改"/>
      </div>
    </ChatSheet>}
  </Host.Provider>
}

export function ReaderDelete({title,remove,children}:{title:string,remove:()=>void,children:(request:()=>void)=>ReactNode}){
  const touch=useTouchWorkspace()
  const [open,setOpen]=useState(false)
  return <>
    {children(touch?()=>setOpen(true):remove)}
    {open && <ChatSheet className="fusion-create touch-options" aria-label="确认删除" dismiss={()=>setOpen(false)}>
      <header><strong>确认删除</strong></header>
      <p>确定删除《{title}》？删除后无法撤销。</p>
      <button onClick={()=>setOpen(false)}>取消</button>
      <button className="is-danger" onClick={()=>{setOpen(false);remove()}}>确认删除</button>
    </ChatSheet>}
  </>
}

export function ReaderSubpage({label,children}:{label:string,children:ReactNode}){
  const host=useContext(Host)
  const [open,setOpen]=useState(false)
  if(!host)return <>{children}</>
  return <>
    <button type="button" className="reader-subpage" onClick={()=>setOpen(true)}>{label}</button>
    {open && <ChatSheet className="fusion-create touch-options" aria-label={label} dismiss={()=>setOpen(false)}>
      <header><strong>{label}</strong><button type="button" onClick={()=>setOpen(false)}>返回</button></header>
      {children}
    </ChatSheet>}
  </>
}
