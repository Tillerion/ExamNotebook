export type DesktopHost = {
  id: string
  online: boolean
  proxy: boolean
  codex: boolean
  tray: boolean
  url: string
}

export type DesktopAction = `catalog:${string}` | `verify:${string}` | "mode" | "proxy" | "codex" | "tray" | "login" | "local" | "copy" | "reset-password"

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
    if (action.includes(":") && (!gateway || !host.codex || !/^(catalog|verify):[a-f0-9]{32}$/.test(action))) return
    bridge.postMessage(id + ":" + action)
  } }
}
