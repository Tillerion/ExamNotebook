import { afterEach, expect, it, vi } from "vitest"

const base="https://cloud.example"
const tokens={access_token:"initial",refresh_token:"rotate",expires_in:300}
const json=(data:unknown,status=200)=>new Response(JSON.stringify(data),{status})
afterEach(()=>{vi.unstubAllGlobals();vi.resetModules()})

async function setup(handle:(path:string,init:RequestInit)=>Promise<Response>|Response, me=()=>({name:"alice",allow_web_search:0}), sessionStorage?:object){
  const reload=vi.fn()
  vi.stubGlobal("location",{origin:base,reload})
  vi.stubGlobal("document",{querySelector:(selector:string)=>selector.includes("exam-gateway") ? {getAttribute:()=>base} : null,body:{replaceChildren:vi.fn()}})
  vi.stubGlobal("window",new EventTarget())
  if(sessionStorage) Object.assign(window,{sessionStorage})
  vi.stubGlobal("fetch",vi.fn(async (url:string,init:RequestInit)=>{
    expect(new URL(url).origin).toBe(base)
    expect(init.redirect).toBe("error")
    expect(init.credentials).toBe("omit")
    const path=new URL(url).pathname
    if(path==="/auth/login")return json(tokens)
    if(path==="/auth/me")return json(me())
    return handle(path,init)
  }))
  const client=await import("./client")
  await client.login("alice","synthetic")
  return {...client,reload}
}

