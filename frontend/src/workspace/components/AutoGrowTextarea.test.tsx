// @vitest-environment jsdom
import { act, createElement, useState } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AutoGrowTextarea } from "./AutoGrowTextarea"

describe("AutoGrowTextarea", () => {
  let host: HTMLDivElement
  let root: ReturnType<typeof createRoot>

  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
    host = document.createElement("div")
    document.body.appendChild(host)
    root = createRoot(host)
  })

  afterEach(() => {
    act(() => root.unmount())
    host.remove()
    vi.unstubAllGlobals()
  })

  it("auto-grows height up to maxRows and switches overflowY to auto when exceeding maxRows", () => {
    const getStyleSpy = vi.spyOn(window, "getComputedStyle").mockReturnValue({
      fontSize: "14px",
      lineHeight: "20px",
      paddingTop: "6px",
      paddingBottom: "6px",
      borderTopWidth: "1px",
      borderBottomWidth: "1px",
      boxSizing: "border-box",
    } as CSSStyleDeclaration)

    let mockScrollHeight = 52
    const desc = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollHeight")
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", {
      configurable: true,
      get() {
        return mockScrollHeight
      },
    })

    try {
      act(() => {
        root.render(
          createElement(AutoGrowTextarea, {
            minRows: 1,
            maxRows: 3,
            value: "两行内容\n第二行",
            onChange: () => {},
          }),
        )
      })
      const el = host.querySelector("textarea")!
      // 52 + 2px border = 54px, min = 20 + 14 = 34, max = 60 + 14 = 74
      expect(el.style.height).toBe("54px")
      expect(el.style.overflowY).toBe("hidden")

      // Exceed maxRows (3 rows -> max 74px)
      mockScrollHeight = 140
      act(() => {
        root.render(
          createElement(AutoGrowTextarea, {
            minRows: 1,
            maxRows: 3,
            value: "1\n2\n3\n4\n5\n6",
            onChange: () => {},
          }),
        )
      })
      expect(el.style.height).toBe("74px")
      expect(el.style.overflowY).toBe("auto")
    } finally {
      if (desc) Object.defineProperty(HTMLElement.prototype, "scrollHeight", desc)
      getStyleSpy.mockRestore()
    }
  })

  it("submits on plain Enter, allows Shift+Enter newline, and guards against Chinese IME composition", () => {
    const onSubmit = vi.fn()
    act(() => {
      root.render(
        createElement(AutoGrowTextarea, {
          submitOnEnter: true,
          onSubmit,
          defaultValue: "测试输入",
        }),
      )
    })
    const el = host.querySelector("textarea")!

    // 1. IME composition via compositionStart -> Enter must NOT submit
    act(() => {
      el.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }))
      el.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      )
    })
    expect(onSubmit).not.toHaveBeenCalled()

    // End composition
    act(() => {
      el.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }))
    })

    // 2. Native isComposing=true or keyCode=229 -> must NOT submit
    const imeEvent = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
    })
    Object.defineProperty(imeEvent, "isComposing", { value: true })
    act(() => {
      el.dispatchEvent(imeEvent)
    })
    expect(onSubmit).not.toHaveBeenCalled()

    const key229 = new KeyboardEvent("keydown", {
      key: "Enter",
      keyCode: 229,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      el.dispatchEvent(key229)
    })
    expect(onSubmit).not.toHaveBeenCalled()

    // 3. Shift+Enter -> must NOT submit and must NOT be prevented
    const shiftEnter = new KeyboardEvent("keydown", {
      key: "Enter",
      shiftKey: true,
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      el.dispatchEvent(shiftEnter)
    })
    expect(onSubmit).not.toHaveBeenCalled()
    expect(shiftEnter.defaultPrevented).toBe(false)

    // 4. Plain Enter outside IME -> submits and prevents default newline
    const plainEnter = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      el.dispatchEvent(plainEnter)
    })
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(plainEnter.defaultPrevented).toBe(true)
  })

  it("strips newlines on paste/input and blocks Enter when allowNewlines is false", () => {
    let latest = ""
    function Harness() {
      const [val, setVal] = useState("")
      return createElement(AutoGrowTextarea, {
        allowNewlines: false,
        value: val,
        onChange: (e) => {
          latest = e.target.value
          setVal(e.target.value)
        },
      })
    }

    act(() => {
      root.render(createElement(Harness))
    })
    const el = host.querySelector("textarea")!

    // Enter is prevented when allowNewlines=false
    const enterEvent = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
    })
    act(() => {
      el.dispatchEvent(enterEvent)
    })
    expect(enterEvent.defaultPrevented).toBe(true)

    // Pasting/changing multiline text normalizes CR/LF to spaces
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!
    act(() => {
      setter.call(el, "第一行标题\r\n第二行补充\n第三行")
      el.dispatchEvent(new Event("input", { bubbles: true }))
    })
    expect(latest).toBe("第一行标题 第二行补充 第三行")
    expect(el.value).toBe("第一行标题 第二行补充 第三行")
  })
})
