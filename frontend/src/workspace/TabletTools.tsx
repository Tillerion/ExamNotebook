import {useRef,useState} from "react"
import {createPortal} from "react-dom"
import {ArrowUp,ArrowDown,NotebookPen,SlidersHorizontal} from "lucide-react"
import {storage} from "../cloud/client"
import {StudioKindIcon} from "./icons"
import type {StudioItem} from "./studio/studioModel"
import {ChatSheet} from "./journal/ChatSheet"

const labels:Record<string,string>={
  notes:"笔记",mistakes:"错题本",flashcards:"记忆卡",bookmarks:"收藏",analytics:"分析",
  mindmap:"思维导图",quiz:"随堂测验","exam-paper":"模拟试卷",report:"报告",
  "study-book":"精讲教材",slides:"幻灯片",audio:"音频","interactive-html":"互动网页",
}
const initial=["notes","mistakes","flashcards","bookmarks","analytics"]
const key="fusion.tablet.tools.v1"

function readTools():string[]{
  try {
    const ids=JSON.parse(storage("localStorage").getItem(key)??"null")
    if(Array.isArray(ids))return [...new Set<string>(ids.filter(id=>typeof id==="string" && Object.hasOwn(labels,id)))]
  }catch { /* Storage may be disabled. */ }
  return initial
}

export function TabletTools({items,notes,open,enabled}:{
  items:readonly StudioItem[],notes:()=>void,open:(item:StudioItem)=>void,enabled:boolean
}){
  const [tools,setTools]=useState(readTools)
  const [draft,edit]=useState<string[]|null>(null)
  const [error,setError]=useState(false)
  const button=useRef<HTMLButtonElement>(null)
  const workspace=button.current?.closest(".sn-workspace")
  function move(index:number,delta:number){
    if(!draft)return
    const next=draft.slice()
    next.splice(index+delta,0,...next.splice(index,1))
    edit(next)
  }
  function save(){
    if(!draft)return
    try {
      storage("localStorage").setItem(key,JSON.stringify(draft))
      setTools(draft)
      edit(null)
    }catch {setError(true)}
  }
  return <>
    {tools.map(id=>{
      const item=items.find(entry=>entry.id===id)
      return <button key={id} data-rail-tool={id} title={labels[id]} disabled={id!=="notes" && (!item || !enabled)}
        onClick={()=>id==="notes"?notes():item && open(item)}>
        {id==="notes"?<NotebookPen/>:item && <StudioKindIcon kind={item.iconKind}/>}{labels[id]}
      </button>
    })}
    <button ref={button} aria-label="自定义侧栏" title="自定义侧栏" onClick={()=>{setError(false);edit(tools)}}><SlidersHorizontal/></button>
    {draft && workspace && createPortal(<ChatSheet dismiss={()=>edit(null)} className="fusion-create touch-options rail-editor" aria-label="自定义侧栏">
      <header><strong>自定义侧栏</strong><button onClick={()=>edit(null)}>取消</button><button onClick={save}>保存</button></header>
      {error && <p role="alert">侧栏未能保存，请检查浏览器存储后重试。</p>}
      {[...draft,...Object.keys(labels).filter(id=>!draft.includes(id))].map((id,i)=>{
        const checked=i<draft.length
        return <section key={id}>
          <label><input type="checkbox" checked={checked} onChange={()=>edit(checked?draft.filter(t=>t!==id):[...draft,id])}/>{labels[id]}</label>
          {checked && <>
            <button aria-label={"上移"+labels[id]} disabled={!i} onClick={()=>move(i,-1)}><ArrowUp size={18}/></button>
            <button aria-label={"下移"+labels[id]} disabled={i===draft.length-1} onClick={()=>move(i,1)}><ArrowDown size={18}/></button>
          </>}
        </section>
      })}
      <button onClick={()=>edit(initial)}>恢复默认</button>
    </ChatSheet>,workspace)}
  </>
}
