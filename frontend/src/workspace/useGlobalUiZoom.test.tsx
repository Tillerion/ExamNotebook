// @vitest-environment jsdom
import { act, useState } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  DEFAULT_UI_SCALE,
  MAX_UI_SCALE,
  MIN_UI_SCALE,
  type UiScale,
} from "./preferences"
import { TabZoomBoundary } from "./tabs/TabZoomBoundary"
import {
  computeSteppedUiScale,
  isInsideLocalPinchCanvas,
  isInsideLocalWheelZoomSurface,
  resolveGlobalUiZoomKeyAction,
  shouldBlockRootPinchTouchEvent,
  UI_SCALE_HUD_DURATION_MS,
  useGlobalUiZoom,
} from "./useGlobalUiZoom"
import { WorkspaceScaleControl } from "./WorkspaceScaleControl"
import { WideViewer } from "./WideViewer"
import { usePlotPinch } from "./journal/v4/usePlotPinch"
import { MermaidDiagramView } from "./journal/v4/MermaidDiagramView"

vi.mock("mermaid", () => ({
  default: {
    initialize: vi.fn(),
    parse: vi.fn(async () => true),
    render: vi.fn(async () => ({
      svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360" width="640" height="360"><g><rect width="120" height="40" /></g></svg>',
    })),
  },
}))

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  container = document.createElement("div")
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  vi.useRealTimers()
  act(() => {
    root.unmount()
  })
  container.remove()
})

function makeTwoFingerTouchEvent(
  type: "touchstart" | "touchmove" | "touchend",
  target: EventTarget,
  points: Array<{ clientX: number; clientY: number; target?: EventTarget }>,
): Event {
  const ev = new Event(type, { bubbles: true, cancelable: true })
  const list = points.map((p, idx) => ({
    identifier: idx + 1,
    clientX: p.clientX,
    clientY: p.clientY,
    target: p.target ?? target,
  }))
  Object.defineProperty(ev, "touches", { value: list })
  return ev
}

function ZoomHarness({ initialScale = DEFAULT_UI_SCALE }: { initialScale?: UiScale }) {
  const [uiScale, setUiScale] = useState<UiScale>(initialScale)
  const { hudPercent, hudVisible } = useGlobalUiZoom({
    uiScale,
    onScaleChange: setUiScale,
  })
  return (
    <div className="sn-workspace" data-scale={String(uiScale)}>
      <aside className="sn-pane sn-pane-sources">
        <div className="sn-sources-panel" data-testid="sources-panel">
          Sources
        </div>
      </aside>
      <main className="sn-pane sn-pane-main">
        <TabZoomBoundary tabId="tab-note-1" enabled={true}>
          <div data-testid="center-tab-body">Center Note Content</div>
        </TabZoomBoundary>
      </main>
      <aside className="sn-settings-center" data-testid="settings-panel">
        <WorkspaceScaleControl value={uiScale} onChange={setUiScale} />
      </aside>
      <div data-document-pinch="true" data-testid="doc-pinch-canvas">
        PDF Canvas
      </div>
      <div className="sn-forge-mindmap-host" data-testid="mindmap-canvas">
        MindMap
      </div>
      <div data-plot-pinch="true" data-testid="plot-pinch-canvas">
        Plot
      </div>
      {hudPercent !== null && (
        <div
          className="sn-ui-scale-hud"
          data-testid="ui-scale-hud"
          data-visible={hudVisible ? "true" : "false"}
        >
          界面缩放 {hudPercent}%
        </div>
      )}
    </div>
  )
}

