import {useState} from "react"
export const commands={
 search:["搜索课程","Ctrl+K"],chat:["新建对话","Alt+N"],input:["聚焦输入框","Alt+L"],settings:["打开设置","Ctrl+,"],
 sources:["来源","Alt+1"],threads:["对话","Alt+2"],notes:["笔记","Alt+3"],book:["教材","Alt+4"],forge:["Forge","Alt+5"],
 theme:["切换明暗","Alt+Shift+D"],focus:["专注阅读","Alt+Shift+F"],exit:["退出专注","Escape"],help:["使用指南","F1"]
}
export type Action=keyof typeof commands
export type Keys=Partial<Record<Action,string>>
export const actions=Object.keys(commands) as Action[]
export function chord(e:KeyboardEvent){
 const key=e.code.startsWith("Key")?e.code.slice(3):e.code.startsWith("Digit")?e.code.slice(5):e.key
 return [e.ctrlKey||e.metaKey?"Ctrl":"",e.altKey?"Alt":"",e.shiftKey?"Shift":"",key].filter(Boolean).join("+")
}
export function validKey(key:string){
 return /^(Escape|F1|Alt\+(Shift\+)?[0-9A-Z]|Ctrl\+(K|,|Shift\+[AFHKLMOSUXY]))$/.test(key)&&key!=="Alt+D"
}
export function Shortcuts({saved,save}:{saved:Keys,save:(keys:Keys)=>void}){
 const [record,set]=useState<Action>()
 const [draft,edit]=useState(saved)
 const [error,warn]=useState("")
 function change(next:Keys){
   edit(next);set(undefined);warn("")
   if(new Set(actions.map(a=>next[a]||commands[a][1])).size===actions.length)save(next)
   else warn("组合键冲突，解决后自动保存")
 }
 return <div className="sn-keys sn-setting-page">
 <div className="sn-keys-head"><small role={error?"alert":"status"}>{error||"点击组合键录入，支持 Alt 加字母或数字，可加 Shift。"}</small><button type="button" className="sn-btn" onClick={()=>change({})}>全部恢复默认</button></div>
 {actions.map(a=>{
   const key=draft[a]||commands[a][1]
   const conflict=actions.some(b=>a!==b&&(draft[b]||commands[b][1])===key)
   return <div key={a} className="sn-keys-row"><span className="sn-keys-label">{commands[a][0]}</span>
   <button type="button" className="sn-btn sn-keycap-btn" aria-invalid={conflict} aria-label={"录制"+commands[a][0]} onClick={()=>set(a)} onBlur={()=>set(undefined)}
   onKeyDown={e=>{
    if(record!==a||e.key==="Tab")return
    e.stopPropagation();e.preventDefault()
    if(e.nativeEvent.isComposing||["Shift","Alt","Control","Meta"].includes(e.key))return
    const k=chord(e.nativeEvent)
    if(!validKey(k)){warn("该组合不可用，请换用 Alt 加数字或字母");return}
    change({...draft,[a]:k})
   }}>{record===a?"请按键…":key}</button>
   <button type="button" className="sn-btn sn-btn-ghost" onClick={()=>{const next={...draft};delete next[a];change(next)}}>恢复默认</button></div>
 })}
 </div>
}