import { describe, expect, it, vi } from "vitest"
import { phoneAddress } from "./HostQr"
import { desktopControls } from "./desktopHost"

function fixture() {
  const postMessage = vi.fn()
  const host = { id: "a".repeat(32), online: true, codex: true, url: "https://host.test/" }
  const page = { __examHost: host, chrome: { webview: { postMessage } },
    location: { origin: "https://host.test" } } as unknown as Window
  Reflect.set(page, "top", page)
  return { page, host, postMessage }
}

describe("desktop settings", () => {
  it("allows directory tickets only in the current subscribed personal shell", () => {
    const {page, host, postMessage} = fixture()
    const ticket = "b".repeat(32)
    const controls = desktopControls(page, true, true, "personal")!
    controls.send(`catalog:${ticket}`)
    controls.send(`verify:${ticket}`)
    controls.send("catalog:malformed")
    const stamp = host.id
    host.codex = false
    controls.send(`catalog:${ticket}`)
    host.codex = true
    host.id = "c".repeat(32)
    controls.send(`verify:${ticket}`)
    host.online = false
    desktopControls(page, false, false)!.send(`catalog:${ticket}`)
    expect(postMessage.mock.calls).toEqual([[`${stamp}:catalog:${ticket}`],[`${stamp}:verify:${ticket}`]])
  })
  it("sends only a command and document ID, never an HTTP request", () => {
    const {page, host, postMessage} = fixture()
    const controls = desktopControls(page, true, true, "personal")!
    controls.send("login")
    controls.send("local")
    controls.send("reset-password")
    expect(postMessage.mock.calls).toEqual([[host.id + ":login"], [host.id + ":local"], [host.id + ":reset-password"]])
    host.id = "b".repeat(32)
    controls.send("login")
    expect(postMessage).toHaveBeenCalledTimes(3)
  })

  it("rejects external workspaces, missing shell, frames and mismatched origin", () => {
    for (const change of [{__examExternalWorkspace:true}, {chrome:undefined}, {top:{}},
      {location:{origin:"https://other.test"}}, {__examHost:{online:true,id:"fake"}}]) {
      const {page} = fixture()
      Object.assign(page, change)
      expect(desktopControls(page, true, true, "personal")).toBeNull()
    }
  })

  it("keeps strict, standalone remote and disabled subscriptions out", () => {
    const {page, host, postMessage} = fixture()
    expect(desktopControls(page, true, true, "strict")).toBeNull()
    expect(desktopControls(page, false, true, "personal")).toBeNull()
    host.codex = false
    desktopControls(page, true, true, "personal")!.send("login")
    expect(postMessage).not.toHaveBeenCalled()
  })
})

it("encodes only canonical personal gateway URLs", () => {
  const url = "https://laptop.test-net.ts.net:8443/"
  expect(phoneAddress(url)).toBe(url)
  for (const value of [url+"?token=s", url+"#fragment", url+"api", url.replace("https","http"),
    url.replace("laptop","user:pass@laptop"), url.replace("8443","1234"),
    url.replace("ts.net","ts.net.invalid"), url.replace("test-net.",""), "invalid"]) {
    expect(phoneAddress(value)).toBeUndefined()
  }
})
