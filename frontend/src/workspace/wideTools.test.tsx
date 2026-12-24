// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { WideTools } from "./WideTools"

describe("WideTools inline static controls without dynamic bottom dock", () => {
  let container: HTMLDivElement
  let root: Root

  beforeEach(() => {
    ;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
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

  it("renders inline static tools above block when always=true and never creates any portal dock", () => {
    act(() => {
      root.render(
        <div className="sn-tab-zoom-boundary">
          <div className="sn-tab-zoom-surface">
            <div className="sn-book-paper-stage" style={{ overflowY: "auto" }}>
              <div className="sn-table-block">
                <WideTools always>
                  <button type="button" aria-label="全屏查看表格">
                    完整查看
                  </button>
                </WideTools>
                <div className="sn-markdown-table-scroll" />
              </div>
            </div>
          </div>
        </div>,
      )
    })

    const tools = container.querySelector(".sn-wide-tools") as HTMLDivElement | null
    expect(tools).not.toBeNull()
    expect(tools?.hidden).toBe(false)
    expect(container.querySelectorAll('button[aria-label="全屏查看表格"]')).toHaveLength(1)
    expect(container.querySelector(".sn-wide-dock")).toBeNull()
    expect(document.body.querySelectorAll('button[aria-label="全屏查看表格"]')).toHaveLength(1)
  })

  it("reveals inline tools and horizontal edge indicators when block overflows horizontally", () => {
    act(() => {
      root.render(
        <div className="sn-table-block">
          <WideTools>
            <button type="button" aria-label="全屏查看表格">
              完整查看
            </button>
          </WideTools>
          <div className="sn-markdown-table-scroll" />
        </div>,
      )
    })

    const tools = container.querySelector(".sn-wide-tools") as HTMLDivElement
    const box = container.querySelector(".sn-markdown-table-scroll") as HTMLDivElement

    Object.defineProperty(box, "clientWidth", { configurable: true, value: 320 })
    Object.defineProperty(box, "scrollWidth", { configurable: true, value: 840 })
    Object.defineProperty(box, "clientHeight", { configurable: true, value: 200 })

    // Initially at scrollLeft = 0 -> right edge indicator (data-edges="2")
    Object.defineProperty(box, "scrollLeft", { configurable: true, writable: true, value: 0 })
    act(() => {
      box.dispatchEvent(new Event("scroll"))
    })
    expect(tools.hidden).toBe(false)
    expect(tools.querySelector(".sn-wide-edges")?.getAttribute("data-edges")).toBe("2")

    // Scrolled into middle -> both edges indicator (data-edges="3")
    box.scrollLeft = 180
    act(() => {
      box.dispatchEvent(new Event("scroll"))
    })
    expect(tools.querySelector(".sn-wide-edges")?.getAttribute("data-edges")).toBe("3")

    // Scrolled to far right -> left edge indicator (data-edges="1")
    box.scrollLeft = 520
    act(() => {
      box.dispatchEvent(new Event("scroll"))
    })
    expect(tools.querySelector(".sn-wide-edges")?.getAttribute("data-edges")).toBe("1")
  })

  it("keeps inline tools hidden for compact non-overflowing blocks when always=false", () => {
    act(() => {
      root.render(
        <div className="sn-table-block">
          <WideTools>
            <button type="button" aria-label="全屏查看表格">
              完整查看
            </button>
          </WideTools>
          <div className="sn-markdown-table-scroll" />
        </div>,
      )
    })

    const tools = container.querySelector(".sn-wide-tools") as HTMLDivElement
    const box = container.querySelector(".sn-markdown-table-scroll") as HTMLDivElement

    Object.defineProperty(box, "clientWidth", { configurable: true, value: 600 })
    Object.defineProperty(box, "scrollWidth", { configurable: true, value: 600 })
    Object.defineProperty(box, "clientHeight", { configurable: true, value: 180 })
    act(() => {
      box.dispatchEvent(new Event("scroll"))
    })

    expect(tools.hidden).toBe(true)
    expect(tools.querySelector(".sn-wide-edges")).toBeNull()
  })
})
