import { hotRead } from "../workspace/readerHot"
import { bindReader, epoch, readerSession, revokeReader } from "../workspace/readerSession"
import {lockOffline,offlineSignal} from "../workspace/offlineKeys"
import { parkPack, bindPack, ownerKey } from "../workspace/vault.js"
// One document owns exactly one workspace. Tokens never leave this module.
export const gateway = typeof document !== "undefined" && !!document.querySelector?.('meta[name="exam-cloud"]')
export const personalLogin = gateway && document.querySelector?.('meta[name="exam-profile"]')?.getAttribute?.("content") === "personal"
const selection = "exam.serverBaseUrl"
const fixed = typeof document === "undefined" ? "" :
  document.querySelector?.('meta[name="exam-gateway"]')?.getAttribute?.("content") ?? ""
export const gatewayPage = gateway || !!fixed
export function validateBase(value: string) {
  const uri = new URL(value.trim())
  if (uri.origin !== value.trim().replace(/\/$/, "") ||
      !(uri.protocol === "https:" || (uri.protocol === "http:" && uri.hostname === "127.0.0.1"))) {
    throw new Error("请输入 HTTPS 网关源地址，不含路径、参数或账号。")
  }
  return uri.origin
}
function selected() {
  if (fixed) return validateBase(fixed)
  if (gateway) return validateBase(location.origin)
  if (typeof window === "undefined") return ""
  try {
    const value = window.sessionStorage?.getItem(selection) ?? window.localStorage?.getItem(selection)
    if (value != null) window.sessionStorage?.setItem(selection, value)
    return value ? validateBase(value) : ""
  } catch { return "invalid" }
}
export const serverBaseUrl = selected()
export const remote = !!serverBaseUrl
if (remote && !gateway && typeof window !== "undefined" && Reflect.get(window, "chrome")?.webview) {
  Object.defineProperty(window, "__examExternalWorkspace", {value:true})
}
type Capability = "desktop_preferences" | "welcome" | "skills" | "forge" | "learning" | "models"
type Identity = {account_id?:string; account_generation?:string; workspace_id?:string; name: string; allow_web_search: number; profile?:string; capabilities?:Capability[]}
export function supports(feature:Capability) {
  return !remote || (identity?.profile==="personal" && Array.isArray(identity.capabilities) &&
    identity.capabilities.includes(feature))
}
export function isPersonalCloud() {
  if (!remote) return false
  if (identity) return identity.profile === "personal"
  return personalLogin
}
export function allowRemoteSandbox() {
  return !remote || isPersonalCloud()
}
type Tokens = {access_token: string; refresh_token?: string; expires_in: number}
let identity: Identity | undefined
let tokens: Tokens | undefined
let expires = 0
let refreshing: Promise<void> | undefined
const lifetime = new AbortController()
const workspace = new AbortController()
let bound = false
export function bindWorkspaceLifetime() {
  bound = true
  window.addEventListener("pagehide", () => lifetime.abort(), {once:true})
}
export const account = () => identity
export const canSearch = () => !remote || !!identity?.allow_web_search
export const subscribe = (notify: () => void) => {
  if (typeof window === "undefined") return () => {}
  window.addEventListener("exam:identity", notify)
  return () => window.removeEventListener("exam:identity", notify)
}
function checkActive() {
  if (lifetime.signal.aborted) throw new DOMException("会话已结束", "AbortError")
}
// A reload can lose the previous /auth/me response. Only a scoped v2 key
// with an explicit generation can establish a change across that gap.
function reconcileReviewGeneration(next:Identity, changed=false) {
  if (next.profile!=="personal" || next.account_id!==next.name ||
      typeof next.account_generation!=="string" || !next.account_generation ||
      (!changed && !/^[a-f0-9]{64}$/.test(next.workspace_id ?? ""))) return
  try {
    const store=window.sessionStorage
    const prefix=storageKey("edit:fsrs:")
    const v2=prefix+"v2:"
    const discard:string[]=[]
    for (const key of Object.keys(store)) {
      if (!key.startsWith(prefix)) continue
      if (key.startsWith(v2)) {
        try {
          const scope=JSON.parse(key.slice(v2.length))
          if (Array.isArray(scope) && scope.length===4 && scope[0]===next.account_id &&
              typeof scope[1]==="string" && scope[1] && /^[a-f0-9]{64}$/.test(scope[2]) &&
              typeof scope[3]==="string" && scope[3]) {
            if (scope[1]===next.account_generation) continue
            changed=true
          }
        } catch { /* Unrecognized keys cannot establish a generation change. */ }
      }
      discard.push(key)
    }
    // Keep legacy items parked unless a generation change is confirmed.
    if (changed) for (const key of discard) store.removeItem(key)
  } catch { /* Session storage unavailable. */ }
}
function clearOfflineStudy(keepReviewQueues=false) {
  lockOffline()
  try { parkPack() } catch { /* Storage unavailable */ }
  if (keepReviewQueues) return
  try {
    const store = storage("sessionStorage")
    for (let i=store.length-1; i>=0; i--) {
      const key = store.key(i)
      if (key?.startsWith("edit:fsrs:")) store.removeItem(key)
    }
  } catch { /* No active account or session storage. */ }
}
function end(message = "", keepReviewQueues=false) {
  if (lifetime.signal.aborted) return
  window.addEventListener("beforeunload", e => e.stopImmediatePropagation(), {capture:true})
  const cleanup = gateway ? revokeReader() : undefined
  clearOfflineStudy(keepReviewQueues)
  workspace.abort()
  lifetime.abort()
  tokens = undefined
  document.body.replaceChildren()
  try { window.sessionStorage.setItem("exam.notice", message) } catch { /* storage unavailable */ }
  if(cleanup) void cleanup.finally(()=>location.reload())
  else location.reload()
}
function install(value: Tokens) {
  checkActive()
  if (!value.access_token || (gateway ? !!value.refresh_token : !value.refresh_token) || !(value.expires_in > 0)) throw Error("无效的登录响应")
  tokens = value
  expires = Date.now() + value.expires_in * 1000
}
async function send(path: string, init: RequestInit, bearer?: string) {
  checkActive()
  if (!remote || serverBaseUrl === "invalid") throw Error("请先确认网关地址。")
  const headers = new Headers(init.headers)
  headers.delete("authorization")
  if (bearer) headers.set("Authorization", "Bearer " + bearer)
  const signals = [lifetime.signal]
  if (path.startsWith("/api/")) signals.push(workspace.signal)
  if (init.signal) signals.push(init.signal)
  if (path.startsWith("/auth/")) signals.push(AbortSignal.timeout(12000))
  const browser = gateway && path.startsWith("/auth/") && init.method === "POST"
  if (browser) headers.set("X-Exam-Session", "browser")
  const perform = () => globalThis.fetch(serverBaseUrl + (browser ? "/api/v1" : "") + path, {
    ...init, headers, credentials: browser ? "same-origin" : "omit", redirect: "error", referrerPolicy: browser ? "same-origin" : "no-referrer",
    cache: "no-store", signal: AbortSignal.any(signals),
  })
  // Serialize login, logout, rotation and cookie deletion across same-origin tabs.
  const response = await (browser && navigator.locks ? navigator.locks.request("exam-session", perform) : perform())
  checkActive()
  return response
}
const json = (data: object): RequestInit => ({
  method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(data),
})
// A rotating cookie is shared across tabs. Serialize its use, but never
// broadcast access tokens or accept another account into this document.
async function rotate() {
  const response=await send("/auth/refresh", json(gateway
    ? {expected: identity?.name} : {refresh_token: tokens?.refresh_token}))
  if(gateway && response.status===403)await revokeReader()
  return response
}

