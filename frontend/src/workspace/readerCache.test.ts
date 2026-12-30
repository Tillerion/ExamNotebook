import {afterEach,expect,it,vi} from "vitest"
import {project} from "./readerContent"
import {readerSecret, seal, unseal, readerBinding} from "./readerStore"

afterEach(()=>vi.unstubAllGlobals())

it("projects only reading text and omits signatures, providers, cookies and credentials",()=>{
  const input={notebook_id:"a",title:"笔记",provider:{secret:"no"},api_key:"no",
    markdown:"原文 https://example.test/a?sig=private\nAuthorization: Bearer private\nCookie: private\napi_key=private"}
  const saved=JSON.stringify(project("notes",[input],"a"))
  expect(saved).toContain("原文")
  expect(saved).not.toMatch(/private|provider|secret|Cookie|api_key|https:/)
  expect(()=>project("notes",[input],"b")).toThrow()
  expect(()=>project("providers",[input],"a")).toThrow()
  expect(()=>project("conversations/other/messages",[{conversation_id:"id"}],"a")).toThrow()
})
it("does not store widget bodies, web references or user interface settings",()=>{
  const content_json={parts:[{kind:"markdown",content:"答复"},{kind:"widget",html:"forbidden"}],
    web_citations:[{url:"forbidden"}],provider:"forbidden",usage:{secret:"forbidden"}}
  const pages=project("conversations/id/messages",[{content_json,conversation_id:"id",role:"assistant"}],"a")
  expect(pages).toEqual([{heading:"回答",text:"答复"}])
})
it("rejects missing owner, wrong passphrase and ciphertext moved to a different course",async()=>{
  vi.stubGlobal("location",{origin:"https://fixture.invalid"})
  vi.stubGlobal("localStorage",{getItem:(id:string)=>id===readerBinding?"active":null})
  await expect(readerSecret("test long password","")).rejects.toThrow()
  await expect(readerSecret("short","active")).rejects.toThrow()
  const key=await readerSecret("test long password","active")
  const bytes=new TextEncoder().encode("private").buffer
  const sealed=await seal(key,"active/course-a",bytes)
  expect(await unseal(key,"active/course-a",sealed)).toEqual(bytes)
  await expect(unseal(key,"active/course-b",sealed)).rejects.toThrow()
  await expect(unseal(await readerSecret("test other password","active"),"active/course-a",sealed)).rejects.toThrow()
})

it("revalidates only the matching PDF range and never replays a denied or retired hit",async()=>{
  const session=await import("./readerSession")
  const {hotRead,resetHot}=await import("./readerHot")
  const controller=new AbortController()
  const active=vi.spyOn(session,"readerSession").mockReturnValue({owner:"active",workspace:"w",controller})
  const revoke=vi.spyOn(session,"revokeReader").mockResolvedValue(undefined)
  const path="/api/v1/notebooks/a/sources/one/file"
  const init={headers:{"x-examnotebook-preview":"canvas",range:"bytes=0-3"}}
  const tag='W/"sample"'
  const etag=(request:RequestInit)=>new Headers(request.headers).get("if-none-match")
  let binding="active"
  vi.stubGlobal("localStorage",{getItem:(key:string)=>key===readerBinding?binding:null})
  try{
    await hotRead(path,init,async request=>{
      expect(etag(request)).toBeNull()
      return new Response("%PDF",{status:206,headers:{"content-type":"application/canvas-stream",
        "content-range":"bytes 0-3/12",etag:tag}})
    })
    const hit=await hotRead(path,init,async request=>{
      expect(etag(request)).toBe(tag)
      return new Response(null,{status:304,headers:{etag:tag}})
    })
    expect(hit.status).toBe(206)
    expect(hit.headers.get("content-range")).toBe("bytes 0-3/12")
    expect(await hit.text()).toBe("%PDF")
    await hotRead(path,{headers:{...init.headers,range:"bytes=4-7"}},async request=>{
      expect(etag(request)).toBeNull()
      return new Response(null,{status:503})
    })
    const denied=await hotRead(path,init,async()=>new Response(null,{status:403}))
    expect(denied.status).toBe(403)
    expect(denied.body).toBeNull()
    expect(revoke).toHaveBeenCalledWith("active")
    await expect(hotRead(path,init,async()=>{
      binding="another"
      return new Response(null,{status:304,headers:{etag:tag}})
    })).rejects.toMatchObject({name:"AbortError"})
  }finally{
    resetHot()
    active.mockRestore()
    revoke.mockRestore()
  }
})

it("keeps complex responses out of editors and the persisted hot preview",async()=>{
  const {prepareStudy}=await import("./hotContent")
  const rows=[{notebook_id:"a",title:"笔记",markdown:"内容"}]
  const deck = {cards:[], due_queue:[], daily_new_limit:10, study_day:"2026-12-30", extra_today:20}
  const cached = prepareStudy("forge/flashcards",deck,"a")
  expect(cached.previewOnly).toBe(false)
  expect(JSON.parse(await cached.data.text())).toEqual(deck)
  const plain=prepareStudy("notes",rows,"a")
  expect(plain.previewOnly).toBe(false)
  expect(JSON.parse(await plain.data.text())).toEqual(rows)
  const signed=prepareStudy("notes",[{...rows[0],markdown:"https://example.invalid/a?sig=private"}],"a")
  expect(signed.previewOnly).toBe(true)
  expect(await signed.data.text()).not.toContain("private")
  const rich=prepareStudy("conversations/d/messages",[{
    conversation_id:"d",content_json:{text:"回答",provider:"private"},
    ui_state_json:{secret:"private"},attachments:[{url:"private"}],
  }],"a")
  expect(rich.previewOnly).toBe(true)
  expect(JSON.parse(await rich.data.text())).toEqual([{heading:"回答",text:"回答"}])
  expect(()=>prepareStudy("forge/mistakes/browse",{items:[{notebook_id:"b"}]},"a")).toThrow()
  expect(()=>prepareStudy("notes/d",{...rows[0],id:"other"},"a")).toThrow()
})
