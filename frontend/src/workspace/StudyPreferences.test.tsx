// @vitest-environment jsdom
import { act, useState } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  DEFAULT_PREFERENCES,
  MAX_READING_SIZE,
  MAX_READING_SPACING,
  MIN_READING_SIZE,
  MIN_READING_SPACING,
  type WorkspacePreferences,
} from "./preferences"
import { StudyPreferences } from "./StudyPreferences"
import { TypographyRangeControl } from "./TypographyRangeControl"

let container: HTMLDivElement
let root: Root

function setInputValue(input: HTMLInputElement, nextValue: string) {
  const proto = Object.getPrototypeOf(input)
  const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set
  setter?.call(input, nextValue)
  input.dispatchEvent(new Event("input", { bubbles: true }))
}

function fireKey(target: HTMLElement, key: string, opts: KeyboardEventInit = {}) {
  const ev = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...opts })
  target.dispatchEvent(ev)
  return ev
}

function Harness({ initial }: { initial?: Partial<WorkspacePreferences> }) {
  const [prefs, setPrefs] = useState<WorkspacePreferences>({
    ...DEFAULT_PREFERENCES,
    ...initial,
  })
  return (
    <StudyPreferences
      prefs={prefs}
      update={(patch) => setPrefs((prev) => ({ ...prev, ...patch }))}
    />
  )
}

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

