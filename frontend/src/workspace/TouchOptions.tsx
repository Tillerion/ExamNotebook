import {useState,type ReactNode} from "react"
import {ChatSheet} from "./journal/ChatSheet"
import {useTouchWorkspace} from "./ReaderBar"

export function ActionPanel({label,children,dismiss}:{label:string,children:ReactNode,dismiss:()=>void}){
  const touch=useTouchWorkspace()
  return touch?<ChatSheet className="fusion-create touch-options" aria-label={label} dismiss={dismiss}>
    <header><strong>{label}</strong><button type="button" onClick={dismiss}>关闭</button></header>
    {children}
  </ChatSheet>:<>{children}</>
}

export function ChoiceRows({label,options,value,onChange,icon}:{icon?:(key:string)=>ReactNode,label:string,options:string[][],value:string,onChange:(value:string)=>void}){
  return <div role="group" className="choice-rows" aria-label={label}>
    {options.map(([key,text])=><button type="button" key={key} aria-pressed={key===value}
      onClick={()=>onChange(key)}>{icon?.(key)}<span className="choice-label">{text}</span><span aria-hidden>{key===value?"✓":""}</span></button>)}
  </div>
}

export function TouchChoice(props:Parameters<typeof ChoiceRows>[0]){
  const [open,setOpen]=useState(false)
  return <>
    <button type="button" className="choice-trigger" aria-label={props.label} aria-haspopup="dialog" aria-expanded={open}
      onClick={()=>setOpen(true)}>{props.options.find(([key])=>key===props.value)?.[1]||props.label} ›</button>
    {open && <ChatSheet className="fusion-create touch-options" aria-label={props.label} dismiss={()=>setOpen(false)}>
      <header><strong>{props.label}</strong><button type="button" onClick={()=>setOpen(false)}>返回</button></header>
      <ChoiceRows {...props} onChange={key=>{setOpen(false);props.onChange(key)}}/>
    </ChatSheet>}
  </>
}
