import { DesktopDirectory } from "./DesktopDirectory"
import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react"
import { personalLogin as personal, detachDesktop, idle, account, canSearch, changePassword, gateway, gatewayPage, restore, logoutAll, login, remote, serverBaseUrl, subscribe, switchTo, syncAccount, validateBase } from "./client"
import { hasDrafts, settleDrafts, onResume } from "./drafts"
import { desktopControls, type DesktopAction } from "./desktopHost"
import { notifyProviderHubChanged } from "../workspace/settings/providerHubApi"
import { HostQr } from "./HostQr"
import mark from "../workspace/c2.svg"
import "./access.css"

function message(e: unknown) {
  return e instanceof TypeError || e instanceof DOMException ? "无法连接网关，请检查网络、地址和来源配置。" :
    e instanceof Error ? e.message : "操作失败，请重试。"
}
export function Access({children}: {children: ReactNode}) {
  const [ready, setReady] = useState(!remote)
  const [startup, setStartup] = useState(gateway ? "checking" : "done")
  useEffect(() => {
    if (startup !== "checking") return
    void restore().then(ok => {
      setReady(ok)
      setStartup("done")
    }).catch(() => setStartup("offline"))
  }, [startup])
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (window !== window.top || !Reflect.get(window, "chrome")?.webview || (remote && !gateway)) return
    function canSwitch(detach = false) {
      if (busy || !idle() || startup === "checking") return false
      if ((!remote || account()) && (hasDrafts() || Reflect.get(window, "__examNotebookDrafts") !== 0)) return false
      if (detach) detachDesktop()
      return true
    }
    Object.defineProperty(window, "__examCanSwitch", { configurable:true, value:canSwitch })
    window.addEventListener("exam-consent-complete", notifyProviderHubChanged)
    return () => {
      window.removeEventListener("exam-consent-complete", notifyProviderHubChanged)
      Reflect.deleteProperty(window, "__examCanSwitch")
    }
  }, [busy, startup])
  const [address, setAddress] = useState(serverBaseUrl)
  const [error, setError] = useState(() => {
    try { const value = sessionStorage.getItem("exam.notice"); sessionStorage.removeItem("exam.notice"); return value }
    catch { return null }
  })
  useEffect(() => {
    if (!ready || !remote) return
    const sync = () => {
      void syncAccount().then(()=>setError(null)).catch(() => setError("连接中断，草稿保留在本标签页。"))
    }
    const stop = onResume(sync)
    const id = window.setInterval(sync, 30000)
    return () => { stop(); clearInterval(id) }
  }, [ready])
  if (startup !== "done") return <main className="sn-cloud-login">
    <section className="sn-cloud-form" role="status">
      <header><img src={mark} alt="" width="40"/>ExamNotebook</header>
      {startup === "checking" ? "正在恢复工作区…" : <>
        暂时无法连接网关，请检查网络后重试。
        <button onClick={()=>setStartup("checking")}>重试连接</button>
      </>}
    </section>
  </main>
  if (ready) return <>{error && <button className="sn-cloud-notice" onClick={() => setError(null)}>{error} ×</button>}{children}</>
  return <main className="sn-cloud-login">
    <form className="sn-cloud-form" onSubmit={async event => {
      event.preventDefault()
      if (busy) return
      const data = new FormData(event.currentTarget)
      setBusy(true)
      try {
        if (validateBase(address) !== serverBaseUrl) return await switchTo(validateBase(address))
        await login(personal ? "owner" : String(data.get("name")).trim(), String(data.get("password")))
        setError(null); setReady(true)
      } catch (e) { setError(message(e)) } finally { setBusy(false) }
    }}>
      <header><img src={mark} alt="" width="40"/>ExamNotebook</header>
      <h1>登录私人工作区</h1>
      <label>网关地址<input type="url" value={address} readOnly={gatewayPage} onChange={e=>setAddress(e.target.value)} required /></label>
      {address !== serverBaseUrl && !gatewayPage ?
        <button>确认新地址</button> : <>
        {!personal && <label>账号<input name="name" autoComplete="username" required autoFocus /></label>}
        <label>密码<input name="password" type="password" autoComplete="current-password" required autoFocus={personal} /></label>
        {personal && <small>此密码仅保护手机和平板远程访问，不加密电脑本地资料。忘记时可在电脑“设置 → 工作区与账号”免旧密码重置，重置后其他设备需重新登录。</small>}
        <button disabled={busy}>{busy ? "正在连接…" : "登录"}</button>
      </>}
      {error && <div role="alert">{error}</div>}
      {personal && <HostCard recovery />}
      {!gatewayPage && <button className="secondary" type="button" disabled={busy} onClick={()=>void switchTo("")}>返回本机工作区</button>}
    </form>
  </main>
}

