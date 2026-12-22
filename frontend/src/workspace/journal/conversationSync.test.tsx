// @vitest-environment jsdom
import {act} from "react"
import {createRoot} from "react-dom/client"
import {expect,test,vi} from "vitest"
import {useConversationRead} from "./conversationSync"

const user=vi.hoisted(()=>({name:"synthetic",account_id:"account",workspace_id:"one"}))
vi.mock("../../cloud/client",()=>({account:()=>user,serverBaseUrl:"http://127.0.0.1"}))

test("late reads cannot cross workspace, course, thread, generation or a pending write",()=>{
  const env=globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}
  const previous=env.IS_REACT_ACT_ENVIRONMENT
  env.IS_REACT_ACT_ENVIRONMENT=true
  const root=createRoot(document.createElement("div"))
  const reads:Array<()=>boolean>=[]
  function Harness({course,id,version,busy}:{course:string,id:string,version:number,busy:boolean}){
    useConversationRead(course,id,version,0,busy,(_signal,current)=>reads.push(current))
    return null
  }
  const render=(course:string,id:string,version:number,busy=false)=>{
    act(()=>root.render(<Harness course={course} id={id} version={version} busy={busy}/>))
  }
  try{
    render("A","a",0)
    render("B","a",0)
    render("A","a",0)
    render("A","b",0)
    render("A","b",1)
    expect(reads.map(valid=>valid())).toEqual([false,false,false,false,true])
    render("A","b",1,true)
    render("A","b",2,true)
    expect(reads).toHaveLength(5)
    expect(reads.some(valid=>valid())).toBe(false)
    render("A","b",2)
    expect(reads).toHaveLength(6)
    expect(reads[5]()).toBe(true)
    user.workspace_id="two"
    expect(reads[5]()).toBe(false)
    render("A","b",3)
    user.account_id="other"
    expect(reads[6]()).toBe(false)
  }finally{
    act(()=>root.unmount())
    env.IS_REACT_ACT_ENVIRONMENT=previous
  }
})
