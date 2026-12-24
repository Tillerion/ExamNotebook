// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, describe, expect, test, vi } from "vitest"

const roots: Root[] = []
;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true

afterEach(() => {
  while (roots.length) {
    const r = roots.pop()
    act(() => r?.unmount())
  }
  document.body.innerHTML = ""
  document.documentElement.removeAttribute("data-theme")
  vi.resetModules()
  vi.restoreAllMocks()
})

function mount(node: React.ReactNode): HTMLDivElement {
  const host = document.createElement("div")
  document.body.appendChild(host)
  const root = createRoot(host)
  roots.push(root)
  act(() => {
    root.render(node)
  })
  return host
}

describe("HtmlSandboxFrame remote personal vs strict modes", () => {
  test("strict remote mode blocks script execution without mounting iframe or fetching", async () => {
    const apiFetch = vi.fn()
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      allowRemoteSandbox: () => false,
      subscribe: () => () => {},
      apiFetch,
    }))
    const { HtmlSandboxFrame } = await import("./HtmlSandboxFrame")
    const el = mount(
      <HtmlSandboxFrame
        srcUrl="/api/v1/notebooks/nb1/forge/html-artifacts/art1/preview"
        title="Strict Test"
        reloadKey={1}
      />,
    )
    expect(el.querySelector('[role="note"]')?.textContent).toContain("远程工作区不运行网页脚本")
    expect(el.querySelector("iframe")).toBeNull()
    expect(apiFetch).not.toHaveBeenCalled()
  })

  test("personal remote mode fetches authenticated preview and handshakes with /sandbox/html-host", async () => {
    const htmlPayload = "<!doctype html><html><body><h1>Forge Live</h1></body></html>"
    const apiFetch = vi.fn(async (_url: string, _init?: RequestInit) =>
      new Response(htmlPayload, {
        status: 200,
        headers: { "Content-Type": "text/html; charset=utf-8" },
      }),
    )
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      allowRemoteSandbox: () => true,
      subscribe: () => () => {},
      apiFetch,
    }))

    const { FORGE_HTML_HOST_URL, HtmlSandboxFrame } = await import("./HtmlSandboxFrame")
    const el = mount(
      <HtmlSandboxFrame
        srcUrl="/api/v1/notebooks/nb1/forge/html-artifacts/art1/preview?revision=1"
        title="Personal Demo"
        reloadKey={1}
      />,
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(apiFetch).toHaveBeenCalledTimes(1)
    expect(apiFetch.mock.calls[0][0]).toBe(
      "/api/v1/notebooks/nb1/forge/html-artifacts/art1/preview?revision=1",
    )

    const iframe = el.querySelector("iframe") as HTMLIFrameElement | null
    expect(iframe).not.toBeNull()
    expect(iframe?.getAttribute("sandbox")).toBe("allow-scripts")
    expect(iframe?.getAttribute("sandbox")).not.toContain("allow-same-origin")
    expect(iframe?.getAttribute("referrerpolicy")).toBe("no-referrer")
    expect(iframe?.getAttribute("src")).toBe(FORGE_HTML_HOST_URL)
    expect(iframe?.hasAttribute("srcdoc")).toBe(false)

    const posted: Array<unknown> = []
    const fakeWin = {
      postMessage: (msg: unknown) => {
        posted.push(msg)
      },
    } as unknown as Window
    Object.defineProperty(iframe, "contentWindow", { value: fakeWin, configurable: true })

    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: fakeWin,
          data: { type: "forge-html-host-ready", token: "tok-pr1" },
        }),
      )
    })

    expect(posted).toHaveLength(1)
    expect(posted[0]).toMatchObject({
      type: "forge-html-mount",
      token: "tok-pr1",
      html: htmlPayload,
      theme: "light",
      title: "Personal Demo",
    })

    // Wrong-token error is ignored; matching-token error is surfaced
    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: fakeWin,
          data: { type: "forge-html-error", token: "wrong-tok", message: "spoofed" },
        }),
      )
    })
    expect(el.querySelector('[role="alert"]')).toBeNull()

    act(() => {
      window.dispatchEvent(
        new MessageEvent("message", {
          source: fakeWin,
          data: { type: "forge-html-error", token: "tok-pr1", message: "ReferenceError: boom" },
        }),
      )
    })
    expect(el.querySelector('[role="alert"]')?.textContent).toContain("ReferenceError: boom")
  })

  test("personal remote mode surfaces fetch failure cleanly without mounting untrusted content", async () => {
    const apiFetch = vi.fn(async () => new Response("Forbidden", { status: 403 }))
    vi.doMock("../../cloud/client", () => ({
      remote: true,
      allowRemoteSandbox: () => true,
      subscribe: () => () => {},
      apiFetch,
    }))

    const { HtmlSandboxFrame } = await import("./HtmlSandboxFrame")
    const el = mount(
      <HtmlSandboxFrame
        srcUrl="/api/v1/notebooks/nb1/forge/html-artifacts/art1/preview"
        title="Denied"
        reloadKey={1}
      />,
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(el.querySelector('[role="alert"]')?.textContent).toContain("未开放交互网页预览")
    expect(el.querySelector("iframe")).toBeNull()
  })

  test("local mode keeps direct iframe src without calling apiFetch", async () => {
    const apiFetch = vi.fn()
    vi.doMock("../../cloud/client", () => ({
      remote: false,
      allowRemoteSandbox: () => true,
      subscribe: () => () => {},
      apiFetch,
    }))

    const { HtmlSandboxFrame } = await import("./HtmlSandboxFrame")
    const el = mount(
      <HtmlSandboxFrame
        srcUrl="/api/v1/notebooks/nb1/forge/html-artifacts/art1/preview"
        title="Local Mode"
        reloadKey={2}
      />,
    )

    const iframe = el.querySelector("iframe")
    expect(iframe).not.toBeNull()
    expect(iframe?.getAttribute("src")).toBe(
      "/api/v1/notebooks/nb1/forge/html-artifacts/art1/preview",
    )
    expect(iframe?.getAttribute("sandbox")).toBe("allow-scripts")
    expect(apiFetch).not.toHaveBeenCalled()
  })
})
