// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"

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

describe("ForgeNoticeBanner & ForgeNoticeStack", () => {
  it("invokes onDismiss immediately when clicking the close button", () => {
    const onDismiss = vi.fn()
    act(() => {
      root.render(
        <ForgeNoticeStack>
          <ForgeNoticeBanner
            tone="info"
            message="已提交后台编排任务"
            onDismiss={onDismiss}
          />
        </ForgeNoticeStack>,
      )
    })

    const stack = container.querySelector(".sn-forge-notice-stack")
    expect(stack).not.toBeNull()
    const btn = container.querySelector<HTMLButtonElement>(
      'button.sn-forge-alert-dismiss[aria-label="关闭提示"]',
    )
    expect(btn).not.toBeNull()

    act(() => {
      btn!.click()
    })
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it("auto-dismisses info banners after 6000ms by default, even across parent re-renders", () => {
    vi.useFakeTimers()
    const onDismiss = vi.fn()

    act(() => {
      root.render(
        <ForgeNoticeBanner
          tone="info"
          message="已提交制作任务"
          onDismiss={() => onDismiss()}
        />,
      )
    })

    act(() => {
      vi.advanceTimersByTime(3000)
    })
    expect(onDismiss).not.toHaveBeenCalled()

    // Re-render with a fresh inline callback; timer must not reset while message is unchanged
    act(() => {
      root.render(
        <ForgeNoticeBanner
          tone="info"
          message="已提交制作任务"
          onDismiss={() => onDismiss()}
        />,
      )
    })

    act(() => {
      vi.advanceTimersByTime(3000)
    })
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it("does not auto-dismiss error banners and preserves action controls alongside dismiss", () => {
    vi.useFakeTimers()
    const onDismiss = vi.fn()
    const onRetry = vi.fn()

    act(() => {
      root.render(
        <ForgeNoticeBanner
          tone="error"
          message="模型调用失败"
          action={<button type="button" onClick={onRetry}>重试</button>}
          onDismiss={onDismiss}
        />,
      )
    })

    const banner = container.querySelector('[role="alert"]')
    expect(banner).not.toBeNull()
    expect(banner!.classList.contains("is-error")).toBe(true)

    act(() => {
      vi.advanceTimersByTime(30_000)
    })
    expect(onDismiss).not.toHaveBeenCalled()

    const retryBtn = Array.from(container.querySelectorAll("button")).find(
      (el) => el.textContent === "重试",
    )
    expect(retryBtn).toBeDefined()
    act(() => {
      retryBtn!.click()
    })
    expect(onRetry).toHaveBeenCalledTimes(1)

    const dismissBtn = container.querySelector<HTMLButtonElement>(
      'button.sn-forge-alert-dismiss[aria-label="关闭错误提示"]',
    )
    expect(dismissBtn).not.toBeNull()
    act(() => {
      dismissBtn!.click()
    })
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it("respects autoDismissMs={0} on persistent info banners", () => {
    vi.useFakeTimers()
    const onDismiss = vi.fn()

    act(() => {
      root.render(
        <ForgeNoticeBanner
          tone="info"
          autoDismissMs={0}
          message="正在调用模型增量提炼…"
          dismissLabel="收起，后台运行"
          onDismiss={onDismiss}
        />,
      )
    })

    act(() => {
      vi.advanceTimersByTime(60_000)
    })
    expect(onDismiss).not.toHaveBeenCalled()

    const dismissBtn = container.querySelector<HTMLButtonElement>(
      'button[aria-label="收起，后台运行"]',
    )
    expect(dismissBtn).not.toBeNull()
    act(() => {
      dismissBtn!.click()
    })
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it("returns null from ForgeNoticeStack when no children are active", () => {
    act(() => {
      root.render(
        <ForgeNoticeStack>
          {null}
          {false}
          {undefined}
        </ForgeNoticeStack>,
      )
    })
    expect(container.querySelector(".sn-forge-notice-stack")).toBeNull()
  })
})