it("pins the gateway, never forwards tokens to supplied URLs",async()=>{
  const c=await setup(()=>json({}))
  expect(c.canSearch()).toBe(false)
  expect(c.storageKey("draft")).toBe('exam:["https://cloud.example","alice"]:draft')
  for (const path of ["//other.example/api/v1/x","https://other.example/api/v1/x","/api/v1/../auth/login","/api/v1/x?token=bad","/api/v1/\\x"]) {
    await expect(c.apiFetch(path)).rejects.toThrow()
  }
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(()=>c.validateBase("http://100.64.1.1")).toThrow()
})
it("shares one preflight refresh at 60 seconds without replaying turns", async()=>{
  const clock = vi.spyOn(Date, "now").mockReturnValue(1_000_000)
  try {
    const calls: string[] = []
    const c = await setup((path, init) => {
      calls.push(path)
      if (path === "/auth/refresh") return json({...tokens, access_token: "new"})
      expect(new Headers(init.headers).get("Authorization")).toBe("Bearer new")
      return json({})
    })
    clock.mockReturnValue(1_240_000)
    const paths = Array.from({length: 5}, (_, i) => `/api/v1/notebooks/n/conversations/${i}/turns`)
    await Promise.all(paths.map(path => c.apiFetch(path, {method: "POST"})))
    expect(calls).toEqual(["/auth/refresh", ...paths])
  } finally {
    clock.mockRestore()
  }
})
it("shares one refresh and retries reads only once", async()=>{
  let count=0
  const c=await setup((path,init)=>{
    if(path==="/auth/refresh"){ count++;return json({...tokens,access_token:"second"}) }
    return json({},new Headers(init.headers).get("Authorization")==="Bearer second"?200:401)
  })
  const results=await Promise.all(Array.from({length:5},()=>c.apiFetch("/api/v1/notebooks")))
  expect(count).toBe(1)
  expect(results.every(r=>r.ok)).toBe(true)
})
it("does not replay writes and clears on final write rejection",async()=>{
  let writes=0
  const c=await setup(path=>{
    if(path.startsWith("/api")) writes++
    return json({},401)
  })
  await expect(c.apiFetch("/api/v1/notebooks",{method:"POST"})).rejects.toThrow()
  expect(writes).toBe(1)
  expect(c.reload).toHaveBeenCalledOnce()
})
it("clears the session when refresh is revoked or the retried read still returns 401",async()=>{
  const c=await setup(path=>path==="/auth/refresh"?json({...tokens,access_token:"second"}):json({},401))
  await expect(c.apiFetch("/api/v1/notebooks")).rejects.toThrow()
  expect(c.reload).toHaveBeenCalledOnce()
})
it("a cancelled download body cannot suppress a revoked refresh or restore either key",async()=>{
  const c=await setup(path=>path==="/auth/refresh"?json({},401):new Response(
    new ReadableStream({cancel(){throw new DOMException("cancelled","AbortError")}}),{status:401}))
  const {offlineSignal,remember,recall}=await import("../workspace/offlineKeys")
  const signal=offlineSignal("course")
  const packSignal=offlineSignal("pack")
  const key=await crypto.subtle.generateKey({name:"AES-GCM",length:256},false,["encrypt"])
  remember("course","owner",key,signal)
  expect(recall("pack","owner")).toBeUndefined()
  remember("pack","owner",key,packSignal)
  expect(recall("course","another")).toBeUndefined()
  await expect(c.apiFetch("/api/v1/notebooks",{signal})).rejects.toThrow()
  expect(signal.aborted).toBe(true)
  expect(recall("course","owner")).toBeUndefined()
  expect(recall("pack","owner")).toBeUndefined()
  expect(()=>remember("pack","owner",key,packSignal)).toThrow()
  expect(c.reload).toHaveBeenCalledOnce()
})
it("clearing a pack leaves a course key and its download active, and vice versa",async()=>{
  const {offlineSignal,remember,recall,lockOffline}=await import("../workspace/offlineKeys")
  const key=await crypto.subtle.generateKey({name:"AES-GCM",length:256},false,["encrypt"])
  for(const [removed,kept] of [["pack","course"],["course","pack"]] as const){
    const signal=offlineSignal(kept)
    remember(kept,"owner",key,signal)
    lockOffline(removed)
    expect(signal.aborted).toBe(false)
    expect(recall(kept,"owner")).toBe(key)
  }
})
it("clears the session on a rejected refresh",async()=>{
  const c=await setup(()=>json({},401))
  await expect(c.apiFetch("/api/v1/notebooks")).rejects.toThrow()
  expect(c.reload).toHaveBeenCalledOnce()
})
it("discards late responses even when transport ignores abort", async()=>{
  let finish!:(res:Response)=>void
  const c=await setup(path=>path==="/auth/logout"?new Response(null,{status:204}):new Promise(resolve=>{finish=resolve}))
  const old=c.apiFetch("/api/v1/notebooks")
  await c.switchTo(base)
  finish(json({}))
  await expect(old).rejects.toMatchObject({name:"AbortError"})
})
it("rejects a late refresh after the session ends",async()=>{
  let finish!:(res:Response)=>void
  let saved!:(res:Response)=>void
  const c=await setup(path=>path==="/auth/refresh"?new Promise(resolve=>{finish=resolve}):path==="/auth/password"?new Promise(resolve=>{saved=resolve}):json({},401))
  const password=c.changePassword("old","synthetic-password")
  const old=c.apiFetch("/api/v1/notebooks")
  await vi.waitFor(()=>expect(finish).toBeTypeOf("function"))
  saved(new Response(null,{status:204}))
  await password
  finish(json(tokens))
  await expect(old).rejects.toThrow()
  expect(c.reload).toHaveBeenCalledOnce()
})

it("checks only pending drafts in the current session namespace", async()=>{
  const c=await setup(()=>json({}))
  const raw:Record<string,unknown>={}
  Object.assign(raw,{
    getItem:(key:string)=>raw[key]??null,
    setItem:(key:string,value:string)=>{raw[key]=value},
  })
  Object.assign(window,{sessionStorage:raw})
  const {hasUnsentDraft}=await import("../workspace/settings/ExistingWorkspace")
  raw["sn.draft:local"]="text"
  raw[c.storageKey("sn.draft:n").replace("alice","bob")]="text"
  const scoped=c.storage("sessionStorage")
  scoped.setItem("sn.draft:n","  ")
  expect(hasUnsentDraft()).toBe(false)
  scoped.setItem("sn.pending:k","text")
  expect(hasUnsentDraft()).toBe(true)
  scoped.setItem("sn.pending:k","")
  scoped.setItem("sn.draft:n","draft")
  expect(hasUnsentDraft()).toBe(true)
})

