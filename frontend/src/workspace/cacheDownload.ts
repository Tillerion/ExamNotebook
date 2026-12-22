import { destroyAndroidKeystore } from "./androidKeystore"
import { offlineSignal } from "./offlineKeys"
import { apiFetch } from "../cloud/client"
import { project, safeText } from "./readerContent"
import { clearHot } from "./hotStorage"
import { resetHot } from "./readerHot"
import { readerSession, revokeReader, sweep, writer } from "./readerSession"
import { assertBinding, indexAction, readBody, readCatalog, readerHash, readerLock, readerPrefix,
  readerRows, readerSecret, readerText, seal, type CourseIndex, type Resource, type Catalog } from "./readerStore"

declare const __READER_ENGINE__:string

export const MAX_OFFLINE_ITEM_BYTES = 80 * 1024 * 1024
export const DEFAULT_ITEM_IDLE_TIMEOUT_MS = 35_000

export type CacheProgress = {
  done: number
  total: number
  currentTitle?: string
  loadedBytes?: number
  totalBytes?: number | null
}

export type SkippedItem = {
  url: string
  title: string
  reason: "too_large" | "idle_timeout" | "unavailable" | "error"
  sizeBytes?: number
  status?: number
}

export type CacheCourseResult = {
  savedCount: number
  totalCount: number
  skipped: SkippedItem[]
}

export type CacheCourseOptions = {
  maxItemBytes?: number
  idleTimeoutMs?: number
}

const categories:Record<string,string>={
  notes:"已保存笔记","forge/mindmaps":"思维导图","forge/flashcards?snapshot=1":"闪卡",
  "forge/quizzes":"随堂测验","forge/reports":"精讲报告","forge/mistakes":"错题","forge/bookmarks":"收藏",
}
const idPattern=/^[\w-]+$/
const tagPattern=/^(W\/)?"[a-f0-9]{64}"$/
const cacheKey=(path:string)=>new Request(location.origin+"/__study__/"+path,{credentials:"omit",referrerPolicy:"no-referrer"})

class OversizedItemError extends Error {
  sizeBytes: number
  constructor(sizeBytes: number) {
    super("单文件超过离线下载上限")
    this.name = "OversizedItemError"
    this.sizeBytes = sizeBytes
  }
}

class ItemIdleTimeoutError extends Error {
  loadedBytes: number
  constructor(loadedBytes: number) {
    super("单文件下载空闲超时")
    this.name = "ItemIdleTimeoutError"
    this.loadedBytes = loadedBytes
  }
}

class HttpStatusError extends Error {
  status: number
  constructor(status: number) {
    super("读取失败（" + status + "）")
    this.name = "HttpStatusError"
    this.status = status
  }
}

function parseContentLength(res: Response): number | null {
  const raw = res.headers.get("content-length")?.trim()
  if (!raw || !/^\d+$/.test(raw)) return null
  const value = Number(raw)
  return Number.isSafeInteger(value) && value >= 0 ? value : null
}

function withIdleRace<T>(
  promise: Promise<T>,
  idleTimeoutMs: number,
  outerSignal: AbortSignal,
  itemController: AbortController,
  onTimeout: () => void,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let settled = false
    const cleanup = () => {
      if (timer !== undefined) clearTimeout(timer)
      outerSignal.removeEventListener("abort", onOuterAbort)
    }
    const fail = (err: unknown) => {
      if (settled) return
      settled = true
      cleanup()
      reject(err)
    }
    const onOuterAbort = () => {
      itemController.abort(outerSignal.reason)
      fail(outerSignal.reason ?? new DOMException("已取消", "AbortError"))
    }
    if (outerSignal.aborted) {
      onOuterAbort()
      return
    }
    outerSignal.addEventListener("abort", onOuterAbort, { once: true })
    const timer = setTimeout(() => {
      onTimeout()
      const err = new DOMException("单文件下载空闲超时", "TimeoutError")
      itemController.abort(err)
      fail(err)
    }, idleTimeoutMs)
    promise.then(
      value => {
        if (settled) return
        settled = true
        cleanup()
        resolve(value)
      },
      err => fail(err),
    )
  })
}

