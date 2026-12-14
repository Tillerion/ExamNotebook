import { useCallback, useEffect, useRef, useState } from "react"

const endpoint = "/api/v1/settings/forge-tools"

// Desktop launches on a different loopback port each time. Local storage only
// supplies the legacy order until there is a workspace-wide selection.
export function useForgeTools(apply: (next: {forgeTools: string[]}) => void) {
  const [status, setStatus] = useState<"loading" | "idle" | "saving" | "error" | "offline">("loading")
  const revision = useRef(0)
  const queue = useRef(Promise.resolve())
  useEffect(() => {
    const controller = new AbortController()
    async function read() {
      try {
        const response = await fetch(endpoint, {signal:controller.signal, cache:"no-store"})
        if (!response.ok) throw new Error()
        const stored: {tools:string[]} | null = await response.json()
        if (controller.signal.aborted || revision.current) return
        if (stored) apply({forgeTools:stored.tools})
        setStatus("idle")
      } catch {
        if (!controller.signal.aborted && !revision.current) setStatus("offline")
      }
    }
    void read()
    return () => controller.abort()
  },[apply])

  const save = useCallback((forgeTools:string[]) => {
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
        if (id === revision.current) setStatus("idle")
      } catch {
        if (id === revision.current) setStatus("error")
      }
    })
  }, [apply])
  return {status, save}
}