it("shares only in-flight list reads, isolates cancellation and invalidates across writes",async()=>{
  const path="/api/v1/notebooks/one/notes"
  const pending:Array<(res:Response)=>void>=[]
  const c=await setup((_,init)=>init.method==="PATCH"? json({}):new Promise(resolve=>pending.push(resolve)))
  const control=new AbortController()
  const first=c.apiFetch(path,{signal:control.signal})
  const next=c.apiFetch(path)
  const last=c.apiFetch(path)
  expect(pending).toHaveLength(1)
  control.abort()
  await expect(first).rejects.toMatchObject({name:"AbortError"})
  pending[0](json([1]))
  for (const result of [next,last]) expect(await (await result).json()).toEqual([1])
  const old=c.apiFetch(path)
  await c.apiFetch(path+"/note",{method:"PATCH"})
  const fresh=c.apiFetch(path)
  expect(pending).toHaveLength(3)
  pending[2](json([3]))
  expect(await (await fresh).json()).toEqual([3])
  pending[1](json([2]))
  await expect(old).rejects.toMatchObject({name:"AbortError"})
  const denied=c.apiFetch(path)
  pending[3](json({},403))
  expect((await denied).status).toBe(403)
})

it("drops abandoned list reads and never joins one from a previous login",async()=>{
  const path="/api/v1/notebooks/one/conversations"
  const signals:AbortSignal[]=[]
  const pending:Array<(res:Response)=>void>=[]
  const c=await setup((_,init)=>new Promise(resolve=>{
    signals.push(init.signal!)
    pending.push(resolve)
  }))
  const a=new AbortController(), b=new AbortController()
  const abandoned=[a,b].map(ctrl=>c.apiFetch(path,{signal:ctrl.signal}))
  a.abort()
  expect(signals[0].aborted).toBe(false)
  b.abort()
  expect(signals[0].aborted).toBe(true)
  await Promise.all(abandoned.map(result=>expect(result).rejects.toMatchObject({name:"AbortError"})))
  pending[0](json([]))
  const old=c.apiFetch(path)
  await c.login("alice","synthetic")
  const current=c.apiFetch(path)
  expect(pending).toHaveLength(3)
  pending[1](json(["old"]))
  await expect(old).rejects.toMatchObject({name:"AbortError"})
  pending[2](json(["new"]))
  expect(await (await current).json()).toEqual(["new"])
})

it("rotates only through the gateway cookie path and omits cookies on workspace reads", async () => {
  vi.stubGlobal("location",{origin:base})
  vi.stubGlobal("document",{querySelector:(selector:string)=>selector.includes("exam-cloud") ? {} : null})
  vi.stubGlobal("window",new EventTarget())
  vi.stubGlobal("navigator",{})
  const calls:string[]=[]
  vi.stubGlobal("fetch",vi.fn(async (url:string,init:RequestInit)=>{
    calls.push(url)
    if(url===base+"/api/v1/auth/refresh"){
      expect(init.credentials).toBe("same-origin")
      expect(new Headers(init.headers).get("X-Exam-Session")).toBe("browser")
      expect(init.body).toBe("{}")
      return json({access_token:"temporary",expires_in:300})
    }
    expect(init.credentials).toBe("omit")
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer temporary")
    return json({name:"alice",allow_web_search:0})
  }))
  const client=await import("./client")
  expect(await client.restore()).toBe(true)
  expect(calls).toEqual([base+"/api/v1/auth/refresh",base+"/auth/me"])
})

