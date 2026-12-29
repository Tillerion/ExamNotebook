import { readerSession } from "./readerSession"
import {useTouchWorkspace} from "./ReaderBar"
import { ChatSheet } from "./journal/ChatSheet"
import {lockOffline,offlineSignal,recall,remember} from "./offlineKeys"
import { useEffect,useRef,useState } from "react"
import { gateway, remote, account, packScope, syncAccount } from "../cloud/client"
import { bindPack, forgetPack, ownerKey, packKey, unlockPack } from "./vault.js"
import { fetchFlashcardDeck, syncQueuedReview, type FlashcardItem } from "./forge/forgeApi"
import { matchesSavedMarkdown } from "./offlineNoteReceipt"
import { getNote, updateNote } from "./journal/api"
import { dispatchNotesUpdated } from "./journal/noteEvents"
import type { Note } from "./journal/types"

type Props = { embedded?:boolean; onBusy?:(value:boolean)=>void; course:string; cards?:FlashcardItem[]; note?:Note; refresh?:()=>void }

// A network-loaded workbench may still open the old worker's editor. Ask the
// active worker directly, never the waiting update. First installs have no controller.
async function verifyEditor() {
  const warning = Error("无法确认离线页版本。请先复制所有离线页未保存的文字，再关闭本应用的所有标签页和窗口。联网重新打开，解锁暂存包，核对并补回文字后再同步。请勿清除缓存或暂存包。")
  try {
    const registration = await navigator.serviceWorker.getRegistration()
    const worker = registration?.active
    if (!worker) throw warning
    const check = () => {
      const controller = navigator.serviceWorker.controller
      if (registration.active !== worker || (controller && controller !== worker)) throw warning
    }
    check()
    const {port1,port2} = new MessageChannel()
    let timer: number | undefined
    try {
      await new Promise<void>((resolve,reject) => {
        timer = window.setTimeout(() => reject(warning), 1500)
        port1.onmessage = e => e.data === "copy-unsaved-v1" ? resolve() : reject(warning)
        worker.postMessage("exam:offline-editor",[port2])
      })
    } finally {
      window.clearTimeout(timer)
      port1.close()
      port2.close()
    }
    check()
    return check
  } catch { throw warning }
}