describe("useGlobalUiZoom pure helpers", () => {
  it("clamps stepped uiScale cleanly within 50%-200% and resets to 100%", () => {
    expect(computeSteppedUiScale(1, "in", 5)).toBe(1.05)
    expect(computeSteppedUiScale(1, "out", 5)).toBe(0.95)
    expect(computeSteppedUiScale(1.98, "in", 10)).toBe(MAX_UI_SCALE)
    expect(computeSteppedUiScale(0.52, "out", 10)).toBe(MIN_UI_SCALE)
    expect(computeSteppedUiScale(1.45, "reset", 10)).toBe(DEFAULT_UI_SCALE)
  })

  it("recognizes Ctrl/Cmd zoom keyboard shortcuts without capturing Alt or unrelated keys", () => {
    const base = {
      ctrlKey: true,
      metaKey: false,
      altKey: false,
      shiftKey: false,
      defaultPrevented: false,
      isComposing: false,
    }
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "=", code: "Equal" })).toBe("in")
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "+", shiftKey: true, code: "Equal" })).toBe("in")
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "+", code: "NumpadAdd" })).toBe("in")
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "-", code: "Minus" })).toBe("out")
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "-", code: "NumpadSubtract" })).toBe("out")
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "0", code: "Digit0" })).toBe("reset")
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "0", code: "Numpad0" })).toBe("reset")
    expect(resolveGlobalUiZoomKeyAction({ ...base, ctrlKey: false, metaKey: true, key: "0", code: "Digit0" })).toBe("reset")

    // Must ignore Alt combos, plain keys, composing, or already-handled shortcuts
    expect(resolveGlobalUiZoomKeyAction({ ...base, altKey: true, key: "=", code: "Equal" })).toBeNull()
    expect(resolveGlobalUiZoomKeyAction({ ...base, ctrlKey: false, key: "=", code: "Equal" })).toBeNull()
    expect(resolveGlobalUiZoomKeyAction({ ...base, defaultPrevented: true, key: "0", code: "Digit0" })).toBeNull()
    expect(resolveGlobalUiZoomKeyAction({ ...base, isComposing: true, key: "=", code: "Equal" })).toBeNull()
    expect(resolveGlobalUiZoomKeyAction({ ...base, key: "k", code: "KeyK" })).toBeNull()
  })

  it("distinguishes local pinch canvases from outer shell areas", () => {
    const outer = document.createElement("div")
    outer.className = "sn-sources-panel"
    const pdf = document.createElement("div")
    pdf.setAttribute("data-document-pinch", "true")
    const mindmap = document.createElement("div")
    mindmap.className = "sn-forge-mindmap-host"
    const plot = document.createElement("div")
    plot.setAttribute("data-plot-pinch", "true")
    container.append(outer, pdf, mindmap, plot)

    expect(isInsideLocalPinchCanvas(outer)).toBe(false)
    expect(isInsideLocalWheelZoomSurface(outer)).toBe(false)
    expect(isInsideLocalPinchCanvas(pdf)).toBe(true)
    expect(isInsideLocalPinchCanvas(mindmap)).toBe(true)
    expect(isInsideLocalPinchCanvas(plot)).toBe(true)

    expect(
      shouldBlockRootPinchTouchEvent({
        touches: [{ target: outer }],
        target: outer,
        cancelable: true,
        defaultPrevented: false,
      }),
    ).toBe(false)

    expect(
      shouldBlockRootPinchTouchEvent({
        touches: [{ target: outer }, { target: outer }],
        target: outer,
        cancelable: true,
        defaultPrevented: false,
      }),
    ).toBe(true)

    expect(
      shouldBlockRootPinchTouchEvent({
        touches: [{ target: pdf }, { target: pdf }],
        target: pdf,
        cancelable: true,
        defaultPrevented: false,
      }),
    ).toBe(false)

    // Cross-boundary pinch (one finger inside canvas, one outside) must be blocked
    expect(
      shouldBlockRootPinchTouchEvent({
        touches: [{ target: pdf }, { target: outer }],
        target: pdf,
        cancelable: true,
        defaultPrevented: false,
      }),
    ).toBe(true)
  })
})