it("revoking search clears only current account consents",async()=>{
  const me={name:"alice",allow_web_search:1,profile:"personal"}
  const c=await setup(()=>json({}),()=>me)
  const key=c.storageKey("web-always:chat")
  const other=key.replace("alice","bob")
  const data:Record<string,unknown>={[key]:"yes",[other]:"yes",removeItem:(k:string)=>delete data[k]}
  Object.defineProperty(window,"localStorage",{value:data})
  me.allow_web_search=0
  await c.syncAccount()
  expect(c.canSearch()).toBe(false)
  expect(data[key]).toBeUndefined()
  expect(data[other]).toBe("yes")
})

const reviewOwner={account_id:"alice",account_generation:"one",workspace_id:"a".repeat(64)}
const unavailable={account_id:undefined,account_generation:undefined,workspace_id:undefined}
it.each(["reload","direct","incomplete","same","unverified"])("reconciles tab review generations on %s",async mode=>{
  const prefix='exam:'+JSON.stringify([base,"alice"])+':edit:fsrs:'
  const key=(generation:string|null,workspace="a")=>prefix+"v2:"+JSON.stringify(["alice",generation,workspace.repeat(64),"course"])
  const old=key("one"), current=key("two"), otherWorkspace=key("two","b")
  const legacy=prefix+"course"
  const foreign=old.replace('"alice"','"bob"')
  const raw:Record<string,unknown>={[legacy]:"legacy",[foreign]:"foreign",[current]:"current",[otherWorkspace]:"other"}
  if(mode==="unverified") raw[key(null)]="unverified"
  else if(mode!=="same") raw[old]="old"
  if(mode==="direct"){
    delete raw[current]
    delete raw[otherWorkspace]
  }
  const me={name:"alice",profile:"personal",capabilities:["forge"],allow_web_search:0,...reviewOwner,
    account_generation:mode==="direct"?"one":mode==="incomplete"?undefined:"two"}
  const client=await setup(()=>json({}),()=>me,Object.assign(raw,{removeItem:(key:string)=>{delete raw[key]}}))
  if(mode==="direct"){
    raw[current]="current"
    raw[otherWorkspace]="other"
    me.account_generation="two"
    await expect(client.syncAccount()).rejects.toThrow("账号不匹配")
  }
  expect(raw[old]).toBe(mode==="incomplete"?"old":undefined)
  expect(raw[legacy]).toBe(mode==="direct" || mode==="reload"?undefined:"legacy")
  expect(raw[current]).toBe("current")
  expect(raw[otherWorkspace]).toBe("other")
  expect(raw[foreign]).toBe("foreign")
  if(mode==="unverified") expect(raw[key(null)]).toBe("unverified")
})
it.each([
  ["workspace",{workspace_id:"b".repeat(64)},true],
  ["invalid",{workspace_id:"unknown"},true],
  ["missing workspace",{workspace_id:undefined},true],
  ["missing identity",unavailable,true],
  ["generation without account",{...unavailable,account_generation:"two"},true],
  ["restored",reviewOwner,true],
  ["missing generation",{account_generation:undefined},true],
  ["generation",{workspace_id:undefined,account_generation:"two"},false],
  ["account",{...unavailable,name:"bob"},false],
  ["account id",{workspace_id:undefined,account_id:"bob"},false],
  ["logout",null,false],
  ["capabilities",{...unavailable,capabilities:[]},false],
  ["profile",{...unavailable,profile:"shared"},false],
] as const)("parks review queues only without a confirmed identity or access change: %s",async(change,update,keep)=>{
  const me={name:"alice",profile:"personal",capabilities:["forge"],allow_web_search:0,
    ...(change==="restored"?unavailable:reviewOwner)}
  const client=await setup(()=>new Response(null,{status:204}),()=>me)
  const raw:Record<string,unknown>={}
  Object.assign(window,{sessionStorage:Object.assign(raw,{
    setItem:(key:string,value:string)=>{raw[key]=value},
    removeItem:(key:string)=>{delete raw[key]},
  })})
  const key=client.storageKey("edit:fsrs:v2:original")
  const old=client.storageKey("edit:fsrs:legacy")
  raw[key]="pending"
  raw[old]="unknown"
  if(!update) await client.logoutAll()
  else {
    Object.assign(me,update)
    await expect(client.syncAccount()).rejects.toThrow("账号不匹配")
  }
  expect(client.reload).toHaveBeenCalledOnce()
  expect(raw[key]).toBe(keep?"pending":undefined)
  expect(raw[old]).toBe(keep?"unknown":undefined)
})

