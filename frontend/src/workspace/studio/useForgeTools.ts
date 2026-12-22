import { remote, supports, apiFetch as fetch } from "../../cloud/client"
import { useCallback, useEffect, useRef, useState } from "react"

const endpoint = "/api/v1/settings/forge-tools"

// Desktop launches on a different loopback port each time. Local storage only
// supplies the legacy order until there is a workspace-wide selection.
export function useForgeTools(apply: (next: {forgeTools: string[]}) => void) {
  const [status, setStatus] = useState<"loading" | "idle" | "saving" | "error" | "offline">(supports("forge") ? "loading" : "idle")
  const revision = useRef(0)
  const saved = useRef(0)
  const queue = useRef(Promise.resolve())
  useEffect(() => {
    if (!supports("forge")) return
    const controller = new AbortController()
    let reads = 0
    async function read() {
      if (saved.current !== revision.current) return
      const version = revision.current
      const sequence = ++reads
      try {
        const response = await fetch(endpoint, {signal:controller.signal, cache:"no-store"})
        if (!response.ok) throw new Error()
        const stored: {tools:string[]} | null = await response.json()
        if (controller.signal.aborted || revision.current !== version || sequence !== reads) return
        if (stored) apply({forgeTools:stored.tools})
        setStatus("idle")
      } catch {
        if (!controller.signal.aborted && revision.current === version && sequence === reads) setStatus("offline")
      }
    }
    void read()
    const resume = () => { if (!document.hidden) void read() }
    if (remote) {
      window.addEventListener("focus", resume)
      document.addEventListener("visibilitychange", resume)
    }
    return () => {
      controller.abort()
      window.removeEventListener("focus", resume)
      document.removeEventListener("visibilitychange", resume)
    }
  },[apply])

  const save = useCallback((forgeTools:string[]) => {
    if (!supports("forge")) return
    const id = ++revision.current
    apply({forgeTools})
    setStatus("saving")
    queue.current = queue.current.then(async () => {
      if (id !== revision.current) return
      try {
        const response = await fetch(endpoint, {
          method:"PUT", keepalive:true,
          headers:{"Content-Type":"application/json","X-ExamNotebook-Action":"workspace"},
          body:JSON.stringify({tools:forgeTools}),
        })
        if (!response.ok) throw new Error()
        saved.current = id
        if (id === revision.current) setStatus("idle")
      } catch {
        if (id === revision.current) setStatus("error")
      }
    })
  }, [apply])
  return {status, save}
}
