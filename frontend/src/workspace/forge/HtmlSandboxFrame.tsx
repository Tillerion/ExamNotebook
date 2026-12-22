import { remote } from "../../cloud/client"
import { useCallback, useEffect, useRef, useState } from "react"
import { AlertTriangle, X } from "lucide-react"

export interface HtmlSandboxFrameProps {
  srcUrl?: string
  previewHtml?: string
  title: string
  reloadKey: number
}

function readCurrentTheme(): "light" | "dark" {
  if (typeof document === "undefined") return "light"
  const attr =
    document.documentElement.getAttribute("data-theme") ||
    document.querySelector(".sn-workspace")?.getAttribute("data-theme") ||
    ""
  return attr === "dark" ? "dark" : "light"
}

/**
 * Strictly isolated sandboxed iframe for Forge Interactive HTML (V2-6a).
 * - sandbox="allow-scripts" ONLY (NO allow-same-origin, NO allow-top-navigation, NO allow-popups)
 * - referrerPolicy="no-referrer"
 * - Syncs light/dark theme via postMessage and surfaces runtime errors cleanly
 */
export function HtmlSandboxFrame({ srcUrl, previewHtml, title, reloadKey }: HtmlSandboxFrameProps) {
  const iframeRef = useRef<HTMLIFrameElement | null>(null)
  const [runtimeErrors, setRuntimeErrors] = useState<string[]>([])

  const postTheme = useCallback(() => {
    const win = iframeRef.current?.contentWindow
    if (!win) return
    try {
      win.postMessage({ type: "forge-theme", theme: readCurrentTheme() }, "*")
    } catch {
      // ignore
    }
  }, [])

  useEffect(() => {
    setRuntimeErrors([])
  }, [srcUrl, previewHtml, reloadKey])

  useEffect(() => {
    const onMessage = (ev: MessageEvent) => {
      if (!iframeRef.current || ev.source !== iframeRef.current.contentWindow) return
      const data = ev.data
      if (data && typeof data === "object" && data.type === "forge-html-error" && data.message) {
        const msg = String(data.message).slice(0, 260)
        setRuntimeErrors((prev) => (prev.includes(msg) ? prev : [...prev.slice(-3), msg]))
      }
    }
    window.addEventListener("message", onMessage)
    return () => window.removeEventListener("message", onMessage)
  }, [])

  useEffect(() => {
    const observer = new MutationObserver(() => postTheme())
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    })
    const ws = document.querySelector(".sn-workspace")
    if (ws) {
      observer.observe(ws, { attributes: true, attributeFilter: ["data-theme"] })
    }
    return () => observer.disconnect()
  }, [postTheme])

  if (remote) return <p role="note">远程工作区不运行网页脚本。可查看源码或下载离线 HTML，请仅运行可信内容。</p>
  return (
    <div className="sn-html-sandbox-wrap" data-testid="html-sandbox-wrap">
      {runtimeErrors.length > 0 && (
        <div className="sn-html-runtime-alert" role="alert">
          <AlertTriangle size={14} aria-hidden="true" />
          <span className="sn-html-runtime-text">
            沙箱运行提示：{runtimeErrors[runtimeErrors.length - 1]}
          </span>
          <button
            type="button"
            className="sn-btn sn-btn-ghost sn-btn-sm"
            aria-label="忽略提示"
            onClick={() => setRuntimeErrors([])}
          >
            <X size={13} />
          </button>
        </div>
      )}
      <iframe
        key={`${srcUrl || "srcdoc"}:${reloadKey}`}
        ref={iframeRef}
        title={title || "交互式学习网页预览"}
        className="sn-html-sandbox-iframe"
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        src={remote ? undefined : srcUrl || undefined}
        srcDoc={srcUrl ? undefined : previewHtml}
        onLoad={postTheme}
        data-testid="html-sandbox-iframe"
      />
    </div>
  )
}
