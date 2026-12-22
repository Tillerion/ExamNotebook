import {Children,isValidElement,useState,useRef,useId,useLayoutEffect,type ReactNode,type SelectHTMLAttributes} from "react"
import {ChevronDown,Check} from "lucide-react"
type Item={value:string,label:ReactNode,group?:string,disabled?:boolean,hidden?:boolean}
function flatten(nodes:ReactNode,group?:string):Item[]{
 return Children.toArray(nodes).flatMap(node=>{
   if(!isValidElement<Item&{children:ReactNode}>(node))return []
   const p=node.props
   if(node.type!=="option")return flatten(p.children,node.type==="optgroup"?String(p.label):group)
   return [{...p,group,label:p.children,value:String(p.value??p.children)}]
 })
}
export function Choice({children,value,onChange,disabled,className,title,id,decorate,summary,...props}:SelectHTMLAttributes<HTMLSelectElement>&{summary?:ReactNode,decorate?:(value:string)=>ReactNode}){
 const items=flatten(children)
 const selected=items.find(i=>i.value===String(value))??items[0]
 const list=items.filter(i=>!i.hidden)
 const menu=useRef<HTMLDivElement>(null), trigger=useRef<HTMLButtonElement>(null)
 const uid=useId()
 const [open,show]=useState(false)
 const [cursor,point]=useState(0)
 function close(){menu.current?.hidePopover?.();show(false)}
 function choose(i:Item){
   if(disabled||!i||i.disabled)return
   close();trigger.current?.focus()
   const target={value:i.value}
   onChange?.({target,currentTarget:target} as React.ChangeEvent<HTMLSelectElement>)
 }
 useLayoutEffect(()=>{
   if(!open||disabled){close();return}
   const el=menu.current!,btn=trigger.current!
   el.showPopover()
   el.dataset.studyLayer="choices"
   if(btn.closest("[data-fusion]:not([data-fusion=desktop])"))return
   function place(){
     const r=btn.getBoundingClientRect(),below=innerHeight-r.bottom
     const up=below<250&&r.top>below
     Object.assign(el.style,{width:Math.min(innerWidth-20,Math.max(r.width,decorate?440:260))+"px",
       maxHeight:Math.min(390,(up?r.top:below)-14)+"px"})
     el.style.left=Math.max(10,Math.min(r.left,innerWidth-el.offsetWidth-10))+"px"
     el.style.top=(up?r.top-el.offsetHeight-4:r.bottom+4)+"px"
   }
   place()
   window.addEventListener("resize",place)
   window.addEventListener("scroll",place,true)
   return ()=>{window.removeEventListener("resize",place);window.removeEventListener("scroll",place,true)}
 },[open,disabled])
 useLayoutEffect(()=>{if(open)menu.current?.children[cursor]?.scrollIntoView({block:"nearest"})},[cursor,open])
 const toggle=()=>{if(open)close();else{point(Math.max(0,list.findIndex(i=>i===selected&&!i.disabled)));show(true)}}
 return <>
 <button type="button" ref={trigger} id={id} title={title} disabled={disabled} className={"sn-choice "+(className??"")}
   role="combobox" aria-label={props["aria-label"]} aria-labelledby={props["aria-labelledby"]} data-testid={(props as Record<string,string>)["data-testid"]}
   aria-expanded={open} aria-controls={uid} aria-activedescendant={open?uid+cursor:undefined}
   onClick={toggle} onBlur={close} onKeyDown={e=>{
     if(e.nativeEvent.isComposing)return
     if(e.key==="Escape"&&open){e.stopPropagation();e.preventDefault();close();return}
     if(!["Enter"," ","ArrowDown","ArrowUp","Home","End"].includes(e.key))return
     e.preventDefault();e.stopPropagation()
     if(!open)return toggle()
     if(e.key==="Enter"||e.key===" ")return choose(list[cursor])
     const step=["End","ArrowUp"].includes(e.key)?-1:1
     let i=e.key==="Home"?-1:e.key==="End"?list.length:cursor
     do{i+=step}while(list[i]?.disabled)
     if(list[i])point(i)
   }}>{selected&&decorate?.(selected.value)}<span className="sn-choice-text">{summary??selected?.label}</span><ChevronDown size={14}/></button>
 <div ref={menu} popover="auto" id={uid} role="listbox" className="sn-choice-list" onToggle={e=>{
     const visible=e.currentTarget.matches(":popover-open")
     if(!visible)delete e.currentTarget.dataset.studyLayer
     show(visible)
   }}
   onMouseDown={e=>e.preventDefault()} onClick={e=>{e.stopPropagation();e.preventDefault()}}>
   {list.map((item,i)=><div role="option" key={i} id={uid+i} aria-disabled={item.disabled} aria-selected={item===selected}
     data-current={i===cursor} onClick={()=>choose(item)}>
     {item.group!==list[i-1]?.group&&<small>{item.group}</small>}
     {decorate?.(item.value)}<span className="sn-choice-text">{item.label}</span>{item===selected&&<Check size={15}/>}
   </div>)}
 </div></>
}