async function readStreamBytes(
  res: Response,
  outerSignal: AbortSignal,
  itemController: AbortController,
  maxItemBytes: number,
  idleTimeoutMs: number,
  onBytes: (loaded: number, total: number | null) => void,
): Promise<Uint8Array<ArrayBuffer>> {
  const headerLen = parseContentLength(res)
  if (headerLen !== null && headerLen > maxItemBytes) {
    await res.body?.cancel().catch(() => {})
    itemController.abort()
    throw new OversizedItemError(headerLen)
  }

  onBytes(0, headerLen)

  // Fallback for synthetic test mocks whose Response lacks a ReadableStream body.
  if (!res.body || typeof res.body.getReader !== "function") {
    let timedOut = false
    const buf = await withIdleRace(
      res.arrayBuffer(),
      idleTimeoutMs,
      outerSignal,
      itemController,
      () => { timedOut = true },
    ).catch(err => {
      if (timedOut && !outerSignal.aborted) throw new ItemIdleTimeoutError(0)
      throw err
    })
    outerSignal.throwIfAborted()
    if (buf.byteLength > maxItemBytes) throw new OversizedItemError(buf.byteLength)
    onBytes(buf.byteLength, headerLen ?? buf.byteLength)
    return new Uint8Array(buf)
  }

  const reader = res.body.getReader()
  const chunks: Uint8Array<ArrayBuffer>[] = []
  let loaded = 0
  let lastEmitAt = 0
  let lastEmitBytes = 0
  let timedOut = false

  try {
    while (true) {
      outerSignal.throwIfAborted()
      const result = await withIdleRace(
        reader.read(),
        idleTimeoutMs,
        outerSignal,
        itemController,
        () => {
          timedOut = true
          void reader.cancel().catch(() => {})
        },
      )
      if (result.done) break
      const chunk = result.value
      if (!chunk || chunk.byteLength === 0) continue
      loaded += chunk.byteLength
      if (loaded > maxItemBytes) {
        chunks.length = 0
        await reader.cancel().catch(() => {})
        itemController.abort()
        throw new OversizedItemError(loaded)
      }
      chunks.push(chunk)
      const now = Date.now()
      if (loaded - lastEmitBytes >= 65536 || now - lastEmitAt >= 100 || loaded === headerLen) {
        lastEmitAt = now
        lastEmitBytes = loaded
        onBytes(loaded, headerLen)
      }
    }
  } catch (err) {
    chunks.length = 0
    await reader.cancel().catch(() => {})
    if (err instanceof OversizedItemError) throw err
    if (timedOut && !outerSignal.aborted) throw new ItemIdleTimeoutError(loaded)
    throw err
  }

  if (headerLen !== null && loaded !== headerLen) {
    chunks.length = 0
    throw Error("PDF 数据不完整")
  }

  onBytes(loaded, headerLen ?? loaded)

  if (chunks.length === 0) return new Uint8Array(0)
  if (chunks.length === 1) {
    const single = chunks[0]
    chunks.length = 0
    return single
  }

  const combined = new Uint8Array(loaded)
  let offset = 0
  for (const part of chunks) {
    combined.set(part, offset)
    offset += part.byteLength
  }
  chunks.length = 0
  return combined
}

export async function clearCourses(course?:string){
  const session=readerSession()
  if(!session)return
  await navigator.locks.request(writer,()=>navigator.locks.request(readerLock,async()=>{
    assertBinding(session.owner)
    await clearHot(session.owner,course)
    await indexAction(s=>course?s.delete(course):s.clear())
    resetHot(course)
    if(!course)destroyAndroidKeystore()
    try{localStorage.setItem("exam.reader.clear",crypto.randomUUID())}catch{localStorage.removeItem("exam.reader.clear")}
    await sweep(session.owner)
  }))
}

async function engine(cache:Cache,signal:AbortSignal,put:(req:Request,data:ArrayBuffer)=>Promise<void>){
  const key=cacheKey("reader-"+__READER_ENGINE__)
  async function valid(){
    const response=await cache.match(key)
    return response && await readerHash(await response.arrayBuffer())===__READER_ENGINE__
  }
  if(!await valid()){
    const response=await fetch("/assets/reader-"+__READER_ENGINE__+".json",
      {credentials:"omit",referrerPolicy:"no-referrer",cache:"no-store",redirect:"error",signal})
    const data=await response.arrayBuffer()
    if(!response.ok || await readerHash(data)!==__READER_ENGINE__)throw Error("阅读组件校验失败")
    await put(key,data)
    if(!await valid())throw Error("阅读组件保存失败")
  }
  return key.url
}

