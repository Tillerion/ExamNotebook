import { useEffect, useRef, useState } from "react"
import { account, gateway, remote } from "./client"
import { desktopControls } from "./desktopHost"
import { epoch } from "../workspace/readerSession"

function scope() {
  const user = account()
  return user && JSON.stringify([user.name, user.account_id, user.workspace_id, epoch()])
}

async function synchronize(id: string, signal: AbortSignal) {
  const owner = scope()
  const ticket = crypto.randomUUID().replaceAll("-", "")
  function current() {
    const controls = desktopControls(window, gateway, remote, account()?.profile)
    if (signal.aborted || !owner || owner !== scope() || !controls?.host.codex || controls.host.id !== id)
      throw new Error("changed")
    return controls
  }
  function request(action: "catalog" | "verify") {
    return new Promise<void>((resolve, reject) => {
      const controls = current()
      const command = (action === "catalog" ? "catalog:" : "verify:") + ticket
      function receive(e: Event) {
        const reply = (e as CustomEvent).detail
        if (reply !== command + ":ok" && reply !== command + ":error") return
        window.removeEventListener("exam-directory", receive)
        if (reply === command + ":ok") resolve()
        else reject(new Error("unavailable"))
      }
      signal.addEventListener("abort", () => reject(new Error("aborted")), { once:true })
      window.addEventListener("exam-directory", receive, { signal })
      controls.send(action === "catalog" ? `catalog:${ticket}` : `verify:${ticket}`)
    })
  }
  await request("catalog")
  // Always bypass the client TTL, using ordinary authenticated reads only.
  const [chat, forge, cache] = await Promise.all([
    import("../workspace/journal/api"), import("../workspace/forge/forgeApi"),
    import("../workspace/forge/forgeModelCatalog"),
  ])
  current()
  const [models, options] = await Promise.all([
    chat.getKnowledgeModelCatalog({ signal }), forge.fetchForgeModels({ signal }),
  ])
  const slugs = new Set(options.models.filter(m => m.provider_kind === "codex_siwc").map(m => m.model_id))
  if (!models.available || models.status !== "ready" || !models.models.length || options.codex_status !== "ready"
      || models.models.length !== slugs.size || models.models.some(m => !slugs.has(m.slug)))
    throw new Error("unavailable")
  await request("verify")
  current()
  cache.publishForgeModels(options)
  window.dispatchEvent(new CustomEvent(cache.DIRECTORY_READY, { detail:models }))
}

export function DesktopDirectory({ id }: { id:string }) {
  const [status, setStatus] = useState<"idle"|"busy"|"ready"|"error">("idle")
  const active = useRef<AbortController | null>(null)
  useEffect(() => {
    const reset = () => {
      active.current?.abort()
      active.current = null
      setStatus("idle")
    }
    window.addEventListener("exam-consent-complete", reset)
    window.addEventListener("pagehide", reset)
    return () => {
      window.removeEventListener("exam-consent-complete", reset)
      window.removeEventListener("pagehide", reset)
      active.current?.abort()
      active.current = null
    }
  }, [id])
  async function sync() {
    if (active.current) return
    setStatus("busy")
    const pending = active.current = new AbortController()
    const timer = setTimeout(() => pending.abort(), 35000)
    try {
      await synchronize(id, pending.signal)
      if (pending === active.current) setStatus("ready")
    } catch {
      if (pending === active.current) setStatus("error")
    } finally {
      clearTimeout(timer)
      pending.abort()
      if (pending === active.current) active.current = null
    }
  }
  return <>
    <button type="button" className="secondary" disabled={status === "busy"} onClick={sync}>
      {status === "busy" ? "正在同步 Codex 模型…" : status === "error" ? "重试同步 Codex 模型" : "同步 Codex 模型"}
    </button>
    {status === "ready" && <small role="status">已更新对话和 Forge 的模型列表。</small>}
    {status === "error" && <small role="alert">同步未完成，请检查本机订阅登录和网络后重试。</small>}
  </>
}
