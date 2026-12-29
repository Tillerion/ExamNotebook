// @vitest-environment jsdom
import { act, useEffect } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SelectDropdown } from "../components"
import { EvidenceCoverageNotice } from "./EvidenceCoverageNotice"
import type { ForgeEvidenceCoverageResponse } from "./forgeApi"

vi.mock("./ForgeModelPicker", () => ({
  ForgeModelPicker: ({
    onChange,
  }: {
    onChange?: (sel: Record<string, unknown>, meta: { available: boolean; label: string }) => void
  }) => {
    useEffect(() => {
      onChange?.(
        {
          provider_kind: "hub",
          provider_id: "prov-1",
          model: "demo-main-pro",
          reasoning_effort: "medium",
        },
        { available: true, label: "Demo Primary API · Demo Main Pro" },
      )
    }, [onChange])
    return <div data-testid="mock-model-picker">Demo Primary API · Demo Main Pro</div>
  },
}))

vi.mock("./ForgeSourcePicker", () => ({
  ForgeSourcePicker: ({ label }: { label?: string }) => (
    <div data-testid="mock-source-picker">{label}</div>
  ),
  useForgeSourceSelection: () => ({
    sources: [
      {
        id: "src-1",
        notebook_id: "nb-3",
        filename: "第1章_微积分基础.md",
        kind: "markdown",
        size: 1800,
        index_status: "ready",
        created_at: "2026-12-28T00:00:00Z",
        updated_at: "2026-12-28T00:00:00Z",
      },
    ],
    selectedSourceIds: ["src-1"],
    setSelectedSourceIds: vi.fn(),
  }),
}))

const mockListStudyBooks = vi.fn().mockResolvedValue([])
vi.mock("./forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./forgeApi")>()
  return {
    ...actual,
    listStudyBooks: (...args: unknown[]) => mockListStudyBooks(...args),
  }
})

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
  vi.clearAllMocks()
})