it("logout and account change lock an unverified legacy pack without destroying it",async()=>{
  const map = new Map<string,string>()
  vi.stubGlobal("localStorage",{
    getItem:(key:string)=>map.get(key)??null,
    removeItem:(key:string)=>map.delete(key),
  })
  map.set("sentinel","keep")
  Object.assign(localStorage,{setItem:(key:string,value:string)=>map.set(key,value)})
  const {ownerKey,packKey} = await import("../workspace/vault.js")
  let name = "alice"
  const c = await setup(()=>new Response(null,{status:204}),()=>({name,allow_web_search:0}))
  map.set(ownerKey,"old")
  map.set(packKey,"encrypted")
  name = "bob"
  await expect(c.syncAccount()).rejects.toThrow("账号不匹配")
  expect(map.get(ownerKey)).toBe("locked:old")
  expect(map.get(packKey)).toBe("encrypted")
  vi.resetModules()
  const next = await setup(()=>new Response(null,{status:204}))
  map.set(ownerKey,"next")
  map.set(packKey,"encrypted")
  await next.switchTo(base)
  expect(map.get(ownerKey)).toBe("locked:next")
  expect(map.get(packKey)).toBe("encrypted")
})

it("allows sandbox locally and in personal cloud (including first-frame meta) while blocking strict", async () => {
  // 1. Gateway personal meta: allowed on first frame before /auth/me resolves
  vi.stubGlobal("location", { origin: base, reload: vi.fn() })
  vi.stubGlobal("document", {
    querySelector: (selector: string) => {
      if (selector.includes("exam-cloud")) return {}
      if (selector.includes("exam-profile")) return { getAttribute: () => "personal" }
      return null
    },
    body: { replaceChildren: vi.fn() },
  })
  vi.stubGlobal("window", new EventTarget())
  const personalClient = await import("./client")
  expect(personalClient.remote).toBe(true)
  expect(personalClient.personalLogin).toBe(true)
  expect(personalClient.isPersonalCloud()).toBe(true)
  expect(personalClient.allowRemoteSandbox()).toBe(true)

  // 2. Gateway strict meta: blocked on first frame
  vi.resetModules()
  vi.stubGlobal("location", { origin: base, reload: vi.fn() })
  vi.stubGlobal("document", {
    querySelector: (selector: string) => {
      if (selector.includes("exam-cloud")) return {}
      if (selector.includes("exam-profile")) return { getAttribute: () => "strict" }
      return null
    },
    body: { replaceChildren: vi.fn() },
  })
  vi.stubGlobal("window", new EventTarget())
  const strictClient = await import("./client")
  expect(strictClient.remote).toBe(true)
  expect(strictClient.personalLogin).toBe(false)
  expect(strictClient.isPersonalCloud()).toBe(false)
  expect(strictClient.allowRemoteSandbox()).toBe(false)

  // 3. Authoritative /auth/me profile controls allowRemoteSandbox after login
  vi.resetModules()
  const authedStrict = await setup(() => json({}), () => ({ name: "alice", allow_web_search: 0, profile: "strict" }))
  expect(authedStrict.isPersonalCloud()).toBe(false)
  expect(authedStrict.allowRemoteSandbox()).toBe(false)

  vi.resetModules()
  const authedPersonal = await setup(() => json({}), () => ({ name: "alice", allow_web_search: 0, profile: "personal" }))
  expect(authedPersonal.isPersonalCloud()).toBe(true)
  expect(authedPersonal.allowRemoteSandbox()).toBe(true)
})