function HostCard({ recovery = false } = {}) {
  const [,refresh] = useState(0)
  useEffect(() => {
    const update = () => refresh(n=>n+1)
    window.addEventListener("exam-host",update)
    return () => window.removeEventListener("exam-host",update)
  },[])
  const controls = desktopControls(window, gateway, remote, recovery && personal ? "personal" : account()?.profile)
  if (!controls) return null
  const { host, send } = controls
  const reset = <button type="button" className="secondary" onClick={()=>send("reset-password")}>重置远程访问密码</button>
  if (recovery) return reset
  const option = (key:DesktopAction, checked:boolean, label:string) =>
    <label><input type="checkbox" checked={checked} onChange={()=>send(key)}/>{label}</label>
  return <div className="sn-host-card">
    <strong>{host.online ? "个人联网" : "单机 · 仅本机可用"}</strong>
    {option("mode",host.online,"允许手机/平板通过 Tailscale 连接本机")}
    <details className="sn-phone-help">
      <summary>手机和平板怎么连接？四步设置与排错</summary>
      <ol>
        <li>电脑与手机都安装 <a href="https://tailscale.com/download" target="_blank" rel="noreferrer">Tailscale</a>，登录同一私人网络。</li>
        <li>在 <a href="https://login.tailscale.com/admin/dns" target="_blank" rel="noreferrer">DNS 控制台</a>开启 MagicDNS 和 <a href="https://tailscale.com/kb/1153/enabling-https" target="_blank" rel="noreferrer">HTTPS 证书</a>。</li>
        <li>保存草稿，在上方开启个人联网，按提示设置远程访问密码。</li>
        <li>手机扫码用浏览器打开，或在安卓 APK 的「连接我的电脑」填入完整网址，再输入密码。</li>
      </ol>
      <p>连不上？确认两端 Tailscale 在线，代理排除 *.ts.net 和 100.64.0.0/10。让电脑保持唤醒，可开启关闭窗口最小化到托盘。休眠或退出后会断连。</p>
      <p>忘记密码可在本机「设置 → 工作区与账号」免旧密码重置。先同步暂存包，其他设备需重新登录。</p>
    </details>
    {host.online && <><span>{host.url}</span><HostQr url={host.url}/><button type="button" className="secondary" onClick={()=>send("copy")}>复制手机网址</button></>}
    <small>仅限本人设备。首次签发 HTTPS 证书会公开节点域名。请限制 Tailscale 访问权限。</small>
    {reset}
    {option("proxy",host.proxy,"联网时允许兼容系统代理")}
    {option("codex",host.codex,"联网时允许使用本机只读 Codex 订阅")}
    {option("tray",host.tray,"联网时关闭窗口最小化到托盘")}
    <small>修改代理或订阅将重启联网服务。请先保存草稿并等待请求完成。</small>
    {host.online && <>
      {host.codex && <DesktopDirectory key={host.id} id={host.id} />}
      {host.codex && <button type="button" data-testid="desktop-consent" className="secondary"
        onClick={()=>send("login")}>在这台电脑重新登录 Codex</button>}
      <button type="button" data-testid="desktop-local-settings" className="secondary"
        onClick={()=>send("local")}>切回单机并打开模型设置</button>
      <small>编辑模型和密钥时将暂停其他设备的连接。完成后可从系统托盘一键恢复个人联网。</small>
    </>}
  </div>
}