export async function restore() {
  if (!gateway) return false
  const before=epoch()
  const res = await rotate()
  if (res.status === 204 || res.status === 401) {
    // A confirmed signed-out gateway is different from a lost connection.
    if(before===epoch()) { clearOfflineStudy(); await revokeReader() }
    return false
  }
  if (!res.ok) throw Error("无法恢复会话，请稍后重试。")
  install(await res.json())
  await syncAccount(before)
  return true
}

function refresh() {
  if (!refreshing) refreshing = (async () => {
    try {
      const res = await rotate()
      if (res.status === 401 || res.status === 204) {
        end("会话已失效，请重新登录。")
        throw Error("会话已结束")
      }
      if (!res.ok) throw Error("会话刷新暂时不可用，请重试。")
      install(await res.json())
    } catch (error) {
      if (!gateway) end("会话刷新失败，请重新登录。")
      throw error
    }
  })().finally(() => { refreshing = undefined })
  return refreshing
}
// The course hub, restored tabs and sidebar ask for the same lists on mount.
// Share only pending, header-free JSON reads. Never cache a settled response.
type PendingList = {
  session: Tokens
  revision: number
  controller: AbortController
  readers: number
  result: Promise<{body: Blob | null; response: Response}>
}
const lists = new Map<string, PendingList>()
let revision = 0
export async function apiFetch(path: string, init: RequestInit = {}) {
  if (!remote || !tokens) return request(path, init)
  const method = (init.method ?? "GET").toUpperCase()
  if (method !== "GET" && method !== "HEAD") {
    // A read started while a write was in flight cannot satisfy a post-write read.
    revision++
    try { return await request(path, init) } finally { revision++ }
  }
  const fields=new Headers(init.headers)
  const forgeList=readerSession() && /^\/api\/v1\/notebooks\/[\w-]+\/forge\/(flashcards|reports|quizzes(?:\?target_id=[\w-]+)?|bookmarks|mindmaps(?:\?asset_id=[\w-]+)?)$/.test(path)
    && fields.get("content-type")==="application/json" && Array.from(fields).length===1
  const plainList=!Array.from(fields).length &&
    /^\/api\/v1\/notebooks\/[\w-]+\/(notes|conversations|learning-settings|sources|source-folders)$/.test(path)
  // An explicit revalidation must not join a list started before another device wrote.
  if (init.cache === "reload" || method !== "GET" || init.body || (!forgeList && !plainList)) {
    return request(path, init)
  }
  const signal = init.signal
  signal?.throwIfAborted()
  let pending = lists.get(path)
  if (!pending || pending.session !== tokens || pending.revision !== revision) {
    const controller = new AbortController()
    const result = request(path, {...init, signal:controller.signal}).then(async response => {
      // Keep the entry through body completion so a slower old list cannot
      // overwrite a newer post-write list. Media and SSE never take this path.
      const body = response.body ? await response.blob() : null
      checkActive()
      if (lists.get(path)?.controller !== controller || workspace.signal.aborted) {
        throw new DOMException("列表已更新", "AbortError")
      }
      return {body, response}
    }).finally(() => {
      if (lists.get(path)?.controller === controller) lists.delete(path)
    })
    pending = {session:tokens, revision, controller, readers:0, result}
    lists.set(path, pending)
  }
  const entry = pending
  entry.readers++
  return new Promise<Response>((resolve,reject) => {
    const cancel = () => {
      reject(signal?.reason)
      if (--entry.readers === 0) {
        if (lists.get(path) === entry) lists.delete(path)
        entry.controller.abort()
      }
    }
    signal?.addEventListener("abort", cancel, {once:true})
    entry.result.then(({body, response}) => {
      if (!signal?.aborted) resolve(new Response(body, response))
    }).catch(reject).finally(() => signal?.removeEventListener("abort", cancel))
  })
}

