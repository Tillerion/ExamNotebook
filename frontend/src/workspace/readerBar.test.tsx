// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ReaderBar, ReaderRevealButton, useReaderBar } from "./ReaderBar"

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  container = document.createElement("div")
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => {
    root.unmount()
  })
  container.remove()
})

function Harness({
  docKey,
  immersiveAvailable = true,
  onBack = () => {},
}: {
  docKey: string
  immersiveAvailable?: boolean
  onBack?: () => void
}) {
  const bar = useReaderBar(docKey)
  return (
    <div className="sn-workspace" data-immersive={bar.hidden || undefined}>
      <header className="sn-topbar" inert={bar.hidden || undefined}>
        <ReaderBar
          bar={bar}
          title="测试文档"
          back={onBack}
          filter={false}
          immersiveAvailable={immersiveAvailable}
        />
      </header>
      {bar.hidden && <ReaderRevealButton bar={bar} />}
      <main className="sn-pane-main">
        <div className="sn-forge-paper-sheet" style={{ height: 400, overflowY: "auto" }}>
          <div style={{ height: 2400 }}>正文内容</div>
        </div>
      </main>
    </div>
  )
}

describe("ReaderBar Plan C (fixed bar + manual immersive only)", () => {
  it("never auto-hides or changes immersive state on wheel, touchmove, or scroll events", () => {
    const pushSpy = vi.spyOn(window.history, "pushState")
    act(() => {
      root.render(<Harness docKey="nb-1/tab-1/doc-1" />)
    })

    const workspace = container.querySelector(".sn-workspace") as HTMLElement
    const sheet = container.querySelector(".sn-forge-paper-sheet") as HTMLElement
    Object.defineProperty(sheet, "clientHeight", { configurable: true, value: 400 })
    expect(workspace.hasAttribute("data-immersive")).toBe(false)

    act(() => {
      for (let i = 1; i <= 10; i++) {
        sheet.dispatchEvent(new Event("touchmove", { bubbles: true }))
        sheet.dispatchEvent(new Event("wheel", { bubbles: true }))
        sheet.scrollTop = i % 2 ? 320 : 120
        sheet.dispatchEvent(new Event("scroll", { bubbles: false }))
      }
    })

    expect(workspace.hasAttribute("data-immersive")).toBe(false)
    expect(container.querySelector(".reader-reveal")).toBeNull()
    expect(pushSpy).not.toHaveBeenCalled()
    pushSpy.mockRestore()
  })

  it("toggles manual immersive mode via buttons and resets when document key changes", () => {
    act(() => {
      root.render(<Harness docKey="nb-1/tab-1/doc-1" />)
    })

    const workspace = container.querySelector(".sn-workspace") as HTMLElement
    const enterBtn = container.querySelector('button[aria-label="沉浸阅读"]') as HTMLButtonElement
    expect(enterBtn).toBeTruthy()
    expect(container.querySelector(".reader-reveal")).toBeNull()

    act(() => {
      enterBtn.click()
    })
    expect(workspace.getAttribute("data-immersive")).toBe("true")
    const revealBtn = container.querySelector('button[aria-label="显示阅读栏"]') as HTMLButtonElement
    expect(revealBtn).toBeTruthy()
    // .reader-reveal lives outside .sn-topbar so transform/inert on .sn-topbar never clips it
    expect(revealBtn.closest(".sn-topbar")).toBeNull()

    act(() => {
      revealBtn.click()
    })
    expect(workspace.hasAttribute("data-immersive")).toBe(false)
    expect(container.querySelector(".reader-reveal")).toBeNull()

    // Re-enter immersive then switch document key -> resets cleanly
    act(() => {
      enterBtn.click()
    })
    expect(workspace.getAttribute("data-immersive")).toBe("true")

    act(() => {
      root.render(<Harness docKey="nb-1/tab-2/doc-2" />)
    })
    expect(workspace.hasAttribute("data-immersive")).toBe(false)
    expect(container.querySelector(".reader-reveal")).toBeNull()
  })

  it("hides immersive button when immersiveAvailable is false (e.g. tablet)", () => {
    act(() => {
      root.render(<Harness docKey="nb-1/tab-1/doc-1" immersiveAvailable={false} />)
    })
    expect(container.querySelector('button[aria-label="沉浸阅读"]')).toBeNull()
  })
})
