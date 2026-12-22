import { useEffect, useRef, useState } from "react"
import { Download, Lock, ShieldAlert } from "lucide-react"
import { requestAndroidBindCode } from "../cloud/client"
import {
  androidKeystoreErrorCode,
  openAndroidOfflineReader,
  unlockAndroidCourseKey,
  useAndroidKeystore,
} from "./androidKeystore"
import {
  cacheCourse,
  clearCourses,
  type CacheProgress,
  type SkippedItem,
} from "./cacheDownload"
import { hotRows } from "./hotStorage"
import { ChatSheet } from "./journal/ChatSheet"
import { lockOffline, offlineSignal, recall, remember } from "./offlineKeys"
import { OfflinePack } from "./OfflinePack"
import { QuickRead, type Unlocked } from "./QuickRead"
import { readerSession } from "./readerSession"
import { readCatalog, readerRows, readerSecret, type CourseIndex } from "./readerStore"

function size(bytes:number){
  return bytes<1048576 ? Math.ceil(bytes/1024)+" KiB" : (bytes/1048576).toFixed(1)+" MiB"
}
function formatMb(bytes:number){
  const mb = bytes / 1048576
  return (mb > 0 && mb < 0.1 ? mb.toFixed(2) : mb.toFixed(1)) + " MB"
}
function skippedReasonText(item:SkippedItem){
  if(item.reason==="too_large")return "超过 80 MB 上限（联网可直接查看）"
  if(item.reason==="idle_timeout")return "下载超时已跳过（联网可重试）"
  if(item.reason==="unavailable")return "预览暂不可用（联网可查看原件）"
  return "下载异常已跳过"
}
function buildSkippedSummary(skipped:SkippedItem[]){
  const tooLarge=skipped.filter(s=>s.reason==="too_large")
  const other=skipped.filter(s=>s.reason!=="too_large")
  const parts:string[]=[]
  if(tooLarge.length>0)parts.push("已跳过 "+tooLarge.length+" 个超过 80 MB 的超大原件（联网可直接查看）")
  if(other.length>0)parts.push("另有 "+other.length+" 项资料预览暂不可用或超时已跳过")
  return parts.join("；")
}
export function CourseCache({course,title}:{course:string;title:string}){
  const [unlocked,unlock]=useState<Unlocked>()
  const [open,setOpen]=useState(false)
  const [rows,setRows]=useState<CourseIndex[]>([])
  const [hot,setHot]=useState<Awaited<ReturnType<typeof hotRows>>>([])
  const [message,setMessage]=useState("")
  const [failed,setFailed]=useState(false)
  const [packBusy,setPackBusy]=useState(false)
  const [busy,setBusy]=useState(false)
  const [count,setCount]=useState([0,0])
  const [progressDetail,setProgressDetail]=useState<CacheProgress|null>(null)
  const [skippedItems,setSkippedItems]=useState<SkippedItem[]>([])
  const input=useRef<HTMLInputElement>(null)
  const job=useRef<AbortController|null>(null)
  const session=readerSession()
  const ks=useAndroidKeystore()
  const current=rows.find(r=>r.course===course)
  const legacyPassphraseRows=rows.some(r=>r.auth!=="keystore")
  const useKeystore=ks.mode==="ready" && !legacyPassphraseRows
  const noLockscreen=ks.mode==="no-lockscreen"
  const shared=Array.from(new Map(rows.map(row=>[row.engine,row.engineBytes??0])).values()).reduce((a,b)=>a+b,0)
  const auto=hot.filter(r=>r.course===course).reduce((n,r)=>n+r.bytes,0)
  const total=hot.reduce((n,r)=>n+r.bytes,0)
  const courses=new Set([...rows,...hot].map(r=>r.course)).size
  const refresh=()=>session && Promise.all([readerRows(session.owner),hotRows(session.owner)])
    .then(([saved,recent])=>{setRows(saved);setHot(recent)}).catch(()=>setMessage("无法访问本地存储。"))
  useEffect(()=>{
    if(open)void refresh()
    setSkippedItems([])
    setProgressDetail(null)
    return ()=>job.current?.abort()
  },[open,course])
  useEffect(()=>{
    const hide=()=>{unlock(undefined);setOpen(false);job.current?.abort()}
    const clear=(event:StorageEvent)=>{if(!event.key || event.key==="exam.reader.clear")hide()}
    const lock=()=>{unlock(undefined);job.current?.abort();if(input.current)input.current.value=""}
    window.addEventListener("exam:lock-course",lock)
    session?.controller.signal.addEventListener("abort",hide)
    window.addEventListener("storage",clear)
    return ()=>{
      window.removeEventListener("exam:lock-course",lock)
      session?.controller.signal.removeEventListener("abort",hide)
      window.removeEventListener("storage",clear)
    }
  },[session])
  if(!session)return null
  const sessionUnlocked=!!recall("course",session.owner)
  function close(){if(!busy && !packBusy){unlock(undefined);setOpen(false)}}

  async function resolveKey(mode:"ensure"|"unlock",password:string,signal:AbortSignal){
    const owner=session!.owner
    const cached=!password ? recall("course",owner) : undefined
    if(cached)return cached
    if(useKeystore){
      return unlockAndroidCourseKey(owner,mode,signal,requestAndroidBindCode)
    }
    return readerSecret(password,owner)
  }

  async function handleKeystoreFailure(error:unknown){
    const code=androidKeystoreErrorCode(error)
    if(code==="KEY_INVALIDATED"){
      await clearCourses(undefined).catch(()=>{})
      lockOffline("course")
      return "手机锁屏凭据已变更，原离线课程缓存已失效并自动清理。请重新点击一键下载（未同步的暂存包不受影响）"
    }
    if(code==="DEVICE_NOT_SECURE"){
      lockOffline("course")
      return "手机未设置系统锁屏保护，已切回手动设置 12 位口令模式"
    }
    if(code==="USER_CANCELED")return "已取消手机锁屏验证"
    if(code==="NO_KEY")return "本机尚未建立锁屏托管密钥，请先重新下载本课"
    if(code==="FORBIDDEN")return "当前模式不支持手机锁屏离线托管"
    if(code==="OWNER_MISMATCH")return "账号或工作区归属不一致，请刷新后重试"
    if(code==="VERIFY_FAILED" || code==="CHALLENGE_EXPIRED")return "身份核验未通过，请确认网络正常后重试"
    return ""
  }

  async function read(){
    if(!current)return
    const password=input.current?.value ?? ""
    if(input.current)input.current.value=""
    setBusy(true)
    try{
      const signal=AbortSignal.any([offlineSignal("course"),session!.controller.signal])
      const secret=await resolveKey("unlock",password,signal)
      const catalog=await readCatalog(current,secret)
      if(readerSession()!==session)return
      remember("course",current.owner,secret,signal)
      unlock({secret,catalog})
      setMessage("")
    }catch(error){
      const ksMsg=useKeystore ? await handleKeystoreFailure(error) : ""
      setMessage(ksMsg || (useKeystore
        ? "无法解锁课程缓存，请重试或清空本机全部离线缓存并重设密钥。"
        : "口令不正确或缓存损坏。忘记口令可在下方清空本机全部离线缓存并重设。"))
    }
    finally{setBusy(false);void refresh()}
  }

  async function run(action:"save"|"clear"|"all"){
    if(busy)return
    const password=input.current?.value ?? ""
    if(action!=="save" && !confirm(action==="all"
      ? (useKeystore
        ? "清空本机所有课程的只读和自动缓存，并重置手机锁屏托管密钥？电脑原资料和暂存包不受影响。"
        : "清空本机所有课程的只读和自动缓存？电脑原资料和暂存包不受影响。下次缓存时设置新口令。")
      : "仅清理本课缓存？其他课程、电脑原资料和暂存包不受影响。"))return
    if(input.current)input.current.value=""
    const controller=job.current=new AbortController()
    setCount([0,0])
    setProgressDetail(null)
    setSkippedItems([])
    setBusy(true)
    setMessage(action==="save" && useKeystore && !sessionUnlocked ? "正在验证身份与手机锁屏…" : "正在核对…")
    setFailed(false)
    try{
      if(action==="save"){
        const signal=AbortSignal.any([offlineSignal("course"),controller.signal,session!.controller.signal])
        const secret=await resolveKey("ensure",password,signal)
        signal.throwIfAborted()
        const result=await cacheCourse(course,title,secret,signal,(n,total,detail)=>{
          setCount([n,total])
          setProgressDetail(detail ?? {done:n,total})
          setMessage("已核对 "+n+" / "+total+" 项")
        },undefined,useKeystore?"keystore":"passphrase")
        remember("course",session!.owner,secret,signal)
        const skipped=result?.skipped ?? []
        setSkippedItems(skipped)
        const baseDone=useKeystore
          ? "已通过手机锁屏保护保存。断网时点「离线阅读」验证锁屏即可打开。"
          : "已加密保存。断网时打开首页，用课程缓存口令解锁。"
        setMessage(skipped.length>0 ? baseDone + " " + buildSkippedSummary(skipped) + "，其余资料可正常离线阅读。" : baseDone)
      }else{
        await clearCourses(action==="all"?undefined:course)
        if(action==="all" || rows.length<=1 && current)lockOffline("course")
        setMessage("已清除。电脑原资料和暂存包不受影响。")
      }
    }catch(error){
      setFailed(true)
      const ksMsg=useKeystore ? await handleKeystoreFailure(error) : ""
      const reason=ksMsg || (controller.signal.aborted?"已取消":error instanceof DOMException && error.name==="QuotaExceededError"?
        "设备空间不足":error instanceof DOMException && error.name==="OperationError"?
        (useKeystore?"锁屏密钥与现有缓存不匹配，请先清空本机全部离线缓存后重试":"请核对课程缓存口令，忘记时可清空本机全部离线缓存并重设"):
        error instanceof Error && !(error instanceof TypeError || error instanceof DOMException)?error.message:"请检查网络和存储权限")
      setMessage(reason+"。"+(current && readerSession() && androidKeystoreErrorCode(error)!=="KEY_INVALIDATED"?"未替换旧版。":""))
    }finally{setBusy(false);setProgressDetail(null);void refresh()}
  }

  return <>
    <button className="sn-home-action" onClick={()=>setOpen(true)}><Download size={16}/>离线下载</button>
    {open && <ChatSheet className={"sn-reader-cache"+(unlocked?" is-reading":"")} aria-label="离线下载" dismiss={close}>
      {unlocked?<QuickRead course={course} unlocked={unlocked} close={()=>{unlock(undefined);lockOffline("course");void refresh()}}/>:<>
      <header><strong>离线下载</strong><button className="sn-btn" disabled={busy||packBusy} onClick={close}>关闭</button></header>
      <p>下载整课后，断网也能读。刷卡和改笔记请单独暂存，联网后再同步回电脑。</p>
      <section className="sn-offline-card">
        <h3>{title} · 整课只读</h3>
        <p>{current?"本课已下载 "+size(current.bytes):"未下载 · 完成后显示体积"} · 自动缓存 {size(auto)}</p>
        {useKeystore && (
          <div className="sn-ks-banner is-ready" role="note">
            <Lock size={16} aria-hidden="true"/>
            <span>{sessionUnlocked
              ? "本页已通过手机锁屏解锁，同次打开无需重复验证。"
              : "已启用手机锁屏保护，无需手编 12 位口令。下载或打开时用指纹、面容或锁屏密码验证即可。"}</span>
          </div>
        )}
        {ks.mode==="ready" && legacyPassphraseRows && (
          <div className="sn-ks-banner is-fallback" role="note">
            <ShieldAlert size={16} aria-hidden="true"/>
            <span>本机已有口令加密的课程缓存。可继续输入原口令，或清空本机全部离线缓存后切回手机锁屏一键下载。</span>
          </div>
        )}
        {noLockscreen && (
          <div className="sn-ks-banner is-fallback" role="note">
            <ShieldAlert size={16} aria-hidden="true"/>
            <span>当前手机未设置系统锁屏（指纹、面容或锁屏密码），无法启用免口令托管。已自动切换为手动设置 12 位离线口令，开启系统锁屏后可随时切回一键离线。</span>
          </div>
        )}
        {!useKeystore && (
          <input type="password" ref={input} disabled={busy} autoComplete="off" aria-label="课程缓存口令"
            placeholder={sessionUnlocked?"本页已解锁，无需再输入":"课程缓存口令 · 至少 12 字符"}/>
        )}
        <div className="sn-download-buttons">
          {busy?<button className="sn-btn" onClick={()=>job.current?.abort()}>取消缓存</button>:
          <button className="sn-btn sn-reader-save" disabled={packBusy}
            data-android-ks-action={useKeystore ? "" : undefined}
            onClick={()=>void run("save")}>
            {failed ? "重试" : useKeystore
              ? (current ? (sessionUnlocked ? "更新缓存" : "锁屏更新缓存") : (sessionUnlocked ? "一键下载本课" : "锁屏一键下载"))
              : (current ? "更新缓存" : "下载本课")}
          </button>}
          {current && !busy && <button className="sn-btn" disabled={packBusy}
            data-android-ks-action={useKeystore ? "" : undefined}
            onClick={()=>void read()}>快速阅读</button>}
          {useKeystore ? (
            <button type="button" className="sn-btn sn-ks-link" disabled={busy||packBusy||!rows.length}
              data-android-ks-action=""
              onClick={()=>{ if(!openAndroidOfflineReader()) setMessage("请先下载课程，再打开离线阅读页。") }}>
              打开离线阅读页
            </button>
          ) : (
            <a href="/?offline=study" target="_blank" rel="noopener noreferrer">打开离线阅读页</a>
          )}
        </div>
        {busy && <div className="sn-download-progress" data-testid="offline-download-progress">
          <progress value={count[1]?count[0]:undefined} max={count[1]||1}/>
          {progressDetail?.currentTitle && (
            <div className="sn-download-progress-meta">
              <span className="sn-download-progress-file">{progressDetail.currentTitle}</span>
              {progressDetail.loadedBytes!=null && (
                <span className="sn-download-progress-bytes">
                  {progressDetail.totalBytes!=null && progressDetail.totalBytes>0
                    ? formatMb(progressDetail.loadedBytes) + " / " + formatMb(progressDetail.totalBytes)
                    : "已下载 " + formatMb(progressDetail.loadedBytes)}
                </span>
              )}
            </div>
          )}
        </div>}
        <p role="status">{message}</p>
        {!busy && skippedItems.length>0 && (
          <div className="sn-offline-skipped" role="note" data-testid="offline-skipped-summary">
            <div className="sn-offline-skipped-head">
              <ShieldAlert size={15} aria-hidden="true"/>
              <strong>以下 {skippedItems.length} 项未纳入本机离线缓存</strong>
            </div>
            <ul>
              {skippedItems.map(item=>(
                <li key={item.url}>
                  <span className="sn-offline-skipped-name">{item.title}</span>
                  <span className="sn-offline-skipped-meta">
                    {item.sizeBytes!=null ? formatMb(item.sizeBytes) + " · " : ""}{skippedReasonText(item)}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
        <p>共 {courses} 门 · {size(rows.reduce((n,r)=>n+r.bytes,shared+total))}{shared>0 && "（含共享阅读组件 "+size(shared)+"）"}</p>
        <div className="sn-download-buttons"><button className="sn-btn" disabled={busy||packBusy||(!current&&!auto)} onClick={()=>void run("clear")}>清理本课</button>
          <button className="sn-btn" disabled={busy||packBusy||!courses} onClick={()=>void run("all")}>
            {useKeystore ? "清空本机全部离线缓存并重设密钥" : "清空本机全部离线缓存并重设"}
          </button></div>
        <details><summary>{useKeystore ? "下载范围与手机锁屏保护" : "下载范围、安全与忘记口令"}</summary>
          <p>{useKeystore
            ? "包含 PDF、讲义、笔记、成果和历史对话文字。附件、交互组件和未保存内容不在内。密钥由手机系统安全存储并绑定当前账号与工作区，退出、换号或换址会自动销毁。未同步的离线刷卡/笔记暂存包独立保存，不受课程缓存清理影响。"
            : "包含 PDF、讲义、笔记、成果和历史对话文字。附件、交互组件和未保存内容不在内。自动缓存仅联网可读。只在私人设备使用，各课共用一个独立口令，勿用登录密码。退出或换号会清除只读缓存。忘记口令可清空全部只读缓存并重新下载，电脑原资料和暂存包不受影响。"}</p>
        </details>
      </section>
      <OfflinePack embedded course={course} onBusy={setPackBusy}/>
      </>}
    </ChatSheet>}
  </>
}