describe("Item 133 Batch 3 Forge & SelectDropdown regressions", () => {
  it("EvidenceCoverageNotice collapses per-file breakdown by default when full 100%, expands on click, and never hides blocking 0% warnings", () => {
    const fullCoverage: ForgeEvidenceCoverageResponse = {
      source_count: 2,
      total_available_chars: 18_500,
      included_chars: 18_500,
      total_available_chunks: 24,
      included_chunks: 24,
      budget_chars: 64_000,
      budget_chunks: 128,
      model_context_window: 128_000,
      model_label: "Demo Pro",
      coverage_ratio: 1,
      truncated: false,
      pairing_active: false,
      per_source_coverage: [
        {
          source_id: "s1",
          title: "第一章讲义.pdf",
          total_chars: 8_500,
          included_chars: 8_500,
          total_chunks: 10,
          included_chunks: 10,
          coverage_ratio: 1,
          truncated: false,
        },
        {
          source_id: "s2",
          title: "第二章习题.pdf",
          total_chars: 10_000,
          included_chars: 10_000,
          total_chunks: 14,
          included_chunks: 14,
          coverage_ratio: 1,
          truncated: false,
        },
      ],
    }

    act(() => {
      root.render(
        <EvidenceCoverageNotice
          notebookId="nb-3"
          toolKind="quiz"
          sourceIds={["s1", "s2"]}
          coverageOverride={fullCoverage}
        />,
      )
    })

    // Default collapsed: summary visible, per-file details hidden
    expect(container.querySelector('[data-testid="evidence-coverage-details"]')).toBeNull()
    const toggle = container.querySelector<HTMLButtonElement>('[data-testid="evidence-coverage-toggle"]')!
    expect(toggle).not.toBeNull()
    expect(toggle.getAttribute("aria-expanded")).toBe("false")

    // Expand details on click
    act(() => {
      toggle.click()
    })
    expect(toggle.getAttribute("aria-expanded")).toBe("true")
    const details = container.querySelector('[data-testid="evidence-coverage-details"]')!
    expect(details).not.toBeNull()
    expect(details.textContent).toContain("第一章讲义.pdf")
    expect(details.textContent).toContain("第二章习题.pdf")

    // Blocking 0% warning must ALWAYS be directly visible with role="alert" and NO collapse toggle
    const blockingCoverage: ForgeEvidenceCoverageResponse = {
      ...fullCoverage,
      included_chars: 0,
      included_chunks: 0,
      coverage_ratio: 0,
      truncated: true,
      per_source_coverage: [
        {
          source_id: "s1",
          title: "超大扫描教材.pdf",
          total_chars: 600_000,
          included_chars: 0,
          total_chunks: 500,
          included_chunks: 0,
          coverage_ratio: 0,
          truncated: true,
        },
      ],
    }

    act(() => {
      root.render(
        <EvidenceCoverageNotice
          notebookId="nb-3"
          toolKind="quiz"
          sourceIds={["s1"]}
          coverageOverride={blockingCoverage}
        />,
      )
    })

    const alertEl = container.querySelector('[data-testid="evidence-coverage-notice"]')!
    expect(alertEl.getAttribute("role")).toBe("alert")
    expect(alertEl.getAttribute("data-state")).toBe("blocking")
    expect(container.querySelector('[data-testid="evidence-coverage-toggle"]')).toBeNull()
    expect(alertEl.textContent).toContain("超大扫描教材.pdf")
    expect(alertEl.textContent).toContain("0%")
  })

  it("SelectDropdown right-aligns inside a modal container when opening left-aligned would overflow the dialog right edge", () => {
    const dialog = document.createElement("div")
    dialog.className = "sn-settings-center"
    container.appendChild(dialog)
    const modalRoot = createRoot(dialog)

    vi.spyOn(dialog, "getBoundingClientRect").mockReturnValue({
      left: 200,
      right: 1000,
      top: 50,
      bottom: 850,
      width: 800,
      height: 800,
      x: 200,
      y: 50,
      toJSON: () => ({}),
    })

    act(() => {
      modalRoot.render(
        <SelectDropdown
          ariaLabel="默认主模型"
          triggerTestId="right-edge-trigger"
          options={[
            {
              value: "m1",
              label: "Demo Primary API · Demo Main Pro · demo-main-pro-long-name",
            },
          ]}
          value="m1"
          onChange={() => {}}
        />,
      )
    })

    const trigger = dialog.querySelector<HTMLButtonElement>('[data-testid="right-edge-trigger"]')!
    vi.spyOn(trigger, "getBoundingClientRect").mockReturnValue({
      left: 760,
      right: 980,
      top: 220,
      bottom: 256,
      width: 220,
      height: 36,
      x: 760,
      y: 220,
      toJSON: () => ({}),
    })

    // Open menu and verify menu right edge does NOT exceed dialog right (1000 - 10 = 990)
    act(() => {
      trigger.click()
    })
    const menu = container.querySelector<HTMLElement>('[role="listbox"]')!
    expect(menu).not.toBeNull()
    const leftPx = parseInt(menu.style.left, 10)
    const widthPx = parseInt(menu.style.width, 10)
    expect(leftPx + widthPx).toBeLessThanOrEqual(990)
    expect(leftPx).toBeGreaterThanOrEqual(210)

    act(() => {
      modalRoot.unmount()
    })
  })

  it("StudyBookView single-line depth pills switch dynamic hint and submit identical depth_preset + widget_mode payload", async () => {
    const onStartForgeJob = vi.fn().mockResolvedValue(undefined)
    const { StudyBookView, clearStudyBookCaches } = await import("./StudyBookView")
    clearStudyBookCaches()

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId="nb-3"
          notebookTitle="高等数学"
          focusMode="create"
          onStartForgeJob={onStartForgeJob}
        />,
      )
      await Promise.resolve()
    })

    // Default is standard -> hint matches standard
    const hint = container.querySelector('[data-testid="book-depth-active-hint"]')!
    expect(hint.textContent).toContain("概念、配图与典型例题均衡展开")

    // Switch to deep -> hint updates dynamically and auto-selects widget_mode="auto" in UI
    const deepBtn = container.querySelector<HTMLButtonElement>('[data-testid="book-depth-deep"]')!
    await act(async () => {
      deepBtn.click()
    })
    expect(deepBtn.getAttribute("aria-checked")).toBe("true")
    expect(hint.textContent).toContain("公式推导与边界辨析")
    expect(
      container.querySelector('[data-testid="book-widget-mode-auto"]')?.getAttribute("aria-checked"),
    ).toBe("true")

    // Submit outline job and verify exact payload contract
    const submitBtn = container.querySelector<HTMLButtonElement>('[data-testid="book-generate-outline-btn"]')!
    await act(async () => {
      submitBtn.click()
      await Promise.resolve()
    })

    expect(onStartForgeJob).toHaveBeenCalledTimes(1)
    const [kind, , payload] = onStartForgeJob.mock.calls[0]
    expect(kind).toBe("study_book_outline")
    expect(payload).toMatchObject({
      depth_preset: "deep",
      writing_style: "follow_personalization",
      chapter_count_hint: null,
      allow_free_generation: false,
      focus_weak_points: false,
      source_ids: ["src-1"],
      provider_kind: "hub",
      provider_id: "prov-1",
      model: "demo-main-pro",
      reasoning_effort: "medium",
    })
  })
})
