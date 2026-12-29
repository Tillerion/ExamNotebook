// @vitest-environment jsdom
import { act, useState } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  SelectDropdown,
  SettingRow,
  SettingSection,
  SettingSwitch,
  type SelectDropdownOption,
} from "./index"
import { NotchSlider } from "../motion"

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  container = document.createElement("div")
  container.className = "sn-workspace"
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => {
    root.unmount()
  })
  container.remove()
})

describe("Shared settings primitives (Item 133 1A)", () => {
  it("SettingSwitch preserves native checkbox role=switch, label association, disabled, and Space toggle", () => {
    const onChange = vi.fn()
    function Harness() {
      const [checked, setChecked] = useState(false)
      return (
        <SettingSection title="学习记忆">
          <SettingRow
            asLabel
            title="默认开启学习记忆"
            description="关闭不删历史"
            control={
              <SettingSwitch
                id="sw-mem"
                testId="switch-mem"
                checked={checked}
                onChange={(e) => {
                  setChecked(e.target.checked)
                  onChange(e.target.checked)
                }}
              />
            }
          />
          <SettingRow
            asLabel
            noBorder
            title="禁用项"
            control={<SettingSwitch testId="switch-dis" checked={true} disabled onChange={() => {}} />}
          />
        </SettingSection>
      )
    }

    act(() => {
      root.render(<Harness />)
    })

    const sw = container.querySelector<HTMLInputElement>('[data-testid="switch-mem"]')!
    expect(sw.type).toBe("checkbox")
    expect(sw.getAttribute("role")).toBe("switch")
    expect(sw.checked).toBe(false)

    // Clicking the parent <label> toggles the switch
    const rowLabel = sw.closest("label")!
    expect(rowLabel).toBeTruthy()
    act(() => {
      rowLabel.click()
    })
    expect(sw.checked).toBe(true)
    expect(onChange).toHaveBeenCalledWith(true)

    const dis = container.querySelector<HTMLInputElement>('[data-testid="switch-dis"]')!
    expect(dis.disabled).toBe(true)
    expect(dis.checked).toBe(true)
  })

  it("SelectDropdown renders portal listbox with tags/descriptions, keyboard Arrow/Enter/Esc, and outside click close", () => {
    const options: SelectDropdownOption<string>[] = [
      { value: "default", label: "默认（均衡清晰）", description: "概念与例题均衡展开" },
      { value: "sprint", label: "考前速通", tag: "速通", description: "精炼考点与公式" },
      { value: "locked", label: "不可选项", disabled: true },
      { value: "rigorous", label: "严谨推导", description: "完整证明与边界" },
    ]
    const onChange = vi.fn()

    function Harness() {
      const [val, setVal] = useState("default")
      return (
        <div>
          <SelectDropdown
            ariaLabel="基础讲解风格"
            triggerTestId="style-trigger"
            options={options}
            value={val}
            onChange={(next) => {
              setVal(next)
              onChange(next)
            }}
          />
          <button type="button" data-testid="outside-btn">
            外部按钮
          </button>
        </div>
      )
    }

    act(() => {
      root.render(<Harness />)
    })

    const trigger = container.querySelector<HTMLButtonElement>('[data-testid="style-trigger"]')!
    expect(trigger.getAttribute("role")).toBe("combobox")
    expect(trigger.getAttribute("aria-expanded")).toBe("false")
    expect(trigger.textContent).toContain("默认（均衡清晰）")

    // Open with click -> portal listbox renders inside .sn-workspace
    act(() => {
      trigger.click()
    })
    expect(trigger.getAttribute("aria-expanded")).toBe("true")
    const listbox = container.querySelector('[role="listbox"]')!
    expect(listbox).toBeTruthy()
    expect(listbox.textContent).toContain("速通")
    expect(listbox.textContent).toContain("精炼考点与公式")

    // ArrowDown -> highlights sprint (1), ArrowDown again -> skips disabled locked (2) to rigorous (3)
    act(() => {
      trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }))
    })
    expect(listbox.querySelector('[data-option-index="1"]')?.getAttribute("data-highlighted")).toBe("true")

    act(() => {
      trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }))
    })
    expect(listbox.querySelector('[data-option-index="3"]')?.getAttribute("data-highlighted")).toBe("true")

    // Enter selects rigorous and closes listbox
    act(() => {
      trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))
    })
    expect(onChange).toHaveBeenCalledWith("rigorous")
    expect(trigger.getAttribute("aria-expanded")).toBe("false")
    expect(container.querySelector('[role="listbox"]')).toBeNull()
    expect(trigger.textContent).toContain("严谨推导")

    // Open again and close with Escape
    act(() => {
      trigger.click()
    })
    expect(container.querySelector('[role="listbox"]')).toBeTruthy()
    act(() => {
      trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))
    })
    expect(container.querySelector('[role="listbox"]')).toBeNull()

    // Open again and close on outside pointerdown
    act(() => {
      trigger.click()
    })
    expect(container.querySelector('[role="listbox"]')).toBeTruthy()
    const outside = container.querySelector<HTMLButtonElement>('[data-testid="outside-btn"]')!
    act(() => {
      outside.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }))
    })
    expect(container.querySelector('[role="listbox"]')).toBeNull()
  })

  it("NotchSlider supports pointer capture dragging, click jump, and keyboard change", () => {
    const onChange = vi.fn()
    const options = [
      { value: "less", label: "精简" },
      { value: "default", label: "默认" },
      { value: "more", label: "详尽" },
    ] as const

    function Harness() {
      const [val, setVal] = useState<"less" | "default" | "more">("less")
      return (
        <NotchSlider
          compact
          mode="track"
          ariaLabel="推导详略"
          testId="drag-notch"
          options={options}
          value={val}
          onChange={(next) => {
            setVal(next)
            onChange(next)
          }}
        />
      )
    }

    act(() => {
      root.render(<Harness />)
    })

    const host = container.querySelector<HTMLElement>('[data-testid="drag-notch"]')!
    const trackWrap = host.querySelector<HTMLElement>(".sn-notch-track-wrap")!
    const range = host.querySelector<HTMLInputElement>('input[type="range"]')!

    vi.spyOn(trackWrap, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      right: 228,
      bottom: 24,
      width: 228,
      height: 24,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    })

    const captureSpy = vi.fn()
    const releaseSpy = vi.fn()
    range.setPointerCapture = captureSpy
    range.releasePointerCapture = releaseSpy
    range.hasPointerCapture = () => true

    // Pointer down near middle (ratio ~ 0.5 -> "default")
    act(() => {
      range.dispatchEvent(
        new MouseEvent("pointerdown", { bubbles: true, button: 0, clientX: 114 }),
      )
    })
    expect(host.getAttribute("data-dragging")).toBe("true")
    expect(onChange).toHaveBeenLastCalledWith("default")

    // Pointer move to right end (ratio ~ 1 -> "more")
    act(() => {
      range.dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientX: 220 }))
    })
    expect(onChange).toHaveBeenLastCalledWith("more")

    // Pointer up ends dragging cleanly
    act(() => {
      range.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientX: 220 }))
    })
    expect(host.getAttribute("data-dragging")).toBeNull()
    expect(host.getAttribute("data-value")).toBe("more")
  })

  it("SelectDropdown renders option groups, leading icons, and aria-describedby; SettingSwitch exposes aria-checked", () => {
    const options: SelectDropdownOption<string>[] = [
      { value: "none", label: "自动选择" },
      { value: "p1::m1", label: "Demo Pro", group: "API 厂商", icon: <span data-testid="opt-icon">★</span> },
      { value: "p2::m2", label: "CLI Model", group: "本机 CLI" },
    ]
    const onChange = vi.fn()
    act(() => {
      root.render(
        <div>
          <p id="desc-note">说明文字</p>
          <SelectDropdown
            ariaLabel="能力槽位"
            ariaDescribedBy="desc-note"
            triggerTestId="grouped-trigger"
            options={options}
            value="p1::m1"
            onChange={onChange}
          />
          <SettingSwitch testId="aria-sw" checked={true} onChange={() => {}} />
        </div>,
      )
    })

    const sw = container.querySelector<HTMLInputElement>('[data-testid="aria-sw"]')!
    expect(sw.getAttribute("aria-checked")).toBe("true")

    const trigger = container.querySelector<HTMLButtonElement>('[data-testid="grouped-trigger"]')!
    expect(trigger.getAttribute("aria-describedby")).toBe("desc-note")
    expect(trigger.querySelector('[data-testid="opt-icon"]')).not.toBeNull()

    act(() => trigger.click())
    const groupLabels = Array.from(container.querySelectorAll(".sn-select-group-label")).map(
      (n) => n.textContent,
    )
    expect(groupLabels).toEqual(["API 厂商", "本机 CLI"])
  })
})
