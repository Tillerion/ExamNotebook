// @vitest-environment jsdom
import { act, useState } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  BACKUP_NOTICE_AUTO_DISMISS_MS,
  BackupModelPeekButton,
  BackupNoticeSlot,
  useBackupNoticeAutoDismiss,
} from "./BackupModelNotice"

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  vi.useFakeTimers()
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
  vi.useRealTimers()
})

function DemoComposer({
  initialActive = true,
  initialPersistent = false,
  initialTrigger = "conv-1|responses|gpt-6.2-sol|web:0|backup:deepseek",
}: {
  initialActive?: boolean
  initialPersistent?: boolean
  initialTrigger?: string
}) {
  const [active, setActive] = useState(initialActive)
  const [persistent, setPersistent] = useState(initialPersistent)
  const [triggerKey, setTriggerKey] = useState(initialTrigger)

  const state = useBackupNoticeAutoDismiss({
    active,
    persistent,
    triggerKey,
    durationMs: BACKUP_NOTICE_AUTO_DISMISS_MS,
  })

  return (
    <div>
      <button type="button" data-testid="toggle-persistent" onClick={() => setPersistent((p) => !p)}>
        toggle persistent
      </button>
      <button
        type="button"
        data-testid="switch-model"
        onClick={() => setTriggerKey("conv-1|hub|gemini|web:0|backup:deepseek")}
      >
        switch model
      </button>
      <button type="button" data-testid="disable-backup" onClick={() => setActive(false)}>
        disable backup
      </button>

      {active && (
        <BackupNoticeSlot
          visible={state.visible}
          persistent={persistent}
          paused={state.paused}
          runId={state.runId}
          onDismiss={state.dismiss}
          onPause={state.pause}
          onResume={state.resume}
        >
          {persistent
            ? "图片将交由「DeepSeek · deepseek-flash」识图转写。"
            : "限流或超时时可能转交备用模型「DeepSeek · deepseek-flash」。"}
        </BackupNoticeSlot>
      )}

      <textarea data-testid="chat-input" />

      {active && state.dismissed && (
        <BackupModelPeekButton
          providerName="DeepSeek"
          modelName="deepseek-flash"
          noticeText="限流或超时时可能转交备用模型「DeepSeek · deepseek-flash」。"
        />
      )}
    </div>
  )
}

describe("BackupModelNotice 3s auto-dismiss & peek popover (Item 133 1B)", () => {
  it("auto-dismisses pure backup notice after 3000ms without stealing input focus, and reveals clickable 备 button", () => {
    act(() => {
      root.render(<DemoComposer />)
    })

    const input = container.querySelector<HTMLTextAreaElement>('[data-testid="chat-input"]')!
    act(() => {
      input.focus()
    })
    expect(document.activeElement).toBe(input)

    const slot = () => container.querySelector('[data-testid="composer-backup-notice-slot"]')!
    expect(slot().getAttribute("data-state")).toBe("open")
    expect(container.querySelector('[data-testid="composer-backup-peek"]')).toBeNull()

    // Still open at 2900ms
    act(() => {
      vi.advanceTimersByTime(2900)
    })
    expect(slot().getAttribute("data-state")).toBe("open")

    // Collapses at 3000ms without stealing focus from textarea
    act(() => {
      vi.advanceTimersByTime(150)
    })
    expect(slot().getAttribute("data-state")).toBe("closed")
    expect(slot().getAttribute("aria-hidden")).toBe("true")
    expect(document.activeElement).toBe(input)

    // "备" button appears and opens popover on click / closes on Escape
    const peekBtn = container.querySelector<HTMLButtonElement>('[data-testid="composer-backup-peek"]')!
    expect(peekBtn).toBeTruthy()
    expect(peekBtn.getAttribute("aria-expanded")).toBe("false")

    act(() => {
      peekBtn.click()
    })
    expect(peekBtn.getAttribute("aria-expanded")).toBe("true")
    const pop = container.querySelector('[data-testid="composer-backup-popover"]')!
    expect(pop).toBeTruthy()
    expect(pop.textContent).toContain("DeepSeek · deepseek-flash")

    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))
    })
    expect(container.querySelector('[data-testid="composer-backup-popover"]')).toBeNull()
    expect(peekBtn.getAttribute("aria-expanded")).toBe("false")
  })

  it("pauses countdown on hover/focus and resumes with exact remaining time on leave/blur", () => {
    act(() => {
      root.render(<DemoComposer />)
    })

    const slot = () => container.querySelector('[data-testid="composer-backup-notice-slot"]')!
    const pill = () => container.querySelector<HTMLElement>('[data-testid="composer-backup-notice"]')!

    // Advance 1500ms, then hover
    act(() => {
      vi.advanceTimersByTime(1500)
      pill().dispatchEvent(new MouseEvent("mouseover", { bubbles: true }))
    })

    // Wait 5000ms while hovered -> must stay open!
    act(() => {
      vi.advanceTimersByTime(5000)
    })
    expect(slot().getAttribute("data-state")).toBe("open")

    // Mouse leave -> resumes with ~1500ms left
    act(() => {
      pill().dispatchEvent(new MouseEvent("mouseout", { bubbles: true }))
    })
    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(slot().getAttribute("data-state")).toBe("open")

    act(() => {
      vi.advanceTimersByTime(600)
    })
    expect(slot().getAttribute("data-state")).toBe("closed")
  })

  it("cancels countdown immediately and stays permanently visible when image attachment / visual review becomes active", () => {
    act(() => {
      root.render(<DemoComposer />)
    })

    const slot = () => container.querySelector('[data-testid="composer-backup-notice-slot"]')!
    const togglePersistent = container.querySelector<HTMLButtonElement>('[data-testid="toggle-persistent"]')!

    act(() => {
      vi.advanceTimersByTime(1500)
      togglePersistent.click()
    })
    expect(slot().getAttribute("data-persistent")).toBe("true")
    expect(slot().getAttribute("data-state")).toBe("open")

    // Must never auto-dismiss while persistent
    act(() => {
      vi.advanceTimersByTime(10000)
    })
    expect(slot().getAttribute("data-state")).toBe("open")
    expect(container.querySelector('[data-testid="composer-backup-notice-close"]')).toBeNull()
  })

  it("supports manual close button and resets 3s timer when model/trigger changes", () => {
    act(() => {
      root.render(<DemoComposer />)
    })

    const slot = () => container.querySelector('[data-testid="composer-backup-notice-slot"]')!
    const closeBtn = container.querySelector<HTMLButtonElement>('[data-testid="composer-backup-notice-close"]')!

    act(() => {
      closeBtn.click()
    })
    expect(slot().getAttribute("data-state")).toBe("closed")
    expect(container.querySelector('[data-testid="composer-backup-peek"]')).toBeTruthy()

    // Switching model re-displays for a fresh 3s
    const switchBtn = container.querySelector<HTMLButtonElement>('[data-testid="switch-model"]')!
    act(() => {
      switchBtn.click()
    })
    expect(slot().getAttribute("data-state")).toBe("open")
    expect(container.querySelector('[data-testid="composer-backup-peek"]')).toBeNull()

    act(() => {
      vi.advanceTimersByTime(3050)
    })
    expect(slot().getAttribute("data-state")).toBe("closed")
    expect(container.querySelector('[data-testid="composer-backup-peek"]')).toBeTruthy()
  })
})
