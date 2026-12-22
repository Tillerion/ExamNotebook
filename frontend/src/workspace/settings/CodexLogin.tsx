import { remote } from "../../cloud/client"
import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react"
import "./codexLogin.css"
import { getSharedForgeModels } from "../forge/forgeModelCatalog"
import { notifyProviderHubChanged } from "./providerHubApi"

type State = {
  status: "idle" | "pending" | "succeeded" | "cancelled" | "failed"
  authorize_url: string | null
  registered: boolean
  authorized: boolean
  enabled: boolean
  message: string
}
type Action = "start" | "cancel" | "logout" | "status"
type View = { state?: State; busy?: boolean; notice?: string; catalog?: string }

// A pending browser consent can outlive the guide or settings sheet.
let current: View = {}
let poll: number | undefined
let revision = 0
const listeners = new Set<() => void>()
function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
function update(view: View) {
  current = view
  listeners.forEach(listener => listener())
}

export function officialLogin(url: string | null) {
  if (!url || !url.startsWith("https://auth.openai.com/api/accounts/authorize?") ||
      /[\\#\s]/.test(url)) return null
  return url
}

async function read(action: Action) {
  const response = await fetch("/api/v1/providers/codex/" + action, {
    method: "POST", cache: "no-store",
    headers: { "X-ExamNotebook-Action": "workspace", "Content-Type": "application/json" },
    body: JSON.stringify({ confirm: action === "logout" }),
  })
  if (!response.ok) throw new Error()
  return await response.json() as State
}

async function sync(action: Action, force = false) {
  if (current.busy) return
  window.clearTimeout(poll)
  const id = ++revision
  const previous = current.state
  if (action !== "status") update({ ...current, busy: true, notice: "" })
  try {
    const state = await read(action)
    if (id !== revision) return
    const pending = state.status === "pending"
    const changed = previous?.status === "pending" && state.status === "succeeded" ||
      previous && previous.authorized !== state.authorized || action === "logout"
    if (changed) notifyProviderHubChanged()
    update({ state, notice: pending ? current.notice : "" })
    if (pending) {
      const url = officialLogin(state.authorize_url)
      poll = window.setTimeout(() => void sync("status"), 1000)
      if (url && action === "start") window.open(url, "_blank", "noopener,noreferrer")
      return
    }
    if (state.authorized) {
      update({ state, catalog: "正在读取订阅模型目录…" })
      const result = await getSharedForgeModels(force || !!changed)
      if (id !== revision) return
      const count = result.models.filter(m => m.provider_kind === "codex_siwc").length
      if (result.codex_status === "unauthorized") {
        update({ state: { ...state, authorized: false }, catalog: "授权失效，请重新登录。" })
        notifyProviderHubChanged()
      } else {
        update({ state, catalog: result.codex_status === "ready"
          ? "已登录 · " + count + " 个订阅模型"
          : result.codex_notice || "目录暂不可用，请稍后刷新。" })
      }
    }
  } catch {
    if (id !== revision) return
    update({ ...current, busy: false, catalog: "", notice: "暂时无法同步订阅状态，请重试。" })
    if (current.state?.status === "pending") poll = window.setTimeout(() => void sync("status"), 3000)
  }
}

export function CodexLogin({ alternative }: { alternative?: ReactNode }) {
  const { state, notice, catalog, busy } = useSyncExternalStore(subscribe, () => current)
  const [confirm, setConfirm] = useState(false)
  useEffect(() => { if (!remote) void sync("status") }, [])
  if (remote) return alternative ? <>{alternative}</> : null
  const pending = state?.status === "pending"
  const url = officialLogin(state?.authorize_url ?? null)
  const button = alternative ? "sn-btn" : "sn-v2-btn"
  const description = !state ? (notice ? "" : "正在检查本机授权…") : !state.enabled || pending ? state.message :
    catalog || (state.authorized ? "已登录" : state.registered ? "授权失效，请重新登录。" : "未登录")
  return <div className="sn-siwc">
    <div role="status" data-testid="settings-codex-catalog-status">
      {alternative && "Codex 订阅 · "}{description}
      {state?.enabled && !pending && (state.status === "failed" || state.status === "cancelled") && " " + state.message}
      {notice && " " + notice}
    </div>
    <div className="sn-siwc-actions">
      {pending ? <>
        <button className={button} disabled={!url || busy} onClick={() => url && window.open(url, "_blank", "noopener,noreferrer")}>重新打开授权页</button>
        <button className={button} disabled={!url || busy} onClick={async () => {
          try {
            await navigator.clipboard.writeText(url!)
            if (current.state?.authorize_url === url) update({ ...current, notice: "链接已复制，请勿分享。" })
          } catch { update({ ...current, notice: "无法复制，请重新打开授权页。" }) }
        }}>复制授权链接</button>
        <button className={button} disabled={busy} onClick={() => void sync("cancel")}>取消授权</button>
      </> : confirm && state?.registered ? <>
        <span>仅移除此环境的订阅登录与模型缓存，保留 API 配置。</span>
        <button className={button} disabled={busy} onClick={() => { setConfirm(false); void sync("logout") }}>确认退出</button>
        <button className={button} onClick={() => setConfirm(false)}>返回</button>
      </> : <>
        {state?.enabled && !state.authorized && <button className={button} disabled={busy}
          onClick={() => void sync("start")}>{state.registered ? "重新登录 Codex" : "使用 Codex / ChatGPT 订阅"}</button>}
        {state?.authorized && <button className={button} disabled={busy} onClick={() => void sync("status", true)}>刷新 Codex 模型目录</button>}
        {state?.registered && <button className={button} disabled={busy} onClick={() => setConfirm(true)}>退出登录</button>}
        {alternative}
      </>}
      {notice && !pending && <button className={button} onClick={() => void sync("status")}>重试</button>}
    </div>
  </div>
}