export function OfflinePack({course,cards,note,refresh,embedded,onBusy}:Props) {
  const touch=useTouchWorkspace()
  const [managing,setManaging]=useState(false)
  const [message,setMessage] = useState("")
  const [busy,setBusy] = useState(false)
  const [pending,setPending]=useState<number>()
  const field=useRef<HTMLInputElement>(null)
  const session=readerSession()
  useEffect(()=>{
    let revision=0
    function inspect(){
      const request=++revision
      setPending(undefined)
      try{
        const binding=localStorage.getItem(ownerKey)
        if(!binding || !localStorage.getItem(packKey))return
        const key=recall("pack",packScope()+"/"+binding)
        if(!key)return
        const signal=offlineSignal("pack")
        void unlockPack(key,binding,course,signal).then(({data})=>{
          if(request===revision && !signal.aborted)setPending(data.cards.filter(c=>c.rating).length+Number(!!data.note?.dirty))
        }).catch(()=>{})
      }catch{ /* A locked workspace cannot report pending changes. */ }
    }
    const changed=(event:StorageEvent)=>{if(!event.key || event.key===packKey || event.key===ownerKey)inspect()}
    inspect()
    window.addEventListener("storage",changed)
    const lock=()=>{if(field.current)field.current.value="";setMessage("");inspect()}
    window.addEventListener("exam:lock-pack",lock)
    window.addEventListener("exam:pack-updated",inspect)
    return ()=>{
      revision++
      window.removeEventListener("storage",changed)
      window.removeEventListener("exam:lock-pack",lock)
      window.removeEventListener("exam:pack-updated",inspect)
    }
  },[course,session])
  if ((!cards && !note || remote) && !session) return null
  if (!window.isSecureContext || !navigator.locks || !navigator.serviceWorker ||
      (remote ? !gateway || account()?.profile !== "personal" : !["localhost","127.0.0.1"].includes(location.hostname))) return null

  async function run(action:"save"|"sync"|"clear"|"unlock", input:HTMLInputElement) {
    if (busy) return
    const password = input.value
    input.value = ""
    const gate=offlineSignal("pack")
    const signal=session ? AbortSignal.any([gate,session.controller.signal]) : gate
    setBusy(true)
    onBusy?.(true)
    setMessage("")
    try {
      const checkEditor = await verifyEditor()
      signal.throwIfAborted()
      if (remote) await syncAccount()
      await navigator.locks.request(packKey,{signal},async()=>{
        checkEditor()
        const scope=packScope()
        const stored=localStorage.getItem(ownerKey)
        if(action==="clear" && stored?.startsWith("locked:") && !stored.includes("/v2-")){
          if(confirm("旧包归属不明，请先在离线页取回内容。清除后未同步的评分和笔记修改将永久丢失，确认清除？")){
            signal.throwIfAborted()
            forgetPack()
            lockOffline("pack")
            setMessage("已清除旧暂存包")
          }
          return
        }
        const binding=await bindPack(scope,signal)
        signal.throwIfAborted()
        if(!binding || scope!==packScope())throw Error("无法核对工作区")
        if (action === "clear") {
          if (confirm("清除本机暂存包？未同步的评分和笔记修改将永久丢失。电脑原资料和整课只读缓存不受影响。")) {
            signal.throwIfAborted()
            forgetPack()
            lockOffline("pack")
            setMessage("已清除")
          }
          return
        }
        const existing=localStorage.getItem(packKey)
        if(!existing && action!=="save")throw Error("本设备没有已保存的暂存包")
        const owner=scope+"/"+binding
        const {data,save,check,key}=await unlockPack(password || recall("pack",owner) || "",binding,course,signal)
        check()
        if(existing)remember("pack",owner,key,signal)
        if(action==="unlock"){setMessage("本页已解锁");return}
        if (action === "save") {
          if (cards) {
            if (data.cards.some(c=>c.rating)) throw Error("请先同步已有评分")
            data.cards = cards.slice(0,30).map(({id,front,back,updated_at,notebook_id})=>{
              if (notebook_id !== course || !updated_at) throw Error("卡片归属或版本异常")
              return {id,front,back,updated_at}
            })
          }
          if (note) {
            if (data.note?.dirty) throw Error("请先同步已有笔记")
            if (note.notebook_id !== course || !note.updated_at) throw Error("笔记归属或版本异常")
            const {id,title,markdown,updated_at} = note
            data.note = {id,title,markdown,updated_at}
          }
          await save()
          remember("pack",owner,key,signal)
          setMessage("已加密保存 "+data.cards.length+" 张卡、"+Number(!!data.note)+" 篇笔记。断网时从首页解锁。")
          return
        }
        if (!localStorage.getItem(packKey)) throw Error("本设备没有已保存的暂存包")
        // Old editors could send without an ID and lose the response. Only
        // number operations still at their original version, before any write.
        const pendingErrors:string[] = []
        const offline = {signal,workspace:session?.workspace}
        let assigned = false
        if (data.cards.some(c=>c.rating && !c.request_id)) {
          const deck = await fetchFlashcardDeck(course,offline).catch(()=>null)
          check()
          for (const [index,card] of data.cards.entries()) {
            if (!card.rating || card.request_id) continue
            if (!card.updated_at || !Array.isArray(deck?.cards) || !deck.cards.some(c=>
              c.id===card.id && c.notebook_id===course && c.updated_at===card.updated_at)) {
              pendingErrors.push("第 "+(index+1)+" 张闪卡：旧版评分无法确认是否已提交，请核对电脑端记录。")
              continue
            }
            card.request_id = crypto.randomUUID()
            assigned = true
          }
        }
        if (data.note?.dirty && !data.note.request_id) {
          const note = data.note
          const current = await getNote(course,note.id,signal,session?.workspace).catch(()=>null)
          check()
          if (note.updated_at && current && current.id===note.id && current.notebook_id===course &&
              current.updated_at===note.updated_at) {
            note.request_id = crypto.randomUUID()
            assigned = true
          } else pendingErrors.push("旧版笔记无法确认是否已提交，请核对电脑端正文。")
        }
        checkEditor()
        if (assigned) await save()
        let count = 0
        for (const [index,card] of [...data.cards].entries()) {
          if (!card.rating || !card.request_id) continue
          check()
          const failure = await syncQueuedReview(course,card.id,card.rating,card.updated_at,card.request_id,offline)
          check()
          if (failure) {
            pendingErrors.push("第 "+(index+1)+" 张闪卡："+failure)
            continue
          }
          data.cards = data.cards.filter(c=>c!==card)
          await save()
          count++
          refresh?.()
        }
        if (data.note?.dirty && data.note.request_id) {
          const {id,markdown,updated_at,request_id} = data.note
          check()
          try {
            const result = await updateNote(course,id,{markdown,expected_updated_at:updated_at,request_id},signal,session?.workspace)
            check()
            if (result.id!==id || result.notebook_id!==course || typeof result.updated_at!=="string" ||
                !result.updated_at.trim() || result.updated_at===updated_at ||
                !matchesSavedMarkdown(course,markdown,result.markdown,result.attachment_rewrites))
              throw Error("无法核对笔记回执")
            data.note.markdown = result.markdown
            data.note.updated_at = result.updated_at
            data.note.dirty = false
            delete data.note.request_id
            await save()
            count++
            dispatchNotesUpdated(course)
          } catch (error) {
            check()
            pendingErrors.push("笔记："+(error instanceof TypeError ? "未收到保存确认，请重试。" :
              error instanceof Error ? error.message : "未能确认保存。"))
          }
        }
        setMessage("已同步 "+count+" 项"+(pendingErrors.length
          ? "。另有 "+pendingErrors.length+" 项已停止同步，本地更改已保留，请核对。"+pendingErrors.join(" ") : ""))
      })
    } catch (e) {
      setMessage("已停止，未确认的更改请核对后重试。"+(e instanceof Error && !(e instanceof DOMException) ? e.message : "请检查离线口令或存储空间。忘记口令可清除本机暂存包并重设。"))
    } finally { setBusy(false); onBusy?.(false); window.dispatchEvent(new Event("exam:pack-updated")) }
  }

  const controls=<>
    <p>{pending===undefined ? "解锁后查看待同步条数" : "待同步 "+pending+" 条"}</p>
    <form onSubmit={event=>event.preventDefault()}>
      <input ref={field} type="password" autoComplete="off" aria-label="独立离线口令" placeholder={pending===undefined?"暂存包独立口令 · 至少 12 字符":"本页已解锁，无需再输入"}/>
      {(["save","unlock","sync","clear"] as const).map((action,i)=><button key={action} type="button" className="sn-btn"
        hidden={action==="save" && !cards && !note || action==="unlock" && pending!==undefined}
        disabled={busy || (action==="save" && !!cards && !cards.length)}
        onClick={e=>void run(action,e.currentTarget.form!.querySelector("input")!)}>
        {[cards?"保存待练卡":"保存这篇笔记","解锁暂存包","同步回电脑","清除本机暂存包并重设"][i]}
      </button>)}
      <p role={embedded?undefined:"status"} aria-live="polite">{message}</p>
    </form>
    <a href="/?offline=study" target="_blank" rel="noopener noreferrer">打开暂存包，查看待同步内容</a>
    <details><summary>暂存范围与忘记口令</summary>
      <p>在记忆卡或已保存笔记中添加内容。保留一门课的前 30 张待练卡与一篇笔记。暂存包与整课下载口令独立，仅本页临时解锁。请在私人设备使用，勿用登录密码。忘记口令后可清除本机暂存包，未同步修改会丢失。</p>
    </details>
  </>
  if(embedded)return <section className="sn-offline-pack sn-offline-card"><h3>离线刷卡与记笔记</h3>{controls}</section>
  if(!touch)return <details className="sn-offline-pack"><summary>离线刷卡/记笔记暂存包</summary>{controls}</details>
  return <><details className="sn-offline-pack">
    <summary onClick={e=>{e.preventDefault();setManaging(true)}}>离线刷卡/记笔记暂存包 ›</summary>
    </details>
    {managing && <ChatSheet className="fusion-create touch-options sn-offline-pack" aria-label="离线刷卡/记笔记暂存包" dismiss={()=>{if(!busy)setManaging(false)}}>
    <header>离线刷卡/记笔记暂存包<button disabled={busy} onClick={()=>setManaging(false)}>关闭</button></header>
    {controls}
    </ChatSheet>}</>
}
