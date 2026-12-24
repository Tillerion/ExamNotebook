// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, describe, expect, test, vi } from "vitest"
import type { V4WidgetPart } from "./types"

const roots: Root[] = []
;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true

afterEach(() => {
  while (roots.length) {
    const r = roots.pop()
    act(() => r?.unmount())
  }
  document.body.innerHTML = ""
  vi.resetModules()
  vi.restoreAllMocks()
})

const samplePart: V4WidgetPart = {
  kind: "widget",
  id: "w-pr1-1",
  stage: "ready",
  streaming: false,
  meta: { title: "供求曲线微件", height: 260, libs: [] },
  style: ".demo{color:var(--sn-accent)}",
  html: '<div id="out">0</div><button id="btn">+1</button>',
  script: 'document.getElementById("btn").onclick=()=>{document.getElementById("out").textContent="1"}',
  raw: "<div>raw</div>",
}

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

describe("WidgetSandboxFrame personal vs strict cloud behavior", () => {
  test("getWidgetSandboxHostUrl selects /api/v1/sandbox/frame locally, /sandbox/frame in personal cloud, and null in strict", async () => {
    vi.doMock("../../../cloud/client", () => ({
      remote: false,
      allowRemoteSandbox: () => true,
      subscribe: () => () => {},
    }))
    const { getWidgetSandboxHostUrl } = await import("./WidgetSandboxFrame")
    expect(getWidgetSandboxHostUrl(false, true)).toBe("/api/v1/sandbox/frame")
    expect(getWidgetSandboxHostUrl(true, true)).toBe("/sandbox/frame")
    expect(getWidgetSandboxHostUrl(true, false)).toBeNull()
  })

  test("strict remote mode keeps disabled notice and mounts no iframe", async () => {
    vi.doMock("../../../cloud/client", () => ({
      remote: true,
      allowRemoteSandbox: () => false,
      subscribe: () => () => {},
    }))
    const { WidgetSandboxFrame } = await import("./WidgetSandboxFrame")
    const el = mount(<WidgetSandboxFrame part={samplePart} />)
    expect(el.querySelector('[role="note"]')?.textContent).toContain("远程工作区未开放交互代码运行")
    expect(el.querySelector("iframe")).toBeNull()
  })

  test("personal remote mode renders full widget frame with strict allow-scripts sandbox", async () => {
    vi.doMock("../../../cloud/client", () => ({
      remote: true,
      allowRemoteSandbox: () => true,
      subscribe: () => () => {},
    }))
    const { WidgetSandboxFrame } = await import("./WidgetSandboxFrame")
    const el = mount(<WidgetSandboxFrame part={samplePart} />)
    expect(el.querySelector('[role="note"]')).toBeNull()
    const iframe = el.querySelector("iframe")
    expect(iframe).not.toBeNull()
    expect(iframe?.getAttribute("sandbox")).toBe("allow-scripts")
    expect(iframe?.getAttribute("sandbox")).not.toContain("allow-same-origin")
    expect(iframe?.getAttribute("referrerpolicy")).toBe("no-referrer")
    expect(el.querySelector('button[aria-label="重置画布"]')).not.toBeNull()
    expect(el.querySelector('button[aria-label="放大全屏"]')).not.toBeNull()
    expect(el.querySelector('button[aria-label="查看源码"]')).not.toBeNull()
  })
})
