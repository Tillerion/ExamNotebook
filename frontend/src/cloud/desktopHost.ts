export type DesktopHost = {
  id: string
  online: boolean
  proxy: boolean
  codex: boolean
  tray: boolean
  url: string
}

export type DesktopAction =
  | `catalog:${string}`
  | `verify:${string}`
  | `openSourceLocal:${string}:${string}:${string}`
  | `syncSourceLocal:${string}:${string}:${string}`
  | "mode"
  | "proxy"
  | "codex"
  | "tray"
  | "login"
  | "local"
  | "copy"
  | "logs"
  | "reset-password"

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const SOURCE_LOCAL_RE = /^(openSourceLocal|syncSourceLocal):[a-f0-9]{32}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/

// Presentation only. The shell independently verifies source, navigation,
// document, command and confirmation, with no authority from page flags.
export function desktopControls(page: Window, gateway: boolean, remote: boolean, profile?: string) {
  const host: DesktopHost | undefined = Reflect.get(page, "__examHost")
  const bridge = Reflect.get(page, "chrome")?.webview
  if (!host || page !== page.top || typeof bridge?.postMessage !== "function" ||
      Reflect.get(page, "__examExternalWorkspace") || !/^[a-f0-9]{32}$/.test(host.id) ||
      host.online !== gateway || remote !== gateway ||
      (gateway && (profile !== "personal" || host.url !== page.location.origin + "/"))) return null
  const id = host.id
  return { host, send(action: DesktopAction) {
    if (Reflect.get(page, "__examHost")?.id !== id || Reflect.get(page, "__examExternalWorkspace")) return
    if ((action === "login" && !host.codex) || (!gateway && ["login", "local", "copy"].includes(action))) return
    if (action.startsWith("openSourceLocal:") || action.startsWith("syncSourceLocal:")) {
      if (!gateway || !SOURCE_LOCAL_RE.test(action)) return
      bridge.postMessage(id + ":" + action)
      return
    }
    if (action.includes(":") && (!gateway || !host.codex || !/^(catalog|verify):[a-f0-9]{32}$/.test(action))) return
    bridge.postMessage(id + ":" + action)
  } }
}

export type DesktopSourceLocalResult = {
  ticket: string
  ok: boolean
  code?: string
  opened?: boolean
  filename?: string
  source_id?: string
  changed?: boolean
  version?: number
  size?: number
  sha256?: string
}

function randomTicket(): string {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("")
}

export function requestDesktopSourceLocal(
  controls: NonNullable<ReturnType<typeof desktopControls>>,
  action: "openSourceLocal" | "syncSourceLocal",
  notebookId: string,
  sourceId: string,
  timeoutMs = 20000,
): Promise<DesktopSourceLocalResult> {
  const nb = notebookId.trim().toLowerCase()
  const src = sourceId.trim().toLowerCase()
  if (!UUID_RE.test(nb) || !UUID_RE.test(src)) {
    return Promise.reject(new Error("无效的课程或资料标识。"))
  }
  const ticket = randomTicket()
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      window.removeEventListener("exam-source-local", onReply)
      reject(new Error("等待电脑本机响应超时，请稍后重试。"))
    }, timeoutMs)
    const onReply = (event: Event) => {
      const detail = (event as CustomEvent<DesktopSourceLocalResult>).detail
      if (!detail || detail.ticket !== ticket) return
      window.clearTimeout(timer)
      window.removeEventListener("exam-source-local", onReply)
      if (!detail.ok) {
        reject(new Error(
          detail.code === "not_found"
            ? "资料原件文件不存在。"
            : detail.code === "local_open_failed"
              ? "无法调用系统默认程序打开该资料。"
              : "本机操作失败，请重试。",
        ))
        return
      }
      resolve(detail)
    }
    window.addEventListener("exam-source-local", onReply)
    controls.send(`${action}:${ticket}:${nb}:${src}`)
  })
}