describe("global UI zoom integration with WorkspaceScaleControl & TabZoomBoundary", () => {
  it("drives uiScale via Ctrl+wheel and Ctrl++/Ctrl+-/Ctrl+0 on outer panels, syncs focused input, and shows HUD", () => {
    vi.useFakeTimers()
    act(() => {
      root.render(<ZoomHarness />)
    })

    const workspace = container.querySelector<HTMLElement>(".sn-workspace")!
    const sources = container.querySelector<HTMLElement>('[data-testid="sources-panel"]')!
    const slider = container.querySelector<HTMLInputElement>('input[type="range"]')!
    const numberInput = container.querySelector<HTMLInputElement>('input[type="number"]')!

    // Focus the settings number input to verify external updates STILL sync draftPercent!
    act(() => {
      numberInput.focus()
    })
    expect(document.activeElement).toBe(numberInput)

    // Ctrl+wheel up on SourcesPanel -> +5% (105%)
    const wheelUp = new WheelEvent("wheel", {
      deltaY: -120,
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      sources.dispatchEvent(wheelUp)
    })
    expect(wheelUp.defaultPrevented).toBe(true)
    expect(workspace.getAttribute("data-scale")).toBe("1.05")
    expect(slider.value).toBe("105")
    expect(numberInput.value).toBe("105")

    const hud = container.querySelector<HTMLElement>('[data-testid="ui-scale-hud"]')!
    expect(hud.getAttribute("data-visible")).toBe("true")
    expect(hud.textContent).toContain("界面缩放 105%")

    // Ctrl++ -> +10% (115%)
    const keyPlus = new KeyboardEvent("keydown", {
      key: "=",
      code: "Equal",
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      window.dispatchEvent(keyPlus)
    })
    expect(keyPlus.defaultPrevented).toBe(true)
    expect(workspace.getAttribute("data-scale")).toBe("1.15")
    expect(slider.value).toBe("115")
    expect(numberInput.value).toBe("115")
    expect(hud.textContent).toContain("115%")

    // Ctrl+- -> -10% (105%)
    const keyMinus = new KeyboardEvent("keydown", {
      key: "-",
      code: "Minus",
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      window.dispatchEvent(keyMinus)
    })
    expect(keyMinus.defaultPrevented).toBe(true)
    expect(workspace.getAttribute("data-scale")).toBe("1.05")
    expect(numberInput.value).toBe("105")

    // Ctrl+0 -> reset 100%
    const keyZero = new KeyboardEvent("keydown", {
      key: "0",
      code: "Digit0",
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      window.dispatchEvent(keyZero)
    })
    expect(keyZero.defaultPrevented).toBe(true)
    expect(workspace.getAttribute("data-scale")).toBe("1")
    expect(slider.value).toBe("100")
    expect(numberInput.value).toBe("100")
    expect(hud.textContent).toContain("100%")

    // HUD fades out after timeout
    act(() => {
      vi.advanceTimersByTime(UI_SCALE_HUD_DURATION_MS + 50)
    })
    expect(hud.getAttribute("data-visible")).toBe("false")
  })

  it("accumulates small trackpad deltas without immediately slamming to max and clamps at 50%-200%", () => {
    act(() => {
      root.render(<ZoomHarness initialScale={1.95} />)
    })
    const workspace = container.querySelector<HTMLElement>(".sn-workspace")!
    const sources = container.querySelector<HTMLElement>('[data-testid="sources-panel"]')!

    // Small delta below threshold (20px) is prevented but does not yet step
    act(() => {
      sources.dispatchEvent(
        new WheelEvent("wheel", { deltaY: -20, ctrlKey: true, bubbles: true, cancelable: true }),
      )
    })
    expect(workspace.getAttribute("data-scale")).toBe("1.95")

    // Second small delta crosses threshold (50px total) -> steps +5% to 2.0 (clamped)
    act(() => {
      sources.dispatchEvent(
        new WheelEvent("wheel", { deltaY: -30, ctrlKey: true, bubbles: true, cancelable: true }),
      )
    })
    expect(workspace.getAttribute("data-scale")).toBe("2")

    // Further Ctrl++ stays clamped at 200%
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "+", code: "NumpadAdd", ctrlKey: true, bubbles: true, cancelable: true }),
      )
    })
    expect(workspace.getAttribute("data-scale")).toBe("2")
  })

  it("keeps TabZoomBoundary Ctrl+wheel strictly local without altering global uiScale", () => {
    act(() => {
      root.render(<ZoomHarness />)
    })

    const workspace = container.querySelector<HTMLElement>(".sn-workspace")!
    const boundary = container.querySelector<HTMLElement>("[data-tab-zoom-boundary]")!
    const tabBody = container.querySelector<HTMLElement>('[data-testid="center-tab-body"]')!
    const numberInput = container.querySelector<HTMLInputElement>('input[type="number"]')!

    expect(boundary.getAttribute("data-tab-zoom")).toBe("1")
    expect(workspace.getAttribute("data-scale")).toBe("1")

    const localWheel = new WheelEvent("wheel", {
      deltaY: -120,
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      tabBody.dispatchEvent(localWheel)
    })

    expect(localWheel.defaultPrevented).toBe(true)
    expect(Number(boundary.getAttribute("data-tab-zoom"))).toBeGreaterThan(1)
    // Global uiScale and Settings input MUST remain untouched at 100%!
    expect(workspace.getAttribute("data-scale")).toBe("1")
    expect(numberInput.value).toBe("100")
    expect(container.querySelector('[data-testid="ui-scale-hud"]')).toBeNull()
  })

  it("blocks two-finger pinch & gesturestart on outer shell, allows single-finger scroll and local canvases", () => {
    act(() => {
      root.render(<ZoomHarness />)
    })

    const sources = container.querySelector<HTMLElement>('[data-testid="sources-panel"]')!
    const docCanvas = container.querySelector<HTMLElement>('[data-testid="doc-pinch-canvas"]')!
    const mindmap = container.querySelector<HTMLElement>('[data-testid="mindmap-canvas"]')!
    const plotCanvas = container.querySelector<HTMLElement>('[data-testid="plot-pinch-canvas"]')!

    // Single finger on SourcesPanel -> MUST NOT preventDefault
    const singleTouch = makeTwoFingerTouchEvent("touchmove", sources, [{ clientX: 50, clientY: 120 }])
    sources.dispatchEvent(singleTouch)
    expect(singleTouch.defaultPrevented).toBe(false)

    // Two fingers on SourcesPanel -> MUST preventDefault
    const outerPinch = makeTwoFingerTouchEvent("touchmove", sources, [
      { clientX: 40, clientY: 120 },
      { clientX: 140, clientY: 120 },
    ])
    sources.dispatchEvent(outerPinch)
    expect(outerPinch.defaultPrevented).toBe(true)

    // Safari gesturestart on SourcesPanel -> MUST preventDefault
    const outerGesture = new Event("gesturestart", { bubbles: true, cancelable: true })
    sources.dispatchEvent(outerGesture)
    expect(outerGesture.defaultPrevented).toBe(true)

    // Two fingers inside legitimate local canvases -> root guard MUST NOT block
    for (const canvas of [docCanvas, mindmap, plotCanvas]) {
      const canvasPinch = makeTwoFingerTouchEvent("touchmove", canvas, [
        { clientX: 40, clientY: 120 },
        { clientX: 160, clientY: 120 },
      ])
      canvas.dispatchEvent(canvasPinch)
      expect(canvasPinch.defaultPrevented).toBe(false)

      const canvasGesture = new Event("gesturestart", { bubbles: true, cancelable: true })
      canvas.dispatchEvent(canvasGesture)
      expect(canvasGesture.defaultPrevented).toBe(false)
    }
  })
})

