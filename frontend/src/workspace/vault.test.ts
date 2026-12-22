import { afterEach, expect, it, vi } from "vitest"
import { bindPack, forgetPack, ownerKey, packKey, unlockPack } from "./vault.js"

afterEach(()=>vi.unstubAllGlobals())
it("refuses missing identity, wrong password and course; changing owner locks encrypted content and invalidates open writers",async()=>{
  const map = new Map<string,string>()
  vi.stubGlobal("location",{origin:"https://test.invalid"})
  vi.stubGlobal("localStorage",{
    getItem:(key:string)=>map.get(key)??null,
    setItem:(key:string,value:string)=>map.set(key,value),
    removeItem:(key:string)=>map.delete(key),
  })
  const secret = "synthetic offline password"
  const first = (await bindPack("workspace-A/alice"))!
  const a = await unlockPack(secret,first,"course-A")
  a.data.note = {title:"私有标题",markdown:"离线笔记",updated_at:"version",id:"note"}
  await a.save()
  expect(map.get(packKey)).not.toMatch(/私有标题|离线笔记|synthetic|alice/)
  await expect(unlockPack(secret+"wrong",first,"course-A")).rejects.toThrow()
  await expect(unlockPack(secret,first,"course-B")).rejects.toThrow(/原课程/)
  const copy = await unlockPack(secret,first,"course-A")
  await copy.save()
  await expect(a.save()).rejects.toThrow(/变化/)
  const before=map.get(packKey)
  await expect(bindPack("workspace-B/alice")).rejects.toThrow(/归属/)
  expect(map.get(packKey)).toBe(before)
  await expect(unlockPack(secret,map.get(ownerKey)!,"course-A")).rejects.toThrow(/锁定/)
  await expect(copy.save()).rejects.toThrow(/变化/)
  await expect(bindPack("workspace-A/bob")).rejects.toThrow(/归属/)
  expect(await bindPack("workspace-A/alice")).toBe(first)
  const gate=new AbortController()
  const live=await unlockPack(secret,first,"course-A",gate.signal)
  expect(live.key.extractable).toBe(false)
  const resumed=await unlockPack(live.key,first,"course-A",gate.signal)
  expect(resumed.data.note?.markdown).toBe("离线笔记")
  const late=resumed.save()
  gate.abort()
  await expect(late).rejects.toThrow()
  expect(map.get(packKey)).toBe(before)
  forgetPack()
  expect(map.has(ownerKey)).toBe(false)
  await expect(unlockPack(secret,"","course-A")).rejects.toThrow()
})

it("preserves a legacy pending note for password recovery without claiming it for a new workspace",async()=>{
  const map=new Map<string,string>()
  vi.stubGlobal("location",{origin:"https://test.invalid"})
  vi.stubGlobal("localStorage",{
    getItem:(key:string)=>map.get(key)??null,
    setItem:(key:string,value:string)=>map.set(key,value),
  })
  const old="unscoped/"+crypto.randomUUID()
  map.set(ownerKey,old)
  const password="legacy offline password"
  const pack=await unlockPack(password,old,"A")
  pack.data.note={id:"1",title:"旧笔记",markdown:"未同步",dirty:true,updated_at:"time"}
  await pack.save()
  const saved=map.get(packKey)
  await expect(bindPack("new-workspace")).rejects.toThrow(/保留原包/)
  expect(map.get(ownerKey)).toBe("locked:"+old)
  const recovered=await unlockPack(password,map.get(ownerKey)!,"A")
  expect(recovered.data.note).toEqual(pack.data.note)
  expect(map.get(packKey)).toBe(saved)
})