type Refresh={url:string; show:(data:ArrayBuffer)=>void}
type QueueItem={url:string; title:string; sizeBytes?:number}

export async function cacheCourse(
  course:string,
  title:string,
  password:string|CryptoKey,
  stop:AbortSignal,
  progress:(done:number,total:number,detail?:CacheProgress)=>void,
  refresh?:Refresh,
  auth?:"keystore"|"passphrase",
  options?:CacheCourseOptions,
):Promise<CacheCourseResult|void>{
  const session=readerSession()
  if(!session || !idPattern.test(course) || !globalThis.caches || !globalThis.indexedDB)
    throw Error("浏览器未开放离线存储")
  const {owner,workspace}=session
  const maxItemBytes=options?.maxItemBytes ?? MAX_OFFLINE_ITEM_BYTES
  const idleTimeoutMs=options?.idleTimeoutMs ?? DEFAULT_ITEM_IDLE_TIMEOUT_MS
  const signal=AbortSignal.any([offlineSignal("course"),stop,session.controller.signal,AbortSignal.timeout(1800000)])
  const check=()=>{signal.throwIfAborted();assertBinding(owner)}
  const registration=await navigator.serviceWorker.getRegistration()
  if(registration?.active?.state!=="activated")throw Error("离线组件尚未就绪，请稍后重试")
  const key=typeof password==="string"?await readerSecret(password,owner):password
  const base="/api/v1/notebooks/"+course+"/"

  async function get(url:string,headers:Record<string,string>={},reqSignal:AbortSignal=signal,allowResourceSkip=false){
    check()
    const res=await apiFetch(url?base+url:base.slice(0,-1),{signal:reqSignal,headers:{"x-exam-reader":workspace,...headers}})
    check()
    // 401 session auth failure revokes the offline cache and Android Keystore.
    if(res.status===401){
      await revokeReader(owner)
      throw Error("登录已失效，已锁定缓存")
    }
    if(res.status===403){
      // A per-resource 403 (e.g. uncached Office preview) must NEVER wipe user caches or Keystore.
      if(allowResourceSkip)throw new HttpStatusError(403)
      // Only a true workspace-binding / gateway denial (empty-body 403 from x-exam-reader mismatch
      // or gateway 403) revokes the offline binding; feature-level JSON 403s do not.
      const ct=res.headers.get("content-type")||""
      let bindingDenied=!ct.includes("application/json")
      if(!bindingDenied){
        try{
          const payload=await res.clone().json()
          bindingDenied=payload?.detail?.code==="gateway"
        }catch{
          bindingDenied=true
        }
      }
      if(bindingDenied){
        await revokeReader(owner)
        throw Error("访问被拒绝，已锁定缓存")
      }
      throw new HttpStatusError(403)
    }
    if(res.status!==304 && res.status!==200){
      throw new HttpStatusError(res.status)
    }
    return res
  }

  const write=<T>(fn:()=>Promise<T>)=>navigator.locks.request(readerLock,async()=>{check();return fn()})
  return navigator.locks.request(writer,{signal},async()=>{
    const old=await readerRows(owner)
    const previous=old.find(r=>r.course===course)
    const saved=old.length?await readCatalog(previous||old[0],key):undefined
    if(refresh && (!previous || !saved?.items.some(item=>item.url===refresh.url)))throw Error("缓存已更新")
    await write(()=>sweep(owner))
    const cache=await write(()=>caches.open(readerPrefix+owner))
    const version=crypto.randomUUID()
    const next:CourseIndex={owner,course,version,resources:[],catalog:new ArrayBuffer(0),bytes:0,saved:0,accessed:0,
      ...(auth || previous?.auth ? {auth:auth ?? previous?.auth} : {})}
    const catalog:Catalog=refresh?saved!:{title:safeText(title),items:[]}
    if(refresh && previous){
      next.resources=previous.resources.filter(r=>r.url!==refresh.url)
      next.bytes=next.resources.reduce((n,r)=>n+r.size,0)
      next.engine=previous.engine
      next.engineBytes=previous.engineBytes
    }
    const put=(req:Request,data:ArrayBuffer)=>write(()=>cache.put(req,new Response(data)))
    const skipped:SkippedItem[]=[]
    try{
      const list=async(url:string):Promise<{id:string;notebook_id:string;title:string;kind:string;filename:string;size?:number}[]>=>{
        const rows=await (await get(url)).json()
        if(!Array.isArray(rows) || rows.some(r=>r.notebook_id!==course || typeof r.id!=="string" || !idPattern.test(r.id)))
          throw Error("资源归属异常")
        return rows
      }
      if(!refresh && !title){
        const notebook=await (await get("")).json()
        if(notebook.id!==course || typeof notebook.title!=="string")throw Error("课程归属异常")
        catalog.title=safeText(notebook.title)
      }
      const sources=refresh?[]:await list("sources")
      const conversations=refresh?[]:await list("conversations")
      const items:QueueItem[]=refresh
        ? catalog.items.filter(i=>i.url===refresh.url)
        : Object.entries(categories).map(([url,label])=>({url,title:label}))
      for(const s of sources){
        if(s.kind==="pdf" || s.kind==="presentation" || s.kind==="document" && !/\.epub$/i.test(s.filename)){
          items.push({
            url:"sources/"+s.id+(s.kind==="pdf"?"/file":"/preview"),
            title:safeText(s.filename),
            // Original PDF size matches /file directly; Office /preview PDF size is verified on headers & stream.
            ...(s.kind==="pdf" && typeof s.size==="number" && Number.isFinite(s.size) ? {sizeBytes:s.size} : {}),
          })
        }
      }
      for(const c of conversations)items.push({url:"conversations/"+c.id+"/messages",title:safeText(c.title)})
      const needsEngine=!refresh && items.some(item=>
        item.url.startsWith("sources/") && !(typeof item.sizeBytes==="number" && item.sizeBytes>maxItemBytes)
      )
      if(needsEngine){
        next.engine=await engine(cache,signal,put)
        next.engineBytes=(await (await cache.match(next.engine))!.blob()).size
      }

      for(let idx=0; idx<items.length; idx++){
        const item=items[idx]
        const {url}=item
        const pdf=url.startsWith("sources/")
        const done=refresh?0:idx
        progress(done,items.length,{done,total:items.length,currentTitle:item.title})
        await write(()=>indexAction(s=>s.put({owner,course,done,total:items.length},"pending")))

        // Layer 1 size guard: skip oversized PDF original before issuing a network request.
        if(!refresh && pdf && typeof item.sizeBytes==="number" && item.sizeBytes>maxItemBytes){
          skipped.push({url,title:item.title,reason:"too_large",sizeBytes:item.sizeBytes})
          continue
        }

        let prior=previous?.resources.find(r=>r.url===url)
        let priorByteLength=0
        if(previous && prior){
          try{
            const priorBody=await readBody(previous,prior,key)
            priorByteLength=priorBody.byteLength
            if(refresh)refresh.show(priorBody)
            // Release decrypted buffer immediately before network I/O to cut peak WebView RAM.
          }catch{
            prior=undefined
          }
        }
        check()

        const itemController=new AbortController()
        const itemSignal=AbortSignal.any([signal,itemController.signal])
        let res:Response
        try{
          if(pdf){
            let headerTimedOut=false
            res=await withIdleRace(
              get(url,{"X-ExamNotebook-Preview":"canvas",...(prior?{"If-None-Match":prior.tag}:{})},itemSignal,true),
              idleTimeoutMs,
              signal,
              itemController,
              ()=>{headerTimedOut=true},
            ).catch(err=>{
              if(headerTimedOut && !signal.aborted)throw new ItemIdleTimeoutError(0)
              throw err
            })
          }else{
            res=await get(url,prior?{"If-None-Match":prior.tag}:{},itemSignal,false)
          }
        }catch(err){
          check()
          if(!refresh && pdf){
            if(err instanceof ItemIdleTimeoutError){
              skipped.push({url,title:item.title,reason:"idle_timeout"})
              continue
            }
            if(err instanceof HttpStatusError && (err.status===403 || err.status===404 || err.status===503 || err.status>=500)){
              skipped.push({url,title:item.title,reason:"unavailable",status:err.status})
              continue
            }
          }
          throw err
        }

        const tag=res.headers.get("etag")||""
        if(!tagPattern.test(tag))throw Error("当前服务不支持版本校验")
        let resource:Resource
        let nonEmpty=!pdf
        if(res.status===304){
          if(!prior || prior.tag!==tag)throw Error("版本不匹配")
          if(refresh){
            await write(()=>indexAction(s=>s.put({...previous!,accessed:Date.now()},course)))
            return
          }
          resource=prior
          nonEmpty=pdf || priorByteLength>2
        }else{
          let content:Uint8Array<ArrayBuffer>|undefined
          if(pdf){
            if(!res.headers.get("content-type")?.includes("canvas-stream")){
              await res.body?.cancel().catch(()=>{})
              if(!refresh){
                skipped.push({url,title:item.title,reason:"unavailable"})
                continue
              }
              throw Error("PDF 数据不完整")
            }
            try{
              content=await readStreamBytes(
                res,
                signal,
                itemController,
                maxItemBytes,
                idleTimeoutMs,
                (loadedBytes,totalBytes)=>{
                  progress(done,items.length,{done,total:items.length,currentTitle:item.title,loadedBytes,totalBytes})
                },
              )
            }catch(err){
              check()
              if(!refresh){
                if(err instanceof OversizedItemError){
                  skipped.push({url,title:item.title,reason:"too_large",sizeBytes:err.sizeBytes})
                  continue
                }
                if(err instanceof ItemIdleTimeoutError){
                  skipped.push({url,title:item.title,reason:"idle_timeout",sizeBytes:err.loadedBytes||undefined})
                  continue
                }
              }
              throw err
            }
            const head=new TextDecoder().decode(content.subarray(0,Math.min(1024,content.byteLength)))
            const tail=new TextDecoder().decode(content.subarray(Math.max(0,content.byteLength-2048)))
            if(!head.includes("%PDF-") || !tail.includes("%%EOF")){
              content=undefined
              throw Error("PDF 数据不完整")
            }
            nonEmpty=true
          }else{
            const pages=project(url,await res.json(),course)
            if(url==="forge/mindmaps"){
              const {parseMarkdownOutline}=await import("./forge/simpleMindMapAdapter")
              for(const page of pages)page.map=parseMarkdownOutline(page.text,page.heading)
            }
            content=readerText.encode(JSON.stringify(pages))
            nonEmpty=content.byteLength>2
          }
          const req=cacheKey(owner+"/"+course+"/"+version+"/"+crypto.randomUUID())
          const sealed=await seal(key,owner+"/"+course+"/"+url+"/"+tag,content)
          // Drop plaintext reference before hashing & CacheStorage.put to minimize RAM peak.
          content=undefined
          resource={url,tag,key:req.url,size:sealed.byteLength,digest:await readerHash(sealed)}
          await put(req,sealed)
        }
        if(!refresh && nonEmpty)catalog.items.push({url:item.url,title:item.title})
        next.resources.push(resource)
        next.bytes+=resource.size
      }

      next.catalog=await seal(key,owner+"/"+course+"/"+version,readerText.encode(JSON.stringify(catalog)))
      next.bytes+=next.catalog.byteLength
      for(const item of next.resources){
        if(!refresh || item.url===refresh.url){check();await readBody(next,item,key)}
      }
      await write(async()=>{
        next.accessed=Date.now()
        next.saved=refresh?previous!.saved:next.accessed
        await indexAction(s=>s.put(next,course))
      })
      if(refresh){
        check()
        refresh.show(await readBody(next,next.resources.find(r=>r.url===refresh.url)!,key))
      }
      progress(items.length,items.length,{done:items.length,total:items.length})
      return {savedCount:next.resources.length,totalCount:items.length,skipped}
    } finally {
      await navigator.locks.request(readerLock,async()=>{assertBinding(owner);await sweep(owner)}).catch(()=>{})
    }
  })
}