describe("native non-passive local canvas listeners (usePlotPinch & MermaidDiagramView)", () => {
  it("usePlotPinch attaches native { passive: false } listeners, scales on 2-finger pinch, and ignores 1-finger", () => {
    const addSpy = vi.spyOn(HTMLElement.prototype, "addEventListener")

    function PlotHarness({ enabled = true }: { enabled?: boolean }) {
      const [scale, setScale] = useState(1)
      const pinch = usePlotPinch(scale, (v) => setScale(Math.round(v * 100) / 100), enabled)
      return (
        <div {...pinch} data-testid="plot-host" data-scale={String(scale)}>
          Chart
        </div>
      )
    }

    act(() => {
      root.render(<PlotHarness enabled={true} />)
    })

    const host = container.querySelector<HTMLElement>('[data-testid="plot-host"]')!
    expect(host.getAttribute("data-plot-pinch")).toBe("true")

    const touchMoveCall = addSpy.mock.calls.find(
      ([type, , opts]) =>
        type === "touchmove" && typeof opts === "object" && opts !== null && (opts as AddEventListenerOptions).passive === false,
    )
    expect(touchMoveCall).toBeTruthy()

    // Single finger must NOT preventDefault
    const single = makeTwoFingerTouchEvent("touchmove", host, [{ clientX: 10, clientY: 20 }])
    act(() => {
      host.dispatchEvent(single)
    })
    expect(single.defaultPrevented).toBe(false)

    // Two-finger pinch from distance 100 -> 150 scales 1.0 -> 1.5 and prevents default
    const start = makeTwoFingerTouchEvent("touchstart", host, [
      { clientX: 0, clientY: 0 },
      { clientX: 100, clientY: 0 },
    ])
    const move = makeTwoFingerTouchEvent("touchmove", host, [
      { clientX: 0, clientY: 0 },
      { clientX: 150, clientY: 0 },
    ])
    act(() => {
      host.dispatchEvent(start)
      host.dispatchEvent(move)
    })
    expect(start.defaultPrevented).toBe(true)
    expect(move.defaultPrevented).toBe(true)
    expect(host.getAttribute("data-scale")).toBe("1.5")

    addSpy.mockRestore()
  })

  it("MermaidDiagramView lightbox attaches native non-passive wheel and does not leak Ctrl+wheel to global uiScale", async () => {
    const addSpy = vi.spyOn(HTMLElement.prototype, "addEventListener")

    function MermaidWithGlobalZoom() {
      const [uiScale, setUiScale] = useState<UiScale>(1)
      useGlobalUiZoom({ uiScale, onScaleChange: setUiScale })
      return (
        <div data-testid="global-wrap" data-scale={String(uiScale)}>
          <MermaidDiagramView chart={"graph TD\nA-->B"} title="流程图" />
        </div>
      )
    }

    await act(async () => {
      root.render(<MermaidWithGlobalZoom />)
    })
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 30))
    })

    const expandBtn = container.querySelector<HTMLButtonElement>(
      'button[aria-label="放大"]',
    )
    expect(expandBtn).toBeTruthy()

    act(() => {
      expandBtn!.click()
    })

    const stage = document.querySelector<HTMLElement>(".sn-v4-mermaid-lightbox-stage")!
    expect(stage).toBeTruthy()
    expect(stage.getAttribute("data-plot-pinch")).toBe("true")

    const wheelRegistration = addSpy.mock.calls.find(
      ([type, , opts]) =>
        type === "wheel" && typeof opts === "object" && opts !== null && (opts as AddEventListenerOptions).passive === false,
    )
    expect(wheelRegistration).toBeTruthy()

    const wheelEv = new WheelEvent("wheel", {
      deltaY: -120,
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      stage.dispatchEvent(wheelEv)
    })

    expect(wheelEv.defaultPrevented).toBe(true)
    expect(document.querySelector('[data-testid="mermaid-zoom-pct"]')?.textContent).toBe("115%")
    // Global uiScale must stay 1
    expect(container.querySelector('[data-testid="global-wrap"]')?.getAttribute("data-scale")).toBe("1")

    addSpy.mockRestore()
  })

  it("P1-1: Mermaid lightbox Ctrl+=/Ctrl+-/Ctrl+0 scales ONLY global uiScale, while bare +/-/0 scales ONLY lightbox", async () => {
    function MermaidWithGlobalZoom() {
      const [uiScale, setUiScale] = useState<UiScale>(1)
      useGlobalUiZoom({ uiScale, onScaleChange: setUiScale })
      return (
        <div data-testid="global-wrap" data-scale={String(uiScale)}>
          <MermaidDiagramView chart={"graph TD\nA-->B"} title="键盘边界图" />
        </div>
      )
    }

    await act(async () => {
      root.render(<MermaidWithGlobalZoom />)
    })
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 30))
    })

    const expandBtn = container.querySelector<HTMLButtonElement>('button[aria-label="放大"]')!
    act(() => {
      expandBtn.click()
    })

    const wrap = container.querySelector<HTMLElement>('[data-testid="global-wrap"]')!
    const getMermaidPct = () =>
      document.querySelector('[data-testid="mermaid-zoom-pct"]')?.textContent

    expect(wrap.getAttribute("data-scale")).toBe("1")
    expect(getMermaidPct()).toBe("100%")

    // Ctrl+= -> global uiScale +10% (1.1), Mermaid zoomScale MUST stay 100%
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "=", code: "Equal", ctrlKey: true, bubbles: true, cancelable: true }),
      )
    })
    expect(wrap.getAttribute("data-scale")).toBe("1.1")
    expect(getMermaidPct()).toBe("100%")

    // Ctrl+- -> global uiScale -10% (1.0), Mermaid zoomScale MUST stay 100%
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "-", code: "Minus", ctrlKey: true, bubbles: true, cancelable: true }),
      )
    })
    expect(wrap.getAttribute("data-scale")).toBe("1")
    expect(getMermaidPct()).toBe("100%")

    // Step global to 1.1 then Ctrl+0 -> global resets to 1, Mermaid stays 100%
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "+", code: "Equal", ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true }),
      )
    })
    expect(wrap.getAttribute("data-scale")).toBe("1.1")
    expect(getMermaidPct()).toBe("100%")
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "0", code: "Digit0", ctrlKey: true, bubbles: true, cancelable: true }),
      )
    })
    expect(wrap.getAttribute("data-scale")).toBe("1")
    expect(getMermaidPct()).toBe("100%")

    // Bare + / - / 0 -> ONLY Mermaid zoomScale changes, global uiScale stays 1
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "+", code: "Equal", bubbles: true, cancelable: true }),
      )
    })
    expect(getMermaidPct()).toBe("120%")
    expect(wrap.getAttribute("data-scale")).toBe("1")

    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "-", code: "Minus", bubbles: true, cancelable: true }),
      )
    })
    expect(getMermaidPct()).toBe("100%")
    expect(wrap.getAttribute("data-scale")).toBe("1")

    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "+", code: "Equal", bubbles: true, cancelable: true }),
      )
    })
    expect(getMermaidPct()).toBe("120%")
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "0", code: "Digit0", bubbles: true, cancelable: true }),
      )
    })
    expect(getMermaidPct()).toBe("100%")
    expect(wrap.getAttribute("data-scale")).toBe("1")

    // Escape still closes the lightbox cleanly
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true, cancelable: true }),
      )
    })
    expect(document.querySelector(".sn-v4-mermaid-lightbox-stage")).toBeNull()
  })

  it("P2-3: WideViewer consumes Ctrl+wheel locally via native { passive: false } listener and cleans up on close", () => {
    const dialogProto = HTMLDialogElement.prototype as unknown as {
      showModal?: () => void
      close?: () => void
    }
    const origShowModal = dialogProto.showModal
    const origClose = dialogProto.close
    dialogProto.showModal = function (this: HTMLDialogElement) {
      this.setAttribute("open", "")
    }
    dialogProto.close = function (this: HTMLDialogElement) {
      this.removeAttribute("open")
    }
    const addSpy = vi.spyOn(HTMLElement.prototype, "addEventListener")
    const removeSpy = vi.spyOn(HTMLElement.prototype, "removeEventListener")
    try {

    function WideViewerWithGlobalZoom() {
      const [uiScale, setUiScale] = useState<UiScale>(1)
      useGlobalUiZoom({ uiScale, onScaleChange: setUiScale })
      return (
        <div data-testid="wide-global-wrap" data-scale={String(uiScale)}>
          <WideViewer name="测试表格">
            <table><tbody><tr><td>Cell</td></tr></tbody></table>
          </WideViewer>
        </div>
      )
    }

    act(() => {
      root.render(<WideViewerWithGlobalZoom />)
    })

    const openBtn = container.querySelector<HTMLButtonElement>('button[aria-label="全屏查看测试表格"]')!
    expect(openBtn).toBeTruthy()
    act(() => {
      openBtn.click()
    })

    const dialog = document.querySelector<HTMLElement>(".wide-viewer")!
    const section = dialog.querySelector<HTMLElement>("section[data-plot-pinch='true']")!
    expect(section).toBeTruthy()

    const wheelAdded = addSpy.mock.calls.filter(
      ([type, , opts]) =>
        type === "wheel" && typeof opts === "object" && opts !== null && (opts as AddEventListenerOptions).passive === false,
    )
    expect(wheelAdded.length).toBeGreaterThanOrEqual(1)

    const wheelEv = new WheelEvent("wheel", {
      deltaY: -120,
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      section.dispatchEvent(wheelEv)
    })

    expect(wheelEv.defaultPrevented).toBe(true)
    const resetBtn = dialog.querySelector<HTMLButtonElement>('button[aria-label="复位"]')!
    expect(resetBtn.textContent).toBe("115%")
    // Global uiScale must remain untouched
    expect(container.querySelector('[data-testid="wide-global-wrap"]')?.getAttribute("data-scale")).toBe("1")

    // Closing removes the native wheel listener cleanly
    const closeBtn = dialog.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')!
    act(() => {
      closeBtn.click()
    })
    expect(document.querySelector(".wide-viewer")).toBeNull()
    const wheelRemoved = removeSpy.mock.calls.filter(([type]) => type === "wheel")
    expect(wheelRemoved.length).toBeGreaterThanOrEqual(1)

    } finally {
      addSpy.mockRestore()
      removeSpy.mockRestore()
      dialogProto.showModal = origShowModal
      dialogProto.close = origClose
    }
  })

  it("P2-2: WorkspaceScaleControl clears lastTypedPercentRef even when parent overrides value", () => {
    function ControlledScaleHarness() {
      const [scale, setScale] = useState<UiScale>(1)
      return (
        <div>
          <WorkspaceScaleControl
            value={scale}
            onChange={(next) => {
              // Simulate a parent clamping/overriding 1.3 -> 1.2
              setScale(next === 1.3 ? 1.2 : next)
            }}
          />
          <button type="button" data-testid="force-130" onClick={() => setScale(1.3)}>
            force 130
          </button>
        </div>
      )
    }

    act(() => {
      root.render(<ControlledScaleHarness />)
    })

    const input = container.querySelector<HTMLInputElement>('input[type="number"]')!
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), "value")?.set

    act(() => {
      input.focus()
      setter?.call(input, "130")
      input.dispatchEvent(new Event("input", { bubbles: true }))
    })
    // Parent overrode 130 -> 120, so input synced to 120 and cleared stale lastTypedPercentRef
    expect(input.value).toBe("120")

    // Now an external update sets scale to 1.3 -> must NOT be skipped by stale ref!
    act(() => {
      container.querySelector<HTMLButtonElement>('[data-testid="force-130"]')!.click()
    })
    expect(input.value).toBe("130")
  })
})