describe("StudyPreferences typography bounds & keyboard editing", () => {
  it("renders expanded ranges while keeping existing defaults intact", () => {
    act(() => {
      root.render(<Harness />)
    })

    const sizeRange = container.querySelector<HTMLInputElement>('[data-testid="reading-size-range"]')!
    const sizeInput = container.querySelector<HTMLInputElement>('[data-testid="reading-size-input"]')!
    const spacingRange = container.querySelector<HTMLInputElement>('[data-testid="reading-spacing-range"]')!
    const spacingInput = container.querySelector<HTMLInputElement>('[data-testid="reading-spacing-input"]')!

    expect(sizeRange.min).toBe(String(MIN_READING_SIZE))
    expect(sizeRange.max).toBe(String(MAX_READING_SIZE))
    expect(sizeRange.value).toBe("17.5")
    expect(sizeInput.value).toBe("17.5")

    expect(spacingRange.min).toBe(String(MIN_READING_SPACING))
    expect(spacingRange.max).toBe(String(MAX_READING_SPACING))
    expect(spacingRange.value).toBe("1.8")
    expect(spacingInput.value).toBe("1.80")

    expect(container.querySelector<HTMLButtonElement>('[data-testid="reading-size-reset"]')?.disabled).toBe(true)
    expect(container.querySelector<HTMLButtonElement>('[data-testid="reading-spacing-reset"]')?.disabled).toBe(true)
  })

  it("supports intermediate typing, Enter/Blur commit, clamping, invalid recovery, and Escape cancel", () => {
    act(() => {
      root.render(<Harness />)
    })

    const sizeInput = container.querySelector<HTMLInputElement>('[data-testid="reading-size-input"]')!
    const sizeRange = container.querySelector<HTMLInputElement>('[data-testid="reading-size-range"]')!
    const spacingInput = container.querySelector<HTMLInputElement>('[data-testid="reading-spacing-input"]')!
    const spacingRange = container.querySelector<HTMLInputElement>('[data-testid="reading-spacing-range"]')!

    // Intermediate clearing & prefix typing must not jump prematurely
    act(() => {
      sizeInput.focus()
      setInputValue(sizeInput, "")
    })
    expect(sizeInput.value).toBe("")
    expect(sizeRange.value).toBe("17.5")

    act(() => {
      setInputValue(sizeInput, "2")
    })
    expect(sizeInput.value).toBe("2")
    expect(sizeRange.value).toBe("17.5")

    act(() => {
      setInputValue(sizeInput, "28")
    })
    expect(sizeRange.value).toBe("28")

    // Enter commits and normalizes formatting
    act(() => {
      fireKey(sizeInput, "Enter")
    })
    expect(sizeInput.value).toBe("28.0")
    expect(sizeRange.value).toBe("28")

    // Out-of-range high/low clamp to [10, 36] on Enter/Blur
    act(() => {
      setInputValue(sizeInput, "99")
      fireKey(sizeInput, "Enter")
    })
    expect(sizeInput.value).toBe("36.0")
    expect(sizeRange.value).toBe("36")

    act(() => {
      setInputValue(sizeInput, "4")
      sizeInput.blur()
    })
    expect(sizeInput.value).toBe("10.0")
    expect(sizeRange.value).toBe("10")

    // Invalid text reverts to previous valid value
    act(() => {
      sizeInput.focus()
      setInputValue(sizeInput, "abc")
      fireKey(sizeInput, "Enter")
    })
    expect(sizeInput.value).toBe("10.0")
    expect(sizeRange.value).toBe("10")

    // Line-height intermediate "1." does not clamp; typing "1.65" commits cleanly
    act(() => {
      spacingInput.focus()
      setInputValue(spacingInput, "1.")
    })
    expect(spacingInput.value).toBe("1.")
    expect(spacingRange.value).toBe("1.8")

    act(() => {
      setInputValue(spacingInput, "2.45")
    })
    expect(spacingRange.value).toBe("2.45")

    // Escape cancels uncommitted draft AND reverts live preview back to initial focus value (1.80)
    act(() => {
      fireKey(spacingInput, "Escape")
    })
    expect(spacingInput.value).toBe("1.80")
    expect(spacingRange.value).toBe("1.8")

    // Out-of-range line height clamps to [1.10, 3.00]
    act(() => {
      setInputValue(spacingInput, "0.5")
      fireKey(spacingInput, "Enter")
    })
    expect(spacingInput.value).toBe("1.10")
    expect(spacingRange.value).toBe("1.1")

    act(() => {
      setInputValue(spacingInput, "5.2")
      spacingInput.blur()
    })
    expect(spacingInput.value).toBe("3.00")
    expect(spacingRange.value).toBe("3")
  })

  it("supports ArrowLeft/ArrowRight micro-adjust and Shift large-step on range sliders", () => {
    act(() => {
      root.render(<Harness />)
    })

    const sizeRange = container.querySelector<HTMLInputElement>('[data-testid="reading-size-range"]')!
    const sizeInput = container.querySelector<HTMLInputElement>('[data-testid="reading-size-input"]')!
    const spacingRange = container.querySelector<HTMLInputElement>('[data-testid="reading-spacing-range"]')!
    const spacingInput = container.querySelector<HTMLInputElement>('[data-testid="reading-spacing-input"]')!

    act(() => {
      sizeRange.focus()
      fireKey(sizeRange, "ArrowRight")
    })
    expect(sizeInput.value).toBe("18.0")

    act(() => {
      fireKey(sizeRange, "ArrowRight", { shiftKey: true })
    })
    expect(sizeInput.value).toBe("20.0")

    act(() => {
      fireKey(sizeRange, "ArrowLeft")
    })
    expect(sizeInput.value).toBe("19.5")

    act(() => {
      fireKey(sizeRange, "Home")
    })
    expect(sizeInput.value).toBe("10.0")

    act(() => {
      fireKey(sizeRange, "End")
    })
    expect(sizeInput.value).toBe("36.0")

    act(() => {
      spacingRange.focus()
      fireKey(spacingRange, "ArrowLeft")
      fireKey(spacingRange, "ArrowLeft")
    })
    expect(spacingInput.value).toBe("1.70")

    act(() => {
      fireKey(spacingRange, "ArrowRight", { shiftKey: true })
    })
    expect(spacingInput.value).toBe("1.80")
  })

  it("supports continuous ArrowLeft/ArrowRight in full-selected numeric input without conflicting with caret editing", () => {
    act(() => {
      root.render(<Harness />)
    })

    const sizeInput = container.querySelector<HTMLInputElement>('[data-testid="reading-size-input"]')!
    const spacingInput = container.querySelector<HTMLInputElement>('[data-testid="reading-spacing-input"]')!

    // Focus auto-selects all text -> ArrowRight steps continuously and preserves full selection
    act(() => {
      sizeInput.focus()
    })
    expect(sizeInput.selectionStart).toBe(0)
    expect(sizeInput.selectionEnd).toBe(sizeInput.value.length)

    act(() => {
      fireKey(sizeInput, "ArrowRight")
    })
    expect(sizeInput.value).toBe("18.0")
    expect(sizeInput.selectionStart).toBe(0)
    expect(sizeInput.selectionEnd).toBe(4)

    act(() => {
      fireKey(sizeInput, "ArrowRight")
    })
    expect(sizeInput.value).toBe("18.5")
    expect(sizeInput.selectionStart).toBe(0)
    expect(sizeInput.selectionEnd).toBe(4)

    act(() => {
      fireKey(sizeInput, "ArrowLeft", { shiftKey: true })
    })
    expect(sizeInput.value).toBe("16.5")
    expect(sizeInput.selectionStart).toBe(0)
    expect(sizeInput.selectionEnd).toBe(4)

    // When caret is collapsed inside text (editing digits), ArrowLeft/ArrowRight must NOT hijack cursor movement
    act(() => {
      setInputValue(sizeInput, "248")
      sizeInput.setSelectionRange(2, 2)
    })
    let leftEvent: KeyboardEvent | null = null
    act(() => {
      leftEvent = fireKey(sizeInput, "ArrowLeft")
    })
    expect(leftEvent!.defaultPrevented).toBe(false)
    expect(sizeInput.value).toBe("248")

    // ArrowUp/ArrowDown still adjust numeric value even while caret is collapsed
    act(() => {
      spacingInput.focus()
      setInputValue(spacingInput, "2.00")
      spacingInput.setSelectionRange(2, 2)
      fireKey(spacingInput, "ArrowUp")
    })
    expect(spacingInput.value).toBe("2.05")
    expect(spacingInput.selectionStart).toBe(0)
    expect(spacingInput.selectionEnd).toBe(4)

    // Reset button restores default
    const resetBtn = container.querySelector<HTMLButtonElement>('[data-testid="reading-spacing-reset"]')!
    expect(resetBtn.disabled).toBe(false)
    act(() => {
      resetBtn.click()
    })
    expect(spacingInput.value).toBe("1.80")
    expect(resetBtn.disabled).toBe(true)
  })

  it("supports inline variant for PDF reflow font size control", () => {
    const spy = vi.fn()
    function InlineHarness() {
      const [val, setVal] = useState(19)
      return (
        <TypographyRangeControl
          variant="inline"
          label="字号"
          rangeAriaLabel="重排字号"
          inputAriaLabel="重排字号数值"
          value={val}
          min={MIN_READING_SIZE}
          max={MAX_READING_SIZE}
          sliderStep={1}
          keyboardStep={1}
          largeStep={2}
          decimals={0}
          unit="px"
          testIdPrefix="pdf-reflow-size"
          onChange={(next) => {
            spy(next)
            setVal(next)
          }}
        />
      )
    }

    act(() => {
      root.render(<InlineHarness />)
    })

    const input = container.querySelector<HTMLInputElement>('[data-testid="pdf-reflow-size-input"]')!
    act(() => {
      input.focus()
      fireKey(input, "ArrowRight")
    })
    expect(input.value).toBe("20")
    expect(spy).toHaveBeenLastCalledWith(20)

    act(() => {
      setInputValue(input, "10")
      fireKey(input, "Enter")
    })
    expect(input.value).toBe("10")
    expect(spy).toHaveBeenLastCalledWith(10)
  })

  it("switches presets, customizes dual-zone dropdowns, updates preview CSS vars, and shows HarmonyOS fallback notice", () => {
    function FontHarness({ harmonyOsAvailable = false }: { harmonyOsAvailable?: boolean }) {
      const [prefs, setPrefs] = useState<WorkspacePreferences>({ ...DEFAULT_PREFERENCES })
      return (
        <StudyPreferences
          prefs={prefs}
          harmonyOsAvailable={harmonyOsAvailable}
          update={(patch) => setPrefs((prev) => ({ ...prev, ...patch }))}
        />
      )
    }

    act(() => {
      root.render(<FontHarness harmonyOsAvailable={false} />)
    })

    const preview = container.querySelector<HTMLElement>('[data-testid="font-live-preview"]')!
    expect(preview.style.getPropertyValue("--sn-font-serif")).toContain("SNWenYuanSerifSC")
    expect(preview.style.getPropertyValue("--sn-font-sans")).toContain("SNWenYuanSansSC")
    expect(preview.style.getPropertyValue("--sn-reading-font-synthesis")).toBe("none")
    expect(preview.style.getPropertyValue("--sn-katex-scale")).toBe("1.07")
    expect(container.querySelector('[data-testid="font-preset-academic"]')?.getAttribute("aria-pressed")).toBe("true")
    expect(container.querySelector('[data-testid="harmonyos-missing-notice"]')).toBeNull()

    // Click "modern" preset
    act(() => {
      container.querySelector<HTMLButtonElement>('[data-testid="font-preset-modern"]')?.click()
    })
    expect(container.querySelector('[data-testid="font-preset-modern"]')?.getAttribute("aria-pressed")).toBe("true")
    expect(preview.style.getPropertyValue("--sn-font-serif")).toContain("Outfit")
    expect(preview.style.getPropertyValue("--sn-font-serif")).toContain("SNWenYuanSansSC")
    expect(preview.style.getPropertyValue("--sn-font-sans")).toContain("Outfit")

    // Customize reading Chinese font to KaiTi -> custom badge + +6% optical scale + auto synthesis
    const readingZh = container.querySelector<HTMLSelectElement>('[data-testid="font-reading-zh-select"]')!
    act(() => {
      readingZh.value = "system-kaiti"
      readingZh.dispatchEvent(new Event("change", { bubbles: true }))
    })
    expect(container.querySelector('[data-testid="font-preset-status"]')?.textContent).toBe("自定义组合")
    expect(preview.style.getPropertyValue("--sn-reading-font-scale")).toBe("1.06")
    expect(preview.style.getPropertyValue("--sn-reading-font-synthesis")).toBe("auto")
    expect(preview.style.getPropertyValue("--sn-katex-scale")).toBe("1.02")

    // Select HarmonyOS Sans (not installed) -> show gentle notice with official Huawei URL
    act(() => {
      readingZh.value = "harmonyos-sans"
      readingZh.dispatchEvent(new Event("change", { bubbles: true }))
    })
    const notice = container.querySelector('[data-testid="harmonyos-missing-notice"]')
    expect(notice).not.toBeNull()
    expect(notice?.textContent).toContain("当前已自动回退为文渊黑体")
    expect(notice?.querySelector("a")?.getAttribute("href")).toBe(
      "https://developer.huawei.com/consumer/cn/design/resource/",
    )

    // When HarmonyOS is locally installed, notice stays hidden
    act(() => {
      root.render(<FontHarness harmonyOsAvailable={true} />)
    })
    const uiZh = container.querySelector<HTMLSelectElement>('[data-testid="font-ui-zh-select"]')!
    act(() => {
      uiZh.value = "harmonyos-sans"
      uiZh.dispatchEvent(new Event("change", { bubbles: true }))
    })
    expect(container.querySelector('[data-testid="harmonyos-missing-notice"]')).toBeNull()
  })
})