function listenAndroid(notify:()=>void) {
  window.addEventListener("exam:android-bound",notify)
  return ()=>window.removeEventListener("exam:android-bound",notify)
}

export function ConnectionSettings() {
  // The host handles trusted clicks on this marker. No address or credentials cross the port.
  const android = useSyncExternalStore(listenAndroid,()=>window === window.top &&
    document.documentElement.hasAttribute("data-android-bound"),()=>false)
  const [address,setAddress] = useState(serverBaseUrl)
  const [error,setError] = useState("")
  const [busy,setBusy] = useState(false)
  const [pending,setPending] = useState<((discard?:boolean) => Promise<void>) | null>(null)
  const allowed = useSyncExternalStore(subscribe,canSearch,canSearch)
  async function run(action: (discard?:boolean) => Promise<void>, save?: boolean) {
    try {
      if (save === undefined && hasDrafts()) { setPending(() => action); return }
      setBusy(true); setError("")
      if (save === true) settleDrafts(true)
      await action(save === false)
    } catch(e) { setError(message(e)); setBusy(false) }
  }
  function leave(base: string) {
    try { if (base) base = validateBase(base) }
    catch { setError("请填写完整的 HTTPS 网关源地址。"); return }
    void run(discard => switchTo(base, discard ? ()=>settleDrafts(false) : undefined))
  }
  return <section className="sn-cloud-form">
    <HostCard/>
    {android && <button type="button" className="secondary" data-android-switch="">切换电脑地址</button>}
    <small>切换工作区、退出或修改密码会删除本设备的整课只读缓存、暂存包和未同步修改，请先同步。</small>
    <strong>{remote ? account()?.profile === "personal" ? "个人联网" : "远程 · " + account()?.name : "本机工作区"}</strong>
    {remote && <span>{allowed ? "允许按次联网检索" : "管理员已关闭联网检索"}</span>}
    <label>网关地址<input type="url" placeholder="https://notebook.example" readOnly={gatewayPage} value={address} onChange={e=>setAddress(e.target.value)} /></label>
    {!gatewayPage && <small>本机来源 {location.origin}。切换只改变连接，不搬移课程、附件或密钥。</small>}
    {!pending && <>
      {!gatewayPage && address !== serverBaseUrl && <button disabled={busy || !address} onClick={()=>leave(address)}>切换至远程</button>}
      {remote && <button disabled={busy} onClick={()=>leave(serverBaseUrl)}>退出登录并撤销会话</button>}
      {remote && <button className="secondary" disabled={busy}
        onClick={()=>void run(discard=>logoutAll(discard ? ()=>settleDrafts(false) : undefined))}>退出所有设备</button>}
      {remote && !gatewayPage && <button className="secondary" disabled={busy} onClick={()=>leave("")}>切换至本机</button>}
      {remote && <form onSubmit={e=>{
        e.preventDefault()
        const data = new FormData(e.currentTarget)
        void run(discard=>changePassword(String(data.get("current")),String(data.get("next")),discard ? ()=>settleDrafts(false) : undefined))
      }}>
        <label>当前密码<input type="password" name="current" required autoComplete="current-password" /></label>
        <label>新密码（15–256 位）<input type="password" name="next" required minLength={15} maxLength={256} autoComplete="new-password" /></label>
        <button disabled={busy}>修改密码并退出所有设备</button>
      </form>}
    </>}
    {pending && <div role="alertdialog" aria-label="处理草稿">
      <p>有未提交的草稿。保留后可在本标签页回到原账号继续编辑。</p>
      <button disabled={busy} onClick={()=>void run(pending,true)}>保存草稿并继续</button>
      <button disabled={busy} className="secondary" onClick={()=>void run(pending,false)}>放弃草稿并继续</button>
      <button disabled={busy} className="secondary" onClick={()=>setPending(null)}>取消</button>
    </div>}
    {error && <div role="alert">{error}</div>}
  </section>
}
