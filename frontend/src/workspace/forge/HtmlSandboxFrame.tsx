import { allowRemoteSandbox, apiFetch, remote, subscribe } from "../../cloud/client"
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react"
import { AlertTriangle, X } from "lucide-react"

export interface HtmlSandboxFrameProps {
  srcUrl?: string
  previewHtml?: string
  title: string
  reloadKey: number
}

export const FORGE_HTML_HOST_URL = "/sandbox/html-host"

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
 * - Local mode: loads /api/v1/.../preview directly in sandboxed iframe
 * - Personal remote mode: fetches HTML via authenticated apiFetch and posts it with a one-time
 *   frame token handshake into the static /sandbox/html-host isolated frame
 * - Strict remote mode: refuses script execution and mounts no sandbox iframe
 */
export function HtmlSandboxFrame({ srcUrl, previewHtml, title, reloadKey }: HtmlSandboxFrameProps) {
  const iframeRef = useRef<HTMLIFrameElement | null>(null)
  const [runtimeErrors, setRuntimeErrors] = useState<string[]>([])
  const [fetchError, setFetchError] = useState<string | null>(null)
  const [loadingRemote, setLoadingRemote] = useState(false)

  const sandboxAllowed = useSyncExternalStore(
    subscribe,
    allowRemoteSandbox,
    allowRemoteSandbox,
  )
  const useRemoteHostedFrame = remote && sandboxAllowed

  const hostTokenRef = useRef<string | null>(null)
  const fetchedHtmlRef = useRef<string | null>(null)
  const mountedFrameRef = useRef(false)
  const titleRef = useRef(title)
  titleRef.current = title

  const tryMountHostedHtml = useCallback(() => {
    const win = iframeRef.current?.contentWindow
    const token = hostTokenRef.current
    const html = fetchedHtmlRef.current
    if (!useRemoteHostedFrame || !win || !token || html === null || mountedFrameRef.current) {
      return
    }
    mountedFrameRef.current = true
    try {
      win.postMessage(
        {
          type: "forge-html-mount",
          token,
          html,
          theme: readCurrentTheme(),
          title: titleRef.current || "交互式学习网页预览",
        },
        "*",
      )
    } catch {
      mountedFrameRef.current = false
    }
  }, [useRemoteHostedFrame])

  const postTheme = useCallback(() => {
    const win = iframeRef.current?.contentWindow
    if (!win) return
    if (useRemoteHostedFrame) {
      const token = hostTokenRef.current
      if (!token) return
      try {
        win.postMessage({ type: "forge-theme", token, theme: readCurrentTheme() }, "*")
      } catch {
        // ignore
      }
      return
    }
    try {
      win.postMessage({ type: "forge-theme", theme: readCurrentTheme() }, "*")
    } catch {
      // ignore
    }
  }, [useRemoteHostedFrame])

  const latestRef = useRef({
    useRemoteHostedFrame,
    tryMountHostedHtml,
  })
  latestRef.current = {
    useRemoteHostedFrame,
    tryMountHostedHtml,
  }

  useEffect(() => {
    setRuntimeErrors([])
    setFetchError(null)
    hostTokenRef.current = null
    fetchedHtmlRef.current = null
    mountedFrameRef.current = false

    if (!useRemoteHostedFrame) {
      setLoadingRemote(false)
      return
    }

    if (!srcUrl) {
      fetchedHtmlRef.current = previewHtml ?? ""
      setLoadingRemote(false)
      tryMountHostedHtml()
      return
    }

    const controller = new AbortController()
    setLoadingRemote(true)
    void apiFetch(srcUrl, { signal: controller.signal })
      .then(async (res) => {
        if (controller.signal.aborted) return
        if (!res.ok) {
          setFetchError(
            res.status === 403
              ? "当前模式未开放交互网页预览。"
              : `交互网页预览加载失败（HTTP ${res.status}），请点击重新加载重试。`,
          )
          setLoadingRemote(false)
          return
        }
        const contentType = res.headers.get("content-type") || ""
        if (contentType && !contentType.toLowerCase().includes("text/html")) {
          setFetchError("交互网页预览响应格式异常。")
          setLoadingRemote(false)
          return
        }
        const html = await res.text()
        if (controller.signal.aborted) return
        fetchedHtmlRef.current = html
        setLoadingRemote(false)
        latestRef.current.tryMountHostedHtml()
      })
      .catch((err) => {
        if (controller.signal.aborted) return
        if (err && typeof err === "object" && "name" in err && err.name === "AbortError") {
          return
        }
        setFetchError("交互网页预览加载失败，请检查网络或点击重新加载重试。")
        setLoadingRemote(false)
      })

    return () => {
      controller.abort()
    }
  }, [useRemoteHostedFrame, srcUrl, previewHtml, reloadKey, tryMountHostedHtml])

  useEffect(() => {
    const onMessage = (ev: MessageEvent) => {
      if (!iframeRef.current || ev.source !== iframeRef.current.contentWindow) return
      const data = ev.data
      if (!data || typeof data !== "object") return

      if (
        latestRef.current.useRemoteHostedFrame &&
        data.type === "forge-html-host-ready" &&
        typeof data.token === "string" &&
        data.token
      ) {
        hostTokenRef.current = data.token
        mountedFrameRef.current = false
        latestRef.current.tryMountHostedHtml()
        return
      }

      if (data.type === "forge-html-error" && data.message) {
        if (latestRef.current.useRemoteHostedFrame && data.token !== hostTokenRef.current) {
          return
        }
        const msg = String(data.message).slice(0, 260)
        setRuntimeErrors((prev) => (prev.includes(msg) ? prev : [...prev.slice(-3), msg]))
      }
    }
    window.addEventListener("message", onMessage)
    return () => window.removeEventListener("message", onMessage)
  }, [])

  useEffect(() => {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return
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

  if (!sandboxAllowed) {
    return (
      <p role="note">
        远程工作区不运行网页脚本。可查看源码或下载离线 HTML，请仅运行可信内容。
      </p>
    )
  }

  return (
    <div className="sn-html-sandbox-wrap" data-testid="html-sandbox-wrap">
      {fetchError && (
        <div className="sn-html-runtime-alert" role="alert">
          <AlertTriangle size={14} aria-hidden="true" />
          <span className="sn-html-runtime-text">{fetchError}</span>
        </div>
      )}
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
      {useRemoteHostedFrame && loadingRemote && !fetchError && (
        <div className="sn-reader-status" role="status">
          正在加载安全沙箱预览…
        </div>
      )}
      {!fetchError && (
        <iframe
          key={`${srcUrl || "srcdoc"}:${reloadKey}`}
          ref={iframeRef}
          title={title || "交互式学习网页预览"}
          className="sn-html-sandbox-iframe"
          sandbox="allow-scripts"
          referrerPolicy="no-referrer"
          src={useRemoteHostedFrame ? FORGE_HTML_HOST_URL : srcUrl || undefined}
          srcDoc={useRemoteHostedFrame || srcUrl ? undefined : previewHtml}
          onLoad={useRemoteHostedFrame ? undefined : postTheme}
          data-testid="html-sandbox-iframe"
        />
      )}
    </div>
  )
}
