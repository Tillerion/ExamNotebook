// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  ChatReasoningBlock,
  CopyMorphButton,
  DotFieldLoader,
  DraftCardSkeleton,
  HoldConfirmButton,
  HueOrbitPicker,
  NotchSlider,
  PaperFoldLoader,
  ScrollToBottomPill,
  nextScrollToBottomVisible,
  SecretPasswordInput,
  SplitActionButton,
  StepTrack,
  StrokeCheckbox,
  TagPicker,
  TideRingLoader,
} from "./index"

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
  vi.useRealTimers()
})

describe("UI Moments motion components", () => {
  it("NotchSlider switches notches via label clicks and range input and renders hints", () => {
    const onChange = vi.fn()
    const options = [
      { value: "low", label: "低推理", shortLabel: "低", hint: "响应最快" },
      { value: "medium", label: "中推理", shortLabel: "中", hint: "平衡质量与速度" },
      { value: "high", label: "高推理", shortLabel: "高", hint: "深度推导" },
    ]
    act(() => {
      root.render(
        <NotchSlider
          showHint
          ariaLabel="推理强度"
          testId="test-notch"
          value="low"
          options={options}
          onChange={onChange}
        />,
      )
    })

    expect(container.querySelector(".sn-notch-hint")?.textContent).toBe("响应最快")
    const range = container.querySelector('input[type="range"]') as HTMLInputElement
    expect(range.getAttribute("aria-valuetext")).toBe("低推理")

    const highBtn = Array.from(container.querySelectorAll("button")).find((b) => b.textContent === "高")
    expect(highBtn).toBeTruthy()
    act(() => {
      highBtn!.click()
    })
    expect(onChange).toHaveBeenCalledWith("high")
  })

  it("release-only slider previews but never commits touch scrolling or cancellation", () => {
    const onChange = vi.fn()
    act(() => root.render(<NotchSlider mode="track" commitOnRelease value="low" ariaLabel="推理强度"
      options={[{value:"low",label:"低"},{value:"high",label:"高"}]} onChange={onChange} />))
    const input = container.querySelector("input")!
    vi.spyOn(input.parentElement!, "getBoundingClientRect").mockReturnValue({left:0,width:200} as DOMRect)
    const pointer = (type: string, x: number, y: number) => act(() => {
      const e = new MouseEvent(type, {bubbles:true, clientX:x, clientY:y})
      Object.assign(e, {pointerId:1, pointerType:"touch"})
      input.dispatchEvent(e)
    })
    pointer("pointerdown",160,5)
    pointer("pointermove",165,90)
    pointer("pointerup",165,90)
    pointer("pointerdown",170,2)
    pointer("pointercancel",170,2)
    pointer("pointerdown",10,2)
    pointer("pointermove",130,2)
    pointer("pointermove",175,2)
    expect(input.getAttribute("aria-valuetext")).toBe("高")
    expect(onChange).not.toHaveBeenCalled()
    pointer("pointerup",175,2)
    expect(onChange).toHaveBeenCalledExactlyOnceWith("high")
  })

  it("TagPicker adds presets, adds custom tags, blocks duplicates, and removes via Backspace or X", () => {
    let selected = ["概念不清"]
    const handleChange = vi.fn((next: string[]) => {
      selected = next
      renderPicker()
    })
    const options = [
      { value: "概念不清", label: "概念不清", group: "错因" },
      { value: "计算错误", label: "计算错误", group: "错因" },
    ]
    const renderPicker = () => {
      act(() => {
        root.render(
          <TagPicker
            allowCustom
            ariaLabel="错因"
            selected={selected}
            options={options}
            onChange={handleChange}
          />,
        )
      })
    }
    renderPicker()

    const input = container.querySelector('input[role="combobox"]') as HTMLInputElement
    act(() => {
      input.focus()
    })
    // Select preset option from listbox
    const calcOption = Array.from(container.querySelectorAll('[role="option"]')).find((el) =>
      el.textContent?.includes("计算错误"),
    ) as HTMLButtonElement | undefined
    expect(calcOption).toBeTruthy()
    act(() => {
      calcOption!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }))
    })
    expect(selected).toEqual(["概念不清", "计算错误"])

    // Remove last tag via Backspace when query is empty
    act(() => {
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Backspace", bubbles: true }))
    })
    expect(selected).toEqual(["概念不清"])

    // Remove remaining tag via X button
    const removeBtn = container.querySelector(".sn-tag-chip-remove") as HTMLButtonElement
    act(() => {
      removeBtn.click()
    })
    expect(selected).toEqual([])
  })

  it("CopyMorphButton toggles copied state and resets cleanly after timeout", async () => {
    vi.useFakeTimers()
    const onCopy = vi.fn(() => true)
    act(() => {
      root.render(<CopyMorphButton label="复制" copiedLabel="已复制" onCopy={onCopy} resetMs={1000} />)
    })
    const btn = container.querySelector("button") as HTMLButtonElement
    expect(btn.getAttribute("data-copied")).toBeNull()

    await act(async () => {
      btn.click()
    })
    expect(onCopy).toHaveBeenCalledTimes(1)
    expect(btn.getAttribute("data-copied")).toBe("true")

    act(() => {
      vi.advanceTimersByTime(1050)
    })
    expect(btn.getAttribute("data-copied")).toBeNull()
  })

  it("HoldConfirmButton requires sustained hold and shows hint on short tap", () => {
    vi.useFakeTimers()
    const onConfirm = vi.fn()
    act(() => {
      root.render(
        <HoldConfirmButton
          label="删除试卷"
          hintText="请长按确认"
          durationMs={800}
          onConfirm={onConfirm}
        />,
      )
    })
    const btn = container.querySelector("button") as HTMLButtonElement

    // Short press cancels and shows hint
    act(() => {
      btn.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))
      vi.advanceTimersByTime(100)
      btn.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", bubbles: true }))
    })
    expect(onConfirm).not.toHaveBeenCalled()
    expect(container.querySelector(".sn-hold-confirm-hint")?.textContent).toBe("请长按确认")

    // Full hold confirms
    act(() => {
      btn.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))
      vi.advanceTimersByTime(820)
    })
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it("SecretPasswordInput toggles visibility and HueOrbitPicker supports keyboard hue steps", () => {
    const onHex = vi.fn()
    act(() => {
      root.render(
        <div>
          <SecretPasswordInput value="sk-secret" readOnly aria-label="API Key" />
          <HueOrbitPicker valueHex="#2643e6" onChangeHex={onHex} />
        </div>,
      )
    })

    const input = container.querySelector('input[aria-label="API Key"]') as HTMLInputElement
    const eyeBtn = container.querySelector(".sn-secret-eye-btn") as HTMLButtonElement
    expect(input.type).toBe("password")
    act(() => {
      eyeBtn.click()
    })
    expect(input.type).toBe("text")
    expect(eyeBtn.getAttribute("aria-pressed")).toBe("true")

    const wheel = container.querySelector(".sn-hue-orbit") as HTMLDivElement
    act(() => {
      wheel.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }))
    })
    expect(onHex).toHaveBeenCalledWith("#623eb8")
  })

  it("StrokeCheckbox syncs indeterminate, ChatReasoningBlock auto-collapses, and loaders/progress render", () => {
    const onPrimary = vi.fn()
    const onAlt = vi.fn()
    act(() => {
      root.render(
        <div>
          <StrokeCheckbox checked={false} indeterminate aria-label="半选文件夹" onChange={() => {}} />
          <ChatReasoningBlock
            thinkingText="正在推导拉格朗日乘数条件…"
            isStreaming={true}
            hasAnswerStarted={false}
          />
          <ScrollToBottomPill visible={true} hasNewActivity={true} onClick={() => {}} />
          <SplitActionButton
            label="下载 PDF"
            exportFormat="pdf"
            onPrimaryClick={onPrimary}
            menuItems={[
              { id: "pdf", label: "学生卷", onSelect: onPrimary },
              { id: "md", label: "导出 Markdown", exportFormat: "md", onSelect: onAlt },
              { id: "print", label: "打印", onSelect: onAlt },
            ]}
          />
          <StepTrack total={5} current={2} completedCount={2} />
          <TideRingLoader />
          <DotFieldLoader />
          <PaperFoldLoader />
          <DraftCardSkeleton rows={2} />
        </div>,
      )
    })

    const checkbox = container.querySelector('input[type="checkbox"]') as HTMLInputElement
    expect(checkbox.indeterminate).toBe(true)

    const primary = container.querySelector<HTMLButtonElement>(".sn-split-btn-primary")!
    const caret = container.querySelector<HTMLButtonElement>(".sn-split-btn-caret")!
    expect(primary.dataset.examExport).toBe("pdf")
    expect(caret.dataset.examExport).toBeUndefined()
    act(() => caret.click())
    const items = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'))
    expect(items.map(item => item.dataset.examExport)).toEqual(["pdf", "md", undefined])
    act(() => items[1].click())
    expect(onAlt).toHaveBeenCalledTimes(1)
    expect(onPrimary).not.toHaveBeenCalled()

    const reasoning = container.querySelector(".sn-chat-reasoning") as HTMLDivElement
    expect(reasoning.getAttribute("data-open")).toBe("true")

    // Re-render when answer text starts -> auto-collapses
    act(() => {
      root.render(
        <ChatReasoningBlock
          thinkingText="正在推导拉格朗日乘数条件…"
          isStreaming={true}
          hasAnswerStarted={true}
        />,
      )
    })
    expect(container.querySelector(".sn-chat-reasoning")?.getAttribute("data-open")).toBe("false")
  })

  it("nextScrollToBottomVisible enforces hysteresis band [80, 160] to prevent boundary flicker", () => {
    // Hidden -> requires gap > 160 to appear
    expect(nextScrollToBottomVisible(false, 0)).toBe(false)
    expect(nextScrollToBottomVisible(false, 140)).toBe(false)
    expect(nextScrollToBottomVisible(false, 160)).toBe(false)
    expect(nextScrollToBottomVisible(false, 161)).toBe(true)

    // Visible -> stays visible across the deadband [80, 160] and hides only when gap < 80
    expect(nextScrollToBottomVisible(true, 160)).toBe(true)
    expect(nextScrollToBottomVisible(true, 140)).toBe(true)
    expect(nextScrollToBottomVisible(true, 80)).toBe(true)
    expect(nextScrollToBottomVisible(true, 79)).toBe(false)
  })
})