let pendingRequests = 0
export function idle() { return pendingRequests === 0 && !refreshing && !lifetime.signal.aborted }
export function detachDesktop() {
  clearOfflineStudy()
  workspace.abort()
  lifetime.abort()
}

async function request(path: string, init: RequestInit) {
  pendingRequests++
  try { return await hotRead(path,init,next=>performRequest(path,next)) }
  finally { pendingRequests-- }
}

async function performRequest(path: string, init: RequestInit) {
  checkActive()
  if (!remote) {
    if (!bound) return globalThis.fetch(path, init)
    const response = await globalThis.fetch(path, {...init, signal: init.signal
      ? AbortSignal.any([lifetime.signal, init.signal]) : lifetime.signal})
    checkActive()
    return response
  }
  if (!tokens || !/^\/(?:api\/v1\/|auth\/(?:me|password|logout|logout-all|android-bind)$)/.test(path) ||
      /[\\#]/.test(path) || new URL(path, serverBaseUrl).pathname !== path.split("?")[0]) throw Error("无效的工作区地址")
  for (const name of new URL(path, serverBaseUrl).searchParams.keys()) {
    if (/^(access_token|refresh_token|token)$/i.test(name)) throw Error("禁止通过地址发送令牌。")
  }
  if (workspace.signal.aborted && path !== "/auth/logout") throw new DOMException("已切换工作区","AbortError")
  if (Date.now() >= expires - 60_000 || refreshing) await refresh()
  const used = tokens
  let response = await send(path, init, used.access_token)
  if (workspace.signal.aborted && path !== "/auth/logout") throw new DOMException("已切换工作区","AbortError")
  if (response.status === 401) {
    lockOffline()
    // Locking also aborts the download stream. A rejected cancel must not
    // skip rotation or the final logout for a revoked session.
    await response.body?.cancel().catch(()=>{})
    // Never automatically repeat a business write, even with a fresh token.
    if (["GET", "HEAD"].includes(init.method ?? "GET") || path === "/auth/logout") {
      if (tokens === used) await refresh()
      init.signal?.throwIfAborted()
      response = await send(path, init, tokens.access_token)
    }
    if (response.status === 401) {
      end("会话已失效，请重新登录并核对未确认的操作。")
      throw new DOMException("会话已结束","AbortError")
    }
  }
  return response
}
export async function requestAndroidBindCode(challenge: string, signal?: AbortSignal) {
  if (!gateway || identity?.profile !== "personal") {
    throw Object.assign(new Error("当前模式不支持手机锁屏离线托管。"), { code: "FORBIDDEN" })
  }
  const res = await apiFetch("/auth/android-bind", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ challenge }),
    signal,
  })
  if (res.status === 403) throw Object.assign(new Error("当前网关未开放手机锁屏离线托管。"), { code: "FORBIDDEN" })
  if (!res.ok) throw Object.assign(new Error("身份核验失败，请稍后重试。"), { code: "VERIFY_FAILED" })
  const data = await res.json()
  if (typeof data?.code !== "string" || !data.code) {
    throw Object.assign(new Error("身份核验响应异常。"), { code: "VERIFY_FAILED" })
  }
  return { code: data.code as string, expires_in: Number(data.expires_in) || 45 }
}
export async function syncAccount(before=epoch()) {
  const res = await apiFetch("/auth/me")
  if (gateway && res.status===403) await revokeReader()
  if (!res.ok) throw Error("无法确认账号状态")
  const next: Identity = await res.json()
  checkActive()
  const accessChanged = !/^[a-z][a-z0-9_-]{0,31}$/.test(next.name) || (identity && (
    identity.name !== next.name || identity.profile !== next.profile ||
    JSON.stringify(identity.capabilities) !== JSON.stringify(next.capabilities)))
  if (accessChanged || (identity && (identity.account_id !== next.account_id ||
      identity.account_generation !== next.account_generation || identity.workspace_id !== next.workspace_id))) {
    // The gateway can omit ownership fields while the workspace is unavailable.
    // Retire this document in both directions. Parking never authorizes a send:
    // the new document must independently match the queue's original owner.
    const accountChanged = identity?.account_id && next.account_id && identity.account_id !== next.account_id
    const generationChanged = next.account_id===next.name && !!identity?.account_generation &&
      !!next.account_generation && identity.account_generation !== next.account_generation
    const parkReviews = !accessChanged && next.profile === "personal" && !accountChanged
    if (parkReviews) reconcileReviewGeneration(next,generationChanged)
    end(parkReviews && !generationChanged ? "工作区信息有变化，请核对待同步评分。" : "账号已变化，请重新登录。", parkReviews)
    throw Error("账号不匹配")
  }
  if(gateway) await bindReader(next,before,!identity)
  checkActive()
  const initial = !identity
  identity = next
  if (initial) reconcileReviewGeneration(next)
  try {
    if (localStorage.getItem(ownerKey)) {
      const signal=offlineSignal("pack")
      if (gateway && next.profile === "personal" && readerSession()) await bindPack(packScope(),signal)
      else parkPack()
    }
  } catch { /* A foreign or legacy pack stays locked, never discard its ciphertext. */ }
  checkActive()
  if (!next.allow_web_search || next.profile !== "personal") {
    try {
      const store = storage("localStorage")
      for (let i=store.length-1; i>=0; i--) {
        const key = store.key(i)
        if (key?.startsWith("web-always:")) store.removeItem(key)
      }
    } catch { /* Storage unavailable */ }
  }
  window.dispatchEvent(new Event("exam:identity"))
}
export async function login(username: string, password: string) {
  const res = await send("/auth/login", json({username, password}))
  if (res.status === 401) throw Error(personalLogin ? "远程访问密码不正确，或访问已停用。" : "账号或密码错误，或账号已停用。")
  if (res.status === 429) throw Error("登录过于频繁，请稍后再试。")
  if (!res.ok) throw Error("网关拒绝登录，请检查地址与来源配置。")
  if(gateway) await revokeReader()
  const result = await res.json()
  install(result)
  try {
    await syncAccount()
    const expected = personalLogin && username === "owner" && identity?.profile === "personal"
      ? result.personal_name ?? username : username
    if (identity?.name !== expected) throw Error("账号不匹配")
  } catch (e) {
    tokens = undefined
    identity = undefined
    throw e
  }
}
export async function changePassword(current_password: string, new_password: string, discard?:()=>void) {
  const res = await apiFetch("/auth/password", json({current_password, new_password}))
  if (!res.ok) throw Error(res.status === 403 ? "当前密码不正确。" : res.status === 429 ? "操作频繁，请稍后重试。" : "请使用不同的 15–256 位密码。")
  try { discard?.() } finally { end("密码已修改，所有设备需要重新登录。") }
}
export async function logoutAll(discard?:()=>void) {
  const res = await apiFetch("/auth/logout-all", {method:"POST"})
  if (!res.ok) throw Error("退出失败，请重试。")
  try { discard?.() } finally { end("所有设备已退出。") }
}
export async function switchTo(base: string, discard?:()=>void) {
  if (gatewayPage && base !== serverBaseUrl) throw Error("网关页面不能切换本机。")
  if (base) validateBase(base)
  if (!gatewayPage) {
    window.sessionStorage.setItem(selection, base)
    try {
      window.localStorage.setItem(selection, base)
      if (window.localStorage.getItem(selection) !== base) throw Error("无法保存地址。")
    } catch (error) {
      window.sessionStorage.setItem(selection, serverBaseUrl)
      throw error
    }
  }
  discard?.()
  lockOffline()
  if(gateway) await revokeReader()
  workspace.abort()
  let notice = ""
  if (tokens) {
    try {
      const res = await apiFetch("/auth/logout", {method:"POST"})
      if (!res.ok) throw Error()
    } catch { notice = "未确认服务端退出，请联系管理员撤销旧会话。" }
  }
  end(notice)
}
export function packScope() {
  if(!remote)return "local:"+location.origin
  const session=readerSession()
  if(!gateway || !session || !identity?.account_id || session.workspace!==identity.workspace_id ||
    identity.profile!=="personal" || lifetime.signal.aborted || workspace.signal.aborted)
    throw Error("无法核对暂存包归属")
  return JSON.stringify([serverBaseUrl,identity.name,identity.account_id,session.workspace,"personal"])
}
export function storageKey(name: string) {
  if (!remote) return name
  if (!identity) throw Error("尚未登录")
  return "exam:" + JSON.stringify([serverBaseUrl, identity.name]) + ":" + name
}
export function storage(kind: "localStorage" | "sessionStorage"): Storage {
  const raw = window[kind]
  if (!remote) return raw
  const prefix = storageKey("")
  const keys = () => Object.keys(raw).filter(k => k.startsWith(prefix)).map(k => k.slice(prefix.length))
  return {
    getItem: key => raw.getItem(prefix + key),
    setItem: (key, value) => raw.setItem(prefix + key, value),
    removeItem: key => raw.removeItem(prefix + key),
    get length() { return keys().length },
    key: i => keys()[i] ?? null,
    clear: () => keys().forEach(key => raw.removeItem(prefix + key)),
  }
}
if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("pageshow", event => { if (event.persisted) location.reload() })

}
